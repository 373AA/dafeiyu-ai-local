# -*- coding: utf-8 -*-
"""记忆冲突/取代判定（2026-12-22，类脑"记忆冲突"补丁）。

背景：memory.json 只有 ts（写入/最近提及时间），主对话注入不带日期，也没有"新的说法作废旧的"
机制——「三年前说发票寄广州、今年说公司搬到深圳」两条会同时留在库里。本模块只做判定，
不读写文件（落库/加锁由 dfy_memory_api 负责）：

    res = detect(new_item, items)      # -> {"ids": [旧条 id...], "why": "...", "via": "llm|rule|none"}
    apply(mem, new_item, res)          # -> 改 mem["items"]：旧条 superseded_by/at/why，新条 supersedes

判定流程（2026-12-22 真机 E2E 后收紧，旧版 8 例 few-shot 会让 4B 对无关条一律答“是”）：
1. 门控：新条命中"状态变更信号"（搬到/换成/改成/不再/离职/不做了…）→ 先算字面共享实词二元组/字面相似，
   并用本机 embedding（8082）算余弦，只把「相关」的旧条送模型（共享实词或 sim≥0.22 或 cos≥0.62）；
   “公司/单位/总部/办公室搬迁”类新条额外把旧条里带 发票/寄到/地址/办公室/公司 等办公地址词的一并纳入。
   没命中信号但字面相似 ≥0.5（否定/数字矛盾）→ 只送相似旧条。
2. 模型：dfy_models.chat("memory")，逐条问是/否（1 个发票示例 + 强约束，实测 33 条真记忆×6 种说法零误报）。
   模型答“是”还要过采信门：共享实词≥2 或 字面相似≥0.4 或 cos≥0.62 或 办公搬迁相关，防止 4B 偶发乱答。
3. 规则补强/兜底：变更信号且共享实词≥3 或字面相似≥0.5（如「发票寄广州→搬到深圳」4B 会误答否）；
   否定/数字矛盾且相似 ≥0.55。模型不可用/超时/答非所问只走这条硬规则；拿不准宁可不取代。
4. 旧条不删除、pin 也自动失效（面板可恢复：memory_unsupersede）。
"""
import re
import time

CAND_MAX = 8           # 最多送模型 N 条候选
SIM_STRONG = 0.5       # 无信号时：字面像到什么程度才值得送模型
SIM_GATE = 0.22        # 有信号时：进候选的最小字面相似度
COS_GATE = 0.62        # 进候选/采信的 embedding 余弦阈值（真冲突实测 0.67~0.81，无关 0.4~0.57）
ACCEPT_SIM = 0.4       # 模型答“是”后采信的最小字面相似
ACCEPT_GRAMS = 2       # 模型答“是”后采信的最少共享实词二元组
RULE_SIM = 0.5         # 规则补强/兜底：有信号 + 字面相似阈值
RULE_GRAMS = 3         # 规则补强/兜底：有信号 + 共享实词二元组数（发票/寄到/票寄=3；办公室/公室=2 不触发）
LLM_TIMEOUT = 20       # 本地 4B 单次判定超时（秒）；超时/看不懂回答走规则兜底

# 状态变更信号：出现这些词，说明新条很可能在宣告旧说法作废。
# 故意只收明确的"变了/不再成立"，不收"喜欢/想要"等普通偏好词，避免每次记偏好都调模型。
CHANGE_CUE = re.compile(
    r"(搬到|搬去|搬回|搬迁|迁到|迁去|迁回"
    r"|换到|换去|换成|换了|改到|改成|改为|变成|转为|转去|转行"
    r"|现在是|现在在|现在住|现在用|现在做|现在主要|目前住|目前做|目前在"
    r"|不再|已经不|不做了|不干了|不去了|不吃了|不喝了|不想做"
    r"|离职|辞职|跳槽|转岗|调岗|换工作|换公司|换部门|换了公司|换了工作"
    r"|分手|离婚|结婚|毕业了|毕业|生了|去世|改名|更名|注销|关停|停用|不用了|卖掉了|卖了|搬走|住到|定居)"
)
_NEG = re.compile(r"(不|没|别|无|勿|非|讨厌|拒绝)")
_NUM = re.compile(r"\d+(?:\.\d+)?")
_PUNCT = re.compile(r"[^\u4e00-\u9fffa-z0-9]")
# 办公/地址主题：新条宣告公司/办公室搬迁时，旧条里带这些词的（发票寄送地址、办公地址）也要送模型看一眼
_ORG_NEW = re.compile(r"(公司|单位|总部|办公室|办公地点|厂区|上班)")
_ORG_OLD = re.compile(r"(发票|寄到|地址|办公室|总部|公司|单位|收件|快递|办公)")
_MOVE = re.compile(r"(搬到|搬去|搬回|搬迁|迁到|迁去|迁回|换到|换去|换了|离职|辞职|离开)")
_STOP = {"用户", "正在", "希望", "要求", "关注", "大肥", "肥鱼", "不要", "我的", "可以",
         "什么", "怎么", "一个", "这个", "那个", "进行", "相关", "内容", "帮忙", "给我",
         "帮我", "一下", "就是", "还是", "已经", "现在", "目前", "时候", "之后", "以前"}


def _grams(s):
    t = _PUNCT.sub("", str(s or "").lower())
    if len(t) < 2:
        return {t} if t else set()
    return set(t[i:i + 2] for i in range(len(t) - 1))


def sim(a, b):
    """和 dfy_memory_api._mem_sim 同一口径：bigram 交集 / min(条数)。"""
    A, B = _grams(a), _grams(b)
    if not A or not B:
        return 0.0
    return len(A & B) / float(max(1, min(len(A), len(B))))


def _shared_count(a, b):
    """共享的实词二元组个数（去掉「用户/现在/要求」等虚词二元组）。"""
    return len((_grams(a) & _grams(b)) - _STOP)


def shared_grams(a, b, n=2):
    """共享实词二元组是否达到 n 个。"""
    return _shared_count(a, b) >= n


def is_change_cue(text):
    return bool(CHANGE_CUE.search(str(text or "")))


def _lite_contradiction(a, b):
    """否定词一边有一边没有 / 数字对不上：只是"可能矛盾"，交给模型或规则复核。"""
    na, nb = bool(_NEG.search(a)), bool(_NEG.search(b))
    if na != nb and sim(a, b) >= 0.45:
        return True
    numa, numb = set(_NUM.findall(a)), set(_NUM.findall(b))
    if numa and numb and numa != numb and sim(a, b) >= 0.55:
        return True
    return False


def _scope_ok(old, new):
    """作用域：相同可以比；一边是全局也可以比（全局旧事可能被工作区新事更新）；两个项目之间不比。"""
    so, sn = str(old.get("scope") or "global"), str(new.get("scope") or "global")
    return so == sn or so == "global" or sn == "global"


def active_items(items):
    return [it for it in (items or []) if isinstance(it, dict) and it.get("text") and not it.get("superseded_by")]


def _cos(a, b):
    try:
        na = sum(x * x for x in a) ** 0.5
        nb = sum(x * x for x in b) ** 0.5
        return (sum(x * y for x, y in zip(a, b)) / (na * nb)) if na and nb else 0.0
    except Exception:
        return 0.0


def _embed_vecs(texts, timeout=6):
    """embedding 调用单独拆出来便于自检打桩；失败返回 None（退回字面打分）。"""
    try:
        import dfy_models as _dm
        vs = _dm.embed(texts, timeout=timeout)
        return vs if vs and len(vs) == len(texts) else None
    except Exception:
        return None


def _org_move(new_text):
    """新条是不是在说“公司/单位/办公室搬家/离职”这类会波及办公地址、发票寄送的事。"""
    t = str(new_text or "")
    return bool(_ORG_NEW.search(t) and _MOVE.search(t))


def _with_scores(new_item, items, limit=CAND_MAX, cue=None):
    """挑候选并带上打分（sim/cnt/cos/org）；detect 用同一份分数做采信门。

    2026-12-22 真机 E2E 教训：Qwen3-4B 对「用户在公司搬到深圳总部…」的无关旧条会一律答“是”。
    所以这里先用「字面共享实词 / 字面相似 / embedding 余弦 / 办公地址主题」把候选收窄，
    模型只精判相关候选，答“是”后还要在 detect 里过一遍采信门。
    """
    if cue is None:
        cue = is_change_cue(new_item.get("text"))
    new_text = str(new_item.get("text") or "")
    nid = str(new_item.get("id") or "")
    pool = [it for it in active_items(items) if str(it.get("id") or "") != nid and _scope_ok(it, new_item)]
    if not pool:
        return [], {}, bool(cue)
    base = [(it, sim(new_text, str(it.get("text") or "")), _shared_count(str(it.get("text") or ""), new_text)) for it in pool]
    if cue:
        cos_map = {}
        vs = _embed_vecs([new_text] + [str(it.get("text") or "") for it in pool])
        if vs:
            qv = vs[0]
            for it, v in zip(pool, vs[1:]):
                cos_map[str(it.get("id") or "")] = _cos(qv, v)
        org = _org_move(new_text)
        scored = []
        for it, s, cnt in base:
            o = str(it.get("text") or "")
            c = cos_map.get(str(it.get("id") or ""))
            g1 = (cnt >= 1 or s >= SIM_GATE or (c is not None and c >= COS_GATE)
                  or (_lite_contradiction(new_text, o) and s >= 0.45))
            g2 = bool(org and _ORG_OLD.search(o))
            if g1 or g2:
                meta = {"sim": round(s, 3), "cnt": cnt, "cos": (round(c, 3) if c is not None else None), "org": g2}
                scored.append(((c if c is not None else s), s, it, meta))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        top = scored[:limit]
        return [x[2] for x in top], {str(x[2].get("id") or ""): x[3] for x in top}, True
    scored = sorted([(s, float(it.get("ts") or 0), it) for it, s, _ in base], key=lambda x: (x[0], x[1]), reverse=True)
    strong = [it for s, ts, it in scored if s >= SIM_STRONG][:8]
    contra = [it for s, ts, it in scored if s >= 0.45 and _lite_contradiction(new_text, str(it.get("text") or ""))]
    out, seen, metas = [], set(), {}
    for it in strong + contra:
        k = str(it.get("id") or "")
        if k and k not in seen:
            seen.add(k)
            out.append(it)
            o = str(it.get("text") or "")
            metas[k] = {"sim": round(sim(new_text, o), 3), "cnt": _shared_count(o, new_text), "cos": None, "org": False}
    top = out[:limit]
    return top, {str(it.get("id") or ""): metas.get(str(it.get("id") or "")) for it in top}, False


def candidates(new_item, items, limit=CAND_MAX, cue=None):
    """兼容入口：只要候选列表（打分用 _with_scores 内部拿）。"""
    return _with_scores(new_item, items, limit=limit, cue=cue)[0]


def build_pair_prompt(old_text, new_text):
    """4B 只回一个字：是 / 否。

    实测（2026-12-22 真机 E2E）：8 例 few-shot 版本会让 Qwen3-4B 对无关旧条一律答“是”
    （一次写入把 7 条无关记忆全标失效）；换成「1 个发票示例 + 强约束」并对候选做门控后，
    33 条真记忆 × 6 种新说法扫描 0 误报。模型只负责相关候选的精判，硬证据由规则补强。
    """
    return (
        "规则：只有两条讲同一件事或同一属性、新信息让旧说法不再成立才答 是；话题不同一律答 否。只答 是 或 否。\n"
        "例：旧：用户要求发票寄到广州办公室 新：用户公司搬到深圳总部了 → 是\n"
        "旧信息：" + str(old_text or "").strip() + "\n"
        "新信息：" + str(new_text or "").strip() + "\n"
        "问：新信息是否明确推翻了旧信息？答："
    )


def _parse_yes(s):
    """4B 的单字回答 → True(是)/False(否)/None(看不懂)。"""
    s = str(s or "").strip()
    if not s:
        return None
    if s[0] in "是Yy" or s.lower().startswith("yes") or s.startswith("对"):
        return True
    if s[0] in "否不Nn" or s.lower().startswith("no") or s.startswith("没"):
        return False
    return None


def _judge_llm(new_item, cands, chat_fn=None, timeout=None):
    """逐条问 4B「是/否」。返回 (ids, why)；模型不可用或回答看不懂返回 None（走规则兜底）。"""
    new_text = str(new_item.get("text") or "").strip()
    ids = []
    for it in cands:
        prompt = build_pair_prompt(str(it.get("text") or ""), new_text)
        try:
            if chat_fn is not None:
                out = chat_fn("memory", [{"role": "user", "content": prompt}],
                              max_tokens=4, temperature=0.0, timeout=timeout or LLM_TIMEOUT)
            else:
                import dfy_models as _dm
                out = _dm.chat("memory", [{"role": "user", "content": prompt}],
                               max_tokens=4, temperature=0.0, timeout=timeout or LLM_TIMEOUT)
        except Exception:
            return None
        if isinstance(out, dict):
            out = out.get("text") or out.get("content") or ""
        yn = _parse_yes(out)
        if yn is None:
            return None                  # 没按“是/否”回答：这次不信模型，交给规则兜底
        if yn:
            oid = str(it.get("id") or "")
            if oid:
                ids.append(oid)
    return ids, ("新信息更新了旧说法" if ids else "")


def _accept_yes(meta, cue):
    """模型答“是”后的采信门：必须有字面/余弦/办公主题证据，防止 4B 偶发乱答把无关条标失效。"""
    if not isinstance(meta, dict):
        return False
    if not cue:
        return meta.get("sim", 0) >= ACCEPT_SIM or meta.get("cnt", 0) >= ACCEPT_GRAMS
    return bool(meta.get("cnt", 0) >= ACCEPT_GRAMS
                or meta.get("sim", 0) >= ACCEPT_SIM
                or (meta.get("cos") is not None and meta.get("cos") >= COS_GATE)
                or meta.get("org"))


def _rule_yes(new_text, old_text, cue):
    """硬规则：变更信号 + 字面相近（共享实词≥3 或 相似≥0.5）/ 否定或数字矛盾。"""
    s = sim(new_text, old_text)
    if cue and (s >= RULE_SIM or _shared_count(new_text, old_text) >= RULE_GRAMS):
        return True, "变更信号+字面相近（规则兜底）"
    if _lite_contradiction(new_text, old_text) and s >= 0.55:
        return True, "否定/数字矛盾（规则兜底）"
    return False, ""


def _rule_fallback(new_text, cands, cue):
    """模型不可用/全被采信门挡掉时只认硬规则；返回 (ids, why)。"""
    out = []
    for it in cands:
        ok, _ = _rule_yes(new_text, str(it.get("text") or ""), cue)
        oid = str(it.get("id") or "")
        if ok and oid and oid not in out:
            out.append(oid)
    return out, ("变更信号+字面相近（规则兜底）" if out else "")


def detect(new_item, items, chat_fn=None, timeout=None, use_llm=True):
    """判定新条是否取代旧条。返回 {"ids": [...], "why": str, "via": "llm|rule|none"}。"""
    res = {"ids": [], "why": "", "via": "none"}
    if not isinstance(new_item, dict):
        return res
    new_text = str(new_item.get("text") or "").strip()
    if not new_text:
        return res
    cue0 = is_change_cue(new_text)
    cands, smap, cue = _with_scores(new_item, items, cue=cue0)
    if not cands:
        return res
    # 无变更信号、也没有任何相似旧条：不值得调模型
    if not cue:
        sims = [sim(new_text, str(it.get("text") or "")) for it in cands]
        if not sims or max(sims) < 0.45:
            return res
    llm_ids, why_llm = [], ""
    if use_llm:
        r = _judge_llm(new_item, cands, chat_fn=chat_fn, timeout=timeout)
        if r is not None:
            ids, why = r
            valid = {str(c.get("id") or "") for c in cands}
            llm_ids = [i for i in (ids or []) if i and i in valid and _accept_yes(smap.get(i), cue)]
            why_llm = why or "新信息更新了旧说法"
    # 规则补强：即使模型说“否”/乱说，硬证据（发票寄广州→搬到深圳、离职不再做液冷）也要认
    rule_ids, why_rule = [], ""
    for it in cands:
        oid = str(it.get("id") or "")
        if not oid or oid in llm_ids:
            continue
        ok, why = _rule_yes(new_text, str(it.get("text") or ""), cue)
        if ok:
            rule_ids.append(oid)
            why_rule = why
    ids = llm_ids + rule_ids
    if not ids:
        return res
    if llm_ids:
        return {"ids": ids, "why": why_llm, "via": "llm"}
    return {"ids": rule_ids, "why": why_rule, "via": "rule"}


def apply(mem, new_item, res, now_ms=None):
    """把判定结果落进 mem["items"]。返回被取代的旧条列表（已改 dict）。"""
    ids = [str(x) for x in ((res or {}).get("ids") or []) if x]
    if not ids or not isinstance(mem, dict) or not isinstance(new_item, dict):
        return []
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    why = str((res or {}).get("why") or "")[:80]
    nid = str(new_item.get("id") or "")
    hit = []
    for old in (mem.get("items") or []):
        if not isinstance(old, dict):
            continue
        if str(old.get("id") or "") in ids and not old.get("superseded_by") and str(old.get("id") or "") != nid:
            old["superseded_by"] = nid or "manual"
            old["superseded_at"] = now
            old["supersede_why"] = why
            hit.append(old)
    if hit:
        olds = new_item.get("supersedes")
        if not isinstance(olds, list):
            olds = []
        for old in hit:
            oid = str(old.get("id") or "")
            if oid and oid not in olds:
                olds.append(oid)
        new_item["supersedes"] = olds[:8]
    return hit