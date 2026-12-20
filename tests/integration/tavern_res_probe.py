# -*- coding: utf-8 -*-
"""tavern-res 外置功能探针：扫描/触发/打开成本/确定性 handler 全链路（不启动主程序）。"""
import importlib.util, io, json, os, sys, tempfile

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
sys.path.insert(0, SRC)
import dfy_tavern_res as tr

spec = importlib.util.spec_from_file_location("sg", os.path.join(SRC, "plugins", "skill_gateway.py"))
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)
gw._state["stats_path"] = os.path.join(tempfile.gettempdir(), "tavernres-probe-stats.jsonl")

cat = gw.scan()
fail = []
if "tavern-res" not in cat:
    fail.append("scan 没扫到 tavern-res")
m = cat.get("tavern-res") or {}
print("scanned=%d  tavern-res tok_full=%s when=%s" % (len(cat), m.get("tok_full"), (m.get("when") or "")[:50]))

# 打开成本
r = gw.skill_open("tavern-res")
if not r.get("ok"):
    fail.append("skill_open 失败：%s" % r)
else:
    cost = gw._est_tokens(json.dumps({k: v for k, v in r.items() if k in ("head", "full", "note")}, ensure_ascii=False))
    print("open ok spilled=%s tok_full=%s payload_tok≈%d" % (r.get("spilled"), r.get("tok_full"), cost))
    if r.get("spilled"):
        fail.append("SKILL.md 超过 800 token 被落盘了")
    if cost > 800:
        fail.append("open payload %d token > 800" % cost)

# 触发
cases = [("SillyTavern 帮我找下这类资源网站", "tavern-res", True),
         ("帮我找酒馆预设网站", "tavern-res", True),
         ("酒馆角色卡网站有哪些", "tavern-res", True),
         ("酒馆破限预设哪里下", "tavern-res", True),
         ("SillyTavern 怎么装扩展", "tavern-res", True),
         ("今天天气怎么样", "tavern-res", False),
         ("陪我聊会儿", "tavern-res", False),
         ("把 G:/x/某小说.txt 做成 10 张角色卡", "tavern-res", False)]
for text, sid, want in cases:
    ids = [h["id"] for h in gw.match(text)]
    got = sid in ids
    print("match %-38s -> %s" % (text, ids or "无"))
    if got != want:
        fail.append("触发不符：%r → %s（期望含 %s=%s）" % (text, ids, sid, want))
# 小说转角色卡不能被抢
ids = [h["id"] for h in gw.match("把 G:/x/某小说.txt 做成 10 张角色卡")]
if "tavern-res" in ids:
    fail.append("tavern-res 抢了小说转角色卡的活")

# 确定性 handler 全链路
gw.set_handler("tavern-res", lambda task: tr.skill_task(task))
for task, want in (("找预设网站", "tavernpreset.com"),
                   ("Chub", "chub.ai/characters"),
                   ("全部", "角色卡站"),
                   ("今天天气怎么样", "没匹配到")):
    out = gw.skill_run("tavern-res", task)
    txt = out.get("summary", "")
    print("skill_run(%r) ok=%s handler=%s tok=%s" % (task, out.get("ok"), out.get("handler"), out.get("tok")))
    if not out.get("handler") or not out.get("ok"):
        fail.append("skill_run 失败：%r → %s" % (task, out))
    if want not in txt:
        fail.append("skill_run 内容不符：%r 不含 %r → %r" % (task, want, txt))
    if out.get("truncated"):
        fail.append("skill_run %r 被截断（超过 800 字/5行）" % task)

print("TAVERN-RES %s" % ("FAIL" if fail else "PASS"))
for f in fail:
    print("  FAIL " + f)
sys.exit(1 if fail else 0)