# -*- coding: utf-8 -*-
"""类脑四期探针：P0 剩余 + P1 收尾（进程外，临时 DFY_DATA_DIR）。

跑法： G:\dafeiyu_v2\venv\Scripts\python.exe tests\integration\brain4_selftest.py
"""
import json
import os
import shutil
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
_V2 = os.path.dirname(os.path.dirname(REPO))
PROXY = os.path.join(_V2, "proxy", "cloud_proxy.py")
if not os.path.exists(PROXY):
    PROXY = os.path.join(SRC, "cloud_proxy.py")
TMP = tempfile.mkdtemp(prefix="brain4_st_")
os.environ["DFY_DATA_DIR"] = TMP
os.environ["DFY_CACHE_DIR"] = os.path.join(TMP, "cache")
os.makedirs(os.path.join(TMP, "cache"), exist_ok=True)
sys.path.insert(0, SRC)

checks = []


def ck(name, cond, detail=None):
    checks.append({"name": name, "ok": bool(cond)})
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:320])))


try:
    # ================= 新库：退避抖动 / 重复 n-gram / SimHash / SemCache / 预测误差 / 集成 / ToT =================
    import dfy_backoff as BK
    import dfy_repeat as RP
    import dfy_minhash as MH
    import dfy_semcache as SC
    import dfy_prederr as PE
    import dfy_ensemble as EN
    import dfy_tot as TT
    import dfy_budget as BG

    class _R1:
        def uniform(self, a, b):
            return b

    ck("1 backoff: full jitter upper bound & cap", BK.delay(0, base=0.5, cap=8, rng=_R1()) == 0.5
       and BK.delay(2, base=0.5, cap=8, rng=_R1()) == 2.0 and BK.delay(9, base=0.5, cap=8, rng=_R1()) == 8.0)
    ck("2 backoff: Retry-After respected, bad ignored", BK.delay_after(0, 2.5, base=1.5) == 2.5
       and BK.delay_after(0, 99, base=1.5, cap=8, rng=_R1()) <= 1.5)
    ck("3 repeat: phrase x3 detected and trimmed", RP.check_repeat("前言" + "复读句子" * 3)["trimmed"] == "前言")
    ck("4 repeat: tail detector + normal text negative",
       RP.find_repeat_tail("abc" + "12345" * 3) == (3, 5) and RP.check_repeat("正常回答没有复读")["repeat"] is False)
    ck("5 simhash: reordered near dup / different not", MH.near_dup("长任务先备份文件再修改，改完核对行数再重启服务", "先备份文件再修改长任务，改完核对行数再重启服务", 10)
       and not MH.near_dup("做红烧肉要放冰糖", "数据库索引优化", 6))
    SC.clear()
    SC.put("广州今天天气怎么样？", [{"title": "a", "url": "u", "snippet": "s"}], scope="search", ttl=3600, now=1000.0)
    ck("6 semcache: similar hits / different misses / expiry", SC.get("广州今天天气怎么样", now=1010.0) is not None
       and SC.get("Revit 二次开发", now=1010.0) is None and SC.get("广州今天天气怎么样？", now=9999.0) is None)
    for i in range(10):
        PE.observe("gap_min", 30 + (i % 2) * 0.4, now=time.time())
    ck("7 prederr: normal 1.0, outlier 1.0~1.3", PE.urgency_boost("gap_min", 30.2) == 1.0 and 1.0 < PE.urgency_boost("gap_min", 90) <= 1.3,
       PE.urgency_boost("gap_min", 90))
    ck("8 ensemble: best_of_n & critic_review", EN.best_of_n(lambda i: ["短", "这是一段完整且合理的回答，包含结论、理由和下一步建议，用来验证 Best-of-N 会挑中它。"][i] if i < 2 else "error: x", n=3)["index"] == 1
       and EN.critic_review("初稿", lambda d: "通过" if "修订" in d else "补例子", lambda d, c: d + "（修订）", rounds=2)["stopped"] == "passed")
    tr = {"r": ["a", "b"], "a": ["a1"], "b": ["b1"]}
    sc_ = {"r": 0.1, "a": 0.4, "b": 0.6, "a1": 0.2, "b1": 0.9}
    ck("9 tot: beam search finds best leaf", TT.search("r", lambda n, d: tr.get(n, []), lambda n: sc_.get(n, 0), width=1, max_depth=2)["best"] == "b1")
    ck("10 budget.route_model opt-in", BG.route_model("m", "low", {"enabled": True, "low": "fast"}) == "fast"
       and BG.route_model("m", "low", {"enabled": False, "low": "fast"}) == "m")

    # ================= dfy_playbook：UCB + MMR + MinHash =================
    import dfy_playbook as PB
    r1 = PB.add("Excel 批量改列名①", "改表格", "先备份原文件，再用脚本批量把表头列名替换成中文并核对行数")
    PB.add("Excel 批量改列名②", "改表格", "先备份原表格，再写脚本批量把表头列名替换成中文，最后核对行数")
    PB.add("网络排查先看网关", "断网", "先 ping 网关再看代理 7897 是否在线，最后查 DNS")
    PB.feedback(r1["entry"]["id"], True); PB.feedback(r1["entry"]["id"], True)
    picked = PB.active(limit=2)
    ck("11 playbook MMR picks diverse entries", len(picked) == 2 and any("Excel" in x["title"] for x in picked)
       and any("网络" in x["title"] for x in picked), [x["title"] for x in picked])
    ck("12 playbook UCB deterministic & feedback-sensitive",
       PB._ucb({"ok": 2, "fail": 1}, 3) > PB._ucb({"ok": 0, "fail": 6}, 3) and PB._ucb({"ok": 2, "fail": 1}, 3) == PB._ucb({"ok": 2, "fail": 1}, 3))
    ck("13 playbook _is_dup uses SimHash fallback",
       PB._is_dup("长任务先备份文件再修改，改完核对行数再重启服务", "先备份文件再修改长任务，改完核对行数再重启服务") is True)
    ck("14 playbook render includes header and entry", "经验手册" in PB.render_for_rules() and "Excel" in PB.render_for_rules(), PB.render_for_rules()[:120])

    # ================= dfy_consolidate：SM-2 / NLI / 滚动摘要 =================
    import dfy_consolidate as C
    now = time.time()
    it_a = {"id": "smA", "text": "用户喜欢喝美式", "kind": "fact", "ts": int((now - 40 * 86400) * 1000)}
    c0 = C.cfg()
    i1 = C.review_interval_days(it_a, {"count": {"smA": 1}}, c0)
    i9 = C.review_interval_days(it_a, {"count": {"smA": 40}}, c0)
    ck("15 sm2 interval grows & 3x cap", 40 < i1 < 45 and i9 == 90.0 and C.review_interval_days(it_a, {"count": {"smA": 9}}, dict(c0, sm2_on=False)) == 30.0, (i1, i9))
    mem = {"user": "测试", "items": [
        {"id": "smA", "text": "用户喜欢喝美式", "kind": "fact", "ts": int((now - 40 * 86400) * 1000), "pin": False},
        {"id": "smB", "text": "用户喜欢喝拿铁", "kind": "fact", "ts": int((now - 40 * 86400) * 1000), "pin": False},
    ]}
    json.dump(mem, open(os.path.join(TMP, "memory.json"), "w", encoding="utf-8"), ensure_ascii=False)
    C.note_recall(["smA"], now=now - 40 * 86400)
    fg = C._forget_candidates(mem["items"], now, c0)
    mids = [x["mid"] for x in fg if "stale" in x["reason"]]
    ck("16 sm2 reviewed item survives, unreviewed flagged", "smB" in mids and "smA" not in mids, mids)
    chats = [{"id": "c1", "title": "测试会话", "msgs": [
        {"role": "user", "content": "我习惯晚上写代码，白天太吵了", "ts": str(int(now * 1000))},
        {"role": "user", "content": "谢谢", "ts": str(int(now * 1000))},
        {"role": "user", "content": "我希望以后回答都先给结论再说理由", "ts": str(int(now * 1000))},
    ]}]
    json.dump(chats, open(os.path.join(TMP, "chats.json"), "w", encoding="utf-8"), ensure_ascii=False)
    rs = C.rolling_summaries(now=now)
    ck("17 rolling summaries digest built", rs.get("ok") is True and "测试会话" in rs.get("digest", "") and "晚上写代码" in rs.get("digest", ""), rs)
    ck("18 render_summaries + off switch", "晚上写代码" in C.render_summaries() and C.render_summaries(c=dict(c0, summary_on=False)) == "")
    # NLI mock
    import types as _t
    fm = _t.ModuleType("dfy_models")
    fm.chat = lambda scene, msgs, **kw: '{"contradict": true, "why": "一喜一厌"}'
    old_dm = sys.modules.get("dfy_models"); sys.modules["dfy_models"] = fm
    try:
        nli_cfg = dict(c0, nli_on=True, nli_max=6)
        ex = C._nli_pairs([{"id": "n1", "text": "用户喜欢喝美式咖啡提神", "kind": "pref"},
                           {"id": "n2", "text": "用户讨厌喝美式咖啡提神", "kind": "pref"}], [], nli_cfg)
        ck("19 nli contradiction flagged via local model (mocked)", len(ex) == 1 and ex[0]["src"] == "nli" and ex[0]["why"] == "一喜一厌", ex)
        ck("20 nli off -> empty", C._nli_pairs([{"id": "n1", "text": "用户喜欢喝美式咖啡提神", "kind": "pref"},
                                                {"id": "n2", "text": "用户讨厌喝美式咖啡提神", "kind": "pref"}], [], dict(c0, nli_on=False)) == [])
    finally:
        if old_dm is None: sys.modules.pop("dfy_models", None)
        else: sys.modules["dfy_models"] = old_dm

    # ================= dfy_mem_guard：EWMA + 百分位自适应阈值 =================
    import dfy_mem_guard as MG
    t_base, info_base = MG.adaptive_threshold([20, 21, 19, 22, 20], 8.0)
    t_low, info_low = MG.adaptive_threshold([6.0 + (i % 3) * 0.1 for i in range(20)], 8.0)
    t_fall, info_fall = MG.adaptive_threshold([20.0] * 8 + [12.0, 9.0, 7.0, 6.0, 5.5], 8.0)
    ck("21 mem_guard: ample->base, chronic low->p20 cap, falling->raised", t_base == 8.0 and "p20_capped" in info_low["mode"]
       and t_low <= 6.3 and t_fall > 8.0 and "falling" in info_fall["mode"], (t_base, t_low, info_low, info_fall))
    ck("22 mem_guard: cold start -> base", MG.adaptive_threshold([], 8.0)[0] == 8.0)

    # ================= dfy_agent：重复早停 + Self-Refine 重试 =================
    import dfy_agent as A
    chunks = ["好的，我开始解释。", "循环复读", "循环复读", "循环复读"]

    def _stream_raise(msgs, tools, on_delta):
        for c in chunks:
            on_delta(c)
        return {"role": "assistant", "content": "".join(chunks)}

    ev = []
    r = A.run_stream([{"role": "user", "content": "hi"}], _stream_raise, tools=[], impls={}, on_event=lambda k, kw: ev.append(k))
    ck("23 agent stream: repeat_stop raised early with trimmed prefix", r["stopped"] == "repeat_stop" and r["repeat_trimmed"] is True
       and r["answer"] == "好的，我开始解释。" and "repeat_stop" in ev, (r["stopped"], r["answer"], ev))

    def _stream_swallow(msgs, tools, on_delta):
        try:
            for c in chunks:
                on_delta(c)
        except A.RepeatStop:
            pass
        return {"role": "assistant", "content": "".join(chunks)}

    r2 = A.run_stream([{"role": "user", "content": "hi"}], _stream_swallow, tools=[], impls={})
    ck("24 agent stream: swallowed RepeatStop still trimmed at final text", r2["stopped"] == "done" and r2["repeat_trimmed"] is True
       and r2["answer"] == "好的，我开始解释。", (r2["stopped"], r2["answer"]))

    calls = {"n": 0}

    def _chat(msgs, tools):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("502 bad gateway")
        return {"role": "assistant", "content": "第二次成功"}

    r3 = A.run([{"role": "user", "content": "hi"}], _chat, tools=[], impls={})
    ck("25 agent non-stream: retry once with lesson note after failure", r3["retried"] is True and calls["n"] == 2
       and r3["stopped"] == "done" and r3["answer"] == "第二次成功"
       and any("上一次调用失败" in str(m.get("content") or "") for m in r3["messages"]), (r3["stopped"], calls))

    def _chat_rep(msgs, tools):
        return {"role": "assistant", "content": "开头" + "重复句" * 3}

    r4 = A.run([{"role": "user", "content": "hi"}], _chat_rep, tools=[], impls={})
    ck("26 agent non-stream: repeated tail trimmed", r4["repeat_trimmed"] is True and r4["answer"] == "开头", r4["answer"])

    # ================= mood_engine 卡尔曼 / 源码接线静态检查 =================
    import mood_engine as ME
    st_k = None
    outs = []
    for v in (50, 52, 48, 51, 49, 53, 47, 50):
        st_k = ME._kalman(st_k, v)
        outs.append(st_k["x"])
    raw_var = sum((v - 50.0) ** 2 for v in (50, 52, 48, 51, 49, 53, 47, 50)) / 8.0
    out_var = sum((v - sum(outs) / len(outs)) ** 2 for v in outs) / 8.0
    ck("27 mood_engine kalman smooths noise", out_var < raw_var * 0.6 and abs(ME._kalman(None, 30)["x"] - 30) < 1e-9, (raw_var, out_var))
    ms = open(os.path.join(SRC, "mood_engine.py"), encoding="utf-8").read()
    ck("28 mood_engine tick uses kalman per dim", '_kalman(kf.get(_k), m[_k])' in ms and 'st["kf"] = kf' in ms)
    mw = open(os.path.join(SRC, "mood_watcher.py"), encoding="utf-8").read()
    cp = open(os.path.join(SRC, "dfy_companion.py"), encoding="utf-8").read()
    ck("29 pred-error wired into mood_watcher & companion", "observe_boost" in mw and "_mood_pred_boost" in mw and "observe_boost" in cp)
    ds = open(os.path.join(SRC, "dfy_dshsdk.py"), encoding="utf-8").read()
    ck("30 dshsdk rules inject rolling summary + context folding", "render_summaries" in ds and "上下文折叠" in ds)
    sr = open(os.path.join(SRC, "dfy_search.py"), encoding="utf-8").read()
    ck("31 dfy_search semantic cache wired", "dfy_semcache" in sr and "DFY_SEARCH_CACHE" in sr and 'semcache' in sr)
    cs = open(os.path.join(SRC, "cloud_proxy.py"), encoding="utf-8").read()
    px = open(PROXY, encoding="utf-8").read()
    ck("32 cloud_proxy src+proxy: backoff & difficulty route present",
       all(k in cs for k in ("_dfy_mod", "delay_after", "route_model", "difficulty_route"))
       and all(k in px for k in ("_dfy_mod", "delay_after", "route_model", "difficulty_route")))
    msrc = open(os.path.join(SRC, "大肥鱼AI.py"), encoding="utf-8").read()
    msrc += open(os.path.join(SRC, "dfy_memory_api.py"), encoding="utf-8").read()
    ck("33 memory_search RRF fusion wired", "RRF（Reciprocal Rank Fusion）" in msrc and "_vec_order" in msrc and "_lr[" in msrc)
    ck("34 existing winners still intact (HyDE / PPR)", "def rewrite_query" in sr and "activate_text" in open(os.path.join(SRC, "dfy_assoc.py"), encoding="utf-8").read())
finally:
    shutil.rmtree(TMP, ignore_errors=True)

bad = [c for c in checks if not c["ok"]]
print("\nTOTAL %d  PASS %d  FAIL %d" % (len(checks), len(checks) - len(bad), len(bad)))
sys.exit(0 if not bad else 1)