# -*- coding: utf-8 -*-
"""D 包第一刀：把「if(NS && !NS.legacyOn()){ 新实现; return }  老实现…」改成只剩新实现。

只处理带实现体的门控（IF_THEN_TAIL / IF_ELSE），行内三元（useM?A:B）本轮不动，
那类没有重复逻辑、删了只省字节。

用法：
  python degate.py                 # 只报计划
  python degate.py --apply         # 真改（会先写 .bak）
  python degate.py --only cloud,model
"""
import io
import re
import os
import sys
import shutil
import collections

F = r"E:\doubaozhuangyong\dafeiyu\web\public\legacy-app.js"

# 本轮只做「渲染 / 表单 / 面板」这类不碰发消息主链的命名空间；
# send/dfchat/chat/agentEvents/hub 留到第二刀单独验。
WHITELIST = {
    "__dfyCloud", "__dfyModel", "__dfySettings", "__dfyDock", "__dfyHubSwitch",
    "__dfyQQLaunch", "__dfyHubSoul", "__dfyHubBiliAct", "__dfyHubBili", "__dfyHubQQ",
    "__dfyEngine", "__dfyQQPanel", "__dfyHubPages",
}


def blank_noise(text):
    out, i, n = [], 0, len(text)
    prev_sig = ""  # 上一个非空白字符，用来判断 / 是除号还是正则开头
    while i < n:
        c = text[i]
        if c in "\"'`":
            q = c
            out.append(q)
            i += 1
            while i < n:
                if text[i] == "\\":
                    out.append("  ")
                    i += 2
                    continue
                if text[i] == q:
                    out.append(q)
                    i += 1
                    break
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            out.append("  ")
            i += 2
            while i < n and not (text[i] == "*" and i + 1 < n and text[i + 1] == "/"):
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
            out.append("  ")
            i += 2
            continue
        # 正则字面量：/ 出现在语句起始位置（前一个有效字符是 =(,[!&|?:;{} 或行首）
        if c == "/" and (prev_sig == "" or prev_sig in "=(,[{!&|?:;+-*%~^"):
            out.append("/")
            i += 1
            in_class = False
            while i < n:
                ch = text[i]
                if ch == "\\":
                    out.append("  ")
                    i += 2
                    continue
                if ch == "[":
                    in_class = True
                elif ch == "]":
                    in_class = False
                elif ch == "/" and not in_class:
                    out.append("/")
                    i += 1
                    break
                elif ch == "\n":
                    break
                out.append(" ")
                i += 1
            prev_sig = "/"
            continue
        out.append(c)
        if not c.isspace():
            prev_sig = c
        i += 1
    return "".join(out)


def main():
    apply = "--apply" in sys.argv
    only = None
    for a in sys.argv:
        if a.startswith("--only"):
            only = set(x.strip() for x in a.split("=", 1)[1].split(","))
    only_line = None
    for a in sys.argv:
        if a.startswith("--line="):
            only_line = int(a.split("=", 1)[1])
    raw = io.open(F, encoding="utf-8", newline="").read()
    lines = raw.split("\n")
    clean = blank_noise(raw)
    assert len(clean) == len(raw)

    offs = [0]
    for ln in lines:
        offs.append(offs[-1] + len(ln) + 1)

    def line_of(pos):
        lo, hi = 0, len(offs) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if offs[mid] <= pos:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    def match_brace(start):
        depth, i = 0, start
        while i < len(clean):
            if clean[i] == "{":
                depth += 1
            elif clean[i] == "}":
                depth -= 1
                if depth == 0:
                    return i
            i += 1
        raise RuntimeError("brace not closed @%d" % start)

    def match_paren(start):
        depth, i = 0, start
        while i < len(clean):
            if clean[i] == "(":
                depth += 1
            elif clean[i] == ")":
                depth -= 1
                if depth == 0:
                    return i
            i += 1
        raise RuntimeError("paren not closed @%d" % start)

    NS_AT = re.compile(r"window\.(__dfy[A-Za-z0-9_]+)")
    # `const M=window.__dfyQQPanel, useM=!!(M&&!M.legacyOn());`
    ALIAS = re.compile(
        r"const\s+(\w+)\s*=\s*window\.(__dfy[A-Za-z0-9_]+)\s*,\s*(\w+)\s*=\s*!!\(\s*\1\s*&&\s*!\s*\1\.legacyOn\(\)\s*\)")
    FN_HEAD = re.compile(
        r"^(async\s+)?function\s+\w+\s*\(|^\w[\w$]*\s*:\s*(async\s+)?function|^\s*[\w$]+\s*:\s*(async\s+)?function")

    def alias_for(gate_idx, flag):
        """从门控行往上找同一函数里的别名声明，返回命名空间。"""
        for k in range(gate_idx - 1, max(-1, gate_idx - 80), -1):
            if FN_HEAD.match(lines[k]):
                # 函数头本身可能带别名声明，先检查再停
                am = ALIAS.search(lines[k])
                if am and am.group(3) == flag:
                    return am.group(2)
                return None
            am = ALIAS.search(lines[k])
            if am and am.group(3) == flag:
                return am.group(2)
        return None

    plans = []
    skipped = []
    for idx, ln in enumerate(lines):
        if not re.match(r"^\s*if\s*\(", ln):
            continue
        ns = None
        if "legacyOn()" in ln:
            m = NS_AT.search(ln)
            if m:
                ns = m.group(1)
        else:
            gm = re.match(r"^\s*if\s*\(\s*(\w+)\s*\)", ln)
            if gm:
                ns = alias_for(idx, gm.group(1))
        if not ns:
            continue
        if only and ns not in only:
            continue
        if only_line and idx + 1 != only_line:
            continue
        if ns not in WHITELIST:
            continue
        pos = offs[idx]
        # 先配对 if( 的右括号，确认后面紧跟的是块 { 而不是单行语句里的对象字面量
        p_open = clean.find("(", pos)
        p_close = match_paren(p_open)
        after = p_close + 1
        while after < len(clean) and clean[after] in " \t":
            after += 1
        if after >= len(clean) or clean[after] != "{":
            skipped.append((idx + 1, ns, "单行 if（无块），跳过：%s" % ln.strip()[:50]))
            continue
        brace = after
        bend = match_brace(brace)
        body_start_line = line_of(brace) + (0 if clean[offs[idx + 1] - 1: brace].strip().endswith("{") is False else 0)
        body_start_line = line_of(brace)
        bend_line = line_of(bend)
        tail = clean[bend + 1: bend + 14]
        if re.match(r"\s*else\b", tail):
            e2b = clean.find("{", bend + 1)
            e2 = match_brace(e2b)
            end_line = line_of(e2)
            kind = "IF_ELSE"
            tail_lines = 0
        else:
            fn_start = None
            for k in range(idx - 1, max(-1, idx - 400), -1):
                if re.match(r"^(async\s+)?function\s+\w+\s*\(|^\w[\w$]*\s*:\s*(async\s+)?function|^\s*[\w$]+\s*:\s*(async\s+)?function", lines[k]):
                    fn_start = k + 1
                    break
            if fn_start is None:
                continue
            fb = clean.find("{", offs[fn_start - 1])
            fe = match_brace(fb)
            end_line = line_of(fe)
            kind = "IF_THEN_TAIL"
            tail_lines = end_line - bend_line
        # 安全闸门 0：终点必须在块尾之后，否则说明函数边界认错了
        if end_line <= bend_line:
            skipped.append((idx + 1, ns, "函数边界可疑 end=%d bend=%d，跳过" % (end_line, bend_line)))
            continue
        body = lines[body_start_line: bend_line - 1]  # 0-based: brace 行之后到 } 之前
        # 安全闸门 1：单行块（if(useM){ ... } 全在一行）不做，容易把代码吃掉
        if bend_line - 1 <= body_start_line:
            skipped.append((idx + 1, ns, "单行块，跳过"))
            continue
        last = [x.strip() for x in body if x.strip()]
        if kind == "IF_THEN_TAIL":
            # 安全闸门 2：块体末尾（最后 3 行内）必须有 return，
            # 否则说明这段不是"算完就交差"，后面的老代码可能两边都要用
            if not last or not any(re.search(r"\breturn\b", x) for x in last[-3:]):
                skipped.append((idx + 1, ns, "块体末尾没有 return：%s" % (last[-1][:40] if last else "空")))
                continue
        plans.append(dict(ns=ns, kind=kind, s=idx + 1, body_start_line=body_start_line,
                          bend_line=bend_line, end_line=end_line, body=body,
                          fn=lines[fn_start - 1].strip()[:60] if kind == "IF_THEN_TAIL" else "",
                          tail_lines=tail_lines))

    print("计划 %d 处（%s）" % (len(plans), "apply" if apply else "dry-run"))
    agg = collections.Counter()
    for p in plans:
        agg[p["ns"]] += 1
    for k, v in agg.most_common():
        print("  %-14s %d" % (k, v))
    removed = sum(p["end_line"] - p["bend_line"] for p in plans)
    print("替换后预计减少约 %d 行（含要去掉的 if 外壳）" % removed)
    if skipped:
        print("跳过 %d 处：" % len(skipped))
        for s in skipped:
            print("  L%-5d %-14s %s" % s)

    if not apply:
        for p in plans[:6]:
            print("\n--- L%d %s %s %s" % (p["s"], p["ns"], p["kind"], p["fn"]))
            print("    块体 %d 行，替换区间 L%d..L%d" % (len(p["body"]), p["body_start_line"], p["end_line"]))
        return

    shutil.copy2(F, F + ".bak-degate")
    # 从后往前替换，行号不串
    out = list(lines)
    for p in sorted(plans, key=lambda x: -x["s"]):
        body = [ln[2:] if ln.startswith("  ") else ln for ln in p["body"]]
        if p["kind"] == "IF_THEN_TAIL":
            # 老实现连同函数的收尾 } 一起被删了，这里补回函数自己的 }
            body = body + ["}"]
        out[p["s"] - 1: p["end_line"]] = body
    io.open(F, "w", encoding="utf-8", newline="").write("\n".join(out))
    print("已写 %s；备份 %s" % (os.path.basename(F), os.path.basename(F) + ".bak-degate"))
    print("行数 %d → %d" % (len(lines), len(out)))


main()