# -*- coding: utf-8 -*-
"""类脑架构（统一显著性总线 + 夜间记忆巩固）进程外探针。

跑法： G:\dafeiyu_v2\venv\Scripts\python.exe tests\integration\brain_selftest.py

全部在临时 DFY_DATA_DIR 里跑，不碰真实数据：
  A 跨进程竞争：两个真子进程同时提案，urgency 高者胜、低者 outbid
  B 四个提案方真实调用：companion / mood_watcher._allow / speak_up._roll_once / pet_mutter_watcher._think_once
    —— 总线放行能开口；紧接着第二次被全局冷却挡住；总线关掉回旧路径
  C 夜间记忆巩固：规则 & 模型候选、去重、遗忘候选；用真 大肥鱼AI.py 里的 accept/reject 包装源码
    （ast 抽出来注入假记忆后端）跑 add→memory.json、forget→archived、reject；再静态查主程序接线
"""
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
PY = os.environ.get("DFY_PY") or sys.executable
TMP = tempfile.mkdtemp(prefix="brain_st_")
os.environ["DFY_DATA_DIR"] = TMP
os.environ["DFY_CACHE_DIR"] = os.path.join(TMP, "cache")
os.makedirs(os.path.join(TMP, "cache"), exist_ok=True)
sys.path.insert(0, SRC)

checks = []


def ck(name, cond, detail=None):
    checks.append({"name": name, "ok": bool(cond), "detail": detail})
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:300])))


def _reset_bus(**patch):
    import dfy_salience as S
    S.reset(clear_log=True)
    cfgv = {"quiet": [0, 0]}
    cfgv.update(patch)
    S.set_config(cfgv)


try:
    import dfy_salience as S

    # ---------------- A 跨进程竞争 ----------------
    _reset_bus()
    env = dict(os.environ)
    child = (
        "import sys,time,json\n"
        "sys.path.insert(0, %r)\n"
        "import dfy_salience as S\n"
        "delay=float(sys.argv[1]); src=sys.argv[2]; urg=float(sys.argv[3])\n"
        "time.sleep(delay)\n"
        "p=S.propose(src,urg,kind='probe',channel='pet')\n"
        "r=S.claim(p['id']) if p.get('id') else {'accepted':False,'reason':'noid'}\n"
        "print('RESULT'+json.dumps(r,ensure_ascii=False))\n" % SRC)
    p1 = subprocess.Popen([PY, "-c", child, "0.2", "mutter", "0.30"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, encoding="utf-8", env=env)
    p2 = subprocess.Popen([PY, "-c", child, "0.45", "assoc", "0.80"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, encoding="utf-8", env=env)
    o1, e1 = p1.communicate(timeout=30)
    o2, e2 = p2.communicate(timeout=30)

    def _res(out):
        for ln in (out or "").splitlines():
            if ln.startswith("RESULT"):
                return json.loads(ln[6:])
        return {"parse_error": out, "stderr": None}
    r1, r2 = _res(o1), _res(o2)
    ck("A1 cross-proc: high urgency process wins",
       r2.get("accepted") is True and r1.get("accepted") is False and r1.get("reason") == "outbid", (r1, r2, e1[-200:], e2[-200:]))
    ck("A2 cross-proc: loser reads outbid from log, not expired", r1.get("from_log") is True or r1.get("reason") == "outbid", r1)
    ck("A3 bus log records both outcomes",
       len([e for e in S.status()["log"] if e.get("kind") == "probe"]) == 2, S.status()["log"][:3])

    # ---------------- B1 companion ----------------
    import dfy_companion as CC
    json.dump({"enabled": True, "proactive": {"enabled": True, "min_gap_min": 0, "idle_min": 0,
                                              "quiet": [0, 0], "chance": 1.0}},
              open(os.path.join(TMP, "companion.json"), "w", encoding="utf-8"), ensure_ascii=False)
    sent = []
    _orig_compose, _orig_deliver = CC._compose_line, CC.deliver
    CC._compose_line = lambda *a, **k: "测试搭话"
    CC.deliver = lambda line, kind="proactive": sent.append(line)
    _reset_bus()
    def _rm(*paths):
        for _p in paths:
            try:
                os.remove(_p)
            except Exception:
                pass
    _rm(CC.STATE_FILE, os.path.join(TMP, "proactive_shared.json"))
    try:
        r = CC.evaluate_proactive(now=int(time.time()))
        ck("B1 companion: first roll accepted by bus and delivered",
           r.get("fired") is True and sent == ["测试搭话"] and S.status()["log"][0].get("source") == "companion", (r, sent))
        _rm(CC.STATE_FILE, os.path.join(TMP, "proactive_shared.json"))
        r = CC.evaluate_proactive(now=int(time.time()))
        ck("B2 companion: second roll blocked by bus global cooldown",
           r.get("fired") is False and str(r.get("reason", "")).startswith("salience:global_cooldown") and len(sent) == 1, r)
        # 总线关 → 旧路径（照常投递）
        _rm(CC.STATE_FILE, os.path.join(TMP, "proactive_shared.json"))
        S.set_config({"enabled": False})
        r = CC.evaluate_proactive(now=int(time.time()))
        ck("B3 companion: bus disabled falls back to legacy path", r.get("fired") is True and len(sent) == 2, r)
        S.set_config({"enabled": True})
    finally:
        CC._compose_line, CC.deliver = _orig_compose, _orig_deliver

    # ---------------- B2 mood_watcher._allow ----------------
    import mood_watcher as MW
    _reset_bus()
    a1 = MW._allow("user_back")
    a2 = MW._allow("high_load")
    ck("B4 mood_watcher: first event passes, second blocked by global cooldown", a1 is True and a2 is False and S.status()["log"][0].get("source") == "mood_event", (a1, a2))
    S.set_config({"enabled": False})
    ck("B5 mood_watcher: bus disabled always allows", MW._allow("high_load") is True)
    S.set_config({"enabled": True})

    # ---------------- B3 speak_up ----------------
    import plugins.speak_up as SU

    class FakeCtx:
        def __init__(self):
            self.emits = []

        def plugin_data(self, pid, name):
            d = os.path.join(TMP, "plugins", pid)
            os.makedirs(d, exist_ok=True)
            return os.path.join(d, name)

        def read_json(self, path, default):
            try:
                return json.load(open(path, encoding="utf-8"))
            except Exception:
                return default

        def write_json(self, path, obj):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            json.dump(obj, open(path, "w", encoding="utf-8"), ensure_ascii=False)

        def setting(self, k, d=None):
            return d

        def save_setting(self, k, v):
            pass

        def log(self, *a):
            pass

        def emit(self, evt, payload):
            self.emits.append(payload)

    fake = FakeCtx()
    SU._ctx = fake
    SU._state = None
    SU._cfg.update({"试运行": False, "间隔分钟": 10, "峰时命中线": 100, "谷时命中线": 100,
                    "近因子": 1.0, "远因子": 1.0, "近阈值分钟": 0, "远阈值分钟": 999999,
                    "没中加成": 0, "加成上限": 0, "搭话冷却分钟": 0, "刚聊过静默分钟": 0,
                    "离开阈值分钟": 0, "安静起": 0, "安静止": 0, "待投递分钟": 15})
    _orig_cl = SU._compose_line
    SU._compose_line = lambda kind, now: "聊天窗测试台词"
    _reset_bus()
    try:
        st = SU._load()
        st["上次说话At"] = SU._now() - 100000
        st["上次开口At"] = 0
        st["下次掷骰At"] = 0
        SU._save()
        rec = SU._roll_once("test")
        if not rec.get("hit"):
            rec = SU._roll_once("test")
        ck("B6 speak_up: roll hit accepted by bus → emitted",
           rec.get("fired") is True and len(fake.emits) == 1 and S.status()["log"][0].get("source") == "chat_speak", (rec, fake.emits))
        # 第二次：清掉共享冷却文件 + 自己冷却，让请求走到总线 → 全局冷却挡下
        try:
            os.remove(os.path.join(TMP, "proactive_shared.json"))
        except Exception:
            pass
        st = SU._load()
        st["上次开口At"] = 0
        st["上次说话At"] = SU._now() - 100000
        SU._save()
        rec2 = SU._roll_once("test")
        if not rec2.get("hit"):
            st = SU._load(); st["上次开口At"] = 0; SU._save(); rec2 = SU._roll_once("test")
        ck("B7 speak_up: second hit blocked by bus (global cooldown), not emitted",
           rec2.get("hit") is True and rec2.get("fired") is False and "显著性总线" in str(rec2.get("note")) and len(fake.emits) == 1, rec2)
    finally:
        SU._compose_line = _orig_cl
        SU._ctx = None

    # ---------------- B4 pet_mutter_watcher._think_once ----------------
    import pet_mutter_watcher as PM
    _orig = (PM._has_assoc, PM.ask_model, PM.deliver)
    delivered = []
    PM._has_assoc = lambda: False
    PM.ask_model = lambda: "碎碎念测试台词"
    PM.deliver = lambda line: delivered.append(line)
    _reset_bus()
    try:
        r1 = PM._think_once()
        r2 = PM._think_once()
        ck("B8 mutter: first accepted & delivered, second blocked",
           r1.get("sent") is True and r2.get("sent") is False and delivered == ["碎碎念测试台词"]
           and r2.get("gate", {}).get("reason") == "global_cooldown", (r1, r2, delivered))
        S.set_config({"enabled": False})
        r3 = PM._think_once()
        ck("B9 mutter: bus disabled falls back to legacy deliver", r3.get("sent") is True and len(delivered) == 2, r3)
        S.set_config({"enabled": True})
    finally:
        PM._has_assoc, PM.ask_model, PM.deliver = _orig

    # ---------------- C 夜间记忆巩固 ----------------
    import dfy_consolidate as C
    now = time.time()
    json.dump([{"id": "t1", "title": "测试", "msgs": [
        {"role": "user", "content": "我习惯晚上写代码，白天太吵了", "ts": str(int((now - 3600) * 1000))},
        {"role": "assistant", "content": "好的，晚上安静确实适合写代码。", "ts": str(int((now - 3500) * 1000))},
        {"role": "user", "content": "谢谢", "ts": str(int((now - 3000) * 1000))},
        {"role": "user", "content": "我希望以后回答都先给结论再说理由", "ts": str(int((now - 2000) * 1000))},
    ]}], open(os.path.join(TMP, "chats.json"), "w", encoding="utf-8"), ensure_ascii=False)
    old_ts = int((now - 50 * 86400) * 1000)
    mem = {"user": "测试", "facts": [], "items": [
        {"id": "m1", "text": "用户喜欢喝美式咖啡", "kind": "pref", "scope": "global", "ts": old_ts, "pin": False, "src": "manual"},
        {"id": "m2", "text": "用户喜欢喝美式咖啡不加糖", "kind": "pref", "scope": "global", "ts": old_ts, "pin": False, "src": "manual"},
        {"id": "m3", "text": "用户正在做 Revit 二次开发", "kind": "fact", "scope": "global", "ts": old_ts, "pin": False, "src": "manual"},
        {"id": "m4", "text": "用户要求用中文回答", "kind": "pref", "scope": "global", "ts": old_ts, "pin": True, "src": "manual"},
    ]}
    mem_path = os.path.join(TMP, "memory.json")
    json.dump(mem, open(mem_path, "w", encoding="utf-8"), ensure_ascii=False)
    C.set_config({"enabled": True, "nightly_at": "03:30"})
    r = C.run(reason="probe", force=True, use_model=False)
    texts = [c["text"] for c in r.get("candidates") or []]
    ck("C1 rule consolidation extracts durable user statements",
       any("晚上写代码" in t for t in texts) and any("先给结论" in t for t in texts) and all("谢谢" not in t for t in texts), texts)
    ck("C2 forget candidates: stale + dup, pinned untouched",
       any(x["mid"] == "m3" for x in r.get("forget") or []) and all(x["mid"] != "m4" for x in r.get("forget") or [])
       and any("dup" in x["reason"] for x in r.get("forget") or []), r.get("forget"))
    # 模型候选路径（打桩 dfy_models.chat）：一条新、一条和现有记忆重复
    import dfy_models
    _orig_chat = dfy_models.chat
    dfy_models.chat = lambda *a, **k: ('```json\n{"text":"用户习惯晚上写代码","kind":"pref","confidence":0.82}\n'
                                       '{"text":"用户喜欢喝美式咖啡","kind":"pref","confidence":0.9}\n```\nNONE')
    try:
        _st = C.state(); _st["last_run_ts"] = 0; C._save_state(_st)   # 第二轮当新的一天重放同一批消息
        r2 = C.run(reason="probe-model", force=True, use_model=True)
    finally:
        dfy_models.chat = _orig_chat
    t2 = [c["text"] for c in r2.get("candidates") or []]
    ck("C3 model candidates parsed, dup vs existing memory dropped, rule supplements",
       r2["stats"]["model_raw"] == 2 and "用户习惯晚上写代码" in t2 and "用户喜欢喝美式咖啡" not in t2
       and any("先给结论" in t for t in t2), (r2["stats"], t2, r2.get("error")))
    # 召回回写 → 陈旧判定变化
    C.note_recall(["m3"], now=now)
    fg = C._forget_candidates(C._load_items(), now, C.cfg())
    ck("C4 note_recall removes recalled item from stale list", all(x["mid"] != "m3" for x in fg), fg)

    # ---- 用真 dfy_brain_api.py 里的包装源码（ast 抽出）跑 accept/reject ----
    api_src = open(os.path.join(SRC, "dfy_brain_api.py"), "r", encoding="utf-8").read()
    tree = ast.parse(api_src)
    want = {"consolidate_status", "consolidate_run", "consolidate_pending", "consolidate_accept",
            "consolidate_reject", "consolidate_set", "salience_status", "salience_set"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in want]
    ck("C5 all 8 wrappers exist in brain api module", {n.name for n in nodes} == want, sorted(n.name for n in nodes))
    mod = ast.Module(body=nodes, type_ignores=[])
    ns = {"_consol": C, "json": json, "os": os, "time": time}

    def _load_memory():
        return json.load(open(mem_path, encoding="utf-8"))

    def _save_memory(m):
        m["facts"] = [it["text"] for it in m["items"]]
        json.dump(m, open(mem_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        return "ok"

    def _memory_add(text, kind=None, scope="global", tags=None, pin=True):
        m = _load_memory()
        for it in m["items"]:
            if C._sim(text, it["text"]) >= 0.62:
                return {"ok": True, "dup": True, "item": it}
        it = {"id": "m%d" % int(time.time() * 1000), "text": text[:120], "kind": kind or "fact",
              "scope": scope or "global", "tags": [], "ts": int(time.time() * 1000), "src": "consolidate", "pin": bool(pin)}
        m["items"].append(it)
        _save_memory(m)
        return {"ok": True, "item": it}

    def _memory_delete(mid):
        m = _load_memory()
        n = len(m["items"])
        m["items"] = [x for x in m["items"] if str(x.get("id")) != str(mid)]
        if len(m["items"]) == n:
            return {"ok": False, "error": "not_found"}
        _save_memory(m)
        return {"ok": True, "left": len(m["items"])}

    ns.update({"load_memory": _load_memory, "memory_add": _memory_add, "memory_delete": _memory_delete})
    exec(compile(mod, "<大肥鱼AI.py wrappers>", "exec"), ns)
    _st = C.state(); _st["last_run_ts"] = 0; C._save_state(_st)
    r3 = ns["consolidate_run"](True)
    pend = ns["consolidate_pending"]()
    add_c = [x for x in pend["candidates"] if x["action"] == "add"][0]
    acc = ns["consolidate_accept"](add_c["cid"])
    m_after = _load_memory()
    ck("C6 consolidate_accept(add) writes memory.json with pin=False",
       acc.get("ok") is True and any(x["text"] == add_c["text"] and x.get("pin") is False for x in m_after["items"]), acc)
    again = ns["consolidate_accept"](add_c["cid"])
    ck("C7 accepting twice is refused", again.get("ok") is False and "already" in str(again.get("error")), again)
    fg_c = [x for x in pend["forget"] if x["action"] == "forget"][0]
    fg_mid = fg_c["mid"]
    acc_f = ns["consolidate_accept"](fg_c["cid"])
    m_after2 = _load_memory()
    arch = open(os.path.join(TMP, "consolidate", "archived.jsonl"), encoding="utf-8").read()
    ck("C8 consolidate_accept(forget) deletes item and archives it",
       acc_f.get("ok") is True and all(x["id"] != fg_mid for x in m_after2["items"]) and ('"id": "%s"' % fg_mid) in arch, (acc_f, fg_mid))
    rej_c = [x for x in pend["candidates"] if x["cid"] != add_c["cid"]][0]
    rej = ns["consolidate_reject"](rej_c["cid"])
    rej2 = ns["consolidate_accept"](rej_c["cid"])
    ck("C9 reject marks rejected and later accept refused",
       rej.get("ok") is True and rej2.get("ok") is False and "already_rejected" in str(rej2.get("error")), (rej, rej2))
    st = ns["consolidate_status"]()
    ck("C10 consolidate_status ok", st.get("ok") is True and st.get("last_run_ts", 0) > 0, st)

    # 静态接线检查：expose 列表 + memory_search 里 note_recall + 启动线程
    main_src = open(os.path.join(SRC, "大肥鱼AI.py"), "r", encoding="utf-8").read()
    ck("C11 expose list contains consolidate/salience APIs",
       all(k in main_src.rsplit("window.expose", 1)[1][:14000] for k in
           ["consolidate_status", "consolidate_run", "consolidate_pending", "consolidate_accept",
            "consolidate_reject", "consolidate_set", "salience_status", "salience_set"]))
    mem_src = open(os.path.join(SRC, "dfy_memory_api.py"), "r", encoding="utf-8").read()
    ms = mem_src[mem_src.find("def memory_search"):mem_src.find("def _sync_pet_memory")]
    ck("C12 memory_search calls note_recall and returns id", "note_recall" in ms and '"id": it.get("id")' in ms)
    ck("C13 boot thread wired", "name=\"consolidate\"" in main_src and "def _boot_consolidate" in main_src)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

bad = [c for c in checks if not c["ok"]]
print("\nTOTAL %d  PASS %d  FAIL %d" % (len(checks), len(checks) - len(bad), len(bad)))
sys.exit(0 if not bad else 1)