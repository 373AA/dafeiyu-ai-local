// hub 剩下四组动作（第三十八块）：主动搭话 / 灵魂记忆 / 深度思考 / 知识搜索
// 搬迁范围：toast 文案、输入框数字回落、「这段返回渲染成什么」。
// pgCall / pgToast / pgShow / DOM / 循环 appendChild 全留 legacy。

export const stats = { plans: 0, msgs: 0 };

/** 间隔分钟：空或非数字回落 30（和 parseMax 一路货，但默认值不同，别合并） */
export function spGap(v: any): number {
  return parseInt(String(v || '30'), 10) || 30;
}

export function spSaveMsg(r: any): string {
  stats.msgs++;
  return r && r.ok ? '已保存' : '改不了：' + ((r && (r.error || r.__err)) || '');
}

export function spRollMsg(r: any): string {
  stats.msgs++;
  const rec = (r && r.rec) || {};
  if (rec.hit) return '🎲 掷中了（' + rec.roll + ' < ' + rec.line + '）：' + (rec.note || '');
  if (rec.roll == null) return '🎲 ' + (rec.note || '这次没掷');
  return '🎲 没中（' + rec.roll + ' ≥ ' + rec.line + '）';
}

export type TopicPlan = { kind: 'err' | 'empty' | 'list'; text: string };

export function topicPlan(arr: any): TopicPlan {
  stats.plans++;
  if (!Array.isArray(arr)) return { kind: 'err', text: '读不到：' + ((arr && (arr.__err || arr.error)) || '') };
  if (!arr.length) return { kind: 'empty', text: '这个话题是空的' };
  const text = arr
    .map((x: any) => '· ' + (x.when ? '[' + x.when + '] ' : '') + x.text)
    .join('\n');
  return { kind: 'list', text };
}

/** 召回结果：只有非空字符串才认，其余一律「没想起什么」 */
export function recallText(r: any): string {
  return typeof r === 'string' && r ? r : '没想起什么相关的';
}

/** 切之前先看现在开着没，再决定传 true 还是 false */
export function dtNext(s: any): boolean {
  return !(s && s.on);
}

export type DtPlan = { apply: boolean; on: boolean; toast: string };

export function dtPlan(s: any, r: any): DtPlan {
  stats.plans++;
  const on = !!(s && s.on);
  if (r && r.ok) {
    return { apply: true, on: !!r.on, toast: r.on ? '🔬 已开启深度思考' : '💬 已关闭，回到人格模式' };
  }
  return { apply: false, on, toast: '切换失败：' + ((r && (r.error || r.__err)) || '') };
}

export function kSrc(path: any): string {
  return 'file:///' + String(path).replace(/\\/g, '/');
}

export function kTitle(it: any): string {
  return (it.code || it.name || it.id) + ' · ' + (it.emotion || '');
}

/** 非数组或空数组都当「没搜到」 */
export function kEmpty(list: any): boolean {
  return !Array.isArray(list) || !list.length;
}

export function legacyOn(): boolean {
  const w = window as unknown as Record<string, unknown>;
  return !!(w.__DFY_LEGACY_HUBSOUL || w.dfy_hubsoul_legacy);
}

export function install() {
  (window as any).__dfyHubSoul = {
    spGap,
    spSaveMsg,
    spRollMsg,
    topicPlan,
    recallText,
    dtNext,
    dtPlan,
    kSrc,
    kTitle,
    kEmpty,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}