// 引擎准备条（第四十三块）
// 搬迁范围：字节格式化、进度 clamp/百分比、条上各元素的显隐与圆点色、
// 各阶段文案、安装/失败/无源三种状态、后端推事件（start/done/error）的文案。
// DOM 查找与 style 赋值、setInterval/setTimeout、pywebview 调用全留 legacy。

export const stats = { bars: 0, fmt: 0 };

/** 与老 `_engFmt` 完全一致（含 NaN 走 "NaN" 这种边界） */
export function fmt(n: any): string {
  stats.fmt++;
  if (!n || n < 1024) return (n || 0) + ' B';
  const u = ['KB', 'MB', 'GB'];
  let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < 2);
  return n.toFixed(1) + ' ' + u[i];
}

export function clampPct(pct: any): number {
  return Math.max(0, Math.min(100, pct));
}

export function pctText(pct: any): string {
  return Math.round(pct) + '%';
}

/** 三种模式（run/done/err）下条上元素的显隐 */
export function barPlan(mode: string): {
  retry: string; hide: string; trackHidden: boolean; pctHidden: boolean; dot: string;
} {
  stats.bars++;
  const done = mode === 'done';
  const err = mode === 'err';
  return {
    retry: err ? 'inline-block' : 'none',
    hide: done ? 'inline-block' : 'none',
    trackHidden: done || err,
    pctHidden: done || err,
    dot: done ? 'ok' : err ? 'err' : '',
  };
}

export function readyText(version: any): string {
  return '插件引擎已就绪' + (version ? ' · ' + version : '');
}

export function phaseText(st: any): string {
  if (st.phase === 'downloading') return '正在下载插件引擎 · ' + fmt(st.bytes_done) + ' / ' + fmt(st.bytes_total);
  if (st.phase === 'extracting') return '正在解压插件引擎';
  if (st.phase === 'hashing') return '正在校验插件引擎';
  if (st.phase === 'verifying') return '正在检查插件引擎';
  return '正在准备插件引擎';
}

export function errText(err: any): string {
  return '插件引擎准备失败：' + (err || '未知原因');
}

export const NO_SOURCE_TEXT = '未配置插件引擎下载源，插件市场暂不可用';
export const RETRY_TEXT = '正在重新准备插件引擎…';
export const START_TEXT = '正在准备插件引擎…';

export function retryFail(r: any): string {
  return '启动失败：' + ((r && r.error) || '未知');
}

export function retryErr(m: any): string {
  return '启动失败：' + m;
}

/**
 * engine_status 回来的那一坨该干什么。
 * 顺序和老代码一致：先看 installed（且要 hadShown 才弹「已就绪」），再看 running，再看 error，最后 idle。
 */
export function statusPlan(st: any): {
  kind: 'skip' | 'installed' | 'running' | 'error' | 'idle';
  show: boolean;
  pct: number;
  text: string;
  version?: any;
  noSource?: boolean;
} {
  if (!st || !st.ok) return { kind: 'skip', show: false, pct: 0, text: '' };
  if (st.installed) {
    return { kind: 'installed', show: true, pct: 100, text: readyText(st.version), version: st.version };
  }
  if (st.state === 'running') {
    return { kind: 'running', show: true, pct: Number(st.percent || 0), text: phaseText(st) };
  }
  if (st.state === 'error') {
    return { kind: 'error', show: true, pct: 0, text: errText(st.error) };
  }
  return { kind: 'idle', show: false, pct: 0, text: '', noSource: !st.manifest_url };
}

/** 后端推的事件：start / done / error / no_source（静默）/ 其他（忽略） */
export function eventPlan(payload: any): {
  kind: 'start' | 'done' | 'error' | 'no_source' | 'none';
  text: string;
  pct: number;
  mode: 'run' | 'done' | 'err';
} {
  const p = typeof payload === 'string' ? JSON.parse(payload) : payload;
  if (!p) return { kind: 'none', text: '', pct: 0, mode: 'run' };
  if (p.kind === 'start') return { kind: 'start', text: START_TEXT, pct: 0, mode: 'run' };
  if (p.kind === 'done') return { kind: 'done', text: readyText(p.detail), pct: 100, mode: 'done' };
  if (p.kind === 'error') return { kind: 'error', text: errText(p.detail), pct: 0, mode: 'err' };
  if (p.kind === 'no_source') return { kind: 'no_source', text: '', pct: 0, mode: 'run' };
  return { kind: 'none', text: '', pct: 0, mode: 'run' };
}

export function legacyOn(): boolean {
  const w = window as unknown as Record<string, unknown>;
  return !!(w.__DFY_LEGACY_ENGINE || w.dfy_engine_legacy);
}

export function install() {
  (window as any).__dfyEngine = {
    fmt,
    clampPct,
    pctText,
    barPlan,
    readyText,
    phaseText,
    errText,
    NO_SOURCE_TEXT,
    RETRY_TEXT,
    START_TEXT,
    retryFail,
    retryErr,
    statusPlan,
    eventPlan,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}