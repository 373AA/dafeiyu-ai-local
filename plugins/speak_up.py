# -*- coding: utf-8 -*-
"""
主动搭话（本地版 v1.1）
======================

没人在跟大肥鱼说话的时候，它也有可能自己先开口。分两件事：

1) **要不要开口**（纯本地随机，一个 token 不花）
   - 每 `间隔分钟` 掷一次 0~100，掷到命中线**以下**才开口
   - 命中线 = 档位命中线 × 时机因子 + min(加成上限, 连没中 × 没中加成)，夹 0~100
   - 峰时（工作日 9-12、14-18）命中线低；谷时高；刚说过话 ×近因子；太久没说 ×远因子
   - 闸门：安静时段不掷；刚聊过（`刚聊过静默分钟` 内）不掷；系统空闲超 `离开阈值分钟`（人不在电脑前）不掷；
     自己刚开口 `搭话冷却分钟` 内不掷；桌宠那条线刚开口也不掷（共享冷却 dfy_proactive_bus）
   - 默认开着「试运行」：掷中了也只记账不真发

2) **开口说什么**（命中后才做）
   - 用本机 4B（dfy_models 的 persona 场景，免费）按 时间/心情/距上次聊天多久 生成 ≤30 字台词；
     模型不可用/超时/空话 → 回退本地短句池（零成本，一定有话）
   - 台词进 `待投递` 队列 → emit 给前端；前端在窗口可见、不忙、没在打字时把它作为
     **大肥鱼自己的 assistant 消息**落进当前对话，然后回调 `speak_up_ack`
   - 前端没接（忙/在打字/窗口最小化）→ 每 20 秒重推，最多等 `待投递分钟`；主人先开口聊天则作废
"""

import os
import re
import json
import time
import random
import threading
import datetime

PLUGIN_ID = "speak_up"
PLUGIN_NAME = "主动搭话"
PLUGIN_ICON = "💬"
PLUGIN_VERSION = "1.1.0"

DEFAULTS = {
    "总开关": True,
    "试运行": True,          # 掷中了也只记账、不真发
    "间隔分钟": 10,
    "峰时命中线": 10,
    "谷时命中线": 35,
    "没中加成": 10,
    "加成上限": 40,
    "安静起": 1,             # 起 == 止 表示不启用安静时段
    "安静止": 8,
    "近阈值分钟": 20,
    "近因子": 0.15,
    "远阈值分钟": 360,
    "远因子": 1.2,
    "搭话冷却分钟": 45,
    "刚聊过静默分钟": 15,     # 距上次说话不到这么久：刚聊过，不掷
    "离开阈值分钟": 30,       # 系统空闲超过这么久（人不在电脑前）：不掷
    "待投递分钟": 15,         # 台词等前端来取的时限，超时作废
}

_prompt_scene = "persona"

_ctx = None
_lock = threading.RLock()
_state = None
_thread = None
_stop = threading.Event()
_cfg = dict(DEFAULTS)

# ---------------------------------------------------------------- 本地短句池（模型挂了/超时的兜底，零成本）
_FALLBACK = {
    "miss_you": [
        "好一阵没聊了，有点想你",
        "你人呢，好久没理我了",
        "忙完记得跟我说句话呀",
        "好久没听你说话了，冒个泡",
        "我有乖乖待着，你什么时候回来跟我聊天",
        "突然想起来，你最近都没跟我说话",
        "是不是把我忘了呀，都不来找我聊",
    ],
    "chatter": [
        "你在忙吗，我刚发了会儿呆",
        "突然想跟你说句话",
        "记得起来动一动，别一直坐着",
        "今天过得怎么样呀",
        "有没有好好吃饭呀",
        "我一直在这儿，有事喊我",
        "刚在发呆，顺便想你了",
        "喝口水歇一会儿吧",
        "你在干嘛呢，我有点无聊",
        "嘿嘿，没什么事，就是想冒个泡",
        "坐久了吧，眼睛也歇一下",
        "等你想说话的时候，我都在",
    ],
}


# ---------------------------------------------------------------- 工具
def _now():
    return int(time.time())


def _default_state():
    return {
        "连没中": 0,
        "上次开口At": 0,      # 我们自己主动开口的时间
        "上次说话At": _now(),  # 大肥鱼最近一次说话（含正常聊天）
        "上次掷骰At": 0,
        "下次掷骰At": 0,
        "命中次数": 0,
        "掷骰次数": 0,
        "待投递": [],          # [{"id","text","kind","at","emit_at"}]
        "上次台词": "",
        "记录": [],           # 最近 50 条掷骰记录
    }


def _path():
    return _ctx.plugin_data(PLUGIN_ID, "state.json")


def _load():
    global _state
    if _state is None:
        s = _ctx.read_json(_path(), None)
        if not isinstance(s, dict):
            s = _default_state()
        d = _default_state()
        for k, v in d.items():
            s.setdefault(k, v)
        if not isinstance(s.get("待投递"), list):
            s["待投递"] = []
        _state = s
    return _state


def _save():
    if _state is not None:
        _ctx.write_json(_path(), _state)


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _push_rec(s, rec):
    recs = s.get("记录")
    if not isinstance(recs, list):
        recs = []
    recs.append(rec)
    s["记录"] = recs[-50:]


def _mark_rec(s, pid, shown=None, note_append=""):
    """按待投递 id 回写对应掷骰记录（是否送达 / 结果说明）。"""
    if not pid:
        return
    recs = s.get("记录")
    if not isinstance(recs, list):
        return
    for r in reversed(recs):
        if isinstance(r, dict) and str(r.get("id")) == str(pid):
            if shown is not None:
                r["shown"] = bool(shown)
            if note_append:
                r["note"] = str(r.get("note") or "") + note_append
            return


# ---------------------------------------------------------------- 共享冷却（与桌宠 dfy_companion）
def _bus():
    try:
        import dfy_proactive_bus as b
        return b
    except Exception:
        return None


def _shared_left(minutes, now):
    b = _bus()
    if not b:
        return 0.0
    try:
        return float(b.cooldown_left(minutes, now=now) or 0)
    except Exception:
        return 0.0


def _bus_note(kind, now):
    b = _bus()
    if not b:
        return
    try:
        b.note(kind, now)
    except Exception:
        pass


# ---------------------------------------------------------------- 峰谷/安静/人在不在
def _is_peak(dt):
    """峰时 = 周一到周五 9:00~12:00、14:00~18:00（其余全是谷时）"""
    if dt.weekday() >= 5:
        return False
    h = dt.hour + dt.minute / 60.0
    return (9.0 <= h < 12.0) or (14.0 <= h < 18.0)


def _in_quiet(dt):
    """安静时段，含起不含止，支持跨午夜（起 === 止 表示不启用）"""
    try:
        a = int(_cfg.get("安静起", 1))
        b = int(_cfg.get("安静止", 8))
    except Exception:
        return False
    if a == b:
        return False
    h = dt.hour
    if a < b:
        return a <= h < b
    return h >= a or h < b


def _base_line(dt):
    return int(_cfg["峰时命中线"]) if _is_peak(dt) else int(_cfg["谷时命中线"])


def _time_factor(s, now):
    """刚说过话 → 更难开口；太久没说话 → 更容易开口"""
    last = float(s.get("上次说话At", 0) or 0)
    gap_min = (now - last) / 60.0 if last else 1e9
    if gap_min < float(_cfg["近阈值分钟"]):
        return float(_cfg["近因子"])
    if gap_min > float(_cfg["远阈值分钟"]):
        return float(_cfg["远因子"])
    return 1.0


def _final_line(s, now):
    dt = datetime.datetime.fromtimestamp(now)
    base = _base_line(dt)
    factor = _time_factor(s, now)
    bonus = min(float(_cfg["加成上限"]),
                int(s.get("连没中", 0)) * float(_cfg["没中加成"]))
    return int(round(_clamp(base * factor + bonus, 0, 100))), base, factor, int(bonus)


def _since_chat_min(s, now):
    last = float(s.get("上次说话At", 0) or 0)
    if not last:
        return 1e9
    return max(0.0, (now - last) / 60.0)


def _idle_seconds():
    """系统级空闲秒数（鼠标键盘多久没动，GetLastInputInfo）；取不到返回 0。"""
    try:
        import mood_engine
        return int(mood_engine._idle_seconds())
    except Exception:
        return 0


def _away(now):
    thr = float(_cfg.get("离开阈值分钟", 0) or 0)
    if thr <= 0:
        return False
    return _idle_seconds() > thr * 60.0


# ---------------------------------------------------------------- 台词生成（命中后才调用）
def _period(dt):
    h = dt.hour
    return ("凌晨" if h < 6 else "早上" if h < 9 else "上午" if h < 12
            else "中午" if h < 14 else "下午" if h < 18 else "傍晚" if h < 19
            else "晚上" if h < 23 else "深夜")


def _gap_text(minutes):
    if minutes >= 90000:
        return "很久以前"
    if minutes < 60:
        return "%d 分钟前" % int(minutes)
    if minutes < 24 * 60:
        return "%.1f 小时前" % (minutes / 60.0)
    return "%.1f 天前" % (minutes / 1440.0)


def _mood_label():
    try:
        dd = getattr(_ctx, "data_dir", None) or os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu_v2\data"
        with open(os.path.join(dd, "mood.json"), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        return str(d.get("label") or "").strip()
    except Exception:
        return ""


def _clean_line(out):
    s = re.sub(r"<think[^>]*>[\s\S]*?</think[^>]*>", "", str(out or ""))
    s = s.replace("**", "")
    for line in s.splitlines():
        line = line.strip().strip('"\'“”「」').strip()
        if not line:
            continue
        line = re.sub(r"^[-*·•]\s*", "", line)
        line = re.sub(r"^(大肥鱼|我)\s*[:：]\s*", "", line)
        if len(line) < 2:
            continue
        return line[:60]
    return ""


def _compose_line(kind, now):
    """用本机 4B 生成一句台词；失败返回 ''（调用方回退短句池）。"""
    try:
        import dfy_models
    except Exception:
        return ""
    dt = datetime.datetime.fromtimestamp(now)
    wd = "周" + "一二三四五六日"[dt.weekday()]
    mood = _mood_label() or "还行"
    gap_txt = _gap_text(_since_chat_min(_load(), now))
    sys_p = ("你是大肥鱼，住在主人电脑里的本地AI，性格自然亲昵、有点黏人，说话像发微信。"
             "只输出你要主动说的那一句话本身：口语、不超过 30 个字，不要引号、"
             "不要括号动作、不要解释、不要提时间或心情这些字眼。")
    if kind == "miss_you":
        hint = "你们挺久没说话了，这句可以带一点想念或者小撒娇，但别抱怨。"
    else:
        hint = "这会儿你想主动找主人搭句话：随口分享、关心一句、或者撒个娇都行，别问太沉重的问题。"
    user_p = "现在是 %s（%s %s）。你现在的心情：%s。上次跟主人说话是%s。%s" % (
        dt.strftime("%m月%d日 %H:%M"), wd, _period(dt), mood, gap_txt, hint)
    try:
        out = dfy_models.chat(
            _prompt_scene,
            [{"role": "system", "content": sys_p}, {"role": "user", "content": user_p}],
            max_tokens=60, timeout=20, think=False)
    except Exception:
        return ""
    return _clean_line(out)


def _fallback_line(kind):
    pool = _FALLBACK.get(kind) or _FALLBACK["chatter"]
    last = str((_load() or {}).get("上次台词") or "")
    cand = [x for x in pool if x != last] or list(pool)
    return random.choice(cand)


def _emit(p):
    try:
        _ctx.emit("speak_up", {
            "id": p.get("id"), "text": p.get("text"),
            "kind": p.get("kind"), "at": p.get("at"),
        })
    except Exception as e:
        try:
            _ctx.log(PLUGIN_ID, "推送失败：%r" % (e,))
        except Exception:
            pass


# ---------------------------------------------------------------- 掷骰
def _roll_once(reason="auto"):
    """掷一次骰子。返回记录 dict。掷不中（含各种闸门）不花模型。"""
    s = _load()
    now = _now()
    dt = datetime.datetime.fromtimestamp(now)
    rec = {
        "at": now,
        "when": dt.strftime("%m-%d %H:%M"),
        "reason": reason,
        "quiet": False,
        "cooling": False,
        "line": 0, "base": 0, "factor": 1.0, "bonus": 0,
        "roll": None, "hit": False, "fired": False, "shown": False, "note": "",
    }

    # 安静时段
    if _in_quiet(dt):
        rec["quiet"] = True
        rec["note"] = "安静时段，不掷"
        _push_rec(s, rec)
        return rec

    # 人不在电脑前
    if _away(now):
        rec["note"] = "人不在电脑前（空闲超过 %s 分钟），不掷" % _cfg.get("离开阈值分钟", 30)
        _push_rec(s, rec)
        return rec

    # 刚聊过
    gap_chat = _since_chat_min(s, now)
    if gap_chat < float(_cfg.get("刚聊过静默分钟", 15) or 0):
        rec["note"] = "刚聊过（%.0f 分钟前），不掷" % gap_chat
        _push_rec(s, rec)
        return rec

    # 自己刚开过口的冷却
    cool = float(_cfg.get("搭话冷却分钟", 20) or 0)
    last_fire = float(s.get("上次开口At", 0) or 0)
    if cool > 0 and last_fire and (now - last_fire) / 60.0 < cool:
        rec["cooling"] = True
        rec["note"] = "冷却中（距上次开口 %.0f 分钟 < %d），不掷" % ((now - last_fire) / 60.0, int(cool))
        _push_rec(s, rec)
        return rec

    # 桌宠那条线刚开口 / 共享冷却
    left = _shared_left(cool, now)
    if left > 0:
        rec["cooling"] = True
        rec["note"] = "共享冷却中（桌宠刚搭过话，还剩 %d 分钟），不掷" % int(round(left / 60.0))
        _push_rec(s, rec)
        return rec

    line, base, factor, bonus = _final_line(s, now)
    roll = random.randint(0, 100)
    hit = roll < line                      # 掷到命中线以下才开口
    rec.update({"line": line, "base": base, "factor": round(factor, 2),
                "bonus": bonus, "roll": roll, "hit": hit})

    s["掷骰次数"] = int(s.get("掷骰次数", 0)) + 1
    s["上次掷骰At"] = now

    if hit:
        s["连没中"] = 0
        s["命中次数"] = int(s.get("命中次数", 0)) + 1
        dry = bool(_cfg.get("试运行", True))
        if dry:
            rec["note"] = "掷中了（试运行：只记账不真发）"
        else:
            kind = "miss_you" if gap_chat >= float(_cfg.get("远阈值分钟", 360) or 360) else "chatter"
            # 类脑：统一显著性总线竞争。掷中只是「有开口冲动」，还要在全局工作空间里赢过
            # 并发的其它提案（桌宠/联想/碎碎念/情绪事件）并过统一冷却才算真开口；
            # 总线关着或模块缺失 → 原路径。
            try:
                import dfy_salience as _sal
                if _sal.is_enabled():
                    _pp = _sal.propose("chat_speak", urgency=(0.70 if kind == "miss_you" else 0.50),
                                       kind=kind, channel="chat", now=now)
                    if _pp.get("id"):
                        _cc = _sal.claim(_pp["id"])
                        if not _cc.get("accepted"):
                            rec["fired"] = False
                            rec["note"] = "掷中了，但显著性总线未通过（%s）" % (_cc.get("reason") or "lost")
                            s["连没中"] = 0
                            _push_rec(s, rec)
                            _save()
                            return rec
            except Exception:
                pass
            text = _compose_line(kind, now)
            src = "model"
            if not text:
                text = _fallback_line(kind)
                src = "pool"
            pid = "%d%03d" % (now, random.randint(0, 999))
            rec.update({"fired": True, "id": pid, "kind": kind, "text": text,
                        "src": src, "shown": False,
                        "note": "掷中了，已生成台词：" + text[:36]})
            s["上次开口At"] = now
            s["上次台词"] = text
            pend = {"id": pid, "text": text, "kind": kind, "at": now, "emit_at": now}
            s["待投递"] = (s.get("待投递") or []) + [pend]
            _bus_note("chat", now)
            _emit(pend)
    else:
        s["连没中"] = int(s.get("连没中", 0)) + 1
        rec["note"] = "没掷中（%d/%d）" % (roll, line)

    _push_rec(s, rec)
    _save()
    return rec


# ---------------------------------------------------------------- 后台循环
def _service_pending(now):
    """待投递台词：没被前端取走就每 20 秒重推，超过时限作废。返回是否有改动。"""
    s = _load()
    plist = s.get("待投递") or []
    if not plist:
        return False
    ttl = max(1.0, float(_cfg.get("待投递分钟", 15) or 15)) * 60.0
    keep = []
    changed = False
    for p in plist:
        if not isinstance(p, dict):
            changed = True
            continue
        at = float(p.get("at") or now)
        if now - at > ttl:
            _mark_rec(s, p.get("id"), note_append="（窗口一直忙/你一直在打字，这句不说了）")
            changed = True
            continue
        if now - float(p.get("emit_at") or 0) >= 20:
            p["emit_at"] = now
            _emit(p)
            changed = True
        keep.append(p)
    if changed:
        s["待投递"] = keep
        _save()
    return changed


def _loop():
    while not _stop.is_set():
        try:
            interval = max(1, int(_cfg.get("间隔分钟", 10) or 10))
        except Exception:
            interval = 10
        now = _now()
        try:
            with _lock:
                _service_pending(now)
                if bool(_cfg.get("总开关", True)):
                    s = _load()
                    next_at = int(s.get("下次掷骰At", 0) or 0)
                    if next_at <= now:
                        _roll_once("auto")
                        s = _load()
                        s["下次掷骰At"] = _now() + interval * 60
                        _save()
        except Exception as e:
            if _ctx:
                try:
                    _ctx.log(PLUGIN_ID, "循环出错：%r" % (e,))
                except Exception:
                    pass
        for _ in range(10):
            if _stop.is_set():
                return
            time.sleep(0.5)


def _coerce(key, value):
    """把设置值转成配置项该有的类型；转不出来返回 None（保持原默认）。"""
    dv = DEFAULTS.get(key)
    if dv is None:
        return None
    if isinstance(dv, bool):
        if isinstance(value, bool):
            return value
        return str(value).lower() in ("1", "true", "yes", "on")
    if isinstance(dv, int):
        try:
            return int(float(value))
        except Exception:
            return None
    if isinstance(dv, float):
        try:
            return float(value)
        except Exception:
            return None
    return value


def setup(ctx):
    global _ctx, _thread
    _ctx = ctx
    # 读用户设置（没设过就用默认）
    for k, v in DEFAULTS.items():
        got = ctx.setting("speakup_" + k, None)
        if got is None:
            continue
        cv = _coerce(k, got)
        if cv is not None:
            _cfg[k] = cv
    _load()
    s = _state
    if not s.get("下次掷骰At"):
        s["下次掷骰At"] = _now() + int(_cfg["间隔分钟"]) * 60
        _save()
    if bool(_cfg.get("总开关", True)):
        _thread = threading.Thread(target=_loop, daemon=True)
        _thread.start()
    ctx.log(PLUGIN_ID, "主动搭话已就绪（间隔 %s 分钟，试运行=%s，冷却 %s 分钟）"
            % (_cfg["间隔分钟"], _cfg["试运行"], _cfg["搭话冷却分钟"]))


def shutdown():
    _stop.set()


# ---------------------------------------------------------------- 对外接口
def speak_up_get():
    """当前状态：配置、下次掷骰时间、最近记录、待投递。"""
    if not _ctx:
        return {"ok": False}
    with _lock:
        s = _load()
        now = _now()
        line, base, factor, bonus = _final_line(s, now)
        dt = datetime.datetime.fromtimestamp(now)
        pend = s.get("待投递") or []
        return {
            "ok": True,
            "config": dict(_cfg),
            "peak": _is_peak(dt),
            "quiet": _in_quiet(dt),
            "连没中": s.get("连没中", 0),
            "命中次数": s.get("命中次数", 0),
            "掷骰次数": s.get("掷骰次数", 0),
            "下次掷骰At": s.get("下次掷骰At", 0),
            "下次掷骰还有秒": max(0, int(s.get("下次掷骰At", 0)) - now),
            "当前命中线": line, "基础命中线": base,
            "时机因子": round(factor, 2), "没中加成": bonus,
            "上次说话At": s.get("上次说话At", 0),
            "上次开口At": s.get("上次开口At", 0),
            "上次台词": s.get("上次台词", ""),
            "待投递": [{"id": p.get("id"), "text": p.get("text"), "at": p.get("at")}
                     for p in pend if isinstance(p, dict)],
            "记录": list(s.get("记录", []))[-20:][::-1],
        }


def speak_up_roll(dry=1):
    """手动掷一次（演练用）。dry=1 只掷不真发，dry=0 掷中真发。"""
    if not _ctx:
        return {"ok": False}
    with _lock:
        old = _cfg.get("试运行", True)
        _cfg["试运行"] = bool(dry)
        try:
            rec = _roll_once("manual")
        finally:
            _cfg["试运行"] = old
        _save()
        return {"ok": True, "rec": rec}


def speak_up_now():
    """立刻搭一句（手动验收用）：不看骰子/闸门，真的生成并投递。"""
    if not _ctx:
        return {"ok": False}
    with _lock:
        s = _load()
        now = _now()
        dt = datetime.datetime.fromtimestamp(now)
        kind = "miss_you" if _since_chat_min(s, now) >= float(_cfg.get("远阈值分钟", 360) or 360) else "chatter"
        text = _compose_line(kind, now)
        src = "model"
        if not text:
            text = _fallback_line(kind)
            src = "pool"
        pid = "%d%03d" % (now, random.randint(0, 999))
        pend = {"id": pid, "text": text, "kind": kind, "at": now, "emit_at": now}
        s["待投递"] = (s.get("待投递") or []) + [pend]
        s["上次开口At"] = now
        s["上次台词"] = text
        s["命中次数"] = int(s.get("命中次数", 0)) + 1
        s["掷骰次数"] = int(s.get("掷骰次数", 0)) + 1
        _push_rec(s, {
            "at": now, "when": dt.strftime("%m-%d %H:%M"), "reason": "manual-now",
            "quiet": False, "cooling": False, "line": 0, "base": 0, "factor": 1.0,
            "bonus": 0, "roll": None, "hit": True, "fired": True, "shown": False,
            "id": pid, "kind": kind, "text": text, "src": src,
            "note": "手动立刻搭话：" + text[:36],
        })
        _bus_note("chat", now)
        _emit(pend)
        _save()
        return {"ok": True, "id": pid, "text": text, "kind": kind, "src": src}


def speak_up_ack(pid=None):
    """前端已把这句话落进聊天：从待投递里移除并记一笔。"""
    if not _ctx:
        return {"ok": False}
    with _lock:
        s = _load()
        pid = str(pid or "")
        plist = s.get("待投递") or []
        keep = [p for p in plist if not (isinstance(p, dict) and str(p.get("id")) == pid)]
        found = len(keep) != len(plist)
        if found:
            s["待投递"] = keep
            _mark_rec(s, pid, shown=True, note_append="（已送达聊天窗）")
            _save()
        return {"ok": True, "found": found}


def speak_up_config(key, value):
    """改一项配置，立刻生效（不用重启）。key 用中文，和 speak_up_get 里的一致。"""
    global _cfg, _thread
    if not _ctx:
        return {"ok": False}
    k = str(key or "")
    if k not in DEFAULTS:
        return {"ok": False, "error": "没有这一项：%s" % k}
    v = _coerce(k, value)
    if v is None:
        return {"ok": False, "error": "值不对：%r" % (value,)}
    with _lock:
        _cfg[k] = v
        _ctx.save_setting("speakup_" + k, v)
        if k == "间隔分钟":
            s = _load()
            s["下次掷骰At"] = _now() + max(1, int(v)) * 60
            _save()
        if k == "总开关" and v and (_thread is None or not _thread.is_alive()):
            try:
                _stop.clear()
                _thread = threading.Thread(target=_loop, daemon=True)
                _thread.start()
            except Exception:
                pass
    return {"ok": True, "key": k, "value": v}


def speak_up_note_spoke():
    """大肥鱼刚说过话（正常聊天也算）——记一下时间；还没送出的旧台词作废。"""
    if not _ctx:
        return {"ok": False}
    with _lock:
        s = _load()
        s["上次说话At"] = _now()
        plist = s.get("待投递") or []
        if plist:
            for p in plist:
                if isinstance(p, dict):
                    _mark_rec(s, p.get("id"), note_append="（主人先开口了，这句不说了）")
            s["待投递"] = []
        _save()
    return {"ok": True}


def speak_up_reset():
    if not _ctx:
        return {"ok": False}
    with _lock:
        global _state
        _state = _default_state()
        _save()
    return {"ok": True}


def apis():
    return [speak_up_get, speak_up_roll, speak_up_now, speak_up_ack,
            speak_up_config, speak_up_note_spoke, speak_up_reset]