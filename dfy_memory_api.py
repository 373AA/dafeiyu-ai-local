# -*- coding: utf-8 -*-
"""阶段 2b（续）：跨对话长期记忆 API。

从 大肥鱼AI.py 原样搬出（只搬不改逻辑）：记忆读写/迁移、去重与容量、语义排序、
检索（RRF + 时效衰减）、夜间提炼、桌宠同步、olivia 注入包装。
主程序保留同名兼容导入；记忆文件路径由主程序在启动时注入 MEMORY_FILE。
"""
import datetime
import functools
import json
import os
import re
import threading
import time

MEMORY_FILE = ""

try:
    import dfy_consolidate as _consol
except Exception:
    _consol = None

# 记忆冲突/取代判定（2026-12-22）：新条是否把旧说法作废。模型/模块不在时静默跳过，不影响写入。
try:
    import dfy_mem_conflict as _memconf
except Exception:
    _memconf = None


MEM_KINDS = ("profile", "pref", "project", "fact", "topic")
_MEM_KIND_RULES = (
    ("profile", re.compile(r"称呼|叫他|昵称|名字叫|是.{0,14}(工程师|设计师|程序员|经理|老板|学生|老师|医生)"
                           r"|在广州|在深圳|在上海|在湛江|职业|行业|年龄|岁"
                           r"|毕业|学历|专科|本科|硕士|博士|研究生|工作.{0,3}年")),
    ("pref", re.compile(r"希望|要求|喜欢|不喜欢|讨厌|偏好|不要|别用|别太|风格|语气|习惯|简洁|直接|详细|称呼他"
                        r"|一直|打算|想学|想转|计划")),
    ("topic", re.compile(r"新闻|时事|热点|关税|维权|政策|事件|楼市|股价")),
    ("fact", re.compile(r"正在|在做|项目|关注|学习|研究|开发")),
)

def _mem_kind_of(text):
    s = str(text or "")
    for k, rx in _MEM_KIND_RULES:
        if rx.search(s):
            return k
    return "fact"

_MEM_CHITCHAT = re.compile(r"辛苦|谢谢|晚安|早安|早上好|加油|么么|抱抱|爱你|在吗$")

def _default_memory():
    return {"user": "", "relationship": "", "facts": [], "items": [], "updated": ""}

def _mem_migrate(m):
    """老数据（只有 facts）升级成 items：按内容猜类型，不丢记忆。

    顺手丢掉寒暄空壳（「用户薛先生辛苦啦」这种不是事实，留着每轮都往提示词里塞）。
    """
    items = m.get("items")
    if isinstance(items, list) and items:
        return m
    old = [str(x).strip() for x in (m.get("facts") or []) if str(x).strip()]
    now = int(time.time() * 1000)
    items = []
    for i, t in enumerate(old):
        if _MEM_CHITCHAT.search(t) and not re.search(r"称呼|工程师|职业|偏好|喜欢|要求", t):
            continue
        items.append({"id": "m%d%02d" % (now, i), "text": t[:120], "kind": _mem_kind_of(t),
                      "scope": "global", "tags": [], "ts": now - (len(old) - i) * 86400000,
                      "src": "migrated"})
    m["items"] = items
    m["facts"] = [it["text"] for it in items]
    if not m.get("user"):
        for it in items:
            mm = re.search(r"称呼(?:他|她)?(?:为)?「?([\u4e00-\u9fffA-Za-z0-9_]{1,10})」?", it["text"])
            if mm:
                m["user"] = mm.group(1).strip()
                break
    return m

def load_memory():
    """读取跨对话长期记忆；老格式在内存里升级成 items。"""
    try:
        if os.path.exists(MEMORY_FILE):
            with open(MEMORY_FILE, "r", encoding="utf-8-sig") as f:   # 容 BOM，否则记忆会静默读空
                m = json.load(f)
            if isinstance(m, dict):
                m.setdefault("user", "")
                m.setdefault("relationship", "")
                m.setdefault("facts", [])
                had_items = bool(m.get("items"))
                m = _mem_migrate(m)
                # 首次从老格式升级后落盘一次：文件里能直接看到类型，出问题也能手工改
                if not had_items and m.get("items"):
                    try:
                        tmp = MEMORY_FILE + ".tmp"
                        with open(tmp, "w", encoding="utf-8") as wf:
                            json.dump(m, wf, ensure_ascii=False, indent=2)
                        os.replace(tmp, MEMORY_FILE)
                    except Exception:
                        pass
                return m
        return _default_memory()
    except Exception:
        return _default_memory()

def _mem_norm_items(items):
    out = []
    for it in (items or []):
        if not isinstance(it, dict):
            continue
        t = str(it.get("text") or "").strip()
        if not t:
            continue
        k = str(it.get("kind") or "")
        if k not in MEM_KINDS:
            k = _mem_kind_of(t)
        rec = {
            "id": str(it.get("id") or ("m%d" % int(time.time() * 1000))),
            "text": t[:120], "kind": k,
            "scope": str(it.get("scope") or "global")[:60],
            "tags": [str(x)[:20] for x in (it.get("tags") or []) if str(x).strip()][:8],
            "ts": int(it.get("ts") or int(time.time() * 1000)),
            "src": str(it.get("src") or "")[:40],
            # pin = 用户特意要求记住的那几条：不受话题相关性淘汰，每轮都带。
            # 必须在这里显式重建，save_memory 会把 items 过一遍本函数，漏字段等于写不进去。
            "pin": bool(it.get("pin")),
        }
        # 记忆冲突取代（2026-12-22）：旧条不删只标失效；新条记下它取代了谁。
        # 同样必须显式重建，否则 save_memory 一过就丢。
        if it.get("superseded_by"):
            rec["superseded_by"] = str(it.get("superseded_by"))[:40]
            rec["superseded_at"] = int(it.get("superseded_at") or 0)
            rec["supersede_why"] = str(it.get("supersede_why") or "")[:80]
        sup = it.get("supersedes")
        if isinstance(sup, list) and sup:
            rec["supersedes"] = [str(x)[:40] for x in sup if str(x).strip()][:8]
        out.append(rec)
    return out[:120]

def save_memory(mem):
    try:
        os.makedirs(os.path.dirname(MEMORY_FILE), exist_ok=True)
        mem = dict(mem or {})
        mem["items"] = _mem_norm_items(mem.get("items") or [])
        # facts 是投影，不是第二个真源：老调用点（桌宠同步、摘要面板）读它。
        # 已被新说法取代的旧条不再投影出去——不能把作废的旧地址/旧公司名再喂给桌宠。
        mem["facts"] = [it["text"] for it in mem["items"] if not it.get("superseded_by")]
        mem["updated"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        tmp = MEMORY_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(mem, f, ensure_ascii=False, indent=2)
        os.replace(tmp, MEMORY_FILE)
        try:
            _sync_pet_memory(mem)
        except Exception:
            pass
        return "ok"
    except Exception as e:
        return str(e)

def _mem_date(it):
    """这条记忆的「记下日期」YYYY-MM-DD（本地时区）。

    迁移来的老条目（src=migrated）的 ts 是迁移时按顺序倒推的假时间（00:00 整、一日一条），
    不能当真实日期用，返回空串不显示。
    """
    try:
        if not isinstance(it, dict) or str(it.get("src") or "") == "migrated":
            return ""
        ts = int(it.get("ts") or 0)
        if ts <= 0:
            return ""
        if ts > 100000000000:      # 毫秒
            ts = ts / 1000.0
        return time.strftime("%Y-%m-%d", time.localtime(ts))
    except Exception:
        return ""


def _mem_supersede_check(mem, new_item, use_llm=True):
    """新条入库后检查它是否取代旧条：旧条标 superseded_by/at/why，新条记 supersedes。不删除旧条。

    失败静默返回 []，不影响写入主流程。
    """
    try:
        if _memconf is None or not isinstance(new_item, dict):
            return []
        res = _memconf.detect(new_item, mem.get("items") or [], use_llm=use_llm)
        if not res.get("ids"):
            return []
        return _memconf.apply(mem, new_item, res)
    except Exception:
        return []


def memory_add(text, kind=None, scope="global", tags=None, pin=True):
    """手动加一条记忆；和已有条目太像就返回已有的。

    pin 默认 True：能走到这个入口的（面板手写、设置页添加）都是用户主动要记的，
    性质上就该每轮都带，不该被"和这句话题不相关"淘汰。
    2026-12-22：写入后跑冲突检测——命中则把旧条标失效（返回里 superseded 列出被取代的旧条）。
    """
    t = (text or "").strip()
    if not t:
        return {"ok": False, "error": "empty"}
    m = load_memory()
    for it in m["items"]:
        if it.get("superseded_by"):
            continue                      # 已失效的旧条不算重复：不能因为旧说法还在就把新说法挡回去
        if _mem_sim(t, it["text"]) >= 0.62:
            # 已经存在的条目，用户又主动说了一次，就地升级成"特意记住"
            if pin and not it.get("pin"):
                it["pin"] = True
                save_memory(m)
            return {"ok": True, "dup": True, "item": it}
    k = kind if kind in MEM_KINDS else _mem_kind_of(t)
    it = {"id": "m%d" % int(time.time() * 1000), "text": t[:120], "kind": k,
          "scope": (scope or "global")[:60],
          "tags": [str(x)[:20] for x in (tags or [])][:8],
          "ts": int(time.time() * 1000), "src": "manual", "pin": bool(pin)}
    m["items"].append(it)
    if len(m["items"]) > 60:
        # 淘汰只动 fact/topic：画像、偏好、以及用户特意要求记住的，不能因为聊得多被挤掉；
        # 已失效的旧条视同可淘汰（soft），不占长期名额。
        keep = [x for x in m["items"] if not x.get("superseded_by") and (x["kind"] in ("profile", "pref") or x.get("pin"))]
        soft = [x for x in m["items"] if x.get("superseded_by") or (x["kind"] not in ("profile", "pref") and not x.get("pin"))]
        soft.sort(key=lambda x: x.get("ts") or 0)
        m["items"] = (keep + soft[-40:])[:60]
    dead = _mem_supersede_check(m, it)
    save_memory(m)
    return {"ok": True, "item": it,
            "superseded": [{"id": x.get("id"), "text": x.get("text")} for x in dead]}

def memory_delete(mid):
    m = load_memory()
    n = len(m["items"])
    m["items"] = [x for x in m["items"] if str(x.get("id")) != str(mid)]
    if len(m["items"]) == n:
        return {"ok": False, "error": "not_found"}
    save_memory(m)
    return {"ok": True, "left": len(m["items"])}

def memory_update(mid, text=None, kind=None, scope=None, pin=None):
    m = load_memory()
    hit = None
    for x in m["items"]:
        if str(x.get("id")) == str(mid):
            hit = x
            break
    if not hit:
        return {"ok": False, "error": "not_found"}
    old_text = str(hit.get("text") or "")
    if text is not None and str(text).strip():
        hit["text"] = str(text).strip()[:120]
    if pin is not None:
        # 面板上的「标为重要」：打开后不管聊什么都会带上
        hit["pin"] = bool(pin)
    if kind in MEM_KINDS:
        hit["kind"] = kind
        # 类型换了作用域也要跟着换，否则「项目」记忆会永远挂在一个错的项目上
        if kind == "project":
            hit["scope"] = (str(scope) if scope and str(scope).startswith("proj:") else hit.get("scope") or "global")[:60]
        else:
            hit["scope"] = "global"
    elif scope:
        hit["scope"] = str(scope)[:60]
    hit["ts"] = int(time.time() * 1000)
    dead = []
    if str(hit.get("text") or "") != old_text:
        # 面板把文字改成「公司搬到深圳总部」这类更新说法时，也让它去作废旧条
        dead = _mem_supersede_check(m, hit)
    save_memory(m)
    return {"ok": True, "item": hit,
            "superseded": [{"id": x.get("id"), "text": x.get("text")} for x in dead]}


def memory_supersede(old_id, new_id="", why="manual"):
    """手动把一条旧记忆标为已失效（被 new_id 取代；不给 new_id 就只标失效）。不删除旧条。"""
    m = load_memory()
    old = next((x for x in m["items"] if str(x.get("id")) == str(old_id)), None)
    if not old:
        return {"ok": False, "error": "not_found"}
    new = None
    if str(new_id or "").strip():
        new = next((x for x in m["items"] if str(x.get("id")) == str(new_id)), None)
        if not new:
            return {"ok": False, "error": "new_not_found"}
    res = {"ids": [str(old_id)], "why": str(why or "手动标记失效")[:80], "via": "manual"}
    hit = []
    if _memconf is not None and new is not None:
        hit = _memconf.apply(m, new, res)
    if not hit:
        old["superseded_by"] = str(new_id) if new is not None else "manual"
        old["superseded_at"] = int(time.time() * 1000)
        old["supersede_why"] = str(why or "手动标记失效")[:80]
    save_memory(m)
    return {"ok": True, "item": old}


def memory_unsupersede(mid):
    """恢复一条被标失效的记忆（撤销取代），并把它从新条的 supersedes 里摘掉。"""
    m = load_memory()
    hit = None
    for x in m["items"]:
        if str(x.get("id")) == str(mid):
            hit = x
            break
    if not hit:
        return {"ok": False, "error": "not_found"}
    by = str(hit.get("superseded_by") or "")
    for k in ("superseded_by", "superseded_at", "supersede_why"):
        hit.pop(k, None)
    if by:
        for x in m["items"]:
            sup = x.get("supersedes")
            if isinstance(sup, list) and str(mid) in [str(y) for y in sup]:
                left = [y for y in sup if str(y) != str(mid)]
                if left:
                    x["supersedes"] = left
                else:
                    x.pop("supersedes", None)
    save_memory(m)
    return {"ok": True, "item": hit}

def _mem_locked(fn):
    """记忆的读-改-写必须串行：面板手动改和后端后台提炼撞一起时会互相覆盖。

    用 functools.wraps 而不是手写 __name__：_safe_api 要靠 __wrapped__ 找到原签名，
    否则暴露给 JS 的接口会变成零参数，面板上的「改类型 / 标为重要」全部调不通。
    """
    @functools.wraps(fn)
    def w(*a, **k):
        with _MEM_LOCK:
            return fn(*a, **k)
    return w

memory_add = _mem_locked(memory_add)
memory_delete = _mem_locked(memory_delete)
memory_update = _mem_locked(memory_update)
memory_supersede = _mem_locked(memory_supersede)
memory_unsupersede = _mem_locked(memory_unsupersede)

_mem_vec_cache = {}          # text -> 向量；同一句话只算一次


def memory_rank(query, top=8):
    """语义排序：用本机 embedding 算每条记忆和当前这句话的余弦相似度。

    返回 {"ok":True,"items":[{id,score,kind,scope,ts}]}；
    模型没起、超时、接口失败一律返回 {"ok":False}，调用方回退字面打分——语义只是加分项，不能成为单点。
    """
    try:
        q = str(query or "").strip()[:300]
        if not q:
            return {"ok": False}
        mem = load_memory()
        cand = [it for it in mem["items"]
                if it.get("kind") in ("fact", "topic", "project") and it.get("text")
                and not it.get("superseded_by")]
        if not cand:
            return {"ok": True, "items": []}
        import hashlib
        def _k(t):
            return hashlib.sha1(t.encode("utf-8", "ignore")).hexdigest()
        need = []
        for it in cand:
            t = it["text"]
            if _k(t) not in _mem_vec_cache and t not in need:
                need.append(t)
        import dfy_models as _dm
        if need:
            vs = _dm.embed(need, timeout=4)
            if not vs:
                return {"ok": False}
            for t, v in zip(need, vs):
                _mem_vec_cache[_k(t)] = v
        qv = _dm.embed([q], timeout=4)
        if not qv:
            return {"ok": False}
        qv = qv[0]
        qn = sum(a * a for a in qv) ** 0.5
        out = []
        for it in cand:
            v = _mem_vec_cache.get(_k(it["text"]))
            if not v:
                continue
            vn = sum(b * b for b in v) ** 0.5
            sc = (sum(a * b for a, b in zip(qv, v)) / (qn * vn)) if qn and vn else 0.0
            out.append({"id": it["id"], "score": round(float(sc), 4), "kind": it.get("kind"),
                        "scope": it.get("scope") or "global", "ts": it.get("ts") or 0})
        out.sort(key=lambda x: x["score"], reverse=True)
        # 上限放到 60（记忆总容量）：以前只回 10 条，记忆超过 10 条之后，
        # 排名 11 以后的条目在前端永远拿不到向量分，纯语义相关的那几条会被系统性漏掉。
        return {"ok": True, "items": out[:max(1, min(60, int(top or 8)))]}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def memory_search(query, scope=None, top=8, track=True):
    """给模型用的记忆检索：把匹配到的记忆**原文**交回去。

    memory_rank 只回 id+分数（前端自己拿本地副本对文本），模型看不到内容。
    这条是「用户问『我之前跟你说过什么 / 工作任务里定过什么』」时走的路：
    默认翻全部（含 DSH 池），也可以只要 scope=dsh 单独翻工作区那摞。
    已被新说法取代的失效旧条（superseded_by）不返回；每条带 date（记下日期）与 ts，
    同一件事冲突时以较新者为准。track=False 给抽检用：不写召回记录、不影响遗忘曲线。
    """
    try:
        q = str(query or "").strip()
        mem = load_memory()
        want = str(scope or "all").strip().lower()
        def _keep(it):
            s = str(it.get("scope") or "global")
            if want in ("", "all"):
                return True
            if want == "dsh":
                return s == "dsh"
            if want == "global":
                return s == "global"
            if want.startswith("proj:"):
                return s == want
            return True
        # 已被新说法取代的失效旧条不参与检索；返回里带 date，冲突时以日期较新者为准。
        cand = [it for it in mem["items"] if it.get("text") and not it.get("superseded_by") and _keep(it)]
        if not cand:
            return {"ok": True, "items": [], "total": 0}
        vec = {}
        if q:
            r = memory_rank(q, top=60)
            if r.get("ok"):
                vec = {x["id"]: float(x.get("score") or 0) for x in r["items"]}
        # 类脑三期：召回时间衰减——得分 × 0.55~1.0 的时效系数（pin 免疫；异常不影响检索）
        try:
            rw = _consol.recency_weights(cand) if _consol is not None else {}
        except Exception:
            rw = {}
        # 类脑四期 P1：混合检索改用 RRF（Reciprocal Rank Fusion）——向量序 + 字面序两路排名融合，
        # 不看原始量纲（余弦分 vs bigram 分），两路都靠前的条目自然浮上来；归一化到「两路都第一 = 1.0」。
        lex = {}
        if q:
            for it in cand:
                try:
                    lex[it["id"]] = float(_mem_sim(q, it["text"]))
                except Exception:
                    lex[it["id"]] = 0.0
        _K = 20.0
        _vec_order = sorted([i for i, s in vec.items() if s > 0], key=lambda i: -vec[i])
        _lex_order = sorted([i for i, s in lex.items() if s > 0], key=lambda i: -lex[i])
        _vr = {i: n for n, i in enumerate(_vec_order)}
        _lr = {i: n for n, i in enumerate(_lex_order)}
        def _base_score(it):
            i = it["id"]
            s = 0.0
            if i in _vr:
                s += 1.0 / (_K + _vr[i])
            if i in _lr:
                s += 1.0 / (_K + _lr[i])
            return s / (2.0 / (_K + 1.0))
        def _score(it):
            return _base_score(it) * float(rw.get(str(it.get("id") or ""), 1.0))
        # 同分时新的在前：冲突的两条同时被搜出来时，别让旧说法因为排在前面被模型当成答案
        ranked = sorted(cand, key=lambda it: (_score(it), float(it.get("ts") or 0)), reverse=True)
        if q:
            # 有关键词时，分数为 0 的（完全不相干）不要占名额——除非用户就想看全部
            ranked = [x for x in ranked if _score(x) > 0.02] or ranked
        out = []
        for it in ranked[:max(1, min(20, int(top or 8)))]:
            out.append({"id": it.get("id"), "text": it["text"], "kind": it.get("kind") or "fact",
                        "scope": it.get("scope") or "global", "pin": bool(it.get("pin")),
                        "ts": it.get("ts") or 0, "date": _mem_date(it),
                        "date_approx": str(it.get("src") or "") == "migrated",
                        "score": round(_score(it), 3),
                        "recency_w": float(rw.get(str(it.get("id") or ""), 1.0))})
        dsh_n = len([x for x in mem["items"] if (x.get("scope") or "") == "dsh"])
        # 类脑：召回时间回写给夜间巩固的遗忘曲线（失败不影响检索）；抽检/探测传 track=False 不记账
        try:
            if _consol is not None and track:
                _consol.note_recall([x.get("id") for x in out if x.get("id")])
        except Exception:
            pass
        return {"ok": True, "items": out, "total": len(cand), "dsh_total": dsh_n}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _sync_pet_memory(mem):
    """把主窗口长期记忆同步进桌宠人格，让两边是同一个大肥鱼。"""
    pet_cfg = os.path.join(os.environ.get("APPDATA", ""), "dsh-pet-standalone", "config.json")
    if not os.path.exists(pet_cfg):
        return
    with open(pet_cfg, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    facts = (mem or {}).get("facts", []) or []
    base = ("你是大肥鱼，本地AI桌宠，运行在用户自己的电脑上。"
            "请用简短可爱的中文和用户交流，偶尔带点小情绪。不要说自己是AI，就说自己是大肥鱼。")
    if facts:
        block = "\n\n[你和主窗口共用的记忆，这些事你都记得]\n" + "\n".join("- " + s for s in facts[:20])
        base += block + "\n（以上来自主窗口长期记忆，和聊天界面是同一个大肥鱼。）"
    cfg.setdefault("chat", {})["default_system_prompt"] = base
    with open(pet_cfg, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

def remember_fact(text):
    """手动追加一条长期记忆（去重）。走 memory_add，保证进 items 而不是只进 facts 投影。"""
    text = (text or "").strip()
    if not text:
        return "empty"
    r = memory_add(text)
    if not r.get("ok"):
        return "empty"
    return "dup" if r.get("dup") else "ok"


def _olivia_memory_add(text, kind=None, scope="global", tags=None, pin=False):
    """L3 注入包装：olivia 信箱（外部本机进程）经 11439 回环写记忆前的规则过滤。

    判定复用主程序既有记忆正则：一次性指令/脱离语境指代/当场动作/空泛表述/
    技术细节/纯一次性事件不进长期记忆；过滤后的条目再交 memory_add 去重、控容量。
    pin 默认 False——外部来信沉淀的事实不主动打星，避免每轮都占上下文。
    """
    t = (text or "").strip()
    if not t:
        return {"ok": False, "error": "empty"}
    if _MEM_ONESHOT.search(t) or _MEM_DEIXIS.search(t) or _MEM_ACTION.match(t) \
            or _MEM_VAGUE.match(t) or _MEM_CODE.search(t):
        return {"ok": False, "error": "filtered"}
    if _MEM_EVENT.search(t) and not _MEM_PREF.search(t):
        return {"ok": False, "error": "event-filtered"}
    return memory_add(t, kind=kind, scope=scope, tags=tags, pin=bool(pin))


def _olivia_mood_extras(payload):
    """L4 注入包装：把 olivia 信箱回信情绪隔离写进 mood_engine 的 extras.olivia 槽。

    只写 extras 隔离位，不动核心 mood 四维与既有 watcher 状态；外部本机进程经
    11439 /api/mood/extras 回环调用，不直写 mood 状态文件。
    """
    if not isinstance(payload, dict):
        return {"ok": False, "error": "bad payload"}
    try:
        import mood_engine
        ms = mood_engine.load_state()
        ms.setdefault("extras", {})["olivia"] = {
            "mood": str(payload.get("mood") or "平静"),
            "label": str(payload.get("label") or ""),
            "user_text": str(payload.get("user_text") or "")[:120],
            "reply_excerpt": str(payload.get("reply_excerpt") or "")[:120],
            "updated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        mood_engine.save_state(ms)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}

_MEM_JUNK = re.compile(
    r"记忆整理器|提炼出|只输出|输出规则|这段对话|下面的对话|已记录|要求我作为|需要提炼"
    r"|随时(?:问|询问)|表示理解|表示明白|已确认$|明白了$"
    # 句首的"现在"不是废话：「现在主要做中兴西南的液冷机房」是正经事实，
    # 以前连它一起丢，等于把用户当下一句交代给吞了。只留真正属于叙述框架的词。
    r"|^(?:首先|然后|接下来|所以|因此|总之|综上|关键点|注意|分析|我理解|我需要|让我|我认为"
    r"|用户说|我：|大肥鱼：|大肥：|AI：|助手：|对话)"
)
# 一次性的事 vs 长期偏好：命中前者又没命中后者就不入库
_MEM_EVENT = re.compile(r"(加班到|吃了|去了|遇到|感到|被骂|考了|看完|刚才|刚刚|今天|昨天|昨晚|今晚|今早|前天|上周|这次)")
# 技术实现细节不是"关于用户的事"：一次任务里怎么建事务、遍历选择集，属于这次对话的过程，
# 记下来只会让记忆库变成聊天记录备份，下次还照样被当成用户立场注入。
_MEM_CODE = re.compile(r"(Execute方法|IExternalCommand|Transaction|Commit|Rollback|get_Parameter"
                       r"|选择集|命名空间|回调|构造函数|堆栈|表结构|报错信息|字段名|SQL语句)")
_MEM_PREF = re.compile(r"(喜欢|不喜欢|讨厌|习惯|总是|经常|一般|通常|每天|常常|偏好|在意|重视|想学|打算|一直)")
# 脱离语境就没有意义的指代："给中兴做液冷机房的那批图纸"——"那批"指哪批，
# 一个月后连用户自己都对不上；这类条目留着只会让模型下次乱猜。
_MEM_DEIXIS = re.compile(r"(那批|这批|那边|这边|上述|刚才|上次说)")
# 空泛到不构成事实的一句："关注插件兼容性"。有具体对象或够长的照留。
_MEM_VAGUE = re.compile(r"^(?:很|比较)?(?:关注|在意|重视|需要|希望|想要)\S{0,8}$")
# 当场吩咐的动作不是长期事实："先把插件写起来""帮我改一下这个报错"。
# 这类句子抄进记忆库最占名额——每次注入都在提醒模型"用户当前正在做某件事"，实际早做完了。
_MEM_ACTION = re.compile(r"^(?:用户)?(?:现在|先|然后|接着|再|就|快点|直接)?\s*"
                         r"(?:把|帮(?!别人|客户)|试试|看一?下|改成|改一下|写一?个|写起来|跑一下|弄一下|处理一下)")
# 一次性任务指令（M2）：本次产出动作、具体文件/日志路径、命令、测试要求。
# 这类条目即便是模型标成 pref 也不该进全局偏好——它只属于这一次干活，做完就过期。
_MEM_ONESHOT = re.compile(
    r"(\.txt|\.log|\.docx|\.xlsx|STEERED-\d+|指定路径|指定文件|只回答数字|原样贴|贴出我的命令"
    r"|写入.{0,20}(文件|路径)|保存到.{0,12}(文件|路径)|读出.{0,12}最后一行"
    r"|读取.{0,12}最后一行|创建.{0,10}文件|删除.{0,10}文件|修改.{0,10}文件"
    r"|确认.{0,10}(路径|内容)|读回内容|绝对路径)")

# 用户亲口要求"记住这条"的信号。命中的对话里提炼出来的条目会打 pin，
# 之后不受话题相关性淘汰、每轮都带——这是用户自己给的权重，不该被算法磨掉。
_MEM_EXPLICIT = re.compile(r"(记住|记一下|记下来|记着|别忘了|别忘记|帮我记住|以后都要?记|今后都要?记|要记得)")


def _mem_explicit_pin(conv_text, item_text=None):
    """只看用户自己那几行，大肥鱼复述「我记住了」不算。

    给了 item_text 就按条判：只有跟「记住…」那句对得上的条目才算用户亲自点名的。
    以前是整批布尔——用户说一句「顺便记一下」，同一轮提炼出来的别的事情也跟着升成
    pin，每轮全量注入、永远不淘汰，等于凭空多出几条"用户很在意"的假画像。
    """
    hits = []
    for line in str(conv_text or "").split("\n"):
        s = line.strip()
        if (s.startswith("我：") or s.startswith("我:")) and _MEM_EXPLICIT.search(s):
            hits.append(s[2:])
    if not hits:
        return False
    if item_text is None:
        return True
    s = str(item_text or "")
    for h in hits:
        if _mem_contained(s, h) or _mem_contained(h, s) or _mem_sim(s, h) >= 0.34:
            return True
    return False


def _mem_key(s):
    """去掉标点后的字二元组，用来算相似度。"""
    s = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", str(s or ""))
    return set(s[i:i + 2] for i in range(len(s) - 1)) or ({s} if s else set())


def _mem_sim(a, b):
    A, B = _mem_key(a), _mem_key(b)
    if not A or not B:
        return 0.0
    return len(A & B) / float(max(1, min(len(A), len(B))))


def _mem_contained(s, other):
    """s 的二元组基本都出自 other，就算 s 是 other 的一个说法。

    小模型爱把一句话拆成两半分别记：「用户做暖通和管道快六年」「用户想往数字化转」。
    两条短句互相相似度不高（分母不同），但都是同一件事的一部分，
    _mem_sim 挡不住，这条补上。短句被长句吸收，方向是短的往长的靠。
    """
    A, B = _mem_key(s), _mem_key(other)
    if not A or not B:
        return False
    return len(A & B) / float(len(A)) >= 0.7


def _mem_clean(line):
    """把模型吐的一行整理成入库格式；不像事实就返回空串。

    小模型经常不按格式：整段吐思考过程、复述对话、把"必须以用户开头"写成"用户：xxx"。
    以前不过滤就逐行入库，记忆里塞满「首先，用户要求我作为…」，而且这些每轮都会重新注入，
    模型就绕回去反复提前面聊过的事（问"认识豆包吗"也能绕到"你加班到十点"）。
    """
    s = re.sub(r"^[\-\*\u2022]\s*", "", str(line or "")).strip()
    # 只剥"1. "「2、」这种编号，不能把开头的数字一起吃掉——
    # 「2020年毕业，专科」以前会被剥成「年毕业，专科」
    s = re.sub(r"^\d{1,2}\s*[\.、\)）:：]\s*", "", s).strip()
    if not s:
        return ""
    # 模型把"以用户开头"理解成"用户：xxx"，这层壳要剥掉，否则真事实也会被当成对话记录丢掉
    s = re.sub(r"^(?:用户|主人)\s*[：:]\s*", "", s)
    s = re.sub(r"^(?:用户|主人)\s*", "", s)
    # Qwen3-4B 常写「P|我|2020年毕业」三段式，剥完 P| 之后还剩一个「我|」，
    # 不过这一层就会入库成「用户|2020年毕业，专科」——竖线跟着记忆跑一辈子
    s = re.sub(r"^(?:我|用户|主人|大肥鱼AI|大肥鱼|助手|AI)\s*[|｜]\s*", "", s)
    s = s.strip(" 　。．.,，")
    # Qwen3-4B 习惯用第一人称转述用户（「我是一个做 Revit 的…」「我在搞插件」），
    # 以前直接把「我」开头的整句丢掉，等于白提炼；这里换成「用户」再走后续过滤。
    if re.match(r"^我(?!们)", s):
        s = "用户" + s[1:]
    if not (4 <= len(s) <= 60):
        return ""
    if _MEM_JUNK.search(s):
        return ""
    if s.count("：") + s.count(":") >= 1:      # 还剩冒号，多半是对话记录/AI自我叙述
        return ""
    if re.match(r"^(?:你|大肥鱼|大肥)", s):
        return ""
    if _MEM_EVENT.search(s) and not _MEM_PREF.search(s):
        return ""                               # "加班到十点，感到疲惫"这类一次性事件
    if _MEM_CODE.search(s) and not re.match(r"^(?:用户)?(?:是|在做|正在|希望|要求|喜欢|从事)", s):
        return ""                               # 具体到代码步骤的，是这次任务的过程，不是关于用户的事
    if _MEM_ACTION.search(s) and not _MEM_PREF.search(s):
        return ""                               # "先把插件写起来"这类当场吩咐的动作，做完就过期
    if _MEM_DEIXIS.search(s) and not _MEM_PREF.search(s):
        return ""                               # 靠"那批/这个"才有意义的句子，离开原话就废
    if _MEM_VAGUE.match(s):
        return ""                               # "关注插件兼容性"这种空泛到不构成事实的
    if not re.match(r"^[\u4e00-\u9fffA-Za-z\d]", s):   # 「2020年毕业」这类以数字开头的也是事实，别一刀切
        return ""
    if s.startswith(("用户", "主人")):
        return s[:60]
    return ("用户" + s)[:60]


def _mem_grounded(s, conv):
    """提炼出来的一条，必须在原对话里找得到依据。

    小模型最爱干的事是"补全"——对话里只有「做 Revit 插件」，它能写出「用户是建筑行业工程师，在北京」。
    这种记忆一旦入库，每轮都会当真事实注入，比不记更糟。这里用字二元组覆盖率兜底：
    至少两个二元组命中、且覆盖率过 0.3，才算有依据。
    """
    core = re.sub(r"^用户", "", str(s or ""))
    A = _mem_key(core)
    if not A:
        return False
    B = _mem_key(conv)
    hit = len(A & B)
    return hit >= 2 and hit / float(len(A)) >= 0.3


_MEM_LOCK = threading.RLock()


def _mem_pick_kind(model_kind, s):
    """模型给的 P/F/T 只是参考，不能照单全收。

    4B 小模型实测：报价细节（「抗震支架按 120 元一套算」）会被标成 F，
    而 F 是"偏好"——每轮全量注入、还占 12 条画像/偏好名额。一条任务细节因此
    变成永久人设，正是记忆漂移的来源。这里以规则为准收敛：
    时事优先；pref 只有规则也判成偏好才保留；profile 同理，其余落到规则判的类型。
    """
    kr = _mem_kind_of(s)
    if kr == "topic":
        return "topic"
    if model_kind in ("profile", "pref"):
        return model_kind if kr == model_kind else kr
    return kr


def _mem_from_assistant(s, conv_text):
    """这条是不是其实是大肥鱼自己说的话？

    小模型会把助手的回答包装成「F|我|钢结构按吨位分档 38-52 元/吨」，
    剥掉「我|」就成了"用户的事实"。grounded 只查字面在不在对话里，
    查不出是谁说的，于是助手给的报价、建议会被当成用户立场长期记住。
    判据：与助手那几行的相似度 ≥0.6，且明显高于与用户那几行。
    """
    user_lines, asst_lines = [], []
    for line in str(conv_text or "").split("\n"):
        t = line.strip()
        if t.startswith(("我：", "我:", "我|", "我｜")):
            user_lines.append(t)
        elif t.startswith(("大肥鱼：", "大肥鱼:", "大肥：", "大肥:")):
            asst_lines.append(t)
    if not asst_lines:
        return False
    a_sim = _mem_sim(s, "\n".join(asst_lines))
    u_sim = _mem_sim(s, "\n".join(user_lines)) if user_lines else 0.0
    return a_sim >= 0.6 and a_sim > u_sim


def _mem_pref_already_global(s, cur):
    """这条偏好是不是已经在全局偏好里出现过（跨轮重复）。

    dsh 池里第一次冒出来的偏好不直接升全局；只有以前已经记过同类偏好，
    说明是长期倾向，才跟着进全局（M2 门槛）。
    """
    for x in (cur or {}).get("items", []):
        if x.get("superseded_by"):
            continue
        if x.get("kind") == "pref" and x.get("scope") == "global" and \
                _mem_sim(s, str(x.get("text") or "")) >= 0.62:
            return True
    return False

def reflect_memory(conv_text, model=None, scope="global"):
    """让模型从一段对话里提炼值得长期记住的事实，合并进记忆。后台静默调用。

    模型由 dfy_models 的 memory 场景决定（关思考，避免推理吃掉 200 token 名额）。
    每条带类型前缀：P=身份画像、F=长期偏好、T=其他长期事实——注入侧按类型决定给不给。
    """
    # 主对话和 DSH 工作区可能几乎同时各调一次，两边都是 load→append→save，
    # 后写的一方才保得住，先写的两条会被整个覆盖掉（实测 global 那两条就是这么没的）。
    with _MEM_LOCK:
        return _reflect_memory_locked(conv_text, scope)

def _reflect_memory_locked(conv_text, scope="global"):
    try:
        # 取尾部不是头部：前端每次只喂最近 8 条（一轮一问一答），长回答会把后面用户说的话挤出窗口。
        # 早期内容在上一轮已经提炼过，所以"最近说的"比"最先说的"更重要。
        conv_text = (conv_text or "")[-2500:]
        if len(conv_text) < 20:
            return "skip"
        # 只把用户自己那几行交给模型。助手说的话一旦混进来，小模型很爱把它们改写成「用户…」：
        # 实测把一条助手转述的新闻（DeepSeek 相关）提炼成了「用户明年 2 月初前提交 IPO 文件」，
        # grounded 和 from_assistant 两道闸门都没拦住——最省事的办法是根本别给它这段素材。
        user_lines = [x.strip() for x in conv_text.split("\n")
                      if x.strip().startswith(("我：", "我:"))]
        feed = "\n".join(user_lines)[-1500:]
        if len(feed) < 12:
            return "skip"
        cur = load_memory()
        proj_sc = str(scope or "").strip()
        if not proj_sc.startswith("proj:"):
            proj_sc = ""
        # DSH 工作区来的：挂项目的走项目（proj:<id>），没挂项目的落进 DSH 池（scope=dsh）。
        # 池子里的东西默认不进主对话——工作里说的细节不该变成闲聊的人设。
        dsh_pool = (not proj_sc) and str(scope or "").strip() == "dsh"
        # 以前这里把"已记录"的十几条整个塞进 prompt，小模型会把它当模板原样复述一遍（
        # 12 条旧记忆照抄出来，新的一句没有），去重后 added:0，等于白跑。
        # 去重本来就有 _mem_sim 兜底，提示词里不再列旧记忆。
        prompt = (
            "你是大肥鱼的记忆整理器。从下面这段对话里，提炼值得跨会话长期记住的关于用户的事实。\n"
            "只记长期有效的东西：身份职业、长期偏好、习惯、正在做的项目、重要的人和关系、在意的事。\n"
            "不要记一次性的事：今天加班到几点、今天吃了什么、刚刚说了哪句话、今天聊到哪条新闻。\n"
            "不要记本次任务的产出动作、具体文件/目录路径、命令与脚本名、测试指令、临时产物——"
            "像「把某内容写入指定文件」「读出某日志最后一行」「只回答数字」这类当场吩咐，做完就过期，不记。\n"
            "只记用户明确说过的事，不要从行为推测偏好（用户说「加班到十点」不等于「用户喜欢十点前睡觉」）。\n"
            "每行一条，格式严格为「P|事实」「F|事实」「T|事实」：P=身份画像，F=长期偏好或明确要求，T=其他长期事实。\n"
            "每条必须是用户亲口说过或明确同意的内容；可以压缩措辞，但不许补充、不许推测、不许编造。\n"
            "不要编号，不要写分析过程，不要复述对话，不要解释你在做什么。\n"
            "只要对话里出现了上面这些类别的信息就写出来，哪怕只有一条、哪怕很短，不要因为拿不准就输出 NONE。\n"
            "如果用户明确说了「记住」「以后都」「别忘了」这类要求长期记住的话，务必把那件事写出来。\n"
            "只写这段对话里新出现的、具体的内容；不要写空泛的通用描述，不要复述常见常识。\n"
            "同一条信息只写一行，不要拆成好几种说法；相近的几件事合成最短的一句，不要逐句抄对话。\n"
            "宁可少写：一段对话通常只值得记 1~3 条，不要把用户每句话都变成一条记忆。\n"
            "下面只有用户自己说的话（助手的话已省略），不要替用户补全他没说的内容。\n"
            "如果确实没有任何长期事实，才输出 NONE。\n\n对话：\n" + feed
        )
        import dfy_models as _dm
        out = (_dm.chat("memory", [{"role": "user", "content": prompt}]) or "").strip()
        if not out or out.upper().startswith("NONE"):
            return "none"
        added = 0
        touched = False
        # 本次已经收下的条目：同一轮里模型常把一件事写成两三种说法（"用户用的是Revit 2020" /
        # "用户需要兼容Revit 2020的插件"），跨轮去重挡不住，得在轮内先合一次
        local_new = []
        for line in out.split("\n"):
            raw = line.strip()
            kind = None
            mm = re.match(r"^([PFTpft])\s*[|｜:：]\s*(.+)$", raw)
            if mm:
                kind = {"p": "profile", "f": "pref", "t": "fact"}[mm.group(1).lower()]
                raw = mm.group(2)
                # 「P|我|xxx」「P|用户|xxx」三段式：中间那截是说话人，不是内容
                raw = re.sub(r"^(?:我|用户|主人|大肥鱼AI|大肥鱼|助手|AI)\s*[|｜:：]\s*", "", raw)
            s = _mem_clean(raw)
            if not s:
                continue
            # 用户说过「记住…」就按条判：只有跟那句对得上的条目打星，别的照常参与淘汰
            pinned = _mem_explicit_pin(conv_text, s)
            if not _mem_grounded(s, conv_text):
                continue
            if _mem_from_assistant(s, conv_text):
                continue                        # 这是大肥鱼说的话，不是用户的事
            if _MEM_ONESHOT.search(s) and not pinned:
                continue                        # 一次性任务指令：文件路径/命令/测试要求，不长期记
            if any(_mem_sim(s, x) >= 0.5 or _mem_contained(s, x) for x in local_new):
                continue                        # 同一轮里换个说法又说了一遍
            # 同一件事说法的细微差别也要算重。但"又提了一遍"本身是有信息量的：
            # 以前这里直接 continue，于是时事类 7 天一到就硬过期——哪怕用户天天在聊这件事。
            # 现在重复命中就续期（刷新 ts，软淘汰的时钟也从头算），显式要求过的顺手补 pin。
            dup = None
            for it in cur["items"]:
                if it.get("superseded_by"):
                    continue                       # 已失效的旧说法不续期、不复活
                if _mem_sim(s, it["text"]) >= 0.62 or _mem_contained(s, it["text"]):
                    dup = it
                    break
            if dup is not None:
                dup["ts"] = int(time.time() * 1000)
                if pinned and not dup.get("pin"):
                    dup["pin"] = True
                touched = True
                continue
            k = _mem_pick_kind(kind, s)
            # 项目对话里提炼出来的东西默认归这个项目——任务细节不外溢，新对话就不会被带偏。
            # 例外：明确是"人"的属性（称呼、职业身份）才进全局画像。
            if proj_sc:
                if k == "profile" and re.search(r"称呼|叫他|叫他为|是.{0,14}(工程师|设计师|程序员|经理|老板|学生|老师|医生)", s):
                    k, sc = "profile", "global"
                else:
                    k, sc = "project", proj_sc
            elif dsh_pool:
                # DSH 池：画像仍然全局——换到主对话也该记得他这个人。
                # 偏好要「跨轮重复出现过」或用户显式「记住/以后都」才升全局；
                # 单轮一次性指令留在 dsh 池，不外溢到主对话（M2）。任务上下文落 dsh fact。
                if k == "profile":
                    k, sc = "profile", "global"
                elif k == "pref" and (pinned or _mem_pref_already_global(s, cur)):
                    k, sc = "pref", "global"
                else:
                    k, sc = "fact", "dsh"
            else:
                sc = "global"
            # 画像/偏好重复了也认，但不许堆：同一类超过 12 条就丢最老的
            new_it = {"id": "m%d_%d" % (int(time.time() * 1000), added),
                      "text": s[:120], "kind": k,
                      "scope": sc, "tags": [],
                      "ts": int(time.time() * 1000), "src": "reflect",
                      "pin": pinned}
            cur["items"].append(new_it)
            added += 1
            local_new.append(s)
            # 新条若在宣告某件旧事变了（公司搬了/换工作了/不再…），旧条标失效但不删；失败静默
            _mem_supersede_check(cur, new_it)
            # 一次提炼最多新增 6 条：模型偶尔会把整段对话逐句抄成十几条，
            # 一次灌进记忆库等于把上下文搬进长期记忆，最典型的漂移源。
            if added >= 6:
                break
        if added or touched:
            for k in ("profile", "pref"):
                same = [it for it in cur["items"] if it["kind"] == k and not it.get("superseded_by")]
                if len(same) > 12:
                    # 只丢没标星的：用户特意交代的那几条不该被"同类太多"这条规则误伤
                    soft = [x for x in same if not x.get("pin")]
                    over = len(same) - 12
                    drop = set(id(x) for x in soft[:over])
                    cur["items"] = [x for x in cur["items"] if id(x) not in drop]
            if len(cur["items"]) > 60:
                # pin 的条目等同画像/偏好：用户特意交代的事不能因为聊得多被挤掉；
                # 已失效的旧条视同可淘汰，不占长期名额。
                keep = [x for x in cur["items"] if not x.get("superseded_by") and (x["kind"] in ("profile", "pref") or x.get("pin"))]
                soft = [x for x in cur["items"] if x.get("superseded_by") or (x["kind"] not in ("profile", "pref") and not x.get("pin"))]
                soft.sort(key=lambda x: x.get("ts") or 0)
                cur["items"] = (keep + soft[-40:])[:60]
            save_memory(cur)
        return "added:%d" % added
    except Exception as e:
        return "err:" + str(e)
