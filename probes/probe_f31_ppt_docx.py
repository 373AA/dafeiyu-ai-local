# -*- coding: utf-8 -*-
"""F31 探针：dsh-ppt / dsh-docx-format 进 dfysdk profile 后是否真能用。

用法：
  python probes\probe_f31_ppt_docx.py ppt
  python probes\probe_f31_ppt_docx.py doc
  python probes\probe_f31_ppt_docx.py plain
"""
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import dfy_dshsdk as sdk  # noqa: E402

OUT = Path(r"G:\dafeiyu_v2\cache\probe-f31")

TASKS = {
    "ppt": (
        "用 ppt 工具做一份 3 页演示文稿，主题：广州机房液冷改造。"
        "三页分别是 现状痛点 / 改造方案 / 节能收益，用 data 主题，中文。"
        f"输出到 {OUT} ，做完把生成的文件路径发我。不要写别的东西。"
    ),
    "doc": (
        "按公文格式写一份通知并保存成 .docx："
        "标题「关于开展机房巡检工作的通知」，正文说明巡检时间 2026 年 12 月 20 日至 22 日、"
        "范围为一层到三层机房、要求各区负责人配合，落款「运维部」，日期 2026 年 12 月 14 日。"
        f"文件存到 {OUT} 。只做这一件事。"
    ),
    "plain": (
        "写一份普通商务周报存成 .docx，不需要公文格式："
        "本周完成液冷机组调试 3 台、处理告警 12 条、下周计划完成 PUE 复测。"
        f"文件存到 {OUT} 。只做这一件事。"
    ),
}


def main() -> None:
    kind = (sys.argv[1] if len(sys.argv) > 1 else "ppt").strip()
    task = TASKS[kind]
    OUT.mkdir(parents=True, exist_ok=True)
    before = {p.name for p in OUT.iterdir()} if OUT.exists() else set()
    t0 = time.time()
    r = sdk.run_sync(task, timeout=420)
    dt = time.time() - t0
    print("state=%s  %.1fs" % (r.get("state"), dt))
    if r.get("error"):
        print("error:", r["error"])
    text = (r.get("answer") or r.get("text") or "").strip()
    print("---- 回复 ----")
    print(text[:1500])
    tools = r.get("steps") or []
    print("---- 步骤 %d 次 ----" % len(tools))
    for t in tools[:40]:
        print(" ", t if isinstance(t, str) else t)
    after = {p.name for p in OUT.iterdir()}
    print("---- 新增文件 ----")
    for n in sorted(after - before):
        p = OUT / n
        print(" ", n, p.stat().st_size, "bytes")
    print("---- 目录全量 ----")
    for p in sorted(OUT.iterdir()):
        print(" ", p.name, p.stat().st_size)


if __name__ == "__main__":
    main()