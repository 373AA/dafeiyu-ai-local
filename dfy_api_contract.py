# -*- coding: utf-8 -*-
"""前后端接口契约（B 包 · 第一层）：把 `window.expose` 的方法面固化成可校验的清单。

解决什么问题
------------
主程序靠 `window.expose(...)` 一次性把两百多个函数塞给前端，前端用字符串调
`window.pywebview.api.<名字>(...)`。两边没有任何契约：后端改名、删函数、前端拼错，
都只能等用户点到那个按钮才会炸，而且报错只有一句 `'Api' object has no attribute`。

这个脚本把"后端暴露了什么""前端真的在调什么"两边静态算出来，落成
`docs/api_contract.json`，并提供漂移检查：

    python dfy_api_contract.py            # 生成 docs/api_contract.json + 打印报告
    python dfy_api_contract.py --check    # 与已提交的基线比对，有破坏性变化就退出码 1

三类问题会被指出来
------------------
1. **悬空调用**：前端在调，后端没暴露（改名/删函数后的残留，点了就报错）
2. **死面**：后端暴露了，但前端全仓一次都没提到（候选下线路由）
3. **重复暴露**：同一个函数被 expose 两次（pywebview 后者覆盖前者，行为取决于顺序）
"""
import ast
import json
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
MAIN_PY = os.path.join(ROOT, "大肥鱼AI.py")
OUT = os.path.join(ROOT, "docs", "api_contract.json")


def web_dir():
    """前端工程位置：环境变量优先；否则依次试仓库内 web、仓库上两级的 web。"""
    cands = [os.environ.get("DFY_WEB_DIR"),
             os.path.join(ROOT, "web"),
             os.path.normpath(os.path.join(ROOT, "..", "..", "web"))]
    for c in cands:
        if c and os.path.isdir(os.path.join(c, "src")):
            return c
    return None

# 前端里要扫的源码：TS 模块 + 未打包的 legacy 单文件；dist 是产物，不参与
FRONT_SUFFIX = (".ts", ".js", ".html")
SKIP_DIRS = {"node_modules", "dist", "__pycache__", ".git", "tests", "probes", "archive"}
SKIP_PREFIX = ("dist.", "dist-", ".vite")

CALL_DOT = re.compile(r"pywebview\s*\.\s*api\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)")
CALL_IDX = re.compile(r"pywebview\s*\.\s*api\s*\[\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]\s*\]")
LOOSE = re.compile(r"\.\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(")
QUOTED = re.compile(r"['\"]([A-Za-z_][A-Za-z0-9_]{2,})['\"]")
BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
# 文档里的占位名，别当成真调用
PLACEHOLDERS = {"xxx", "foo", "bar", "baz", "method", "name", "method_name"}
# 新前端统一桥的写法：`api()?.policy_pre?.(...)`，可选链把 `.名字(` 拆成了 `?.名字?.(`，
# 旧的 LOOSE 正则匹配不到，会把活着的接口误判成死面（policy_pre/after/round 就被误判过）。
OPT_CALL = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\?\.\s*\(")


def exposed_names():
    """静态解析 大肥鱼AI.py 里 window.expose(...) 的参数，返回 (名字列表, 是否含动态来源)。"""
    src = open(MAIN_PY, encoding="utf-8").read()
    tree = ast.parse(src)
    target = None
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "expose"):
            target = node
            break
    if target is None:
        raise SystemExit("没找到 window.expose(...)，主文件结构变了？")

    names, dynamic = [], set()
    WRAPPERS = {"_safe_api", "_wrap", "api"}

    def take(expr, skip=frozenset()):
        """从 expose 的参数树里捞出被暴露的函数名；全大写常量视作运行期动态来源。"""
        if isinstance(expr, ast.Name):
            if expr.id in skip or expr.id in WRAPPERS:
                return
            if expr.id.isupper():
                dynamic.add(expr.id)
            else:
                names.append(expr.id)
        elif isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
            for elt in expr.elts:
                take(elt, skip)
        elif isinstance(expr, ast.Starred):
            take(expr.value, skip)
        elif isinstance(expr, ast.IfExp):
            take(expr.body, skip)
            take(expr.orelse, skip)
        elif isinstance(expr, ast.BinOp):
            take(expr.left, skip)
            take(expr.right, skip)
        elif isinstance(expr, ast.ListComp):
            inner = skip | {g.target.id for g in expr.generators if isinstance(g.target, ast.Name)}
            for g in expr.generators:
                take(g.iter, inner)
        elif isinstance(expr, ast.Call):
            for arg in expr.args:
                take(arg, skip)

    for arg in target.args:
        take(arg)
    return names, sorted(dynamic)


def frontend_files():
    base_dir = web_dir()
    if not base_dir:
        print("!! 找不到前端工程（web/src），跳过前端扫描；可用 DFY_WEB_DIR 指定")
        return []
    out = []
    for base, dirs, files in os.walk(base_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(SKIP_PREFIX)]
        for fn in files:
            if fn.endswith(FRONT_SUFFIX):
                out.append(os.path.join(base, fn))
    return out


def scan_frontend(backend):
    """返回 (严格调用表, 被引用集合)。

    严格 = 直接写 `pywebview.api.X`（最可靠，用来找悬空调用）；
    被引用 = 任意 `.X(` 或 `'X'`（新前端的统一桥是 api.call('X', ...) 字符串形式，
    所以字符串也算引用，否则会把活着的接口误判成死面）。
    """
    calls, referenced = {}, set()
    for path in frontend_files():
        rel = os.path.relpath(path, ROOT)
        try:
            raw = open(path, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        txt = BLOCK_COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), raw)
        for i, line in enumerate(txt.splitlines(), 1):
            for m in CALL_DOT.finditer(line):
                calls.setdefault(m.group(1), []).append([rel, i])
            for m in CALL_IDX.finditer(line):
                calls.setdefault(m.group(1), []).append([rel, i])
        for m in LOOSE.finditer(txt):
            nm = m.group(1)
            if nm in backend:
                referenced.add(nm)
        for m in OPT_CALL.finditer(txt):
            nm = m.group(1)
            if nm in backend:
                referenced.add(nm)
        for m in QUOTED.finditer(txt):
            nm = m.group(1)
            if nm in backend:
                referenced.add(nm)
    for bad in PLACEHOLDERS:
        calls.pop(bad, None)
    return calls, referenced


def plugin_names():
    """插件模块必须有 `apis()`，返回要暴露给前端的函数列表（见 plugins/__init__.py）。

    静态解析每个 plugins/*.py 里 apis() 的返回值，把裸 Name 收进来；
    解析不到返回值的文件单独列出，别让它们悄悄逃出契约。
    """
    pdir = os.path.join(ROOT, "plugins")
    found, opaque = set(), []
    if not os.path.isdir(pdir):
        return found, opaque
    for fn in sorted(os.listdir(pdir)):
        if not fn.endswith(".py") or fn.startswith("_"):
            continue
        path = os.path.join(pdir, fn)
        try:
            tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
        except SyntaxError:
            opaque.append(fn)
            continue
        hit = False
        saw_apis = False
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "apis":
                saw_apis = True
                hit = True          # 有 apis() 但返回空列表是合法写法（如 qq_chat 说自己不重复暴露）
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Return) and sub.value is not None:
                        stack = [sub.value]
                        while stack:
                            e = stack.pop()
                            if isinstance(e, ast.Name):
                                found.add(e.id)
                            elif isinstance(e, (ast.List, ast.Tuple, ast.Set)):
                                stack.extend(e.elts)
                            elif isinstance(e, ast.IfExp):
                                stack.extend([e.body, e.orelse])
        if not (hit and saw_apis):
            opaque.append(fn)
    return found, opaque


def build():
    names, dynamic = exposed_names()
    backend = sorted(set(names))
    dupes = sorted({n for n in names if names.count(n) > 1})
    plug, opaque = plugin_names()
    surface = set(backend) | plug
    overlap = sorted(set(backend) & plug)   # 核心和插件都暴露 → 先注册的后注册的谁覆盖谁看加载顺序
    calls, referenced = scan_frontend(surface)
    missing = sorted(n for n in calls if n not in surface)
    dead = sorted(n for n in backend if n not in referenced)
    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "backend_count": len(backend),
        "plugin_count": len(plug),
        "surface_count": len(surface),
        "plugin_opaque": opaque,
        "core_plugin_overlap": overlap,
        "dynamic_sources": dynamic,
        "backend": backend,
        "plugin": sorted(plug),
        "duplicates": dupes,
        "frontend_called": {k: calls[k] for k in sorted(calls)},
        "missing_in_backend": missing,
        "never_referenced": dead,
    }


def report(c):
    print("后端 expose %d 个 + 插件 %d 个 = 接口面 %d（动态来源：%s）"
          % (c["backend_count"], c["plugin_count"], c["surface_count"],
             ", ".join(c["dynamic_sources"]) or "无"))
    if c["plugin_opaque"]:
        print("  !! 这些插件没有可解析的 apis()，其接口未计入：%s" % c["plugin_opaque"])
    if c["core_plugin_overlap"]:
        print("  !! 核心与插件都暴露（同名覆盖，看加载顺序）：%s" % c["core_plugin_overlap"])
    print("前端严格调用 %d 个不同方法" % len(c["frontend_called"]))
    print("\n[1] 悬空调用（前端在调 / 后端没暴露）：%d" % len(c["missing_in_backend"]))
    for n in c["missing_in_backend"]:
        where = c["frontend_called"][n][:3]
        print("   %-28s %s" % (n, where))
    print("\n[2] 重复暴露：%d  %s" % (len(c["duplicates"]), c["duplicates"]))
    print("\n[3] 死面（后端暴露 / 前端一次没提）：%d" % len(c["never_referenced"]))
    if c["never_referenced"]:
        line = "   "
        for n in c["never_referenced"]:
            if len(line) + len(n) > 96:
                print(line)
                line = "   "
            line += n + " "
        print(line)


def check():
    if not os.path.exists(OUT):
        print("没有基线 %s，先跑一次不带 --check 的生成。" % os.path.relpath(OUT, ROOT))
        return 2
    base = json.load(open(OUT, encoding="utf-8"))
    cur = build()
    bad = 0

    gone = sorted(set(base["backend"]) - set(cur["backend"]))
    if gone:
        print("破坏性：%d 个后端方法消失了（前端可能还在调）" % len(gone))
        for n in gone:
            users = base["frontend_called"].get(n, [])
            print("   %-28s 前端引用 %d 处 %s" % (n, len(users), users[:2]))
        bad += len(gone)

    new_missing = sorted(set(cur["missing_in_backend"]) - set(base["missing_in_backend"]))
    if new_missing:
        print("新增悬空调用：%s" % new_missing)
        bad += len(new_missing)

    if cur["duplicates"] != base["duplicates"]:
        print("重复暴露变化：%s -> %s" % (base["duplicates"], cur["duplicates"]))
        bad += 1

    if cur["core_plugin_overlap"] != base.get("core_plugin_overlap", []):
        print("核心/插件重名变化：%s -> %s"
              % (base.get("core_plugin_overlap"), cur["core_plugin_overlap"]))
        bad += 1

    added = sorted(set(cur["backend"]) - set(base["backend"]))
    if added:
        print("提示：新增 %d 个后端方法（不阻断）：%s" % (len(added), added[:10]))

    if bad == 0:
        print("契约检查通过：后端 %d / 前端调用 %d / 悬空 %d"
              % (cur["backend_count"], len(cur["frontend_called"]), len(cur["missing_in_backend"])))
    return 0 if bad == 0 else 1


def main(argv):
    if "--check" in argv:
        return check()
    c = build()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=1)
    report(c)
    print("\n已写 %s" % os.path.relpath(OUT, ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))