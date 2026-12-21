# -*- coding: utf-8 -*-
"""项目约定注入（阶段 4）。

从当前项目目录向上找最近的 `AGENTS.md` / `大肥鱼.md`（同目录下两者都收，先 AGENTS.md），
拼成一段 ≤4KB 的提示词追加到 system。纯标准库，任何异常都原样返回 msgs，绝不影响对话。

开关与路径：
  DFY_NO_PROJECT_DOC=1     关闭注入
  DFY_PROJECT_DIR=<dir>    首选起点目录
  DFY_WORKSPACE=<dir>      次选起点目录
  都没设时用 os.getcwd()
"""
import os

MAX_BYTES = 4096
DOC_NAMES = ("AGENTS.md", "大肥鱼.md")
_TRUTHY_OFF = ("1", "true", "yes", "on")


def enabled():
    return str(os.environ.get("DFY_NO_PROJECT_DOC", "")).strip().lower() not in _TRUTHY_OFF


def _start_dir(start=None):
    for cand in (start, os.environ.get("DFY_PROJECT_DIR"), os.environ.get("DFY_WORKSPACE")):
        if cand:
            try:
                p = os.path.abspath(os.path.expanduser(str(cand)))
            except Exception:
                continue
            if os.path.isdir(p):
                return p
    return os.path.abspath(os.getcwd())


def find_docs(start=None):
    """从起点向上找最近一层包含约定文件的目录；返回该层文件绝对路径列表。"""
    d = _start_dir(start)
    seen = set()
    for _ in range(64):
        if not d or d in seen:
            break
        seen.add(d)
        hit = []
        for name in DOC_NAMES:
            p = os.path.join(d, name)
            if os.path.isfile(p):
                hit.append(p)
        if hit:
            return hit
        parent = os.path.dirname(d)
        if not parent or parent == d:
            break
        d = parent
    return []


def _cap_utf8(text, max_bytes):
    raw = str(text or "")
    if max_bytes <= 0:
        return ""
    b = raw.encode("utf-8")
    if len(b) <= max_bytes:
        return raw
    suffix = "\n…（项目约定超过 4KB，后文已截断）"
    sb = suffix.encode("utf-8")
    if len(sb) >= max_bytes:
        return b[:max_bytes].decode("utf-8", "ignore")
    return b[:max_bytes - len(sb)].decode("utf-8", "ignore") + suffix


def build_block(start=None, max_bytes=MAX_BYTES):
    """返回可直接追加进 system 的块；没有约定文件返回空串。总长（UTF-8）≤ max_bytes。"""
    try:
        files = find_docs(start)
        if not files:
            return ""
        parts = []
        for p in files:
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as f:
                    txt = f.read()
            except Exception:
                continue
            txt = (txt or "").strip()
            if not txt:
                continue
            parts.append("### %s\n%s" % (os.path.basename(p), txt))
        if not parts:
            return ""
        header = "[项目约定 · 来自 %s]\n" % "、".join(files)
        footer = "\n[/项目约定]"
        body = "\n\n".join(parts)
        full = header + body + footer
        # 先给头部和尾部留位置，超了就截正文再拼回
        fixed_bytes = len(header.encode("utf-8")) + len(footer.encode("utf-8"))
        budget = max(0, int(max_bytes) - fixed_bytes)
        if len(body.encode("utf-8")) > budget:
            body = _cap_utf8(body, budget)
        out = header + body + footer
        if len(out.encode("utf-8")) > max_bytes:
            out = _cap_utf8(out, max_bytes)
        return out
    except Exception:
        return ""


def inject(msgs, start=None):
    """把项目约定追加到第一条 system；没有 system 就插到最前。异常静默原样返回。"""
    try:
        if not enabled():
            return msgs
        blk = build_block(start)
        if not blk:
            return msgs
        out = [dict(m) for m in msgs]
        for m in out:
            if m.get("role") == "system":
                m["content"] = (m.get("content") or "").rstrip() + "\n\n" + blk
                return out
        out.insert(0, {"role": "system", "content": blk})
        return out
    except Exception:
        return msgs


def status(start=None):
    """给自检/诊断看的只读状态。"""
    files = find_docs(start)
    blk = build_block(start) if enabled() else ""
    return {
        "enabled": enabled(),
        "files": files,
        "bytes": len(blk.encode("utf-8")) if blk else 0,
        "active": bool(blk),
        "max_bytes": MAX_BYTES,
    }