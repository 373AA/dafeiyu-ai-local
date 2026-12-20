# -*- coding: utf-8 -*-
"""全仓唯一的路径来源（D 包第一层）。

背景
----
改之前，同一个"数据目录"在代码里有三种算法：

    主文件 L83/84/90:  os.environ.get("DFY_DATA_DIR") or r"D:\\本地部署大肥鱼环境\\data"
    主文件 L971:      os.environ.get("DFY_DATA_DIR") or <源码目录>/data
    主文件 L5085:     os.environ.get("DFY_DATA_DIR") or <源码目录>/data

环境变量在的时候它们一致；**不在的时候就分裂了**——聊天记录、记忆、设置跑去一个早就
不存在的 `D:\\本地部署大肥鱼环境\\data`，知识库和另几处却落在源码目录的 `data`。
用户看到的现象是"换台机器/重装后记忆没了、设置全空"，而且不报错。

这里把解析规则收敛成一处，顺序固定、可打印、可测试：

    1. 环境变量 DFY_DATA_DIR / DFY_CACHE_DIR（部署脚本、桌宠、QQ 桥接都靠它对齐）
    2. 打包运行时（sys.frozen）：exe 同目录的 data / cache
    3. 源码运行：源码目录的 data / cache

只认这三种。原来那条指向 `D:\\本地部署大肥鱼环境` 的兜底**删掉**——过期路径不该
作为默认值存在，出错要出在明处。

命令行：

    python dfy_paths.py            # 打印当前解析结果
    python dfy_paths.py --check     # 扫描全仓硬编码盘符，与基线比对（D 包进度表）
"""
import json
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
CHECK_BASELINE = os.path.join(BASE, "docs", "paths_baseline.json")

# 明显过期、不该再出现的路径片段
STALE = ("本地部署大肥鱼环境", "D:\\大肥鱼缓存")

# 盘符字面量：字母 + 冒号 + 反斜杠；或 / 但不能是 URL 里的 //
DRIVE_LITERAL = re.compile(r"""['"]([A-Za-z]:(?:\\{1,2}|/(?!/))[^'"]{2,80})['"]""")
SKIP_DIRS = {".git", "venv", "__pycache__", "node_modules", "dist", "build",
             ".dfy-tmp", "tests", "models", "ds图片", "archive"}

# 外部程序目录：装哪儿由用户决定，代码里留默认值 + 环境变量覆盖即可，
# 不纳入"我们的数据路径"收敛范围（但仍会出现在清单里，方便一眼看到）。
EXTERNAL_PREFIX = ("D:\\nodejs", "D:\\NapCat", "D:\\QQ", "D:\\大肥鱼QQ", "D:\\DeepBuddy",
                   "D:\\hindsight-server", "E:\\Applio", "D:\\本地部署大肥鱼环境\\venv312")
# 本文件自己是规则文档，正文里必然出现旧路径示例，不参与扫描
SELF_SKIP = {os.path.basename(__file__)}


def src_dir():
    """源码/安装目录：打包后是 _MEIPASS，源码运行是本文件所在目录。"""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return sys._MEIPASS
    return BASE


def app_dir():
    """程序可执行体所在目录（打包后是 exe 目录，源码运行同 src_dir）。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return BASE


def frozen():
    return bool(getattr(sys, "frozen", False))


def _resolve(env_name, sub, frozen_dir=None):
    v = os.environ.get(env_name)
    if v:
        return os.path.abspath(v)
    if frozen():
        return os.path.join(frozen_dir or app_dir(), sub)
    return os.path.join(BASE, sub)


def data_dir():
    """聊天记录、记忆、设置、插件状态都落这儿。"""
    return _resolve("DFY_DATA_DIR", "data")


def cache_dir():
    """日志、截图、探针输出、临时文件。"""
    return _resolve("DFY_CACHE_DIR", "cache")


def models_dir():
    return _resolve("DFY_MODELS_DIR", "models")


def ensure(path):
    """确保目录存在；建不了就返回原路径（由调用方决定要不要硬失败）。"""
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        pass
    return path


def settings_file():
    # 打包后与 Qt 版共用 data\settings.json；源码模式沿用历史位置 ds图片\settings.json
    if frozen():
        return os.path.join(data_dir(), "settings.json")
    return os.path.join(BASE, "ds图片", "settings.json")


def chats_file():
    return os.path.join(data_dir(), "chats.json")


def memory_file():
    return os.path.join(data_dir(), "memory.json")


def mood_file():
    """情绪状态由 mood_watcher 写在记忆文件旁边。"""
    return os.path.join(data_dir(), "mood.json")


def kb_dir():
    return os.path.join(data_dir(), "library")


def avatar_file():
    return os.path.join(data_dir() if frozen() else os.path.join(BASE, "ds图片"),
                        "user_avatar.jpg")


def wv2_profile():
    """WebView2 的独立用户数据目录（缓存/登录态都在里面，换目录等于换浏览器身份）。"""
    return _resolve("DFY_WV2_PROFILE", os.path.join("cache", "wv2_profile"))


def describe():
    return {
        "frozen": frozen(),
        "src": src_dir(),
        "app": app_dir(),
        "data": data_dir(),
        "cache": cache_dir(),
        "models": models_dir(),
        "settings": settings_file(),
        "from_env": {k: os.environ.get(k) for k in
                     ("DFY_DATA_DIR", "DFY_CACHE_DIR", "DFY_MODELS_DIR") if os.environ.get(k)},
    }


# ---------------------------------------------------------------- D 包进度检查
def scan_hardcoded(root=None):
    """扫全仓带盘符的字符串字面量，返回 {相对路径: [片段...]}。

    EXTERNAL_PREFIX 里的外部程序目录不计入（它们本来就该由用户决定装哪儿）。
    """
    root = root or BASE
    out = {}
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fn in files:
            if not fn.endswith(".py"):
                continue
            path = os.path.join(base, fn)
            rel = os.path.relpath(path, root)
            if rel in SELF_SKIP:
                continue
            try:
                txt = open(path, encoding="utf-8", errors="ignore").read()
            except OSError:
                continue
            hits = sorted({m.group(1) for m in DRIVE_LITERAL.finditer(txt)
                           if not any(m.group(1).lower().startswith(p.lower())
                                      for p in EXTERNAL_PREFIX)})
            if hits:
                out[rel] = hits
    return out


def check(root=None):
    """与基线比对：只允许减少，不允许新增（新增即退出码 1）。"""
    cur = scan_hardcoded(root)
    total = sum(len(v) for v in cur.values())
    stale = {k: [s for s in v if any(t in s for t in STALE)] for k, v in cur.items()}
    stale = {k: v for k, v in stale.items() if v}
    # 一次性开发脚本（tools/ 诊断、tests/ 对照）不在运行时路径上，
    # 里面指向早就搬走的旧目录也无所谓，单列出来不跟生产代码混着看。
    def _is_dev(k):
        return k.split(os.sep)[0] in ("tools", "tests") or k.startswith("packaging")

    if not os.path.exists(CHECK_BASELINE):
        os.makedirs(os.path.dirname(CHECK_BASELINE), exist_ok=True)
        json.dump({"files": cur, "total": total},
                  open(CHECK_BASELINE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("已建立基线：%d 个文件 / %d 处盘符字面量" % (len(cur), total))
        return 0
    base = json.load(open(CHECK_BASELINE, encoding="utf-8"))["files"]
    added = {k: [s for s in v if s not in base.get(k, [])] for k, v in cur.items()}
    added = {k: v for k, v in added.items() if v}
    removed = sum(len(v) for v in base.values()) - total
    print("当前：%d 个文件 / %d 处（基线 %d 处，净变化 %+d）"
          % (len(cur), total, sum(len(v) for v in base.values()), -removed))
    for label, group in (("生产代码（运行时路径）", {k: v for k, v in stale.items() if not _is_dev(k)}),
                         ("开发脚本（不在运行时路径上）", {k: v for k, v in stale.items() if _is_dev(k)})):
        if group:
            print("含过期路径 · %s：" % label)
            for k, v in group.items():
                print("   %-28s %s" % (k, v))
    if added:
        print("新增硬编码（应改用 dfy_paths）：")
        for k, v in added.items():
            print("   %-28s %s" % (k, v))
        return 1
    print("没有新增硬编码盘符。")
    return 0


def _main(argv):
    if "--check" in argv:
        return check()
    d = describe()
    print("打包运行：%s" % d["frozen"])
    print("源码目录：%s" % d["src"])
    print("程序目录：%s" % d["app"])
    print("数据目录：%s" % d["data"])
    print("缓存目录：%s" % d["cache"])
    print("模型目录：%s" % d["models"])
    print("设置文件：%s" % d["settings"])
    print("环境变量：%s" % (d["from_env"] or "（未设置，走默认）"))
    for k in ("data", "cache"):
        p = d[k]
        print("  %s 存在：%s" % (p, os.path.isdir(p)))
    return 0


def _selftest():
    """离线自检：环境变量优先级 / 目录落点 / ensure / scan_hardcoded 过滤外部目录。不碰真实 data。"""
    import shutil
    import tempfile
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  << " + str(detail)[:240]))
        if not cond:
            ok = False

    keys = ("DFY_DATA_DIR", "DFY_CACHE_DIR", "DFY_MODELS_DIR")
    saved = {k: os.environ.get(k) for k in keys}
    tmp = tempfile.mkdtemp(prefix="dfy_paths_selftest_")
    try:
        d, c, m = (os.path.join(tmp, x) for x in ("data", "cache", "models"))
        os.environ["DFY_DATA_DIR"], os.environ["DFY_CACHE_DIR"], os.environ["DFY_MODELS_DIR"] = d, c, m
        chk("src_dir/app_dir = repo", src_dir() == BASE and app_dir() == BASE and not frozen())
        chk("env overrides win & abs", data_dir() == os.path.abspath(d) and cache_dir() == os.path.abspath(c)
            and models_dir() == os.path.abspath(m), (data_dir(), cache_dir(), models_dir()))
        chk("ensure creates dir", ensure(d) == d and os.path.isdir(d))
        chk("data files derive from data_dir",
            chats_file() == os.path.join(os.path.abspath(d), "chats.json")
            and memory_file() == os.path.join(os.path.abspath(d), "memory.json")
            and mood_file() == os.path.join(os.path.abspath(d), "mood.json")
            and kb_dir() == os.path.join(os.path.abspath(d), "library"))
        chk("settings_file source mode under BASE",
            settings_file() == os.path.join(BASE, "ds图片", "settings.json"), settings_file())
        desc = describe()
        chk("describe reports paths", desc.get("src") == BASE and desc.get("data") == os.path.abspath(d)
            and desc.get("cache") == os.path.abspath(c), desc)

        scan_root = os.path.join(tmp, "scan")
        os.makedirs(scan_root)
        with open(os.path.join(scan_root, "a.py"), "w", encoding="utf-8") as f:
            f.write('P = "G:/foo/bar"\nQ = "not a path"\n')
        with open(os.path.join(scan_root, "b.py"), "w", encoding="utf-8") as f:
            f.write('P = r"D:\\nodejs\\app"\n')
        hits = scan_hardcoded(scan_root)
        chk("scan_hardcoded finds drive literal", "a.py" in hits and "G:/foo/bar" in hits["a.py"], hits)
        chk("scan_hardcoded skips EXTERNAL_PREFIX", "b.py" not in hits, hits)
        chk("STALE markers present", "本地部署大肥鱼环境" in STALE and "D:\\大肥鱼缓存" in STALE)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    sys.exit(_main(sys.argv[1:]))