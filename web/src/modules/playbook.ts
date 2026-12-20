// 经验手册（待确认候选 + 已生效手册）——给「夜间巩固 / 经验沉淀」一个长期的人工确认入口。
//
// 背景：dfy_consolidate 每晚把当天工作会话沉淀成候选（记忆新增 add / 遗忘建议 forget / 经验 playbook），
// 只写 <DATA>/consolidate/pending.json，必须 consolidate_accept(cid) 人工确认才会写进 memory.json / playbook.json。
// 之前界面没有入口，只能在页面控制台调 window.pywebview.api。这里做成和「定时任务」同款弹窗：
// 侧栏「经验手册」打开 → 待确认候选逐条 接受/拒绝（或全部拒绝）→ 已生效的手册可停用。
//
// 后端接口（大肥鱼AI.py window.expose，dfy_consolidate / dfy_playbook 包装）：
//   consolidate_pending() -> {ok, run_id, candidates[], forget[], playbook[], quality{}}
//   consolidate_accept(cid) / consolidate_reject(cid) -> {ok, ...}
//   playbook_list("active") -> {ok, items[], active}
//   playbook_retire(pid) -> {ok, ...}
// 样式自包含（注入 #pbSkin），不改 legacy.css。

export const stats = { opens: 0, loads: 0, accepts: 0, rejects: 0, retires: 0 };

type Cand = { cid: string; action: string; status?: string; title?: string; text?: string; when?: string;
  tip?: string; evidence?: string; reason?: string; confidence?: number; src?: string; kind?: string };
type PbEntry = { id: string; title?: string; when?: string; tip?: string; src?: string;
  uses?: number; ok?: number; fail?: number; status?: string };

let pending: Cand[] = [];
let active: PbEntry[] = [];
let busy = false;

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

// 后端 pending() 返回整份 pending.json（含已 accepted/rejected 的历史记录），界面只认还没拍板的。
function isPending(c: Cand | null | undefined): boolean {
  return !!c && (!c.status || c.status === 'pending');
}

function esc(s: any): string {
  return String(s == null ? '' : s).replace(/[&<>"]/g, (c) =>
    c === '&' ? '&amp;' : c === '<' ? '&lt;' : c === '>' ? '&gt;' : '&quot;');
}

function ensureSkin(): void {
  if (byId('pbSkin')) return;
  const st = document.createElement('style');
  st.id = 'pbSkin';
  st.textContent = [
    '#pbBox{display:none;position:fixed;inset:0;z-index:9997;background:rgba(0,0,0,.6);align-items:center;justify-content:center}',
    '#pbBox.on{display:flex}',
    '.pb-win{width:min(860px,94vw);height:min(760px,90vh);display:flex;flex-direction:column;background:#0b0e13;',
    '  border:1px solid rgba(255,255,255,.1);border-radius:14px;overflow:hidden;box-shadow:0 24px 80px rgba(0,0,0,.6)}',
    '.pb-head{display:flex;align-items:center;gap:12px;padding:14px 18px;border-bottom:1px solid rgba(255,255,255,.07)}',
    '.pb-title{font-size:15.5px;font-weight:650;color:#eaf1fa}',
    '.pb-sub{font-size:11.5px;color:#8b98ab;margin-top:3px;max-width:560px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.pb-body{flex:1;overflow:auto;padding:14px 18px 18px;min-height:0}',
    '.pb-sec{display:flex;align-items:center;gap:8px;margin:6px 0 8px;font-size:12.5px;color:#9fb0c8;font-weight:600}',
    '.pb-sec .n{font-weight:400;color:#7f8ca0}',
    '.pb-card{border:1px solid rgba(255,255,255,.08);background:#10151c;border-radius:10px;padding:11px 13px;margin-bottom:9px}',
    '.pb-card-top{display:flex;align-items:center;gap:8px;flex-wrap:wrap}',
    '.pb-kind{font-size:10.5px;padding:1px 7px;border-radius:6px;background:#16283a;color:#7fb6ff}',
    '.pb-kind.add{background:#142e22;color:#7fdca6}',
    '.pb-kind.forget{background:#2a1d22;color:#d59aa8}',
    '.pb-ct{font-size:13.5px;color:#e6eefb;font-weight:600;word-break:break-word}',
    '.pb-meta{font-size:11px;color:#7f8ca0;margin-left:auto;white-space:nowrap}',
    '.pb-line{font-size:12.5px;line-height:1.75;color:#c7d3e3;margin-top:5px;word-break:break-word}',
    '.pb-line b{color:#9fb0c8;font-weight:500}',
    '.pb-ev{font-size:11.5px;color:#7f8ca0;margin-top:4px;word-break:break-word}',
    '.pb-acts{display:flex;gap:8px;margin-top:9px}',
    '.pb-btn{height:28px;padding:0 13px;border-radius:8px;border:1px solid rgba(255,255,255,.14);background:#141a23;',
    '  color:#cdd8e8;font-size:12px;cursor:pointer;font-family:inherit}',
    '.pb-btn:hover{background:#1b232e;color:#fff}',
    '.pb-btn:disabled{opacity:.45;cursor:default}',
    '.pb-btn.pri{background:#2f6fe4;border-color:#3b7cf0;color:#fff}',
    '.pb-btn.pri:hover{background:#3b7cf0}',
    '.pb-btn.dan:hover{background:#3a1e24;border-color:#7a3441;color:#ffb3bf}',
    '.pb-empty{padding:26px 12px;text-align:center;color:#7f8ca0;font-size:12.5px;line-height:2;border:1px dashed rgba(255,255,255,.09);border-radius:10px;margin-bottom:12px}',
    '.pb-err{font-size:12.5px;color:#ff9aa8;margin-top:8px;min-height:16px;white-space:pre-wrap}',
  ].join('\n');
  document.head.appendChild(st);
}

function build(): HTMLElement {
  const old = byId('pbBox');
  if (old) return old;
  ensureSkin();
  const box = document.createElement('div');
  box.id = 'pbBox';
  box.innerHTML = [
    '<section class="pb-win">',
    '  <div class="pb-head">',
    '    <div style="min-width:0"><div class="pb-title">🧠 经验手册</div>',
    '      <div class="pb-sub" id="pbSub">夜间巩固生成的候选，等你确认后才会生效</div></div>',
    '    <div style="margin-left:auto;display:flex;gap:7px">',
    '      <button class="pb-btn" id="pbRefresh">⟳ 刷新</button>',
    '      <button class="pb-btn dan" id="pbRejectAll" style="display:none">全部拒绝</button>',
    '      <button class="hub-btn hub-x" id="pbX">×</button>',
    '    </div>',
    '  </div>',
    '  <div class="pb-body">',
    '    <div class="pb-sec">待确认候选 <span class="n" id="pbPendN"></span></div>',
    '    <div id="pbPendList"></div>',
    '    <div class="pb-sec" style="margin-top:16px">已生效的手册 <span class="n" id="pbActN"></span></div>',
    '    <div id="pbActList"></div>',
    '    <div class="pb-err" id="pbErr"></div>',
    '  </div>',
    '</section>',
  ].join('');
  document.body.appendChild(box);

  box.addEventListener('click', (e) => { if (e.target === box) close(); });
  const x = byId('pbX'); if (x) x.addEventListener('click', () => close());
  const rb = byId('pbRefresh'); if (rb) rb.addEventListener('click', () => { void load(); });
  const ra = byId('pbRejectAll'); if (ra) ra.addEventListener('click', () => { void rejectAll(); });
  bindLists();
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const b = byId('pbBox');
    if (b && b.classList.contains('on')) { e.stopPropagation(); close(); }
  });
  return box;
}

function err(txt: string): void {
  const e = byId('pbErr');
  if (e) e.textContent = txt || '';
}

function kindOf(c: Cand): [string, string] {
  if (c.action === 'add') return ['add', '记忆新增'];
  if (c.action === 'forget') return ['forget', '遗忘建议'];
  return ['', '经验'];
}

function pendCard(c: Cand): string {
  const [kcls, klabel] = kindOf(c);
  const title = c.action === 'playbook' ? (c.title || '') : (c.text || c.title || '');
  const conf = typeof c.confidence === 'number' ? '置信 ' + c.confidence.toFixed(2) : '';
  const src = c.src === 'rule' ? '规则提炼' : (c.src === 'model' ? '模型提炼' : (c.src || ''));
  const meta = [conf, src].filter(Boolean).join(' · ');
  const whenLine = c.action === 'playbook' && c.when ? '<div class="pb-line"><b>何时用：</b>' + esc(c.when) + '</div>' : '';
  const tipLine = c.tip ? '<div class="pb-line"><b>' + (c.action === 'playbook' ? '要点：' : '建议：') + '</b>' + esc(c.tip) + '</div>' : '';
  const reasonLine = c.action === 'forget' && c.reason ? '<div class="pb-line"><b>原因：</b>' + esc(c.reason) + '</div>' : '';
  const evLine = c.evidence ? '<div class="pb-ev">依据：' + esc(c.evidence) + '</div>' : '';
  return [
    '<div class="pb-card" data-cid="' + esc(c.cid) + '">',
    '  <div class="pb-card-top"><span class="pb-kind ' + kcls + '">' + klabel + '</span>',
    '    <span class="pb-ct">' + esc(title) + '</span>',
    (meta ? '    <span class="pb-meta">' + esc(meta) + '</span>' : ''),
    '  </div>',
    whenLine, tipLine, reasonLine, evLine,
    '  <div class="pb-acts">',
    '    <button class="pb-btn pri" data-act="accept">接受</button>',
    '    <button class="pb-btn dan" data-act="reject">拒绝</button>',
    '  </div>',
    '</div>',
  ].join('');
}

function actCard(e: PbEntry): string {
  const title = e.title || '(无标题)';
  const whenLine = e.when ? '<div class="pb-line"><b>何时用：</b>' + esc(e.when) + '</div>' : '';
  const tipLine = e.tip ? '<div class="pb-line"><b>要点：</b>' + esc(e.tip) + '</div>' : '';
  const stat = '用过 ' + (e.uses || 0) + ' 次 · 成 ' + (e.ok || 0) + ' / 败 ' + (e.fail || 0);
  return [
    '<div class="pb-card" data-pid="' + esc(e.id) + '">',
    '  <div class="pb-card-top"><span class="pb-ct">' + esc(title) + '</span>',
    '    <span class="pb-meta">' + esc(stat) + '</span></div>',
    whenLine, tipLine,
    '  <div class="pb-acts"><button class="pb-btn dan" data-act="retire">停用</button></div>',
    '</div>',
  ].join('');
}

function render(): void {
  const pl = byId('pbPendList');
  const al = byId('pbActList');
  const pn = byId('pbPendN');
  const an = byId('pbActN');
  const ra = byId('pbRejectAll');
  if (pn) pn.textContent = pending.length ? '（' + pending.length + ' 条）' : '';
  if (an) an.textContent = active.length ? '（' + active.length + ' 条）' : '';
  if (ra) (ra as HTMLElement).style.display = pending.length ? '' : 'none';
  if (pl) {
    pl.innerHTML = pending.length
      ? pending.map(pendCard).join('')
      : '<div class="pb-empty">目前没有待确认的经验候选。<br>每晚 03:30 夜间巩固会自动从当天工作会话里提炼候选，出现在这里。</div>';
  }
  if (al) {
    al.innerHTML = active.length
      ? active.map(actCard).join('')
      : '<div class="pb-empty">手册还是空的——确认一条候选后，它会在这里生效，并自动注入后续「新工作任务」会话。</div>';
  }
}

function bindLists(): void {
  const pl = byId('pbPendList');
  const al = byId('pbActList');
  if (pl) {
    pl.onclick = async (ev) => {
      const t = ev.target as HTMLElement;
      const act = t && t.getAttribute ? t.getAttribute('data-act') : '';
      if (act !== 'accept' && act !== 'reject') return;
      if (busy) return;
      const card = t.closest('[data-cid]') as HTMLElement | null;
      if (!card) return;
      const cid = card.getAttribute('data-cid') || '';
      busy = true; err('');
      try {
        const r = act === 'accept' ? await call('consolidate_accept', cid) : await call('consolidate_reject', cid);
        if (act === 'accept') stats.accepts++; else stats.rejects++;
        if (!r || !r.ok) {
          const e = r && (r.error || (r.result && r.result.error));
          err((act === 'accept' ? '接受失败：' : '拒绝失败：') + (e || '未知原因'));
        }
      } finally {
        busy = false;
      }
      await load();
    };
  }
  if (al) {
    al.onclick = async (ev) => {
      const t = ev.target as HTMLElement;
      if (!t || t.getAttribute('data-act') !== 'retire' || busy) return;
      const card = t.closest('[data-pid]') as HTMLElement | null;
      if (!card) return;
      if (typeof (window as any).confirm === 'function' &&
          !(window as any).confirm('停用这条经验？以后的新工作任务不再带它。')) return;
      busy = true; err('');
      try {
        const r = await call('playbook_retire', card.getAttribute('data-pid') || '');
        stats.retires++;
        if (!r || !r.ok) err('停用失败：' + ((r && r.error) || '未知原因'));
      } finally {
        busy = false;
      }
      await load();
    };
  }
}

async function rejectAll(): Promise<void> {
  if (!pending.length || busy) return;
  if (typeof (window as any).confirm === 'function' &&
      !(window as any).confirm('确定拒绝全部 ' + pending.length + ' 条候选？拒绝后不会写进记忆或手册。')) return;
  busy = true; err('');
  const ids = pending.map((c) => c.cid);
  let bad = 0;
  for (const cid of ids) {
    const r = await call('consolidate_reject', cid);
    stats.rejects++;
    if (!r || !r.ok) bad++;
  }
  busy = false;
  if (bad) err('有 ' + bad + ' 条拒绝失败');
  await load();
}

async function refreshBadge(): Promise<void> {
  const r = await call('consolidate_pending');
  if (!r || !r.ok) return;
  const n = [].concat(r.candidates || [], r.forget || [], r.playbook || []).filter(isPending).length;
  const tag = byId('pbNavTag');
  if (tag) tag.textContent = n ? '待确认 ' + n : '本机';
}

export async function load(): Promise<void> {
  stats.loads++;
  err('');
  const [p, a] = await Promise.all([call('consolidate_pending'), call('playbook_list', 'active')]);
  if (p && p.ok) {
    pending = ([].concat(p.candidates || [], p.forget || [], p.playbook || []) as Cand[]).filter(isPending);
  } else {
    pending = [];
    err('读候选失败：' + ((p && p.error) || '未知原因'));
  }
  if (a && a.ok) {
    active = ((a.items || []) as PbEntry[]).filter((x) => x && (x.status || 'active') === 'active');
  } else {
    active = [];
  }
  const sub = byId('pbSub');
  if (sub) {
    const q = (p && p.ok && p.quality) || {};
    const bits = ['待确认 ' + pending.length + ' 条', '已生效 ' + active.length + ' 条'];
    if (q.n_items != null) bits.push('记忆 ' + q.n_items + ' 条');
    if (p && p.run_id) bits.push('最近一轮 ' + p.run_id);
    sub.textContent = bits.join(' · ');
  }
  render();
  const tag = byId('pbNavTag');
  if (tag) tag.textContent = pending.length ? '待确认 ' + pending.length : '本机';
}

export function open(): void {
  stats.opens++;
  const box = build();
  box.classList.add('on');
  void load();
}

export function close(): void {
  const box = byId('pbBox');
  if (box) box.classList.remove('on');
}

export function install(): void {
  const w = window as any;
  w.pbOpen = open;
  w.pbClose = close;
  w.__dfyPlaybook = { open, close, load, stats, version: '0.1.0' };
  // 启动后刷新一次侧栏角标（有接口才刷，失败静默）
  setTimeout(() => { void refreshBadge(); }, 3500);
}