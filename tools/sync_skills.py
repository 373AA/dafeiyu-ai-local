#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""tools/sync_skills.py — 把 DSH 官方技能包同步进共用技能目录（真源维护工具，只碰 SKILL.md）

为什么需要它
------------
`$DSH_HOME\\skills` 是指向 `G:\\dafeiyu_v2\\skills` 的目录联接（dfy_dshsdk._link_shared_skills 建）。
内核技能根的 rank 是 user(400) < bundled(600)，所以共用目录里的副本会**遮蔽**包自带的版本。
好处是主对话与工作任务读同一份文件；代价是升级 `@deepseek-ai/dsh-skill-office` 后，
内核仍读旧副本 —— 除非有人把包内 assets 重新同步过来。本脚本就是那道护栏。

同步规则
--------
- 正文（frontmatter 之后）与 frontmatter 的 name / description：一律以包为准。
- `when_to_use`：保留目标里已有的（那是给主对话网关看的"什么时候该用"，包里没有）。
- 包里有、目标没有：新增。
- 目标有、包里没有：只报告，不删（可能是自建技能）。

用法
----
    python tools/sync_skills.py                 # 只看差异（默认 dry-run）
    python tools/sync_skills.py --write         # 落盘
    python tools/sync_skills.py --source <dir> --target <dir>   # 换目录（自测用）

退出码：0 = 无差异；1 = 有差异（dry-run 下）；2 = 出错。
"""
from __future__ import annotations

import argparse
import os
import re
import sys

DEFAULT_SOURCE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "dsh_web", "node_modules", "@deepseek-ai", "dsh-skill-office", "assets")
DEFAULT_TARGET = os.environ.get("DFY_SKILLS_DIR") or r"G:\dafeiyu_v2\skills"

# 中文"什么时候该用"的唯一定义处。包内的 SKILL.md 没有这个字段，主对话网关的目录卡
# （plugins\skill_gateway.py 的 `- id：when` 那几行）读的就是它，所以既不能丢也不能各写一份。
# 目标文件里已有就以文件为准；文件里没有（被谁清掉、或新同步进来）就按这里补。
WHEN = {
    "office": "Word/Excel/PPT/PDF 的总分流入口",
    "office-docx": "要读写、修改、校验 Word 文档（.docx）时",
    "office-export-pdf": "要把文档导出成 PDF 时",
    "office-pptx": "要读写、修改 PPT 演示文稿（.pptx）时",
    "office-recalculate": "Excel 里的公式要重算、缓存值要刷新时",
    "office-render": "要把文档渲染成图片或预览看效果时",
    "office-xlsx": "要读写、修改、重算 Excel 表格（.xlsx）时",
}

# 注意：这里只能吃 `---` 同行的空格，不能吃换行 —— 否则 `---\n\n# 标题` 里正文前的
# 空行会被 \s* 一起吞掉，每次比较都像"有变化"（假阳性）。
_FM = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*\r?\n", re.S)


def split_skill(text: str):
    """拆成 (frontmatter 原文, 正文)。没有 frontmatter 时前者为空串。"""
    m = _FM.match(text)
    if not m:
        return "", text
    return m.group(1), text[m.end():]


def get_field(fm: str, key: str):
    """取顶层标量字段（含 YAML 折叠块 `>` / `|` 的多行值）。没有则 None。"""
    lines = fm.split("\n")
    for i, line in enumerate(lines):
        m = re.match(r"^%s:\s*(.*)$" % re.escape(key), line)
        if not m:
            continue
        val = m.group(1).strip()
        if val in (">", "|", ">-", "|-"):
            buf = []
            for nxt in lines[i + 1:]:
                if nxt.startswith((" ", "\t")):
                    buf.append(nxt.strip())
                elif nxt.strip() == "":
                    buf.append("")
                else:
                    break
            return " ".join(x for x in buf if x).strip()
        return val.strip("'\"")
    return None


def merge(src_text: str, dst_text: str | None, name: str = ""):
    """返回 (新文本, 说明)。dst 为 None 表示新增。"""
    s_fm, s_body = split_skill(src_text)
    keep = None
    if dst_text is not None:
        keep = get_field(split_skill(dst_text)[0], "when_to_use")
    if not keep:
        keep = WHEN.get(name)          # 目标里没有就用内置文案，别让它悄悄消失
    if keep and not get_field(s_fm, "when_to_use"):
        fm = s_fm.rstrip("\n") + "\nwhen_to_use: " + keep
    else:
        fm = s_fm
    if dst_text is None:
        return "---\n%s\n---\n%s" % (fm, s_body), "新增"
    d_fm, d_body = split_skill(dst_text)
    new = "---\n%s\n---\n%s" % (fm, s_body)
    if new.strip() == dst_text.strip():
        return dst_text, "一致"
    changed = []
    if s_body.strip() != d_body.strip():
        changed.append("正文")
    if (get_field(s_fm, "description") or "") != (get_field(d_fm, "description") or ""):
        changed.append("描述")
    if not changed:
        changed.append("frontmatter")
    return new, "更新(" + "+".join(changed) + ")"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="把官方技能包同步进共用技能目录（默认 dry-run）")
    ap.add_argument("--source", default=DEFAULT_SOURCE, help="包内 assets 目录")
    ap.add_argument("--target", default=DEFAULT_TARGET, help="共用技能目录（真源）")
    ap.add_argument("--write", action="store_true", help="真的写盘（不加只报告）")
    args = ap.parse_args(argv)

    src, dst = os.path.abspath(args.source), os.path.abspath(args.target)
    if not os.path.isdir(src):
        sys.stderr.write("源目录不存在：%s\n" % src)
        return 2
    if not os.path.isdir(dst):
        sys.stderr.write("目标目录不存在：%s\n" % dst)
        return 2

    names = sorted(d for d in os.listdir(src) if os.path.isfile(os.path.join(src, d, "SKILL.md")))
    if not names:
        sys.stderr.write("源目录里没有 <name>/SKILL.md：%s\n" % src)
        return 2

    diff = 0
    for name in names:
        sp = os.path.join(src, name, "SKILL.md")
        dp = os.path.join(dst, name, "SKILL.md")
        src_text = open(sp, encoding="utf-8").read()
        dst_text = open(dp, encoding="utf-8").read() if os.path.exists(dp) else None
        new, note = merge(src_text, dst_text, name)
        if note == "一致":
            print("  = %-20s 一致" % name)
            continue
        diff += 1
        print("  %s %-20s %s" % ("+" if dst_text is None else "~", name, note))
        if args.write:
            os.makedirs(os.path.dirname(dp), exist_ok=True)
            with open(dp, "w", encoding="utf-8", newline="\n") as f:
                f.write(new)
            print("      已写入 %s" % dp)

    extra = sorted(d for d in os.listdir(dst)
                   if os.path.isfile(os.path.join(dst, d, "SKILL.md")) and d not in names)
    for d in extra:
        print("  ? %-20s 目标独有（自建技能，不动）" % d)

    if diff and not args.write:
        print("\n有 %d 项待同步。加 --write 落盘。" % diff)
        return 1
    print("\n%s：%d 项%s" % ("已同步" if args.write else "检查完成", diff,
                            "" if diff else "，无差异"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
