// 资料库（第 124 块）：对齐豆包的一级入口 —— 清单、检索、预览、打开。
//
// 数据在后端 dfy_library.py（DFY_DATA_DIR/library），这里只管界面：
// 打开一次拉一次清单、搜索走整库分块检索、点一行在右侧看正文。
// 样式自包含（注入 #libSkin），不改 legacy.css。

import { mount as mountInspect, refreshIfMounted as refreshInspect, isMounted as inspectMounted } from './libinspect';

export const stats = { opens: 0, searches: 0, reads: 0, refreshes: 0 };

let items: any[] = [];
let lastHits: any[] = [];
let activeRel = '';
let lastQuery = '';
let infoRoot = '';
let curTab = 'files';
let wlItems: any[] = [];
let wlRoot = '';
let wlHidden = 0;
let wlShowAll = false;
let wlMsg = '';
let wlBusy = false;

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

function human(n: number): string {
  if (!n) return '0 B';
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
  if (n < 1024 * 1024 * 1024) return (n / 1048576).toFixed(1) + ' MB';
  return (n / 1073741824).toFixed(2) + ' GB';
}

function ago(ts: number): string {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const diff = (Date.now() - d.getTime()) / 1000;
  if (diff < 60) return '刚刚';
  if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
  if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
  if (diff < 86400 * 30) return Math.floor(diff / 86400) + ' 天前';
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
}

function kindLabel(it: any): string {
  const ext = String(it.ext || '').replace(/^\./, '').toUpperCase();
  if (ext) return ext.slice(0, 3);
  return it.kind === 'doc' ? 'DOC' : it.kind === 'text' ? 'TXT' : 'BIN';
}

function ensureSkin(): void {
  if (byId('libSkin')) return;
  const st = document.createElement('style');
  st.id = 'libSkin';
  st.textContent = [
    '#libBox{display:none;position:fixed;inset:0;z-index:9997;background:rgba(0,0,0,.6);align-items:center;justify-content:center}',
    '#libBox.on{display:flex}',
    '.lib-win{width:min(1120px,94vw);height:min(780px,90vh);display:flex;flex-direction:column;background:#0b0e13;',
    '  border:1px solid rgba(255,255,255,.1);border-radius:14px;overflow:hidden;box-shadow:0 24px 80px rgba(0,0,0,.6)}',
    '.lib-head{display:flex;align-items:center;gap:12px;padding:14px 18px;border-bottom:1px solid rgba(255,255,255,.07);flex:0 0 auto}',
    '.lib-title{font-size:15.5px;font-weight:650;color:#eaf1fa}',
    '.lib-sub{font-size:11.5px;color:#8b98ab;margin-top:3px;max-width:640px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.lib-bar{display:flex;gap:10px;align-items:center;padding:12px 18px;border-bottom:1px solid rgba(255,255,255,.06);flex:0 0 auto}',
    '.lib-q{flex:1;height:34px;border-radius:9px;border:1px solid rgba(255,255,255,.12);background:#10151c;color:#dbe6f5;',
    '  padding:0 12px;font-size:13px;font-family:inherit;outline:none}',
    '.lib-q:focus{border-color:rgba(76,154,255,.55)}',
    '.lib-stat{font-size:11.5px;color:#8b98ab;white-space:nowrap}',
    '.lib-main{flex:1;display:flex;min-height:0}',
    '.lib-list{width:42%;min-width:300px;overflow:auto;border-right:1px solid rgba(255,255,255,.07);padding:6px 0}',
    '.lib-row{display:flex;gap:10px;align-items:center;padding:9px 16px;cursor:pointer;border-left:2px solid transparent}',
    '.lib-row:hover{background:rgba(255,255,255,.035)}',
    '.lib-row.on{background:rgba(76,154,255,.1);border-left-color:#4c9aff}',
    '.lib-ico{font-size:16px;flex:0 0 18px;text-align:center}',
    '.lib-dot{flex:0 0 30px;height:22px;border-radius:6px;background:#16202c;color:#8fb6e8;font-size:10px;',
    '  font-weight:700;letter-spacing:.4px;display:flex;align-items:center;justify-content:center}',
    '.lib-x{flex:1;min-width:0}',
    '.lib-n{font-size:13px;color:#e6eefb;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.lib-m{font-size:11px;color:#7f8ca0;margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.lib-tag{font-size:10px;padding:1px 6px;border-radius:6px;background:#1a2430;color:#8ea2bd;margin-left:6px}',
    '.lib-prev{flex:1;overflow:auto;padding:16px 20px;min-width:0}',
    '.lib-tabs{display:flex;gap:4px;margin-left:14px;background:#101620;border:1px solid rgba(255,255,255,.08);border-radius:8px;padding:2px}',
    '.lib-tab{font-size:11.5px;padding:4px 10px;border-radius:6px;border:0;background:transparent;color:#8b98ab;cursor:pointer;font-family:inherit}',
    '.lib-tab:hover{color:#dbe6f5}',
    '.lib-tab.on{background:#1c2a3d;color:#9ec9ff}',
    '.lib-logic{flex:1;min-height:0;flex-direction:column}',
    '.lib-ph{font-size:12.5px;color:#7f8ca0;margin-bottom:10px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}',
    '.lib-body{font-size:13px;line-height:1.75;color:#cfdae9;white-space:pre-wrap;word-break:break-word;font-family:inherit}',
    '.lib-hit{margin-bottom:14px;padding:10px 12px;border-radius:9px;background:#10151c;border:1px solid rgba(255,255,255,.06);cursor:pointer}',
    '.lib-hit:hover{border-color:rgba(76,154,255,.4)}',
    '.lib-hit .h{font-size:12px;color:#9ec9ff;margin-bottom:5px}',
    '.lib-hit .b{font-size:12.5px;color:#c3cfe0;line-height:1.7;white-space:pre-wrap}',
    '.lib-empty{padding:60px 20px;text-align:center;color:#7f8ca0;font-size:13px;line-height:2}',
    '.lib-cf{font-size:10px;padding:1px 6px;border-radius:6px;margin-left:6px;font-weight:600}',
    '.lib-cf.high{background:#143324;color:#7fe0a8}',
    '.lib-cf.medium{background:#33291a;color:#f0c36a}',
    '.lib-cf.low{background:#3a1c1c;color:#f08c8c}',
    '.lib-prog{font-size:11.5px;color:#9ec9ff;white-space:nowrap}',
    '.lib-wl{flex:1;min-height:0;display:none;flex-direction:column;padding:14px 18px}',
    '.lib-wl-bar{display:flex;gap:10px;align-items:center;margin-bottom:10px;flex-wrap:wrap;flex:0 0 auto}',
    '.lib-wl-list{flex:1;min-height:0;overflow:auto;border:1px solid rgba(255,255,255,.08);border-radius:10px;background:#0d121a}',
    '.lib-wl-row{display:flex;gap:10px;align-items:flex-start;padding:8px 12px;border-bottom:1px solid rgba(255,255,255,.05);cursor:pointer}',
    '.lib-wl-row:hover{background:rgba(255,255,255,.035)}',
    '.lib-wl-row input{margin-top:3px;width:15px;height:15px;accent-color:#4c9aff;flex:0 0 auto;cursor:pointer}',
    '.lib-wl-name{font-size:12.5px;color:#e6eefb;word-break:break-all}',
    '.lib-wl-sub{font-size:11px;color:#7c8ba0;margin-top:2px;word-break:break-all}',
    '.lib-wl-msg{font-size:12px;color:#9ec9ff;flex:1;min-width:200px}',
  ].join('\n');
  document.head.appendChild(st);
}

function build(): HTMLElement {
  const old = byId('libBox');
  if (old) return old;
  ensureSkin();
  const box = document.createElement('div');
  box.id = 'libBox';
  box.innerHTML = [
    '<section class="lib-win">',
    '  <div class="lib-head">',
    '    <div style="min-width:0"><div class="lib-title">📚 资料库</div>',
    '      <div class="lib-sub" id="libSub">本机资料统一清单与检索</div></div>',
    '    <div class="lib-tabs">',
    '      <button class="lib-tab on" id="libTabFiles">📄 资料</button>',
    '      <button class="lib-tab" id="libTabLogic">🧠 内部逻辑</button>',
    '      <button class="lib-tab" id="libTabWl">✅ 白名单</button>',
    '    </div>',
    '    <div style="margin-left:auto;display:flex;gap:7px">',
    '      <button class="hub-btn" id="libImportFile">导入文件</button>',
    '      <button class="hub-btn" id="libImportDir">导入文件夹</button>',
    '      <button class="hub-btn" id="libSync">同步来源</button>',
    '      <button class="hub-btn" id="libOpenDir">打开文件夹</button>',
    '      <button class="hub-btn" id="libRefresh">⟳ 刷新</button>',
    '      <button class="hub-btn hub-x" id="libX">×</button>',
    '    </div>',
    '  </div>',
    '  <div class="lib-bar" id="libBar">',
    '    <input class="lib-q" id="libQ" placeholder="搜一下资料里有什么，回车检索…" />',
    '    <span class="lib-stat" id="libStat"></span>',
    '    <span class="lib-prog" id="libProg"></span>',
    '  </div>',
    '  <div class="lib-main" id="libMainFiles">',
    '    <div class="lib-list" id="libList"></div>',
    '    <div class="lib-prev" id="libPrev"><div class="lib-empty">左边选一份资料，这里显示正文。</div></div>',
    '  </div>',
    '  <div class="lib-logic" id="libLogic" style="display:none"></div>',
    '  <div class="lib-wl" id="libWl" style="display:none"></div>',
    '</section>',
  ].join('');
  document.body.appendChild(box);

  box.addEventListener('click', (e) => {
    if (e.target === box) close();
  });
  const x = byId('libX');
  if (x) x.addEventListener('click', () => close());
  const rb = byId('libRefresh');
  if (rb) rb.addEventListener('click', () => {
    stats.refreshes++;
    if (curTab === 'logic') refreshInspect();
    else if (curTab === 'whitelist') void loadWhitelist();
    else void load();
  });
  const tf = byId('libTabFiles');
  if (tf) tf.addEventListener('click', () => setTab('files'));
  const tl = byId('libTabLogic');
  if (tl) tl.addEventListener('click', () => setTab('logic'));
  const tw = byId('libTabWl');
  if (tw) tw.addEventListener('click', () => setTab('whitelist'));
  const od = byId('libOpenDir');
  if (od) od.addEventListener('click', () => { void call('lib_open', ''); });
  const impF = byId('libImportFile');
  if (impF) impF.addEventListener('click', () => { void importFrom('files'); });
  const impD = byId('libImportDir');
  if (impD) impD.addEventListener('click', () => { void importFrom('dir'); });
  const sy = byId('libSync');
  if (sy) sy.addEventListener('click', () => { void syncSources(); });
  const q = byId('libQ') as HTMLInputElement | null;
  if (q) {
    q.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') void doSearch(q.value);
      if (e.key === 'Escape') { q.value = ''; void load(); }
    });
  }
  // 浮层里按 Esc 直接关（× 在 UIA 上是 Text 节点点不动，自己也要有个退路）
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const b = byId('libBox');
    if (b && b.classList.contains('on')) {
      e.stopPropagation();
      close();
    }
  });
  return box;
}

function statLine(r: any): string {
  const n = r?.count ?? items.length;
  const b = r?.bytes ?? 0;
  const s = r?.searchable ?? 0;
  const cf = r?.confidence?.by_grade || {};
  const conf = (cf.high != null) ? ' · 置信 高' + cf.high + '/中' + (cf.medium || 0) + '/低' + (cf.low || 0) : '';
  return n + ' 个资料 · ' + human(b) + ' · 可检索 ' + s + ' 个' + conf;
}

function renderList(list: any[]): void {
  const box = byId('libList');
  if (!box) return;
  if (!list.length) {
    box.innerHTML = '<div class="lib-empty">资料库还是空的。<br>点右上「打开文件夹」，把文件放进这个目录就行。</div>';
    return;
  }
  box.innerHTML = list.map((it) => {
    const icon = kindLabel(it);
    const tag = it.searchable ? '' : '<span class="lib-tag">不可检索</span>';
    const dir = it.dir ? '<span class="lib-tag">' + esc(it.dir) + '</span>' : '';
    const lowTag = it.status === 'low_conf' ? '<span class="lib-tag" style="color:#f08c8c">低置信拒入</span>' : '';
    const cfHtml = (it.conf != null)
      ? '<span class="lib-cf ' + esc(it.conf_grade || 'medium') + '" title="灌入置信度">' + esc(Math.round(it.conf)) + '</span>'
      : '';
    return '<div class="lib-row' + (it.rel === activeRel ? ' on' : '') + '" data-rel="' + esc(it.rel) + '">' +
      '<span class="lib-dot">' + esc(icon) + '</span>' +
      '<div class="lib-x"><div class="lib-n">' + esc(it.name) + cfHtml + tag + lowTag + '</div>' +
      '<div class="lib-m">' + human(it.size) + ' · ' + ago(it.mtime) + dir + '</div></div>' +
      '</div>';
  }).join('');
  box.querySelectorAll('.lib-row').forEach((row) => {
    row.addEventListener('click', () => {
      const rel = (row as HTMLElement).getAttribute('data-rel') || '';
      void preview(rel);
    });
  });
}

function highlight(text: string): string {
  if (!lastQuery) return text;
  const toks = lastQuery.split(/\s+/).filter(Boolean);
  let out = esc(text);
  for (const t of toks) {
    if (!t) continue;
    const re = new RegExp('(' + t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + ')', 'gi');
    out = out.replace(re, '<mark style="background:rgba(76,154,255,.3);color:#eaf1fa;border-radius:3px">$1</mark>');
  }
  return out;
}

function renderHits(hits: any[]): void {
  const list = byId('libList');
  if (!list) return;
  list.innerHTML = hits.map((h: any, i: number) => {
    return '<div class="lib-hit" data-rel="' + esc(h.rel) + '" data-i="' + i + '"' +
      (h.rel === activeRel ? ' style="border-color:rgba(76,154,255,.55)"' : '') + '>' +
      '<div class="h">' + esc(h.rel) + '</div>' +
      '<div class="b">' + highlight(h.snippet || '') + '</div></div>';
  }).join('');
  list.querySelectorAll('.lib-hit').forEach((el) => {
    el.addEventListener('click', () => {
      const rel = (el as HTMLElement).getAttribute('data-rel') || '';
      void preview(rel);
    });
  });
}

async function preview(rel: string): Promise<void> {
  activeRel = rel;
  stats.reads++;
  // 检索状态下点开某条，左边继续留在检索结果里（否则搜索框还写着词、
  // 列表却变回全量，看着像搜索失效）。
  if (lastQuery && lastHits.length) renderHits(lastHits);
  else renderList(items);
  const box = byId('libPrev');
  if (!box) return;
  box.innerHTML = '<div class="lib-empty">读取中…</div>';
  const r = await call('lib_read', rel, 8000);
  if (!r || !r.ok) {
    box.innerHTML = '<div class="lib-empty">读不出来：' + esc(r?.error || '未知原因') + '</div>';
    return;
  }
  const curItem = items.find((x) => x.rel === rel) || {};
  const cfTxt = (curItem.conf != null) ? ' · 置信度 ' + Math.round(curItem.conf) : '';
  const head = '<div class="lib-ph"><b style="color:#e6eefb">' + esc(rel) + '</b>' +
    '<span>' + human(r.size || 0) + cfTxt + '</span>' +
    '<button class="hub-btn" data-path="' + esc(rel) + '">在资源管理器里看</button>' +
    '<button class="hub-btn" data-del="' + esc(rel) + '" style="color:#f08c8c">删除</button></div>';
  const body = r.text
    ? '<div class="lib-body">' + highlight(r.text) + (r.truncated ? '\n\n…（后面还有，点「在资源管理器里看」打开原文件）' : '') + '</div>'
    : '<div class="lib-body">' + esc(r.note || '（空文件）') + '</div>';
  box.innerHTML = head + body;
  const btn = box.querySelector('[data-path]');
  if (btn) btn.addEventListener('click', () => { void call('lib_open', rel); });
  const del = box.querySelector('[data-del]');
  if (del) del.addEventListener('click', () => { void deleteFile(rel); });
}

async function deleteFile(rel: string): Promise<void> {
  if (!window.confirm('把这份资料移到回收站？\n' + rel + '\n（来源清单仍指向它会下次同步回来）')) return;
  const r = await call('lib_delete', rel);
  if (!r || !r.ok) {
    window.alert('删除失败：' + (r?.error || '未知原因'));
    return;
  }
  activeRel = '';
  await load();
  const stat = byId('libStat');
  if (stat) stat.textContent = '已移到回收站：' + rel;
  void pollIndex();
}

let progTimer: any = 0;

async function pollIndex(): Promise<void> {
  if (progTimer) { clearTimeout(progTimer); progTimer = 0; }
  const el = byId('libProg');
  const r = await call('lib_index_status');
  if (!r || !r.ok) return;
  const chunks = r.chunks || 0;
  const vecs = r.vecs || 0;
  const pend = r.pending_vec || 0;
  if (el) {
    el.textContent = pend > 0
      ? '向量化 ' + vecs + '/' + chunks + '（剩 ' + pend + '）'
      : '索引就绪 · ' + chunks + ' 块';
  }
  if (pend > 0) progTimer = setTimeout(() => { void pollIndex(); }, 3000);
}

async function importFrom(mode: string): Promise<void> {
  const stat = byId('libStat');
  if (stat) stat.textContent = '等待选择…';
  const r = await call('lib_import_dialog', mode);
  if (!r || !r.ok) {
    if (stat) stat.textContent = (r?.error === '取消了') ? '已取消' : ('导入失败：' + (r?.error || '未知原因'));
    return;
  }
  const n = (r.added || []).length;
  const lows = (r.low_conf || []).length;
  await load();
  if (stat) stat.textContent = '已导入 ' + n + ' 个' + (lows ? ('，低置信拒入 ' + lows + ' 个') : '');
  void pollIndex();
}

async function syncSources(): Promise<void> {
  const stat = byId('libStat');
  if (stat) stat.textContent = '同步来源中…';
  const r = await call('lib_sync_sources', false);
  if (!r || !r.ok) {
    if (stat) stat.textContent = '同步失败：' + (r?.error || '未知原因');
    return;
  }
  const lows = (r.sync && r.sync.low_conf) || 0;
  await load();
  if (stat) stat.textContent = '来源同步完成：复制/更新 ' + (r.copied || 0) + ' 个' + (lows ? ('，低置信拒入 ' + lows + ' 个') : '');
  void pollIndex();
}

async function doSearch(q: string): Promise<void> {
  const query = (q || '').trim();
  const list = byId('libList');
  const prev = byId('libPrev');
  if (!query) { lastQuery = ''; await load(); return; }
  lastQuery = query;
  stats.searches++;
  if (list) list.innerHTML = '<div class="lib-empty">检索中…</div>';
  if (prev) prev.innerHTML = '';
  const r = await call('lib_search', query, 12);
  if (!r || !r.ok) {
    if (list) list.innerHTML = '<div class="lib-empty">检索失败：' + esc(r?.error || '未知原因') + '</div>';
    return;
  }
  const hits = r.hits || [];
  lastHits = hits;
  const stat = byId('libStat');
  if (stat) stat.textContent = '命中 ' + hits.length + ' 处 · 关键词：' + query;
  if (!hits.length) {
    if (list) list.innerHTML = '<div class="lib-empty">没有命中。<br>换个词，或把资料放进资料库再试。</div>';
    return;
  }
  renderHits(hits);
  if (prev) prev.innerHTML = '<div class="lib-empty">点左边任意一条，看它在原文里的位置。</div>';
}

async function load(): Promise<void> {
  const r = await call('lib_info');
  if (!r || !r.ok) {
    const list = byId('libList');
    if (list) list.innerHTML = '<div class="lib-empty">资料库读不出来：' + esc(r?.error || '未知原因') + '</div>';
    return;
  }
  items = r.items || [];
  infoRoot = r.root || '';
  const sub = byId('libSub');
  if (sub) sub.textContent = infoRoot;
  const stat = byId('libStat');
  if (stat) stat.textContent = statLine(r);
  lastQuery = '';
  lastHits = [];
  renderList(items);
  void pollIndex();
}

function wlSummaryText(): string {
  const sel = wlItems.filter((x) => x.selected).length;
  const inLib = wlItems.filter((x) => x.selected && x.in_library).length;
  const hidden = (!wlShowAll && wlHidden) ? (' · 已隐藏备份/资源 ' + wlHidden + ' 份') : '';
  return '已选 ' + sel + ' 个（库内 ' + inLib + '） / 可选 ' + wlItems.length + ' 个' + hidden;
}

function updateWlSummary(): void {
  const el = byId('libWlSummary');
  if (el) el.textContent = wlSummaryText();
  const sv = byId('libWlSave') as HTMLButtonElement | null;
  if (sv) sv.disabled = wlBusy;
}

function renderWhitelist(): void {
  const box = byId('libWl');
  if (!box) return;
  const rows = wlItems.map((it, i) => {
    const ext = String(it.ext || '').replace(/^\./, '').toUpperCase();
    const txt = (String(it.name || '') + ' ' + String(it.sub || '')).toLowerCase();
    const inTag = it.selected ? (it.in_library ? '<span class="lib-tag" style="color:#7fe0a8">已在库</span>' : '<span class="lib-tag" style="color:#f0c36a">待同步</span>') : '';
    return '<label class="lib-wl-row" data-i="' + i + '" data-t="' + esc(txt) + '">' +
      '<input type="checkbox"' + (it.selected ? ' checked' : '') + ' />' +
      '<div style="flex:1;min-width:0"><div class="lib-wl-name">' + esc(it.name) +
      ' <span class="lib-tag">' + esc(ext) + '</span> <span class="lib-tag">' + human(it.size || 0) + '</span>' + inTag + '</div>' +
      '<div class="lib-wl-sub">' + esc(it.sub || '根目录') + ' → ' + esc(it.rel) + '</div></div></label>';
  }).join('');
  box.innerHTML =
    '<div class="lib-wl-bar">' +
      '<input class="lib-q" id="libWlFilter" style="flex:0 1 260px" placeholder="筛文件名 / 目录…" />' +
      '<label style="font-size:11.5px;color:#8b98ab;display:flex;gap:5px;align-items:center;cursor:pointer">' +
        '<input type="checkbox" id="libWlShowAll"' + (wlShowAll ? ' checked' : '') + ' /> 显示备份/稻壳资源</label>' +
      '<span class="lib-wl-msg" id="libWlSummary">' + esc(wlSummaryText()) + '</span>' +
      '<button class="hub-btn" id="libWlSave">保存并同步</button>' +
    '</div>' +
    '<div class="lib-wl-sub" style="margin-bottom:8px">来源：' + esc(wlRoot || 'WPS 云盘') + '。勾上的文档会复制到「工程文档/」并做置信度检查；取消已入库的会移出清单并把库内副本移到回收站。</div>' +
    '<div class="lib-wl-list" id="libWlList">' + (rows || '<div class="lib-empty">没有可勾选的文档。</div>') + '</div>' +
    '<div class="lib-wl-sub" style="margin-top:8px;min-height:16px">' + esc(wlMsg || '') + '</div>';
  const list = byId('libWlList');
  if (list) {
    list.querySelectorAll('.lib-wl-row').forEach((row) => {
      const idx = Number((row as HTMLElement).getAttribute('data-i'));
      const cb = row.querySelector('input[type="checkbox"]') as HTMLInputElement | null;
      if (cb) cb.addEventListener('change', () => {
        wlItems[idx].selected = cb.checked;
        updateWlSummary();
      });
    });
  }
  const fi = byId('libWlFilter') as HTMLInputElement | null;
  if (fi) {
    fi.addEventListener('input', () => {
      const q = fi.value.trim().toLowerCase();
      if (!list) return;
      list.querySelectorAll('.lib-wl-row').forEach((row) => {
        const t = (row as HTMLElement).getAttribute('data-t') || '';
        (row as HTMLElement).style.display = (!q || t.indexOf(q) >= 0) ? 'flex' : 'none';
      });
    });
  }
  const sa = byId('libWlShowAll') as HTMLInputElement | null;
  if (sa) sa.addEventListener('change', () => { wlShowAll = sa.checked; void loadWhitelist(); });
  const sv = byId('libWlSave') as HTMLButtonElement | null;
  if (sv) sv.addEventListener('click', () => { void saveWhitelist(); });
  updateWlSummary();
}

async function loadWhitelist(): Promise<void> {
  wlMsg = '正在读取 WPS 云盘文档列表…';
  const box = byId('libWl');
  if (box) renderWhitelist();
  const r = await call('lib_whitelist_scan', wlShowAll);
  if (!r || !r.ok) {
    wlItems = [];
    wlMsg = '读取失败：' + (r?.error || '未知原因');
    renderWhitelist();
    return;
  }
  wlItems = r.items || [];
  wlRoot = r.root || '';
  wlHidden = r.hidden_count || 0;
  wlMsg = '';
  renderWhitelist();
}

async function saveWhitelist(): Promise<void> {
  if (wlBusy) return;
  const paths = wlItems.filter((x) => x.selected).map((x) => x.src);
  const oldSel = wlItems.filter((x) => x.selected && x.in_library).length;
  wlBusy = true;
  wlMsg = '正在保存并同步勾选的 ' + paths.length + ' 份文档…（首次会抽正文并补向量，稍等）';
  renderWhitelist();
  const r = await call('lib_whitelist_apply', paths);
  wlBusy = false;
  if (!r || !r.ok) {
    wlMsg = '保存失败：' + (r?.error || '未知原因');
    renderWhitelist();
    return;
  }
  const lows = (r.low_conf || []).length;
  const doneMsg = '已保存：选 ' + (r.selected ?? paths.length) + ' 个，新增 ' + ((r.added || []).length) +
    ' 个，移出 ' + ((r.removed || []).length) + ' 个，复制 ' + (r.copied || 0) + ' 个' +
    (lows ? '，低置信拒入 ' + lows + ' 个' : '') + '；旧勾选已入库 ' + oldSel + ' 个。';
  await loadWhitelist();
  wlMsg = doneMsg;
  renderWhitelist();
  await load();
  void pollIndex();
}

export function setTab(t: string): void {
  curTab = t === 'logic' ? 'logic' : t === 'whitelist' ? 'whitelist' : 'files';
  const f = byId('libMainFiles');
  const l = byId('libLogic');
  const w = byId('libWl');
  const bar = byId('libBar');
  const tf = byId('libTabFiles');
  const tl = byId('libTabLogic');
  const tw = byId('libTabWl');
  if (f) f.style.display = curTab === 'files' ? 'flex' : 'none';
  if (bar) bar.style.display = curTab === 'files' ? 'flex' : 'none';
  if (l) l.style.display = curTab === 'logic' ? 'flex' : 'none';
  if (w) w.style.display = curTab === 'whitelist' ? 'flex' : 'none';
  if (tf) tf.classList.toggle('on', curTab === 'files');
  if (tl) tl.classList.toggle('on', curTab === 'logic');
  if (tw) tw.classList.toggle('on', curTab === 'whitelist');
  if (curTab === 'logic' && l) {
    if (!inspectMounted()) mountInspect(l);
    else refreshInspect();
  }
  if (curTab === 'whitelist') void loadWhitelist();
}

export function open(): void {
  stats.opens++;
  const box = build();
  box.classList.add('on');
  void load();
  if (curTab === 'logic') setTab('logic');
}

export function close(): void {
  const box = byId('libBox');
  if (box) box.classList.remove('on');
}

export function install(): void {
  const w = window as any;
  w.libOpen = open;
  w.libClose = close;
  w.libSearch = doSearch;
  w.libRefresh = load;
  w.libInspect = () => { open(); setTab('logic'); };
  w.__dfyLibrary = { open, close, load, doSearch, setTab, stats, version: '0.3.0' };
}