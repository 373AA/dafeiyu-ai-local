# -*- coding: utf-8 -*-
"""类脑三期探针：汤普森采样显著性 + 记忆召回时间衰减 + 自适应推理预算（进程外，临时 DFY_DATA_DIR）。

跑法： G:\dafeiyu_v2\venv\Scripts\python.exe tests\integration\brain3_selftest.py
"""
import ast
import json
import os
import shutil
import sys
import tempfile
import time
import types

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
TMP = tempfile.mkdtemp(prefix="brain3_st_")
os.environ["DFY_DATA_DIR"] = TMP
os.environ["DFY_CACHE_DIR"] = os.path.join(TMP, "cache")
os.makedirs(os.path.join(TMP, "cache"), exist_ok=True)
sys.path.insert(0, SRC)

checks = []


def ck(name, cond, detail=None):
    checks.append({"name": name, "ok": bool(cond)})
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:320])))


try:
    import dfy_budget as B
    import dfy_consolidate as C
    import dfy_salience as S

    now = time.time()

    # ================= ① 汤普森采样（dfy_salience） =================
    S.set_config({"quiet": [0, 0], "bandit": True, "bandit_prior": 2.0,
                  "bandit_halflife_days": 14, "bandit_floor": 0.6, "bandit_ceil": 1.4})
    c = S.cfg()
    ck("1 bandit config defaults parsed", c["bandit"] is True and c["bandit_prior"] == 2.0
       and c["bandit_floor"] == 0.6 and c["bandit_ceil"] == 1.4, c)
    smp = [S._bandit_sample({}, c, now) for _ in range(600)]
    ck("2 prior sample in [floor,ceil] & mean~1", all(0.6 <= x <= 1.4 for x in smp) and abs(sum(smp) / len(smp) - 1.0) < 0.05,
       round(sum(smp) / len(smp), 4))
    ck("3 bandit off -> boost exactly 1.0", S._bandit_sample({"bw": 40, "bl": 0}, dict(c, bandit=False), now) == 1.0)
    a2, b2 = S._bandit_params({"bw": 20.0, "bl": 0.0, "bat": now - 14 * 86400}, c, now)
    ck("4 halflife decay: 20 wins -> 10 after 14d", abs((a2 - 2.0) - 10.0) < 0.02 and abs(b2 - 2.0) < 1e-6, (a2, b2))
    stt = S._empty_state()
    S._bandit_update(stt, "assoc", True, c, now)
    S._bandit_update(stt, "mutter", False, c, now)
    ck("5 update win/loss fields", stt["sources"]["assoc"]["bw"] == 1.0 and stt["sources"]["assoc"]["bl"] == 0.0
       and stt["sources"]["mutter"]["bl"] == 1.0 and stt["sources"]["mutter"]["bw"] == 0.0, stt["sources"])
    # 真实并发仲裁：assoc(0.8) 胜 mutter(0.3)，胜者 bw+1、败者 bl+1、log 记 boost
    S.reset()
    res = {}

    def _a():
        p = S.propose("mutter", urgency=0.30, kind="mutter")
        res["low"] = S.claim(p["id"])

    def _b():
        time.sleep(0.3)
        p = S.propose("assoc", urgency=0.80, kind="assoc")
        res["high"] = S.claim(p["id"])

    import threading
    ta = threading.Thread(target=_a); tb = threading.Thread(target=_b)
    ta.start(); tb.start(); ta.join(); tb.join()
    stt = S.status()
    ss = stt.get("sources") or {}
    ck("6 competition updates winner bw+1 / loser bl+1",
       res["high"].get("accepted") is True and res["low"].get("accepted") is False
       and (ss.get("assoc") or {}).get("bw") == 1.0 and (ss.get("mutter") or {}).get("bl") == 1.0, ss)
    ck("7 log entries carry boost", any("boost" in e for e in (stt.get("log") or [])))
    ck("8 status exposes bandit + stats", stt.get("bandit", {}).get("enabled") is True
       and abs(stt["bandit_stats"]["assoc"]["mean"] - 0.6) < 1e-6, stt.get("bandit_stats"))
    S.reset()
    p = S.propose("mutter", urgency=0.4, kind="mutter")
    r = S.claim(p["id"], wait=0.05)
    mst = (S.status().get("sources") or {}).get("mutter") or {}
    ck("9 single candidate no bandit bookkeeping", r.get("accepted") is True and "bw" not in mst and "bl" not in mst, mst)
    # base=0 时永不胜出（保底）
    S.reset()
    p = S.propose("mutter", urgency=0.1)
    S.claim(p["id"], wait=0.05)
    ck("10 reset clears bandit sources", (S.status().get("sources") or {}).get("mutter", {}).get("bw") is None)

    # ================= ② 时间衰减（dfy_consolidate + memory_search） =================
    old_ts = int((now - 200 * 86400) * 1000)
    fresh_ts = int((now - 1 * 86400) * 1000)
    mem = {"user": "测试", "items": [
        {"id": "fresh", "text": "用户喜欢喝美式咖啡", "kind": "fact", "scope": "global", "ts": fresh_ts, "pin": False},
        {"id": "old", "text": "用户喜欢喝美式咖啡", "kind": "fact", "scope": "global", "ts": old_ts, "pin": False},
        {"id": "oldpin", "text": "用户要求用中文回答", "kind": "pref", "scope": "global", "ts": old_ts, "pin": True},
        {"id": "oldrec", "text": "用户以前住在天河", "kind": "fact", "scope": "global", "ts": old_ts, "pin": False},
        {"id": "note", "text": "用户正在做 Revit 二次开发", "kind": "topic", "scope": "global", "ts": old_ts, "pin": False},
    ]}
    mem_path = os.path.join(TMP, "memory.json")
    json.dump(mem, open(mem_path, "w", encoding="utf-8"), ensure_ascii=False)
    C.note_recall(["oldrec"], now=now - 2 * 86400)
    ws = C.recency_weights(mem["items"], now=now)
    ck("11 fresh ~1.0", ws["fresh"] > 0.98, ws)
    ck("12 old decays toward floor", 0.55 < ws["old"] < 0.7, ws["old"])
    ck("13 pinned immune", ws["oldpin"] == 1.0)
    ck("14 recalled recently resets clock", ws["oldrec"] > 0.97, ws["oldrec"])
    C.set_config({"recency_on": False})
    ck("15 recency_on=false -> all 1.0", all(v == 1.0 for v in C.recency_weights(mem["items"], now=now).values()))
    C.set_config({"recency_on": True, "recency_halflife_days": 10, "recency_floor": 0.7})
    w10 = C.recency_weight(mem["items"][1], now=now)
    ck("16 config halflife/floor override", 0.7 <= w10 < 0.70001, w10)
    C.set_config({"recency_on": True, "recency_halflife_days": 30, "recency_floor": 0.55})
    stt_c = C.status()
    ck("17 consolidate config/status has recency keys", stt_c["config"]["recency_on"] is True
       and stt_c["config"]["recency_halflife_days"] == 30 and stt_c["config"]["recency_floor"] == 0.55)

    # memory_search 已按阶段 2b 拆到 dfy_memory_api.py：从真模块用 ast 抽出函数，注入假依赖跑
    main_src = open(os.path.join(SRC, "dfy_memory_api.py"), "r", encoding="utf-8").read()
    tree = ast.parse(main_src)
    fn = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "memory_search"]
    ck("18 memory_search exists in memory module", len(fn) == 1)
    ns = {
        "time": time, "json": json,
        "load_memory": lambda: json.load(open(mem_path, encoding="utf-8")),
        "memory_rank": lambda q, top=60: {"ok": True, "items": [{"id": it["id"], "score": 0.8} for it in mem["items"]]},
        "_mem_sim": lambda q, t: 0.5,
        "_consol": C,
        "_mem_date": lambda it: "",   # 2026-12-22 memory_search 新增日期字段依赖；本探针不测日期
    }
    exec(compile(ast.Module(body=fn, type_ignores=[]), "<大肥鱼AI.memory_search>", "exec"), ns)
    ms = ns["memory_search"]
    out = ms("咖啡", top=10)
    items = out.get("items") or []
    order = [x["id"] for x in items]
    by = {x["id"]: x for x in items}
    ck("19 memory_search ok & weighted sort (fresh before old)",
       out.get("ok") is True and order.index("fresh") < order.index("old") and by["fresh"]["score"] > by["old"]["score"], order)
    # 类脑四期：memory_search 改 RRF 融合（向量序+字面序），base 归一化：两路第一=1.05(rank0)、rank1=1.0、rank2=0.9545
    # 探针里所有条目向量 0.8 且字面 0.5（两路同序 fresh,old,oldpin,oldrec,note）→ old 在 rank1 → base=1.0，oldpin rank2 → 0.9545
    ck("20 old item score = base * recency_w (RRF base rank1 = 1.0)", abs(by["old"]["score"] - round(1.0 * ws["old"], 3)) < 0.002
       and by["old"]["recency_w"] == ws["old"], by.get("old"))
    ck("21 pinned score un-decayed (RRF base rank2 = 0.9545)", abs(by["oldpin"]["score"] - 0.9545) < 0.002 and by["oldpin"]["recency_w"] == 1.0, by.get("oldpin"))
    ck("22 recalled old item not penalized", by["oldrec"]["recency_w"] > 0.97)
    rec_tracked = C._recall().get("last") or {}
    ck("23 memory_search writes note_recall", all(x["id"] in rec_tracked for x in items))
    ck("24 source wired with recency_weights", "recency_weights" in ast.get_source_segment(main_src, fn[0]))

    # ================= ③ 自适应推理预算（dfy_budget + 11437 _patch） =================
    def est(t, tools=None, levels=None):
        return B.estimate([{"role": "user", "content": t}], tools=tools, levels=levels)

    r = est("你好")
    ck("25 greeting -> low/512", r["level"] == "low" and r["budget_tokens"] == 512, r)
    r = est("帮我把这段 Python 代码重构一下，顺便排查报错")
    ck("26 complex code -> high/6144", r["level"] == "high" and r["budget_tokens"] == 6144 and r["hits"] >= 2, r)
    r = est("今天天气不错，我打算下午去公园散步，顺便买点水果回来，晚上简单做顿饭吃，你觉得怎么样")
    ck("27 plain long -> medium/2048", r["level"] == "medium" and r["budget_tokens"] == 2048, r)
    ck("28 tools short unclear -> medium", est("看看这个", tools=[{}])["level"] == "medium")
    ck("29 ack with tools -> low", est("继续", tools=[{}])["level"] == "low")
    ck("30 levels override honored", est("你好", levels={"low": 300})["budget_tokens"] == 300)

    import dfy_sampling_proxy as SP
    SP._cfg_path = lambda: os.path.join(TMP, "sampling.json")   # 只剩临时目录里的配置
    sa = SP.save_all({"work": 0.4, "top_p": 0.85})
    ck("31 save_all writes adaptive defaults", sa["ok"] is True and sa["cfg"]["adaptive_budget"] is True
       and sa["cfg"]["budget_low"] == 512 and sa["cfg"]["budget_high"] == 6144, sa.get("cfg"))
    cfg_on_disk = json.load(open(os.path.join(TMP, "sampling.json"), encoding="utf-8"))
    ck("32 sampling.json carries adaptive keys", cfg_on_disk.get("adaptive_budget") is True and cfg_on_disk.get("budget_medium") == 2048)

    class _FakeHandler:
        path = "/v1/chat/completions"

    def patch(body):
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        out = SP._Handler._patch(_FakeHandler(), raw)
        return json.loads(out.decode("utf-8"))

    d = patch({"model": "qwen4-speed", "messages": [{"role": "user", "content": "你好"}]})
    ck("33 proxy patch: greeting gets low effort + budget",
       d.get("reasoning_effort") == "low" and d.get("reasoning_budget_tokens") == 512
       and d.get("temperature") == 0.4 and d.get("top_p") == 0.85, d)
    d = patch({"model": "qwen4-speed", "messages": [{"role": "user", "content": "请分析一下这个方案的架构和优化点"}]})
    ck("34 proxy patch: complex gets high", d.get("reasoning_effort") == "high" and d.get("reasoning_budget_tokens") == 6144, d)
    d = patch({"model": "qwen4-speed", "messages": [{"role": "user", "content": "你好"}], "reasoning_effort": "medium"})
    ck("35 explicit reasoning_effort not overwritten",
       d.get("reasoning_effort") == "medium" and "reasoning_budget_tokens" not in d, d)
    d = patch({"model": "qwen4-speed", "messages": [{"role": "user", "content": "你好"}], "chat_template_kwargs": {"reasoning_effort": "high"}})
    ck("36 explicit chat_template_kwargs effort respected",
       "reasoning_effort" not in d and d.get("chat_template_kwargs", {}).get("reasoning_effort") == "high", d)
    SP.save_all({"adaptive_budget": False})
    d = patch({"model": "qwen4-speed", "messages": [{"role": "user", "content": "你好"}]})
    ck("37 adaptive_budget=false -> no injection", "reasoning_effort" not in d and "reasoning_budget_tokens" not in d, d)
    SP.save_all({"adaptive_budget": True})
    d = patch({"model": "qwen4-speed", "messages": [{"role": "user", "content": "你好"}]})
    ck("38 adaptive_budget=true again injects", d.get("reasoning_effort") == "low", d)
    slog = os.path.join(TMP, "cache", "sampling.log")
    ck("39 sampling.log records budget level", os.path.exists(slog) and '"budget": "low"' in open(slog, encoding="utf-8").read())
    SP.save_all({"work": 0.5})
    ck("40 save_all temperature keeps adaptive keys",
       (SP.load_all().get("adaptive_budget") is True) and SP.load_all().get("work") == 0.5)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

bad = [c for c in checks if not c["ok"]]
print("\nTOTAL %d  PASS %d  FAIL %d" % (len(checks), len(checks) - len(bad), len(bad)))
sys.exit(0 if not bad else 1)