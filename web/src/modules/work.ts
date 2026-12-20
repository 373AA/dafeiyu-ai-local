// 工作模式：任务内核直接跑在主对话的消息流里，不再有第二套界面。
//
// 语义（跟豆包对齐）：
//  - 会话打开工作模式后，每条消息都交给本机任务内核（dshwork_* 接口）
//  - 每轮执行是一条「任务块」消息：任务原文 + 步骤（可折叠）+ 结果
//  - 跑着的时候还能继续发消息：
//      列队（默认）= 排在这轮后面，按顺序一个个办
//      引导       = 现在就并进正在跑的这轮：当前这一步工具跑完，下一步立刻改方向
//    引导走常驻内核的 session/steer（内核 agent-loop 原生能力），不是插队；
//    万一常驻内核没起来，自动退化成插队，并在任务块上写清楚。

type Follow = 'queue' | 'guide';

const S = {
  mode: false,          // 当前会话是不是工作模式
  cur: null as any,     // 正在跑的任务块消息
  q: [] as any[],       // 等着跑的任务块消息
  follow: 'queue' as Follow,
  steer: false,         // 内核是否支持实时引导（常驻模式）
  key: '',              // 当前会话在内核侧的 key（steer 用）
  pendingGuides: [] as { item: any; text: string }[], // 任务刚启动、key 还没回来时先攒着的引导
  stats: { sent: 0, done: 0, err: 0, guided: 0, queued: 0 },
  qdata: {} as Record<string, any[]>, // 挂起中的 ask_user_question 题目缓存（点击选项时按索引查标签）
  token: 0,             // 当前运行代次；点停止后自增，旧的轮询循环立刻失效
};

export const stats = S.stats;

function toast(msg: string): void {
  const f = (window as any).pgToast;
  if (typeof f === 'function') { try { f(msg); return; } catch { /* ignore */ } }
  const H = host();
  if (H && H.chat) H.chat.workToast = msg;
}

function byId(id: string): HTMLElement | null {
  return document.getElementById(id);
}
function apiFn(name: string): any {
  const a = (window as any).pywebview && (window as any).pywebview.api;
  return a ? a[name] : null;
}
async function call(name: string, ...args: any[]): Promise<any> {
  const a = (window as any).pywebview && (window as any).pywebview.api;
  const f = a ? a[name] : null;
  if (!f) throw new Error('缺少接口 ' + name);
  return await f.apply(a, args);
}
function host(): any {
  return (window as any).__dfyChatHost;
}
function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms));
}
/** 轮询专用：偶发桥接抖动重试 3 次，避免一次取状态失败就把还在跑的任务误标出错。 */
async function callPoll(name: string, ...args: any[]): Promise<any> {
  let last: any = null;
  for (let i = 0; i < 3; i++) {
    try {
      const r = await call(name, ...args);
      if (r && typeof r === 'object') return r;
      last = new Error('空响应');
    } catch (e: any) {
      last = e;
    }
    if (i < 2) await sleep(i === 0 ? 220 : 520);
  }
  throw last || new Error('轮询失败');
}
function esc(s: any): string {
  const f = (window as any).esc;
  return f ? f(s) : String(s == null ? '' : s);
}
function md(s: any): string {
  const f = (window as any).md;
  return f ? f(s) : esc(s);
}

/** 把回答里的 action-card 围栏代码块拆出来（0.3.0 action-cards：每轮取第一个合法块）。 */
function splitActionCard(text: string): { text: string; card: any } {
  const raw = String(text || '');
  const re = /\r?\n?[ \t]*```(?:action-card|action_card)[^\n]*\r?\n([\s\S]*?)\r?\n[ \t]*```[ \t]*(?:\r?\n|$)/i;
  const m = re.exec(raw);
  if (!m) return { text: raw, card: null };
  let card: any = null;
  try {
    const obj = JSON.parse(m[1]);
    if (obj && typeof obj === 'object' && !Array.isArray(obj)) card = obj;
  } catch { /* 不是合法 JSON 就按普通回答显示 */ }
  if (!card) return { text: raw, card: null };
  const rest = (raw.slice(0, m.index) + '\n' + raw.slice(m.index + m[0].length)).replace(/\n{3,}/g, '\n\n').trim();
  return { text: rest, card };
}

function actionCardHtml(card: any): string {
  const title = String(card.title || 'DSH 建议卡片');
  const brief = String(card.brief || '');
  const action = String(card.action || '');
  let details = '';
  const d = card.details;
  if (d != null) {
    if (typeof d === 'string') details = d;
    else if (typeof d === 'object') {
      try {
        const rows: string[] = [];
        Object.keys(d).slice(0, 12).forEach((k) => {
          const v = (d as any)[k];
          const vs = (v && typeof v === 'object') ? JSON.stringify(v) : String(v == null ? '' : v);
          rows.push(k + '：' + (vs.length > 600 ? vs.slice(0, 600) + '…' : vs));
        });
        details = rows.join('\n');
      } catch { details = ''; }
    } else details = String(d);
  }
  let h = '<div class="work-acard">';
  h += '<div class="work-acard-h"><span>' + esc(title) + '</span>';
  h += '<span class="work-acard-badge">' + esc((action || 'action-card') + ' · 只读展示') + '</span></div>';
  if (brief) h += '<div class="work-acard-brief">' + esc(brief) + '</div>';
  if (details) h += '<div class="work-acard-details">' + esc(details) + '</div>';
  h += '</div>';
  return h;
}

function deliverablesHtml(list: any[]): string {
  const rows = (list || []).filter((x) => x && x.path);
  if (!rows.length) return '';
  let h = '<div class="work-deliverables">';
  rows.forEach((f) => {
    const p = String(f.path || '');
    const name = p.split(/[\\/]/).pop() || p;
    let hh = '<button type="button" class="work-deliv" data-p="' + encodeURIComponent(p)
      + '" title="' + esc(p + (f.description ? ' — ' + f.description : '')) + '" onclick="window.__dfyWork.openFile(this)">📄 '
      + esc(name) + (f.description ? ' <small>' + esc(String(f.description).slice(0, 40)) + '</small>' : '') + '</button>';
    h += hh;
  });
  h += '</div>';
  return h;
}

function questionHtml(q: any): string {
  const reqId = String(q.requestId || '');
  const qs = Array.isArray(q.questions) ? q.questions : [];
  if (!reqId || !qs.length) return '';
  S.qdata[reqId] = qs;
  let h = '<div class="work-question" data-req="' + esc(reqId) + '">';
  h += '<div class="wq-title">🙋 需要你回答 <span>' + (qs.length > 1 ? (qs.length + ' 个问题') : '等待回答中') + '</span></div>';
  qs.forEach((item: any, qi: number) => {
    const multi = !!item.multiSelect;
    h += '<div class="wq-item" data-qi="' + qi + '"' + (multi ? ' data-multi="1"' : '') + '>';
    if (item.header) h += '<div class="work-q" style="margin-top:0">' + esc(item.header) + '</div>';
    h += '<div class="wq-qtext">' + esc(item.question || '') + '</div>';
    if (item.detail) h += '<div class="wq-detail">' + esc(item.detail) + '</div>';
    if (Array.isArray(item.options) && item.options.length) {
      h += '<div class="wq-opts">';
      item.options.forEach((op: any, oi: number) => {
        h += '<button type="button" class="wq-opt" data-oi="' + oi + '" onclick="window.__dfyWork.pickOpt(this)">'
          + esc(op.label || '') + (op.description ? '<small>' + esc(op.description) + '</small>' : '') + '</button>';
      });
      h += '</div>';
    }
    if (multi) h += '<div class="work-q">可多选；单选/自定义可在下方补充</div>';
    h += '<input class="wq-custom" type="text" placeholder="自定义回答 / 补充说明（可留空）" autocomplete="off">';
    h += '</div>';
  });
  h += '<div class="wq-btns"><button type="button" class="wq-btn" onclick="window.__dfyWork.submitQuestion(this)">提交回答</button>'
    + '<button type="button" class="wq-btn ghost" onclick="window.__dfyWork.cancelQuestion(this)">跳过 / 取消</button></div></div>';
  return h;
}

// —— 步骤面板的展开/滚动状态（模板块会被整屏重画，状态放模块里才不会一点击就被冲掉） ——
const OPEN = new Map<string, boolean>();
const SCROLL = new Map<string, { top: number; bottom: boolean }>();
const CODE_OPEN = new Set<string>(); // 展开「查看代码」的步骤 key：wk:stepIndex，重画后保持展开

// 工具名 → 面板里给人看的中文（对齐豆包步骤面板的观感）
const TOOL_LABEL: Record<string, string> = {
  run_code: '运行代码', pwsh: '终端', web_search: '联网搜索', web_fetch: '抓取网页',
  read: '读取文件', read_file: '读取文件', write: '写入文件', write_file: '写入文件',
  edit: '编辑文件', edit_file: '编辑文件', multi_edit: '编辑文件', ls: '查看目录', list_dir: '查看目录',
  glob: '查找文件', grep: '搜索内容', memory_search: '检索记忆', job_output: '后台输出',
  load_workspace_dependencies: '加载环境', docx_format: '文档排版', skill_run: '运行技能',
  skill: '技能', pet_character: '角色状态', pet_speak: '桌宠说话',
  ask_user_question: '询问你', present: '交付文件', exit_plan_mode: '提交计划',
  read_image: '查看图片', todo_write: '任务清单', create_goal: '设定目标', update_goal: '更新目标',
  get_goal: '查看目标', clear_goal: '清除目标', document: '文档处理',
  office_read: '读取 Office', office_write: '写入 Office', create_document: '生成文档',
  schedule: '定时任务', list_schedules: '定时任务', bash: '终端', python: '运行 Python',
  subagent: '子代理',
};
const TOOL_ICO: Record<string, string> = {
  run_code: '{}', pwsh: '>_', web_search: '⌕', web_fetch: '↗',
  read: '▤', read_file: '▤', write: '✎', write_file: '✎', edit: '✎', edit_file: '✎', multi_edit: '✎',
  ls: '▦', list_dir: '▦', glob: '✦', grep: '⌕', memory_search: '◈',
  job_output: '⌘', load_workspace_dependencies: '⚙', docx_format: '▤', skill_run: '⚡',
  ask_user_question: '?', present: '★', exit_plan_mode: '✓', read_image: '◫', todo_write: '☑',
  create_goal: '◎', update_goal: '◎', get_goal: '◎', clear_goal: '◎', document: '▤',
  office_read: '▤', office_write: '✎', create_document: '✎', schedule: '◷', list_schedules: '◷',
};

/** 给一条任务块算稳定的界面 key（老消息没存 wk 也能用）。 */
function keyOf(m: any): string {
  const w = (m && m.w) || {};
  if (w.wk) return String(w.wk);
  const seed = String((m && m.ts) || '') + '|' + String(w.jid || '') + '|' + String(w.task || '').slice(0, 24);
  let h = 0;
  for (let i = 0; i < seed.length; i++) h = (h * 31 + seed.charCodeAt(i)) | 0;
  return 'old' + (h >>> 0).toString(36);
}

/** 把后端一步的 "tool 参数摘要" 拆成 工具名 + 中文标签 + 摘要。 */
function stepParts(s: any): { k: string; label: string; desc: string; ico: string } {
  const k = String((s && s.k) || 'tool');
  const raw = String((s && s.t) || '');
  if (k === 'guide') return { k, label: '引导', desc: raw, ico: '➜' };
  if (k === 'warn') return { k, label: raw.indexOf('自动续跑') >= 0 ? '自动续跑' : '提醒', desc: raw, ico: '↻' };
  if (k === 'err') return { k, label: '出错', desc: raw, ico: '!' };
  if (k === 'ask') return { k, label: '询问你', desc: raw.replace(/^询问你：/, ''), ico: '?' };
  if (k === 'present') return { k, label: '交付文件', desc: raw.replace(/^交付文件：/, ''), ico: '★' };
  if (k === 'sub') return { k, label: '子代理', desc: raw.replace(/^子代理\s*/, ''), ico: '⑂' };
  const m = /^([A-Za-z0-9_.-]+)\s*([\s\S]*)$/.exec(raw);
  const name = m ? m[1] : '';
  const rest = m ? m[2] : raw;
  const label = TOOL_LABEL[name] || name || '步骤';
  const ico = TOOL_ICO[name] || '•';
  return { k, label, desc: rest || (name ? '' : raw), ico };
}

function restoreStepsIn(root: ParentNode | null): void {
  if (!root || typeof (root as any).querySelectorAll !== 'function') return;
  (root as any).querySelectorAll('.work-steps').forEach((el: HTMLElement) => {
    const k = el.getAttribute('data-wk') || '';
    const open = !!OPEN.get(k);
    el.classList.toggle('open', open);
    const body = el.querySelector('.work-steps-body') as HTMLElement | null;
    if (!body) return;
    const sc = SCROLL.get(k);
    if (sc) {
      body.scrollTop = sc.bottom && open ? body.scrollHeight : sc.top;
    } else if (open) {
      body.scrollTop = body.scrollHeight; // 首次打开默认看最新的步骤
    }
  });
}

function rememberScroll(body: HTMLElement | null): void {
  if (!body) return;
  const wrap = body.closest('.work-steps') as HTMLElement | null;
  if (!wrap) return;
  const k = wrap.getAttribute('data-wk') || '';
  SCROLL.set(k, { top: body.scrollTop, bottom: body.scrollHeight - body.scrollTop - body.clientHeight < 28 });
}

/** 点标题行：展开/收起步骤面板（状态记在模块里，重画不丢）。 */
export function toggleSteps(el: HTMLElement | null): void {
  if (!el) return;
  const wrap = el.closest('.work-steps') as HTMLElement | null;
  if (!wrap) return;
  const k = wrap.getAttribute('data-wk') || '';
  const open = !OPEN.get(k);
  OPEN.set(k, open);
  wrap.classList.toggle('open', open);
  const body = wrap.querySelector('.work-steps-body') as HTMLElement | null;
  if (body) {
    if (open) {
      const sc = SCROLL.get(k);
      body.scrollTop = sc && !sc.bottom ? sc.top : body.scrollHeight;
    } else {
      rememberScroll(body);
    }
  }
}

/** 展开/收起某一步的代码详情；状态记在模块里，步骤刷新重画后仍保持展开。 */
export function toggleCodeDetail(el: HTMLElement | null): void {
  if (!el) return;
  const k = el.getAttribute('data-dkey') || '';
  if (!k) return;
  const open = (el as HTMLDetailsElement).open;
  if (open) CODE_OPEN.add(k); else CODE_OPEN.delete(k);
}

/** 只重画一张正在跑的任务卡（不整屏重画，面板展开状态与滚动位置都不跳）。 */
function patchCard(it: any): boolean {
  const wk = (it && it.w && it.w.wk) || '';
  if (!wk) return false;
  const cards = Array.from(document.querySelectorAll('.work-card'));
  for (const c of cards) {
    if (c.getAttribute('data-wk') !== wk) continue;
    const body = c.parentElement;
    if (!body) return false;
    body.querySelectorAll('.work-steps-body').forEach((b: any) => rememberScroll(b));
    body.innerHTML = bubble(it);
    restoreStepsIn(body);
    return true;
  }
  return false;
}

function ensureSkin(): void {
  if (byId('workSkin')) return;
  const st = document.createElement('style');
  st.id = 'workSkin';
  st.textContent = [
    '.work-card{border:1px solid var(--border);border-radius:14px;background:var(--card);padding:12px 14px;',
    '  box-shadow:var(--shadow);max-width:100%}',
    '.work-card.wrun{border-color:rgba(77,107,254,.45)}',
    '.work-card.wok{border-color:rgba(16,168,120,.45)}',
    '.work-card.wbad{border-color:rgba(220,80,90,.45)}',
    '.work-h{display:flex;align-items:flex-start;gap:8px;font-size:13.5px;line-height:1.6}',
    '.work-ico{flex:0 0 auto}',
    '.work-task{flex:1 1 auto;min-width:0;color:var(--text);font-weight:550;word-break:break-word}',
    '.work-st{flex:0 0 auto;font-size:11px;color:var(--text2);padding:1px 8px;border-radius:20px;',
    '  background:var(--hover);white-space:nowrap}',
    '.work-card.wrun .work-st{color:#4d6bfe;background:rgba(77,107,254,.12)}',
    '.work-card.wok .work-st{color:#0f9c6f;background:rgba(16,168,120,.12)}',
    '.work-card.wbad .work-st{color:#d0525c;background:rgba(220,80,90,.12)}',
    '.work-q{font-size:11.5px;color:var(--text2);margin-top:6px}',
    '.work-steps{margin-top:8px}',
    '.work-steps-h{display:flex;align-items:center;gap:6px;width:calc(100% + 12px);margin:0 -6px;padding:4px 6px;border:0;',
    '  border-radius:8px;background:transparent;cursor:pointer;font-family:inherit;font-size:11.5px;line-height:1.5;',
    '  color:var(--text2);text-align:left;transition:background .15s,color .15s}',
    '.work-steps-h:hover{background:var(--hover);color:var(--text)}',
    '.work-steps-tick{flex:0 0 auto;width:14px;height:14px;border-radius:50%;display:inline-flex;align-items:center;',
    '  justify-content:center;font-size:9px;font-weight:700;color:#0f9c6f;background:rgba(16,168,120,.14)}',
    '.work-card.wbad .work-steps-tick{color:#d0525c;background:rgba(220,80,90,.14)}',
    '.work-steps-spin{flex:0 0 auto;width:11px;height:11px;margin:0 1.5px;border-radius:50%;',
    '  border:1.5px solid #4d6bfe;border-top-color:transparent;animation:wspin .8s linear infinite}',
    '@keyframes wspin{to{transform:rotate(360deg)}}',
    '.work-steps-title{flex:0 0 auto;font-weight:550;color:var(--text2)}',
    '.work-steps-last{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;opacity:.82}',
    '.work-chev{flex:0 0 auto;width:14px;height:14px;display:inline-flex;align-items:center;justify-content:center;',
    '  transition:transform .18s ease;opacity:.7}',
    '.work-steps.open .work-chev{transform:rotate(180deg)}',
    '.work-steps-body{display:none;margin-top:6px}',
    '.work-steps.open .work-steps-body{display:block}',
    '.work-list{display:flex;flex-direction:column;gap:1px;max-height:320px;overflow:auto;padding:4px;',
    '  border:1px solid var(--border);border-radius:10px;background:rgba(127,127,127,.045)}',
    '.wstep{display:flex;align-items:flex-start;gap:7px;font-size:11.5px;line-height:1.55;padding:5px 7px;',
    '  border-radius:7px;color:var(--text2);word-break:break-word}',
    '.wstep:hover{background:var(--hover)}',
    '.wstep-wrap{border-radius:7px}',
    '.wstep-wrap:hover{background:var(--hover)}',
    '.wstep-wrap>.wstep:hover{background:transparent}',
    '.wstep-hint{flex:0 0 auto;font-size:10px;line-height:1.5;color:var(--text2);background:var(--hover);',
    '  border:1px solid var(--border);border-radius:5px;padding:0 4px;white-space:nowrap;margin-top:1px}',
    '.wstep-detail{margin:0 7px 5px 32px;font-size:11px;color:var(--text2)}',
    '.wstep-detail summary{cursor:pointer;color:var(--accent);font-size:11px;line-height:1.7;user-select:none;outline:none}',
    '.wstep-detail pre{margin:4px 0 2px;padding:8px 9px;border:1px solid var(--border);border-radius:8px;',
    '  background:rgba(127,127,127,.06);font-family:ui-monospace,Consolas,monospace;font-size:10.5px;line-height:1.55;',
    '  color:var(--text);white-space:pre-wrap;word-break:break-word;max-height:240px;overflow:auto;user-select:text}',
    '.wstep-ico{flex:0 0 auto;min-width:18px;height:17px;padding:0 3px;margin-top:1px;box-sizing:border-box;',
    '  display:inline-flex;align-items:center;justify-content:center;border-radius:5px;background:var(--hover);',
    '  color:var(--text2);font-size:9px;line-height:1;font-family:ui-monospace,Consolas,monospace}',
    '.wstep-tool{flex:0 0 auto;color:var(--text);font-weight:550}',
    '.wstep-desc{flex:1 1 auto;min-width:0;color:var(--text2);word-break:break-word}',
    '.wstep.tool .wstep-ico{color:#4d6bfe;background:rgba(77,107,254,.12)}',
    '.wstep.guide{background:rgba(16,168,120,.13);color:#0f9c6f;font-weight:550}',
    '.wstep.guide .wstep-ico{color:#0f9c6f;background:rgba(16,168,120,.16)}',
    '.wstep.err{background:rgba(220,80,90,.1);color:#d0525c}',
    '.wstep.err .wstep-ico{color:#d0525c;background:rgba(220,80,90,.15)}',
    '.wstep.warn{background:rgba(240,170,60,.12);color:#b87916;font-weight:550}',
    '.wstep.warn .wstep-ico{color:#b87916;background:rgba(240,170,60,.2)}',
    '.work-ans{margin-top:10px;font-size:13.5px;line-height:1.8;color:var(--text);word-break:break-word}',
    '.work-err{margin-top:8px;font-size:12px;color:#d0525c;word-break:break-word}',
    '.work-entry{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--text2);',
    '  padding:6px 10px;border-radius:10px;background:var(--hover);margin-bottom:8px}',
    '.work-entry b{color:var(--text);font-weight:600}',
    '.work-entry button{border:0;background:transparent;color:var(--accent);cursor:pointer;font-size:12px;font-family:inherit}',
    '.work-qbtns{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:8px}',
    '.work-qbtn{border:1px solid var(--border);border-radius:8px;background:transparent;color:var(--text2);',
    '  cursor:pointer;font-family:inherit;font-size:11.5px;line-height:1.5;padding:3px 9px;transition:background .15s,color .15s,border-color .15s}',
    '.work-qbtn:hover{background:var(--hover);color:var(--text)}',
    '.work-qbtn.guide{color:#0f9c6f;border-color:rgba(16,168,120,.4)}',
    '.work-qbtn.guide:hover{background:rgba(16,168,120,.12)}',
    '.work-qbtn.danger:hover{color:#d0525c;border-color:rgba(220,80,90,.45);background:rgba(220,80,90,.08)}',
    '.work-bar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;max-width:800px;margin:0 auto 8px;padding:6px 10px;',
    '  border:1px solid var(--border);border-radius:10px;background:var(--card);font-size:12px;line-height:1.5;',
    '  color:var(--text2);box-shadow:var(--shadow)}',
    '.work-bar .wb-dot{flex:0 0 auto;width:8px;height:8px;border-radius:50%;background:#9aa0aa}',
    '.work-bar.run .wb-dot{background:#4d6bfe;box-shadow:0 0 0 3px rgba(77,107,254,.16);animation:wbPulse 1.2s ease-in-out infinite}',
    '@keyframes wbPulse{50%{opacity:.45}}',
    '.work-bar .wb-text{flex:1 1 220px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.work-bar .wb-seg{border:1px solid var(--border);border-radius:7px;background:transparent;color:var(--text2);',
    '  padding:2px 9px;font-size:11.5px;line-height:1.5;cursor:pointer;font-family:inherit}',
    '.work-bar .wb-seg.on{background:rgba(77,107,254,.14);border-color:rgba(77,107,254,.45);color:#4d6bfe;font-weight:600}',
    '.work-bar .wb-tip{font-size:11px;opacity:.75;white-space:nowrap}',
    '.work-steps-title,.work-steps-last,.work-q,.work-task{user-select:text}',
    '.work-question{margin-top:10px;padding:10px 12px;border:1px solid rgba(77,107,254,.45);border-radius:12px;background:rgba(77,107,254,.06)}',
    '.wq-title{font-size:12.5px;font-weight:650;color:var(--text);margin-bottom:4px;display:flex;align-items:center;gap:6px}',
    '.wq-title span{font-size:10.5px;font-weight:500;color:#4d6bfe;background:rgba(77,107,254,.14);padding:1px 6px;border-radius:20px}',
    '.wq-item{margin-top:8px}',
    '.wq-qtext{font-size:13px;color:var(--text);line-height:1.65;white-space:pre-wrap;word-break:break-word}',
    '.wq-detail{font-size:12px;color:var(--text2);line-height:1.65;margin-top:4px;white-space:pre-wrap;word-break:break-word;background:var(--hover);border-radius:8px;padding:8px 10px;max-height:220px;overflow:auto}',
    '.wq-opts{display:flex;flex-direction:column;gap:6px;margin-top:8px}',
    '.wq-opt{text-align:left;border:1px solid var(--border);border-radius:9px;background:var(--card);color:var(--text);padding:7px 10px;cursor:pointer;font-family:inherit;font-size:12.5px;line-height:1.5}',
    '.wq-opt:hover{border-color:rgba(77,107,254,.55)}',
    '.wq-opt.on{border-color:#4d6bfe;background:rgba(77,107,254,.12);color:#4d6bfe;font-weight:600}',
    '.wq-opt small{display:block;color:var(--text2);font-weight:400;font-size:11.5px;margin-top:2px}',
    '.wq-custom{width:100%;box-sizing:border-box;margin-top:7px;border:1px solid var(--border);border-radius:8px;background:var(--card);color:var(--text);padding:6px 9px;font-family:inherit;font-size:12px;outline:none}',
    '.wq-custom:focus{border-color:rgba(77,107,254,.55)}',
    '.wq-btns{display:flex;gap:8px;margin-top:9px;flex-wrap:wrap}',
    '.wq-btn{border:1px solid rgba(77,107,254,.45);border-radius:8px;background:rgba(77,107,254,.12);color:#4d6bfe;padding:4px 12px;font-size:12px;cursor:pointer;font-family:inherit;font-weight:600}',
    '.wq-btn.ghost{border-color:var(--border);background:transparent;color:var(--text2);font-weight:400}',
    '.work-deliverables{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}',
    '.work-deliv{display:inline-flex;align-items:center;gap:5px;border:1px solid rgba(16,168,120,.4);border-radius:9px;background:rgba(16,168,120,.08);color:#0f9c6f;padding:4px 9px;font-size:12px;cursor:pointer;font-family:inherit;max-width:100%;text-align:left;word-break:break-all}',
    '.work-deliv:hover{background:rgba(16,168,120,.16)}',
    '.work-deliv small{color:var(--text2);font-size:11px}',
    '.work-acard{margin-top:10px;border:1px solid var(--border);border-radius:12px;padding:10px 12px;background:linear-gradient(135deg,rgba(77,107,254,.08),rgba(16,168,120,.06))}',
    '.work-acard-h{display:flex;align-items:center;gap:6px;font-size:13px;font-weight:650;color:var(--text)}',
    '.work-acard-badge{margin-left:auto;font-size:10px;color:var(--text2);border:1px solid var(--border);border-radius:20px;padding:1px 7px;white-space:nowrap}',
    '.work-acard-brief{font-size:12px;color:var(--text2);line-height:1.6;margin-top:4px;white-space:pre-wrap;word-break:break-word}',
    '.work-acard-details{margin-top:6px;font-size:11.5px;color:var(--text2);line-height:1.6;white-space:pre-wrap;word-break:break-word;background:var(--hover);border-radius:8px;padding:6px 9px;max-height:200px;overflow:auto}',
    '.work-bar .wb-cmd{border:1px dashed var(--border);border-radius:7px;background:transparent;color:var(--text2);padding:2px 7px;font-size:11px;line-height:1.5;cursor:pointer;font-family:inherit}',
    '.work-bar .wb-cmd:hover{background:var(--hover);color:var(--text)}',
  ].join('\n');
  document.head.appendChild(st);
}

// —— 排队任务卡上的操作条（提前 / 延后 / 转引导 / 取消排队） ——
function queueActionsHtml(wk: string): string {
  const qi = S.q.findIndex((x: any) => keyOf(x) === wk);
  let h = '<div class="work-qbtns">';
  if (qi < 0) {
    h += '<span class="work-q">队列状态已变化，稍后自动刷新</span>';
  } else {
    if (qi > 0) h += '<button type="button" class="work-qbtn" onclick="window.__dfyWork.moveQueued(\'' + wk + '\',-1)">↑ 提前</button>';
    if (qi < S.q.length - 1) h += '<button type="button" class="work-qbtn" onclick="window.__dfyWork.moveQueued(\'' + wk + '\',1)">↓ 延后</button>';
    if (S.cur && S.steer && S.key) {
      h += '<button type="button" class="work-qbtn guide" onclick="window.__dfyWork.guideQueued(\'' + wk + '\')" title="不排队了，立刻并进正在跑的这轮改方向">↳ 转引导</button>';
    }
    h += '<button type="button" class="work-qbtn danger" onclick="window.__dfyWork.cancelQueued(\'' + wk + '\')">✕ 取消排队</button>';
  }
  h += '</div>';
  return h;
}

// —— 任务块的 HTML（由 legacy 的 render() 调） ——
export function bubble(m: any): string {
  ensureSkin(); // 首次加载历史会话时没经过 intercept，必须在这里也补上样式，否则步骤全部平铺展开、收不回去
  const w = m && m.w ? m.w : {};
  const st = w.state || 'queue';
  const label = st === 'run' ? '运行中' : st === 'queue' ? '排队中' : st === 'stopped' ? '已停止'
    : st === 'err' ? '出错' : '完成';
  const cls = st === 'err' ? 'wbad' : st === 'stopped' ? 'wbad' : st === 'done' ? 'wok' : 'wrun';
  const wk = keyOf(m);
  let h = '<div class="work-card ' + cls + '" data-wk="' + esc(wk) + '">';
  h += '<div class="work-h"><span class="work-ico">🎯</span><span class="work-task">' + esc(w.task || '') + '</span>';
  h += '<span class="work-st">' + label + (w.ms ? ' · ' + (w.ms / 1000).toFixed(1) + 's' : '') + '</span></div>';
  if (w.qnote) h += '<div class="work-q">' + esc(w.qnote) + '</div>';
  if (st === 'queue') h += queueActionsHtml(wk);
  const steps = w.steps || [];
  if (steps.length) {
    const last = steps[steps.length - 1] || {};
    const open = !!OPEN.get(wk);
    const n = steps.length;
    const icon = st === 'run'
      ? '<span class="work-steps-spin"></span>'
      : '<span class="work-steps-tick">' + (st === 'err' ? '!' : st === 'stopped' ? '■' : '✓') + '</span>';
    let title = st === 'run' ? ('执行中 · 已完成 ' + n + ' 步')
      : st === 'stopped' ? ('已停止 · 已执行 ' + n + ' 步')
      : st === 'err' ? ('已执行 ' + n + ' 步') : ('已完成 ' + n + ' 步');
    if (st === 'run') {
      if (w.phase === 'compacting') title += ' · 压缩上下文中…';
      else if (Number(w.activity || 0) >= 45) title += ' · 等待模型响应 ' + Math.floor(Number(w.activity)) + ' 秒';
    }
    const hint = st === 'run' ? esc(last.t || '') : '';
    h += '<div class="work-steps' + (open ? ' open' : '') + '" data-wk="' + esc(wk) + '">'
      + '<button type="button" class="work-steps-h" onclick="window.__dfyWork.toggleSteps(this)" title="点开查看执行步骤">'
      + icon + '<span class="work-steps-title">' + title + '</span>'
      + (hint ? '<span class="work-steps-last">最近：' + hint + '</span>' : '<span class="work-steps-last"></span>')
      + '<span class="work-chev"><svg viewBox="0 0 12 12" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M3 4.5 6 7.5 9 4.5"/></svg></span>'
      + '</button>'
      + '<div class="work-steps-body" onscroll="window.__dfyWork.rememberScroll(this)"><div class="work-list">';
    steps.forEach((s: any, si: number) => {
      const p = stepParts(s);
      const dkey = wk + ':' + si;
      h += '<div class="wstep-wrap">'
        + '<div class="wstep ' + esc(p.k) + '" title="' + esc(s && s.t || '') + '">'
        + '<span class="wstep-ico">' + esc(p.ico) + '</span>'
        + '<span class="wstep-tool">' + esc(p.label) + '</span>'
        + (s && s.hint ? '<span class="wstep-hint">' + esc(s.hint) + '</span>' : '')
        + (p.desc ? '<span class="wstep-desc">' + esc(p.desc) + '</span>' : '')
        + '</div>'
        + (s && s.detail
          ? '<details class="wstep-detail"' + (CODE_OPEN.has(dkey) ? ' open' : '') + ' data-dkey="' + esc(dkey) + '"'
            + ' ontoggle="window.__dfyWork.toggleCodeDetail(this)"><summary>查看这一步的代码</summary>'
            + '<pre>' + esc(s.detail) + '</pre></details>'
          : '')
        + '</div>';
    });
    h += '</div></div></div>';
  } else if (st === 'run') {
    h += '<div class="work-q">启动内核…</div>';
  }
  if (w.question && w.question.requestId) h += questionHtml(w.question);
  const AC = splitActionCard(String(w.answer || ''));
  if (AC.text) h += '<div class="work-ans">' + md(AC.text) + '</div>';
  if (AC.card) h += actionCardHtml(AC.card);
  if (Array.isArray(w.deliverables) && w.deliverables.length) h += deliverablesHtml(w.deliverables);
  if (w.error) h += '<div class="work-err">' + esc(w.error) + '</div>';
  if (w.answer && st !== 'run' && st !== 'queue') {
    const MA = (window as any).__dfyMsgAct;
    if (MA && typeof MA.actionsHtml === 'function') {
      try { h += MA.actionsHtml(m); } catch { /* 动作栏失败不影响卡片 */ }
    }
  }
  h += '</div>';
  return h;
}

// —— 发送入口：legacy 的 send() 最先问这里要不要接管 ——
export function intercept(text: string, opts?: { mode?: Follow }): boolean {
  if (!S.mode) return false;
  const t = (text || '').trim();
  if (!t) return false;
  ensureSkin();
  submit(t, opts && opts.mode);
  return true;
}

function submit(text: string, mode?: Follow) {
  const H = host();
  if (!H) return;
  S.stats.sent++;
  const now = Date.now();
  const item: any = {
    role: 'work',
    ts: now,
    w: { task: text, state: 'queue', steps: [], answer: '', error: '', ms: 0, jid: '', cursor: 0, sid: '', qnote: '',
      wk: 'w' + now.toString(36) + Math.random().toString(36).slice(2, 6) },
  };
  // 用户消息先落到消息流，无论后续是排队、引导还是失败回退都有记录
  H.msgs.push({ role: 'user', content: text, ts: now });
  if (S.cur) {
    const m: Follow = mode || S.follow;
    if (m === 'guide') {
      if (S.steer && S.key) {
        H.render();
        H.save();
        void sendGuide(item, text);
        return;
      }
      if (S.steer) {
        // 任务刚提交、内核 key 还没回来：先攒着，key 一到立刻送进去
        S.pendingGuides.push({ item, text });
        S.cur.w.qnote = '收到引导，内核就绪后立刻送进去：' + text.slice(0, 28);
        H.render();
        H.save();
        return;
      }
      // 内核不支持实时引导时退化成插队，界面写清楚
      S.stats.guided++;
      S.q.unshift(item);
      refreshQueue();
      item.w.qnote = '内核不支持实时引导，已插队：这一步跑完立刻办';
      H.msgs.push(item);
    } else {
      S.stats.queued++;
      S.q.push(item);
      refreshQueue();
      H.msgs.push(item);
    }
    H.render();
    H.save();
    return;
  }
  S.q.push(item);
  refreshQueue();
  H.msgs.push(item);
  H.render();
  H.save();
  void pump();
}

/** 队列位次每次变化都重算所有排队项的提示，避免旧项还写着老名次。 */
function refreshQueue(): void {
  S.q.forEach((it: any, i: number) => {
    if (!it.w) it.w = {};
    it.w.state = 'queue';
    it.w.qnote = i === 0 ? '排队中 · 下一个就办' : ('排队中 · 前面还有 ' + i + ' 个');
  });
  paintWorkBar();
}

function findQueued(wk: string): number {
  return S.q.findIndex((x: any) => keyOf(x) === wk);
}

function dropQueuedCard(it: any, dropUser?: boolean): void {
  const H = host();
  if (!H || !H.msgs) return;
  const mi = H.msgs.indexOf(it);
  if (mi < 0) return;
  const prev = mi > 0 ? H.msgs[mi - 1] : null;
  H.msgs.splice(mi, 1);
  if (dropUser && prev && prev.role === 'user' && String(prev.content) === String(it.w.task)) {
    const pi = H.msgs.indexOf(prev);
    if (pi >= 0) H.msgs.splice(pi, 1);
  }
}

export function moveQueued(wk: string, dir: number): void {
  const i = findQueued(wk);
  if (i < 0) return;
  const j = i + (dir < 0 ? -1 : 1);
  if (j < 0 || j >= S.q.length) return;
  const t = S.q[i];
  S.q[i] = S.q[j];
  S.q[j] = t;
  refreshQueue();
  const H = host();
  // 队列调整后按新顺序重排消息流里的队列卡片，界面顺序跟实际执行顺序一致
  if (H && H.msgs) {
    const cards = S.q.map((x: any) => x);
    const idxs = cards.map((c: any) => H.msgs.indexOf(c)).filter((n: number) => n >= 0).sort((a: number, b: number) => a - b);
    idxs.forEach((pos: number, k: number) => { H.msgs[pos] = cards[k]; });
  }
  if (H) { H.render(); H.save(); }
}

export function cancelQueued(wk: string): void {
  const i = findQueued(wk);
  if (i < 0) return;
  const it = S.q.splice(i, 1)[0];
  dropQueuedCard(it, true);
  refreshQueue();
  const H = host();
  if (H) { H.render(); H.save(); }
  toast('已取消这条排队任务');
}

export function guideQueued(wk: string): void {
  const i = findQueued(wk);
  if (i < 0) return;
  if (!(S.cur && S.steer && S.key)) { toast('当前没有可引导的运行中任务'); return; }
  const it = S.q.splice(i, 1)[0];
  // 只撤掉排队卡片，保留用户那条消息；转成引导进当前任务
  dropQueuedCard(it, false);
  refreshQueue();
  const H = host();
  if (H) { H.render(); H.save(); }
  void sendGuide(it, String(it.w.task || ''));
}

/** 把一条引导送进当前常驻内核；失败不丢消息，退回队列最前面。 */
function sendGuide(item: any, text: string): void {
  const H = host();
  const cur = S.cur;
  const token = S.token;
  if (!H || !cur) return;
  if (!(S.steer && S.key)) {
    S.q.unshift(item);
    refreshQueue();
    item.w.qnote = '内核暂时不支持实时引导，已改为插队';
    H.msgs.push(item);
    H.render();
    H.save();
    return;
  }
  cur.w.qnote = '引导送达中…';
  paintWorkBar();
  if (!patchCard(cur)) H.render();
  const key = S.key;
  call('dshwork_steer', key, text).then((r: any) => {
    if (token !== S.token) return;
    if (r && r.ok) {
      S.stats.guided++;
      if (S.cur === cur) cur.w.qnote = '引导已送达：当前这一步跑完，立刻按新指令改向';
    } else {
      const why = (r && r.error) || '内核无响应';
      S.q.unshift(item);
      refreshQueue();
      item.w.qnote = '引导没送进去（' + why + '），已改为插队 · 下一个就办';
      H.msgs.push(item);
    }
    if (S.cur === cur) patchCard(cur);
    H.render();
    H.save();
    paintWorkBar();
  }).catch((e: any) => {
    if (token !== S.token) return;
    const why = String((e && e.message) || e);
    S.q.unshift(item);
    refreshQueue();
    item.w.qnote = '引导没送进去（' + why + '），已改为插队 · 下一个就办';
    H.msgs.push(item);
    if (S.cur === cur) cur.w.qnote = '引导没送进去，已改为插队';
    H.render();
    H.save();
    paintWorkBar();
  });
}

function flushPendingGuides(): void {
  if (!S.pendingGuides.length) return;
  if (S.cur && S.key && S.steer) {
    const list = S.pendingGuides.splice(0);
    list.forEach((g) => sendGuide(g.item, g.text));
    return;
  }
  if (!S.cur) {
    const H = host();
    const list = S.pendingGuides.splice(0);
    if (!list.length) return;
    list.forEach((g) => { S.q.push(g.item); if (H && H.msgs) H.msgs.push(g.item); });
    refreshQueue();
    if (H) { H.render(); H.save(); }
  }
}

async function pump(): Promise<void> {
  if (S.cur || !S.q.length) return;
  const it = S.q.shift();
  S.cur = it;
  const token = ++S.token;
  S.key = '';
  it.w.qnote = '';
  it.w.state = 'run';
  refreshQueue();
  const H = host();
  H.render();
  H.save();
  const chat = H.chat || {};
  // 用内核 key 续同一个会话（workKey 是内核侧稳定 key；旧数据只有 workSid 时由后端兼容剥前缀找回）
  const sid = chat.workKey || chat.workSid || '';
  try {
    const r = await call('dshwork_run', it.w.task, sid);
    if (token !== S.token || S.cur !== it) {
      // 提交请求还在路上时用户已按停止：任务一旦返回 id 立刻补刀取消，绝不让它继续跑
      try {
        if (r && r.ok && r.id) await call('dshwork_cancel_session', r.key || sid || '', r.id);
      } catch { /* ignore */ }
      return;
    }
    if (!r || !r.ok) {
      it.w.state = 'err';
      it.w.error = (r && r.error) || '起不来';
      S.stats.err++;
    } else {
      it.w.jid = r.id;
      if (r.sid) { it.w.sid = r.sid; chat.workSid = r.sid; }
      if (r.key) {
        S.key = r.key;
        chat.workKey = r.key;
      }
      H.save();
      flushPendingGuides();
      for (;;) {
        await sleep(700);
        if (token !== S.token || S.cur !== it) return;
        let p: any = null;
        try {
          p = await callPoll('dshwork_poll', r.id, it.w.cursor);
        } catch (e: any) {
          if (token !== S.token || S.cur !== it) return;
          it.w.state = 'err';
          it.w.error = '查询任务状态失败（已重试 3 次）：' + String((e && e.message) || e);
          S.stats.err++;
          break;
        }
        if (token !== S.token || S.cur !== it) return;
        if (!p || !p.ok) {
          it.w.state = 'err';
          it.w.error = (p && p.error) || '查不到这个任务';
          S.stats.err++;
          break;
        }
        // [v2 longtask] 长任务进度：已耗时 / 当前阶段（thinking/tool/compacting）/ 距最近一次事件秒数
        it.w.elapsed = Number(p.elapsed_s || 0);
        it.w.phase = String(p.phase || '');
        it.w.activity = Number(p.activity_s || 0);
        it.w.compacts = Number(p.compacts || 0);
        if (p.sid) it.w.sid = p.sid;
        let dirty = false;
        if (p.steps && p.steps.length) {
          it.w.steps = it.w.steps.concat(p.steps);
          it.w.cursor = p.cursor;
          dirty = true;
          if (p.steps.some((s: any) => s && s.k === 'guide') && String(it.w.qnote || '').indexOf('引导已送达') === 0) {
            it.w.qnote = '';
          }
        }
        if (typeof p.answer === 'string' && p.answer && p.answer !== it.w.answer) {
          it.w.answer = p.answer;
          dirty = true;
        }
        // 问答卡片显示期间不要每 700ms 重画，否则用户勾的选项/输入的自定义回答会被冲掉
        const oldQ = (it.w.question && it.w.question.requestId) || '';
        const newQ = (p.question && p.question.requestId) || '';
        if (oldQ !== newQ) {
          it.w.question = p.question || null;
          dirty = true;
        }
        if (Array.isArray(p.deliverables)) {
          const oldD = JSON.stringify(it.w.deliverables || []);
          const newD = JSON.stringify(p.deliverables);
          if (oldD !== newD) { it.w.deliverables = p.deliverables; dirty = true; }
        }
        // 只重画这张任务卡：不整屏重画 → 用户展开的步骤面板/滚动位置不被打断
        if (dirty && !patchCard(it)) H.render();
        paintWorkBar();
        if (p.state && p.state !== 'run') {
          if (p.stopped) {
            it.w.state = 'stopped';
            it.w.error = '';
            it.w.qnote = '已按停止中止，不再继续执行';
            it.w.question = null;
            it.w.ms = p.ms || it.w.ms || 0;
          } else {
            it.w.state = p.error ? 'err' : 'done';
            it.w.error = p.error || '';
            it.w.ms = p.ms || 0;
            if (p.error) S.stats.err++; else S.stats.done++;
          }
          if (p.sid) {
            chat.workSid = p.sid;
            H.save();
          }
          break;
        }
      }
    }
  } catch (e: any) {
    if (token !== S.token || S.cur !== it) return;
    it.w.state = 'err';
    it.w.error = String((e && e.message) || e);
    S.stats.err++;
  }
  if (token !== S.token || S.cur !== it) return;
  S.cur = null;
  S.key = '';
  flushPendingGuides();
  H.render();
  H.save();
  paintWorkBar();
  // 这一轮的活进记忆（跟普通对话同一个提炼口）。
  // 答案在 w.answer 卡片里，不是 assistant 消息；显式拼一条一问一答喂给提炼器，
  // 否则只看得到用户任务、提炼不到这轮的结论（M1）。
  try {
    const R = (window as any).__dfyReflectOnce;
    if (typeof R === 'function') {
      R('dsh', {
        msgs: [
          { role: 'user', content: it.w.task || '' },
          { role: 'assistant', content: it.w.answer || '' },
        ],
      });
    }
  } catch (e) {
    /* 提炼失败不影响主流程 */
  }
  void pump();
}

// —— 模式开关 ——
function paintBtn() {
  const b = byId('wbBtn');
  if (!b) return;
  b.classList.toggle('on', S.mode);
  b.textContent = S.mode ? '工作模式（已开）' : '工作模式';
  b.title = S.mode
    ? '工作模式：这轮交给本机任务内核动手干，步骤直接显示在对话里。再点一次回到普通聊天'
    : '工作模式：打开后能读文件、跑命令、查资料，步骤就显示在对话里';
}

// —— 输入框上方的工作模式状态条：运行状态 + 队列数 + 发送方式切换 ——
function ensureWorkBar(): HTMLElement | null {
  const old = byId('workBar');
  if (!S.mode) { if (old) old.remove(); return null; }
  if (old) return old;
  const area = document.querySelector('.input-area');
  const box = area ? area.querySelector('.box') : null;
  if (!area || !box) return null;
  const bar = document.createElement('div');
  bar.id = 'workBar';
  bar.className = 'work-bar';
  bar.innerHTML = '<span class="wb-dot"></span><span class="wb-text"></span>' +
    '<button type="button" class="wb-seg" data-f="queue" onclick="window.__dfyWork.setFollowUi(\'queue\')" title="正在运行时新消息排在这轮后面，按顺序办">列队</button>' +
    '<button type="button" class="wb-seg" data-f="guide" onclick="window.__dfyWork.setFollowUi(\'guide\')" title="正在运行时新消息并进当前这轮，当前工具跑完立刻改向">引导</button>' +
    '<button type="button" class="wb-cmd" onclick="window.__dfyWork.insertCmd(\'/plan\')" title="计划模式：先出方案让你审批，再动手">/plan</button>' +
    '<button type="button" class="wb-cmd" onclick="window.__dfyWork.insertCmd(\'/goal\')" title="设定/查看目标">/goal</button>' +
    '<button type="button" class="wb-cmd" onclick="window.__dfyWork.insertCmd(\'/compact\')" title="压缩会话上下文">/compact</button>' +
    '<span class="wb-tip">Ctrl+Enter 临时切换 · 支持 /plan /goal /compact /permission</span>';
  area.insertBefore(bar, box);
  return bar;
}

function paintWorkBar(): void {
  syncStopHook();
  const bar = ensureWorkBar();
  if (!bar) return;
  const txt = bar.querySelector('.wb-text') as HTMLElement | null;
  const running = !!S.cur;
  const stepsN = running && S.cur.w && S.cur.w.steps ? S.cur.w.steps.length : 0;
  let s = '';
  if (running) {
    const task = String((S.cur.w && S.cur.w.task) || '').replace(/\s+/g, ' ').slice(0, 28);
    const elapsed = Number((S.cur.w && S.cur.w.elapsed) || 0);
    const phase = String((S.cur.w && S.cur.w.phase) || '');
    const act = Number((S.cur.w && S.cur.w.activity) || 0);
    s = '正在执行：' + task + (stepsN ? '（' + stepsN + ' 步）' : '');
    if (elapsed >= 5) s += ' · 已 ' + Math.floor(elapsed) + ' 秒';
    if (phase === 'compacting') s += ' · 压缩上下文中…';
    else if (act >= 45) s += ' · 等待模型响应（' + Math.floor(act) + ' 秒无新动静）';
    if (S.q.length) s += ' · 排队 ' + S.q.length + ' 条';
    if (S.pendingGuides.length) s += ' · 引导待送入 ' + S.pendingGuides.length;
  } else if (S.q.length) {
    s = '工作模式 · 准备执行，队列 ' + S.q.length + ' 条';
  } else {
    s = '工作模式 · 空闲';
  }
  if (txt) txt.textContent = s;
  bar.classList.toggle('run', running);
  bar.querySelectorAll('.wb-seg').forEach((b: any) => {
    b.classList.toggle('on', b.getAttribute('data-f') === S.follow);
  });
}

let _stopBorrowed = false;
function syncStopHook(): void {
  const w = window as any;
  const on = !!(S.cur || S.q.length || S.pendingGuides.length);
  if (on) {
    if (!_stopBorrowed || w.__dfyStopHook !== stopAll) {
      if (typeof w.__dfyStopShow === 'function') w.__dfyStopShow(true, stopAll);
      _stopBorrowed = true;
    }
  } else if (_stopBorrowed) {
    if (typeof w.__dfyStopShow === 'function') w.__dfyStopShow(false);
    _stopBorrowed = false;
  }
}

/** 停止按钮最高权限：只停当前窗口/会话的运行中任务、排队、引导和挂起问答。 */
export function stopAll(): void {
  const H = host();
  const chat = (H && H.chat) ? H.chat : {};
  const cur = S.cur;
  const key = String(S.key || chat.workKey || chat.workSid || '');
  const jid = (cur && cur.w && cur.w.jid) ? String(cur.w.jid) : '';
  S.token++;
  const markStopped = (it: any, note: string): void => {
    if (!it || !it.w) return;
    it.w.state = 'stopped';
    it.w.error = '';
    it.w.qnote = note;
    it.w.question = null;
  };
  markStopped(cur, '已按停止中止，不再继续执行任何操作');
  const queued = S.q.splice(0);
  queued.forEach((it: any) => markStopped(it, '已停止（队列已清空）'));
  const guides = S.pendingGuides.splice(0);
  guides.forEach((g: any) => markStopped(g.item, '已停止（引导已作废）'));
  S.cur = null;
  S.key = '';
  S.qdata = {};
  if (H) {
    H.render();
    H.save();
  }
  refreshQueue();
  if (jid || key) {
    call('dshwork_cancel_session', key, jid).then((r: any) => {
      if (r && r.ok === false) toast('停止请求返回问题：' + ((r && r.error) || '无响应'));
    }).catch((e: any) => {
      toast('停止请求发送失败：' + String((e && e.message) || e));
    });
  }
  toast('已停止当前窗口的全部任务');
}

export function setFollowUi(v: Follow): void {
  if (v !== 'queue' && v !== 'guide') return;
  void setFollow(v);
  paintWorkBar();
  try {
    const f = (window as any).wfPaint;
    if (typeof f === 'function') f();
  } catch { /* 设置页不在前台也不影响 */ }
}

export function isOn(): boolean {
  return S.mode;
}

export function toggle(): boolean {
  S.mode = !S.mode;
  paintBtn();
  paintWorkBar();
  // 每次开工作模式都重新问一次内核能力（页面加载早于 pywebview 桥时探不到）
  if (S.mode) void probe();
  const H = host();
  const chat = H && H.chat;
  if (chat) {
    if (S.mode) {
      chat.work = true;
      // 重新打开工作模式时不要续用上次遗留的 DSH 会话，避免把旧任务上下文带进新问题
      delete chat.workKey;
      delete chat.workSid;
    } else {
      delete chat.work;
      delete chat.workKey;
      delete chat.workSid;
    }
    H.save();
  }
  if (S.mode) {
    const e = byId('msgs');
    if (e) {
      const d = document.createElement('div');
      d.className = 'msg tool-row';
      d.innerHTML = '<div class="body"><div class="work-entry">🎯 <b>工作模式已开</b>' +
        '<span>接下来每条都交给本机任务内核办，它读文件、跑命令、查资料的每一步都显示在对话里；边跑边发消息可以插话</span></div></div>';
      e.appendChild(d);
      e.scrollTop = e.scrollHeight;
    }
  }
  return S.mode;
}

// 新工作任务 = 开一个工作模式会话
export function newChat(): void {
  const w = window as any;
  if (typeof w.newChat === 'function') w.newChat('');
  S.mode = true;
  paintBtn();
  paintWorkBar();
  const H = host();
  if (H && H.chat) {
    H.chat.work = true;
    H.save();
  }
  const e = byId('msgs');
  if (e) {
    const d = document.createElement('div');
    d.className = 'msg tool-row';
    d.innerHTML = '<div class="body"><div class="work-entry">🎯 <b>新工作任务</b>' +
      '<span>直接把活写在下面发出来，比如「看一下 G:\\dafeiyu\\data\\cron_jobs.json 里有几个任务」。跑的时候还能继续发：默认排在这轮后面，按住 Ctrl 发送就并进正在跑的这一轮、立刻改方向</span></div></div>';
    e.appendChild(d);
  }
}

// 切会话时同步模式
export function sync(chat: any): void {
  S.mode = !!(chat && chat.work);
  S.key = (chat && chat.workKey) || '';
  paintBtn();
  paintWorkBar();
  // 重启/刷新后磁盘上遗留的排队中/运行中任务块会永远卡住：
  // 当前会话加载时把它们重新放回队列接着跑（运行中被打断的清掉旧进度重跑）。
  try {
    const H = host();
    if (!H || !H.msgs || H.chat !== chat || S.cur || S.q.length) return;
    const pending: any[] = [];
    const resumed: any[] = [];
    H.msgs.forEach((m: any) => {
      if (!m || m.role !== 'work' || !m.w) return;
      const st = m.w.state;
      if (st === 'run') {
        // 上次运行到一半进程没了：清掉半截进度重新执行，别让卡片永远停在「运行中」
        m.w.state = 'queue';
        m.w.jid = ''; m.w.cursor = 0; m.w.steps = []; m.w.answer = ''; m.w.error = ''; m.w.ms = 0;
        m.w.qnote = '上次被打断，自动重新执行';
        pending.push(m);
        resumed.push(m);
      } else if (st === 'queue' && !m.w.jid && !(m.w.steps && m.w.steps.length)) {
        pending.push(m);
      }
    });
    if (!pending.length) return;
    pending.forEach((m: any) => {
      if (!m.w.wk) m.w.wk = 'w' + Number(m.ts || Date.now()).toString(36) + Math.random().toString(36).slice(2, 6);
      S.q.push(m);
    });
    refreshQueue();
    resumed.forEach((m: any) => {
      const rank = S.q.indexOf(m);
      m.w.qnote = '上次被打断，自动重新执行 · ' + (rank <= 0 ? '下一个就办' : '前面还有 ' + rank + ' 个');
    });
    paintWorkBar();
    H.render();
    H.save();
    setTimeout(() => { void pump(); }, 60);
  } catch (e) { /* 恢复排队失败不影响界面 */ }
}

// 探测内核是否支持实时引导（常驻模式）
// 页面刚加载时 pywebview 桥可能还没注入，一次失败不能就此认定"不支持"，
// 否则引导会一直退化成插队。这里带重试。
export async function probe(): Promise<void> {
  for (let i = 0; i < 4; i++) {
    try {
      const r = await call('dsh_mode_info');
      if (r && r.ok) {
        S.steer = !!r.steer;
        return;
      }
    } catch (e) {
      /* 桥还没好，等一会儿再试 */
    }
    await sleep(700);
  }
  S.steer = false;
}

// 设置页的跟进行为
export async function loadFollow(): Promise<void> {
  try {
    const v = await call('load_setting', 'workFollow');
    if (v === 'guide' || v === 'queue') S.follow = v;
  } catch (e) {
    /* 读不到就用默认 */
  }
  paintWorkBar();
}

export async function setFollow(v: Follow): Promise<void> {
  S.follow = v;
  try {
    await call('save_setting', 'workFollow', v);
  } catch (e) {
    /* 存不上也不拦 */
  }
}

export function follow(): Follow {
  return S.follow;
}

let _restoreRaf = 0;
function scheduleRestore(): void {
  if (_restoreRaf) return;
  const raf = (window as any).requestAnimationFrame || ((f: any) => setTimeout(f, 16));
  _restoreRaf = raf(() => {
    _restoreRaf = 0;
    restoreStepsIn(byId('msgs'));
  });
}
function watchMsgs(): void {
  const box = byId('msgs');
  if (!box) { setTimeout(watchMsgs, 400); return; }
  try {
    // #msgs 整屏重画（paintAll/legacy render）后，把各任务块展开状态和步骤滚动位置还原
    new MutationObserver(scheduleRestore).observe(box, { childList: true });
  } catch (e) { /* 老环境没有 MutationObserver 也不影响点击展开 */ }
  scheduleRestore();
}

export function pickOpt(btn: HTMLElement | null): void {
  if (!btn) return;
  const item = btn.closest('.wq-item') as HTMLElement | null;
  if (!item) return;
  const multi = item.getAttribute('data-multi') === '1';
  if (multi) {
    btn.classList.toggle('on');
  } else {
    item.querySelectorAll('.wq-opt').forEach((b: any) => b.classList.remove('on'));
    btn.classList.add('on');
  }
}

export function submitQuestion(btn: HTMLElement | null): void {
  if (!btn) return;
  const box = btn.closest('.work-question') as HTMLElement | null;
  if (!box) return;
  const reqId = box.getAttribute('data-req') || '';
  const qs = S.qdata[reqId] || [];
  const answers: any[] = [];
  box.querySelectorAll('.wq-item').forEach((el: any) => {
    const qi = parseInt(el.getAttribute('data-qi') || '-1', 10);
    const q = qs[qi];
    if (!q) return;
    const opts = Array.isArray(q.options) ? q.options : [];
    const selected: string[] = [];
    el.querySelectorAll('.wq-opt.on').forEach((b: any) => {
      const oi = parseInt(b.getAttribute('data-oi') || '-1', 10);
      const op = opts[oi];
      if (op && op.label && selected.indexOf(op.label) < 0) selected.push(String(op.label));
    });
    const inp = el.querySelector('.wq-custom') as HTMLInputElement | null;
    const custom = inp ? String(inp.value || '').trim() : '';
    const a: any = { id: String(q.id || ''), selected };
    if (custom) a.custom = custom;
    answers.push(a);
  });
  if (!answers.length) { toast('没有可提交的问答'); return; }
  box.querySelectorAll('button').forEach((b: any) => { b.disabled = true; });
  box.style.opacity = '0.65';
  call('dshquestion_answer', reqId, answers).then((r: any) => {
    if (r && r.ok) {
      toast('已提交回答，内核继续执行');
      const cur = S.cur;
      if (cur) cur.w.qnote = '已回答，内核继续执行…';
    } else {
      box.querySelectorAll('button').forEach((b: any) => { b.disabled = false; });
      box.style.opacity = '';
      toast('回答没送进去：' + ((r && r.error) || '无响应'));
    }
  }).catch((e: any) => {
    box.querySelectorAll('button').forEach((b: any) => { b.disabled = false; });
    box.style.opacity = '';
    toast('回答没送进去：' + String((e && e.message) || e));
  });
}

export function cancelQuestion(btn: HTMLElement | null): void {
  if (!btn) return;
  const box = btn.closest('.work-question') as HTMLElement | null;
  if (!box) return;
  const reqId = box.getAttribute('data-req') || '';
  box.querySelectorAll('button').forEach((b: any) => { b.disabled = true; });
  box.style.opacity = '0.65';
  call('dshquestion_cancel', reqId).then((r: any) => {
    if (r && r.ok) toast('已跳过这个问题');
    else toast('取消失败：' + ((r && r.error) || '无响应'));
  }).catch((e: any) => {
    toast('取消失败：' + String((e && e.message) || e));
  });
}

export function openFile(el: HTMLElement | null): void {
  if (!el) return;
  let p = el.getAttribute('data-p') || '';
  try { p = decodeURIComponent(p); } catch { /* 保留原值 */ }
  if (!p) return;
  call('dshwork_open_file', p).then((r: any) => {
    if (!r || !r.ok) toast('打不开文件：' + ((r && r.error) || '无响应'));
  }).catch((e: any) => { toast('打不开文件：' + String((e && e.message) || e)); });
}

export function insertCmd(cmd: string): void {
  const el = document.querySelector('.input-area textarea, .input-area input[type="text"]') as HTMLTextAreaElement | null;
  if (!el) { toast('先把光标放到工作模式输入框，再输入 ' + cmd); return; }
  const v = String(el.value || '');
  el.value = v.trim() ? (v.replace(/\s+$/, '') + ' ' + cmd + ' ') : (cmd + ' ');
  el.focus();
  try { el.dispatchEvent(new Event('input', { bubbles: true })); } catch { /* ignore */ }
}

export function install(): void {
  ensureSkin();
  const w = window as any;
  w.__dfyWork = {
    intercept, bubble, toggle, newChat, sync, probe, isOn, follow, setFollow, loadFollow,
    setFollowUi, moveQueued, cancelQueued, guideQueued, stopAll,
    toggleSteps, toggleCodeDetail, rememberScroll, restoreSteps: () => restoreStepsIn(byId('msgs')),
    pickOpt, submitQuestion, cancelQuestion, openFile, insertCmd,
    stats: S.stats, qlen: () => S.q.length, running: () => !!S.cur,
    canSteer: () => S.steer,
    version: '1.4.0',
  };
  watchMsgs();
  void probe();
}