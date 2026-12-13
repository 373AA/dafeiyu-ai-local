# -*- coding: utf-8 -*-
"""资料库：把本机资料统一收进来，能列、能搜、能预览、能打开。

定位对齐豆包的「资料库」——不再是"一个文件夹 + 谁记得路径"，而是应用里的
一级页面：进来就是清单，搜一句就给命中片段，点一行就能看正文。

存储：默认 `<DFY_DATA_DIR>/library`，没有就建。
扫描：递归，跳过隐藏目录与 node_modules；文本类进索引，其它（pdf/docx/xlsx…）
      只在清单里列出并标明"不能搜"，不假装能搜。
"""
import os
import re
import time

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("DFY_DATA_DIR") or os.path.join(BASE, "data")
ROOT = os.path.join(DATA, "library")

TEXT_EXT = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".xml", ".html", ".htm",
    ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".css", ".scss",
    ".py", ".java", ".c", ".cpp", ".h", ".hpp", ".cs", ".go", ".rs", ".php", ".rb",
    ".sql", ".yaml", ".yml", ".ini", ".toml", ".conf", ".bat", ".cmd", ".ps1", ".sh",
}
DOC_EXT = {".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".epub"}

SKIP_DIRS = {"node_modules", "__pycache__", ".git", ".svn", "dist", "build", ".cache"}
MAX_FILES = 4000
MAX_SCAN_BYTES = 6 * 1024 * 1024
CHUNK = 1200
OVERLAP = 200


def root():
    os.makedirs(ROOT, exist_ok=True)
    return ROOT


def _iter_files():
    n = 0
    for dp, dns, fns in os.walk(ROOT):
        dns[:] = sorted(d for d in dns if not d.startswith(".") and d.lower() not in SKIP_DIRS)
        for fn in sorted(fns):
            if fn.startswith("."):
                continue
            p = os.path.join(dp, fn)
            try:
                st = os.stat(p)
            except Exception:
                continue
            rel = os.path.relpath(p, ROOT).replace("\\", "/")
            ext = os.path.splitext(fn)[1].lower()
            n += 1
            yield {
                "rel": rel,
                "name": fn,
                "dir": os.path.dirname(rel).replace("\\", "/"),
                "ext": ext,
                "size": st.st_size,
                "mtime": int(st.st_mtime),
                "searchable": ext in TEXT_EXT and st.st_size <= MAX_SCAN_BYTES,
                "kind": "text" if ext in TEXT_EXT else ("doc" if ext in DOC_EXT else "other"),
            }
            if n >= MAX_FILES:
                return


def _read_text(path, limit=MAX_SCAN_BYTES):
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read(limit)
    except Exception:
        return ""


def _tokens(q):
    q = (q or "").lower()
    words = set(re.findall(r"[a-z0-9_\-]{2,}", q))
    zh = re.findall(r"[\u4e00-\u9fff]+", q)
    for seg in zh:
        if len(seg) <= 2:
            words.add(seg)
        else:
            for i in range(len(seg) - 1):
                words.add(seg[i:i + 2])
    return {w for w in words if w}


def info():
    root()
    files = list(_iter_files())
    total = sum(f["size"] for f in files)
    searchable = sum(1 for f in files if f["searchable"])
    newest = max((f["mtime"] for f in files), default=0)
    return {
        "ok": True,
        "root": ROOT,
        "count": len(files),
        "bytes": total,
        "searchable": searchable,
        "newest": newest,
        "items": files[:MAX_FILES],
    }


def listing(sub="", limit=1200):
    root()
    sub = (sub or "").replace("\\", "/").strip("/")
    items = []
    for f in _iter_files():
        if sub and not (f["dir"] == sub or f["dir"].startswith(sub + "/")):
            continue
        items.append(f)
        if len(items) >= limit:
            break
    return {"ok": True, "root": ROOT, "sub": sub, "items": items, "total": len(items)}


def search(q, top=8):
    """整库检索：分块 + 词命中打分，标题命中额外加权。"""
    q = (q or "").strip()
    if not q:
        return {"ok": False, "error": "给个关键词"}
    toks = _tokens(q)
    if not toks:
        return {"ok": False, "error": "关键词太短"}
    root()
    hits = []
    for f in _iter_files():
        if not f["searchable"]:
            continue
        path = os.path.join(ROOT, f["rel"].replace("/", os.sep))
        text = _read_text(path)
        if not text:
            continue
        low = text.lower()
        name_low = f["name"].lower()
        name_boost = 3.0 if any(t in name_low for t in toks) else 0.0
        step = CHUNK - OVERLAP
        for i in range(0, len(text), step):
            seg = text[i:i + CHUNK]
            seg_low = seg.lower()
            got = [t for t in toks if t in seg_low]
            if not got:
                continue
            # 命中率是主要判据：只命中一个泛词（如 "dsh"）的片段不该和
            # 同时命中 "探针 + 超时" 的片段排在一起。
            ratio = len(got) / float(len(toks))
            if len(toks) >= 3 and ratio < 0.34:
                continue
            score = len(got) * (0.5 + ratio) + name_boost
            hits.append({
                "rel": f["rel"],
                "name": f["name"],
                "dir": f["dir"],
                "score": round(score, 3),
                "ratio": round(ratio, 2),
                "offset": i,
                "snippet": _snippet(seg, got[:3]),
            })
            if len(hits) > 600:
                break
        if len(hits) > 600:
            break
    hits.sort(key=lambda h: -h["score"])
    # 同一文件最多留两条，避免一个文件把整个列表占满
    out, seen = [], {}
    for h in hits:
        c = seen.get(h["rel"], 0)
        if c >= 2:
            continue
        seen[h["rel"]] = c + 1
        out.append(h)
        if len(out) >= top:
            break
    return {"ok": True, "query": q, "tokens": sorted(toks), "hits": out, "scanned": True}


def _snippet(seg, toks, width=220):
    seg = re.sub(r"\s+", " ", seg).strip()
    low = seg.lower()
    # 取"最早出现的那个命中词"作为中心，片段里一定能看到关键词；
    # 以前按 toks 顺序找，可能围绕一个靠后的词截取，反而漏掉真正的关键词。
    pos = -1
    for t in toks:
        p = low.find(t)
        if p >= 0 and (pos < 0 or p < pos):
            pos = p
    if pos < 0:
        return seg[:width] + ("…" if len(seg) > width else "")
    start = max(0, pos - width // 4)
    end = min(len(seg), start + width)
    return ("…" if start > 0 else "") + seg[start:end] + ("…" if end < len(seg) else "")


def read(rel, chars=6000):
    rel = (rel or "").replace("\\", "/").strip("/")
    if not rel:
        return {"ok": False, "error": "没给文件"}
    path = os.path.join(ROOT, rel.replace("/", os.sep))
    real = os.path.realpath(path)
    if not os.path.realpath(ROOT) == os.path.commonprefix([real, os.path.realpath(ROOT)]):
        return {"ok": False, "error": "越界"}
    if not os.path.isfile(real):
        return {"ok": False, "error": "文件不存在"}
    ext = os.path.splitext(real)[1].lower()
    if ext not in TEXT_EXT:
        return {"ok": True, "rel": rel, "text": "", "note": "这类文件（%s）不能在界面里直接看，点「打开」用系统程序打开。" % ext,
                "truncated": False, "size": os.path.getsize(real)}
    text = _read_text(real, max(chars, MAX_SCAN_BYTES))
    return {"ok": True, "rel": rel, "text": text[:chars], "truncated": len(text) > chars,
            "size": os.path.getsize(real)}


def open_path(rel=""):
    rel = (rel or "").replace("\\", "/").strip("/")
    target = os.path.join(ROOT, rel.replace("/", os.sep)) if rel else ROOT
    if not os.path.exists(target):
        return {"ok": False, "error": "不存在：%s" % target}
    try:
        if os.path.isdir(target):
            os.startfile(target)
        else:
            os.startfile(os.path.dirname(target))
        return {"ok": True, "path": target}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def add_from(path):
    """把外部文件夹里的文件复制进资料库（扁平化，重名自动加后缀）。"""
    path = (path or "").strip().strip('"')
    if not os.path.isdir(path):
        return {"ok": False, "error": "不是文件夹：%s" % path}
    root()
    made = 0
    for dp, dns, fns in os.walk(path):
        dns[:] = [d for d in dns if not d.startswith(".") and d.lower() not in SKIP_DIRS]
        for fn in fns:
            src = os.path.join(dp, fn)
            rel = os.path.relpath(src, path)
            dst = os.path.join(ROOT, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.exists(dst):
                stem, ext = os.path.splitext(dst)
                dst = "%s (%d)%s" % (stem, int(time.time()), ext)
            try:
                with open(src, "rb") as a, open(dst, "wb") as b:
                    while True:
                        buf = a.read(1024 * 1024)
                        if not buf:
                            break
                        b.write(buf)
                made += 1
            except Exception:
                continue
            if made >= MAX_FILES:
                break
        if made >= MAX_FILES:
            break
    return {"ok": True, "added": made, "root": ROOT}