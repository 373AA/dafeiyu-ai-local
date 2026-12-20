# -*- coding: utf-8 -*-
"""大肥鱼 agent 循环 —— 把“模型要工具 → 执行 → 回填 → 再问”这段逻辑搬到后端。

为什么搬
--------
现在这段循环跑在前端 JS（web/src/modules/tools.ts 的 pump）。它的毛病是：
任何一次渲染异常、页面刷新、WebView2 重载，循环就断在半路，界面留下一个
“工具跑着”的僵尸气泡；而且工具是否可用取决于页面有没有加载对脚本。
放后端后，前端只负责把事件画出来，断了也只是少几条界面更新。

用法（不绑定任何传输层）
------------------------
    from dfy_agent import run
    def chat(messages, tools):        # 你自己实现：POST 到 11435 /api/chat
        return {"role": "assistant", "content": "...", "tool_calls": [...]}
    r = run(messages, chat, impls=..., ask=lambda name, args: True)
    print(r["answer"])

约定
----
* chat 收到的 messages 是 ollama 风格；返回的 message 也按 ollama 风格解析，
  但 OpenAI 风格的 tool_calls（arguments 是 JSON 字符串、带 id）同样能吃。
* ask(name, args) -> bool：仅当 dfy_tools.needs_ask(name) 为真时调用；
  不给 ask 就等于“一律拒绝”，避免无人值守时偷偷跑代码。
"""
import json
import os
import threading
import time

import dfy_tools as T

try:
    import dfy_context as _CTX
except Exception:          # 上下文治理（校验/老化/产物库）是旁路：没装或坏了都照旧跑
    _CTX = None

try:
    import dfy_loopguard as _LG
except Exception:          # 循环守卫是旁路：没装或坏了都照旧跑（seen 去重仍在）
    _LG = None

try:
    import dfy_runtime as _RT
except Exception:          # 阶段 3：统一运行时记录是旁路；关掉/坏了/写不进去都不能影响主流程
    _RT = None

_LOOP_STOP_ANSWER = "（检测到工具调用重复陷入循环，已自动停止这一轮。可以换个说法或缩小范围再试。）"


def _rt_event(rid, kind, _flush=True, **kw):
    if not (rid and _RT is not None):
        return None
    try:
        return _RT.event(rid, kind, _flush=_flush, **kw)
    except Exception:
        return None


def _rt_title(messages, title=""):
    t = str(title or "").strip()
    if t:
        return t[:200]
    try:
        for m in reversed(list(messages or [])):
            if isinstance(m, dict) and str(m.get("role") or "") == "user":
                c = m.get("content")
                if isinstance(c, list):
                    c = "".join(str((p or {}).get("text") or "") for p in c if isinstance(p, dict))
                s = str(c or "").strip().replace("\n", " ")
                if s:
                    return s[:80]
    except Exception:
        pass
    return ""


def _rt_start(kind, title, model, conversation_id, parent_id, runtime_meta, messages=None,
              max_steps=4):
    if _RT is None:
        return ""
    try:
        return _RT.new_run(kind=kind or "agent", title=_rt_title(messages, title),
                           model=model or "", conversation_id=conversation_id or "",
                           parent_id=parent_id or "", meta=runtime_meta or {},
                           prefix="A")
    except Exception:
        return ""


def _rt_pick_tokens(src):
    """从一个 usage / meta 字典里取 prompt/completion token。"""
    p = c = t = 0
    if not isinstance(src, dict):
        return p, c, t
    usage = src.get("usage") if isinstance(src.get("usage"), dict) else src
    for k in ("prompt_tokens", "prompt_eval_count", "input_tokens", "prompt"):
        try:
            if usage.get(k) is not None:
                p = max(p, int(usage.get(k) or 0))
        except Exception:
            pass
    for k in ("completion_tokens", "eval_count", "output_tokens", "completion"):
        try:
            if usage.get(k) is not None:
                c = max(c, int(usage.get(k) or 0))
        except Exception:
            pass
    for k in ("total_tokens", "total"):
        try:
            if usage.get(k) is not None:
                t = max(t, int(usage.get(k) or 0))
        except Exception:
            pass
    if t and not (p or c):
        p = t
    return p, c, t


def _rt_record_reply_tokens(rid, raw, usage_sink=None):
    if not rid or _RT is None:
        return None
    p = c = t = 0
    used_sink = False
    if usage_sink is not None:
        try:
            while usage_sink:
                item = usage_sink.pop(0) if isinstance(usage_sink, list) else usage_sink.pop()
                x, y, z = _rt_pick_tokens(item)
                if x or y or z:
                    p += x
                    c += y
                    t += z or (x + y)
                    used_sink = True
        except Exception:
            pass
    if not used_sink:
        x, y, z = _rt_pick_tokens(raw)
        if x or y or z:
            p, c, t = x, y, z or (x + y)
    if not (p or c or t):
        return None
    try:
        return _RT.record_tokens(rid, prompt=p, completion=c, total=t or (p + c))
    except Exception:
        return None


def _rt_checkpoint(rid, msgs, step=None):
    if not (rid and _RT is not None):
        return ""
    try:
        return _RT.save_checkpoint(rid, msgs, step=step)
    except Exception:
        return ""


def _rt_finish(rid, status, error="", answer="", steps=None):
    if not (rid and _RT is not None):
        return None
    try:
        return _RT.finish(rid, status=status or "unknown", error=error or "",
                          answer=answer or "", steps=steps)
    except Exception:
        return None


def legacy_loop_enabled():
    """阶段 2c：旧工作台循环（agent_decide/_wb_chat_stream + 前端 chatOnce/__dfyPump）开关。

    默认关闭：普通聊天与任务统一走 dfy_agent.run_stream（后端流式循环）。
    设 DFY_LEGACY_LOOP=1 可临时切回旧路径，观察一周无回归后再删旧代码。
    """
    return str(os.environ.get("DFY_LEGACY_LOOP") or "").strip().lower() in ("1", "true", "yes", "on")


def _loop_answer(msgs):
    """循环熔断后的收尾正文：优先沿用已有 assistant 文本，否则给一句兜底说明。"""
    for m in reversed(msgs or []):
        if isinstance(m, dict) and m.get("role") == "assistant":
            t = str(m.get("content") or "").strip()
            if t:
                return t
    return _LOOP_STOP_ANSWER


def _prep(msgs):
    """发给模型前的一份老化副本：最近 N 条工具结果原文保留，更早的超长结果头尾压缩。
    原 msgs（回传界面要用的完整历史）不动。"""
    if _CTX is None:
        return msgs
    try:
        return _CTX.prepare_messages(msgs)
    except Exception:
        return msgs


def _check_args(name, args):
    """对照工具参数定义校验一次调用。返回 (ok, 规整后的 args, [错误说明])。"""
    if _CTX is None:
        return True, args, []
    try:
        return _CTX.validate_args(name, args)
    except Exception:
        return True, args, []


class RepeatStop(Exception):
    """类脑四期 P0：流式回调里检测到连续复读（同一段 ×3）时抛出，携带截断后的已产出文本。"""
    def __init__(self, partial=""):
        super().__init__("repeat_stop")
        self.partial = partial or ""
        self.err_name = "RepeatStop"
        self.err_text = "检测到重复复读，已早停"


def _repeat_check(text, tail_only=False):
    """安全调用 dfy_repeat；异常一律当作没复读。"""
    try:
        import dfy_repeat as _RP
        return _RP.check_repeat(text, times=3, max_period=24, tail_only=tail_only)
    except Exception:
        return {"repeat": False, "start": -1, "period": 0, "trimmed": str(text or "")}


def _parse_calls(msg):
    """把 message.tool_calls 统一成 [{"name":str,"args":dict,"id":str}]。"""
    out = []
    for c in (msg.get("tool_calls") or []):
        if not isinstance(c, dict):
            continue
        fn = c.get("function") if isinstance(c.get("function"), dict) else c
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        raw = fn.get("arguments", fn.get("args", {}))
        if isinstance(raw, str):
            try:
                raw = json.loads(raw) if raw.strip() else {}
            except Exception:
                raw = {"_raw": raw}
        if not isinstance(raw, dict):
            raw = {}
        out.append({"name": name, "args": raw, "id": str(c.get("id") or "")})
    return out


def _tool_msg(name, content, call_id="", args=None):
    """生成一条工具结果消息。

    args 只给界面看（「对话摘要」里的后台任务要显示到底跑了什么命令），
    所以在 public_messages 的白名单里单独放行，模型侧不会因为多了这个字段而错乱。
    """
    m = {"role": "tool", "tool_name": name, "content": content}
    if call_id:
        m["tool_call_id"] = call_id
    if args:
        m["tool_args"] = args
    return m


def _image_msg(name, b64):
    """工具顺带回的图，折成一条 user 多模态消息接在工具结果后面。

    为什么不塞进 role:"tool"：Ollama / Basalt 的 images 只认 user 消息，
    挂在工具消息上会被直接忽略——模型就会说「我只看得到路径」。
    """
    return {"role": "user",
            "content": "（上面 %s 的结果里带了一张图，就附在这一条里。"
                       "直接看这张图回答，不要说你看不到画面。）" % name,
            "images": [b64]}


# 回传给界面用的消息裁剪：一条工具输出动辄上万字，原样塞进 JSON 会拖慢整轮响应。
# 只保留「复现这一轮要用到的字段」，content 超长就截断并留标记，别悄悄丢结构。
PUBLIC_KEEP = ("role", "content", "tool_name", "tool_call_id", "tool_calls", "name", "tool_args")


def public_messages(msgs, cap=20000):
    """把内部 messages 复制一份「可安全回传」的版本。

    * 每条只留 PUBLIC_KEEP 里的键，其它内部字段不带出去
    * content 超过 cap 就截断，末尾加「…（已截断 N 字）」
    * 返回新的 list/dict，调用方原 messages 一个字节都不会被动
    """
    out = []
    for m in (msgs or []):
        if not isinstance(m, dict):
            continue
        row = {}
        for k in PUBLIC_KEEP:
            if k in m:
                row[k] = m[k]
        c = row.get("content")
        if isinstance(c, str) and len(c) > cap:
            row["content"] = c[:cap] + "…（已截断 %d 字）" % (len(c) - cap)
            row["truncated"] = len(c) - cap
        # 回填的图（base64 动辄几百 KB）不往界面传：换成一句占位，
        # 否则一整轮响应光图片就能上兆。模型侧的原消息不受影响。
        if m.get("images"):
            row["content"] = "[已回填截图] " + str(row.get("content") or "")
            row["has_image"] = True
        out.append(row)
    return out


# ---------------------------------------------------------------- 同一轮多个工具调用
# 只读调用（read 级、非高危、已过校验/审批/去重）同一轮 ≥2 个时并发执行：
# 模型一次要「查资料库 + 查记忆 + 搜网页」时，耗时从三者相加变成取最大值。
# 写/执行类工具、或混合批次仍按原顺序串行——有副作用的动作必须按模型给的顺序发生。
# 开关与上限在 dfy_context 配置：data\context.json 的 parallel_read / parallel_max，
# 环境变量 DFY_CTX_PARALLEL=0 关闭；任何异常都退回串行。

def _parallel_workers(planned):
    """这批 planned 能并发吗？能就返回并发上限（>=2），不能返回 0。"""
    if len(planned) < 2:
        return 0
    try:
        import dfy_context as _C
        c = _C.cfg()
    except Exception:
        return 0
    if not c.get("parallel_read", True):
        return 0
    for it in planned:
        try:
            risk = T.analyze(it["c"]["name"], it["c"]["args"])
        except Exception:
            return 0
        if risk.get("level") != "read" or risk.get("dangerous"):
            return 0
    try:
        n = int(c.get("parallel_max", 4) or 4)
    except Exception:
        n = 4
    return max(2, min(8, n))


def _exec_one(c, rule, why, impls, cancel, emit=None):
    """跑一个已通过前置检查的调用，返回 T.execute 的结果（不抛）。"""
    if emit is not None:
        emit("run", name=c["name"], args=c["args"], rule=rule, why=why)
    try:
        return T.execute(c["name"], c["args"], impls=impls, cancel=cancel)
    except Exception as e:                      # execute 自己不抛，这里只兜底
        return {"ok": False, "content": "", "ms": 0, "error": "%s: %s" % (type(e).__name__, e)}


def _settle_one(it, r, msgs, steps, emit, result_cap):
    """把一个调用的结果写成 tool 消息 + steps + result 事件。"""
    c = it["c"]
    body = r["content"] if r.get("ok") else (
        "[工具出错] " + (str(r.get("content") or "").strip() or r.get("error") or "未知错误"))
    msgs.append(_tool_msg(c["name"], body or "（无输出）", c["id"], args=c["args"]))
    if r.get("image"):
        msgs.append(_image_msg(c["name"], r["image"]))
        emit("image", name=c["name"])
    steps.append({"name": c["name"], "args": c["args"], "ok": r["ok"],
                  "content": body, "ms": r["ms"], "ask": "auto", "rule": it["rule"]})
    emit("result", name=c["name"], ok=r["ok"], ms=r["ms"], content=(body or "")[:result_cap])


def _run_call_batch(calls, *, msgs, steps, emit, ask, cancel, impls, seen,
                    budget=0.0, t0=None, st=None, result_cap=2000, guard=None):
    """处理一次 assistant 回复里的全部 tool_calls。返回 "" / "cancelled" / "loop_stop"。

    循环守卫（dfy_loopguard，可选）：在 seen 去重之前按 (name, args) 指纹计数；
    窗口内第 3 次 emit("loop_warn") 并继续原有流程，第 5 次追加说明、
    emit("loop_stop") 并返回 "loop_stop" 熔断本轮。

    先把每个调用过一遍确定性前置检查（去重 / 参数校验 / 审批），产生 entries（保持调用顺序，
    跳过的项把自己的 tool 消息与 step 一起先存着）；再按顺序落账：
      全是只读且 ≥2 个 → 并发（块内同时开跑、按原顺序收结果），耗时取最大值；
      写/执行类或混合批次 → 照旧顺序串行，每个调用执行前现查一次时间预算。
    tool 消息顺序 = 模型给的调用顺序，tool_call_id 一一对应；任何异常退回串行。
    """
    st = st if st is not None else {}
    if t0 is None:
        t0 = time.monotonic()
    entries = []

    def _skip_entry(msg, step):
        entries.append({"skip": True, "msgs": [msg], "step": step})

    for c in calls:
        if cancel.is_set():
            return "cancelled"
        # 循环守卫：在 seen 之前计数，否则重复调用被 seen 跳过后守卫永远看不到
        if guard is not None:
            try:
                _lg = guard.check(c["name"], c["args"])
            except Exception:
                _lg = None
            _act = str((_lg or {}).get("action") or "allow")
            if _act == "warn":
                _lc = int(_lg.get("count") or 0)
                T.record_event(c["name"], c["args"], False, "agent", "loop_warn",
                               extra={"count": _lc, "warn_after": _lg.get("warn_after")})
                emit("loop_warn", name=c["name"], args=c["args"], count=_lc,
                     threshold=_lg.get("warn_after"))
            elif _act == "stop":
                _lc = int(_lg.get("count") or 0)
                T.record_event(c["name"], c["args"], False, "agent", "loop_stop",
                               extra={"count": _lc, "stop_after": _lg.get("stop_after")})
                msgs.append(_tool_msg(c["name"],
                                      "（同一调用已重复 %d 次，判定为循环，已停止这一轮工具调用。"
                                      "请换个思路，或直接回答用户。）" % _lc,
                                      c["id"], args=c["args"]))
                steps.append({"name": c["name"], "args": c["args"], "ok": False,
                              "content": "循环守卫熔断：同一调用重复 %d 次" % _lc,
                              "ms": 0, "ask": "loop_stop", "rule": "loopguard"})
                emit("loop_stop", name=c["name"], args=c["args"], count=_lc,
                     threshold=_lg.get("stop_after"))
                return "loop_stop"
        key = c["name"] + "|" + json.dumps(c["args"], ensure_ascii=False, sort_keys=True)
        if key in seen:
            # 跳过也要落审计：日志里只有跑成的那些，看起来才像模型从没试过危险动作
            T.record_event(c["name"], c["args"], False, "agent", "repeat")
            _skip_entry(_tool_msg(c["name"],
                                  "（这一步和上一步参数完全一样，已跳过。换个思路，或直接回答用户。）",
                                  c["id"], args=c["args"]),
                        {"name": c["name"], "args": c["args"], "ok": False,
                         "content": "重复调用，已跳过", "ms": 0, "ask": "repeat"})
            emit("skip", name=c["name"], args=c["args"])
            continue
        seen.add(key)

        # 参数校验（dfy_context.validate_args）：缺必填 / 类型不对 / 枚举不合法就不执行，
        # 把可读的错误回填给模型让它改，而不是把错参数塞进工具实现里炸一条看不懂的异常。
        _ok_a, _clean_a, _err_a = _check_args(c["name"], c["args"])
        if not _ok_a:
            _why_a = "；".join(str(x) for x in _err_a) or "参数不符合工具定义"
            T.record_event(c["name"], c["args"], False, "agent", "invalid_args")
            _skip_entry(_tool_msg(c["name"],
                                  "（参数校验没通过，这一步没有执行：%s。请对照该工具的参数定义改好后再调一次。）" % _why_a,
                                  c["id"], args=c["args"]),
                        {"name": c["name"], "args": c["args"], "ok": False,
                         "content": "参数校验失败：" + _why_a, "ms": 0, "ask": "invalid"})
            emit("invalid", name=c["name"], args=c["args"], errors=list(_err_a))
            continue
        if _clean_a != c["args"]:
            c["args"] = _clean_a

        allowed = True
        rule = ""
        why = ""
        if T.needs_ask(c["name"], c["args"]):
            dec = ask(c["name"], c["args"]) if ask else {"allowed": False}
            if isinstance(dec, dict):
                allowed = bool(dec.get("allowed"))
                rule = str(dec.get("rule") or "")
                why = str(dec.get("detail") or "")
            else:                       # 老调用方只回布尔，别硬拆
                allowed = bool(dec)
                rule = "granted" if allowed else "denied"
            emit("ask", name=c["name"], args=c["args"], allowed=allowed,
                 rule=rule, why=why)
            if not allowed:
                # 拒绝也要说清按哪条判的：以后问「这步为什么没拦」有据可查
                T.record_event(c["name"], c["args"], False, "agent", "denied",
                               extra={"rule": rule, "why": why})
                _skip_entry(_tool_msg(c["name"],
                                      "用户拒绝了这次操作，没有执行。换个办法，或者先问清楚再动手。",
                                      c["id"], args=c["args"]),
                            {"name": c["name"], "args": c["args"], "ok": False,
                             "content": "用户拒绝", "ms": 0, "ask": "deny", "rule": rule})
                emit("deny", name=c["name"], args=c["args"], rule=rule, why=why)
                continue

        if not rule:
            # 不用问的那条路（只读 / 策略 auto / trusted / 未注册）也把依据算出来：
            # 否则卡片上只有「12 字」，事后看着像「凭什么就让它跑了」
            try:
                _d0 = T.decide(c["name"], args=c["args"])
                rule = str(_d0.get("rule") or "")
                why = str(_d0.get("detail") or "")
            except Exception:
                pass
        entries.append({"skip": False, "c": c, "rule": rule, "why": why})

    def _budget_trip():
        if budget and not st.get("budget_hit") and (time.monotonic() - t0) > budget:
            st["budget_hit"] = True
            emit("budget", used_ms=int((time.monotonic() - t0) * 1000), budget=budget)
        return bool(st.get("budget_hit"))

    def _budget_skip(c):
        # 超预算后别再往外发请求：回填一条说明，让模型拿已有结果收尾
        T.record_event(c["name"], c["args"], False, "agent", "budget")
        msgs.append(_tool_msg(c["name"],
                              "（本轮工具时间预算已用完，这一步没有执行。"
                              "请直接基于已经拿到的结果回答用户，不要再调工具。）",
                              c["id"], args=c["args"]))
        steps.append({"name": c["name"], "args": c["args"], "ok": False,
                      "content": "工具时间预算用完，未执行", "ms": 0, "ask": "budget"})
        emit("skip", name=c["name"], args=c["args"], reason="budget")

    runnable = [e for e in entries if not e["skip"]]
    workers = _parallel_workers(runnable) if runnable else 0
    if not runnable:
        workers = 0

    i = 0
    n = len(entries)
    while i < n:
        e = entries[i]
        if e["skip"]:
            msgs.extend(e["msgs"])
            steps.append(e["step"])
            i += 1
            continue
        if not workers:
            i += 1
            if _budget_trip():
                _budget_skip(e["c"])
                continue
            r = _exec_one(e["c"], e["rule"], e["why"], impls, cancel, emit)
            _settle_one(e, r, msgs, steps, emit, result_cap)
            continue
        # 连续的一段只读调用攒成一块（不超过并发上限）
        chunk = []
        while i < n and not entries[i]["skip"] and len(chunk) < workers:
            chunk.append(entries[i])
            i += 1
        if len(chunk) == 1:
            it = chunk[0]
            if _budget_trip():
                _budget_skip(it["c"])
                continue
            r = _exec_one(it["c"], it["rule"], it["why"], impls, cancel, emit)
            _settle_one(it, r, msgs, steps, emit, result_cap)
            continue
        if _budget_trip():
            for it in chunk:
                _budget_skip(it["c"])
            continue
        rs = [None] * len(chunk)
        for it in chunk:
            emit("run", name=it["c"]["name"], args=it["c"]["args"], rule=it["rule"], why=it["why"])
        ths = []
        for idx, it in enumerate(chunk):
            def _work(_i=idx, _it=it):
                rs[_i] = _exec_one(_it["c"], _it["rule"], _it["why"], impls, cancel, emit=None)
            th = threading.Thread(target=_work, daemon=True, name="dfy-read-%d" % idx)
            th.start()
            ths.append(th)
        for idx, it in enumerate(chunk):
            tmo = 0.0
            try:
                tmo = float((T.by_name(it["c"]["name"]) or {}).get("timeout") or 0)
            except Exception:
                tmo = 0.0
            cap = (tmo or 120.0) + 5.0
            ths[idx].join(cap)
            if rs[idx] is None:
                rs[idx] = {"ok": False, "ms": int(cap * 1000), "error": "timeout(join>%ss)" % cap,
                           "content": "（%s 超过 %s 秒没返回，已放弃等待）" % (it["c"]["name"], cap)}
        for idx, it in enumerate(chunk):
            _settle_one(it, rs[idx], msgs, steps, emit, result_cap)
    return ""



def run_stream(messages, chat_stream, tools=None, impls=None, max_steps=4,
               on_event=None, cancel=None, ask=None, budget=0,
               run_kind="agent", run_title="", model="", conversation_id="",
               parent_id="", runtime_meta=None, usage_sink=None):
    """带流式的版本：每轮边收边把字吐给 on_event("delta")，工具照旧后端执行。

    chat_stream(msgs, tools, on_delta) -> 最终 message dict
        调用方在 on_delta(text) 里把增量交出去（界面上就是打字机效果）。

    budget: 本轮「工具阶段」的总时长上限（秒），0 = 不限。
        max_steps 只管步数：4 步 × 单个工具 20 秒 = 80 秒，赶上联网+截图能拖到两三分钟，
        用户那边只看到一个转不停的圈。超预算后不再执行新工具，回填一句「预算用完」，
        让模型拿已有结果收尾，而不是直接把这一轮掐断（掐断等于屏幕上什么都没有）。
    """
    msgs = [dict(m) for m in messages]
    tool_schemas = tools if tools is not None else T.schemas()
    cancel = cancel or threading.Event()
    steps = []
    seen = set()
    guard = None
    if _LG is not None:
        try:
            guard = _LG.new_guard()
        except Exception:
            guard = None
    stopped = ""
    budget = float(budget or 0)
    t0 = time.monotonic()
    budget_hit = False
    rt = {"id": "", "tried": False}

    def ensure_rt():
        # 延迟到「确认没被取消」的第一轮再建运行记录：给取消/暂停让路，不增加启动延迟
        if not rt["tried"]:
            rt["tried"] = True
            rt["id"] = _rt_start(run_kind, run_title, model, conversation_id, parent_id,
                                 runtime_meta, messages, max_steps) or ""
        return rt["id"]

    def emit(kind, **kw):
        if kind != "delta":
            _rt_event(rt["id"], kind, _flush=False, **kw)
        if on_event:
            try:
                on_event(kind, kw)
            except Exception:
                pass

    # LLM 挂了不能把「已经吐出去的字」一起带走：用户屏幕上已经有半句话，
    # 这时候抛异常上去，界面只拿到一个 error，前面那段就凭空消失了。
    #
    # 从第八十五块起「半句话」由传输层负责（StreamBroken.partial），这里只留一份
    # 兜底：调用方给的自定义 chat_stream 可能不抛 StreamBroken，那就用 on_delta 攒的。
    # 注意 acc 每轮要清空——多步工具循环里，第二轮挂掉时它不能还揣着第一轮的字。
    acc = []
    repeat_trimmed = False

    def push_delta(t):
        acc.append(t)
        emit("delta", text=t)
        # 类脑四期 P0：边收边查尾部复读（同一段 n-gram 连续 ×3），命中即抛 RepeatStop 早停省 token
        full = "".join(acc)
        if len(full) >= 12:
            tail = full[-800:]
            r = _repeat_check(tail, tail_only=True)
            if r.get("repeat"):
                cut = len(full) - len(tail) + r["start"]
                raise RepeatStop(full[:max(0, cut)])

    llm_error = ""
    carried_text = ""
    for i in range(max_steps + 1):
        if cancel.is_set():
            stopped = "cancelled"
            break
        ensure_rt()
        # 预算到了：这一轮之后不再动工具，但允许模型拿已有结果把话说完
        if budget and not budget_hit and (time.monotonic() - t0) > budget:
            budget_hit = True
            emit("budget", used_ms=int((time.monotonic() - t0) * 1000), budget=budget)
        acc.clear()
        _rt_event(rt["id"], "request", _flush=False, step=i, messages=len(msgs))
        try:
            raw = chat_stream(_prep(msgs), tool_schemas, push_delta)
            _rt_record_reply_tokens(rt["id"], raw, usage_sink)
        except RepeatStop as e:                 # 类脑四期 P0：复读早停，保留截断后的半句
            carried_text = e.partial or "".join(acc)
            repeat_trimmed = True
            stopped = "repeat_stop"
            emit("repeat_stop", chars=len(carried_text))
            break
        except Exception as e:                  # 云代理 502 / 超时 / 连接被拒
            # 传输层给的 partial 更权威：它是在解析循环里攒的，
            # on_delta 那一路可能因界面没就绪而少几段。
            part = getattr(e, "partial", None)
            name = getattr(e, "err_name", type(e).__name__)
            text = getattr(e, "err_text", str(e))
            llm_error = ("%s: %s" % (name, text)).strip(": ").strip()
            emit("error", error=llm_error)
            stopped = "llm_error"
            carried_text = part if isinstance(part, str) and part else "".join(acc)
            break
        # None 和 {} 要分开：None 是「它没回话」，{} 是「回了个空」。
        # 原来的 `or {}` 把两者抹平，None 会被当成正常结束。
        if raw is None:
            stopped = "bad_reply"
            break
        reply = raw
        if not isinstance(reply, dict):
            stopped = "bad_reply"
            break
        reply.setdefault("role", "assistant")
        # 兜底：若传输层把 RepeatStop 吞掉正常返回，也在最终文本上截断复读尾巴
        _rc = _repeat_check(str(reply.get("content") or ""))
        if _rc.get("repeat"):
            reply["content"] = _rc["trimmed"]
            repeat_trimmed = True
            emit("repeat_stop", chars=len(_rc["trimmed"]))
        msgs.append(reply)
        if cancel.is_set():                 # 用户在等模型时按了停止：这段回复也算数
            stopped = "cancelled"
            break
        calls = _parse_calls(reply)
        _rt_event(rt["id"], "step", _flush=False, step=i, chars=len(str(reply.get("content") or "")),
                  tool_calls=len(calls))
        if not calls:
            stopped = "done"
            break
        if i >= max_steps:
            stopped = "max_steps"
            break

        _st = {"budget_hit": budget_hit}
        _canc = _run_call_batch(calls, msgs=msgs, steps=steps, emit=emit, ask=ask, cancel=cancel,
                                impls=impls, seen=seen, budget=budget, t0=t0, st=_st,
                                result_cap=2000, guard=guard)
        _rt_checkpoint(rt["id"], msgs, step=i)
        budget_hit = _st["budget_hit"]
        if _canc == "loop_stop":
            stopped = "loop_stop"
            break
        if _canc == "cancelled":
            stopped = "cancelled"
        if stopped == "cancelled":
            break

    answer = ""
    if stopped == "llm_error":
        # 「半句话」优先取传输层给的 partial，再退 on_delta 攒的那份。
        answer = carried_text.strip() or "".join(acc).strip()
    elif stopped == "repeat_stop":
        answer = carried_text.strip()
    elif stopped == "loop_stop":
        answer = _loop_answer(msgs)
    elif msgs and msgs[-1].get("role") == "assistant":
        answer = str(msgs[-1].get("content") or "")
    if not rt["tried"]:
        ensure_rt()
    _rt_checkpoint(rt["id"], msgs)
    _rt_finish(rt["id"], stopped or "unknown", error=llm_error, answer=answer, steps=steps)
    return {"answer": answer, "messages": msgs, "steps": steps,
            "stopped": stopped or "unknown", "error": llm_error,
            "budget_hit": budget_hit, "repeat_trimmed": repeat_trimmed,
            "run_id": rt["id"]}


def run(messages, chat, tools=None, impls=None, max_steps=4,
        on_event=None, cancel=None, ask=None, budget=0,
        run_kind="agent", run_title="", model="", conversation_id="",
        parent_id="", runtime_meta=None):
    """跑一轮完整对话（可能包含多次工具调用）。

    budget 同 run_stream：工具阶段总时长上限（秒），0 = 不限。

    返回：
        {"answer": 最终文本, "messages": 含工具回填的完整消息列表,
         "steps": [{name,args,ok,content,ms,ask}], "stopped": 原因}
    """
    msgs = [dict(m) for m in messages]
    tool_schemas = tools if tools is not None else T.schemas()
    cancel = cancel or threading.Event()
    steps = []
    seen = set()
    guard = None
    if _LG is not None:
        try:
            guard = _LG.new_guard()
        except Exception:
            guard = None
    stopped = ""
    llm_error = ""
    budget = float(budget or 0)
    t0 = time.monotonic()
    budget_hit = False
    retried = False
    repeat_trimmed = False
    rt = {"id": "", "tried": False}

    def ensure_rt():
        if not rt["tried"]:
            rt["tried"] = True
            rt["id"] = _rt_start(run_kind, run_title, model, conversation_id, parent_id,
                                 runtime_meta, messages, max_steps) or ""
        return rt["id"]

    def emit(kind, **kw):
        if kind != "delta":
            _rt_event(rt["id"], kind, _flush=False, **kw)
        if on_event:
            try:
                on_event(kind, kw)
            except Exception:
                pass

    for i in range(max_steps + 1):
        if cancel.is_set():
            stopped = "cancelled"
            break
        ensure_rt()
        # 预算到了：这一轮之后不再动工具，但允许模型拿已有结果把话说完
        if budget and not budget_hit and (time.monotonic() - t0) > budget:
            budget_hit = True
            emit("budget", used_ms=int((time.monotonic() - t0) * 1000), budget=budget)
        emit("request", step=i, messages=len(msgs))
        try:
            raw = chat(_prep(msgs), tool_schemas)
            _rt_record_reply_tokens(rt["id"], raw)
        except Exception as e:
            # 非流式没有 partial，但调用方给的 chat 也可能抛 StreamBroken——
            # 同样按「错误名 + 原文」拼，别把类名换掉。
            name = getattr(e, "err_name", type(e).__name__)
            text = getattr(e, "err_text", str(e))
            llm_error = ("%s: %s" % (name, text)).strip(": ").strip()
            # 类脑四期 P1 Self-Refine 当次闭环：非流式失败先退避（指数+抖动）再带教训重试一次
            if not retried and not cancel.is_set():
                retried = True
                emit("retry", attempt=1, error=llm_error)
                msgs.append({"role": "user",
                             "content": "（系统提示：上一次调用失败：%s。请基于已有上下文继续；"
                                        "如果任务太难可拆小、换更简单的做法，或先给出当前能确定的结论。）"
                                        % llm_error[:120]})
                try:
                    import dfy_backoff as _BK
                    time.sleep(_BK.delay(0, base=0.8, cap=4.0))
                except Exception:
                    pass
                continue
            emit("error", error=llm_error)
            stopped = "llm_error"
            break
        if raw is None:
            stopped = "bad_reply"
            break
        reply = raw
        if not isinstance(reply, dict):
            stopped = "bad_reply"
            break
        reply.setdefault("role", "assistant")
        _rc = _repeat_check(str(reply.get("content") or ""))
        if _rc.get("repeat"):
            reply["content"] = _rc["trimmed"]
            repeat_trimmed = True
            emit("repeat_stop", chars=len(_rc["trimmed"]))
        msgs.append(reply)
        if cancel.is_set():                 # 用户在等模型时按了停止：这段回复也算数
            stopped = "cancelled"
            break
        calls = _parse_calls(reply)
        _rt_event(rt["id"], "step", _flush=False, step=i, chars=len(str(reply.get("content") or "")),
                  tool_calls=len(calls))
        if not calls:
            stopped = "done"
            break
        if i >= max_steps:
            stopped = "max_steps"
            break

        _st = {"budget_hit": budget_hit}
        _canc = _run_call_batch(calls, msgs=msgs, steps=steps, emit=emit, ask=ask, cancel=cancel,
                                impls=impls, seen=seen, budget=budget, t0=t0, st=_st,
                                result_cap=400, guard=guard)
        _rt_checkpoint(rt["id"], msgs, step=i)
        budget_hit = _st["budget_hit"]
        if _canc == "loop_stop":
            stopped = "loop_stop"
            break
        if _canc == "cancelled":
            stopped = "cancelled"
        if stopped == "cancelled":
            break

    answer = ""
    if stopped == "loop_stop":
        answer = _loop_answer(msgs)
    elif msgs and msgs[-1].get("role") == "assistant":
        answer = str(msgs[-1].get("content") or "")
    if not rt["tried"]:
        ensure_rt()
    _rt_checkpoint(rt["id"], msgs)
    _rt_finish(rt["id"], stopped or "unknown", error=llm_error, answer=answer, steps=steps)
    return {"answer": answer, "messages": msgs, "steps": steps,
            "stopped": stopped or "unknown", "error": llm_error,
            "budget_hit": budget_hit, "retried": retried, "repeat_trimmed": repeat_trimmed,
            "run_id": rt["id"]}