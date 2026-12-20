# -*- coding: utf-8 -*-
"""D 包第二刀：把剩下的 legacyOn 门控收干净。

两种形状都处理：
  A 块形   if(NS && !NS.legacyOn()){ 新实现; return }  老实现…(到函数尾)
  B 单行   if(NS && !NS.legacyOn())return NS.xxx({...});  老实现…(到函数尾)

规则（每一处都要同时满足，否则跳过并报出来）：
  1 命名空间在允许名单里
  2 if( 的右括号后面不是 { 时，整条语句必须以 return 开头
  3 return 表达式里必须出现同一个命名空间（防止认错门控）
  4 所属函数能被唯一定位，且函数尾在门控块之后
  5 块形：块体末尾三行内出现 return

用法：
  python degate2.py                    # 只报
  python degate2.py --apply --ns=a,b   # 真改
"""
import io
import os
import re
import sys
import shutil
import collections

F = r"E:\doubaozhuangyong\dafeiyu\web\public\legacy-app.js"

# 发消息主链单独一轮（要配 DFY_UISENDTEST），这轮先不碰
MAIN_CHAIN = {"__dfyChat", "__dfySend", "__dfyDfChat", "__dfyAgentEvents", "__dfyHub"}


def blank_noise(text):
    out, i, n = [], 0, len(text)
    prev = ""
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
            prev = q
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
        if c == "/" and (prev == "" or prev in "=(,[{!&|?:;+-*%~^"):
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
            prev = "/"
            continue
        out.append(c)
        if not c.isspace():
            prev = c
        i += 1
    return "".join(out)


def main():
    apply = "--apply" in sys.argv
    allow = None
    for a in sys.argv:
        if a.startswith("--ns="):
            allow = set(x.strip() for x in a.split("=", 1)[1].split(","))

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

    def match_pair(start, o, c):
        depth, i = 0, start
        while i < len(clean):
            if clean[i] == o:
                depth += 1
            elif clean[i] == c:
                depth -= 1
                if depth == 0:
                    return i
            i += 1
        raise RuntimeError("unbalanced %s at %d" % (o, start))

    NS_AT = re.compile(r"window\.(__dfy[A-Za-z0-9_]+)")
    ALIAS = re.compile(
        r"const\s+(\w+)\s*=\s*window\.(__dfy[A-Za-z0-9_]+)\s*,\s*(\w+)\s*=\s*!!\(\s*\1\s*&&\s*!\s*\1\.legacyOn\(\)\s*\)")
    FN_HEAD = re.compile(
        r"^\s*(async\s+)?function\s+\w+\s*\("          # function foo(
        r"|^\s*\w[\w$]*\s*:\s*(async\s+)?function\s*\("  # 对象方法 foo:function( / foo:async function(
        r"|^\s*\w[\w$]*\s*=\s*(async\s+)?function\s*\("  # const foo = function(
        r"|^\s*_hubViews\.[\w$.]+\s*=")                  # _hubViews.__x={

    def alias_for(gate_idx, flag):
        for k in range(gate_idx - 1, max(-1, gate_idx - 80), -1):
            am = ALIAS.search(lines[k])
            if am and am.group(3) == flag:
                return am.group(2)
            if FN_HEAD.match(lines[k]):
                am2 = ALIAS.search(lines[k])
                return am2.group(2) if (am2 and am2.group(3) == flag) else None
        return None

    plans, skipped = [], []
    for idx, ln in enumerate(lines):
        if not re.match(r"^\s*if\s*\(", ln):
            continue
        ns = None
        if "legacyOn()" in ln:
            m = NS_AT.search(ln)
            if m:
                ns = m.group(1)
        else:
            gm = re.match(r"^\s*if\s*\(\s*(\w+)\s*\)\s*\{?\s*$", ln)
            if gm:
                ns = alias_for(idx, gm.group(1))
        if not ns:
            continue
        if allow is not None and ns not in allow:
            continue
        if allow is None and ns in MAIN_CHAIN:
            skipped.append((idx + 1, ns, "主链，留给单独一轮"))
            continue

        pos = offs[idx]
        p_open = clean.find("(", pos)
        p_close = match_pair(p_open, "(", ")")
        after = p_close + 1
        while after < len(clean) and clean[after] in " \t":
            after += 1
        is_block = after < len(clean) and clean[after] == "{"
        after_brace = ""

        if is_block:
            bend = match_pair(after, "{", "}")
            bend_line = line_of(bend)
            body_start_line = line_of(after)
            if bend_line - 1 <= body_start_line:
                skipped.append((idx + 1, ns, "单行块，跳过"))
                continue
            body = lines[body_start_line: bend_line - 1]
            last = [x.strip() for x in body if x.strip()]
            if not last or not any(re.search(r"\breturn\b", x) for x in last[-3:]):
                skipped.append((idx + 1, ns, "块体末尾没有 return"))
                continue
            # if/else 的 else 就是老实现，直接吃 else 块
            tail = clean[bend + 1: bend + 14]
            if re.match(r"\s*else\b", tail):
                e2b = clean.find("{", bend + 1)
                end_line = line_of(match_pair(e2b, "{", "}"))
                kind = "IF_ELSE"
            else:
                kind = "IF_TAIL"
                end_line = None
        else:
            # 单行语句：从 if 到分号
            semi = after
            depth = 0
            while semi < len(clean):
                ch = clean[semi]
                if ch in "([{":
                    depth += 1
                elif ch in ")]}":
                    depth -= 1
                elif ch == ";" and depth == 0:
                    break
                semi += 1
            stmt = raw[p_close + 1: semi + 1].strip()
            if not stmt.startswith("return"):
                skipped.append((idx + 1, ns, "单行语句不是 return：%s" % stmt[:40]))
                continue
            if ns not in stmt:
                skipped.append((idx + 1, ns, "return 里没有同一命名空间：%s" % stmt[:40]))
                continue
            kind = "INLINE_RETURN"
            body = [stmt]
            bend_line = line_of(semi)
            end_line = None

        if end_line is None:
            fn_start = None
            for k in range(idx - 1, max(-1, idx - 400), -1):
                if FN_HEAD.match(lines[k]):
                    fn_start = k
                    break
            if fn_start is None:
                skipped.append((idx + 1, ns, "找不到所属函数"))
                continue
            fb = clean.find("{", offs[fn_start])
            fe = match_pair(fb, "{", "}")
            end_line = line_of(fe)
            # 收尾括号后面可能还跟着 `,`（对象方法）或 `;`，必须原样留下
            after_brace = raw[fe + 1: offs[end_line]].strip()
        else:
            after_brace = ""
        if end_line <= bend_line:
            skipped.append((idx + 1, ns, "函数尾在块尾之前（边界可疑）"))
            continue
        plans.append(dict(ns=ns, kind=kind, s=idx + 1, body=body, end_line=end_line, after=after_brace,
                          indent=re.match(r"[ \t]*", ln).group(0)))

    print("计划 %d 处%s" % (len(plans), "" if apply else "（dry-run）"))
    agg = collections.Counter((p["ns"], p["kind"]) for p in plans)
    for (ns, kind), v in sorted(agg.items()):
        print("  %-16s %-14s %d" % (ns, kind, v))
    print("预计减少 %d 行" % sum(p["end_line"] - p["s"] + 1 - len(p["body"]) for p in plans))
    if skipped:
        print("跳过 %d 处：" % len(skipped))
        for s in skipped:
            print("  L%-5d %-16s %s" % s)

    if not apply:
        return
    shutil.copy2(F, os.path.join(r"E:\doubaozhuangyong\dafeiyu\.dfy-tmp",
                                 "legacy-app.js.before-degate2"))
    out = list(lines)
    for p in sorted(plans, key=lambda x: -x["s"]):
        body = [x[2:] if x.startswith("  ") else x for x in p["body"]]
        if p["kind"] == "INLINE_RETURN" and body:
            body[0] = p["indent"] + body[0]
        if p["kind"] != "IF_ELSE":
            body = body + ["}" + p["after"]]
        out[p["s"] - 1: p["end_line"]] = body
    io.open(F, "w", encoding="utf-8", newline="").write("\n".join(out))
    print("已写 %s：%d → %d 行" % (os.path.basename(F), len(lines), len(out)))


main()


