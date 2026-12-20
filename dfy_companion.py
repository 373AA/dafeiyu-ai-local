# -*- coding: utf-8 -*-
"""
大肥鱼 · 陪伴模式编排模块（最小陪伴闭环）

定位：**只做策略与编排，不重造通道**。复用现有零件：
  - 决策调用：`dfy_models.chat(...)`（跟随 11435 代理 / 当前模型档 / 云端优先本地回落）；
  - 情绪状态：读写 `mood_engine` 既有结构（`extras.companion`），不另造并行状态机；
  - 台词投递：复用 watcher 现有双写——覆盖写 `<CACHE>/pet_say.txt` + 即时 POST 19399/say，
    桥内短窗去重，文件与 HTTP 不会让桌宠双弹；
  - 长期记忆：经只读端点 11439 `memory_search` 取相关记忆做回信上下文，不直连向量库。

三条主线（本期落地）：
  1. 节奏编排：按时间段 + 久未交互触发不同行为；主动碎碎念带冷却，不与 `pet_mutter` 重复弹。
  2. 信件式异步：用户来信 → 落盘 → 延迟（可配区间）→ 生成回信 → 入存档；去重、失败重试、
     超次标记 failed 并保留，模型全挂不静默丢信。
  3. 时间驱动生活状态：作息表映射到状态，写回 `mood_engine`；状态迁移有时间戳，不是纯随机台词。

未做（留档）：MIDI 演奏片段（需 FluidSynth + 授权 SoundFont，依赖另立子任务）；
信件 UI（后端存档与列表已备，前端面板二期接）。

数据/配置（全部经环境变量解耦，不写死 D 盘新路径）：
  配置   <DFY_DATA_DIR>/companion.json
  存档   <DFY_DATA_DIR>/companion/letters.jsonl（append-only，状态变更整体原子重写）
  状态   <DFY_DATA_DIR>/companion/state.json（最近交互 / 最近主动 / 当前状态）
"""
import json
import os
import random
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu_v2\data"
CACHE_DIR = os.environ.get("DFY_CACHE_DIR") or r"G:\dafeiyu_v2\cache"
COMPANION_DIR = os.path.join(DATA_DIR, "companion")
CONFIG_FILE = os.path.join(DATA_DIR, "companion.json")
LETTERS_FILE = os.path.join(COMPANION_DIR, "letters.jsonl")
STATE_FILE = os.path.join(COMPANION_DIR, "state.json")
SAY_FILE = os.path.join(CACHE_DIR, "pet_say.txt")

MEM_API = os.environ.get("DFY_COMPANION_MEM_API", "http://127.0.0.1:11439/api/memory/search")
PET_SAY_URL = os.environ.get("DFY_PET_SAY_URL", "http://127.0.0.1:19399/say")

TICK = 30.0            # 编排心跳（秒）；与 mood_watcher 同量级，纯本地 + 后台模型调用
MAX_CTX_CHARS = 1500   # 回信上下文总预算（避开 embedding 2048 / quality 32K 窗口）

_LOCK = threading.RLock()

# 与聊天窗「主动搭话」共享的冷却记录（两条线互不重复打扰）；模块不在就当作没有
try:
    import dfy_proactive_bus as _pbus
except Exception:
    _pbus = None

DEFAULTS = {
    "enabled": True,
    # 信件式异步
    "letter": {
        "delay_min": [5, 30],     # 延迟区间（分钟），到点随机取一个
        "max_chars": 500,         # 来信截断长度
        "max_attempts": 3,        # 回信失败最多重试次数，超次标 failed 保留
        "memory_topk": 6,         # 回信带几条相关记忆
        "reply_scene": "persona", # 回信走 dfy_models 的哪个场景
    },
    # 主动节奏
    "proactive": {
        "enabled": True,
        "min_gap_min": 60,        # 主动台词最小间隔（分钟）；也是与聊天窗共享的冷却
        "idle_min": 180,          # 久未交互阈值（分钟），到点判 miss_you
        "quiet": [23, 6],         # 深夜低活跃时段 [起, 止)，此区间不主动打扰
        "chance": 0.35,           # 每个间隔窗掷一次机会骰，命中才开口（不再到点必说）
    },
    # 作息表（HH:MM，支持跨午夜）；state 见 current_schedule 注释
    "schedule": [
        {"start": "07:30", "end": "09:00", "state": "morning", "label": "晨间忙自己的事"},
        {"start": "09:00", "end": "12:00", "state": "practice", "label": "练琴/专注"},
        {"start": "14:00", "end": "17:00", "state": "leisure", "label": "看片放松"},
        {"start": "23:00", "end": "24:00", "state": "quiet", "label": "深夜低活跃"},
        {"start": "00:00", "end": "06:00", "state": "quiet", "label": "睡觉"},
    ],
    # 人格设定（空串沿用模型默认）；换音色在 dfy_models / dfy_voice 层，不在此重复
    "persona": "",
}

# 本机回环绝不走系统代理（Clash 会把 127.0.0.1 也塞进代理导致 502）
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------- 基础存取

def _now():
    return int(time.time())


def _load_config():
    """每次现读；文件坏了/缺字段退回 DEFAULTS，不抛。"""
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f) or {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
    except Exception:
        pass
    # 轻量校正，避免脏配置把区间/阈值搞坏
    L = cfg.setdefault("letter", {})
    L.setdefault("delay_min", [5, 30])
    L.setdefault("max_chars", 500)
    L.setdefault("max_attempts", 3)
    L.setdefault("memory_topk", 6)
    L.setdefault("reply_scene", "persona")
    P = cfg.setdefault("proactive", {})
    P.setdefault("min_gap_min", 60)
    P.setdefault("idle_min", 180)
    P.setdefault("quiet", [23, 6])
    P.setdefault("chance", 0.35)
    cfg.setdefault("schedule", DEFAULTS["schedule"])
    cfg.setdefault("persona", "")
    return cfg


def _save_config(cfg):
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, CONFIG_FILE)


def ensure():
    """第一次跑：把默认配置落盘，用户能直接改文件。"""
    if not os.path.exists(CONFIG_FILE):
        _save_config(_load_config())
    return CONFIG_FILE


def _load_state():
    st = {
        "last_interaction": 0,
        "last_proactive": 0,
        "last_pet_try": 0,
        "current_state": "",
        "state_label": "",
        "last_state_change": 0,
    }
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, "r", encoding="utf-8-sig") as f:
                raw = json.load(f) or {}
            if isinstance(raw, dict):
                st.update(raw)
    except Exception:
        pass
    return st


def _save_state(st):
    os.makedirs(COMPANION_DIR, exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, STATE_FILE)


def _read_letters():
    recs = []
    try:
        if os.path.exists(LETTERS_FILE):
            with open(LETTERS_FILE, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        recs.append(json.loads(line))
                    except Exception:
                        continue
    except Exception:
        pass
    return recs


def _write_letters(recs):
    os.makedirs(COMPANION_DIR, exist_ok=True)
    tmp = LETTERS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, LETTERS_FILE)


def _dedup_key(text):
    """去重键：去空白/标点、小写，只留中英文字母数字。"""
    return re.sub(r"[^0-9a-z一-鿿]", "", str(text or "").lower())


# ---------------------------------------------------------------- 记忆上下文

def _search_memory(query, topk):
    """经 11439 只读端点取相关记忆；端点不通返回 []（回信仍可无上下文生成）。"""
    try:
        q = urllib.parse.quote(str(query or ""))
        url = "%s?query=%s&scope=global&topK=%d" % (MEM_API, q, max(1, min(20, int(topk or 6))))
        req = urllib.request.Request(url, headers={"Content-Type": "application/json"})
        with _NO_PROXY.open(req, timeout=8) as resp:
            d = json.loads(resp.read().decode("utf-8", "ignore"))
        items = d.get("items") or []
        out = []
        total = 0
        for it in items:
            txt = str(it.get("text") or "").strip()
            if not txt:
                continue
            if total + len(txt) > MAX_CTX_CHARS:
                break
            out.append(txt[:180])
            total += len(txt)
        return out
    except Exception:
        return []


# ---------------------------------------------------------------- 信件异步

def submit_letter(text, now=None):
    """投一封用户来信。24 小时内同文本视为重复，返回既有记录。"""
    now = now or _now()
    text = str(text or "").strip()
    if not text:
        return {"ok": False, "error": "来信内容不能为空"}
    cfg = _load_config()
    L = cfg["letter"]
    text = text[: int(L.get("max_chars") or 500)]
    key = _dedup_key(text)

    recs = _read_letters()
    for r in recs:
        if r.get("dedup_key") == key and now - int(r.get("created") or 0) < 86400:
            return {"ok": True, "dupe": True, "letter": r}

    lo, hi = int(L["delay_min"][0]), int(L["delay_min"][1])
    lo, hi = max(1, lo), max(lo, hi)
    delay = random.randint(lo, hi)
    rec = {
        "id": uuid.uuid4().hex[:10],
        "kind": "letter",
        "user_text": text,
        "created": now,
        "due": now + delay * 60,
        "status": "pending",
        "reply": "",
        "replied_at": 0,
        "attempts": 0,
        "last_error": "",
        "ctx": [],
        "dedup_key": key,
    }
    recs.append(rec)
    _write_letters(recs)
    return {"ok": True, "dupe": False, "letter": rec}


def _reply_messages(letter, ctx, persona):
    sys = (persona or "").strip()
    sys += ("\n你是住在用户电脑里的大肥鱼，正在回一封用户写给你的信。语气自然亲昵、像家人；"
            "回信 80~160 字；不要说教、不要列点、不要解释你在做什么；只输出回信正文。")
    ctx_block = "；".join(ctx) if ctx else "（你还不太了解他）"
    user = "用户来信：%s\n你记得的关于他的事：%s\n请写回信。" % (letter.get("user_text", ""), ctx_block)
    return [
        {"role": "system", "content": sys},
        {"role": "user", "content": user},
    ]


def reply_one(rec, now=None):
    """给单封待回信生成回信；失败按次重试，超次标 failed 保留，不静默丢信。"""
    now = now or _now()
    cfg = _load_config()
    L = cfg["letter"]
    rec["attempts"] = int(rec.get("attempts") or 0) + 1
    ctx = _search_memory(rec.get("user_text", ""), L.get("memory_topk", 6))
    rec["ctx"] = ctx

    ok = False
    try:
        import dfy_models
        txt = (dfy_models.chat(
            L.get("reply_scene", "persona"),
            _reply_messages(rec, ctx, cfg.get("persona", "")),
            max_tokens=220) or "").strip()
        txt = re.sub(r"<think>[\s\S]*?</think>", "", txt).strip().strip('"').strip()
        txt = txt[: int(L.get("max_chars") or 500)]
        if not txt:
            raise RuntimeError("模型返回空正文")
        rec["status"] = "replied"
        rec["reply"] = txt
        rec["replied_at"] = now
        rec["last_error"] = ""
        ok = True
    except Exception as e:
        rec["last_error"] = "%s: %s" % (type(e).__name__, e)
        if rec["attempts"] >= int(L.get("max_attempts") or 3):
            rec["status"] = "failed"
        else:
            rec["status"] = "pending"

    recs = _read_letters()
    for i, r in enumerate(recs):
        if r.get("id") == rec.get("id"):
            recs[i] = rec
            break
    _write_letters(recs)
    return {"ok": ok, "letter": rec}


def drain_letters(now=None):
    """排空到点的待回信；返回各状态计数。"""
    now = now or _now()
    recs = _read_letters()
    due = [r for r in recs if r.get("status") == "pending" and int(r.get("due") or 0) <= now]
    replied = failed = 0
    for r in due:
        res = reply_one(r, now=now)
        st = res["letter"]["status"]
        if st == "replied":
            replied += 1
        elif st == "failed":
            failed += 1
    recs = _read_letters()
    return {
        "due": len(due),
        "replied": replied,
        "failed": failed,
        "pending": len([r for r in recs if r.get("status") == "pending"]),
        "total": len(recs),
    }


def list_letters(status=None, limit=30):
    recs = _read_letters()
    if status:
        recs = [r for r in recs if r.get("status") == status]
    recs.sort(key=lambda r: int(r.get("created") or 0), reverse=True)
    return {"ok": True, "letters": recs[: max(1, int(limit or 30))], "total": len(recs)}


# ---------------------------------------------------------------- 作息 / 状态

def _hm(s):
    try:
        h, m = str(s).split(":")
        return max(0, min(23, int(h))) * 60 + max(0, min(59, int(m)))
    except Exception:
        return 0


def current_schedule(now=None):
    """按作息表返回当前状态段。无命中返回 idle（自由活动）。

    state 取值：morning / practice / leisure / quiet / idle。
    quiet 段不主动打扰；practice 段练琴专注，压低主动频率；其余常规。
    """
    now = now or datetime.now()
    cur = now.hour * 60 + now.minute
    cfg = _load_config()
    for w in cfg.get("schedule") or []:
        s, e = _hm(w.get("start")), _hm(w.get("end"))
        if s <= cur < e:
            return {"state": w.get("state", "idle"), "label": w.get("label", "")}
    return {"state": "idle", "label": "自由活动"}


def apply_schedule(now=None):
    """把当前作息状态写回既有 mood_engine 结构，并记录状态迁移时间戳。"""
    now = now or datetime.now()
    win = current_schedule(now)
    st = _load_state()
    changed = st.get("current_state") != win["state"]
    st["current_state"] = win["state"]
    st["state_label"] = win.get("label", "")
    if changed:
        st["last_state_change"] = _now()
    _save_state(st)

    # 写回 mood_engine 既有 extras，不另造并行状态机
    try:
        import mood_engine
        ms = mood_engine.load_state()
        ms.setdefault("extras", {})["companion"] = {
            "state": win["state"],
            "label": win.get("label", ""),
            "updated": now.strftime("%Y-%m-%d %H:%M:%S"),
        }
        mood_engine.save_state(ms)
    except Exception:
        pass
    return win


def _idle_seconds():
    """复用 mood_engine 的空闲秒数（GetLastInputInfo），取不到返回 0。"""
    try:
        import mood_engine
        return int(mood_engine._idle_seconds())
    except Exception:
        return 0


def _in_quiet(hour, quiet):
    """quiet=[起, 止)，支持跨午夜（如 [23,6]）。"""
    try:
        a, b = int(quiet[0]), int(quiet[1])
    except Exception:
        return False
    if a == b:
        return False
    if a < b:
        return a <= hour < b
    return hour >= a or hour < b


# ---------------------------------------------------------------- 主动节奏

def _compose_line(kind, win, persona):
    now = datetime.now()
    h = now.hour
    tz = ("凌晨" if h < 6 else "早上" if h < 11 else "中午" if h < 14
          else "下午" if h < 18 else "晚上" if h < 23 else "深夜")
    if kind == "miss_you":
        prompt = ("你很久没主动理我了，用一句不超过 30 字、带点想念和小委屈的话主动搭话，"
                  "像住在家里的女儿。只输出那句话本身。")
    else:
        prompt = ("现在是%s。用一句不超过 30 字、自然亲昵的日常碎碎念，"
                  "贴合当前状态「%s」。只输出那句话本身。" % (tz, win.get("label", "")))
    sys = (persona or "").strip()
    sys += "\n你是大肥鱼，住在用户电脑里的本地AI；只输出台词本身，不要引号、不要解释。"
    try:
        import dfy_models
        txt = (dfy_models.chat(
            _load_config().get("letter", {}).get("reply_scene", "persona"),
            [{"role": "system", "content": sys}, {"role": "user", "content": prompt}],
            max_tokens=80) or "").strip()
        txt = re.sub(r"<think>[\s\S]*?</think>", "", txt).strip().strip('"').strip()
        return txt[:80] if txt else ""
    except Exception:
        return ""


def evaluate_proactive(now=None):
    """按时间段 / 久未交互判断是否主动发一句；带冷却与深夜静默。"""
    cfg = _load_config()
    if not cfg.get("enabled", True):
        return {"fired": False, "reason": "disabled"}
    P = cfg["proactive"]
    if not P.get("enabled", True):
        return {"fired": False, "reason": "proactive-disabled"}

    now = now or _now()
    st = _load_state()
    hour = datetime.fromtimestamp(now).hour
    if _in_quiet(hour, P.get("quiet", [23, 6])):
        return {"fired": False, "reason": "quiet-hours"}

    last = int(st.get("last_proactive") or 0)
    gap_min = int(P.get("min_gap_min", 60) or 60)
    if (now - last) / 60 < gap_min:
        return {"fired": False, "reason": "cooldown"}
    # 与聊天窗「主动搭话」共享冷却：那边刚开口过，这边就先不说
    if _pbus is not None:
        try:
            if _pbus.cooldown_left(gap_min, now=now) > 0:
                return {"fired": False, "reason": "shared-cooldown"}
        except Exception:
            pass

    win = current_schedule(datetime.fromtimestamp(now))
    state = win["state"]
    idle = _idle_seconds()
    idle_min = int(P.get("idle_min", 180)) * 60

    if state == "practice" and idle < idle_min:
        # 练琴/专注中不打断；只有久未交互才一句
        return {"fired": False, "reason": "practice-focused"}

    # 每个间隔窗只掷一次机会骰，命中才开口（以前是冷却一到就必说一句，太准时）
    if (now - int(st.get("last_pet_try") or 0)) / 60 < gap_min:
        return {"fired": False, "reason": "between-rolls"}
    st["last_pet_try"] = now
    _save_state(st)
    try:
        chance = float(P.get("chance", 0.35))
    except Exception:
        chance = 0.35
    if chance <= 0 or random.random() >= chance:
        return {"fired": False, "reason": "chance"}

    kind = "miss_you" if idle >= idle_min else "chatter"
    # 类脑：统一显著性总线（丘脑门控 + 全局工作空间）。掷中了只是「有开口冲动」，
    # 先向总线提案；并发提案里分最高且过统一闸门（全局冷却/每小时上限/来源冷却）才真说。
    # 总线关着、模块缺失、或调用方传了离线的假时间（探针/回放）→ 原路径，一字不变。
    try:
        import dfy_salience as _sal
        if _sal.is_enabled() and abs(float(now) - time.time()) < 120:
            urg = 0.72 if kind == "miss_you" else 0.45
            # 类脑四期 P1：预测误差驱动显著性——距上次主动搭话的间隔明显偏离常态时略微加急（×1.0~1.3）
            try:
                import dfy_prederr as _pe
                _pb = _pe.observe_boost("pet_gap_min", max(0.0, (float(now) - float(last)) / 60.0) if last else 0.0)
                urg = min(0.95, urg * float(_pb.get("boost") or 1.0))
            except Exception:
                pass
            _pp = _sal.propose("companion", urgency=round(urg, 3),
                               kind=kind, channel="pet", now=now)
            if _pp.get("id"):
                _cc = _sal.claim(_pp["id"])
                if not _cc.get("accepted"):
                    return {"fired": False, "reason": "salience:" + str(_cc.get("reason") or "lost"),
                            "gate": _cc}
    except Exception:
        pass
    line = _compose_line(kind, win, cfg.get("persona", ""))
    if not line:
        return {"fired": False, "reason": "empty-line"}

    deliver(line, kind)
    st["last_proactive"] = now
    _save_state(st)
    if _pbus is not None:
        try:
            _pbus.note("pet", now)
        except Exception:
            pass
    return {"fired": True, "kind": kind, "state": state, "line": line}


# ---------------------------------------------------------------- 投递

def deliver(line, kind="proactive"):
    """双写投递：文件通道 + 19399 即时桥；桥内去重，不双弹。"""
    line = (line or "").strip()
    if not line:
        return False
    try:
        os.makedirs(os.path.dirname(SAY_FILE), exist_ok=True)
        with open(SAY_FILE, "w", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass
    if PET_SAY_URL:
        try:
            body = json.dumps(
                {"text": line, "duration_ms": 6000, "kind": kind},
                ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                PET_SAY_URL, data=body,
                headers={"Content-Type": "application/json; charset=utf-8"})
            with _NO_PROXY.open(req, timeout=3) as resp:
                resp.read()
        except Exception:
            pass
    return True


def note_interaction(now=None):
    """主程序/前端在用户发消息时回写最近交互时间（供久未交互判断与后续 UI）。"""
    st = _load_state()
    st["last_interaction"] = now or _now()
    _save_state(st)
    return st["last_interaction"]


# ---------------------------------------------------------------- 编排心跳

def tick(now=None):
    """一轮编排：作息落状态 → 排空到点信件 → 评估主动台词。"""
    win = apply_schedule(now)
    letters = drain_letters(now)
    proactive = evaluate_proactive(now)
    return {"schedule": win, "letters": letters, "proactive": proactive}


def status():
    recs = _read_letters()
    st = _load_state()
    cfg = _load_config()
    return {
        "ok": True,
        "current_state": st.get("current_state", ""),
        "state_label": st.get("state_label", ""),
        "last_interaction": int(st.get("last_interaction") or 0),
        "last_proactive": int(st.get("last_proactive") or 0),
        "letters": {
            "total": len(recs),
            "pending": len([r for r in recs if r.get("status") == "pending"]),
            "replied": len([r for r in recs if r.get("status") == "replied"]),
            "failed": len([r for r in recs if r.get("status") == "failed"]),
        },
        "config": {
            "letter": cfg.get("letter", {}),
            "proactive": cfg.get("proactive", {}),
            "schedule": cfg.get("schedule", []),
        },
    }


def main():
    ensure()
    time.sleep(90)  # 开机先等系统/模型就绪，与其他 watcher 一致
    while True:
        try:
            tick()
        except Exception:
            pass  # 任一环节失败不崩，下一轮再试
        time.sleep(TICK)


if __name__ == "__main__":
    main()
