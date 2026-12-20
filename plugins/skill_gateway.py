# -*- coding: utf-8 -*-
"""大肥鱼 · 技能网关（skill_gateway）— 骨架实现

定位
----
把 SKILL.md 型技能从"常驻 system prompt 的长文"改成"按需拉取的说明书"。
本文件只负责三件事：目录卡、按需读取、隔离执行的调度口；真正的推理交给宿主注入的 runner。

安全约定（重要）
----------------
1. setup() 不做任何有副作用的注册：只扫描 + 建内存目录，加载失败也不影响主程序启动。
2. 没有任何技能目录时，插件静默空转，等价于"没装"。
3. 所有落盘只写 `.dfy-tmp\skills\`，不碰用户文件。
4. 不改 dfy_tools.py、不改前端；工具的正式注册由宿主按 《大肥鱼Skill融合方案》4.2 节接入。

用法
----
    # 自检（不启动主程序，只验证扫描与截断逻辑）
    python plugins\\skill_gateway.py --selftest

宿主接入点（下一步，P0）
------------------------
    from plugins import skill_gateway as gw
    gw.setup(ctx)                       # 已在加载器里调用
    gw.cards_text()                     # 拼进 system 的 skills 段（≤25 token/条）
    gw.skill_open("office-docx")        # 返回 {ok, path, head, tok_full, spilled}
    gw.set_runner(fn)                   # fn(id, task) -> str，宿主注入 agent 循环
    gw.skill_run("office-docx", task)   # 进子代理执行，只回摘要
"""

from __future__ import print_function

import io
import json
import os
import re
import time

PLUGIN_ID = "skill_gateway"
PLUGIN_NAME = "技能网关"
PLUGIN_ICON = "\U0001F9E9"
PLUGIN_VERSION = "0.1.0"
DEPENDS = []
ISOLATION = "thread"

CONFIG_SCHEMA = {
    "roots": {"type": "list", "default": [r"G:\dafeiyu_v2\skills"], "desc": "技能根目录"},
    # 800 是拿实测换来的：技能正文多在 500~750 token，2000 的门槛等于"全文进主对话"。
    "max_open_tokens": {"type": "int", "default": 800, "desc": "单次读取上限（超了落盘只回头部）"},
    # 25 太紧：中文一句"什么时候用"就要 25~40 字，最后一条会被省略号切掉（实测 office-xlsx）。
    "card_budget": {"type": "int", "default": 40, "desc": "每条目录卡 token 预算"},
    # 分层开关：默认关闭（0）。打开后 card_hot 里的技能用 card_budget，其余用 card_low_budget。
    # 关着是有意的——没有调用数据就切预算，会把低频但关键的技能裁成看不懂的半句。
    "card_low_budget": {"type": "int", "default": 0, "desc": "低频技能的卡片预算（0=不分层）"},
    "card_hot": {"type": "list", "default": [], "desc": "高频技能 id（分层时保留全预算）"},
    "stats_path": {"type": "str", "default": r"G:\dafeiyu_v2\data\skill_stats.jsonl",
                   "desc": "调用计数（给验收探针读）"},
    # 目录卡形态：full=15 条全列（256 token，模型自己判断用哪个）；
    # brief=一行总述（约 65 token），具体靠 skill(list) 自助查。触发靠 trigger_* 规则。
    "cards_mode": {"type": "str", "default": "brief", "desc": "full / brief"},
    "triggers_path": {"type": "str", "default": r"G:\dafeiyu_v2\data\skill_triggers.json",
                      "desc": "触发规则覆盖表（插件自带的 SKILL.md 会被同步覆盖，规则放这更稳）"},
}

SKILL_DIRNAME = "skills"
CARD_RE = re.compile(r"^(?P<id>[A-Za-z0-9_\-]+)\s*:\s*(?P<when>.+)$")

_state = {
    "ctx": None,
    "roots": list(CONFIG_SCHEMA["roots"]["default"]),
    "max_open_tokens": CONFIG_SCHEMA["max_open_tokens"]["default"],
    "card_budget": CONFIG_SCHEMA["card_budget"]["default"],
    "card_low_budget": CONFIG_SCHEMA["card_low_budget"]["default"],
    "card_hot": list(CONFIG_SCHEMA["card_hot"]["default"]),
    "stats_path": CONFIG_SCHEMA["stats_path"]["default"],
    "cards_mode": CONFIG_SCHEMA["cards_mode"]["default"],
    "triggers_path": CONFIG_SCHEMA["triggers_path"]["default"],
    "triggers": {},       # id -> {ext:[], re:[], prio:int}，只存内存，不进 prompt
    "catalog": {},        # id -> meta
    "runner": None,
    "handlers": {},       # sid -> fn(task)->str：确定性代码实现的技能（不经 LLM 子代理）
    "spill_dir": None,
    "calls": 0,
    "opens": 0,
    "runs": 0,
    "errors": 0,
    "last_scan": 0.0,
}


# ----------------------------------------------------------------- 工具函数

def _est_tokens(text):
    if not text:
        return 0
    cjk = sum(1 for ch in text if ord(ch) >= 128)
    return int(round(cjk + (len(text) - cjk) / 4.0))


def _read(path, limit=None):
    try:
        with io.open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(limit) if limit else f.read()
    except Exception:
        return ""


FRONT_KEYS = ("name", "description", "when_to_use", "requires", "level", "allowed-tools",
              "trigger_ext", "trigger_re", "priority")


def _frontmatter(text):
    """读 front matter。支持 YAML 块标量（`description: >` 那种折行写法）。

    插件自带的技能基本都这么写（openviking 五个全是），旧实现只取冒号右边，
    description 会变成字面量 ">"，目录卡就成了一条纯噪声。
    """
    meta = {}
    if not text.startswith("---"):
        return meta
    end = text.find("\n---", 3)
    if end == -1:
        return meta
    key, buf = "", []

    def _flush():
        nonlocal key, buf
        if key and buf:
            meta[key] = " ".join(x.strip() for x in buf).strip()
        key, buf = "", []

    for line in text[3:end].splitlines():
        if key:                                  # 块标量续行：缩进或空行都算正文
            if not line.strip() or line[:1] in (" ", "\t"):
                buf.append(line.strip())
                continue
            _flush()
        if ":" in line and not line.strip().startswith("#"):
            k, v = line.split(":", 1)
            k = k.strip().lower()
            v = v.strip().strip('"').strip("'")
            if k not in FRONT_KEYS or not v:
                continue
            if v in (">", "|", ">-", "|-", ">+", "|+"):
                key, buf = k, []
            else:
                meta[k] = v
    _flush()
    return meta


# ----------------------------------------------------------------- 扫描

def _clip_tokens(text, cap):
    """按 token 截断，不按行数。40 行可能是 250 token，也可能是 1474（实测 archify）。"""
    if _est_tokens(text) <= cap:
        return text
    out, used = [], 0
    for ln in text.splitlines():
        cost = _est_tokens(ln) + 1
        if used + cost > cap:
            break
        out.append(ln)
        used += cost
    return "\n".join(out) + "\n…（已按 %d token 截断）" % cap


def _log(kind, sid, ok):
    """调用计数，给验收探针读失败率用。任何异常都吞掉，绝不影响主流程。"""
    try:
        path = _state.get("stats_path")
        if not path:
            return
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        if os.path.isfile(path) and os.path.getsize(path) > 512 * 1024:
            with io.open(path, "r", encoding="utf-8", errors="replace") as f:
                keep = f.readlines()[-400:]
            with io.open(path, "w", encoding="utf-8") as f:
                f.writelines(keep)
        rec = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "k": kind, "id": sid, "ok": bool(ok)}
        with io.open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def scan(roots=None):
    """扫技能目录，建目录。返回 {id: meta}，不抛异常。"""
    roots = roots if roots is not None else _state["roots"]
    catalog = {}
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            if dirpath.count(os.sep) - root.count(os.sep) > 4:
                dirnames[:] = []
                continue
            for fn in filenames:
                if fn.upper() != "SKILL.MD":
                    continue
                path = os.path.join(dirpath, fn)
                head = _read(path, 4000)
                meta = _frontmatter(head)
                sid = meta.get("name") or os.path.basename(dirpath)
                meta.update({
                    "id": sid,
                    "path": path,
                    "desc": meta.get("description", ""),
                    "when": meta.get("when_to_use", ""),
                    "tok_full": _est_tokens(_read(path)),
                    "tok_head": _est_tokens(meta.get("description", "")) + 20,
                })
                catalog[sid] = meta
    _state["catalog"] = catalog
    _state["last_scan"] = time.time()
    try:
        _load_triggers()
    except Exception:
        _state["triggers"] = {}
    return catalog


# ----------------------------------------------------------------- 触发（不进 prompt）

def _parse_list(v):
    """`[".xlsx", ".csv"]` 这种内联列表 → python list。"""
    v = (v or "").strip().strip("[]")
    return [x.strip().strip('"').strip("'") for x in v.split(",") if x.strip()]


def _load_triggers():
    """两处来源：SKILL.md 的 trigger_*，以及 data\\skill_triggers.json 覆盖表。

    覆盖表优先——插件自带的 SKILL.md 会被 sync_skills 同步覆盖，规则写在那边会丢。
    整张表只放内存，一个字都不进 prompt：命中时才由宿主取一行提示。
    """
    trig = {}
    for sid, m in _state["catalog"].items():
        ext = [e.lower() for e in _parse_list(m.get("trigger_ext"))]
        rx = _parse_list(m.get("trigger_re"))
        try:
            prio = int(str(m.get("priority") or 0))
        except Exception:
            prio = 0
        if ext or rx:
            trig[sid] = {"ext": ext, "re": rx, "prio": prio}
    p = _state.get("triggers_path")
    try:
        if p and os.path.isfile(p):
            data = json.loads(_read(p) or "{}") or {}
            for sid, v in data.items():
                if not isinstance(v, dict) or sid.startswith("_"):
                    continue
                trig[sid] = {"ext": [str(e).lower() for e in (v.get("ext") or [])],
                             "re": [str(x) for x in (v.get("re") or [])],
                             "prio": int(v.get("prio") or 0)}
    except Exception:
        pass
    _state["triggers"] = trig
    return trig


def match(text, limit=2):
    """按规则判定这轮像哪个技能的活。返回 [{id, why}]，最多 limit 个。

    只在有把握时命中（扩展名优先于正则）；没命中就返回空，不会瞎派。
    """
    t = str(text or "")
    low = t.lower()
    hits = []
    for sid, r in (_state.get("triggers") or {}).items():
        if sid not in _state["catalog"]:
            continue
        why, score = "", r.get("prio", 0)
        for e in r.get("ext") or []:
            if not e:
                continue
            # 带点或不带点都算：用户常写「这份 docx」而不带扩展名的点
            if e in low or (e.startswith(".") and e.lstrip(".") in low):
                why, score = e, score + 100          # 扩展名是硬证据，压过关键词
                break
        if not why:
            for pat in r.get("re") or []:
                try:
                    if re.search(pat, t, re.I):
                        why = pat
                        break
                except Exception:
                    continue
        if why:
            hits.append((score, sid, why))
    hits.sort(key=lambda x: -x[0])
    return [{"id": s, "why": w} for _, s, w in hits[:max(1, limit)]]


def hint_text(text):
    """命中时给宿主的一行提示（约 35 token）。没命中返回空串——这轮就一个 token 都不加。"""
    hits = match(text)
    if not hits:
        return ""
    if len(hits) == 1:
        h = hits[0]
        return '【命中】这句像 %s 的活（依据「%s」）。动手就走 skill_run(id="%s", task=...)，先 skill(open) 看流程。' % (
            h["id"], h["why"], h["id"])
    return "【命中】可能是 %s 的活，先 skill(open) 对一下再 skill_run。" % " / ".join(h["id"] for h in hits)


# ----------------------------------------------------------------- L0 直派（模型完全不参与）

AUTORUN_EXT = ((".xlsx", "office-xlsx"), (".csv", "office-xlsx"),
               (".docx", "office-docx"), (".pptx", "office-pptx"),
               (".pdf", "office-export-pdf"))
# 只在这些"明确要动手"的说法下直派；纯提问（看看/是什么/有什么问题）一律不抢
AUTORUN_VERB = re.compile(
    r"转(成|为|换)?\s*(pdf|word|excel|表格|文档)|导出|汇总|合并|拆分|排版|提取|填充|重算|刷新公式|"
    r"生成|做成|做一份|做一个|套模板|批量|替换|改格式|加水印", re.I)
AUTORUN_BLOCK = re.compile(
    r"别用技能|不用技能|不要用技能|直接说|帮我看看|看一下|看一眼|是什么|有什么(问题|坑|风险)|"
    r"分析|解读|翻译|讲讲|聊聊|总结一下内容|这文件讲", re.I)


def autoroute(text):
    """L0：有明确文件 + 明确动手说法时才直派。返回 {id, why, ext} 或 None。

    宁可漏派（退回 L1 由模型决定），也不要抢了"帮我看看这份合同有什么坑"这种活。
    """
    t = str(text or "")
    if not t or AUTORUN_BLOCK.search(t) or not AUTORUN_VERB.search(t):
        return None
    low = t.lower()
    for ext, sid in AUTORUN_EXT:
        if ext in low and sid in _state["catalog"]:
            return {"id": sid, "why": "扩展名 %s + 动手说法" % ext, "ext": ext}
    return None


def cards():
    """目录卡：每条 id + 一句触发语，控制在预算内。

    分层默认关闭（card_low_budget=0）。打开后只有 card_hot 里的技能用全预算，
    其余压到 card_low_budget 字——没有调用数据就切预算，容易把关键技能裁成半句。
    """
    budget = _state.get("card_budget") or 40
    low = _state.get("card_low_budget") or 0
    hot = set(_state.get("card_hot") or [])
    out = []
    for sid in sorted(_state["catalog"]):
        m = _state["catalog"][sid]
        when = (m.get("when") or m.get("desc") or "").replace("\n", " ").strip()
        b = budget if (not low or sid in hot) else low
        if len(when) > b:
            when = when[:b] + "…"
        out.append({"id": sid, "when": when, "tok": _est_tokens(sid + when)})
    return out


def cards_text():
    """可直接拼进 system 的一段文本（命中前只有这一段常驻）。没有技能时返回空串，不占上下文。

    brief 模式只留一行总述（约 65 token），具体目录靠 skill(list) 现查；
    这轮像哪个技能的活，由宿主调 hint_text() 单独补一行。
    """
    if not _state["catalog"]:
        return ""
    mode = str(_state.get("cards_mode") or "brief").lower()
    if mode == "brief":
        return ("【技能】现有 %d 个技能（office 文档 / 记忆 / 插件市场 等）。"
                "查目录用 skill(list)，取说明书 skill(open)，动手用 skill_run。" % len(_state["catalog"]))
    lines = ["【可用技能目录｜要按固定流程干某类活时：先 skill(open) 取说明书，要落地执行就 skill_run；"
             "临时产物统一写到 G:\\dafeiyu_v2\\data\\.dfy-tmp】"]
    for c in cards():
        lines.append("- %s：%s" % (c["id"], c["when"]))
    return "\n".join(lines)


def skill_list():
    return {"ok": True, "count": len(_state["catalog"]),
            "cards": cards(), "tok_est": sum(c["tok"] for c in cards())}


# ----------------------------------------------------------------- 按需读取

def _spill_dir():
    if _state["spill_dir"]:
        return _state["spill_dir"]
    base = os.path.join(os.environ.get("TEMP") or os.getcwd(), "dfy-skills")
    try:
        if not os.path.isdir(base):
            os.makedirs(base)
    except Exception:
        base = os.getcwd()
    _state["spill_dir"] = base
    return base


def skill_open(sid, max_tokens=None):
    """读说明书。超预算则落盘，只回前 40 行 + 路径。"""
    _state["opens"] += 1
    m = _state["catalog"].get(sid)
    if not m:
        _state["errors"] += 1
        return {"ok": False, "error": "没有这个技能：%s（先 skill(list)）" % sid}
    text = _read(m["path"])
    tok = _est_tokens(text)
    limit = max_tokens or _state["max_open_tokens"]
    next_hint = "要落地执行就把任务交给 skill_run(id, task)，别把步骤搬进主对话"
    if tok <= limit:
        _log("open", sid, True)
        return {"ok": True, "id": sid, "path": m["path"], "tok_full": tok,
                "spilled": False, "full": text, "next": next_hint}
    # 超预算：全文落盘；回来的头部按 token 封顶（不按行，40 行可能是 1400 token）
    try:
        dst = os.path.join(_spill_dir(), "%s-%s.md" % (sid, time.strftime("%H%M%S")))
        with io.open(dst, "w", encoding="utf-8") as f:
            f.write(text)
    except Exception as e:
        _state["errors"] += 1
        _log("open", sid, False)
        return {"ok": False, "error": "落盘失败：%r" % e}
    head = _clip_tokens(text, min(300, limit))
    _log("open", sid, True)
    return {"ok": True, "id": sid, "path": m["path"], "tok_full": tok,
            "spilled": True, "spill": dst, "head": head,
            "note": "全文 %d token 已落盘，需要细节请按行 read %s" % (tok, dst)}


# ----------------------------------------------------------------- 隔离执行

def set_runner(fn):
    """宿主注入：fn(skill_id, task) -> str。不注入则 skill_run 直接拒绝。"""
    _state["runner"] = fn
    return True


def set_handler(sid, fn):
    """给某个技能挂确定性执行体 fn(task)->str；skill_run 优先走它（不经 LLM 子代理）。

    适用于流程固定、需要多次模型调用/严格预算控制的技能（如 novel-rolecard 小说转角色卡）。
    """
    if not sid or not callable(fn):
        return False
    _state.setdefault("handlers", {})[str(sid)] = fn
    return True


def clear_handler(sid):
    try:
        (_state.get("handlers") or {}).pop(str(sid), None)
        return True
    except Exception:
        return False


def _run_result(sid, text, ok=True):
    lines = [ln for ln in text.splitlines() if ln.strip()][:5]
    summary = "\n".join(lines)[:800]
    _log("run", sid, bool(ok))
    out = {"ok": bool(ok), "id": sid, "summary": summary or "跑完了但没有产出",
           "tok": _est_tokens(summary), "truncated": len(text) > 800}
    if not ok:
        out["error"] = summary[:300]
    return out


def skill_run(sid, task):
    """在隔离执行体里跑；只回摘要，不回中间步骤。"""
    _state["runs"] += 1
    if sid not in _state["catalog"]:
        _state["errors"] += 1
        _log("run", sid, False)
        return {"ok": False, "error": "没有这个技能：%s" % sid}
    h = (_state.get("handlers") or {}).get(sid)
    if h is not None:
        try:
            result = h(task)
        except Exception as e:
            _state["errors"] += 1
            _log("run", sid, False)
            return {"ok": False, "id": sid, "error": "执行失败：%r" % e}
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        ok = not text.startswith(("角色卡生成失败", "没在任务里找到"))
        if not ok:
            _state["errors"] += 1
        r = _run_result(sid, text, ok)
        r["handler"] = True
        return r
    if not _state["runner"]:
        _state["errors"] += 1
        _log("run", sid, False)
        return {"ok": False, "error": "runner 未注入（宿主还没接子代理），本次不执行",
                "hint": "先接 core.subagents.AgentTeam.delegate"}
    try:
        result = _state["runner"](sid, task)
    except Exception as e:
        _state["errors"] += 1
        _log("run", sid, False)
        return {"ok": False, "error": "执行失败：%r" % e}
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    return _run_result(sid, text, True)


# ----------------------------------------------------------------- 插件契约

def setup(ctx):
    """加载器调用。刻意保持无副作用：只扫描，不注册工具、不改 prompt。"""
    _state["ctx"] = ctx
    # 允许宿主通过 ctx 覆盖配置（有就用，没有就吃默认）
    for key in ("roots", "max_open_tokens", "card_budget",
                "card_low_budget", "card_hot", "stats_path",
                "cards_mode", "triggers_path"):
        try:
            val = getattr(ctx, key, None)
            if val:
                _state[key] = val
        except Exception:
            pass
    try:
        scan()
    except Exception as e:
        _state["errors"] += 1
        print("[skill_gateway] 扫描失败（已忽略，不影响启动）：%r" % e)
    return {"id": PLUGIN_ID, "skills": len(_state["catalog"])}


def apis():
    return [skill_list, skill_open, skill_run, cards_text, hint_text, autoroute]


def shutdown():
    _state["runner"] = None
    _state["handlers"] = {}
    _state["catalog"] = {}


def status():
    return {"id": PLUGIN_ID, "version": PLUGIN_VERSION,
            "skills": len(_state["catalog"]),
            "opens": _state["opens"], "runs": _state["runs"],
            "errors": _state["errors"],
            "runner": bool(_state["runner"]),
            "handlers": sorted((_state.get("handlers") or {}).keys())}


# ----------------------------------------------------------------- 自检

def _selftest():
    print("== skill_gateway selftest ==")
    _state["stats_path"] = os.path.join(_spill_dir(), "selftest-stats.jsonl")   # 别污染真实计数
    demo = os.path.join(_spill_dir(), "demo-skill", "SKILL.md")
    if not os.path.isdir(os.path.dirname(demo)):
        os.makedirs(os.path.dirname(demo))
    with io.open(demo, "w", encoding="utf-8") as f:
        f.write("---\nname: demo\ndescription: 演示用技能\nwhen_to_use: 说\"演示\"时\n"
                "trigger_re: 演示|demo\n---\n\n")
        f.write("\n".join("正文第 %d 行" % i for i in range(1, 201)))
    roots = [os.path.dirname(os.path.dirname(demo))]
    cat = scan(roots)
    assert "demo" in cat, cat
    print("scan ok: %s" % list(cat))
    print("card: %s" % cards_text())
    print("match('把 demo 跑一下'): %s" % match("把 demo 跑一下"))
    assert match("把 demo 跑一下"), "触发规则没生效"
    print("hint 空串检查：%r" % hint_text("今天天气怎么样"))
    r = skill_open("demo", max_tokens=100)
    print("open: ok=%s spilled=%s tok=%s" % (r["ok"], r.get("spilled"), r.get("tok_full")))
    assert r["ok"] and r["spilled"], r
    print("run without runner: %s" % skill_run("demo", "x"))
    set_runner(lambda sid, task: "第一行结论\n路径 G:\\x\\y.docx\n")
    print("run with runner: %s" % skill_run("demo", "x"))
    print("status: %s" % status())
    print("== selftest passed ==")
    return 0


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("skill_gateway %s（用 --selftest 自检；正常由插件加载器 setup 调用）" % PLUGIN_VERSION)
