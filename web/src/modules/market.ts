// 插件市场的"数据层"：hub 大厅和 DSH 框里的市场页共用这一份。
//
// 以前是两套一样的代码各写一遍：都是 status + categories 两个调用、都是
// market_search(q,cat,page,size,sort)、都是把 total/cats 记回自己的状态对象。
// 差别只在渲染（hub 用 mk-*/hub-* 的样式，DSH 用 df-*）和提示文案，
// 所以这里只做"取数 + 状态推进"，一个 DOM 都不碰，渲染各自保留。
//
// 状态对象的字段名两边一致（q / cat / page / size / sort / total / cats），
// 直接复用，减少"这个页面和那个页面参数不一样"的隐性问题。

/* eslint-disable @typescript-eslint/no-explicit-any */
type Any = any;

export type MkState = {
  q: string;
  cat: string;
  page: number;
  size: number;
  sort: string;
  total: number;
  cats: Any[];
  timer: Any;
};

export const stats = { catLoads: 0, searches: 0, installs: 0, errors: 0 };

/** 造一份市场状态。size 是两边唯一的差异（hub 一屏 40，DSH 24）。 */
export function createState(size: number): MkState {
  return { q: '', cat: 'all', page: 0, size: size, sort: 'stars', total: 0, cats: [], timer: null };
}

/** 分类目录：先问总数，再问分类。顺序和原来一致，假 api 下的调用次数才可复现。 */
export async function loadCats(api: Any, st: MkState): Promise<{ ok: boolean; total: number; cats: Any[]; error?: string }> {
  stats.catLoads++;
  try {
    const s = await api.market_status();
    const cats = await api.market_categories();
    st.total = (s && s.total) || 0;
    st.cats = Array.isArray(cats) ? cats : [];
    return { ok: true, total: st.total, cats: st.cats };
  } catch (e) {
    stats.errors++;
    return { ok: false, total: st.total, cats: st.cats, error: String(e) };
  }
}

/** 一页搜索结果。page 由调用方先设好（0 = 首页，next() 加一页）。 */
export async function search(
  api: Any,
  st: MkState
): Promise<{ ok: boolean; rows: Any[]; total: number; error?: string; raw?: Any }> {
  stats.searches++;
  try {
    const r = await api.market_search(st.q, st.cat, st.page, st.size, st.sort);
    if (!r || r.__err || r.ok === false) {
      stats.errors++;
      return { ok: false, rows: [], total: st.total, error: (r && (r.__err || r.error)) || '联网失败', raw: r };
    }
    const rows = r.rows || [];
    st.total = r.total || 0;
    return { ok: true, rows: rows, total: st.total, raw: r };
  } catch (e) {
    stats.errors++;
    return { ok: false, rows: [], total: st.total, error: String(e), raw: null };
  }
}

/** 装一个插件。成功/失败都原样返回，怎么提示交给各自的渲染层。 */
export async function install(api: Any, spec: string): Promise<{ ok: boolean; res: Any; error?: string }> {
  stats.installs++;
  try {
    const r = await api.market_install(spec);
    if (r && r.ok) return { ok: true, res: r };
    return { ok: false, res: r, error: (r && (r.error || r.__err)) || '未知错误' };
  } catch (e) {
    stats.errors++;
    return { ok: false, res: null, error: String(e) };
  }
}

/** 分类 id → 中文名（复数分类按 " / " 连起来） */
export function catZh(cats: Any[], cat: Any): string {
  const arr = Array.isArray(cat) ? cat : [cat];
  const out = arr
    .filter(Boolean)
    .map((x: string) => {
      const f = (cats || []).filter((k: Any) => k.id === x)[0];
      return f ? f.zh || x : x;
    })
    .join(' / ');
  return out || '未分类';
}

/** 翻下一页（page++，真正的加载由调用方接着做） */
export function next(st: MkState): void {
  st.page++;
}

/** 给 legacy 侧用的门面 */
export function installFacade(): void {
  const w = window as unknown as Record<string, any>;
  w.__dfyMarket = { createState, loadCats, search, install, catZh, next, stats };
}