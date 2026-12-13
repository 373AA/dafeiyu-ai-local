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
    3. 把 Basalt/Ollama 的行式 NDJSON 解析成 message dict

业务（用哪个模型、要不要带 tools、推送什么事件）全部留在调用方。
"""
import json
import urllib.request

# 本机服务一律直连：用户级 http_proxy=127.0.0.1:7897，Clash 没开时
# urllib 会把 localhost 的请求也塞进代理，变成 502/拒绝连接
LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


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


def _post(url, body, timeout, opener=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})
    return (opener or LOCAL_OPENER).open(req, timeout=timeout)


def chat_once(url, body, timeout=180, opener=None):
    """非流式：返回 message dict（{"role","content","tool_calls"?}）。

    和原来 agent_run.chat() 等价：只取顶层 message，其它字段丢掉。
    """
    with _post(url, body, timeout, opener) as r:
        return json.loads(r.read().decode("utf-8")).get("message") or {}


def chat_stream(url, body, timeout=300, opener=None, on_delta=None, on_meta=None):
    """流式：逐行读 NDJSON，边读边回调，最后返回拼好的 message dict。

    on_delta(text)   每收到一段正文就调一次
    on_meta(dict)    收到 done 帧时调一次，带 prompt_eval_count / eval_count /
                     prompt_cache_count 和 ms

    返回 {"role":"assistant","content":..., "tool_calls":[...]?}
    url / body 由调用方准备（body 里已有 stream=True、tools、options）。
    """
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