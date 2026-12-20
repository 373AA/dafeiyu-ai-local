// send() 主链路的「纯决策」层。
//
// send() 里真正串行的骨架（路由 → 附件 → 用户消息 → 占位 → 提示词 → 请求体 → 发送 → 收尾）每一步都是
// async + 直接操作 DOM / 全局变量，整体搬出去要传一大包 host，风险不划算。这里只搬其中五个**没有副作用、
// 输入输出都是值**的片段，它们是 send() 里最容易悄悄改错、又最容易被单测卡住的部分：
//
//   1. ctxTextOf(stk, text)        —— 只发表情包时拿图名当语境
//   2. fallbackPrompt(...)         —— 提示词模块异常 / 缺失时的两句兜底文案
//   3. ensureModel(ids, model)     —— 模型名不在当前清单里就换第一个（否则 Ollama 404）
//   4. buildOptions(...)           —— num_ctx / temperature / num_predict 的拼装规则
//   5. agentArgs(...)              —— 后端 agent 的六个入参（含 think 的分模型传法）
//
// 注意 2 的两条兜底文案**不一样**：模块"异常"那条短、没有【这一轮】说明；模块"缺失"那条多一句
// 「用户问什么就答什么，像发微信：一两句口语，不分行、不报时间」。合并成一句就会改变人格表现。
//
// 回退：localStorage.dfy_sendplan_legacy='1' 或 window.__DFY_LEGACY_SENDPLAN=true。

export interface StickerLike {
  name?: string;
  src?: string;
}

export const stats = { ctx: 0, fallback: 0, model: 0, options: 0, agentArgs: 0, since: Date.now() };

/** 用户只发表情包/图片时，用图名当语境；有文字则原样用文字。 */
export function ctxTextOf(stk: StickerLike | null | undefined, text: string): string {
  stats.ctx++;
  if (!stk) return text;
  return ((((stk.name || '') + ' ' + (text || '')) as string)).trim();
}

/**
 * 提示词模块出问题时的兜底。
 * kind='error'   → 模块抛异常（console 里已经 warn 过，这里只要保住身份）
 * kind='missing' → 模块整个没挂上（多一句"这一轮"的行为约束）
 */
export function fallbackPrompt(
  langPrompt: Record<string, string> | undefined,
  lang: string,
  kind: 'error' | 'missing'
): string {
  stats.fallback++;
  const base = (langPrompt && langPrompt[lang]) || '';
  const head = base + '\n\n你叫「大肥鱼AI」，运行在用户本地电脑上。';
  if (kind === 'missing') {
    return head + '\n\n【这一轮】用户问什么就答什么，像发微信：一两句口语，不分行、不报时间。';
  }
  return head;
}

/**
 * 模型名不在当前可选清单里就换成本地第一个。
 * 典型场景：刚从云端切回本地、页面还没重载，MODEL 仍是 deepseek-chat，直接发出去 Ollama 只会 404。
 *
 * 注意：ids 为空时**故意保持老行为**（返回 ids[0] 即 undefined、changed=true），不做防御性特判。
 * 这里只做等价搬家，不顺手修行为——要改这条得单独过一遍，否则"搬家顺手修的 bug"没法回滚定位。
 */
export function ensureModel(ids: string[], model: string): { model: string; changed: boolean } {
  stats.model++;
  if (ids.indexOf(model) >= 0) return { model: model, changed: false };
  return { model: ids[0] as string, changed: true };
}

/** 采样参数：num_predict 为 0 时不写这个键（而不是写 0）。 */
export function buildOptions(inp: {
  ctxLimit: number;
  temperature: number;
  maxPredict?: number;
}): Record<string, any> {
  stats.options++;
  const opts: Record<string, any> = { num_ctx: inp.ctxLimit, temperature: inp.temperature };
  if ((inp.maxPredict || 0) > 0) opts.num_predict = inp.maxPredict;
  return opts;
}

/**
 * 后端 agent 的入参。agent_send(messages, model, maxSteps, stream, tools, opts)：
 *  - maxSteps 固定 4（工具循环上限在 Python 侧）
 *  - stream 固定 false（事件靠回调推，不走流）
 *  - tools 传空数组（工具清单后端自己有一份）
 *  - opts 默认 num_predict 1200 兜底
 *  - think 只在「模型支持思考」且 body.think 是布尔时才传：qwen3/R1 必须 true（否则思考写进正文），
 *    qwen3.6+ 关深度思考时传 false（不传会慢 30 倍）。所以这里不能无条件 `think: !!think`。
 */
export function agentArgs(inp: {
  messages: any[];
  model: string;
  temperature: number;
  ctxLimit: number;
  maxPredict?: number;
  hasThink: boolean;
  think?: boolean | null;
}): { messages: any[]; model: string; maxSteps: number; tools: any[]; opts: Record<string, any> } {
  stats.agentArgs++;
  const opts: Record<string, any> = {
    num_predict: inp.maxPredict || 1200,
    temperature: inp.temperature,
    num_ctx: inp.ctxLimit,
  };
  if (inp.hasThink && typeof inp.think === 'boolean') opts.think = inp.think;
  return { messages: inp.messages, model: inp.model, maxSteps: 4, tools: [], opts: opts };
}

export function legacyOn(): boolean {
  try {
    if ((window as any).__DFY_LEGACY_SENDPLAN) return true;
    return localStorage.getItem('dfy_sendplan_legacy') === '1';
  } catch (e) {
    return false;
  }
}

export function install() {
  (window as any).__dfySendPlan = {
    ctxTextOf,
    fallbackPrompt,
    ensureModel,
    buildOptions,
    agentArgs,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}