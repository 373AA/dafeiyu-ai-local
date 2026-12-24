/**
 * dfy-memory-search —— 工作任务内核的主动记忆检索（M3 / #45）。
 *
 * 背景：DSH 工作内核按拍板不挂回 OV 全量 MCP 工具（mcpEnabled=false），但任务
 * 过程中要能主动翻长期记忆（画像 / 偏好 / DSH 工作区结论）。这条线由主程序侧
 * 只读端点承接：本插件只负责把请求打到 127.0.0.1:11439/api/memory/search，
 * 检索函数在主进程里复用 memory_search（向量排序 + 字面兜底），本端不 import
 * 主程序、不读写记忆库。
 *
 * 工具：
 *   memory_search(query, scope?, topK?)
 *     query  要找的关键词，如「液冷机房」「Revit 课程」
 *     scope  all（默认）/ dsh（只翻 DSH 工作区）/ global（只翻全局）
 *     topK   返回条数，默认 8，上限 20
 *
 * 显式不做：记忆的写入 / 修改 / 删除——那是主对话提炼与记忆面板的事，工作内核
 * 手里只有只读检索，最坏结果是查不到，不会把记忆改坏。
 */
import http from "node:http";
import { defineTool } from "@deepseek-ai/dsh-tools";

export const name = "dfy-memory-search";
export const inject = ["tools"];

const API_BASE = process.env.DFY_MEM_API_BASE || "http://127.0.0.1:11439";
const REQUEST_TIMEOUT = 12000;

function httpGet(url) {
  return new Promise((resolvePromise, reject) => {
    const req = http.get(url, { timeout: REQUEST_TIMEOUT }, (res) => {
      let out = "";
      res.on("data", (d) => { out += d.toString("utf8"); });
      res.on("end", () => {
        try {
          resolvePromise({ status: res.statusCode, body: JSON.parse(out || "{}") });
        } catch {
          reject(new Error(`记忆端点返回不是 JSON（status ${res.statusCode}）：${out.slice(0, 200)}`));
        }
      });
    });
    req.on("error", reject);
    req.on("timeout", () => {
      req.destroy(new Error("记忆端点请求超时（12s）"));
    });
  });
}

const OUT_SCHEMA = {
  type: "object",
  additionalProperties: false,
  properties: {
    ok: { type: "boolean", required: true },
    items: { type: "array", items: { type: "object", additionalProperties: true } },
    total: { type: "number" },
    dsh_total: { type: "number" },
    error: { type: "string" },
  },
};

const render = (_args, value) => [{
  type: "text",
  text: JSON.stringify(value, void 0, 2),
}];

export function apply(ctx) {
  ctx.effect(() => {
    const off = ctx.tools.register(defineTool({
      name: "memory_search",
      description:
        "Search your own long-term memory (profile, preferences, conclusions saved in the DSH workspace). "
        + "Call this when the task needs the user's background, something agreed earlier, or notes left in the workspace. "
        + "Do not answer from impression. Returns matching memory items with their original text, "
        + "a date field (YYYY-MM-DD when it was recorded; empty for legacy migrated items) and ts. "
        + "If two returned items conflict about the same fact, trust the one with the newer date/ts; "
        + "superseded items are already excluded.",
      parameters: {
        query: { type: "string", required: true, description: "Keywords to look up, e.g. \"液冷机房\", \"Revit 课程\"." },
        scope: { type: "string", description: "all (default) / dsh (workspace only) / global (global only)." },
        topK: { type: "number", description: "Number of items to return. Default 8, max 20." },
      },
      output: { schema: OUT_SCHEMA, render },
      async execute({ query, scope, topK }) {
        const q = String(query || "").trim();
        if (!q) throw new Error("query 不能为空");
        const sc = ["all", "dsh", "global"].includes(String(scope || "")) ? scope : "all";
        let k = 8;
        if (topK !== undefined && topK !== null && topK !== "") {
          k = Math.max(1, Math.min(20, Number(topK) || 8));
        }
        const url = `${API_BASE}/api/memory/search`
          + `?query=${encodeURIComponent(q)}`
          + `&scope=${encodeURIComponent(sc)}`
          + `&topK=${k}`;
        const { status, body } = await httpGet(url);
        if (status !== 200 || !body || body.ok === false) {
          throw new Error(body?.error || `记忆端点返回错误（status ${status}）`);
        }
        return body;
      },
      presentCall: ({ query, scope }) =>
        [{ type: "text", text: `检索长期记忆：${query}（scope=${scope || "all"}）` }],
    }));

    return () => { off?.(); };
  });
}
