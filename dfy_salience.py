# -*- coding: utf-8 -*-
"""统一显著性总线（dfy_salience）—— 类脑「丘脑门控 + 全局工作空间」的最小实现。

大肥鱼里有四条「自己先开口」的线，各跑各的进程、各有一套掷骰/冷却：
  chat_speak  聊天窗主动搭话（大肥鱼AI.py 里的 plugins/speak_up.py）
  companion   桌宠陪伴搭话（dfy_companion.py，独立进程）
  assoc       资料库自主联想（dfy_assoc 候选 → pet_mutter_watcher）
  mutter      AI 碎碎念（pet_mutter_watcher.py）
  mood_event  电脑事件反应（mood_watcher.py）
以前它们只共享一个「上次开口时间」（dfy_proactive_bus），谁先到谁先说。
这里把它们改成「内部模块只提交提案，全局工作空间统一裁决」：

  1) propose(source, urgency, kind, channel)  把提案放进待议队列（<DATA>/salience_bus.json）
  2) claim(pid)  等一个短窗（window_sec，默认 1.5s）让并发提案到齐，再仲裁：
         score = base(来源) × urgency × 情绪调质 × 压力(距上次开口越久越加分)
     最高分胜出；胜出后再过统一闸门：全局安静时段、全局冷却、每小时上限、来源级冷却
  3) 胜者由提案方按自己原来的通道投递（不会换通道）；总线顺手写 proactive_shared.json
  4) 输了的提案记 outbid，不投递

情绪调质（神经调质隐喻）只读 <DATA>/mood.json 的四个维度：
  excitement / boredom 抬价，fatigue / focus 压价，夹在 [0.45, 1.60]。
开关：<DATA>/salience_config.json 写 {"enabled": false} → is_enabled() 为假，
所有提案方走回各自旧路径（零行为变化）。纯标准库、跨进程文件锁、原子替换。
"""
import json
import os
import random
import sys
import time
import uuid
from contextlib import contextmanager

DEFAULTS = {
    "enabled": True,
    "quiet": [23, 6],             # 全局安静时段（起含止不含，可跨午夜）
    "global_cooldown_min": 25,    # 任一来源开口后全局静默
    "max_per_hour": 3,            # 每小时最多开口条数
    "window_sec": 1.5,            # 仲裁窗口：等并发提案到齐
    "neuromod": True,             # 是否用 mood.json 调质
    # 类脑三期：汤普森采样（Beta-Bernoulli bandit）让各来源权重从竞争结果里自适应
    "bandit": True,               # 写 false 回旧固定 base（boost 恒 1.0）
    "bandit_prior": 2.0,          # Beta(prior, prior) 先验
    "bandit_halflife_days": 14,   # 胜/败计数按半衰期向先验衰减（适应非平稳）
    "bandit_floor": 0.60,         # 采样系数下限
    "bandit_ceil": 1.40,          # 采样系数上限
    "sources": {
        "chat_speak": {"base": 0.60, "cooldown_min": 45, "label": "聊天窗主动搭话"},
        "companion":  {"base": 0.60, "cooldown_min": 45, "label": "桌宠陪伴搭话"},
        "assoc":      {"base": 0.55, "cooldown_min": 30, "label": "资料库联想"},
        "mutter":     {"base": 0.35, "cooldown_min": 20, "label": "AI碎碎念"},
        "mood_event": {"base": 0.80, "cooldown_min": 10, "label": "情绪事件反应"},
    },
}

URGENT_BYPASS = 0.95      # urgency >= 此值可穿安静时段/全局冷却/小时上限（仍守来源冷却）
LOG_KEEP = 60
PENDING_STALE = 30.0      # 待议提案超过这么久没 claim 视为过期


def _data_dir():
    try:
        import dfy_paths
        return dfy_paths.data_dir()
    except Exception:
        return os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu_v2\data"


def _path():
    return os.path.join(_data_dir(), "salience_bus.json")


def _cfg_path():
    return os.path.join(_data_dir(), "salience_config.json")


# ---------------------------------------------------------------- 锁 / 存取

@contextmanager
def _locked():
    d = _data_dir()
    os.makedirs(d, exist_ok=True)
    lf = _path() + ".lock"
    fd = None
    t0 = time.time()
    while time.time() - t0 < 3.0:
        try:
            fd = os.open(lf, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(lf) > 15:
                    os.remove(lf)
                    continue
            except Exception:
                pass
            time.sleep(0.05)
    if fd is None:
        raise TimeoutError("salience lock busy")
    try:
        yield
    finally:
        try:
            os.close(fd)
        except Exception:
            pass
        try:
            os.remove(lf)
        except Exception:
            pass


def _empty_state():
    return {"seq": 0, "pending": [], "last_fire": 0.0, "fired": [], "sources": {}, "log": []}


def _load_state():
    try:
        with open(_path(), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            return _empty_state()
        base = _empty_state()
        for k, v in base.items():
            d.setdefault(k, v)
        if not isinstance(d.get("pending"), list):
            d["pending"] = []
        if not isinstance(d.get("fired"), list):
            d["fired"] = []
        if not isinstance(d.get("log"), list):
            d["log"] = []
        if not isinstance(d.get("sources"), dict):
            d["sources"] = {}
        return d
    except Exception:
        return _empty_state()


def _save_state(st):
    p = _path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def _merge_sources(dst, src):
    out = {}
    for k, v in (dst or {}).items():
        out[k] = dict(v) if isinstance(v, dict) else v
    for k, v in (src or {}).items():
        if k not in out or not isinstance(v, dict):
            continue
        cur = dict(out[k])
        for kk, vv in v.items():
            if kk in ("base", "cooldown_min"):
                try:
                    cur[kk] = float(vv)
                except Exception:
                    pass
            elif kk == "label":
                cur[kk] = str(vv)
        out[k] = cur
    return out


def cfg():
    c = json.loads(json.dumps(DEFAULTS))
    try:
        with open(_cfg_path(), "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            for k, v in raw.items():
                if k == "sources":
                    c["sources"] = _merge_sources(c["sources"], v)
                elif k in c:
                    c[k] = v
    except Exception:
        pass
    try:
        c["enabled"] = bool(c.get("enabled", True))
        c["neuromod"] = bool(c.get("neuromod", True))
        c["bandit"] = bool(c.get("bandit", True))
        c["bandit_prior"] = max(0.2, min(50.0, float(c.get("bandit_prior", 2.0))))
        c["bandit_halflife_days"] = max(0.0, float(c.get("bandit_halflife_days", 14)))
        _bf = max(0.05, min(1.0, float(c.get("bandit_floor", 0.60))))
        _bc = max(_bf, min(2.0, float(c.get("bandit_ceil", 1.40))))
        c["bandit_floor"], c["bandit_ceil"] = _bf, _bc
        c["global_cooldown_min"] = max(0.0, float(c.get("global_cooldown_min", 25)))
        c["max_per_hour"] = max(1, int(c.get("max_per_hour", 3)))
        c["window_sec"] = max(0.0, min(10.0, float(c.get("window_sec", 1.5))))
        q = c.get("quiet") or [23, 6]
        c["quiet"] = [int(q[0]) % 24, int(q[1]) % 24]
    except Exception:
        c = json.loads(json.dumps(DEFAULTS))
    return c


def set_config(patch):
    """改配置并落盘（只认 DEFAULTS 里的键；sources 支持只改某些键）。"""
    patch = patch if isinstance(patch, dict) else {}
    cur = {}
    try:
        with open(_cfg_path(), "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            cur = raw
    except Exception:
        cur = {}
    for k, v in patch.items():
        if k == "sources" and isinstance(v, dict):
            base = _merge_sources(json.loads(json.dumps(DEFAULTS["sources"])), cur.get("sources") or {})
            cur["sources"] = _merge_sources(base, v)
        elif k in DEFAULTS:
            cur[k] = v
    p = _cfg_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cur, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    return {"ok": True, "config": cfg()}


def is_enabled():
    try:
        return bool(cfg().get("enabled", True))
    except Exception:
        return False


def _src_cfg(c, source):
    s = dict(DEFAULTS["sources"].get(source) or {"base": 0.5, "cooldown_min": 20, "label": source})
    ov = (c.get("sources") or {}).get(source)
    if isinstance(ov, dict):
        s.update(ov)
    try:
        s["base"] = float(s.get("base", 0.5))
        s["cooldown_min"] = max(0.0, float(s.get("cooldown_min", 20)))
    except Exception:
        s = dict(DEFAULTS["sources"].get(source) or {"base": 0.5, "cooldown_min": 20})
    return s


# ---------------------------------------------------------------- 情绪调质

def mood_modulators():
    """读 mood.json 给一个只读调质系数；读不到按 1.0。"""
    try:
        with open(os.path.join(_data_dir(), "mood.json"), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        m = d.get("mood") or {}
        ex = float(m.get("excitement", 30)) / 100.0
        bo = float(m.get("boredom", 30)) / 100.0
        fa = float(m.get("fatigue", 30)) / 100.0
        fo = float(m.get("focus", 30)) / 100.0
        f = 0.75 + 0.35 * ex + 0.25 * bo - 0.30 * fa - 0.35 * fo
        return {"factor": round(max(0.45, min(1.60, f)), 3), "label": str(d.get("label") or ""),
                "excitement": ex, "boredom": bo, "fatigue": fa, "focus": fo}
    except Exception:
        return {"factor": 1.0, "label": ""}


def _in_quiet(hour, c):
    try:
        a, b = c["quiet"]
        if a == b:
            return False
        if a < b:
            return a <= hour < b
        return hour >= a or hour < b
    except Exception:
        return False


def _gate(st, c, source, urgency, now):
    """统一闸门；返回 None 表示放行，否则返回原因字符串。"""
    urgent = float(urgency) >= URGENT_BYPASS
    if _in_quiet(int(time.localtime(now).tm_hour), c) and not urgent:
        return "quiet"
    last = float(st.get("last_fire") or 0)
    if not urgent and last and (now - last) < c["global_cooldown_min"] * 60.0:
        return "global_cooldown"
    fired = [float(x) for x in (st.get("fired") or []) if now - float(x) < 3600.0]
    if not urgent and len(fired) >= c["max_per_hour"]:
        return "hourly_cap"
    sc = _src_cfg(c, source)
    sst = (st.get("sources") or {}).get(source) or {}
    slast = float(sst.get("last_fire") or 0)
    if slast and (now - slast) < sc["cooldown_min"] * 60.0:
        return "source_cooldown"
    return None


# ---------------------------------------------------------------- 汤普森采样（来源权重自适应）

def _bandit_params(sst, c, now):
    """某来源的 Beta(a, b) = 先验 + 按半衰期惰性衰减后的有效胜/败数；旧状态缺字段按 0。"""
    prior = float(c.get("bandit_prior", 2.0))
    sst = sst if isinstance(sst, dict) else {}
    w = float(sst.get("bw") or 0.0)
    l = float(sst.get("bl") or 0.0)
    at = float(sst.get("bat") or 0.0)
    hl = float(c.get("bandit_halflife_days", 14.0))
    if at and hl > 0 and now > at:
        f = 0.5 ** ((now - at) / (hl * 86400.0))
        w *= f
        l *= f
    return prior + max(0.0, w), prior + max(0.0, l)


def _bandit_sample(sst, c, now):
    """汤普森采样系数：Beta(a,b) 的一个样本线性映射到 [floor, ceil]，先验下均值 1.0；关闭时 1.0。"""
    if not c.get("bandit", True):
        return 1.0
    a, b = _bandit_params(sst, c, now)
    try:
        x = random.betavariate(max(0.05, a), max(0.05, b))
    except Exception:
        x = a / max(1e-6, a + b)
    fl = float(c.get("bandit_floor", 0.60))
    ce = float(c.get("bandit_ceil", 1.40))
    return round(fl + (ce - fl) * x, 4)


def _bandit_update(st, source, win, c, now):
    """一次竞争结果的记账：胜者 bw+1，败者 bl+1。先把旧计数衰减到 now 再存，夹在 200 内。"""
    st.setdefault("sources", {})
    sst = dict(st["sources"].get(source) or {})
    a, b = _bandit_params(sst, c, now)
    prior = float(c.get("bandit_prior", 2.0))
    w = max(0.0, a - prior) + (1.0 if win else 0.0)
    l = max(0.0, b - prior) + (0.0 if win else 1.0)
    sst["bw"] = round(min(200.0, w), 3)
    sst["bl"] = round(min(200.0, l), 3)
    sst["bat"] = now
    st["sources"][source] = sst


def _score(st, c, source, urgency, now, mood, boost=None):
    sc = _src_cfg(c, source)
    sst = (st.get("sources") or {}).get(source) or {}
    slast = float(sst.get("last_fire") or 0)
    cd = max(1.0, sc["cooldown_min"] * 60.0)
    gap = (now - slast) if slast else cd * 4
    pressure = 1.0 + min(0.5, max(0.0, gap / cd) * 0.25)
    mod = mood.get("factor", 1.0) if c.get("neuromod", True) else 1.0
    if boost is None:
        boost = _bandit_sample(sst, c, now)
    return round(sc["base"] * float(urgency) * mod * pressure * float(boost), 4)


# ---------------------------------------------------------------- 对外：提案 / 仲裁

def propose(source, urgency=0.5, kind="", channel="pet", now=None):
    """提交一条提案；返回 {"ok":True,"id":...}（总线关闭时 id 为空串，调用方走旧路径）。"""
    c = cfg()
    if not c.get("enabled", True):
        return {"ok": True, "id": "", "disabled": True}
    now = float(now) if now is not None else time.time()
    source = str(source or "other")
    try:
        urgency = max(0.0, min(1.5, float(urgency)))
    except Exception:
        urgency = 0.5
    rec = {"id": "%s-%s" % (source, uuid.uuid4().hex[:10]), "source": source,
           "urgency": urgency, "kind": str(kind or ""),
           "channel": ("chat" if channel == "chat" else "pet"), "ts": now}
    try:
        with _locked():
            st = _load_state()
            st["pending"] = [p for p in st["pending"] if now - float(p.get("ts") or 0) < PENDING_STALE]
            st["pending"].append(rec)
            st["seq"] = int(st.get("seq") or 0) + 1
            _save_state(st)
        sst = (st.get("sources") or {}).get(source) or {}
        boost = _bandit_sample(sst, c, now)
        return {"ok": True, "id": rec["id"],
                "score": _score(st, c, source, urgency, now, mood_modulators(), boost=boost), "boost": boost}
    except Exception as e:
        return {"ok": False, "id": "", "error": "%s: %s" % (type(e).__name__, e)}


def _log(st, rec):
    st["log"] = (st.get("log") or [])[-LOG_KEEP:]
    st["log"].append(rec)


def _log_result(st, pid, now, within=20.0):
    """仲裁结果落在 log 里：并发提案里没抢到仲裁锁的那个进程靠它读回自己的结果。"""
    for e in reversed(st.get("log") or []):
        if e.get("id") == pid and now - float(e.get("ts") or 0) < within:
            return e
    return None


def _result_from_log(e):
    return {"ok": True, "accepted": bool(e.get("accepted")), "reason": e.get("reason"),
            "score": e.get("score"), "from_log": True, "channel": e.get("channel")}


def _note_pbus(channel, now):
    try:
        import dfy_proactive_bus as b
        b.note("chat" if channel == "chat" else "pet", now)
    except Exception:
        pass


def claim(pid, wait=None):
    """等仲裁窗口到点后仲裁。pid 胜出且过闸 → accepted=True；否则 accepted=False + reason。"""
    if not pid:
        return {"ok": True, "accepted": False, "reason": "no_pid"}
    c = cfg()
    if not c.get("enabled", True):
        return {"ok": True, "accepted": False, "reason": "disabled"}
    win = c.get("window_sec", 1.5) if wait is None else max(0.0, float(wait))
    t0 = time.time()
    # 1) 等窗口：最早的待议提案 ts + win，最多等 win + 2s
    while True:
        try:
            with _locked():
                st = _load_state()
                mine = [p for p in st["pending"] if p.get("id") == pid]
                if not mine:
                    e = _log_result(st, pid, time.time())
                    if e:
                        return _result_from_log(e)
                    return {"ok": True, "accepted": False, "reason": "expired"}
                due = min(float(p.get("ts") or 0) for p in st["pending"]) + win
            now = time.time()
            if now >= due or now - t0 > win + 2.0:
                break
            time.sleep(min(0.1, max(0.01, due - now)))
        except Exception:
            time.sleep(0.05)
            break
    # 2) 仲裁（锁内重读、统一裁决、一次清空待议队列）
    try:
        with _locked():
            st = _load_state()
            now = time.time()
            pending = [p for p in st["pending"] if now - float(p.get("ts") or 0) < PENDING_STALE]
            st["pending"] = []
            mine = [p for p in pending if p.get("id") == pid]
            if not mine:
                e = _log_result(st, pid, now)
                _save_state(st)
                if e:
                    return _result_from_log(e)
                return {"ok": True, "accepted": False, "reason": "expired"}
            mood = mood_modulators()
            # 每个来源在这次仲裁里只采一次样（同来源多个提案共享同一个 boost）
            boosts = {}
            for p in pending:
                src = str(p.get("source") or "")
                if src not in boosts:
                    boosts[src] = _bandit_sample((st.get("sources") or {}).get(src) or {}, c, now)
            scored = []
            for p in pending:
                src = str(p.get("source") or "")
                scored.append((_score(st, c, p.get("source"), p.get("urgency", 0.5), now, mood,
                                      boost=boosts.get(src, 1.0)), p))
            scored.sort(key=lambda x: x[0], reverse=True)
            wscore, winner = scored[0] if scored else (0.0, None)
            why = None
            if winner is not None:
                why = _gate(st, c, winner.get("source"), winner.get("urgency", 0.5), now)
            won = bool(winner is not None and not why)
            if won:
                st["last_fire"] = now
                fired = [float(x) for x in (st.get("fired") or []) if now - float(x) < 7200.0]
                fired.append(now)
                st["fired"] = fired
                src = str(winner.get("source"))
                sst = dict(st["sources"].get(src) or {})
                sst["last_fire"] = now
                sst["fired_count"] = int(sst.get("fired_count") or 0) + 1
                st["sources"][src] = sst
            # 类脑三期：只有 ≥2 个提案竞争才有胜负信号——胜者 bw+1，其余来源 bl+1；
            # 单人提案 / 被闸门拦下不记账（闸门是外部约束，不代表来源质量）。
            if won and len(pending) >= 2 and c.get("bandit", True):
                wsrc = str(winner.get("source"))
                _bandit_update(st, wsrc, True, c, now)
                for _, q_ in scored:
                    lsrc = str(q_.get("source"))
                    if q_ is not winner and lsrc and lsrc != wsrc:
                        _bandit_update(st, lsrc, False, c, now)
            # 每个参与者的结果都写进 log：并发进程各读各的（胜者 accepted、其余 outbid）
            results = {}
            for s_, p_ in scored:
                involved = p_.get("id") == pid
                pb_ = boosts.get(str(p_.get("source") or ""), 1.0)
                if p_ is winner and won:
                    e = {"ts": now, "id": p_.get("id"), "source": p_.get("source"), "kind": p_.get("kind"),
                         "accepted": True, "reason": "won", "score": s_, "urgency": p_.get("urgency"),
                         "mood": mood.get("factor"), "channel": p_.get("channel"), "boost": pb_,
                         "outbid": [{"source": q.get("source"), "score": t} for t, q in scored if q is not winner]}
                elif p_ is winner:
                    e = {"ts": now, "id": p_.get("id"), "source": p_.get("source"), "kind": p_.get("kind"),
                         "accepted": False, "reason": why, "score": s_, "urgency": p_.get("urgency"),
                         "mood": mood.get("factor"), "channel": p_.get("channel"), "boost": pb_}
                else:
                    e = {"ts": now, "id": p_.get("id"), "source": p_.get("source"), "kind": p_.get("kind"),
                         "accepted": False, "reason": "outbid", "score": s_, "urgency": p_.get("urgency"),
                         "mood": mood.get("factor"), "channel": p_.get("channel"), "boost": pb_,
                         "winner": winner.get("source") if winner else ""}
                _log(st, e)
                if involved:
                    results["me"] = e
            _save_state(st)
            me_e = results.get("me") or {"accepted": False, "reason": "expired"}
            if me_e.get("accepted"):
                _note_pbus(me_e.get("channel"), now)
                return {"ok": True, "accepted": True, "score": me_e.get("score"), "mood": mood,
                        "outbid": me_e.get("outbid") or [], "channel": me_e.get("channel")}
            out = {"ok": True, "accepted": False, "reason": me_e.get("reason"),
                   "score": me_e.get("score"), "mood": mood}
            if me_e.get("reason") == "outbid":
                out["winner_source"] = me_e.get("winner")
            return out
    except Exception as e:
        return {"ok": False, "accepted": False, "reason": "error:%s" % type(e).__name__, "error": str(e)}


def status():
    c = cfg()
    st = _load_state()
    now = time.time()
    bandit_stats = {}
    try:
        names = sorted(set(list((c.get("sources") or {}).keys()) + list((st.get("sources") or {}).keys())))
        for src in names:
            sst = (st.get("sources") or {}).get(src) or {}
            a, b = _bandit_params(sst, c, now)
            bandit_stats[src] = {"wins": sst.get("bw", 0), "losses": sst.get("bl", 0),
                                 "at": sst.get("bat", 0), "a": round(a, 3), "b": round(b, 3),
                                 "mean": round(a / (a + b), 4) if (a + b) else None}
    except Exception:
        bandit_stats = {}
    return {"ok": True, "enabled": bool(c.get("enabled", True)), "config": c,
            "path": _path(), "mood": mood_modulators(),
            "last_fire": st.get("last_fire") or 0,
            "fired_last_hour": len([x for x in (st.get("fired") or []) if now - float(x) < 3600]),
            "pending": st.get("pending") or [],
            "sources": st.get("sources") or {},
            "bandit": {"enabled": bool(c.get("bandit", True)), "prior": c.get("bandit_prior"),
                       "halflife_days": c.get("bandit_halflife_days"),
                       "floor": c.get("bandit_floor"), "ceil": c.get("bandit_ceil")},
            "bandit_stats": bandit_stats,
            "log": list(st.get("log") or [])[-12:][::-1]}


def reset(clear_log=False):
    with _locked():
        st = _load_state()
        st["pending"] = []
        st["fired"] = []
        st["last_fire"] = 0.0
        st["sources"] = {}
        if clear_log:
            st["log"] = []
        _save_state(st)
    return {"ok": True}


# ---------------------------------------------------------------- 自检

def _selftest():
    import shutil
    import tempfile
    import threading
    tmp = tempfile.mkdtemp(prefix="salience_st_")
    old = os.environ.get("DFY_DATA_DIR")
    os.environ["DFY_DATA_DIR"] = tmp
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:200])))
        if not cond:
            ok = False

    try:
        with open(os.path.join(tmp, "mood.json"), "w", encoding="utf-8") as f:
            json.dump({"mood": {"fatigue": 20, "excitement": 50, "boredom": 40, "focus": 20}, "label": "正常"}, f)
        set_config({"quiet": [0, 0]})          # 自检先关安静时段，避免按真实钟点随机失败
        # 1) 单条提案放行
        m = mood_modulators()
        chk("mood modulator in range", 0.45 <= m["factor"] <= 1.60)
        p = propose("companion", urgency=0.6, kind="chatter", channel="pet")
        r = claim(p["id"], wait=0.2)
        chk("single proposal accepted", r.get("accepted") is True)
        # 2) 全局冷却拦第二条（非紧急）
        p2 = propose("mutter", urgency=0.4, kind="mutter", now=time.time())
        r2 = claim(p2["id"], wait=0.2)
        chk("global cooldown blocks second", r2.get("accepted") is False and r2.get("reason") == "global_cooldown")
        # 3) 高紧急穿冷却
        p3 = propose("mood_event", urgency=0.98, kind="user_back")
        r3 = claim(p3["id"], wait=0.2)
        chk("urgent bypasses cooldown", r3.get("accepted") is True)
        # 4) 来源冷却
        p4 = propose("mood_event", urgency=0.98, kind="user_back")
        r4 = claim(p4["id"], wait=0.2)
        chk("source cooldown still applies to urgent", r4.get("accepted") is False and r4.get("reason") == "source_cooldown")
        # 5) 并发竞争：低 urgency 的 mutter 先提，高 urgency 的 assoc 随后 → assoc 胜
        reset()
        res = {}

        def _a():
            pa = propose("mutter", urgency=0.30, kind="mutter")
            res["a"] = claim(pa["id"])
        def _b():
            time.sleep(0.3)
            pb = propose("assoc", urgency=0.80, kind="assoc")
            res["b"] = claim(pb["id"])
        ta = threading.Thread(target=_a); tb = threading.Thread(target=_b)
        ta.start(); tb.start(); ta.join(); tb.join()
        chk("competition: higher urgency wins", res["b"].get("accepted") is True and res["a"].get("accepted") is False
            and res["a"].get("reason") == "outbid")
        # 6) 安静时段拦截：把安静时段设成「当前这一小时」，再提一条非紧急提案
        reset()
        h = int(time.localtime().tm_hour)
        set_config({"quiet": [h, (h + 1) % 24]})
        pa = propose("mutter", urgency=0.5, kind="mutter")
        ra = claim(pa["id"], wait=0.1)
        chk("quiet hours block", ra.get("accepted") is False and ra.get("reason") == "quiet")
        set_config({"quiet": [0, 0]})
        # 7) 每小时上限
        reset()
        for i in range(4):
            p = propose("assoc", urgency=0.9, kind="probe")
            with _locked():
                st = _load_state(); st["last_fire"] = 0; st["sources"] = {}; _save_state(st)
            rr = claim(p["id"], wait=0.05)
            with _locked():
                st = _load_state(); st["sources"] = {}; _save_state(st)
            if i < 3:
                chk("hourly pass %d" % i, rr.get("accepted") is True)
            else:
                chk("hourly cap blocks 4th", rr.get("accepted") is False and rr.get("reason") == "hourly_cap")
        # 8) 关闭开关 → propose 返回 disabled
        set_config({"enabled": False})
        chk("disabled is_enabled False", is_enabled() is False)
        pd = propose("mutter", urgency=0.5)
        chk("disabled propose returns empty id", pd.get("id") == "" and pd.get("disabled") is True)
        set_config({"enabled": True})
        stt = status()
        chk("status ok", stt.get("ok") is True and len(stt.get("log") or []) >= 1)

        # 9) 汤普森采样（类脑三期）
        set_config({"quiet": [0, 0], "bandit": True, "bandit_prior": 2.0,
                    "bandit_halflife_days": 14, "bandit_floor": 0.6, "bandit_ceil": 1.4})
        reset()
        c0 = cfg()
        a, b = _bandit_params({}, c0, time.time())
        chk("bandit prior params (2,2)", abs(a - 2) < 1e-6 and abs(b - 2) < 1e-6)
        smp = [_bandit_sample({}, c0, time.time()) for _ in range(400)]
        chk("bandit sample in [floor,ceil], mean~1",
            all(0.6 <= x <= 1.4 for x in smp) and abs(sum(smp) / len(smp) - 1.0) < 0.06, round(sum(smp) / len(smp), 3))
        chk("bandit off -> boost 1.0", _bandit_sample({}, dict(c0, bandit=False), time.time()) == 1.0)
        t_now = time.time()
        sst_t = {"bw": 20.0, "bl": 0.0, "bat": t_now - 14 * 86400}
        a2, b2 = _bandit_params(sst_t, c0, t_now)
        chk("bandit halflife decay halves per 14d", abs((a2 - 2.0) - 10.0) < 0.02, (a2, b2))
        st_t = _empty_state()
        _bandit_update(st_t, "assoc", True, c0, t_now)
        _bandit_update(st_t, "assoc", False, c0, t_now + 1)
        chk("bandit update win/loss", abs(st_t["sources"]["assoc"]["bw"] - 1.0) < 0.01
            and abs(st_t["sources"]["assoc"]["bl"] - 1.0) < 0.01, st_t["sources"]["assoc"])
        # 真实并发竞争：assoc(0.8) 胜 mutter(0.3) → 胜者 bw+1、败者 bl+1，log 记 boost
        reset()
        res3 = {}

        def _d1():
            q1 = propose("mutter", urgency=0.30, kind="mutter")
            res3["low"] = claim(q1["id"])

        def _d2():
            time.sleep(0.3)
            q2 = propose("assoc", urgency=0.80, kind="assoc")
            res3["high"] = claim(q2["id"])

        t1 = threading.Thread(target=_d1); t2 = threading.Thread(target=_d2)
        t1.start(); t2.start(); t1.join(); t2.join()
        stt3 = status()
        ss3 = stt3.get("sources") or {}
        chk("bandit competition: winner bw+1 & loser bl+1",
            res3["high"].get("accepted") is True and res3["low"].get("accepted") is False
            and abs((ss3.get("assoc") or {}).get("bw", 0) - 1.0) < 1e-6
            and abs((ss3.get("mutter") or {}).get("bl", 0) - 1.0) < 1e-6, ss3)
        chk("bandit boost recorded in log", any("boost" in e for e in (stt3.get("log") or [])))
        chk("status bandit_stats", stt3.get("bandit", {}).get("enabled") is True
            and abs(((stt3.get("bandit_stats") or {}).get("assoc") or {}).get("mean", 0) - 3.0 / 5.0) < 0.02,
            stt3.get("bandit_stats"))
        # 单人提案不记账
        reset()
        q4 = propose("mutter", urgency=0.40, kind="mutter")
        r4b = claim(q4["id"], wait=0.05)
        chk("single candidate does not update bandit",
            r4b.get("accepted") is True and not any(k in ((status().get("sources") or {}).get("mutter") or {}) for k in ("bw", "bl")))
        set_config({"bandit": True})
    finally:
        if old is None:
            os.environ.pop("DFY_DATA_DIR", None)
        else:
            os.environ["DFY_DATA_DIR"] = old
        shutil.rmtree(tmp, ignore_errors=True)
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    if "--status" in sys.argv:
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        sys.exit(0)
    print("usage: dfy_salience.py --selftest | --status")