# -*- coding: utf-8 -*-
"""大肥鱼统一循环守卫（dfy_loopguard）—— 阶段 1 收敛。

职责
----
按 `(name, 规范化 args JSON)` 指纹统计同一工具调用在滑动窗口内的重复次数：
    * 窗口内第 3 次（默认） → action="warn"  （提醒，不打断）
    * 窗口内第 5 次（默认） → action="stop"  （熔断，由 agent 结束本轮）

与现有机制的分工
----------------
* `dfy_agent` 的 `seen`：同一轮里完全相同的调用只执行一次，重复的直接跳过；
* `dfy_loopguard`：在 `seen` 之前计数，识别「模型卡在同一个调用上」并在第 5 次熔断本轮；
* `dfy_repeat`：检测模型文本复读（同一段 ×3），两者互补。

环境变量
--------
DFY_LOOPGUARD=0            关闭守卫（默认开启）
DFY_LOOPGUARD_WARN=3       提醒阈值
DFY_LOOPGUARD_STOP=5       熔断阈值
DFY_LOOPGUARD_WINDOW=12    滑动窗口大小（自动不小于 STOP）
"""
import json
import os
from collections import deque


def _env_int(name, default, lo=1):
    try:
        v = os.environ.get(name)
        if v is None or str(v).strip() == "":
            return int(default)
        return max(lo, int(str(v).strip()))
    except Exception:
        return int(default)


def _enabled_from_env():
    v = os.environ.get("DFY_LOOPGUARD", "1")
    return str(v).strip().lower() not in ("0", "false", "off", "no", "disable", "disabled")


def canonical_args(args):
    """把 args 规范化成稳定 JSON 字符串：键排序、紧凑分隔、不可序列化转 str。

    顶层 description 字段不参与指纹（模型常把同一调用换个描述文字，不算新调用）。
    """
    if args is None:
        args = {}
    if isinstance(args, dict) and "description" in args:
        try:
            args = {k: v for k, v in args.items() if k != "description"}
        except Exception:
            pass
    try:
        return json.dumps(args, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          default=str)
    except Exception:
        return str(args)


def fingerprint(name, args=None):
    """调用指纹：(工具名, 规范化 args JSON)。"""
    return "%s|%s" % (str(name or ""), canonical_args(args))


class LoopGuard:
    """单轮对话独立的循环守卫（非全局状态，避免并发会话互相干扰）。"""

    def __init__(self, warn_after=None, stop_after=None, window=None, enabled=None):
        self.warn_after = max(1, int(warn_after if warn_after is not None
                                    else _env_int("DFY_LOOPGUARD_WARN", 3)))
        self.stop_after = max(1, int(stop_after if stop_after is not None
                                     else _env_int("DFY_LOOPGUARD_STOP", 5)))
        w = int(window if window is not None else _env_int("DFY_LOOPGUARD_WINDOW", 12))
        # 窗口必须能容纳 STOP 次，否则永远不会熔断
        self.window = max(1, w, self.stop_after)
        self.enabled = _enabled_from_env() if enabled is None else bool(enabled)
        self._history = deque(maxlen=self.window)
        self._last = ""
        self._streak = 0

    def reset(self):
        self._history.clear()
        self._last = ""
        self._streak = 0

    def snapshot(self):
        return list(self._history)

    def check(self, name, args=None):
        """记录一次调用并返回判定：
        {"action":"allow|warn|stop","name","fp","count","streak",
         "warn_after","stop_after","window","disabled","reason"?}
        """
        fp = fingerprint(name, args)
        res = {
            "action": "allow", "name": str(name or ""), "fp": fp,
            "count": 0, "streak": 0,
            "warn_after": self.warn_after, "stop_after": self.stop_after,
            "window": self.window, "disabled": not self.enabled,
        }
        if not self.enabled:
            return res
        self._history.append(fp)
        count = sum(1 for x in self._history if x == fp)
        if fp == self._last:
            self._streak += 1
        else:
            self._last = fp
            self._streak = 1
        res["count"] = count
        res["streak"] = self._streak
        if count >= self.stop_after:
            res["action"] = "stop"
            res["reason"] = "同一调用在最近 %d 次内重复 %d 次，达到熔断阈值 %d" % (
                self.window, count, self.stop_after)
        elif count >= self.warn_after:
            res["action"] = "warn"
            res["reason"] = "同一调用在最近 %d 次内重复 %d 次，达到提醒阈值 %d" % (
                self.window, count, self.warn_after)
        return res

    # 语义别名：hit() 更贴近“命中一次调用”
    hit = check


def new_guard(**kw):
    return LoopGuard(**kw)