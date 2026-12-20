# -*- coding: utf-8 -*-
"""F34b 探针：让模型自己用 pdf_form_fields / pdf_fill_form 填一份中文表单。

    python probes\\probe_f34_fill_via_sdk.py

前置：模板由 probe_f34_pdf_form.py 生成，G:\\dafeiyu_v2\\cache\\probe-f34\\巡检登记表.pdf。
"""
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, r"G:\dafeiyu_v2\data\pdf-kit")

import dfy_dshsdk as sdk  # noqa: E402

OUT = Path(r"G:\dafeiyu_v2\cache\probe-f34")
SRC = OUT / "巡检登记表.pdf"
DST = OUT / "巡检登记表_模型输出.pdf"

TASK = (
    f"把 {SRC} 这份 PDF 表单填好，另存成 {DST}。"
    "要填：巡检人=张伟，巡检日期=2026-12-14，机房编号=广州-3F-02，区域=B，"
    "结论=需维修，需要复查=勾上。中文照原样填，不要改模板。只做这一件事。"
)


def main() -> None:
    if not SRC.exists():
        raise SystemExit("先跑 probe_f34_pdf_form.py 生成模板")
    if DST.exists():
        DST.unlink()
    t0 = time.time()
    r = sdk.run_sync(TASK, timeout=420)
    dt = time.time() - t0
    print("state=%s  %.1fs" % (r.get("state"), dt))
    if r.get("error"):
        print("error:", r["error"])
    print("---- 回复 ----")
    print((r.get("answer") or r.get("text") or "").strip()[:1200])
    steps = r.get("steps") or []
    print("---- 步骤 %d ----" % len(steps))
    for s in steps:
        print("  ", s)

    print("---- 产物核对 ----")
    print("文件存在:", DST.exists(), DST.stat().st_size if DST.exists() else 0, "bytes")
    if DST.exists():
        from pypdf import PdfReader
        rd = PdfReader(str(DST))
        rows = {k: v.get("/V") for k, v in (rd.get_fields() or {}).items()}
        print("字段值:", rows)


if __name__ == "__main__":
    main()