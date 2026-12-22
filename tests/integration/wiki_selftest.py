# -*- coding: utf-8 -*-
"""wiki_selftest：dfy_wiki 离线自检（临时 DFY_DATA_DIR + 假 CHAT；不联网、不碰真实数据）。

跑法：G:\\dafeiyu_v2\\venv\\Scripts\\python.exe tests\\integration\\wiki_selftest.py
"""
import os
import sys
import json
import shutil
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(os.path.dirname(HERE))
if SRC not in sys.path:
    sys.path.insert(0, SRC)
TMP = tempfile.mkdtemp(prefix="dfy_wiki_test_")
os.environ["DFY_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["DFY_CACHE_DIR"] = os.path.join(TMP, "cache")
DOCS = os.path.join(TMP, "docs")
os.makedirs(DOCS, exist_ok=True)

DOC1 = ("# 工作方案：资料库检索升级\n\n"
        "## 索引结构\n资料库使用 FTS5 词命中加向量混合检索，索引共 3861 块。\n\n"
        "## 启动方式\n统一启动器可以启停大肥鱼，端口 8090 是本地主模型，start-v2 拉起进程。\n")
DOC2 = ("# 运维记录\n\n"
        "## 端口\n本地主模型监听 8090，代理 11435，sampling 11437。\n\n"
        "## 资料库说明\n资料库目前有 209 个文件，lib_eval 评测集 60 条，Recall@5 是 0.98。\n")
p1 = os.path.join(DOCS, "方案-检索升级-20261220.md")
p2 = os.path.join(DOCS, "工作任务-运维-20261221.md")
open(p1, "w", encoding="utf-8").write(DOC1)
open(p2, "w", encoding="utf-8").write(DOC2)
open(os.path.join(DOCS, "旧备份.bak-20261219.md"), "w", encoding="utf-8").write("资料库 资料库 资料库 不应入内")

import dfy_wiki as W
import dfy_library as L

PASS, FAIL = [], []


def ck(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else " :: %r" % (detail,)))


cfg = W.load_config(create=True)
cfg["enabled"] = True
cfg["sources"] = [{"dir": DOCS, "glob": "*.md", "rel_prefix": "项目文档/", "exclude": ["*.bak*", "*~"]}]
cfg["topics"] = [
    {"id": "lib", "title": "资料库检索", "aliases": ["资料库", "检索", "FTS5", "向量", "索引", "lib_eval"]},
    {"id": "ops", "title": "启动与运维", "aliases": ["统一启动器", "启动器", "端口", "8090", "start-v2"]},
]
W.save_config(cfg)

VALID = ("## 现状\n"
         "- 资料库用 FTS5 词命中加向量混合检索，共 3861 块 [S1]\n"
         "## 关键事实\n"
         "- 本地主模型端口 8090，start-v2 拉起进程 [S2]\n"
         "## 冲突与待确认\n"
         "- 来源对文件数说法不一：209 个文件 vs 未给数量 [S1][S2]\n")
calls = {"n": 0, "mode": "ok", "last": None}


def fake_chat(scene, messages):
    calls["n"] += 1
    calls["last"] = messages
    if calls["mode"] == "bad":
        return "## 现状\n- 这条引用了不存在的标签 [S99]\n## 关键事实\n- x\n## 冲突与待确认\n- 暂无\n"
    return VALID


W.CHAT = fake_chat

# ---- 1. 来源枚举 / 分块 ----
files = W.source_files(cfg)
rels = sorted(r for r, _ in files)
ck("T1 来源枚举只含 *.md 且排除 .bak", rels == ["项目文档/工作任务-运维-20261221.md", "项目文档/方案-检索升级-20261220.md"], rels)
chunks = W.collect_chunks(cfg)
ck("T2 直读活文档分块（>=4 块，sha1 12 位）", len(chunks) >= 4 and all(len(c["sha1"]) == 12 for c in chunks), len(chunks))
ck("T3 块 sha1 稳定可复算", W.chunk_sha1(chunks[0]["rel"], chunks[0]["heading"], chunks[0]["text"]) == chunks[0]["sha1"])
sig0 = W.docs_signature(cfg)
ck("T4 文档签名 16 位", len(sig0) == 16)

# ---- 2. 证据选取 / 提示词 ----
t_lib = cfg["topics"][0]
ev, sig = W.select_evidence(chunks, t_lib, cfg)
ck("T5 证据带 S 标签且有命中签名", len(ev) >= 2 and ev[0]["label"] == "S1" and len(sig) == 16, [e["label"] for e in ev])
ck("T6 证据正文不超 max_quote_chars", all(len(e["text"]) <= int(cfg["max_quote_chars"]) for e in ev))
msgs = W._build_messages(t_lib, ev, "", 1600)
ck("T7 提示词含证据片段与 [S#]", "[S1]" in msgs[1]["content"] and "证据片段" in msgs[1]["content"] and "只可使用" in msgs[0]["content"])

# ---- 3. 编译 + 校验 + 落盘 ----
r = W.build(force=True)
ck("T8 build(force=True) 两页都 ok", r.get("ok") and [b["status"] for b in r.get("built") or []] == ["ok", "ok"], r)
rp = W.read_page("lib")
ck("T9 页面落盘含 front-matter 来源与 [S#]",
   rp.get("ok") and "sources:" in rp["md"] and "rel:" in rp["md"] and "[S1]" in rp["body"] and "## 来源" in rp["md"])
ck("T10 index.md 生成", os.path.isfile(W.INDEX_PATH) and "资料库检索" in open(W.INDEX_PATH, encoding="utf-8").read())
c1 = W.conflicts()
ck("T11 冲突账写入（2 页各 1 条，去重后再编不增）", c1.get("total") == 2 and c1.get("count") == 2, c1.get("total"))
W.build(force=True)
c2 = W.conflicts()
ck("T12 重复编译冲突按 id 去重", c2.get("total") == 2, c2.get("total"))

# ---- 4. 检索挂接 hint ----
h = W.hint("资料库怎么检索")
ck("T13 hint 命中 lib 并返回主题页全文", h.get("ok") and any(p["topic"] == "lib" for p in h.get("pages") or []) and "Wiki 主题页命中" in (h.get("text") or ""), h.get("pages"))
h0 = W.hint("今天天气怎么样")
ck("T14 hint 无关问题不命中", h0.get("ok") and (h0.get("text") or "") == "", h0.get("pages"))

# ---- 5. verify 对账 ----
v0 = W.verify(cfg)
ck("T15 未改文档时 verify 无 stale", v0.get("ok") and v0.get("stale") == [], v0.get("stale"))
open(p1, "a", encoding="utf-8").write("\n## 新增：向量维度\n向量维度固定 1024，FTS5 继续保留。\n")
v1 = W.verify(cfg)
ck("T16 活文档新增段落 → lib 标 stale、ops 不受影响", "lib" in (v1.get("stale") or []) and "ops" not in (v1.get("stale") or []), v1.get("stale"))
r2 = W.build(["lib"], force=True)
ck("T17 重编 stale 页后恢复 ok", r2.get("ok") and r2["built"][0]["status"] == "ok", r2)
ck("T17b 重编证据强制带上新增/变化块（must，delta slots）",
   calls["last"] is not None and "向量维度固定 1024" in calls["last"][1]["content"]
   and "本轮新增/变更" in calls["last"][1]["content"],
   (calls["last"][1]["content"][-400:] if calls["last"] else None))
st_lib = json.load(open(W.STATE_PATH, encoding="utf-8"))["pages"]["lib"]
ck("T17c state 记录 matched 列表", isinstance(st_lib.get("matched"), list) and len(st_lib["matched"]) >= 2, st_lib.get("matched"))
v2 = W.verify(cfg)
ck("T18 重编后 verify 归零", v2.get("stale") == [], v2.get("stale"))

# ---- 6. 引用越界：重试仍失败 → 保留旧页不污染 ----
old_md = W.read_page("lib")["md"]
calls["mode"] = "bad"
r3 = W.build(["lib"], force=True)
new_state = json.load(open(W.STATE_PATH, encoding="utf-8"))
ck("T19 引用越界判 failed 且保留旧页", r3["built"][0]["status"] == "failed" and W.read_page("lib")["md"] == old_md
   and new_state["pages"]["lib"]["status"] == "failed", r3.get("built"))
calls["mode"] = "ok"
r4 = W.build(["lib"], force=True)
ck("T20 恢复后重编 ok", r4["built"][0]["status"] == "ok", r4.get("built"))

# ---- 7. 状态 / 边界 ----
st = W.status()
ck("T21 status 列出 2 页且 enabled", st.get("ok") and len(st.get("pages") or []) == 2 and st.get("enabled") is True, st.get("pages"))
ck("T22 非法 topic id 拒绝", W.read_page("../x").get("ok") is False)

# ---- 8. 压测回归：并发写者 / state 损坏自愈 ----
import threading as _th
_exc = []


def _v():
    try:
        for _ in range(3):
            W.verify()
    except Exception as ex:
        _exc.append("%s: %s" % (type(ex).__name__, ex))


def _b():
    try:
        W.build(["lib"], force=True)
    except Exception as ex:
        _exc.append("%s: %s" % (type(ex).__name__, ex))


_ths = [_th.Thread(target=_v) for _ in range(4)] + [_th.Thread(target=_b) for _ in range(2)]
[t.start() for t in _ths]
[t.join() for t in _ths]
try:
    _st_ok = json.load(open(W.STATE_PATH, encoding="utf-8"))
except Exception:
    _st_ok = None
ck("T23 并发 verify/build（4+2 线程）不抛异常且 state 合法", not _exc and isinstance(_st_ok, dict)
   and (_st_ok.get("pages") or {}).get("lib", {}).get("status") == "ok", _exc[:3])

open(W.STATE_PATH, "w", encoding="utf-8").write('{"pages": {"lib": {"status": "ok"')
v20 = W.verify()
s20 = W.status()
_healed_pages = [p for p in s20.get("pages") or [] if p.get("status") == "stale"]
ck("T24 state 损坏 → verify 自愈标 stale 并交 watcher 重编", v20.get("healed") is True and sorted(v20.get("stale") or []) == ["lib", "ops"]
   and len(_healed_pages) == 2, (v20.get("stale"), v20.get("healed")))
r24 = W.build(None)
v24 = W.verify()
ck("T24b 自愈后全量重编 → 恢复 ok、verify 归零", all(b["status"] == "ok" for b in r24.get("built") or []) and v24.get("stale") == [],
   (r24.get("built"), v24.get("stale")))

print("\n== wiki_selftest: PASS %d / FAIL %d ==" % (len(PASS), len(FAIL)))
try:
    shutil.rmtree(TMP, ignore_errors=True)
except Exception:
    pass
sys.exit(1 if FAIL else 0)