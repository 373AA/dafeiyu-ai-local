# -*- coding: utf-8 -*-
"""dfy_rolecard.py — 小说转酒馆角色卡（chara_card_v2）子智能体（大肥鱼 v2 技能 novel-rolecard 的执行体）

思路来自《小说一键生成10个角色卡：AI酒馆网页版技术拆解》：
  文本预处理 → 人物识别 → 重要度排序 → 人物小传 → 对话风格 → 角色卡 JSON。

本模块把整条流水线做成确定性代码（不再靠模型自己写代码）：
  1. load_novel()      TXT / EPUB / DOCX → 纯文本
  2. clean_text()      换行归一、去空行、去纯章节标题行
  3. plan_budget()     取当前模型的上下文上限，**单次请求总预算 = 上限 × 65%**；
                       扣掉提示词与输出预留后得到分块上限 chunk_tokens
  4. chunk_text()      按段落贪心切块（不切在段落中间），块间带重叠兜底指代
  5. 逐块 LLM 抽取候选人物（name / aliases / role / importance）
  6. 本地按姓名+别名归并 → 一次 LLM 聚合去重选 top N（默认 10）
  7. 从全文按别名命中收集每个角色的原文片段（按预算均匀取样）
  8. 逐角色 LLM 生成角色卡字段 → 包装成 chara_card_v2 JSON 落盘
  9. 默认调 dfy_charcard.import_path() 导入大肥鱼角色卡库（不自动启用）

不 import 大肥鱼AI.py，可独立 CLI 运行：
    python dfy_rolecard.py <小说路径> [--top 10] [--model deepseek-flash] [--no-import] [--out 目录]
    python dfy_rolecard.py --selftest
"""

from __future__ import annotations

import argparse
import html as _html
import io
import json
import math
import os
import re
import sys
import time
import zipfile
import xml.etree.ElementTree as ET

try:
    import dfy_paths as _paths
except Exception:  # 独立测试时可脱离
    _paths = None

# ---------------------------------------------------------------- 常量

RATIO = 0.65                     # 单次请求预算 = 模型上下文上限 × 65%
DEFAULT_TOP = 10                 # 默认角色数
MAX_TOP = 30
MAX_CANDIDATE_GROUPS = 40        # 送进聚合 prompt 的候选组上限
MAX_CHUNKS = 400                 # 防御：超大文本的分块上限
DEFAULT_DEADLINE = 540.0         # 秒；skill_run 工具超时 600s，留 60s 收尾
CARD_MAX_TOKENS = 4096           # 角色卡单次输出上限（计划预算时按它预留）
EXTRACT_MAX_TOKENS = 1500        # 候选人物抽取输出上限

_ENC_TRY = ("utf-8-sig", "utf-8", "gb18030", "utf-16", "big5")


# ---------------------------------------------------------------- 路径 / 日志

def _v2_root() -> str:
    """脚本若在 *_v2 部署目录里，优先用它自己的 data/cache，别被 dfy_paths 的默认值带去 v1。"""
    try:
        root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
        if os.path.basename(root).lower().endswith("_v2") and os.path.isdir(root):
            return root
    except Exception:
        pass
    return ""


def _data_dir() -> str:
    d = (os.environ.get("DFY_DATA_DIR") or "").strip()
    if d:
        return d
    r = _v2_root()
    if r:
        cand = os.path.join(r, "data")
        if os.path.isdir(cand):
            return cand
    if _paths is not None:
        try:
            return _paths.data_dir()
        except Exception:
            pass
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def _cache_dir() -> str:
    d = (os.environ.get("DFY_CACHE_DIR") or "").strip()
    if d:
        return d
    r = _v2_root()
    if r:
        cand = os.path.join(r, "cache")
        if os.path.isdir(cand):
            return cand
    if _paths is not None:
        try:
            return _paths.cache_dir()
        except Exception:
            pass
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")


def _log(line: str):
    """运行日志：只追加，写不进去也不影响干活。"""
    try:
        d = _cache_dir()
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "_rolecard_run.log")
        if os.path.exists(p) and os.path.getsize(p) > 512 * 1024:
            with open(p, encoding="utf-8", errors="replace") as f:
                tail = f.readlines()[-200:]
            with open(p, "w", encoding="utf-8") as f:
                f.writelines(tail)
        with open(p, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), str(line)[:500]))
    except Exception:
        pass


def _write_progress(rec: dict):
    """最近一次进度写 cache/_rolecard_progress.json，方便排查长时间任务卡在哪。"""
    try:
        d = _cache_dir()
        os.makedirs(d, exist_ok=True)
        tmp = os.path.join(d, "_rolecard_progress.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False)
        os.replace(tmp, os.path.join(d, "_rolecard_progress.json"))
    except Exception:
        pass


# ---------------------------------------------------------------- 设置 / 模型 / 上下文

def _settings() -> dict:
    """按主程序的读法取 settings.json（源码模式是 <src>/ds图片/settings.json）。"""
    cands = []
    envp = (os.environ.get("DFY_SETTINGS_FILE") or "").strip()
    if envp:
        cands.append(envp)
    if _paths is not None:
        try:
            cands.append(os.path.join(_paths.src_dir(), "ds图片", "settings.json"))
        except Exception:
            pass
        try:
            cands.append(_paths.settings_file())
        except Exception:
            pass
    cands.append(os.path.join(_data_dir(), "settings.json"))
    for p in cands:
        try:
            if p and os.path.exists(p):
                with open(p, encoding="utf-8-sig") as f:
                    raw = f.read().lstrip()
                d = json.JSONDecoder().raw_decode(raw)[0]
                if isinstance(d, dict):
                    return d
        except Exception:
            continue
    return {}


def resolve_model(model=None) -> str:
    """确定的模型 id。

    注意：cloud_models() 里列着的 id（含 scope=local 的 qwen4-*）一律原样保留，
    不能交给 normalize_model——云端模式下它会把所有本地名偷换成云端主模型。
    """
    raw = str(model or "").strip()
    try:
        import api_base
        all_ids = {str(m.get("id") or "") for m in api_base.cloud_models()}
        if raw and raw in all_ids:
            return raw
        mdl = raw or str(_settings().get("model") or "").strip()
        mdl = api_base.normalize_model(mdl) or mdl
        return mdl or "deepseek-flash"
    except Exception:
        return raw or "deepseek-flash"


def resolve_context(model=None) -> dict:
    """当前模型的上下文上限（tokens）与来源。"""
    s = _settings()
    mdl = resolve_model(model)
    ctx, src, max_out, scope = 0, "", 0, ""
    scope_note = ""
    try:
        import api_base
        for m in api_base.cloud_models():
            if str(m.get("id") or "") == mdl:
                scope = str(m.get("scope") or "")
                if m.get("context"):
                    ctx = int(m["context"])
                    src = "cloud_models.context"
                if m.get("max_tokens"):
                    max_out = int(m["max_tokens"])
                break
        c = api_base.config()
        if api_base.active_mode(c) == "local":
            try:
                lc = int(api_base.local_context(c, default=0) or 0)
                if lc > 0 and api_base.llamacpp_alive():
                    ctx, src = lc, "local_health.max_context"
            except Exception:
                pass
        elif scope == "local":
            scope_note = "cloud_mode_but_local_model"
        else:
            scope_note = ""
        if not ctx:
            h = api_base.model_hints(mdl)
            ctx = int(h.get("context") or 0)
            max_out = max_out or int(h.get("max_tokens") or 0)
            src = "model_hints"
    except Exception:
        pass
    if not ctx:
        try:
            smap = s.get("ctx_size_map") or {}
            if mdl in smap:
                ctx = int(smap[mdl])
                src = "settings.ctx_size_map"
        except Exception:
            pass
    if not ctx:
        try:
            ctx = int(s.get("ctx_size") or 0)
            src = "settings.ctx_size"
        except Exception:
            ctx = 0
    if not ctx:
        ctx, src = 8192, "fallback"
    # 本机 Ollama 老链路（ctx_size 滑块）也认一下
    try:
        import llm_params
        if src in ("fallback", "settings.ctx_size"):
            cur = int(llm_params.current_ctx() or 0)
            if cur > 0:
                ctx, src = cur, "llm_params.current_ctx"
    except Exception:
        pass
    return {"model": mdl, "context": int(ctx), "max_tokens": int(max_out or 8192),
            "source": src, "scope": scope, "scope_note": scope_note}


# ---------------------------------------------------------------- token 估算 / 预算 / 分块

def est_tokens(text: str) -> int:
    """保守估算：CJK/全角字符按 1 token/字，其余按 4 字符 1 token。"""
    if not text:
        return 0
    cjk = 0
    for ch in text:
        if ord(ch) >= 0x2E80:
            cjk += 1
    other = len(text) - cjk
    return int(math.ceil(cjk + other / 4.0))


# ---- 提示词（也用于预算估算）

_EXTRACT_SYS = (
    "你是小说人物分析助手。阅读给出的片段，找出里面有名字或固定称谓的重要人物。\n"
    "只输出严格 JSON 数组（不要任何解释、不要 Markdown 代码块），每项：\n"
    '{"name":"最常用的正式称呼","aliases":["其他称谓/昵称/外号/头衔"],"role":"一句话身份或定位","importance":1到5的整数}\n'
    "要求：\n"
    "1. 最多 12 个，按在本片段中的重要度从高到低排列。\n"
    "2. 同一人物只出现一次，别称一律放进 aliases；拿不准是不是同一人就别合并。\n"
    "3. 只收录实体人物，不要“众人”“那人”“他”这类泛称；片段里没有人物就输出 []。"
)

_AGG_SYS = (
    "你是资深文学编辑。下面是从一本书的各片段汇总出来的候选人物（已按出现频率粗排）。请：\n"
    "1. 合并同一人物的不同称谓和别名（只合并有把握是同一人的）。\n"
    "2. 选出最重要的至多 {top} 个角色，按重要程度从高到低排列。\n"
    "3. 给出规范姓名、别名列表、身份定位、重要度(1-10)、入选理由(20字内)。\n"
    "只输出严格 JSON 数组，每项："
    '{"name":"","aliases":[],"role":"","importance":9,"why":""}；不要解释、不要代码块。'
)

_CARD_SYS = (
    "你是资深角色卡作者，熟悉 SillyTavern 的 chara_card_v2 角色卡。"
    "请根据给定原著片段为一个角色写角色卡。只输出一个严格 JSON 对象（不要解释、不要 Markdown 代码块），字段：\n"
    "- name: 规范姓名（字符串）\n"
    "- description: 300-500 字人物设定：身份、身世、核心欲望、性格底色、行为习惯、与主要人物的关系、说话方式。"
    "尽量写“行为样本”而不是空泛形容词；必须有片段依据，不要编造原著没有的重大情节。\n"
    "- personality: 3-6 个短标签，用顿号分隔\n"
    "- scenario: 一段能自然开始对话的具体场景（30-80字）\n"
    "- first_mes: 角色视角开场白（40-150字，第一人称，语气同原著，可带动作神态）\n"
    "- mes_example: 2-3 组示例对话，每组以 <START> 开头，格式 {{user}}: ... / {{char}}: ...；"
    "体现该角色的说话指纹（句长、口头禅、语气词）\n"
    "- tags: 3-6 个字符串的数组（身份、性格、作品名）\n"
    "- creator_notes: 40 字内来源说明\n"
    "- post_history_instructions: 一句扮演约束（如“始终以XX的语气回答，不跳出角色、不自称AI”）"
)


def plan_budget(ctx: int, model_max_tokens: int = 8192, ratio: float | None = None) -> dict:
    """按模型上限 × 65% 算单次请求预算，再扣提示词与输出预留得到分块上限。"""
    r = float(ratio if ratio is not None else (os.environ.get("DFY_ROLECARD_RATIO") or RATIO))
    r = max(0.2, min(0.9, r))
    ctx = int(ctx or 8192)
    total = int(ctx * r)
    out_card = min(CARD_MAX_TOKENS, int(model_max_tokens or CARD_MAX_TOKENS))
    if total < 10000:
        out_card = max(768, min(out_card, int(total * 0.2)))
    prompt_tok = est_tokens(_EXTRACT_SYS) + est_tokens(_CARD_SYS) + 600
    out_reserve = out_card + 200
    chunk = total - prompt_tok - out_reserve
    if chunk < 512:
        chunk = max(256, total // 2)
    overlap = min(2000, max(64, int(chunk * 0.02)))
    return {
        "ctx": ctx, "ratio": r,
        "request_budget": total,
        "prompt_reserve": prompt_tok,
        "out_reserve": out_reserve,
        "card_max_tokens": out_card,
        "chunk_tokens": chunk,
        "overlap_tokens": overlap,
    }


def _tail_tokens(text: str, max_tok: int) -> str:
    """从 text 尾部（按段落/句子对齐）截取不超过 max_tok 的片段。"""
    if not text or max_tok <= 0:
        return ""
    if est_tokens(text) <= max_tok:
        return text
    # 自后向前累计整行（段落），最后一行不够再按字符取
    lines = [ln for ln in text.split("\n") if ln.strip()]
    pick = []
    used = 0
    for ln in reversed(lines):
        t = est_tokens(ln) + 1
        if used + t > max_tok:
            break
        pick.append(ln)
        used += t
    if pick:
        pick.reverse()
        return "\n".join(pick)
    # 单行就超：从尾部按字符粗切
    tail_chars = max(32, int(max_tok * 1.2))
    return text[-tail_chars:]


def _split_big_para(para: str, budget: int) -> list:
    """把超长单段按句末标点切开；单句仍超就按字符硬切。"""
    out = []
    cur = ""
    for part in re.split(r"(?<=[。！？!?…」”])", para):
        if not part:
            continue
        if est_tokens(cur + part) > budget and cur.strip():
            out.append(cur)
            cur = part
        else:
            cur += part
        # 单句就超预算：硬切
        if est_tokens(cur) > budget:
            n = max(128, int(budget * 1.0))
            while cur:
                out.append(cur[:n])
                cur = cur[n:]
    if cur.strip():
        out.append(cur)
    return out


def chunk_text(text: str, chunk_tokens: int, overlap_tokens: int = 0) -> list:
    """按段落贪心切块，块间保留 overlap_tokens 的重叠。"""
    if not text:
        return []
    chunk_tokens = max(256, int(chunk_tokens or 2000))
    overlap_tokens = max(0, min(int(overlap_tokens or 0), chunk_tokens // 4))
    inner = chunk_tokens - overlap_tokens
    paras = [p for p in text.split("\n") if p.strip()]
    raw: list[str] = []
    cur: list[str] = []
    cur_tok = 0
    for p in paras:
        ptok = est_tokens(p) + 1
        if ptok > inner:
            if cur:
                raw.append("\n".join(cur))
                cur, cur_tok = [], 0
            raw.extend(_split_big_para(p, inner))
            continue
        if cur and cur_tok + ptok > inner:
            raw.append("\n".join(cur))
            cur, cur_tok = [], 0
        cur.append(p)
        cur_tok += ptok
    if cur:
        raw.append("\n".join(cur))
    out = []
    for i, ch in enumerate(raw):
        if i == 0 or overlap_tokens <= 0:
            out.append(ch)
        else:
            ov = _tail_tokens(raw[i - 1], overlap_tokens)
            out.append((ov + "\n" + ch) if ov else ch)
    return out


# ---------------------------------------------------------------- 读小说 / 清洗

def _decode_bytes(raw: bytes) -> str:
    for enc in _ENC_TRY:
        try:
            s = raw.decode(enc)
            # 乱码太多就换下一种
            if s.count("\ufffd") <= max(2, len(s) // 2000):
                return s
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace")


def _strip_html(s: str) -> str:
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)</?(p|div|br|li|h[1-6]|tr)[^>]*>", "\n", s)
    s = re.sub(r"(?s)<[^>]+>", "", s)
    return _html.unescape(s)


def _read_epub(path: str) -> str:
    parts = []
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        order = []
        try:
            cont = z.read("META-INF/container.xml").decode("utf-8", "ignore")
            m = re.search(r'full-path="([^"]+)"', cont)
            opf_path = m.group(1) if m else ""
            opf_dir = os.path.dirname(opf_path)
            if opf_path and opf_path in names:
                opf = z.read(opf_path).decode("utf-8", "ignore")
                manifest = {}
                for mm in re.finditer(r"<item\b[^>]*>", opf):
                    tag = mm.group(0)
                    mid = re.search(r'id="([^"]+)"', tag)
                    href = re.search(r'href="([^"]+)"', tag)
                    if mid and href:
                        manifest[mid.group(1)] = href.group(1)
                for sm in re.finditer(r"<itemref\b[^>]*idref=\"([^\"]+)\"", opf):
                    href = manifest.get(sm.group(1))
                    if href:
                        fp = os.path.normpath(os.path.join(opf_dir, href)).replace("\\", "/")
                        if fp in names:
                            order.append(fp)
        except Exception:
            pass
        if not order:
            order = sorted(n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")))
        for n in order:
            try:
                parts.append(_strip_html(z.read(n).decode("utf-8", "ignore")))
            except Exception:
                continue
    return "\n".join(parts)


def _read_docx(path: str) -> str:
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml")
    root = ET.fromstring(xml)
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paras = []
    for p in root.iter(ns + "p"):
        buf = []
        for t in p.iter(ns + "t"):
            if t.text:
                buf.append(t.text)
        if buf:
            paras.append("".join(buf))
    return "\n".join(paras)


def load_novel(path: str) -> dict:
    """读 TXT / EPUB / DOCX 小说，返回 {text, book, ext, chars, raw_bytes}。"""
    path = os.path.abspath(str(path or ""))
    if not os.path.exists(path):
        raise ValueError("文件不存在：%s" % path)
    if os.path.isdir(path):
        raise ValueError("这是个目录，请给小说文件（TXT/EPUB/DOCX）：%s" % path)
    ext = os.path.splitext(path)[1].lower()
    if ext == ".epub":
        text = _read_epub(path)
    elif ext == ".docx":
        text = _read_docx(path)
    elif ext in (".txt", ".md", ".log", ""):
        with open(path, "rb") as f:
            text = _decode_bytes(f.read())
    else:
        raise ValueError("暂不支持 %s（支持 TXT / EPUB / DOCX）" % ext)
    if not text or not text.strip():
        raise ValueError("没读出正文（文件可能是空文件/扫描版）")
    book = os.path.splitext(os.path.basename(path))[0]
    book = re.sub(r"[（(【\[]?(全本|完结|精校|校对|全集|TXT|txt)[)）】\]]?$", "", book).strip() or book
    return {"text": text, "book": book, "ext": ext, "path": path, "chars": len(text)}


def clean_text(text: str) -> str:
    t = str(text or "")
    t = t.replace("\r\n", "\n").replace("\r", "\n").replace("\u3000", " ").replace("\ufeff", "")
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    out = []
    for ln in t.split("\n"):
        s = ln.strip()
        if not s:
            continue
        # 纯章节标题行（很短、以第X章/回/卷/节/集开头）当噪声丢掉
        if len(s) <= 24 and re.match(r"^第[0-9一二三四五六七八九十百千零两]+[章节回卷部集篇]", s):
            continue
        out.append(s)
    return "\n".join(out)


# ---------------------------------------------------------------- LLM 调用

def _chat(model: str, messages: list, max_tokens: int = 1500,
          temperature: float = 0.35, timeout: int = 180, think: bool | None = False) -> str:
    """按大肥鱼现有链路发一次非流式请求（本地 Basalt / 云端都走 api_base.chat_target）。"""
    import llm_params
    import api_base
    import dfy_llm
    body = llm_params.payload(model, messages, stream=False,
                              num_predict=int(max_tokens), temperature=temperature)
    if think is not None:
        body["think"] = think
    url = api_base.chat_target(model)[0]
    msg = dfy_llm.chat_once(url, body, timeout=int(timeout),
                            opener=getattr(dfy_llm, "LOCAL_OPENER", None))
    return str((msg or {}).get("content") or "")


def _parse_json(text: str, want_type):
    """从模型回复里抠 JSON（容忍代码块围栏、前后解释、轻微格式毛病）。"""
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    try:
        obj = json.loads(s)
        if isinstance(obj, want_type):
            return obj
    except Exception:
        pass
    # 去围栏
    s2 = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", s, flags=re.S).strip()
    try:
        obj = json.loads(s2)
        if isinstance(obj, want_type):
            return obj
    except Exception:
        pass
    # 找最外层括号
    opens, closes = ("[", "]") if want_type is list else ("{", "}")
    i = s2.find(opens)
    j = s2.rfind(closes)
    if i >= 0 and j > i:
        cand = s2[i:j + 1]
        for c in (cand, re.sub(r",\s*([\]}])", r"\1", cand)):
            try:
                obj = json.loads(c)
                if isinstance(obj, want_type):
                    return obj
            except Exception:
                continue
    return None


# ---------------------------------------------------------------- 阶段 1：候选人物

def _norm_name(s: str) -> str:
    s = str(s or "").strip()
    s = re.sub(r"^[《【\[（(\"'“”]+|[》】\]）)\"'“”]+$", "", s).strip()
    return s


def _extract_chunk(model: str, chunk: str, idx: int, total: int, max_out: int) -> list:
    msgs = [
        {"role": "system", "content": _EXTRACT_SYS},
        {"role": "user", "content": "【片段 %d/%d】\n%s" % (idx, total, chunk)},
    ]
    last_err = ""
    for attempt in (1, 2):
        try:
            raw = _chat(model, msgs, max_tokens=max_out, temperature=0.2, timeout=180)
            arr = _parse_json(raw, list)
            if arr is None:
                # 模型偶尔回 {"characters": [...]}
                o = _parse_json(raw, dict)
                if isinstance(o, dict):
                    for k in ("characters", "candidates", "people", "characters_list", "人物"):
                        if isinstance(o.get(k), list):
                            arr = o[k]
                            break
            if arr is None:
                last_err = "JSON 解析失败"
                msgs.append({"role": "assistant", "content": raw[:800]})
                msgs.append({"role": "user", "content": "请只输出 JSON 数组，不要任何其他文字。"})
                continue
            out = []
            for it in arr:
                if isinstance(it, str):
                    it = {"name": it}
                if not isinstance(it, dict):
                    continue
                nm = _norm_name(it.get("name") or it.get("姓名") or "")
                if not nm or len(nm) > 30:
                    continue
                al = it.get("aliases") or []
                if isinstance(al, str):
                    al = [x for x in re.split(r"[,，、/]", al) if x.strip()]
                aliases = [a for a in (_norm_name(x) for x in al) if a and a != nm][:8]
                try:
                    imp = int(float(it.get("importance") or it.get("重要度") or 3))
                except Exception:
                    imp = 3
                out.append({"name": nm, "aliases": aliases,
                            "role": str(it.get("role") or "")[:60],
                            "importance": max(1, min(5, imp))})
            return out
        except Exception as e:
            last_err = "%s: %s" % (type(e).__name__, e)
            time.sleep(1.0)
    raise RuntimeError("片段 %d 抽取失败：%s" % (idx, last_err))


# ---------------------------------------------------------------- 阶段 2：本地归并 + LLM 聚合

def merge_candidates(per_chunk: list) -> list:
    """把各块的候选按姓名/别名精确匹配做并查集式归并，按出现块数+重要度粗排。"""
    groups = []  # [{names:set(lower), name, aliases:set, role, chunks:set, imp_max, imp_sum}]

    def key(x):
        return _norm_name(x).lower()

    for ci, cands in enumerate(per_chunk):
        for c in cands:
            keys = {key(c["name"])} | {key(a) for a in c.get("aliases") or []}
            keys.discard("")
            hit = None
            for g in groups:
                if g["names"] & keys:
                    hit = g
                    break
            if hit is None:
                hit = {"names": set(), "name": c["name"], "aliases": set(),
                       "role": c.get("role") or "", "chunks": set(),
                       "imp_max": 0, "imp_sum": 0, "display": {}}
                groups.append(hit)
            hit["names"] |= keys
            hit["chunks"].add(ci)
            hit["imp_max"] = max(hit["imp_max"], int(c.get("importance") or 3))
            hit["imp_sum"] += int(c.get("importance") or 3)
            disp = c["name"]
            hit["display"][disp] = hit["display"].get(disp, 0) + 1
            for a in c.get("aliases") or []:
                hit["display"][a] = hit["display"].get(a, 0) + 1
            if not hit["role"] and c.get("role"):
                hit["role"] = c["role"]
    for g in groups:
        # 规范名 = 出现次数最多、且不是别名的那个（并列取较长）
        cand_list = [(cnt, nm) for nm, cnt in g["display"].items()]
        cand_list.sort(key=lambda x: (x[0], len(x[1])), reverse=True)
        g["name"] = cand_list[0][1] if cand_list else g["name"]
        g["aliases"] = sorted({nm for nm in g["display"] if nm != g["name"]},
                              key=lambda nm: -g["display"][nm])[:10]
        g["count"] = len(g["chunks"])
        g["score"] = g["count"] * 3 + g["imp_max"] * 2 + min(g["imp_sum"], 20) * 0.2
    groups.sort(key=lambda g: -g["score"])
    return groups


def aggregate_candidates(model: str, book: str, groups: list, top: int, max_out: int = 2000) -> list:
    """LLM 聚合去重选 top N；失败则退回本地排序结果。"""
    top_groups = groups[:MAX_CANDIDATE_GROUPS]
    slim = [{"name": g["name"], "aliases": g["aliases"], "chunks": g["count"],
             "role": g["role"], "importance": g["imp_max"]} for g in top_groups]
    user = ("书名：《%s》\n候选人物（JSON）：\n%s\n请选出最重要的至多 %d 个角色。"
            % (book, json.dumps(slim, ensure_ascii=False), top))
    msgs = [
        {"role": "system", "content": _AGG_SYS.replace("{top}", str(top))},
        {"role": "user", "content": user},
    ]
    picked = None
    try:
        raw = _chat(model, msgs, max_tokens=max_out, temperature=0.2, timeout=180)
        arr = _parse_json(raw, list)
        if arr is None:
            o = _parse_json(raw, dict)
            if isinstance(o, dict):
                for k in ("characters", "roles", "result", "characters_list"):
                    if isinstance(o.get(k), list):
                        arr = o[k]
                        break
        if isinstance(arr, list):
            picked = []
            seen = set()
            for it in arr:
                if not isinstance(it, dict):
                    continue
                nm = _norm_name(it.get("name") or "")
                if not nm or nm.lower() in seen:
                    continue
                seen.add(nm.lower())
                al = it.get("aliases") or []
                if isinstance(al, str):
                    al = [x for x in re.split(r"[,，、/]", al) if x.strip()]
                aliases = [a for a in (_norm_name(x) for x in al) if a and a != nm][:10]
                try:
                    imp = int(float(it.get("importance") or 5))
                except Exception:
                    imp = 5
                picked.append({"name": nm, "aliases": aliases,
                               "role": str(it.get("role") or "")[:60],
                               "importance": max(1, min(10, imp)),
                               "why": str(it.get("why") or "")[:40]})
                if len(picked) >= top:
                    break
    except Exception as e:
        _log("聚合调用失败，退回本地排序：%r" % (e,))
    if not picked:
        picked = [{"name": g["name"], "aliases": list(g["aliases"]),
                   "role": g["role"], "importance": min(10, g["imp_max"] * 2),
                   "why": "本地按出现块数排序"} for g in top_groups[:top]]
    # 把本地已知的别名/定位补回 LLM 结果（防漏）
    by_name = {g["name"].lower(): g for g in groups}
    by_any = {}
    for g in groups:
        for nm in [g["name"]] + list(g["aliases"]):
            by_any.setdefault(_norm_name(nm).lower(), g)
    for p in picked:
        g = by_name.get(p["name"].lower()) or by_any.get(p["name"].lower())
        if g:
            merged = [a for a in ([p["name"]] + p["aliases"] + [g["name"]] + list(g["aliases"])) if a]
            p["aliases"] = sorted({_norm_name(x) for x in merged if _norm_name(x)},
                                  key=lambda x: -g["display"].get(x, 0))[:12]
            p["aliases"] = [x for x in p["aliases"] if x != p["name"]]
            if not p.get("role") and g.get("role"):
                p["role"] = g["role"]
    picked = picked[:top]
    for i, p in enumerate(picked):
        p["rank"] = i + 1
    return picked


# ---------------------------------------------------------------- 阶段 3：收集原文片段

def collect_excerpts(paras: list, aliases: list, budget_tokens: int) -> dict:
    """按别名命中收集原文片段；总量超预算就按时间三段均匀取样、优先对话句。"""
    names = [_norm_name(a) for a in aliases if len(_norm_name(a)) >= 2]
    hits = []
    for i, p in enumerate(paras):
        cnt = sum(1 for a in names if a in p)
        if cnt:
            quote = ("“" in p or "「" in p or '"' in p or "：\"" in p or ":" in p)
            hits.append({"i": i, "text": p, "score": cnt * 2 + (2 if quote else 0), "tok": est_tokens(p)})
    if not hits:
        # 放宽：单个字的别名也试一下
        names2 = [_norm_name(a) for a in aliases if _norm_name(a)]
        for i, p in enumerate(paras):
            if any(a in p for a in names2):
                hits.append({"i": i, "text": p, "score": 1, "tok": est_tokens(p)})
    if not hits:
        return {"text": "", "hits": 0, "used": 0}
    total_tok = sum(h["tok"] for h in hits)
    if total_tok <= budget_tokens:
        return {"text": "\n".join(h["text"] for h in hits), "hits": len(hits), "used": total_tok}
    picked = []
    n = len(hits)
    used = 0
    for r in range(3):
        lo = n * r // 3
        hi = n * (r + 1) // 3
        seg = hits[lo:hi]
        seg_budget = budget_tokens // 3
        seg_used = 0
        for h in sorted(seg, key=lambda x: (-x["score"], x["i"])):
            if seg_used + h["tok"] > seg_budget or used + h["tok"] > budget_tokens:
                continue
            picked.append(h)
            seg_used += h["tok"]
            used += h["tok"]
        if used >= budget_tokens:
            break
    picked.sort(key=lambda x: x["i"])
    return {"text": "\n".join(h["text"] for h in picked), "hits": len(hits), "used": used}


# ---------------------------------------------------------------- 阶段 4：角色卡

def _s(v, limit=0):
    if v is None:
        return ""
    s = str(v).strip()
    if limit and len(s) > limit:
        s = s[:limit]
    return s


def _as_list(v, limit=0):
    if isinstance(v, list):
        out = [str(x).strip() for x in v if str(x).strip()]
    elif isinstance(v, str) and v.strip():
        out = [x.strip() for x in re.split(r"[,，、\n]", v) if x.strip()]
    else:
        out = []
    return out[:limit] if limit else out


def build_card_v2(obj: dict, char: dict, book: str) -> dict:
    """把模型产出的字段组装成 SillyTavern chara_card_v2 结构。"""
    obj = obj if isinstance(obj, dict) else {}
    name = _s(obj.get("name")) or char.get("name") or "未命名角色"
    desc = _s(obj.get("description") or obj.get("desc"))
    pers = _s(obj.get("personality"))
    scen = _s(obj.get("scenario"))
    first = _s(obj.get("first_mes") or obj.get("first_messages"))
    mes = _s(obj.get("mes_example") or obj.get("examples"))
    tags = _as_list(obj.get("tags"), 8)
    if book and book not in tags:
        tags.append(book)
    notes = _s(obj.get("creator_notes")) or ("由大肥鱼 novel-rolecard 从《%s》自动提炼" % book)
    post = _s(obj.get("post_history_instructions")) or (
        "始终以%s的身份和语气回答，不跳出角色、不自称AI，不编造与设定冲突的经历。" % name)
    data = {
        "name": name,
        "description": desc,
        "personality": pers,
        "scenario": scen,
        "first_mes": first,
        "mes_example": mes,
        "creator_notes": notes,
        "system_prompt": _s(obj.get("system_prompt")),
        "post_history_instructions": post,
        "alternate_greetings": _as_list(obj.get("alternate_greetings")),
        "tags": tags,
        "creator": "大肥鱼 AI · novel-rolecard",
        "character_version": "1.0",
        "extensions": {},
        "character_book": {"name": "", "entries": []},
    }
    return {"spec": "chara_card_v2", "spec_version": "2.0", "data": data}


def _gen_card(model: str, char: dict, excerpts: str, book: str,
              max_tokens: int, think=None) -> dict:
    al = "、".join(char.get("aliases") or []) or "无"
    user = ("角色：%s\n别名：%s\n身份定位：%s\n作品：《%s》\n\n原著相关片段：\n%s\n\n请输出该角色的 JSON 角色卡。"
            % (char["name"], al, char.get("role") or "未标注", book, excerpts or "（无片段，请仅按身份定位谨慎生成，不要编造情节）"))
    msgs = [
        {"role": "system", "content": _CARD_SYS},
        {"role": "user", "content": user},
    ]
    last_err = ""
    for attempt in (1, 2):
        try:
            raw = _chat(model, msgs, max_tokens=max_tokens, temperature=0.5, timeout=240, think=think)
            obj = _parse_json(raw, dict)
            if obj is None:
                last_err = "JSON 解析失败"
                msgs.append({"role": "assistant", "content": raw[:1200]})
                msgs.append({"role": "user", "content": "请只输出严格 JSON 对象（不要解释、不要代码块）。"})
                continue
            return build_card_v2(obj, char, book)
        except Exception as e:
            last_err = "%s: %s" % (type(e).__name__, e)
            time.sleep(1.0)
    raise RuntimeError("角色 %s 生成失败：%s" % (char.get("name"), last_err))


# ---------------------------------------------------------------- 主流程

def _safe_fn(s: str, n=40) -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(s or "")).strip(" ._") or "card"
    return s[:n]


def run(novel_path: str, top: int = DEFAULT_TOP, model: str | None = None,
        do_import: bool = True, out_root: str | None = None,
        deadline_s: float | None = None, think_cards=None) -> dict:
    """整条流水线：小说 → chara_card_v2 角色卡（落盘 + 可选导入角色卡库）。"""
    t_start = time.time()
    if deadline_s is None:
        try:
            deadline_s = float(os.environ.get("DFY_ROLECARD_DEADLINE") or DEFAULT_DEADLINE)
        except Exception:
            deadline_s = DEFAULT_DEADLINE
    deadline = t_start + float(deadline_s)
    top = max(1, min(MAX_TOP, int(top or DEFAULT_TOP)))

    def over() -> bool:
        return time.time() >= deadline

    nv = load_novel(novel_path)
    book = nv["book"]
    text = clean_text(nv["text"])
    paras = [p for p in text.split("\n") if p.strip()]

    mi = resolve_context(model)
    mdl = mi["model"]
    if mi.get("scope_note") == "cloud_mode_but_local_model":
        raise RuntimeError(
            "当前主模型模式是「云端」，而 %s 是本机模型（Basalt）；请在 设置→模型 切到本地模式"
            "（并确认 8090 已起）再跑，或改用 deepseek-flash / deepseek-v4-pro。" % mdl)
    budget = plan_budget(mi["context"], mi["max_tokens"])
    chunks = chunk_text(text, budget["chunk_tokens"], budget["overlap_tokens"])
    if len(chunks) > MAX_CHUNKS:
        chunks = chunks[:MAX_CHUNKS]
    _log("开始《%s》 %d字 模型=%s ctx=%d 65%%预算=%d 分块上限=%d 共%d块"
         % (book, len(text), mdl, budget["ctx"], budget["request_budget"],
            budget["chunk_tokens"], len(chunks)))
    _write_progress({"stage": "chunked", "book": book, "model": mdl, "chunks": len(chunks),
                     "ctx": budget["ctx"], "chunk_tokens": budget["chunk_tokens"], "t": time.strftime("%H:%M:%S")})

    errors = []
    # ---- 阶段 1：逐块抽取
    per_chunk = []
    extract_out = min(EXTRACT_MAX_TOKENS, max(600, int(budget["card_max_tokens"] * 0.5)))
    for i, ch in enumerate(chunks):
        if over():
            raise RuntimeError("超时（%.0fs）：在候选人物抽取阶段被中止（已完成 %d/%d 块）"
                               % (deadline_s, i, len(chunks)))
        _write_progress({"stage": "extract", "book": book, "model": mdl, "i": i + 1,
                         "total": len(chunks), "t": time.strftime("%H:%M:%S")})
        try:
            cands = _extract_chunk(mdl, ch, i + 1, len(chunks), extract_out)
        except Exception as e:
            errors.append(str(e))
            _log("块 %d/%d 抽取失败：%s" % (i + 1, len(chunks), e))
            cands = []
        per_chunk.append(cands)
        _log("块 %d/%d 候选 %d 人" % (i + 1, len(chunks), len(cands)))

    # ---- 阶段 2：归并 + 选 top N
    groups = merge_candidates(per_chunk)
    if not groups:
        raise RuntimeError("整本书没有抽出任何候选人物（模型输出解析失败，或文本里确实没有人名）")
    if over():
        raise RuntimeError("超时（%.0fs）：在角色聚合阶段被中止" % deadline_s)
    _write_progress({"stage": "aggregate", "book": book, "model": mdl,
                     "groups": len(groups), "t": time.strftime("%H:%M:%S")})
    agg_out = min(2400, max(800, budget["card_max_tokens"]))
    picked = aggregate_candidates(mdl, book, groups, top, max_out=agg_out)
    _log("选出 %d 个角色：%s" % (len(picked), "、".join(p["name"] for p in picked)))

    # ---- 输出目录
    if not out_root:
        out_root = os.path.join(_data_dir(), "rolecards")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_dir = os.path.join(out_root, "%s_%s" % (_safe_fn(book, 30), stamp))
    cards_dir = os.path.join(out_dir, "cards")
    os.makedirs(cards_dir, exist_ok=True)

    # ---- 阶段 3+4：逐角色收集片段 → 生成角色卡
    excerpt_budget = max(1000, budget["chunk_tokens"])
    card_out = int(budget["card_max_tokens"])
    cards = []
    # 角色卡生成默认关思考（更快、保证 9 分钟预算内跑完）；DFY_ROLECARD_THINK=1 可打开
    think_cards = str(os.environ.get("DFY_ROLECARD_THINK") or "").strip().lower() in ("1", "true", "on")

    for idx, ch in enumerate(picked):
        if over():
            errors.append("超时提前收尾：已完成 %d/%d 张角色卡" % (len(cards), len(picked)))
            _log(errors[-1])
            break
        _write_progress({"stage": "cards", "book": book, "model": mdl, "i": idx + 1,
                         "total": len(picked), "name": ch["name"], "t": time.strftime("%H:%M:%S")})
        try:
            al = [ch["name"]] + list(ch.get("aliases") or [])
            ex = collect_excerpts(paras, al, excerpt_budget)
            card = _gen_card(mdl, ch, ex.get("text") or "", book, card_out, think=think_cards)
            fp = os.path.join(cards_dir, "%02d_%s.chara_card_v2.json" % (idx + 1, _safe_fn(ch["name"])))
            with open(fp, "w", encoding="utf-8") as f:
                json.dump(card, f, ensure_ascii=False, indent=2)
            rec = {"rank": idx + 1, "name": card["data"]["name"], "aliases": ch.get("aliases") or [],
                   "importance": ch.get("importance"), "why": ch.get("why") or "",
                   "excerpt_hits": ex.get("hits"), "excerpt_tokens": ex.get("used"),
                   "file": fp, "imported": False, "card_id": ""}
            if do_import:
                try:
                    import dfy_charcard
                    r = dfy_charcard.import_path(fp)
                    if r.get("ok"):
                        rec["imported"] = True
                        rec["card_id"] = r.get("id") or ""
                    else:
                        rec["import_error"] = r.get("error") or ""
                except Exception as e:
                    rec["import_error"] = "%s: %s" % (type(e).__name__, e)
            cards.append(rec)
            _log("角色 %d/%d %s 完成（片段 %d 条 / %d tokens，导入=%s）"
                 % (idx + 1, len(picked), rec["name"], ex.get("hits") or 0, ex.get("used") or 0, rec["imported"]))
        except Exception as e:
            errors.append("角色 %s 失败：%s" % (ch["name"], e))
            _log(errors[-1])

    # ---- 摘要落盘
    elapsed = round(time.time() - t_start, 1)
    summary = {
        "ok": bool(cards),
        "book": book, "source": nv["path"], "chars": len(text), "paragraphs": len(paras),
        "model": mdl, "ctx": budget["ctx"], "ratio": budget["ratio"],
        "request_budget": budget["request_budget"],
        "chunk_tokens": budget["chunk_tokens"], "overlap_tokens": budget["overlap_tokens"],
        "chunks": len(chunks), "out_dir": out_dir, "cards_dir": cards_dir,
        "selected": picked, "cards": cards, "errors": errors,
        "imported": sum(1 for c in cards if c.get("imported")),
        "elapsed_s": elapsed, "time": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        with open(os.path.join(out_dir, "00_摘要.json"), "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    _write_progress({"stage": "done", "book": book, "cards": len(cards), "elapsed_s": elapsed})
    _log("结束《%s》 %d 张卡，%ss，%d 个错误" % (book, len(cards), elapsed, len(errors)))
    return summary


# ---------------------------------------------------------------- 技能入口（task 文本解析）

_PATH_RE = re.compile(r"""([A-Za-z]:[\\/](?:[^\n\r"'<>|?*，。；;！!？?\u4e00-\u9fff]|[\u4e00-\u9fff](?![，。；;！!？?\n\r"'<>|?*]))+?\.(?:txt|epub|docx))""", re.I)
_PATH_RE_SIMPLE = re.compile(r"([A-Za-z]:[\\/][^\n\r\"']+?\.(?:txt|epub|docx))", re.I)


def _find_novel_in_task(task: str) -> str:
    t = str(task or "")
    for rx in (_PATH_RE, _PATH_RE_SIMPLE):
        m = rx.search(t)
        if m:
            p = m.group(1).strip().strip('）)】]》>')
            if os.path.exists(p):
                return p
    # 相对路径 / 文件名：在资料库、.dfy-tmp、桌面、下载里找
    low = t.lower()
    roots = [os.path.join(_data_dir(), "library"), os.path.join(_data_dir(), ".dfy-tmp")]
    try:
        up = os.path.expanduser("~")
        roots += [os.path.join(up, "Desktop"), os.path.join(up, "Downloads"), os.path.join(up, "Documents")]
    except Exception:
        pass
    hits = []
    for r in roots:
        if not os.path.isdir(r):
            continue
        for dp, dn, fns in os.walk(r):
            if dp.count(os.sep) - r.count(os.sep) > 3:
                dn[:] = []
                continue
            for fn in fns:
                ext = os.path.splitext(fn)[1].lower()
                if ext not in (".txt", ".epub", ".docx"):
                    continue
                if fn.lower() in low or os.path.splitext(fn)[0].lower() in low:
                    hits.append(os.path.join(dp, fn))
    if hits:
        # 同名优先资料库；取第一个
        return hits[0]
    # 任务里只给了 library 相对路径
    m = re.search(r"""((?:[\u4e00-\u9fff\w\-（）()]+[\\/])*[\u4e00-\u9fff\w\-（）() ]+\.(?:txt|epub|docx))""", t, re.I)
    if m:
        rel = m.group(1).strip()
        for r in roots:
            p = os.path.join(r, rel.replace("/", os.sep))
            if os.path.exists(p):
                return p
    return ""


def parse_task(task: str) -> dict:
    t = str(task or "")
    path = _find_novel_in_task(t)
    top = DEFAULT_TOP
    mt = None
    for rx in (r"(?:top|数量|角色数)\s*[=：:]?\s*(\d{1,2})",
               r"(?:做成|生成|做|要|选|抽出|抽取|前)\s*(\d{1,2})\s*(?:张|个|名|位)\s*(?:角色卡|人物卡|卡|角色|人物)?",
               r"(\d{1,2})\s*(?:张|个|名|位)\s*(?:角色卡|人物卡|卡|角色|人物)"):
        mt = re.search(rx, t, re.I)
        if mt:
            n = int(mt.group(1))
            if 1 <= n <= MAX_TOP:
                top = n
                break
    mm = re.search(r"(?:模型|model)\s*[=：:]\s*([A-Za-z0-9._\-]+)", t, re.I)
    model = mm.group(1) if mm else None
    no_import = bool(re.search(r"不导入|不要导入|别导入|仅生成|只生成", t))
    return {"path": path, "top": top, "model": model, "do_import": not no_import}


def format_summary(r: dict) -> str:
    """给 skill_run 的摘要（前 5 行内说清关键信息，因为网关只保留前 5 行 / 800 字）。"""
    lines = []
    status = "完成" if r.get("ok") else "失败"
    pct = int(round(float(r.get("ratio") or RATIO) * 100))
    lines.append("%s：《%s》→ %d 张角色卡（模型 %s · 上限 %d · %d%%预算 %d tokens/次 · 分 %d 块 · 耗时 %ss）"
                 % (status, r.get("book"), len(r.get("cards") or []), r.get("model"),
                    r.get("ctx") or 0, pct, r.get("request_budget") or 0, r.get("chunks") or 0, r.get("elapsed_s")))
    lines.append("产物目录：%s" % r.get("out_dir"))
    cards = r.get("cards") or []
    if cards:
        n_imp = r.get("imported") or 0
        names = "、".join(c["name"] for c in cards)
        if n_imp:
            lines.append("已导入角色卡库 %d 张（未启用，需到 设置→人格卡→酒馆角色卡 启用）：%s" % (n_imp, names))
        else:
            lines.append("仅落盘未导入（要启用需导入角色卡库）：%s" % names)
        lines.append("清单：" + "；".join("%d.%s" % (c["rank"], c["name"]) for c in cards))
    else:
        lines.append("没有生成任何角色卡。")
    errs = r.get("errors") or []
    if errs:
        lines.append("错误/提醒（%d）：%s" % (len(errs), " | ".join(errs)[:300]))
    return "\n".join(lines)


def skill_task(task_text: str) -> str:
    """skill_gateway 的 handler 入口：解析任务文本 → 跑流水线 → 返回摘要文本。"""
    args = parse_task(task_text)
    if not args["path"]:
        cands = []
        try:
            lib = os.path.join(_data_dir(), "library")
            for dp, dn, fns in os.walk(lib):
                if dp.count(os.sep) - lib.count(os.sep) > 3:
                    dn[:] = []
                    continue
                for fn in fns:
                    if os.path.splitext(fn)[1].lower() in (".txt", ".epub", ".docx"):
                        cands.append(os.path.join(dp, fn))
        except Exception:
            pass
        tip = ("没在任务里找到小说文件路径。请在 skill_run 的 task 里写明小说的绝对路径"
               "（TXT/EPUB/DOCX），例如：把 G:\\小说\\某某.txt 做成 10 张角色卡。")
        if cands:
            tip += " 资料库里可用的小说类文件：" + "；".join(cands[:8])
        return tip
    try:
        r = run(args["path"], top=args["top"], model=args["model"], do_import=args["do_import"])
        return format_summary(r)
    except Exception as e:
        _log("skill_task 失败：%r" % (e,))
        return "角色卡生成失败：%s: %s" % (type(e).__name__, e)


# ---------------------------------------------------------------- 自检

def _selftest() -> int:
    print("== dfy_rolecard selftest ==")
    # 1) token 估算
    assert est_tokens("你好世界") == 4, est_tokens("你好世界")
    assert est_tokens("hello") == 2
    # 2) 预算：65% 口径
    b = plan_budget(131072, 8192)
    print("ctx=131072 →", {k: b[k] for k in ("ratio", "request_budget", "chunk_tokens", "overlap_tokens")})
    assert b["request_budget"] == int(131072 * 0.65)
    assert b["chunk_tokens"] + b["prompt_reserve"] + b["out_reserve"] <= b["request_budget"]
    b2 = plan_budget(32768, 8192)
    print("ctx=32768  →", {k: b2[k] for k in ("ratio", "request_budget", "chunk_tokens", "overlap_tokens")})
    assert b2["chunk_tokens"] > 1000
    # 3) 分块：不超上限、带重叠、覆盖全文
    para = "这是一段测试小说正文，角色甲对角色乙说：“今天天气不错，我们去城外的山上看日落吧。”"
    text = "\n".join("%d. %s" % (i, para) for i in range(1, 501))
    chunks = chunk_text(text, b2["chunk_tokens"], b2["overlap_tokens"])
    mx = max(est_tokens(c) for c in chunks)
    print("分块：%d 块，最大 %d tokens（上限 %d）" % (len(chunks), mx, b2["chunk_tokens"]))
    assert len(chunks) > 1 and mx <= b2["chunk_tokens"], (len(chunks), mx)
    assert "1. 这是一段" in chunks[0]
    # 块间重叠
    tail_line = [ln for ln in chunks[0].split("\n") if ln.strip()][-1]
    assert tail_line in chunks[1], "块间没有重叠"
    joined = "\n".join(chunks)
    assert "500. 这是一段" in joined
    # 4) 超长单段
    big = "。".join(["很长的一句话%03d" % i for i in range(3000)])
    cs = chunk_text(big, 500, 50)
    assert all(est_tokens(c) <= 500 for c in cs), max(est_tokens(c) for c in cs)
    # 5) 清洗
    cleaned = clean_text("第一章 出发\r\n\r\n　　“你好。”他说。\r\n\r\n\r\n第二段。")
    assert "第一章 出发" not in cleaned and "“你好。”他说。" in cleaned
    # 6) JSON 抠取
    assert _parse_json('```json\n[{"name":"甲"}]\n```', list) == [{"name": "甲"}]
    assert _parse_json('好的：[{"a":1},]', list) == [{"a": 1}]
    assert _parse_json('{"name":"乙",}', dict) == {"name": "乙"}
    # 7) 归并
    g = merge_candidates([[{"name": "林宁", "aliases": ["阿宁"], "role": "侦探", "importance": 5}],
                          [{"name": "阿宁", "aliases": ["林宁"], "role": "", "importance": 4},
                           {"name": "委托人", "aliases": [], "role": "求助者", "importance": 2}]])
    print("归并：", [(x["name"], x["aliases"], x["count"]) for x in g])
    assert g[0]["name"] in ("林宁", "阿宁") and g[0]["count"] == 2 and len(g) == 2
    # 8) 角色卡壳
    card = build_card_v2({"name": "林宁", "description": "d", "tags": ["侦探"]}, {"name": "林宁", "aliases": ["阿宁"]}, "测试书")
    assert card["spec"] == "chara_card_v2" and card["data"]["name"] == "林宁"
    assert "测试书" in card["data"]["tags"]
    # 9) 摘要格式
    txt = format_summary({"ok": True, "book": "测试", "model": "m", "ctx": 100, "request_budget": 65,
                          "chunks": 2, "elapsed_s": 1.0, "out_dir": "x",
                          "cards": [{"rank": 1, "name": "林宁", "imported": True}], "imported": 1})
    assert "测试" in txt and "林宁" in txt
    print(txt)
    print("== selftest passed ==")
    return 0


def _result_path() -> str:
    return (os.environ.get("DFY_ROLECARD_RESULT_FILE")
            or os.path.join(_cache_dir(), "_rolecard_result.txt"))


def _write_result(txt: str) -> None:
    try:
        with open(_result_path(), "w", encoding="utf-8") as f:
            f.write(txt or "")
    except Exception:
        pass


def _detach(args_text: str, out: str, top: int, model: str, no_import: bool,
            out_dir: str) -> int:
    """后台独立进程运行（给工作模式用）：立即返回，进度/结果写缓存文件。"""
    import subprocess
    import sys as _sys
    log_p = os.path.join(_cache_dir(), "_rolecard_run.log")
    res_p = _result_path()
    prog_p = os.path.join(_cache_dir(), "_rolecard_progress.json")
    for p in (res_p, prog_p):
        try:
            os.remove(p)
        except Exception:
            pass
    cmd = [_sys.executable, os.path.abspath(__file__), "--top", str(top)]
    if model:
        cmd += ["--model", model]
    if no_import:
        cmd.append("--no-import")
    if out_dir:
        cmd += ["--out", out_dir]
    cmd += ["--task", args_text]
    env = dict(os.environ)
    env["DFY_ROLECARD_RESULT_FILE"] = res_p
    env.setdefault("PYTHONIOENCODING", "utf-8")
    creation = 0
    if os.name == "nt":
        creation = (getattr(subprocess, "DETACHED_PROCESS", 0)
                    | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    try:
        lf = open(log_p, "ab")
    except Exception:
        lf = subprocess.DEVNULL
    p = subprocess.Popen(cmd, stdout=lf, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, creationflags=creation,
                         close_fds=True, env=env)
    print(json.dumps({"ok": True, "detached": True, "pid": p.pid,
                      "progress": prog_p, "result": res_p, "log": log_p},
                     ensure_ascii=False))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="小说转酒馆角色卡（chara_card_v2）子智能体")
    ap.add_argument("novel", nargs="?", help="小说文件路径（TXT/EPUB/DOCX）")
    ap.add_argument("--top", type=int, default=DEFAULT_TOP, help="生成角色卡数量（默认 10）")
    ap.add_argument("--model", default="", help="指定模型（默认跟随大肥鱼当前模型）")
    ap.add_argument("--no-import", action="store_true", help="只落盘，不导入角色卡库")
    ap.add_argument("--out", default="", help="输出根目录（默认 data/rolecards）")
    ap.add_argument("--deadline", type=float, default=0, help="总超时秒数（默认 540）")
    ap.add_argument("--task", default="", help="直接给一段任务文本，走 skill_task 解析")
    ap.add_argument("--context", action="store_true", help="只打印当前模型/上下文/预算")
    ap.add_argument("--selftest", action="store_true", help="离线自检")
    ap.add_argument("--detach", action="store_true", help="后台独立进程运行，立即返回 PID/进度/结果文件路径")
    a = ap.parse_args(argv)
    if a.selftest:
        return _selftest()
    if a.context:
        mi = resolve_context(a.model or None)
        b = plan_budget(mi["context"], mi["max_tokens"])
        print(json.dumps({"model": mi, "budget": b}, ensure_ascii=False, indent=2))
        return 0
    if a.detach:
        task_txt = a.task or (("%s 做成 %d 张角色卡" % (a.novel, a.top)) if a.novel else "")
        if not task_txt:
            print("--detach 需要 --task 或小说路径")
            return 2
        return _detach(task_txt, a.out or "", a.top, a.model or "", a.no_import, a.out or "")
    if a.task:
        out = skill_task(a.task)
        print(out)
        _write_result(out)
        return 0
    if not a.novel:
        ap.print_help()
        return 2
    r = run(a.novel, top=a.top, model=a.model or None,
            do_import=not a.no_import, out_root=a.out or None,
            deadline_s=a.deadline or None)
    out = format_summary(r)
    print(out)
    _write_result(out)
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())