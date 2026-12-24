"""dfy_dshsdk.py — 大肥鱼常驻工作区（dfysdk）。

dfy_dshwork.py 走的是「一次性内核」：`node dsh --profile dfyheadless --json <任务>`，
任务跑完进程就退，所以只能在**轮次之间**插话（列队 / 插队）。

本模块换成官方常驻通道：`node dsh --profile dfysdk` 是一台 stdio JSON-RPC
服务（dsh-sdk-app），一个会话在进程里长期活着，于是三段投递全都可用：

    session/prompt     列队：这一轮跑完再领
    session/steer      引导：当前这一步跑完立刻并进去（真正的实时改向）
    session/interrupt  停止：中止当前轮，队列保留

前两个不是我们发明的，是内核 agent-loop 原生的 followup / steer；官方 SDK
server 只把 prompt 接到了 followup，steer 没暴露，所以 dfysdk profile 挂的是
本地 fork 的 server（profiles/dfysdk/dfy-sdk-steer）。

对外接口刻意和 dfy_dshwork 对齐：submit / poll / cancel，另加 steer。
"""

from __future__ import annotations

import json
import hashlib
import os
import pathlib
import re
import shutil
import subprocess
import threading
import time
import uuid

HERE = pathlib.Path(__file__).resolve().parent
DATA = pathlib.Path(os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu_v2\data")
ROOT = DATA / "dshwork"
ROOT.mkdir(parents=True, exist_ok=True)
HIST = ROOT / "sessions.jsonl"

# 工作区本地档的推理强度（工作模式手动档，默认 high）。存在 data 下，由「新工作任务」
# 面板读写；_local_provider_yaml 写成模型 reasoningEfforts + provider 默认 reasoning，
# initialize 时再显式带 reasoningEffort（正在跑的会话按 _sig_of 指纹自动重建换挡）。
EFFORT_CHOICES = (("off", "关"), ("low", "低"), ("high", "高"), ("xhigh", "极高"))
EFFORT_DEFAULT = "high"


def _effort_file() -> pathlib.Path:
    return DATA / "work_effort.json"


def _effort() -> str:
    try:
        raw = json.loads(_effort_file().read_text(encoding="utf-8")) or {}
        lv = str(raw.get("level") or "").strip().lower()
        if lv in dict(EFFORT_CHOICES):
            return lv
    except Exception:
        pass
    return EFFORT_DEFAULT


def effort_info() -> dict:
    return {"ok": True, "level": _effort(), "default": EFFORT_DEFAULT,
            "levels": [{"id": k, "label": v} for k, v in EFFORT_CHOICES]}


def set_effort(level: str = "") -> dict:
    lv = str(level or "").strip().lower()
    if lv not in dict(EFFORT_CHOICES):
        return {"ok": False, "error": "不支持的推理强度：%s（可选 off/low/high/xhigh）" % lv}
    try:
        p = _effort_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"level": lv}, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception as exc:
        return {"ok": False, "error": "保存失败：%s" % str(exc)[:200]}
    # profile 里的 provider 默认档同步成新值；已在跑的会话下次提交时按指纹自动换内核
    ensure_profile()
    return {"ok": True, "level": lv}


DSH_HOME = pathlib.Path(os.environ.get("DFY_DSH_HOME") or (HERE / "dsh_web" / "dshhome"))
DSH_BIN = DSH_HOME.parent / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"


def _pick_node() -> str:
    """优先系统 node（v24 稳定版），别落到沙箱里那份。"""
    for p in (r"C:\Program Files\nodejs\node.exe", shutil.which("node") or ""):
        if p and pathlib.Path(p).exists():
            return p
    return "node"


NODE = os.environ.get("DFY_NODE") or _pick_node()
BUN = os.environ.get("DFY_BUN") or r"G:\dafeiyu_v2\bun\bun-windows-x64\bun.exe"
CWD = os.environ.get("DFY_DSH_CWD") or str(HERE)
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_ON_SETTLE = None


def _env() -> dict:
    e = os.environ.copy()
    e["DSH_HOME"] = str(DSH_HOME)
    if pathlib.Path(BUN).exists():
        e["OUR_FREE_MODEL_BUN"] = BUN
    e.setdefault("HTTP_PROXY", "http://127.0.0.1:7897")
    e.setdefault("HTTPS_PROXY", "http://127.0.0.1:7897")
    e["PYTHONIOENCODING"] = "utf-8"
    extra = r"G:\dafeiyu_v2\bin"
    key = "Path" if "Path" in e else ("PATH" if "PATH" in e else "Path")
    cur_path = e.get(key) or ""
    if extra.lower() not in cur_path.lower():
        e[key] = extra + ";" + cur_path
    return e
TIMEOUT = int(os.environ.get("DFY_DSH_TIMEOUT") or 3600)
IDLE = int(os.environ.get("DFY_DSH_SDK_IDLE") or 7200)
PROFILE = os.environ.get("DFY_DSH_SDK_PROFILE") or "dfysdk"
# 工作内核不再死钉本地 Basalt：provider/model 每次启动时按主模型模式现算
# （云端模式 ⇒ cloud 提供方走 cloud_config 的云端主模型；本地模式 ⇒ basalt 走 11437）。
# 这两个常量只留作本地模式的默认值 / 调试环境变量的兜底。
PROVIDER = os.environ.get("DFY_DSH_SDK_PROVIDER") or "basalt"
MODEL = os.environ.get("DFY_DSH_SDK_MODEL") or "qwen4-quality"
_CLOUD_ENV_KEY = "DFY_CLOUD_API_KEY"
# 模型入口。默认走工作区采样中转 11437；排查上下文用量时可临时指到
# tools/ctx_probe_proxy.py（11438）看真实 prompt/completion token。
BASALT_BASE = os.environ.get("DFY_BASALT_BASE") or "http://127.0.0.1:11437/v1"
# 工作模式跑的是用户自己派的活，不该被沙箱挡住（headless 那条也一样没开审批通道）。
PERMISSION = os.environ.get("DFY_DSH_PERMISSION_MODE") or "danger-full-access"

STEER = HERE / "dfy-sdk-steer"          # fork 出来的 server（进 git，跟仓走）
GUARD = HERE / "dfy-delete-guard"       # 删除阈值判定的硬闸门（进 git，跟仓走）
APPROVAL_GUARD = HERE / "dfy-approval-guard"  # 高危/写执行工具需授权闸门（回连主界面）
PDF_FORM = HERE / "dfy-pdf-form"        # PDF 表单域枚举/填写（进 git，跟仓走）
MEM_SEARCH = HERE / "dfy-memory-search" # 工作内核主动记忆检索（只读端点回连）
PROFILE_DIR = DSH_HOME / "profiles" / PROFILE
NM_DIR = PROFILE_DIR / "node_modules"
PROFILE_PKG = PROFILE_DIR / "package.json"
# 共用技能目录：主对话网关读它，内核也读它（经 $DSH_HOME/skills 目录联接）。
# 一处内容、两边生效，不再各存一份副本。
SHARED_SKILLS = pathlib.Path(os.environ.get("DFY_SKILLS_DIR") or r"G:\dafeiyu_v2\skills")
DSH_SKILLS = DSH_HOME / "skills"

_BUNDLES = [
    "@deepseek-ai/dsh-base",
    "dsh-our-free-model",
    "@openviking/dsh-memory-plugin",
    "@tt-a1i/archify-dsh",
    # 出图（generate_image / edit_image / generate_images…）只在创作模式要，
    # 工作模式挂着白占 ~1.7 万字符的工具 schema（约 5k token），先不挂。
    # "dsh-image-gen",
    # 浏览器自动化（插件市场现成件，dsh-browser-use-automation 1.0.1）：
    # 只用 playwright-core 驱动本机 Chrome/Edge，不下载浏览器内核，默认无界面，
    # 提供 browser_use_* 一组工具（open/snapshot/click/type/read/screenshot/pdf…）。
    # [v2 0.3.0] dsh-browser-use-automation@1.0.1 engines/peer 限定 <0.3.0、npm 无新版，v2 移除
    # PPT：dsh-ppt 0.20.5（市场件；1.x 要求 dsh≥0.2.2，本机 0.2.1 只能钉这一版）。
    # 注册技能 dsh-ppt + 工具 ppt_create / ppt_themes，出 HTML 放映与可编辑 PPTX。
    "dsh-ppt",
    # 中文公文版式（方正小标宋/仿宋 29 磅/页码等）。自动套版默认关，只在提到“公文”或显式调工具时生效。
    "dsh-docx-format",
    "@deepseek-ai/dsh-sdk-app",
]

# 内核常驻配置模板（外置）：改配置/加插件只动模板，不再在 Python 字符串里拼 YAML。
# ensure_profile() 读入后替换占位符，写到 profiles/dfysdk/cordis.patch.yml。
_PATCH_FILE = HERE / "dfy_cordis_patch.template.yml"
_PATCH = _PATCH_FILE.read_text(encoding="utf-8")


def _rules_yaml(tgt=None) -> str:
    """把 dfy-work-rules.md 包成 system-prompt.personaSuffix 的 YAML 段。

    用块标量 |- 内联，正文里的引号/冒号/反引号都不用转义；统一缩进到 6 空格，
    空行保持为空，避免被 YAML 当成块结束。子代理并发提示按本地/云端替换。
    """
    try:
        text = (HERE / "dfy-work-rules.md").read_text(encoding="utf-8").strip()
    except Exception:
        return ""
    text = text.replace("__SUBAGENT_CONCURRENCY_RULE__", _subagent_rule(tgt))
    text = text.replace("__LOCAL_TOOL_NOTE__", _local_tool_note(tgt))
    text = text.replace("__LOCAL_LONG_TASK_NOTE__", _local_long_task_note(tgt))
    # 类脑二期 ACE：把确认过的「经验手册」条目拼进工作规则末尾（没条目/出错则不加）；
    # rules_sig 对 _rules_yaml 取 sha1，playbook 变了会自动触发内核 patch 重建。
    try:
        import dfy_playbook as _pb_mod
        _pb_txt = (_pb_mod.render_for_rules() or "").strip()
        if _pb_txt:
            text = text.rstrip() + "\n\n" + _pb_txt
    except Exception:
        pass
    # 类脑四期 P1：分层滚动摘要（会话层 → 全局 digest，每晚巩固时刷新；只作线索）
    try:
        import dfy_consolidate as _cs_mod
        _sum_txt = (_cs_mod.render_summaries() or "").strip()
        if _sum_txt:
            text = (text.rstrip() + "\n\n## 近期对话摘要（滚动摘要，每晚更新；只作线索，细节以当前对话与记忆为准）\n"
                    + _sum_txt)
    except Exception:
        pass
    # 类脑四期 P1：上下文折叠（轻量版，规则层提示；内核级协议未改）
    text = (text.rstrip() + "\n\n## 上下文折叠（省上下文）\n"
            "分支探索、长日志排查、多步工具的中间过程尽量在子任务内部消化，回到主任务只保留结论、改动清单与未决问题；"
            "需要细节再回查，不要把大段原始输出反复贴回上下文。")
    body = "\n".join(("      " + ln) if ln.strip() else "" for ln in text.splitlines())
    return ("- id: system-prompt\n"
            "  config:\n"
            "    personaSuffix: |-\n" + body + "\n")


def _sync_fork() -> None:
    """把仓库里的 fork 同步进 profile 目录。

    Node 的 ESM 解析是从插件文件位置逐级向上找 node_modules，
    所以 fork 必须待在 profile 里（那里能解析到 dsh_web/node_modules 的
    @deepseek-ai/*），不能直接指向源码目录。
    """
    for src, sub, rels in ((STEER, "dfy-sdk-steer", ("package.json", "lib/index.js")),
                           (GUARD, "dfy-delete-guard", ("package.json", "lib/index.js")),
                           (APPROVAL_GUARD, "dfy-approval-guard", ("package.json", "lib/index.js")),
                           # PDF 那侧多一个 python 脚本：仓库里在 tools/，落到插件的 lib/
                           (PDF_FORM, "dfy-pdf-form", ("package.json", "lib/index.js",
                                                       "lib/dfy_pdf_form.py")),
                           (MEM_SEARCH, "dfy-memory-search", ("package.json", "lib/index.js"))):
        dst = PROFILE_DIR / sub
        dst.mkdir(parents=True, exist_ok=True)
        for rel in rels:
            s = src / rel if not rel.startswith("lib/dfy_pdf_form") else HERE / "tools" / "dfy_pdf_form.py"
            d = dst / rel
            if not s.exists():
                continue
            d.parent.mkdir(parents=True, exist_ok=True)
            try:
                if d.exists() and d.read_bytes() == s.read_bytes():
                    continue
                d.write_bytes(s.read_bytes())
            except Exception:
                pass


def _sync_trash() -> None:
    """把回收站删除器装到 G:\\dafeiyu_v2\\bin（幂等）。

    内核里的 pwsh 执行 dfy-trash 靠这个目录；它不在 git 仓里的部署位置，
    所以每次建 profile 时补一份，换机/重装不用手工拷。
    """
    src = HERE / "tools" / "dfy-trash"
    dst = pathlib.Path(os.environ.get("DFY_BIN_DIR") or r"G:\dafeiyu_v2\bin")
    if not src.exists():
        return
    try:
        dst.mkdir(parents=True, exist_ok=True)
        for f in ("dfy-trash.ps1", "dfy-trash.cmd"):
            s, d = src / f, dst / f
            if s.exists() and (not d.exists() or d.read_bytes() != s.read_bytes()):
                d.write_bytes(s.read_bytes())
    except Exception:
        pass


def _link_shared_skills() -> str:
    """把内核的 user 级技能根指到共用技能目录（目录联接，幂等）。

    dsh-skill-filesystem 的六个发现根里，`$DSH_HOME/skills` 是 user-dsh（rank 400），
    优先级高于包自带（bundled，rank 600）——放这里等于"主对话网关和内核读同一份文件"，
    不再各存一份副本。该根默认开 fs watch，改 SKILL.md 不用重启内核。
    只建联接、不复制内容；共用目录不存在就什么都不做。
    """
    try:
        if not SHARED_SKILLS.is_dir():
            return "shared-missing"
        # 内核技能目录已经存在（可能是早先建好的实体目录/旧链接）时，
        # 不能整个跳过：把共用目录里新增的技能逐个补建目录联接，
        # 否则像 novel-rolecard 这类后来加的技能工作模式永远看不到。
        if DSH_SKILLS.exists():
            added = 0
            linked = 0
            try:
                for p in SHARED_SKILLS.iterdir():
                    if not p.is_dir():
                        continue
                    dst = DSH_SKILLS / p.name
                    if dst.exists():
                        continue
                    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(p)],
                                       capture_output=True,
                                       creationflags=_CREATE_NO_WINDOW)
                    if dst.exists():
                        linked += 1
                return "exists+%d" % linked
            except Exception:
                return "exists"
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(DSH_SKILLS), str(SHARED_SKILLS)],
                           capture_output=True,
                           creationflags=_CREATE_NO_WINDOW)
        if DSH_SKILLS.exists():
            return "linked"
        # mklink 的输出是 GBK，按字节收、忽略坏字符，别让解码异常冒到日志里
        msg = (r.stderr or r.stdout or b"").decode("utf-8", "ignore").strip()[:80]
        return "fail: " + (msg or "未知原因")
    except Exception as exc:
        return "error: %s" % exc


def _yaml_str(v) -> str:
    """JSON 字符串就是合法 YAML 双引号标量，统一走它避免转义踩坑。"""
    return json.dumps(str(v or ""), ensure_ascii=False)


# ---------------------------------------------------------------- 子代理配置（本地/云端分开）
# 本地模型只有一个推理槽：活跃子代理上限 1（再并发会由内核拒绝，不是排队）；
# 云端没有本地槽位限制：max_active_subagents=0 表示不额外设限（落成内核可接受的大值）。
_SUBAGENT_DEFAULTS = {
    "local": {"max_depth": 1, "max_active_subagents": 1},
    "cloud": {"max_depth": 1, "max_active_subagents": 0},
}
_SUBAGENT_UNLIMITED = 99999


def _subagent_cfg(tgt=None) -> dict:
    """读取 data\\subagent_config.json 里 local / cloud 各自的子代理配置。"""
    t = tgt or _target()
    mode = "cloud" if str(t.get("provider") or "") == "cloud" else "local"
    cfg = dict(_SUBAGENT_DEFAULTS.get(mode) or _SUBAGENT_DEFAULTS["local"])
    try:
        p = DATA / "subagent_config.json"
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            blk = raw.get(mode) if isinstance(raw, dict) else None
            if isinstance(blk, dict):
                for k in ("max_depth", "max_active_subagents"):
                    if k in blk and blk[k] is not None:
                        cfg[k] = int(blk[k])
    except Exception:
        pass
    try:
        cfg["max_depth"] = max(0, int(cfg.get("max_depth", 1)))
    except Exception:
        cfg["max_depth"] = 1
    try:
        v = int(cfg.get("max_active_subagents", 1))
    except Exception:
        v = 1
    if mode == "local":
        cfg["max_active_subagents"] = max(1, v)
    else:
        cfg["max_active_subagents"] = v if v > 0 else _SUBAGENT_UNLIMITED
    cfg["mode"] = mode
    return cfg


def _subagent_config_yaml(tgt=None) -> str:
    c = _subagent_cfg(tgt)
    return ("- id: subagent\n"
            "  config:\n"
            "    maxDepth: %d\n"
            "    maxActiveSubagents: %d\n" % (c["max_depth"], c["max_active_subagents"]))


def _subagent_rule(tgt=None) -> str:
    c = _subagent_cfg(tgt)
    if c.get("mode") == "cloud":
        return ("**云端子代理并发**：当前走云端模型，没有本地单槽限制；互不依赖的子任务可以一次并行派发多个子代理，"
                "不必逐个等待返回，有先后依赖的仍按顺序做。只为真正独立、能省上下文或并行省时的活派子代理。")
    return ("**本地子代理并发**：本机本地模型只有 1 个推理槽，活跃子代理上限硬性为 1，"
            "同一轮里同时调用多次 subagent 会直接报 subagent limit reached。"
            "每次只派 1 个子代理，等它返回结果后再派下一个；不要在同一轮并行调用多个 subagent，"
            "也不要拿并行当提速，只为隔离上下文逐个派。")


def _is_local_target(tgt=None) -> bool:
    t = tgt or _target()
    return str(t.get("provider") or "").lower() == "basalt"


# 本地 32K 档（质量 / 无审查）：DSH 0.3.0 PTC 工具 SDK 约 3.5 万 token，超过窗口。
# 阈值取 48K，只对 32K 档做精简；本地 128K 速度档和云端仍用完整工具集。
_LOCAL_TRIM_MAX_CONTEXT = 49152


def _local_compact(tgt=None) -> bool:
    t = tgt or _target()
    if not _is_local_target(t):
        return False
    ctx = int((t.get("local") or {}).get("context") or 0)
    return 0 < ctx <= _LOCAL_TRIM_MAX_CONTEXT


def _tool_registry_yaml(tgt=None) -> str:
    """本地模型走原生工具调用（Qwen4 兼容 OpenAI tools），云端走 PTC。"""
    if _is_local_target(tgt):
        return ("- id: tool-registry-native\n  disabled: false\n"
                "- id: tool-registry-ptc\n  disabled: true")
    return ("- id: tool-registry-native\n  disabled: true\n"
            "- id: tool-registry-ptc\n  disabled: false")


def _local_tool_trim(tgt=None) -> str:
    """本地 32K 档停掉大 schema / 与后台工作模式无关的插件，给回答和工具结果留空间。"""
    if not _local_compact(tgt):
        return ""
    return "\n".join([
        "",
        "# [v2] 本地 32K 档工具瘦身（实测提示词由 ~3.5 万降到 ~1.6 万 token）：",
        "# 浏览器自动化、定时任务、插件/内核检查、present、ask_user 在本地 32K 档关闭；",
        "# 需要这些能力时切云端或本地速度档（128K）。",
        "- id: inner-browser-use",
        "  disabled: true",
        "- id: tool-schedule",
        "  disabled: true",
        "- id: tool-plugin-manager",
        "  disabled: true",
        "- id: tool-cordis",
        "  disabled: true",
        "- id: present",
        "  disabled: true",
        "- id: tool-ask-user",
        "  disabled: true",
        "",
    ])


def _local_tool_note(tgt=None) -> str:
    if not _local_compact(tgt):
        return ""
    return ("**本地 32K 档工具范围**：当前是本地 32K 档，浏览器自动化、定时任务、"
            "present / ask_user / 插件管理等大提示词工具已关闭；文件、命令、子代理、"
            "Office/PPT、PDF 表单、记忆检索和联网搜索仍可用。需要被关闭的能力时，"
            "先说明限制并建议切到云端或本地速度档（128K）。")


def _local_long_task_note(tgt=None) -> str:
    """本地 32K 档的长任务补充约束：把云端那套编排协议按 32K + 原生工具收紧。"""
    if not _local_compact(tgt):
        return ""
    return ("- **本地 32K 档长任务补充**：单步输出上限 8192 tokens；长任务拆成更小批次"
            "（每批建议不超过 5 条，首批先做 1 条验证格式），`task_state.json`、每批产物和校验结果都落盘，"
            "只把摘要和文件路径留在回复里。计数、过滤、去重、校验统一用 `pwsh` 调 Python/脚本；"
            "本档没有 `run_code`，预计超过 90 秒的命令用后台 job 运行并轮询输出。"
            "浏览器自动化、定时任务、present / ask_user / 插件管理在本档不可用，"
            "需要时先说明限制并建议切云端或本地速度档（128K）；子代理一次只派 1 个。")


def _cloud_cfg() -> dict:
    """当前主模式为云端且云端主模型配置齐时，返回云端块；否则 {}。

    主程序 api_base.cloud_block() 与主对话完全同源：改设置页的云端模型
    / base_url / key，工作内核下一次启动或换挡时自动跟随。
    """
    try:
        import api_base
        c = api_base.config()
        if api_base.active_mode(c) != "cloud":
            return {}
        blk = api_base.cloud_block(c)
        base = str(blk.get("base_url") or "").strip().rstrip("/")
        model = str(blk.get("model") or "").strip()
        if not base or not model:
            return {}
        models = [m for m in (blk.get("models") or [])
                  if isinstance(m, dict) and str(m.get("id") or "").strip()]
        wire = str(blk.get("wire") or "openai").strip().lower()
        if wire and wire != "openai":
            # 工作内核 llm-pi-ai 这里只声明了 openai-completions 协议；
            # 其他协议（anthropic 等）不硬套，退回本地 Basalt。
            return {}
        return {"base_url": base, "api_key": str(blk.get("api_key") or "").strip(),
                "model": model, "models": models, "wire": wire,
                "proxy": str(blk.get("proxy") or "").strip()}
    except Exception:
        return {}


def _deepseek_search_key() -> str:
    """DeepSeek 官方 API key（和云端块同源），供 DSH 联网搜索/抓取插件用。

    不看主模型模式：即使切回本地 Basalt 聊天，只要云端块里是 DeepSeek 官方 key，
    工作内核的 web_search / web_fetch 仍然可用。其他厂商 key 不误当 DeepSeek 用。
    """
    try:
        import api_base
        blk = api_base.cloud_block(api_base.config())
        key = str(blk.get("api_key") or "").strip()
        base = str(blk.get("base_url") or "").strip().lower()
        if key and "deepseek.com" in base:
            return key
    except Exception:
        pass
    return ""


def _web_patch() -> str:
    """工作内核联网搜索/抓取插件配置。

    内置默认是 deepseek-official（Anthropic Messages 搜索，每搜一次要跑一轮
    模型、慢且费 token，缺 DEEPSEEK_API_KEY 时直接报
    WEB_PROVIDER_CREDENTIAL_MISSING）。这里改用 DeepSeek 新版 Search / Fetch API
    （/v1/tools/search 与 /v1/tools/fetch，直连、不耗模型 token；Fetch 还能处理
    跨域跳转/JS 站点）。没配 DeepSeek key 时不写这段，保持内置默认。
    """
    if not _deepseek_search_key():
        return ""
    return (
        "- id: web\n"
        "  config:\n"
        "    searchProvider: deepseek-search-api\n"
        "    fetchProvider: deepseek-fetch-api\n"
    )


def _target() -> dict:
    """这一轮工作该用的 provider / model。

    优先级：显式 DFY_DSH_SDK_PROVIDER / DFY_DSH_SDK_MODEL 环境变量 > 主模型模式。
    云端模式但云端配置缺地址/模型时退回本地 Basalt，至少不会指向不存在的路由。
    """
    cloud = _cloud_cfg()
    info = _local_info()
    local_model = str(info.get("model") or MODEL or "qwen4-quality")
    env_p = (os.environ.get("DFY_DSH_SDK_PROVIDER") or "").strip()
    env_m = (os.environ.get("DFY_DSH_SDK_MODEL") or "").strip()
    if env_p:
        provider = env_p
        model = env_m or (cloud["model"] if provider == "cloud" and cloud else local_model)
    elif cloud:
        provider, model = "cloud", env_m or cloud["model"]
    else:
        provider, model = "basalt", env_m or local_model
    if provider == "cloud" and not cloud:
        provider, model = "basalt", env_m or local_model
    out = {"provider": provider, "model": model,
           "cloud": cloud if provider == "cloud" else {}}
    # 本地档位/上下文/输出上限也进指纹：启动器换了档位，内核下次提交自动重建
    out["local"] = info
    # 推理强度只对本地 basalt 生效（cloud 段没声明 reasoningEfforts，乱传会被内核拒）
    out["reasoning"] = _effort() if provider == "basalt" else ""
    return out


def _sig_of(t: dict) -> tuple:
    """内核换挡指纹：provider / model / 端点 / 密钥 / 模型能力 / 规则变了都得重建。"""
    cl = t.get("cloud") or {}
    ds_key = _deepseek_search_key()
    loc = t.get("local") or {}
    cloud_models = tuple(sorted(
        (str(m.get("id") or ""), str(m.get("context") or ""),
         str(m.get("max_tokens") or ""), bool(m.get("vision")),
         bool(m.get("thinking")), bool(m.get("tools")))
        for m in (cl.get("models") or []) if isinstance(m, dict)
    ))
    try:
        rules_sig = hashlib.sha1(_rules_yaml(t).encode("utf-8")).hexdigest()
    except Exception:
        rules_sig = ""
    try:
        patch_sig = hashlib.sha1(
            (_tool_registry_yaml(t) + _local_tool_trim(t) + _subagent_config_yaml(t)
             ).encode("utf-8")).hexdigest()
    except Exception:
        patch_sig = ""
    return (t.get("provider"), t.get("model"), cl.get("base_url"),
            t.get("reasoning") or "",
            len(str(cl.get("api_key") or "")), hash(str(cl.get("api_key") or "")),
            hash(ds_key), cloud_models,
            tuple(sorted((str(k), str(v)) for k, v in loc.items())),
            tuple(sorted((str(k), str(v)) for k, v in _subagent_cfg(t).items())),
            rules_sig, patch_sig)


def _cloud_provider_yaml(cloud: dict) -> str:
    """把云端主模型生成成 llm-pi-ai 的 providers.cloud 段（6 空格缩进）。"""
    if not cloud or cloud.get("wire", "openai") != "openai":
        return ""
    base = str(cloud.get("base_url") or "").strip().rstrip("/")
    if not base:
        return ""
    models = [m for m in (cloud.get("models") or [])
              if str(m.get("scope") or "").strip().lower() != "local"
              and m.get("tools") is not False]
    main_id = str(cloud.get("model") or "").strip()
    if main_id and not any(str(m.get("id")) == main_id for m in models):
        # 主模型不在清单里也补进去（比如手填了新模型名还没同步 models）
        models.append({"id": main_id, "name": main_id, "context": 131072,
                       "max_tokens": 8192})
    if not models:
        return ""
    main_meta = next((m for m in models if str(m.get("id")) == main_id), {})
    ctx = int(main_meta.get("context") or 131072)
    maxout = int(main_meta.get("max_tokens") or 8192)
    L = [
        "      cloud:",
        "        displayName: " + _yaml_str("云端主模型"),
        "        apiKeyEnv: " + _CLOUD_ENV_KEY,
        "        api: openai-completions",
        "        baseURL: " + _yaml_str(base),
        "        defaultContextWindow: %d" % ctx,
        "        defaultMaxTokens: %d" % maxout,
        "        models:",
    ]
    for m in models:
        mid = str(m.get("id") or "").strip()
        if not mid:
            continue
        name = str(m.get("name") or mid)
        mctx = int(m.get("context") or ctx)
        mmax = int(m.get("max_tokens") or maxout)
        L.append("          - id: " + _yaml_str(mid))
        L.append("            name: " + _yaml_str(name))
        L.append("            contextWindow: %d" % mctx)
        L.append("            maxTokens: %d" % mmax)
        if m.get("vision"):
            L.append("            input: [text, image]")
        else:
            L.append("            input: [text]")
    return "\n".join(L)


def _local_info() -> dict:
    """工作模式使用的本地 Basalt 档位：与主对话/设置页同一来源（api_base.local_block）。

    设置页选的是本地哪一档、启动器实际拉起的是哪一档，都以当前 8090 实际加载
    的模型和上下文为准；不再写死 qwen4-quality / 32K，否则启动器切到速度档
    （128K）或质量档时，工作内核仍按 32K 估算输出预算，提示词一接近 32K
    就被截成 max_tokens=1，回合直接以 max-tokens 结束。
    """
    try:
        import api_base
        c = api_base.config()
        lb = api_base.local_block(c)
        served = str(lb.get("served") or "").strip()
        model = str(lb.get("model") or c.get("local_model") or MODEL or "qwen4-quality").strip()
        models = lb.get("models") or []
        meta = next((m for m in models
                     if isinstance(m, dict) and str(m.get("id") or "") == model), {})
        ctx = int(lb.get("max_context") or 0) or int(meta.get("context") or 0) or 32768
        maxout = int(meta.get("max_tokens") or 0) or 8192
        # 输出上限别超过窗口 1/4：16K 档给 4K，32K 档 8K，128K 档按模型配置（最高 32K；当前速度档 16K）
        maxout = max(512, min(maxout, max(1024, ctx // 4)))
        vision = bool(meta.get("vision")) if meta else False
        h = api_base.local_health(c, timeout=0.8) or {}
        if h and "images" in h:
            vision = bool(h.get("images"))
        name = str(meta.get("name") or "").strip() or ("Qwen4 本地 · " + model)
        return {"model": model, "served": served, "context": ctx,
                "max_tokens": maxout, "vision": vision, "name": name}
    except Exception:
        return {"model": MODEL or "qwen4-quality", "served": "", "context": 32768,
                "max_tokens": 8192, "vision": True, "name": "Qwen4 本地"}


def _local_provider_yaml(info: dict) -> str:
    """生成 basalt provider 段（6 空格缩进），模型与上下文按当前实际档位动态写。"""
    info = info or _local_info()
    ctx = int(info.get("context") or 32768)
    maxt = int(info.get("max_tokens") or 8192)
    vis = bool(info.get("vision"))
    L = [
        "      basalt:",
        "        displayName: " + _yaml_str("Basalt 本地"),
        "        apiKeyEnv: BASALT_API_KEY",
        "        api: openai-completions",
        "        baseURL: " + _yaml_str(BASALT_BASE),
        "        defaultContextWindow: %d" % ctx,
        "        defaultMaxTokens: %d" % maxt,
        "        reasoning: " + _effort(),
        "        models:",
        "          - id: " + _yaml_str(info.get("model") or "qwen4-quality"),
        "            name: " + _yaml_str(info.get("name") or "Qwen4 本地"),
        "            contextWindow: %d" % ctx,
        "            maxTokens: %d" % maxt,
        "            input: " + ("[text, image]" if vis else "[text]"),
        "            supportsVision: " + ("true" if vis else "false"),
        "            reasoningEfforts:",
        # 键必须是 DSH 的 THINKING_LEVELS；off 写 "none" 才能真正关思考（写 null 会被理解成"支持但不发"）
        '              "off": "none"',
        "              low: low",
        "              high: high",
        "              xhigh: xhigh",
    ]
    return "\n".join(L)


def _read_pkg() -> dict:
    try:
        return json.loads(PROFILE_PKG.read_text(encoding="utf-8"))
    except Exception:
        return {"name": "dsh-profile-" + PROFILE, "private": True,
                "dependencies": {}, "dsh": {"profile": {"bundles": []}}}


def _write_pkg(pkg: dict) -> None:
    PROFILE_PKG.parent.mkdir(parents=True, exist_ok=True)
    PROFILE_PKG.write_text(json.dumps(pkg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _bundles(pkg: dict = None) -> list:
    pkg = pkg if pkg is not None else _read_pkg()
    try:
        return list(pkg["dsh"]["profile"]["bundles"])
    except Exception:
        return []


def _profile_model() -> str:
    """从 profile 的 cordis.patch.yml 里读当前默认模型，读不到就留空。"""
    try:
        for line in (PROFILE_DIR / "cordis.patch.yml").read_text(encoding="utf-8").splitlines():
            st = line.strip()
            if st.startswith("model:"):
                return st.split(":", 1)[1].strip().strip("'\"")
    except Exception:
        pass
    return ""


def ensure_profile() -> dict:
    """把 dfysdk profile 建齐（幂等），保留市场装进来的额外插件 bundles。"""
    try:
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        if not PROFILE_PKG.exists():
            _write_pkg({"name": "dsh-profile-" + PROFILE, "private": True,
                        "dependencies": {}, "dsh": {"profile": {"bundles": list(_BUNDLES)}}})
        else:
            pkg = _read_pkg()
            cur = _bundles(pkg)
            extras = [b for b in cur if b not in _BUNDLES and b != "@deepseek-ai/dsh-headless"]
            want_b = list(_BUNDLES[:-1]) + extras + [_BUNDLES[-1]]
            if cur != want_b:
                pkg.setdefault("dsh", {}).setdefault("profile", {})["bundles"] = want_b
                _write_pkg(pkg)
        cy = PROFILE_DIR / "cordis.yml"
        if not cy.exists():
            cy.write_text("[]\n", encoding="utf-8")
        pf = PROFILE_DIR / "cordis.patch.yml"
        tgt = _target()
        want = (_PATCH.replace("__DFY_WORK_RULES__", _rules_yaml(tgt))
                .replace("__SUBAGENT_CONFIG__", _subagent_config_yaml(tgt).rstrip("\n"))
                .replace("__TOOL_REGISTRY__", _tool_registry_yaml(tgt))
                .replace("__LOCAL_TRIM__", _local_tool_trim(tgt).rstrip("\n"))
                .replace("__BASALT_PROVIDER__", _local_provider_yaml(tgt.get("local") or _local_info()))
                .replace("__CLOUD_PROVIDER__", _cloud_provider_yaml(tgt.get("cloud") or {}))
                .replace("__DEFAULT_PROVIDER__", str(tgt.get("provider") or "basalt"))
                .replace("__DEFAULT_MODEL__", _yaml_str(tgt.get("model") or "qwen4-quality"))
                .replace("__WEB_PATCH__", _web_patch()))
        if not pf.exists() or want != pf.read_text(encoding="utf-8"):
            pf.write_text(want, encoding="utf-8")
        _sync_fork()
        _sync_trash()
        skills = _link_shared_skills()
        return {"ok": True, "dir": str(PROFILE_DIR), "skills": skills,
                "skills_dir": str(DSH_SKILLS), "skills_src": str(SHARED_SKILLS)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ---------------------------------------------------------------- 历史 / 插件管理
# 从原 dfy_dshwork 迁入，目标 profile 固定为 dfysdk（大肥鱼唯一工作内核）。

def history(limit: int = 30) -> list:
    rows = []
    try:
        with HIST.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        return []
    return rows[-limit:][::-1]


def open_dir() -> str:
    return str(ROOT)


def info() -> dict:
    ensure_profile()
    return {
        "ok": True, "profile": PROFILE, "model": _profile_model(),
        "home": str(DSH_HOME), "engine": DSH_BIN.exists(),
        "node": NODE if pathlib.Path(NODE).exists() else "",
        "bun": BUN if pathlib.Path(BUN).exists() else "",
        "cwd": CWD, "runs": len(_JOBS), "dir": str(ROOT),
        "provider": _target().get("provider") or "",
        "effort": _effort(),
        "subagents": _subagent_cfg(),
    }


def _pkg_dir(name: str) -> pathlib.Path:
    return NM_DIR.joinpath(*name.split("/"))


def _read_plugin_pkg(name: str) -> dict:
    for cand in (_pkg_dir(name) / "package.json", NM_DIR / name / "package.json"):
        try:
            return json.loads(cand.read_text(encoding="utf-8"))
        except Exception:
            continue
    return {}


def plugins() -> dict:
    rows = []
    for name in _bundles():
        if name.startswith("@deepseek-ai/"):
            continue
        node = _read_plugin_pkg(name)
        rows.append({
            "name": name, "version": node.get("version") or "",
            "desc": (node.get("description") or "")[:120], "mounted": True,
        })
    extra = []
    try:
        for ent in NM_DIR.iterdir():
            if not ent.is_dir() or ent.name.startswith("."):
                continue
            if ent.name.startswith("@"):
                for sub in ent.iterdir():
                    nm = ent.name + "/" + sub.name
                    if _pkg_dir(nm).exists() and nm not in _bundles():
                        extra.append(nm)
            elif ent.name not in _bundles():
                extra.append(ent.name)
    except Exception:
        pass
    for name in extra:
        node = _read_plugin_pkg(name)
        rows.append({"name": name, "version": node.get("version") or "",
                     "desc": (node.get("description") or "")[:120], "mounted": False})
    return {"ok": True, "profile": PROFILE, "dir": str(NM_DIR), "rows": rows}


def _to_recycle(path: pathlib.Path) -> bool:
    """走 Windows 回收站，不做硬删。"""
    try:
        import ctypes
        from ctypes import wintypes

        class _OP(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                        ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                        ("fFlags", ctypes.c_uint16),
                        ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p),
                        ("lpszProgressTitle", wintypes.LPCWSTR)]

        op = _OP()
        op.wFunc = 3
        op.pFrom = str(path.resolve()) + "\0\0"
        op.fFlags = 0x40 | 0x10
        return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0
    except Exception:
        return False


def _stage() -> pathlib.Path:
    p = ROOT / "_stage"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _write_pkg_patch_bundle(name: str, on: bool) -> dict:
    """只改挂载列表（不动目录）：on=True 插到内核包之前，False 摘掉。"""
    pkg = _read_pkg()
    bs = _bundles(pkg)
    if on:
        if name not in bs:
            idx = 0
            for i, b in enumerate(bs):
                if b.startswith("@deepseek-ai/"):
                    idx = i
            bs.insert(idx, name)
    else:
        bs = [b for b in bs if b != name]
    pkg.setdefault("dsh", {}).setdefault("profile", {})["bundles"] = bs
    _write_pkg(pkg)
    return {"ok": True, "bundles": bs}


def _module_imports(name: str) -> tuple:
    code = ("import(%s).then(()=>process.exit(0),"
            "e=>{console.error(String((e&&e.message)||e));process.exit(1)})") % json.dumps(name)
    flags = 0x08000000 if os.name == "nt" else 0
    try:
        p = subprocess.run([NODE, "--input-type=module", "-e", code],
                           cwd=str(PROFILE_DIR), capture_output=True, text=True,
                           timeout=60, encoding="utf-8", errors="replace",
                           creationflags=flags)
    except Exception as exc:
        return False, "自检没跑起来：%s" % exc
    if p.returncode == 0:
        return True, ""
    return False, (((p.stderr or "") + (p.stdout or "")).strip()[:400]
                   or "退出码 %s" % p.returncode)


def _rollback(name: str) -> None:
    try:
        pkg = _read_pkg()
        pkg.setdefault("dsh", {}).setdefault("profile", {})["bundles"] = \
            [b for b in _bundles(pkg) if b != name]
        _write_pkg(pkg)
    except Exception:
        pass
    d = _pkg_dir(name)
    if d.exists():
        _to_recycle(d)


def install_dir(src: str, mount: bool = True) -> dict:
    """把一个本地插件目录装进 dfysdk profile。"""
    s = pathlib.Path(src)
    if not s.exists():
        return {"ok": False, "error": "目录不存在：%s" % src}
    pkg_file = s / "package.json"
    if not pkg_file.exists():
        subs = [d for d in s.iterdir() if d.is_dir() and (d / "package.json").exists()]
        if len(subs) == 1:
            s = subs[0]
            pkg_file = s / "package.json"
        else:
            return {"ok": False, "error": "这里没有 package.json，不像一个插件包"}
    try:
        meta = json.loads(pkg_file.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "error": "package.json 解析失败：%s" % exc}
    name = (meta.get("name") or "").strip()
    if not name:
        return {"ok": False, "error": "package.json 缺 name"}
    if _pkg_dir(name).exists():
        return {"ok": False, "error": "已装过同名插件：%s（先卸载再装）" % name}
    dst = _pkg_dir(name)
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copytree(s, dst, ignore=shutil.ignore_patterns(".git", ".github", "*.log"),
                        dirs_exist_ok=False)
    except Exception as exc:
        return {"ok": False, "error": "复制失败：%s" % exc}
    needs_mount = bool((meta.get("dsh") or {}).get("bundle"))
    pkg = _read_pkg()
    bundles = _bundles(pkg)
    if needs_mount and mount and name not in bundles:
        idx = 0
        for i, b in enumerate(bundles):
            if b.startswith("@deepseek-ai/"):
                idx = i
        bundles.insert(idx, name)
        pkg.setdefault("dsh", {}).setdefault("profile", {})["bundles"] = bundles
        _write_pkg(pkg)
    if needs_mount and mount:
        good, why = _module_imports(name)
        if not good:
            _rollback(name)
            return {"ok": False, "name": name,
                    "error": "插件加载自检失败，已自动回滚：%s" % why}
    return {
        "ok": True, "name": name, "version": meta.get("version") or "",
        "mounted": name in _bundles(_read_pkg()), "needs_mount": needs_mount,
        "dir": str(dst),
        "note": "" if needs_mount else "这个包没有 dsh.bundle 声明，当依赖装好了，但不会被自动挂载",
    }


def install_file(path: str) -> dict:
    p = pathlib.Path(path)
    if not p.exists():
        return {"ok": False, "error": "文件不存在：%s" % path}
    work = _stage() / ("pkg-" + uuid.uuid4().hex[:8])
    work.mkdir(parents=True, exist_ok=True)
    try:
        if p.suffix.lower() in (".tgz", ".tar", ".gz"):
            import tarfile
            with tarfile.open(p, "r:gz") as tf:
                tf.extractall(work)
        elif p.suffix.lower() == ".zip":
            import zipfile
            with zipfile.ZipFile(p) as zf:
                zf.extractall(work)
        else:
            return {"ok": False, "error": "只支持 .tgz / .zip；目录请用「选文件夹」"}
    except Exception as exc:
        return {"ok": False, "error": "解压失败：%s" % exc}
    cand = work / "package" if (work / "package" / "package.json").exists() else work
    r = install_dir(str(cand))
    r["from"] = p.name
    try:
        shutil.rmtree(work, ignore_errors=True)
    except Exception:
        pass
    return r


def install_path(path: str) -> dict:
    p = (path or "").strip().strip('"').strip("'")
    if not p:
        return {"ok": False, "error": "先填一个路径"}
    q = pathlib.Path(p)
    if q.is_dir():
        return install_dir(p)
    if q.is_file():
        return install_file(p)
    return {"ok": False, "error": "路径不存在：%s" % p}


def uninstall(name: str) -> dict:
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "没给包名"}
    if name.startswith("@deepseek-ai/"):
        return {"ok": False, "error": "DSH 自带的内核包不能卸"}
    pkg = _read_pkg()
    bundles = _bundles(pkg)
    changed = False
    if name in bundles:
        bundles = [b for b in bundles if b != name]
        pkg.setdefault("dsh", {}).setdefault("profile", {})["bundles"] = bundles
        _write_pkg(pkg)
        changed = True
    d = _pkg_dir(name)
    if not d.exists():
        return {"ok": True, "name": name, "removed": False,
                "note": "只在 bundles 里去掉了，目录本来就不存在" if changed else "没找到这个插件"}
    ok = _to_recycle(d)
    if not ok:
        return {"ok": False, "error": "移入回收站失败：%s" % d}
    return {"ok": True, "name": name, "removed": True, "from_bundles": changed}


_RTS: dict[str, "_Rt"] = {}
_JOBS: dict[str, dict] = {}
_LOCK = threading.RLock()
_QUESTIONS: dict[str, dict] = {}
_QLOCK = threading.RLock()


def _cancel_questions_for(jid: str, session_id: str = "") -> None:
    """任务结束/取消时，把还没回答的 user-question 统一回 cancelled，防止内核卡死。"""
    with _QLOCK:
        entries = list(_QUESTIONS.values())
    for e in entries:
        if (jid and e.get("job") == jid) or (not jid and session_id and e.get("sessionId") == session_id):
            if e.get("state") == "open":
                e["result"] = {"cancelled": True}
                e["state"] = "cancelled"
                try:
                    e["ev"].set()
                except Exception:
                    pass


def _short(v, n: int = 160) -> str:
    s = str(v or "").replace("\n", " ").replace("\r", " ").strip()
    s = " ".join(s.split())
    return s[:n]


def _brief_args(raw) -> str:
    """把 tool/call 的 arguments 压成一句人话。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return _short(raw, 90)
    if not isinstance(raw, dict):
        return _short(raw, 90)
    for k in ("command", "path", "file", "file_path", "pattern", "url", "query", "description"):
        if raw.get(k):
            return _short(raw[k], 90)
    return _short(json.dumps(raw, ensure_ascii=False), 90)


_RUN_CODE_TOOL_CN = {
    "pwsh": "终端", "bash": "终端", "python": "运行Python", "run_code": "运行代码",
    "web_search": "联网搜索", "web_fetch": "抓取网页", "read": "读取文件", "read_file": "读取文件",
    "write": "写入文件", "write_file": "写入文件", "edit": "编辑文件", "edit_file": "编辑文件",
    "apply_patch": "改文件", "glob": "找文件", "grep": "搜内容", "ls": "看目录", "list_dir": "看目录",
    "subagent": "子代理", "present": "交付文件", "memory_search": "查记忆",
    "office_read": "读Office", "office_write": "写Office", "create_document": "生成文档",
    "load_workspace_dependencies": "加载环境", "job_output": "后台输出",
}


def _run_code_step(raw_args) -> dict:
    """构造 run_code 步骤：保留模型描述，同时附上实际执行的代码和用到的工具中文名。"""
    step = {"k": "tool", "t": _short("run_code " + _brief_args(raw_args), 160)}
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
    except Exception:
        args = {}
    if not isinstance(args, dict):
        return step
    code = str(args.get("code") or "").strip()
    if not code:
        return step
    step["detail"] = code[:4000] + ("\n…（代码过长，已截断）" if len(code) > 4000 else "")
    step["detail_kind"] = "code"
    seen = []
    for m in re.finditer(r"tools\.([A-Za-z0-9_]+)\s*\(", code):
        cn = _RUN_CODE_TOOL_CN.get(m.group(1), m.group(1))
        if cn and cn not in seen:
            seen.append(cn)
    if seen:
        step["hint"] = "、".join(seen[:6])
    return step


def _text_of(msg) -> str:
    out = []
    for b in (msg or {}).get("content") or []:
        if isinstance(b, dict) and b.get("type") == "text" and (b.get("text") or "").strip():
            out.append(b["text"])
    return "\n".join(out).strip()


def _inbox_text(d) -> str:
    """从 agent/inbox/spliced 事件里抽插入的文本（用于识别子代理完成通知）。"""
    out = []
    for it in (d or {}).get("inserted") or []:
        if isinstance(it, str):
            out.append(it)
            continue
        if not isinstance(it, dict):
            continue
        c = it.get("content")
        if isinstance(c, str):
            out.append(c)
        elif isinstance(c, list):
            for b in c:
                if isinstance(b, dict) and (b.get("text") or "").strip():
                    out.append(str(b["text"]))
    return "\n".join(out).strip()


# 输出上限被截断（finish_reason=max_tokens）时的自动续跑策略：
# 单轮输出预算被长思考吃光，内核会直接 turn/end(max-tokens)；这里不马上判失败，
# 而是向同一会话追加一条「接着干，直接调工具」的指令，最多续跑 2 次。
MAX_TOKENS_RETRIES = 2
MAX_TOKENS_CONTINUE_PROMPT = (
    "上一轮输出达到长度上限被截断了。请从截断处继续完成任务，不要重复已经做过或想过的大段内容，"
    "也不要在思考里长篇推演；直接调用需要的工具推进下一个最小步骤，或补完最终结论。"
    "大批量数据/清单先落盘，只把关键摘要和文件路径留在回复里。"
)

# —— 长任务保护 [v2 longtask] ——
# 实测：旧版只有 TIMEOUT=1800 一刀切，正常在推进的长任务也会被误杀；没有沉默/步数/重复调用/
# 压缩循环的保护，空答复还会被当成「完成」。这里逐个补齐，全部可用环境变量调参。
SILENCE_WARN = int(os.environ.get("DFY_DSH_SILENCE_WARN") or 240)    # 无任何事件多久提示
SILENCE_ABORT = int(os.environ.get("DFY_DSH_SILENCE_ABORT") or 600)  # 无事件多久判卡死并中止
STEP_SOFT = int(os.environ.get("DFY_DSH_STEP_SOFT") or 120)          # 工具调用步数软上限：提醒收尾
STEP_HARD = int(os.environ.get("DFY_DSH_STEP_HARD") or 240)          # 工具调用步数硬上限：中止保留成果
EMPTY_RETRIES = 1                 # 回合结束但答非所问/空答复时，自动追问一次
COMPACT_LOOP_ERR = 4              # 连续压缩失败次数 → 熔断
COMPACT_LOOP_TOTAL = 24           # 单任务压缩总次数上限 → 熔断
LOOP_SAME = 3                     # 最近窗口内同工具同参数重复 N 次 → 提醒
LOOP_SAME_MAX = 5                 # 重复 N 次 → 中止
LOOP_WINDOW = 12                  # 重复检测滑动窗口（最近 N 次调用）
TOOL_LOOP_EXCLUDE = {
    "job_output", "job_stop", "job_list", "wait_agent", "list_agents",
    "ask_user_question", "todo_write", "update_goal", "team_task_update",
}
EMPTY_CONTINUE_PROMPT = (
    "你刚才结束了回合，但没有给用户任何文字结论（也没有交付文件）。"
    "请立即用中文简要汇报：已经做了什么、产物/文件路径、验证结果、还没完成的部分或卡点；"
    "如果任务尚未完成，请直接调用工具继续推进下一步，不要只调用工具就结束。"
)


def _norm_args(raw) -> str:
    """工具调用参数规范化：去掉纯展示用的 description，JSON 键排序、空白折叠，用于重复检测。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return _short(raw, 400)
    if isinstance(raw, dict):
        d = {k: v for k, v in raw.items() if k != "description"}
        try:
            return json.dumps(d, ensure_ascii=False, sort_keys=True, separators=(",", ":"))[:1200]
        except Exception:
            return _short(raw, 400)
    return _short(raw, 400)


def _call_fp(name, raw_args) -> str:
    """工具调用指纹：工具名 + 规范化参数 sha1 前 12 位。"""
    return "%s|%s" % (name or "?", hashlib.sha1(_norm_args(raw_args).encode("utf-8")).hexdigest()[:12])


def _kill_proc_tree(p) -> None:
    """杀掉一个 DSH 内核及其子进程（只作用于该会话自己的进程树）。"""
    if not p:
        return
    try:
        if p.poll() is not None:
            return
    except Exception:
        return
    pid = getattr(p, "pid", 0) or 0
    if os.name == "nt" and pid:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=10, creationflags=_CREATE_NO_WINDOW,
            )
            return
        except Exception:
            pass
    try:
        p.kill()
    except Exception:
        pass


class _Rt:
    """一台常驻内核进程，绑一个 SDK 会话 id。"""

    def __init__(self, key: str):
        self.key = key
        self.sid = "sdk-" + key
        self.proc = None
        self.lock = threading.RLock()
        self._seq = 0
        self._wait: dict[int, dict] = {}
        self.err = ""
        self.job: dict | None = None
        self.pending: list[tuple[dict, str]] = []
        self.worker = None
        self.turn_ready = threading.Event()
        self.last = time.time()
        self.target = _target()
        self._sig = _sig_of(self.target)

    # ---------------------------------------------------------------- 进程
    def alive(self) -> bool:
        p = self.proc
        return bool(p) and p.poll() is None

    def ensure(self) -> None:
        with self.lock:
            t = _target()
            sig = _sig_of(t)
            if self.alive():
                if sig == self._sig:
                    return
                # 主模型模式/模型变了：旧内核还钉着旧 provider，重建换挡
                self.close()
            self.target = t
            self._sig = sig
            self._spawn()

    def _spawn(self) -> None:
        self._kill()
        self.err = ""
        if not DSH_BIN.exists():
            raise RuntimeError("找不到 DSH 内核：%s" % DSH_BIN)
        t = _target()
        self.target = t
        self._sig = _sig_of(t)
        env = {**_env(), "DSH_PERMISSION_MODE": PERMISSION}
        cloud = t.get("cloud") or {}
        if cloud.get("api_key"):
            env[_CLOUD_ENV_KEY] = cloud["api_key"]
        else:
            env.pop(_CLOUD_ENV_KEY, None)
        # DSH 的 web_search / web_fetch 插件按 DEEPSEEK_API_KEY 解析凭据；
        # 直接从云端块同源注入当前 key，避免报 WEB_PROVIDER_CREDENTIAL_MISSING。
        ds_key = _deepseek_search_key()
        if ds_key:
            env["DEEPSEEK_API_KEY"] = ds_key
        if cloud:
            # _env() 为海外免费车道预设了 7897 代理；云端主模型（DeepSeek 国内）
            # 在主程序里是直连的。这里把云端厂商域名加进 NO_PROXY，避免 node fetch
            # 被带去不一定在线的 7897（实测报 ECONNREFUSED 127.0.0.1:7897）。
            px = str(cloud.get("proxy") or "").strip()
            host = ""
            try:
                from urllib.parse import urlparse
                host = urlparse(str(cloud.get("base_url") or "")).hostname or ""
            except Exception:
                host = ""
            bypass = ["127.0.0.1", "localhost"]
            if host and not px:
                bypass.insert(0, host)
            old = env.get("NO_PROXY") or env.get("no_proxy") or ""
            parts = [p.strip() for p in old.split(",") if p.strip()]
            for b in bypass:
                if b not in parts:
                    parts.append(b)
            env["NO_PROXY"] = ",".join(parts)
            env["no_proxy"] = env["NO_PROXY"]
            if px:
                env["HTTP_PROXY"] = env["HTTPS_PROXY"] = px
                env["http_proxy"] = env["https_proxy"] = px
            else:
                for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                          "http_proxy", "https_proxy", "all_proxy"):
                    env.pop(k, None)
        p = subprocess.Popen(
            [NODE, str(DSH_BIN), "--profile", PROFILE],
            cwd=CWD, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=_CREATE_NO_WINDOW,
        )
        self.proc = p
        threading.Thread(target=self._read, args=(p,), daemon=True,
                         name="sdk-read-" + self.key).start()
        threading.Thread(target=self._drain, args=(p,), daemon=True).start()
        try:
            init_p = {"cwd": CWD, "provider": t["provider"],
                      "model": t["model"],
                      "capabilities": {"userQuestions": True}}
            if t.get("reasoning"):
                init_p["reasoningEffort"] = t["reasoning"]
            self._call("initialize", init_p,
                       timeout=90, bypass=True)
            try:
                self._call("session/resume", {"sessionId": self.sid}, timeout=30, bypass=True)
            except Exception:
                pass  # 新会话：第一次 prompt 时由内核自动创建
            self.last = time.time()
        except Exception:
            self._kill()
            raise

    def _kill(self) -> None:
        p, self.proc = self.proc, None
        _kill_proc_tree(p)

    def force_stop(self) -> None:
        """最高优先级停止：立刻杀掉本会话内核进程树，并清空该会话自己的队列。"""
        with self.lock:
            p, self.proc = self.proc, None
            self.job = None
            self.pending.clear()
            self.turn_ready.clear()
        _kill_proc_tree(p)

    def close(self) -> None:
        with self.lock:
            _cancel_questions_for("", self.sid)
            if self.alive():
                try:
                    self._call("shutdown", {}, timeout=8, bypass=True)
                except Exception:
                    pass
            time.sleep(0.2)
            self._kill()

    def _drain(self, p) -> None:
        tail = []
        try:
            for line in p.stderr:
                line = line.strip()
                if line:
                    tail.append(line[:300])
                    del tail[:-4]
        except Exception:
            pass
        if tail and not self.err:
            self.err = tail[-1]

    # ---------------------------------------------------------------- 协议
    def _call(self, method: str, params: dict, timeout: int = 60, bypass: bool = False):
        p = self.proc
        if not p or p.poll() is not None:
            raise RuntimeError(self.err or "常驻内核没起来")
        with self.lock:
            self._seq += 1
            mid = self._seq
            slot = {"ev": threading.Event(), "res": None, "err": None}
            self._wait[mid] = slot
            try:
                p.stdin.write(json.dumps(
                    {"jsonrpc": "2.0", "id": mid, "method": method, "params": params},
                    ensure_ascii=False) + "\n")
                p.stdin.flush()
            except Exception as exc:
                self._wait.pop(mid, None)
                raise RuntimeError("写不进内核：%s" % exc)
        if not slot["ev"].wait(timeout):
            self._wait.pop(mid, None)
            raise TimeoutError("%s 超时（%d 秒）" % (method, timeout))
        if slot["err"]:
            raise RuntimeError(slot["err"])
        return slot["res"] or {}

    def _read(self, p) -> None:
        try:
            for line in p.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    m = json.loads(line)
                except Exception:
                    continue
                mid = m.get("id")
                if mid is not None and "method" not in m:
                    slot = self._wait.pop(mid, None)
                    if slot:
                        err = m.get("error")
                        if err:
                            slot["err"] = str((err or {}).get("message") or err)[:400]
                        else:
                            slot["res"] = m.get("result")
                        slot["ev"].set()
                    continue
                meth = m.get("method")
                if meth == "user-question/ask":
                    try:
                        self._on_user_question(p, m)
                    except Exception as exc:
                        self._reply(p, mid, error={"code": -32603, "message": str(exc)[:200]})
                    continue
                if mid is not None:
                    # 其它服务端请求当前 Host 没实现，明确回错误，别让内核干等
                    self._reply(p, mid, error={"code": -32601, "message": "method not supported: %s" % meth})
                    continue
                if meth == "session.event":
                    try:
                        self._on_event(m.get("params") or {})
                    except Exception:
                        pass
                elif meth == "session.status":
                    if (m.get("params") or {}).get("status") == "idle":
                        self.last = time.time()
                elif meth == "session.query.completed":
                    try:
                        self._on_query_completed(m.get("params") or {})
                    except Exception:
                        pass
                elif meth == "user-question.cancelled":
                    self._cancel_question_notice(m.get("params") or {})
        except Exception as exc:
            self.err = str(exc)[:200]
        finally:
            self.err = self.err or "常驻内核已退出"
            for slot in list(self._wait.values()):
                slot["err"] = self.err
                slot["ev"].set()
            self._wait.clear()
            j = self.job
            if j and j.get("state") == "run":
                j["error"] = j["error"] or self.err
                self._settle(j)
            if self.proc is p:
                self.proc = None

    # ---------------------------------------------------------------- 问答 / 命令完成
    def _reply(self, p, mid, result=None, error=None) -> None:
        msg = {"jsonrpc": "2.0", "id": mid}
        if error is not None:
            msg["error"] = error
        else:
            msg["result"] = result if result is not None else {}
        with self.lock:
            if p and p.stdin and p.poll() is None:
                try:
                    p.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                    p.stdin.flush()
                except Exception:
                    pass

    def _on_user_question(self, p, m: dict) -> None:
        mid = m.get("id")
        params = m.get("params") or {}
        req_id = str(params.get("requestId") or uuid.uuid4().hex[:10])
        sid = str(params.get("sessionId") or self.sid)
        qs = params.get("questions") or []
        j = self.job
        entry = {"requestId": req_id, "sessionId": sid, "questions": qs,
                 "job": (j or {}).get("id") or "", "key": self.key,
                 "ev": threading.Event(), "result": None, "state": "open",
                 "created": time.time()}
        with _QLOCK:
            _QUESTIONS[req_id] = entry
        if j is not None and j.get("state") == "run":
            brief = " / ".join(str(q.get("header") or q.get("question") or "")[:60]
                               for q in qs if isinstance(q, dict))
            j.setdefault("steps", []).append({"k": "ask", "t": _short("询问你：" + brief, 160)})
        threading.Thread(target=self._await_question, args=(p, mid, entry), daemon=True,
                         name="sdk-ask-" + req_id[:8]).start()

    def _await_question(self, p, mid, entry: dict) -> None:
        ev = entry["ev"]
        try:
            while not ev.wait(0.5):
                jid = entry.get("job") or ""
                with _LOCK:
                    job = _JOBS.get(jid) if jid else None
                if self.proc is None or (jid and (job is None or job.get("state") != "run")):
                    entry["result"] = {"cancelled": True}
                    entry["state"] = "cancelled"
                    break
                if time.time() - float(entry.get("created") or time.time()) > 3600:
                    entry["result"] = {"cancelled": True}
                    entry["state"] = "timeout"
                    break
            res = entry.get("result")
            if res is None:
                res = {"cancelled": True}
            self._reply(p, mid, res)
        finally:
            entry["state"] = "done"
            with _QLOCK:
                _QUESTIONS.pop(entry["requestId"], None)

    def _cancel_question_notice(self, params: dict) -> None:
        rid = str(params.get("requestId") or "")
        sid = str(params.get("sessionId") or "")
        with _QLOCK:
            entries = list(_QUESTIONS.values())
        for e in entries:
            if e.get("state") != "open":
                continue
            if (rid and e.get("requestId") == rid) or (not rid and sid and e.get("sessionId") == sid):
                e["result"] = {"cancelled": True}
                e["state"] = "cancelled"
                try:
                    e["ev"].set()
                except Exception:
                    pass

    def _on_query_completed(self, params: dict) -> None:
        sid = str(params.get("sessionId") or "")
        if sid and sid != self.sid:
            return
        j = self.job
        if not j or j.get("state") != "run":
            return
        cid = str(params.get("commandId") or "")
        if cid and j.get("commandId") and cid != j.get("commandId"):
            return
        txt = str(params.get("finalResponse") or "").strip()
        if txt and not j.get("answer"):
            j["answer"] = txt
        if not j.get("answer") and j.get("commandText"):
            j["answer"] = j.get("commandText")
        self._settle(j)

    # ---------------------------------------------------------------- 事件
    def _child_finished(self, j: dict, cid: str, kind: str = "") -> None:
        """子代理子会话结束：更新活跃表；若 catalog 还没来先记下，catalog 到达时补标完成。"""
        subs = j.setdefault("subagents", {})
        if cid in subs:
            info = subs[cid]
            if info.get("status") == "done":
                return
            info["status"] = "done"
            info["ended"] = time.time()
            if kind and kind != "completed":
                info["error"] = kind
            j.setdefault("steps", []).append({
                "k": "sub",
                "t": _short("子代理 %s 已结束%s" % (
                    info.get("name") or "子代理",
                    ("：" + kind) if kind and kind != "completed" else ""), 160),
            })
        else:
            j.setdefault("child_done", set()).add(cid)
        j["waiting"] = sum(1 for x in subs.values() if x.get("status") == "running")
        j["sub_finished_in_turn"] = True

    def _settle_after_grace(self, j: dict, turns: int, delay: float = 2.5) -> None:
        """宽限结算：子代理在父回合内已返回、父代理也给了最终答复时，
        再等一小会看是否还有完成通知触发续轮；没有就按当前答复结算。"""
        def go():
            time.sleep(delay)
            if j.get("state") != "run" or j is not self.job:
                return
            if j.get("in_turn") or int(j.get("turns") or 0) != turns:
                return
            if j.get("resume_pending"):
                return
            if any(x.get("status") == "running" for x in (j.get("subagents") or {}).values()):
                return
            self._settle(j)
        threading.Thread(target=go, daemon=True, name="sdk-sub-grace").start()

    # ---------------------------------------------------------------- 长任务保护 [v2 longtask]
    def _steer_async(self, j: dict, text: str) -> None:
        """后台线程投引导：不能在 _read 线程里同步 _call（会等自己处理响应而死锁）。"""
        def go():
            try:
                if j.get("state") == "run" and self.job is j:
                    self.steer(text)
            except Exception:
                pass
        threading.Thread(target=go, daemon=True, name="sdk-steer-guard").start()

    def _guard_abort(self, j: dict, err: str, step_t: str = "") -> None:
        """保护性中止：标记错误 → 后台线程 interrupt 内核（≤15s）→ 结算，保留已有 answer。"""
        if j.get("state") != "run":
            return
        if step_t:
            j.setdefault("steps", []).append({"k": "err", "t": _short(step_t, 160)})
        if not j.get("error"):
            j["error"] = err
        if j.get("_aborting"):
            return
        j["_aborting"] = True

        def go():
            try:
                self.interrupt()
            except Exception:
                pass
            self._settle(j)
        threading.Thread(target=go, daemon=True, name="sdk-abort-guard").start()

    def _track_call(self, j: dict, name, raw_args) -> None:
        """重复调用检测：最近 LOOP_WINDOW 次内同工具同参数 ≥LOOP_SAME 提醒，≥LOOP_SAME_MAX 中止。"""
        name = str(name or "").strip()
        if not name or name in TOOL_LOOP_EXCLUDE or j.get("state") != "run" or j.get("_aborting"):
            return
        fp = _call_fp(name, raw_args)
        ring = j.setdefault("_calls", [])
        ring.append((fp, name))
        del ring[:-LOOP_WINDOW]
        cnt = sum(1 for x in ring if x[0] == fp)
        if cnt >= LOOP_SAME_MAX:
            self._guard_abort(
                j,
                "检测到重复调用循环（%s 相同参数连续 %d 次），已自动中止并保留已有输出" % (name, cnt),
                "检测到 %s 相同参数重复 %d 次，判定自循环，中止" % (name, cnt))
            return
        if cnt >= LOOP_SAME:
            warned = j.setdefault("loop_warned", [])
            if fp not in warned and len(warned) < 10:
                warned.append(fp)
                j.setdefault("steps", []).append({
                    "k": "warn", "t": _short("重复调用 %s ×%d，已提醒模型换方法" % (name, cnt), 160)})
                self._steer_async(
                    j,
                    "（系统提醒）你刚才连续 %d 次用相同参数调用 %s，再试结果也不会变。"
                    "不要原样重试：先读上一次的结果/报错，换方法或换参数；"
                    "如果确实推进不了，直接给出当前能确定的结论与卡点。" % (cnt, name))

    def _watchdog(self, j: dict, now: float = None) -> None:
        """工作线程每 0.25s、janitor 每 30s 调一次：步数上限、沉默看门狗、总墙钟。"""
        if not isinstance(j, dict) or j.get("state") != "run" or j.get("_aborting"):
            return
        now = time.time() if now is None else now
        n_tools = int(j.get("n_tools") or 0)
        if n_tools >= STEP_HARD:
            self._guard_abort(j, "步数达到上限（%d 步），已中止并保留当前成果" % n_tools,
                              "步数达上限 %d，自动中止收尾" % n_tools)
            return
        if n_tools >= STEP_SOFT and not j.get("step_soft_warned"):
            j["step_soft_warned"] = True
            j.setdefault("steps", []).append({
                "k": "warn", "t": _short("已执行 %d 步，提醒模型收尾交付" % n_tools, 160)})
            self._steer_async(
                j,
                "（系统提醒）你已经执行了 %d 步。请优先收尾：把已验证的成果落盘，给出最终结论"
                "（做了什么、产物路径、未完成项）；非关键项列为未完成即可，不要继续无限扩展。" % n_tools)
        # 有挂起问答时（用户在作答）不判沉默/超时
        if _open_question_for(j.get("id") or ""):
            return
        sil = now - float(j.get("last_activity") or j.get("t0") or now)
        if sil >= SILENCE_ABORT:
            self._guard_abort(j, "长时间没有任何新事件（%d 秒），判定卡死，已中止并保留已有输出" % int(sil),
                              "已 %d 秒无新事件，判定卡死中止" % int(sil))
            return
        if sil >= SILENCE_WARN and not j.get("silence_warned"):
            j["silence_warned"] = True
            j.setdefault("steps", []).append({
                "k": "warn", "t": _short("已 %d 秒没有新动静（模型可能仍在思考或请求挂住），继续等待" % int(sil), 160)})
        elapsed = now - float(j.get("t0") or now)
        if elapsed > TIMEOUT:
            self._guard_abort(j, "超时（%d 秒），已中止并保留已有输出" % TIMEOUT,
                              "总时长超过 %d 秒，自动中止" % TIMEOUT)

    def _on_event(self, params: dict) -> None:
        sid = str(params.get("sessionId") or "")
        ev = params.get("event") or {}
        t = ev.get("type") or ""
        d = ev.get("data") or {}
        j = self.job
        if not j or j.get("state") != "run":
            return
        j["last_activity"] = time.time()
        if j.get("_aborting"):
            return
        # 子代理有独立 sessionId：子会话事件只用来确认子代理结束，不计入父回合
        if sid != self.sid:
            if t == "turn/end":
                kind = str(((d.get("reason") or {}).get("kind")) or "")
                self._child_finished(j, sid, kind)
            return
        subs = j.setdefault("subagents", {})
        if t == "turn/start":
            j["turns"] = int(j.get("turns") or 0) + 1
            j["step"] = 0
            j["in_turn"] = True
            j["sub_finished_in_turn"] = False
            j["phase"] = "thinking"
            if j["turns"] >= 2:
                # 这是子代理完成通知触发的续轮（或后续多子代理汇总轮）
                j["resume_pending"] = False
                if not j.get("stopped"):
                    j["error"] = ""
        elif t == "agent/inbox/spliced":
            # 子代理完成通知按 target 投递：next-turn 会另起一轮，必须等；
            # next-step 表示父代理当前这一轮下一步就能看到，不需要额外等续轮。
            txt = _inbox_text(d)
            target = str(d.get("target") or "")
            if "Background subagent" in txt and "finished" in txt and target == "next-turn":
                j["resume_pending"] = True
        elif t == "step/start":
            j["step"] = int(d.get("step") or 0)
            j["phase"] = "thinking"
        elif t == "tool/call":
            name = str(d.get("name") or "工具")
            j["n_tools"] = int(j.get("n_tools") or 0) + 1
            j["phase"] = "tool"
            if name == "run_code":
                j["steps"].append(_run_code_step(d.get("arguments")))
            else:
                j["steps"].append({"k": "tool", "t": _short(name + " " + _brief_args(d.get("arguments")), 160)})
            self._track_call(j, name, d.get("arguments"))
        elif t == "tool/ptc-dispatch":
            # run_code 内部的子调用（pwsh/read/grep…）也计入重复检测，kernel 自带的
            # repeat-tool-reminder 不统计这类子调用，长任务里最容易在这里空转。
            nm = str(d.get("name") or "").strip()
            if nm and nm != "run_code":
                self._track_call(j, nm, d.get("arguments"))
        elif t == "tool/result":
            msg = d.get("message") or {}
            j["phase"] = "thinking"
            if msg.get("isError"):
                j["steps"].append({"k": "err", "t": _short(_text_of(msg), 160)})
        elif t == "compaction/start":
            j["compacts"] = int(j.get("compacts") or 0) + 1
            j["phase"] = "compacting"
            j["steps"].append({"k": "warn", "t": _short(
                "上下文过长，正在压缩上下文（第 %d 次）" % j["compacts"], 160)})
            if j["compacts"] > COMPACT_LOOP_TOTAL:
                self._guard_abort(
                    j, "上下文压缩次数过多（%d 次），疑似压缩失效，已中止并保留已有输出" % j["compacts"],
                    "压缩次数超过 %d 次，熔断中止" % COMPACT_LOOP_TOTAL)
        elif t == "compaction/end":
            err = str(d.get("error") or "").strip()
            if err:
                j["compact_fail"] = int(j.get("compact_fail") or 0) + 1
                j["compact_streak"] = int(j.get("compact_streak") or 0) + 1
                j["steps"].append({"k": "err", "t": _short("上下文压缩失败：" + err, 160)})
                if j["compact_streak"] >= COMPACT_LOOP_ERR:
                    self._guard_abort(
                        j, "上下文压缩连续失败 %d 次（%s），判定压缩循环，已中止并保留已有输出" % (
                            j["compact_streak"], _short(err, 60)),
                        "上下文压缩连续失败 %d 次，熔断中止" % j["compact_streak"])
            else:
                j["compact_streak"] = 0
        elif t == "assistant/message":
            j["phase"] = "thinking"
            txt = _text_of(d.get("message") or {})
            if txt:
                # max-tokens 自动续跑时，续轮文本接在已输出片段之后，避免只留最后一截
                j["answer"] = (j.get("answer_carry") or "") + txt
        elif t == "subagent/catalog":
            cid = str(d.get("childId") or "").strip()
            name = str(d.get("name") or "").strip() or (cid[:8] if cid else "子代理")
            label = str(d.get("label") or "").strip()
            if cid:
                done_before = cid in j.setdefault("child_done", set())
                if done_before:
                    subs[cid] = {"name": name, "label": label, "status": "done",
                                 "t0": time.time(), "ended": time.time()}
                    j["steps"].append({"k": "sub", "t": _short(
                        "子代理 %s 已结束%s" % (name, ("：" + label) if label else ""), 160)})
                elif cid not in subs or subs[cid].get("status") != "done":
                    subs[cid] = {"name": name, "label": label, "status": "running", "t0": time.time()}
                    j["steps"].append({"k": "sub", "t": _short(
                        "子代理 %s 已派出%s" % (name, ("：" + label) if label else ""), 160)})
                j["waiting"] = sum(1 for x in subs.values() if x.get("status") == "running")
        elif t == "deliverables/presented":
            files = d.get("files") or []
            got = j.setdefault("deliverables", [])
            seen = {str(x.get("path") or "") for x in got if isinstance(x, dict)}
            added = []
            for f in files:
                if not isinstance(f, dict):
                    continue
                pth = str(f.get("path") or "").strip()
                if not pth or pth in seen:
                    continue
                got.append({"path": pth, "description": str(f.get("description") or "")})
                seen.add(pth)
                added.append(pth)
            if added:
                j.setdefault("steps", []).append({"k": "present", "t": _short("交付文件：" + "、".join(added), 160)})
        elif t == "turn/end":
            reason = d.get("reason") or {}
            kind = reason.get("kind") or ""
            j["in_turn"] = False
            active = [x for x in subs.values() if x.get("status") == "running"]
            j["waiting"] = len(active)
            if (active or j.get("resume_pending")) and not j.get("stopped"):
                # 父代理先把本轮结束、等后台子代理完成通知再开下一轮：
                # 此时任务保持 run，不能结算，否则续轮回答会被丢掉。
                if active:
                    names = "、".join(str(x.get("name") or "子代理") for x in active)
                    j["steps"].append({"k": "sub", "t": _short(
                        "等待子代理返回：" + names + (("（本轮 %s）" % kind) if kind and kind != "completed" else ""), 160)})
                else:
                    names = "、".join(str(x.get("name") or "子代理") for x in subs.values()
                                      if x.get("status") == "done") or "子代理"
                    j["steps"].append({"k": "sub", "t": _short(
                        "等待 " + names + " 完成通知（自动续轮汇总）", 160)})
                if kind and kind != "completed":
                    j["steps"].append({"k": "err", "t": _short(
                        "本轮结束：%s（子代理仍在跑或待续轮）" % kind, 160)})
                return
            if j.get("stopped"):
                j["error"] = j["error"] or "已停止"
            elif kind and kind != "completed":
                if kind == "max-tokens" and not j.get("stopped"):
                    used = int(j.get("limit_retries") or 0)
                    if used < MAX_TOKENS_RETRIES:
                        j["answer_carry"] = j.get("answer") or j.get("answer_carry") or ""
                        j["limit_retries"] = used + 1
                        j["continuation_pending"] = True
                        j["continue_prompt"] = MAX_TOKENS_CONTINUE_PROMPT
                        j["error"] = ""
                        j["steps"].append({"k": "warn", "t": _short(
                            "输出达到上限被截断，自动续跑（%d/%d）" % (
                                used + 1, MAX_TOKENS_RETRIES), 160)})
                        return
                    j["error"] = j["error"] or (
                        "回合结束：max-tokens（已自动续跑 %d 次仍截断）" % used)
                else:
                    detail = ""
                    err = reason.get("error")
                    if isinstance(err, dict):
                        msg = str(err.get("message") or "")
                        code = str(err.get("code") or "")
                        m = re.search(r"\b([45]\d\d)\b", msg)
                        if m:
                            detail = "HTTP " + m.group(1)
                        elif msg.strip():
                            detail = _short(msg.strip().splitlines()[0], 100)
                        elif code:
                            detail = _short(code, 40)
                        # 502 那页 HTML 的 Message 行比首行更有用
                        if "Bad Gateway" in msg or "Gateway" in msg:
                            detail = (detail + " Bad Gateway").strip() if "Gateway" not in detail else detail
                    elif isinstance(err, str) and err.strip():
                        detail = _short(err.strip().splitlines()[0], 100)
                    j["error"] = j["error"] or (
                        "回合结束：%s" % kind + ("（%s）" % detail if detail else ""))
            # [v2 longtask] 空答复保护：干净结束但既没有文字结论也没有交付文件 →
            # 先自动追问一次，避免界面只显示空白「完成」。
            if (not j.get("stopped") and not j.get("error") and kind == "completed"
                    and not (j.get("answer") or "").strip() and not j.get("deliverables")):
                used_e = int(j.get("empty_retries") or 0)
                if used_e < EMPTY_RETRIES:
                    j["empty_retries"] = used_e + 1
                    j["continuation_pending"] = True
                    j["continue_prompt"] = EMPTY_CONTINUE_PROMPT
                    j["steps"].append({"k": "warn", "t": _short(
                        "模型这轮没有给出文字结论，自动追问一次", 160)})
                    return
            if (not j.get("stopped") and j.get("sub_finished_in_turn") and subs):
                # 子代理在本轮内已经返回：父代理可能已经把结果写进本轮答复，
                # 也可能马上收到完成通知再开续轮；给 2.5 秒宽限避免漏掉后者。
                self._settle_after_grace(j, int(j.get("turns") or 0))
                return
            self._settle(j)

    def _settle(self, j: dict) -> None:
        if j.get("state") != "run":
            return
        _cancel_questions_for(j.get("id") or "")
        j["ms"] = int((time.time() - float(j.get("t0") or time.time())) * 1000)
        # [v2 longtask] 不允许「空白完成」：没有文字结论也没有错误时，有交付文件就合成一句交付说明，
        # 否则明确判错（前端会显示红色错误而不是空白完成卡片）。
        if not j.get("error") and not j.get("stopped"):
            ans0 = (j.get("answer") or "").strip()
            dels = j.get("deliverables") or []
            if not ans0 and dels:
                j["answer"] = "已交付以下文件：\n" + "\n".join(
                    "- " + str(x.get("path") or "") for x in dels[:20] if isinstance(x, dict))
            elif not ans0:
                j["error"] = "任务结束了，但模型没有给出任何文字结论，也没有交付文件（可能是空回复或提前收尾）"
        j["state"] = "err" if j.get("error") and not j.get("answer") else "done"
        j["phase"] = j["state"]
        if self.job is j:
            self.job = None
        self.last = time.time()
        try:
            HIST.parent.mkdir(parents=True, exist_ok=True)
            with HIST.open("a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "task": j.get("task"), "answer": (j.get("answer") or "")[:4000],
                    "error": j.get("error"), "sid": self.sid,
                    "ms": j.get("ms"), "profile": PROFILE,
                    "model": (self.target or {}).get("model") or MODEL,
                }, ensure_ascii=False) + "\n")
        except Exception:
            pass
        # 任务结算后补提炼（M1）：回调由主程序注册（大肥鱼AI: _dss._ON_SETTLE = ...），
        # 写入 dsh 池记忆；不阻塞本线程。旧代码误用未定义的 _base._ON_SETTLE 导致回调从未触发，已修。
        try:
            cb = _ON_SETTLE or globals().get("_ON_SETTLE")
            if cb:
                cb(j)
        except Exception:
            pass

    # ---------------------------------------------------------------- 投递
    def prompt(self, j: dict, text: str) -> dict:
        self.job = j
        blocks = [{"type": "text", "text": text}]
        if text.lstrip().startswith("/"):
            j["query"] = True
            res = self._call("session/query", {"sessionId": self.sid, "contentBlocks": blocks},
                             timeout=90)
            if isinstance(res, dict) and res.get("kind") == "command":
                ex = res.get("execution") or {}
                result = ex.get("result") or {}
                j["commandId"] = str(ex.get("commandId") or "")
                j["commandText"] = str(result.get("text") or "")
                if result.get("kind") == "error":
                    j["error"] = j.get("error") or j["commandText"] or "命令执行失败"
                    self._settle(j)
            return res
        return self._call("session/prompt", {
            "sessionId": self.sid,
            "contentBlocks": blocks,
        }, timeout=90)

    def steer(self, text: str) -> dict:
        return self._call("session/steer", {"sessionId": self.sid, "text": text}, timeout=30)

    def wait_turn(self, timeout: float = 8.0) -> bool:
        """等当前这一轮真正投进内核（刚点发送时内核可能还在冷启动/initialize）。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            j = self.job
            if j is None or j.get("state") != "run":
                return False
            if self.turn_ready.is_set() and self.alive():
                return True
            time.sleep(0.1)
        return bool(self.job is not None and self.job.get("state") == "run"
                    and self.turn_ready.is_set() and self.alive())

    def interrupt(self) -> dict:
        return self._call("session/interrupt", {"sessionId": self.sid}, timeout=15)


# ---------------------------------------------------------------- 对外接口

def _find_rt_locked(session_id: str):
    """按 key 找常驻内核；也兼容 sdk 侧会话 id，以及旧版前端重复拼出的 sdk-sdk-... 前缀。"""
    raw = (session_id or "").strip()
    if not raw:
        return None
    rt = _RTS.get(raw)
    if rt is not None:
        return rt
    rt = next((r for r in _RTS.values() if r.sid == raw), None)
    if rt is not None:
        return rt
    cand = raw
    while cand.startswith("sdk-"):
        cand = cand[4:]
        rt = _RTS.get(cand)
        if rt is not None:
            return rt
    return None


def _rt_for(session_id: str) -> tuple[_Rt, str]:
    ensure_profile()
    raw = (session_id or "").strip()
    # 旧版前端把 sdk- 前缀一层层拼进了 workKey（sdk-sdk-...），这里剥回原始 key，
    # 让老会话仍能 resume 到原来那个 sdk-<key>，新任务也复用同一个常驻内核/会话。
    base = raw
    while base.startswith("sdk-"):
        base = base[4:]
    with _LOCK:
        rt = _find_rt_locked(raw) or _find_rt_locked(base)
        if rt is None:
            key = base or raw or uuid.uuid4().hex[:10]
            rt = _Rt(key)
            _RTS[key] = rt
    return rt, rt.key


def submit(task: str, session_id: str = "", delivery: str = "queue") -> dict:
    task = (task or "").strip()
    if not task:
        return {"ok": False, "error": "任务不能为空"}
    if not DSH_BIN.exists():
        return {"ok": False, "error": "DSH 内核不存在：%s" % DSH_BIN}
    rt, key = _rt_for(session_id)
    with rt.lock:
        busy = rt.job is not None and rt.job.get("state") == "run"
    jid = uuid.uuid4().hex[:12]
    _now = time.time()
    job = {"id": jid, "task": task, "sid": rt.sid, "key": key, "state": "run",
           "steps": [], "answer": "", "error": "", "think": "", "ms": 0,
           "answer_carry": "",
           "t0": _now, "step": 0, "phase": "starting",
           "last_activity": _now, "n_tools": 0,
           "compacts": 0, "compact_fail": 0, "compact_streak": 0,
           "empty_retries": 0, "loop_warned": [], "_calls": [],
           "step_soft_warned": False, "silence_warned": False,
           "subagents": {}, "child_done": set(), "waiting": 0, "turns": 0,
           "resume_pending": False, "in_turn": False, "sub_finished_in_turn": False,
           "limit_retries": 0, "continuation_pending": False, "continue_prompt": ""}
    with _LOCK:
        _JOBS[jid] = job
        if len(_JOBS) > 30:
            for k in list(_JOBS)[:-30]:
                if _JOBS[k].get("state") != "run":
                    _JOBS.pop(k, None)
    if busy and delivery == "steer":
        # 正在跑：把这句投进当前这一轮的下一步，不另开任务
        try:
            if not rt.wait_turn(8.0):
                raise RuntimeError("当前这一轮还没就绪，稍后再试")
            r = rt.steer(task)
            job["state"] = "done"
            job["answer"] = ""
            job["ms"] = 0
            job["steer"] = True
            cur = rt.job
            if cur is not None:
                cur["steps"].append({"k": "guide", "t": _short(task, 160)})
            return {"ok": True, "id": jid, "sid": rt.sid, "key": key,
                    "steered": True, "messageId": r.get("messageId") or ""}
        except Exception as exc:
            job["state"] = "err"
            job["error"] = str(exc)[:300]
            return {"ok": False, "error": job["error"]}
    # 同会话任务在后台 worker 里逐个串行：前一轮结算后才投下一轮，
# 避免同一常驻内核被并发 session/prompt 撞坏（前端队列 + 这里双保险）。
    with rt.lock:
        rt.pending.append((job, task))
        need_worker = rt.worker is None or not rt.worker.is_alive()
        if need_worker:
            rt.worker = threading.Thread(target=_worker, args=(rt,), daemon=True,
                                        name="dfysdk-%s" % key)
            rt.worker.start()
    return {"ok": True, "id": jid, "sid": rt.sid, "key": key}


def _worker(rt: _Rt) -> None:
    while True:
        with rt.lock:
            if not rt.pending:
                rt.worker = None
                return
            job, task = rt.pending.pop(0)
            rt.job = job
            rt.turn_ready.clear()
        try:
            rt.ensure()
            rt.prompt(job, task)
            rt.turn_ready.set()
            # session/prompt 有时立刻返回、回合仍在跑：等 turn/end 结算后再投下一条
            t0 = time.time()
            while job.get("state") == "run" and time.time() - t0 < TIMEOUT + 120:
                if job.get("continuation_pending"):
                    job["continuation_pending"] = False
                    if job.get("stopped"):
                        rt._settle(job)
                        break
                    cprompt = job.get("continue_prompt") or MAX_TOKENS_CONTINUE_PROMPT
                    job["continue_prompt"] = ""
                    job["last_activity"] = time.time()
                    job["silence_warned"] = False
                    try:
                        rt.prompt(job, cprompt)
                    except Exception as exc:
                        job["error"] = "自动续跑失败：%s" % str(exc)[:300]
                        rt._settle(job)
                        break
                rt._watchdog(job)
                time.sleep(0.25)
        except Exception as exc:
            if not job.get("stopped"):
                job["error"] = str(exc)[:400]
            rt._settle(job)


def steer(session_id: str, text: str) -> dict:
    text = (text or "").strip()
    if not text:
        return {"ok": False, "error": "内容不能为空"}
    key = (session_id or "").strip()
    with _LOCK:
        rt = _find_rt_locked(key)
    if rt is None:
        return {"ok": False, "error": "这个会话没有常驻内核"}
    if rt.job is None or rt.job.get("state") != "run":
        return {"ok": False, "error": "当前没有在跑的任务可以引导"}
    if not rt.wait_turn(12.0):
        return {"ok": False, "error": "常驻内核还没就绪，稍后再试"}
    try:
        r = rt.steer(text)
        cur = rt.job
        if cur is not None and cur.get("state") == "run":
            cur["steps"].append({"k": "guide", "t": _short(text, 160)})
        return {"ok": True, "messageId": r.get("messageId") or ""}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}


def poll(jid: str, since: int = 0) -> dict:
    job = _JOBS.get(jid)
    if not job:
        return {"ok": False, "error": "没有这个任务（可能已过期）"}
    steps = job["steps"][since:]
    question = _open_question_for(jid)
    now = time.time()
    running = job.get("state") == "run"
    return {
        "ok": True, "id": jid, "state": job["state"],
        "stopped": bool(job.get("stopped")),
        "steps": steps, "cursor": since + len(steps),
        "answer": job.get("answer") or "", "error": job.get("error") or "",
        "think": job.get("think") or "", "ms": job.get("ms") or 0,
        "sid": job.get("sid") or "",
        # [v2 longtask] 长任务进度：前端状态条显示已耗时/阶段/距上次动静
        "elapsed_s": int(now - float(job.get("t0") or now)) if running else int((job.get("ms") or 0) / 1000),
        "phase": job.get("phase") or ("running" if running else job.get("state")),
        "activity_s": int(max(0.0, now - float(job.get("last_activity") or job.get("t0") or now))),
        "compacts": int(job.get("compacts") or 0),
        "compact_fail": int(job.get("compact_fail") or 0),
        "step": int(job.get("step") or 0),
        "n_tools": int(job.get("n_tools") or 0),
        "deliverables": [dict(x) for x in (job.get("deliverables") or [])],
        "question": question,
        "waiting": int(job.get("waiting") or 0),
        "subagents": [{"name": v.get("name") or "", "label": v.get("label") or "",
                       "status": v.get("status") or ""}
                      for v in (job.get("subagents") or {}).values() if isinstance(v, dict)],
    }


def cancel(jid: str) -> dict:
    """单个任务停止：按任务所属窗口一并停止该会话里所有活，避免排队任务接着跑。"""
    if not _JOBS.get(jid):
        return {"ok": False, "error": "没有这个任务"}
    return cancel_session(jid=jid)


def cancel_session(session_id: str = "", jid: str = "") -> dict:
    """最高优先级停止：只停这一个会话/窗口的任务，其他会话不受影响。

    - 立刻把该会话所有运行中/排队中 job 标成「已停止」，前端马上解锁；
    - 清掉该会话排队队列和挂起的问答；
    - 直接杀掉该会话自己的内核进程树（包括它派生的 PTC 子进程），
      不等模型配合；下次再发任务会自动重起内核并恢复会话。
    """
    jid = (jid or "").strip()
    raw = (session_id or "").strip()
    base = raw
    while base.startswith("sdk-"):
        base = base[4:]
    job0 = _JOBS.get(jid) if jid else None
    key = (job0.get("key") or "") if job0 else ""
    with _LOCK:
        rt = _RTS.get(key) if key else None
        if rt is None and (raw or base):
            rt = _find_rt_locked(raw) or _find_rt_locked(base)
        if rt is not None:
            key = rt.key
    if not key and not jid:
        return {"ok": False, "error": "缺少要停止的会话"}
    targets: list[dict] = []
    seen: set[int] = set()

    def _add(j) -> None:
        if isinstance(j, dict) and id(j) not in seen:
            seen.add(id(j))
            targets.append(j)

    if job0 is not None:
        _add(job0)
    if key:
        for j in list(_JOBS.values()):
            if isinstance(j, dict) and (j.get("key") or "") == key:
                _add(j)
    if rt is not None:
        _add(rt.job)
        with rt.lock:
            for pair in list(rt.pending):
                _add(pair[0] if isinstance(pair, tuple) else pair)
    now = time.time()
    had_work = False
    stopped_ids: list[str] = []
    for j in targets:
        if j.get("state") == "run":
            had_work = True
        if j.get("stopped"):
            continue
        j["stopped"] = True
        j["stopped_at"] = now
        if j.get("state") == "run":
            j["state"] = "done"
            j["ms"] = int((now - float(j.get("t0") or now)) * 1000)
            j["error"] = ""
        _cancel_questions_for(j.get("id") or "")
        sid_ = j.get("id") or ""
        if sid_:
            stopped_ids.append(sid_)
    if rt is not None:
        with rt.lock:
            if rt.job is not None:
                had_work = True
                rt.job["stopped"] = True
                if rt.job.get("state") == "run":
                    rt.job["state"] = "done"
                    rt.job["error"] = ""
                    rt.job["ms"] = int((now - float(rt.job.get("t0") or now)) * 1000)
                _cancel_questions_for(rt.job.get("id") or "")
                rt.job = None
            for pair in list(rt.pending):
                pj = pair[0] if isinstance(pair, tuple) else pair
                if isinstance(pj, dict):
                    had_work = True
                    pj["stopped"] = True
                    pj["state"] = "done"
                    pj["error"] = ""
                    _cancel_questions_for(pj.get("id") or "")
            rt.pending.clear()
            rt.turn_ready.clear()
        _cancel_questions_for("", rt.sid)
        if had_work or rt.proc is not None:
            rt.force_stop()
    return {"ok": True, "stopped": len(stopped_ids), "ids": stopped_ids[:30], "key": key}


def _open_question_for(jid: str):
    with _QLOCK:
        for e in _QUESTIONS.values():
            if e.get("job") == jid and e.get("state") == "open" and not e["ev"].is_set():
                return {"requestId": e.get("requestId"), "sessionId": e.get("sessionId"),
                        "questions": e.get("questions") or [], "created": e.get("created")}
    return None


def pending_question(session_id: str = "") -> dict:
    """取当前挂起的 user-question（前端轮询用）。"""
    with _QLOCK:
        entries = [e for e in _QUESTIONS.values() if e.get("state") == "open" and not e["ev"].is_set()]
    if session_id:
        key = (session_id or "").strip()
        while key.startswith("sdk-"):
            key = key[4:]
        entries = [e for e in entries if e.get("key") == key or e.get("sessionId") == session_id]
    if not entries:
        return {"ok": True, "question": None}
    e = sorted(entries, key=lambda x: x.get("created") or 0)[0]
    return {"ok": True, "question": {"requestId": e.get("requestId"),
                                     "sessionId": e.get("sessionId"),
                                     "questions": e.get("questions") or [],
                                     "created": e.get("created")}}


def answer_question(request_id: str, answers) -> dict:
    """回答 ask_user_question：answers=[{id, selected:[label...], custom?}]。"""
    rid = str(request_id or "").strip()
    if not rid:
        return {"ok": False, "error": "缺少 requestId"}
    if isinstance(answers, str):
        try:
            answers = json.loads(answers)
        except Exception:
            return {"ok": False, "error": "answers 不是合法 JSON"}
    if isinstance(answers, dict) and "answers" in answers:
        answers = answers.get("answers")
    if not isinstance(answers, list):
        return {"ok": False, "error": "answers 必须是数组"}
    clean = []
    for a in answers:
        if not isinstance(a, dict):
            continue
        qid = str(a.get("id") or "")
        if not qid:
            continue
        sel = a.get("selected") or []
        if not isinstance(sel, list):
            sel = [sel]
        item = {"id": qid, "selected": [str(x) for x in sel if str(x)]}
        custom = a.get("custom")
        if isinstance(custom, str) and custom.strip():
            item["custom"] = custom.strip()
        clean.append(item)
    with _QLOCK:
        e = _QUESTIONS.get(rid)
    if not e or e.get("state") != "open":
        return {"ok": False, "error": "这个问题已结束或不存在"}
    e["result"] = {"answers": clean}
    e["state"] = "answered"
    e["ev"].set()
    return {"ok": True, "requestId": rid}


def cancel_question(request_id: str) -> dict:
    rid = str(request_id or "").strip()
    with _QLOCK:
        e = _QUESTIONS.get(rid)
    if not e or e.get("state") != "open":
        return {"ok": True, "note": "已经不在等待回答"}
    e["result"] = {"cancelled": True}
    e["state"] = "cancelled"
    e["ev"].set()
    return {"ok": True, "requestId": rid}


def run_sync(task: str, session_id: str = "", timeout: int = 300) -> dict:
    """同步跑一次，给主对话派活 / 命令行自测用。"""
    r = submit(task, session_id)
    if not r.get("ok"):
        return r
    jid = r["id"]
    t0 = time.time()
    while time.time() - t0 < timeout + 10:
        s = poll(jid)
        if s.get("state") != "run":
            return s
        time.sleep(1.0)
    cancel(jid)
    return poll(jid)


def status() -> dict:
    with _LOCK:
        rts = [{"key": k, "sid": v.sid, "alive": v.alive(),
                "busy": bool(v.job and v.job.get("state") == "run"),
                "idle": int(time.time() - v.last)} for k, v in _RTS.items()]
    t = _target()
    return {"ok": True, "profile": PROFILE,
            "provider": t.get("provider"), "model": t.get("model"),
            "effort": t.get("reasoning") or "",
            "sessions": rts, "jobs": len(_JOBS)}


# ---------------------------------------------------------------- 守护线程

def _janitor() -> None:
    while True:
        time.sleep(30)
        now = time.time()
        try:
            for k, rt in list(_RTS.items()):
                with rt.lock:
                    j = rt.job
                    idle = not (rt.job and rt.job.get("state") == "run") and now - rt.last > IDLE
                # [v2 longtask] 守护线程兜底：步数/沉默/总墙钟统一由 _watchdog 判定（内部异步 interrupt 再结算）
                if j and j.get("state") == "run":
                    rt._watchdog(j, now)
                if idle and not (rt.job and rt.job.get("state") == "run") and now - rt.last > IDLE:
                    try:
                        rt.close()
                    finally:
                        _RTS.pop(k, None)
        except Exception:
            pass


threading.Thread(target=_janitor, daemon=True, name="dfysdk-janitor").start()


def _selftest():
    """离线自检：模板加载 / 占位符替换无残留 / 各 YAML 生成器 / 工具指纹 / ensure_profile 落盘。
    全部在临时目录里跑，不启内核、不改真实 dshhome 与 data。"""
    import sys
    import tempfile
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  << " + str(detail)[:240]))
        if not cond:
            ok = False

    chk("template file loaded", _PATCH_FILE.is_file() and _PATCH_FILE.name == "dfy_cordis_patch.template.yml"
        and len(_PATCH) > 3000, (_PATCH_FILE, len(_PATCH)))
    chk("template keeps placeholders", all(p in _PATCH for p in (
        "__DFY_WORK_RULES__", "__SUBAGENT_CONFIG__", "__TOOL_REGISTRY__", "__LOCAL_TRIM__",
        "__WEB_PATCH__", "__BASALT_PROVIDER__", "__CLOUD_PROVIDER__", "__DEFAULT_PROVIDER__", "__DEFAULT_MODEL__")))
    chk("template contains core plugins", all(s in _PATCH for s in (
        "compaction-basic", "headroomTokens: 4096", "dfy-approval-guard", "dfy-delete-guard",
        "dfy-sdk-steer", "dfy-pdf-form", "dfy-memory-search", "sandbox-policy")))
    chk("_yaml_str escapes quotes", _yaml_str('a"b') == '"a\\"b"', _yaml_str('a"b'))

    local32 = {"provider": "basalt", "model": "qwen4-quality", "local": {"context": 32768, "max_tokens": 8192}}
    local128 = {"provider": "basalt", "model": "qwen4-speed", "local": {"context": 131072, "max_tokens": 16384}}
    cloud = {"provider": "cloud", "model": "deepseek-flash", "local": {"context": 32768}}
    tr = _tool_registry_yaml(local32)
    chk("tool registry local -> native", "tool-registry-native\n  disabled: false" in tr
        and "tool-registry-ptc\n  disabled: true" in tr, tr)
    tr = _tool_registry_yaml(cloud)
    chk("tool registry cloud -> ptc", "tool-registry-native\n  disabled: true" in tr
        and "tool-registry-ptc\n  disabled: false" in tr, tr)
    chk("_local_compact 32k True / 128k False / cloud False",
        _local_compact(local32) is True and _local_compact(local128) is False and _local_compact(cloud) is False)
    trim = _local_tool_trim(local32)
    chk("_local_tool_trim only local 32k", "- id: inner-browser-use" in trim and "- id: tool-schedule" in trim
        and _local_tool_trim(local128) == "" and _local_tool_trim(cloud) == "", trim[:80])
    chk("local notes only local 32k", "32K 档" in _local_tool_note(local32) and "32K 档" in _local_long_task_note(local32)
        and _local_tool_note(local128) == "" and _local_long_task_note(cloud) == "")

    c = _subagent_cfg(cloud)
    chk("_subagent_cfg cloud unlimited", c["mode"] == "cloud" and c["max_active_subagents"] == _SUBAGENT_UNLIMITED
        and "maxActiveSubagents: 99999" in _subagent_config_yaml(cloud), c)
    c = _subagent_cfg(local32)
    chk("_subagent_cfg local single slot", c["mode"] == "local" and c["max_active_subagents"] == 1
        and "maxActiveSubagents: 1" in _subagent_config_yaml(local32), c)

    cp = _cloud_provider_yaml({
        "base_url": "https://api.deepseek.com/v1", "api_key": "k", "model": "deepseek-flash",
        "wire": "openai", "models": [{"id": "deepseek-flash", "name": "Flash", "context": 131072, "max_tokens": 8192},
                                      {"id": "local-x", "scope": "local"}]})
    chk("_cloud_provider_yaml builds cloud block",
        "      cloud:" in cp and "api: openai-completions" in cp
        and 'baseURL: "https://api.deepseek.com/v1"' in cp and "defaultContextWindow: 131072" in cp
        and '"deepseek-flash"' in cp and "local-x" not in cp, cp[:200])
    chk("_cloud_provider_yaml skips non-openai/invalid",
        _cloud_provider_yaml(dict(cloud, base_url="https://x", model="m", wire="anthropic")) == ""
        and _cloud_provider_yaml({}) == "")
    lp = _local_provider_yaml({"model": "qwen4-quality", "name": "Qwen4 本地", "context": 32768,
                               "max_tokens": 8192, "vision": True})
    chk("_local_provider_yaml builds basalt block",
        "      basalt:" in lp and 'apiKeyEnv: BASALT_API_KEY' in lp and "contextWindow: 32768" in lp
        and "supportsVision: true" in lp and "input: [text, image]" in lp, lp[:200])
    chk("_local_provider_yaml declares reasoningEfforts",
        "reasoningEfforts:" in lp and '"off": "none"' in lp and "high: high" in lp
        and "        reasoning: " in lp, lp[:260])

    chk("_norm_args sorts & drops description",
        _norm_args({"b": 1, "a": 2, "description": "x"}) == '{"a":2,"b":1}'
        and _norm_args('{"a":2,"b":1}') == '{"a":2,"b":1}', _norm_args({"b": 1, "a": 2, "description": "x"}))
    chk("_call_fp stable & arg-sensitive",
        _call_fp("read_file", {"a": 1, "b": 2}) == _call_fp("read_file", '{"b":2,"a":1}')
        and _call_fp("read_file", {"a": 1}) != _call_fp("read_file", {"a": 2})
        and _call_fp("read_file", {"a": 1}).startswith("read_file|"))

    # ---- ensure_profile 在临时 DSH_HOME / DATA 下落盘 ----
    tmp = tempfile.mkdtemp(prefix="dfysdk_selftest_")
    env_keys = ("DFY_DATA_DIR", "DFY_DSH_HOME", "DFY_BIN_DIR", "DFY_SKILLS_DIR")
    old_env = {k: os.environ.get(k) for k in env_keys}
    g = globals()
    gnames = ("DATA", "ROOT", "HIST", "DSH_HOME", "DSH_BIN", "PROFILE_DIR", "NM_DIR",
              "PROFILE_PKG", "DSH_SKILLS", "SHARED_SKILLS")
    saved_g = {k: g[k] for k in gnames}
    try:
        tdata = pathlib.Path(tmp) / "data"
        tsh = pathlib.Path(tmp) / "dshhome"
        os.environ["DFY_DATA_DIR"] = str(tdata)
        os.environ["DFY_DSH_HOME"] = str(tsh)
        os.environ["DFY_BIN_DIR"] = str(pathlib.Path(tmp) / "bin")
        os.environ["DFY_SKILLS_DIR"] = str(pathlib.Path(tmp) / "noskills")
        g.update({
            "DATA": tdata, "ROOT": tdata / "dshwork", "HIST": tdata / "dshwork" / "sessions.jsonl",
            "DSH_HOME": tsh, "DSH_BIN": tsh.parent / "node_modules" / "bin.js",
            "PROFILE_DIR": tsh / "profiles" / PROFILE, "NM_DIR": tsh / "profiles" / PROFILE / "node_modules",
            "PROFILE_PKG": tsh / "profiles" / PROFILE / "package.json",
            "DSH_SKILLS": tsh / "skills", "SHARED_SKILLS": pathlib.Path(tmp) / "noskills",
        })
        res = ensure_profile()
        chk("ensure_profile ok in temp home", bool(res.get("ok")) and res.get("dir") == str(PROFILE_DIR), res)
        pf = PROFILE_DIR / "cordis.patch.yml"
        txt = pf.read_text(encoding="utf-8") if pf.exists() else ""
        chk("cordis.patch.yml written non-empty", len(txt) > 3000, len(txt))
        leftover = re.findall(r"__[A-Z][A-Z0-9_]*__", txt)
        chk("no placeholder left in cordis.patch.yml", not leftover, leftover[:5])
        chk("rendered patch keeps key sections",
            all(s in txt for s in ("headroomTokens: 4096", "mode: danger-full-access", "policy: never",
                                   "id: dfy-approval-guard", "id: dfy-sdk-steer", "id: compaction-basic",
                                   "id: system-prompt", "personaSuffix: |-")), txt[:200])
        pkg = json.loads(PROFILE_PKG.read_text(encoding="utf-8")) if PROFILE_PKG.exists() else {}
        bundles = (pkg.get("dsh", {}).get("profile", {}) or {}).get("bundles") or []
        chk("package.json bundles include sdk-app", bundles and bundles[-1] == "@deepseek-ai/dsh-sdk-app", bundles)
        chk("_sync_fork copied steer fork",
            (PROFILE_DIR / "dfy-sdk-steer" / "lib" / "index.js").is_file()
            and (PROFILE_DIR / "dfy-approval-guard" / "lib" / "index.js").is_file())
        chk("_sync_trash copied to DFY_BIN_DIR", (pathlib.Path(tmp) / "bin" / "dfy-trash.ps1").is_file())
        res2 = ensure_profile()
        chk("ensure_profile idempotent", res2.get("ok") and pf.read_text(encoding="utf-8") == txt, res2)
        chk("effort default high in temp data", _effort() == "high", _effort())
        r = set_effort("low")
        txt2 = pf.read_text(encoding="utf-8")
        chk("set_effort writes level + rebuilds profile",
            r.get("ok") and _effort() == "low" and "        reasoning: low" in txt2
            and _local_provider_yaml({"model": "qwen4-speed"}).find("reasoning: low") > 0, r)
        chk("set_effort rejects unknown", set_effort("ultra").get("ok") is False)
        set_effort("high")
    except Exception as e:
        import traceback
        traceback.print_exc()
        chk("ensure_profile no exception", False, "%s: %s" % (type(e).__name__, e))
    finally:
        for k, v in saved_g.items():
            g[k] = v
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)

    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("usage: dfy_dshsdk.py --selftest")