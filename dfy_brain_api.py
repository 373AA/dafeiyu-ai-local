# -*- coding: utf-8 -*-
"""阶段 2b（续）：夜间巩固 / 经验手册 / 显著性包装 API。

从 大肥鱼AI.py 原样搬出：consolidate_*、playbook_*、salience_* 包装。
consolidate_accept 通过 dfy_memory_api 的 memory_add/load_memory/memory_delete 写回记忆。
"""
import sys

from dfy_memory_api import memory_add, load_memory, memory_delete


# ===== 夜间记忆巩固（dfy_consolidate：类脑海马体离线重放）=====
# 只出候选（<DATA>/consolidate/pending.json），必须经下面 consolidate_accept 人工/规则确认才写回记忆。
try:
    import dfy_consolidate as _consol
except Exception as _e:
    _consol = None
    try:
        sys.stderr.write("[consolidate] import failed: %r\n" % (_e,))
    except Exception:
        pass

# ===== ACE 经验手册（dfy_playbook：类脑二期，工作任务经验沉淀→注入 DSH 工作内核）=====
try:
    import dfy_playbook as _playbook
except Exception as _e:
    _playbook = None
    try:
        sys.stderr.write("[playbook] import failed: %r\n" % (_e,))
    except Exception:
        pass


def playbook_list(status=""):
    if _playbook is None:
        return {"ok": False, "error": "dfy_playbook 模块没加载"}
    es = _playbook.list_all(status or None)
    return {"ok": True, "items": es, "active": len([e for e in es if e.get("status") == "active"])}


def playbook_add(title, tip, when=""):
    if _playbook is None:
        return {"ok": False, "error": "dfy_playbook 模块没加载"}
    return _playbook.add(title, when or "", tip or "", "", "manual")


def playbook_retire(pid):
    if _playbook is None:
        return {"ok": False, "error": "dfy_playbook 模块没加载"}
    return _playbook.retire(pid)


def playbook_feedback(pid, ok=True):
    if _playbook is None:
        return {"ok": False, "error": "dfy_playbook 模块没加载"}
    return _playbook.feedback(pid, ok=bool(ok))


def consolidate_status():
    if _consol is None:
        return {"ok": False, "error": "dfy_consolidate 模块没加载"}
    return _consol.status()


def consolidate_run(force=True):
    if _consol is None:
        return {"ok": False, "error": "dfy_consolidate 模块没加载"}
    return _consol.run(reason="manual", force=bool(force))


def consolidate_pending():
    if _consol is None:
        return {"ok": False, "error": "dfy_consolidate 模块没加载"}
    d = _consol.pending()
    return {"ok": True, "run_id": d.get("run_id") or "",
            "candidates": d.get("candidates") or [], "forget": d.get("forget") or [],
            "playbook": d.get("playbook") or [], "quality": d.get("quality") or {}}


def consolidate_set(patch=None):
    if _consol is None:
        return {"ok": False, "error": "dfy_consolidate 模块没加载"}
    return _consol.set_config(patch or {})


def consolidate_reject(cid):
    if _consol is None:
        return {"ok": False, "error": "dfy_consolidate 模块没加载"}
    c = _consol.get_candidate(cid)
    if not c:
        return {"ok": False, "error": "not_found"}
    _consol.mark(cid, "rejected")
    return {"ok": True, "cid": cid}


def consolidate_accept(cid):
    """确认一条巩固候选：add → memory_add(pin=False)；forget → 删除并留底 archived.jsonl。"""
    if _consol is None:
        return {"ok": False, "error": "dfy_consolidate 模块没加载"}
    c = _consol.get_candidate(cid)
    if not c:
        return {"ok": False, "error": "not_found"}
    if c.get("status") != "pending":
        return {"ok": False, "error": "already_%s" % c.get("status"), "candidate": c}
    act = c.get("action")
    if act == "add":
        r = memory_add(c.get("text"), kind=c.get("kind") or "fact", scope="global", pin=False)
        if r.get("ok"):
            it = r.get("item") or {}
            _consol.mark(cid, "accepted_dup" if r.get("dup") else "accepted", "mem=%s" % (it.get("id") or ""))
        return {"ok": bool(r.get("ok")), "result": r, "candidate": c}
    if act == "forget":
        mid = c.get("mid")
        mem = load_memory()
        orig = next((x for x in (mem.get("items") or []) if str(x.get("id")) == str(mid)), None)
        if not orig:
            _consol.mark(cid, "rejected", "missing_in_memory")
            return {"ok": False, "error": "item_missing", "candidate": c}
        r = memory_delete(mid)
        if r.get("ok"):
            _consol.archive([orig])
            _consol.mark(cid, "accepted", "archived")
        return {"ok": bool(r.get("ok")), "result": r, "candidate": c}
    if act == "playbook":
        if _playbook is None:
            return {"ok": False, "error": "dfy_playbook 模块没加载"}
        r = _playbook.add(c.get("title"), c.get("when") or "", c.get("tip") or "",
                          c.get("evidence") or "", c.get("src") or "model")
        if r.get("ok"):
            ent = r.get("entry") or {}
            _consol.mark(cid, "accepted_dup" if r.get("dup") else "accepted", "pb=%s" % (ent.get("id") or ""))
        return {"ok": bool(r.get("ok")), "result": r, "candidate": c}
    return {"ok": False, "error": "unknown_action"}


# ===== 统一显著性总线（dfy_salience：类脑丘脑门控 + 全局工作空间）=====
def salience_status():
    try:
        import dfy_salience as _sal
        return _sal.status()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def salience_set(patch=None):
    try:
        import dfy_salience as _sal
        return _sal.set_config(patch or {})
    except Exception as e:
        return {"ok": False, "error": str(e)}
