# -*- coding: utf-8 -*-
"""
主动搭话共享冷却（dfy_proactive_bus）
=====================================

大肥鱼有两条「自己先开口」的线，跑在两个进程里：

  - 聊天窗：`plugins/speak_up.py`（住在 大肥鱼AI.py 里，本机掷骰命中 → 聊天里冒一句）
  - 桌宠：  `dfy_companion.py`（独立进程，往 19399 / pet_say.txt 递台词）

两边以前各管各的冷却，可能出现同一时段先后冒两句话。这里用一个共享 JSON 文件
（`<DATA>/proactive_shared.json`）记住「最近一次开口」的时间，双方开火前先查、
开火后回写，互不重复打扰。纯本地文件读写，坏了就当没记录（不抛）。
"""
import json
import os
import time

KEYS = ("last_chat", "last_pet")


def _data_dir():
    try:
        import dfy_paths
        return dfy_paths.data_dir()
    except Exception:
        return os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu_v2\data"


def _path():
    return os.path.join(_data_dir(), "proactive_shared.json")


def load():
    try:
        with open(_path(), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def last_any(d=None):
    d = d if isinstance(d, dict) else load()
    vals = []
    for k in KEYS:
        try:
            vals.append(float(d.get(k) or 0))
        except Exception:
            pass
    return max(vals) if vals else 0.0


def cooldown_left(minutes, now=None):
    """距共享冷却结束还差多少秒；0 表示可以开口。"""
    try:
        now = float(now) if now is not None else time.time()
        gap = now - last_any()
        need = max(0.0, float(minutes or 0)) * 60.0
        if gap >= need:
            return 0.0
        return need - max(0.0, gap)
    except Exception:
        return 0.0


def note(kind, ts=None):
    """记一次「刚刚开口」。kind: 'chat' | 'pet'。"""
    ts = float(ts) if ts is not None else time.time()
    d = load()
    d["last_" + str(kind)] = ts
    d["updated"] = ts
    p = _path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    except Exception:
        pass
    return d


def status():
    d = load()
    return {
        "ok": True,
        "last_chat": d.get("last_chat", 0),
        "last_pet": d.get("last_pet", 0),
        "last_any": last_any(d),
        "path": _path(),
    }


def _selftest():
    """离线自检：共享冷却记录读写 / last_any / cooldown_left / 损坏兜底。临时 DFY_DATA_DIR。"""
    import shutil
    import tempfile
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  << " + str(detail)[:240]))
        if not cond:
            ok = False

    old = os.environ.get("DFY_DATA_DIR")
    tmp = tempfile.mkdtemp(prefix="dfy_bus_selftest_")
    try:
        os.environ["DFY_DATA_DIR"] = tmp
        chk("empty dir -> load {} & path under tmp", load() == {} and _path() == os.path.join(os.path.abspath(tmp), "proactive_shared.json"), _path())
        chk("no record -> last_any 0", last_any() == 0.0)
        chk("no record -> cooldown_left counts from 0", cooldown_left(25, now=1000) == 500.0
            and cooldown_left(25, now=2000) == 0.0, cooldown_left(25, now=1000))

        d = note("chat", ts=1000)
        chk("note chat persists", d.get("last_chat") == 1000 and os.path.exists(_path())
            and load().get("last_chat") == 1000 and last_any() == 1000, d)
        chk("cooldown inside window", cooldown_left(25, now=1100) == 1400.0, cooldown_left(25, now=1100))
        chk("cooldown expired -> 0", cooldown_left(25, now=3000) == 0.0)
        d = note("pet", ts=2000)
        chk("note pet keeps both & max wins", load().get("last_chat") == 1000 and last_any() == 2000
            and cooldown_left(1, now=2010) == 50.0, d)
        chk("no leftover .tmp", not os.path.exists(_path() + ".tmp"))
        st = status()
        chk("status shape", st.get("ok") is True and st.get("last_chat") == 1000 and st.get("last_pet") == 2000
            and st.get("last_any") == 2000 and st.get("path") == _path(), st)
        chk("cooldown_left bad args safe", cooldown_left("bad", now="bad") == 0.0 and cooldown_left(None) == 0.0)

        with open(_path(), "w", encoding="utf-8") as f:
            f.write("{broken")
        chk("corrupted json -> load {} & last_any 0", load() == {} and last_any() == 0.0)
        with open(_path(), "w", encoding="utf-8") as f:
            f.write("[1,2]")
        chk("non-dict json -> {}", load() == {})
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
    print("usage: dfy_proactive_bus.py --selftest")