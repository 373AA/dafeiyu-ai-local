// 深度思考开关（第三十二块）
// 三件事：判断模型「关掉思考会不会把推理写进正文」、按钮外观、系统消息文案。
// 正则与文案逐字照抄，不改判据——改一个字符就可能让某个模型开始漏思考链。

export const stats = { leaks: 0, paints: 0, tips: 0 };

/** qwen3.6+ / qwen4+ 关掉是安全的；qwen3 初代、R1、QwQ、magistral、phi4-reasoning 会把推理写进正文 */
export function leaksNoThink(id: string | null | undefined): boolean {
  stats.leaks++;
  const m = String(id || '').toLowerCase();
  if (/^qwen3\.[6-9]|^qwen[4-9]/.test(m)) return false; // 3.6 及以后：关掉是安全的
  return /^(qwen3|deepseek-r1|qwq|magistral|phi4-reasoning)/.test(m);
}

/** 天生推理模型：思考链关不掉（paintDeepThink 与 toggleDeepThink 两处都要用） */
export function hardReasoner(id: string | null | undefined): boolean {
  return /(deepseek-r1|deepseek-reasoner|qwq)/i.test(String(id || ''));
}

export type PaintPlan = { text: string; on: boolean; title: string };

export function paintPlan(deepThink: boolean, hasCaps: boolean, model: string): PaintPlan {
  stats.paints++;
  const hard = hardReasoner(model);
  const title = !deepThink
    ? '不做分析，人格优先（点一下打开深度思考）' + (hard ? '　· 注意：这个模型天生会推理，思考链关不掉' : '')
    : hasCaps
    ? '认真拆问题、逐条核对，会显示💭思考过程（点一下关掉）'
    : '认真拆问题、逐条核对（当前模型没有思考链，只靠提示词约束）';
  return { text: deepThink ? '深度思考 · 开' : '深度思考', on: deepThink, title };
}

/** 关掉时的系统消息：天生推理模型要多一句「它脑子里还会过一遍」 */
export function offTip(modelShort: string, modelId: string): string {
  stats.tips++;
  let m = '💬 深度思考已关闭：不再分析，按大肥鱼的性格直接回。';
  if (hardReasoner(modelId))
    m += '\n（不过「' + modelShort + '」天生就在推理，思考链关不掉，它脑子里还会过一遍，只是分析不会写进正文。）';
  return m;
}

/** 打开时的系统消息：有思考链 / 没思考链两种说法 */
export function onTip(has: boolean, modelShort: string): string {
  stats.tips++;
  return has
    ? '🔬 深度思考已开启：接下来会先拆问题再回答，准确性优先。'
    : '🔬 深度思考已开启：会先拆问题再回答，准确性优先。不过「' +
        modelShort +
        '」本身没有思考链，靠提示词约束，看不到💭思考过程；想看到就换成「思考」或「深度」。';
}

/** 后端返回 ok:false 的情况：没给 error 就说「插件没加载」 */
export function failTipR(r: any): string {
  return '⚠️ 切换失败：' + ((r && r.error) || '插件没加载');
}

/** 抛异常的情况：直接把异常拼上去（老代码就是字符串拼接，不走 message） */
export function failTipE(e: unknown): string {
  return '⚠️ 切换失败：' + String(e);
}

export function legacyOn(): boolean {
  const w = window as unknown as Record<string, unknown>;
  return !!(w.__DFY_LEGACY_DEEPTHINK || w.dfy_deepthink_legacy);
}

export function install() {
  (window as any).__dfyDeepThink = {
    leaksNoThink,
    hardReasoner,
    paintPlan,
    offTip,
    onTip,
    failTipR,
    failTipE,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}