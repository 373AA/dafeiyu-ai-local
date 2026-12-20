/**
 * dfy-pdf-form —— PDF 表单域枚举与填写。
 *
 * 为什么自写：插件市场里没有「填现成 PDF 表单」的现成件（dsh-office-to-pdf 只负责
 * 把 docx/pptx 导出成 PDF，不动 AcroForm）。随包 Python 又不带任何 PDF 库，
 * 所以 pypdf 单独装在 G:\dafeiyu_v2\data\pdf-kit，用 PYTHONPATH 挂上去，
 * 不动随包 runtime 的 site-packages。
 *
 * 两个工具：
 *   pdf_form_fields  先把字段名/类型/当前值/选项/开关状态列出来
 *   pdf_fill_form    按字段名填值；不认识的字段名会报错并回全部已知字段名
 *
 * 显式不做的：中文 flatten。pypdf 的 flatten 用域自带字体（标准 14 号）画外观，
 * 中文必然变 ??，所以 flatten 只在纯 ASCII 时放行，中文直接报错让模型改走
 * 「阅读器打印为 PDF」，不做一份看着成功其实乱码的文件。
 */
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { isAbsolute, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { defineTool } from "@deepseek-ai/dsh-tools";

export const name = "dfy-pdf-form";
export const inject = ["tools"];

const PYTHON = "G:\\dafeiyu_v2\\data\\engine\\resources\\runtime\\primary-runtime\\dependencies\\python\\python.exe";
const PDF_KIT = "G:\\dafeiyu_v2\\data\\pdf-kit";
// 脚本跟插件放一起（_sync_fork 会把 tools/dfy_pdf_form.py 拷进 lib/），
// 这样换盘、换机只要 profile 在就能跑，不依赖仓库路径。
const SCRIPT = fileURLToPath(new URL("./dfy_pdf_form.py", import.meta.url));

function absPath(p) {
  return isAbsolute(p) ? p : resolve(process.cwd(), p);
}

function runPython(args) {
  return new Promise((resolvePromise, reject) => {
    const child = spawn(PYTHON, [SCRIPT, ...args], {
      windowsHide: true,
      env: { ...process.env, PYTHONPATH: PDF_KIT, PYTHONIOENCODING: "utf-8" },
    });
    let out = "";
    let err = "";
    child.stdout.on("data", (d) => { out += d.toString("utf8"); });
    child.stderr.on("data", (d) => { err += d.toString("utf8"); });
    child.on("error", reject);
    child.on("close", (code) => {
      const text = out.trim();
      if (!text) {
        reject(new Error(`pdf 工具没有输出（exit ${code}）：${err.trim().slice(0, 400)}`));
        return;
      }
      try {
        resolvePromise(JSON.parse(text));
      } catch {
        reject(new Error(`pdf 工具输出不是 JSON（exit ${code}）：${text.slice(0, 400)}`));
      }
    });
  });
}

const FIELDS_SCHEMA = {
  type: "object",
  additionalProperties: false,
  properties: {
    ok: { type: "boolean", required: true },
    pdf: { type: "string" },
    pages: { type: "number" },
    hasForm: { type: "boolean" },
    count: { type: "number" },
    fields: { type: "array", items: { type: "object", additionalProperties: true } },
    hint: { type: "string" },
    error: { type: "string" },
  },
};

const FILL_SCHEMA = {
  type: "object",
  additionalProperties: false,
  properties: {
    ok: { type: "boolean", required: true },
    out: { type: "string" },
    bytes: { type: "number" },
    flatten: { type: "boolean" },
    applied: { type: "object", additionalProperties: true },
    missing: { type: "array", items: { type: "string" } },
    unknown: { type: "array", items: { type: "string" } },
    knownFields: { type: "array", items: { type: "string" } },
    note: { type: "string" },
    hint: { type: "string" },
    error: { type: "string" },
  },
};

const render = (_args, value) => [{
  type: "text",
  text: JSON.stringify(value, void 0, 2),
}];

export function apply(ctx) {
  ctx.effect(() => {
    const offFields = ctx.tools.register(defineTool({
      name: "pdf_form_fields",
      description:
        "List the AcroForm fields of an existing PDF: full field names, types (text/checkbox/radio/choice), current values, dropdown options, on-states, required/readOnly. Run this before pdf_fill_form to learn the real field names. Does not create forms; use the PDF skill for generating PDFs.",
      parameters: {
        path: { type: "string", required: true, description: "Absolute path of the PDF file." },
      },
      output: { schema: FIELDS_SCHEMA, render },
      async execute({ path }) {
        const p = absPath(path);
        if (!existsSync(p)) throw new Error(`PDF 不存在：${p}`);
        return runPython(["fields", p]);
      },
      presentCall: ({ path }) => [{ type: "text", text: `枚举表单字段：${path}` }],
    }));

    const offFill = ctx.tools.register(defineTool({
      name: "pdf_fill_form",
      description:
        "Fill an existing PDF's AcroForm fields by field name. Values: string for text/choice, true/false for checkbox (mapped to the field's own on-state). Unknown field names fail loudly and return the list of valid names. flatten merges values into the page and removes the fields, but only supports ASCII text - for Chinese values omit flatten and the values stay in the fields for the reader to render.",
      parameters: {
        path: { type: "string", required: true, description: "Absolute path of the source PDF." },
        values: {
          type: "object",
          additionalProperties: true,
          required: true,
          description: 'Field name to value map, e.g. {"inspector": "张伟", "need_follow": true}.',
        },
        outPath: { type: "string", description: "Output PDF path. Defaults to <source>_filled.pdf next to the source." },
        flatten: { type: "boolean", description: "Only for ASCII values: merge into page content and drop the form fields." },
      },
      output: { schema: FILL_SCHEMA, render },
      async execute({ path, values, outPath, flatten }) {
        const p = absPath(path);
        if (!existsSync(p)) throw new Error(`PDF 不存在：${p}`);
        const args = ["fill", p, "--values", JSON.stringify(values ?? {})];
        if (outPath) args.push("--out", absPath(outPath));
        if (flatten) args.push("--flatten");
        return runPython(args);
      },
      presentCall: ({ path, values }) =>
        [{ type: "text", text: `填 PDF 表单：${path}（${Object.keys(values ?? {}).length} 个字段）` }],
    }));

    return () => { offFields?.(); offFill?.(); };
  });
}