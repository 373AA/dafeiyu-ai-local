# -*- coding: utf-8 -*-
"""探针 2：走 11435 代理，复刻前端的请求体，看 tool_calls 会不会被翻译层吃掉。"""
import json, urllib.request
import probe_tools as P

URL = "http://127.0.0.1:11435/api/chat"


def call(stream, think=None, system=P.SYSTEM_LONG, tools=True):
    body = {"model": "qwen4-quality",
            "messages": ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": P.Q}],
            "stream": stream,
            "keep_alive": "5m",
            "options": {"num_ctx": 32768, "temperature": 0.85, "num_predict": 3000}}
    if think is not None:
        body["think"] = think
    if tools:
        body["tools"] = P.TOOLS
    req = urllib.request.Request(URL, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        raw = r.read().decode("utf-8", "replace")
    if not stream:
        j = json.loads(raw)
        m = j.get("message") or {}
        return {"done_reason": j.get("done_reason"),
                "tc": [(t.get("function") or {}).get("name") for t in (m.get("tool_calls") or [])],
                "text": (m.get("content") or "")[:80]}
    tcs, txt, dr = [], "", None
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        j = json.loads(line)
        m = j.get("message") or {}
        if m.get("tool_calls"):
            tcs = [(t.get("function") or {}).get("name") for t in m["tool_calls"]]
        if m.get("content"):
            txt += m["content"]
        if j.get("done"):
            dr = j.get("done_reason")
    return {"done_reason": dr, "tc": tcs, "text": txt[:80]}


for label, kw in [
    ("1 非流式 长system think缺省", dict(stream=False)),
    ("2 流式 长system think缺省", dict(stream=True)),
    ("3 流式 长system think=True", dict(stream=True, think=True)),
    ("4 流式 无system", dict(stream=True, system="")),
    ("5 流式 长system 无tools", dict(stream=True, tools=False)),
]:
    try:
        print(label, "->", json.dumps(call(**kw), ensure_ascii=False))
    except Exception as e:
        print(label, "-> ERROR", repr(e))