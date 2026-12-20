# -*- coding: utf-8 -*-
"""F34 探针：造一份带表单域的 PDF，再验 dfy_pdf_form.py 的枚举与填写。

    python probes\\probe_f34_pdf_form.py

用到 reportlab（只造测试件）+ pypdf（被测工具），两者都在 G:\\dafeiyu_v2\\data\\pdf-kit。
"""
import json
import subprocess
import sys
from pathlib import Path

KIT = Path(r"G:\dafeiyu_v2\data\pdf-kit")
PY = Path(r"G:\dafeiyu_v2\data\engine\resources\runtime\primary-runtime\dependencies\python\python.exe")
TOOL = Path(__file__).resolve().parent.parent / "tools" / "dfy_pdf_form.py"
OUT = Path(r"G:\dafeiyu_v2\cache\probe-f34")

sys.path.insert(0, str(KIT))


def make_form(path: Path) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setFont("STSong-Light", 16)
    c.drawString(80, 780, "机房巡检登记表")
    c.setFont("STSong-Light", 11)
    acro = c.acroForm

    c.drawString(80, 720, "巡检人：")
    acro.textfield(name="inspector", x=140, y=714, width=180, height=20,
                   fontName="Helvetica", fontSize=10, borderWidth=1)
    c.drawString(80, 680, "巡检日期：")
    acro.textfield(name="date", x=140, y=674, width=120, height=20,
                   fontName="Helvetica", fontSize=10, borderWidth=1)
    c.drawString(80, 640, "机房编号：")
    acro.textfield(name="room_no", x=140, y=634, width=120, height=20,
                   fontName="Helvetica", fontSize=10, borderWidth=1)
    c.drawString(80, 600, "区域：")
    acro.radio(name="zone", value="A", x=140, y=596, buttonStyle="circle", borderWidth=1)
    c.drawString(160, 600, "A 区")
    acro.radio(name="zone", value="B", x=210, y=596, buttonStyle="circle", borderWidth=1)
    c.drawString(230, 600, "B 区")
    c.drawString(80, 560, "结论：")
    # reportlab 的 AcroForm 只认标准 14 字体，中文字面量进不了选项值；
    # 用 (导出值, 中文标签) 成对给，选项显示中文、导出值是 ASCII。
    acro.choice(name="result", x=140, y=554, width=140, height=20,
                options=[("OK", "正常"), ("FIX", "需维修"), ("DOWN", "停机")],
                value="OK", fieldFlags="combo", fontName="Helvetica", fontSize=9,
                borderWidth=1)
    acro.checkbox(name="need_follow", x=140, y=510, buttonStyle="check", borderWidth=1)
    c.drawString(160, 514, "需要复查")
    c.showPage()
    c.save()


def run(*args) -> dict:
    env = {"PYTHONPATH": str(KIT), "PYTHONIOENCODING": "utf-8"}
    p = subprocess.run([str(PY), str(TOOL), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace",
                       env={**__import__("os").environ, **env})
    try:
        return json.loads(p.stdout)
    except Exception:
        return {"ok": False, "raw": p.stdout, "err": p.stderr, "code": p.returncode}


def main() -> None:
    src = OUT / "巡检登记表.pdf"
    if not src.exists():
        make_form(src)
    print("模板:", src, src.stat().st_size, "bytes")

    f = run("fields", str(src))
    print("---- 枚举 ----")
    print(json.dumps({k: f.get(k) for k in ("ok", "pages", "hasForm", "count", "error")}, ensure_ascii=False))
    for row in f.get("fields") or []:
        print("  ", row)

    out = OUT / "巡检登记表_已填.pdf"
    values = {
        "inspector": "Zhang Wei",
        "date": "2026-12-14",
        "room_no": "GZ-3F-02",
        "zone": "B",
        "result": "需维修",
        "need_follow": True,
    }
    r = run("fill", str(src), "--values", json.dumps(values, ensure_ascii=False), "--out", str(out))
    print("---- 填写 ----")
    print(json.dumps({k: r.get(k) for k in ("ok", "out", "bytes", "applied", "unknown", "error")},
                     ensure_ascii=False, indent=2))

    flat = OUT / "巡检登记表_已填_扁平.pdf"
    r2 = run("fill", str(src), "--values", json.dumps(values, ensure_ascii=False),
             "--out", str(flat), "--flatten")
    print("---- 扁平化 ----")
    print(json.dumps({k: r2.get(k) for k in ("ok", "out", "bytes", "applied", "error")},
                     ensure_ascii=False))

    # 不存在的字段名必须报错而不是静默丢
    bad = run("fill", str(src), "--values", json.dumps({"inspctor": "x"}), "--out", str(OUT / "x.pdf"))
    print("---- 错字段名 ----")
    print(json.dumps({k: bad.get(k) for k in ("ok", "error", "knownFields")}, ensure_ascii=False))


if __name__ == "__main__":
    main()