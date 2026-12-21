# -*- coding: utf-8 -*-
"""阶段 3 统一运行时记录（dfy_runtime）集成自检。

覆盖：
  A. dfy_runtime 落盘/追加/seq/耗时、token 与费用汇总、checkpoint、artifact、finish、cost
  B. 损坏容错（meta 坏 JSON、events 坏行）、滚动保留 N 份、关闭开关
  C. 不阻塞主流程：数据目录不可写时 run_stream 照常完成、run_id 为空
  D. dfy_agent.run_stream / run 接入：meta 记 conversation_id/模型/状态，事件与 token 入库
  E. dfy_swarm 接入：旧 swarm 目录保留，同时 data/runs/<run_id> 有统一 meta/events/final 产物，
     子代理 run 带 parent_id/conversation_id
  F. 主程序与前端静态接线（conversation_id、usage_sink、chat_id 注入）

跑法： G:\\dafeiyu_v2\\venv\\Scripts\\python.exe tests\\integration\\runtime_selftest.py
所有落盘都在临时 DFY_DATA_DIR 里，不碰真实数据。
"""
import json
import os
import shutil
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
TMP = tempfile.mkdtemp(prefix="runtime_st_")
os.environ["DFY_DATA_DIR"] = TMP
os.environ["DFY_CACHE_DIR"] = os.path.join(TMP, "cache")
os.makedirs(os.environ["DFY_CACHE_DIR"], exist_ok=True)
for _k in ("DFY_RUNTIME", "DFY_RUNTIME_KEEP", "DFY_RUNTIME_PRICE_PROMPT", "DFY_RUNTIME_PRICE_COMPLETION",
           "DFY_CTX_PARALLEL", "DFY_LOOPGUARD"):
    os.environ.pop(_k, None)
sys.path.insert(0, SRC)

checks = []


def ck(name, cond, detail=None):
    checks.append({"name": name, "ok": bool(cond)})
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:340])))


try:
    import dfy_runtime as RT
    import dfy_agent as A

    # ================= A. 基础 API =================
    r1 = RT.new_run(kind="chat", title="测试会话", model="m1", conversation_id="conv-1",
                    meta={"src": "selftest"}, prefix="A")
    d1 = os.path.join(TMP, "runs", r1)
    mp1 = os.path.join(d1, "meta.json")
    ck("A1 new_run returns id and creates meta.json",
       bool(r1) and os.path.isfile(mp1), (r1, mp1))
    m1 = RT.get_run(r1) or {}
    ck("A1b meta fields complete",
       m1.get("run_id") == r1 and m1.get("kind") == "chat" and m1.get("title") == "测试会话"
       and m1.get("model") == "m1" and m1.get("conversation_id") == "conv-1"
       and m1.get("status") == "running" and (m1.get("extra") or {}).get("src") == "selftest",
       m1)

    ev0 = RT.read_events(r1)
    ck("A2 start event recorded with seq=1",
       len(ev0) == 1 and ev0[0].get("kind") == "start" and ev0[0].get("seq") == 1
       and "elapsed_ms" in ev0[0] and ev0[0].get("ts"), ev0)

    rec = RT.event(r1, "run", name="read_file", args={"path": "a" * 900}, extra={"k": list(range(100))})
    m1 = RT.get_run(r1) or {}
    ck("A3 event append increments seq/meta counters, trims long args",
       isinstance(rec, dict) and rec.get("seq") == 2 and m1.get("seq") == 2
       and m1.get("tool_calls") == 1 and len(str(rec.get("args"))) < 700, (rec, m1))

    os.environ["DFY_RUNTIME_PRICE_PROMPT"] = "1000000"
    os.environ["DFY_RUNTIME_PRICE_COMPLETION"] = "2000000"
    RT.event(r1, "request")
    RT.event(r1, "step", chars=10, tool_calls=1)
    RT.record_tokens(r1, prompt=10, completion=5)
    m1 = RT.get_run(r1) or {}
    c1 = RT.cost(r1)
    ck("A4 tokens + cost aggregate",
       (m1.get("tokens") or {}).get("prompt") == 10 and (m1.get("tokens") or {}).get("completion") == 5
       and (m1.get("tokens") or {}).get("total") == 15
       and c1.get("prompt_tokens") == 10 and c1.get("completion_tokens") == 5
       and c1.get("total_tokens") == 15 and c1.get("llm_calls") == 1
       and c1.get("tool_calls") == 1 and c1.get("steps") == 1
       and abs((c1.get("cost") or {}).get("amount", 0) - 20.0) < 1e-6, (m1.get("tokens"), c1))
    os.environ.pop("DFY_RUNTIME_PRICE_PROMPT", None)
    os.environ.pop("DFY_RUNTIME_PRICE_COMPLETION", None)

    big = [{"role": "system", "content": "s" * 10000},
           {"role": "user", "content": "看图", "images": ["data:image/png;base64," + "A" * 5000]}]
    cp = RT.save_checkpoint(r1, big, step=2, note="n1")
    cp_obj = {}
    try:
        with open(cp, "r", encoding="utf-8") as f:
            cp_obj = json.load(f)
    except Exception:
        pass
    m1 = RT.get_run(r1) or {}
    ck("A5 checkpoint saved/sanitized (images dropped, long content clipped)",
       bool(cp) and os.path.isfile(cp) and cp_obj.get("n_messages") == 2
       and len(cp_obj["messages"][0].get("content") or "") <= 8001
       and cp_obj["messages"][1].get("has_image") is True
       and "images" not in cp_obj["messages"][1]
       and m1.get("checkpoint") == "checkpoint.json"
       and any(e.get("kind") == "checkpoint" for e in RT.read_events(r1)), (cp, cp_obj))

    ap = RT.artifact(r1, "../../evil.txt", "hello 世界")
    m1 = RT.get_run(r1) or {}
    arts = m1.get("artifacts") or []
    ck("A6 artifact stays in artifacts/ and indexed in meta",
       bool(ap) and os.path.isfile(ap) and os.path.basename(ap) == "evil.txt"
       and os.path.dirname(ap) == os.path.join(d1, "artifacts")
       and len(arts) == 1 and arts[0].get("name") == "evil.txt" and arts[0].get("size", 0) > 0
       and any(e.get("kind") == "artifact" for e in RT.read_events(r1)), (ap, arts))
    ck("A6b artifact filename traversal rejected", ap.endswith(os.path.join("artifacts", "evil.txt")), ap)

    fin = RT.finish(r1, status="done", answer="完成了", steps=[{"name": "read_file", "ok": True, "ms": 7, "ask": "auto"}])
    m1 = RT.get_run(r1) or {}
    ev1 = RT.read_events(r1)
    ck("A7 finish updates meta status/ended_at and appends done event",
       isinstance(fin, dict) and m1.get("status") == "done" and m1.get("ended_at", 0) > 0
       and ev1 and ev1[-1].get("kind") == "done" and (ev1[-1].get("status") == "done"), (m1, ev1[-1:]))
    ck("A7b list_runs returns newest run with cost intact",
       any(x.get("run_id") == r1 for x in RT.list_runs(10, kind="chat"))
       and RT.cost(r1).get("status") == "done" and RT.cost("no-such-run").get("total_tokens") == 0)
    ck("A7c invalid run_id / event on missing run never raises",
       RT.event("../../evil", "x") is None and RT.event("missing-id", "x") is None
       and RT.get_run("../../evil") is None and RT.cost("../../evil").get("total_tokens") == 0)

    # ================= B. 损坏容错 / 滚动 / 开关 =================
    r_bad = RT.new_run(kind="test", title="corrupt")
    dbad = os.path.join(TMP, "runs", r_bad)
    with open(os.path.join(dbad, "meta.json"), "w", encoding="utf-8") as f:
        f.write("{not valid json")
    got_bad = RT.get_run(r_bad)
    ck("B1 corrupt meta tolerated (get_run no throw)",
       isinstance(got_bad, dict) and got_bad.get("run_id") == r_bad, got_bad)
    ev_after = RT.event(r_bad, "note", x=1)
    ev_file = os.path.join(dbad, "events.jsonl")
    with open(ev_file, "a", encoding="utf-8") as f:
        f.write("this is not json\n{broken\n")
    evs = RT.read_events(r_bad)
    m_bad = RT.get_run(r_bad) or {}
    ck("B2 event after corrupt meta works; bad JSONL lines skipped",
       isinstance(ev_after, dict) and len(evs) >= 2 and all(isinstance(x, dict) for x in evs)
       and any(x.get("kind") == "note" for x in evs) and m_bad.get("seq", 0) >= 2, evs)
    try:
        with open(os.path.join(dbad, "meta.json"), "r", encoding="utf-8") as f:
            json.load(f)
        meta_valid = True
    except Exception:
        meta_valid = False
    ck("B2b meta repaired into valid JSON after event", meta_valid)
    ck("B2c cost on corrupt meta falls back to events",
       RT.cost(r_bad).get("total_tokens") == 0
       and RT.cost(r_bad).get("status") in ("unknown", "done", "running", "missing"))

    ret_dir = os.path.join(TMP, "retention")
    os.environ["DFY_DATA_DIR"] = ret_dir
    os.environ["DFY_RUNTIME_KEEP"] = "5"
    made = []
    for i in range(8):
        rid = RT.new_run(kind="roll", title="k%d" % i)
        made.append(rid)
        time.sleep(0.012)
    root_ret = os.path.join(ret_dir, "runs")
    remain = sorted([x for x in os.listdir(root_ret) if os.path.isdir(os.path.join(root_ret, x))])
    ck("B3 retention keeps newest N=5 runs",
       len(remain) == 5 and made[-1] in remain and made[0] not in remain and made[1] not in remain, (remain, made))
    os.environ["DFY_DATA_DIR"] = TMP
    os.environ.pop("DFY_RUNTIME_KEEP", None)

    before_n = len([x for x in os.listdir(os.path.join(TMP, "runs")) if os.path.isdir(os.path.join(TMP, "runs", x))])
    os.environ["DFY_RUNTIME"] = "0"
    r_off = RT.new_run(kind="chat", title="off")
    e_off = RT.event(r1, "note2")
    after_n = len([x for x in os.listdir(os.path.join(TMP, "runs")) if os.path.isdir(os.path.join(TMP, "runs", x))])
    ck("B4 DFY_RUNTIME=0 disables new_run/event", r_off == "" and e_off is None and before_n == after_n)
    os.environ.pop("DFY_RUNTIME", None)

    # ================= C. 落盘失败不阻塞主流程 =================
    blocker = os.path.join(TMP, "blockfile")
    with open(blocker, "w", encoding="utf-8") as f:
        f.write("x")
    os.environ["DFY_DATA_DIR"] = blocker
    r_block = RT.new_run(kind="chat", title="blocked")

    def _chat_ok(msgs, tools, on_delta):
        on_delta("ok")
        return {"role": "assistant", "content": "ok"}

    rb = A.run_stream([{"role": "user", "content": "hi"}], _chat_ok, tools=[], impls={},
                      max_steps=1, run_kind="chat", conversation_id="c-block")
    ck("C1 data dir unwritable: new_run returns '' and run_stream still completes",
       r_block == "" and rb.get("stopped") == "done" and rb.get("answer") == "ok"
       and rb.get("run_id") == "", (r_block, rb))
    os.environ["DFY_DATA_DIR"] = TMP

    # ================= D. dfy_agent 接入 =================
    usage = []
    calls = {"n": 0}

    def _chat_tool(msgs, tools, on_delta):
        calls["n"] += 1
        usage.append({"prompt_eval_count": 12, "eval_count": 3, "prompt_cache_count": 1})
        if calls["n"] == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "read_file", "arguments": json.dumps({"path": "README.md"})}}]}
        on_delta("完成")
        return {"role": "assistant", "content": "完成"}

    r_ag = A.run_stream([{"role": "user", "content": "读一下 README"}], _chat_tool,
                        impls={"read_file": lambda a: "fake-content"}, max_steps=2,
                        run_kind="chat", run_title="读 README", model="fake-model",
                        conversation_id="conv-xyz", usage_sink=usage)
    rid_ag = r_ag.get("run_id") or ""
    mag = RT.get_run(rid_ag) or {}
    cag = RT.cost(rid_ag)
    evag = RT.read_events(rid_ag)
    kinds = [e.get("kind") for e in evag]
    ck("D1 run_stream creates runtime run and returns run_id",
       bool(rid_ag) and os.path.isfile(os.path.join(TMP, "runs", rid_ag, "meta.json")), (rid_ag, r_ag))
    ck("D2 meta records kind/model/conversation_id/status",
       mag.get("kind") == "chat" and mag.get("model") == "fake-model"
       and mag.get("conversation_id") == "conv-xyz" and mag.get("status") == "done", mag)
    ck("D3 stream usage sink tokens accumulated across 2 calls (24/6/30)",
       cag.get("prompt_tokens") == 24 and cag.get("completion_tokens") == 6
       and cag.get("total_tokens") == 30 and cag.get("llm_calls") == 2
       and cag.get("tool_calls") == 1 and cag.get("steps") == 2, (cag, usage))
    ck("D4 events include request/step/run/result/checkpoint/done",
       all(k in kinds for k in ("start", "request", "step", "run", "result", "checkpoint", "done")), kinds)
    ck("D5 checkpoint file written for agent run",
       os.path.isfile(os.path.join(TMP, "runs", rid_ag, "checkpoint.json"))
       and (mag.get("checkpoint") == "checkpoint.json"), mag.get("checkpoint"))

    def _chat_once(msgs, tools):
        return {"role": "assistant", "content": "好",
                "usage": {"prompt_tokens": 5, "completion_tokens": 2}}

    r_ag2 = A.run([{"role": "user", "content": "打个招呼"}], _chat_once, impls={}, max_steps=1,
                  run_kind="agent", model="m2", conversation_id="conv-2")
    mag2 = RT.get_run(r_ag2.get("run_id") or "") or {}
    cag2 = RT.cost(r_ag2.get("run_id") or "")
    ck("D6 non-stream run reports usage tokens and conversation_id",
       mag2.get("conversation_id") == "conv-2" and mag2.get("status") == "done"
       and cag2.get("prompt_tokens") == 5 and cag2.get("completion_tokens") == 2
       and cag2.get("total_tokens") == 7, (mag2, cag2))

    # ================= E. dfy_swarm 接入 =================
    import dfy_swarm as S

    def fake_swarm_chat(msgs, tools=None):
        sys_txt = str((msgs[0] or {}).get("content") or "") if msgs else ""
        if "【蜂群规划器】" in sys_txt:
            return {"role": "assistant", "content": '```json\n{"subtasks":[{"id":"t1","title":"查A",'
                                                    '"goal":"读A","tools":[],"depends_on":[]}]}\n```'}
        if "【蜂群子代理】" in sys_txt:
            return {"role": "assistant", "content": "子代理结论：完成"}
        return {"role": "assistant", "content": "完成"}

    sw = S.Swarm("运行时接入测试", fake_swarm_chat, impls={}, schemas=[],
                 opts={"audit_on": False, "synthesis_on": False, "worker_timeout": 10,
                       "run_timeout": 30, "tool_budget": 10})
    sw.run()
    msw = RT.get_run(sw.run_id) or {}
    evsw = RT.read_events(sw.run_id)
    sw_kinds = [e.get("kind") for e in evsw]
    legacy_manifest = os.path.join(sw.run_dir, "manifest.json")
    ck("E1 swarm keeps legacy dir/manifest and index compatible",
       os.path.isfile(legacy_manifest) and sw.status == "done"
       and any(x.get("run_id") == sw.run_id for x in S.list_runs(10)), (sw.status, legacy_manifest))
    ck("E2 swarm has unified runtime meta same run_id",
       sw.runtime_id == sw.run_id and msw.get("kind") == "swarm" and msw.get("status") == "done"
       and (msw.get("extra") or {}).get("legacy_dir") == sw.run_dir, msw)
    ck("E3 swarm timeline events mirrored into runtime events + final artifact",
       all(k in sw_kinds for k in ("start", "status", "wave", "done"))
       and os.path.isfile(os.path.join(TMP, "runs", sw.run_id, "artifacts", "final.md")), sw_kinds)
    kids = [x for x in RT.list_runs(30, kind="swarm_worker") if x.get("parent_id") == sw.run_id]
    ck("E4 swarm worker child run carries parent_id/conversation_id and is done",
       len(kids) >= 1 and kids[0].get("conversation_id") == sw.run_id
       and kids[0].get("status") == "done", kids[:2])

    # ================= F. 静态接线 =================
    with open(os.path.join(SRC, "大肥鱼AI.py"), "r", encoding="utf-8") as f:
        main_src = f.read()
    with open(os.path.join(SRC, "web", "public", "legacy-app.js"), "r", encoding="utf-8") as f:
        js_src = f.read()
    with open(os.path.join(SRC, "dfy_swarm.py"), "r", encoding="utf-8") as f:
        swarm_src = f.read()
    with open(os.path.join(SRC, "dfy_agent_api.py"), "r", encoding="utf-8") as f:
        agent_api_src = f.read()
    wired_src = main_src + "\n" + agent_api_src
    ck("F1 main agent_send wires runtime conversation_id/usage_sink/run_kind=chat",
       'run_kind="chat"' in wired_src and "conversation_id=_cid" in wired_src
       and "usage_sink=_agent_usage" in wired_src and 'o.pop("chat_id"' in wired_src
       and "_agent_usage.append(dict(m))" in wired_src, "main wiring")
    ck("F2 legacy-app.js passes current chat id in opts.chat_id",
       "_agArgs.opts.chat_id=String(_cid)" in js_src and "window.pywebview.api.agent_send(_agArgs.messages" in js_src)
    ck("F3 swarm wires parent_id and child run_kind",
       'run_kind="swarm_worker"' in swarm_src and 'run_kind="swarm_audit"' in swarm_src
       and "parent_id=self.runtime_id or self.run_id" in swarm_src)

except Exception as e:
    import traceback
    traceback.print_exc()
    checks.append({"name": "selftest crashed: %s: %s" % (type(e).__name__, e), "ok": False})
    print("FAIL selftest crashed: %s: %s" % (type(e).__name__, e))

try:
    shutil.rmtree(TMP, ignore_errors=True)
except Exception:
    pass
ok = bool(checks) and all(x.get("ok") for x in checks)
print("SELFTEST %s (%d/%d)" % ("PASS" if ok else "FAIL", sum(1 for x in checks if x.get("ok")), len(checks)))
sys.exit(0 if ok else 1)