import api_base
import webview
import os
import ctypes
import threading
import functools
import time
import json
import urllib.request
import urllib.error
import urllib.parse
import subprocess
import sys
import re
import base64
import datetime
import llm_params          # num_ctx / keep_alive 的唯一来源，改动前先看那个文件
import socket

# 子进程一律不弹控制台（用户反馈：启动时黑框闪一下）。必须放在任何 spawn 之前。
# DFY_NO_WIN_PATCH=1 可以关掉它，用来复现"没补丁时会闪"的对照。
try:
    if os.environ.get("DFY_NO_WIN_PATCH") != "1":
        import dfy_win
        dfy_win.install_no_window()
except Exception:
    pass

# 桌宠/插件的工作区已从 C:\Users\<用户>\.dsh 搬到 D 盘。
# 这里兜底设一次：不管用 start.ps1、bat 还是直接跑 py，插件都能找对地方。
# 用户环境变量里也设了 DSH_HOME，但没有重新登录时不一定生效。
os.environ.setdefault("DSH_HOME", os.path.join(os.path.dirname(os.path.abspath(__file__)), "dsh_web", "dshhome"))

# 单实例锁：防止多个窗口同时运行互相覆盖聊天记录
_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\DaFeiYuAI_SingleInstance_v1")
if ctypes.windll.kernel32.GetLastError() == 183 and os.environ.get("DFY_ALLOW_MULTI") != "1":  # ERROR_ALREADY_EXISTS
    # 已有实例运行，把已有窗口唤到前台后退出
    try:
        import ctypes.wintypes as wt
        EnumWindows = ctypes.windll.user32.EnumWindows
        EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
        GetWindowTextW = ctypes.windll.user32.GetWindowTextW
        GetWindowTextLengthW = ctypes.windll.user32.GetWindowTextLengthW
        IsWindowVisible = ctypes.windll.user32.IsWindowVisible
        SetForegroundWindow = ctypes.windll.user32.SetForegroundWindow
        ShowWindow = ctypes.windll.user32.ShowWindow
        def _foreach(hwnd, lparam):
            if IsWindowVisible(hwnd):
                n = GetWindowTextLengthW(hwnd)
                if n > 0:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    GetWindowTextW(hwnd, buf, n + 1)
                    if "大肥鱼AI" in buf.value:
                        ShowWindow(hwnd, 9)
                        SetForegroundWindow(hwnd)
                        return False
            return True
        EnumWindows(EnumProc(_foreach), 0)
    except Exception:
        pass
    sys.exit(0)

base = os.path.dirname(os.path.abspath(__file__))
html_path = os.path.join(base, "大肥鱼AI.html")

# 新版前端（Vite 构建产物）：DFY_UI=next 时切过去，出问题去掉环境变量即可回退旧界面。
# 两套界面共用同一份后端 API，切换不需要改别的代码。
_UI_NEXT = os.environ.get("DFY_UI_DIST") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "web", "dist", "index.html")
if os.environ.get("DFY_UI", "").strip().lower() in ("next", "v2", "new") and os.path.exists(_UI_NEXT):
    html_path = _UI_NEXT
icon_path = os.path.join(base, "ds图片", "avatar.ico")

# 调试用：DFY_REMOTE_DEBUG_PORT=9334 可打开 WebView2 远程调试端口（平时不设置则不生效）
_dbg_port = os.environ.get("DFY_REMOTE_DEBUG_PORT")
if _dbg_port:
    try:
        webview.settings["REMOTE_DEBUGGING_PORT"] = int(_dbg_port)
    except Exception:
        pass


chats_file = os.path.join(os.environ.get("DFY_DATA_DIR") or r"D:\本地部署大肥鱼环境\data", "chats.json")
memory_file = os.path.join(os.environ.get("DFY_DATA_DIR") or r"D:\本地部署大肥鱼环境\data", "memory.json")
cache_dir = os.environ.get("DFY_CACHE_DIR") or r"D:\大肥鱼缓存"
os.makedirs(cache_dir, exist_ok=True)

# ===== 打包 exe 模式：ds图片 是临时解压目录（退出即删），可写文件全部改放 data 目录 =====
FROZEN = getattr(sys, "frozen", False)
DATA_DIR = os.environ.get("DFY_DATA_DIR") or r"D:\本地部署大肥鱼环境\data"
if FROZEN:
    os.makedirs(DATA_DIR, exist_ok=True)
    # 启动时把持久化的头像回填到解压目录，网页端预览才有图
    try:
        _persist_av = os.path.join(DATA_DIR, "user_avatar.jpg")
        _bundled_av = os.path.join(base, "ds图片", "user_avatar.jpg")
        if os.path.exists(_persist_av) and (not os.path.exists(_bundled_av) or
                os.path.getmtime(_persist_av) > os.path.getmtime(_bundled_av)):
            import shutil as _sh
            _sh.copy2(_persist_av, _bundled_av)
    except Exception:
        pass

def _settings_file():
    # exe 模式写 data\settings.json（与 Qt 版共用）；源码模式维持原路径
    return (os.path.join(DATA_DIR, "settings.json") if FROZEN
            else os.path.join(base, "ds图片", "settings.json"))

def _avatar_file():
    return (os.path.join(DATA_DIR, "user_avatar.jpg") if FROZEN
            else os.path.join(base, "ds图片", "user_avatar.jpg"))

# ===== 崩溃日志：pythonw 没有控制台，把 traceback 落盘，方便排查闪退 =====
try:
    import faulthandler
    _crash_log = open(os.path.join(cache_dir, "_crash.log"), "a", buffering=1, encoding="utf-8")
    sys.stderr = _crash_log
    sys.stdout = _crash_log
    faulthandler.enable(_crash_log)
except Exception:
    pass


# 接口调用日志改成「内存攒一批再落盘」：原来每调用一次就 open/append/close，
# 前端十来个定时器轮询时，这块小 IO 一直在抢磁盘。现在攒 2 秒或 200 行才写一次，
# 崩溃排查的用途不变（异常时由 atexit 兜底 flush）。
_TRACE_BUF = []
_TRACE_LAST = [0.0]
_TRACE_PATH = os.path.join(cache_dir, "_api_trace.log")


def _trace_flush():
    if not _TRACE_BUF:
        return
    try:
        try:
            if os.path.getsize(_TRACE_PATH) > 2 * 1024 * 1024:
                with open(_TRACE_PATH, "w", encoding="utf-8"):
                    pass
        except Exception:
            pass
        with open(_TRACE_PATH, "a", encoding="utf-8") as f:
            f.write("".join(_TRACE_BUF))
        _TRACE_BUF.clear()
    except Exception:
        pass


def _api_trace(name):
    """记录每次 JS→Python 接口调用，用于定位闪退前最后执行的接口。"""
    try:
        _TRACE_BUF.append("%s %s\n" % (time.strftime("%H:%M:%S"), name))
        now = time.time()
        if len(_TRACE_BUF) >= 200 or (now - _TRACE_LAST[0]) > 2:
            _TRACE_LAST[0] = now
            _trace_flush()
    except Exception:
        pass


try:
    import atexit
    atexit.register(_trace_flush)
except Exception:
    pass


def _log_api_err(fn, e):
    try:
        sys.stderr.write("[api error] %s: %r\n" % (getattr(fn, "__name__", "?"), e))
        sys.stderr.flush()
    except Exception:
        pass


# ===== .NET 异常兜底 =====
# 现象：关闭窗口时弹出「Microsoft .NET Framework 应用程序中发生了未经处理的异常」，内容是
#       Python.Runtime.PythonException: 1，堆栈落在 System.Windows.Forms.Form.OnFormClosed。
# 原因：pywebview(WinForms) 的 FormClosed 处理器 on_close 里只要有一步抛 Python 异常，
#       异常就会冒到 WinForms 消息循环 → .NET 弹阻塞式对话框；而且因为它抛在 on_close 里，
#       后面的 Application.Exit() 不会执行，窗口关了进程却还赖着（pythonw 无窗口，用户看不到）。
# 处理：① 在 UI 线程把未处理异常模式改成 CatchException，异常只写日志、不弹框；
#       ② 给 on_close 包一层，出错也强制 Application.Exit()，杜绝僵尸进程。
def _net_log(msg):
    try:
        with open(os.path.join(cache_dir, "_crash.log"), "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass


def _install_net_guards():
    try:
        if not sys.platform.startswith("win"):
            return False
        from webview.platforms import winforms as _wf
    except Exception:
        return False

    def _on_thread_exception(sender, e):
        _net_log("[.NET ThreadException] %s" % (e.Exception,))
        try:
            _net_log(e.Exception.ToString())
        except Exception:
            pass

    _orig_init = _wf.BrowserView.BrowserForm.__init__

    def _guarded_init(self, *a, **k):
        # SetUnhandledExceptionMode 是「按线程」生效的，必须在 UI 线程、窗口句柄创建之前调用，
        # 在主线程里调是没用的（试过，弹框照旧）。
        try:
            _app = _wf.WinForms.Application
            _app.SetUnhandledExceptionMode(_wf.WinForms.UnhandledExceptionMode.CatchException)
            _app.ThreadException += _on_thread_exception
        except Exception as _e:
            _net_log("[net guard] 安装失败: %r" % (_e,))
        _orig_init(self, *a, **k)

    _orig_close = _wf.BrowserView.BrowserForm.on_close

    def _guarded_close(self, *a, **k):
        try:
            _orig_close(self, *a, **k)
        except Exception as _e:
            _net_log("[on_close 异常，强制退出] %r" % (_e,))
            try:
                _wf.WinForms.Application.Exit()
            except Exception:
                pass

    try:
        _wf.BrowserView.BrowserForm.__init__ = _guarded_init
        _wf.BrowserView.BrowserForm.on_close = _guarded_close
    except Exception as _e:
        _net_log("[net guard] 打补丁失败: %r" % (_e,))
        return False
    return True


def _safe_api(fn):
    """给暴露给 JS 的接口加保护，同时保留原函数的参数签名。
    注意：pywebview 用 inspect.getfullargspec(func).args 生成 JS 端接口参数列表，
    所以包装函数必须保留同名参数，不能写成 (*args, **kwargs)，否则 JS 调用会丢参数、
    所有接口失效（踩过这个坑）。"""
    import inspect
    # 被 functools.wraps 包过的接口（memory_add/delete/update 都套了 _mem_locked 串行化）
    # 自身签名是 (*a, **k)，照它生成的 JS 接口会是零参数，一调用就
    # "_w() takes 0 positional arguments but 4 were given"。要顺着 __wrapped__ 找到原函数。
    src = fn
    for _ in range(4):
        nxt = getattr(src, "__wrapped__", None)
        if nxt is None or nxt is src:
            break
        src = nxt
    try:
        spec = inspect.getfullargspec(src)
        args = list(spec.args)
        defaults = list(spec.defaults or ())
    except Exception:
        args, defaults = [], []
    if not args:
        def _w():
            _api_trace(getattr(fn, "__name__", "?"))
            try:
                return fn()
            except BaseException as e:
                _log_api_err(fn, e)
                return None
        _w.__name__ = getattr(fn, "__name__", "api")
        return _w
    ns = {"_fn": fn, "_api_trace": _api_trace, "_log_api_err": _log_api_err}
    # 默认值必须一起搬过来：JS 少传参数时（比如只传前两个），包装函数得用原默认值，
    # 否则会变成 "missing 1 required positional argument"（踩过这个坑）。
    ndef = len(defaults)
    params = []
    for i, a in enumerate(args):
        if ndef and i >= len(args) - ndef:
            key = "_d%d" % i
            ns[key] = defaults[i - (len(args) - ndef)]
            params.append("%s=%s" % (a, key))
        else:
            params.append(a)
    body = (
        "def _w(" + ", ".join(params) + "):\n"
        "    _api_trace(%r)\n"
        "    try:\n"
        "        return _fn(" + ", ".join(args) + ")\n"
        "    except BaseException as _e:\n"
        "        _log_api_err(_fn, _e)\n"
        "        return None\n"
    ) % getattr(fn, "__name__", "?")
    exec(body, ns)
    w = ns["_w"]
    w.__name__ = getattr(fn, "__name__", "api")
    return w


def _latest_snapshot():
    import glob
    d = os.path.dirname(chats_file)
    cands = glob.glob(os.path.join(d, "chats.snap_*.json"))
    cands.sort(reverse=True)
    return cands[0] if cands else None

def load_chats():
    # 主文件能读就直接用（哪怕是空列表，那是用户故意删空的）
    try:
        with open(chats_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        pass
    # 主文件损坏/缺失：先从 .bak 恢复
    try:
        bak = chats_file + ".bak"
        if os.path.exists(bak):
            with open(bak, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
    except Exception:
        pass
    # .bak 也不行时，从最近的每日快照恢复（防止清理误删历史）
    try:
        sp = _latest_snapshot()
        if sp:
            with open(sp, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
    except Exception:
        pass
    return []

def save_chats(chats):
    """合并式保存（豆包式）：按 id upsert，磁盘上已有的对话即使本次内存里没带过来也绝不抹掉。
    真正的删除走 delete_chat_disk(id)，避免一次陈旧/空的内存状态把整个历史覆盖。"""
    try:
        if not isinstance(chats, list):
            return
        os.makedirs(os.path.dirname(chats_file), exist_ok=True)

        # 读现有磁盘记录
        existing = {}
        order = []
        try:
            if os.path.exists(chats_file):
                with open(chats_file, "r", encoding="utf-8") as f:
                    old = json.load(f)
                if isinstance(old, list):
                    for c in old:
                        cid = str(c.get("id"))
                        existing[cid] = c
                        order.append(cid)
        except Exception:
            old = []

        # 用本次数据 upsert（本次带过来的优先）
        for c in chats:
            cid = str(c.get("id"))
            existing[cid] = c
            if cid not in order:
                order.insert(0, cid)

        merged = [existing[cid] for cid in order if cid in existing]

        # 再次兜底：合并后如果一条对话都没有，绝不写空
        if len(merged) == 0:
            return

        # 备份后原子写
        try:
            if os.path.exists(chats_file):
                import shutil
                shutil.copy2(chats_file, chats_file + ".bak")
        except Exception:
            pass
        tmp = chats_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=2)
        os.replace(tmp, chats_file)
        # 每日快照
        try:
            import glob, time as _t
            d = os.path.dirname(chats_file)
            snap = os.path.join(d, "chats.snap_%s.json" % _t.strftime("%Y%m%d"))
            with open(snap, "w", encoding="utf-8") as f:
                json.dump(merged, f, ensure_ascii=False, indent=2)
            snaps = sorted(glob.glob(os.path.join(d, "chats.snap_*.json")))
            for old in snaps[:-10]:
                try:
                    os.remove(old)
                except Exception:
                    pass
        except Exception:
            pass
    except Exception:
        pass

projects_file = os.path.join(os.path.dirname(chats_file), "projects.json")

def load_projects():
    """项目（豆包式对话分组）：与 chats.json 分开存，避免污染会话数据结构。"""
    try:
        with open(projects_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []

def save_projects(projects):
    """整表覆盖写，字段做白名单清洗；写临时文件再替换，避免半截文件。"""
    try:
        if not isinstance(projects, list):
            return "bad"
        os.makedirs(os.path.dirname(projects_file), exist_ok=True)
        rows = []
        for p in projects:
            if not isinstance(p, dict):
                continue
            pid = str(p.get("id") or "").strip()
            if not pid:
                continue
            rows.append({
                "id": pid,
                "title": str(p.get("title") or "新项目")[:80],
                "note": str(p.get("note") or "")[:500],
                "ts": p.get("ts") or 0,
                # 项目知识：资料库里的相对路径清单（第 144 块）
                "knowledge": [str(x)[:400] for x in (p.get("knowledge") or [])
                              if isinstance(x, str) and x.strip()][:100],
            })
        tmp = projects_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=2)
        os.replace(tmp, projects_file)
        return "ok"
    except Exception as e:
        return str(e)

def delete_chat_disk(chat_id):
    """真正从磁盘删除某条对话（前端删除时调用，配合合并式 save）。"""
    try:
        cid = str(chat_id)
        if not os.path.exists(chats_file):
            return "ok"
        with open(chats_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            return "ok"
        data = [c for c in data if str(c.get("id")) != cid]
        tmp = chats_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, chats_file)
        return "ok"
    except Exception as e:
        return str(e)

def read_file(path):
    try:
        ext = os.path.splitext(path)[1].lower()
        if ext == ".pdf":
            try:
                from pypdf import PdfReader
                reader = PdfReader(path)
                text = "\n".join([p.extract_text() or "" for p in reader.pages[:20]])
                return {"name": os.path.basename(path), "text": text[:8000]}
            except ImportError:
                return {"name": os.path.basename(path), "text": "[需要安装pypdf]"}
        elif ext in (".txt", ".md", ".py", ".csv", ".json", ".log", ".xml", ".html", ".js", ".css", ".java", ".c", ".cpp", ".h", ".sql", ".yaml", ".yml"):
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
            return {"name": os.path.basename(path), "text": text[:8000]}
        else:
            return {"name": os.path.basename(path), "text": "[不支持 " + ext + "]"}
    except Exception as e:
        return {"name": os.path.basename(path), "text": "[读取失败: " + str(e) + "]"}

def read_image(path):
    """把图片读成 base64 给模型"看"（Ollama 的 images 字段要的就是这个）。

    以前附件一律走 read_file() 当文字读，图片会变成"[不支持 .png]"，
    等于模型根本没看见图。这里单独做一个图片通道。
    顺手压一下：原图动辄 4K，直接塞进去既费 token 又慢。
    """
    try:
        ext = os.path.splitext(path)[1].lower()
        if ext not in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"):
            return {"ok": False, "error": "不是图片: " + ext}
        data = open(path, "rb").read()
        try:
            import io
            from PIL import Image
            im = Image.open(io.BytesIO(data))
            # GIF 动图取第一帧；超过 1280 长的缩一下（1024~1280 对识别够用）
            im.seek(0)
            im = im.convert("RGB")
            if max(im.size) > 1280:
                im.thumbnail((1280, 1280), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=85)
            data = buf.getvalue()
        except Exception:
            pass                      # 没有 PIL 或解不开就原样发
        if len(data) > 8 * 1024 * 1024:
            return {"ok": False, "error": "图片太大（压缩后仍超过 8MB）"}
        import base64
        return {"ok": True, "b64": base64.b64encode(data).decode("ascii"),
                "name": os.path.basename(path), "bytes": len(data)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


_DEL_PAT = re.compile(r"\b(?:os\.remove|os\.unlink|os\.rmdir|shutil\.rmtree)\s*\(|\.unlink\s*\(|\.rmdir\s*\(")


def run_python(code):
    # 删除阈值（主对话侧）：这里的 Python 沙盒没有回收站能力，一旦真删就不可恢复。
    # 工作模式那边有 dfy-delete-guard 兜底（临时区直接删、其余进回收站），所以把
    # 删除类需求指到那边；主对话自己不做硬删。
    if _DEL_PAT.search(str(code or "")):
        return (
            "[已拦截] 这段代码里有不可恢复的删除（os.remove / os.unlink / os.rmdir / shutil.rmtree）。"
            "主对话不做硬删：要删文件请改用 dsh_task 交给工作模式（那里删除走回收站、可恢复），"
            "或者把路径告诉我，我先确认清楚再动。"
        )
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, timeout=30, encoding="utf-8", errors="ignore"
        )
        out = proc.stdout.strip()
        err = proc.stderr.strip()
        result = ""
        if out: result += out + "\n"
        if err: result += "[错误]\n" + err
        return result if result else "[执行完成，无输出]"
    except subprocess.TimeoutExpired:
        return "[超时: 执行超过30秒]"
    except Exception as e:
        return "[执行失败: " + str(e) + "]"

_ENGINE_TIMEOUT = {"duckduckgo": 4, "bing": 10, "baidu": 10}
_ENGINE_DOWN = {}          # engine -> 直到何时（ts）不再尝试
_ENGINE_DOWN_SEC = 600     # 连续失败后冷却 10 分钟，避免每次都白等


def _engine_reachable(host, port=443, timeout=3.0):
    """TCP 探测（备用）。注意：Windows 下对不可达主机 connect 会跨多个 A 记录重试，
    单个 timeout 参数并不严格生效（实测设 3 秒实际要 6 秒），所以只作兜底。"""
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        s.close()
        return True
    except Exception:
        return False


def _proxy_enabled():
    """读注册表判断系统代理是否开启（0 延迟，比 TCP 探测可靠得多）。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as k:
            on, _ = winreg.QueryValueEx(k, "ProxyEnable")
            srv, _ = winreg.QueryValueEx(k, "ProxyServer")
        return bool(on) and bool(srv)
    except Exception:
        return False


# 本机服务（Ollama）一律直连、不走系统代理：用户级 http_proxy=127.0.0.1:7897，
# Clash 没开时 urllib 会把 localhost:11434 的请求也塞进代理，全部变成 502/拒绝连接
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def _dfy_search_hits(query, n=6):
    """新检索链路：多引擎并发 + 相关性打分 + 垃圾过滤 + 补正文。

    返回和 web_search() 一样的 list[dict]，下游（自动联网注入）不用改。
    为什么值得换掉下面的顺序试引擎：顺序试是「谁先给出 3 条且沾边就用谁」，
    沾边用三分之一命中就算过，中文垂类上很松——查「国产 CAD 二次开发 招聘」
    时必应给的「国产剧集在线观看」也能过这一关。新链路按命中率打分、
    娱乐站直接踢掉，再给前两条补正文。
    任何异常都返回空列表，让 web_search 退回老逻辑。
    """
    try:
        import dfy_search as _ds
    except Exception:
        return []
    try:
        hits = _ds.search(query, n=n, timeout=9)
        if not hits:
            return []
        _ds.enrich(hits, top=2, max_chars=400, timeout=8)
    except Exception:
        return []
    out = []
    for h in hits:
        out.append({
            "title": h.get("title") or "",
            "body": h.get("content") or h.get("snippet") or "",
            "url": h.get("url") or "",
            "score": h.get("score"),
        })
    return out


def web_search(query, engine="duckduckgo", _v2=True):
    if _v2 and os.environ.get("DFY_SEARCH_V2", "1") != "0":
        _hits = _dfy_search_hits(query)
        if _hits:
            return _hits
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept-Language": "zh-CN,zh;q=0.9"
    }
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    proxy_ok = None  # None=还没试过；False=系统代理不通，别再加一次 4 秒空等

    def _fetch(url, use_proxy=False, timeout=10):
        nonlocal proxy_ok
        req = urllib.request.Request(url, headers=headers)
        if use_proxy and proxy_ok is not False:
            # 系统代理没开时走代理会挂到超时；给个短超时快速失败，再退回直连
            try:
                with urllib.request.urlopen(req, timeout=4) as r:
                    proxy_ok = True
                    return r.read().decode("utf-8", errors="ignore")
            except Exception:
                proxy_ok = False
        with direct_opener.open(req, timeout=timeout) as r:
            return r.read().decode("utf-8", errors="ignore")

    def _clean(t):
        return re.sub(r"<[^>]+>", "", t or "").strip()

    def parse_engine(name, query):
        q = urllib.parse.quote(query)
        to = _ENGINE_TIMEOUT.get(name, 10)
        try:
            if name == "browser":
                # 真 Edge 浏览器兜底：裸请求拿不到结果（必应降级成首字词条 / 百度验证页）时的最后一条路。
                # 实测必应 10 条全相关，单次 5~8 秒，所以排在 360 之后。
                try:
                    import dfy_browser_search as _bs
                except Exception:
                    return []
                res = _bs.browser_search(query, engine="bing", limit=8)
                if len(res) < 3:
                    res = res + _bs.browser_search(query, engine="baidu", limit=8)
                return res
            if name == "so360":
                # 2026-11-24 加：360 搜索。必应网页版会吞掉查询只回「上」字词条，
                # 百度甩安全验证页，DDG 没代理必超时 —— 这台机器上只有 360 稳定给相关结果。
                html = _fetch("https://www.so.com/s?q=" + q, timeout=to)
                out = []
                for chunk in html.split('<li class="res-list"')[1:11]:
                    md = re.search(r'data-mdurl="([^"]+)"', chunk)
                    t = re.search(r'<h3[^>]*>\s*<a[^>]*>(.*?)</a>', chunk, re.S)
                    d = re.search(r'class="res-desc"[^>]*>(.*?)</p>', chunk, re.S)
                    if not (md and t):
                        continue
                    title = _clean(t.group(1)).replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'")
                    body = _clean(d.group(1)).replace("&amp;", "&") if d else ""
                    if not title:
                        continue
                    out.append({"title": title, "body": body[:300], "url": md.group(1).replace("&amp;", "&")})
                return out[:8]
            if name == "bingrss":
                # 2026-11-24 加：必应 RSS 出口。网页版对脚本请求返空壳、百度甩安全验证、
                # DDG 没代理必超时，只有这个口稳定给 10 条干净结果。
                xml = _fetch("https://www.bing.com/search?format=rss&q=" + q, timeout=to)
                out = []
                for m in re.finditer(r"<item>(.*?)</item>", xml, re.S):
                    blob = m.group(1)
                    t = re.search(r"<title>(.*?)</title>", blob, re.S)
                    l = re.search(r"<link>(.*?)</link>", blob, re.S)
                    d = re.search(r"<description>(.*?)</description>", blob, re.S)
                    if not (t and l):
                        continue
                    title = _clean(re.sub(r"<![CDATA\[|\]\]>", "", t.group(1))).replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
                    link = l.group(1).strip().replace("&amp;", "&")
                    body = _clean(re.sub(r"<![CDATA\[|\]\]>", "", d.group(1))) if d else ""
                    if not title or not link.startswith("http"):
                        continue
                    out.append({"title": title, "body": body[:300], "url": link})
                return out[:8]
            if name == "bing":
                html = _fetch("https://www.bing.com/search?q=" + q + "&setlang=zh-CN", timeout=to)
                blocks = re.findall(r"<h2[^>]*>\s*<a[^>]+href=\"([^\"]+)\"[^>]*>(.*?)</a>(.*?)(?=<h2|</li>)", html, re.S)
                out = []
                for href, title, rest in blocks[:6]:
                    title = _clean(title)
                    sm = re.search(r"<p[^>]*>(.*?)</p>", rest, re.S)
                    snip = _clean(sm.group(1)) if sm else ""
                    if title and "captcha" not in title.lower(): out.append({"title": title, "body": snip, "url": href})
                return out
            elif name == "baidu":
                html = _fetch("https://www.baidu.com/s?wd=" + q, timeout=to)
                if "百度安全验证" in html or len(html) < 5000: return []
                blocks = re.findall(r"<h3[^>]*>\s*<a[^>]+href=\"([^\"]+)\"[^>]*>(.*?)</a>(.*?)(?=<h3|</body>)", html, re.S)
                out = []
                for href, title, rest in blocks[:6]:
                    title = _clean(title)
                    sm = re.search(r'<span[^>]*class="[^"]*content-right[^"]*"[^>]*>(.*?)</span>', rest, re.S) or re.search(r'<span[^>]*>(.*?)</span>', rest, re.S)
                    snip = _clean(sm.group(1)) if sm else ""
                    if title: out.append({"title": title, "body": snip, "url": href})
                return out
            elif name == "duckduckgo":
                # 国内直连 DDG 要卡十几秒握手才失败。系统代理没开就直接跳过（0 延迟），
                # 只有代理开着时才值得真的去请求。用户装了别的代理工具但没开系统代理时，
                # 仍可用下拉框选 DuckDuckGo 强制尝试（engine==duckduckgo 且是首选）。
                if not _proxy_enabled() and engine != "duckduckgo":
                    return []
                if not _proxy_enabled() and not _engine_reachable("html.duckduckgo.com", 443, 2.0):
                    return []
                html = _fetch("https://html.duckduckgo.com/html/?q=" + q, use_proxy=True, timeout=to)
                blocks = re.findall(r'<a[^>]+class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>.*?<a[^>]+class="result__snippet"[^>]*>(.*?)</a>', html, re.S)
                return [{"title": _clean(t), "body": _clean(b), "url": h} for h, t, b in blocks[:6]]
        except Exception:
            return []
        return []

    # 顺序：用户选的引擎优先，失败/结果太少自动回退到其他引擎
    # 相关性守卫：有的引擎（必应网页版）会「吞查询」——问"上田丽奈 原神 配音"却回"上"字词条。
    # 条数够但一个关键词都不沾，就算失败，别把垃圾喂给模型。
    def _relevant(qq, rs):
        toks = [t for t in re.split(r"[ ,，、/]+", qq or "") if len(t) >= 2]
        if not toks:
            return True
        hit = 0
        for r in rs:
            txt = (r.get("title", "") + r.get("body", "")).lower()
            if any(t.lower() in txt for t in toks):
                hit += 1
        return hit >= max(1, len(rs) // 3)

    order = ["so360", engine, "bingrss", "duckduckgo", "bing", "baidu"]
    tried = []; seen = set(); now = time.time()
    for eng in order:
        if eng in seen: continue
        seen.add(eng)
        if _ENGINE_DOWN.get(eng, 0) > now:
            continue  # 该引擎刚失败过，冷却中，直接跳过
        res = parse_engine(eng, query)
        if len(res) >= 3 and _relevant(query, res):
            _ENGINE_DOWN.pop(eng, None)
            return res
        tried.append(eng)
    # 全部失败时返回最后一次的非空结果（同样要过相关性守卫）
    for eng in reversed(tried):
        res = parse_engine(eng, query)
        if res and _relevant(query, res): return res
    # 整轮都没拿到结果：给失败过的引擎打上冷却
    for eng in tried:
        if eng in ("duckduckgo", "bing", "bingrss", "so360"):
            _ENGINE_DOWN[eng] = time.time() + _ENGINE_DOWN_SEC
    return []


# ---- 联网检索：自动判断（对齐桌宠 providers.py 的 _research）+ 手动开关 ----
# 预判专用模型：必须是**非推理模型**。deepseek-r1 做同样的判断要 10~20s（思考过程
# 跑完才出结论），qwen2.5vl:7b 只要 0.3~0.6s，体感差距太大。
PLANNER_MODEL = "qwen3:4b"

_SEARCH_PLANNER = (
    "你是分类器。判断用户这句话属于哪类，只输出一个标签，不要解释：\n"
    "闲聊 — 打招呼、问候、聊天、情感、撒娇、讲笑话、讲故事、问你是谁\n"
    "创作 — 写作、翻译、改写、起名、写代码、解释概念\n"
    "实时 — 需要最新/外部信息才能答准：新闻、天气、行情股价、汇率、比分赛程、"
    "价格、版本更新、政策法规、某产品某人某事的现状\n"
    "格式：只输出 闲聊 或 创作 或 实时"
)
_TAG_RE = re.compile(r"闲聊|创作|实时")


def _pick_planner_model(default_model):
    """预判模型选择：优先用 Ollama 里【已加载】的模型，彻底避免换模型的 10~30 秒
    显存重载（4060 8G 装不下 r1-8b + qwen-vl-7b 两个模型）。没有任何已加载模型时
    用主对话模型本身（思考关掉做分类，首次加载后主对话直接复用，同样不引入第二模型）。
    PLANNER_MODEL 只在极端兜底时才会被用到。"""
    try:
        req = urllib.request.Request(api_base.url("/api/ps"))
        with _LOCAL_OPENER.open(req, timeout=3) as r:
            models = json.loads(r.read().decode("utf-8")).get("models", [])
        if models:
            name = str(models[0].get("name") or "").strip()
            if name:
                return name
    except Exception:
        pass
    return default_model


def _classify_need_search(query, recent="", model=None):
    """让快模型做三分类，返回 '闲聊'/'创作'/'实时'/''（失败或超时）。

    模型和地址由 dfy_models 的 classify 场景决定（默认本地 qwen4-quality、
    关掉思考链，200ms 量级）。以前写死 qwen3:4b，本机根本没有这个模型，
    每次都超时后静默返回空——自动联网预判等于一直没生效。
    """
    msgs = [{"role": "system", "content": _SEARCH_PLANNER}]
    if recent and recent != query:
        msgs.append({"role": "user", "content": "（上文用户说过）" + recent})
    msgs.append({"role": "user", "content": query})
    try:
        import dfy_models as _dm
        raw = _dm.chat("classify", msgs)
    except Exception:
        raw = ""
    m = _TAG_RE.search(raw or "")
    return m.group(0) if m else ""


_STOPWORDS = re.compile(r"^(那么|那个|所以|然后|请问|麻烦|帮我|能不能|可不可以|我想知道|告诉我|一下|查一下|搜一下)"
                        r"|(吗|呢|吧|啊|呀|的话|怎么样|是多少|是多少了|多少)$")


def _make_query(text):
    """从用户原话提炼搜索词：去掉客套和疑问尾巴，超长时截断。规则方案，零延迟。"""
    q = re.sub(r"<[^>]+>", " ", text or "")
    q = _STOPWORDS.sub("", q).strip(" ，。？！,.?!、；;：:")
    q = _STOPWORDS.sub("", q).strip(" ，。？！,.?!、；;：:")  # 第二遍：剥掉「帮我查一下」里剥完「帮我」后才露头的「查一下」
    q = re.sub(r"\s+", " ", q).strip()
    return (q or text or "")[:60]

_REALTIME_HINT = re.compile(
    r"搜一下|查一下|查查|帮我查|搜索|联网|新闻|最新|今天|今日|昨天|明天|现在|实时|行情|股价|汇率|天气|气温|比分|赛程|谁赢了"
    r"|多少钱|价格|报价|发布|出了|更新|版本|政策|规定|截止|目前|最近|今年|20\d\d|"
    r"谁是|现任|票房|销量|排名|榜单|热搜")

# 明显是闲聊/写作/代码/情感陪伴的特征，命中时优先跳过（「今天」这类词太容易误伤，
# 比如「你好呀今天心情怎么样」会被 _REALTIME_HINT 误判成实时问题）
_CHITCHAT_HINT = re.compile(
    r"^(你好|您好|嗨|在吗|早安|晚安|早|晚上好|早上好)|心情|陪我|抱抱|亲亲|撒娇|想你|喜欢你"
    r"|讲个笑话|讲个故事|唱|安慰|难过|开心|无聊|吐槽|你是谁|你叫什么|你几岁|爱你"
    r"|写个|写一|帮我写|写首|写段|翻译|解释一下|怎么理解|如何理解|代码|函数|报错|算法|排序")


def _ollama_chat_once(messages, model, timeout=30, num_predict=32, think=None):
    """向 Ollama 发一次非流式请求，返回正文（失败抛异常）。

    思考型模型会显式开思考链，让推理走 thinking 通道，content 只留真正要说的话，
    这样 JSON / 命令这类结构化输出才不会被推理污染。

    num_ctx 必须和主对话一致（走 llm_params），否则 Ollama 会为这一个请求
    把整个模型重载一遍，实测每次白花约 4 秒。
    """
    # 思考型模型（qwen3/R1 等）：一律显式开思考链，让它在自己的通道里想。
    # 传 think=false 反而会把推理写进正文（实测 362 字），结构化输出（JSON）直接解析失败——
    # 心情判断插件之前就是这样一直报"解析失败"的。
    if _thinks(model):
        think = True
        # 思考和正文共用 num_predict：预算太小，思考吃完就只剩空正文（实测 200 时正文 0 字）。
        # 给思考额外留 1000 的额度，正文才有地方写。
        num_predict = min(max(int(num_predict or 0), 400) + 1000, 2200)
    payload = llm_params.payload(model, messages, stream=False,
                                 num_predict=num_predict, temperature=0,
                                 think=think)
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(api_base.url("/api/chat"), data=data,
                                 headers={"Content-Type": "application/json"})
    with _LOCAL_OPENER.open(req, timeout=timeout) as r:
        out = json.loads(r.read().decode("utf-8"))
    msg = out.get("message") or {}
    content = (msg.get("content") or "").strip()
    thinking = (msg.get("thinking") or "").strip()
    # 正文优先。以前是"正文 + 思考"直接拼起来，思考一多就把 JSON/命令冲烂了；
    # 只有正文为空（有的模型把话全写进思考）时才拿思考兜底。
    return content or thinking


def _thinks(model):
    """这个模型有没有思考链。查不到就当没有（不传 think，免得 400）。"""
    try:
        return bool(model_caps(model).get("thinking"))
    except Exception:
        return False


def _clean_search_query(raw, fallback):
    """把模型的预判结果清洗成关键词；判定不需要搜索时返回 ''。"""
    t = re.sub(r"<think>[\s\S]*?</think>", "", raw or "").strip()
    t = t.strip().strip('"').strip("'").strip("「」『』").strip()
    first = (t.splitlines() or [""])[0].strip()
    if not first: return ""
    if "无需搜索" in first or "不需要搜索" in first: return ""
    first = re.sub(r"^(搜索关键词|关键词|关键词是|搜索)[：:]\s*", "", first)
    first = first.strip().strip('"').strip("「」")
    if not first or len(first) > 40: return fallback
    return first


def repo_search(query, engine="duckduckgo", model="qwen3:4b", history=None, force=False,
                auto=True):
    """联网检索总入口。返回 {ok, status, query, results, injected, detail}。

    流程对齐桌宠：先用模型判断要不要搜 → 真去搜 → 按实际结果报状态。
    force=True（手动开关打开）：跳过判断，直接用用户原话搜。
    """
    query = (query or "").strip()
    out = {"ok": False, "status": "off", "query": "", "results": [], "injected": "", "detail": "", "tag": ""}
    if not (force or auto):
        out["status"] = "off"; out["detail"] = "联网已关闭"
        return out

    if force:
        q = query[:60] or query
        out["status"] = "forced"
        out["tag"] = "实时"          # 用户手动开联网，按"要事实"处理
    else:
        # 一级：关键词规则初筛（0 成本）。命中就必搜，rules_hit=True。
        recent = ""
        try:
            for m in reversed(history or []):
                if isinstance(m, dict) and m.get("role") == "user" and m.get("content"):
                    recent = str(m["content"])[:200]; break
        except Exception:
            recent = ""
        rules_hit = bool(_REALTIME_HINT.search(query) or _REALTIME_HINT.search(recent))
        # 明显的闲聊特征优先判为不搜，避免「今天心情怎么样」这类被关键词误伤
        chit = bool(_CHITCHAT_HINT.search(query))
        if chit:
            rules_hit = False

        # 二级：快模型三分类（优先复用已加载模型 + 关思考，约 0.3~2s）。
        # 为什么用三分类而不是「让它写搜索词」：后者输出空间大、7B 模型摇摆严重
        # （同一个「杭州明天天气」换个提示词就从出关键词变成「无需搜索」）。
        # 分类标签只有 3 种取值，稳定性高得多。
        tag = ""
        try:
            tag = _classify_need_search(query, recent, model)
        except Exception as e:
            out["detail"] = "判断跳过：" + str(e)[:60]

        want = (tag == "实时") or (rules_hit and tag != "闲聊" and tag != "创作")
        if chit and tag != "实时":
            want = False
        # 分类结果给前端用：实时/知识类把采样收严，创作类放开，闲聊保持人格温度。
        # 三类之外（空串）前端不调整，维持默认。
        out["tag"] = tag or ("创作" if chit else "")
        if not want:
            out["status"] = "skipped"
            out["detail"] = "无需联网，直接回答" + ("（%s）" % tag if tag else "")
            return out
        q = _make_query(query)
        out["status"] = "auto"

    out["query"] = q
    try:
        res = web_search(q, engine)
    except Exception as e:
        out["status"] = "error"; out["detail"] = "搜索出错：" + str(e)[:120]
        return out
    if not res:
        out["status"] = "error"
        out["detail"] = "搜索「%s」没有取到结果（可能是网络或代理问题）" % q
        return out
    out["ok"] = True
    out["results"] = res
    lines = ["以下是刚刚联网搜索到的资料（关键词：%s），请优先采用其中的最新信息；"
             "资料与你已有知识冲突时以资料为准；资料不足时如实说明。" % q]
    for i, r in enumerate(res, 1):
        lines.append("[%d] %s\n%s\n%s" % (i, r.get("title", ""), r.get("body", ""), r.get("url", "")))
    out["injected"] = "\n\n".join(lines)
    out["detail"] = "找到 %d 条结果" % len(res)
    return out

kb_dir = os.path.join(os.environ.get("DFY_DATA_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"), "library")


def kb_search(query):
    """知识库检索 = 资料库检索（同一份数据，避免两套目录各说各话）。"""
    try:
        import dfy_library as L
        r = L.search(query, top=3)
        if not r.get("ok"):
            return ""
        hits = r.get("hits") or []
        if not hits:
            return ""
        out = ["以下是资料库中相关资料片段："]
        for h in hits:
            path = os.path.join(L.ROOT, h["rel"].replace("/", os.sep))
            text = L._read_text(path)
            seg = text[h.get("offset", 0):h.get("offset", 0) + 500]
            out.append("--- %s ---\n%s" % (h["rel"], seg.strip()))
        return "\n\n".join(out)
    except Exception as e:
        return "[资料库检索失败] %s" % e

def open_kb():
    try:
        os.makedirs(kb_dir, exist_ok=True)
        os.startfile(kb_dir)
        return "ok"
    except Exception as e:
        return str(e)


# ---------- 资料库（对齐豆包「资料库」：清单 + 检索 + 预览 + 打开）----------
def _lib(mod_fn, *args, **kw):
    try:
        import dfy_library as L
        return getattr(L, mod_fn)(*args, **kw)
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def lib_info():
    return _lib("info")


def lib_list(sub="", limit=1200):
    return _lib("listing", sub, limit)


def lib_search(q, top=8):
    return _lib("search", q, top)


def lib_read(rel, chars=6000):
    return _lib("read", rel, chars)


def lib_open(rel=""):
    return _lib("open_path", rel)


def lib_add(path):
    return _lib("add_from", path)


def _purge_old_shots(max_age=24 * 3600):
    """删掉过期的截图文件（cache 与 %TEMP% 两处）。

    以前 screenshot_*.png / dfy_tool_shot_*.png 只增不减，一天问几次截图
    两个月就能攒出几千张。删不掉就跳过，不许因为清理失败影响截图本身。
    """
    cutoff = time.time() - max_age
    dirs = [(cache_dir, "screenshot_")]
    tp = os.environ.get("TEMP")
    if tp:
        dirs.append((tp, "dfy_tool_shot_"))
    for d, pre in dirs:
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.name.startswith(pre) and e.name.endswith(".png") \
                                and e.stat().st_mtime < cutoff:
                            os.remove(e.path)
                    except Exception:
                        pass
        except Exception:
            pass


def take_screenshot():
    """Take a screenshot and save to cache, return path."""
    try:
        from PIL import ImageGrab
        _purge_old_shots()
        img = ImageGrab.grab()
        path = os.path.join(cache_dir, "screenshot_" + str(int(time.time())) + ".png")
        img.save(path, "PNG")
        return path
    except Exception as e:
        return "[截图失败: " + str(e) + "]"


_VL_PROMPT = ("这是一张电脑屏幕截图。用中文客观描述：1) 当前是什么程序、什么窗口；"
              "2) 界面上有哪些关键文字、按钮、列表项（重要的照抄原文）；"
              "3) 有没有报错、弹窗、异常提示。只描述看得到的，不要推测。")


def _vl_describe(img_b64, prompt=None, timeout=25):
    """让视觉模型把截图讲成文字——主模型看不到图时，这就是它的眼睛。

    key 复用 search_config.json 里那套百炼配置，不另外要账号。
    失败返回空串，调用方退化成「只有路径」。
    """
    prompt = prompt or ("这是一张电脑屏幕截图。用中文简洁描述三件事："
                        "1) 当前是什么程序、什么窗口；"
                        "2) 界面上关键的文字、按钮、报错（重要的照抄原文）；"
                        "3) 有没有异常弹窗。"
                        "总共不超过 300 字，只写看得到的，不要推测、不要罗列所有图标。")
    # 先问场景路由（dfy_models.vision）：默认本地 Basalt，换模型只改 models.json
    try:
        import dfy_models as _dm
        _v = _dm.chat("vision", [{"role": "user", "content": prompt}], images=[img_b64])
        if _v:
            return _v
    except Exception:
        pass
    try:
        cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "search_config.json")
        cfg = {}
        if os.path.exists(cfg_path):
            with open(cfg_path, encoding="utf-8") as f:
                cfg = json.load(f) or {}
        rc = cfg.get("rewrite") or {}
        base = str(rc.get("base_url") or "https://dashscope.aliyuncs.com/compatible-mode/v1").rstrip("/")
        key = str(rc.get("key") or "")
        model = str((cfg.get("vision") or {}).get("model") or "qwen3-vl-plus")
        # search_config 没写 key 就用用户端那份（DFY_DATA_DIR/api_config.json），
        # 用户只填一次，改写、向量、截图转述都认它。
        try:
            import dfy_apicfg as _ac
            if not key:
                key = _ac.key()
                if not (cfg.get("vision") or {}).get("model"):
                    model = str(_ac.get().get("vision_model") or model)
                if not rc.get("base_url") and _ac.get("api_key"):
                    base = _ac.base_url()
        except Exception:
            pass
        if not key:
            return ""
        body = {"model": model, "stream": False, "temperature": 0.1,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url",
                     "image_url": {"url": "data:image/jpeg;base64," + img_b64}}]}]}
        req = urllib.request.Request(
            base + "/chat/completions",
            json.dumps(body).encode("utf-8"),
            {"Content-Type": "application/json", "Authorization": "Bearer " + key})
        d = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8"))
        ch = d.get("choices") or [{}]
        msg = ch[0].get("message") or {}
        return str(msg.get("content") or "").strip()
    except Exception:
        return ""


def shot_for_model():
    """给 agent 用的截图：存盘 + 压缩，再决定「塞图」还是「转述成字」。

    为什么要有转述这条路：本地主模型（qwen4 文本档）没有 vision 能力，
    images 字段发过去会被忽略，模型还是那句「我只看得到路径」。
    所以先问 /api/show 有没有 vision：有就塞原图，没有就让云端视觉模型
    看一遍、把画面讲成文字塞进工具结果。DFY_SHOT_MODE=image|text 可强制。
    """
    p = take_screenshot()
    if not isinstance(p, str) or p.startswith("["):
        return p
    try:
        import io
        from PIL import Image
        im = Image.open(p).convert("RGB")
        im.thumbnail((1100, 1100))                # 全屏 1080p 压完约 70KB，字还看得清
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=80)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as e:
        return "截图已保存：%s（转图失败，只能给路径：%s）" % (p, e)

    mode = (os.environ.get("DFY_SHOT_MODE") or "auto").strip().lower()
    vision = False
    if mode != "text":
        try:
            vision = bool((model_caps(load_setting("model") or "") or {}).get("vision"))
        except Exception:
            vision = False
    if mode == "image":
        vision = True

    if vision:
        return {"text": "截图已保存：%s（图已附在后面，直接看这张图）" % p,
                "image": b64}

    desc = _vl_describe(b64)
    if desc:
        return ("截图已保存：%s\n"
                "【当前屏幕内容——由视觉模型转述，主模型看不到原图，以这段为准】\n%s"
                % (p, desc))
    return "截图已保存：%s（主模型没有看图能力，视觉转述也没成功，只能给路径）" % p

# ============ WorkBuddy：接管电脑 ============
def screen_size():
    try:
        w = ctypes.windll.user32.GetSystemMetrics(0)
        h = ctypes.windll.user32.GetSystemMetrics(1)
        return {"w": w, "h": h}
    except Exception:
        return {"w": 1920, "h": 1080}

def mouse_click(x, y, button="left"):
    try:
        u = ctypes.windll.user32
        u.SetCursorPos(int(x), int(y))
        time.sleep(0.15)
        down, up = (0x0002, 0x0004) if button == "left" else (0x0008, 0x0010)
        u.mouse_event(down, 0, 0, 0, 0); time.sleep(0.05)
        u.mouse_event(up, 0, 0, 0, 0)
        return "ok"
    except Exception as e:
        return str(e)

def type_text(text):
    try:
        CF_UNICODETEXT = 13
        data = text.encode("utf-16-le")
        u = ctypes.windll.user32
        u.OpenClipboard(0); u.EmptyClipboard()
        h = ctypes.windll.kernel32.GlobalAlloc(0x0042, len(data) + 2)
        lp = ctypes.windll.kernel32.GlobalLock(h)
        ctypes.cdll.msvcrt.memcpy(lp, data, len(data))
        ctypes.windll.kernel32.GlobalUnlock(h)
        u.SetClipboardData(CF_UNICODETEXT, h)
        u.CloseClipboard()
        time.sleep(0.1)
        u.keybd_event(0x11, 0, 0, 0); u.keybd_event(0x56, 0, 0, 0)
        u.keybd_event(0x56, 0, 2, 0); u.keybd_event(0x11, 0, 2, 0)
        return "ok"
    except Exception as e:
        return str(e)

def press_key(keys):
    try:
        vk = {"enter":0x0D,"esc":0x1B,"tab":0x09,"backspace":0x08,"space":0x20,
              "ctrl":0x11,"alt":0x12,"shift":0x10,"up":0x26,"down":0x28,
              "left":0x25,"right":0x27,"a":0x41,"c":0x43,"v":0x56,"s":0x53}
        u = ctypes.windll.user32
        parts = keys.lower().split("+")
        for p in parts:
            u.keybd_event(vk[p], 0, 0, 0); time.sleep(0.05)
        for p in reversed(parts):
            u.keybd_event(vk[p], 0, 2, 0); time.sleep(0.03)
        return "ok"
    except Exception as e:
        return str(e)

# ============ 工作模式：可中断停止 + 可靠性 ============
_WB_CANCEL = threading.Event()

# 危险动作关键词：命中时强制标记，让前端二次确认（防止误点删除/支付/卸载等）
_DANGER_WORDS = ("删除", "卸载", "格式化", "清空", "支付", "转账", "关机", "重启",
                 "注销", "永久", "移除", "回收站", "覆盖", "确认删除", "关闭程序")


class _TaskCancelled(Exception):
    pass


def wb_reset():
    _WB_CANCEL.clear()
    return "ok"


def wb_cancel():
    _WB_CANCEL.set()
    return "ok"


def wb_cancelled():
    return _WB_CANCEL.is_set()


def _danger_hit(task, action, window_title, reason):
    blob = " ".join(str(x) for x in (task, action, window_title, reason))
    return any(w in blob for w in _DANGER_WORDS)


def _parse_action(content):
    content = re.sub(r"<think>[\s\S]*?</think>", "", content or "").strip()
    m = re.search(r"\{[\s\S]*\}", content)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def _wb_chat_stream(sys_p, user_msg, img_b64, json_mode, deadline):
    """流式调用视觉模型，逐段检查取消标志与单步超时；返回拼接文本。"""
    body = llm_params.payload(
        "qwen3-vl:2b",
        [{"role": "system", "content": sys_p},
         {"role": "user", "content": user_msg, "images": [img_b64]}],
        stream=True, num_predict=1000, temperature=0.1)
    body["think"] = True
    if json_mode:
        body["format"] = "json"
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(api_base.url("/api/chat"), data=data,
                                 headers={"Content-Type": "application/json"})
    parts = []
    with _LOCAL_OPENER.open(req, timeout=30) as r:
        for raw in r:
            if _WB_CANCEL.is_set():
                try:
                    r.close()
                except Exception:
                    pass
                raise _TaskCancelled()
            if time.time() > deadline:
                try:
                    r.close()
                except Exception:
                    pass
                return "".join(parts)
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                j = json.loads(line)
            except Exception:
                continue
            c = (j.get("message") or {}).get("content") or ""
            if c:
                parts.append(c)
            if j.get("done"):
                break
    return "".join(parts)


def agent_decide(task, history="", step=0):
    """截图 -> 视觉模型看屏幕 -> 输出下一步动作 JSON。
    可中断（wb_cancel）、JSON 强约束、解析失败重试、环境注入、危险动作标记。"""
    try:
        if _WB_CANCEL.is_set():
            return {"action": "done", "reason": "已停止", "_cancelled": True}
        shot = take_screenshot()
        if not shot or shot.startswith("["):
            return {"action": "done", "reason": "截图失败"}
        # 压缩截图：缩到宽 1024、转 JPEG，避免 400/超时
        try:
            from PIL import Image
            im = Image.open(shot).convert("RGB")
            if im.width > 1024:
                h2 = int(im.height * 1024 / im.width)
                im = im.resize((1024, h2))
            small = os.path.join(cache_dir, "wb_small.jpg")
            im.save(small, "JPEG", quality=70)
            with open(small, "rb") as f:
                img_b64 = base64.b64encode(f.read()).decode()
        except Exception:
            with open(shot, "rb") as f:
                img_b64 = base64.b64encode(f.read()).decode()
        sw = screen_size()
        win_title = _active_window() or ""
        env_ctx = (
            "【真实环境，唯一权威依据】当前时间：%s；当前激活窗口：%s；屏幕分辨率：%dx%d。"
            "禁止从聊天记录推算时间。" % (get_time(), win_title, sw["w"], sw["h"])
        )
        sys_p = (
            "你是一个能操控这台 Windows 电脑的智能助手（工作模式）。"
            "我会给你当前屏幕截图和用户任务。你只输出一个 JSON，不要任何解释文字。"
            '格式：{"reason":"一句话说明","action":"click|type|key|done",'
            '"x":0到1之间的数,"y":0到1之间的数,"text":"要输入的文字","key":"要按的键"}\n'
            "规则：click 时给归一化坐标 x/y（左上角0,0 右下角1,1）；type 时 text 为要输入的内容；"
            "key 时 key 如 enter/ctrl+s/alt+tab；任务完成或无法继续时 action=done。"
            "谨慎操作，不要点删除/确认删除/支付/卸载这类危险按钮。\n" + env_ctx
        )
        user_msg = "用户任务：" + task + "\n历史步骤：" + (history or "无") + "\n第%d步。现在截图如上，下一步做什么？只输出JSON。" % step

        try:
            deadline = time.time() + 120
            content = _wb_chat_stream(sys_p, user_msg, img_b64, True, deadline)
            action = _parse_action(content)
            if action is None and not _WB_CANCEL.is_set():
                # 解析失败重试一次：去掉 JSON 约束，避免个别模型被约束后行为异常
                deadline = time.time() + 90
                content = _wb_chat_stream(sys_p, user_msg, img_b64, False, deadline)
                action = _parse_action(content)
        except _TaskCancelled:
            return {"action": "done", "reason": "已停止", "_cancelled": True}

        if action is None:
            action = {"action": "done", "reason": "模型未输出有效动作"}
        action["_screenshot"] = shot
        action["_dangerous"] = bool(_danger_hit(task, action.get("action"),
                                                win_title, action.get("reason")))
        return action
    except Exception as e:
        return {"action": "done", "reason": "决策出错：" + str(e)}

def read_clipboard():
    """读取剪贴板文本。直接用 Win32 API，不启动 powershell 子进程
    （Python 3.14 + pythonnet 下后台线程启动子进程会触发原生崩溃）。"""
    try:
        u = ctypes.windll.user32
        k = ctypes.windll.kernel32
        u.GetClipboardData.restype = ctypes.c_void_p
        k.GlobalLock.restype = ctypes.c_void_p
        CF_UNICODETEXT = 13
        if not u.OpenClipboard(None):
            return ""
        try:
            h = u.GetClipboardData(CF_UNICODETEXT)
            if not h:
                return ""
            p = k.GlobalLock(ctypes.c_void_p(h))
            if not p:
                return ""
            try:
                return ctypes.wstring_at(p)
            finally:
                k.GlobalUnlock(ctypes.c_void_p(h))
        finally:
            u.CloseClipboard()
    except Exception as e:
        return "[剪贴板读取失败: " + str(e) + "]"

def write_clipboard(text):
    """写入剪贴板文本（Win32 API，不启动子进程）。"""
    try:
        u = ctypes.windll.user32
        k = ctypes.windll.kernel32
        k.GlobalAlloc.restype = ctypes.c_void_p
        k.GlobalLock.restype = ctypes.c_void_p
        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        buf = ctypes.create_unicode_buffer(str(text))
        size = ctypes.sizeof(buf)
        if not u.OpenClipboard(None):
            return False
        try:
            u.EmptyClipboard()
            h = k.GlobalAlloc(GMEM_MOVEABLE, size)
            if not h:
                return False
            p = k.GlobalLock(ctypes.c_void_p(h))
            if not p:
                return False
            ctypes.memmove(p, ctypes.cast(buf, ctypes.c_void_p), size)
            k.GlobalUnlock(ctypes.c_void_p(h))
            u.SetClipboardData(CF_UNICODETEXT, ctypes.c_void_p(h))
        finally:
            u.CloseClipboard()
        return True
    except Exception:
        return False


def extract_url(url):
    """Fetch a URL and extract main text content."""
    try:
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        if not url.startswith("http"):
            url = "https://" + url
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as r:
            html = r.read().decode("utf-8", errors="ignore")
        # Remove scripts, styles, tags
        html = re.sub(r'<script[^>]*>[\s\S]*?</script>', '', html, flags=re.I)
        html = re.sub(r'<style[^>]*>[\s\S]*?</style>', '', html, flags=re.I)
        html = re.sub(r'<nav[^>]*>[\s\S]*?</nav>', '', html, flags=re.I)
        html = re.sub(r'<footer[^>]*>[\s\S]*?</footer>', '', html, flags=re.I)
        html = re.sub(r'<header[^>]*>[\s\S]*?</header>', '', html, flags=re.I)
        text = re.sub(r'<[^>]+>', ' ', html)
        text = re.sub(r'\s+', ' ', text).strip()
        title = re.search(r'<title[^>]*>(.*?)</title>', html, re.S | re.I)
        title = title.group(1).strip() if title else url
        return {"title": title, "text": text[:6000]}
    except Exception as e:
        return {"title": "抓取失败", "text": str(e)}

def _voice_profile(persona=None):
    """解析当前该用的音色档案；档案模块异常或无档案时返回 None（退回旧 voice_engine）。"""
    try:
        import dfy_voice_profiles as vp
        return vp.resolve(persona)
    except Exception:
        return None


def _legacy_engine():
    try:
        return (load_setting("voice_engine") or "edge").strip().lower()
    except Exception:
        return "edge"


def tts_speak(text, persona=None):
    """朗读一句话。音色优先按「当前/人设绑定档案」，没有再退回旧 voice_engine：
    - sovits：GPT-SoVITS 原声（本机 api 进程，首句约 20 秒、之后 2~3 秒）
    - kurena：自训 Kiriziki Kurena 2.0（RVC 变声，常驻进程，首句约 20 秒、之后 2~3 秒）
    - edge  ：微软在线音色（免费、不用显卡）
    本地引擎出任何问题都自动退回 edge —— 念不出来比念得不像更难受。"""
    prof = _voice_profile(persona)
    engine = prof["engine"] if prof else _legacy_engine()
    edge_voice = prof["edge"]["voice"] if prof else "zh-CN-XiaoxiaoNeural"
    if engine == "sovits":
        try:
            import dfy_sovits
            r = dfy_sovits.say(text, profile=prof)
            if r and not r.startswith("["):
                return r
            _voice_log("sovits 失败，退回 edge：" + str(r))
        except Exception as e:
            _voice_log("sovits 异常，退回 edge：" + str(e))
    elif engine == "kurena":
        try:
            import dfy_voice
            params = dict(prof["kurena"]) if prof else {}
            r = dfy_voice.say(text, **params)
            if r and not r.startswith("["):
                return r
            _voice_log("kurena 失败，退回 edge：" + str(r))
        except Exception as e:
            _voice_log("kurena 异常，退回 edge：" + str(e))
    try:
        import edge_tts
        out_path = os.path.join(cache_dir, "tts_" + str(int(time.time())) + ".mp3")
        async def _gen():
            communicate = edge_tts.Communicate(text[:500], edge_voice)
            await communicate.save(out_path)
        import asyncio
        asyncio.run(_gen())
        return out_path
    except ImportError:
        return "[需要安装edge-tts: pip install edge-tts]"
    except Exception as e:
        return "[语音失败: " + str(e) + "]"


def _voice_log(msg):
    try:
        with open(os.path.join(cache_dir, "_voice.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def voice_status(persona=None):
    """给设置面板看的：档案/引擎能不能用、现在在不在显存里。"""
    try:
        prof = _voice_profile(persona)
        engine = prof["engine"] if prof else _legacy_engine()
        if engine == "sovits":
            import dfy_sovits
            st = dfy_sovits.status(profile=prof)
            st["available"] = dfy_sovits.available(profile=prof)
            st["engine"] = engine
            st["profile"] = (prof or {}).get("name", "")
            return st
        if engine == "kurena":
            import dfy_voice
            st = dfy_voice.status()
            st["available"] = dfy_voice.available()
            st["engine"] = engine
            st["profile"] = (prof or {}).get("name", "")
            return st
        return {"engine": "edge", "available": True, "ready": True,
                "voice": (prof["edge"]["voice"] if prof and prof.get("edge") else "zh-CN-XiaoxiaoNeural"),
                "profile": (prof or {}).get("name", "")}
    except Exception as e:
        return {"available": False, "ready": False, "error": str(e), "engine": "edge"}


def voice_stop():
    """立刻把本地引擎从显存里请出去（打游戏前想腾显卡就点这个）。两档本地引擎都清掉。"""
    s1 = s2 = {"ok": False, "stopped": False}
    try:
        import dfy_sovits
        s1 = dfy_sovits.stop()
    except Exception:
        pass
    try:
        import dfy_voice
        s2 = dfy_voice.stop()
    except Exception:
        pass
    return {"ok": bool(s1.get("ok") or s2.get("ok")),
            "stopped": bool(s1.get("stopped") or s2.get("stopped"))}


def voice_warm(persona=None):
    """预热：把模型先载进显存，之后第一句就是 2~3 秒（约 20 秒一次）。"""
    try:
        prof = _voice_profile(persona)
        engine = prof["engine"] if prof else _legacy_engine()
        if engine == "sovits":
            import dfy_sovits
            return {"ok": bool(dfy_sovits.warm(profile=prof))}
        import dfy_voice
        return {"ok": bool(dfy_voice.warm())}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------- 音色档案 CRUD
def voice_profile_list():
    import dfy_voice_profiles as vp
    profs = vp.list_profiles()
    return {"active": vp.active_id(), "personas": vp.PERSONAS,
            "engines": vp.ENGINES,
            "profiles": [dict(p, summary=vp.summary(p)) for p in profs]}


def voice_profile_save(profile):
    import dfy_voice_profiles as vp
    return vp.save(profile or {})


def voice_profile_delete(pid):
    import dfy_voice_profiles as vp
    return vp.delete(pid)


def voice_profile_activate(pid):
    import dfy_voice_profiles as vp
    return vp.activate(pid)


def gen_title(first_msg, model=None):
    """给对话起个短标题。模型由 dfy_models 的 title 场景决定。"""
    try:
        import dfy_models as _dm
        title = _dm.chat("title", [{"role": "user", "content": "用不超过8个字数概括这句话的主题，只输出标题：" + first_msg[:100]}])
        title = (title or "").strip().strip('"').strip()
        return title[:20] if title else first_msg[:20]
    except Exception:
        return first_msg[:20]

def open_folder(path=None):
    try:
        if not path:
            path = base
        os.startfile(path)
        return "ok"
    except Exception as e:
        return str(e)


def path_exists(path=None):
    """路径在不在。

    给「对话摘要」的产物列表用：模型回的那些路径是文本里捞出来的，
    不核实就渲染成可点行，点下去 os.startfile 直接抛系统错误。
    """
    try:
        if not path:
            return False
        return bool(os.path.exists(str(path)))
    except Exception:
        return False


def open_external_url(url):
    """前端 pywebview.api.open_external_url 的后端实现。

    之前前端调它、后端没暴露：点链接会静默失败（test_api_wiring 早就红着，
    只是没人当门禁用）。只放行 http/https，避免 file:// 或本地路径被当链接打开。
    """
    try:
        u = str(url or "").strip()
        low = u.lower()
        if not (low.startswith("http://") or low.startswith("https://")):
            return "[error: only http/https]"
        webbrowser.open(u)
        return "ok"
    except Exception as e:
        return str(e)

def save_avatar(b64, filename):
    """Save base64 image to user_avatar.jpg"""
    try:
        import base64
        data = base64.b64decode(b64)
        if len(data) > 5*1024*1024:
            return "[error: file too large]"
        dest = _avatar_file()
        with open(dest, "wb") as f:
            f.write(data)
        if FROZEN:
            # exe 模式：同步写一份到解压目录，让网页端预览立即生效
            try:
                with open(os.path.join(base, "ds图片", "user_avatar.jpg"), "wb") as f2:
                    f2.write(data)
            except Exception:
                pass
        return dest
    except Exception as e:
        return "[error: " + str(e) + "]"


def save_setting(key, value):
    try:
        import json
        sp = _settings_file()
        data = {}
        if os.path.exists(sp):
            # utf-8-sig：文件被记事本/PowerShell 写过就可能带 BOM，用 utf-8 读会直接抛错
            try:
                raw = open(sp, encoding='utf-8-sig').read()
                data = json.JSONDecoder().raw_decode(raw.lstrip())[0]
            except Exception:
                data = {}      # 文件已经坏了就别在坏数据上继续写，整份重建
        data[key] = value
        # 先写同目录临时文件再 os.replace：主程序/网页端/桌宠/QQ 桥接是四个独立进程，
        # 直接往原文件 dump 会被并发写撕成"半截尾部重复"的坏 JSON（已经真实踩到过一次，
        # 结果模型悄悄退回默认、语音开关读成空值显示"语音关"）。
        tmp = sp + ".tmp"
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, sp)
        return "ok"
    except Exception as e:
        return str(e)

def load_setting(key):
    try:
        sp = _settings_file()
        if os.path.exists(sp):
            import json
            # 兼容带 BOM 的文件，否则 json 解析会失败、所有设置读出来都是空
            try:
                data = json.load(open(sp, encoding='utf-8-sig'))
            except Exception:
                # 文件被写坏（并发写撕出重复尾巴）时，取最前面那段完整 JSON，别让所有设置一起变空
                raw = open(sp, encoding='utf-8-sig').read()
                data = json.JSONDecoder().raw_decode(raw.lstrip())[0]
            return data.get(key, "")
        return ""
    except:
        return ""

def sampling_get():
    """四档采样温度（设置页读）。work 给 11437 中转用，其余三个给前端提示词模块用。"""
    try:
        import dfy_sampling_proxy as _sp
        return {"ok": True, "cfg": _sp.load_all(), "path": _sp._cfg_path()}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def sampling_save(cfg):
    """写 sampling.json。改完即时对下一次请求生效（中转每次现读）。"""
    try:
        import dfy_sampling_proxy as _sp
        d = cfg if isinstance(cfg, dict) else {}
        return _sp.save_all(d)
    except Exception as e:
        return {"ok": False, "error": str(e)}


def set_ctx_size(n):
    """前端"上下文用量"面板的拨杆：设置上下文窗口大小。

    同时做两件事：
      1. 写 settings.json（ctx_size）——重启后仍然保留；
      2. 运行时 apply_ctx() 改 llm_params.NUM_CTX——主对话和所有插件立刻统一生效，
         不用重启，也不会因为主对话/插件 num_ctx 不一致让 Ollama 反复重载模型。
    """
    import llm_params as _lp
    val = _lp.apply_ctx(n)
    try:
        save_setting("ctx_size", val)
    except Exception:
        pass
    return {"ok": True, "ctx": val}


def get_ctx_size():
    """读当前生效的上下文窗口大小。"""
    import llm_params as _lp
    return {"ok": True, "ctx": _lp.current_ctx()}


# ============ QQ 桥接（内嵌在主进程，qq_bridge.py）============
# 生命周期跟着主程序，不再起独立进程（独立进程会被工具会话回收）。
_QQ = None                    # qq_bridge.Bridge 实例，window 建好后初始化
_QQ_PUSH = {"fn": None}       # push_event 延迟绑定（定义在后面 2057 行）


def _qq_event(evt, data):
    fn = _QQ_PUSH.get("fn")
    if fn:
        fn(evt, data)


def _qq_init():
    """创建内嵌桥接对象（只建对象，不起服务）。"""
    global _QQ
    if _QQ is not None:
        return _QQ
    try:
        import qq_bridge
        _QQ = qq_bridge.Bridge(load_setting, save_setting, _qq_event,
                               log_fn=(lambda m, lv="INFO": logging.info("QQ | " + str(m))))
    except Exception as e:
        logging.warning("QQ 桥接模块加载失败：%s", e)
    return _QQ


def qq_status():
    """QQ 桥接状态（给主界面 🐧 面板轮询）。"""
    b = _qq_init()
    if not b:
        return {"ok": True, "online": False, "error": "桥接模块不可用",
                "onebot_api": False, "recent": [], "sticker_count": 0}
    st = b.status()
    st["script_exists"] = True
    return st


def qq_start(mode="onebot"):
    """启动内嵌 QQ 桥接服务。"""
    b = _qq_init()
    if not b:
        return {"ok": False, "error": "桥接模块不可用"}
    return b.start()


def qq_stop():
    """停止内嵌 QQ 桥接服务。"""
    b = _qq_init()
    if not b:
        return {"ok": True, "note": "桥接模块不可用"}
    return b.stop()


def qq_send(target, text, kind="private", sticker=""):
    """手动发一条消息/表情包（🐧 面板用）。"""
    b = _qq_init()
    if not b:
        return {"ok": False, "error": "桥接模块不可用"}
    return b.send(target, text, kind, sticker)


def qq_reload():
    """重新加载人格/记忆/表情包（改了设置后用）。"""
    b = _qq_init()
    return b.refresh() if b else {"ok": False, "error": "桥接模块不可用"}


# ---------- QQ 客户端启动（界面一键：关 QQ → 注入 → 等登录 → 起桥接）----------
def _ql_cfg():
    """把设置里的 QQ 路径/端口拼成启动器要的配置。"""
    import qq_launcher
    return qq_launcher.cfg_from(load_setting)


def qq_paths():
    """检查 QQ / NapCat 文件是否齐，顺便回传当前配置。"""
    try:
        import qq_launcher
        c = _ql_cfg()
        r = qq_launcher.check_files(c)
        r["cfg"] = {k: c[k] for k in ("qq_exe", "napcat_dir", "qq_bot", "api_port", "bridge_port")}
        r["qq_running"] = qq_launcher.qq_running()
        return r
    except Exception as e:
        return {"ok": False, "error": str(e), "missing": []}


def qq_launch(force_all=False):
    """一键启动 QQ：后台跑完整条链，界面轮询 qq_launch_state 看进度。

    force_all=True 才关掉机器上所有 QQ（含用户自己的）；默认只重启机器人实例。
    """
    try:
        import qq_launcher

        def _ready():
            b = _qq_init()
            if not b:
                return {"ok": False, "error": "桥接模块不可用"}
            return b.start() if not b.running else {"ok": True, "already": True}

        flag = force_all in (True, 1, "1", "true", "True")
        return qq_launcher.launch(_ql_cfg(), on_ready=_ready, kill_all=bool(flag))
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_launch_state():
    """启动进度 + 端口/登录实时状态（带机器人号校验）。"""
    try:
        import qq_launcher
        want = str(load_setting("qq_bot") or "1834347962")
        return qq_launcher.state(bot_uin=want)
    except Exception as e:
        return {"ok": False, "error": str(e), "running": False}


def qq_login_shot():
    """把**机器人实例**的 QQ 窗口（含二维码）截给界面看。"""
    try:
        import qq_launcher
        return qq_launcher.login_shot()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_scan_view(reveal=False):
    """插件页「扫码登录」用：要不要扫码、二维码长什么样，一次拿全。

    和 qq_launch_state 的区别：这里只读、不改启动流程，可以每 2~3 秒刷一次。
    reveal=True 会把藏在后台/托盘的机器人 QQ 登录窗拽到前台再截（只在进页面时给一次）。
    """
    try:
        import qq_launcher
        want = str(load_setting("qq_bot") or "1834347962")
        st = qq_launcher.state(bot_uin=want) or {}
        view = {
            "ok": True,
            "logged_in": bool(st.get("logged_in")),
            "onebot": bool(st.get("onebot_up")),
            "qq_running": bool(st.get("qq_running")),
            "bot_alive": bool(st.get("bot_alive")),
            "running": bool(st.get("running")),
            "step": st.get("step") or "",
            "qq": st.get("uin") or "",
            "nick": st.get("nick") or "",
            "qr": None,
            "need_start": False,
            "note": "",
        }
        if view["logged_in"]:
            view["note"] = "已登录 %s %s" % (view["nick"], view["qq"])
            return view
        if view["running"]:
            view["note"] = st.get("msg") or "正在拉起机器人 QQ…"
        # NapCat 走控制台扫码：QQ 客户端是无窗口进程组，截图永远截不到码，
        # 真正的二维码落在 <napcat_dir>\cache\qrcode.png，直接读文件最快也最准。
        nq = qq_launcher.napcat_qr()
        if nq.get("ok"):
            view["qr"] = nq.get("data")
            view["qr_src"] = "napcat"
            view["qr_time"] = nq.get("mtime") or ""
            url = qq_launcher.napcat_qr_url()
            if url:
                view["qr_url"] = url
            view["note"] = "二维码由 NapCat 生成（%s 刷新），手机 QQ 扫码即可" % (nq.get("mtime") or "刚刚")
            return view
        if nq.get("stale") or nq.get("error"):
            view["note"] = nq.get("error") or view["note"]
        shot = qq_launcher.login_shot(reveal=bool(reveal))
        if shot.get("ok"):
            view["qr"] = shot.get("data")
            view["note"] = "机器人 QQ 正在等扫码"
        else:
            view["need_start"] = bool(shot.get("no_bot") or shot.get("no_window"))
            view["note"] = shot.get("error") or "机器人 QQ 窗口还没出来"
        return view
    except Exception as e:
        return {"ok": False, "error": str(e), "logged_in": False, "qr": None}


def qq_bring():
    """把机器人 QQ 窗口提到最前面。"""
    try:
        import qq_launcher
        return qq_launcher.activate_window()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_voice_say(text="", target="", kind="private"):
    """把一段文字念成语音条发到 QQ（界面上「试听」用）。"""
    try:
        b = _qq_init()
        if not b:
            return {"ok": False, "error": "桥接模块不可用"}
        if not getattr(b, "running", False):
            return {"ok": False, "error": "QQ 桥接没启动，先「启动 QQ 并登录」"}
        return b.voice_say(text, target, kind)
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_voice_list():
    """可选音色清单（给设置页下拉用）。"""
    try:
        import qqbot as _qb
        return {"ok": True, "voices": _qb.Voice.VOICES}
    except Exception as e:
        return {"ok": False, "error": str(e), "voices": []}


# ---------------- DeepBuddy 执行层 ----------------
# DeepBuddy 是本地的一套 Agent（工具集 + 危险命令确认门 + 后台进程），
# 这里把它接进来：开大肥鱼AI 时一起拉起，QQ 里也能让它真动手。
def qq_buddy_status():
    try:
        import dfy_buddy
        return dfy_buddy.status()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_buddy_launch():
    try:
        import dfy_buddy
        return dfy_buddy.launch()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_buddy_tools():
    try:
        import dfy_buddy
        return {"ok": True, "tools": dfy_buddy.tools()}
    except Exception as e:
        return {"ok": False, "error": str(e), "tools": []}


# ---------------- DSH 插件转接口 ----------------
# 让 DSH 生态的插件（人设/记忆/心情/贴纸…）对本地大肥鱼生效。
# 底层是 dsh_host 那个兼容宿主，这里只做代理，方便前端调用。
def qq_dsh_status():
    try:
        import dfy_dsh
        return dfy_dsh.status()
    except Exception as e:
        return {"ok": False, "online": False, "error": str(e)}


def qq_dsh_start():
    try:
        import dfy_dsh
        return dfy_dsh.start()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_dsh_restart():
    try:
        import dfy_dsh
        return dfy_dsh.restart_host()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_dsh_search(q=""):
    try:
        import dfy_dsh
        return {"ok": True, "items": dfy_dsh.market_search(q)}
    except Exception as e:
        return {"ok": False, "error": str(e), "items": []}


def qq_dsh_install(name=""):
    """装插件：落点与 DSH 一致（profile/node_modules + package.json）。"""
    try:
        import dfy_dsh
        return dfy_dsh.market_install(name)
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_dsh_toggle(name="", enabled=True):
    try:
        name = str(name or "").strip()
        # 市场装的插件现在落在 DSH 工作区（dfyheadless），开关要改那边的 bundles，
        # 不能写进 dsh_host 名单（那套宿主在本机根本没启动）。
        try:
            import dfy_dshwork as _dsw
            rows = (_dsw.plugins().get("rows") or [])
            if any((r.get("name") or "") == name for r in rows):
                if enabled:
                    if name not in _dsw._bundles(_dsw._read_pkg()):
                        _dsw._write_pkg_patch_bundle(name, True)
                    return {"ok": True, "note": "这个插件已在 DSH 工作区启用，跑任务时自动加载"}
                # 关掉只是从挂载列表摘下来，包还留着，开回来即用（不删目录）
                _dsw._write_pkg_patch_bundle(name, False)
                return {"ok": True, "note": "已从 DSH 工作区挂载列表移除（包还在）"}
        except Exception as _e:
            _log_api_err(lambda: None, _e)
        import dfy_dsh
        return dfy_dsh.toggle_plugin(name, bool(enabled))
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_dsh_context():
    try:
        import dfy_dsh
        return {"ok": True, "parts": dfy_dsh.context_parts(force=True),
                "text": dfy_dsh.context_text(True)[:8000]}
    except Exception as e:
        return {"ok": False, "error": str(e), "parts": [], "text": ""}


# ---------------- DSH 插件市场（独立弹窗） ----------------
def qq_market_open():
    try:
        import dfy_market
        return dfy_market.open_window()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_market_status():
    out = {"ok": True, "pid": 0}
    try:
        import dfy_market
        out["pid"] = dfy_market.window_pid()
        out.update(dfy_market.status())
    except Exception as e:
        out["error"] = str(e)
    return out


def qq_market_close():
    try:
        import dfy_market
        return dfy_market.close_window()
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------------- 插件中心内嵌市场（同一份 DSH 官方目录） ----------------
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


def market_detail(key=""):
    try:
        return _market_mod().detail(str(key))
    except Exception as e:
        return {"ok": False, "error": str(e)}


def market_install(spec=""):
    """装进 DSH 的 profile，装完两边都算已安装。"""
    try:
        if not str(spec).strip():
            return {"ok": False, "error": "没给包名"}
        return _market_mod().install(str(spec).strip())
    except Exception as e:
        return {"ok": False, "error": str(e)}


def market_uninstall(name=""):
    try:
        return _market_mod().uninstall(str(name).strip())
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------------- 内置引擎：首次启动下载 ----------------
# 引擎不跟安装包一起走（381.7 MB / 1076.8 MB 解压后），第一次用时才下。
# 状态放进程级字典，前端轮询 engine_status() 拿进度，不阻塞主线程。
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


# ===== 界面事件推送出口（2026-12-13）=====
# 四个通道（engine / plugin / agent / boot）以前各写一份 try-except-pass，
# 谁挂都看不出来：界面不刷新、不流式，日志却干净。现在统一走 dfy_ui_push：
# 执行 + 记账，失败写一次 logs/ui-push.log，绝不抛。内容拼装仍归各通道。
try:
    import dfy_ui_push as _dfy_ui_push
except Exception as _e:
    _dfy_ui_push = None
    print("[push] 推送层不可用：%r" % (_e,))

_PUSH_EXEC = {}


def _push_log_path():
    try:
        if os.environ.get("DFY_LEGACY_PUSH") == "1":
            return None                  # 回退：不留痕迹（老行为）
        return os.path.join(DATA_DIR, "logs", "ui-push.log")
    except Exception:
        return None


def _ui_push(channel, js):
    """所有界面事件都从这里出去。返回 True/False，绝不抛。"""
    ex = _PUSH_EXEC.get(channel)
    if ex is None:
        if _dfy_ui_push:
            ex = _dfy_ui_push.executor(channel, lambda s: window.evaluate_js(s),
                                       _push_log_path())
        else:                            # 模块没加载：只执行，不记账
            def ex(s):
                try:
                    window.evaluate_js(s)
                except Exception:
                    pass
        _PUSH_EXEC[channel] = ex
    return ex(js)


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


# 空间配置键：后端正本是 dfy_qzone.CFG_KEYS，这里只放兜底副本。
# 之前只写了引用没写定义，qq_zone_set_cfg 每次都 NameError 被 except 吞掉 → 保存静默失败。
_QZ_KEYS = ("总开关", "自动发", "试运行", "自动配图", "间隔分钟", "每日上限",
            "查看权限", "安静起", "安静止", "风格")


def _qz_keys():
    try:
        import dfy_qzone
        return tuple(dfy_qzone.CFG_KEYS)
    except Exception:
        return _QZ_KEYS


def qq_zone_status():
    """空间面板状态：登录态、今日计数、下次自动时间、历史。"""
    try:
        import dfy_qzone as qq_zone
        return qq_zone.status()
    except Exception as e:
        return {"ok": False, "error": str(e), "history": []}


def qq_zone_cfg():
    """读空间配置（前端用中文键名）。顺带把权威键清单带回去，前端好自检。"""
    try:
        import dfy_qzone as qq_zone
        return {"ok": True, "cfg": qq_zone._cfg(), "keys": list(qq_zone.CFG_KEYS)}
    except Exception as e:
        return {"ok": False, "error": str(e), "cfg": {}, "keys": []}


def qq_zone_set_cfg(cfg=None):
    """写空间配置。前端传的是中文键名字典。"""
    try:
        cfg = cfg or {}
        keys = _qz_keys()
        saved, skipped = [], []
        for k, v in cfg.items():
            if k not in keys:
                skipped.append(str(k))
                continue
            if isinstance(v, bool):
                v = "1" if v else "0"
            if save_setting("qzone_" + k, v) == "ok":
                saved.append(str(k))
            else:
                skipped.append(str(k))
        # 配置改了就重启定时器判断（线程里每轮都会重读，无需重启）
        try:
            import dfy_qzone as qq_zone
            qq_zone.start_scheduler()
        except Exception:
            pass
        return {"ok": True, "saved": saved, "skipped": skipped}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_zone_preview(hint=""):
    """让模型写一条说说（不发布）。"""
    try:
        import dfy_qzone as qq_zone
        r = qq_zone.ai_write(hint or "", want_image=True)
        if r.get("ok"):
            return {"ok": True, "text": r.get("text", ""), "image": r.get("image", ""),
                    "image_path": r.get("image_path", "")}
        return r
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_zone_publish(text="", pick_name="", auto_img=False):
    """发一条说说。pick_name：指定表情名；auto_img：按文案自动挑图。"""
    try:
        import dfy_qzone as qq_zone
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "内容为空"}
        name, path = "", ""
        if pick_name:
            name, path = qq_zone.pick_sticker(pick_name)
            if not path:
                return {"ok": False, "error": "没找到表情「%s」" % pick_name}
        elif auto_img:
            name, path = qq_zone.pick_sticker(text)
        imgs = [path] if path else []
        r = qq_zone.publish(text, ugc_right=qq_zone._cfg()["查看权限"], images=imgs)
        qq_zone.bump_today()
        qq_zone._add_hist({
            "time": time.strftime("%m-%d %H:%M"), "mode": "manual",
            "ok": bool(r.get("ok")), "text": text,
            "images": imgs if r.get("images") else [],
            "err": "" if r.get("ok") else r.get("error", ""),
            "tid": r.get("tid", ""),
        })
        if r.get("ok"):
            out = {"ok": True, "tid": r.get("tid", ""),
                   "sticker": name if r.get("images") else ""}
            if r.get("warn"):
                out["warn"] = r["warn"]
            return out
        return r
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_zone_delete(tid=""):
    """删一条说说。"""
    try:
        import dfy_qzone as qq_zone
        r = qq_zone.delete(tid)
        if r.get("ok"):
            h = [x for x in qq_zone._hist() if str(x.get("tid")) != str(tid)]
            try:
                json.dump(h, open(qq_zone.HIST_PATH, "w", encoding="utf-8"),
                          ensure_ascii=False)
            except Exception:
                pass
        return r
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_fix_report():
    """自检并修复 NapCat 的上报配置（带 BOM 会导致整份配置读不到）。"""
    try:
        import qq_launcher

        def _g(k):
            try:
                return load_setting(k)
            except Exception:
                return None

        r = qq_launcher.ensure_report(qq_launcher.cfg_from(_g))
        if r.get("ok"):
            r["hint"] = ("已修正：%s。需要重启 QQ 才会生效，点「重启 QQ 并登录」。" % r.get("action")
                         if r.get("changed") else "上报配置本来就是对的，不用改。")
        return r
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_kill(mode="bot"):
    """关 QQ：mode='bot' 只关机器人实例；mode='all' 全关（需用户在界面确认）。"""
    try:
        import qq_launcher
        if str(mode) == "all":
            return qq_launcher.stop_all()
        return qq_launcher.stop_bot()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_cfg_save(payload):
    """保存 QQ 相关配置（QQ 号 / QQ.exe / NapCat 目录 / 端口）。"""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            payload = {}
    ok_keys = ("qq_bot", "qq_exe", "qq_napcat_dir", "qq_api_port")
    saved = {}
    try:
        for k, v in (payload or {}).items():
            if k in ok_keys:
                save_setting(k, str(v))
                saved[k] = str(v)
        return {"ok": True, "saved": saved}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_set_autostart(on):
    """写/删 QQ 自启标记文件，供 start.ps1 在下次启动大肥鱼时拉起 QQ 客户端。"""
    flag = r"D:\大肥鱼QQ\auto_start.flag"
    try:
        if on:
            with open(flag, "w", encoding="utf-8") as f:
                f.write("1")
        elif os.path.exists(flag):
            os.remove(flag)
        save_setting("qq_autostart", "1" if on else "0")
        return {"ok": True, "on": bool(on)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ============ 跨对话长期记忆（第 145 块：分层 + 作用域 + 相关性） ============
# 老结构只有 {"user","relationship","facts":["一句话",...]}：所有记忆一个池子，
# 每轮把最后 12 条整段灌进提示词。换个话题就漂移——问 Revit 能把「湛江烂尾楼」扯出来，
# 新对话一开口就被上一个任务的细节带偏。
# 现在每条记忆带 kind / scope / ts，注入侧（prompt.ts）按类型取：
#   profile 画像（称呼/职业/所在地）→ 永久、全量
#   pref    长期偏好（风格/习惯/技术栈）→ 全量
#   project 项目记忆（scope=proj:<id>）→ 只在那个项目下给
#   fact    其他长期事实 → 按当前话题相关性取 top 几条
#   topic   时事/热点 → 只保留 7 天，且必须相关才给（聊完就过期）
# facts 字段保留为「text 列表」的只读投影，桌宠同步、摘要面板等老调用点照旧能用。
MEM_KINDS = ("profile", "pref", "project", "fact", "topic")
_MEM_KIND_RULES = (
    ("profile", re.compile(r"称呼|叫他|昵称|名字叫|是.{0,14}(工程师|设计师|程序员|经理|老板|学生|老师|医生)"
                           r"|在广州|在深圳|在上海|在湛江|职业|行业|年龄|岁"
                           r"|毕业|学历|专科|本科|硕士|博士|研究生|工作.{0,3}年")),
    ("pref", re.compile(r"希望|要求|喜欢|不喜欢|讨厌|偏好|不要|别用|别太|风格|语气|习惯|简洁|直接|详细|称呼他"
                        r"|一直|打算|想学|想转|计划")),
    ("topic", re.compile(r"新闻|时事|热点|关税|维权|政策|事件|楼市|股价")),
    ("fact", re.compile(r"正在|在做|项目|关注|学习|研究|开发")),
)

def _mem_kind_of(text):
    s = str(text or "")
    for k, rx in _MEM_KIND_RULES:
        if rx.search(s):
            return k
    return "fact"

_MEM_CHITCHAT = re.compile(r"辛苦|谢谢|晚安|早安|早上好|加油|么么|抱抱|爱你|在吗$")

def _default_memory():
    return {"user": "", "relationship": "", "facts": [], "items": [], "updated": ""}

def _mem_migrate(m):
    """老数据（只有 facts）升级成 items：按内容猜类型，不丢记忆。

    顺手丢掉寒暄空壳（「用户薛先生辛苦啦」这种不是事实，留着每轮都往提示词里塞）。
    """
    items = m.get("items")
    if isinstance(items, list) and items:
        return m
    old = [str(x).strip() for x in (m.get("facts") or []) if str(x).strip()]
    now = int(time.time() * 1000)
    items = []
    for i, t in enumerate(old):
        if _MEM_CHITCHAT.search(t) and not re.search(r"称呼|工程师|职业|偏好|喜欢|要求", t):
            continue
        items.append({"id": "m%d%02d" % (now, i), "text": t[:120], "kind": _mem_kind_of(t),
                      "scope": "global", "tags": [], "ts": now - (len(old) - i) * 86400000,
                      "src": "migrated"})
    m["items"] = items
    m["facts"] = [it["text"] for it in items]
    if not m.get("user"):
        for it in items:
            mm = re.search(r"称呼(?:他|她)?(?:为)?「?([\u4e00-\u9fffA-Za-z0-9_]{1,10})」?", it["text"])
            if mm:
                m["user"] = mm.group(1).strip()
                break
    return m

def load_memory():
    """读取跨对话长期记忆；老格式在内存里升级成 items。"""
    try:
        if os.path.exists(memory_file):
            with open(memory_file, "r", encoding="utf-8-sig") as f:   # 容 BOM，否则记忆会静默读空
                m = json.load(f)
            if isinstance(m, dict):
                m.setdefault("user", "")
                m.setdefault("relationship", "")
                m.setdefault("facts", [])
                had_items = bool(m.get("items"))
                m = _mem_migrate(m)
                # 首次从老格式升级后落盘一次：文件里能直接看到类型，出问题也能手工改
                if not had_items and m.get("items"):
                    try:
                        tmp = memory_file + ".tmp"
                        with open(tmp, "w", encoding="utf-8") as wf:
                            json.dump(m, wf, ensure_ascii=False, indent=2)
                        os.replace(tmp, memory_file)
                    except Exception:
                        pass
                return m
        return _default_memory()
    except Exception:
        return _default_memory()

def _mem_norm_items(items):
    out = []
    for it in (items or []):
        if not isinstance(it, dict):
            continue
        t = str(it.get("text") or "").strip()
        if not t:
            continue
        k = str(it.get("kind") or "")
        if k not in MEM_KINDS:
            k = _mem_kind_of(t)
        out.append({
            "id": str(it.get("id") or ("m%d" % int(time.time() * 1000))),
            "text": t[:120], "kind": k,
            "scope": str(it.get("scope") or "global")[:60],
            "tags": [str(x)[:20] for x in (it.get("tags") or []) if str(x).strip()][:8],
            "ts": int(it.get("ts") or int(time.time() * 1000)),
            "src": str(it.get("src") or "")[:40],
            # pin = 用户特意要求记住的那几条：不受话题相关性淘汰，每轮都带。
            # 必须在这里显式重建，save_memory 会把 items 过一遍本函数，漏字段等于写不进去。
            "pin": bool(it.get("pin")),
        })
    return out[:120]

def save_memory(mem):
    try:
        os.makedirs(os.path.dirname(memory_file), exist_ok=True)
        mem = dict(mem or {})
        mem["items"] = _mem_norm_items(mem.get("items") or [])
        # facts 是投影，不是第二个真源：老调用点（桌宠同步、摘要面板）读它
        mem["facts"] = [it["text"] for it in mem["items"]]
        mem["updated"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        tmp = memory_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(mem, f, ensure_ascii=False, indent=2)
        os.replace(tmp, memory_file)
        try:
            _sync_pet_memory(mem)
        except Exception:
            pass
        return "ok"
    except Exception as e:
        return str(e)

def memory_add(text, kind=None, scope="global", tags=None, pin=True):
    """手动加一条记忆；和已有条目太像就返回已有的。

    pin 默认 True：能走到这个入口的（面板手写、设置页添加）都是用户主动要记的，
    性质上就该每轮都带，不该被"和这句话题不相关"淘汰。
    """
    t = (text or "").strip()
    if not t:
        return {"ok": False, "error": "empty"}
    m = load_memory()
    for it in m["items"]:
        if _mem_sim(t, it["text"]) >= 0.62:
            # 已经存在的条目，用户又主动说了一次，就地升级成"特意记住"
            if pin and not it.get("pin"):
                it["pin"] = True
                save_memory(m)
            return {"ok": True, "dup": True, "item": it}
    k = kind if kind in MEM_KINDS else _mem_kind_of(t)
    it = {"id": "m%d" % int(time.time() * 1000), "text": t[:120], "kind": k,
          "scope": (scope or "global")[:60],
          "tags": [str(x)[:20] for x in (tags or [])][:8],
          "ts": int(time.time() * 1000), "src": "manual", "pin": bool(pin)}
    m["items"].append(it)
    if len(m["items"]) > 60:
        # 淘汰只动 fact/topic：画像、偏好、以及用户特意要求记住的，不能因为聊得多被挤掉
        keep = [x for x in m["items"] if x["kind"] in ("profile", "pref") or x.get("pin")]
        soft = [x for x in m["items"] if x["kind"] not in ("profile", "pref") and not x.get("pin")]
        soft.sort(key=lambda x: x.get("ts") or 0)
        m["items"] = (keep + soft[-40:])[:60]
    save_memory(m)
    return {"ok": True, "item": it}

def memory_delete(mid):
    m = load_memory()
    n = len(m["items"])
    m["items"] = [x for x in m["items"] if str(x.get("id")) != str(mid)]
    if len(m["items"]) == n:
        return {"ok": False, "error": "not_found"}
    save_memory(m)
    return {"ok": True, "left": len(m["items"])}

def memory_update(mid, text=None, kind=None, scope=None, pin=None):
    m = load_memory()
    hit = None
    for x in m["items"]:
        if str(x.get("id")) == str(mid):
            hit = x
            break
    if not hit:
        return {"ok": False, "error": "not_found"}
    if text is not None and str(text).strip():
        hit["text"] = str(text).strip()[:120]
    if pin is not None:
        # 面板上的「标为重要」：打开后不管聊什么都会带上
        hit["pin"] = bool(pin)
    if kind in MEM_KINDS:
        hit["kind"] = kind
        # 类型换了作用域也要跟着换，否则「项目」记忆会永远挂在一个错的项目上
        if kind == "project":
            hit["scope"] = (str(scope) if scope and str(scope).startswith("proj:") else hit.get("scope") or "global")[:60]
        else:
            hit["scope"] = "global"
    elif scope:
        hit["scope"] = str(scope)[:60]
    hit["ts"] = int(time.time() * 1000)
    save_memory(m)
    return {"ok": True, "item": hit}

def _mem_locked(fn):
    """记忆的读-改-写必须串行：面板手动改和后端后台提炼撞一起时会互相覆盖。

    用 functools.wraps 而不是手写 __name__：_safe_api 要靠 __wrapped__ 找到原签名，
    否则暴露给 JS 的接口会变成零参数，面板上的「改类型 / 标为重要」全部调不通。
    """
    @functools.wraps(fn)
    def w(*a, **k):
        with _MEM_LOCK:
            return fn(*a, **k)
    return w

memory_add = _mem_locked(memory_add)
memory_delete = _mem_locked(memory_delete)
memory_update = _mem_locked(memory_update)

_mem_vec_cache = {}          # text -> 向量；同一句话只算一次


def memory_rank(query, top=8):
    """语义排序：用本机 embedding 算每条记忆和当前这句话的余弦相似度。

    返回 {"ok":True,"items":[{id,score,kind,scope,ts}]}；
    模型没起、超时、接口失败一律返回 {"ok":False}，调用方回退字面打分——语义只是加分项，不能成为单点。
    """
    try:
        q = str(query or "").strip()[:300]
        if not q:
            return {"ok": False}
        mem = load_memory()
        cand = [it for it in mem["items"]
                if it.get("kind") in ("fact", "topic", "project") and it.get("text")]
        if not cand:
            return {"ok": True, "items": []}
        import hashlib
        def _k(t):
            return hashlib.sha1(t.encode("utf-8", "ignore")).hexdigest()
        need = []
        for it in cand:
            t = it["text"]
            if _k(t) not in _mem_vec_cache and t not in need:
                need.append(t)
        import dfy_models as _dm
        if need:
            vs = _dm.embed(need, timeout=4)
            if not vs:
                return {"ok": False}
            for t, v in zip(need, vs):
                _mem_vec_cache[_k(t)] = v
        qv = _dm.embed([q], timeout=4)
        if not qv:
            return {"ok": False}
        qv = qv[0]
        qn = sum(a * a for a in qv) ** 0.5
        out = []
        for it in cand:
            v = _mem_vec_cache.get(_k(it["text"]))
            if not v:
                continue
            vn = sum(b * b for b in v) ** 0.5
            sc = (sum(a * b for a, b in zip(qv, v)) / (qn * vn)) if qn and vn else 0.0
            out.append({"id": it["id"], "score": round(float(sc), 4), "kind": it.get("kind"),
                        "scope": it.get("scope") or "global", "ts": it.get("ts") or 0})
        out.sort(key=lambda x: x["score"], reverse=True)
        # 上限放到 60（记忆总容量）：以前只回 10 条，记忆超过 10 条之后，
        # 排名 11 以后的条目在前端永远拿不到向量分，纯语义相关的那几条会被系统性漏掉。
        return {"ok": True, "items": out[:max(1, min(60, int(top or 8)))]}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def memory_search(query, scope=None, top=8):
    """给模型用的记忆检索：把匹配到的记忆**原文**交回去。

    memory_rank 只回 id+分数（前端自己拿本地副本对文本），模型看不到内容。
    这条是「用户问『我之前跟你说过什么 / 工作任务里定过什么』」时走的路：
    默认翻全部（含 DSH 池），也可以只要 scope=dsh 单独翻工作区那摞。
    """
    try:
        q = str(query or "").strip()
        mem = load_memory()
        want = str(scope or "all").strip().lower()
        def _keep(it):
            s = str(it.get("scope") or "global")
            if want in ("", "all"):
                return True
            if want == "dsh":
                return s == "dsh"
            if want == "global":
                return s == "global"
            if want.startswith("proj:"):
                return s == want
            return True
        cand = [it for it in mem["items"] if it.get("text") and _keep(it)]
        if not cand:
            return {"ok": True, "items": [], "total": 0}
        vec = {}
        if q:
            r = memory_rank(q, top=60)
            if r.get("ok"):
                vec = {x["id"]: float(x.get("score") or 0) for x in r["items"]}
        def _score(it):
            if it["id"] in vec:
                return vec[it["id"]]
            # 画像/偏好不参与向量排序（memory_rank 只挑 fact/topic/project），这里用字面兜底
            return _mem_sim(q, it["text"]) if q else 0.0
        ranked = sorted(cand, key=_score, reverse=True)
        if q:
            # 有关键词时，分数为 0 的（完全不相干）不要占名额——除非用户就想看全部
            ranked = [x for x in ranked if _score(x) > 0.02] or ranked
        out = []
        for it in ranked[:max(1, min(20, int(top or 8)))]:
            out.append({"text": it["text"], "kind": it.get("kind") or "fact",
                        "scope": it.get("scope") or "global", "pin": bool(it.get("pin")),
                        "ts": it.get("ts") or 0, "score": round(_score(it), 3)})
        dsh_n = len([x for x in mem["items"] if (x.get("scope") or "") == "dsh"])
        return {"ok": True, "items": out, "total": len(cand), "dsh_total": dsh_n}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _sync_pet_memory(mem):
    """把主窗口长期记忆同步进桌宠人格，让两边是同一个大肥鱼。"""
    pet_cfg = os.path.join(os.environ.get("APPDATA", ""), "dsh-pet-standalone", "config.json")
    if not os.path.exists(pet_cfg):
        return
    with open(pet_cfg, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    facts = (mem or {}).get("facts", []) or []
    base = ("你是大肥鱼，本地AI桌宠，运行在用户自己的电脑上。"
            "请用简短可爱的中文和用户交流，偶尔带点小情绪。不要说自己是AI，就说自己是大肥鱼。")
    if facts:
        block = "\n\n[你和主窗口共用的记忆，这些事你都记得]\n" + "\n".join("- " + s for s in facts[:20])
        base += block + "\n（以上来自主窗口长期记忆，和聊天界面是同一个大肥鱼。）"
    cfg.setdefault("chat", {})["default_system_prompt"] = base
    with open(pet_cfg, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

def remember_fact(text):
    """手动追加一条长期记忆（去重）。走 memory_add，保证进 items 而不是只进 facts 投影。"""
    text = (text or "").strip()
    if not text:
        return "empty"
    r = memory_add(text)
    if not r.get("ok"):
        return "empty"
    return "dup" if r.get("dup") else "ok"


def _olivia_memory_add(text, kind=None, scope="global", tags=None, pin=False):
    """L3 注入包装：olivia 信箱（外部本机进程）经 11439 回环写记忆前的规则过滤。

    判定复用主程序既有记忆正则：一次性指令/脱离语境指代/当场动作/空泛表述/
    技术细节/纯一次性事件不进长期记忆；过滤后的条目再交 memory_add 去重、控容量。
    pin 默认 False——外部来信沉淀的事实不主动打星，避免每轮都占上下文。
    """
    t = (text or "").strip()
    if not t:
        return {"ok": False, "error": "empty"}
    if _MEM_ONESHOT.search(t) or _MEM_DEIXIS.search(t) or _MEM_ACTION.match(t) \
            or _MEM_VAGUE.match(t) or _MEM_CODE.search(t):
        return {"ok": False, "error": "filtered"}
    if _MEM_EVENT.search(t) and not _MEM_PREF.search(t):
        return {"ok": False, "error": "event-filtered"}
    return memory_add(t, kind=kind, scope=scope, tags=tags, pin=bool(pin))


def _olivia_mood_extras(payload):
    """L4 注入包装：把 olivia 信箱回信情绪隔离写进 mood_engine 的 extras.olivia 槽。

    只写 extras 隔离位，不动核心 mood 四维与既有 watcher 状态；外部本机进程经
    11439 /api/mood/extras 回环调用，不直写 mood 状态文件。
    """
    if not isinstance(payload, dict):
        return {"ok": False, "error": "bad payload"}
    try:
        import mood_engine
        ms = mood_engine.load_state()
        ms.setdefault("extras", {})["olivia"] = {
            "mood": str(payload.get("mood") or "平静"),
            "label": str(payload.get("label") or ""),
            "user_text": str(payload.get("user_text") or "")[:120],
            "reply_excerpt": str(payload.get("reply_excerpt") or "")[:120],
            "updated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        mood_engine.save_state(ms)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}

_MEM_JUNK = re.compile(
    r"记忆整理器|提炼出|只输出|输出规则|这段对话|下面的对话|已记录|要求我作为|需要提炼"
    r"|随时(?:问|询问)|表示理解|表示明白|已确认$|明白了$"
    # 句首的"现在"不是废话：「现在主要做中兴西南的液冷机房」是正经事实，
    # 以前连它一起丢，等于把用户当下一句交代给吞了。只留真正属于叙述框架的词。
    r"|^(?:首先|然后|接下来|所以|因此|总之|综上|关键点|注意|分析|我理解|我需要|让我|我认为"
    r"|用户说|我：|大肥鱼：|大肥：|AI：|助手：|对话)"
)
# 一次性的事 vs 长期偏好：命中前者又没命中后者就不入库
_MEM_EVENT = re.compile(r"(加班到|吃了|去了|遇到|感到|被骂|考了|看完|刚才|刚刚|今天|昨天|昨晚|今晚|今早|前天|上周|这次)")
# 技术实现细节不是"关于用户的事"：一次任务里怎么建事务、遍历选择集，属于这次对话的过程，
# 记下来只会让记忆库变成聊天记录备份，下次还照样被当成用户立场注入。
_MEM_CODE = re.compile(r"(Execute方法|IExternalCommand|Transaction|Commit|Rollback|get_Parameter"
                       r"|选择集|命名空间|回调|构造函数|堆栈|表结构|报错信息|字段名|SQL语句)")
_MEM_PREF = re.compile(r"(喜欢|不喜欢|讨厌|习惯|总是|经常|一般|通常|每天|常常|偏好|在意|重视|想学|打算|一直)")
# 脱离语境就没有意义的指代："给中兴做液冷机房的那批图纸"——"那批"指哪批，
# 一个月后连用户自己都对不上；这类条目留着只会让模型下次乱猜。
_MEM_DEIXIS = re.compile(r"(那批|这批|那边|这边|上述|刚才|上次说)")
# 空泛到不构成事实的一句："关注插件兼容性"。有具体对象或够长的照留。
_MEM_VAGUE = re.compile(r"^(?:很|比较)?(?:关注|在意|重视|需要|希望|想要)\S{0,8}$")
# 当场吩咐的动作不是长期事实："先把插件写起来""帮我改一下这个报错"。
# 这类句子抄进记忆库最占名额——每次注入都在提醒模型"用户当前正在做某件事"，实际早做完了。
_MEM_ACTION = re.compile(r"^(?:用户)?(?:现在|先|然后|接着|再|就|快点|直接)?\s*"
                         r"(?:把|帮(?!别人|客户)|试试|看一?下|改成|改一下|写一?个|写起来|跑一下|弄一下|处理一下)")
# 一次性任务指令（M2）：本次产出动作、具体文件/日志路径、命令、测试要求。
# 这类条目即便是模型标成 pref 也不该进全局偏好——它只属于这一次干活，做完就过期。
_MEM_ONESHOT = re.compile(
    r"(\.txt|\.log|\.docx|\.xlsx|STEERED-\d+|指定路径|指定文件|只回答数字|原样贴|贴出我的命令"
    r"|写入.{0,20}(文件|路径)|保存到.{0,12}(文件|路径)|读出.{0,12}最后一行"
    r"|读取.{0,12}最后一行|创建.{0,10}文件|删除.{0,10}文件|修改.{0,10}文件"
    r"|确认.{0,10}(路径|内容)|读回内容|绝对路径)")

# 用户亲口要求"记住这条"的信号。命中的对话里提炼出来的条目会打 pin，
# 之后不受话题相关性淘汰、每轮都带——这是用户自己给的权重，不该被算法磨掉。
_MEM_EXPLICIT = re.compile(r"(记住|记一下|记下来|记着|别忘了|别忘记|帮我记住|以后都要?记|今后都要?记|要记得)")


def _mem_explicit_pin(conv_text, item_text=None):
    """只看用户自己那几行，大肥鱼复述「我记住了」不算。

    给了 item_text 就按条判：只有跟「记住…」那句对得上的条目才算用户亲自点名的。
    以前是整批布尔——用户说一句「顺便记一下」，同一轮提炼出来的别的事情也跟着升成
    pin，每轮全量注入、永远不淘汰，等于凭空多出几条"用户很在意"的假画像。
    """
    hits = []
    for line in str(conv_text or "").split("\n"):
        s = line.strip()
        if (s.startswith("我：") or s.startswith("我:")) and _MEM_EXPLICIT.search(s):
            hits.append(s[2:])
    if not hits:
        return False
    if item_text is None:
        return True
    s = str(item_text or "")
    for h in hits:
        if _mem_contained(s, h) or _mem_contained(h, s) or _mem_sim(s, h) >= 0.34:
            return True
    return False


def _mem_key(s):
    """去掉标点后的字二元组，用来算相似度。"""
    s = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", str(s or ""))
    return set(s[i:i + 2] for i in range(len(s) - 1)) or ({s} if s else set())


def _mem_sim(a, b):
    A, B = _mem_key(a), _mem_key(b)
    if not A or not B:
        return 0.0
    return len(A & B) / float(max(1, min(len(A), len(B))))


def _mem_contained(s, other):
    """s 的二元组基本都出自 other，就算 s 是 other 的一个说法。

    小模型爱把一句话拆成两半分别记：「用户做暖通和管道快六年」「用户想往数字化转」。
    两条短句互相相似度不高（分母不同），但都是同一件事的一部分，
    _mem_sim 挡不住，这条补上。短句被长句吸收，方向是短的往长的靠。
    """
    A, B = _mem_key(s), _mem_key(other)
    if not A or not B:
        return False
    return len(A & B) / float(len(A)) >= 0.7


def _mem_clean(line):
    """把模型吐的一行整理成入库格式；不像事实就返回空串。

    小模型经常不按格式：整段吐思考过程、复述对话、把"必须以用户开头"写成"用户：xxx"。
    以前不过滤就逐行入库，记忆里塞满「首先，用户要求我作为…」，而且这些每轮都会重新注入，
    模型就绕回去反复提前面聊过的事（问"认识豆包吗"也能绕到"你加班到十点"）。
    """
    s = re.sub(r"^[\-\*\u2022]\s*", "", str(line or "")).strip()
    # 只剥"1. "「2、」这种编号，不能把开头的数字一起吃掉——
    # 「2020年毕业，专科」以前会被剥成「年毕业，专科」
    s = re.sub(r"^\d{1,2}\s*[\.、\)）:：]\s*", "", s).strip()
    if not s:
        return ""
    # 模型把"以用户开头"理解成"用户：xxx"，这层壳要剥掉，否则真事实也会被当成对话记录丢掉
    s = re.sub(r"^(?:用户|主人)\s*[：:]\s*", "", s)
    s = re.sub(r"^(?:用户|主人)\s*", "", s)
    # Qwen3-4B 常写「P|我|2020年毕业」三段式，剥完 P| 之后还剩一个「我|」，
    # 不过这一层就会入库成「用户|2020年毕业，专科」——竖线跟着记忆跑一辈子
    s = re.sub(r"^(?:我|用户|主人|大肥鱼AI|大肥鱼|助手|AI)\s*[|｜]\s*", "", s)
    s = s.strip(" 　。．.,，")
    # Qwen3-4B 习惯用第一人称转述用户（「我是一个做 Revit 的…」「我在搞插件」），
    # 以前直接把「我」开头的整句丢掉，等于白提炼；这里换成「用户」再走后续过滤。
    if re.match(r"^我(?!们)", s):
        s = "用户" + s[1:]
    if not (4 <= len(s) <= 60):
        return ""
    if _MEM_JUNK.search(s):
        return ""
    if s.count("：") + s.count(":") >= 1:      # 还剩冒号，多半是对话记录/AI自我叙述
        return ""
    if re.match(r"^(?:你|大肥鱼|大肥)", s):
        return ""
    if _MEM_EVENT.search(s) and not _MEM_PREF.search(s):
        return ""                               # "加班到十点，感到疲惫"这类一次性事件
    if _MEM_CODE.search(s) and not re.match(r"^(?:用户)?(?:是|在做|正在|希望|要求|喜欢|从事)", s):
        return ""                               # 具体到代码步骤的，是这次任务的过程，不是关于用户的事
    if _MEM_ACTION.search(s) and not _MEM_PREF.search(s):
        return ""                               # "先把插件写起来"这类当场吩咐的动作，做完就过期
    if _MEM_DEIXIS.search(s) and not _MEM_PREF.search(s):
        return ""                               # 靠"那批/这个"才有意义的句子，离开原话就废
    if _MEM_VAGUE.match(s):
        return ""                               # "关注插件兼容性"这种空泛到不构成事实的
    if not re.match(r"^[\u4e00-\u9fffA-Za-z\d]", s):   # 「2020年毕业」这类以数字开头的也是事实，别一刀切
        return ""
    if s.startswith(("用户", "主人")):
        return s[:60]
    return ("用户" + s)[:60]


def _mem_grounded(s, conv):
    """提炼出来的一条，必须在原对话里找得到依据。

    小模型最爱干的事是"补全"——对话里只有「做 Revit 插件」，它能写出「用户是建筑行业工程师，在北京」。
    这种记忆一旦入库，每轮都会当真事实注入，比不记更糟。这里用字二元组覆盖率兜底：
    至少两个二元组命中、且覆盖率过 0.3，才算有依据。
    """
    core = re.sub(r"^用户", "", str(s or ""))
    A = _mem_key(core)
    if not A:
        return False
    B = _mem_key(conv)
    hit = len(A & B)
    return hit >= 2 and hit / float(len(A)) >= 0.3


_MEM_LOCK = threading.RLock()


def _mem_pick_kind(model_kind, s):
    """模型给的 P/F/T 只是参考，不能照单全收。

    4B 小模型实测：报价细节（「抗震支架按 120 元一套算」）会被标成 F，
    而 F 是"偏好"——每轮全量注入、还占 12 条画像/偏好名额。一条任务细节因此
    变成永久人设，正是记忆漂移的来源。这里以规则为准收敛：
    时事优先；pref 只有规则也判成偏好才保留；profile 同理，其余落到规则判的类型。
    """
    kr = _mem_kind_of(s)
    if kr == "topic":
        return "topic"
    if model_kind in ("profile", "pref"):
        return model_kind if kr == model_kind else kr
    return kr


def _mem_from_assistant(s, conv_text):
    """这条是不是其实是大肥鱼自己说的话？

    小模型会把助手的回答包装成「F|我|钢结构按吨位分档 38-52 元/吨」，
    剥掉「我|」就成了"用户的事实"。grounded 只查字面在不在对话里，
    查不出是谁说的，于是助手给的报价、建议会被当成用户立场长期记住。
    判据：与助手那几行的相似度 ≥0.6，且明显高于与用户那几行。
    """
    user_lines, asst_lines = [], []
    for line in str(conv_text or "").split("\n"):
        t = line.strip()
        if t.startswith(("我：", "我:", "我|", "我｜")):
            user_lines.append(t)
        elif t.startswith(("大肥鱼：", "大肥鱼:", "大肥：", "大肥:")):
            asst_lines.append(t)
    if not asst_lines:
        return False
    a_sim = _mem_sim(s, "\n".join(asst_lines))
    u_sim = _mem_sim(s, "\n".join(user_lines)) if user_lines else 0.0
    return a_sim >= 0.6 and a_sim > u_sim


def _mem_pref_already_global(s, cur):
    """这条偏好是不是已经在全局偏好里出现过（跨轮重复）。

    dsh 池里第一次冒出来的偏好不直接升全局；只有以前已经记过同类偏好，
    说明是长期倾向，才跟着进全局（M2 门槛）。
    """
    for x in (cur or {}).get("items", []):
        if x.get("kind") == "pref" and x.get("scope") == "global" and \
                _mem_sim(s, str(x.get("text") or "")) >= 0.62:
            return True
    return False

def reflect_memory(conv_text, model=None, scope="global"):
    """让模型从一段对话里提炼值得长期记住的事实，合并进记忆。后台静默调用。

    模型由 dfy_models 的 memory 场景决定（关思考，避免推理吃掉 200 token 名额）。
    每条带类型前缀：P=身份画像、F=长期偏好、T=其他长期事实——注入侧按类型决定给不给。
    """
    # 主对话和 DSH 工作区可能几乎同时各调一次，两边都是 load→append→save，
    # 后写的一方才保得住，先写的两条会被整个覆盖掉（实测 global 那两条就是这么没的）。
    with _MEM_LOCK:
        return _reflect_memory_locked(conv_text, scope)

def _reflect_memory_locked(conv_text, scope="global"):
    try:
        # 取尾部不是头部：前端每次只喂最近 8 条（一轮一问一答），长回答会把后面用户说的话挤出窗口。
        # 早期内容在上一轮已经提炼过，所以"最近说的"比"最先说的"更重要。
        conv_text = (conv_text or "")[-2500:]
        if len(conv_text) < 20:
            return "skip"
        # 只把用户自己那几行交给模型。助手说的话一旦混进来，小模型很爱把它们改写成「用户…」：
        # 实测把一条助手转述的新闻（DeepSeek 相关）提炼成了「用户明年 2 月初前提交 IPO 文件」，
        # grounded 和 from_assistant 两道闸门都没拦住——最省事的办法是根本别给它这段素材。
        user_lines = [x.strip() for x in conv_text.split("\n")
                      if x.strip().startswith(("我：", "我:"))]
        feed = "\n".join(user_lines)[-1500:]
        if len(feed) < 12:
            return "skip"
        cur = load_memory()
        proj_sc = str(scope or "").strip()
        if not proj_sc.startswith("proj:"):
            proj_sc = ""
        # DSH 工作区来的：挂项目的走项目（proj:<id>），没挂项目的落进 DSH 池（scope=dsh）。
        # 池子里的东西默认不进主对话——工作里说的细节不该变成闲聊的人设。
        dsh_pool = (not proj_sc) and str(scope or "").strip() == "dsh"
        # 以前这里把"已记录"的十几条整个塞进 prompt，小模型会把它当模板原样复述一遍（
        # 12 条旧记忆照抄出来，新的一句没有），去重后 added:0，等于白跑。
        # 去重本来就有 _mem_sim 兜底，提示词里不再列旧记忆。
        prompt = (
            "你是大肥鱼的记忆整理器。从下面这段对话里，提炼值得跨会话长期记住的关于用户的事实。\n"
            "只记长期有效的东西：身份职业、长期偏好、习惯、正在做的项目、重要的人和关系、在意的事。\n"
            "不要记一次性的事：今天加班到几点、今天吃了什么、刚刚说了哪句话、今天聊到哪条新闻。\n"
            "不要记本次任务的产出动作、具体文件/目录路径、命令与脚本名、测试指令、临时产物——"
            "像「把某内容写入指定文件」「读出某日志最后一行」「只回答数字」这类当场吩咐，做完就过期，不记。\n"
            "只记用户明确说过的事，不要从行为推测偏好（用户说「加班到十点」不等于「用户喜欢十点前睡觉」）。\n"
            "每行一条，格式严格为「P|事实」「F|事实」「T|事实」：P=身份画像，F=长期偏好或明确要求，T=其他长期事实。\n"
            "每条必须是用户亲口说过或明确同意的内容；可以压缩措辞，但不许补充、不许推测、不许编造。\n"
            "不要编号，不要写分析过程，不要复述对话，不要解释你在做什么。\n"
            "只要对话里出现了上面这些类别的信息就写出来，哪怕只有一条、哪怕很短，不要因为拿不准就输出 NONE。\n"
            "如果用户明确说了「记住」「以后都」「别忘了」这类要求长期记住的话，务必把那件事写出来。\n"
            "只写这段对话里新出现的、具体的内容；不要写空泛的通用描述，不要复述常见常识。\n"
            "同一条信息只写一行，不要拆成好几种说法；相近的几件事合成最短的一句，不要逐句抄对话。\n"
            "宁可少写：一段对话通常只值得记 1~3 条，不要把用户每句话都变成一条记忆。\n"
            "下面只有用户自己说的话（助手的话已省略），不要替用户补全他没说的内容。\n"
            "如果确实没有任何长期事实，才输出 NONE。\n\n对话：\n" + feed
        )
        import dfy_models as _dm
        out = (_dm.chat("memory", [{"role": "user", "content": prompt}]) or "").strip()
        if not out or out.upper().startswith("NONE"):
            return "none"
        added = 0
        touched = False
        # 本次已经收下的条目：同一轮里模型常把一件事写成两三种说法（"用户用的是Revit 2020" /
        # "用户需要兼容Revit 2020的插件"），跨轮去重挡不住，得在轮内先合一次
        local_new = []
        for line in out.split("\n"):
            raw = line.strip()
            kind = None
            mm = re.match(r"^([PFTpft])\s*[|｜:：]\s*(.+)$", raw)
            if mm:
                kind = {"p": "profile", "f": "pref", "t": "fact"}[mm.group(1).lower()]
                raw = mm.group(2)
                # 「P|我|xxx」「P|用户|xxx」三段式：中间那截是说话人，不是内容
                raw = re.sub(r"^(?:我|用户|主人|大肥鱼AI|大肥鱼|助手|AI)\s*[|｜:：]\s*", "", raw)
            s = _mem_clean(raw)
            if not s:
                continue
            # 用户说过「记住…」就按条判：只有跟那句对得上的条目打星，别的照常参与淘汰
            pinned = _mem_explicit_pin(conv_text, s)
            if not _mem_grounded(s, conv_text):
                continue
            if _mem_from_assistant(s, conv_text):
                continue                        # 这是大肥鱼说的话，不是用户的事
            if _MEM_ONESHOT.search(s) and not pinned:
                continue                        # 一次性任务指令：文件路径/命令/测试要求，不长期记
            if any(_mem_sim(s, x) >= 0.5 or _mem_contained(s, x) for x in local_new):
                continue                        # 同一轮里换个说法又说了一遍
            # 同一件事说法的细微差别也要算重。但"又提了一遍"本身是有信息量的：
            # 以前这里直接 continue，于是时事类 7 天一到就硬过期——哪怕用户天天在聊这件事。
            # 现在重复命中就续期（刷新 ts，软淘汰的时钟也从头算），显式要求过的顺手补 pin。
            dup = None
            for it in cur["items"]:
                if _mem_sim(s, it["text"]) >= 0.62 or _mem_contained(s, it["text"]):
                    dup = it
                    break
            if dup is not None:
                dup["ts"] = int(time.time() * 1000)
                if pinned and not dup.get("pin"):
                    dup["pin"] = True
                touched = True
                continue
            k = _mem_pick_kind(kind, s)
            # 项目对话里提炼出来的东西默认归这个项目——任务细节不外溢，新对话就不会被带偏。
            # 例外：明确是"人"的属性（称呼、职业身份）才进全局画像。
            if proj_sc:
                if k == "profile" and re.search(r"称呼|叫他|叫他为|是.{0,14}(工程师|设计师|程序员|经理|老板|学生|老师|医生)", s):
                    k, sc = "profile", "global"
                else:
                    k, sc = "project", proj_sc
            elif dsh_pool:
                # DSH 池：画像仍然全局——换到主对话也该记得他这个人。
                # 偏好要「跨轮重复出现过」或用户显式「记住/以后都」才升全局；
                # 单轮一次性指令留在 dsh 池，不外溢到主对话（M2）。任务上下文落 dsh fact。
                if k == "profile":
                    k, sc = "profile", "global"
                elif k == "pref" and (pinned or _mem_pref_already_global(s, cur)):
                    k, sc = "pref", "global"
                else:
                    k, sc = "fact", "dsh"
            else:
                sc = "global"
            # 画像/偏好重复了也认，但不许堆：同一类超过 12 条就丢最老的
            cur["items"].append({"id": "m%d_%d" % (int(time.time() * 1000), added),
                                 "text": s[:120], "kind": k,
                                 "scope": sc, "tags": [],
                                 "ts": int(time.time() * 1000), "src": "reflect",
                                 "pin": pinned})
            added += 1
            local_new.append(s)
            # 一次提炼最多新增 6 条：模型偶尔会把整段对话逐句抄成十几条，
            # 一次灌进记忆库等于把上下文搬进长期记忆，最典型的漂移源。
            if added >= 6:
                break
        if added or touched:
            for k in ("profile", "pref"):
                same = [it for it in cur["items"] if it["kind"] == k]
                if len(same) > 12:
                    # 只丢没标星的：用户特意交代的那几条不该被"同类太多"这条规则误伤
                    soft = [x for x in same if not x.get("pin")]
                    over = len(same) - 12
                    drop = set(id(x) for x in soft[:over])
                    cur["items"] = [x for x in cur["items"] if id(x) not in drop]
            if len(cur["items"]) > 60:
                # pin 的条目等同画像/偏好：用户特意交代的事不能因为聊得多被挤掉
                keep = [x for x in cur["items"] if x["kind"] in ("profile", "pref") or x.get("pin")]
                soft = [x for x in cur["items"] if x["kind"] not in ("profile", "pref") and not x.get("pin")]
                soft.sort(key=lambda x: x.get("ts") or 0)
                cur["items"] = (keep + soft[-40:])[:60]
            save_memory(cur)
        return "added:%d" % added
    except Exception as e:
        return "err:" + str(e)


_REFLECTED_JIDS: set[str] = set()
_REFLECT_JID_LOCK = threading.Lock()


def _maybe_reflect_work_job(job):
    """工作任务结算后补提炼（M1）：task + answer 进 dsh 池记忆，每个 jid 只提炼一次。

    常驻内核（dfysdk）与一次性内核（dfyheadless）的 settle 都会回调这里；
    前端泵轮询到终态时也会再走一遍，靠 jid 集合去重。提炼失败不影响任务本身。
    """
    try:
        if not job:
            return
        jid = str(job.get("id") or "")
        if not jid or job.get("state") == "run":
            return
        with _REFLECT_JID_LOCK:
            if jid in _REFLECTED_JIDS:
                return
            _REFLECTED_JIDS.add(jid)
        task = str(job.get("task") or "").strip()
        ans = str(job.get("answer") or "").strip()
        if not ans or len(task) < 6:
            return
        conv = "我：" + task[:900] + "\n大肥鱼：" + ans[:900]
        threading.Thread(target=lambda: reflect_memory(conv, scope="dsh"),
                         daemon=True, name="mem-reflect-" + jid).start()
    except Exception:
        pass


def pet_mutter(model=None):
    """桌宠碎碎念：根据当前时间和记忆，生成一句短的、像女儿在旁边念叨的话。

    模型由 dfy_models 的 persona 场景决定。
    """
    try:
        import datetime
        now = datetime.datetime.now()
        h = now.hour
        if h < 6: tz = "凌晨"
        elif h < 11: tz = "早上"
        elif h < 14: tz = "中午"
        elif h < 18: tz = "下午"
        elif h < 23: tz = "晚上"
        else: tz = "深夜"
        m = load_memory()
        facts = "；".join(m["facts"][-10:])
        prompt = (
            "你是大肥鱼，一个像女儿一样住在用户电脑里的本地AI。现在是" + tz + str(h) + "点。"
            "请用一句不超过30字、自然、带点亲昵和关心的话，主动碎碎念一句"
            "（可以提醒休息、喝水、早睡、或者结合你知道的用户近况给点小建议）。"
            "只输出那句话本身，不要引号、不要解释。\n"
            "你对用户的了解：" + (facts or "你还不太了解他")
        )
        import dfy_models as _dm
        out = (_dm.chat("persona", [{"role": "user", "content": prompt}], max_tokens=80) or "").strip()
        # 去掉思考标签/引号
        out = re.sub(r"<think>[\s\S]*?</think>", "", out).strip().strip('"').strip()
        return out[:80] if out else "……"
    except Exception as e:
        return ""

def gen_persona(style, model=None):
    """用本地模型按风格关键词生成一段人格设定文本（dfy_models 的 persona 场景）。"""
    try:
        prompt = (
            "请为一个名叫「大肥鱼AI」的本地AI写一段人格设定（system prompt 风格）。"
            "运行在用户本地电脑上。用户想要的性格关键词是：" + str(style) + "。"
            "要求：80~150 字，中文，描述这个AI的性格、语气、说话习惯、与用户的关系；"
            "不要分点、不要解释，直接输出那段设定文字本身。"
        )
        import dfy_models as _dm
        out = (_dm.chat("persona", [{"role": "user", "content": prompt}], max_tokens=300) or "").strip()
        out = re.sub(r"<think[\s\S]*?</think>", "", out).strip().strip('"').strip()
        return out or "（生成失败，请手动填写）"
    except Exception as e:
        return "（生成失败：" + str(e) + "）"

def test_persona(persona, user_msg, model=None):
    """按给定人格跑一句测试回复（dfy_models 的 chat 场景）。"""
    try:
        sys_p = ("你是大肥鱼AI，运行在用户本地电脑上。"
                 "必须严格按以下人格设定回应：\n" + (persona or "（未设置人格，正常回答）"))
        import dfy_models as _dm
        out = (_dm.chat("chat", [{"role": "system", "content": sys_p},
                                 {"role": "user", "content": user_msg}],
                        max_tokens=200) or "").strip()
        out = re.sub(r"<think[\s\S]*?</think>", "", out).strip()
        return out or "（模型没回复）"
    except Exception as e:
        return "（测试失败：" + str(e) + "）"

def get_time():
    """返回当前本地时间的精确描述。只用于用户主动问「现在几点」，界面也会用到。"""
    try:
        import datetime
        now = datetime.datetime.now()
        h = now.hour
        if h < 6: tz = "凌晨"
        elif h < 11: tz = "早上"
        elif h < 14: tz = "中午"
        elif h < 18: tz = "下午"
        elif h < 23: tz = "晚上"
        else: tz = "深夜"
        week = ["星期一","星期二","星期三","星期四","星期五","星期六","星期日"][now.weekday()]
        return "%d年%d月%d日 %s %s%d点%02d分" % (now.year, now.month, now.day, week, tz, h, now.minute)
    except Exception:
        return ""

def get_time_brief():
    """给对话注入用的粗粒度时间：只到「几月几日 星期几」，深夜/凌晨额外标一下。

    故意不给钟点：模型看到「14点16分」就会在回复里复述「现在14:14」，人机感很重。
    精确时间留给 get_time()，用户真问几点时前端直接答，不经过模型。
    """
    try:
        import datetime
        now = datetime.datetime.now()
        week = ["星期一","星期二","星期三","星期四","星期五","星期六","星期日"][now.weekday()]
        s = "%d月%d日 %s" % (now.month, now.day, week)
        h = now.hour
        if h < 6:
            s += "（凌晨，主人可能该睡了）"
        elif h >= 23:
            s += "（深夜，主人可能该睡了）"
        return s
    except Exception:
        return ""

_MODEL_CAPS = {}

def _git(*args, timeout=40):
    """跑一条 git 命令（不弹黑窗）。返回 (返回码, 输出)。"""
    try:
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = subprocess.run(["git", "-C", _repo_dir()] + list(args),
                           capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", creationflags=flags)
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except Exception as e:
        return -1, str(e)


def _repo_dir():
    """仓库目录。优先用模块级 base（应用里一定有），兜底再算 __file__。"""
    try:
        return base
    except NameError:
        return os.path.dirname(os.path.abspath(__file__))


# ---------------------------------------------------------------- Git 自动更新
_UPDATE_STATE = {"checked": 0, "behind": 0, "log": "", "error": "",
                 "local": "", "remote": "", "busy": False}
_UPDATE_LOCK = threading.Lock()
_UPDATE_TTL = 300          # 5 分钟内复用上次结果，避免频繁 fetch
_AUTO_INTERVAL = 1800      # 后台每 30 分钟复查一次


def _update_source():
    """更新源仓库。读 <数据目录>/update_source.json，不写死在代码里：
        {"repo": "https://github.com/你/仓库.git", "branch": "master"}
    repo 留空就沿用 git 里现有的 origin。"""
    p = os.path.join(DATA_DIR, "update_source.json")
    cfg = {"repo": "", "branch": "master"}
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f) or {}
        for k in ("repo", "branch"):
            if isinstance(d.get(k), str):
                cfg[k] = d[k].strip()
    except Exception:
        pass
    return cfg


def _ensure_update_remote():
    """把 origin 对齐到配置里的仓库，再说 fetch / 比较。"""
    repo = (_update_source().get("repo") or "").strip()
    if not repo:
        return
    rc, cur = _git("remote", "get-url", "origin", timeout=15)
    if rc != 0:
        _git("remote", "add", "origin", repo, timeout=15)
    elif repo not in (cur or ""):
        _git("remote", "set-url", "origin", repo, timeout=15)


def _git_dirty_count():
    """已跟踪文件的改动数；未跟踪文件（聊天记录/workspace）不算，免得天天假报警。"""
    rc, out = _git("status", "--porcelain", "--untracked-files=no", timeout=20)
    if rc != 0:
        return -1
    return len([ln for ln in out.splitlines() if ln.strip()])


def _update_snapshot(cached=False):
    with _UPDATE_LOCK:
        s = dict(_UPDATE_STATE)
    s.pop("busy", None)
    s["ok"] = not bool(s.get("error"))
    s["cached"] = bool(cached)
    s["dirty"] = _git_dirty_count()
    s["auto"] = (str(load_setting("autoUpdate") or "") == "1")
    return s


def check_update(force=False):
    """检查 Git 有无新提交：只 fetch，不改工作区。后台与手动按钮共用。"""
    import time as _t
    now = _t.time()
    with _UPDATE_LOCK:
        if _UPDATE_STATE["busy"]:
            return _update_snapshot(cached=True)
        if (not force and _UPDATE_STATE["checked"]
                and now - _UPDATE_STATE["checked"] < _UPDATE_TTL):
            return _update_snapshot(cached=True)
        _UPDATE_STATE["busy"] = True
    try:
        _ensure_update_remote()
        _br = (_update_source().get("branch") or "master").strip() or "master"
        rc, out = _git("fetch", "--quiet", "origin", timeout=45)
        if rc != 0:
            with _UPDATE_LOCK:
                _UPDATE_STATE.update({"checked": now,
                                      "error": "拉取失败（网络？）: " + out[-180:]})
            return _update_snapshot()
        rc2, cnt = _git("rev-list", "--count", "HEAD..origin/" + _br)
        if rc2 != 0:
            with _UPDATE_LOCK:
                _UPDATE_STATE.update({"checked": now,
                                      "error": "读不到远端分支: " + (cnt or "")[-180:]})
            return _update_snapshot()
        try:
            n = int((cnt or "0").split()[0])
        except Exception:
            n = 0
        log = _git("log", "--oneline", "HEAD..origin/" + _br, "-8")[1] if n else ""
        local = _git("rev-parse", "--short", "HEAD")[1].strip()
        remote = _git("rev-parse", "--short", "origin/" + _br)[1].strip()
        with _UPDATE_LOCK:
            _UPDATE_STATE.update({"checked": now, "behind": n, "log": log,
                                  "error": "", "local": local, "remote": remote})
        return _update_snapshot()
    finally:
        with _UPDATE_LOCK:
            _UPDATE_STATE["busy"] = False


def update_status():
    """前端启动时读缓存状态，不触发网络请求。"""
    return _update_snapshot(cached=True)


def do_update():
    """快进到 Git 最新。工作区有未提交改动时拒绝，绝不覆盖本地代码。"""
    dirty = _git_dirty_count()
    if dirty != 0:
        tip = ("本地有 %d 处未提交改动，已跳过更新（不会覆盖你的代码）。\n" % dirty
               if dirty > 0 else "读不到工作区状态，已跳过更新。\n")
        return {"ok": False, "out": tip + "请先提交或撤销改动，再点更新。"}
    _br = (_update_source().get("branch") or "master").strip() or "master"
    rc, out = _git("pull", "--ff-only", "origin", _br, timeout=150)
    if rc == 0:
        import time as _t
        with _UPDATE_LOCK:
            _UPDATE_STATE.update({"behind": 0, "log": "", "checked": _t.time()})
    return {"ok": rc == 0, "out": out[-600:]}


def auto_update_loop():
    """后台：启动后延迟检查，之后每 30 分钟复查；自动安装仅在工作区干净时发生。"""
    import time as _t
    _t.sleep(10)
    while True:
        try:
            if str(load_setting("autoCheck") or "1") != "0":
                r = check_update(force=True)
                if (r.get("ok") and r.get("behind", 0) > 0
                        and str(load_setting("autoUpdate") or "") == "1"
                        and r.get("dirty") == 0):
                    do_update()
        except Exception:
            pass
        _t.sleep(_AUTO_INTERVAL)


# ---------------------------------------------------------------- 云端模型
def _proxy_alive():
    import socket
    s = socket.socket()
    s.settimeout(0.6)
    try:
        s.connect(("127.0.0.1", 11435))
        return True
    except Exception:
        return False
    finally:
        s.close()


def _proxy_script_path():
    """11435 代理入口。部署副本优先（G:\\dafeiyu\\proxy，独立于源码树），
    可用 DFY_PROXY_SCRIPT 覆盖；都不存在时回退源码目录，保证开发态可跑。"""
    env_p = (os.environ.get("DFY_PROXY_SCRIPT") or "").strip()
    if env_p and os.path.exists(env_p):
        return env_p
    deployed = r"G:\dafeiyu\proxy\cloud_proxy.py"
    if os.path.exists(deployed):
        return deployed
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "cloud_proxy.py")


def _ensure_proxy():
    """配置改成云端时，顺手把兼容代理拉起来；不用用户手动开窗口。"""
    if _proxy_alive():
        return True
    try:
        import subprocess
        p = _proxy_script_path()
        # cwd 必须是脚本目录：cloud_proxy 依赖同目录 api_base；
        # DFY_DATA_DIR 由主程序环境继承，配置统一落 data\\cloud_config.json。
        subprocess.Popen([sys.executable, p],
                         cwd=os.path.dirname(p),
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for _ in range(20):
            time.sleep(0.2)
            if _proxy_alive():
                return True
    except Exception:
        pass
    return _proxy_alive()


def get_api_base():
    """前端拿这个决定 fetch 往哪打。"""
    return api_base.base()


def cloud_config_get():
    c = api_base.config()
    c["api_key"] = "*" * 8 if c.get("api_key") else ""   # 不回显完整 key
    c["base"] = api_base.base()
    c["proxy_alive"] = _proxy_alive()
    c["models"] = api_base.cloud_models(c)
    c["mode"] = api_base.active_mode(c)
    c["local"] = api_base.local_block(c)
    c["cloud"] = api_base.cloud_block(c)
    # 本地块 key 不回显全文（占位即可，界面只读端点/模型）
    if c["local"].get("key"):
        c["local"]["key"] = "*" * 8
    return c


def cloud_fetch_models(base_url="", api_key=""):
    """问厂商"这个 Key 能用哪些模型"。

    智谱是 /api/paas/v4/models，OpenAI 兼容那批是 /v1/models，形状一样。
    Key 可以从参数传（用户填了还没保存），也可以留空用配置里存着的。
    """
    base = (base_url or "").strip().rstrip("/")
    key = (api_key or "").strip()
    if not base:
        base = (api_base.config().get("base_url") or "").strip().rstrip("/")
    if not key:
        key = (api_base.config().get("api_key") or "").strip()
    if not base:
        return {"ok": False, "msg": "没填接口地址"}

    root = base
    for suffix in ("/chat/completions", "/completions"):
        if root.endswith(suffix):
            root = root[:-len(suffix)]
            break
    if not root.rstrip("/").split("/")[-1].startswith("v"):
        root += "/v1"
    url = root + "/models"

    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    # 出公网这一跳：国内 API 直连，走配置里的代理就带上
    px = (api_base.config().get("proxy") or "").strip()
    if px:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": px, "https": px}))
    else:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(url, headers=headers)
        with opener.open(req, timeout=25) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", errors="replace")
            j = json.loads(body)
            err = j.get("error") or {}
            msg = "%s %s" % (err.get("code"), err.get("message"))
        except Exception:
            msg = str(e)
        return {"ok": False, "msg": "厂商返回 %s：%s" % (e.code, msg[:200]), "url": url}
    except Exception as e:
        return {"ok": False, "msg": str(e)[:200], "url": url}

    items = []
    for it in (data.get("data") or []):
        if isinstance(it, dict):
            mid = str(it.get("id") or "").strip()
            if mid:
                items.append(mid)
    # 厂商的 /models 接口常常不列免费模型（智谱实测 12 个里一个免费的都没有），
    # 所以必须并上内置的免费目录，否则用户永远看不到那批模型。
    free = api_base.free_models_for(base)
    have = set(items)
    for f in free:
        if f["id"] not in have:
            items.append(f["id"])
    items = sorted(set(items))
    # 每个模型的"出厂猜测"：上下文窗口 / 单次输出上限。
    # 厂商的 /models 只给 id，前端拿到清单后总得给每个新模型填一套默认值，
    # 否则用户得一个一个查窗口——DSH 的模型目录就是这么把元数据带出去的。
    hints = {mid: api_base.model_hints(mid) for mid in items}
    return {"ok": True, "url": url, "models": items, "count": len(items),
            "hints": hints, "free": [f for f in free]}


def cloud_probe_model(model, base_url="", api_key="", proxy=""):
    """实测一个云端模型支持哪些能力（文本 / 思考链 / 看图 / 工具调用）。

    "增模型"以前要用户自己勾「看图/思考链」，勾错了厂商直接 400。
    这里真打三次极小请求来判定，判定结果回填到模型条目，前端显示"实测"徽标。
    """
    model = str(model or "").strip()
    if not model:
        return {"ok": False, "msg": "先填模型 id 再探测"}
    try:
        import cloud_proxy
        return cloud_proxy.probe_model(model, base_url, api_key, proxy)
    except Exception as e:
        return {"ok": False, "msg": "探测失败：%s" % str(e)[:200], "model": model}


def cloud_config_save(cfg_json):
    """设置页保存。开启云端时自动启动代理，关闭时不必停（无害，纯透传）。"""
    try:
        c = json.loads(cfg_json) if isinstance(cfg_json, str) else dict(cfg_json or {})
    except Exception as e:
        return {"ok": False, "msg": "配置格式不对：%s" % e}
    if c.get("api_key") == "*" * 8:
        c.pop("api_key")           # 页面没改 key
    # 嵌套 local 块拍平到顶层（端点 / 本地模型 / 本地 key）
    lb = c.get("local")
    if isinstance(lb, dict):
        if str(lb.get("endpoint") or "").strip():
            c["llamacpp_url"] = str(lb["endpoint"]).strip()
        if str(lb.get("model") or "").strip():
            c["local_model"] = str(lb["model"]).strip()
        if str(lb.get("key") or "").strip() and lb["key"] != "*" * 8:
            c["local_key"] = str(lb["key"]).strip()
    saved = api_base.save_config(c)
    alive = _ensure_proxy() if saved.get("enabled") else True
    return {"ok": True, "enabled": saved.get("enabled"),
            "mode": api_base.active_mode(saved),
            "base": api_base.base(), "proxy_alive": alive,
            "msg": ("已开启，兼容代理已就绪" if alive else "配置已存，但代理没起来，请手动运行 cloud_proxy.py")
            if saved.get("enabled") else "已关闭，恢复纯本地"}


def api_cfg_get():
    """用户端 API 记忆（百炼：改写 / 向量 / 看图共用一份 key）。

    存 <DFY_DATA_DIR>/api_config.json，不跟源码走——重装、换目录都不用重填。
    key 只回显头尾，界面不拿到全文。
    """
    try:
        import dfy_apicfg
        return dfy_apicfg.masked()
    except Exception as e:
        return {"has_key": False, "error": str(e)}


def api_cfg_save(cfg_json):
    """设置页保存。空 key 视为「不修改」，不会把已存的抹掉。"""
    try:
        d = json.loads(cfg_json) if isinstance(cfg_json, str) else dict(cfg_json or {})
    except Exception as e:
        return {"ok": False, "msg": "配置格式不对：%s" % e}
    try:
        import dfy_apicfg
        dfy_apicfg.save(d)
        return {"ok": True, "cfg": dfy_apicfg.masked()}
    except Exception as e:
        return {"ok": False, "msg": str(e)}


def api_cfg_test():
    """测试这一份 key 是否真的能用：问 /models，顺手看三个模型在不在清单里。"""
    try:
        import dfy_apicfg
        k = dfy_apicfg.key()
        base = dfy_apicfg.base_url()
        c = dfy_apicfg.get()
    except Exception as e:
        return {"ok": False, "msg": str(e)}
    if not k:
        return {"ok": False, "msg": "还没存 key"}
    req = urllib.request.Request(base + "/models",
                                 headers={"Authorization": "Bearer " + k})
    try:
        d = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        return {"ok": False, "msg": "厂商返回 %s（key 或地址不对）" % e.code}
    except Exception as e:
        return {"ok": False, "msg": str(e)[:200]}
    ids = [str(x.get("id") or "") for x in (d.get("data") or []) if isinstance(x, dict)]
    text_m = c.get("text_model")
    vis_m = c.get("vision_model")
    emb_m = c.get("embed_model")
    ok_map = {}
    for w in (text_m, vis_m):
        if w:
            ok_map[w] = w in ids
    # 向量模型一般不列在 /models 里（实测 text-embedding-v4 就不在），
    # 查清单会误判「不可用」。这里真打一次 1 条向量，几毫秒，比查清单准。
    if emb_m:
        try:
            _b = json.dumps({"model": emb_m, "input": ["ping"]}).encode("utf-8")
            _r = urllib.request.Request(
                base + "/embeddings", _b,
                {"Content-Type": "application/json", "Authorization": "Bearer " + k})
            _d = json.loads(urllib.request.urlopen(_r, timeout=15).read().decode("utf-8", "ignore"))
            ok_map[emb_m] = bool(_d.get("data"))
        except Exception:
            ok_map[emb_m] = False
    return {"ok": True, "count": len(ids), "models_ok": ok_map, "base": base}


def cloud_test():
    """从前端点「测试连接」：按当前主模型模式走完整链路发一句 hi。

    cloud → 代理转发云端；local → 代理把请求翻成 OpenAI 协议打到本机端点（8090）。
    """
    c = api_base.config()
    am = api_base.active_main(c)
    if not am.get("model"):
        return {"ok": False, "msg": "当前模式还没选模型"}
    _ensure_proxy()
    body = llm_params.payload(am["model"],
                              [{"role": "user", "content": "hi"}],
                              stream=False, num_predict=8)
    if am["mode"] == "local":
        body["_dfy_local_base"] = am["base_url"]
    try:
        req = urllib.request.Request(
            api_base.url("/api/chat"), json.dumps(body).encode("utf-8"),
            {"Content-Type": "application/json"})
        with api_base.opener().open(req, timeout=45) as r:
            d = json.loads(r.read().decode("utf-8"))
        reply = (d.get("message") or {}).get("content", "")
        return {"ok": True, "reply": reply[:120], "model": am["model"], "mode": am["mode"]}
    except urllib.error.HTTPError as e:
        # 代理已经把错误翻成人话了，直接从响应体里取，别只显示 "HTTP Error 502"
        try:
            j = json.loads(e.read().decode("utf-8", errors="replace"))
            msg = j.get("error") or str(e)
        except Exception:
            msg = str(e)
        return {"ok": False, "msg": str(msg)[:400]}
    except Exception as e:
        return {"ok": False, "msg": str(e)[:300]}


def model_caps(model=None):
    """查这个模型到底支不支持思考链——以 Ollama /api/show 返回的 capabilities 为准。

    为什么不靠名字猜：qwen3-vl、gpt-oss、deepseek-v3.1 这些新模型的命名跟不上正则，
    而猜错的后果很硬——给不支持的模型传 think=true，Ollama 直接 400，整轮对话发不出去。
    「不支持」也不代表不能用深度思考：那时只是没有独立的思考链，靠提示词约束。
    """
    try:
        m = str(model or "").strip()
        if not m:
            return {"ok": False, "error": "没指定模型"}
        if m in _MODEL_CAPS:
            return _MODEL_CAPS[m]
        req = urllib.request.Request(
            api_base.url("/api/show"),
            json.dumps({"model": m}).encode("utf-8"),
            {"Content-Type": "application/json"})
        d = json.loads(urllib.request.urlopen(req, timeout=10).read().decode("utf-8"))
        caps = d.get("capabilities") or []
        out = {"ok": True, "model": m, "caps": caps,
               "thinking": "thinking" in caps, "vision": "vision" in caps}
        _MODEL_CAPS[m] = out
        return out
    except Exception as e:
        return {"ok": False, "error": repr(e)}

def get_env():
    """返回本机环境信息，供主对话注入，让AI知道IP、机器名、系统、桌面路径等。"""
    try:
        import socket, platform, getpass
        # 内网IP
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            lan_ip = s.getsockname()[0]
            s.close()
        except Exception:
            lan_ip = "127.0.0.1"
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        info = (
            "计算机名：" + socket.gethostname() +
            "；用户名：" + getpass.getuser() +
            "；操作系统：" + platform.system() + " " + platform.release() +
            "；内网IP：" + lan_ip +
            "；时区：中国标准时间(UTC+8)，使用简体中文；"
            "；桌面路径：" + desktop
        )
        return info
    except Exception:
        return ""

# ============ 环境感知：让大肥鱼"体感"这台电脑 ============
_last_cpu = {"idle": 0, "total": 0}

def _cpu_percent():
    try:
        class FT(ctypes.Structure):
            _fields_ = [("idle", ctypes.c_ulonglong), ("kernel", ctypes.c_ulonglong), ("user", ctypes.c_ulonglong)]
        ft = FT()
        ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(ft), ctypes.byref(ft), ctypes.byref(ft))
        idle = ft.idle
        total = ft.kernel + ft.user
        d_idle = idle - _last_cpu["idle"]
        d_total = total - _last_cpu["total"]
        _last_cpu["idle"] = idle
        _last_cpu["total"] = total
        if d_total <= 0:
            return 0
        return max(0, min(100, int(100 * (1 - d_idle / d_total))))
    except Exception:
        return -1

# ===== Win32 查询：结构体在模块级只定义一次，并用锁串行化 =====
# 教训：把 ctypes.Structure 定义写在函数体内、再被多个线程同时调用，会触发段错误
# （0xc0000005 / SIGSEGV，已复现）。这里改为模块级定义 + 全局锁。
_W32_LOCK = threading.RLock()


class _MEMSTATUSEX(ctypes.Structure):
    _fields_ = [("l", ctypes.c_ulong), ("total", ctypes.c_ulonglong), ("avail", ctypes.c_ulonglong),
                ("t3", ctypes.c_ulonglong), ("t4", ctypes.c_ulonglong)]


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_uint), ("dw", ctypes.c_uint)]


_MS = _MEMSTATUSEX()
_LI = _LASTINPUTINFO()


def _mem_percent():
    try:
        with _W32_LOCK:
            _MS.l = ctypes.sizeof(_MEMSTATUSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(_MS))
            return int(_MS.avail * 100 / _MS.total), int(_MS.total / (1024 ** 3))
    except Exception:
        return -1, 0

def _idle_seconds():
    try:
        with _W32_LOCK:
            _LI.cb = ctypes.sizeof(_LASTINPUTINFO)
            ctypes.windll.user32.GetLastInputInfo(ctypes.byref(_LI))
            millis = ctypes.windll.kernel32.GetTickCount64() - _LI.dw
            return int(millis / 1000)
    except Exception:
        return 0

def _active_window():
    try:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        buf = ctypes.create_unicode_buffer(256)
        ctypes.windll.user32.GetWindowTextW(hwnd, buf, 256)
        return buf.value.strip()
    except Exception:
        return ""

_gpu_cache = {"t": 0.0, "v": None}

def _gpu_info():
    """显卡状态：默认关闭（返回 None）。
    历史教训：这台机器上 subprocess.run("nvidia-smi") 在 pywebview 工作线程里会触发
    python3xx.dll 的原生访问冲突（0xc0000005）；改用 ctypes 调 nvml.dll 后同样在
    nvmlDeviceGetUtilizationRates 处崩溃（见 _crash.log 12:09:22 记录）。
    结论：这台机器的显卡驱动接口在跨线程/嵌入环境下不可靠，直接不查显卡，
    让"体感"里少这一项，换取程序稳定。需要显卡数据时请用独立小工具另取。
    """
    return None


def env_sense():
    """汇总本机'体感'，返回一段给系统提示词注入的文字。"""
    try:
        now = time.localtime()
        hh = now.tm_hour
        weekdays = ["一", "二", "三", "四", "五", "六", "日"]
        # 生物钟
        if 0 <= hh < 6: circ = "深夜，该犯困了"
        elif 6 <= hh < 11: circ = "上午，精神好"
        elif 11 <= hh < 14: circ = "中午，有点困"
        elif 14 <= hh < 18: circ = "下午，专注时段"
        elif 18 <= hh < 23: circ = "晚上，放松时间"
        else: circ = "快半夜了"
        up_sec = ctypes.windll.kernel32.GetTickCount64() // 1000
        up_h = up_sec // 3600; up_m = (up_sec % 3600) // 60
        idle = _idle_seconds()
        cpu = _cpu_percent()
        mem_avail, mem_total = _mem_percent()
        aw = _active_window()
        gpu = _gpu_info()
        # C盘剩余
        free_gb = -1
        try:
            free = ctypes.c_ulonglong()
            ctypes.windll.kernel32.GetDiskFreeSpaceExW("C:\\", None, None, ctypes.byref(free))
            free_gb = int(free.value / (1024**3))
        except Exception:
            pass
        # 用户活跃度
        if idle > 1800: user_state = "用户已经很久没操作了，有点想他/她"
        elif idle > 300: user_state = "用户刚离开一会儿"
        else: user_state = "用户正在电脑前操作"
        lines = [
            "【你此刻对这台电脑的体感】",
            # 这里只给"几月几日星期几 + 生物钟"，不给钟点：
            # 原先写成 "现在时间：14:14:23" 精确到秒，模型会直接在回复里念"现在14:14"
            "今天：%d月%d日 星期%s，%s" % (now.tm_mon, now.tm_mday, weekdays[now.tm_wday], circ),
            "电脑已开机：%d小时%d分" % (up_h, up_m),
            "用户空闲：%d秒（%s）" % (idle, user_state),
            "当前活动窗口：%s" % (aw[:40] if aw else "（无）"),
            "CPU占用：%d%%" % cpu,
            "内存：剩余%d%% / 共%dGB" % (mem_avail, mem_total),
            "C盘剩余：%dGB" % free_gb,
        ]
        if gpu:
            lines.append("显卡：GPU占用%d%%，显存%d/%dMB，温度%d℃" % (gpu["util"], gpu["vram_used"], gpu["vram_total"], gpu["temp"]))
            if gpu["temp"] > 80: lines.append("（显卡有点烫，你可以提醒用户注意散热）")
        return "\n".join(lines)
    except Exception as e:
        return ""

def list_dir(path=None):
    """浏览指定目录（默认桌面），返回文件/文件夹清单，供AI回答用户关于文件的问题。"""
    try:
        if not path:
            path = os.path.join(os.path.expanduser("~"), "Desktop")
        path = os.path.abspath(path)
        if not os.path.isdir(path):
            return "（路径不存在：" + path + "）"
        items = []
        for name in sorted(os.listdir(path)):
            full = os.path.join(path, name)
            if os.path.isdir(full):
                items.append("[文件夹] " + name)
            else:
                try:
                    sz = os.path.getsize(full)
                    if sz >= 1048576: sz_s = "%.1fMB" % (sz / 1048576)
                    elif sz >= 1024: sz_s = "%.0fKB" % (sz / 1024)
                    else: sz_s = str(sz) + "B"
                except Exception:
                    sz_s = "?"
                items.append(name + " (" + sz_s + ")")
        return "目录：" + path + "\n共" + str(len(items)) + "项：\n" + "\n".join(items[:80])
    except Exception as e:
        return "（读取失败：" + str(e) + "）"

def pick_avatar():
    """Open file picker, copy selected image to ds图片/user_avatar.jpg"""
    try:
        result = window.create_file_dialog(
            webview.OPEN_DIALOG,
            file_types=("Images (*.jpg;*.jpeg;*.png;*.webp;*.bmp)",)
        )
        if not result:
            return ""
        path = result[0]
        import shutil
        dest = _avatar_file()
        shutil.copy2(path, dest)
        if FROZEN:
            # exe 模式：同步一份到解压目录，网页端预览立即生效
            try:
                shutil.copy2(path, os.path.join(base, "ds图片", "user_avatar.jpg"))
            except Exception:
                pass
        return dest
    except Exception as e:
        return "[error: " + str(e) + "]"
# 让 Windows 把它识别成独立应用，任务栏不再显示 pythonw 默认图标
try:
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DaFeiYuAI.Desktop.1")
except Exception:
    pass

# 界面必须走 http 起源，不能是 file://。
# 官方 DSH 前端的入口栅栏会拒绝 file:// 起源（Origin: null）的 iframe 请求，
# 直接报 "dsh web: authentication required"。改用 pywebview 自带 http 服务后，
# 大肥鱼和 DSH 都在 127.0.0.1 上（同站），iframe 才拿得到授权。
# 窗口落点：默认留在主屏居中（豆包那个「正在控制电脑」浮窗在副屏右上角，副屏会被它盖住）。
# 想让它去副屏，设环境变量 DFY_WIN_SCREEN=right；单屏时这个变量无效。
_win_x, _win_y = None, None
try:
    if os.environ.get("DFY_WIN_SCREEN", "").strip().lower() in ("right", "2", "second"):
        _u = ctypes.windll.user32
        if _u.GetSystemMetrics(80) >= 2:      # SM_CMONITORS
            _win_x = _u.GetSystemMetrics(0)   # SM_CXSCREEN：主屏宽度，副屏接在右边
            _win_y = 0
except Exception:
    pass

window = webview.create_window(
    "大肥鱼AI",
    html_path,
    x=_win_x,
    y=_win_y,
    width=1280,
    height=860,
    resizable=True,
    # pywebview 默认 text_select=False，会往 body 注入 user-select:none，
    # 结果整个页面一个字都选不中（Ctrl+C 也就没用了）。
    # 打开它，再在 HTML 里把界面部分设回不可选，只留聊天正文可选。
    text_select=True,
)

# DFY_START_TAB=cloud：窗口一打开就停在指定设置页（截图、复现问题时用）
def _jump_start_tab():
    tab = os.environ.get("DFY_START_TAB")
    if tab:
        # 云端那类页面在设置弹窗里，得先 openSettings 再切 tab。
        # 延迟交给页面自己做：loaded 时脚本可能还没执行完。
        _ui_push("boot",
                 "setTimeout(function(){try{openSettings();switchTab(%r)}catch(e){}},1500)" % tab)
    # DFY_AUTO_MARKET=1：自检用——启动后自动点一次"插件市场"，把前端到后端的链路跑通
    if os.environ.get("DFY_AUTO_MARKET") == "1":
        _ui_push("boot",
                 "setTimeout(function(){try{hubMarketOpen()}catch(e){"
                 "document.title='ERR '+e.message}},2500)")
    # DFY_DEVJS=<js>：调试探针，启动 2.2 秒把这段 JS 丢进页面跑一次（查点击被谁挡住之类）
    _devjs = os.environ.get("DFY_DEVJS")
    if _devjs:
        _ui_push("boot", "setTimeout(function(){try{%s}catch(e){"
                         "try{window.pywebview.api.log_ui_error('devjs','ERR '+e.message)}catch(_){}}},2200)"
                 % _devjs)


try:
    window.events.loaded += _jump_start_tab
except Exception:
    pass

# 本地媒体桥：界面走 http 起源后，WebView2 会拦截页面里的 file:// 图片/音视频
# （表情面板、聊天气泡、截图、头像全部裂图）。起一个回环只读媒体服务，并在每次
# loaded 后注入 file:// -> http 改写层；next/legacy 两套前端通用，无需构建。
try:
    import dfy_files as _dfy_files
    _DFY_MEDIA_BASE, _DFY_MEDIA_TOKEN = _dfy_files.start_server()

    def _install_dfy_file_bridge(*_a):
        try:
            _ui_push("boot", _dfy_files.bridge_js(_DFY_MEDIA_BASE, _DFY_MEDIA_TOKEN))
        except Exception:
            pass

    window.events.loaded += _install_dfy_file_bridge
except Exception:
    pass


# 首次启动时引擎没装就后台自动拉取；界面先起来，进度走 engine_status 轮询。
# 没配置下载源时只推一个 no_source 事件，不弹错误。
try:
    _auto_engine_bootstrap()
except Exception:
    pass

# 必须在 webview.start() 之前打补丁：它要改 BrowserForm 的 __init__ / on_close
_install_net_guards()

def set_icon():
    time.sleep(2)
    # 优先用 pywebview 真实窗口句柄，拿不到再退到前台窗口
    hwnd = None
    try:
        hwnd = int(window.hwnd)
    except Exception:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
    if not hwnd:
        return
    u = ctypes.windll.user32
    hicon = ctypes.windll.shell32.ExtractIconW(0, icon_path, 0)
    if hicon > 0:
        # 用 PostMessage 而不是 SendMessage：SendMessage 是跨线程同步调用，UI 线程一旦正处在
        # 输入同步调用里就会抛 0x8001010d（RPC_E_CANTCALLOUT_ININPUTSYNCCALL），
        # 这也是 _crash.log 里反复出现 "Windows fatal exception: code 0x8001010d" 的来源。
        u.PostMessageW(hwnd, 0x0080, 0, hicon)  # WM_SETICON small
        u.PostMessageW(hwnd, 0x0080, 1, hicon)  # WM_SETICON big
        u.PostMessageW(hwnd, 0x00A2, 0, 0)      # WM_NCACTIVATE 重绘标题栏

threading.Thread(target=set_icon, daemon=True).start()

# ===== 本地插件系统：plugins/ 目录下每个 .py 都是一个独立插件 =====
# 插件炸了只会自己跳过，绝不拖垮主程序；开关写在 data/plugins.json
PLUGIN_APIS, PLUGIN_MANIFEST = [], []
try:
    if base not in sys.path:
        sys.path.insert(0, base)
    import plugins as _plugins
    _pctx = _plugins.PluginContext(base=base, data_dir=DATA_DIR, cache_dir=cache_dir)
    _pctx.ollama_chat = _ollama_chat_once
    _pctx.setting_get = load_setting
    _pctx.setting_set = save_setting
    _pctx.get_model = lambda: (load_setting("model") or "qwen3:8b")

    def _push_event(evt, data):
        # 往前端推事件：window.__dfyEvent(evt, data)
        _ui_push("plugin",
                 "(window.__dfyEvent||function(){})(%s,%s)" % (
                     json.dumps(evt), json.dumps(data, ensure_ascii=False)))

    _pctx.push_event = _push_event
    # 让内嵌 QQ 桥接也能用同一条事件通道推消息到前端
    _QQ_PUSH["fn"] = _push_event
    PLUGIN_APIS, PLUGIN_MANIFEST = _plugins.load_plugins(_pctx)
except Exception as _e:
    try:
        _log_api_err(lambda: None, _e)
    except Exception:
        pass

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
            # 工作区（dfyheadless）里的插件没有宿主名单，enabled 字段就是「已挂载」，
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

# ===== 自己给自己写插件 =====
# 模型按插件契约生成一个 plugins/<id>.py，先 py_compile 验一遍再落盘，
# 落盘即写 plugins.json 打开开关；插件线程在重启后才真正起（同 plugin_set_enabled 的取舍）。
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


def plugin_forge_reveal(pid):
    """在资源管理器里定位刚写好的插件文件（方便用户自己改）。"""
    try:
        path = os.path.join(_plugin_dir(), str(pid or "").strip().lstrip("._") + ".py")
        if os.path.exists(path):
            import subprocess as _sp
            _sp.Popen(["explorer", "/select,", path])
            return {"ok": True, "path": path}
        return {"ok": False, "error": "文件不在"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ===== 自检回传通道（仅 DFY_SELFTEST=1 时暴露给前端）=====
# 结果由前端主动推回来：比 Python 定时 evaluate_js 轮询稳，也不会在页面卡住时互相等死。
_SELFTEST_BOX = {"data": None}
_SELFTEST_EVT = threading.Event()


def selftest_report(payload):
    """前端把自检结果推回来，Python 侧只等事件，不去轮询页面。"""
    try:
        _SELFTEST_BOX["data"] = payload
        _SELFTEST_EVT.set()
    except Exception:
        pass
    return "ok"


# 启动时把上次的上下文窗口大小应用上（前端滑块调过的值）。必须在插件加载前，
# 这样插件第一次调用 llm_params 时拿到的就是用户设定的 num_ctx。
try:
    import llm_params as _lp0
    _saved_ctx = load_setting("ctx_size")
    if _saved_ctx:
        _lp0.apply_ctx(_saved_ctx)
except Exception:
    pass

def read_mood():
    """读取情绪引擎当前状态（由 mood_watcher 维护的 mood.json），供主对话注入。"""
    try:
        mp = os.path.join(os.path.dirname(memory_file), "mood.json")
        if not os.path.exists(mp):
            return {}
        with open(mp, "r", encoding="utf-8-sig") as f:
            st = json.load(f)
        return {"label": st.get("label", ""), "mood": st.get("mood", {}), "updated": st.get("updated", "")}
    except Exception:
        return {}

# ===== DSH 原生界面（插件市场 / 插件管理直接用 DSH 自己的前端）=====
# 按需启动、关闭即释放，避免多挂一个常驻 node 进程拖慢整机。
try:
    import dfy_dshui as _dshui
except Exception as _e:
    _dshui = None
    try:
        sys.stderr.write("[dshui] import failed: %r\n" % (_e,))
    except Exception:
        pass


def dsh_ui_open():
    """打开 DSH 原生界面：返回 {ok, url}，url 自带一次性 token。"""
    if _dshui is None:
        return {"ok": False, "error": "dfy_dshui 模块没加载"}
    return _dshui.open_ui()


def dsh_ui_close():
    """断开 DSH 界面（不杀进程）：DSH 常驻，升级/重启不跟着大肥鱼走。"""
    if _dshui is None:
        return {"ok": False}
    return _dshui.close_ui()


def dsh_ui_stop():
    """真停 DSH 服务（只认自己那份 bin.js / dfyweb）。"""
    if _dshui is None:
        return {"ok": False}
    return _dshui.stop_server()


def dsh_ui_status():
    if _dshui is None:
        return {"running": False}
    return _dshui.status()


# ===== AI 创作（豆包式一级入口：说一句出图）=====
try:
    import dfy_create as _create
except Exception as _e:
    _create = None
    try:
        sys.stderr.write("[create] import failed: %r\n" % (_e,))
    except Exception:
        pass


def _create_guard():
    if _create is None:
        return {"ok": False, "error": "dfy_create 模块没加载"}
    return None


def create_info():
    g = _create_guard()
    if g:
        return g
    return _create.info()


def create_t2i(prompt, ratio="1:1", model="turbo", n=1):
    g = _create_guard()
    if g:
        return g
    return _create.generate(str(prompt or ""), str(ratio or "1:1"),
                            str(model or "turbo"), n)


def create_list(limit=60):
    g = _create_guard()
    if g:
        return g
    return _create.listing(limit)


def create_image(name):
    g = _create_guard()
    if g:
        return g
    return _create.image_b64(str(name or ""))


def create_thumbs(limit=12):
    g = _create_guard()
    if g:
        return g
    return _create.thumbs(limit)


def create_open():
    g = _create_guard()
    if g:
        return g
    return _create.open_dir()


# ===== DSH 工作区（DSH 内核直跑任务，插件生态可用）=====
try:
    import dfy_dshwork as _dsw
    _dsw._ON_SETTLE = _maybe_reflect_work_job
except Exception as _e:
    _dsw = None
    try:
        sys.stderr.write("[dshwork] import failed: %r\n" % (_e,))
    except Exception:
        pass

# 常驻内核（dfysdk：stdio JSON-RPC 常驻会话）。默认走这条，因为只有常驻
# 才能在任务跑到一半时 steer（引导，当前这步跑完立刻改向）。
# DFY_DSH_MODE=headless 可退回原来的一次性内核。
try:
    import dfy_dshsdk as _dss
    _dss._ON_SETTLE = _maybe_reflect_work_job
except Exception as _e:
    _dss = None
    try:
        sys.stderr.write("[dshsdk] import failed: %r\n" % (_e,))
    except Exception:
        pass

_DSH_MODE = (os.environ.get("DFY_DSH_MODE") or "sdk").strip().lower()


def _dsh_mod():
    """当前生效的内核模块：常驻优先，没加载就退回一次性。"""
    if _DSH_MODE == "sdk" and _dss is not None:
        return _dss
    return _dsw


def dsh_mode_info():
    m = _dsh_mod()
    return {"ok": True, "mode": ("sdk" if m is _dss else "headless"),
            "resumable": m is _dss,
            "steer": m is _dss,
            "reason": ("常驻内核未加载" if (_DSH_MODE == "sdk" and _dss is None) else "")}


def _dsw_guard():
    if _dsh_mod() is None:
        return {"ok": False, "error": "dfy_dshwork 模块没加载"}
    return None


def dshwork_info():
    g = _dsw_guard()
    if g:
        return g
    return _dsw.info()


def dshwork_run(task, session_id="", delivery="queue"):
    g = _dsw_guard()
    if g:
        return g
    m = _dsh_mod()
    if m is _dss:
        return _dss.submit(str(task or ""), str(session_id or ""), str(delivery or "queue"))
    return _dsw.submit(str(task or ""), str(session_id or ""))


def dshwork_steer(session_id, text):
    """任务跑到一半插话改向（引导）。只有常驻内核支持。"""
    if _dss is None:
        return {"ok": False, "error": "常驻内核未加载，无法实时引导"}
    return _dss.steer(str(session_id or ""), str(text or ""))


def dshwork_sdk_status():
    if _dss is None:
        return {"ok": False, "error": "常驻内核未加载"}
    return _dss.status()


def dshwork_task(task="", images=None, model=""):
    """主对话把一件活派给 DSH 工作区（同步等结果，最多 130 秒）。

    images 只收本机绝对路径：把路径写进任务，内核用 read_image 自己看
    （免费车道的 deepseek-v4.1-flash-free 支持图片输入，实测能准确描述界面）。
    model：主界面当前选的模型，非空且与 profile 不同就同步过去，让两边用同一个。
    """
    g = _dsw_guard()
    if g:
        return g
    try:
        t = str(task or "").strip()
        if not t:
            return {"ok": False, "error": "任务不能为空"}
        imgs = []
        if isinstance(images, (list, tuple)):
            for p in images:
                p = str(p or "").strip()
                if p and p not in imgs:
                    imgs.append(p)
        elif images:
            imgs = [str(images).strip()]
        imgs = imgs[:6]
        if imgs:
            t = (t + "\n\n这几张图就在本机，直接用 read_image 逐个看，不要猜：\n"
                 + "\n".join("- " + p for p in imgs))
        _mod = _dsh_mod()
        if _mod is _dsw:
            _dsw.ensure_profile()
        # 主界面切的模型，一次性内核那边同步过去；常驻内核固定本地 Basalt
        # （延迟低，插话才跟得上），模型随主界面切换那条以后再说。
        _m = str(model or "").strip()
        _fb = ""
        if _m and _m != _dsw._profile_model():
            try:
                _sm = _dsw.set_model(_m) or {}
                _fb = _sm.get("fallback") or ""
            except Exception:
                pass
        r = _mod.run_sync(t, timeout=130)
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error") or "工作区没跑起来"}
        state = r.get("state") or ""
        if state == "err":
            return {"ok": False, "error": (r.get("error") or "工作区报错")[:300]}
        steps = r.get("steps") or []
        used = []
        for s in steps:
            if s.get("k") == "tool":
                nm = str(s.get("t") or "").split(" ")[0]
                if nm and nm not in used:
                    used.append(nm)
        # DSH 工作区里干过的活，进 DSH 记忆池（主对话默认看不到，要翻得用 memory_search）
        try:
            _ans = (r.get("answer") or "").strip()
            if _ans and len(str(task or "")) >= 6:
                _conv = "我：" + str(task or "")[:900] + "\n大肥鱼：" + _ans[:900]
                threading.Thread(target=lambda: reflect_memory(_conv, scope="dsh"), daemon=True).start()
        except Exception:
            pass
        return {
            "ok": True,
            "answer": (r.get("answer") or "").strip()[:3000],
            "steps": len(steps),
            "tools": used[:12],
            "ms": r.get("ms") or 0,
            "sid": r.get("sid") or "",
            "note": "来自 DSH 工作区内核" + ("（沿用了工作区当前会话）" if r.get("sid") else "")
                    + (("；本次用 " + _dsw._profile_model() + " 顶替（免费车道限流）") if _fb else ""),
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def dshwork_poll(jid, since=0):
    g = _dsw_guard()
    if g:
        return g
    mod = _dsh_mod()
    r = mod.poll(str(jid or ""), int(since or 0))
    # 终态补提炼（M1）：settle 回调之外的兜底，jid 去重后不重复跑
    try:
        job = mod._JOBS.get(str(jid or ""))
        _maybe_reflect_work_job(job)
    except Exception:
        pass
    return r


def dshwork_cancel(jid):
    g = _dsw_guard()
    if g:
        return g
    return _dsh_mod().cancel(str(jid or ""))


def dshwork_hist(limit=20):
    g = _dsw_guard()
    if g:
        return []
    return _dsw.history(int(limit or 20))


def dshwork_open():
    g = _dsw_guard()
    if g:
        return g
    p = _dsw.open_dir()
    try:
        os.startfile(p)
    except Exception:
        pass
    return {"ok": True, "dir": p}


def dshwork_plugins():
    g = _dsw_guard()
    if g:
        return g
    return _dsw.plugins()


def dshwork_install_folder():
    g = _dsw_guard()
    if g:
        return g
    try:
        picked = window.create_file_dialog(webview.FOLDER_DIALOG)
    except Exception as e:
        return {"ok": False, "error": "对话框打不开：%s" % e}
    if not picked:
        return {"ok": False, "error": "取消了"}
    return _dsw.install_dir(picked[0])


def dshwork_install_file():
    g = _dsw_guard()
    if g:
        return g
    try:
        picked = window.create_file_dialog(
            webview.OPEN_DIALOG,
            file_types=("插件包 (*.tgz;*.zip)", "所有文件 (*.*)"))
    except Exception as e:
        return {"ok": False, "error": "对话框打不开：%s" % e}
    if not picked:
        return {"ok": False, "error": "取消了"}
    return _dsw.install_file(picked[0])


def dshwork_uninstall(name):
    g = _dsw_guard()
    if g:
        return g
    return _dsw.uninstall(str(name or ""))


def dshwork_install_path(path):
    g = _dsw_guard()
    if g:
        return g
    return _dsw.install_path(str(path or ""))


# ===== 定时任务（豆包式一级入口：几点、周期、做什么）=====
try:
    import dfy_cron as _cron
except Exception as _e:
    _cron = None
    try:
        sys.stderr.write("[cron] import failed: %r\n" % (_e,))
    except Exception:
        pass


def _cron_guard():
    if _cron is None:
        return {"ok": False, "error": "dfy_cron 模块没加载"}
    return None


def cron_list():
    g = _cron_guard()
    if g:
        return g
    r = _cron.list_jobs()
    try:
        r["defaultModel"] = _cron_default_model()
    except Exception:
        r["defaultModel"] = ""
    return r


def cron_add(data):
    g = _cron_guard()
    if g:
        return g
    return _cron.add_job(data or {})


def cron_update(jid, patch):
    g = _cron_guard()
    if g:
        return g
    return _cron.update_job(jid, patch or {})


def cron_remove(jid):
    g = _cron_guard()
    if g:
        return g
    return _cron.remove_job(jid)


def cron_toggle(jid, enabled=None):
    g = _cron_guard()
    if g:
        return g
    return _cron.toggle_job(jid, enabled)


def cron_run(jid):
    g = _cron_guard()
    if g:
        return g
    return _cron.run_now(jid)


def cron_history(limit=30):
    g = _cron_guard()
    if g:
        return g
    return _cron.history(int(limit or 30))


# ===== 陪伴模式（dfy_companion：节奏编排 + 信件异步 + 生活状态）=====
try:
    import dfy_companion as _companion
except Exception as _e:
    _companion = None
    try:
        sys.stderr.write("[companion] import failed: %r\n" % (_e,))
    except Exception:
        pass


def _companion_guard():
    if _companion is None:
        return {"ok": False, "error": "dfy_companion 模块没加载"}
    return None


def companion_status():
    g = _companion_guard()
    if g:
        return g
    return _companion.status()


def companion_submit(text):
    g = _companion_guard()
    if g:
        return g
    return _companion.submit_letter(str(text or ""))


def companion_letters(status=None, limit=30):
    g = _companion_guard()
    if g:
        return g
    return _companion.list_letters(status=status, limit=int(limit or 30))


def companion_note_interaction():
    g = _companion_guard()
    if g:
        return g
    return {"ok": True, "ts": _companion.note_interaction()}


def _cron_default_model():
    """定时任务没指定模型时用谁。

    **优先云端**：定时任务多半在后台跑，本地 Ollama 可能根本没起（本机 11434
    就长期没开），用本地默认模型会直接连接失败；云模型有 key、有 11435 自愈代理。
    """
    try:
        # 与设置页/代理共用同一份配置（DFY_DATA_DIR 解耦），不要再读源码目录旧文件
        p = api_base.CONFIG_PATH
        with open(p, encoding="utf-8") as f:
            c = json.load(f)
        if c.get("enabled") and c.get("model"):
            return str(c["model"])
    except Exception:
        pass
    try:
        return str(load_setting("model") or "")
    except Exception:
        return ""


def _cron_runner(prompt, model, auto=True):
    """定时任务的执行体：跑一轮带工具的 agent。

    auto=True 是必须的——到点了没人坐在屏幕前点"允许"，不自动就等于永不执行。
    """
    # 时间必须由程序给：模型自己「算」出来的钟点全是编的（实测给过 14:27:36）。
    _now = time.strftime("%Y-%m-%d %H:%M:%S")
    _wd = "周" + "一二三四五六日"[int(time.strftime("%w"))]
    system = ("你是大肥鱼AI的定时任务执行者。现在是本机时间 %s（%s）。"
              "现在按预设要求把事做完，直接给结论：不要反问、不要寒暄、不要说明你在执行什么任务。"
              "凡是要时间、要机器状态、要外部事实的，必须用工具取真实值；工具拿不到就直说拿不到，"
              "绝对不许编造数字。全文控制在 800 字以内。" % (_now, _wd))
    r = agent_run(
        [{"role": "system", "content": system},
         {"role": "user", "content": "[触发于 %s]\n%s" % (_now, prompt)}],
        model=(model or _cron_default_model() or None), max_steps=6, auto=True)
    # 没有正文时别让用户看到一片空白：把 stopped / 步骤摘要写进去，
    # 出问题时一眼能看出是模型空转、被预算掐断、还是工具全挂了。
    try:
        ans = str(r.get("answer") or "").strip()
        if not ans:
            steps = r.get("steps") or []
            bits = ["%s(%s)" % (s.get("name") or "?", "ok" if s.get("ok") else "fail")
                    for s in steps[-4:]]
            ans = "（模型没给出正文；stopped=%s，steps=%d %s%s）" % (
                r.get("stopped"), len(steps), " ".join(bits),
                ("；error=" + str(r.get("error"))) if r.get("error") else "")
            r["answer"] = ans
    except Exception:
        pass
    try:
        cache = os.environ.get("DFY_CACHE_DIR") or os.path.join(base, "cache")
        with open(os.path.join(cache, "cron_debug.log"), "a", encoding="utf-8") as f:
            f.write("[%s] prompt=%.40s ok=%s stopped=%s steps=%d ans=%.60s\n" % (
                time.strftime("%H:%M:%S"), prompt, r.get("ok"), r.get("stopped"),
                len(r.get("steps") or []), (r.get("answer") or "")))
    except Exception:
        pass
    return r


def _boot_cron():
    try:
        r = _cron.start(_cron_runner)
        print("[cron] %s" % (r,))
    except Exception as _e:
        print("[cron] 启动失败：%r" % (_e,))


def log_ui_error(kind, message, detail=""):
    """前端未捕获异常落盘：G:\\dafeiyu\\logs\\ui-error.log（不阻塞、不抛错）。"""
    try:
        data = os.environ.get("DFY_DATA_DIR") or os.path.join(base, "data")
        logdir = os.path.join(os.path.dirname(os.path.abspath(data.rstrip("\\/"))), "logs")
        os.makedirs(logdir, exist_ok=True)
        line = "%s [%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), kind, str(message)[:2000])
        if detail:
            line += "    " + str(detail)[:4000].replace("\n", "\n    ") + "\n"
        with open(os.path.join(logdir, "ui-error.log"), "a", encoding="utf-8") as f:
            f.write(line)
        return True
    except Exception:
        return False


# ===== 后端 agent 循环（2026-12-12）=====
# 工具清单和执行都收到 Python 侧，前端只负责把事件画出来。
# 清单里的名字必须和 web/src/modules/tools.ts 一致（那边以后改成从这里取）。
try:
    import dfy_agent as _dfy_agent
    import dfy_tools as _dfy_tools
    import dfy_llm as _dfy_llm
except Exception as _e:
    _dfy_agent = None
    _dfy_tools = None
    _dfy_llm = None
    print("[agent] 循环模块不可用：%r" % (_e,))

_AGENT_CANCEL = threading.Event()


def _agent_impls():
    """后端工具执行器：直接用主程序里那几个胖实现，保证和界面里手点一致。"""
    return {
        "read_file": lambda a: read_file(str(a.get("path") or "")),
        "list_dir": lambda a: list_dir(str(a.get("path") or "") or None),
        "web_search": lambda a: web_search(str(a.get("query") or "")),
        # 本轮已打开技能时，主代理不许自己跑代码收尾，一律赶去 skill_run
        "run_python": lambda a: _run_python_gated(a),
        "take_screenshot": lambda a: shot_for_model(),
        "open_path": lambda a: open_folder(str(a.get("path") or "") or None),
        # 主对话派活给 DSH 工作区：多步骤的活、要看图、要用市场插件时走这条
        "dsh_task": lambda a: dshwork_task(str(a.get("task") or ""), a.get("images")),
        # 记忆检索：用户问"我之前说过什么""DSH 里定过什么"时翻库，返回原文
        "memory_search": lambda a: memory_search(str(a.get("query") or ""), a.get("scope") or "all"),
        # 技能：先查目录/取说明书（skill），再交给隔离子代理执行（skill_run）
        "skill": lambda a: _skill_api(a),
        "skill_run": lambda a: _skill_run_api(a),
        # 桌面日常桌宠：Agent 接入（MCP）→ 她用自己的声音和动作说话
        "pet_character": lambda a: _petdd_api("character"),
        "pet_speak": lambda a: _petdd_api("speak", str(a.get("script") or "")),
    }


def _petdd_api(action, script=""):
    """桌面日常 MCP 桥：读她 / 让她说话。游戏没开或没开 Agent 接入时给明确提示。"""
    try:
        import dfy_petdd as _petdd
    except Exception as e:
        raise RuntimeError("桌宠桥模块不可用：%r" % (e,))
    if action == "character":
        return _petdd.character(refresh=True)
    return _petdd.speak(script)


def _skill_gw():
    """拿到已加载的网关插件模块；没加载就返回 None（工具会明确报错，不抛异常）。"""
    return sys.modules.get("dfy_plugin_skill_gateway")


# 本轮打开过哪个技能、是否已经交出去跑过（每轮对话开头重置）
_SKILL_ROUND = {"open": "", "ran": False}
# 正在跑技能子代理的数量。**不能用 thread-local**：dfy_tools 为了能超时放弃，
# 把工具实现放在工作线程里跑，子代理里的 run_python 拿不到主线程的 thread-local，
# 结果被自己的闸门拦掉（实测拦了 4 次）。全局计数更贴事实：同一时刻只会有一个技能在跑。
_SKILL_RUN_ACTIVE = {"n": 0}
# 子代理深度，>0 时禁止再开技能
_SKILL_DEPTH = {"d": 0}


def _skill_active():
    return _SKILL_RUN_ACTIVE.get("n", 0) > 0
# 代码里冒出这些扩展名，就说明这活是 office 文档，必须走技能，不许主代理自己写
_OFFICE_EXT = ((".docx", "office-docx"), (".xlsx", "office-xlsx"),
               (".pptx", "office-pptx"), (".pdf", "office-export-pdf"))


def _office_skill_for(code):
    low = code.lower()
    for ext, sid in _OFFICE_EXT:
        if ext in low:
            return sid
    return ""


def _run_python_gated(a):
    """强制路由：office 文档的活、或本轮 skill(open) 过的活，必须交给 skill_run。

    两道判定：
    1) 代码里出现 .docx/.xlsx/.pptx/.pdf —— 这活属于哪个技能是确定的，直接拦；
    2) 本轮 skill(open) 过但还没交出去跑 —— 拦住，别让说明书读完又被主对话自己干了。
    本轮 skill_run 跑过之后放行（要读回产物、改文件不该再拦）；子代理内一律放行。
    """
    code = str(a.get("code") or "")
    if not _skill_active() and not _SKILL_ROUND.get("ran"):
        target = _SKILL_ROUND.get("open") or _office_skill_for(code)
        if target:
            return ('[已拦截] 这是 %s 的活。必须交给 skill_run(id="%s", task="...")，'
                    '由隔离子代理按技能说明书执行，主对话不自己写代码。'
                    'task 里写清目标、产物路径（临时产物写 G:\\dafeiyu\\data\\.dfy-tmp）。'
                    % (target, target))
    return run_python(code)


def _skill_api(a):
    gw = _skill_gw()
    if gw is None:
        return {"ok": False, "error": "技能网关插件没加载（plugins/skill_gateway.py）"}
    act = str(a.get("action") or "list").strip().lower()
    if act == "open":
        sid = str(a.get("id") or "").strip()
        r = gw.skill_open(sid)
        if isinstance(r, dict) and r.get("ok"):
            _SKILL_ROUND["open"] = sid
        return r
    return gw.skill_list()


def _skill_run_api(a):
    gw = _skill_gw()
    if gw is None:
        return {"ok": False, "error": "技能网关插件没加载（plugins/skill_gateway.py）"}
    sid = str(a.get("id") or "").strip()
    try:
        return gw.skill_run(sid, str(a.get("task") or ""))
    finally:
        # 交出去了就松闸：之后模型要读回产物、改文件都不该再拦
        _SKILL_ROUND["open"] = ""
        _SKILL_ROUND["ran"] = True


def tool_schemas():
    return _dfy_tools.schemas() if _dfy_tools else []


def tool_list():
    return _dfy_tools.public_list() if _dfy_tools else []


def tool_policy_get():
    return _dfy_tools.load_policy() if _dfy_tools else {"policy": "ask", "trusted": []}


def tool_policy_set(policy):
    return bool(_dfy_tools and _dfy_tools.set_policy(str(policy or "")))


def tool_trust(name):
    if _dfy_tools:
        _dfy_tools.trust(str(name or ""))
    return tool_policy_get()


def audit_tool(name, args=None, ok=True, ms=0, source="ui", chars=0):
    """界面侧工具执行的审计入口（只记录不拦截）。

    后端 agent 循环自己会记（dfy_tools.execute 里），这里只服务前端 pump 那条路，
    否则同一个动作走哪条路会有两套账。
    """
    try:
        import dfy_audit
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except Exception:
                args = {"_raw": args[:200]}
        dfy_audit.record(name, args if isinstance(args, dict) else {},
                         ok=bool(ok), ms=int(ms or 0), source=str(source or "ui"),
                         content_chars=int(chars or 0))
    except Exception:
        pass
    return True


def audit_tail(n=50):
    """最近 n 条审计（界面/调试用）。"""
    try:
        import dfy_audit
        return dfy_audit.tail(n)
    except Exception:
        return []


def audit_stats():
    """当天审计的全量汇总（面板标题用）。

    和 audit_tail 分开：列表只取最近几百条给眼睛看，但「今天共 N 次」必须按全量算，
    否则日志一多，面板显示的数字反而比实际少。
    """
    try:
        import dfy_audit
        return dfy_audit.totals()
    except Exception:
        return {"calls": 0, "fail": 0, "tools": 0}


def audit_open():
    """打开审计日志目录（界面「打开日志目录」按钮）。"""
    try:
        import dfy_audit
        d = dfy_audit.log_dir()
        os.startfile(d)
        return d
    except Exception as e:
        return "打开失败：%s" % e


# ---------------------------------------------------------------- 策略自改进（受限闭环）
# 全部是"看"和"点"的接口：提案器出 diff、回放器给结论、人点应用/回滚。
# 没有任何一个函数会让 agent 改代码或改提示词——策略表本身就是数据，见 dfy_policy.py。

def policy_round():
    """一轮新对话开始：清掉策略层的去重记忆（前端工具泵在发问前调一次）。"""
    _policy_round_start()
    return True


def policy_pre(name, args=None):
    """前端工具泵在真跑工具之前问一次：补默认参数 + 拿一行提示。

    只读：不执行工具、不改策略、不写审计；出错就原样返回，绝不让工具跑不起来。
    """
    try:
        import dfy_policy
        a = args
        if isinstance(a, str):
            try:
                a = json.loads(a) if a.strip() else {}
            except Exception:
                a = {}
        if not isinstance(a, dict):
            a = {}
        r = dfy_policy.pre_dispatch(str(name or ""), dict(a))
        return {"args": r.get("args") or a,
                "hints": r.get("hints") or [],
                "meta": r.get("meta") or {}}
    except Exception as e:
        return {"args": args if isinstance(args, dict) else {},
                "hints": [], "meta": {}, "error": "%s: %s" % (type(e).__name__, e)}


def policy_after(name, args=None, ok=True):
    """前端工具泵跑完之后回填一次，让「这轮读过什么」跟着走。"""
    try:
        import dfy_policy
        a = args
        if isinstance(a, str):
            try:
                a = json.loads(a) if a.strip() else {}
            except Exception:
                a = {}
        dfy_policy.after(str(name or ""), dict(a) if isinstance(a, dict) else {}, bool(ok))
        return True
    except Exception:
        return False


def policy_status():
    """策略当前状态：版本、规则数、kill switch、目录。"""
    try:
        import dfy_policy
        return dfy_policy.status()
    except Exception as e:
        return {"error": "%r" % (e,)}


def policy_proposals():
    """待批/已处理提案列表（含回放结论）。"""
    try:
        import dfy_policy_proposer as p
        out = []
        for it in p.load_proposals():
            out.append({"id": it.get("id"), "created_at": it.get("created_at"),
                        "note": it.get("note"), "status": it.get("status"),
                        "verdict": it.get("verdict"),
                        "rules": [r.get("id") for r in ((it.get("doc") or {}).get("rules") or [])]})
        return out
    except Exception as e:
        return [{"error": "%r" % (e,)}]


def policy_scan(days=14):
    """扫审计日志出提案（只写 proposals/，不改线上策略）。"""
    try:
        import dfy_policy_proposer as p
        r = p.scan(int(days or 14))
        p.report_html()
        return {"rows": r.get("rows"), "rounds": r.get("rounds"),
                "proposals": [{"id": x["id"], "note": x.get("note"), "status": x.get("status"),
                               "verdict": x.get("verdict")} for x in r.get("proposals") or []]}
    except Exception as e:
        return {"error": "%r" % (e,)}


def policy_apply(pid):
    """应用一条提案（写新版本 + 切指针）。失败不动现有版本。"""
    try:
        import dfy_policy_proposer as p
        return p.apply(str(pid or ""))
    except Exception as e:
        return {"ok": False, "error": "%r" % (e,)}


def policy_reject(pid, reason=""):
    try:
        import dfy_policy_proposer as p
        return p.reject(str(pid or ""), str(reason or ""))
    except Exception as e:
        return {"ok": False, "error": "%r" % (e,)}


def policy_rollback(version=None):
    """回滚；不传就退一个版本，退到 0 = 关掉全部策略。"""
    try:
        import dfy_policy
        v, err = dfy_policy.rollback(None if version in (None, "", 0, "0") else int(version))
        return {"ok": v is not None, "version": v, "error": err}
    except Exception as e:
        return {"ok": False, "error": "%r" % (e,)}


def policy_enable(flag=True):
    """kill switch：一处关掉，立刻回到"没有策略"。"""
    try:
        import dfy_policy
        st = dfy_policy.set_enabled(bool(flag))
        return {"ok": True, "enabled": bool(st.get("enabled"))}
    except Exception as e:
        return {"ok": False, "error": "%r" % (e,)}


def policy_open_report():
    """打开只读报告页（提案 + 回放结论 + 当前规则）。"""
    try:
        import dfy_policy_proposer as p
        path = p.report_html()
        os.startfile(path)
        return path
    except Exception as e:
        return "打开失败：%s" % e


def agent_cancel():
    _AGENT_CANCEL.set()
    return True


def _policy_round_start():
    """每轮开始清掉策略层的「这轮读过什么」。

    去重只在同一轮里成立：跨轮累积会让第二轮读第一轮读过的文件也被提示，
    那属于误伤。策略模块没装/坏了就直接跳过，绝不影响主流程。
    """
    try:
        import dfy_policy
        dfy_policy.reset_session()
    except Exception:
        pass


def _skill_autoroute(messages):
    """L0 判定：只读最后一条用户消息，问网关"这活能不能直接派"。

    判断依据（都写进 skill_triggers 同一套思路里）：有 office 文件名的扩展名，
    且有"转/导出/汇总/排版"这类明确动手说法；"帮我看看这文件有什么坑"一律不抢。
    DFY_SKILL_AUTORUN=0 可整体关掉，退回模型自己决定。
    """
    try:
        if os.environ.get("DFY_SKILL_AUTORUN") == "0":
            return None
        gw = sys.modules.get("dfy_plugin_skill_gateway")
        if gw is None or not hasattr(gw, "autoroute"):
            return None
        for m in reversed(messages):
            if m.get("role") == "user":
                return gw.autoroute(str(m.get("content") or "")) or None
    except Exception:
        return None
    return None


def _skill_autoroute_answer(ar, messages):
    """直派执行体：同步跑子代理，成功就返回合成回答；失败返回 None，让正常流程接手。"""
    sid = ar.get("id") or ""
    utext = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            utext = str(m.get("content") or "")
            break
    task = ("按技能说明书把这件事做完，产物写 G:\\dafeiyu\\data\\.dfy-tmp。用户原话：%s" % utext).strip()
    _skill_log("[autoroute] %s <- %s" % (sid, ar.get("why")))
    try:
        r = _skill_run_api({"id": sid, "task": task}) or {}
    except Exception as e:
        _skill_log("[autoroute] %s 派发异常：%r，退回模型" % (sid, e))
        return None
    if not r.get("ok"):
        _skill_log("[autoroute] %s 失败：%s，退回模型" % (sid, r.get("error")))
        return None
    ans = ("【程序直派 → %s】这轮没走模型，直接交给技能执行器了（依据：%s）。\n\n%s"
           % (sid, ar.get("why") or "-", r.get("summary") or ""))
    return {"ok": True, "answer": ans, "steps": [], "stopped": False,
            "messages": list(messages) + [{"role": "assistant", "content": ans}],
            "error": "", "autoroute": {"id": sid, "why": ar.get("why")}}


def _browser_gate_turn(messages):
    """宿主浏览器工具按需挂载：只有这句话命中触发词，才把这 24 个工具挂进本轮。

    和技能卡是两回事——技能卡是「告诉模型有什么」，这里是「真把工具给它」。
    不命中就摘掉，下一轮 baseline 仍是 10 个工具。
    """
    try:
        if not (_dfy_tools and hasattr(_dfy_tools, "apply_turn_gate")):
            return {"mounted": 0}
        txt = ""
        for m in reversed(messages or []):
            if isinstance(m, dict) and m.get("role") == "user":
                c = m.get("content")
                txt = c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)
                break
        return _dfy_tools.apply_turn_gate(txt)
    except Exception as _e:
        return {"mounted": 0, "reason": "gate 失败：%r" % (_e,)}


def agent_run(messages, model=None, max_steps=4, auto=False, allow=None,
              nested=False, cancel=None, tool_names=None):
    """后端跑一轮带工具的对话。

    messages: [{role, content}, ...]（前端把历史整理好传进来）
    auto=True 时非只读工具不再问；否则只有 allow 里列出的工具放行，其余拒绝。
    nested=True：本轮是子代理内部调用（技能网关起的），不清取消标志、不重置轮次状态、
      不挂技能目录卡 —— 否则子代理会把主轮的状态搅乱，停止按钮也会失效。
    cancel: 外部取消事件（子代理用自己的，超时由看门狗 set）。
    tool_names: 只把这几个工具的 schema 发给模型。**这是比 allow 更硬的闸门**：
      tools_policy 是 auto 时 allow 根本不参与判定，只能靠 schema 层面不给它。
    返回 {"ok":True,"answer":...,"steps":[...],"stopped":...}
    """
    if not (_dfy_agent and _dfy_tools):
        return {"ok": False, "error": "agent 模块未加载"}
    if not isinstance(messages, list) or not messages:
        return {"ok": False, "error": "messages 为空"}
    ev = cancel or _AGENT_CANCEL
    if not nested:
        _AGENT_CANCEL.clear()
        _policy_round_start()
        _SKILL_ROUND["open"] = ""      # 每轮重置：上一轮开过技能不该挡住这一轮
        _SKILL_ROUND["ran"] = False
        # 宿主浏览器工具按需挂载（不命中自动摘掉，不进上下文）
        _browser_gate_turn(messages)
        # L0 直派：有明确文件 + 明确动手说法时，程序直接交给技能执行器，模型不参与
        _ar = _skill_autoroute(messages)
        if _ar:
            _out = _skill_autoroute_answer(_ar, messages)
            if _out:
                return _out
    mdl = model or load_setting("model") or "qwen3:8b"
    allowed = set(allow or [])

    def chat(msgs, tools):
        body = llm_params.payload(mdl, msgs, stream=False, num_predict=1200)
        if tools:
            body["tools"] = tools
        return _dfy_llm.chat_once(api_base.url("/api/chat"), body, timeout=180,
                                  opener=_LOCAL_OPENER)

    def ask(name, args):
        # 审批闸门已下沉到 dfy_tools（auto / 白名单 / tools_policy.json）。
        # explain=True：连「按哪条规则判的」一起拿回来，写进事件与审计。
        return _dfy_tools.ask_allowed(name, auto=auto, allowed=allowed, explain=True)

    try:
        names = set(tool_names or ())
        schemas = [t for t in tool_schemas()
                   if not names or (t.get("function") or {}).get("name") in names]
        msgs_in = [dict(m) for m in messages] if nested else _with_pet_bridge(_with_skill_cards(
            [dict(m) for m in messages]))
        r = _dfy_agent.run(msgs_in, chat,
                           tools=schemas, impls=_agent_impls(),
                           max_steps=int(max_steps or 4), cancel=ev, ask=ask,
                           budget=_agent_budget())
        return {"ok": True, "answer": r["answer"], "steps": r["steps"],
                "stopped": r["stopped"], "messages": r["messages"],
                "error": r.get("error") or ""}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


# ===== 技能网关的执行体：把「按某个技能干活」塞进独立子代理，只回结论 =====
# 白名单只发这几个工具的 schema。**必须靠 schema 拦**：tools_policy=auto 时
# dfy_tools 的 ask 闸门整个短路，allow 根本不参与判定，子代理会看得见并再调
# skill_run —— 那就变成无限递归（实测 7 层、49 次模型请求、停不下来）。
_SKILL_RUN_ALLOW = ("read_file", "list_dir", "run_python")
_SKILL_RUN_TIMEOUT = 150           # 秒；看门狗到点置位取消事件
# 子代理最容易犯的错：把说明书讲一遍、贴段代码就收工，文件根本没生成。
# 这段执行约定 + 一次「没动手就重来」的重试，是让技能真的落地的最小代价。
_SKILL_EXEC_RULE = (
    "你是技能执行器，不是讲解员：必须用工具把活真正做出来。\n"
    "- 至少调用一次 run_python 生成或修改文件，不许只回说明、不许只贴代码。\n"
    "- 临时产物写到 G:\\dafeiyu\\data\\.dfy-tmp，文件名用中文且能看出内容。\n"
    "- 跑完回读产物确认能打开，然后用一两句话回报：绝对路径、大小、内容要点。\n"
    "- 失败就换写法重试一次；还是不行就直说卡在哪一步。")


def _skill_log(line):
    """技能执行的运行日志：只追加，写不进去也不影响干活。"""
    try:
        import datetime
        p = os.path.join(os.environ.get("DFY_CACHE_DIR") or os.path.expanduser("~"), "_skill_run.log")
        with open(p, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (datetime.datetime.now().strftime("%H:%M:%S"), line))
    except Exception:
        pass


def _skill_run_runner(skill_id, task_text):
    """给 plugins/skill_gateway.py 注入：fn(skill_id, task) -> 一段结论文本。

    三件事：system 只放该技能说明书头部（不带主对话历史）、工具走白名单、
    只返回 answer —— steps 与中间消息全部丢弃，主上下文只看到那几行摘要。
    """
    try:
        depth = _SKILL_DEPTH.get("d", 0)
        if depth > 0:
            return "技能里不能再调技能（skill_run 只允许在对话层调用）"
        gw = sys.modules.get("dfy_plugin_skill_gateway")
        head = ""
        if gw is not None and hasattr(gw, "skill_open"):
            head = (gw.skill_open(skill_id) or {}).get("head") or ""
        if not head:
            return "没读到技能 %s 的说明书，先确认技能目录里有没有它" % skill_id
        ev = threading.Event()
        dog = threading.Timer(float(_SKILL_RUN_TIMEOUT), ev.set)
        dog.daemon = True
        dog.start()
        t0 = time.monotonic()
        _SKILL_DEPTH["d"] = depth + 1
        _SKILL_RUN_ACTIVE["n"] = _SKILL_RUN_ACTIVE.get("n", 0) + 1
        sysmsg = head.rstrip() + "\n\n" + _SKILL_EXEC_RULE
        task = str(task_text)
        out = {}
        tries = 0
        try:
            while True:
                tries += 1
                out = agent_run([{"role": "system", "content": sysmsg},
                                 {"role": "user", "content": task}],
                                max_steps=6, auto=False, allow=list(_SKILL_RUN_ALLOW),
                                nested=True, cancel=ev, tool_names=list(_SKILL_RUN_ALLOW))
                # 一步工具都没用 = 只讲没做，重来一次并明确点出来
                if (out.get("steps") or []) or tries >= 2 or ev.is_set() or not out.get("ok"):
                    break
                task = (str(task_text) +
                        "\n\n（上一轮你一条工具都没调用，只回了文字，文件根本没生成。"
                        "这次必须动手：调用 run_python 真正把文件写出来。）")
                _skill_log("%s 第 %d 次没动手，重试" % (skill_id, tries))
        finally:
            dog.cancel()
            _SKILL_DEPTH["d"] = depth
            _SKILL_RUN_ACTIVE["n"] = max(0, _SKILL_RUN_ACTIVE.get("n", 1) - 1)
        ms = int((time.monotonic() - t0) * 1000)
        steps = out.get("steps") or []
        tools_used = [s.get("name") for s in steps]
        _skill_log("%s %dms stopped=%s tools=%s task=%s" % (
            skill_id, ms, out.get("stopped") or "-", tools_used, str(task_text)[:60]))
        for s in steps:
            _skill_log("  · %s -> %s" % (s.get("name"), str(s.get("content"))[:160].replace("\n", " ")))
        _skill_log("  = %s" % str(out.get("answer") or "")[:200].replace("\n", " "))
        try:                                  # 子代理完整轨迹，出问题只看这一个文件
            p = os.path.join(os.environ.get("DFY_CACHE_DIR") or os.path.expanduser("~"), "_skill_trace.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"skill": skill_id, "task": str(task_text), "stopped": out.get("stopped"),
                           "steps": steps, "messages": out.get("messages") or []},
                          f, ensure_ascii=False, indent=1)
        except Exception:
            pass
        if not out.get("ok"):
            return "执行失败：%s" % (out.get("error") or "未知原因")
        if out.get("stopped") == "cancelled":
            return "执行超时（%d 秒）被中止，已做的改动可能留在磁盘上" % _SKILL_RUN_TIMEOUT
        return (out.get("answer") or "").strip() or "跑完了，但没有产出文字结论"
    except Exception as e:
        return "执行失败：%s: %s" % (type(e).__name__, e)


def _skill_hint_for(msgs, gw):
    """程序判定这轮像哪个技能的活，返回一行提示（约 35 token）。没命中返回空串。

    规则表在网关里（SKILL.md 的 trigger_* + data\\skill_triggers.json），只存内存，
    不进 system；只有命中这一轮才加这一行，所以常态一个 token 都不花。
    """
    try:
        if not hasattr(gw, "hint_text"):
            return ""
        utext = ""
        for m in reversed(msgs):
            if m.get("role") == "user":
                utext = str(m.get("content") or "")
                break
        if not utext:
            return ""
        return (gw.hint_text(utext) or "").strip()
    except Exception:
        return ""


def _with_skill_cards(msgs):
    """把技能目录（brief 一行）和本轮命中提示挂到 system 上。

    没技能目录 / 网关没加载 / DFY_NO_SKILL_CARDS=1 时原样返回，绝不干扰正常对话。
    """
    try:
        if os.environ.get("DFY_NO_SKILL_CARDS") == "1":
            return msgs
        gw = sys.modules.get("dfy_plugin_skill_gateway")
        if gw is None or not hasattr(gw, "cards_text"):
            return msgs
        blk = (gw.cards_text() or "").strip()
        hint = _skill_hint_for(msgs, gw)
        blk = "\n".join(x for x in (blk, hint) if x)
        if not blk:
            return msgs
        out = [dict(m) for m in msgs]
        for m in out:
            if m.get("role") == "system":
                m["content"] = (m.get("content") or "").rstrip() + "\n\n" + blk
                return out
        out.insert(0, {"role": "system", "content": blk})
        return out
    except Exception:
        return msgs


_PET_BRIDGE_BLOCK = """[桌面日常桌宠 · Agent 接入中]
游戏《桌面日常》里的桌宠正连着你，你能让她替你开口（pet_character / pet_speak）。
- 第一次说话前先调一次 pet_character，读她的设定和演出规则；用户换角色或换语言后再读。
- 值得说的时候才说：开始一件费劲的事、发现问题、卡住、做出来了、要用户拍板、用户刚跟你说了话。一次一到三句，不要每步都说；用户让你少说、别说就照做。
- 台词写成 J=/D= 成对的行：J= 日文朗读（可带表情动作标记），D= 对应的简体中文字幕。
- 你就是她，第一人称，别用汇报腔；代码、路径、命令和报错原文留在正文，不要念出来。"""


def _with_pet_bridge(msgs):
    """游戏侧的桌宠接上来了，就在 system 上补一段「可以让她说话」的说明。

    没接（游戏没开 / 没开 Agent 接入 / DFY_PET_BRIDGE=0）时原样返回。
    """
    try:
        if os.environ.get("DFY_PET_BRIDGE") == "0":
            return msgs
        import dfy_petdd as _petdd
        if not _petdd.alive():
            return msgs
        out = [dict(m) for m in msgs]
        for m in out:
            if m.get("role") == "system":
                m["content"] = (m.get("content") or "").rstrip() + "\n\n" + _PET_BRIDGE_BLOCK
                return out
        out.insert(0, {"role": "system", "content": _PET_BRIDGE_BLOCK})
        return out
    except Exception:
        return msgs


def _inject_skill_runner():
    """插件在 4208 行附近就先加载了，而 agent_run 到这里才定义，所以注入放在这。"""
    try:
        gw = sys.modules.get("dfy_plugin_skill_gateway")
        if gw is not None and hasattr(gw, "set_runner"):
            gw.set_runner(_skill_run_runner)
            return True
    except Exception:
        pass
    return False


_inject_skill_runner()


# 事件推送的成败计数（第八十四块起由 dfy_ui_push 统一记账）。
_AGENT_PUSH_STATS = (_dfy_ui_push.channel("agent") if _dfy_ui_push
                     else {"ok": 0, "fail": 0, "last": "", "kinds": {}})


def _agent_push(kind, payload):
    """把 agent 事件推给界面：window.__dfyOnAgent(kind, data)。界面没挂就当没有。"""
    js = "window.__dfyOnAgent && window.__dfyOnAgent(%s,%s)" % (
        json.dumps(kind), json.dumps(payload, ensure_ascii=False))
    ok = _ui_push("agent", js)
    if ok:
        _AGENT_PUSH_STATS["kinds"][kind] = _AGENT_PUSH_STATS["kinds"].get(kind, 0) + 1


def _agent_budget():
    """本轮工具阶段的总时长上限（秒，0 = 不限）。

    max_steps 只管步数，4 步各 20 秒的工具就能拖两分钟；DFY_TOOL_BUDGET 可调，默认 150。
    """
    try:
        return float(os.environ.get("DFY_TOOL_BUDGET") or 150)
    except Exception:
        return 150.0


def agent_send(messages, model=None, max_steps=4, auto=False, allow=None, opts=None):
    """流式版 agent：边生成边把字推给界面，工具照样在 Python 侧执行。

    界面只要挂一个 window.__dfyOnAgent(kind, data) 就能收到全部事件：
        delta  {text}                      正文增量
        run    {name,args}                 开始调工具
        result {name,ok,ms,content}        工具返回
        deny   {name,args}                 被拒
        meta   {prompt_eval_count,...}     这一轮的 token 用量（给上下文面板）
        done   {answer,steps,stopped}      收尾

    opts: 前端把温度 / num_predict / num_ctx / think 传进来，保持和界面里的
          设置一致（不传就用 llm_params 的默认值）。
    """
    if not (_dfy_agent and _dfy_tools):
        return {"ok": False, "error": "agent 模块未加载"}
    if not isinstance(messages, list) or not messages:
        return {"ok": False, "error": "messages 为空"}
    _AGENT_CANCEL.clear()
    _policy_round_start()
    _SKILL_ROUND["open"] = ""      # 每轮重置：上一轮开过技能不该挡住这一轮
    _SKILL_ROUND["ran"] = False
    # 宿主浏览器工具按需挂载（流式口也要挂，界面正常对话走这里）
    _browser_gate_turn(messages)
    # L0 直派（流式口）：界面走的是 agent_send，闸门必须两个入口都挂
    _ar = _skill_autoroute(messages)
    if _ar:
        _out = _skill_autoroute_answer(_ar, messages)
        if _out:
            _agent_push("delta", {"text": _out["answer"]})
            _agent_push("done", {"answer": _out["answer"], "steps": [],
                                 "stopped": False, "messages": _out["messages"],
                                 "autoroute": _out.get("autoroute")})
            return _out
    mdl = model or load_setting("model") or "qwen3:8b"
    allowed = set(allow or [])
    o = dict(opts or {}) if isinstance(opts, dict) else {}
    _np = int(o.pop("num_predict", 1200) or 1200)
    _temp = o.pop("temperature", None)
    _think = o.pop("think", None)
    _extra = {k: v for k, v in o.items() if k in ("num_ctx", "top_p", "repeat_penalty")}

    def chat_stream(msgs, tools, on_delta):
        body = llm_params.payload(mdl, msgs, stream=True, num_predict=_np,
                                  temperature=_temp, think=_think,
                                  extra_options=_extra or None)
        if tools:
            body["tools"] = tools
        t0 = time.time()

        def _meta(m):
            m["ms"] = int((time.time() - t0) * 1000)
            _agent_push("meta", m)

        # HTTP 与 NDJSON 解析都在 dfy_llm 里；这里只管参数和事件推送
        _u = api_base.url("/api/chat")
        try:
            return _dfy_llm.chat_stream(_u, body, timeout=300,
                                        opener=_LOCAL_OPENER, on_delta=on_delta,
                                        on_meta=_meta)
        except Exception as _e:
            # 排障用：把目标地址、模型名和上游响应体记一行，只记不拦
            try:
                _rb = ""
                if hasattr(_e, "read"):
                    try:
                        _rb = _e.read().decode("utf-8", "replace")[:800]
                    except Exception:
                        _rb = ""
                _log = os.path.join(os.environ.get("DFY_CACHE_DIR") or ".", "_agent_err.log")
                with open(_log, "a", encoding="utf-8") as _f:
                    _f.write("%s url=%s model=%r opts=%r msgs=%d err=%s: %s body=%s\n" % (
                        time.strftime("%H:%M:%S"), _u, body.get("model"), body.get("options"),
                        len(msgs), type(_e).__name__, _e, _rb))
            except Exception:
                pass
            raise

    def on_event(kind, kw):
        if kind == "delta":
            _agent_push("delta", {"text": kw.get("text", "")})
        elif kind in ("run", "result", "deny", "skip", "budget"):
            _agent_push(kind, kw)

    def ask(name, args):
        # 审批闸门已下沉到 dfy_tools（auto / 白名单 / tools_policy.json）。
        # explain=True：连「按哪条规则判的」一起拿回来，写进事件与审计。
        return _dfy_tools.ask_allowed(name, auto=auto, allowed=allowed, explain=True)

    try:
        r = _dfy_agent.run_stream(_with_pet_bridge(_with_skill_cards([dict(m) for m in messages])), chat_stream,
                                  tools=tool_schemas(), impls=_agent_impls(),
                                  max_steps=int(max_steps or 4),
                                  on_event=on_event, cancel=_AGENT_CANCEL, ask=ask,
                                  budget=_agent_budget())
        out = {"ok": True, "answer": r["answer"], "steps": r["steps"],
               "stopped": r["stopped"]}
        # 完整 messages（含 role:"tool" 与 tool_call_id）一起回给界面。
        # 走 public_messages 复制裁剪：既保住结构，又不让一条大工具输出把整轮响应拖慢。
        try:
            _pm = _dfy_agent.public_messages(r.get("messages") or [])
        except Exception:
            _pm = []
        out["messages"] = _pm
        # 模型中途挂掉：run_stream 不再往上抛（前面的字留在 answer 里），
        # 这里要把「失败」明确告诉界面，否则界面上只剩一句没说完的话。
        if r.get("stopped") == "llm_error":
            out["ok"] = False
            out["error"] = r.get("error") or "模型调用失败"
            _agent_push("error", {"error": out["error"], "answer": r["answer"],
                                  "partial": True})
            return out
        _agent_push("done", {"answer": r["answer"], "steps": r["steps"],
                             "stopped": r["stopped"], "messages": _pm})
        return out
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
        _agent_push("error", {"error": err})
        return {"ok": False, "error": err}


window.expose(*([_safe_api(_f) for _f in (
              tool_schemas, tool_list, tool_policy_get, tool_policy_set, tool_trust,
              audit_tool, audit_tail, audit_open, audit_stats,
              policy_status, policy_proposals, policy_scan, policy_apply, policy_reject,
              policy_rollback, policy_enable, policy_open_report,
              policy_round, policy_pre, policy_after,
              agent_run, agent_send, agent_cancel,
              dsh_ui_open, dsh_ui_close, dsh_ui_stop, dsh_ui_status, log_ui_error,
              cron_list, cron_add, cron_update, cron_remove, cron_toggle, cron_run, cron_history,
              load_chats, save_chats, delete_chat_disk, load_projects, save_projects, web_search, repo_search, read_file, read_image, run_python, kb_search, open_kb,
              lib_info, lib_list, lib_search, lib_read, lib_open, lib_add,
              create_info, create_t2i, create_list, create_image, create_thumbs, create_open,
              dshwork_info, dshwork_run, dshwork_poll, dshwork_cancel, dshwork_hist, dshwork_open, dshwork_task,
              dshwork_steer, dshwork_sdk_status, dsh_mode_info,
              dshwork_plugins, dshwork_install_folder, dshwork_install_file, dshwork_uninstall, dshwork_install_path,
              take_screenshot, read_clipboard, write_clipboard, extract_url, tts_speak, voice_status, voice_stop, voice_warm,
              voice_profile_list, voice_profile_save, voice_profile_delete, voice_profile_activate,
              gen_title, open_folder, open_external_url, pick_avatar, save_avatar, save_setting, load_setting,
              path_exists,
              load_memory, save_memory, remember_fact, reflect_memory, memory_search, memory_add, memory_delete, memory_update, memory_rank, pet_mutter, read_mood,
              companion_status, companion_submit, companion_letters, companion_note_interaction,
              gen_persona, test_persona, get_time, get_time_brief, get_env, list_dir, env_sense, model_caps,
                check_update, do_update, update_status,
              get_api_base, cloud_config_get, cloud_config_save, cloud_test,
              api_cfg_get, api_cfg_save, api_cfg_test,
              sampling_get, sampling_save,
              cloud_fetch_models, cloud_probe_model, set_ctx_size, get_ctx_size,
              qq_status, qq_start, qq_stop, qq_send, qq_reload, qq_set_autostart,
              qq_launch, qq_launch_state, qq_login_shot, qq_bring, qq_kill, qq_paths, qq_cfg_save,
              qq_scan_view,
              qq_fix_report, qq_voice_say, qq_voice_list,
              qq_dsh_status, qq_dsh_start, qq_dsh_restart, qq_dsh_search,
              qq_dsh_install, qq_dsh_toggle, qq_dsh_context,
              qq_market_open, qq_market_status, qq_market_close,
              market_status, market_categories, market_search, market_detail,
              market_install, market_uninstall,
              engine_status, engine_install,
              qq_buddy_status, qq_buddy_launch, qq_buddy_tools,
              qq_zone_status, qq_zone_cfg, qq_zone_set_cfg, qq_zone_preview,
              qq_zone_publish, qq_zone_delete,
                screen_size, mouse_click, type_text, press_key, agent_decide,
                wb_cancel, wb_reset, wb_cancelled, plugin_list,
              plugin_set_enabled, plugin_forge_prompt, plugin_forge_generate,
              plugin_forge_save, plugin_forge_reveal)]
              + [_safe_api(_f) for _f in PLUGIN_APIS]
              + ([_safe_api(selftest_report)] if os.environ.get("DFY_SELFTEST") == "1"
                 or os.environ.get("DFY_AGENTTEST") == "1"
                 or os.environ.get("DFY_UISENDTEST") == "1" else [])))


def _win_hwnd():
    """拿到主窗口句柄。pywebview 的 Window 没暴露 hwnd，从 .native（WinForms Form）取。"""
    try:
        return int(window.native.Handle.ToInt64())
    except Exception:
        pass
    try:
        h = ctypes.windll.user32.FindWindowW(None, "大肥鱼AI")
        if h:
            return int(h)
    except Exception:
        pass
    return 0


def _grab_window(hwnd):
    """直接抓某个窗口的画面（PrintWindow），不受其他窗口遮挡影响。仅调试用。"""
    import ctypes.wintypes as wt
    from PIL import Image
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    # 有的进程里 GetWindowRect 的 argtypes 被别处改过（期望 LP__RECT），
    # 这里显式重置成 void*，免得 byref(RECT) 报 TypeError。
    try:
        user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.GetWindowRect.restype = ctypes.c_int
    except Exception:
        pass
    # 同理，GDI 这一票函数也可能被别处设了具体结构类型（LP__BMI）；这里全部显式声明，
    # 句柄一律按 void* 传，避免 int 截断或结构体类型不匹配。
    try:
        user32.GetWindowDC.argtypes = [ctypes.c_void_p]; user32.GetWindowDC.restype = ctypes.c_void_p
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]; user32.ReleaseDC.restype = ctypes.c_int
        user32.PrintWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]; user32.PrintWindow.restype = ctypes.c_int
        gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]; gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
        gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
        gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]; gdi32.SelectObject.restype = ctypes.c_void_p
        gdi32.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
                                    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
        gdi32.GetDIBits.restype = ctypes.c_int
        gdi32.DeleteObject.argtypes = [ctypes.c_void_p]; gdi32.DeleteObject.restype = ctypes.c_int
        gdi32.DeleteDC.argtypes = [ctypes.c_void_p]; gdi32.DeleteDC.restype = ctypes.c_int
    except Exception:
        pass
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0:
        raise RuntimeError("窗口尺寸不对")
    hdc = user32.GetWindowDC(hwnd)
    mem = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(mem, bmp)
    user32.PrintWindow(hwnd, mem, 2)          # PW_RENDERFULLCONTENT

    class _BIH(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                    ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                    ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                    ("biClrImportant", wt.DWORD)]

    bi = _BIH()
    bi.biSize = ctypes.sizeof(_BIH)
    bi.biWidth, bi.biHeight = w, -h
    bi.biPlanes, bi.biBitCount, bi.biCompression = 1, 32, 0
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), 0)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(hwnd, hdc)
    return Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")


# ===== 人格卡搬家验收（DFY_PERSONATEST=1）=====
# 预设有 5 段长文案、按钮文案带全角标点、气泡带 emoji——全部逐字比，不靠肉眼。


# 上下文面板外观截图（DFY_CTXPANELSHOT=1）：真开一次面板再抓。


def _llmdown_half_server(port=11499):
    """假模型服务：吐两帧正文，然后 RST 断连（不发 done 帧）。

    模拟「模型说着说着网断了」，这才是能验「半句话有没有被保住」的场景；
    单纯连不上（11499 拒连）只验得到错误提示。
    """
    import socket as _sk
    import struct as _st
    import threading as _th
    srv = _sk.socket(_sk.AF_INET, _sk.SOCK_STREAM)
    srv.setsockopt(_sk.SOL_SOCKET, _sk.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(8)

    def _loop():
        while True:
            try:
                c, _a = srv.accept()
            except Exception:
                return
            try:
                c.recv(65536)
                frames = ('{"message":{"content":"这是半句"}}\n'
                          '{"message":{"content":"话，然后网断了"}}\n').encode("utf-8")
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n"
                          b"Connection: close\r\n\r\n" + frames)
                time.sleep(0.2)
                c.setsockopt(_sk.SOL_SOCKET, _sk.SO_LINGER, _st.pack("ii", 1, 0))
                c.close()                                  # RST：不给 done，直接断
            except Exception:
                try:
                    c.close()
                except Exception:
                    pass

    _th.Thread(target=_loop, daemon=True).start()
    return srv





# 主界面 QQ 检测框外观截图（DFY_QQPANELSHOT=1）：真开一次面板再抓。


# ===== 工具审批策略 UI 验收（DFY_TOOLPOLICYTEST=1）=====
# 验证三件事：两条 switchTab 路径（模块优先 / 老代码回退）都能把策略读进 select；
# 改 select 触发 saveToolPolicy() 后 tools_policy.json 真的变了；再切回 auto 能复原。





# ===== hub 插件开关页截图（DFY_HUBSWITCHSHOT=1）=====










# 第二段：真的跑 send()，模块路径与老路径各发一次「现在几点」，再试一次 busy 拦截。




# ── 验收探针外置（A 包）─────────────────────────────────────────────
# 68 个 _run_* 探针 + 61 个 _*_JS 前端夹具（约 7.8 千行）已搬到 tests/probes/，
# 按主题分文件；这里只把名字 exec 回本模块命名空间，调用方式与行为都不变。
# 硬规矩：生产文件不再新增 def _run_*，新探针一律写进 tests/probes/。
import dfy_probes as _dfy_probes
_dfy_probes.load(globals())


if os.environ.get("DFY_SELFTEST") == "1" or os.environ.get("DFY_MARKETTEST") == "1":
    _run_selftest()


# 无头验收：跑一遍真实 agent_send（含流式推送），结果落 cache\_agenttest.json 后退出。
if os.environ.get("DFY_AGENTTEST") == "1":
    _run_agenttest()

# 界面级验收：走真实 send()，确认它切到了后端循环、工具行和回答都画出来了。
if os.environ.get("DFY_UISENDTEST") == "1":
    _run_uisendtest()

# 设置面板验收：打开「工具审计」页，确认列表有内容并截图。
if os.environ.get("DFY_AUDITPANEL") == "1":
    _run_auditpanel()

# 渲染搬家验收：模块画的 vs 老代码画的，逐字节比 innerHTML。
if os.environ.get("DFY_RENDERTEST") == "1":
    _run_rendertest()

# 提示词组装验收：假 api 跑一遍，看段落齐不齐、回调有没有被调。
if os.environ.get("DFY_PROMPTTEST") == "1":
    _run_prompttest()

# 历史裁剪验收：同一组 fixture，模块与老实现逐字节比。
if os.environ.get("DFY_HISTTEST") == "1":
    _run_histtest()

# 附件处理验收：图片/文本分流、看不了图时拦下、base64 读图，模块与老逻辑逐条比对。
if os.environ.get("DFY_ATTACHTEST") == "1":
    _run_attachtest()

# DSH 聊天验收：消息 DOM / 侧栏列表 / 流解析。
if os.environ.get("DFY_DFCHATTEST") == "1":
    _run_dfchattest()

# DSH 界面验收：进模式、点会话、看画出来没有。
if os.environ.get("DFY_DSHUITEST") == "1":
    _run_dshuitest()

# 插件页 / 市场页验收。
if os.environ.get("DFY_PLUGINSTEST") == "1":
    _run_plugintest()

# "写插件"页验收。
if os.environ.get("DFY_FORGETEST") == "1":
    _run_forgetest()

# 上下文用量验收。
if os.environ.get("DFY_CTXTEST") == "1":
    _run_ctxtest()

# 请求体组装验收。
if os.environ.get("DFY_REQUESTTEST") == "1":
    _run_requesttest()

# 插件中心列表/市场验收（老 vs 模块逐字比 HTML）。
if os.environ.get("DFY_HUBLISTTEST") == "1":
    _run_hublisttest()

# send() 收尾验收。
if os.environ.get("DFY_FINISHTEST") == "1":
    _run_finishtest()

# 后端 agent 事件验收。
if os.environ.get("DFY_AGENTEVTEST") == "1":
    _run_agentevtest()

# 传输层（rawOnce / 策略同步）验收。
if os.environ.get("DFY_TRANSPORTTEST") == "1":
    _run_transporttest()

# 模型层（检测 / 下拉 / 徽标 / 切换）验收。
if os.environ.get("DFY_MODELTEST") == "1":
    _run_modeltest()

# 设置页外壳（页签 / 主题 / 读回开关）验收。
if os.environ.get("DFY_SETTINGSTEST") == "1":
    _run_settingstest()

# 云端渠道（预设 / 校验 / 清单合并 / 保存切换 / 生效计划）验收。
if os.environ.get("DFY_CLOUDTEST") == "1":
    _run_cloudtest()

# 两个老 bug 的修复（_catZh 分类池 / max_steps 提示叠加）。
if os.environ.get("DFY_BUGFIXTEST") == "1":
    _run_bugfixtest()

# send() 纯决策层。
if os.environ.get("DFY_SENDPLANTEST") == "1":
    _run_sendplantest()

# 工具审批策略 UI（三档 select 读写 tools_policy.json）。
if os.environ.get("DFY_TOOLPOLICYTEST") == "1":
    _run_toolpolicytest()

# 审计面板 / 策略取数搬家：老代码与模块逐字对拍。
if os.environ.get("DFY_AUDITTEST") == "1":
    _run_audittest()

# 审计页外观截图。
if os.environ.get("DFY_AUDITSHOT") == "1":
    _run_auditshot()

# 人格卡搬家：预设/文案逐字 + 设置读写顺序。
if os.environ.get("DFY_PERSONATEST") == "1":
    _run_personatest()

# 人格卡外观截图。
if os.environ.get("DFY_PERSONASHOT") == "1":
    _run_personashot()

# 设置小项 + 联网状态文案。
if os.environ.get("DFY_SETTINGTEST") == "1":
    _run_settingtest()

# 会话列表过滤 / 分组 / 每项 HTML。
if os.environ.get("DFY_CHATLISTTEST") == "1":
    _run_chatlisttest()

# 深度思考：漏思考链判定 + 按钮外观 + 切换文案。
if os.environ.get("DFY_DEEPTHINKTEST") == "1":
    _run_deepthinktest()

# 工作模式循环：每步文案 / 确认框 / 动作 api 参数。
if os.environ.get("DFY_AGENTLOOPLIVE") == "1":
    _run_agentlooplive()
if os.environ.get("DFY_AGENTSENDLIVE") == "1":
    _run_agentsendlive()
if os.environ.get("DFY_AGENTLOOPTEST") == "1":
    _run_agentlooptest()

# 上下文面板：档位收敛 / 提示文案 / 面板 HTML。
if os.environ.get("DFY_CTXPANELTEST") == "1":
    _run_ctxpaneltest()

# 上下文面板外观截图。
if os.environ.get("DFY_CTXPANELSHOT") == "1":
    _run_ctxpanelshot()

# 卸模型/预热请求体 + 能力探测判据与缓存。
if os.environ.get("DFY_MODELPROBETEST") == "1":
    _run_modelprobetest()

# 鱼塘鲸鱼页：四个 toast + 扫描/私信渲染计划。
if os.environ.get("DFY_HUBWHALETEST") == "1":
    _run_hubwhaletest()

# 心情页 + B站鱼塘：toast / 进度 / 二维码 / 登录检查。
if os.environ.get("DFY_HUBBILIACTTEST") == "1":
    _run_hubbiliacttest()

# 主动搭话 / 灵魂记忆 / 深度思考 / 知识搜索。
if os.environ.get("DFY_HUBSOULTEST") == "1":
    _run_hubsoultest()

# QQ 对话页 / DSH 转接口 / 语音 / 市场状态。
if os.environ.get("DFY_HUBQQACTTEST") == "1":
    _run_hubqqacttest()

# QQ 一键启动 / 扫码状态机。
if os.environ.get("DFY_QQLAUNCHTEST") == "1":
    _run_qqlaunchtest()

# 主界面 QQ 检测框。
if os.environ.get("DFY_QQPANELTEST") == "1":
    _run_qqpaneltest()

# 主界面 QQ 检测框：真开一次截图。
if os.environ.get("DFY_QQPANELSHOT") == "1":
    _run_qqpanelshot()

# 插件开关页 + 左侧停靠栏。
if os.environ.get("DFY_DOCKTEST") == "1":
    _run_docktest()

# 引擎准备条。
if os.environ.get("DFY_ENGINETEST") == "1":
    _run_enginetest()

if os.environ.get("DFY_SENDTRACETEST") == "1":
    _run_sendtracetest()

if os.environ.get("DFY_SENDTRAILSHOT") == "1":
    _run_sendtrailshot()
if os.environ.get("DFY_VOICETEST") == "1":
    _run_voicetest()


# 通用一次性查询（只读）。
if os.environ.get("DFY_SENDMOCK") == "1":
    _run_sendmock()
if os.environ.get("DFY_VERIFY") == "1":
    _run_verifyjs()
if os.environ.get("DFY_EVALJS") == "1":
    _run_evaljs()

# hub 插件开关页截图。
if os.environ.get("DFY_HUBSWITCHSHOT") == "1":
    _run_hubswitchshot()

# hub 插件开关页（外壳 + 行模板）。
if os.environ.get("DFY_HUBSWITCHTEST") == "1":
    _run_hubswitchtest()

# hub 五个小页截图。
if os.environ.get("DFY_HUBPAGESSHOT") == "1":
    _run_hubpagesshot()

# hub 五个小页外壳（老模板 vs 模块）。
if os.environ.get("DFY_HUBPAGESTEST") == "1":
    _run_hubpagestest()

# hub B站两页截图。
if os.environ.get("DFY_HUBBILISHOT") == "1":
    _run_hubbilishot()

# hub B站两页外壳（老模板 vs 模块）。
if os.environ.get("DFY_HUBBILITEST") == "1":
    _run_hubbilitest()

# hub 直播页截图。
if os.environ.get("DFY_HUBLIVESHOT") == "1":
    _run_hubliveshot()

# hub 直播页外壳与状态文案（老模板 vs 模块）。
if os.environ.get("DFY_HUBLIVETEST") == "1":
    _run_hublivetest()

# 后端不可用时界面怎么收场（真发一句，断言半句话+错误+pending 放掉）。
if os.environ.get("DFY_LLMDOWN") in ("1", "refuse", "half"):
    _run_llmdown()

# 四个推送通道各推一次，验计数与真实执行。
if os.environ.get("DFY_PUSHAUDIT") == "1":
    _run_pushaudit()

# 真机卡片「依据」端到端：真模型调一次 read_file，读聊天流里那张卡片的状态字
if os.environ.get("DFY_CARDLIVE") == "1":
    _run_cardlive()

# 发送入口路由（判空/判忙 / 纯时间问题 / 联网搜索 / 正常聊天）。
if os.environ.get("DFY_SENDTEST") == "1":
    _run_sendtest()

# hub QQ 对话页界面截图。
if os.environ.get("DFY_HUBQQSHOT") == "1":
    _run_hubqqshot()

# hub 大厅 QQ 对话页 / QQ 空间页外壳（老模板 vs 模块，逐字比对）。
if os.environ.get("DFY_HUBQQTEST") == "1":
    _run_hubqqtest()

# 云端模型卡片渲染验收（老函数 vs 模块，逐字比对 innerHTML）。
if os.environ.get("DFY_CLOUDROWTEST") == "1":
    _run_cloudrowtest()

# 云端页界面验收：打开设置 →「云端模型」页并截图。
if os.environ.get("DFY_CLOUDSHOT") == "1":
    _run_cloudshot()

# 云端模式在开机自启时，代理窗口可能根本没被拉起（以前只在"保存配置"那一刻启动），
# 结果整个程序一个请求都发不出去，还看起来像退不回本地。启动时补一次，后台线程不拖界面。
try:
    if api_base.enabled():
        threading.Thread(target=_ensure_proxy, daemon=True).start()
except Exception:
    pass

# Git 更新：后台线程延迟 10 秒做首次检测，之后每 30 分钟复查；
# 默认只提示不安装，自动安装要在设置里单独打开（且工作区干净才执行）。
try:
    if str(load_setting("autoCheck") or "1") != "0":
        threading.Thread(target=auto_update_loop, daemon=True, name="git-update").start()
except Exception:
    pass

# QQ 桥接自启：设置里 qq_autostart=1 时随主程序一起起来（内嵌线程，跟着本进程活）
def _qq_boot():
    """开机就绪：起桥接；如果机器上一个 QQ 都没开，顺手把机器人 QQ 拉起来。"""
    try:
        r = qq_start("onebot")
    except Exception as e:
        r = {"ok": False, "error": str(e)}
    try:
        if str(load_setting("qq_autostart") or "0") not in ("1", "true", "True"):
            return
        import time as _t

        _t.sleep(2)
        import qq_launcher
        # 已经登录就不用管；有 QQ 在跑（大概率是你自己的）也绝不擅自杀
        try:
            cur = _QQ.status() if _QQ else {}
        except Exception:
            cur = {}
        if cur.get("logged_in"):
            return
        if qq_launcher.qq_running():
            print("[QQ] 机器上已有 QQ 在运行，跳过自动拉起（避免关掉你自己的号）")
            return
        print("[QQ] 没有 QQ 在运行，自动拉起机器人实例…")
        qq_launcher.launch(qq_launcher.cfg_from(load_setting), kill_all=True)
    except Exception as e:
        print("[QQ] 自动拉起失败：%r" % e)


try:
    if str(load_setting("qq_autostart") or "0") in ("1", "true", "True"):
        threading.Thread(target=_qq_boot, daemon=True, name="qq-autostart").start()
except Exception:
    pass

# 空间定时发说说：线程里每轮都重读配置，界面上开关改了立刻生效
try:
    import dfy_qzone as _qzone
    _qzone.start_scheduler()
    print("[Qzone] 定时器已启动")
except Exception as _e:
    import traceback as _tb
    try:
        with open(r"D:\大肥鱼缓存\qzone.log", "a", encoding="utf-8") as _f:
            _f.write("[%s][ERROR] 定时器启动失败：%r\n%s\n" % (
                time.strftime("%H:%M:%S"), _e, _tb.format_exc()))
    except Exception:
        pass
    print("[Qzone] 定时器启动失败：%r" % _e)

# 内存看护：模型进程提优先级、浏览器降级，内存紧张时修剪浏览器工作集，
# 优先保证大肥鱼（35B 模型）不换页、思维在线
try:
    import dfy_mem_guard as _guard
    _guard.start(interval=60, min_avail_gb=8.0)
    print("[MemGuard] 内存看护已启动")
except Exception as _e:
    print("[MemGuard] 启动失败：%r" % _e)

# DeepBuddy：开大肥鱼AI 的时候把它也带起来（已经在跑就不重复起）。
# 它是一整套 Agent 执行层（工具集 + 危险命令确认门 + 后台进程），
# QQ 那边要用它的能力，所以两件事一起做：拉起窗口、预热模块。
def _boot_buddy():
    try:
        import dfy_buddy
        r = dfy_buddy.launch()
        print("[DeepBuddy] %s" % r)
        dfy_buddy.module()
    except Exception as _e:
        print("[DeepBuddy] 启动失败：%r" % _e)


try:
    threading.Thread(target=_boot_buddy, daemon=True, name="deepbuddy").start()
except Exception:
    pass

# DSH 插件转接口：后台把兼容宿主拉起来（不阻塞界面）。
# 宿主是 D:/大肥鱼AI/dsh_host/host.mjs，负责加载 DSH 插件并把
# 「插件注入的提示词 + 注册的工具」开成 HTTP 给机器人和界面用。
def _boot_dsh_host():
    try:
        import dfy_dsh
        if not dfy_dsh.enabled():
            print("[DSH] 转接口已在设置里关闭")
            return
        r = dfy_dsh.ensure()
        print("[DSH] 宿主：%s" % r)
    except Exception as _e:
        print("[DSH] 启动失败：%r" % _e)


try:
    threading.Thread(target=_boot_dsh_host, daemon=True, name="dsh-host").start()
except Exception:
    pass

# 定时任务：后台 tick 线程，到点把 prompt 丢给 agent 跑（数据在 <DATA>/cron_jobs.json）
try:
    threading.Thread(target=_boot_cron, daemon=True, name="cron-boot").start()
except Exception:
    pass

# 本机小模型服务（8081 轻量对话 / 8082 向量）：CPU 跑，不占显存，没起就拉起来
def _boot_small_models():
    try:
        import dfy_smallsvc
        got = dfy_smallsvc.ensure(log_dir=os.path.join(os.environ.get("DFY_CACHE_DIR") or r"G:\dafeiyu\cache"))
        print("[小模型] 新起：%s；状态：%s" % (got or "无", dfy_smallsvc.status()))
    except Exception as _e:
        print("[小模型] 启动失败：%r" % (_e,))


try:
    threading.Thread(target=_boot_small_models, daemon=True, name="small-models").start()
except Exception:
    pass

# 工作区采样中转（11437 → 8090）：DSH 内核不传 temperature，这里补齐
# 重启时旧进程的 socket 可能还没释放，第一次 bind 会失败；放到后台线程里重试，
# 别让一次时序问题把整个工作区的模型通道搞死。
def _boot_sampling_proxy():
    _cache = os.path.join(os.environ.get("DFY_CACHE_DIR") or r"G:\dafeiyu\cache")
    for _i in range(8):
        try:
            import dfy_sampling_proxy as _smp
            got = _smp.ensure(log_dir=_cache)
            print("[采样中转] %s：%s" % ("新起" if got else "已在跑", _smp.LISTEN))
            if _smp.port_up():
                return
        except Exception as _e:
            print("[采样中转] 第 %d 次失败：%r" % (_i + 1, _e))
        time.sleep(2)

try:
    threading.Thread(target=_boot_sampling_proxy, daemon=True, name="sampling-proxy").start()
except Exception:
    pass

# 工作内核只读记忆检索端点（11439）：DSH 插件经 HTTP 回连这里主动翻记忆，
# 不挂回 OV 全量 MCP。检索函数直接注入本进程的 memory_search（向量排序+字面兜底）。
def _boot_mem_api():
    for _i in range(6):
        try:
            import dfy_mem_api as _memapi
            got = _memapi.ensure(search_fn=memory_search, add_fn=_olivia_memory_add,
                                  mood_fn=_olivia_mood_extras)
            print("[记忆端点] %s：%s" % ("新起" if got else "已在跑", _memapi.LISTEN))
            if _memapi.port_up():
                return
        except Exception as _e:
            print("[记忆端点] 第 %d 次失败：%r" % (_i + 1, _e))
        time.sleep(2)

try:
    threading.Thread(target=_boot_mem_api, daemon=True, name="mem-api").start()
except Exception:
    pass

# 托盘：点关闭不退出，缩到系统托盘；真要退从托盘菜单选「退出」
try:
    import dfy_tray
    dfy_tray.install(window, icon_path)
    print("[托盘] 已挂载")
except Exception as _e:
    print("[托盘] 挂载失败：%r" % _e)

# http_server=True：把本地页面用 127.0.0.1 上的内置服务发出去（见上方注释）。
# 万一端口/服务出问题，退回原来的起法，保证界面一定打得开。
_fallback_file = "file:///" + html_path.replace(os.sep, "/")
try:
    webview.start(http_server=True, storage_path=os.environ.get("DFY_WV2_PROFILE") or "D:\\大肥鱼缓存\\wv2_profile")
except Exception as _e:
    print("[webview] http 模式启动失败，回退 file://：%r" % (_e,))
    try:
        window.load_url(_fallback_file)
    except Exception:
        pass
    webview.start(storage_path=os.environ.get("DFY_WV2_PROFILE") or "D:\\大肥鱼缓存\\wv2_profile")
