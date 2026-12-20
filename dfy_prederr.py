# -*- coding: utf-8 -*-
"""预测误差驱动显著性（类脑四期 P1，预测编码 Friston 思想的极简版）。

大脑对「和平时不一样」的东西更敏感：先维护每个信号的常态基线（EWMA 均值/方差），
新观测偏离基线越多（z 越大），给显著性的加成越高；同时把新观测写回基线（在线适应）。
文件：<DFY_DATA_DIR>/prederr.json = {"signals": {key: {mean, var, n, at}}}
对外：
  observe(key, value, alpha=0.25)          更新基线，返回本次 z 与 boost
  deviation(key, value)                    只算不更新（z 上限 6）
  urgency_boost(key, value, ...)           1.0 ~ 1.3 的显著性乘数
  observe_boost(key, value, ...)           先算 boost 再更新基线（给 watcher 用）
纯标准库；任何异常都退化为 z=0 / boost=1.0，不影响主流程。
"""
import json
import math
import os
import time

DEFAULT_ALPHA = 0.25
Z_CAP = 6.0
BOOST_K = 0.12
BOOST_MAX = 0.30
Z_MIN = 1.5


def _path():
    return os.path.join(os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu_v2\data", "prederr.json")


def _load():
    try:
        with open(_path(), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("signals"), dict):
            return d
    except Exception:
        pass
    return {"signals": {}}


def _save(d):
    try:
        p = _path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp.%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except Exception:
        pass


def _stat(d, key):
    s = (d.get("signals") or {}).get(str(key))
    if not isinstance(s, dict):
        return None
    try:
        return {"mean": float(s.get("mean")), "var": max(0.0, float(s.get("var") or 0.0)),
                "n": int(s.get("n") or 0), "at": float(s.get("at") or 0)}
    except Exception:
        return None


def deviation(key, value, d=None):
    """z = |value - mean| / sqrt(var + eps)，上限 Z_CAP；样本不足/异常返回 0。"""
    try:
        d = d if isinstance(d, dict) else _load()
        st = _stat(d, key)
        if not st or st["n"] < 3:
            return 0.0
        v = float(value)
        sd = math.sqrt(st["var"] + 1e-3)
        return min(Z_CAP, abs(v - st["mean"]) / sd)
    except Exception:
        return 0.0


def boost_from_z(z, z_min=Z_MIN, k=BOOST_K, max_boost=BOOST_MAX):
    try:
        return round(1.0 + max(0.0, min(float(max_boost), (float(z) - float(z_min)) * float(k))), 3)
    except Exception:
        return 1.0


def urgency_boost(key, value, z_min=Z_MIN, k=BOOST_K, max_boost=BOOST_MAX):
    return boost_from_z(deviation(key, value), z_min=z_min, k=k, max_boost=max_boost)


def observe(key, value, alpha=DEFAULT_ALPHA, now=None):
    """EWMA 均值/方差更新；返回 {"z","boost","mean","n"}。"""
    try:
        v = float(value)
        a = max(0.01, min(1.0, float(alpha)))
        d = _load()
        st = _stat(d, key)
        z = deviation(key, v, d)
        if not st:
            st = {"mean": v, "var": 0.0, "n": 1, "at": float(now or time.time())}
        else:
            diff = v - st["mean"]
            st["mean"] = st["mean"] + a * diff
            st["var"] = (1 - a) * (st["var"] + a * diff * diff)
            st["n"] = st["n"] + 1
            st["at"] = float(now or time.time())
        d.setdefault("signals", {})[str(key)] = st
        # 控制文件大小
        if len(d["signals"]) > 60:
            keep = sorted(d["signals"].items(), key=lambda kv: float((kv[1] or {}).get("at") or 0), reverse=True)[:50]
            d["signals"] = dict(keep)
        _save(d)
        return {"z": round(z, 3), "boost": boost_from_z(z), "mean": round(st["mean"], 4), "n": st["n"]}
    except Exception:
        return {"z": 0.0, "boost": 1.0, "mean": None, "n": 0}


def observe_boost(key, value, alpha=DEFAULT_ALPHA, now=None, **kw):
    """先按旧基线算 boost，再更新基线（本次异常不会被自己稀释）。"""
    try:
        z = deviation(key, value)
        b = boost_from_z(z, **{k: v for k, v in kw.items() if k in ("z_min", "k", "max_boost")})
        observe(key, value, alpha=alpha, now=now)
        return {"z": round(z, 3), "boost": b}
    except Exception:
        return {"z": 0.0, "boost": 1.0}


def _selftest():
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="prederr_st_")
    old = os.environ.get("DFY_DATA_DIR")
    os.environ["DFY_DATA_DIR"] = tmp
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:200])))
        if not cond:
            ok = False

    try:
        for i in range(12):
            r = observe("idle_min", 30 + (i % 2) * 0.5)
        chk("baseline learned", abs(r["mean"] - 30.25) < 1.0 and r["n"] == 12, r)
        chk("normal value -> boost 1.0", urgency_boost("idle_min", 30.5) == 1.0, urgency_boost("idle_min", 30.5))
        b = urgency_boost("idle_min", 90)
        chk("outlier -> boost > 1 and <= 1.3", 1.0 < b <= 1.3, b)
        chk("missing key -> 1.0", urgency_boost("nope", 5) == 1.0)
        chk("deviation capped at 6", deviation("idle_min", 1e6) <= 6.0)
        ob = observe_boost("idle_min", 90)
        chk("observe_boost uses old baseline", ob["boost"] > 1.0 and ob["z"] >= 1.5, ob)
        chk("file written", os.path.exists(_path()))
        chk("boost_from_z clamp", boost_from_z(99) == 1.3 and boost_from_z(0) == 1.0)
    except Exception as e:
        chk("no exception", False, repr(e))
    finally:
        if old is None:
            os.environ.pop("DFY_DATA_DIR", None)
        else:
            os.environ["DFY_DATA_DIR"] = old
        shutil.rmtree(tmp, ignore_errors=True)
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("usage: dfy_prederr.py --selftest")