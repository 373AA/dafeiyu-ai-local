# -*- coding: utf-8 -*-
"""阶段 2b（续）：蜂群编排 API 与模型工具入口（从主程序拆出）。

主程序保留同名兼容导入；运行期注入 UI_PUSH。依赖 dfy_agent_api 的执行器与技能/审批模块。
"""
import json
import os
import urllib.request

import api_base
import llm_params

try:
    import dfy_swarm as _dfy_swarm
    import dfy_agent as _dfy_agent
    import dfy_tools as _dfy_tools
    import dfy_llm as _dfy_llm
except Exception as _e:
    _dfy_swarm = None
    _dfy_agent = None
    _dfy_tools = None
    _dfy_llm = None
    print("[swarm] 蜂群模块不可用：%r" % (_e,))

from dfy_tool_impls import open_folder
from dfy_settings_api import load_setting
from dfy_toolask_api import _tool_gate_ask
from dfy_agent_api import _swarm_impls

_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
UI_PUSH = None


def _ui_push(channel, js):
    if UI_PUSH is None:
        return False
    try:
        return UI_PUSH(channel, js)
    except Exception:
        return False


# ===== 蜂群编排（2026-12-21）=====
# 把大任务拆给多个子代理并行干：规划 → 并发执行 → 监工复核 → 只读审计 → 四段式汇总。
# 人工监工面板（window.expose 的 swarm_*）与模型工具（swarm_task / swarm_ctl）走同一套 dfy_swarm；
# 这里只负责接线：模型调用、工具实现、事件推送、授权弹窗与取消联动。

_SWARM_INT_KEYS = ("max_subtasks", "max_workers", "max_steps", "max_rework", "audit_max_steps")
_SWARM_NUM_KEYS = ("worker_timeout", "run_timeout", "audit_timeout", "tool_budget")
_SWARM_BOOL_KEYS = ("allow_write", "auto", "audit_on", "synthesis_on")


def _swarm_available():
    return bool(_dfy_swarm is not None and _dfy_agent is not None and _dfy_tools is not None
                and _dfy_llm is not None)


def _swarm_default_model():
    mdl = load_setting("model") or "qwen3:8b"
    try:
        mdl = api_base.normalize_model(mdl) or mdl
    except Exception:
        pass
    return mdl


def _swarm_opts_clean(opts):
    """只收白名单选项；数字一律取有限值（NaN/inf 丢掉），范围交给 dfy_swarm 再夹一次。"""
    out = {}
    o = opts if isinstance(opts, dict) else {}
    mdl = str(o.get("model") or "").strip()
    if mdl:
        out["model"] = mdl[:120]
    for k in _SWARM_INT_KEYS + _SWARM_NUM_KEYS:
        if k in o and o[k] not in (None, ""):
            try:
                v = float(o[k])
            except Exception:
                continue
            if v != v or v in (float("inf"), float("-inf")):
                continue
            out[k] = int(v) if k in _SWARM_INT_KEYS else v
    for k in _SWARM_BOOL_KEYS:
        if k in o:
            out[k] = bool(o[k])
    return out


def _swarm_chat_factory(mdl):
    """蜂群用的 chat(msgs, tools)：和主对话同一套云端/本地路由（非流式）。

    外套 dfy_swarm.wrap_chat_once：云端思考型模型把 token 预算烧在思考链上导致「空正文+无工具调用」时，
    自动关思考重问一次（实测 deepseek-flash 会这样，不然子代理直接空答复）。
    """
    def _once(msgs, tools, think):
        body = llm_params.payload(mdl, msgs, stream=False, num_predict=1200, think=think)
        if tools:
            body["tools"] = tools
        _u = api_base.chat_target(mdl)[0]
        return _dfy_llm.chat_once(_u, body, timeout=180, opener=_LOCAL_OPENER)
    return _dfy_swarm.wrap_chat_once(_once)


def _swarm_event_push(kind, payload):
    """把蜂群事件推给前端监工面板 window.__dfyOnSwarm(kind, payload)；没开面板也不影响后端。"""
    try:
        data = {"kind": str(kind), "payload": payload if isinstance(payload, dict) else {}}
        _ui_push("swarm",
                 "(function(p){try{if(window.__dfyOnSwarm)window.__dfyOnSwarm(p.kind,p.payload);}catch(e){}})("
                 + json.dumps(data, ensure_ascii=False, default=str) + ")")
    except Exception:
        pass


def _swarm_ask_cb(run_id):
    """子代理要授权时弹主界面同一个授权窗；该子任务的取消事件置位时中断等待。"""
    def _ask(name, args, sid=""):
        sw = _dfy_swarm.get(run_id)
        cancel = None
        if sw is not None:
            cancel = (sw.sub_state.get(sid) or {}).get("cancel_ev")
        return _tool_gate_ask(name, args, auto=False, allowed=None, source="agent", cancel=cancel)
    return _ask


def _swarm_brief(snap, rid="", final=False):
    """把快照压成模型/面板能读的短摘要（子任务一行一个 + 审计 + 最终答复或进度提示）。"""
    snap = snap or {}
    rid = snap.get("run_id") or rid or "?"
    st = snap.get("status") or "?"
    subs = snap.get("subtasks") or []
    lines = ["蜂群 %s 状态：%s（%s）" % (rid, st, "已结束" if final else "运行中")]
    for s in subs[:10]:
        extra = []
        if s.get("verdict"):
            extra.append("裁决=%s" % s["verdict"])
        if s.get("rework"):
            extra.append("重做%s次" % s["rework"])
        if s.get("steer_count"):
            extra.append("追加指示%s次" % s["steer_count"])
        sm = str(s.get("summary") or "")
        lines.append("- %s %s：%s%s%s" % (
            s.get("id"), s.get("title") or "", s.get("status") or "?",
            ("（%s）" % "，".join(extra)) if extra else "",
            (" — " + sm[:120]) if sm else ""))
    aud = snap.get("audit") or {}
    if aud.get("status"):
        lines.append("只读审计：%s%s" % (
            aud.get("status"),
            (" verdict=%s 疑点%d条" % (aud.get("verdict") or "-", len(aud.get("issues") or [])))
            if aud.get("verdict") else ""))
    if final and snap.get("final"):
        lines += ["", "【最终答复】", str(snap.get("final"))]
    elif not final:
        lines += ["", "还在后台跑：可以用 swarm_ctl(action=status, run_id) 查进度，"
                      "也能 pause/resume/cancel/cancel_sub/steer/retry；用户也能在「🐝 蜂群监工」面板看。"]
    if snap.get("error"):
        lines.append("错误：%s" % snap["error"])
    return "\n".join(lines)


def swarm_run(goal, opts=None):
    """界面入口：启动一轮蜂群（后台线程跑），立刻返回 run_id；进度用 swarm_status 轮询或看事件。"""
    if not _swarm_available():
        return {"ok": False, "error": "蜂群模块未加载"}
    text = str(goal or "").strip()
    if len(text) < 2:
        return {"ok": False, "error": "目标太短：写清楚要回答什么、范围、期望产出"}
    o = _swarm_opts_clean(opts)
    mdl = o.pop("model", "") or _swarm_default_model()
    o["model"] = mdl
    try:
        rid = _dfy_swarm._new_run_id()
        sw = _dfy_swarm.start(text, _swarm_chat_factory(mdl), impls=_swarm_impls(),
                              ask=_swarm_ask_cb(rid), opts=o,
                              on_event=_swarm_event_push, run_id=rid)
        return {"ok": True, "run_id": sw.run_id, "status": sw.status, "model": mdl}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def swarm_list(limit=20):
    if _dfy_swarm is None:
        return {"ok": False, "error": "蜂群模块未加载"}
    try:
        n = max(1, min(60, int(limit or 20)))
    except Exception:
        n = 20
    return {"ok": True, "runs": _dfy_swarm.list_runs(n)}


def swarm_status(run_id):
    if _dfy_swarm is None:
        return {"ok": False, "error": "蜂群模块未加载"}
    rid = str(run_id or "").strip()
    snap = _dfy_swarm.snapshot(rid) if rid else None
    if not snap:
        return {"ok": False, "error": "没有这个蜂群任务：%s" % (rid or "（空）")}
    return {"ok": True, "run": snap}


def swarm_cancel(run_id):
    if _dfy_swarm is None:
        return {"ok": False, "error": "蜂群模块未加载"}
    return _dfy_swarm.cancel(str(run_id or ""))


def swarm_pause(run_id):
    if _dfy_swarm is None:
        return {"ok": False, "error": "蜂群模块未加载"}
    return _dfy_swarm.pause(str(run_id or ""))


def swarm_resume(run_id):
    if _dfy_swarm is None:
        return {"ok": False, "error": "蜂群模块未加载"}
    return _dfy_swarm.resume(str(run_id or ""))


def swarm_cancel_sub(run_id, sid):
    if _dfy_swarm is None:
        return {"ok": False, "error": "蜂群模块未加载"}
    return _dfy_swarm.cancel_sub(str(run_id or ""), str(sid or ""))


def swarm_steer(run_id, sid, text=""):
    if _dfy_swarm is None:
        return {"ok": False, "error": "蜂群模块未加载"}
    return _dfy_swarm.steer(str(run_id or ""), str(sid or ""), str(text or ""))


def swarm_retry(run_id, sid, note=""):
    if _dfy_swarm is None:
        return {"ok": False, "error": "蜂群模块未加载"}
    return _dfy_swarm.retry_sub(str(run_id or ""), str(sid or ""), str(note or ""))


def swarm_open(run_id):
    """在资源管理器里打开这轮蜂群落盘目录（manifest/plan/子任务报告/final）。"""
    if _dfy_swarm is None:
        return {"ok": False, "error": "蜂群模块未加载"}
    rid = str(run_id or "").strip()
    snap = _dfy_swarm.snapshot(rid) if rid else None
    if not snap:
        return {"ok": False, "error": "没有这个蜂群任务"}
    d = str(snap.get("dir") or "")
    if not d or not os.path.isdir(d):
        return {"ok": False, "error": "落盘目录不存在：%s" % (d or "（空）")}
    try:
        open_folder(d)
        return {"ok": True, "dir": d}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def _swarm_tool_task(a):
    """模型工具 swarm_task：启动一轮蜂群，最多等 wait_s 秒；没跑完先回编号 + 进度。"""
    if not _swarm_available():
        return {"text": "蜂群模块未加载，没法派活。"}
    task = str((a or {}).get("task") or "").strip()
    if len(task) < 2:
        return {"text": "任务描述太短：写清楚要回答什么、范围、期望产出。"}
    try:
        wait_s = float(a.get("wait_s") if a.get("wait_s") is not None else 75)
    except Exception:
        wait_s = 75.0
    if wait_s != wait_s:
        wait_s = 75.0
    wait_s = max(0.0, min(280.0, wait_s))
    mdl = _swarm_default_model()
    rid = _dfy_swarm._new_run_id()
    try:
        _dfy_swarm.start(task, _swarm_chat_factory(mdl), impls=_swarm_impls(),
                         ask=_swarm_ask_cb(rid),
                         opts={"allow_write": bool(a.get("allow_write")), "model": mdl},
                         on_event=_swarm_event_push, run_id=rid)
    except Exception as e:
        return {"text": "蜂群启动失败：%s: %s" % (type(e).__name__, e)}
    snap = _dfy_swarm.wait(rid, wait_s) if wait_s > 0 else _dfy_swarm.snapshot(rid)
    final = bool(snap) and snap.get("status") in _dfy_swarm.FINAL_STATUSES
    return {"text": _swarm_brief(snap, rid, final=final)}


def _swarm_tool_ctl(a):
    """模型工具 swarm_ctl：查进度/列表，或暂停/恢复/取消/追加指示/重跑。"""
    if _dfy_swarm is None:
        return {"text": "蜂群模块未加载。"}
    a = a or {}
    act = str(a.get("action") or "list").strip().lower()
    rid = str(a.get("run_id") or "").strip()
    sid = str(a.get("sid") or "").strip()
    text = str(a.get("text") or "")
    if act == "list":
        runs = _dfy_swarm.list_runs(15)
        if not runs:
            return {"text": "最近没有蜂群任务。"}
        lines = ["最近 %d 个蜂群任务：" % len(runs)]
        for r in runs:
            lines.append("- %s [%s] %s（子任务完成 %s/%s%s）%s" % (
                r.get("run_id"), r.get("status"), str(r.get("goal") or "")[:60],
                r.get("n_done"), r.get("n_subtasks"),
                ("，失败/取消 %s" % r.get("n_failed")) if r.get("n_failed") else "",
                "（进行中）" if r.get("live") else ""))
        return {"text": "\n".join(lines)}
    if not rid:
        return {"text": "action=%s 需要 run_id（先用 action=list 看有哪些）。" % act}
    if act == "status":
        snap = _dfy_swarm.snapshot(rid)
        if not snap:
            return {"text": "没有这个蜂群任务：%s" % rid}
        return {"text": _swarm_brief(snap, rid, final=snap.get("status") in _dfy_swarm.FINAL_STATUSES)}
    fn = {"pause": _dfy_swarm.pause, "resume": _dfy_swarm.resume, "cancel": _dfy_swarm.cancel}.get(act)
    try:
        if fn is not None:
            r = fn(rid)
        elif act == "cancel_sub":
            r = _dfy_swarm.cancel_sub(rid, sid)
        elif act == "steer":
            r = _dfy_swarm.steer(rid, sid, text)
        elif act == "retry":
            r = _dfy_swarm.retry_sub(rid, sid, text)
        else:
            return {"text": "不认识的 action：%s（可用 status/list/pause/resume/cancel/cancel_sub/steer/retry）" % act}
    except Exception as e:
        return {"text": "%s 执行失败：%s: %s" % (act, type(e).__name__, e)}
    if not isinstance(r, dict) or not r.get("ok"):
        return {"text": "操作失败：%s" % ((r or {}).get("error") if isinstance(r, dict) else r)}
    snap = _dfy_swarm.snapshot(rid) or {}
    info = {k: v for k, v in r.items() if k not in ("ok", "error")}
    return {"text": "已执行 %s：%s\n%s" % (act, json.dumps(info, ensure_ascii=False), _swarm_brief(snap, rid))}


