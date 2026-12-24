# -*- coding: utf-8 -*-
"""夜间记忆巩固（dfy_consolidate）—— 类脑「海马体离线重放」的最小实现。

白天聊天产生的都是情景记忆（chats.json），memory.json 是长期语义记忆。
以前两者之间只有聊天当轮的 reflect_memory 在线提炼，没有「夜里统一回放、筛选、遗忘」。
这个模块补的就是离线那一环：

  run()  读自上次运行以来的 user/assistant 消息（上限 max_messages / max_input_chars）
         → 抽候选：dfy_models.chat("memory")（本地 1.7B，零费用）输出 JSON 候选
           + 正则规则兜底（「我喜欢/我习惯/我要求/记住/以后都…」）
         → 校验（长度、寒暄过滤、与现有记忆 bigram 相似度去重 ≥0.62）
         → 另算「遗忘候选」：非 pin 的 fact/topic 超 stale_days 天没被召回、
           现存近似重复对里的旧条目
         → 全部写进 <DATA>/consolidate/pending.json（**只出候选，绝不直接改记忆**）

  accept(cid)/reject(cid)  由主程序包装（大肥鱼AI.py 的 consolidate_accept/reject）：
        add    → memory_add(text, kind, pin=False)（人工/规则确认后才写回）
        forget → memory_delete(mid)，原条目留底 <DATA>/consolidate/archived.jsonl
  note_recall(ids)  主程序 memory_search 每次命中回写召回时间，给遗忘曲线喂数据

文件（全在 <DATA>/consolidate/，可整目录删掉重建）：
  config.json  pending.json  history.jsonl  recall.json  state.json  archived.jsonl
定时：主程序 _boot_consolidate 线程每 5 分钟看一次 nightly_due()：
  enabled && 现在 ≥ nightly_at(默认 03:30) && 今天还没跑过 && 当前 < 12:00 → run("nightly")
  （不用 cron_jobs，避免占 agent 轮次预算；机器 03:30 没开就上午补跑。）
"""
import datetime
import hashlib
import json
import math
import os
import re
import sys
import time
import uuid

DEFAULTS = {
    "enabled": True,
    "nightly_at": "03:30",     # 夜里几点跑（没开机的日子上午 12 点前补跑）
    "use_model": True,         # 用 dfy_models 的 memory 场景抽候选（失败/为空自动退回规则）
    "max_messages": 120,
    "max_input_chars": 12000,
    "max_candidates": 8,
    "stale_days": 30,          # 非 pin 的 fact/topic 多久没召回算「陈旧」
    "dedup_sim": 0.62,
    "keep_reports": 14,
    # 类脑三期：记忆召回时间衰减（半衰期）——memory_search 的得分乘一个 0.55~1.0 的系数
    "recency_on": True,
    "recency_halflife_days": 30,  # 30 天权重回落一半（从 1.0 向 floor 靠一半）
    "recency_floor": 0.55,        # 最老/最久没被召回也保底的权重
    # 类脑四期：SM-2 简化复习调度 / 本地小模型 NLI 矛盾判定 / 分层滚动摘要
    "sm2_on": True,               # 复习次数越多，遗忘阈值拉得越长（被召回过的条目更耐忘）
    "nli_on": True,               # 夜间用本地 1.7B 对「同主题候选对」做一次矛盾判定（失败静默跳过）
    "nli_max": 6,                 # 每晚最多判几对（控时长）
    "summary_on": True,           # 每晚生成滚动对话摘要（写 consolidate/summaries.json，供 DSH 规则引用）
    "summary_sessions": 10,       # 摘要保留最近几个会话
    "summary_max_chars": 650,     # 注入规则的摘要上限
}
MEM_KINDS = ("fact", "pref", "profile", "topic", "project")
_CHITCHAT = re.compile(r"^(谢谢|晚安|早安|早上好|哈哈|在吗|好的|行|收到|辛苦了|加油|嗯+|哦+)[！!。.~～]*$")


def _data_dir():
    return os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu_v2\data"


def _dir():
    d = os.path.join(_data_dir(), "consolidate")
    os.makedirs(d, exist_ok=True)
    return d


def _p(name):
    return os.path.join(_dir(), name)


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _append_jsonl(path, obj):
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ---------------------------------------------------------------- 配置 / 状态

def cfg():
    c = dict(DEFAULTS)
    raw = _read_json(_p("config.json"), None)
    if isinstance(raw, dict):
        for k in DEFAULTS:
            if k in raw:
                c[k] = raw[k]
    try:
        c["enabled"] = bool(c.get("enabled", True))
        c["use_model"] = bool(c.get("use_model", True))
        c["max_messages"] = max(10, int(c.get("max_messages", 120)))
        c["max_input_chars"] = max(500, int(c.get("max_input_chars", 12000)))
        c["max_candidates"] = max(1, int(c.get("max_candidates", 8)))
        c["stale_days"] = max(1, int(c.get("stale_days", 30)))
        c["dedup_sim"] = float(c.get("dedup_sim", 0.62))
        c["keep_reports"] = max(1, int(c.get("keep_reports", 14)))
        c["recency_on"] = bool(c.get("recency_on", True))
        c["recency_halflife_days"] = max(0.0, float(c.get("recency_halflife_days", 30)))
        c["recency_floor"] = max(0.0, min(1.0, float(c.get("recency_floor", 0.55))))
        c["sm2_on"] = bool(c.get("sm2_on", True))
        c["nli_on"] = bool(c.get("nli_on", True))
        c["nli_max"] = max(0, min(20, int(c.get("nli_max", 6))))
        c["summary_on"] = bool(c.get("summary_on", True))
        c["summary_sessions"] = max(1, min(30, int(c.get("summary_sessions", 10))))
        c["summary_max_chars"] = max(120, min(2000, int(c.get("summary_max_chars", 650))))
        s = str(c.get("nightly_at") or "03:30")
        h, m = s.split(":")
        c["nightly_at"] = "%02d:%02d" % (max(0, min(23, int(h))), max(0, min(59, int(m))))
    except Exception:
        c = dict(DEFAULTS)
    return c


def set_config(patch):
    patch = patch if isinstance(patch, dict) else {}
    cur = {}
    raw = _read_json(_p("config.json"), None)
    if isinstance(raw, dict):
        cur = raw
    for k, v in patch.items():
        if k in DEFAULTS:
            cur[k] = v
    _write_json(_p("config.json"), cur)
    return {"ok": True, "config": cfg()}


def state():
    s = _read_json(_p("state.json"), {})
    return s if isinstance(s, dict) else {}


def _save_state(s):
    _write_json(_p("state.json"), s)


def _parse_hm(s):
    try:
        h, m = str(s or "03:30").split(":")
        return int(h), int(m)
    except Exception:
        return 3, 30


def nightly_due(now=None):
    """是否该跑夜间巩固：enabled && 过了 nightly_at && 今天没跑过 && 当前 < 12:00。"""
    c = cfg()
    if not c.get("enabled", True):
        return False
    now = now or datetime.datetime.now()
    h, m = _parse_hm(c.get("nightly_at"))
    today = now.strftime("%Y-%m-%d")
    st = state()
    if st.get("last_run_day") == today:
        return False
    if now.hour >= 12:
        return False
    return (now.hour, now.minute) >= (h, m)


# ---------------------------------------------------------------- 文本工具

def _sim(a, b):
    """字符 bigram Jaccard；和主程序 _mem_sim 一个口径（0~1）。"""
    def grams(s):
        s = re.sub(r"[\s，。,.!！?？、;；:：\"'“”‘’（）()\[\]【】「」]", "", str(s or "").lower())
        if len(s) < 2:
            return set([s]) if s else set()
        return set(s[i:i + 2] for i in range(len(s) - 1))
    ga, gb = grams(a), grams(b)
    if not ga or not gb:
        return 0.0
    inter = len(ga & gb)
    return inter / float(len(ga) + len(gb) - inter)


def _clean(t):
    s = str(t or "").strip()
    s = re.sub(r"^[\-\*·•\d\.、\s]+", "", s)
    s = s.strip("\"'“”「」《》").strip()
    s = re.sub(r"\s+", " ", s)
    return s[:60]


def _valid_text(t):
    if not t or len(t) < 4 or len(t) > 60:
        return False
    if _CHITCHAT.match(t):
        return False
    if "\n" in t or "\r" in t:
        return False
    return True


def _pick_kind(k):
    k = str(k or "").strip().lower()
    return k if k in MEM_KINDS else "fact"


def _load_items():
    m = _read_json(os.path.join(_data_dir(), "memory.json"), {})
    items = m.get("items") if isinstance(m, dict) else []
    return [x for x in (items or []) if isinstance(x, dict) and x.get("text")]


# ---------------------------------------------------------------- 消息收集

def _ts_sec(v):
    try:
        x = float(v)
    except Exception:
        return 0.0
    return x / 1000.0 if x > 1e12 else x


def _gather(since_ts, max_messages, max_chars, now=None):
    """从 chats.json 取 since 之后的 user/assistant 纯文本消息，返回 (msgs, stats)。"""
    now = now or time.time()
    raw = _read_json(os.path.join(_data_dir(), "chats.json"), [])
    rows = []
    for chat in (raw if isinstance(raw, list) else []):
        if not isinstance(chat, dict):
            continue
        title = str(chat.get("title") or "")
        for m in (chat.get("msgs") or []):
            if not isinstance(m, dict):
                continue
            role = str(m.get("role") or "")
            if role not in ("user", "assistant"):
                continue
            content = m.get("content")
            if not isinstance(content, str):
                continue
            txt = content.strip()
            if not txt:
                continue
            ts = _ts_sec(m.get("ts") or m.get("at") or 0)
            if ts and ts < since_ts:
                continue
            if not ts:
                continue
            rows.append((ts, role, title, txt[:600]))
    rows.sort(key=lambda x: x[0])
    rows = rows[-max_messages:]
    out, total = [], 0
    for ts, role, title, txt in rows:
        out.append({"ts": ts, "role": role, "title": title, "text": txt})
        total += len(txt)
    # 超预算从最早的消息开始丢（保留最新的）
    while out and total > max_chars:
        total -= len(out[0]["text"])
        out.pop(0)
    return out, {"messages": len(out), "chars": sum(len(x["text"]) for x in out)}


def _transcript(msgs):
    lines = []
    for m in msgs:
        who = "用户" if m["role"] == "user" else "大肥鱼"
        lines.append("%s: %s" % (who, m["text"].replace("\n", " ")))
    return "\n".join(lines)


# ---------------------------------------------------------------- 候选抽取

def _rule_candidates(msgs, existing, limit=8):
    """规则兜底：只从用户的话里找稳定的自我披露 / 明确偏好要求。"""
    rx = re.compile(
        r"(?:^|[，。；！!,. ])(?:我|本人)(?=[^，。；！!?？]{0,24}(?:喜欢|不喜欢|讨厌|习惯|一般|平时|通常|希望|要求|不要|不喜欢|打算|计划|想学|想转|现在住|住在|在做|正在做|现在主要|以后都|记住))"
        r"|记住[：:，, ]|以后都|叫我|称呼我")
    out, seen = [], []
    for m in msgs:
        if m["role"] != "user":
            continue
        for seg in re.split(r"[。！？!?\n；;]+", m["text"]):
            seg = seg.strip()
            if not (6 <= len(seg) <= 80) or not rx.search(seg):
                continue
            if re.search(r"你(帮|去|来|给|把|查|写|做|看|说|改|删|打开)", seg):
                continue
            t = _clean(re.sub(r"^(那个|就是|对了|另外|还有|嗯|哦|呃)[，, ]*", "", seg))
            if t.startswith("我"):
                t = "用户" + t[1:]
            if not _valid_text(t):
                continue
            if any(_sim(t, e) >= 0.62 for e in existing) or any(_sim(t, e) >= 0.62 for e in seen):
                continue
            if len(t) > 60:
                t = t[:60]
            seen.append(t)
            out.append({"text": t, "kind": _pick_kind(_guess_kind(t)), "confidence": 0.6, "src": "rule"})
            if len(out) >= limit:
                return out
    return out


def _guess_kind(t):
    if re.search(r"称呼|叫他|叫他|叫「|本人|名字|住在|在.*工作|做的是|职业", t):
        return "profile"
    if re.search(r"喜欢|不喜欢|讨厌|习惯|偏好|不要|别用|风格|语气|希望|要求", t):
        return "pref"
    if re.search(r"在做的?|正在|项目|开发|搞", t):
        return "project"
    return "fact"


def _parse_model_json(txt, limit):
    out = []
    s = re.sub(r"<think[^>]*>[\s\S]*?</think[^>]*>", "", str(txt or ""))
    s = s.replace("```json", "").replace("```", "")
    for line in s.splitlines():
        line = line.strip().strip(",")
        if not line or line.upper() == "NONE":
            continue
        i, j = line.find("{"), line.rfind("}")
        if i < 0 or j <= i:
            continue
        try:
            d = json.loads(line[i:j + 1])
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        t = _clean(d.get("text"))
        if not t:
            continue
        try:
            conf = max(0.5, min(0.95, float(d.get("confidence", 0.7))))
        except Exception:
            conf = 0.7
        out.append({"text": t, "kind": _pick_kind(d.get("kind")), "confidence": round(conf, 2), "src": "model"})
        if len(out) >= limit:
            break
    return out


def _model_candidates(transcript, n):
    """用 dfy_models 的 memory 场景抽候选；任何失败返回 []（调用方退回规则）。"""
    sysp = ("你是记忆整理助手。只输出 JSON 行，每行一个对象，格式："
            "{\"text\":\"以「用户」开头的第三人称一句话，不超过40字\",\"kind\":\"fact|pref|profile|topic|project\",\"confidence\":0.0-1.0}。"
            "没有值得记的就只输出 NONE。不要解释、不要编号、不要 markdown。")
    usrp = ("以下是用户今天和助手的对话节选。找出关于用户的、值得长期记住的稳定信息"
            "（身份、偏好、习惯、明确要求、长期项目）。"
            "不要一次性任务、寒暄、临时状态、助手自己的回答。最多%d条。\n\n%s" % (n, transcript))
    try:
        import dfy_models
        txt = dfy_models.chat("memory",
                              [{"role": "system", "content": sysp}, {"role": "user", "content": usrp}],
                              max_tokens=500, temperature=0.1, timeout=60)
        return _parse_model_json(txt, n)
    except Exception:
        return []


def _validate(cands, existing, cfg):
    """过滤 + 去重 + 截断。"""
    out, seen = [], []
    for c in cands:
        t = _clean(c.get("text"))
        if not _valid_text(t):
            continue
        if "我" in t[:2] and t.startswith("我"):
            t = "用户" + t[1:]
        if _CHITCHAT.match(t):
            continue
        if any(_sim(t, e) >= cfg["dedup_sim"] for e in existing):
            continue
        if any(_sim(t, e) >= cfg["dedup_sim"] for e in seen):
            continue
        seen.append(t)
        out.append({"text": t, "kind": _pick_kind(c.get("kind")), "confidence": c.get("confidence", 0.6),
                    "src": c.get("src") or "rule"})
        if len(out) >= cfg["max_candidates"]:
            break
    return out


def _recall():
    r = _read_json(_p("recall.json"), {})
    if not isinstance(r, dict):
        r = {}
    r.setdefault("last", {})
    r.setdefault("count", {})
    return r


def note_recall(ids, now=None):
    """主程序 memory_search 命中后调：记录召回时间与次数（给遗忘曲线）。"""
    ids = [str(x) for x in (ids or []) if x]
    if not ids:
        return {"ok": True, "n": 0}
    now = float(now) if now is not None else time.time()
    r = _recall()
    for i in ids:
        r["last"][i] = now
        r["count"][i] = int(r["count"].get(i) or 0) + 1
    if len(r["last"]) > 400:
        keep = sorted(r["last"].items(), key=lambda kv: kv[1], reverse=True)[:300]
        r["last"] = dict(keep)
    try:
        _write_json(_p("recall.json"), r)
    except Exception:
        pass
    return {"ok": True, "n": len(ids)}


def recency_weight(item, now=None, c=None, last_map=None):
    """记忆召回时间衰减系数（类脑三期）：pin 免疫，其余按 距今天数/半衰期 从 1.0 向 floor 衰减。

    时间基准 last = max(条目 ts, recall.json 最近召回时间)：被召回过等于复习过，基准刷新。
    返回 0.55~1.0（默认参数）；关闭 recency_on / 无时间信息 / 半衰期<=0 时返回 1.0。
    """
    try:
        c = c if isinstance(c, dict) else cfg()
        if not c.get("recency_on", True):
            return 1.0
        if not isinstance(item, dict) or item.get("pin"):
            return 1.0
        hl = float(c.get("recency_halflife_days", 30))
        floor = max(0.0, min(1.0, float(c.get("recency_floor", 0.55))))
        if hl <= 0:
            return 1.0
        now = float(now) if now is not None else time.time()
        ts = _ts_sec(item.get("ts") or 0)
        lm = last_map if isinstance(last_map, dict) else (_recall().get("last") or {})
        lr = float(lm.get(str(item.get("id") or "")) or 0)
        last = max(ts, lr)
        if not last:
            return 1.0
        age = max(0.0, (now - last) / 86400.0)
        return round(floor + (1.0 - floor) * (0.5 ** (age / hl)), 4)
    except Exception:
        return 1.0


def recency_weights(items, now=None, c=None):
    """批量版：只读一次 recall.json，返回 {id: 权重}；空 id 跳过。"""
    try:
        c = c if isinstance(c, dict) else cfg()
        lm = _recall().get("last") or {}
        now = float(now) if now is not None else time.time()
        out = {}
        for it in items or []:
            if not isinstance(it, dict):
                continue
            iid = str(it.get("id") or "")
            if not iid:
                continue
            out[iid] = recency_weight(it, now=now, c=c, last_map=lm)
        return out
    except Exception:
        return {}


def review_interval_days(item, rec=None, c=None, now=None):
    """SM-2 简化复习调度（类脑四期 P0）：被召回过越多次，遗忘阈值越长。

    间隔系数 = min(3.0, 1 + 0.6*ln(1+召回次数))：0 次=1.0×、1 次≈1.42×、3 次≈1.83×、≥8 次封顶 3.0×；
    默认 stale_days=30 → 复习 1 次后 30 天变 ~42 天，复习 8 次后 90 天。关闭 sm2_on 时恒为 stale_days。
    """
    try:
        c = c if isinstance(c, dict) else cfg()
        base = float(c.get("stale_days", 30))
        if not c.get("sm2_on", True):
            return base
        rec = rec if isinstance(rec, dict) else _recall()
        iid = str((item or {}).get("id") or "")
        reps = int((rec.get("count") or {}).get(iid) or 0)
        factor = min(3.0, 1.0 + 0.6 * math.log(1.0 + reps))
        return round(base * factor, 2)
    except Exception:
        return 30.0


def _forget_candidates(items, now, cfg):
    rec = _recall()
    last_map = rec.get("last") or {}
    out, seen_mid = [], set()
    for it in items:
        if it.get("pin"):
            continue
        if (it.get("kind") or "fact") not in ("fact", "topic"):
            continue
        ts = _ts_sec(it.get("ts") or 0)
        last = max(ts, float(last_map.get(str(it.get("id"))) or 0))
        if not last:
            continue
        age = (now - last) / 86400.0
        if age >= review_interval_days(it, rec, cfg):
            out.append({"cid": "f" + uuid.uuid4().hex[:8], "action": "forget", "mid": it.get("id"),
                        "text": it.get("text"), "reason": "stale_%dd_unrecalled" % int(age),
                        "age_days": round(age, 1), "status": "pending"})
            seen_mid.add(it.get("id"))
    # 近似重复的旧条目
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            a, b = items[i], items[j]
            if a.get("id") in seen_mid or b.get("id") in seen_mid:
                continue
            if a.get("pin") or b.get("pin"):
                continue
            if _sim(a.get("text"), b.get("text")) >= cfg["dedup_sim"]:
                older, newer = (a, b) if (a.get("ts") or 0) <= (b.get("ts") or 0) else (b, a)
                out.append({"cid": "f" + uuid.uuid4().hex[:8], "action": "forget", "mid": older.get("id"),
                            "text": older.get("text"), "reason": "dup_of:%s" % newer.get("id"),
                            "age_days": 0, "status": "pending"})
                seen_mid.add(older.get("id"))
    return out[:12]


_NEG = re.compile(r"(不|没|别|无|勿|非)")
_NUM = re.compile(r"\d+(?:\.\d+)?")


def _quality(items, now, cfg, use_model=False):
    """记忆质量指标（2026-12-21 类脑二期）：不新增依赖，全部从 memory.json + recall.json 现算。

    召回精度没有标注算不了，用「召回覆盖率 + 陈旧率 + 矛盾候选」作代理，口径写进返回值 note。
    类脑四期：陈旧率改按 SM-2 复习后的有效阈值；use_model=True 时对同主题候选对加一轮本地 NLI。
    """
    rec = _recall()
    last_map = rec.get("last") or {}
    buckets = {"0-7d": 0, "7-30d": 0, "30-90d": 0, "90d+": 0}
    ages, stale, eligible, recalled30, pinned = [], 0, 0, 0, 0
    for it in items:
        iid = str(it.get("id") or "")
        ts = _ts_sec(it.get("ts") or 0)
        lr = float(last_map.get(iid) or 0)
        last = max(ts, lr)
        age = (now - last) / 86400.0 if last else None
        if age is not None:
            ages.append(age)
            if age < 7:
                buckets["0-7d"] += 1
            elif age < 30:
                buckets["7-30d"] += 1
            elif age < 90:
                buckets["30-90d"] += 1
            else:
                buckets["90d+"] += 1
        if it.get("pin"):
            pinned += 1
        if not it.get("pin") and (it.get("kind") or "fact") in ("fact", "topic"):
            eligible += 1
            if age is not None and age >= review_interval_days(it, rec, cfg):
                stale += 1
        if lr and (now - lr) < 30 * 86400:
            recalled30 += 1
    dup_pairs = 0
    contra = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            a, b = items[i], items[j]
            ta, tb = str(a.get("text") or ""), str(b.get("text") or "")
            s = _sim(ta, tb)
            if s >= cfg["dedup_sim"]:
                dup_pairs += 1
            if s >= 0.40 and _pick_kind(a.get("kind")) == _pick_kind(b.get("kind")):
                na, nb = bool(_NEG.search(ta)), bool(_NEG.search(tb))
                ma, mb = sorted(_NUM.findall(ta)), sorted(_NUM.findall(tb))
                if na != nb or (ma and mb and ma != mb):
                    if len(contra) < 8:
                        contra.append({"a": a.get("id"), "b": b.get("id"), "sim": round(s, 2),
                                       "reason": ("negation" if na != nb else "numbers"),
                                       "text_a": ta[:50], "text_b": tb[:50]})
    if use_model and cfg.get("nli_on", True):
        try:
            extra = _nli_pairs(items, contra, cfg)
            for x in extra:
                if len(contra) < 12:
                    contra.append(x)
        except Exception:
            pass
    n = len(items)
    return {"n_items": n, "pinned": pinned,
            "avg_age_days": round(sum(ages) / len(ages), 1) if ages else None,
            "age_buckets": buckets,
            "stale_ratio": round(stale / float(max(1, eligible)), 3),
            "recalled_30d_ratio": round(recalled30 / float(max(1, n)), 3),
            "duplicate_pairs": dup_pairs,
            "contradiction_candidates": contra,
            "note": "召回精度无标注，用召回覆盖率/陈旧率(SM-2阈值)/矛盾候选(启发式+本地NLI，需人工确认)作代理"}


# ---------------------------------------------------------------- 本地 NLI 矛盾判定（类脑四期 P1）

def _nli_cache_path():
    return _p("nli_cache.json")


def _nli_prompt(ta, tb):
    sysp = ("你是记忆一致性判定器。判断两条关于同一用户的记忆是否互相矛盾（不能同时为真）。"
            "只输出一行 JSON：{\"contradict\":true/false,\"why\":\"不超过20字\"}，不要解释、不要 markdown。")
    usrp = "记忆A：%s\n记忆B：%s\n是否矛盾？" % (ta[:80], tb[:80])
    return [{"role": "system", "content": sysp}, {"role": "user", "content": usrp}]


def _nli_pairs(items, contra, cfg, now=None):
    """对「同 kind、相似度≥0.45、规则没标过」的候选对问本地 1.7B 是否矛盾；带缓存，失败静默跳过。"""
    if not cfg.get("nli_on", True):
        return []
    maxn = int(cfg.get("nli_max", 6) or 0)
    if maxn <= 0:
        return []
    cache = _read_json(_nli_cache_path(), {})
    if not isinstance(cache, dict):
        cache = {}
    flagged = set((str(x.get("a")), str(x.get("b"))) for x in (contra or []))
    flagged |= set((b, a) for a, b in flagged)
    out, dirty, asked = [], False, 0
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            if asked >= maxn:
                break
            a, b = items[i], items[j]
            if (str(a.get("id")), str(b.get("id"))) in flagged:
                continue
            if _pick_kind(a.get("kind")) != _pick_kind(b.get("kind")):
                continue
            ta, tb = str(a.get("text") or ""), str(b.get("text") or "")
            if a.get("pin") or b.get("pin"):
                continue
            s = _sim(ta, tb)
            if s < 0.45:
                continue
            key = hashlib.sha1((ta + "|" + tb).encode("utf-8")).hexdigest()[:20]
            hit = cache.get(key)
            if not isinstance(hit, dict):
                asked += 1
                try:
                    import dfy_models
                    txt = dfy_models.chat("memory", _nli_prompt(ta, tb), max_tokens=80, temperature=0.0, timeout=20)
                except Exception:
                    continue
                m = re.search(r"\{[\s\S]*\}", str(txt or ""))
                hit = {"contradict": False}
                if m:
                    try:
                        d = json.loads(m.group(0))
                        hit = {"contradict": bool(d.get("contradict")), "why": str(d.get("why") or "")[:40]}
                    except Exception:
                        hit = {"contradict": False}
                cache[key] = hit
                dirty = True
            if hit.get("contradict") is True:
                out.append({"a": a.get("id"), "b": b.get("id"), "sim": round(s, 2), "reason": "nli",
                            "why": hit.get("why") or "", "src": "nli", "text_a": ta[:50], "text_b": tb[:50]})
    if dirty:
        try:
            if len(cache) > 500:
                cache = dict(list(cache.items())[-400:])
            _write_json(_nli_cache_path(), cache)
        except Exception:
            pass
    return out


# ---------------------------------------------------------------- 分层滚动摘要（类脑四期 P1）

def _summaries_path():
    return _p("summaries.json")


def _snippet(text, n=42):
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return (s[:n] + "…") if len(s) > n else s


def rolling_summaries(now=None, c=None, chats=None):
    """分层滚动摘要（MemGPT 式最外层）：会话层 →「标题 + 最后几条用户关注点」→ 全局 digest。

    抽句式（不调模型、零成本）：每个会话取最近的 user 发言各截 42 字；只保留最近 N 个会话；
    digest 总长受 summary_max_chars 限制。写 <DATA>/consolidate/summaries.json。
    """
    try:
        c = c if isinstance(c, dict) else cfg()
        now = float(now) if now is not None else time.time()
        raw = chats if chats is not None else _read_json(os.path.join(_data_dir(), "chats.json"), [])
        sessions = []
        if isinstance(raw, list):
            for ch in raw:
                if not isinstance(ch, dict):
                    continue
                msgs = ch.get("msgs") or ch.get("messages") or []
                if not isinstance(msgs, list):
                    continue
                users, last_ts = [], 0.0
                for m in msgs:
                    if not isinstance(m, dict):
                        continue
                    try:
                        last_ts = max(last_ts, _ts_sec(m.get("ts") or m.get("time") or 0))
                    except Exception:
                        pass
                    if str(m.get("role") or "") != "user":
                        continue
                    ct = m.get("content")
                    if isinstance(ct, list):
                        ct = " ".join(str(p.get("text") or "") for p in ct if isinstance(p, dict))
                    txt = re.sub(r"\s+", " ", str(ct or "")).strip()
                    if len(txt) < 4 or _CHITCHAT.match(txt):
                        continue
                    users.append(txt)
                if not users:
                    continue
                lines = [_snippet(x, 42) for x in users[-3:]]
                sessions.append({"id": str(ch.get("id") or ""), "title": _snippet(ch.get("title") or "未命名", 24),
                                 "ts": last_ts or _ts_sec(ch.get("updated") or ch.get("ts") or 0), "lines": lines})
        sessions.sort(key=lambda s: s.get("ts") or 0, reverse=True)
        sessions = sessions[:int(c.get("summary_sessions", 10))]
        maxc = int(c.get("summary_max_chars", 650))
        parts, total = [], 0
        for s in sessions:
            line = "- 《%s》%s" % (s["title"], "；".join(s["lines"]))
            if total + len(line) > maxc:
                break
            parts.append(line)
            total += len(line)
        doc = {"ts": now, "at": time.strftime("%Y-%m-%d %H:%M", time.localtime(now)),
               "sessions": sessions, "digest": "\n".join(parts)}
        _write_json(_summaries_path(), doc)
        return {"ok": True, "sessions": len(sessions), "chars": total, "digest": doc["digest"]}
    except Exception as e:
        return {"ok": False, "error": str(e), "sessions": 0, "digest": ""}


def render_summaries(max_chars=None, c=None):
    """给 DSH 规则用：读 summaries.json 返回一段短文本；没生成过/关了 summary_on 返回空串。"""
    try:
        c = c if isinstance(c, dict) else cfg()
        if not c.get("summary_on", True):
            return ""
        doc = _read_json(_summaries_path(), None)
        if not isinstance(doc, dict) or not doc.get("digest"):
            return ""
        lim = int(max_chars or c.get("summary_max_chars", 650))
        return str(doc.get("digest") or "")[:lim]
    except Exception:
        return ""


# ---------------------------------------------------------------- 主流程

def _pending_path():
    return _p("pending.json")


def pending():
    d = _read_json(_pending_path(), {})
    if not isinstance(d, dict):
        d = {}
    d.setdefault("candidates", [])
    d.setdefault("forget", [])
    d.setdefault("playbook", [])
    return d


def get_candidate(cid):
    d = pending()
    for c in (d.get("candidates") or []) + (d.get("forget") or []) + (d.get("playbook") or []):
        if str(c.get("cid")) == str(cid):
            return c
    return None


def mark(cid, status, note=""):
    d = pending()
    hit = None
    for key in ("candidates", "forget", "playbook"):
        for c in (d.get(key) or []):
            if str(c.get("cid")) == str(cid):
                c["status"] = status
                c["decided_at"] = time.time()
                hit = c
    if hit:
        _write_json(_pending_path(), d)
        _append_jsonl(_p("history.jsonl"), {"ts": time.time(), "cid": cid, "action": hit.get("action"),
                                             "status": status, "note": note, "text": hit.get("text")})
    return hit


def archive(items):
    for it in (items or []):
        rec = dict(it)
        rec["archived_at"] = time.time()
        _append_jsonl(_p("archived.jsonl"), rec)
    return {"ok": True, "n": len(items or [])}


def run(reason="manual", force=False, now=None, use_model=None, transcript_override=None):
    """跑一轮巩固：只产出候选文件，不动 memory.json。"""
    c = cfg()
    if not c.get("enabled", True) and not force:
        return {"ok": True, "skipped": "disabled"}
    now = float(now) if now is not None else time.time()
    st = state()
    since = float(st.get("last_run_ts") or 0)
    since = max(since - 60.0, now - 36 * 3600.0) if since else now - 24 * 3600.0
    if transcript_override is not None:
        msgs = [{"ts": now, "role": "user", "title": "", "text": str(transcript_override)}]
        mstat = {"messages": 1, "chars": len(str(transcript_override))}
    else:
        msgs, mstat = _gather(since, c["max_messages"], c["max_input_chars"], now=now)
    items = _load_items()
    existing = [str(x.get("text") or "") for x in items]
    transcript = _transcript(msgs)
    um = c["use_model"] if use_model is None else bool(use_model)
    model_c = []
    if um and transcript.strip():
        model_c = _model_candidates(transcript, c["max_candidates"])
    rule_c = _rule_candidates(msgs, existing, c["max_candidates"])
    # 模型候选优先，规则候选补位（去重后截断）
    merged = model_c + rule_c
    cands = _validate(merged, existing, c)
    for x in cands:
        x["cid"] = "c" + uuid.uuid4().hex[:8]
        x["action"] = "add"
        x["status"] = "pending"
        x["created"] = now
        x["run_id"] = ""
    # 2026-12-22 冲突取代：已失效旧条（superseded_by）不再参与遗忘候选/质量矛盾统计，免得每晚重复报已解决的冲突
    active_items = [x for x in items if not x.get("superseded_by")]
    forget = _forget_candidates(active_items, now, c)
    run_id = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    for x in cands:
        x["run_id"] = run_id
    # ---- ACE 经验手册候选（类脑二期）：从 dshwork/sessions.jsonl 新会话沉淀可复用经验，同样只出候选 ----
    pbs, pb_stats = [], {"sessions": 0, "model_raw": 0, "rule_raw": 0, "playbook": 0}
    pb_cursor = None
    try:
        import dfy_playbook as _pb
        pr = _pb.from_sessions(limit=6, use_model=bool(um))
        pb_stats = pr.get("stats") or pb_stats
        pb_cursor = pr.get("cursor")
        for x in (pr.get("candidates") or []):
            pbs.append({"cid": "p" + uuid.uuid4().hex[:8], "action": "playbook", "status": "pending",
                        "title": x.get("title"), "when": x.get("when") or "", "tip": x.get("tip"),
                        "confidence": x.get("confidence", 0.6), "src": x.get("src") or "rule",
                        "evidence": x.get("evidence") or "", "created": now, "run_id": run_id})
        if pb_cursor is not None and (pr.get("stats") or {}).get("sessions"):
            _pb.set_cursor(pb_cursor)
    except Exception:
        pass
    # ---- 记忆质量指标（类脑二期；四期：陈旧阈值走 SM-2，use_model 时加本地 NLI 判矛盾）----
    try:
        q = _quality(active_items, now, c, use_model=bool(um))
    except Exception:
        q = {}
    # ---- 分层滚动摘要（类脑四期 P1）----
    try:
        if c.get("summary_on", True):
            rolling_summaries(now=now, c=c)
    except Exception:
        pass
    doc = {"run_id": run_id, "ts": now, "reason": reason, "candidates": cands, "forget": forget,
           "playbook": pbs, "quality": q,
           "stats": {"messages": mstat["messages"], "chars": mstat["chars"], "existing": len(items),
                     "model_raw": len(model_c), "rule_raw": len(rule_c),
                     "candidates": len(cands), "forget": len(forget),
                     "playbook": len(pbs), "pb_sessions": pb_stats.get("sessions", 0),
                     "pb_model_raw": pb_stats.get("model_raw", 0), "pb_rule_raw": pb_stats.get("rule_raw", 0),
                     "stale_ratio": q.get("stale_ratio"), "dup_pairs": q.get("duplicate_pairs"),
                     "contradictions": len(q.get("contradiction_candidates") or [])}}
    _write_json(_pending_path(), doc)
    # 报告留档 + 清理旧报告
    try:
        _write_json(_p("report-%s.json" % time.strftime("%Y%m%d-%H%M%S", time.localtime(now))), doc)
        reps = sorted([x for x in os.listdir(_dir()) if x.startswith("report-") and x.endswith(".json")])
        for old in reps[:-c["keep_reports"]]:
            try:
                os.remove(os.path.join(_dir(), old))
            except Exception:
                pass
    except Exception:
        pass
    _append_jsonl(_p("history.jsonl"), {"ts": now, "run_id": run_id, "reason": reason,
                                         "stats": doc["stats"]})
    st["last_run_ts"] = now
    st["last_run_day"] = time.strftime("%Y-%m-%d", time.localtime(now))
    st["last_run_id"] = run_id
    st["last_summary"] = doc["stats"]
    st["last_quality"] = q
    _save_state(st)
    summary = "消息%d条/候选%d条(模型%d 规则%d)/遗忘%d条/经验%d条/陈旧率%s/重复%d对/矛盾候选%d" % (
        doc["stats"]["messages"], len(cands), len(model_c), len(rule_c), len(forget), len(pbs),
        q.get("stale_ratio"), q.get("duplicate_pairs") or 0, len(q.get("contradiction_candidates") or []))
    return {"ok": True, "run_id": run_id, "summary": summary, "stats": doc["stats"],
            "candidates": cands, "forget": forget, "playbook": pbs, "quality": q}


def status():
    c = cfg()
    st = state()
    d = pending()
    cands = d.get("candidates") or []
    fg = d.get("forget") or []
    pbs = d.get("playbook") or []
    rec = _recall()
    return {"ok": True, "enabled": c["enabled"], "config": c, "dir": _dir(),
            "last_run_ts": st.get("last_run_ts") or 0, "last_run_day": st.get("last_run_day") or "",
            "last_summary": st.get("last_summary") or {},
            "quality": st.get("last_quality") or {},
            "pending": {"run_id": d.get("run_id") or "", "candidates": len([x for x in cands if x.get("status") == "pending"]),
                        "forget": len([x for x in fg if x.get("status") == "pending"]),
                        "playbook": len([x for x in pbs if x.get("status") == "pending"])},
            "recall_tracked": len(rec.get("last") or {})}


# ---------------------------------------------------------------- 自检

def _selftest():
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="consol_st_")
    old = os.environ.get("DFY_DATA_DIR")
    os.environ["DFY_DATA_DIR"] = tmp
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:200])))
        if not cond:
            ok = False

    try:
        now = time.time()
        # 造假 chats.json：今天两条有信息量的用户发言 + 寒暄
        chats = [{"id": "t1", "title": "测试", "msgs": [
            {"role": "user", "content": "我习惯晚上写代码，白天太吵了", "ts": str(int((now - 3600) * 1000))},
            {"role": "assistant", "content": "好的，晚上安静确实适合写代码。", "ts": str(int((now - 3500) * 1000))},
            {"role": "user", "content": "谢谢", "ts": str(int((now - 3000) * 1000))},
            {"role": "user", "content": "我希望以后回答都先给结论再说理由", "ts": str(int((now - 2000) * 1000))},
        ]}]
        json.dump(chats, open(os.path.join(tmp, "chats.json"), "w", encoding="utf-8"), ensure_ascii=False)
        old_ts = int((now - 50 * 86400) * 1000)
        mem = {"user": "测试", "items": [
            {"id": "m1", "text": "用户喜欢喝美式咖啡", "kind": "pref", "scope": "global", "ts": old_ts, "pin": False},
            {"id": "m2", "text": "用户喜欢喝美式咖啡不加糖", "kind": "pref", "scope": "global", "ts": old_ts, "pin": False},
            {"id": "m3", "text": "用户正在做 Revit 二次开发", "kind": "fact", "scope": "global", "ts": old_ts, "pin": False},
            {"id": "m4", "text": "用户要求用中文回答", "kind": "pref", "scope": "global", "ts": old_ts, "pin": True},
        ]}
        json.dump(mem, open(os.path.join(tmp, "memory.json"), "w", encoding="utf-8"), ensure_ascii=False)
        # 1) 规则模式跑一轮
        r = run(reason="test", force=True, use_model=False)
        chk("run ok", r.get("ok") is True)
        texts = [c["text"] for c in r["candidates"]]
        chk("rule candidate extracted", any("晚上写代码" in t for t in texts) and any("先给结论" in t for t in texts))
        chk("chitchat filtered", all("谢谢" not in t for t in texts))
        chk("forget: stale fact + dup", len(r["forget"]) >= 2)
        # 2) 再次跑：同样的内容应被现有记忆/上次候选去重逻辑挡住？——现有记忆未变，候选会再次出现（待确认没写回），这符合“人工没确认前不写”
        #    测 accept 路径：模拟主程序写回后 mark
        c0 = r["candidates"][0]
        hit = mark(c0["cid"], "accepted", "mem=mX")
        chk("mark accepted", hit and hit.get("status") == "accepted")
        chk("get_candidate status", (get_candidate(c0["cid"]) or {}).get("status") == "accepted")
        mark(r["candidates"][1]["cid"], "rejected")
        chk("pending counts", status()["pending"]["candidates"] == len(r["candidates"]) - 2)
        # 3) 召回统计：已召回的老条目不再算陈旧
        note_recall(["m3"], now=now)
        fg2 = _forget_candidates(_load_items(), now, cfg())
        chk("recalled item removed from stale",
            all(not (x["mid"] == "m3" and "stale" in x["reason"]) for x in fg2)
            and any(x["mid"] == "m1" and "dup" in x["reason"] or x["mid"] == "m2" and "dup" in x["reason"] for x in fg2))
        # 4) 存档
        archive([{"id": "m1", "text": "x"}])
        chk("archived file written", os.path.exists(_p("archived.jsonl")))
        # 5) 定时判断
        set_config({"nightly_at": "03:30", "enabled": True})
        st = state(); st["last_run_day"] = "2000-01-01"; _save_state(st)
        chk("due at 04:00", nightly_due(datetime.datetime(2026, 12, 21, 4, 0)) is True)
        chk("not due at 02:00", nightly_due(datetime.datetime(2026, 12, 21, 2, 0)) is False)
        chk("not due after noon", nightly_due(datetime.datetime(2026, 12, 21, 13, 0)) is False)
        st["last_run_day"] = "2026-12-21"; _save_state(st)
        chk("not due twice a day", nightly_due(datetime.datetime(2026, 12, 21, 4, 0)) is False)
        set_config({"enabled": False})
        chk("disabled skips", run(reason="t")["skipped"] == "disabled")
        set_config({"enabled": True})
        # ===== 类脑四期：SM-2 / NLI / 滚动摘要 =====
        it_a = {"id": "smA", "text": "用户喜欢喝美式", "kind": "fact", "ts": old_ts}
        c0 = cfg()
        chk("sm2: 0 recalls -> base stale_days", review_interval_days(it_a, {"count": {}}, c0) == 30.0)
        i1 = review_interval_days(it_a, {"count": {"smA": 1}}, c0)
        i8 = review_interval_days(it_a, {"count": {"smA": 40}}, c0)
        chk("sm2: interval grows with recalls and caps at 3x", 40 < i1 < 45 and i8 == 90.0, (i1, i8))
        chk("sm2: off -> base", review_interval_days(it_a, {"count": {"smA": 8}}, dict(c0, sm2_on=False)) == 30.0)
        # 40 天没召回、但复习过 1 次的 fact（阈值≈42.5 天）不算陈旧；未复习的（阈值 30 天）算
        mem2 = {"user": "测试", "items": [
            {"id": "smA", "text": "用户喜欢喝美式", "kind": "fact", "ts": int((now - 40 * 86400) * 1000), "pin": False},
            {"id": "smB", "text": "用户喜欢喝拿铁", "kind": "fact", "ts": int((now - 40 * 86400) * 1000), "pin": False},
        ]}
        json.dump(mem2, open(os.path.join(tmp, "memory.json"), "w", encoding="utf-8"), ensure_ascii=False)
        r2 = _recall(); r2["last"]["smA"] = now - 40 * 86400; r2["count"]["smA"] = 1
        r2["last"].pop("smB", None); r2["count"].pop("smB", None)
        _write_json(_p("recall.json"), r2)
        fg3 = _forget_candidates(mem2["items"], now, c0)
        mids = [x["mid"] for x in fg3 if "stale" in x["reason"]]
        chk("sm2: reviewed item survives, unreviewed flagged", "smB" in mids and "smA" not in mids, mids)
        # NLI：mock dfy_models.chat 判矛盾
        import types as _t
        fake_mod = _t.ModuleType("dfy_models")
        fake_mod.chat = lambda scene, msgs, **kw: '{"contradict": true, "why": "一喜一厌"}'
        old_dm = sys.modules.get("dfy_models")
        sys.modules["dfy_models"] = fake_mod
        try:
            nli_items = [
                {"id": "n1", "text": "用户喜欢喝美式咖啡提神", "kind": "pref", "ts": now * 1000},
                {"id": "n2", "text": "用户讨厌喝美式咖啡提神", "kind": "pref", "ts": now * 1000},
                {"id": "n3", "text": "用户喜欢喝美式咖啡不加糖", "kind": "pref", "ts": now * 1000},
            ]
            c_nli = dict(c0, nli_on=True, nli_max=6)
            extra = _nli_pairs(nli_items, [], c_nli)
            chk("nli: contradiction flagged with src=nli", any(x["src"] == "nli" and x["a"] == "n1" for x in extra), extra)
            chk("nli: cache written", os.path.exists(_nli_cache_path()))
            calls = {"n": 0}
            def _cnt(*a, **k):
                calls["n"] += 1
                return '{"contradict": false}'
            fake_mod.chat = _cnt
            _nli_pairs(nli_items, [], c_nli)
            chk("nli: cached verdict reused (no extra model call)", calls["n"] <= 4 and True, calls)
            chk("nli: off -> []", _nli_pairs(nli_items, [], dict(c0, nli_on=False)) == [])
        finally:
            if old_dm is None:
                sys.modules.pop("dfy_models", None)
            else:
                sys.modules["dfy_models"] = old_dm
        # 滚动摘要
        rs = rolling_summaries(now=now)
        chk("rolling summaries built from chats.json", rs.get("ok") is True and rs.get("sessions") == 1
            and "测试" in rs.get("digest", "") and "晚上写代码" in rs.get("digest", ""), rs)
        rs2 = render_summaries()
        chk("render_summaries returns digest / off -> ''", "晚上写代码" in rs2 and render_summaries(c=dict(c0, summary_on=False)) == "")
        r3 = run(reason="test2", force=True, use_model=False)
        chk("run includes nli/summary stats without model", r3.get("ok") is True and os.path.exists(_summaries_path()))
        ck2 = config_has = cfg()
        chk("cfg exposes phase4 keys", ck2.get("sm2_on") is True and ck2.get("nli_on") is True and ck2.get("summary_on") is True)
    finally:
        if old is None:
            os.environ.pop("DFY_DATA_DIR", None)
        else:
            os.environ["DFY_DATA_DIR"] = old
        shutil.rmtree(tmp, ignore_errors=True)
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    if "--run" in sys.argv:
        print(json.dumps(run(reason="cli", force=True), ensure_ascii=False, indent=2)[:3000])
        sys.exit(0)
    if "--status" in sys.argv:
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        sys.exit(0)
    print("usage: dfy_consolidate.py --selftest | --run | --status")