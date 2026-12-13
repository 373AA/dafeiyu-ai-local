# -*- coding: utf-8 -*-
"""界面事件推送的统一出口（只记账，不改内容）。

为什么要有这一层
----------------
以前每个通道各写一份 `try: window.evaluate_js(...) except: pass`：
引擎状态、插件/QQ 事件、agent 循环、启动注入脚本。四处都不记账。

真出故障时（页面还没就绪、`evaluate_js` 被线程问题挡住），界面表现是
「不刷新、不流式、也没提示」，而日志一片干净——只能靠猜是哪一段挂了。
第八十三块就是踩了这个坑：delta 和 error 都被静默吞掉，看起来像「后端没推」。

这层只做两件事：**执行**和**记账**。怎么拼 JS、推什么内容，仍然归各通道自己。
模块不碰 DOM、不碰 `window`——`raw` 由主程序传进来。
"""
import json
import os
import threading
import time

_LOCK = threading.Lock()
_CH = {}          # name -> {"ok","fail","last","kinds"}
_SEEN = set()     # (通道, 错误头) 已记过的，避免同一错误刷满日志


def channel(name):
    """取（或建）一个通道的计数格子，返回的是字典引用，可直接改。"""
    with _LOCK:
        return _CH.setdefault(str(name), {"ok": 0, "fail": 0, "last": "", "kinds": {}})


def executor(name, raw, log_path=None):
    """把一个「执行 JS 的函数」包成带记账的执行器。

    raw(js)   真正的执行动作（主程序里就是 window.evaluate_js）
    log_path  失败时把第一次出现的错误追加到这个文件（可省略）

    返回的调用返回 True/False，但**不抛出**：推送失败不该把业务流程打断，
    以前 `except: pass` 就是这个意思，现在只是让它留下痕迹。
    """
    ch = channel(name)

    def _go(js):
        try:
            raw(js)
        except Exception as e:
            err = _head(repr(e))
            with _LOCK:
                ch["fail"] += 1
                ch["last"] = err
            if log_path:
                _log_once(name, err, log_path)
            return False
        with _LOCK:
            ch["ok"] += 1
        return True

    return _go


def _head(s, n=300):
    return str(s)[:n]


def _log_once(name, err, path):
    key = (name, err[:80])
    with _LOCK:
        if key in _SEEN:
            return
        _SEEN.add(key)
    try:
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write("%s\t%s\t%s\n" %
                    (time.strftime("%Y-%m-%d %H:%M:%S"), name, err.replace("\n", " ")))
    except Exception:
        pass


def snapshot():
    """整份拷贝，给探针和自检读；外部改了不影响内部。"""
    with _LOCK:
        return json.loads(json.dumps(_CH, ensure_ascii=False))


def failing():
    """有失败记录的通道名。空列表 = 一路都送出去了。"""
    with _LOCK:
        return sorted(n for n, d in _CH.items() if d["fail"] > 0)


def summary():
    """一行话，写日志或打在回归尾巴上。"""
    with _LOCK:
        if not _CH:
            return "推送通道：无记录"
        parts = []
        for n in sorted(_CH):
            d = _CH[n]
            parts.append("%s %d/%d" % (n, d["ok"], d["ok"] + d["fail"]))
        bad = [n for n, d in _CH.items() if d["fail"] > 0]
        tail = "；失败：" + ",".join(sorted(bad)) if bad else "；全部送达"
        return "推送通道（成功/总）：" + " · ".join(parts) + tail


def reset():
    """只在测试里用。"""
    with _LOCK:
        _CH.clear()
        _SEEN.clear()