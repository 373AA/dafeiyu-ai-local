# -*- coding: utf-8 -*-
"""检索词改写：现在（8083 Qwen3-4B）到底有没有帮上忙？

判断改写好坏只看一件事：**原句里的实体有没有被弄丢**。
「湛江现在买房限购吗」改写成「限购」——丢了地名，召回必然歪；
「Revit 2027 API 变动」改写成「API 变化」——丢了版本号和产品名，同理。

指标（能自动算的部分）：
    kept   原句里的英文词/数字/型号，改写后还在几个
    lost   被弄丢的实体（这个数越大，改写越有害）
    ms     这一条改写花的时间

用法：
    python tools/eval_rewrite.py
    python tools/eval_rewrite.py --no-model     # 只看现有的跳过规则命中率
"""
import io
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

# 口语长句（改写该帮上忙）+ 已经是检索式（改写不该碰）+ 实体密集（改写容易闯祸）
SAMPLES = [
    "我最近想了解一下英国那边关于中国的报道有什么新消息",
    "帮我看下大肥鱼这个程序为什么一启动就闪退，日志里也没写什么",
    "酒店制冷机房的冷冻水系统设计一般要注意哪些地方",
    "湛江现在买房还限购吗，首付要多少",
    "心率 120 需要马上就医吗",
    "海信智省电 Ultra+ 的功耗到底多少",
    "Revit 2027 API 变动",
    "Revit API 里怎么批量改管道参数",
    "llama.cpp CUDA 编译 nmake 报错",
    "qwen3-vl:2b 和 qwen2.5vl:7b 哪个看图更准",
    "香港项目 WSD 术语是什么意思",
    "GTA5 存档文件夹在哪",
    "蒙脱石散和左氧氟沙星能一起吃吗",
    "等额本息和等额本金哪个更划算",
    "PowerShell 批量重命名 正则",
    "帮我写个脚本，把 D 盘里所有 jpg 按日期改名",
    "无畏契约奶妈冰球机制",
    "今天广州天气",
    "厄尔尼诺对广东冬天影响",
    "deepseek v3 和 qwen3 32b 推理能力对比",
]

ASCII = re.compile(r"[A-Za-z][A-Za-z0-9_.\-:+]*|\d+(?:\.\d+)?")


def entities(q):
    """原句里必须保住的东西：英文词、版本号、型号、数字。"""
    out = []
    for m in ASCII.findall(q or ""):
        t = m.strip(".-_:+")
        if len(t) >= 2 and t.lower() not in ("ai",):
            out.append(t)
    return out


def rule_skip(q):
    """现在代码里已经有的两条跳过规则（dfy_search.rewrite_query 里）。"""
    q = (q or "").strip()
    if len(q) < 6:
        return "很短"
    parts = [p for p in re.split(r"\s+", q) if p]
    if len(parts) >= 2 and len(q) <= 16:
        return "已是检索式"
    return ""


def call_rewrite(q, timeout=20):
    import dfy_models as _dm
    prompt = (
        "把用户问题改写成搜索引擎关键词，输出 2-5 个词，空格分隔。"
        "只用原句里的实体和动作，不要加同义词，不要加「新闻」「资讯」「最新」这类泛词，"
        "**专有名词要整词保留，不要拆开**（「ai大模型」不能拆成「ai 大模型」，"
        "「SpringBoot」不能拆成「Spring Boot」），"
        "不要解释，不要引号。直接输出关键词：\n"
    )
    t0 = time.time()
    out = _dm.chat("rewrite", [{"role": "user", "content": prompt + q}],
                   timeout=timeout) or ""
    return out.strip(), time.time() - t0


def main(argv):
    use_model = "--no-model" not in argv
    rows = []
    for q in SAMPLES:
        skip = rule_skip(q)
        rw, ms = "", None
        if use_model:
            try:
                rw, ms = call_rewrite(q)
            except Exception as e:
                rw = "<失败:%s>" % type(e).__name__
        ents = entities(q)
        kept = [e for e in ents if rw and e.lower() in rw.lower()]
        lost = [e for e in ents if e not in kept]
        rows.append((q, skip, rw, kept, lost, ms))

    print("%-46s | %-10s | %-24s | 实体 | 耗时" % ("原句", "现有跳过", "改写结果"))
    print("-" * 118)
    for q, skip, rw, kept, lost, ms in rows:
        ent = "%d/%d" % (len(kept), len(kept) + len(lost)) if (kept or lost) else "-"
        c = "%.2fs" % ms if ms is not None else "-"
        print("%-46s | %-10s | %-24s | %-4s | %s" % (q[:46], skip or "-", rw[:24], ent, c))
        if lost:
            print("%48s   ✗ 丢失实体：%s" % ("", "、".join(lost)))

    print("\n=== 统计 ===")
    n = len(rows)
    print("样本 %d 条" % n)
    print("现有规则已跳过：%d 条（省下的调用）"
          % sum(1 for r in rows if r[1]))
    if use_model:
        ok = [r for r in rows if r[5] is not None]
        if ok:
            tot = sum(r[5] for r in ok)
            print("改写调用 %d 条，总 %.1fs，平均 %.2fs/条，最长 %.2fs"
                  % (len(ok), tot, tot / len(ok), max(r[5] for r in ok)))
        harmful = [r for r in rows if r[4]]
        print("丢了实体的改写：%d / %d 条" % (len(harmful), n))
        empty = [r for r in rows if not r[2]]
        print("改写返回空（等于没改写）：%d 条" % len(empty))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))