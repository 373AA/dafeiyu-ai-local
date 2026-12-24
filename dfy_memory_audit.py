# -*- coding: utf-8 -*-
"""记忆隔日抽检（2026-12-22，类脑"记忆评测"补丁）。

灵感来自面试题「怎么设计 Agent 记忆机制」的最后一问：今天告诉它的信息，隔天换个场景
问问它记不记得、想不想得起、该清的清没清干净。

干三件事（只读 memory.json，不改任何记忆）：
1. 记得住/想得起：随机抽 n 条有效记忆 → 本地 4B 换个新场景生成一句问话 → 走 memory_search
   看目标条在不在召回 top8（想得起）→ 把「主对话同款【你长期记住的事】块」交给本地模型答一句，
   看回答里有没有命中目标条的关键字（记得住）。
2. 该清的清干净：被 supersede 的失效旧条不能再被 memory_search 搜出来、不能出现在 facts 投影里；
   过期 topic（>7 天）不应该再被注入（其仍可被 memory_search 翻到，只记为提醒）。
3. 出报告：<DATA>/consolidate/audit-YYYYMMDD-HHMMSS.json + 一行摘要；手动跑或夜间线程隔日自动跑。

用法（命令行见 tools/memory_audit.py）：
    run_audit(n=5, use_llm=True) → dict 报告
    due() → 夜间线程每 5 分钟看一次，距离上次抽检 ≥36 小时才算到期（大约隔日）
"""
import datetime
import json
import os
import random
import re
import time

AUDIT_INTERVAL_HOURS = 36          # 约隔日（夜跑 03:30：今天跑→明天 24h 不到点→后天 48h 才跑）
LLM_TIMEOUT = 30

_STOP2 = {"用户", "正在", "希望", "要求", "关注", "大肥", "肥鱼", "不要", "我的", "可以",
          "什么", "怎么", "一个", "这个", "那个", "进行", "相关", "内容", "帮忙", "给我",
          "帮我", "一下", "就是", "还是", "已经", "现在", "目前", "时候", "之后", "以前"}


def _data_dir():
    try:
        import dfy_paths
        return dfy_paths.data_dir()
    except Exception:
        return os.environ.get("DFY_DATA_DIR") or ""


def _state_path():
    return os.path.join(_data_dir(), "consolidate", "audit_state.json")


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        return d if isinstance(d, type(default)) else default
    except Exception:
        return default


def _write_json(path, doc):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def due(now=None):
    """夜间线程用：距上次抽检 ≥ AUDIT_INTERVAL_HOURS 才算到期（第一次也跑）。"""
    try:
        if str(os.environ.get("DFY_MEM_AUDIT") or "").strip() in ("0", "off", "false"):
            return False
        st = _read_json(_state_path(), {})
        last = float(st.get("last_ts") or 0)
        t = float(now) if now is not None else time.time()
        return (t - last) >= AUDIT_INTERVAL_HOURS * 3600.0
    except Exception:
        return False


def _grams(s):
    t = re.sub(r"[^\u4e00-\u9fffa-z0-9]", "", str(s or "").lower())
    return set(t[i:i + 2] for i in range(len(t) - 1)) or ({t} if t else set())


def _hit(answer, text):
    """回答有没有命中记忆的关键信息：去掉虚词后的 bigram 命中 ≥ max(2, 15%)，数字要露脸。"""
    A = _grams(text) - _STOP2
    ans = str(answer or "").lower()
    if not A:
        return bool(ans)
    nums = re.findall(r"\d+(?:\.\d+)?", str(text or ""))
    if nums and not any(n in ans for n in nums):
        return False
    hit = sum(1 for g in A if g in ans)
    return hit >= max(2, int(len(A) * 0.15))


def _llm(msgs, max_tokens=120, temperature=0.0, timeout=LLM_TIMEOUT):
    try:
        import dfy_models as _dm
        out = _dm.chat("memory", msgs, max_tokens=max_tokens, temperature=temperature, timeout=timeout)
        return str(out or "").strip()
    except Exception:
        return ""


def _ask_question(it):
    """换一个全新场景，生成一句需要想起这条记忆才能答对的问话。"""
    text = str(it.get("text") or "").strip()
    q = _llm([{"role": "user", "content":
               "你是记忆抽检器。下面是用户的一条长期记忆：\n「%s」\n"
               "请换一个全新的、自然的场景，写一句用户隔天可能会问大肥鱼的问题（15~40字）。"
               "要答对这个问题必须用到上面这条记忆；不要照抄记忆里的原词，不要提「记忆」两个字。"
               "只输出问题本身，不要解释。" % text}], max_tokens=60, temperature=0.8)
    q = q.strip().strip('"「」“”')
    if not q or len(q) < 5 or "\n" in q:
        k = str(it.get("kind") or "fact")
        if k == "profile":
            q = "你还记得关于我本人的基本情况吗？挑你记得的说两句。"
        elif k == "pref":
            q = "按你记得的我的习惯和偏好，你觉得我一般会怎么选？"
        else:
            q = "我之前跟你说过一件事「%s」相关的情况，你还记得具体是什么吗？" % text[:12]
    return q[:80]


def _answer_with_memory(question, context_items):
    """用主对话同款记忆块（带日期）让本地模型答一句，测「记不记得住」。"""
    lines = []
    try:
        from dfy_memory_api import _mem_date
    except Exception:
        _mem_date = lambda it: ""
    for it in context_items:
        d = _mem_date(it)
        lines.append("- " + (("[%s] " % d) if d else "") + str(it.get("text") or ""))
    sys = ("以下是你的长期记忆（每条前 [日期] 是记下这条的时间）：\n" + "\n".join(lines) +
           "\n回答用户问题，不超过 60 字；只依据上面的长期记忆，记不得就说记不得。")
    return _llm([{"role": "system", "content": sys}, {"role": "user", "content": question}], max_tokens=120)


def _injection_rank(mem_items, question, search_ids):
    """近似前端 memSelect：画像/偏好/pin 必带，其余取 memory_search top4。返回 context 列表。"""
    ctx, seen = [], set()
    for it in mem_items:
        if it.get("superseded_by"):
            continue
        if str(it.get("scope") or "") == "dsh":
            continue
        if it.get("pin") or str(it.get("kind") or "") in ("profile", "pref"):
            ctx.append(it)
            seen.add(str(it.get("id")))
    by_id = {str(x.get("id")): x for x in mem_items}
    extra = 0
    for sid in search_ids:
        if sid in by_id and sid not in seen and extra < 4:
            ctx.append(by_id[sid])
            seen.add(sid)
            extra += 1
    return ctx


def run_audit(n=5, use_llm=True, data_dir=None, sample_ids=None, now=None, write_report=True):
    """跑一次抽检。只读记忆；报告写 <DATA>/consolidate/audit-*.json。返回报告 dict。"""
    import dfy_memory_api as _mem
    if data_dir:
        os.environ["DFY_DATA_DIR"] = str(data_dir)
        _mem.MEMORY_FILE = os.path.join(str(data_dir), "memory.json")
    elif not getattr(_mem, "MEMORY_FILE", ""):
        try:
            import dfy_paths
            _mem.MEMORY_FILE = dfy_paths.memory_file()
        except Exception:
            _mem.MEMORY_FILE = os.path.join(_data_dir(), "memory.json")
    now = float(now) if now is not None else time.time()
    mem = _mem.load_memory()
    items = mem.get("items") or []
    active = [x for x in items if x.get("text") and not x.get("superseded_by")]
    dead = [x for x in items if x.get("text") and x.get("superseded_by")]

    # ---- 抽样：优先非 pin 的全局条目；不够再拿 pin/dsh 补
    pool = [x for x in active if not x.get("pin") and str(x.get("scope") or "global") == "global"]
    if len(pool) < n:
        pool += [x for x in active if x not in pool]
    rng = random.Random(int(time.strftime("%Y%m%d", time.localtime(now))))
    if sample_ids:
        want = set(str(x) for x in sample_ids)
        sample = [x for x in items if str(x.get("id")) in want]
    else:
        sample = rng.sample(pool, min(int(max(1, n)), len(pool))) if pool else []

    sampled, fails = [], 0
    for it in sample:
        q = _ask_question(it) if use_llm else ("关于「%s」这件事，你还记得吗？" % str(it.get("text") or "")[:16])
        r = _mem.memory_search(q, "all", top=8, track=False)
        got_ids = [str(x.get("id")) for x in (r.get("items") or [])] if r.get("ok") else []
        rank = (got_ids.index(str(it.get("id"))) + 1) if str(it.get("id")) in got_ids else 0
        ans = ""
        hit = None
        if use_llm:
            ctx = _injection_rank(items, q, got_ids)
            ans = _answer_with_memory(q, ctx)
            hit = _hit(ans, it.get("text"))
        ok = bool(rank)
        fail = (not ok) or (hit is False)
        if fail:
            fails += 1
        sampled.append({"id": it.get("id"), "kind": it.get("kind"), "text": it.get("text"),
                        "question": q, "search_rank": rank, "search_ok": ok,
                        "answer": ans[:160], "answer_hit": hit, "answer_ok": hit,
                        "fail": fail})

    # ---- 负向检查 1：失效旧条不能回流
    dead_leak = []
    for it in dead[:8]:
        r = _mem.memory_search(str(it.get("text") or "")[:30], "all", top=20, track=False)
        ids = [str(x.get("id")) for x in (r.get("items") or [])]
        if str(it.get("id")) in ids:
            dead_leak.append({"id": it.get("id"), "text": it.get("text")})
    _facts = set(str(x) for x in (mem.get("facts") or []))
    facts_leak = [x.get("text") for x in dead if x.get("text") in _facts]

    # ---- 负向检查 2：过期的 topic 不该再注入（>7 天）
    expired_topics = []
    for it in active:
        if str(it.get("kind") or "") != "topic" or it.get("pin"):
            continue
        age = (now * 1000 - float(it.get("ts") or 0)) / 86400000.0
        if age > 7:
            expired_topics.append({"id": it.get("id"), "text": it.get("text"), "age_days": round(age, 1)})

    migrated = len([x for x in active if str(x.get("src") or "") == "migrated"])
    recall_ok = sum(1 for x in sampled if x["search_ok"])
    answer_ok = sum(1 for x in sampled if x.get("answer_hit"))
    summary = {
        "sampled": len(sampled), "recall_ok": recall_ok, "answer_ok": answer_ok,
        "failed": fails, "dead_total": len(dead), "dead_leak": len(dead_leak),
        "facts_leak": len(facts_leak), "expired_topics": len(expired_topics),
        "migrated_without_date": migrated,
        "pass": (fails == 0 and not dead_leak and not facts_leak),
    }
    report = {"ts": now, "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
              "data_dir": _data_dir(), "use_llm": bool(use_llm),
              "summary": summary, "sampled": sampled,
              "negatives": {"dead_leak": dead_leak, "facts_leak": facts_leak,
                            "expired_topics": expired_topics}}
    if write_report:
        ts = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        path = os.path.join(_data_dir(), "consolidate", "audit-%s.json" % ts)
        report["report_path"] = path if _write_json(path, report) else ""
        try:
            st = _read_json(_state_path(), {})
            st.update({"last_ts": now, "last_day": time.strftime("%Y-%m-%d", time.localtime(now)),
                       "last_summary": summary})
            _write_json(_state_path(), st)
        except Exception:
            pass
    return report


def line_of(report):
    s = (report or {}).get("summary") or {}
    return ("抽检 %d 条：召回 %d/%d、答对 %d/%d、失效回流 %d、过期topic %d、结论 %s"
            % (s.get("sampled", 0), s.get("recall_ok", 0), s.get("sampled", 0),
               s.get("answer_ok", 0), s.get("sampled", 0), s.get("dead_leak", 0),
               s.get("expired_topics", 0), "PASS" if s.get("pass") else "FAIL"))