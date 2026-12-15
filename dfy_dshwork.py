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
import sys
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

# 免费车道（OpenCode 那条）额度按出口 IP 计，用完会被插件本地锁 30 分钟。
# 这时让工作区自动退到 Kilo 通道的免费池，别让用户白等一次整轮失败。
FALLBACK_MODEL = os.environ.get("DFY_DSH_FALLBACK_MODEL") or "kilo-auto/free"
_LANE_AVAIL = DSH_HOME / "our-free-model" / "availability.json"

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
    # 内核里的 pwsh 靠这个找 dfy-trash（回收站删除器）；主程序自己还没重启时旧 PATH 里没有它。
    extra = r"G:\dafeiyu\bin"
    key = "Path" if "Path" in e else ("PATH" if "PATH" in e else "Path")
    cur_path = e.get(key) or ""
    if extra.lower() not in cur_path.lower():
        e[key] = extra + ";" + cur_path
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


def lane_locked() -> bool:
    """免费车道是否正被插件本地锁着（上游 429 冷却 / 客户端闸门）。"""
    try:
        v = json.loads(_LANE_AVAIL.read_text(encoding="utf-8"))
        lane = v.get("lane") or {}
        if (lane.get("state") or "ok") == "ok":
            return False
        rt = lane.get("retryAt")
        return bool(rt) and float(rt) > time.time() * 1000
    except Exception:
        return False


def set_model(model: str) -> dict:
    """把工作区 profile 的默认模型改成 model（幂等）。

    内核每次跑任务都重读 cordis.patch.yml，所以改完下一单就生效，不用重启。
    这样主界面上手动切的模型，和工作区跑的是同一个——「高智慧内容全局统一模型」。
    """
    model = str(model or "").strip().strip("'\"")
    if not model:
        return {"ok": False, "error": "模型名为空"}
    fallback = ""
    if model.endswith("-free") and model != FALLBACK_MODEL and lane_locked():
        fallback, model = model, FALLBACK_MODEL
    try:
        ensure_profile()
        pf = PROFILE_DIR / "cordis.patch.yml"
        s = pf.read_text(encoding="utf-8") if pf.exists() else _DEFAULT_PATCH
        out, in_blk, hit = [], False, False
        for line in s.splitlines():
            st = line.strip()
            if st.startswith("- id: agent-default-model"):
                in_blk = True
            elif in_blk and st.startswith("- id:"):
                in_blk = False
            if in_blk and st.startswith("model:"):
                indent = line[: len(line) - len(line.lstrip())]
                out.append(indent + "model: " + model)
                hit = True
                continue
            out.append(line)
        if not hit:
            out += ["- id: agent-default-model", "  config:",
                    "    provider: our-free-model", "    model: " + model]
        pf.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
        r = {"ok": True, "model": model}
        if fallback:
            r["fallback"] = fallback
            r["note"] = "免费车道被上游限流，" + model + " 顶替本次"
        return r
    except Exception as e:
        return {"ok": False, "error": str(e)}


_DEFAULT_PATCH = """# DSH 工作区（headless）覆盖层。
# 官方 headless bundle 故意关掉 credentials / authorization（"one-shot jobs use
# launch-time credentials"），但市场插件（如图像生成）普遍 inject `credentials`，
# 关着就 pending。这里打开本地凭据 provider：它读 $DSH_HOME/.env 与进程环境，
# 不带交互 UI，一次性任务也能用。
- id: credentials
  disabled: false

- id: agent-default-model
  config:
    provider: our-free-model
    model: deepseek-v4.1-flash-free
"""

_DEFAULT_BUNDLES = ["@deepseek-ai/dsh-base", "dsh-our-free-model", "@deepseek-ai/dsh-headless"]


def ensure_profile() -> dict:
    """确保工作区 profile 存在，并且带齐关键覆盖（幂等，可反复调用）。

    dsh_web/dshhome 在 .gitignore 里，重装/换机会丢，所以不能靠手工建一次。
    """
    try:
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        if not PROFILE_PKG.exists():
            _write_pkg({"name": "dsh-profile-" + PROFILE, "private": True,
                        "dependencies": {},
                        "dsh": {"profile": {"bundles": list(_DEFAULT_BUNDLES)}}})
        else:
            pkg = _read_pkg()
            if not _bundles(pkg):
                pkg.setdefault("dsh", {}).setdefault("profile", {})["bundles"] = list(_DEFAULT_BUNDLES)
                _write_pkg(pkg)
        cy = PROFILE_DIR / "cordis.yml"
        if not cy.exists():
            cy.write_text("[]\n", encoding="utf-8")
        pf = PROFILE_DIR / "cordis.patch.yml"
        if not pf.exists():
            pf.write_text(_DEFAULT_PATCH, encoding="utf-8")
        else:
            s = pf.read_text(encoding="utf-8")
            add = []
            if "id: credentials" not in s:
                add.append("- id: credentials\n  disabled: false")
            if "id: agent-default-model" not in s:
                add.append("- id: agent-default-model\n  config:\n"
                           "    provider: our-free-model\n    model: deepseek-v4.1-flash-free")
            if add:
                pf.write_text(s.rstrip() + "\n\n" + "\n\n".join(add) + "\n", encoding="utf-8")
        return {"ok": True, "dir": str(PROFILE_DIR)}
    except Exception as exc:
        return {"ok": False, "error": "初始化 profile 失败：%s" % exc}


def info() -> dict:
    ensure_profile()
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
        # 任务结算后补提炼（M1）：回调由主程序注册，写入 dsh 池记忆；不阻塞本线程。
        try:
            cb = getattr(sys.modules[__name__], "_ON_SETTLE", None)
            if cb:
                cb(job)
        except Exception:
            pass


# ---------------------------------------------------------------- 对外接口

def submit(task: str, session_id: str = "") -> dict:
    task = (task or "").strip()
    if not task:
        return {"ok": False, "error": "任务不能为空"}
    if not DSH_BIN.exists():
        return {"ok": False, "error": "DSH 内核不存在：%s" % DSH_BIN}
    ensure_profile()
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


# ---------------------------------------------------------------- 插件管理
#
# 为什么不走 `dsh plugin add`：本机 pnpm 建目录符号链接直接 EBADF（管理员也不行），
# 市场那条安装链路必然失败。cordis 插件本质就是「一个能被 require 到的包 + 一条
# bundle 挂载」，所以手动把包装进 profiles/<p>/node_modules 再写进 bundles 等价。

PROFILE_DIR = DSH_HOME / "profiles" / PROFILE
NM_DIR = PROFILE_DIR / "node_modules"
PROFILE_PKG = PROFILE_DIR / "package.json"


def _read_pkg() -> dict:
    try:
        return json.loads(PROFILE_PKG.read_text(encoding="utf-8"))
    except Exception:
        return {"name": "dsh-profile-" + PROFILE, "private": True,
                "dependencies": {}, "dsh": {"profile": {"bundles": []}}}


def _write_pkg(pkg: dict) -> None:
    PROFILE_PKG.parent.mkdir(parents=True, exist_ok=True)
    PROFILE_PKG.write_text(json.dumps(pkg, ensure_ascii=False, indent=2), encoding="utf-8")


def _bundles(pkg: dict = None) -> list:
    pkg = pkg if pkg is not None else _read_pkg()
    try:
        return list(pkg["dsh"]["profile"]["bundles"])
    except Exception:
        return []


def _pkg_dir(name: str) -> pathlib.Path:
    return NM_DIR.joinpath(*name.split("/"))


def _read_plugin_pkg(name: str) -> dict:
    for cand in (_pkg_dir(name) / "package.json", NM_DIR / name / "package.json"):
        try:
            return json.loads(cand.read_text(encoding="utf-8"))
        except Exception:
            continue
    return {}


def plugins() -> dict:
    rows = []
    for name in _bundles():
        if name.startswith("@deepseek-ai/"):
            continue
        node = _read_plugin_pkg(name)
        rows.append({
            "name": name,
            "version": node.get("version") or "",
            "desc": (node.get("description") or "")[:120],
            "mounted": True,
        })
    # node_modules 里有、但没进 bundles 的（装了一半或纯依赖）
    extra = []
    try:
        for ent in NM_DIR.iterdir():
            if not ent.is_dir() or ent.name.startswith("."):
                continue
            if ent.name.startswith("@"):
                for sub in ent.iterdir():
                    nm = ent.name + "/" + sub.name
                    if _pkg_dir(nm).exists() and nm not in _bundles():
                        extra.append(nm)
            elif ent.name not in _bundles():
                extra.append(ent.name)
    except Exception:
        pass
    for name in extra:
        node = _read_plugin_pkg(name)
        rows.append({"name": name, "version": node.get("version") or "",
                     "desc": (node.get("description") or "")[:120], "mounted": False})
    return {"ok": True, "profile": PROFILE, "dir": str(NM_DIR), "rows": rows}


def _to_recycle(path: pathlib.Path) -> bool:
    """走 Windows 回收站，不做硬删。"""
    try:
        import ctypes
        from ctypes import wintypes

        class _OP(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                        ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                        ("fFlags", ctypes.c_uint16),
                        ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p),
                        ("lpszProgressTitle", wintypes.LPCWSTR)]

        op = _OP()
        op.wFunc = 3  # FO_DELETE
        op.pFrom = str(path.resolve()) + "\0\0"
        op.fFlags = 0x40 | 0x10  # ALLOWUNDO | NOCONFIRMATION
        return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0
    except Exception:
        return False


def _stage() -> pathlib.Path:
    p = ROOT / "_stage"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _write_pkg_patch_bundle(name: str, on: bool) -> dict:
    """只改挂载列表（不动目录）：on=True 插到内核包之前，False 摘掉。"""
    pkg = _read_pkg()
    bs = _bundles(pkg)
    if on:
        if name not in bs:
            idx = 0
            for i, b in enumerate(bs):
                if b.startswith("@deepseek-ai/"):
                    idx = i
            bs.insert(idx, name)
    else:
        bs = [b for b in bs if b != name]
    pkg.setdefault("dsh", {}).setdefault("profile", {})["bundles"] = bs
    _write_pkg(pkg)
    return {"ok": True, "bundles": bs}


def _module_imports(name: str) -> tuple:
    """能不能在 profile 里被 Node 解析并加载（抓缺依赖，不抓服务缺失）。"""
    node = _pick_node()
    code = ("import(%s).then(()=>process.exit(0),"
            "e=>{console.error(String((e&&e.message)||e));process.exit(1)})") % json.dumps(name)
    flags = 0x08000000 if os.name == "nt" else 0
    try:
        p = subprocess.run([node, "--input-type=module", "-e", code],
                           cwd=str(PROFILE_DIR), capture_output=True, text=True,
                           timeout=60, encoding="utf-8", errors="replace",
                           creationflags=flags)
    except Exception as exc:
        return False, "自检没跑起来：%s" % exc
    if p.returncode == 0:
        return True, ""
    return False, (((p.stderr or "") + (p.stdout or "")).strip()[:400]
                   or "退出码 %s" % p.returncode)


def _rollback(name: str) -> None:
    """自检没过时把刚装的包整段撤掉（目录进回收站）。"""
    try:
        pkg = _read_pkg()
        pkg.setdefault("dsh", {}).setdefault("profile", {})["bundles"] = \
            [b for b in _bundles(pkg) if b != name]
        _write_pkg(pkg)
    except Exception:
        pass
    d = _pkg_dir(name)
    if d.exists():
        _to_recycle(d)


def install_dir(src: str, mount: bool = True) -> dict:
    """把一个本地插件目录装进当前 profile。"""
    s = pathlib.Path(src)
    if not s.exists():
        return {"ok": False, "error": "目录不存在：%s" % src}
    pkg_file = s / "package.json"
    if not pkg_file.exists():
        # 允许「选中的是上层目录，插件在某个子目录里」
        subs = [d for d in s.iterdir() if d.is_dir() and (d / "package.json").exists()]
        if len(subs) == 1:
            s = subs[0]
            pkg_file = s / "package.json"
        else:
            return {"ok": False, "error": "这里没有 package.json，不像一个插件包"}

    try:
        meta = json.loads(pkg_file.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "error": "package.json 解析失败：%s" % exc}

    name = (meta.get("name") or "").strip()
    if not name:
        return {"ok": False, "error": "package.json 缺 name"}
    if _pkg_dir(name).exists():
        return {"ok": False, "error": "已装过同名插件：%s（先卸载再装）" % name}

    dst = _pkg_dir(name)
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copytree(s, dst, ignore=shutil.ignore_patterns(".git", ".github", "*.log"),
                        dirs_exist_ok=False)
    except Exception as exc:
        return {"ok": False, "error": "复制失败：%s" % exc}

    needs_mount = bool((meta.get("dsh") or {}).get("bundle"))
    pkg = _read_pkg()
    bundles = _bundles(pkg)
    if needs_mount and mount and name not in bundles:
        # 插在最后一个内核包（@deepseek-ai/*）之前，让 headless 始终收尾
        idx = 0
        for i, b in enumerate(bundles):
            if b.startswith("@deepseek-ai/"):
                idx = i
        bundles.insert(idx, name)
        pkg.setdefault("dsh", {}).setdefault("profile", {})["bundles"] = bundles
        _write_pkg(pkg)

    # 装完做一次「能不能被 Node 解析」自检。tarball 里不带 dependencies，
    # 缺依赖的包会让整个内核起不来 —— 这里拦掉并回滚，别把工作区搞挂。
    if needs_mount and mount:
        good, why = _module_imports(name)
        if not good:
            _rollback(name)
            return {"ok": False, "name": name,
                    "error": "插件加载自检失败，已自动回滚：%s" % why}

    return {
        "ok": True, "name": name, "version": meta.get("version") or "",
        "mounted": name in _bundles(_read_pkg()),
        "needs_mount": needs_mount,
        "dir": str(dst),
        "note": "" if needs_mount else "这个包没有 dsh.bundle 声明，当依赖装好了，但不会被自动挂载",
    }


def install_file(path: str) -> dict:
    """支持 .tgz（npm pack）/ .zip：解到 _stage 再按目录装。"""
    p = pathlib.Path(path)
    if not p.exists():
        return {"ok": False, "error": "文件不存在：%s" % path}
    work = _stage() / ("pkg-" + uuid.uuid4().hex[:8])
    work.mkdir(parents=True, exist_ok=True)
    try:
        if p.suffix.lower() in (".tgz", ".tar", ".gz"):
            import tarfile
            with tarfile.open(p, "r:gz") as tf:
                tf.extractall(work)
        elif p.suffix.lower() == ".zip":
            import zipfile
            with zipfile.ZipFile(p) as zf:
                zf.extractall(work)
        else:
            return {"ok": False, "error": "只支持 .tgz / .zip；目录请用「选文件夹」"}
    except Exception as exc:
        return {"ok": False, "error": "解压失败：%s" % exc}

    # npm pack 出来是 package/ 一层
    cand = work / "package" if (work / "package" / "package.json").exists() else work
    r = install_dir(str(cand))
    r["from"] = p.name
    try:
        shutil.rmtree(work, ignore_errors=True)
    except Exception:
        pass
    return r


def install_path(path: str) -> dict:
    """按路径装：目录 → install_dir，文件 → install_file。不弹对话框，粘路径最稳。"""
    p = (path or "").strip().strip('"').strip("'")
    if not p:
        return {"ok": False, "error": "先填一个路径"}
    q = pathlib.Path(p)
    if q.is_dir():
        return install_dir(p)
    if q.is_file():
        return install_file(p)
    return {"ok": False, "error": "路径不存在：%s" % p}


def uninstall(name: str) -> dict:
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "没给包名"}
    if name.startswith("@deepseek-ai/"):
        return {"ok": False, "error": "DSH 自带的内核包不能卸"}

    pkg = _read_pkg()
    bundles = _bundles(pkg)
    changed = False
    if name in bundles:
        bundles = [b for b in bundles if b != name]
        pkg.setdefault("dsh", {}).setdefault("profile", {})["bundles"] = bundles
        _write_pkg(pkg)
        changed = True

    d = _pkg_dir(name)
    if not d.exists():
        return {"ok": True, "name": name, "removed": False,
                "note": "只在 bundles 里去掉了，目录本来就不存在" if changed else "没找到这个插件"}

    ok = _to_recycle(d)
    if not ok:
        return {"ok": False, "error": "移入回收站失败：%s" % d}
    return {"ok": True, "name": name, "removed": True, "from_bundles": changed}