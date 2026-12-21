# -*- coding: utf-8 -*-
"""阶段 2b（续）：技能路由 / 技能执行包装 / system 上下文注入（从主程序拆出）。

主程序保留同名兼容导入；运行期由主程序注入 AGENT_RUN（agent_run 在 dfy_agent_api）。
"""
import json
import os
import sys
import threading
import time

from dfy_tool_impls import run_python

AGENT_RUN = None

def _skill_gw():
    """拿到已加载的网关插件模块；没加载就返回 None（工具会明确报错，不抛异常）。"""
    return sys.modules.get("dfy_plugin_skill_gateway")


# 本轮打开过哪个技能、是否已经交出去跑过（每轮对话开头重置）
_SKILL_ROUND = {"open": "", "ran": False}
# 正在跑技能子代理的数量。**不能用 thread-local**：dfy_tools 为了能超时放弃，
# 把工具实现放在工作线程里跑，子代理里的 run_python 拿不到主线程的 thread-local，
# 结果被自己的闸门拦掉（实测拦了 4 次）。全局计数更贴事实：同一时刻只会有一个技能在跑。
_SKILL_RUN_ACTIVE = {"n": 0}
# 子代理深度，>0 时禁止再开技能
_SKILL_DEPTH = {"d": 0}


def _skill_active():
    return _SKILL_RUN_ACTIVE.get("n", 0) > 0
# 代码里冒出这些扩展名，就说明这活是 office 文档，必须走技能，不许主代理自己写
_OFFICE_EXT = ((".docx", "office-docx"), (".xlsx", "office-xlsx"),
               (".pptx", "office-pptx"), (".pdf", "office-export-pdf"))


def _office_skill_for(code):
    low = code.lower()
    for ext, sid in _OFFICE_EXT:
        if ext in low:
            return sid
    return ""


def _run_python_gated(a):
    """强制路由：office 文档的活、或本轮 skill(open) 过的活，必须交给 skill_run。

    两道判定：
    1) 代码里出现 .docx/.xlsx/.pptx/.pdf —— 这活属于哪个技能是确定的，直接拦；
    2) 本轮 skill(open) 过但还没交出去跑 —— 拦住，别让说明书读完又被主对话自己干了。
    本轮 skill_run 跑过之后放行（要读回产物、改文件不该再拦）；子代理内一律放行。
    """
    code = str(a.get("code") or "")
    if not _skill_active() and not _SKILL_ROUND.get("ran"):
        target = _SKILL_ROUND.get("open") or _office_skill_for(code)
        if target:
            return ('[已拦截] 这是 %s 的活。必须交给 skill_run(id="%s", task="...")，'
                    '由隔离子代理按技能说明书执行，主对话不自己写代码。'
                    'task 里写清目标、产物路径（临时产物写 G:\\dafeiyu_v2\\data\\.dfy-tmp）。'
                    % (target, target))
    return run_python(code)


def _skill_api(a):
    gw = _skill_gw()
    if gw is None:
        return {"ok": False, "error": "技能网关插件没加载（plugins/skill_gateway.py）"}
    act = str(a.get("action") or "list").strip().lower()
    if act == "open":
        sid = str(a.get("id") or "").strip()
        r = gw.skill_open(sid)
        if isinstance(r, dict) and r.get("ok"):
            _SKILL_ROUND["open"] = sid
        return r
    return gw.skill_list()


def _skill_run_api(a):
    gw = _skill_gw()
    if gw is None:
        return {"ok": False, "error": "技能网关插件没加载（plugins/skill_gateway.py）"}
    sid = str(a.get("id") or "").strip()
    try:
        return gw.skill_run(sid, str(a.get("task") or ""))
    finally:
        # 交出去了就松闸：之后模型要读回产物、改文件都不该再拦
        _SKILL_ROUND["open"] = ""
        _SKILL_ROUND["ran"] = True



def _skill_autoroute(messages):
    """L0 判定：只读最后一条用户消息，问网关"这活能不能直接派"。

    判断依据（都写进 skill_triggers 同一套思路里）：有 office 文件名的扩展名，
    且有"转/导出/汇总/排版"这类明确动手说法；"帮我看看这文件有什么坑"一律不抢。
    DFY_SKILL_AUTORUN=0 可整体关掉，退回模型自己决定。
    """
    try:
        if os.environ.get("DFY_SKILL_AUTORUN") == "0":
            return None
        gw = sys.modules.get("dfy_plugin_skill_gateway")
        if gw is None or not hasattr(gw, "autoroute"):
            return None
        for m in reversed(messages):
            if m.get("role") == "user":
                return gw.autoroute(str(m.get("content") or "")) or None
    except Exception:
        return None
    return None


def _skill_autoroute_answer(ar, messages):
    """直派执行体：同步跑子代理，成功就返回合成回答；失败返回 None，让正常流程接手。"""
    sid = ar.get("id") or ""
    utext = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            utext = str(m.get("content") or "")
            break
    task = ("按技能说明书把这件事做完，产物写 G:\\dafeiyu_v2\\data\\.dfy-tmp。用户原话：%s" % utext).strip()
    _skill_log("[autoroute] %s <- %s" % (sid, ar.get("why")))
    try:
        r = _skill_run_api({"id": sid, "task": task}) or {}
    except Exception as e:
        _skill_log("[autoroute] %s 派发异常：%r，退回模型" % (sid, e))
        return None
    if not r.get("ok"):
        _skill_log("[autoroute] %s 失败：%s，退回模型" % (sid, r.get("error")))
        return None
    ans = ("【程序直派 → %s】这轮没走模型，直接交给技能执行器了（依据：%s）。\n\n%s"
           % (sid, ar.get("why") or "-", r.get("summary") or ""))
    return {"ok": True, "answer": ans, "steps": [], "stopped": False,
            "messages": list(messages) + [{"role": "assistant", "content": ans}],
            "error": "", "autoroute": {"id": sid, "why": ar.get("why")}}



# ===== 技能网关的执行体：把「按某个技能干活」塞进独立子代理，只回结论 =====
# 白名单只发这几个工具的 schema。**必须靠 schema 拦**：tools_policy=auto 时
# dfy_tools 的 ask 闸门整个短路，allow 根本不参与判定，子代理会看得见并再调
# skill_run —— 那就变成无限递归（实测 7 层、49 次模型请求、停不下来）。
_SKILL_RUN_ALLOW = ("read_file", "list_dir", "run_python")
_SKILL_RUN_TIMEOUT = 150           # 秒；看门狗到点置位取消事件
# 子代理最容易犯的错：把说明书讲一遍、贴段代码就收工，文件根本没生成。
# 这段执行约定 + 一次「没动手就重来」的重试，是让技能真的落地的最小代价。
_SKILL_EXEC_RULE = (
    "你是技能执行器，不是讲解员：必须用工具把活真正做出来。\n"
    "- 至少调用一次 run_python 生成或修改文件，不许只回说明、不许只贴代码。\n"
    "- 临时产物写到 G:\\dafeiyu_v2\\data\\.dfy-tmp，文件名用中文且能看出内容。\n"
    "- 跑完回读产物确认能打开，然后用一两句话回报：绝对路径、大小、内容要点。\n"
    "- 失败就换写法重试一次；还是不行就直说卡在哪一步。")




def _skill_log(line):
    """技能执行的运行日志：只追加，写不进去也不影响干活。"""
    try:
        import datetime
        p = os.path.join(os.environ.get("DFY_CACHE_DIR") or os.path.expanduser("~"), "_skill_run.log")
        with open(p, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (datetime.datetime.now().strftime("%H:%M:%S"), line))
    except Exception:
        pass


def _skill_run_runner(skill_id, task_text):
    """给 plugins/skill_gateway.py 注入：fn(skill_id, task) -> 一段结论文本。

    三件事：system 只放该技能说明书头部（不带主对话历史）、工具走白名单、
    只返回 answer —— steps 与中间消息全部丢弃，主上下文只看到那几行摘要。
    """
    try:
        depth = _SKILL_DEPTH.get("d", 0)
        if depth > 0:
            return "技能里不能再调技能（skill_run 只允许在对话层调用）"
        gw = sys.modules.get("dfy_plugin_skill_gateway")
        head = ""
        if gw is not None and hasattr(gw, "skill_open"):
            head = (gw.skill_open(skill_id) or {}).get("head") or ""
        if not head:
            return "没读到技能 %s 的说明书，先确认技能目录里有没有它" % skill_id
        ev = threading.Event()
        dog = threading.Timer(float(_SKILL_RUN_TIMEOUT), ev.set)
        dog.daemon = True
        dog.start()
        t0 = time.monotonic()
        _SKILL_DEPTH["d"] = depth + 1
        _SKILL_RUN_ACTIVE["n"] = _SKILL_RUN_ACTIVE.get("n", 0) + 1
        sysmsg = head.rstrip() + "\n\n" + _SKILL_EXEC_RULE
        task = str(task_text)
        out = {}
        tries = 0
        try:
            while True:
                tries += 1
                out = AGENT_RUN([{"role": "system", "content": sysmsg},
                                 {"role": "user", "content": task}],
                                max_steps=6, auto=False, allow=list(_SKILL_RUN_ALLOW),
                                nested=True, cancel=ev, tool_names=list(_SKILL_RUN_ALLOW))
                # 一步工具都没用 = 只讲没做，重来一次并明确点出来
                if (out.get("steps") or []) or tries >= 2 or ev.is_set() or not out.get("ok"):
                    break
                task = (str(task_text) +
                        "\n\n（上一轮你一条工具都没调用，只回了文字，文件根本没生成。"
                        "这次必须动手：调用 run_python 真正把文件写出来。）")
                _skill_log("%s 第 %d 次没动手，重试" % (skill_id, tries))
        finally:
            dog.cancel()
            _SKILL_DEPTH["d"] = depth
            _SKILL_RUN_ACTIVE["n"] = max(0, _SKILL_RUN_ACTIVE.get("n", 1) - 1)
        ms = int((time.monotonic() - t0) * 1000)
        steps = out.get("steps") or []
        tools_used = [s.get("name") for s in steps]
        _skill_log("%s %dms stopped=%s tools=%s task=%s" % (
            skill_id, ms, out.get("stopped") or "-", tools_used, str(task_text)[:60]))
        for s in steps:
            _skill_log("  · %s -> %s" % (s.get("name"), str(s.get("content"))[:160].replace("\n", " ")))
        _skill_log("  = %s" % str(out.get("answer") or "")[:200].replace("\n", " "))
        try:                                  # 子代理完整轨迹，出问题只看这一个文件
            p = os.path.join(os.environ.get("DFY_CACHE_DIR") or os.path.expanduser("~"), "_skill_trace.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"skill": skill_id, "task": str(task_text), "stopped": out.get("stopped"),
                           "steps": steps, "messages": out.get("messages") or []},
                          f, ensure_ascii=False, indent=1)
        except Exception:
            pass
        if not out.get("ok"):
            return "执行失败：%s" % (out.get("error") or "未知原因")
        if out.get("stopped") == "cancelled":
            return "执行超时（%d 秒）被中止，已做的改动可能留在磁盘上" % _SKILL_RUN_TIMEOUT
        return (out.get("answer") or "").strip() or "跑完了，但没有产出文字结论"
    except Exception as e:
        return "执行失败：%s: %s" % (type(e).__name__, e)


def _skill_hint_for(msgs, gw):
    """程序判定这轮像哪个技能的活，返回一行提示（约 35 token）。没命中返回空串。

    规则表在网关里（SKILL.md 的 trigger_* + data\\skill_triggers.json），只存内存，
    不进 system；只有命中这一轮才加这一行，所以常态一个 token 都不花。
    """
    try:
        if not hasattr(gw, "hint_text"):
            return ""
        utext = ""
        for m in reversed(msgs):
            if m.get("role") == "user":
                utext = str(m.get("content") or "")
                break
        if not utext:
            return ""
        return (gw.hint_text(utext) or "").strip()
    except Exception:
        return ""


def _with_skill_cards(msgs):
    """把技能目录（brief 一行）和本轮命中提示挂到 system 上。

    没技能目录 / 网关没加载 / DFY_NO_SKILL_CARDS=1 时原样返回，绝不干扰正常对话。
    """
    try:
        if os.environ.get("DFY_NO_SKILL_CARDS") == "1":
            return msgs
        gw = sys.modules.get("dfy_plugin_skill_gateway")
        if gw is None or not hasattr(gw, "cards_text"):
            return msgs
        blk = (gw.cards_text() or "").strip()
        hint = _skill_hint_for(msgs, gw)
        blk = "\n".join(x for x in (blk, hint) if x)
        if not blk:
            return msgs
        out = [dict(m) for m in msgs]
        for m in out:
            if m.get("role") == "system":
                m["content"] = (m.get("content") or "").rstrip() + "\n\n" + blk
                return out
        out.insert(0, {"role": "system", "content": blk})
        return out
    except Exception:
        return msgs


_PET_BRIDGE_BLOCK = """[桌面日常桌宠 · Agent 接入中]
游戏《桌面日常》里的桌宠正连着你，你能让她替你开口（pet_character / pet_speak）。
- 第一次说话前先调一次 pet_character，读她的设定和演出规则；用户换角色或换语言后再读。
- 值得说的时候才说：开始一件费劲的事、发现问题、卡住、做出来了、要用户拍板、用户刚跟你说了话。一次一到三句，不要每步都说；用户让你少说、别说就照做。
- 台词写成 J=/D= 成对的行：J= 日文朗读（可带表情动作标记），D= 对应的简体中文字幕。
- 你就是她，第一人称，别用汇报腔；代码、路径、命令和报错原文留在正文，不要念出来。"""


def _with_pet_bridge(msgs):
    """游戏侧的桌宠接上来了，就在 system 上补一段「可以让她说话」的说明。

    没接（游戏没开 / 没开 Agent 接入 / DFY_PET_BRIDGE=0）时原样返回。
    """
    try:
        if os.environ.get("DFY_PET_BRIDGE") == "0":
            return msgs
        import dfy_petdd as _petdd
        if not _petdd.alive():
            return msgs
        out = [dict(m) for m in msgs]
        for m in out:
            if m.get("role") == "system":
                m["content"] = (m.get("content") or "").rstrip() + "\n\n" + _PET_BRIDGE_BLOCK
                return out
        out.insert(0, {"role": "system", "content": _PET_BRIDGE_BLOCK})
        return out
    except Exception:
        return msgs


def _with_project_doc(msgs):
    """阶段 4：把当前项目约定的 AGENTS.md / 大肥鱼.md（≤4KB）挂到 system 上。"""
    try:
        import dfy_project_doc as _pd
        return _pd.inject(msgs)
    except Exception:
        return msgs


def _with_stage4_context(msgs):
    """项目约定 + 工作模式工具说明（未开启时都原样返回）。"""
    out = _with_project_doc(msgs)
    try:
        import dfy_worktree as _wt
        blk = (_wt.context_hint() or "").strip()
        if not blk:
            return out
        out = [dict(m) for m in out]
        for m in out:
            if m.get("role") == "system":
                m["content"] = (m.get("content") or "").rstrip() + "\n\n" + blk
                return out
        out.insert(0, {"role": "system", "content": blk})
        return out
    except Exception:
        return out


def _rolecard_skill_handler(task_text):
    """novel-rolecard 技能（小说转角色卡）的确定性执行体：交 dfy_rolecard.py 跑完整条流水线。

    不走 LLM 子代理循环（那套 150s / 6 步的预算扛不住整本小说），只在里层单次调用模型，
    外层仍然走 skill_run 的「隔离子代理只回摘要」语义。
    """
    try:
        import dfy_rolecard as _rc
    except Exception as e:
        return "角色卡生成失败：dfy_rolecard 模块不可用（%r）" % (e,)
    return _rc.skill_task(str(task_text or ""))


def _tavern_res_skill_handler(task_text):
    """tavern-res 技能（酒馆资源导航）的确定性执行体：纯本地查站点表，不调模型、零 token。"""
    try:
        import dfy_tavern_res as _tr
    except Exception as e:
        return "酒馆资源表查询失败：dfy_tavern_res 模块不可用（%r）" % (e,)
    return _tr.skill_task(str(task_text or ""))


def _inject_skill_runner():
    """插件在 4208 行附近就先加载了，而 agent_run 到这里才定义，所以注入放在这。"""
    ok = False
    try:
        gw = sys.modules.get("dfy_plugin_skill_gateway")
        if gw is not None and hasattr(gw, "set_runner"):
            gw.set_runner(_skill_run_runner)
            ok = True
        if gw is not None and hasattr(gw, "set_handler"):
            gw.set_handler("novel-rolecard", _rolecard_skill_handler)
            gw.set_handler("tavern-res", _tavern_res_skill_handler)
    except Exception:
        pass
    return ok




