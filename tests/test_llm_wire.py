# -*- coding: utf-8 -*-
"""dfy_llm 两条线的解析：Ollama NDJSON 与 OpenAI SSE。

为什么要测这个
--------------
本地 Basalt 直连以后，`/api/chat` 的 Ollama 形状不再只有一种来源：
同一个函数要能吃两种线。这里用假 opener 把两种线的**真实字节**喂进去，
不碰网络、不依赖服务在跑。

    python tests/test_llm_wire.py
"""
import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import dfy_llm as L

FAIL = []


def check(name, ok, detail=""):
    print(("  OK  " if ok else " FAIL ") + name + (("  " + str(detail)) if (detail and not ok) else ""))
    if not ok:
        FAIL.append(name)


class FakeResp(object):
    def __init__(self, lines):
        self._lines = [l if isinstance(l, bytes) else str(l).encode("utf-8") for l in lines]

    def __iter__(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b"".join(self._lines)


class FakeOpener(object):
    """记下 URL 和 body，返回预置的响应行。"""

    def __init__(self, lines):
        self.lines = lines
        self.seen = []

    def open(self, req, timeout=None):
        self.seen.append({"url": req.full_url,
                          "body": json.loads(req.data.decode("utf-8"))})
        return FakeResp(self.lines)


OLLAMA_STREAM = [
    b'{"message":{"role":"assistant","content":"\xe4\xbd\xa0"},"done":false}\n',
    b'{"message":{"role":"assistant","content":"\xe5\xa5\xbd"},"done":false}\n',
    b'{"message":{"role":"assistant","content":""},"done":true,"prompt_eval_count":12,"eval_count":2}\n',
]

OPENAI_SSE = [
    b': keepalive\n',
    b'data: {"choices":[{"index":0,"delta":{"role":"assistant","content":"\xe4\xbd\xa0"}}]}\n',
    b'data: {"choices":[{"index":0,"delta":{"content":"\xe5\xa5\xbd"}}]}\n',
    b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":9,"completion_tokens":2}}\n',
    b'data: [DONE]\n',
]

OPENAI_TOOL_SSE = [
    b'data: {"choices":[{"index":0,"delta":{"content":"","tool_calls":[{"index":0,"id":"call_a","type":"function","function":{"name":"read_file","arguments":"{\\"pa"}}]}}]}\n',
    b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"th\\":\\"a.txt\\"}"}}]}}]}\n',
    b'data: [DONE]\n',
]

OPENAI_WHOLE = [b'{"choices":[{"message":{"role":"assistant","content":"\xe5\x9c\xa8"}}]}']


def t_ollama_stream():
    op = FakeOpener(OLLAMA_STREAM)
    got = []
    seen_meta = {}
    msg = L.chat_stream("http://127.0.0.1:11435/api/chat", {"model": "m", "stream": True},
                        opener=op, on_delta=got.append, on_meta=seen_meta.update)
    check("ollama 流式正文", msg.get("content") == "你好", msg)
    check("ollama 增量回调", got == ["你", "好"], got)
    check("ollama meta", seen_meta.get("prompt_eval_count") == 12, seen_meta)
    check("ollama 不改 body", "options" not in op.seen[0]["body"] and op.seen[0]["body"].get("model") == "m",
          op.seen[0]["body"])


def t_openai_stream():
    op = FakeOpener(OPENAI_SSE)
    got = []
    seen_meta = {}
    msg = L.chat_stream("http://127.0.0.1:8090/v1/chat/completions",
                        {"model": "q", "stream": True,
                         "options": {"num_predict": 64, "temperature": 0.2},
                         "keep_alive": "30m"},
                        opener=op, on_delta=got.append, on_meta=seen_meta.update)
    check("openai 流式正文", msg.get("content") == "你好", msg)
    check("openai 增量回调", got == ["你", "好"], got)
    check("openai usage 映射", seen_meta.get("prompt_eval_count") == 9 and seen_meta.get("eval_count") == 2,
          seen_meta)
    body = op.seen[0]["body"]
    check("openai body: options 拆平", body.get("max_tokens") == 64 and body.get("temperature") == 0.2, body)
    check("openai body: 去掉 keep_alive/options", "keep_alive" not in body and "options" not in body, body)


def t_openai_tool():
    op = FakeOpener(OPENAI_TOOL_SSE)
    msg = L.chat_stream("http://127.0.0.1:8090/v1/chat/completions",
                        {"model": "q", "stream": True, "tools": [{"type": "function"}]},
                        opener=op)
    calls = msg.get("tool_calls") or []
    ok = (len(calls) == 1 and calls[0]["function"]["name"] == "read_file"
          and calls[0]["function"]["arguments"] == {"path": "a.txt"}
          and calls[0].get("id") == "call_a")
    check("openai tool_calls 增量拼装", ok, msg)


def t_openai_whole():
    op = FakeOpener(OPENAI_WHOLE)
    msg = L.chat_once("http://127.0.0.1:8090/v1/chat/completions",
                      {"model": "q", "messages": [{"role": "user", "content": "hi"}]},
                      opener=op)
    check("openai 非流式整块", msg.get("content") == "在", msg)


def t_body_convert():
    body = {"model": "q", "stream": False, "keep_alive": "30m", "think": True,
            "format": "json",
            "options": {"num_ctx": 8192, "num_predict": 100, "temperature": 0, "num_gpu": 99},
            "messages": [{"role": "user", "content": "看图", "images": ["aGVsbG8="]},
                         {"role": "tool", "content": "结果"}]}
    o = L.to_openai_body(body)
    check("转换：json → response_format", o.get("response_format") == {"type": "json_object"}, o)
    check("转换：丢掉 ollama 专属键",
          not any(k in o for k in ("keep_alive", "think", "options", "num_ctx", "num_gpu")), o)
    check("转换：max_tokens", o.get("max_tokens") == 100, o)
    parts = o["messages"][0]["content"]
    ok = (isinstance(parts, list) and parts[0] == {"type": "text", "text": "看图"}
          and parts[1]["image_url"]["url"].startswith("data:image/"))
    check("转换：images → image_url", ok, parts)
    check("转换：tool 消息补 tool_call_id", o["messages"][1].get("tool_call_id") == "call_0", o["messages"][1])


def t_url_detect():
    check("识别 openai 线", L.is_openai("http://127.0.0.1:8090/v1/chat/completions"))
    check("识别 ollama 线", not L.is_openai("http://127.0.0.1:11435/api/chat"))


def t_chat_target():
    import api_base
    c = api_base.config()
    u, wire = api_base.chat_target("qwen4-quality")
    cfg_model = (api_base.local_block().get("model") or "")
    if api_base.active_mode(c) != "local":
        # 云端模式直连厂家 /chat/completions，不再绕 11435（那层翻译已废弃）
        cb = str(api_base.cloud_block(c).get("base_url") or "").rstrip("/")
        if cb:
            check("chat_target 云端直连", wire == "openai" and u == cb + "/chat/completions", (u, wire))
        else:
            check("chat_target 云端没配地址时退回 ollama", wire == "ollama", (u, wire))
    elif api_base.local_backend(c) != "llamacpp":
        check("chat_target 非本地直连场景", wire == "ollama" and u.endswith("/api/chat"), (u, wire))
    else:
        check("chat_target 本地直连", wire == "openai" and u.endswith("/chat/completions"), (u, wire))
    u2, w2 = api_base.chat_target("qwen3-vl:2b")
    check("非 Basalt 模型仍走 ollama", w2 == "ollama" and u2.endswith("/api/chat"), (u2, w2))
    print("  当前 local_model=%r  target=%s(%s)" % (cfg_model, u, wire))


if __name__ == "__main__":
    print("[dfy_llm 双线]")
    t_url_detect()
    t_ollama_stream()
    t_openai_stream()
    t_openai_tool()
    t_openai_whole()
    t_body_convert()
    t_chat_target()
    print("\n%s" % ("全部通过" if not FAIL else "失败 %d 项：%s" % (len(FAIL), ", ".join(FAIL))))
    sys.exit(1 if FAIL else 0)