# -*- coding: utf-8 -*-
"""从审计日志里挖"工具调用策略"候选改动（提案器，只出 diff，不动线上策略）。

它做什么
--------
读 `logs/tool-audit-*.jsonl`，按时间间隔切"轮次"，只认三类证据：

1. **重复读**：一轮里同一个文件被 read_file 读了两次以上 → 提 `dedupe_read`
2. **检索打转**：一轮里相邻两次 web_search 的关键词相似度 ≥ 0.85 → 提 `search_repeat`
3. **缺参返工**：某工具因缺参数失败，同轮里补上参数才成功 → 提 `param_defaults`

它不做什么
----------
不调用模型、不改代码、不碰提示词正文；每条提案都必须过 `dfy_policy.validate`
（越界键、规则类型、规则数上限、复杂度增长），过不了的直接丢弃并记原因。

用法
----
    python dfy_policy_proposer.py scan           # 扫日志出提案（默认近 14 天）
    python dfy_policy_proposer.py scan --days 7
    python dfy_policy_proposer.py list           # 看待批提案
    python dfy_policy_proposer.py report         # 重新生成 report.html
    python dfy_policy_proposer.py apply <id>     # 应用（写新版本 + 切指针）
    python dfy_policy_proposer.py reject <id>
    python dfy_policy_proposer.py rollback [版本]
"""
import argparse
import datetime
import difflib
import glob
import html
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dfy_policy

ROUND_GAP = 120           # 相邻两条调用间隔超过这个秒数就算新的一轮
MIN_EVIDENCE = 3          # 至少 3 次证据才提议，避免偶发
MAX_PROPOSALS = 3         # 每次扫描最多出 3 条（提案配额）


# ---------------------------------------------------------------- 基础工具

def _proposal_dir():
    d = os.path.join(dfy_policy.policy_dir(), "proposals")
    os.makedirs(d, exist_ok=True)
    return d


def _logs_dir():
    base = os.environ.get("DFY_DATA_DIR")
    if not base:
        here = os.path.dirname(os.path.abspath(__file__))
        base = os.path.join(os.path.dirname(here), "data")
    return os.path.join(base, "logs")


def _read_rows(days=14):
    files = sorted(glob.glob(os.path.join(_logs_dir(), "tool-audit-*.jsonl")))[-max(1, days):]
    rows = []
    for p in files:
        try:
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except Exception:
                        continue
                    r["_day"] = os.path.basename(p)[len("tool-audit-"):-len(".jsonl")]
                    rows.append(r)
        except Exception:
            continue
    return rows


def _ts(r):
    try:
        return datetime.datetime.strptime(r.get("ts") or "", "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


def _rounds(rows):
    """按时间间隔切轮：同一 src 下，间隔 ≤ ROUND_GAP 归一轮。"""
    out, cur, last = [], [], None
    for r in rows:
        t = _ts(r)
        if t is None:
            continue
        if last is not None and (t - last).total_seconds() > ROUND_GAP:
            if cur:
                out.append(cur)
            cur = []
        cur.append(r)
        last = t
    if cur:
        out.append(cur)
    return out


def _norm(p):
    try:
        return os.path.normcase(os.path.abspath(str(p)))
    except Exception:
        return str(p or "")


def _pid():
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


# ---------------------------------------------------------------- 三类挖掘

def mine_dedupe(rounds):
    hit, samples, chars = 0, [], 0
    for rd in rounds:
        seen = {}
        for r in rd:
            if r.get("tool") != "read_file" or not r.get("ok"):
                continue
            k = _norm((r.get("args") or {}).get("path"))
            if not k:
                continue
            if k in seen:
                hit += 1
                chars += int(r.get("chars") or 0)
                if len(samples) < 5:
                    samples.append({"ts": r.get("ts"), "path": (r.get("args") or {}).get("path")})
            seen[k] = True
    return {"count": hit, "chars": chars, "samples": samples}


def mine_search(rounds):
    hit, samples = 0, []
    for rd in rounds:
        prev = None
        for r in rd:
            if r.get("tool") != "web_search":
                continue
            q = str((r.get("args") or {}).get("query") or "").strip()
            if not q:
                continue
            if prev and difflib.SequenceMatcher(None, q, prev).ratio() >= 0.85:
                hit += 1
                if len(samples) < 5:
                    samples.append({"ts": r.get("ts"), "prev": prev, "query": q})
            prev = q
    return {"count": hit, "samples": samples}


_MISSING_HINTS = ("缺少", "required", "参数", "missing", "缺少参数")


def mine_missing_arg(rounds):
    """同一轮里：工具因缺参失败 → 同工具补参成功。看看它们差哪个键。"""
    hit, samples, keys = 0, [], {}
    for rd in rounds:
        for i, r in enumerate(rd):
            err = str(r.get("error") or "")
            if r.get("ok") or not any(h in err for h in _MISSING_HINTS):
                continue
            tool = r.get("tool")
            base_args = r.get("args") or {}
            for nxt in rd[i + 1:]:
                if nxt.get("tool") != tool or not nxt.get("ok"):
                    continue
                add = [k for k in (nxt.get("args") or {}) if k not in base_args]
                if add:
                    hit += 1
                    for k in add:
                        keys[k] = keys.get(k, 0) + 1
                    if len(samples) < 5:
                        samples.append({"ts": r.get("ts"), "tool": tool, "added": add,
                                        "error": err[:120]})
                break
    return {"count": hit, "keys": keys, "samples": samples}


# ---------------------------------------------------------------- 组装提案

def _base_doc():
    doc = dfy_policy.load()
    return {"rules": [dict(r) for r in (doc.get("rules") or [])],
            "limits": dict(doc.get("limits") or {"max_rules": 24, "max_rules_growth": 0.2})}


def _mk(doc_rules, evidence, note):
    doc = _base_doc()
    doc["rules"] = doc_rules
    doc["note"] = note
    pid = "p-" + _pid()
    item = {
        "id": pid,
        "created_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "note": note,
        "base_version": dfy_policy.active_version(),
        "doc": doc,
        "evidence": evidence,
        "status": "pending",
        "verdict": None,
    }
    ok, err = dfy_policy.validate(doc)
    if not ok:
        item["status"] = "invalid"
        item["verdict"] = {"ok": False, "reason": err}
    return item


def scan(days=14):
    rows = _read_rows(days)
    rounds = _rounds(rows)
    existing = {p.get("type") for p in (dfy_policy.load().get("rules") or [])}
    out = []

    d = mine_dedupe(rounds)
    if d["count"] >= MIN_EVIDENCE and "dedupe_read" not in existing:
        r = _base_doc()["rules"] + [{
            "id": "r-dedupe-read", "type": "dedupe_read", "enabled": True,
            "note": "同一轮重复读同一文件时给一行提示（不删结果、不拦截）",
        }]
        out.append(_mk(r, d, "重复读同一文件 %d 次" % d["count"]))

    s = mine_search(rounds)
    if s["count"] >= MIN_EVIDENCE and "search_repeat" not in existing:
        r = _base_doc()["rules"] + [{
            "id": "r-search-repeat", "type": "search_repeat", "enabled": True,
            "note": "相邻检索词高度相似时提示先看已有结果",
        }]
        out.append(_mk(r, s, "检索关键词近似重复 %d 次" % s["count"]))

    m = mine_missing_arg(rounds)
    if m["count"] >= MIN_EVIDENCE and "param_defaults" not in existing:
        top = sorted((m["keys"] or {}).items(), key=lambda kv: -kv[1])
        if top:
            k = top[0][0]
            r = _default_rules(m, k)
            if r:
                out.append(_mk(r, m, "缺参返工 %d 次，主要缺 %s" % (m["count"], k)))

    out = [x for x in out if x["status"] != "invalid"][:MAX_PROPOSALS]
    for it in out:
        _save(it)
    _write_index()
    return {"rows": len(rows), "rounds": len(rounds), "proposals": out}


def _default_rules(m, key):
    """给缺参返工挑默认值：只挑"填了不会出错"的键。"""
    defaults = {
        "path": "",           # list_dir / open_path 之类：空 = 用工具自己的默认（桌面）
        "query": "",
    }
    if key not in defaults:
        return None
    tool = (m["samples"][0].get("tool") if m["samples"] else "") or ""
    if not tool:
        return None
    return _base_doc()["rules"] + [{
        "id": "r-default-%s" % tool.replace("/", "-"),
        "type": "param_defaults", "tool": tool, "enabled": True,
        "defaults": {key: defaults[key]},
        "note": "%s 缺 %s 时补默认值" % (tool, key),
    }]


def _save(item):
    with open(os.path.join(_proposal_dir(), item["id"] + ".json"), "w", encoding="utf-8") as f:
        json.dump(item, f, ensure_ascii=False, indent=2)


def load_proposals():
    out = []
    for p in sorted(glob.glob(os.path.join(_proposal_dir(), "*.json"))):
        if os.path.basename(p) == "index.json":
            continue
        try:
            with open(p, "r", encoding="utf-8") as f:
                out.append(json.load(f))
        except Exception:
            continue
    return out


def _write_index():
    items = load_proposals()
    with open(os.path.join(_proposal_dir(), "index.json"), "w", encoding="utf-8") as f:
        json.dump({"updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "pending": [x["id"] for x in items if x.get("status") == "pending"],
                   "count": len(items)}, f, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- 应用 / 拒绝

def apply(pid):
    for it in load_proposals():
        if it["id"] != pid:
            continue
        if it.get("status") == "applied":
            return {"ok": False, "error": "这条已经应用过了"}
        ok, err = dfy_policy.validate(it["doc"])
        if not ok:
            return {"ok": False, "error": err}
        ver, err = dfy_policy.new_version(it["doc"], by="proposer", note=it.get("note") or "")
        if ver is None:
            return {"ok": False, "error": err}
        it["status"] = "applied"
        it["applied_version"] = ver
        _save(it)
        _write_index()
        return {"ok": True, "version": ver}
    return {"ok": False, "error": "没有这条提案：%s" % pid}


def reject(pid, reason=""):
    for it in load_proposals():
        if it["id"] != pid:
            continue
        it["status"] = "rejected"
        it["reject_reason"] = reason
        _save(it)
        _write_index()
        return {"ok": True}
    return {"ok": False, "error": "没有这条提案：%s" % pid}


# ---------------------------------------------------------------- 报告页

def report_html():
    st = dfy_policy.status()
    items = load_proposals()
    rows = []
    for it in sorted(items, key=lambda x: x.get("created_at") or "", reverse=True):
        ev = it.get("evidence") or {}
        verdict = it.get("verdict") or {}
        rules = (it.get("doc") or {}).get("rules") or []
        names = "<br>".join(html.escape("%s（%s）" % (r.get("id"), r.get("type"))) for r in rules)
        rows.append(
            "<tr><td class='mono'>%s</td><td>%s</td><td>%s</td><td>%s</td>"
            "<td class='mono'>%s</td><td>%s</td></tr>" % (
                html.escape(it["id"]), html.escape(it.get("created_at") or ""),
                html.escape(it.get("note") or ""),
                html.escape(it.get("status") or ""),
                ("pass" if verdict.get("ok") else ("fail: " + str(verdict.get("reason") or "")
                                                   if verdict else "未回放")),
                names))
    doc = dfy_policy.load()
    rule_rows = "".join(
        "<li><code>%s</code> · %s · %s</li>" % (
            html.escape(str(r.get("id"))), html.escape(str(r.get("type"))),
            html.escape(str(r.get("note") or "")))
        for r in (doc.get("rules") or []))
    body = """<!doctype html><meta charset="utf-8"><title>大肥鱼 · 策略自改进</title>
<style>
body{background:#0f1115;color:#dfe3ea;font:14px/1.6 "Microsoft YaHei",system-ui;margin:0;padding:24px}
h1{font-size:18px;margin:0 0 4px} .sub{color:#8b93a1;margin-bottom:18px}
.card{background:#161a21;border:1px solid #232a35;border-radius:10px;padding:14px 16px;margin-bottom:16px}
table{border-collapse:collapse;width:100%%} th,td{border-bottom:1px solid #232a35;padding:8px 6px;text-align:left;vertical-align:top}
th{color:#8b93a1;font-weight:500;font-size:12px} .mono{font-family:Consolas,monospace;font-size:12px}
.ok{color:#7ee787} .warn{color:#f0b429} code{background:#0b0e13;padding:1px 5px;border-radius:4px}
</style>
<h1>策略自改进 · 只读报告</h1>
<div class="sub">策略版本 v%d · 规则 %d 条 · kill switch %s · 目录 <code>%s</code></div>
<div class="card"><b>当前生效规则</b><ul>%s</ul></div>
<div class="card"><b>提案</b>
<table><tr><th>id</th><th>时间</th><th>说明</th><th>状态</th><th>回放</th><th>规则</th></tr>%s</table>
</div>
<div class="sub">生成于 %s。应用/回滚请用 <code>python dfy_policy_proposer.py apply &lt;id&gt;</code> 或主程序 API，本页只读。</div>
""" % (
        int(doc.get("version") or 0), len(doc.get("rules") or []),
        "<span class='ok'>开</span>" if st["enabled"] else "<span class='warn'>关</span>",
        html.escape(st["dir"]), rule_rows or "<li>（空）</li>",
        "".join(rows) or "<tr><td colspan='6'>（还没有提案）</td></tr>",
        datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    path = os.path.join(dfy_policy.policy_dir(), "report.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="大肥鱼策略提案器")
    ap.add_argument("cmd", choices=["scan", "list", "report", "apply", "reject", "rollback", "status"])
    ap.add_argument("arg", nargs="?")
    ap.add_argument("--days", type=int, default=14)
    a = ap.parse_args(argv)

    if a.cmd == "scan":
        r = scan(a.days)
        print(json.dumps({"rows": r["rows"], "rounds": r["rounds"],
                          "proposals": [{"id": x["id"], "status": x["status"],
                                         "note": x["note"],
                                         "verdict": x["verdict"]} for x in r["proposals"]]},
                         ensure_ascii=False, indent=2))
        print(report_html())
    elif a.cmd == "list":
        for it in load_proposals():
            print("%s  %-9s %s" % (it["id"], it.get("status"), it.get("note") or ""))
    elif a.cmd == "report":
        print(report_html())
    elif a.cmd == "apply":
        print(apply(a.arg or ""))
    elif a.cmd == "reject":
        print(reject(a.arg or ""))
    elif a.cmd == "rollback":
        print(dfy_policy.rollback(int(a.arg) if a.arg else None))
    else:
        print(json.dumps(dfy_policy.status(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()