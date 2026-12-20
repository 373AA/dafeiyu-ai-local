# -*- coding: utf-8 -*-
"""主程序 ↔ 语音通话（19400）的对话桥。

用途（给 11439 回环端点调用）：
  - chat_context(limit)：读取「界面当前正在看的对话」的最近消息，
    先调页面里的 window.__dfyVoiceCtx(limit)（含未保存状态），页面不可用时退回 chats.json。
  - chat_push(payload)：把语音识别出的用户输入 / 语音回复写进当前对话，
    先推 window.__dfyEvent('voice_chat', payload) 由前端落消息并 saveCurrentChat()，
    推送失败时退回直接改 chats.json（load_chats/save_chats 合并式保存）。
所有函数都不抛异常，失败返回 {"ok": False, ...}，语音通话那边会退回本地会话。
"""
from __future__ import annotations

import json
import threading
import time

_DEPS = {"eval_js": None, "push": None, "load_chats": None, "save_chats": None}
_STATE = {"active_chat": None}
_LOCK = threading.Lock()


def ensure(eval_js=None, push=None, load_chats=None, save_chats=None):
    if eval_js is not None:
        _DEPS["eval_js"] = eval_js
    if push is not None:
        _DEPS["push"] = push
    if load_chats is not None:
        _DEPS["load_chats"] = load_chats
    if save_chats is not None:
        _DEPS["save_chats"] = save_chats
    return True


def _norm_messages(msgs, limit: int) -> list[dict]:
    out: list[dict] = []
    for m in msgs or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role == "work":
            w = m.get("w") if isinstance(m.get("w"), dict) else {}
            content = str(w.get("answer") or "")
            role = "assistant"
        elif role in ("user", "assistant"):
            content = str(m.get("content") or "")
        else:
            continue
        content = content.strip()
        if not content:
            continue
        out.append({"role": role, "content": content[:1200]})
    return out[-max(1, limit):]


def _find_chat(chats: list, cid):
    if not isinstance(chats, list) or not chats:
        return None
    if cid is not None and str(cid) != "":
        for c in chats:
            if isinstance(c, dict) and str(c.get("id")) == str(cid):
                return c
    for c in chats:
        if isinstance(c, dict) and (c.get("isMain") or str(c.get("id")) == "main"):
            return c
    return chats[0] if isinstance(chats[0], dict) else None


def chat_context(limit: int = 12, chat_id=None) -> dict:
    """当前（或指定 chat_id）对话最近 limit 条可读消息（只保留 user/assistant 文本）。"""
    try:
        limit = max(1, min(40, int(limit or 12)))
    except Exception:
        limit = 12
    # 1) 优先读界面里的实时状态（当前对话 + 未保存的流式消息）
    ev = _DEPS.get("eval_js")
    if callable(ev):
        try:
            cid_arg = "" if chat_id is None else str(chat_id)
            js = ("(function(){try{return (window.__dfyVoiceCtx?window.__dfyVoiceCtx(%d,%s):'');}"
                  "catch(e){return '';}})()" % (limit, json.dumps(cid_arg)))
            raw = ev(js)
            if isinstance(raw, str) and raw.strip():
                data = json.loads(raw)
                if isinstance(data, dict):
                    cid = data.get("id")
                    want = chat_id if chat_id is not None else cid
                    if want is not None and str(want) != "":
                        with _LOCK:
                            _STATE["active_chat"] = str(want)
                    msgs = _norm_messages(data.get("messages"), limit)
                    if msgs:
                        return {"ok": True, "id": (want if want is not None else cid),
                                "title": data.get("title") or "",
                                "messages": msgs, "source": "ui"}
        except Exception:
            pass
    # 2) 退回磁盘上的当前/主对话
    load = _DEPS.get("load_chats")
    if callable(load):
        try:
            chats = load() or []
            with _LOCK:
                cid = chat_id if chat_id is not None else _STATE.get("active_chat")
            c = _find_chat(chats, cid)
            if c:
                if c.get("id") is not None:
                    with _LOCK:
                        _STATE["active_chat"] = str(c.get("id"))
                msgs = _norm_messages(c.get("msgs"), limit)
                return {"ok": True, "id": c.get("id"), "title": c.get("title") or "",
                        "messages": msgs, "source": "disk"}
        except Exception as e:
            return {"ok": False, "error": str(e)}
    return {"ok": False, "error": "界面与对话文件都不可用"}


def chat_persona(text: str = "", history: str = "") -> dict:
    """当前对话启用的人格/角色卡（与主对话 prompt.ts 的 charcard_active 同一来源）。

    语音通话每轮调用：启用角色卡时返回 card.base/lore/post；未启用返回 active=False。
    """
    try:
        import dfy_charcard
        r = dfy_charcard.active_prompt(str(text or ""), str(history or ""))
        return r if isinstance(r, dict) else {"ok": True, "active": False}
    except Exception as e:
        return {"ok": False, "active": False, "error": str(e)}


def chat_push(payload: dict) -> dict:
    """把一条语音消息写进当前对话并保存。"""
    if not isinstance(payload, dict):
        return {"ok": False, "error": "body 需为 JSON 对象"}
    role = str(payload.get("role") or "").strip()
    content = str(payload.get("content") or "").strip()
    if role not in ("user", "assistant"):
        return {"ok": False, "error": "role 只能是 user / assistant"}
    if not content:
        return {"ok": False, "error": "content 不能为空"}
    try:
        ts = int(payload.get("ts") or time.time() * 1000)
    except Exception:
        ts = int(time.time() * 1000)
    msg = {"role": role, "content": content, "ts": ts, "voice": True}
    if payload.get("partial"):
        msg["partial"] = True

    # 1) 推给界面：__dfyEvent('voice_chat') 会 append 到当前对话、render、saveCurrentChat
    push = _DEPS.get("push")
    if callable(push):
        try:
            if push("voice_chat", msg):
                return {"ok": True, "source": "ui"}
        except Exception:
            pass

    # 2) 界面不在/推送失败：直接落盘（合并式保存，不覆盖别的对话）
    load, save = _DEPS.get("load_chats"), _DEPS.get("save_chats")
    if not callable(load) or not callable(save):
        return {"ok": False, "error": "推送与落盘都不可用"}
    try:
        chats = load() or []
        with _LOCK:
            cid = _STATE.get("active_chat")
        c = _find_chat(chats, cid)
        if c is None:
            c = {"id": cid or "main", "title": (content[:24] if role == "user" else "新对话"), "msgs": []}
            if not isinstance(chats, list):
                chats = []
            chats.insert(0, c)
        msgs = c.get("msgs")
        if not isinstance(msgs, list):
            msgs = []
            c["msgs"] = msgs
        msgs.append(msg)
        if role == "user" and (not str(c.get("title") or "").strip()
                               or str(c.get("title")) in ("新对话",)):
            c["title"] = content[:24]
        save([c])
        with _LOCK:
            _STATE["active_chat"] = str(c.get("id"))
        return {"ok": True, "source": "disk", "id": c.get("id")}
    except Exception as e:
        return {"ok": False, "error": str(e)}