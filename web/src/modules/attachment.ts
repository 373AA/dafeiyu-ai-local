// 附件怎么变成这一轮的用户消息：把 send() 里那段从 legacy-app.js 搬出来。
//
// 这段以前埋在 send() 中间，和 UI 状态（pendingFiles）、模型探测、alert 混在一起，
// 想把"发图"这件事单独测一下都做不到。搬到这里的只留判断，所有外部动作
// （读文件、读图、问模型能不能看图、弹提示）由调用方以钩子形式给进来。
//
// 行为和老实现逐字对齐：
// 1) png/jpg/jpeg/webp/bmp/gif 当图片，其余当文本文件；
// 2) 有图片但当前模型看不了图 → 整轮拦下（ok:false），附件要留在界面上，换模型能重发；
// 3) 文本文件：绝对路径一律写进用户消息（[已插入文件]）；小文本（≤12KB 且是文本后缀）
//    另外把内容内联进 [附件文件内容]（沿用老格式）；
// 4) 其余（EPUB/DOCX/PDF/大 TXT）由后端 attach_read 解包正文后写进 [附件正文]：
//    正文 ≤1.2 万字整篇给，再长给「书名 + 字数 + token 估算 + 开头 + 结尾」，
//    命中角色卡意图时直接把 skill_run(id="novel-rolecard") 的调用写法摆在模型眼前。
//    ——以前只给路径，EPUB/DOCX 是 zip、模型 read_file 只会回「这不是文本文件」，
//    于是「插入小说 → 做成角色卡」时模型答「我看不到文件」，这是本次修的根因；
// 5) 图片走 base64 单独通道，不拼进 prompt。

export type AttachHooks = {
  /** 读文本文件；失败返回 null（老实现是 catch 掉继续） */
  readFile: (path: string) => Promise<{ name?: string; text?: string } | null>;
  /** 读图片成 base64；失败返回 null */
  readImage: (path: string) => Promise<{ ok?: boolean; b64?: string; error?: string } | null>;
  /** 问文件元信息（名字/字节数）：拿不到也不影响（size=-1 时按后缀判断） */
  stat?: (path: string) => Promise<{ ok?: boolean; name?: string; size?: number; ext?: string } | null>;
  /**
   * 后端抽正文（TXT/EPUB/DOCX/PDF）。EPUB/DOCX 是 zip 二进制，模型的 read_file 只会回
   * 「这不是文本文件」，所以必须在这里解包成文字，否则模型等于看不见附件。
   */
  readDoc?: (
    path: string,
    opt?: { headChars?: number; tailChars?: number }
  ) => Promise<AttachDoc | null>;
  /** 当前模型认不认图片 */
  probeVision: (model: string) => Promise<boolean>;
  /** 弹一句提示，参数是给用户看的完整文案 */
  alert: (msg: string) => void;
  /** 按 id 找模型，只为拿显示名 */
  findModel: (id: string) => { short?: string } | undefined;
};

export type AttachDoc = {
  ok?: boolean;
  name?: string;
  book?: string;
  kind?: string;
  chars?: number;
  est_tokens?: number;
  head?: string;
  tail?: string;
  chapters?: string[];
  chapter_count?: number;
  error?: string;
};

export type AttachOut = {
  ok: boolean;
  userContent: string;
  imgPaths: string[];
  imgB64: string[];
  /** 非图片附件的本地绝对路径（都已在 userContent 的 [已插入文件] 里列过） */
  refPaths: string[];
  /** ok=false 时的原因：vision=模型看不了图 */
  reason?: string;
};

export const IMG_RE = /\.(png|jpe?g|webp|bmp|gif)$/i;
export const TEXT_EXT_RE = /\.(txt|md|markdown|py|csv|tsv|json|log|xml|html?|js|mjs|css|java|c|cpp|h|hpp|sql|ya?ml|ini|conf|toml)$/i;
export const INLINE_MAX_BYTES = 12000;
/** 正文少于这么多字就整篇内联；再多只给「开头+结尾+字数」，整本交给子智能体 */
export const INLINE_FULL_CHARS = 12000;
export const stats = { runs: 0, imgs: 0, files: 0, refs: 0, blocked: 0, docs: 0, big: 0 };

/** 用户这句话是不是在要角色卡：是的话在附件块里直接把 skill_run 的调用写法摆给模型 */
const CARD_INTENT_RE = /(角色卡|酒馆卡|人物卡|人设卡|chara_?card|角色设定|生成角色|提取角色|人物设定)/i;

function isImg(p: string): boolean {
  return IMG_RE.test(p);
}

function fmtSize(n: number): string {
  if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB';
  if (n >= 1024) return Math.round(n / 1024) + ' KB';
  return n + ' B';
}

function fmtChars(n: number): string {
  if (n >= 10000) return (n / 10000).toFixed(1) + ' 万字';
  return n + ' 字';
}

/** 后端抽出来的正文 → 拼给模型看的那一段（小文件整篇给，大文件给开头+结尾+字数） */
function docBlock(
  path: string,
  doc: AttachDoc,
  cardIntent: boolean
): { text: string; full: boolean } {
  const body = String(doc.head || '');
  const tail = String(doc.tail || '');
  const chars = Number(doc.chars || body.length || 0);
  const tok = Number(doc.est_tokens || 0);
  if (chars && chars <= INLINE_FULL_CHARS) {
    return { text: '--- ' + (doc.name || path) + ' ---\n' + body, full: true };
  }
  const kindNote =
    doc.kind === 'epub'
      ? 'EPUB 已解包成正文'
      : doc.kind === 'docx'
        ? 'DOCX 已抽出正文'
        : doc.kind === 'pdf'
          ? 'PDF 已抽文字层'
          : '文本文件';
  const title = doc.book || doc.name || path;
  const lines: string[] = [];
  lines.push(
    '《' +
      title +
      '》：' +
      kindNote +
      '，约 ' +
      fmtChars(chars) +
      '（估算 ' +
      (tok >= 10000 ? (tok / 10000).toFixed(1) + ' 万' : String(tok)) +
      ' tokens），整本没有塞进这条消息。'
  );
  const chs = doc.chapters || [];
  if (chs.length) {
    const total = doc.chapter_count || chs.length;
    lines.push(
      '章节（共 ' +
        total +
        ' 章，前 ' +
        chs.length +
        ' 章）：' +
        chs.join('；') +
        (total > chs.length ? '……' : '')
    );
  }
  lines.push('开头：\n' + body.slice(0, 700));
  if (tail) lines.push('……\n结尾：\n' + tail.slice(-400));
  lines.push(
    '（要看别的段落用 read_file("<' +
      path +
      '>") 或 run_python 分段读；不要回答「我看不到文件」，正文就在这里。）'
  );
  if (cardIntent) {
    lines.push(
      '→ 转角色卡请直接调：skill_run(id="novel-rolecard", task="' +
        path +
        ' 做成 10 张角色卡")'
    );
  }
  return { text: lines.join('\n\n'), full: false };
}

export async function prepare(
  files: string[],
  text: string,
  model: string,
  hooks: AttachHooks
): Promise<AttachOut> {
  stats.runs++;
  const out: AttachOut = { ok: true, userContent: text, imgPaths: [], imgB64: [], refPaths: [] };
  if (!files || !files.length) return out;

  const textFiles: string[] = [];
  for (const f of files) {
    if (isImg(f)) out.imgPaths.push(f);
    else textFiles.push(f);
  }

  // 图片先问一句"这个模型看得见吗"，看不见就整轮不发，免得模型瞎编图里有什么
  if (out.imgPaths.length) {
    let canSee = false;
    try {
      canSee = !!(await hooks.probeVision(model));
    } catch {
      canSee = false;
    }
    if (!canSee) {
      const m = hooks.findModel(model);
      hooks.alert(
        '当前模型「' + (m && m.short ? m.short : model) + '」看不了图片。\n\n' +
          '请先在顶部模型菜单切到带 VL 的（灵动 / 轻快），再发这张图。'
      );
      stats.blocked++;
      return { ok: false, userContent: text, imgPaths: out.imgPaths, imgB64: [], refPaths: [], reason: 'vision' };
    }
  }

  if (textFiles.length) {
    const refLines: string[] = [];
    const inlineParts: string[] = [];
    const docParts: string[] = [];
    const cardIntent = CARD_INTENT_RE.test(text || '');
    for (const f of textFiles) {
      let info: { name?: string; size?: number } | null = null;
      try {
        info = hooks.stat ? await hooks.stat(f) : null;
      } catch {
        info = null;
      }
      const name = (info && info.name) || String(f).split(/[\\/]/).pop() || f;
      const size = info && typeof info.size === 'number' ? info.size : -1;
      refLines.push('- ' + f + '（' + name + '，' + (size >= 0 ? fmtSize(size) : '大小未知') + '）');
      let gotBody = false;
      const inlinable = TEXT_EXT_RE.test(name) && (size < 0 || size <= INLINE_MAX_BYTES);
      if (inlinable) {
        try {
          const r = await hooks.readFile(f);
          if (r) {
            inlineParts.push('--- ' + (r.name || f) + ' ---\n' + (r.text || ''));
            gotBody = true;
          }
        } catch {
          /* 老实现也是静默跳过 */
        }
      }
      // 小文本读不出来（或本来就不是文本/太大）→ 让后端解包正文，保证模型一定看得见内容
      if (!gotBody && hooks.readDoc) {
        try {
          const doc = await hooks.readDoc(f, { headChars: INLINE_FULL_CHARS + 200, tailChars: 800 });
          if (doc && doc.ok && (doc.head || doc.chars)) {
            const b = docBlock(f, doc, cardIntent);
            docParts.push(b.text);
            gotBody = true;
            stats.docs++;
            if (!b.full) stats.big++;
          } else if (doc && doc.error) {
            docParts.push('《' + name + '》读不出正文：' + doc.error + '（路径：' + f + '）');
          }
        } catch {
          /* 抽不出来就只剩路径，至少不会整轮失败 */
        }
      }
      stats.files++;
    }
    // 绝对路径永远写进用户消息：大文件（小说/EPUB/DOCX/PDF）只给路径，让模型拿路径去操作
    out.userContent += '\n\n[已插入文件]\n' + refLines.join('\n');
    out.refPaths = textFiles.slice();
    stats.refs += textFiles.length;
    if (inlineParts.length) out.userContent += '\n\n[附件文件内容]\n' + inlineParts.join('\n') + '\n';
    if (docParts.length) out.userContent += '\n\n[附件正文]\n' + docParts.join('\n\n') + '\n';
  }
  if (out.imgPaths.length) out.userContent += '\n\n（发了 ' + out.imgPaths.length + ' 张图片）';

  // 图片走 base64 单独通道（Ollama 的 images 字段），不拼进 prompt
  for (const p of out.imgPaths) {
    try {
      const r = await hooks.readImage(p);
      if (r && r.ok && r.b64) out.imgB64.push(r.b64);
      else console.warn('读图失败', p, r && r.error);
    } catch {
      /* 读不出来就少一张，不中断整轮 */
    }
  }
  stats.imgs += out.imgB64.length;
  return out;
}

/** 给 legacy 侧用的门面：prepare 之外再挂一个开关判断 */
export function install(): void {
  const w = window as unknown as Record<string, any>;
  w.__dfyAttach = {
    prepare,
    stats,
    legacyOn: () => {
      try {
        return w.__DFY_LEGACY_ATTACH === true || localStorage.getItem('dfy_attach_legacy') === '1';
      } catch {
        return w.__DFY_LEGACY_ATTACH === true;
      }
    }
  };
}