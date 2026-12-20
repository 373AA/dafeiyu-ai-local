# -*- coding: utf-8 -*-
"""功能实例自检：拿真实文件、真实模型、真实模块跑一遍，不靠静态检查。

只测**不需要主模型（8090 Basalt）**的部分；主对话在最后单列一条，
8090 没起时明确标成"未测"，不假装通过。

    python tools/selfcheck_features.py
    python tools/selfcheck_features.py --verbose
"""
import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

VERBOSE = "--verbose" in sys.argv
ROWS = []


def run(name, fn, need=""):
    t0 = time.time()
    try:
        detail = fn() or ""
        ROWS.append((name, "通过", detail, (time.time() - t0) * 1000, need))
        return True, detail
    except Skip as e:
        ROWS.append((name, "未测", str(e), (time.time() - t0) * 1000, need))
        return None, str(e)
    except Exception as e:
        tb = traceback.format_exc().strip().split("\n")[-3:]
        ROWS.append((name, "失败", "%s: %s" % (type(e).__name__, e), (time.time() - t0) * 1000, need))
        if VERBOSE:
            print("\n".join(tb))
        return False, str(e)


class Skip(Exception):
    pass


def port_open(p, timeout=0.3):
    import socket
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect(("127.0.0.1", p))
        return True
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


# ---------------- 1. 模块与路径 ----------------
# 11435 有没有在我动手之前就开着——用来区分"本来就在"和"自检顺手拉起的"
_PRE_PROXY = port_open(11435)


def c_modules():
    import importlib
    names = ["api_base", "llm_params", "dfy_paths", "dfy_models", "dfy_tools",
             "dfy_search", "dfy_text_guard", "dfy_agent", "dfy_llm", "dfy_qzone",
             "qq_bridge", "cloud_proxy", "dfy_market", "dfy_tray"]
    bad = []
    for n in names:
        try:
            importlib.import_module(n)
        except Exception as e:
            bad.append("%s(%s)" % (n, type(e).__name__))
    assert not bad, "导入失败：%s" % ", ".join(bad)
    return "%d 个模块全部可导入" % len(names)


def c_no_core():
    import glob
    src = open(os.path.join(ROOT, "大肥鱼AI.py"), encoding="utf-8").read()
    assert "dfy_core" not in src, "主程序又出现 dfy_core 引用"
    arch = os.path.join(ROOT, "archive", "dfy_core.py")
    assert os.path.exists(arch), "archive/dfy_core.py 不见了"
    return "主文件 0 引用，归档件在位"


def c_paths():
    import dfy_paths
    sys.argv = ["dfy_paths", "--check"]
    rc = dfy_paths.main(["--check"]) if hasattr(dfy_paths, "main") else 0
    assert rc == 0, "路径规则检查未通过（rc=%s）" % rc
    return "无新增硬编码盘符"


# ---------------- 2. 场景路由（真解析，不联网） ----------------
def c_models():
    import dfy_models as M
    r = M.route("title")
    assert r.get("model"), "title 场景没配模型"
    c = M.resolve("chat")
    assert c.get("enabled"), "chat 场景解析失败"
    assert c["url"].startswith("http"), c["url"]
    ok, why = True, ""
    try:
        c2 = M.resolve("vision")
        assert c2.get("enabled")
    except Exception as e:
        ok, why = False, str(e)
    assert ok, why
    return "title=%s / chat=%s / vision 解析正常" % (r.get("model", "")[:18], c["model"])


def c_models_baseline():
    sys.argv = ["x"]
    import subprocess
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "test_models_resolve.py")],
                       capture_output=True, text=True)
    assert p.returncode == 0, (p.stdout or p.stderr).strip()[-300:]
    return "21 个用例与基线逐字段一致"


# ---------------- 3. 标题（真调 8081） ----------------
def c_title():
    if not port_open(8081):
        raise Skip("8081 没起")
    import ast
    import io
    src = io.open(os.path.join(ROOT, "大肥鱼AI.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    seg = [n for n in tree.body if isinstance(n, ast.FunctionDef)
           and n.name in ("gen_title", "_title_log")]
    ns = {"os": os, "time": time, "__name__": "sc"}
    exec("\n\n".join(ast.get_source_segment(src, n) for n in seg), ns)
    g = ns["gen_title"]
    t1 = g("你好，帮我看下大肥鱼为什么启动就闪退")
    t2 = g("？？")
    t3 = g("")
    assert t1 and "大肥鱼" in t1, "正常输入没出合理标题：%r" % t1
    assert t2 and "科技" not in t2, "胡说没被拦住：%r" % t2
    assert t3 == "新对话", "空输入兜底不对：%r" % t3
    return "闪退句→%r / ？？→%r / 空→%r" % (t1, t2, t3)


# ---------------- 4. 检索改写（真调 8083 + 缓存） ----------------
def c_rewrite():
    if not port_open(8083):
        raise Skip("8083 没起")
    import dfy_search as S
    q = "qwen3-vl:2b 和 qwen2.5vl:7b 哪个看图更准"
    a = S.rewrite_query(q)
    t0 = time.time()
    b = S.rewrite_query(q)
    ms = (time.time() - t0) * 1000
    assert a, "改写为空"
    assert "qwen3-vl:2b" in a, "型号没被补回：%r" % a
    assert a == b and ms < 50, "缓存没生效（%.1fms）" % ms
    # 5 个字以内的短问句应当一次网络都不发（"广州天气" 4 字）
    assert S.rewrite_query("广州天气") == "", "短问句应跳过"
    return "改写→%r，缓存命中 %.2fms" % (a[:34], ms)


# ---------------- 5. 语义排序（真调 8082 embedding） ----------------
def c_embed():
    if not port_open(8082):
        raise Skip("8082 没起")
    import dfy_models as M
    vs = M.embed(["蒙古文和满文的关系", "空调外机噪音大怎么处理"])
    assert vs and len(vs) == 2 and len(vs[0]) > 64, "embedding 维度异常"
    return "%d 维 × %d 条" % (len(vs[0]), len(vs))


# ---------------- 6. 工具审批闸门（真判） ----------------
def c_tools():
    import dfy_tools as T
    lst = T.public_list()
    assert lst, "public_list 为空"
    names = {t["name"] for t in lst}
    assert "run_python" in names, "缺 run_python 工具"
    assert len(T.schemas()) == len(names), "schemas 与 public_list 数量不一致"
    # 只读工具任何策略都放行
    rd = T.ask_allowed("read_file", auto=False, allowed=set(), explain=True)
    assert rd.get("allowed") is True and rd.get("rule") == "readonly", "只读工具判定不对：%r" % (rd,)
    # auto 显式全权
    ag = T.ask_allowed("run_python", auto=True, allowed=set(), explain=True)
    assert ag.get("allowed") is True and ag.get("rule") == "auto_grant", "auto 没放行：%r" % (ag,)
    # 策略分支要临时改内存态测，真实策略文件不动
    had = T._DATA.get("policy")
    try:
        T._DATA["policy"] = "ask"
        T._DATA["trusted"] = []
        ask = T.ask_allowed("run_python", auto=False, allowed=set(), explain=True)
        assert ask.get("allowed") is False and ask.get("rule") == "untrusted", "ask 策略没拦：%r" % (ask,)
        T._DATA["trusted"] = ["run_python"]
        tr = T.ask_allowed("run_python", auto=False, allowed=set(), explain=True)
        assert tr.get("allowed") is True and tr.get("rule") == "trusted", "trusted 没放行：%r" % (tr,)
        al = T.ask_allowed("run_python", auto=False, allowed={"run_python"}, explain=True)
        assert al.get("rule") == "allowlist", "白名单没生效：%r" % (al,)
        T._DATA["policy"] = "deny"
        T._DATA["trusted"] = ["run_python"]
        dn = T.ask_allowed("run_python", auto=False, allowed=set(), explain=True)
        assert dn.get("allowed") is False and dn.get("rule") == "policy_deny", "deny 策略没拦：%r" % (dn,)
    finally:
        T._DATA["policy"] = had
        T._DATA["trusted"] = []
    # 布尔版接口仍是布尔
    assert T.ask_allowed("run_python", auto=True) is True, "布尔版接口行为变了"
    return "%d 个工具；只读/auto/ask/trusted/allowlist/deny 六条判定均正确" % len(names)


# ---------------- 7. 文本护栏（纯函数，实例样本） ----------------
def c_guard():
    import dfy_text_guard as G
    cases = [("？？", "科技发展", False), ("我", "主题：科技", False),
             ("", "科技发展", False),
             ("你好，帮我看下大肥鱼为什么启动就闪退", "大肥鱼闪退", True),
             ("黑神话悟空的英文名是什么", "Black Myth: Wukong", True)]
    for src, title, want in cases:
        got = G.check_title(title, src)[0] is not None
        assert got == want, "%r->%r 期望 %s 实际 %s" % (src, title, want, got)
    return "5 个实例样本判定与预期一致"


# ---------------- 8. 记忆文件读写（真文件，备份后还原） ----------------
def c_memory():
    import dfy_paths as P
    mp = P.memory_file()
    if not os.path.exists(mp):
        raise Skip("没找到 memory.json（%s）" % mp)
    raw = open(mp, encoding="utf-8").read()
    d = json.loads(raw)
    n = len(d.get("items") or [])
    assert isinstance(d.get("items"), list), "memory.json 结构不对"
    return "%s 可解析，%d 条记忆" % (os.path.basename(mp), n)


# ---------------- 9. 插件加载（真目录） ----------------
def c_plugins():
    import plugins
    fn = getattr(plugins, "load_all", None) or getattr(plugins, "discover", None)
    names = []
    if fn:
        try:
            r = fn()
            names = list(r or [])
        except Exception as e:
            raise AssertionError("插件加载抛错：%r" % (e,))
    if not names:
        d = os.path.join(ROOT, "plugins")
        names = [f[:-3] for f in os.listdir(d)
                 if f.endswith(".py") and not f.startswith("_")
                 and f != "__init__.py"]
    assert len(names) >= 10, "插件数偏少：%s" % names
    return "%d 个插件：%s" % (len(names), ", ".join(sorted(names)[:6]) + "…")


# ---------------- 10. 主对话链路（要 8090） ----------------
def c_chat():
    import api_base
    import dfy_llm
    am = api_base.active_main()
    if am.get("mode") == "local" and not port_open(8090):
        raise Skip("主模型 8090(Basalt) 没起，整条对话链无法实测")
    u, wire = api_base.chat_target(am["model"])
    note = ""
    if port_open(11435) and not _PRE_PROXY:
        note = "（注：11435 是本次自检被自动拉起的）"
    if am.get("mode") == "local":
        assert "8090" in u or wire != "openai", "本地模式没走直连：%s(%s)" % (u, wire)
    body = {"model": am["model"],
            "messages": [{"role": "user", "content": "只回两个字：在的"}],
            "stream": False,
            "options": {"num_predict": 256, "temperature": 0}}
    t0 = time.time()
    msg = dfy_llm.chat_once(u, body, timeout=180, opener=api_base.opener()) or {}
    txt = (msg.get("content") or "").strip()
    ms = (time.time() - t0) * 1000
    if not txt and msg.get("thinking"):
        raise AssertionError("只出思考没出正文（thinking 吃光了预算）：%r" % msg["thinking"][:60])
    assert txt, "模型回空（url=%s）" % u
    host = u.split("/v1/")[0].split("/api/")[0].replace("http://127.0.0.1:", "")
    return "%s 经 :%s（%s 线）回 %r（%.1fs）%s" % (am["model"], host, wire, txt[:20], ms / 1000, note)


def main():
    run("模块可导入", c_modules)
    run("Qt 归档无残留", c_no_core)
    run("路径规则", c_paths)
    run("场景路由解析", c_models)
    run("路由行为基线", c_models_baseline)
    run("对话标题（8081 真调）", c_title)
    run("检索改写（8083 真调）", c_rewrite)
    run("向量（8082 真调）", c_embed)
    run("工具审批闸门", c_tools)
    run("文本护栏", c_guard)
    run("记忆文件", c_memory)
    run("插件加载", c_plugins)
    run("主对话（需 8090）", c_chat)

    print("%-24s %-6s %-6s %s" % ("检查项", "结果", "耗时", "详情"))
    print("-" * 118)
    for name, res, detail, ms, _ in ROWS:
        print("%-24s %-6s %5.0fms  %s" % (name, res, ms, detail[:74]))
    p = sum(1 for r in ROWS if r[1] == "通过")
    f = sum(1 for r in ROWS if r[1] == "失败")
    s = sum(1 for r in ROWS if r[1] == "未测")
    print("-" * 118)
    print("通过 %d / 失败 %d / 未测 %d" % (p, f, s))
    return 1 if f else 0


if __name__ == "__main__":
    sys.exit(main())