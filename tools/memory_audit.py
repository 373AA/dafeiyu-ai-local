# -*- coding: utf-8 -*-
"""隔日记忆抽检 CLI（2026-12-22）。

用法（在 G:\\dafeiyu_v2\\src\\dafeiyu-ai-local 下）：
    python tools/memory_audit.py                  # 默认抽 5 条，走本地模型出问话+作答
    python tools/memory_audit.py --n 8
    python tools/memory_audit.py --no-llm         # 不调模型：只查召回 + 失效条不回流
    python tools/memory_audit.py --data-dir G:\\dafeiyu_v2\\data --json

说明：只读 memory.json（不改任何记忆、不写召回记录），报告写到 <data>/consolidate/audit-*.json；
exit 0 = PASS，1 = 有失败项（召回没中/答错/失效条回流）。夜间线程每 ≥36 小时也会自动跑一次。
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(HERE)            # src/dafeiyu-ai-local
REPO = os.path.dirname(os.path.dirname(SRC))   # G:\dafeiyu_v2
if SRC not in sys.path:
    sys.path.insert(0, SRC)


def main(argv=None):
    ap = argparse.ArgumentParser(description="大肥鱼 v2 记忆隔日抽检（只读）")
    ap.add_argument("--data-dir", default="", help="数据目录；默认取 DFY_DATA_DIR 或 v2 部署的 data")
    ap.add_argument("--n", type=int, default=5, help="抽检条数（默认 5）")
    ap.add_argument("--no-llm", action="store_true", help="不调本地模型（只查召回与失效条）")
    ap.add_argument("--json", action="store_true", help="把整份报告 JSON 打到标准输出")
    args = ap.parse_args(argv)

    data_dir = args.data_dir
    if not data_dir:
        data_dir = os.environ.get("DFY_DATA_DIR") or os.path.join(REPO, "data")
    if not os.path.isdir(data_dir):
        print("数据目录不存在：%s" % data_dir)
        return 2
    os.environ["DFY_DATA_DIR"] = data_dir

    import dfy_memory_audit as audit
    rep = audit.run_audit(n=args.n, use_llm=not args.no_llm, data_dir=data_dir)
    print(audit.line_of(rep))
    print("报告：%s" % (rep.get("report_path") or "(未写入)"))
    for x in rep.get("sampled") or []:
        print("- [%s] rank=%s hit=%s | 问：%s | 答：%s" % (
            "FAIL" if x.get("fail") else "OK  ", x.get("search_rank") or "-",
            x.get("answer_hit"), str(x.get("question") or "")[:50], str(x.get("answer") or "")[:60]))
    ng = rep.get("negatives") or {}
    if ng.get("dead_leak"):
        print("失效条回流：%s" % json.dumps(ng["dead_leak"], ensure_ascii=False))
    if ng.get("expired_topics"):
        print("过期 topic（>7天，前端注入已拦，但 memory_search 仍能翻到）：%d 条" % len(ng["expired_topics"]))
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if (rep.get("summary") or {}).get("pass") else 1


if __name__ == "__main__":
    sys.exit(main())