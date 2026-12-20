// 插件开关页 + 左侧插件停靠栏（第四十二块）
// 搬迁范围：开关页卡片的固定骨架、每行插件（复选框 + 版本 + 接口数 + 失败说明）、
// 开关成功后/失败后的提示文案、DSH 开关「顺手重启」的提示、停靠栏的筛选与空态。
// pgCall、document.createElement、classList 切换、hubRenderInstalled 全留 legacy。

export const stats = { rows: 0, dock: 0 };

/** 开关页骨架（「刷新」按钮的 onclick 仍在 HTML 里，与老代码一致） */
export const SW_MOUNT_HTML =
  '<div class="pg-card"><div class="pg-h"><span>已装插件</span>' +
  '<button class="opt" style="padding:3px 10px;font-size:12px" onclick="hubRefresh()">刷新</button></div>' +
  '<div class="pg-list" id="swList">读取中…</div>' +
  '<div class="pg-note" style="margin-top:8px">关掉的插件下次启动不再加载；插件之间互不影响，坏一个不拖垮别的。</div></div>';

/**
 * 开关页一行。注意 `disabled` 是属性不是值——这里只拼字符串，由浏览器解析，
 * 与老代码 `it.innerHTML=...` 的路径一致（所以 `exists` 之类不能用 innerHTML 读回校验）。
 */
export function swRowHtml(p: any, esc: (s: any) => string): string {
  stats.rows++;
  const n = (p.apis || []).length;
  return (
    '<input type="checkbox" ' + (p.enabled ? 'checked' : '') + (p.ok ? '' : ' disabled') + '>' +
    '<span class="nm">' + esc(p.name) + ' <span class="sub">v' + esc(p.version || '?') +
    (n ? ' · ' + n + ' 个接口' : ' · 没接口') +
    (p.ok ? '' : ' · ' + esc(p.note || '加载失败')) + '</span></span>' +
    '<span class="sub">' + esc(p.id) + '</span>'
  );
}

export function swToggleMsg(r: any): string {
  return (r && r.note) || '已保存，重启后生效';
}

export function swToggleFail(r: any): string {
  return '改不了：' + ((r && (r.error || r.__err)) || '');
}

/** DSH 开关：成功后宿主已重启，没重启就是「已保存，重启后生效」 */
export function dshToggleMsg(rr: any, on: boolean): string {
  return rr && rr.ok ? '已' + (on ? '启用' : '停用') + '，宿主已重启' : '已保存，宿主重启后生效';
}

/** 停靠栏只放「加载成功 + 已启用 + 不是 DSH」的插件 */
export function dockList(list: any[]): any[] {
  return list.filter((p: any) => p.ok && p.enabled && p.kind !== 'dsh');
}

export function dockItem(p: any): { icon: string; title: string; id: any } {
  return { icon: p.icon || '🧩', title: p.name + '（点开插件中心）', id: p.id };
}

export const DOCK_FAIL = '<span style="font-size:11px;color:var(--text2)">插件没加载</span>';
export const DOCK_EMPTY = '<span style="font-size:11px;color:var(--text2)">没有可用插件</span>';

/** 是否需要画「没有可用插件」：渲染完一个子节点都没有 */
export function dockEmpty(count: number): boolean {
  stats.dock++;
  return count === 0;
}

export function legacyOn(): boolean {
  const w = window as unknown as Record<string, unknown>;
  return !!(w.__DFY_LEGACY_DOCK || w.dfy_dock_legacy);
}

export function install() {
  (window as any).__dfyDock = {
    SW_MOUNT_HTML,
    swRowHtml,
    swToggleMsg,
    swToggleFail,
    dshToggleMsg,
    dockList,
    dockItem,
    DOCK_FAIL,
    DOCK_EMPTY,
    dockEmpty,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}