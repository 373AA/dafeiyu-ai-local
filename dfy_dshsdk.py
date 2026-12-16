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
import os
import pathlib
import re
import subprocess
import threading
import time
import uuid

import dfy_dshwork as _base

NODE = _base.NODE
DSH_BIN = _base.DSH_BIN
CWD = _base.CWD
TIMEOUT = int(os.environ.get("DFY_DSH_TIMEOUT") or 1800)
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

HERE = pathlib.Path(__file__).resolve().parent
STEER = HERE / "dfy-sdk-steer"          # fork 出来的 server（进 git，跟仓走）
GUARD = HERE / "dfy-delete-guard"       # 删除阈值判定的硬闸门（进 git，跟仓走）
PDF_FORM = HERE / "dfy-pdf-form"        # PDF 表单域枚举/填写（进 git，跟仓走）
MEM_SEARCH = HERE / "dfy-memory-search" # 工作内核主动记忆检索（只读端点回连）
PROFILE_DIR = _base.DSH_HOME / "profiles" / PROFILE
PEER = _base.DSH_HOME / "profiles" / "dfyheadless"
# 共用技能目录：主对话网关读它，内核也读它（经 $DSH_HOME/skills 目录联接）。
# 一处内容、两边生效，不再各存一份副本。
SHARED_SKILLS = pathlib.Path(os.environ.get("DFY_SKILLS_DIR") or r"G:\dafeiyu\skills")
DSH_SKILLS = _base.DSH_HOME / "skills"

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
    "dsh-browser-use-automation",
    # PPT：dsh-ppt 0.20.5（市场件；1.x 要求 dsh≥0.2.2，本机 0.2.1 只能钉这一版）。
    # 注册技能 dsh-ppt + 工具 ppt_create / ppt_themes，出 HTML 放映与可编辑 PPTX。
    "dsh-ppt",
    # 中文公文版式（方正小标宋/仿宋 29 磅/页码等）。自动套版默认关，只在提到“公文”或显式调工具时生效。
    "dsh-docx-format",
    "@deepseek-ai/dsh-sdk-app",
]

_PATCH = """# 大肥鱼常驻工作区（dfysdk）——由 dfy_dshsdk.ensure_profile() 生成。
# 与 dfyheadless 同源（同一批插件、同一套本地 Basalt 模型路由），
# 区别只在最后一块 bundle：dsh-sdk-app（stdio JSON-RPC 常驻）替代 dsh-headless（一次性）。
- id: credentials
  disabled: false

- id: llm-pi-ai
  config:
    providers:
      basalt:
        displayName: Basalt 本地
        apiKeyEnv: BASALT_API_KEY
        api: openai-completions
        baseURL: __BASALT_BASE__
        defaultContextWindow: 32768
        # 原来是 16384：等于把一半上下文预留给输出。本机模型 32k，
        # 装上「技能」后提示词就顶到 16k 天花板，模型一步都吐不出来
        # （turn/end 直接 max-tokens）。压到 8192，留 24k 给提示词。
        defaultMaxTokens: 8192
        models:
          - id: qwen4-quality
            name: Qwen4 本地
            contextWindow: 32768
            input:
              - text
              - image
            supportsVision: true
__CLOUD_PROVIDER__

- id: agent-default-model
  config:
    provider: __DEFAULT_PROVIDER__
    model: __DEFAULT_MODEL__

# 工作区要能自由改文件（删临时文件、重写产物）。SDK 侧没有审批通道，
# 默认 workspace-write 一旦升权就报 "requires approval" 直接失败，
# 所以这里显式钉死 danger-full-access + 不审批，不依赖外部环境变量。
- id: sandbox-policy
  config:
    mode: danger-full-access

- id: approval
  config:
    policy: never

# 工具不再以「每个工具一段 JSON schema」的形态撑满提示词，改 PTC：
# 工具在系统提示里只留一行声明（名字 + 参数 + 返回），模型写一段 TS
# 用 await tools.xxx({...}) 去调，只有它打印/返回的东西进上下文。
# 32k 上下文下这是唯一能同时留着 ppt + browser + office 又不炸的办法。
- id: tools
  config:
    mode: ptc

# —— 工具瘦身：本机模型只有 32k 上下文，工具 schema 就要吃掉 2 万多 token，
# 挂上技能就再没地方出字（turn/end 直接 max-tokens）。下面这些是工作模式用不上的
# 一整套工具，逐个停掉，把上下文留给真正要干的活。要恢复哪一套，删掉对应 disabled 行。
- id: tool-workflow      # PTC 工作流编排
  disabled: true
- id: workflow-ptc
  disabled: true
- id: tool-subagent        # 派子 agent：子任务在干净上下文里跑，只回一句结论 + 产物路径，
  disabled: false          # 主 agent 的上下文就不会被中间过程撑爆（拆步 → 分别执行 → 合并）
- id: tool-subagent-fork   # fork 会继承父对话历史，等于把上下文复制一份，32k 下不要
  disabled: true
- id: tool-subagent-list-agents
  disabled: true
- id: tool-subagent-control
  disabled: true
- id: tool-jobs            # 后台任务工具（job_*）
  disabled: false
- id: tool-goal            # 目标工具（create_goal / update_goal…）
  disabled: true
- id: goal
  disabled: true
- id: goal-round-driver
  disabled: true
- id: command-goal
  disabled: true
__WEB_PATCH__

# 工作任务的行为规则（先规划/todo、产物落文件、工具偏好、删除走回收站）。
# 正文在 dfy-work-rules.md，ensure_profile() 读入后内联到 personaSuffix。
__DFY_WORK_RULES__

# 官方 server 只把 session/prompt 接到 followup（下一轮），steer（下一步）没暴露。
# 停用官方那行，挂同源码的本地 fork，多两个方法：
#   session/steer     引导：投进 next-step 槽，当前这一步跑完立刻并进去
#   session/interrupt 停止：中止当前轮但保留队列
- id: sdk-jsonrpc-server
  disabled: true

- insert:
    - id: dfy-sdk-steer
      name: './dfy-sdk-steer/lib/index.js'
      inject: [sdkAppStartup, loader]
      config:
        maxTokensAsSuccess: true
    # 删除阈值判定：临时区可直接删，其余一律要求走 dfy-trash（回收站）。
    - id: dfy-delete-guard
      name: './dfy-delete-guard/lib/index.js'
      inject: [tools]
    # PDF 表单：市场里查过没有现成件（office-to-pdf 只导出不填表），随包 Python 也
    # 不带任何 PDF 库，所以 pypdf 单独装在 G:/dafeiyu/data/pdf-kit，插件侧用
    # PYTHONPATH 挂上去，不动随包 runtime 的 site-packages。
    - id: dfy-pdf-form
      name: './dfy-pdf-form/lib/index.js'
      inject: [tools]
    # 工作内核主动记忆检索：注册只读 memory_search 工具，回连主程序 11439
    # 只读端点翻长期记忆；不挂回 OV 全量 MCP（mcpEnabled 保持 false）。
    - id: dfy-memory-search
      name: './dfy-memory-search/lib/index.js'
      inject: [tools]
    # Office 能力：官方技能包（docx/xlsx/pptx 渐进加载说明） + 随包 Python 3.12
    # （自带 python-docx / python-pptx / openpyxl / pandas / Pillow，无需另装）。
    # 用插件市场/已装包里的现成方案，不自建一套文档工具。
    - id: office-skills
      name: '@deepseek-ai/dsh-skill-office'
    - id: office-runtime
      name: '@deepseek-ai/dsh-tool-workspace-dependencies'
      config:
        # 用正斜杠：这份 patch 会被 YAML 解析两次，反斜杠会被当成转义吃掉
        source: 'G:/dafeiyu/data/engine/resources/runtime/primary-runtime'
"""

# 公文格式插件自带 autoFormat: true，会把任何任务产出的 docx 都排一遍版。
# 这跟合并/合同/报价单这类要保留原版式的文档冲突，所以在这里改成按需：
# 只有用户说了“公文/公函/红头”或模型主动调 docx_format 才动手。
_PATCH += """
- id: docx-format
  config:
    autoFormat: false
    globalNormalize: false
    triggerKeywords: ['公文', '公文格式', '公函', '红头文件']
    # 本机 Basalt 只有 32k 上下文，插件自带的那段排版规则约 3.5k 字，
    # 一挂上去就把「装技能」这类任务顶到 max-tokens。规则由 dfy-work-rules.md
    # 那侧一句话点明，工具 docx_format 照常可用。
    prompt:
      enabled: false
"""


def _rules_yaml() -> str:
    """把 dfy-work-rules.md 包成 system-prompt.personaSuffix 的 YAML 段。

    用块标量 |- 内联，正文里的引号/冒号/反引号都不用转义；统一缩进到 6 空格，
    空行保持为空，避免被 YAML 当成块结束。
    """
    try:
        text = (HERE / "dfy-work-rules.md").read_text(encoding="utf-8").strip()
    except Exception:
        return ""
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
    """把回收站删除器装到 G:\\dafeiyu\\bin（幂等）。

    内核里的 pwsh 执行 dfy-trash 靠这个目录；它不在 git 仓里的部署位置，
    所以每次建 profile 时补一份，换机/重装不用手工拷。
    """
    src = HERE / "tools" / "dfy-trash"
    dst = pathlib.Path(os.environ.get("DFY_BIN_DIR") or r"G:\dafeiyu\bin")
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
        if DSH_SKILLS.exists():
            return "exists"
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(DSH_SKILLS), str(SHARED_SKILLS)],
                           capture_output=True,
                           creationflags=_base._CREATE_NO_WINDOW)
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
    env_p = (os.environ.get("DFY_DSH_SDK_PROVIDER") or "").strip()
    env_m = (os.environ.get("DFY_DSH_SDK_MODEL") or "").strip()
    if env_p:
        provider = env_p
        model = env_m or (cloud["model"] if provider == "cloud" and cloud else MODEL)
    elif cloud:
        provider, model = "cloud", env_m or cloud["model"]
    else:
        provider, model = "basalt", env_m or MODEL
    if provider == "cloud" and not cloud:
        provider, model = "basalt", env_m or MODEL
    return {"provider": provider, "model": model,
            "cloud": cloud if provider == "cloud" else {}}


def _sig_of(t: dict) -> tuple:
    """内核换挡指纹：provider / model / 端点 / 密钥变了就得重建内核进程。"""
    cl = t.get("cloud") or {}
    ds_key = _deepseek_search_key()
    return (t.get("provider"), t.get("model"), cl.get("base_url"),
            len(str(cl.get("api_key") or "")), hash(str(cl.get("api_key") or "")),
            hash(ds_key))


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


def ensure_profile() -> dict:
    """把 dfysdk profile 建齐（幂等）。dshhome 在 .gitignore 里，重装/换机会丢。"""
    try:
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        pkg = PROFILE_DIR / "package.json"
        body = {"name": "dsh-profile-" + PROFILE, "private": True, "dependencies": {},
                "dsh": {"profile": {"bundles": list(_BUNDLES)}}}
        # 用 bundles 比较而不是只看 "dsh-sdk-app"：后加的能力包（office、browser）
        # 也要能推进已有 profile，否则老机器上这个文件永远不更新。
        old = None
        if pkg.exists():
            try:
                old = json.loads(pkg.read_text(encoding="utf-8"))
            except Exception:
                old = None
        old_bundles = (((old or {}).get("dsh") or {}).get("profile") or {}).get("bundles")
        if not pkg.exists() or old_bundles != list(_BUNDLES):
            pkg.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        cy = PROFILE_DIR / "cordis.yml"
        if not cy.exists():
            cy.write_text("[]\n", encoding="utf-8")
        pf = PROFILE_DIR / "cordis.patch.yml"
        tgt = _target()
        want = (_PATCH.replace("__DFY_WORK_RULES__", _rules_yaml())
                .replace("__BASALT_BASE__", BASALT_BASE)
                .replace("__CLOUD_PROVIDER__", _cloud_provider_yaml(tgt.get("cloud") or {}))
                .replace("__DEFAULT_PROVIDER__", str(tgt.get("provider") or "basalt"))
                .replace("__DEFAULT_MODEL__", _yaml_str(tgt.get("model") or "qwen4-quality"))
                .replace("__WEB_PATCH__", _web_patch()))
        if not pf.exists() or want != pf.read_text(encoding="utf-8"):
            pf.write_text(want, encoding="utf-8")
        _sync_fork()
        _sync_trash()
        skills = _link_shared_skills()
        # 第三方插件（图像生成/记忆/免费车道）沿用 dfyheadless 那份安装，做目录联接
        nm = PROFILE_DIR / "node_modules"
        peer_nm = PEER / "node_modules"
        if not nm.exists() and peer_nm.exists():
            try:
                subprocess.run(["cmd", "/c", "mklink", "/J", str(nm), str(peer_nm)],
                               capture_output=True, creationflags=_base._CREATE_NO_WINDOW)
            except Exception:
                pass
        return {"ok": True, "dir": str(PROFILE_DIR), "skills": skills,
                "skills_dir": str(DSH_SKILLS), "skills_src": str(SHARED_SKILLS)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

_RTS: dict[str, "_Rt"] = {}
_JOBS: dict[str, dict] = {}
_LOCK = threading.RLock()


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


def _text_of(msg) -> str:
    out = []
    for b in (msg or {}).get("content") or []:
        if isinstance(b, dict) and b.get("type") == "text" and (b.get("text") or "").strip():
            out.append(b["text"])
    return "\n".join(out).strip()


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
        env = {**_base._env(), "DSH_PERMISSION_MODE": PERMISSION}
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
            # _base._env() 为海外免费车道预设了 7897 代理；云端主模型（DeepSeek 国内）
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
            creationflags=_base._CREATE_NO_WINDOW,
        )
        self.proc = p
        threading.Thread(target=self._read, args=(p,), daemon=True,
                         name="sdk-read-" + self.key).start()
        threading.Thread(target=self._drain, args=(p,), daemon=True).start()
        try:
            self._call("initialize", {"cwd": CWD, "provider": t["provider"],
                                      "model": t["model"]},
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
        if p and p.poll() is None:
            try:
                p.kill()
            except Exception:
                pass

    def close(self) -> None:
        with self.lock:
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
                if meth == "session.event":
                    try:
                        self._on_event(m.get("params") or {})
                    except Exception:
                        pass
                elif meth == "session.status":
                    if (m.get("params") or {}).get("status") == "idle":
                        self.last = time.time()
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

    # ---------------------------------------------------------------- 事件
    def _on_event(self, params: dict) -> None:
        if str(params.get("sessionId") or "") != self.sid:
            return
        ev = params.get("event") or {}
        t = ev.get("type") or ""
        d = ev.get("data") or {}
        j = self.job
        if not j or j.get("state") != "run":
            return
        if t == "step/start":
            j["step"] = int(d.get("step") or 0)
        elif t == "tool/call":
            name = str(d.get("name") or "工具")
            j["steps"].append({"k": "tool", "t": _short(name + " " + _brief_args(d.get("arguments")), 160)})
        elif t == "tool/result":
            msg = d.get("message") or {}
            if msg.get("isError"):
                j["steps"].append({"k": "err", "t": _short(_text_of(msg), 160)})
        elif t == "assistant/message":
            txt = _text_of(d.get("message") or {})
            if txt:
                j["answer"] = txt
        elif t == "turn/end":
            reason = d.get("reason") or {}
            kind = reason.get("kind") or ""
            if j.get("stopped"):
                j["error"] = j["error"] or "已停止"
            elif kind and kind != "completed":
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
            self._settle(j)

    def _settle(self, j: dict) -> None:
        if j.get("state") != "run":
            return
        j["ms"] = int((time.time() - float(j.get("t0") or time.time())) * 1000)
        j["state"] = "err" if j.get("error") and not j.get("answer") else "done"
        if self.job is j:
            self.job = None
        self.last = time.time()
        try:
            _base.HIST.parent.mkdir(parents=True, exist_ok=True)
            with _base.HIST.open("a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "task": j.get("task"), "answer": (j.get("answer") or "")[:4000],
                    "error": j.get("error"), "sid": self.sid,
                    "ms": j.get("ms"), "profile": PROFILE,
                    "model": (self.target or {}).get("model") or MODEL,
                }, ensure_ascii=False) + "\n")
        except Exception:
            pass
        # 任务结算后补提炼（M1）：回调由主程序注册，写入 dsh 池记忆；不阻塞本线程。
        try:
            cb = getattr(_base, "_ON_SETTLE", None)
            if cb:
                cb(j)
        except Exception:
            pass

    # ---------------------------------------------------------------- 投递
    def prompt(self, j: dict, text: str) -> dict:
        self.job = j
        return self._call("session/prompt", {
            "sessionId": self.sid,
            "contentBlocks": [{"type": "text", "text": text}],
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
    job = {"id": jid, "task": task, "sid": rt.sid, "key": key, "state": "run",
           "steps": [], "answer": "", "error": "", "think": "", "ms": 0,
           "t0": time.time(), "step": 0}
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
            while job.get("state") == "run" and time.time() - t0 < 3600:
                time.sleep(0.25)
        except Exception as exc:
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
    return {
        "ok": True, "id": jid, "state": job["state"],
        "steps": steps, "cursor": since + len(steps),
        "answer": job.get("answer") or "", "error": job.get("error") or "",
        "think": job.get("think") or "", "ms": job.get("ms") or 0,
        "sid": job.get("sid") or "",
    }


def cancel(jid: str) -> dict:
    job = _JOBS.get(jid)
    if not job:
        return {"ok": False, "error": "没有这个任务"}
    key = job.get("key") or ""
    rt = _RTS.get(key)
    if rt is None:
        job["state"] = "done"
        job["error"] = job.get("error") or "已停止"
        return {"ok": True}
    job["stopped"] = True
    try:
        rt.interrupt()
    except Exception as exc:
        job["error"] = job.get("error") or ("停止失败：%s" % exc)
        rt._settle(job)
        return {"ok": True}
    # 内核会补一条 turn/end；兜底两秒后仍没结算就直接收掉
    threading.Timer(2.0, lambda: rt._settle(job)).start()
    return {"ok": True}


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
                    if j and j.get("state") == "run" and now - float(j.get("t0") or now) > TIMEOUT:
                        j["error"] = j.get("error") or "超时（%d 秒）" % TIMEOUT
                        try:
                            rt.interrupt()
                        except Exception:
                            pass
                        rt._settle(j)
                    if not (rt.job and rt.job.get("state") == "run") and now - rt.last > IDLE:
                        try:
                            rt.close()
                        finally:
                            _RTS.pop(k, None)
        except Exception:
            pass


threading.Thread(target=_janitor, daemon=True, name="dfysdk-janitor").start()