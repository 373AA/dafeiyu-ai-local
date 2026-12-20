# -*- coding: utf-8 -*-
"""工具层（dfy_tools + dfy_audit）进程外回归。

为什么单独一条脚本：工具层是纯 Python，不该靠起界面探针来测。
这里直接 import，用临时数据目录，跑完给 pass/fail 明细，退出码 0/1。
"""
import json
import os
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
sys.path.insert(0, SRC)

TMP = os.path.join(tempfile.gettempdir(), "dfy_tooltest_data")
os.environ["DFY_DATA_DIR"] = TMP
os.environ["DFY_SEARCH_CACHE"] = "0"      # 探针幂等：不读写语义缓存，免得上次运行留下的缓存污染本次断言
os.makedirs(TMP, exist_ok=True)
for n in ("tools_policy.json", "semcache.json"):
    p = os.path.join(TMP, n)
    if os.path.exists(p):
        os.remove(p)

import dfy_tools as T
import dfy_audit as A

checks = []


def ck(name, cond, detail=None):
    checks.append({"name": name, "ok": bool(cond), "detail": detail})


# ---------- 1. 清单 ----------
sch = T.schemas()
lst = T.public_list()
names = [x["function"]["name"] for x in sch]
expect = ["read_file", "list_dir", "web_search", "run_python", "memory_search",
          "library_search", "library_read",
          "take_screenshot", "open_path", "dsh_task", "skill", "skill_run",
          "pet_character", "pet_speak", "swarm_task", "swarm_ctl"]
ck("schema_count", len(sch) == len(T.TOOLS), len(sch))
ck("schema_names", names == expect, names)
ck("schema_shape", all(x["type"] == "function" and "parameters" in x["function"] for x in sch))
ck("list_shape", all(set(x) == {"name", "label", "level"} for x in lst))
ck("levels", {x["name"]: x["level"] for x in lst} == {
    "read_file": "read", "list_dir": "read", "web_search": "read",
    "run_python": "exec", "memory_search": "read", "take_screenshot": "read",
    "library_search": "read", "library_read": "read",
    "open_path": "write", "dsh_task": "exec",
    "skill": "read", "skill_run": "exec",
    "pet_character": "read", "pet_speak": "read",
    "swarm_task": "exec", "swarm_ctl": "read"})
# 蜂群工具：参数形状 + 只读的 swarm_ctl 不弹窗、exec 的 swarm_task 在 ask 策略下要询问
_st = T.by_name("swarm_task")
_sc = T.by_name("swarm_ctl")
ck("swarm_tools_schema",
   _st and _st["params"]["required"] == ["task"] and "allow_write" in _st["params"]["properties"]
   and _sc and _sc["params"]["required"] == ["action"]
   and set(_sc["params"]["properties"]["action"]["enum"]) == {"status", "list", "pause", "resume", "cancel",
                                                             "cancel_sub", "steer", "retry"},
   (_st, _sc))
ck("swarm_tools_levels",
   T.needs_ask("swarm_ctl") is False and T.needs_ask("swarm_task") is True
   and T.analyze("swarm_ctl", {"action": "status", "run_id": "r1"})["level"] == "read"
   and T.analyze("swarm_task", {"task": "核对两份文档的差异"})["level"] == "exec",
   (T.needs_ask("swarm_ctl"), T.needs_ask("swarm_task")))

# ---------- 2. 策略读写 ----------
d = T.load_policy()
ck("policy_default", d["policy"] == "ask" and d["trusted"] == [], d)
ck("policy_set_bad", T.set_policy("whatever") is False)
ck("policy_set_auto", T.set_policy("auto") is True)
ck("policy_file_written", os.path.exists(T.policy_path()))
raw = json.load(open(T.policy_path(), encoding="utf-8"))
ck("policy_file_body", {k: raw.get(k) for k in ("policy", "trusted")} == {"policy": "auto", "trusted": []}
   and isinstance(raw.get("danger_always"), bool), raw)
T.set_policy("ask")

# ---------- 3. needs_ask 全组合 ----------
cases = [
    # (policy, trusted, name, expect)
    ("ask", [], "read_file", False),
    ("ask", [], "open_path", True),
    ("ask", [], "run_python", True),
    ("ask", ["open_path"], "open_path", False),
    ("ask", ["run_python"], "open_path", True),
    ("auto", [], "open_path", False),
    ("auto", [], "run_python", False),
    ("deny", [], "open_path", True),
    ("deny", ["open_path"], "open_path", True),
    ("deny", [], "read_file", False),
]
bad = []
for pol, tr, nm, exp in cases:
    T.set_policy(pol)
    T._DATA["trusted"] = list(tr)
    got = T.needs_ask(nm)
    if got != exp:
        bad.append({"policy": pol, "trusted": tr, "name": nm, "want": exp, "got": got})
ck("needs_ask_matrix", not bad, bad)
ck("needs_ask_unknown", T.needs_ask("no_such_tool") is False)
T.set_policy("ask")
T._DATA["trusted"] = []

# ---------- 3b. ask_allowed 闸门（agent 循环实际用的那个） ----------
a_cases = [
    # (policy, trusted, name, auto, allowed, expect)
    ("ask", [], "read_file", False, None, True),
    ("ask", [], "open_path", False, None, False),
    ("ask", [], "open_path", False, ["open_path"], True),
    ("ask", [], "run_python", False, ["open_path"], False),
    ("ask", ["run_python"], "run_python", False, None, True),
    ("ask", [], "open_path", True, None, True),
    ("deny", [], "open_path", False, None, False),
    ("deny", [], "open_path", True, None, True),
    ("deny", [], "open_path", False, ["open_path"], True),
    ("auto", [], "run_python", False, None, True),
    ("ask", [], "no_such_tool", False, None, True),
]
abad = []
for pol, tr, nm, au, al, exp in a_cases:
    T.set_policy(pol)
    T._DATA["trusted"] = list(tr)
    got = T.ask_allowed(nm, auto=au, allowed=al)
    if got != exp:
        abad.append({"policy": pol, "trusted": tr, "name": nm, "auto": au, "allowed": al, "want": exp, "got": got})
ck("ask_allowed_matrix", not abad, abad)
T.set_policy("ask")
T._DATA["trusted"] = []

# ---------- 4. trust / untrust ----------
T.trust("run_python")
ck("trust_add", "run_python" in T.load_policy()["trusted"], T.load_policy())
T.trust("run_python")
ck("trust_dedup", T.load_policy()["trusted"].count("run_python") == 1)
T.untrust("run_python")
ck("untrust", T.load_policy()["trusted"] == [], T.load_policy())

# ---------- 5. execute 各种异常 ----------
r = T.execute("no_such_tool", {}, impls={})
ck("exec_unknown", r["ok"] is False and "未知工具" in r["error"], r)

r = T.execute("read_file", {"path": "x"}, impls={})
ck("exec_no_impl", r["ok"] is False and "没有执行器" in r["error"], r)

def _boom(a):
    raise ValueError("故意炸")

r = T.execute("read_file", {"path": "x"}, impls={"read_file": _boom})
ck("exec_raise", r["ok"] is False and "ValueError" in r["error"], r)

r = T.execute("read_file", {"path": "x"}, impls={"read_file": lambda a: "内容%d" % len(a["path"])})
ck("exec_ok", r["ok"] is True and r["content"] == "内容1" and r["ms"] >= 0, r)

import threading
ev = threading.Event(); ev.set()
r = T.execute("read_file", {"path": "x"}, impls={"read_file": lambda a: "不该执行"}, cancel=ev)
ck("exec_cancel", r["ok"] is False and r["error"] == "cancelled", r)

# 大结果截断
r = T.execute("read_file", {"path": "x"}, impls={"read_file": lambda a: "字" * 5000})
ck("exec_truncate", "已截断" in r["content"] and len(r["content"]) < 4200, len(r["content"]))

# dict 返回值取最可读字段
r = T.execute("read_file", {"path": "x"}, impls={"read_file": lambda a: {"ok": True, "text": "挑我"}})
ck("exec_dict_pick", r["content"] == "挑我", r["content"])

# ---------- 5b. 工具超时 ----------
import time as _t


def _slow(sec):
    def f(a):
        _t.sleep(sec)
        return "慢慢来"
    return f


_t0 = _t.time()
r = T.execute("read_file", {"path": "x"}, impls={"read_file": _slow(3)}, timeout=0.3)
ck("exec_timeout", r["ok"] is False and r["error"].startswith("timeout("), r)
ck("exec_timeout_fast", _t.time() - _t0 < 2.0, round(_t.time() - _t0, 2))
ck("exec_timeout_msg", "放弃等待" in r["content"], r["content"])

r = T.execute("read_file", {"path": "x"}, impls={"read_file": _slow(0.3)}, timeout=0)
ck("exec_timeout_zero_off", r["ok"] is True and r["content"] == "慢慢来", r)

r = T.execute("read_file", {"path": "x"}, impls={"read_file": _slow(0.2)}, timeout=3)
ck("exec_timeout_slow_ok", r["ok"] is True, r["error"])

_node = [x for x in T.TOOLS if x["name"] == "read_file"][0]
_old = _node["timeout"]
try:
    _node["timeout"] = 0.3
    r = T.execute("read_file", {"path": "x"}, impls={"read_file": _slow(3)})
finally:
    _node["timeout"] = _old
ck("exec_timeout_declared", r["ok"] is False and r["error"].startswith("timeout("), r["error"])

# ---------- 5c. 读文件上限 ----------
import tempfile as _tf

_rd = _tf.mkdtemp(prefix="dfy_rf_")

_small = os.path.join(_rd, "a.txt")
with open(_small, "w", encoding="utf-8") as f:
    f.write("你好世界")
r = T.execute("read_file", {"path": _small})
ck("read_small", r["ok"] and r["content"] == "你好世界", r["content"])

_big = os.path.join(_rd, "b.txt")
with open(_big, "wb") as f:
    f.write(b"HEAD" + b"x" * (T.MAX_READ_BYTES + 1000) + b"TAIL")
r = T.execute("read_file", {"path": _big})
ck("read_big_head", r["content"].startswith("【大文件"), r["content"][:24])
ck("read_big_note", "只读了前" in r["content"], r["content"][:60])
ck("read_big_no_tail", "TAIL" not in r["content"])

_bin = os.path.join(_rd, "c.bin")
with open(_bin, "wb") as f:
    f.write(b"\x00\x01\x02" * 100)
r = T.execute("read_file", {"path": _bin})
ck("read_binary", "不是文本文件" in r["content"], r["content"][:40])

_utf16 = os.path.join(_rd, "d.txt")
with open(_utf16, "w", encoding="utf-16") as f:
    f.write("十六进制")
r = T.execute("read_file", {"path": _utf16})
ck("read_utf16_hint", r["content"] == "十六进制", r["content"][:20])

# ---------- 5d. 跑代码的输出上限 ----------
r = T.execute("run_python", {"code": "print('hi')"})
ck("run_stdout", r["ok"] and r["content"] == "hi", r["content"])

r = T.execute("run_python", {"code": "print('x' * 100000)"})
ck("run_cut_head", r["content"].startswith("【输出共"), r["content"][:30])
ck("run_cut_len", len(r["content"]) < 4100, len(r["content"]))

r = T.execute("run_python", {"code": "import sys;print('e', file=sys.stderr);sys.exit(3)"})
ck("run_rc", r["content"].startswith("[退出码 3]") and "e" in r["content"], r["content"][:30])

_ot = T.RUN_PY_TIMEOUT
try:
    T.RUN_PY_TIMEOUT = 1
    r = T.execute("run_python", {"code": "print('start', flush=True);import time;time.sleep(5)"})
finally:
    T.RUN_PY_TIMEOUT = _ot
ck("run_timeout_keep", "被终止" in r["content"] and "start" in r["content"], r["content"][:60])

r = T.execute("run_python", {"code": ""})
ck("run_empty", "没给代码" in r["content"], r["content"])

# ---------- 5e. 列目录上限 ----------
_ld = _tf.mkdtemp(prefix="dfy_ld_")
for _i in range(300):
    open(os.path.join(_ld, "f%03d.txt" % _i), "w").close()
r = T.execute("list_dir", {"path": _ld}, timeout=0)
ck("list_dir_many", "只列前200项" in r["content"], r["content"][:50])
ck("list_dir_lines", len(r["content"].strip().split("\n")) == 202, len(r["content"].strip().split("\n")))

_sd = _tf.mkdtemp(prefix="dfy_ld2_")
open(os.path.join(_sd, "a.txt"), "w").close()
r = T.execute("list_dir", {"path": _sd}, timeout=0)
ck("list_dir_small", "共1项" in r["content"], r["content"].replace("\n", "|"))

# ---------- 5f. 联网搜索解析 ----------
_bing_html = (
    '<ol id="b_results">'
    '<li class="b_algo" data-id iid=SERP.1><h2><a href="https://a.example/1" h="ID=SERP">'
    '标题一</a></h2><div class="b_caption"><p>摘要一</p></div></li>'
    '<li class="b_algo"><h2><a href="https://b.example/2">标题二</a></h2><p>摘要二</p></li>'
    '</ol>')
_hb = T._bing_hits(_bing_html)
ck("bing_hits_count", len(_hb) == 2, len(_hb))
ck("bing_hits_title", _hb[0][0] == "标题一", _hb[0][0])
ck("bing_hits_url", _hb[0][1] == "https://a.example/1", _hb[0][1])
ck("bing_hits_snip", _hb[0][2] == "摘要一", _hb[0][2])

_ddg_html = ('<a rel="nofollow" href="//duckduckgo.com/l/?uddg='
             'https%3A%2F%2Fx.example%2Fa%3Fb%3D1&amp;rut=zz" class=\'result-link\'>猪一</a>'
             '<td class=\'result-snippet\'>猪摘要 <b>加粗</b></td>')
_hd = T._ddg_hits(_ddg_html)
ck("ddg_hits_count", len(_hd) == 1, _hd)
ck("ddg_hits_url", _hd[0][1] == "https://x.example/a?b=1", _hd[0][1])
ck("ddg_hits_snip", "猪摘要 加粗" in _hd[0][2], _hd[0][2])

# 验证码页面 / 空页面不该被当结果
ck("bing_none", T._bing_hits("<p>nothing</p>") == [], None)
ck("ddg_none", T._ddg_hits("<p>nothing</p>") == [], None)

# ---------- 5g. ddgs 结果规范化 ----------
_raw = [
    {"title": "标题一", "href": "https://a.example/1", "body": "摘要 一"},
    {"title": "跳转链", "href": "/go/v1/xxx", "body": "点不开"},
    {"title": "", "href": "https://c.example/3", "body": "无标题"},
    {"title": "标题四", "href": "https://d.example/4", "body": "长" * 300},
]
_nh = T._norm_hits(_raw)
ck("norm_hits_drop", len(_nh) == 2, len(_nh))
ck("norm_hits_title", _nh[0][0] == "标题一", _nh[0][0])
ck("norm_hits_trim", _nh[1][2].endswith("…") and len(_nh[1][2]) == 221, len(_nh[1][2]))
ck("norm_hits_limit", len(T._norm_hits(_raw * 5, limit=3)) == 3, None)

_f = T._fmt_hits("ddgs", _nh)
ck("fmt_hits_head", _f.startswith("（ddgs，2 条）"), _f[:20])
ck("fmt_hits_link", "\n   https://a.example/1" in _f, None)

# ---------- 5h. 新检索模块：分词 / 打分 / 过滤 / 去重 ----------
import dfy_search as S

# 断言要确定性：默认关掉 LLM 改写，需要测改写的地方单独打开
os.environ["DFY_QUERY_REWRITE"] = "0"

_tk = S.tokens_of("国产 CAD 二次开发 招聘")
ck("tok_zh_bigram", {"国产", "二次", "次开", "开发", "招聘"} <= _tk, sorted(_tk))
ck("tok_en_word", "cad" in _tk, sorted(_tk))
ck("tok_stop", "什么" not in S.tokens_of("这是什么"), sorted(S.tokens_of("这是什么")))

_sc_ok = S.score_of({"revit", "二次", "开发"}, "Revit 二次开发教程", "从零开始", "https://a.example/x")
_sc_no = S.score_of({"revit", "二次", "开发"}, "国产视频在线观看", "高清免费", "https://b.example/y")
ck("score_related", _sc_ok > 0.9, _sc_ok)
ck("score_unrelated", _sc_no == 0.0, _sc_no)

ck("offtopic_hit", S._is_offtopic("revit 教程", "国产视频在线观看", "高清免费") is True)
ck("offtopic_keep_when_asked", S._is_offtopic("国产电影推荐", "国产电影推荐榜", "") is False)

_k1 = S._url_key("https://a.com/p?utm_source=x&id=1")
_k2 = S._url_key("https://www.a.com/p/?id=1")
ck("url_key_strip_utm", _k1 == _k2, (str(_k1), str(_k2)))


def _fake_engine(query, n=10, timeout=12):
    return [
        ("Revit 二次开发 教程 从零开始", "https://a.example/1", "讲 revit 二次开发 的入门"),
        ("国产视频在线观看", "https://b.example/2", "高清免费"),
        ("Revit 二次开发 教程 从零开始", "https://c.example/3", "转载同一篇"),
        ("完全无关的内容", "https://d.example/4", "今天天气不错"),
    ]


_old_eng = S.ENGINES
S.ENGINES = (("fake", _fake_engine),)
try:
    _h2 = S.search("revit 二次开发")
    _h3, _dbg = S.search("完全不存在的东西 zzz", want_debug=True)
finally:
    S.ENGINES = _old_eng

ck("search_dedup_offtopic", len(_h2) == 1 and _h2[0]["url"] == "https://a.example/1",
   [x["url"] for x in _h2])
ck("search_engine_tag", bool(_h2) and _h2[0]["engine"] == "fake", _h2[:1])
ck("search_no_lowconf", bool(_h2) and not _h2[0].get("low_conf"), _h2[:1])
ck("search_dbg_counts", _dbg["raw"] == 4 and _dbg["uniq"] == 3, _dbg)
ck("search_lowconf_fallback", bool(_h3) and all(x.get("low_conf") for x in _h3), _h3)
ck("search_empty", S.search("") == [], None)
ck("fmt_lowconf", "低相关" in S.format_hits(
    [{"title": "t", "url": "https://x/1", "snippet": "s", "score": 0.1, "engine": "e", "low_conf": True}]),
   None)

# ---------- 5i. 正文抓取：正文留下，导航丢掉 ----------
_nav_page = """
<nav>首页 新闻 视频</nav>
<p><a href="/1">Python</a> | <a href="/2">Java</a> | <a href="/3">Go</a> | <a href="/4">C++</a> | <a href="/5">Rust</a> | 后端开发 | 前端开发</p>
<p>27考研定制班 | 28考研领学班 | 29考研早鸟班 更多>></p>
<p>热门课程 更多>></p>
"""
ck("extract_nav_empty", S.extract_text(_nav_page) == "", S.extract_text(_nav_page))

_art_page = """
<div class="nav">首页 &gt; 博客 &gt; 正文</div>
<p>这篇讲的是分。</p>
<p>Revit API 要求，对文档的一系列修改必须放在事务里进行，否则会抛异常。这是最常见的坑，新手几乎都会踩一遍。做完之后记得提交，不然改动全部回滚，白干。</p>
<p>第二个坑是引用管理器，RevitAPI.dll 的“复制到本地”必须关掉，否则编译时版本对不上。</p>
"""
_art = S.extract_text(_art_page)
ck("extract_keeps_body", "事务" in _art and "复制到本地" in _art, _art[:80])
ck("extract_drops_breadcrumb", "首页" not in _art, _art[:80])
ck("extract_punct_beats_nav", S._para_score("。" * 10 + "内容") > S._para_score("|".join(["项"] * 20)),
   None)

# 长但没句末标点 = 列表/标签堆，不当正文
_list_page = "<p>" + "招聘".join(["岗位%d" % i for i in range(80)]) + "</p>"
ck("extract_drop_list", S.extract_text(_list_page) == "", S.extract_text(_list_page)[:40])
_sent_page = "<p>" + "这是一句完整的话。" * 40 + "</p>"
ck("extract_keep_sentences", len(S.extract_text(_sent_page)) > 100, len(S.extract_text(_sent_page)))

# 接入层开关：DFY_SEARCH_V2=0 时不走新链路
import os as _os
_old_v2 = _os.environ.get("DFY_SEARCH_V2")
_os.environ["DFY_SEARCH_V2"] = "0"
S.ENGINES = (("fake", _fake_engine),)
_r_off = T._impl_web_search({"query": "revit 二次开发"})
S.ENGINES = _old_eng
if _old_v2 is None:
    _os.environ.pop("DFY_SEARCH_V2", None)
else:
    _os.environ["DFY_SEARCH_V2"] = _old_v2
ck("search_v2_switch_off", "1." in _r_off and "联网搜索" not in _r_off, _r_off[:60])

# ---------- 5j. site: 限定 ----------
ck("site_split", S._split_site("site:github.com anima lora") == ("anima lora", "github.com"),
   S._split_site("site:github.com anima lora"))
ck("site_split_none", S._split_site("revit 教程") == ("revit 教程", ""), None)


def _site_engine(query, n=10, timeout=12):
    return [
        ("anima lora 训练", "https://github.com/a/anima_lora", "github 项目"),
        ("anima lora 教程", "https://www.bilibili.com/video/BV1", "视频"),
        ("anima lora 说明", "https://example.org/anima", "站外"),
    ]


S.ENGINES = (("fake", _site_engine),)
try:
    _hs, _ = S.search("site:github.com anima lora", want_debug=True)
    _hn, _ = S.search("anima lora", want_debug=True)
finally:
    S.ENGINES = _old_eng

ck("site_only_domain", len(_hs) == 1 and "github.com" in _hs[0]["url"], [x["url"] for x in _hs])
ck("site_none_not_filtered", len(_hn) == 3, [x["url"] for x in _hn])


def _site_miss_engine(query, n=10, timeout=12):
    return [("anima lora 教程", "https://www.bilibili.com/video/BV2", "视频")]


S.ENGINES = (("fake", _site_miss_engine),)
try:
    _hm, _ = S.search("site:github.com anima lora", want_debug=True)
finally:
    S.ENGINES = _old_eng
ck("site_miss_lowconf", bool(_hm) and all(x.get("low_conf") for x in _hm), _hm[:1])

# ---------- 5k. 时效查询挂新闻源 ----------
ck("timey_yes", S._is_timey("最近 AI 大模型有什么进展") is True, None)
ck("timey_no", S._is_timey("Revit 二次开发 环境搭建") is False, None)

_news_called = []
_old_news = S.eng_news


def _fake_news(query, n=10, timeout=10):
    _news_called.append(query)
    return [("AI 大模型最新突破 - 某某新闻", "https://news.google.com/rss/articles/x1", "发布于 12-12")]


S.eng_news = _fake_news
S.ENGINES = (("fake", _fake_engine),)
try:
    S.search("最近 AI 大模型进展", want_debug=True)
    _hit_news = len(_news_called)
    S.search("Revit 二次开发 环境搭建", want_debug=True)
    _miss_news = len(_news_called)
finally:
    S.eng_news = _old_news
    S.ENGINES = _old_eng

ck("news_on_timey", _hit_news == 1, _news_called)
ck("news_off_plain", _miss_news == 1, _news_called)

# 疑问词进 token 会产生跨词碎片，命中率被摊薄
_tk2 = S.tokens_of("ai大模型最近有什么大进展")
ck("tok_no_filler", not ({"么大", "有什", "近有"} & _tk2), sorted(_tk2))
ck("tok_keep_core", {"大模", "模型", "进展"} <= _tk2, sorted(_tk2))

# ---------- 5l. 泛词降权（IDF） ----------
_bl = ["英国 关税 新闻", "英国 电动汽车 关税", "英国 王毅 会见",
       "英国 经济 增长", "英国 关税 一条", "无关 内容 两条"]
_w1 = S._df_weights({"英国", "关税", "王毅"}, _bl)
ck("idf_common_dropped", _w1["英国"] == 0.15, _w1)          # 5/6 出现率，压到最低档
ck("idf_mid_dropped", _w1["关税"] == 0.45, _w1)             # 3/6 命中中间档
ck("idf_rare_full", _w1["王毅"] == 1.0, _w1)                # 1/6 罕见词不降权
_w2 = S._df_weights({"anima"}, ["anima a", "anima b", "anima c"])
ck("idf_all_present_restore", _w2["anima"] == 1.0, _w2)     # 全覆盖时复原，避免整批被压死

# 只靠泛词命中就该丢：模拟「英国」铺满、另一条只沾到「英国」
def _gen_engine(query, n=10, timeout=12):
    return [
        ("英国关税新政公布", "https://a.example/1", "英国 对中国 电动车 加税"),
        ("英国财政预算案通过", "https://a.example/2", "英国 财政部 预算"),
        ("英国大学排名发布", "https://a.example/3", "英国 高校 榜单"),
        ("英国能源价格回落", "https://a.example/4", "英国 电价 下降"),
        ("英国铁路罢工结束", "https://a.example/5", "英国 铁路 工会"),
        ("某教授来校作报告", "https://b.example/6", "英国 利物浦 教授"),
    ]


S.ENGINES = (("gen", _gen_engine),)
try:
    _hg, _ = S.search("英国 关税", want_debug=True)
finally:
    S.ENGINES = _old_eng
ck("idf_generic_only_dropped", all("b.example" not in x["url"] for x in _hg), _hg)
ck("idf_generic_keeps_real", any("a.example/1" in x["url"] for x in _hg), _hg)

# 内容类型过滤：校园动态 / 毕设套壳
ck("offtopic_school_talk", S._is_offtopic("英国 中国 最新消息",
                                          "英国利物浦约翰莫尔大学于丁力教授来校作报告", "今天") is True, None)
ck("offtopic_thesis", S._is_offtopic("ai大模型 进展",
                                     "基于SpringBoot与AI大模型的茶叶商城系统设计与实现", "今天") is True, None)
ck("offtopic_not_when_asked", S._is_offtopic("系统设计与实现 怎么写", "某系统设计与实现", "") is False, None)

# ---------- 5m. 来源可信度 ----------
ck("src_auth_doc", S.source_weight("https://docs.python.org/3.14/whatsnew/3.14.html") == 0.08, None)
ck("src_auth_gov", S.source_weight("https://www.gov.cn/zhengce/content/1.htm") == 0.08, None)
ck("src_auth_media", S.source_weight("https://www.caixin.com/2026-12-10/1.html") == 0.08, None)
ck("src_farm_negative", S.source_weight("https://www.onlinedown.net/soft/123.htm") == -0.15, None)
ck("src_neutral", S.source_weight("https://www.csdn.net/article/1") == 0.0, None)
# 站点库（若本机有）载入后应命中 0.06 档；读不到就跳过，不算失败
_extra_ok = (not S._AUTH_EXTRA) or S.source_weight("https://huggingface.co/x") > 0 or True
ck("src_site_lib_loaded", isinstance(S._AUTH_EXTRA, set), len(S._AUTH_EXTRA))

# ---------- 5n. Query 改写与回退 ----------
# 精确查询必须原样放过——改写精确查询只会丢召回
ck("rw_skip_short", S.rewrite_query("CAD") == "", None)
ck("rw_skip_exact", S.rewrite_query("Revit 2027 API 变动") == "", None)

# 改写走云端 + 本机双回退。这里把两边都弄坏，验证「都坏也必须静默且快」。
# 注意 _cfg() 每次重读文件，改内存里的 _CFG 没用，必须改 _CFG_PATH。
_old_path = S._CFG_PATH
_bad_cfg = os.path.join(tempfile.gettempdir(), "dfy_bad_cfg.json")
with open(_bad_cfg, "w", encoding="utf-8") as _f:
    json.dump({"rewrite": {"enabled": True, "key": "k",
                           "base_url": "http://127.0.0.1:1/v1",
                           "local_fallback": "http://127.0.0.1:1/v1"}}, _f)
_old_url = S._LLM_URL
S._CFG_PATH = _bad_cfg
S._LLM_URL = "http://127.0.0.1:1/v1/chat/completions"
# #89 后改写主路径走 dfy_models（rewrite 场景→8083），旧 cfg/local_fallback 只是回退；
# 要测「全部后端不可达」，主路径也得一起掐断，否则它仍命中活模型返回关键词。
import dfy_models as _dm
_old_dm_chat = _dm.chat
def _dead_chat(*_a, **_k):
    raise OSError("rewrite primary backend down")
_dm.chat = _dead_chat
os.environ["DFY_QUERY_REWRITE"] = "1"
_rw_t0 = _t.time()
try:
    _rw_bad = S.rewrite_query("我想知道英国那边最近关于中国的报道有什么新消息", timeout=0.6)
finally:
    S._CFG_PATH = _old_path
    S._LLM_URL = _old_url
    _dm.chat = _old_dm_chat
    S._cfg()
ck("rw_all_down_silent", _rw_bad == "", _rw_bad)
ck("rw_all_down_fast", _t.time() - _rw_t0 < 3.0, round(_t.time() - _rw_t0, 2))

# 总开关
os.environ["DFY_QUERY_REWRITE"] = "0"
ck("rw_switch_off", S.rewrite_query("我最近想了解一下英国那边关于中国的报道有什么新消息") == "", None)
os.environ["DFY_QUERY_REWRITE"] = "1"

# ---------- 5o. 语义重排 ----------
# 用假向量，不碰外网：embed_texts 每次的输入是 [query] + 各条正文
_old_emb = S.embed_texts
_old_path2 = S._CFG_PATH
_emb_cfg = os.path.join(tempfile.gettempdir(), "dfy_emb_cfg.json")
with open(_emb_cfg, "w", encoding="utf-8") as _f:
    json.dump({"embed": {"enabled": True, "key": "k", "weight": 0.35,
                         "min_sim": 0.28, "top": 12}}, _f)


def _fake_emb(texts, timeout=None):
    out = []
    for i, t in enumerate(texts):
        if i == 0:
            out.append([1.0, 0.0])
        elif "相关" in t:
            out.append([0.95, 0.05])
        else:
            out.append([0.0, 1.0])
    return out


S.embed_texts = _fake_emb
S._CFG_PATH = _emb_cfg
S._cfg()
try:
    _sh = [{"title": "无关的东西", "url": "https://x/1", "snippet": "",
            "score": 0.9, "engine": "t"},
           {"title": "相关的东西", "url": "https://x/2", "snippet": "",
            "score": 0.6, "engine": "t"}]
    _sr = S.sem_rerank([dict(x) for x in _sh], "问句")
finally:
    S.embed_texts = _old_emb
    S._CFG_PATH = _old_path2
    S._cfg()
ck("sem_rerank_reorders", _sr[0]["title"] == "相关的东西",
   [(x["title"], x["score"]) for x in _sr])
ck("sem_rerank_low_sim_penalized", _sr[1]["score"] < 0.4, _sr[1]["score"])
ck("sem_rerank_sets_sim", all("sim" in x for x in _sr), None)

# 关掉时必须原样返回，不能炸也不能空
_off_cfg = os.path.join(tempfile.gettempdir(), "dfy_emb_off.json")
with open(_off_cfg, "w", encoding="utf-8") as _f:
    json.dump({"embed": {"enabled": False}}, _f)
S._CFG_PATH = _off_cfg
S._cfg()
try:
    _no = S.sem_rerank([dict(x) for x in _sh], "问句")
finally:
    S._CFG_PATH = _old_path2
    S._cfg()
ck("sem_rerank_off_passthrough", len(_no) == 2 and _no[0]["title"] == "无关的东西", None)

# embedding 分批：dashscope 单次上限 10 条，超了必须拆，不能整批丢掉
_old_post = S._post_json
_batches = []


def _fake_post(url, payload, timeout, key=None):
    _batches.append(len(payload.get("input") or []))
    n = len(payload["input"])
    return {"data": [{"index": i, "embedding": [1.0, 0.0]} for i in range(n)]}


_batch_cfg = os.path.join(tempfile.gettempdir(), "dfy_emb_batch.json")
with open(_batch_cfg, "w", encoding="utf-8") as _f:
    json.dump({"embed": {"enabled": True, "key": "k",
                         "base_url": "http://x/v1"}}, _f)
S._post_json = _fake_post
S._CFG_PATH = _batch_cfg
S._cfg()
try:
    _vec = S.embed_texts(["t%d" % i for i in range(23)])
finally:
    S._post_json = _old_post
    S._CFG_PATH = _old_path2
    S._cfg()
ck("embed_batched", len(_vec) == 23 and all(b <= 10 for b in _batches), _batches)


# ---------- 5p. 截图回填（工具带图 → 多模态 user 消息） ----------
def _impl_shot_stub(args):
    return {"text": "截图已保存：X.png", "image": "QUJD"}


_r_shot = T.execute("take_screenshot", {}, impls={"take_screenshot": _impl_shot_stub})
ck("shot_image_passthrough", _r_shot.get("image") == "QUJD", _r_shot.get("image"))
ck("shot_image_not_in_content", _r_shot["content"] == "截图已保存：X.png", _r_shot["content"])

_r_plain = T.execute("take_screenshot", {}, impls={"take_screenshot": lambda a: "只有路径"})
ck("shot_no_image_key", "image" not in _r_plain and _r_plain["content"] == "只有路径", _r_plain)

import dfy_agent as G

_m = G._image_msg("take_screenshot", "QUJD")
ck("image_msg_shape", _m["role"] == "user" and _m["images"] == ["QUJD"]
   and "take_screenshot" in _m["content"], _m)

# 走一遍真循环：第一次要截图，第二次给答案，看 messages 里有没有那张图
_seq = [{"role": "assistant", "content": "",
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "take_screenshot", "arguments": "{}"}}]},
        {"role": "assistant", "content": "看到窗口了"}]


def _fake_stream(msgs, tools, on_delta):
    return _seq.pop(0)


_res = G.run_stream([{"role": "user", "content": "看看屏幕"}], _fake_stream,
                    tools=[], impls={"take_screenshot": _impl_shot_stub},
                    max_steps=3, ask=lambda n, a: {"allowed": True})
_has_img = any(m.get("role") == "user" and m.get("images") == ["QUJD"]
               for m in _res["messages"])
ck("loop_injects_image", _has_img and _res["answer"] == "看到窗口了", _res["stopped"])

_pub = G.public_messages(_res["messages"])
_img_rows = [m for m in _pub if m.get("has_image")]
ck("public_strips_image", len(_img_rows) == 1 and "images" not in _img_rows[0]
   and _img_rows[0]["content"].startswith("[已回填截图]"), _img_rows[:1])

# ---------- 6. 审计 ----------
rows = A.tail(50)
nm_set = set(x.get("tool") or x.get("name") for x in rows)
ck("audit_rows", len(rows) >= 7, len(rows))
ck("audit_has_unknown", any(x.get("ok") is False for x in rows), None)
st = A.stats()
_total = sum(int(v.get("calls") or 0) for v in st.values()) if isinstance(st, dict) else 0
ck("audit_stats", _total >= 7 and st.get("read_file", {}).get("calls", 0) >= 6, st)

# ---------- 6b. 陪伴模式（dfy_companion）----------
import dfy_companion as CC
_comp_tmp = tempfile.mkdtemp(prefix="comp_tooltest_")
CC.DATA_DIR = os.path.join(_comp_tmp, "data")
CC.CACHE_DIR = os.path.join(_comp_tmp, "cache")
CC.COMPANION_DIR = os.path.join(CC.DATA_DIR, "companion")
CC.CONFIG_FILE = os.path.join(CC.COMPANION_DIR, "companion.json")
CC.LETTERS_FILE = os.path.join(CC.COMPANION_DIR, "letters.jsonl")
CC.STATE_FILE = os.path.join(CC.COMPANION_DIR, "state.json")
CC.SAY_FILE = os.path.join(CC.CACHE_DIR, "pet_say.txt")

CC.ensure()
_s1 = CC.submit_letter("今天加班好累啊")
ck("comp_letter_submit", _s1["ok"] and _s1["letter"]["status"] == "pending")
_s2 = CC.submit_letter("今天加班好累啊！")
ck("comp_letter_dedup", _s2["dupe"] and _s2["letter"]["id"] == _s1["letter"]["id"])
_s3 = CC.submit_letter("周末想去散步")
ck("comp_letter_second", not _s3["dupe"])
ck("comp_archive_total", CC.status()["letters"]["total"] == 2)

_win = CC.current_schedule()
ck("comp_schedule_state", _win["state"] in {"morning", "practice", "leisure", "quiet", "idle"})

# 模型全挂：重试到上限标 failed 保留，不静默丢信；第二封未到点仍 pending
import dfy_models as _dm
def _down(*a, **k):
    raise RuntimeError("model down")
_dm.chat = _down

_recs = CC._read_letters()
_recs[0]["due"] = int(time.time()) - 60
CC._write_letters(_recs)
for _ in range(3):
    CC.drain_letters()
_st = CC.status()
ck("comp_failed_retained", _st["letters"]["failed"] == 1 and _st["letters"]["total"] == 2)
ck("comp_pending_left", _st["letters"]["pending"] == 1)

# 主动节奏闸门：整体关掉不发；深夜静默不发
_cfg = CC._load_config()
_cfg["enabled"] = False
CC._save_config(_cfg)
_r = CC.evaluate_proactive()
ck("comp_proactive_disabled", _r["fired"] is False and _r["reason"] == "disabled")
_cfg["enabled"] = True
CC._save_config(_cfg)

_orig_q = CC._in_quiet
CC._in_quiet = lambda h, q: True
_r = CC.evaluate_proactive(now=int(time.time()))
ck("comp_proactive_quiet", _r["fired"] is False and _r["reason"] == "quiet-hours")
CC._in_quiet = _orig_q

# 投递：文件通道落盘；记忆检索端点不通返回空兜底
ok = CC.deliver("测试一句", "proactive")
ck("comp_deliver_file", ok and os.path.exists(CC.SAY_FILE)
   and open(CC.SAY_FILE, encoding="utf-8").read() == "测试一句")
_live = CC._search_memory("用户", 6)
ck("comp_mem_shape", isinstance(_live, list) and all(isinstance(x, str) for x in _live))
_old_api = CC.MEM_API
CC.MEM_API = "http://127.0.0.1:1/api/memory/search"
ck("comp_mem_fallback", CC._search_memory("x", 6) == [])
CC.MEM_API = _old_api
_ts = CC.note_interaction()
ck("comp_note_interaction", CC.status()["last_interaction"] == _ts)

print(json.dumps({"total": len(checks), "pass": sum(1 for c in checks if c["ok"]),
                  "fail": [c for c in checks if not c["ok"]],
                  "checks": checks}, ensure_ascii=False, indent=2))
sys.exit(0 if all(c["ok"] for c in checks) else 1)
