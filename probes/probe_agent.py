# -*- coding: utf-8 -*-
"""后端 agent 循环探针：不经过界面，直接验证 dfy_agent + dfy_tools。

跑法（在 src/dafeiyu-ai-local 下）：
    G:\\dafeiyu_v2\\venv\\Scripts\\python.exe probes\\probe_agent.py "列一下 G:\\doubaoG\\models 里有什么"
    ... probe_agent.py "读一下 <某个文件> 说什么" --url http://127.0.0.1:11435/api/chat --model qwen4-quality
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
    "用户问到具体的文件、目录、屏幕、实时信息时，直接调工具去拿，别凭记忆猜，"
    "也别回答“我看不到”。拿到结果就用大白话说结论。"
)


def post(url, payload, timeout=180):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def main():
    argv = [a for a in sys.argv[1:]]
    url = "http://127.0.0.1:11435/api/chat"
    model = "qwen4-quality"
    if "--url" in argv:
        i = argv.index("--url"); url = argv[i + 1]; del argv[i:i + 2]
    if "--model" in argv:
        i = argv.index("--model"); model = argv[i + 1]; del argv[i:i + 2]
    task = " ".join(argv).strip() or "列一下 G:\\doubaoG\\models 里有什么"

    def chat(messages, tools):
        body = {"model": model, "stream": False, "messages": messages}
        if tools:
            body["tools"] = tools
        r = post(url, body)
        return r.get("message") or {}

    def on_event(kind, kw):
        if kind == "run":
            print("  -> 调用 %s %s" % (kw["name"], json.dumps(kw["args"], ensure_ascii=False)))
        elif kind == "result":
            head = (kw["content"] or "").replace("\n", " ")[:80]
            print("  <- %s %dms %s" % ("ok" if kw["ok"] else "err", kw["ms"], head))
        elif kind == "deny":
            print("  xx 拒绝 %s" % kw["name"])

    msgs = [{"role": "system", "content": SYS},
            {"role": "user", "content": task}]
    print("任务：%s" % task)
    r = dfy_agent.run(msgs, chat, impls=T.default_impls(), max_steps=3,
                      on_event=on_event, ask=lambda n, a: True)
    print("\n工具步数：%d  结束原因：%s" % (len(r["steps"]), r["stopped"]))
    print("最终回答：\n%s" % r["answer"])
    ok = bool(r["answer"]) and r["stopped"] in ("done",)
    sys.exit(0 if ok else 2)


if __name__ == "__main__":
    main()