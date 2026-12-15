# -*- coding: utf-8 -*-
"""对话标题：模型 vs 规则，以及护栏拦下多少胡说。

判据不是"哪个更好看"，而是三条能自动量的：
    1) 长度是否越界（超过 20 字前端会截断）
    2) 模型标题有没有被 dfy_text_guard.title_ok 拦下（拦下就退回规则）
    3) 每条花多少时间

用法：
    python tools/eval_title.py            # 能连 8081 就对比模型
    python tools/eval_title.py --no-model # 只跑规则
"""
import io
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import dfy_text_guard as G

# 真实口吻的首句（覆盖大肥鱼常见用途），不是编出来的漂亮句子
SAMPLES = [
    "你好，帮我看下大肥鱼为什么启动就闪退",
    "按你推荐的来",
    "Qt 版是什么意思",
    "不会用了 → 把 大肥鱼AI_Qt.py 和 dfy_core.py 移到 archive 目录",
    "今天广州天气怎么样，要带伞吗",
    "帮我查一下广州塔附近有什么好吃的",
    "酒店制冷机房的冷冻水系统设计要注意什么",
    "香港项目里 WSD 是什么意思",
    "空调外机噪音大怎么处理",
    "海信智省电 Ultra+ 的功耗到底多少",
    "人体工学椅加装椅托有什么方案",
    "帮我写个 PowerShell 脚本批量改文件名",
    "Revit API 里怎么批量改管道参数",
    "C# 里 async await 和 Task.Run 的区别",
    "为什么我的显卡跑模型只有 10 token/s",
    "llama.cpp 编译 CUDA 版报错找不到 nvcc",
    "痛风发作能吃秋水仙碱吗",
    "强直性脊柱炎平时要怎么锻炼",
    "心率 120 需要马上就医吗",
    "蒙脱石散和左氧氟沙星能一起吃吗",
    "湛江现在买房限购吗",
    "等额本息和等额本金哪个划算",
    "股票熔断是什么意思",
    "劳动仲裁的时效是多久",
    "无畏契约奶妈的冰球怎么用",
    "黑神话悟空的英文名是什么",
    "GTA5 的存档在哪个文件夹",
    "帮我做个四宫格漫画的分镜",
    "把这段文字翻译成英文",
    "总结一下这个 PDF 的重点",
    "这个报错什么意思：EPERM operation not permitted",
    "dafeiyu 的 skill_gateway 是怎么路由的",
    "为什么 ollama 会重复加载模型导致每次都卡 4 秒",
    "帮我把这张截图里的表格转成 Excel",
    "在吗",
    "123",
    "",
    "我",
    "？？",
]


def model_title(msg, timeout=30):
    import dfy_models as M
    t0 = time.time()
    out = M.chat("title",
                 [{"role": "user",
                   "content": "用不超过8个字数概括这句话的主题，只输出标题：" + (msg or "")[:100]}],
                 timeout=timeout)
    return (out or "").strip().strip('"').strip(), time.time() - t0


def main(argv):
    use_model = "--no-model" not in argv
    rows = []
    total = 0.0
    n = 0
    for msg in SAMPLES:
        rt = G.rule_title(msg)
        mtt, cost, ok, why = "", None, False, "未调用"
        if use_model:
            try:
                mtt, cost = model_title(msg)
                total += cost
                n += 1
                picked, why = G.check_title(mtt, msg)
                ok = picked is not None
                if ok:
                    mtt = picked
            except Exception as e:
                mtt, why = "<失败:%s>" % type(e).__name__, "调用失败"
        final = mtt if ok else rt
        rows.append((msg, mtt, rt, final, ok, why, cost))

    print("%-40s | %-18s | %-18s | %-18s | 耗时" % ("首句", "模型标题", "规则标题", "最终采用"))
    print("-" * 132)
    for msg, mtt, rt, final, ok, why, cost in rows:
        flag = "✓" if ok else ("·" if why == "未调用" else "✗")
        c = "%.2fs" % cost if cost is not None else "-"
        print("%-40s | %-18s | %-18s | %s %-16s | %s"
              % (msg[:40] or "<空>", mtt[:18], rt[:18], flag, final[:16], c))

    print("\n=== 统计 ===")
    print("样本 %d 条" % len(rows))
    if use_model and n:
        print("模型调用 %d 条，总 %.1fs，平均 %.2fs/条，最长 %.2fs"
              % (n, total, total / n, max(r[6] for r in rows if r[6])))
        rej = [r for r in rows if r[4] is False and r[5] not in ("未调用", "调用失败")]
        print("护栏拦下 %d 条（%d%%），退回规则标题" % (len(rej), round(100.0 * len(rej) / len(rows))))
        for r in rej:
            print("   ✗ %-22s %-14s <- %r" % (r[1][:22], r[5], r[0][:26]))
    print("规则标题超长/过短：%d 条"
          % sum(1 for r in rows if len(r[2]) > 20 or len(r[2]) < 2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))