# -*- coding: utf-8 -*-
"""自主联想 watcher（资料库前沿化 C 档 S5）：种子 → 扩散激活 → 门控 → 候选队列。

不是训练神经网络：联想来自 library_index 的关联图（sem/cooc/struct/use 边）上的
扩散激活（PPR，见 dfy_library.activate_text），本模块只负责「什么时候允许联想、
结果怎么落盘」，并留反馈入口（Hebbian 可塑边走 dfy_library.feedback_chunk）。

文件（都在 <DFY_DATA_DIR>/library_index/ 下，可随时删，删后按默认重建）：
  assoc_config.json      开关与门控参数（可不存在）
  assoc_state.json       日配额 / 冷却 / 去重 / 上次触发
  assoc_candidates.json  候选联想（最多 50 条，surfaced 标记，供桌宠/界面取用）
"""
import json
import os
import re
import time

import dfy_library as L

ASSOC_DIR = os.path.dirname(L.INDEX_DB)
STATE_PATH = os.path.join(ASSOC_DIR, "assoc_state.json")
CAND_PATH = os.path.join(ASSOC_DIR, "assoc_candidates.json")
CFG_PATH = os.path.join(ASSOC_DIR, "assoc_config.json")

DEFAULTS = {
    "enabled": True,          # watcher 总开关
    "push_pet": False,        # 是否允许喂给桌宠碎碎念（默认只进候选队列）
    "daily_quota": 3,         # 每日最多推几条
    "quiet_start": 23,        # 安静时段起（含）
    "quiet_end": 8,           # 安静时段止（不含）
    "cooldown_hours": 24,     # 同一个 chunk 多久不再联想
    "novel_days": 7,          # 多少天内出现过的 chunk 视为不新颖
    "min_interval_min": 30,   # 两次建议最小间隔（分钟）
    "max_per_tick": 2,        # 单次最多几条
    "min_activation": 0.01,   # 激活值下限（PPR 原始值）
}


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, obj):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except Exception:
        pass


def cfg():
    c = dict(DEFAULTS)
    raw = _read_json(CFG_PATH, None)
    if isinstance(raw, dict):
        c.update({k: v for k, v in raw.items() if k in DEFAULTS})
    return c


def set_config(patch):
    """只允许改已知键，并按默认值类型校正；返回生效后的完整配置。"""
    if isinstance(patch, str):
        try:
            patch = json.loads(patch)
        except Exception:
            patch = {}
    if not isinstance(patch, dict):
        return {"ok": False, "error": "patch must be object"}
    c = dict(DEFAULTS)
    raw = _read_json(CFG_PATH, None)
    if isinstance(raw, dict):
        c.update({k: v for k, v in raw.items() if k in DEFAULTS})
    for k, v in patch.items():
        if k not in DEFAULTS:
            continue
        d = DEFAULTS[k]
        try:
            if isinstance(d, bool):
                v = bool(v) if not isinstance(v, str) else v.strip().lower() in ("1", "true", "on", "yes")
            elif isinstance(d, int):
                v = int(v)
            elif isinstance(d, float):
                v = float(v)
        except Exception:
            continue
        c[k] = v
    _write_json(CFG_PATH, c)
    return {"ok": True, "config": c}


def load_state():
    st = _read_json(STATE_PATH, None)
    if not isinstance(st, dict):
        st = {}
    st.setdefault("day", "")
    st.setdefault("daily_count", 0)
    st.setdefault("last_suggest_at", 0)
    st.setdefault("cooldown", {})
    st.setdefault("surfaced", [])
    return st


def save_state(st):
    _write_json(STATE_PATH, st)


def in_quiet_hours(hour, c=None):
    c = c or cfg()
    a = int(c.get("quiet_start", 23)) % 24
    b = int(c.get("quiet_end", 8)) % 24
    if a == b:
        return False
    if a < b:
        return a <= hour < b
    return hour >= a or hour < b


def tick(seed_text="", reason="manual", now=None, force=False):
    """尝试一次联想：门控全过才写候选。

    force=True 仅用于手动联调（跳过开关/安静时段/配额/间隔，但冷却与去重仍生效）。"""
    now = int(now or time.time())
    c = cfg()
    if not c.get("enabled", True) and not force:
        return {"ok": True, "skipped": "disabled"}
    if not force and in_quiet_hours(time.localtime(now).tm_hour, c):
        return {"ok": True, "skipped": "quiet_hours"}
    st = load_state()
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    if st.get("day") != day:
        st["day"] = day
        st["daily_count"] = 0
    if not force and int(st.get("daily_count", 0)) >= int(c.get("daily_quota", 3)):
        return {"ok": True, "skipped": "quota"}
    remain = int(c.get("daily_quota", 3)) - int(st.get("daily_count", 0))
    max_per_tick = int(c.get("max_per_tick", 2))
    if not force:
        if remain <= 0:
            return {"ok": True, "skipped": "quota"}
        max_per_tick = min(max_per_tick, remain)
    if not force and (now - int(st.get("last_suggest_at") or 0)) < int(c.get("min_interval_min", 30)) * 60:
        return {"ok": True, "skipped": "too_soon"}
    seed_text = (seed_text or "").strip()
    if not seed_text:
        return {"ok": True, "skipped": "no_seed"}
    try:
        cands = L.activate_text(seed_text, top=4)
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    cool = int(c.get("cooldown_hours", 24)) * 3600
    novel = int(c.get("novel_days", 7)) * 86400
    cd = st.get("cooldown") or {}
    surfaced = st.get("surfaced") or []
    recent = {x.get("cid") for x in surfaced if now - int(x.get("ts") or 0) < novel}
    eligible = []
    for a in cands:
        cid = a.get("cid")
        if cid is None:
            continue
        if float(a.get("activation") or 0) < float(c.get("min_activation", 0.01)):
            continue
        if now - int(cd.get(str(cid), 0)) < cool:
            continue
        if cid in recent:
            continue
        eligible.append(a)
    # 类脑四期 P0：MMR 多样性重排——几张联想卡片别都在说同一段
    def _bg(s):
        s = re.sub(r"\s+", "", str(s or "").lower())
        return set(s[i:i + 2] for i in range(max(0, len(s) - 1)))

    def _jsim(x, y):
        g1, g2 = _bg(x), _bg(y)
        return len(g1 & g2) / float(len(g1 | g2)) if (g1 or g2) else 0.0

    lam = float(c.get("mmr_lambda", 0.8))
    mx = max([float(a.get("activation") or 0) for a in eligible], default=1.0) or 1.0
    pool, picked = list(eligible), []
    while pool and len(picked) < max_per_tick:
        bi, bv = 0, -1e9
        for i, a in enumerate(pool):
            div = max([_jsim(a.get("snippet"), b.get("snippet")) for b in picked], default=0.0)
            v = lam * (float(a.get("activation") or 0) / mx) - (1.0 - lam) * div
            if v > bv:
                bi, bv = i, v
        picked.append(pool.pop(bi))
    if not picked:
        save_state(st)
        return {"ok": True, "skipped": "no_novel", "checked": len(cands)}
    items = []
    for a in picked:
        items.append({
            "cid": a["cid"], "rel": a.get("rel", ""), "heading": a.get("heading", ""),
            "offset": int(a.get("offset") or 0),
            "snippet": (a.get("snippet") or "").strip(),
            "activation": float(a.get("activation") or 0),
            "why": a.get("why", ""), "reason": reason,
            "seed": seed_text[:80], "ts": now, "surfaced": False,
        })
        cd[str(a["cid"])] = now
        surfaced.append({"cid": a["cid"], "ts": now})
    st["cooldown"] = cd
    st["surfaced"] = surfaced[-200:]
    st["daily_count"] = int(st.get("daily_count", 0)) + len(items)
    st["last_suggest_at"] = now
    save_state(st)
    cur = _read_json(CAND_PATH, [])
    if not isinstance(cur, list):
        cur = []
    _write_json(CAND_PATH, (items + cur)[:50])
    return {"ok": True, "reason": reason, "count": len(items), "items": items}


def feedback(cid, useful=True):
    """用户反馈：认可 → 相关边 ×1.15；否定 → ×0.8 且冷却拉长 3 天。"""
    try:
        cid = int(cid)
    except Exception:
        return {"ok": False, "error": "bad cid"}
    try:
        r = L.feedback_chunk(cid, useful)
    except Exception as e:
        r = {"ok": False, "error": str(e)}
    now = int(time.time())
    st = load_state()
    cd = st.get("cooldown") or {}
    if useful:
        cd.pop(str(cid), None)
    else:
        cd[str(cid)] = now + 2 * 86400       # 再叠加 24h 冷却 → 共约 3 天
    st["cooldown"] = cd
    save_state(st)
    # 标记候选里的反馈
    cur = _read_json(CAND_PATH, [])
    if isinstance(cur, list):
        for it in cur:
            if it.get("cid") == cid and not it.get("feedback"):
                it["feedback"] = "useful" if useful else "no"
                break
        _write_json(CAND_PATH, cur)
    return {"ok": True, "edge": r}


def candidates():
    """候选队列（新→旧，最多 50 条；前端面板直接展示）。"""
    cur = _read_json(CAND_PATH, [])
    return cur if isinstance(cur, list) else []


def latest_unseen():
    cur = _read_json(CAND_PATH, [])
    if not isinstance(cur, list):
        return None
    for it in cur:
        if not it.get("surfaced"):
            return it
    return None


def _clean_snippet(s, limit=46):
    """把片段里的 Markdown 记号洗掉，给桌宠一句能直接念的话。"""
    import re
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s or "")
    s = re.sub(r"[#>*`_~|]+", " ", s)
    s = re.sub(r"^\s*[-+\d.、)）]+\s*", "", s)
    s = re.sub(r"\s+", " ", s).strip(" -:：;；")
    if len(s) > limit:
        s = s[:limit].rstrip("，,。.;；") + "…"
    return s


def pop_line():
    """把最新一条未展示候选组装成一句给桌宠/界面用的话（不改状态，展示方自行标记）。"""
    it = latest_unseen()
    if not it:
        return ""
    head = (it.get("rel") or "").rsplit("/", 1)[-1]
    if it.get("heading"):
        tail = it["heading"].split("›")[-1].strip()
        if tail and tail != head:
            head += " › " + tail[:24]
    sn = _clean_snippet(it.get("snippet") or "")
    return "突然想到资料库里的《%s》提到：%s" % (head, sn)


def mark_surfaced(cid=None, ts=None):
    """展示方调用：标记候选已展示（供桌宠碎碎念等出口）。"""
    cur = _read_json(CAND_PATH, [])
    if not isinstance(cur, list):
        return
    changed = False
    for it in cur:
        if cid is not None and it.get("cid") != cid:
            continue
        if not it.get("surfaced"):
            it["surfaced"] = True
            it["surfaced_at"] = int(ts or time.time())
            changed = True
            if cid is None:
                break
    if changed:
        _write_json(CAND_PATH, cur)


def status():
    c = cfg()
    st = load_state()
    cur = _read_json(CAND_PATH, [])
    if not isinstance(cur, list):
        cur = []
    unseen = [x for x in cur if not x.get("surfaced")]
    return {"ok": True, "config": c, "state": {
        "day": st.get("day"), "daily_count": st.get("daily_count"),
        "last_suggest_at": st.get("last_suggest_at"),
        "cooldown": len(st.get("cooldown") or {}),
        "surfaced": len(st.get("surfaced") or []),
    }, "candidates": len(cur), "unseen": len(unseen),
        "latest": cur[:3], "paths": {"state": STATE_PATH, "candidates": CAND_PATH, "config": CFG_PATH}}