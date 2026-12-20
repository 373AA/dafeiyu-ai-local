# -*- coding: utf-8 -*-
"""大肥鱼统一运行时记录（阶段 3，旁路组件）。

一轮对话 / 一个任务对应一个 run：
    <DFY_DATA_DIR>/runs/<run_id>/
        meta.json        运行元数据（kind/title/model/conversation_id/status/tokens/cost/artifacts...）
        events.jsonl     追加式事件流（seq/t/elapsed_ms/kind/...）
        checkpoint.json  最近一次消息快照（图片 base64 不入盘、超长内容截断）
        artifacts/       本轮产出的文件（artifact() 写入并登记到 meta.artifacts）

对外 API（全部不抛异常；任何落盘失败都返回空值/None，绝不阻塞主流程）：
    new_run(kind, title, model, conversation_id="", parent_id="", meta=None, run_id="") -> run_id | ""
    event(run_id, kind, **kw) -> dict | None
    record_tokens(run_id, prompt=0, completion=0, ...) -> dict | None
    save_checkpoint(run_id, msgs, step=None, note="") -> path | ""
    artifact(run_id, name, text) -> path | ""
    finish(run_id, status="done", error="", answer="", steps=None) -> dict | None
    update(run_id, **fields) -> dict | None
    cost(run_id) -> dict
    get_run(run_id) -> dict | None
    list_runs(limit=20, kind=None) -> list[dict]
    read_events(run_id, limit=0) -> list[dict]

开关 / 配置（环境变量，运行时读取，改完无需重启）：
    DFY_RUNTIME=0|false|off       关闭记录
    DFY_RUNTIME_KEEP=200          保留最近 N 份 run（滚动清理，>=1）
    DFY_RUNTIME_PRICE_PROMPT=0    输入 token 单价（元 / 百万 token，仅估算记录）
    DFY_RUNTIME_PRICE_COMPLETION=0 输出 token 单价（元 / 百万 token）
"""
import json
import os
import shutil
import threading
import time
import uuid

try:
    import dfy_paths as _P
except Exception:          # pragma: no cover
    _P = None

_LOCK = threading.RLock()
_CACHE = {}                # run_dir -> meta 内存副本；高频事件可只追加事件、收尾/checkpoint 时统一落盘
_SAFE_ID_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
DEFAULT_KEEP = 200


# ---------------------------------------------------------------- 基础

def enabled():
    v = str(os.environ.get("DFY_RUNTIME") or "").strip().lower()
    return v not in ("0", "false", "no", "off")


def _keep():
    try:
        n = int(os.environ.get("DFY_RUNTIME_KEEP") or DEFAULT_KEEP)
    except Exception:
        n = DEFAULT_KEEP
    return max(1, min(100000, n))


def _price(env_name):
    try:
        return max(0.0, float(os.environ.get(env_name) or 0.0))
    except Exception:
        return 0.0


def _data_dir():
    if _P is not None:
        try:
            return _P.data_dir()
        except Exception:
            pass
    return os.environ.get("DFY_DATA_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def runs_root():
    return os.path.join(_data_dir(), "runs")


def _safe_id(v):
    s = str(v or "").strip()
    if not s or len(s) > 96:
        return ""
    if any(ch not in _SAFE_ID_CHARS for ch in s):
        return ""
    if s in (".", ".."):
        return ""
    return s


def _clip(s, n):
    s = str(s if s is not None else "")
    return s if len(s) <= n else (s[:max(0, n - 1)] + "…")


def _trim(v, depth=0, max_str=600, max_items=60):
    """把任意值裁成可 JSON 序列化的小对象（错误对象/超长文本/图片 base64 都在这里挡掉）。"""
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, str):
        return _clip(v, max_str)
    if isinstance(v, (list, tuple)):
        if depth >= 4:
            return "[...]"
        return [_trim(x, depth + 1, max_str, max_items) for x in list(v)[:max_items]]
    if isinstance(v, dict):
        if depth >= 4:
            return "{...}"
        out = {}
        for i, (k, val) in enumerate(v.items()):
            if i >= max_items:
                break
            out[_clip(str(k), 80)] = _trim(val, depth + 1, max_str, max_items)
        return out
    return _clip(repr(v), max_str)


def _now():
    return time.time()


def _iso(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    except Exception:
        return ""


def _run_dir(run_id):
    rid = _safe_id(run_id)
    if not rid:
        return ""
    return os.path.join(runs_root(), rid)


def _meta_path(run_dir):
    return os.path.join(run_dir, "meta.json")


def _events_path(run_dir):
    return os.path.join(run_dir, "events.jsonl")


def _atomic_write(path, data, binary=False):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = "%s.tmp-%d-%d-%s" % (path, os.getpid(), threading.get_ident(), uuid.uuid4().hex[:4])
    try:
        if binary:
            with open(tmp, "wb") as f:
                f.write(data)
        else:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(data)
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass


def _write_meta(run_dir, meta):
    with _LOCK:
        _CACHE[run_dir] = meta
    _atomic_write(_meta_path(run_dir), json.dumps(meta, ensure_ascii=False, indent=1, default=str))


def _default_meta(run_id, run_dir, ts=None):
    ts = ts or _now()
    return {
        "run_id": run_id, "kind": "unknown", "title": "", "model": "",
        "conversation_id": "", "parent_id": "", "status": "unknown",
        "created_at": ts, "created_ns": int(ts * 1000000000),
        "updated_at": ts, "ended_at": 0.0, "elapsed_ms": 0,
        "seq": 0, "steps": 0, "llm_calls": 0, "tool_calls": 0,
        "tokens": {"prompt": 0, "completion": 0, "total": 0},
        "cost": {"amount": 0.0, "currency": "CNY"},
        "artifacts": [], "checkpoint": "", "error": "", "extra": {},
        "dir": run_dir,
    }


def _normalize_meta(meta, run_id, run_dir):
    """补齐缺失字段；被外部改坏的字段类型也在这里纠正，保证后续汇总不炸。"""
    base = _default_meta(run_id, run_dir)
    if not isinstance(meta, dict):
        return base
    base.update(meta)
    base["run_id"] = run_id
    base["dir"] = run_dir
    if not isinstance(base.get("tokens"), dict):
        base["tokens"] = {"prompt": 0, "completion": 0, "total": 0}
    for k in ("prompt", "completion", "total"):
        try:
            base["tokens"][k] = int(base["tokens"].get(k) or 0)
        except Exception:
            base["tokens"][k] = 0
    if not isinstance(base.get("cost"), dict):
        base["cost"] = {"amount": 0.0, "currency": "CNY"}
    if not isinstance(base.get("artifacts"), list):
        base["artifacts"] = []
    if not isinstance(base.get("extra"), dict):
        base["extra"] = {}
    for k in ("seq", "steps", "llm_calls", "tool_calls", "elapsed_ms"):
        try:
            base[k] = int(base.get(k) or 0)
        except Exception:
            base[k] = 0
    for k in ("created_at", "updated_at", "ended_at"):
        try:
            base[k] = float(base.get(k) or 0.0)
        except Exception:
            base[k] = 0.0
    if not base.get("created_at"):
        base["created_at"] = _now()
    if not base.get("created_ns"):
        try:
            base["created_ns"] = int(float(base["created_at"]) * 1000000000)
        except Exception:
            base["created_ns"] = int(_now() * 1000000000)
    return base


def _read_meta(run_dir, run_id):
    """读 meta；缺失/损坏不抛异常，返回带 recovered 标记的兜底结构。"""
    with _LOCK:
        cached = _CACHE.get(run_dir)
        if cached is not None:
            return _normalize_meta(cached, run_id, run_dir), False
    meta_path = _meta_path(run_dir)
    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            m = _normalize_meta(raw, run_id, run_dir)
            with _LOCK:
                _CACHE[run_dir] = m
            return m, False
    except Exception:
        pass
    try:
        ts = os.path.getmtime(run_dir) if os.path.isdir(run_dir) else _now()
    except Exception:
        ts = _now()
    m = _default_meta(run_id, run_dir, ts=ts)
    m["recovered"] = True
    try:
        m["legacy_dir"] = run_dir
    except Exception:
        pass
    # meta 丢了但 events.jsonl 还在：把 seq 续上，避免修复后事件序号从 1 重来
    try:
        ep = _events_path(run_dir)
        max_seq = 0
        if os.path.isfile(ep):
            with open(ep, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    try:
                        o = json.loads(line)
                        if isinstance(o, dict):
                            max_seq = max(max_seq, int(o.get("seq") or 0))
                    except Exception:
                        continue
        m["seq"] = max_seq
    except Exception:
        pass
    return m, True


# ---------------------------------------------------------------- 创建 / 滚动清理

def _gen_run_id(prefix="R"):
    return "%s%s-%s" % (prefix, time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:6])


def _maybe_prune(root, keep, protect=""):
    """大多数时候目录数没超上限，连读 meta 都不做；只有真的超了才扫描清理。"""
    try:
        if len(os.listdir(root)) <= max(1, int(keep or DEFAULT_KEEP)):
            return 0
    except Exception:
        return 0
    return _prune(root, keep, protect)


def _prune(root, keep, protect=""):
    """只保留最近 keep 个 run 目录（按 created_ns/created_at/mtime 从新到旧）；只动 runs 根下的目录。"""
    keep = max(1, int(keep or DEFAULT_KEEP))
    try:
        names = []
        for nm in os.listdir(root):
            p = os.path.join(root, nm)
            if not os.path.isdir(p):
                continue
            if nm == protect:
                continue
            if not _safe_id(nm):
                continue
            meta, _ = _read_meta(p, nm)
            sort_key = (int(meta.get("created_ns") or 0), float(meta.get("created_at") or 0))
            if not sort_key[0] and not sort_key[1]:
                try:
                    sort_key = (0, os.path.getmtime(p))
                except Exception:
                    sort_key = (0, 0.0)
            names.append((sort_key, nm, p))
        total = len(names) + (1 if protect else 0)
        if total <= keep:
            return 0
        names.sort(key=lambda x: x[0])  # 旧 → 新
        remove_n = total - keep
        root_abs = os.path.abspath(root)
        removed = 0
        for _, nm, p in names:
            if removed >= remove_n:
                break
            try:
                p_abs = os.path.abspath(p)
                if os.path.dirname(p_abs) != root_abs:
                    continue
                shutil.rmtree(p_abs)
                with _LOCK:
                    _CACHE.pop(p_abs, None)
                removed += 1
            except Exception:
                continue
        return removed
    except Exception:
        return 0


def new_run(kind="agent", title="", model="", conversation_id="", parent_id="",
            meta=None, run_id="", prefix="R", keep=None):
    """创建一轮运行记录；返回 run_id，关闭/失败返回 ""。"""
    try:
        if not enabled():
            return ""
        root = runs_root()
        os.makedirs(root, exist_ok=True)
        rid = _safe_id(run_id) or _gen_run_id(prefix=prefix or "R")
        run_dir = os.path.join(root, rid)
        os.makedirs(run_dir, exist_ok=True)
        now = _now()
        m = _default_meta(rid, run_dir, ts=now)
        m.update({
            "kind": _clip(kind or "agent", 40),
            "title": _clip(title or "", 200),
            "model": _clip(model or "", 120),
            "conversation_id": _clip(conversation_id or "", 120),
            "parent_id": _clip(parent_id or "", 96),
            "status": "running",
            "seq": 1,
            "extra": _trim(meta if isinstance(meta, dict) else {}, 0, 600, 40),
        })
        # 一次落盘完成 meta + start 事件，不额外读一次盘；run 启动不能拖慢调用方
        start_rec = {"seq": 1, "t": round(now, 3), "ts": _iso(now), "elapsed_ms": 0,
                     "kind": "start", "run_kind": m["kind"], "title": m["title"],
                     "model": m["model"], "conversation_id": m["conversation_id"],
                     "parent_id": m["parent_id"]}
        try:
            with open(_events_path(run_dir), "a", encoding="utf-8") as f:
                f.write(json.dumps(start_rec, ensure_ascii=False, default=str) + "\n")
        except Exception:
            m["seq"] = 0
        with _LOCK:
            _write_meta(run_dir, m)
        try:
            _maybe_prune(root, keep if keep is not None else _keep(), protect=rid)
        except Exception:
            pass
        return rid
    except Exception:
        return ""


# ---------------------------------------------------------------- 事件 / 元数据

def event(run_id, _kind="", _flush=True, **kw):
    """追加一条事件并同步 meta 计数；任何失败都吞掉并返回 None。

    兼容 event(rid, "run", ...) 与 event(rid, kind="run", ...)；为避免与业务字段
    kind 撞名，内部形参叫 _kind。_flush=False 时只追加 events.jsonl 并更新内存计数，
    meta.json 等下一次 _flush=True 的事件（checkpoint/update/finish）或进程内读取时落盘，
    用来避免高频事件在关键路径上反复写 meta。
    """
    try:
        if not enabled():
            return None
        kind = _kind
        if not kind and "kind" in kw:
            kind = kw.pop("kind")
        rid = _safe_id(run_id)
        if not rid:
            return None
        run_dir = _run_dir(rid)
        if not os.path.isdir(run_dir):
            return None
        with _LOCK:
            meta, _rec = _read_meta(run_dir, rid)
            now = _now()
            try:
                created = float(meta.get("created_at") or now)
            except Exception:
                created = now
            seq = int(meta.get("seq") or 0) + 1
            rec = {
                "seq": seq,
                "t": round(now, 3),
                "ts": _iso(now),
                "elapsed_ms": max(0, int((now - created) * 1000)),
                "kind": _clip(kind or "event", 60),
            }
            for k, v in (kw or {}).items():
                kk = _clip(str(k), 60)
                if kk in rec and kk != "kind":
                    kk = "v_" + kk
                if kk == "text" or kk == "content" or kk == "answer":
                    rec[kk] = _clip(v if isinstance(v, str) else repr(v), 2000)
                else:
                    rec[kk] = _trim(v)
            line = json.dumps(rec, ensure_ascii=False, default=str) + "\n"
            try:
                with open(_events_path(run_dir), "a", encoding="utf-8") as f:
                    f.write(line)
            except Exception:
                return None
            meta["seq"] = seq
            meta["updated_at"] = now
            meta["elapsed_ms"] = max(int(meta.get("elapsed_ms") or 0), rec["elapsed_ms"])
            k = rec["kind"]
            if k in ("request", "llm_request"):
                meta["llm_calls"] = int(meta.get("llm_calls") or 0) + 1
            elif k == "step":
                meta["steps"] = int(meta.get("steps") or 0) + 1
            elif k == "run":
                meta["tool_calls"] = int(meta.get("tool_calls") or 0) + 1
            elif k == "tokens":
                self_tokens = meta.get("tokens") or {}
                p = _as_int(kw.get("prompt_tokens", kw.get("prompt", 0)))
                c = _as_int(kw.get("completion_tokens", kw.get("completion", 0)))
                t = _as_int(kw.get("total_tokens", kw.get("total", 0))) or (p + c)
                self_tokens["prompt"] = _as_int(self_tokens.get("prompt")) + p
                self_tokens["completion"] = _as_int(self_tokens.get("completion")) + c
                self_tokens["total"] = _as_int(self_tokens.get("total")) + t
                meta["tokens"] = self_tokens
                meta["cost"] = _calc_cost(self_tokens)
                if kw.get("model"):
                    meta["model"] = _clip(kw.get("model"), 120)
            elif k == "done":
                meta["status"] = _clip(kw.get("status") or meta.get("status") or "done", 40)
                if not meta.get("ended_at"):
                    meta["ended_at"] = now
                    try:
                        meta["elapsed_ms"] = max(int(meta.get("elapsed_ms") or 0),
                                                 int((now - created) * 1000))
                    except Exception:
                        pass
                if kw.get("error"):
                    meta["error"] = _clip(kw.get("error"), 600)
            if _flush:
                try:
                    _write_meta(run_dir, meta)
                except Exception:
                    pass
            else:
                with _LOCK:
                    _CACHE[run_dir] = meta
            return rec
    except Exception:
        return None


def _as_int(v):
    try:
        n = int(v or 0)
        return max(0, n)
    except Exception:
        return 0


def _calc_cost(tokens):
    p = _as_int((tokens or {}).get("prompt"))
    c = _as_int((tokens or {}).get("completion"))
    pp = _price("DFY_RUNTIME_PRICE_PROMPT")
    cp = _price("DFY_RUNTIME_PRICE_COMPLETION")
    amount = round((p * pp + c * cp) / 1000000.0, 6)
    return {"amount": amount, "currency": "CNY",
            "prompt_price_per_m": pp, "completion_price_per_m": cp}


def record_tokens(run_id, prompt=0, completion=0, total=0, model="", **extra):
    kw = {"prompt_tokens": _as_int(prompt), "completion_tokens": _as_int(completion)}
    kw["total_tokens"] = _as_int(total) or (kw["prompt_tokens"] + kw["completion_tokens"])
    if model:
        kw["model"] = model
    kw.update(extra or {})
    return event(run_id, "tokens", **kw)


def update(run_id, **fields):
    """更新 meta 字段（例如 swarm 的 status/elapsed_ms/stats、对话的 conversation_id）。"""
    try:
        if not enabled():
            return None
        rid = _safe_id(run_id)
        if not rid:
            return None
        run_dir = _run_dir(rid)
        if not os.path.isdir(run_dir):
            return None
        with _LOCK:
            meta, _rec = _read_meta(run_dir, rid)
            for k, v in (fields or {}).items():
                kk = _clip(str(k), 60)
                if kk == "extra" and isinstance(v, dict):
                    ex = dict(meta.get("extra") or {})
                    ex.update(_trim(v))
                    meta["extra"] = ex
                else:
                    meta[kk] = _trim(v, 0, 600, 60) if isinstance(v, (str, list, tuple)) else v
            meta["updated_at"] = _now()
            _write_meta(run_dir, meta)
            return dict(meta)
    except Exception:
        return None


def finish(run_id, status="done", error="", answer="", steps=None, summary=None):
    """收尾：状态/耗时写进 meta，并追加 done 事件。"""
    try:
        if not enabled():
            return None
        rid = _safe_id(run_id)
        if not rid:
            return None
        kw = {"status": _clip(status or "done", 40)}
        if error:
            kw["error"] = _clip(error, 1200)
        if answer:
            kw["answer"] = _clip(answer, 2000)
        if steps is not None:
            try:
                kw["steps_count"] = len(steps)
                kw["steps"] = [{"name": s.get("name"), "ok": bool(s.get("ok")),
                                "ms": _as_int(s.get("ms")), "ask": s.get("ask")}
                               for s in list(steps)[-30:] if isinstance(s, dict)]
            except Exception:
                pass
        if summary:
            kw["summary"] = _trim(summary, 0, 600, 40)
        event(rid, "done", **kw)
        run_dir = _run_dir(rid)
        with _LOCK:
            meta, _rec = _read_meta(run_dir, rid)
            now = _now()
            meta["status"] = kw["status"]
            meta["ended_at"] = now
            try:
                created = float(meta.get("created_at") or now)
                meta["elapsed_ms"] = max(int(meta.get("elapsed_ms") or 0), int((now - created) * 1000))
            except Exception:
                pass
            if error:
                meta["error"] = _clip(error, 600)
            _write_meta(run_dir, meta)
            return dict(meta)
    except Exception:
        return None


def _sanitize_msg(m, cap=8000):
    if not isinstance(m, dict):
        return {"role": "unknown", "content": _clip(repr(m), cap)}
    out = {}
    for k in ("role", "name", "tool_name", "tool_call_id"):
        if k in m:
            out[k] = _clip(m[k], 160)
    content = m.get("content")
    if isinstance(content, list):
        try:
            content = "".join(str((p or {}).get("text") or "") for p in content if isinstance(p, dict))
        except Exception:
            content = str(content)
    if m.get("images"):
        out["has_image"] = True
        out["content"] = "[图片不入快照] " + _clip(content or "", cap)
    else:
        out["content"] = _clip(content or "", cap)
    if m.get("thinking"):
        out["thinking"] = _clip(m.get("thinking"), min(cap, 2000))
    if m.get("tool_calls"):
        out["tool_calls"] = _trim(m.get("tool_calls"), 0, 600, 20)
    if isinstance(m.get("tool_args"), dict):
        out["tool_args"] = _trim(m.get("tool_args"), 0, 300, 30)
    return out


def save_checkpoint(run_id, msgs, step=None, note=""):
    """保存最近消息快照 checkpoint.json；返回绝对路径或 ""。"""
    try:
        if not enabled():
            return ""
        rid = _safe_id(run_id)
        if not rid:
            return ""
        run_dir = _run_dir(rid)
        if not os.path.isdir(run_dir):
            return ""
        rows = list(msgs or [])[-200:]
        clean = [_sanitize_msg(m) for m in rows]
        now = _now()
        obj = {"run_id": rid, "updated_at": now, "step": step,
               "n_messages": len(clean), "note": _clip(note, 300), "messages": clean}
        path = os.path.join(run_dir, "checkpoint.json")
        with _LOCK:
            _atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=1, default=str))
        event(rid, "checkpoint", step=step, messages=len(clean), note=note)
        update(rid, checkpoint="checkpoint.json")
        return path
    except Exception:
        return ""


def _safe_filename(name):
    s = os.path.basename(str(name or "").replace("\\", "/"))
    s = "".join(ch if ch not in '<>:"|?*' and ord(ch) >= 32 else "_" for ch in s).strip(" .")
    return _clip(s or "artifact", 120)


def artifact(run_id, name, text, mime=""):
    """把一个产物写入 artifacts/ 并登记到 meta.artifacts；返回路径或 ""。"""
    try:
        if not enabled():
            return ""
        rid = _safe_id(run_id)
        if not rid:
            return ""
        run_dir = _run_dir(rid)
        if not os.path.isdir(run_dir):
            return ""
        fn = _safe_filename(name)
        adir = os.path.join(run_dir, "artifacts")
        os.makedirs(adir, exist_ok=True)
        path = os.path.join(adir, fn)
        data = text if isinstance(text, (bytes, bytearray)) else str(text if text is not None else "")
        with _LOCK:
            if isinstance(data, (bytes, bytearray)):
                _atomic_write(path, bytes(data), binary=True)
                size = len(data)
            else:
                _atomic_write(path, data)
                size = len(data.encode("utf-8", "replace"))
        now = _now()
        rel = "artifacts/" + fn
        event(rid, "artifact", name=fn, path=rel, size=size, mime=_clip(mime or "", 80))
        with _LOCK:
            meta, _rec = _read_meta(run_dir, rid)
            arts = [a for a in (meta.get("artifacts") or [])
                    if isinstance(a, dict) and a.get("name") != fn]
            arts.append({"name": fn, "path": rel, "size": size,
                         "mime": _clip(mime or "", 80), "created_at": now})
            meta["artifacts"] = arts
            meta["updated_at"] = now
            _write_meta(run_dir, meta)
        return path
    except Exception:
        return ""


# ---------------------------------------------------------------- 读取 / 汇总

def get_run(run_id):
    try:
        rid = _safe_id(run_id)
        if not rid:
            return None
        run_dir = _run_dir(rid)
        if not os.path.isdir(run_dir):
            return None
        with _LOCK:
            meta, _rec = _read_meta(run_dir, rid)
            return dict(meta)
    except Exception:
        return None


def read_events(run_id, limit=0):
    """读事件流；损坏行跳过（不抛异常）。limit>0 只返回最后 limit 条。"""
    out = []
    try:
        rid = _safe_id(run_id)
        if not rid:
            return out
        p = _events_path(_run_dir(rid))
        if not os.path.isfile(p):
            return out
        with _LOCK:
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if isinstance(obj, dict):
                        out.append(obj)
        if limit and int(limit) > 0:
            return out[-int(limit):]
        return out
    except Exception:
        return []


def cost(run_id):
    """汇总 token / 耗时 / 调用次数 / 估算费用；缺失或损坏均返回结构完整的零值。"""
    zero = {
        "run_id": str(run_id or ""), "status": "missing",
        "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
        "elapsed_ms": 0, "llm_calls": 0, "tool_calls": 0, "steps": 0,
        "cost": {"amount": 0.0, "currency": "CNY"},
    }
    try:
        rid = _safe_id(run_id)
        if not rid:
            return zero
        run_dir = _run_dir(rid)
        if not os.path.isdir(run_dir):
            return zero
        with _LOCK:
            meta, _rec = _read_meta(run_dir, rid)
        tok = meta.get("tokens") or {}
        prompt, comp, total = _as_int(tok.get("prompt")), _as_int(tok.get("completion")), _as_int(tok.get("total"))
        llm, tools, steps = _as_int(meta.get("llm_calls")), _as_int(meta.get("tool_calls")), _as_int(meta.get("steps"))
        # meta 被损坏但事件流还在：从事件里把计数补回来
        if (prompt + comp) == 0 or not llm:
            for ev in read_events(rid):
                k = ev.get("kind")
                if k in ("request", "llm_request"):
                    llm += 1
                elif k == "run":
                    tools += 1
                elif k == "step":
                    steps += 1
                elif k == "tokens":
                    p = _as_int(ev.get("prompt_tokens", ev.get("prompt", 0)))
                    c = _as_int(ev.get("completion_tokens", ev.get("completion", 0)))
                    t = _as_int(ev.get("total_tokens", ev.get("total", 0))) or (p + c)
                    prompt += p
                    comp += c
                    total += t
        if total < prompt + comp:
            total = prompt + comp
        elapsed = _as_int(meta.get("elapsed_ms"))
        if not elapsed:
            try:
                elapsed = max([_as_int(e.get("elapsed_ms")) for e in read_events(rid)] or [0])
            except Exception:
                elapsed = 0
        cst = _calc_cost({"prompt": prompt, "completion": comp})
        return {
            "run_id": rid, "status": str(meta.get("status") or "unknown"),
            "prompt_tokens": prompt, "completion_tokens": comp, "total_tokens": total,
            "elapsed_ms": elapsed, "llm_calls": llm, "tool_calls": tools, "steps": steps,
            "cost": {"amount": cst["amount"], "currency": cst["currency"]},
        }
    except Exception:
        return zero


def list_runs(limit=20, kind=None):
    """列出最近的运行记录（新 → 旧）。"""
    out = []
    try:
        root = runs_root()
        if not os.path.isdir(root):
            return out
        with _LOCK:
            names = [nm for nm in os.listdir(root) if _safe_id(nm) and os.path.isdir(os.path.join(root, nm))]
        rows = []
        for nm in names:
            run_dir = os.path.join(root, nm)
            meta, _rec = _read_meta(run_dir, nm)
            if kind and meta.get("kind") != kind:
                continue
            rows.append(meta)
        rows.sort(key=lambda m: (int(m.get("created_ns") or 0), float(m.get("created_at") or 0)), reverse=True)
        try:
            n = max(1, int(limit or 20))
        except Exception:
            n = 20
        return rows[:n]
    except Exception:
        return out