# -*- coding: utf-8 -*-
"""蜂群编排探针（进程外，临时 DFY_DATA_DIR，假模型/假工具，不联网、不碰真实数据）。

覆盖：
  1. DAG 并行波次（t1/t2 并发重叠 → t3 等上游 → t4）+ 工具白名单 + 上游结果注入 + 落盘 + 事件
  2. 子代理真的调工具（read_file）→ 快照 steps / 报告文件
  3. 监工 rework → 子代理按修改要求重做 → verdict=reworked，汇总看到修订稿
  4. 监工 fail → 下游拿到「上游未完成」提示，整轮 partial
  5. 只读审计：工具被限制在 AUDIT_TOOLS；issues → 定向重做 → audit_reworked → 重新汇总
  6. 审计非 JSON / 抛错 / 关闭审计 → 不拖垮整轮
  7. 规划器先吐垃圾再吐合法 JSON → 第 2 次带上纠正提示；一直垃圾 → 兜底单子任务
  8. 取消整轮：运行中取消 → 排队子任务标 cancelled、不执行、兜底四段式、状态 cancelled
  9. 取消单个子任务：只影响那一个，整轮 partial
 10. 暂停/恢复：暂停期间规划器不被调用，恢复后跑完
 11. 整轮超时（run_timeout）：_check_timeout 抛 _RunTimeout + 实跑超时状态 timeout
 12. 子代理超时（worker_timeout 看门狗）→ 该子任务 failed（不是 cancelled），其余照常
 13. 追加指示：运行中 interrupt 重来一次、排队中 queued 生效；已结束 → ended 提示用重跑
 14. 重跑失败子任务：整轮结束后 retry → 重新汇总 → 状态从 partial 变 done；运行中拒绝
 15. allow_write：关 → run_python 被剔除；开 + ask 同意 → 允许；开 + 无 ask → 被拒；auto=True → 自动批准
 16. 索引/列表/离线快照（从 manifest 读 live=False）
 17. 主程序 / 前端静态接线

跑法： G:\\dafeiyu_v2\\venv\\Scripts\\python.exe tests\\integration\\swarm_selftest.py
"""
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
TMP = tempfile.mkdtemp(prefix="swarm_st_")
os.environ["DFY_DATA_DIR"] = TMP
os.environ["DFY_CACHE_DIR"] = os.path.join(TMP, "cache")
os.makedirs(os.environ["DFY_CACHE_DIR"], exist_ok=True)
for _k in list(os.environ):
    if _k.startswith("DFY_SWARM_"):
        os.environ.pop(_k, None)
os.environ.pop("DFY_CTX_PARALLEL", None)
sys.path.insert(0, SRC)

checks = []


def ck(name, cond, detail=None):
    checks.append({"name": name, "ok": bool(cond)})
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:340])))


ROLE_MARKS = (("planner", "【蜂群规划器】"), ("supervisor", "【蜂群监工】"), ("audit", "【蜂群只读审计】"),
              ("synth", "【蜂群汇总器】"), ("worker", "【蜂群子代理】"))


def role_of(msgs):
    sys_txt = str((msgs[0] or {}).get("content") or "") if msgs else ""
    for r, m in ROLE_MARKS:
        if m in sys_txt:
            return r
    return "?"


def sid_of(prompt):
    m = re.search(r"【你的子任务】[^\n]*（([^）]+)）", prompt or "")
    return m.group(1) if m else ""


def jplan(*subs):
    return "```json\n" + json.dumps({"subtasks": list(subs)}, ensure_ascii=False) + "\n```"


def sub(sid, goal="", deps=None, tools=None, title=None, deliverable=""):
    return {"id": sid, "title": title or ("任务" + sid), "goal": goal or ("完成 " + sid),
            "tools": tools if tools is not None else [], "depends_on": list(deps or []),
            "deliverable": deliverable, "kind": "research"}


def tc(name, args, cid="c1"):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"id": cid, "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def ok_supervisor(ids):
    def h(m, t, p, log):
        return json.dumps({"verdicts": [{"id": i, "verdict": "pass", "issue": ""} for i in ids]})
    return h


FOUR = "## 结论\n完成。\n## 各子任务结果\n- 见上\n## 审计与分歧\n无\n## 未解决 / 风险\n无"


def ok_audit(m, t, p, log):
    return json.dumps({"verdict": "pass", "checked": ["x"], "issues": [], "note": ""})


class Chat:
    """按系统提示词里的【蜂群…】标记把调用路由到对应假模型函数。"""

    def __init__(self, plan=None, worker=None, supervisor=None, audit=None, synth=None):
        self.plan = plan or jplan(sub("t1", tools=["read_file"]))
        self.worker = worker or (lambda m, t, p, log: "结论：%s 完成" % sid_of(p))
        self.supervisor = supervisor or ok_supervisor(["t1", "t2", "t3", "t4"])
        self.audit = audit or ok_audit
        self.synth = synth or (lambda m, t, p, log: FOUR)
        self.log = []

    def __call__(self, msgs, tools=None):
        r = role_of(msgs)
        prompt = "\n".join(str(x.get("content") or "") for x in msgs[1:]) if len(msgs) > 1 else ""
        tls = [S.Swarm._fn_name(s) for s in (tools or [])]
        rec = {"role": r, "prompt": prompt, "tools": tls, "n_msgs": len(msgs), "t": time.time(),
               "msgs": msgs}
        self.log.append(rec)
        h = {"planner": self.plan, "worker": self.worker, "supervisor": self.supervisor,
             "audit": self.audit, "synth": self.synth}.get(r)
        out = h(msgs, tools, prompt, self.log) if callable(h) else str(h or "?")
        if isinstance(out, dict):
            return out
        return {"role": "assistant", "content": str(out)}

    def calls(self, role, pred=None):
        rows = [x for x in self.log if x["role"] == role]
        if pred:
            rows = [x for x in rows if pred(x)]
        return rows


def mk_impls(on_call=None):
    data = {"read_file": "文件内容：第一行-ABC", "list_dir": "a.txt\nb.txt", "web_search": "搜索结果：1 条",
            "memory_search": "记忆：无", "library_search": "片段", "library_read": "正文", "run_python": "42"}
    out = {}

    def _mk(n, v):
        def f(a):
            if on_call:
                on_call(n, a)
            return v
        return f

    for n, v in data.items():
        out[n] = _mk(n, v)
    return out


def opts(**kw):
    base = {"max_workers": 3, "worker_timeout": 20, "run_timeout": 60, "audit_timeout": 20,
            "audit_max_steps": 4}
    base.update(kw)
    return base


def mk_swarm(chat, o=None, impls=None, ask=None, on_event=None, goal="测试总目标", data_dir=None):
    return S.Swarm(goal, chat, impls=impls if impls is not None else mk_impls(), ask=ask,
                   schemas=T.schemas(), opts=o or opts(), on_event=on_event, data_dir=data_dir)


def run_once(chat, o=None, **kw):
    sw = mk_swarm(chat, o=o, **kw)
    sw.run()
    return sw


def statuses(snap):
    return {s["id"]: s["status"] for s in snap["subtasks"]}


def wait_for(fn, timeout=8.0, poll=0.02):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if fn():
            return True
        time.sleep(poll)
    return False


try:
    import dfy_agent as A
    import dfy_tools as T
    import dfy_swarm as S

    # ============================================================ 1) DAG 并行 + 白名单 + 上游注入 + 落盘
    plan1 = jplan(sub("t1", "查 A", tools=["read_file"]),
                  sub("t2", "查 B", tools=["list_dir"]),
                  sub("t3", "合并 A、B", deps=["t1", "t2"], tools=[]),
                  sub("t4", "总结", deps=["t3"]))
    WL = threading.Lock()
    spans, wtools = {}, {}

    def worker1(m, t, p, log):
        sid = sid_of(p)
        with WL:
            wtools[sid] = [S.Swarm._fn_name(x) for x in (t or [])]
            spans.setdefault(sid, {})["start"] = time.monotonic()
        time.sleep({"t1": 0.32, "t2": 0.32}.get(sid, 0.03))
        with WL:
            spans[sid]["end"] = time.monotonic()
        return "结论：%s 完成（依据：工具输出）" % sid

    ev1 = []
    chat1 = Chat(plan=plan1, worker=worker1, supervisor=ok_supervisor(["t1", "t2", "t3", "t4"]))
    sw1 = run_once(chat1, on_event=lambda k, p: ev1.append((k, p)))
    snap1 = sw1.snapshot()
    sts1 = statuses(snap1)
    ck("1a DAG 全部 done", snap1["status"] == "done" and sts1 == {"t1": "done", "t2": "done", "t3": "done", "t4": "done"},
       (snap1["status"], sts1))
    ck("1b 波次正确", snap1["waves"] == [["t1", "t2"], ["t3"], ["t4"]], snap1["waves"])
    overlap = spans["t1"]["start"] < spans["t2"]["end"] and spans["t2"]["start"] < spans["t1"]["end"]
    after3 = spans["t3"]["start"] >= max(spans["t1"]["end"], spans["t2"]["end"]) - 0.01
    after4 = spans["t4"]["start"] >= spans["t3"]["end"] - 0.01
    ck("1c t1/t2 并发重叠，t3 等上游，t4 等 t3", overlap and after3 and after4, spans)
    ck("1d 子代理只拿到分配的工具", wtools.get("t1") == ["read_file"] and wtools.get("t2") == ["list_dir"]
       and wtools.get("t3") == ["read_file", "list_dir", "web_search"], wtools)
    p_t1 = chat1.calls("worker", lambda x: sid_of(x["prompt"]) == "t1")[0]["prompt"]
    p_t3 = chat1.calls("worker", lambda x: sid_of(x["prompt"]) == "t3")[0]["prompt"]
    p_t4 = chat1.calls("worker", lambda x: sid_of(x["prompt"]) == "t4")[0]["prompt"]
    ck("1e 上游结果注入下游（t3 有 t1/t2，t4 有 t3，t1 无上游段）",
       "【上游子任务结果" not in p_t1 and "【上游子任务结果" in p_t3
       and "结论：t1 完成" in p_t3 and "结论：t2 完成" in p_t3
       and "结论：t3 完成" in p_t4, (p_t3[:400], p_t4[:400]))
    ck("1f 四段式最终答复", all(h in sw1.final for h in ("## 结论", "## 各子任务结果", "## 审计与分歧", "## 未解决 / 风险"))
       and "完成。" in sw1.final, sw1.final[:200])
    files1 = [sw1.manifest_path, os.path.join(sw1.run_dir, "plan.json"),
              os.path.join(sw1.run_dir, "final.md"), os.path.join(sw1.run_dir, "audit.json"),
              os.path.join(sw1.sub_dir, "t1.md"), os.path.join(sw1.sub_dir, "t4.md")]
    ck("1g 落盘文件齐全", all(os.path.exists(x) for x in files1), [x for x in files1 if not os.path.exists(x)])
    rp1 = open(os.path.join(sw1.sub_dir, "t1.md"), encoding="utf-8").read()
    ck("1h 报告内容含结论/步骤/裁决", "结论：t1 完成" in rp1 and "## 步骤" in rp1 and "监工裁决" in rp1, rp1[:200])
    kinds1 = [k for k, _ in ev1]
    ck("1i 事件流含 plan/wave/subtask/supervisor/audit/done",
       all(k in kinds1 for k in ("plan", "wave", "subtask_start", "subtask_done", "supervisor", "audit_start",
                                 "audit_done", "done")), sorted(set(kinds1)))
    ck("1j 统计：4 次子代理运行、0 rework、llm_calls 与实际调用次数一致",
       sw1.stats["subtask_runs"] == 4 and sw1.stats["reworks"] == 0
       and sw1.stats["llm_calls"] == len(chat1.log) == 10, (sw1.stats, len(chat1.log)))
    ck("1k 监工只看到本波子任务", len(chat1.calls("supervisor")) == 3, len(chat1.calls("supervisor")))
    ck("1l 汇总器看到全部产出", "结论：t4 完成" in chat1.calls("synth")[0]["prompt"]
       and "只读审计" in chat1.calls("synth")[0]["prompt"], chat1.calls("synth")[0]["prompt"][:300])

    # ============================================================ 2) 子代理调工具（read_file）
    tool_calls_log = []

    def worker2(m, t, p, log):
        has_tool = any(x.get("role") == "tool" for x in m)
        if not has_tool:
            return tc("read_file", {"path": "G:\\a.txt"})
        return "结论：读到文件内容：第一行-ABC"

    chat2 = Chat(plan=jplan(sub("t1", "读文件", tools=["read_file"])), worker=worker2,
                 supervisor=ok_supervisor(["t1"]))
    sw2 = run_once(chat2, impls=mk_impls(lambda n, a: tool_calls_log.append((n, a))))
    snap2 = sw2.snapshot()
    sub2 = snap2["subtasks"][0]
    ck("2a 子代理调工具并完成", snap2["status"] == "done" and sub2["status"] == "done"
       and sub2["steps"] and sub2["steps"][0]["name"] == "read_file" and sub2["steps"][0]["ok"] is True
       and "第一行-ABC" in sub2["steps"][0]["brief"], sub2)
    ck("2b 工具实现收到参数、报告有步骤、汇总看到结论",
       tool_calls_log and tool_calls_log[0] == ("read_file", {"path": "G:\\a.txt"})
       and "read_file" in open(os.path.join(sw2.sub_dir, "t1.md"), encoding="utf-8").read()
       and "读到文件内容" in chat2.calls("synth")[0]["prompt"], (tool_calls_log, chat2.calls("synth")[0]["prompt"][:200]))

    # ============================================================ 3) 监工 rework
    w3_count = {"t1": 0}

    def worker3(m, t, p, log):
        sid = sid_of(p)
        if sid == "t1":
            w3_count["t1"] += 1
            if "【监工/审计修改要求" in p:
                return "修订结论：t1 补上具体数字 42"
            return "初稿：t1 结论"
        return "结论：t2 完成"

    def sup3(m, t, p, log):
        return json.dumps({"verdicts": [{"id": "t1", "verdict": "rework", "issue": "请补上具体数字"},
                                        {"id": "t2", "verdict": "pass", "issue": ""}]})

    chat3 = Chat(plan=jplan(sub("t1", "A", tools=["read_file"]), sub("t2", "B", tools=["read_file"])),
                 worker=worker3, supervisor=sup3, audit=ok_audit)
    sw3 = run_once(chat3, o=opts(max_rework=1))
    snap3 = sw3.snapshot()
    s3 = {x["id"]: x for x in snap3["subtasks"]}
    ck("3a 监工 rework → 子代理重做一次 → reworked",
       snap3["status"] == "done" and s3["t1"]["status"] == "done" and s3["t1"]["rework"] == 1
       and s3["t1"]["verdict"] == "reworked" and s3["t1"]["issue"] == "请补上具体数字"
       and s3["t2"]["verdict"] == "pass" and s3["t2"]["rework"] == 0 and w3_count["t1"] == 2,
       (s3["t1"], s3["t2"], w3_count))
    w3_t1 = chat3.calls("worker", lambda x: sid_of(x["prompt"]) == "t1")
    ck("3b 重做 prompt 带修改要求", len(w3_t1) == 2 and "请补上具体数字" in w3_t1[1]["prompt"]
       and "【监工/审计修改要求" in w3_t1[1]["prompt"], [x["prompt"][:200] for x in w3_t1])
    ck("3c 重做不重跑监工；统计 reworks=1；汇总看到修订稿与 verdict",
       len(chat3.calls("supervisor")) == 1 and sw3.stats["reworks"] == 1
       and "修订结论：t1 补上具体数字 42" in chat3.calls("synth")[0]["prompt"]
       and "verdict=reworked" in chat3.calls("synth")[0]["prompt"], chat3.calls("synth")[0]["prompt"][:400])
    ck("3d 事件流有 rework", any(k == "rework" for k, _ in [(e[0], e[1]) for e in []]) or
       any(x.get("kind") == "rework" for x in sw3.timeline), sw3.timeline[-8:])

    # ============================================================ 4) 监工 fail
    def sup4(m, t, p, log):
        return json.dumps({"verdicts": [{"id": "t1", "verdict": "pass", "issue": ""},
                                        {"id": "t2", "verdict": "fail", "issue": "完全没回答问题"}]})

    chat4 = Chat(plan=jplan(sub("t1", "A", tools=["read_file"]), sub("t2", "B", tools=["read_file"]),
                            sub("t3", "基于 B 的结论继续", deps=["t2"], tools=["read_file"])),
                 worker=lambda m, t, p, log: "结论：%s 完成" % sid_of(p), supervisor=sup4)
    sw4 = run_once(chat4)
    snap4 = sw4.snapshot()
    s4 = {x["id"]: x for x in snap4["subtasks"]}
    p4_t3 = chat4.calls("worker", lambda x: sid_of(x["prompt"]) == "t3")[0]["prompt"]
    ck("4a 监工 fail → 该子任务 failed、整轮 partial",
       snap4["status"] == "partial" and s4["t2"]["status"] == "failed" and s4["t2"]["verdict"] == "fail"
       and "完全没回答问题" in s4["t2"]["error"] and s4["t1"]["status"] == "done" and s4["t3"]["status"] == "done",
       (snap4["status"], s4["t2"], s4["t3"]))
    ck("4b 下游拿到「上游未完成」提示", "上游未完成（failed）" in p4_t3, p4_t3[:400])
    ck("4c 失败子任务不进重做、汇总标注失败", len(chat4.calls("worker", lambda x: sid_of(x["prompt"]) == "t2")) == 1
       and "status=failed" in chat4.calls("synth")[0]["prompt"], chat4.calls("synth")[0]["prompt"][:300])

    # ============================================================ 5) 只读审计 → 定向重做
    au_state = {"n": 0}

    def audit5(m, t, p, log):
        au_state["n"] += 1
        if not any(x.get("role") == "tool" for x in m):
            return tc("read_file", {"path": "subtasks/t1.md"})
        return json.dumps({"verdict": "concerns", "checked": ["读了 t1 报告"],
                           "issues": [{"sid": "t1", "issue": "数字对不上"}], "note": "请复核"})

    def worker5(m, t, p, log):
        sid = sid_of(p)
        if sid == "t1" and "只读审计发现：数字对不上" in p:
            return "复核后结论：t1 数字改为 42"
        if sid == "t1":
            return "初稿：t1 说数字是 41"
        return "结论：t2 完成"

    chat5 = Chat(plan=jplan(sub("t1", "A", tools=["read_file"]), sub("t2", "B", tools=["read_file"])),
                 worker=worker5, supervisor=ok_supervisor(["t1", "t2"]), audit=audit5)
    sw5 = run_once(chat5)
    snap5 = sw5.snapshot()
    s5 = {x["id"]: x for x in snap5["subtasks"]}
    aud_calls = chat5.calls("audit")
    ck("5a 审计工具被限制在只读集合内",
       aud_calls and set(aud_calls[0]["tools"]) <= set(S.AUDIT_TOOLS) and "read_file" in aud_calls[0]["tools"]
       and "web_search" not in aud_calls[0]["tools"] and "run_python" not in aud_calls[0]["tools"],
       aud_calls[0]["tools"] if aud_calls else None)
    ck("5b 审计 issues → 定向重做 t1（审计重做只做一次）",
       snap5["status"] == "done" and snap5["audit"].get("status") == "ok"
       and snap5["audit"].get("verdict") == "concerns"
       and snap5["audit"].get("issues_reworked") == ["t1"]
       and s5["t1"]["verdict"] == "audit_reworked" and s5["t1"]["rework"] == 1
       and s5["t2"]["rework"] == 0, (snap5["audit"], s5["t1"], s5["t2"]))
    ck("5c 审计步骤记进 audit.json、重做后重新汇总",
       isinstance(snap5["audit"].get("steps"), int) and snap5["audit"]["steps"] >= 1
       and os.path.exists(os.path.join(sw5.run_dir, "audit.json"))
       and "复核后结论：t1 数字改为 42" in chat5.calls("synth")[0]["prompt"]
       and "数字对不上" in chat5.calls("synth")[0]["prompt"],
       (snap5["audit"], chat5.calls("synth")[0]["prompt"][:300]))
    w5 = chat5.calls("worker", lambda x: sid_of(x["prompt"]) == "t1")
    ck("5d 重做 prompt 带「只读审计发现」", len(w5) == 2 and "只读审计发现：数字对不上" in w5[1]["prompt"],
       [x["prompt"][:160] for x in w5])
    _ra = aud_calls[0]["prompt"]
    ck("5f 审计 prompt 里 report_path 是绝对路径（run_dir 开头），manifest 仍存相对路径",
       json.dumps(os.path.join(sw5.run_dir, "subtasks"))[1:-1] in _ra
       and sw5.reports["t1"]["report_path"] == "subtasks/t1.md", _ra[:400])
    ck("5e 事件流含 audit_rework / audit_rework 日志", any(x.get("kind") == "audit_rework" for x in sw5.timeline))

    # ============================================================ 6) 审计非 JSON / 抛错 / 关闭
    chat6a = Chat(plan=jplan(sub("t1", tools=["read_file"])), supervisor=ok_supervisor(["t1"]),
                  audit=lambda m, t, p, log: "不是 JSON，只是一段话")
    sw6a = run_once(chat6a)
    ck("6a 审计非 JSON → skipped，不拖垮整轮", sw6a.status == "done" and sw6a.audit.get("status") == "skipped",
       (sw6a.status, sw6a.audit))

    def audit_boom(m, t, p, log):
        raise RuntimeError("审计模型炸了")

    chat6b = Chat(plan=jplan(sub("t1", tools=["read_file"])), supervisor=ok_supervisor(["t1"]), audit=audit_boom)
    sw6b = run_once(chat6b)
    ck("6b 审计抛错 → skipped + note 有失败原因，整轮 done",
       sw6b.status == "done" and sw6b.audit.get("status") == "skipped"
       and "审计调用失败" in sw6b.audit.get("note", "") and "审计模型炸了" in sw6b.audit.get("note", ""),
       (sw6b.status, sw6b.audit))
    chat6c = Chat(plan=jplan(sub("t1", tools=["read_file"])), supervisor=ok_supervisor(["t1"]))
    sw6c = run_once(chat6c, o=opts(audit_on=False))
    ck("6c audit_on=False → 不调审计", sw6c.status == "done" and not sw6c.audit and not chat6c.calls("audit"),
       (sw6c.audit, len(chat6c.calls("audit"))))

    # ============================================================ 7) 规划器重试与兜底
    def plan7(m, t, p, log):
        if len([x for x in log if x["role"] == "planner"]) == 1:
            return "好的，我来拆解一下：先查资料再总结（这里没有 JSON）"
        return jplan(sub("t1", "子任务一", tools=["read_file"]), sub("t2", "子任务二", tools=["list_dir"]))

    chat7 = Chat(plan=plan7, supervisor=ok_supervisor(["t1", "t2"]))
    sw7 = run_once(chat7)
    pl7 = chat7.calls("planner")
    ck("7a 规划器第 1 次非 JSON → 第 2 次带纠正提示并成功",
       sw7.status == "done" and sw7.plan_source == "model" and len(pl7) == 2 and pl7[1]["n_msgs"] == 4
       and "不是合法 JSON" in pl7[1]["prompt"] and [x["id"] for x in sw7.subtasks] == ["t1", "t2"]
       and any(x.get("kind") == "plan_bad_json" for x in sw7.timeline), (sw7.plan_source, len(pl7), pl7[1]["n_msgs"]))
    chat7b = Chat(plan=lambda m, t, p, log: "一直是垃圾输出", supervisor=ok_supervisor(["t1"]))
    sw7b = run_once(chat7b)
    ck("7b 规划器一直垃圾 → 兜底单子任务，整轮仍 done",
       sw7b.status == "done" and sw7b.plan_source == "fallback" and len(sw7b.subtasks) == 1
       and sw7b.subtasks[0]["id"] == "t1" and len(chat7b.calls("planner")) == 2
       and "测试总目标" in chat7b.calls("worker")[0]["prompt"], (sw7b.plan_source, sw7b.subtasks))
    chat7c = Chat(plan='{"subtasks": []}', supervisor=ok_supervisor(["t1"]))
    sw7c = run_once(chat7c)
    ck("7c 规划器空数组 → 兜底", sw7c.plan_source == "fallback" and sw7c.status == "done", sw7c.plan_source)

    # ============================================================ 8) 取消整轮
    started8 = []

    def worker8(m, t, p, log):
        started8.append(sid_of(p))
        time.sleep(0.4)
        return "迟到结论：%s" % sid_of(p)

    chat8 = Chat(plan=jplan(sub("t1", "A", tools=["read_file"]), sub("t2", "B", tools=["read_file"]),
                            sub("t3", "C", deps=["t1"], tools=["read_file"])),
                 worker=worker8, supervisor=ok_supervisor(["t1", "t2", "t3"]))
    sw8 = S.start("取消整轮测试", chat8, impls=mk_impls(), schemas=T.schemas(),
                  opts=opts(max_workers=1), on_event=None)
    t0 = time.monotonic()
    ok_run = wait_for(lambda: len(started8) >= 1 and any((x.get("status") == "running") for x in sw8.snapshot()["subtasks"]), 3.0)
    c8 = S.cancel(sw8.run_id)
    snap8 = S.wait(sw8.run_id, 10)
    ck("8a 运行中取消整轮：状态 cancelled、全部子任务 cancelled、未启动排队任务",
       ok_run and c8.get("ok") and snap8["status"] == "cancelled"
       and statuses(snap8) == {"t1": "cancelled", "t2": "cancelled", "t3": "cancelled"}
       and started8 == ["t1"], (snap8["status"], statuses(snap8), started8))
    ck("8b 取消后兜底四段式 + 风险写明提前收尾；没跑监工/审计/汇总模型",
       all(h in sw8.final for h in ("## 结论", "## 各子任务结果", "## 审计与分歧", "## 未解决 / 风险"))
       and "提前收尾（cancelled）" in sw8.final
       and not chat8.calls("supervisor") and not chat8.calls("audit") and not chat8.calls("synth"),
       (sw8.final[:300], len(chat8.calls("supervisor")), len(chat8.calls("synth"))))
    ck("8c 取消后及时收尾（<5s）、paused=False、磁盘 manifest 状态一致",
       (time.monotonic() - t0) < 6 and snap8.get("paused") is False
       and json.load(open(sw8.manifest_path, encoding="utf-8"))["status"] == "cancelled",
       time.monotonic() - t0)
    ck("8d 取消整轮后对已完成任务再 cancel 仍安全（幂等）", S.cancel(sw8.run_id).get("ok") is True)

    # ============================================================ 9) 取消单个子任务 + 运行中拒绝重跑
    started9 = []

    def worker9(m, t, p, log):
        sid = sid_of(p)
        started9.append(sid)
        time.sleep(0.35 if sid == "t1" else 0.12)
        return "结论：%s 完成" % sid

    chat9 = Chat(plan=jplan(sub("t1", "A", tools=["read_file"]), sub("t2", "B", tools=["read_file"])),
                 worker=worker9, supervisor=ok_supervisor(["t1", "t2"]))
    sw9 = S.start("取消单个测试", chat9, impls=mk_impls(), schemas=T.schemas(), opts=opts(max_workers=2))
    ok9 = wait_for(lambda: len(started9) >= 2 and sum(1 for x in sw9.snapshot()["subtasks"] if x["status"] == "running") == 2, 3.0)
    r_retry_running = sw9.retry_sub("t1")
    r_cs = S.cancel_sub(sw9.run_id, "t1")
    snap9 = S.wait(sw9.run_id, 10)
    s9 = {x["id"]: x for x in snap9["subtasks"]}
    ck("9a 取消单个子任务：t1 cancelled、t2 照常 done、整轮 partial",
       ok9 and r_cs.get("ok") and snap9["status"] == "partial" and s9["t1"]["status"] == "cancelled"
       and s9["t2"]["status"] == "done" and "t1" not in [x for x in []],
       (ok9, r_cs, snap9["status"], statuses(snap9)))
    ck("9b 已结束子任务 / 不存在的子任务 cancel_sub 被拒；运行中 retry 被拒",
       S.cancel_sub(sw9.run_id, "t2").get("ok") is False and S.cancel_sub(sw9.run_id, "nope").get("ok") is False
       and r_retry_running.get("ok") is False, (r_retry_running, ))
    ck("9c 被取消的子任务：监工看到它 cancelled 但不会被判 rework/不重跑（worker 只跑 1 次）",
       any('"status": "cancelled"' in x["prompt"] for x in chat9.calls("supervisor"))
       and s9["t1"]["verdict"] == "" and s9["t1"]["rework"] == 0 and started9.count("t1") == 1
       and not any(x.get("kind") == "rework" for x in sw9.timeline),
       (s9["t1"], started9, [x["prompt"][:260] for x in chat9.calls("supervisor")]))

    # ============================================================ 10) 暂停 / 恢复
    chat10 = Chat(plan=jplan(sub("t1", tools=["read_file"])), supervisor=ok_supervisor(["t1"]))
    sw10 = mk_swarm(chat10)
    sw10.pause()
    th10 = threading.Thread(target=sw10.run, daemon=True)
    th10.start()
    time.sleep(0.35)
    paused_ok = sw10.status == "pending" and not chat10.log and sw10.snapshot()["paused"] is True
    sw10.resume()
    th10.join(8)
    ck("10a 启动前暂停：规划器没被调用、状态 pending、paused=True", paused_ok,
       (sw10.status, len(chat10.log), sw10.snapshot().get("paused")))
    ck("10b 恢复后跑完 done", sw10.status == "done" and bool(chat10.calls("worker")), (sw10.status, len(chat10.log)))
    ck("10c timeline 有 pause/resume", any(x.get("kind") == "pause" for x in sw10.timeline)
       and any(x.get("kind") == "resume" for x in sw10.timeline))
    # 模块级 pause/resume（透过注册表）
    sw10b = S.start("模块级暂停测试", chat10, impls=mk_impls(), schemas=T.schemas(), opts=opts())
    S.wait(sw10b.run_id, 8)
    ck("10d 模块级 pause/resume/cancel_sub/steer/retry 对未知 run_id 安全返回 ok=False",
       all(S.pause("no-such").get("ok") is False and S.resume("no-such").get("ok") is False
           and S.steer("no-such", "t1", "x").get("ok") is False
           and S.cancel_sub("no-such", "t1").get("ok") is False
           and S.retry_sub("no-such", "t1").get("ok") is False
           for _ in [0]))
    ck("10e 模块级 pause/resume 返回 ok=True 并写入 timeline",
       (lambda r1, r2: r1.get("ok") and r2.get("ok") and r2.get("paused") is False)(sw10b.pause(), sw10b.resume()))

    # ============================================================ 11) 整轮超时
    sw11 = mk_swarm(Chat(), o=opts(run_timeout=2))
    sw11._t_start = time.monotonic() - 10
    raised = False
    try:
        sw11._check_timeout()
    except S._RunTimeout:
        raised = True
    ck("11a _check_timeout 超阈值抛 _RunTimeout", raised)
    chat11 = Chat(plan=jplan(sub("t1", tools=["read_file"])), supervisor=ok_supervisor(["t1"]),
                  worker=lambda m, t, p, log: (time.sleep(2.5), "慢结论：t1")[1])
    sw11b = run_once(chat11, o=opts(run_timeout=2, worker_timeout=6))
    ck("11b 整轮实跑超时 → status=timeout + 兜底四段式 + error 含 run_timeout",
       sw11b.status == "timeout" and "run_timeout" in sw11b.error
       and "提前收尾（timeout）" in sw11b.final and "## 未解决 / 风险" in sw11b.final,
       (sw11b.status, sw11b.error, sw11b.final[:200]))
    ck("11c 超时后不再调监工/审计/汇总", not chat11.calls("supervisor") and not chat11.calls("audit")
       and not chat11.calls("synth"), (len(chat11.calls("supervisor")), len(chat11.calls("synth"))))

    # ============================================================ 12) 子代理超时看门狗
    def worker12(m, t, p, log):
        sid = sid_of(p)
        if sid == "t1":
            time.sleep(2.4)
            return "迟到：t1"
        return "结论：t2 完成"

    chat12 = Chat(plan=jplan(sub("t1", "慢", tools=["read_file"]), sub("t2", "快", tools=["read_file"])),
                  worker=worker12, supervisor=ok_supervisor(["t1", "t2"]))
    t0 = time.monotonic()
    sw12 = run_once(chat12, o=opts(worker_timeout=1, max_workers=2, run_timeout=30))
    snap12 = sw12.snapshot()
    s12 = {x["id"]: x for x in snap12["subtasks"]}
    ck("12a 子代理超时 → failed（不是 cancelled）+ 提示超时秒数；快的照常 done",
       s12["t1"]["status"] == "failed" and "超时" in s12["t1"]["error"] and "1" in s12["t1"]["error"]
       and s12["t2"]["status"] == "done" and snap12["status"] == "partial",
       (s12["t1"], s12["t2"], snap12["status"]))
    ck("12b 超时看门狗及时生效（<8s）", (time.monotonic() - t0) < 8, time.monotonic() - t0)

    # ============================================================ 13) 追加指示 steer
    w13 = {"t1": 0}

    def worker13(m, t, p, log):
        sid = sid_of(p)
        if sid == "t1":
            w13["t1"] += 1
            if w13["t1"] == 1:
                time.sleep(0.5)
                return "旧结论：t1 原方案"
            if "改用B方案" in p:
                return "新结论：t1 按 B 方案完成"
            return "新结论：t1 没收到指示"
        if sid == "t2":
            time.sleep(0.25)
            return "结论：t2 完成"
        if sid == "t3":
            return "结论：t3 完成（收到C）" if "顺便看 C" in p else "结论：t3 完成（没收到C）"
        return "结论：%s 完成" % sid

    chat13 = Chat(plan=jplan(sub("t1", "A", tools=["read_file"]), sub("t2", "B", tools=["read_file"]),
                             sub("t3", "C", deps=["t1"], tools=["read_file"])),
                  worker=worker13, supervisor=ok_supervisor(["t1", "t2", "t3"]))
    sw13 = S.start("追加指示测试", chat13, impls=mk_impls(), schemas=T.schemas(), opts=opts(max_workers=2))
    ok13 = wait_for(lambda: sum(1 for x in sw13.snapshot()["subtasks"] if x["status"] == "running") == 2, 3.0)
    r_q = S.steer(sw13.run_id, "t3", "顺便看 C")      # t3 在等上游 → 排队中（queued）
    r_s1 = S.steer(sw13.run_id, "t1", "改用B方案")     # t1 正在跑 → 中断重来（interrupt）
    snap13 = S.wait(sw13.run_id, 12)
    s13 = {x["id"]: x for x in snap13["subtasks"]}
    w13_t1 = chat13.calls("worker", lambda x: sid_of(x["prompt"]) == "t1")
    p13_t3 = chat13.calls("worker", lambda x: sid_of(x["prompt"]) == "t3")[0]["prompt"]
    ck("13a 运行中 steer：t1 中断重来一次，最终是新结论、steer_count=1",
       ok13 and r_s1.get("ok") and r_s1.get("mode") == "interrupt" and snap13["status"] == "done"
       and s13["t1"]["steer_count"] == 1 and s13["t1"]["status"] == "done"
       and sw13.reports["t1"]["answer"] == "新结论：t1 按 B 方案完成" and w13["t1"] == 2
       and len(w13_t1) == 2 and "用户追加指示" in w13_t1[1]["prompt"] and "改用B方案" in w13_t1[1]["prompt"],
       (ok13, r_s1, s13["t1"], sw13.reports.get("t1"), w13, [x["prompt"][:200] for x in w13_t1]))
    ck("13b 排队中 steer：t3 首次调用 prompt 就带指示，结论体现、steer_count 仍 0",
       r_q.get("ok") and r_q.get("mode") == "queued" and "顺便看 C" in p13_t3
       and "收到C" in sw13.reports["t3"]["answer"] and s13["t3"]["steer_count"] == 0
       and s13["t2"]["status"] == "done", (r_q, p13_t3[:300], sw13.reports.get("t3"), s13["t2"]))
    ck("13c 下游 t3 用的是修订后的 t1 结论；统计 steers=1；事件含 subtask_steer",
       "新结论：t1 按 B 方案完成" in p13_t3 and "旧结论" not in p13_t3
       and sw13.stats["steers"] == 1 and any(x.get("kind") == "subtask_steer" for x in sw13.timeline)
       and any(x.get("kind") == "steer" for x in sw13.timeline), (p13_t3[:300], sw13.stats))
    r_s3 = sw13.steer("t1", "再改改")
    ck("13d 已结束子任务 steer → mode=ended 提示用重跑；空指示/不存在子任务被拒",
       r_s3.get("ok") and r_s3.get("mode") == "ended" and "重跑" in r_s3.get("note", "")
       and sw13.steer("t1", "   ").get("ok") is False and sw13.steer("nope", "x").get("ok") is False, r_s3)

    # ============================================================ 14) 重跑失败子任务 + 重新汇总
    w14 = {"n": 0}

    def worker14(m, t, p, log):
        w14["n"] += 1
        if w14["n"] == 1:
            return {"role": "assistant", "content": ""}     # 空答复 → failed（不触发 llm 重试）
        return "结论：t1 重跑成功（数字 42）"

    chat14 = Chat(plan=jplan(sub("t1", "A", tools=["read_file"])), worker=worker14,
                  supervisor=ok_supervisor(["t1"]))
    sw14 = S.start("重跑测试", chat14, impls=mk_impls(), schemas=T.schemas(), opts=opts())
    snap14 = S.wait(sw14.run_id, 10)
    ck("14a 首轮空答复 → t1 failed、整轮 partial", snap14["status"] == "partial"
       and statuses(snap14) == {"t1": "failed"} and len(chat14.calls("synth")) == 1,
       (snap14["status"], statuses(snap14), len(chat14.calls("synth"))))
    ck("14b 不存在的子任务 retry 被拒", sw14.retry_sub("nope").get("ok") is False)
    rr = sw14.retry_sub("t1", note="补上结论和数字")
    snap14b = S.wait(sw14.run_id, 10)
    st14b = {x["id"]: x for x in snap14b["subtasks"]}["t1"]
    wp14 = chat14.calls("worker")[-1]["prompt"]
    ck("14c 整轮结束后 retry → 重新执行 → 重新汇总 → 状态变 done",
       rr.get("ok") and snap14b["status"] == "done" and st14b["status"] == "done"
       and "重跑成功（数字 42）" in chat14.calls("synth")[-1]["prompt"] and len(chat14.calls("synth")) == 2
       and "补上结论和数字" in wp14 and st14b.get("rework") == 0,
       (rr, snap14b["status"], st14b, [c["prompt"][:160] for c in chat14.calls("worker")]))
    f14 = open(os.path.join(sw14.run_dir, "final.md"), encoding="utf-8").read()
    ck("14d 重跑后 retrying 标志已清、final.md 重写为 done 四段式",
       sw14.sub_state["t1"].get("retrying") is False and "## 结论" in f14 and "- 状态：done" in f14, f14[:200])

    # ============================================================ 15) allow_write / 审批
    chat15a = Chat(plan=jplan(sub("t1", "A", tools=["run_python", "read_file"])),
                   supervisor=ok_supervisor(["t1"]))
    sw15a = run_once(chat15a)
    ck("15a allow_write=False：规划器要的 run_python 被剔除，只留 read_file",
       sw15a.subtasks[0]["tools"] == ["read_file"] and sw15a.allowed_tools == list(S.READ_TOOLS)
       and chat15a.calls("worker")[0]["tools"] == ["read_file"],
       (sw15a.subtasks[0]["tools"], sw15a.allowed_tools, chat15a.calls("worker")[0]["tools"]))
    ck("15b allow_write=False 时审计工具也只有只读集合",
       set(chat15a.calls("audit")[0]["tools"]) <= set(S.AUDIT_TOOLS))

    calls15 = []

    def worker15(m, t, p, log):
        if not any(x.get("role") == "tool" for x in m):
            return tc("run_python", {"code": "print(6*7)"})
        return "结论：算出 42"

    # (b) allow_write=True + ask 同意
    chat15b = Chat(plan=jplan(sub("t1", "算", tools=["run_python"])), worker=worker15,
                   supervisor=ok_supervisor(["t1"]))
    asks = []

    def ask_yes(n, a):
        asks.append((n, a))
        return {"allowed": True, "rule": "asked_yes", "detail": "测试同意"}

    sw15b = run_once(chat15b, o=opts(allow_write=True), impls=mk_impls(lambda n, a: calls15.append((n, a))),
                     ask=ask_yes)
    s15b = sw15b.snapshot()["subtasks"][0]
    ck("15c allow_write=True + ask 同意：run_python 真执行、steps 记录、ask 被调用一次",
       sw15b.status == "done" and sw15b.subtasks[0]["tools"] == ["run_python"]
       and ("run_python", {"code": "print(6*7)"}) in calls15 and len(asks) == 1 and asks[0][0] == "run_python"
       and any(x["name"] == "run_python" and x["ok"] is True for x in s15b["steps"]),
       (sw15b.status, sw15b.subtasks[0]["tools"], calls15, asks, s15b["steps"]))
    # (c) allow_write=True + 无 ask → 被拒
    calls15.clear()
    chat15c = Chat(plan=jplan(sub("t1", "算", tools=["run_python"])), worker=worker15,
                   supervisor=ok_supervisor(["t1"]))
    sw15c = run_once(chat15c, o=opts(allow_write=True), impls=mk_impls(lambda n, a: calls15.append((n, a))), ask=None)
    s15c = sw15c.snapshot()["subtasks"][0]
    ck("15d allow_write=True 但没给 ask：run_python 不执行（被拒），子代理照常给结论",
       not calls15 and sw15c.status == "done"
       and any(x["name"] == "run_python" and x["ok"] is False and "被拒" in (x.get("brief") or "")
               for x in s15c["steps"]), (calls15, s15c["steps"], sw15c.status))
    # (d) auto=True 自动批准
    calls15.clear()
    chat15d = Chat(plan=jplan(sub("t1", "算", tools=["run_python"])), worker=worker15,
                   supervisor=ok_supervisor(["t1"]))
    asks_d = []
    sw15d = run_once(chat15d, o=opts(allow_write=True, auto=True),
                     impls=mk_impls(lambda n, a: calls15.append((n, a))),
                     ask=lambda n, a: (asks_d.append(n), {"allowed": False})[1])
    ck("15e allow_write=True + auto=True：不弹 ask 自动放行 run_python",
       sw15d.status == "done" and ("run_python", {"code": "print(6*7)"}) in calls15 and not asks_d,
       (sw15d.status, calls15, asks_d))
    # (e) ask 抛错 → 拒绝但不崩
    calls15.clear()
    chat15e = Chat(plan=jplan(sub("t1", "算", tools=["run_python"])), worker=worker15,
                   supervisor=ok_supervisor(["t1"]))

    def ask_boom(n, a):
        raise RuntimeError("窗口没了")

    sw15e = run_once(chat15e, o=opts(allow_write=True), impls=mk_impls(lambda n, a: calls15.append((n, a))), ask=ask_boom)
    ck("15f ask 回调抛错 → 当拒绝处理，不崩", sw15e.status == "done" and not calls15, (sw15e.status, calls15))

    # ============================================================ 16) 索引 / 列表 / 离线快照
    rid16 = sw1.run_id
    lr = S.list_runs(limit=100)
    ent = [x for x in lr if x.get("run_id") == rid16]
    ck("16a list_runs 含已完成任务（元信息正确）",
       ent and ent[0].get("status") == "done" and ent[0].get("n_subtasks") == 4 and ent[0].get("n_done") == 4,
       ent[:1])
    ent_live = [x for x in lr if x.get("run_id") == sw14.run_id]
    ck("16a2 仍在内存里的任务（S.start 注册）live=True", ent_live and ent_live[0].get("live") is True
       and ent_live[0].get("status") == "done", ent_live[:1])
    saved = S._RUNS.pop(rid16, None)
    try:
        off = S.snapshot(rid16)
        ck("16b 内存里没有时 snapshot 从 manifest 读（live=False，含 final/子任务）",
           off is not None and off.get("live") is False and off.get("status") == "done"
           and len(off.get("subtasks") or []) == 4 and "## 结论" in (off.get("final") or ""),
           (off or {}).get("live"))
        ent2 = [x for x in S.list_runs(limit=100) if x.get("run_id") == rid16]
        ck("16c 离线后 list_runs 仍列出且 live=False", ent2 and ent2[0].get("live") is False, ent2[:1])
    finally:
        if saved is not None:
            S._RUNS[rid16] = saved
    ck("16d 未知 run_id snapshot=None / wait=None",
       S.snapshot("no-such-run") is None and S.wait("no-such-run", 0.1) is None)
    ck("16e 落盘 plan.json 内容与 subtasks 一致",
       json.load(open(os.path.join(sw1.run_dir, "plan.json"), encoding="utf-8"))["subtasks"] == sw1.subtasks)

    # ============================================================ 18) 空答复保护（思考型模型烧光 max_tokens）
    w18 = []
    seq18 = [{"role": "assistant", "content": "", "thinking": "想了很久但没写完", "tool_calls": []},
             {"role": "assistant", "content": "关思考后的正文"}]

    def once18(m, t, think):
        w18.append(think)
        return seq18[len(w18) - 1]

    c18 = S.wrap_chat_once(once18)([{"role": "user", "content": "x"}], None)
    ck("18a 正文空+无工具调用+有思考 → 关思考重问一次并采用重问结果",
       c18.get("content") == "关思考后的正文" and w18 == [None, False], (c18, w18))
    w18.clear()
    seq18 = [{"role": "assistant", "content": "正常正文"}]
    c18b = S.wrap_chat_once(once18)([{"role": "user", "content": "x"}], None)
    ck("18b 正常正文不重问", c18b.get("content") == "正常正文" and w18 == [None], w18)
    w18.clear()
    seq18 = [{"role": "assistant", "content": "", "thinking": "t", "tool_calls": []},
             {"role": "assistant", "content": "", "thinking": "还是空", "tool_calls": []}]
    c18c = S.wrap_chat_once(once18)([{"role": "user", "content": "x"}], None)
    ck("18c 重问仍空 → 返回原结果不崩（两次调用）", c18c.get("content") == "" and w18 == [None, False], w18)
    w18.clear()
    seq18 = [{"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "read_file", "arguments": {}}}]}]
    c18d = S.wrap_chat_once(once18)([{"role": "user", "content": "x"}], None)
    ck("18d 带工具调用的空正文（正常工具回合）不触发重问",
       bool(c18d.get("tool_calls")) and w18 == [None], w18)

    # ============================================================ 17) 静态接线（主程序 / 前端）
    main_p = os.path.join(SRC, "大肥鱼AI.py")
    src_main = open(main_p, encoding="utf-8").read() if os.path.exists(main_p) else ""
    ck("17a 主程序 import dfy_swarm", bool(re.search(r"^\s*(import dfy_swarm|import\s+[\w,\s]*\bdfy_swarm\b)", src_main, re.M)),
       "缺 import dfy_swarm")
    need_expose = ["swarm_run", "swarm_list", "swarm_status", "swarm_cancel", "swarm_pause", "swarm_resume",
                   "swarm_cancel_sub", "swarm_steer", "swarm_retry", "swarm_open"]
    src_swarm_api = open(os.path.join(SRC, "dfy_swarm_api.py"), encoding="utf-8").read()
    src_agent_api = open(os.path.join(SRC, "dfy_agent_api.py"), encoding="utf-8").read()
    src_toolask = open(os.path.join(SRC, "dfy_toolask_api.py"), encoding="utf-8").read()
    miss_doc = [n for n in need_expose if ("def %s(" % n) not in src_swarm_api]
    ck("17b 蜂群模块定义 10 个 swarm_* 函数", not miss_doc, miss_doc)
    _i0 = src_main.find("window.expose(*")
    exp_blob = src_main[_i0:_i0 + 12000] if _i0 >= 0 else ""
    miss_exp = [n for n in need_expose if not re.search(r"\b%s\b" % n, exp_blob)]
    ck("17c window.expose 注册了 10 个 swarm_* 入口", _i0 >= 0 and not miss_exp, miss_exp)
    ck("17d _agent_impls 注册了 swarm_task/swarm_ctl 并覆盖 run_python",
       '"swarm_task"' in src_agent_api and '"swarm_ctl"' in src_agent_api
       and re.search(r'"run_python"\s*:', src_agent_api) is not None, "缺 agent impls")
    ck("17e _ask_user_tool / _tool_gate_ask 支持 cancel 参数",
       all("cancel" in (re.search(r"def %s\(([^)]*)\)" % fn, src_toolask, re.S).group(1) if re.search(r"def %s\(" % fn, src_toolask) else "")
           for fn in ("_ask_user_tool", "_tool_gate_ask")), "缺 cancel 参数")
    ck("17f 蜂群模块通过 _ui_push('swarm', ...) 推事件", '"swarm"' in src_swarm_api and "__dfyOnSwarm" in src_swarm_api)
    web = os.path.join(SRC, "web")
    ts = os.path.join(web, "src", "modules", "swarm.ts")
    src_ts = open(ts, encoding="utf-8").read() if os.path.exists(ts) else ""
    src_mts = open(os.path.join(web, "src", "main.ts"), encoding="utf-8").read() \
        if os.path.exists(os.path.join(web, "src", "main.ts")) else ""
    src_html = open(os.path.join(web, "index.html"), encoding="utf-8").read() \
        if os.path.exists(os.path.join(web, "index.html")) else ""
    ck("17g 前端 swarm.ts 存在且含核心入口", len(src_ts) > 3000 and "swarmOpen" in src_ts
       and "__dfyOnSwarm" in src_ts and "swarm_run" in src_ts and "swarm_steer" in src_ts, len(src_ts))
    ck("17h main.ts import ./modules/swarm 并 guard 安装", "./modules/swarm" in src_mts and "installSwarm" in src_mts)
    ck("17i index.html 侧栏有蜂群监工按钮", "swarmOpen" in src_html and "蜂群监工" in src_html)

except Exception:
    import traceback
    traceback.print_exc()
    checks.append({"name": "probe crashed", "ok": False})

finally:
    shutil.rmtree(TMP, ignore_errors=True)

ok_n = sum(1 for c in checks if c["ok"])
bad = [c["name"] for c in checks if not c["ok"]]
print("SWARM SELFTEST %s (%d/%d)" % ("PASS" if ok_n == len(checks) and checks else "FAIL", ok_n, len(checks)))
if bad:
    print("FAILED: " + ", ".join(bad))
sys.exit(0 if ok_n == len(checks) and checks else 1)