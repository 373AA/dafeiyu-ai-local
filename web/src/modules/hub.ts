// 插件中心（hub 大厅）的列表页与市场页：从 legacy-app.js 搬出来。
//
// 这块和 DSH 框里的"插件 / 市场"两页功能重复，但外观不一样（hub 用
// hub-* / mk-* 的样式与布局，DSH 用 df-*），所以渲染各留一份、保持逐字不变；
// 真正重复的"取数 + 翻页 + 安装"已经收进 modules/market.ts，两边共用。
//
// 详情页（各插件自己的专属界面）仍由 legacy 的 _hubViews 提供，这里只负责
// 把它挂上去之前的那些列表/市场页面，以及市场插件（DSH 包）的统一详情页。

import { createState, loadCats, search, install as mktInstall, catZh, next, stats as mktStats } from './market';
import type { MkState } from './market';

/* eslint-disable @typescript-eslint/no-explicit-any */
type Any = any;

export type HubHost = {
  esc: (s: string) => string;
  api: () => Any;
  toast: (m: string) => void;
  /** legacy 的 pgCall(name, ...args) */
  call: (name: string, ...args: Any[]) => Promise<Any>;
  list: () => Any[];
  setList: (l: Any[]) => void;
  el: (id: string) => HTMLElement | null;
  /** 切页 / 进详情，仍由 legacy 调度（它要管 _hubTab、_hubViews） */
  show: (id: string) => void;
  /** 装完之后刷新 DSH 的已装列表（原来调 _dfLoadInstalled） */
  reloadInstalled: () => void;
  /** 本地插件开关（原 hubSwToggle） */
  toggle: (id: string, on: boolean, el: HTMLElement | null) => Promise<Any>;
  /** 市场插件开关 + 重启宿主（原 hubSwToggleDsh） */
  dshToggle: (pkg: string, on: boolean, el: HTMLElement | null) => Promise<Any>;
};

export const stats = { navs: 0, installed: 0, rows: 0, markets: 0, cards: 0, repairs: 0 };

const _mk: MkState = createState(40);

function navBtn(host: HubHost, id: string, ic: string, nm: string, extra: string): HTMLElement {
  const b = document.createElement('button');
  b.className = 'hub-item';
  b.dataset.pid = id;
  b.innerHTML =
    '<span class="ic">' + ic + '</span><span class="nm">' + host.esc(nm) + '</span>' +
    (extra ? '<span class="st">' + host.esc(extra) + '</span>' : '');
  b.onclick = function () {
    host.show(id);
  };
  return b;
}

function navPlugin(host: HubHost, p: Any, extra: string): HTMLElement {
  const b = document.createElement('button');
  b.className = 'hub-item' + (p.ok ? '' : ' off');
  b.dataset.pid = p.id;
  b.innerHTML =
    '<span class="ic">' + (p.icon || '🧩') + '</span><span class="nm">' + host.esc(p.name || p.id) + '</span>' +
    (extra ? '<span class="st">' + host.esc(extra) + '</span>' : '');
  // 市场插件也有统一的详情页，异常也要能点进去看原因
  if (p.ok || p.kind === 'dsh')
    b.onclick = function () {
      host.show(p.id);
    };
  return b;
}

/** 左侧导航 + 底部统计，然后打开 pid 指定的页 */
export async function load(pid: string | null, host: HubHost): Promise<void> {
  stats.navs++;
  const nav = host.el('hubNav');
  const list = await host.call('plugin_list');
  if (!Array.isArray(list)) {
    if (nav) nav.innerHTML = '<div class="hub-empty">读不到插件清单</div>';
    return;
  }
  host.setList(list);
  // 左侧导航：Python 插件有自己的页面；市场装的 DSH 插件现在也有统一详情页。
  // 以前把它们整段过滤掉，结果"装了十来个市场插件，这里一个都看不到"，这才是真正让人以为没同步的原因。
  const pyOnly = list.filter(function (p: Any) {
    return p.kind !== 'dsh';
  });
  const usable = pyOnly.filter(function (p: Any) {
    return p.ok && p.enabled;
  });
  const off = pyOnly.filter(function (p: Any) {
    return p.ok && !p.enabled;
  });
  const bad = pyOnly.filter(function (p: Any) {
    return !p.ok;
  });
  const mkt = list.filter(function (p: Any) {
    return p.kind === 'dsh';
  });
  if (nav) {
    nav.innerHTML = '';
    nav.appendChild(navBtn(host, 'installed', '▦', '已安装', usable.length ? usable.length + ' 个' : ''));
    nav.appendChild(navBtn(host, 'market', '▤', '插件市场', ''));
    if (usable.length || off.length || bad.length) {
      const t = document.createElement('div');
      t.className = 'hub-sec';
      t.textContent = '已装插件';
      nav.appendChild(t);
    }
    usable.forEach(function (p: Any) {
      nav.appendChild(navPlugin(host, p, ''));
    });
    off.forEach(function (p: Any) {
      nav.appendChild(navPlugin(host, p, '已关'));
    });
    bad.forEach(function (p: Any) {
      nav.appendChild(navPlugin(host, p, '异常'));
    });
    if (mkt.length) {
      const t2 = document.createElement('div');
      t2.className = 'hub-sec';
      t2.textContent = '市场插件（' + mkt.length + '）';
      nav.appendChild(t2);
      mkt.forEach(function (p: Any) {
        const tag = p.present === false ? '缺目录' : p.ok ? (p.enabled ? '已开' : '已关') : '异常';
        nav.appendChild(navPlugin(host, p, tag));
      });
    }
    if (!usable.length && !off.length && !bad.length && !mkt.length)
      nav.innerHTML = '<div class="hub-empty">没有可用插件</div>';
  }
  const foot = host.el('hubFoot');
  if (foot) foot.textContent = usable.length + mkt.length + ' 个插件在册 · 数据都在本机';
  host.show(pid || 'installed');
}

/** 一行插件（已安装列表用） */
export function instRow(p: Any, host: HubHost): HTMLElement {
  stats.rows++;
  const row = document.createElement('div');
  row.className = 'hub-row';
  const isDsh = p.kind === 'dsh';
  const n = (p.apis || []).length;
  const d =
    p._desc ||
    p.desc ||
    p.note ||
    (n ? n + ' 个接口可用' : isDsh ? 'DSH 市场插件' : '本地插件');
  row.innerHTML =
    '<div class="hub-tile">' + (p.icon || '🧩') + '</div>' +
    '<div class="hx"><div class="hx-t">' + host.esc(p.name || p.id) +
    (p.version ? '<span class="hx-v">v' + host.esc(p.version) + '</span>' : '') +
    (isDsh ? '<span class="hx-v">市场</span>' : '') +
    (p.ok ? '' : '<span class="hx-v" style="color:#f85149;border-color:rgba(248,81,73,.42)">异常</span>') +
    '</div><div class="hx-d">' + host.esc(d) + '</div></div>';
  const sw = document.createElement('div');
  sw.className = 'hub-sw' + (p.enabled ? ' on' : '') + (p.ok ? '' : ' dis');
  sw.innerHTML = '<i></i>';
  sw.title = p.ok ? (p.enabled ? '点击关闭' : '点击开启') : '加载失败';
  sw.onclick = function (e: MouseEvent) {
    e.stopPropagation();
    const want = !p.enabled;
    const task = isDsh ? host.dshToggle(p.pkg || p.name, want, sw) : host.toggle(p.id, want, sw);
    Promise.resolve(task).catch(function () {
      /* 开关失败会 toast，界面状态由调用方回滚 */
    });
  };
  row.appendChild(sw);
  row.onclick = function () {
    if (isDsh) {
      host.show(p.id);
      return;
    }
    if (!p.ok) {
      host.toast('这个插件加载失败了：' + (p.note || '原因见日志'));
      return;
    }
    if (!p.enabled) {
      host.toast('它现在是关着的，打开右侧开关并重启后就能进');
      return;
    }
    host.show(p.id);
  };
  return row;
}

/** 已安装列表：已开启 / 已关闭 / 异常三组 */
export function installed(host: HubHost, descOf?: (id: string) => string): void {
  const body = host.el('hubBody');
  if (!body) return;
  stats.installed++;
  const list = host.list() || [];
  if (!list.length) {
    body.innerHTML = '<div class="pg-note">没有读到插件。</div>';
    return;
  }
  body.innerHTML = '';
  (
    [
      ['已开启', list.filter(function (p: Any) { return p.ok && p.enabled; })],
      ['已关闭', list.filter(function (p: Any) { return p.ok && !p.enabled; })],
      ['异常', list.filter(function (p: Any) { return !p.ok; })]
    ] as [string, Any[]][]
  ).forEach(function (g) {
    if (!g[1].length) return;
    const h = document.createElement('div');
    h.className = 'hub-sec-t';
    h.textContent = g[0] + '（' + g[1].length + '）';
    body.appendChild(h);
    g[1].forEach(function (p: Any) {
      if (descOf) {
        const d = descOf(p.id);
        if (d) p._desc = d;
      }
      body.appendChild(instRow(p, host));
    });
  });
}

/** 市场页：外壳 + 分类 chips + 首页结果 */
export async function market(host: HubHost): Promise<void> {
  const body = host.el('hubBody');
  if (!body) return;
  stats.markets++;
  body.innerHTML =
    '<div class="mk-bar">' +
    '<input class="mk-search" id="mkQ" placeholder="搜索插件，例如：通知、终端、记忆…" value="' + host.esc(_mk.q) + '">' +
    '<select class="mk-sort" id="mkSort">' +
    '<option value="stars">按星标</option><option value="downloads">按下载</option><option value="new">最新收录</option>' +
    '</select></div>' +
    '<div class="mk-chips" id="mkChips"><button class="mk-chip on" data-c="all">正在读取目录…</button></div>' +
    '<div class="mk-grid" id="mkGrid"></div>' +
    '<div class="mk-more" id="mkMore"></div>';
  const qEl = host.el('mkQ') as HTMLInputElement | null;
  const sortEl = host.el('mkSort') as HTMLSelectElement | null;
  if (sortEl) sortEl.value = _mk.sort;
  if (qEl)
    qEl.oninput = function () {
      clearTimeout(_mk.timer);
      _mk.timer = setTimeout(function () {
        _mk.q = qEl.value.trim();
        _mk.page = 0;
        void mkLoad(host);
      }, 320);
    };
  if (sortEl)
    sortEl.onchange = function () {
      _mk.sort = sortEl.value;
      _mk.page = 0;
      void mkLoad(host);
    };
  await cats(host);
  await mkLoad(host);
}

/** 分类 chips */
export async function cats(host: HubHost): Promise<void> {
  const r = await loadCats(host.api(), _mk);
  const box = host.el('mkChips');
  if (!box) return;
  let h =
    '<button class="mk-chip' + (_mk.cat === 'all' ? ' on' : '') + '" data-c="all">全部' +
    (_mk.total ? ' (' + _mk.total + ')' : '') + '</button>';
  _mk.cats.forEach(function (c: Any) {
    h +=
      '<button class="mk-chip' + (_mk.cat === c.id ? ' on' : '') + '" data-c="' + host.esc(c.id) + '">' +
      host.esc(c.zh || c.id) + (c.count ? ' (' + c.count + ')' : '') + '</button>';
  });
  box.innerHTML = h;
  box.querySelectorAll('.mk-chip').forEach(function (b: Any) {
    b.onclick = function () {
      _mk.cat = b.dataset.c;
      _mk.page = 0;
      void cats(host);
      void mkLoad(host);
    };
  });
  void r;
}

/** 一页结果 */
export async function mkLoad(host: HubHost): Promise<void> {
  const grid = host.el('mkGrid');
  if (!grid) return;
  if (_mk.page === 0) grid.innerHTML = '<div class="pg-note">正在读取插件目录…</div>';
  const r = await search(host.api(), _mk);
  if (!r.ok) {
    grid.innerHTML = '<div class="pg-note">目录读不到：' + host.esc(r.error || '联网失败') + '</div>';
    return;
  }
  if (_mk.page === 0) grid.innerHTML = '';
  r.rows.forEach(function (p: Any) {
    grid.appendChild(card(p, host));
  });
  if (!grid.children.length) grid.innerHTML = '<div class="pg-note">没找到匹配的插件。</div>';
  const more = host.el('mkMore');
  if (more) {
    const shown = grid.querySelectorAll('.mk-card').length;
    more.innerHTML =
      shown < _mk.total && shown > 0
        ? '<button class="hub-btn" onclick="mkMore()">加载更多（' + shown + '/' + _mk.total + '）</button>'
        : shown
          ? '<span style="font-size:11px;color:#5f6e82">已显示全部 ' + shown + ' 个</span>'
          : '';
  }
}

/** 市场卡片 */
export function card(p: Any, host: HubHost): HTMLElement {
  stats.cards++;
  const c = document.createElement('div');
  c.className = 'mk-card';
  const nm = p.name || p.npm || '未命名';
  const meta = [p.owner, p.version ? 'v' + p.version : '', p.stars ? '★ ' + p.stars : '']
    .filter(Boolean)
    .join(' · ');
  c.innerHTML =
    '<div class="mk-top"><div class="hub-tile">🧩</div>' +
    '<div style="min-width:0"><div class="mk-name">' + host.esc(nm) + '</div>' +
    '<div class="mk-meta">' + host.esc(meta) + '</div></div></div>' +
    '<div class="mk-desc">' + host.esc(p.desc || '（这个插件没写描述）') + '</div>' +
    '<div class="mk-foot"><span class="mk-tag">' + host.esc(catZh(_mk.cats, p.category)) + '</span>' +
    (p.installed ? '<span class="mk-tag" style="color:#3fb950;border-color:rgba(63,185,80,.42)">已安装</span>' : '') +
    '</div>';
  const btn = document.createElement('button');
  btn.className = 'mk-install' + (p.installed ? ' done' : '');
  btn.textContent = p.installed ? '已安装' : '安装';
  if (!p.installed)
    btn.onclick = function () {
      void mkInstall(p, btn, host);
    };
  const foot = c.querySelector('.mk-foot');
  if (foot) foot.appendChild(btn);
  return c;
}

/** 翻下一页 */
export function mkMore(host: HubHost): void {
  next(_mk);
  void mkLoad(host);
}

export async function mkInstall(p: Any, btn: HTMLButtonElement, host: HubHost): Promise<void> {
  const spec = p.npm || p.name;
  if (!spec) return;
  const old = btn.textContent;
  btn.textContent = '安装中…';
  btn.disabled = true;
  const r = await mktInstall(host.api(), spec);
  btn.disabled = false;
  if (r.ok) {
    btn.textContent = '已安装';
    btn.classList.add('done');
    p.installed = true;
    // 后端装完会顺手重启兼容宿主：这样「装完就能用」，不用人去按重启
    const res = r.res || {};
    const tail = res.host_restarted
      ? '，宿主已自动重启（' + (res.host_loaded_count || 0) + ' 个插件在线）'
      : res.need_restart
        ? '，重启宿主后生效'
        : '';
    host.toast('已安装 ' + spec + tail);
    const errN = Object.keys(res.host_errors || {}).length;
    if (errN) host.toast('宿主里有 ' + errN + ' 个插件报错，去「插件管理」看详情');
    try {
      host.reloadInstalled();
    } catch (e) {
      /* 刷新失败不影响安装结果 */
    }
  } else {
    btn.textContent = old;
    host.toast('装不上：' + (r.error || '未知错误'));
  }
}

/** 市场插件（DSH 包）的统一详情页 HTML；按钮事件由 legacy 绑 */
export function mktPageHtml(p: Any, esc: (s: string) => string): string {
  const present = p.present !== false,
    on = !!p.enabled,
    ok = !!p.ok;
  const green = 'color:#3fb950;border-color:rgba(63,185,80,.42)';
  const red = 'color:#f85149;border-color:rgba(248,81,73,.42)';
  function chip(t: string, c?: string) {
    return '<span class="hx-v"' + (c ? ' style="' + c + '"' : '') + '>' + esc(t) + '</span>';
  }
  let h =
    '<div class="pg-card"><div class="pg-h"><span>状态</span>' +
    chip(on ? '已启用' : '未启用', on ? green : '') +
    (!present ? chip('包目录缺失', red) : chip(ok ? '已加载' : '未加载', ok ? green : red)) +
    '</div><div class="pg-row" style="flex-direction:column;align-items:flex-start;gap:7px;margin-top:8px">';
  h += '<div class="pg-note">包名 <b>' + esc(p.pkg || p.name || '') + '</b> · 版本 v' + esc(p.version || '?') + '</div>';
  if (p.desc) h += '<div class="pg-note">' + esc(p.desc) + '</div>';
  if (p.note) h += '<div class="pg-note"' + (ok ? '' : ' style="color:#f85149"') + '>' + esc(p.note) + '</div>';
  h += '</div><div class="pg-row" style="gap:8px;margin-top:12px;flex-wrap:wrap">';
  h += '<button class="opt" id="mktSwBtn" style="padding:4px 12px">' + (on ? '停用' : '启用') + '</button>';
  h += '<button class="opt" id="mktRepairBtn" style="padding:4px 12px">重新安装</button>';
  h += '<button class="opt" id="mktOpenBtn" style="padding:4px 12px">在 DSH 模式里看</button>';
  h += '</div></div>';
  h +=
    '<div class="pg-card" style="margin-top:12px"><div class="pg-h"><span>它做什么</span></div>' +
    '<div class="pg-note">这类插件是装进 node_modules、由 DSH 宿主统一加载的，给「DSH 模式」里的模型循环用。' +
    '开关改完要重启宿主才真正生效，所以这里的启用按钮会顺手重启一次。</div>' +
    '<div class="pg-note">' +
    (present ? '包目录在，没加载起来多半是入口写错或依赖缺失，重装能覆盖。' : '这条记录还在，但包目录已经没了（被清理或当初装失败）。点「重新安装」会从市场重新拉一份。') +
    '</div></div>';
  return h;
}

/** 重装一个市场插件 */
export async function repair(host: HubHost, pkg: string): Promise<void> {
  if (!pkg) return;
  stats.repairs++;
  host.toast('正在重新安装 ' + pkg + '，拉依赖可能要一两分钟…');
  const r = await host.call('market_install', pkg);
  if (r && r.ok) {
    host.toast('装好了');
    await load('dsh:' + pkg, host);
  } else host.toast('重装失败：' + ((r && (r.error || r.__err)) || '去插件市场页看日志'));
}

/** 回到市场页第一页（legacy 的 hubRefresh 用） */
export function resetMarket(): void {
  _mk.page = 0;
}

export function marketState(): MkState {
  return _mk;
}

// ---------- hubShow 的视图判定（纯逻辑；DOM 落地仍留在 legacy） ----------
// 左栏点一下要显示什么：列表三页 / 市场插件详情 / 没界面的占位 / 插件自己的页面。
// 判定与文案全在这里，legacy 只负责把结果贴到 DOM 上，避免两份文案各写一遍。

export type HubShowPlan =
  | { kind: 'list'; tab: 'installed' | 'market' | 'models'; name: string; sub: string }
  | { kind: 'dsh'; pid: string; icon: string; name: string; sub: string }
  | { kind: 'noView'; pid: string; icon: string; name: string; sub: string; note: string }
  | { kind: 'plugin'; pid: string; icon: string; name: string; sub: string; afterBili: boolean };

export const LIST_META: Record<string, { name: string; sub: string }> = {
  installed: { name: '插件', sub: '安装、启用和配置插件' },
  models: { name: '模型', sub: '自动检测：装了什么、能干什么、多大窗口' },
  market: { name: '插件市场', sub: '发现社区为 DeepSeek Harness 开发的插件' }
};

export const SHOW_TEXT = {
  noViewIcon: '🧩',
  noViewSub: '这个插件还没做专属页面',
  noViewNote: '这个插件暂时没有界面。',
  dshIcon: '🐋',
  pluginIcon: '🧩'
};

export function showPlan(
  x: string,
  opts: {
    hasView: boolean;
    viewIcon?: string;
    viewName?: string;
    viewSub?: string;
    /** dsh:xxx 时从 _HUBLIST 里找到的那一行，找不到就是 {} */
    marketRow?: Any;
  }
): HubShowPlan | null {
  if (!x) return null;
  if (x === 'installed' || x === 'market' || x === 'models') {
    const m = LIST_META[x];
    return { kind: 'list', tab: x, name: m.name, sub: m.sub };
  }
  if (!opts.hasView) {
    if (String(x).indexOf('dsh:') === 0) {
      const p = opts.marketRow || {};
      return {
        kind: 'dsh',
        pid: x,
        icon: p.icon || SHOW_TEXT.dshIcon,
        name: p.pkg || String(x).slice(4),
        sub: '市场插件 · v' + (p.version || '?')
      };
    }
    return {
      kind: 'noView',
      pid: x,
      icon: SHOW_TEXT.noViewIcon,
      name: x,
      sub: SHOW_TEXT.noViewSub,
      note: SHOW_TEXT.noViewNote
    };
  }
  return {
    kind: 'plugin',
    pid: x,
    icon: opts.viewIcon || SHOW_TEXT.pluginIcon,
    name: opts.viewName || x,
    sub: opts.viewSub || '',
    afterBili: x === 'bili_pond'
  };
}

export function install(): void {
  const w = window as unknown as Record<string, any>;
  w.__dfyHub = {
    load,
    installed,
    instRow,
    market,
    cats,
    mkLoad,
    card,
    mkMore,
    mkInstall,
    mktPageHtml,
    repair,
    showPlan,
    LIST_META,
    SHOW_TEXT,
    resetMarket,
    marketState,
    next,
    stats,
    marketStats: mktStats,
    legacyOn: () => {
      try {
        return w.__DFY_LEGACY_HUB === true || localStorage.getItem('dfy_hub_legacy') === '1';
      } catch {
        return w.__DFY_LEGACY_HUB === true;
      }
    }
  };
}