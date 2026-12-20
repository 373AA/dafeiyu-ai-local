# -*- coding: utf-8 -*-
"""指数退避 + 全抖动（类脑四期 P0）：重试前等待时间 = U(0, min(cap, base * 2^attempt))。

全抖动（AWS Architecture Blog "Exponential Backoff and Jitter" 的 Full Jitter）：
平均等待只有上限的一半，且并发重试不会同时撞在一瞬间；有上游 Retry-After 且 ≤ 上限时优先听它的。
纯标准库；delay() 只算不睡，调用方自己 sleep（同步/异步通用）。
"""
import random

BASE = 0.5
CAP = 8.0
MAX_ATTEMPT = 10


def delay(attempt, base=BASE, cap=CAP, rng=None):
    """第 attempt 次失败后（0 起）应等多少秒：U(0, min(cap, base*2^attempt))。"""
    try:
        a = max(0, min(MAX_ATTEMPT, int(attempt)))
        b = max(0.01, float(base))
        c = max(b, float(cap))
        hi = min(c, b * (2 ** a))
        r = rng if rng is not None else random
        return round(float(r.uniform(0, hi)), 3)
    except Exception:
        return 0.0


def delay_after(attempt, retry_after=None, base=BASE, cap=CAP, rng=None, ra_cap=8.0):
    """失败后的等待：上游给了合理的 Retry-After（0 < x <= ra_cap）就听它的，否则全抖动。"""
    try:
        if isinstance(retry_after, (int, float)) and 0 < float(retry_after) <= float(ra_cap):
            return float(retry_after)
    except Exception:
        pass
    return delay(attempt, base=base, cap=cap, rng=rng)


def retry_call(fn, attempts=3, base=BASE, cap=CAP, sleep=None, on_retry=None,
               retry_if=None, rng=None):
    """同步重试包装：fn() 抛异常且 retry_if(e) 为真时退避重试，最多 attempts 次。"""
    import time as _t
    sleep = sleep or _t.sleep
    last = None
    for i in range(max(1, int(attempts))):
        try:
            return {"ok": True, "value": fn(), "attempts": i + 1}
        except Exception as e:
            last = e
            if retry_if is not None:
                try:
                    if not retry_if(e):
                        break
                except Exception:
                    pass
            if i >= int(attempts) - 1:
                break
            w = delay(i, base=base, cap=cap, rng=rng)
            if on_retry:
                try:
                    on_retry(i, w, e)
                except Exception:
                    pass
            sleep(w)
    return {"ok": False, "error": "%s: %s" % (type(last).__name__, last), "attempts": i + 1}


def _selftest():
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:200])))
        if not cond:
            ok = False

    class _R:
        def __init__(self, v):
            self.v = v

        def uniform(self, a, b):
            return b if self.v else a

    try:
        chk("attempt0 in [0,base]", delay(0, base=0.5, cap=8, rng=_R(1)) == 0.5 and delay(0, base=0.5, cap=8, rng=_R(0)) == 0.0)
        chk("doubling: att2 hi=2.0", delay(2, base=0.5, cap=8, rng=_R(1)) == 2.0)
        chk("cap honored at att9", delay(9, base=0.5, cap=8, rng=_R(1)) == 8.0)
        many = [delay(i, base=0.5, cap=8) for i in range(200)]
        chk("jitter spread within bounds", all(0 <= x <= 8 for x in many) and len(set(many)) > 30 and 1.0 < sum(many) / len(many) < 5.0,
            round(sum(many) / len(many), 3))
        chk("retry_after respected", delay_after(0, 2.5, base=1.5) == 2.5)
        chk("bad retry_after ignored", 0 <= delay_after(0, 99, base=1.5, cap=8, rng=_R(1)) <= 1.5)
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] < 3:
                raise RuntimeError("boom")
            return "ok"

        waits = []
        r = retry_call(flaky, attempts=3, sleep=waits.append, rng=_R(1))
        chk("retry_call succeeds on 3rd", r["ok"] and r["value"] == "ok" and r["attempts"] == 3 and len(waits) == 2,
            (r, waits))
        r2 = retry_call(lambda: (_ for _ in ()).throw(ValueError("x")), attempts=2, sleep=lambda s: None, rng=_R(1))
        chk("retry_call gives up", r2["ok"] is False and "ValueError" in r2["error"] and r2["attempts"] == 2, r2)
    except Exception as e:
        chk("no exception", False, repr(e))
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("usage: dfy_backoff.py --selftest")