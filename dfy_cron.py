# -*- coding: utf-8 -*-
"""定时任务（第 126 块）：豆包式「定时任务」一级入口的本地实现。

设计取舍：
- **不用系统计划任务**：jobs 就是一个 JSON 文件（<DATA>/cron_jobs.json），
  后台线程每 20 秒 tick 一次，到点把 prompt 丢给 agent 跑一轮（auto=True）。
  换机器、删文件即干净，不往注册表里留东西。
- **执行体由外部注入**：本模块不认识 agent，只调 start() 传进来的 runner，
  避免和主程序互相 import。
- **不排队**：同一个任务上一轮没跑完就不起第二轮（_running 集合挡住），
  宁可丢一次也不叠着跑——定时任务最容易出的事故就是自己把自己堆死。

任务结构：
{id,title,prompt,kind:once|daily|weekly|interval,
 at:"YYYY-MM-DD HH:MM", time:"HH:MM", days:[0-6], every:分钟,
 enabled, model, created, lastRun(ts), lastStatus, lastAnswer, runs}
"""
import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("DFY_DATA_DIR") or os.path.join(BASE, "data")
JOBS_FILE = os.path.join(DATA, "cron_jobs.json")
RUNS_FILE = os.path.join(DATA, "cron_runs.jsonl")

TICK = 20.0
KINDS = ("once", "daily", "weekly", "interval")

_lock = threading.RLock()
_jobs = None          # {id: job}
_runner = None        # (prompt, model, auto) -> {"ok":bool,"answer":str,"error":str}
_running = set()      # 正在执行的 job id
_started = False
_stats = {"ticks": 0, "runs": 0, "fails": 0, "last": ""}


# ---------- 存取 ----------

def _load():
    global _jobs
    with _lock:
        if _jobs is not None:
            return _jobs
        data = {}
        try:
            with open(JOBS_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                data = raw
            elif isinstance(raw, list):
                data = {j.get("id"): j for j in raw if isinstance(j, dict) and j.get("id")}
        except Exception:
            data = {}
        _jobs = data
        return _jobs


def _save():
    with _lock:
        try:
            os.makedirs(os.path.dirname(JOBS_FILE), exist_ok=True)
            tmp = JOBS_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                json.dump(_jobs or {}, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(tmp, JOBS_FILE)
        except Exception:
            pass


def _append_run(rec):
    try:
        os.makedirs(os.path.dirname(RUNS_FILE), exist_ok=True)
        with open(RUNS_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ---------- 时间 ----------

def _parse_at(s):
    s = (s or "").strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except Exception:
            continue
    return None


def _parse_hm(s):
    try:
        h, m = (s or "09:00").split(":")
        return max(0, min(23, int(h))), max(0, min(59, int(m)))
    except Exception:
        return 9, 0


def next_run(job, now=None):
    """下一个触发时刻；None 表示不会再跑（一次性已跑、或没配好）。"""
    now = now or datetime.now()
    if not job.get("enabled", True):
        return None
    kind = job.get("kind")
    if kind == "once":
        if job.get("lastRun"):
            return None
        return _parse_at(job.get("at"))
    if kind == "daily":
        h, m = _parse_hm(job.get("time"))
        t = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if t <= now:
            t += timedelta(days=1)
        return t
    if kind == "weekly":
        days = job.get("days") or [0]
        h, m = _parse_hm(job.get("time"))
        for d in range(0, 8):
            cand = (now + timedelta(days=d)).replace(hour=h, minute=m, second=0, microsecond=0)
            if cand.weekday() in days and cand > now:
                return cand
        return None
    if kind == "interval":
        every = max(1, int(job.get("every") or 60))
        # 基准必须是"固定的过去时刻"：没跑过就用创建时间。
        # 若用 now 当基准，每次 tick 都会算成"再过 N 分钟"，任务永远不会触发。
        base_ts = job.get("lastRun") or job.get("created")
        base = datetime.fromtimestamp(int(base_ts)) if base_ts else now
        return base + timedelta(minutes=every)
    return None


def _iso(t):
    return t.strftime("%Y-%m-%d %H:%M") if isinstance(t, datetime) else ""


# ---------- 对外接口 ----------

def _public(job):
    nr = next_run(job)
    j = dict(job)
    j["nextRun"] = _iso(nr)
    j["nextIn"] = int((nr - datetime.now()).total_seconds()) if nr else None
    j["running"] = job.get("id") in _running
    return j


def list_jobs():
    jobs = _load()
    items = [_public(j) for j in jobs.values()]
    items.sort(key=lambda x: (x.get("nextIn") is None, x.get("nextIn") or 0))
    return {"ok": True, "jobs": items, "stats": dict(_stats),
            "file": JOBS_FILE, "now": _iso(datetime.now())}


def _clean(data):
    kind = (data.get("kind") or "once").strip()
    if kind not in KINDS:
        kind = "once"
    title = (data.get("title") or "").strip()[:60]
    prompt = (data.get("prompt") or "").strip()
    if not title:
        title = prompt[:24] or "未命名任务"
    job = {
        "id": data.get("id") or uuid.uuid4().hex[:10],
        "title": title,
        "prompt": prompt,
        "kind": kind,
        "at": (data.get("at") or "").strip(),
        "time": (data.get("time") or "09:00").strip(),
        "days": [int(d) for d in (data.get("days") or [0]) if str(d).isdigit()],
        "every": max(1, int(data.get("every") or 60)) if str(data.get("every") or "60").isdigit() else 60,
        "enabled": bool(data.get("enabled", True)),
        "model": (data.get("model") or "").strip(),
        "created": int(time.time()),
    }
    if not job["days"]:
        job["days"] = [0]
    return job


def add_job(data):
    job = _clean(data or {})
    if not job["prompt"]:
        return {"ok": False, "error": "任务内容不能为空"}
    if job["kind"] == "once" and not _parse_at(job["at"]):
        return {"ok": False, "error": "一次性任务要写对时间，格式 2026-12-14 09:00"}
    with _lock:
        _load()[job["id"]] = job
        _save()
    return {"ok": True, "job": _public(job)}


def update_job(jid, patch):
    with _lock:
        jobs = _load()
        old = jobs.get(jid)
        if not old:
            return {"ok": False, "error": "任务不存在"}
        merged = dict(old)
        merged.update(patch or {})
        merged["id"] = jid
        job = _clean(merged)
        # 时间/内容变了，把"已跑"标记清掉，否则一次性任务改完时间永远不触发
        if (patch or {}).get("at") or (patch or {}).get("time"):
            job["lastRun"] = old.get("lastRun") if (patch or {}).get("keepLastRun") else None
        job["lastAnswer"] = old.get("lastAnswer")
        job["lastStatus"] = old.get("lastStatus")
        job["lastRun"] = job.get("lastRun") or old.get("lastRun")
        job["runs"] = old.get("runs", 0)
        jobs[jid] = job
        _save()
        return {"ok": True, "job": _public(job)}


def remove_job(jid):
    with _lock:
        jobs = _load()
        if jid in jobs:
            jobs.pop(jid)
            _save()
            return {"ok": True}
        return {"ok": False, "error": "任务不存在"}


def toggle_job(jid, enabled=None):
    with _lock:
        job = _load().get(jid)
        if not job:
            return {"ok": False, "error": "任务不存在"}
        job["enabled"] = (not job.get("enabled", True)) if enabled is None else bool(enabled)
        # 重新启用一次性任务，等于让它再跑一次
        if job["enabled"] and job.get("kind") == "once" and job.get("lastRun"):
            job["lastRun"] = 0
        _save()
        return {"ok": True, "job": _public(job)}


def run_now(jid):
    job = _load().get(jid)
    if not job:
        return {"ok": False, "error": "任务不存在"}
    if jid in _running:
        return {"ok": False, "error": "这个任务正在跑"}
    threading.Thread(target=_exec, args=(jid, True), daemon=True, name="dfy-cron-run").start()
    return {"ok": True, "started": True}


def history(limit=30):
    rows = []
    try:
        with open(RUNS_FILE, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        return {"ok": True, "runs": []}
    return {"ok": True, "runs": rows[-limit:][::-1]}


# ---------- 执行 ----------

def _exec(jid, manual=False):
    with _lock:
        job = dict(_load().get(jid) or {})
    if not job or not _runner:
        return
    _running.add(jid)
    t0 = time.time()
    ok = False
    answer, err = "", ""
    try:
        r = _runner(job.get("prompt") or "", job.get("model") or "", True)
        ok = bool(r.get("ok"))
        answer = str(r.get("answer") or "")
        err = str(r.get("error") or "")
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
    finally:
        _running.discard(jid)

    ms = int((time.time() - t0) * 1000)
    with _lock:
        cur = _load().get(jid)
        if cur is not None:
            cur["lastRun"] = int(time.time())
            cur["lastStatus"] = "ok" if ok else "fail"
            cur["lastAnswer"] = (answer or err)[:4000]
            cur["runs"] = int(cur.get("runs") or 0) + 1
            if cur.get("kind") == "once":
                cur["enabled"] = False
            _save()
    _stats["runs" if ok else "fails"] += 1
    _stats["last"] = _iso(datetime.now())
    _append_run({"id": jid, "title": job.get("title"), "ts": int(time.time()), "ms": ms,
                 "ok": ok, "manual": bool(manual),
                 "answer": (answer or err)[:800]})


def _tick():
    now = datetime.now()
    with _lock:
        jobs = [dict(j) for j in _load().values()]
    _stats["ticks"] += 1
    for job in jobs:
        jid = job.get("id")
        if not jid or not job.get("enabled", True) or jid in _running:
            continue
        nr = next_run(job, now)
        if nr and nr <= now:
            threading.Thread(target=_exec, args=(jid, False), daemon=True,
                             name="dfy-cron-run").start()


def _loop():
    while True:
        try:
            _tick()
        except Exception:
            pass
        time.sleep(TICK)


def start(runner):
    """由主程序注入执行体并启动 tick 线程（重复调用无副作用）。"""
    global _runner, _started
    _runner = runner
    if _started:
        return {"ok": True, "already": True}
    _started = True
    threading.Thread(target=_loop, daemon=True, name="dfy-cron").start()
    return {"ok": True, "started": True, "tick": TICK}