# -*- coding: utf-8 -*-
"""重复实现检查：同一个函数名在多个文件里各写一份。

踩过的坑（2026-12-15）：`_wb_chat_stream` 在 `大肥鱼AI.py` 和 `dfy_core.py`
各有一份，一个用 `qwen3-vl:2b`、一个用 `qwen2.5vl:7b`，连预算和 think 都不同
——同一个「看截图说话」的功能，从不同入口进来行为不一样，而且没人发现。

判据（只报「同名 + 体量相近 + 不同文件」）：
    同名的函数在 >=2 个文件里都有定义，且最大最小行数之比 <= 3
    （体量差太远的多半是同名的巧合，比如 `main()`）

用法：
    python dfy_dup_check.py             # 列清单
    python dfy_dup_check.py --check      # 超过基线就红
    python dfy_dup_check.py --update     # 清理后刷基线
"""
import ast
import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.join(ROOT, "docs", "dup_funcs_baseline.json")

SKIP_DIR = {".git", "__pycache__", "venv", "dist", "node_modules", ".dfy-tmp",
            "pet_repo", "dsh_web", "qqbot_core", "site", "site-home", "archive",
            "dist-site", "downloads", "design-source", "probes", "tests",
            "tools"}

# 这些名字太通用，重名是正常的
IGNORE = {"main", "run", "test", "setup", "reset", "clone", "info", "status",
          "start", "stop", "close", "open", "save", "load", "init", "get",
          "set", "post", "get_state", "on_event", "handler"}


def collect():
    where = {}
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIR]
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            p = os.path.join(dirpath, fn)
            rel = os.path.relpath(p, ROOT)
            try:
                tree = ast.parse(io.open(p, encoding="utf-8").read())
            except Exception:
                continue
            for node in tree.body:      # 只看顶层，避免闭包噪声
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    n = (node.end_lineno or node.lineno) - node.lineno + 1
                    if n < 8 or node.name in IGNORE:
                        continue
                    where.setdefault(node.name, []).append((rel, node.lineno, n))
    out = {}
    for name, rows in where.items():
        files = {r[0] for r in rows}
        if len(files) < 2:
            continue
        sizes = [r[2] for r in rows]
        if min(sizes) and max(sizes) / min(sizes) > 3:
            continue
        out[name] = sorted(rows)
    return out


def main(argv):
    dups = collect()
    for name in sorted(dups, key=lambda k: -max(r[2] for r in dups[k])):
        print("-- %s()" % name)
        for rel, ln, n in dups[name]:
            print("     %-28s L%-5d %4d 行" % (rel, ln, n))
    print("\n重复实现：%d 组" % len(dups))

    if "--update" in argv:
        os.makedirs(os.path.dirname(BASE), exist_ok=True)
        json.dump(sorted(dups), io.open(BASE, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)
        print("已刷基线：%d 组" % len(dups))
        return 0
    if "--check" not in argv:
        return 0

    if not os.path.exists(BASE):
        print("缺基线，先跑 --update")
        return 2
    old = set(json.load(io.open(BASE, encoding="utf-8")))
    new = sorted(set(dups) - old)
    if new:
        print("✗ 新增重复实现：%s" % ", ".join(new))
        print("  同一功能只留一份；要么合并，要么在此登记豁免后刷基线。")
        return 1
    print("结论：通过（%d 组，无新增）" % len(dups))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))