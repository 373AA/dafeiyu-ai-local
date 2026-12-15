# -*- coding: utf-8 -*-
"""写前快照：用仓库自己的 git 给「AI 即将改文件」这一刻存个档。

为什么不用 .bak：
    复制文件当回退，只能回到「上一次复制」，而且仓库里已经躺着 15 个
    *.py.bak-*（1.2MB）和 2 份 legacy-app.js.bak。git 存的是树对象，
    能 diff 出「它到底改了哪几行」，也能只回滚其中一个文件。

怎么存：
    git stash create       —— 只读地把当前工作区做成一个 commit 对象，
                              不动工作区、不动暂存区、不切分支（关键）。
    git update-ref refs/dfy-snap/<时间>-<标签> <sha>
                           —— 打个 ref 让这个对象不被 gc 回收。

只管已跟踪文件：stash create 不含未跟踪的新文件。改坏现有文件是最常见的
事故，新建文件是加法，风险低——这个取舍是有意的。

约定：
    · 全程不抛异常，出错就返回 {"ok": False, "error": ...}，调用方当旁路。
    · 20 秒内重复调用直接复用上一个快照（一次对话连写 5 个文件不需要 5 份）。
    · DFY_SNAPSHOT=0 可整体关掉。

手工用法：
    python dfy_snapshot.py list            # 最近 10 个快照
    python dfy_snapshot.py diff <sha>      # 快照 vs 现在，改了什么
    python dfy_snapshot.py restore <sha> --paths a.py b.py
"""

import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
KEEP_REFS = 100
DEFAULT_MIN_INTERVAL = 20.0

_last = {"ts": 0.0, "sha": "", "label": ""}
_ctx = {"repo": None, "gitdir": None}


# ---------------------------------------------------------------- 基础设施

def _run(args, cwd, timeout=15):
    """调 git：不弹黑窗、不阻塞太久、失败返回 (rc, out, err)。"""
    kw = {}
    if os.name == "nt":
        # pythonw 起的进程里跑 git，不设这个会闪一下黑框
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        p = subprocess.run(
            args, cwd=cwd, capture_output=True, timeout=timeout, **kw
        )
        out = (p.stdout or b"").decode("utf-8", "replace").strip()
        err = (p.stderr or b"").decode("utf-8", "replace").strip()
        return p.returncode, out, err
    except subprocess.TimeoutExpired:
        return -1, "", "timeout"
    except Exception as e:
        return -1, "", "%s: %s" % (type(e).__name__, e)


def find_repo(start=None):
    """从当前文件往上找 .git；DFY_REPO 可强制指定。找不到返回空串。"""
    if _ctx["repo"]:
        return _ctx["repo"]
    forced = (os.environ.get("DFY_REPO") or "").strip()
    if forced and os.path.isdir(os.path.join(forced, ".git")):
        _ctx["repo"] = forced
        return forced
    cur = os.path.abspath(start or HERE)
    for _ in range(12):
        if os.path.exists(os.path.join(cur, ".git")):
            _ctx["repo"] = cur
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    _ctx["repo"] = ""
    return ""


def _gitdir(repo):
    if _ctx["gitdir"]:
        return _ctx["gitdir"]
    rc, out, _ = _run(["git", "rev-parse", "--git-dir"], repo)
    if rc != 0 or not out:
        return ""
    path = out if os.path.isabs(out) else os.path.join(repo, out)
    _ctx["gitdir"] = os.path.abspath(path)
    return _ctx["gitdir"]


def _log_path(repo):
    gd = _gitdir(repo)
    return os.path.join(gd, "dfy-snapshots.jsonl") if gd else ""


def _enabled():
    return (os.environ.get("DFY_SNAPSHOT") or "1").strip() not in ("0", "false", "off")


def _slug(text, limit=24):
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "-", text or "").strip("-")
    return (s or "snap")[:limit]


# ---------------------------------------------------------------- 核心

def snapshot(label="", min_interval=DEFAULT_MIN_INTERVAL, force=False):
    """给当前工作区存一份快照。

    返回 {"ok", "sha", "ref", "reused", "changed", "note"}；任何失败都只返回
    ok=False，不抛。
    """
    if not _enabled():
        return {"ok": False, "error": "disabled", "reused": False}

    repo = find_repo()
    if not repo:
        return {"ok": False, "error": "no-repo", "reused": False}

    now = time.time()
    if (not force and _last["sha"] and now - _last["ts"] < float(min_interval or 0)):
        return {"ok": True, "sha": _last["sha"], "ref": "", "reused": True,
                "changed": 0, "note": "%.0fs 内复用" % (now - _last["ts"])}

    rc, dirty, err = _run(["git", "status", "--porcelain"], repo)
    if rc != 0:
        return {"ok": False, "error": "status: %s" % (err or rc), "reused": False}
    if not dirty:
        _last.update(ts=now, sha="", label=label)
        return {"ok": True, "sha": "", "ref": "", "reused": False,
                "changed": 0, "note": "工作区干净，无需快照"}

    # stash create：只读，不改工作区
    rc, sha, err = _run(["git", "stash", "create"], repo, timeout=20)
    if rc != 0 or not sha:
        return {"ok": False, "error": "stash create: %s" % (err or "空结果"), "reused": False}

    ts = time.strftime("%Y%m%d-%H%M%S")
    ref = "refs/dfy-snap/%s-%s" % (ts, _slug(label))
    rc, _, err = _run(["git", "update-ref", ref, sha], repo)
    if rc != 0:
        return {"ok": False, "error": "update-ref: %s" % err, "reused": False, "sha": sha}

    files = len([x for x in dirty.splitlines() if x.strip()])
    rec = {"ts": ts, "epoch": int(now), "sha": sha, "ref": ref,
           "label": label or "", "files": files,
           "cwd": repo}
    try:
        lp = _log_path(repo)
        if lp:
            with open(lp, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass

    _prune(repo)
    _last.update(ts=now, sha=sha, label=label)
    return {"ok": True, "sha": sha, "ref": ref, "reused": False,
            "changed": files, "note": ""}


def _prune(repo):
    """只留最近 KEEP_REFS 个 ref，旧的删掉（对象仍可被子提交引用，不影响）。"""
    try:
        rc, out, _ = _run(["git", "for-each-ref", "--sort=-refname",
                           "--format=%(refname)", "refs/dfy-snap/"], repo)
        if rc != 0 or not out:
            return
        refs = [x for x in out.splitlines() if x.strip()]
        for r in refs[KEEP_REFS:]:
            _run(["git", "update-ref", "-d", r], repo)
    except Exception:
        pass


def list_snapshots(limit=10):
    """最近若干快照（读 gitdir 里的 jsonl，倒序）。"""
    repo = find_repo()
    if not repo:
        return []
    lp = _log_path(repo)
    if not lp or not os.path.isfile(lp):
        return []
    rows = []
    try:
        with open(lp, encoding="utf-8", errors="ignore") as f:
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
    return list(reversed(rows))[: max(1, int(limit or 10))]


def diff(sha, stat_only=True, repo=None):
    """快照 vs 当前工作区。stat_only=True 只给 --stat。"""
    repo = repo or find_repo()
    if not repo or not sha:
        return {"ok": False, "error": "no-repo/no-sha", "text": ""}
    args = ["git", "diff", sha]
    if stat_only:
        args.append("--stat")
    rc, out, err = _run(args, repo, timeout=20)
    return {"ok": rc == 0, "text": out or err, "error": "" if rc == 0 else err}


def restore(sha, paths=None, repo=None, allow_all=False):
    """把 sha 里的文件恢复到工作区（不碰暂存区、不提交）。

    paths 为空时必须 allow_all=True —— 整树回滚太危险，不给默认。
    """
    repo = repo or find_repo()
    if not repo or not sha:
        return {"ok": False, "error": "no-repo/no-sha"}
    paths = [p for p in (paths or []) if p]
    if not paths and not allow_all:
        return {"ok": False, "error": "拒绝整树回滚：请给 paths，或 allow_all=True"}
    args = ["git", "restore", "--source=%s" % sha, "--worktree", "--"] + (paths or ["."])
    rc, out, err = _run(args, repo, timeout=30)
    return {"ok": rc == 0, "text": out or err,
            "error": "" if rc == 0 else err,
            "restored": paths or ["(全部)"]}


def status():
    """给设置页/探针看的一行状态。"""
    repo = find_repo()
    if not repo:
        return {"ok": False, "repo": "", "enabled": _enabled(), "count": 0}
    rows = list_snapshots(1)
    return {"ok": True, "repo": repo, "enabled": _enabled(),
            "count": len(list_snapshots(KEEP_REFS)),
            "latest": rows[0] if rows else None}


# ---------------------------------------------------------------- 命令行

def _main(argv):
    cmd = (argv[1] if len(argv) > 1 else "status").lower()
    if cmd == "snapshot":
        print(json.dumps(snapshot("manual", min_interval=0, force=True),
                         ensure_ascii=False, indent=2))
    elif cmd == "list":
        rows = list_snapshots(10)
        if not rows:
            print("（还没有快照）")
        for r in rows:
            print("%s  %s  %2d 文件  %s" % (r.get("ts"), (r.get("sha") or "")[:8],
                                           r.get("files") or 0, r.get("label") or ""))
    elif cmd == "diff":
        sha = argv[2] if len(argv) > 2 else ""
        print(diff(sha).get("text") or "（无差异或参数不对）")
    elif cmd == "restore":
        sha = argv[2] if len(argv) > 2 else ""
        paths = []
        if "--paths" in argv:
            i = argv.index("--paths")
            paths = argv[i + 1:]
        print(json.dumps(restore(sha, paths, allow_all=not paths), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(status(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
