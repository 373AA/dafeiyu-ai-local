# -*- coding: utf-8 -*-
"""阶段 4 可选增强：git worktree 工具 + 多文件 apply_patch。

场景自动开关：普通聊天默认不暴露；agent_run/agent_send 每轮按用户任务判定为编码/改文件
场景时临时开启（scene_scope），非编码轮次自动关闭。仍可用显式环境变量覆盖：
`DFY_WORK_MODE=1`（或 DFY_DSH_WORK_MODE=1）强制开；`DFY_WORK_MODE=0` 强制关。纯标准库。

工具：
  worktree_util(action=create|list|remove, repo=..., name=..., branch=..., path=...)
  apply_patch(patch=..., base=...)

安全约定：
  * worktree 必须在 git 仓库内创建；分支默认 dfy/<name>；目录固定落在
    DFY_WORKTREE_DIR（默认 <DFY_DATA_DIR>/worktrees）下；remove 拒绝主工作树和脏工作树。
  * apply_patch 先在内存里 dry-run 全部文件，全部通过才落盘；路径禁止 ..、
    绝对路径、盘符路径和 .git/，且必须落在 base 目录内。
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time

_TRUTHY = ("1", "true", "yes", "on")
_FALSY = ("0", "false", "no", "off")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$")
_BRANCH_BAD = re.compile(r"(\.\.|[\s~^:?*\[\\]|@\{|^-|/$|\.lock$|//)")
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_SCENE = threading.local()

# 场景自动开关：只在“编码/改文件”任务轮次把两个工具临时并入工具清单；
# 普通聊天、问答、生活/工程咨询等场景保持关闭。显式环境变量优先级最高。
_STRONG_RE = re.compile(
    r"(worktree|apply_patch|工作树|打补丁|统一\s*diff|代码补丁|"
    r"git\s*(commit|push|pull|branch|checkout|merge|rebase|status|diff|worktree)|"
    r"提交代码|开分支|新建分支|重构|改代码|修改代码|修代码|修复\s*bug|改\s*bug|"
    r"写代码|写个?脚本|改脚本|编程|开发|"
    r"实现.{0,12}(功能|模块|接口|函数|组件)|加.{0,6}功能|"
    r"新增.{0,8}(文件|函数|接口|模块|功能|脚本))", re.I)
_EDIT_RE = re.compile(
    r"(修改|改动|改一下|改成|改正|修复|修一下|重构|重写|实现|新增|添加|删除|删掉|"
    r"重命名|替换|调整|优化|生成|创建|新建|写入|编辑|更新|整理|"
    r"打补丁|回滚|revert|合并|merge|\b改\b|\b写\b|编写|加上|补上)", re.I)
_CODE_RE = re.compile(
    r"(代码|源码|文件|脚本|函数|方法|模块|接口|组件|配置|"
    r"\.(py|ts|tsx|js|jsx|json|ya?ml|md|ps1|cs|html|css|toml|ini)\b|"
    r"python|typescript|javascript|powershell|测试|自检|单元测试|bug|报错|编译|构建|依赖|仓库|repo|git)", re.I)
_CONT_RE = re.compile(r"^[\s，,。.、!！?？~～]*(继续|好|好的|可以|行|嗯|对|往下|接着|下一步|开始|干吧|做吧|执行)[\s，,。.、!！?？~～]*$")


def _explicit_switch():
    """显式开关：True/False，未设置返回 None（大小写不敏感，DFY_WORK_MODE 优先）。"""
    for k in ("DFY_WORK_MODE", "DFY_DSH_WORK_MODE"):
        v = str(os.environ.get(k, "") or "").strip().lower()
        if v in _TRUTHY:
            return True
        if v in _FALSY:
            return False
    return None


def enabled():
    """是否向模型暴露 worktree_util / apply_patch。

    优先级：显式环境变量（DFY_WORK_MODE / DFY_DSH_WORK_MODE，可 1/0）>
    当前线程场景（detect_scene 的 coding 判定；由 agent_run/agent_send 每轮设置）> 关闭。
    """
    ex = _explicit_switch()
    if ex is not None:
        return ex
    return bool(get_scene().get("active"))


def _msg_text(m):
    if not isinstance(m, dict):
        return ""
    c = m.get("content")
    if isinstance(c, list):
        c = " ".join(str(x.get("text") or "") for x in c if isinstance(x, dict))
    return str(c or "")


def detect_scene(messages, opts=None):
    """根据本轮消息/显式 opts 判定是否属于编码场景，返回 {active, scene, reason, source}。"""
    ex = _explicit_switch()
    if isinstance(opts, dict):
        sc = opts.get("scene", opts.get("work_scene", opts.get("mode")))
        if sc is None and opts.get("work_mode") is True:
            sc = "coding"
        if isinstance(sc, str) and sc.strip():
            s = sc.strip().lower()
            if s in ("coding", "code", "dev", "work", "worktree", "agent", "code_task"):
                return {"active": True, "scene": "coding", "reason": "opts.scene=%s" % s, "source": "opts"}
            if s in ("chat", "daily", "life", "qa", "none", "off"):
                return {"active": False, "scene": "chat", "reason": "opts.scene=%s" % s, "source": "opts"}
    if ex is not None:
        return {"active": bool(ex), "scene": "coding" if ex else "chat",
                "reason": "env 显式开关", "source": "env"}

    users = []
    if isinstance(messages, list):
        for m in reversed(messages):
            if isinstance(m, dict) and m.get("role") == "user":
                t = _msg_text(m).strip()
                if t:
                    users.append(t)
                if len(users) >= 4:
                    break
    if not users:
        return {"active": False, "scene": "other", "reason": "无用户消息", "source": "auto"}
    primary = users[0]
    text = primary
    # 短追问（“继续/好/可以”）沿用最近几轮用户消息的场景
    if len(primary) <= 16 and _CONT_RE.match(primary) and len(users) > 1:
        text = "\n".join(users[1:4])
    m1 = _STRONG_RE.search(text)
    if m1:
        return {"active": True, "scene": "coding", "reason": "命中：" + m1.group(0)[:24], "source": "auto"}
    m2 = _EDIT_RE.search(text)
    m3 = _CODE_RE.search(text)
    if m2 and m3:
        return {"active": True, "scene": "coding",
                "reason": "编码动作：%s + %s" % (m2.group(0)[:12], m3.group(0)[:12]), "source": "auto"}
    return {"active": False, "scene": "chat", "reason": "非编码场景", "source": "auto"}


def get_scene():
    """当前线程场景状态（给诊断/提示词用）。"""
    v = getattr(_SCENE, "value", None)
    if isinstance(v, dict):
        return dict(v)
    return {"active": False, "scene": "other", "reason": "未进入任务场景", "source": "default"}


class scene_scope(object):
    """线程内临时设置场景；退出时恢复进入前的值（不污染其他请求/线程）。"""

    def __init__(self, scene):
        self.scene = dict(scene) if isinstance(scene, dict) else {
            "active": bool(scene), "scene": "coding" if scene else "chat", "source": "manual"}
        self._had = False
        self._prev = None

    def __enter__(self):
        self._had = hasattr(_SCENE, "value")
        self._prev = getattr(_SCENE, "value", None)
        _SCENE.value = self.scene
        return self.scene

    def __exit__(self, *exc):
        if self._had:
            _SCENE.value = self._prev
        else:
            try:
                delattr(_SCENE, "value")
            except Exception:
                pass
        return False


def default_base():
    for k in ("DFY_WORKSPACE", "DFY_PROJECT_DIR"):
        v = str(os.environ.get(k, "")).strip()
        if v and os.path.isdir(v):
            return os.path.abspath(v)
    return os.path.abspath(os.getcwd())


def worktree_root():
    v = str(os.environ.get("DFY_WORKTREE_DIR", "")).strip()
    if v:
        return os.path.abspath(v)
    data = str(os.environ.get("DFY_DATA_DIR", "")).strip()
    if not data:
        data = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    return os.path.abspath(os.path.join(data, "worktrees"))


def _run_git(args, cwd=None, timeout=45):
    try:
        p = subprocess.run(["git"] + list(args), cwd=cwd, capture_output=True,
                           timeout=timeout, text=True, encoding="utf-8", errors="replace")
        return p.returncode, (p.stdout or ""), (p.stderr or "")
    except FileNotFoundError:
        return 127, "", "找不到 git 命令"
    except subprocess.TimeoutExpired:
        return 124, "", "git 超时"
    except Exception as e:
        return 1, "", "%s: %s" % (type(e).__name__, e)


def _repo_root(repo):
    if not repo:
        raise ValueError("缺少 repo（git 仓库路径）")
    p = os.path.abspath(os.path.expanduser(str(repo)))
    if not os.path.isdir(p):
        raise ValueError("仓库目录不存在：%s" % p)
    rc, out, err = _run_git(["-C", p, "rev-parse", "--show-toplevel"])
    if rc != 0 or not out.strip():
        raise ValueError("不是 git 仓库：%s（%s）" % (p, (err or out).strip()[:200]))
    return os.path.abspath(out.strip().splitlines()[0])


def _porcelain(repo):
    rc, out, err = _run_git(["-C", repo, "worktree", "list", "--porcelain"])
    if rc != 0:
        raise RuntimeError("git worktree list 失败：%s" % (err or out).strip()[:300])
    items = []
    cur = {}
    for line in out.splitlines():
        line = line.rstrip("\r")
        if not line.strip():
            if cur:
                items.append(cur)
                cur = {}
            continue
        if line.startswith("worktree "):
            cur["path"] = line[len("worktree "):].strip()
        elif line.startswith("HEAD "):
            cur["head"] = line[len("HEAD "):].strip()
        elif line.startswith("branch "):
            b = line[len("branch "):].strip()
            cur["branch"] = b[len("refs/heads/"):] if b.startswith("refs/heads/") else b
        elif line == "detached":
            cur["detached"] = True
    if cur:
        items.append(cur)
    return items


def worktree_create(repo, name, branch=""):
    root = _repo_root(repo)
    name = str(name or "").strip()
    if not _NAME_RE.match(name):
        raise ValueError("name 只允许字母数字开头、含字母数字 . _ -，长度 1-60")
    branch = str(branch or "").strip() or ("dfy/" + name)
    if _BRANCH_BAD.search(branch) or branch.startswith("/") or branch.endswith("/"):
        raise ValueError("分支名不合法：%s" % branch)
    rc, out, _ = _run_git(["-C", root, "show-ref", "--verify", "--quiet",
                           "refs/heads/" + branch])
    if rc == 0:
        raise ValueError("分支已存在：%s" % branch)
    base = worktree_root()
    os.makedirs(base, exist_ok=True)
    dest = os.path.abspath(os.path.join(base, os.path.basename(root) + "-" + name))
    if os.path.exists(dest):
        raise ValueError("worktree 目录已存在：%s" % dest)
    rc, out, err = _run_git(["-C", root, "worktree", "add", "-b", branch, dest, "HEAD"], timeout=90)
    if rc != 0:
        raise RuntimeError("git worktree add 失败：%s" % ((err or out).strip()[:400]))
    rc, head, _ = _run_git(["-C", dest, "rev-parse", "--short", "HEAD"])
    return {"ok": True, "repo": root, "path": dest, "branch": branch,
            "name": name, "head": head.strip() if rc == 0 else ""}


def worktree_list(repo):
    root = _repo_root(repo)
    items = _porcelain(root)
    main = os.path.normcase(os.path.abspath(items[0]["path"])) if items else ""
    for it in items:
        it["main"] = bool(main and os.path.normcase(os.path.abspath(it["path"])) == main)
    return {"ok": True, "repo": root, "worktrees": items, "count": len(items)}


def worktree_remove(repo, path):
    root = _repo_root(repo)
    path = os.path.abspath(os.path.expanduser(str(path or "")))
    if not path:
        raise ValueError("缺少 path（要移除的 worktree 路径）")
    items = _porcelain(root)
    match = None
    for it in items:
        if os.path.normcase(os.path.abspath(it["path"])) == os.path.normcase(path):
            match = it
            break
    if not match:
        raise ValueError("不是该仓库登记过的 worktree：%s" % path)
    if os.path.normcase(os.path.abspath(items[0]["path"])) == os.path.normcase(path):
        raise ValueError("不能移除主工作树：%s" % path)
    if os.path.isdir(path):
        rc, out, err = _run_git(["-C", path, "status", "--porcelain"])
        if rc != 0:
            raise RuntimeError("检查 worktree 状态失败：%s" % (err or out).strip()[:300])
        if out.strip():
            raise ValueError("worktree 有未提交改动，拒绝移除：%s" % path)
    rc, out, err = _run_git(["-C", root, "worktree", "remove", path], timeout=90)
    if rc != 0:
        raise RuntimeError("git worktree remove 失败：%s" % ((err or out).strip()[:400]))
    _run_git(["-C", root, "worktree", "prune"])
    return {"ok": True, "removed": path, "repo": root}


def tool_worktree(args):
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "").strip().lower()
    if action == "create":
        return worktree_create(args.get("repo"), args.get("name"), args.get("branch"))
    if action == "list":
        return worktree_list(args.get("repo"))
    if action == "remove":
        return worktree_remove(args.get("repo"), args.get("path"))
    raise ValueError("action 必须是 create / list / remove")


# ---------------------------------------------------------------- apply_patch

def _clean_patch_path(raw):
    p = str(raw or "").strip()
    if "\t" in p:
        p = p.split("\t", 1)[0].strip()
    if len(p) >= 2 and p[0] == '"' and p[-1] == '"':
        p = p[1:-1]
    if p == "/dev/null":
        return None
    p = p.replace("\\", "/")
    if p.startswith("a/") or p.startswith("b/"):
        p = p[2:]
    if not p:
        raise ValueError("补丁里的文件路径为空")
    if p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        raise ValueError("拒绝绝对路径：%s" % p)
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts):
        raise ValueError("拒绝包含 .. 的路径：%s" % p)
    if any(x == ".git" for x in parts):
        raise ValueError("拒绝修改 .git 内文件：%s" % p)
    if not parts:
        raise ValueError("补丁路径不合法：%s" % p)
    return "/".join(parts)


def _parse_hunks(lines, start):
    """从 start 位置解析连续 hunk，返回 (hunks, next_i)。"""
    hunks = []
    i = start
    n = len(lines)
    while i < n and lines[i].startswith("@@"):
        m = _HUNK_RE.match(lines[i])
        if not m:
            raise ValueError("无法解析 hunk 头：%s" % lines[i][:120])
        old_start = int(m.group(1))
        old_cnt = int(m.group(2)) if m.group(2) is not None else 1
        new_start = int(m.group(3))
        new_cnt = int(m.group(4)) if m.group(4) is not None else 1
        i += 1
        old_left, new_left = old_cnt, new_cnt
        ops = []
        while old_left > 0 or new_left > 0:
            if i >= n:
                raise ValueError("hunk 行数不足：期望旧 %d 新 %d" % (old_cnt, new_cnt))
            line = lines[i]
            if line.startswith("\\"):
                i += 1
                continue
            if line.startswith(" "):
                if old_left <= 0 or new_left <= 0:
                    raise ValueError("hunk 上下文行数超出声明")
                ops.append((" ", line[1:]))
                old_left -= 1
                new_left -= 1
            elif line.startswith("-"):
                if old_left <= 0:
                    raise ValueError("hunk 删除行数超出声明")
                ops.append(("-", line[1:]))
                old_left -= 1
            elif line.startswith("+"):
                if new_left <= 0:
                    raise ValueError("hunk 新增行数超出声明")
                ops.append(("+", line[1:]))
                new_left -= 1
            elif line == "" and old_left > 0 and new_left > 0:
                # 某些工具会把空上下文行写成完全空行
                ops.append((" ", ""))
                old_left -= 1
                new_left -= 1
            else:
                raise ValueError("hunk 内出现无法识别的行：%s" % line[:120])
            i += 1
        while i < n and lines[i].startswith("\\"):
            i += 1
        hunks.append({"old_start": old_start, "old_cnt": old_cnt,
                      "new_start": new_start, "new_cnt": new_cnt, "ops": ops})
    if not hunks:
        raise ValueError("补丁块缺少 @@ hunk")
    return hunks, i


def _parse_patch(patch):
    """解析统一 diff，返回 [{old_path, new_path, hunks}, ...]。"""
    lines = str(patch or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    files = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if line.startswith("--- ") and i + 1 < n and lines[i + 1].startswith("+++ "):
            old_raw = line[4:]
            new_raw = lines[i + 1][4:]
            i += 2
            hunks, i = _parse_hunks(lines, i)
            files.append({"old_path": _clean_patch_path(old_raw),
                          "new_path": _clean_patch_path(new_raw),
                          "hunks": hunks})
            continue
        i += 1
    if not files:
        raise ValueError("没有找到统一 diff（需要 --- / +++ / @@ 头）")
    return files


def _apply_hunks(text, hunks, rel):
    """把 hunks 应用到 text（str 或 None），返回新文本。"""
    existed = text is not None
    src = text if existed else ""
    eol = "\r\n" if "\r\n" in src else "\n"
    trailing = src.endswith(("\n", "\r")) if src else True
    lines = src.splitlines()
    offset = 0
    added = removed = 0
    for h in hunks:
        old_seq = [body for op, body in h["ops"] if op in (" ", "-")]
        new_seq = [body for op, body in h["ops"] if op in (" ", "+")]
        added += sum(1 for op, _ in h["ops"] if op == "+")
        removed += sum(1 for op, _ in h["ops"] if op == "-")
        idx = (h["old_start"] - 1 if h["old_start"] > 0 else 0) + offset
        if idx < 0:
            idx = 0
        got = lines[idx:idx + len(old_seq)]
        if got != old_seq:
            raise ValueError("上下文不匹配：%s（hunk 起始行 %d，期望 %r，实际 %r）"
                             % (rel, h["old_start"],
                                "\\n".join(old_seq)[:120], "\\n".join(got)[:120]))
        lines[idx:idx + len(old_seq)] = new_seq
        offset += len(new_seq) - len(old_seq)
    out = eol.join(lines)
    if lines and trailing:
        out += eol
    if lines and not existed and not text:
        # 新建文件默认以换行结尾
        out = eol.join(lines) + eol
    return out, added, removed


def apply_patch(patch, base=""):
    base_dir = os.path.abspath(os.path.expanduser(str(base or "").strip())) if str(base or "").strip() else default_base()
    if not os.path.isdir(base_dir):
        raise ValueError("base 目录不存在：%s" % base_dir)
    parsed = _parse_patch(patch)
    virtual = {}
    order = []
    stats = {}
    for block in parsed:
        old_p = block["old_path"]
        new_p = block["new_path"]
        if old_p is None and new_p is None:
            raise ValueError("补丁块旧/新路径都是 /dev/null")
        rel = new_p if new_p is not None else old_p
        if rel not in virtual:
            ap = os.path.abspath(os.path.join(base_dir, rel))
            try:
                if os.path.commonpath([base_dir, ap]) != base_dir:
                    raise ValueError("路径越出 base 目录：%s" % rel)
            except ValueError:
                raise ValueError("路径越出 base 目录：%s" % rel)
            if os.path.isdir(ap):
                raise ValueError("目标是目录不是文件：%s" % rel)
            if os.path.isfile(ap):
                with open(ap, "r", encoding="utf-8", newline="") as f:
                    virtual[rel] = f.read()
            else:
                virtual[rel] = None
        cur = virtual[rel]
        if old_p is None:
            # 新建文件
            if cur is not None:
                raise ValueError("新建文件的补丁但目标已存在：%s" % rel)
            if new_p is None:
                raise ValueError("新建文件缺少 +++ 路径")
        elif new_p is None:
            # 删除文件
            if cur is None:
                raise ValueError("删除补丁但目标不存在：%s" % rel)
        else:
            if old_p != new_p:
                raise ValueError("暂不支持重命名补丁（%s -> %s）" % (old_p, new_p))
            if cur is None:
                raise ValueError("修改补丁但目标不存在：%s" % rel)
        new_text, added, removed = _apply_hunks(
            cur if old_p is not None else None, block["hunks"], rel)
        if new_p is None:
            if new_text.strip():
                raise ValueError("删除补丁应用后文件仍有内容：%s" % rel)
            action = "delete"
            virtual[rel] = None
        elif cur is None:
            action = "create"
            virtual[rel] = new_text
        else:
            action = "update"
            virtual[rel] = new_text
        if rel not in order:
            order.append(rel)
        st = stats.setdefault(rel, {"path": rel, "action": action,
                                    "added": 0, "removed": 0})
        st["action"] = action
        st["added"] += added
        st["removed"] += removed

    # 全部 dry-run 通过，开始落盘；任一写入失败就回滚已写文件
    written = []
    originals = {}
    try:
        for rel in order:
            ap = os.path.abspath(os.path.join(base_dir, rel))
            if os.path.commonpath([base_dir, ap]) != base_dir:
                raise ValueError("路径越出 base 目录：%s" % rel)
            existed = os.path.isfile(ap)
            originals[ap] = (existed, open(ap, "rb").read() if existed else None)
            action = stats[rel]["action"]
            if action == "delete":
                if existed:
                    os.remove(ap)
                    written.append((ap, action))
                continue
            parent = os.path.dirname(ap)
            os.makedirs(parent, exist_ok=True)
            tmp = ap + ".dfy-patch-tmp-%d" % os.getpid()
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                f.write(virtual[rel])
            os.replace(tmp, ap)
            written.append((ap, action))
    except Exception:
        for ap, action in reversed(written):
            try:
                existed, data = originals.get(ap, (False, None))
                if action == "create":
                    if os.path.isfile(ap):
                        os.remove(ap)
                elif existed and data is not None:
                    with open(ap, "wb") as f:
                        f.write(data)
            except Exception:
                pass
        raise
    total_add = sum(stats[r]["added"] for r in order)
    total_rem = sum(stats[r]["removed"] for r in order)
    return {
        "ok": True,
        "base": base_dir,
        "files": [stats[r] for r in order],
        "total_added": total_add,
        "total_removed": total_rem,
    }


def tool_apply_patch(args):
    args = args if isinstance(args, dict) else {}
    patch = args.get("patch")
    if not isinstance(patch, str) or not patch.strip():
        raise ValueError("缺少 patch（统一 diff 文本）")
    return apply_patch(patch, args.get("base") or "")


def tool_defs():
    """开启后并入 dfy_tools 的工具定义。"""
    return [
        {
            "name": "worktree_util",
            "label": "Git 工作树",
            "desc": ("给代码任务开一个独立的 git worktree 副本，避免直接改主工作区。"
                     "action=create 需要 repo 和 name（可选 branch，默认 dfy/<name>）；"
                     "list 列出 repo 的 worktree；remove 需要 repo 和 path（拒绝主工作树和有未提交改动的）。"
                     "不在 git 仓库里会明确报错。"),
            "level": "exec",
            "timeout": 120,
            "params": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["create", "list", "remove"],
                               "description": "要做的动作"},
                    "repo": {"type": "string", "description": "git 仓库根目录或子目录绝对路径"},
                    "name": {"type": "string", "description": "create 时的短名，字母数字 . _ -"},
                    "branch": {"type": "string", "description": "create 时可选的 branch 名，默认 dfy/<name>"},
                    "path": {"type": "string", "description": "remove 时要移除的 worktree 路径"},
                },
                "required": ["action", "repo"],
            },
        },
        {
            "name": "apply_patch",
            "label": "应用补丁",
            "desc": ("按统一 diff 格式一次创建/修改/删除多个文本文件，全部先校验再落盘，"
                     "任一文件上下文不匹配就一个字节都不写。只允许修改 base 目录内的文件。"),
            "level": "write",
            "timeout": 30,
            "params": {
                "type": "object",
                "properties": {
                    "patch": {"type": "string", "description": "统一 diff 全文（--- / +++ / @@）"},
                    "base": {"type": "string", "description": "可选的 base 目录绝对路径，默认当前工作区"},
                },
                "required": ["patch"],
            },
        },
    ]


def context_hint():
    """开启时给 system 补的一小段说明；关闭返回空串。"""
    if not enabled():
        return ""
    st = get_scene()
    why = st.get("reason") or ("显式开关" if _explicit_switch() is not None else "场景自动")
    return (
        "[工作模式工具 · 本轮已开启（%s）]\n"
        "本轮可用 worktree_util 与 apply_patch。改代码前优先用 worktree_util(create) 开独立副本，"
        "再在其路径下用 apply_patch 提交统一 diff；默认工作目录：%s。" % (why, default_base())
    )