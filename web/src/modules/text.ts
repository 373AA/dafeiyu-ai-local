// 时间与文本格式化：从 legacy-app.js 顶部原样搬出（行为零改动）。
// 这些是被渲染层到处调用的纯函数，挂到 window 上让 legacy 里的 esc()/md()/timeUI() 直接解析到。
// 单独成模块的价值：以后聊天内核、工具调用轨迹渲染都能直接 import，不用再依赖全局。

const _p = (n: number) => String(n).padStart(2, '0');

export function _hms(ts: number): string {
  const d = new Date(ts);
  return _p(d.getHours()) + ':' + _p(d.getMinutes());
}

export function _dayGap(ts: number): number {
  const a = new Date(ts), b = new Date();
  a.setHours(0, 0, 0, 0);
  b.setHours(0, 0, 0, 0);
  return Math.round((b.getTime() - a.getTime()) / 86400000);
}

/** 时段：只用在深夜/凌晨这类有意义的场合 */
export function _seg(ts: number): string {
  const h = new Date(ts).getHours();
  if (h < 6) return '凌晨';
  if (h >= 23) return '深夜';
  if (h < 11) return '早上';
  if (h >= 18) return '晚上';
  return '';
}

/** 给模型看的：今天 / 昨天 深夜 / 3天前 / 11-01。故意不带钟点，防止模型跟着报时。 */
export function timeTag(ts: number): string {
  if (!ts) return '';
  const n = _dayGap(ts), d = new Date(ts), Y = new Date().getFullYear();
  const md = (d.getMonth() + 1) + '-' + _p(d.getDate());
  const s = _seg(ts), sg = s ? ' ' + s : '';
  if (n === 0) return '今天' + sg;
  if (n === 1) return '昨天' + sg;
  if (n === 2) return '前天' + sg;
  if (n > 2 && n < 7) return n + '天前' + sg;
  return (d.getFullYear() === Y ? md : d.getFullYear() + '-' + md) + sg;
}

/** 界面上显示的：12:48 / 昨天 23:40 / 11月1日 23:40 */
export function timeUI(ts: number): string {
  if (!ts) return '';
  const n = _dayGap(ts), d = new Date(ts);
  if (n === 0) return _hms(ts);
  if (n === 1) return '昨天 ' + _hms(ts);
  if (n < 7) return (d.getMonth() + 1) + '月' + d.getDate() + '日 ' + _hms(ts);
  return (d.getFullYear() === new Date().getFullYear() ? '' : d.getFullYear() + '年')
    + (d.getMonth() + 1) + '月' + d.getDate() + '日';
}

export function timeFull(ts: number): string {
  if (!ts) return '';
  const d = new Date(ts);
  return d.getFullYear() + '-' + _p(d.getMonth() + 1) + '-' + _p(d.getDate())
    + ' ' + _hms(ts) + ':' + _p(d.getSeconds());
}

/** 粗相似度：中文按 2 字切片算重合，用来打断复读 */
export function _simJs(a: string, b: string): number {
  const g = (s: string) => {
    s = String(s || '').replace(/[^\u4e00-\u9fffA-Za-z0-9]/g, '');
    const r: string[] = [];
    for (let i = 0; i < s.length - 1; i++) r.push(s.slice(i, i + 2));
    return r.length ? r : [s];
  };
  const A = new Set(g(a)), B = new Set(g(b));
  if (!A.size || !B.size) return 0;
  let n = 0;
  A.forEach((x) => { if (B.has(x)) n++; });
  return n / Math.min(A.size, B.size);
}

/** 抹掉历史正文里的钟点，防止模型把"现在14:14"当固定开头抄 */
export function _scrubTime(t: string): string {
  return String(t || '')
    .replace(/(?:现在|此刻|当前|这会儿|时间|已经)\s*(?:是|到|快)?\s*(?:凌晨|早上|上午|中午|下午|傍晚|晚上|深夜)?\s*\d{1,2}\s*[:：点]\s*\d{0,2}\s*分?/g, '')
    .replace(/(?:凌晨|早上|上午|中午|下午|傍晚|晚上|深夜)\s*\d{1,2}\s*[:：点]\s*\d{1,2}\s*分/g, '')
    .replace(/\*\*\s*\*\*/g, '')
    .replace(/^[\s，,、。．:：;；]+/gm, '')
    .replace(/^\s*(?:现在|此刻|当前|这会儿)\s*(?:是|已经)?\s*[，,。．]?\s*$/gm, '')
    .replace(/[\s，,、]+(?=\n)/g, '')
    .replace(/[ \t]{2,}/g, ' ')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

// ---------------------------------------------------------------- 文本渲染
export function esc(s: unknown): string {
  return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

export function md(t: string): string {
  if (!t) return '';
  let s = esc(t);
  s = s.replace(/```(\w*)\n([\s\S]*?)```/g, (_m, _lang, code) => {
    const id = 'code' + Math.random().toString(36).slice(2, 8);
    return '<pre><button class="run-btn" onclick="runCode(\'' + id + '\')">▶ 运行</button><code id="'
      + id + '">' + code + '</code><div class="run-out" id="out-' + id + '"></div></pre>';
  });
  s = s.replace(/`([^`]+)`/g, '<code>$1</code>');
  s = s.replace(/^### (.*)$/gm, '<h4>$1</h4>');
  s = s.replace(/^## (.*)$/gm, '<h3>$1</h3>');
  s = s.replace(/^# (.*)$/gm, '<h2>$1</h2>');
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/^> (.*)$/gm, '<blockquote>$1</blockquote>');
  s = s.replace(/^[-*] (.*)$/gm, '<li>$1</li>');
  s = s.replace(/(<li>.*<\/li>)/s, '<ul>$1</ul>');
  s = s.replace(/(https?:\/\/[^\s<]+)/g, '<a href="$1" target="_blank" style="color:var(--accent)">$1</a>');
  s = s.replace(/\n/g, '<br>');
  return s;
}

// 挂全局：legacy-app.js 里几百处直接写 esc()/md()/timeUI()，删掉原声明后靠 window 解析。
// 必须在 legacy 顶层同步代码之前完成 —— 本模块在 main.ts 里第一个 import，module 脚本在
// 经典脚本之后、DOMContentLoaded 之前执行，时机刚好。
const G = window as unknown as Record<string, unknown>;
Object.assign(G, { _hms, _dayGap, _seg, timeTag, timeUI, timeFull, _simJs, _scrubTime, esc, md });