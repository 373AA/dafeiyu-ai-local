// 上下文用量：把"这一轮喂了多少、分成哪几块"这套算法从 legacy-app.js 搬出来。
//
// 这里原来散在三个地方：send() 里一段快照赋值、`_splitSys()`、`ctxApplyUsage()`。
// 真正容易算错的是最后那步：服务商只报"输入总 token"，我们要按各类文本的字数权重
// 把它分摊回 系统/工具/技能/对话/连接器 五项，且五项加起来必须等于总数 ——
// 以前靠 `parts[big] += diff` 补差，写错一个符号，界面上就出现"分项加起来比总数还多"。
//
// 搬出来之后：拆分按标记（纯字符串）、分摊是纯函数（给定文本和 token 数，输出五项），
// 都能拿 fixture 直接验，不用真跑一轮模型。

/* eslint-disable @typescript-eslint/no-explicit-any */
type Any = any;

export type CtxState = {
  total: number;
  output: number;
  cached: number;
  ms: number;
  parts: { system: number; tools: number; chat: number; skills: number; mcp: number };
  sysText: string;
  chatText: string;
  toolText: string;
  skillText: string;
  _baseSystem?: string;
  _mcp?: string;
  at: number;
  model: string;
};

export type SplitSys = { system: string; tools: string; skills: string; mcp: string };

export const stats = { snapshots: 0, applyUsage: 0, splits: 0 };

/** 中文 1.4 字/token、其他 0.35 字/token 的经验估算，只用来按比例分摊 */
export function tokWeight(s: string): number {
  const t = String(s || '');
  if (!t) return 0;
  const cn = (t.match(/[\u4e00-\u9fff]/g) || []).length;
  const other = t.length - cn;
  return cn * 1.4 + other * 0.35;
}

/** 把系统提示词按标记拆成 基础系统 / 工具子智能体 / 技能表情包 / 连接器MCP */
export function splitSys(sys: string): SplitSys {
  stats.splits++;
  const s = String(sys || '');
  const rules: { key: keyof SplitSys; re: RegExp }[] = [
    { key: 'tools', re: /【(?:今天是|联网搜索结果|联网能力说明|用户电脑目录扫描结果|这台电脑的环境信息)|你"此刻对这台电脑的体感/g },
    { key: 'skills', re: /【(?:表情包|用户发的表情包)|下面这几张你这次用得上/g },
    { key: 'mcp', re: /连接器及MCP/g },
    { key: 'system', re: /【(?:你的人格设定|当前为专业模式|同系列产品)|【这一轮】/g }
  ];
  const cuts: { i: number; key: keyof SplitSys }[] = [];
  for (const g of rules) {
    g.re.lastIndex = 0;
    let m: RegExpExecArray | null;
    while ((m = g.re.exec(s)) !== null) {
      cuts.push({ i: m.index, key: g.key });
      if (g.re.lastIndex <= m.index) g.re.lastIndex = m.index + 1; // 防死循环
    }
  }
  cuts.sort((a, b) => a.i - b.i);
  const out: SplitSys = { system: '', tools: '', skills: '', mcp: '' };
  if (!cuts.length) {
    out.system = s;
    return out;
  }
  out.system = s.slice(0, cuts[0].i); // 第一个标记之前 = 系统基础设定
  for (let k = 0; k < cuts.length; k++) {
    const start = cuts[k].i;
    const end = k + 1 < cuts.length ? cuts[k + 1].i : s.length;
    out[cuts[k].key] += s.slice(start, end); // 该标记到下一标记之间归对应类别
  }
  return out;
}

/** 请求发出去之前，先把各分项的文本快照记下来（真实 token 数要等响应回来） */
export function snapshot(state: CtxState, messages: Any[], model: string): void {
  stats.snapshots++;
  const sysMsg = (messages.find((m) => m.role === 'system') || {}).content || '';
  const chatMsgs = messages.filter((m) => m.role !== 'system').map((m) => String(m.content || ''));
  state.sysText = sysMsg;
  state.chatText = chatMsgs.join('\n');
  state.model = model;
  const sp = splitSys(sysMsg);
  state.toolText = sp.tools;
  state.skillText = sp.skills;
  state._baseSystem = sp.system;
  state._mcp = sp.mcp;
}

/**
 * 响应回来后：写入真实 token，并按字数权重分摊到五个分项。
 * 返回新的 parts（不改入参里别的字段，赋值由调用方做，方便测试）。
 */
export function applyUsage(
  state: CtxState,
  promptCount: number,
  evalCount: number,
  cached: number,
  ms?: number
): { parts: CtxState['parts']; total: number; output: number; cached: number; ms: number; at: number } {
  stats.applyUsage++;
  const base = state._baseSystem != null ? state._baseSystem : state.sysText;
  const w = {
    system: tokWeight(base),
    tools: tokWeight(state.toolText),
    chat: tokWeight(state.chatText),
    skills: tokWeight(state.skillText),
    mcp: tokWeight(state._mcp || '')
  };
  const sum = w.system + w.tools + w.chat + w.skills + w.mcp;
  const T = Math.max(0, Math.round(promptCount || 0));
  const parts: Any = {};
  (Object.keys(w) as (keyof typeof w)[]).forEach((k) => {
    parts[k] = sum > 0 ? Math.round((T * w[k]) / sum) : 0;
  });
  // 分摊误差补到最大的一项，保证加总=真实总数
  const diff = T - (Object.keys(parts) as string[]).reduce((a, k) => a + parts[k], 0);
  if (diff !== 0) {
    let big: string = 'system';
    (Object.keys(parts) as string[]).forEach((k) => {
      if (parts[k] > parts[big]) big = k;
    });
    parts[big] += diff;
  }
  const outMs = typeof ms === 'number' && ms > 0 ? ms : state.ms;
  return {
    parts,
    total: T,
    output: Math.round(evalCount || 0),
    cached: Math.max(0, Math.round(cached || 0)),
    ms: outMs,
    at: Date.now()
  };
}

/** 缓存命中率：命中数 / 输入总数。服务商没报就是 null，界面显示「—」 */
export function cachePct(state: CtxState): number | null {
  if (!state.cached || !state.total) return null;
  return Math.round((state.cached / state.total) * 100);
}

/** 生成速度：输出 token / 秒 */
export function tokPerSec(state: CtxState): number | null {
  if (!state.output || !state.ms) return null;
  return Math.round((state.output / (state.ms / 1000)) * 10) / 10;
}

export function percent(state: CtxState, limit: number): number {
  return state.total ? Math.min(100, (state.total / limit) * 100) : 0;
}

export function install(): void {
  const w = window as unknown as Record<string, any>;
  w.__dfyCtx = { tokWeight, splitSys, snapshot, applyUsage, cachePct, tokPerSec, percent, stats };
}