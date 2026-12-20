# -*- coding: utf-8 -*-
"""大肥鱼 蜂群编排（Swarm Orchestrator）—— 把大任务拆给多个子智能体并行干，大肥鱼当监工。

一轮蜂群（run）的流水线：
  1. 规划 Planner（模型）
       目标 → 2~6 个子任务 {id,title,goal,kind,tools,depends_on,deliverable}
       程序清洗：工具白名单交集、依赖合法化（拓扑重排，环丢弃）、上限截断；规划失败给兜底单件。
  2. 波次执行 Waves（dfy_agent.run）
       按 depends_on 拓扑分层，同波并发（≤max_workers）。每个子代理：独立对话（只带总目标 +
       自己的子任务 + 上游摘要）、独立工具白名单（默认只读：read_file/list_dir/web_search/
       memory_search/library_search/library_read；allow_write 才加 run_python）、独立取消事件、
       步数上限、墙钟看门狗、工具时间预算；步级事件写 timeline，供界面监工。
  3. 监工复核 Supervisor（模型）
       每波结束逐件裁决 pass / rework / fail：rework 带具体修改要求重跑（≤max_rework）；
       fail 标失败并让下游知道。
  4. 只读审计 Auditor（dfy_agent.run，只给只读核验工具，≤audit_max_steps 步）
       抽查可被只读核验的结论（文件/数字/矛盾），输出 {verdict, checked, issues:[{sid,issue}], note}；
       带 sid 的问题每个子任务至多重做一次。
  5. 汇总 Synthesizer（模型，四段式：结论 / 各子任务结果 / 审计与分歧 / 未解决 / 风险）
       模型失败或取消/超时时用确定性兜底汇总。

落盘：data/swarm/runs/<run_id>/{manifest.json, plan.json, subtasks/<sid>.md, audit.json, final.md}
索引：data/swarm/index.json（最近 40 份；重启后界面仍能翻看旧任务）
人工监工：pause / resume / cancel / cancel_sub / steer（追加指示→中断该子代理带新指示重来）/ retry（重跑单件并重新汇总）

跑法： <venv>\\Scripts\\python.exe dfy_swarm.py --selftest
"""
import json
import os
import re
import threading
import time
import uuid

import dfy_tools as T

try:
    import dfy_agent as A
except Exception as _e:          # pragma: no cover
    A = None

try:
    import dfy_runtime as _RT
except Exception:                # 阶段 3：统一运行时记录是旁路，坏了不影响蜂群
    _RT = None


def _rt_event(rid, kind, _flush=True, **kw):
    if not (rid and _RT is not None):
        return None
    try:
        return _RT.event(rid, kind, _flush=_flush, **kw)
    except Exception:
        return None


def _rt_update(rid, **kw):
    if not (rid and _RT is not None):
        return None
    try:
        return _RT.update(rid, **kw)
    except Exception:
        return None


def _rt_finish(rid, status, error="", answer=""):
    if not (rid and _RT is not None):
        return None
    try:
        return _RT.finish(rid, status=status, error=error, answer=answer)
    except Exception:
        return None

DEFAULTS = {
    "max_subtasks": 6,      # Planner 最多拆几件
    "max_workers": 3,       # 同波并发子代理上限
    "max_steps": 6,         # 每个子代理最多几步工具
    "worker_timeout": 180,  # 单个子代理墙钟秒数（看门狗）
    "run_timeout": 900,     # 整轮秒数
    "max_rework": 1,        # 监工判 rework 时最多重做几次
    "audit_on": True,       # 波次结束跑只读审计
    "audit_max_steps": 4,   # 审计子代理最多几步工具（DeepBuddy 同款 4 步上限）
    "audit_timeout": 60,    # 审计子代理工具时间预算（秒）
    "synthesis_on": True,   # 是否让模型做四段式汇总
    "tool_budget": 90,      # 每个子代理的工具阶段总时长预算（秒）
}

# 子代理默认能用的只读工具；只有 allow_write 才把 run_python 放进白名单
READ_TOOLS = ("read_file", "list_dir", "web_search", "memory_search", "library_search", "library_read")
WRITE_TOOLS = ("run_python",)
# 只读审计子代理能用的核验工具（比 READ_TOOLS 更窄：不联网、不截图）
AUDIT_TOOLS = ("read_file", "list_dir", "library_search", "library_read", "memory_search")

ACTIVE_STATUSES = ("pending", "planning", "running", "auditing", "synthesizing")
FINAL_STATUSES = ("done", "partial", "cancelled", "timeout", "failed")

_CFG = {"path": None, "mtime": None, "val": None}
_IDX_LOCK = threading.RLock()
_RUNS = {}
_RUNS_LOCK = threading.RLock()


# ---------------------------------------------------------------- 小工具

def _int(v, default, lo, hi):
    try:
        x = int(v)
    except Exception:
        x = int(default)
    return max(lo, min(hi, x))


def _num(v, default, lo, hi):
    try:
        x = float(v)
    except Exception:
        x = float(default)
    return max(float(lo), min(float(hi), x))


def _clip(s, n):
    s = str(s if s is not None else "")
    if len(s) <= n:
        return s
    return s[:max(0, n - 1)] + "…"


def _write_text(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp-%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(str(text))
    os.replace(tmp, path)


def _write_json(path, obj):
    _write_text(path, json.dumps(obj, ensure_ascii=False, indent=1, default=str))


def _read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _new_run_id():
    return time.strftime("S%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]


def _swarm_dir():
    return os.path.join(T.data_dir(), "swarm")


def cfg():
    """data/swarm/config.json + 环境变量 -> 生效配置（mtime 缓存，坏了退回默认）。"""
    out = dict(DEFAULTS)
    p = os.path.join(_swarm_dir(), "config.json")
    try:
        m = os.path.getmtime(p)
    except Exception:
        m = 0.0
    if _CFG["path"] == p and _CFG["mtime"] == m and isinstance(_CFG["val"], dict):
        out.update(_CFG["val"])
    else:
        raw = _read_json(p)
        if isinstance(raw, dict):
            _CFG.update(path=p, mtime=m, val=dict(raw))
            out.update(raw)
        else:
            _CFG.update(path=p, mtime=m, val={})
    for k, env, lo, hi, kind in (
            ("max_subtasks", "DFY_SWARM_MAX_SUBTASKS", 1, 8, "int"),
            ("max_workers", "DFY_SWARM_MAX_WORKERS", 1, 6, "int"),
            ("max_steps", "DFY_SWARM_MAX_STEPS", 1, 12, "int"),
            ("worker_timeout", "DFY_SWARM_WORKER_TIMEOUT", 1, 1800, "num"),
            ("run_timeout", "DFY_SWARM_RUN_TIMEOUT", 2, 7200, "num"),
            ("audit_max_steps", "DFY_SWARM_AUDIT_STEPS", 1, 8, "int"),
            ("max_rework", "DFY_SWARM_MAX_REWORK", 0, 3, "int")):
        if os.environ.get(env):
            out[k] = _int(os.environ[env], DEFAULTS[k], lo, hi) if kind == "int" \
                else _num(os.environ[env], DEFAULTS[k], lo, hi)
    if os.environ.get("DFY_SWARM_AUDIT") == "0":
        out["audit_on"] = False
    for k, lo, hi, kind in (("max_subtasks", 1, 8, "int"), ("max_workers", 1, 6, "int"),
                            ("max_steps", 1, 12, "int"), ("worker_timeout", 1, 1800, "num"),
                            ("run_timeout", 2, 7200, "num"), ("max_rework", 0, 3, "int"),
                            ("audit_max_steps", 1, 8, "int"), ("audit_timeout", 10, 600, "num"),
                            ("tool_budget", 10, 1800, "num")):
        if kind == "int":
            out[k] = _int(out.get(k), DEFAULTS[k], lo, hi)
        else:
            out[k] = _num(out.get(k), DEFAULTS[k], lo, hi)
    out["audit_on"] = bool(out.get("audit_on", True))
    out["synthesis_on"] = bool(out.get("synthesis_on", True))
    return out


# ---------------------------------------------------------------- 1. 规划清洗 / 拓扑

def _loads_lenient(s):
    try:
        return json.loads(s)
    except Exception:
        pass
    try:
        return json.loads(re.sub(r",\s*([}\]])", r"\1", s))
    except Exception:
        return None


def parse_json_block(text):
    """从模型输出里抠出 JSON：支持 ```json 围栏、前后废话、尾逗号。失败返回 None。"""
    if isinstance(text, (dict, list)):
        return text
    s = str(text or "").strip()
    if not s:
        return None
    m = re.search(r"```(?:json)?\s*(.*?)```", s, re.S | re.I)
    cands = [m.group(1).strip()] if m else []
    cands.append(s)
    for cand in cands:
        obj = _loads_lenient(cand)
        if isinstance(obj, (dict, list)):
            return obj
    for op, cl in (("{", "}"), ("[", "]")):
        i = s.find(op)
        while i >= 0:
            j = s.rfind(cl)
            while j > i:
                obj = _loads_lenient(s[i:j + 1])
                if isinstance(obj, (dict, list)):
                    return obj
                j = s.rfind(cl, i, j)
            i = s.find(op, i + 1)
    return None


def _as_list(v):
    if v is None:
        return []
    if isinstance(v, str):
        v = re.split(r"[,，;；\s]+", v.strip())
    if isinstance(v, (list, tuple, set)):
        return [str(x).strip() for x in v if str(x).strip()]
    return []


def _stable_topo(items):
    """按 depends_on 做稳定拓扑重排（相对顺序尽量保持）；遇环强制放出并丢掉成环的依赖。"""
    ids = [x["id"] for x in items]
    S = set(ids)
    deps = {x["id"]: [d for d in (x.get("depends_on") or []) if d in S and d != x["id"]] for x in items}
    order, done, remaining = [], set(), list(ids)
    while remaining:
        ready = [i for i in remaining if all(d in done for d in deps[i])]
        if not ready:                       # 环：强制放出第一个，清掉它没完成的依赖
            ready = [remaining[0]]
            deps[ready[0]] = [d for d in deps[ready[0]] if d in done]
            for i in remaining:
                if i != ready[0]:
                    deps[i] = [d for d in deps[i] if d != ready[0] or d in done]
        rset = set(ready)
        order.extend(ready)
        remaining = [i for i in remaining if i not in rset]
        done.update(ready)
    by = {x["id"]: x for x in items}
    return [by[i] for i in order]


def normalize_plan(raw, goal, allowed_tools, max_n=6):
    """把模型/兜底的规划洗成合法子任务列表。返回 (subtasks, warnings)。"""
    warns = []
    if isinstance(raw, str):
        raw = parse_json_block(raw)
    if isinstance(raw, dict):
        for k in ("subtasks", "tasks", "plan", "items", "steps", "sub_agents", "agents"):
            if isinstance(raw.get(k), list):
                raw = raw[k]
                break
        else:
            raw = [raw] if (raw.get("goal") or raw.get("task") or raw.get("title") or raw.get("prompt")) else []
    if not isinstance(raw, list):
        raw = []
    allowed = [str(x) for x in (allowed_tools or []) if str(x)]
    allow_set = set(allowed)
    known_read = [t for t in READ_TOOLS if t in allow_set] or allowed
    items, seen = [], set()
    for i, it in enumerate(raw):
        if isinstance(it, str):
            it = {"goal": it.strip()}
        if not isinstance(it, dict):
            continue
        sid = re.sub(r"[^0-9A-Za-z_]+", "", str(it.get("id") or "")).lower()
        if sid and not re.match(r"^[a-z]", sid):
            sid = "t" + sid
        if not sid:
            k = 1
            while "t%d" % k in seen:
                k += 1
            sid = "t%d" % k
        if sid in seen:
            n = 2
            while "%s_%d" % (sid, n) in seen:
                n += 1
            sid = "%s_%d" % (sid, n)
        goal_txt = str(it.get("goal") or it.get("task") or it.get("prompt") or it.get("desc")
                       or it.get("title") or "").strip()
        if not goal_txt:
            warns.append("跳过没有目标描述的子任务 #%d" % (i + 1))
            continue
        title = str(it.get("title") or "").strip()[:60] or ("子任务 %d" % (len(items) + 1))
        tools = [t for t in _as_list(it.get("tools")) if t in allow_set]
        tools = list(dict.fromkeys(tools))[:5] or list(known_read[:3])
        deps = _as_list(it.get("depends_on") if it.get("depends_on") is not None else it.get("deps"))
        kind = str(it.get("kind") or "research").strip().lower()
        if kind not in ("research", "verify", "build", "analysis", "write"):
            kind = "research"
        items.append({"id": sid, "title": title, "goal": _clip(goal_txt, 1500), "kind": kind,
                      "tools": tools, "depends_on": deps,
                      "deliverable": str(it.get("deliverable") or "").strip()[:240]})
        seen.add(sid)
    if len(items) > max_n:
        warns.append("子任务 %d 个超过上限 %d，截掉多余部分" % (len(items), max_n))
        items = items[:max_n]
    if items:
        ids = {x["id"] for x in items}
        for x in items:
            keep = [d for d in x["depends_on"] if d in ids and d != x["id"]]
            if len(keep) != len(x["depends_on"]):
                warns.append("%s 的 depends_on 去掉不存在/自指的项" % x["id"])
            x["depends_on"] = list(dict.fromkeys(keep))
        before = [x["id"] for x in items]
        items = _stable_topo(items)
        if [x["id"] for x in items] != before:
            warns.append("按依赖关系重排了子任务顺序")
        # 拓扑重排后依赖仍然必须指向更靠前的项（环被强制拆开）
        pos = {x["id"]: i for i, x in enumerate(items)}
        for x in items:
            keep = [d for d in x["depends_on"] if pos.get(d, 99) < pos[x["id"]]]
            if len(keep) != len(x["depends_on"]):
                warns.append("%s 有循环/后向依赖，已丢弃" % x["id"])
            x["depends_on"] = keep
    return items, warns


def topo_waves(subtasks):
    """按 depends_on 分层：[['t1','t2'], ['t3']]。环里的节点兜底放第一层。"""
    ids = [x["id"] for x in subtasks]
    S = set(ids)
    deps = {x["id"]: [d for d in (x.get("depends_on") or []) if d in S and d != x["id"]] for x in subtasks}
    wave = {}
    for _ in range(len(ids) + 1):
        changed = False
        for i in ids:
            if i in wave:
                continue
            if all(d in wave for d in deps[i]):
                wave[i] = 0 if not deps[i] else 1 + max(wave[d] for d in deps[i])
                changed = True
        if not changed:
            break
    for i in ids:
        wave.setdefault(i, 0)
    if not ids:
        return []
    levels = []
    for k in range(max(wave.values()) + 1):
        lv = [i for i in ids if wave[i] == k]
        if lv:
            levels.append(lv)
    return levels


def fallback_plan(goal, allowed_tools):
    allowed = [str(x) for x in (allowed_tools or [])]
    read = [t for t in READ_TOOLS if t in allowed] or allowed
    return [{"id": "t1", "title": "直接完成", "goal": str(goal), "kind": "research",
             "tools": list(read)[:4], "depends_on": [],
             "deliverable": "给出能直接回答任务目标的结论"}]


# ---------------------------------------------------------------- 提示词

PLANNER_SYSTEM = (
    "【蜂群规划器】你是大肥鱼蜂群的规划器（Planner）。把用户的任务拆成 2~6 个互补、可并行或先后衔接的子任务，"
    "交给各自的子代理去干。要求：\n"
    "- 每个子任务边界清楚、单独可交付，彼此不要重复；能同时调查的尽量互不依赖（depends_on 留空）。\n"
    "- id 用 t1..tN；depends_on 只能引用别的已存在 id；不要成环。\n"
    "- tools 只能从用户给的「可用工具」里选 0~4 个（只写工具名）。\n"
    "- deliverable 写清要交出什么（一段结论 / 核对过的清单 / 文件路径等）。\n"
    "- goal 写成可直接执行的具体指令（含范围、要回答什么、注意事项），别写「调研一下」这种空话。\n"
    "- 简单任务拆 2 个就够，别硬凑；最多 6 个。\n"
    "只输出 JSON，不要任何解释：\n"
    '{"subtasks":[{"id":"t1","title":"短标题","goal":"具体任务","kind":"research|verify|build|analysis",'
    '"tools":["read_file"],"depends_on":[],"deliverable":"..."}]}'
)

WORKER_SYSTEM = (
    "【蜂群子代理】你是大肥鱼蜂群里的一个子代理，只负责分给你的那一小块，对错要自己用工具核验。\n"
    "- 能用工具查就别靠记忆猜；查不到就直说查不到，不要编造。\n"
    "- 只回答、只动手做子任务交代的那一件事，不要扩展成整个项目。\n"
    "- 不要向用户提问；信息不足时按最合理的假设做，并在结论里写明假设。\n"
    "- 你只能用分配给你的工具；不需要工具就直接回答。\n"
    "- 最后必须用中文给出一段可交付的结论（3~10 行），关键结论附上依据（路径 / 数字 / 出处）。\n"
    "- 工具结果和预期不符时，以工具结果为准，并在结论里点出差异。"
)

SUPERVISOR_SYSTEM = (
    "【蜂群监工】你是蜂群的监工（Supervisor）。逐条核对每个子代理的产出是否真正完成了它的子任务，"
    "不是看它说了多少字。对每个子任务给出裁决：\n"
    "- pass：结论有依据、回答了子任务、满足交付物要求；\n"
    "- rework：方向对但有明显缺漏 / 没核验 / 答非所问 / 漏了关键点，给出一条具体修改要求 issue（子代理能直接照着改）；\n"
    "- fail：完全没做、执行失败或答非所问无法补救，issue 写清原因。\n"
    "只输出 JSON，不要解释：\n"
    '{"verdicts":[{"id":"t1","verdict":"pass|rework|fail","issue":""}]}'
)

AUDITOR_SYSTEM = (
    "【蜂群只读审计】你是蜂群的只读审计子代理。你只能读、不能改，最多 4 次工具调用。\n"
    "拿着总目标和各子代理的结论摘要，抽查能被只读核验的关键点：文件/路径是否存在、数字与事实是否对得上、"
    "有没有明显矛盾或过度声称、有没有把没做的事说成做了。\n"
    "不要复述结论，只报核验结果。只输出 JSON：\n"
    '{"verdict":"pass|concerns","checked":["核验了什么"],"issues":[{"sid":"t2","issue":"问题描述"}],"note":""}'
)

SYNTH_SYSTEM = (
    "【蜂群汇总器】你是蜂群的总汇（Synthesizer）。把各子代理的产出和只读审计意见汇成给用户的最终答复，用中文，"
    "严格四段式：\n"
    "## 结论\n（直接回答总目标，3~6 行）\n"
    "## 各子任务结果\n（每件一行或两行：编号、标题、关键结论）\n"
    "## 审计与分歧\n（只读审计核验了什么、有没有疑点；没有就说没有）\n"
    "## 未解决 / 风险\n（失败/取消的子任务、未核验的假设、审计疑点；没有就写「无」）\n"
    "规则：只写有依据的内容，不要编造；子任务失败或审计有疑点时必须在第四段说清；不要输出 JSON。"
)


def build_worker_prompt(sub, goal, reports, note="", issue=""):
    lines = ["【总目标】\n" + str(goal)]
    lines.append("【你的子任务】%s（%s）\n%s" % (sub.get("title") or sub["id"], sub["id"], sub.get("goal") or ""))
    if sub.get("deliverable"):
        lines.append("【交付物要求】" + str(sub["deliverable"]))
    deps = sub.get("depends_on") or []
    if deps:
        up = []
        for d in deps:
            r = reports.get(d) or {}
            if r.get("status") not in ("failed", "cancelled") and str(r.get("answer") or "").strip():
                up.append("· [%s] %s\n%s" % (d, r.get("title") or "", _clip(r.get("answer"), 1200)))
            else:
                up.append("· [%s] 上游未完成（%s），没有可用结论；在结论里说明这个前提。"
                          % (d, r.get("status") or "未执行"))
        lines.append("【上游子任务结果（只读参考，不要整段复述）】\n" + "\n".join(up))
    if issue:
        lines.append("【监工/审计修改要求（必须逐条处理）】\n" + str(issue))
    if note:
        lines.append("【补充说明 / 用户追加指示】\n" + str(note))
    lines.append("【提醒】只做这一件事；有工具就动手核验；最后用中文给出 3~10 行结论，关键处附依据。")
    return "\n\n".join(lines)


def build_supervisor_prompt(goal, subs, reports):
    rows = []
    for sub in subs:
        sid = sub["id"]
        r = reports.get(sid) or {}
        tools_used = [s.get("name") for s in (r.get("steps") or []) if s.get("ok")]
        rows.append({"id": sid, "title": sub.get("title"), "goal": sub.get("goal"),
                     "deliverable": sub.get("deliverable"), "status": r.get("status"),
                     "error": r.get("error") or "", "tools_used": tools_used[:12],
                     "report": _clip(r.get("answer") or "", 1600)})
    return "【总目标】\n%s\n\n【待复核的子任务与产出】\n%s" % (str(goal), json.dumps(rows, ensure_ascii=False))


def build_auditor_prompt(goal, subs, reports, stats=None):
    rows = []
    for sub in subs:
        sid = sub["id"]
        r = reports.get(sid) or {}
        st = (stats or {})
        rows.append({"id": sid, "title": sub.get("title"), "goal": sub.get("goal"),
                     "deliverable": sub.get("deliverable"), "status": r.get("status"),
                     "report_path": (r.get("report_path") or ""), "report": _clip(r.get("answer") or "", 900)})
    return ("【总目标】\n%s\n\n【子任务产出摘要】\n%s\n\n【提示】可用 read_file 去读 report_path 列出的报告原文核验；"
            "只读审计，不要尝试写/执行。只输出 JSON。" % (str(goal), json.dumps(rows, ensure_ascii=False)))


def wrap_chat_once(once):
    """给蜂群用的 chat(msgs, tools) 套一层「空答复保护」。

    实测云端 DeepSeek（deepseek-flash）默认开思考：子任务提示长时，思考链能把 max_tokens 整段烧光，
    finish_reason=length，返回 content=""、tool_calls=[]（只有 thinking）。dfy_llm.chat_once 不透出
    finish_reason，dfy_agent 看到「无工具调用」就当答完了 → 子代理空答复 failed。
    这里识别「正文空 + 无工具调用」→ 关掉思考（think=False）重问一次，只要拿到正文或工具调用就用重问结果。

    once(msgs, tools, think) -> reply dict；think=None 表示按模型默认。
    """
    def chat(msgs, tools=None):
        r = once(msgs, tools, None) or {}
        if not str(r.get("content") or "").strip() and not (r.get("tool_calls") or []):
            r2 = once(msgs, tools, False) or {}
            if str(r2.get("content") or "").strip() or (r2.get("tool_calls") or []):
                r = r2
        return r
    return chat


def build_synth_prompt(goal, subs, reports, audit, stats=None, status=""):
    parts = ["【总目标】\n" + str(goal)]
    rows = []
    for sub in subs:
        sid = sub["id"]
        r = reports.get(sid) or {}
        rows.append("- [%s] %s（status=%s, verdict=%s, rework=%s）\n%s" % (
            sid, sub.get("title") or "", r.get("status") or "未执行",
            ((reports.get(sid) or {}).get("verdict") or "-"),
            ((reports.get(sid) or {}).get("rework") or 0),
            _clip(r.get("answer") or r.get("error") or "（无产出）", 1600)))
    parts.append("【各子任务最终产出】\n" + "\n\n".join(rows))
    parts.append("【只读审计】\n" + _clip(json.dumps(audit or {}, ensure_ascii=False), 1400))
    parts.append("【统计】%s；当前状态=%s" % (json.dumps(stats or {}, ensure_ascii=False), status or "-"))
    return "\n\n".join(parts)


def compose_fallback(goal, subs, reports, audit, status):
    """模型汇总失败/取消/超时时的确定性兜底（四段式）。"""
    n = len(subs or [])
    done = sum(1 for s in (subs or []) if (reports.get(s["id"]) or {}).get("status") == "done")
    bad = [s["id"] for s in (subs or []) if (reports.get(s["id"]) or {}).get("status") in ("failed", "cancelled")]
    lines = ["## 结论",
             "- 蜂群状态：%s；子任务完成 %d/%d%s。" % (status or "-", done, n,
                                               ("；未完成：" + "、".join(bad)) if bad else "")]
    lines.append("\n## 各子任务结果")
    if not subs:
        lines.append("- （没有子任务规划结果）")
    for sub in (subs or []):
        r = reports.get(sub["id"]) or {}
        stt = r.get("status") or "未执行"
        body = _clip(str(r.get("answer") or r.get("error") or "（无产出）").strip(), 500).replace("\n", " ")
        lines.append("- **%s %s**（%s）：%s" % (sub["id"], sub.get("title") or "", stt, body))
    lines.append("\n## 审计与分歧")
    if audit and audit.get("status") == "ok":
        lines.append("- 只读审计 verdict=%s；疑点 %d 条%s" % (
            audit.get("verdict") or "-", len(audit.get("issues") or []),
            ("；" + _clip(json.dumps(audit.get("issues") or [], ensure_ascii=False), 300)) if audit.get("issues") else ""))
    else:
        lines.append("- 未执行只读审计或审计没有给出结论。")
    lines.append("\n## 未解决 / 风险")
    risks = []
    for sid in bad:
        risks.append("子任务 %s 未完成" % sid)
    if audit and audit.get("issues"):
        risks.append("只读审计提出疑点，见上节")
    if (status or "") in ("cancelled", "timeout", "failed"):
        risks.append("本轮提前收尾（%s），结论可能不完整" % status)
    lines.append("\n".join("- " + x for x in risks) if risks else "- 无额外风险记录。")
    return "\n".join(lines)


# ---------------------------------------------------------------- 索引

def _index_path():
    return os.path.join(_swarm_dir(), "index.json")


def _load_index():
    with _IDX_LOCK:
        raw = _read_json(_index_path(), [])
        return raw if isinstance(raw, list) else []


def _index_entry(man, live=False):
    subs = man.get("subtasks") or []
    if isinstance(subs, dict):
        subs = list(subs.values())
    return {"run_id": man.get("run_id"), "goal": _clip(man.get("goal"), 120),
            "status": man.get("status") or "", "paused": bool(man.get("paused")),
            "created_at": man.get("created_at") or 0, "updated_at": man.get("updated_at") or 0,
            "elapsed_ms": man.get("elapsed_ms") or 0, "n_subtasks": len(subs),
            "n_done": sum(1 for s in subs if isinstance(s, dict) and s.get("status") == "done"),
            "n_failed": sum(1 for s in subs if isinstance(s, dict) and s.get("status") in ("failed", "cancelled")),
            "model": (man.get("opts") or {}).get("model") or "", "live": bool(live)}


def _index_upsert(man):
    try:
        ent = _index_entry(man)
        with _IDX_LOCK:
            cur = _read_json(_index_path(), [])
            if not isinstance(cur, list):
                cur = []
            cur = [x for x in cur if isinstance(x, dict) and x.get("run_id") != ent["run_id"]]
            cur.insert(0, ent)
            cur = cur[:60]
            _write_json(_index_path(), cur)
    except Exception:
        pass


# ---------------------------------------------------------------- 异常

class _Cancelled(Exception):
    pass


class _RunTimeout(Exception):
    pass


# ---------------------------------------------------------------- 2. Swarm

class Swarm:
    """一轮蜂群任务。chat(messages, tools|None) -> assistant message dict；impls 是工具实现表。"""

    def __init__(self, goal, chat, impls=None, ask=None, schemas=None, opts=None,
                 on_event=None, data_dir=None, run_id=None):
        self.goal = str(goal or "").strip()
        if not self.goal:
            raise ValueError("goal 为空")
        if A is None:
            raise RuntimeError("dfy_agent 不可用")
        self.chat = chat
        self.impls = dict(impls or {})
        self.ask = ask
        # ask 回调可以只收 (name, args)，也可以多收一个 sid（宿主借此把审批和子任务取消事件绑定）
        self._ask_sid = False
        if callable(ask):
            try:
                import inspect as _inspect
                self._ask_sid = len(_inspect.signature(ask).parameters) >= 3
            except Exception:
                self._ask_sid = False
        self.schemas = list(schemas) if schemas is not None else T.schemas()
        self.on_event = on_event
        c = cfg()
        o = dict(opts or {}) if isinstance(opts, dict) else {}
        self.opts = {
            "model": str(o.get("model") or ""),
            "max_subtasks": _int(o.get("max_subtasks"), c["max_subtasks"], 1, 8),
            "max_workers": _int(o.get("max_workers"), c["max_workers"], 1, 6),
            "max_steps": _int(o.get("max_steps"), c["max_steps"], 1, 12),
            "worker_timeout": _num(o.get("worker_timeout"), c["worker_timeout"], 1, 1800),
            "run_timeout": _num(o.get("run_timeout"), c["run_timeout"], 2, 7200),
            "max_rework": _int(o.get("max_rework"), c["max_rework"], 0, 3),
            "audit_on": bool(o.get("audit_on", c["audit_on"])),
            "audit_max_steps": _int(o.get("audit_max_steps"), c["audit_max_steps"], 1, 8),
            "audit_timeout": _num(o.get("audit_timeout"), c["audit_timeout"], 10, 600),
            "synthesis_on": bool(o.get("synthesis_on", c.get("synthesis_on", True))),
            "tool_budget": _num(o.get("tool_budget"), c["tool_budget"], 10, 1800),
            "allow_write": bool(o.get("allow_write")),
            "auto": bool(o.get("auto")),
        }
        want = list(READ_TOOLS) + (list(WRITE_TOOLS) if self.opts["allow_write"] else [])
        have = {self._fn_name(s) for s in self.schemas}
        self.allowed_tools = [t for t in want if t in have] or sorted(have)
        self.run_id = str(run_id or _new_run_id())
        self.created_at = time.time()
        self.updated_at = self.created_at
        self.ended_at = 0.0
        self.elapsed_ms = 0
        self.status = "pending"
        self.error = ""
        self.plan_source = ""
        self.plan = {"goal": self.goal, "subtasks": []}
        self.subtasks = []
        self.sub_map = {}
        self.order = []
        self.sub_state = {}
        self.waves = []
        self.reports = {}
        self.audit = {}
        self.final = ""
        self.final_path = ""
        self.timeline = []
        self.stats = {"llm_calls": 0, "worker_llm_calls": 0, "subtask_runs": 0, "reworks": 0, "steers": 0}
        self.cancel_ev = threading.Event()
        self.pause_ev = threading.Event()
        self._lock = threading.RLock()
        self._t_start = 0.0
        self._emit_at = {}
        base = os.path.join(str(data_dir) if data_dir else _swarm_dir(), "runs", self.run_id)
        self.run_dir = base
        self.sub_dir = os.path.join(base, "subtasks")
        self.manifest_path = os.path.join(base, "manifest.json")
        # 阶段 3：同一 run_id 在 data\runs\<run_id> 下建立统一运行时记录；旧 swarm 目录与索引原样保留
        self.runtime_id = ""
        if _RT is not None:
            try:
                self.runtime_id = _RT.new_run(kind="swarm", title=self.goal,
                                              model=self.opts.get("model") or "",
                                              run_id=self.run_id,
                                              meta={"legacy_dir": self.run_dir},
                                              prefix="S") or ""
            except Exception:
                self.runtime_id = ""
        self.thread = None

    # ---------- 基础
    @staticmethod
    def _fn_name(s):
        try:
            return str((s.get("function") or {}).get("name") or "")
        except Exception:
            return ""

    def _schemas_for(self, names):
        want = set(names or [])
        return [s for s in self.schemas if self._fn_name(s) in want]

    def _sub_public(self, sid):
        sub = self.sub_map.get(sid) or {}
        st = self.sub_state.get(sid) or {}
        rep = self.reports.get(sid) or {}
        return {
            "id": sid, "title": sub.get("title"), "goal": sub.get("goal"), "kind": sub.get("kind"),
            "tools": sub.get("tools"), "depends_on": sub.get("depends_on"), "deliverable": sub.get("deliverable"),
            "wave": st.get("wave"), "status": st.get("status", "pending"), "phase": st.get("phase", ""),
            "verdict": st.get("verdict", ""), "issue": st.get("issue", ""),
            "rework": st.get("rework", 0), "steer_count": st.get("steer_count", 0),
            "started_at": st.get("started_at", 0), "ended_at": st.get("ended_at", 0),
            "elapsed_ms": st.get("elapsed_ms", 0), "steps": list(st.get("steps") or []),
            "summary": st.get("summary", ""), "report_path": rep.get("report_path") or st.get("report_path", ""),
            "error": st.get("error", "") if st.get("status") in ("failed", "cancelled") else "",
        }

    def _manifest(self):
        return {
            "run_id": self.run_id, "goal": self.goal, "status": self.status,
            "paused": bool(self.pause_ev.is_set()),
            "created_at": self.created_at, "updated_at": self.updated_at,
            "elapsed_ms": self.elapsed_ms, "opts": dict(self.opts),
            "allowed_tools": list(self.allowed_tools), "plan_source": self.plan_source,
            "plan": self.plan, "waves": [list(w) for w in self.waves],
            "subtasks": [self._sub_public(sid) for sid in self.order],
            "audit": self.audit, "final": self.final, "final_path": self.final_path,
            "error": self.error, "stats": dict(self.stats),
            "timeline": self.timeline[-120:], "dir": self.run_dir,
        }

    def snapshot(self):
        with self._lock:
            if self.status not in ACTIVE_STATUSES:
                end = self.ended_at or self.updated_at
                self.elapsed_ms = max(self.elapsed_ms, int((end - self.created_at) * 1000))
            snap = self._manifest()
            snap["live"] = True
            snap["timeline"] = list(self.timeline[-60:])
            return snap

    def _save(self):
        with self._lock:
            self.updated_at = time.time()
            if self.status in ACTIVE_STATUSES:
                self.elapsed_ms = int((self.updated_at - self.created_at) * 1000)
            man = self._manifest()
        try:
            os.makedirs(self.sub_dir, exist_ok=True)
            _write_json(self.manifest_path, man)
        except Exception:
            pass

    def _emit(self, kind, payload):
        cb = self.on_event
        if not cb:
            return
        try:
            cb(kind, payload)
        except Exception:
            pass

    def _log(self, kind, **kw):
        rec = {"t": time.time(), "kind": kind}
        rec.update(kw)
        with self._lock:
            self.timeline.append(rec)
            if len(self.timeline) > 240:
                self.timeline = self.timeline[-200:]
        try:
            _rt_event(self.runtime_id, kind, _flush=False, **kw)
        except Exception:
            pass
        self._emit(kind, rec)

    def _sub_emit(self, sid, force=False):
        now = time.time()
        if not force and (now - self._emit_at.get(sid, 0)) < 0.5:
            return
        self._emit_at[sid] = now
        st = self.sub_state.get(sid) or {}
        self._emit("subtask", {"run_id": self.run_id, "sid": sid, "status": st.get("status"),
                               "phase": st.get("phase", ""), "wave": st.get("wave"),
                               "steps": len(st.get("steps") or [])})

    # ---------- 模型调用
    def _wait_if_paused(self):
        while self.pause_ev.is_set():
            if self.cancel_ev.is_set():
                raise _Cancelled()
            time.sleep(0.08)
        if self.cancel_ev.is_set():
            raise _Cancelled()

    def _llm(self, messages, tools=None, label="", sid=""):
        self._wait_if_paused()
        if sid:
            st = self.sub_state.get(sid) or {}
            if st.get("_cancel_req") and not st.get("_steer"):
                raise _Cancelled()
        with self._lock:
            self.stats["llm_calls"] += 1
            if label == "worker":
                self.stats["worker_llm_calls"] += 1
        out = self.chat(messages, tools)
        if not isinstance(out, dict):
            raise RuntimeError("模型返回不是 dict（%s）" % type(out).__name__)
        out = dict(out)
        out.setdefault("role", "assistant")
        return out

    def _check_timeout(self):
        if self.opts["run_timeout"] and self._t_start \
                and (time.monotonic() - self._t_start) > self.opts["run_timeout"]:
            raise _RunTimeout()

    def _set_status(self, s):
        with self._lock:
            self.status = s
        self._log("status", status=s)
        self._save()
        try:
            _rt_update(self.runtime_id, status=self.status, elapsed_ms=self.elapsed_ms,
                       stats=dict(self.stats), n_subtasks=len(self.order))
        except Exception:
            pass

    # ---------- 主流程
    def start(self):
        if self.thread and self.thread.is_alive():
            return self
        os.makedirs(self.sub_dir, exist_ok=True)
        self._save()
        try:
            _index_upsert(self._manifest())
        except Exception:
            pass
        self.thread = threading.Thread(target=self.run, daemon=True, name="dfy-swarm-%s" % self.run_id)
        self.thread.start()
        return self

    def run(self):
        self._t_start = time.monotonic()
        try:
            self._wait_if_paused()
            self._set_status("planning")
            self._do_plan()
            self._check_timeout()
            self._set_status("running")
            for wi, wave in enumerate(self.waves):
                self._check_timeout()
                self._wait_if_paused()
                if self.cancel_ev.is_set():
                    raise _Cancelled()
                self._log("wave", wave=wi, ids=list(wave))
                self._run_many(wave)
                if self.cancel_ev.is_set():
                    raise _Cancelled()
                self._check_timeout()
                self._supervise(wave)
                self._check_timeout()
            if self.cancel_ev.is_set():
                raise _Cancelled()
            if self.opts["audit_on"] and any(
                    (self.reports.get(s) or {}).get("status") == "done" for s in self.order):
                self._set_status("auditing")
                self._audit()
                self._check_timeout()
            if self.cancel_ev.is_set():
                raise _Cancelled()
            self._set_status("synthesizing")
            self._synthesize()
            bad = [s for s in self.order if (self.reports.get(s) or {}).get("status") != "done"]
            self._finish("partial" if bad else "done")
        except _Cancelled:
            self._cancel_pending("（整轮已取消，未执行）")
            try:
                self.status = "cancelled"
                self._synthesize(force_fallback=True)
            except Exception:
                self.final = compose_fallback(self.goal, self.subtasks, self.reports, self.audit, "cancelled")
            self._finish("cancelled")
        except _RunTimeout:
            self.error = "整轮超过 run_timeout（%ss）" % self.opts["run_timeout"]
            try:
                self.status = "timeout"
                self._synthesize(force_fallback=True)
            except Exception:
                self.final = compose_fallback(self.goal, self.subtasks, self.reports, self.audit, "timeout")
            self._finish("timeout")
        except Exception as e:
            self.error = "%s: %s" % (type(e).__name__, e)
            if not self.final:
                self.final = compose_fallback(self.goal, self.subtasks, self.reports, self.audit, "failed")
            self._finish("failed")

    def _cancel_pending(self, why):
        with self._lock:
            for sid in self.order:
                st = self.sub_state.get(sid) or {}
                if st.get("status") == "pending":
                    st["status"] = "cancelled"
                    st["phase"] = ""
                    st["summary"] = why
                    st["ended_at"] = time.time()
                    self.reports[sid] = {"ok": False, "answer": "", "steps": [], "stopped": "cancelled",
                                         "error": "", "ms": 0, "status": "cancelled",
                                         "title": (self.sub_map.get(sid) or {}).get("title") or sid,
                                         "verdict": st.get("verdict") or "", "rework": st.get("rework", 0)}
                    self._sub_emit(sid, force=True)

    def _finish(self, status):
        with self._lock:
            self.status = status
            self.ended_at = time.time()
            self.elapsed_ms = int((self.ended_at - self.created_at) * 1000)
        try:
            os.makedirs(self.run_dir, exist_ok=True)
            self.final_path = os.path.join(self.run_dir, "final.md")
            _write_text(self.final_path, "# 蜂群任务 %s\n\n- 目标：%s\n- 状态：%s\n- 耗时：%.1fs\n- 目录：%s\n\n%s\n"
                        % (self.run_id, self.goal, status, self.elapsed_ms / 1000.0, self.run_dir, self.final or ""))
        except Exception:
            pass
        self._log("done_event", status=status, elapsed_ms=self.elapsed_ms, final_chars=len(self.final or ""))
        self._save()
        try:
            _rt_update(self.runtime_id, status=status, elapsed_ms=self.elapsed_ms,
                       stats=dict(self.stats), n_subtasks=len(self.order))
            if _RT is not None and self.runtime_id:
                _RT.artifact(self.runtime_id, "final.md", self.final or "")
            _rt_finish(self.runtime_id, status, error=self.error or "", answer=self.final or "")
        except Exception:
            pass
        try:
            _index_upsert(self._manifest())
        except Exception:
            pass
        self._emit("done", {"run_id": self.run_id, "status": status, "elapsed_ms": self.elapsed_ms})

    # ---------- 1) 规划
    def _do_plan(self):
        tool_doc = []
        for s in self.schemas:
            fn = s.get("function") or {}
            name = str(fn.get("name") or "")
            if name in self.allowed_tools:
                tool_doc.append("- %s：%s" % (name, _clip(fn.get("description") or "", 80)))
        user = ("【总目标】\n%s\n\n【可用工具（只能从这里选）】\n%s\n\n【要求】最多拆 %d 个子任务；当前%s写/执行工具。"
                % (self.goal, "\n".join(tool_doc) or "- （无）", self.opts["max_subtasks"],
                   "允许使用" if self.opts["allow_write"] else "不开放"))
        msgs = [{"role": "system", "content": PLANNER_SYSTEM}, {"role": "user", "content": user}]
        subs, source = [], "model"
        for attempt in range(2):
            try:
                reply = self._llm(msgs, None, label="planner")
            except _Cancelled:
                raise
            except Exception as e:
                self._log("plan_error", attempt=attempt + 1, error="%s: %s" % (type(e).__name__, e))
                continue
            content = str(reply.get("content") or "")
            raw = parse_json_block(content)
            if raw is None:
                self._log("plan_bad_json", attempt=attempt + 1)
                msgs = msgs + [{"role": "assistant", "content": content[:1500]},
                               {"role": "user", "content": "上面的输出不是合法 JSON。只输出一个 JSON 对象 {\"subtasks\":[...]}，不要解释。"}]
                continue
            subs, warns = normalize_plan(raw, self.goal, self.allowed_tools, self.opts["max_subtasks"])
            if warns:
                self._log("plan_warn", warns=warns[:8])
            if subs:
                break
            self._log("plan_empty", attempt=attempt + 1)
        if not subs:
            subs = fallback_plan(self.goal, self.allowed_tools)
            source = "fallback"
        with self._lock:
            self.plan_source = source
            self.subtasks = subs
            self.sub_map = {x["id"]: x for x in subs}
            self.order = [x["id"] for x in subs]
            self.plan = {"goal": self.goal, "subtasks": subs}
            self.waves = topo_waves(subs)
            wmap = {}
            for wi, w in enumerate(self.waves):
                for sid in w:
                    wmap[sid] = wi
            self.sub_state = {
                sid: {"status": "pending", "wave": wmap.get(sid, 0), "phase": "", "steps": [],
                      "rework": 0, "steer_count": 0, "verdict": "", "issue": "", "error": "",
                      "notes": [], "attempt": 0, "audit_rework": 0, "_timedout": False,
                      "_cancel_req": False, "_steer": False, "steer_text": "", "retrying": False,
                      "summary": ""}
                for sid in self.order}
        self._log("plan", source=source, n=len(subs), waves=[list(w) for w in self.waves])
        self._save()
        try:
            _write_json(os.path.join(self.run_dir, "plan.json"),
                        {"goal": self.goal, "plan_source": source, "subtasks": subs, "waves": self.waves})
        except Exception:
            pass

    # ---------- 2) 子代理
    def _worker_ask(self, name, args, sid=""):
        if self.opts.get("auto"):
            return {"allowed": True, "rule": "swarm_auto", "detail": "蜂群自动批准已开启"}
        try:
            if self.ask is None:
                d = None
            elif self._ask_sid:
                d = self.ask(name, args, sid)
            else:
                d = self.ask(name, args)
        except Exception as e:
            return {"allowed": False, "rule": "ask_error", "detail": str(e)}
        if isinstance(d, dict):
            return d
        return {"allowed": bool(d), "rule": "asked", "detail": ""}

    def _run_many(self, ids):
        """并发跑一批子任务（≤ max_workers），全部落定后返回。"""
        ids = [s for s in ids if s in self.sub_map]
        if not ids:
            return
        for start in range(0, len(ids), self.opts["max_workers"]):
            chunk = ids[start:start + self.opts["max_workers"]]
            threads = []
            for sid in chunk:
                if self.cancel_ev.is_set():
                    break
                th = threading.Thread(target=self._worker_job, args=(self.sub_map[sid],),
                                      daemon=True, name="dfy-swarm-w-%s" % sid)
                th.start()
                threads.append((sid, th))
            deadline = time.monotonic() + self.opts["worker_timeout"] * 3 + 90
            for sid, th in threads:
                th.join(max(0.1, deadline - time.monotonic()))
                if th.is_alive():
                    self._reap_stuck(sid)

    def _reap_stuck(self, sid):
        st = self.sub_state[sid]
        with self._lock:
            if st.get("status") != "running":
                return
            st["attempt"] = st.get("attempt", 0) + 1       # 让迟到的结果作废
            st["running"] = False
            st["status"] = "failed"
            st["error"] = "子代理超时未返回（看门狗没拦住），已放弃等待"
            st["ended_at"] = time.time()
            st["phase"] = ""
            st["summary"] = "（超时）" + st["error"]
            self.reports[sid] = {"ok": False, "answer": "", "steps": st.get("steps") or [],
                                 "stopped": "timeout", "error": st["error"], "ms": 0,
                                 "status": "failed", "title": (self.sub_map.get(sid) or {}).get("title")}
        self._log("subtask_done", sid=sid, status="failed", ms=st.get("elapsed_ms"), steps=len(st.get("steps") or []),
                  summary=st.get("summary", "")[:200])
        self._sub_emit(sid, force=True)
        self._save()

    def _worker_job(self, sub):
        sid = sub["id"]
        st = self.sub_state[sid]
        with self._lock:
            st["running"] = True
            st["status"] = "running"
            st["attempt"] = st.get("attempt", 0) + 1
            attempt = st["attempt"]
            st["started_at"] = time.time()
            st["ended_at"] = 0
            st["steps"] = []
            st["phase"] = "思考中…"
            st["error"] = ""
            st["summary"] = ""
            st["_timedout"] = False
            st["_cancel_req"] = False
            st["_steer"] = False
            st["steer_text"] = ""
        self._log("subtask_start", sid=sid, title=sub.get("title"), rework=st.get("rework", 0))
        self._sub_emit(sid, force=True)
        self._save()
        notes = list(st.get("notes") or [])
        note = "\n".join(notes) if notes else ""
        res = None
        for _round in range(3):
            if self.cancel_ev.is_set() or st.get("_cancel_req"):
                res = {"ok": False, "answer": "", "steps": [], "stopped": "cancelled", "error": "", "ms": 0}
                break
            res = self._run_worker_once(sub, attempt, note=note, issue=str(st.get("issue") or ""))
            if res.get("stopped") == "cancelled" and not self.cancel_ev.is_set() \
                    and not st.get("_cancel_req") and st.get("_steer"):
                with self._lock:
                    st["_steer"] = False
                    st["steer_count"] = st.get("steer_count", 0) + 1
                    txt = str(st.get("steer_text") or "").strip()
                    st["steer_text"] = ""
                    self.stats["steers"] += 1
                note = (note + "\n" if note else "") + "【用户追加指示（最高优先级，覆盖前面的做法）】\n" + txt
                self._log("subtask_steer", sid=sid, note=txt[:160])
                with self._lock:
                    st["status"] = "running"
                    st["phase"] = "按新指示重来…"
                    st["steps"] = []
                self._sub_emit(sid, force=True)
                self._save()
                continue
            break
        self._apply_worker_result(sub, attempt, res or {"ok": False, "answer": "", "steps": [],
                                                        "stopped": "error", "error": "没有结果", "ms": 0})

    def _run_worker_once(self, sub, attempt, note="", issue=""):
        sid = sub["id"]
        st = self.sub_state[sid]
        ev = threading.Event()
        st["cancel_ev"] = ev

        def _dog():
            if st.get("attempt") == attempt and st.get("running"):
                st["_timedout"] = True
                ev.set()

        timer = threading.Timer(float(self.opts["worker_timeout"]), _dog)
        timer.daemon = True
        timer.start()
        strict = self._schemas_for(sub.get("tools") or [])
        prompt = build_worker_prompt(sub, self.goal, self.reports, note=note, issue=issue)
        msgs = [{"role": "system", "content": WORKER_SYSTEM}, {"role": "user", "content": prompt}]
        t0 = time.monotonic()
        with self._lock:
            st["steps"] = []
            st["phase"] = "思考中…"

        def on_ev(kind, kw):
            try:
                if attempt != st.get("attempt") or not st.get("running"):
                    return
                if kind == "run":
                    nm = str(kw.get("name") or "?")
                    st["phase"] = "调用 %s" % nm
                    st["steps"].append({"name": nm, "ok": None, "ms": 0, "brief": ""})
                    self._sub_emit(sid)
                elif kind == "result":
                    nm = str(kw.get("name") or "?")
                    ok = bool(kw.get("ok"))
                    ms = int(kw.get("ms") or 0)
                    brief = str(kw.get("content") or "")[:180].replace("\n", " ")
                    for row in reversed(st["steps"]):
                        if row.get("name") == nm and row.get("ok") is None:
                            row.update(ok=ok, ms=ms, brief=brief)
                            break
                    else:
                        st["steps"].append({"name": nm, "ok": ok, "ms": ms, "brief": brief})
                    st["phase"] = "思考中…"
                    self._log("worker_step", sid=sid, name=nm, ok=ok, ms=ms)
                    self._sub_emit(sid, force=True)
                elif kind in ("skip", "deny", "invalid"):
                    nm = str(kw.get("name") or "?")
                    brief = {"skip": "跳过（重复/预算）", "deny": "被拒", "invalid": "参数校验失败"}[kind]
                    st["steps"].append({"name": nm, "ok": False, "ms": 0, "brief": brief})
                    self._sub_emit(sid)
            except Exception:
                pass

        def cb(m, tls):
            return self._llm(m, tls, label="worker", sid=sid)

        ask_cb = (lambda _n, _a: self._worker_ask(_n, _a, sid)) if self.ask else None
        try:
            with self._lock:
                self.stats["subtask_runs"] += 1
            r = A.run(msgs, cb, tools=strict, impls=self.impls, max_steps=int(self.opts["max_steps"]),
                      on_event=on_ev, cancel=ev, ask=ask_cb, budget=float(self.opts["tool_budget"]),
                      run_kind="swarm_worker",
                      run_title="%s %s" % (sid, sub.get("title") or ""),
                      model=self.opts.get("model") or "", conversation_id=self.run_id,
                      parent_id=self.runtime_id or self.run_id,
                      runtime_meta={"sid": sid, "attempt": attempt})
            out = {"ok": False, "answer": str(r.get("answer") or "").strip(),
                   "steps": list(r.get("steps") or []), "stopped": str(r.get("stopped") or ""),
                   "error": str(r.get("error") or ""), "ms": int((time.monotonic() - t0) * 1000)}
            if out["stopped"] in ("done", "max_steps") and out["answer"]:
                out["ok"] = True
            elif out["stopped"] == "cancelled":
                out["error"] = out["error"] or "cancelled"
            elif not out["error"]:
                out["error"] = "没有产出结论（stopped=%s）" % (out["stopped"] or "?")
            return out
        except Exception as e:
            return {"ok": False, "answer": "", "steps": [], "stopped": "error",
                    "error": "%s: %s" % (type(e).__name__, e), "ms": int((time.monotonic() - t0) * 1000)}
        finally:
            timer.cancel()

    def _write_report(self, path, sub, st, res):
        lines = ["# 子任务 %s · %s" % (sub.get("id"), sub.get("title") or ""),
                 "", "- 状态：%s" % st.get("status"),
                 "- 目标：%s" % sub.get("goal"),
                 "- 工具：%s" % ", ".join(sub.get("tools") or []),
                 "- 耗时：%d ms" % int(res.get("ms") or 0),
                 "- 监工裁决：%s %s" % (st.get("verdict") or "-", st.get("issue") or ""),
                 "", "## 结论", res.get("answer") or "（无）", "", "## 步骤"]
        for s in st.get("steps") or []:
            mark = "✓" if s.get("ok") else ("…" if s.get("ok") is None else "✗")
            lines.append("- %s %s (%sms) %s" % (mark, s.get("name"), s.get("ms") or 0, s.get("brief") or ""))
        _write_text(path, "\n".join(lines) + "\n")

    def _apply_worker_result(self, sub, attempt, res):
        sid = sub["id"]
        st = self.sub_state[sid]
        with self._lock:
            if st.get("attempt") != attempt:
                return
            st["running"] = False
            st["ended_at"] = time.time()
            st["elapsed_ms"] = int((st["ended_at"] - (st.get("started_at") or st["ended_at"])) * 1000)
            st["phase"] = ""
            timed_out = bool(st.get("_timedout"))
            cancelled = self.cancel_ev.is_set() or bool(st.get("_cancel_req")) \
                or (res.get("stopped") == "cancelled" and not st.get("_steer") and not st.get("_timedout"))
            if cancelled:
                status, err = "cancelled", ""
            elif timed_out:
                status, err = "failed", "子代理超时（%ss）被中止" % self.opts["worker_timeout"]
            elif res.get("ok"):
                status, err = "done", ""
            else:
                status, err = "failed", str(res.get("error") or "执行失败")
            st["status"] = status
            st["error"] = err
            ans = str(res.get("answer") or "").strip()
            st["summary"] = _clip(ans.replace("\r", " ").replace("\n", " "), 260) if ans else \
                ("（%s）" % ("已取消" if status == "cancelled" else (err or status)))
            rp = os.path.join(self.sub_dir, "%s.md" % sid)
            rel = os.path.relpath(rp, self.run_dir).replace("\\", "/")
            try:
                self._write_report(rp, sub, st, res)
                st["report_path"] = rel
            except Exception:
                pass
            self.reports[sid] = {"ok": status == "done", "answer": ans, "steps": res.get("steps") or [],
                                 "stopped": res.get("stopped") or "", "error": err,
                                 "ms": int(res.get("ms") or 0), "status": status,
                                 "title": sub.get("title") or sid, "report_path": rel,
                                 "verdict": st.get("verdict") or "", "rework": st.get("rework", 0)}
        self._log("subtask_done", sid=sid, status=status, verdict=st.get("verdict") or "",
                  ms=st.get("elapsed_ms"), steps=len(st.get("steps") or []),
                  summary=st.get("summary", "")[:200])
        self._sub_emit(sid, force=True)
        self._save()

    # ---------- 3) 监工复核
    def _supervise(self, ids):
        ids = [s for s in ids if s in self.sub_map]
        if not ids or self.cancel_ev.is_set():
            return
        self._wait_if_paused()
        subs = [self.sub_map[s] for s in ids]
        user = build_supervisor_prompt(self.goal, subs, self.reports)
        verdicts, note = {}, ""
        try:
            reply = self._llm([{"role": "system", "content": SUPERVISOR_SYSTEM},
                               {"role": "user", "content": user}], None, label="supervisor")
            raw = parse_json_block(reply.get("content") or "")
            vlist = None
            if isinstance(raw, dict):
                for k in ("verdicts", "items", "results", "subtasks"):
                    if isinstance(raw.get(k), list):
                        vlist = raw[k]
                        break
            elif isinstance(raw, list):
                vlist = raw
            if vlist is None:
                note = "监工输出无法解析，默认放行"
            for row in (vlist or []):
                if not isinstance(row, dict):
                    continue
                sid = str(row.get("id") or row.get("sid") or "").strip()
                v = str(row.get("verdict") or "").strip().lower()
                if v in ("rework", "redo", "retry", "revise"):
                    v = "rework"
                if v not in ("pass", "rework", "fail"):
                    v = "pass"
                if sid in ids:
                    verdicts[sid] = (v, str(row.get("issue") or row.get("reason") or "").strip()[:400])
        except _Cancelled:
            raise
        except Exception as e:
            note = "监工调用失败（%s: %s），默认放行" % (type(e).__name__, e)
        rework_ids = []
        with self._lock:
            for sid in ids:
                v, issue = verdicts.get(sid, ("pass", ""))
                st = self.sub_state[sid]
                if st.get("status") in ("failed", "cancelled"):
                    continue
                st["verdict"] = v
                if v != "pass":
                    st["issue"] = issue
                if v == "rework" and st.get("status") == "done" and st.get("rework", 0) < self.opts["max_rework"]:
                    st["rework"] = st.get("rework", 0) + 1
                    rework_ids.append(sid)
                elif v == "fail" and st.get("status") == "done":
                    st["status"] = "failed"
                    st["error"] = issue or "监工判定为 fail"
                    rep = self.reports.get(sid)
                    if rep:
                        rep["status"] = "failed"
                        rep["ok"] = False
                        rep["error"] = st["error"]
        self._log("supervisor", ids=list(ids), note=note,
                  verdicts={sid: {"verdict": (verdicts.get(sid) or ("pass", ""))[0],
                                  "issue": _clip((verdicts.get(sid) or ("pass", ""))[1], 120)}
                            for sid in ids if sid in verdicts})
        if rework_ids and not self.cancel_ev.is_set():
            with self._lock:
                self.stats["reworks"] += len(rework_ids)
            for sid in rework_ids:
                self._log("rework", sid=sid, issue=self.sub_state[sid].get("issue", "")[:160])
                self._sub_emit(sid, force=True)
            self._save()
            self._run_many(rework_ids)
            with self._lock:
                for sid in rework_ids:
                    st = self.sub_state[sid]
                    if st.get("status") == "done":
                        st["verdict"] = "reworked"
                    rep = self.reports.get(sid)
                    if rep:
                        rep["verdict"] = st.get("verdict", "")
                        rep["rework"] = st.get("rework", 0)
        self._save()

    # ---------- 4) 只读审计
    def _audit(self):
        if self.cancel_ev.is_set():
            raise _Cancelled()
        have = [s for s in self.schemas if self._fn_name(s) in AUDIT_TOOLS]
        # 审计拿到的 report_path 必须是绝对路径：相对路径（subtasks/t2.md）模型会自己乱拼根目录，
        # 实跑里就出现过「报告不存在」的假疑点。manifest/面板仍保留相对路径。
        rp_view = {}
        for _sid, _r in self.reports.items():
            _r2 = dict(_r)
            _rp = str(_r.get("report_path") or "")
            if _rp and not os.path.isabs(_rp):
                _r2["report_path"] = os.path.join(self.run_dir, _rp)
            rp_view[_sid] = _r2
        user = build_auditor_prompt(self.goal, self.subtasks, rp_view, self.stats)
        msgs = [{"role": "system", "content": AUDITOR_SYSTEM}, {"role": "user", "content": user}]
        self.audit = {"status": "running", "verdict": "", "checked": [], "issues": [], "note": "",
                      "ms": 0, "steps": 0}
        self._log("audit_start")
        self._save()
        t0 = time.monotonic()
        steps = []

        def on_ev(kind, kw):
            try:
                if kind == "run":
                    steps.append({"name": kw.get("name"), "ok": None})
                    self.audit["steps"] = len(steps)
                elif kind == "result":
                    for row in reversed(steps):
                        if row.get("name") == kw.get("name") and row.get("ok") is None:
                            row["ok"] = bool(kw.get("ok"))
                            break
            except Exception:
                pass

        def cb(m, tls):
            return self._llm(m, tls, label="audit")

        def deny(n, a=None):
            return {"allowed": False, "rule": "swarm_audit", "detail": "只读审计不允许写/执行"}

        try:
            r = A.run(msgs, cb, tools=have, impls=self.impls, max_steps=int(self.opts["audit_max_steps"]),
                      on_event=on_ev, cancel=self.cancel_ev, ask=deny, budget=float(self.opts["audit_timeout"]),
                      run_kind="swarm_audit", run_title="audit: " + self.goal[:80],
                      model=self.opts.get("model") or "", conversation_id=self.run_id,
                      parent_id=self.runtime_id or self.run_id,
                      runtime_meta={"role": "audit"})
            raw = parse_json_block(r.get("answer") or "")
            if isinstance(raw, dict):
                verdict = str(raw.get("verdict") or "").strip().lower()
                out = {"status": "ok",
                       "verdict": "concerns" if verdict in ("concerns", "fail", "issues", "reject") else "pass",
                       "checked": [str(x)[:200] for x in (raw.get("checked") or [])][:12]
                                  if isinstance(raw.get("checked"), list) else [],
                       "issues": [], "note": str(raw.get("note") or "")[:400],
                       "answer": str(r.get("answer") or "")[:2000]}
                for it in (raw.get("issues") or []) if isinstance(raw.get("issues"), list) else []:
                    if isinstance(it, dict):
                        out["issues"].append({"sid": str(it.get("sid") or it.get("id") or "").strip(),
                                              "issue": str(it.get("issue") or it.get("detail") or "").strip()[:300]})
                    elif isinstance(it, str) and it.strip():
                        out["issues"].append({"sid": "", "issue": it.strip()[:300]})
                out["issues"] = out["issues"][:8]
                if out["issues"] and out["verdict"] == "pass":
                    out["verdict"] = "concerns"
            else:
                _err = str(r.get("error") or "").strip()
                out = {"status": "skipped", "verdict": "", "checked": [], "issues": [],
                       "note": ("审计调用失败：" + _err[:300]) if _err else "审计输出不是 JSON，已跳过",
                       "answer": str(r.get("answer") or "")[:600]}
            out["ms"] = int((time.monotonic() - t0) * 1000)
            out["steps"] = len([x for x in steps if x.get("ok") is not None]) or len(steps)
            out["tool_steps"] = [{"name": x.get("name"), "ok": x.get("ok")} for x in steps[:8]]
            self.audit = out
        except _Cancelled:
            raise
        except Exception as e:
            self.audit = {"status": "skipped", "verdict": "", "checked": [], "issues": [],
                          "note": "审计失败：%s: %s" % (type(e).__name__, e),
                          "ms": int((time.monotonic() - t0) * 1000), "steps": len(steps)}
        reworked, todo = [], []
        with self._lock:
            for it in list(self.audit.get("issues") or []):
                sid = it.get("sid") or ""
                st = self.sub_state.get(sid)
                if not st or st.get("status") != "done" or sid in todo or self.cancel_ev.is_set():
                    continue
                if st.get("audit_rework", 0) >= 1:
                    continue
                st["audit_rework"] = st.get("audit_rework", 0) + 1
                st["rework"] = st.get("rework", 0) + 1
                st["issue"] = ("只读审计发现：" + (it.get("issue") or "")).strip()
                st["verdict"] = "audit_rework"
                reworked.append(sid)
                todo.append(sid)
                self._log("audit_rework", sid=sid, issue=(it.get("issue") or "")[:160])
        if todo:
            with self._lock:
                self.stats["reworks"] += len(todo)
            self._save()
            self._run_many(todo)
            with self._lock:
                for sid in todo:
                    st = self.sub_state[sid]
                    if st.get("status") == "done":
                        st["verdict"] = "audit_reworked"
                    rep = self.reports.get(sid)
                    if rep:
                        rep["verdict"] = st.get("verdict", "")
                        rep["rework"] = st.get("rework", 0)
                self.audit["issues_reworked"] = reworked
        self._log("audit_done", verdict=self.audit.get("verdict"), issues=len(self.audit.get("issues") or []),
                  reworked=reworked, steps=self.audit.get("steps"))
        try:
            _write_json(os.path.join(self.run_dir, "audit.json"), self.audit)
        except Exception:
            pass
        self._save()

    # ---------- 5) 汇总
    def _proj_status(self):
        """汇总/兜底文字里该写的「最终」状态：成功/超时/失败以当前状态为准，否则按子任务完成度推。"""
        if self.status in ("cancelled", "timeout", "failed"):
            return self.status
        if any((self.reports.get(s) or {}).get("status") != "done" for s in self.order):
            return "partial"
        return "done"

    def _synthesize(self, force_fallback=False):
        st = self._proj_status()
        if force_fallback:
            self.final = compose_fallback(self.goal, self.subtasks, self.reports, self.audit, st)
            return
        if not self.subtasks:
            self.final = "蜂群没有产出任何子任务。"
            return
        if not self.opts.get("synthesis_on", True):
            self.final = compose_fallback(self.goal, self.subtasks, self.reports, self.audit, st)
            return
        user = build_synth_prompt(self.goal, self.subtasks, self.reports, self.audit, self.stats, st)
        msgs = [{"role": "system", "content": SYNTH_SYSTEM}, {"role": "user", "content": user}]
        self._log("synthesis_start")
        try:
            reply = self._llm(msgs, None, label="synthesis")
            text = str(reply.get("content") or "").strip()
        except _Cancelled:
            raise
        except Exception as e:
            self._log("synthesis_error", error="%s: %s" % (type(e).__name__, e))
            text = ""
        if len(text) < 20:
            text = compose_fallback(self.goal, self.subtasks, self.reports, self.audit, st)
        self.final = text

    # ---------- 人工监工
    def pause(self):
        self.pause_ev.set()
        self._log("pause")
        self._save()
        return {"ok": True, "run_id": self.run_id, "paused": True}

    def resume(self):
        self.pause_ev.clear()
        self._log("resume")
        self._save()
        return {"ok": True, "run_id": self.run_id, "paused": False}

    def cancel(self):
        self.cancel_ev.set()
        self.pause_ev.clear()
        with self._lock:
            for st in self.sub_state.values():
                if st.get("running"):
                    st["_cancel_req"] = True
                    ev = st.get("cancel_ev")
                    if ev is not None:
                        ev.set()
        self._log("cancel")
        self._save()
        return {"ok": True, "run_id": self.run_id}

    def cancel_sub(self, sid):
        sid = str(sid or "")
        st = self.sub_state.get(sid)
        if not st:
            return {"ok": False, "error": "没有子任务 %s" % sid}
        if st.get("status") not in ("running", "pending"):
            return {"ok": False, "error": "子任务 %s 当前是 %s，不用取消" % (sid, st.get("status"))}
        st["_cancel_req"] = True
        ev = st.get("cancel_ev")
        if ev is not None:
            ev.set()
        if st.get("status") == "pending":
            st["status"] = "cancelled"
            st["summary"] = "（已取消）"
            self.reports[sid] = {"ok": False, "answer": "", "steps": [], "stopped": "cancelled",
                                 "error": "", "ms": 0, "status": "cancelled",
                                 "title": self.sub_map[sid].get("title")}
        self._log("subtask_cancel", sid=sid)
        self._sub_emit(sid, force=True)
        self._save()
        return {"ok": True, "run_id": self.run_id, "sid": sid}

    def steer(self, sid, text):
        sid = str(sid or "")
        text = str(text or "").strip()
        if not text:
            return {"ok": False, "error": "追加指示为空"}
        st = self.sub_state.get(sid)
        if not st:
            return {"ok": False, "error": "没有子任务 %s" % sid}
        with self._lock:
            st.setdefault("notes", []).append(text)
            if st.get("status") == "running":
                st["_steer"] = True
                st["steer_text"] = text
                ev = st.get("cancel_ev")
                if ev is not None:
                    ev.set()
                mode = "interrupt"
            elif st.get("status") == "pending":
                mode = "queued"
            else:
                mode = "ended"
        self._log("steer", sid=sid, mode=mode, text=text[:160])
        self._save()
        if mode == "ended":
            return {"ok": True, "run_id": self.run_id, "sid": sid, "mode": mode,
                    "note": "子任务已结束；要按新指示重做请用重跑"}
        return {"ok": True, "run_id": self.run_id, "sid": sid, "mode": mode}

    def retry_sub(self, sid, note=""):
        sid = str(sid or "")
        note = str(note or "").strip()
        sub = self.sub_map.get(sid)
        if not sub:
            return {"ok": False, "error": "没有子任务 %s" % sid}
        st = self.sub_state.get(sid) or {}
        if st.get("running"):
            return {"ok": False, "error": "子任务 %s 正在跑，先取消或等它结束" % sid}
        if st.get("retrying"):
            return {"ok": False, "error": "子任务 %s 已在重跑" % sid}
        with self._lock:
            st["retrying"] = True
            if note:
                st["issue"] = note
            was_final = self.status not in ACTIVE_STATUSES
            prev_status = self.status
            if was_final:
                self.status = "synthesizing"
                self.cancel_ev.clear()
                self.pause_ev.clear()

        def _job():
            try:
                self._log("retry", sid=sid, text=note[:160])
                self._worker_job(sub)
                if was_final:
                    self._synthesize()
                    bad = [s for s in self.order if (self.reports.get(s) or {}).get("status") != "done"]
                    self._finish("partial" if bad else "done")
                else:
                    self._save()
            except Exception as e:
                self._log("retry_error", sid=sid, error="%s: %s" % (type(e).__name__, e))
                if was_final:
                    try:
                        self._finish(prev_status if prev_status in FINAL_STATUSES else "partial")
                    except Exception:
                        pass
            finally:
                with self._lock:
                    st["retrying"] = False

        threading.Thread(target=_job, daemon=True, name="dfy-swarm-retry-%s" % sid).start()
        return {"ok": True, "run_id": self.run_id, "sid": sid}


# ---------------------------------------------------------------- 模块级注册表 / 接口

def start(goal, chat, impls=None, ask=None, schemas=None, opts=None,
          on_event=None, data_dir=None, run_id=None):
    sw = Swarm(goal, chat, impls=impls, ask=ask, schemas=schemas, opts=opts,
               on_event=on_event, data_dir=data_dir, run_id=run_id)
    with _RUNS_LOCK:
        _RUNS[sw.run_id] = sw
        if len(_RUNS) > 30:
            old = sorted(_RUNS.values(), key=lambda x: x.created_at)
            for x in old[:len(_RUNS) - 30]:
                if x.status in FINAL_STATUSES and not (x.thread and x.thread.is_alive()):
                    _RUNS.pop(x.run_id, None)
    sw.start()
    return sw


def get(run_id):
    with _RUNS_LOCK:
        return _RUNS.get(str(run_id or ""))


def snapshot(run_id):
    rid = str(run_id or "")
    if not rid:
        return None
    sw = get(rid)
    if sw is not None:
        return sw.snapshot()
    p = os.path.join(_swarm_dir(), "runs", rid, "manifest.json")
    man = _read_json(p)
    if not isinstance(man, dict):
        return None
    man["live"] = False
    man["paused"] = False
    return man


def list_runs(limit=20):
    idx = _load_index()
    with _RUNS_LOCK:
        live = dict(_RUNS)
    out, seen = [], set()
    for e in idx:
        if not isinstance(e, dict):
            continue
        rid = e.get("run_id")
        sw = live.get(rid)
        if sw is not None:
            out.append(_index_entry(sw.snapshot(), live=True))
        else:
            out.append(dict(e, live=False))
        seen.add(rid)
    for rid, sw in live.items():
        if rid not in seen:
            out.append(_index_entry(sw.snapshot(), live=True))
    out.sort(key=lambda x: x.get("created_at") or 0, reverse=True)
    return out[:max(1, int(limit or 20))]


def wait(run_id, timeout=90.0, poll=0.25):
    t0 = time.monotonic()
    while True:
        snap = snapshot(run_id)
        if snap is None:
            return None
        if snap.get("status") not in ACTIVE_STATUSES:
            return snap
        if (time.monotonic() - t0) >= float(timeout):
            return snap
        time.sleep(poll)


def cancel(run_id):
    sw = get(run_id)
    return sw.cancel() if sw else {"ok": False, "error": "该任务不在运行中"}


def pause(run_id):
    sw = get(run_id)
    return sw.pause() if sw else {"ok": False, "error": "该任务不在运行中"}


def resume(run_id):
    sw = get(run_id)
    return sw.resume() if sw else {"ok": False, "error": "该任务不在运行中"}


def cancel_sub(run_id, sid):
    sw = get(run_id)
    return sw.cancel_sub(sid) if sw else {"ok": False, "error": "该任务不在运行中"}


def steer(run_id, sid, text):
    sw = get(run_id)
    return sw.steer(sid, text) if sw else {"ok": False, "error": "该任务不在运行中"}


def retry_sub(run_id, sid, note=""):
    sw = get(run_id)
    return sw.retry_sub(sid, note) if sw else {"ok": False, "error": "该任务不在运行中（重启前的旧任务只能看）"}


# ---------------------------------------------------------------- 自检

def _selftest():
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="swarm_st_")
    old_data = os.environ.get("DFY_DATA_DIR")
    os.environ["DFY_DATA_DIR"] = tmp
    checks = []

    def ck(name, cond, detail=None):
        checks.append(bool(cond))
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:300])))

    try:
        # 1) JSON 提取
        ck("parse fenced", parse_json_block('前言\n```json\n{"a": 1, "b": [1, 2,]}\n```\n后记') == {"a": 1, "b": [1, 2]})
        ck("parse prose-wrapped", parse_json_block('好的：{"subtasks":[{"id":"t1"}]} 完毕') == {"subtasks": [{"id": "t1"}]})
        ck("parse bad -> None", parse_json_block("就是一段普通文字") is None)

        # 2) 规划清洗
        allowed = list(READ_TOOLS)
        raw = {"subtasks": [
            {"id": "t2", "title": "依赖后置", "goal": "基于 t1 的结论做 B", "tools": ["read_file", "rm_rf"], "depends_on": ["t1", "t1", "ghost"]},
            {"id": "t1", "title": "先查", "goal": "查 A", "tools": "read_file list_dir"},
            {"id": "t1", "title": "重名", "goal": "再来一个 A", "tools": []},
            {"goal": "缺 id 的C"},
            "纯字符串子任务",
            {"title": "", "goal": "   "},
        ]}
        subs, warns = normalize_plan(raw, "总目标", allowed, max_n=6)
        ids = [x["id"] for x in subs]
        ck("normalize ids unique & topo", ids == ["t1", "t1_2", "t3", "t4", "t2"], ids)
        d2 = [x for x in subs if x["id"] == "t2"][0]
        ck("normalize deps cleaned & tools intersected", d2["depends_on"] == ["t1"] and d2["tools"] == ["read_file"], d2)
        ck("normalize default read tools when empty",
           subs[1]["tools"] == [t for t in READ_TOOLS if t in allowed][:3], subs[1])
        ck("normalize string item accepted", any(x["goal"] == "纯字符串子任务" for x in subs), subs)
        ck("normalize empty goal skipped", len(subs) == 5 and all(x["goal"].strip() for x in subs), subs)
        subs2, w2 = normalize_plan({"subtasks": [{"id": "t%d" % i, "goal": "任务%d" % i, "depends_on": []} for i in range(1, 9)]},
                                   "g", allowed, max_n=6)
        ck("normalize max_n trim", len(subs2) == 6, len(subs2))
        # 环
        subs3, w3 = normalize_plan({"subtasks": [
            {"id": "a", "goal": "A", "depends_on": ["b"]},
            {"id": "b", "goal": "B", "depends_on": ["a"]}]}, "g", allowed, max_n=6)
        ids3 = [x["id"] for x in subs3]
        dep_ok = all(d in ids3[:i] for i, x in enumerate(subs3) for d in x["depends_on"])
        ck("normalize cycle broken (deps point backwards only)", len(subs3) == 2 and dep_ok, (ids3, subs3))

        # 3) 拓扑分层
        plan = [{"id": "t1", "depends_on": []}, {"id": "t2", "depends_on": []},
                {"id": "t3", "depends_on": ["t1", "t2"]}, {"id": "t4", "depends_on": ["t3"]}]
        ck("topo waves", topo_waves(plan) == [["t1", "t2"], ["t3"], ["t4"]], topo_waves(plan))

        # 4) 提示词/兜底
        pr = build_worker_prompt({"id": "t3", "title": "整合", "goal": "G", "deliverable": "D", "depends_on": ["t1"]},
                                 "总目标", {"t1": {"status": "done", "answer": "上游A", "title": "查A"}},
                                 note="补充", issue="请核验数字")
        ck("worker prompt sections", all(k in pr for k in ("【总目标】", "【你的子任务】", "上游A", "请核验数字", "补充")))

        # 5) 假模型端到端：规划 2 件并行 + 监工 + 审计 + 汇总
        schema = [s for s in T.schemas() if Swarm._fn_name(s) in ("read_file", "list_dir", "web_search")]
        seen = {"worker_prompts": [], "supervisor": 0, "audit_tools": None, "audit_steps": 0}

        def fake_chat(msgs, tools=None):
            sys_txt = str(msgs[0].get("content") or "")
            if "【蜂群规划器】" in sys_txt:
                return {"role": "assistant", "content": '```json\n{"subtasks":[' +
                        '{"id":"t1","title":"查A","goal":"读A","tools":["read_file"],"depends_on":[]},' +
                        '{"id":"t2","title":"查B","goal":"读B","tools":["read_file"],"depends_on":[]},' +
                        '{"id":"t3","title":"汇总","goal":"合并","tools":[],"depends_on":["t1","t2"]}]}\n```'}
            if "【蜂群子代理】" in sys_txt:
                seen["worker_prompts"].append(str(msgs[1].get("content") or ""))
                if "【监工/审计修改要求】" in str(msgs[1].get("content") or ""):
                    return {"role": "assistant", "content": "已按要求重做：" + str(msgs[1]["content"])[:40]}
                return {"role": "assistant", "content": "子代理结论：完成（来自假模型）"}
            if "【蜂群监工】" in sys_txt:
                seen["supervisor"] += 1
                return {"role": "assistant", "content": json.dumps({"verdicts": [
                    {"id": "t1", "verdict": "pass", "issue": ""},
                    {"id": "t2", "verdict": "pass", "issue": ""},
                    {"id": "t3", "verdict": "pass", "issue": ""}]})}
            if "【蜂群只读审计】" in sys_txt:
                seen["audit_tools"] = [Swarm._fn_name(s) for s in (tools or [])]
                return {"role": "assistant", "content": json.dumps({"verdict": "pass", "checked": ["x"], "issues": [], "note": ""})}
            if "【蜂群汇总器】" in sys_txt:
                return {"role": "assistant", "content": "## 结论\n完成。\n## 各子任务结果\n- t1 t2 t3\n## 审计与分歧\n无\n## 未解决 / 风险\n无"}
            return {"role": "assistant", "content": "?"}

        impls = {"read_file": lambda a: "内容", "list_dir": lambda a: "x", "web_search": lambda a: "hits"}
        events = []
        sw = Swarm("测试总目标", fake_chat, impls=impls, schemas=schema,
                   opts={"worker_timeout": 30, "run_timeout": 60, "audit_timeout": 30},
                   on_event=lambda k, p: events.append(k))
        sw.run()
        snap = sw.snapshot()
        sts = {s["id"]: s["status"] for s in snap["subtasks"]}
        ck("e2e status done & all subtasks done", snap["status"] == "done" and sts == {"t1": "done", "t2": "done", "t3": "done"}, (snap["status"], sts))
        ck("e2e waves & final 4 sections", snap["waves"] == [["t1", "t2"], ["t3"]]
           and all(h in sw.final for h in ("## 结论", "## 各子任务结果", "## 审计与分歧", "## 未解决 / 风险")), sw.final[:200])
        ck("e2e files on disk", all(os.path.exists(p) for p in (
            sw.manifest_path, os.path.join(sw.run_dir, "plan.json"), os.path.join(sw.run_dir, "final.md"),
            os.path.join(sw.run_dir, "audit.json"), os.path.join(sw.sub_dir, "t1.md"))))
        ck("e2e t3 prompt got upstream results", any("上游A" not in p and "子代理结论" in p and "【上游子任务结果" in p
                                                    for p in seen["worker_prompts"]))
        ck("e2e auditor restricted to read-only audit tools", seen["audit_tools"] is not None and
           set(seen["audit_tools"]) <= set(AUDIT_TOOLS), seen["audit_tools"])
        ck("e2e index updated", any(x.get("run_id") == sw.run_id for x in list_runs()))
        ck("e2e timeline has plan/wave/supervisor/audit/done", all(any(e == k for e in events) for k in
           ("plan", "wave", "subtask_done", "supervisor", "audit_done", "done")))
    except Exception:
        import traceback
        traceback.print_exc()
        checks.append(False)
    finally:
        if old_data is None:
            os.environ.pop("DFY_DATA_DIR", None)
        else:
            os.environ["DFY_DATA_DIR"] = old_data
        shutil.rmtree(tmp, ignore_errors=True)
    ok = sum(1 for c in checks if c)
    print("SELFTEST %s (%d/%d)" % ("PASS" if ok == len(checks) and checks else "FAIL", ok, len(checks)))
    return 0 if ok == len(checks) and checks else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("usage: python dfy_swarm.py --selftest")