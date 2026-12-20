// send() 的收尾：模型答完之后这一串"擦干净 + 挂图 + 记账"的动作。
//
// 以前这些行直接躺在 send() 末尾，和请求、工具循环、渲染挤在一个 200 行的函数里，
// 想单独测"时间标记有没有擦干净"都得先造一个假会话。现在拆成：
//
//   stripTimeMarks(text)  纯函数，正则原样搬过来
//   applyStickerTag(ai,h) 认回复结尾的 [代号]，换成真图
//   afterSend(ai,ctx,h)   擦标记 → 挂图 → 存渲染 → 异步补图 → 心情 → 记忆提炼
//
// 凡是要碰后端、DOM、会话状态的地方一律走钩子，模块自己不留状态，
// 所以它的行为可以只用"钩子被怎么调"来验。

/* eslint-disable @typescript-eslint/no-explicit-any */
type Any = any;

export type FinishHooks = {
  /** 后端取表情包路径：sticker_resolve(代号) */
  resolveSticker: (name: string) => Promise<Any>;
  /** 模型没写代号时单独挑一张：sticker_pick(...) */
  pickSticker: (text: string, head: string, n: number, model: string) => Promise<Any>;
  /** 每轮判一次心情 */
  moodJudge: (ctxText: string, reply: string, kind: string) => void;
  /** 记一下"它说过话了" */
  noteSpoke: () => void;
  /** 心情小挂件重画 */
  updateMood: () => void;
  /** 后台提炼长期记忆 */
  reflect: (conv: string, model: string) => void;
  render: () => void;
  save: () => void;
  /** 会话消息（取最后 8 条拼记忆输入） */
  messages: () => Any[];
};

export const stats = { strips: 0, stickers: 0, picks: 0, moods: 0, reflects: 0 };

const SEG = '(?:凌晨|早上|上午|中午|下午|傍晚|晚上|深夜)';
const TIME_MARK = new RegExp(
  '\\[(?:今天|昨天|前天|刚刚|刚才|\\d+\\s*天前|\\d{4}-\\d{1,2}-\\d{1,2}|\\d{1,2}-\\d{1,2})(?:\\s+' +
    SEG +
    ')?(?:\\s+\\d{1,2}:\\d{2})?\\]',
  'g'
);
const TIME_TAG = new RegExp(
  '^(?:今天|昨天|前天|刚刚|刚才|\\d+\\s*天前|\\d{4}-\\d{1,2}-\\d{1,2}|\\d{1,2}-\\d{1,2})(?:\\s+' +
    SEG +
    ')?(?:\\s+\\d{1,2}:\\d{2})?$'
);

/** 去掉模型自己加的时间戳标记（时间由界面显示，正文里不该再出现一遍） */
export function stripTimeMarks(t: string): string {
  stats.strips++;
  return String(t || '')
    .replace(TIME_MARK, '')
    .replace(/[ \t]+\n/g, '\n')
    .replace(/\n{3,}/g, '\n\n');
}

/** 回复结尾写了 [代号] 就换成真图；时间标记不能被误当代号 */
export async function applyStickerTag(ai: Any, h: FinishHooks): Promise<boolean> {
  try {
    const t = ai.content || '';
    // 优先认结尾的代号（容忍后面的句号/波浪号等），否则取全文最后一个
    let mm: Any = t.match(/\[([^\]\[]{1,24})\]\s*[。．.!！?？~～…]*\s*$/);
    if (mm && TIME_TAG.test(mm[1].trim())) return false; // 结尾是时间标记，不是表情包代号
    if (!mm) {
      const all = [...t.matchAll(/\[([^\]\[]{1,24})\]/g)];
      if (all.length) mm = all[all.length - 1];
    }
    if (!mm || TIME_TAG.test(mm[1].trim())) return false;
    const loc = await h.resolveSticker(mm[1]);
    if (!loc || !loc.ok || !loc.path) return false; // 图没取到：不动原文，避免丢字
    ai.sticker = 'file:///' + String(loc.path).replace(/\\/g, '/');
    ai.content = (t.slice(0, mm.index) + t.slice(mm.index + mm[0].length)).trim();
    stats.stickers++;
    return true;
  } catch (e) {
    return false;
  }
}

/**
 * 一整段收尾。顺序与老代码一致：
 * 擦时间标记 → 挂代号图 → 存 + 渲染 → 异步补图 → 判心情 → 重画挂件 → 提炼记忆
 */
export async function afterSend(ai: Any, ctxText: string, model: string, h: FinishHooks): Promise<void> {
  ai.content = stripTimeMarks(ai.content).trim();
  // —— 插件：回复里写了表情包代号就换成真图 ——
  await applyStickerTag(ai, h);
  h.save();
  h.render();

  // —— 插件：模型没写代号时，单独让它挑一张（异步补图，不挡正文显示） ——
  try {
    const t = ai.content || '';
    const longReply = t.length > 220; // 长篇/正式回答不挂表情包
    const bad = t.startsWith('⚠️') || t.startsWith('*[') || !t.trim();
    if (!ai.sticker && !longReply && !bad) {
      stats.picks++;
      h.pickSticker(ctxText, t.slice(0, 600), 10, model)
        .then(function (pk: Any) {
          if (pk && pk.ok && pk.path && !ai.sticker) {
            ai.sticker = 'file:///' + String(pk.path).replace(/\\/g, '/');
            h.render();
            h.save();
          }
        })
        .catch(function () {});
    }
  } catch (e) {
    /* 补图失败不影响正文 */
  }

  // —— 插件：每轮判一次心情、记一下"它说过话了" ——
  try {
    stats.moods++;
    h.moodJudge(ctxText, (ai.content || '').slice(0, 2000), 'chat');
    h.noteSpoke();
  } catch (e) {
    /* 插件没装就跳过 */
  }
  try {
    h.updateMood();
  } catch (e) {
    /* 挂件没挂就跳过 */
  }

  // 后台静默提炼长期记忆（不打断对话）
  try {
    stats.reflects++;
    const conv = (h.messages() || [])
      .slice(-8)
      .map((m: Any) => (m.role === 'user' ? '我：' : '大肥鱼：') + (m.content || ''))
      .join('\n');
    h.reflect(conv, model);
  } catch (e) {
    /* 记忆插件没装就跳过 */
  }
}

export function install(): void {
  const w = window as unknown as Record<string, any>;
  w.__dfyFinish = {
    stripTimeMarks,
    applyStickerTag,
    afterSend,
    stats,
    legacyOn: () => {
      try {
        return w.__DFY_LEGACY_FINISH === true || localStorage.getItem('dfy_finish_legacy') === '1';
      } catch {
        return w.__DFY_LEGACY_FINISH === true;
      }
    }
  };
}