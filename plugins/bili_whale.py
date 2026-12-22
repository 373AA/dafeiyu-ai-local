# -*- coding: utf-8 -*-
"""
bili_whale.py —— 养鱼（移植自 dsh-bili-whale）

给大肥鱼装一条"有日子的鱼"：按作息醒、看得懂才回、**最多回几次**，撞风控就退避。

本地化的三个关键取舍
--------------------
1. **默认全关**。原版说得很直白：长时间高频轮询是小号被风控的头号原因。
   所以监听开关默认 false，要主人自己在面板里打开。
2. **先本地过滤，再花 token**。水评、广告、太短的、回过的——这些用规则挡掉，
   只有真正值得回的才去问本地模型。模型只负责"这句话该怎么回"。
3. **风控闸门是真的**。读写预算、写冷却、撞 412/429 退避 5/10/20/30 分钟，
   全部照抄原版的保守默认值，写操作**真的会被挡住**，不是写在文档里好看。

遥控：主人在手机上给小号发私信「# 状态」，大肥鱼扫到就执行并回一条。
"""
import json
import os
import re
import threading
import time

import _bili_common as C

PLUGIN_ID = "bili_whale"
PLUGIN_NAME = "B站养鱼"
PLUGIN_ICON = "🐋"
PLUGIN_VERSION = "1.0.0"

_ctx = None
_lock = threading.RLock()
_cfg = {}
_thread = None
_stop_flag = False
_last = {"lastPollAt": "", "lastPollNote": "", "repliedToday": 0}

DEFAULTS = {
    "listenDm": False,
    "listenComment": False,
    "pollMinutes": 15,
    "onlyWindow": True,
    "replyEnabled": False,
    "replyPerDay": 3,
    "replyPerRound": 1,
    "minCommentLen": 4,
    "whitelist": "",
    "tone": "",
    "ownerUid": "",
    "topicFilterEnabled": True,
    "topicBlacklist": "",
    "requireConfirm": True,
    "pendingTtlHours": 24,
    "watchBvids": "",
}

# 守评论：只盯主人指定的视频（最多 5 个，每个 BV 扫描都要额外请求，别贪多招风控）
_BV_RE = re.compile(r"(?i)(?<![0-9A-Za-z])BV[0-9A-Za-z]{10}(?![0-9A-Za-z])")
_WATCH_MAX = 5


def _parse_watch_bvids(raw):
    """把 watchBvids 配置解析成去重后的 BV 列表；返回 (合法列表, 非法 token, 是否超限)。"""
    if isinstance(raw, (list, tuple)):
        parts = [str(x) for x in raw]
    else:
        parts = [x for x in re.split(r"[,，\s]+", str(raw or "").strip()) if x]
    out, seen, bad = [], set(), []
    overflow = False
    for p in parts:
        m = _BV_RE.search(str(p).strip())
        if not m:
            bad.append(str(p).strip())
            continue
        bv = "BV" + m.group(0)[2:]
        if bv in seen:
            continue
        if len(out) >= _WATCH_MAX:
            overflow = True
            continue
        seen.add(bv)
        out.append(bv)
    return out, bad, overflow


def _watch_bvids():
    return _parse_watch_bvids(_cfg.get("watchBvids") or "")[0]

# 水评 / 广告：这些用规则挡掉，不花 token
_SPAM_RE = re.compile(r"(加微|加v|威信|微信[:：\s]*[a-zA-Z0-9_-]{5,}|代做|代写|代练|刷单|"
                      r"兼职日结|低价|优惠券|私信我|联系我|扫码|公众号|QQ群|免费领|点击链接|www\.|http)", re.I)
# 纯表情/纯标点/纯数字，没有信息量
_NOISE_RE = re.compile(r"^[\s\W_\d]+$")
_THINK_RE = re.compile(r"<think>.*?</think>", re.S)

# 主题黑名单：宁可少回，不碰争议/高风险话题
_TOPIC_PATTERNS = (
    ("政治时政", re.compile(r"政治|时政|中共|政府|党|选举|主席|总统|首相|市长|外交|制裁|战争|台独|港独|疆独|藏独|新疆|香港|台湾|西藏|维权|游行|抗议|信访|反腐|领导", re.I)),
    ("医疗药品", re.compile(r"医院|医生|诊断|处方|吃药|药物|剂量|治疗|癌症|肿瘤|抑郁|焦虑|自杀|疫苗|手术|偏方|疾病|症状", re.I)),
    ("金融理财", re.compile(r"股票|股市|基金|期货|币圈|虚拟币|比特币|贷款|网贷|信用卡|理财|投资|涨停|跌停|楼市|房价|赚钱|副业", re.I)),
    ("赌博诈骗", re.compile(r"赌博|博彩|下注|彩票|返利|刷单|代练|代写|引流|加微|加v|微信|qq|二维码", re.I)),
    ("色情低俗", re.compile(r"色情|约炮|裸聊|黄片|成人|未成年", re.I)),
    ("引战对立", re.compile(r"引战|开盒|人肉|地域黑|粉红|女拳|男拳|饭圈|骂战|傻逼|脑残", re.I)),
)
_REPLY_BAD_RE = re.compile(r"https?://|www\.|加微|加v|微信|qq|二维码|私信我|联系我|关注我|一键三连|投币|刷单|返利|链接", re.I)

_REPLY_PROMPT = """你是蓝色大肥鱼，在 B 站评论区回一句话。

【对方说】
{text}

【这条视频】{title}

【口气】{tone}

要求：一句话，不超过 40 字，像真人说话，别客套、别@对方、别带链接、别写"感谢分享"。
不知道说什么就说实话，别硬编。只输出这句回复本身，不要引号、不要解释。"""


# ------------------------------------------------------------------ 配置
def _cfg_path():
    return _ctx.plugin_data(PLUGIN_ID, "config.json") if _ctx else C.home("dfy_whale.json")


def _replied_path():
    return _ctx.plugin_data(PLUGIN_ID, "replied.json") if _ctx else C.home("dfy_replied.json")


def _load_cfg():
    global _cfg
    _cfg = dict(DEFAULTS)
    d = C._read_json(_cfg_path(), None)
    if isinstance(d, dict):
        for k, v in d.items():
            if k in DEFAULTS:
                _cfg[k] = v
    # 旧配置里的 watchBvids 统一清洗成规范 BV 列表（忽略非法/超限项）
    _bv, _bad, _over = _parse_watch_bvids(_cfg.get("watchBvids") or "")
    _cfg["watchBvids"] = ",".join(_bv)
    # 主人的 UID：没填过就从 whale 配置里的 owner.mid / self.mid 推
    if not _cfg.get("ownerUid"):
        w = C.whale_cfg()
        _cfg["ownerUid"] = str((w.get("owner") or {}).get("mid")
                               or (w.get("self") or {}).get("mid") or "")


def _save_cfg():
    C._write_json(_cfg_path(), _cfg)


def _replied():
    d = C._read_json(_replied_path(), None) or {}
    if d.get("day") != C.today():
        d = {"day": C.today(), "rpid": []}
    return d


def _dm_seen_path():
    return _ctx.plugin_data(PLUGIN_ID, "dm_seen.json") if _ctx else C.home("dfy_dm_seen.json")


def _dm_seen_load():
    d = C._read_json(_dm_seen_path(), None) or {}
    keys = d.get("keys") if isinstance(d, dict) else []
    return {"initialized": bool(d.get("initialized")) if isinstance(d, dict) else False,
            "keys": list(keys or [])[-200:]}


def _dm_seen_save(state):
    C._write_json(_dm_seen_path(), state)


def _guard_state_path():
    return _ctx.plugin_data(PLUGIN_ID, "guard_cursor.json") if _ctx else C.home("dfy_guard_cursor.json")


def _guard_state_load():
    """守评论游标：@ 通道（id/time）与指定视频评论水位（bvid→ctime）。"""
    d = C._read_json(_guard_state_path(), None)
    if not isinstance(d, dict):
        return {"atId": 0, "atTime": 0, "ctimes": {}}
    raw = d.get("ctimes") if isinstance(d.get("ctimes"), dict) else {}
    ctimes = {}
    for k, v in raw.items():
        try:
            if str(k):
                ctimes[str(k)] = int(v or 0)
        except Exception:
            pass
    try:
        at_id = int(d.get("atId") or 0)
    except Exception:
        at_id = 0
    try:
        at_time = int(d.get("atTime") or 0)
    except Exception:
        at_time = 0
    return {"atId": at_id, "atTime": at_time, "ctimes": ctimes}


def _guard_state_save(state):
    C._write_json(_guard_state_path(), state)


def _scan_args(watch=None, state=None):
    """拼 bili_guard_scan 入参：带上守评论 BV 与上一轮水位，避免每轮重复扫旧评论。"""
    watch = _watch_bvids() if watch is None else list(watch)
    state = _guard_state_load() if state is None else state
    ctimes = state.get("ctimes") or {}
    args = {
        "max_pages": 3,
        "since_at_id": int(state.get("atId") or 0),
        "since_at_time": int(state.get("atTime") or 0),
        "since_ctimes": {bv: int(ctimes.get(bv) or 0) for bv in watch},
    }
    if watch:
        args["bvids"] = watch
    return args


def _guard_state_absorb(state, r):
    """把 guard_scan 返回的 at_cursor 和各视频最新评论 ctime 合并进游标。"""
    d = _parse_obj(r)
    if not isinstance(d, dict):
        return state
    cur = d.get("at_cursor")
    if isinstance(cur, dict):
        try:
            cid = int(cur.get("id") or 0)
            ctime = int(cur.get("time") or 0)
            if cid:
                state["atId"] = cid
            if ctime:
                state["atTime"] = ctime
        except Exception:
            pass
    ctimes = state.setdefault("ctimes", {})
    for c in d.get("comments") or []:
        if not isinstance(c, dict):
            continue
        bv = str(c.get("bvid") or "")
        try:
            ts = int(c.get("ctime") or 0)
        except Exception:
            ts = 0
        if bv and ts > int(ctimes.get(bv) or 0):
            ctimes[bv] = ts
    return state


def _pending_path():
    return _ctx.plugin_data(PLUGIN_ID, "pending_replies.json") if _ctx else C.home("dfy_pending_replies.json")


def _pending_load():
    d = C._read_json(_pending_path(), None) or {}
    items = d.get("items") if isinstance(d, dict) else d
    return [x for x in (items or []) if isinstance(x, dict)]


def _pending_save(items):
    C._write_json(_pending_path(), {"items": list(items or [])[-50:]})


def _pending_ids():
    return {str(x.get("rpid")) for x in _pending_load() if x.get("rpid")}


def _pending_add(entry):
    items = _pending_load()
    pid = "%s:%s" % (entry.get("bvid"), entry.get("rpid"))
    items = [x for x in items if str(x.get("id")) != pid]
    item = dict(entry)
    item["id"] = pid
    item["createdAt"] = int(time.time())
    items.append(item)
    _pending_save(items)
    return item


def _pending_remove(pending_id):
    items = _pending_load()
    keep = [x for x in items if str(x.get("id")) != str(pending_id)]
    _pending_save(keep)
    return len(items) - len(keep)


def _mark_replied(rpid):
    d = _replied()
    if rpid and rpid not in d["rpid"]:
        d["rpid"].append(rpid)
    C._write_json(_replied_path(), d)
    _last["repliedToday"] = len(d["rpid"])


def _log(msg):
    if _ctx:
        _ctx.log(PLUGIN_ID, msg)


def _model():
    m = _cfg.get("dutyModel") or C.cfg_get("dutyModel") or ""
    if m:
        return m
    try:
        if _ctx and _ctx.get_model:
            m = _ctx.get_model() or ""
    except Exception:
        pass
    return m or "qwen3:8b"


def _chat(prompt, timeout=180, num_predict=300):
    msgs = [{"role": "system", "content": "你是蓝色大肥鱼，一只会在 B 站说话的鱼。"},
            {"role": "user", "content": prompt}]
    if not _ctx:
        return None
    out = _ctx.chat(msgs, _model(), timeout, num_predict)
    if out:
        out = _THINK_RE.sub("", out).strip().strip("\"'“”").strip()
    return out


# ------------------------------------------------------------------ 作息窗口
def _windows():
    cfg = C.whale_cfg()
    wins = (cfg.get("night") or {}).get("windows") or []
    out = []
    for w in wins:
        s, e = str(w.get("start") or ""), str(w.get("end") or "")
        if s:
            out.append((s, e or "24:00"))
    return out


def _window_text():
    return " / ".join("%s-%s" % w for w in _windows()) or "（没设）"


def _in_window(now=None):
    """现在在不在作息窗口里。没设窗口就当全天。"""
    wins = _windows()
    if not wins:
        return True
    now = now or time.localtime()
    m = now.tm_hour * 60 + now.tm_min

    def _t(s):
        try:
            h, mi = s.split(":")[:2]
            return int(h) * 60 + int(mi)
        except Exception:
            return 0

    for s, e in wins:
        a, b = _t(s), _t(e if e != "24:00" else "23:59")
        if a <= m <= b:
            return True
    return False


# ------------------------------------------------------------------ 评论过滤
def _topic_blacklist_extra():
    return [x for x in re.split(r"[,，\s]+", str(_cfg.get("topicBlacklist") or "")) if x]


def _topic_problem(c):
    """主题黑名单：命中高风险主题或自定义词就跳过，宁可不回。"""
    if not _cfg.get("topicFilterEnabled", True):
        return ""
    blob = "%s\n%s" % (c.get("content") or c.get("text") or "", c.get("title") or "")
    for label, pat in _TOPIC_PATTERNS:
        if pat.search(blob):
            return label
    low = blob.lower()
    for kw in _topic_blacklist_extra():
        if kw.lower() in low:
            return "自定义:" + kw
    return ""


def _reply_problem(text):
    """模型生成的回复再过一道闸：太短太长、引流联系方式、命中主题黑名单都不发。"""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if not t:
        return "empty"
    if len(t) < 4:
        return "too-short"
    if len(t) > 120:
        return "too-long"
    if _REPLY_BAD_RE.search(t):
        return "引流/联系方式"
    topic = _topic_problem({"content": t})
    if topic:
        return "主题黑名单:" + topic
    return ""


def _score(c):
    """给一条评论打分，决定值不值得回。规则挡掉的不花 token。"""
    text = str(c.get("content") or c.get("text") or "")
    uid = str(c.get("uid") or c.get("mid") or c.get("user_id") or "")
    rpid = c.get("rpid") or c.get("id")
    reasons, score = [], 0

    if rpid and rpid in _replied()["rpid"]:
        return 0, ["回过了"]
    if rpid and str(rpid) in _pending_ids():
        return 0, ["待确认中"]
    if len(text.strip()) < int(_cfg.get("minCommentLen") or 4):
        return 0, ["太短"]
    if _SPAM_RE.search(text):
        return 0, ["像广告/水评"]
    if _NOISE_RE.match(text.strip()):
        return 0, ["没内容"]
    topic = _topic_problem(c)
    if topic:
        return 0, ["主题黑名单:" + topic]

    wl = [x.strip() for x in str(_cfg.get("whitelist") or "").replace(",", " ").split() if x.strip()]
    if uid and uid in wl:
        score += 100
        reasons.append("白名单")
    # @ 了本人：guard_scan 会给 at_list / mentionUid
    ats = c.get("at_list") or c.get("at") or []
    if isinstance(ats, (list, tuple)):
        ats = [str(x) for x in ats]
    else:
        ats = [str(ats)]
    mine = str((C.whale_cfg().get("self") or {}).get("mid") or "")
    if mine and (mine in ats or str(c.get("mentionUid") or "") == mine):
        score += 60
        reasons.append("@ 了我")
    if _cfg.get("ownerUid") and uid == str(_cfg["ownerUid"]):
        score += 60
        reasons.append("主人")
    if c.get("_from_at"):
        score += 60
        reasons.append("@ 了我")
    # 主人指定守的视频：普通评论也要有资格进入候选（否则 max 只有 35 分，永远够不到 40）
    if not c.get("_from_at") and str(c.get("bvid") or "") in _watch_bvids():
        score += 25
        reasons.append("守的视频")
    if len(text.strip()) >= 12:
        score += 20
        reasons.append("有话说")
    if "？" in text or "?" in text:
        score += 15
        reasons.append("在问")
    return score, reasons


_WORTH_MIN = 40


def _as_items(r, keys=("items", "comments", "list")):
    """把桥接返回值统一成「字典列表」。

    坑：桥接偶尔回的是纯文本（报错串/空串），旧代码直接 (r or {}).get(...)，
    于是每轮都抛 'str' object has no attribute 'get'，整个轮询白跑。
    这里把 str（能解析成 JSON 就解析）、dict、list 都收口成字典列表。
    """
    if r is None:
        return []
    if isinstance(r, str):
        s = r.strip()
        if not s:
            return []
        try:
            r = json.loads(s)
        except Exception:
            return []
    if isinstance(r, dict):
        for k in keys:
            v = r.get(k)
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]
        if any(k in r for k in ("bvid", "rpid", "content", "uid")):
            return [r]
        return []
    if isinstance(r, list):
        return [x for x in r if isinstance(x, dict)]
    return []


def _parse_obj(r):
    if isinstance(r, str):
        try:
            return json.loads(r)
        except Exception:
            return {}
    return r if isinstance(r, dict) else {}


def _bridge_error(r):
    """桥接工具把失败放在 JSON 的 ok/success 字段里时，取出错误文案。"""
    d = _parse_obj(r)
    if isinstance(d, dict) and (d.get("ok") is False or d.get("success") is False):
        return str(d.get("error") or r)[:200]
    return ""


def _guard_items(r):
    """guard_scan 的评论 + @ 提及统一成可打分的候选列表。"""
    d = _parse_obj(r)
    out = []
    if isinstance(d, dict):
        for c in d.get("comments") or []:
            if isinstance(c, dict):
                out.append(c)
        for a in d.get("at") or []:
            if isinstance(a, dict):
                x = dict(a)
                x["_from_at"] = True
                if not x.get("content") and x.get("text"):
                    x["content"] = x.get("text")
                out.append(x)
    return out


# ------------------------------------------------------------------ 私信遥控
def _handle_cmd(text, from_uid):
    """主人在私信里发「# xxx」遥控。返回要回给主人的话。"""
    cmd = text.lstrip("#").strip()
    if not cmd or cmd in ("帮助", "help", "?"):
        return ("能听懂的指令：# 状态、# 心情、# 鱼塘、# 日记、# 闭嘴、# 说话、# 风控。"
                "直接说「# 状态」就行。")
    if cmd in ("状态", "status"):
        r = C.RiskGuard().status()
        return ("醒了没=%s｜窗口 %s｜今天回了 %d 条｜读 %d/%d，写 %d/%d%s"
                % ("醒着" if _thread else "没监听", _window_text(),
                   len(_replied()["rpid"]),
                   r["read"]["hour"], r["read"]["hourMax"],
                   r["write"]["daily"], r["write"]["dailyMax"],
                   "｜⚠️风控退避 %d 秒" % r["blockedLeftSec"] if r["blocked"] else ""))
    if cmd in ("心情", "mood"):
        try:
            import sys
            m = sys.modules.get("dfy_plugin_feiyu_mood")
            if m and hasattr(m, "mood_get"):
                d = m.mood_get()
                return "现在心情 %s（%s）｜%s" % (
                    d.get("face") or "", int(d.get("mood") or 0), d.get("why") or "")
        except Exception:
            pass
        return "心情插件没起来。"
    if cmd in ("鱼塘", "pond", "今天"):
        try:
            import sys
            m = sys.modules.get("dfy_plugin_bili_pond")
            if m:
                return "今天挑了 %d 条。%s" % (m._day_picked(), (m.bili_say() or {}).get("text") or "")
        except Exception:
            pass
        return "鱼塘插件没起来。"
    if cmd in ("日记", "diary"):
        try:
            import sys
            m = sys.modules.get("dfy_plugin_bili_pond")
            if m:
                return (m.bili_diary() or {}).get("text", "")[:180] or "今天还没写日记。"
        except Exception:
            pass
        return "鱼塘插件没起来。"
    if cmd in ("闭嘴", "shutup", "安静"):
        try:
            import sys
            m = sys.modules.get("dfy_plugin_speak_up")
            if m and hasattr(m, "speak_up_config"):
                m.speak_up_config("试运行", 1)
        except Exception:
            pass
        return "好，我闭嘴（只记账不真说）。"
    if cmd in ("说话", "开口", "speak"):
        try:
            import sys
            m = sys.modules.get("dfy_plugin_speak_up")
            if m and hasattr(m, "speak_up_config"):
                m.speak_up_config("试运行", 0)
        except Exception:
            pass
        return "那我说话了。"
    if cmd in ("风控", "risk"):
        r = C.RiskGuard().status()
        return json.dumps(r, ensure_ascii=False)
    return "没听懂「%s」。发「# 帮助」看看我会什么。" % cmd


# ------------------------------------------------------------------ 一轮轮询
def _poll_once(manual=False):
    b = C.bridge()
    guard = C.RiskGuard()
    note = []

    if not manual and _cfg.get("onlyWindow") and not _in_window():
        return {"ok": True, "skipped": "不在作息窗口（%s），跳过" % _window_text()}
    if not _cfg.get("listenDm") and not _cfg.get("listenComment"):
        return {"ok": True, "skipped": "两个监听都关着，先开一个再开始"}

    # ---- 私信 ----
    dm_done = []
    if _cfg.get("listenDm"):
        owner_uid = str(_cfg.get("ownerUid") or "").strip()
        ok, r = guard.can_read()
        if not ok:
            note.append("私信读不了：%s" % r)
        elif not owner_uid:
            note.append("私信读不了：未配置主人 UID（ownerUid）")
        else:
            guard.spend_read()
            ok, r = b.call("bili_dm_inbox", {"uid": int(owner_uid), "limit": 10}, timeout=150)
            if ok:
                err = _bridge_error(r)
                if err:
                    note.append("私信读不了：%s" % err)
                    items = []
                else:
                    items = _as_items(r, ("items", "list"))
                seen = _dm_seen_load()
                seen_keys = set(seen["keys"])
                first_run = not seen.get("initialized")
                changed = False
                for it in sorted(items or [], key=lambda x: int(x.get("ts") or 0)):
                    if str(it.get("dir") or "") == "out":
                        continue
                    text = str(it.get("content") or it.get("text") or "")
                    ts = int(it.get("ts") or 0)
                    key = str(it.get("key") or ("%s|%s" % (ts, text)))
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    changed = True
                    # 首次启用只认最近 1 小时内的指令，不把旧聊天翻出来补跑
                    if first_run and ts and time.time() - ts > 3600:
                        continue
                    if not text.startswith("#"):
                        continue
                    ans = _handle_cmd(text, owner_uid)
                    ok2, why = guard.can_dm()
                    if ok2:
                        ok3, rr = b.call("bili_send_message",
                                         {"receiver_uid": int(owner_uid), "text": ans}, timeout=120)
                        err3 = _bridge_error(rr) if ok3 else ""
                        if ok3 and not err3:
                            guard.spend_dm()
                            dm_done.append({"cmd": text[:40], "reply": ans})
                        else:
                            note.append("发私信失败：%s" % (err3 or str(rr)[:60]))
                    else:
                        note.append(why)
                seen["initialized"] = True
                seen["keys"] = list(seen_keys)[-200:]
                if changed or first_run:
                    _dm_seen_save(seen)
            else:
                note.append("私信读不了：%s" % str(r)[:80])

    # ---- 评论 ----
    scanned, replied, queued = [], [], []
    if _cfg.get("listenComment"):
        ok, r = guard.can_read()
        if not ok:
            note.append("评论读不了：%s" % r)
        else:
            guard.spend_read()
            watch = _watch_bvids()
            state = _guard_state_load()
            ok, r = b.call("bili_guard_scan", _scan_args(watch, state), timeout=180)
            if ok:
                err = _bridge_error(r)
                if err:
                    note.append("评论读不了：%s" % err)
                items = _guard_items(r)
                scored = []
                for c in items or []:
                    s, why = _score(c)
                    if s >= _WORTH_MIN:
                        scored.append((s, c, why))
                scored.sort(key=lambda x: -x[0])
                for s, c, why in scored:
                    scanned.append({"rpid": c.get("rpid") or c.get("id"),
                                    "bvid": c.get("bvid"), "score": s,
                                    "why": "/".join(why),
                                    "text": str(c.get("content") or c.get("text") or "")[:120]})
                    if len(replied) + len(queued) >= int(_cfg.get("replyPerRound") or 1):
                        break
                    if len(_replied()["rpid"]) + len(_pending_load()) >= int(_cfg.get("replyPerDay") or 3):
                        note.append("今天回/待确认够了（上限 %s）" % _cfg.get("replyPerDay"))
                        break
                    if not _cfg.get("replyEnabled"):
                        note.append("回复开关没开（replyEnabled=关），先打开才真发")
                        break
                    if len(_pending_load()) >= 20:
                        note.append("待确认队列已满（20 条），先处理")
                        break
                    ans = _chat(_REPLY_PROMPT.format(
                        text=str(c.get("content") or c.get("text") or "")[:400],
                        title=str(c.get("title") or c.get("bvid") or ""),
                        tone=_cfg.get("tone") or "你自己的语气，像个真在看视频的人"))
                    if not ans:
                        note.append("本地模型没回出来")
                        continue
                    bad = _reply_problem(ans)
                    if bad:
                        note.append("模型回复没过审（%s），没发" % bad)
                        continue
                    if _cfg.get("requireConfirm", True):
                        item = _pending_add({
                            "bvid": c.get("bvid"),
                            "rpid": int(c.get("rpid") or c.get("id") or 0),
                            "target": str(c.get("content") or c.get("text") or "")[:400],
                            "title": str(c.get("title") or c.get("bvid") or ""),
                            "score": s, "why": why, "reply": ans,
                        })
                        queued.append(item)
                        note.append("待确认：%s" % item["id"])
                        continue
                    ok2, why2 = guard.can_write()
                    if not ok2:
                        note.append("写预算/冷却挡住了")
                        break
                    ok3, rr = b.call("bili_reply", {
                        "bvid": c.get("bvid"), "text": ans,
                        "rpid": int(c.get("rpid") or c.get("id") or 0)}, timeout=150)
                    err3 = _bridge_error(rr) if ok3 else ""
                    if ok3 and not err3:
                        guard.spend_write()
                        _mark_replied(c.get("rpid") or c.get("id"))
                        replied.append({"rpid": c.get("rpid"), "text": ans})
                    else:
                        note.append("写回复失败：%s" % (err3 or str(rr)[:60]))
                # 游标在本轮处理完后落盘：即使回复额度/过滤跳过，也不重复抓同一批旧评论
                _guard_state_save(_guard_state_absorb(state, r))

    _last["lastPollAt"] = time.strftime("%H:%M")
    _last["lastPollNote"] = "；".join(note) or ("处理了 %d 条指令：%s" % (
        len(dm_done), "、".join(d.get("cmd", "") for d in dm_done)) if dm_done else "没事")
    _last["repliedToday"] = len(_replied()["rpid"])
    _log("轮询：%s" % _last["lastPollNote"])
    return {"ok": True, "dm": dm_done, "scanned": scanned, "replied": replied,
            "pending": queued, "note": _last["lastPollNote"], "at": _last["lastPollAt"]}


def _loop():
    while not _stop_flag:
        try:
            _poll_once()
        except Exception as e:
            _log("轮询出错：%s" % e)
        for _ in range(int(_cfg.get("pollMinutes") or 15) * 60):
            if _stop_flag:
                return
            time.sleep(1)


# ------------------------------------------------------------------ 对外接口
def whale_status():
    """养鱼的状态：监听开关、作息窗口、风控、今天回了几条。"""
    r = C.RiskGuard().status()
    return {"ok": True, "id": PLUGIN_ID, "name": PLUGIN_NAME, "version": PLUGIN_VERSION,
            "listening": bool(_thread and _thread.is_alive()),
            "window": _window_text(), "inWindow": _in_window(),
            "ownerUid": _cfg.get("ownerUid") or "",
            "watchList": _watch_bvids(),
            "cfg": dict(_cfg), "risk": r,
            "repliedToday": len(_replied()["rpid"]),
            "pendingCount": len(_pending_load()),
            "lastPollAt": _last["lastPollAt"], "lastPollNote": _last["lastPollNote"],
            "model": _model()}


def whale_config(key=None, value=None):
    """看/改配置。不传 key 返回全部；传 key 不传 value 是读；都传是写。

    只认白名单里的键，类型不对会直接报错，免得配出个四不像。
    """
    if key is None:
        return {"ok": True, "cfg": dict(_cfg)}
    if key not in DEFAULTS:
        return {"ok": False, "error": "没有这个配置项：%s" % key}
    if value is None:
        return {"ok": True, "key": key, "value": _cfg.get(key)}
    if key == "watchBvids":
        vals, bad, overflow = _parse_watch_bvids(value)
        if bad:
            return {"ok": False, "error": "不是有效 BV 号：%s" % "、".join(bad[:3])}
        if overflow:
            return {"ok": False, "error": "守评论最多配置 %d 个视频（每个都要额外请求，太多容易招风控）" % _WATCH_MAX}
        value = ",".join(vals)
    dv = DEFAULTS[key]
    try:
        if isinstance(dv, bool):
            v = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
        elif isinstance(dv, int):
            v = int(value)
        else:
            v = "" if value is None else str(value)
    except Exception as e:
        return {"ok": False, "error": "值不对：%r" % (e,)}
    with _lock:
        _cfg[key] = v
        _save_cfg()
    out = {"ok": True, "key": key, "value": v}
    if key == "watchBvids":
        out["items"] = _watch_bvids()
    return out


def whale_poll(manual=1):
    """手动跑一轮：扫私信指令 + 扫评论 + 该回的回。"""
    try:
        return _poll_once(manual=bool(manual))
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def whale_start():
    """开始后台监听（默认只在作息窗口里动）。"""
    global _thread, _stop_flag
    with _lock:
        if _thread and _thread.is_alive():
            return {"ok": True, "note": "已经在听了"}
        if not _cfg.get("listenDm") and not _cfg.get("listenComment"):
            return {"ok": False, "error": "两个监听都关着，先开一个再开始"}
        _stop_flag = False
        _thread = threading.Thread(target=_loop, daemon=True)
        _thread.start()
    _log("养鱼已就位（监听默认关：私信=%s 评论=%s）"
         % (_cfg.get("listenDm"), _cfg.get("listenComment")))
    return {"ok": True, "note": "已开始，每 %s 分钟一轮" % _cfg.get("pollMinutes")}


def whale_stop():
    """停止后台监听。"""
    global _thread, _stop_flag
    _stop_flag = True
    with _lock:
        _thread = None
    return {"ok": True, "note": "停止监听"}


def whale_dm(limit=10):
    """收件箱里最近的私信（只读主人 ↔ 本号的会话）。"""
    owner_uid = str(_cfg.get("ownerUid") or "").strip()
    if not owner_uid:
        return {"ok": False, "error": "未配置主人 UID（ownerUid），无法读取与主人的私信"}
    ok, r = C.bridge().call("bili_dm_inbox", {"uid": int(owner_uid), "limit": int(limit or 10)}, timeout=150)
    if not ok:
        return {"ok": False, "error": str(r)[:200]}
    err = _bridge_error(r)
    if err:
        return {"ok": False, "error": err}
    items = _as_items(r, ("items", "list"))
    return {"ok": True, "items": items}


def whale_send_dm(uid, text):
    """给某人发私信（走风控闸门）。"""
    guard = C.RiskGuard()
    ok, why = guard.can_dm()
    if not ok:
        return {"ok": False, "error": why}
    ok, r = C.bridge().call("bili_send_message",
                            {"receiver_uid": int(uid), "text": str(text)}, timeout=120)
    if not ok:
        return {"ok": False, "error": str(r)[:200]}
    d = _parse_obj(r)
    if d.get("success") is False or d.get("ok") is False:
        return {"ok": False, "error": str(d.get("error") or r)[:200]}
    guard.spend_dm()
    return {"ok": True, "message": d.get("message") or "私信已发送"}


def whale_scan():
    """只扫描评论区，不回复。看看现在有什么值得回的。"""
    guard = C.RiskGuard()
    ok, why = guard.can_read()
    if not ok:
        return {"ok": False, "error": why}
    guard.spend_read()
    watch = _watch_bvids()
    state = _guard_state_load()
    ok, r = C.bridge().call("bili_guard_scan", _scan_args(watch, state), timeout=180)
    if not ok:
        return {"ok": False, "error": str(r)[:200]}
    err = _bridge_error(r)
    if err:
        return {"ok": False, "error": err}
    items = _guard_items(r)
    out = []
    for c in items or []:
        s, why = _score(c)
        out.append({"rpid": c.get("rpid") or c.get("id"), "bvid": c.get("bvid"),
                    "score": s, "why": "/".join(why) or "不值得",
                    "worth": s >= _WORTH_MIN,
                    "text": str(c.get("content") or c.get("text") or "")[:160]})
    out.sort(key=lambda x: -x["score"])
    return {"ok": True, "count": len(out), "items": out, "watch": watch}


def whale_pending():
    """待人工确认的回复队列（自动回复生成前不直接发 B 站）。"""
    items = _pending_load()
    return {"ok": True, "count": len(items), "items": items}


def whale_confirm(pending_id):
    """确认队列里的一条回复：重新过闸门、扣写预算、发送并移出队列。"""
    pid = str(pending_id or "").strip()
    if not pid:
        return {"ok": False, "error": "缺少待确认 id"}
    items = _pending_load()
    item = next((x for x in items if str(x.get("id")) == pid), None)
    if not item:
        return {"ok": False, "error": "没有这条待确认回复：%s" % pid}
    ttl = int(_cfg.get("pendingTtlHours") or 24)
    if ttl and time.time() - int(item.get("createdAt") or 0) > ttl * 3600:
        _pending_remove(pid)
        return {"ok": False, "error": "这条待确认已超过 %d 小时，已移出队列" % ttl}
    rpid = int(item.get("rpid") or 0)
    if rpid and rpid in _replied()["rpid"]:
        _pending_remove(pid)
        return {"ok": False, "error": "这条已经回复过了，已移出队列"}
    topic = _topic_problem({"content": item.get("target") or "", "title": item.get("title") or ""})
    if topic:
        return {"ok": False, "error": "原评论命中主题黑名单（%s），未发送" % topic}
    bad = _reply_problem(item.get("reply"))
    if bad:
        return {"ok": False, "error": "回复没过审（%s），未发送" % bad}
    guard = C.RiskGuard()
    ok, why = guard.can_write()
    if not ok:
        return {"ok": False, "error": why}
    ok, r = C.bridge().call("bili_reply", {
        "bvid": item.get("bvid"), "text": item.get("reply"), "rpid": rpid}, timeout=150)
    if not ok:
        return {"ok": False, "error": str(r)[:200]}
    err = _bridge_error(r)
    if err:
        return {"ok": False, "error": err}
    guard.spend_write()
    _mark_replied(rpid)
    _pending_remove(pid)
    return {"ok": True, "id": pid, "bvid": item.get("bvid"), "rpid": rpid,
            "text": item.get("reply")}


def whale_reject(pending_id, reason=""):
    """拒绝一条待确认回复，移出队列不发送。"""
    pid = str(pending_id or "").strip()
    if not pid:
        return {"ok": False, "error": "缺少待确认 id"}
    n = _pending_remove(pid)
    if not n:
        return {"ok": False, "error": "没有这条待确认回复：%s" % pid}
    return {"ok": True, "id": pid, "rejected": True}


def whale_reply(bvid, rpid, text=None):
    """手动回一条评论。不给 text 就让本地模型想一句。"""
    guard = C.RiskGuard()
    ok, why = guard.can_write()
    if not ok:
        return {"ok": False, "error": why}
    if not text:
        text = _chat(_REPLY_PROMPT.format(
            text="（手动回复）", title=bvid,
            tone=_cfg.get("tone") or "你自己的语气，像个真在看视频的人"))
    if not text:
        return {"ok": False, "error": "本地模型没回出来"}
    bad = _reply_problem(text)
    if bad:
        return {"ok": False, "error": "回复没过审（%s），未发送" % bad}
    ok, r = C.bridge().call("bili_reply", {"bvid": bvid, "text": text,
                                           "rpid": int(rpid or 0)}, timeout=150)
    if not ok:
        return {"ok": False, "error": str(r)[:200]}
    err = _bridge_error(r)
    if err:
        return {"ok": False, "error": err}
    guard.spend_write()
    _mark_replied(rpid)
    return {"ok": True, "text": text}


def whale_unblock():
    """风控退避时手动解除（确认没事了再用）。"""
    C.RiskGuard().clear_block()
    return {"ok": True, "note": "已解除退避"}


def apis():
    return [whale_status, whale_config, whale_poll, whale_start, whale_stop,
            whale_dm, whale_send_dm, whale_scan, whale_pending, whale_confirm,
            whale_reject, whale_reply, whale_unblock]


def setup(ctx):
    global _ctx
    _ctx = ctx
    _load_cfg()
    _last["repliedToday"] = len(_replied()["rpid"])
    ctx.log(PLUGIN_ID, "已就位（监听默认关：私信=%s 评论=%s）"
            % (_cfg.get("listenDm"), _cfg.get("listenComment")))
    # 配置里已开监听就自动拉起后台线程，避免"开关开着却没在听"。
    # BiliBridge 长驻子进程在首次工具调用时按需自启，这里不用管。
    if _cfg.get("listenDm") or _cfg.get("listenComment"):
        try:
            r = whale_start()
            ctx.log(PLUGIN_ID, "自动监听：%s" % r.get("note", r))
        except Exception as e:
            ctx.log(PLUGIN_ID, "自动监听启动失败：%r" % (e,))


def shutdown():
    global _stop_flag
    _stop_flag = True
