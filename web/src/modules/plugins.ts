// DSH 框里"插件 / 插件市场"两个页签：从 legacy-app.js 搬出来。
//
// 这两页全是对 pywebview 的调用 + 拼 HTML：插件列表分"已开启/已关闭/异常"三组、
// 市场是搜索框 + 分类 chips + 卡片网格 + "加载更多"。以前和聊天、forge 挤在一起，
// 改一个按钮文案都要在 4000 行里找。
//
// 搬出来之后：拼串的部分能逐字对比（测试就靠这个），绑定事件的薄壳留在 legacy，
// 老实现整块保留在调用方，一个开关就能退回去。

/* eslint-disable @typescript-eslint/no-explicit-any */
type Any = any;

export type PlugHost = {
  esc: (s: string) => string;
  api: () => Any;
  toast: (msg: string) => void;
  /** 分类 id → 中文名 */
  catZh: (id: string) => string;
  /** 装完之后刷新插件列表（legacy 里的 _dfLoadInstalled） */
  reloadInstalled: () => void;
};

/** 市场页的状态：真源留在 legacy 的 _dfMk，这里只读 */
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

export const stats = { installed: 0, rows: 0, cards: 0, installs: 0 };

/** 插件列表：三组分组，空列表给一句提示 */
export function renderInstalled(body: HTMLElement | null, list: Any[], host: PlugHost): void {
  if (!body) return;
  stats.installed++;
  const arr = list || [];
  if (!arr.length) {
    body.innerHTML = '<div class="df-foot-note" style="padding:20px">没有读到插件，点刷新试试。</div>';
    return;
  }
  body.innerHTML = '';
  const groups: [string, Any[]][] = [
    ['已开启', arr.filter((p) => p.ok && p.enabled)],
    ['已关闭', arr.filter((p) => p.ok && !p.enabled)],
    ['异常', arr.filter((p) => !p.ok)]
  ];
  let any = false;
  for (const [name, items] of groups) {
    if (!items.length) continue;
    any = true;
    const h = document.createElement('div');
    h.className = 'df-sect';
    h.textContent = name + '（' + items.length + '）';
    body.appendChild(h);
    for (const p of items) {
      body.appendChild(rowEl(p, host));
      stats.rows++;
    }
  }
  if (!any) body.innerHTML = '<div class="df-foot-note" style="padding:20px">没有插件。</div>';
}

/** 一行插件：图标 + 名字 + 描述 + 开关 */
export function rowEl(p: Any, host: PlugHost): HTMLElement {
  const esc = host.esc;
  const r = document.createElement('div');
  r.className = 'df-row';
  r.innerHTML =
    '<div class="df-tile">' + esc(p.icon || '🧩') + '</div>' +
    '<div style="flex:1;min-width:0"><div class="df-t">' + esc(p.name || p.id) + '</div>' +
    '<div class="df-d">' + esc(p.desc || p.id || '') + '</div></div>' +
    '<div class="df-sw' + (p.enabled ? ' on' : '') + '"></div>';
  const sw = r.querySelector('.df-sw') as HTMLElement | null;
  if (sw) {
    sw.onclick = () => {
      const want = !p.enabled;
      Promise.resolve(host.api().plugin_set_enabled(p.id, want))
        .then((res: Any) => {
          if (res && res.ok) {
            p.enabled = want;
            sw.classList.toggle('on', want);
            host.toast(res.note || '已记录，重启生效');
          }
        })
        .catch(() => undefined);
    };
  }
  return r;
}

/** 市场页骨架（搜索框 + 排序 + 分类位 + 网格 + 更多），事件由调用方绑 */
export function marketShell(state: MkState, esc: (s: string) => string): string {
  return (
    '<div class="mk-bar">' +
    '<input class="mk-search" id="dfMkQ" placeholder="搜索插件，例如：通知、终端、记忆…" value="' + esc(state.q) + '">' +
    '<select class="mk-sort" id="dfMkSort"><option value="stars">按星标</option><option value="downloads">按下载</option><option value="new">最新收录</option></select></div>' +
    '<div class="mk-chips" id="dfMkChips"><button class="mk-chip on" data-c="all">正在读取目录…</button></div>' +
    '<div class="mk-grid" id="dfMkGrid"></div><div class="mk-more" id="dfMkMore"></div>'
  );
}

/** 分类 chips：全部 + 各分类，带数量 */
export function catsHtml(state: MkState, cats: Any[], total: number, esc: (s: string) => string): string {
  let html =
    '<button class="mk-chip' + (state.cat === 'all' ? ' on' : '') + '" data-c="all">全部' +
    (total ? ' (' + total + ')' : '') + '</button>';
  for (const c of cats || []) {
    html +=
      '<button class="mk-chip' + (state.cat === c.id ? ' on' : '') + '" data-c="' + esc(c.id) + '">' +
      esc(c.zh || c.id) + (c.count ? ' (' + c.count + ')' : '') + '</button>';
  }
  return html;
}

/** 市场卡片 */
export function cardEl(p: Any, host: PlugHost): HTMLElement {
  const esc = host.esc;
  stats.cards++;
  const c = document.createElement('div');
  c.className = 'mk-card';
  const nm = p.name || p.npm || '未命名';
  const meta = [p.owner, p.version ? 'v' + p.version : '', p.stars ? '★ ' + p.stars : '']
    .filter(Boolean)
    .join(' · ');
  c.innerHTML =
    '<div style="display:flex;align-items:center;gap:10px"><div class="df-tile">🧩</div>' +
    '<div style="min-width:0"><div class="df-t">' + esc(nm) + '</div><div class="mk-meta">' + esc(meta) + '</div></div></div>' +
    '<div class="mk-desc">' + esc(p.desc || '（这个插件没写描述）') + '</div>' +
    '<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap"><span class="mk-tag">' +
    esc(host.catZh(p.category)) + '</span>' +
    '<button class="mk-install' + (p.installed ? ' done' : '') + '">' + (p.installed ? '已安装' : '安装') + '</button></div>';
  const btn = c.querySelector('.mk-install') as HTMLButtonElement | null;
  if (btn) {
    btn.onclick = () => {
      if (btn.classList.contains('done')) return;
      const spec = p.npm || p.name;
      btn.textContent = '安装中…';
      btn.disabled = true;
      stats.installs++;
      Promise.resolve(host.api().market_install(spec))
        .then((r: Any) => {
          if (r && r.ok) {
            btn.textContent = '已安装';
            btn.classList.add('done');
            host.reloadInstalled();
            host.toast('已安装 ' + spec);
          } else {
            btn.textContent = '安装';
            btn.disabled = false;
            host.toast('装不上：' + ((r && r.error) || '未知错误'));
          }
        })
        .catch(() => {
          btn.textContent = '安装';
          btn.disabled = false;
        });
    };
  }
  return c;
}

/** 底部"加载更多 / 共 N 个" */
export function moreHtml(shown: number, total: number): string {
  return shown < total
    ? '<button class="df-tab" onclick="_dfMkNext()">加载更多（已显示 ' + shown + ' / ' + total + '）</button>'
    : '<div class="df-foot-note">共 ' + total + ' 个插件</div>';
}

/** 给 legacy 侧用的门面 */
export function install(): void {
  const w = window as unknown as Record<string, any>;
  w.__dfyPlugins = {
    renderInstalled,
    rowEl,
    marketShell,
    catsHtml,
    cardEl,
    moreHtml,
    stats,
    legacyOn: () => {
      try {
        return w.__DFY_LEGACY_PLUGINS === true || localStorage.getItem('dfy_plugins_legacy') === '1';
      } catch {
        return w.__DFY_LEGACY_PLUGINS === true;
      }
    }
  };
}