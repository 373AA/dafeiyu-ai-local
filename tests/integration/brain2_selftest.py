# -*- coding: utf-8 -*-
"""类脑二期探针：ACE 经验手册 + 记忆质量指标（进程外，临时 DFY_DATA_DIR，不碰真实数据）。

跑法： G:\dafeiyu_v2\venv\Scripts\python.exe tests\integration\brain2_selftest.py
"""
import ast
import json
import os
import shutil
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
TMP = tempfile.mkdtemp(prefix="brain2_st_")
os.environ["DFY_DATA_DIR"] = TMP
os.environ["DFY_CACHE_DIR"] = os.path.join(TMP, "cache")
os.makedirs(os.path.join(TMP, "cache"), exist_ok=True)
sys.path.insert(0, SRC)

checks = []


def ck(name, cond, detail=None):
    checks.append({"name": name, "ok": bool(cond)})
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:300])))


try:
    import dfy_playbook as PB
    import dfy_consolidate as C

    now = time.time()
    # ---------- 造数据 ----------
    os.makedirs(os.path.join(TMP, "dshwork"), exist_ok=True)
    sess = [
        {"ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 7200)), "task": "把小说做成角色卡", "answer": "已完成 10 张卡", "error": "", "ms": 97000},
        {"ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 3600)), "task": "用脚本批量改 Excel 列名", "answer": "先备份原文件再写脚本\n- 要点1", "error": "", "ms": 300000},
        {"ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 1800)), "task": "清理旧缓存目录", "answer": "删了", "error": "路径不存在 FileNotFoundError", "ms": 12000},
    ]
    with open(os.path.join(TMP, "dshwork", "sessions.jsonl"), "w", encoding="utf-8") as f:
        for r in sess:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    json.dump([{"id": "t1", "title": "测试", "msgs": [
        {"role": "user", "content": "我习惯晚上写代码，白天太吵了", "ts": str(int((now - 3600) * 1000))},
        {"role": "user", "content": "我希望以后回答都先给结论再说理由", "ts": str(int((now - 2000) * 1000))},
    ]}], open(os.path.join(TMP, "chats.json"), "w", encoding="utf-8"), ensure_ascii=False)
    old = int((now - 50 * 86400) * 1000)
    mid = int((now - 5 * 86400) * 1000)
    mem = {"user": "测试", "facts": [], "items": [
        {"id": "m1", "text": "用户喜欢喝美式咖啡", "kind": "pref", "scope": "global", "ts": old, "pin": False, "src": "manual"},
        {"id": "m2", "text": "用户不喜欢喝美式咖啡", "kind": "pref", "scope": "global", "ts": mid, "pin": False, "src": "manual"},
        {"id": "m3", "text": "用户正在做 Revit 二次开发", "kind": "fact", "scope": "global", "ts": old, "pin": False, "src": "manual"},
        {"id": "m4", "text": "用户电脑内存 64GB", "kind": "fact", "scope": "global", "ts": mid, "pin": False, "src": "manual"},
        {"id": "m5", "text": "用户电脑内存 32GB", "kind": "fact", "scope": "global", "ts": mid, "pin": False, "src": "manual"},
        {"id": "m6", "text": "用户要求用中文回答", "kind": "pref", "scope": "global", "ts": old, "pin": True, "src": "manual"},
        {"id": "m7", "text": "用户住在广州天河", "kind": "profile", "scope": "global", "ts": old, "pin": False, "src": "manual"},
    ]}
    mem_path = os.path.join(TMP, "memory.json")
    json.dump(mem, open(mem_path, "w", encoding="utf-8"), ensure_ascii=False)

    # ---------- 1) 巩固 run：playbook 候选 + quality ----------
    r = C.run(reason="probe", force=True, use_model=False)
    pbs = r.get("playbook") or []
    ck("1 playbook candidates from dshwork sessions (rule fallback)",
       len(pbs) == 2 and any("踩坑" in x["title"] for x in pbs) and any("流程" in x["title"] for x in pbs)
       and all(x["cid"].startswith("p") and x["action"] == "playbook" and x["status"] == "pending" for x in pbs), pbs)
    ck("2 cursor advanced in playbook.json", abs(PB.load()["cursor"] - PB._sess_ts(sess[2])) < 2, PB.load()["cursor"])
    q = r.get("quality") or {}
    ck("3 quality: items/pinned/age buckets",
       q.get("n_items") == 7 and q.get("pinned") == 1 and sum((q.get("age_buckets") or {}).values()) == 7 and q.get("avg_age_days", 0) > 0, q)
    ck("4 quality: stale_ratio counts old unpinned fact/topic",
       abs(q.get("stale_ratio", -1) - round(1 / 3.0, 3)) < 1e-6, q.get("stale_ratio"))
    ck("5 quality: contradiction candidates (negation + numbers)",
       len(q.get("contradiction_candidates") or []) >= 2
       and any(x["reason"] == "negation" for x in q["contradiction_candidates"])
       and any(x["reason"] == "numbers" for x in q["contradiction_candidates"]), q.get("contradiction_candidates"))
    # 召回回写 → recalled_30d_ratio 上升，stale 减少
    C.note_recall(["m3"], now=now)
    q2 = C._quality(C._load_items(), now, C.cfg())
    ck("6 quality: note_recall raises recall ratio and clears that stale",
       q2["recalled_30d_ratio"] > q["recalled_30d_ratio"] and q2["stale_ratio"] < q["stale_ratio"], (q["recalled_30d_ratio"], q2["recalled_30d_ratio"], q["stale_ratio"], q2["stale_ratio"]))
    # 状态里透出 quality / playbook 计数
    stt = C.status()
    ck("7 consolidate status exposes quality + playbook pending",
       stt["pending"].get("playbook") == 2 and (stt.get("quality") or {}).get("n_items") == 7, stt.get("pending"))
    # 第二轮：没有新会话 & cursor 已前进 → 不再产出 playbook 候选
    st = C.state(); st["last_run_ts"] = 0; C._save_state(st)
    r2 = C.run(reason="probe2", force=True, use_model=False)
    ck("8 second run: no new sessions → no playbook candidates", r2["stats"]["pb_sessions"] == 0 and len(r2.get("playbook") or []) == 0, r2["stats"])
    # pending.json 文件里也带
    pdoc = json.load(open(os.path.join(TMP, "consolidate", "pending.json"), encoding="utf-8"))
    ck("9 pending.json carries quality & playbook keys", "quality" in pdoc and "playbook" in pdoc)
    # 用第一轮的候选恢复 pending（供后面 accept 用）
    C._write_json(C._pending_path(), {"run_id": r["run_id"], "ts": now, "reason": "probe", "candidates": r["candidates"],
                                      "forget": r["forget"], "playbook": r["playbook"], "quality": q})

    # ---------- 2) 真 dfy_brain_api.py 包装源码（ast 抽出）跑 accept(playbook)/列表/退役/反馈 ----------
    api_src = open(os.path.join(SRC, "dfy_brain_api.py"), "r", encoding="utf-8").read()
    tree = ast.parse(api_src)
    want = {"consolidate_status", "consolidate_run", "consolidate_pending", "consolidate_accept",
            "consolidate_reject", "consolidate_set", "playbook_list", "playbook_add",
            "playbook_retire", "playbook_feedback"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in want]
    ck("10 wrappers present in brain api module", {n.name for n in nodes} == want)
    mod = ast.Module(body=nodes, type_ignores=[])
    ns = {"_consol": C, "_playbook": PB, "json": json, "os": os, "time": time,
          "load_memory": lambda: json.load(open(mem_path, encoding="utf-8")),
          "memory_add": lambda *a, **k: {"ok": True}, "memory_delete": lambda *a, **k: {"ok": True}}
    exec(compile(mod, "<大肥鱼AI.py wrappers>", "exec"), ns)
    pend = ns["consolidate_pending"]()
    ck("11 consolidate_pending returns playbook + quality", len(pend["playbook"]) == 2 and pend["quality"].get("n_items") == 7)
    p0 = pend["playbook"][0]
    acc = ns["consolidate_accept"](p0["cid"])
    pl = ns["playbook_list"]("")
    ck("12 consolidate_accept(playbook) writes playbook.json & marks accepted",
       acc.get("ok") is True and len(pl["items"]) == 1 and pl["items"][0]["title"] == p0["title"]
       and (C.get_candidate(p0["cid"]) or {}).get("status") == "accepted", acc)
    rej = ns["consolidate_reject"](pend["playbook"][1]["cid"])
    ck("13 reject playbook candidate", rej.get("ok") is True and len(ns["playbook_list"]("")["items"]) == 1, rej)
    ad = ns["playbook_add"]("手动经验", "先看日志再动手", "排障")
    ck("14 playbook_add via wrapper", ad.get("ok") is True and len(ns["playbook_list"]("active")["items"]) == 2, ad)
    pid = ad["entry"]["id"]
    fb = ns["playbook_feedback"](pid, True)
    ck("15 playbook_feedback ok", fb.get("ok") is True and fb["entry"]["ok"] == 1 and fb["entry"]["uses"] == 1, fb)
    rt = ns["playbook_retire"](pid)
    ck("16 playbook_retire ok", rt.get("ok") is True and len(ns["playbook_list"]("active")["items"]) == 1, rt)

    # ---------- 3) DSH 工作内核规则注入 ----------
    txt = PB.render_for_rules()
    ck("17 render_for_rules has header + active entry", "经验手册" in txt and p0["title"] in txt and "手动经验" not in txt, txt[:200])
    try:
        import dfy_dshsdk as SDK
        y = SDK._rules_yaml(None)
        ck("18 dshsdk _rules_yaml embeds playbook section into personaSuffix",
           "personaSuffix" in y and "经验手册" in y and p0["title"] in y, y[-400:])
        sig1 = SDK._sig_of(SDK._target())[-2] if True else None
        PB.add("新条目触发指纹变化", "测试", "在 playbook 变更后 rules_sig 应改变")
        sig2 = SDK._sig_of(SDK._target())[-2]
        ck("19 rules_sig changes when playbook changes (auto re-patch)", bool(sig1) and sig1 != sig2, (sig1, sig2))
    except Exception as e:
        ck("18 dshsdk _rules_yaml embeds playbook section into personaSuffix", False, repr(e))
        ck("19 rules_sig changes when playbook changes (auto re-patch)", False, "skipped")

    # ---------- 4) 静态接线 ----------
    main_src = open(os.path.join(SRC, "大肥鱼AI.py"), "r", encoding="utf-8").read()
    ck("20 expose list contains playbook APIs",
       all(k in main_src.rsplit("window.expose", 1)[1][:15000] for k in ("playbook_list", "playbook_add", "playbook_retire", "playbook_feedback")))
    sdk_src = open(os.path.join(SRC, "dfy_dshsdk.py"), "r", encoding="utf-8").read()
    ck("21 dshsdk imports dfy_playbook in _rules_yaml", "import dfy_playbook as _pb_mod" in sdk_src and "render_for_rules()" in sdk_src)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

bad = [c for c in checks if not c["ok"]]
print("\nTOTAL %d  PASS %d  FAIL %d" % (len(checks), len(checks) - len(bad), len(bad)))
sys.exit(0 if not bad else 1)