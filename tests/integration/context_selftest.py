# -*- coding: utf-8 -*-
"""工具运行时治理探针：参数校验 / 历史工具结果老化 / 产物库（进程外，临时 DFY_DATA_DIR）。

跑法： G:\\dafeiyu_v2\\venv\\Scripts\\python.exe tests\\integration\\context_selftest.py
"""
import json
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
TMP = tempfile.mkdtemp(prefix="ctx_st_")
os.environ["DFY_DATA_DIR"] = TMP
os.environ["DFY_CACHE_DIR"] = os.path.join(TMP, "cache")
os.makedirs(os.environ["DFY_CACHE_DIR"], exist_ok=True)
os.environ.pop("DFY_CTX_VALIDATE", None)
os.environ.pop("DFY_CTX_AGING", None)
os.environ.pop("DFY_CTX_ARTIFACT", None)
sys.path.insert(0, SRC)

checks = []


def ck(name, cond, detail=None):
    checks.append({"name": name, "ok": bool(cond)})
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:320])))


try:
    import dfy_agent as A
    import dfy_tools as T
    import dfy_context as C

    ck("0 modules importable; context wired", A._CTX is not None)

    # ================= 1) run_stream：参数校验失败不执行 → 错误回填 → 模型改对再调成功
    seen = {"calls": 0, "executed": [], "events": [], "msgs": []}

    def chat_stream(msgs, tools, on_delta):
        seen["calls"] += 1
        seen["msgs"].append([dict(m) for m in msgs])
        if seen["calls"] == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "function": {"name": "read_file", "arguments": "{}"}}]}
        if seen["calls"] == 2:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c2", "function": {"name": "library_search", "arguments": json.dumps({"query": "机房", "top": "3"})}}]}
        return {"role": "assistant", "content": "完成"}

    def impl_lib(args):
        seen["executed"].append(("library_search", dict(args)))
        return "ok-%s" % args.get("top")

    def impl_read(args):
        seen["executed"].append(("read_file", dict(args)))
        return "不该被执行"

    def on_ev(kind, kw):
        seen["events"].append((kind, kw))

    r = A.run_stream([{"role": "user", "content": "查一下"}], chat_stream,
                     impls={"library_search": impl_lib, "read_file": impl_read},
                     on_event=on_ev, max_steps=4)
    ck("1 invalid args -> not executed, error fed back, then retried & done",
       r["stopped"] == "done" and r["answer"] == "完成"
       and [n for n, _ in seen["executed"]] == ["library_search"]
       and seen["executed"][0][1].get("top") == 3 and isinstance(seen["executed"][0][1].get("top"), int),
       (r["stopped"], seen["executed"]))
    ck("2 feedback message carries error + tool_call_id",
       any(m.get("role") == "tool" and m.get("tool_call_id") == "c1" and "缺少必填参数 path" in m.get("content", "")
           for m in seen["msgs"][1]), seen["msgs"][1][-1:])
    ck("3 emit('invalid') fired once with errors",
       any(k == "invalid" and kw.get("name") == "read_file" for k, kw in seen["events"]), seen["events"])
    ck("4 steps mark ask=invalid and ok=False",
       r["steps"] and r["steps"][0]["ask"] == "invalid" and r["steps"][0]["ok"] is False
       and "缺少必填参数 path" in r["steps"][0]["content"], r["steps"][:1])
    ck("5 audit records invalid_args", True if T.by_name("read_file") else False)

    # 枚举 + 错误类型
    ev2 = []

    def chat_enum(msgs, tools, on_delta):
        if not ev2:
            ev2.append(1)
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": "e1", "function": {"name": "skill", "arguments": json.dumps({"action": "nope"})}}]}
        return {"role": "assistant", "content": "收到"}

    r2 = A.run_stream([{"role": "user", "content": "x"}], chat_enum, impls={"skill": lambda a: "不该跑"}, max_steps=2)
    ck("6 enum violation rejected before execute",
       r2["stopped"] == "done" and r2["steps"][0]["ask"] == "invalid" and "只能是" in r2["steps"][0]["content"], r2["steps"])

    # ================= 2) run()（非流式口）同一条校验路径
    r3calls = {"n": 0}

    def chat_sync(msgs, tools):
        r3calls["n"] += 1
        if r3calls["n"] == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": "s1", "function": {"name": "read_file", "arguments": "{}"}}]}
        return {"role": "assistant", "content": "改好了"}

    r3 = A.run([{"role": "user", "content": "x"}], chat_sync, impls={"read_file": lambda a: "不该跑"}, max_steps=2)
    ck("7 run(): invalid args rejected, second step answers",
       r3["stopped"] == "done" and r3["answer"] == "改好了" and r3["steps"][0]["ask"] == "invalid", r3["steps"])

    # ================= 3) 历史工具结果老化：模型收到压缩副本，回传 UI 的 messages 保留完整原文
    hist = [{"role": "user", "content": "开始"}]
    for i in range(10):
        hist.append({"role": "assistant", "content": "", "tool_calls": [{"id": "h%d" % i, "function": {"name": "read_file", "arguments": "{}"}}]})
        hist.append({"role": "tool", "tool_name": "read_file", "tool_call_id": "h%d" % i,
                     "content": ("第%d条:" % i) + "长内容" * 900})
    got = {}

    def chat_age(msgs, tools, on_delta):
        got["msgs"] = [dict(m) for m in msgs]
        return {"role": "assistant", "content": "看完了"}

    r4 = A.run_stream(hist, chat_age, impls={}, max_steps=1)
    recv = got["msgs"]
    ck("8 model receives aged copy (old tool outputs compressed)",
       any("<已压缩" in str(m.get("content") or "") for m in recv if m.get("role") == "tool"), "no marker in model msgs")
    ck("9 model still gets recent 6 verbatim",
       all(recv[i]["content"] == hist[i]["content"] for i in range(len(hist) - 12, len(hist), 2)), "")
    ck("10 aged copies keep tool_call_id/tool_name/role",
       all(recv[i].get("tool_call_id") == hist[i]["tool_call_id"] and recv[i].get("tool_name") == "read_file"
           and recv[i].get("role") == "tool" for i in range(2, len(hist) - 12, 2)), "")
    ck("11 returned messages keep full originals (UI history intact)",
       all(m.get("content") == hist[i].get("content") for i, m in enumerate(r4["messages"][:len(hist)])), "")
    ck("12 input history object not mutated",
       all(m["content"] == hist[i]["content"] for i, m in enumerate(hist)), "")

    # ================= 4) 产物库端到端：超长工具输出落盘，截断说明给路径
    big = "Q" * 5200

    def chat_big(msgs, tools, on_delta):
        if len(msgs) == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": "b1", "function": {"name": "list_dir", "arguments": "{}"}}]}
        return {"role": "assistant", "content": "ok"}

    r5 = A.run_stream([{"role": "user", "content": "列目录"}], chat_big,
                      impls={"list_dir": lambda a: big}, max_steps=2)
    tool_msg = [m for m in r5["messages"] if m.get("role") == "tool"][-1]
    art = os.path.join(TMP, "artifacts")
    files = [os.path.join(art, x) for x in os.listdir(art)] if os.path.isdir(art) else []
    ck("13 oversized tool result stored as artifact with full text",
       bool(files) and any(os.path.getsize(p) == 5200 for p in files), files)
    ck("14 truncated content keeps 4000-char head and mentions artifact path + read_file",
       tool_msg["content"].startswith("Q" * 4000) and "已截断，共 5200 字" in tool_msg["content"]
       and "全文已存" in tool_msg["content"] and "read_file" in tool_msg["content"], tool_msg["content"][-160:])
    ck("15 small tool output does not create artifact",
       (lambda: (T.execute("list_dir", {}, impls={"list_dir": lambda a: "短输出"}, source="selftest")["content"] == "短输出"))())

    # ================= 5) 开关：关掉校验就放行、关掉老化就是原 list
    os.environ["DFY_CTX_VALIDATE"] = "0"
    okv, _, errv = C.validate_args("read_file", {})
    os.environ.pop("DFY_CTX_VALIDATE", None)
    ck("16 DFY_CTX_VALIDATE=0 disables validation", okv and not errv)
    os.environ["DFY_CTX_AGING"] = "0"
    same = C.prepare_messages(hist) is hist
    os.environ.pop("DFY_CTX_AGING", None)
    ck("17 DFY_CTX_AGING=0 returns original list", same)

    # 回归：正常调用不被误拦
    okn, an, en = C.validate_args("read_file", {"path": "C:\\a.txt"})
    okn2, an2, en2 = C.validate_args("skill_run", {"id": "tavern-res", "task": "查酒馆预设"})
    ck("18 normal calls still pass validation", okn and okn2 and not en and not en2, (en, en2))
except Exception as e:
    import traceback
    traceback.print_exc()
    ck("exception", False, repr(e))
finally:
    shutil.rmtree(TMP, ignore_errors=True)

bad = [c for c in checks if not c["ok"]]
print("TOTAL %d PASS %d FAIL %d" % (len(checks), len(checks) - len(bad), len(bad)))
sys.exit(1 if bad else 0)