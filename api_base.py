# -*- coding: utf-8 -*-
"""模型服务地址的唯一来源。

以前各处直接写死 http://localhost:11434，接入云端 API 时得改十几个地方。
现在统一走这里：

  · 云端关闭（默认）→ 直连本机 Ollama 11434，行为和以前完全一样，不依赖任何新进程
  · 云端开启      → 指向本机兼容代理 11435，由 cloud_proxy.py 翻译成 OpenAI 协议

注意：不管哪种模式，请求目标都在 **本机**，所以一律绕过系统代理
（用户级 http_proxy=127.0.0.1:7897，Clash 没开时 urllib 会把 localhost 也塞进代理变 502）。
出公网那一跳由 cloud_proxy.py 自己处理。
"""
import json
import os
import socket
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def _resolve_config_path():
    """cloud_config.json 的位置，优先级：

    1. DFY_CLOUD_CONFIG 显式指定的文件；
    2. DFY_DATA_DIR\\cloud_config.json（运行数据统一放 data，源码/部署目录可整体替换）；
    3. 模块同目录 cloud_config.json（旧布局兼容）。
    """
    explicit = (os.environ.get("DFY_CLOUD_CONFIG") or "").strip()
    if explicit:
        return os.path.abspath(explicit)
    data_dir = (os.environ.get("DFY_DATA_DIR") or "").strip()
    if data_dir:
        return os.path.join(os.path.abspath(data_dir), "cloud_config.json")
    return os.path.join(HERE, "cloud_config.json")


CONFIG_PATH = _resolve_config_path()


def _migrate_legacy_config():
    """目标配置不存在时，把旧的"模块同目录"配置一次性复制过去，避免升级后静默退回默认。

    只复制、不删旧文件；data 已有配置时完全不动。config() 每次请求重读，
    所以即使代理先于主程序启动、文件后出现，下一次请求也能读到。
    """
    try:
        if os.path.exists(CONFIG_PATH):
            return
        legacy = os.path.join(HERE, "cloud_config.json")
        if os.path.abspath(legacy) == os.path.abspath(CONFIG_PATH):
            return
        if os.path.exists(legacy):
            import shutil
            parent = os.path.dirname(CONFIG_PATH)
            if parent:
                os.makedirs(parent, exist_ok=True)
            shutil.copyfile(legacy, CONFIG_PATH)
    except Exception:
        pass


_migrate_legacy_config()

LOCAL_BASE = "http://127.0.0.1:11434"
PROXY_BASE = "http://127.0.0.1:11435"

# llama.cpp（llama-server）只讲 OpenAI 协议（/v1/chat/completions），
# 而全站（前端、插件、主程序）都说 Ollama 协议，所以本地如果想跑 llama.cpp，
# 必须经 11435 的兼容代理翻译——不能把 LOCAL_BASE 直接改成 8080，
# 那样 /api/chat、/api/tags 全是 404。开关是配置里的 local_backend。
LLAMACPP_DEFAULT = "http://127.0.0.1:8080/v1"

DEFAULTS = {
    "enabled": False,
    # 显式主模型模式：cloud=云端 OFM/厂商 API；local=本机 Basalt(llama.cpp 8090)。
    # 空串 = 按旧 enabled 派生（兼容旧配置）。保存时会把 enabled 与 mode 同步。
    "mode": "",
    # 本地后端：ollama（旧，11434 直连）| llamacpp（8090，经代理翻译，默认）
    "local_backend": "llamacpp",
    "llamacpp_url": LLAMACPP_DEFAULT,
    # 本地主模型（scope=local 清单里选）；缺省时取第一条本地模型
    "local_model": "",
    # 本地后端 key（Basalt 不校验，占位即可）
    "local_key": "sk-basalt-local",
    "base_url": "https://api.deepseek.com/v1",
    "api_key": "",
    "model": "deepseek-chat",
    # 可选的云端模型清单。同一个 Key 下多个模型并存时用：
    #   [{"id": "glm-4.7-flash", "vision": false, "thinking": true}, ...]
    # 有了这份清单，/api/tags 会把它们全列出来，前端模型下拉就能直接切换，
    # 代理按请求里的 model 字段分发到对应上游模型，而不是死认 config.model。
    # 清单为空时保持老行为：只认 model 一个。
    "models": [],
    "vision": False,
    "thinking": False,
    "proxy": "",              # 出公网用的代理，如 http://127.0.0.1:7897；留空直连
    "max_tokens": 4096,
    # 上游协议线：openai（默认，/v1/chat/completions）| anthropic（/v1/messages，
    # 部分网关只在 Anthropic 线上回传 thinking 块 / tool_use）。
    "wire": "openai",
    # 云端限流(429)/服务端故障(5xx)/网络不通时，自动改走本机 Ollama 继续对话，
    # 而不是把一句报错甩给用户。401/403 不回退——key 错了要说清楚，回退会掩盖问题。
    "fallback_local": True,
}

# 本机请求恒定绕过系统代理
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def config():
    """读配置，永远返回完整字段（缺的用默认值补）。"""
    c = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            c.update(json.load(f) or {})
    except Exception:
        pass
    # 显式 mode 与旧 enabled 双向对齐：mode=cloud → enabled=True，反之 False。
    m = str(c.get("mode") or "").strip().lower()
    if m in ("cloud", "local"):
        c["enabled"] = (m == "cloud")
    elif not m:
        c["mode"] = "cloud" if c.get("enabled") else "local"
    return c


def save_config(c):
    """写配置（只允许 DEFAULTS 里的键，避免塞进奇怪的东西）。

    空 api_key 视为"不修改"：前端换渠道时会把 Key 框清空，
    如果直接写进去就会把已存的 Key 抹掉，下次请求报 401 更难查。
    """
    old = config()
    explicit_mode = str(c.get("mode") or "").strip().lower() in ("cloud", "local")
    explicit_enabled = "enabled" in c
    for k in DEFAULTS:
        if k in c:
            if k == "api_key" and not str(c[k] or "").strip():
                continue
            old[k] = c[k]
    # 双向同步：显式 mode 优先；只传 enabled（例如「回到本地」快捷切换）时反推 mode；
    # 两者都没传才沿用旧配置里的 mode 同步 enabled，兼容只读 enabled 的旧链路。
    if explicit_mode:
        old["enabled"] = (str(old.get("mode") or "").strip().lower() == "cloud")
    elif explicit_enabled:
        old["mode"] = "cloud" if old.get("enabled") else "local"
    else:
        m = str(old.get("mode") or "").strip().lower()
        if m in ("cloud", "local"):
            old["enabled"] = (m == "cloud")
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(old, f, ensure_ascii=False, indent=2)
    return old


def enabled(c=None):
    c = c if c is not None else config()
    return bool(c.get("enabled"))


def local_backend(c=None):
    """本地这一条走谁：ollama | llamacpp。"""
    c = c if c is not None else config()
    return "llamacpp" if str(c.get("local_backend") or "").lower() == "llamacpp" else "ollama"


def llamacpp_url(c=None):
    c = c if c is not None else config()
    return (str(c.get("llamacpp_url") or LLAMACPP_DEFAULT).strip().rstrip("/")
            or LLAMACPP_DEFAULT)


# llama-server 活的探测（1 秒缓存，和 proxy_alive 同风格）
_LLAMA_PROBE = {"t": 0.0, "ok": False}


def llamacpp_alive(timeout=0.4):
    """8080 上有没有 llama-server 在听。没在听就别把请求丢过去。"""
    if local_backend() != "llamacpp":
        return False
    now = time.time()
    if now - _LLAMA_PROBE["t"] < 1.0:
        return _LLAMA_PROBE["ok"]
    from urllib.parse import urlparse
    u = urlparse(llamacpp_url())
    host = u.hostname or "127.0.0.1"
    port = u.port or 8080
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        ok = True
    except Exception:
        ok = False
    finally:
        try:
            s.close()
        except Exception:
            pass
    _LLAMA_PROBE.update(t=now, ok=ok)
    return ok


def _int_or_none(v):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def cloud_models(c=None):
    """归一化云端模型清单。

    返回 [{id, name, vision, thinking, tools, context, max_tokens, note}, ...]；
    清单为空时退回单模型模式，把 config.model 变成只有一条、且沿用顶层
    vision/thinking 开关的清单。

    为什么要归一化：models 里可能缺字段、可能写成字符串、可能 id 为空。
    代理和前端都要按同一份结构理解，统一在这里处理，别处只管用。

    为什么带上这么多"看起来用不上"的元数据：这是照 DSH 的模型目录做的
    ——id 只是路由用的，真正决定请求怎么发的是观感（name）、预算
    （context / max_tokens）和能力（vision / thinking / tools）。少一个，
    前端就只能让用户盲猜，猜错了厂商拿 400 顶回来。
    """
    c = c if c is not None else config()
    raw = c.get("models") or []
    out = []
    if isinstance(raw, str):
        raw = [x.strip() for x in raw.replace(",", " ").split() if x.strip()]
    if not isinstance(raw, (list, tuple)):
        raw = []
    for item in raw:
        if isinstance(item, str):
            item = {"id": item}
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or item.get("model") or "").strip()
        if not mid:
            continue
        out.append({
            "id": mid,
            "name": str(item.get("name") or "").strip(),
            # scope 决定这个 id 属于哪一边：local=本机后端（Ollama/llama.cpp），
            # cloud=真出网的服务商。空串=两边都能用（老配置没写这个字段时的兼容）。
            # 以前本机档和云端档混在一份清单里，切到云端后选到 qwen4-quality
            # 会拿本机模型名去问百炼，直接被 404 顶回来；这份字段就是给前端
            # 按当前 scope 过滤下拉用的。
            "scope": str(item.get("scope") or "").strip().lower(),
            # 单条模型可以覆盖顶层 wire：openai | anthropic
            "wire": str(item.get("wire") or "").strip().lower(),
            "vision": bool(item.get("vision", c.get("vision", False))),
            "thinking": bool(item.get("thinking", c.get("thinking", False))),
            "tools": bool(item.get("tools", False)),
            "context": _guess_context(mid, item.get("context")),
            # 单模型输出上限：没写就沿用全局 max_tokens，前端就能显示"实际会用多少"
            "max_tokens": _int_or_none(item.get("max_tokens")) or _int_or_none(c.get("max_tokens")),
            "note": str(item.get("note") or "").strip(),
            "probe": item.get("probe") if isinstance(item.get("probe"), dict) else None,
        })
    if not out:
        mid = str(c.get("model") or "").strip()
        if mid:
            out.append({
                "id": mid,
                "name": "",
                "scope": "",
                "wire": "",
                "vision": bool(c.get("vision", False)),
                "thinking": bool(c.get("thinking", False)),
                "tools": False,
                "context": _guess_context(mid, None),
                "max_tokens": _int_or_none(c.get("max_tokens")),
                "note": "",
                "probe": None,
            })
    return out


def _guess_context(model_id, explicit=None):
    """推断云端模型的上下文窗口上限（tokens）。

    优先用配置里显式给的 context 字段；否则按模型名查表猜常见值。
    这只是给前端面板显示"分母"用的，不影响实际请求——云端窗口由厂商决定。
    """
    if explicit:
        try:
            return int(explicit)
        except (TypeError, ValueError):
            pass
    return model_hints(model_id)["context"]


# 常见模型的窗口 / 单次输出上限。查表顺序 = 匹配顺序，
# 所以更具体的型号（deepseek-v4 / glm-4.7）必须排在泛化名（deepseek / glm-4）前面，
# 否则 "glm-4.7-flash" 会先命中 "glm-4" 的老窗口。
_MODEL_HINTS = (
    # (子串, 上下文窗口, 单次输出上限)
    ("deepseek-v4", 262144, 16384),
    ("deepseek-v3", 131072, 8192),
    ("deepseek-r1", 131072, 8192),
    ("deepseek-reasoner", 131072, 8192),
    ("deepseek-chat", 131072, 8192),
    ("deepseek", 131072, 8192),
    ("doubao-seed", 262144, 16384),
    ("doubao", 131072, 8192),
    ("glm-5", 204800, 16384),
    ("glm-4.7", 204800, 8192),
    ("glm-4.6", 131072, 8192),
    ("glm-4.5", 131072, 8192),
    ("glm-4", 131072, 4096),
    ("glm", 131072, 4096),
    ("kimi", 262144, 16384),
    ("minimax", 262144, 16384),
    ("qwen3", 131072, 8192),
    ("qwen", 131072, 8192),
    ("llama-3.3", 131072, 8192),
    ("gemini-2.5", 1048576, 8192),
    ("gemini", 1048576, 8192),
    ("gpt-4o", 128000, 8192),
    ("gpt-4", 128000, 8192),
    ("claude", 200000, 8192),
    ("128k", 131072, 8192),
    ("200k", 200000, 8192),
    ("256k", 262144, 16384),
    ("1m", 1048576, 16384),
)


def model_hints(model_id):
    """按模型名给一份"最可能的"窗口 / 输出上限。

    前端拉取模型清单时靠它把每个新模型填成能用的样子，
    用户只需要改那种确实与众不同的型号。
    """
    m = str(model_id or "").lower()
    for kw, ctx, out in _MODEL_HINTS:
        if kw in m:
            return {"context": ctx, "max_tokens": out}
    return {"context": 32768, "max_tokens": 4096}


def cloud_model_ids(c=None):
    """云端模型 id 列表（给 /api/tags 和前端下拉用）。

    scope=local 的条目不报出去：它们属于本机后端，混在"云端能用的模型"里
    只会让人拿着本机模型名去问厂商，回来一句 model not found。
    """
    return [m["id"] for m in cloud_models(c) if str(m.get("scope") or "") != "local"]


# ── 主模型模式：cloud / local 两块归一化（设置页双模式的数据来源）─────────────

def active_mode(c=None):
    """当前主模型模式：'cloud' | 'local'。

    新配置显式写 `mode`；旧配置没写时按 `enabled` 派生（True=cloud，False=local）。
    """
    c = c if c is not None else config()
    m = str(c.get("mode") or "").strip().lower()
    if m in ("cloud", "local"):
        return m
    return "cloud" if c.get("enabled") else "local"


def _split_models(c):
    """把清单按 scope 拆成本地 / 云端两组（scope 为空的老条目两边都留）。"""
    locals_, clouds_ = [], []
    for m in cloud_models(c):
        s = str(m.get("scope") or "").strip().lower()
        if s == "local":
            locals_.append(m)
        elif s == "cloud":
            clouds_.append(m)
        else:
            locals_.append(m)
            clouds_.append(m)
    return locals_, clouds_


def local_block(c=None):
    """本地主模型块：端点（默认 8090/v1）+ 当前模型 + 本地清单。

    本地模型缺省时取清单第一条；key 用占位（Basalt 不校验）。
    """
    c = c if c is not None else config()
    locals_, _ = _split_models(c)
    model = str(c.get("local_model") or "").strip()
    if not model and locals_:
        model = locals_[0]["id"]
    h = local_health(c, timeout=0.8) if local_backend(c) == "llamacpp" else None
    h = h or {}
    served = str(h.get("model") or "").strip()
    ids = basalt_serve_ids(c) if local_backend(c) == "llamacpp" else []
    multi = len(ids) > 1
    # 单档配置：界面和主对话都以 8090 实际加载的档位为准（服务端说了算）。
    # 路由模式（一份配置多档）：served 只是"当前热着的"，保留用户选的档，交给 Basalt 自己热切。
    if served and not multi:
        model = served
    elif multi and model and model not in ids:
        model = served or (ids[0] if ids else model)
    return {
        "endpoint": llamacpp_url(c),
        "model": model,
        "key": str(c.get("local_key") or "sk-basalt-local").strip(),
        "models": locals_,
        "served": served,
        "ids": ids,
        "multi": multi,
        "alive": bool(h),
        "loaded": bool(h.get("loaded")),
        "loading": bool(h.get("loading")),
        "percent": h.get("percent"),
        "max_context": int(h.get("max_context") or 0) if h else 0,
    }


def cloud_block(c=None):
    """云端主模型块：地址 / Key / 协议线 / 出网代理 / 当前模型 / 云端清单。"""
    c = c if c is not None else config()
    _, clouds_ = _split_models(c)
    return {
        "base_url": str(c.get("base_url") or "").strip(),
        "api_key": str(c.get("api_key") or "").strip(),
        "wire": str(c.get("wire") or "openai").strip().lower(),
        "proxy": str(c.get("proxy") or "").strip(),
        "model": str(c.get("model") or "").strip(),
        "models": clouds_,
    }


def active_main(c=None):
    """当前生效的主模型目标（供主对话与 dfy_models 主场景跟随）。

    返回 {mode, base_url, api_key, model, wire, proxy, scope}：
      · cloud → base_url 是云端厂商/OFM 地址；
      · local → base_url 是本机回环端点（8090/v1），经代理转 OpenAI 协议。
    """
    c = c if c is not None else config()
    if active_mode(c) == "local":
        lb = local_block(c)
        return {"mode": "local", "base_url": lb["endpoint"], "api_key": lb["key"],
                "model": lb["model"], "wire": "openai", "proxy": "", "scope": "local"}
    cb = cloud_block(c)
    return {"mode": "cloud", "base_url": cb["base_url"], "api_key": cb["api_key"],
            "model": cb["model"], "wire": cb["wire"], "proxy": cb["proxy"], "scope": "cloud"}


# 各厂商"官方标注免费"的模型目录。
#
# 为什么不能只靠厂商的 /models 接口：实测智谱的 /api/paas/v4/models 只返回
# 12 个付费模型（glm-4.5 / glm-4.6 / glm-4.7 / glm-5 系列），
# **一个免费模型都没有** —— 免费模型是「不限量但不在清单里」的，
# 照着接口返回的清单填，用户就永远看不到免费那批。
# 所以拉取厂商清单时，必须再并上这份内置目录。
#
# 能力标注（vision/thinking）是逐个实测出来的：
#   · glm-4.7-flash  支持思维链，不支持看图（发 image part 报 1210）
#   · glm-4.6v-flash 支持思维链，也支持看图
#   · glm-4.5-flash  支持思维链，不支持看图
#   · glm-4-flash / glm-4-flashx  都不支持思维链、不支持看图
FREE_MODEL_CATALOG = {
    "bigmodel.cn": [
        {"id": "glm-4.7-flash", "vision": False, "thinking": True,
         "note": "官方免费 · 文本 · 200K 上下文"},
        {"id": "glm-4.6v-flash", "vision": True, "thinking": True,
         "note": "官方免费 · 支持看图"},
        {"id": "glm-4.5-flash", "vision": False, "thinking": True,
         "note": "免费 · 文本 · 128K"},
        {"id": "glm-4-flash", "vision": False, "thinking": False,
         "note": "老牌免费 · 轻量"},
        {"id": "glm-4-flashx", "vision": False, "thinking": False,
         "note": "老牌免费 · 更快"},
    ],
}


def free_models_for(base_url):
    """这个接口地址对应厂商的免费模型清单（没有就给空表）。"""
    b = (base_url or "").lower()
    for frag, items in FREE_MODEL_CATALOG.items():
        if frag in b:
            return [dict(x) for x in items]
    return []


# 代理端口探测结果缓存，避免每轮对话探十几次（本地回环本身极快，1 秒足够新鲜）
_PROBE = {"t": 0.0, "ok": False}


def proxy_alive(timeout=0.25):
    """11435 上有没有进程在听。"""
    now = time.time()
    if now - _PROBE["t"] < 1.0:
        return _PROBE["ok"]
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect(("127.0.0.1", 11435))
        ok = True
    except Exception:
        ok = False
    finally:
        try:
            s.close()
        except Exception:
            pass
    _PROBE.update(t=now, ok=ok)
    return ok


def base():
    """当前该把请求打到哪里（给 Ollama 形状的接口用：/api/chat、/api/ps、/api/tags…）。

    云端开着但兼容代理没跑起来（开机自启时 pythonw 先启动、或者用户手动
    杀了代理窗口）时，**不能**把请求丢给一个没人听的端口——那样整个程序
    会变成"什么都发不出去，还退不回本地"。这里先尝试把代理拉起来，
    拉不起来才退回 11434，至少能说话，设置页会显示"代理未就绪"。

    本地 Basalt 不走这条路：它只说 OpenAI 协议，主对话由 chat_target() 直接
    连到 8090/v1，代理不再是必经之路，所以这里也不再ensure_proxy（拉起来也
    只是白占一个进程）。剩下那些 Ollama 专有接口（/api/ps、/api/tags）在本地
    模式下拿不到就按原有 try/except 走默认值。
    """
    if enabled():
        if proxy_alive():
            return PROXY_BASE
        if ensure_proxy():
            return PROXY_BASE
    return LOCAL_BASE


# 自愈节流：代理挂了才尝试重启，20 秒内最多试一次，别把请求卡住
_HEAL = {"t": 0.0}


def ensure_proxy(wait=1.2):
    """云端模式下代理没在听 → 自己把它拉起来（后台 pythonw，无窗口）。

    以前只在"保存配置"和程序启动那一刻拉一次，代理中途崩了就一直没人管：
    插件（选表情包、判心情、记记忆）全部悄悄打到 11434，云端模型名在那里
    是 404，表现就是"云端能聊天，但不发表情包了"。
    """
    now = time.time()
    if now - _HEAL["t"] < 20.0:
        return proxy_alive()
    _HEAL["t"] = now
    try:
        import subprocess
        import sys
        p = os.path.join(HERE, "cloud_proxy.py")
        if not os.path.exists(p):
            return False
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen([sys.executable, p], cwd=HERE, creationflags=flags)
        deadline = time.time() + wait
        while time.time() < deadline:
            time.sleep(0.15)
            _PROBE["t"] = 0.0          # 让 proxy_alive 重新探
            if proxy_alive():
                return True
    except Exception:
        pass
    _PROBE["t"] = 0.0
    return proxy_alive()


def url(path):
    """path 形如 '/api/chat'。"""
    if not path.startswith("/"):
        path = "/" + path
    return base() + path


def is_basalt_model(model, c=None):
    """这个模型名是不是本机 Basalt 在服务的（决定能不能直连 8090）。

    规则故意简单：Ollama 的模型名一定带冒号（`qwen3-vl:2b`），Basalt 的不带
    （`qwen4-quality` / `qwen4-speed`）。名字和实际档位对不上没关系——
    `normalize_model()` 会问一次 8090 到底在服务哪个，再顶替过去。
    """
    name = str(model or "").strip()
    if not name:
        return True
    if ":" in name:
        return False
    return True


_SERVED = {"t": 0.0, "id": ""}


def served_model(c=None, timeout=2.0):
    """问 8090 现在实际在服务哪个模型（30 秒缓存）。

    为什么不能只信配置：界面里选的 `qwen4-speed` 可能和 Basalt 当前加载的
    档位（`quality`）不一致，直接把旧名字发过去就是 404。以服务端为准最省事。
    """
    now = time.time()
    if now - _SERVED["t"] < 30 and _SERVED["id"]:
        return _SERVED["id"]
    try:
        req = urllib.request.Request(llamacpp_url(c).rstrip("/") + "/models")
        with _LOCAL_OPENER.open(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "ignore"))
        mid = ((d.get("data") or [{}])[0] or {}).get("id") or ""
    except Exception:
        mid = ""
    _SERVED.update(t=now, id=mid)
    return mid


_SERVE_IDS = {"t": 0.0, "ids": []}


def basalt_serve_ids(c=None, timeout=1.5):
    """8090 对外提供的全部 alias（10 秒缓存）。

    单档配置只回一个；`router.json`（一份配置列多档）会回多个——这时"实际加载的
    那一个"只是当前热着的，不能拿来覆盖用户在肥鱼里选的档。
    """
    now = time.time()
    if now - _SERVE_IDS["t"] < 10 and _SERVE_IDS["ids"]:
        return list(_SERVE_IDS["ids"])
    ids = []
    try:
        req = urllib.request.Request(llamacpp_url(c).rstrip("/") + "/models")
        with _LOCAL_OPENER.open(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "ignore"))
        for m in (d.get("data") or []):
            mid = str((m or {}).get("id") or "").strip()
            if mid:
                ids.append(mid)
    except Exception:
        ids = []
    _SERVE_IDS.update(t=now, ids=ids)
    return list(ids)


_HEALTH = {"t": 0.0, "d": None}


def _engine_root(c=None):
    u = llamacpp_url(c).rstrip("/")
    for suf in ("/v1/chat/completions", "/chat/completions", "/v1", "/api/chat"):
        if u.endswith(suf):
            u = u[:-len(suf)]
            break
    return u.rstrip("/")


def local_health(c=None, timeout=1.5):
    """问本机 Basalt `/health`（1 秒缓存）。

    返回 {loaded, loading, model, max_context, percent, ...}；服务没起/读不到返回 None。
    配置页显示实际档位、测试连接给出人话错误、发请求前按真实上下文裁剪都要用这一份。
    """
    now = time.time()
    if now - _HEALTH["t"] < 1.0:
        return _HEALTH["d"]
    d = None
    try:
        req = urllib.request.Request(_engine_root(c) + "/health")
        with _LOCAL_OPENER.open(req, timeout=timeout) as r:
            obj = json.loads(r.read().decode("utf-8", "ignore"))
        if isinstance(obj, dict):
            d = obj
    except Exception:
        d = None
    _HEALTH.update(t=now, d=d)
    return d


def local_context(c=None, default=16384):
    """本机 Basalt 当前真正可用的上下文长度。优先 `/health.max_context`，服务没起再退回配置预设。"""
    h = local_health(c, timeout=0.8) or {}
    try:
        n = int(h.get("max_context") or 0)
    except Exception:
        n = 0
    if n > 0:
        return n
    c = c if c is not None else config()
    mid = str(c.get("local_model") or "").strip()
    try:
        for m in (c.get("models") or []):
            if isinstance(m, dict) and str(m.get("id") or "") == mid:
                return int(m.get("context") or default)
    except Exception:
        pass
    return default


def normalize_model(model=None, c=None):
    """把模型名对齐到当前模式真正能服务的那个。

    本地：只处理"Basalt 族"（不带冒号的本地名），问 8090 实际在服务哪个；
    `qwen3-vl:2b` 这种 Ollama 模型原样返回。
    云端：前端可能还记着上一个本地名（`qwen4-speed`），直接发给厂家就是
    "model not found"，所以名单里没有的一律落回 cloud_config 的主模型。
    """
    name = str(model or "").strip()
    c = c if c is not None else config()
    if active_mode(c) != "local":
        blk = cloud_block(c)
        ids = set()
        for m in (blk.get("models") or []):
            if isinstance(m, dict) and m.get("id"):
                ids.add(str(m["id"]).strip())
        main = str(blk.get("model") or "").strip()
        if name and ids and name not in ids and ":" not in name and main:
            return main
        return name
    if local_backend(c) == "llamacpp" and not enabled(c) and is_basalt_model(name, c):
        ids = basalt_serve_ids(c)
        # 路由模式：名字在 8090 的清单里就放行，让 Basalt 按请求的 model 热切
        if name and len(ids) > 1 and name in ids:
            return name
        served = served_model(c)
        if served:
            return served
    return name


def chat_target(model=None, c=None):
    """主对话该打到哪儿：返回 (url, wire)。

    本地模式且 8090 在听 → 直连 `/v1/chat/completions`（OpenAI 线），
    不再经 11435 翻译一层；
    云端模式 → 直连厂家的 `/chat/completions`（同样是 OpenAI 线），
    11435 那层翻译已经废弃，云端不再绕它。

    这就是"把 11435 从必经之路降级为按需件"的那一刀：只要模型属于 Basalt，
    请求不碰代理；只要模式是云端，请求也不碰代理。
    """
    c = c if c is not None else config()
    if (local_backend(c) == "llamacpp"
            and not enabled(c)
            and is_basalt_model(model, c)
            and llamacpp_alive()):
        return llamacpp_url(c).rstrip("/") + "/chat/completions", "openai"
    if active_mode(c) != "local" and ":" not in str(model or ""):
        b = str(cloud_block(c).get("base_url") or "").rstrip("/")
        if b:
            return b + "/chat/completions", "openai"
    return url("/api/chat"), "ollama"


def opener():
    return _LOCAL_OPENER
