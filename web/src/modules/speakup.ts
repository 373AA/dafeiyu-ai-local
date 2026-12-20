// 主动搭话设置页（第五十六块）：状态刷新 / 保存 / 手动掷骰 / 立刻搭一句 / 清空记录。
// DOM 在 hubPages.ts 的 speakMountHtml()；后端接口是 plugins/speak_up.py 暴露的 speak_up_*。
// 收到 speak_up 事件后「此刻能不能显示」的判断也在这一层（真正落消息由 legacy 的 __dfyEvent 做，要碰 msgs/render）。

export const stats = { refresh: 0, save: 0, roll: 0, now: 0, reset: 0 };

type Any = any;
function W(): Any { return window as unknown as Any; }
function el(id: string): Any { return document.getElementById(id); }
function txt(id: string, s: string): void { const e = el(id); if (e) e.textContent = s; }
function setChk(id: string, on: boolean): void { const e = el(id); if (e && document.activeElement !== e) e.checked = !!on; }
function setNum(id: string, v: Any): void {
  const e = el(id);
  if (e && document.activeElement !== e) e.value = v == null ? '' : String(v);
}
function num(id: string, dflt: number): number {
  const e = el(id);
  const n = parseInt((e && e.value) || '', 10);
  return isNaN(n) ? dflt : n;
}
function clamp(n: number, lo: number, hi: number): number { return Math.max(lo, Math.min(hi, n)); }

export async function refresh(): Promise<void> {
  stats.refresh++;
  const r = await W().pgCall('speak_up_get');
  if (!r || r.__err || r.ok === false) {
    txt('spBadge', '不可用');
    txt('spStat', (r && r.__err) || '搭话插件没加载');
    return;
  }
  const c: Any = r.config || {};
  const left = Number(r['下次掷骰还有秒'] || 0);
  const pend: Any[] = r['待投递'] || [];
  txt('spStat',
    '命中线 ' + r['当前命中线'] + '（基础 ' + r['基础命中线'] + ' × 时机 ' + r['时机因子'] + ' + 没中加成 ' + r['没中加成'] + '）\n' +
    '掷了 ' + (r['掷骰次数'] || 0) + ' 次，命中 ' + (r['命中次数'] || 0) + ' 次，连没中 ' + (r['连没中'] || 0) + '\n' +
    '下次掷骰：' + (left > 0 ? (Math.ceil(left / 60) + ' 分钟后') : '马上') +
    (r.quiet ? '　· 安静时段' : '') + (r.peak ? '　· 峰时' : '') +
    (r['上次开口At'] ? ('\n上次开口：' + W().pgWhen(r['上次开口At'])) : '\n还没开口过') +
    (pend.length ? ('\n待投递：' + pend[0].text + '（你正在打字/窗口忙时会等一会再冒出来）') : ''));
  txt('spBadge', (c['总开关'] ? '开着' : '关着') + (c['试运行'] ? ' · 试运行' : ' · 真开口'));
  setChk('spOn', !!c['总开关']);
  setChk('spDry', !!c['试运行']);
  setNum('spGap', c['间隔分钟'] == null ? 10 : c['间隔分钟']);
  setNum('spCool', c['搭话冷却分钟'] == null ? 45 : c['搭话冷却分钟']);
  setNum('spQa', c['安静起'] == null ? 1 : c['安静起']);
  setNum('spQb', c['安静止'] == null ? 8 : c['安静止']);
  setNum('spPeak', c['峰时命中线'] == null ? 10 : c['峰时命中线']);
  setNum('spVal', c['谷时命中线'] == null ? 35 : c['谷时命中线']);
  const rec: Any[] = r['记录'] || [];
  const box = el('spRec');
  if (box) {
    const esc = W().pgEsc || ((v: string) => v);
    box.innerHTML = rec.length ? rec.map((x: Any) =>
      '<div>' + x.when + ' · ' + (x.hit ? '🎲 中' : '· 没中') +
      (x.roll != null ? ('（' + x.roll + '/' + x.line + '）') : '') + ' · ' + esc(x.note || '') + '</div>').join('')
      : '还没有记录';
  }
}

export async function save(): Promise<void> {
  stats.save++;
  const pairs: [string, Any][] = [
    ['总开关', !!(el('spOn') && el('spOn').checked)],
    ['试运行', !!(el('spDry') && el('spDry').checked)],
    ['间隔分钟', clamp(num('spGap', 10), 1, 240)],
    ['搭话冷却分钟', clamp(num('spCool', 45), 1, 480)],
    ['安静起', clamp(num('spQa', 1), 0, 23)],
    ['安静止', clamp(num('spQb', 8), 0, 23)],
    ['峰时命中线', clamp(num('spPeak', 10), 0, 100)],
    ['谷时命中线', clamp(num('spVal', 35), 0, 100)],
  ];
  let last: Any = null;
  for (const it of pairs) last = await W().pgCall('speak_up_config', it[0], it[1]);
  if (typeof W().pgToast === 'function') {
    W().pgToast(last && last.ok ? '已保存' : ('改不了：' + ((last && (last.error || last.__err)) || '')));
  }
  refresh();
}

export async function roll(): Promise<void> {
  stats.roll++;
  const r = await W().pgCall('speak_up_roll', 1);
  const rec: Any = (r && r.rec) || {};
  const msg = rec.hit
    ? ('🎲 掷中了（' + rec.roll + ' < ' + rec.line + '）：' + (rec.note || ''))
    : (rec.roll == null ? ('🎲 ' + (rec.note || '这次没掷')) : ('🎲 没中（' + rec.roll + ' ≥ ' + rec.line + '）'));
  if (typeof W().pgToast === 'function') W().pgToast(msg);
  refresh();
}

export async function now(): Promise<void> {
  stats.now++;
  if (typeof W().pgToast === 'function') W().pgToast('💬 正在想说什么…');
  const r = await W().pgCall('speak_up_now');
  if (typeof W().pgToast === 'function') {
    W().pgToast(r && r.ok ? ('💬 ' + (r.text || '')) : ('没搭成：' + ((r && (r.error || r.__err)) || '')));
  }
  refresh();
}

export async function reset(): Promise<void> {
  stats.reset++;
  await W().pgCall('speak_up_reset');
  if (typeof W().pgToast === 'function') W().pgToast('记录已清空');
  refresh();
}

/** 收到后端推来的台词时，此刻适合不适合直接显示：窗口得可见、没在流式回复、输入框没正在打字 */
export function canShow(st: { hidden?: boolean; busy?: boolean; typing?: boolean }): boolean {
  return !st.hidden && !st.busy && !st.typing;
}

export function install(): void {
  (window as any).__dfySpeakUp = { refresh, save, roll, now, reset, canShow, stats, version: '0.1.0' };
}