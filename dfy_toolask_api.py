# -*- coding: utf-8 -*-
"""阶段 2b（续）：工具授权弹窗桥 / 工具审批 / agent 取消（从主程序拆出）。

主程序注入 WINDOW（界面就绪后）与 UI_PUSH（dfy_ui_push 通道）；无界面/超时/取消一律 fail closed。
"""
import json
import os
import threading
import time

try:
    import dfy_tools as _dfy_tools
except Exception:
    _dfy_tools = None

WINDOW = None
UI_PUSH = None
_AGENT_CANCEL = threading.Event()


def _ui_push(channel, js):
    if UI_PUSH is None:
        return False
    try:
        return UI_PUSH(channel, js)
    except Exception:
        return False


def agent_cancel():
    _AGENT_CANCEL.set()
    try:
        _deny_all_tool_asks("cancelled")
    except Exception:
        pass
    return True



# ---------------------------------------------------------------- 工具授权弹窗桥
# 后端 agent 循环与 DSH 工作模式共用这一条：需要授权时推事件给界面，
# 界面弹确认框后调用 tool_approve(request_id, decision, remember) 放行/拒绝。
# 没有界面/超时/取消一律按拒绝处理（fail closed）。
_TOOL_ASKS = {}
_TOOL_ASKS_LOCK = threading.Lock()
_TOOL_ASK_TIMEOUT = 90


def _tool_ask_ready():
    try:
        if WINDOW is None:
            return False
        return bool(WINDOW.evaluate_js("!!(window.__dfyToolAsk && window.__dfyToolAskReady)"))
    except Exception:
        return False


def _tool_ask_push(payload):
    js = "window.__dfyToolAsk && window.__dfyToolAsk(%s)" % (
        json.dumps(payload, ensure_ascii=False, default=str))
    return _ui_push("tool_ask", js)


def _deny_all_tool_asks(reason="cancelled"):
    with _TOOL_ASKS_LOCK:
        slots = list(_TOOL_ASKS.values())
    for s in slots:
        try:
            if not s.get("decision"):
                s["decision"] = "deny"
                s["detail"] = str(reason or "cancelled")
            s["ev"].set()
        except Exception:
            pass


def _ask_user_tool(name, args, decision, source="agent", timeout=None, cancel=None):
    """推授权请求给界面并等用户点。返回 (allowed, {rule, detail})。

    cancel：可选 threading.Event；置位（整轮/子任务被取消）时立刻按拒绝收尾，不再干等。
    """
    if not _dfy_tools:
        return False, {"rule": "no_tools", "detail": "工具模块未加载"}
    risk = (decision or {}).get("risk") or _dfy_tools.analyze(name, args)
    if not _tool_ask_ready():
        return False, {"rule": "no_ui", "detail": "授权弹窗不可用（界面未就绪），为了安全已拒绝"}
    rid = "ta_%d_%s" % (int(time.time() * 1000), os.urandom(4).hex())
    tmo = int(timeout or _TOOL_ASK_TIMEOUT)
    slot = {"ev": threading.Event(), "decision": "", "remember": False,
            "name": str(name), "args": args, "at": time.time(), "source": str(source or "agent"),
            "risk": risk}
    with _TOOL_ASKS_LOCK:
        _TOOL_ASKS[rid] = slot
    payload = {
        "kind": "request", "id": rid, "name": str(name),
        "label": str(risk.get("label") or name), "source": str(source or "agent"),
        "args": args, "summary": str(risk.get("summary") or ""),
        "risk": {"dangerous": bool(risk.get("dangerous")),
                 "level": risk.get("level") or "", "tags": risk.get("tags") or [],
                 "labels": risk.get("labels") or [], "reasons": risk.get("reasons") or []},
        "rule": str((decision or {}).get("rule") or ""),
        "detail": str((decision or {}).get("detail") or ""),
        "timeout_sec": tmo, "allow_remember": not bool(risk.get("dangerous")),
    }
    pushed = _tool_ask_push(payload)
    if not pushed:
        with _TOOL_ASKS_LOCK:
            _TOOL_ASKS.pop(rid, None)
        return False, {"rule": "no_ui", "detail": "授权请求推送失败，为了安全已拒绝"}
    deadline = time.time() + tmo + 2
    while time.time() < deadline:
        if slot["ev"].wait(0.25):
            break
        if (source == "agent" and _AGENT_CANCEL.is_set()) \
                or (cancel is not None and cancel.is_set()):
            slot["decision"] = slot.get("decision") or "deny"
            slot["detail"] = slot.get("detail") or "cancelled"
            break
    with _TOOL_ASKS_LOCK:
        _TOOL_ASKS.pop(rid, None)
    try:
        _tool_ask_push({"kind": "resolved", "id": rid,
                        "decision": slot.get("decision") or "timeout",
                        "detail": slot.get("detail") or ""})
    except Exception:
        pass
    if slot.get("decision") == "allow":
        remember = bool(slot.get("remember")) and not bool(risk.get("dangerous"))
        if remember:
            try:
                _dfy_tools.session_trust(name)
            except Exception:
                pass
        return True, {"rule": "user_allowed_session" if remember else "user_allowed",
                      "detail": "用户在界面允许%s" % ("并信任本会话" if remember else "一次")}
    if slot.get("decision") == "deny":
        return False, {"rule": "denied_by_user",
                       "detail": "用户拒绝了这次操作" if slot.get("detail") not in ("cancelled",) else "用户取消了本轮"}
    return False, {"rule": "approval_timeout", "detail": "等待授权超时，已拒绝"}


def tool_approve(request_id, decision="deny", remember=False):
    """界面调用：批准/拒绝一次待授权请求。只在内存里等界面调用，不暴露给外部。"""
    rid = str(request_id or "")
    dec = "allow" if str(decision or "").lower() in ("allow", "yes", "ok", "允许") else "deny"
    with _TOOL_ASKS_LOCK:
        slot = _TOOL_ASKS.get(rid)
    if not slot:
        return {"ok": False, "error": "授权请求不存在或已过期"}
    if slot.get("decision"):
        return {"ok": True, "id": rid, "decision": slot.get("decision"), "already": True}
    try:
        slot["decision"] = dec
        slot["remember"] = bool(remember)
        slot["detail"] = "user"
        slot["ev"].set()
    except Exception as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "id": rid, "decision": dec}


def _tool_gate_ask(name, args, auto=False, allowed=None, source="agent", cancel=None):
    """agent 循环的 ask 回调：先算规则，需要授权就弹界面并等结果。cancel 见 _ask_user_tool。"""
    d = _dfy_tools.decide(name, args=args, auto=auto, allowed=allowed, source=source)
    if d.get("allowed") or not d.get("ask_user"):
        return d
    ok, info = _ask_user_tool(name, args, d, source=source, cancel=cancel)
    out = dict(d)
    if ok:
        out.update(allowed=True, rule=info.get("rule") or "user_allowed",
                   detail=info.get("detail") or "用户允许")
    else:
        out.update(allowed=False, rule=info.get("rule") or "denied",
                   detail=info.get("detail") or "用户拒绝")
    return out


def _dsh_tool_ask(payload):
    """DSH 工作内核插件（11439 /api/tool/ask）调这里：统一按同一套风险规则授权。"""
    if not _dfy_tools:
        return {"ok": False, "decision": "deny", "reason": "工具模块未加载"}
    payload = payload if isinstance(payload, dict) else {}
    name = str(payload.get("name") or payload.get("tool") or "")
    args = payload.get("args")
    if args is None:
        args = payload.get("arguments")
    if not isinstance(args, (dict, list, str)):
        args = {}
    if not name:
        return {"ok": False, "decision": "deny", "reason": "缺少工具名"}
    d = _tool_gate_ask(name, args, auto=False, allowed=None, source="dsh")
    return {
        "ok": True,
        "decision": "allow" if d.get("allowed") else "deny",
        "ask": bool(d.get("ask_user")),
        "rule": d.get("rule") or "",
        "reason": d.get("detail") or "",
        "risk": {k: (d.get("risk") or {}).get(k) for k in ("dangerous", "level", "tags", "labels", "summary", "reasons")},
    }


