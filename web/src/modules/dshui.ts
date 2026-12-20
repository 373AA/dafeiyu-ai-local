// DSH 原生界面（第 121 块：从 legacy-app.js 搬出来）
//
// 不是仿的壳：iframe 里跑的是 DSH 自己的 Web 前端（dfyweb profile），与宿主共用同一个 DSH home
// 和同一份 node_modules，里面装/卸的插件宿主重启后看到的是同一批。
// 性能约束：按需启动、关闭即释放，绝不留常驻 node 进程——由后端 dsh_ui_open / dsh_ui_close 保证。
//
// 这段原来只有 DOM 构建与 iframe 管理，没有任何业务判断，所以能整段搬；
// 外部只依赖两个接口和 localStorage 的一个偏好键。

export const stats = { opens: 0, fails: 0, closes: 0 };

let busy = false;
let url = '';
let failCount = 0;
let bootDoneTimer: any = null;

function api(): any {
  return (window as any).pywebview?.api || {};
}

/** 跟 legacy 的 pgCall 同口径：接口不在 / 抛异常都折成 {__err}，不往上抛 */
async function call(name: string): Promise<any> {
  const a = api();
  const f = a[name];
  if (typeof f !== 'function') return { __err: '接口不在：' + name + '（插件没加载？）' };
  try {
    return await f.call(a);
  } catch (e: any) {
    return { __err: String((e && e.message) || e) };
  }
}

function byId(id: string): HTMLElement | null {
  return document.getElementById(id);
}

/** 入口偏好：默认开机就进官方 DSH 前端（1:1 原生）；关掉过一次就记住 */
export function wantAuto(): boolean {
  try {
    return localStorage.getItem('dfy_dsh_entry') !== '0';
  } catch (e) {
    return true;
  }
}

export function setAuto(on: boolean): void {
  try {
    localStorage.setItem('dfy_dsh_entry', on ? '1' : '0');
  } catch (e) {}
}

function ensureSkin(): void {
  if (byId('dshUiSkin')) return;
  const st = document.createElement('style');
  st.id = 'dshUiSkin';
  st.textContent =
    '@keyframes dshSpin{to{transform:rotate(360deg)}}' +
    '#dshUiFloat button{height:32px;padding:0 14px;border-radius:9px;border:1px solid #262b36;' +
    'background:rgba(18,21,29,.86);color:#cdd3e0;font-size:13px;line-height:1;cursor:pointer;' +
    'backdrop-filter:blur(6px);transition:background .18s,color .18s}' +
    '#dshUiFloat button:hover{background:#20252f;color:#fff}';
  document.head.appendChild(st);
}

function build(): HTMLElement {
  const exist = byId('dshUiOverlay');
  if (exist) return exist;
  ensureSkin();
  const ov = document.createElement('div');
  ov.id = 'dshUiOverlay';
  ov.style.cssText = 'position:fixed;inset:0;z-index:99999;background:#0b0d12;display:none';
  ov.innerHTML =
    '<div id="dshUiBoot" style="position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:14px;background:#0b0d12;color:#e8eaed;z-index:2">' +
    '<div style="width:26px;height:26px;border-radius:50%;border:2px solid #232734;border-top-color:#7aa2ff;animation:dshSpin .9s linear infinite"></div>' +
    '<div id="dshUiBootMsg" style="color:#9aa3b6;font-size:13px">正在启动大肥鱼内置 DSH…</div>' +
    '</div>' +
    '<iframe id="dshUiFrame" style="position:absolute;inset:0;width:100%;height:100%;border:0;background:#0b0d12"></iframe>' +
    '<div id="dshUiFloat" style="position:fixed;right:16px;top:12px;z-index:3;display:flex;gap:8px">' +
    '<button id="dshUiStopBtn" title="结束 DSH 进程（大肥鱼照常用）">停掉 DSH 服务</button>' +
    '<button id="dshUiX" title="只断开界面，DSH 继续在后台跑">← 回到大肥鱼</button>' +
    '</div>';
  document.body.appendChild(ov);
  const x = ov.querySelector('#dshUiX');
  if (x) x.addEventListener('click', function () { close(true); });
  const sb = ov.querySelector('#dshUiStopBtn');
  if (sb) sb.addEventListener('click', function () { void stop(); });
  const f = ov.querySelector('#dshUiFrame');
  // 首帧到达就撤掉骨架，避免一直顶着转圈
  if (f) f.addEventListener('load', function () { bootDone(); });
  return ov;
}

function bootMsg(t: string): void {
  const m = byId('dshUiBootMsg');
  if (m) m.textContent = t;
}

function bootDone(): void {
  const b = byId('dshUiBoot');
  if (b) b.style.display = 'none';
  if (bootDoneTimer) {
    clearTimeout(bootDoneTimer);
    bootDoneTimer = null;
  }
}

export async function open(): Promise<void> {
  if (busy) return;
  busy = true;
  stats.opens++;
  try {
    const ov = build();
    ov.style.display = 'block';
    const boot = byId('dshUiBoot');
    if (boot) boot.style.display = 'flex';
    bootMsg('正在启动大肥鱼内置 DSH…');
    const r = await call('dsh_ui_open');
    if (!r || !r.ok || !r.url) {
      failCount++;
      stats.fails++;
      bootMsg('启动失败：' + ((r && (r.error || r.__err)) || '未知原因') + '　（3 秒后回大肥鱼）');
      setTimeout(function () { close(false); }, 3000);
      return;
    }
    failCount = 0;
    url = r.url;
    // 接上已有的 DSH 比拉起快得多，文案上要让人看得出是"接入"还是"新起"
    bootMsg(r.mode === 'attach'
      ? '已接入 DSH 原版，正在加载界面…'
      : 'DSH 已起来，正在加载界面…');
    const f = byId('dshUiFrame') as HTMLIFrameElement | null;
    if (f) f.src = r.url;
    // 兜底：60 秒还没 load 事件也撤骨架（首次启动 node 拉起 + 前端首屏要十几秒）
    if (bootDoneTimer) clearTimeout(bootDoneTimer);
    bootDoneTimer = setTimeout(bootDone, 60000);
  } catch (e: any) {
    bootMsg('打开失败：' + e);
    setTimeout(function () { close(false); }, 3000);
  } finally {
    busy = false;
  }
}

/** 真把 DSH 服务停掉：只在用户主动点「停掉 DSH 服务」时才走这里 */
export async function stop(): Promise<void> {
  const btn = byId('dshUiStopBtn') as HTMLButtonElement | null;
  const old = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '正在停止…'; }
  const r = await call('dsh_ui_stop');
  if (btn) { btn.disabled = false; btn.textContent = old || '停掉 DSH 服务'; }
  close(false);
  const w = window as any;
  const msg = (r && r.ok && r.stopped === false && r.running)
    ? 'DSH 进程没停掉（端口仍被占用）'
    : 'DSH 服务已停止';
  try {
    if (typeof w.dfyToast === 'function') w.dfyToast(msg);
    else console.log('[dshui]', msg);
  } catch (e) {}
}

/** 已取消开机直进：保留这个名字，避免外部引用报错 */
export function boot(): void {
  /* no-op：不再自动进入 */
}

export function external(): void {
  // 有些签名/下载在 iframe 里会被拦，留一个「独立窗口」入口走系统默认浏览器
  const w = window as any;
  try {
    if (w.pywebview?.api?.open_external_url) w.pywebview.api.open_external_url(url);
    else window.open(url, '_blank');
  } catch (e) {
    try {
      window.open(url, '_blank');
    } catch (e2) {}
  }
}

export function close(remember?: boolean): void {
  const ov = byId('dshUiOverlay');
  if (ov) {
    const f = ov.querySelector('#dshUiFrame') as HTMLIFrameElement | null;
    if (f) f.src = 'about:blank';
    ov.style.display = 'none';
  }
  stats.closes++;
  url = '';
  // 用户主动关掉 = 不想每次开机都进原生界面，记下来；启动失败自动关的不记
  if (remember === true) setAuto(false);
  try {
    void call('dsh_ui_close');
  } catch (e) {}
}

export function install(): void {
  const w = window as any;
  w.dshUiOpen = open;
  w.dshUiClose = close;
  w.dshUiStop = stop;
  w.dshUiExternal = external;
  w.dshUiBoot = boot;
  w.dshUiWantAuto = wantAuto;
  w.dshUiSetAuto = setAuto;
  w.__dfyDshUi = {
    open,
    close,
    stop,
    external,
    boot,
    wantAuto,
    setAuto,
    stats,
    version: '0.2.0',
  };
}