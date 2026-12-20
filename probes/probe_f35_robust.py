# -*- coding: utf-8 -*-
"""F35 探针：三处鲁棒性（错误回显 / run_code 超时 / 子代理并发实际是否并行）。

    python probes\\probe_f35_robust.py err       # 工具报错是否原样回给模型
    python probes\\probe_f35_robust.py timeout   # 单次 run_code 的 120s 上限
    python probes\\probe_f35_robust.py sub       # 两个子任务并行，看墙钟时间
"""
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import dfy_dshsdk as sdk  # noqa: E402

OUT = Path(r"G:\dafeiyu_v2\cache\probe-f35")

TASKS = {
    # 故意给一个不存在的 PDF：工具会在 python 侧抛错，看模型能不能拿到可读原因
    "err": "调用 pdf_form_fields 读 G:\\dafeiyu_v2\\cache\\probe-f35\\不存在.pdf，"
           "把工具返回的原始报错原文贴给我，不要自己编。",

    # 单次 run_code 默认 120s 超时：睡 130s 必然撞上，看它报什么、模型怎么收尾
    "timeout": "写一段 TS 程序：await new Promise(r => setTimeout(r, 130000))，然后返回 done。"
               "跑它，把工具返回的原文（包括任何报错）一字不改贴给我。",

    # 两个互不依赖的子任务：本机 Basalt max-running=1，预期实际排队
    "sub": "拆成两个互不依赖的子任务并行跑，各自写一个文件："
           "A 在 G:\\dafeiyu_v2\\cache\\probe-f35\\a.txt 里写 1 到 2000 的和；"
           "B 在 G:\\dafeiyu_v2\\cache\\probe-f35\\b.txt 里写 2001 到 4000 的和。"
           "两个都完成后把两个数加起来告诉我。",
}


def main() -> None:
    kind = (sys.argv[1] if len(sys.argv) > 1 else "err").strip()
    OUT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    r = sdk.run_sync(TASKS[kind], timeout=600)
    dt = time.time() - t0
    print("kind=%s state=%s  %.1fs" % (kind, r.get("state"), dt))
    if r.get("error"):
        print("error:", r["error"])
    print("---- 回复 ----")
    print((r.get("answer") or r.get("text") or "").strip()[:2000])
    steps = r.get("steps") or []
    print("---- 步骤 %d ----" % len(steps))
    for s in steps:
        print("  ", s)


if __name__ == "__main__":
    main()