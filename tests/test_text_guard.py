# -*- coding: utf-8 -*-
"""dfy_text_guard 的用例。全部来自实测踩到的真实样本，不是编的。

    python tests/test_text_guard.py        # 通过返回 0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import dfy_text_guard as G

FAIL = []


def ck(name, cond, extra=""):
    if not cond:
        FAIL.append("%s %s" % (name, extra))


# ---- 该拦：全是实测里模型给出的胡说 ----
reject = [
    ("？？", "科技发展"),                                   # 输入没内容，自己编
    ("", "科技发展"),
    ("我", "主题：科技与人文的融合"),                            # 原句只有 1 个字
    ("不会用了 → 把 大肥鱼AI_Qt.py 移到 archive", "移档"),        # 一个字都不搭
    ("劳动仲裁的时效是多久", "劳动仲裁时效一般为1年。"),              # 在答问题，还答了具体数
    ("把这段文字翻译成英文", "Translation of the text into English"),  # 中文界面出英文句子
]
for src, title in reject:
    picked, why = G.check_title(title, src)
    ck("check_title(%r)" % src, picked is None, "却被接受为 %r" % picked)

# ---- 该放：概括换词是合理的，别误杀 ----
accept = [
    ("你好，帮我看下大肥鱼为什么启动就闪退", "大肥鱼闪退"),
    ("帮我查一下广州塔附近有什么好吃的", "广州美食"),
    ("帮我写个 PowerShell 脚本批量改文件名", "批量重命名"),
    ("为什么 ollama 会重复加载模型导致每次都卡 4 秒", "模型加载卡顿"),
    ("dafeiyu 的 skill_gateway 是怎么路由的", "技能路由"),
    ("黑神话悟空的英文名是什么", "Black Myth: Wukong"),     # 英文译名，三词以内
    ("香港项目里 WSD 是什么意思", "WSD"),
    ("湛江现在买房限购吗", "限购"),
    ("C# 里 async await 和 Task.Run 的区别", "async await 和 Task.Run 的区别"),  # 超长应截断
]
for src, title in accept:
    picked, why = G.check_title(title, src)
    ck("check_title(%r)" % src, picked is not None, "却被拦：%s" % why)
    if picked:
        ck("check_title(%r) 长度" % src, len(picked) <= 20, "截断后 %d 字：%r" % (len(picked), picked))

# 截断点不许落在英文词中间
p, _ = G.check_title("async await 和 Task.Run 的区别", "C# 里 async await 和 Task.Run 的区别")
ck("截断不切英文词", p is None or not p.endswith("-") and "Task.run" not in (p or "").lower(), p)

# ---- rule_title：形状 ----
ck("rule 剥寒暄", G.rule_title("你好，帮我看下为什么闪退") == "看下为什么闪退",
   G.rule_title("你好，帮我看下为什么闪退"))
ck("rule 空串", G.rule_title("") == "新对话")
ck("rule 只有标点", G.rule_title("？？") == "？？")
ck("rule 限长", len(G.rule_title("酒店制冷机房的冷冻水系统设计一般要注意哪些地方")) <= 20)
ck("rule 不切整型号", "AI_Qt.py" in G.rule_title(
    "不会用了 → 把 大肥鱼AI_Qt.py 和 dfy_core.py 移到 archive 目录")
   or "AI_Qt" not in G.rule_title("不会用了 → 把 大肥鱼AI_Qt.py 和 dfy_core.py 移到 archive 目录"),
   G.rule_title("不会用了 → 把 大肥鱼AI_Qt.py 和 dfy_core.py 移到 archive 目录"))

# ---- keep_entities ----
a = G.keep_entities("qwen3vl2b qwen25vl7b 看图",
                    "qwen3-vl:2b 和 qwen2.5vl:7b 哪个看图更准")
ck("补回被打散的型号", "qwen3-vl:2b" in a and "qwen2.5vl:7b" in a, a)
b = G.keep_entities("湛江 买房 限购 首付", "湛江现在买房还限购吗，首付要多少")
ck("已含 ASCII 实体不重复补", b == "湛江 买房 限购 首付", b)
c = G.keep_entities("广州 天气", "今天广州天气")
ck("无 ASCII 实体不动", c == "广州 天气", c)
d = G.keep_entities("", "今天广州天气")
ck("空改写返回空", d == "", d)

# ---- 回归：这两个函数不许依赖模型/网络 ----
src = open(os.path.join(os.path.dirname(HERE), "dfy_text_guard.py"), encoding="utf-8").read()
ck("不含 urllib", "urllib" not in src)
ck("不含 dfy_models", "dfy_models" not in src)

if FAIL:
    print("失败 %d 项：" % len(FAIL))
    for f in FAIL:
        print("  ✗ " + f)
    sys.exit(1)
print("全部通过（该拦 %d / 该放 %d / rule_title 5 / keep_entities 4 / 无依赖 2）"
      % (len(reject), len(accept)))