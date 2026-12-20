// 资料库「内部逻辑」面板：把 抽取→分块→FTS5/向量→融合→关联图PPR→自主联想 的
// 每一步真实数据摊开给用户看（全部只读接口 + 试跑 + 反馈按钮）。
// 样式自包含（注入 #libInspectSkin），不改 legacy.css。

let root: HTMLElement | null = null;
let overview: any = null;
let graphData: any = null;
let candidates: any[] = [];
let assocStat: any = null;
let lastDebug: any = null;
let debugBusy = false;
let msg = '';
let selectedNode: any = null;
let hoverNode: any = null;
let canvas: HTMLCanvasElement | null = null;
let nodeScreen: any[] = [];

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

function clock(ts: number): string {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const p = (x: number) => String(x).padStart(2, '0');
  return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
}

function ago(ts: number): string {
  if (!ts) return '—';
  const diff = (Date.now() - ts * 1000) / 1000;
  if (diff < 60) return '刚刚';
  if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
  if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
  return Math.floor(diff / 86400) + ' 天前';
}

function fileColor(rel: string): string {
  let h = 0;
  for (let i = 0; i < rel.length; i++) h = (h * 31 + rel.charCodeAt(i)) % 360;
  return 'hsl(' + h + ',62%,62%)';
}

const EDGE_COLOR: Record<string, string> = {
  cooc: '#f59e0b', sem: '#4c9aff', struct: '#7b8794', use: '#34d399',
};
const EDGE_LABEL: Record<string, string> = {
  cooc: '共现（共享稀有词）', sem: '语义（向量近邻）', struct: '结构（同文件相邻）', use: '共现强化（命中回写）',
};

function ensureSkin(): void {
  if (byId('libInspectSkin')) return;
  const st = document.createElement('style');
  st.id = 'libInspectSkin';
  st.textContent = [
    '.li-wrap{flex:1;overflow:auto;padding:14px 18px 24px;min-height:0}',
    '.li-toolbar{display:flex;gap:8px;align-items:center;margin-bottom:12px;flex-wrap:wrap}',
    '.li-msg{font-size:11.5px;color:#8fb6e8;margin-left:4px}',
    '.li-card{background:#0e131b;border:1px solid rgba(255,255,255,.07);border-radius:11px;padding:12px 14px;margin-bottom:12px}',
    '.li-h{font-size:12.5px;font-weight:650;color:#dbe7f5;margin-bottom:9px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}',
    '.li-hs{font-size:11px;color:#7f8ca0;font-weight:400}',
    '.li-flow{display:flex;align-items:stretch;gap:0;flex-wrap:wrap}',
    '.li-st{flex:1;min-width:126px;background:#121923;border:1px solid rgba(255,255,255,.07);border-radius:9px;padding:8px 10px}',
    '.li-st .k{font-size:10.5px;color:#8ea2bd;letter-spacing:.2px}',
    '.li-st .v{font-size:14px;color:#eaf1fa;font-weight:650;margin:3px 0}',
    '.li-st .s{font-size:10.5px;color:#7f8ca0;line-height:1.45;word-break:break-word}',
    '.li-arr{display:flex;align-items:center;padding:0 5px;color:#4c6a94;font-size:14px;flex:0 0 auto}',
    '.li-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(128px,1fr));gap:8px}',
    '.li-m{background:#121923;border:1px solid rgba(255,255,255,.06);border-radius:9px;padding:8px 10px}',
    '.li-m .k{font-size:10.5px;color:#8ea2bd}',
    '.li-m .v{font-size:17px;color:#eaf1fa;font-weight:650;margin-top:2px}',
    '.li-m .s{font-size:10.5px;color:#7f8ca0;margin-top:2px}',
    '.li-chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:9px}',
    '.li-chip{font-size:10.5px;padding:2px 8px;border-radius:999px;background:#16202c;color:#9fb2cc;border:1px solid rgba(255,255,255,.05)}',
    '.li-chip b{color:#dbe7f5;font-weight:650}',
    '.li-dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:5px;vertical-align:middle}',
    '.li-tbl{width:100%;border-collapse:collapse;font-size:12px}',
    '.li-tbl td,.li-tbl th{padding:6px 6px;border-bottom:1px solid rgba(255,255,255,.05);text-align:left;vertical-align:middle}',
    '.li-tbl th{color:#8ea2bd;font-weight:500;font-size:11px}',
    '.li-tbl td{color:#cdd9e8}',
    '.li-bar{height:6px;border-radius:4px;background:#1a2430;overflow:hidden;min-width:60px}',
    '.li-bar i{display:block;height:100%;background:linear-gradient(90deg,#4c9aff,#7cc4ff)}',
    '.li-qrow{display:flex;gap:8px;align-items:center;flex-wrap:wrap}',
    '.li-q{flex:1;min-width:220px;height:32px;border-radius:8px;border:1px solid rgba(255,255,255,.12);background:#10151c;color:#dbe6f5;padding:0 10px;font-size:12.5px;font-family:inherit;outline:none}',
    '.li-q:focus{border-color:rgba(76,154,255,.55)}',
    '.li-sel{height:32px;border-radius:8px;border:1px solid rgba(255,255,255,.12);background:#10151c;color:#cbd8e8;font-size:12px;padding:0 8px;font-family:inherit;outline:none}',
    '.li-hit{background:#121923;border:1px solid rgba(255,255,255,.06);border-radius:9px;padding:8px 10px;margin-top:8px}',
    '.li-hit .t{font-size:12px;color:#9ec9ff;margin-bottom:4px;display:flex;gap:8px;flex-wrap:wrap;align-items:center}',
    '.li-hit .t .sc{color:#eaf1fa;font-weight:650}',
    '.li-hit .b{font-size:12px;color:#c3cfe0;line-height:1.65;white-space:pre-wrap;word-break:break-word}',
    '.li-hit .d{font-size:10.5px;color:#7f8ca0;margin-top:5px;display:flex;gap:10px;flex-wrap:wrap}',
    '.li-pill{font-size:10px;padding:1px 6px;border-radius:6px;background:#1a2430;color:#9fb2cc}',
    '.li-pill.w{background:rgba(76,154,255,.16);color:#9ec9ff}',
    '.li-pill.v{background:rgba(52,211,153,.14);color:#7be3b8}',
    '.li-pill.a{background:rgba(245,158,11,.14);color:#f5c56b}',
    '.li-assoc{background:rgba(245,158,11,.06);border:1px solid rgba(245,158,11,.22);border-radius:9px;padding:8px 10px;margin-top:8px}',
    '.li-assoc .t{font-size:12px;color:#f5c56b;margin-bottom:3px}',
    '.li-assoc .w{font-size:11px;color:#a7b6ca;margin-bottom:3px;word-break:break-word}',
    '.li-assoc .b{font-size:11.5px;color:#bcc9db;line-height:1.6;white-space:pre-wrap}',
    '.li-recent{display:flex;flex-direction:column;gap:4px;margin-top:8px}',
    '.li-rec{display:flex;gap:8px;align-items:center;font-size:11.5px;color:#9fb2cc;padding:4px 7px;border-radius:6px;cursor:pointer}',
    '.li-rec:hover{background:rgba(255,255,255,.04)}',
    '.li-rec .q{color:#dbe7f5;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.li-cols{display:grid;grid-template-columns:1fr 1fr;gap:12px}',
    '@media(max-width:860px){.li-cols{grid-template-columns:1fr}}',
    '.li-cv{width:100%;height:420px;display:block;border-radius:9px;background:#0a0f16;border:1px solid rgba(255,255,255,.05);cursor:crosshair}',
    '.li-legend{display:flex;gap:14px;flex-wrap:wrap;margin-top:8px;font-size:11px;color:#9fb2cc}',
    '.li-legend i{display:inline-block;width:14px;height:3px;border-radius:2px;vertical-align:middle;margin-right:5px}',
    '.li-nodeinfo{font-size:11.5px;color:#a9b8cc;margin-top:8px;min-height:17px}',
    '.li-cand{background:#121923;border:1px solid rgba(255,255,255,.06);border-radius:9px;padding:8px 10px;margin-top:8px}',
    '.li-cand .t{font-size:11.5px;color:#9ec9ff;display:flex;gap:8px;flex-wrap:wrap;align-items:center}',
    '.li-cand .b{font-size:11.5px;color:#c3cfe0;line-height:1.6;margin-top:3px;white-space:pre-wrap}',
    '.li-cand .w{font-size:10.5px;color:#8ea2bd;margin-top:3px;word-break:break-word}',
    '.li-acts{display:flex;gap:6px;margin-top:6px}',
    '.li-btn{font-size:11px;padding:3px 9px;border-radius:7px;border:1px solid rgba(255,255,255,.12);background:#16202c;color:#cbd8e8;cursor:pointer}',
    '.li-btn:hover{border-color:rgba(76,154,255,.5);color:#eaf1fa}',
    '.li-btn.ok{border-color:rgba(52,211,153,.4);color:#7be3b8}',
    '.li-btn.no{border-color:rgba(248,113,113,.35);color:#f3a1a1}',
    '.li-empty{font-size:12px;color:#7f8ca0;padding:10px 2px;line-height:1.7}',
  ].join('\n');
  document.head.appendChild(st);
}

function buildShell(): void {
  if (!root) return;
  root.innerHTML = [
    '<div class="li-wrap">',
    '  <div class="li-toolbar">',
    '    <button class="li-btn" id="liRefresh">⟳ 刷新数据</button>',
    '    <button class="li-btn" id="liReindex">重建索引</button>',
    '    <button class="li-btn" id="liTick">手动联想一次</button>',
    '    <span class="li-msg" id="liMsg"></span>',
    '  </div>',
    '  <section class="li-card"><div class="li-h">① 检索流水线 <span class="li-hs">一次检索在内部走了哪几步（用最近一次或下方试跑）</span></div>',
    '    <div class="li-flow" id="liFlow"></div></section>',
    '  <div class="li-cols">',
    '    <section class="li-card"><div class="li-h">② 索引与存储 <span class="li-hs">SQLite schema v3（FTS5 虚表 + 向量 + 边表）</span></div>',
    '      <div class="li-grid" id="liStats"></div><div class="li-chips" id="liParams"></div></section>',
    '    <section class="li-card"><div class="li-h">③ 分块分布 <span class="li-hs">每个文件被切成多少片段、向量化多少</span></div>',
    '      <div id="liFiles"></div></section>',
    '  </div>',
    '  <section class="li-card"><div class="li-h">④ 检索试跑 <span class="li-hs">走真实 search 管线，返回耗时/词检/向量/融合/联想拆解</span></div>',
    '    <div class="li-qrow">',
    '      <input class="li-q" id="liQ" placeholder="输入一个查询，看内部怎么命中…" />',
    '      <select class="li-sel" id="liExp"><option value="auto">auto：低置信才联想</option><option value="always">always：总是联想</option><option value="off">off：不联想</option></select>',
    '      <button class="li-btn" id="liRun">跑一次</button>',
    '    </div>',
    '    <div id="liDebug"></div>',
    '    <div class="li-hs" style="margin-top:12px">最近检索（内存中，最近 30 条）</div>',
    '    <div class="li-recent" id="liRecent"></div>',
    '  </section>',
    '  <section class="li-card"><div class="li-h">⑤ 关联图 <span class="li-hs">边 = 可联想的关系；节点 = 片段；颜色 = 文件，线色 = 边类型</span></div>',
    '    <canvas class="li-cv" id="liCanvas"></canvas>',
    '    <div class="li-legend" id="liLegend"></div>',
    '    <div class="li-nodeinfo" id="liNodeInfo">悬停看节点，点击看详情。</div>',
    '  </section>',
    '  <div class="li-cols">',
    '    <section class="li-card"><div class="li-h">⑥ 自主联想 watcher <span class="li-hs">空闲/新文件触发 → PPR → 门控 → 候选队列</span></div>',
    '      <div id="liAssocStat"></div></section>',
    '    <section class="li-card"><div class="li-h">⑦ 候选队列 <span class="li-hs">assoc_candidates.json（最多 50 条；点按钮给反馈，会改边权）</span></div>',
    '      <div id="liCands"></div></section>',
    '  </div>',
    '</div>',
  ].join('');
  const r = byId('liRefresh');
  if (r) r.addEventListener('click', () => { void refresh(); });
  const ri = byId('liReindex');
  if (ri) ri.addEventListener('click', () => { void doReindex(); });
  const tk = byId('liTick');
  if (tk) tk.addEventListener('click', () => { void doTick(); });
  const run = byId('liRun');
  if (run) run.addEventListener('click', () => { void runDebug(); });
  const q = byId('liQ') as HTMLInputElement | null;
  if (q) q.addEventListener('keydown', (e) => { if (e.key === 'Enter') void runDebug(); });
  const cv = byId('liCanvas') as HTMLCanvasElement | null;
  if (cv) {
    cv.addEventListener('mousemove', (e) => {
      const rect = cv.getBoundingClientRect();
      const x = e.clientX - rect.left, y = e.clientY - rect.top;
      let hit: any = null;
      for (const n of nodeScreen) {
        if (Math.hypot(n.sx - x, n.sy - y) <= n.r + 5) { hit = n; break; }
      }
      hoverNode = hit;
      if (hit) {
        const info = byId('liNodeInfo');
        if (info) info.textContent = '#' + hit.id + ' · ' + hit.rel + (hit.heading ? ' › ' + hit.heading : '') + ' · 度 ' + hit.deg;
        cv.style.cursor = 'pointer';
      } else {
        cv.style.cursor = 'crosshair';
      }
    });
    cv.addEventListener('mouseleave', () => { hoverNode = null; });
    cv.addEventListener('click', () => {
      if (!hoverNode) return;
      selectedNode = hoverNode;
      const info = byId('liNodeInfo');
      if (info) info.textContent = '选中 #' + hoverNode.id + ' · ' + hoverNode.rel + (hoverNode.heading ? ' › ' + hoverNode.heading : '') + ' · ord ' + hoverNode.ord + ' · 连接 ' + hoverNode.deg + ' 条边';
      drawGraph();
    });
  }
}

async function refresh(): Promise<void> {
  if (!root) return;
  msg = '加载中…';
  renderMsg();
  const [ov, gv, st, cd] = await Promise.all([
    call('lib_debug_overview'),
    call('lib_graph_view', 60, 140),
    call('assoc_status'),
    call('assoc_candidates_list'),
  ]);
  if (ov && ov.ok) overview = ov;
  if (gv && gv.ok) graphData = gv;
  if (st && st.ok) assocStat = st;
  if (Array.isArray(cd)) candidates = cd;
  msg = '';
  renderAll();
}

async function doReindex(): Promise<void> {
  msg = '重建索引中（抽正文，后台补向量）…';
  renderMsg();
  const r = await call('lib_reindex');
  msg = r && r.ok ? '重建完成：' + (r.result?.chunks ?? '?') + ' 片段' : '重建失败：' + (r?.error || '未知');
  await refresh();
}

async function doTick(): Promise<void> {
  msg = '正在用最近对话做种子试一次联想…';
  renderMsg();
  const r = await call('assoc_tick', '');
  msg = r && r.ok ? (r.skipped ? '未产出：' + r.skipped : '新增候选 ' + r.count + ' 条') : '失败：' + (r?.error || '未知');
  await refresh();
}

async function runDebug(preset?: string): Promise<void> {
  if (debugBusy) return;
  const qEl = byId('liQ') as HTMLInputElement | null;
  const eEl = byId('liExp') as HTMLSelectElement | null;
  if (preset && qEl) qEl.value = preset;
  const q = (qEl?.value || '').trim();
  if (!q) return;
  debugBusy = true;
  const box = byId('liDebug');
  if (box) box.innerHTML = '<div class="li-empty">检索中…</div>';
  const r = await call('lib_debug_search', q, 8, eEl?.value || 'auto');
  debugBusy = false;
  lastDebug = r && r.ok ? r : { ok: false, error: r?.error || '检索失败', query: q };
  renderFlow();
  renderDebug();
  // 同时刷新“最近检索”列表（主进程内存里已追加）
  const ov = await call('lib_debug_overview');
  if (ov && ov.ok) { overview = ov; renderRecent(); }
}

function renderMsg(): void {
  const m = byId('liMsg');
  if (m) m.textContent = msg;
}

function renderAll(): void {
  if (!root) return;
  renderMsg();
  renderFlow();
  renderStats();
  renderFiles();
  renderDebug();
  renderRecent();
  renderLegend();
  renderGraphCard();
  renderAssoc();
  renderCandidates();
}

function flowFromRecent(): any {
  if (lastDebug && lastDebug.ok) return lastDebug;
  const rec = (overview?.recent || [])[(overview?.recent || []).length - 1];
  if (rec && rec.diag) return { ok: true, query: rec.q, mode: rec.mode, assoc: Array(rec.assoc || 0).fill({}), hits: rec.hits ? [{ score: rec.diag.best }] : [], diag: rec.diag };
  return null;
}

function renderFlow(): void {
  const box = byId('liFlow');
  if (!box) return;
  const d = flowFromRecent();
  if (!d || !d.diag) {
    box.innerHTML = '<div class="li-empty">还没有检索记录。在下面「检索试跑」输入一个词，或者直接去对话里问资料库里的问题。</div>';
    return;
  }
  const g = d.diag || {};
  const seeds = (g.seeds || []).length;
  const assocN = d.assocUsed !== undefined ? (d.assoc || []).length : (d.assoc || []).length;
  const stages = [
    { k: '输入', v: '"' + (d.query || '') + '"', sub: '分词 ' + ((d.tokens || []).length) + ' 个：' + (d.tokens || []).slice(0, 6).join(' ') },
    { k: '① FTS5 词检', v: (g.fts_ms ?? 0) + ' ms', sub: 'BM25 候选 ' + (g.lex_hits ?? 0) + ' 条（tok 1.0 / 路径标题 2.5）' },
    { k: '② 向量语义 8082', v: (g.vec_ms ?? 0) + ' ms', sub: '余弦 ≥' + (overview?.config?.VEC_MIN ?? 0.42) + ' 命中 ' + (g.vec_hits ?? 0) + ' 条' + (d.mode === 'lexical' ? '（8082 不在，已降级纯词）' : '') },
    { k: '③ 融合排序', v: (g.fuse_ms ?? 0) + ' ms', sub: 'W词 ' + (g.weights?.lex ?? 0.42) + ' / W向 ' + (g.weights?.vec ?? 0.48) + ' · 最高 ' + (g.best ?? 0) },
    { k: '④ 扩散激活 PPR', v: (g.ppr_ms ?? 0) + ' ms', sub: (g.want_assoc ? '触发（' + (g.expand === 'always' ? '总是' : 'best<' + (g.assoc_threshold ?? 0.3)) + '）· 种子 ' + seeds + ' → 联想 ' + assocN : '未触发：置信够高，不扩散') },
    { k: '⑤ 输出', v: (g.total_ms ?? 0) + ' ms', sub: '模式 ' + (d.mode || '—') + ' · 命中 ' + ((d.hits || []).length) + ' 条' },
  ];
  box.innerHTML = stages.map((s, i) =>
    (i ? '<div class="li-arr">→</div>' : '') +
    '<div class="li-st"><div class="k">' + esc(s.k) + '</div><div class="v">' + esc(s.v) + '</div><div class="s">' + esc(s.sub) + '</div></div>'
  ).join('');
}

function renderStats(): void {
  const box = byId('liStats');
  const chips = byId('liParams');
  if (!box || !overview) return;
  const st = overview.status || {};
  const g = st.graph || {};
  const bt = g.by_type || {};
  const up = !!st.embed_ready;
  box.innerHTML = [
    '<div class="li-m"><div class="k">文件</div><div class="v">' + (st.files ?? 0) + '</div><div class="s">原始文件镜像</div></div>',
    '<div class="li-m"><div class="k">片段 chunks</div><div class="v">' + (st.chunks ?? 0) + '</div><div class="s">按标题结构切分</div></div>',
    '<div class="li-m"><div class="k">向量 vecs</div><div class="v">' + (st.vecs ?? 0) + '</div><div class="s">' + (st.pending_vec ? '待向量化 ' + st.pending_vec : '全部已向量化') + '</div></div>',
    '<div class="li-m"><div class="k">关联边 edges</div><div class="v">' + (g.edges ?? 0) + '</div><div class="s">cooc ' + (bt.cooc ?? 0) + ' · sem ' + (bt.sem ?? 0) + ' · struct ' + (bt.struct ?? 0) + ' · use ' + (bt.use ?? 0) + '</div></div>',
    '<div class="li-m"><div class="k">索引库</div><div class="v">' + human(st.db_bytes || 0) + '</div><div class="s">schema v' + esc(st.schema || '?') + ' · 可删重建</div></div>',
    '<div class="li-m"><div class="k">检索模式</div><div class="v"><span class="li-dot" style="background:' + (up ? '#34d399' : '#f59e0b') + '"></span>' + esc(st.mode || '—') + '</div><div class="s">' + (up ? '8082 在线' : '8082 离线') + ' · ' + (st.dim || 1024) + ' 维</div></div>',
  ].join('');
  if (chips) {
    const c = overview.config || {};
    const items: [string, string][] = [
      ['分块 CHUNK', String(c.CHUNK ?? 1200) + ' / 重叠 ' + (c.OVERLAP ?? 200)],
      ['融合权重', '词 ' + (c.W_LEX ?? 0.42) + ' · 向量 ' + (c.W_VEC ?? 0.48) + ' · 联想 ' + (c.W_ASSOC ?? 0.1)],
      ['语义门槛', 'cos ≥ ' + (c.VEC_MIN ?? 0.42) + ' · gap ' + (c.VEC_REL_GAP ?? 0.15)],
      ['图：sem', 'cos ≥ ' + (c.GRAPH_SEM_MIN ?? 0.58) + ' · top' + (c.GRAPH_SEM_TOPK ?? 4)],
      ['图：cooc', 'top' + (c.GRAPH_COOC_TOPK ?? 6)],
      ['图：衰减', '半衰期 ' + (c.GRAPH_DECAY_HALF_DAYS ?? 30) + ' 天'],
      ['PPR', 'top' + (c.ASSOC_TOP ?? 5) + ' · 步长≥top×' + (c.ASSOC_MIN_STEP ?? 0.25)],
      ['图版本', 'ver ' + (g.ver ?? 0) + (g.dirty ? ' · 待重建' : ' · 最新')],
      ['嵌入模型', overview.embed_model || '—'],
    ];
    chips.innerHTML = items.map(([k, v]) => '<span class="li-chip">' + esc(k) + ' <b>' + esc(v) + '</b></span>').join('');
  }
}

function renderFiles(): void {
  const box = byId('liFiles');
  if (!box || !overview) return;
  const files = overview.files || [];
  if (!files.length) { box.innerHTML = '<div class="li-empty">索引里还没有文件。</div>'; return; }
  const maxChunks = Math.max(1, ...files.map((f: any) => f.chunks || 0));
  box.innerHTML = '<table class="li-tbl"><thead><tr><th>文件</th><th>片段</th><th>分布</th><th>向量</th><th>大小</th></tr></thead><tbody>' +
    files.map((f: any) => {
      const pct = Math.max(2, Math.round((f.chunks || 0) / maxChunks * 100));
      return '<tr><td title="' + esc(f.rel) + '">' + esc(f.name) + (f.dir ? '<span style="color:#6f7d92"> · ' + esc(f.dir) + '</span>' : '') + '</td>' +
        '<td>' + (f.chunks ?? 0) + '</td>' +
        '<td><div class="li-bar"><i style="width:' + pct + '%"></i></div></td>' +
        '<td>' + (f.vecs ?? 0) + (f.vecs < f.chunks ? ' <span style="color:#f5c56b">!</span>' : '') + '</td>' +
        '<td>' + human(f.size || 0) + '</td></tr>';
    }).join('') + '</tbody></table>';
}

function renderDebug(): void {
  const box = byId('liDebug');
  if (!box) return;
  if (!lastDebug) {
    box.innerHTML = '<div class="li-empty">还没试跑。输入任意查询看看：词检命中几条、向量命中几条、点开每条看「词分/向量分/怎么组合的」。</div>';
    return;
  }
  if (!lastDebug.ok) {
    box.innerHTML = '<div class="li-empty">检索失败：' + esc(lastDebug.error) + '</div>';
    return;
  }
  const d = lastDebug;
  const g = d.diag || {};
  const head = '<div class="li-chips" style="margin-top:10px">' +
    '<span class="li-chip">分词 <b>' + esc((d.tokens || []).join(' ')) + '</b></span>' +
    '<span class="li-chip">词检候选 <b>' + (g.lex_hits ?? 0) + '</b></span>' +
    '<span class="li-chip">向量命中 <b>' + (g.vec_hits ?? 0) + '</b></span>' +
    '<span class="li-chip">总耗时 <b>' + (g.total_ms ?? 0) + ' ms</b></span>' +
    '<span class="li-chip">模式 <b>' + esc(d.mode) + '</b></span>' +
    '</div>';
  const hits = (d.hits || []).map((h: any, i: number) => {
    const lw = Math.max(2, Math.min(100, Math.round((h.ratio || 0) * 100)));
    const cw = Math.max(2, Math.min(100, Math.round((h.cos || 0) * 100)));
    return '<div class="li-hit">' +
      '<div class="t"><span class="sc">#' + (i + 1) + ' · score ' + h.score + '</span>' +
      '<span class="li-pill w">' + esc(h.via || '') + '</span>' +
      '<span>' + esc(h.rel) + (h.heading ? ' › ' + esc(h.heading) : '') + '</span>' +
      '<span class="li-hs">cid ' + h.cid + ' · 第 ' + h.offset + ' 字起</span></div>' +
      '<div class="b">' + esc(h.snippet || '') + '</div>' +
      '<div class="d"><span>词 BM25 ' + (h.lex ?? 0) + '</span><span>覆盖率 ' + Math.round((h.ratio || 0) * 100) + '%</span>' +
      '<span>向量 cos ' + (h.cos ?? 0) + '</span>' + ((h.got || []).length ? '<span>命中词：' + esc((h.got || []).join('、')) + '</span>' : '') + '</div>' +
      '<div style="display:flex;gap:8px;align-items:center;margin-top:5px"><span class="li-hs" style="flex:0 0 44px">词覆盖</span><div class="li-bar" style="flex:1"><i style="width:' + lw + '%"></i></div>' +
      '<span class="li-hs" style="flex:0 0 44px">向量</span><div class="li-bar" style="flex:1"><i style="width:' + cw + '%;background:linear-gradient(90deg,#34d399,#7be3b8)"></i></div></div>' +
      '</div>';
  }).join('') || '<div class="li-empty">没有命中。</div>';
  const seeds = (g.seeds || []).map((s: any) =>
    '<span class="li-pill a">种子 ' + esc(s.rel) + (s.heading ? ' › ' + esc(s.heading) : '') + ' (' + s.score + '，权重 ' + s.weight + ')</span>').join(' ');
  const assoc = (d.assoc || []).map((a: any) =>
    '<div class="li-assoc"><div class="t">↳ ' + esc(a.rel) + (a.heading ? ' › ' + esc(a.heading) : '') + ' · 激活 ' + a.activation + '</div>' +
    (a.why ? '<div class="w">' + esc(a.why) + '</div>' : '') +
    '<div class="b">' + esc((a.snippet || '').slice(0, 180)) + '</div></div>').join('');
  box.innerHTML = head + hits +
    (d.assoc && d.assoc.length ? '<div class="li-hs" style="margin-top:12px">同轮联想（PPR 扩散激活' + (g.want_assoc ? '，种子：' : '') + '）' + seeds + '</div>' + assoc :
      '<div class="li-empty" style="margin-top:8px">' + (g.want_assoc ? '触发了联想但没有高于门槛的跨片段候选（种子：' + seeds + '）。' : '未触发联想：最高分 ' + (g.best ?? 0) + ' ≥ ' + (g.assoc_threshold ?? 0.3) + '（选「总是联想」可强制看）。') + '</div>');
}

function renderRecent(): void {
  const box = byId('liRecent');
  if (!box) return;
  const rec = (overview?.recent || []).slice().reverse().slice(0, 10);
  if (!rec.length) { box.innerHTML = '<div class="li-empty">暂无（本次启动后的检索会出现在这里）。</div>'; return; }
  box.innerHTML = rec.map((r: any) =>
    '<div class="li-rec" data-q="' + esc(r.q) + '" title="点击重新试跑"><span>' + clock(r.ts) + '</span><span class="q">' + esc(r.q) + '</span>' +
    '<span>' + esc(r.mode || '') + '</span><span>' + (r.ms ?? 0) + ' ms</span><span>命中 ' + (r.hits ?? 0) + '</span><span>联想 ' + (r.assoc ?? 0) + '</span></div>'
  ).join('');
  box.querySelectorAll('.li-rec').forEach((el) => {
    el.addEventListener('click', () => {
      const q = el.getAttribute('data-q') || '';
      const inp = byId('liQ') as HTMLInputElement | null;
      if (inp) inp.value = q;
      void runDebug(q);
    });
  });
}

function renderLegend(): void {
  const box = byId('liLegend');
  if (!box) return;
  const g = graphData;
  const bt = g?.by_type || overview?.graph?.by_type || {};
  box.innerHTML = '<span>线：</span>' + Object.keys(EDGE_COLOR).map((k) =>
    '<span><i style="background:' + EDGE_COLOR[k] + '"></i>' + EDGE_LABEL[k] + ' · ' + (bt[k] ?? 0) + '</span>').join('') +
    '<span style="color:#6f7d92">（画布展示权重最高的 ' + ((g?.edges || []).length) + ' 条边 / ' + ((g?.nodes || []).length) + ' 个节点，共 ' + (g?.total_edges ?? bt ? Object.values(bt).reduce((a: any, b: any) => a + b, 0) : 0) + ' 条边）</span>';
}

function renderGraphCard(): void {
  // 画布尺寸：按容器宽度设逻辑像素
  const cv = byId('liCanvas') as HTMLCanvasElement | null;
  if (!cv) return;
  const w = Math.max(360, cv.clientWidth || 900);
  const h = 420;
  const dpr = (window as any).devicePixelRatio || 1;
  cv.width = Math.round(w * dpr);
  cv.height = Math.round(h * dpr);
  drawGraph();
}

function drawGraph(): void {
  const cv = byId('liCanvas') as HTMLCanvasElement | null;
  if (!cv || !cv.getContext) return;
  const ctx = cv.getContext('2d');
  if (!ctx) return;
  const dpr = (window as any).devicePixelRatio || 1;
  const W = cv.width / dpr, H = cv.height / dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, W, H);
  const g = graphData;
  if (!g || !g.nodes || !g.nodes.length) {
    ctx.fillStyle = '#66768c';
    ctx.font = '13px sans-serif';
    ctx.fillText('关联图为空（索引重建后会生成）', 24, 36);
    return;
  }
  const nodes: any[] = g.nodes.map((n: any, i: number) => ({
    ...n,
    x: W / 2 + Math.cos(i * 2.399) * (60 + (i % 7) * 22),
    y: H / 2 + Math.sin(i * 2.399) * (50 + (i % 5) * 20),
    vx: 0, vy: 0,
    r: 4 + Math.min(9, (n.deg || 1) * 0.85),
  }));
  const idx = new Map<number, any>();
  nodes.forEach((n) => idx.set(n.id, n));
  const edges = (g.edges || []).filter((e: any) => idx.has(e.s) && idx.has(e.d));
  // 简易力导向（节点 ≤60，跑 220 步即可稳定）
  for (let it = 0; it < 220; it++) {
    for (let i = 0; i < nodes.length; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < nodes.length; j++) {
        const b = nodes[j];
        let dx = a.x - b.x, dy = a.y - b.y;
        let d2 = dx * dx + dy * dy;
        if (d2 < 1) { dx = 0.1 * (i - j); dy = 0.1; d2 = 1; }
        const d = Math.sqrt(d2);
        const f = Math.min(40, 1800 / d2);
        const fx = dx / d * f, fy = dy / d * f;
        a.vx += fx; a.vy += fy; b.vx -= fx; b.vy -= fy;
      }
    }
    for (const e of edges) {
      const a = idx.get(e.s), b = idx.get(e.d);
      if (!a || !b) continue;
      const dx = b.x - a.x, dy = b.y - a.y;
      const d = Math.sqrt(dx * dx + dy * dy) || 1;
      const target = 92;
      const f = (d - target) * 0.012 * Math.min(2.2, 0.7 + (e.w || 0.5));
      const fx = dx / d * f, fy = dy / d * f;
      a.vx += fx; a.vy += fy; b.vx -= fx; b.vy -= fy;
    }
    for (const n of nodes) {
      n.vx += (W / 2 - n.x) * 0.012;
      n.vy += (H / 2 - n.y) * 0.012;
      n.vx *= 0.82; n.vy *= 0.82;
      n.x += Math.max(-12, Math.min(12, n.vx));
      n.y += Math.max(-12, Math.min(12, n.vy));
      n.x = Math.max(n.r + 4, Math.min(W - n.r - 4, n.x));
      n.y = Math.max(n.r + 4, Math.min(H - n.r - 4, n.y));
    }
  }
  // 画边
  for (const e of edges) {
    const a = idx.get(e.s), b = idx.get(e.d);
    if (!a || !b) continue;
    ctx.strokeStyle = EDGE_COLOR[e.t] || '#7b8794';
    ctx.globalAlpha = 0.22 + Math.min(0.5, (e.w || 0) * 0.12);
    ctx.lineWidth = 0.6 + Math.min(2.6, (e.w || 0.3) * 0.7);
    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.lineTo(b.x, b.y);
    ctx.stroke();
  }
  ctx.globalAlpha = 1;
  // 画节点
  nodeScreen = [];
  for (const n of nodes) {
    const sel = selectedNode && selectedNode.id === n.id;
    const hov = hoverNode && hoverNode.id === n.id;
    ctx.beginPath();
    ctx.arc(n.x, n.y, n.r + (sel ? 3 : hov ? 2 : 0), 0, Math.PI * 2);
    ctx.fillStyle = fileColor(n.rel || '');
    ctx.fill();
    if (sel || hov) { ctx.strokeStyle = '#eaf1fa'; ctx.lineWidth = 1.6; ctx.stroke(); }
    else { ctx.strokeStyle = 'rgba(0,0,0,.35)'; ctx.lineWidth = 1; ctx.stroke(); }
    // 高连接度节点标短名
    if ((n.deg || 0) >= 4 && n.heading) {
      ctx.fillStyle = 'rgba(220,232,246,.72)';
      ctx.font = '9px sans-serif';
      const label = n.heading.split('›').pop()!.trim().slice(0, 10);
      ctx.fillText(label, n.x + n.r + 3, n.y + 3);
    }
    nodeScreen.push({ ...n, sx: n.x, sy: n.y });
  }
}

function renderAssoc(): void {
  const box = byId('liAssocStat');
  if (!box) return;
  if (!assocStat) { box.innerHTML = '<div class="li-empty">联想状态读不到。</div>'; return; }
  const c = assocStat.config || {};
  const s = assocStat.state || {};
  box.innerHTML = '<div class="li-grid">' +
    '<div class="li-m"><div class="k">总开关</div><div class="v"><span class="li-dot" style="background:' + (c.enabled ? '#34d399' : '#f59e0b') + '"></span>' + (c.enabled ? '开' : '关') + '</div><div class="s">enabled</div></div>' +
    '<div class="li-m"><div class="k">今日配额</div><div class="v">' + (s.daily_count ?? 0) + ' / ' + (c.daily_quota ?? 3) + '</div><div class="s">' + esc(s.day || '—') + '</div></div>' +
    '<div class="li-m"><div class="k">上次建议</div><div class="v" style="font-size:13px">' + (s.last_suggest_at ? ago(s.last_suggest_at) : '还没有') + '</div><div class="s">最小间隔 ' + (c.min_interval_min ?? 30) + ' 分钟</div></div>' +
    '<div class="li-m"><div class="k">冷却中</div><div class="v">' + (s.cooldown ?? 0) + '</div><div class="s">同片段 ' + (c.cooldown_hours ?? 24) + 'h 不重复联想</div></div>' +
    '<div class="li-m"><div class="k">已展示记录</div><div class="v">' + (s.surfaced ?? 0) + '</div><div class="s">近 ' + (c.novel_days ?? 7) + ' 天去重</div></div>' +
    '<div class="li-m"><div class="k">候选 / 未读</div><div class="v">' + (assocStat.candidates ?? 0) + ' / ' + (assocStat.unseen ?? 0) + '</div><div class="s">最多存 50 条</div></div>' +
    '</div><div class="li-chips">' +
    '<span class="li-chip">安静时段 <b>' + (c.quiet_start ?? 23) + ':00 – ' + (c.quiet_end ?? 8) + ':00</b>（不推）</span>' +
    '<span class="li-chip">单次最多 <b>' + (c.max_per_tick ?? 2) + ' 条</b></span>' +
    '<span class="li-chip">push_pet <b>' + (c.push_pet ? '开（喂桌宠）' : '关（只进候选）') + '</b></span>' +
    '<span class="li-chip">触发 <b>新文件入库 / 空闲≥8分钟且距上次≥30分钟</b></span>' +
    '</div>' +
    '<div class="li-acts" style="margin-top:8px">' +
    '<button class="li-btn" id="liAssocToggle">' + (c.enabled ? '关闭 watcher' : '开启 watcher') + '</button>' +
    '<button class="li-btn" id="liPushPet">' + (c.push_pet ? '关闭喂桌宠' : '开启喂桌宠') + '</button>' +
    '</div>' +
    '<div class="li-empty" style="padding-top:8px">种子来自最近一条用户消息或新文件名 → FTS 找种子片段 → PPR 在关联图上扩散 → 激活值/冷却/去重/配额过滤 → 写 candidate。' +
    (msg ? '<br><span style="color:#8fb6e8">' + esc(msg) + '</span>' : '') + '</div>';
  const tg = byId('liAssocToggle');
  if (tg) tg.addEventListener('click', async () => {
    const r = await call('assoc_set', { enabled: !c.enabled });
    msg = r && r.ok ? ('watcher 已' + (r.config?.enabled ? '开启' : '关闭')) : ('切换失败：' + (r?.error || '未知'));
    await refresh();
  });
  const pp = byId('liPushPet');
  if (pp) pp.addEventListener('click', async () => {
    const r = await call('assoc_set', { push_pet: !c.push_pet });
    msg = r && r.ok ? ('喂桌宠已' + (r.config?.push_pet ? '开启（下一轮碎碎念会念一条未读候选）' : '关闭（候选只留在队列）')) : ('切换失败：' + (r?.error || '未知'));
    await refresh();
  });
}

function renderCandidates(): void {
  const box = byId('liCands');
  if (!box) return;
  if (!candidates.length) {
    box.innerHTML = '<div class="li-empty">候选队列为空。watcher 会在应用空闲 ≥8 分钟或资料库有新文件时尝试联想（安静时段 23–8 不推）；也可以点上方「手动联想一次」看效果。</div>';
    return;
  }
  box.innerHTML = candidates.slice(0, 20).map((it: any) => {
    const fb = it.feedback === 'useful' ? ' · 已标有用' : it.feedback === 'no' ? ' · 已标无用' : '';
    return '<div class="li-cand" data-cid="' + it.cid + '">' +
      '<div class="t"><span class="li-pill a">激活 ' + Number(it.activation || 0).toFixed(2) + '</span>' +
      '<span>' + esc(it.rel) + (it.heading ? ' › ' + esc(String(it.heading).split('›').pop()!.trim()) : '') + '</span>' +
      '<span class="li-hs">' + esc(it.reason || '') + ' · ' + ago(it.ts) + (it.surfaced ? ' · 已展示' : '') + fb + '</span></div>' +
      '<div class="b">' + esc((it.snippet || '').slice(0, 200)) + '</div>' +
      (it.why ? '<div class="w">' + esc(it.why) + '</div>' : '') +
      '<div class="li-acts"><button class="li-btn ok" data-fb="1">✓ 有用</button><button class="li-btn no" data-fb="0">✗ 没用</button></div>' +
      '</div>';
  }).join('');
  box.querySelectorAll('.li-cand').forEach((el) => {
    const cid = Number(el.getAttribute('data-cid'));
    el.querySelectorAll('[data-fb]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const useful = btn.getAttribute('data-fb') === '1';
        const r = await call('assoc_feedback', cid, useful);
        msg = r && r.ok ? '已反馈 #' + cid + (useful ? '（相关边 ×1.15）' : '（相关边 ×0.8，冷却拉长）') : '反馈失败';
        await refresh();
      });
    });
  });
}

export function mount(container: HTMLElement): void {
  ensureSkin();
  root = container;
  buildShell();
  void refresh();
}

export function refreshIfMounted(): void {
  if (root) void refresh();
}

export function isMounted(): boolean {
  return !!root;
}