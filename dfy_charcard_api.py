# -*- coding: utf-8 -*-
"""阶段 2b（续）：酒馆（SillyTavern）角色卡 API 包装。

从 大肥鱼AI.py 原样搬出（只改依赖注入）：charcard_* 包装只依赖
`dfy_charcard` 模块与窗口对象；WINDOW 由主程序在窗口创建后注入。
"""
import sys

WINDOW = None


# ===== 酒馆（SillyTavern）角色卡接入端口 =====
try:
    import dfy_charcard as _charcard_mod
except Exception as _e:
    _charcard_mod = None
    try:
        sys.stderr.write("[charcard] import failed: %r\n" % (_e,))
    except Exception:
        pass


def _charcard_guard():
    if _charcard_mod is None:
        return {"ok": False, "error": "角色卡模块没加载"}
    return None


def charcard_list():
    g = _charcard_guard()
    if g:
        return g
    return _charcard_mod.list_cards()


def charcard_import_dialog():
    g = _charcard_guard()
    if g:
        return g
    try:
        import webview as _wv
        if WINDOW is None:
            return {"ok": False, "error": "窗口尚未就绪"}
        picked = WINDOW.create_file_dialog(
            _wv.OPEN_DIALOG,
            file_types=("酒馆角色卡 (*.json;*.png)", "所有文件 (*.*)"))
    except Exception as e:
        return {"ok": False, "error": "对话框打不开：%s" % e}
    if not picked:
        return {"ok": False, "error": "取消了"}
    path = picked[0] if isinstance(picked, (list, tuple)) else picked
    return _charcard_mod.import_path(path)


def charcard_import_path(path):
    g = _charcard_guard()
    if g:
        return g
    return _charcard_mod.import_path(str(path or ""))


def charcard_get(card_id):
    g = _charcard_guard()
    if g:
        return g
    return _charcard_mod.get_card(str(card_id or ""))


def charcard_activate(card_id):
    g = _charcard_guard()
    if g:
        return g
    return _charcard_mod.set_active(str(card_id or ""))


def charcard_clear():
    g = _charcard_guard()
    if g:
        return g
    return _charcard_mod.clear_active()


def charcard_delete(card_id):
    g = _charcard_guard()
    if g:
        return g
    return _charcard_mod.delete_card(str(card_id or ""))


def charcard_greeting(card_id=""):
    g = _charcard_guard()
    if g:
        return g
    return _charcard_mod.greeting(str(card_id or ""))


def charcard_active(text="", history=""):
    g = _charcard_guard()
    if g:
        return g
    return _charcard_mod.active_prompt(str(text or ""), str(history or ""))
