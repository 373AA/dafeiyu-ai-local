# -*- coding: utf-8 -*-
"""
灵魂记忆 / 人格卡片 v1.1（本地化移植自 DSH 插件 dsh-soul-md）
==============================================================

三样东西：

1. **人格卡片（soul card）**：一张写着"它是谁"的第一人称小卡片。
   - 手动改：`soul_update(name, card)`（标记 src=manual，自动更新不覆盖）；
   - 自动写：`soul_card_refresh()` 用本机 4B（dfy_models 的 persona 场景）读
     主记忆的 profile/pref/★ 条目，写成第一人称自画像；程序负责清洗、
     剔除照抄主记忆的行、长度上限、旧卡备份；后台线程每 7 天且记忆有变化
     才自动更新一次（失败保留旧卡，6 小时后再试）。
2. **分层长期记忆**：core + 自建话题；**主记忆 memory.json 是唯一事实源**，
   全局 profile/pref/fact/topic 单向镜像进 core（保留 kind/pin/ts 元数据），
   dsh / proj:* 隔离池不镜像；手工条目（无 mid）与人格卡保留。
3. **按话题召回（v1.1 净化）**：
   - 只召回「主记忆段不带」的条目：profile / pref / ★pin 每轮必带，灵魂层不再重复；
   - topic 超过 7 天（与主记忆 prompt 同一时效）不再召回；
   - 查询词去停用词（用户/主人/大肥鱼/有点/…）+ 中文 bigram + 英文/数字词，
     IDF 加权，低于门槛的不要；每条带 `[话题]` 前缀，最多 5 条 / 600 字。

参数对齐原版：记忆总量上限 1MB、卡片上限 64KB、召回关键词方式。
"""

import os
import re
import json
import math
import time
import hashlib
import datetime
import threading

PLUGIN_ID = "soul_md"
PLUGIN_NAME = "灵魂记忆"
PLUGIN_ICON = "🧠"
PLUGIN_VERSION = "1.1.0"

MAX_BYTES = 1048576        # 记忆总量上限 1MB
SOUL_MAX_BYTES = 65536     # 卡片上限 64KB
RECALL_MAX_TOPICS = 5      # 兼容旧参数名：最多返回条目数同用
RECALL_MAX_ITEMS = 5
RECALL_MAX_CHARS = 600
INJECT_MAX_CHARS = 24000
RECALL_MIN_SCORE = 2.5     # 低于这个分数的命中不要（IDF 加权后）
TOPIC_TTL_DAYS = 7         # 与前端 prompt.ts 的 topic 7 天时效一致

CARD_MAX_CHARS = 800
CARD_MIN_CHARS = 28
CARD_LINE_SIM = 0.75       # 生成行与主记忆原文的 bigram Dice 相似度超过就剔除（防照抄）
CARD_AUTO_DAYS = 7
CARD_RETRY_SEC = 6 * 3600
CARD_MAX_INPUT = 1600

APPEND_MIN_CHARS = 4
APPEND_MAX_CHARS = 120
TOPIC_MAX_CHARS = 16

# 旧 memory.json 的存放位置（老机器 D 盘那套布局）：只有显式指定才迁
LEGACY_MEMORY = os.environ.get("DFY_LEGACY_MEMORY") or ""

# 主记忆里哪些 kind 进入灵魂层镜像（pin 只是标记，kind 仍是 fact/pref）
MIRROR_KINDS = {"profile", "pref", "fact", "topic"}
ALWAYS_ON_KINDS = {"profile", "pref"}

# 查询停用词：长词在前，切词时先剔除
_STOP_WORDS = [
    "可不可以", "大肥鱼", "为什么", "是不是", "有没有", "能不能", "怎么样", "知道吗",
    "帮我看看", "大肥", "肥鱼", "用户", "主人", "正在", "希望", "要求", "关注", "有点",
    "什么", "怎么", "一个", "这个", "那个", "可以", "不要", "我的", "我们", "你们",
    "他们", "帮我", "帮忙", "给我", "一下", "就是", "还是", "已经", "现在", "相关",
    "内容", "工作", "情况", "问题", "进行", "觉得", "感觉", "最近", "今天", "明天",
    "昨天", "知道", "记得", "时候", "其实", "应该", "自己", "没有", "不是", "但是",
    "因为", "所以", "如果", "然后", "而且", "或者", "一些", "这些", "那些", "里面",
    "出来", "起来", "东西", "事情", "说话", "好的", "谢谢", "你好", "您好", "在吗",
    "这次", "那次", "一点", "总是", "老是", "一直", "好多", "很多", "比较", "非常",
    "特别", "真的", "可能", "大概", "也许", "好像", "一样", "这样", "那样", "怎样",
    "哪里", "哪个", "请问", "麻烦", "看看", "聊聊", "聊两句", "陪我", "我吧", "我啊",
]
_STOP_SORTED = sorted(_STOP_WORDS, key=len, reverse=True)
_ASCII_STOP = {"the", "and", "for", "you", "are", "not", "with", "that", "this",
               "have", "was", "but", "can", "what", "how", "why", "who", "user",
               "users", "ok", "okay", "please", "about", "from", "your", "our"}

# 一眼就能看出的"模型推理痕迹"——这些不是事实，不该进记忆
_NOISE_PAT = re.compile(
    r"(首先[，,、]|关键点[是：:]|我需要|现在[，,]?看对话|让我|"
    r"我需要提炼|我应该|根据要求|作为[^\s]{0,8}记忆整理器|"
    r"^\s*(用户|大肥鱼|大肥|AI|ai)\s*(说|问|答)?\s*[:：]|"   # 对话原文，不是事实
    r"输出规则|只输出|每条一行|已经记录过的不要重复)")

_ctx = None
_state = None
_lock = threading.RLock()
_last_sync_mtime = None
_card_stop = threading.Event()


# ---------------------------------------------------------------- 工具
def _now():
    return int(time.time())


def _path():
    return _ctx.plugin_data(PLUGIN_ID, "state.json")


def _default_state():
    return {
        "cards": {},        # {名字: 卡片正文}
        "active": "大肥鱼",
        "topics": {},       # {话题: [ {at, text, mid?, kind?, pin?, ts?} ]}
        "migrated": False,
        "created": _now(),
        "version": 2,
        "cards_meta": {},   # {名字: {src: auto|manual, at, chars, from?, sig?}}
        "cards_backup": {}, # {名字: {card, at}}
        "hidden": {},       # {mid: ts} 灵魂层隐藏（不复活）的镜像条目
        "last_sync": 0,
        "last_card_try": 0,
    }


def _load():
    global _state
    if _state is None:
        s = _ctx.read_json(_path(), None)
        if not isinstance(s, dict):
            s = _default_state()
        for k, v in _default_state().items():
            s.setdefault(k, v)
        for k in ("topics", "cards", "cards_meta", "cards_backup", "hidden"):
            if not isinstance(s.get(k), dict):
                s[k] = {}
        _state = s
    return _state


def _save():
    if _state is not None:
        _ctx.write_json(_path(), _state)


def _total_chars(s):
    n = 0
    for t, items in (s.get("topics") or {}).items():
        for it in items:
            n += len(str(it.get("text", "")))
    return n


def _clean_fact(t):
    """判断一条旧 fact 是不是真事实（不是模型的碎碎念）。"""
    t = str(t or "").strip()
    if not t:
        return None
    if len(t) > 60:                 # 太长的基本是把 prompt 抄进来了
        return None
    if _NOISE_PAT.search(t):
        return None
    if t.count("，") > 4:
        return None
    if not re.search(r"[\u4e00-\u9fff]", t):
        return None
    return t


def _bigrams_cn(s):
    """中文连续片段切成 bigram 集合（忽略非中文字符）。"""
    out = set()
    for seg in re.findall(r"[\u4e00-\u9fff]+", str(s or "")):
        if len(seg) == 1:
            continue
        for i in range(len(seg) - 1):
            out.add(seg[i:i + 2])
    return out


def _sim_text(a, b):
    """两段文本的 bigram Dice 相似度（0~1），用于防照抄/去重。"""
    a = str(a or "").strip().lower()
    b = str(b or "").strip().lower()
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    A = _bigrams_cn(a) | set(re.findall(r"[a-z0-9_]{2,}", a))
    B = _bigrams_cn(b) | set(re.findall(r"[a-z0-9_]{2,}", b))
    if not A or not B:
        return 0.0
    return 2.0 * len(A & B) / (len(A) + len(B))


def _query_tokens(q):
    """查询分词（v1.1）：英文/数字整词 + 中文去停用词后的 bigram。

    返回 [(token, weight)]，token 已小写去重；weight：英文/数字 1.5，中文 bigram 1.0。
    """
    q = str(q or "").lower()
    out = []
    seen = set()

    def add(tok, w):
        if not tok or tok in seen:
            return
        seen.add(tok)
        out.append((tok, w))

    for m in re.finditer(r"[a-z][a-z0-9_.+-]{1,}|\d{3,}[a-z0-9]*", q):
        t = m.group(0).strip("._-+")
        if len(t) >= 2 and t not in _ASCII_STOP:
            add(t, 1.5)

    cn = "".join(re.findall(r"[\u4e00-\u9fff]+", q))
    if cn:
        for w in _STOP_SORTED:
            if w in cn:
                cn = cn.replace(w, "|")
        for seg in cn.split("|"):
            if len(seg) < 2:
                continue
            for i in range(len(seg) - 1):
                add(seg[i:i + 2], 1.0)
    return out


# 兼容旧名（外部/probe 可能还在用）
def _tokens(q):
    return [t for t, _w in _query_tokens(q)]


def _ts_to_secs(ts):
    try:
        v = float(ts or 0)
    except Exception:
        v = 0.0
    if v <= 0:
        return 0
    return int(v / 1000) if v > 1e12 else int(v)


def _item_expired(it, now_ms=None):
    """镜像来的 topic 条目超过 7 天视为过期（与主记忆 prompt 同规则）；手工条目不过期。"""
    if str(it.get("kind") or "") != "topic":
        return False
    try:
        ts = float(it.get("ts") or 0)
    except Exception:
        ts = 0.0
    if ts <= 0:
        ts = float(it.get("at") or 0) * 1000.0
    if ts <= 0:
        return False
    if now_ms is None:
        now_ms = time.time() * 1000.0
    return (now_ms - ts) > TOPIC_TTL_DAYS * 86400 * 1000.0


def _is_always_on(it):
    """主记忆段每轮必带的条目：profile / pref / ★pin（灵魂层不再重复召回）。"""
    return (str(it.get("kind") or "") in ALWAYS_ON_KINDS) or bool(it.get("pin"))


# ---------------------------------------------------------------- 迁移
def _migrate_legacy():
    """把旧的 data/memory.json 迁进来，顺便洗掉推理痕迹。"""
    s = _load()
    if s.get("migrated"):
        return 0, 0
    if not (LEGACY_MEMORY and os.path.exists(LEGACY_MEMORY)):
        s["migrated"] = True
        _save()
        return 0, 0
    try:
        with open(LEGACY_MEMORY, "r", encoding="utf-8") as f:
            old = json.load(f)
    except Exception:
        s["migrated"] = True
        _save()
        return 0, 0

    kept, dropped = 0, 0
    if isinstance(old, dict):
        facts = old.get("facts")
        if isinstance(facts, list):
            for t in facts:
                c = _clean_fact(t)
                if c:
                    _append("core", c, save=False)
                    kept += 1
                else:
                    dropped += 1
        for key in ("user", "relationship"):
            v = old.get(key)
            if isinstance(v, str) and v.strip() and len(v.strip()) <= 60:
                _append("core", "%s：%s" % (
                    "主人" if key == "user" else "关系", v.strip()), save=False)
                kept += 1
    s["migrated"] = True
    _save()
    return kept, dropped


# ---------------------------------------------------------------- 主记忆镜像
def _memory_json_path():
    """与主程序 大肥鱼AI.py 的 memory_file 同一个解析器（dfy_paths），别再各猜一套。"""
    import dfy_paths as _paths
    return _paths.memory_file()


def _read_memory_json():
    try:
        with open(_memory_json_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return None


def _sync_memory_json(force=False):
    """把主记忆 memory.json 的**全局条目**单向镜像到 core 话题（带元数据）。

    主记忆（memory.json + 向量/相关性检索）是唯一事实源：
    - 新增 / 改字 / 删除 / 移出全局域 都跟随主记忆；
    - 每条补 kind / pin / ts（灵魂层召回过滤用）；
    - `hidden` 里的 mid 不再镜像（删了不复活，除非 memory_unhide）；
    - 手工条目（无 mid）与人格卡保留；同一 mtime 不重复解析。

    返回 (added, updated, removed)。
    """
    global _last_sync_mtime
    if not _ctx:
        return (0, 0, 0)
    path = _memory_json_path()
    try:
        mtime = os.stat(path).st_mtime
    except OSError:
        return (0, 0, 0)
    if not force and _last_sync_mtime == mtime:
        return (0, 0, 0)

    data = _read_memory_json()
    if data is None:
        _ctx.log(PLUGIN_ID, "主记忆镜像读取失败")
        return (0, 0, 0)

    desired = {}
    for it in data.get("items") or []:
        if not isinstance(it, dict):
            continue
        mid = str(it.get("id") or "").strip()
        text = str(it.get("text") or "").strip()
        if not mid or not text:
            continue
        scope = str(it.get("scope") or "global")
        if scope not in ("global", ""):
            continue  # dsh / proj:* 是隔离池，不进闲聊灵魂层
        kind = str(it.get("kind") or "")
        if kind not in MIRROR_KINDS:
            continue
        try:
            raw_ts = float(it.get("ts") or 0)
        except Exception:
            raw_ts = 0.0
        at = int(raw_ts / 1000) if raw_ts > 1e12 else int(raw_ts)
        desired[mid] = {
            "text": text, "at": at, "kind": kind,
            "pin": bool(it.get("pin")), "ts": int(raw_ts),
        }

    s = _load()
    topics = s.setdefault("topics", {})
    hidden = s.setdefault("hidden", {})
    core = topics.get("core", [])
    if not isinstance(core, list):
        core = []

    added = updated = removed = 0
    dirty = False
    seen = set()
    manual_by_text = {}
    kept = []
    for it in core:
        if not isinstance(it, dict):
            continue
        mid = it.get("mid")
        if mid:
            if mid in hidden:
                dirty = True    # 被隐藏：清出去，不参与召回
                continue
            d = desired.get(mid)
            if d:
                for k in ("text", "at", "kind", "pin", "ts"):
                    if it.get(k) != d[k]:
                        it[k] = d[k]
                        dirty = True
                if str(it.get("text", "")) != d["text"]:
                    updated += 1
                seen.add(mid)
                kept.append(it)
            else:
                removed += 1
                dirty = True  # 主记忆已删，或被移出全局域
        else:
            txt = str(it.get("text", ""))
            if txt:
                manual_by_text.setdefault(txt, it)
            kept.append(it)

    for mid, d in desired.items():
        if mid in seen or mid in hidden:
            continue
        claim = manual_by_text.get(d["text"])
        if claim is not None and not claim.get("mid"):
            # 旧版一次性迁移/手工留下的同文条目：认领到对应 id，避免重复
            claim["mid"] = mid
            claim["at"] = d["at"]
            claim["kind"] = d["kind"]
            claim["pin"] = d["pin"]
            claim["ts"] = d["ts"]
            seen.add(mid)
            dirty = True
        else:
            item = {"at": d["at"], "text": d["text"], "mid": mid}
            item["kind"] = d["kind"]
            item["pin"] = d["pin"]
            item["ts"] = d["ts"]
            kept.append(item)
            added += 1
            dirty = True

    if kept:
        topics["core"] = kept
    elif "core" in topics:
        del topics["core"]

    s["last_sync"] = _now()
    if dirty:
        _save()
    else:
        # last_sync 变了也不值得每次落盘；只在有变化时保存
        pass
    _last_sync_mtime = mtime
    return added, updated, removed


# ---------------------------------------------------------------- 记忆读写
def _append(topic, text, save=True):
    s = _load()
    topic = str(topic or "core").strip() or "core"
    text = str(text or "").strip()
    if not text:
        return False
    items = s["topics"].setdefault(topic, [])
    # 去重：同一话题里已有一模一样的不重复写
    for it in items:
        if str(it.get("text", "")) == text:
            return False
    items.append({"at": _now(), "text": text, "kind": "note"})
    # 超容量就从最老的话题里丢最老的条目
    while _total_chars(s) > MAX_BYTES:
        oldest_topic, oldest_at = None, None
        for t, arr in s["topics"].items():
            if not arr:
                continue
            a = arr[0].get("at", 0)
            if oldest_at is None or a < oldest_at:
                oldest_at, oldest_topic = a, t
        if oldest_topic is None:
            break
        if oldest_topic == "core" and len(s["topics"]["core"]) <= 1:
            break
        s["topics"][oldest_topic].pop(0)
        if not s["topics"][oldest_topic]:
            del s["topics"][oldest_topic]
    if save:
        _save()
    return True


# ---------------------------------------------------------------- 人格卡
def _card_source():
    """给自动人格卡用的素材：主记忆全局 profile/pref/★ 条目 + 用户名。"""
    data = _read_memory_json()
    items = []
    user = ""
    if isinstance(data, dict):
        user = str(data.get("user") or "").strip()
        for it in data.get("items") or []:
            if not isinstance(it, dict):
                continue
            if str(it.get("scope") or "global") not in ("global", ""):
                continue
            kind = str(it.get("kind") or "")
            if kind in ALWAYS_ON_KINDS or it.get("pin"):
                text = str(it.get("text") or "").strip()
                if text:
                    items.append({"text": text, "pin": bool(it.get("pin")),
                                  "kind": kind, "ts": float(it.get("ts") or 0)})
    items.sort(key=lambda x: (0 if x["pin"] else 1, -x["ts"]))
    lines, used = [], 0
    for it in items:
        t = it["text"]
        if used + len(t) > CARD_MAX_INPUT:
            break
        lines.append(t)
        used += len(t)
    sig = hashlib.sha1(("\n".join(lines) + "|" + user).encode("utf-8")).hexdigest()
    return {"user": user, "items": lines, "sig": sig}


def _build_card_prompt(src):
    who = ("主人的称呼是「%s」。" % src["user"]) if src.get("user") else ""
    body = "\n".join("- " + x for x in src["items"])
    return (
        "你是大肥鱼，住在主人电脑里的本地 AI 伙伴。" + who + "\n"
        "下面是你长期记住的、主人明确说过或要求过的事：\n" + body + "\n\n"
        "请写一张「你自己的小卡片」，第一人称（用「我」），让以后每次聊天你都记得自己是谁、怎么和主人相处。\n"
        "要求：\n"
        "- 写 3~6 句短句，每行一句，总共不超过 260 字；\n"
        "- 写你怎么称呼他、你答应过他的做事方式、你在意的约定；可以带一点你自己的口吻；\n"
        "- 不要逐条照抄上面的原句，要用自己的话概括改写；\n"
        "- 不要编造上面没出现的事；不要编号、不要标题、不要解释你写了什么。"
    )


def _clean_card(raw, sources):
    """清洗模型输出成卡片：去 think/引号/列表符，剔除照抄主记忆的行与重复行。"""
    txt = str(raw or "")
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.S | re.I)
    txt = re.sub(r"</?think>", "", txt, flags=re.I)
    txt = txt.replace("**", "").replace("__", "").replace("`", "")
    out = []
    for ln in txt.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("```"):
            continue
        ln = re.sub(r"^(?:#{1,6}\s*|[-*•·]\s*|\d+\s*[.、)）]\s*|[（(]\d+[)）]\s*)", "", ln).strip()
        ln = ln.strip("「」『』“”\"' ")
        if len(ln) < 5 or len(ln) > 120:
            continue
        if not re.search(r"[\u4e00-\u9fff]", ln):
            continue
        if any(_sim_text(ln, s) >= CARD_LINE_SIM for s in sources):
            continue          # 照抄主记忆原句 → 不要（主记忆段已带）
        if any(_sim_text(ln, x) >= 0.7 for x in out):
            continue
        out.append(ln)
    return "\n".join(out).strip()[:CARD_MAX_CHARS]


def _backup_card(s, name, old):
    if not old:
        return
    s.setdefault("cards_backup", {})[name] = {"card": old, "at": _now()}


def _card_src(meta, cur):
    src = str((meta or {}).get("src") or "")
    if src in ("auto", "manual"):
        return src
    return "manual" if cur else "auto"


def _card_due(s, now=None):
    if now is None:
        now = _now()
    name = s.get("active") or "大肥鱼"
    cur = (s.get("cards") or {}).get(name, "")
    meta = (s.get("cards_meta") or {}).get(name) or {}
    if _card_src(meta, cur) == "manual":
        return False
    if now - int(s.get("last_card_try") or 0) < CARD_RETRY_SEC:
        return False
    if not cur:
        return True
    if now - int(meta.get("at") or 0) < CARD_AUTO_DAYS * 86400:
        return False
    try:
        if meta.get("sig") == _card_source()["sig"]:
            return False
    except Exception:
        pass
    return True


def soul_card_refresh(force=0):
    """重新生成当前人格卡（第一人称自画像）。

    force=1：手动触发（按钮/API），手改过的卡也会被覆盖（旧卡进 cards_backup）；
    force=0：后台自动检查——手改卡跳过；卡未满 7 天或记忆没变化跳过；失败等 6 小时再试。
    模型只负责「写」；清洗、防照抄、长度、节流、回退都由程序做。
    """
    global _state
    try:
        force_b = bool(int(force or 0))
    except Exception:
        force_b = bool(force)
    if not _ctx:
        return {"ok": False, "error": "未初始化"}
    with _lock:
        s = _load()
        name = s.get("active") or "大肥鱼"
        cur = s["cards"].get(name, "")
        meta = (s.get("cards_meta") or {}).get(name) or {}
        if not force_b:
            if _card_src(meta, cur) == "manual":
                return {"ok": True, "skipped": "manual", "name": name, "chars": len(cur)}
            if not _card_due(s):
                return {"ok": True, "skipped": "not_due", "name": name, "chars": len(cur)}
        try:
            src = _card_source()
        except Exception as e:
            return {"ok": False, "error": "读主记忆失败：%r" % (e,)}
        if not src["items"]:
            return {"ok": False, "error": "主记忆里还没有画像/偏好/★ 条目可参考"}
        s["last_card_try"] = _now()
        _save()
        try:
            import dfy_models as _dm
            raw = _dm.chat("persona", [{"role": "user", "content": _build_card_prompt(src)}],
                           max_tokens=360, timeout=25, think=False)
        except Exception as e:
            return {"ok": False, "error": "本机模型不可用：%r" % (e,)}
        card = _clean_card(raw, src["items"] + ([src["user"]] if src.get("user") else []))
        if len(card) < CARD_MIN_CHARS:
            return {"ok": False, "error": "生成结果不可用（太短或全是照抄）"}
        if cur:
            _backup_card(s, name, cur)
        s["cards"][name] = card
        s["cards_meta"][name] = {
            "src": "auto", "at": _now(), "chars": len(card),
            "from": len(src["items"]), "sig": src["sig"],
        }
        _save()
        _ctx.log(PLUGIN_ID, "人格卡已生成（%d 字，参考 %d 条长期记忆）" % (len(card), len(src["items"])))
        return {"ok": True, "name": name, "card": card, "chars": len(card),
                "from": len(src["items"]), "src": "auto"}


def _card_loop():
    if _card_stop.wait(45):
        return
    while not _card_stop.is_set():
        try:
            if _card_due(_load()):
                soul_card_refresh(0)
        except Exception:
            pass
        if _card_stop.wait(180):
            break


def _start_card_thread():
    try:
        if os.environ.get("DFY_SOUL_NO_THREAD"):
            return
        t = threading.Thread(target=_card_loop, name="soul-card", daemon=True)
        t.start()
    except Exception:
        pass


def _stop_card_thread():
    try:
        _card_stop.set()
    except Exception:
        pass


# ---------------------------------------------------------------- 对外接口
def setup(ctx):
    global _ctx
    _ctx = ctx
    with _lock:
        _load()
        try:
            kept, dropped = _migrate_legacy()
            if kept or dropped:
                ctx.log(PLUGIN_ID, "旧记忆迁移：保留 %d 条，丢弃 %d 条推理痕迹" % (kept, dropped))
        except Exception as e:
            ctx.log(PLUGIN_ID, "迁移失败：%r" % (e,))
        try:
            a, u, r = _sync_memory_json(force=True)
            if a or u or r:
                ctx.log(PLUGIN_ID, "主记忆镜像：新增 %d、更新 %d、移除 %d" % (a, u, r))
        except Exception as e:
            ctx.log(PLUGIN_ID, "主记忆镜像失败：%r" % (e,))
        s = _load()
        name = s.get("active") or "大肥鱼"
        card = s["cards"].get(name, "")
        ctx.log(PLUGIN_ID, "灵魂记忆就绪：%d 个话题 / %d 条 / 人格卡 %s" % (
            len(s.get("topics", {})), sum(len(v) for v in s.get("topics", {}).values()),
            ("%d 字" % len(card)) if card else "空"))
    _card_stop.clear()
    _start_card_thread()


def shutdown():
    _stop_card_thread()


def soul_get(name=""):
    """读人格卡片。没传名字就返回当前激活的那张（带元信息）。"""
    if not _ctx:
        return {"ok": False}
    with _lock:
        s = _load()
        n = str(name or s.get("active") or "大肥鱼")
        card = s["cards"].get(n, "")
        meta = (s.get("cards_meta") or {}).get(n) or {}
        return {
            "ok": True, "name": n, "card": card,
            "names": list(s["cards"].keys()), "active": s.get("active", ""),
            "meta": {
                "src": _card_src(meta, card), "at": int(meta.get("at") or 0),
                "chars": len(card), "from": int(meta.get("from") or 0),
            },
            "version": PLUGIN_VERSION,
        }


def soul_update(name, card):
    """手动更新（或新建）一张人格卡片 → 标记 manual，自动更新不再覆盖。上限 64KB。"""
    if not _ctx:
        return {"ok": False}
    with _lock:
        s = _load()
        n = str(name or s.get("active") or "大肥鱼")
        c = str(card or "").strip()[:SOUL_MAX_BYTES]
        old = s["cards"].get(n, "")
        if old and old != c:
            _backup_card(s, n, old)
        s["cards"][n] = c
        s["active"] = n
        s["cards_meta"][n] = {"src": "manual", "at": _now(), "chars": len(c)}
        _save()
        return {"ok": True, "name": n, "chars": len(c)}


def memory_append(text, topic="core"):
    """在灵魂层写一条手写笔记（无 mid，不参与主记忆同步）。

    校验：4~120 字；topic ≤16 字；与已有条目（含主记忆全局条目）重复或过于相似
    （bigram Dice ≥0.75）一律拒绝。主记忆里该记的请去主记忆面板加。
    """
    if not _ctx:
        return {"ok": False}
    with _lock:
        txt = str(text or "").strip()
        tp = str(topic or "core").strip() or "core"
        if tp != "core" and not re.match(r"^[\w\u4e00-\u9fff/·\-]{1,%d}$" % TOPIC_MAX_CHARS, tp):
            return {"ok": False, "error": "话题名不合法（最多 %d 字，字母/数字/中文/斜杠）" % TOPIC_MAX_CHARS}
        if len(txt) < APPEND_MIN_CHARS:
            return {"ok": False, "error": "太短了（至少 %d 个字）" % APPEND_MIN_CHARS}
        if len(txt) > APPEND_MAX_CHARS:
            return {"ok": False, "error": "太长了（最多 %d 字，长内容请拆开或去主记忆面板）" % APPEND_MAX_CHARS}
        if _NOISE_PAT.search(txt):
            return {"ok": False, "error": "读着像推理过程/对话原文，不像一条记忆"}
        s = _load()
        # 先查主记忆（唯一事实源）：相近就让用户去记忆面板改，别在灵魂层另起一条
        data = _read_memory_json() or {}
        for it in data.get("items") or []:
            if not isinstance(it, dict):
                continue
            t2 = str(it.get("text") or "")
            if t2 and _sim_text(txt, t2) >= 0.75:
                return {"ok": False, "error": "主记忆里已有相近的一条（请在记忆面板管理）：" + t2[:30],
                        "similar": t2, "in_main": True}
            if t2 and t2 == txt:
                return {"ok": False, "error": "主记忆里已有一模一样的一条（请在记忆面板管理）", "dup": True,
                        "in_main": True}
        for arr in s.get("topics", {}).values():
            for it in arr:
                if it.get("mid"):
                    continue      # 镜像条目上面已在主记忆里查过
                t2 = str(it.get("text", ""))
                if t2 == txt:
                    return {"ok": False, "error": "已经有一条一模一样的了", "dup": True}
                if _sim_text(txt, t2) >= 0.85:
                    return {"ok": False, "error": "和灵魂层已有条目太像：" + t2[:30], "similar": t2}
        ok = _append(tp, txt)
        if not ok:
            return {"ok": False, "error": "写入失败（重复或空）"}
        return {"ok": True, "topic": tp, "total": len(s.get("topics", {}).get(tp, [])),
                "topics": len(s.get("topics", {}))}


def _recall_items(query, max_items=None, max_chars=None):
    """灵魂层召回核心：返回 (picked, meta)。纯程序打分 + 过滤。"""
    if not _ctx:
        return [], {"eligible": 0, "filtered": {"always_on": 0, "expired": 0, "low_score": 0},
                    "tokens": [], "chars": 0}
    with _lock:
        try:
            _sync_memory_json()
        except Exception:
            pass
        s = _load()
        topics = s.get("topics") or {}
        now_ms = time.time() * 1000.0
        eligible = []
        filtered = {"always_on": 0, "expired": 0, "low_score": 0}
        for topic, arr in topics.items():
            for it in arr:
                if not isinstance(it, dict):
                    continue
                text = str(it.get("text", "")).strip()
                if not text:
                    continue
                if _is_always_on(it):
                    filtered["always_on"] += 1
                    continue
                if _item_expired(it, now_ms):
                    filtered["expired"] += 1
                    continue
                eligible.append({"topic": topic, "text": text, "kind": str(it.get("kind") or ""),
                                 "at": int(it.get("at") or 0), "mid": it.get("mid") or ""})

        toks = _query_tokens(query)
        N = max(1, len(eligible))
        texts = [e["text"].lower() for e in eligible]
        idf = {}
        for t, _w in toks:
            df = sum(1 for x in texts if t in x)
            idf[t] = math.log((N + 1.0) / (df + 1.0)) + 1.0

        picked = []
        for e, low in zip(eligible, texts):
            hits = []
            score = 0.0
            for t, w in toks:
                if t in low:
                    hits.append(t)
                    score += idf.get(t, 1.0) * w
            if not hits:
                continue
            if score < RECALL_MIN_SCORE:
                filtered["low_score"] += 1
                continue
            picked.append({"topic": e["topic"], "text": e["text"], "score": round(score, 2),
                           "hits": hits, "kind": e["kind"], "at": e["at"]})

        picked.sort(key=lambda x: (-x["score"], -x["at"]))
        try:
            mi = int(max_items or RECALL_MAX_ITEMS)
            mc = int(max_chars or RECALL_MAX_CHARS)
        except Exception:
            mi, mc = RECALL_MAX_ITEMS, RECALL_MAX_CHARS
        out, used = [], 0
        for p in picked:
            line_len = len(p["text"]) + len(p["topic"]) + 6
            if len(out) >= max(1, mi):
                break
            if used + line_len > mc:
                break
            out.append(p)
            used += line_len
        meta = {"eligible": len(eligible), "filtered": filtered,
                "tokens": [t for t, _w in toks], "chars": used,
                "considered": len(picked)}
        return out, meta


def memory_recall(query, max_topics=RECALL_MAX_TOPICS, max_chars=RECALL_MAX_CHARS):
    """按关键词捞回相关记忆（v1.1 净化版），返回可直接塞 prompt 的文本：`- [话题] 正文`。"""
    if not _ctx:
        return ""
    items, _meta = _recall_items(query, max_items=max_topics, max_chars=max_chars)
    return "\n".join("- [%s] %s" % (it["topic"], it["text"]) for it in items)


def memory_recall_ex(query, max_topics=RECALL_MAX_TOPICS, max_chars=RECALL_MAX_CHARS):
    """测试召回明细：命中条目（分数/命中词/话题）+ 被过滤统计 + 分词结果。"""
    if not _ctx:
        return {"ok": False}
    try:
        items, meta = _recall_items(query, max_items=max_topics, max_chars=max_chars)
    except Exception as e:
        return {"ok": False, "error": repr(e)}
    return {"ok": True, "query": str(query or ""), "items": items,
            "filtered": meta["filtered"], "tokens": meta["tokens"],
            "eligible": meta["eligible"], "considered": meta["considered"],
            "chars": meta["chars"], "text": "\n".join(
                "- [%s] %s" % (it["topic"], it["text"]) for it in items)}


def soul_context(query):
    """给 prompt 用的完整注入：人格卡片 + 净化后的召回记忆。"""
    if not _ctx:
        return ""
    with _lock:
        try:
            _sync_memory_json()  # memory.json 有变化时先对账，mtime 未变则零成本
        except Exception:
            pass
        s = _load()
        name = s.get("active", "") or "大肥鱼"
        card = s["cards"].get(name, "")
    mem = memory_recall(query)
    parts = []
    if card:
        parts.append("【你是谁】\n" + card[:INJECT_MAX_CHARS])
    if mem:
        parts.append("【你记得的】\n" + mem)
    return "\n\n".join(parts)


def memory_list():
    """列出所有话题和条目数 + 人格卡元信息 + 同步/隐藏状态。"""
    if not _ctx:
        return {"ok": False}
    with _lock:
        try:
            _sync_memory_json()
        except Exception:
            pass
        s = _load()
        info = []
        total_items = 0
        for t, items in (s.get("topics") or {}).items():
            info.append({"topic": t, "count": len(items)})
            total_items += len(items)
        info.sort(key=lambda x: (-x["count"], 0 if x["topic"] == "core" else 1, x["topic"]))
        name = s.get("active") or "大肥鱼"
        card = s["cards"].get(name, "")
        meta = (s.get("cards_meta") or {}).get(name) or {}
        hidden = s.get("hidden") or {}
        return {
            "ok": True, "topics": info, "totalChars": _total_chars(s),
            "totalItems": total_items,
            "cards": list(s["cards"].keys()),
            "card": {"name": name, "chars": len(card),
                     "src": _card_src(meta, card), "at": int(meta.get("at") or 0)},
            "lastSync": int(s.get("last_sync") or 0),
            "hidden": len(hidden),
            "version": PLUGIN_VERSION,
        }


def memory_show(topic, limit=50):
    """列出某话题的条目（带类型/★/是否过期/可删标记）。"""
    if not _ctx:
        return []
    with _lock:
        try:
            _sync_memory_json()
        except Exception:
            pass
        s = _load()
        items = list((s.get("topics") or {}).get(str(topic or "core"), []))
        try:
            n = int(limit or 50)
        except Exception:
            n = 50
        now_ms = time.time() * 1000.0
        out = []
        for it in items[-max(1, n):]:
            at = it.get("at", 0) or 0
            try:
                when = datetime.datetime.fromtimestamp(
                    at / 1000.0 if at > 1e12 else at
                ).strftime("%m-%d %H:%M") if at else ""
            except Exception:
                when = ""
            out.append({
                "at": at, "when": when, "text": it.get("text", ""),
                "kind": str(it.get("kind") or ("note" if not it.get("mid") else "")),
                "pin": bool(it.get("pin")),
                "expired": _item_expired(it, now_ms),
                "always": _is_always_on(it),
                "mid": it.get("mid") or "",
            })
        return out


def memory_forget(topic, text="", mid=""):
    """删灵魂层条目：镜像条目写 hidden[mid]（下次同步不再复活）；手写条目直接删。
    给了 mid 优先按 mid；否则给了 text 删那一条；都没给则删整个话题。
    """
    if not _ctx:
        return {"ok": False, "error": "未初始化"}
    with _lock:
        s = _load()
        t = str(topic or "core")
        topics = s.get("topics", {})
        if t not in topics:
            return {"ok": False, "error": "没有这个话题"}
        if not text and not mid:
            del topics[t]
            _save()
            return {"ok": True, "removed": "topic"}
        arr = topics[t]
        before = len(arr)
        gone = []
        rest = []
        for x in arr:
            if (mid and x.get("mid") == mid) or ((not mid) and text and str(x.get("text", "")) == str(text)):
                gone.append(x)
            else:
                rest.append(x)
        if not rest:
            del topics[t]
        else:
            topics[t] = rest
        hidden = s.setdefault("hidden", {})
        hidden_n = 0
        for x in gone:
            if x.get("mid"):
                hidden[str(x["mid"])] = _now()
                hidden_n += 1
        _save()
        return {"ok": True, "removed": before - len(rest), "hidden": hidden_n}


def memory_hidden():
    """看被隐藏（不再召回）的镜像条目，供页面恢复。"""
    if not _ctx:
        return []
    with _lock:
        s = _load()
        hidden = s.get("hidden") or {}
        if not hidden:
            return []
        data = _read_memory_json() or {}
        by_mid = {}
        for it in data.get("items") or []:
            if isinstance(it, dict):
                by_mid[str(it.get("id") or "")] = str(it.get("text") or "")
        out = []
        for mid, ts in hidden.items():
            out.append({"mid": mid, "text": by_mid.get(mid, "（主记忆里已不存在）"), "at": int(ts or 0)})
        out.sort(key=lambda x: -x["at"])
        return out


def memory_unhide(mid):
    """恢复隐藏的镜像条目（按 memory.json 重新对账回来）。"""
    if not _ctx:
        return {"ok": False}
    with _lock:
        s = _load()
        hidden = s.setdefault("hidden", {})
        m = str(mid or "")
        if m not in hidden:
            return {"ok": False, "error": "没有隐藏过这一条"}
        del hidden[m]
        _save()
        try:
            _sync_memory_json(force=True)
        except Exception as e:
            return {"ok": False, "error": repr(e)}
        return {"ok": True, "mid": m}


def memory_sync():
    """手动触发一次与主记忆 memory.json 的对账（前端插件页可用）。"""
    if not _ctx:
        return {"ok": False}
    with _lock:
        try:
            a, u, r = _sync_memory_json(force=True)
            return {"ok": True, "added": a, "updated": u, "removed": r}
        except Exception as e:
            return {"ok": False, "error": repr(e)}


def apis():
    return [soul_get, soul_update, soul_card_refresh, memory_append, memory_recall,
            memory_recall_ex, soul_context, memory_list, memory_show, memory_forget,
            memory_hidden, memory_unhide, memory_sync]