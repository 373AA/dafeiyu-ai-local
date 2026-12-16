# -*- coding: utf-8 -*-
"""LLM 传输层：把「发请求 / 解析回复」从主程序里单拎出来。

为什么单独一个文件
------------------
主程序里原来有两份几乎一样的 HTTP 代码：`agent_run.chat()`（非流式）和
`agent_send.chat_stream()`（流式）。它们跟界面推送、模型参数、业务判断混在
一起，导致这层既不能单测、也没法给别的入口复用（比如 DSH 插件、QQ 侧）。

这里只做三件事，别的什么都不管：
    1. 组一个「不走系统代理」的 opener（本机 11434/11435 必须直连）
    2. POST JSON，超时由调用方给
    3. 把回复解析成统一的 message dict

两条线，按 URL 自己认
--------------------
    .../api/chat             Ollama 线：整行 NDJSON，message.content
    .../chat/completions     OpenAI 线：SSE data: 帧，choices[].delta

调用方只管拿地址（`api_base.chat_target()`），body 仍按 Ollama 形状写
（`options` / `num_predict` / `think` / `format` / `images`），跨线转换在这里做。
这样主对话直连 Basalt 8090 时就不必再过一层翻译代理。

业务（用哪个模型、要不要带 tools、推送什么事件）全部留在调用方。
"""
import base64
import json
import urllib.request

# 本机服务一律直连：用户级 http_proxy=127.0.0.1:7897，Clash 没开时
# urllib 会把 localhost 的请求也塞进代理，变成 502/拒绝连接
LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def is_openai(url):
    """地址是不是 OpenAI 线。按 URL 判定，不靠调用方传参——少一个能传错的开关。"""
    return str(url or "").rstrip("/").lower().endswith("/chat/completions")


class StreamBroken(Exception):
    """流到一半断了：把已经收到的内容一起带出来。

    以前这里是直接 `raise` 原始异常，函数内部累积的 `content` 跟着异常一起丢掉，
    调用方只能靠自己在 `on_delta` 里另记一份——两份状态，谁少了谁多了说不清。
    现在「说到一半」成了一等结果：谁想知道模型断气前说了什么，读 `partial`。
    """

    def __init__(self, partial="", calls=None, cause=None):
        self.partial = partial or ""
        self.calls = list(calls or [])
        self.cause = cause
        self.err_name = type(cause).__name__ if cause is not None else "StreamBroken"
        self.err_text = str(cause) if cause is not None else ""
        super().__init__(("%s: %s" % (self.err_name, self.err_text)).strip(": ") or "stream broken")


def _cloud_auth(req, url):
    """云端直连时补 Authorization。

    11435 那层翻译废弃后，主对话直接打厂家 /chat/completions，密钥没人替它加，
    不加就是 401。只在 url 命中 cloud_config 的 base_url 时补，别的地址一律不动。
    """
    try:
        import api_base
        cb = api_base.cloud_block()
        base = str(cb.get("base_url") or "").rstrip("/").lower()
        key = str(cb.get("api_key") or "")
        if base and key and str(url or "").lower().startswith(base):
            req.add_header("Authorization", "Bearer " + key)
    except Exception:
        pass


def _post(url, body, timeout, opener=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})
    _cloud_auth(req, url)
    return (opener or LOCAL_OPENER).open(req, timeout=timeout)


# ---------------------------------------------------------------- 跨线转换
# Ollama 的 options 里这些是"装载/批处理"参数，OpenAI 线没有对应字段，直接丢；
# 留着会被严格的 OpenAI 服务端当未知字段拒掉。
_OPENAI_DROP = ("num_ctx", "num_predict", "num_batch", "num_thread", "num_gpu",
                "num_keep", "repeat_penalty", "repeat_last_n", "num_predict_keep")


def _image_part(img):
    """Ollama 的 images 是裸 base64，OpenAI 要 data URL。已经是 data: 的原样用。"""
    s = str(img or "")
    if s.startswith("data:"):
        return {"type": "image_url", "image_url": {"url": s}}
    mime = "image/png"
    try:
        head = base64.b64decode(s[:16] + "=" * (-len(s[:16]) % 4))
        if head[:3] == b"\xff\xd8\xff":
            mime = "image/jpeg"
        elif head[:4] == b"RIFF":
            mime = "image/webp"
        elif head[:3] == b"GIF":
            mime = "image/gif"
    except Exception:
        pass
    return {"type": "image_url", "image_url": {"url": "data:%s;base64,%s" % (mime, s)}}


def to_openai_body(body, url=""):
    """把 Ollama 形状的请求体翻成 OpenAI 形状。调用方不用自己拼两套。

    url 只用来判断厂商的思考链开关写法（DeepSeek 默认开思考、要显式关）。
    """
    b = dict(body or {})
    b.pop("keep_alive", None)
    _think = b.pop("think", None)
    fmt = b.pop("format", None)
    opts = b.pop("options", None) or {}
    if opts.get("num_predict"):
        b["max_tokens"] = int(opts["num_predict"])
    for k in ("temperature", "top_p", "seed", "stop"):
        if opts.get(k) is not None:
            b[k] = opts[k]
    if isinstance(fmt, dict):
        b["response_format"] = fmt
    elif str(fmt).lower() in ("json", "json_object"):
        b["response_format"] = {"type": "json_object"}
    msgs = []
    for m in b.get("messages") or []:
        m2 = dict(m)
        imgs = m2.pop("images", None)
        if imgs:
            parts = []
            if m2.get("content"):
                parts.append({"type": "text", "text": m2["content"]})
            parts.extend(_image_part(i) for i in imgs)
            m2["content"] = parts
        # OpenAI 收 role=tool 必须带 tool_call_id；没有就补一个占位，别让整轮 400
        if m2.get("role") == "tool" and not m2.get("tool_call_id"):
            m2["tool_call_id"] = "call_0"
        msgs.append(m2)
    b["messages"] = msgs
    # DeepSeek 默认把思考链打开：实测同一句话，开思考 prompt 35 tokens、关思考 9 tokens，
    # 输出还要多烧 20~200 个 reasoning token（都按输出 4 元/M 计费）。
    # 深度思考关着（think=False）时按官方参数显式关掉；别的厂商不动——未知字段容易整轮 400。
    if _think is False and "deepseek" in str(url or "").lower():
        b["thinking"] = {"type": "disabled"}
    return b


def from_openai_message(m):
    """OpenAI 的 message → 统一 message（含 thinking、Ollama 风格 tool_calls）。

    tool_calls 里 arguments 是 JSON **字符串**，而主程序两条线（dfy_agent）吃的是
    arguments 为 dict 的形状；在这里 parse 掉，上层就不用分情况。
    """
    m = m or {}
    content = m.get("content")
    if isinstance(content, list):      # 少数服务把正文也按 parts 返回
        content = "".join(p.get("text") or "" for p in content if isinstance(p, dict))
    out = {"role": m.get("role") or "assistant", "content": (content or "")}
    think = m.get("reasoning_content") or m.get("reasoning") or ""
    if think:
        out["thinking"] = think
    calls = []
    for c in (m.get("tool_calls") or []):
        fn = c.get("function") if isinstance(c.get("function"), dict) else c
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except Exception:
                args = {"_raw": args}
        if not isinstance(args, dict):
            args = {}
        call = {"function": {"name": fn.get("name") or "", "arguments": args}}
        if c.get("id"):
            call["id"] = c["id"]
        calls.append(call)
    if calls:
        out["tool_calls"] = calls
    return out


def chat_once(url, body, timeout=180, opener=None):
    """非流式：返回 message dict（{"role","content","thinking"?,"tool_calls"?}）。

    和原来 agent_run.chat() 等价：只取顶层 message，其它字段丢掉。
    """
    if is_openai(url):
        with _post(url, to_openai_body(body, url), timeout, opener) as r:
            obj = json.loads(r.read().decode("utf-8"))
        if isinstance(obj, dict) and obj.get("choices"):
            return from_openai_message((obj["choices"][0] or {}).get("message"))
        if isinstance(obj, dict) and obj.get("error") and not obj.get("message"):
            raise RuntimeError(str(obj["error"])[:300])
        return from_openai_message(obj.get("message") if isinstance(obj, dict) else {})
    with _post(url, body, timeout, opener) as r:
        return json.loads(r.read().decode("utf-8")).get("message") or {}


def _stream_openai(r, on_delta=None, on_meta=None):
    """读 OpenAI 的 SSE，边读边回调，最后拼成统一 message。

    三个坑，都在这儿处理掉：
      1. 帧是 `data: {...}`，中间还有 `: keepalive` 注释行和 `data: [DONE]`
      2. tool_calls 是**增量**的：name 只来一次，arguments 一片片来，必须按 index 拼
      3. 有的服务不开 stream 就直接返回整块 JSON —— 落到 json.loads 分支当整体处理
    """
    content = ""
    thinking = ""
    calls = {}
    usage = {}

    def _emit(text):
        if not text:
            return
        if on_delta:
            try:
                on_delta(text)
            except Exception:
                pass

    for raw in r:
        line = raw.decode("utf-8", "ignore").strip()
        if not line or line.startswith(":"):
            continue
        if line.startswith("data:"):
            line = line[5:].strip()
        if line == "[DONE]":
            break
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("usage"):
            usage = obj["usage"] or {}
        for ch in (obj.get("choices") or []):
            d = ch.get("delta") or ch.get("message") or {}
            t = d.get("content")
            if isinstance(t, list):
                t = "".join(p.get("text") or "" for p in t if isinstance(p, dict))
            if t:
                content += t
                _emit(t)
            th = d.get("reasoning_content") or d.get("reasoning") or ""
            if th:
                thinking += th
            for c in (d.get("tool_calls") or []):
                idx = c.get("index")
                if idx is None:
                    idx = len(calls)
                slot = calls.setdefault(idx, {"id": "", "name": "", "args": ""})
                if c.get("id"):
                    slot["id"] = c["id"]
                fn = c.get("function") or {}
                if fn.get("name"):
                    slot["name"] = fn["name"]
                piece = fn.get("arguments")
                if piece:
                    slot["args"] += piece if isinstance(piece, str) else json.dumps(piece, ensure_ascii=False)
        if obj.get("done") is True:      # 兼容被代理包了一层的 Ollama 帧
            break

    if on_meta and usage:
        try:
            on_meta({"prompt_eval_count": int(usage.get("prompt_tokens") or 0),
                     "eval_count": int(usage.get("completion_tokens") or 0),
                     "prompt_cache_count": int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)})
        except Exception:
            pass

    msg = {"role": "assistant", "content": content}
    if thinking:
        msg["thinking"] = thinking
    if calls:
        msg["tool_calls"] = [{"function": {"name": v["name"], "arguments": _parse_args(v["args"])},
                              **({"id": v["id"]} if v["id"] else {})}
                             for _, v in sorted(calls.items())]
    return msg


def _parse_args(s):
    try:
        v = json.loads(s or "{}")
        return v if isinstance(v, dict) else {"_raw": s}
    except Exception:
        return {"_raw": s} if s else {}


def chat_stream(url, body, timeout=300, opener=None, on_delta=None, on_meta=None):
    """流式：逐行读 NDJSON，边读边回调，最后返回拼好的 message dict。

    on_delta(text)   每收到一段正文就调一次
    on_meta(dict)    收到 done 帧时调一次，带 prompt_eval_count / eval_count /
                     prompt_cache_count 和 ms

    返回 {"role":"assistant","content":..., "tool_calls":[...]?}
    url / body 由调用方准备（body 里已有 stream=True、tools、options）。
    地址是 /chat/completions 的走 OpenAI 的 SSE 解析，其余走 Ollama 的 NDJSON。
    """
    if is_openai(url):
        try:
            with _post(url, to_openai_body(body, url), timeout, opener) as r:
                return _stream_openai(r, on_delta, on_meta)
        except Exception as _e:
            raise StreamBroken("", [], _e) from _e
    content = ""
    calls = []
    try:
        with _post(url, body, timeout, opener) as r:
            for raw in r:
                line = raw.decode("utf-8", "ignore").strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                m = obj.get("message") or {}
                t = m.get("content") or ""
                if t:
                    content += t
                    if on_delta:
                        try:
                            on_delta(t)
                        except Exception:
                            pass
                if m.get("tool_calls"):
                    calls.extend(m["tool_calls"])
                if obj.get("done"):
                    if on_meta:
                        try:
                            on_meta({
                                "prompt_eval_count": int(obj.get("prompt_eval_count") or 0),
                                "eval_count": int(obj.get("eval_count") or 0),
                                "prompt_cache_count": int(obj.get("prompt_cache_count") or 0),
                            })
                        except Exception:
                            pass
                    break
    except Exception as _e:
        # 网络/超时：把已经收到的部分一起交回调用方（带着 partial 走），
        # 不再让「半句话」随异常一起消失。
        raise StreamBroken(content, calls, _e) from _e
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = calls
    return msg