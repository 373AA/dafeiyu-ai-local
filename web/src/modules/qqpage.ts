// QQ 对话页运行层（第 120 块：扫码面板 + 进度轮询从 legacy 搬过来）
//
// 分工：判定与文案全在 qqlaunch.ts（stepsHtml / scanPlan / statusHtml / msgsPlan …）；
// 这里只负责「调 pywebview.api + 写 DOM + 管定时器」，一行逻辑都不重复实现。
//
// 宿主依赖（全部运行时现取，避免加载顺序问题）：
//   window.__dfyHubState { pid(), open() }   由 legacy-app.js 在 _hubPid/_hubOpen 声明处挂出
//   window.pgEsc / window.pgToast / window.hubQQLaunch   都是 legacy 的全局函数
//
// 回退：函数名全部原样挂回 window（hubQQScan / hubQQTick / hubQQRefresh …），
// onclick 里那些调用不用改。

import * as Q from './qqlaunch';

export const stats = { scans: 0, ticks: 0, refreshes: 0, sends: 0, fixes: 0 };

type Host = {
  hubPid: () => string;
  hubOpen: () => boolean;
  esc: (s: any) => string;
  toast: (m: string) => void;
  launch: () => void;
};

let override: Host | null = null;

export function setHost(h: Host): void {
  override = h;
}

function host(): Host {
  if (override) return override;
  const w = window as any;
  const S = w.__dfyHubState || {};
  return {
    hubPid: () => (typeof S.pid === 'function' ? S.pid() : ''),
    hubOpen: () => !!(typeof S.open === 'function' && S.open()),
    esc: (s: any) => (typeof w.pgEsc === 'function' ? w.pgEsc(s) : String(s == null ? '' : s)),
    toast: (m: string) => {
      try {
        if (typeof w.pgToast === 'function') w.pgToast(m);
      } catch (e) {}
    },
    launch: () => {
      try {
        if (typeof w.hubQQLaunch === 'function') w.hubQQLaunch();
      } catch (e) {}
    },
  };
}

function api(): any {
  return (window as any).pywebview?.api || {};
}

function byId(id: string): HTMLElement | null {
  return document.getElementById(id);
}

// ---- 扫码面板 ----
let scanTimer: any = null;
let scanBusy = false;
let scanRevealed = false;

export function scanStop(): void {
  if (scanTimer) {
    clearInterval(scanTimer);
    scanTimer = null;
  }
}

export function scanReset(): void {
  scanStop();
  scanRevealed = false;
}

/** 进页面先扫一次，然后每 2.5 秒自己刷；人离开 QQ 页就停（不然会一直截窗口） */
export function scanStart(): void {
  void scan(true, true);
  if (scanTimer) return;
  scanTimer = setInterval(function () {
    const h = host();
    if (h.hubPid() !== 'qq_chat' || !h.hubOpen() || !byId('qqHubScan')) {
      scanStop();
      return;
    }
    void scan();
  }, 2500);
}

export async function scanBring(): Promise<void> {
  let r: any = null;
  try {
    r = await api().qq_bring();
  } catch (e) {}
  if (!(r && r.ok)) host().toast(Q.SCAN_BRING_FAIL);
  void scan(true, true, true);
}

/**
 * 扫一次二维码。
 * forceReveal / 第一次进页面时才把登录窗拽到前台，别每 2.5 秒抢一次焦点。
 */
export async function scan(force?: boolean, reveal?: boolean, forceReveal?: boolean): Promise<void> {
  void force;
  if (scanBusy) return;
  const box = byId('qqHubScan');
  if (!box) return;
  scanBusy = true;
  const doReveal = !!forceReveal || (!!reveal && !scanRevealed);
  let r: any = null;
  try {
    r = await api().qq_scan_view(doReveal);
  } catch (e) {
    r = null;
  }
  if (doReveal) scanRevealed = true;
  stats.scans++;

  const p = Q.scanPlan(r, doReveal);
  // 已经登上去了：面板收起来，轮询停掉
  if (p.stop) {
    box.style.display = 'none';
    scanBusy = false;
    scanStop();
    return;
  }
  box.style.display = '';

  const img = byId('qqHubQr') as HTMLImageElement | null;
  const qrBox = byId('qqScanQrBox');
  const empty = byId('qqScanEmpty');
  const note = byId('qqScanNote');
  const title = byId('qqScanTitle');

  if (p.hasQr && img && qrBox) {
    qrBox.style.display = '';
    if (empty) empty.style.display = 'none';
    img.src = (r && r.qr) || '';
    if (title) title.textContent = p.title;
    if (note) note.textContent = p.note;
  } else {
    if (qrBox) qrBox.style.display = 'none';
    if (empty) {
      empty.style.display = '';
      empty.textContent = p.emptyText;
    }
    if (title) title.textContent = p.title;
    if (note) note.textContent = p.note;
    // 机器上一个 QQ 都没有：顺手把机器人 QQ 拉起来，省一次点击
    if (p.autoLaunch) host().launch();
  }
  scanBusy = false;
}

// ---- 进度轮询 / 状态刷新 ----
let noPost = 0;

/** 每 1.5 秒：启动进度四步 + 日志尾 + 该不该截图 */
export async function tick(force?: boolean): Promise<void> {
  void force;
  if (document.hidden) return;
  let st: any = null;
  try {
    st = await api().qq_launch_state();
  } catch (e) {}
  stats.ticks++;

  if (st) {
    const msg = byId('qqHubLaunchMsg');
    const go = byId('qqHubGo') as HTMLButtonElement | null;
    const forceBtn = byId('qqHubForce');
    if (msg) {
      const t = Q.tickMsg(st);
      msg.textContent = t.text;
      msg.style.color = t.bad ? '#e08080' : '';
    }
    if (go) {
      const g = Q.goState(st);
      go.disabled = g.disabled;
      go.textContent = g.text;
    }
    // 兜底手段常驻：窗口一直不出来时还能「重启 QQ 并登录（关全部）」
    if (forceBtn) forceBtn.style.display = '';
    const sbox = byId('qqHubSteps');
    if (sbox) sbox.innerHTML = Q.stepsShown(st);
    const lbox = byId('qqHubLog');
    if (lbox) lbox.innerHTML = Q.logHtml(st, host().esc);
    // 只有确认了「这是我们拉起来的机器人实例」才截图——绝不截你自己在用的 QQ
    const sp = Q.shotPlan(st);
    if (sp.scan) void scan();
    else if (sp.stop) scanStop();
  }
  await refresh();
}

/** 每 4 秒：桥接四段状态 + 上报自检 + 机器人身份 + 消息列表 */
export async function refresh(): Promise<void> {
  if (document.hidden) return;
  let st: any = null;
  try {
    st = await api().qq_status();
  } catch (e) {}
  const sd = byId('qqHubStatus');
  if (!sd) return;
  if (!st || !st.ok) {
    sd.textContent = '状态读取失败';
    return;
  }
  stats.refreshes++;
  sd.innerHTML = Q.statusHtml(st);
  const vs = byId('qqVoiceStat');
  if (vs) vs.textContent = Q.voiceStat(st);

  // 上报链路自检：在线但从来没收到过 NapCat 的上报 = 消息会「发过去没人回」
  const rp = byId('qqHubReport');
  if (rp) {
    const p = Q.noPostPlan(st, Date.now(), noPost);
    noPost = p.next;
    if (p.show) {
      rp.style.display = 'block';
      const m = byId('qqHubReportMsg');
      if (m) m.textContent = p.msg;
    } else {
      rp.style.display = 'none';
    }
  }

  // 机器人号身份（头像 + 昵称 + QQ号）——靠 OneBot 返回的登录信息，不是靠猜窗口
  const row = byId('qqHubWhoRow');
  const av = byId('qqHubAvatar') as HTMLImageElement | null;
  const who = byId('qqHubWho');
  const sub = byId('qqHubWhoSub');
  if (row && av && who) {
    const w = Q.whoPlan(st.login);
    if (w.show) {
      row.style.display = 'flex';
      if (av.dataset.uin !== w.uin) {
        av.dataset.uin = w.uin;
        av.src = w.avatar;
      }
      who.textContent = w.who;
      if (sub) sub.textContent = w.sub;
    } else {
      row.style.display = 'none';
    }
  }

  const box = byId('qqHubMsgs');
  if (!box) return;
  const mp = Q.msgsPlan(st);
  if (mp.empty) {
    box.innerHTML = mp.html;
    return;
  }
  if (box.dataset.sig === mp.sig) return;
  box.dataset.sig = mp.sig;
  box.innerHTML = mp.html;
  box.scrollTop = box.scrollHeight;
}

export async function fixReport(): Promise<void> {
  let r: any = null;
  try {
    r = await api().qq_fix_report();
  } catch (e: any) {
    r = { ok: false, error: e && e.message };
  }
  stats.fixes++;
  const el = byId('qqHubReportMsg');
  if (el) el.textContent = Q.fixReportMsg(r);
  await refresh();
}

export async function send(): Promise<void> {
  const target = ((byId('qqHubTarget') as HTMLInputElement) || ({} as any)).value;
  const text = ((byId('qqHubText') as HTMLTextAreaElement) || ({} as any)).value;
  const sticker = ((byId('qqHubSticker') as HTMLInputElement) || ({} as any)).value;
  const kind = ((byId('qqHubKind') as HTMLSelectElement) || ({} as any)).value || 'private';
  if (!target || !text) {
    host().toast('填 QQ号和消息');
    return;
  }
  let r: any = null;
  try {
    r = await api().qq_send(target, text, kind, sticker || '');
  } catch (e) {}
  stats.sends++;
  if (r && r.ok) {
    const t = byId('qqHubText') as HTMLTextAreaElement | null;
    if (t) t.value = '';
    await refresh();
  } else {
    host().toast(Q.sendFail(r));
  }
}

// ---- 两个全局轮询（原来是 legacy 末尾的裸 setInterval）----
let tickTimer: any = null;
let refreshTimer: any = null;

function startTimers(): void {
  if (tickTimer) return;
  tickTimer = setInterval(function () {
    const h = host();
    if (h.hubOpen() && h.hubPid() === 'qq_chat') void tick(false);
  }, 1500);
  refreshTimer = setInterval(function () {
    const h = host();
    if (h.hubOpen() && h.hubPid() === 'qq_chat') void refresh();
  }, 4000);
}

/** main.ts 的 guard('qqpage') 调这个：挂全局名 + 起两个轮询 */
export function install(): void {
  expose();
  startTimers();
}

export function start(): void {
  install();
}

export function stop(): void {
  if (tickTimer) {
    clearInterval(tickTimer);
    tickTimer = null;
  }
  if (refreshTimer) {
    clearInterval(refreshTimer);
    refreshTimer = null;
  }
  scanStop();
}

/** 把函数名原样挂回 window：onclick="hubQQScan(true,true,true)" 这些老调用不用改 */
function expose(): void {
  const w = window as any;
  w.hubQQScan = scan;
  w.hubQQScanStart = scanStart;
  w.hubQQScanStop = scanStop;
  w.hubQQScanReset = scanReset;
  w.hubQQScanBring = scanBring;
  w.hubQQShot = function (f?: boolean) {
    return scan(f);
  };
  w.hubQQTick = tick;
  w.hubQQRefresh = refresh;
  w.hubQQFixReport = fixReport;
  w.hubQQSend = send;
  w.__dfyQQPage = {
    scan,
    scanStart,
    scanStop,
    scanReset,
    scanBring,
    tick,
    refresh,
    fixReport,
    send,
    start,
    stop,
    setHost,
    stats,
    version: '0.1.0',
  };
}