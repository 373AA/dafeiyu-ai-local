# -*- coding: utf-8 -*-
"""内存看护：优先保证大肥鱼（模型进程）的运行资源。

策略（每 60 秒一轮）：
  1) ollama / llama-server / 大肥鱼AI 主程序 → 优先级提为 AboveNormal
     （"思维在线"：让模型进程在系统调度里永远排在前面）
  2) 浏览器（Edge/Chrome/Firefox 等）→ 优先级降为 BelowNormal
  3) 可用内存 < 阈值（默认 8G）时，修剪浏览器的工作集（EmptyWorkingSet）：
     不杀进程、不丢标签页，只是把它的内存压回系统/页面文件，腾给模型。
"""
import ctypes
import os
import threading
import time
import traceback

_BIGFISH_MAIN = "大肥鱼AI.py"
_MODEL_NAMES = ("ollama.exe", "ollama app.exe", "llama-server.exe", "ollama.exe")
_BROWSER_KEYS = ("chrome", "msedge", "firefox", "360se", "360chrome", "qqbrowser",
                 "brave", "vivaldi", "opera", "sogouexplorer")
_PRIO_ABOVE = 0x00008000   # ABOVE_NORMAL_PRIORITY_CLASS
_PRIO_BELOW = 0x00004000   # BELOW_NORMAL_PRIORITY_CLASS

_psapi = ctypes.WinDLL("psapi")
_kernel32 = ctypes.WinDLL("kernel32")

# ---- 类脑四期 P0：EWMA + 百分位自适应阈值（纯函数，可单测）----
import collections

_SAMPLES = collections.deque(maxlen=120)   # 最近 120 轮（约 2 小时）可用内存 GB
_EWMA = {"slow": None, "fast": None}


def ewma_update(prev, x, alpha=0.2):
    """指数加权移动平均：prev 为空时用 x 初始化。"""
    x = float(x)
    if prev is None:
        return x
    a = max(0.01, min(1.0, float(alpha)))
    return float(prev) + a * (x - float(prev))


def percentile(values, q):
    """线性插值百分位（q=0~100），空列表返回 None。"""
    xs = sorted(float(v) for v in (values or []))
    if not xs:
        return None
    if len(xs) == 1:
        return xs[0]
    k = (len(xs) - 1) * max(0.0, min(100.0, float(q))) / 100.0
    lo = int(k)
    hi = min(len(xs) - 1, lo + 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def adaptive_threshold(samples, base=8.0, alpha=0.2, min_floor=3.0, fast_alpha=0.5):
    """根据历史可用内存采样算本轮修剪阈值（GB），返回 (阈值, info)。

    · 历史不足 5 个样本 → 用 base（旧行为）；
    · 常态低谷 P20 低于 base → 阈值下调到 max(min_floor, P20)，避免开机就长期贴着阈值反复修剪；
    · EWMA 快速线明显低于慢速线（正在快速下降，跌势 >0.25G）→ 阈值最多 +2G 提前修剪，不等见底。
    """
    base = float(base)
    xs = [float(v) for v in (samples or [])]
    info = {"n": len(xs), "base": base}
    if len(xs) < 5:
        info["mode"] = "cold_start"
        info["thr"] = base
        return base, info
    slow = None
    fast = None
    for v in xs:
        slow = ewma_update(slow, v, alpha)
        fast = ewma_update(fast, v, fast_alpha)
    p20 = percentile(xs, 20)
    thr = base
    mode = "base"
    if p20 is not None and p20 < base:
        thr = max(float(min_floor), min(base, p20))
        mode = "p20_capped"
    drop = (slow - fast) if (slow is not None and fast is not None) else 0.0
    if drop > 0.25:
        thr = min(base + 2.0, thr + min(2.0, drop * 2.0))
        mode += "+falling"
    thr = round(max(float(min_floor), min(base + 2.0, thr)), 3)
    info.update({"thr": thr, "p20": round(p20, 3) if p20 is not None else None,
                 "ewma_slow": round(slow, 3), "ewma_fast": round(fast, 3),
                 "drop": round(drop, 3), "mode": mode})
    return thr, info


def record_sample(avail_gb):
    """sweep 每轮记一条采样并返回当前自适应阈值。"""
    try:
        v = float(avail_gb)
        _SAMPLES.append(v)
        _EWMA["slow"] = ewma_update(_EWMA["slow"], v, 0.2)
        _EWMA["fast"] = ewma_update(_EWMA["fast"], v, 0.5)
    except Exception:
        pass
    return adaptive_threshold(list(_SAMPLES), 8.0)


def _selftest():
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:200])))
        if not cond:
            ok = False

    try:
        chk("ewma init/update", ewma_update(None, 10) == 10 and ewma_update(10, 20, 0.2) == 12.0)
        chk("percentile basic", percentile([1, 2, 3, 4, 5], 50) == 3.0 and percentile([], 20) is None)
        t, info = adaptive_threshold([20, 21, 19, 22, 20], 8.0)
        chk("ample memory -> base threshold", t == 8.0 and info["mode"] == "base", info)
        many = [6.0 + (i % 3) * 0.1 for i in range(20)]
        t2, info2 = adaptive_threshold(many, 8.0)
        chk("chronically low free mem -> p20 capped lower", 3.0 <= t2 <= 6.3 and "p20_capped" in info2["mode"], info2)
        fall = [20.0] * 8 + [12.0, 9.0, 7.0, 6.0, 5.5]
        t3, info3 = adaptive_threshold(fall, 8.0)
        chk("falling trend -> threshold raised early", t3 > 8.0 and "falling" in info3["mode"], info3)
        t4, info4 = adaptive_threshold([], 8.0)
        chk("cold start -> base", t4 == 8.0 and info4["mode"] == "cold_start")
    except Exception as e:
        chk("no exception", False, repr(e))
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def _trim_ws(pid):
    """EmptyWorkingSet：把进程工作集压出去（温和，不杀进程）。"""
    try:
        h = _kernel32.OpenProcess(0x1F0FFF, False, pid)  # PROCESS_ALL_ACCESS
        if not h:
            return False
        try:
            return bool(_psapi.EmptyWorkingSet(h))
        finally:
            _kernel32.CloseHandle(h)
    except Exception:
        return False


def _prio(pid, cls):
    try:
        h = _kernel32.OpenProcess(0x0200, False, pid)  # PROCESS_SET_INFORMATION
        if not h:
            return False
        try:
            return bool(_kernel32.SetPriorityClass(h, cls))
        finally:
            _kernel32.CloseHandle(h)
    except Exception:
        return False


def sweep(min_avail_gb=8.0, log=None):
    """跑一轮看护，返回统计 dict。"""
    import psutil
    stat = {"model": 0, "browser": 0, "trimmed": 0}
    for p in psutil.process_iter(["name", "pid", "cmdline"]):
        try:
            n = (p.info["name"] or "").lower()
            cl = " ".join(p.info["cmdline"] or [])
            if any(k == n for k in _MODEL_NAMES) or _BIGFISH_MAIN in cl:
                if _prio(p.info["pid"], _PRIO_ABOVE):
                    stat["model"] += 1
            elif any(k in n for k in _BROWSER_KEYS) and "webview" not in n:
                if _prio(p.info["pid"], _PRIO_BELOW):
                    stat["browser"] += 1
        except Exception:
            continue
    # 内存紧张时修剪浏览器工作集，优先保证模型不换页（类脑四期：用 EWMA+P20 自适应阈值）
    try:
        avail = psutil.virtual_memory().available / 2**30
        thr, info = record_sample(avail)
        stat["avail_gb"] = round(avail, 2)
        stat["threshold_gb"] = thr
        stat["thr_mode"] = info.get("mode")
        min_avail_gb = thr
        if avail < min_avail_gb:
            for p in psutil.process_iter(["name", "pid", "memory_info"]):
                try:
                    n = (p.info["name"] or "").lower()
                    if any(k in n for k in _BROWSER_KEYS) and "webview" not in n:
                        if _trim_ws(p.info["pid"]):
                            stat["trimmed"] += 1
                except Exception:
                    continue
    except Exception:
        pass
    return stat


def start(interval=60, min_avail_gb=8.0, log=None):
    """在主程序里起一个常驻守护线程（daemon）。"""

    def _loop():
        while True:
            try:
                st = sweep(min_avail_gb, log)
                if log and (st["model"] or st["browser"] or st["trimmed"]):
                    log("内存看护：模型进程优先级×%d，浏览器降级×%d，修剪×%d" % (
                        st["model"], st["browser"], st["trimmed"]))
            except Exception:
                if log:
                    log("内存看护异常：%s" % traceback.format_exc(limit=1), "WARN")
            time.sleep(interval)

    threading.Thread(target=_loop, daemon=True, name="dfy-mem-guard").start()


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(sweep(8.0))
