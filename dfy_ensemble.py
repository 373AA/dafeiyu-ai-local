# -*- coding: utf-8 -*-
"""多候选择优与审稿闭环（类脑四期 P1）：Best-of-N / Self-consistency 与 critic-debate 的轻量库。

都是「调用方注入生成函数」的纯逻辑，不绑任何模型、不自动接线（成本 ×N，按需在关键产出处调）：
  best_of_n(gen_fn, score_fn=None, n=3)       抽 n 次，按 score_fn 取最高（默认：非空/长度适中/无错误前缀）
  critic_review(draft, critic_fn, revise_fn, rounds=1)   审稿→修订 最多 rounds 轮，审稿说通过即停
纯标准库。
"""


def default_score(text):
    s = str(text or "").strip()
    if not s:
        return -1.0
    sc = 0.0
    n = len(s)
    if 60 <= n <= 4000:
        sc += 1.0
    elif n < 60:
        sc += n / 60.0
    else:
        sc += max(0.3, 4000.0 / n)
    low = s.lower()
    if low.startswith(("error", "traceback", "[工具出错]", "抱歉")):
        sc -= 0.8
    sc += min(0.5, len(set(s)) / 200.0)      # 字符多样性略加分，压低复读
    return round(sc, 4)


def best_of_n(gen_fn, score_fn=None, n=3):
    """调 gen_fn(i) n 次，返回 {"best","index","scores","ok_n"}；全部失败返回 best=None。"""
    score_fn = score_fn or default_score
    cands, scores = [], []
    for i in range(max(1, int(n))):
        try:
            out = gen_fn(i)
        except Exception as e:
            out = None
            _ = e
        cands.append(out)
        try:
            scores.append(float(score_fn(out)) if out is not None else -9.0)
        except Exception:
            scores.append(-9.0)
    best_i, best_s = -1, -1e9
    for i, s in enumerate(scores):
        if cands[i] is not None and s > best_s:
            best_i, best_s = i, s
    return {"best": cands[best_i] if best_i >= 0 else None, "index": best_i,
            "scores": scores, "ok_n": len([c for c in cands if c is not None])}


_PASS_WORDS = ("通过", "没问题", "无需修改", "没有意见", "looks good", "lgtm", "pass")


def critic_review(draft, critic_fn, revise_fn, rounds=1, max_rounds=3):
    """审稿-修订闭环：critic_fn(draft) -> 意见文本；revise_fn(draft, 意见) -> 新稿。
    意见为空/明确通过/调用失败即停。返回 {"draft","rounds":[{critique,changed}],"stopped"}。"""
    cur = draft
    log = []
    stopped = "max_rounds"
    for r in range(max(1, min(int(max_rounds), int(rounds)))):
        try:
            crit = str(critic_fn(cur) or "").strip()
        except Exception as e:
            log.append({"critique": "critic_error: %s" % e, "changed": False})
            stopped = "critic_error"
            break
        low = crit.lower()
        if not crit or any(w in low for w in _PASS_WORDS):
            log.append({"critique": crit, "changed": False})
            stopped = "passed"
            break
        try:
            new = revise_fn(cur, crit)
        except Exception as e:
            log.append({"critique": crit, "changed": False, "error": str(e)})
            stopped = "revise_error"
            break
        changed = new is not None and str(new).strip() != str(cur).strip()
        if changed:
            cur = new
        log.append({"critique": crit, "changed": bool(changed)})
        if not changed:
            stopped = "unchanged"
            break
    return {"draft": cur, "rounds": log, "stopped": stopped}


def _selftest():
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:200])))
        if not cond:
            ok = False

    try:
        outs = ["短", "这是一段完整且合理的回答，包含结论、理由和下一步建议，用来验证 Best-of-N 会挑中它。", "error: 出错了"]
        r = best_of_n(lambda i: outs[i], n=3)
        chk("best_of_n picks best", r["best"] == outs[1] and r["index"] == 1 and r["ok_n"] == 3, r)
        r2 = best_of_n(lambda i: (_ for _ in ()).throw(RuntimeError("x")) if i == 0 else "ok-%d" % i, n=2)
        chk("best_of_n tolerates failures", r2["ok_n"] == 1 and r2["best"] == "ok-1", r2)
        chk("default_score penalizes error prefix", default_score("error: bad") < default_score("正常的一段回答内容，长度适中，包含结论与理由，可以交付使用。"))
        # critic: 第一轮提意见 → 修订；第二轮通过
        calls = {"n": 0}

        def critic(d):
            calls["n"] += 1
            return "通过" if "已修订" in d else "缺少例子，请补充"

        rr = critic_review("初稿", critic, lambda d, c: d + "（已修订）", rounds=2)
        chk("critic_review revises then passes", rr["draft"] == "初稿（已修订）" and rr["stopped"] == "passed" and len(rr["rounds"]) == 2, rr)
        rr2 = critic_review("完美稿", lambda d: "LGTM", lambda d, c: d, rounds=2)
        chk("critic_review stops immediately on pass", rr2["stopped"] == "passed" and len(rr2["rounds"]) == 1 and rr2["draft"] == "完美稿", rr2)
    except Exception as e:
        chk("no exception", False, repr(e))
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("usage: dfy_ensemble.py --selftest")