# -*- coding: utf-8 -*-
"""大肥鱼统一语义安全门（dfy_guard）—— 阶段 1 收敛。

单一真相源
----------
* 风险规则表、高危 key、任务词正则、工具分级集合统一收在这里；
  `dfy_tools.analyze` 直接转调 `classify_tool`，判定口径与返回字段保持原样。
* `classify(channel, value)` 提供三个语义通道：
    - shell  : 命令行文本（pwsh / cmd / bash ...）
    - python : Python 代码文本
    - path   : 文件路径（额外识别可执行文件/脚本，与 open_path 口径一致）
  三个通道共用同一套 RISK_RULES，不再各自维护一份。
* `resolve_scope()` / `check_path()` 预留三档执行边界：
    - read-only           只读，不写文件
    - workspace-write     仅允许写 root 与 extra_roots 之内
    - danger-full-access  不限制
  阶段 1 只提供数据结构与查询接口，不改当前运行时行为（默认仍是旧策略 ask/auto/deny）。
"""
import json
import os
import re

# ---------------------------------------------------------------- 工具分级集合
DSH_READ_TOOLS = {
    "read", "read_file", "ls", "list_dir", "glob", "grep", "web_search", "web_fetch",
    "memory_search", "library_search", "library_read", "job_output", "job_list", "job_status",
    "pet_character", "pet_speak",
    "skill", "load_workspace_dependencies", "screenshot", "take_screenshot",
    "browser_use_tabs", "browser_use_snapshot", "browser_use_state", "browser_use_read",
    "browser_use_screenshot", "browser_use_pdf", "browser_use_downloads", "browser_use_requests",
    # 派发子代理本身不改文件；子代理内部的写/执行工具仍逐个走授权判定。
    "subagent", "swarm_ctl",
}
DSH_EXEC_TOOLS = {
    "run_code", "run_python", "pwsh", "bash", "shell", "terminal", "dsh_task", "skill_run",
    "exec", "command", "job_run",
}
TASK_LIKE_TOOLS = {"dsh_task", "skill_run", "swarm_task"}

# 兼容旧私有名（dfy_tools 里作为别名导出）
_DSH_READ_TOOLS = DSH_READ_TOOLS
_DSH_EXEC_TOOLS = DSH_EXEC_TOOLS
_TASK_LIKE_TOOLS = TASK_LIKE_TOOLS

# (key, label, regex, 是否高危)
RISK_RULES = [
    ("delete", "删除文件/目录",
     r"(?i)(?:^|[\s;|&(){}\[\]`\"'])(?:rm|rmdir|del|erase|remove-item|remove-itemproperty|unlink|rmtree|remove_dir|shutil\.rmtree|os\.remove|os\.unlink|os\.rmdir|fs\.rmSync|fs\.unlinkSync|fs\.rmdirSync|rd\s+/s)(?=[\s\"'$`;|&()\[\]{}]|$)", True),
    ("format", "格式化/清空磁盘",
     r"(?i)\b(?:format-volume|format\s+[a-z]:|diskpart|clear-disk|initialize-disk|wipefs|mkfs)\b", True),
    ("system", "关机/重启/修改启动项",
     r"(?i)\b(?:shutdown|restart-computer|stop-computer|reboot|poweroff|halt|bcdedit)\b", True),
    ("registry", "修改注册表/系统策略",
     r"(?i)\b(?:reg\s+(?:add|delete|import)|regedit|set-itemproperty|new-itemproperty|remove-itemproperty|set-executionpolicy|takeown|icacls|schtasks|sc\s+(?:delete|create|stop|config)|netsh)\b", True),
    ("uninstall", "安装/卸载程序或停止进程",
     r"(?i)\b(?:pip\s+uninstall|winget\s+uninstall|choco\s+uninstall|npm\s+uninstall\s+-g|npm\s+rm\s+-g|msiexec\s+/x|uninstall-package|remove-appxpackage|stop-process|taskkill|kill\s+-9|stop-service|set-service)\b", True),
    ("execute", "下载并执行脚本/命令",
     r"(?i)(?:invoke-expression|\|\s*iex\b|\|\s*(?:sh|bash|powershell|pwsh)\b|(?:curl|wget)\b[^\n|]*\|\s*(?:sh|bash)|msiexec\s+/i)", True),
    ("payment", "支付/转账/下单",
     r"(?i)(?:支付|付款|转账|汇款|提现|充值|购买|下单|paypal|alipay|wechat\s*pay|stripe|checkout|place\s*order|purchase|send\s*money|transfer\s+money)", True),
    ("credential", "凭据/账户修改",
     r"(?i)(?:\bnet\s+user\b|\bnet\s+localgroup\b|密码|password\s*=|api[_-]?key|secret|cookie|login\s+data|\\sam\b)", True),
    ("overwrite", "写入/覆盖或移动文件",
     r"(?i)(?:shutil\.(?:move|copy|copy2|copyfile)|os\.(?:rename|replace)|fs\.(?:renameSync|moveSync|copyFileSync)|(?<![A-Za-z])(?:move-item|rename-item|copy-item|set-content|add-content|out-file)(?![A-Za-z])|write_text|write_bytes|open\([^)]*['\"][wax][b+]?['\"])", False),
    ("network", "向外部发送/上传数据",
     r"(?i)(?:requests\.post|urllib\.request|http\.client|invoke-webrequest|invoke-restmethod|curl\s+[^\n]*-[dF]|wget\s+[^\n]*--post|send-mailmessage|smtp)", False),
    ("run_file", "运行本地脚本/安装包",
     r"(?i)(?:start-process|\.(?:msi|reg|bat|cmd|ps1)\b)", False),
]
TASK_WORD_RE = re.compile(
    r"(?i)(删除|清空|格式化|卸载|关机|重启|覆盖|批量替换|支付|付款|转账|汇款|提现|充值|下单|购买|确认支付|"
    r"delete|remove|uninstall|format|shutdown|reboot|payment|purchase|transfer)")
HIGH_KEYS = {"delete", "format", "system", "registry", "uninstall", "execute", "payment",
             "credential", "danger_word"}
PATH_EXEC_RE = re.compile(r"(?i)\.(?:exe|msi|bat|cmd|ps1|reg)\b")

# 兼容旧私有名
_RISK_RULES = RISK_RULES
_TASK_WORD_RE = TASK_WORD_RE
_HIGH_KEYS = HIGH_KEYS
_PATH_EXEC_RE = PATH_EXEC_RE

# 三档执行边界（阶段 1 预留，不改运行时行为）
SCOPE_MODES = ("read-only", "workspace-write", "danger-full-access")
SCOPE_DESCRIPTIONS = {
    "read-only": "只读：允许读取，不允许写入文件",
    "workspace-write": "工作区可写：仅允许写工作区根目录及附加目录之内",
    "danger-full-access": "完全放行：不限制读写范围",
}
CHANNELS = ("shell", "python", "path")
_CHANNEL_ALIASES = {
    "shell": "shell", "sh": "shell", "bash": "shell", "pwsh": "shell", "powershell": "shell",
    "cmd": "shell", "terminal": "shell", "command": "shell",
    "python": "python", "py": "python", "code": "python", "script": "python",
    "path": "path", "file": "path", "filepath": "path", "open_path": "path",
}


# ---------------------------------------------------------------- 文本提取
def args_text(args):
    """给展示/摘要用的文本（保持与旧 dfy_tools._args_text 一致）。"""
    if args is None:
        return ""
    if isinstance(args, str):
        return args
    try:
        return json.dumps(args, ensure_ascii=False, default=str)
    except Exception:
        return str(args)


def scan_text(args):
    """给危险规则扫描用的纯文本：取原始字符串再拼，避免 JSON 把换行转成 \\n 后
    让 os.remove / rm 这样的行首命令失去前面的空白边界。"""
    if args is None:
        return ""
    if isinstance(args, str):
        return args
    if isinstance(args, dict):
        return "\n".join(scan_text(v) for v in args.values())
    if isinstance(args, (list, tuple)):
        return "\n".join(scan_text(v) for v in args)
    return str(args)


def guess_level(name, tool=None):
    if tool and tool.get("level"):
        return str(tool["level"])
    n = str(name or "")
    if n in DSH_READ_TOOLS:
        return "read"
    if n in DSH_EXEC_TOOLS:
        return "exec"
    if n.startswith("browser_use_") or n in (
            "write", "write_file", "edit", "edit_file", "multi_edit", "str_replace_editor",
            "apply_patch", "open_path", "ppt_create", "docx_format", "generate_image",
            "create_file", "delete_file", "move_file"):
        return "write"
    return "write"


# 兼容旧私有名
_args_text = args_text
_scan_text = scan_text
_guess_level = guess_level


# ---------------------------------------------------------------- 语义判定
def _dedupe(tags, labels):
    tags2, labels2 = [], []
    for k, l in zip(tags, labels):
        if k not in tags2:
            tags2.append(k)
            labels2.append(l)
    return tags2, labels2


def _norm_channel(channel):
    ch = str(channel or "").strip().lower()
    if ch not in _CHANNEL_ALIASES:
        raise ValueError("未知语义通道：%r（支持 shell / python / path）" % (channel,))
    return _CHANNEL_ALIASES[ch]


def _match_rules(scan, path_extra=False):
    """同一套 RISK_RULES 匹配；path_extra 时追加可执行文件/脚本识别。"""
    tags, labels, reasons = [], [], []
    for key, label, pat, high in RISK_RULES:
        try:
            if re.search(pat, scan):
                tags.append(key)
                labels.append(label)
                if high:
                    reasons.append("命中高危规则：" + label)
        except Exception:
            continue
    if path_extra and PATH_EXEC_RE.search(scan or ""):
        tags.append("execute")
        labels.append("打开可执行文件/脚本")
        reasons.append("命中高危规则：打开可执行文件/脚本")
    return tags, labels, reasons


def classify(channel, value):
    """按通道判定一段文本/参数的风险。

    返回 {"channel","dangerous","tags","labels","reasons","summary"}。
    shell / python / path 三通道共用 RISK_RULES；path 额外识别可执行文件/脚本。
    """
    ch = _norm_channel(channel)
    scan = scan_text(value)
    tags, labels, reasons = _match_rules(scan, path_extra=(ch == "path"))
    tags2, labels2 = _dedupe(tags, labels)
    dangerous = any(k in HIGH_KEYS for k in tags2)
    summary = str(scan or "").replace("\r", " ").replace("\n", " ").strip()[:160]
    return {"channel": ch, "dangerous": dangerous, "tags": tags2, "labels": labels2,
            "reasons": reasons, "summary": summary}


def classify_tool(name, args=None, tool=None):
    """识别一次工具调用是不是危险操作（dfy_tools.analyze 的底层实现）。

    返回 {"level","dangerous","tags","labels","reasons","summary","label"}：
      level      read / write / exec（未知工具按 write 从严）
      dangerous  是否命中高危规则（auto 策略下也要弹授权）
    """
    level = guess_level(name, tool)
    n = str(name or "")
    txt = args_text(args)
    scan = scan_text(args)
    tags, labels, reasons = [], [], []
    if level != "read" or n in TASK_LIKE_TOOLS or n.startswith("browser_use_"):
        tags, labels, reasons = _match_rules(scan, path_extra=(n == "open_path"))
        # 交给工作区/技能的自然语言任务，以及浏览器点击输入，中文里的危险词也要拦
        if n in TASK_LIKE_TOOLS or (n.startswith("browser_use_") and level != "read"):
            if TASK_WORD_RE.search(scan):
                tags.append("danger_word")
                labels.append("任务描述包含危险动作")
                reasons.append("命中高危规则：任务描述包含危险动作")
    # 去重保序
    tags2, labels2 = _dedupe(tags, labels)
    dangerous = any(k in HIGH_KEYS for k in tags2)
    if n == "open_path" and "execute" in tags2:
        dangerous = True
    summary = ""
    if isinstance(args, dict):
        for k in ("command", "code", "script", "task", "path", "url", "query", "text"):
            v = args.get(k)
            if isinstance(v, str) and v.strip():
                summary = v.strip().replace("\r", " ").replace("\n", " ")[:160]
                break
    if not summary:
        summary = txt.replace("\r", " ").replace("\n", " ")[:160]
    return {
        "level": level, "dangerous": dangerous, "tags": tags2, "labels": labels2,
        "reasons": reasons, "summary": summary, "label": (tool or {}).get("label") or n,
    }


# ---------------------------------------------------------------- 执行边界（阶段 1 预留）
def resolve_scope(mode="workspace-write", root="", extra_roots=None):
    """把三档执行边界解析成结构化 scope（纯数据，不改运行时行为）。

    mode: read-only / workspace-write / danger-full-access
    root: 工作区根目录；extra_roots: 额外可写目录（字符串或可迭代）
    """
    m = str(mode or "").strip().lower()
    if m not in SCOPE_MODES:
        raise ValueError("未知执行边界：%r（支持 %s）" % (mode, " / ".join(SCOPE_MODES)))
    r = ""
    if isinstance(root, (str, os.PathLike)) and str(root).strip():
        r = os.path.abspath(os.path.expanduser(str(root).strip()))
    ex = []
    if extra_roots:
        if isinstance(extra_roots, (str, os.PathLike)):
            extra_roots = [extra_roots]
        for x in extra_roots:
            if isinstance(x, (str, os.PathLike)) and str(x).strip():
                ax = os.path.abspath(os.path.expanduser(str(x).strip()))
                if ax not in ex:
                    ex.append(ax)
    write_roots = ([r] if r else []) + [x for x in ex if x != r]
    return {
        "mode": m,
        "root": r,
        "extra_roots": ex,
        "write_roots": write_roots,
        "can_read": True,
        "can_write": m != "read-only",
        "full_access": m == "danger-full-access",
        "description": SCOPE_DESCRIPTIONS[m],
    }


def _is_under(path, root):
    if not root:
        return False
    try:
        p = os.path.normcase(os.path.abspath(path))
        r = os.path.normcase(os.path.abspath(root))
        return os.path.commonpath([p, r]) == r
    except Exception:
        return False


def check_path(path, scope=None, want="write"):
    """判断 path 在 scope 下是否允许 read / write。"""
    want = str(want or "write").strip().lower()
    if want not in ("read", "write"):
        raise ValueError("want 只能是 read 或 write：%r" % (want,))
    s = scope or resolve_scope()
    if s.get("full_access"):
        return True
    if want == "read":
        return True
    if not s.get("can_write", True) or s.get("mode") == "read-only":
        return False
    p = str(path or "").strip()
    if not p:
        return False
    p = os.path.expanduser(p)
    root = s.get("root") or ""
    if not os.path.isabs(p):
        p = os.path.join(root, p) if root else os.path.abspath(p)
    ap = os.path.abspath(p)
    roots = s.get("write_roots")
    if roots is None:
        roots = ([root] if root else [])
    for r in roots:
        if _is_under(ap, r):
            return True
    return False


def describe_scope(scope=None):
    """给系统提示词/界面展示的一行边界说明（阶段 1 仅提供，不接入提示词）。"""
    s = scope or resolve_scope()
    if s.get("mode") == "danger-full-access":
        return "执行边界：danger-full-access（不限制读写）"
    if s.get("mode") == "read-only":
        return "执行边界：read-only（只读，不写文件）"
    roots = s.get("write_roots") or []
    return "执行边界：workspace-write（可写目录：%s）" % ("；".join(roots) if roots else "（未设置根目录）")