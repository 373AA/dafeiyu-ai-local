# -*- coding: utf-8 -*-
"""资料库检索评测：Recall@5 / MRR / P95 延迟。

用法：
  G:\\dafeiyu_v2\\venv\\Scripts\\python.exe G:\\dafeiyu_v2\\tools\\lib_eval.py [-v] [--json out.json]
评测集：G:\\dafeiyu_v2\\tools\\lib_eval_set.json（改索引/分块/融合前后各跑一遍对比）。
"""
import json
import os
import sys
import time

SRC = r"E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local"
SET_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib_eval_set.json")
os.environ.setdefault("DFY_DATA_DIR", r"G:\dafeiyu_v2\data")
sys.path.insert(0, SRC)

import dfy_library as L  # noqa: E402


def pct(vals, p):
    if not vals:
        return 0.0
    s = sorted(vals)
    k = max(0, min(len(s) - 1, int(round((p / 100.0) * (len(s) - 1)))))
    return float(s[k])


def main():
    verbose = "-v" in sys.argv
    out_json = None
    if "--json" in sys.argv:
        i = sys.argv.index("--json")
        if i + 1 < len(sys.argv):
            out_json = sys.argv[i + 1]
    with open(SET_PATH, "r", encoding="utf-8") as f:
        items = json.load(f)
    # 先同步一次，保证索引与库一致
    try:
        L.sync_index(with_vec=False)
    except Exception:
        pass
    recalls, rrs, lats, miss = [], [], [], []
    for it in items:
        t0 = time.time()
        r = L.search(it["q"], top=5)
        dt = (time.time() - t0) * 1000.0
        lats.append(dt)
        hits = (r.get("hits") or []) if r.get("ok") else []
        rels = [h.get("rel") for h in hits]
        gold = it.get("gold") or []
        found = 0
        first_rank = 0
        for g in gold:
            rr = 0
            for idx, rel in enumerate(rels):
                if rel == g:
                    rr = idx + 1
                    break
            if rr:
                found += 1
                if first_rank == 0 or rr < first_rank:
                    first_rank = rr
        rec = (found / float(len(gold))) if gold else 0.0
        rr = (1.0 / first_rank) if first_rank else 0.0
        recalls.append(rec)
        rrs.append(rr)
        if rec < 1.0:
            miss.append({"id": it.get("id"), "q": it["q"], "gold": gold, "got": rels[:5],
                         "mode": r.get("mode")})
        if verbose:
            print("%2s [%s] rec=%.2f rr=%.2f %.0fms mode=%s  %s" % (
                it.get("id"), it.get("type", ""), rec, rr, dt, r.get("mode"), it["q"][:40]))
    n = len(items)
    summary = {
        "items": n,
        "recall@5": round(sum(recalls) / n, 4) if n else 0,
        "mrr": round(sum(rrs) / n, 4) if n else 0,
        "p50_ms": round(pct(lats, 50), 1),
        "p95_ms": round(pct(lats, 95), 1),
        "miss": len(miss),
        "index": {k: v for k, v in (L.index_status() or {}).items()
                  if k in ("files", "chunks", "vecs", "mode", "schema")},
    }
    print(json.dumps(summary, ensure_ascii=False))
    if miss and verbose:
        print("--- misses ---")
        for m in miss:
            print("  ", m)
    if out_json:
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump({"summary": summary, "details": miss}, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()