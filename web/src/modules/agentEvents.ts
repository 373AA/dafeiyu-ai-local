// 后端 agent 循环推上来的事件 → 界面上该长什么样。
//
// 这段是"顺序敏感区"：工具调用必须按 user → assistant(tool_calls) → tool → 回答 的顺序
// 插进 msgs，错一位下一轮把 role:"tool" 发上去模型就不认。以前它和渲染、会话状态
// 挤在 legacy 的 __dfyOnAgent 里，改一个字段都要读 60 行；现在拆成纯数据操作，
// 状态（当前气泡、序号、待回填队列）仍由 legacy 持有，模块通过宿主读写。
//
// 七个事件：delta / run / result / skip / deny / meta / done / error。

/* eslint-disable @typescript-eslint/no-explicit-any */
type Any = any;

export type AgentHost = {
  /** 当前正在写的气泡（没有就返回 null，事件直接丢弃） */
  cur: () => Any;
  /** 会话消息数组（同一个引用，模块就地 splice） */
  msgs: () => Any[];
  /** 单调序号，用于生成 tool_call_id */
  bumpSeq: () => number;
  /** 已发出但还没回填结果的工具行队列 */
  queue: () => Any[];
  ctxApplyUsage: (prompt: number, evalCount: number, cached: number, ms: number) => void;
  /** legacy 的节流渲染（90ms） */
  agRender: () => void;
  model: () => string;
  /** 可注入，测试里用固定时间保证 id 可复现 */
  now: () => number;
};

export const stats = { events: 0, deltas: 0, runs: 0, results: 0, skips: 0, denies: 0, metas: 0, dones: 0, errors: 0, warns: 0 };

export function handle(kind: string, data: Any, h: AgentHost): void {
  data = data || {};
  stats.events++;
  const ai = h.cur();
  if (!ai) return;
  const msgs = h.msgs();
  try {
    if (kind === 'delta') {
      stats.deltas++;
      if (data.text) {
        ai.content = (ai.content || '') + data.text;
      }
      return;
    }
    if (kind === 'run') {
      stats.runs++;
      const seq = h.bumpSeq();
      const name = String(data.name || '工具');
      const args = data.args || {};
      const id = 'dfy_call_' + h.now() + '_' + seq;
      const row = { role: 'tool', tool_name: name, tool_call_id: id, content: '', ts: h.now(), state: 'run', rule: String(data.rule || ''), why: String(data.why || ''), tool_args: args };
      // 插在当前回答之前：历史顺序必须是 user → assistant(tool_calls) → tool → 回答，
      // 否则下一轮把 role:"tool" 发上去，模型会说"找不到对应的调用"。
      const at = Math.max(0, msgs.length - 1);
      msgs.splice(
        at,
        0,
        {
          role: 'assistant',
          content: '',
          tool_calls: [{ id: id, type: 'function', function: { name: name, arguments: JSON.stringify(args) } }],
          ts: h.now()
        },
        row
      );
      h.queue().push(row);
    } else if (kind === 'result') {
      stats.results++;
      const row = h.queue().shift();
      if (row) {
        row.state = data.ok === false ? 'err' : 'ok';
        row.content = String(data.content || '') || '（工具执行完成，但没有输出）';
      }
    } else if (kind === 'skip') {
      // 两种情况都走 skip：同一工具同参数重复（reason 空）、或本轮工具时间到上限（reason=budget）
      stats.skips++;
      const name = String(data.name || '工具');
      const content =
        String(data.reason || '') === 'budget'
          ? '这一轮工具时间到上限了，这一步没执行；模型直接接着收尾回答。'
          : '这一步和前面完全相同，跳过没重复执行。';
      const at = Math.max(0, msgs.length - 1);
      msgs.splice(at, 0, {
        role: 'tool',
        tool_name: name,
        tool_call_id: 'dfy_skip_' + h.now() + '_' + h.bumpSeq(),
        content,
        ts: h.now(),
        state: 'ok',
        tool_args: data.args || {}
      });
    } else if (kind === 'deny') {
      stats.denies++;
      const name = String(data.name || '工具');
      const at = Math.max(0, msgs.length - 1);
      msgs.splice(at, 0, {
        role: 'tool',
        tool_name: name,
        tool_call_id: 'dfy_deny_' + h.now() + '_' + h.bumpSeq(),
        content: '按当前工具策略（tools_policy.json）没有放行，这一步没执行。',
        ts: h.now(),
        state: 'deny',
        rule: String(data.rule || ''),
        why: String(data.why || ''),
        tool_args: data.args || {}
      });
    } else if (kind === 'meta') {
      stats.metas++;
      h.ctxApplyUsage(data.prompt_eval_count || 0, data.eval_count || 0, data.prompt_cache_count || 0, data.ms || 0);
      if (ai) ai.meta = { ctx: data.prompt_eval_count || 0, out: data.eval_count || 0, ms: data.ms || 0, model: h.model() };
    } else if (kind === 'done') {
      stats.dones++;
      if (!(ai.content || '').trim() && data.answer) ai.content = data.answer;
      // 查两个写法：「步数上限」是本函数自己追加的文案，而前端 pump（tools.ts）追加的是「N 步上限」，
      // 后者不含「步数上限」四个字。两边都查一遍，跨路径重复推 done 时才不会叠加两条提示。
      const _c = ai.content || '';
      if (data.stopped === 'max_steps' && _c.indexOf('步上限') < 0 && _c.indexOf('步数上限') < 0)
        ai.content = (ai.content || '') + '\n\n（工具调用到了步数上限，先停在这里。要接着做就跟我说一声。）';
      ai.pending = false;
      // 后端这轮跑完会把完整 messages（含 role:"tool" 与 tool_call_id）一起交回来。
      // 存一份给验收探针查：少一条 tool 消息，下一轮模型就会说「找不到对应的调用」。
      if (Array.isArray((data as any).messages) && (data as any).messages.length)
        (window as any).__dfyLastMessages = (data as any).messages;
      // agent 路径不经过 send()，记忆提炼得在这里补一刀（legacy-app.js 里定义、带去重）
      try {
        const R = (window as any).__dfyReflectOnce;
        if (typeof R === 'function') {
          const inDsh = (window as any).__dfyInDsh && (window as any).__dfyInDsh();
          R(inDsh ? 'dsh' : '');
        }
      } catch (e) {
        /* 提炼失败不影响这轮 */
      }
    } else if (kind === 'error') {
      stats.errors++;
      // 模型中途挂了：先把它已经说出口的话留下，再补错误，最后必须把 pending 放掉。
      // 只写错误不放开 pending，气泡会永远停在「正在输入」——错一次就卡死一个气泡。
      if (!(ai.content || '').trim() && data.answer) ai.content = String(data.answer);
      ai.content = (ai.content || '') + (ai.content ? '\n\n' : '') + '⚠️ 错误：' + (data.error || '未知错误');
      ai.pending = false;
    }
  } catch (e) {
    stats.warns++;
    console.warn('[agent] 事件处理出错', kind, e);
  }
  h.agRender();
}

export function install(): void {
  const w = window as unknown as Record<string, any>;
  w.__dfyAgentEvents = {
    handle,
    stats,
    legacyOn: () => {
      try {
        return w.__DFY_LEGACY_AGEV === true || localStorage.getItem('dfy_agev_legacy') === '1';
      } catch {
        return w.__DFY_LEGACY_AGEV === true;
      }
    }
  };
}