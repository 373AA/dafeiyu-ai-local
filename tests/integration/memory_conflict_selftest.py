# -*- coding: utf-8 -*-
"""记忆冲突取代 + 新条日期 + 隔日抽检 自检（进程外，临时 DFY_DATA_DIR，不碰真记忆）。

跑法： G:\dafeiyu_v2\venv\Scripts\python.exe tests\integration\memory_conflict_selftest.py
"""
import json
import os
import sys
import tempfile
import time
import types

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = REPO
TMP = tempfile.mkdtemp(prefix="memconflict_st_")
os.environ["DFY_DATA_DIR"] = TMP
os.environ["DFY_CACHE_DIR"] = os.path.join(TMP, "cache")
os.makedirs(os.path.join(TMP, "cache"), exist_ok=True)
sys.path.insert(0, SRC)

# 假模型：不碰 8082/8083。embed 给每条相同向量（保证有分数），chat 不用（各测试显式打桩）。
_fake_dm = types.ModuleType("dfy_models")
_fake_dm.embed = lambda texts, timeout=None: [[1.0, 0.0] for _ in (texts or [])]
_fake_dm.chat = lambda *a, **k: ""
sys.modules["dfy_models"] = _fake_dm

checks = []


def ck(name, cond, detail=None):
    checks.append({"name": name, "ok": bool(cond)})
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:320])))


def _reset(mem):
    with open(os.path.join(TMP, "memory.json"), "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=2)


def _raw():
    with open(os.path.join(TMP, "memory.json"), "r", encoding="utf-8") as f:
        return json.load(f)


try:
    import dfy_mem_conflict as MC
    import dfy_memory_api as M
    import dfy_memory_audit as AU

    _real_embed_vecs = MC._embed_vecs
    M.MEMORY_FILE = os.path.join(TMP, "memory.json")
    M._consol = None          # 测试环境不依赖夜间巩固状态
    now_ms = int(time.time() * 1000)

    # ---------- 1. 冲突判定：只把相关旧条送模型（2026-12-22 E2E 后加的候选门控） ----------
    items = [{"id": "old1", "text": "用户要求发票寄到广州办公室", "kind": "pref", "scope": "global", "ts": now_ms - 86400000 * 900, "pin": True},
             {"id": "old2", "text": "用户喜欢喝美式咖啡", "kind": "pref", "scope": "global", "ts": now_ms - 1000}]
    new_it = {"id": "new1", "text": "用户公司搬到深圳总部了", "kind": "profile", "scope": "global", "ts": now_ms}
    seen = {}
    # 假 embedding：含“发票”=方向A，含“咖啡”=方向B，其余=方向C（含新条）→ 新条与咖啡余弦 0（无关排除），与发票也 0（靠办公搬迁主题进候选）
    MC._embed_vecs = lambda texts, timeout=6: [[1.0, 0.0, 0.0] if "发票" in str(t) else ([0.0, 1.0, 0.0] if "咖啡" in str(t) else [0.0, 0.0, 1.0]) for t in texts]


    def fake_judge(new_item, cands, chat_fn=None, timeout=None):
        seen["cands"] = [c["id"] for c in cands]
        seen["prompt"] = MC.build_pair_prompt("用户要求发票寄到广州办公室", new_item["text"])
        return ["old1"], "公司搬迁，旧发票地址作废"


    MC._judge_llm = fake_judge
    r = MC.detect(new_it, items)
    ck("1 detect: 候选门控只送相关旧条（发票进候选、无关咖啡不进、不经模型）",
       r.get("ids") == ["old1"] and r.get("via") == "llm" and seen.get("cands") == ["old1"], r)
    ck("1b 单例提示带旧信息/新信息/只答是或否/话题不同答否",
       "旧信息：用户要求发票寄到广州办公室" in seen.get("prompt", "") and "新信息：用户公司搬到深圳总部了" in seen.get("prompt", "")
       and "只答 是 或 否" in seen.get("prompt", "") and "话题不同一律答 否" in seen.get("prompt", "")
       and "例：旧：用户要求发票寄到广州办公室" in seen.get("prompt", ""), seen.get("prompt"))

    # 1c 模型失控乱答“是”：采信门只保留有字面/主题证据的那条
    MC._judge_llm = lambda new_item, cands, chat_fn=None, timeout=None: (["old1", "old2"], "乱答")
    r1c = MC.detect(new_it, items)
    ck("1c 模型对无关条乱答是 → 采信门挡掉，不误杀咖啡", r1c.get("ids") == ["old1"] and r1c.get("via") == "llm", r1c)

    # 1d 模型答“否”但硬证据成立（发票寄广州→搬到深圳且带发票寄深圳，共享 发票/寄到/票寄=3）→ 规则补强
    old_inv = [{"id": "oldI", "text": "用户要求发票寄到广州办公室，开纸质专票", "kind": "fact", "scope": "global", "ts": now_ms - 1000}]
    MC._embed_vecs = lambda texts, timeout=6: [[1.0, 0.0, 0.0] if "发票" in str(t) else ([0.0, 1.0, 0.0] if "咖啡" in str(t) else [0.0, 0.0, 1.0]) for t in texts]
    MC._judge_llm = lambda new_item, cands, chat_fn=None, timeout=None: ([], "")
    r1d = MC.detect({"id": "newI", "text": "用户公司已搬到深圳总部，以后发票寄到深圳总部", "kind": "fact", "scope": "global", "ts": now_ms}, old_inv)
    ck("1d 4B 把发票更新误判为否 → 规则补强仍标旧条失效", r1d.get("ids") == ["oldI"] and r1d.get("via") == "rule", r1d)
    MC._embed_vecs = _real_embed_vecs

    # ---------- 2. 无信号+不相似不调模型 ----------
    called = {"n": 0}


    def counting_judge(*a, **k):
        called["n"] += 1
        return ["old1"], "x"


    MC._judge_llm = counting_judge
    r2 = MC.detect({"id": "newx", "text": "用户今天中午吃了牛肉面", "kind": "fact", "scope": "global", "ts": now_ms}, items)
    ck("2 detect: 无变更信号且字面不相似 → none 且不调模型", r2.get("ids") == [] and called["n"] == 0, r2)

    # ---------- 3. 单字回答解析容错 ----------
    ck("3 _parse_yes: 是/否。/yes/答非所问",
       MC._parse_yes("是") is True and MC._parse_yes("否。") is False and MC._parse_yes("yes") is True
       and MC._parse_yes("可能吧") is None and MC._parse_yes("") is None)

    # ---------- 4. memory_add 写入 → 旧条标失效（pin 也失效）、新条带 supersedes + 日期、facts 投影剔除旧条 ----------
    _reset({"user": "薛先生", "items": [
        {"id": "old1", "text": "用户要求发票寄到广州办公室", "kind": "pref", "scope": "global", "ts": now_ms - 86400000 * 900, "src": "manual", "pin": True},
        {"id": "old2", "text": "用户喜欢喝美式咖啡", "kind": "pref", "scope": "global", "ts": now_ms - 5000, "src": "manual", "pin": False},
    ], "facts": ["用户要求发票寄到广州办公室", "用户喜欢喝美式咖啡"], "updated": ""})
    MC._judge_llm = lambda new_item, cands, chat_fn=None, timeout=None: (["old1"], "公司搬到深圳，旧发票寄送地址作废")
    rr = M.memory_add("用户公司搬到深圳总部了", kind="profile", scope="global", pin=True)
    raw = _raw()
    old = next(x for x in raw["items"] if x["id"] == "old1")
    new = next(x for x in raw["items"] if x["text"] == "用户公司搬到深圳总部了")
    ck("4 memory_add ok 且 superseded 里列出旧条", rr.get("ok") and [x["id"] for x in rr.get("superseded") or []] == ["old1"], rr)
    ck("4b 旧条标 superseded_by/at/why（pin 旧条也失效，不删除）",
       old.get("superseded_by") == new["id"] and old.get("superseded_at", 0) > 0 and old.get("supersede_why"), old)
    ck("4c 新条 supersedes 含旧 id，且字段过 save_memory 规范化不丢",
       old.get("superseded_by") == new["id"] and new.get("supersedes") == ["old1"], new)
    ck("4d facts 投影不含失效旧条、仍含有效条", "用户要求发票寄到广州办公室" not in raw.get("facts", [])
       and "用户喜欢喝美式咖啡" in raw.get("facts", []), raw.get("facts"))

    # ---------- 5. memory_search 过滤失效 + 带 date/ts；memory_rank 过滤失效 ----------
    rs = M.memory_search("发票寄到广州办公室", "all", top=20, track=False)
    ids = [x.get("id") for x in rs.get("items", [])]
    ck("5 memory_search 不再返回失效旧条", "old1" not in ids and rs.get("ok"), ids)
    rs2 = M.memory_search("公司深圳总部", "all", top=20, track=False)
    hitnew = next((x for x in rs2.get("items", []) if x.get("id") == new["id"]), None)
    ck("5b memory_search 返回 date=今天 + ts + 失效字段不外泄",
       bool(hitnew) and hitnew.get("date") == time.strftime("%Y-%m-%d") and hitnew.get("ts", 0) == new.get("ts")
       and "superseded_by" not in json.dumps(rs2, ensure_ascii=False), hitnew)
    rk = M.memory_rank("发票寄到广州办公室", top=20)
    rk_ids = [x.get("id") for x in rk.get("items", [])]
    ck("5c memory_rank 不把失效旧条算进向量候选", "old1" not in rk_ids and rk.get("ok"), rk_ids)

    # ---------- 6. 模型失败 → 规则兜底（变更信号 + 字面相近） ----------
    _reset({"user": "", "items": [
        {"id": "oldA", "text": "用户喜欢喝美式咖啡", "kind": "pref", "scope": "global", "ts": now_ms - 100000, "src": "manual"},
        {"id": "oldB", "text": "用户在做Revit二次开发", "kind": "fact", "scope": "global", "ts": now_ms - 5000, "src": "manual"},
    ], "facts": [], "updated": ""})
    MC._judge_llm = lambda *a, **k: None
    r3 = MC.detect({"id": "newR", "text": "用户不再喜欢喝美式咖啡了", "kind": "pref", "scope": "global", "ts": now_ms},
                   [{"id": "oldA", "text": "用户喜欢喝美式咖啡", "kind": "pref", "scope": "global", "ts": now_ms - 100000},
                    {"id": "oldB", "text": "用户在做Revit二次开发", "kind": "fact", "scope": "global", "ts": now_ms - 5000}])
    ck("6 模型不可用：变更信号+字面相近走规则兜底", r3.get("ids") == ["oldA"] and r3.get("via") == "rule", r3)
    r4 = MC.detect({"id": "newZ", "text": "用户公司搬到深圳总部了", "kind": "profile", "scope": "global", "ts": now_ms},
                   [{"id": "oldB", "text": "用户在做Revit二次开发", "kind": "fact", "scope": "global", "ts": now_ms - 5000}])
    ck("6b 模型不可用且字面不相近：宁可不取代（不误杀）", r4.get("ids") == [], r4)

    # ---------- 7. memory_update 改文本也触发冲突检测 ----------
    _reset({"user": "", "items": [
        {"id": "old1", "text": "用户要求发票寄到广州办公室", "kind": "pref", "scope": "global", "ts": now_ms - 100000, "src": "manual"},
        {"id": "b2", "text": "用户喜欢喝美式咖啡", "kind": "pref", "scope": "global", "ts": now_ms - 5000, "src": "manual"},
    ], "facts": [], "updated": ""})
    MC._judge_llm = lambda new_item, cands, chat_fn=None, timeout=None: (["old1"], "更新说法")
    ru = M.memory_update("b2", text="用户公司搬到深圳总部了")
    raw = _raw()
    ck("7 memory_update 改成更新说法 → 旧条失效、自身 supersedes",
       ru.get("ok") and next(x for x in raw["items"] if x["id"] == "old1").get("superseded_by") == "b2"
       and next(x for x in raw["items"] if x["id"] == "b2").get("supersedes") == ["old1"], ru)

    # ---------- 8. 恢复生效 memory_unsupersede ----------
    rv = M.memory_unsupersede("old1")
    raw = _raw()
    old = next(x for x in raw["items"] if x["id"] == "old1")
    ck("8 memory_unsupersede：旧条恢复、新条 supersedes 摘除、搜索又能找到",
       rv.get("ok") and not old.get("superseded_by") and not old.get("superseded_at")
       and not next(x for x in raw["items"] if x["id"] == "b2").get("supersedes")
       and "old1" in [x.get("id") for x in M.memory_search("发票寄到广州办公室", "all", top=20, track=False).get("items", [])], rv)

    # ---------- 9. 手动 memory_supersede（不带新条） ----------
    rm = M.memory_supersede("b2", "", "用户说这条不对")
    raw = _raw()
    b2 = next(x for x in raw["items"] if x["id"] == "b2")
    ck("9 memory_supersede 手动标失效", rm.get("ok") and b2.get("superseded_by") == "manual" and b2.get("supersede_why") == "用户说这条不对", b2)
    M.memory_unsupersede("b2")

    # ---------- 10. 迁移老条目没有真实日期（不显示），普通条目有 ----------
    ck("10 _mem_date：迁移条 ''、正常条 YYYY-MM-DD",
       M._mem_date({"src": "migrated", "ts": now_ms}) == "" and M._mem_date({"src": "manual", "ts": now_ms}) == time.strftime("%Y-%m-%d")
       and M._mem_date({"src": "manual", "ts": now_ms - 86400000 * 3}) == time.strftime("%Y-%m-%d", time.localtime((now_ms - 86400000 * 3) / 1000)))

    # ---------- 11. 隔日抽检（离线打桩 _llm）：召回/作答/失效条回流/过期 topic ----------
    _reset({"user": "", "items": [
        {"id": "live1", "text": "用户在做Revit二次开发，主要写C#插件", "kind": "fact", "scope": "global", "ts": now_ms - 3600000, "src": "reflect", "pin": False},
        {"id": "dead1", "text": "用户要求发票寄到广州办公室", "kind": "pref", "scope": "global", "ts": now_ms - 86400000 * 900, "src": "manual", "pin": True,
         "superseded_by": "live2", "superseded_at": now_ms - 1000, "supersede_why": "公司搬家"},
        {"id": "live2", "text": "用户公司搬到深圳总部了", "kind": "profile", "scope": "global", "ts": now_ms - 2000, "src": "reflect", "pin": False, "supersedes": ["dead1"]},
        {"id": "top1", "text": "最近在聊某个新闻热点事件", "kind": "topic", "scope": "global", "ts": now_ms - 86400000 * 10, "src": "reflect", "pin": False},
    ], "facts": ["用户在做Revit二次开发，主要写C#插件", "用户公司搬到深圳总部了", "最近在聊某个新闻热点事件"], "updated": ""})
    AU._llm = lambda msgs, max_tokens=120, temperature=0.0, timeout=30: (
        "我上次说我在做什么开发来着？" if "抽检器" in str(msgs[0].get("content", "")) else "你在做Revit二次开发。")
    rep = AU.run_audit(n=1, use_llm=True, data_dir=TMP, sample_ids=["live1"], now=time.time(), write_report=True)
    sm = rep.get("summary") or {}
    ck("11 audit：抽样召回命中、作答命中、无失效回流、过期 topic 被记下、PASS",
       sm.get("sampled") == 1 and sm.get("recall_ok") == 1 and sm.get("answer_ok") == 1
       and sm.get("dead_leak") == 0 and sm.get("facts_leak") == 0 and sm.get("expired_topics", 0) >= 1 and sm.get("pass") is True, rep.get("summary"))
    ck("11b audit 报告文件落盘 + 摘要可读", os.path.exists(rep.get("report_path") or "") and "PASS" in AU.line_of(rep), rep.get("report_path"))
    ck("11c audit 跑完 due() 变 False（不会重复跑）", AU.due() is False)

    ok = all(c["ok"] for c in checks)
    print("\n%d/%d PASS" % (sum(1 for c in checks if c["ok"]), len(checks)))
    sys.exit(0 if ok else 1)
except SystemExit:
    raise
except Exception as e:
    import traceback
    traceback.print_exc()
    print("EXCEPTION:", e)
    sys.exit(1)