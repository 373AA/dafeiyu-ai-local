// 酒馆角色卡（SillyTavern chara_card_v2）前端端口：
// 设置 → 人格卡页里展示已导入卡片，支持导入 JSON/PNG、启用/停用、删除、按开场白开新对话。
// 真正解析/存储/世界书匹配在 Python 的 dfy_charcard.py；这里只做界面与调用。

type Any = any;

const S = {
  cards: [] as Any[],
  active: '',
  selected: '',
  busy: false,
  reads: 0,
  imports: 0,
};

function byId(id: string): HTMLElement | null {
  return document.getElementById(id);
}

function api(): Any {
  return ((window as any).pywebview && (window as any).pywebview.api) || null;
}

async function call(name: string, ...args: Any[]): Promise<Any> {
  const a = api();
  const f = a ? a[name] : null;
  if (typeof f !== 'function') throw new Error('缺少接口 ' + name);
  return await f.apply(a, args);
}

function toast(msg: string): void {
  const f = (window as any).pgToast;
  if (typeof f === 'function') {
    try { f(msg); return; } catch { /* ignore */ }
  }
  setState(msg);
}

function setState(msg: string): void {
  const el = byId('charcardState');
  if (el) el.textContent = msg;
}

function ensureSkin(): void {
  if (byId('charcardSkin')) return;
  const st = document.createElement('style');
  st.id = 'charcardSkin';
  st.textContent = [
    '.charcard-list{display:flex;flex-direction:column;gap:8px;margin-top:8px}',
    '.charcard-empty{font-size:12px;color:var(--text2);padding:8px 10px;border:1px dashed var(--border);border-radius:10px;line-height:1.6}',
    '.charcard-item{border:1px solid var(--border);border-radius:11px;padding:9px 11px;background:var(--card);box-shadow:var(--shadow)}',
    '.charcard-item.on{border-color:rgba(77,107,254,.5);background:rgba(77,107,254,.06)}',
    '.cc-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap}',
    '.cc-name{font-size:13px;font-weight:650;color:var(--text);cursor:pointer;user-select:text}',
    '.cc-name:hover{color:var(--accent)}',
    '.cc-badge{font-size:10.5px;line-height:1.5;padding:1px 7px;border-radius:20px;color:#0f9c6f;background:rgba(16,168,120,.14);font-weight:600}',
    '.cc-meta{font-size:11px;color:var(--text2);margin-top:3px;line-height:1.5}',
    '.cc-desc{font-size:12px;color:var(--text2);margin-top:4px;line-height:1.55;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}',
    '.cc-acts{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}',
    '.cc-btn{border:1px solid var(--border);border-radius:8px;background:transparent;color:var(--text);cursor:pointer;font-family:inherit;font-size:11.5px;line-height:1.5;padding:3px 10px}',
    '.cc-btn:hover{background:var(--hover)}',
    '.cc-btn.on{color:#4d6bfe;border-color:rgba(77,107,254,.45);background:rgba(77,107,254,.1);font-weight:600}',
    '.cc-btn.danger:hover{color:#d0525c;border-color:rgba(220,80,90,.45);background:rgba(220,80,90,.08)}',
    '.cc-preview{margin-top:10px;padding:10px 12px;border:1px solid var(--border);border-radius:11px;background:rgba(127,127,127,.05);font-size:12px;line-height:1.7;color:var(--text2);white-space:pre-wrap;word-break:break-word;max-height:260px;overflow:auto}',
    '.cc-preview b{color:var(--text);font-weight:600}',
  ].join('\n');
  document.head.appendChild(st);
}

function esc(s: Any): string {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' } as Any
  )[c]);
}

function findCard(id: string): Any {
  return S.cards.find((c) => String(c.id) === String(id)) || null;
}

function renderList(): void {
  const box = byId('charcardList');
  if (!box) return;
  if (!S.cards.length) {
    box.innerHTML = '<div class="charcard-empty">还没有导入角色卡。点上方「📥 导入角色卡」选择酒馆导出的 JSON 或 PNG 图片卡；导入后在卡片上点「启用」即可让大肥鱼按角色卡的身份、性格和世界书来扮演。</div>';
  } else {
    box.innerHTML = S.cards.map((c) => {
      const on = !!c.active;
      const tags = Array.isArray(c.tags) && c.tags.length ? ' · #' + c.tags.slice(0, 5).join(' #') : '';
      const meta = [c.creator ? '作者：' + c.creator : '', c.version ? 'v' + c.version : '',
        c.entries ? '世界书 ' + c.entries + ' 条' : ''].filter(Boolean).join(' · ');
      return '<div class="charcard-item' + (on ? ' on' : '') + '" data-id="' + esc(c.id) + '">'
        + '<div class="cc-head"><span class="cc-name" data-act="preview" data-id="' + esc(c.id) + '" title="点开看设定预览">' + esc(c.name) + '</span>'
        + (on ? '<span class="cc-badge">当前启用</span>' : '') + '</div>'
        + (meta || tags ? '<div class="cc-meta">' + esc(meta) + esc(tags) + '</div>' : '')
        + (c.description ? '<div class="cc-desc">' + esc(c.description) + '</div>' : '')
        + '<div class="cc-acts">'
        + (on
          ? '<button type="button" class="cc-btn" data-act="clear">停用</button>'
          : '<button type="button" class="cc-btn on" data-act="activate" data-id="' + esc(c.id) + '">启用</button>')
        + '<button type="button" class="cc-btn" data-act="start" data-id="' + esc(c.id) + '">💬 开始新对话</button>'
        + '<button type="button" class="cc-btn" data-act="preview" data-id="' + esc(c.id) + '">预览设定</button>'
        + '<button type="button" class="cc-btn danger" data-act="delete" data-id="' + esc(c.id) + '">删除</button>'
        + '</div></div>';
    }).join('');
  }
  const act = findCard(S.active);
  if (!S.cards.length) setState('未启用（当前使用默认大肥鱼人格）');
  else if (act) setState('当前启用：' + act.name + ' · 下一句回复起按角色卡设定生效');
  else setState('未启用（已导入 ' + S.cards.length + ' 张，点「启用」后生效）');
  renderPreview();
}

function renderPreview(): void {
  const box = byId('charcardPreview');
  if (!box) return;
  let c = S.selected ? findCard(S.selected) : (S.active ? findCard(S.active) : null) || S.cards[0];
  if (!c) { box.style.display = 'none'; box.textContent = ''; return; }
  S.selected = String(c.id);
  box.style.display = '';
  const lines: string[] = [];
  lines.push('<b>' + esc(c.name) + '</b>' + (c.active ? '（当前启用）' : ''));
  if (c.tags && c.tags.length) lines.push('标签：' + esc(c.tags.join(' · ')));
  if (c.description) lines.push('设定：' + esc(c.description));
  if (c.firstMes) lines.push('开场白：' + esc(c.firstMes));
  lines.push('---');
  lines.push('导入文件：' + esc(c.source || '—') + ' · 格式：' + esc(c.spec || '—'));
  box.innerHTML = lines.join('\n');
}

export async function refresh(): Promise<void> {
  S.reads++;
  try {
    const r = await call('charcard_list');
    if (!r || !r.ok) { setState((r && r.error) || '角色卡列表读取失败'); return; }
    S.cards = Array.isArray(r.cards) ? r.cards : [];
    S.active = String(r.active || '');
    if (S.selected && !findCard(S.selected)) S.selected = '';
    renderList();
  } catch (e) {
    setState('角色卡模块未就绪：' + String((e as Any)?.message || e));
  }
}

export async function importCard(): Promise<void> {
  if (S.busy) return;
  S.busy = true;
  S.imports++;
  try {
    setState('请选择酒馆角色卡文件（.json / .png）…');
    const r = await call('charcard_import_dialog');
    if (!r || !r.ok) {
      if (r && /取消/.test(String(r.error || ''))) setState('已取消导入');
      else toast('导入失败：' + ((r && r.error) || '未知错误'));
      return;
    }
    S.selected = String(r.id || '');
    await refresh();
    const c = findCard(r.id);
    if (c) setState('已导入角色卡：' + c.name + '（点「启用」后生效）');
    toast('已导入角色卡：' + ((r.summary && r.summary.name) || ''));
  } catch (e) {
    toast('导入失败：' + String((e as Any)?.message || e));
  } finally {
    S.busy = false;
  }
}

export async function importPath(path: string): Promise<Any> {
  try {
    const r = await call('charcard_import_path', path);
    if (!r || !r.ok) { toast('导入失败：' + ((r && r.error) || '')); return r; }
    S.selected = String(r.id || '');
    await refresh();
    return r;
  } catch (e) {
    toast('导入失败：' + String((e as Any)?.message || e));
    return { ok: false, error: String(e) };
  }
}

export async function activate(id: string): Promise<void> {
  const c = findCard(id);
  try {
    const r = await call('charcard_activate', id);
    if (!r || !r.ok) { toast('启用失败：' + ((r && r.error) || '')); return; }
    await refresh();
    toast('已启用角色卡：' + (c ? c.name : '') + '，下一句回复起生效');
  } catch (e) {
    toast('启用失败：' + String((e as Any)?.message || e));
  }
}

export async function clear(): Promise<void> {
  try {
    const r = await call('charcard_clear');
    if (!r || !r.ok) { toast('停用失败：' + ((r && r.error) || '')); return; }
    await refresh();
    toast('已停用角色卡，恢复默认大肥鱼人格');
  } catch (e) {
    toast('停用失败：' + String((e as Any)?.message || e));
  }
}

export async function del(id: string): Promise<void> {
  const c = findCard(id);
  const name = c ? c.name : '这张角色卡';
  let ok = false;
  try { ok = window.confirm('删除角色卡「' + name + '」？\n会移到回收站，可在回收站恢复。'); } catch { ok = false; }
  if (!ok) return;
  try {
    const r = await call('charcard_delete', id);
    if (!r || !r.ok) { toast('删除失败：' + ((r && r.error) || '')); return; }
    if (S.selected === id) S.selected = '';
    await refresh();
    toast('已删除角色卡：' + name);
  } catch (e) {
    toast('删除失败：' + String((e as Any)?.message || e));
  }
}

export async function preview(id: string): Promise<void> {
  if (!findCard(id)) return;
  S.selected = id;
  renderPreview();
}

export async function startChat(id: string): Promise<void> {
  const c = findCard(id);
  try {
    if (S.active !== id) {
      const a = await call('charcard_activate', id);
      if (!a || !a.ok) { toast('启用失败：' + ((a && a.error) || '')); return; }
      await refresh();
    }
    const g = await call('charcard_greeting', id);
    if (!g || !g.ok) { toast('读取开场白失败：' + ((g && g.error) || '')); return; }
    const w = window as Any;
    if (typeof w.newChat !== 'function') { toast('无法新建对话'); return; }
    w.newChat('');
    const H = w.__dfyChatHost;
    if (H && H.msgs && g.firstMes) {
      H.msgs.push({ role: 'assistant', content: String(g.firstMes), ts: Date.now(), charcard: id });
    }
    if (H) { H.render(); H.save(); }
    if (H && H.chat) {
      H.chat.title = String(g.name || (c && c.name) || '角色对话').slice(0, 24);
      H.chat.charcardId = id;
      H.save();
      H.render();
    }
    const close = w.closeSettings;
    if (typeof close === 'function') { try { close(); } catch { /* ignore */ } }
    toast('已启用「' + ((g && g.name) || '角色') + '」并新建对话');
  } catch (e) {
    toast('开始对话失败：' + String((e as Any)?.message || e));
  }
}

function bindList(): void {
  const box = byId('charcardList');
  if (!box || (box as Any)._ccBound) return;
  (box as Any)._ccBound = true;
  box.addEventListener('click', (ev) => {
    const el = (ev.target as HTMLElement).closest('[data-act]') as HTMLElement | null;
    if (!el) return;
    const act = el.getAttribute('data-act') || '';
    const id = el.getAttribute('data-id') || '';
    if (act === 'activate') void activate(id);
    else if (act === 'clear') void clear();
    else if (act === 'delete') void del(id);
    else if (act === 'preview') void preview(id);
    else if (act === 'start') void startChat(id);
  });
}

export function install(): void {
  ensureSkin();
  const w = window as Any;
  w.__dfyCard = {
    refresh, importCard, importPath, activate, clear, del, preview, startChat,
    stats: S,
    version: '0.1.0',
  };
  bindList();
  const boot = (tries: number) => {
    if (!byId('charcardList')) {
      if (tries > 0) setTimeout(() => boot(tries - 1), 400);
      return;
    }
    bindList();
    void refresh();
  };
  boot(15);
  // pywebview 桥通常比模块晚一点就绪，稍后再刷一次
  setTimeout(() => { if (byId('charcardList')) void refresh(); }, 1800);
}