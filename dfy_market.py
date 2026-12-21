# -*- coding: utf-8 -*-
"""DSH 插件市场（原样复刻）。

数据来自 DSH 官方市场目录 https://awesome-dsh-plugin.com/plugins.json，
也就是 DSH 内置市场页看的那一份，所以列表、分类、描述、星标、下载量
完全一致。安装落点刻意与 DSH 相同：

  1. 包装进 E:/DSH-home/profiles/desktop/node_modules
  2. profile 的 package.json dependencies 记一行
  3. cordis.patch.yml 里登记启用

这样装完的东西在 DSH 里也是"已安装"，两边共用一份。

联网是硬要求：本模块不提供任何离线开关，拉不到目录就明确报错，
不会拿旧数据冒充最新（DSH 自己的实现也是这个原则）。
"""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import dfy_paths as _paths
try:
    import dfy_market_verify as _market_verify
except Exception as _mve:
    _market_verify = None
    print("[market] 验签模块不可用：%r" % (_mve,))

# ---------------------------------------------------------------- 路径

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(os.environ.get("DFY_CACHE_DIR") or os.path.join(_THIS_DIR, "cache"), "dsh_market")
# 暂存目录放缓存区（兼容宿主 dsh_host 已整体移除，不再借用它的 pkgstage）
STAGE_DIR = os.path.join(CACHE_DIR, "pkgstage")
# 部署根（数据目录的上一级）：skills / pnpm-store 这些同级目录都挂在这儿
_DEPLOY_ROOT = os.path.dirname(_paths.data_dir())
NODE_DIR = (os.environ.get("DFY_NODE_DIR") or r"D:\nodejs").strip()


def _home_is_complete(home):
    """这个 home 能不能真的把插件跑起来：内置包（dsh-llm / dsh-credentials）得能解析到。

    不再死认 profiles/desktop —— 现在工作区用的是 dfysdk，内置包还可能被
    提升到 home 顶层 node_modules。两处任一对得上就算完整。
    """
    for prof in ("dfysdk", "desktop"):
        nm = os.path.join(home, "profiles", prof, "node_modules", "@deepseek-ai")
        if (os.path.exists(os.path.join(nm, "dsh-llm"))
                and os.path.exists(os.path.join(nm, "dsh-credentials"))):
            return True
    nm2 = os.path.join(home, "node_modules", "@deepseek-ai")
    return (os.path.exists(os.path.join(nm2, "dsh-llm"))
            and os.path.exists(os.path.join(nm2, "dsh-credentials")))


def _looks_like_home(home):
    """有 profiles 目录就当成 DSH home（哪怕残缺）。"""
    return os.path.isdir(os.path.join(home, "profiles"))


def _data_root():
    """数据根目录：只认 dfy_paths（环境变量 → 打包同目录 → 源码目录）。"""
    return _paths.data_dir()


def _dsh_home_path():
    """DSH 数据目录（可移植）。

    优先级：环境变量 → 完整可用的 home（部署根\\dsh / 数据根\\dsh）。
    不写死任何盘符，换机不会崩。
    """
    v = (os.environ.get("DSH_HOME") or "").strip()
    data = _paths.data_dir()
    cands = []
    for c in (os.path.join(os.path.dirname(data), "dsh"), os.path.join(data, "dsh")):
        if c and c not in cands:
            cands.append(c)
    # 环境变量指过来但那是残缺副本（旧机器留下的 E:\DSH-home）：
    # 只要还能找到一份完整的 home，就换成完整的 —— 否则插件永远加载不了。
    if v and _looks_like_home(v) and not _home_is_complete(v):
        for c in cands:
            if c != v and os.path.isdir(c) and _home_is_complete(c):
                return c
        return v
    if v:
        return v
    for c in cands:
        if os.path.isdir(c) and _home_is_complete(c):
            return c
    for c in cands:
        if os.path.isdir(c):
            return c
    return os.path.join(data, "dsh")


def _dshwork_home():
    """与 dfy_dshsdk 用同一份 DSH home —— 这是唯一真源。

    历史坑（2026-12-14 定位）：市场自己那套兜底逻辑会把 home 算成
    <data>\\dsh（G:\\dafeiyu_v2\\data\\dsh），而那个目录根本不存在；工作区内核
    实际跑的是源码旁的 dsh_web\\dshhome。于是市场把「已装/启用」记在幽灵目录，
    真实 profile 一个字节都没变，表现为「市场显示装了、工作区/DSH 里没有」。
    """
    v = (os.environ.get("DFY_DSH_HOME") or "").strip()
    if v:
        return v
    cand = os.path.join(_THIS_DIR, "dsh_web", "dshhome")
    if os.path.isdir(os.path.join(cand, "profiles")):
        return cand
    return _dsh_home_path()


DSH_HOME = _dshwork_home()
# 工作区内核用的 profile（dfy_dshsdk.PROFILE 同值）。插件装这里才算真装上。
PROFILE = (os.environ.get("DFY_DSH_PROFILE") or "dfysdk").strip() or "dfysdk"
PROFILE_DIR = os.path.join(DSH_HOME, "profiles", PROFILE)
PROFILE_MODULES = os.path.join(PROFILE_DIR, "node_modules")
PROFILE_PKG = os.path.join(PROFILE_DIR, "package.json")
PATCH_FILE = os.path.join(PROFILE_DIR, "cordis.patch.yml")

# 还要照顾到的其它 profile：DSH 原生 web 页面用 web / dfyweb 启动，
# 它们以前完全看不到市场装的东西。装完会镜像过去（junction + deps + bundles）。
MIRROR_PROFILES = [p.strip() for p in
                   (os.environ.get("DFY_MARKET_MIRROR") or "web,dfyweb").split(",") if p.strip()]

# 共用技能根：插件包里自带的 skills\<技能>\SKILL.md 会联到这里。
# 主对话技能网关的 roots 只配了这一处，工作区内核的 $DSH_HOME/skills 也联到这里
# （dfy_dshsdk._link_shared_skills），所以挂一次两边都有。
SKILLS_HOME = (os.environ.get("DFY_SKILLS_DIR")
               or os.path.join(_DEPLOY_ROOT, "skills")).strip()

# git / github 类条目必须走系统代理，直连 GitHub 基本没速度（见用户环境约定）
GIT_PROXY = (os.environ.get("DFY_PROXY") or "http://127.0.0.1:7897").strip()

# 兼容宿主 dsh_host 与其 host-plugins.json 已移除；插件是否启用统一看
# PROFILE 的 package.json: dsh.profile.bundles。

CATALOG_URL = "https://awesome-dsh-plugin.com/plugins.json"
# 默认走国内镜像；镜像没收录的小包（如 @slyr/dsh-grill-me）可用 DFY_NPM_REGISTRY 临时切官方源。
NPM_REGISTRY = ((os.environ.get("DFY_NPM_REGISTRY") or "").strip()
                or "https://registry.npmmirror.com")
LOG_PATH = os.path.join(CACHE_DIR, "market.log")

# npm 可执行文件定位：不依赖父进程 PATH（pythonw 启动时往往没有 node/npm）。
# 优先用我们装在 D 盘的正式 Node，其次 DSH 自带 pnpm，最后才回退 PATH 里的 npm。
_NPM_CANDIDATES = [
    os.path.join(NODE_DIR, "npm.cmd"),
    os.path.join(NODE_DIR, "node_modules", "npm", "bin", "npm-cli.js"),  # 若走 node 直接执行，见下方 _find_npm
]


def _find_npm():
    """返回 ([可执行文件, ...前置参数]) 形式的 npm 启动命令。"""
    # 1) 固定路径的 npm.cmd（最可靠）
    for p in _NPM_CANDIDATES:
        if p.lower().endswith(".cmd") and os.path.isfile(p):
            return [p]
    # 2) PATH 里能找到的 npm（exe/cmd/bat 都算）
    found = shutil.which("npm")
    if found:
        return [found]
    # 3) 用 node 直接跑 npm-cli.js（引擎自带 node 优先，保证可移植）
    npm_js = os.path.join(NODE_DIR, "node_modules", "npm", "bin", "npm-cli.js")
    node_exe = ""
    for p in _node_candidates():
        if os.path.isfile(p):
            node_exe = p
            break
    if os.path.isfile(npm_js) and node_exe:
        return [node_exe, npm_js]
    # 4) 兜底：交给系统 PATH（可能失败，但保留原行为）
    return ["npm"]


def _node_candidates():
    """node 可执行文件的候选路径 —— 优先用 v2 自带运行时，保证可移植。"""
    out = []
    dfy_node = (os.environ.get("DFY_NODE") or "").strip()
    if dfy_node:
        out.append(dfy_node)
    rt = os.path.join(_THIS_DIR, "dsh_web", "dshhome", "dsh-runtimes",
                      "dsh-primary-runtime", "dependencies", "node", "bin", "node.exe")
    out.append(rt)
    out.append(os.path.join(_DEPLOY_ROOT, "node", "node.exe"))
    eng = (os.environ.get("DFY_ENGINE_DIR") or "").strip() or os.path.join(_DEPLOY_ROOT, "engine")
    out.append(os.path.join(eng, "resources", "runtime", "primary-runtime",
                            "dependencies", "node", "bin", "node.exe"))
    out.append(os.path.join(NODE_DIR, "node.exe"))
    return list(dict.fromkeys(out))


def _find_node():
    for p in _node_candidates():
        if os.path.isfile(p):
            return p
    return shutil.which("node") or "node"


CATALOG_FILE = os.path.join(CACHE_DIR, "catalog.json")
META_FILE = os.path.join(CACHE_DIR, "meta.json")
PID_FILE = os.path.join(CACHE_DIR, "ui.pid")

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_LOCK = threading.Lock()
_CAT = {"data": None, "at": 0.0, "fetching": False, "error": "", "total": 0}


def log(msg, level="INFO"):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        line = "[%s][%s] %s\n" % (time.strftime("%m-%d %H:%M:%S"), level, msg)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception as e:
        log("写文件失败 %s: %r" % (path, e), "WARN")
        return False


# ---------------------------------------------------------------- 目录

def _http(url, headers=None, timeout=120):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "Mozilla/5.0"})
    with _NO_PROXY.open(req, timeout=timeout) as r:
        return r.status, dict(r.headers), r.read()


def _load_disk_catalog():
    """磁盘缓存：只用于启动瞬间先出画面，随后一定会被联网结果替换。"""
    d = _read_json(CATALOG_FILE)
    if isinstance(d, dict) and d.get("plugins"):
        return d
    return None


def fetch_catalog(force=False, timeout=180):
    """联网拉目录。永远真联网，304 才允许复用上次结果。"""
    meta = _read_json(META_FILE, {}) or {}
    headers = {"User-Agent": "Mozilla/5.0"}
    if not force:
        if meta.get("etag"):
            headers["If-None-Match"] = meta["etag"]
        if meta.get("last_modified"):
            headers["If-Modified-Since"] = meta["last_modified"]
    try:
        code, hdrs, body = _http(CATALOG_URL, headers, timeout)
    except urllib.error.HTTPError as e:
        # 304 是 urllib 当作异常抛出来的"没变化"，不是失败
        if e.code == 304:
            d = _load_disk_catalog()
            if d:
                log("目录未变化（304），沿用上次结果")
                return {"ok": True, "data": d, "not_modified": True}
            return fetch_catalog(force=True, timeout=timeout)
        log("拉取目录失败：HTTP %s" % e.code, "ERROR")
        return {"ok": False, "error": "联网获取插件目录失败：HTTP %s" % e.code}
    except Exception as e:
        log("拉取目录失败：%r" % e, "ERROR")
        return {"ok": False, "error": "联网获取插件目录失败：%s" % e}

    if code == 304:
        d = _load_disk_catalog()
        if d:
            log("目录未变化（304），沿用上次结果")
            return {"ok": True, "data": d, "not_modified": True}
        # 304 但没有本地副本：无条件重拉
        return fetch_catalog(force=True, timeout=timeout)

    try:
        d = json.loads(body.decode("utf-8"))
        if not isinstance(d.get("plugins"), list) or not d["plugins"]:
            raise ValueError("目录为空")
    except Exception as e:
        log("目录解析失败：%r" % e, "ERROR")
        return {"ok": False, "error": "插件目录格式异常：%s" % e}

    for p in d["plugins"]:
        if isinstance(p.get("description"), dict):
            pass
        elif isinstance(p.get("description"), str):
            p["description"] = {"zh": p["description"], "en": p["description"]}

    _write_json(CATALOG_FILE, d)
    _write_json(META_FILE, {
        "etag": hdrs.get("ETag") or hdrs.get("etag") or "",
        "last_modified": hdrs.get("Last-Modified") or hdrs.get("last-modified") or "",
        "fetched_at": int(time.time()),
        "count": len(d["plugins"]),
    })
    log("目录已更新：%d 个插件" % len(d["plugins"]))
    return {"ok": True, "data": d}


def prime_async(force=False):
    """启动时先给旧画面，再后台换新（不阻塞窗口）。"""
    disk = _load_disk_catalog()
    meta = _read_json(META_FILE, {}) or {}
    fetched = int(meta.get("fetched_at") or 0)
    if disk:
        with _LOCK:
            _CAT["data"] = disk
            # 用真实的拉取时间，否则会被当成"刚刚更新过"而永不刷新
            _CAT["at"] = fetched or (time.time() - 7200)
            _CAT["total"] = len(disk["plugins"])
    if _CAT["fetching"]:
        return
    if not force and time.time() - fetched < 120:
        return

    def work():
        with _LOCK:
            _CAT["fetching"] = True
        try:
            r = fetch_catalog()
            if r.get("ok"):
                with _LOCK:
                    _CAT["data"] = r["data"]
                    _CAT["at"] = time.time()
                    _CAT["total"] = len(r["data"]["plugins"])
                    _CAT["error"] = ""
            else:
                with _LOCK:
                    _CAT["error"] = r.get("error", "")
        finally:
            with _LOCK:
                _CAT["fetching"] = False

    threading.Thread(target=work, daemon=True, name="market-catalog").start()


def catalog(force=False, wait=False):
    """取目录。wait=True 时同步等联网结果（搜索/分类首次调用用）。"""
    with _LOCK:
        if force:
            r = fetch_catalog(force=True)
            if r.get("ok"):
                _CAT["data"] = r["data"]
                _CAT["at"] = time.time()
                _CAT["total"] = len(r["data"]["plugins"])
                _CAT["error"] = ""
            else:
                _CAT["error"] = r.get("error", "")
        data = _CAT["data"]

    if data and not force:
        # 有旧数据就直接用，后台悄悄刷新
        if time.time() - _CAT["at"] > 600:
            prime_async()
        return data

    if not data and wait:
        r = fetch_catalog()
        if r.get("ok"):
            with _LOCK:
                _CAT["data"] = r["data"]
                _CAT["at"] = time.time()
                _CAT["total"] = len(r["data"]["plugins"])
            return r["data"]
        with _LOCK:
            _CAT["error"] = r.get("error", "联网失败")
        return _load_disk_catalog() or {"plugins": [], "categories": {}}
    return data or _load_disk_catalog() or {"plugins": [], "categories": {}}


def status():
    with _LOCK:
        data = _CAT["data"]
        total = _CAT["total"]
        at = _CAT["at"]
        out = {
            "ok": True,
            "total": total or len((data or {}).get("plugins") or []),
            "loaded": bool(data),
            "fetching": _CAT["fetching"],
            "age": int(time.time() - at) if at else None,
            "error": _CAT["error"],
            "online_only": True,
            "catalog_url": CATALOG_URL,
            "profile": PROFILE_DIR,
        }
    if not out["total"]:
        meta = _read_json(META_FILE, {}) or {}
        out["total"] = int(meta.get("count") or 0)
        if meta.get("fetched_at") and out["age"] is None:
            out["age"] = int(time.time() - meta["fetched_at"])
    return out


def categories():
    d = catalog()
    cats = d.get("categories") or {}
    counts = {}
    for p in d.get("plugins") or []:
        c = p.get("category") or ""
        if isinstance(c, list):
            for x in c:
                counts[x] = counts.get(x, 0) + 1
        else:
            counts[c] = counts.get(c, 0) + 1
    out = []
    for k, v in cats.items():
        out.append({"id": k, "zh": (v or {}).get("zh") or k,
                    "en": (v or {}).get("en") or k, "count": counts.get(k, 0)})
    out.sort(key=lambda x: -x["count"])
    return out


# ---------------------------------------------------------------- 已装

def _profile_deps():
    d = _read_json(PROFILE_PKG, {}) or {}
    return dict(d.get("dependencies") or {})


def _patch_names():
    try:
        with open(PATCH_FILE, encoding="utf-8") as f:
            s = f.read()
    except Exception:
        return {}
    names = {}
    for m in re.finditer(r"^- id:\s*(\S+)\s*\n\s*name:\s*[\"']?([^\"'\n]+)", s, re.M):
        names[m.group(2).strip()] = m.group(1).strip()
    return names


def _profile_bundles():
    """profile 的 dsh.profile.bundles —— S3 之后这是宿主加载名单的唯一真源。"""
    d = _read_json(PROFILE_PKG, {}) or {}
    prof = ((d.get("dsh") or {}).get("profile") or {})
    b = prof.get("bundles")
    if not isinstance(b, list):
        return []
    return [x for x in b if isinstance(x, str) and x.strip()]


def installed():
    """已装插件：以 profile 的 package.json 为准（DSH 也看这个）。

    enabled / loaded 反映 profile 的 dsh.profile.bundles 声明与补丁名单；
    loaded = 磁盘存在且在 bundles 中，不再依赖已移除的 6800 常驻宿主。
    """
    deps = _profile_deps()
    patch = _patch_names()
    bundles = set(_profile_bundles())
    out = {}
    for name, spec in deps.items():
        if not name.startswith(("dsh", "@")):
            continue
        path = os.path.join(PROFILE_MODULES, *name.split("/"))
        meta = _read_json(os.path.join(path, "package.json"), {}) or {}
        present = os.path.isdir(path)
        declared = name in bundles
        out[name] = {
            "name": name,
            "version": meta.get("version") or "",
            "spec": spec,
            "present": present,
            "enabled": (name in patch) or declared,
            "patch_id": patch.get(name, ""),
            "loaded": bool(present and declared),
            "load_error": "",
            "description": (meta.get("description") or "")[:200],
        }

    # 再并上 DSH 工作区（dfysdk profile）里的插件。
    # 现在安装主路径是 tarball 直落，落在工作区那份 profile 上，
    # 市场页面必须认它，否则装完还显示「未安装」。
    try:
        import dfy_dshsdk
        for row in (dfy_dshsdk.plugins().get("rows") or []):
            nm = row.get("name") or ""
            if not nm or nm in out:
                continue
            out[nm] = {
                "name": nm,
                "version": row.get("version") or "",
                "spec": nm,
                "present": True,
                "enabled": bool(row.get("mounted")),
                "patch_id": "dshwork",
                "loaded": bool(row.get("mounted")),
                "load_error": "",
                "description": row.get("desc") or "",
                "in_dshwork": True,
            }
    except Exception as _e:
        log("合并 DSH 工作区插件失败（不致命）：%r" % _e, "WARN")
    return out


# ---------------------------------------------------------------- 搜索

def _sort_key(sort):
    if sort == "stars":
        return lambda p: -(p.get("stars") or 0)
    if sort == "new":
        return lambda p: str(p.get("added") or "")
    if sort == "downloads":
        return lambda p: -(p.get("downloads") or 0)
    return lambda p: (-(p.get("stars") or 0), str(p.get("name") or ""))


def search(q="", category="", page=0, size=30, sort="stars", lang="zh"):
    """本地过滤官方目录（11332 条，过滤是毫秒级，不用打网络）。"""
    d = catalog(wait=True)
    plugins = d.get("plugins") or []
    q = (q or "").strip().lower()
    rows = []
    for p in plugins:
        if category and category != "all":
            c = p.get("category")
            cs = c if isinstance(c, list) else [c]
            if category not in cs:
                continue
        if q:
            desc = p.get("description") or {}
            hay = " ".join([
                str(p.get("name") or ""), str(p.get("owner") or ""),
                str(desc.get("zh") or ""), str(desc.get("en") or ""),
                " ".join(p.get("capabilities") or [] if isinstance(p.get("capabilities"), list) else []),
            ]).lower()
            if q not in hay:
                continue
        rows.append(p)

    rows.sort(key=_sort_key(sort))
    total = len(rows)
    start = max(0, int(page)) * int(size)
    page_rows = rows[start:start + int(size)]
    have = installed()

    out = []
    for p in page_rows:
        desc = p.get("description") or {}
        npm = p.get("npm") or ""
        name = npm or p.get("name") or ""
        inst = have.get(name)
        out.append({
            "name": p.get("name") or "",
            "npm": npm,
            "owner": p.get("owner") or "",
            "url": p.get("url") or "",
            "page": p.get("page") or "",
            "category": p.get("category"),
            "desc": (desc.get(lang) or desc.get("zh") or desc.get("en") or "")[:600],
            "desc_alt": (desc.get("en") if lang == "zh" else desc.get("zh")) or "",
            "version": p.get("version") or "",
            "stars": p.get("stars") or 0,
            "downloads": p.get("downloads") or 0,
            "added": (p.get("added") or "")[:10],
            "install": p.get("install") or "",
            "icon": p.get("icon") or "",
            "screenshots": (p.get("screenshots") or [])[:4],
            "installed": bool(inst and inst.get("present")),
            "installed_version": (inst or {}).get("version") or "",
            "enabled": bool(inst and inst.get("enabled")),
        })
    return {"ok": True, "total": total, "page": page, "size": size, "rows": out}


def detail(key):
    """按名称或 npm 名取一条详情。"""
    d = catalog()
    for p in d.get("plugins") or []:
        if key in (p.get("name"), p.get("npm")):
            desc = p.get("description") or {}
            have = installed()
            name = p.get("npm") or p.get("name") or ""
            return {"ok": True, "plugin": dict(p, description=desc,
                                               installed=bool(have.get(name, {}).get("present")))}
    return {"ok": False, "error": "目录里没有这一条"}


# ---------------------------------------------------------------- 安装

def _spec_of(item):
    """把 install 命令字符串还原成 npm 可用的 spec。"""
    ins = (item.get("install") or "").strip()
    m = re.search(r"\badd\s+(.+)$", ins)
    spec = (m.group(1).strip() if m else "") or item.get("npm") or ""
    spec = spec.strip().strip("\"'")
    if not spec and item.get("url"):
        spec = "github:" + (item.get("url") or "").split("github.com/")[-1].strip("/")
    if spec.startswith("github:") and "#" in spec:
        spec = spec.split("#")[0]
    return spec


def _guarded_spec(spec):
    spec = (spec or "").strip()
    ok = (
        re.match(r"^(@[a-z0-9-._~]+/)[a-z0-9-._~]+(@[^\s]+)?$", spec, re.I)
        or re.match(r"^[a-z0-9-._~]+(@[^\s]+)?$", spec, re.I)
        or re.match(r"^github:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(#[\w./-]+)?$", spec)
        or re.match(r"^https://(github\.com|gitee\.com)/[A-Za-z0-9_.\-/]+?(\.git)?(#[\w./-]+)?$", spec)
        or re.match(r"^git\+https://[^\s]+$", spec)
    )
    if not ok:
        return None
    if spec.startswith("https://"):
        spec = "git+" + spec
    return spec


def _norm_top(name):
    """node_modules 顶层条目名（scoped 包返回 @scope/name）。"""
    return name


def _list_modules(root):
    out = set()
    try:
        for n in os.listdir(root):
            if n.startswith("."):
                continue
            if n.startswith("@"):
                sub = os.path.join(root, n)
                if os.path.isdir(sub):
                    for s in os.listdir(sub):
                        if not s.startswith("."):
                            out.add(n + "/" + s)
            else:
                out.add(n)
    except Exception:
        pass
    return out


def _link_into_profile(src_root, names):
    """把 stage 里的包挂进 profile/node_modules。

    已存在的真实目录一律不动——宁可少装一个，也不能把用户现有安装换成
    指向 stage 的链接（stage 一清，DSH 就打不开了）。
    """
    linked, skipped, failed = [], [], []
    for n in sorted(names):
        src = os.path.join(src_root, *n.split("/"))
        dst = os.path.join(PROFILE_MODULES, *n.split("/"))
        if not os.path.isdir(src):
            continue
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.lexists(dst):
                # 之前由我们挂的链接可以安全替换；真实目录保持原样
                if os.path.islink(dst):
                    os.unlink(dst)
                else:
                    skipped.append(n)
                    continue
            r = subprocess.run(["cmd", "/c", "mklink", "/J", dst, src],
                               capture_output=True, text=True, timeout=60,
                               encoding="gbk", errors="replace")
            if r.returncode != 0 or not os.path.isdir(dst):
                shutil.copytree(src, dst, symlinks=True)
            linked.append(n)
        except Exception as e:
            log("挂载 %s 失败：%r" % (n, e), "WARN")
            failed.append(n)
    return linked, skipped, failed


def _write_profile_dep(name, version, spec):
    d = _read_json(PROFILE_PKG, {}) or {}
    deps = dict(d.get("dependencies") or {})
    if spec.startswith(("github:", "git+")) or "://" in spec:
        deps[name] = spec
    else:
        deps[name] = "^" + version if version and re.match(r"^\d", version) else (version or "latest")
    d["dependencies"] = deps
    _write_json(PROFILE_PKG, d)


def _write_work_dep(name, version, spec=""):
    """把包装进工作区 profile 的 dependencies（dfy_dshsdk 只写 bundles）。"""
    if not name:
        return False
    d = _read_json(PROFILE_PKG, {}) or {}
    deps = dict(d.get("dependencies") or {})
    deps[name] = _dep_value(name, version, spec)
    d["dependencies"] = deps
    _write_json(PROFILE_PKG, d)
    return True


def _is_git_spec(spec):
    s = (spec or "").strip()
    return s.startswith(("github:", "git+", "git@", "https://github.com/",
                         "https://gitee.com/", "https://www.github.com/"))


def _https_spec(spec):
    """github:owner/repo → git+https://github.com/owner/repo.git

    npm 对 `github:` 简写的默认解析是 **ssh**（git+ssh://git@github.com/...），
    本机没配 GitHub 公钥就直接 Permission denied —— 这就是「github 条目装不上」
    的真实原因。统一改写成 https，走 443 端口（有代理走代理）。
    """
    s = (spec or "").strip()
    m = re.match(r"^github:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(\.git)?(#[\w./-]+)?$", s)
    if m:
        return "git+https://github.com/%s.git%s" % (m.group(1), m.group(3) or "")
    m2 = re.match(r"^https://(github\.com|gitee\.com)/([A-Za-z0-9_.\-/]+?)(\.git)?(#[\w./-]+)?$", s)
    if m2:
        return "git+https://%s/%s.git%s" % (m2.group(1), m2.group(2), m2.group(4) or "")
    return s


def _ensure_pnpm_conf():
    """补 pnpm 的 store / workspace 配置（备忘 F1）。

    以前 store 落在 E:\\.pnpm-store（机械盘），且 home 下没有 .npmrc /
    pnpm-workspace.yaml，doctor 一直报「workspace 未配置；.npmrc 未配置」。
    这里把 store 指到 G 盘（NVMe），registry 用国内镜像；幂等，可反复调用。
    只写配置文件，不碰已有 node_modules。
    """
    store = (os.environ.get("DFY_PNPM_STORE")
             or os.path.join(_DEPLOY_ROOT, "pnpm-store")).strip()
    body = ("registry=%s/\n"
            "store-dir=%s\n"
            "strict-peer-dependencies=false\n"
            "auto-install-peers=true\n" % (NPM_REGISTRY.rstrip("/"), store))
    written = []
    targets = [DSH_HOME, PROFILE_DIR]
    # doctor 的 store 检查锚在 dfyweb profile（历史布局），顺手补上，别让它一直报红
    web_dir = os.path.join(DSH_HOME, "profiles", "dfyweb")
    if os.path.isdir(web_dir):
        targets.append(web_dir)
    for d in targets:
        try:
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, ".npmrc")
            old = ""
            try:
                with open(p, encoding="utf-8") as f:
                    old = f.read()
            except Exception:
                pass
            if old.strip() != body.strip():
                with open(p, "w", encoding="utf-8") as f:
                    f.write(body)
                written.append(p)
        except Exception as e:
            log("写 .npmrc 失败 %s：%r" % (d, e), "WARN")
    try:
        ws_body = ("packages:\n  - 'profiles/*'\nstoreDir: '%s'\n" % store)
        for d in targets:
            ws = os.path.join(d, "pnpm-workspace.yaml")
            old = ""
            try:
                with open(ws, encoding="utf-8") as f:
                    old = f.read()
            except Exception:
                pass
            if old.strip() != ws_body.strip():
                with open(ws, "w", encoding="utf-8") as f:
                    f.write(ws_body)
                written.append(ws)
    except Exception as e:
        log("写 pnpm-workspace.yaml 失败：%r" % e, "WARN")
    if written:
        log("pnpm 配置已补：%s" % "，".join(written))
    return {"store": store, "written": written}


def _proxy_alive(proxy=None):
    """代理端口是不是真开着。开着才走代理 —— 没开还硬塞 7897 只会连不上。"""
    p = proxy or GIT_PROXY
    try:
        u = urllib.parse.urlparse(p if "://" in p else "http://" + p)
        with socket.create_connection((u.hostname or "127.0.0.1", u.port or 7897),
                                      timeout=0.6):
            return True
    except Exception:
        return False


def _git_env(env=None):
    """git / github 安装：有代理就走代理，没代理就直连（不硬塞死端口）。"""
    e = dict(env or os.environ)
    if e.get("HTTP_PROXY") or e.get("http_proxy"):
        return e
    if _proxy_alive():
        e["HTTP_PROXY"] = GIT_PROXY
        e["HTTPS_PROXY"] = GIT_PROXY
    e.setdefault("NO_PROXY", "127.0.0.1,localhost")
    e.setdefault("no_proxy", "127.0.0.1,localhost")
    return e


def _is_bundle_plugin(name):
    """是不是 cordis bundle 插件（自带 dsh.bundle）：只有这类才进 bundles 名单。"""
    meta = _read_json(os.path.join(PROFILE_MODULES, *name.split("/"), "package.json"), {}) or {}
    return bool((meta.get("dsh") or {}).get("bundle"))


def _spec_name(spec):
    """从 npm spec 里取包名（去掉 @ 版本号）；git/github/http 源返回空串。"""
    s = (spec or "").strip()
    if not s or s.startswith(("github:", "git+", "http:", "https:", "file:")) or "://" in s:
        return ""
    if s.startswith("@"):
        i = s.find("@", 1)
        return s[:i] if i > 0 else s
    return s.split("@", 1)[0]


def _dep_value(name, version, spec):
    if spec and (spec.startswith(("github:", "git+")) or "://" in spec):
        return spec
    if version and re.match(r"^\d", version):
        return "^" + version
    return version or "latest"


def _mirror_to_profiles(name, version="", spec=""):
    """把主 profile 里装好的包镜像到 web / dfyweb，让 DSH 原生 web 页面也看得到。

    做法：profile/node_modules 下建目录 junction（同盘秒建、不占空间），
    再在 profile 的 package.json 里记 dependencies；bundle 类插件同时进
    dsh.profile.bundles，这样原生页面启动时就会加载，而不是只"躺在盘里"。
    """
    src = os.path.join(PROFILE_MODULES, *name.split("/"))
    if not os.path.isdir(src):
        return []
    is_bundle = _is_bundle_plugin(name)
    touched = []
    for prof in MIRROR_PROFILES:
        if not prof or prof == PROFILE:
            continue
        pdir = os.path.join(DSH_HOME, "profiles", prof)
        if not os.path.isdir(pdir):
            continue
        try:
            dst = os.path.join(pdir, "node_modules", *name.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if not os.path.lexists(dst):
                r = subprocess.run(["cmd", "/c", "mklink", "/J", dst, src],
                                   capture_output=True, text=True, timeout=60,
                                   encoding="gbk", errors="replace")
                if r.returncode != 0 or not os.path.isdir(dst):
                    shutil.copytree(src, dst, symlinks=True)
            pkgf = os.path.join(pdir, "package.json")
            d = _read_json(pkgf, {}) or {}
            d.setdefault("name", "dsh-profile-" + prof)
            d.setdefault("private", True)
            deps = dict(d.get("dependencies") or {})
            deps[name] = _dep_value(name, version, spec)
            d["dependencies"] = deps
            if is_bundle:
                pnode = d.setdefault("dsh", {}).setdefault("profile", {})
                b = [x for x in (pnode.get("bundles") or []) if isinstance(x, str)]
                if name not in b:
                    b.append(name)
                pnode["bundles"] = b
            _write_json(pkgf, d)
            touched.append(prof)
        except Exception as e:
            log("镜像到 profile %s 失败（不致命）：%r" % (prof, e), "WARN")
    if touched:
        log("镜像到 profile：%s（%s）" % (",".join(touched), name))
    # 插件自带的技能顺手挂进技能根：装完就能被网关/内核扫到，不用再手动 ln
    try:
        link_plugin_skills(name)
    except Exception as e:
        log("挂插件技能失败（不致命）：%r" % e, "WARN")
    return touched


def _unmirror_from_profiles(name):
    """卸载时把镜像一并撤掉，避免 web/dfyweb 里留一个指向空目录的链接。"""
    done = []
    try:
        unlink_plugin_skills(name)   # 必须早于删包：要按包路径认领那几条联接
    except Exception as e:
        log("撤插件技能失败（不致命）：%r" % e, "WARN")
    for prof in MIRROR_PROFILES:
        if not prof or prof == PROFILE:
            continue
        pdir = os.path.join(DSH_HOME, "profiles", prof)
        pkgf = os.path.join(pdir, "package.json")
        if not os.path.isfile(pkgf):
            continue
        try:
            d = _read_json(pkgf, {}) or {}
            deps = dict(d.get("dependencies") or {})
            hit = deps.pop(name, None) is not None
            d["dependencies"] = deps
            pnode = ((d.get("dsh") or {}).get("profile") or {})
            b = [x for x in (pnode.get("bundles") or []) if x != name]
            if isinstance(pnode, dict) and pnode:
                pnode["bundles"] = b
            if hit:
                _write_json(pkgf, d)
            dst = os.path.join(pdir, "node_modules", *name.split("/"))
            if os.path.lexists(dst):
                # 目录联接（mklink /J）在 Python 里 islink 是 False，直接 rmtree
                # 会**钻进真实包目录**把它删掉。先 rmdir 拆链接；只有确实是
                # 复制过去的真实目录（非空、rmdir 失败）才 rmtree。
                try:
                    os.rmdir(dst)
                except OSError:
                    if os.path.islink(dst):
                        os.unlink(dst)
                    else:
                        shutil.rmtree(dst, ignore_errors=True)
            done.append(prof)
        except Exception as e:
            log("撤镜像失败 %s：%r" % (prof, e), "WARN")
    return done


def _mklink_j(dst, src):
    """建目录联接。mklink 的输出是 GBK，按字节收再解码 —— text=True 会在读线程里抛
    UnicodeDecodeError（备忘里踩过一次）。返回是否真的建成了。"""
    try:
        parent = os.path.dirname(dst)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        r = subprocess.run(["cmd", "/c", "mklink", "/J", dst, src],
                           capture_output=True, timeout=60,
                           creationflags=0x08000000)  # CREATE_NO_WINDOW
        if r.returncode != 0 or not os.path.isdir(dst):
            out = (r.stdout or b"") + (r.stderr or b"")
            log("建目录联接失败 %s ← %s：%s"
                % (dst, src, out.decode("gbk", "ignore").strip()), "WARN")
            return False
        return True
    except Exception as e:
        log("建目录联接异常 %s：%r" % (dst, e), "WARN")
        return False


def _skill_id(path):
    """从 SKILL.md 的 front matter 取 name（取不到就空，由目录名兜底）。"""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(2000)
    except Exception:
        return ""
    if not text.startswith("---"):
        return ""
    m = re.search(r"^name:\s*[\"']?([A-Za-z0-9_.\-]+)[\"']?\s*$", text, re.M)
    return m.group(1) if m else ""


def plugin_skills(name):
    """插件包自带的技能：<pkg>/skills/*/SKILL.md（也兼容 dist/skills）。→ [(id, path)]"""
    base = os.path.join(PROFILE_MODULES, *name.split("/"))
    out = []
    for rel in ("skills", os.path.join("dist", "skills")):
        d = os.path.join(base, rel)
        if not os.path.isdir(d):
            continue
        try:
            entries = sorted(os.listdir(d))
        except Exception:
            continue
        for entry in entries:
            p = os.path.join(d, entry, "SKILL.md")
            if os.path.isfile(p):
                out.append((_skill_id(p) or entry, p))
    return out


def link_plugin_skills(name, dry=False):
    """把插件自带的技能挂进共用技能根（目录联接，幂等）。

    挂的是 `<SKILLS_HOME>\<id>`，指回包里的 skills 目录：包升级换版本目录后，
    这条联接按路径重新解析，正文自动跟着走，不用重挂也不用 sync。
    """
    res = {"linked": [], "skipped": [], "dry": bool(dry)}
    if not name:
        return res
    skills = plugin_skills(name)
    if not skills:
        return res
    if not os.path.isdir(SKILLS_HOME):
        try:
            os.makedirs(SKILLS_HOME, exist_ok=True)
        except Exception as e:
            log("技能根不存在且建不出来 %s：%r" % (SKILLS_HOME, e), "WARN")
            return res
    for sid, path in skills:
        dst = os.path.join(SKILLS_HOME, sid)
        if os.path.lexists(dst):
            res["skipped"].append(sid)
            continue
        if dry:
            res["linked"].append(sid)
            continue
        if _mklink_j(dst, os.path.dirname(path)):
            res["linked"].append(sid)
    if res["linked"]:
        log("插件技能已挂进技能根：%s（来自 %s）" % ("，".join(res["linked"]), name))
    return res


def unlink_plugin_skills(name):
    """卸载插件时把技能根里的联接拆掉。只 rmdir 拆链接，绝不碰包内目录。"""
    removed = []
    base = os.path.realpath(os.path.join(PROFILE_MODULES, *name.split("/")))
    if not os.path.isdir(SKILLS_HOME):
        return removed
    try:
        entries = os.listdir(SKILLS_HOME)
    except Exception:
        return removed
    for entry in entries:
        p = os.path.join(SKILLS_HOME, entry)
        try:
            real = os.path.realpath(p)
        except Exception:
            continue
        if real == base or real.startswith(base + os.sep):
            try:
                os.rmdir(p)
            except OSError:
                shutil.rmtree(p, ignore_errors=True)
            removed.append(entry)
    if removed:
        log("插件技能已从技能根撤下：%s（%s）" % ("，".join(removed), name))
    return removed


def _add_bundle(name):
    """在主 profile 的 dsh.profile.bundles 里记一条（只有 cordis bundle 插件才记）。"""
    if not _is_bundle_plugin(name):
        return False
    d = _read_json(PROFILE_PKG, {}) or {}
    pnode = d.setdefault("dsh", {}).setdefault("profile", {})
    b = [x for x in (pnode.get("bundles") or []) if isinstance(x, str)]
    if name in b:
        return False
    b.append(name)
    pnode["bundles"] = b
    _write_json(PROFILE_PKG, d)
    return True


def sync_back_from_profiles(profile_list=None):
    """把 web / dfyweb 里装好的插件补回主 profile（dfysdk）并挂上它的技能。

    为什么要这个方向：内置 DSH 页面装插件时，写的是它自己那个 profile 的
    dependencies / dsh.profile.bundles，主 profile 和技能根都不会动 ——
    于是在 DSH 里装了、大肥鱼工作任务那边却用不上。这里补的就是这个缺口。
    只补「包已经落在那个 profile 的 node_modules 里」的条目，官方 @deepseek-ai/*
    是 UI 壳不进内核，直接跳过。
    """
    srcs = list(profile_list or (MIRROR_PROFILES + ["dfyweb"]))
    rep = {"profiles": [], "added": [], "bundled": [], "skills": [], "skipped": []}
    for prof in dict.fromkeys([p for p in srcs if p and p != PROFILE]):
        pdir = os.path.join(DSH_HOME, "profiles", prof)
        pkgf = os.path.join(pdir, "package.json")
        if not os.path.isfile(pkgf):
            continue
        rep["profiles"].append(prof)
        d = _read_json(pkgf, {}) or {}
        pnode = ((d.get("dsh") or {}).get("profile") or {})
        names = [x for x in (pnode.get("bundles") or []) if isinstance(x, str)]
        names += [x for x in (d.get("dependencies") or {}) if isinstance(x, str)]
        for name in dict.fromkeys(names):
            if name.startswith("@deepseek-ai/"):
                continue
            src = os.path.join(pdir, "node_modules", *name.split("/"))
            if not os.path.isdir(src):
                rep["skipped"].append(name)
                continue
            dst = os.path.join(PROFILE_MODULES, *name.split("/"))
            if not os.path.lexists(dst):
                if not _mklink_j(dst, src):
                    rep["skipped"].append(name)
                    continue
                rep["added"].append(name)
            _write_work_dep(name, "", "")
            if _add_bundle(name):
                rep["bundled"].append(name)
            rep["skills"] += link_plugin_skills(name)["linked"]
    if rep["added"] or rep["skills"]:
        log("反向同步：补插件 %s；挂技能 %s"
            % ("，".join(rep["added"]) or "无", "，".join(rep["skills"]) or "无"))
    return rep


def _register_patch(name):
    """登记为启用。

    绝大多数 DSH 插件自带 `dsh.bundle.patch`（包里的 cordis.patch.yml），
    DSH 加载时会自己读，不需要我们在 profile 里再写一条——多写反而可能让
    DSH 启动时找不到插件而报错。只有确实没有自带 patch 的包才手动登记，
    方便它在 DSH 里出现。
    """
    meta = _read_json(os.path.join(PROFILE_MODULES, *name.split("/"), "package.json"), {}) or {}
    bundle = ((meta.get("dsh") or {}).get("bundle") or {})
    if bundle.get("patch"):
        return "auto"

    try:
        with open(PATCH_FILE, encoding="utf-8") as f:
            s = f.read()
    except Exception:
        return False
    if re.search(r"^\s*name:\s*[\"']?%s[\"']?\s*$" % re.escape(name), s, re.M):
        return True
    short = name.split("/")[-1]
    pid = re.sub(r"[^a-z0-9-]+", "-", short.lower()).strip("-") or short
    existing = set(re.findall(r"^- id:\s*(\S+)", s, re.M))
    base = pid
    i = 2
    while pid in existing:
        pid = "%s-%d" % (base, i)
        i += 1
    if not s.endswith("\n"):
        s += "\n"
    s += "- id: %s\n  name: %s\n" % (pid, name)
    try:
        with open(PATCH_FILE, "w", encoding="utf-8") as f:
            f.write(s)
        return True
    except Exception as e:
        log("写 cordis.patch.yml 失败：%r" % e, "ERROR")
        return False


def _stage_pkgjson():
    os.makedirs(STAGE_DIR, exist_ok=True)
    p = os.path.join(STAGE_DIR, "package.json")
    if not os.path.isfile(p):
        _write_json(p, {"name": "dfy-market-stage", "private": True, "version": "0.0.0"})
    return p


def _remove_stage_pkg(name):
    """探测失败时把这次装进 stage 的包清掉，避免残留被下次安装带回来。"""
    p = os.path.join(STAGE_DIR, "node_modules", *name.split("/"))
    if os.path.isdir(p):
        shutil.rmtree(p, ignore_errors=True)
    sp = os.path.join(STAGE_DIR, "package.json")
    d = _read_json(sp, {}) or {}
    deps = dict(d.get("dependencies") or {})
    if deps.pop(name, None) is not None:
        d["dependencies"] = deps
        _write_json(sp, d)


def probe_plugin(main_name):
    """静态校验一个插件包是否完整（不再拉起 dsh_host/host.mjs 临时宿主）。

    市场主路径是官方 DSH CLI（自带 dsh.bundle/依赖校验）；仅在最后的 npm 暂存
    回退里用本函数检查 package.json、入口文件是否基本齐全，不声称做过运行时加载。
    """
    if not main_name:
        return {"ok": False, "error": "没有插件名，无法校验"}
    pkg_dir = None
    for root in (os.path.join(STAGE_DIR, "node_modules"), PROFILE_MODULES):
        cand = os.path.join(root, *main_name.split("/"))
        if os.path.isfile(os.path.join(cand, "package.json")):
            pkg_dir = cand
            break
    if not pkg_dir:
        return {"ok": False, "incompatible": True,
                "error": "找不到包目录或 package.json：%s" % main_name}
    meta = _read_json(os.path.join(pkg_dir, "package.json"), {}) or {}
    if not meta.get("name"):
        return {"ok": False, "incompatible": True, "error": "package.json 缺少 name 字段"}
    main = meta.get("main") or ""
    if main:
        entry = os.path.join(pkg_dir, main)
        candidates = [entry, entry + ".js", entry + ".cjs", entry + ".mjs",
                      os.path.join(entry, "index.js")]
        if not any(os.path.isfile(x) for x in candidates):
            return {"ok": False, "incompatible": True,
                    "error": "入口文件不存在：%s" % main}
    return {"ok": True, "main": main or "index.js", "static": True}


# ---------------------------------------------------------------- 内置引擎
# 大肥鱼**自带**一份完整 Agent 引擎（基于 DeepSeek Harness，MIT），随产品分发，
# 用户不需要在电脑上预先装过 DSH。插件安装因此走引擎原生命令
# `dsh plugin --profile <p> add`，与 DSH 本体是同一条链路 ——
# 连 UI 槽位类插件也能装、能用（不再受无头兼容宿主 15% 兼容率的限制）。

_ENGINE_CACHE = {"cli": None, "root": ""}


def _find_engine_cli():
    """定位内置引擎的 CLI 启动器，返回 (cli 路径, 引擎根目录)；找不到返回 ("", "")。

    查找顺序（都不依赖用户电脑上是否装过 DSH）：
      0. v2 自带的官方 DSH CLI（dsh_web\\node_modules\\@deepseek-ai\\dsh\\lib\\bin.js）
      1. DFY_ENGINE_DIR 环境变量（由 dfy_paths 导出）
      2. 程序目录下的 engine（安装包形态：engine 与主程序同级）
      3. DSH_HOME 的兄弟目录 engine（源码形态：两者并列在同一部署根下）
      4. 数据根的兄弟目录 engine（部署根\\data 与 部署根\\engine 并列）

    第 0 条是 2026-12-21 补的：v2 的 `engine` 目录为空，实际随产品运行的
    官方 CLI 在 dsh_web\\node_modules 里；插件安装必须走它自己的
    `dsh plugin --profile <p> add`，才能让 bundles/依赖解析与 DSH 本体一致。
    """
    if _ENGINE_CACHE["cli"] is not None:
        return _ENGINE_CACHE["cli"], _ENGINE_CACHE["root"]
    official_cands = [
        (os.path.join(_THIS_DIR, "dsh_web", "node_modules", "@deepseek-ai", "dsh", "lib", "bin.js"),
         os.path.join(_THIS_DIR, "dsh_web")),
    ]
    try:
        dsh_web = os.path.dirname(os.path.abspath(DSH_HOME))
        official_cands.append(
            (os.path.join(dsh_web, "node_modules", "@deepseek-ai", "dsh", "lib", "bin.js"), dsh_web))
    except Exception:
        pass
    for cli, root in official_cands:
        if os.path.isfile(cli):
            _ENGINE_CACHE["cli"], _ENGINE_CACHE["root"] = cli, root
            return cli, root
    cands = []
    env = (os.environ.get("DFY_ENGINE_DIR") or "").strip()
    if env:
        cands.append(env)
    here = os.path.dirname(os.path.abspath(__file__))
    cands.append(os.path.join(here, "engine"))
    # 源码形态：DSH_HOME=<root>\dsh，则引擎在 <root>\engine
    try:
        cands.append(os.path.join(os.path.dirname(os.path.abspath(DSH_HOME)), "engine"))
    except Exception:
        pass
    # 部署根形态：<root>\data 与 <root>\engine 并列
    try:
        cands.append(os.path.join(os.path.dirname(os.path.abspath(_data_root())), "engine"))
    except Exception:
        pass

    for root in cands:
        cli = os.path.join(root, "resources", "runtime", "cli", "bin", "dsh.cmd")
        if os.path.isfile(cli):
            _ENGINE_CACHE["cli"], _ENGINE_CACHE["root"] = cli, root
            # 导出给子进程：引擎自己 spawn 出来的 node 也要知道资源在哪
            os.environ.setdefault("DFY_ENGINE_DIR", root)
            return cli, root
    _ENGINE_CACHE["cli"], _ENGINE_CACHE["root"] = "", ""
    return "", ""


def engine_available():
    cli, root = _find_engine_cli()
    return {"available": bool(cli), "cli": cli, "root": root, "dsh_home": DSH_HOME}


def _noise_strip(text):
    """Electron 以 node 身份运行时会把 crashpad 噪音刷到输出里，过滤掉。"""
    return "\n".join(
        l for l in (text or "").splitlines()
        if "crashpad" not in l and "registration_protocol_win" not in l
    ).strip()


def _win_symlink_preload():
    """返回本机 Windows 符号链接 EBADF 兜底脚本路径；没有则空串。"""
    if os.name != "nt":
        return ""
    p = os.path.join(_THIS_DIR, "tools", "win_symlink_ebadf.cjs")
    return p if os.path.isfile(p) else ""


def _prepend_env_path(env, parts):
    seen = []
    for p in parts:
        if p and os.path.isdir(p) and p not in seen:
            seen.append(p)
    if seen:
        env["PATH"] = os.pathsep.join(seen + [env.get("PATH", "")])


def _install_via_engine(cli, spec, name_hint=""):
    """用内置/官方 DSH CLI 原生安装插件。落点、依赖解析、patch 全部交给 CLI 自己。"""
    env = dict(os.environ)
    env["DSH_HOME"] = DSH_HOME
    # 引擎内部是 pnpm/npm 装的：默认 registry 是 npmjs.org，国内经常 404/超时
    # （实测 dsh-quota-viewer 直接 E404）。这里统一指到 npmmirror 镜像，
    # 调用方若自己设了 registry 就不覆盖。
    env.setdefault("npm_config_registry", NPM_REGISTRY)
    env.setdefault("NPM_CONFIG_REGISTRY", NPM_REGISTRY)
    env.setdefault("pnpm_config_registry", NPM_REGISTRY)
    try:
        env["npm_config_store_dir"] = _ensure_pnpm_conf().get("store") or ""
    except Exception:
        pass
    # 官方 CLI 是 .js（用 node 执行）；旧 engine 包是 .cmd（经 cmd.exe 解释）
    is_js = cli.lower().endswith((".js", ".mjs", ".cjs"))
    node = _find_node() if is_js else ""
    # 官方 CLI 的 `plugin` 子命令会去 PATH 找 `pnpm`；运行时目录没有 pnpm.cmd，
    # 需要先用 doctor 的垫片生成（直指 v2 runtime 的 node + pnpm.cjs），落在 DSH_HOME\bin。
    shim_dir = os.path.join(DSH_HOME, "bin")
    if is_js and not os.path.isfile(os.path.join(shim_dir, "pnpm.cmd")):
        try:
            import dfy_dsh_doctor as _d
            _d._write_shims(shim_dir)
        except Exception as _e:
            log("生成 pnpm 垫片失败（继续尝试已有 PATH）：%r" % _e, "WARN")
    prepend = [shim_dir]
    if node and os.path.isfile(node):
        prepend.append(os.path.dirname(node))
    _prepend_env_path(env, prepend)
    if shim_dir and os.path.isdir(shim_dir):
        env["PNPM_HOME"] = shim_dir
    # 本机 Windows 建符号链接会「已创建但报 EBADF」：给 pnpm 的 node 进程加预加载兜底
    fix_js = _win_symlink_preload()
    if is_js and fix_js:
        no = (env.get("NODE_OPTIONS") or "").strip()
        if "win_symlink_ebadf.cjs" not in no:
            token = ("--require=%s" % fix_js) if " " not in fix_js else ('--require="%s"' % fix_js)
            env["NODE_OPTIONS"] = (no + " " + token).strip()
    if _is_git_spec(spec):
        env = _git_env(env)
        log("git 类条目走代理：%s" % GIT_PROXY)
    if is_js:
        cmd = [node, cli, "plugin", "--profile", PROFILE, "add", spec]
    else:
        # .cmd 必须经 cmd.exe 解释；参数以列表传给 subprocess，不做字符串拼接
        cmd = ["cmd", "/c", cli, "plugin", "--profile", PROFILE, "add", spec]
    log("引擎安装（%s）：%s" % ("official" if is_js else "engine", spec))
    t0 = time.time()
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1200,
                           env=env, encoding="utf-8", errors="replace")
    except Exception as e:
        return {"ok": False, "error": "执行内置引擎失败：%s" % e}
    out = _noise_strip((r.stdout or "") + "\n" + (r.stderr or ""))
    if r.returncode != 0:
        log("引擎安装失败 %s：%s" % (spec, out[-300:]), "ERROR")
        return {"ok": False, "error": (out[-800:] or "引擎返回非零"), "tail": out[-400:]}

    # pnpm 成功时会打印 "+ pkg@版本" 或 "+ pkg version"
    name, version = "", ""
    for line in out.splitlines():
        s = line.strip()
        m = re.match(r"^\+\s+(@?[^\s@]+(?:/[^\s@]+)?)\s+(\S+)$", s)
        if m:
            name, version = m.group(1), m.group(2)
            break
    if not name:
        # 退一步：用 profile 的 dependencies 里新增项
        deps = (_read_json(PROFILE_PKG, {}) or {}).get("dependencies") or {}
        bare = spec.split("@")[0] if not spec.startswith("@") else "@" + spec[1:].split("@")[0]
        if bare in deps:
            name = bare
        elif name_hint:
            name = name_hint
    if not name:
        return {"ok": False, "error": "引擎装完了但没解析出包名", "tail": out[-400:]}

    if not version:
        meta = _read_json(os.path.join(PROFILE_MODULES, *name.split("/"), "package.json"), {}) or {}
        version = meta.get("version") or ""

    log("引擎安装完成 %s v%s（%.1fs）" % (name, version, time.time() - t0))
    # pnpm 只认 package.json 的 dependencies：宿主内置 bundle（dsh-base / dsh-web-app /
    # dsh-qrcode 等）每次装插件都会被当成「野包」挪进 node_modules\.ignored，
    # 宿主下次启动就缺件。这里在最底层兜一次，任何调用方都受益。
    try:
        import dfy_dsh_doctor as _doc
        _ok, _msg = _doc.fix_modules()
        if _msg and "无需修改" not in _msg:
            log("引擎安装后回收内置包：%s" % _msg)
    except Exception as _e:
        log("回收内置包失败（不致命）：%r" % _e, "WARN")
    return {"ok": True, "name": name, "version": version,
            "via": "engine", "elapsed": round(time.time() - t0, 1),
            "tail": out[-400:]}


# ---------------------------------------------------------------- tarball 直落
#
# 官方 DSH CLI 失败时的备用链路：直接从 registry 下 tarball、解包、按目录装进
# DSH 工作区的 profile（不依赖 pnpm，适合离线/网络受限或引擎缺位的场景）。
# cordis 插件本质是「能 require 到的包 + 一条 bundle 挂载」。


def _split_spec(spec):
    """'@scope/name@1.2.3' / 'name@1.2.3' / 'name' → (name, version|None)。"""
    s = (spec or "").strip()
    if not s or s.startswith(("github:", "git+", "http://", "https://", "file:")) or s.startswith("."):
        return "", None
    if s.startswith("@"):
        body = s[1:]
        if "@" in body:
            nm, ver = body.rsplit("@", 1)
            return "@" + nm, ver or None
        return s, None
    if "@" in s:
        nm, ver = s.rsplit("@", 1)
        return nm, ver or None
    return s, None


def _http_json(url, timeout=25):
    req = urllib.request.Request(url, headers={"Accept": "application/json",
                                               "User-Agent": "DaFeiYu/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _download(url, dest, timeout=240, max_mb=300):
    req = urllib.request.Request(url, headers={"User-Agent": "DaFeiYu/1.0"})
    total = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as f:
        while True:
            chunk = resp.read(262144)
            if not chunk:
                break
            total += len(chunk)
            if total > max_mb * 1024 * 1024:
                raise RuntimeError("包太大（超过 %d MB）" % max_mb)
            f.write(chunk)
    return total


def _verify_pkg_file(path, name="", version="", integrity="", shasum=""):
    """下载后验完整性 / 信任清单 / 可选 Ed25519 签名；校验模块缺失时 fail closed。"""
    if _market_verify is None:
        return {"ok": False, "error": "验签模块 dfy_market_verify 不可用，拒绝安装"}
    try:
        return _market_verify.verify_file(path, name=name, version=version,
                                          integrity=integrity, shasum=shasum)
    except Exception as e:
        return {"ok": False, "error": "校验安装包异常：%r" % (e,)}


def _extract_tar_safe(tf, work):
    """解包前逐成员检查路径，拒绝绝对路径 / .. 穿越 / 设备文件。"""
    root = os.path.abspath(work)
    for m in tf.getmembers():
        p = os.path.abspath(os.path.join(root, m.name))
        if p != root and not p.startswith(root + os.sep):
            raise RuntimeError("压缩包含越界路径：%s" % m.name)
        if m.issym() or m.islnk() or m.isdev():
            raise RuntimeError("压缩包含不支持的链接/设备条目：%s" % m.name)
    tf.extractall(root)


def _install_via_tarball(spec, name_hint=""):
    name, ver = _split_spec(spec)
    if not name:
        return {"ok": False,
                "error": "registry 直落只认包名（如 dsh-image-gen）；"
                         "github 源已改走 codeload 直落，其余链接请用插件面板按路径装"}
    quoted = urllib.parse.quote(name, safe="@")
    try:
        doc = _http_json("%s/%s" % (NPM_REGISTRY.rstrip("/"), quoted))
    except Exception as exc:
        return {"ok": False, "error": "查 registry 失败：%s" % exc}

    versions = doc.get("versions") or {}
    if not ver:
        ver = (doc.get("dist-tags") or {}).get("latest") or ""
    if not ver or ver not in versions:
        return {"ok": False, "error": "registry 上没有 %s@%s" % (name, ver or "latest")}

    dist = versions[ver].get("dist") or {}
    url = dist.get("tarball") or ""
    if not url:
        return {"ok": False, "error": "这个版本没有 tarball 地址"}
    # 走镜像，别回 npmjs.org（国内基本超时）
    if "registry.npmjs.org" in url:
        url = url.replace("registry.npmjs.org", "registry.npmmirror.com")

    stage = os.path.join(_data_root(), "dshwork", "_stage")
    os.makedirs(stage, exist_ok=True)
    safe = name.replace("/", "_").replace("@", "")
    tgz = os.path.join(stage, "%s-%s.tgz" % (safe, ver))
    try:
        size = _download(url, tgz)
    except Exception as exc:
        return {"ok": False, "error": "下载失败：%s" % exc}

    vr = _verify_pkg_file(tgz, name=name, version=ver,
                          integrity=dist.get("integrity") or "",
                          shasum=dist.get("shasum") or "")
    if not vr.get("ok"):
        try:
            os.remove(tgz)
        except Exception:
            pass
        log("tarball 校验失败 %s@%s：%s" % (name, ver, vr.get("error")), "WARN")
        return {"ok": False, "error": "安装包校验失败：" + str(vr.get("error") or ""), "verify": vr}

    work = os.path.join(stage, "unpack-%s-%d" % (safe, int(time.time())))
    r = {"ok": False, "error": "解包失败"}
    try:
        import tarfile
        os.makedirs(work, exist_ok=True)
        with tarfile.open(tgz, "r:gz") as tf:
            _extract_tar_safe(tf, work)
        pkg_dir = os.path.join(work, "package")
        if not os.path.isdir(pkg_dir):
            subs = [d for d in os.listdir(work) if os.path.isdir(os.path.join(work, d))]
            pkg_dir = os.path.join(work, subs[0]) if len(subs) == 1 else work
        import dfy_dshsdk
        r = dfy_dshsdk.install_dir(pkg_dir)
    except Exception as exc:
        r = {"ok": False, "error": "解包/落地失败：%s" % exc}
    finally:
        shutil.rmtree(work, ignore_errors=True)
        try:
            os.remove(tgz)
        except Exception:
            pass

    if r.get("ok"):
        r["engine"] = "tarball"
        r["from"] = "%s@%s" % (name, ver)
        r["bytes"] = size
        r["verify"] = vr
        # dfy_dshsdk.install_dir 只写 bundles，不写 dependencies；顺手补上，
        # 让 profile 的 package.json 与实际安装一致（市场页/DSH 插件页都读它）
        try:
            _write_work_dep(r.get("name") or name, r.get("version") or ver, spec)
        except Exception as _e0:
            log("补 profile dependencies 失败（不致命）：%r" % _e0, "WARN")
        try:
            r["mirrored"] = _mirror_to_profiles(r.get("name") or name,
                                               r.get("version") or ver, spec)
        except Exception as _e:
            log("镜像到其它 profile 失败（不致命）：%r" % _e, "WARN")
    return r


def _parse_github(spec):
    """解析 github:owner/repo(#ref) / https://github.com/owner/repo(.git)。"""
    s = (spec or "").strip()
    m = re.match(r"^github:([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?(#[\w./-]+)?$", s)
    if not m:
        m = re.match(r"^(?:git\+)?https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)"
                     r"(?:\.git)?(#[\w./-]+)?$", s)
    if not m:
        return None
    ref = (m.group(3) or "").lstrip("#").strip()
    return m.group(1), m.group(2), ref


def _install_via_github(spec, name_hint=""):
    """github 条目：直接拉 codeload 的 tar.gz，不走 npm/git。

    为什么不用 npm install github:…：npm 会把简写解析成 **ssh**
    （git+ssh://git@github.com/…），本机没配公钥就是 Permission denied；
    而 ~/.gitconfig 里给 github 钉了 http.proxy=127.0.0.1:7897，代理没开时
    连 https 也起不来。codeload 是纯 HTTPS 静态下载，两种坑都绕开。
    """
    gh = _parse_github(spec)
    if not gh:
        return {"ok": False, "error": "不是 github 仓库地址：%s" % spec}
    owner, repo, ref = gh
    refs = [ref] if ref else ["HEAD", "refs/heads/main", "refs/heads/master"]
    stage = os.path.join(_data_root(), "dshwork", "_stage")
    os.makedirs(stage, exist_ok=True)
    last_err = ""
    for rf in refs:
        # HEAD 用 refs/heads/<r> 的形式拼不出来，单独走 /tar.gz/HEAD
        if rf == "HEAD":
            url = "https://codeload.github.com/%s/%s/tar.gz/HEAD" % (owner, repo)
        elif rf.startswith("refs/"):
            url = "https://codeload.github.com/%s/%s/tar.gz/%s" % (owner, repo, rf)
        else:
            url = "https://codeload.github.com/%s/%s/tar.gz/refs/heads/%s" % (owner, repo, rf)
        tgz = os.path.join(stage, "gh-%s-%s-%s.tgz"
                           % (owner, repo, re.sub(r"[^\w.-]+", "_", rf)))
        work = os.path.join(stage, "gh-unpack-%s-%d" % (repo, int(time.time())))
        try:
            try:
                size = _download(url, tgz)
            except Exception as exc:
                last_err = "%s ← %s" % (rf, exc)
                continue
            vr = _verify_pkg_file(tgz, name=repo, version=rf if rf != "HEAD" else "")
            if not vr.get("ok"):
                last_err = "校验失败：%s" % (vr.get("error") or "")
                continue
            import tarfile
            os.makedirs(work, exist_ok=True)
            with tarfile.open(tgz, "r:gz") as tf:
                _extract_tar_safe(tf, work)
            subs = [d for d in os.listdir(work) if os.path.isdir(os.path.join(work, d))]
            pkg_dir = os.path.join(work, subs[0]) if len(subs) == 1 else work
            import dfy_dshsdk
            r = dfy_dshsdk.install_dir(pkg_dir)
            if r.get("ok"):
                r["engine"] = "github-tarball"
                r["from"] = "github:%s/%s@%s" % (owner, repo, rf)
                r["bytes"] = size
                r["_spec"] = spec
                r["verify"] = vr
                return r
            last_err = r.get("error") or "落地失败"
        except Exception as exc:
            last_err = "%s ← %r" % (rf, exc)
        finally:
            shutil.rmtree(work, ignore_errors=True)
            try:
                os.remove(tgz)
            except Exception:
                pass
    return {"ok": False, "error": "github 下载/落地失败：%s" % last_err}


def _install_impl(spec, name_hint=""):
    """装一个插件。首选官方 DSH CLI（dsh plugin add），不行再回退 tarball / 暂存链路。"""
    spec = _guarded_spec(spec)
    if not spec:
        return {"ok": False, "error": "安装目标不合法：%s" % (spec or "(空)")}
    # github: 简写会被 npm 解析成 ssh（没配公钥就 Permission denied），换 https
    raw_spec = spec
    spec = _https_spec(spec)
    if spec != raw_spec:
        log("安装目标改写：%s → %s" % (raw_spec, spec))

    # 装之前先把 pnpm 的 store/registry 配置补齐（F1），别让包落到机械盘的旧 store
    try:
        _ensure_pnpm_conf()
    except Exception as _e0:
        log("补 pnpm 配置失败（不致命）：%r" % _e0, "WARN")

    # 已经装过的 registry 包直接返回成功：重装没有任何收益，反而会走一遍
    # npm 暂存 + 临时宿主自测（自测在已装场景下会报「探测没有返回结果」，
    # 用户看到的就是一条吓人的失败提示）。要升级请先在抽屉里卸载。
    _pre = _spec_name(spec)
    if _pre:
        try:
            _hit = installed().get(_pre) or {}
        except Exception:
            _hit = {}
        if _hit.get("present"):
            log("已安装 %s，跳过重装" % _pre)
            return {"ok": True, "already": True, "name": _pre,
                    "version": _hit.get("version") or "", "spec": spec,
                    "need_restart": False,
                    "note": "已经装过 %s，无需重装" % _pre}

    # ---------- github 条目：codeload tar.gz 直落 ----------
    # 单独放在最前：npm 会把 github: 简写解析成 ssh（没公钥必挂），而 ~/.gitconfig
    # 又给 github 钉了 7897 代理（代理没开时连 https 都起不来）。codeload 是纯
    # HTTPS 静态下载，两者都绕开。catalog 里 15558 条中有 5664 条是 github 源。
    if _parse_github(raw_spec):
        try:
            gr = _install_via_github(raw_spec, name_hint)
        except Exception as _eg:
            gr = {"ok": False, "error": "github 直落异常：%r" % (_eg,)}
        if gr.get("ok"):
            gr.pop("_spec", None)
            gr["need_restart"] = False
            gr["note"] = "已装进 DSH 工作区（%s），下次运行任务就生效" % PROFILE
            try:
                _write_work_dep(gr.get("name") or "", gr.get("version") or "", raw_spec)
            except Exception:
                pass
            try:
                gr["mirrored"] = _mirror_to_profiles(gr.get("name") or "",
                                                     gr.get("version") or "", raw_spec)
            except Exception as _em:
                log("镜像到其它 profile 失败（不致命）：%r" % _em, "WARN")
            log("github 直落成功：%s（%.1f MB）"
                % (gr.get("from"), (gr.get("bytes") or 0) / 1048576.0))
            return gr
        log("github 直落未成功，回退 npm+git：%s" % str(gr.get("error"))[:200], "WARN")

    # ---------- 首选：官方 DSH CLI 原生安装（与 DSH 本体同一条链路）----------
    # git/github 类条目不进引擎链路：codeload 直落更稳（npm/git 会被 ssh 简写
    # 和代理配置坑到）；其余 registry 包走官方 pnpm 安装。
    cli, _root = _find_engine_cli()
    if cli and _is_git_spec(spec):
        log("git 类条目跳过引擎链路，直接走 github 直落/npm+git：%s" % spec)
        cli = None
    if cli:
        r = _install_via_engine(cli, spec, name_hint)
        if r.get("ok"):
            name, version = r["name"], r["version"]
            # pnpm 只认 package.json 的 dependencies：宿主内置的 bundle 包
            # （@deepseek-ai/dsh-base / dsh-web-app / dsh-qrcode 等）每次装插件
            # 都会被它当成「野包」挪进 node_modules\.ignored，宿主下次启动就缺件。
            # 所以装完立刻让 doctor 把它们收回来。
            try:
                import dfy_dsh_doctor
                _ok, _msg = dfy_dsh_doctor.fix_modules()
                if _msg and "无需修改" not in _msg:
                    log("装后回收内置包：%s" % _msg)
                    r["bundles_restored"] = _msg
            except Exception as _e:
                log("装后回收内置包失败（不致命）：%r" % _e, "WARN")
            patched = _register_patch(name)
            r["patch"] = patched
            # 启用状态看 profile 的 dsh.profile.bundles（官方 CLI 会写入）
            r["enabled"] = name in set(_profile_bundles())
            r["need_restart"] = True
            r["note"] = "已装进 DSH 工作区（%s），下次运行任务就生效" % PROFILE
            # 同步到 web / dfyweb，DSH 原生 web 页面才看得到、加载得到
            try:
                r["mirrored"] = _mirror_to_profiles(name, version, spec)
            except Exception as _e3:
                log("镜像到其它 profile 失败（不致命）：%r" % _e3, "WARN")
            return r
        log("引擎安装未成功，回退 tarball 直落：%s" % str(r.get("error"))[:200], "WARN")

    # ---------- 次选：registry tarball → 解包 → 装进 DSH 工作区 profile ----------
    try:
        tr = _install_via_tarball(spec, name_hint)
    except Exception as _e:
        tr = {"ok": False, "error": "tarball 直落异常：%r" % (_e,)}
    if tr.get("ok"):
        tr["need_restart"] = False
        tr["note"] = "已装进 DSH 工作区（%s），下次运行任务就生效" % PROFILE
        log("tarball 直落成功：%s（%.1f MB）" % (tr.get("from"), (tr.get("bytes") or 0) / 1048576.0))
        return tr
    log("tarball 直落未成功，回退暂存+自测链路：%s" % str(tr.get("error"))[:200], "WARN")

    # ---------- 回退：npm 暂存 + 临时宿主自测（引擎缺失或损坏时）----------
    _stage_pkgjson()
    before = _list_modules(os.path.join(STAGE_DIR, "node_modules"))

    cmd = _find_npm() + ["install", spec, "--prefix", STAGE_DIR, "--save",
                         "--no-audit", "--no-fund", "--legacy-peer-deps",
                         "--registry=" + NPM_REGISTRY]
    log("安装：%s" % spec)
    t0 = time.time()
    npm_env = _git_env() if _is_git_spec(spec) else None
    if npm_env:
        log("git 类条目走代理：%s" % GIT_PROXY)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=900,
                           cwd=STAGE_DIR, encoding="utf-8", errors="replace",
                           env=npm_env)
    except Exception as e:
        return {"ok": False, "error": "执行 npm 失败：%s" % e}

    tail = ((r.stdout or "") + (r.stderr or ""))[-800:]
    if r.returncode != 0:
        log("安装失败 %s：%s" % (spec, tail[-300:]), "ERROR")
        return {"ok": False, "error": tail or "npm 返回非零", "spec": spec}

    after = _list_modules(os.path.join(STAGE_DIR, "node_modules"))
    added = after - before

    # 找出这次装的主体包名
    bare = spec.replace("git+", "").replace("github:", "")
    candidate = ""
    if spec.startswith(("github:", "git+", "https://")):
        candidate = re.sub(r"\.git.*$", "", bare).rstrip("/").split("/")[-1]
    else:
        candidate = spec.split("@")[0] if not spec.startswith("@") else "@" + spec[1:].split("@")[0]
    stage_modules = os.path.join(STAGE_DIR, "node_modules")
    main_name = ""
    if candidate and os.path.isdir(os.path.join(stage_modules, *candidate.split("/"))):
        main_name = candidate
    else:
        deps = (_read_json(os.path.join(STAGE_DIR, "package.json"), {}) or {}).get("dependencies") or {}
        for k in deps:
            if os.path.isdir(os.path.join(stage_modules, *k.split("/"))):
                main_name = k
    if not main_name and name_hint:
        main_name = name_hint
    if not main_name:
        return {"ok": False, "error": "装完了但找不到包目录，请检查 npm 输出", "tail": tail}

    meta = _read_json(os.path.join(stage_modules, *main_name.split("/"), "package.json"), {}) or {}
    version = meta.get("version") or ""

    # 安装前静态校验：已不再拉起兼容宿主；只查包结构，不通过就清理 stage 并中止。
    probe = probe_plugin(main_name)
    if not probe.get("ok"):
        try:
            _remove_stage_pkg(main_name)
        except Exception:
            pass
        log("安装被静态校验拦下 %s：%s" % (main_name, probe.get("error")), "WARN")
        return {"ok": False, "incompatible": bool(probe.get("incompatible")),
                "name": main_name, "spec": spec,
                "error": "插件没通过静态校验：" + probe.get("error", "")}

    link_names = added | {main_name}
    linked, skipped, failed = _link_into_profile(stage_modules, link_names)
    _write_profile_dep(main_name, version, spec)
    patched = _register_patch(main_name)
    # 兼容宿主已移除：bundle 插件必须写进 profile 的 dsh.profile.bundles 才会被 DSH 加载
    try:
        _add_bundle(main_name)
    except Exception as _e_b:
        log("写 profile bundles 失败（不致命）：%r" % _e_b, "WARN")
    enabled = main_name in set(_profile_bundles())

    log("安装完成 %s v%s（挂载 %d，跳过 %d，%.1fs）"
        % (main_name, version, len(linked), len(skipped), time.time() - t0))
    try:
        mirrored = _mirror_to_profiles(main_name, version, spec)
    except Exception as _e4:
        log("镜像到其它 profile 失败（不致命）：%r" % _e4, "WARN")
        mirrored = []
    return {
        "ok": True,
        "name": main_name,
        "version": version,
        "linked": len(linked),
        "skipped": skipped,
        "failed": failed,
        "patch": patched,
        "enabled": enabled,
        "mirrored": mirrored,
        "elapsed": round(time.time() - t0, 1),
        "need_restart": True,
        "tail": tail[-400:],
    }


def _list_pkg_names(nm_dir):
    """列出 node_modules 下的包名（含 @scope/pkg），用于事务差量回滚。"""
    out = set()
    try:
        if not os.path.isdir(nm_dir):
            return out
        for n in os.listdir(nm_dir):
            if n.startswith("."):
                continue
            p = os.path.join(nm_dir, n)
            if not (os.path.isdir(p) or os.path.islink(p)):
                continue
            if n.startswith("@") and os.path.isdir(p) and not os.path.islink(p):
                try:
                    for c in os.listdir(p):
                        cp = os.path.join(p, c)
                        if os.path.isdir(cp) or os.path.islink(cp):
                            out.add(n + "/" + c)
                except Exception:
                    pass
            else:
                out.add(n)
    except Exception:
        pass
    return out


def _remove_dir_or_link(path):
    try:
        os.rmdir(path)                 # junction / 空目录：先拆链接，避免钻进真实包删数据
        return True
    except Exception:
        pass
    try:
        if os.path.islink(path):
            os.unlink(path)
            return True
    except Exception:
        pass
    try:
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
            return True
    except Exception:
        pass
    return False


class _MarketTxn:
    """安装事务快照：失败时把 profile/镜像/暂存目录恢复到安装前状态（原子回滚）。"""

    def __init__(self):
        self.active = True
        self.files = {}
        self.dirs = {}
        roots = [STAGE_DIR]
        for prof in dict.fromkeys([PROFILE] + list(MIRROR_PROFILES) + ["dfyweb"]):
            if not prof:
                continue
            pdir = os.path.join(DSH_HOME, "profiles", prof)
            if os.path.isdir(pdir):
                roots.append(pdir)
        for d in roots:
            for fn in ("package.json", "cordis.patch.yml"):
                p = os.path.join(d, fn)
                self.files[p] = self._read_bytes(p)
            nm = os.path.join(d, "node_modules")
            self.dirs[nm] = _list_pkg_names(nm)
        for p in (PROFILE_PKG, PATCH_FILE):
            if p not in self.files:
                self.files[p] = self._read_bytes(p)
        # 镜像/主 profile 可能不在 roots（目录当时不存在）：记录其 node_modules 集合
        for prof in dict.fromkeys([PROFILE] + list(MIRROR_PROFILES) + ["dfyweb"]):
            if not prof:
                continue
            nm = os.path.join(DSH_HOME, "profiles", prof, "node_modules")
            self.dirs.setdefault(nm, set())

    @staticmethod
    def _read_bytes(p):
        try:
            with open(p, "rb") as f:
                return f.read()
        except Exception:
            return None

    def commit(self):
        self.active = False

    def rollback(self):
        removed, restored = [], []
        if not self.active:
            return {"removed": removed, "restored": restored}
        try:
            for nm, before in self.dirs.items():
                after = _list_pkg_names(nm)
                for name in sorted(after - before):
                    full = os.path.join(nm, *name.split("/"))
                    if _remove_dir_or_link(full):
                        removed.append(name)
                        if name.startswith("@"):
                            pass
                    try:
                        unlink_plugin_skills(name)
                    except Exception:
                        pass
            for p, data in self.files.items():
                try:
                    if data is None:
                        if os.path.isfile(p):
                            os.remove(p)
                            restored.append(os.path.basename(p))
                    else:
                        cur = self._read_bytes(p)
                        if cur != data:
                            os.makedirs(os.path.dirname(p), exist_ok=True)
                            with open(p, "wb") as f:
                                f.write(data)
                            restored.append(os.path.basename(p))
                except Exception:
                    pass
        except Exception as _e:
            log("回滚异常：%r" % (_e,), "ERROR")
        finally:
            self.active = False
        return {"removed": removed, "restored": restored}


def _record_receipt(spec, r):
    """把成功安装的来源、版本与校验结果写入 data/market_receipts.json（可审计）。"""
    try:
        p = os.path.join(_data_root(), "market_receipts.json")
        d = _read_json(p, {}) or {}
        name = str(r.get("name") or "").strip()
        if not name:
            return
        v = r.get("verify") if isinstance(r.get("verify"), dict) else {}
        d[name] = {"spec": str(spec or ""), "version": str(r.get("version") or ""),
                   "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "sha256": v.get("sha256") or "",
                   "digest": v.get("digest") or "absent",
                   "trust": v.get("trust") or "unpinned",
                   "signature": v.get("signature") or "not_configured"}
        keep = sorted(d.items(), key=lambda kv: str((kv[1] or {}).get("at") or ""))[-200:]
        _write_json(p, dict(keep))
    except Exception as _e:
        log("写安装收据失败（不致命）：%r" % (_e,), "WARN")


def install(spec, name_hint=""):
    """安装事务包装：失败/异常自动回滚，成功后写收据。签名与完整性校验见 dfy_market_verify。"""
    txn = _MarketTxn()
    try:
        r = _install_impl(spec, name_hint)
    except Exception as e:
        rb = txn.rollback()
        log("安装异常已回滚：%r" % (e,), "ERROR")
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e), "rolled_back": rb}
    if not isinstance(r, dict):
        r = {"ok": False, "error": "安装返回格式异常"}
    if r.get("ok"):
        txn.commit()
        _record_receipt(spec, r)
        return r
    rb = txn.rollback()
    r["rolled_back"] = rb
    if rb.get("removed") or rb.get("restored"):
        log("安装失败已回滚：removed=%s restored=%s"
            % (",".join(rb.get("removed") or []) or "-", ",".join(rb.get("restored") or []) or "-"))
    return r


def uninstall(name):
    """从 profile 撤掉一个插件（package.json + node_modules + 启用条目）。"""
    name = (name or "").strip()
    if not name or not re.match(r"^(@[a-z0-9-._~]+/)?[a-z0-9-._~]+$", name, re.I):
        return {"ok": False, "error": "包名不合法"}

    # 先看 DSH 工作区（dfysdk）里有没有它 —— 市场安装的主路径就落在那里
    try:
        import dfy_dshsdk
        rows = (dfy_dshsdk.plugins().get("rows") or [])
        if any((r.get("name") or "") == name for r in rows):
            r = dfy_dshsdk.uninstall(name)
            if r.get("ok"):
                r["note"] = "已从 DSH 工作区卸载"
                # dfy_dshsdk 只摘 bundles，不摘 dependencies，这里补齐
                try:
                    d = _read_json(PROFILE_PKG, {}) or {}
                    deps = dict(d.get("dependencies") or {})
                    if deps.pop(name, None) is not None:
                        d["dependencies"] = deps
                        _write_json(PROFILE_PKG, d)
                except Exception as _e1:
                    log("清理 profile dependencies 失败：%r" % _e1, "WARN")
                try:
                    r["unmirrored"] = _unmirror_from_profiles(name)
                except Exception as _e2:
                    log("撤镜像失败（不致命）：%r" % _e2, "WARN")
            return r
    except Exception as _e:
        log("工作区卸载检查失败：%r" % _e, "WARN")

    d = _read_json(PROFILE_PKG, {}) or {}
    deps = dict(d.get("dependencies") or {})
    deps.pop(name, None)
    d["dependencies"] = deps
    _write_json(PROFILE_PKG, d)

    dst = os.path.join(PROFILE_MODULES, *name.split("/"))
    try:
        if os.path.islink(dst):
            os.unlink(dst)
        elif os.path.isdir(dst):
            shutil.rmtree(dst, ignore_errors=True)
    except Exception as e:
        log("移除目录失败：%r" % e, "WARN")

    # 只删我们自己追加的「裸条目」（没有 config 的那种）；带 config 的
    # 是用户在 DSH 里配过的，绝不能动
    try:
        with open(PATCH_FILE, encoding="utf-8") as f:
            s = f.read()
        s2 = re.sub(r"^- id:\s*\S+\n\s*name:\s*[\"']?%s[\"']?\s*\n(?=^- id:|\Z)"
                    % re.escape(name), "", s, flags=re.M)
        if s2 != s:
            with open(PATCH_FILE, "w", encoding="utf-8") as f:
                f.write(s2)
    except Exception as e:
        log("清理启用条目失败：%r" % e, "WARN")

    # stage 里也去掉，避免下次安装时被旧依赖带回来
    try:
        sp = os.path.join(STAGE_DIR, "package.json")
        sd = _read_json(sp, {}) or {}
        sdeps = dict(sd.get("dependencies") or {})
        if sdeps.pop(name, None) is not None:
            sd["dependencies"] = sdeps
            _write_json(sp, sd)
    except Exception:
        pass

    try:
        _unmirror_from_profiles(name)
    except Exception as _e3:
        log("撤镜像失败（不致命）：%r" % _e3, "WARN")

    log("已卸载：%s" % name)
    return {"ok": True, "name": name, "need_restart": True}


WINDOW_TITLE = "DSH 插件市场 · 联网"


def bring_window():
    """把已开着的市场窗口拉到前台。"""
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        u.FindWindowW.restype = wintypes.HWND
        u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        h = u.FindWindowW(None, WINDOW_TITLE)
        if not h:
            return False
        u.ShowWindow(h, 9)   # SW_RESTORE
        u.SetForegroundWindow(h)
        return True
    except Exception:
        return False


def open_window():
    """弹市场窗口（单实例）。返回 {ok, pid, already}。"""
    # 一律走主窗口内嵌市场（和豆包一样在应用里开，不再起独立 pywebview 窗口：
    # 那个窗口会被主窗口挡住，点击「插件市场」看起来就像没反应）。
    # 前端收到 embedded=True 会 openPluginHub() + hubShow('market')，用的是同一套 market_* 接口。
    return {"ok": True, "embedded": True}


def _open_window_legacy():
    """保留原来的独立窗口实现，备用（当前不调用）。"""
    # 安装版（frozen）：没有独立 python.exe 与松散 .py 脚本，子进程方式必然
    # 报「找不到市场窗口脚本」。改走主窗口内嵌市场（同一套 market_* 接口），
    # 前端收到 embedded 后直接切到应用内市场视图。
    if getattr(sys, "frozen", False):
        return {"ok": True, "embedded": True}
    pid = window_pid()
    if pid:
        bring_window()
        return {"ok": True, "pid": pid, "already": True}
    exe = os.path.join(os.path.dirname(sys.executable), "python.exe")
    if not os.path.isfile(exe):
        exe = sys.executable
    ui = os.path.join(_THIS_DIR, "dfy_market_ui.py")
    ui = os.path.normpath(ui)
    if not os.path.isfile(ui):
        return {"ok": False, "error": "找不到市场窗口脚本：%s" % ui}
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        # 给子进程一个真实的 stdout（pywebview 在没有标准输出时会初始化失败），
        # 写到日志里，出问题能查
        logf = open(os.path.join(CACHE_DIR, "ui.log"), "a", encoding="utf-8", errors="replace")
        p = subprocess.Popen(
            [exe, ui], cwd=os.path.dirname(ui),
            creationflags=0x00000008 | 0x00000200,  # DETACHED | NEW_GROUP
            stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
            close_fds=True)
        try:
            logf.close()
        except Exception:
            pass
    except Exception as e:
        return {"ok": False, "error": str(e)}
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(PID_FILE, "w", encoding="utf-8") as f:
            f.write(str(p.pid))
    except Exception:
        pass
    log("市场窗口已启动 pid=%s" % p.pid)
    return {"ok": True, "pid": p.pid, "already": False}


def _find_window():
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        u.FindWindowW.restype = wintypes.HWND
        u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        return u.FindWindowW(None, WINDOW_TITLE)
    except Exception:
        return 0


def window_pid():
    """进程活着 **而且窗口真的在** 才算数——只凭 pid 会把僵死实例算成已开。"""
    try:
        with open(PID_FILE, encoding="utf-8") as f:
            pid = int((f.read() or "0").strip() or 0)
    except Exception:
        pid = 0
    if not pid:
        return 0
    try:
        import psutil
        p = psutil.Process(pid)
        ok = "dfy_market_ui" in " ".join(p.cmdline() or [])
    except Exception:
        ok = False
    if ok and _find_window():
        return pid
    # 进程在但窗口没了（或根本不在了）：清掉记录，让下次能重新拉起
    try:
        os.remove(PID_FILE)
    except Exception:
        pass
    return 0


def close_window():
    pid = window_pid()
    if not pid:
        return {"ok": True, "closed": False}
    try:
        import psutil
        psutil.Process(pid).terminate()
        return {"ok": True, "closed": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def set_enabled(name, on=True, only=None):
    """启用/停用插件：只改 profile 的 dsh.profile.bundles（宿主和内核都读它）。

    语义与 DSH 界面上的开关一致：禁用 = 从 bundles 删名，不动 dependencies
    （包还在盘上，随时能再开）。only 用来限定 profile：纯界面插件（client
    platform=web，比如 dshmarket）只该进 dfyweb，别让内核也去加载它。
    """
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "缺少插件名"}
    profs = list(only) if only else [PROFILE] + [p for p in MIRROR_PROFILES if p and p != PROFILE]
    changed, skipped = [], []
    for prof in dict.fromkeys([p for p in profs if p]):
        pkgf = os.path.join(DSH_HOME, "profiles", prof, "package.json")
        if not os.path.isfile(pkgf):
            skipped.append(prof)
            continue
        d = _read_json(pkgf, {}) or {}
        pnode = d.setdefault("dsh", {}).setdefault("profile", {})
        b = [x for x in (pnode.get("bundles") or []) if isinstance(x, str)]
        if on:
            if name in b:
                skipped.append(prof)
                continue
            b.append(name)
        else:
            if name not in b:
                skipped.append(prof)
                continue
            b = [x for x in b if x != name]
        pnode["bundles"] = b
        _write_json(pkgf, d)
        changed.append(prof)
    if changed:
        log("插件%s：%s（%s）" % ("启用" if on else "停用", name, ",".join(changed)))
    return {"ok": bool(changed), "name": name, "on": bool(on),
            "changed": changed, "skipped": skipped}


if __name__ == "__main__":
    import sys as _sys
    _args = [a for a in _sys.argv[1:] if a.strip()]
    _cmd = _args[0] if _args else ""
    if _cmd in ("--search", "--installed", "--install", "--uninstall",
                "--enable", "--enable-web", "--disable"):
        if _cmd == "--search":
            q = " ".join(_args[1:]).strip()
            res = search(q, size=15)
            rows = res.get("rows") or []
            print("命中 %s 条，显示 %d 条（按 star 排）：" % (res.get("total", 0), len(rows)))
            for it in rows:
                spec = it.get("npm") or it.get("name")
                print("- %-32s ★%-5s %s%s" % (it.get("name"), it.get("stars") or 0,
                                             str(it.get("desc") or "")[:56].replace("\n", " "),
                                             "  [已装]" if it.get("installed") else ""))
                print("  install: %s" % spec)
        elif _cmd == "--installed":
            ins = installed()
            print("已装 %d 个：" % len(ins))
            for nm, it in ins.items():
                print("- %-32s v%-10s %s%s" % (nm, it.get("version") or "?",
                                               "启用" if it.get("enabled") else "停用",
                                               "" if it.get("present") else "  [盘上没有]"))
        elif _cmd == "--install":
            if len(_args) < 2:
                print("用法：--install <包名|github:owner/repo>")
                raise SystemExit(2)
            r = install(_args[1])
            print(json.dumps({k: r.get(k) for k in
                              ("ok", "name", "version", "restart", "need_restart",
                               "skills", "error", "note") if k in r},
                             ensure_ascii=False, indent=1))
        elif _cmd == "--uninstall":
            if len(_args) < 2:
                print("用法：--uninstall <包名>")
                raise SystemExit(2)
            print(json.dumps(uninstall(_args[1]), ensure_ascii=False, indent=1)[:1500])
        elif _cmd in ("--enable", "--disable", "--enable-web"):
            if len(_args) < 2:
                print("用法：%s <包名>" % _cmd)
                raise SystemExit(2)
            only = ["dfyweb", "web"] if _cmd == "--enable-web" else None
            print(json.dumps(set_enabled(_args[1], on=(_cmd != "--disable"), only=only),
                             ensure_ascii=False, indent=1))
        raise SystemExit(0)
    if _cmd in ("--sync-back", "--link-skills"):
        if _cmd == "--sync-back":
            print(json.dumps(sync_back_from_profiles(), ensure_ascii=False, indent=1))
        else:
            names = _args[1:]
            if not names:
                _d = _read_json(PROFILE_PKG, {}) or {}
                names = [x for x in (((_d.get("dsh") or {}).get("profile") or {})
                                     .get("bundles") or []) if isinstance(x, str)]
            out = {}
            for n in names:
                res = link_plugin_skills(n)
                for k, v in res.items():
                    if isinstance(v, list):
                        out.setdefault(k, []).extend(["%s:%s" % (n, x) for x in v])
                    else:
                        out.setdefault(k, v)
            print(json.dumps(out, ensure_ascii=False, indent=1))
        raise SystemExit(0)
    print(json.dumps(status(), ensure_ascii=False, indent=1))
    print("total:", len(catalog(wait=True).get("plugins") or []))
