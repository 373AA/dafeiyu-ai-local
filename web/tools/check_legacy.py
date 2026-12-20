# -*- coding: utf-8 -*-
"""legacy-app.js 瘦身守卫：防止老实现回退分支被重新塞回来。

用法：
    python tools/check_legacy.py            # 检查
    python tools/check_legacy.py --update    # 达标后刷新基线

判据（全部必须满足才算通过）：
  1) 行数不超过基线（只许往下走）
  2) 块形门控（if(...legacyOn()){）数量不超过基线
  3) legacyOn() 总出现次数不超过基线
  4) 必需的 TS 模块命名空间全部还在（否则删门控会把功能删空）
  5) _dfyCheckModules 启动期点名函数还在
  6) node --check 语法通过（找不到 node 时跳过并提示）
"""
import io
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.dirname(HERE)
JS = os.path.join(WEB, "public", "legacy-app.js")
BASE = os.path.join(HERE, "legacy_baseline.json")

REQUIRED_NS = [
    "__dfyModel", "__dfyCloud", "__dfySettings", "__dfyEngine",
    "__dfyHubPages", "__dfyHubBili", "__dfyHubQQ", "__dfyHubSwitch",
    "__dfyHubSoul",
]

BLOCK_RE = re.compile(r"legacyOn\(\)\s*\)\s*\{")
CALL_RE = re.compile(r"legacyOn\(\)")


def measure():
    text = io.open(JS, encoding="utf-8").read()
    lines = text.split("\n")
    return {
        "lines": len([x for x in lines if x.strip()]),
        "total_lines": len(lines),
        "block_gates": len(BLOCK_RE.findall(text)),
        "gate_calls": len(CALL_RE.findall(text)),
        "required_ns": REQUIRED_NS,
        "has_check_modules": "_dfyCheckModules" in text,
    }


def main(argv):
    cur = measure()
    if "--update" in argv:
        json.dump(cur, io.open(BASE, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)
        print("已刷新基线：%d 行 / 块门控 %d / 门控调用 %d"
              % (cur["lines"], cur["block_gates"], cur["gate_calls"]))
        return 0

    if not os.path.exists(BASE):
        print("缺少基线文件 %s，先跑 --update" % BASE)
        return 2
    base = json.load(io.open(BASE, encoding="utf-8"))

    bad = []
    for k in ("lines", "block_gates", "gate_calls"):
        if cur[k] > base.get(k, 0):
            bad.append("%s 退化：%d > 基线 %d" % (k, cur[k], base.get(k, 0)))

    text = io.open(JS, encoding="utf-8").read()
    for ns in base.get("required_ns", REQUIRED_NS):
        if ns not in text:
            bad.append("命名空间缺失：%s" % ns)
    if not cur["has_check_modules"]:
        bad.append("_dfyCheckModules 不见了（启动期点名校验被删）")

    node = None
    for cand in ("node", "node.exe"):
        try:
            subprocess.run([cand, "--version"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=True)
            node = cand
            break
        except Exception:
            continue
    if node:
        r = subprocess.run([node, "--check", JS], capture_output=True, text=True)
        if r.returncode != 0:
            bad.append("node --check 失败：" + (r.stderr or "").strip()[:400])
    else:
        print("提示：没找到 node，跳过语法检查")

    print("现状：%d 行 / 块门控 %d / 门控调用 %d（基线 %d / %d / %d）"
          % (cur["lines"], cur["block_gates"], cur["gate_calls"],
             base.get("lines", 0), base.get("block_gates", 0),
             base.get("gate_calls", 0)))
    if bad:
        for b in bad:
            print("   ✗ " + b)
        print("结论：不通过")
        return 1
    print("结论：通过")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))