# -*- coding: utf-8 -*-
"""阶段 2b：Git 更新检查 / 状态 / 自动更新循环（从大肥鱼AI.py 机械搬运，行为不变）。"""
import json
import os
import subprocess
import sys
import threading

import dfy_paths as _paths
from dfy_settings_api import load_setting

base = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = _paths.ensure(_paths.data_dir())


def _git(*args, timeout=40):
    """跑一条 git 命令（不弹黑窗）。返回 (返回码, 输出)。"""
    try:
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = subprocess.run(["git", "-C", _repo_dir()] + list(args),
                           capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", creationflags=flags)
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except Exception as e:
        return -1, str(e)


def _repo_dir():
    """仓库目录。优先用模块级 base（应用里一定有），兜底再算 __file__。"""
    try:
        return base
    except NameError:
        return os.path.dirname(os.path.abspath(__file__))


_UPDATE_STATE = {"checked": 0, "behind": 0, "log": "", "error": "",
                 "local": "", "remote": "", "busy": False}


_UPDATE_LOCK = threading.Lock()


_UPDATE_TTL = 300


_AUTO_INTERVAL = 1800


def _update_source():
    """更新源仓库。读 <数据目录>/update_source.json，不写死在代码里：
        {"repo": "https://github.com/你/仓库.git", "branch": "master"}
    repo 留空就沿用 git 里现有的 origin。"""
    p = os.path.join(DATA_DIR, "update_source.json")
    cfg = {"repo": "", "branch": "master"}
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f) or {}
        for k in ("repo", "branch"):
            if isinstance(d.get(k), str):
                cfg[k] = d[k].strip()
    except Exception:
        pass
    return cfg


def _ensure_update_remote():
    """把 origin 对齐到配置里的仓库，再说 fetch / 比较。"""
    repo = (_update_source().get("repo") or "").strip()
    if not repo:
        return
    rc, cur = _git("remote", "get-url", "origin", timeout=15)
    if rc != 0:
        _git("remote", "add", "origin", repo, timeout=15)
    elif repo not in (cur or ""):
        _git("remote", "set-url", "origin", repo, timeout=15)


def _git_dirty_count():
    """已跟踪文件的改动数；未跟踪文件（聊天记录/workspace）不算，免得天天假报警。"""
    rc, out = _git("status", "--porcelain", "--untracked-files=no", timeout=20)
    if rc != 0:
        return -1
    return len([ln for ln in out.splitlines() if ln.strip()])


def _update_snapshot(cached=False):
    with _UPDATE_LOCK:
        s = dict(_UPDATE_STATE)
    s.pop("busy", None)
    s["ok"] = not bool(s.get("error"))
    s["cached"] = bool(cached)
    s["dirty"] = _git_dirty_count()
    s["auto"] = (str(load_setting("autoUpdate") or "") == "1")
    return s


def check_update(force=False):
    """检查 Git 有无新提交：只 fetch，不改工作区。后台与手动按钮共用。"""
    import time as _t
    now = _t.time()
    with _UPDATE_LOCK:
        if _UPDATE_STATE["busy"]:
            return _update_snapshot(cached=True)
        if (not force and _UPDATE_STATE["checked"]
                and now - _UPDATE_STATE["checked"] < _UPDATE_TTL):
            return _update_snapshot(cached=True)
        _UPDATE_STATE["busy"] = True
    try:
        _ensure_update_remote()
        _br = (_update_source().get("branch") or "master").strip() or "master"
        rc, out = _git("fetch", "--quiet", "origin", timeout=45)
        if rc != 0:
            with _UPDATE_LOCK:
                _UPDATE_STATE.update({"checked": now,
                                      "error": "拉取失败（网络？）: " + out[-180:]})
            return _update_snapshot()
        rc2, cnt = _git("rev-list", "--count", "HEAD..origin/" + _br)
        if rc2 != 0:
            with _UPDATE_LOCK:
                _UPDATE_STATE.update({"checked": now,
                                      "error": "读不到远端分支: " + (cnt or "")[-180:]})
            return _update_snapshot()
        try:
            n = int((cnt or "0").split()[0])
        except Exception:
            n = 0
        log = _git("log", "--oneline", "HEAD..origin/" + _br, "-8")[1] if n else ""
        local = _git("rev-parse", "--short", "HEAD")[1].strip()
        remote = _git("rev-parse", "--short", "origin/" + _br)[1].strip()
        with _UPDATE_LOCK:
            _UPDATE_STATE.update({"checked": now, "behind": n, "log": log,
                                  "error": "", "local": local, "remote": remote})
        return _update_snapshot()
    finally:
        with _UPDATE_LOCK:
            _UPDATE_STATE["busy"] = False


def update_status():
    """前端启动时读缓存状态，不触发网络请求。"""
    return _update_snapshot(cached=True)


def do_update():
    """快进到 Git 最新。工作区有未提交改动时拒绝，绝不覆盖本地代码。"""
    dirty = _git_dirty_count()
    if dirty != 0:
        tip = ("本地有 %d 处未提交改动，已跳过更新（不会覆盖你的代码）。\n" % dirty
               if dirty > 0 else "读不到工作区状态，已跳过更新。\n")
        return {"ok": False, "out": tip + "请先提交或撤销改动，再点更新。"}
    _br = (_update_source().get("branch") or "master").strip() or "master"
    rc, out = _git("pull", "--ff-only", "origin", _br, timeout=150)
    if rc == 0:
        import time as _t
        with _UPDATE_LOCK:
            _UPDATE_STATE.update({"behind": 0, "log": "", "checked": _t.time()})
    return {"ok": rc == 0, "out": out[-600:]}


def auto_update_loop():
    """后台：启动后延迟检查，之后每 30 分钟复查；自动安装仅在工作区干净时发生。"""
    import time as _t
    _t.sleep(10)
    while True:
        try:
            if str(load_setting("autoCheck") or "1") != "0":
                r = check_update(force=True)
                if (r.get("ok") and r.get("behind", 0) > 0
                        and str(load_setting("autoUpdate") or "") == "1"
                        and r.get("dirty") == 0):
                    do_update()
        except Exception:
            pass
        _t.sleep(_AUTO_INTERVAL)
