# -*- coding: utf-8 -*-
"""阶段 2b：AI 创作（出图 / 列表 / 缩略图 / 打开目录），从大肥鱼AI.py 机械搬运。"""
import sys

try:
    import dfy_create as _create
except Exception as _e:
    _create = None
    try:
        sys.stderr.write("[create] import failed: %r\n" % (_e,))
    except Exception:
        pass


def _create_guard():
    if _create is None:
        return {"ok": False, "error": "dfy_create 模块没加载"}
    return None


def create_info():
    g = _create_guard()
    if g:
        return g
    return _create.info()


def create_t2i(prompt, ratio="1:1", model="turbo", n=1):
    g = _create_guard()
    if g:
        return g
    return _create.generate(str(prompt or ""), str(ratio or "1:1"),
                            str(model or "turbo"), n)


def create_list(limit=60):
    g = _create_guard()
    if g:
        return g
    return _create.listing(limit)


def create_image(name):
    g = _create_guard()
    if g:
        return g
    return _create.image_b64(str(name or ""))


def create_thumbs(limit=12):
    g = _create_guard()
    if g:
        return g
    return _create.thumbs(limit)


def create_open():
    g = _create_guard()
    if g:
        return g
    return _create.open_dir()
