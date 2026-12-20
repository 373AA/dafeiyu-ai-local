# -*- coding: utf-8 -*-
"""D 包第三刀之一：`if(cond) A;` + 下一行 `else B;` 这种两行的成对门控，只留 A。

这种形态里 A 是模块实现、B 是老实现，两行合成一行 A 就够。
行内三元（`x=(cond)?A:B`）不动——那是同一个表达式内的选择，删了只省字节。

用法：python degate3.py [--apply]
"""
import io
import re
import shutil
import sys

F = r"E:\doubaozhuangyong\dafeiyu\web\public\legacy-app.js"
GATE = re.compile(r"^(\s*)if\s*\((.*legacyOn\(\)[^)]*|.*\buse[A-Za-z]*\b.*)\)\s*(?!\{)(.+?;)\s*$")


def main():
    apply = "--apply" in sys.argv
    raw = io.open(F, encoding="utf-8", newline="").read()
    lines = raw.split("\n")
    out, i, n, hit = [], 0, len(lines), 0
    report = []
    while i < n:
        ln = lines[i]
        m = GATE.match(ln)
        if m:
            nxt = lines[i + 1] if i + 1 < n else ""
            if re.match(r"^\s*else\b", nxt):
                indent, cond, stmt = m.group(1), m.group(2), m.group(3)
                # else if 是三分支链（else if / else 还连着），只吞两行会留下悬空的 else
                if re.match(r"^\s*else\s+if\b", nxt):
                    report.append((i + 1, "else if 链，跳过"))
                elif re.match(r"^\s*else\s*\{", nxt):
                    report.append((i + 1, "else 是块，跳过"))
                else:
                    out.append(indent + stmt)
                    report.append((i + 1, "合并：" + stmt[:60]))
                    hit += 1
                    i += 2
                    continue
        out.append(ln)
        i += 1

    print("可合并 %d 处（%s）" % (hit, "apply" if apply else "dry-run"))
    for ln_no, msg in report[:40]:
        print("  L%-5d %s" % (ln_no, msg))
    if apply and hit:
        shutil.copy2(F, r"E:\doubaozhuangyong\dafeiyu\.dfy-tmp\legacy-app.js.before-degate3")
        io.open(F, "w", encoding="utf-8", newline="").write("\n".join(out))
        print("已写：%d → %d 行" % (len(lines), len(out)))


main()