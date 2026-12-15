# -*- coding: utf-8 -*-
"""策略提案的离线核对（规则级回放，不是模型级双跑）。

说清楚它的能力边界
------------------
真正的"旧策略 vs 新策略各跑一遍"要重放模型请求，成本和副作用都大，属于第二期。
这一版做的是**规则级核对**：把提案要治的那个毛病，在另一个时间窗口的审计日志里
重新数一遍，回答三个问题——

1. 这个毛病在窗口里还出现吗？（出现 0 次 → 提案没价值，拒）
2. 出现次数够不够撑起一条常驻规则？（少于阈值 → 证据不足）
3. 治它能省多少？（重复读的字数 / 冗余检索次数）

核不过的提案不会自动变灰，只写 verdict，最终仍由人点应用。

用法
----
    python dfy_policy_replay.py <proposal_id> [--days 3]
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dfy_policy
import dfy_policy_proposer as P

MIN_HITS = 2          # 窗口复核：至少还出现 2 次


def check(proposal, days=3):
    """返回 {"ok":bool,"reason":str,"hits":int,"saved_chars":int}。"""
    doc = proposal.get("doc") or {}
    types = [r.get("type") for r in (doc.get("rules") or [])]
    if not types:
        return {"ok": False, "reason": "提案里没有规则", "hits": 0, "saved_chars": 0}
    rows = P._read_rows(days)
    if not rows:
        return {"ok": False, "reason": "窗口内没有审计数据，无法核对", "hits": 0, "saved_chars": 0}
    rounds = P._rounds(rows)

    hits, saved = 0, 0
    if "dedupe_read" in types:
        d = P.mine_dedupe(rounds)
        hits += d["count"]
        saved += int(d.get("chars") or 0)
    if "search_repeat" in types:
        s = P.mine_search(rounds)
        hits += s["count"]
    if "param_defaults" in types:
        m = P.mine_missing_arg(rounds)
        hits += m["count"]

    if hits < MIN_HITS:
        return {"ok": False,
                "reason": "窗口复核：近 %d 天只出现 %d 次（阈值 %d），证据不足" % (days, hits, MIN_HITS),
                "hits": hits, "saved_chars": saved}
    ok, err = dfy_policy.validate(doc)
    if not ok:
        return {"ok": False, "reason": "边界校验未过：%s" % err, "hits": hits, "saved_chars": saved}
    return {"ok": True, "reason": "窗口复核通过：%d 次证据，可省约 %d 字" % (hits, saved),
            "hits": hits, "saved_chars": saved}


def verify(pid, days=3):
    for it in P.load_proposals():
        if it["id"] != pid:
            continue
        v = check(it, days)
        it["verdict"] = v
        if v["ok"] and it.get("status") == "pending":
            it["status"] = "verified"
        P._save(it)
        P._write_index()
        return {"id": pid, "verdict": v}
    return {"id": pid, "verdict": {"ok": False, "reason": "没有这条提案"}}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("pid")
    ap.add_argument("--days", type=int, default=3)
    a = ap.parse_args()
    print(json.dumps(verify(a.pid, a.days), ensure_ascii=False, indent=2))
    print(P.report_html())