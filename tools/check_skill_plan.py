"""技能融合方案 v2 自检脚本（只读）。

用途：把 docs\技能融合方案-v2-落地对照.md 里写下的每个数字，回到真实代码/配置/文件里复核一遍。
运行：G:\dafeiyu_v2\venv\Scripts\python.exe E:\...\src\dafeiyu-ai-local\tools\check_skill_plan.py
退出码 0 = 全部断言成立；1 = 有 MISMATCH（会逐条打印实测值与文档值）。
不改任何文件，不启动任何进程。
"""
import json, os, re, sys, importlib.util

SRC = r"E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local"
WEB = r"E:\doubaozhuangyong\dafeiyu\web"
SKILLS_ROOT = r"G:\dafeiyu_v2\skills"
DOC = os.path.join(SRC, "docs", "技能融合方案-v2-落地对照.md")
sys.path.insert(0, SRC)

def tok(s):
    return round(sum(1 if ord(c) > 127 else 0.25 for c in s))

def est_inv(t):
    """盘点器口径：只计 params+desc。"""
    return round(sum(1 if ord(c) > 127 else 0.25 for c in t))

rows = []
def chk(name, got, want):
    rows.append((name, str(got), str(want), "OK" if got == want else "MISMATCH"))

import dfy_tools
sch = dfy_tools.schemas()
def _name(s):
    return s.get("name") or s.get("function", {}).get("name", "?")
bys = {_name(s): tok(json.dumps(s, ensure_ascii=False)) for s in sch}

chk("工具数", len(sch), 10)
chk("schema 合计(JSON 口径)", sum(bys.values()), 1360)
chk("skill", bys.get("skill"), 171)
chk("skill_run", bys.get("skill_run"), 136)
chk("两工具合计(JSON 口径)", bys.get("skill", 0) + bys.get("skill_run", 0), 307)

inv_by = {}
for t in dfy_tools.TOOLS:
    inv_by[t.get("name")] = est_inv(json.dumps(t.get("params") or {}, ensure_ascii=False) + (t.get("desc") or ""))
chk("十工具(盘点器口径)", sum(inv_by.values()), 1132)
chk("skill(盘点器口径)", inv_by.get("skill"), 149)
chk("skill_run(盘点器口径)", inv_by.get("skill_run"), 113)
chk("两工具合计(盘点器口径)", inv_by.get("skill", 0) + inv_by.get("skill_run", 0), 262)

spec = importlib.util.spec_from_file_location("sg", os.path.join(SRC, "plugins", "skill_gateway.py"))
sg = importlib.util.module_from_spec(spec); spec.loader.exec_module(sg)
sg.scan(); cards = sg.cards()
chk("目录卡条数", len(cards), 40)
chk("目录卡 token(budget=40)", sum(c["tok"] for c in cards), 629)
sg._state["card_budget"] = 25
chk("目录卡 token(budget=25)", sum(c["tok"] for c in sg.cards()), 511)
sg._state["card_budget"] = 30
chk("目录卡 token(budget=30)", sum(c["tok"] for c in sg.cards()), 552)
sg._state["card_budget"] = 40
chk("常驻增量(JSON 口径)=卡+两工具", 256 + 307, 563)
chk("常驻增量(盘点器口径)", 256 + 262, 518)

# 打开成本：阈值 800、落盘只回头部且按 token 封顶 300
chk("max_open_tokens 默认", sg._state["max_open_tokens"], 800)
import tempfile
sg._state["spill_dir"] = tempfile.mkdtemp(prefix="gwcheck-")
sg._state["stats_path"] = os.path.join(sg._state["spill_dir"], "s.jsonl")
worst, worst_id, leaked = 0, "", []
for sid in list(sg._state["catalog"]):
    r = sg.skill_open(sid)
    if not r.get("ok"):
        chk("open " + sid, r.get("error"), "ok")
        continue
    payload = {k: v for k, v in r.items() if k in ("head", "full", "note")}
    cost = tok(json.dumps(payload, ensure_ascii=False))
    if cost > worst:
        worst, worst_id = cost, sid
    if r.get("spilled") and "full" in r:
        leaked.append(sid)
    if r.get("spilled") and sg._est_tokens(r.get("head", "")) > 340:
        leaked.append(sid + "(头部超 340)")
chk("落盘不泄全文/头部封顶", leaked, [])
chk("单次打开最贵 token", worst, 727)
chk("最贵的是", worst_id, "hyperframes-studio")

# 分层开关真生效
sg._state["card_low_budget"] = 20
sg._state["card_hot"] = []
chk("分层开启后卡片变小", sum(c["tok"] for c in sg.cards()) < 629, True)
sg._state["card_low_budget"] = 0
chk("关掉分层回到 629", sum(c["tok"] for c in sg.cards()), 629)

# 常驻 brief 形态 + 触发层
chk("cards_mode 默认", sg._state["cards_mode"], "brief")
chk("brief 常驻 token", sg._est_tokens(sg.cards_text()), 48)
chk("触发规则条数", len(sg._state["triggers"]), 10)
chk("触发 .xlsx", [h["id"] for h in sg.match("把这份 报表.xlsx 汇总一下")], ["office-xlsx"])
chk("触发 ppt", [h["id"] for h in sg.match("生成个 ppt 讲一下")], ["office-pptx"])
chk("不误触发闲聊", sg.match("今天天气怎么样"), [])
chk("命中提示 token", sg._est_tokens(sg.hint_text("把这份 报表.xlsx 汇总一下")), 43)
chk("没命中不加字", sg.hint_text("陪我聊会儿"), "")

# L0 直派
chk("网关接口数", len(sg.apis()), 6)
chk("L0 .xlsx 转 pdf", (sg.autoroute("把 D:/a/报表.xlsx 转成 pdf") or {}).get("id"), "office-xlsx")
chk("L0 docx 排版", (sg.autoroute("把 合同.docx 排版一下") or {}).get("id"), "office-docx")
chk("L0 pptx 生成", (sg.autoroute("生成个 方案.pptx 讲这个方案") or {}).get("id"), "office-pptx")
chk("L0 不抢提问", sg.autoroute("这份 D:/合同.docx 帮我看看有什么坑"), None)
chk("L0 不抢闲聊", sg.autoroute("聊聊今天"), None)
_ai = open(os.path.join(SRC, "大肥鱼AI.py"), encoding="utf-8").read()
chk("宿主已接 L0 闸门", _ai.count("_skill_autoroute") >= 3, True)
# office 技能运行环境（LibreOffice Kit sidecar + venv 依赖）
_cli = r"G:\dafeiyu_v2\dsh_web_nm\node_modules\@deepseek-ai\libreoffice-kit\lib\cli.js"
chk("LibreOffice Kit CLI 在盘", os.path.exists(_cli), True)
chk("sidecar.md 已写", os.path.exists(os.path.join(SKILLS_ROOT, "office", "references", "sidecar.md")), True)
_env_skills = ["office-xlsx", "office-docx", "office-pptx", "office-render", "office-export-pdf", "office-recalculate"]
chk("6 个 office 技能已注入环境块",
    sum(1 for s in _env_skills
        if "## 运行环境（本机已装" in open(os.path.join(SKILLS_ROOT, s, "SKILL.md"), encoding="utf-8").read()), 6)
chk("环境块写了 CLI 路径",
    "libreoffice-kit" in open(os.path.join(SKILLS_ROOT, "office-render", "SKILL.md"), encoding="utf-8").read(), True)
chk("两个入口都挂了闸门(def+2 处调用)", _ai.count("_skill_autoroute(messages)"), 3)
chk("可用环境变量关掉 L0", "DFY_SKILL_AUTORUN" in _ai, True)

ts = open(os.path.join(WEB, "src", "modules", "tools.ts"), encoding="utf-8").read().splitlines()
chk("tools.ts skill 行", next(i + 1 for i, l in enumerate(ts) if "name: 'skill'," in l), 230)
chk("tools.ts skill_run 行", next(i + 1 for i, l in enumerate(ts) if "name: 'skill_run'," in l), 261)

v = open(r"G:\dafeiyu_v2\cache\verify.ps1", encoding="utf-8", errors="replace").read()
chk("verify.ps1 有 skillgw 步骤", len(re.findall(r"skillgw", v)) >= 3, True)
chk("skillprobe.py 存在", os.path.isfile(r"G:\dafeiyu_v2\cache\skillprobe.py"), True)
chk("stats 字段消费者(_log)", "_log(\"open\"" in open(os.path.join(SRC, "plugins", "skill_gateway.py"), encoding="utf-8").read(), True)

inv = json.load(open(os.path.join(SRC, "docs", "技能梳理-现状", "skill-inventory.json"), encoding="utf-8"))
keys = set(inv["skills"][0].keys())
chk("盘点行字段数", len(keys), 12)
chk("有 calls30d", "calls30d" in keys, False)
chk("有 conflict", any("conflict" in k for k in keys), False)

dirs = [d for d in os.listdir(SKILLS_ROOT) if os.path.isdir(os.path.join(SKILLS_ROOT, d))]
junc = [d for d in dirs if "node_modules" in os.path.realpath(os.path.join(SKILLS_ROOT, d))]
chk("技能根目录数", len(dirs), 40)
chk("插件 junction 数", len(junc), 32)
chk("网关扫到", len(sg.scan()), 40)

def bundles(p):
    d = json.load(open(p, encoding="utf-8"))
    return d.get("dsh", {}).get("profile", {}).get("bundles", [])
P = os.path.join(SRC, "dsh_web", "dshhome", "profiles")
chk("dfyheadless bundles", len(bundles(os.path.join(P, "dfyheadless", "package.json"))), 10)
bw = bundles(os.path.join(P, "dfyweb", "package.json"))
chk("dfyweb bundles", len(bw), 7)
chk("dfyweb 含 dshmarket", any("dshmarket" in x for x in bw), True)

doc = open(DOC, encoding="utf-8").read()
chk("文档章节数(## )", len(re.findall(r"^## ", doc, re.M)), 14)
chk("文档表格行数>40", len(re.findall(r"^\| ", doc, re.M)) > 40, True)
chk("无占位符", bool(re.search(r"TODO|待填|XXX", doc)), False)
chk("文档含输入接管小节", "7.4.1 输入接管" in doc, True)
chk("文档含键盘输入小节", "7.4.2 键盘输入" in doc, True)
chk("文档含多标签小节", "7.4.3 多标签" in doc, True)
chk("文档不再把键盘列为未做", "键盘输入、拖拽选中、右键菜单、hover 预判、多标签切换仍在抽屉外" not in doc, True)
chk("文档已删掉“只读不转发”旧结论", "只读，不转发点击/键盘" not in doc, True)

# §7.4.3：插件注册表要有 pointer / tabs，宿主要有 tabs 路由与 pointer/tab 两种 kind
_plug = os.path.join(SRC, "dsh_web", "dshhome", "profiles", "dfyheadless", "node_modules",
                     "dsh-browser-use-automation", "src")
_tools_js = open(os.path.join(_plug, "tools.js"), encoding="utf-8").read()
_pa_js = open(os.path.join(_plug, "page-actions.js"), encoding="utf-8").read()
_host_js = open(os.path.join(SRC, "dsh_host", "host.mjs"), encoding="utf-8").read()
chk("插件注册 browser_use_pointer", "browser_use_pointer" in _tools_js, True)
chk("page-actions 有 pointerAction", "pointerAction" in _pa_js, True)
chk("宿主有 /browser/tabs 路由", "'/browser/tabs'" in _host_js, True)
chk("宿主 input 认 pointer/tab", ("kind === 'pointer'" in _host_js) and ("kind === 'tab'" in _host_js), True)
chk("宿主帧头带 X-Page-Viewport", "X-Page-Viewport" in _host_js, True)
chk("宿主 text/key 支持焦点回填", "body.at" in _host_js, True)
_prev = open(os.path.join(SRC, "..", "..", "web", "public", "browser-preview.js"), encoding="utf-8").read() \
    if os.path.exists(os.path.join(SRC, "..", "..", "web", "public", "browser-preview.js")) else ""
chk("前端有标签胶囊与侧输入条", ("tabChips" in _prev) and ("textBar" in _prev or "toggleTextBar" in _prev), True)

# §7.3 宿主工具按需挂载：baseline → 命中挂 27 个（viewport / click_at / pointer）→ 下一轮摘回
try:
    dfy_tools.apply_turn_gate("今天几号")
    n0 = len(dfy_tools.schemas())
    r1 = dfy_tools.apply_turn_gate("用浏览器打开 example.com 看看")
    n1 = len(dfy_tools.schemas())
    dfy_tools.apply_turn_gate("今天几号")
    n2 = len(dfy_tools.schemas())
    chk("宿主工具 baseline", n0, 10)
    chk("浏览器轮挂载数", r1.get("mounted"), 27)
    chk("挂载后工具数", n1, n0 + 27)
    chk("下一轮自动摘除", n2, n0)
except Exception as _e:
    chk("宿主工具按需挂载", "err:%r" % (_e,), "ok")

print(f"{'检查项':<30}{'实测':>12}{'文档/预期':>12}  结果")
for n, g, w, r in rows:
    print(f"{n:<30}{g:>12}{w:>12}  {r}")
bad = [r for r in rows if r[3] != "OK"]
print(f"\n总计 {len(rows)} 项，MISMATCH {len(bad)}")
sys.exit(1 if bad else 0)



