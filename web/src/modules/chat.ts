/**
 * 聊天核心：一次请求 + 流的解析。
 *
 * 为什么要单独抽出来（2026-12-12）
 * ------------------------------
 * `legacy-app.js` 是个 26 万字符的单文件，`send()` 一个函数 300 行，把"拼系统提示、
 * 走工具、渲染、存库"全糊在一起。任何一处改动都得通读全文，回归全靠手点。
 *
 * 这里只搬最干净、最没有 UI 依赖的一块：发请求 → 逐行解析 NDJSON → 把增量交给 hooks。
 * 不做任何 DOM 操作、不碰全局状态，所以能被单独测试，也能被后端 agent 路径复用。
 *
 * 老代码怎么用：`legacy-app.js` 里的 `chatOnce()` 会先看 `window.__dfyChat`，
 * 有就调这里，没有就退回原来那段实现。这样拆分是一步步的，任何一步都能单独回滚。
 */

/* eslint-disable @typescript-eslint/no-explicit-any */
type Any = any;

export interface Usage {
  /** 这一轮的输入 token（Ollama: prompt_eval_count） */
  prompt?: number;
  /** 输出 token（eval_count） */
  eval?: number;
  /** 命中服务端缓存的输入 token（prompt_cache_count，本地模型一般不报） */
  cache?: number;
  /** 从发请求到收完的毫秒数 */
  ms?: number;
}

export interface ChatHooks {
  /** 正文增量 */
  onDelta?: (text: string) => void;
  /** 思考链增量（只有开了深度思考才有人收） */
  onThink?: (text: string) => void;
  /** 模型这一轮要用的工具：整段替换，不是追加（Ollama 是收尾一帧给的） */
  onToolCalls?: (calls: Any[]) => void;
  /** 真实 token 用量，收尾帧才有 */
  onUsage?: (u: Usage) => void;
  /** 每解析完一批行调一次，给界面刷新用（节流由调用方自己做） */
  onTick?: () => void;
}

export interface ChatResult {
  content: string;
  thinking: string;
  tool_calls: Any[];
  usage: Usage | null;
  /** 出错时的原因；正常是 null */
  error: string | null;
  /** 是被 abort 掉的（不是真的出错） */
  aborted: boolean;
}

export interface ChatRequest {
  url: string;
  body: Any;
  signal?: AbortSignal;
  hooks?: ChatHooks;
}

/** 简单计数，方便自测和排查"到底走了哪条路" */
export const stats = { calls: 0, deltas: 0, errors: 0, lastMs: 0 };

const EMPTY: ChatResult = { content: '', thinking: '', tool_calls: [], usage: null, error: null, aborted: false };

/**
 * 把一个流式响应解析到底。
 *
 * 协议按 Ollama 的 NDJSON：一行一个 JSON，正文在 message.content，
 * 思考链在 message.thinking，工具调用在 message.tool_calls，末帧带 done + 用量。
 * OpenAI 风格的 SSE（data: {...}）也顺手兼容一下——多平台切换时少踩一次坑。
 */
export async function parseStream(res: Response, hooks: ChatHooks = {}, t0 = Date.now()): Promise<ChatResult> {
  const out: ChatResult = { ...EMPTY, tool_calls: [] };
  let calls: Any[] = [];
  const usage: Usage = {};

  if (!res.body) {
    return { ...out, error: '响应没有 body（不是流）' };
  }

  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '';

  const handleLine = (raw: string) => {
    let line = raw.trim();
    if (!line) return;
    // OpenAI SSE：data: {...} / data: [DONE]
    if (line.startsWith('data:')) {
      line = line.slice(5).trim();
      if (!line || line === '[DONE]') return;
    }
    let j: Any;
    try {
      j = JSON.parse(line);
    } catch {
      return; // 半行、心跳、日志混入，一律忽略，不要因为一行脏数据打断整轮
    }
    if (j.done) {
      if (typeof j.prompt_eval_count === 'number') usage.prompt = j.prompt_eval_count;
      if (typeof j.eval_count === 'number') usage.eval = j.eval_count;
      if (typeof j.prompt_cache_count === 'number') usage.cache = j.prompt_cache_count;
    }
    // OpenAI 风格的 usage 字段
    if (j.usage && typeof j.usage === 'object') {
      if (typeof j.usage.prompt_tokens === 'number') usage.prompt = j.usage.prompt_tokens;
      if (typeof j.usage.completion_tokens === 'number') usage.eval = j.usage.completion_tokens;
    }
    const m = j.message || (j.choices && j.choices[0] && j.choices[0].delta) || null;
    if (!m) return;
    if (typeof m.thinking === 'string' && m.thinking) {
      out.thinking += m.thinking;
      hooks.onThink?.(m.thinking);
    }
    const t = typeof m.content === 'string' ? m.content : '';
    if (t) {
      out.content += t;
      stats.deltas++;
      hooks.onDelta?.(t);
    }
    if (Array.isArray(m.tool_calls) && m.tool_calls.length) {
      calls = m.tool_calls; // 整段替换：协议里是收尾一帧给全量
      hooks.onToolCalls?.(calls);
    }
  };

  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split('\n');
      buf = lines.pop() || '';
      for (const line of lines) handleLine(line);
      hooks.onTick?.();
    }
    if (buf.trim()) handleLine(buf);
  } catch (e: Any) {
    // abort 是用户按了停止，不算错误
    if (e && (e.name === 'AbortError' || (e.message || '').includes('aborted'))) {
      return { ...out, tool_calls: calls, usage, aborted: true };
    }
    stats.errors++;
    return { ...out, tool_calls: calls, usage, error: (e && e.message) || String(e) };
  }

  usage.ms = Date.now() - t0;
  stats.lastMs = usage.ms;
  hooks.onUsage?.(usage);
  return { ...out, tool_calls: calls, usage };
}

/** 发一次请求并把流读完。HTTP 非 2xx 也当作错误返回，不抛。 */
export async function chatOnce(req: ChatRequest): Promise<ChatResult> {
  stats.calls++;
  const t0 = Date.now();
  const hooks = req.hooks || {};
  try {
    const r = await fetch(req.url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal: req.signal,
      body: JSON.stringify(req.body)
    });
    if (!r.ok) {
      stats.errors++;
      return { ...EMPTY, error: `HTTP ${r.status}` };
    }
    return await parseStream(r, hooks, t0);
  } catch (e: Any) {
    if (e && (e.name === 'AbortError' || (e.message || '').includes('aborted'))) {
      return { ...EMPTY, aborted: true };
    }
    stats.errors++;
    return { ...EMPTY, error: (e && e.message) || String(e) };
  }
}

export interface RawInput {
  url: string;
  body: Any;
  signal?: AbortSignal;
  /** 开没开深度思考：没开就不收 thinking */
  wantThink: boolean;
  /** 会话气泡，正文/思考链/用量都写在它上面（老实现的副作用） */
  ai: Any;
  /** 每解析完一批行刷一次界面（legacy 的 updateLast） */
  onTick: () => void;
  /** 用量回写（legacy 的 ctxApplyUsage） */
  applyUsage: (prompt: number, evalCount: number, cache: number, ms: number) => void;
  model: string;
  /** 可注入，测试里时间可复现 */
  now?: () => number;
}

/**
 * 老实现原样搬过来（2026-12-12）：直接改 ai.content / ai.think / ai.meta，走回调而不是返回值。
 * 只在 `__DFY_LEGACY_CHAT` 打开时用 —— 两者差别在于它把"累计"和"渲染"揉在一起，
 * 而 parseStream 只解析、谁用谁自己累积。
 */
export async function rawOnce(o: RawInput): Promise<{ tool_calls: Any[]; stopped: boolean; error: string | null }> {
  const now = o.now || (() => Date.now());
  const ai = o.ai;
  let _toolCalls: Any[] = [];
  try {
    const r = await fetch(o.url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal: o.signal,
      body: JSON.stringify(o.body)
    });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const reader = (r.body as Any).getReader();
    const dec = new TextDecoder();
    let buf = '',
      _prompt = 0,
      _eval = 0,
      _cache = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split('\n');
      buf = lines.pop() || '';
      for (const line of lines) {
        if (!line.trim()) continue;
        try {
          const j = JSON.parse(line);
          // 末帧带真实用量：prompt_eval_count / eval_count / prompt_cache_count
          // （缓存命中只在云端有；本地 Ollama 不报，就保持 0 → 界面显示「—」）
          if (j.done) {
            if (typeof j.prompt_eval_count === 'number') {
              _prompt = j.prompt_eval_count;
              _eval = j.eval_count || 0;
            }
            if (typeof j.prompt_cache_count === 'number') _cache = j.prompt_cache_count;
            if (_prompt) {
              const _ms = now() - (ai._t0 || now());
              o.applyUsage(_prompt, _eval, _cache, _ms);
              ai.meta = { ctx: _prompt, out: _eval, cache: _cache, ms: _ms, model: o.model };
            }
          }
          if (j.message) {
            // 工具调用是收尾一帧整段下来的，直接替换（不追加）
            if (j.message.tool_calls && j.message.tool_calls.length) _toolCalls = j.message.tool_calls;
            if (j.message.thinking && o.wantThink) ai.think += j.message.thinking;
            if (j.message.content) ai.content += j.message.content;
          }
        } catch (e) {
          /* 半行/脏数据：忽略 */
        }
      }
      o.onTick();
    }
    return { tool_calls: _toolCalls, stopped: false, error: null };
  } catch (e: Any) {
    if (o.signal && o.signal.aborted) {
      ai.content += '\n\n*[已停止]*';
      return { tool_calls: [], stopped: true, error: null };
    }
    return { tool_calls: [], stopped: true, error: (e && e.message) || String(e) };
  }
}

/** 挂到 window 上给经典脚本用；legacy-app.js 拿不到就用自己的旧实现 */
export function installChat(): void {
  const w = window as Any;
  w.__dfyChat = {
    chatOnce,
    parseStream,
    rawOnce,
    stats,
    legacyOn: () => {
      try {
        return w.__DFY_LEGACY_CHAT === true || localStorage.getItem('dfy_chat_legacy') === '1';
      } catch {
        return w.__DFY_LEGACY_CHAT === true;
      }
    }
  };
}