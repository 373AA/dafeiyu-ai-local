# -*- coding: utf-8 -*-
"""语义缓存（类脑四期 P1）：相似问法直接复用检索结果，省一次外网检索/改写。

不是向量缓存：用字符 bigram Jaccard（与项目里其它去重同口径）+ 阈值（默认 0.86）
判断「问的是不是同一件事」，带 TTL、按 scope 隔离、LRU 上限。文件：
  <DFY_DATA_DIR>/semcache.json = {"entries": [{q, v, scope, ts, ttl, hits}]}
对外：get(query, scope, now, threshold) / put(query, value, scope, ttl) / clear(scope) / stats()
纯标准库；任何异常都按未命中处理。
"""
import json
import os
import re
import time

DEFAULT_TTL = 6 * 3600
DEFAULT_THRESHOLD = 0.86
MAX_ENTRIES = 300
_STRIP = re.compile(r"[\s，。,.!！?？、;；:：\"'“”‘’（）()\[\]【】「」《》]+")


def _path():
    return os.path.join(os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu_v2\data", "semcache.json")


def _norm(s):
    return _STRIP.sub("", str(s or "").lower())


def _grams(s):
    s = _norm(s)
    if len(s) < 2:
        return set([s]) if s else set()
    return set(s[i:i + 2] for i in range(len(s) - 1))


def sim(a, b):
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    inter = len(ga & gb)
    return inter / float(len(ga) + len(gb) - inter)


def _load():
    try:
        with open(_path(), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("entries"), list):
            return d
    except Exception:
        pass
    return {"entries": []}


def _save(d):
    try:
        p = _path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp.%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:
        pass


def get(query, scope="search", now=None, threshold=DEFAULT_THRESHOLD):
    """命中返回 {"value","sim","age_s","q"}，否则 None；过期条顺手清掉。"""
    try:
        now = float(now) if now is not None else time.time()
        d = _load()
        best, best_s, alive = None, 0.0, []
        for e in d["entries"]:
            if not isinstance(e, dict):
                continue
            ts = float(e.get("ts") or 0)
            ttl = float(e.get("ttl") or DEFAULT_TTL)
            if now - ts > ttl:
                continue
            alive.append(e)
            if e.get("scope") != scope:
                continue
            s = sim(query, e.get("q") or "")
            if s >= float(threshold) and s > best_s:
                best, best_s = e, s
        if len(alive) != len(d["entries"]):
            d["entries"] = alive
            _save(d)
        if not best:
            return None
        return {"value": best.get("v"), "sim": round(best_s, 3), "age_s": int(now - float(best.get("ts") or 0)),
                "q": best.get("q")}
    except Exception:
        return None


def put(query, value, scope="search", ttl=DEFAULT_TTL, now=None):
    try:
        now = float(now) if now is not None else time.time()
        q = str(query or "").strip()
        if not q or value is None:
            return {"ok": False, "error": "empty"}
        d = _load()
        cur = [e for e in d["entries"] if not (e.get("scope") == scope and _norm(e.get("q")) == _norm(q))]
        cur = [e for e in cur if now - float(e.get("ts") or 0) <= float(e.get("ttl") or DEFAULT_TTL)]
        cur.insert(0, {"q": q, "v": value, "scope": scope, "ts": now, "ttl": float(ttl), "hits": 0})
        d["entries"] = cur[:MAX_ENTRIES]
        _save(d)
        return {"ok": True, "n": len(d["entries"])}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def clear(scope=None):
    try:
        if scope is None:
            _save({"entries": []})
        else:
            d = _load()
            d["entries"] = [e for e in d["entries"] if e.get("scope") != scope]
            _save(d)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def stats(now=None):
    try:
        now = float(now) if now is not None else time.time()
        d = _load()
        live = [e for e in d["entries"] if now - float(e.get("ts") or 0) <= float(e.get("ttl") or DEFAULT_TTL)]
        return {"entries": len(d["entries"]), "alive": len(live),
                "scopes": sorted(set(str(e.get("scope")) for e in live))}
    except Exception:
        return {"entries": 0, "alive": 0, "scopes": []}


def _selftest():
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="semcache_st_")
    old = os.environ.get("DFY_DATA_DIR")
    os.environ["DFY_DATA_DIR"] = tmp
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:200])))
        if not cond:
            ok = False

    try:
        now = 1000000.0
        chk("miss empty", get("广州天气怎么样", now=now) is None)
        put("广州今天天气怎么样？", {"hits": [1, 2]}, scope="search", ttl=3600, now=now)
        hit = get("广州今天天气怎么样", now=now + 10)
        chk("near-identical query hits", hit is not None and hit["value"] == {"hits": [1, 2]} and hit["sim"] >= 0.86, hit)
        chk("different query misses", get("Revit 二次开发入门", now=now + 10) is None)
        chk("expired misses", get("广州今天天气怎么样？", now=now + 4000) is None)
        chk("scope isolated", get("广州今天天气怎么样？", scope="assoc", now=now + 10) is None)
        put("广州今天天气怎么样？", {"hits": [3]}, scope="search", ttl=3600, now=now + 20)
        chk("overwrite same query", get("广州今天天气怎么样", now=now + 25)["value"] == {"hits": [3]})
        chk("stats alive", stats(now=now + 25)["alive"] == 1, stats(now=now + 25))
        clear("search")
        chk("clear scope", stats(now=now + 25)["alive"] == 0)
        put("a" * 5, 1, scope="x", ttl=10, now=now)
        put("b" * 5, 2, scope="x", ttl=10, now=now)
        put("a" * 5, 3, scope="x", ttl=10, now=now)
        g = get("aaaaa", scope="x", now=now + 1)
        chk("dedupe same norm query (overwrite value)", stats(now=now + 1)["entries"] == 2
            and g is not None and g["value"] == 3, (stats(now=now + 1), g))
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
    print("usage: dfy_semcache.py --selftest")