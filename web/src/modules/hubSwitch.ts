// hub 大厅「插件开关」页的外壳 + 一行插件条目的内层 HTML。
//
// 这个页的 mount 很短（一张卡 + 一个空 list），真正有点体积的是 refresh 里"把 plugin_list 的每一项
// 拼成一行"那段：checkbox 的 checked / disabled 拼接顺序、接口数量文案、加载失败时补 note、右侧 id。
// 这里只把这两段纯模板搬出来，refresh 仍然在 legacy 里逐个 createElement + 挂 onchange。
//
// 拼 checkbox 那段有三个容易改错的细节，原样保留：
//   1. 属性是 '<input type="checkbox" ' + (checked?'checked':'') + (ok?'':' disabled') + '>'
//      —— 两个布尔都靠前置空格拼，enabled 且 ok 时成品是 `checked>`，两个都假时是 `  disabled>`
//      （**两个空格**）。用模板字面量重排会改变字节。
//   2. 有接口才显示「· N 个接口」，否则「· 没接口」；这一截在 name 的 <span class="sub"> 里面。
//   3. 失败时补「 · note」，note 为空则落在「加载失败」。
//
// 回退：localStorage.dfy_hubswitch_legacy='1' 或 window.__DFY_LEGACY_HUBSWITCH=true。

export interface PluginRow {
  id: string;
  name: string;
  version?: string;
  enabled?: boolean;
  ok?: boolean;
  note?: string;
  apis?: any[];
}

export const stats = { mounts: 0, rows: 0, since: Date.now() };

/** 插件开关页：一张卡 + 空 list + 底部说明。 */
export function mountHtml(): string {
  return (
    '<div class="pg-card"><div class="pg-h"><span>已装插件</span>' +
    '<button class="opt" style="padding:3px 10px;font-size:12px" onclick="hubRefresh()">刷新</button></div>' +
    '<div class="pg-list" id="swList">读取中…</div>' +
    '<div class="pg-note" style="margin-top:8px">关掉的插件下次启动不再加载；插件之间互不影响，坏一个不拖垮别的。</div></div>'
  );
}

/**
 * 一行插件的**内层** HTML（外层 `<div class="pg-item">` 仍由 legacy 创建）。
 * esc 传 legacy 的 pgEsc，保证转义行为与老路径逐字一致。
 */
export function rowInner(p: PluginRow, esc: (s: any) => string): string {
  stats.rows++;
  const n = (p.apis || []).length;
  return (
    '<input type="checkbox" ' + (p.enabled ? 'checked' : '') + (p.ok ? '' : ' disabled') + '>' +
    '<span class="nm">' + esc(p.name) + ' <span class="sub">v' + esc(p.version || '?') +
    (n ? ' · ' + n + ' 个接口' : ' · 没接口') + (p.ok ? '' : ' · ' + esc(p.note || '加载失败')) + '</span></span>' +
    '<span class="sub">' + esc(p.id) + '</span>'
  );
}

export function mount(b: HTMLElement): void {
  stats.mounts++;
  b.innerHTML = mountHtml();
}

export function legacyOn(): boolean {
  try {
    if ((window as any).__DFY_LEGACY_HUBSWITCH) return true;
    return localStorage.getItem('dfy_hubswitch_legacy') === '1';
  } catch (e) {
    return false;
  }
}

export function install() {
  (window as any).__dfyHubSwitch = {
    mountHtml,
    rowInner,
    mount,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}