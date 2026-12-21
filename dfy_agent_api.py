# -*- coding: utf-8 -*-
"""阶段 2b（续）：Agent 工具执行器 / 主循环 agent_run / 流式入口 agent_send / 桌面桌宠桥。

主程序保留同名兼容导入；运行期注入 UI_PUSH 与 SHOT_FOR_MODEL。
"""
import contextlib
import json
import os
import threading
import time
import urllib.request

import api_base
import llm_params

try:
    import dfy_agent as _dfy_agent
    import dfy_tools as _dfy_tools
    import dfy_llm as _dfy_llm
except Exception as _e:
    _dfy_agent = None
    _dfy_tools = None
    _dfy_llm = None
    print("[agent] 循环模块不可用：%r" % (_e,))
try:
    import dfy_swarm as _dfy_swarm
except Exception as _e:
    _dfy_swarm = None

from dfy_tool_impls import read_file, list_dir, web_search, run_python, open_folder
from dfy_settings_api import load_setting
from dfy_policy_api import tool_schemas, _policy_round_start
from dfy_memory_api import memory_search
from dfy_library_api import lib_search_text, lib_read_text
from dfy_dshwork_api import dshwork_task
from dfy_toolask_api import _AGENT_CANCEL, _deny_all_tool_asks, _tool_gate_ask
from dfy_skill_api import (
    _SKILL_ROUND, _skill_autoroute, _skill_autoroute_answer, _run_python_gated,
    _skill_api, _skill_run_api, _with_skill_cards, _with_pet_bridge,
    _with_stage4_context,
)

_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
WINDOW = None
UI_PUSH = None
SHOT_FOR_MODEL = None
try:
    import dfy_ui_push as _dfy_ui_push
except Exception:
    _dfy_ui_push = None
_AGENT_PUSH_STATS = (_dfy_ui_push.channel("agent") if _dfy_ui_push
                     else {"ok": 0, "fail": 0, "last": "", "kinds": {}})


def _ui_push(channel, js):
    if UI_PUSH is None:
        return False
    try:
        return UI_PUSH(channel, js)
    except Exception:
        return False


def _swarm_tool_call(which, a):
    """延迟导入蜂群模块，避免 agent <-> swarm 的模块级循环依赖。"""
    try:
        import dfy_swarm_api as _sw
    except Exception as e:
        return {"text": "蜂群模块未加载：%r" % (e,)}
    return getattr(_sw, which)(a)


def _agent_impls():
    """后端工具执行器：直接用主程序里那几个胖实现，保证和界面里手点一致。"""
    impls = {
        "read_file": lambda a: read_file(str(a.get("path") or "")),
        "list_dir": lambda a: list_dir(str(a.get("path") or "") or None),
        "web_search": lambda a: web_search(str(a.get("query") or "")),
        # 本轮已打开技能时，主代理不许自己跑代码收尾，一律赶去 skill_run
        "run_python": lambda a: _run_python_gated(a),
        "take_screenshot": lambda a: SHOT_FOR_MODEL(),
        "open_path": lambda a: open_folder(str(a.get("path") or "") or None),
        # 主对话派活给 DSH 工作区：多步骤的活、要看图、要用市场插件时走这条
        "dsh_task": lambda a: dshwork_task(str(a.get("task") or ""), a.get("images")),
        # 记忆检索：用户问"我之前说过什么""DSH 里定过什么"时翻库，返回原文
        "memory_search": lambda a: memory_search(str(a.get("query") or ""), a.get("scope") or "all"),
        # 资料库：翻用户放进资料库的文档（pdf/word/excel/ppt/文本，走 SQLite 索引 + 8082 向量混合）
        "library_search": lambda a: lib_search_text(str(a.get("query") or ""), a.get("top") or 6),
        "library_read": lambda a: lib_read_text(str(a.get("rel") or ""), a.get("offset") or 0, a.get("chars") or 4000),
        # 技能：先查目录/取说明书（skill），再交给隔离子代理执行（skill_run）
        "skill": lambda a: _skill_api(a),
        "skill_run": lambda a: _skill_run_api(a),
        # 桌面日常桌宠：Agent 接入（MCP）→ 她用自己的声音和动作说话
        "pet_character": lambda a: _petdd_api("character"),
        "pet_speak": lambda a: _petdd_api("speak", str(a.get("script") or "")),
        # 蜂群：把一个大任务拆给多个子代理并行干，监工复核 + 只读审计 + 汇总
        "swarm_task": lambda a: _swarm_tool_call("_swarm_tool_task", a),
        "swarm_ctl": lambda a: _swarm_tool_call("_swarm_tool_ctl", a),
    }
    try:
        import dfy_worktree as _wt
        if _wt.enabled():
            impls["worktree_util"] = lambda a: _wt.tool_worktree(a)
            impls["apply_patch"] = lambda a: _wt.tool_apply_patch(a)
    except Exception:
        pass
    return impls


def _swarm_impls():
    """蜂群子代理用的执行器：主程序胖实现 + 不带主对话闸门的 run_python。

    主对话的 _run_python_gated 会按 _SKILL_ROUND 拦代码；蜂群子代理是独立任务，
    不该被「主对话开过某技能」误拦，所以这里换成干净的 run_python。
    """
    impls = _agent_impls()
    impls["run_python"] = lambda a: run_python(str(a.get("code") or ""))
    return impls


def _petdd_api(action, script=""):
    """桌面日常 MCP 桥：读她 / 让她说话。游戏没开或没开 Agent 接入时给明确提示。"""
    try:
        import dfy_petdd as _petdd
    except Exception as e:
        raise RuntimeError("桌宠桥模块不可用：%r" % (e,))
    if action == "character":
        return _petdd.character(refresh=True)
    return _petdd.speak(script)



# 事件推送的成败计数：主程序 _ui_push 通道统一返回 True/False，这里按 kind 记账。


def _agent_push(kind, payload):
    """把 agent 事件推给界面：window.__dfyOnAgent(kind, data)。界面没挂就当没有。"""
    js = "window.__dfyOnAgent && window.__dfyOnAgent(%s,%s)" % (
        json.dumps(kind), json.dumps(payload, ensure_ascii=False))
    ok = _ui_push("agent", js)
    if ok:
        _AGENT_PUSH_STATS["kinds"][kind] = _AGENT_PUSH_STATS["kinds"].get(kind, 0) + 1


def _agent_budget():
    """本轮工具阶段的总时长上限（秒，0 = 不限）。

    max_steps 只管步数，4 步各 20 秒的工具就能拖两分钟；DFY_TOOL_BUDGET 可调，默认 150。
    """
    try:
        return float(os.environ.get("DFY_TOOL_BUDGET") or 150)
    except Exception:
        return 150.0



def _scene_of(messages, opts=None):
    """按本轮场景临时开关 worktree_util/apply_patch（线程内生效，退出自动恢复）。"""
    try:
        import dfy_worktree as _wt
        return _wt.scene_scope(_wt.detect_scene(messages, opts=opts))
    except Exception:
        return contextlib.nullcontext()


def agent_run(messages, model=None, max_steps=4, auto=False, allow=None,
              nested=False, cancel=None, tool_names=None):
    with _scene_of(messages, {"nested": bool(nested)}):
        return _agent_run_impl(messages, model=model, max_steps=max_steps, auto=auto,
                               allow=allow, nested=nested, cancel=cancel,
                               tool_names=tool_names)


def _agent_run_impl(messages, model=None, max_steps=4, auto=False, allow=None,
              nested=False, cancel=None, tool_names=None):
    """后端跑一轮带工具的对话。

    messages: [{role, content}, ...]（前端把历史整理好传进来）
    auto=True 时非只读工具不再问；否则只有 allow 里列出的工具放行，其余拒绝。
    nested=True：本轮是子代理内部调用（技能网关起的），不清取消标志、不重置轮次状态、
      不挂技能目录卡 —— 否则子代理会把主轮的状态搅乱，停止按钮也会失效。
    cancel: 外部取消事件（子代理用自己的，超时由看门狗 set）。
    tool_names: 只把这几个工具的 schema 发给模型。**这是比 allow 更硬的闸门**：
      tools_policy 是 auto 时 allow 根本不参与判定，只能靠 schema 层面不给它。
    返回 {"ok":True,"answer":...,"steps":[...],"stopped":...}
    """
    if not (_dfy_agent and _dfy_tools):
        return {"ok": False, "error": "agent 模块未加载"}
    if not isinstance(messages, list) or not messages:
        return {"ok": False, "error": "messages 为空"}
    ev = cancel or _AGENT_CANCEL
    if not nested:
        _AGENT_CANCEL.clear()
        try:
            _deny_all_tool_asks("new_turn")
        except Exception:
            pass
        _policy_round_start()
        _SKILL_ROUND["open"] = ""      # 每轮重置：上一轮开过技能不该挡住这一轮
        _SKILL_ROUND["ran"] = False
        # L0 直派：有明确文件 + 明确动手说法时，程序直接交给技能执行器，模型不参与
        _ar = _skill_autoroute(messages)
        if _ar:
            _out = _skill_autoroute_answer(_ar, messages)
            if _out:
                return _out
    mdl = model or load_setting("model") or "qwen3:8b"
    # 与 agent_send 同一套：本地模式下对齐到 8090 真正加载的档位
    mdl = api_base.normalize_model(mdl) or mdl
    allowed = set(allow or [])

    def chat(msgs, tools):
        body = llm_params.payload(mdl, msgs, stream=False, num_predict=1200)
        if tools:
            body["tools"] = tools
        # 本地 Basalt 直连 8090/v1/chat/completions，不再经 11435 翻译
        _u = api_base.chat_target(mdl)[0]
        return _dfy_llm.chat_once(_u, body, timeout=180,
                                  opener=_LOCAL_OPENER)

    def ask(name, args):
        # 审批闸门：同一套规则；需要授权时推到界面弹窗并等用户点。
        return _tool_gate_ask(name, args, auto=auto, allowed=allowed, source="agent")

    try:
        names = set(tool_names or ())
        schemas = [t for t in tool_schemas()
                   if not names or (t.get("function") or {}).get("name") in names]
        msgs_in = [dict(m) for m in messages] if nested else _with_stage4_context(_with_pet_bridge(_with_skill_cards(
            [dict(m) for m in messages])))
        r = _dfy_agent.run(msgs_in, chat,
                           tools=schemas, impls=_agent_impls(),
                           max_steps=int(max_steps or 4), cancel=ev, ask=ask,
                           budget=_agent_budget(),
                           run_kind=("subagent" if nested else "agent"), model=mdl)
        return {"ok": True, "answer": r["answer"], "steps": r["steps"],
                "stopped": r["stopped"], "messages": r["messages"],
                "error": r.get("error") or "", "run_id": r.get("run_id") or ""}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}



def agent_send(messages, model=None, max_steps=4, auto=False, allow=None, opts=None):
    with _scene_of(messages, opts=opts):
        return _agent_send_impl(messages, model=model, max_steps=max_steps, auto=auto,
                                allow=allow, opts=opts)


def _agent_send_impl(messages, model=None, max_steps=4, auto=False, allow=None, opts=None):
    """流式版 agent：边生成边把字推给界面，工具照样在 Python 侧执行。

    界面只要挂一个 window.__dfyOnAgent(kind, data) 就能收到全部事件：
        delta  {text}                      正文增量
        run    {name,args}                 开始调工具
        result {name,ok,ms,content}        工具返回
        deny   {name,args}                 被拒
        meta   {prompt_eval_count,...}     这一轮的 token 用量（给上下文面板）
        done   {answer,steps,stopped}      收尾

    opts: 前端把温度 / num_predict / num_ctx / think 传进来，保持和界面里的
          设置一致（不传就用 llm_params 的默认值）。
    """
    if not (_dfy_agent and _dfy_tools):
        return {"ok": False, "error": "agent 模块未加载"}
    if not isinstance(messages, list) or not messages:
        return {"ok": False, "error": "messages 为空"}
    _AGENT_CANCEL.clear()
    try:
        _deny_all_tool_asks("new_turn")
    except Exception:
        pass
    _policy_round_start()
    _SKILL_ROUND["open"] = ""      # 每轮重置：上一轮开过技能不该挡住这一轮
    _SKILL_ROUND["ran"] = False
    # L0 直派（流式口）：界面走的是 agent_send，闸门必须两个入口都挂
    _ar = _skill_autoroute(messages)
    if _ar:
        _out = _skill_autoroute_answer(_ar, messages)
        if _out:
            _agent_push("delta", {"text": _out["answer"]})
            _agent_push("done", {"answer": _out["answer"], "steps": [],
                                 "stopped": False, "messages": _out["messages"],
                                 "autoroute": _out.get("autoroute")})
            return _out
    mdl = model or load_setting("model") or "qwen3:8b"
    mdl = api_base.normalize_model(mdl) or mdl
    allowed = set(allow or [])
    o = dict(opts or {}) if isinstance(opts, dict) else {}
    # 阶段 3：对话 id 从 opts 取出来（不传给模型）；写进统一运行时记录 meta.conversation_id
    _cid = str(o.pop("chat_id", "") or o.pop("conversation_id", "") or o.pop("chatId", "") or "")[:120]
    _np = int(o.pop("num_predict", 1200) or 1200)
    _temp = o.pop("temperature", None)
    _think = o.pop("think", None)
    _extra = {k: v for k, v in o.items() if k in ("num_ctx", "top_p", "repeat_penalty")}
    # 阶段 3：流式用量由 _meta 收进来，run_stream 每次请求后 drain 写入 dfy_runtime
    _agent_usage = []

    def chat_stream(msgs, tools, on_delta):
        body = llm_params.payload(mdl, msgs, stream=True, num_predict=_np,
                                  temperature=_temp, think=_think,
                                  extra_options=_extra or None)
        if tools:
            body["tools"] = tools
        t0 = time.time()

        def _meta(m):
            m["ms"] = int((time.time() - t0) * 1000)
            try:
                _agent_usage.append(dict(m))
            except Exception:
                pass
            _agent_push("meta", m)

        # HTTP 与协议解析都在 dfy_llm 里；这里只管参数和事件推送。
        # 本地 Basalt → 8090/v1/chat/completions（OpenAI 线，直连）；
        # 云端或 Ollama 模型 → 仍走 /api/chat。
        _u = api_base.chat_target(mdl)[0]
        try:
            return _dfy_llm.chat_stream(_u, body, timeout=300,
                                        opener=_LOCAL_OPENER, on_delta=on_delta,
                                        on_meta=_meta)
        except Exception as _e:
            # 排障用：把目标地址、模型名和上游响应体记一行，只记不拦
            try:
                _rb = ""
                if hasattr(_e, "read"):
                    try:
                        _rb = _e.read().decode("utf-8", "replace")[:800]
                    except Exception:
                        _rb = ""
                _log = os.path.join(os.environ.get("DFY_CACHE_DIR") or ".", "_agent_err.log")
                with open(_log, "a", encoding="utf-8") as _f:
                    _f.write("%s url=%s model=%r opts=%r msgs=%d err=%s: %s body=%s\n" % (
                        time.strftime("%H:%M:%S"), _u, body.get("model"), body.get("options"),
                        len(msgs), type(_e).__name__, _e, _rb))
            except Exception:
                pass
            raise

    def on_event(kind, kw):
        if kind == "delta":
            _agent_push("delta", {"text": kw.get("text", "")})
        elif kind in ("run", "result", "deny", "skip", "budget"):
            _agent_push(kind, kw)

    def ask(name, args):
        # 审批闸门：同一套规则；需要授权时推到界面弹窗并等用户点。
        return _tool_gate_ask(name, args, auto=auto, allowed=allowed, source="agent")

    try:
        r = _dfy_agent.run_stream(_with_stage4_context(_with_pet_bridge(_with_skill_cards([dict(m) for m in messages]))), chat_stream,
                                  tools=tool_schemas(), impls=_agent_impls(),
                                  max_steps=int(max_steps or 4),
                                  on_event=on_event, cancel=_AGENT_CANCEL, ask=ask,
                                  budget=_agent_budget(),
                                  run_kind="chat", model=mdl, conversation_id=_cid,
                                  usage_sink=_agent_usage)
        out = {"ok": True, "answer": r["answer"], "steps": r["steps"],
               "stopped": r["stopped"], "run_id": r.get("run_id") or ""}
        # 完整 messages（含 role:"tool" 与 tool_call_id）一起回给界面。
        # 走 public_messages 复制裁剪：既保住结构，又不让一条大工具输出把整轮响应拖慢。
        try:
            _pm = _dfy_agent.public_messages(r.get("messages") or [])
        except Exception:
            _pm = []
        out["messages"] = _pm
        # 模型中途挂掉：run_stream 不再往上抛（前面的字留在 answer 里），
        # 这里要把「失败」明确告诉界面，否则界面上只剩一句没说完的话。
        if r.get("stopped") == "llm_error":
            out["ok"] = False
            out["error"] = r.get("error") or "模型调用失败"
            _agent_push("error", {"error": out["error"], "answer": r["answer"],
                                  "partial": True})
            return out
        _agent_push("done", {"answer": r["answer"], "steps": r["steps"],
                             "stopped": r["stopped"], "messages": _pm})
        return out
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
        _agent_push("error", {"error": err})
        return {"ok": False, "error": err}


