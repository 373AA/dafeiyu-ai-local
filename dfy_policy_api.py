# -*- coding: utf-8 -*-
"""阶段 2b（续）：工具策略 / 审计 / 策略自改进包装 API。

从 大肥鱼AI.py 原样搬出（只搬不改逻辑）：
- tool_schemas/tool_list/tool_policy_get/tool_policy_set/tool_trusted_clear/aggregate_tool_policy_state
- audit_tool/audit_tail/audit_stats/audit_open
- policy_pre/policy_after/policy_status/policy_proposals/policy_scan/policy_apply/
  policy_reject/policy_rollback/policy_enable/policy_open_report/_policy_round_start
policy_round/agent_cancel 留在主程序调用兼容导入。
"""
import json
import os

try:
    import dfy_tools as _dfy_tools
except Exception:
    _dfy_tools = None


def tool_schemas():
    return _dfy_tools.schemas() if _dfy_tools else []


def tool_list():
    return _dfy_tools.public_list() if _dfy_tools else []


def tool_policy_get():
    return _dfy_tools.load_policy() if _dfy_tools else {"policy": "ask", "trusted": [], "danger_always": True}


def tool_policy_set(policy, danger_always=None):
    return bool(_dfy_tools and _dfy_tools.set_policy(str(policy or ""), danger_always=danger_always))


def tool_trusted_clear():
    """清空持久信任与本会话信任，下一次写/执行操作重新弹授权。"""
    return bool(_dfy_tools and _dfy_tools.clear_trusted())


def aggregate_tool_policy_state():
    """给前端设置页/探针看的合并状态（策略是否生效、当前高危规则说明）。"""
    if not _dfy_tools:
        return {"ok": False, "error": "工具模块未加载"}
    p = _dfy_tools.load_policy()
    return {"ok": True, "policy": p.get("policy"), "trusted": p.get("trusted") or [],
            "session_trusted": p.get("session_trusted") or [],
            "danger_always": bool(p.get("danger_always", True))}


def audit_tool(name, args=None, ok=True, ms=0, source="ui", chars=0):
    """界面侧工具执行的审计入口（只记录不拦截）。

    后端 agent 循环自己会记（dfy_tools.execute 里），这里只服务前端 pump 那条路，
    否则同一个动作走哪条路会有两套账。
    """
    try:
        import dfy_audit
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except Exception:
                args = {"_raw": args[:200]}
        dfy_audit.record(name, args if isinstance(args, dict) else {},
                         ok=bool(ok), ms=int(ms or 0), source=str(source or "ui"),
                         content_chars=int(chars or 0))
    except Exception:
        pass
    return True


def audit_tail(n=50):
    """最近 n 条审计（界面/调试用）。"""
    try:
        import dfy_audit
        return dfy_audit.tail(n)
    except Exception:
        return []


def audit_stats():
    """当天审计的全量汇总（面板标题用）。

    和 audit_tail 分开：列表只取最近几百条给眼睛看，但「今天共 N 次」必须按全量算，
    否则日志一多，面板显示的数字反而比实际少。
    """
    try:
        import dfy_audit
        return dfy_audit.totals()
    except Exception:
        return {"calls": 0, "fail": 0, "tools": 0}


def audit_open():
    """打开审计日志目录（界面「打开日志目录」按钮）。"""
    try:
        import dfy_audit
        d = dfy_audit.log_dir()
        os.startfile(d)
        return d
    except Exception as e:
        return "打开失败：%s" % e


def policy_pre(name, args=None):
    """前端工具泵在真跑工具之前问一次：补默认参数 + 拿一行提示。

    只读：不执行工具、不改策略、不写审计；出错就原样返回，绝不让工具跑不起来。
    """
    try:
        import dfy_policy
        a = args
        if isinstance(a, str):
            try:
                a = json.loads(a) if a.strip() else {}
            except Exception:
                a = {}
        if not isinstance(a, dict):
            a = {}
        r = dfy_policy.pre_dispatch(str(name or ""), dict(a))
        return {"args": r.get("args") or a,
                "hints": r.get("hints") or [],
                "meta": r.get("meta") or {}}
    except Exception as e:
        return {"args": args if isinstance(args, dict) else {},
                "hints": [], "meta": {}, "error": "%s: %s" % (type(e).__name__, e)}


def policy_after(name, args=None, ok=True):
    """前端工具泵跑完之后回填一次，让「这轮读过什么」跟着走。"""
    try:
        import dfy_policy
        a = args
        if isinstance(a, str):
            try:
                a = json.loads(a) if a.strip() else {}
            except Exception:
                a = {}
        dfy_policy.after(str(name or ""), dict(a) if isinstance(a, dict) else {}, bool(ok))
        return True
    except Exception:
        return False


def policy_status():
    """策略当前状态：版本、规则数、kill switch、目录。"""
    try:
        import dfy_policy
        return dfy_policy.status()
    except Exception as e:
        return {"error": "%r" % (e,)}


def policy_proposals():
    """待批/已处理提案列表（含回放结论）。"""
    try:
        import dfy_policy_proposer as p
        out = []
        for it in p.load_proposals():
            out.append({"id": it.get("id"), "created_at": it.get("created_at"),
                        "note": it.get("note"), "status": it.get("status"),
                        "verdict": it.get("verdict"),
                        "rules": [r.get("id") for r in ((it.get("doc") or {}).get("rules") or [])]})
        return out
    except Exception as e:
        return [{"error": "%r" % (e,)}]


def policy_scan(days=14):
    """扫审计日志出提案（只写 proposals/，不改线上策略）。"""
    try:
        import dfy_policy_proposer as p
        r = p.scan(int(days or 14))
        p.report_html()
        return {"rows": r.get("rows"), "rounds": r.get("rounds"),
                "proposals": [{"id": x["id"], "note": x.get("note"), "status": x.get("status"),
                               "verdict": x.get("verdict")} for x in r.get("proposals") or []]}
    except Exception as e:
        return {"error": "%r" % (e,)}


def policy_apply(pid):
    """应用一条提案（写新版本 + 切指针）。失败不动现有版本。"""
    try:
        import dfy_policy_proposer as p
        return p.apply(str(pid or ""))
    except Exception as e:
        return {"ok": False, "error": "%r" % (e,)}


def policy_reject(pid, reason=""):
    try:
        import dfy_policy_proposer as p
        return p.reject(str(pid or ""), str(reason or ""))
    except Exception as e:
        return {"ok": False, "error": "%r" % (e,)}


def policy_rollback(version=None):
    """回滚；不传就退一个版本，退到 0 = 关掉全部策略。"""
    try:
        import dfy_policy
        v, err = dfy_policy.rollback(None if version in (None, "", 0, "0") else int(version))
        return {"ok": v is not None, "version": v, "error": err}
    except Exception as e:
        return {"ok": False, "error": "%r" % (e,)}


def policy_enable(flag=True):
    """kill switch：一处关掉，立刻回到"没有策略"。"""
    try:
        import dfy_policy
        st = dfy_policy.set_enabled(bool(flag))
        return {"ok": True, "enabled": bool(st.get("enabled"))}
    except Exception as e:
        return {"ok": False, "error": "%r" % (e,)}


def policy_open_report():
    """打开只读报告页（提案 + 回放结论 + 当前规则）。"""
    try:
        import dfy_policy_proposer as p
        path = p.report_html()
        os.startfile(path)
        return path
    except Exception as e:
        return "打开失败：%s" % e


def _policy_round_start():
    """每轮开始清掉策略层的「这轮读过什么」。

    去重只在同一轮里成立：跨轮累积会让第二轮读第一轮读过的文件也被提示，
    那属于误伤。策略模块没装/坏了就直接跳过，绝不影响主流程。
    """
    try:
        import dfy_policy
        dfy_policy.reset_session()
    except Exception:
        pass
