# -*- coding: utf-8 -*-
"""阶段 2b：插件市场 / 内置引擎安装 / 插件清单与自写插件（从大肥鱼AI.py 机械搬运，行为不变）。

运行期依赖主程序注入：_ui_push / _ollama_chat_once / _net_log / _log_api_err /
PLUGIN_MANIFEST（主程序定义后赋值到本模块全局）。
"""
import json
import os
import re
import sys
import threading
import time

import dfy_paths as _paths
from dfy_settings_api import load_setting

base = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = _paths.ensure(_paths.data_dir())

_ui_push = None
_ollama_chat_once = None
_net_log = None
_log_api_err = None
PLUGIN_MANIFEST = []


_MARKET_PRIMED = {"done": False}


def _market_mod():
    import dfy_market
    if not _MARKET_PRIMED["done"]:
        # 首次进来先在后台把目录拉一遍，界面立刻有东西看
        _MARKET_PRIMED["done"] = True
        try:
            dfy_market.prime_async()
        except Exception:
            pass
    return dfy_market


def market_status():
    try:
        m = _market_mod()
        out = m.status()
        try:
            out["installed"] = list(m.installed().values())
        except Exception:
            out["installed"] = []
        return out
    except Exception as e:
        return {"ok": False, "total": 0, "error": str(e)}


def market_categories():
    try:
        return _market_mod().categories()
    except Exception:
        return []


def market_search(q="", category="all", page=0, size=40, sort="stars"):
    """在官方目录里本地过滤（毫秒级），不打网络。"""
    try:
        def _i(v, d):
            try:
                return int(float(str(v)))
            except Exception:
                return d
        cat = "" if str(category) in ("", "all", "None") else str(category)
        return _market_mod().search(str(q or ""), cat, _i(page, 0),
                                    min(200, max(1, _i(size, 40))), str(sort or "stars"))
    except Exception as e:
        return {"ok": False, "total": 0, "rows": [], "error": str(e)}


def market_install(spec=""):
    """装进 DSH 的 profile，装完两边都算已安装。"""
    try:
        if not str(spec).strip():
            return {"ok": False, "error": "没给包名"}
        return _market_mod().install(str(spec).strip())
    except Exception as e:
        return {"ok": False, "error": str(e)}


_ENGINE_BOOT = {
    "state": "idle",        # idle / running / done / error
    "phase": "",
    "percent": 0.0,
    "bytes_done": 0,
    "bytes_total": 0,
    "error": "",
    "version": "",
}


def _engine_boot_mod():
    import dfy_engine_bootstrap as eb
    return eb


def engine_status():
    """引擎是否就绪 + 下载进度。前端每 1–2 秒轮询一次即可。"""
    try:
        eb = _engine_boot_mod()
        installed = eb.is_engine_installed()
        out = {"ok": True, "installed": installed}
        out.update({k: _ENGINE_BOOT.get(k) for k in
                    ("state", "phase", "percent", "bytes_done", "bytes_total", "error")})
        if installed:
            try:
                out["version"] = eb.EngineBootstrap(eb.default_data_root()).installed_version()
            except Exception:
                out["version"] = ""
        else:
            try:
                out["manifest_url"] = (eb.EngineBootstrap(
                    eb.default_data_root()).manifest_url or "")[:300]
            except Exception:
                out["manifest_url"] = ""
        return out
    except Exception as e:
        return {"ok": False, "error": str(e), "installed": False}


def engine_install():
    """手动/自动触发下载。重复调用是安全的，已经在跑就直接返回。"""
    try:
        eb = _engine_boot_mod()
        if eb.is_engine_installed():
            return {"ok": True, "already": True}
        if _ENGINE_BOOT.get("state") == "running":
            return {"ok": True, "running": True}

        def _prog(phase, **kw):
            _ENGINE_BOOT["phase"] = phase
            if kw.get("percent") is not None:
                _ENGINE_BOOT["percent"] = round(float(kw["percent"]), 1)
            if kw.get("bytes_done"):
                _ENGINE_BOOT["bytes_done"] = int(kw["bytes_done"])
            if kw.get("bytes_total"):
                _ENGINE_BOOT["bytes_total"] = int(kw["bytes_total"])
            if phase == "error":
                _ENGINE_BOOT["error"] = str(kw.get("error") or "")
                _ENGINE_BOOT["state"] = "error"
            elif phase == "done":
                _ENGINE_BOOT["state"] = "done"
                _ENGINE_BOOT["percent"] = 100.0

        def _done(ok, r):
            r = r or {}
            if ok:
                _ENGINE_BOOT["state"] = "done"
                _ENGINE_BOOT["percent"] = 100.0
                _ENGINE_BOOT["version"] = str(r.get("version") or "")
                _push_engine_event("done", _ENGINE_BOOT["version"])
            else:
                _ENGINE_BOOT["state"] = "error"
                _ENGINE_BOOT["error"] = str(r.get("error") or "未知错误")
                _push_engine_event("error", _ENGINE_BOOT["error"])

        _ENGINE_BOOT["state"] = "running"
        _ENGINE_BOOT["phase"] = "checking"
        _ENGINE_BOOT["percent"] = 0.0
        _ENGINE_BOOT["error"] = ""
        bp = eb.EngineBootstrap(eb.default_data_root(), progress=_prog)
        bp.ensure_async(on_done=_done)
        _push_engine_event("start", "")
        return {"ok": True, "started": True}
    except Exception as e:
        _ENGINE_BOOT["state"] = "error"
        _ENGINE_BOOT["error"] = str(e)
        return {"ok": False, "error": str(e)}


def _push_engine_event(kind, detail=""):
    """把引擎状态变化推给前端；前端没挂回调也不影响。"""
    payload = json.dumps({"kind": kind, "detail": str(detail)[:200]},
                         ensure_ascii=False)
    _ui_push("engine",
             "(function(p){try{if(window.__dfyEngineEvent)window.__dfyEngineEvent(p);}catch(e){}})(%s)"
             % payload)


def _auto_engine_bootstrap():
    """启动后自动补引擎。

    只在「没装 + 配了下载源」时自动跑，避免没配源时每台机器都弹错误。
    延迟 3 秒，让主界面先起来。
    """
    def worker():
        time.sleep(3)
        try:
            eb = _engine_boot_mod()
            if eb.is_engine_installed():
                return
            bp = eb.EngineBootstrap(eb.default_data_root())
            if not bp.manifest_url:
                _push_engine_event("no_source", "")
                return
            engine_install()
        except Exception as e:
            _push_engine_event("error", str(e))

    t = threading.Thread(target=worker, name="dfy-engine-auto", daemon=True)
    t.start()
    return t


def plugin_list():
    """给前端显示已装插件清单。

    以前这里只返回 plugins/*.py 的 Python 插件，市场装的 DSH 插件
    （node_modules 里的 npm 包）永远进不来，用户会以为"装了没同步"。
    现在把两边合成一份，用 kind 区分：Python 插件没有 kind，DSH 插件 kind='dsh'。
    """
    out = list(PLUGIN_MANIFEST)
    try:
        import dfy_market as _mk
        rows = _mk.installed() or {}
        for name, v in rows.items():
            # 工作区（dfysdk）里的插件没有宿主名单，enabled 字段就是「已挂载」，
            # 所以两处任一为真都算开着，否则市场装完会显示「已关」。
            on = bool(v.get("host_enabled") or v.get("enabled"))
            loaded = bool(v.get("loaded"))
            err = (v.get("load_error") or "").strip()
            present = bool(v.get("present"))
            if not present:
                note = ("包目录丢了（package.json 里还记着），点一下重新安装就能修好"
                        if on else "包目录丢了，重新安装后才会生效")
            elif on and not loaded:
                note = err[:160] or "已启用但宿主没加载起来"
            elif on:
                note = ""
            else:
                note = "未加入宿主加载名单，打开开关后重启生效"
            out.append({
                "id": "dsh:" + name,
                "pkg": name,
                "name": name,
                "icon": "🐋",
                "version": v.get("version") or "",
                "enabled": on,
                # 目录都没了肯定算异常；没启用不算异常；启用了却加载失败才算
                "ok": bool(present) and (loaded if on else True),
                "present": present,
                "note": note,
                "kind": "dsh",
                "desc": (v.get("description") or "")[:160],
                "apis": [],
            })
    except Exception as e:
        try:
            _log_api_err(lambda: None, e)
        except Exception:
            pass
    return out


def plugin_set_enabled(pid, on):
    """前端开关插件：写 data/plugins.json，重启后生效。

    只改开关文件，不动正在跑的插件——中途卸载插件容易把它起的线程弄成孤儿，
    让用户重启一次最省心。
    """
    import json as _json
    pid = str(pid or "").strip()
    if not pid:
        return {"ok": False, "error": "缺插件 id"}
    want = bool(on)
    path = os.path.join(DATA_DIR, "plugins.json")
    sw = {}
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                sw = _json.load(f) or {}
    except Exception:
        sw = {}
    sw[pid] = want
    try:
        with open(path, "w", encoding="utf-8") as f:
            _json.dump(sw, f, ensure_ascii=False, indent=2)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "id": pid, "enabled": want, "restart": True,
            "note": "已%s，重启大肥鱼后生效" % ("开启" if want else "关闭")}


_PLUGIN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "plugins")


_PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")


_PLUGIN_CONTRACT = """你在大肥鱼AI里写一个插件。大肥鱼的插件就是 plugins 目录下一个 .py 文件，契约如下：

文件头必须有这四个模块级常量：
PLUGIN_ID = "英文小写下划线 id"
NAME = "中文名字"
ICON = "一个 emoji"
VERSION = "1.0.0"

必须提供 setup(ctx)：模块被加载时调用一次，里面挂线程必须用 daemon=True，别阻塞主线程。
可选提供 apis()：返回 {函数名: 函数}，这些函数会直接挂到前端 window.pywebview.api 上，前端可以 await 调用，参数和返回值都要能 JSON 序列化。
可选提供 shutdown()：停插件时清理。
可选提供 on_event(event, data)：接收主程序广播的事件。

ctx 能用的东西：
ctx.plugin_data(PLUGIN_ID, "data.json")  → 该插件专属数据文件路径（在 data/plugins/<id>/ 下，别写别的地方）
ctx.log(msg)                            → 写日志到缓存目录 _plugins.log
ctx.chat(text)                          → 让大肥鱼本体回一句话（会带上人格和记忆）
ctx.ollama_chat(messages, model=None)   → 直接调本地模型，返回文本
ctx.get_model()                         → 当前模型名

硬约束：
1. 只用一个文件，不要新增依赖包；只能用 Python 标准库 + 项目里已有的 requests/urllib。
2. 禁止访问 C 盘任何路径、禁止写注册表、禁止弹窗、禁止 subprocess 起 GUI。
3. 所有网络请求必须 try/except 兜住，异常只 log 不抛。
4. 不要 import 大肥鱼主程序的模块，只能通过 ctx 拿能力。
5. 只输出一个 ```python 代码块，不要解释。"""


def _plugin_dir():
    d = _PLUGIN_DIR
    if not os.path.isdir(d):
        try:
            alt = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "plugins")
            if os.path.isdir(alt):
                return alt
        except Exception:
            pass
    return d


def _strip_code_fence(text):
    """模型爱在代码外面包 ```，剥掉围栏并截到第一个 PLUGIN_ID 开始。"""
    t = text or ""
    if "```" in t:
        parts = t.split("```")
        # 取最长的那个围栏块
        blocks = [p for p in parts if "PLUGIN_ID" in p]
        if blocks:
            t = max(blocks, key=len)
        else:
            t = parts[1] if len(parts) > 1 else t
    if t.lower().startswith("python"):
        t = t[6:]
    idx = t.find("PLUGIN_ID")
    if idx > 0:
        t = t[idx:]
    return t.strip() + "\n"


def plugin_forge_prompt():
    """前端展示用：告诉用户模型会按什么规矩写。"""
    return {"ok": True, "contract": _PLUGIN_CONTRACT,
            "note": "生成后先编译校验，通过才写进 plugins 目录"}


def plugin_forge_generate(desc, model=None):
    """让模型照插件契约写一个插件，只返回代码，不落盘。"""
    desc = (desc or "").strip()
    if not desc:
        return {"ok": False, "error": "先说清楚这个插件要干什么"}
    if len(desc) > 2000:
        desc = desc[:2000]
    mdl = (model or load_setting("model") or "qwen3:8b")
    msgs = [
        {"role": "system", "content": _PLUGIN_CONTRACT},
        {"role": "user", "content": "我要一个这样的插件：%s\n\n直接给完整代码。" % desc},
    ]
    try:
        raw = _ollama_chat_once(msgs, mdl, timeout=120, num_predict=1400)
    except Exception as e:
        return {"ok": False, "error": "模型没写出来：%s" % e}
    code = _strip_code_fence(raw)
    if "PLUGIN_ID" not in code or "def setup" not in code:
        return {"ok": False, "error": "模型这次没按插件契约写（缺 PLUGIN_ID 或 setup），再试一次",
                "raw": code[:400]}
    pid = ""
    m = re.search(r'PLUGIN_ID\s*=\s*["\']([^"\']+)["\']', code)
    if m:
        pid = m.group(1).strip()
    name = ""
    m2 = re.search(r'NAME\s*=\s*["\']([^"\']+)["\']', code)
    if m2:
        name = m2.group(1).strip()
    # 先做语法体检，省得把坏文件写进插件目录
    ok, err = _forge_check(pid, code)
    if not ok:
        return {"ok": False, "error": err, "code": code, "id": pid}
    return {"ok": True, "code": code, "id": pid, "name": name or pid, "model": mdl}


def _forge_check(pid, code):
    """id 合法 + 能编译 + 能在独立子进程里真加载一次。

    最后这步是照 DSH 的 forge 做法搬过来的：插件代码在子进程里 exec_module 一遍，
    缺 PLUGIN_ID/setup 或者一 import 就炸的，绝不会进主进程、也不会写进 plugins 目录。
    """
    if not pid or not _PLUGIN_ID_RE.match(pid):
        return False, "PLUGIN_ID 只能用英文小写字母开头 + 小写字母/数字/下划线（2-32 位）"
    import py_compile
    import tempfile
    import subprocess
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(suffix=".py", prefix="dfyforge_")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(code)
        py_compile.compile(tmp, doraise=True, cfile=tmp + "c")
        probe = (
            "import importlib.util,sys\n"
            "spec=importlib.util.spec_from_file_location('dfy_probe',sys.argv[1])\n"
            "m=importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(m)\n"
            "assert getattr(m,'PLUGIN_ID',None),'no PLUGIN_ID'\n"
            "assert getattr(m,'NAME',None),'no NAME'\n"
            "assert callable(getattr(m,'setup',None)),'no setup'\n"
            "print('ok')\n"
        )
        r = subprocess.run([sys.executable, "-c", probe, tmp],
                           capture_output=True, text=True, timeout=25)
        if not (r.returncode == 0 and "ok" in (r.stdout or "")):
            tail = ((r.stderr or "") + (r.stdout or "")).strip().splitlines()
            return False, "代码能编译但加载不起来：" + (tail[-1] if tail else "未知错误")
        return True, ""
    except Exception as e:
        return False, "代码体检没过：%s" % e
    finally:
        for p in (tmp, (tmp + "c") if tmp else None):
            try:
                if p and os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass


def plugin_forge_save(code, pid=None):
    """把模型写好的插件落盘 + 打开开关。"""
    code = _strip_code_fence(code or "")
    if not code:
        return {"ok": False, "error": "代码是空的"}
    m = re.search(r'PLUGIN_ID\s*=\s*["\']([^"\']+)["\']', code)
    real_id = (pid or (m.group(1) if m else "")).strip()
    if not real_id and m is None:
        return {"ok": False, "error": "代码里没有 PLUGIN_ID"}
    ok, err = _forge_check(real_id, code)
    if not ok:
        return {"ok": False, "error": err}
    d = _plugin_dir()
    try:
        os.makedirs(d, exist_ok=True)
    except Exception as e:
        return {"ok": False, "error": "插件目录建不了：%s" % e}
    path = os.path.join(d, real_id + ".py")
    if not os.path.abspath(path).startswith(os.path.abspath(d) + os.sep):
        return {"ok": False, "error": "插件 id 不合法"}
    try:
        # 覆盖前留一份旧版，免得手滑把已有插件写坏
        if os.path.exists(path):
            bak = path + ".bak"
            try:
                import shutil as _sh
                _sh.copy2(path, bak)
            except Exception:
                pass
        with open(path, "w", encoding="utf-8") as f:
            f.write(code)
    except Exception as e:
        return {"ok": False, "error": "写文件失败：%s" % e}
    try:
        plugin_set_enabled(real_id, True)
    except Exception:
        pass
    try:
        _net_log("插件生成：%s → %s" % (real_id, path))
    except Exception:
        pass
    return {"ok": True, "id": real_id, "path": path, "restart": True,
            "note": "已写进 plugins 目录并打开开关，重启大肥鱼后它就上岗"}
