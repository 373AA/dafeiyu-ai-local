// 更新检查（Git 提交数对比）—— 从 legacy-app.js 搬出来。
//
// 这里只做三件纯的事情：角标怎么画、要弹什么提示、同一批提交只提一次。
// 真正的 api 调用（update_status / check_update / do_update）与 DOM 仍在 legacy。
//
// 回退：window.__DFY_LEGACY_UPDATE === true 或 localStorage.dfy_update_legacy === '1'

/* eslint-disable @typescript-eslint/no-explicit-any */
type Any = any;

export type UpdStatus = {
  ok?: boolean;
  behind?: number;
  local?: string;
  remote?: string;
  dirty?: number;
  auto?: boolean;
  log?: string;
  error?: string;
};

export const MSG = {
  autoInstall: '已开启自动安装，正在更新...',
  autoOk: '✅ 已更新到最新版，请关掉应用重新打开一次生效。',
  autoFailPrefix: '⚠️ 自动更新失败：',
  checkFail: '检查更新失败：',
  updateFail: '更新失败：',
  unknown: '未知错误',
  noLog: '(读不到提交说明)',
  idleTitle: '检查 Git 上有没有新版本'
};

export const stats = { badges: 0, checks: 0, notifies: 0 };

/** 右上角那个 ⟳ 按钮的三项样式 */
export function badge(n: number): { color: string; border: string; title: string } {
  stats.badges++;
  const on = (Number(n) || 0) > 0;
  return {
    color: on ? '#ffd39a' : '',
    border: on ? 'rgba(255,211,154,.55)' : '',
    title: on ? 'Git 上有 ' + n + ' 个新提交，点此更新' : MSG.idleTitle
  };
}

/**
 * 启动时后台查完结果之后要不要弹、弹什么。
 * next 是要写回 _updNotified 的值；同一 behind 只提醒一次，回到 0 就复位成 -1。
 */
export function notifyPlan(r: UpdStatus, notified: number): { badgeN: number; notify: boolean; next: number } {
  const n = Number(r && r.behind) || 0;
  if (!n) return { badgeN: 0, notify: false, next: -1 };
  if (n === notified) return { badgeN: n, notify: false, next: notified };
  return { badgeN: n, notify: true, next: n };
}

/** 自动检查那一条系统消息 */
export function autoTip(r: UpdStatus): string {
  const n = Number(r && r.behind) || 0;
  let tip = '⟳ 发现 Git 新版本（' + n + ' 个提交）。点右上角按钮看详情并更新。';
  if (r.local && r.remote) tip += '\n本机 ' + r.local + ' → 远端 ' + r.remote;
  if ((Number(r.dirty) || 0) > 0) {
    tip += '\n⚠ 本地有 ' + r.dirty + ' 处未提交改动，更新会被拒绝，请先提交或撤销。';
  }
  return tip;
}

/** 点按钮时的 confirm 文案 */
export function confirmMsg(r: UpdStatus): string {
  let msg = 'Git 上有 ' + (Number(r && r.behind) || 0) + ' 个新提交';
  if (r.local && r.remote) msg += '（本机 ' + r.local + ' → 远端 ' + r.remote + '）';
  msg += '：\n\n' + (r.log || MSG.noLog);
  if ((Number(r.dirty) || 0) > 0) {
    msg += '\n\n⚠ 本地有 ' + r.dirty + ' 处未提交改动，更新会被拒绝。请先提交或撤销。';
  }
  msg += '\n\n现在更新吗？更新后需要关掉应用重开一次。';
  return msg;
}

/** 自动安装条件：开了自动、且没有未提交改动 */
export function canAutoInstall(r: UpdStatus): boolean {
  return !!(r && r.auto) && (Number(r.dirty) || 0) === 0;
}

export type UpdateApi = {
  MSG: typeof MSG;
  stats: typeof stats;
  badge: typeof badge;
  notifyPlan: typeof notifyPlan;
  autoTip: typeof autoTip;
  confirmMsg: typeof confirmMsg;
  canAutoInstall: typeof canAutoInstall;
  legacyOn: () => boolean;
  version: string;
};

export function install(): void {
  const w = window as unknown as Record<string, any>;
  w.__dfyUpdate = {
    MSG,
    stats,
    badge,
    notifyPlan,
    autoTip,
    confirmMsg,
    canAutoInstall,
    legacyOn: () => {
      try {
        return w.__DFY_LEGACY_UPDATE === true || localStorage.getItem('dfy_update_legacy') === '1';
      } catch {
        return w.__DFY_LEGACY_UPDATE === true;
      }
    },
    version: '0.1.0'
  } as UpdateApi;
}