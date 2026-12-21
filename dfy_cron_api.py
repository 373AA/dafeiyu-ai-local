# -*- coding: utf-8 -*-
"""阶段 2b（续）：定时任务 API 包装与执行体。

从 大肥鱼AI.py 原样搬出：cron_* 包装、_cron_default_model、_cron_runner、_boot_cron。
依赖 `dfy_cron`、`api_base`、`load_setting`；agent_run 与 BASE_DIR 由主程序注入。
"""
import json
import os
import sys
import time

import api_base
from dfy_settings_api import load_setting

BASE_DIR = ""
AGENT_RUN = None


# ===== 定时任务（豆包式一级入口：几点、周期、做什么）=====
try:
    import dfy_cron as _cron
except Exception as _e:
    _cron = None
    try:
        sys.stderr.write("[cron] import failed: %r\n" % (_e,))
    except Exception:
        pass


def _cron_guard():
    if _cron is None:
        return {"ok": False, "error": "dfy_cron 模块没加载"}
    return None


def cron_list():
    g = _cron_guard()
    if g:
        return g
    r = _cron.list_jobs()
    try:
        r["defaultModel"] = _cron_default_model()
    except Exception:
        r["defaultModel"] = ""
    return r


def cron_add(data):
    g = _cron_guard()
    if g:
        return g
    return _cron.add_job(data or {})


def cron_update(jid, patch):
    g = _cron_guard()
    if g:
        return g
    return _cron.update_job(jid, patch or {})


def cron_remove(jid):
    g = _cron_guard()
    if g:
        return g
    return _cron.remove_job(jid)


def cron_toggle(jid, enabled=None):
    g = _cron_guard()
    if g:
        return g
    return _cron.toggle_job(jid, enabled)


def cron_run(jid):
    g = _cron_guard()
    if g:
        return g
    return _cron.run_now(jid)


def _cron_default_model():
    """定时任务没指定模型时用谁。

    **优先云端**：定时任务多半在后台跑，本地 Ollama 可能根本没起（本机 11434
    就长期没开），用本地默认模型会直接连接失败；云模型有 key、有 11435 自愈代理。
    """
    try:
        # 与设置页/代理共用同一份配置（DFY_DATA_DIR 解耦），不要再读源码目录旧文件
        p = api_base.CONFIG_PATH
        with open(p, encoding="utf-8") as f:
            c = json.load(f)
        if c.get("enabled") and c.get("model"):
            return str(c["model"])
    except Exception:
        pass
    try:
        return str(load_setting("model") or "")
    except Exception:
        return ""


def _cron_runner(prompt, model, auto=True):
    """定时任务的执行体：跑一轮带工具的 agent。

    auto=True 是必须的——到点了没人坐在屏幕前点"允许"，不自动就等于永不执行。
    """
    # 时间必须由程序给：模型自己「算」出来的钟点全是编的（实测给过 14:27:36）。
    _now = time.strftime("%Y-%m-%d %H:%M:%S")
    _wd = "周" + "一二三四五六日"[int(time.strftime("%w"))]
    system = ("你是大肥鱼AI的定时任务执行者。现在是本机时间 %s（%s）。"
              "现在按预设要求把事做完，直接给结论：不要反问、不要寒暄、不要说明你在执行什么任务。"
              "凡是要时间、要机器状态、要外部事实的，必须用工具取真实值；工具拿不到就直说拿不到，"
              "绝对不许编造数字。全文控制在 800 字以内。" % (_now, _wd))
    r = AGENT_RUN(
        [{"role": "system", "content": system},
         {"role": "user", "content": "[触发于 %s]\n%s" % (_now, prompt)}],
        model=(model or _cron_default_model() or None), max_steps=6, auto=True)
    # 没有正文时别让用户看到一片空白：把 stopped / 步骤摘要写进去，
    # 出问题时一眼能看出是模型空转、被预算掐断、还是工具全挂了。
    try:
        ans = str(r.get("answer") or "").strip()
        if not ans:
            steps = r.get("steps") or []
            bits = ["%s(%s)" % (s.get("name") or "?", "ok" if s.get("ok") else "fail")
                    for s in steps[-4:]]
            ans = "（模型没给出正文；stopped=%s，steps=%d %s%s）" % (
                r.get("stopped"), len(steps), " ".join(bits),
                ("；error=" + str(r.get("error"))) if r.get("error") else "")
            r["answer"] = ans
    except Exception:
        pass
    try:
        cache = os.environ.get("DFY_CACHE_DIR") or os.path.join(BASE_DIR, "cache")
        with open(os.path.join(cache, "cron_debug.log"), "a", encoding="utf-8") as f:
            f.write("[%s] prompt=%.40s ok=%s stopped=%s steps=%d ans=%.60s\n" % (
                time.strftime("%H:%M:%S"), prompt, r.get("ok"), r.get("stopped"),
                len(r.get("steps") or []), (r.get("answer") or "")))
    except Exception:
        pass
    return r


def _boot_cron():
    try:
        r = _cron.start(_cron_runner)
        print("[cron] %s" % (r,))
    except Exception as _e:
        print("[cron] 启动失败：%r" % (_e,))
