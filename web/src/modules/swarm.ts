// 蜂群监工面板（2026-12-21）——大肥鱼同时监工多个子代理的人工入口。
//
// 后端（大肥鱼AI.py window.expose → dfy_swarm）：
//   swarm_run(goal, opts) -> {ok, run_id, status, model}
//       opts: max_subtasks, max_workers, max_steps, worker_timeout, run_timeout,
//             allow_write(子代理能否 run_python), auto(自动批准写/执行)
//   swarm_list(limit) -> {ok, runs: [{run_id, goal, status, paused, elapsed_ms, n_subtasks, n_done, n_failed, live}]}
//   swarm_status(run_id) -> {ok, run: {run_id, goal, status, paused, elapsed_ms, subtasks[], waves, audit, final, error, stats, timeline, dir, live}}
//   swarm_pause / swarm_resume / swarm_cancel(run_id)
//   swarm_cancel_sub(run_id, sid) / swarm_steer(run_id, sid, text) / swarm_retry(run_id, sid, note)
//   swarm_open(run_id)（资源管理器打开落盘目录）
// 事件：后端通过 _ui_push("swarm", ...) 调 window.__dfyOnSwarm(kind, payload)；面板另加 1.2s 轮询兜底。
// 样式自包含（注入 #swSkin），不改 legacy.css；唯一实现是本模块。

export const stats = { opens: 0, polls: 0, starts: 0, steers: 0, retries: 0, cancels: 0, events: 0 };

type RunRow = {
  run_id: string; goal?: string; status?: string; paused?: boolean; elapsed_ms?: number;
  n_subtasks?: number; n_done?: number; n_failed?: number; live?: boolean;
  created_at?: number; updated_at?: number;
};
type SubStep = { name?: string; ok?: boolean | null; ms?: number; brief?: string };
type SubRow = {
  id: string; title?: string; goal?: string; kind?: string; tools?: string[]; depends_on?: string[];
  wave?: number; status?: string; phase?: string; verdict?: string; issue?: string;
  rework?: number; steer_count?: number; elapsed_ms?: number; steps?: SubStep[];
  summary?: string; report_path?: string; error?: string;
};
type AuditInfo = {
  status?: string; verdict?: string; checked?: string[]; issues?: { sid?: string; issue?: string }[];
  issues_reworked?: string[]; note?: string; steps?: number; ms?: number;
};
type Snap = {
  run_id?: string; goal?: string; status?: string; paused?: boolean; elapsed_ms?: number;
  subtasks?: SubRow[]; waves?: string[][]; audit?: AuditInfo; final?: string; error?: string;
  stats?: { llm_calls?: number; worker_llm_calls?: number; subtask_runs?: number; reworks?: number; steers?: number };
  timeline?: { kind?: string; t?: number }[]; dir?: string; live?: boolean;
  opts?: { model?: string; allow_write?: boolean; auto?: boolean; max_subtasks?: number; max_workers?: number };
};

const RUN_LABEL: Record<string, string> = {
  pending: '排队中', planning: '规划中', running: '执行中', auditing: '只读审计中',
  synthesizing: '汇总中', done: '已完成', partial: '部分完成', cancelled: '已取消',
  timeout: '超时', failed: '失败',
};
const SUB_LABEL: Record<string, string> = {
  pending: '等待', running: '进行中', done: '完成', failed: '失败', cancelled: '已取消',
};
const VERDICT_LABEL: Record<string, string> = {
  pass: '监工通过', rework: '打回重做', fail: '判定失败', reworked: '重做后通过',
  audit_rework: '审计打回', audit_reworked: '审计后重做',
};
const ACTIVE = ['pending', 'planning', 'running', 'auditing', 'synthesizing'];

let runs: RunRow[] = [];
let selected = '';
let snap: Snap | null = null;
let lastSig = '';
let pollTimer: any = null;
let pollBusy = false;
let tick = 0;
let evTimer: any = null;
let errText = '';
let listOpen = true;
let busyBtn = '';
const draft: Record<string, string> = {};

function api(): any {
  return (window as any).pywebview?.api || {};
}

async function call(name: string, ...args: any[]): Promise<any> {
  const a = api();
  const f = a[name];
  if (typeof f !== 'function') return { ok: false, error: '接口不在：' + name + '（应用可能还没重启到新版本）' };
  try {
    return await f.apply(a, args);
  } catch (e: any) {
    return { ok: false, error: String((e && e.message) || e) };
  }
}

function byId(id: string): HTMLElement | null {
  return document.getElementById(id);
}

function esc(s: any): string {
  return String(s == null ? '' : s).replace(/[&<>"]/g, (c) =>
    c === '&' ? '&amp;' : c === '<' ? '&lt;' : c === '>' ? '&gt;' : '&quot;');
}

function fmtMs(ms: any): string {
  const n = Number(ms || 0);
  if (!n || n < 0) return '0s';
  if (n < 1000) return n + 'ms';
  const s = n / 1000;
  if (s < 60) return s.toFixed(1) + 's';
  const m = Math.floor(s / 60);
  return m + '分' + Math.round(s - m * 60) + '秒';
}

function isActive(st: any): boolean {
  return ACTIVE.indexOf(String(st || '')) >= 0;
}

function statusCls(st: any): string {
  const s = String(st || '');
  if (s === 'done') return 'ok';
  if (s === 'partial' || s === 'timeout') return 'warn';
  if (s === 'failed' || s === 'cancelled') return 'bad';
  return 'run';
}

function ensureSkin(): void {
  if (byId('swSkin')) return;
  const st = document.createElement('style');
  st.id = 'swSkin';
  st.textContent = [
    '#swBox{display:none;position:fixed;inset:0;z-index:9997;background:rgba(0,0,0,.6);align-items:center;justify-content:center}',
    '#swBox.on{display:flex}',
    '.sw-win{width:min(1040px,96vw);height:min(860px,92vh);display:flex;flex-direction:column;background:#0b0e13;',
    '  border:1px solid rgba(255,255,255,.1);border-radius:14px;overflow:hidden;box-shadow:0 24px 80px rgba(0,0,0,.6);color:#e6eefb}',
    '.sw-head{display:flex;align-items:center;gap:12px;padding:13px 18px;border-bottom:1px solid rgba(255,255,255,.07)}',
    '.sw-title{font-size:15.5px;font-weight:650;color:#eaf1fa}',
    '.sw-sub{font-size:11.5px;color:#8b98ab;margin-top:3px;max-width:640px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.sw-body{flex:1;overflow:auto;padding:14px 18px 18px;min-height:0}',
    '.sw-launch{border:1px solid rgba(255,255,255,.08);background:#10151c;border-radius:10px;padding:11px 13px;margin-bottom:12px}',
    '.sw-ta{width:100%;box-sizing:border-box;min-height:66px;resize:vertical;background:#0b0f15;color:#e6eefb;border:1px solid rgba(255,255,255,.12);',
    '  border-radius:8px;padding:9px 11px;font-size:13px;font-family:inherit;line-height:1.6;outline:none}',
    '.sw-opts{display:flex;gap:14px;align-items:center;flex-wrap:wrap;margin-top:9px;font-size:12px;color:#9fb0c8}',
    '.sw-opts input[type=number]{width:58px;background:#0b0f15;color:#e6eefb;border:1px solid rgba(255,255,255,.12);border-radius:6px;padding:3px 6px;font-size:12px}',
    '.sw-opts label{display:inline-flex;align-items:center;gap:5px;cursor:pointer;user-select:none}',
    '.sw-btn{height:28px;padding:0 12px;border-radius:8px;border:1px solid rgba(255,255,255,.14);background:#141a23;color:#cdd8e8;',
    '  font-size:12px;cursor:pointer;font-family:inherit;white-space:nowrap}',
    '.sw-btn:hover{background:#1b232e;color:#fff}',
    '.sw-btn:disabled{opacity:.45;cursor:default}',
    '.sw-btn.pri{background:#2f6fe4;border-color:#3b7cf0;color:#fff}',
    '.sw-btn.pri:hover{background:#3b7cf0}',
    '.sw-btn.dan:hover{background:#3a1e24;border-color:#7a3441;color:#ffb3bf}',
    '.sw-btn.sm{height:24px;padding:0 9px;font-size:11.5px;border-radius:6px}',
    '.sw-hint{font-size:11.5px;color:#7f8ca0;margin-top:7px;line-height:1.7}',
    '.sw-runs{display:flex;gap:7px;flex-wrap:wrap;margin-bottom:12px}',
    '.sw-run{display:inline-flex;align-items:center;gap:6px;max-width:260px;padding:4px 9px;border-radius:8px;border:1px solid rgba(255,255,255,.1);',
    '  background:#10151c;color:#b9c7db;font-size:11.5px;cursor:pointer}',
    '.sw-run.on{border-color:#3b7cf0;background:#14233d;color:#eaf1fa}',
    '.sw-run span.g{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:170px}',
    '.sw-dot{width:7px;height:7px;border-radius:50%;display:inline-block;flex:none;background:#6b7a90}',
    '.sw-dot.ok{background:#45c486}.sw-dot.warn{background:#e4b04a}.sw-dot.bad{background:#e46a6a}.sw-dot.run{background:#4d9bff}',
    '.sw-runbar{display:flex;align-items:center;gap:9px;flex-wrap:wrap;padding:9px 0 4px}',
    '.sw-goal{font-size:13.5px;font-weight:600;color:#e6eefb;word-break:break-word;flex:1;min-width:200px}',
    '.sw-meta{font-size:11.5px;color:#8b98ab}',
    '.sw-sec{font-size:12.5px;color:#9fb0c8;font-weight:600;margin:13px 0 7px}',
    '.sw-sec .n{font-weight:400;color:#7f8ca0}',
    '.sw-card{border:1px solid rgba(255,255,255,.08);background:#10151c;border-radius:10px;padding:10px 12px;margin-bottom:9px}',
    '.sw-card.running{border-color:rgba(77,155,255,.45)}',
    '.sw-card.done{border-color:rgba(69,196,134,.25)}',
    '.sw-card.failed,.sw-card.cancelled{border-color:rgba(228,106,106,.3)}',
    '.sw-card-top{display:flex;align-items:center;gap:8px;flex-wrap:wrap}',
    '.sw-id{font-size:11px;font-weight:650;color:#7fb6ff;background:#16283a;padding:1px 6px;border-radius:5px}',
    '.sw-ct{font-size:13px;font-weight:600;color:#e6eefb}',
    '.sw-pill{font-size:10.5px;padding:1px 7px;border-radius:6px;border:1px solid rgba(255,255,255,.12);color:#a9b8cc}',
    '.sw-pill.ok{background:#142e22;border-color:#1f5a3f;color:#7fdca6}',
    '.sw-pill.warn{background:#2f2817;border-color:#6a5222;color:#e8c06a}',
    '.sw-pill.bad{background:#2a1d22;border-color:#5c2e38;color:#e59aa8}',
    '.sw-pill.run{background:#13243a;border-color:#2a4d7d;color:#8fc0ff}',
    '.sw-pill.v{background:#1a2130;color:#c3b3ff}',
    '.sw-pill.vbad{background:#2a1d22;color:#e59aa8}',
    '.sw-line{font-size:12px;line-height:1.7;color:#c7d3e3;margin-top:5px;word-break:break-word}',
    '.sw-line b{color:#9fb0c8;font-weight:500}',
    '.sw-steps{margin-top:5px;font-size:11.5px;color:#8fa0b6;line-height:1.75}',
    '.sw-step{padding-left:2px}',
    '.sw-acts{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-top:8px}',
    '.sw-note{flex:1;min-width:150px;height:24px;box-sizing:border-box;background:#0b0f15;color:#e6eefb;border:1px solid rgba(255,255,255,.12);',
    '  border-radius:6px;padding:0 8px;font-size:11.5px;font-family:inherit;outline:none}',
    '.sw-audit{border:1px solid rgba(255,255,255,.08);background:#10151c;border-radius:10px;padding:10px 12px;font-size:12px;line-height:1.75;color:#c7d3e3}',
    '.sw-final{white-space:pre-wrap;word-break:break-word;font-size:12.5px;line-height:1.8;color:#dbe6f5;background:#0d1219;',
    '  border:1px solid rgba(255,255,255,.08);border-radius:10px;padding:11px 13px;margin:0;font-family:inherit}',
    '.sw-empty{padding:22px 12px;text-align:center;color:#7f8ca0;font-size:12.5px;line-height:2;border:1px dashed rgba(255,255,255,.09);border-radius:10px;margin-bottom:10px}',
    '.sw-err{font-size:12.5px;color:#ff9aa8;margin-top:8px;min-height:16px;white-space:pre-wrap}',
  ].join('\n');
  document.head.appendChild(st);
}

function build(): HTMLElement {
  const old = byId('swBox');
  if (old) return old;
  ensureSkin();
  const box = document.createElement('div');
  box.id = 'swBox';
  box.innerHTML = [
    '<section class="sw-win">',
    '  <div class="sw-head">',
    '    <div style="min-width:0"><div class="sw-title">🐝 蜂群监工</div>',
    '      <div class="sw-sub" id="swSub">一个目标拆给多个子代理并行干：规划 → 执行 → 监工复核 → 只读审计 → 四段式汇总</div></div>',
    '    <div style="margin-left:auto;display:flex;gap:7px">',
    '      <button class="sw-btn" id="swRefresh">⟳ 刷新</button>',
    '      <button class="sw-btn" id="swListToggle">☰ 任务列表</button>',
    '      <button class="hub-btn hub-x" id="swX">×</button>',
    '    </div>',
    '  </div>',
    '  <div class="sw-body">',
    '    <div class="sw-launch">',
    '      <textarea id="swGoal" class="sw-ta" placeholder="给蜂群一个目标：要回答什么、范围、期望产出。比如「对比 G:\\dafeiyu_v2\\README.md 里工具运行时治理和并行只读工具两节，各列 3 条要点和差异」"></textarea>',
    '      <div class="sw-opts">',
    '        <label>子任务上限 <input id="swMaxSub" type="number" min="1" max="8" value="6"></label>',
    '        <label>并发 <input id="swMaxW" type="number" min="1" max="6" value="3"></label>',
    '        <label title="关闭时子代理只能用只读工具（读文件/列目录/搜索/记忆/资料库）"><input id="swAllowWrite" type="checkbox"> 允许子代理跑代码</label>',
    '        <label title="开启后子代理的写/执行不再弹授权窗（高危规则也跳过）"><input id="swAuto" type="checkbox"> 自动批准写/执行</label>',
    '        <span style="margin-left:auto"></span>',
    '        <button class="sw-btn pri" id="swStart">🐝 启动蜂群</button>',
    '      </div>',
    '      <div class="sw-hint">主对话里也可以直接让大肥鱼「用蜂群派活」（模型工具 swarm_task / swarm_ctl），产出同样会出现在这里。',
    '        <b>默认只读</b>；要改文件才勾「允许跑代码」。子任务跑起来后可在下面卡片上追加指示、重跑或单条取消。</div>',
    '    </div>',
    '    <div id="swRunsWrap">',
    '      <div class="sw-sec">最近的蜂群 <span class="n" id="swRunsN"></span></div>',
    '      <div class="sw-runs" id="swRuns"></div>',
    '    </div>',
    '    <div id="swRunView"></div>',
    '    <div class="sw-err" id="swErr"></div>',
    '  </div>',
    '</section>',
  ].join('');
  document.body.appendChild(box);

  box.addEventListener('click', (e) => { if (e.target === box) close(); });
  const x = byId('swX'); if (x) x.addEventListener('click', () => close());
  const rb = byId('swRefresh'); if (rb) rb.addEventListener('click', () => { void refresh(true); });
  const lt = byId('swListToggle'); if (lt) lt.addEventListener('click', () => { listOpen = !listOpen; renderRuns(); });
  const sb = byId('swStart'); if (sb) sb.addEventListener('click', () => { void startRun(); });
  const rl = byId('swRuns'); if (rl) rl.addEventListener('click', (ev) => {
    const t = (ev.target as HTMLElement).closest('[data-rid]') as HTMLElement | null;
    if (!t) return;
    const rid = t.getAttribute('data-rid') || '';
    if (rid) void selectRun(rid);
  });
  const rv = byId('swRunView'); if (rv) rv.addEventListener('click', (ev) => { void onRunClick(ev); });
  const rv2 = byId('swRunView'); if (rv2) rv2.addEventListener('input', (ev) => {
    const t = ev.target as HTMLInputElement;
    const key = t && t.getAttribute ? t.getAttribute('data-draft') : '';
    if (key) draft[key] = t.value;
  });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const b = byId('swBox');
    if (b && b.classList.contains('on')) { e.stopPropagation(); close(); }
  });
  return box;
}

function setErr(txt: string): void {
  errText = txt || '';
  const e = byId('swErr');
  if (e) e.textContent = errText;
}

function renderRuns(): void {
  const wrap = byId('swRunsWrap');
  const list = byId('swRuns');
  const n = byId('swRunsN');
  const lt = byId('swListToggle');
  if (lt) lt.textContent = listOpen ? '☰ 收起列表' : '☰ 任务列表';
  if (wrap) (wrap as HTMLElement).style.display = listOpen ? '' : 'none';
  if (!list) return;
  if (n) n.textContent = runs.length ? '（' + runs.length + ' 个）' : '';
  if (!runs.length) {
    list.innerHTML = '<div class="sw-hint">还没有蜂群任务。上面填个目标点「启动蜂群」试试。</div>';
    return;
  }
  list.innerHTML = runs.map((r) => {
    const rid = String(r.run_id || '');
    const st = r.status || '?';
    const cls = statusCls(st) + (rid === selected ? ' on' : '');
    const prog = (r.n_done != null ? ' ' + (r.n_done || 0) + '/' + (r.n_subtasks || 0) : '');
    const live = r.live && isActive(st) ? '● ' : '';
    return '<div class="sw-run' + (rid === selected ? ' on' : '') + '" data-rid="' + esc(rid) + '" title="' + esc(rid) + ' · ' + esc(RUN_LABEL[st] || st) + '">'
      + '<span class="sw-dot ' + statusCls(st) + '"></span><span>' + esc(live + (RUN_LABEL[st] || st) + prog) + '</span>'
      + '<span class="g">' + esc(r.goal || '') + '</span></div>';
  }).join('');
}

function stepLine(s: SubStep): string {
  const mark = s.ok === true ? '✓' : (s.ok === false ? '✗' : '…');
  const col = s.ok === true ? '#7fdca6' : (s.ok === false ? '#e59aa8' : '#8fa0b6');
  return '<div class="sw-step"><span style="color:' + col + '">' + mark + '</span> ' + esc(s.name || '?')
    + ' <span style="color:#6b7a90">' + esc(fmtMs(s.ms)) + '</span>'
    + (s.brief ? ' <span style="color:#7f8ca0">' + esc(String(s.brief).slice(0, 120)) + '</span>' : '') + '</div>';
}

function subCard(s: SubRow, runLive: boolean): string {
  const sid = String(s.id || '');
  const st = String(s.status || 'pending');
  const canCancel = runLive && (st === 'running' || st === 'pending');
  const cls = 'sw-card ' + st;
  const pills: string[] = [];
  pills.push('<span class="sw-pill ' + statusCls(st) + '">' + esc(SUB_LABEL[st] || st) + '</span>');
  if (s.phase) pills.push('<span class="sw-pill run">' + esc(s.phase) + '</span>');
  if (s.verdict) {
    const vcls = (s.verdict === 'pass' || s.verdict === 'reworked' || s.verdict === 'audit_reworked') ? 'ok' : 'vbad';
    pills.push('<span class="sw-pill ' + vcls + '">' + esc(VERDICT_LABEL[s.verdict] || s.verdict) + '</span>');
  }
  if (s.rework) pills.push('<span class="sw-pill warn">重做 ' + esc(s.rework) + ' 次</span>');
  if (s.steer_count) pills.push('<span class="sw-pill warn">追加指示 ' + esc(s.steer_count) + ' 次</span>');
  if (s.wave != null) pills.push('<span class="sw-pill">第 ' + (Number(s.wave) + 1) + ' 波</span>');
  const tools = (s.tools || []).join('、') || '（无）';
  const deps = (s.depends_on || []).join('、');
  const lines: string[] = [];
  lines.push('<div class="sw-line"><b>任务：</b>' + esc(s.goal || '') + '</div>');
  lines.push('<div class="sw-line"><b>工具：</b>' + esc(tools) + (deps ? ' · <b>依赖：</b>' + esc(deps) : '')
    + (s.elapsed_ms ? ' · <b>耗时：</b>' + esc(fmtMs(s.elapsed_ms)) : '') + '</div>');
  if (s.issue) lines.push('<div class="sw-line"><b>监工/审计意见：</b>' + esc(s.issue) + '</div>');
  if (s.error) lines.push('<div class="sw-line" style="color:#e59aa8"><b>错误：</b>' + esc(s.error) + '</div>');
  const steps = (s.steps || []);
  const stepsHtml = steps.length ? '<div class="sw-steps">' + steps.map(stepLine).join('') + '</div>' : '';
  const summary = s.summary ? '<div class="sw-line"><b>摘要：</b>' + esc(s.summary) + '</div>' : '';
  const rp = s.report_path ? '<div class="sw-line" style="color:#7f8ca0"><b>报告：</b>' + esc(s.report_path) + '</div>' : '';
  const dk = 'steer:' + sid;
  const dn = 'retry:' + sid;
  const acts = [
    '<div class="sw-acts">',
    '  <input class="sw-note" data-draft="' + esc(dk) + '" value="' + esc(draft[dk] || '') + '" placeholder="给 ' + esc(sid) + ' 的追加指示 / 重跑备注">',
    '  <button class="sw-btn sm" data-act="steer" data-sid="' + esc(sid) + '" title="正在跑会中断并按新指示重来；排队中则首次执行就带上">追加指示</button>',
    '  <button class="sw-btn sm" data-act="retry" data-sid="' + esc(sid) + '" title="重跑这个子任务；整轮已结束会自动重新汇总">重跑</button>',
    (canCancel ? '  <button class="sw-btn sm dan" data-act="cancel_sub" data-sid="' + esc(sid) + '">取消这条</button>' : ''),
    '</div>',
  ].join('');
  return '<div class="' + cls + '" data-sid="' + esc(sid) + '">'
    + '<div class="sw-card-top"><span class="sw-id">' + esc(sid) + '</span>'
    + '<span class="sw-ct">' + esc(s.title || sid) + '</span>' + pills.join('') + '</div>'
    + lines.join('') + stepsHtml + summary + rp + acts + '</div>';
}

function auditHtml(a: AuditInfo | undefined): string {
  if (!a || !a.status) return '<div class="sw-audit" style="color:#7f8ca0">还没到只读审计阶段（整轮收尾前会有一个只读子代理抽查关键结论）。</div>';
  const bits: string[] = [];
  bits.push('<div><b>状态：</b>' + esc(a.status === 'ok' ? '已审计' : (a.status === 'running' ? '审计中…' : '已跳过'))
    + (a.verdict ? ' · <b>裁决：</b>' + esc(a.verdict === 'pass' ? '无疑点' : '有疑点') : '')
    + (a.steps != null ? ' · <b>工具步数：</b>' + esc(a.steps) : '')
    + (a.ms ? ' · <b>耗时：</b>' + esc(fmtMs(a.ms)) : '') + '</div>');
  if (a.checked && a.checked.length) bits.push('<div><b>核验了：</b>' + esc(a.checked.join('；')) + '</div>');
  if (a.issues && a.issues.length) {
    bits.push('<div><b>疑点：</b>' + a.issues.map((it) => '[' + esc(it.sid || '-') + '] ' + esc(it.issue || '')).join('；') + '</div>');
  }
  if (a.issues_reworked && a.issues_reworked.length) {
    bits.push('<div><b>已按审计意见重做：</b>' + esc(a.issues_reworked.join('、')) + '</div>');
  }
  if (a.note) bits.push('<div><b>备注：</b>' + esc(a.note) + '</div>');
  return '<div class="sw-audit">' + bits.join('') + '</div>';
}

function renderRun(): void {
  const el = byId('swRunView');
  const sub = byId('swSub');
  if (!el) return;
  if (!snap) {
    el.innerHTML = '<div class="sw-empty">选一个蜂群任务查看进度，或者在上面启动一个新任务。<br>蜂群由「规划 → 并行子代理 → 监工复核 → 只读审计 → 四段式汇总」组成，全程可暂停、取消、追加指示和重跑。</div>';
    if (sub) sub.textContent = '一个目标拆给多个子代理并行干：规划 → 执行 → 监工复核 → 只读审计 → 四段式汇总';
    return;
  }
  const s = snap;
  const st = String(s.status || '?');
  const live = !!s.live && isActive(st);
  const subs = s.subtasks || [];
  const doneN = subs.filter((x) => x.status === 'done').length;
  const badN = subs.filter((x) => x.status === 'failed' || x.status === 'cancelled').length;
  const stats = s.stats || {};
  const o = s.opts || {};
  if (sub) {
    sub.textContent = (RUN_LABEL[st] || st) + ' · 子任务 ' + doneN + '/' + subs.length
      + ' · ' + fmtMs(s.elapsed_ms) + ' · 模型 ' + (o.model || '?') + ' · 编号 ' + (s.run_id || '');
  }
  const paused = !!s.paused;
  const bar: string[] = [];
  bar.push('<div class="sw-runbar">');
  bar.push('  <div class="sw-goal">' + esc(s.goal || '') + '</div>');
  bar.push('  <span class="sw-pill ' + statusCls(st) + '">' + esc(RUN_LABEL[st] || st) + (paused ? ' · 已暂停' : '') + '</span>');
  bar.push('  <span class="sw-meta">' + esc(fmtMs(s.elapsed_ms)) + '</span>');
  if (live) {
    bar.push('  <button class="sw-btn sm" data-act="' + (paused ? 'resume' : 'pause') + '">' + (paused ? '▶ 继续' : '⏸ 暂停') + '</button>');
    bar.push('  <button class="sw-btn sm dan" data-act="cancel">■ 取消整轮</button>');
  }
  if (st === 'done' || st === 'partial') {
    const failedSubs = subs.filter((x) => x.status !== 'done');
    if (failedSubs.length) bar.push('  <span class="sw-meta">未完成：' + esc(failedSubs.map((x) => x.id).join('、')) + '（可在卡片上重跑）</span>');
  }
  bar.push('  <button class="sw-btn sm" data-act="open" title="在资源管理器里打开落盘目录（manifest/plan/子任务报告/final）">📂 打开目录</button>');
  bar.push('</div>');
  bar.push('<div class="sw-meta">子任务 ' + subs.length + ' · 完成 ' + doneN + (badN ? ' · 未完成 ' + badN : '')
    + ' · 重做 ' + esc(stats.reworks || 0) + ' 次 · 追加指示 ' + esc(stats.steers || 0) + ' 次'
    + ' · LLM 调用 ' + esc(stats.llm_calls || 0) + ' 次（子代理 ' + esc(stats.worker_llm_calls || 0) + '）'
    + ' · ' + (o.allow_write ? '允许跑代码' : '只读') + (o.auto ? ' · 自动批准' : '') + '</div>');
  if (s.error) bar.push('<div class="sw-line" style="color:#e59aa8"><b>错误：</b>' + esc(s.error) + '</div>');
  const cards = subs.length ? subs.map((x) => subCard(x, live)).join('')
    : '<div class="sw-empty">' + (st === 'planning' || st === 'pending' ? '规划器正在拆解任务…' : '还没有子任务。') + '</div>';
  const finalHtml = s.final
    ? '<div class="sw-sec">最终答复（四段式）<span class="n">结论 / 各子任务结果 / 审计与分歧 / 未解决·风险</span></div><pre class="sw-final">' + esc(s.final) + '</pre>'
    : (live ? '<div class="sw-sec">最终答复</div><div class="sw-hint">蜂群还在跑，收尾后这里会出现四段式汇总。</div>' : '');
  el.innerHTML = bar.join('') + '<div class="sw-sec">子任务 <span class="n">（' + subs.length + ' 个，按依赖分波）</span></div>'
    + '<div id="swSubs">' + cards + '</div>'
    + '<div class="sw-sec">只读审计</div>' + auditHtml(s.audit)
    + finalHtml;
}

function setBtnBusy(on: boolean, which: string): void {
  busyBtn = on ? which : '';
  const b = byId('swStart');
  if (b) (b as HTMLButtonElement).disabled = on;
}

async function startRun(): Promise<void> {
  const ta = byId('swGoal') as HTMLTextAreaElement | null;
  const goal = String((ta && ta.value) || '').trim();
  if (goal.length < 2) { setErr('先写清楚目标：要回答什么、范围、期望产出。'); if (ta) ta.focus(); return; }
  const num = (id: string, dft: number): number => {
    const x = byId(id) as HTMLInputElement | null;
    const v = x ? Number(x.value) : NaN;
    return (v === v && v > 0) ? v : dft;
  };
  const aw = byId('swAllowWrite') as HTMLInputElement | null;
  const au = byId('swAuto') as HTMLInputElement | null;
  const opts = {
    max_subtasks: num('swMaxSub', 6), max_workers: num('swMaxW', 3),
    allow_write: !!(aw && aw.checked), auto: !!(au && au.checked),
  };
  setErr('');
  setBtnBusy(true, 'start');
  try {
    const r = await call('swarm_run', goal, opts);
    if (!r || !r.ok) {
      setErr('启动失败：' + ((r && r.error) || '未知原因'));
      return;
    }
    stats.starts++;
    if (ta) ta.value = '';
    selected = String(r.run_id || '');
    lastSig = '';
    setErr('');
    await refresh(true);
    kickPoll();
  } finally {
    setBtnBusy(false, 'start');
  }
}

async function selectRun(rid: string): Promise<void> {
  selected = String(rid || '');
  lastSig = '';
  draftClear();
  snap = null;
  await refresh(true);
}

function draftClear(): void {
  for (const k of Object.keys(draft)) delete draft[k];
}

async function onRunClick(ev: Event): Promise<void> {
  const t = (ev.target as HTMLElement).closest('[data-act]') as HTMLElement | null;
  if (!t) return;
  const act = t.getAttribute('data-act') || '';
  const sid = t.getAttribute('data-sid') || '';
  const rid = String((snap && snap.run_id) || selected || '');
  if (!rid) return;
  if (act === 'open') {
    setErr('');
    const r = await call('swarm_open', rid);
    if (!r || !r.ok) setErr('打开目录失败：' + ((r && r.error) || '未知原因'));
    return;
  }
  if (act === 'steer') {
    const txt = String(draft['steer:' + sid] || '').trim();
    if (!txt) { setErr('先输入要追加给 ' + sid + ' 的指示。'); return; }
    setErr('');
    const r = await call('swarm_steer', rid, sid, txt);
    if (!r || !r.ok) { setErr('追加指示失败：' + ((r && r.error) || '未知原因')); return; }
    stats.steers++;
    draft['steer:' + sid] = '';
    if (r.mode === 'ended') setErr('提示：' + sid + ' 已结束，这条指示没生效；要按它重做请点「重跑」（备注已填）。');
    await refresh(true);
    return;
  }
  if (act === 'retry') {
    const note = String(draft['steer:' + sid] || '').trim();
    setErr('');
    const r = await call('swarm_retry', rid, sid, note);
    if (!r || !r.ok) { setErr('重跑失败：' + ((r && r.error) || '未知原因')); return; }
    stats.retries++;
    draft['steer:' + sid] = '';
    await refresh(true);
    return;
  }
  if (act === 'cancel_sub') {
    setErr('');
    const r = await call('swarm_cancel_sub', rid, sid);
    if (!r || !r.ok) { setErr('取消子任务失败：' + ((r && r.error) || '未知原因')); return; }
    await refresh(true);
    return;
  }
  if (act === 'pause' || act === 'resume' || act === 'cancel') {
    if (act === 'cancel' && typeof (window as any).confirm === 'function'
        && !(window as any).confirm('取消整轮蜂群？正在跑的子代理会停下，排队的不会执行，结果按已完成的汇总。')) return;
    setErr('');
    const r = await call('swarm_' + act, rid);
    if (!r || !r.ok) { setErr('操作失败：' + ((r && r.error) || '未知原因')); return; }
    if (act === 'cancel') stats.cancels++;
    await refresh(true);
  }
}

async function refresh(force: boolean): Promise<void> {
  if (pollBusy) return;
  pollBusy = true;
  stats.polls++;
  try {
    const lr = await call('swarm_list', 30);
    if (lr && lr.ok && Array.isArray(lr.runs)) runs = lr.runs as RunRow[];
    if (!selected && runs.length) selected = String(runs[0].run_id || '');
    if (selected) {
      const sr = await call('swarm_status', selected);
      if (sr && sr.ok && sr.run) {
        snap = sr.run as Snap;
        const sig = JSON.stringify([snap.status, snap.paused, snap.elapsed_ms, snap.subtasks, snap.audit, snap.final, snap.error]);
        if (force || sig !== lastSig) {
          lastSig = sig;
          renderRuns();
          renderRun();
        }
      } else {
        snap = null;
        renderRun();
        if (sr && sr.error) setErr(sr.error);
      }
    } else {
      snap = null;
      renderRuns();
      renderRun();
    }
    const tag = byId('swarmNavTag');
    if (tag) {
      const liveN = runs.filter((r) => r.live && isActive(r.status)).length;
      tag.textContent = liveN ? '运行中 ' + liveN : '本机';
    }
  } finally {
    pollBusy = false;
  }
}

function kickPoll(): void {
  if (pollTimer) return;
  pollTimer = setInterval(() => {
    const box = byId('swBox');
    if (!box || !box.classList.contains('on')) return;
    tick++;
    const liveNow = !!(snap && snap.live && isActive(snap.status));
    const anyLive = runs.some((r) => r.live && isActive(r.status));
    // 有活任务：每拍都查；全都结束了：每 4 拍（≈5s）轻刷一次列表
    if (liveNow || anyLive || tick % 4 === 0) void refresh(false);
  }, 1200);
}

function stopPoll(): void {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
}

export function open(): void {
  stats.opens++;
  const box = build();
  box.classList.add('on');
  setErr('');
  void refresh(true).then(() => kickPoll());
}

export function close(): void {
  const box = byId('swBox');
  if (box) box.classList.remove('on');
  stopPoll();
}

export function install(): void {
  const w = window as any;
  w.swarmOpen = open;
  w.swarmClose = close;
  w.__dfySwarm = { open, close, refresh, stats, version: '0.1.0' };
  // 后端事件钩子：收到 subtask/done/plan 等事件时去抖刷新（轮询仍兜底）
  w.__dfyOnSwarm = (kind: string, _payload?: any) => {
    stats.events++;
    const box = byId('swBox');
    if (!box || !box.classList.contains('on')) return;
    if (evTimer) return;
    evTimer = setTimeout(() => {
      evTimer = null;
      const b2 = byId('swBox');
      if (b2 && b2.classList.contains('on')) void refresh(false);
    }, 220);
  };
  setTimeout(() => { void (async () => {
    const lr = await call('swarm_list', 10);
    if (lr && lr.ok && Array.isArray(lr.runs)) {
      const liveN = (lr.runs as RunRow[]).filter((r) => r.live && isActive(r.status)).length;
      const tag = byId('swarmNavTag');
      if (tag) tag.textContent = liveN ? '运行中 ' + liveN : '本机';
    }
  })(); }, 4200);
}