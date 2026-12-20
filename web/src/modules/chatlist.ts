// 会话列表渲染（第三十一块 / 第 131 块加支线）
// 只算「哪些会话、顺序、每一项的 HTML」，事件绑定与 DOM 挂载仍由 legacy 做。
// 支线（parentId 指向父会话）：排在父会话后面、缩进一级，标题前带 ↳；
// 父会话被删掉的孤儿支线按普通会话显示，不会消失。

export type ChatLike = {
  id: string;
  title: string;
  isMain?: boolean;
  fav?: boolean;
  parentId?: string;
  rootId?: string;
  branchAt?: number;
  msgs?: unknown[];
};
export type ListPlan = { main: { id: string; active: boolean } | null; fav: number[]; reg: number[] };

export const stats = { renders: 0, items: 0 };

/** 与 text.ts 的 esc 一致：只转 & < >，且 String(s||'')（0 会变空串） */
function esc(s: unknown): string {
  return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

/** 沿着 parentId 往上找最顶的祖先（防环） */
function rootOf(chats: ChatLike[], byId: Map<string, ChatLike>, c: ChatLike): string {
  let cur: ChatLike = c;
  const seen = new Set<string>();
  while (true) {
    const pid = cur.parentId ? String(cur.parentId) : '';
    if (!pid || !byId.has(pid) || seen.has(pid)) break;
    seen.add(pid);
    cur = byId.get(pid) as ChatLike;
  }
  return String(cur.id);
}

export function plan(chats: ChatLike[], currentId: string | null, q0: string): ListPlan {
  stats.renders++;
  const q = (q0 || '').toLowerCase();
  const main = chats.find((c) => c.isMain);
  const hit = (c: ChatLike) => !q || String(c.title || '').toLowerCase().includes(q);

  const byId = new Map<string, ChatLike>();
  chats.forEach((c) => byId.set(String(c.id), c));

  // 按「根」分组：子会话一律跟在根会话后面，中间不插别人
  const groups = new Map<string, number[]>();
  chats.forEach((c, i) => {
    if (c.isMain || !hit(c)) return;
    const r = rootOf(chats, byId, c);
    if (!groups.has(r)) groups.set(r, []);
    (groups.get(r) as number[]).push(i);
  });

  const order: number[] = [];
  const emitted = new Set<number>();
  const emit = (i: number) => {
    if (emitted.has(i)) return;
    emitted.add(i);
    order.push(i);
  };

  // 主对话的支线紧跟主对话（主对话本身不在这里，先占位）
  const mainId = main ? String(main.id) : '';
  if (mainId) (groups.get(mainId) || []).forEach(emit);

  chats.forEach((c, i) => {
    if (c.isMain || !hit(c)) return;
    const r = rootOf(chats, byId, c);
    if (String(c.id) !== r) return; // 根先出，子随后
    emit(i);
    (groups.get(r) || []).forEach(emit);
  });
  // 兜底：根被搜索过滤掉、或父被删的孤儿支线，仍然显示
  groups.forEach((arr) => arr.forEach(emit));

  const fav: number[] = [];
  const reg: number[] = [];
  order.forEach((i) => {
    if (chats[i] && chats[i].fav) fav.push(i);
    else if (chats[i]) reg.push(i);
  });

  const mainShown = !!main && hit(main as ChatLike);
  return { main: mainShown && main ? { id: main.id, active: main.id === currentId } : null, fav, reg };
}

export function cls(c: ChatLike, currentId: string | null): string {
  return 'chat-item' + (c.id === currentId ? ' active' : '');
}

export function mainCls(active: boolean): string {
  return 'chat-item main' + (active ? ' active' : '');
}

export function mainHtml(): string {
  return '<span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">🐳 主对话<span class="main-tag">置顶</span></span>';
}

export function itemHtml(c: ChatLike, idx: number, _currentId?: string | null): string {
  stats.items++;
  const t = esc(c.title);
  const lead = c.parentId ? '<span class="br-mark" title="支线对话">↳</span>' : '';
  return (
    lead +
    '<span class="star' +
    (c.fav ? ' on' : '') +
    '" onclick="toggleFav(' +
    idx +
    ',event)">' +
    (c.fav ? '★' : '☆') +
    '</span><span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="' +
    t +
    '">' +
    t +
    '</span><span class="ops"><span class="br" title="从这条会话开支线" onclick="branchFrom(' +
    idx +
    ',event)">支</span><span class="ren" onclick="renameChat(' +
    idx +
    ',event)">✏️</span><span class="del" onclick="delChat(' +
    idx +
    ',event)">×</span></span>'
  );
}

export function legacyOn(): boolean {
  const w = window as unknown as Record<string, unknown>;
  return !!(w.__DFY_LEGACY_CHATLIST || w.dfy_chatlist_legacy);
}

export function install() {
  (window as any).__dfyChatList = {
    plan,
    cls,
    mainCls,
    mainHtml,
    itemHtml,
    esc,
    stats,
    legacyOn,
    version: '0.2.0',
  };
}