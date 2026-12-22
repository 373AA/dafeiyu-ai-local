# -*- coding: utf-8 -*-
"""阶段 2b（续）：资料库 / 自主联想 API。

从 大肥鱼AI.py 原样搬出的非执行 API 包装层（只搬不改逻辑）：
- 资料库清单/检索/预览/导入/来源同步/置信度/白名单
- 自主联想状态/触发/设置/候选/反馈
主程序保留同名兼容导入；window / kb_dir / _recent_user_text 由主程序在启动时注入。
"""
import os

KB_DIR = ""
WINDOW = None
RECENT_USER_TEXT = None


def assoc_status():
    """自主联想状态（设置页/自排障用）。"""
    try:
        import dfy_assoc as A
        return A.status()
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def assoc_tick(seed=""):
    """手动触发一次联想（force，跳过安静/配额，供联调）。"""
    try:
        import dfy_assoc as A
        if not seed:
            seed = (RECENT_USER_TEXT() if callable(RECENT_USER_TEXT) else "") or "资料库"
        return A.tick(seed, reason="manual", force=True)
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def assoc_set(patch=None):
    """改自主联想开关/门控参数（界面里切换喂桌宠、总开关）。"""
    try:
        import dfy_assoc as A
        return A.set_config(patch or {})
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def open_kb():
    try:
        os.makedirs(KB_DIR, exist_ok=True)
        os.startfile(KB_DIR)
        return "ok"
    except Exception as e:
        return str(e)


# ---------- 资料库（对齐豆包「资料库」：清单 + 检索 + 预览 + 打开）----------
def _lib(mod_fn, *args, **kw):
    try:
        import dfy_library as L
        return getattr(L, mod_fn)(*args, **kw)
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def lib_info():
    return _lib("info")


def lib_search(q, top=8):
    return _lib("search", q, top)


def lib_read(rel, chars=6000):
    return _lib("read", rel, chars)


def lib_open(rel=""):
    return _lib("open_path", rel)


def lib_add(path):
    return _lib("add_from", path)


def lib_index_status():
    """资料库索引状态：索引文件 / 片段数 / 已向量化数 / 当前检索模式（hybrid|lexical）。"""
    return _lib("index_status")


def lib_reindex():
    """手动重建资料库索引（后台语义：清空 chunk 重抽 + 补向量）。"""
    return _lib("reindex", True)


def lib_debug_overview():
    """资料库「内部逻辑」面板全景：索引/向量/关联图/文件分布/最近检索（只读）。"""
    return _lib("debug_overview")


def lib_graph_view(max_nodes=70, max_edges=160):
    """关联图采样（前端力导向图用）。"""
    return _lib("graph_view", max_nodes, max_edges)


def lib_debug_search(q, top=8, expand=None):
    """检索调试：返回分阶段耗时、词/向量计数、每条命中的分数拆解与联想链。"""
    if isinstance(expand, str):
        ex = None if expand in ("", "auto") else (expand in ("1", "true", "always", "yes"))
    else:
        ex = expand
    return _lib("search", q, top, ex)


def lib_import_dialog(mode="files"):
    """弹文件/文件夹选择框并导入资料库（随后增量同步 + 置信度门禁 + 后台向量化）。"""
    mode = str(mode or "files")
    try:
        import webview as _wv
        if WINDOW is None:
            return {"ok": False, "error": "窗口尚未就绪"}
        if mode == "dir":
            picked = WINDOW.create_file_dialog(_wv.FOLDER_DIALOG)
        else:
            picked = WINDOW.create_file_dialog(
                _wv.OPEN_DIALOG, allow_multiple=True,
                file_types=("文档 (*.md;*.txt;*.docx;*.xlsx;*.pptx;*.pdf;*.csv;*.json;*.yaml;*.yml)",
                            "所有文件 (*.*)"))
    except Exception as e:
        return {"ok": False, "error": "对话框打不开：%s" % e}
    if not picked:
        return {"ok": False, "error": "取消了"}
    if isinstance(picked, str):
        picked = [picked]
    return lib_add_many(list(picked))


def lib_add_many(paths):
    """把一批外部文件/文件夹复制进资料库并同步索引（含置信度检查）。"""
    return _lib("add_many", paths)


def lib_delete(rel):
    """删除资料库里一个文件（进回收站）并级联清索引。"""
    return _lib("delete_file", rel)


def lib_sources():
    """资料来源清单状态：in_sync / stale / missing。"""
    return _lib("sources_status")


def lib_sync_sources(dry_run=False):
    """按来源清单把源头同步进资料库（源头为准覆盖；只复制变更文件）。"""
    return _lib("sync_sources", bool(dry_run))


def lib_confidence():
    """灌入置信度汇总（高/中/低分档与低分原因）。"""
    try:
        import dfy_library as L
        return {"ok": True, "summary": L.confidence_summary(), "files": L.load_confidence()}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def lib_whitelist_scan(show_all=False):
    """WPS 云盘可勾选文档清单（含是否已在白名单）。"""
    try:
        import dfy_library as L
        return L.whitelist_scan(bool(show_all))
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def lib_whitelist_apply(paths):
    """保存界面勾选结果并同步进资料库。"""
    try:
        import dfy_library as L
        return L.whitelist_apply(paths)
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def assoc_candidates_list():
    """自主联想候选队列（全部，最多 50 条）。"""
    try:
        import dfy_assoc as A
        return A.candidates()
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def assoc_feedback(cid, useful=True):
    """联想候选反馈：认可 → 相关边 ×1.15；否定 → ×0.8 且冷却拉长。"""
    try:
        import dfy_assoc as A
        return A.feedback(cid, useful)
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def lib_search_text(query, top=6):
    """library_search 工具的实现：返回给模型看的文本（pywebview 暴露 + agent 循环共用）。

    若命中资料库 Wiki 主题页（从库），在最前面附一段「Wiki 主题页命中」（异常静默，不影响原检索）。
    """
    try:
        import dfy_library as L
        res = L.search_text(query, top)
    except Exception as e:
        return "资料库检索失败：%s: %s" % (type(e).__name__, e)
    try:
        import dfy_wiki as W
        wt = (W.hint(query) or {}).get("text") or ""
        if wt:
            return wt + "\n\n" + res
    except Exception:
        pass
    return res


def lib_read_text(rel, offset=0, chars=4000):
    """library_read 工具的实现：按 rel 读正文片段，支持 offset 续读。"""
    try:
        import dfy_library as L
        return L.read_text(rel, offset, chars)
    except Exception as e:
        return "读资料库失败：%s: %s" % (type(e).__name__, e)
