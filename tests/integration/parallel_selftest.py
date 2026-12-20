# -*- coding: utf-8 -*-
"""并行只读工具探针（进程外，临时 DFY_DATA_DIR）。

验证：同轮多个只读调用并发跑、结果按调用顺序回填；重复调用照旧跳过；
读写混合仍串行；parallel_read=false / DFY_CTX_PARALLEL=0 退回串行；
parallel_max 限制并发；非流式 run() 同样生效。

跑法： G:\\dafeiyu_v2\\venv\\Scripts\\python.exe tests\\integration\\parallel_selftest.py
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
TMP = tempfile.mkdtemp(prefix="par_st_")
os.environ["DFY_DATA_DIR"] = TMP
os.environ["DFY_CACHE_DIR"] = os.path.join(TMP, "cache")
os.makedirs(os.environ["DFY_CACHE_DIR"], exist_ok=True)
os.environ.pop("DFY_CTX_PARALLEL", None)
sys.path.insert(0, SRC)

checks = []


def ck(name, cond, detail=None):
    checks.append({"name": name, "ok": bool(cond)})
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:320])))


def _add_tool(name, level="read", timeout=10):
    T.TOOLS.append({
        "name": name, "label": name, "desc": "parallel selftest fake tool",
        "level": level, "timeout": timeout,
        "params": {
            "type": "object",
            "properties": {"tag": {"type": "string"}, "ms": {"type": "number"}},
            "required": ["tag"],
        },
    })


try:
    import dfy_agent as A
    import dfy_tools as T
    import dfy_context as C

    for _n, _lv in (("par_read_a", "read"), ("par_read_b", "read"), ("par_read_c", "read"),
                    ("par_write_x", "write")):
        _add_tool(_n, _lv)

    LOCK = threading.Lock()
    LOG = []          # [(tag, start, end)]


    def _mk_impl(toolname):
        def _impl(args):
            tag = str(args.get("tag") or "?")
            ms = float(args.get("ms") or 0)
            t0 = time.monotonic()
            time.sleep(ms / 1000.0)
            t1 = time.monotonic()
            with LOCK:
                LOG.append((tag, t0, t1))
            return "ok-%s" % tag
        return _impl


    IMPLS = {n: _mk_impl(n) for n in ("par_read_a", "par_read_b", "par_read_c", "par_write_x")}


    def _calls(*items):
        return {"role": "assistant", "content": "", "tool_calls": [
            {"id": cid, "type": "function",
             "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
            for cid, name, args in items]}


    def _run_stream_tool_calls(turn_call, max_steps=2, cancel=None, ask=None, on_event=None):
        st = {"n": 0}

        def chat_stream(msgs, tools, on_delta):
            st["n"] += 1
            if st["n"] == 1:
                return turn_call
            return {"role": "assistant", "content": "完成"}

        return A.run_stream([{"role": "user", "content": "go"}], chat_stream,
                            impls=IMPLS, max_steps=max_steps, cancel=cancel, ask=ask,
                            on_event=on_event)


    # ================= 1) 两个只读调用并发：耗时取最大值、消息按调用顺序回填
    LOG.clear()
    ev = []
    r = _run_stream_tool_calls(_calls(
        ("c1", "par_read_a", {"tag": "a", "ms": 350}),
        ("c2", "par_read_b", {"tag": "b", "ms": 350})),
        on_event=lambda k, kw: ev.append((k, kw)))
    el = (max(x[2] for x in LOG) - min(x[1] for x in LOG)) * 1000.0 if len(LOG) == 2 else 9999
    overlap = len(LOG) == 2 and max(x[1] for x in LOG) < min(x[2] for x in LOG)
    tool_msgs = [m for m in r["messages"] if m.get("role") == "tool"]
    ck("1 two read calls overlap & finish in ~max(ms)", overlap and el < 560, (el, overlap, LOG))
    ck("1b results backfilled in call order with tool_call_id",
       r["stopped"] == "done" and r["answer"] == "完成"
       and [m.get("tool_call_id") for m in tool_msgs] == ["c1", "c2"]
       and "ok-a" in tool_msgs[0]["content"] and "ok-b" in tool_msgs[1]["content"]
       and [s["name"] for s in r["steps"]] == ["par_read_a", "par_read_b"],
       (r["stopped"], tool_msgs, r["steps"]))
    ck("1c run events in call order", [kw.get("name") for k, kw in [(k, w) for k, w in ev if k == "run"]]
       == ["par_read_a", "par_read_b"], ev)

    # ================= 2) 同轮重复调用：第二次跳过，只跑一次
    LOG.clear()
    r = _run_stream_tool_calls(_calls(
        ("d1", "par_read_a", {"tag": "x", "ms": 30}),
        ("d2", "par_read_a", {"tag": "x", "ms": 30}),
        ("d3", "par_read_b", {"tag": "y", "ms": 30})))
    ck("2 duplicate in same batch skipped, others run",
       len(LOG) == 2 and [s.get("ask") for s in r["steps"]] == ["auto", "repeat", "auto"]
       and all(s["ok"] for s in r["steps"] if s.get("ask") == "auto")
       and len(r["steps"]) == 3, (LOG, r["steps"]))

    # ================= 3) 读写混合：必须串行、按顺序
    LOG.clear()
    r = _run_stream_tool_calls(_calls(
        ("e1", "par_read_a", {"tag": "r1", "ms": 200}),
        ("e2", "par_write_x", {"tag": "w1", "ms": 200}),
        ("e3", "par_read_b", {"tag": "r2", "ms": 200})), ask=lambda n, a: {"allowed": True})
    by = {x[0]: x for x in LOG}
    ordered = (by["r1"][2] <= by["w1"][1] + 0.03 and by["w1"][2] <= by["r2"][1] + 0.03) if len(LOG) == 3 else False
    total = (max(x[2] for x in LOG) - min(x[1] for x in LOG)) * 1000.0 if len(LOG) == 3 else 0
    ck("3 mixed read+write stays sequential in order", ordered and total >= 560
       and [s["name"] for s in r["steps"]] == ["par_read_a", "par_write_x", "par_read_b"]
       and all(s["ok"] for s in r["steps"]), (total, ordered, LOG, r["steps"]))

    # ================= 4) 配置关闭 parallel_read → 串行
    LOG.clear()
    with open(os.path.join(TMP, "context.json"), "w", encoding="utf-8") as f:
        json.dump({"parallel_read": False}, f)
    os.utime(os.path.join(TMP, "context.json"), (time.time() + 2, time.time() + 2))
    r = _run_stream_tool_calls(_calls(
        ("f1", "par_read_a", {"tag": "s1", "ms": 250}),
        ("f2", "par_read_b", {"tag": "s2", "ms": 250})))
    total = (max(x[2] for x in LOG) - min(x[1] for x in LOG)) * 1000.0 if len(LOG) == 2 else 0
    ck("4 context.json parallel_read=false -> serial", total >= 470 and r["stopped"] == "done", total)

    # 环境变量 DFY_CTX_PARALLEL=0 也关（配置里已开回 true）
    with open(os.path.join(TMP, "context.json"), "w", encoding="utf-8") as f:
        json.dump({"parallel_read": True}, f)
    os.utime(os.path.join(TMP, "context.json"), (time.time() + 4, time.time() + 4))
    os.environ["DFY_CTX_PARALLEL"] = "0"
    LOG.clear()
    r = _run_stream_tool_calls(_calls(
        ("g1", "par_read_a", {"tag": "v1", "ms": 250}),
        ("g2", "par_read_b", {"tag": "v2", "ms": 250})))
    total = (max(x[2] for x in LOG) - min(x[1] for x in LOG)) * 1000.0 if len(LOG) == 2 else 0
    ck("5 env DFY_CTX_PARALLEL=0 -> serial", total >= 470, total)
    os.environ.pop("DFY_CTX_PARALLEL", None)

    # ================= 6) parallel_max=2：3 个只读分两波
    with open(os.path.join(TMP, "context.json"), "w", encoding="utf-8") as f:
        json.dump({"parallel_read": True, "parallel_max": 2}, f)
    os.utime(os.path.join(TMP, "context.json"), (time.time() + 6, time.time() + 6))
    LOG.clear()
    r = _run_stream_tool_calls(_calls(
        ("h1", "par_read_a", {"tag": "m1", "ms": 260}),
        ("h2", "par_read_b", {"tag": "m2", "ms": 260}),
        ("h3", "par_read_c", {"tag": "m3", "ms": 260})))
    total = (max(x[2] for x in LOG) - min(x[1] for x in LOG)) * 1000.0 if len(LOG) == 3 else 0
    ck("6 parallel_max=2 -> 3 reads in 2 waves", 470 <= total < 760 and all(s["ok"] for s in r["steps"])
       and [m.get("tool_call_id") for m in r["messages"] if m.get("role") == "tool"] == ["h1", "h2", "h3"],
       (total, r["steps"]))

    # ================= 7) 非流式 run() 同样并发
    os.remove(os.path.join(TMP, "context.json"))
    LOG.clear()
    st2 = {"n": 0}

    def chat(msgs, tools):
        st2["n"] += 1
        if st2["n"] == 1:
            return _calls(("i1", "par_read_a", {"tag": "q1", "ms": 300}),
                          ("i2", "par_read_b", {"tag": "q2", "ms": 300}))
        return {"role": "assistant", "content": "完成"}

    r2 = A.run([{"role": "user", "content": "go"}], chat, impls=IMPLS, max_steps=2)
    total = (max(x[2] for x in LOG) - min(x[1] for x in LOG)) * 1000.0 if len(LOG) == 2 else 9999
    ck("7 run() non-stream parallel too", total < 520 and r2["stopped"] == "done"
       and [s["name"] for s in r2["steps"]] == ["par_read_a", "par_read_b"], (total, r2["steps"]))

    # ================= 8) 预算在串行批次里耗尽：后一个跳过、前一个照跑（保留原语义）
    st3 = {"n": 0}

    def chat_stream3(msgs, tools, on_delta):
        st3["n"] += 1
        if st3["n"] == 1:
            return _calls(("k1", "par_read_a", {"tag": "z1", "ms": 150}),
                          ("k2", "par_write_x", {"tag": "z2", "ms": 10}))
        return {"role": "assistant", "content": "完成"}

    LOG.clear()
    ev3 = []
    r = A.run_stream([{"role": "user", "content": "go"}], chat_stream3, impls=IMPLS,
                     max_steps=2, budget=0.05, ask=lambda n, a: {"allowed": True},
                     on_event=lambda k, kw: ev3.append((k, kw)))
    ck("8 budget hit between sequential calls -> later one skipped",
       r["budget_hit"] is True and [s.get("ask") for s in r["steps"]] == ["auto", "budget"]
       and [x[0] for x in LOG] == ["z1"] and any(k == "budget" for k, _ in ev3),
       (r.get("budget_hit"), r["steps"], LOG))

    # ================= 9) 取消：不执行任何工具
    LOG.clear()
    cev = threading.Event()
    cev.set()
    r = _run_stream_tool_calls(_calls(
        ("z1", "par_read_a", {"tag": "c1", "ms": 10}),
        ("z2", "par_read_b", {"tag": "c2", "ms": 10})), cancel=cev)
    ck("9 pre-cancelled -> cancelled, nothing run", r["stopped"] == "cancelled" and len(LOG) == 0,
       (r["stopped"], LOG))

    # ================= 10) 校验失败的同批调用不拖累并发的只读项
    LOG.clear()
    r = _run_stream_tool_calls(_calls(
        ("y1", "par_read_a", {"ms": 30}),           # 缺 required tag -> invalid
        ("y2", "par_read_b", {"tag": "ok", "ms": 30})))
    ck("10 invalid sibling doesn't block the read that runs",
       [s.get("ask") for s in r["steps"]] == ["invalid", "auto"]
       and len(LOG) == 1 and LOG[0][0] == "ok", (r["steps"], LOG))

except Exception as e:
    import traceback
    traceback.print_exc()
    ck("exception", False, "%s: %s" % (type(e).__name__, e))
finally:
    try:
        for _n in ("par_read_a", "par_read_b", "par_read_c", "par_write_x"):
            t = T.by_name(_n)
            if t in T.TOOLS:
                T.TOOLS.remove(t)
    except Exception:
        pass
    shutil.rmtree(TMP, ignore_errors=True)

ok = sum(1 for c in checks if c["ok"])
print(json.dumps({"total": len(checks), "passed": ok,
                  "failed": [c["name"] for c in checks if not c["ok"]]}, ensure_ascii=False))
sys.exit(0 if ok == len(checks) and checks else 1)