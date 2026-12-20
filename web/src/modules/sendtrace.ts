// 发送链路的阶段时间线：只记录，不改变任何行为。
//
// 为什么需要：`send()` 是一条长流水（路由 → 附件 → 提示词 → 请求体 → 附件图 → 上下文快照 →
// 模型或 Agent → 收尾），用户问过好几次「是不是卡了」。以前只能看 `busy` 真假，看不出卡在哪一段。
// 这里给每一段打一个时间戳，落到 `DFY.sendStats.last`，一眼能看出谁吃掉了时间。
//
// 边界约定（和老代码保持一致）：
// · 纯记录，任何函数都不抛错、不 return 早、不改 send 的走向。
// · 时间倒退（系统时钟被改、Date.now 被 mock）时 dt 记 0，不记负数。
// · mark/end 传 null 一律静默返回 null，调用点不用先判空。

export type Step = { n: string; t: number; dt: number };

export type Trace = {
  id: string;
  start: number;
  steps: Step[];
  outcome: string;
  done: boolean;
  endAt: number;
};

/** 超过这个时长还没出结果，就算「可能卡住」。首字一般 2~8 秒，留一倍余量。 */
export const STALL_MS = 15000;

export const stats = { runs: 0, stalled: 0, since: Date.now() };

/** 最近几次发送，给审计面板读。存的是引用，end() 之后自动变成完成态。 */
export const HIST_MAX = 8;
export const history: Trace[] = [];

/** 开始一条时间线。id 只用于人眼区分，不参与任何逻辑。 */
export function begin(now: number, id?: string): Trace {
  stats.runs++;
  const tr: Trace = {
    id: String(id == null ? '' : id),
    start: Number(now) || 0,
    steps: [],
    outcome: '',
    done: false,
    endAt: 0,
  };
  history.push(tr);
  while (history.length > HIST_MAX) history.shift();
  return tr;
}

/** 打一个阶段点。dt = 距上一个点（或起点）。 */
export function mark(tr: Trace | null, name: string, now: number): Trace | null {
  if (!tr) return null;
  const n = Number(now) || 0;
  const last = tr.steps.length ? tr.steps[tr.steps.length - 1].t : tr.start;
  tr.steps.push({ n: String(name), t: n, dt: Math.max(0, n - last) });
  return tr;
}

/** 收尾。outcome 只是标签（ok / time / web / blocked / err），不参与判断。 */
export function end(tr: Trace | null, outcome: string, now: number): Trace | null {
  if (!tr) return null;
  const n = Number(now) || 0;
  const last = tr.steps.length ? tr.steps[tr.steps.length - 1].t : tr.start;
  // 补最后一段：从上一个打点到结束。否则「最后一步到结束」这段耗时没人认领，
  // top() 就永远看不到真正的慢在哪（典型：一直在等模型，最后一次打点还在很早）。
  if (n - last >= 1) tr.steps.push({ n: 'end', t: n, dt: n - last });
  tr.done = true;
  tr.outcome = String(outcome == null ? '' : outcome);
  tr.endAt = n;
  return tr;
}

/** 从起点到现在（或到 endAt）的毫秒数。 */
export function elapsed(tr: Trace | null, now: number): number {
  if (!tr) return 0;
  const to = tr.done ? tr.endAt : Number(now) || 0;
  return Math.max(0, to - tr.start);
}

/** 还没结束、且已经超过阈值 → 卡住。已结束永远不算卡。 */
export function isStalled(tr: Trace | null, now: number, limit?: number): boolean {
  if (!tr || tr.done) return false;
  const lim = typeof limit === 'number' ? limit : STALL_MS;
  return elapsed(tr, now) >= lim;
}

/** 总耗时；未结束返回 -1（和「0 秒结束」区分开）。 */
export function total(tr: Trace | null): number {
  if (!tr || !tr.done) return -1;
  return Math.max(0, tr.endAt - tr.start);
}

/** 最慢的 N 段，按 dt 降序。用于回答「哪一段卡」。 */
export function top(tr: Trace | null, n?: number): Step[] {
  if (!tr) return [];
  const k = typeof n === 'number' && n > 0 ? n : 3;
  return tr.steps.slice().sort(function (a, b) { return b.dt - a.dt; }).slice(0, k);
}

/** 一行摘要：`ok 8.4s | route 0ms → prompt 120ms → stream 6.2s` */
export function summarize(tr: Trace | null, now: number): string {
  if (!tr) return '';
  const head = (tr.done ? (tr.outcome || 'ok') : '进行中') + ' ' + (elapsed(tr, now) / 1000).toFixed(1) + 's';
  if (!tr.steps.length) return head;
  const body = tr.steps.map(function (s) { return s.n + ' ' + s.dt + 'ms'; }).join(' → ');
  return head + ' | ' + body;
}

export function legacyOn(): boolean {
  try {
    if ((window as any).__DFY_LEGACY_SENDTRACE) return true;
    return localStorage.getItem('dfy_sendtrace_legacy') === '1';
  } catch (e) {
    return false;
  }
}

export type LineLevel = 'idle' | 'run' | 'slow' | 'ok' | 'err';
export type Line = { text: string; level: LineLevel };

/**
 * 左下角那一行该显示什么。纯函数：只读 trace，不看 DOM。
 * · 空输入被拦（blocked）：不显示，别让用户以为发了。
 * · 进行中：显示当前停在哪个阶段 + 已等多久；超过阈值标慢。
 * · 完成：显示总耗时 + 最慢的一段（≥1 秒才提，否则噪音）。
 */
export function line(tr: Trace | null, now: number): Line {
  if (!tr) return { text: '', level: 'idle' };
  if (!tr.done) {
    const ms = elapsed(tr, now);
    const last = tr.steps.length ? tr.steps[tr.steps.length - 1].n : '开始';
    const slow = ms >= STALL_MS;
    return {
      text: (slow ? '⚠ ' : '· ') + last + ' · ' + (ms / 1000).toFixed(1) + 's' + (slow ? '（可能卡住）' : ''),
      level: slow ? 'slow' : 'run',
    };
  }
  const out = tr.outcome;
  const t = (Math.max(0, total(tr)) / 1000).toFixed(1) + 's';
  if (out === 'blocked') return { text: '', level: 'idle' };
  if (out === 'err' || out === 'attach-fail') {
    return { text: '✕ ' + (out === 'attach-fail' ? '附件未通过' : '出错') + ' · ' + t, level: 'err' };
  }
  const top1 = top(tr, 1)[0];
  const nm = top1 && top1.n === 'end' ? '收尾' : (top1 ? top1.n : '');
  const tail = top1 && top1.dt >= 1000 ? ' · 最慢 ' + nm + ' ' + (top1.dt / 1000).toFixed(1) + 's' : '';
  const label = out === 'time' ? '本地时钟' : out === 'web' ? '联网搜索' : '完成';
  return { text: '✓ ' + label + ' · ' + t + tail, level: 'ok' };
}

// ---------- 最近几次发送（给设置页「工具」页签的审计面板用） ----------

const OUT_LABEL: Record<string, string> = {
  ok: '完成',
  time: '本地时钟',
  web: '联网搜索',
  blocked: '拦截',
  err: '出错',
  'attach-fail': '附件未通过',
};

/** HH:MM:SS。时钟被改坏就退成占位符，不让一行坏字把整块面板拖黑。 */
export function hhmmss(ts: number): string {
  try {
    const d = new Date(Number(ts) || 0);
    const p = (n: number) => (n < 10 ? '0' + n : String(n));
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  } catch (e) {
    return '--:--:--';
  }
}

/**
 * 「发送耗时 · 最近 N 次」那一块。最新的在最上面。
 * 只产 HTML 字符串，不碰 DOM —— 调用方自己塞进 auditStat。
 */
export function historyHtml(list: Trace[], now: number): string {
  if (!list || !list.length) return '';
  const rows = list
    .slice()
    .reverse()
    .map(function (tr) {
      const raw = tr.done ? tr.endAt - tr.start : now - tr.start;
      // 起点被写成 0 / 秒级时间戳 / 未来时刻时，差值是十几亿秒——别把这串数糊到面板上
      const odd = !(raw >= 0) || raw > 86400000 || !(tr.start > 1e11);
      const ms = odd ? 0 : raw;
      const msTxt = odd ? '—' : (ms / 1000).toFixed(1);
      const t1 = top(tr, 1)[0];
      const nm = t1 && t1.n === 'end' ? '收尾' : t1 ? t1.n : '';
      const tailTxt = tr.done && t1 && t1.dt >= 1000 ? '最慢 ' + nm + ' ' + (t1.dt / 1000).toFixed(1) + 's' : '';
      const lab = OUT_LABEL[tr.outcome] || (tr.done ? '完成' : '进行中');
      const color =
        tr.outcome === 'err' || tr.outcome === 'attach-fail'
          ? '#e53e3e'
          : tr.outcome === 'blocked'
            ? 'var(--text2)'
            : 'var(--text)';
      return (
        '<div style="display:flex;gap:8px;align-items:baseline;font-size:11.5px;padding:2px 0">' +
        '<span style="color:var(--text2)">' +
        (odd ? '—' : hhmmss(tr.start)) +
        '</span>' +
        '<span style="color:' +
        color +
        '">' +
        lab +
        '</span>' +
        '<span style="color:var(--text2)">' +
        msTxt +
        's</span>' +
        '<span style="color:var(--text2);margin-left:auto">' +
        tailTxt +
        '</span>' +
        '</div>'
      );
    })
    .join('');
  return (
    '<div style="margin-top:8px;padding-top:8px;border-top:1px dashed var(--border)">' +
    '<div style="font-size:11.5px;color:var(--text2);margin-bottom:2px">发送耗时 · 最近 ' +
    list.length +
    ' 次</div>' +
    rows +
    '</div>'
  );
}

export type SendTraceApi = {
  STALL_MS: number;
  stats: typeof stats;
  history: typeof history;
  HIST_MAX: number;
  begin: typeof begin;
  mark: typeof mark;
  end: typeof end;
  elapsed: typeof elapsed;
  isStalled: typeof isStalled;
  total: typeof total;
  top: typeof top;
  summarize: typeof summarize;
  line: typeof line;
  historyHtml: typeof historyHtml;
  hhmmss: typeof hhmmss;
  legacyOn: typeof legacyOn;
  version: string;
};

export function install() {
  (window as any).__dfySendTrace = {
    STALL_MS,
    stats,
    history,
    HIST_MAX,
    begin,
    mark,
    end,
    elapsed,
    isStalled,
    total,
    top,
    summarize,
    line,
    historyHtml,
    hhmmss,
    legacyOn,
    version: '0.1.0',
  } as SendTraceApi;
}