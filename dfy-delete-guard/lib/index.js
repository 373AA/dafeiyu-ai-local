/**
 * dfy-delete-guard —— 大肥鱼工作区的「删除阈值判定」硬闸门。
 *
 * 参考 DeepSeek Harness 官方 dsh-experimental-auto-review 的分级思路
 * （low=本会话自产的精确清理可直接删；medium=对既有对象的不可逆删除
 * 要显式授权；high=硬拒），但大肥鱼工作模式没有人工审批通道
 * （approval: never），所以把 medium 一档换成「改道回收站」：
 *
 *   L0 临时目录（%TEMP%、probe-*、tmp-*、.dfy-tmp）：允许按原命令删，硬删无所谓
 *   L1 其他任何路径：拦下，要求改用 dfy-trash（进回收站，可恢复）
 *   L2 拿不到确切目标的删除（管道、变量、通配）：拦下，要求逐条列路径走 dfy-trash
 *
 * 这样「正在写入代码时被打断删除」这一类风险直接消失：内核手里没有
 * 不可逆删除这个动作，最坏结果是文件进了回收站。
 *
 * 只拦删除，不拦写入；写入侧的风险交给 git 和用户自己的备份习惯。
 */
import { statSync, appendFileSync, mkdirSync } from "node:fs";
import { dirname } from "node:path";

export const name = "dfy-delete-guard";
export const inject = ["tools"];

const LOG = "G:\\dafeiyu_v2\\cache\\delete-guard.log";

/** 回收站删除器。用绝对路径，不依赖子进程的 PATH 继承。 */
const TRASH = "G:\\dafeiyu_v2\\bin\\dfy-trash.cmd";
const trashCall = (p) => `& '${TRASH}' "${p}"`;

/** 允许直接硬删的临时区。命中即放行。 */
const TEMP_ZONES = [
  /\\AppData\\Local\\Temp\\/i,
  /\\probe-del\\/i,
  /[\\/]probe-[^\\/]*[\\/]/i,
  /[\\/]tmp-[^\\/]*[\\/]/i,
  /[\\/]\.dfy-tmp[\\/]/i,
  /[\\/]dfy_sdk_probe[\\/]/i,
];

/** 删除动作的触发词。前面必须是命令分隔符或行首，避免误伤 Get-ChildItem 之类。 */
const DELETE_VERB = /(?:^|[\s;|&(){}\[\]`])(Remove-Item|rmdir|rd|del|erase|rm)(?=[\s"']|$)/i;

/** 只在这些工具的 arguments 里找命令行。 */
const SHELL_TOOLS = new Set(["pwsh", "bash", "shell", "terminal"]);

/** 动词本身与开关，不作为删除目标。 */
const NOT_TARGET = /^(?:-.*|\/[A-Za-z]{1,3}|Remove-Item|rmdir|rd|del|erase|rm|cmd|powershell|pwsh|bash|sh)$/i;

function log(line) {
  try {
    mkdirSync(dirname(LOG), { recursive: true });
    appendFileSync(LOG, new Date().toISOString() + " " + line + "\n", "utf8");
  } catch {
    /* 日志失败不影响拦截 */
  }
}

/** 把命令按分隔符切成子句，只保留含删除动词的。 */
function deleteClauses(cmd) {
  return cmd
    .split(/\r?\n|;|\|\||&&|\|/)
    .map((s) => s.trim())
    .filter((s) => s && DELETE_VERB.test(s));
}

/** 从一个子句里抠出待删目标（引号优先，其次裸 token），过滤开关与动词。 */
function targetsOf(clause) {
  const out = [];
  const re = /"([^"]+)"|'([^']+)'|([^\s"'`;|&)<>]+)/g;
  let m;
  while ((m = re.exec(clause)) !== null) {
    const tok = m[1] ?? m[2] ?? m[3] ?? "";
    if (!tok) continue;
    if (NOT_TARGET.test(tok)) continue;
    out.push(tok);
  }
  return out;
}

/** 命令里有没有"删到哪里不确定"的写法。 */
function vagueTarget(cmd) {
  return /Remove-Item[^;|&]*(?:\$\w+|\*|\?)/i.test(cmd)
    || /\|\s*(?:Remove-Item|del|rm)\b/i.test(cmd)
    || /Get-ChildItem[^;|&]*\|[^;|&]*(?:Remove-Item|del|rm)\b/i.test(cmd);
}

function inTempZone(p) {
  return TEMP_ZONES.some((re) => re.test(p));
}

/** 返回拒绝文案；返回 undefined 表示放行。 */
export function check(exec) {
  const tool = exec?.name;
  if (typeof tool !== "string") return undefined;
  if (!SHELL_TOOLS.has(tool)) return undefined;

  const args = exec.arguments;
  if (!args || typeof args !== "object") return undefined;
  const cmd = typeof args.command === "string" ? args.command
    : typeof args.script === "string" ? args.script
      : typeof args.code === "string" ? args.code
        : "";
  if (!cmd || !DELETE_VERB.test(cmd)) return undefined;
  if (/\bdfy-trash\b/i.test(cmd)) return undefined; // 走回收站的调用本身放行

  const clauses = deleteClauses(cmd);
  if (clauses.length === 0) return undefined;

  const targets = [];
  let vague = false;
  for (const c of clauses) {
    if (vagueTarget(c)) vague = true;
    for (const t of targetsOf(c)) if (!targets.includes(t)) targets.push(t);
  }
  if (targets.length === 0) vague = true;

  if (vague) {
    const msg =
      "删除被拦下：这条命令的删除目标不是确定路径（管道 / 变量 / 通配）。"
      + `请先列出确切路径，再逐条用回收站删除，例如：${trashCall("<绝对路径>")}。`
      + "如果目标正在被本任务写入或刚改过，先停下来说明，不要删。";
    log(`DENY(vague) tool=${tool} cmd=${cmd.slice(0, 200)}`);
    return msg;
  }

  const bad = targets.filter((t) => !inTempZone(t));
  if (bad.length === 0) return undefined; // 全在临时区，放行

  const first = bad[0];
  const verb = DELETE_VERB.exec(clauses[0])?.[1] ?? "删除命令";
  const msg =
    `删除被拦下：${first} 不在临时目录里，禁止用 ${verb} 直接抹掉。`
    + `删除一律走回收站，请改用这条命令（可恢复；多个路径可一次给多个参数）：${trashCall(first)}`
    + " 如果是正在写入或刚改过的文件，先停下来说明，不要删。";
  log(`DENY(path) tool=${tool} targets=${bad.join("|")}`);
  return msg;
}

export function apply(ctx) {
  ctx.effect(() =>
    ctx.tools.guard((exec) => check(exec)),
  );
}
