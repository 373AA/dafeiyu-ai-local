# -*- coding: utf-8 -*-
"""验收探针装载器。

为什么要有它：主文件 `大肥鱼AI.py` 里原本混着 68 个 `_run_*` 验收探针和 61 个
`_*_JS` 前端夹具（约 7.8 千行，占全文一半），和业务代码逐段交错。现在它们按主题
放在 `tests/probes/`，由本模块 exec 回主模块的命名空间——探针里引用的 os、路径
变量、业务函数、`_ui_push`、`window.evaluate_js` 照旧可见，探针源码一行都不用改。

主文件只留一句：

    import dfy_probes as _dfy_probes
    _dfy_probes.load(globals())

触发点仍是原来的环境变量门控（`DFY_AGENTTEST=1` 之类），行为完全不变。

命令行（不需要起主程序）：

    python dfy_probes.py list       # 探针名 → 所在文件
    python dfy_probes.py files      # 文件清单与行数
    python dfy_probes.py check      # 语法检查 + 重名检查
    python dfy_probes.py check-main # 守卫：生产文件里不许再出现 def _run_*
"""
import ast
import os
import sys

_FILES_CACHE = None


def base_dir():
    """探针根目录。源码跑用 __file__；打包后落在 _MEIPASS。"""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))


def probe_dir():
    return os.path.join(base_dir(), "tests", "probes")


def files():
    """按文件名排序返回探针文件绝对路径（跳过 __init__ 与 _ 开头的私有文件）。"""
    global _FILES_CACHE
    if _FILES_CACHE is not None:
        return list(_FILES_CACHE)
    d = probe_dir()
    if not os.path.isdir(d):
        _FILES_CACHE = []
        return []
    out = []
    for fn in sorted(os.listdir(d)):
        if fn.endswith(".py") and not fn.startswith("_"):
            out.append(os.path.join(d, fn))
    _FILES_CACHE = out
    return list(out)


def load(ns, force=False):
    """把 tests/probes/*.py 里的定义 exec 进 ns（主模块传 globals()）。

    返回本次装载的文件名列表；已装载过且未指定 force 时为空列表。
    探针目录缺失只在 stderr 提一句，不阻断主程序启动——验收代码不该拖垮生产。
    """
    if ns.get("_DFY_PROBES_LOADED") and not force:
        return []
    fs = files()
    if not fs:
        sys.stderr.write("[dfy_probes] 未找到探针目录：%s\n" % probe_dir())
        return []
    seen = {}
    loaded = []
    for path in fs:
        with open(path, encoding="utf-8") as f:
            code = compile(f.read(), path, "exec")
        before = set(ns)
        exec(code, ns)
        # 重名只说一次，别在启动时刷屏
        for name in set(ns) - before:
            if name in seen:
                sys.stderr.write("[dfy_probes] 重名定义 %s：%s 覆盖了 %s\n"
                                 % (name, os.path.basename(path), seen[name]))
            seen[name] = os.path.basename(path)
        loaded.append(os.path.basename(path))
    ns["_DFY_PROBES_LOADED"] = True
    ns["_DFY_PROBES_FILES"] = loaded
    return loaded


def names(ns=None):
    """探针名列表。给了 ns 就按命名空间取，没给就静态扫文件。"""
    if ns is not None:
        return sorted(k for k in ns if k.startswith("_run_"))
    out = []
    for path, tree in _parsed():
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name.startswith("_run_"):
                out.append(node.name)
    return sorted(out)


def run(name, ns):
    """按名字跑一个探针（名字不用带括号）。"""
    load(ns)
    fn = ns.get(name)
    if fn is None:
        raise KeyError("没有这个探针：%s" % name)
    return fn()


def _parsed():
    out = []
    for path in files():
        with open(path, encoding="utf-8") as f:
            out.append((path, ast.parse(f.read(), filename=path)))
    return out


def _main(argv):
    cmd = (argv[1] if len(argv) > 1 else "list").lower()
    if cmd == "files":
        for path in files():
            with open(path, encoding="utf-8") as f:
                n = sum(1 for _ in f)
            print("%-14s %5d 行  %s" % (os.path.basename(path), n, path))
        return 0
    if cmd == "check":
        bad = 0
        seen = {}
        for path, tree in _parsed():
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and node.name.startswith("_run_"):
                    if node.name in seen:
                        print("重名：%s（%s 与 %s）" % (node.name, seen[node.name], path))
                        bad += 1
                    seen[node.name] = path
        print("语法检查通过，%d 个探针，%d 个重名" % (len(seen), bad))
        return 1 if bad else 0
    if cmd == "check-main":
        # 硬规矩守卫：生产文件里不许再出现 def _run_*（_run_python_gated 是业务函数，豁免）
        main_py = os.path.join(base_dir(), "大肥鱼AI.py")
        if not os.path.exists(main_py):
            print("找不到主文件：%s" % main_py)
            return 2
        tree = ast.parse(open(main_py, encoding="utf-8").read(), filename=main_py)
        bad = [n.name for n in tree.body
               if isinstance(n, ast.FunctionDef) and n.name.startswith("_run_")
               and n.name != "_run_python_gated"]
        if bad:
            print("主文件里又长出探针了（应写进 tests/probes/）：%s" % ", ".join(bad))
            return 1
        print("主文件干净：0 个 def _run_*")
        return 0
    by_file = {}
    for path, tree in _parsed():
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name.startswith("_run_"):
                by_file.setdefault(os.path.basename(path), []).append(node.name)
    for fn in sorted(by_file):
        print("%s (%d)" % (fn, len(by_file[fn])))
        for name in sorted(by_file[fn]):
            print("    " + name)
    print("合计 %d 个探针，%d 个文件" % (sum(len(v) for v in by_file.values()), len(by_file)))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
