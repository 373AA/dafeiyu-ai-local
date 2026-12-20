# -*- coding: utf-8 -*-
"""轻量树搜索 / 计划择优（类脑四期 P1，ToT/beam-search 极简版）。

不绑模型：调用方注入 expand_fn(node, depth) -> [child,...] 与 score_fn(node) -> float，
按束宽 width 逐层展开、打分、保留前 width 个，最后返回全局最高分的节点与路径。
成本可控（最多 width*expand 次），适合「关键任务先出 2~3 条计划再选优」；
未自动接进 DSH 工作内核（内核没有中途换计划的协议），按需在调用方使用。
纯标准库。
"""


def search(root, expand_fn, score_fn, width=2, max_depth=2, max_expansions=24):
    """束搜索：返回 {"best","score","visited","expansions","trace"}；异常节点自动跳过。"""
    width = max(1, int(width))
    max_depth = max(0, int(max_depth))
    best, best_s = root, None
    try:
        best_s = float(score_fn(root))
    except Exception:
        best_s = -1e9
    trace = [{"depth": 0, "nodes": 1, "best": best_s}]
    frontier = [(root, [root])]
    visited, expansions = 1, 0
    for d in range(1, max_depth + 1):
        cands = []
        for node, path in frontier:
            if expansions >= int(max_expansions):
                break
            try:
                kids = list(expand_fn(node, d - 1) or [])
            except Exception:
                kids = []
            expansions += 1
            for k in kids:
                if expansions > int(max_expansions) * 4:
                    break
                visited += 1
                try:
                    s = float(score_fn(k))
                except Exception:
                    continue
                cands.append((s, k, path + [k]))
                if s > best_s:
                    best, best_s = k, s
        if not cands:
            break
        cands.sort(key=lambda x: -x[0])
        frontier = [(k, p) for _, k, p in cands[:width]]
        trace.append({"depth": d, "nodes": len(cands), "best": round(cands[0][0], 4)})
    return {"best": best, "score": None if best_s == -1e9 else round(best_s, 4),
            "visited": visited, "expansions": expansions, "trace": trace}


def _selftest():
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:200])))
        if not cond:
            ok = False

    try:
        tree = {"root": ["A", "B"], "A": ["A1", "A2"], "B": ["B1", "B2"]}
        scores = {"root": 0.1, "A": 0.4, "B": 0.6, "A1": 0.2, "A2": 0.5, "B1": 0.9, "B2": 0.3}
        r = search("root", lambda n, d: tree.get(n, []), lambda n: scores.get(n, 0), width=1, max_depth=2)
        chk("beam width 1 follows B -> B1 (best 0.9)", r["best"] == "B1" and r["score"] == 0.9, r)
        r2 = search("root", lambda n, d: tree.get(n, []), lambda n: scores.get(n, 0), width=2, max_depth=2)
        chk("beam width 2 visits all", r2["visited"] == 7 and r2["best"] == "B1", r2)
        chk("depth 0 returns root", search("root", lambda n, d: [], lambda n: 0.5, max_depth=0)["best"] == "root")
        r3 = search("root", lambda n, d: (_ for _ in ()).throw(RuntimeError("x")), lambda n: 0.2, max_depth=2)
        chk("expand error tolerated", r3["best"] == "root" and r3["score"] == 0.2, r3)
    except Exception as e:
        chk("no exception", False, repr(e))
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("usage: dfy_tot.py --selftest")