# -*- coding: utf-8 -*-
"""看两份 docx 的真实排版：字体、字号、行距、页边距、缩进。"""
import sys
from docx import Document
from docx.shared import Pt

for p in sys.argv[1:]:
    print("=" * 16, p)
    d = Document(p)
    s = d.sections[0]
    print("页边距 cm: 上%.2f 下%.2f 左%.2f 右%.2f" % (
        s.top_margin.cm, s.bottom_margin.cm, s.left_margin.cm, s.right_margin.cm))
    for i, para in enumerate(d.paragraphs[:12]):
        if not para.text.strip():
            continue
        r = para.runs[0] if para.runs else None
        ea = None
        if r is not None:
            rpr = r._element.rPr
            if rpr is not None and rpr.rFonts is not None:
                ea = rpr.rFonts.get(
                    '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}eastAsia')
        print("%2d %-14s 字号%s 字体%s 缩进%s 行距%s | %s" % (
            i,
            para.style.name,
            (r.font.size.pt if (r is not None and r.font.size) else "-"),
            ea or (r.font.name if r is not None else "-"),
            (round(para.paragraph_format.first_line_indent.pt, 1)
             if para.paragraph_format.first_line_indent else "-"),
            (round(para.paragraph_format.line_spacing.pt, 1)
             if getattr(para.paragraph_format.line_spacing, "pt", None) else "-"),
            para.text[:36]))