# -*- coding: utf-8 -*-
"""流式版后端 agent 循环探针：验证 run_stream 能边打字边跑工具。

    G:\\dafeiyu_v2\\venv\\Scripts\\python.exe probes\\probe_agent_stream.py "列一下 G:\\doubaoG\\models 里有什么"
"""
import json
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import dfy_agent          # noqa: E402
import dfy_tools as T    # noqa: E402

SYS = (
    "你是大肥鱼，一台 Windows 电脑上的私人助手。回答口语、简短。\n"
    "【你能动手】你手上有本机工具（读文件、列目录、联网搜索、跑代码、截屏、打开文件）。"
    "用户问到具体的文件、目录、屏幕、实时信息时，直接调工具去拿，别凭记忆猜。"
)


def chat_stream(url, model, msgs, tools, on_delta):
    body = {"model": model, "stream": True, "messages": msgs}
    if tools:
        body["tools"] = tools
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    content, calls = "", []
    with urllib.request.urlopen(req, timeout=300) as r:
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
                on_delta(t)
            if m.get("tool_calls"):
                calls.extend(m["tool_calls"])
            if obj.get("done"):
                break
    out = {"role": "assistant", "content": content}
    if calls:
        out["tool_calls"] = calls
    return out


def main():
    argv = list(sys.argv[1:])
    url = "http://127.0.0.1:11435/api/chat"
    model = "qwen4-quality"
    if "--url" in argv:
        i = argv.index("--url"); url = argv[i + 1]; del argv[i:i + 2]
    if "--model" in argv:
        i = argv.index("--model"); model = argv[i + 1]; del argv[i:i + 2]
    task = " ".join(argv).strip() or "列一下 G:\\doubaoG\\models 里有什么"

    def on_event(kind, kw):
        if kind == "delta":
            sys.stdout.write(kw["text"]); sys.stdout.flush()
        elif kind == "run":
            print("\n  -> 调用 %s %s" % (kw["name"], json.dumps(kw["args"], ensure_ascii=False)))
        elif kind == "result":
            print("  <- %s %dms %s" % ("ok" if kw["ok"] else "err", kw["ms"],
                                       (kw["content"] or "").replace("\n", " ")[:70]))
        elif kind == "deny":
            print("\n  xx 拒绝 %s" % kw["name"])

    print("任务：%s\n--- 流式输出 ---" % task)
    r = dfy_agent.run_stream(
        [{"role": "system", "content": SYS}, {"role": "user", "content": task}],
        lambda m, t, d: chat_stream(url, model, m, t, d),
        impls=T.default_impls(), max_steps=3, on_event=on_event,
        ask=lambda n, a: True)
    print("\n--- 结束 ---")
    print("工具步数：%d  结束原因：%s" % (len(r["steps"]), r["stopped"]))
    sys.exit(0 if r["answer"] and r["stopped"] == "done" else 2)


if __name__ == "__main__":
    main()