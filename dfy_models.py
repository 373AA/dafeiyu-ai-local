# -*- coding: utf-8 -*-
"""场景 → 模型 的唯一路由表。

理由：以前每个调用点各自写死模型名（`qwen3:4b`、`qwen3-vl-plus`…）和地址
（`api_base.url('/api/chat')`），换一次模型要改十个地方，而且大部分写死的名字
在自己机器上根本不存在——标题、记忆、分类这些「顺带跑一下」的功能会静默失败，
用户只看到标题永远是第一句话、记忆永远不增长。

现在所有非主对话的模型调用都问这里要「这个场景用哪个模型、走哪个地址」：

    import dfy_models as M
    M.chat("title", [{"role":"user","content":"..."}], max_tokens=40)

配置在 <DFY_DATA_DIR>/models.json（不存在就按 DEFAULTS 生成一份）。
每个场景一条，字段：

    enabled    false 表示这个场景整体关掉（返回空串，调用方走自己的兜底）
    api        "openai" → POST {base_url}/chat/completions（llama.cpp / Basalt / 云厂商）
               "ollama" → POST {base_url}/api/chat
    gateway    "direct"（默认，直连 base_url）| "proxy"（先走 11435 代理，
               把 base_url 作为仅本机回环的本地目标带过去；代理不在听自动退回直连）
    base_url   到 /v1 为止（openai）或到根（ollama）
    model      模型 id
    其余        max_tokens / temperature / timeout / key 都可按场景覆盖

切换模型只改这份 json，不用重启主程序（每次现读，和 api_config 一个规矩）。
"""

import json
import os
import urllib.request

DEFAULTS = {
    "note": "场景 → 模型。改完即时生效。api: openai=OpenAI 兼容(/chat/completions)，ollama=Ollama(/api/chat)。",
    "fallback_scene": "chat",
    "scenes": {
        # 主对话 / 工作区：source=main 跟随当前主模型模式（云端 OFM 或本地 8090），
        # 端点/模型由 api_base.active_main() 解析，不在此写死。
        "chat": {"enabled": True, "api": "openai", "gateway": "proxy", "source": "main",
                 "base_url": "", "model": "",
                 "max_tokens": 8192, "temperature": 0.8, "timeout": 180},
        "work": {"enabled": True, "api": "openai", "gateway": "proxy", "source": "main",
                 "base_url": "", "model": "",
                 "max_tokens": 8192, "temperature": 0.6, "timeout": 300},
        # 看图 / 截图转述（跟随主模型）
        "vision": {"enabled": True, "api": "openai", "gateway": "proxy", "source": "main",
                   "base_url": "", "model": "",
                   "max_tokens": 512, "temperature": 0.1, "timeout": 90},
        # 对话标题（十几个字，短、快）—— 走 CPU 上的 Qwen3-1.7B，不占显存
        "title": {"enabled": True, "api": "openai",
                  "base_url": "http://127.0.0.1:8081/v1", "model": "Qwen3-1.7B-Q4_K_M.gguf",
                  "max_tokens": 48, "temperature": 0.2, "timeout": 40, "no_think": True},
        # 记忆提炼（后台静默跑，宁可慢点也别占前台）
        "memory": {"enabled": True, "api": "openai",
                   "base_url": "http://127.0.0.1:8081/v1", "model": "Qwen3-1.7B-Q4_K_M.gguf",
                   "max_tokens": 320, "temperature": 0.2, "timeout": 90, "no_think": True},
        # 桌宠碎碎念 / 人格生成（跟随主模型）
        "persona": {"enabled": True, "api": "openai", "gateway": "proxy", "source": "main",
                    "base_url": "", "model": "",
                    "max_tokens": 400, "temperature": 0.9, "timeout": 90},
        # 联网前的三分类（闲聊/创作/实时），只要几个字，压到最短
        "classify": {"enabled": True, "api": "openai",
                     "base_url": "http://127.0.0.1:8081/v1", "model": "Qwen3-1.7B-Q4_K_M.gguf",
                     "max_tokens": 64, "temperature": 0.0, "timeout": 25, "no_think": True},
        # Query 改写（2~5 个关键词）—— 用 4B：1.7B 会把「烂尾」写成「砚尾」，改写错了整轮召回都歪
        "rewrite": {"enabled": True, "api": "openai",
                    "base_url": "http://127.0.0.1:8083/v1", "model": "Qwen3-4B-Q4_K_M.gguf",
                    "max_tokens": 48, "temperature": 0.0, "timeout": 40, "no_think": True},
        # AI 创作里的文案/提示词（跟随主模型）
        "create": {"enabled": True, "api": "openai", "gateway": "proxy", "source": "main",
                   "base_url": "", "model": "",
                   "max_tokens": 1024, "temperature": 0.9, "timeout": 120},
        # 向量：本机 Qwen3-Embedding-0.6B（CPU，1024 维，与百炼 text-embedding-v4 同维）
        "embed": {"enabled": True, "api": "openai",
                  "base_url": "http://127.0.0.1:8082/v1", "model": "Qwen3-Embedding-0.6B-Q8_0.gguf",
                  "timeout": 30},
    },
}


def _data_dir():
    return os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu_v2\data"


def path():
    return os.path.join(_data_dir(), "models.json")


def _load():
    """每次现读。文件坏了也不抛：退回 DEFAULTS，功能退化成"用主模型"。"""
    c = json.loads(json.dumps(DEFAULTS))
    try:
        with open(path(), "r", encoding="utf-8") as f:
            d = json.load(f) or {}
    except Exception:
        return c
    if not isinstance(d, dict):
        return c
    scenes = c["scenes"]
    for k, v in (d.get("scenes") or {}).items():
        if isinstance(v, dict):
            base = dict(scenes.get(k) or {})
            base.update(v)
            scenes[k] = base
    if d.get("fallback_scene"):
        c["fallback_scene"] = d["fallback_scene"]
    return c


def ensure():
    """第一次跑：把默认表落盘，用户能直接改文件。"""
    p = path()
    if os.path.exists(p):
        return p
    try:
        d = os.path.dirname(p)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(DEFAULTS, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    except Exception:
        pass
    return p


def route(scene):
    """返回某场景最终生效的配置（含回落）。永远返回 dict，不抛。"""
    c = _load()
    scenes = c["scenes"]
    r = dict(scenes.get(scene) or {})
    if not r:
        r = dict(scenes.get(c.get("fallback_scene") or "chat") or {})
    return r


def _proxy_base():
    """11435 代理在听就返回其根地址，否则空串（场景退回直连，不因代理挂掉静默失效）。"""
    try:
        import api_base
        if api_base.proxy_alive():
            return api_base.PROXY_BASE
    except Exception:
        pass
    return ""


def resolve(scene, max_tokens=None, temperature=None, timeout=None, think=None):
    """场景 → 一次调用需要的一切：地址、协议、模型、预算、思考开关。

    为什么单独抽出来：以前 chat() 一人在解析，流式调用方（视觉那条）只能
    自己再写一遍 URL 和模型名，结果两边各自漂移（一个 qwen3-vl:2b、一个
    qwen2.5vl:7b）。解析只留这一份，谁要发请求都问这里。

    返回 dict：
        enabled    False 表示这个场景关掉/没配模型，调用方直接兜底
        url        最终要打的完整地址
        proto      "ollama"（body 用 options/num_predict）| "openai"（max_tokens）
        via_proxy  是否走了 11435 代理（代理会把 body 改写成 Ollama 形态）
    """
    r = route(scene)
    if not r.get("enabled", True):
        return {"enabled": False}
    # 关思考的两种写法：Basalt 认 reasoning_effort=none；llama.cpp(Qwen3) 只认模板参数
    # enable_thinking=false —— 实测对 llama-server 传 reasoning_effort 会被无视，
    # 1.7B 硬想 15 秒还把 max_tokens 吃光、正文变空。场景里写 no_think: true 即可。
    if r.get("no_think") and not r.get("chat_template_kwargs"):
        r["chat_template_kwargs"] = {"enable_thinking": False}
    api = str(r.get("api") or "openai").lower()
    if str(r.get("source") or "") == "main":
        # 跟随主模型：本地模式打 8090 回环端点，云端模式打厂家 base_url。
        # 都拿真地址真 key——11435 已废弃，不再"base 留空让代理转"。
        import api_base
        am = api_base.active_main()
        base = str(am["base_url"] or "").rstrip("/")
        model = str(am["model"] or "")
        key = str(am["api_key"] or "")
    else:
        base = str(r.get("base_url") or "").rstrip("/")
        model = str(r.get("model") or "")
        key = str(r.get("key") or "")
        # 场景指向云端地址但没单独填 key：复用 cloud_config 里那份，避免明文密钥多副本。
        if not key and base:
            try:
                import api_base
                cb = api_base.cloud_block()
                if base.lower() == str(cb.get("base_url") or "").rstrip("/").lower():
                    key = str(cb.get("api_key") or "")
            except Exception:
                pass
    if not model:
        return {"enabled": False, "reason": "场景 %s 没配模型" % scene}
    # DeepSeek 默认开思考链（官方参数 thinking.type=disabled 才能关），
    # 写进 chat_template_kwargs 它会 400，所以 true/no_think 按厂商分开落。
    if r.get("no_think") and "deepseek" in base.lower():
        r.pop("chat_template_kwargs", None)
        r["reasoning"] = r.get("reasoning") or "none"
    elif r.get("no_think") and r.get("chat_template_kwargs") == {"enable_thinking": False}:
        pass
    proxy = _proxy_base() if str(r.get("gateway") or "direct").lower() == "proxy" else ""
    via_proxy = bool(proxy)
    if via_proxy:
        url = proxy + "/api/chat"
    elif api == "ollama":
        url = base + "/api/chat"
    else:
        url = base + "/chat/completions"
    return {
        "enabled": True,
        "scene": scene,
        "url": url,
        "proto": "ollama" if (via_proxy or api == "ollama") else "openai",
        "via_proxy": via_proxy,
        "base": base,
        "api": api,
        "model": model,
        "key": key,
        "max_tokens": int(max_tokens or r.get("max_tokens") or 512),
        "temperature": (r.get("temperature", 0.7) if temperature is None else temperature),
        "timeout": timeout or r.get("timeout") or 60,
        "think": think,
        "no_think": bool(r.get("no_think")),
        "chat_template_kwargs": r.get("chat_template_kwargs"),
        # "none" 让轻量场景不跑思考链（Basalt 支持 reasoning_effort）
        "reasoning": r.get("reasoning"),
    }


def chat(scene, messages, max_tokens=None, temperature=None, timeout=None,
         think=None, images=None):
    """按场景调一次模型，返回正文文本；失败抛异常（调用方自己兜底）。

    images: base64 字符串列表，只对 vision 场景有意义。
    think: 仅对 Ollama 协议生效；OpenAI 协议的思考由模型自己决定。
    """
    c = resolve(scene, max_tokens=max_tokens, temperature=temperature,
                timeout=timeout, think=think)
    if not c.get("enabled"):
        return ""
    url, base, model, key, mt = c["url"], c["base"], c["model"], c["key"], c["max_tokens"]
    tp, to, reasoning = c["temperature"], c["timeout"], c["reasoning"]
    via_proxy, api, ctk = c["via_proxy"], c["api"], c["chat_template_kwargs"]

    if images:
        msg = {"role": "user", "content": [
            {"type": "text", "text": str(messages[-1].get("content") or "")},
        ]}
        for b64 in images:
            msg["content"].append({
                "type": "image_url",
                "image_url": {"url": "data:image/jpeg;base64," + str(b64)},
            })
        messages = list(messages[:-1]) + [msg]

    if via_proxy:
        # 走 11435 代理：base 非空时把该本机回环实例作为本地目标带过去（CPU 小车）；
        # base 留空则不带本地目标，代理按 cloud_config 走云端快档。
        # 代理不在听时上面已退回直连。响应是 Ollama 形态（message.content）。
        body = {"model": model, "messages": messages, "stream": False,
                "options": {"num_predict": int(mt), "temperature": float(tp)}}
        if base:
            body["_dfy_local_base"] = base
        body["think"] = bool(think) if think is not None else not bool(c["no_think"])
        if isinstance(ctk, dict) and ctk:
            body["chat_template_kwargs"] = ctk
    elif api == "ollama":
        body = {"model": model, "messages": messages, "stream": False,
                "options": {"num_predict": int(mt), "temperature": float(tp)}}
        if think is not None:
            body["think"] = bool(think)
        if isinstance(ctk, dict) and ctk:
            body["chat_template_kwargs"] = ctk
    else:
        body = {"model": model, "messages": messages, "stream": False,
                "max_tokens": int(mt), "temperature": float(tp)}
        if reasoning:
            body["reasoning_effort"] = str(reasoning)
        if isinstance(ctk, dict) and ctk:
            body["chat_template_kwargs"] = ctk

    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, json.dumps(body, ensure_ascii=False).encode("utf-8"), headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=to) as resp:
        d = json.loads(resp.read().decode("utf-8", "ignore"))

    if via_proxy or api == "ollama":
        out = ((d.get("message") or {}).get("content") or "")
    else:
        ch = (d.get("choices") or [{}])[0]
        msg = (ch.get("message") or {})
        out = (msg.get("content") or "")
        # 思考链吃掉全部 max_tokens 时正文会是空的：把推理尾巴当答案兜住，
        # 否则标题/分类会静默变成空串。
        if not str(out).strip():
            out = (msg.get("reasoning_content") or msg.get("reasoning") or "")
    return str(out).strip()


def embed(texts, timeout=None):
    """把一批文本打成向量；场景关着或失败返回 []（调用方跳过语义重排）。"""
    r = route("embed")
    if not r.get("enabled", True) or not r.get("model"):
        return []
    base = str(r.get("base_url") or "").rstrip("/")
    if not base:
        return []
    try:
        # 本机回环实例（8082 向量等）：端口没在听就直接返回 []，别把请求交给 11435 代理再等超时。
        # 实测 8082 挂掉时 memory_search 会被拖到 ~2.1s（代理转发失败耗时），快失败后只剩毫秒级。
        try:
            import socket as _socket
            import urllib.parse as _up
            _u = _up.urlparse(base)
            if _u.hostname in ("127.0.0.1", "localhost", "::1"):
                _sk = _socket.socket()
                _sk.settimeout(0.15)
                try:
                    if _sk.connect_ex((_u.hostname, int(_u.port or 80))) != 0:
                        return []
                finally:
                    _sk.close()
        except Exception:
            pass
        out, batch = [], 10          # dashscope 单批上限 10，本地接口也吃得下
        tf = timeout or r.get("timeout") or 30
        headers = {"Content-Type": "application/json"}
        if r.get("key"):
            headers["Authorization"] = "Bearer " + str(r["key"])
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        proxy = _proxy_base()
        for i in range(0, len(texts), batch):
            chunk = texts[i:i + batch]
            body = {"model": r.get("model"), "input": chunk}
            if proxy:
                body["_dfy_local_base"] = base
                url = proxy + "/v1/embeddings"
            else:
                url = base + "/embeddings"
            req = urllib.request.Request(url,
                                         json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                         headers)
            with opener.open(req, timeout=tf) as resp:
                d = json.loads(resp.read().decode("utf-8", "ignore"))
            for row in (d.get("data") or []):
                v = row.get("embedding")
                if isinstance(v, list) and v:
                    out.append([float(x) for x in v])
        return out if len(out) == len(texts) else []
    except Exception:
        return []