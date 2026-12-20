# -*- coding: utf-8 -*-
"""大肥鱼 工具注册表 —— 后端单一真相源。

为什么要有这个文件
------------------
前端 `web/src/modules/tools.ts` 里那份 TOOLS 只是副本：一旦两边的名字、参数、
风险级别不一致，模型要的 tool 就会执行不到，而且从界面上几乎看不出来。
这里把 名字 / 说明 / 参数 schema / 风险级别 / 超时 / 审批策略 全部收在一处：

    前端  window.expose 的 tool_schemas()  <- 同一份
    后端  agent 循环（dfy_agent.py）        <- 同一份

约定
----
* name 必须和 cloud_proxy.py 透传的 tool_calls[].function.name 完全一致，别改名。
* level：read 只读（默认不询问）/ exec 跑代码 / write 落地写文件、开程序。
* 真正的执行器由宿主注入：execute(name, args, impls)，impls[name] 是
  callable(args: dict) -> str | dict。宿主不注入时用 default_impls()（纯标准库，
  够跑通、够测试；生产里用大肥鱼AI.py 里那几个更胖的实现）。
"""
import json
import os
import re
import threading
import time

# ---------------------------------------------------------------- 工具清单

TOOLS = [
    {
        "name": "read_file",
        "label": "读文件",
        "desc": "读取这台电脑上的文本文件（txt/md/py/json/csv/代码等，也支持 PDF 前 20 页）。用户提到具体文件时用它。",
        "level": "read",
        "timeout": 20,
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件的绝对路径，例如 C:\\Users\\me\\Desktop\\笔记.txt"}
            },
            "required": ["path"],
        },
    },
    {
        "name": "list_dir",
        "label": "列目录",
        "desc": "列出某个目录下的文件和文件夹。不传路径就列桌面。用户问“我桌面有什么”“这个文件夹里都有啥”时用它。",
        "level": "read",
        "timeout": 20,
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "目录绝对路径，可省略（默认桌面）"}
            },
        },
    },
    {
        "name": "web_search",
        "label": "联网搜索",
        "desc": "联网搜索最新的网页信息。需要时效性内容（新闻、价格、今天的事）时用它，不要靠记忆编。",
        "level": "read",
        "timeout": 30,
        "params": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "搜索关键词"}},
            "required": ["query"],
        },
    },
    {
        "name": "run_python",
        "label": "跑代码",
        "desc": "在这台电脑上执行一小段 Python，用来自动化处理文件、算数、批量改名这类活。用户明确要“帮我跑一下”再用。临时产物一律写 G:\\dafeiyu_v2\\data\\.dfy-tmp（不要自己拿用户名拼 C:\\Users\\xxx）。",
        "level": "exec",
        "timeout": 40,
        "params": {
            "type": "object",
            "properties": {"code": {"type": "string", "description": "要执行的 Python 代码"}},
            "required": ["code"],
        },
    },
    {
        "name": "memory_search",
        "label": "查记忆",
        "desc": "翻自己的长期记忆。用户问「我之前跟你说过什么」「工作任务里定过什么」「把 DSH 那边的记忆调出来」时用它，不要凭印象答。scope 可选 all（默认）/ dsh（只翻 DSH 工作区）/ global（只翻全局）/ proj:<id>（只翻某个项目的记忆，id 取自当前项目上下文）",
        "level": "read",
        "timeout": 10,
        "params": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "要找的内容关键词，比如「液冷机房」「Revit 课程」"},
                "scope": {"type": "string", "description": "all / dsh / global / proj:<id>，默认 all；proj: 后跟项目 id（如 proj:abc123）"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "library_search",
        "label": "查资料库",
        "desc": "检索用户放进「资料库」的文档（pdf/word/excel/ppt/文本，按内容片段+文件名+语义混合召回；必要时附带跨片段联想命中）。用户问“资料库里有没有…”“我之前放进去的那份文档怎么说的”时用它；返回片段和 rel（资料库内相对路径），要读更多用 library_read。",
        "level": "read",
        "timeout": 15,
        "params": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "要找的内容，用自然语言或关键词都行，比如「差旅费报销标准」「机房碰撞检查」"},
                "top": {"type": "integer", "description": "返回几条片段，默认 6，最多 12"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "library_read",
        "label": "读资料库",
        "desc": "按 library_search 返回的 rel 读资料库文档正文（支持 txt/md/代码/pdf/docx/xlsx/pptx 抽取正文）。长文档分段读，用 offset 续读。",
        "level": "read",
        "timeout": 15,
        "params": {
            "type": "object",
            "properties": {
                "rel": {"type": "string", "description": "资料库内相对路径（library_search 结果里的 rel，比如 差旅报销管理办法.docx）"},
                "offset": {"type": "integer", "description": "从第几个字符开始读，默认 0"},
                "chars": {"type": "integer", "description": "读多少字，默认 4000，范围 200–8000"},
            },
            "required": ["rel"],
        },
    },
    {
        "name": "take_screenshot",
        "label": "截屏",
        "desc": "截取当前屏幕，用户问“我屏幕上这是什么”或需要看界面状态时用。",
        "level": "read",
        "timeout": 25,
        "params": {"type": "object", "properties": {}},
    },
    {
        "name": "open_path",
        "label": "打开",
        "desc": "用系统默认程序打开一个文件或文件夹。用户说“帮我打开这个”时用。",
        "level": "write",
        "timeout": 15,
        "params": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "文件或文件夹绝对路径"}},
            "required": ["path"],
        },
    },
    {
        "name": "dsh_task",
        "label": "派给工作区",
        "desc": (
            "把一件多步骤的活派给本机的 DSH 工作区内核：它在独立进程里跑，能读文件、跑命令、"
            "用装好的市场插件（读图、生成图、画架构图等）。适合“整理这个文件夹”“看这几张图说结论”"
            "“跑个多步任务”；一句话就能答的简单问题不要派。"
        ),
        "level": "exec",
        "timeout": 140,
        "params": {
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": "交给工作区的完整任务描述：目标、涉及的文件或目录路径、期望产出，一次说清楚",
                },
                "images": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要一起看的本地图片绝对路径（可选，最多 6 张）",
                },
            },
            "required": ["task"],
        },
    },
    {
        "name": "skill",
        "label": "技能目录",
        "desc": "列出可用技能，或读取某个技能的说明书。要按某项技能的固定流程干活时先用它取说明书；读完不要把整套流程搬进主对话，要落地执行就用 skill_run 把它整段交出去。",
        "level": "read",
        "timeout": 15,
        "params": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "open"],
                    "description": "list 列目录；open 取某个技能的说明书开头",
                },
                "id": {"type": "string", "description": "open 时必填，技能 id（从 list 拿）"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "skill_run",
        "label": "执行技能",
        "desc": "在隔离子代理里按某个技能的流程完成具体任务，只回结论和产物路径，不把中间步骤带回来。",
        "level": "exec",
        "timeout": 600,
        "params": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "技能 id"},
                "task": {
                    "type": "string",
                    "description": "交给该技能的任务：目标、输入文件在哪、产物写到哪，一次说清楚",
                },
            },
            "required": ["id", "task"],
        },
    },
    {
        "name": "pet_character",
        "label": "桌宠设定",
        "desc": "读桌面日常（DesktopDaily）里她的角色设定和演出规则。要让桌宠说话之前先读一次，换角色或换语言后再读一次。",
        "level": "read",
        "timeout": 20,
        "params": {"type": "object", "properties": {}},
    },
    {
        "name": "pet_speak",
        "label": "让桌宠说话",
        "desc": "以桌面日常桌宠的身份说话（她自己的声音、表情和动作）。script 写 J=/D= 成对的行：J= 日文朗读文本（可带 <f=...> 表情、<p=...> 姿态等标记），D= 对应的简体中文字幕；一次 1 到 5 对。用户让你少说或别说时照做。",
        "level": "read",
        "timeout": 30,
        "params": {
            "type": "object",
            "properties": {
                "script": {
                    "type": "string",
                    "description": "台词，J=/D= 成对的行，每行一句，1 到 5 对",
                }
            },
            "required": ["script"],
        },
    },
    {
        "name": "swarm_task",
        "label": "蜂群派活",
        "desc": ("把一件大任务交给蜂群：规划器拆成 2~6 个子任务，多个子代理并行执行，监工逐个复核、"
                 "只读审计抽查、最后汇总成四段式答复。适合需要多路调查/对比/核对，或用户明确要"
                 "“多智能体/蜂群/并行查”的任务；一句话能答的问题不要用。默认子代理只读，allow_write=true "
                 "才允许子代理跑代码。wait_s 是等多久拿结果（默认 75 秒）；超时会先回蜂群编号，之后用 "
                 "swarm_ctl 查进度，或让用户去「🐝 蜂群监工」面板看。"),
        "level": "exec",
        "timeout": 300,
        "params": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "交给蜂群的完整目标：要回答什么、范围、期望产出，一次说清楚"},
                "allow_write": {"type": "boolean", "description": "是否允许子代理使用 run_python（默认 false，只读）"},
                "wait_s": {"type": "number", "description": "最多等多少秒拿最终结果，默认 75；0 表示不等，立即返回蜂群编号"},
            },
            "required": ["task"],
        },
    },
    {
        "name": "swarm_ctl",
        "label": "蜂群监工",
        "desc": ("查看和指挥正在跑的蜂群任务。action：status 看某个蜂群全部子任务进度与最终答复（run_id 必填）；"
                 "list 列最近的蜂群；pause/resume 暂停或恢复整轮（run_id）；cancel 取消整轮（run_id）；"
                 "cancel_sub 取消某个子任务（run_id+sid）；steer 给子任务追加指示（run_id+sid+text）；"
                 "retry 重跑某个子任务，整轮已结束时自动重新汇总（run_id+sid，text 可选作为重做要求）。"),
        "level": "read",
        "timeout": 20,
        "params": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["status", "list", "pause", "resume", "cancel", "cancel_sub", "steer", "retry"],
                    "description": "要做的动作",
                },
                "run_id": {"type": "string", "description": "蜂群任务编号（除 list 外都必填）"},
                "sid": {"type": "string", "description": "子任务编号，如 t1（cancel_sub/steer/retry 必填）"},
                "text": {"type": "string", "description": "steer 的追加指示；retry 时作为重做要求备注"},
            },
            "required": ["action"],
        },
    },
]

# ---------------------------------------------------------------- 宿主插件工具（按需挂载）
# 兼容宿主 dsh_host 里注册的插件工具默认不进模型上下文：光是 browser_use_*
# 那 24 个，schema 就有 1.8 万字符（≈5k token），每轮挂着纯属浪费。
# 这里做「本轮挂载」：这句话命中触发词才并进本轮工具清单，下一轮自动摘掉。
# 开关 DFY_HOST_TOOLS=0 可整体关掉。
HOST_TOOL_PREFIXES = ("browser_use_",)
HOST_TOOL_TIMEOUT = 180
HOST_READ_TOOLS = {
    "browser_use_tabs", "browser_use_snapshot", "browser_use_state", "browser_use_read",
    "browser_use_screenshot", "browser_use_pdf", "browser_use_downloads", "browser_use_requests",
}
_HOST_MOUNT = {"specs": [], "reason": "", "at": 0.0}


def host_tools_enabled():
    return str(os.environ.get("DFY_HOST_TOOLS", "1")).lower() not in ("0", "false", "off", "no")


def _host_spec_to_tool(spec):
    """宿主 /tools 的 parameters 是「属性名 → {type, description, required}」的平铺
    映射，不是 JSON Schema；这里转成 OpenAI 认识的结构。"""
    props = {}
    required = []
    raw = spec.get("parameters") or {}
    for k, v in (raw.items() if isinstance(raw, dict) else []):
        if not isinstance(v, dict):
            continue
        p = {kk: vv for kk, vv in v.items() if kk != "required"}
        if v.get("required"):
            required.append(k)
        props[k] = p
    params = {"type": "object", "properties": props}
    if required:
        params["required"] = required
    name = str(spec.get("name") or "")
    return {
        "name": name,
        "label": name.replace("browser_use_", "浏览器·"),
        "desc": str(spec.get("description") or ""),
        "level": "read" if name in HOST_READ_TOOLS else "write",
        "timeout": HOST_TOOL_TIMEOUT,
        "params": params,
        "host": True,
    }


def mount_host_tools(specs, reason=""):
    """把宿主工具并进本轮清单。返回实际挂载数量。"""
    if not host_tools_enabled():
        unmount_host_tools()
        return 0
    tools = []
    for s in specs or []:
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or "")
        if not any(name.startswith(p) for p in HOST_TOOL_PREFIXES):
            continue
        if not name:
            continue
        tools.append(_host_spec_to_tool(s))
    _HOST_MOUNT.update({"specs": tools, "reason": reason, "at": time.time()})
    return len(tools)


def unmount_host_tools():
    if _HOST_MOUNT["specs"]:
        _HOST_MOUNT.update({"specs": [], "reason": "", "at": 0.0})
    return 0


def host_tools_mounted():
    return list(_HOST_MOUNT["specs"])


def host_mount_reason():
    return _HOST_MOUNT.get("reason") or ""


# 触发词：命中才把这批工具挂上。宁可漏挂（模型还会用 web_search / skill 兜），
# 也别为了「也许用得上」每轮多烧 5k token。
_BROWSER_HINT = None


def _browser_hint_re():
    global _BROWSER_HINT
    if _BROWSER_HINT is None:
        import re
        _BROWSER_HINT = re.compile(
            r"(浏览器|网页|网址|打开.{0,8}(网站|链接|页面)|抓(取|一下).{0,8}(页面|网页|数据)"
            r"|爬(取|一下|虫)|登录.{0,6}(网站|后台|系统)|截.{0,4}网页|browser)",
            re.I)
    return _BROWSER_HINT


def apply_turn_gate(user_text, force=None):
    """每轮开头调用：决定这一轮挂不挂宿主浏览器工具。

    返回 {"mounted": n, "reason": str}，方便调用方写日志。
    """
    try:
        if force is True:
            mounted = _mount_browser_from_host("显式开启")
            return {"mounted": mounted, "reason": host_mount_reason()}
        txt = str(user_text or "")
        if len(txt) < 2 or not _browser_hint_re().search(txt):
            unmount_host_tools()
            return {"mounted": 0, "reason": ""}
        mounted = _mount_browser_from_host("命中触发词")
        return {"mounted": mounted, "reason": host_mount_reason()}
    except Exception as e:
        try:
            unmount_host_tools()
        except Exception:
            pass
        return {"mounted": 0, "reason": "gate 失败：%r" % (e,)}


def _mount_browser_from_host(reason):
    try:
        import dfy_dsh
        if not dfy_dsh.enabled() or not dfy_dsh.online():
            unmount_host_tools()
            return 0
        specs = dfy_dsh.tools()
        n = mount_host_tools(specs, reason=reason)
    except Exception:
        unmount_host_tools()
        return 0
    try:
        logdir = os.environ.get("DFY_CACHE_DIR") or r"G:\dafeiyu_v2\cache"
        with open(os.path.join(logdir, "_browser_gate.log"), "a", encoding="utf-8") as f:
            f.write("%s [%s] 挂载 %d 个宿主工具\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), reason, n))
    except Exception:
        pass
    return n


def _all_tools():
    """注册表 + 本轮挂载的宿主工具。"""
    mounted = _HOST_MOUNT["specs"]
    return TOOLS + mounted if mounted else TOOLS


MAX_READ_BYTES = 4 * 1024 * 1024   # read_file 单次最多读这么多字节
RUN_PY_SHOW = 3600                 # run_python 回填多少字（4000 上限留余量给提示行）
RUN_PY_TIMEOUT = 30                # run_python 子进程最多跑多少秒
LIST_MAX = 200                     # list_dir 最多列多少项
MAX_RESULT_CHARS = 4000          # 回填给模型的单条工具结果上限
_LOCK = threading.RLock()


def by_name(name):
    for t in _all_tools():
        if t["name"] == name:
            return t
    return None


def schemas():
    """OpenAI / Basalt 通用的 tools 数组。"""
    out = []
    for t in _all_tools():
        item = {
            "type": "function",
            "function": {"name": t["name"], "description": t["desc"]},
        }
        if t.get("params"):
            item["function"]["parameters"] = t["params"]
        out.append(item)
    return out


def public_list():
    """给界面用的轻量清单（不带 schema，省得每次渲染都传一大坨）。"""
    return [{"name": t["name"], "label": t["label"], "level": t["level"]} for t in _all_tools()]


# ---------------------------------------------------------------- 危险操作识别
# 需授权规则（单一真相源：主对话工具、工作模式 DSH 插件都回连这里判定）：
#   * read 只读：不询问
#   * write / exec：策略 ask 时要授权；策略 auto 时常规动作放行
#   * high 高危：删除、格式化磁盘、关机重启、注册表/系统设置、卸载程序、下载执行、
#     支付/转账、凭据修改等；只要 danger_always 开着，即使策略是 auto 也必须用户确认
#   * deny：策略 deny 时非只读一律拒绝（不弹窗，直接失败关闭）

_DATA = {"policy": "ask", "trusted": [], "danger_always": True}
_SESSION_TRUSTED = set()

_DSH_READ_TOOLS = {
    "read", "read_file", "ls", "list_dir", "glob", "grep", "web_search", "web_fetch",
    "memory_search", "library_search", "library_read", "job_output", "job_list", "job_status", "pet_character", "pet_speak",
    "skill", "load_workspace_dependencies", "screenshot", "take_screenshot",
    "browser_use_tabs", "browser_use_snapshot", "browser_use_state", "browser_use_read",
    "browser_use_screenshot", "browser_use_pdf", "browser_use_downloads", "browser_use_requests",
    # 派发子代理本身不改文件；子代理内部的写/执行工具仍逐个走授权判定。
    "subagent", "swarm_ctl",
}
_DSH_EXEC_TOOLS = {
    "run_code", "run_python", "pwsh", "bash", "shell", "terminal", "dsh_task", "skill_run",
    "exec", "command", "job_run",
}
_TASK_LIKE_TOOLS = {"dsh_task", "skill_run", "swarm_task"}

# (key, label, regex, 是否高危)
_RISK_RULES = [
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
_TASK_WORD_RE = re.compile(
    r"(?i)(删除|清空|格式化|卸载|关机|重启|覆盖|批量替换|支付|付款|转账|汇款|提现|充值|下单|购买|确认支付|"
    r"delete|remove|uninstall|format|shutdown|reboot|payment|purchase|transfer)")
_HIGH_KEYS = {"delete", "format", "system", "registry", "uninstall", "execute", "payment", "credential", "danger_word"}


def _args_text(args):
    if args is None:
        return ""
    if isinstance(args, str):
        return args
    try:
        return json.dumps(args, ensure_ascii=False, default=str)
    except Exception:
        return str(args)


def _scan_text(args):
    """给危险规则扫描用的纯文本：取原始字符串再拼，避免 JSON 把换行转成 \\n 后
    让 os.remove / rm 这样的行首命令失去前面的空白边界。"""
    if args is None:
        return ""
    if isinstance(args, str):
        return args
    if isinstance(args, dict):
        return "\n".join(_scan_text(v) for v in args.values())
    if isinstance(args, (list, tuple)):
        return "\n".join(_scan_text(v) for v in args)
    return str(args)


def _guess_level(name, t=None):
    if t and t.get("level"):
        return str(t["level"])
    n = str(name or "")
    if n in _DSH_READ_TOOLS:
        return "read"
    if n in _DSH_EXEC_TOOLS:
        return "exec"
    if n.startswith("browser_use_") or n in (
            "write", "write_file", "edit", "edit_file", "multi_edit", "str_replace_editor",
            "apply_patch", "open_path", "ppt_create", "docx_format", "generate_image",
            "create_file", "delete_file", "move_file"):
        return "write"
    return "write"


def analyze(name, args=None):
    """识别一次工具调用是不是危险操作。纯函数，前端只读结果，不改任何状态。

    返回 {"level","dangerous","tags","labels","reasons","summary"}：
      level      read / write / exec（未知工具按 write 从严）
      dangerous  是否命中高危规则（auto 策略下也要弹授权）
    """
    t = by_name(name)
    level = _guess_level(name, t)
    n = str(name or "")
    txt = _args_text(args)
    scan = _scan_text(args)
    tags, labels, reasons = [], [], []
    if level != "read" or n in _TASK_LIKE_TOOLS or n.startswith("browser_use_"):
        for key, label, pat, high in _RISK_RULES:
            try:
                if re.search(pat, scan):
                    tags.append(key)
                    labels.append(label)
                    if high:
                        reasons.append("命中高危规则：" + label)
            except Exception:
                continue
        # 交给工作区/技能的自然语言任务，以及浏览器点击输入，中文里的危险词也要拦
        if n in _TASK_LIKE_TOOLS or (n.startswith("browser_use_") and level != "read"):
            if _TASK_WORD_RE.search(scan):
                tags.append("danger_word")
                labels.append("任务描述包含危险动作")
                reasons.append("命中高危规则：任务描述包含危险动作")
        # open_path 打开可执行文件按高危处理
        if n == "open_path" and re.search(r"(?i)\.(?:exe|msi|bat|cmd|ps1|reg)\b", scan):
            tags.append("execute")
            labels.append("打开可执行文件/脚本")
            reasons.append("命中高危规则：打开可执行文件/脚本")
    # 去重保序
    tags2, labels2 = [], []
    for k, l in zip(tags, labels):
        if k not in tags2:
            tags2.append(k)
            labels2.append(l)
    dangerous = any(k in _HIGH_KEYS for k in tags2)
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
        "reasons": reasons, "summary": summary, "label": (t or {}).get("label") or n,
    }


# ---------------------------------------------------------------- 审批策略
# policy: ask（非只读的才问）/ auto（常规自动，高危仍确认）/ deny（非只读的一律拒）
# trusted: 已持久信任的工具名；_SESSION_TRUSTED: 仅本次运行内存信任
# danger_always: 高危操作是否无视 auto/trusted 强制弹出授权（默认开）


def data_dir():
    d = os.environ.get("DFY_DATA_DIR")
    if not d:
        here = os.path.dirname(os.path.abspath(__file__))
        d = os.path.join(os.path.dirname(here), "data")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


def policy_path():
    return os.path.join(data_dir(), "tools_policy.json")


def load_policy():
    p = policy_path()
    _DATA.pop("broken", None)
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and raw.get("policy") in ("ask", "auto", "deny"):
                _DATA["policy"] = raw["policy"]
            _DATA["trusted"] = [str(x) for x in ((raw.get("trusted") if isinstance(raw, dict) else None) or []) if x]
            if isinstance(raw, dict) and "danger_always" in raw:
                _DATA["danger_always"] = bool(raw.get("danger_always"))
        except Exception as e:
            # 文件坏了不能装作没事：保留上一次的策略（首次就是 ask），
            # 同时把原因挂出来，设置页能看见，不然表现就是「工具全被拒」还查不出为什么
            _DATA["broken"] = "%s: %s" % (type(e).__name__, e)
    # trusted 必须复制一份再交出去：调用方（界面/探针）拿到的是同一个 list 的话，
    # 它一改，进程内的审批状态就被隔空改掉了
    out = dict(_DATA)
    out["trusted"] = list(_DATA.get("trusted") or [])
    out["session_trusted"] = sorted(_SESSION_TRUSTED)
    return out


# 策略文件的「热加载」状态。
# 病根：ask_allowed / needs_ask 读的是内存 _DATA，而 _DATA 只在 load_policy() 时才从磁盘读。
# 以前 load_policy 只在前端查策略时调用，于是「手改 tools_policy.json 然后重启」这条路
# 根本不生效——内存里还是默认的 ask，非只读工具全被拒，看起来像工具坏了。
_STATE = {"mtime": -1.0, "loaded": False}


def _refresh():
    """文件 mtime 变了就重读。每次判定都调一次，getsat 一次成本可忽略。"""
    p = policy_path()
    try:
        m = os.path.getmtime(p)
    except Exception:
        m = 0.0
    if _STATE["loaded"] and m == _STATE["mtime"]:
        return
    _STATE["loaded"] = True
    _STATE["mtime"] = m
    load_policy()


def save_policy():
    p = policy_path()
    try:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"policy": _DATA["policy"], "trusted": _DATA["trusted"],
                       "danger_always": bool(_DATA.get("danger_always", True))},
                      f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
        try:
            _STATE["mtime"] = os.path.getmtime(p)
            _STATE["loaded"] = True
        except Exception:
            _STATE["loaded"] = False
        return True
    except Exception:
        return False


def set_policy(policy, danger_always=None):
    if policy not in ("ask", "auto", "deny"):
        return False
    _DATA["policy"] = policy
    if danger_always is not None:
        _DATA["danger_always"] = bool(danger_always)
    save_policy()
    return True


def session_trust(name):
    if name:
        _SESSION_TRUSTED.add(str(name))


def clear_session_trust():
    _SESSION_TRUSTED.clear()


def clear_trusted():
    with _LOCK:
        _DATA["trusted"] = []
    clear_session_trust()
    save_policy()
    return True


def trust(name):
    with _LOCK:
        if name and name not in _DATA["trusted"]:
            _DATA["trusted"].append(name)
    save_policy()


def untrust(name):
    with _LOCK:
        if name in _DATA["trusted"]:
            _DATA["trusted"].remove(name)
    save_policy()


def needs_ask(name, args=None):
    """agent 循环的快速判断：这一步要不要进 ask 回调（策略拒绝也会进，由 decide 收口）。"""
    _refresh()
    d = decide(name, args=args)
    return not bool(d.get("allowed"))


def decide(name, auto=False, allowed=None, args=None, source="agent"):
    """把「这次放不放行、按哪条规则、要不要弹窗」一次说清。

    字段：
      allowed    最终是否放行（ask_user=True 时这只是「不弹窗时默认拒绝」）
      ask_user   是否必须交给界面让用户确认（agent 回调据此弹窗）
      rule       auto_grant / allowlist / readonly / policy_auto / policy_deny /
                 trusted / session_trusted / danger_always / untrusted / unknown
      risk       analyze() 的完整风险信息（dangerous/tags/labels/reasons/summary）
    """
    _refresh()
    pol = _DATA.get("policy") or "ask"
    danger_always = bool(_DATA.get("danger_always", True))
    trusted = list(_DATA.get("trusted") or [])
    session_trusted = list(_SESSION_TRUSTED)
    t = by_name(name)
    risk = analyze(name, args)
    d = {"allowed": False, "ask_user": False, "rule": "", "detail": "",
         "policy": pol, "danger_always": danger_always, "dangerous": bool(risk.get("dangerous")),
         "risk": risk, "broken": _DATA.get("broken") or ""}
    if auto:
        d.update(allowed=True, rule="auto_grant", detail="显式全权（定时任务/内部调用）")
    elif not t and source != "dsh":
        d.update(allowed=True, rule="unknown", detail="工具不在注册表，留给 execute 报错")
    else:
        try:
            hit = name in set(allowed or ())
        except Exception:
            hit = False
        if hit:
            d.update(allowed=True, rule="allowlist", detail="本次会话点过允许")
        elif risk.get("level") == "read" and not risk.get("dangerous"):
            d.update(allowed=True, rule="readonly", detail="只读工具")
        elif pol == "deny":
            d.update(allowed=False, ask_user=False, rule="policy_deny",
                     detail="策略 deny：非只读一律拒绝")
        elif risk.get("dangerous") and danger_always:
            labs = "、".join(risk.get("labels") or []) or "高危操作"
            d.update(allowed=False, ask_user=True, rule="danger_always",
                     detail="命中高危规则：" + labs)
        elif pol == "auto":
            d.update(allowed=True, rule="policy_auto", detail="策略 auto：常规操作不询问")
        elif name in session_trusted:
            d.update(allowed=True, rule="session_trusted", detail="本会话已信任此工具")
        elif name in trusted:
            d.update(allowed=True, rule="trusted", detail="在 trusted 清单里")
        else:
            d.update(allowed=False, ask_user=True, rule="untrusted",
                     detail="策略 ask 且不在 trusted 清单里")
    if d["broken"]:
        d["detail"] += "（策略文件损坏，沿用上次：%s）" % d["broken"]
    return d


def ask_allowed(name, auto=False, allowed=None, explain=False, args=None):
    """兼容旧调用方：不弹窗，只做静态策略判断。新的界面交互走主程序 _tool_gate_ask。"""
    d = decide(name, auto=auto, allowed=allowed, args=args)
    return d if explain else bool(d["allowed"])


# ---------------------------------------------------------------- 执行

def _call_host_tool(name, args):
    """把工具调用转发给兼容宿主。返回给模型看的字符串，失败也返回文字不抛。"""
    try:
        import dfy_dsh
    except Exception as e:
        return "宿主转接口不可用：%r" % (e,)
    r = dfy_dsh.call_tool(name, args or {}, timeout=HOST_TOOL_TIMEOUT)
    if not isinstance(r, dict):
        return str(r)
    if r.get("ok"):
        res = r.get("result")
        if isinstance(res, dict):
            # 浏览器快照这类结果：正文在 elements/title 里，压成短文本够模型读就行
            keep = {k: res[k] for k in ("url", "title", "tabId", "elements", "truncated",
                                        "path", "bytes", "mime", "count", "text") if k in res}
            return json.dumps(keep or res, ensure_ascii=False)
        return res if isinstance(res, str) else json.dumps(res, ensure_ascii=False)
    return "宿主报错：%s" % (r.get("error") or "未知错误")


def _as_text(v, name=""):
    """把各种返回值压成给模型看的字符串，并截断。

    超长结果不再白丢：全文走 dfy_context.save_artifact 落盘 data/artifacts/，
    截断说明里带上路径，模型想看后续内容可以自己 read_file 去读。
    （产物库关闭/异常时行为与旧版完全一致。）
    """
    if v is None:
        return ""
    if isinstance(v, str):
        s = v
    elif isinstance(v, dict):
        # 常见的 {name, text} / {ok, content} 先挑最能读的字段
        for k in ("text", "content", "result", "output", "summary"):
            if isinstance(v.get(k), str) and v[k].strip():
                s = v[k]
                break
        else:
            s = json.dumps(v, ensure_ascii=False)
    else:
        try:
            s = json.dumps(v, ensure_ascii=False)
        except Exception:
            s = str(v)
    s = s.strip()
    if len(s) > MAX_RESULT_CHARS:
        _total = len(s)
        _note = ""
        try:
            import dfy_context as _CTX
            _a = _CTX.save_artifact(name or "tool", s)
            if _a.get("path"):
                _note = "；全文已存 %s ，可用 read_file 读取" % _a["path"]
        except Exception:
            _note = ""
        s = s[:MAX_RESULT_CHARS] + "\n…（已截断，共 %d 字%s）" % (_total, _note)
    return s


def _run_limited(fn, args, tmo):
    """在守护线程里跑工具，最多等 tmo 秒。返回 (结果, 是否超时)。

    为什么要线程：工具里有 urlopen / subprocess / 读大文件，任何一个都可能永远不返回。
    而 agent 循环是单线程的——一次卡住就是「大肥鱼一直在想」，取消按钮也点不动。

    为什么用 threading 而不是 ThreadPoolExecutor：后者的工作线程会在解释器退出时被 join，
    一个卡死的工具会连带整个进程退不出去。守护线程不会。

    超时后线程不会被强杀（Python 没有这个能力），它会继续在后台跑完。
    所以这里的语义是「放弃等待」，不是「停止执行」——审计里照实写 timeout。
    """
    box = {}

    def _work():
        try:
            box["v"] = fn(args)
        except BaseException as e:      # 工具里连 SystemExit 都别想带走整个循环
            box["e"] = e

    th = threading.Thread(target=_work, daemon=True)
    th.start()
    th.join(tmo)
    if th.is_alive():
        return None, True
    if "e" in box:
        raise box["e"]
    return box.get("v"), False


def execute(name, args, impls=None, cancel=None, source="agent", timeout=None):
    """跑一个工具，永远返回 {"ok":bool,"content":str,"ms":int,"error":str}，不抛。

    每次调用都会往审计日志里落一行（只记录不拦截，见 dfy_audit.py）：
    source 只是给日志标个来源（agent / legacy-pump / probe），不影响执行。

    timeout：None 用工具自己在 TOOLS 里声明的值，0 表示不限时（老行为）。
    声明了不生效是这个函数之前的毛病——六个工具都写了 timeout，一个也没用上。
    """
    t0 = time.time()
    t = by_name(name)
    if not t:
        _audit(name, args, False, 0, source, "未知工具")
        return {"ok": False, "content": "", "ms": 0, "error": "未知工具：%s" % name}
    if cancel is not None and cancel.is_set():
        _audit(name, args, False, 0, source, "cancelled")
        return {"ok": False, "content": "（已取消）", "ms": 0, "error": "cancelled"}
    if not isinstance(args, dict):
        args = {}
    table = impls if impls is not None else default_impls()
    fn = table.get(name)
    if not fn and t.get("host"):
        # 宿主插件工具：本进程里没有实现，转发给 dsh_host 的 /tool。
        fn = lambda a, _n=name: _call_host_tool(_n, a)
    if not fn:
        _audit(name, args, False, 0, source, "没有执行器")
        return {"ok": False, "content": "", "ms": 0, "error": "工具没有执行器：%s" % name}
    # 策略层：只补可选参数、给一行提示，不拦截、不改工具本身。
    # 拿不到策略（模块没装/策略坏了）就原样执行，绝不影响干活。
    pol_meta = None
    pol_hints = []
    try:
        import dfy_policy
        _pol = dfy_policy.pre_dispatch(name, args)
        if _pol and isinstance(_pol.get("args"), dict):
            args = _pol["args"]
        pol_hints = list(_pol.get("hints") or [])
        pol_meta = _pol.get("meta") or None
        if pol_hints:
            pol_meta = dict(pol_meta or {})
            pol_meta["hints"] = len(pol_hints)
    except Exception:
        pol_meta = None
    # 写前快照：会改文件的工具（exec / write）在动手之前，用源码仓的 git 存一份。
    # 旁路，任何失败都不影响执行；20 秒内连写多个文件复用同一份快照。
    # open_path 只是打开窗口，不改内容，跳过。
    if str(t.get("level") or "") in ("write", "exec") and name not in ("open_path",):
        try:
            import dfy_snapshot
            _snap = dfy_snapshot.snapshot("before:%s" % name)
            if _snap.get("ok") and _snap.get("sha"):
                pol_meta = dict(pol_meta or {})
                pol_meta["snap"] = _snap["sha"][:8]
        except Exception:
            pass
    tmo = timeout if timeout is not None else t.get("timeout")
    try:
        if tmo and float(tmo) > 0:
            raw, timed_out = _run_limited(fn, args, float(tmo))
            if timed_out:
                ms = int((time.time() - t0) * 1000)
                note = "timeout(>%ss)" % tmo
                _audit(name, args, False, ms, source, note, policy=pol_meta)
                _after_policy(name, args, False)
                return {"ok": False, "ms": ms, "error": note,
                        "content": "（%s 超过 %s 秒没返回，已放弃等待）" % (t["label"], tmo)}
        else:
            raw = fn(args)
        out = _as_text(raw, name=name)
        if pol_hints and out:
            out = "\n".join(pol_hints) + "\n" + out
        ms = int((time.time() - t0) * 1000)
        _audit(name, args, True, ms, source, "", len(out), policy=pol_meta)
        _after_policy(name, args, True)
        res = {"ok": True, "content": out, "ms": ms, "error": ""}
        # 工具能顺带回一张图（现在只有 take_screenshot）：不塞进 content，
        # 单独挂在 image 上，由 agent 循环决定怎么让模型「看见」。
        _img = raw.get("image") if isinstance(raw, dict) else None
        if isinstance(_img, str) and _img.strip():
            res["image"] = _img.strip()
        return res
    except Exception as e:                      # 工具炸了也不能拖垮循环
        ms = int((time.time() - t0) * 1000)
        _audit(name, args, False, ms, source, "%s: %s" % (type(e).__name__, e), policy=pol_meta)
        _after_policy(name, args, False)
        return {"ok": False, "content": "", "ms": ms,
                "error": "%s: %s" % (type(e).__name__, e)}


def _audit(name, args, ok, ms, source, error="", chars=0, extra=None, policy=None):
    """审计是旁路：模块没装 / 出任何问题都不许影响执行。"""
    try:
        import dfy_audit
        dfy_audit.record(name, args, ok=ok, ms=ms, source=source,
                         error=error, content_chars=chars, extra=extra, policy=policy)
    except Exception:
        pass


def _after_policy(name, args, ok):
    """策略层记账（这轮读过什么/搜过什么），失败静默。"""
    try:
        import dfy_policy
        dfy_policy.after(name, args, ok)
    except Exception:
        pass


def record_event(name, args, ok=False, source="agent", error="", extra=None):
    """记一次「没真正执行」的决定：被拒、被跳过、被取消。

    审计要的是「它到底想动什么」，所以拒绝和重复跳过也必须留痕——
    否则日志里只有跑成的那些，看起来像模型从来没试过危险动作。

    extra 用来放「按哪条规则判的」（见 decide），出问题时能回答
    「这一步为什么没拦」，而不是翻策略文件猜。
    """
    _audit(name, args, ok, 0, source, error, extra=extra)


# ---------------------------------------------------------------- 纯标准库实现
# 生产里由 大肥鱼AI.py 注入它那几个（支持 PDF、插件、托盘截图）的实现，
# 这里只保证“不依赖主程序也能跑通”，方便单测和探针。

def _human(n):
    if n >= 1048576:
        return "%.1fMB" % (n / 1048576.0)
    if n >= 1024:
        return "%.0fKB" % (n / 1024.0)
    return "%dB" % n


def _impl_read_file(args):
    path = str(args.get("path") or "").strip().strip('"')
    if not path:
        return "（没给路径）"
    if not os.path.exists(path):
        return "（文件不存在：%s）" % path
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
            text = "\n".join((p.extract_text() or "") for p in PdfReader(path).pages[:20])
            return {"name": os.path.basename(path), "text": text}
        except Exception as e:
            return "[PDF 读取失败: %s]" % e
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(min(size, MAX_READ_BYTES))
        # 编码先看 BOM：Windows 记事本存 UTF-16 很常见，按 utf-8 读就是满屏乱码
        enc = "utf-8"
        if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
            enc = "utf-16"
        elif head[:3] == b"\xef\xbb\xbf":
            enc = "utf-8-sig"
        # 没有 BOM 又含 NUL：二进制文件读进来只会是乱码，早说一句比让模型猜好
        elif b"\x00" in head[:8192]:
            return {"name": os.path.basename(path),
                    "text": "（这不是文本文件：%s，%s）" % (os.path.basename(path), _human(size))}
        text = head.decode(enc, "ignore")
        if size > MAX_READ_BYTES:
            # 提示必须放最前面：结果回填时会在 4000 字处截断，放末尾等于没说
            text = ("【大文件：只读了前 %s / 共 %s。要看全文请让人用「跑代码」分段读或先筛关键词】\n"
                    % (_human(MAX_READ_BYTES), _human(size)) + text)
        return {"name": os.path.basename(path), "text": text}
    except Exception as e:
        return "[读取失败: %s]" % e


def _impl_list_dir(args):
    path = str(args.get("path") or "").strip().strip('"')
    if not path:
        path = os.path.join(os.path.expanduser("~"), "Desktop")
    path = os.path.abspath(path)
    if not os.path.isdir(path):
        return "（路径不存在：%s）" % path
    items = []
    more = False
    try:
        # 用 scandir 边迭代边取，够数就停：os.listdir 会把几十万项的目录整个枚举一遍
        with os.scandir(path) as it:
            for e in it:
                if len(items) >= LIST_MAX:
                    more = True
                    break
                try:
                    if e.is_dir():
                        items.append("[文件夹] " + e.name)
                    else:
                        sz = e.stat().st_size
                        items.append("%s (%.1fMB)" % (e.name, sz / 1048576.0) if sz >= 1048576
                                     else "%s (%.0fKB)" % (e.name, sz / 1024.0) if sz >= 1024
                                     else "%s (%dB)" % (e.name, sz))
                except Exception:
                    items.append(e.name)
    except Exception as e:
        return "[列目录失败: %s]" % e
    items.sort()
    head = "目录：%s\n%s\n" % (path, ("共%d项以上，只列前%d项：" % (LIST_MAX, LIST_MAX)) if more
                              else ("共%d项：" % len(items)))
    return head + "\n".join(items)


def _impl_run_python(args):
    import subprocess
    import sys
    import tempfile
    code = str(args.get("code") or "")
    if not code.strip():
        return "（没给代码）"
    # 输出落到临时文件再限量读回：print 一百万行不该把进程撑爆，
    # 超时被杀时也能把已经吐出来的部分交回去，不至于白跑一场。
    # 回填上限 4000 字（_as_text），这里主动截到 3600 并自己报总量，
    # 免得提示行被外面的截断吃掉。
    timed_out = False
    rc = 0
    with tempfile.TemporaryFile() as fo:
        try:
            p = subprocess.run([sys.executable, "-c", code], stdout=fo,
                               stderr=subprocess.STDOUT, timeout=RUN_PY_TIMEOUT)
            rc = p.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
        fo.seek(0, os.SEEK_END)
        total = fo.tell()
        fo.seek(0)
        raw = fo.read(RUN_PY_SHOW * 4)
    body = raw.decode("utf-8", "ignore").strip()
    cut = total > len(raw) or len(body) > RUN_PY_SHOW
    if len(body) > RUN_PY_SHOW:
        body = body[:RUN_PY_SHOW]
    head = ""
    if rc != 0:
        head += "[退出码 %d]\n" % rc
    if timed_out:
        head += "【超过 %d 秒被终止，以下是已产生的内容】\n" % RUN_PY_TIMEOUT
    if cut:
        head += "【输出共 %s，这里只显示前 %d 字】\n" % (_human(total), RUN_PY_SHOW)
    if not head and not body:
        return "[执行完成，无输出]"
    return head + body


def _http_get(url, timeout=15):
    """先直连，失败再走系统代理重试一次。

    实测这台机器直连 DDG 是通的（0.8 秒），但网络环境会变，
    代理 127.0.0.1:7897 是已知能出墙的那条路，当兜底用。
    """
    import urllib.request
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
    try:
        return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")
    except Exception:
        proxy = urllib.request.ProxyHandler({
            "http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"})
        return urllib.request.build_opener(proxy).open(req, timeout=timeout).read().decode("utf-8", "ignore")


def _ddg_hits(html, limit=6):
    """从 DuckDuckGo lite 页面里抠出 (标题, 链接, 摘要)。

    为什么要结构化：这个页面是张 <table>，导航区和结果区混排，光是地区下拉列表
    就有 "All Regions Argentina Australia Austria ..." 上千字。整页去标签转纯文本的话，
    前 3000 字全是导航，真正的搜索结果一个字都露不出来——这就是「联网搜索·2 字」的来历。
    好在结果项有固定 class：result-link（含 href）和 result-snippet。
    """
    import html as _html
    import re
    import urllib.parse as _up

    def clean(s):
        s = re.sub(r"<[^>]+>", "", s or "")
        s = _html.unescape(s).replace("\xa0", " ")
        return re.sub(r"\s+", " ", s).strip()

    def unwrap(u):
        u = _html.unescape(u or "")
        if "uddg=" in u:
            try:
                q = _up.parse_qs(_up.urlparse(u if u.startswith("http") else "https:" + u).query)
                if q.get("uddg"):
                    return q["uddg"][0]
            except Exception:
                pass
        return u if u.startswith("http") else "https:" + u

    titles = []
    for m in re.finditer(r"<a\b([^>]*?)class=['\"]result-link['\"]([^>]*)>(.*?)</a>", html, re.S):
        attrs = (m.group(1) or "") + " " + (m.group(2) or "")
        hm = re.search(r"href=[\"']([^\"']+)[\"']", attrs)
        titles.append((clean(m.group(3)), unwrap(hm.group(1)) if hm else ""))
    snips = [clean(x) for x in re.findall(
        r"<td[^>]*class=['\"]result-snippet['\"][^>]*>(.*?)</td>", html, re.S)]

    hits = []
    for i, (title, url) in enumerate(titles[:limit]):
        if not title:
            continue
        snip = snips[i] if i < len(snips) else ""
        if len(snip) > 220:
            snip = snip[:220] + "…"
        hits.append((title, url, snip))
    return hits


def _bing_hits(html, limit=6):
    """从 Bing 结果页抠 (标题, 链接, 摘要)。

    为什么主源用 Bing 不用 DuckDuckGo：实测 DDG lite 连着请求两次就弹
    「Select all squares containing a duck」的反爬挑战，第二问必空；
    Bing 国内直连 0.4 秒、稳定给 10 条 b_algo。
    """
    import html as _html
    import re

    def clean(s):
        s = re.sub(r"<[^>]+>", "", s or "")
        s = _html.unescape(s).replace("\xa0", " ")
        return re.sub(r"\s+", " ", s).strip()

    hits = []
    for part in re.split(r'<li class="b_algo"', html)[1:]:
        m = re.search(r'<h2[^>]*>.*?<a[^>]+href="(http[^"]+)"[^>]*>(.*?)</a>', part, re.S)
        if not m:
            continue
        title = clean(m.group(2))
        if not title:
            continue
        url = _html.unescape(m.group(1))
        sm = re.search(r"<p[^>]*>(.*?)</p>", part, re.S)
        snip = clean(sm.group(1)) if sm else ""
        if len(snip) > 220:
            snip = snip[:220] + "…"
        hits.append((title, url, snip))
        if len(hits) >= limit:
            break
    return hits


def _norm_hits(raw, limit=6):
    """把 ddgs 的返回规范成 (标题, 链接, 摘要)，顺手剔掉不能点的。"""
    out = []
    for r in raw or []:
        if not isinstance(r, dict):
            continue
        url = str(r.get("href") or r.get("url") or "")
        title = str(r.get("title") or "").strip()
        # brave 这类引擎给的是 /go/v1/xxxx 跳转链，点不开，丢掉
        if not title or not url.startswith("http"):
            continue
        body = " ".join(str(r.get("body") or "").split())
        if len(body) > 220:
            body = body[:220] + "…"
        out.append((title, url, body))
        if len(out) >= limit:
            break
    return out


def _search_via_ddgs(query, limit=6):
    """用 ddgs 检索。

    为什么不自己解析 HTML 了：搜索引擎一改版，正则就静默归零，而且各家的
    反爬方式还不一样（DDG 连请求两次就弹验证码）。ddgs 是 duckduckgo_search
    改名后的 metasearch 库，引擎解析坏了它发新版，我们不用跟着改正则。
    实测 backend="bing" 2.8 秒给 5 条真实 URL；duckduckgo/mojeek 当天被限流
    返回空——所以按 bing → duckduckgo → brave 顺序试，谁先出结果用谁。
    """
    try:
        from ddgs import DDGS
    except Exception:
        return []
    for backend in ("bing", "duckduckgo", "brave"):
        try:
            raw = DDGS(timeout=12).text(query, max_results=limit, backend=backend)
        except Exception:
            continue
        hits = _norm_hits(raw, limit)
        if hits:
            return hits
    return []


def _fmt_hits(src, hits):
    lines = ["（%s，%d 条）" % (src, len(hits))]
    for i, (title, link, snip) in enumerate(hits, 1):
        lines.append("%d. %s\n   %s" % (i, title, link))
        if snip:
            lines.append("   " + snip)
    return "\n".join(lines)


def _search_v2(query, n=8):
    """新检索链路：多引擎采集 → 相关性打分 → 垃圾过滤 → 补正文。

    为什么换掉 ddgs 单引擎：查「国产 CAD 二次开发 招聘」时 Bing 给的
    全是「国产剧集在线观看」这类 SEO 影视站，一条招聘信息都没有。
    单引擎决定上限，而且拿到什么返回什么、完全不判断相关性。
    新链路把 360 + Bing + ddgs 一起抓，按查询词命中率打分，娱乐站直接丢，
    最后给前两条补上页面正文，模型才有东西可用。
    出任何问题都返回空串，让调用方退回老链路——搜索是常用工具，
    不能因为新模块挂了就整体不可用。
    """
    try:
        import dfy_search as S
    except Exception:
        try:
            import sys
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import dfy_search as S
        except Exception:
            return ""
    try:
        hits = S.search(query, n=n, timeout=9)
        if not hits:
            return ""
        S.enrich(hits, top=2, max_chars=650, timeout=8)
        txt = S.format_hits(hits, header="（联网搜索：%s，%d 条）" % (query, len(hits)))
    except Exception:
        return ""
    if len(txt) > 3600:                      # 工具层 4000 字硬截断，这里留点余量
        txt = txt[:3600].rstrip() + "\n…[结果过长已截断]"
    return txt


def _impl_web_search(args):
    """注意：界面里跑的不是这个函数。

    主程序 `_agent_impls()` 用自己那份 `web_search()` 覆盖了本实现，
    所以真实调用链是 `大肥鱼AI.web_search → _dfy_search_hits → dfy_search`。
    本函数只在「别的 agent 直接调 dfy_tools.execute」时才生效，
    两份逻辑保持同源（都走 dfy_search），别只改一边。
    """
    query = str(args.get("query") or "").strip()
    if not query:
        return "（没给关键词）"
    import urllib.parse

    # 开关：DFY_SEARCH_V2=0 退回旧链路，方便出问题时一行切回去
    if os.environ.get("DFY_SEARCH_V2", "1") != "0":
        txt = _search_v2(query)
        if txt:
            return txt

    hits = _search_via_ddgs(query)
    if hits:
        return _fmt_hits("ddgs", hits)

    # ddgs 没装 / 三个引擎全挂：退回自己直抓 Bing 首页结果
    try:
        html = _http_get("https://cn.bing.com/search?setlang=zh-CN&q=" + urllib.parse.quote(query))
        hits = _bing_hits(html)
        if hits:
            return _fmt_hits("Bing 直抓", hits)
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
        return "[搜索没有返回结果] ddgs 无结果；Bing 直抓失败（%s）。可以换个说法再搜，或直接给个网址让我去读。" % err

    return "[搜索没有返回结果] ddgs 与 Bing 直抓都没拿到结果。可以换个说法再搜，或直接给个网址让我去读。"


def _impl_take_screenshot(args):
    try:
        from PIL import ImageGrab
        p = os.path.join(os.environ.get("TEMP") or ".", "dfy_tool_shot_%d.png" % int(time.time()))
        ImageGrab.grab(all_screens=True).save(p)
        return "截图已保存：%s" % p
    except Exception as e:
        return "[截图失败: %s]" % e


def _impl_open_path(args):
    path = str(args.get("path") or "").strip().strip('"')
    if not path or not os.path.exists(path):
        return "（路径不存在：%s）" % path
    os.startfile(path)                       # noqa: S606 - 明确就是要在本机打开
    return "已用默认程序打开：%s" % path


def _impl_library_search(a):
    try:
        import dfy_library as L
        return L.search_text(str(a.get("query") or ""), a.get("top") or 6)
    except Exception as e:
        return "资料库检索失败：%s: %s" % (type(e).__name__, e)


def _impl_library_read(a):
    try:
        import dfy_library as L
        return L.read_text(str(a.get("rel") or ""), a.get("offset") or 0, a.get("chars") or 4000)
    except Exception as e:
        return "读资料库失败：%s: %s" % (type(e).__name__, e)


def default_impls():
    return {
        "read_file": _impl_read_file,
        "list_dir": _impl_list_dir,
        "web_search": _impl_web_search,
        "run_python": _impl_run_python,
        "take_screenshot": _impl_take_screenshot,
        "open_path": _impl_open_path,
        "library_search": _impl_library_search,
        "library_read": _impl_library_read,
        # dsh_task 只有宿主能真跑（要起 DSH 内核），这里只给个明确提示
        "dsh_task": lambda a: {"ok": False,
                               "error": "dsh_task 需要由主程序执行（宿主没注入实现）"},
    }


def _selftest():
    """离线自检：工具表 / 风险识别 / 授权判定 / 策略文件热加载 / 纯标准库执行器。
    所有读写都在临时 DFY_DATA_DIR 里，不碰真实策略与审计。"""
    import shutil
    import sys
    import tempfile
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  << " + str(detail)[:240]))
        if not cond:
            ok = False

    names = [t["name"] for t in TOOLS]
    chk("tools nonempty & unique names", len(names) >= 10 and len(names) == len(set(names)), len(names))
    chk("by_name / schemas / public_list",
        by_name("read_file") is not None
        and any(s["function"]["name"] == "read_file" for s in schemas())
        and any(x["name"] == "read_file" for x in public_list()))

    r = analyze("read_file", {"path": "a.txt"})
    chk("analyze read_file -> read, not dangerous", r["level"] == "read" and not r["dangerous"], r)
    r = analyze("run_python", {"code": "import os; os.remove('x')"})
    chk("analyze run_python os.remove -> dangerous delete",
        r["level"] == "exec" and r["dangerous"] and "delete" in r["tags"], r)
    r = analyze("dsh_task", {"task": "请删除旧文件"})
    chk("analyze dsh_task task words -> danger_word", r["dangerous"] and r["tags"] == ["danger_word"], r)
    r = analyze("open_path", {"path": "C:/tmp/a.txt"})
    chk("analyze open_path txt -> write not dangerous", r["level"] == "write" and not r["dangerous"], r)

    host = mount_host_tools([{"name": "browser_use_tabs", "description": "tabs",
                              "parameters": {"url": {"type": "string", "required": True}}}], reason="selftest")
    t = by_name("browser_use_tabs")
    chk("mount_host_tools merges schema", host == 1 and t is not None and t["level"] == "read"
        and t["params"]["required"] == ["url"] and host_tools_mounted() and host_mount_reason() == "selftest", t)
    unmount_host_tools()
    chk("unmount_host_tools clears", by_name("browser_use_tabs") is None and not host_tools_mounted())

    old_env = os.environ.get("DFY_DATA_DIR")
    saved_data = dict(_DATA)
    saved_data["trusted"] = list(_DATA.get("trusted") or [])
    saved_session = set(_SESSION_TRUSTED)
    saved_state = dict(_STATE)
    tmp = tempfile.mkdtemp(prefix="dfy_tools_selftest_")
    try:
        os.environ["DFY_DATA_DIR"] = tmp
        _DATA.clear()
        _DATA.update({"policy": "ask", "trusted": [], "danger_always": True})
        _SESSION_TRUSTED.clear()
        _STATE.update({"mtime": -1.0, "loaded": False})

        chk("policy_path in temp data", os.path.dirname(policy_path()) == os.path.abspath(tmp), policy_path())
        chk("set_policy ask persists", set_policy("ask", danger_always=True) and os.path.exists(policy_path()))
        d = decide("read_file", args={"path": "a.txt"})
        chk("decide read-only -> readonly", d["allowed"] and d["rule"] == "readonly", d.get("rule"))
        d = decide("open_path", args={"path": "C:/tmp/a.txt"})
        chk("decide ask untrusted write -> ask_user", (not d["allowed"]) and d["ask_user"] and d["rule"] == "untrusted", d)
        d = decide("run_python", args={"code": "import os; os.remove('x')"})
        chk("decide dangerous -> danger_always", (not d["allowed"]) and d["ask_user"] and d["rule"] == "danger_always", d)
        d = decide("pwsh", args={"command": "rm -rf /tmp/x"}, source="dsh")
        chk("decide dsh unknown but dangerous -> danger_always", d["rule"] == "danger_always" and d["dangerous"], d)
        trust("open_path")
        d = decide("open_path", args={"path": "C:/tmp/a.txt"})
        chk("decide trusted -> allowed", d["allowed"] and d["rule"] == "trusted", d.get("rule"))
        untrust("open_path")
        d = decide("open_path", args={"path": "C:/tmp/a.txt"})
        chk("untrust restores ask", d["rule"] == "untrusted", d.get("rule"))
        session_trust("open_path")
        d = decide("open_path", args={"path": "C:/tmp/a.txt"})
        chk("decide session_trusted -> allowed", d["allowed"] and d["rule"] == "session_trusted", d.get("rule"))
        clear_session_trust()
        set_policy("auto")
        chk("auto allows normal exec",
            decide("run_python", args={"code": "print(1)"})["rule"] == "policy_auto")
        d = decide("run_python", args={"code": "import os; os.remove('x')"})
        chk("auto still asks dangerous", d["ask_user"] and d["rule"] == "danger_always", d.get("rule"))
        set_policy("deny")
        d = decide("open_path", args={"path": "C:/tmp/a.txt"})
        chk("deny rejects non-read only", (not d["allowed"]) and (not d["ask_user"]) and d["rule"] == "policy_deny", d)
        d = decide("read_file", args={"path": "a.txt"})
        chk("deny still allows read-only", d["allowed"] and d["rule"] == "readonly", d.get("rule"))
        chk("decide unknown tool (agent) allowed for execute error",
            decide("no_such_tool")["rule"] == "unknown")
        set_policy("ask")
        with open(policy_path(), "w", encoding="utf-8") as f:
            f.write("{broken json")
        _STATE.update({"mtime": -1.0, "loaded": False})
        lp = load_policy()
        chk("broken policy file surfaces error, keeps last policy", bool(lp.get("broken")) and lp["policy"] == "ask", lp)
        set_policy("ask")
        _STATE.update({"mtime": -1.0, "loaded": False})
        load_policy()
        chk("reload valid policy clears broken", not _DATA.get("broken"), _DATA.get("broken"))

        fp = os.path.join(tmp, "hello.txt")
        with open(fp, "w", encoding="utf-8") as f:
            f.write("你好ABC")
        impls = default_impls()
        res = execute("read_file", {"path": fp}, impls=impls, source="selftest")
        chk("execute read_file returns text", res["ok"] and "你好ABC" in res["content"], res)
        res = execute("list_dir", {"path": tmp}, impls=impls, source="selftest")
        chk("execute list_dir lists file", res["ok"] and "hello.txt" in res["content"], res)
        res = execute("no_such_tool", {}, impls=impls, source="selftest")
        chk("execute unknown tool -> ok False error", (not res["ok"]) and "未知工具" in res["error"], res)
        ev = threading.Event()
        ev.set()
        res = execute("read_file", {"path": fp}, impls=impls, cancel=ev, source="selftest")
        chk("execute cancelled -> error cancelled", (not res["ok"]) and res["error"] == "cancelled", res)
        res = execute("list_dir", {"path": tmp}, impls={"list_dir": lambda a: (time.sleep(0.4), "late")[1]},
                      timeout=0.05, source="selftest")
        chk("execute timeout enforced", (not res["ok"]) and "timeout" in res["error"], res)
    finally:
        if old_env is None:
            os.environ.pop("DFY_DATA_DIR", None)
        else:
            os.environ["DFY_DATA_DIR"] = old_env
        _DATA.clear()
        _DATA.update(saved_data)
        _SESSION_TRUSTED.clear()
        _SESSION_TRUSTED.update(saved_session)
        _STATE.clear()
        _STATE.update(saved_state)
        shutil.rmtree(tmp, ignore_errors=True)
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("usage: dfy_tools.py --selftest")