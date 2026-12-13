"""dfy_dshwork.py — 大肥鱼「DSH 工作区」后端。

思路：不重写 DSH，也不把它的前端塞进来，而是直接驱动官方 headless 内核
（`dsh --profile <p> --json "<task>"`），把 JSONL 事件流翻译成大肥鱼能显示的
步骤 + 答案。插件（cordis 包）照旧装进 profile，所以 DSH 那 1.6 万个插件
可以直接用，内核更新也不受影响。

默认 profile = dfyheadless，默认模型 = dsh-our-free-model 的免费车道
（不需要 key、不烧百炼余额）。
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import threading
import time
import uuid

# ---------------------------------------------------------------- 路径与常量

HERE = pathlib.Path(__file__).resolve().parent

DATA = pathlib.Path(os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu\data")
ROOT = DATA / "dshwork"
ROOT.mkdir(parents=True, exist_ok=True)
HIST = ROOT / "sessions.jsonl"

DSH_HOME = pathlib.Path(os.environ.get("DFY_DSH_HOME") or (HERE / "dsh_web" / "dshhome"))
DSH_BIN = DSH_HOME.parent / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"
def _pick_node() -> str:
    """优先系统 node（v24 稳定版），别落到沙箱里那份。"""
    for p in (r"C:\Program Files\nodejs\node.exe", shutil.which("node") or ""):
        if p and pathlib.Path(p).exists():
            return p
    return "node"


NODE = os.environ.get("DFY_NODE") or _pick_node()
BUN = os.environ.get("DFY_BUN") or r"G:\dafeiyu\bun\bun-windows-x64\bun.exe"
PROFILE = os.environ.get("DFY_DSH_PROFILE") or "dfyheadless"
CWD = os.environ.get("DFY_DSH_CWD") or str(HERE)
TIMEOUT = int(os.environ.get("DFY_DSH_TIMEOUT") or 300)

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()


# ---------------------------------------------------------------- 环境装配

def _env() -> dict:
    e = os.environ.copy()
    e["DSH_HOME"] = str(DSH_HOME)
    if pathlib.Path(BUN).exists():
        e["OUR_FREE_MODEL_BUN"] = BUN
    # 免费车道在国外，直连基本没速度；沿用系统代理（可在环境变量里覆盖）
    e.setdefault("HTTP_PROXY", "http://127.0.0.1:7897")
    e.setdefault("HTTPS_PROXY", "http://127.0.0.1:7897")
    e["PYTHONIOENCODING"] = "utf-8"
    return e


def _profile_model() -> str:
    """从 profile 的 cordis.patch.yml 里读当前默认模型，读不到就留空。"""
    p = DSH_HOME / "profiles" / PROFILE / "cordis.patch.yml"
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("model:"):
                return s.split(":", 1)[1].strip().strip("'\"")
    except Exception:
        pass
    return ""


def info() -> dict:
    return {
        "ok": True,
        "profile": PROFILE,
        "model": _profile_model(),
        "home": str(DSH_HOME),
        "engine": DSH_BIN.exists(),
        "node": NODE if pathlib.Path(NODE).exists() else "",
        "bun": BUN if pathlib.Path(BUN).exists() else "",
        "cwd": CWD,
        "runs": len(_JOBS),
        "dir": str(ROOT),
    }


# ---------------------------------------------------------------- 事件解析

def _short(obj, n=220) -> str:
    try:
        s = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    except Exception:
        s = str(obj)
    s = s.replace("\r", " ").replace("\n", " ")
    return s[:n]


def _on_event(job: dict, ev: dict) -> None:
    t = ev.get("type")
    if t == "session":
        sid = ev.get("sessionId") or ""
        if sid:
            job["sid"] = sid
    elif t == "thinking":
        txt = (ev.get("text") or "").strip()
        if txt:
            job["think"] = (job.get("think") or "") + txt  # 思考只保留最后一段，别刷屏
            job["think"] = job["think"][-600:]
    elif t == "tool_call":
        job["steps"].append({
            "k": "tool",
            "t": "%s %s" % (ev.get("tool") or "?", _short(ev.get("input") or {})),
        })
    elif t == "tool_result":
        bad = (ev.get("status") or "") not in ("completed", "")
        if bad:
            job["steps"].append({"k": "err", "t": _short(ev.get("result") or "", 160)})
    elif t == "text":
        txt = ev.get("text") or ""
        if txt.strip():
            job["answer"] = (job["answer"] + txt) if job["answer"] else txt
    elif t == "final":
        job["answer"] = ev.get("text") or job["answer"]
    elif t == "status" and ev.get("phase") == "turn_end":
        reason = (ev.get("reason") or {}).get("kind") or ""
        if reason and reason != "completed":
            job["error"] = job["error"] or ("回合结束：%s" % reason)


def _runner(job: dict) -> None:
    cmd = [NODE, str(DSH_BIN), "--profile", PROFILE, "--json"]
    if job.get("sid"):
        cmd += ["--session-id", job["sid"]]
    cmd.append(job["task"])
    t0 = time.time()
    err_chunks: list[str] = []
    try:
        if not DSH_BIN.exists():
            raise RuntimeError("找不到 DSH 内核：%s" % DSH_BIN)
        proc = subprocess.Popen(
            cmd, cwd=CWD, env=_env(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=_CREATE_NO_WINDOW,
        )
        job["proc"] = proc

        def _drain():
            try:
                for line in proc.stderr:
                    line = line.strip()
                    if line:
                        err_chunks.append(line[:300])
            except Exception:
                pass

        th = threading.Thread(target=_drain, daemon=True)
        th.start()

        deadline = t0 + TIMEOUT
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            if line[0] == "{":
                try:
                    _on_event(job, json.loads(line))
                    continue
                except Exception:
                    pass
            if line.startswith("dsh:"):
                job["error"] = line[4:].strip()[:400]
            if time.time() > deadline:
                proc.kill()
                job["error"] = job["error"] or "超时（%d 秒）" % TIMEOUT
                break

        proc.wait(timeout=20)
        job["rc"] = proc.returncode
        if proc.returncode not in (0, None) and not job["error"]:
            tail = err_chunks[-1] if err_chunks else ""
            job["error"] = ("退出码 %s" % proc.returncode) + (("：" + tail) if tail else "")
        if not job["answer"] and not job["error"]:
            job["error"] = "内核没有返回内容"
    except Exception as exc:
        job["error"] = str(exc)[:400]
    finally:
        job["proc"] = None
        job["ms"] = int((time.time() - t0) * 1000)
        job["state"] = "err" if job["error"] and not job["answer"] else "done"
        try:
            with HIST.open("a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "task": job["task"], "answer": job["answer"],
                    "error": job["error"], "sid": job["sid"],
                    "ms": job["ms"], "profile": PROFILE, "model": _profile_model(),
                }, ensure_ascii=False) + "\n")
        except Exception:
            pass


# ---------------------------------------------------------------- 对外接口

def submit(task: str, session_id: str = "") -> dict:
    task = (task or "").strip()
    if not task:
        return {"ok": False, "error": "任务不能为空"}
    if not DSH_BIN.exists():
        return {"ok": False, "error": "DSH 内核不存在：%s" % DSH_BIN}
    jid = uuid.uuid4().hex[:12]
    job = {"id": jid, "task": task, "sid": session_id or "", "state": "run",
           "steps": [], "answer": "", "error": "", "think": "", "ms": 0, "proc": None}
    with _LOCK:
        _JOBS[jid] = job
        # 只留最近 30 条，防内存膨胀
        if len(_JOBS) > 30:
            for k in list(_JOBS)[:-30]:
                if _JOBS[k]["state"] != "run":
                    _JOBS.pop(k, None)
    threading.Thread(target=_runner, args=(job,), daemon=True, name="dsh-" + jid).start()
    return {"ok": True, "id": jid}


def poll(jid: str, since: int = 0) -> dict:
    job = _JOBS.get(jid)
    if not job:
        return {"ok": False, "error": "没有这个任务（可能已过期）"}
    steps = job["steps"][since:]
    return {
        "ok": True, "id": jid, "state": job["state"],
        "steps": steps, "cursor": since + len(steps),
        "answer": job["answer"], "error": job["error"],
        "think": job.get("think") or "", "ms": job["ms"], "sid": job["sid"],
    }


def cancel(jid: str) -> dict:
    job = _JOBS.get(jid)
    if not job:
        return {"ok": False, "error": "没有这个任务"}
    p = job.get("proc")
    if p and p.poll() is None:
        try:
            p.kill()
            job["error"] = job["error"] or "已停止"
            job["state"] = "done"
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
    return {"ok": True}


def run_sync(task: str, session_id: str = "", timeout: int = 300) -> dict:
    """同步跑一次，给命令行/自测用。"""
    r = submit(task, session_id)
    if not r.get("ok"):
        return r
    jid = r["id"]
    t0 = time.time()
    while time.time() - t0 < timeout + 10:
        s = poll(jid)
        if s.get("state") != "run":
            return s
        time.sleep(1.0)
    cancel(jid)
    return poll(jid)


def history(limit: int = 30) -> list:
    rows = []
    try:
        with HIST.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        return []
    return rows[-limit:][::-1]


def open_dir() -> str:
    return str(ROOT)