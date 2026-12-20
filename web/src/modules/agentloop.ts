// 工作模式前端循环（第三十三块）：agentLoop 的「每步说什么、确认框怎么拼、调哪个 api」。
// 循环骨架、await 顺序、1000ms 间隔、busy/toggleBtn/render 收尾全部留在 legacy——
// 这里只做纯计算，方便用假 act 对拍，不碰 window.pywebview。

export type Act = {
  action?: string;
  x?: number;
  y?: number;
  text?: string;
  key?: string;
  reason?: string;
  _dangerous?: boolean;
  _cancelled?: boolean;
};

export type Kind = 'click' | 'type' | 'key' | 'none';

export const STOP = '⏹ 已停止';
export const CANCEL = '⏹ 你取消了，已停止';

export const stats = { steps: 0, confirms: 0 };

/** 动作类型：click / type / key，其它一律 none（含 done、未知动作） */
export function kindOf(act: Act | null | undefined): Kind {
  const a = (act && act.action) || '';
  if (a === 'click') return 'click';
  if (a === 'type') return 'type';
  if (a === 'key') return 'key';
  return 'none';
}

export function stepSay(step: number): string {
  stats.steps++;
  return '👀 第' + step + '步：正在看屏幕分析…';
}

/** 老代码直接拼 e.message，没有兜底——照抄，e 为 null 时会得到 undefined */
export function decideFail(e: any): string {
  return '❌ 决策出错：' + (e && e.message);
}

export function historyLine(step: number, act: Act): string {
  return '\n第' + step + '步：' + (act.reason || '') + ' -> action=' + (act.action || '');
}

/** done 或没有 action 都算结束 */
export function isDone(act: Act): boolean {
  return act.action === 'done' || !act.action;
}

export function doneMsg(act: Act): string {
  return '✅ 任务完成：' + (act.reason || '');
}

/** 危险操作前缀，含尾部两个换行（拼在确认框最前面） */
export function warnOf(act: Act): string {
  return act._dangerous ? '⚠️ 检测到危险操作（涉及删除/支付/卸载/关机等），请仔细核对！\n\n' : '';
}

export function descClick(x: number, y: number): string {
  return '点击 (' + x + ',' + y + ')';
}

/** type / key 的描述；click 用 descClick（要等 screen_size 回来才算得出坐标） */
export function descText(act: Act): string {
  if (kindOf(act) === 'type') return '输入：「' + (act.text || '') + '」';
  return '按键：' + (act.key || 'enter');
}

/** 点击的确认框在「确定执行？」后面多挂一句「（取消则停止）」，其余没有——这个差异别抹平 */
export function confirmMsg(warn: string, desc: string, reason: string | undefined, isClick: boolean): string {
  stats.confirms++;
  return warn + '工作模式要执行：\n\n' + desc + '\n原因：' + (reason || '') + '\n\n确定执行？' + (isClick ? '（取消则停止）' : '');
}

export function okMsgClick(desc: string, reason: string | undefined): string {
  return '🖱 已' + desc + ' —— ' + (reason || '');
}

export function okMsgType(desc: string): string {
  return '⌨ 已' + desc;
}

export function okMsgKey(desc: string): string {
  return '🔘 已' + desc;
}

export function legacyOn(): boolean {
  const w = window as unknown as Record<string, unknown>;
  return !!(w.__DFY_LEGACY_AGENTLOOP || w.dfy_agentloop_legacy);
}

export function install() {
  (window as any).__dfyAgentLoop = {
    STOP,
    CANCEL,
    kindOf,
    stepSay,
    decideFail,
    historyLine,
    isDone,
    doneMsg,
    warnOf,
    descClick,
    descText,
    confirmMsg,
    okMsgClick,
    okMsgType,
    okMsgKey,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}