// 定时任务（第 126 块）：豆包式「定时任务」一级入口。
//
// 数据在后端 dfy_cron.py（<DATA>/cron_jobs.json），这里只管界面：
// 左栏任务列表、右侧详情/表单，四种周期：一次、每天、每周、每 N 分钟。
// 样式自包含（注入 #cronSkin），不改 legacy.css。

export const stats = { opens: 0, creates: 0, runs: 0, deletes: 0 };

let jobs: any[] = [];
let activeId = '';
let mode: 'view' | 'new' | 'edit' = 'new';
let form: any = blank();
let saving = false;

function blank(): any {
  const d = new Date(Date.now() + 60 * 60 * 1000);
  const pad = (n: number) => String(n).padStart(2, '0');
  const at = d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) +
    'T' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  return { id: '', title: '', prompt: '', kind: 'once', at, time: '09:00', days: [0], every: 60, enabled: true };
}

function api(): any {
  return (window as any).pywebview?.api || {};
}

async function call(name: string, ...args: any[]): Promise<any> {
  const a = api();
  const f = a[name];
  if (typeof f !== 'function') return { ok: false, error: '接口不在：' + name };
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

const WEEK = ['一', '二', '三', '四', '五', '六', '日'];

function desc(j: any): string {
  if (j.kind === 'once') return '一次 · ' + (j.at || '未设时间').replace('T', ' ');
  if (j.kind === 'daily') return '每天 ' + (j.time || '09:00');
  if (j.kind === 'weekly') {
    const ds = (j.days || []).map((d: number) => WEEK[d] || '?').join('、');
    return '每周' + ds + ' ' + (j.time || '09:00');
  }
  if (j.kind === 'interval') return '每 ' + (j.every || 60) + ' 分钟';
  return '未设置';
}

function soon(n: number | null): string {
  if (n == null) return '不再执行';
  if (n <= 0) return '马上';
  if (n < 60) return '不到 1 分钟';
  if (n < 3600) return Math.round(n / 60) + ' 分钟后';
  if (n < 86400) return Math.round(n / 3600) + ' 小时后';
  return Math.round(n / 86400) + ' 天后';
}

function ensureSkin(): void {
  if (byId('cronSkin')) return;
  const st = document.createElement('style');
  st.id = 'cronSkin';
  st.textContent = [
    '#cronBox{display:none;position:fixed;inset:0;z-index:9997;background:rgba(0,0,0,.6);align-items:center;justify-content:center}',
    '#cronBox.on{display:flex}',
    '.cron-win{width:min(1080px,94vw);height:min(760px,90vh);display:flex;flex-direction:column;background:#0b0e13;',
    '  border:1px solid rgba(255,255,255,.1);border-radius:14px;overflow:hidden;box-shadow:0 24px 80px rgba(0,0,0,.6)}',
    '.cron-head{display:flex;align-items:center;gap:12px;padding:14px 18px;border-bottom:1px solid rgba(255,255,255,.07)}',
    '.cron-title{font-size:15.5px;font-weight:650;color:#eaf1fa}',
    '.cron-sub{font-size:11.5px;color:#8b98ab;margin-top:3px;max-width:620px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.cron-main{flex:1;display:flex;min-height:0}',
    '.cron-list{width:40%;min-width:280px;overflow:auto;border-right:1px solid rgba(255,255,255,.07);padding:6px 0}',
    '.cron-row{padding:11px 16px;cursor:pointer;border-left:2px solid transparent}',
    '.cron-row:hover{background:rgba(255,255,255,.035)}',
    '.cron-row.on{background:rgba(76,154,255,.1);border-left-color:#4c9aff}',
    '.cron-rt{display:flex;align-items:center;gap:7px;font-size:13px;color:#e6eefb}',
    '.cron-rm{font-size:11.5px;color:#7f8ca0;margin-top:4px;display:flex;gap:8px;flex-wrap:wrap}',
    '.cron-badge{font-size:10px;padding:1px 6px;border-radius:6px;background:#1a2430;color:#8ea2bd}',
    '.cron-badge.off{background:#2a1d22;color:#c98b9a}',
    '.cron-badge.run{background:#16283a;color:#7fb6ff}',
    '.cron-pane{flex:1;overflow:auto;padding:16px 20px;min-width:0}',
    '.cron-empty{padding:60px 20px;text-align:center;color:#7f8ca0;font-size:13px;line-height:2}',
    '.cron-field{margin-bottom:14px}',
    '.cron-label{font-size:12px;color:#9aa7bb;margin-bottom:6px}',
    '.cron-in,.cron-ta{width:100%;box-sizing:border-box;border-radius:9px;border:1px solid rgba(255,255,255,.12);',
    '  background:#10151c;color:#dbe6f5;padding:8px 11px;font-size:13px;font-family:inherit;outline:none}',
    '.cron-in:focus,.cron-ta:focus{border-color:rgba(76,154,255,.55)}',
    '.cron-ta{height:120px;resize:vertical;line-height:1.7}',
    '.cron-days{display:flex;gap:6px;flex-wrap:wrap}',
    '.cron-day{padding:5px 11px;border-radius:8px;border:1px solid rgba(255,255,255,.12);background:#10151c;',
    '  color:#9aa7bb;font-size:12px;cursor:pointer}',
    '.cron-day.on{background:rgba(76,154,255,.16);border-color:rgba(76,154,255,.55);color:#dbe9ff}',
    '.cron-actions{display:flex;gap:8px;margin-top:18px;flex-wrap:wrap}',
    '.cron-btn{height:32px;padding:0 14px;border-radius:9px;border:1px solid rgba(255,255,255,.14);background:#141a23;',
    '  color:#cdd8e8;font-size:12.5px;cursor:pointer;font-family:inherit}',
    '.cron-btn:hover{background:#1b232e;color:#fff}',
    '.cron-btn.pri{background:#2f6fe4;border-color:#3b7cf0;color:#fff}',
    '.cron-btn.pri:hover{background:#3b7cf0}',
    '.cron-btn.dan:hover{background:#3a1e24;border-color:#7a3441;color:#ffb3bf}',
    '.cron-answer{margin-top:14px;padding:12px;border-radius:9px;background:#10151c;border:1px solid rgba(255,255,255,.07);',
    '  font-size:13px;line-height:1.75;color:#c7d3e3;white-space:pre-wrap;word-break:break-word}',
    '.cron-err{font-size:12.5px;color:#ff9aa8;margin-top:10px}',
  ].join('\n');
  document.head.appendChild(st);
}

function build(): HTMLElement {
  const old = byId('cronBox');
  if (old) return old;
  ensureSkin();
  const box = document.createElement('div');
  box.id = 'cronBox';
  box.innerHTML = [
    '<section class="cron-win">',
    '  <div class="cron-head">',
    '    <div style="min-width:0"><div class="cron-title">⏰ 定时任务</div>',
    '      <div class="cron-sub" id="cronSub">到点自动跑，结果留在这里</div></div>',
    '    <div style="margin-left:auto;display:flex;gap:7px">',
    '      <button class="hub-btn" id="cronNew">+ 新建任务</button>',
    '      <button class="hub-btn" id="cronRefresh">⟳ 刷新</button>',
    '      <button class="hub-btn hub-x" id="cronX">×</button>',
    '    </div>',
    '  </div>',
    '  <div class="cron-main">',
    '    <div class="cron-list" id="cronList"></div>',
    '    <div class="cron-pane" id="cronPane"></div>',
    '  </div>',
    '</section>',
  ].join('');
  document.body.appendChild(box);

  box.addEventListener('click', (e) => { if (e.target === box) close(); });
  const x = byId('cronX'); if (x) x.addEventListener('click', () => close());
  const rb = byId('cronRefresh'); if (rb) rb.addEventListener('click', () => { void load(); });
  const nb = byId('cronNew');
  if (nb) nb.addEventListener('click', () => { stats.creates++; startNew(); });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const b = byId('cronBox');
    if (b && b.classList.contains('on')) { e.stopPropagation(); close(); }
  });
  return box;
}

function renderList(): void {
  const box = byId('cronList');
  if (!box) return;
  if (!jobs.length) {
    box.innerHTML = '<div class="cron-empty">还没有任务。<br>点右上「+ 新建任务」。</div>';
    return;
  }
  box.innerHTML = jobs.map((j) => {
    const badge = j.running
      ? '<span class="cron-badge run">跑着</span>'
      : (j.enabled ? '' : '<span class="cron-badge off">已停</span>');
    const last = j.lastStatus === 'ok' ? '上次成功' : (j.lastStatus === 'fail' ? '上次失败' : '未跑过');
    return '<div class="cron-row' + (j.id === activeId ? ' on' : '') + '" data-id="' + esc(j.id) + '">' +
      '<div class="cron-rt">' + esc(j.title) + badge + '</div>' +
      '<div class="cron-rm"><span>' + esc(desc(j)) + '</span><span>' +
      (j.enabled ? soon(j.nextIn) : '已停用') + '</span><span>' + last + '</span></div>' +
      '</div>';
  }).join('');
  box.querySelectorAll('.cron-row').forEach((el) => {
    el.addEventListener('click', () => {
      activeId = (el as HTMLElement).getAttribute('data-id') || '';
      mode = 'view';
      renderList();
      renderPane();
    });
  });
}

function viewPane(j: any): void {
  const pane = byId('cronPane');
  if (!pane) return;
  const ans = j.lastAnswer
    ? '<div class="cron-label" style="margin-top:16px">上次结果' +
      (j.lastStatus === 'fail' ? '（失败）' : '') + '</div><div class="cron-answer">' + esc(j.lastAnswer) + '</div>'
    : '<div class="cron-empty" style="padding:30px 0">这个任务还没跑过。</div>';
  pane.innerHTML = [
    '<div style="font-size:15px;color:#eaf1fa;font-weight:650">' + esc(j.title) + '</div>',
    '<div class="cron-rm" style="margin-top:6px"><span>' + esc(desc(j)) + '</span><span>下次：' +
    esc(j.nextRun || '不再执行') + '（' + soon(j.nextIn) + '）</span><span>已跑 ' + (j.runs || 0) + ' 次</span></div>',
    '<div class="cron-label" style="margin-top:16px">任务内容</div>',
    '<div class="cron-answer">' + esc(j.prompt) + '</div>',
    ans,
    '<div class="cron-actions">',
    '  <button class="cron-btn pri" data-act="run">立即运行</button>',
    '  <button class="cron-btn" data-act="toggle">' + (j.enabled ? '停用' : '启用') + '</button>',
    '  <button class="cron-btn" data-act="edit">编辑</button>',
    '  <button class="cron-btn dan" data-act="del">删除</button>',
    '</div>',
  ].join('');
  pane.querySelectorAll('[data-act]').forEach((el) => {
    el.addEventListener('click', () => {
      const act = (el as HTMLElement).getAttribute('data-act');
      void doAct(act || '', j);
    });
  });
}

async function doAct(act: string, j: any): Promise<void> {
  if (act === 'run') {
    stats.runs++;
    const r = await call('cron_run', j.id);
    if (!r || !r.ok) { alert('运行失败：' + ((r && r.error) || '未知')); return; }
    setTimeout(() => { void load(); }, 1200);
    return;
  }
  if (act === 'toggle') {
    await call('cron_toggle', j.id, null);
    void load();
    return;
  }
  if (act === 'del') {
    if (!confirm('删除任务「' + j.title + '」？')) return;
    stats.deletes++;
    await call('cron_remove', j.id);
    activeId = '';
    void load();
    return;
  }
  if (act === 'edit') {
    form = {
      id: j.id, title: j.title, prompt: j.prompt, kind: j.kind,
      at: (j.at || '').replace(' ', 'T'), time: j.time || '09:00',
      days: (j.days || [0]).slice(), every: j.every || 60, enabled: !!j.enabled,
    };
    mode = 'edit';
    renderList();
    renderPane();
  }
}

function startNew(): void {
  form = blank();
  activeId = '';
  mode = 'new';
  renderList();
  renderPane();
}

function formPane(): void {
  const pane = byId('cronPane');
  if (!pane) return;
  pane.innerHTML = [
    '<div style="font-size:15px;color:#eaf1fa;font-weight:650">' + (mode === 'edit' ? '编辑任务' : '新建任务') + '</div>',
    '<div class="cron-field" style="margin-top:16px"><div class="cron-label">标题</div>',
    '  <input class="cron-in" id="cfTitle" placeholder="例如：每天早上看行业新闻" value="' + esc(form.title) + '"></div>',
    '<div class="cron-field"><div class="cron-label">要它做什么</div>',
    '  <textarea class="cron-ta" id="cfPrompt" placeholder="写清楚要什么结果，比如：查一下今天芯片行业的三条重要新闻，每条一句话，带来源。">' + esc(form.prompt) + '</textarea></div>',
    '<div class="cron-field" style="display:flex;gap:10px;flex-wrap:wrap">',
    '  <div style="flex:1;min-width:150px"><div class="cron-label">周期</div>',
    '    <select class="cron-in" id="cfKind">',
    '      <option value="once">只跑一次</option><option value="daily">每天</option>',
    '      <option value="weekly">每周</option><option value="interval">每隔一段时间</option>',
    '    </select></div>',
    '  <div style="flex:1;min-width:150px" id="cfAtWrap"><div class="cron-label">时间点</div>',
    '    <input class="cron-in" type="datetime-local" id="cfAt" value="' + esc(form.at) + '"></div>',
    '  <div style="flex:1;min-width:150px" id="cfTimeWrap"><div class="cron-label">几点</div>',
    '    <input class="cron-in" type="time" id="cfTime" value="' + esc(form.time) + '"></div>',
    '  <div style="flex:1;min-width:120px" id="cfEveryWrap"><div class="cron-label">间隔（分钟）</div>',
    '    <input class="cron-in" type="number" min="1" id="cfEvery" value="' + esc(String(form.every)) + '"></div>',
    '</div>',
    '<div class="cron-field" id="cfDaysWrap"><div class="cron-label">星期几</div>',
    '  <div class="cron-days" id="cfDays">' +
    WEEK.map((w, i) => '<span class="cron-day' + (form.days.indexOf(i) >= 0 ? ' on' : '') +
      '" data-day="' + i + '">周' + w + '</span>').join('') + '</div></div>',
    '<div class="cron-err" id="cfErr"></div>',
    '<div class="cron-actions">',
    '  <button class="cron-btn pri" id="cfSave">保存</button>',
    '  <button class="cron-btn" id="cfCancel">取消</button>',
    '</div>',
  ].join('');

  const sel = byId('cfKind') as HTMLSelectElement | null;
  if (sel) {
    sel.value = form.kind;
    sel.addEventListener('change', () => { form.kind = sel.value; syncForm(); });
  }
  const days = byId('cfDays');
  if (days) {
    days.querySelectorAll('.cron-day').forEach((el) => {
      el.addEventListener('click', () => {
        const d = Number((el as HTMLElement).getAttribute('data-day'));
        const i = form.days.indexOf(d);
        if (i >= 0) form.days.splice(i, 1); else form.days.push(d);
        if (!form.days.length) form.days.push(d);
        el.classList.toggle('on');
      });
    });
  }
  const sv = byId('cfSave');
  if (sv) sv.addEventListener('click', () => { void save(); });
  const cc = byId('cfCancel');
  if (cc) cc.addEventListener('click', () => { mode = jobs.length ? 'view' : 'new'; renderPane(); });
  syncForm();
}

function syncForm(): void {
  const show = (id: string, on: boolean) => {
    const el = byId(id);
    if (el) el.style.display = on ? '' : 'none';
  };
  show('cfAtWrap', form.kind === 'once');
  show('cfTimeWrap', form.kind === 'daily' || form.kind === 'weekly');
  show('cfDaysWrap', form.kind === 'weekly');
  show('cfEveryWrap', form.kind === 'interval');
}

async function save(): Promise<void> {
  if (saving) return;
  const g = (id: string) => (byId(id) as HTMLInputElement | null);
  const t = g('cfTitle'), p = g('cfPrompt'), at = g('cfAt'), tm = g('cfTime'), ev = g('cfEvery');
  const data: any = {
    id: form.id || '',
    title: (t && t.value || '').trim(),
    prompt: (p && p.value || '').trim(),
    kind: form.kind,
    at: ((at && at.value) || form.at || '').replace('T', ' '),
    time: (tm && tm.value) || form.time,
    days: form.days.slice(),
    every: Number((ev && ev.value) || form.every || 60),
    enabled: form.enabled !== false,
  };
  const err = byId('cfErr');
  if (!data.prompt) { if (err) err.textContent = '任务内容不能为空'; return; }
  saving = true;
  const r = data.id ? await call('cron_update', data.id, data) : await call('cron_add', data);
  saving = false;
  if (!r || !r.ok) {
    if (err) err.textContent = (r && r.error) || '保存失败';
    return;
  }
  if (err) err.textContent = '';
  const jid = (r.job && r.job.id) || data.id;
  mode = 'view';
  activeId = jid;
  await load();
  if (r.job) { activeId = jid; renderList(); renderPane(); }
}

function renderPane(): void {
  if (mode !== 'view') { formPane(); return; }
  const j = jobs.filter((x) => x.id === activeId)[0];
  if (!j) {
    const pane = byId('cronPane');
    if (pane) pane.innerHTML = '<div class="cron-empty">左边选一个任务，或点右上「+ 新建任务」。</div>';
    return;
  }
  viewPane(j);
}

async function load(): Promise<void> {
  const r = await call('cron_list');
  if (!r || !r.ok) {
    const pane = byId('cronPane');
    if (pane) pane.innerHTML = '<div class="cron-empty">读不出来：' + esc((r && r.error) || '未知原因') + '</div>';
    return;
  }
  jobs = r.jobs || [];
  const sub = byId('cronSub');
  if (sub) {
    sub.textContent = jobs.length + ' 个任务 · 默认模型 ' + (r.defaultModel || '本机默认');
    sub.title = '数据在 ' + (r.file || 'cron_jobs.json') + '\n任务里没填模型时用上面这个跑';
  }
  if (!activeId && jobs.length) activeId = jobs[0].id;
  renderList();
  if (mode === 'view') renderPane();
}

export function open(): void {
  stats.opens++;
  const box = build();
  box.classList.add('on');
  mode = 'view';
  void load();
}

export function close(): void {
  const box = byId('cronBox');
  if (box) box.classList.remove('on');
}

export function install(): void {
  const w = window as any;
  w.cronOpen = open;
  w.cronClose = close;
  w.__dfyCron = { open, close, load, stats, version: '0.1.0' };
}