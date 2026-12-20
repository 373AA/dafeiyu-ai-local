// 历史消息怎么送给模型：把 buildHistMsgs 从 legacy-app.js 里搬出来。
//
// 这段决定了两件事，都很容易坏、也很难靠眼睛发现：
// 1) 只带最近 16 条，其中"我自己的回复"最多 2 条（全带会让模型照着自己复读）；
// 2) 工具会话必须原样透传（tool 消息要带 tool_call_id、assistant 的 tool_calls 不能加时间前缀），
//    一改协议模型就报"找不到对应的调用"。
//
// 时间标签、去时间戳、相似度判断都来自 text 模块，这里直接引用，不再各写一份。

import { timeTag, _simJs, _scrubTime } from './text';

export type Msg = {
  role?: string;
  content?: string;
  ts?: number;
  sticker?: string;
  stickerName?: string;
  tool_name?: string;
  tool_call_id?: string;
  tool_calls?: any[];
  [k: string]: any;
};

export const HIST_TURNS = 16; // 送进模型的最近消息条数，防止长对话越聊越慢
export const HIST_AI = 2;     // 其中最多带几条"我自己的回复"
export const stats = { builds: 0, lastIn: 0, lastOut: 0, fixed: 0 };

/** 送给模型的 history。返回的是浅拷贝对象，不会改到原 msgs。 */
export function build(msgs: Msg[], opts: { turns?: number; aiKeep?: number } = {}): any[] {
  const turns = opts.turns ?? HIST_TURNS;
  const aiKeep = opts.aiKeep ?? HIST_AI;

  const list = msgs
    .filter((m) => m.role === 'user' || m.content || (m.tool_calls && m.tool_calls.length))
    .slice(-turns);

  // 打断"复读循环"：同一段回答反复出现时只留最新的那条。
  const ded: Msg[] = [];
  for (const m of list) {
    if (m.role === 'assistant' && m.content) {
      const i = ded.findIndex((x) => x.role === 'assistant' && _simJs(x.content || '', m.content || '') > 0.72);
      if (i >= 0) ded.splice(i, 1);
    }
    ded.push(m);
  }

  // 只保留最近 2 条"我自己的回复"：模型最大的模仿对象就是自己。
  const aiAt: number[] = [];
  ded.forEach((m, i) => {
    if (m.role === 'assistant' && m.content) aiAt.push(i);
  });
  const dropAi = new Set(aiAt.length > aiKeep ? aiAt.slice(0, aiAt.length - aiKeep) : []);

  const out = ded.filter((m, i) => !dropAi.has(i)).map((m) => {
    // 工具会话必须原样透传：加时间前缀 / 去空都会让协议对不上
    if (m.role === 'tool') {
      return { role: 'tool', tool_name: m.tool_name, tool_call_id: m.tool_call_id, content: String(m.content || '') };
    }
    if (m.role === 'assistant' && m.tool_calls && m.tool_calls.length) {
      return { role: 'assistant', content: '', tool_calls: m.tool_calls };
    }
    const t = m.ts ? timeTag(m.ts) : '';
    let c: string;
    if (m.role === 'assistant') {
      c = _scrubTime(m.content || '');
    } else {
      c = m.content || '';
      // 用户发的表情包：图本身模型看不见，得用一句话告诉它发了什么
      if (m.sticker) c = (c ? c + '\n' : '') + '（发了表情包「' + (m.stickerName || '表情') + '」）';
    }
    return { role: m.role, content: (t ? '[' + t + '] ' : '') + c };
  }).filter((m) => m.content || m.tool_calls || m.role === 'tool');

  // 截断可能刚好切在一组工具调用中间：留下 tool 却没有对应的 assistant(tool_calls)，
  // 或者反过来。两种都会让下一轮请求 400（模型说"找不到对应的调用"），所以成对校验，
  // 残缺的那一半直接丢掉。正常对话不会命中这里。
  const callIds = new Set<string>();
  for (const m of out) {
    if (m.role === 'assistant' && m.tool_calls) for (const c of m.tool_calls) callIds.add(c.id);
  }
  const toolIds = new Set(out.filter((m) => m.role === 'tool').map((m) => String(m.tool_call_id || '')));
  let fixed = out.filter((m) => m.role !== 'tool' || callIds.has(String(m.tool_call_id || '')));
  fixed = fixed.filter((m) => !(m.role === 'assistant' && m.tool_calls
    && m.tool_calls.some((c: any) => !toolIds.has(String(c.id || '')))));
  if (fixed.length !== out.length) stats.fixed += out.length - fixed.length;

  stats.builds++;
  stats.lastIn = msgs.length;
  stats.lastOut = fixed.length;
  return fixed;
}

export function install(): void {
  (window as any).__dfyHist = { build, stats, HIST_TURNS, HIST_AI };
}