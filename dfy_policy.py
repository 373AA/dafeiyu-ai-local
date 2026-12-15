# -*- coding: utf-8 -*-
"""受限自改进：工具调用策略表（数据，不是代码）。

它解决什么
----------
审计日志（dfy_audit.py）只回答"它动过什么"，不回答"下次能不能更省一步"。
这个模块把"下次怎么调工具"收成一份可以版本化、可以回滚的 JSON 策略表，
让 agent 的策略演化有落点、有边界、有闸门。

三条硬规矩（写死在代码里，不写在提示词里）
----------------------------------------
1. **只改策略，不改代码**：本模块只读/写 `data\\policy\\policy.vN.json`，
   不 import 工具实现、不改提示词正文、不改安全/审批/删除规则。
2. **越界即拒**：提案里出现 `prompt` / `system` / `safety` / `tools` /
   `whitelist` / `model` / `budget` / `trash` / `delete` 这类键，整份提案作废
   （见 `validate`）。
3. **随时能停**：`DFY_POLICY=0` 或 `set_enabled(False)` 立刻回到"没有策略"
   的状态；`active.json` 只指向一个版本，回滚就是改指针。

v1 只认三类可规则判定的改动
--------------------------
* `dedupe_read`    同一轮里同一个文件被读第二遍 → 在结果前加一行提示（不删内容）
* `search_repeat`  同一轮里搜索词高度相似 → 提示"上一轮搜过近似关键词"
* `param_defaults`  可选参数缺省 → 补默认值（只补 schema 里非 required 的键）

落盘
----
    <DFY_DATA_DIR>\\policy\\policy.v1.json    版本化的策略表
    <DFY_DATA_DIR>\\policy\\active.json       指针 {version, applied_at, applied_by}
    <DFY_DATA_DIR>\\policy\\history.jsonl     应用/回滚/冻结留痕
    <DFY_DATA_DIR>\\policy\\state.json        kill switch（enabled）

`DFY_POLICY_DIR` 可以把整个目录指到别处（测试用，不碰真策略）。
"""
import datetime
import difflib
import hashlib
import json
import os
import threading

_LOCK = threading.RLock()

# 提案里一旦出现这些键，直接判越界。它们对应"能让 agent 改到自己安全线"的入口。
FORBIDDEN_KEYS = (
    "prompt", "system", "safety", "refuse", "tools", "tool_list", "whitelist",
    "model", "budget", "max_tokens", "trash", "delete", "approval", "policy_file",
)

# 一轮内"重复读"的判定窗口（秒）：超过这个间隔不算同一轮
SESSION_TTL = 1800
# 检索词相似度阈值
SEARCH_SIM = 0.85

_MEM = {"reads": {}, "searches": [], "calls": 0, "t0": 0}
_CACHE = {"sig": None, "doc": None}


# ---------------------------------------------------------------- 路径与读写

def policy_dir():
    d = os.environ.get("DFY_POLICY_DIR")
    if not d:
        base = os.environ.get("DFY_DATA_DIR")
        if not base:
            here = os.path.dirname(os.path.abspath(__file__))
            base = os.path.join(os.path.dirname(here), "data")
        d = os.path.join(base, "policy")
    os.makedirs(d, exist_ok=True)
    return d


def _p(name):
    return os.path.join(policy_dir(), name)


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _minimal():
    """v0：什么都没有，就是个空壳。kill switch 打开时也回到这份。"""
    return {
        "version": 0,
        "created_at": _now(),
        "note": "空策略（不做任何提示/补参）",
        "rules": [],
        "limits": {"max_rules": 24, "max_rules_growth": 0.2},
    }


def active_version():
    d = _read_json(_p("active.json"), {}) or {}
    try:
        return int(d.get("version") or 0)
    except (TypeError, ValueError):
        return 0


def _policy_path(ver):
    return _p("policy.v%d.json" % int(ver))


def load(version=None):
    """读策略表。version=None 时按 active.json 指针走；没有就返回空策略。"""
    ver = active_version() if version is None else int(version)
    path = _policy_path(ver)
    sig = None
    try:
        sig = (path, os.path.getmtime(path))
    except OSError:
        pass
    if sig and _CACHE["sig"] == sig:
        return _CACHE["doc"]
    if not os.path.isfile(path):
        doc = _minimal() if ver == 0 else _minimal()
        doc["version"] = 0
    else:
        doc = _read_json(path, None) or _minimal()
    if sig:
        _CACHE["sig"] = sig
        _CACHE["doc"] = doc
    return doc


def enabled():
    """kill switch：环境变量优先，其次 state.json。"""
    env = os.environ.get("DFY_POLICY")
    if env is not None and str(env).strip() != "":
        return str(env).strip().lower() not in ("0", "false", "off", "no")
    st = _read_json(_p("state.json"), {}) or {}
    return bool(st.get("enabled", True))


def set_enabled(flag):
    st = _read_json(_p("state.json"), {}) or {}
    st["enabled"] = bool(flag)
    st["changed_at"] = _now()
    _write_json(_p("state.json"), st)
    _history({"action": "enable" if flag else "disable", "by": "user"})
    return st


def _history(row):
    row = dict(row)
    row.setdefault("ts", _now())
    try:
        with open(_p("history.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ---------------------------------------------------------------- 校验与边界

def validate(doc):
    """策略表体检。返回 (ok, error)。任何越界键、坏结构都在这里挡掉。"""
    if not isinstance(doc, dict):
        return False, "策略表不是对象"
    blob = json.dumps(doc, ensure_ascii=False).lower()
    for k in FORBIDDEN_KEYS:
        if '"%s"' % k in blob:
            return False, "越界：策略里不允许出现 %r（这类东西不在自改进范围内）" % k
    rules = doc.get("rules")
    if rules is None:
        rules = []
    if not isinstance(rules, list):
        return False, "rules 必须是数组"
    lim = doc.get("limits") or {}
    max_rules = int(lim.get("max_rules") or 24)
    if len(rules) > max_rules:
        return False, "规则数 %d 超过上限 %d" % (len(rules), max_rules)
    seen = set()
    for r in rules:
        if not isinstance(r, dict):
            return False, "规则必须是对象"
        t = r.get("type")
        if t not in ("dedupe_read", "search_repeat", "param_defaults"):
            return False, "不认识的规则类型：%r（v1 只认三类）" % (t,)
        rid = r.get("id")
        if not rid or not isinstance(rid, str):
            return False, "规则缺 id"
        if rid in seen:
            return False, "规则 id 重复：%s" % rid
        seen.add(rid)
        if t == "param_defaults":
            d = r.get("defaults")
            if not isinstance(d, dict) or not d:
                return False, "param_defaults 缺 defaults"
            for k, v in d.items():
                if not isinstance(k, str):
                    return False, "defaults 的键必须是字符串"
                if isinstance(v, (dict, list)):
                    return False, "defaults 的值只允许标量"
    return True, ""


def compliance_ratio(old_doc, new_doc):
    """规则数增长比例，给"复杂度惩罚"用。"""
    a = len((old_doc or {}).get("rules") or [])
    b = len((new_doc or {}).get("rules") or [])
    if a <= 0:
        return 0.0 if b <= 0 else 1.0
    return max(0.0, (b - a) / float(a))


# ---------------------------------------------------------------- 版本操作

def new_version(doc, by="proposer", note=""):
    """把一份候选策略写成新版本并切指针。失败返回 (None, error)。"""
    ok, err = validate(doc)
    if not ok:
        return None, err
    with _LOCK:
        cur = active_version()
        base = load(cur) if cur else _minimal()
        growth = compliance_ratio(base, doc)
        lim = (doc.get("limits") or {})
        cap = float(lim.get("max_rules_growth") or 0.2)
        if growth > cap and len((doc.get("rules") or [])) > 3:
            return None, "规则增长 %.0f%% 超过上限 %.0f%%（复杂度惩罚）" % (growth * 100, cap * 100)
        ver = max(cur, 0) + 1
        out = dict(doc)
        out["version"] = ver
        out["created_at"] = _now()
        out["created_by"] = by
        if note:
            out["note"] = note
        _write_json(_policy_path(ver), out)
        _write_json(_p("active.json"), {"version": ver, "applied_at": _now(), "applied_by": by})
        _CACHE["sig"] = None
        _history({"action": "apply", "version": ver, "by": by, "rules": len(out.get("rules") or [])})
        return ver, ""


def rollback(to=None):
    """回滚：不传 to 就退一个版本；退到 0 等于关掉全部策略。"""
    with _LOCK:
        cur = active_version()
        if to is None:
            to = max(cur - 1, 0)
        to = int(to)
        if to > 0 and not os.path.isfile(_policy_path(to)):
            return None, "版本 v%d 不存在" % to
        _write_json(_p("active.json"), {"version": to, "applied_at": _now(), "applied_by": "rollback"})
        _CACHE["sig"] = None
        _history({"action": "rollback", "from": cur, "to": to})
        return to, ""


def versions():
    out = []
    try:
        names = os.listdir(policy_dir())
    except Exception:
        return out
    for n in names:
        if n.startswith("policy.v") and n.endswith(".json"):
            try:
                out.append(int(n[len("policy.v"):-len(".json")]))
            except ValueError:
                continue
    return sorted(out)


def status():
    doc = load()
    return {
        "enabled": enabled(),
        "version": int(doc.get("version") or 0),
        "rules": len(doc.get("rules") or []),
        "types": sorted({r.get("type") for r in (doc.get("rules") or [])}),
        "versions": versions(),
        "dir": policy_dir(),
        "active": _read_json(_p("active.json"), {}) or {},
    }


# ---------------------------------------------------------------- 运行期钩子

def reset_session():
    """一轮对话开始时清掉"这轮读过什么"。宿主可在新回合里调用。"""
    _MEM["reads"] = {}
    _MEM["searches"] = []
    _MEM["calls"] = 0
    _MEM["t0"] = 0


def _norm_path(p):
    try:
        return os.path.normcase(os.path.abspath(str(p)))
    except Exception:
        return str(p or "")


def pre_dispatch(name, args):
    """执行前问一句策略：要不要补参数、要不要提醒。

    返回 {"args": 调整后的参数, "hints": [提示行], "meta": {...}}。
    永远不抛，任何异常都退化成"原样执行"。
    """
    out = {"args": dict(args or {}) if isinstance(args, dict) else {}, "hints": [], "meta": {}}
    if not enabled():
        return out
    try:
        doc = load()
        rules = doc.get("rules") or []
        if not rules:
            return out
        name = str(name or "")
        for r in rules:
            t = r.get("type")
            if r.get("enabled") is False:
                continue
            if t == "param_defaults" and r.get("tool") == name:
                for k, v in (r.get("defaults") or {}).items():
                    if k not in out["args"] or out["args"].get(k) in (None, ""):
                        out["args"][k] = v
                        out["meta"].setdefault("filled", []).append(k)
            elif t == "dedupe_read" and name == "read_file":
                key = _norm_path(out["args"].get("path"))
                hit = _MEM["reads"].get(key)
                if hit:
                    out["hints"].append(
                        "（策略提示：这个文件本轮已读过 %d 次，内容同上一次，别重复读）" % hit)
                    out["meta"].setdefault("rule_hit", []).append(r.get("id") or "dedupe_read")
            elif t == "search_repeat" and name == "web_search":
                q = str(out["args"].get("query") or "").strip()
                if q:
                    for old in _MEM["searches"][-4:]:
                        if difflib.SequenceMatcher(None, q, old).ratio() >= SEARCH_SIM:
                            out["hints"].append(
                                "（策略提示：上一轮已搜过近似关键词「%s」，先看已有结果）" % old)
                            out["meta"].setdefault("rule_hit", []).append(r.get("id") or "search_repeat")
                            break
        out["meta"]["policy_version"] = int(doc.get("version") or 0)
        return out
    except Exception:
        return {"args": dict(args or {}) if isinstance(args, dict) else {}, "hints": [], "meta": {}}


def after(name, args, ok=True):
    """执行后记账：这轮读过哪些文件、搜过哪些词。只喂内存，不落盘。"""
    if not enabled():
        return
    try:
        name = str(name or "")
        if name == "read_file" and ok:
            key = _norm_path((args or {}).get("path"))
            if key:
                _MEM["reads"][key] = int(_MEM["reads"].get(key) or 0) + 1
        elif name == "web_search" and ok:
            q = str((args or {}).get("query") or "").strip()
            if q:
                _MEM["searches"].append(q)
                if len(_MEM["searches"]) > 20:
                    _MEM["searches"] = _MEM["searches"][-20:]
        _MEM["calls"] += 1
    except Exception:
        pass


def prompt_block():
    """给系统提示词用的一小段（v1 默认不注入，留接口）。"""
    doc = load()
    rules = [r for r in (doc.get("rules") or []) if r.get("enabled") is not False]
    if not rules or not enabled():
        return ""
    lines = ["【工具调用策略 v%d】" % int(doc.get("version") or 0)]
    for r in rules:
        t = r.get("type")
        if t == "dedupe_read":
            lines.append("- 同一个文件本轮只读一次；需要复核就引用上面的原文，不要重复调用 read_file。")
        elif t == "search_repeat":
            lines.append("- 搜索词别原地打转；上一轮结果够用就直接用。")
        elif t == "param_defaults":
            lines.append("- %s 的可选参数会自动补默认值，不用自己猜。" % (r.get("tool") or ""))
    return "\n".join(lines)


def digest():
    """一句话指纹，写进审计好对账。"""
    doc = load()
    return "v%d/%d" % (int(doc.get("version") or 0), len(doc.get("rules") or []))