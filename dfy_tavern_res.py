# -*- coding: utf-8 -*-
"""大肥鱼 · 酒馆（SillyTavern）资源导航（tavern-res）确定性执行体

外置功能：数据在 data\\tavern_resources.json，本模块只做检索与排版，不调任何模型。
挂载方式：大肥鱼AI.py 的 _inject_skill_runner() 里
    gw.set_handler("tavern-res", _tavern_res_skill_handler)
主对话调用：skill_run(id="tavern-res", task="找预设网站") / task="Chub" / task="全部"
返回 ≤5 行、每行「名称 URL —— 说明」，贴合 skill_run 的 800 字摘要上限。

命令行自检：
    python dfy_tavern_res.py --selftest
    python dfy_tavern_res.py --list
    python dfy_tavern_res.py "帮我找酒馆预设网站"
"""

from __future__ import print_function

import io
import json
import os
import re

DATA_VERSION = 1
MAX_LINES = 5  # skill_run 的 _run_result 只留前 5 个非空行

CAT_HINTS = {
    "charcard": ["角色卡", "人物卡", "卡站", "卡库", "chara", "card", "png卡"],
    "community": ["社区", "discord", "群", "论坛", "类脑", "旅程", "reddit", "讨论区"],
    "preset": ["预设", "破限", "preset", "提示词预设", "文风"],
    "extension": ["扩展", "插件", "工具", "酒馆助手", "记忆增强", "脚本", "模板", "必装"],
    "docs": ["文档", "教程", "怎么用", "怎么导入", "入门", "指南", "百科", "说明"],
}
OVERVIEW_RE = re.compile(r"全部|所有|列表|目录|清单|一览|导航|大全|有哪些|资源|网站|站点|list", re.I)
EXPLICIT_CAT_RE = re.compile(r"(?:分类|类别|cat)\s*[=:：]\s*([A-Za-z]+)")

_cache = {"path": "", "mtime": 0.0, "data": None}


def _default_data_path():
    p = os.environ.get("DFY_TAVERN_RES")
    if p:
        return p
    cands = []
    d = os.environ.get("DFY_DATA_DIR")
    if d:
        cands.append(os.path.join(d, "tavern_resources.json"))
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        cands.append(os.path.normpath(os.path.join(here, "..", "..", "data", "tavern_resources.json")))
    except Exception:
        pass
    cands.append(r"G:\dafeiyu_v2\data\tavern_resources.json")
    for c in cands:
        if os.path.isfile(c):
            return c
    return cands[0]


def load(force=False):
    """读站点表；按 mtime 缓存，改 JSON 不用重启。读不到返回空壳不抛异常。"""
    path = _default_data_path()
    try:
        mt = os.path.getmtime(path)
    except Exception:
        mt = 0.0
    if (not force and _cache["data"] is not None
            and _cache["path"] == path and _cache["mtime"] == mt):
        return _cache["data"]
    data = {"categories": {}, "sites": [], "notes": []}
    try:
        with io.open(path, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            data = raw
    except Exception:
        pass
    data.setdefault("categories", {})
    data.setdefault("sites", [])
    data.setdefault("notes", [])
    _cache.update({"path": path, "mtime": mt, "data": data})
    return data


def _cat_name(data, cat):
    c = (data.get("categories") or {}).get(cat) or {}
    return c.get("name") or cat


def _norm(s):
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def _site_named(site, q):
    """站名/别名是否出现在查询里。"""
    if not q:
        return False
    keys = [site.get("name", "")] + list(site.get("aliases") or [])
    for k in keys:
        k = _norm(k)
        if not k:
            continue
        if k in q:
            return True
    return False


def _find_named(data, text):
    q = _norm(text)
    hits = [s for s in data.get("sites") or [] if _site_named(s, q)]
    # 长别名优先（避免 "risu" 抢在更具体的别名前），再按 rank
    hits.sort(key=lambda s: (-max(len(_norm(a)) for a in ([s.get("name", "")] + list(s.get("aliases") or [])) if _norm(a) in q), s.get("rank", 99)))
    return hits


def _explicit_cat(text):
    m = EXPLICIT_CAT_RE.search(str(text or ""))
    if not m:
        return None
    c = m.group(1).strip().lower()
    return c if c in CAT_HINTS else None


def infer_cat(text):
    """从自然语言里猜类别：命中词多的赢；平手取先出现的。"""
    t = _norm(text)
    if not t:
        return None
    best, best_key = None, (0, 10 ** 9)
    for cat, hints in CAT_HINTS.items():
        sc, first = 0, 10 ** 9
        for h in hints:
            i = t.find(h)
            if i >= 0:
                sc += len(h)
                first = min(first, i)
        if sc > 0 and (sc > best_key[0] or (sc == best_key[0] and first < best_key[1])):
            best, best_key = cat, (sc, first)
    return best


def _tokens(text):
    t = _norm(text)
    for w in ("帮我", "找", "一下", "下", "网站", "资源", "推荐", "的", "吗", "呢", "在哪", "哪里", "怎么", "是什么", "求", "来个", "看看", "哪些", "好用的", "一个好用的"):
        t = t.replace(w, " ")
    raw = [x for x in re.split(r"[^0-9a-z\u4e00-\u9fff]+", t) if x]
    out = []
    for x in raw:
        if x not in out:
            out.append(x)
        # 中文长串额外拆 2 字滑窗，提升「酒馆预设站」这类连写命中
        if len(x) > 3 and re.search(r"[\u4e00-\u9fff]", x):
            for i in range(len(x) - 1):
                g = x[i:i + 2]
                if g not in out:
                    out.append(g)
    return out


def search(query, cat=None, limit=4):
    """返回命中站点列表。指定 cat 且无词命中时按 rank 补齐该类别。"""
    data = load()
    sites = list(data.get("sites") or [])
    if cat:
        sites = [s for s in sites if s.get("cat") == cat]
    q = _norm(query)
    named = [s for s in sites if _site_named(s, q)]
    if named:
        named.sort(key=lambda s: s.get("rank", 99))
        return named[:max(1, limit)]
    toks = _tokens(query)
    scored = []
    for s in sites:
        name = _norm(" ".join([s.get("name", "")] + list(s.get("aliases") or [])))
        tags = _norm(" ".join(s.get("tags") or []))
        desc = _norm(s.get("desc", ""))
        sc = 0
        for tok in toks:
            if not tok:
                continue
            if tok in name:
                sc += 6 * len(tok)
            if tok in tags:
                sc += 4 * len(tok)
            if tok in desc:
                sc += 2 * len(tok)
        if sc > 0:
            scored.append((sc, -int(s.get("rank", 99) or 99), s))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    hits = [x[2] for x in scored]
    if cat:
        seen = {s.get("id") for s in hits}
        rest = sorted([s for s in sites if s.get("id") not in seen], key=lambda s: s.get("rank", 99))
        hits.extend(rest)
    return hits[:max(1, limit)]


def _line(s):
    desc = (s.get("desc") or "").strip()
    return ("%s %s" % (s.get("name", ""), s.get("url", "")) + (" —— " + desc if desc else "")).strip()


def _overview(data):
    cats = data.get("categories") or {}
    order = ["charcard", "community", "preset", "extension", "docs"]
    order += [c for c in cats if c not in order]
    lines = []
    for cat in order:
        sites = sorted([s for s in data.get("sites") or [] if s.get("cat") == cat], key=lambda s: s.get("rank", 99))
        if not sites:
            continue
        top = sites[0]
        others = " / ".join(s.get("name", "") for s in sites[1:3])
        line = "%s(%d)：%s %s" % (_cat_name(data, cat), len(sites), top.get("name", ""), top.get("url", ""))
        if others:
            line += " 等（%s）" % others
        lines.append(line)
    return "\n".join(lines[:MAX_LINES])


_GENERIC_WORDS = ("酒馆", "sillytavern", "资源", "网站", "站点", "合集", "推荐", "下载", "平台",
                  "哪个", "哪些", "有哪些", "什么", "好的", "好用", "帮我", "找", "求", "来个",
                  "看看", "一下", "哪里", "在哪", "怎么", "列表", "全部", "清单", "一览", "导航",
                  "大全", "所有的", "好用的", "的", "吗", "呢", "站")


def _refine_tokens(text, cat):
    """类别查询里除类别词/泛词之外还剩什么限定词（如「中文」「英文」「免费」「PNG」）。"""
    t = _norm(text)
    for h in CAT_HINTS.get(cat) or []:
        t = t.replace(h, " ")
    t = re.sub(r"(?:分类|类别|cat)\s*[=:：]\s*[a-z]+", " ", t)
    for w in _GENERIC_WORDS:
        t = t.replace(_norm(w), " ")
    toks = []
    for x in re.split(r"[^0-9a-z\u4e00-\u9fff]+", t):
        x = x.strip()
        if len(x) >= 2 and x not in toks:
            toks.append(x)
    return toks


def skill_task(task_text=""):
    """技能入口：返回 ≤5 行紧凑文本。"""
    data = load()
    t = str(task_text or "").strip()
    if not data.get("sites"):
        return "酒馆资源表为空或读不到：G:\\dafeiyu_v2\\data\\tavern_resources.json"

    # 1) 明确点名某个站（Chub / 类脑 / 酒馆助手 …）→ 单站卡片
    named = _find_named(data, t)
    if named and not re.search(r"和|以及|还有|或者|、", t):
        s = named[0]
        lines = ["酒馆资源·%s｜%s" % (_cat_name(data, s.get("cat")), s.get("name", "")),
                 _line(s)]
        if s.get("note"):
            lines.append("提示：" + str(s.get("note")))
        return "\n".join(lines[:MAX_LINES])

    # 2) 类别明确（分类=xxx 或自然语言命中）
    cat = _explicit_cat(t) or infer_cat(t)
    if cat:
        refine = _refine_tokens(t, cat)
        if refine:
            hits = search(" ".join(refine), cat=cat, limit=4)
        else:
            # 没限定词就按人工排好的推荐顺序给，别让「角色卡」这类通用词把排名打乱
            hits = sorted([s for s in data.get("sites") or [] if s.get("cat") == cat],
                          key=lambda s: s.get("rank", 99))[:4]
        if hits:
            total = sum(1 for s in data.get("sites") or [] if s.get("cat") == cat)
            lines = ["酒馆资源·%s（共 %d 个，列前 %d）" % (_cat_name(data, cat), total, len(hits))]
            lines += [_line(s) for s in hits]
            notes = data.get("notes") or []
            if notes and len(lines) < MAX_LINES and total <= len(hits):
                lines.append("提醒：" + str(notes[0]))
            return "\n".join(lines[:MAX_LINES])

    # 3) 总览（全部/目录/空查询/泛问「酒馆资源网站」）
    if not t or OVERVIEW_RE.search(t):
        return _overview(data)

    # 4) 没匹配：别瞎给链接，告诉模型怎么问
    return "没匹配到具体站点。可用问法：角色卡 / 社区 / 预设 / 扩展 / 文档，或直接写站名（Chub、类脑、酒馆助手、tavernpreset），或写「全部」。"


# ----------------------------------------------------------------- 命令行

def _cmd_list():
    data = load()
    print("酒馆资源 %d 站 / %d 类（%s）" % (len(data.get("sites") or []), len(data.get("categories") or {}), _default_data_path()))
    cur = None
    for cat in ["charcard", "community", "preset", "extension", "docs"] + [c for c in (data.get("categories") or {}) if c not in ("charcard", "community", "preset", "extension", "docs")]:
        sites = sorted([s for s in data.get("sites") or [] if s.get("cat") == cat], key=lambda s: s.get("rank", 99))
        if not sites:
            continue
        if cat != cur:
            print("\n[%s] %s" % (cat, _cat_name(data, cat)))
            cur = cat
        for s in sites:
            print("  - " + _line(s) + (("  // " + s["note"]) if s.get("note") else ""))


def _selftest():
    print("== dfy_tavern_res selftest ==")
    data = load(force=True)
    sites = data.get("sites") or []
    cats = data.get("categories") or {}
    assert len(sites) >= 20, "站点太少：%d" % len(sites)
    ids = [s.get("id") for s in sites]
    assert len(ids) == len(set(ids)), "id 重复"
    urls = [s.get("url", "") for s in sites]
    assert all(u.startswith("http") for u in urls), "有非 http 链接"
    assert len(urls) == len(set(urls)), "url 重复"
    for s in sites:
        assert s.get("cat") in cats, "未知类别 %s" % s.get("cat")
        assert s.get("name") and s.get("desc"), "缺 name/desc：%s" % s.get("id")
    print("load ok: %d sites / %d cats / %s" % (len(sites), len(cats), _default_data_path()))

    # 站名直查
    r = skill_task("Chub 是什么")
    assert "chub.ai/characters" in r and "体量最大" in r, r
    print("named chub ok:\n" + r)
    r = skill_task("类脑怎么进")
    assert "discord.gg/odysseia" in r, r
    r = skill_task("酒馆助手在哪下载")
    assert "JS-Slash-Runner" in r and "gitlab.com" in r, r
    r = skill_task("TavernCard")
    assert "taverncard.com" in r, r
    print("named multi ok")

    # 类别查询
    for q, want in (("帮我找酒馆预设网站", "tavernpreset.com"),
                    ("酒馆角色卡站有哪些", "chub.ai/characters"),
                    ("SillyTavern 中文社区", "discord.gg/odysseia"),
                    ("酒馆扩展插件推荐", "JS-Slash-Runner"),
                    ("酒馆中文文档教程", "sillytavern.wiki")):
        r = skill_task(q)
        lines = [x for x in r.splitlines() if x.strip()]
        assert want in r, "class query %r -> %s" % (q, r)
        assert len(lines) <= MAX_LINES, "lines %d > %d: %s" % (len(lines), MAX_LINES, r)
        assert len(r) <= 800, "len %d > 800: %r" % (len(r), r[:80])
        print("query %r -> %d lines/%d chars ok" % (q, len(lines), len(r)))
    print("sample:\n" + skill_task("帮我找酒馆预设网站"))

    # 总览
    r = skill_task("酒馆资源网站")
    assert "角色卡站" in r and "文档教程" in r and "预设" in r, r
    assert len(r.splitlines()) <= MAX_LINES, r
    print("overview ok (%d lines)" % len(r.splitlines()))

    # 不命中不乱给链接
    r = skill_task("今天天气怎么样")
    assert "http" not in r, r
    print("no-match ok: " + r)

    # infer / explicit
    assert infer_cat("帮我找破限预设") == "preset"
    assert infer_cat("今天天气怎么样") is None
    assert _explicit_cat("分类=extension 酒馆") == "extension"
    assert _explicit_cat("分类=不存在") is None
    print("== selftest passed ==")
    return 0


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    if "--list" in sys.argv:
        _cmd_list()
        sys.exit(0)
    q = " ".join(a for a in sys.argv[1:] if not a.startswith("--"))
    print(skill_task(q))