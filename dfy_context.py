# -*- coding: utf-8 -*-
"""大肥鱼 上下文与工具运行时治理（ContextManager + 产物库 + 参数校验）。

三件事，全是「确定性程序」能替模型兜住的：

1. 参数校验 validate_args()
   模型给的 tool args 先对照 TOOLS[name]["params"] 的 JSON Schema 做一次轻量校验
   （required / type / enum / minimum / maximum）。不通过就不执行，把可读的错误回填给
   模型让它重改，而不是把错参数塞进实现里炸出一条看不懂的异常。
   数值/布尔字符串做温和纠偏（"6" -> 6），不认识的字段放过（实现里都是 args.get）。

2. 历史工具结果老化 prepare_messages()
   最近 keep_recent 条 role="tool" 原文保留，更早的超长结果只留头尾 + 「<已压缩 N 字>」
   标记。只改 content，不动 role / tool_call_id / tool_name，配对关系不破。
   只作用于发给模型的那一份副本，调用方手里的完整历史（回传界面用）一个字节不动。

3. 产物库 save_artifact()
   工具结果超过 dfy_tools.MAX_RESULT_CHARS 时把全文落盘
   data/artifacts/<日期>-<工具>-<sha1前12位>.txt，上下文里保留前 4000 字 + 路径，
   模型要更多内容可以用 read_file 去读，信息不再被截断丢掉。

4. 只读工具并发（dfy_agent._parallel_workers 读 parallel_read / parallel_max）
   同一轮 ≥2 个 read 级、非高危调用并发执行，耗时取最大值而不是相加；写/执行类仍串行。
   环境变量 DFY_CTX_PARALLEL=0 关闭。

配置：data/context.json（全部可选，见 DEFAULTS），或环境变量单独关闭：
  DFY_CTX_VALIDATE=0 / DFY_CTX_AGING=0 / DFY_CTX_ARTIFACT=0 / DFY_CTX_PARALLEL=0
任何一处出异常都退回原行为，不影响主流程。

跑法： <venv>\\Scripts\\python.exe dfy_context.py --selftest
"""
import hashlib
import json
import os
import re
import shutil
import tempfile
import time

DEFAULTS = {
    "validate_on": True,      # 工具参数校验
    "aging_on": True,         # 历史工具结果老化
    "keep_recent": 6,         # 最近 N 条 tool 结果原文保留
    "max_chars": 700,         # 更早的 tool 结果超过这个长度才压缩
    "artifact_on": True,      # 超长工具结果全文落盘
    "artifact_max_files": 300,  # 产物目录最多留多少个文件（按 mtime 删最旧的）
    "parallel_read": True,    # 同一轮 ≥2 个只读工具调用并发执行（写/执行类仍串行）
    "parallel_max": 4,        # 并发上限（2~8）
}
_MARK = "<已压缩"
_CFG = {"path": None, "mtime": None, "val": None}


def _data_dir():
    try:
        import dfy_tools as _T
        return _T.data_dir()
    except Exception:
        d = os.environ.get("DFY_DATA_DIR")
        if not d:
            here = os.path.dirname(os.path.abspath(__file__))
            d = os.path.join(os.path.dirname(here), "data")
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass
        return d


def cfg():
    """data/context.json + 环境变量 -> 生效配置（mtime 缓存，坏了退回默认）。"""
    out = dict(DEFAULTS)
    p = os.path.join(_data_dir(), "context.json")
    try:
        m = os.path.getmtime(p)
    except Exception:
        m = 0.0
    if _CFG["path"] == p and _CFG["mtime"] == m and isinstance(_CFG["val"], dict):
        out.update(_CFG["val"])
    else:
        raw = None
        if m:
            try:
                with open(p, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    _CFG.update(path=p, mtime=m, val=dict(raw))
                    out.update(raw)
            except Exception:
                _CFG.update(path=p, mtime=m, val={})
    for k, env, flip in (("validate_on", "DFY_CTX_VALIDATE", True),
                         ("aging_on", "DFY_CTX_AGING", True),
                         ("artifact_on", "DFY_CTX_ARTIFACT", True),
                         ("parallel_read", "DFY_CTX_PARALLEL", True)):
        if os.environ.get(env) == "0":
            out[k] = False
    for k, lo, hi in (("keep_recent", 0, 50), ("max_chars", 120, 20000), ("artifact_max_files", 10, 5000),
                      ("parallel_max", 2, 8)):
        try:
            v = int(out.get(k))
        except Exception:
            v = DEFAULTS[k]
        out[k] = max(lo, min(hi, v))
    return out


# ---------------------------------------------------------------- 1. 参数校验

def _type_ok(v, t):
    if t == "string":
        return isinstance(v, str)
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "boolean":
        return isinstance(v, bool)
    if t == "array":
        return isinstance(v, list)
    if t == "object":
        return isinstance(v, dict)
    return True


def _brief(v):
    if isinstance(v, str):
        s = v[:24] + ("…" if len(v) > 24 else "")
        return 'string("%s")' % s
    return type(v).__name__


def _coerce(v, spec):
    """返回 (ok, value, err)。能温和纠正就纠正，不能就报错。"""
    types = spec.get("type")
    if not types:
        return True, v, ""
    tl = [types] if isinstance(types, str) else list(types)
    for t in tl:
        if _type_ok(v, t):
            return True, v, ""
    for t in tl:
        if t in ("integer", "number") and isinstance(v, str):
            try:
                f = float(v.strip())
            except Exception:
                continue
            if t == "integer":
                if f.is_integer():
                    return True, int(f), ""
                continue
            return True, f, ""
        if t == "boolean" and isinstance(v, str) and v.strip().lower() in ("true", "false"):
            return True, v.strip().lower() == "true", ""
        if t in ("array", "object") and isinstance(v, str):
            s = v.strip()
            if s[:1] in "[{":
                try:
                    x = json.loads(s)
                except Exception:
                    x = None
                if _type_ok(x, t):
                    return True, x, ""
        if t == "string" and isinstance(v, (int, float)) and not isinstance(v, bool):
            return True, str(v), ""
    return False, v, "类型应为 %s，实际是 %s" % ("/".join(map(str, tl)), _brief(v))


def _is_missing(v):
    if v is None:
        return True
    if isinstance(v, str) and not v.strip():
        return True
    return False


def validate_args(name, args, tool=None):
    """按 TOOLS[name].params 校验一次调用，返回 (ok, 规整后的 args, [错误说明])。

    不通过时调用方不该执行，把错误说明原样回填给模型即可。
    """
    if not isinstance(args, dict):
        args = {}
    if not cfg().get("validate_on", True):
        return True, dict(args), []
    if tool is None:
        try:
            import dfy_tools as _T
            tool = _T.by_name(name)
        except Exception:
            tool = None
    spec = (tool or {}).get("params") if isinstance(tool, dict) else None
    if not isinstance(spec, dict):
        return True, dict(args), []
    props = spec.get("properties") or {}
    required = spec.get("required") or []
    out = dict(args)
    errs = []
    for k in required:
        if _is_missing(out.get(k)):
            ps = props.get(k) or {}
            errs.append("缺少必填参数 %s（%s）" % (k, ps.get("type") or "any"))
    for k, v in list(out.items()):
        ps = props.get(k)
        if not isinstance(ps, dict):
            continue
        if _is_missing(v) and k not in required:
            continue
        ok, nv, err = _coerce(v, ps)
        if not ok:
            errs.append("参数 %s %s" % (k, err))
            continue
        out[k] = nv
        en = ps.get("enum")
        if isinstance(en, list) and en and nv not in en:
            errs.append("参数 %s 只能是 %s 之一，实际是 %r" % (k, "/".join(map(str, en)), nv))
        if isinstance(nv, (int, float)) and not isinstance(nv, bool):
            if isinstance(ps.get("minimum"), (int, float)) and nv < ps["minimum"]:
                errs.append("参数 %s 不能小于 %s" % (k, ps["minimum"]))
            if isinstance(ps.get("maximum"), (int, float)) and nv > ps["maximum"]:
                errs.append("参数 %s 不能大于 %s" % (k, ps["maximum"]))
    return (not errs), out, errs


# ---------------------------------------------------------------- 2. 历史工具结果老化

def shrink_text(s, cap):
    """头 62% + 尾 38%，中间换成「<已压缩 N 字，原 M 字>」标记。"""
    if not isinstance(s, str) or len(s) <= cap:
        return s
    cap = max(80, int(cap))
    head = int(cap * 0.62)
    tail = max(0, cap - head)
    cut = len(s) - head - tail
    marker = "\n…<%s %d 字，原 %d 字>…\n" % (_MARK[1:], cut, len(s))
    return s[:head] + marker + (s[-tail:] if tail else "")


def prepare_messages(msgs):
    """发给模型前的一份「老化」副本。原 msgs（含完整工具结果）不改。"""
    if not isinstance(msgs, list) or not msgs:
        return msgs
    try:
        c = cfg()
        if not c.get("aging_on", True):
            return msgs
        keep = int(c.get("keep_recent", 6) or 0)
        cap = int(c.get("max_chars", 700) or 700)
        idx = [i for i, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "tool"]
        old = idx[:-keep] if keep else idx
        out = None
        for i in old:
            m = msgs[i]
            txt = m.get("content")
            if not isinstance(txt, str) or len(txt) <= cap or _MARK in txt:
                continue
            if out is None:
                out = [dict(x) if isinstance(x, dict) else x for x in msgs]
            nm = dict(m)
            nm["content"] = shrink_text(txt, cap)
            out[i] = nm
        return out if out is not None else msgs
    except Exception:
        return msgs


def aging_stats(msgs):
    """给日志/自检看：返回 (tool 消息数, 会被压缩的条数, 压缩后总字符数)。"""
    try:
        c = cfg()
        keep = int(c.get("keep_recent", 6) or 0)
        cap = int(c.get("max_chars", 700) or 700)
        idx = [i for i, m in enumerate(msgs or []) if isinstance(m, dict) and m.get("role") == "tool"]
        old = set(idx[:-keep] if keep else idx)
        n_old = 0
        for i in old:
            t = msgs[i].get("content")
            if isinstance(t, str) and len(t) > cap and _MARK not in t:
                n_old += 1
        after = prepare_messages(msgs)
        return len(idx), n_old, sum(len(str(m.get("content") or "")) for m in after if isinstance(m, dict))
    except Exception:
        return (0, 0, 0)


# ---------------------------------------------------------------- 3. 产物库

def artifacts_dir():
    d = os.path.join(_data_dir(), "artifacts")
    os.makedirs(d, exist_ok=True)
    return d


def _prune(d, keep):
    try:
        fs = [os.path.join(d, x) for x in os.listdir(d) if x.endswith(".txt")]
        if len(fs) <= keep:
            return 0
        fs.sort(key=lambda x: os.path.getmtime(x))
        n = 0
        for x in fs[:len(fs) - keep]:
            try:
                os.remove(x)
                n += 1
            except Exception:
                pass
        return n
    except Exception:
        return 0


def save_artifact(name, text, max_files=None):
    """超长工具结果全文落盘，返回 {"path","chars","sha"}；关了/失败返回 {}。"""
    try:
        c = cfg()
        if not c.get("artifact_on", True):
            return {}
        if not isinstance(text, str) or not text:
            return {}
        h = hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:12]
        slug = re.sub(r"[^0-9A-Za-z_-]+", "", str(name or "tool"))[:24] or "tool"
        d = artifacts_dir()
        p = os.path.join(d, "%s-%s-%s.txt" % (time.strftime("%Y%m%d"), slug, h))
        if not os.path.exists(p):
            tmp = "%s.tmp%d" % (p, os.getpid())
            with open(tmp, "w", encoding="utf-8", errors="replace") as f:
                f.write(text)
            os.replace(tmp, p)
            _prune(d, int(max_files or c.get("artifact_max_files", 300) or 300))
        return {"path": p, "chars": len(text), "sha": h}
    except Exception:
        return {}


# ---------------------------------------------------------------- 自检

def _selftest():
    import sys
    checks = []

    def ck(name, cond, detail=None):
        checks.append(bool(cond))
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:300])))

    old_data = os.environ.get("DFY_DATA_DIR")
    old_ag = os.environ.pop("DFY_CTX_AGING", None)
    old_va = os.environ.pop("DFY_CTX_VALIDATE", None)
    old_ar = os.environ.pop("DFY_CTX_ARTIFACT", None)
    tmp = tempfile.mkdtemp(prefix="dfy_ctx_st_")
    os.environ["DFY_DATA_DIR"] = tmp
    _CFG.update(path=None, mtime=None, val=None)
    try:
        import dfy_tools as T
        c = cfg()
        ck("1 cfg defaults on", c["validate_on"] and c["aging_on"] and c["artifact_on"]
           and c["keep_recent"] == 6 and c["max_chars"] == 700, c)

        # ---- validate_args
        ok, a, e = validate_args("read_file", {"path": "C:\\x.txt"})
        ck("2 valid call passes", ok and not e and a["path"] == "C:\\x.txt", (ok, e))
        ok, a, e = validate_args("read_file", {})
        ck("3 missing required rejected", (not ok) and any("缺少必填参数 path" in x for x in e), e)
        ok, a, e = validate_args("read_file", {"path": "   "})
        ck("4 blank required rejected", (not ok) and any("path" in x for x in e), e)
        ok, a, e = validate_args("library_search", {"query": "机房", "top": "6"})
        ck("5 integer string coerced", ok and a["top"] == 6 and isinstance(a["top"], int), (ok, a, e))
        ok, a, e = validate_args("library_search", {"query": "机房", "top": "abc"})
        ck("6 bad type rejected", (not ok) and any("top" in x and "integer" in x for x in e), e)
        ok, a, e = validate_args("library_search", {"query": "机房", "top": 6})
        ck("7 integer accepted as-is", ok and a["top"] == 6, e)
        ok, a, e = validate_args("skill", {"action": "delete"})
        ck("8 enum violation rejected", (not ok) and any("只能是" in x for x in e), e)
        ok, a, e = validate_args("skill", {"action": "list"})
        ck("9 enum ok", ok and not e, e)
        ok, a, e = validate_args("dsh_task", {"task": "做事", "images": ["a.png"]})
        ck("10 array ok", ok and a["images"] == ["a.png"], e)
        ok, a, e = validate_args("no_such_tool", {"anything": 1})
        ck("11 unknown tool passes through", ok and a == {"anything": 1}, e)
        ok, a, e = validate_args("read_file", {"path": "x", "extra": 1})
        ck("12 unknown field kept", ok and a.get("extra") == 1, (ok, a))
        ok, a, e = validate_args("dsh_task", {"task": json.dumps("x")}, tool={"params": {"type": "object", "properties": {"n": {"type": "integer", "minimum": 1, "maximum": 5}}}})
        ck("13 tool param given directly used", ok, e)
        ok, a, e = validate_args("t", {"n": 0}, tool={"params": {"properties": {"n": {"type": "integer", "minimum": 1}}}})
        ck("14 minimum enforced", (not ok) and any("不能小于" in x for x in e), e)
        ok, a, e = validate_args("t", {"n": 9}, tool={"params": {"properties": {"n": {"type": "integer", "maximum": 5}}}})
        ck("15 maximum enforced", (not ok) and any("不能大于" in x for x in e), e)
        ok, a, e = validate_args("t", {"flag": "true"}, tool={"params": {"properties": {"flag": {"type": "boolean"}}}})
        ck("16 boolean coerced", ok and a["flag"] is True, (a, e))

        # ---- aging
        msgs = [{"role": "user", "content": "开始"}]
        for i in range(10):
            msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": "c%d" % i, "function": {"name": "read_file", "arguments": "{}"}}]})
            msgs.append({"role": "tool", "tool_name": "read_file", "tool_call_id": "c%d" % i,
                         "content": ("第%d条:" % i) + "长内容" * 400})
        orig_len = len(msgs[2]["content"])
        out = prepare_messages(msgs)
        ck("17 original msgs untouched", len(msgs[2]["content"]) == orig_len and len(out[2]["content"]) < orig_len)
        ck("18 old tool outputs compressed, markers present", _MARK in out[2]["content"] and _MARK in out[8]["content"])
        ck("19 recent 6 kept verbatim", all(out[i]["content"] == msgs[i]["content"] for i in range(13, len(msgs), 2)), "")
        ck("20 pairing fields preserved", out[2]["tool_call_id"] == "c0" and out[2]["tool_name"] == "read_file" and out[2]["role"] == "tool")
        ck("21 head+tail preserved", out[2]["content"].startswith("第0条:长内容") and out[2]["content"].endswith("长内容"))
        out2 = prepare_messages(out)
        ck("22 idempotent: already-compressed not re-compressed", out2[2]["content"] == out[2]["content"])
        short = [{"role": "user", "content": "x"}, {"role": "tool", "tool_name": "t", "content": "短"}]
        ck("23 short outputs & non-tool untouched", prepare_messages(short)[1]["content"] == "短")
        os.environ["DFY_CTX_AGING"] = "0"
        ck("24 env switch disables aging", prepare_messages(msgs) is msgs)
        os.environ.pop("DFY_CTX_AGING", None)

        # ---- artifact
        big = "ABCDEFG" * 2000
        a1 = save_artifact("read_file", big)
        ck("25 artifact saved with full text", bool(a1.get("path")) and os.path.exists(a1["path"])
           and os.path.getsize(a1["path"]) == len(big.encode("utf-8", "replace")), a1)
        a2 = save_artifact("read_file", big)
        ck("26 same content dedupes to same path", a2.get("path") == a1.get("path"))
        ck("27 artifact under data/artifacts & named by tool+sha", os.path.dirname(a1["path"]) == os.path.join(tmp, "artifacts")
           and "read_file" in os.path.basename(a1["path"]) and a1["sha"][:6] in a1["path"], a1)
        for i in range(12):
            save_artifact("x", "内容%d" % i * 10, max_files=5)
        ck("28 prune keeps at most max_files", len([x for x in os.listdir(os.path.join(tmp, "artifacts")) if x.endswith(".txt")]) <= 6)
        os.environ["DFY_CTX_ARTIFACT"] = "0"
        ck("29 env switch disables artifact", save_artifact("read_file", "z" * 100) == {})
        os.environ.pop("DFY_CTX_ARTIFACT", None)
        with open(os.path.join(tmp, "context.json"), "w", encoding="utf-8") as f:
            json.dump({"keep_recent": 2}, f)
        _CFG.update(path=None, mtime=None, val=None)
        out = prepare_messages(msgs)
        ck("30 context.json overrides keep_recent",
           _MARK in out[len(msgs) - 5]["content"] and _MARK not in out[len(msgs) - 3]["content"],
           "keep_recent=2 should compress up to tool idx -5 and keep -3 verbatim")
        _CFG.update(path=None, mtime=None, val=None)
        os.remove(os.path.join(tmp, "context.json"))

        # ---- 与 dfy_tools 集成：超长工具结果写产物库并在截断说明里给路径
        long_text = "长" * (T.MAX_RESULT_CHARS + 500)
        res = T.execute("list_dir", {"path": tmp}, impls={"list_dir": lambda a: long_text}, source="selftest")
        ck("31 tools._as_text truncation mentions artifact path", res["ok"] and "已截断，共" in res["content"]
           and os.path.join(tmp, "artifacts") in res["content"] and "read_file" in res["content"], res.get("content", "")[-200:])
        ck("32 truncated content keeps 4000 chars head", res["ok"] and res["content"].startswith("长" * 4000))
    finally:
        if old_data is None:
            os.environ.pop("DFY_DATA_DIR", None)
        else:
            os.environ["DFY_DATA_DIR"] = old_data
        for k, v in (("DFY_CTX_AGING", old_ag), ("DFY_CTX_VALIDATE", old_va), ("DFY_CTX_ARTIFACT", old_ar)):
            if v is not None:
                os.environ[k] = v
        _CFG.update(path=None, mtime=None, val=None)
        shutil.rmtree(tmp, ignore_errors=True)
    ok = all(checks)
    print("SELFTEST " + ("PASS" if ok else "FAIL") + " (%d/%d)" % (sum(1 for x in checks if x), len(checks)))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("usage: dfy_context.py --selftest")