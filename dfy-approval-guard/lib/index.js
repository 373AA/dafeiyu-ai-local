/**
 * dfy-approval-guard —— 大肥鱼工作内核的「需授权」闸门。
 *
 * DSH 工作模式本身是 danger-full-access，没有人工审批通道；这里在
 * `tools/pre-execute` 阶段把每一次写/执行类工具调用回连主界面（11439
 * /api/tool/ask），由 Python 侧统一的危险规则判定：
 *   - 只读工具本地直接放行，不走 HTTP
 *   - 常规写/执行：策略 auto 放行、ask 弹授权、deny 拒绝
 *   - 删除/格式化/关机/注册表/卸载/下载执行/支付等高危动作：即使 auto 也弹授权
 *   - 主界面拒绝、超时、服务不可达：一律拒绝（fail closed）
 *
 * 把风险规则集中在 Python 的 dfy_tools.analyze/decide 里，避免两边
 * 规则漂移；这个插件只负责转发和把决定翻译成 DSH 的 pre-execute 结果。
 */

export const name = "dfy-approval-guard";
export const inject = ["tools"];

const ENDPOINT = process.env.DFY_TOOL_ASK_URL || "http://127.0.0.1:11439/api/tool/ask";
const FETCH_TIMEOUT_MS = Number(process.env.DFY_TOOL_ASK_TIMEOUT_MS || 95000);

const READ_ONLY = new Set([
  "read", "read_file", "ls", "list_dir", "glob", "grep",
  "web_search", "web_fetch", "memory_search",
  "job_output", "job_list", "job_status",
  "pet_character", "pet_speak", "skill", "load_workspace_dependencies",
  "screenshot", "take_screenshot",
  "browser_use_tabs", "browser_use_snapshot", "browser_use_state",
  "browser_use_read", "browser_use_screenshot", "browser_use_pdf",
  "browser_use_downloads", "browser_use_requests",
  // 0.3.0 交互/会话内工具：本身不碰文件或命令；ask_user_question / exit_plan_mode
  // 的确认就是用户问答本身，再套一层授权闸门会死锁；present 只登记交付文件。
  "ask_user_question", "present", "exit_plan_mode",
  "todo_write", "get_goal", "create_goal", "update_goal", "clear_goal",
  // subagent 本身只负责派发；子代理内部真正的写/执行工具仍会各自过授权闸门，
  // 这里放行父代理的派发动作，避免每次派子代理都弹一次无意义的授权。
  "subagent",
]);

async function askMain(exec) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), FETCH_TIMEOUT_MS);
  try {
    const payload = {
      source: "dsh",
      name: String(exec?.name || ""),
      args: (exec && exec.arguments && typeof exec.arguments === "object")
        ? exec.arguments
        : {},
      callId: String(exec?.callId || ""),
      parent: String(exec?.parent?.name || ""),
    };
    const res = await fetch(ENDPOINT, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: ctl.signal,
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } finally {
    clearTimeout(timer);
  }
}

export function apply(ctx) {
  ctx.effect(function* () {
    yield ctx.on("tools/pre-execute", async (exec, next) => {
      const tool = String(exec?.name || "");
      if (!tool) return next();
      // PTC 模式的外层 run_code 只是编排壳，内层每个 tools.xxx 调用会各自进 pre-execute
      if (tool === "run_code" && !exec.parent) return next();
      if (READ_ONLY.has(tool)) return next();

      let r;
      try {
        r = await askMain(exec);
      } catch (e) {
        const msg = e && e.message ? e.message : String(e);
        return {
          kind: "deny",
          reason: `需要用户授权，但主界面授权服务不可用（${msg}），为了安全已拒绝`,
        };
      }
      if (r && r.decision === "allow") return next();
      const why = (r && (r.reason || r.rule)) || "用户拒绝或授权服务未响应";
      return { kind: "deny", reason: `需要用户授权：${why}` };
    }, { prepend: true });
  });
}