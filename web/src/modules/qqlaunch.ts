// QQ 一键启动 / 扫码状态机（第四十块）
// 搬迁范围：启动四步进度、日志尾、扫码面板该显示什么、状态行四段、上报自检、
// 机器人身份行、消息列表、以及各 confirm/toast 文案。
// pywebview 调用、DOM 读写、setInterval、_hubPid/_hubOpen 判断、QQ_NOPOST 计数全留 legacy。

export const stats = { steps: 0, plans: 0, msgs: 0 };

/** 启动四步（顺序与原文一致） */
export const STAGES = ['关闭旧 QQ', '注入 NapCat', '等待 OneBot', '启动桥接'];

/**
 * 启动四步进度条。
 * 老代码用二选一的 if 链算每个图标，这里照抄：完成态全绿、失败只标当前那一步、已过的绿、当前转圈。
 */
export function stepsHtml(st: any): string {
  stats.steps++;
  const cur = st.step || '';
  let idx = -1;
  for (let i = 0; i < STAGES.length; i++) if (cur === STAGES[i]) { idx = i; break; }
  const done = st.step === '完成';
  const failed = !!st.error || st.step === '未登录';
  let h = '';
  STAGES.forEach((name, i) => {
    let icon = '○';
    let col = 'var(--text2)';
    if (done) { icon = '✓'; col = '#5fbf7f'; }
    else if (failed && i === idx) { icon = '!'; col = '#e08080'; }
    else if (i < idx) { icon = '✓'; col = '#5fbf7f'; }
    else if (i === idx) { icon = '⏳'; col = 'var(--accent)'; }
    h += '<div style="display:flex;gap:8px;align-items:center;font-size:12px;color:' + col + ';padding:2px 0">'
      + '<span style="width:14px;text-align:center">' + icon + '</span><span>' + name + '</span></div>';
  });
  return h;
}

/** 进度条要不要显示：跑着 / 跑完 / 已登录 */
export function stepsShown(st: any): string {
  return st.running || st.finished || st.logged_in ? stepsHtml(st) : '';
}

/** 启动提示行：跑了多久 + 出红字的条件 */
export function tickMsg(st: any): { text: string; bad: boolean } {
  let t = st.msg || '';
  if (st.running) t += '（已 ' + (st.elapsed || 0) + ' 秒）';
  return {
    text: t || '未启动。点上面按钮开始。',
    bad: !!(st.error || st.account_wrong),
  };
}

/** 启动按钮的三态 */
export function goState(st: any): { disabled: boolean; text: string } {
  return {
    disabled: !!st.running,
    text: st.running ? '启动中…' : st.logged_in ? '🔁 重新登录机器人' : '🚀 启动 QQ 并登录',
  };
}

export const BUSY = { disabled: true, text: '启动中…' };
export const IDLE = { disabled: false, text: '🚀 启动 QQ 并登录' };
export const PREP = '正在准备…';

/** 日志尾 8 条，err 红 / warn 黄 */
export function logHtml(st: any, esc: (s: any) => string): string {
  const lg = (st.log || []).slice(-8);
  return lg
    .map((x: any) => {
      const col = x.lv === 'err' ? 'color:#e08080' : x.lv === 'warn' ? 'color:#e0b060' : '';
      return '<div style="' + col + '">' + esc(x.t) + ' ' + esc(x.m) + '</div>';
    })
    .join('');
}

/**
 * 要不要截图扫码面板。
 * 只有「这是我们拉起来的机器人实例」（有 bot_pids 或 need_qr）才截——绝不截用户自己在用的 QQ。
 */
export function shotPlan(st: any): { scan: boolean; stop: boolean } {
  const botKnown = !!(st.bot_pids && st.bot_pids.length) || !!st.need_qr;
  const scan = botKnown && !st.logged_in;
  return { scan, stop: !scan && !!st.logged_in };
}

/** 桥接状态四段 */
export function statusLine(st: any): string {
  const login = st.login || {};
  return [
    st.qq_running
      ? '<span style="color:#5fbf7f">✅ QQ 客户端在跑</span>'
      : '<span style="color:#e08080">⭕ QQ 客户端没开</span>',
    st.onebot_api
      ? '<span style="color:#5fbf7f">✅ OneBot 已连通</span>'
      : '<span style="color:#e08080">⭕ OneBot 未连通</span>',
    login.user_id
      ? '<span style="color:#5fbf7f">✅ 已登录 ' + (login.nickname || '') + '(' + login.user_id + ')</span>'
      : '<span style="color:#e08080">⭕ 未登录</span>',
    st.online
      ? '<span style="color:#5fbf7f">✅ 桥接在跑</span>'
      : '<span style="color:#e08080">⭕ 桥接没起</span>',
  ].join(' · ');
}

/** 四段 + 第二行的细项（表情包 / 待处理 / 内嵌 / 进程数 / 语音） */
export function statusHtml(st: any): string {
  const sub =
    '表情包 ' + (st.sticker_count || 0) + ' 张 · 待处理 ' + (st.pending || 0) +
    (st.embedded ? ' · 内嵌运行' : '') +
    (st.qq_count > 1 ? ' · 机器上一共 ' + st.qq_count + ' 个 QQ 进程（其中 1 个是机器人）' : '') +
    ' · ' +
    (st.voice_enabled
      ? '🔊 语音 ' +
        String(st.voice_name || '').replace('zh-CN-', '').replace('Neural', '') +
        '（已说 ' + (st.voice_said || 0) + ' 句）'
      : '🔇 语音关');
  return statusLine(st) + '<br><span style="opacity:.75">' + sub + '</span>';
}

export function voiceStat(st: any): string {
  return st.voice_enabled ? '已说 ' + (st.voice_said || 0) + ' 句' : '未开启';
}

/**
 * 上报链路自检。
 * 老代码的关键防御：桥接每次重启 post_count 归零，所以必须「本次已运行 ≥60 秒」才允许判定，
 * 没有 running_since 字段的老版本（upSec<0）直接放行。
 */
export function noPostPlan(st: any, nowMs: number, cur: number): {
  upSec: number; noPost: boolean; next: number; show: boolean; msg: string;
} {
  const upSec =
    typeof st.running_since === 'number' && st.running_since > 0
      ? Math.floor(nowMs / 1000) - st.running_since
      : -1;
  const graceOk = upSec < 0 || upSec >= 60;
  const noPost =
    typeof st.post_count === 'number' && st.post_count === 0 && !!st.onebot_api && graceOk && !!st.online;
  const next = noPost ? cur + 1 : 0;
  return { upSec, noPost, next, show: next >= 3, msg: reportMsg(upSec) };
}

export function reportMsg(upSec: number): string {
  return (
    '机器人已登录、OneBot 也通，但本次桥接启动后（已跑 ' +
    Math.floor((upSec < 0 ? 0 : upSec) / 60) +
    ' 分钟）一直没收到 NapCat 的事件上报。' +
    '先直接在 QQ 里发一条消息试试：能收到并回复就是这个自检在误报（桥接重启后计数会归零，属正常）。' +
    '真收不到再点「修复上报配置」→「重启 QQ 并登录」。'
  );
}

/** 机器人身份行：靠 OneBot 返回的登录信息，不是靠猜窗口 */
export function whoPlan(login: any): { show: boolean; uin: string; avatar: string; who: string; sub: string } {
  const l = login || {};
  const u = String(l.user_id || '');
  return {
    show: !!l.user_id,
    uin: u,
    avatar: 'https://q1.qlogo.cn/g?b=sdk&nk=' + encodeURIComponent(u) + '&s=100',
    who: (l.nickname || '（无昵称）') + '（' + u + '）',
    sub: '这是真正在跑机器人的那个号',
  };
}

function escM(s: any): string {
  return String(s || '').replace(/[&<>]/g, (c: string) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' } as any)[c]);
}

/** 消息列表：空态文案 + 签名（用来避免每 4 秒重绘） */
export function msgsPlan(st: any): { empty: boolean; sig: string; html: string } {
  stats.msgs++;
  const list = (st.recent || []).slice(-30);
  if (!list.length) {
    return { empty: true, sig: '', html: '<div class="pg-note">还没有消息，给机器人发一句试试。</div>' };
  }
  const sig = list.map((m: any) => m.t + m.dir + m.text).join('|');
  const html = list
    .map(
      (m: any) =>
        '<div style="padding:5px 0;border-bottom:1px solid var(--border)">' +
        '<span style="color:var(--text2);font-size:11px">' +
        escM(m.t) + ' ' + (m.dir === 'out' ? '↗' : '↙') + ' ' + escM(m.who) +
        '</span><div>' + escM(m.text) + (m.sticker ? ' <b>🖼' + escM(m.sticker) + '</b>' : '') + '</div></div>',
    )
    .join('');
  return { empty: false, sig, html };
}

/**
 * 扫码面板该显示什么。
 * doReveal 只在「首次进页面」或「手动刷新」时为真，避免每 2.5 秒抢一次焦点。
 */
export function scanPlan(r: any, doReveal: boolean): {
  stop: boolean;
  boxShow: boolean;
  hasQr: boolean;
  title: string;
  note: string;
  emptyText: string;
  autoLaunch: boolean;
  reveal: boolean;
} {
  stats.plans++;
  const logged = !!(r && r.ok && r.logged_in);
  const hasQr = !!(r && r.qr);
  return {
    reveal: doReveal,
    stop: logged,
    boxShow: !logged,
    hasQr,
    title: hasQr ? '手机 QQ 扫码登录机器人' : '需要登录机器人 QQ',
    note: hasQr
      ? (r.note || '') + (r.running ? '（正在拉起）' : '')
      : r && r.running ? '正在拉起 QQ…' : '',
    emptyText:
      ((r && (r.note || r.error)) || '机器人 QQ 的登录窗还没出来') +
      '　如果一直不出来，点「🚀 拉起 QQ 并登录」，还不行就用「重启 QQ 并登录（关全部）」',
    autoLaunch: !!(doReveal && r && r.ok && r.need_start && !r.qq_running),
  };
}

/** 启动失败文案（有 error 字段 / 抛异常两种入口） */
export function launchFail(r: any): string {
  return '启动失败：' + ((r && r.error) || '未知');
}
export function launchErr(m: any): string {
  return '启动失败：' + m;
}

/** 机器上还开着用户的 QQ：注入不进去，先问一句 */
export function needConfirm(count: any): string {
  return (
    '机器人要独占 QQ 客户端才能注入 NapCat。\n\n现在开着 QQ（约 ' +
    count +
    ' 个窗口），会被一起关掉——你自己的号也会下线，登录好之后可以再开回来。\n\n继续？'
  );
}

export const CANCEL = '已取消。你自己的 QQ 没动。';
export const FORCE_ASK =
  '会关掉现在开着的所有 QQ（包括你自己在用的号），然后重新注入机器人。\n\n登录好之后你可以再把 QQ 开回来。确定？';
export const KILL_ASK = '关掉机器人那个 QQ？你自己登着的 QQ 不会被关。';
export const BRING_FAIL = '没找到 QQ 窗口，先点「启动 QQ 并登录」';
export const SCAN_BRING_FAIL = '机器人 QQ 登录窗还没出来，先点「拉起 QQ 并登录」';

/** 修复上报配置的回显 */
export function fixReportMsg(r: any): string {
  return r && r.ok ? r.hint || '已检查完毕' : '修复失败：' + ((r && r.error) || '未知');
}

export function sendFail(r: any): string {
  return '发送失败：' + ((r && r.error) || '未启动');
}

export function legacyOn(): boolean {
  const w = window as unknown as Record<string, unknown>;
  return !!(w.__DFY_LEGACY_QQLAUNCH || w.dfy_qqlaunch_legacy);
}

export function install() {
  (window as any).__dfyQQLaunch = {
    STAGES,
    stepsHtml,
    stepsShown,
    tickMsg,
    goState,
    BUSY,
    IDLE,
    PREP,
    logHtml,
    shotPlan,
    statusLine,
    statusHtml,
    voiceStat,
    noPostPlan,
    reportMsg,
    whoPlan,
    msgsPlan,
    scanPlan,
    launchFail,
    launchErr,
    needConfirm,
    CANCEL,
    FORCE_ASK,
    KILL_ASK,
    BRING_FAIL,
    SCAN_BRING_FAIL,
    fixReportMsg,
    sendFail,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}