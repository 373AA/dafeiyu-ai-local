# -*- coding: utf-8 -*-
"""ACE 经验手册（dfy_playbook）—— 类脑二期：把工作任务的成败沉淀成可复用 playbook。

对应 2026「Agentic Context Engineering」的思路：不反复整段重摘要历史，而是把经验写成
结构化、可增删改、可注入上下文的小条目（Anthropic Skills / 移动 agent 的 Tips·Shortcuts 同路数）。

数据：<DATA>/playbook.json = {"entries": [{id,title,when,tip,evidence,ts,src,status,uses,ok,fail}], "cursor": 上次处理到的会话 ts}
来源：
  1) 夜间巩固 dfy_consolidate.run() 调 from_sessions()：读 data/dshwork/sessions.jsonl 自 cursor 后的新会话，
     dfy_models.chat("memory")（本地 1.7B）抽 JSON 行 {"title","when","tip","confidence"}，规则兜底
     （出错会话 → 踩坑条；耗时 ≥120s 且成功 → 流程条）→ 候选进 pending.json 的 "playbook" 列表；
     必须经 consolidate_accept(cid) 确认才写入 playbook.json（和记忆巩固同一条确认通道）。
  2) 主程序 playbook_add() 手动加。
注入：dfy_dshsdk._rules_yaml() 末尾拼 render_for_rules()（active 前 12 条、≤1300 字，
带「与用户当前要求冲突以当前要求为准」）；rules_sig 对 _rules_yaml 取 sha1，playbook 变了自动重建 patch。
反馈：playbook_feedback(pid, ok) 累计 uses/ok/fail，active() 按 (ok-fail, ts) 排序。
纯标准库；失败一律吞掉返回空/False，绝不拖垮主流程。
"""
import json
import math
import os
import re
import sys
import time
import uuid

ACTIVE_LIMIT = 12
MAX_CHARS = 1300
DEDUP = 0.62


def _data_dir():
    return os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu_v2\data"


def _path():
    return os.path.join(_data_dir(), "playbook.json")


def _sessions_path():
    return os.path.join(_data_dir(), "dshwork", "sessions.jsonl")


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _sim(a, b):
    def grams(s):
        s = re.sub(r"[\s，。,.!！?？、;；:：\"'“”‘’（）()\[\]【】「」]", "", str(s or "").lower())
        if len(s) < 2:
            return set([s]) if s else set()
        return set(s[i:i + 2] for i in range(len(s) - 1))
    ga, gb = grams(a), grams(b)
    if not ga or not gb:
        return 0.0
    inter = len(ga & gb)
    return inter / float(len(ga) + len(gb) - inter)


def _is_dup(a, b):
    """近重复判定（类脑四期）：bigram Jaccard ≥ DEDUP，或 SimHash 汉明距离 ≤ 10（语序变化也能认）。"""
    if _sim(a, b) >= DEDUP:
        return True
    try:
        import dfy_minhash as _mh
        return _mh.near_dup(a, b, 10)
    except Exception:
        return False


def _ucb(e, n_total, c=0.15):
    """经验条目 UCB 分（类脑四期 P1）：Beta 后验均值 (ok+1)/(ok+fail+2) + 探索项。
    确定性（不掷骰），避免 rules_sig 因随机顺序频繁变化触发内核 patch 重建。"""
    ok = int(e.get("ok") or 0)
    fail = int(e.get("fail") or 0)
    uses = ok + fail
    mean = (ok + 1.0) / (uses + 2.0)
    explore = float(c) * math.sqrt(math.log(max(1.0, float(n_total)) + 2.0) / (uses + 2.0))
    return mean + explore


def _clean(t, n=40):
    s = str(t or "").strip()
    s = re.sub(r"^[\-\*·•\d\.、\s【\[（(]+", "", s).strip()
    s = s.strip("\"'“”「」《》").strip()
    s = re.sub(r"\s+", " ", s)
    return s[:n]


# ---------------------------------------------------------------- 存取

def load():
    d = _read_json(_path(), None)
    if not isinstance(d, dict):
        d = {}
    if not isinstance(d.get("entries"), list):
        d["entries"] = []
    try:
        d["cursor"] = float(d.get("cursor") or 0.0)
    except Exception:
        d["cursor"] = 0.0
    return d


def save(doc):
    _write_json(_path(), doc)
    return {"ok": True}


def list_all(status=None):
    es = load().get("entries") or []
    if status:
        es = [e for e in es if e.get("status") == status]
    return es


def add(title, when="", tip="", evidence="", src="manual", ts=None):
    title = _clean(title, 30)
    when = _clean(when, 40)
    tip = str(tip or "").strip()
    tip = re.sub(r"\s+", " ", tip)[:160]
    if len(title) < 2 or len(tip) < 4:
        return {"ok": False, "error": "title/tip 太短"}
    doc = load()
    key = title + " " + tip
    for e in doc["entries"]:
        if e.get("status") != "active":
            continue
        if _is_dup(key, str(e.get("title") or "") + " " + str(e.get("tip") or "")):
            e["dup_hit"] = int(e.get("dup_hit") or 0) + 1
            save(doc)
            return {"ok": True, "dup": True, "entry": e}
    ent = {"id": "pb" + uuid.uuid4().hex[:8], "title": title, "when": when, "tip": tip,
           "evidence": _clean(evidence, 60), "ts": float(ts) if ts is not None else time.time(),
           "src": str(src or "manual"), "status": "active", "uses": 0, "ok": 0, "fail": 0}
    doc["entries"].append(ent)
    save(doc)
    return {"ok": True, "entry": ent}


def retire(pid):
    doc = load()
    hit = None
    for e in doc["entries"]:
        if str(e.get("id")) == str(pid):
            e["status"] = "retired"
            hit = e
    if hit:
        save(doc)
        return {"ok": True, "entry": hit}
    return {"ok": False, "error": "not_found"}


def feedback(pid, ok=True):
    doc = load()
    hit = None
    for e in doc["entries"]:
        if str(e.get("id")) == str(pid):
            e["uses"] = int(e.get("uses") or 0) + 1
            if ok:
                e["ok"] = int(e.get("ok") or 0) + 1
            else:
                e["fail"] = int(e.get("fail") or 0) + 1
            hit = e
    if hit:
        save(doc)
        return {"ok": True, "entry": hit}
    return {"ok": False, "error": "not_found"}


def _text_of(e):
    return str(e.get("title") or "") + " " + str(e.get("when") or "") + " " + str(e.get("tip") or "")


def active(limit=ACTIVE_LIMIT, max_chars=MAX_CHARS, mmr_lambda=0.75):
    """入选经验（类脑四期）：UCB 打分排序 + MMR 多样性选取（避免 12 条全是同一主题）。

    UCB 分 = Beta 后验均值 + 探索项：被反馈「有用」的升、老失败的降、没试过的给一点探索机会。
    MMR 贪心：每轮在「UCB 归一化分 × λ − (1−λ) × 与已选条目的最大 bigram 相似度」里取最大。
    """
    es = [e for e in list_all("active") if e.get("title") and e.get("tip")]
    if not es:
        return []
    n_total = len(es)
    scored = sorted([(e, _ucb(e, n_total)) for e in es],
                    key=lambda x: (x[1], float(x[0].get("ts") or 0)), reverse=True)
    lo = scored[-1][1] if scored else 0.0
    hi = scored[0][1] if scored else 0.0
    span = (hi - lo) or 1.0
    norm = {id(e): ((s - lo) / span) for e, s in scored}
    out, total, chosen = [], 0, []
    pool = [e for e, _s in scored]
    lam = float(mmr_lambda)
    while pool and len(out) < limit:
        best_i, best_v = -1, -1e9
        for i, e in enumerate(pool):
            div = max([_sim(_text_of(e), _text_of(x)) for x in chosen], default=0.0)
            v = lam * norm.get(id(e), 0.0) - (1.0 - lam) * div
            if v > best_v:
                best_i, best_v = i, v
        e = pool.pop(best_i)
        ln = len(e.get("title") or "") + len(e.get("when") or "") + len(e.get("tip") or "") + 12
        if out and total + ln > max_chars:
            continue
        out.append(e)
        chosen.append(e)
        total += ln
    return out


def render_for_rules():
    """给 DSH 工作内核 personaSuffix 末尾拼的经验段；没有条目返回空串。"""
    es = active()
    if not es:
        return ""
    lines = ["## 经验手册（历史工作任务的沉淀，仅供参考；与用户当前要求冲突时，以当前要求为准）"]
    for e in es:
        w = ("适用：" + e["when"] + "｜") if e.get("when") else ""
        lines.append("- 【%s】%s做法：%s" % (e["title"], w, e["tip"]))
    return "\n".join(lines)


# ---------------------------------------------------------------- 从工作会话抽候选

def _sess_ts(row):
    ts = row.get("ts")
    if isinstance(ts, (int, float)):
        return float(ts) / (1000.0 if ts > 1e12 else 1.0)
    try:
        return time.mktime(time.strptime(str(ts)[:19], "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return 0.0


def _read_sessions(since_ts=0.0, limit=6):
    rows = []
    try:
        with open(_sessions_path(), "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if not isinstance(r, dict):
                    continue
                if not str(r.get("task") or "").strip() or not str(r.get("answer") or "").strip():
                    continue
                ts = _sess_ts(r)
                if ts and ts <= since_ts:
                    continue
                r["_ts"] = ts
                rows.append(r)
    except Exception:
        return []
    rows.sort(key=lambda r: r["_ts"])
    return rows[-limit:]


def _parse_model_lines(txt, limit):
    out = []
    s = re.sub(r"<think[^>]*>[\s\S]*?</think[^>]*>", "", str(txt or ""))
    s = s.replace("```json", "").replace("```", "")
    for line in s.splitlines():
        line = line.strip().strip(",")
        if not line or line.upper() == "NONE":
            continue
        i, j = line.find("{"), line.rfind("}")
        if i < 0 or j <= i:
            continue
        try:
            d = json.loads(line[i:j + 1])
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        title, tip = _clean(d.get("title"), 30), str(d.get("tip") or "").strip()
        if len(title) < 2 or len(tip) < 4:
            continue
        try:
            conf = max(0.5, min(0.95, float(d.get("confidence", 0.7))))
        except Exception:
            conf = 0.7
        out.append({"title": title, "when": _clean(d.get("when"), 40), "tip": tip[:160],
                    "confidence": round(conf, 2), "src": "model", "evidence": ""})
        if len(out) >= limit:
            break
    return out


def _model_candidates(rows, limit):
    parts = []
    for r in rows:
        ok = not str(r.get("error") or "").strip()
        parts.append("任务: %s\n结果: %s\n耗时: %d秒\n回答节选: %s" % (
            str(r.get("task") or "")[:200].replace("\n", " "),
            "成功" if ok else ("出错: " + str(r.get("error") or "")[:120]),
            int((r.get("ms") or 0) / 1000),
            str(r.get("answer") or "")[:300].replace("\n", " ")))
    body = "\n---\n".join(parts)
    sysp = ("你是工作经验整理助手。只输出 JSON 行，每行一个对象，格式："
            "{\"title\":\"经验标题≤16字\",\"when\":\"适用场景≤24字\",\"tip\":\"可复用的做法或避坑，≤60字，具体可执行\",\"confidence\":0.0-1.0}。"
            "没有值得沉淀的就只输出 NONE。不要解释、不要编号、不要 markdown。")
    usrp = ("以下是助手完成用户工作任务的历史记录（任务→结果）。把真正可复用、下次能照做的经验沉淀成条目；"
            "不要复述具体文件名/一次性结果；最多%d条。\n\n%s" % (limit, body))
    try:
        import dfy_models
        txt = dfy_models.chat("memory", [{"role": "system", "content": sysp}, {"role": "user", "content": usrp}],
                              max_tokens=500, temperature=0.1, timeout=60)
        return _parse_model_lines(txt, limit)
    except Exception:
        return []


def _rule_candidates(rows, limit):
    out = []
    for r in rows:
        task = str(r.get("task") or "").strip().replace("\n", " ")
        err = str(r.get("error") or "").strip().replace("\n", " ")
        ms = float(r.get("ms") or 0)
        if err:
            out.append({"title": _clean("踩坑：" + task, 30), "when": "遇到「%s」这类任务" % task[:24],
                        "tip": ("同类任务上次出错：%s。动手前先核对相关文件/路径是否存在，改前留备份。" % err[:70])[:160],
                        "confidence": 0.6, "src": "rule", "evidence": task[:60]})
        elif ms >= 120000:
            line = ""
            for ln in str(r.get("answer") or "").splitlines():
                s = re.sub(r"^[\-\*#\d\.、\s`>]+", "", ln).strip()
                if 8 <= len(s) <= 90 and not s.startswith("```"):
                    line = s
                    break
            if line:
                out.append({"title": _clean("流程：" + task, 30), "when": "处理「%s」这类任务" % task[:24],
                            "tip": ("上次耗时%d秒完成，要点：%s" % (int(ms / 1000), line[:80]))[:160],
                            "confidence": 0.55, "src": "rule", "evidence": task[:60]})
        if len(out) >= limit:
            break
    return out


def from_sessions(since_ts=None, limit=6, use_model=True):
    """读 sessions.jsonl 新会话 → 返回 {"ok","candidates","cursor","stats"}；只出候选，不写入。"""
    doc = load()
    cur = doc.get("cursor") or 0.0
    since = float(since_ts) if since_ts is not None else float(cur or 0.0)
    rows = _read_sessions(since, limit)
    if not rows:
        return {"ok": True, "candidates": [], "cursor": cur, "stats": {"sessions": 0}}
    model_c = _model_candidates(rows, limit) if use_model else []
    rule_c = _rule_candidates(rows, limit)
    existing = [str(e.get("title") or "") + " " + str(e.get("tip") or "") for e in list_all("active")]
    out, seen = [], []
    for c in model_c + rule_c:
        c["tip"] = re.sub(r"\s+", " ", str(c.get("tip") or "")).strip()[:160]
        if len(c["title"]) < 2 or len(c["tip"]) < 4:
            continue
        key = c["title"] + " " + c["tip"]
        if any(_is_dup(key, k) for k in existing) or any(_is_dup(key, k) for k in seen):
            continue
        if not c.get("evidence"):
            c["evidence"] = str(rows[-1].get("task") or "")[:60]
        seen.append(key)
        out.append(c)
        if len(out) >= limit:
            break
    new_cur = max([r["_ts"] for r in rows if r.get("_ts")] + [cur])
    return {"ok": True, "candidates": out, "cursor": new_cur,
            "stats": {"sessions": len(rows), "model_raw": len(model_c), "rule_raw": len(rule_c), "playbook": len(out)}}


def set_cursor(ts):
    doc = load()
    doc["cursor"] = float(ts or 0.0)
    save(doc)
    return {"ok": True}


# ---------------------------------------------------------------- 自检

def _selftest():
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="playbook_st_")
    old = os.environ.get("DFY_DATA_DIR")
    os.environ["DFY_DATA_DIR"] = tmp
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:300])))
        if not cond:
            ok = False

    try:
        os.makedirs(os.path.join(tmp, "dshwork"), exist_ok=True)
        now = int(time.time())
        sess = [
            {"ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 7200)), "task": "把小说做成角色卡", "answer": "已完成 10 张卡", "error": "", "ms": 97000},
            {"ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 3600)), "task": "用脚本批量改 Excel 列名", "answer": "先备份原文件再写脚本\n- 要点1", "error": "", "ms": 300000},
            {"ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 1800)), "task": "清理旧缓存目录", "answer": "删了", "error": "路径不存在 FileNotFoundError", "ms": 12000},
        ]
        with open(_sessions_path(), "w", encoding="utf-8") as f:
            for r in sess:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        r = from_sessions(use_model=False)
        chk("from_sessions returns candidates", r["ok"] and len(r["candidates"]) >= 2, r)
        srcs = [c["src"] for c in r["candidates"]]
        chk("rule fallback: error→踩坑, long ok→流程", all(s == "rule" for s in srcs) and any("踩坑" in c["title"] for c in r["candidates"]) and any("流程" in c["title"] for c in r["candidates"]), r["candidates"])
        # 模型路径打桩
        import dfy_models
        _och = dfy_models.chat
        dfy_models.chat = lambda *a, **k: '{"title":"长任务先备份再改","when":"批量改文件","tip":"先复制一份 .bak 再跑脚本，跑完核对行数","confidence":0.8}\nNONE'
        try:
            r2 = from_sessions(use_model=True)
        finally:
            dfy_models.chat = _och
        chk("model candidate parsed", r2["stats"]["model_raw"] == 1 and any(c["src"] == "model" and c["title"] == "长任务先备份再改" for c in r2["candidates"]), r2)
        # 写入 / 去重 / active / render
        a = add(r2["candidates"][0]["title"], r2["candidates"][0]["when"], r2["candidates"][0]["tip"], "任务", "model")
        chk("add ok", a.get("ok") and not a.get("dup") and a["entry"]["id"].startswith("pb"), a)
        a2 = add(r2["candidates"][0]["title"], "", r2["candidates"][0]["tip"])
        chk("dup rejected", a2.get("ok") and a2.get("dup") is True, a2)
        for c in r["candidates"]:
            add(c["title"], c["when"], c["tip"], c.get("evidence", ""), c["src"])
        chk("list_all active 3", len(list_all("active")) == 3, len(list_all("active")))
        txt = render_for_rules()
        chk("render has header+entries", "经验手册" in txt and "长任务先备份再改" in txt and len(txt) <= MAX_CHARS + 200, len(txt))
        # 去重：同样的会话再抽不应重复（existing 挡住）
        st = load(); set_cursor(0)
        r3 = from_sessions(use_model=False)
        chk("candidates dedupe vs existing playbook", len(r3["candidates"]) == 0, r3["candidates"])
        # feedback / retire
        pid = a["entry"]["id"]
        feedback(pid, True); feedback(pid, True); feedback(pid, False)
        e = [x for x in list_all() if x["id"] == pid][0]
        chk("feedback counts", e["uses"] == 3 and e["ok"] == 2 and e["fail"] == 1, e)
        # 类脑四期：UCB 排序（确定性）+ 失败多的降权
        chk("ucb: proven entry > failing entry > unused explore?",
            _ucb(e, 3) > _ucb({"ok": 0, "fail": 6}, 3) and _ucb(e, 3) > 0.65, (_ucb(e, 3), _ucb({"ok": 0, "fail": 6}, 3)))
        chk("active puts proven entry first", active()[0]["id"] == pid, active()[0]["title"])
        chk("retire ok", retire(pid).get("ok") is True and len(list_all("active")) == 2)
        set_cursor(r3["cursor"])
        chk("cursor saved", abs(load()["cursor"] - _sess_ts(sess[2])) < 2, (load()["cursor"], _sess_ts(sess[2])))
        # 类脑四期：SimHash 近重复（语序变化也能认）
        chk("minhash near_dup catches reordered sentence",
            _is_dup("长任务先备份文件再修改，改完核对行数再重启服务", "先备份文件再修改长任务，改完核对行数再重启服务") is True
            and _is_dup("做红烧肉要放冰糖", "数据库索引优化") is False)
        # 类脑四期：MMR 多样性——两条同主题只留一条，第二条选不同主题
        a1 = add("Excel 批量改列名①", "改表格", "先备份原文件，再用脚本批量把表头列名替换成中文并核对行数")["entry"]
        add("Excel 批量改列名②", "改表格", "先备份原表格，再写脚本批量把表头列名替换成中文，最后核对行数")
        add("网络排查先看网关", "断网", "先 ping 网关再看代理 7897 是否在线，最后查 DNS")
        feedback(a1["id"], True); feedback(a1["id"], True)
        picked = active(limit=2)
        chk("mmr keeps diversity: picks one Excel + the network tip",
            len(picked) == 2 and any("Excel" in x["title"] for x in picked) and any("网络" in x["title"] for x in picked),
            [x["title"] for x in picked])
    finally:
        if old is None:
            os.environ.pop("DFY_DATA_DIR", None)
        else:
            os.environ["DFY_DATA_DIR"] = old
        shutil.rmtree(tmp, ignore_errors=True)
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    if "--list" in sys.argv:
        print(json.dumps(list_all(), ensure_ascii=False, indent=2))
        sys.exit(0)
    print("usage: dfy_playbook.py --selftest | --list")