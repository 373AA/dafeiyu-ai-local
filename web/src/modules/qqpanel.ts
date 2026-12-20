// 主界面 QQ 检测框（第四十一块）
// 搬迁范围：面板开关取反、状态点/两行按钮文案、大脑模式、状态行两条分支、
// 二维码要不要截、配置勾选回填、消息流 HTML，以及登录/发送/重载的各条 alert 文案。
// pywebview 调用、setInterval、QQ_TIMER/QQ_LAST/QQ_CFG_LOADED/QQ_SHOT_* 全留 legacy。

export const stats = { rows: 0, msgs: 0 };

/** 面板开关：force 未传时取反 */
export function wantOn(force: any, isOn: boolean): boolean {
  return force === undefined ? !isOn : !!force;
}

export const DOT_OFF = 'qq-dot';
export function dotClass(on: boolean): string {
  return 'qq-dot' + (on ? ' on' : '');
}

export function startBtnText(on: boolean): string {
  return on ? '桥接已启动' : '启动服务';
}

/** 登录按钮两态：跑着优先 */
export function loginBtn(ls: any, logged: boolean): { disabled: boolean; text: string } {
  return {
    disabled: !!(ls && ls.running),
    text: ls && ls.running ? '登录中…' : logged ? '🔁 重新登录' : '🚀 一键登录 QQ',
  };
}

export function modeText(st: any): string {
  return (
    (st.brain_mode === 'desktop' ? '🧠 桌面大脑' : st.brain_mode || '独立大脑') +
    (st.embedded ? ' · 内嵌' : '')
  );
}

export function statusFail(st: any): string {
  return '状态读取失败：' + ((st && st.error) || '接口不可用');
}

/**
 * 状态行两条分支：
 * - 登录过程在跑（或刚报错）：❌/✅/⏳ + 阶段文案 + 已跑秒数
 * - 平时：✅/⚠ + 四段进度 + 表情包数 + 三个告警尾巴
 */
export function statusPlan(st: any, ls: any): { text: string; color: string } {
  stats.rows++;
  const login = st.login || {};
  const logged = !!login.user_id;
  const on = !!st.online;
  if (ls && (ls.running || ls.error)) {
    const pre = ls.error ? '❌ ' : logged ? '✅ ' : '⏳ ';
    return {
      text: pre + (ls.msg || ls.step || '处理中…') + (ls.running ? '（' + (ls.elapsed || 0) + ' 秒）' : ''),
      color: ls.error ? '#e08080' : '',
    };
  }
  const bits: string[] = [];
  bits.push(st.qq_running ? 'QQ 进程 ' + (st.qq_count || 1) + ' 个' : 'QQ 客户端没开');
  bits.push(st.bot_alive ? '机器人实例在' : '机器人实例没起');
  bits.push(st.onebot_api ? 'OneBot 通' : 'OneBot 未通');
  bits.push(logged ? '已登录 ' + (login.nickname || login.user_id) : '未登录');
  const text =
    (on && logged ? '✅ ' : '⚠ ') + bits.join(' · ') +
    ' · 表情包 ' + (st.sticker_count || 0) + ' 张' +
    (st.post_count === 0 && st.onebot_api
      ? ' · <span style="color:#e0b060">⚠ 收消息通道没通（点插件中心→QQ 对话→修复上报）</span>'
      : '') +
    (st.need_relogin ? ' · <span style="color:#e05050">⚠ OneBot 断了，需要重登 QQ（会自动重试）</span>' : '') +
    (st.slow_model ? ' · <span style="color:#e0b060">主模型超时，暂用兜底小模型</span>' : '') +
    (on && logged ? '' : '　→ 点「🚀 一键登录 QQ」自动搞定');
  return { text, color: '' };
}

/** 没登录且有机器人实例/需要扫码时才显示画面；绝不截用户自己在用的号 */
export function qrNeed(st: any, ls: any, logged: boolean): boolean {
  return !logged && (!!st.bot_alive || !!(ls && ls.need_qr));
}

/** 配置回填：auto 只认 '1'，emo 只要不是 '0' 就勾，brain 缺省 desktop */
export function cfgFill(auto: any, emo: any, bm: any): { auto: boolean; emo: boolean; brain: string } {
  return { auto: String(auto) === '1', emo: String(emo) !== '0', brain: bm || 'desktop' };
}

/**
 * 消息流：末 40 条 + 签名。
 * 签名不变时不重绘，避免滚动位置每秒跳一下。
 */
export function msgsPlan(st: any): { empty: boolean; sig: string; html: string } {
  stats.msgs++;
  const list = (st.recent || []).slice(-40);
  const sig = list.map((m: any) => m.t + m.dir + m.text).join('|');
  if (!list.length) {
    return {
      empty: true,
      sig,
      html: '<div class="qq-empty">还没有消息。启动服务后，QQ 里发消息就会显示在这里。</div>',
    };
  }
  const esc = (s: any) =>
    String(s || '').replace(/[&<>]/g, (c: string) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' } as any)[c]);
  const html = list
    .map((m: any) => {
      const cls = m.dir === 'out' ? 'out' : 'in';
      return (
        '<div class="qq-msg ' + cls + '"><span class="who">' +
        esc(m.t) + (m.who ? ' · ' + esc(m.who) : '') +
        '</span>' + esc(m.text) +
        (m.sticker ? '<div class="stk">🖼 ' + esc(m.sticker) + '</div>' : '') +
        '</div>'
      );
    })
    .join('');
  return { empty: false, sig, html };
}

export const LOGIN_BUSY = { disabled: true, text: '登录中…' };
export const LOGIN_IDLE = { disabled: false, text: '🚀 一键登录 QQ' };

/** 与 qqlaunch.ts 的 needConfirm 同文，改文案请两处一起改 */
export function needConfirm(count: any): string {
  return (
    '机器人要独占 QQ 客户端才能注入 NapCat。\n\n现在开着 QQ（约 ' +
    count +
    ' 个窗口），会被一起关掉——你自己的号也会下线，登录好之后可以再开回来。\n\n继续？'
  );
}

export function launchFailAlert(r: any): string {
  return (
    '启动失败：' + ((r && r.error) || '未知') +
    '\n可以在「插件中心 → QQ 对话」里改 QQ 路径/NapCat 目录。'
  );
}

export function startFail(r: any): string {
  return '启动失败：' + ((r && r.error) || '未知错误');
}

/** qq_start 抛异常那条路：老代码直接把 e.message 拼上去 */
export function startFailErr(m: any): string {
  return '启动失败：' + m;
}

export function sendGuard(target: string, text: string, sticker: string): string {
  if (!target) return '请填 QQ号/群号';
  if (!text && !sticker) return '写点什么，或填个表情名';
  return '';
}

export function sendFail(r: any): string {
  return '发送失败：' + ((r && r.error) || '服务未启动？');
}

export function reloadMsg(r: any): string {
  return r && r.ok ? '已重载人格/记忆/表情包' : '重载失败：' + ((r && r.error) || '未启动？');
}

export function legacyOn(): boolean {
  const w = window as unknown as Record<string, unknown>;
  return !!(w.__DFY_LEGACY_QQPANEL || w.dfy_qqpanel_legacy);
}

export function install() {
  (window as any).__dfyQQPanel = {
    wantOn,
    DOT_OFF,
    dotClass,
    startBtnText,
    loginBtn,
    modeText,
    statusFail,
    statusPlan,
    qrNeed,
    cfgFill,
    msgsPlan,
    LOGIN_BUSY,
    LOGIN_IDLE,
    needConfirm,
    launchFailAlert,
    startFail,
    startFailErr,
    sendGuard,
    sendFail,
    reloadMsg,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}