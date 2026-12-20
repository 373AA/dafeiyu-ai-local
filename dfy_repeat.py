# -*- coding: utf-8 -*-
"""重复 n-gram 早停（类脑四期 P0）：检测思考/回答里同一段连续复读，提前截断省 token。

云端模型没有 Basalt 的 thinking-loop-tokens 保护，长思考偶尔会陷入
「同一句再来一遍」的死循环。这里给流式回调与最终文本各一个检测器：
  find_repeat_tail(text, times=3, max_period=40) -> (start, period) | None
  find_repeat_any(text, times=3, max_period=40)  -> (start, period) | None
  check_repeat(text, ...) -> {"repeat": bool, "start": int, "period": int, "trimmed": str}
判定口径：某段长度 p（1..max_period）的子串连续出现 times 次（不重叠、逐字相等）。
纯标准库、纯函数。
"""


def find_repeat_tail(text, times=3, max_period=40):
    """只看结尾：结尾正好是 unit * times 时返回 (起点, p)，否则 None。"""
    s = str(text or "")
    times = max(2, int(times))
    maxp = min(int(max_period), len(s) // times)
    for p in range(1, maxp + 1):
        unit = s[-p:]
        if unit * times == s[-p * times:]:
            return (len(s) - p * times, p)
    return None


def find_repeat_any(text, times=3, max_period=40):
    """全文扫描：最早出现的连续复读起点 (start, p)，没有返回 None。"""
    s = str(text or "")
    times = max(2, int(times))
    maxp = min(int(max_period), len(s) // times)
    for p in range(1, maxp + 1):
        block = p * times
        for i in range(0, len(s) - block + 1):
            unit = s[i:i + p]
            if not unit.strip():
                if unit * times == s[i:i + block]:
                    return (i, p)
                continue
            if unit * times == s[i:i + block]:
                return (i, p)
    return None


def check_repeat(text, times=3, max_period=40, tail_only=False):
    hit = (find_repeat_tail if tail_only else find_repeat_any)(text, times=times, max_period=max_period)
    if not hit:
        return {"repeat": False, "start": -1, "period": 0, "trimmed": str(text or "")}
    st, p = hit
    return {"repeat": True, "start": st, "period": p, "trimmed": str(text or "")[:st]}


def _selftest():
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:200])))
        if not cond:
            ok = False

    try:
        chk("normal text no repeat", check_repeat("这是一段完全正常的回答，没有复读现象。")["repeat"] is False)
        r = check_repeat("我先想一想。" + "循环一下" * 4 + "然后继续")
        chk("chinese phrase repeated detected", r["repeat"] is True and r["trimmed"] == "我先想一想。", r)
        r = check_repeat("abcabcabc")
        chk("abc x3 detected with p=3", r["repeat"] is True and r["period"] == 3 and r["trimmed"] == "", r)
        r = check_repeat("hello world. " * 2, times=3)
        chk("two repeats not enough for times=3", r["repeat"] is False, r)
        t = "好的" + "1234567890" * 3
        chk("tail detector", find_repeat_tail(t) == (2, 10), find_repeat_tail(t))
        chk("tail detector ignores middle repeat", find_repeat_tail("xyz" * 3 + "结尾不同") is None)
        chk("empty safe", check_repeat("")["repeat"] is False and check_repeat(None)["repeat"] is False)
        chk("trimmed keeps prefix only", check_repeat("前言" + "重复台词" * 3)["trimmed"] == "前言")
    except Exception as e:
        chk("no exception", False, repr(e))
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("usage: dfy_repeat.py --selftest")