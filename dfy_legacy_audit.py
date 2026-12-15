# -*- coding: utf-8 -*-
"""D 包前置盘点：legacy 开关（每个前端模块的 legacyOn() 回退开关）清点。

背景：新前端把 40 来个模块搬成了 TypeScript，每个模块都留了一个 `legacyOn()` 开关
（`window.__DFY_LEGACY_X` 或 `localStorage['dfy_x_legacy']`）。开关打开时走
`web/public/legacy-app.js` 里的老实现，关闭时走 TS 模块。

要回答的问题只有三个：
  1. 哪些开关**根本没人问**（老前端里一次都没调 `.legacyOn()`）→ 死开关，可删
  2. 哪些开关**老前端在问**（有回退分支）→ 在用，删之前要确认 TS 实现等价
  3. 哪些能力**只有老前端有**（TS 侧没有对应命名空间）→ 待迁，不能删 legacy

用法：
    python dfy_legacy_audit.py            # 生成 docs/legacy_switches.json + 打印表格
    python dfy_legacy_audit.py --check    # 开关数量比基线多就退出码 1（防止悄悄加开关）

只读，不改任何业务代码。
"""
import io
import json
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "docs", "legacy_switches.json")
FLAG_WIN = re.compile(r"__DFY_LEGACY_[A-Z0-9_]+")
FLAG_LS = re.compile(r"\bdfy_[a-z0-9_]+_legacy\b")
NS_ANY = re.compile(r"\b(__dfy[A-Za-z0-9_]+)\b")


def web_dir():
    for c in (os.environ.get("DFY_WEB_DIR"),
              os.path.normpath(os.path.join(BASE, "..", "..", "web")),
              os.path.join(BASE, "web")):
        if c and os.path.isdir(os.path.join(c, "src")):
            return c
    return ""


def read(p):
    try:
        return io.open(p, encoding="utf-8", errors="ignore").read()
    except OSError:
        return ""


def walk(root, exts, skip=("node_modules", ".git", "__pycache__", "dist")):
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not any(s in d for s in skip)]
        for fn in files:
            if fn.lower().endswith(exts):
                yield os.path.join(base, fn)


def collect(web):
    """返回 [{module, flags, ns, form, lines, gates, gate_ns}]。

    门控数怎么数：`legacyOn()` 是模块自己暴露的开关，老前端写
    `if(window.__dfyCloud && !window.__dfyCloud.legacyOn())`。
    所以「这个模块被老前端问了几次」= 它的命名空间在 legacy-app.js 里出现几次。
    模块的命名空间靠"文件里出现过、且 legacy-app.js 也认识的 __dfy* 名字"反查，
    这样 `w.__dfyChat = {...}` 那种别名赋值也能认出来。
    """
    legacy = read(os.path.join(web, "public", "legacy-app.js"))
    legacy_ns = set(NS_ANY.findall(legacy))
    mods = []
    for p in walk(os.path.join(web, "src"), (".ts",)):
        txt = read(p)
        if "legacyOn" not in txt:
            continue
        win = sorted(set(FLAG_WIN.findall(txt)))
        ls = sorted(set(FLAG_LS.findall(txt)))
        if not win and not ls:
            continue                     # 只有 legacyOn 实现、没有具体开关名：跳过
        own_ns = sorted(set(NS_ANY.findall(txt)))
        hit = [(n, legacy.count(n)) for n in own_ns if n in legacy_ns]
        hit.sort(key=lambda x: -x[1])
        gates = hit[0][1] if hit else 0
        mods.append({
            "module": os.path.basename(p),
            "flags": win + ls,
            "form": ("window+localStorage" if win and ls
                     else "window 全局" if win else "localStorage"),
            "namespaces": [n for n, _ in hit] or [],
            "gate_ns": hit[0][0] if hit else "",
            "lines": txt.count("\n") + 1,
            "gates": gates,
        })
    return mods


def probe_refs(repo, flags):
    n, files = 0, set()
    for p in walk(repo, (".py",)):
        txt = read(p)
        for f in flags:
            c = txt.count(f)
            if c:
                n += c
                files.add(os.path.relpath(p, repo))
    return n, sorted(files)


def main(argv):
    web = web_dir()
    if not web:
        print("!! 找不到前端工程（web/src）；可用 DFY_WEB_DIR 指定")
        return 2
    mods = collect(web)
    legacy = read(os.path.join(web, "public", "legacy-app.js"))

    # legacy-app.js 里用到、但 TS 侧没有对应模块的命名空间 → 只有老前端有的能力
    used_ns = set(re.findall(r"\bwindow\.(__dfy[A-Za-z0-9_]+)", legacy))
    have_ns = {n for m in mods for n in m["namespaces"]}
    only_legacy = sorted(used_ns - have_ns)

    rows = []
    for m in mods:
        n, files = probe_refs(BASE, m["flags"])
        if not m["gates"]:
            verdict = "死开关（老前端一次没问）"
        elif n:
            verdict = "在用·有对拍（探针切两面比过）"
        else:
            verdict = "在用·无对拍（删前要补对照）"
        rows.append(dict(m, probe_refs=n, probe_files=files, verdict=verdict))

    rows.sort(key=lambda r: (-r["gates"], r["module"]))
    data = {
        "web": web,
        "count": len(rows),
        "by_verdict": {
            "死开关": sum(1 for r in rows if not r["gates"]),
            "有对拍": sum(1 for r in rows if r["gates"] and r["probe_refs"]),
            "无对拍": sum(1 for r in rows if r["gates"] and not r["probe_refs"]),
        },
        "only_legacy_namespaces": only_legacy,
        "rows": rows,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    if "--check" in argv:
        if not os.path.exists(OUT):
            print("没有基线，先跑一次不带 --check 的")
            return 1
        base = json.load(io.open(OUT, encoding="utf-8"))["count"]
        print("开关数：当前 %d / 基线 %d" % (len(rows), base))
        if len(rows) > base:
            print("!! 新增了 legacy 开关，先想清楚是不是必要")
            return 1
        print("没有新增开关。")
        return 0

    json.dump(data, io.open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("开关 %d 个：死开关 %d / 在用·有对拍 %d / 在用·无对拍 %d；仅老前端有的能力 %d 个"
          % (len(rows), data["by_verdict"]["死开关"], data["by_verdict"]["有对拍"],
             data["by_verdict"]["无对拍"], len(only_legacy)))
    print("已写 %s\n" % os.path.relpath(OUT, BASE))
    print("%-22s %-14s %-20s %7s %5s %s"
          % ("模块", "开关形态", "命名空间", "老前端引用", "对拍", "判定"))
    for r in rows:
        print("%-22s %-14s %-20s %7d %5d %s"
              % (r["module"], r["form"], ",".join(r["namespaces"]) or "-",
                 r["gates"], r["probe_refs"], r["verdict"]))
    if only_legacy:
        print("\n只有老前端有的命名空间（TS 侧没有对应模块）:")
        for n in only_legacy:
            print("   " + n)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))