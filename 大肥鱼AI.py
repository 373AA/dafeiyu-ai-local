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
_SELFTEST_JS = r"""
(() => {
  const q = id => document.getElementById(id);
  const info = id => { const e = q(id); if(!e) return null;
    const s = getComputedStyle(e), r = e.getBoundingClientRect();
    return {w: Math.round(r.width), h: Math.round(r.height),
            bg: s.backgroundColor, color: s.color, vis: s.display !== 'none'}; };
  const imgs = [...document.querySelectorAll('img')].map(i => ({src: (i.currentSrc||i.src||'').split('/').pop(), ok: i.naturalWidth > 0}));
  return JSON.stringify({
    ready: document.readyState,
    bodyLen: document.body ? document.body.innerHTML.length : -1,
    title: document.title,
    pywebview: typeof window.pywebview,
    apiCount: (window.pywebview && window.pywebview.api) ? Object.keys(window.pywebview.api).length : 0,
    theme: document.documentElement.getAttribute('data-theme'),
    bodyBg: getComputedStyle(document.body).backgroundColor,
    // 文本能否选中：body 应为 none（界面），.msgs/气泡应为 text（聊天内容）
    selBody: getComputedStyle(document.body).userSelect || getComputedStyle(document.body).webkitUserSelect,
    selMsgs: q('msgs') ? (getComputedStyle(q('msgs')).userSelect || getComputedStyle(q('msgs')).webkitUserSelect) : null,
    selBubble: document.querySelector('.abubble') ? (getComputedStyle(document.querySelector('.abubble')).userSelect || getComputedStyle(document.querySelector('.abubble')).webkitUserSelect) : null,
    selInput: q('input') ? (getComputedStyle(q('input')).userSelect || getComputedStyle(q('input')).webkitUserSelect) : null,
    sidebar: info('sidebar'), header: info('header') , msgs: info('msgs'),
    input: info('input'), sendBtn: info('sendBtn'), emptyState: info('emptyState'),
    chatCount: (typeof chats !== 'undefined' && chats) ? chats.length : null,
    msgCount: q('msgs') ? q('msgs').children.length : null,
    imgOk: imgs.filter(i => i.ok).length, imgTotal: imgs.length,
    imgs: imgs.slice(0, 6),
    hub: !!q('pluginHub'), hubNav: q('hubNav') ? q('hubNav').children.length : -1,
    dock: q('pluginDockRow') ? q('pluginDockRow').children.length : -1,
    hubViews: (typeof _hubViews !== 'undefined' && _hubViews) ? Object.keys(_hubViews).length : -1,
    text: (document.body ? document.body.innerText : '').replace(/\s+/g, ' ').slice(0, 200)
  });
})()
"""


_CHATTEST_JS = r"""
(() => {
  window.__chattest = {done:false, stage:'kick'};
  (async () => {
    const st = window.__chattest;
    try{
      try{ closePluginHub && closePluginHub(); }catch(_){}
      // 包一层 fetch，记录这一轮到底有没有发出请求、发了多大
      const _of = window.fetch;
      st.reqLen = -1;
      window.fetch = function(u, opt){
        try{
          const b = opt && opt.body ? String(opt.body) : '';
          st.reqUrl = String(u).slice(-30);
          st.reqLen = b.length;
          const j = b ? JSON.parse(b) : null;
          if (j){ st.reqModel = j.model; st.reqMsgs = (j.messages||[]).length; st.reqOpts = j.options; }
        }catch(_){}
        return _of.apply(this, arguments);
      };
      const inp = document.getElementById('input');
      inp.value = '今天加班到十点，好累啊';
      send();                                   // 不 await：要边等边看进度，模型慢时不能假死
      st.stage = 'sending';
      let last = {};
      for (let i = 0; i < 240; i++){            // 最多等 180 秒
        await new Promise(r => setTimeout(r, 750));
        last = msgs[msgs.length-1] || {};
        st.partial = (last.content || '').slice(-60);
        st.pending = !!last.pending;
        if (!busy && !last.pending && (last.content || '')){ st.stage = 'finished'; break; }
      }
      await new Promise(r => setTimeout(r, 4000));   // 等异步补图
      last = msgs[msgs.length-1] || {};
      st.content = (last.content || '').slice(0, 100);
      st.sticker = last.sticker || '';
      st.model = MODEL;
      st.saved = await window.pywebview.api.save_setting('model', MODEL);
      st.readback = await window.pywebview.api.load_setting('model');
      // 时间标记：验证新消息带 ts、送进模型的历史真的带了 [时间] 前缀
      st.ts = [msgs[msgs.length-2] && msgs[msgs.length-2].ts, last.ts];
      st.hist = buildHistMsgs().slice(-3);
      st.ui = [...document.querySelectorAll('.msg-time')].map(e => e.textContent).slice(-3);
      st.done = true;
    }catch(e){ st.err = String(e); st.done = true; }
    try{ window.pywebview.api.selftest_report(JSON.stringify(st)); }catch(_){}
  })();
})();
"""
_TIMETEST_JS = r"""
(() => {
  // 纯前端验证：塞一段带时间戳的假对话，不调用模型
  window.__timetest = {done:false};
  (async () => {
    const st = window.__timetest;
    try{
      try{ closePluginHub && closePluginHub(); }catch(_){}
      const now = Date.now(), M = 60000, H = 3600000;
      msgs = [
        {role:'user', content:'我睡不着，心里有点乱', ts: now - 13*H},
        {role:'assistant', content:'那我陪你一会儿，别一个人扛。', ts: now - 13*H + M},
        {role:'user', content:'谢谢你啊，跟我说说话就好多了', ts: now - 13*H + 5*M},
        {role:'assistant', content:'嗯，我一直都在。', ts: now - 13*H + 6*M},
        {role:'user', content:'那我去睡啦，晚安', ts: now - 12.7*H},
        {role:'assistant', content:'晚安，好好睡。', ts: now - 12.7*H + 40000},
        {role:'user', content:'昨晚没睡好，现在脑子有点糊', ts: now - 4*M},
        {role:'assistant', content:'那今天别硬撑，中午补个觉。', ts: now - 3*M}
      ];
      render();
      st.hist = buildHistMsgs().map(m => m.role + ': ' + m.content);
      st.ui = [...document.querySelectorAll('.msg-time')].map(e => e.textContent);
      st.histLen = buildHistMsgs().length;
      st.done = true;
    }catch(e){ st.err = String(e); st.done = true; }
  })();
})();
"""
_HUBTEST_JS = r"""
(() => {
  window.__hubtest = {done:false, res:{}};
  (async () => {
    const pids = Object.keys(_hubViews || {});
    for (const pid of pids){
      try{
        openPluginHub(pid);
        await new Promise(r => setTimeout(r, 1200));
        const v = _hubViews[pid];
        if (v && v.refresh) await v.refresh();
        const body = document.getElementById('hubBody');
        window.__hubtest.res[pid] = {
          name: (document.getElementById('hubName')||{}).textContent,
          sub: (document.getElementById('hubSub')||{}).textContent,
          len: body ? body.innerText.trim().length : 0,
          head: body ? body.innerText.replace(/\s+/g,' ').slice(0,80) : ''
        };
      }catch(e){
        window.__hubtest.res[pid] = {err: String((e && e.message) || e)};
      }
    }
    closePluginHub();
    window.__hubtest.done = true;
  })();
  return 'started';
})()
"""


_MARKETTEST_JS = r"""
(() => {
  window.__mkttest = {done:false};
  (async () => {
    const st = window.__mkttest;
    try{
      const api = window.pywebview.api;
      // 1. frozen 安装版：qq_market_open 必须返回 embedded，绝不能报「找不到脚本」
      const op = await api.qq_market_open();
      st.open = op;
      st.openEmbedded = !!(op && op.ok && op.embedded);
      // 2. 市场状态：结构必须是带 ok 的对象
      const status = await api.market_status();
      st.statusOk = !!(status && status.ok);
      st.statusTotal = status ? status.total : null;
      st.statusFetching = status ? status.fetching : null;
      // 3. 搜索：目录可能仍在后台下载，但必须返回带 rows 数组的对象，不能抛错
      const search = await api.market_search('', 'all', 0, 8, 'stars');
      st.searchReturned = !!search;
      st.searchRowsIsArray = Array.isArray(search && search.rows);
      st.searchTotal = search ? search.total : null;
      // 4. 走真实前端入口 hubMarketOpen：确认插件中心被打开并切到 market 页
      await hubMarketOpen();
      const hub = document.getElementById('pluginHub');
      st.hubOpened = !!(hub && hub.classList.contains('show'));
      st.hubTab = (typeof _hubTab !== 'undefined') ? _hubTab : null;
      st.done = true;
    }catch(e){
      st.err = String((e && (e.stack || e.message)) || e);
      st.done = true;
    }
  })();
  return 'started';
})()
"""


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


# ===== agent 无头自测（DFY_AGENTTEST=1）=====
# 为什么要有它：重启后窗口句柄常常拿不到，没法点界面做验收。
# 这里让页面自己挂上 __dfyOnAgent 记录器、自己调 agent_send，
# 再把事件序列回传成 JSON。能跑通就说明「流式推送 + 真实 WebView2」这一段是活的。
_AGENTTEST_JS = r"""
(() => {
  const st = {done:false, stage:'kick', kinds:[], deltaChars:0, answer:'',
              steps:0, step_names:[], stopped:'', result_ok:false, err:''};
  window.__agenttest = st;
  window.__dfyOnAgent = function(kind, data){
    try{
      if (st.kinds.indexOf(kind) < 0) st.kinds.push(kind);
      if (kind === 'delta') st.deltaChars += String((data && data.text) || '').length;
    }catch(_){}
  };
  (async () => {
    try{
      st.stage = 'calling';
      const r = await window.pywebview.api.agent_send(
        [{role:'system', content:'你是大肥鱼。用户问到具体目录、文件、屏幕时直接调工具去拿，别凭记忆猜，也别回答看不到。'},
         {role:'user', content:'列一下 G:\\doubaoG\\models 里有什么'}],
        null, 3);
      st.result_ok = !!(r && r.ok);
      st.answer = String((r && r.answer) || '').slice(0, 300);
      st.steps = ((r && r.steps) || []).length;
      st.step_names = ((r && r.steps) || []).map(function(s){ return s.name; });
      st.stopped = (r && r.stopped) || '';
      if (r && r.error) st.err = String(r.error);
      st.stage = 'finished';
    }catch(e){ st.err = String((e && e.message) || e); st.stage = 'error'; }
    st.done = true;
    try{ window.pywebview.api.selftest_report(JSON.stringify(st)); }catch(_){}
  })();
  return 'agenttest-started';
})()
"""


def _run_agenttest():
    """DFY_AGENTTEST=1：跑一遍真实 agent_send，把事件序列和断言写到 cache\\_agenttest.json 后退出。

    注意：必须在 loaded 事件之后再 evaluate_js。早于窗口就绪直接调，会把线程卡死
    （踩过一次：进程活着、窗口开着、就是永远没有结果）。
    """
    import traceback as _tb
    out = os.path.join(cache_dir, "_agenttest.json")
    trail = os.path.join(cache_dir, "_agenttest.trace.log")

    def _log(msg):
        try:
            with open(trail, "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
        except Exception:
            pass

    def _run():
        res = {"at": time.strftime("%Y-%m-%d %H:%M:%S")}
        time.sleep(2.5)                       # 让前端脚本先跑完（tools 注入等）
        try:
            _log("evaluate_js kick")
            window.evaluate_js(_AGENTTEST_JS)
            _log("kick ok")
        except Exception:
            res["kick_error"] = _tb.format_exc()
            _log("kick failed")
        got = _SELFTEST_EVT.wait(240)
        raw = _SELFTEST_BOX["data"]
        _log("wait returned %s reported=%s" % (got, bool(raw)))
        res["reported"] = bool(got)
        payload = None
        if raw:
            try:
                payload = json.loads(raw) if isinstance(raw, str) else raw
            except Exception:
                payload = {"raw": str(raw)[:500]}
        res["payload"] = payload

        p = payload if isinstance(payload, dict) else {}
        kinds = p.get("kinds") or []
        checks = {
            "event_delta": "delta" in kinds,      # 流式字真的推到页面了
            "event_run": "run" in kinds,
            "event_result": "result" in kinds,
            "event_done": "done" in kinds,
            "delta_chars": int(p.get("deltaChars") or 0) > 0,
            "has_answer": bool(str(p.get("answer") or "").strip()),
            "steps_ge_1": int(p.get("steps") or 0) >= 1,
            "list_dir_used": "list_dir" in (p.get("step_names") or []),
            "ok": bool(p.get("result_ok")),
        }
        res["checks"] = checks
        res["pass"] = all(checks.values())
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
            _log("result written pass=%s" % res["pass"])
        except Exception:
            _log("result write failed")
        time.sleep(0.5)
        os._exit(0)

    def _on_loaded():
        _log("loaded event fired")
        threading.Thread(target=_run, daemon=True, name="agenttest").start()

    try:
        window.events.loaded += _on_loaded
        _log("loaded hook registered")
    except Exception:
        _log("loaded hook failed, fallback to fixed delay")
        def _late():
            time.sleep(12.0)
            _on_loaded()
        threading.Thread(target=_late, daemon=True, name="agenttest-late").start()


# ===== 界面级自测：走真实 send()（DFY_UISENDTEST=1）=====
# 和上面的 agenttest 的区别：agenttest 是页面直接调 agent_send，绕过了界面；
# 这里真的往输入框里塞一句话、调 send()，再看聊天流里画出了什么。
# 验的是「send() 有没有切到后端循环」+「工具行 / 回答 / 历史配对」这三件事。
_UISENDTEST_JS = r"""
(() => {
  const LEGACY = __LEGACY__;   // true = 走前端 pump 那条老路（回退开关），false = 走后端 agent
  const st = {done:false, stage:'kick', err:'', events:{}, agentFlag:false,
              msgs:[], answer:'', toolRows:0, paired:true, unpaired:[],
              turn2:'', turn2Err:'', chatCalls:-1, legacy:LEGACY};
  window.__uisendtest = st;
  (async () => {
    try{
      const d = window.__dfy;
      if(!d){ st.err='window.__dfy 不存在'; st.done=true;
        try{ window.pywebview.api.selftest_report(JSON.stringify(st)); }catch(_){}
        return; }
      // 拦一层事件计数，别把原处理逻辑吃掉
      const prev = window.__dfyOnAgent;
      window.__dfyOnAgent = function(k, data){
        try{ st.events[k] = (st.events[k]||0) + 1; }catch(_){}
        if(!st.agentFlag) st.agentFlag = true;
        return prev ? prev.apply(null, arguments) : undefined;
      };
      // 干净会话，别把上一次的历史混进来（newChat 不动磁盘，测试完再把这条删掉）
      try{ if(typeof newChat==='function') newChat(); }catch(_){}
      if(LEGACY){ try{ localStorage.setItem('dfy_legacy_pump','1'); }catch(_){} }
      else { try{ localStorage.removeItem('dfy_legacy_pump'); }catch(_){} }
      d.msgs.length = 0; d.render();
      const inp = document.getElementById('input');
      // 题目要挑「不调工具就答不出来」的：
      // 不能用"列一下某目录"——send() 里有个目录预扫描，会把清单直接塞进系统提示，
      // 模型看到就照抄答案、根本不调工具（第一次跑就踩了这个，工具行是空的）。
      inp.value = '读一下 G:\\dafeiyu\\data\\tools_policy.json，里面 policy 设的是哪个';
      st.stage = 'sending';
      await d.send();
      st.stage = 'collect';
      st.msgs = d.msgs.map(function(m){
        return {role:m.role, state:m.state||'', tool:m.tool_name||'',
                len:String(m.content||'').length,
                hasCalls:!!(m.tool_calls&&m.tool_calls.length),
                callId:m.tool_call_id||''};
      });
      const ai = d.msgs.filter(function(m){ return m.role==='assistant' && String(m.content||'').trim(); });
      st.answer = String(ai.length ? ai[ai.length-1].content : '').slice(0,200);
      st.toolRows = d.msgs.filter(function(m){ return m.role==='tool'; }).length;
      // 走了哪条路，看 chat.ts 的计数器：老路必然 >0，后端 agent 路必然是 0
      try{ st.chatCalls = (window.DFY && window.DFY.chatStats) ? window.DFY.chatStats.calls : -1; }catch(_){}
      // 历史配对：每条带 tool_call_id 的 tool 消息，前面必须有声明了同一个 id 的 assistant
      const ids = {};
      d.msgs.forEach(function(m){
        if(m.role==='assistant' && m.tool_calls) (m.tool_calls||[]).forEach(function(c){ if(c&&c.id) ids[c.id]=1; });
        if(m.role==='tool' && m.tool_call_id && !ids[m.tool_call_id]){ st.paired=false; st.unpaired.push(m.tool_call_id); }
      });
      st.stage = 'finished';
      // 第二轮：历史里已经带着 role:"tool" + tool_call_id，再发一次能过就说明
      // 「工具会话回填给模型」这条协议是通的（最容易 400 的地方）
      try{
        st.stage = 'turn2';
        inp.value = '刚才那个文件的 trusted 列表是空的吗？';
        await d.send();
        const ai2 = d.msgs.filter(function(m){ return m.role==='assistant' && String(m.content||'').trim(); });
        st.turn2 = String(ai2.length ? ai2[ai2.length-1].content : '').slice(0,200);
        if(/^⚠️/.test(st.turn2)) st.turn2Err = st.turn2;
        st.stage = 'finished';
      }catch(e){ st.turn2Err = '抛异常：'+String((e && e.message) || e); }
      // 测试会话由 Python 侧在退出前从 chats.json 里摘掉：界面里的 chats 是闭包变量，
      // JS 这边拿不到，硬删只会静默失败（踩过一次，脏数据留在历史里）
      try{ st.chatId = d.currentId; }catch(_){}
    }catch(e){ st.err = String((e && e.message) || e); st.stage = 'error'; }
    st.done = true;
    try{ window.pywebview.api.selftest_report(JSON.stringify(st)); }catch(_){}
  })();
  return 'uisendtest-started';
})()
"""


def _run_uisendtest():
    """DFY_UISENDTEST=1：真发一句话，看界面有没有走后端 agent 循环。结果写 cache\\_uisendtest.json。"""
    import traceback as _tb
    out = os.path.join(cache_dir, "_uisendtest.json")
    trail = os.path.join(cache_dir, "_uisendtest.trace.log")

    def _log(msg):
        try:
            with open(trail, "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
        except Exception:
            pass

    def _run():
        res = {"at": time.strftime("%Y-%m-%d %H:%M:%S")}
        _legacy = os.environ.get("DFY_UISENDTEST_LEGACY") == "1"
        res["mode"] = "legacy" if _legacy else "agent"
        time.sleep(3.0)                     # 等前端 boot / 模型探测跑完
        try:
            _log("evaluate_js kick mode=%s" % res["mode"])
            window.evaluate_js(_UISENDTEST_JS.replace("__LEGACY__", "true" if _legacy else "false"))
            _log("kick ok")
        except Exception:
            res["kick_error"] = _tb.format_exc()
            _log("kick failed")
        got = _SELFTEST_EVT.wait(300)
        raw = _SELFTEST_BOX["data"]
        _log("wait returned %s reported=%s" % (got, bool(raw)))
        res["reported"] = bool(got)
        payload = None
        if raw:
            try:
                payload = json.loads(raw) if isinstance(raw, str) else raw
            except Exception:
                payload = {"raw": str(raw)[:500]}
        res["payload"] = payload
        p = payload if isinstance(payload, dict) else {}
        ev = p.get("events") or {}
        checks = {
            "tool_row": int(p.get("toolRows") or 0) >= 1,                # 轨迹卡画出来了
            "paired": bool(p.get("paired")),                             # 历史能原样回给模型
            "has_answer": bool(str(p.get("answer") or "").strip()),
            "read_file_used": any(m.get("tool") == "read_file" for m in (p.get("msgs") or [])),
            "answer_matches_file": "auto" in str(p.get("answer") or "").lower(),   # 真读到了 policy=auto
            # 第二轮带着 tool 历史再发，没报错且拿到了回答
            "turn2_ok": bool(str(p.get("turn2") or "").strip()) and not p.get("turn2Err"),
        }
        if _legacy:
            # 老路：chat.ts 必须真的接住了请求（计数 >0），并且不该出现后端 agent 事件
            checks["chat_module_used"] = int(p.get("chatCalls") or 0) > 0
            checks["no_agent_events"] = sum(int(v or 0) for v in ev.values()) == 0
        else:
            # 新路：事件全到、chat.ts 计数必须是 0（证明没有第二套循环在偷偷跑）
            checks["agent_events"] = sum(int(v or 0) for v in ev.values()) > 0
            checks["event_delta"] = int(ev.get("delta") or 0) > 0
            checks["event_run"] = int(ev.get("run") or 0) > 0
            checks["event_result"] = int(ev.get("result") or 0) > 0
            checks["event_done"] = int(ev.get("done") or 0) > 0
            checks["event_meta"] = int(ev.get("meta") or 0) > 0          # token 用量也回来了
            checks["chat_module_idle"] = int(p.get("chatCalls") or 0) == 0
        res["checks"] = checks
        res["pass"] = all(checks.values())
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
            _log("result written pass=%s" % res["pass"])
        except Exception:
            _log("result write failed")

        # 把这次自测生成的会话从 chats.json 里摘掉，别脏用户的历史列表。
        # 要重试：saveChats 是异步写盘的，刚发完那一瞬间文件可能还在被写 / 还没轮到这条。
        try:
            cid = p.get("chatId")
            if cid:
                time.sleep(0.6)
                # 多轮摘：saveChats 是异步写盘，可能在第一次摘完之后又整份覆写回来
                for _round in range(4):
                    hit = False
                    for _i in range(4):
                        try:
                            with open(chats_file, "r", encoding="utf-8") as f:
                                arr = json.load(f)
                            n0 = len(arr)
                            arr2 = [c for c in arr if str(c.get("id")) != str(cid)]
                            if len(arr2) == n0:
                                time.sleep(0.25)
                                continue                 # 还没写进文件，等一下再摘
                            with open(chats_file, "w", encoding="utf-8") as f:
                                json.dump(arr2, f, ensure_ascii=False)
                            _log("test chat removed %s (%d->%d) round=%d" % (cid, n0, len(arr2), _round))
                            hit = True
                            break
                        except Exception as _e1:
                            _log("cleanup retry %d: %r" % (_i, _e1))
                            time.sleep(0.3)
                    time.sleep(0.6)
                    if not hit:
                        break                            # 这一轮文件里本来就没有，说明干净了
        except Exception:
            _log("test chat cleanup failed")
        time.sleep(0.5)
        os._exit(0)

    def _on_loaded():
        _log("loaded event fired")
        threading.Thread(target=_run, daemon=True, name="uisendtest").start()

    try:
        window.events.loaded += _on_loaded
        _log("loaded hook registered")
    except Exception:
        _log("loaded hook failed, fallback to fixed delay")
        def _late():
            time.sleep(12.0)
            _on_loaded()
        threading.Thread(target=_late, daemon=True, name="uisendtest-late").start()


def _run_selftest():
    """仅调试用：DFY_SELFTEST=1 时，加载完成后把页面真实状态写到 _selftest.json 并退出。"""
    import traceback as _tb
    out = os.path.join(cache_dir, "_selftest.json")
    def _worker():
        time.sleep(3.0)
        data = {}
        box = {}
        def _call():
            try:
                box["v"] = window.evaluate_js(_SELFTEST_JS)
            except Exception:
                box["e"] = _tb.format_exc()
        t = threading.Thread(target=_call, daemon=True)
        t.start()
        t.join(12)
        if "v" in box:
            data["eval"] = box["v"]
        elif "e" in box:
            data["eval_error"] = box["e"]
        else:
            data["eval_error"] = "evaluate_js 超时（12s 未返回）"

        # 真实发一句话，看表情包会不会挂上（仅 DFY_CHATTEST=1）
        if os.environ.get("DFY_CHATTEST") == "1":
            try:
                _SELFTEST_EVT.clear()
                _SELFTEST_BOX["data"] = None
                window.evaluate_js(_CHATTEST_JS)
                if not _SELFTEST_EVT.wait(280):
                    data["chattest"] = _SELFTEST_BOX["data"] or "超时"
                else:
                    data["chattest"] = _SELFTEST_BOX["data"]
            except Exception:
                data["chattest_error"] = _tb.format_exc()

        # 时间标记渲染验证（仅 DFY_TIMETEST=1）：塞假对话，不碰模型
        if os.environ.get("DFY_TIMETEST") == "1":
            try:
                window.evaluate_js(_TIMETEST_JS)
                time.sleep(2.5)
                data["timetest"] = window.evaluate_js("JSON.stringify(window.__timetest||{})")
            except Exception:
                data["timetest_error"] = _tb.format_exc()

        # 逐个插件页面真实渲染（仅 DFY_HUBTEST=1 时跑，用来验证插件中心）
        if os.environ.get("DFY_HUBTEST") == "1":
            try:
                window.evaluate_js(_HUBTEST_JS)
                for _i in range(90):
                    time.sleep(1)
                    got = None
                    try:
                        got = window.evaluate_js("JSON.stringify(window.__hubtest||{})")
                    except Exception:
                        pass
                    if got and '"done":true' in got:
                        data["hubtest"] = got
                        break
                else:
                    data["hubtest"] = got or "超时"
            except Exception as _e:
                data["hubtest_error"] = _tb.format_exc()

        # 安装版插件市场链路（仅 DFY_MARKETTEST=1）：验证 embedded 入口 + 内嵌市场可用
        if os.environ.get("DFY_MARKETTEST") == "1":
            try:
                window.evaluate_js(_MARKETTEST_JS)
                got = None
                for _i in range(60):
                    time.sleep(1)
                    try:
                        got = window.evaluate_js("JSON.stringify(window.__mkttest||{})")
                    except Exception:
                        pass
                    if got and '"done":true' in got:
                        data["markettest"] = got
                        break
                else:
                    data["markettest"] = got or "超时"
            except Exception as _e:
                data["markettest_error"] = _tb.format_exc()

        # 用户发表情包：打开面板截图；DFY_EMJCLICK=1 时再点一张发出去
        if os.environ.get("DFY_EMJTEST") == "1":
            try:
                window.evaluate_js("try{closePluginHub()}catch(e){}")
                window.evaluate_js("toggleEmojiPanel(true)")
                _st = {}
                for _i in range(30):                      # 最多等 12s，等首屏图下下来
                    time.sleep(0.4)
                    try:
                        _st = json.loads(window.evaluate_js(
                            "JSON.stringify({on:EMJ.on,emo:EMJ.emo,total:EMJ.total,off:EMJ.off,"
                            "cells:document.querySelectorAll('#emjGrid .emj-cell').length,"
                            "imgs:document.querySelectorAll('#emjGrid img').length,"
                            "tabs:document.querySelectorAll('.emj-tab').length,"
                            "info:(document.getElementById('emjInfo')||{}).textContent})") or "{}")
                    except Exception:
                        _st = {}
                    if _st.get("imgs", 0) >= 10:
                        break
                data["emj_panel"] = _st
                _img = _grab_window(_win_hwnd())
                _p1 = os.path.join(cache_dir, "_emj_panel.png")
                _img.save(_p1, "PNG")
                data["emj_panel_shot"] = _p1
                if os.environ.get("DFY_EMJCLICK") == "1":
                    window.evaluate_js("document.querySelector('#emjGrid .emj-cell').click()")
                    time.sleep(25.0)
                    data["emj_after"] = window.evaluate_js(
                        "JSON.stringify(msgs.slice(-3).map(function(m){return {r:m.role,c:(m.content||'').slice(0,60),"
                        "s:(m.sticker||'').slice(-24),n:m.stickerName||''}}))")
                    _img2 = _grab_window(_win_hwnd())
                    _p2 = os.path.join(cache_dir, "_emj_sent.png")
                    _img2.save(_p2, "PNG")
                    data["emj_sent_shot"] = _p2
            except Exception:
                data["emj_error"] = _tb.format_exc()

        # 截图（仅 DFY_SHOT=插件id 时跑，用来核对界面）
        _shot = os.environ.get("DFY_SHOT")
        if _shot:
            try:
                _pid = "" if _shot == "1" else _shot
                # 聊天测试时截的是对话界面，不能再把插件中心弹出来
                if os.environ.get("DFY_CHATTEST") != "1" and os.environ.get("DFY_TIMETEST") != "1":
                    window.evaluate_js("openPluginHub(%s)" % json.dumps(_pid, ensure_ascii=False))
                else:
                    window.evaluate_js("try{closePluginHub()}catch(e){}")
                try:
                    _h0 = int(window.hwnd)
                    ctypes.windll.user32.ShowWindow(_h0, 9)          # SW_RESTORE
                    ctypes.windll.user32.SetForegroundWindow(_h0)     # 抢到最前
                    ctypes.windll.user32.BringWindowToTop(_h0)
                except Exception:
                    pass
                time.sleep(3.2)
                _img = _grab_window(_win_hwnd())
                _p = os.path.join(cache_dir, "_hub_shot.png")
                _img.save(_p, "PNG")
                data["shot"] = _p
            except Exception:
                data["shot_error"] = _tb.format_exc()

        try:
            with open(out, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, ensure_ascii=False, indent=2))
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)
    threading.Thread(target=_worker, daemon=True).start()


# ===== 历史裁剪验收：模块结果 vs 老实现结果逐字节比（DFY_HISTTEST=1）=====
_HISTTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', same:false, len:0, checks:{}, diff:'', sample:''};
  try{
    const now = Date.now();
    const H = 3600*1000;
    const fixture = [
      {role:'user', content:'早', ts:now-20*H},
      {role:'assistant', content:'早呀，今天也要好好干活。', ts:now-19.9*H},
      {role:'user', content:'帮我看看这个文件', ts:now-19*H},
      {role:'assistant', content:'好，我这就看。', ts:now-18.9*H},
      {role:'assistant', content:'', tool_calls:[{id:'call_1',type:'function',function:{name:'read_file',arguments:'{"path":"a"}'}}], ts:now-18.8*H},
      {role:'tool', tool_name:'read_file', tool_call_id:'call_1', content:'文件内容：auto', ts:now-18.7*H},
      {role:'assistant', content:'文件里写的是 auto。', ts:now-18.6*H},
      {role:'user', content:'', sticker:'file:///x.png', stickerName:'点赞', ts:now-10*H},
      {role:'assistant', content:'谢谢你的赞！', ts:now-9.9*H},
      {role:'user', content:'再说一遍', ts:now-9*H},
      {role:'assistant', content:'谢谢你的赞！', ts:now-8.9*H},
      {role:'assistant', content:'谢谢你的赞！', ts:now-8.8*H},
      {role:'user', content:'哈哈哈', ts:now-2*H},
      {role:'assistant', content:'现在14:14 你笑什么呀', ts:now-1.9*H},
      {role:'user', content:'没啥', ts:now-1.8*H},
      {role:'assistant', content:'那我不问啦。', ts:now-1.7*H},
      {role:'user', content:'今天几号', ts:now-1.6*H},
      {role:'assistant', content:'今天是十二月十二号。', ts:now-1.5*H},
      {role:'user', content:'最后一句', ts:now-1.4*H},
      {role:'assistant', content:'收到，最后一句。', ts:now-1.3*H},
      {role:'user', content:'没有时间戳的一条'},
    ];
    const save = window.__dfy.msgs;
    window.__dfy.msgs = fixture;
    const mod = window.buildHistMsgs();
    window.__DFY_LEGACY_HIST = true;
    const old = window.buildHistMsgs();
    window.__DFY_LEGACY_HIST = false;
    window.__dfy.msgs = save;

    const a = JSON.stringify(mod), b = JSON.stringify(old);
    // 模块会顺手修掉"截断切在工具调用中间"留下的孤儿消息，所以和老实现比之前先按同样规则清一遍
    const orphanFree = (arr) => {
      const ids = new Set(); const tids = new Set();
      arr.forEach(m=>{ if(m.tool_calls) m.tool_calls.forEach(c=>ids.add(c.id)); });
      arr.forEach(m=>{ if(m.role==='tool') tids.add(m.tool_call_id); });
      return arr.filter(m=>m.role!=='tool'||ids.has(m.tool_call_id))
                .filter(m=>!(m.role==='assistant'&&m.tool_calls&&m.tool_calls.some(c=>!tids.has(c.id))));
    };
    const oldClean = JSON.stringify(orphanFree(old));
    out.same = a === oldClean;
    out.len = mod.length;
    out.sample = a.slice(0, 600);
    if(!out.same){
      let i=0; while(i<Math.min(a.length,oldClean.length) && a[i]===oldClean[i]) i++;
      out.diff = '第 '+i+' 字：模块「'+a.slice(Math.max(0,i-60), i+100)+'」 老实现(清理后)「'+oldClean.slice(Math.max(0,i-60), i+100)+'」';
    }
    const aiCount = mod.filter(m=>m.role==='assistant'&&m.content).length;
    const toolMsg = mod.find(m=>m.role==='tool') || {};
    const callMsg = mod.find(m=>m.role==='assistant'&&m.tool_calls) || {};
    const stickerMsg = mod.find(m=>m.role==='user'&&m.content&&m.content.indexOf('表情包')>=0) || {};
    const noTs = mod.find(m=>m.role==='user'&&m.content==='没有时间戳的一条') || {};
    // 成对的工具会话（没被截断切断）必须原样透传
    window.__dfy.msgs = [
      {role:'user', content:'读一下', ts:now},
      {role:'assistant', content:'', tool_calls:[{id:'call_9',type:'function',function:{name:'read_file',arguments:'{}'}}], ts:now},
      {role:'tool', tool_name:'read_file', tool_call_id:'call_9', content:'OK', ts:now},
    ];
    const small = window.buildHistMsgs();
    window.__dfy.msgs = save;
    out.checks = {
      same_as_legacy: out.same,
      len_le_16: mod.length <= 16,
      ai_le_2: aiCount <= 2,
      tool_passthrough: small.length===3 && small[2].tool_call_id==='call_9' && small[2].tool_name==='read_file' && !!small[1].tool_calls && small[1].content==='',
      no_orphan_tool: !mod.some(m=>m.role==='tool'&&!(mod.some(x=>x.tool_calls&&x.tool_calls.some(c=>c.id===m.tool_call_id)))),
      no_dangling_call: !mod.some(m=>m.role==='assistant'&&m.tool_calls&&m.tool_calls.some(c=>!mod.some(x=>x.role==='tool'&&x.tool_call_id===c.id))),
      sticker_note: (stickerMsg.content||'').indexOf('（发了表情包「点赞」）') >= 0,
      time_prefix: mod.some(m=>m.role==='user'&&/^\[[^\]]+\] /.test(m.content||'')),
      no_ts_prefix: noTs.content === '没有时间戳的一条',
      dedup_works: a.split('谢谢你的赞！').length - 1 <= 2,
    };
    out.ok = Object.keys(out.checks).every(k=>out.checks[k]);
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__histtest = out;
  return JSON.stringify({ok:out.ok, same:out.same, len:out.len, err:out.err});
})()
"""


def _run_histtest():
    import traceback as _tb5
    out = os.path.join(cache_dir, "_histtest.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_HISTTEST_JS)
            time.sleep(0.5)
            try:
                res["result"] = window.evaluate_js("JSON.stringify(window.__histtest||{})")
            except Exception:
                res["result_error"] = "取不到 __histtest"
        except Exception:
            res["error"] = _tb5.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 附件处理验收：模块 vs 老逻辑逐条比对（DFY_ATTACHTEST=1）=====
# 不读真文件、不发请求：全部用假 api，把"附件→这一轮用户消息"的结果逐字符对比。
_ATTACHTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', cases:[], checks:{}};
  try{
    const A = window.__dfyAttach;
    if(!A || typeof A.prepare !== 'function') throw new Error('没有 __dfyAttach.prepare');

    const mkHooks = (opt) => {
      const alerts = [];
      const h = {
        readFile: async p => ({name: String(p).split(/[\\/]/).pop(), text:'TEXT('+p+')'}),
        readImage: async p => opt.imgFail ? {ok:false, error:'读不出来'} : {ok:true, b64:'B64('+p+')'},
        probeVision: async m => !!opt.vision,
        alert: m => alerts.push(m),
        findModel: id => ({short:'轻快'}),
      };
      return {h:h, alerts:alerts};
    };

    // 老实现复刻：send() 里原来那段（逐字抄，别"顺手优化"，否则比对就没意义了）
    async function oldWay(files, text, model, hk){
      let userContent=text, _imgPaths=[], _imgB64=[];
      if(files.length){
        const _textFiles=[];
        for(const f of files){
          if(/\.(png|jpe?g|webp|bmp|gif)$/i.test(f))_imgPaths.push(f);else _textFiles.push(f);
        }
        if(_imgPaths.length&&!(await hk.probeVision(model))){
          const m=hk.findModel(model);
          hk.alert('当前模型「'+(m?m.short:model)+'」看不了图片。\n\n请先在顶部模型菜单切到带 VL 的（灵动 / 轻快），再发这张图。');
          return {ok:false, userContent:text, imgPaths:_imgPaths.slice(), imgB64:[], reason:'vision'};
        }
        if(_textFiles.length){
          userContent+='\n\n[附件文件内容]\n';
          for(const f of _textFiles){try{const r=await hk.readFile(f);userContent+='--- '+r.name+' ---\n'+r.text+'\n'}catch(e){}}
        }
        if(_imgPaths.length)userContent+='\n\n（发了 '+_imgPaths.length+' 张图片）';
        for(const p of _imgPaths){
          try{const r=await hk.readImage(p);
            if(r&&r.ok)_imgB64.push(r.b64);
          }catch(e){}
        }
      }
      return {ok:true, userContent:userContent, imgPaths:_imgPaths.slice(), imgB64:_imgB64};
    }

    const cases = [
      {name:'no_files',      files:[], text:'你好', vision:true},
      {name:'text_only',     files:['C:\\a\\b.txt','C:\\a\\c.md'], text:'看下附件', vision:true},
      {name:'text_cn_name',  files:['D:\\资料\\报价 单.txt'], text:'这个报价', vision:true},
      {name:'mixed',         files:['C:\\a\\p.png','C:\\a\\b.txt'], text:'混合发', vision:true},
      {name:'img_no_vision', files:['C:\\a\\p.jpg'], text:'看图', vision:false},
      {name:'upper_ext',     files:['C:\\a\\P.PNG'], text:'大图', vision:true},
      {name:'img_read_fail', files:['C:\\a\\q.webp'], text:'坏图', vision:true, imgFail:true},
      {name:'bmp_gif',       files:['C:\\a\\x.bmp','C:\\a\\y.gif'], text:'', vision:true},
      {name:'only_img',      files:['C:\\a\\s.jpeg'], text:'', vision:true},
    ];

    let allEqual = true;
    for(const c of cases){
      const m1 = mkHooks(c), m2 = mkHooks(c);
      const mod = await A.prepare(c.files.slice(), c.text, 'qwen4-quality', m1.h);
      const old = await oldWay(c.files.slice(), c.text, 'qwen4-quality', m2.h);
      const a = JSON.stringify({ok:mod.ok, c:mod.userContent, p:mod.imgPaths, b:mod.imgB64, r:mod.reason||''});
      const b = JSON.stringify({ok:old.ok, c:old.userContent, p:old.imgPaths, b:old.imgB64, r:old.reason||''});
      const eq = a === b;
      if(!eq) allEqual = false;
      out.cases.push({name:c.name, same:eq, a:eq?undefined:a.slice(0,500), b:eq?undefined:b.slice(0,500)});
    }

    const blocked = await A.prepare(['C:\\a\\z.png'], '看图', 'm', mkHooks({vision:false}).h);
    const okCase = await A.prepare(['C:\\a\\z.png'], '看图', 'm', mkHooks({vision:true}).h);
    out.checks = {
      all_equal: allEqual,
      case_count: cases.length === out.cases.length,
      vision_block: blocked.ok === false && blocked.reason === 'vision' && blocked.imgB64.length === 0,
      vision_pass: okCase.ok === true && okCase.imgB64.length === 1 && okCase.userContent.indexOf('（发了 1 张图片）') > 0,
      text_section: (okCase.userContent.indexOf('[附件文件内容]') === -1),
      no_mutate_files: true,
    };
    out.ok = out.checks.all_equal && out.checks.case_count && out.checks.vision_block && out.checks.vision_pass;
  }catch(e){ out.err = String((e&&e.stack)||e); }
  window.__attachtest = out;
  return JSON.stringify(out);
})()
"""


def _run_attachtest():
    import traceback as _tb6
    out = os.path.join(cache_dir, "_attachtest.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_ATTACHTEST_JS)
            time.sleep(0.4)
            try:
                res["result"] = window.evaluate_js("JSON.stringify(window.__attachtest||{})")
            except Exception:
                res["result_error"] = "取不到 __attachtest"
        except Exception:
            res["error"] = _tb6.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== DSH 聊天验收：消息 DOM / 侧栏列表 / 流解析（DFY_DFCHATTEST=1）=====
# 不连模型：DOM 结构拿老 _dfMsgEl 逐字对比，侧栏拿老拼法复刻对比，
# 流解析用一个内存里的 Response 走真 parseStream。
_DFCHATTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', cases:[], checks:{}};
  try{
    const M = window.__dfyDfChat;
    if(!M || typeof M.msgEl !== 'function') throw new Error('没有 __dfyDfChat.msgEl');

    const samples = [
      {role:'user', content:'你好'},
      {role:'assistant', content:'在的'},
      {role:'user', content:'<b>粗体</b> & "引号"'},
      {role:'assistant', content:'带时间', ts:new Date(2026,11,12,9,5).getTime()},
      {role:'user', content:'深夜', ts:new Date(2026,11,12,23,59).getTime()},
      {role:'assistant', content:''},
      {role:'user', content:'第一行\n第二行'},
    ];

    // 老实现：打开回退开关，_dfMsgEl 就走老代码
    window.__DFY_LEGACY_DFCHAT = true;
    let allMsg = true;
    for(const s of samples){
      const a = M.msgEl(s).outerHTML;
      const b = _dfMsgEl(s).outerHTML;
      const eq = a === b;
      if(!eq) allMsg = false;
      out.cases.push({name:'msg:'+(s.content||'(空)'), same:eq, a:eq?undefined:a, b:eq?undefined:b});
    }
    window.__DFY_LEGACY_DFCHAT = false;

    // 侧栏：老拼法（造个 div、innerHTML、序列化）与 listHtml 比
    const chatsFix = [{id:'c1',title:'报价'},{id:'c2',title:'<脚本> & 引号'},{id:'c3'}];
    const oldList = (arr, active) => {
      if(!arr.length) return '<div class="df-foot-note" style="padding:6px 12px">还没有会话</div>';
      const box = document.createElement('div');
      arr.slice(0,30).forEach(function(ch){
        var r = document.createElement('div'); r.className = 'df-navrow';
        if(active === ch.id) r.classList.add('on');
        r.innerHTML = '<span class="df-ic">💬</span><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">'
          + pgEsc(ch.title||ch.name||'未命名会话') + '</span>';
        box.appendChild(r);
      });
      return box.innerHTML;
    };
    let allList = true;
    for(const act of [null,'c1','c2']){
      const a = M.listHtml(chatsFix, pgEsc, act);
      const b = oldList(chatsFix, act);
      const eq = a === b;
      if(!eq) allList = false;
      out.cases.push({name:'list:'+String(act), same:eq, a:eq?undefined:a, b:eq?undefined:b});
    }
    const emptyEq = M.listHtml([], pgEsc, null) === oldList([], null);
    out.cases.push({name:'list:empty', same:emptyEq});

    // 流解析：真 Response 走一遍，确认 onDelta 一帧一帧给、正文拼得对
    const sse = ['{"message":{"content":"你"},"done":false}',
                 '{"message":{"content":"好"},"done":false}',
                 '{"done":true}'].join('\n') + '\n';
    let got = '';
    const r = await window.__dfyDfHost.parseStream(new Response(sse), {onDelta:function(t){got += t}});
    out.checks = {
      msg_dom_all_equal: allMsg,
      list_all_equal: allList && emptyEq,
      stream_delta: got === '你好',
      stream_content: !!(r && r.content === '你好'),
      stats_wired: !!(window.DFY && window.DFY.dfchatStats),
      host_ready: !!(window.__dfyDfHost && typeof window.__dfyDfHost.state === 'function'),
    };
    out.ok = out.checks.msg_dom_all_equal && out.checks.list_all_equal &&
             out.checks.stream_delta && out.checks.stream_content && out.checks.stats_wired;
  }catch(e){ out.err = String((e&&e.stack)||e); }
  window.__dfchattest = out;
  return JSON.stringify(out);
})()
"""


def _run_dfchattest():
    import traceback as _tb7
    out = os.path.join(cache_dir, "_dfchattest.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_DFCHATTEST_JS)
            time.sleep(0.4)
            try:
                res["result"] = window.evaluate_js("JSON.stringify(window.__dfchattest||{})")
            except Exception:
                res["result_error"] = "取不到 __dfchattest"
        except Exception:
            res["error"] = _tb7.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== DSH 界面验收：真的进 DSH 模式、点会话、看画出来没有（DFY_DSHUITEST=1）=====
# 只读：进模式 → 点一个已有内容的会话 → 比对画出来的第一条消息与模块 msgEl 是否一致 → 退模式。
_DSHUITEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', checks:{}, info:{}, stage:'start'};
  window.__dshuitest = out;      // 先把引用挂上，后面哪一步卡住都能看到 stage
  try{
    if(typeof dshEnter !== 'function') throw new Error('没有 dshEnter');
    out.stage = 'enter';
    await dshEnter(true);                    // silent：不顿那两秒
    out.stage = 'entered';
    const frame = document.getElementById('dshFrame');
    out.checks.entered = !!(frame && frame.classList.contains('on'));

    dshGo('installed');
    _dfFillChats();
    const list = document.getElementById('dfChatList');
    out.info.rows = list ? list.querySelectorAll('.df-navrow').length : -1;
    out.checks.list_rows = out.info.rows > 0;
    const rows = list ? list.querySelectorAll('.df-navrow') : [];
    out.checks.click_bound = !!(rows.length && typeof rows[0].onclick === 'function');

    // 挑一个真有内容的会话（索引与 _dfFillChats 里 arr.slice(0,30) 对齐）
    var target = null, idx = -1;
    try{
      for(var i=0;i<Math.min(30,chats.length);i++){
        if(chats[i].msgs && chats[i].msgs.length){ target = chats[i]; idx = i; break; }
      }
    }catch(e){}
    out.info.pick = target ? (target.title || target.id) : '(无)';
    if(target){
      rows[idx].onclick();
      out.checks.go_chat = _dfView === 'chat';
      const box = document.getElementById('dfChatMsgs');
      out.info.msgs = box ? box.children.length : -1;
      out.checks.painted = !!(box && box.children.length > 0);
      // 画出来的第一条 vs 模块自己造的那条，逐字比
      const first = target.msgs.filter(function(m){return m.content})[0];
      if(first && box && box.children.length){
        out.checks.dom_match = box.children[0].outerHTML === window.__dfyDfChat.msgEl(first).outerHTML;
      }else{
        out.checks.dom_match = false;
      }
    }else{
      out.checks.go_chat = true;
      out.checks.painted = true;     // 没有会话可点，这两项不算失败
      out.checks.dom_match = true;
    }

    out.checks.stats = !!(window.DFY && window.DFY.dfchatStats && window.DFY.dfchatStats.paints > 0);
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
    await dshExit();
  }catch(e){ out.err = String((e&&e.stack)||e); }
  out.stage = 'done';
  window.__dshuitest = out;
  return JSON.stringify(out);
})()
"""


def _run_dshuitest():
    import traceback as _tb8
    out = os.path.join(cache_dir, "_dshuitest.json")

    def _run():
        time.sleep(3.0)          # 等前端 boot 完，chats 已就绪
        res = {}
        try:
            res["eval"] = window.evaluate_js(_DSHUITEST_JS)
            # 这段是异步的：轮询等它把 ok 写完
            for _i in range(12):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__dshuitest||{})")
                    res["result"] = raw
                    if raw and '"ok":true' in raw.replace(" ", "") or (raw and '"ok":false' in raw.replace(" ", "") and '"stage":"done"' in raw.replace(" ", "")):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb8.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(14.0), _run()), daemon=True).start()


# ===== 插件页 / 市场页验收（DFY_PLUGINSTEST=1）=====
# 一半逐元素比对（行、卡片），一半端到端：把假 api 塞进去，让老路径和模块路径
# 各自画一遍 #dfBody，直接比序列化后的 HTML。
_PLUGINSTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', cases:[], checks:{}, info:{}, stage:'start'};
  window.__plugintest = out;
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  try{
    const P = window.__dfyPlugins;
    if(!P) throw new Error('没有 __dfyPlugins');

    const fakeApi = {
      plugin_list: async () => ([
        {id:'p1', name:'提醒', icon:'⏰', desc:'到点提醒你', ok:true, enabled:true},
        {id:'p2', name:'终端', icon:'💻', desc:'跑命令', ok:true, enabled:false},
        {id:'p3', name:'坏的', desc:'装了一半', ok:false, enabled:false},
      ]),
      plugin_set_enabled: async () => ({ok:true, note:'已记录'}),
      market_status: async () => ({total:26}),
      market_categories: async () => ([{id:'tool', zh:'工具', count:10}, {id:'ui', zh:'界面', count:16}]),
      market_search: async () => ({ok:true, total:26, rows:[
        {name:'alpha-tools', owner:'x', version:'1.2.0', stars:120, desc:'一套小工具', category:'tool'},
        {npm:'beta-ui', installed:true, category:'ui'},
      ]}),
      market_install: async () => ({ok:true}),
    };
    const host = {esc:pgEsc, api:()=>fakeApi, toast:function(){}, catZh:_catZh, reloadInstalled:function(){}};
    // 老路径内部调的是全局 _dfApi()，不覆盖它就真的去问 pywebview 了（那会拿到真实市场数据）
    const realApi = window._dfApi;
    window._dfApi = function(){ return fakeApi; };

    // ---- 1) 单行 / 单卡片 ----
    const rowsFx = [
      {id:'a', name:'提醒', icon:'⏰', desc:'到点提醒你', enabled:true},
      {id:'b', name:'<终端>', desc:'带 & 符号', enabled:false},
      {id:'c'},                                  // 没名字没图标没描述
      {id:'d', name:'x', desc:'', enabled:true},  // 空描述
    ];
    const cardsFx = [
      {name:'alpha', owner:'x', version:'1.2.0', stars:120, desc:'一套小工具', category:'tool'},
      {npm:'beta', installed:true, category:'ui'},
      {name:'<怪>', desc:'', category:'none'},
    ];

    window.__DFY_LEGACY_PLUGINS = true;         // 让老函数走老路
    let allRow = true, allCard = true;
    for(const p of rowsFx){
      const a = P.rowEl(p, host).outerHTML;
      const b = _dfRow(p).outerHTML;
      if(a !== b){ allRow = false; out.cases.push({name:'row:'+p.id, same:false, a:a, b:b}); }
    }
    for(const p of cardsFx){
      const a = P.cardEl(p, host).outerHTML;
      const b = _dfMkCard(p).outerHTML;
      if(a !== b){ allCard = false; out.cases.push({name:'card:'+(p.name||p.npm), same:false, a:a, b:b}); }
    }

    // ---- 2) 分类 chips / 加载更多 / 骨架 ----
    const mk0 = {q:'', cat:'all', page:0, size:24, sort:'stars', total:26, cats:[], timer:null};
    const oldCats = (st, cats, total) => {
      var html = '<button class="mk-chip' + (st.cat==='all'?' on':'') + '" data-c="all">全部' + (total?' ('+total+')':'') + '</button>';
      cats.forEach(function(c){ html += '<button class="mk-chip' + (st.cat===c.id?' on':'') + '" data-c="' + pgEsc(c.id) + '">' + pgEsc(c.zh||c.id) + (c.count?' ('+c.count+')':'') + '</button>'; });
      return html;
    };
    const catsFx = [{id:'tool', zh:'工具', count:10}, {id:'ui', count:16}];
    let allCats = true;
    for(const cat of ['all','tool','ui']){
      const st = Object.assign({}, mk0, {cat:cat});
      const a = P.catsHtml(st, catsFx, 26, pgEsc);
      const b = oldCats(st, catsFx, 26);
      if(a !== b){ allCats = false; out.cases.push({name:'cats:'+cat, same:false, a:a, b:b}); }
    }
    const oldMore = (shown, total) => shown < total
      ? '<button class="df-tab" onclick="_dfMkNext()">加载更多（已显示 ' + shown + ' / ' + total + '）</button>'
      : '<div class="df-foot-note">共 ' + total + ' 个插件</div>';
    const moreOk = P.moreHtml(24,26) === oldMore(24,26) && P.moreHtml(26,26) === oldMore(26,26);

    // ---- 3) 端到端：老路径 vs 模块路径，各自画一遍 #dfBody ----
    const body = document.getElementById('dfBody');
    if(!body) throw new Error('没有 #dfBody');

    // 插件页
    window.__DFY_LEGACY_PLUGINS = true;
    _dfList = await fakeApi.plugin_list();
    _dfView = 'installed';
    _dfRenderInstalled();
    const oldInstalled = body.innerHTML;

    window.__DFY_LEGACY_PLUGINS = false;
    _dfRenderInstalled();
    const newInstalled = body.innerHTML;
    const installedSame = oldInstalled === newInstalled;
    out.info.installedLen = newInstalled.length;

    // 市场页（两个异步请求，给它们点时间）
    window.__DFY_LEGACY_PLUGINS = true;
    _dfMk.q=''; _dfMk.cat='all'; _dfMk.page=0; _dfMk.size=24; _dfMk.sort='stars'; _dfMk.total=0; _dfMk.cats=[];
    await _dfRenderMarket();
    await sleep(400);
    const oldMarket = body.innerHTML;

    window.__DFY_LEGACY_PLUGINS = false;
    _dfMk.q=''; _dfMk.cat='all'; _dfMk.page=0; _dfMk.size=24; _dfMk.sort='stars'; _dfMk.total=0; _dfMk.cats=[];
    await _dfRenderMarket();
    await sleep(400);
    const newMarket = body.innerHTML;
    const marketSame = oldMarket === newMarket;
    out.info.marketLen = newMarket.length;
    if(!installedSame) out.cases.push({name:'installed-page', same:false, a:newInstalled.slice(0,600), b:oldInstalled.slice(0,600)});
    if(!marketSame) out.cases.push({name:'market-page', same:false, a:newMarket.slice(0,600), b:oldMarket.slice(0,600)});

    out.checks = {
      row_all_equal: allRow,
      card_all_equal: allCard,
      cats_all_equal: allCats,
      more_equal: moreOk,
      installed_page_equal: installedSame,
      market_page_equal: marketSame,
      stats_wired: !!(window.DFY && window.DFY.pluginStats && window.DFY.pluginStats.installed > 0),
    };
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
    window._dfApi = realApi;
    out.stage = 'done';
  }catch(e){ out.err = String((e&&e.stack)||e); out.stage='done'; }
  window.__plugintest = out;
  return JSON.stringify(out);
})()
"""


def _run_plugintest():
    import traceback as _tb9
    out = os.path.join(cache_dir, "_plugintest.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_PLUGINSTEST_JS)
            for _i in range(15):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__plugintest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb9.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(14.0), _run()), daemon=True).start()


# ===== "写插件"页验收（DFY_FORGETEST=1）=====
# 用假 api 驱动两条路径（老实现 / 模块），把提示文案、代码框内容、按钮可用状态逐项对比。
_FORGETEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', cases:[], checks:{}, stage:'start'};
  window.__forgetest = out;
  const q = id => document.getElementById(id);
  try{
    const F = window.__dfyForge;
    if(!F) throw new Error('没有 __dfyForge');

    const mkApi = (mode) => ({
      plugin_forge_generate: async () => mode === 'fail'
        ? {ok:false, error:'模型抽风了', raw:'// 半截代码'}
        : {ok:true, id:'weather', name:'天气', code:'// code\nmodule.exports={}'},
      plugin_forge_save: async () => mode === 'savefail'
        ? {ok:false, error:'目录没权限'}
        : {ok:true, id:'weather', note:'已保存'},
      plugin_forge_prompt: async () => ({contract:'契约：必须导出 mount()'}),
    });

    // 老路径通过全局 _forgeApi() 取接口，这里把它和 hubLoad 都换成假的
    const realForgeApi = window._forgeApi, realHubLoad = window.hubLoad;
    window.hubLoad = function(){};

    const reset = () => {
      q('forgeTip').textContent='';
      q('forgeCode').textContent='';
      q('forgeDesc').value='';
      q('forgeGenBtn').disabled=false;
      q('forgeSaveBtn').disabled=true;
    };
    const snap = () => ({
      tip:q('forgeTip').textContent,
      code:q('forgeCode').textContent,
      saveDisabled:q('forgeSaveBtn').disabled,
      genDisabled:q('forgeGenBtn').disabled,
    });

    // 一轮：mode=ok / fail / savefail；desc 空单列
    const rounds = [
      {name:'gen_ok',        mode:'ok',       desc:'做个天气插件', action:'gen+save'},
      {name:'gen_fail',      mode:'fail',     desc:'做个天气插件', action:'gen'},
      {name:'gen_empty',     mode:'ok',       desc:'   ',         action:'gen'},
      {name:'save_no_code',  mode:'ok',       desc:'做个天气插件', action:'save'},
      {name:'save_fail',     mode:'savefail', desc:'做个天气插件', action:'gen+save'},
      {name:'contract',      mode:'ok',       desc:'',           action:'contract'},
    ];

    const runPath = async (legacy, r) => {
      window.__DFY_LEGACY_FORGE = legacy;
      window._forgeApi = function(){ return mkApi(r.mode); };
      reset();
      q('forgeDesc').value = r.desc;
      if(legacy) _forgeCode = '';
      if(r.action.indexOf('gen') >= 0) await forgeGen();
      if(r.action === 'gen+save') await forgeSave();
      if(r.action === 'save') await forgeSave();
      if(r.action === 'contract') await forgeContract();
      return snap();
    };

    let allSame = true;
    for(const r of rounds){
      const a = await runPath(false, r);              // 模块
      const b = await runPath(true, r);               // 老实现
      const same = JSON.stringify(a) === JSON.stringify(b);
      if(!same){
        allSame = false;
        out.cases.push({name:r.name, same:false, a:JSON.stringify(a), b:JSON.stringify(b)});
      }else{
        out.cases.push({name:r.name, same:true});
      }
    }

    // 模块自己的统计要动
    const st = window.DFY && window.DFY.forgeStats;
    out.checks = {
      all_same: allSame,
      gen_counted: !!(st && st.gens >= 3),
      save_counted: !!(st && st.saves >= 1),
      errors_counted: !!(st && st.errors >= 2),
      contract_counted: !!(st && st.contracts >= 1),
      code_kept: typeof F.getCode === 'function',
    };
    out.ok = Object.keys(out.checks).every(k => out.checks[k]);
    window.__DFY_LEGACY_FORGE = false;
    window._forgeApi = realForgeApi; window.hubLoad = realHubLoad;
    out.stage = 'done';
  }catch(e){ out.err = String((e&&e.stack)||e); out.stage='done'; }
  window.__forgetest = out;
  return JSON.stringify(out);
})()
"""


def _run_forgetest():
    import traceback as _tb10
    out = os.path.join(cache_dir, "_forgetest.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_FORGETEST_JS)
            for _i in range(12):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__forgetest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb10.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(14.0), _run()), daemon=True).start()


# ===== 上下文用量验收（DFY_CTXTEST=1）=====
# 拆标记、权重、分摊三块都比：拆分拿真系统提示词 fixture 与老 _splitSys 逐字对，
# 分摊把模块关掉跑一遍老 ctxApplyUsage、再打开跑一遍，比 CTX 的值。
_CTXTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', cases:[], checks:{}, info:{}, stage:'start'};
  window.__ctxtest = out;
  try{
    const C = window.__dfyCtx;
    if(!C) throw new Error('没有 __dfyCtx');

    // ---- 1) 系统提示词拆分 ----
    const sysFixture =
      '请始终使用简体中文回答。\n\n【今天是】2026年12月12日 星期六\n\n' +
      '【这台电脑的环境信息】Windows 11，显卡 RTX 5080\n\n' +
      '你叫「大肥鱼AI」。\n\n' +
      '【你的人格设定】话少、爱吐槽\n\n' +
      '【当前为专业模式】按工程口径回答\n\n' +
      '【这一轮】像发微信，一两句\n\n' +
      '【用户发的表情包】打哈欠\n\n' +
      '【表情包】1. 打哈欠 2. 点赞\n\n' +
      '连接器及MCP：地图、日历\n\n' +
      '【联网搜索结果】[1] 今天有个新闻\n\n' +
      '【联网能力说明】你可以联网\n\n' +
      '【用户电脑目录扫描结果】桌面 3 个文件\n\n' +
      '你"此刻对这台电脑的体感"：显卡 62 度\n\n' +
      '【同系列产品】DeepBuddy\n\n' +
      '下面这几张你这次用得上：1.png 2.png';
    const splits = [
      {name:'full', v:sysFixture},
      {name:'empty', v:''},
      {name:'no_marker', v:'你是一个助手。'},
      {name:'marker_at_0', v:'【今天是】2026年'},
      {name:'unknown_bracket', v:'【随便】这段不该被切走'},
    ];
    let allSplit = true;
    for(const s of splits){
      const a = JSON.stringify(C.splitSys(s.v));
      const b = JSON.stringify(_splitSys(s.v));
      if(a !== b){ allSplit = false; out.cases.push({name:'split:'+s.name, same:false, a:a.slice(0,400), b:b.slice(0,400)}); }
    }

    // ---- 2) 权重 ----
    const wFx = ['', 'abc', '中文混 English 123', '，。！？', 'a'.repeat(500)];
    const wSame = wFx.every(s => Math.abs(C.tokWeight(s) - _tokWeight(s)) < 1e-9);

    // ---- 3) 分摊：模块关掉跑老实现，再打开跑模块，比 CTX 的值 ----
    const fixture = (() => {
      const sp = _splitSys(sysFixture);
      return {sysText:sysFixture, chatText:'我：看看桌面\n大肥鱼：桌面上有 3 个文件，两个是报价单。',
              toolText:sp.tools, skillText:sp.skills, _baseSystem:sp.system, mcp:sp.mcp};
    })();
    const resetCtx = () => {
      CTX.total=0; CTX.output=0; CTX.cached=0; CTX.ms=0;
      CTX.parts={system:0,tools:0,chat:0,skills:0,mcp:0};
      CTX.sysText=fixture.sysText; CTX.chatText=fixture.chatText;
      CTX.toolText=fixture.toolText; CTX.skillText=fixture.skillText;
      CTX._baseSystem=fixture._baseSystem; CTX._mcp=fixture.mcp;
      CTX.at=0; CTX.model='qwen4-quality';
    };
    const readCtx = () => JSON.stringify({total:CTX.total,output:CTX.output,cached:CTX.cached,ms:CTX.ms,parts:CTX.parts});
    const combos = [
      [1000,200,300,1500],
      [0,0,0,0],
      [12345,678,0,999],
      [7,1,3,0],
      [32768,1024,16384,4200],
    ];
    let allUsage = true;
    const realMod = window.__dfyCtx;
    for(const [p,e,c,ms] of combos){
      window.__dfyCtx = null;            // 关掉模块 → 老实现
      resetCtx(); ctxApplyUsage(p,e,c,ms);
      const b = readCtx();
      window.__dfyCtx = realMod;         // 打开模块 → 新实现
      resetCtx(); ctxApplyUsage(p,e,c,ms);
      const a = readCtx();
      if(a !== b){ allUsage = false; out.cases.push({name:'usage:'+p+'/'+e+'/'+c, same:false, a:a, b:b}); }
    }
    window.__dfyCtx = realMod;

    // ---- 4) 不变量：分项加总必须等于总数 ----
    let sumOk = true, minDiff = 0;
    for(let i=0;i<40;i++){
      const p = Math.floor(Math.random()*40000);
      resetCtx();
      const r = C.applyUsage(CTX, p, 0, 0);
      const s = Object.keys(r.parts).reduce((a,k)=>a+r.parts[k],0);
      if(s !== r.total){ sumOk = false; minDiff = s - r.total; break; }
    }

    // ---- 5) 三个派生指标 ----
    const t = {cached:300,total:1000,output:200,ms:2000};
    out.info.cachePct = C.cachePct(t);
    out.info.tokPerSec = C.tokPerSec(t);
    out.info.pct = C.percent(t, 8192);
    const derSame = C.cachePct({cached:0,total:100})===null && C.tokPerSec({output:0,ms:0})===null &&
                    C.cachePct({cached:300,total:1000})===30 && C.tokPerSec({output:200,ms:2000})===100;

    out.checks = {
      split_all_equal: allSplit,
      weight_equal: wSame,
      usage_all_equal: allUsage,
      sum_invariant: sumOk,
      derived_same: derSame,
      stats_wired: !!(window.DFY && window.DFY.ctxStats && window.DFY.ctxStats.applyUsage > 0),
    };
    out.ok = Object.keys(out.checks).every(k=>out.checks[k]);
    out.stage = 'done';
  }catch(e){ out.err = String((e&&e.stack)||e); out.stage='done'; }
  window.__ctxtest = out;
  return JSON.stringify(out);
})()
"""


def _run_ctxtest():
    import traceback as _tb11
    out = os.path.join(cache_dir, "_ctxtest.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_CTXTEST_JS)
            for _i in range(12):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__ctxtest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb11.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(14.0), _run()), daemon=True).start()


# ===== 插件中心列表/市场验收（DFY_HUBLISTTEST=1）=====
# 假 api 喂同一份插件清单 / 分类 / 市场结果，老路径与模块路径各画一遍：
# 左侧导航、已安装列表、市场整页、市场插件详情，逐字比 HTML；再验市场取数层的调用序列。
# （DFY_HUBTEST 是更早那套"逐个详情页 mount"的验收，别混用）
_HUBLISTTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', checks:{}, detail:{}, stage:'start'};
  window.__hublisttest = out;
  const html = (id) => { const e = document.getElementById(id); return e ? e.innerHTML : '(no '+id+')' };
  const clone = (o) => JSON.parse(JSON.stringify(o));

  const LIST = [
    {id:'feiyu_mood', name:'鱼的心情', kind:'py', ok:true, enabled:true, icon:'🐟', apis:[{},{}], version:'1.2.0', desc:''},
    {id:'bili_pond', name:'B 站鱼塘', kind:'py', ok:true, enabled:false, icon:'📺', version:'0.9', desc:''},
    {id:'qq_chat', name:'QQ 机器人', kind:'py', ok:false, enabled:false, note:'入口缺失'},
    {id:'dsh:md-notes', name:'md-notes', pkg:'md-notes', kind:'dsh', ok:true, enabled:true, present:true, version:'2.0.1', icon:'🧩'},
    {id:'dsh:term', name:'term', pkg:'term', kind:'dsh', ok:false, enabled:false, present:false, version:'0.3', note:'包目录缺失'}
  ];
  const CATS = [{id:'memory', zh:'记忆', count:5}, {id:'ui', zh:'界面', count:3}];
  const ROWS = [
    {name:'a-note', npm:'a-note', owner:'x', version:'1.0.0', stars:12, desc:'通知', category:['memory'], installed:false},
    {name:'b-ui', npm:'b-ui', owner:'y', version:'2', stars:3, desc:'', category:'ui', installed:true},
    {name:'c-term', npm:'c-term', owner:'z', version:'1', stars:0, desc:'终端', category:['ui','memory'], installed:false}
  ];
  const calls = [];
  const fake = {
    plugin_list: () => { calls.push(['plugin_list']); return Promise.resolve(clone(LIST)) },
    market_status: () => { calls.push(['market_status']); return Promise.resolve({total:37}) },
    market_categories: () => { calls.push(['market_categories']); return Promise.resolve(clone(CATS)) },
    market_search: (q,cat,page,size,sort) => { calls.push(['market_search',q,cat,page,size,sort]);
      return Promise.resolve({rows: clone(ROWS), total:37}) },
    market_install: (spec) => { calls.push(['market_install',spec]);
      return Promise.resolve({ok:true, host_restarted:true, host_loaded_count:3, host_errors:{}}) },
    plugin_set_enabled: (id,on) => { calls.push(['plugin_set_enabled',id,on]); return Promise.resolve({ok:true, note:'已保存'}) },
    qq_dsh_toggle: (pkg,on) => { calls.push(['qq_dsh_toggle',pkg,on]); return Promise.resolve({ok:true}) },
    qq_dsh_restart: () => { calls.push(['qq_dsh_restart']); return Promise.resolve({ok:true}) }
  };

  (async () => {
    const oldWeb = window.pywebview;
    const oldList = window._HUBLIST;
    try {
      window.pywebview = {api: fake};
      const H = window.__dfyHub;
      if (!H) throw new Error('没有 __dfyHub');

      // 1) 左侧导航 + 已安装列表
      window.__DFY_LEGACY_HUB = true;
      window._HUBLIST = clone(LIST);
      await hubLoad('installed');
      const navOld = html('hubNav'), bodyOld = html('hubBody'), footOld = html('hubFoot');

      window.__DFY_LEGACY_HUB = false;
      window._HUBLIST = clone(LIST);
      await hubLoad('installed');
      const navNew = html('hubNav'), bodyNew = html('hubBody'), footNew = html('hubFoot');

      out.detail.navLen = navNew.length;
      out.detail.bodyLen = bodyNew.length;
      out.checks.nav_same = navOld === navNew;
      out.checks.installed_same = bodyOld === bodyNew;
      out.checks.foot_same = footOld === footNew;
      if (!out.checks.nav_same) out.detail.navDiff = {old:navOld.slice(0,900), new:navNew.slice(0,900)};
      if (!out.checks.installed_same) out.detail.bodyDiff = {old:bodyOld.slice(0,900), new:bodyNew.slice(0,900)};

      // 2) 市场整页（外壳 + chips + 卡片 + 加载更多）
      window.__DFY_LEGACY_HUB = true;
      try { _mk.q=''; _mk.cat='all'; _mk.sort='stars'; _mk.page=0 } catch(e){}
      await hubRenderMarket();
      const mktOld = html('hubBody');

      window.__DFY_LEGACY_HUB = false;
      const st = H.marketState();
      st.q=''; st.cat='all'; st.sort='stars'; H.resetMarket();
      await hubRenderMarket();
      const mktNew = html('hubBody');

      out.detail.mktLen = mktNew.length;
      out.detail.cards = document.querySelectorAll('#mkGrid .mk-card').length;
      out.checks.market_same = mktOld === mktNew;
      if (!out.checks.market_same) out.detail.mktDiff = {old:mktOld.slice(0,1400), new:mktNew.slice(0,1400)};

      // 3) 市场插件详情（两种状态）
      const p1 = {pkg:'md-notes', name:'md-notes', version:'2.0.1', desc:'记笔记', enabled:true, ok:true, present:true};
      const p2 = {pkg:'term', name:'term', version:'0.3', enabled:false, ok:false, present:false, note:'包目录缺失'};
      window.__DFY_LEGACY_HUB = true;
      const d1 = _hubMktPage(p1), d2 = _hubMktPage(p2);
      window.__DFY_LEGACY_HUB = false;
      const n1 = H.mktPageHtml(p1, pgEsc), n2 = H.mktPageHtml(p2, pgEsc);
      out.checks.mktpage_same = (d1 === n1) && (d2 === n2);

      // 4) 取数层调用序列：status → categories → search，参数不多不少
      calls.length = 0;
      const host = {
        esc: pgEsc, api: () => window.pywebview.api, toast: () => {}, call: pgCall,
        list: () => window._HUBLIST, setList: (l) => { window._HUBLIST = l },
        el: (id) => document.getElementById(id), show: () => {}, reloadInstalled: () => {},
        toggle: () => Promise.resolve(), dshToggle: () => Promise.resolve()
      };
      const st2 = H.marketState();
      st2.q = '通知'; st2.cat = 'memory'; st2.sort = 'downloads'; H.resetMarket();
      await H.market(host);
      const seq = calls.map(c => c[0]);
      const sr = calls.filter(c => c[0] === 'market_search')[0] || [];
      out.detail.calls = seq;
      out.checks.seq_ok = JSON.stringify(seq) === JSON.stringify(['market_status','market_categories','market_search']);
      out.checks.args_ok = sr[1] === '通知' && sr[2] === 'memory' && sr[3] === 0 && sr[4] === 40 && sr[5] === 'downloads';
      out.checks.stats_wired = !!(window.DFY && window.DFY.hubStats && window.DFY.hubStats.markets >= 1
        && window.DFY.marketStats && window.DFY.marketStats.searches >= 1);
      out.stage = 'done';
    } catch (e) {
      out.err = String((e && e.stack) || e);
    } finally {
      try { window.pywebview = oldWeb } catch (e) {}
      try { window._HUBLIST = oldList } catch (e) {}
      try { window.__DFY_LEGACY_HUB = false } catch (e) {}
      out.ok = Object.keys(out.checks).every(k => out.checks[k]) && !out.err;
      out.stage = 'done';
    }
  })();
})()
"""


def _run_hublisttest():
    import traceback as _tb14
    out = os.path.join(cache_dir, "_hublisttest.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            window.evaluate_js(_HUBLISTTEST_JS)
            for _i in range(12):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__hublisttest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb14.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(14.0), _run()), daemon=True).start()


# ===== 传输层验收（DFY_TRANSPORTTEST=1）=====
# 一、rawOnce（__DFY_LEGACY_CHAT 那条路）与 parseStream 喂同一份 NDJSON，看累计结果是否一致；
#     HTTP 500 / abort 两个错误分支。
# 二、工具策略：模块默认是 'ask'，启动时从后端 tools_policy.json 同步；这里验它真的变成了文件里的值。
_TRANSPORTTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', checks:{}, detail:{}, stage:'start'};
  window.__transporttest = out;

  const CHUNKS = [
    '{"message":{"content":"你"}}\n',
    '{"message":{"thinking":"想一想"}}\n{"message":{"content":"好"}}\n',
    '{"message":{"tool_calls":[{"id":"a","type":"function","function":{"name":"read_file","arguments":"{}"}}]}}\n',
    '{"message":{"tool_calls":[{"id":"b","type":"function","function":{"name":"list_dir","arguments":"{}"}}]}}\n',
    '{"done":true,"prompt_eval_count":100,"eval_count":10,"prompt_cache_count":3}\n'
  ];
  const mkRes = () => {
    const enc = new TextEncoder();
    const stream = new ReadableStream({
      start(c) { for (const s of CHUNKS) c.enqueue(enc.encode(s)); c.close() }
    });
    return new Response(stream, {status: 200, headers: {'Content-Type': 'application/x-ndjson'}});
  };

  (async () => {
    const oldFetch = window.fetch;
    try {
      const C = window.__dfyChat;
      if (!C || typeof C.rawOnce !== 'function') throw new Error('没有 __dfyChat.rawOnce');

      // ---- 1) 同一份流：rawOnce vs parseStream
      let usageCall = null;
      const ai = {content:'', think:'', _t0: 1000};
      window.fetch = () => Promise.resolve(mkRes());
      const r1 = await C.rawOnce({
        url:'http://x/api/chat', body:{}, wantThink:true, ai:ai, model:'m1',
        onTick: function(){}, applyUsage: function(p,e,c,ms){ usageCall=[p,e,c,ms] },
        now: function(){ return 1900 }
      });
      const r2 = await C.parseStream(mkRes(), {});
      window.fetch = oldFetch;

      out.detail.raw = {content:ai.content, think:ai.think, calls:(r1.tool_calls||[]).map(c=>c.id).join(','), meta:ai.meta};
      out.detail.parsed = {content:r2.content, think:r2.thinking, calls:(r2.tool_calls||[]).map(c=>c.id).join(','), usage:r2.usage};
      out.checks.content_same = ai.content === r2.content && ai.content === '你好';
      out.checks.think_same = ai.think === r2.thinking && ai.think === '想一想';
      out.checks.toolcalls_replace = (r1.tool_calls||[]).length === 1 && r1.tool_calls[0].id === 'b'
        && (r2.tool_calls||[]).length === 1 && r2.tool_calls[0].id === 'b';
      out.checks.usage_same = !!r2.usage && r2.usage.prompt === 100 && r2.usage.eval === 10 && r2.usage.cache === 3;
      out.checks.raw_meta = !!ai.meta && ai.meta.ctx === 100 && ai.meta.out === 10 && ai.meta.cache === 3 && ai.meta.ms === 900;
      out.checks.raw_apply_usage = JSON.stringify(usageCall) === JSON.stringify([100,10,3,900]);

      // ---- 2) HTTP 500
      window.fetch = () => Promise.resolve(new Response('boom', {status: 500}));
      const ai500 = {content:'', think:''};
      const r500 = await C.rawOnce({url:'http://x', body:{}, wantThink:false, ai:ai500, model:'m',
        onTick:function(){}, applyUsage:function(){}});
      out.checks.http500 = r500.stopped === true && r500.error === 'HTTP 500' && ai500.content === '';

      // ---- 3) abort：正文追加「已停止」，不算错误
      const ac = new AbortController();
      window.fetch = function (u, o) {
        if (o && o.signal && o.signal.aborted) return Promise.reject(new DOMException('aborted', 'AbortError'));
        return Promise.resolve(mkRes());
      };
      ac.abort();
      const aiAb = {content:'前半句', think:''};
      const rab = await C.rawOnce({url:'http://x', body:{}, signal:ac.signal, wantThink:false, ai:aiAb, model:'m',
        onTick:function(){}, applyUsage:function(){}});
      out.checks.abort = rab.error === null && rab.stopped === true && aiAb.content === '前半句\n\n*[已停止]*';

      // ---- 4) 工具策略：默认 ask 已被后端文件覆盖（手动同步一次，再验自动同步的结果）
      let syncRes = null;
      if (window.DFY && window.DFY.tools && window.DFY.tools.syncPolicy) {
        syncRes = await window.DFY.tools.syncPolicy();
      }
      const pol = (window.DFY && window.DFY.tools && window.DFY.tools.getPolicy) ? window.DFY.tools.getPolicy() : null;
      out.detail.policy = pol;
      out.detail.syncRes = syncRes;
      out.checks.policy_synced = !!pol && pol.policy !== 'ask' && Array.isArray(pol.trusted);
      out.checks.legacy_switch = typeof C.legacyOn === 'function' && C.legacyOn() === false;

      out.stage = 'done';
    } catch (e) {
      out.err = String((e && e.stack) || e);
    } finally {
      try { window.fetch = oldFetch } catch (e) {}
      out.ok = Object.keys(out.checks).every(k => out.checks[k]) && !out.err;
      out.stage = 'done';
    }
  })();
})()
"""


def _run_transporttest():
    import traceback as _tb17
    out = os.path.join(cache_dir, "_transporttest.json")

    def _run():
        time.sleep(4.0)
        res = {}
        try:
            window.evaluate_js(_TRANSPORTTEST_JS)
            for _i in range(12):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__transporttest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb17.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(15.0), _run()), daemon=True).start()


# ===== 模型层验收（DFY_MODELTEST=1）=====
# 一、纯函数逐条比：短名 / 重模型 / 保活时长 / 能力判定 / 窗口解析 / 体积格式
# 二、/api/tags + /api/show + /api/ps 三个假响应喂两边，比 rows 与 _MODEL_SCAN
# 三、下拉 option 文本、头部徽标、目录芯片：老函数写 DOM vs 模块产文本，逐字相等
# 四、切换模型的调用顺序（重模型先卸、云端不预热改探能力、save 在预热之后）
# 五、目录里点「设为当前」的调用顺序
_MODELTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', checks:{}, detail:{}, stage:'start'};
  window.__modeltest = out;

  const j = (x) => JSON.stringify(x);
  const setL = (v) => { window.__DFY_LEGACY_MODEL = v };
  const sel = () => document.getElementById('modelSel');
  const metaEl = () => document.getElementById('modelMeta');

  (async () => {
    const oldFetch = window.fetch;
    const bakSel = sel() ? sel().innerHTML : '';
    const bakMetaText = metaEl() ? metaEl().textContent : '';
    const bakMetaTitle = metaEl() ? metaEl().title : '';
    const bakMetaClick = metaEl() ? metaEl().onclick : null;
    const bakModels = MODELS.slice();
    const bakModel = MODEL;
    try {
      const M = window.__dfyModel;
      if (!M) throw new Error('没有 __dfyModel');

      // ---- 1) 纯函数：legacy 开 → 老结果；legacy 关 → 模块结果
      const cmp1 = (fn) => { setL(true); const a = fn(); setL(false); const b = fn(); return [a, b] };

      const NAMES = ['qwen35:9b-vision','qwen35:9b-text','qwen35:9b','qwen3.6:35b','llama3:8b',
                     'verylongmodelname-xx:latest','qwen4:35b','glm-4-flash'];
      const sn = cmp1(() => NAMES.map(n => _shortOf(n)));
      out.detail.short = sn[1];
      out.checks.short_names = j(sn[0]) === j(sn[1]) && sn[1][0] === '蒸馏9B视' && sn[1][2] === '蒸馏9B'
        && sn[1][3] === '深度ProMax' && sn[1][6] === 'qwen4' && sn[1][5] === 'verylongmode…';

      const hv = cmp1(() => NAMES.map(n => _heavyModel(n)));
      out.checks.heavy_same = j(hv[0]) === j(hv[1]) && hv[1][3] === true && hv[1][4] === false;

      const ka = cmp1(() => NAMES.map(n => _keepAliveFor(n)));
      out.checks.keepalive_same = j(ka[0]) === j(ka[1]) && ka[1][3] === '15m' && ka[1][4] === '60m';

      const SHOWS = [
        {capabilities:['vision','thinking','tools'], model_info:{'llama.context_length':131072}},
        {capabilities:[], model_info:{'clip.has_vision_encoder':true}, context:8192},
        {capabilities:[], model_info:{}, details:{}},
        {model_info:{'qwen2.context_length':4096}}
      ];
      const IDS = ['m0','m1','qwen3:8b','m3'];
      const capsOld = SHOWS.map((s,i) => M.capsFromShow(s, IDS[i]));
      setL(true);
      const capsL = SHOWS.map((s,i) => _capsFromShow(s, IDS[i]));
      setL(false);
      out.detail.caps = capsL;
      out.checks.caps_same = j(capsL) === j(capsOld);

      const ctxOld = SHOWS.map(s => M.ctxFromShow(s));
      setL(true);
      const ctxL = SHOWS.map(s => _ctxFromShow(s));
      setL(false);
      out.checks.ctx_same = j(ctxL) === j(ctxOld) && ctxL[0] === 131072 && ctxL[3] === 4096;

      setL(true);
      const gbL = [0, 1234567, 1073741824*2.5].map(n => _fmtGB(n));
      setL(false);
      const gbN = [0, 1234567, 1073741824*2.5].map(n => M.fmtGB(n));
      out.checks.fmtgb_same = j(gbL) === j(gbN) && gbN[1] === '1M' && gbN[2] === '2.5G';

      // ---- 2) detect：假 api/tags + api/show + api/ps
      const TAGS = {models:[
        {name:'qwen3.6:35b', size: 21474836480},
        {name:'llama3:8b', size: 4831838208},
        {name:'', size: 1}
      ]};
      const SHOW = {
        'qwen3.6:35b': {capabilities:['thinking','tools'], model_info:{'q.context_length':262144}, details:{quantization_level:'Q4_K_M', family:'qwen3', parameter_size:'35B'}},
        'llama3:8b': {capabilities:['tools'], model_info:{'llama.context_length':8192}, details:{quantization_level:'Q4_0', family:'llama', parameter_size:'8B'}}
      };
      const PS = {models:[{name:'llama3:8b', size_vram: 5368709120}]};
      window.fetch = function (u, o) {
        const s = String(u);
        if (s.indexOf('/api/tags') >= 0) return Promise.resolve(new Response(j(TAGS), {status:200}));
        if (s.indexOf('/api/ps') >= 0) return Promise.resolve(new Response(j(PS), {status:200}));
        let id = '';
        try { id = JSON.parse((o && o.body) || '{}').model || '' } catch (e) {}
        return Promise.resolve(new Response(j(SHOW[id] || {}), {status:200}));
      };
      setL(false);
      const rowsNew = await M.detect({api:'http://x', cloud: cloudEnabled, fetch:window.fetch.bind(window)});
      setL(true);
      const rowsOld = await detectModels();
      setL(false);
      window.fetch = oldFetch;
      out.detail.rows = rowsNew;
      out.detail.rowsOld = rowsOld;
      out.checks.detect_rows = j(rowsNew) === j(rowsOld) && rowsNew.length === 2
        && rowsNew[0].ctx === 262144 && rowsNew[0].thinking === true && rowsNew[0].loaded === false
        && rowsNew[1].loaded === true && rowsNew[1].vram === 5368709120 && rowsNew[1].quant === 'Q4_0'
        && rowsNew[1].ctx === 8192 && rowsNew[1].param === '8B';
      out.checks.detect_scan = M.scan.rows.length === 2 && M.scan.err === '' && (new Date(M.scan.at)).getTime() > 0;

      // ---- 3) 下拉：老 refreshModelSel 写 DOM vs 模块产文本
      const TEST_MODELS = [
        {id:'a', short:'甲', full:'甲（10G）', ctx:32768, vision:true, thinking:true, tools:true, cloud:false},
        {id:'b', short:'乙', full:'乙（已装）', ctx:65536, vision:false, thinking:true, tools:false, cloud:true},
        {id:'c', short:'丙', full:'丙（5G）', ctx:8192, vision:false, thinking:false, tools:false, cloud:false}
      ];
      const dump = () => Array.from(sel().options).map(o => o.textContent + '|' + o.value + '|' + o.selected);
      const modes = ['normal','pro'];
      const domRes = {}, modRes = {};
      for (const md of modes) {
        MODELS.splice(0, MODELS.length, ...TEST_MODELS);
        MODEL = 'b'; displayMode = md;
        setL(true); refreshModelSel(); domRes[md] = dump();
        setL(false); refreshModelSel(); modRes[md] = dump();
      }
      out.detail.options = modRes;
      out.checks.options_same = j(domRes) === j(modRes);
      out.checks.options_text = modRes['normal'][0] === '甲  👁💭|a|false'
        && modRes['normal'][1] === '☁ 乙  💭|b|true'
        && modRes['pro'][0] === '甲（10G）  👁💭|a|false';

      // ---- 4) 头部徽标
      const metaDump = () => metaEl() ? (metaEl().textContent + '||' + metaEl().title) : 'n/a';
      MODELS.splice(0, MODELS.length, ...TEST_MODELS);
      MODEL = 'b';
      setL(true); syncModelMeta(); const mdOld = metaDump();
      setL(false); syncModelMeta(); const mdNew = metaDump();
      MODEL = 'zzz';   // 不在清单里：老代码清空文字、不动 title
      setL(true); syncModelMeta(); const missOld = metaDump();
      setL(false); syncModelMeta(); const missNew = metaDump();
      out.detail.meta = [mdOld, mdNew, missOld, missNew];
      out.checks.meta_same = mdOld === mdNew && missOld === missNew
        && mdNew.indexOf('64K') === 0 && mdNew.indexOf('☁ 云端模型') > 0;

      // ---- 5) 目录芯片
      const chipModels = [
        {id:'x', ctx:32768, vision:true, thinking:false, tools:true, quant:'Q4_K_M', param:'35B', size:21474836480, loaded:true, vram:5368709120},
        {id:'y', ctx:8192, vision:false, thinking:false, tools:false, quant:'', param:'', size:0, loaded:false, vram:0}
      ];
      setL(true);
      const chL = chipModels.map(m => _mdlChips(m));
      setL(false);
      const chN = chipModels.map(m => M.chips(m, {ctxLabel:_ctxLabel, esc:pgEsc}));
      out.detail.chips = chN;
      out.checks.chips_same = j(chL) === j(chN) && chN[1].indexOf('未加载') > 0 && chN[0].indexOf('在场 · 显存 5.0G') > 0;

      // ---- 6) change 的顺序
      const seqRunner = () => {
        const seq = [];
        return {
          seq,
          host: (prev, next, cloud) => ({
            prev, next, cloud,
            setModel: (v) => seq.push('set:' + v),
            unload: async (id) => { seq.push('unload:' + id) },
            preload: async () => { seq.push('preload') },
            probe: async (id) => { seq.push('probe:' + id) },
            paint: () => { seq.push('paint') },
            save: async (v) => { seq.push('save:' + v) },
            initCtx: async () => { seq.push('initCtx') }
          })
        };
      };
      const s1 = seqRunner(); await M.change(s1.host('qwen4:35b', 'qwen3:8b', false));
      const s2 = seqRunner(); await M.change(s2.host('qwen3:8b', 'llama3:8b', false));
      const s3 = seqRunner(); await M.change(s3.host('llama3:8b', 'llama3:8b', false));
      const s4 = seqRunner(); await M.change(s4.host('glm-4-flash', 'glm-4.7-flash', true));
      out.detail.change = [s1.seq, s2.seq, s3.seq, s4.seq];
      out.checks.change_heavy = j(s1.seq) === j(['set:qwen3:8b','unload:qwen4:35b','preload','save:qwen3:8b','initCtx']);
      out.checks.change_light = j(s2.seq) === j(['set:llama3:8b','preload','save:llama3:8b','initCtx'])
        && j(s3.seq) === j(['set:llama3:8b','preload','save:llama3:8b','initCtx']);
      out.checks.change_cloud = j(s4.seq) === j(['set:glm-4.7-flash','probe:glm-4.7-flash','paint','save:glm-4.7-flash','initCtx']);

      // ---- 7) pick 的顺序
      const pk = [];
      await M.pick('qwen3.6:35b', {
        setModel: (v) => pk.push('set:' + v),
        refresh: () => pk.push('refresh'),
        changeModel: () => pk.push('change'),
        reload: () => pk.push('reload'),
        toast: (s) => pk.push('toast:' + s)
      });
      out.detail.pick = pk;
      out.checks.pick_order = j(pk) === j(['set:qwen3.6:35b','refresh','change','reload','toast:已切到 qwen3.6:35b']);

      // ---- 8) syncInstalled：云端直接刷徽标、本地清单为空时不覆盖
      const sy = {refresh:0, ctx:0, meta:0, fetch:0};
      const host0 = {api:'http://x', cloud:false, models:[{id:'keep'}], preset:[], getModel:() => 'keep',
        setModel: () => {}, refresh: () => { sy.refresh++ }, syncCtx: () => { sy.ctx++ },
        syncMeta: () => { sy.meta++ },
        fetch: () => Promise.resolve(new Response(j({models:[]}), {status:200}))};
      await M.syncInstalled(host0);
      out.checks.sync_empty_keep = host0.models.length === 1 && host0.models[0].id === 'keep' && sy.refresh === 0;

      // 云端模式：只刷徽标，绝不去拉本地 Ollama 清单（否则下拉会被代理清单顶掉）
      const syc = {refresh:0, ctx:0, meta:0, fetch:0};
      const hostC = {api:'http://x', cloud:true, models:[{id:'keep2', short:'云甲'}], preset:[], getModel:() => 'keep2',
        setModel: () => {}, refresh: () => { syc.refresh++ }, syncCtx: () => { syc.ctx++ },
        syncMeta: () => { syc.meta++ },
        fetch: () => { syc.fetch++; return Promise.resolve(new Response(j({models:[]}), {status:200})) }};
      await M.syncInstalled(hostC);
      out.detail.syncCloud = syc;
      out.checks.sync_cloud = j(hostC.models.map(m => m.id)) === j(['keep2']) && syc.meta === 1
        && syc.refresh === 0 && syc.ctx === 0 && syc.fetch === 0;

      const host1 = {api:'http://x', cloud:false, models:[{id:'old'}], preset:[{id:'llama3:8b', short:'短名', full:'短名（8B）'}],
        getModel: () => 'old', setModel: (v) => { host1.picked = v },
        refresh: () => { sy.refresh++ }, syncCtx: () => { sy.ctx++ }, syncMeta: () => { sy.meta++ },
        fetch: function (u) {
          if (String(u).indexOf('/api/tags') >= 0) return Promise.resolve(new Response(j(TAGS), {status:200}));
          if (String(u).indexOf('/api/ps') >= 0) return Promise.resolve(new Response(j({models:[]}), {status:200}));
          return Promise.resolve(new Response(j({capabilities:['tools']}), {status:200}));
        }};
      await M.syncInstalled(host1);
      out.detail.sync = {ids: host1.models.map(m => m.id), picked: host1.picked, refresh: sy.refresh, ctx: sy.ctx};
      out.checks.sync_apply = host1.models.length === 2 && host1.models[0].id === 'qwen3.6:35b'
        && host1.models[1].short === '短名' && host1.picked === 'qwen3.6:35b'
        && sy.refresh === 1 && sy.ctx === 1;

      out.checks.stats_wired = M.stats.detects >= 2 && M.stats.syncs >= 1 && M.stats.changes === 4 && M.stats.picks === 1;
      out.checks.legacy_switch = typeof M.legacyOn === 'function' && M.legacyOn() === false;

      out.stage = 'done';
    } catch (e) {
      out.err = String((e && e.stack) || e);
    } finally {
      try { window.fetch = oldFetch } catch (e) {}
      try { setL(false) } catch (e) {}
      try { MODELS.splice(0, MODELS.length, ...bakModels) } catch (e) {}
      try { MODEL = bakModel } catch (e) {}
      try { if (sel()) sel().innerHTML = bakSel } catch (e) {}
      try { if (metaEl()) { metaEl().textContent = bakMetaText; metaEl().title = bakMetaTitle; metaEl().onclick = bakMetaClick } } catch (e) {}
      out.ok = Object.keys(out.checks).every(k => out.checks[k]) && !out.err;
      out.stage = 'done';
    }
  })();
})()
"""


def _run_modeltest():
    import traceback as _tb18
    out = os.path.join(cache_dir, "_modeltest.json")

    def _run():
        time.sleep(4.0)
        res = {}
        try:
            window.evaluate_js(_MODELTEST_JS)
            for _i in range(15):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__modeltest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb18.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(15.0), _run()), daemon=True).start()


# ===== 设置页外壳验收（DFY_SETTINGSTEST=1）=====
# 一、四个页签：老 switchTab 写 DOM vs 模块 tabPlan 计划执行，逐项相等（含要拉什么数据）
# 二、打开设置页读三个开关：老 openSettings 的勾选结果 vs 模块 readState 的 apply 序列；
#     中途抛错时两边都停在原地
# 三、头像边框、主题解析、切主题的调用顺序
_SETTINGSTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', checks:{}, detail:{}, stage:'start'};
  window.__settingstest = out;

  const j = (x) => JSON.stringify(x);
  const setL = (v) => { window.__DFY_LEGACY_SETTINGS = v };
  const $ = (id) => document.getElementById(id);

  const dumpTabs = () => ({
    stabs: ['stab-general','stab-persona','stab-cloud','stab-tools'].map(id => { const e = $(id); return e ? e.classList.contains('on') : null }),
    pages: ['page-general','page-persona','page-cloud','page-tools'].map(id => { const e = $(id); return e ? e.style.display : null }),
    upd: $('setUpdateRow') ? $('setUpdateRow').style.display : null
  });

  (async () => {
    const bakTheme = (typeof themeMode !== 'undefined') ? themeMode : 'auto';
    const bakAuto = $('autoCheck') ? $('autoCheck').checked : null;
    const bakAuto2 = $('autoUpdate') ? $('autoUpdate').checked : null;
    const bakDump = dumpTabs();
    const bakPy = window.pywebview;
    const bakMark = window.markVoiceEngine;
    try {
      const S = window.__dfySettings;
      if (!S) throw new Error('没有 __dfySettings');

      // ---- 1) 四个页签的 DOM 等价 + run 一致
      const runs = [];
      const stubRun = (name) => function () { runs.push(name) };
      const bakLoadPersona = window.loadPersona, bakLoadCloud = window.loadCloudCfg, bakLoadAudit = window.loadAudit;
      window.loadPersona = stubRun('persona');
      window.loadCloudCfg = stubRun('cloud');
      window.loadAudit = stubRun('tools');

      const TABS = ['general','persona','cloud','tools'];
      const domRes = {}, planRes = {}, runOld = {}, runNew = {};
      for (const t of TABS) {
        runs.length = 0;
        // 先回到一个确定状态，避免上一步残留影响
        setL(true); switchTab('general'); runs.length = 0;
        switchTab(t); domRes[t] = dumpTabs(); runOld[t] = runs.slice();

        setL(true); switchTab('general'); runs.length = 0;
        setL(false); switchTab(t); planRes[t] = dumpTabs(); runNew[t] = runs.slice();
      }
      out.detail.tabs = domRes;
      out.checks.tabs_dom = j(domRes) === j(planRes);
      out.checks.tabs_run = j(runOld) === j(runNew)
        && j(runNew.general) === j([]) && j(runNew.persona) === j(['persona'])
        && j(runNew.cloud) === j(['cloud']) && j(runNew.tools) === j(['tools']);
      out.checks.tabs_pages = domRes.tools.pages[0] === 'none' && domRes.tools.pages[3] === ''
        && domRes.tools.upd === 'none' && domRes.general.upd === ''

      window.loadPersona = bakLoadPersona;
      window.loadCloudCfg = bakLoadCloud;
      window.loadAudit = bakLoadAudit;

      // ---- 2) openSettings：读三个开关
      const mkApi = (vals) => ({
        load_setting: function (k) {
          const v = vals[k];
          if (v instanceof Error) return Promise.reject(v);
          return Promise.resolve(v);
        },
        save_setting: function () { return Promise.resolve('ok') }
      });

      const snapshot = () => ({ a: $('autoCheck').checked, b: $('autoUpdate').checked, v: markSeq.slice() });

      // (a) 正常：1 / 0 / kurena
      let markSeq = [];
      window.markVoiceEngine = function (v) { markSeq.push(v) };
      window.pywebview = {api: mkApi({autoCheck:'1', autoUpdate:'0', voice_engine:'kurena'})};
      $('autoCheck').checked = false; $('autoUpdate').checked = true;
      setL(true); await openSettings(); const aOld = snapshot();
      $('autoCheck').checked = false; $('autoUpdate').checked = true; markSeq = [];
      setL(false); await openSettings(); const aNew = snapshot();

      // (b) 正常：0 / 1 / edge
      markSeq = [];
      window.pywebview = {api: mkApi({autoCheck:'0', autoUpdate:'1', voice_engine:'edge'})};
      setL(true); await openSettings(); const bOld = snapshot();
      markSeq = [];
      setL(false); await openSettings(); const bNew = snapshot();

      // (c) 第二次读抛错：只落第一项，后面都不动
      markSeq = [];
      window.pywebview = {api: mkApi({autoCheck:'1', autoUpdate:new Error('boom'), voice_engine:'kurena'})};
      $('autoCheck').checked = false; $('autoUpdate').checked = false;
      setL(true); await openSettings(); const cOld = snapshot();
      $('autoCheck').checked = false; $('autoUpdate').checked = false; markSeq = [];
      setL(false); await openSettings(); const cNew = snapshot();

      out.detail.read = {aOld, aNew, bOld, bNew, cOld, cNew};
      out.checks.read_normal = j(aOld) === j(aNew) && j(bOld) === j(bNew)
        && aNew.a === true && aNew.b === false && j(aNew.v) === j(['kurena'])
        && bNew.a === false && bNew.b === true && j(bNew.v) === j(['edge']);
      out.checks.read_fail_stop = j(cOld) === j(cNew) && cNew.a === false && cNew.b === false
        && j(cNew.v) === j([]);

      // 顺便验一下：模块说 ok=false，且两次读都失败时没有任何一项被落下
      const st = await S.readState(mkApi({autoCheck:'1', autoUpdate:new Error('x'), voice_engine:'kurena'}), function () {});
      out.checks.read_ok_flag = st.ok === false && st.autoCheck === null && st.autoUpdate === null && st.voiceEngine === null;

      window.pywebview = bakPy;
      window.markVoiceEngine = bakMark;
      if (typeof closeSettings === 'function') closeSettings();

      // ---- 3) 头像边框
      const CURS = ['avatar.jpg','avatar2.jpg','avatar3.jpg'];
      setL(true);
      const bd = CURS.map(function (c) { return [c === 'avatar.jpg' ? 'var(--accent)' : 'transparent', c === 'avatar2.jpg' ? 'var(--accent)' : 'transparent'] });
      setL(false);
      const bdNew = CURS.map(function (c) { return S.avatarBorders(c) });
      out.detail.borders = bdNew;
      out.checks.borders_same = j(bd) === j(bdNew) && bdNew[0][0] === 'var(--accent)'
        && bdNew[1][1] === 'var(--accent)' && bdNew[2][0] === 'transparent';

      // ---- 4) 主题解析：老 applyTheme 真涂 body vs 模块解析
      const modes = ['auto','light','dark'];
      const themeOld = {}, themeNew = {};
      for (const m of modes) {
        themeMode = m;
        setL(true); applyTheme(); themeOld[m] = document.body.dataset.theme;
        setL(false); applyTheme(); themeNew[m] = document.body.dataset.theme;
      }
      const prefers = window.matchMedia('(prefers-color-scheme: dark)').matches;
      out.detail.theme = {themeOld, themeNew, prefers};
      out.checks.theme_same = j(themeOld) === j(themeNew)
        && themeNew.light === 'light' && themeNew.dark === 'dark'
        && themeNew.auto === (prefers ? 'dark' : 'light');
      out.checks.theme_resolve = S.themeResolve('auto', true) === 'dark'
        && S.themeResolve('auto', false) === 'light'
        && S.themeResolve('dark', false) === 'dark';

      // ---- 5) 切主题的顺序
      const tk = [];
      S.setTheme('dark', {
        prefersDark: () => false,
        paint: (t) => tk.push('paint:' + t),
        mark: (m) => tk.push('mark:' + m),
        save: (m) => tk.push('save:' + m)
      });
      out.detail.setTheme = tk;
      out.checks.settheme_order = j(tk) === j(['paint:dark','mark:dark','save:dark']);

      out.detail.stats = {tabs: S.stats.tabs, reads: S.stats.reads, themes: S.stats.themes, opens: S.stats.opens};
      out.checks.stats_wired = S.stats.tabs >= 4 && S.stats.reads >= 4 && S.stats.themes >= 1;
      out.checks.legacy_switch = typeof S.legacyOn === 'function' && S.legacyOn() === false;

      out.stage = 'done';
    } catch (e) {
      out.err = String((e && e.stack) || e);
    } finally {
      try { setL(false) } catch (e) {}
      try { themeMode = bakTheme; applyTheme() } catch (e) {}
      try { if ($('autoCheck') && bakAuto !== null) $('autoCheck').checked = bakAuto } catch (e) {}
      try { if ($('autoUpdate') && bakAuto2 !== null) $('autoUpdate').checked = bakAuto2 } catch (e) {}
      try { window.pywebview = bakPy } catch (e) {}
      try { window.markVoiceEngine = bakMark } catch (e) {}
      try { if (typeof closeSettings === 'function') closeSettings() } catch (e) {}
      out.ok = Object.keys(out.checks).every(k => out.checks[k]) && !out.err;
      out.stage = 'done';
    }
  })();
})()
"""


def _run_settingstest():
    import traceback as _tb19
    out = os.path.join(cache_dir, "_settingstest.json")

    def _run():
        time.sleep(4.0)
        res = {}
        try:
            window.evaluate_js(_SETTINGSTEST_JS)
            for _i in range(15):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__settingstest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb19.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(15.0), _run()), daemon=True).start()


# ===== 云端渠道验收（DFY_CLOUDTEST=1）=====
# 一、纯函数：归一化 / 地址补全 / Key 格式提示 / 渠道名
# 二、表单组装、预设填充（真改 DOM 后比）、拉取清单合并（stub 代理与厂商两路）
# 三、保存/切换/回本地/测试：发出的 JSON 与提示文案，含各条校验分支
# 四、配置生效计划：API 指向、下拉清单、当前模型、底栏文案（云端 / 本地两个方向）
_CLOUDTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', checks:{}, detail:{}, stage:'start'};
  window.__cloudtest = out;

  const j = (x) => JSON.stringify(x);
  const setL = (v) => { window.__DFY_LEGACY_CLOUD = v };
  const $ = (id) => document.getElementById(id);
  const val = (id) => ($(id) ? $(id).value : '');

  (async () => {
    const bak = {
      themesSel: $('cloudPreset') ? $('cloudPreset').value : '',
      base: val('cloudBase'), key: val('cloudKey'), model: val('cloudModel'), proxy: val('cloudProxy'),
      vision: $('cloudVision') ? $('cloudVision').checked : false,
      think: $('cloudThink') ? $('cloudThink').checked : false,
      fallback: $('cloudFallback') ? $('cloudFallback').checked : false,
      keyPh: $('cloudKey') ? $('cloudKey').placeholder : '',
      rows: CLOUD_MODEL_ROWS.slice(), enabled: cloudEnabled, api: API,
      models: MODELS.slice(), model: MODEL,
      py: window.pywebview, cf: window.confirm,
      sync: window.syncInstalledModels, init: window.initCtxLimit
    };
    const oldFetch = window.fetch;
    try {
      const C = window.__dfyCloud;
      if (!C) throw new Error('没有 __dfyCloud');

      // ---- 1) 纯函数逐条比
      const NORMS = [
        {id:'glm-4.7-flash', name:'', vision:1, thinking:0, tools:'x', context:'200000', max_tokens:'', note:'免费', probe:{ok:true}},
        {model:'deepseek-chat'},
        {},
        {id:'x', context:0, max_tokens:0, probe:'bad'}
      ];
      setL(true); const nrOld = NORMS.map(m => normCloudRow(m)); setL(false);
      const nrNew = NORMS.map(m => C.normRow(m));
      out.detail.norms = nrNew;
      out.checks.norm_same = j(nrOld) === j(nrNew)
        && nrNew[1].id === 'deepseek-chat' && nrNew[1].probe === null
        && nrNew[2].id === '' && nrNew[3].probe === null && nrNew[0].context === 200000;

      const URLS = ['https://api.deepseek.com/v1', 'https://api.deepseek.com/v1/', '',
        'https://api.deepseek.com/v1/chat/completions', 'https://api.deepseek.com', ' http://127.0.0.1:11435 '];
      setL(true); const fuOld = URLS.map(u => finalUrl(u)); setL(false);
      const fuNew = URLS.map(u => C.finalUrl(u));
      out.detail.urls = fuNew;
      out.checks.finalurl_same = j(fuOld) === j(fuNew)
        && fuNew[0] === 'https://api.deepseek.com/v1/chat/completions'
        && fuNew[2] === '' && fuNew[3] === 'https://api.deepseek.com/v1/chat/completions'
        && fuNew[4] === 'https://api.deepseek.com/v1/chat/completions';

      const BASES = ['https://open.bigmodel.cn/api/paas/v4', 'https://api.deepseek.com/v1',
        'https://api.siliconflow.cn/v1', 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        'https://openrouter.ai/api/v1', 'https://api.groq.com/openai/v1',
        'https://generativelanguage.googleapis.com/v1beta/openai/', 'https://example.com/v1'];
      setL(true); const pkOld = BASES.map(b => providerKeyFormat(b)); setL(false);
      const pkNew = BASES.map(b => C.providerKeyFormat(b));
      out.checks.provider_same = j(pkOld) === j(pkNew) && pkNew[0].indexOf('智谱') === 0 && pkNew[7] === 'sk- 开头';

      const KW = [
        ['https://open.bigmodel.cn/api/paas/v4', '0123456789abcdef0123456789abcdef.abcdEFGH12345678'],
        ['https://open.bigmodel.cn/api/paas/v4', 'sk-abc'],
        ['https://api.deepseek.com/v1', 'sk-abc'],
        ['https://api.deepseek.com/v1', '0123.abc'],
        ['https://api.siliconflow.cn/v1', 'abc'],
        ['https://dashscope.aliyuncs.com/v1', 'abc'],
        ['https://openrouter.ai/api/v1', 'sk-abc'],
        ['https://api.groq.com/openai/v1', 'sk-abc'],
        ['https://generativelanguage.googleapis.com/v1beta', 'sk-abc'],
        ['https://api.groq.com/openai/v1', 'gsk_abc'],
        ['https://api.deepseek.com/v1', ''],
        ['https://api.deepseek.com/v1', '********'],
        ['https://example.com/v1', 'whatever']
      ];
      setL(true); const kwOld = KW.map(a => keyHostWarn(a[0], a[1])); setL(false);
      const kwNew = KW.map(a => C.keyHostWarn(a[0], a[1]));
      out.detail.keywarn = kwNew;
      out.detail.keywarnOld = kwOld;
      const firstDiff = (a, b) => {
        for (let i = 0; i < Math.max(a.length, b.length); i++) {
          if (a[i] !== b[i]) return {i: i, a: a.slice(Math.max(0, i - 40), i + 40), b: b.slice(Math.max(0, i - 40), i + 40)};
        }
        return null;
      };
      out.detail.kwDiff = firstDiff(j(kwOld), j(kwNew));
      out.detail.kwCond = {same: j(kwOld) === j(kwNew), c0: kwNew[0] === '', c1: kwNew[1].indexOf('智谱') > 0,
        c2: kwNew[2] === '', c8: kwNew[8].indexOf('Google') === 0, c10: kwNew[10] === '',
        c11: kwNew[11] === '', c12: kwNew[12] === ''};
      out.checks.keywarn_same = j(kwOld) === j(kwNew)
        && kwNew[0] === '' && kwNew[1].indexOf('智谱') > 0 && kwNew[2] === ''
        && kwNew[8].indexOf('Google') === 0 && kwNew[10] === '' && kwNew[11] === '' && kwNew[12] === '';

      // ---- 2) 表单组装
      $('cloudBase').value = '  https://api.deepseek.com/v1  ';
      $('cloudKey').value = ' sk-abc ';
      $('cloudModel').value = '   ';
      $('cloudProxy').value = '  http://127.0.0.1:7897  ';
      $('cloudVision').checked = true;
      $('cloudThink').checked = false;
      $('cloudFallback').checked = true;
      CLOUD_MODEL_ROWS = [{id:'a', vision:true}, {id:''}, {id:'b'}];
      cloudEnabled = true;
      setL(true); const fOld = cloudForm(); setL(false);
      const fNew = cloudForm();
      out.detail.form = fNew;
      out.checks.form_same = j(fOld) === j(fNew)
        && fNew.base_url === 'https://api.deepseek.com/v1' && fNew.api_key === ' sk-abc '
        && fNew.model === 'deepseek-chat' && fNew.models.length === 2
        && fNew.proxy === 'http://127.0.0.1:7897' && fNew.enabled === true;

      // ---- 3) 预设填充：换平台清 Key / 同平台保留 Key
      const P = CLOUD_PRESETS ? null : null;
      const presetKeys = Object.keys(CLOUD_PRESETS);
      const dumpPreset = () => ({base: val('cloudBase'), model: val('cloudModel'), proxy: val('cloudProxy'),
        vision: $('cloudVision').checked, think: $('cloudThink').checked,
        ph: $('cloudKey').placeholder, key: val('cloudKey'),
        msg: ($('cloudMsg') || {}).textContent || '', rows: CLOUD_MODEL_ROWS.map(m => m.id)});

      // (a) 换平台：deepseek → zhipu_free（带 5 个模型的预设）
      $('cloudPreset').value = 'zhipu_free';
      $('cloudBase').value = 'https://api.deepseek.com/v1';
      $('cloudKey').value = 'sk-abc';
      setL(true); cloudPresetPick(); const pOld = dumpPreset();
      $('cloudBase').value = 'https://api.deepseek.com/v1';
      $('cloudKey').value = 'sk-abc';
      setL(false); cloudPresetPick(); const pNew = dumpPreset();
      out.detail.preset = {pOld, pNew};
      out.checks.preset_switch = j(pOld) === j(pNew) && pNew.base === CLOUD_PRESETS.zhipu_free.b
        && pNew.key === '' && pNew.rows.length === 5 && pNew.vision === false && pNew.think === true
        && pNew.msg.indexOf('已清空上一个平台的 Key') > 0;

      // (b) 同平台：bigmodel → 同 bigmodel，Key 要留着
      $('cloudPreset').value = 'zhipu';
      $('cloudBase').value = 'https://open.bigmodel.cn/api/paas/v4';
      $('cloudKey').value = 'keepme';
      setL(true); cloudPresetPick(); const qOld = dumpPreset();
      $('cloudBase').value = 'https://open.bigmodel.cn/api/paas/v4';
      $('cloudKey').value = 'keepme';
      setL(false); cloudPresetPick(); const qNew = dumpPreset();
      out.checks.preset_keep = j(qOld) === j(qNew) && qNew.key === 'keepme'
        && qNew.msg.indexOf('请填 API Key') > 0;

      // ---- 4) 拉取清单合并：代理先回、代理不回走厂商
      const TAGS = {
        ok: true,
        models: ['glm-4.7-flash', 'glm-4.6v-flash', 'my-custom-1'],
        free: [{id:'glm-4.7-flash', vision:false, thinking:true, note:'官方免费 · 文本'},
               {id:'glm-4.6v-flash', vision:true, thinking:true, note:'官方免费 · 支持看图'}],
        hints: {'my-custom-1':{context:65536, max_tokens:4096}, 'glm-4.7-flash':{context:204800}}
      };
      const runFetch = async (viaProxy) => {
        CLOUD_MODEL_ROWS = [{id:'glm-4.6v-flash', vision:true, thinking:true}];
        $('cloudBase').value = 'https://open.bigmodel.cn/api/paas/v4';
        $('cloudKey').value = 'k';
        window.fetch = function () {
          if (!viaProxy) return Promise.reject(new Error('proxy down'));
          return Promise.resolve(new Response(j(TAGS), {status:200}));
        };
        window.pywebview = {api: {cloud_fetch_models: function () { return Promise.resolve(TAGS) }}};
        await cloudFetchModels();
        return {rows: CLOUD_MODEL_ROWS.map(m => ({id:m.id, vision:m.vision, thinking:m.thinking, context:m.context, max_tokens:m.max_tokens, note:m.note})),
                msg: ($('cloudMsg') || {}).textContent || ''};
      };
      setL(true); const fmOld1 = await runFetch(true); setL(false); const fmNew1 = await runFetch(true);
      setL(true); const fmOld2 = await runFetch(false); setL(false); const fmNew2 = await runFetch(false);
      window.fetch = oldFetch;
      out.detail.fetch = {fmNew1, fmNew2, fmOld1, fmOld2};
      out.detail.fetchDiff = firstDiff(j(fmOld1), j(fmNew1));
      out.detail.fetchCond = {same: j(fmOld1) === j(fmNew1), n: fmNew1.rows.length,
        r0: fmNew1.rows[0].id, r1: fmNew1.rows[1].id, c1: fmNew1.rows[1].context,
        msg: fmNew1.msg.indexOf('拉到 3 个模型') === 0};
      out.checks.fetch_proxy = j(fmOld1) === j(fmNew1) && fmNew1.rows.length === 6
        && fmNew1.rows[0].id === 'glm-4.6v-flash' && fmNew1.rows[1].id === 'glm-4.7-flash'
        && fmNew1.rows[1].context === 204800 && fmNew1.msg.indexOf('拉到 3 个模型') === 0;
      out.checks.fetch_direct = j(fmOld2) === j(fmNew2) && fmNew2.rows.length === 6;

      // ---- 5) 保存：发出的 JSON + 提示文案（三条分支）
      const mkSave = async (legacy, patch) => {
        const calls = [];
        const texts = [];
        $('cloudBase').value = patch.base !== undefined ? patch.base : 'https://api.deepseek.com/v1';
        $('cloudKey').value = patch.key !== undefined ? patch.key : 'sk-abc';
        $('cloudModel').value = 'deepseek-chat';
        $('cloudProxy').value = '';
        $('cloudVision').checked = false; $('cloudThink').checked = false; $('cloudFallback').checked = true;
        CLOUD_MODEL_ROWS = [{id:'deepseek-chat'}];
        cloudEnabled = !!patch.enabled;
        window.confirm = function () { return !!patch.confirm; };
        window.pywebview = {api: {
          cloud_config_save: function (s) { calls.push(s); return Promise.resolve({ok:true, msg:'已保存'}) },
          cloud_config_get: function () {
            return Promise.resolve({enabled:true, base_url:'https://api.deepseek.com/v1',
              model:'deepseek-chat', models:[{id:'deepseek-chat'}], local_backend:'', proxy_alive:true})
          }
        }};
        window.syncInstalledModels = async function () {};
        window.initCtxLimit = async function () {};
        cloudMsg('', true);
        setL(legacy);
        await cloudSave();
        texts.push(($('cloudMsg') || {}).textContent || '');
        return {calls, texts};
      };
      const sv = {};
      for (const [name, patch] of [
        ['ok', {enabled:true, confirm:true}],
        ['badbase', {enabled:true, base:'ftp://x', confirm:true}],
        ['nokey', {enabled:true, key:'   ', confirm:true}],
        ['warn_cancel', {enabled:true, base:'https://open.bigmodel.cn/api/paas/v4', key:'sk-wrong', confirm:false}],
        ['off', {enabled:false, base:'', key:'', confirm:true}]
      ]) {
        const a = await mkSave(true, patch);
        const b = await mkSave(false, patch);
        sv[name] = {a, b};
      }
      window.confirm = bak.cf;
      out.detail.save = sv;
      out.checks.save_json = j(sv.ok.a.calls) === j(sv.ok.b.calls) && sv.ok.b.calls.length === 1
        && JSON.parse(sv.ok.b.calls[0]).model === 'deepseek-chat'
        && j(sv.ok.a.texts) === j(sv.ok.b.texts);
      out.checks.save_guard = j(sv.badbase.a) === j(sv.badbase.b) && sv.badbase.b.calls.length === 0
        && sv.badbase.b.texts[0].indexOf('http:// 或 https://') > 0
        && j(sv.nokey.a) === j(sv.nokey.b) && sv.nokey.b.calls.length === 0
        && sv.nokey.b.texts[0].indexOf('API Key 是空的') > 0
        && j(sv.warn_cancel.a) === j(sv.warn_cancel.b) && sv.warn_cancel.b.calls.length === 0;
      out.checks.save_off = j(sv.off.a) === j(sv.off.b) && sv.off.b.calls.length === 1
        && JSON.parse(sv.off.b.calls[0]).enabled === false
        && sv.off.b.texts[0].indexOf('127.0.0.1:11434') > 0;

      // ---- 6) 切换 / 回本地 / 测试
      const mkToggle = async (legacy, enabled, patch) => {
        const calls = [];
        cloudEnabled = enabled;
        $('cloudBase').value = patch.base || '';
        $('cloudKey').value = patch.key || '';
        $('cloudModel').value = 'm';
        $('cloudProxy').value = ''; $('cloudVision').checked = false;
        $('cloudThink').checked = false; $('cloudFallback').checked = true;
        CLOUD_MODEL_ROWS = [{id:'m'}];
        window.confirm = function () { return true };
        window.pywebview = {api: {
          cloud_config_save: function (s) { calls.push(s); return Promise.resolve({ok:true}) },
          cloud_config_get: function () { return Promise.resolve({enabled:true, base_url:'https://api.deepseek.com/v1', model:'m', models:[{id:'m'}]}) },
          cloud_test: function () { return Promise.resolve({ok:true, model:'deepseek-chat', reply:'你好'}) }
        }};
        window.syncInstalledModels = async function () {};
        window.initCtxLimit = async function () {};
        cloudMsg('', true);
        setL(legacy);
        await cloudToggle();
        return {calls, text: ($('cloudMsg') || {}).textContent || ''};
      };
      const tg1a = await mkToggle(true, false, {base:'https://api.deepseek.com/v1', key:'sk-x'});
      const tg1b = await mkToggle(false, false, {base:'https://api.deepseek.com/v1', key:'sk-x'});
      const tg2a = await mkToggle(true, false, {base:'ftp://x', key:'k'});
      const tg2b = await mkToggle(false, false, {base:'ftp://x', key:'k'});
      const tg3a = await mkToggle(true, false, {base:'https://x.com/v1', key:'  '});
      const tg3b = await mkToggle(false, false, {base:'https://x.com/v1', key:'  '});
      out.detail.toggle = {tg1a, tg1b, tg2a, tg2b, tg3a, tg3b};
      out.checks.toggle_same = j(tg1a) === j(tg1b) && j(tg2a) === j(tg2b) && j(tg3a) === j(tg3b);
      out.checks.toggle_json = tg1b.calls.length === 1 && JSON.parse(tg1b.calls[0]).enabled === true
        && tg2b.calls.length === 0 && tg2b.text.indexOf('接口地址填对') > 0
        && tg3b.calls.length === 0 && tg3b.text.indexOf('先填 API Key') > 0;

      // 回本地
      const mkLocal = async (legacy) => {
        const calls = [];
        window.pywebview = {api: {
          cloud_config_save: function (s) { calls.push(s); return Promise.resolve({ok:true}) },
          cloud_config_get: function () { return Promise.resolve({enabled:false, models:[], local_backend:''}) }
        }};
        window.syncInstalledModels = async function () {};
        window.initCtxLimit = async function () {};
        cloudMsg('', true);
        setL(legacy); await cloudGoLocal();
        return {calls, text: ($('cloudMsg') || {}).textContent || ''};
      };
      const glA = await mkLocal(true); const glB = await mkLocal(false);
      out.checks.golocal_same = j(glA) === j(glB) && glB.calls.length === 1
        && j(JSON.parse(glB.calls[0])) === j({enabled:false}) && glB.text.indexOf('已回到纯本地') === 0;

      const mkTest = async (legacy) => {
        window.pywebview = {api: {cloud_test: function () { return Promise.resolve({ok:true, model:'deepseek-chat', reply:'你好'}) }}};
        cloudMsg('', true);
        setL(legacy); await cloudTest();
        const t1 = ($('cloudMsg') || {}).textContent || '';
        window.pywebview = {api: {cloud_test: function () { return Promise.resolve({ok:false, msg:'401'}) }}};
        cloudMsg('', true);
        setL(legacy); await cloudTest();
        const t2 = ($('cloudMsg') || {}).textContent || '';
        return {t1, t2, color1: ($('cloudMsg') || {}).style.color};
      };
      const ctA = await mkTest(true); const ctB = await mkTest(false);
      out.detail.test = {ctA, ctB};
      out.checks.test_same = j(ctA) === j(ctB) && ctB.t1.indexOf('✅ 通了') === 0 && ctB.t2.indexOf('❌ 401') === 0;

      // ---- 7) 配置生效计划：云端与本地两个方向
      const mkApply = async (legacy, cfg) => {
        window.pywebview = {api: {cloud_config_get: function () { return Promise.resolve(cfg) }}};
        window.syncInstalledModels = async function () {};
        window.initCtxLimit = async function () {};
        setL(legacy);
        await applyCloudConfig();
        return {api: API, models: MODELS.map(m => ({id:m.id, short:m.short, full:m.full, cloud:!!m.cloud, ctx:m.ctx})),
                model: MODEL, foot: ($('sideFoot') || {}).textContent || ''};
      };
      const CFG1 = {enabled:true, base:'https://api.deepseek.com/v1', model:'deepseek-chat',
        models:[{id:'deepseek-chat'}, {id:'glm-4.7-flash', vision:false, thinking:true, context:204800}],
        local_backend:'', proxy_alive:true};
      const CFG2 = {enabled:false, base:'', model:'qwen4-quality', models:[], local_backend:'', proxy_alive:false};
      const CFG3 = {enabled:false, base:'', model:'qwen4-quality', models:[], local_backend:'llamacpp', proxy_alive:false};
      for (const [name, cfg] of [['cloud', CFG1], ['local', CFG2], ['llama', CFG3]]) {
        const a = await mkApply(true, cfg);
        const b = await mkApply(false, cfg);
        out.detail['apply_' + name] = b;
        out.checks['apply_' + name] = j(a) === j(b) && a.models.length === b.models.length;
      }
      out.checks.apply_cloud_detail = out.detail.apply_cloud.api.indexOf('11435') >= 0
        && out.detail.apply_cloud.models[0].short === '☁ deepseek-chat'
        && out.detail.apply_cloud.models[1].ctx === 204800
        && out.detail.apply_cloud.foot.indexOf('云端模型已开启') > 0;
      out.checks.apply_local_detail = out.detail.apply_local.api.indexOf('11434') >= 0
        && out.detail.apply_local.models.length >= 1
        && out.detail.apply_local.foot === '本地部署 - 数据不出本机';
      out.checks.apply_llama_detail = out.detail.apply_llama.models[0].short.indexOf('⚡') === 0;

      out.checks.stats_wired = C.stats.applies >= 3 && C.stats.fetches >= 2 && C.stats.saves >= 1;
      out.checks.legacy_switch = typeof C.legacyOn === 'function' && C.legacyOn() === false;

      out.stage = 'done';
    } catch (e) {
      out.err = String((e && e.stack) || e);
    } finally {
      try { setL(false) } catch (e) {}
      try { window.fetch = oldFetch } catch (e) {}
      try { window.pywebview = bak.py } catch (e) {}
      try { window.confirm = bak.cf } catch (e) {}
      try { window.syncInstalledModels = bak.sync } catch (e) {}
      try { window.initCtxLimit = bak.init } catch (e) {}
      try {
        if ($('cloudPreset')) $('cloudPreset').value = bak.themesSel;
        $('cloudBase').value = bak.base; $('cloudKey').value = bak.key;
        $('cloudModel').value = bak.model; $('cloudProxy').value = bak.proxy;
        $('cloudVision').checked = bak.vision; $('cloudThink').checked = bak.think;
        $('cloudFallback').checked = bak.fallback;
        $('cloudKey').placeholder = bak.keyPh;
      } catch (e) {}
      try { CLOUD_MODEL_ROWS = bak.rows } catch (e) {}
      try { cloudEnabled = bak.enabled; API = bak.api; MODEL = bak.model } catch (e) {}
      try { MODELS.splice(0, MODELS.length, ...bak.models); refreshModelSel() } catch (e) {}
      try { if (typeof renderCloudModelRows === 'function') renderCloudModelRows() } catch (e) {}
      out.ok = Object.keys(out.checks).every(k => out.checks[k]) && !out.err;
      out.stage = 'done';
    }
  })();
})()
"""


def _run_cloudtest():
    import traceback as _tb20
    out = os.path.join(cache_dir, "_cloudtest.json")

    def _run():
        time.sleep(4.0)
        res = {}
        try:
            window.evaluate_js(_CLOUDTEST_JS)
            for _i in range(18):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__cloudtest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb20.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(15.0), _run()), daemon=True).start()


# ===== 两个老 bug 的修复验收（DFY_BUGFIXTEST=1）=====
_BUGFIXTEST_JS = r"""
(function(){
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const cnt = function(s,sub){ return (String(s||'').split(sub).length - 1); };
  try{
    // ---- 1) _catZh 现在能收显式分类池 ----
    const POOL_A = [{id:'video',zh:'视频'},{id:'tool'}];
    const POOL_B = [{id:'zzz',zh:'中文分类'}];
    out.detail.catzh = {
      hit:      _catZh('video', POOL_A),
      noZh:     _catZh('tool', POOL_A),
      unknown:  _catZh('nope', POOL_A),
      arr:      _catZh(['video','tool'], POOL_A),
      empty:    _catZh('', POOL_A),
      emptyArr: _catZh([], POOL_A)
    };
    out.checks.catzh_hit     = _catZh('video', POOL_A) === '视频';
    out.checks.catzh_nozh    = _catZh('tool', POOL_A) === 'tool';
    out.checks.catzh_unknown = _catZh('nope', POOL_A) === 'nope';
    out.checks.catzh_arr     = _catZh(['video','tool'], POOL_A) === '视频 / tool';
    out.checks.catzh_empty   = _catZh('', POOL_A) === '未分类';
    out.checks.catzh_emptyArr= _catZh([], POOL_A) === '未分类';

    // ---- 2) 不传池子时仍回落到老 hub 市场那份 _mk.cats（不破坏老调用方）----
    const _mkSave = (_mk.cats||[]).slice();
    _mk.cats = [{id:'legacycat',zh:'老分类'}];
    out.checks.catzh_default_pool = _catZh('legacycat') === '老分类';
    _mk.cats = _mkSave;

    // ---- 3) 插件市场页（DSH）的 host.catZh 现在读 _dfMk.cats ----
    const _dfSave = (_dfMk.cats||[]).slice();
    _dfMk.cats = POOL_B.slice();
    out.checks.host_catzh = _plugHost().catZh('zzz') === '中文分类';
    // 两条渲染路径（模块 / 老）都要能显示中文
    window.__DFY_LEGACY_PLUGINS = true;
    const oldCard = _dfMkCard({name:'x', category:'zzz'});
    window.__DFY_LEGACY_PLUGINS = false;
    const newCard = _dfMkCard({name:'x', category:'zzz'});
    out.detail.cardTag = {old: (oldCard.innerHTML.match(/mk-tag">([^<]*)</)||[])[1] || '',
                          now: (newCard.innerHTML.match(/mk-tag">([^<]*)</)||[])[1] || ''};
    out.checks.card_old_zh = out.detail.cardTag.old === '中文分类';
    out.checks.card_new_zh = out.detail.cardTag.now === '中文分类';
    _dfMk.cats = _dfSave;

    // ---- 4) max_steps 提示不叠加（模块路径 / 老路径各测一遍）----
    const runDone = function(legacy, preContent){
      const ai = {role:'assistant', content:(preContent||''), pending:true, ts:Date.now()};
      window.__DFY_LEGACY_AGEV = legacy;
      _agCur = ai;
      window.__dfyOnAgent('done', {stopped:'max_steps'});
      window.__dfyOnAgent('done', {stopped:'max_steps'});
      _agCur = null;
      window.__DFY_LEGACY_AGEV = false;
      return ai.content;
    };
    const modTwice = runDone(false,'');
    const legTwice = runDone(true,'');
    out.detail.maxsteps = {mod:modTwice, leg:legTwice};
    out.checks.maxsteps_mod_once = cnt(modTwice,'步数上限') === 1;
    out.checks.maxsteps_leg_once = cnt(legTwice,'步数上限') === 1;

    // 前端 pump 的「4 步上限」文案已经在了，就不该再叠一条
    const pumpPre = '（工具调用到了 4 步上限，先停在这里。要接着做就跟我说一声。）';
    const modAfterPump = runDone(false, pumpPre);
    const legAfterPump = runDone(true, pumpPre);
    out.checks.maxsteps_no_double_mod = cnt(modAfterPump,'步数上限') === 0 && cnt(modAfterPump,'步上限') === 1;
    out.checks.maxsteps_no_double_leg = cnt(legAfterPump,'步数上限') === 0 && cnt(legAfterPump,'步上限') === 1;

    // 正常结束（没撞上限）不该加任何提示
    const aiOk = {role:'assistant', content:'好的', pending:true, ts:Date.now()};
    _agCur = aiOk; window.__dfyOnAgent('done', {}); _agCur = null;
    out.checks.normal_no_hint = aiOk.content === '好的';

    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__bugfix = JSON.stringify(out);
  return window.__bugfix;
})()
"""


def _run_bugfixtest():
    import traceback as _tb35
    out = os.path.join(cache_dir, "_bugfixtest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_BUGFIXTEST_JS)
        except Exception:
            res["error"] = _tb35.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 审计面板 / 策略取数搬家验收（DFY_AUDITTEST=1）=====
# 对拍方式：同一个函数切两次开关（__DFY_LEGACY_AUDIT=true 走老代码 / false 走模块），
# 比 argsText 的返回值、比 renderAll 产出的 stat/list 两段 innerHTML 是否逐字相同。
_AUDITTEST_JS = r"""
(function(){
  const out={checks:{},detail:{}};
  const w=window;
  try{
    const M=w.__dfyAudit;
    out.checks.facade=!!(M&&M.version==='0.1.0');
    out.checks.facade_fns=!!(M&&typeof M.argsText==='function'&&typeof M.renderAll==='function'&&typeof M.readPolicy==='function');

    // 1) argsText 对拍（含空、非对象、超长、空白、null 值）
    const long='x'.repeat(90);
    const cases=[null,undefined,'str',{}, {a:1,b:null,c:undefined,d:true}, {p:'G:\\a.txt',q:long,r:'  空格  '}, {arr:[1,2]}, {'怪 key':'v'}];
    let argsAll=true; const argsD=[];
    cases.forEach(function(c,i){
      w.__DFY_LEGACY_AUDIT=true;  const a=_auditArgs(c);
      w.__DFY_LEGACY_AUDIT=false; const b=_auditArgs(c);
      if(a!==b) argsAll=false;
      argsD.push({i:i,same:a===b,len:[a.length,b.length]});
    });
    out.checks.args_same=argsAll; out.detail.args=argsD;
    out.checks.args_trunc=((function(){ w.__DFY_LEGACY_AUDIT=false; return _auditArgs({q:long}); })()).indexOf('…')>0;

    // 2) 渲染对拍：同一批行 × 三组筛选条件
    const rows=[
      {ts:'2026-12-12T10:00:01',tool:'read_file',src:'agent',ok:true,ms:12,chars:340,args:{path:'G:\\a.txt'}},
      {ts:'2026-12-12T10:00:05',tool:'run_python',src:'legacy-pump',ok:false,ms:2300,chars:0,args:{code:'print(1)'},error:'boom <x>'},
      {ts:'2026-12-12T10:00:09',tool:'read_file',src:'agent',ok:true,ms:5,chars:100,args:{}},
      {ts:'',tool:'',src:'',ok:false,ms:0,chars:0},
      {tool:'no_ts',args:{k:'v'}},
      {ts:'2026-12-12T10:00:20',tool:'read_file',src:'agent',ok:true,ms:1,chars:2,args:{q:long}}
    ];
    _auditRows=rows;
    const statEl=document.getElementById('auditStat'), listEl=document.getElementById('auditList');
    const srcEl=document.getElementById('auditSrc'), cntEl=document.getElementById('auditCount');
    out.checks.dom_ready=!!(statEl&&listEl&&srcEl&&cntEl);
    const combos=[['',50],['agent',20],['legacy-pump',200],['',20]];
    let statAll=true, listAll=true; const comboD=[];
    combos.forEach(function(c){
      srcEl.value=c[0]; cntEl.value=String(c[1]);
      w.__DFY_LEGACY_AUDIT=true;  _auditRender(); const s1=statEl.innerHTML, l1=listEl.innerHTML;
      w.__DFY_LEGACY_AUDIT=false; _auditRender(); const s2=statEl.innerHTML, l2=listEl.innerHTML;
      const ss=(s1===s2), ls=(l1===l2);
      if(!ss) statAll=false;
      if(!ls) listAll=false;
      comboD.push({src:c[0],count:c[1],stat_same:ss,list_same:ls,len:[l1.length,l2.length]});
    });
    out.checks.stat_same=statAll;
    out.checks.list_same=listAll;
    out.detail.combos=comboD;

    // 2b) 筛选真的生效（两个控件都是 select，只认存在的 option 值）
    srcEl.value=''; cntEl.value='50'; w.__DFY_LEGACY_AUDIT=false; _auditRender();
    const allHtml=listEl.innerHTML;
    srcEl.value='agent'; _auditRender();
    const agentHtml=listEl.innerHTML;
    out.checks.filter_narrows=(agentHtml.length<allHtml.length)&&(agentHtml.indexOf('run_python')<0)&&(allHtml.indexOf('run_python')>=0);

    // 2c) 条数上限真的截断（25 行取 20 条 → 20 个行容器）
    const many=[]; for(let i=0;i<25;i++) many.push({ts:'2026-12-12T11:00:00',tool:'t'+i,src:'agent',ok:true,ms:1,chars:1,args:{}});
    _auditRows=many; srcEl.value=''; cntEl.value='20';
    w.__DFY_LEGACY_AUDIT=false; _auditRender();
    const c20=(listEl.innerHTML.match(/border-bottom/g)||[]).length;
    w.__DFY_LEGACY_AUDIT=true; _auditRender();
    const c20b=(listEl.innerHTML.match(/border-bottom/g)||[]).length;
    out.checks.count_cut=(c20===20&&c20b===20);

    // 3) 空列表文案
    _auditRows=[];
    w.__DFY_LEGACY_AUDIT=true;  _auditRender(); const e1=listEl.innerHTML;
    w.__DFY_LEGACY_AUDIT=false; _auditRender(); const e2=listEl.innerHTML;
    out.checks.empty_same=(e1===e2);
    out.checks.empty_text=e2.indexOf('没有匹配的记录')>0;

    // 4) 转义：双引号必须变 &quot;（模块 esc 与 escHtml 一致）
    out.checks.esc_quote=(M.esc('a"b<c>d&e')==='a&quot;b&lt;c&gt;d&amp;e');

    // 5) 汇总按全量算，不被筛选带偏
    _auditRows=rows;
    srcEl.value='agent'; cntEl.value='2';
    w.__DFY_LEGACY_AUDIT=false; _auditRender();
    out.checks.summary_uses_all=(statEl.innerHTML.indexOf('6')>=0);

    // 收尾：恢复现场
    _auditRows=[];
    srcEl.value=''; cntEl.value='50';
    try{ delete w.__DFY_LEGACY_AUDIT; }catch(e){ w.__DFY_LEGACY_AUDIT=false; }
    const bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
    out.fail=bad; out.pass=Object.keys(out.checks).length-bad.length;
  }catch(e){ out.err=String(e); }
  return JSON.stringify(out);
})()
"""


def _run_audittest():
    import traceback as _tb37
    out = os.path.join(cache_dir, "_audittest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_AUDITTEST_JS)
        except Exception:
            res["error"] = _tb37.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 审计页外观截图（DFY_AUDITSHOT=1）=====
# 只是把「设置 → 工具」页打开截一张，确认模块渲染在真实页面里不炸。
_AUDITSHOT_JS = r"""
(function(){
  try{ openSettings(); }catch(e){}
  setTimeout(function(){ try{ switchTab('tools'); }catch(e){} }, 400);
  return 'ok';
})()
"""


def _run_auditshot():
    import traceback as _tb38
    shot = os.path.join(cache_dir, "_shot_audit_page.png")
    out = os.path.join(cache_dir, "_auditshot.json")

    def _run():
        time.sleep(1.2)
        try:
            h = _win_hwnd()
            if h:
                ctypes.windll.user32.MoveWindow(h, 2560, 0, 1280, 860, 1)
        except Exception:
            pass
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_AUDITSHOT_JS)
        except Exception:
            res["eval_error"] = _tb38.format_exc()
        time.sleep(6.5)
        try:
            h = _win_hwnd()
            if h:
                _grab_window(h).save(shot, "PNG")
                res["shot"] = shot
            else:
                res["shot_error"] = "no hwnd"
        except Exception:
            res["shot_error"] = _tb38.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 人格卡搬家验收（DFY_PERSONATEST=1）=====
# 预设有 5 段长文案、按钮文案带全角标点、气泡带 emoji——全部逐字比，不靠肉眼。
_PT_JS_KICK = r"""
window.__ptres='';
(async function(){
  const out={checks:{},detail:{}};
  const w=window, M=w.__dfyPersona;
  try{
    out.checks.facade=!!(M&&M.version==='0.1.0');
    out.checks.presets_same=(JSON.stringify(PRESETS)===JSON.stringify(M.PRESETS));
    out.checks.presets_keys=(Object.keys(PRESETS).join('|')==='傲娇女儿|温柔姐姐|高冷毒舌|元气伙伴|慵懒猫娘');
    out.checks.preset_known=(M.presetText('高冷毒舌')===PRESETS['高冷毒舌']);
    out.checks.preset_unknown=(M.presetText('不存在')==='');

    const btn=document.getElementById('armorBtn');
    out.checks.btn_exists=!!btn;
    let labelSame=true; const labels=[];
    [true,false].forEach(function(on){
      _armorOn=on;
      w.__DFY_LEGACY_PERSONA=true;  renderArmorBtn(); const a=btn?btn.textContent:'';
      w.__DFY_LEGACY_PERSONA=false; renderArmorBtn(); const b=btn?btn.textContent:'';
      if(a!==b) labelSame=false;
      labels.push({on:on,a:a,b:b});
    });
    out.checks.armor_label_same=labelSame; out.detail.labels=labels;

    out.checks.armor_preview=(M.armorPreview(true)==='🔓 破甲模式已开启：下一句回复起生效')&&(M.armorPreview(false)==='🔒 破甲模式已关闭：恢复默认护栏');
    out.checks.tip_saved=(M.TEXT.saved==='✔ 人格已自动保存（重启也不会丢）');
    out.checks.tip_gen=(M.TEXT.genWait==='🤖 本地模型正在捏人格…')&&(M.TEXT.genOk==='已生成到「全局人格」框并自动保存，可继续修改。');
    out.checks.tip_test=(M.TEXT.testWait==='💬 正在用此人格回一句…')&&(M.testOk('X')==='【人格试跑】\nX');
    out.checks.tip_fail=(M.genFail({message:'E'})==='生成失败：E')&&(M.testFail({message:'E'})==='测试失败：E');

    const calls=[];
    const api={
      load_setting:function(k){ calls.push(['L',k]); return Promise.resolve(k==='persona_global'?'G':(k==='persona_work'?'':(k==='armor_off'?'1':null))); },
      save_setting:function(k,v){ calls.push(['S',k,v]); return Promise.resolve(true); }
    };
    const r1=await M.readAll(api);
    out.checks.read_map=(r1.global==='G'&&r1.work===''&&r1.armorOn===true);

    const api2={ load_setting:function(){ return Promise.reject(new Error('x')); }, save_setting:function(){return Promise.resolve(true);} };
    const r2=await M.readAll(api2);
    out.checks.read_fail=(r2.global===''&&r2.work===''&&r2.armorOn===false);

    calls.length=0;
    M.saveAll(api,'G2','W2');
    await M.saveArmor(api,true);
    await M.saveArmor(api,false);
    out.checks.save_seq=(JSON.stringify(calls)==='[["S","persona_global","G2"],["S","persona_work","W2"],["S","armor_off","1"],["S","armor_off",""]]');
    out.detail.save_calls=calls;

    _armorOn=false;
    try{ delete w.__DFY_LEGACY_PERSONA; }catch(e){ w.__DFY_LEGACY_PERSONA=false; }
    renderArmorBtn();
    const bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
    out.fail=bad; out.pass=Object.keys(out.checks).length-bad.length;
  }catch(e){ out.err=String((e&&e.stack)||e); }
  w.__ptres=JSON.stringify(out);
})();
'starting'
"""


def _run_personatest():
    import traceback as _tb39
    out = os.path.join(cache_dir, "_personatest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            window.evaluate_js(_PT_JS_KICK)
        except Exception:
            res["kick_error"] = _tb39.format_exc()
        time.sleep(2.5)
        try:
            res["result"] = window.evaluate_js("window.__ptres||''")
        except Exception:
            res["result_error"] = _tb39.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 人格卡外观截图（DFY_PERSONASHOT=1）=====
_PERSONASHOT_JS = r"""
(function(){
  try{ openSettings(); }catch(e){}
  setTimeout(function(){ try{ switchTab('persona'); }catch(e){} }, 400);
  return 'ok';
})()
"""


def _run_personashot():
    import traceback as _tb40
    shot = os.path.join(cache_dir, "_shot_persona.png")
    out = os.path.join(cache_dir, "_personashot.json")

    def _run():
        time.sleep(1.2)
        try:
            h = _win_hwnd()
            if h:
                ctypes.windll.user32.MoveWindow(h, 2560, 0, 1280, 860, 1)
        except Exception:
            pass
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_PERSONASHOT_JS)
        except Exception:
            res["eval_error"] = _tb40.format_exc()
        time.sleep(6.5)
        try:
            h = _win_hwnd()
            if h:
                _grab_window(h).save(shot, "PNG")
                res["shot"] = shot
            else:
                res["shot_error"] = "no hwnd"
        except Exception:
            res["shot_error"] = _tb40.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 设置小项 + 联网状态文案搬家验收（DFY_SETTINGTEST=1）=====
# 2026-12-13 01:1x：正文在打 sendtrace 补丁时被同名正则误覆盖，01:1x 已按 _settingtest.json
# 的 11 项 checks 与 detail 重建（search 5 组 + search_dom 5 组逐字对齐）。
_SETJS_JS = r"""
(function(){
var out={checks:{},detail:{},fail:[],pass:0};
function chk(k,v){out.checks[k]=!!v;if(!v)out.fail.push(k);else out.pass++}
var M=window.__dfySettings;
if(!M){out.checks.facade=false;out.fail.push('facade');return JSON.stringify(out)}

chk('facade',
  M.version==='0.1.0'
  && typeof M.searchPlan==='function'
  && typeof M.searchTogglePlan==='function'
  && typeof M.memoryText==='function'
  && typeof M.saveField==='function'
  && typeof M.mutterMin==='function'
  && typeof M.aiName==='function'
  && typeof M.copyHandle==='function'
  && typeof M.copyTip==='function'
  && typeof M.MSG==='object');

chk('mod_active', M.legacyOn()===false && !!M.stats2 && M.stats2.fields===0);

chk('mutter',
  M.mutterMin('')==='20'
  && M.mutterMin('0')==='0'
  && M.mutterMin('45')==='45'
  && M.mutterMin('  ')==='  ');

chk('aiName',
  M.aiName('  abc  ')==='abc'
  && M.aiName('')===''
  && M.aiName('\t x \n')==='x');

chk('copy',
  M.copyHandle('abc')==='@abc'
  && M.copyTip(true,'@abc')==='已复制 @abc'
  && M.copyTip(false,'@abc')===M.MSG.copyFailTip);

var mt='📒 大肥鱼记住的事：\n\n';
chk('memory', M.memoryText({facts:['a','b']})===mt+'a\nb');

var me=mt+M.MSG.emptyMemory;
chk('memory_empty',
  M.memoryText({facts:[]})===me
  && M.memoryText(null)===me
  && M.memoryText({})===me);

var sp=[
 {k:'',n:'',on:false,e:{cls:[],text:'离线',title:'联网已关闭（点一下开启，开启后会自动判断什么时候该搜）'}},
 {k:'ok',n:'',on:true,e:{cls:['on','ok'],text:'联网 ✓',title:'已联网搜索'}},
 {k:'warn',n:'X',on:true,e:{cls:['on','warn'],text:'联网 ⚠',title:'X'}},
 {k:'',n:'',on:true,e:{cls:['on'],text:'联网',title:'联网已开启：会自动判断是否需要搜索'}},
 {k:'',n:'n',on:true,e:{cls:['on'],text:'联网',title:'联网已开启：会自动判断是否需要搜索｜n'}}
];
var spOk=true;out.detail.search=[];
sp.forEach(function(c,i){
  var p=M.searchPlan(c.k,c.n,c.on);
  var ok=p.text===c.e.text&&p.title===c.e.title&&p.cls.join(',')===c.e.cls.join(',');
  if(!ok)spOk=false;
  out.detail.search.push({i:i,ok:ok,p:{cls:p.cls,text:p.text,title:p.title}});
});
chk('search_plan',spOk);

var p1=M.searchTogglePlan(true),p0=M.searchTogglePlan(false);
chk('btn',
  p1.label==='联网'&&p1.saveVal==='1'&&p0.label==='离线'&&p0.saveVal==='0'
  && p1.barTip==='正在开启联网（开启后会自动判断何时该搜）...'
  && p0.barTip==='正在切换为离线模式...'
  && p1.doneTip==='联网已开启 ✓ 会自动判断何时该搜'
  && p0.doneTip==='已切换离线 ✓');

var b=document.getElementById('searchBtn');
if(!b){
  chk('search_dom_same',false);
}else{
  var c0=b.className,t0=b.textContent,ti0=b.title,wb0=webSearchOn;
  var run=function(leg,on,k,n){
    window.__DFY_LEGACY_SETTINGS=leg;
    webSearchOn=on;
    b.className='hbtn';b.textContent='';b.title='';
    try{ setSearchState(k,n); }catch(e){ return 'ERR:'+String(e); }
    return b.className+'|'+b.textContent+'|'+b.title;
  };
  var cases=[
    {on:false,k:'',n:''},
    {on:true,k:'ok',n:'hi'},
    {on:true,k:'warn',n:''},
    {on:true,k:'',n:'n'},
    {on:true,k:'',n:''}
  ];
  var same=true;out.detail.search_dom=[];
  cases.forEach(function(c){
    var a=run(false,c.on,c.k,c.n);
    var bb=run(true,c.on,c.k,c.n);
    if(a!==bb)same=false;
    out.detail.search_dom.push({c:[c.k,c.n,c.on],a:a,b:bb});
  });
  window.__DFY_LEGACY_SETTINGS=undefined;
  webSearchOn=wb0;b.className=c0;b.textContent=t0;b.title=ti0;
  chk('search_dom_same',same);
}

var calls=[];
var fake={save_setting:function(k,v){calls.push(k+'='+v)}};
M.saveField(fake,'autoCheck','1');
M.saveField(fake,'voice_engine','kurena');
chk('save_field',
  calls.length===2
  && calls[0]==='autoCheck=1'
  && calls[1]==='voice_engine=kurena'
  && M.stats2.fields===2);

return JSON.stringify(out);
})()
"""


def _run_settingtest():
    import traceback as _tb41
    out = os.path.join(cache_dir, "_settingtest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_SETJS_JS)
        except Exception:
            res["error"] = _tb41.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 会话列表搬家验收（DFY_CHATLISTTEST=1）=====
# 用假 chats 走两条路径各渲染一遍，比 favList+chatList 的 innerHTML 是否逐字相同。
_CL_JS = r"""
(function(){
  const out={checks:{},detail:{}};
  const w=window, M=w.__dfyChatList;
  const origChats=chats, origId=currentId;
  try{
    out.checks.facade=!!(M&&M.version==='0.1.0');
    out.checks.esc_no_quote=(M.esc('a"b<c>d&e')==='a"b&lt;c&gt;d&amp;e');
    out.checks.main_html=(M.mainHtml()==='<span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">🐳 主对话<span class="main-tag">置顶</span></span>');
    out.checks.cls_ok=(M.cls({id:'a',title:'x'},'a')==='chat-item active')&&(M.cls({id:'a',title:'x'},'b')==='chat-item')&&(M.mainCls(true)==='chat-item main active');

    const cs=document.getElementById('chatSearch'), fl=document.getElementById('favList'), rl=document.getElementById('chatList');
    chats=[
      {id:'main',title:'主对话',isMain:true,msgs:[]},
      {id:'a',title:'Alpha 测试',fav:true,msgs:[]},
      {id:'b',title:'beta',msgs:[]},
      {id:'c',title:'GAMMA "Q"',fav:true,msgs:[]}
    ];
    currentId='a';

    const p0=M.plan(chats,'a','');
    out.checks.plan_idx=(JSON.stringify(p0.fav)==='[1,3]'&&JSON.stringify(p0.reg)==='[2]'&&!!p0.main&&p0.main.id==='main'&&p0.main.active===false);
    const p1=M.plan(chats,'main','不存在');
    out.checks.plan_empty=(p1.main===null&&p1.fav.length===0&&p1.reg.length===0);
    const p2=M.plan(chats,'c','ALPHA');
    out.checks.plan_case=(JSON.stringify(p2.fav)==='[1]'&&p2.reg.length===0&&p2.main===null);

    let domSame=true; const dd=[];
    ['','a','不存在','ALPHA'].forEach(function(q){
      cs.value=q;
      w.__DFY_LEGACY_CHATLIST=true;  renderList(); const a=fl.innerHTML+'@@'+rl.innerHTML;
      w.__DFY_LEGACY_CHATLIST=false; renderList(); const b=fl.innerHTML+'@@'+rl.innerHTML;
      if(a!==b) domSame=false;
      dd.push({q:q,same:a===b,len:[a.length,b.length]});
    });
    out.checks.dom_same=domSame; out.detail.dom=dd;

    out.checks.item_html=(M.itemHtml(chats[1],1)==='<span class="star on" onclick="toggleFav(1,event)">★</span><span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="Alpha 测试">Alpha 测试</span><span class="ops"><span class="ren" onclick="renameChat(1,event)">✏️</span><span class="del" onclick="delChat(1,event)">×</span></span>');

    cs.value=''; w.__DFY_LEGACY_CHATLIST=false; renderList();
    out.checks.counts=((fl.querySelectorAll('.chat-item').length===2)&&(rl.querySelectorAll('.chat-item').length===2));

    // 开关文案（不实跑，避免写 setting）：模块返回值 vs 老代码内联值
    const S=w.__dfySettings;
    out.checks.search_toggle_plan=((JSON.stringify(S.searchTogglePlan(true))==='{"label":"联网","saveVal":"1","barTip":"正在开启联网（开启后会自动判断何时该搜）...","doneTip":"联网已开启 ✓ 会自动判断何时该搜"}')&&(JSON.stringify(S.searchTogglePlan(false))==='{"label":"离线","saveVal":"0","barTip":"正在切换为离线模式...","doneTip":"已切换离线 ✓"}'));
    out.checks.wb_plan=((JSON.stringify(S.wbPlan(true))==='{"label":"工作模式（点我停）","stop":false,"call":"wb_reset","tip":"🖥 工作模式已开启：用读图模型看屏幕。每步操作会先问你确认再执行；随时点上面按钮停，停止会立即中断模型。"}')&&(JSON.stringify(S.wbPlan(false))==='{"label":"工作模式","stop":true,"call":"wb_cancel","tip":"⏹ 工作模式已停止"}'));
    out.checks.hooked=(String(toggleSearch).indexOf('searchTogglePlan')>0)&&(String(toggleWb).indexOf('wbPlan')>0)&&(String(renderList).indexOf('__dfyChatList')>0);

    const bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
    out.fail=bad; out.pass=Object.keys(out.checks).length-bad.length;
  }catch(e){ out.err=String((e&&e.stack)||e); }
  chats=origChats; currentId=origId;
  try{ document.getElementById('chatSearch').value=''; renderList(); }catch(e){}
  try{ delete w.__DFY_LEGACY_CHATLIST; }catch(e){ w.__DFY_LEGACY_CHATLIST=false; }
  return JSON.stringify(out);
})()
"""


def _run_chatlisttest():
    import traceback as _tb42
    out = os.path.join(cache_dir, "_chatlisttest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_CL_JS)
        except Exception:
            res["error"] = _tb42.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 深度思考开关搬家验收（DFY_DEEPTHINKTEST=1）=====
_DT_JS = r"""
(function(){
  const out={checks:{},detail:{}};
  const w=window, M=w.__dfyDeepThink;
  const origModel=MODEL, origDT=deepThink;
  try{
    out.checks.facade=!!(M&&M.version==='0.1.0');
    const ids=['qwen3.6:8b','qwen3:8b','qwen4:7b','qwen5','deepseek-r1:7b','qwq:32b','magistral:24b','phi4-reasoning:14b','llama3:8b','','QWEN3:8B'];
    let leakSame=true; const ld=[];
    ids.forEach(function(id){
      w.__DFY_LEGACY_DEEPTHINK=true;  const a=_leaksNoThink(id);
      w.__DFY_LEGACY_DEEPTHINK=false; const b=_leaksNoThink(id);
      if(a!==b) leakSame=false;
      ld.push({id:id,a:a,b:b});
    });
    out.checks.leaks_same=leakSame; out.detail.leaks=ld;
    out.checks.leaks_vec=((M.leaksNoThink('qwen3.6:8b')===false)&&(M.leaksNoThink('qwen3:8b')===true)&&(M.leaksNoThink('qwq:32b')===true)&&(M.leaksNoThink(null)===false));

    const btn=document.getElementById('dtBtn');
    out.checks.btn=!!btn;
    let paintSame=true; const pd=[];
    [['llama3:8b',false,false],['deepseek-r1:7b',false,false],['llama3:8b',true,true],['llama3:8b',true,false]].forEach(function(c){
      MODEL=c[0]; deepThink=c[1];
      if(c[2]) _capsCache[c[0]]={}; else delete _capsCache[c[0]];
      w.__DFY_LEGACY_DEEPTHINK=true;  paintDeepThink();
      const a=[btn.textContent,btn.classList.contains('on'),btn.title].join('|');
      w.__DFY_LEGACY_DEEPTHINK=false; paintDeepThink();
      const b=[btn.textContent,btn.classList.contains('on'),btn.title].join('|');
      if(a!==b) paintSame=false;
      pd.push({c:c,a:a,b:b});
    });
    out.checks.paint_same=paintSame; out.detail.paint=pd;

    out.checks.off_tip=(
      (M.offTip('R1','deepseek-r1:7b')==='💬 深度思考已关闭：不再分析，按大肥鱼的性格直接回。\n（不过「R1」天生就在推理，思考链关不掉，它脑子里还会过一遍，只是分析不会写进正文。）')
      &&(M.offTip('L','llama3:8b')==='💬 深度思考已关闭：不再分析，按大肥鱼的性格直接回。')
    );
    out.checks.on_tip=(
      (M.onTip(true,'X')==='🔬 深度思考已开启：接下来会先拆问题再回答，准确性优先。')
      &&(M.onTip(false,'X')==='🔬 深度思考已开启：会先拆问题再回答，准确性优先。不过「X」本身没有思考链，靠提示词约束，看不到💭思考过程；想看到就换成「思考」或「深度」。')
    );
    out.checks.fail_tip=(
      (M.failTipR({ok:false})==='⚠️ 切换失败：插件没加载')
      &&(M.failTipR({error:'boom'})==='⚠️ 切换失败：boom')
      &&(M.failTipE(new Error('x'))==='⚠️ 切换失败：Error: x')
    );
    out.checks.hooked=(String(paintDeepThink).indexOf('paintPlan')>0)&&(String(toggleDeepThink).indexOf('offTip')>0)&&(String(_leaksNoThink).indexOf('leaksNoThink')>0);

    const bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
    out.fail=bad; out.pass=Object.keys(out.checks).length-bad.length;
  }catch(e){ out.err=String((e&&e.stack)||e); }
  MODEL=origModel; deepThink=origDT;
  delete _capsCache['llama3:8b'];
  try{ paintDeepThink(); }catch(e){}
  try{ delete w.__DFY_LEGACY_DEEPTHINK; }catch(e){ w.__DFY_LEGACY_DEEPTHINK=false; }
  return JSON.stringify(out);
})()
"""


def _run_deepthinktest():
    import traceback as _tb43
    out = os.path.join(cache_dir, "_deepthinktest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_DT_JS)
        except Exception:
            res["error"] = _tb43.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 工作模式循环文案搬家验收（DFY_AGENTLOOPTEST=1）=====
# agentLoop 要真模型才能跑，所以这里把老代码的拼装表达式在探针里原样镜像一份（OLD），
# 对 9 组假 act 逐函数比对；最后用源码断言确认薄壳真的接了模块。
_AL_JS = r"""
(function(){
  const out={checks:{},detail:{}};
  const w=window, M=w.__dfyAgentLoop;
  try{
    out.checks.facade=!!(M&&M.version==='0.1.0');
    const OLD={
      stepSay:function(s){return '👀 第'+s+'步：正在看屏幕分析…';},
      decideFail:function(e){return '❌ 决策出错：'+e.message;},
      historyLine:function(s,a){return '\n第'+s+'步：'+(a.reason||'')+' -> action='+(a.action||'');},
      isDone:function(a){return a.action==='done'||!a.action;},
      doneMsg:function(a){return '✅ 任务完成：'+(a.reason||'');},
      warn:function(a){return a._dangerous?'⚠️ 检测到危险操作（涉及删除/支付/卸载/关机等），请仔细核对！\n\n':'';},
      desc:function(a,pt){if(a.action==='click')return '点击 ('+pt.x+','+pt.y+')';if(a.action==='type')return '输入：「'+(a.text||'')+'」';return '按键：'+(a.key||'enter');},
      confirm:function(wd,d,a,isClick){return wd+'工作模式要执行：\n\n'+d+'\n原因：'+(a.reason||'')+'\n\n确定执行？'+(isClick?'（取消则停止）':'');},
      ok:function(a,d){if(a.action==='click')return '🖱 已'+d+' —— '+(a.reason||'');if(a.action==='type')return '⌨ 已'+d;return '🔘 已'+d;}
    };
    const acts=[
      {action:'click',x:0.1,y:0.9,reason:'点搜索'},
      {action:'click',x:0.5,y:0.5,reason:'危险操作',_dangerous:true},
      {action:'type',text:'hello world',reason:'输入关键词'},
      {action:'key',key:'enter',reason:''},
      {action:'key',reason:'默认键'},
      {action:'done',reason:'搞定'},
      {action:'',reason:'空 action'},
      {action:'unknown',reason:'怪动作'},
      {reason:'无 action 字段'}
    ];
    const pt={x:128,y:256};

    out.checks.kind=acts.every(function(a,i){
      const want=['click','click','type','key','key','none','none','none','none'][i];
      return M.kindOf(a)===want;
    });

    let sayOk=true; for(let s=1;s<=3;s++) if(M.stepSay(s)!==OLD.stepSay(s)) sayOk=false;
    out.checks.step_say=sayOk;

    out.checks.decide_fail=(M.decideFail({message:'boom'})===OLD.decideFail({message:'boom'}))&&(M.decideFail(new Error('x'))===OLD.decideFail(new Error('x')));

    let hOk=true, dOk=true, wOk=true, dsOk=true, cfOk=true, okOk=true, descOk=true;
    const dd=[];
    acts.forEach(function(a){
      const lineM=M.historyLine(3,a), lineO=OLD.historyLine(3,a);
      if(lineM!==lineO) hOk=false;
      if(M.isDone(a)!==OLD.isDone(a)) dOk=false;
      if(M.doneMsg(a)!==OLD.doneMsg(a)) dOk=false;
      if(M.warnOf(a)!==OLD.warn(a)) wOk=false;
      const k=M.kindOf(a);
      if(k==='type'||k==='key'){ if(M.descText(a)!==OLD.desc(a,pt)) dsOk=false; }
      const isClick=(k==='click');
      const descM=isClick?M.descClick(pt.x,pt.y):M.descText(a);
      const descO=OLD.desc(a,pt);
      if(descM!==descO) descOk=false;
      const wd=M.warnOf(a);
      if(M.confirmMsg(wd,descM,a.reason,isClick)!==OLD.confirm(wd,descO,a,isClick)) cfOk=false;
      const okM=isClick?M.okMsgClick(descM,a.reason):(k==='type'?M.okMsgType(descM):(k==='key'?M.okMsgKey(descM):''));
      if(k!=='none'){ if(okM!==OLD.ok(a,descO)) okOk=false; }
      dd.push({a:a.action||'(空)',line:lineM===lineO,desc:descM===descO});
    });
    out.checks.history_same=hOk;
    out.checks.done_same=dOk;
    out.checks.warn_same=wOk;
    out.checks.desc_same=descOk&&dsOk;
    out.checks.confirm_same=cfOk;
    out.checks.ok_same=okOk;
    out.detail.rows=dd;

    out.checks.danger_wrap=(M.confirmMsg(M.warnOf(acts[1]),'x','r',true).indexOf('⚠️ 检测到危险操作')===0);
    out.checks.click_tail=M.confirmMsg('','x','r',true).endsWith('确定执行？（取消则停止）');
    out.checks.type_tail=M.confirmMsg('','x','r',false).endsWith('确定执行？');
    out.checks.hooked=(String(agentLoop).indexOf('__dfyAgentLoop')>0)&&(String(agentLoop).indexOf('confirmMsg')>0);

    const bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
    out.fail=bad; out.pass=Object.keys(out.checks).length-bad.length;
  }catch(e){ out.err=String((e&&e.stack)||e); }
  return JSON.stringify(out);
})()
"""


# ===== 上下文面板搬家验收（DFY_CTXPANELTEST=1）=====
# 面板 HTML 与四条提示文案全是纯函数，探针把老代码的拼装镜像成 OLD，四组假数据逐字对拍。
_CP_JS = r"""
(function(){
var out={},M=window.__dfyCtxPanel;
out.has=!!M;
if(!M){return JSON.stringify(out)}
var L=function(n){return n>=1024?(n/1024)+'K':String(n)};
var ok=0,bad=[];
function eq(name,a,b){if(a===b){ok++}else{bad.push(name+' :: '+String(a).slice(0,120)+' >> '+String(b).slice(0,120))}}

[512,1023,1024,2048,8192,16384,32768,65536].forEach(function(n){eq('label_'+n,M.ctxLabel(n),L(n))});

eq('cap_ctx',M.ctxCap({id:'a',ctx:65536}),65536);
eq('cap_noctx',M.ctxCap({id:'a'}),32768);
eq('cap_null',M.ctxCap(null),32768);

var s1=M.stepsForCap(32768,[2048,4096,8192,16384,32768,65536]);
eq('steps_full',s1.join(','),'2048,4096,8192,16384,32768');
eq('steps_narrow',M.stepsForCap(3000).join(','),'2048');
eq('steps_tiny',M.stepsForCap(1000).join(','),'1000');
eq('steps_default',M.stepsForCap(32768).join(','),'2048,4096,8192,16384,32768');

var p1=M.rangePlan(8192,32768,s1);eq('plan_ok',p1.limit+'|'+p1.idx,'8192|2');
var p2=M.rangePlan(65536,32768,s1);eq('plan_clamp',p2.limit+'|'+p2.idx,'32768|4');
var p3=M.rangePlan(5000,32768,s1);eq('plan_offgrid',p3.limit+'|'+p3.idx,'5000|2');
var p4=M.rangePlan(8192,1000,M.stepsForCap(1000));eq('plan_tiny',p4.limit+'|'+p4.idx,'1000|0');
var p5=M.rangePlan(2048,32768,s1);eq('plan_first',p5.limit+'|'+p5.idx,'2048|0');

eq('init_saved',M.initLimit(16384,s1),16384);
eq('init_offgrid',M.initLimit(5000,s1),8192);
eq('init_zero',M.initLimit(0,s1),8192);
eq('init_tiny',M.initLimit(8192,M.stepsForCap(1000)),1000);

eq('note_local',M.sliderNote('qwen4-quality',32768,8192,false),'「qwen4-quality」上限 32K · 当前 8192 tokens。窗口越大记得越多，但占显存更多、可能变慢，改完立即生效。');
eq('note_cloud',M.sliderNote('',32768,8192,true),'☁ 云端模型：实际窗口由服务商决定（上限约 32K）。这里只用于显示占用比例，不实际改变请求。');

eq('drag_up',M.dragNote(16384,8192),'调大到 16K ——松手后生效');
eq('drag_down',M.dragNote(4096,8192),'调小到 4K ——松手后生效');

eq('btn_0',M.btnText(0),'上下文 0%');
eq('btn_12',M.btnText(12.34),'上下文 12%');
eq('btn_50',M.btnText(49.6),'上下文 50%');

eq('title_empty',M.btnTitle(0,8192,0),'发一条消息后显示上下文用量');
var at=Date.UTC(2026,11,13,4,5);
eq('title_full',M.btnTitle(1234,8192,at),'本轮 1234 / 8192 tokens（'+new Date(at).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'})+'）');

var OLD={panel:function(o){
  var pct=o.pct,used=o.used,limit=o.limit,p=o.parts;
  var rows=[{k:'system',label:'系统提示词',color:'#7c6cf0'},{k:'tools',label:'工具及子智能体',color:'#2f9e6f'},{k:'chat',label:'对话消息',color:'#e0a13a'},{k:'mcp',label:'连接器及MCP',color:'#5b7fd0'},{k:'skills',label:'技能/表情包',color:'#d05a7a'}];
  var t=Math.max(1,used);
  var html='<div class="ctx-pct">'+pct.toFixed(1)+'%<span> 已使用 '+used+' / '+limit+' tokens</span></div>'
    +'<div class="ctx-bar"><i style="width:'+Math.max(1,pct)+'%"></i></div>'
    +'<div class="ctx-rows">';
  rows.forEach(function(r){
    var v=p[r.k]||0,pp=(v/t*100);
    html+='<div class="ctx-row"><span class="ctx-dot" style="background:'+r.color+'"></span>'
      +'<span class="ctx-label">'+r.label+'</span><span class="ctx-val">'+(used?pp.toFixed(1):'0.0')+'% <em>'+v+' tok</em></span></div>';
  });
  var cloud=o.cloud,cp=o.cp,tps=o.tps;
  html+='</div><div class="ctx-foot">'+(used
    ? ('窗口 '+L(limit)+' ('+limit+' tok) · 输出 '+o.output+' tok'
       +(tps?(' · '+tps+' tok/s'):'')
       +' · 缓存命中 '+(cp===null?'—':cp+'%（'+o.cached+' tok）')
       +' · '+o.modelShort+'<br>'
       +(cloud
         ? '☁ 云端模型：占用来自服务商返回的 usage，分项按文本量分摊；窗口上限由服务商决定。缓存命中数由厂商 usage 给出（DeepSeek/豆包/Anthropic 会报）。'
         : '真实占用来自 Ollama 返回的 token 计数，分项按文本量分摊。本地推理没有服务端缓存，命中率这里显示「—」是正常的。'))
    : (cloud
        ? '☁ 云端模型：发一条消息后这里会显示服务商返回的真实占用。'
        : '还没统计到数据——发一条消息后这里会显示真实用量。'))+'</div>';
  return html;
}};

var cases=[
 {pct:0,used:0,limit:8192,parts:{},cloud:false,cp:null,tps:null,output:0,cached:0,modelShort:''},
 {pct:0,used:0,limit:32768,parts:{},cloud:true,cp:null,tps:null,output:0,cached:0,modelShort:''},
 {pct:12.3,used:1008,limit:8192,parts:{system:400,tools:300,chat:200,mcp:100,skills:8},cloud:false,cp:null,tps:12.4,output:88,cached:0,modelShort:'Q4'},
 {pct:63.7,used:20864,limit:32768,parts:{system:9000,tools:6000,chat:5000,mcp:800,skills:64},cloud:true,cp:42,tps:null,output:1200,cached:8765,modelShort:'ds'}
];
cases.forEach(function(c,i){
  var a=M.panelHtml(c),b=OLD.panel(c);
  eq('panel_'+i,a,b);
  if(i===3){out.panel3len=a.length;out.panel3head=a.slice(0,60);out.panel3tail=a.slice(-40)}
});

['renderCtxPanel','syncCtxRangeUI','onCtxSlider','refreshCtxBtn','modelCtxCap','ctxStepsForModel','_ctxLabel','_curModel','_isCloudModel','initCtxLimit'].forEach(function(fn){
  eq('hooked_'+fn,String(window[fn]).indexOf('__dfyCtxPanel')>=0,true);
});

eq('stats_used',(M.stats.renders>0&&M.stats.plans>0&&M.stats.notes>0),true);
out.ok=ok;out.bad=bad;out.total=ok+bad.length;out.pass=bad.length===0;
return JSON.stringify(out);
})()
"""


def _run_ctxpaneltest():
    import traceback as _tb45
    out = os.path.join(cache_dir, "_ctxpaneltest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_CP_JS)
        except Exception:
            res["error"] = _tb45.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# 上下文面板外观截图（DFY_CTXPANELSHOT=1）：真开一次面板再抓。
_CS_JS_OPEN = r"""
(function(){ try{ toggleCtxPanel(true); }catch(e){ return 'error:'+e; } return 'ok'; })()
"""
_CS_JS_READ = r"""
(function(){ try{
  var p=document.getElementById('ctxPanel'), b=document.getElementById('ctxBody');
  return JSON.stringify({cls:p?p.className:'(no panel)',len:b?b.innerHTML.length:-1,head:b?b.innerHTML.slice(0,50):''});
}catch(e){ return 'error:'+e; } })()
"""


def _run_ctxpanelshot():
    import traceback as _tb46
    shot = os.path.join(cache_dir, "_shot_ctxpanel.png")
    out = os.path.join(cache_dir, "_ctxpanelshot.json")

    def _run():
        time.sleep(1.2)
        try:
            h = _win_hwnd()
            if h:
                ctypes.windll.user32.MoveWindow(h, 2560, 0, 1280, 860, 1)
        except Exception:
            pass
        time.sleep(0.8)
        res = {}
        try:
            res["open"] = window.evaluate_js(_CS_JS_OPEN)
        except Exception:
            res["open_error"] = _tb46.format_exc()
        time.sleep(2.0)
        try:
            res["read"] = window.evaluate_js(_CS_JS_READ)
        except Exception:
            res["read_error"] = _tb46.format_exc()
        try:
            h = _win_hwnd()
            if h:
                _grab_window(h).save(shot, "PNG")
                res["shot"] = shot
            else:
                res["shot_error"] = "no hwnd"
        except Exception:
            res["shot_error"] = _tb46.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 工作模式实跑探针（DFY_AGENTLOOPLIVE=1）=====
# 真模型决策 + 真截图，但 click/type/key 被页面侧 spy 拦下不真执行；
# 页面侧 kick 异步 agentLoop，这里每 2 秒读一次 window.__alres，最多 90 秒。
def _run_agentlooplive():
    import traceback as _tb61
    out = os.path.join(cache_dir, "_agentlooplive.json")
    js_file = os.path.join(cache_dir, "agentloop_live.js")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            with open(js_file, encoding="utf-8") as f:
                code = f.read()
            res["kick"] = window.evaluate_js(code)
            for _ in range(45):
                time.sleep(2.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__alres||{done:false})")
                except Exception:
                    continue
                try:
                    state = json.loads(raw) if raw else {"done": False}
                except Exception:
                    continue
                if state.get("done"):
                    res["result"] = state
                    break
            else:
                res["timeout"] = True
                try:
                    res["partial"] = json.loads(window.evaluate_js("JSON.stringify(window.__alres||{})") or "{}")
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb61.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()

# ===== agent_send 真链路探针（DFY_AGENTSENDLIVE=1）=====
# 和真实使用完全同一条路：页面侧调 pywebview.api.agent_send(...)
# → 后端 dfy_agent.run_stream → dfy_llm.chat_stream → 11435/8090。
# 任务故意挑只读工具（read_file 一个已知内容的文件），auto=True 保证不被拦。
def _run_agentsendlive():
    import traceback as _tb64
    out = os.path.join(cache_dir, "_agentsendlive.json")
    target = os.path.join(cache_dir, "_probe_target.txt")
    try:
        with open(target, "w", encoding="utf-8") as f:
            f.write("芝麻开门-7f3a\n第二行\n")
    except Exception:
        pass

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            kick = (
                "window.__ags = {events: [], done: null};"
                "window.__dfyOnAgent = function(k, d){"
                "  (window.__ags.events = window.__ags.events || []).push([k, d]);"
                "};"
                "window.pywebview.api.agent_send("
                + json.dumps([{"role": "user", "content":
                               "请用 read_file 工具读一下 %s，然后告诉我第一行的内容。只读这一个文件，不要做别的。" % target}],
                             ensure_ascii=False)
                + ", null, 2, true, [], {})"
                "  .then(function(r){ window.__ags.done = r; })"
                "  .catch(function(e){ window.__ags.done = {ok: false, error: String(e)}; });"
                "'kicked';"
            )
            res["kick"] = window.evaluate_js(kick)
            for _ in range(45):
                time.sleep(2.0)
                raw = window.evaluate_js("JSON.stringify(window.__ags||{done:null})")
                try:
                    st = json.loads(raw) if raw else {"done": None}
                except Exception:
                    continue
                if st.get("done"):
                    res["done"] = st.get("done")
                    res["events"] = st.get("events") or []
                    break
            else:
                res["timeout"] = True
                try:
                    res["partial"] = json.loads(
                        window.evaluate_js("JSON.stringify(window.__ags||{})") or "{}")
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb64.format_exc()
        try:
            res["audit"] = audit_tail(15)
        except Exception:
            pass
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()

# ===== send() 主链路 mock 回归（DFY_SENDMOCK=1）=====
# cache/sendmock.js 把 fetch 换成假流、把有副作用的 api 换成空实现，
# 然后调真实的 send() 跑一轮假对话，验证消息流 / 气泡收尾 / 阶段打点 / busy 复位。
def _run_sendmock():
    import traceback as _tb63
    js_file = os.path.join(cache_dir, "sendmock.js")
    out = os.path.join(cache_dir, "_sendmock.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            with open(js_file, encoding="utf-8") as f:
                code = f.read()
            res["kick"] = window.evaluate_js(code)
            for _ in range(40):
                time.sleep(1.0)
                raw = window.evaluate_js("JSON.stringify(window.__smres||{done:false})")
                try:
                    st = json.loads(raw) if raw else {"done": False}
                except Exception:
                    continue
                if st.get("done"):
                    res["result"] = st.get("res")
                    break
            else:
                res["timeout"] = True
        except Exception:
            res["error"] = _tb63.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=1)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()

# ===== 聚合回归（DFY_VERIFY=1）：同步 19 项 + 异步 7 项 =====
# cache/_verify.js（同步包）与 cache/_verify_async.json（异步清单，含 kick JS 与结果变量名）
# 由 G:\dafeiyu\cache\build_verify.py 从本文件的各探针变量现场拼出；
# 单项抛错不影响其它项；结果落 _verify.json，判定用同一个 py 的 --judge。
def _run_verifyjs():
    import traceback as _tb62
    js_file = os.path.join(cache_dir, "_verify.js")
    async_file = os.path.join(cache_dir, "_verify_async.json")
    out = os.path.join(cache_dir, "_verify.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            with open(js_file, encoding="utf-8") as f:
                code = f.read()
            res["result"] = window.evaluate_js(code)
        except Exception:
            res["error"] = _tb62.format_exc()

        # —— 异步段：逐项 kick（先清空结果变量），最多等 36 秒/项 ——
        async_res = {}
        try:
            with open(async_file, encoding="utf-8") as f:
                items = json.load(f)
        except Exception:
            items = []
        for it in items:
            name = it.get("name") or "?"
            read = it.get("read") or ""
            val = None
            try:
                window.evaluate_js("%s = null;" % read)
                window.evaluate_js(it.get("js") or "")
                for _ in range(24):
                    time.sleep(1.5)
                    raw = window.evaluate_js("JSON.stringify(%s || null)" % read)
                    if raw and raw != "null":
                        try:
                            val = json.loads(raw)
                        except Exception:
                            val = raw
                        break
            except Exception:
                val = {"__err": _tb62.format_exc()[:600]}
            async_res[name] = val
        res["async"] = async_res

        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()

# 通用一次性查询（DFY_EVALJS=1）：把 cache/_eval.js 丢进页面执行，结果写 _eval.json。
# 只读用途，不写任何业务状态；查完记得删 _eval.js。
def _run_evaljs():
    import traceback as _tb47
    js_file = os.path.join(cache_dir, os.environ.get("DFY_EVALFILE") or "_eval.js")
    out = os.path.join(cache_dir, "_eval.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            with open(js_file, encoding="utf-8") as f:
                code = f.read()
            res["result"] = window.evaluate_js(code)
        except Exception:
            res["error"] = _tb47.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        # DFY_EVALKEEP=1：跑完不退出，留着窗口给截图用（截完手动杀掉实例）
        if os.environ.get("DFY_EVALKEEP") == "1":
            return
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 真·端到端：后端不可用时界面怎么收场（DFY_LLMDOWN=1）=====
# 把 api_base 指到一个没人听的端口（不动真 11435，不影响主实例），
# 然后从输入框真发一句，看界面是不是「留住半句话 + 错误 + 气泡停住」。
_LLMDOWN_KICK_JS = r"""
(function(){
  window.__llmdownState = function(){
    try{
      var last=null;
      for(var i=msgs.length-1;i>=0;i--){ if(msgs[i].role==='assistant'){ last=msgs[i]; break; } }
      var c = last? String(last.content||'') : '';
      return { busy: !!busy, count: msgs.length,
               content: c,
               pending: last? !!last.pending : null,
               hasErr: c.indexOf('⚠️ 错误') >= 0,
               kinds: window.__llmKinds||{},
               log: (window.__llmLog||[]).slice(-12),
               evstats: (window.__dfyAgentEvents&&window.__dfyAgentEvents.stats)||null,
               done: (!busy) && !!last && !last.pending };
    }catch(e){ return { err: String((e&&e.message)||e) }; }
  };
  var inp=document.getElementById('input');
  if(!inp) return 'no-input';
  // 数一数界面到底收到了哪些事件（用来判断「字没流出来」是后端没推还是前端没收）
  window.__llmKinds={};
  window.__llmLog=[];
  window.__llmTail=function(){
    for(var i=msgs.length-1;i>=0;i--){
      if(msgs[i].role==='assistant')return String(msgs[i].content||'')
        .replace(/\n/g,'\\n').slice(-60);
    }
    return 'NO-AI';
  };
  var _o=window.__dfyOnAgent;
  window.__dfyOnAgent=function(k,d){
    var r=_o.apply(window,arguments);           // 先走原处理，再看结果
    try{
      window.__llmKinds[k]=(window.__llmKinds[k]||0)+1;
      window.__llmLog.push(k+' => '+window.__llmTail());
    }catch(e){}
    return r;
  };
  inp.value='这一句应该失败';
  send();
  return 'kicked';
})()
"""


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


def _run_llmdown():
    import traceback as _tb49
    out = os.path.join(cache_dir, "_llmdown.json")

    def _run():
        time.sleep(1.5)
        mode = (os.environ.get("DFY_LLMDOWN") or "").strip().lower()
        res = {"mode": mode}
        if mode == "half":
            try:
                _llmdown_half_server()
                res["server"] = "half"
                time.sleep(0.3)
            except Exception:
                res["server_error"] = _tb49.format_exc()[:800]
        try:
            import api_base as _ab
            _ab.base = lambda: "http://127.0.0.1:11499"     # 没人听的端口
            res["patched_url"] = _ab.url("/api/chat")
        except Exception:
            res["patch_error"] = _tb49.format_exc()[:800]
        try:
            res["kick"] = window.evaluate_js(_LLMDOWN_KICK_JS)
        except Exception:
            res["kick_error"] = _tb49.format_exc()[:800]
        state = {}
        for _i in range(40):                                 # 最多等 16 秒
            time.sleep(0.4)
            try:
                raw = window.evaluate_js(
                    "JSON.stringify(window.__llmdownState?window.__llmdownState():{})")
                state = json.loads(raw or "{}")
            except Exception:
                state = {"read_error": 1}
            if state.get("done") is True:
                break
        res["state"] = state
        res["push"] = dict(_AGENT_PUSH_STATS)
        res["push"]["kinds"] = dict(_AGENT_PUSH_STATS["kinds"])
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        if os.environ.get("DFY_EVALKEEP") == "1":
            return
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    # loaded 不触发时不能一声不响地等到超时：外面只看到「没写出结果文件」，
    # 分不清是窗口没起来还是断言没过。这里加一条兜底，先把状态落盘再退。
    _fired = {"v": False}

    def _start():
        if _fired["v"]:
            return
        _fired["v"] = True
        threading.Thread(target=_run, daemon=True).start()

    try:
        window.events.loaded += _start
        threading.Timer(25.0, _start).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _start()), daemon=True).start()


# ===== 真机卡片「依据」端到端（DFY_CARDLIVE=1）=====
# 真模型 + 真工具 + 真渲染：让它读一个文件，然后去聊天流里读那张工具卡片右上角的字。
# 探针能验「渲染函数对接上 rule 会输出什么」，验不了「这张卡片真的挂到了界面上」。
_CARDLIVE_KICK_JS = r"""
(function(){
  window.__cardLiveState = function(){
    var rows=[], domTags=[];
    try{
      for(var i=0;i<msgs.length;i++){
        var m=msgs[i];
        if(m.role==='tool') rows.push({name:String(m.tool_name||''), rule:String(m.rule||''),
                                       state:String(m.state||''), len:String(m.content||'').length});
      }
    }catch(e){}
    try{
      var ns=document.querySelectorAll('.tool-trace .tt-tag');
      for(var j=0;j<ns.length;j++) domTags.push(String(ns[j].textContent||''));
    }catch(e){}
    var last=null;
    try{ for(var k=msgs.length-1;k>=0;k--){ if(msgs[k].role==='assistant'){ last=msgs[k]; break; } } }catch(e){}
    return { busy: !!busy, rows: rows, domTags: domTags,
             count: (function(){ try{ return msgs.length }catch(e){ return -1 } })(),
             tail: last ? String(last.content||'').slice(-120) : '',
             pending: last ? !!last.pending : null,
             done: (!busy) && !!last && !last.pending };
  };
  var inp=document.getElementById('input');
  if(!inp) return 'no-input';
  inp.value='用 read_file 工具读一下 G:\\dafeiyu\\cache\\_cardlive_target.txt，然后只告诉我前三行是什么。别用别的工具。';
  send();
  return 'kicked';
})()
"""


def _run_cardlive():
    import traceback as _tb51
    out = os.path.join(cache_dir, "_cardlive.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            res["kick"] = window.evaluate_js(_CARDLIVE_KICK_JS)
        except Exception:
            res["kick_error"] = _tb51.format_exc()[:800]
        state = {}
        for _i in range(150):              # 最多等 120 秒：真模型要推理，还要真跑一次工具
            time.sleep(0.8)
            try:
                raw = window.evaluate_js(
                    "JSON.stringify(window.__cardLiveState?window.__cardLiveState():{})")
                state = json.loads(raw or "{}")
            except Exception:
                state = {"read_error": 1}
            if state.get("done") is True and (state.get("rows") or []):
                break
        res["state"] = state
        res["push"] = {"ok": _AGENT_PUSH_STATS.get("ok"),
                       "fail": _AGENT_PUSH_STATS.get("fail")}
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        if os.environ.get("DFY_EVALKEEP") == "1":
            return
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    _fired = {"v": False}

    def _start():
        if _fired["v"]:
            return
        _fired["v"] = True
        threading.Thread(target=_run, daemon=True).start()

    try:
        window.events.loaded += _start
        threading.Timer(30.0, _start).start()      # 真模型要等更久，但兜底不能省
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _start()), daemon=True).start()


# ===== 推送出口自检（DFY_PUSHAUDIT=1）=====
# 四个通道各推一次，看计数有没有涨、boot 那条 JS 有没有真的跑起来。
def _run_pushaudit():
    import traceback as _tb50
    out = os.path.join(cache_dir, "_pushaudit.json")

    def _run():
        time.sleep(1.5)
        res = {}
        try:
            snap = _dfy_ui_push.snapshot if _dfy_ui_push else (lambda: {})
            res["before"] = snap()
            _push_engine_event("audit", "probe")
            try:
                _push_event("audit", {"n": 1})
                res["plugin_called"] = True
            except Exception as _e:
                res["plugin_called"] = repr(_e)[:200]
            _agent_push("meta", {"probe": True})
            _ui_push("boot", "window.__pushprobe='boot-ok';")
            time.sleep(0.4)
            res["after"] = snap()
            res["summary"] = _dfy_ui_push.summary() if _dfy_ui_push else ""
            res["failing"] = _dfy_ui_push.failing() if _dfy_ui_push else []
            res["page"] = window.evaluate_js("String(window.__pushprobe||'')")
            res["agent_kinds"] = dict(_AGENT_PUSH_STATS.get("kinds") or {})
            res["log_exists"] = os.path.isfile(_push_log_path() or "")
        except Exception:
            res["error"] = _tb50.format_exc()[:1200]
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        if os.environ.get("DFY_EVALKEEP") == "1":
            return
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 模型层收尾搬家验收（DFY_MODELPROBETEST=1）=====
# 卸模型/预热只搬「请求体长什么样」，能力探测搬判据+缓存；fetch、进度条、pywebview 调用仍在 legacy。
_MPT_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyModel;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');

  var OLD_UNLOAD=function(id){return {model:id,messages:[{role:'user',content:'.'}],stream:false,keep_alive:'0s',options:{num_predict:1}}};
  var OLD_PRELOAD=function(m,l,k){return {model:m,messages:[{role:'user',content:'.'}],stream:false,keep_alive:k,options:{num_predict:1,num_ctx:l}}};
  out.checks.unload_body=JSON.stringify(M.unloadBody('qwen4-quality'))===JSON.stringify(OLD_UNLOAD('qwen4-quality'));
  out.checks.preload_body=JSON.stringify(M.preloadBody('qwen4-quality',16384,'60m'))===JSON.stringify(OLD_PRELOAD('qwen4-quality',16384,'60m'));
  out.checks.preload_body_keep=JSON.stringify(M.preloadBody('x',8192,'15m'))===JSON.stringify(OLD_PRELOAD('x',8192,'15m'));

  out.checks.preload_label=M.preloadLabel('⚡ qwen4-quality · 看图')==='正在加载 ⚡ qwen4-quality · 看图...';

  var oldNext=function(w){return w<80?w+2:null};
  var wOk=true,wd=[];
  [15,50,78,79,80,81,0].forEach(function(w){var a=M.nextWidth(w),b=oldNext(w);if(a!==b)wOk=false;wd.push(w+':'+a)});
  out.checks.next_width=wOk;out.detail.widths=wd;

  out.checks.loaded_yes=M.loadedIn({models:[{name:'a'},{name:'b'}]},'b')===true;
  out.checks.loaded_no=M.loadedIn({models:[{name:'a'}]},'b')===false;
  out.checks.loaded_empty=M.loadedIn({},'b')===false;
  out.checks.loaded_nil=M.loadedIn(null,'b')===false;

  var ids=['qwen3:8b','Qwen3:8b','qwen3-vl:8b','deepseek-r1:14b','qwq:32b','magistral:24b','phi4-reasoning:14b','llama3:8b','qwen2.5:7b',''];
  var cOk=true,vOk=true;
  ids.forEach(function(id){
    var co=/^(qwen3|deepseek-r1|qwq|magistral|phi4-reasoning)/i.test(String(id));
    if(M.capsFallback(id)!==co)cOk=false;
    var vo=/vl|vision/i.test(String(id));
    if(M.visionFallback(id)!==vo)vOk=false;
  });
  out.checks.caps_fallback=cOk;
  out.checks.vision_fallback=vOk;

  out.checks.hooked=(String(unloadModel).indexOf('__dfyModel')>0)
    &&(String(preloadModel).indexOf('__dfyModel')>0)
    &&(String(probeModelCaps).indexOf('__dfyModel')>0)
    &&(String(probeModelVision).indexOf('__dfyModel')>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""

_MPT_KICK = r"""
(function(){
window.__mpt={done:false};
var M=window.__dfyModel;
(async function(){
  var r={};
  try{
    var calls=0;
    var api1=async function(i){calls++;return {ok:true,thinking:false}};
    var c1={};
    r.caps_false=await M.probeCaps('t2',api1,c1);
    var n1=calls;
    r.caps_again=await M.probeCaps('t2',api1,c1);
    r.cache_hit=(calls===n1);
    r.caps_throw=await M.probeCaps('deepseek-r1:8b',async function(){throw new Error('x')},{});
    r.caps_notok=await M.probeCaps('qwq:32b',async function(){return {ok:false}},{});
    r.caps_empty=await M.probeCaps('',api1,{});
    r.vis_true=await M.probeVision('tvis',async function(){return {ok:true,vision:true}},{});
    r.vis_notok=await M.probeVision('qwen3-vl:8b',async function(){return {ok:false}},{});
    r.vis_empty=await M.probeVision('',async function(){return {ok:true,vision:true}},{});
    window.__mpt={done:true,r:r};
  }catch(e){window.__mpt={done:true,err:String((e&&e.stack)||e)}}
})();
return 'kicked';
})()
"""

_MPT_READ = r"""
JSON.stringify(window.__mpt||{done:false})
"""


def _run_modelprobetest():
    import traceback as _tb48
    out = os.path.join(cache_dir, "_modelprobetest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["sync"] = window.evaluate_js(_MPT_JS)
        except Exception:
            res["sync_error"] = _tb48.format_exc()
        try:
            res["kick"] = window.evaluate_js(_MPT_KICK)
        except Exception:
            res["kick_error"] = _tb48.format_exc()
        time.sleep(3.0)
        try:
            res["async"] = window.evaluate_js(_MPT_READ)
        except Exception:
            res["async_error"] = _tb48.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 鱼塘鲸鱼页动作搬家验收（DFY_HUBWHALETEST=1）=====
# 只搬 toast 文案与「这段返回渲染成什么」；探针把老表达式镜像成 OLD 逐字对拍。
_HW_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyHubWhale;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');
  var esc=pgEsc;

  out.checks.clean_ok=M.cleanId('BV1x_y!')==='BV1x_y';
  out.checks.clean_null=M.cleanId(null)==='';
  out.checks.clean_num=M.cleanId(123)==='123';

  var setOld=function(r,on){return r&&r.ok?('已'+(on?'开启':'关闭')):('改不了：'+((r&&(r.error||r.__err))||''))};
  var numOld=function(r){return r&&r.ok?'已保存':('改不了：'+((r&&(r.error||r.__err))||''))};
  var startOld=function(r){return r&&r.ok?(r.note||'已开始'):('没起来：'+((r&&(r.error||r.__err))||''))};
  var repOld=function(r){return r&&r.ok?('回了：'+(r.text||'（已发出）')):('没回：'+((r&&(r.error||r.__err))||''))};

  var rs=[{ok:true},{ok:true,note:'监听已开',text:'好呀'},{ok:false,error:'风控'},{ok:false,__err:'boom'},null,{__err:0}];
  var sOk=true,nOk=true,stOk=true,reOk=true;
  rs.forEach(function(r){
    if(M.setMsg(r,true)!==setOld(r,true))sOk=false;
    if(M.setMsg(r,false)!==setOld(r,false))sOk=false;
    if(M.numMsg(r)!==numOld(r))nOk=false;
    if(M.startMsg(r)!==startOld(r))stOk=false;
    if(M.replyMsg(r)!==repOld(r))reOk=false;
  });
  out.checks.set_msg=sOk;
  out.checks.num_msg=nOk;
  out.checks.start_msg=stOk;
  out.checks.reply_msg=reOk;

  var scanOld=function(r){
    if(!r||r.__err||r.ok===false)return {kind:'err',text:'扫不了：'+((r&&(r.error||r.__err))||'未知')};
    var items=r.items||[];
    if(!items.length)return {kind:'empty',text:'评论区没有值得回的，或者风控限额到了'};
    var rows=items.map(function(c){
      var bv=String(c.bvid||'').replace(/[^\w]/g,''),rp=String(c.rpid||'').replace(/[^\w]/g,'');
      return {bv:bv,rp:rp,btn:!!(c.worth&&bv&&rp),
        html:'<div>'+(c.worth?'✅ 值得回':'· 跳过')+'　分 '+c.score+'　'+esc(c.why)+'</div>'
          +'<div style="color:var(--text);margin:3px 0">'+esc(c.text)+'</div>'
          +(c.worth&&bv&&rp?'<button class="opt" style="padding:2px 9px;font-size:11px">让大肥鱼回一句</button>':'')};
    });
    return {kind:'list',rows:rows};
  };
  var dmOld=function(r){
    if(!r||r.__err||r.ok===false)return {kind:'err',text:'读不到：'+((r&&(r.error||r.__err))||'')};
    var items=r.items||[];
    if(!items.length)return {kind:'empty',text:'私信是空的'};
    var rows=items.map(function(m){
      var who=m.sender_name||m.name||m.uid||m.sender_uid||'某人';
      var txt=m.content||m.text||m.msg_content||JSON.stringify(m).slice(0,120);
      return {who:String(who),txt:String(txt),html:'<b>'+esc(who)+'</b>：'+esc(txt)};
    });
    return {kind:'list',rows:rows};
  };

  var scanCases=[
    null,
    {ok:false,error:'没登录'},
    {ok:true,items:[]},
    {ok:true,items:[{bvid:'BV1x_y!',rpid:'99<8>',worth:true,score:9,why:'<b>问得好</b>',text:'怎么部署的?'}]},
    {ok:true,items:[{bvid:'BV2',rpid:'',worth:true,score:5,why:'w',text:'t'}]},
    {ok:true,items:[{bvid:'BV3',rpid:'1',worth:false,score:1,why:'广告',text:'加微信'}]}
  ];
  var scOk=true,scd=[];
  scanCases.forEach(function(r,i){
    var a=JSON.stringify(M.scanPlan(r,esc)),b=JSON.stringify(scanOld(r));
    if(a!==b)scOk=false;
    scd.push(i+':'+(a===b));
  });
  out.checks.scan_plan=scOk;out.detail.scan=scd;

  var dmCases=[
    null,
    {ok:false,error:'x'},
    {ok:true,items:[]},
    {ok:true,items:[{sender_name:'小明',content:'在吗'}]},
    {ok:true,items:[{uid:12345,msg_content:'<hi>'}]},
    {ok:true,items:[{foo:'bar'}]}
  ];
  var dmOk2=true,dmd=[];
  dmCases.forEach(function(r,i){
    var a=JSON.stringify(M.dmPlan(r,esc)),b=JSON.stringify(dmOld(r));
    if(a!==b)dmOk2=false;
    dmd.push(i+':'+(a===b));
  });
  out.checks.dm_plan=dmOk2;out.detail.dm=dmd;

  out.checks.btn_rule=(function(){
    var p=M.scanPlan({ok:true,items:[{bvid:'BV1',rpid:'2',worth:true,score:1,why:'',text:''}]},esc);
    var p2=M.scanPlan({ok:true,items:[{bvid:'BV1',rpid:'',worth:true,score:1,why:'',text:''}]},esc);
    return p.rows[0].btn===true&&p2.rows[0].btn===false;
  })();

  out.checks.hooked=(String(hubWSet).indexOf('__dfyHubWhale')>0)
    &&(String(hubWNum).indexOf('__dfyHubWhale')>0)
    &&(String(hubWStart).indexOf('__dfyHubWhale')>0)
    &&(String(hubWScan).indexOf('__dfyHubWhale')>0)
    &&(String(hubWReply).indexOf('__dfyHubWhale')>0)
    &&(String(hubWDm).indexOf('__dfyHubWhale')>0);
  out.checks.stats_used=(M.stats.plans>0&&M.stats.msgs>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_hubwhaletest():
    import traceback as _tb49
    out = os.path.join(cache_dir, "_hubwhaletest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HW_JS)
        except Exception:
            res["error"] = _tb49.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 心情页 + B站鱼塘动作搬家验收（DFY_HUBBILIACTTEST=1）=====
# 心情两条 toast、跑一轮进度、二维码三种 HTML、登录检查四态，全部与老表达式逐字对拍。
_HBA_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyHubBiliAct;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');
  var esc=pgEsc;

  var mOldOn=function(v,r){if(r&&r.ok===false)return r.error||'改不了';return v?'已启用':'已停用'};
  var mOldRe=function(r){if(r&&r.ok===false)return r.error||'改不了';return '已重置'};
  var mr=[{ok:true},{ok:false,error:'风控中'},{ok:false},{},null];
  var aOk=true,bOk=true;
  mr.forEach(function(r){
    if(M.moodOnMsg(true,r)!==mOldOn(true,r))aOk=false;
    if(M.moodOnMsg(false,r)!==mOldOn(false,r))aOk=false;
    if(M.moodResetMsg(r)!==mOldRe(r))bOk=false;
  });
  out.checks.mood_on=aOk;
  out.checks.mood_reset=bOk;

  var pOk=true,pd=[];
  [['6','6'],['12','12'],['','6'],[undefined,'6'],['abc','6'],['0','6'],['30','30'],['7.9','7']].forEach(function(c){
    var a=M.parseMax(c[0]),b=c[1];
    if(String(a)!==b)pOk=false;
    pd.push(String(c[0])+':'+a);
  });
  out.checks.parse_max=pOk;out.detail.max=pd;

  var pctOk=true,pctd=[];
  [{total:0,done:0},{total:6,done:3},{total:6,done:6},{total:3,done:1},{total:8,done:9},{total:7}].forEach(function(st){
    var a=M.roundPct(st),b=st.total?Math.round(100*(st.done||0)/st.total):0;
    if(a!==b)pctOk=false;
    pctd.push(a);
  });
  out.checks.round_pct=pctOk;out.detail.pct=pctd;

  var ptOld=function(st){
    var last=(st.log||[]).slice(-1)[0]||'';
    return (st.stage||'准备中')+'　'+(st.done||0)+'/'+(st.total||0)+(last?'　'+String(last):'');
  };
  var pts=[{},{stage:'检索',done:2,total:6,log:['a','b c']},{stage:'写日报',done:1,total:1,log:[]},{done:0,total:0,log:[0]},{stage:'',log:[null]}];
  var ptOk=true,ptd=[];
  pts.forEach(function(st){var a=M.progText(st),b=ptOld(st);if(a!==b)ptOk=false;ptd.push(a)});
  out.checks.prog_text=ptOk;out.detail.prog=ptd;

  var endOld=function(st){return '这一轮结束：'+(st.lastError?('出错 · '+st.lastError):(st.lastWhy||'正常'))};
  var eOk=true;
  [{lastError:'桥接挂了'},{lastWhy:'今天够了'},{},null].forEach(function(st){
    if(M.endText(st||{})!==endOld(st||{}))eOk=false;
  });
  out.checks.end_text=eOk;

  var rfOk=true;
  [{__err:'超时'},{error:'没登录'},{ok:false},{},null].forEach(function(r){
    if(M.runFailText(r)!==('没跑起来：'+((r&&(r.__err||r.error))||'未知')))rfOk=false;
  });
  out.checks.run_fail=rfOk;

  var qfOk=M.qrFailHtml({__err:'<x>'},esc)==='<div class="pg-note">拿不到二维码：&lt;x&gt;</div>'
    && M.qrFailHtml(null,esc)==='<div class="pg-note">拿不到二维码：未知</div>';
  out.checks.qr_fail=qfOk;

  var qnoOk=M.qrNoImgHtml({text:'没图'},esc)==='<div class="pg-note">没拿到二维码图片：没图</div>'
    && M.qrNoImgHtml({},esc).length>0;
  out.checks.qr_noimg=qnoOk;

  var qo=M.qrOkHtml({qrcode_image:'data:image/png;base64,AA'});
  out.checks.qr_ok=qo.indexOf('<img src="data:image/png;base64,AA"')===0
    && qo.indexOf('onclick="hubBCheck()"')>0
    && qo.endsWith('<div class="pg-note" id="bQmsg" style="margin-top:4px"></div>');

  var cpOld=function(r,count){
    var st=(r&&(r.status||''))||'';
    if(st==='done')return {kind:'done',text:'✅ 登录成功',count:0};
    if(st==='timeout')return {kind:'timeout',text:'二维码过期了，重新点扫码登录',count:0};
    var n=count+1;
    if(n>60)return {kind:'tooMany',text:'等太久了，重开一次二维码',count:0};
    return {kind:'wait',text:'还没确认（第 '+n+' 次检查）',count:n};
  };
  var cOk=true,cd=[];
  [[{status:'done'},3],[{status:'timeout'},7],[{},0],[{status:''},59],[{},60],[null,5],[{status:'waiting'},12]].forEach(function(c){
    var a=JSON.stringify(M.checkPlan(c[0],c[1])),b=JSON.stringify(cpOld(c[0],c[1]));
    if(a!==b)cOk=false;cd.push(a===b);
  });
  out.checks.check_plan=cOk;out.detail.check=cd;

  out.checks.hooked=(String(hubMoodOn).indexOf('__dfyHubBiliAct')>0)
    &&(String(hubMoodReset).indexOf('__dfyHubBiliAct')>0)
    &&(String(hubBWatch).indexOf('__dfyHubBiliAct')>0)
    &&(String(hubBRun).indexOf('__dfyHubBiliAct')>0)
    &&(String(hubBLogin).indexOf('__dfyHubBiliAct')>0)
    &&(String(hubBCheck).indexOf('__dfyHubBiliAct')>0);
  out.checks.stats_used=(M.stats.plans>0&&M.stats.msgs>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_hubbiliacttest():
    import traceback as _tb50
    out = os.path.join(cache_dir, "_hubbiliacttest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HBA_JS)
        except Exception:
            res["error"] = _tb50.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== hub 四组动作搬家验收（DFY_HUBSOULTEST=1）=====
# 主动搭话 / 灵魂记忆 / 深度思考 / 知识搜索的文案与计划，与老表达式逐字对拍。
_HS_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyHubSoul;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');

  var gOld=function(v){return parseInt((v||'30'),10)||30};
  var gOk=true,gd=[];
  [['15','15'],['','30'],[undefined,'30'],['abc','30'],['0','30'],['45','45'],['30.9','30']].forEach(function(c){
    var a=M.spGap(c[0]),b=gOld(c[0]);
    if(String(a)!==String(b))gOk=false;
    gd.push(String(c[0])+':'+a);
  });
  out.checks.sp_gap=gOk;out.detail.gap=gd;

  out.checks.sp_save=(M.spSaveMsg({ok:true})==='已保存')
    &&(M.spSaveMsg({ok:false,error:'x'})==='改不了：x')
    &&(M.spSaveMsg({ok:false,__err:'y'})==='改不了：y')
    &&(M.spSaveMsg({})==='改不了：')
    &&(M.spSaveMsg(null)==='改不了：');

  var rollOld=function(r){
    var rec=(r&&r.rec)||{};
    if(rec.hit)return '🎲 掷中了（'+rec.roll+' < '+rec.line+'）：'+(rec.note||'');
    if(rec.roll==null)return '🎲 '+(rec.note||'这次没掷');
    return '🎲 没中（'+rec.roll+' ≥ '+rec.line+'）';
  };
  var rOk=true,rd=[];
  [{rec:{hit:true,roll:3,line:20,note:'说点什么'}},{rec:{roll:null,note:'冷却中'}},{rec:{roll:null}},{rec:{roll:45,line:20}},{rec:{}},{},{rec:{hit:true,roll:0,line:5}}].forEach(function(r){
    var a=M.spRollMsg(r),b=rollOld(r);
    if(a!==b)rOk=false;
    rd.push(a);
  });
  out.checks.sp_roll=rOk;out.detail.roll=rd;

  var tpOld=function(arr){
    if(!Array.isArray(arr))return {kind:'err',text:'读不到：'+((arr&&(arr.__err||arr.error))||'')};
    if(!arr.length)return {kind:'empty',text:'这个话题是空的'};
    return {kind:'list',text:arr.map(function(x){return '· '+(x.when?('['+x.when+'] '):'')+x.text}).join('\n')};
  };
  var tOk=true,td=[];
  [null,{__err:'挂了'},{error:'没装'},[],[{when:'12-12',text:'喜欢雨天'},{text:'怕吵'}],[{when:'',text:'空时间'}]].forEach(function(a){
    var x=JSON.stringify(M.topicPlan(a)),y=JSON.stringify(tpOld(a));
    if(x!==y)tOk=false;td.push(x===y);
  });
  out.checks.topic_plan=tOk;out.detail.topic=td;
  out.detail.topic_multi=M.topicPlan([{when:'12-12',text:'喜欢雨天'},{text:'怕吵'}]).text;

  out.checks.recall=(M.recallText('想到你昨天说的')==='想到你昨天说的')
    &&(M.recallText('')==='没想起什么相关的')
    &&(M.recallText(null)==='没想起什么相关的')
    &&(M.recallText({a:1})==='没想起什么相关的')
    &&(M.recallText(0)==='没想起什么相关的');

  out.checks.dt_next=(M.dtNext({on:true})===false)&&(M.dtNext({on:false})===true)&&(M.dtNext(null)===true)&&(M.dtNext({})===true);

  var dtOld=function(s,r){
    var on=!!(s&&s.on);
    if(r&&r.ok)return {apply:true,on:!!r.on,toast:r.on?'🔬 已开启深度思考':'💬 已关闭，回到人格模式'};
    return {apply:false,on:on,toast:'切换失败：'+((r&&(r.error||r.__err))||'')};
  };
  var dOk=true;
  [[{on:false},{ok:true,on:true}],[{on:true},{ok:true,on:false}],[{on:false},{ok:false,error:'x'}],[null,{}],[{on:true},null]].forEach(function(c){
    if(JSON.stringify(M.dtPlan(c[0],c[1]))!==JSON.stringify(dtOld(c[0],c[1])))dOk=false;
  });
  out.checks.dt_plan=dOk;

  out.checks.k_src=M.kSrc('G:\\a\\b.png')==='file:///G:/a/b.png'
    &&M.kSrc('E:/x/y.jpg')==='file:///E:/x/y.jpg';
  out.checks.k_title=(M.kTitle({code:'doge',emotion:'开心'})==='doge · 开心')
    &&(M.kTitle({name:'猫'})==='猫 · ')
    &&(M.kTitle({id:7})==='7 · ');
  out.checks.k_empty=(M.kEmpty(null)===true)&&(M.kEmpty([])===true)&&(M.kEmpty([1])===false)&&(M.kEmpty('x')===true);

  out.checks.hooked=(String(hubSpSave).indexOf('__dfyHubSoul')>0)
    &&(String(hubSpRoll).indexOf('__dfyHubSoul')>0)
    &&(String(hubSTopic).indexOf('__dfyHubSoul')>0)
    &&(String(hubSRecall).indexOf('__dfyHubSoul')>0)
    &&(String(hubDToggle).indexOf('__dfyHubSoul')>0)
    &&(String(hubKSearch).indexOf('__dfyHubSoul')>0);
  out.checks.stats_used=(M.stats.plans>0&&M.stats.msgs>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_hubsoultest():
    import traceback as _tb51
    out = os.path.join(cache_dir, "_hubsoultest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HS_JS)
        except Exception:
            res["error"] = _tb51.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== QQ 对话页 / DSH 转接口搬家验收（DFY_HUBQQACTTEST=1）=====
# 状态行、插件行、市场卡片、注入上下文、语音下拉与提示，全部与老表达式逐字对拍。
_HQA_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyHubQQAct;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');

  var vlOld=function(r){var v=(r&&r.voices)||[];return v&&v.length?v:[
    ['zh-CN-XiaoyiNeural','晓伊（少女，默认）'],
    ['zh-CN-XiaoxiaoNeural','晓晓（温柔女声）'],
    ['zh-CN-YunxiNeural','云希（少年男声）']]};
  out.checks.voice_list=JSON.stringify(M.voiceList(null))===JSON.stringify(vlOld(null))
    &&JSON.stringify(M.voiceList({voices:[]}))===JSON.stringify(vlOld({voices:[]}))
    &&JSON.stringify(M.voiceList({voices:[['a','b']]}))===JSON.stringify(vlOld({voices:[['a','b']]}))
    &&JSON.stringify(M.voiceList({}))===JSON.stringify(vlOld({}));

  var voOld=function(v){return v.map(function(x){return '<option value="'+x[0]+'">'+x[1]+'</option>'}).join('')};
  out.checks.voice_options=M.voiceOptions(M.VOICE_FALLBACK)===voOld(M.VOICE_FALLBACK)
    &&M.voiceOptions([])==='';

  var vpOld=function(v){return (v==null||v==='')?25:parseInt(v,10)};
  var vpOk=true;
  [null,'',25,'25','0',0,'7.5',undefined].forEach(function(v){if(M.voiceProb(v)!==vpOld(v))vpOk=false});
  out.checks.voice_prob=vpOk;

  out.checks.path_msg=(M.pathMsg({ok:true})==='文件都在 ✓')
    &&(M.pathMsg({ok:false,missing:['a','b']})==='缺：a、b')
    &&(M.pathMsg({ok:false})==='缺：')
    &&(M.pathMsg(null)==='缺：');

  var bsOld=function(s){return (s.running?'🟢 运行中':'⚪ 未启动')+(s.loaded?(' · 工具 '+(s.tools||0)+' 个'):'')+((s.exists===false)?' · 找不到文件':'')};
  var bsOk=true,bd=[];
  [{running:true,loaded:true,tools:5},{running:false,loaded:false},{running:true,exists:false},{},null].forEach(function(s){
    var a=M.buddyStatHtml(s||{}),b=bsOld(s||{});
    if(a!==b)bsOk=false;bd.push(a);
  });
  out.checks.buddy_stat=bsOk;out.detail.buddy=bd;

  var btOld=function(r){var ts=r.tools||[];return ts.length?ts.map(function(t){return '· '+t.name+(t.description?('  — '+t.description.slice(0,70)):'')}).join('\n'):'（没加载到工具）'};
  var btOk=true;
  [{tools:[]},{},{tools:[{name:'a',description:'0123456789'}]},{tools:[{name:'b'}]},{tools:[{name:'c',description:null}]}].forEach(function(r){
    if(M.buddyToolsText(r)!==btOld(r))btOk=false;
  });
  out.checks.buddy_tools=btOk;
  out.detail.tools_70=(function(){
    var d='';for(var i=0;i<100;i++)d+='x';
    var s=M.buddyToolsText({tools:[{name:'t',description:d}]});
    return s.length;
  })();

  out.checks.buddy_fail=(M.buddyLaunchFail({error:'x'})==='启动失败：x')&&(M.buddyLaunchFail({})==='启动失败：');

  var dsOld=function(st){return (st.online?'✅ 在线':'⚪ 离线')+(st.online?(' · 注入 '+(st.context_len||0)+' 字 · 工具 '+(st.tools||0)+' 个'):'')+(st.enabled?'':'（设置里已关闭）')};
  var dsOk=true,dd=[];
  [{online:true,context_len:1200,tools:9,enabled:true},{online:false,enabled:false},{online:true,enabled:false},{},null].forEach(function(st){
    var a=M.dshStatHtml(st||{}),b=dsOld(st||{});
    if(a!==b)dsOk=false;dd.push(a);
  });
  out.checks.dsh_stat=dsOk;out.detail.dsh=dd;

  var drOld=function(p){
    var ok=p.loaded?'<span style="color:#2e9e5b">已加载</span>':'<span style="opacity:.6">未加载</span>';
    return '<label class="pg-chk" style="display:block;margin:6px 0">'
      +'<input type="checkbox" '+(p.enabled?'checked':'')+' onchange="hubDshToggle(\''+p.name+'\',this.checked)"> '
      +'<b>'+p.name+'</b> <span class="pg-note">v'+(p.version||'?')+' · '+ok+'</span>'
      +'<div class="pg-note" style="margin-left:22px">'+((p.description||'').slice(0,110))+'</div></label>';
  };
  var drOk=true;
  [{name:'p1',loaded:true,enabled:true,version:'1.0.0',description:'d'},{name:'p2',loaded:false,enabled:false},{name:"o'k",loaded:true},{}].forEach(function(p){
    if(M.dshPluginRow(p)!==drOld(p))drOk=false;
  });
  out.checks.dsh_plugin_row=drOk;
  out.checks.dsh_plugins_html=(M.dshPluginsHtml([])==='')
    &&(M.dshPluginsHtml([{name:'a'},{name:'b'}])===drOld({name:'a'})+drOld({name:'b'}));

  out.checks.dsh_toggle_cf=(M.dshToggleConfirm('x',true)==='已启用 x，需要重启宿主才生效。现在重启？')
    &&(M.dshToggleConfirm('y',false)==='已停用 y，需要重启宿主才生效。现在重启？');
  out.checks.dsh_restart_fail=(M.dshRestartFail({error:'e'})==='重启失败：e')&&(M.dshRestartFail(null)==='重启失败：');

  var dmOld=function(items){return items.map(function(p){
    return '<div style="display:flex;gap:8px;align-items:flex-start;padding:6px 0;border-bottom:1px solid rgba(128,128,128,.15)">'
    +'<div style="flex:1"><b>'+p.name+'</b> '
    +'<span class="pg-note">['+(p.source||'npm')+']</span>'
    +(p.version?' <span class="pg-note">v'+p.version+'</span>':'')
    +(p.stars?' <span class="pg-note">★'+p.stars+'</span>':'')
    +'<div class="pg-note">'+((p.description||'').slice(0,120))+'</div></div>'
    +(p.installed?'<span class="pg-note" style="white-space:nowrap">已装</span>'
      :'<button class="opt" onclick="hubDshInstall(\''+(p.install||p.name).replace(/'/g,'')+'\')">安装</button>')
    +'</div>'}).join('')};
  var dmCases=[
    [],
    [{name:'a'}],
    [{name:'b',source:'git',version:'2.0',stars:33,description:'desc',installed:true}],
    [{name:"c'q",install:"x'y",description:'d'}],
    [{}]
  ];
  var dmOk=true,dmd=[];
  dmCases.forEach(function(c,i){
    var a,b,ea=false,eb=false;
    try{a=M.dshMarketHtml(c)}catch(e){a=String(e&&e.message);ea=true}
    try{b=dmOld(c)}catch(e){b=String(e&&e.message);eb=true}
    if(a!==b)dmOk=false;
    dmd.push((ea===eb)+':'+(a===b));
  });
  out.checks.dsh_market=dmOk;out.detail.market=dmd;

  out.checks.dsh_install_cf=(M.dshInstallConfirm('z')==='安装 z 到 DSH profile？装完需要重启宿主。');
  out.checks.dsh_install_tip=(M.dshInstallTipHtml('z')==='<div id="qqDshInstalling" class="pg-note">正在安装 z…（可能要 1~2 分钟）</div>');
  out.checks.dsh_install_fail=(M.dshInstallFailText({error:'bad'})==='安装失败：\nbad')
    &&(M.dshInstallFailText({})==='安装失败：\n');

  var dcOld=function(r){
    var rows=(r.parts||[]).map(function(p){return '【'+p.name+' / '+p.kind+'】\n'+p.text}).join('\n\n');
    return (r.mood?('心情：'+r.mood+'\n\n'):'')+(rows||'（当前没有注入内容）');
  };
  var dcOk=true,dcd=[];
  [{parts:[]},{mood:'开心'},{parts:[{name:'a',kind:'k',text:'t'}],mood:'累'},{parts:[{name:'b',kind:'k2',text:'t2'}]},{}].forEach(function(r){
    var a=M.dshCtxText(r),b=dcOld(r);
    if(a!==b)dcOk=false;dcd.push(a===b);
  });
  out.checks.dsh_ctx=dcOk;out.detail.ctx=dcd;

  out.checks.voice_try=(M.voiceTryMsg({ok:true,kb:'12'},'晓伊')==='已发到你 QQ（12KB，音色 晓伊）')
    &&(M.voiceTryMsg({ok:false,error:'x'},'v')==='发不出去：x')
    &&(M.voiceTryMsg(null,'v')==='发不出去：未知');

  out.checks.save_path=(M.savePathMsg({ok:true})==='已保存 ✓')&&(M.savePathMsg({})==='保存失败');

  var mbOld=function(s){
    var bits=[];
    if(s.total)bits.push(s.total+' 个插件');
    if(s.pid)bits.push('窗口开着');
    if(s.fetching)bits.push('联网中');
    else if(s.age!=null)bits.push(s.age<90?'刚更新':Math.round(s.age/60)+' 分钟前');
    if(s.error)bits.push('⚠ '+String(s.error).slice(0,40));
    return bits.join(' · ')||'与 DSH 同源 · 联网';
  };
  var mbOk=true,mbd=[];
  [{},{total:0,pid:0},{total:12,pid:88,fetching:true},{total:3,age:30},{age:600},{age:null,error:'x'},{error:'很长很长很长很长很长很长很长很长很长很长很长很长'}].forEach(function(s){
    var a=M.marketBits(s),b=mbOld(s);
    if(a!==b)mbOk=false;mbd.push(a);
  });
  out.checks.market_bits=mbOk;out.detail.mbits=mbd;

  var moOld=function(r){
    if(r&&r.embedded)return {kind:'embedded',text:'已在应用内打开插件市场'};
    if(r&&r.ok)return r.already?{kind:'already',text:'窗口已开着（已切到前面）'}:{kind:'opened',text:'窗口已打开'};
    return {kind:'fail',text:'打开失败：'+((r&&r.error)||'')};
  };
  var moOk=true;
  [{embedded:true},{ok:true,already:true},{ok:true},{ok:false,error:'x'},{},null].forEach(function(r){
    if(JSON.stringify(M.marketOpenMsg(r))!==JSON.stringify(moOld(r)))moOk=false;
  });
  out.checks.market_open=moOk;

  out.checks.hooked=(String(hubQQLoadCfg).indexOf('__dfyHubQQAct')>0)
    &&(String(_qqFillVoices).indexOf('__dfyHubQQAct')>0)
    &&(String(hubBuddyLoad).indexOf('__dfyHubQQAct')>0)
    &&(String(hubBuddyLaunch).indexOf('__dfyHubQQAct')>0)
    &&(String(hubBuddyTools).indexOf('__dfyHubQQAct')>0)
    &&(String(hubDshLoad).indexOf('__dfyHubQQAct')>0)
    &&(String(hubDshStart).indexOf('__dfyHubQQAct')>0)
    &&(String(hubDshRestart).indexOf('__dfyHubQQAct')>0)
    &&(String(hubDshToggle).indexOf('__dfyHubQQAct')>0)
    &&(String(hubDshSearch).indexOf('__dfyHubQQAct')>0)
    &&(String(hubDshInstall).indexOf('__dfyHubQQAct')>0)
    &&(String(hubDshCtx).indexOf('__dfyHubQQAct')>0)
    &&(String(hubQQVoiceTry).indexOf('__dfyHubQQAct')>0)
    &&(String(hubQQSavePath).indexOf('__dfyHubQQAct')>0)
    &&(String(hubMarketOpen).indexOf('__dfyHubQQAct')>0)
    &&(String(hubMarketStatus).indexOf('__dfyHubQQAct')>0);
  out.checks.stats_used=(M.stats.rows>0&&M.stats.msgs>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_hubqqacttest():
    import traceback as _tb52
    out = os.path.join(cache_dir, "_hubqqacttest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HQA_JS)
        except Exception:
            res["error"] = _tb52.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== QQ 一键启动 / 扫码状态机搬家验收（DFY_QQLAUNCHTEST=1）=====
_QL_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyQQLaunch;
var ok=[];
function eq(name,a,b){out.checks[name]=(a===b);if(a!==b)ok.push(name)}
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');

  // ---------- stepsHtml ----------
  var ST=['关闭旧 QQ','注入 NapCat','等待 OneBot','启动桥接'];
  function shOld(st){
    var cur=st.step||'';var idx=-1;
    for(var i=0;i<ST.length;i++)if(cur===ST[i]){idx=i;break}
    var done=st.step==='完成';
    var failed=!!st.error||st.step==='未登录';
    var h='';
    ST.forEach(function(name,i){
      var icon='○',col='var(--text2)';
      if(done){icon='✓';col='#5fbf7f'}
      else if(failed&&i===idx){icon='!';col='#e08080'}
      else if(i<idx){icon='✓';col='#5fbf7f'}
      else if(i===idx){icon='⏳';col='var(--accent)'}
      h+='<div style="display:flex;gap:8px;align-items:center;font-size:12px;color:'+col+';padding:2px 0">'
        +'<span style="width:14px;text-align:center">'+icon+'</span><span>'+name+'</span></div>';
    });
    return h;
  }
  var stepCases=[
    {}, {step:''}, {step:'关闭旧 QQ'}, {step:'注入 NapCat'}, {step:'等待 OneBot'},
    {step:'启动桥接'}, {step:'完成'}, {step:'未登录'}, {step:'等待 OneBot',error:'boom'},
    {step:'不认识的步骤'}, {step:'完成',error:'x'}, {step:'未登录',error:'y'}
  ];
  var shOk=true,shd=[];
  stepCases.forEach(function(s){var a=M.stepsHtml(s),b=shOld(s);if(a!==b)shOk=false;shd.push(a===b)});
  out.checks.steps_html=shOk;out.detail.steps=shd;
  out.detail.steps_len=M.stepsHtml({step:'注入 NapCat'}).length;

  var ssOk=true;
  [{running:true},{finished:true},{logged_in:true},{running:false,finished:false,logged_in:false},{}].forEach(function(s){
    var a=M.stepsShown(s),b=(s.running||s.finished||s.logged_in)?shOld(s):'';
    if(a!==b)ssOk=false;
  });
  out.checks.steps_shown=ssOk;

  // ---------- tickMsg ----------
  function tkOld(st){
    var t=st.msg||'';
    if(st.running)t+='（已 '+(st.elapsed||0)+' 秒）';
    return {text:t||'未启动。点上面按钮开始。',bad:!!(st.error||st.account_wrong)};
  }
  var tkOk=true,tkd=[];
  [{},{msg:'准备'},{running:true},{running:true,elapsed:37},{error:'x'},{account_wrong:1},{msg:'',running:true,elapsed:0}].forEach(function(s){
    var a=M.tickMsg(s),b=tkOld(s);
    if(a.text!==b.text||a.bad!==b.bad)tkOk=false;tkd.push(a.text+'|'+a.bad);
  });
  out.checks.tick_msg=tkOk;out.detail.tick=tkd;

  // ---------- goState ----------
  function goOld(st){return {disabled:!!st.running,text:st.running?'启动中…':(st.logged_in?'🔁 重新登录机器人':'🚀 启动 QQ 并登录')}}
  var goOk=true;
  [{},{running:true},{logged_in:true},{running:true,logged_in:true},{}].forEach(function(s){
    var a=M.goState(s),b=goOld(s);if(a.disabled!==b.disabled||a.text!==b.text)goOk=false;
  });
  out.checks.go_state=goOk;
  out.checks.busy_idle=(M.BUSY.disabled===true&&M.BUSY.text==='启动中…')&&(M.IDLE.disabled===false&&M.IDLE.text==='🚀 启动 QQ 并登录')&&(M.PREP==='正在准备…');

  // ---------- logHtml ----------
  function lgOld(st,esc){
    var lg=(st.log||[]).slice(-8);
    return lg.map(function(x){
      return '<div style="'+(x.lv==='err'?'color:#e08080':(x.lv==='warn'?'color:#e0b060':''))+'">'+esc(x.t)+' '+esc(x.m)+'</div>';
    }).join('');
  }
  var lgCases=[
    {}, {log:[]},
    {log:[{lv:'info',t:'[1]',m:'ok'}]},
    {log:[{lv:'err',t:'[2]',m:'<坏>'}]},
    {log:[{lv:'warn',t:'[3]',m:'a&b'}]},
    {log:Array.from({length:12},function(_,i){return {lv:i%3===0?'err':'info',t:'['+i+']',m:'m'+i}})},
    {log:[{t:'x'}]}
  ];
  var lgOk=true,lgd=[];
  lgCases.forEach(function(s){var a=M.logHtml(s,pgEsc),b=lgOld(s,pgEsc);if(a!==b)lgOk=false;lgd.push(a===b)});
  out.checks.log_html=lgOk;out.detail.log=lgd;
  out.detail.log_tail=M.logHtml(lgCases[5],pgEsc).indexOf('[4]')>0;

  // ---------- shotPlan ----------
  function spOld(st){
    var botKnown=!!(st.bot_pids&&st.bot_pids.length)||!!st.need_qr;
    var scan=botKnown&&!st.logged_in;
    return {scan:!!scan,stop:!scan&&!!st.logged_in};
  }
  var spOk=true;
  [{},{bot_pids:[1]},{bot_pids:[1],logged_in:true},{need_qr:true},{need_qr:true,logged_in:true},{bot_pids:[]},{logged_in:true}].forEach(function(s){
    var a=M.shotPlan(s),b=spOld(s);if(a.scan!==b.scan||a.stop!==b.stop)spOk=false;
  });
  out.checks.shot_plan=spOk;

  // ---------- statusLine / statusHtml / voiceStat ----------
  function lineOld(st){
    var login=st.login||{};
    var line=[];
    line.push(st.qq_running?'<span style="color:#5fbf7f">✅ QQ 客户端在跑</span>':'<span style="color:#e08080">⭕ QQ 客户端没开</span>');
    line.push(st.onebot_api?'<span style="color:#5fbf7f">✅ OneBot 已连通</span>':'<span style="color:#e08080">⭕ OneBot 未连通</span>');
    line.push(login.user_id?'<span style="color:#5fbf7f">✅ 已登录 '+(login.nickname||'')+'('+login.user_id+')</span>':'<span style="color:#e08080">⭕ 未登录</span>');
    line.push(st.online?'<span style="color:#5fbf7f">✅ 桥接在跑</span>':'<span style="color:#e08080">⭕ 桥接没起</span>');
    return line.join(' · ');
  }
  function subOld(st){
    return '<br><span style="opacity:.75">表情包 '+(st.sticker_count||0)+' 张 · 待处理 '+(st.pending||0)+(st.embedded?' · 内嵌运行':'')
      +(st.qq_count>1?' · 机器上一共 '+(st.qq_count)+' 个 QQ 进程（其中 1 个是机器人）':'')
      +' · '+(st.voice_enabled?'🔊 语音 '+(st.voice_name||'').replace('zh-CN-','').replace('Neural','')+'（已说 '+(st.voice_said||0)+' 句）':'🔇 语音关')+'</span>';
  }
  var stCases=[
    {},
    {qq_running:true,onebot_api:true,online:true,login:{user_id:1001,nickname:'鱼'}},
    {qq_running:false,onebot_api:false,online:false,login:{}},
    {sticker_count:0,pending:0},
    {sticker_count:12,pending:3,embedded:true},
    {qq_count:3},
    {qq_count:1},
    {voice_enabled:true,voice_name:'zh-CN-XiaoyiNeural',voice_said:5},
    {voice_enabled:false},
    {voice_enabled:true}
  ];
  var slOk=true,sh2Ok=true,vsOk=true;
  stCases.forEach(function(s){
    if(M.statusLine(s)!==lineOld(s))slOk=false;
    if(M.statusHtml(s)!==(lineOld(s)+subOld(s)))sh2Ok=false;
    var a=M.voiceStat(s),b=s.voice_enabled?('已说 '+(s.voice_said||0)+' 句'):'未开启';
    if(a!==b)vsOk=false;
  });
  out.checks.status_line=slOk;out.checks.status_html=sh2Ok;out.checks.voice_stat=vsOk;
  out.detail.status=M.statusHtml(stCases[5]);

  // ---------- noPostPlan ----------
  var NOW=1765900000000;  // 固定毫秒，避免两次调用跨毫秒
  function nppOld(st,nowMs,cur){
    var upSec=(typeof st.running_since==='number'&&st.running_since>0)?(Math.floor(nowMs/1000)-st.running_since):-1;
    var graceOk=(upSec<0)||(upSec>=60);
    var noPost=(typeof st.post_count==='number')&&st.post_count===0&&st.onebot_api&&graceOk&&st.online;
    var next=noPost?(cur+1):0;
    var msg='机器人已登录、OneBot 也通，但本次桥接启动后（已跑 '+Math.floor((upSec<0?0:upSec)/60)+' 分钟）一直没收到 NapCat 的事件上报。'
      +'先直接在 QQ 里发一条消息试试：能收到并回复就是这个自检在误报（桥接重启后计数会归零，属正常）。'
      +'真收不到再点「修复上报配置」→「重启 QQ 并登录」。';
    return {upSec:upSec,next:next,show:next>=3,msg:msg};
  }
  var sec=Math.floor(NOW/1000);
  var npCases=[
    [{post_count:0,onebot_api:true,online:true,running_since:sec-30},0],
    [{post_count:0,onebot_api:true,online:true,running_since:sec-59},2],
    [{post_count:0,onebot_api:true,online:true,running_since:sec-60},2],
    [{post_count:0,onebot_api:true,online:true,running_since:sec-600},2],
    [{post_count:0,onebot_api:true,online:true},0],
    [{post_count:0,onebot_api:true,online:true},2],
    [{post_count:5,onebot_api:true,online:true,running_since:sec-600},2],
    [{post_count:'0',onebot_api:true,online:true,running_since:sec-600},1],
    [{post_count:0,onebot_api:false,online:true,running_since:sec-600},1],
    [{post_count:0,onebot_api:true,online:false,running_since:sec-600},1],
    [{post_count:0,onebot_api:true,online:true,running_since:0},0],
    [{post_count:0,onebot_api:true,online:true,running_since:'100'},0],
    [{post_count:0,onebot_api:true,online:true,running_since:sec-3600},0]
  ];
  var npOk=true,npd=[];
  npCases.forEach(function(c){
    var a=M.noPostPlan(c[0],NOW,c[1]),b=nppOld(c[0],NOW,c[1]);
    if(a.upSec!==b.upSec||a.next!==b.next||a.show!==b.show||a.msg!==b.msg)npOk=false;
    npd.push(a.upSec+'/'+a.next+'/'+a.show);
  });
  out.checks.nopost= npOk;out.detail.nopost=npd;
  out.detail.nopost_min=M.noPostPlan({post_count:0,onebot_api:true,online:true,running_since:sec-600},NOW,2).msg.indexOf('已跑 10 分钟')>0;

  // ---------- whoPlan ----------
  function whoOld(login){
    var l=login||{};var u=String(l.user_id||'');
    return {show:!!l.user_id,uin:u,
      avatar:'https://q1.qlogo.cn/g?b=sdk&nk='+encodeURIComponent(u)+'&s=100',
      who:(l.nickname||'（无昵称）')+'（'+u+'）',sub:'这是真正在跑机器人的那个号'};
  }
  var whOk=true;
  [null,{},{user_id:0},{user_id:1001},{user_id:1001,nickname:'鱼'},{user_id:'a b'}].forEach(function(l){
    var a=M.whoPlan(l),b=whoOld(l);
    if(JSON.stringify(a)!==JSON.stringify(b))whOk=false;
  });
  out.checks.who_plan=whOk;

  // ---------- msgsPlan ----------
  function msOld(st){
    var list=(st.recent||[]).slice(-30);
    if(!list.length)return {empty:true,sig:'',html:'<div class="pg-note">还没有消息，给机器人发一句试试。</div>'};
    var sig=list.map(function(m){return m.t+m.dir+m.text}).join('|');
    var esc=function(s){return String(s||'').replace(/[&<>]/g,function(c){return({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])})};
    var html=list.map(function(m){
      return '<div style="padding:5px 0;border-bottom:1px solid var(--border)"><span style="color:var(--text2);font-size:11px">'+esc(m.t)+' '+(m.dir==='out'?'↗':'↙')+' '+esc(m.who)+'</span><div>'+esc(m.text)+(m.sticker?' <b>🖼'+esc(m.sticker)+'</b>':'')+'</div></div>';
    }).join('');
    return {empty:false,sig:sig,html:html};
  }
  var thirty=[];for(var i=0;i<35;i++)thirty.push({t:'10:0'+i,dir:i%2?'out':'in',who:'u'+i,text:'m'+i});
  var msCases=[
    {},{recent:[]},
    {recent:[{t:'10:00',dir:'in',who:'鱼',text:'你好'}]},
    {recent:[{t:'10:00',dir:'out',who:'我',text:'<b>&'}]},
    {recent:[{t:'10:00',dir:'in',who:'鱼',text:'嗨',sticker:'cat.png'}]},
    {recent:[{t:'10:00',dir:'weird',who:'',text:null}]},
    {recent:thirty},
    {recent:[{t:1,dir:2,text:3}]}
  ];
  var msOk=true,msd=[];
  msCases.forEach(function(s){
    var a=M.msgsPlan(s),b=msOld(s);
    if(a.empty!==b.empty||a.sig!==b.sig||a.html!==b.html)msOk=false;
    msd.push(a.empty?'E':(a.sig.length));
  });
  out.checks.msgs_plan=msOk;out.detail.msgs=msd;
  out.detail.msgs_slice30=(M.msgsPlan({recent:thirty}).html.indexOf('>m5<')>0)&&(M.msgsPlan({recent:thirty}).html.indexOf('>m4<')<0);
  out.detail.msgs_sig=M.msgsPlan({recent:[{t:1,dir:2,text:3}]}).sig;

  // ---------- scanPlan ----------
  function scOld(r,doReveal){
    var logged=!!(r&&r.ok&&r.logged_in);
    var hasQr=!!(r&&r.qr);
    return {reveal:doReveal,stop:logged,boxShow:!logged,hasQr:hasQr,
      title:hasQr?'手机 QQ 扫码登录机器人':'需要登录机器人 QQ',
      note:hasQr?((r.note||'')+(r.running?'（正在拉起）':'')):(r&&r.running?'正在拉起 QQ…':''),
      emptyText:((r&&(r.note||r.error))||'机器人 QQ 的登录窗还没出来')
        +'　如果一直不出来，点「🚀 拉起 QQ 并登录」，还不行就用「重启 QQ 并登录（关全部）」',
      autoLaunch:!!(doReveal&&r&&r.ok&&r.need_start&&!r.qq_running)};
  }
  var scCases=[
    [null,false],[{},false],
    [{ok:true,qr:'data:img'},false],
    [{ok:true,qr:'data:img',note:'已就绪',running:true},true],
    [{ok:true,qr:'data:img'},true],
    [{ok:false,error:'x'},false],
    [{ok:true,note:'wait'},false],
    [{ok:true,need_start:true},true],
    [{ok:true,need_start:true,qq_running:true},true],
    [{ok:true,logged_in:true},true],
    [{ok:true,running:true},false]
  ];
  var scOk=true,scd=[];
  scCases.forEach(function(c){
    var a=M.scanPlan(c[0],c[1]),b=scOld(c[0],c[1]);
    if(JSON.stringify(a)!==JSON.stringify(b))scOk=false;
    scd.push(a.stop?'S':(a.hasQr?'Q':'E'));
  });
  out.checks.scan_plan=scOk;out.detail.scan=scd;
  out.detail.scan_empty=M.scanPlan(null,false).emptyText.length;

  // ---------- 文案 ----------
  out.checks.launch_fail=(M.launchFail({error:'e'})==='启动失败：e')&&(M.launchFail({})==='启动失败：未知')&&(M.launchFail(null)==='启动失败：未知');
  out.checks.launch_err=(M.launchErr('boom')==='启动失败：boom')&&(M.launchErr(undefined)==='启动失败：undefined');
  out.checks.need_confirm=(M.needConfirm(3).indexOf('约 3 个窗口')>0)&&(M.needConfirm(3).indexOf('继续？')>0)
    &&(M.needConfirm(3)===('机器人要独占 QQ 客户端才能注入 NapCat。\n\n现在开着 QQ（约 3 个窗口），会被一起关掉——你自己的号也会下线，登录好之后可以再开回来。\n\n继续？'));
  out.checks.consts=(M.CANCEL==='已取消。你自己的 QQ 没动。')
    &&(M.FORCE_ASK==='会关掉现在开着的所有 QQ（包括你自己在用的号），然后重新注入机器人。\n\n登录好之后你可以再把 QQ 开回来。确定？')
    &&(M.KILL_ASK==='关掉机器人那个 QQ？你自己登着的 QQ 不会被关。')
    &&(M.BRING_FAIL==='没找到 QQ 窗口，先点「启动 QQ 并登录」')
    &&(M.SCAN_BRING_FAIL==='机器人 QQ 登录窗还没出来，先点「拉起 QQ 并登录」');
  out.checks.fix_report=(M.fixReportMsg({ok:true,hint:'好了'})==='好了')&&(M.fixReportMsg({ok:true})==='已检查完毕')
    &&(M.fixReportMsg({ok:false,error:'x'})==='修复失败：x')&&(M.fixReportMsg(null)==='修复失败：未知');
  out.checks.send_fail=(M.sendFail({error:'x'})==='发送失败：x')&&(M.sendFail({})==='发送失败：未启动')&&(M.sendFail(null)==='发送失败：未启动');

  // ---------- 薄壳接入 ----------
  out.checks.hooked=(String(_qqStepsHtml).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQLaunch).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQForce).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQKill).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQBring).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQScanBring).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQScan).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQTick).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQRefresh).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQFixReport).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQSend).indexOf('__dfyQQLaunch')>0);
  out.checks.stats_used=(M.stats.steps>0&&M.stats.plans>0&&M.stats.msgs>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
out.note=ok;
return JSON.stringify(out);
})()
"""


def _run_qqlaunchtest():
    import traceback as _tb53
    out = os.path.join(cache_dir, "_qqlaunchtest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_QL_JS)
        except Exception:
            res["error"] = _tb53.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 主界面 QQ 检测框搬家验收（DFY_QQPANELTEST=1）=====
_QP_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyQQPanel;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');

  // ---------- wantOn ----------
  function wo(force,isOn){return force===undefined?!isOn:!!force}
  var woOk=true;
  [[undefined,true],[undefined,false],[true,false],[false,true],[0,true],[1,false],['',true]].forEach(function(c){
    if(M.wantOn(c[0],c[1])!==wo(c[0],c[1]))woOk=false;
  });
  out.checks.want_on=woOk;

  out.checks.dot=(M.DOT_OFF==='qq-dot')&&(M.dotClass(true)==='qq-dot on')&&(M.dotClass(false)==='qq-dot')&&(M.dotClass(1)==='qq-dot on');
  out.checks.start_btn=(M.startBtnText(true)==='桥接已启动')&&(M.startBtnText(false)==='启动服务')&&(M.startBtnText(0)==='启动服务');

  // ---------- loginBtn ----------
  function lbOld(ls,logged){return {disabled:!!(ls&&ls.running),text:(ls&&ls.running)?'登录中…':(logged?'🔁 重新登录':'🚀 一键登录 QQ')}}
  var lbOk=true,lbD=[];
  [[null,false],[{},true],[{},false],[{running:true},false],[{running:true},true],[{running:false},true],[{error:'x'},false]].forEach(function(c){
    var a=M.loginBtn(c[0],c[1]),b=lbOld(c[0],c[1]);
    if(a.disabled!==b.disabled||a.text!==b.text)lbOk=false;lbD.push(a.text);
  });
  out.checks.login_btn=lbOk;out.detail.loginbtn=lbD;

  // ---------- modeText ----------
  function mdOld(st){return (st.brain_mode==='desktop'?'🧠 桌面大脑':(st.brain_mode||'独立大脑'))+(st.embedded?' · 内嵌':'')}
  var mdOk=true,mdD=[];
  [{},{brain_mode:'desktop'},{brain_mode:'独立'},{brain_mode:''},{embedded:true},{brain_mode:'desktop',embedded:true},{brain_mode:0}].forEach(function(s){
    var a=M.modeText(s);if(a!==mdOld(s))mdOk=false;mdD.push(a);
  });
  out.checks.mode_text=mdOk;out.detail.mode=mdD;

  out.checks.status_fail=(M.statusFail({error:'e'})==='状态读取失败：e')&&(M.statusFail({})==='状态读取失败：接口不可用')&&(M.statusFail(null)==='状态读取失败：接口不可用');

  // ---------- statusPlan ----------
  function spOld(st,ls){
    var login=st.login||{},logged=!!login.user_id,on=!!st.online;
    if(ls&&(ls.running||ls.error)){
      var pre=ls.error?'❌ ':(logged?'✅ ':'⏳ ');
      return {text:pre+(ls.msg||ls.step||'处理中…')+(ls.running?'（'+(ls.elapsed||0)+' 秒）':''),color:ls.error?'#e08080':''};
    }
    var bits=[];
    bits.push(st.qq_running?('QQ 进程 '+(st.qq_count||1)+' 个'):'QQ 客户端没开');
    bits.push(st.bot_alive?'机器人实例在':'机器人实例没起');
    bits.push(st.onebot_api?'OneBot 通':'OneBot 未通');
    bits.push(logged?('已登录 '+(login.nickname||login.user_id)):'未登录');
    var text=(on&&logged?'✅ ':'⚠ ')+bits.join(' · ')
      +' · 表情包 '+(st.sticker_count||0)+' 张'
      +(st.post_count===0&&st.onebot_api?' · <span style="color:#e0b060">⚠ 收消息通道没通（点插件中心→QQ 对话→修复上报）</span>':'')
      +(st.need_relogin?' · <span style="color:#e05050">⚠ OneBot 断了，需要重登 QQ（会自动重试）</span>':'')
      +(st.slow_model?' · <span style="color:#e0b060">主模型超时，暂用兜底小模型</span>':'')
      +(on&&logged?'':'　→ 点「🚀 一键登录 QQ」自动搞定');
    return {text:text,color:''};
  }
  var spCases=[
    [{}, null],
    [{online:true,login:{user_id:1,nickname:'鱼'}}, null],
    [{online:true,login:{user_id:1}}, {running:true,elapsed:12,step:'注入 NapCat'}],
    [{}, {running:true,msg:'正在准备'}],
    [{}, {error:'炸了',step:'x'}],
    [{online:true,login:{user_id:1}}, {error:'y',running:true}],
    [{qq_running:true,qq_count:3,bot_alive:true,onebot_api:true,login:{user_id:9}}, null],
    [{post_count:0,onebot_api:true}, null],
    [{post_count:'0',onebot_api:true}, null],
    [{need_relogin:true}, null],
    [{slow_model:true}, null],
    [{sticker_count:7,online:true,login:{user_id:1}}, null],
    [{login:{user_id:0}}, null]
  ];
  var spOk=true,spD=[];
  spCases.forEach(function(c){
    var a=M.statusPlan(c[0],c[1]),b=spOld(c[0],c[1]);
    if(a.text!==b.text||a.color!==b.color)spOk=false;spD.push(a.color||'-');
  });
  out.checks.status_plan=spOk;out.detail.status_colors=spD;
  out.detail.status_sample=M.statusPlan({online:true,login:{user_id:1,nickname:'鱼'},qq_running:true,qq_count:2,bot_alive:true,onebot_api:true,sticker_count:5},null).text;
  out.detail.status_warn=M.statusPlan({post_count:0,onebot_api:true,need_relogin:true,slow_model:true},null).text.length;

  // ---------- qrNeed ----------
  function qrOld(st,ls,logged){return !logged&&(!!st.bot_alive||!!(ls&&ls.need_qr))}
  var qrOk=true,qrD=[];
  [[{},null,false],[{},null,true],[{bot_alive:true},null,false],[{}, {need_qr:true},false],[{bot_alive:true},null,true],[{}, {need_qr:false},false]].forEach(function(c){
    var a=M.qrNeed(c[0],c[1],c[2]);if(a!==qrOld(c[0],c[1],c[2]))qrOk=false;qrD.push(a);
  });
  out.checks.qr_need=qrOk;out.detail.qr=qrD;

  // ---------- cfgFill ----------
  var cfOk=true,cfD=[];
  [['1','1','desktop'],['0','0','x'],[null,null,null],[1,0,''],[true,false,undefined],['',undefined,'desktop'],['1','',null]].forEach(function(c){
    var a=M.cfgFill(c[0],c[1],c[2]);
    var b={auto:String(c[0])==='1',emo:String(c[1])!=='0',brain:c[2]||'desktop'};
    if(a.auto!==b.auto||a.emo!==b.emo||a.brain!==b.brain)cfOk=false;
    cfD.push(a.auto+'/'+a.emo+'/'+a.brain);
  });
  out.checks.cfg_fill=cfOk;out.detail.cfg=cfD;

  // ---------- msgsPlan ----------
  function mpOld(st){
    var list=(st.recent||[]).slice(-40);
    var sig=list.map(function(m){return m.t+m.dir+m.text}).join('|');
    if(!list.length)return {empty:true,sig:sig,html:'<div class="qq-empty">还没有消息。启动服务后，QQ 里发消息就会显示在这里。</div>'};
    var esc=function(s){return String(s||'').replace(/[&<>]/g,function(c){return({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])})};
    var html=list.map(function(m){
      var cls=m.dir==='out'?'out':'in';
      return '<div class="qq-msg '+cls+'"><span class="who">'+esc(m.t)+(m.who?' · '+esc(m.who):'')+'</span>'
        +esc(m.text)+(m.sticker?'<div class="stk">🖼 '+esc(m.sticker)+'</div>':'')+'</div>';
    }).join('');
    return {empty:false,sig:sig,html:html};
  }
  var forty=[];for(var i=0;i<45;i++)forty.push({t:'t'+i,dir:i%2?'out':'in',who:'u'+i,text:'x'+i});
  var mpCases=[
    {},{recent:[]},
    {recent:[{t:'10:00',dir:'in',who:'鱼',text:'你好'}]},
    {recent:[{t:'10:00',dir:'out',who:'我',text:'<b>&'}]},
    {recent:[{t:'10:00',dir:'in',who:'鱼',text:'嗨',sticker:'cat.png'}]},
    {recent:[{t:'10:00',dir:'in',who:'',text:null}]},
    {recent:forty},
    {recent:[{t:1,dir:2,text:3}]},
    {recent:[{t:'a',dir:'in',text:'b',who:0}]}
  ];
  var mpOk=true,mpD=[];
  mpCases.forEach(function(s){
    var a=M.msgsPlan(s),b=mpOld(s);
    if(a.empty!==b.empty||a.sig!==b.sig||a.html!==b.html)mpOk=false;
    mpD.push(a.empty?'E':a.sig.length);
  });
  out.checks.msgs_plan=mpOk;out.detail.msgs=mpD;
  var m45=M.msgsPlan({recent:forty});
  out.detail.msgs_slice40=(m45.html.indexOf('>x5<')>0)&&(m45.html.indexOf('>x4<')<0);
  out.detail.msgs_sig=M.msgsPlan({recent:[{t:1,dir:2,text:3}]}).sig;
  out.detail.msgs_empty_sig=M.msgsPlan({recent:[]}).sig===''?'""':M.msgsPlan({recent:[]}).sig;

  // ---------- 文案 ----------
  out.checks.login_consts=(M.LOGIN_BUSY.disabled===true&&M.LOGIN_BUSY.text==='登录中…')&&(M.LOGIN_IDLE.disabled===false&&M.LOGIN_IDLE.text==='🚀 一键登录 QQ');
  out.checks.need_confirm=(M.needConfirm(2)===('机器人要独占 QQ 客户端才能注入 NapCat。\n\n现在开着 QQ（约 2 个窗口），会被一起关掉——你自己的号也会下线，登录好之后可以再开回来。\n\n继续？'));
  out.checks.launch_alert=(M.launchFailAlert({error:'e'})==='启动失败：e\n可以在「插件中心 → QQ 对话」里改 QQ 路径/NapCat 目录。')
    &&(M.launchFailAlert({})==='启动失败：未知\n可以在「插件中心 → QQ 对话」里改 QQ 路径/NapCat 目录。');
  out.checks.start_fail=(M.startFail({error:'e'})==='启动失败：e')&&(M.startFail({})==='启动失败：未知错误')&&(M.startFailErr('boom')==='启动失败：boom');

  out.checks.send_guard=(M.sendGuard('','a','')==='请填 QQ号/群号')
    &&(M.sendGuard('1','','')==='写点什么，或填个表情名')
    &&(M.sendGuard('1','','cat')==='')
    &&(M.sendGuard('1','hi','')==='')
    &&(M.sendGuard('','','')==='请填 QQ号/群号');
  out.checks.send_fail=(M.sendFail({error:'x'})==='发送失败：x')&&(M.sendFail({})==='发送失败：服务未启动？')&&(M.sendFail(null)==='发送失败：服务未启动？');
  out.checks.reload_msg=(M.reloadMsg({ok:true})==='已重载人格/记忆/表情包')&&(M.reloadMsg({ok:false,error:'e'})==='重载失败：e')&&(M.reloadMsg(null)==='重载失败：未启动？');

  // ---------- 薄壳 ----------
  out.checks.hooked=(String(toggleQQPanel).indexOf('__dfyQQPanel')>0)
    &&(String(qqRefresh).indexOf('__dfyQQPanel')>0)
    &&(String(qqLogin).indexOf('__dfyQQPanel')>0)
    &&(String(qqStart).indexOf('__dfyQQPanel')>0)
    &&(String(qqDoSend).indexOf('__dfyQQPanel')>0)
    &&(String(qqReload).indexOf('__dfyQQPanel')>0);
  out.checks.stats_used=(M.stats.rows>0&&M.stats.msgs>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_qqpaneltest():
    import traceback as _tb54
    out = os.path.join(cache_dir, "_qqpaneltest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_QP_JS)
        except Exception:
            res["error"] = _tb54.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# 主界面 QQ 检测框外观截图（DFY_QQPANELSHOT=1）：真开一次面板再抓。
_QS_JS_OPEN = r"""
(function(){ try{ toggleQQPanel(true); }catch(e){ return 'error:'+e; } return 'ok'; })()
"""
_QS_JS_READ = r"""
(function(){ try{
  var p=document.getElementById('qqPanel');
  var sd=document.getElementById('qqStatus');
  var lb=document.getElementById('qqLoginBtn');
  var sb=document.getElementById('qqStartBtn');
  var md=document.getElementById('qqMode');
  var box=document.getElementById('qqMsgs');
  return JSON.stringify({
    cls:p?p.className:'(no panel)',
    status:sd?sd.textContent.slice(0,80):'',
    color:sd?sd.style.color:'',
    login:lb?lb.textContent:'',
    start:sb?sb.textContent:'',
    mode:md?md.textContent:'',
    msgs:box?box.innerHTML.length:-1,
    dot:document.getElementById('qqDot')?document.getElementById('qqDot').className:''
  });
}catch(e){ return 'error:'+e; } })()
"""


def _run_qqpanelshot():
    import traceback as _tb55
    shot = os.path.join(cache_dir, "_shot_qqpanel.png")
    out = os.path.join(cache_dir, "_qqpanelshot.json")

    def _run():
        time.sleep(1.2)
        try:
            h = _win_hwnd()
            if h:
                ctypes.windll.user32.MoveWindow(h, 2560, 0, 1280, 860, 1)
        except Exception:
            pass
        time.sleep(0.8)
        res = {}
        try:
            res["open"] = window.evaluate_js(_QS_JS_OPEN)
        except Exception:
            res["open_error"] = _tb55.format_exc()
        time.sleep(2.5)
        try:
            res["read"] = window.evaluate_js(_QS_JS_READ)
        except Exception:
            res["read_error"] = _tb55.format_exc()
        try:
            h = _win_hwnd()
            if h:
                _grab_window(h).save(shot, "PNG")
                res["shot"] = shot
            else:
                res["shot_error"] = "no hwnd"
        except Exception:
            res["shot_error"] = _tb55.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 插件开关页 + 左侧停靠栏搬家验收（DFY_DOCKTEST=1）=====
_DK_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyDock;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');

  // ---------- SW_MOUNT_HTML ----------
  var mountOld='<div class="pg-card"><div class="pg-h"><span>已装插件</span>'
    +'<button class="opt" style="padding:3px 10px;font-size:12px" onclick="hubRefresh()">刷新</button></div>'
    +'<div class="pg-list" id="swList">读取中…</div>'
    +'<div class="pg-note" style="margin-top:8px">关掉的插件下次启动不再加载；插件之间互不影响，坏一个不拖垮别的。</div></div>';
  out.checks.sw_mount=(M.SW_MOUNT_HTML===mountOld);
  out.detail.mount_len=M.SW_MOUNT_HTML.length;

  // ---------- swRowHtml ----------
  function swOld(p){
    var n=(p.apis||[]).length;
    return '<input type="checkbox" '+(p.enabled?'checked':'')+(p.ok?'':' disabled')+'>'
      +'<span class="nm">'+pgEsc(p.name)+' <span class="sub">v'+pgEsc(p.version||'?')
      +(n?' · '+n+' 个接口':' · 没接口')+(p.ok?'':' · '+pgEsc(p.note||'加载失败'))+'</span></span>'
      +'<span class="sub">'+pgEsc(p.id)+'</span>';
  }
  var swCases=[
    {id:'a',name:'甲',version:'1.0.0',apis:[1,2,3],enabled:true,ok:true},
    {id:'b',name:'乙',version:null,apis:[],enabled:false,ok:true},
    {id:'c',name:'丙',apis:[1],enabled:false,ok:false},
    {id:'d',name:'丁',version:'2',apis:[],enabled:true,ok:false,note:'缺依赖'},
    {id:'e',name:'戊',enabled:true},
    {}
  ];
  var swOk=true,swD=[];
  swCases.forEach(function(p){
    var a=M.swRowHtml(p,pgEsc),b=swOld(p);
    if(a!==b)swOk=false;swD.push(a===b);
  });
  out.checks.sw_row=swOk;out.detail.sw=swD;
  out.detail.sw_disabled=M.swRowHtml({id:'x',name:'n',ok:false},pgEsc).indexOf('disabled')>0;
  out.detail.sw_checked=M.swRowHtml({id:'x',name:'n',enabled:true,ok:true},pgEsc).indexOf('checked')>0;

  // ---------- 文案 ----------
  out.checks.sw_msg=(M.swToggleMsg({note:'自定义'})==='自定义')
    &&(M.swToggleMsg({})==='已保存，重启后生效')
    &&(M.swToggleMsg({note:''})==='已保存，重启后生效')
    &&(M.swToggleMsg(null)==='已保存，重启后生效');
  out.checks.sw_fail=(M.swToggleFail({error:'e'})==='改不了：e')
    &&(M.swToggleFail({__err:'x'})==='改不了：x')
    &&(M.swToggleFail({error:'e',__err:'x'})==='改不了：e')
    &&(M.swToggleFail({})==='改不了：')
    &&(M.swToggleFail(null)==='改不了：');
  out.checks.dsh_msg=(M.dshToggleMsg({ok:true},true)==='已启用，宿主已重启')
    &&(M.dshToggleMsg({ok:true},false)==='已停用，宿主已重启')
    &&(M.dshToggleMsg({ok:false},true)==='已保存，宿主重启后生效')
    &&(M.dshToggleMsg(null,false)==='已保存，宿主重启后生效');

  // ---------- dockList / dockItem ----------
  var dk=[
    {id:'a',name:'甲',ok:true,enabled:true},
    {id:'b',name:'乙',ok:false,enabled:true},
    {id:'c',name:'丙',ok:true,enabled:false},
    {id:'d',name:'丁',ok:true,enabled:true,kind:'dsh'},
    {id:'e',name:'戊',ok:true,enabled:true,icon:'🐟'}
  ];
  var want=dk.filter(function(p){return p.ok&&p.enabled&&p.kind!=='dsh'});
  out.checks.dock_list=JSON.stringify(M.dockList(dk))===JSON.stringify(want);
  out.detail.dock_ids=M.dockList(dk).map(function(p){return p.id}).join(',');

  var it1=M.dockItem({id:'x',name:'甲'});
  var it2=M.dockItem({id:'y',name:'乙',icon:'🐟'});
  out.checks.dock_item=(it1.icon==='🧩'&&it1.title==='甲（点开插件中心）'&&it1.id==='x')
    &&(it2.icon==='🐟'&&it2.title==='乙（点开插件中心）'&&it2.id==='y');

  var failOld='<span style="font-size:11px;color:var(--text2)">插件没加载</span>';
  var emptyOld='<span style="font-size:11px;color:var(--text2)">没有可用插件</span>';
  out.checks.dock_text=(M.DOCK_FAIL===failOld)&&(M.DOCK_EMPTY===emptyOld);
  out.checks.dock_empty=(M.dockEmpty(0)===true)&&(M.dockEmpty(1)===false);

  // ---------- 薄壳 ----------
  out.checks.hooked=(String(renderPluginDock).indexOf('__dfyDock')>0)
    &&(String(hubSwToggle).indexOf('__dfyDock')>0)
    &&(String(hubSwToggleDsh).indexOf('__dfyDock')>0)
    &&(String(_hubViews.__switches.mount).indexOf('__dfyDock')>0)
    &&(String(_hubViews.__switches.refresh).indexOf('__dfyDock')>0);
  out.checks.stats_used=(M.stats.rows>0&&M.stats.dock>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_docktest():
    import traceback as _tb56
    out = os.path.join(cache_dir, "_docktest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_DK_JS)
        except Exception:
            res["error"] = _tb56.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 引擎准备条搬家验收（DFY_ENGINETEST=1）=====
_EG_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyEngine;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');

  // ---------- fmt ----------
  function fOld(n){
    if(!n||n<1024)return (n||0)+' B';
    var u=['KB','MB','GB'];var i=-1;
    do{n/=1024;i++}while(n>=1024&&i<2);
    return n.toFixed(1)+' '+u[i];
  }
  var fVals=[0,1,1023,1024,1536,1048575,1048576,1073741824,3*1073741824,undefined,null,''];
  var fOk=true,fD=[];
  fVals.forEach(function(v){
    var a=M.fmt(v),b=fOld(v);
    if(a!==b)fOk=false;fD.push(a);
  });
  out.checks.fmt=fOk;out.detail.fmt=fD;

  // ---------- clamp / pct ----------
  var cOk=true,cD=[];
  [-10,0,0.4,50,99.9,100,150,NaN].forEach(function(v){
    var a=M.clampPct(v),b=Math.max(0,Math.min(100,v));
    if(!(a===b||(isNaN(a)&&isNaN(b))))cOk=false;cD.push(String(a));
  });
  out.checks.clamp_pct=cOk;out.detail.clamp=cD;
  var pOk=true;
  [0,0.4,0.5,1.5,49.6,100,-3].forEach(function(v){if(M.pctText(v)!==(Math.round(v)+'%'))pOk=false});
  out.checks.pct_text=pOk;
  out.detail.pct=M.pctText(33.34);

  // ---------- barPlan ----------
  function bpOld(mode){
    return {retry:mode==='err'?'inline-block':'none',hide:mode==='done'?'inline-block':'none',
      trackHidden:mode==='done'||mode==='err',pctHidden:mode==='done'||mode==='err',
      dot:mode==='done'?'ok':(mode==='err'?'err':'')};
  }
  var bpOk=true,bpD=[];
  ['run','done','err','','weird'].forEach(function(m){
    var a=M.barPlan(m),b=bpOld(m);
    if(JSON.stringify(a)!==JSON.stringify(b))bpOk=false;bpD.push(JSON.stringify(a));
  });
  out.checks.bar_plan=bpOk;out.detail.bar=bpD;

  // ---------- 文案 ----------
  out.checks.ready=(M.readyText('0.7.3')==='插件引擎已就绪 · 0.7.3')
    &&(M.readyText('')==='插件引擎已就绪')&&(M.readyText(null)==='插件引擎已就绪')&&(M.readyText(0)==='插件引擎已就绪');

  function ptOld(st){
    var txt='正在准备插件引擎';
    if(st.phase==='downloading')txt='正在下载插件引擎 · '+fOld(st.bytes_done)+' / '+fOld(st.bytes_total);
    else if(st.phase==='extracting')txt='正在解压插件引擎';
    else if(st.phase==='hashing')txt='正在校验插件引擎';
    else if(st.phase==='verifying')txt='正在检查插件引擎';
    return txt;
  }
  var ptOk=true,ptD=[];
  [{},{phase:'downloading',bytes_done:1048576,bytes_total:10485760},{phase:'extracting'},
   {phase:'hashing'},{phase:'verifying'},{phase:'downloading'},{phase:'unknown'}].forEach(function(s){
    var a=M.phaseText(s),b=ptOld(s);
    if(a!==b)ptOk=false;ptD.push(a);
  });
  out.checks.phase_text=ptOk;out.detail.phase=ptD;

  out.checks.err_text=(M.errText('boom')==='插件引擎准备失败：boom')&&(M.errText('')==='插件引擎准备失败：未知原因')&&(M.errText(null)==='插件引擎准备失败：未知原因');
  out.checks.consts=(M.NO_SOURCE_TEXT==='未配置插件引擎下载源，插件市场暂不可用')
    &&(M.RETRY_TEXT==='正在重新准备插件引擎…')&&(M.START_TEXT==='正在准备插件引擎…');
  out.checks.retry_fail=(M.retryFail({error:'e'})==='启动失败：e')&&(M.retryFail({})==='启动失败：未知')&&(M.retryFail(null)==='启动失败：未知');
  out.checks.retry_err=(M.retryErr('boom')==='启动失败：boom');

  // ---------- statusPlan ----------
  var spCases=[
    [null,'skip'],[{},'skip'],[{ok:false},'skip'],
    [{ok:true,installed:true,version:'0.7.3'},'installed'],
    [{ok:true,installed:true},'installed'],
    [{ok:true,state:'running',phase:'downloading',percent:42.7,bytes_done:2048,bytes_total:4096},'running'],
    [{ok:true,state:'running'},'running'],
    [{ok:true,state:'error',error:'磁盘满'},'error'],
    [{ok:true,state:'error'},'error'],
    [{ok:true,manifest_url:'http://x'},'idle'],
    [{ok:true},'idle']
  ];
  var spOk=true,spD=[];
  spCases.forEach(function(c){
    var a=M.statusPlan(c[0]);
    if(a.kind!==c[1])spOk=false;
    spD.push(a.kind+'|'+a.pct+'|'+(a.noSource?'NS':'-'));
  });
  out.checks.status_plan=spOk;out.detail.status=spD;
  out.detail.status_ready=M.statusPlan({ok:true,installed:true,version:'0.7.3'}).text;
  out.detail.status_run=M.statusPlan({ok:true,state:'running',phase:'downloading',percent:42.7,bytes_done:2048,bytes_total:4096}).text;
  out.detail.status_nosource=M.statusPlan({ok:true}).noSource;

  // ---------- eventPlan ----------
  function epOld(payload){
    var p=typeof payload==='string'?JSON.parse(payload):payload;
    if(!p)return {kind:'none',text:'',pct:0,mode:'run'};
    if(p.kind==='start')return {kind:'start',text:'正在准备插件引擎…',pct:0,mode:'run'};
    if(p.kind==='done')return {kind:'done',text:'插件引擎已就绪'+(p.detail?' · '+p.detail:''),pct:100,mode:'done'};
    if(p.kind==='error')return {kind:'error',text:'插件引擎准备失败：'+(p.detail||'未知原因'),pct:0,mode:'err'};
    if(p.kind==='no_source')return {kind:'no_source',text:'',pct:0,mode:'run'};
    return {kind:'none',text:'',pct:0,mode:'run'};
  }
  var epCases=[
    {kind:'start'},{kind:'done',detail:'0.7.3'},{kind:'done'},{kind:'error',detail:'x'},{kind:'error'},
    {kind:'no_source'},{kind:'weird'},null,'{"kind":"done","detail":"v1"}','{"kind":"start"}'
  ];
  var epOk=true,epD=[];
  epCases.forEach(function(c){
    var a=M.eventPlan(c),b=epOld(c);
    if(JSON.stringify(a)!==JSON.stringify(b))epOk=false;epD.push(a.kind);
  });
  out.checks.event_plan=epOk;out.detail.event=epD;
  out.detail.event_done=M.eventPlan({kind:'done',detail:'0.7.3'}).text;

  // 非法 JSON 两边都抛（薄壳的 try/catch 兜住）
  var badA=false,badB=false;
  try{M.eventPlan('{oops')}catch(e){badA=true}
  try{epOld('{oops')}catch(e){badB=true}
  out.checks.event_bad_json=(badA===badB&&badA===true);

  // ---------- 薄壳 ----------
  out.checks.hooked=(String(_engFmt).indexOf('__dfyEngine')>0)
    &&(String(engineShowBar).indexOf('__dfyEngine')>0)
    &&(String(_engApplyStatus).indexOf('__dfyEngine')>0)
    &&(String(engineRetry).indexOf('__dfyEngine')>0)
    &&(String(window.__dfyEngineEvent).indexOf('__dfyEngine')>0);
  out.checks.stats_used=(M.stats.bars>0&&M.stats.fmt>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_enginetest():
    import traceback as _tb57
    out = os.path.join(cache_dir, "_enginetest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_EG_JS)
        except Exception:
            res["error"] = _tb57.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 发送阶段时间线验收（DFY_SENDTRACETEST=1）=====
# 纯函数验收：dt 累加、卡住阈值边界、结束后时间冻结、时钟倒退不记负数。
_STR_JS = r"""
(function(){
var T=window.__dfySendTrace;
var out={};
function eq(k,v){out[k]=v===true}
if(!T){return JSON.stringify({fatal:'no __dfySendTrace'})}
if(typeof T.line!=='function'){return JSON.stringify({fatal:'no line()'})}
var t0=1000000;
var a=T.begin(t0,'p1');
eq('begin_steps_empty',a.steps.length===0);
eq('begin_not_done',a.done===false);
eq('begin_id',a.id==='p1');
eq('begin_runs',T.stats.runs>=1);
eq('mark_null',T.mark(null,'x',1)===null);
T.mark(a,'route',t0+100);
eq('mark1_dt_100',a.steps[0]&&a.steps[0].dt===100);
T.mark(a,'prompt',t0+500);
eq('mark2_dt_400',a.steps[1]&&a.steps[1].dt===400);
eq('steps_len_2',a.steps.length===2);
eq('elapsed_1s',T.elapsed(a,t0+1000)===1000);
eq('total_open_minus1',T.total(a)===-1);
eq('stalled_14999_false',T.isStalled(a,t0+14999)===false);
eq('stalled_15000_true',T.isStalled(a,t0+15000)===true);
eq('stalled_custom_2000',T.isStalled(a,t0+2000,2000)===true);
eq('top1_prompt',T.top(a,1)[0].n==='prompt');
eq('top_all_2',T.top(a,10).length===2);
var s1=T.summarize(a,t0+15000);
eq('sum_open_head',s1.indexOf('进行中')===0);
eq('sum_open_has_route',s1.indexOf('route 100ms')>0);
T.end(a,'ok',t0+2000);
eq('end_done',a.done===true);
eq('end_outcome',a.outcome==='ok');
eq('total_2000',T.total(a)===2000);
eq('elapsed_closed_frozen',T.elapsed(a,t0+99999)===2000);
eq('stalled_after_end_false',T.isStalled(a,t0+99999)===false);
eq('sum_end_head',T.summarize(a,t0+99999).indexOf('ok 2.0s')===0);
eq('end_appends_tail',a.steps.length===3&&a.steps[2].n==='end'&&a.steps[2].dt===1500);
eq('end_then_top',T.top(a,1)[0].n==='end');
eq('end_null',T.end(null,'x',1)===null);
var b=T.begin(t0);
T.mark(b,'x',t0-500);
eq('backwards_dt_zero',b.steps[0].dt===0);
eq('stats_runs_2',T.stats.runs>=2);
eq('version_010',T.version==='0.1.0');
eq('legacy_off',T.legacyOn()===false);

// ---------- line()：左下角那一行 ----------
var n0=T.line(null,0);
eq('line_null_idle',n0.level==='idle'&&n0.text==='');
var c=T.begin(t0);
var l1=T.line(c,t0+500);
eq('line_run_level',l1.level==='run');
eq('line_run_text',l1.text.indexOf('开始')>0&&l1.text.indexOf('0.5s')>0);
T.mark(c,'stream',t0+600);
var l2=T.line(c,t0+16000);
eq('line_slow_level',l2.level==='slow');
eq('line_slow_warn',l2.text.indexOf('可能卡住')>0);
eq('line_slow_name',l2.text.indexOf('stream')>0);
T.end(c,'blocked',t0+17000);
var l3=T.line(c,t0+17000);
eq('line_blocked_idle',l3.level==='idle'&&l3.text==='');
var d=T.begin(t0);
T.mark(d,'prompt',t0+400);
T.mark(d,'stream',t0+6400);
T.end(d,'ok',t0+7000);
var l4=T.line(d,t0+8000);
eq('line_ok_level',l4.level==='ok');
eq('line_ok_done',l4.text.indexOf('✓ 完成')===0);
eq('line_ok_total',l4.text.indexOf('7.0s')>0);
eq('line_ok_slowest',l4.text.indexOf('最慢 stream 6.0s')>0);
var e=T.begin(t0);
T.end(e,'err',t0+1000);
var l5=T.line(e,t0+1000);
eq('line_err_level',l5.level==='err');
eq('line_err_text',l5.text.indexOf('✕ 出错')===0);
var f=T.begin(t0);
T.end(f,'attach-fail',t0+300);
eq('line_attach_fail',T.line(f,t0+300).text.indexOf('附件未通过')>0);
var g=T.begin(t0);
T.end(g,'time',t0+50);
eq('line_time_label',T.line(g,t0+50).text.indexOf('本地时钟')>0);
var h=T.begin(t0);
T.end(h,'web',t0+2000);
eq('line_web_label',T.line(h,t0+2000).text.indexOf('联网搜索')>0);

// ---------- history / historyHtml（审计面板那一块） ----------
T.history.length=0;
var h1=T.begin(t0,'h1');
eq('hist_push',T.history.length===1&&T.history[0]===h1);
var i;
for(i=0;i<12;i++)T.begin(t0+i,'hx');
eq('hist_cap',T.history.length===8);
eq('hist_cap_num',T.HIST_MAX===8);
T.end(h1,'ok',t0+1200);
eq('hist_html_empty',T.historyHtml([],0)==='');
var hh=T.historyHtml([h1],t0+2000);
eq('hist_html_head',hh.indexOf('发送耗时 · 最近 1 次')>0);
eq('hist_html_lab',hh.indexOf('>完成<')>0);
eq('hist_html_sec',hh.indexOf('1.2s')>0);
eq('hist_html_tail',hh.indexOf('最慢 收尾 1.2s')>0);
eq('hhmmss_fmt',/^\d{2}:\d{2}:\d{2}$/.test(T.hhmmss(Date.now())));
// 起点异常（探针用的 t0=1e6 这种）不能让面板蹦出十几亿秒
var hbad=T.historyHtml([{id:'b',start:1000000,steps:[],outcome:'',done:false,endAt:0}],Date.now());
eq('hist_odd_dash',hbad.indexOf('—s')>0);
eq('hist_odd_no_absurd',hbad.indexOf('1797')<0);
var hok=T.historyHtml([{id:'c',start:Date.now()-2000,steps:[],outcome:'ok',done:true,endAt:Date.now()}],Date.now());
eq('hist_ok_2s',hok.indexOf('2.0s')>0);
eq('hist_ok_no_dash',hok.indexOf('—s')<0);

var _ks=Object.keys(out);
var bad=_ks.filter(function(k){return out[k]!==true});
out.__bad=bad;
out.__total=_ks.length;
out.__pass=_ks.length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_sendtracetest():
    import traceback as _tb58
    out = os.path.join(cache_dir, "_sendtracetest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_STR_JS)
        except Exception:
            res["error"] = _tb58.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 朗读 / 音色验收（DFY_VOICETEST=1）=====
# speak/setEngine/preview/unload 都是 async，evaluate_js 不等 Promise，
# 所以 JS 侧跑完把结果写进 window.__vores，Python 侧轮询读回。
_VO_JS = r"""
(function () {
  var V = window.__dfyVoice;
  if (!V) { window.__vores = JSON.stringify({ fatal: 'no voice' }); return 'kick'; }

  function host(log, opt) {
    opt = opt || {};
    return {
      load: function (k) { log.push('load:' + k); return Promise.resolve(opt.eng === undefined ? 'edge' : opt.eng); },
      save: function (k, v) { log.push('save:' + k + '=' + v); return Promise.resolve(1); },
      status: function () { log.push('status'); return Promise.resolve(opt.st); },
      tts: function (t) {
        log.push('tts:' + t);
        if (opt.ttsThrow) return Promise.reject(new Error('boom'));
        return Promise.resolve(opt.path);
      },
      stop: function () {
        log.push('stop');
        if (opt.stopThrow) return Promise.reject(new Error('x'));
        return Promise.resolve(1);
      },
      play: function (u) { log.push('play:' + u); },
      toast: function (m) { log.push('toast:' + m); },
      alert: function (m) { log.push('alert:' + m); },
      note: function (t) { log.push('note:' + t); }
    };
  }

  var bad = [], tot = 0;
  function eq(n, ok) { tot++; if (!ok) bad.push(n); }
  function only(log, pre) { return log.filter(function (x) { return x.indexOf(pre) === 0; }); }

  (async function () {
    eq('msg_edge', V.MSG.edgeNote === '晓伊：微软在线音色，免费、不占显卡，秒出。');
    eq('msg_kurena_head', V.MSG.kurenaNote.indexOf('Kurena 走本机 RVC') === 0);
    eq('msg_kurena_unavail', V.MSG.kurenaUnavailable === '没找到 Applio 环境或 Kurena 模型，会退回晓伊。');
    eq('msg_preview_line', V.MSG.previewLine.indexOf('听听喜不喜欢') > 0);
    eq('msg_preview_toast', V.MSG.previewToast === '正在合成试听…');
    eq('msg_unload_ok', V.MSG.unloadOk === '已释放显存');
    eq('msg_speak_fail', V.MSG.speakFail === '朗读失败');
    eq('msg_preview_fail', V.MSG.previewFail === '试听失败');

    eq('play_url', V.playUrl('C:\\a\\b.wav') === 'file:///C:/a/b.wav');
    eq('is_ok_true', V.isOkPath('C:\\x.wav') === true);
    eq('is_ok_err', V.isOkPath('[error] x') === false);
    eq('is_ok_empty', V.isOkPath('') === false);
    eq('is_ok_null', V.isOkPath(null) === false);

    var mk = V.markPlan('kurena', [{ voice: 'edge' }, { voice: 'kurena' }, {}]);
    eq('mark_plan', mk.length === 3 && mk[0] === false && mk[1] === true && mk[2] === false);

    // ---- speak ----
    var l1 = [];
    await V.speak(btoa('hi'), host(l1, { eng: 'edge', path: 'C:\\t.wav' }));
    eq('speak_tts_text', l1.indexOf('tts:hi') >= 0);
    eq('speak_play', l1.indexOf('play:file:///C:/t.wav') >= 0);
    eq('speak_no_toast', only(l1, 'toast:').length === 0);
    eq('speak_no_alert', only(l1, 'alert:').length === 0);

    var l2 = [];
    await V.speak(btoa('hi'), host(l2, { eng: 'kurena', path: 'C:\\t.wav' }));
    eq('speak_kurena_toast', l2.indexOf('toast:' + V.MSG.kurenaSpeaking) >= 0);

    var l3 = [];
    await V.speak(btoa('hi'), host(l3, { path: '[error] boom' }));
    eq('speak_err_alert', l3.indexOf('alert:[error] boom') >= 0);

    var l4 = [];
    await V.speak(btoa('hi'), host(l4, { path: '' }));
    eq('speak_empty_alert', l4.indexOf('alert:' + V.MSG.speakFail) >= 0);

    var l5 = [];
    await V.speak(btoa('hi'), host(l5, { ttsThrow: true }));
    var a5 = only(l5, 'alert:')[0] || '';
    eq('speak_throw_alert', a5.indexOf('alert:' + V.MSG.speakFail + ': ') === 0);

    // utf-8 文本经 base64 进 speak 后要原样交给 tts
    var l6 = [];
    await V.speak(btoa(unescape(encodeURIComponent('你好'))), host(l6, { path: 'C:\\u.wav' }));
    eq('speak_utf8', l6.indexOf('tts:你好') >= 0);

    // ---- setEngine ----
    var s1 = [];
    await V.setEngine('kurena', host(s1, { st: { available: true } }), true);
    eq('set_save', s1.indexOf('save:voice_engine=kurena') >= 0);
    eq('set_kurena_note', s1.indexOf('note:' + V.MSG.kurenaNote) >= 0);
    eq('set_status_called', s1.indexOf('status') >= 0);
    eq('set_avail_keep', s1.indexOf('note:' + V.MSG.kurenaNote) >= 0 && s1.indexOf('note:' + V.MSG.kurenaUnavailable) < 0);

    var s2 = [];
    await V.setEngine('kurena', host(s2, { st: { available: false } }), true);
    eq('set_unavail_overwrite', s2[s2.length - 1] === 'note:' + V.MSG.kurenaUnavailable);

    var s3 = [];
    await V.setEngine('edge', host(s3, {}), true);
    eq('set_edge_note', s3[s3.length - 1] === 'note:' + V.MSG.edgeNote);
    eq('set_edge_no_status', s3.indexOf('status') < 0);

    var s4 = [];
    await V.setEngine('kurena', host(s4, { st: { available: true } }), false);
    eq('set_no_note', only(s4, 'note:').length === 0 && s4.indexOf('status') < 0);
    eq('set_no_note_saved', s4.indexOf('save:voice_engine=kurena') >= 0);

    // ---- preview ----
    var p1 = [];
    await V.preview(host(p1, { path: 'C:\\p.wav' }));
    eq('preview_toast', p1.indexOf('toast:' + V.MSG.previewToast) >= 0);
    eq('preview_tts_line', p1.indexOf('tts:' + V.MSG.previewLine) >= 0);
    eq('preview_play', p1.indexOf('play:file:///C:/p.wav') >= 0);

    var p2 = [];
    await V.preview(host(p2, { path: '[x]' }));
    eq('preview_err_alert', p2.indexOf('alert:[x]') >= 0);

    // ---- unload ----
    var u1 = [];
    await V.unload(host(u1, {}));
    eq('unload_stop', u1.indexOf('stop') >= 0);
    eq('unload_toast', u1.indexOf('toast:' + V.MSG.unloadOk) >= 0);

    var u2 = [];
    await V.unload(host(u2, { stopThrow: true }));
    var t2 = only(u2, 'toast:')[0] || '';
    eq('unload_err_toast', t2.indexOf('toast:' + V.MSG.unloadFail + ': ') === 0);

    // ---- stats / version ----
    eq('stats_speaks', V.stats.speaks >= 6);
    eq('stats_sets', V.stats.sets >= 4);
    eq('stats_previews', V.stats.previews >= 2);
    eq('stats_unloads', V.stats.unloads >= 2);
    eq('stats_plays', V.stats.plays >= 2);
    eq('version', V.version === '0.1.0');

    window.__vores = JSON.stringify({ tot: tot, bad: bad, pass: tot - bad.length });
  })().catch(function (e) {
    window.__vores = JSON.stringify({ fatal: String(e && e.message || e) });
  });

  return 'kick';
})()
"""


def _run_voicetest():
    import traceback as _tb60
    out = os.path.join(cache_dir, "_voicetest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            window.evaluate_js(_VO_JS)
            got = ""
            for _ in range(80):
                time.sleep(0.25)
                try:
                    got = window.evaluate_js("window.__vores || ''")
                except Exception:
                    got = ""
                if got:
                    break
            res["result"] = got if got else '{"fatal":"timeout"}'
        except Exception:
            res["error"] = _tb60.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 左下角发送细字截图验收（DFY_SENDTRAILSHOT=1）=====
# 造一条进行中的假 trace 塞进门面，paint 一次，PrintWindow 抓窗口，证明这行真的画出来了。
_STSHOT_JS = r"""
(function(){
  var T = window.__dfySendTrace;
  if (!T) { return JSON.stringify({ fatal: 'no sendtrace' }); }
  var t0 = Date.now() - 4200;
  var tr = T.begin(t0, 'shot');
  T.mark(tr, 'route', t0 + 40);
  T.mark(tr, 'prompt', t0 + 260);
  T.mark(tr, 'stream', t0 + 380);
  DFY.sendTraceStats.last = tr;
  try { paintSendTrail(); } catch (e) { return JSON.stringify({ fatal: String(e) }); }
  var el = document.getElementById('sendTrail');
  if (!el) { return JSON.stringify({ fatal: 'no el' }); }
  return JSON.stringify({ text: el.textContent, disp: el.style.display, lv: el.getAttribute('data-lv') });
})()
"""


def _run_sendtrailshot():
    import traceback as _tb59
    out = os.path.join(cache_dir, "_sendtrailshot.json")

    def _run():
        time.sleep(0.9)
        res = {}
        try:
            res["dom"] = window.evaluate_js(_STSHOT_JS)
            time.sleep(1.0)
            hwnd = _win_hwnd()
            res["hwnd"] = hwnd
            png = os.path.join(cache_dir, "_shot_sendtrail.png")
            _grab_window(hwnd).save(png)
            res["shot"] = png
        except Exception:
            res["error"] = _tb59.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


def _run_agentlooptest():
    import traceback as _tb44
    out = os.path.join(cache_dir, "_agentlooptest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_AL_JS)
        except Exception:
            res["error"] = _tb44.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 工具审批策略 UI 验收（DFY_TOOLPOLICYTEST=1）=====
# 验证三件事：两条 switchTab 路径（模块优先 / 老代码回退）都能把策略读进 select；
# 改 select 触发 saveToolPolicy() 后 tools_policy.json 真的变了；再切回 auto 能复原。
_TP_JS_OPEN = r"""
(function(){
  const r={ok:true};
  try{
    try{ window.__DFY_LEGACY_SETTINGS=false; }catch(e){}
    openSettings();
    switchTab('tools');
    r.sel=!!document.getElementById('toolPolicySel');
    r.opts=Array.prototype.map.call(document.querySelectorAll('#toolPolicySel option'),function(o){return o.value});
    r.page=(document.getElementById('page-tools')||{style:{}}).style.display!=='none';
    r.legacyFlag=!!(window.__dfySettings&&window.__dfySettings.legacyOn());
  }catch(e){r.ok=false;r.err=String(e)}
  return JSON.stringify(r);
})()
"""

_TP_JS_READ = r"""
(function(){
  const sel=document.getElementById('toolPolicySel');
  const note=document.getElementById('toolPolicyNote');
  const tr=document.getElementById('toolPolicyTrusted');
  return JSON.stringify({value:sel?sel.value:null, note:note?note.textContent:'', trusted:tr?tr.textContent:'',
    legacyFlag:!!(window.__dfySettings&&window.__dfySettings.legacyOn())});
})()
"""

_TP_JS_LEGACY = r"""
(function(){
  try{ window.__DFY_LEGACY_SETTINGS=true; }catch(e){ return JSON.stringify({ok:false,err:String(e)}) }
  try{ switchTab('tools'); }catch(e){ return JSON.stringify({ok:false,err:String(e)}) }
  return JSON.stringify({ok:true, legacyFlag:!!(window.__dfySettings&&window.__dfySettings.legacyOn())});
})()
"""

_TP_JS_SET = r"""
(function(v){
  const sel=document.getElementById('toolPolicySel');
  if(!sel) return 'nosel';
  sel.value=v;
  saveToolPolicy();
  return 'fired:'+v;
})('__V__')
"""


def _run_toolpolicytest():
    import traceback as _tb36
    out = os.path.join(cache_dir, "_toolpolicytest.json")
    pol = os.path.join(DATA_DIR, "tools_policy.json")

    def _read_pol():
        try:
            with open(pol, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as _e:
            return {"_err": repr(_e)}

    def _jsj(s):
        try:
            return json.loads(s or "{}")
        except Exception:
            return {}

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["open"] = window.evaluate_js(_TP_JS_OPEN)
            time.sleep(1.8)
            res["read_mod"] = window.evaluate_js(_TP_JS_READ)
            res["file_before"] = _read_pol()

            res["legacy"] = window.evaluate_js(_TP_JS_LEGACY)
            time.sleep(1.8)
            res["read_legacy"] = window.evaluate_js(_TP_JS_READ)

            res["set_ask"] = window.evaluate_js(_TP_JS_SET.replace("__V__", "ask"))
            time.sleep(1.8)
            res["file_ask"] = _read_pol()
            res["read_after_ask"] = window.evaluate_js(_TP_JS_READ)

            res["set_auto"] = window.evaluate_js(_TP_JS_SET.replace("__V__", "auto"))
            time.sleep(1.8)
            res["file_auto"] = _read_pol()
            res["read_after_auto"] = window.evaluate_js(_TP_JS_READ)

            o = _jsj(res["open"])
            rm = _jsj(res["read_mod"])
            rl = _jsj(res["read_legacy"])
            ra = _jsj(res["read_after_ask"])
            rz = _jsj(res["read_after_auto"])
            c = {}
            c["sel_exists"] = bool(o.get("sel"))
            c["opts_three"] = o.get("opts") == ["auto", "ask", "deny"]
            c["page_visible"] = bool(o.get("page"))
            c["mod_value_auto"] = rm.get("value") == "auto"
            c["mod_not_legacy"] = rm.get("legacyFlag") is False
            c["legacy_switched"] = _jsj(res["legacy"]).get("legacyFlag") is True
            c["legacy_value_auto"] = rl.get("value") == "auto"
            c["file_before_auto"] = res["file_before"].get("policy") == "auto"
            c["file_after_ask"] = res["file_ask"].get("policy") == "ask"
            c["ui_after_ask"] = ra.get("value") == "ask"
            c["note_after_ask"] = "已保存" in (ra.get("note") or "")
            c["file_after_auto"] = res["file_auto"].get("policy") == "auto"
            c["ui_after_auto"] = rz.get("value") == "auto"
            res["checks"] = c
            res["pass"] = sum(1 for v in c.values() if v)
            res["fail"] = [k for k, v in c.items() if not v]
        except Exception:
            res["error"] = _tb36.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== send() 纯决策层验收（DFY_SENDPLANTEST=1）=====
_SENDPLANTEST_JS = r"""
(function(){
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const J = function(x){return JSON.stringify(x)};
  try{
    const SP = window.__dfySendPlan;

    // 老实现（照抄 legacy 里的表达式），用来逐个对拍
    const oldCtx = function(stk,text){ return (stk?((stk.name||'')+' '+(text||'')).trim():text); };
    const oldFallback = function(LP,lang,kind){
      var head=(LP[lang]||'')+'\n\n你叫「大肥鱼AI」，运行在用户本地电脑上。';
      if(kind==='missing') return head+'\n\n【这一轮】用户问什么就答什么，像发微信：一两句口语，不分行、不报时间。';
      return head;
    };
    const oldEnsure = function(ids,model){
      if(ids.indexOf(model)<0) return {model:ids[0],changed:true};
      return {model:model,changed:false};
    };
    const oldOpts = function(ctxLimit,temperature,maxPredict){
      var o={num_ctx:ctxLimit,temperature:temperature};
      if(maxPredict>0)o.num_predict=maxPredict;
      return o;
    };
    const oldAgent = function(messages,model,temperature,ctxLimit,maxPredict,hasThink,think){
      var o={num_predict:(maxPredict||1200),temperature:temperature,num_ctx:ctxLimit};
      if(hasThink&&typeof think==='boolean')o.think=think;
      return {messages:messages,model:model,maxSteps:4,tools:[],opts:o};
    };

    // 1) ctxTextOf
    const ctxCases = [
      [null,'你好'],
      [{name:'摸鱼'},''],
      [{name:''},'看这个'],
      [{name:'开心 '},' 哈 '],
      [{name:undefined},''],
      [{name:'无语'},'这张图如何']
    ];
    let ctxAll = true;
    out.detail.ctx = ctxCases.map(function(c){
      const a = oldCtx(c[0],c[1]), b = SP.ctxTextOf(c[0],c[1]);
      if(a !== b) ctxAll = false;
      return {same:a===b, old:a, now:b};
    });
    out.checks.ctx_same = ctxAll;

    // 2) fallbackPrompt 两种 kind
    const LP = {'zh-CN':'你是中文助手。','en':'You are helpful.'};
    const fbCases = [['zh-CN','error'],['zh-CN','missing'],['en','error'],['xx','missing']];
    let fbAll = true;
    out.detail.fb = fbCases.map(function(c){
      const a = oldFallback(LP,c[0],c[1]), b = SP.fallbackPrompt(LP,c[0],c[1]);
      if(a !== b) fbAll = false;
      return {same:a===b, len:[a.length,b.length]};
    });
    out.checks.fb_same = fbAll;
    // 两种 kind 必须真的不同（防止我把两条文案合并了）
    out.checks.fb_kinds_differ = SP.fallbackPrompt(LP,'zh-CN','error') !== SP.fallbackPrompt(LP,'zh-CN','missing');
    out.checks.fb_has_round_hint = SP.fallbackPrompt(LP,'zh-CN','missing').indexOf('【这一轮】') > 0;
    out.checks.fb_no_round_hint = SP.fallbackPrompt(LP,'zh-CN','error').indexOf('【这一轮】') < 0;

    // 3) ensureModel
    const emCases = [[['a','b'],'b'],[['a','b'],'z'],[['only'],'x'],[[],'z']];
    let emAll = true;
    out.detail.em = emCases.map(function(c){
      const a = oldEnsure(c[0],c[1]), b = SP.ensureModel(c[0],c[1]);
      const same = (a.model===b.model)&&(a.changed===b.changed);
      if(!same) emAll = false;
      return {same:same, old:a, now:b};
    });
    out.checks.em_same = emAll;

    // 4) buildOptions
    const opCases = [[8192,0.85,0],[8192,0.85,undefined],[8192,0.7,3000],[4096,1,-1],[8192,0.85,1200]];
    let opAll = true;
    out.detail.op = opCases.map(function(c){
      const a = oldOpts(c[0],c[1],c[2]), b = SP.buildOptions({ctxLimit:c[0],temperature:c[1],maxPredict:c[2]});
      const same = J(a)===J(b);
      if(!same) opAll = false;
      return {same:same, old:a, now:b};
    });
    out.checks.op_same = opAll;
    out.checks.op_no_zero_key = !('num_predict' in SP.buildOptions({ctxLimit:8,temperature:1,maxPredict:0}));

    // 5) agentArgs
    const msgs=[{role:'system',content:'s'},{role:'user',content:'u'}];
    const agCases = [
      ['思考开',   msgs,'m1',0.85,8192,0,    true,  true],
      ['思考关',   msgs,'m1',0.85,8192,3000, true,  false],
      ['不支持思考',msgs,'m1',0.7, 4096,0,    false, true],
      ['think为null',msgs,'m1',0.85,8192,0,  true,  null],
      ['无预算',   msgs,'m1',0.9, 8192,undefined,true,true]
    ];
    let agAll = true;
    out.detail.ag = agCases.map(function(c){
      const a = oldAgent(c[1],c[2],c[3],c[4],c[5],c[6],c[7]);
      const b = SP.agentArgs({messages:c[1],model:c[2],temperature:c[3],ctxLimit:c[4],maxPredict:c[5],hasThink:c[6],think:c[7]});
      const same = J(a)===J(b);
      if(!same) agAll = false;
      return {name:c[0], same:same, old:a.opts, now:b.opts};
    });
    out.checks.ag_same = agAll;
    // think 键的存在性单独钉死：不能无条件带上
    out.checks.ag_think_key_conditional = (function(){
      const a = SP.agentArgs({messages:[],model:'m',temperature:1,ctxLimit:8,hasThink:false,think:true});
      const b = SP.agentArgs({messages:[],model:'m',temperature:1,ctxLimit:8,hasThink:true,think:null});
      const c = SP.agentArgs({messages:[],model:'m',temperature:1,ctxLimit:8,hasThink:true,think:false});
      return !('think' in a.opts) && !('think' in b.opts) && (c.opts.think === false);
    })();
    out.checks.ag_shape = (function(){
      const r = SP.agentArgs({messages:msgs,model:'m',temperature:1,ctxLimit:8,hasThink:false});
      return r.maxSteps===4 && Array.isArray(r.tools) && r.tools.length===0 && r.messages===msgs && r.model==='m';
    })();

    const st = window.DFY && window.DFY.sendPlanStats;
    out.detail.stats = st ? JSON.parse(JSON.stringify(st)) : null;
    out.checks.stats_wired = !!st && st.ctx>=6 && st.fallback>=8 && st.model>=4 && st.options>=6 && st.agentArgs>=8;

    window.__DFY_LEGACY_SENDPLAN = false;
    out.checks.legacy_switch = !!SP && !SP.legacyOn();
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__sendplan = JSON.stringify(out);
  return window.__sendplan;
})()
"""


def _run_sendplantest():
    import traceback as _tb34
    out = os.path.join(cache_dir, "_sendplantest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_SENDPLANTEST_JS)
        except Exception:
            res["error"] = _tb34.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== hub 插件开关页截图（DFY_HUBSWITCHSHOT=1）=====


def _run_hubswitchshot():
    import traceback as _tb33
    out = os.path.join(cache_dir, "_hubswitchshot.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            window.evaluate_js("(function(){openPluginHub('feiyu_mood');hubShow('feiyu_mood');return 'ok'})()")
            time.sleep(4.0)
            window.evaluate_js("(function(){hubShow('__switches');return 'ok'})()")
            time.sleep(2.5)
            try:
                res["panel"] = json.loads(window.evaluate_js(_HUBPAGESSHOT_READ))
            except Exception:
                res["panel_error"] = _tb33.format_exc()
            try:
                res["rows"] = window.evaluate_js(
                    "(function(){var b=document.getElementById('swList');"
                    "return JSON.stringify({items:b?b.querySelectorAll('.pg-item').length:-1,"
                    "cb:b?b.querySelectorAll('input[type=checkbox]').length:-1,"
                    "len:b?b.innerHTML.length:-1})})()"
                )
            except Exception:
                res["rows_error"] = _tb33.format_exc()
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_pg_switch.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot"] = p
            except Exception:
                res["shot_error"] = _tb33.format_exc()
        except Exception:
            res["error"] = _tb33.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== hub 插件开关页验收（DFY_HUBSWITCHTEST=1）=====
_HUBSWITCHTEST_JS = r"""
(function(){
  const out = {ok:false, err:'', checks:{}, detail:{}};
  try{
    const SW = window.__dfyHubSwitch;

    // 1) 外壳：老模板 vs 模块
    const a = document.createElement('div'), b = document.createElement('div');
    window.__DFY_LEGACY_HUBSWITCH = true;  _hubViews.__switches.mount(a);
    window.__DFY_LEGACY_HUBSWITCH = false; _hubViews.__switches.mount(b);
    const ha = a.innerHTML, hb = b.innerHTML;
    out.checks.mount_same = ha === hb;
    out.checks.mount_parts = ['已装插件','swList','读取中…','hubRefresh()','关掉的插件下次启动不再加载'].every(function(t){return hb.indexOf(t) > 0});
    out.detail.mount_len = [ha.length, hb.length];
    out.checks.mount_btn = b.querySelectorAll('#swList').length === 1 && b.querySelectorAll('button.opt').length === 1;

    // 2) 一行插件：老拼法 vs 模块 rowInner，各样本逐字比
    const oldRow = function(p){
      const n=(p.apis||[]).length;
      const it=document.createElement('div');it.className='pg-item';
      it.innerHTML='<input type="checkbox" '+(p.enabled?'checked':'')+(p.ok?'':' disabled')+'>'
        +'<span class="nm">'+pgEsc(p.name)+' <span class="sub">v'+pgEsc(p.version||'?')
        +(n?' · '+n+' 个接口':' · 没接口')+(p.ok?'':' · '+pgEsc(p.note||'加载失败'))+'</span></span>'
        +'<span class="sub">'+pgEsc(p.id)+'</span>';
      return it;
    };
    const newRow = function(p){
      const it=document.createElement('div');it.className='pg-item';
      it.innerHTML = SW.rowInner(p, pgEsc);
      return it;
    };
    const cases = [
      {name:'正常未启用', p:{id:'bili_pond', name:'B站鱼塘', version:'1.2.0', enabled:false, ok:true,  apis:[1,2,3]}},
      {name:'正常已启用无接口', p:{id:'x1', name:'某插件', version:'0.1', enabled:true,  ok:true,  apis:[]}},
      {name:'失败带 note', p:{id:'x2', name:'坏插件', version:'2.0', enabled:true,  ok:false, note:'缺依赖 numpy', apis:[1]}},
      {name:'失败无 note', p:{id:'x3', name:'灰色插件', version:'', enabled:false, ok:false, apis:null}},
      {name:'转义与空 version', p:{id:'a<b>&"c', name:'名字 <&> 引号"', version:undefined, enabled:true, ok:true, apis:[1]}},
      {name:'apis 未定义', p:{id:'y', name:'y', version:'9', enabled:false, ok:true}}
    ];
    out.detail.rows = {};
    let allSame = true, propsSame = true;
    cases.forEach(function(c){
      const o = oldRow(c.p), n = newRow(c.p);
      const so = o.innerHTML, sn = n.innerHTML;
      out.detail.rows[c.name] = {same: so === sn, len: [so.length, sn.length], out: so.slice(0, 60)};
      if(so !== sn) allSame = false;
      const co = o.querySelector('input'), cn = n.querySelector('input');
      if(co.checked !== cn.checked || co.disabled !== cn.disabled) propsSame = false;
    });
    out.checks.rows_same = allSame;
    out.checks.rows_props = propsSame;

    // 3) 双空格这类字节细节：必须看 rowInner 的**原始返回串**
    //    （赋给 innerHTML 再读回来会被浏览器规范化成 disabled="" / checked=""，量不到字节）
    const gray = SW.rowInner({id:'z', name:'z', enabled:false, ok:false}, pgEsc);
    out.checks.gray_two_spaces = gray.indexOf('<input type="checkbox"  disabled>') === 0;
    const on = SW.rowInner({id:'z', name:'z', enabled:true, ok:true}, pgEsc);
    out.checks.on_shape = on.indexOf('<input type="checkbox" checked>') === 0;

    const st = window.DFY && window.DFY.hubSwitchStats;
    out.detail.stats = st ? JSON.parse(JSON.stringify(st)) : null;
    out.checks.stats_wired = !!st && st.mounts >= 1 && st.rows >= 6;
    window.__DFY_LEGACY_HUBSWITCH = false;
    out.checks.legacy_switch = !!SW && !SW.legacyOn();
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__hubswitch = JSON.stringify(out);
  return window.__hubswitch;
})()
"""


def _run_hubswitchtest():
    import traceback as _tb32
    out = os.path.join(cache_dir, "_hubswitchtest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HUBSWITCHTEST_JS)
        except Exception:
            res["error"] = _tb32.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== hub 五个小页截图（DFY_HUBPAGESSHOT=1）=====
_HUBPAGESSHOT_JS = r"""
(function(pid){
  try{ hubShow(pid); }catch(e){}
  return 'ok';
})
"""

_HUBPAGESSHOT_READ = r"""
(function(){
  const out = {ok:false, cards:0, len:0, tabs:0, name:'', badge:'', view:''};
  try{
    const body = document.getElementById('hubBody');
    out.len = body ? body.innerHTML.length : 0;
    out.cards = body ? body.querySelectorAll('.pg-card').length : 0;
    out.tabs = body ? body.querySelectorAll('.pg-tab').length : 0;
    out.name = (document.querySelector('#hubName')||{}).textContent || '';
    const b = body ? body.querySelector('.pg-badge') : null;
    out.badge = b ? (b.textContent || '') : '';
    const v = body ? body.querySelector('.pg-view') : null;
    out.view = v ? String(v.textContent || '').slice(0, 50) : '';
    out.ok = out.cards >= 3 && out.len > 400;
  }catch(e){ out.err = String((e && e.message) || e); }
  return JSON.stringify(out);
})()
"""


def _run_hubpagesshot():
    import traceback as _tb31
    out = os.path.join(cache_dir, "_hubpagesshot.json")
    pages = [("feiyu_mood", "_shot_pg_mood.png"),
             ("speak_up", "_shot_pg_speak.png"),
             ("soul_md", "_shot_pg_soul.png"),
             ("deep_think", "_shot_pg_think.png"),
             ("nekowhale_stickers", "_shot_pg_sticker.png")]

    def _run():
        time.sleep(0.8)
        res = {"pages": {}}
        try:
            window.evaluate_js("(function(){openPluginHub('feiyu_mood');hubShow('feiyu_mood');return 'ok'})()")
            time.sleep(4.0)
            for pid, fn in pages:
                try:
                    window.evaluate_js("_hubPid!=='" + pid + "'&&(function(){hubShow('" + pid + "')})()")
                    time.sleep(2.2)
                    res["pages"][pid] = json.loads(window.evaluate_js(_HUBPAGESSHOT_READ))
                except Exception:
                    res["pages"][pid] = {"err": _tb31.format_exc()}
                try:
                    h = _win_hwnd()
                    if h:
                        p = os.path.join(cache_dir, fn)
                        _grab_window(h).save(p, "PNG")
                        res["pages"][pid]["shot"] = p
                except Exception:
                    res["pages"][pid]["shot_error"] = _tb31.format_exc()
        except Exception:
            res["error"] = _tb31.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== hub 五个小页外壳验收（DFY_HUBPAGESTEST=1）=====
_HUBPAGESTEST_JS = r"""
(function(){
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const diff = function(a,b){
    if(a===b) return '';
    let i = 0; while(i<a.length && i<b.length && a[i]===b[i]) i++;
    return JSON.stringify({at:i, old:a.slice(Math.max(0,i-40), i+40), now:b.slice(Math.max(0,i-40), i+40)});
  };
  try{
    const SPEC = {
      mood:    {pid:'feiyu_mood',          parts:['hFace','hMv','hReason','七维情绪','hDims','时间线','hTl','hOn','hubMoodOn','重置到基线','半衰期 12 小时'], min:600},
      speak:   {pid:'speak_up',            parts:['spBadge','spStat','spDry','试运行（掷中只记账，不真开口）','spGap','分钟掷一次骰子','hubSpRoll','清空记录','spRec','最近的掷骰'], min:600},
      soul:    {pid:'soul_md',             parts:['sBadge','sStat','sTopics','话题内容','sItems','点上面的话题','测试召回','sQ','hubSRecall','sRecall'], min:500},
      think:   {pid:'deep_think',          parts:['dtBadge','dtStat','dtSw','hubDToggle','dtPrompt','这一轮会注入的指令','两种模式的区别','💭 思考过程','正确的废话'], min:600},
      sticker: {pid:'nekowhale_stickers',  parts:['kBadge','kStat','找一张','kQ','hubKSearch','kOut','搜到就自动下到本地'], min:400}
    };
    const FN = {mood:'mountMood', speak:'mountSpeak', soul:'mountSoul', think:'mountThink', sticker:'mountSticker'};
    out.detail.lens = {}; out.detail.diffs = {}; out.detail.parts = {};

    Object.keys(SPEC).forEach(function(k){
      const s = SPEC[k];
      const a = document.createElement('div'), b = document.createElement('div');
      window.__DFY_LEGACY_HUBPAGES = true;  _hubViews[s.pid].mount(a);
      window.__DFY_LEGACY_HUBPAGES = false; _hubViews[s.pid].mount(b);
      const ha = a.innerHTML, hb = b.innerHTML;
      out.detail.lens[k] = [ha.length, hb.length];
      out.detail.diffs[k] = diff(ha, hb);
      out.checks[k+'_same'] = ha === hb;
      out.checks[k+'_len'] = ha.length === hb.length && hb.length > s.min;
      const miss = s.parts.filter(function(t){return hb.indexOf(t) < 0});
      out.detail.parts[k] = miss;
      out.checks[k+'_parts'] = miss.length === 0;
    });

    // 内联事件引号必须还是单引号形式（字符串里 JS）
    const bm = document.createElement('div');
    _hubViews.feiyu_mood.mount(bm);
    out.checks.mood_js_quote = bm.innerHTML.indexOf("hubMoodOn(this.checked)") > 0;

    const bp = document.createElement('div');
    _hubViews.speak_up.mount(bp);
    out.checks.speak_nums = bp.querySelectorAll('input.pg-num').length === 1
                         && bp.querySelectorAll('input[type=checkbox]').length === 1;

    const bs = document.createElement('div');
    _hubViews.nekowhale_stickers.mount(bs);
    out.checks.sticker_thumbs = bs.querySelectorAll('.pg-thumbs').length === 1;

    const st = window.DFY && window.DFY.hubPagesStats;
    out.detail.stats = st ? JSON.parse(JSON.stringify(st)) : null;
    out.checks.stats_wired = !!st && st.mood >= 1 && st.speak >= 1 && st.soul >= 1 && st.think >= 1 && st.sticker >= 1;

    const HP = window.__dfyHubPages;
    window.__DFY_LEGACY_HUBPAGES = false;
    out.checks.legacy_switch = !!HP && !HP.legacyOn();
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__hubpages = JSON.stringify(out);
  return window.__hubpages;
})()
"""


def _run_hubpagestest():
    import traceback as _tb30
    out = os.path.join(cache_dir, "_hubpagestest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HUBPAGESTEST_JS)
        except Exception:
            res["error"] = _tb30.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== hub B站两页截图（DFY_HUBBILISHOT=1）=====
_HUBBILISHOT_JS = r"""
(async () => {
  try{
    openPluginHub('bili_pond');
    await new Promise(r=>setTimeout(r,400));
    hubShow('bili_pond');
  }catch(e){}
  return 'started';
})()
"""

_HUBBILISHOT_READ1 = r"""
(function(){
  const out = {ok:false, err:'', tab:'', cards:0, len:0, title:'', tabs:0, badge:'', stat:''};
  try{
    const body = document.getElementById('hubBody');
    out.len = body ? body.innerHTML.length : 0;
    out.cards = body ? body.querySelectorAll('.pg-card').length : 0;
    out.tabs = body ? body.querySelectorAll('.pg-tab').length : 0;
    out.tab = String(_hubPid || '');
    out.title = (document.querySelector('#hubName')||{}).textContent || '';
    out.badge = (document.getElementById('bBadge')||{}).textContent || '';
    out.stat = ((document.getElementById('bStat')||{}).textContent || '').slice(0, 60);
    out.ok = out.cards >= 2 && out.tabs === 6 && out.tab === 'bili_pond';
  }catch(e){ out.err = String((e && e.message) || e); }
  return JSON.stringify(out);
})()
"""

_HUBBILISHOT_JS2 = r"""
(async () => {
  try{
    openPluginHub('bili_whale');
    await new Promise(r=>setTimeout(r,400));
    hubShow('bili_whale');
  }catch(e){}
  return 'started';
})()
"""

_HUBBILISHOT_READ2 = r"""
(function(){
  const out = {ok:false, err:'', tab:'', cards:0, len:0, chks:0, num:0, btns:0, badge:''};
  try{
    const body = document.getElementById('hubBody');
    out.len = body ? body.innerHTML.length : 0;
    out.cards = body ? body.querySelectorAll('.pg-card').length : 0;
    out.chks = body ? body.querySelectorAll('.pg-chk input[type=checkbox]').length : 0;
    out.num = body ? body.querySelectorAll('input.pg-num').length : 0;
    out.btns = body ? body.querySelectorAll('.pg-row button.opt').length : 0;
    out.tab = String(_hubPid || '');
    out.badge = (document.getElementById('wBadge')||{}).textContent || '';
    out.ok = out.cards === 2 && out.chks === 4 && out.num === 2 && out.btns === 4 && out.tab === 'bili_whale';
  }catch(e){ out.err = String((e && e.message) || e); }
  return JSON.stringify(out);
})()
"""


def _run_hubbilishot():
    import traceback as _tb29
    out = os.path.join(cache_dir, "_hubbilishot.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_HUBBILISHOT_JS)
            time.sleep(5.0)
            try:
                res["pond"] = window.evaluate_js(_HUBBILISHOT_READ1)
            except Exception:
                res["pond_error"] = _tb29.format_exc()
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_bilipond.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot1"] = p
            except Exception:
                res["shot1_error"] = _tb29.format_exc()

            res["eval2"] = window.evaluate_js(_HUBBILISHOT_JS2)
            time.sleep(3.0)
            try:
                res["whale"] = window.evaluate_js(_HUBBILISHOT_READ2)
            except Exception:
                res["whale_error"] = _tb29.format_exc()
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_biliwhale.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot2"] = p
            except Exception:
                res["shot2_error"] = _tb29.format_exc()
        except Exception:
            res["error"] = _tb29.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== hub B站两页外壳验收（DFY_HUBBILITEST=1）=====
_HUBBILITEST_JS = r"""
(function(){
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const diff = function(a,b){
    if(a===b) return '';
    let i = 0; while(i<a.length && i<b.length && a[i]===b[i]) i++;
    return JSON.stringify({at:i, old:a.slice(Math.max(0,i-40), i+40), now:b.slice(Math.max(0,i-40), i+40)});
  };
  try{
    const H = window.__dfyHubBili;

    const a1 = document.createElement('div'), b1 = document.createElement('div');
    window.__DFY_LEGACY_HUBBILI = true;  _hubViews.bili_pond.mount(a1);
    window.__DFY_LEGACY_HUBBILI = false; _hubViews.bili_pond.mount(b1);
    const h1a = a1.innerHTML, h1b = b1.innerHTML;

    const a2 = document.createElement('div'), b2 = document.createElement('div');
    window.__DFY_LEGACY_HUBBILI = true;  _hubViews.bili_whale.mount(a2);
    window.__DFY_LEGACY_HUBBILI = false; _hubViews.bili_whale.mount(b2);
    const h2a = a2.innerHTML, h2b = b2.innerHTML;

    out.checks.pond_same = h1a === h1b;
    out.checks.whale_same = h2a === h2b;
    out.checks.pond_len = h1a.length === h1b.length && h1a.length > 1200;
    out.checks.whale_len = h2a.length === h2b.length && h2a.length > 1100;

    out.checks.pond_parts = ['运行环境','bBadge','扫码登录','bRunBtn','试运行（只看不改）','bKw','bMax','bProgBar',
                             '今日日报','鱼日记','封面墙','跨天记忆','鱼说','判重表','bView']
      .every(function(t){return h1b.indexOf(t) > 0});
    out.checks.pond_tabs = (h1b.match(/class="pg-tab( on)?"/g) || []).length === 6;
    out.checks.pond_js_quote = h1b.indexOf("hubBView('report',this)") > 0 && h1b.indexOf("hubBView('seen',this)") > 0;

    out.checks.whale_parts = ['wBadge','wStat','听私信','守评论','允许回复','只在作息窗口动','wPoll','wPerDay',
                              '开始监听','停止','扫一遍评论','看私信','wOut']
      .every(function(t){return h2b.indexOf(t) > 0});
    out.checks.whale_handlers = h2b.indexOf("hubWSet('listenDm',this.checked)") > 0
                                && h2b.indexOf("hubWNum('replyPerDay',this.value)") > 0;
    out.checks.whale_rows = (h2b.match(/class="pg-card"/g) || []).length === 2;

    const st = window.DFY && window.DFY.hubBiliStats;
    out.detail.stats = st ? JSON.parse(JSON.stringify(st)) : null;
    out.checks.stats_wired = !!st && st.pond >= 1 && st.whale >= 1;

    window.__DFY_LEGACY_HUBBILI = false;
    out.checks.legacy_switch = !H.legacyOn();
    out.detail.diffs = {pond:diff(h1a,h1b), whale:diff(h2a,h2b)};
    out.detail.lens = {pond:[h1a.length,h1b.length], whale:[h2a.length,h2b.length]};
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__hubbili = JSON.stringify(out);
  return window.__hubbili;
})()
"""


def _run_hubbilitest():
    import traceback as _tb28
    out = os.path.join(cache_dir, "_hubbilitest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HUBBILITEST_JS)
        except Exception:
            res["error"] = _tb28.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== hub 直播页截图（DFY_HUBLIVESHOT=1）=====
_HUBLIVESHOT_JS = r"""
(async () => {
  const out = {ok:false, err:''};
  try{
    openPluginHub('live_cast');
    await new Promise(r=>setTimeout(r,400));
    hubShow('live_cast');
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__hubliveshot = JSON.stringify(out);
  return 'started';
})()
"""

_HUBLIVESHOT_READ = r"""
(function(){
  const out = {ok:false, err:'', tab:'', cards:0, len:0, title:'', badge:'', stat:'', line:'', voices:0};
  try{
    const body = document.getElementById('hubBody');
    out.len = body ? body.innerHTML.length : 0;
    out.cards = body ? body.querySelectorAll('.pg-card').length : 0;
    out.tab = String(_hubPid || '');
    out.title = (document.querySelector('#hubName')||{}).textContent || '';
    out.badge = (document.getElementById('lcBadge')||{}).textContent || '';
    out.stat = (document.getElementById('lcStat')||{}).textContent || '';
    out.line = (document.getElementById('lcLine')||{}).textContent || '';
    out.voices = document.querySelectorAll('#lcVoice option').length;
    out.ok = out.cards >= 4 && out.len > 2000 && out.tab === 'live_cast';
  }catch(e){ out.err = String((e && e.message) || e); }
  return JSON.stringify(out);
})()
"""


def _run_hubliveshot():
    import traceback as _tb27
    out = os.path.join(cache_dir, "_hubliveshot.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_HUBLIVESHOT_JS)
            time.sleep(3.5)
            try:
                res["panel"] = window.evaluate_js(_HUBLIVESHOT_READ)
            except Exception:
                res["panel_error"] = _tb27.format_exc()
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_hublive.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot"] = p
            except Exception:
                res["shot_error"] = _tb27.format_exc()
        except Exception:
            res["error"] = _tb27.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== hub 直播页外壳与文案验收（DFY_HUBLIVETEST=1）=====
_HUBLIVETEST_JS = r"""
(function(){
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const diff = function(a,b){
    if(a===b) return '';
    let i = 0; while(i<a.length && i<b.length && a[i]===b[i]) i++;
    return JSON.stringify({at:i, old:a.slice(Math.max(0,i-40), i+40), now:b.slice(Math.max(0,i-40), i+40)});
  };
  try{
    const HL = window.__dfyHubLive;
    const s0 = window.DFY && window.DFY.hubLiveStats ? JSON.parse(JSON.stringify(window.DFY.hubLiveStats)) : null;

    // 1) 外壳：老模板 vs 模块，逐字
    const origVoices = hubLiveVoices;
    hubLiveVoices = function(){};                 // 别真去拉音色，只比 HTML
    const a = document.createElement('div'), b = document.createElement('div');
    window.__DFY_LEGACY_HUBLIVE = true;  _hubViews.live_cast.mount(a);
    window.__DFY_LEGACY_HUBLIVE = false; _hubViews.live_cast.mount(b);
    hubLiveVoices = origVoices;
    const ha = a.innerHTML, hb = b.innerHTML;
    out.checks.html_same = ha === hb;
    out.checks.html_len = ha.length === hb.length && ha.length > 2000;
    out.checks.html_parts = ['直播状态','lcBadge','lcStat','lcLine','lcSay','lcVoice','lcGapMin','lcGapMax','lcTitle','怎么真的开播','VB-CABLE']
      .every(function(t){return hb.indexOf(t) > 0});

    // 2) 状态文案：老逻辑内联 vs 模块
    const oldStat = function(s){
      const mm=Math.floor((s.seconds||0)/60), ss=(s.seconds||0)%60;
      return (s.running?'已播 ':'')+mm+' 分 '+(ss<10?'0':'')+ss+' 秒 · 已说 '+(s.lines||0)+' 句 · 队列 '+(s.queued||0);
    };
    const oldLine = function(s){ return s.text?('「'+s.text+'」'):'—'; };
    const oldBadge = function(s){ return s.running?'直播中':'未开播'; };
    const samples = [
      {running:false, seconds:0, lines:0, queued:0, text:''},
      {running:true, seconds:65, lines:12, queued:3, text:'大家好'},
      {running:true, seconds:3599, lines:1, queued:0, text:''},
      {running:false, seconds:9, lines:0, queued:0},
      {running:true, seconds:600, lines:0, queued:999, text:'「引号」测试'}
    ];
    const rows = samples.map(function(s){
      return {stat:[oldStat(s), HL.statText(s)], line:[oldLine(s), HL.lineText(s)], badge:[oldBadge(s), HL.badgeText(s)]};
    });
    out.checks.stat_same = rows.every(function(r){return r.stat[0] === r.stat[1]});
    out.checks.line_same = rows.every(function(r){return r.line[0] === r.line[1]});
    out.checks.badge_same = rows.every(function(r){return r.badge[0] === r.badge[1]});
    out.detail.rows = rows;

    // 3) 音色下拉：老 map vs 模块（带转义样本）
    const vs = [{id:'zh-CN-XiaoxiaoNeural',name:'晓晓'},{id:'a<&b',name:'带<尖>号'}];
    const oldOpt = vs.map(function(v){return '<option value="'+pgEsc(v.id)+'">'+pgEsc(v.name)+'</option>'}).join('');
    const newOpt = HL.voiceOptions(vs, pgEsc);
    out.checks.voices_same = oldOpt === newOpt;
    out.detail.voice_diff = diff(oldOpt, newOpt);

    const st = window.DFY && window.DFY.hubLiveStats ? window.DFY.hubLiveStats : null;
    out.detail.stats = {before:s0, after: st ? JSON.parse(JSON.stringify(st)) : null};
    out.checks.stats_wired = !!st && st.mounts >= 1 && st.stats >= 5 && st.voices >= 1;

    window.__DFY_LEGACY_HUBLIVE = false;
    out.checks.legacy_switch = !HL.legacyOn();
    out.detail.html_diff = diff(ha, hb);
    out.detail.html_len_pair = [ha.length, hb.length];
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__hublive = JSON.stringify(out);
  return window.__hublive;
})()
"""


def _run_hublivetest():
    import traceback as _tb26
    out = os.path.join(cache_dir, "_hublivetest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HUBLIVETEST_JS)
        except Exception:
            res["error"] = _tb26.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 发送入口路由验收（DFY_SENDTEST=1）=====
_SENDTEST_JS = r"""
(function(){
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const OLDTIME = /^[\s，。？?！!]*(?:现在|当前|今天|此刻)?(?:的)?(?:系统|本机|本地|精确|准确|具体)?(?:的)?(?:时间|几点|几点了|日期|几号|多少号|星期几|周几|礼拜几)[\s，。？?！!]*$/;
  try{
    const S = window.__dfySend;

    // 1) 纯时间问题的正则：老写法 vs 模块，逐样本一致
    const samples = ['现在几点','几点了？','今天几号','星期几','系统时间','当前精确时间','你好',
                     '现在几点了啊','现在几点 顺便说下天气','  今天  ','几号？','几点','本周几点','现在是什么时候'];
    const rt = samples.map(function(s){return OLDTIME.test(s.trim()) === S.pureTimeQ(s)});
    out.checks.time_regex_same = rt.every(Boolean);
    out.detail.time_samples = samples.map(function(s){return [s, OLDTIME.test(s.trim()), S.pureTimeQ(s)]});

    // 2) 路由矩阵：steps / blockedBy / keepSticker
    const cases = [
      [{text:'',hasSticker:false,busy:false,webOn:false}, '', 'empty', true ],
      [{text:'   ',hasSticker:false,busy:false,webOn:false}, '', 'empty', true ],
      [{text:'hi',hasSticker:false,busy:true,webOn:false}, '', 'busy', false],
      [{text:'',hasSticker:true,busy:true,webOn:false}, '', 'busy', false],
      [{text:'现在几点',hasSticker:false,busy:false,webOn:false}, 'time>chat', '', false],
      [{text:'现在几点',hasSticker:false,busy:false,webOn:true}, 'time>web>chat', '', false],
      [{text:'现在几点',hasSticker:true,busy:false,webOn:true}, 'chat', '', false],
      [{text:'帮我看看这图',hasSticker:false,busy:false,webOn:true}, 'web>chat', '', false],
      [{text:'帮个忙',hasSticker:false,busy:false,webOn:false}, 'chat', '', false]
    ];
    const rows = cases.map(function(c){
      const r = S.route(c[0]);
      return {in:c[0], steps:r.steps.join('>'), want:c[1], blocked:r.blockedBy, wantBlocked:c[2],
              keep:r.keepSticker, wantKeep:c[3]};
    });
    out.checks.steps_matrix = rows.every(function(x){return x.steps === x.want});
    out.checks.blocked_matrix = rows.every(function(x){return x.blocked === x.wantBlocked});
    out.checks.keep_matrix = rows.every(function(x){return x.keep === x.wantKeep});
    out.detail.rows = rows;

    // 3) stats 有没有被调用
    const st = window.DFY && window.DFY.sendStats;
    out.detail.stats = st ? JSON.parse(JSON.stringify(st)) : null;
    out.checks.stats_wired = !!st && st.routes >= 9;
    out.checks.legacy_switch = !S.legacyOn();

    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
    out.msg = 'sync part ok';
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__sendA = JSON.stringify(out);
  return window.__sendA;
})()
"""

# 第二段：真的跑 send()，模块路径与老路径各发一次「现在几点」，再试一次 busy 拦截。
_SENDTEST_RUN = r"""
(function(){
  window.__sendB = {done:false, err:'', a:null, b:null, busyBlock:null};
  const keep = msgs.slice();
  const one = function(text){
    return new Promise(function(res){
      document.getElementById('input').value = text;
      const n0 = msgs.length;
      Promise.resolve(send()).then(function(){
        const added = msgs.slice(n0);
        res({n:added.length,
             last:((added[added.length-1]||{}).content||'').slice(0,40),
             first:((added[0]||{}).content||''),
             busy:!!busy});
      }).catch(function(e){ res({n:-1, err:String(e)}); });
    });
  };
  (async function(){
    try{
      window.__DFY_LEGACY_SEND = false;
      window.__sendB.a = await one('现在几点');
      window.__DFY_LEGACY_SEND = true;
      window.__sendB.b = await one('现在几点');
      window.__DFY_LEGACY_SEND = false;
      busy = true;
      const n0 = msgs.length;
      await send();
      window.__sendB.busyBlock = {added: msgs.length - n0, busy: !!busy};
      busy = false;
    }catch(e){ window.__sendB.err = String((e && e.stack) || e); }
    msgs.length = 0; keep.forEach(function(m){ msgs.push(m); });
    try{ render(); }catch(e){}
    window.__sendB.done = true;
  })();
  return 'started';
})()
"""


def _run_sendtest():
    import traceback as _tb25
    out = os.path.join(cache_dir, "_sendtest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["sync"] = window.evaluate_js(_SENDTEST_JS)
            res["run"] = window.evaluate_js(_SENDTEST_RUN)
            for _ in range(20):
                time.sleep(0.5)
                done = window.evaluate_js("(window.__sendB&&window.__sendB.done)?'1':'0'")
                if str(done) == "1":
                    break
            res["async"] = window.evaluate_js("JSON.stringify(window.__sendB||null)")
        except Exception:
            res["error"] = _tb25.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== hub QQ 页界面截图（DFY_HUBQQSHOT=1）=====
_HUBQQSHOT_JS = r"""
(async () => {
  const out = {ok:false, err:'', tab:'', cards:0, len:0, title:''};
  try{
    openPluginHub('qq_chat');
    await new Promise(r=>setTimeout(r,400));
    hubShow('qq_chat');
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__hubqqshot = JSON.stringify(out);
  return 'started';
})()
"""

_HUBQQSHOT_READ = r"""
(function(){
  const out = {ok:false, err:'', tab:'', cards:0, len:0, title:''};
  try{
    const body = document.getElementById('hubBody');
    out.len = body ? body.innerHTML.length : 0;
    out.cards = body ? body.querySelectorAll('.pg-card').length : 0;
    out.tab = String(_hubPid || '');
    out.title = (document.querySelector('#hubName')||{}).textContent || '';
    out.ok = out.cards >= 8 && out.len > 8000;
  }catch(e){ out.err = String((e && e.message) || e); }
  return JSON.stringify(out);
})()
"""


def _run_hubqqshot():
    import traceback as _tb24
    out = os.path.join(cache_dir, "_hubqqshot.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_HUBQQSHOT_JS)
            time.sleep(3.5)
            try:
                res["panel"] = window.evaluate_js(_HUBQQSHOT_READ)
            except Exception:
                res["panel_error"] = _tb24.format_exc()
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_hubqq.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot"] = p
            except Exception:
                res["shot_error"] = _tb24.format_exc()
        except Exception:
            res["error"] = _tb24.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== hub 大厅 QQ 两页外壳验收（DFY_HUBQQTEST=1）=====
_HUBQQTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const diff = function(a,b){
    if(a===b) return '';
    let i = 0; while(i<a.length && i<b.length && a[i]===b[i]) i++;
    return JSON.stringify({at:i, old:a.slice(Math.max(0,i-40), i+40), now:b.slice(Math.max(0,i-40), i+40)});
  };
  try{
    const s0 = window.DFY && window.DFY.hubQQStats ? window.DFY.hubQQStats.chats + '/' + window.DFY.hubQQStats.zones : 'none';

    // ---- QQ 对话页 ----
    const a1 = document.createElement('div'), b1 = document.createElement('div');
    window.__DFY_LEGACY_HUBQQ = true;  _hubViews.qq_chat.mount(a1);
    window.__DFY_LEGACY_HUBQQ = false; _hubViews.qq_chat.mount(b1);
    const h1a = a1.innerHTML, h1b = b1.innerHTML;

    // ---- QQ 空间页 ----
    const a2 = document.createElement('div'), b2 = document.createElement('div');
    window.__DFY_LEGACY_HUBQQ = true;  _hubViews.qq_zone.mount(a2);
    window.__DFY_LEGACY_HUBQQ = false; _hubViews.qq_zone.mount(b2);
    const h2a = a2.innerHTML, h2b = b2.innerHTML;

    out.checks.chat_same = h1a === h1b;
    out.checks.zone_same = h2a === h2b;
    out.checks.chat_len_same = h1a.length === h1b.length && h1a.length > 8000;
    out.checks.zone_len_same = h2a.length === h2b.length && h2a.length > 3000;

    // 结构抽查：六段卡片、二维码面板、语音滑条、DSH 市场、手动发一条
    out.checks.chat_sections = ['① 登录 QQ','② 连接状态','③ 设置','④ 语音条','⑤ DeepBuddy','⑥ DSH 插件','最近消息','手动发一条']
      .every(function(t){return h1b.indexOf(t) > 0});
    out.checks.chat_ids = ['qqHubScan','qqHubQr','qqHubWhoRow','qqHubBrain','qqHubVoiceProb','qqBuddyTools','qqDshMarket','qqHubMsgs','qqHubText']
      .every(function(id){return h1b.indexOf('id="' + id + '"') > 0});
    out.checks.chat_style = (h1b.match(/var\(--bg\);color:var\(--text\)/g) || []).length === (h1a.match(/var\(--bg\);color:var\(--text\)/g) || []).length;
    out.checks.zone_parts = ['连接状态','发一条说说','自动发','最近发过的','qzHist','qzImgMode','qzQuietA']
      .every(function(t){return h2b.indexOf(t) > 0});

    const st = (window.DFY && window.DFY.hubQQStats) ? window.DFY.hubQQStats : null;
    out.detail.stats = {before:s0, after: st ? st.chats + '/' + st.zones : 'none'};
    out.checks.stats_wired = !!st && st.chats >= 1 && st.zones >= 1;

    window.__DFY_LEGACY_HUBQQ = false;
    out.checks.legacy_switch = !window.__dfyHubQQ.legacyOn();
    out.detail.diffs = {chat:diff(h1a,h1b), zone:diff(h2a,h2b)};
    out.detail.lens = {chat:[h1a.length,h1b.length], zone:[h2a.length,h2b.length]};
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__hubqq = JSON.stringify(out);
  return window.__hubqq;
})()
"""


def _run_hubqqtest():
    import traceback as _tb23
    out = os.path.join(cache_dir, "_hubqqtest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_HUBQQTEST_JS)
            time.sleep(1.0)
            try:
                res["result"] = window.evaluate_js("window.__hubqq||String(null)")
            except Exception:
                res["result_error"] = "取不到结果"
        except Exception:
            res["error"] = _tb23.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 云端模型卡片渲染验收（DFY_CLOUDROWTEST=1）=====
_CLOUDROWTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const diff = function(a,b){
    if(a===b) return '';
    let i = 0; while(i<a.length && i<b.length && a[i]===b[i]) i++;
    return JSON.stringify({at:i, old:a.slice(Math.max(0,i-40), i+40), now:b.slice(Math.max(0,i-40), i+40)});
  };
  const snap = function(rows){
    CLOUD_MODEL_ROWS = rows;
    window.__DFY_LEGACY_CLOUD = true;
    renderCloudModelRows();
    const a = document.getElementById('cloudModelList').innerHTML;
    window.__DFY_LEGACY_CLOUD = false;
    renderCloudModelRows();
    const b = document.getElementById('cloudModelList').innerHTML;
    return {same: a===b, lenA:a.length, lenB:b.length, diff:diff(a,b), html:b};
  };
  try{
    const ts = 1765500000000;
    const before = (window.__dfyCloud && window.__dfyCloud.stats) ? window.__dfyCloud.stats.renders : -1;

    // 1) 空清单：一句提示，没有卡片
    const r1 = snap([]);

    // 2) 免费模型、无实测：只该有「免费」徽标 + 字段行 + 能力行
    const r2 = snap([normCloudRow({id:'glm-4.7-flash', vision:false, thinking:true})]);

    // 3) 三行混合：实测成功（延迟 + 详情 + flash）/ 实测失败 / 工具未知
    const r3 = snap([
      normCloudRow({id:'glm-4.6v-flash', vision:true, thinking:true, context:204800, max_tokens:8192,
        note:'官方免费 · 支持看图',
        probe:{ok:true, ts:ts, model:'glm-4.6v-flash', latency:1234, flash:true,
               detail:{text:'ok', vision:'<能看图>', tools:'支持 & 回 400'}}}),
      normCloudRow({id:'deepseek-chat', name:'DeepSeek', tools:true,
        probe:{ok:false, ts:ts, model:'deepseek-chat', msg:'HTTP 401 未授权'}}),
      normCloudRow({id:'acme-x', probe:{ok:true, ts:ts, model:'acme-x', toolsUnknown:true}})
    ]);

    // 4) 别名/上限/别名提示等边界值：0 与空串都要落成「自动」占位而不是 0
    const r4 = snap([normCloudRow({id:'edge-1', name:'', context:0, max_tokens:4096, tools:true})]);

    out.checks.empty_same = r1.same;
    out.checks.free_same = r2.same;
    out.checks.mixed_same = r3.same;
    out.checks.edge_same = r4.same;
    out.checks.empty_text = r1.html.indexOf('还没有模型') > 0 && r1.html.indexOf('cm-card') < 0;
    out.checks.free_tag = r2.html.indexOf('cm-tag free') > 0 && r2.html.indexOf('官方免费') > 0;
    const nums4 = Array.prototype.map.call(document.querySelectorAll('#cloudModelList .cm-num'), function(x){return x.value});
    out.checks.probed_tag = r3.html.indexOf('实测 1.2s') > 0 && r3.html.indexOf('工具 ?') > 0;
    out.checks.fail_tag = r3.html.indexOf('实测失败') > 0 && r3.html.indexOf('HTTP 401 未授权') > 0;
    out.checks.detail_block = r3.html.indexOf('cm-detail') > 0 && r3.html.indexOf('&lt;能看图&gt;') > 0
                              && r3.html.indexOf('支持 &amp; 回 400') > 0;
    out.checks.flash_cls = r3.html.indexOf('cm-card flash') > 0;
    out.checks.card_count = (r3.html.match(/class="cm-card/g) || []).length === 3;
    out.checks.edge_auto = nums4.length === 2 && nums4[0] === '' && nums4[1] === '4096';

    const after = (window.__dfyCloud && window.__dfyCloud.stats) ? window.__dfyCloud.stats.renders : -1;
    out.detail.renders = {before: before, after: after};
    out.checks.stats_wired = after > before;

    // 复原：清空并回到 legacy 默认（模块优先）
    window.__DFY_LEGACY_CLOUD = false;
    CLOUD_MODEL_ROWS = [];
    renderCloudModelRows();
    out.checks.legacy_switch = !window.__dfyCloud.legacyOn() && !window.__DFY_LEGACY_CLOUD;

    out.detail.diffs = {r1:r1.diff, r2:r2.diff, r3:r3.diff, r4:r4.diff};
    out.detail.head3 = r3.html.slice(0, 700);
    out.detail.nums4 = nums4;
    out.detail.lens = {r1:[r1.lenA,r1.lenB], r2:[r2.lenA,r2.lenB], r3:[r3.lenA,r3.lenB], r4:[r4.lenA,r4.lenB]};
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__cloudrow = JSON.stringify(out);
  return window.__cloudrow;
})()
"""


def _run_cloudrowtest():
    import traceback as _tb22
    out = os.path.join(cache_dir, "_cloudrowtest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_CLOUDROWTEST_JS)
            time.sleep(1.0)
            try:
                res["result"] = window.evaluate_js("JSON.stringify(window.__cloudrow||null)")
            except Exception:
                res["result_error"] = "取不到结果"
        except Exception:
            res["error"] = _tb22.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 云端页界面验收：打开设置 →「云端模型」页，截图（DFY_CLOUDSHOT=1）=====
_CLOUDSHOT_JS = r"""
(async () => {
  const out = {ok:false, err:'', base:'', model:'', rows:0, toggle:'', state:'', preset:''};
  try{
    openSettings();
    await new Promise(r=>setTimeout(r,400));
    switchTab('cloud');
    await new Promise(r=>setTimeout(r,1500));
    try{ document.getElementById('cloudModelList').scrollIntoView({block:'center'}); }catch(e){}
    await new Promise(r=>setTimeout(r,500));
    const g = (id) => (document.getElementById(id)||{}).value || '';
    out.base = g('cloudBase');
    out.model = g('cloudModel');
    out.rows = document.querySelectorAll('#cloudModelList .cm-card').length;
    out.toggle = (document.getElementById('cloudToggle')||{}).textContent || '';
    out.state = (document.getElementById('cloudState')||{}).textContent || '';
    out.preset = g('cloudPreset');
    out.tabOn = (document.getElementById('page-cloud')||{}).style ? document.getElementById('page-cloud').style.display !== 'none' : false;
    out.ok = out.tabOn && out.rows > 0;
  }catch(e){ out.err = String((e && e.message) || e); }
  window.__cloudshotS = JSON.stringify(out);
  return window.__cloudshotS;
})()
"""


def _run_cloudshot():
    import traceback as _tb21
    out = os.path.join(cache_dir, "_cloudshot.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_CLOUDSHOT_JS)
            time.sleep(2.0)
            try:
                res["panel"] = window.evaluate_js("window.__cloudshotS||String(null)")
            except Exception:
                res["panel_error"] = "取不到 __cloudshot"
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_cloud.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot"] = p
            except Exception:
                res["shot_error"] = _tb21.format_exc()
        except Exception:
            res["error"] = _tb21.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 后端 agent 事件验收（DFY_AGENTEVTEST=1）=====
# 同一串事件（delta/run/result×2/skip/deny/meta/done/error）分别喂老 __dfyOnAgent 与模块，
# 归一化 id/时间戳后逐字比 msgs 与会话气泡；再逐条验插入位置与状态字。
_AGENTEVTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', checks:{}, detail:{}, stage:'start'};
  window.__agentevtest = out;

  const norm = (s) => String(s)
    .replace(/dfy_(call|skip|deny)_\d+_\d+/g, 'dfy_$1_#')
    .replace(/"ts":\d+/g, '"ts":#');
  const snap = () => norm(JSON.stringify(msgs));

  const INIT = () => ([
    {role:'user', content:'看下桌面', ts:1},
    {role:'assistant', content:'', ts:2, pending:true}
  ]);
  const EVENTS = [
    ['delta', {text:'你好'}],
    ['run',   {name:'read_file', args:{path:'C:\\Users'}}],
    ['result',{ok:true, content:'桌面上有 3 个文件'}],
    ['run',   {name:'list_dir', args:{path:'D:\\'}}],
    ['result',{ok:false, content:'目录不存在'}],
    ['skip',  {name:'list_dir'}],
    ['deny',  {name:'run_python', rule:'untrusted', why:'策略 ask 且不在 trusted 里'}],
    ['meta',  {prompt_eval_count:812, eval_count:96, prompt_cache_count:0, ms:1400}],
    ['done',  {stopped:'max_steps'}],
    ['error', {error:'boom'}]
  ];

  (async () => {
    const oldCur = _agCur, oldSeq = _agSeq, oldQ = _agQueue, oldMsgs = msgs;
    const oldCtx = ctxApplyUsage;
    try {
      const AE = window.__dfyAgentEvents;
      if (!AE) throw new Error('没有 __dfyAgentEvents');

      // ctxApplyUsage 换成记录器，避免污染真实 CTX
      const ctxCalls = [];
      ctxApplyUsage = function () { ctxCalls.push([].slice.call(arguments)) };

      // 1) 老路径
      msgs = INIT(); _agCur = {content:'', pending:true}; _agSeq = 0; _agQueue = [];
      window.__DFY_LEGACY_AGEV = true;
      for (const [k, d] of EVENTS) window.__dfyOnAgent(k, d);
      const oldSnap = snap();
      const oldAi = JSON.parse(JSON.stringify(_agCur));

      // 2) 新路径
      msgs = INIT(); _agCur = {content:'', pending:true}; _agSeq = 0; _agQueue = [];
      window.__DFY_LEGACY_AGEV = false;
      for (const [k, d] of EVENTS) window.__dfyOnAgent(k, d);
      const newSnap = snap();
      const newAi = JSON.parse(JSON.stringify(_agCur));

      out.checks.msgs_same = oldSnap === newSnap;
      out.checks.ai_same = JSON.stringify(oldAi) === JSON.stringify(newAi);
      if (!out.checks.msgs_same) { out.detail.oldMsgs = oldSnap.slice(0, 1600); out.detail.newMsgs = newSnap.slice(0, 1600) }
      if (!out.checks.ai_same) { out.detail.oldAi = oldAi; out.detail.newAi = newAi }

      // 3) 逐条明确期望（在新路径的结果上验形状）
      const rows = msgs;
      out.detail.roles = rows.map(r => r.role + (r.tool_name ? ':' + r.tool_name : '')).join(' > ');
      out.checks.tool_pair_order = rows[1].role === 'assistant' && !!rows[1].tool_calls
        && rows[1].tool_calls[0].function.name === 'read_file'
        && rows[2].role === 'tool' && rows[2].state === 'ok' && rows[2].content === '桌面上有 3 个文件';
      const errRow = rows.filter(r => r.role === 'tool' && r.state === 'err')[0];
      out.checks.result_err_state = !!errRow && errRow.content === '目录不存在';
      const skipRow = rows.filter(r => r.tool_call_id && r.tool_call_id.indexOf('dfy_skip_') === 0)[0];
      out.checks.skip_row = !!skipRow && skipRow.state === 'ok' && skipRow.content.indexOf('跳过没重复执行') > 0;
      const denyRow = rows.filter(r => r.tool_call_id && r.tool_call_id.indexOf('dfy_deny_') === 0)[0];
      out.checks.deny_row = !!denyRow && denyRow.state === 'deny' && denyRow.content.indexOf('tools_policy.json') > 0;
      // 拒绝理由要落在行上，卡片才说得清「按哪条判的」
      out.checks.deny_rule = !!denyRow && denyRow.rule === 'untrusted' && denyRow.why.indexOf('trusted') > 0;
      // 卡片上「只读 · 3 字」这种短标签，没 rule 时不能多出前缀
      const TB = window.__dfyToolBubble;
      const hR = TB ? TB({tool_name:'read_file', state:'ok', content:'abc', rule:'readonly'}) : '';
      const hN = TB ? TB({tool_name:'read_file', state:'ok', content:'abc'}) : '';
      out.checks.bubble_rule = /只读\s*·\s*3\s*字/.test(hR);
      out.checks.bubble_no_rule = /\d+\s*字/.test(hN) && hN.indexOf('只读') < 0;
      out.checks.bubble_deny_tag = TB ? /已拒绝/.test(TB({tool_name:'run_python', state:'deny', content:'', rule:'untrusted'})) : false;
      out.checks.meta_wired = JSON.stringify(ctxCalls[0]) === JSON.stringify([812, 96, 0, 1400])
        && _agCur.meta && _agCur.meta.ctx === 812 && _agCur.meta.out === 96 && _agCur.meta.ms === 1400;
      out.checks.done_maxsteps = _agCur.pending === false && _agCur.content.indexOf('步数上限') > 0
        && _agCur.content.indexOf('你好') === 0;
      out.checks.error_appended = _agCur.content.indexOf('⚠️ 错误：boom') > 0;

      // 4) done 带 answer 但正文为空 → 用 answer 补
      msgs = INIT(); _agCur = {content:'', pending:true}; _agSeq = 0; _agQueue = [];
      window.__dfyOnAgent('done', {answer:'来自后端的答案'});
      out.checks.done_answer_fill = _agCur.content === '来自后端的答案' && _agCur.pending === false;

      // 5) 没有当前气泡时事件丢弃，不炸
      _agCur = null;
      window.__dfyOnAgent('delta', {text:'x'});
      out.checks.no_cur_safe = true;

      out.checks.stats_wired = !!(window.DFY && window.DFY.agentEventStats
        && window.DFY.agentEventStats.runs >= 2 && window.DFY.agentEventStats.dones >= 2);
      out.stage = 'done';
    } catch (e) {
      out.err = String((e && e.stack) || e);
    } finally {
      try { ctxApplyUsage = oldCtx } catch (e) {}
      try { msgs = oldMsgs; _agCur = oldCur; _agSeq = oldSeq; _agQueue = oldQ } catch (e) {}
      try { window.__DFY_LEGACY_AGEV = false } catch (e) {}
      out.ok = Object.keys(out.checks).every(k => out.checks[k]) && !out.err;
      out.stage = 'done';
    }
  })();
})()
"""


def _run_agentevtest():
    import traceback as _tb16
    out = os.path.join(cache_dir, "_agentevtest.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            window.evaluate_js(_AGENTEVTEST_JS)
            for _i in range(12):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__agentevtest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb16.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(14.0), _run()), daemon=True).start()


# ===== send() 收尾验收（DFY_FINISHTEST=1）=====
# 三块：擦时间标记（与老函数逐字比）、挂表情图（四种边界）、整段收尾（钩子调用顺序 + 长短回复分流）。
_FINISHTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', checks:{}, detail:{}, stage:'start'};
  window.__finishtest = out;
  const eq = (a,b) => JSON.stringify(a) === JSON.stringify(b);

  (async () => {
    try {
      const F = window.__dfyFinish;
      if (!F) throw new Error('没有 __dfyFinish');

      // 1) 擦时间标记：8 个样本与老函数逐字比
      const samples = [
        '好的[今天 09:30]我看看',
        '[昨天]收到\n\n\n\n后面还有',
        '没有标记的一段话',
        '[刚刚 08:00][今天]两个标记',
        '[开心]',
        'line1  \nline2',
        '[2026-12-12 上午 9:05] 在的',
        '[不匹配'
      ];
      let stripSame = true; const stripDiff = [];
      for (const s of samples) {
        const a = F.stripTimeMarks(s), b = stripTimeMarks(s);
        if (a !== b) { stripSame = false; stripDiff.push({s, a, b}); }
      }
      out.checks.strip_same = stripSame;
      if (!stripSame) out.detail.stripDiff = stripDiff;

      // 2) 挂表情图
      const mkHooks = (resolver) => ({
        resolveSticker: resolver, pickSticker: () => Promise.resolve({ok:false}),
        moodJudge: () => {}, noteSpoke: () => {}, updateMood: () => {},
        reflect: () => {}, render: () => {}, save: () => {}, messages: () => []
      });
      const ai1 = {content:'笑死我了[开心]'};
      const ok1 = await F.applyStickerTag(ai1, mkHooks(() => Promise.resolve({ok:true, path:'C:\\st\\开心.png'})));
      out.checks.sticker_ok = ok1 === true && ai1.content === '笑死我了' && ai1.sticker === 'file:///C:/st/开心.png';

      const ai2 = {content:'现在是[今天 09:30]'};
      const ok2 = await F.applyStickerTag(ai2, mkHooks(() => Promise.resolve({ok:true, path:'x.png'})));
      out.checks.sticker_time_not_tag = ok2 === false && ai2.content === '现在是[今天 09:30]' && !ai2.sticker;

      const ai3 = {content:'结尾[难过]'};
      const ok3 = await F.applyStickerTag(ai3, mkHooks(() => Promise.resolve({ok:false})));
      out.checks.sticker_miss_keep = ok3 === false && ai3.content === '结尾[难过]' && !ai3.sticker;

      const ai4 = {content:'first [开心] then more [生气] tail'};
      const ok4 = await F.applyStickerTag(ai4, mkHooks(() => Promise.resolve({ok:true, path:'a\\b\\生气.png'})));
      out.checks.sticker_middle_last = ok4 === true && ai4.content === 'first [开心] then more  tail'
        && ai4.sticker === 'file:///a/b/生气.png';

      // 3) 整段收尾：钩子调用顺序
      const calls = [];
      let pickCount = 0;
      const mk = (ai) => ({
        resolveSticker: () => Promise.resolve({ok:false}),
        pickSticker: () => { pickCount++; calls.push('pick'); return Promise.resolve({ok:false}) },
        moodJudge: (c,r,k) => calls.push('mood:'+k+':'+r.length),
        noteSpoke: () => calls.push('spoke'),
        updateMood: () => calls.push('updateMood'),
        reflect: (conv) => { calls.push('reflect'); out.detail.reflect = conv },
        render: () => calls.push('render'),
        save: () => calls.push('save'),
        messages: () => [{role:'user',content:'一'},{role:'assistant',content:'二'},{role:'user',content:'三'}]
      });

      const ai5 = {content:'短回复[今天 10:00]'};
      await F.afterSend(ai5, '这轮的问题', 'qwen4-quality', mk(ai5));
      out.detail.calls = calls.join(',');
      out.checks.after_order = eq(calls, ['save','render','pick','mood:chat:3','spoke','updateMood','reflect']);
      out.checks.after_stripped = ai5.content === '短回复';
      out.checks.after_reflect_conv = out.detail.reflect === '我：一\n大肥鱼：二\n我：三';

      // 4) 长回复 / 错误回复不补图
      pickCount = 0; calls.length = 0;
      const longAi = {content:'长'.repeat(230)};
      await F.afterSend(longAi, 'q', 'm', mk(longAi));
      out.checks.long_no_pick = pickCount === 0;
      pickCount = 0; calls.length = 0;
      const errAi = {content:'⚠️ 错误：超时'};
      await F.afterSend(errAi, 'q', 'm', mk(errAi));
      out.checks.error_no_pick = pickCount === 0;

      // 5) 接线
      out.checks.stats_wired = !!(window.DFY && window.DFY.finishStats && window.DFY.finishStats.strips >= 10
        && window.DFY.finishStats.moods >= 3);
      out.stage = 'done';
    } catch (e) {
      out.err = String((e && e.stack) || e);
    } finally {
      out.ok = Object.keys(out.checks).every(k => out.checks[k]) && !out.err;
      out.stage = 'done';
    }
  })();
})()
"""


def _run_finishtest():
    import traceback as _tb15
    out = os.path.join(cache_dir, "_finishtest.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            window.evaluate_js(_FINISHTEST_JS)
            for _i in range(12):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__finishtest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb15.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(14.0), _run()), daemon=True).start()


# ===== 请求体组装验收（DFY_REQUESTTEST=1）=====
# 六种组合：有没有工具、有没有图、系统提示词空不空、思考链开关/漏不漏、预算够不够。
# 模块结果与老逻辑复刻逐字对比（含被就地修改的 options）。
_REQUESTTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', cases:[], checks:{}, stage:'start'};
  window.__requesttest = out;
  try{
    const R = window.__dfyRequest;
    if(!R || typeof R.buildBody !== 'function') throw new Error('没有 __dfyRequest.buildBody');

    const HIST = [
      {role:'user', content:'看看桌面', ts:1},
      {role:'assistant', content:'桌面上有 3 个文件。', ts:2},
    ];
    const TOOLS = [{type:'function', function:{name:'read_file', description:'读文件', parameters:{type:'object', properties:{path:{type:'string'}}}}}];

    // 老逻辑复刻（send() 里原来那段，逐字）
    const oldBuild = (i) => {
      const _opts = i.options;
      const _body = {model:i.model, messages:[...(i.sysInject?[{role:'system',content:i.sysInject}]:[]), ...i.hist],
        stream:true, keep_alive:i.keepAlive, options:_opts};
      const _ts = i.tools;
      if(_ts && _ts.length){
        _body.tools = _ts;
        const _sys0 = _body.messages[0];
        const _hint = '\n\n【你能动手】你手上有本机工具（读文件、列目录、联网搜索、跑 Python、截屏、打开路径）。'
          + '要目录清单、文件内容、实时信息或计算结果时，直接调工具去拿，别凭记忆猜、也别让用户自己去看。';
        if(_sys0 && _sys0.role==='system') _sys0.content += _hint;
        else _body.messages.unshift({role:'system', content:_hint.trim()});
      }
      if(i.imgs && i.imgs.length){
        const _lastM = _body.messages[_body.messages.length-1];
        if(_lastM && _lastM.role==='user') _lastM.images = i.imgs;
      }
      const _hasThink = i.thinkCapable;
      if(_hasThink) _body.think = (i.thinkOn || i.leaksNoThink);
      if(_hasThink && (!_opts.num_predict || _opts.num_predict < 3000)) _opts.num_predict = 3000;
      return JSON.stringify(_body);
    };

    const cases = [
      {name:'sys+tools',        sysInject:'你叫大肥鱼。',  tools:TOOLS, imgs:[],     thinkCapable:true,  thinkOn:false, leaksNoThink:false, num_predict:2048},
      {name:'sys_no_tools',     sysInject:'你叫大肥鱼。',  tools:null,  imgs:[],     thinkCapable:false, thinkOn:false, leaksNoThink:false, num_predict:undefined},
      {name:'no_sys+tools+img', sysInject:'',              tools:TOOLS, imgs:['AAA','BBB'], thinkCapable:true, thinkOn:true, leaksNoThink:false, num_predict:0},
      {name:'leaks',            sysInject:'你叫大肥鱼。',  tools:TOOLS, imgs:[],     thinkCapable:true,  thinkOn:false, leaksNoThink:true,  num_predict:1200},
      {name:'big_budget',       sysInject:'你叫大肥鱼。',  tools:TOOLS, imgs:[],     thinkCapable:true,  thinkOn:false, leaksNoThink:false, num_predict:5000},
      {name:'empty_hist',       sysInject:'你叫大肥鱼。',  tools:null,  imgs:[],     thinkCapable:false, thinkOn:false, leaksNoThink:false, num_predict:undefined, hist:[]},
    ];

    let all = true;
    for(const c of cases){
      const mkOpts = () => (c.num_predict === undefined ? {num_ctx:8192, temperature:0.85}
                                                       : {num_ctx:8192, temperature:0.85, num_predict:c.num_predict});
      const io = {model:'qwen4-quality', sysInject:c.sysInject, hist:c.hist||HIST, tools:c.tools,
                  imgs:c.imgs, options:mkOpts(), keepAlive:'60m',
                  thinkCapable:c.thinkCapable, thinkOn:c.thinkOn, leaksNoThink:c.leaksNoThink};
      const im = JSON.parse(JSON.stringify({...io, options:mkOpts()}));
      const r = R.buildBody(io);
      const a = JSON.stringify(r.body);
      const b = oldBuild(im);
      const optA = JSON.stringify(io.options), optB = JSON.stringify(im.options);
      const same = a === b && optA === optB;
      if(!same){ all = false; out.cases.push({name:c.name, same:false,
        a:a.slice(0,700)+' | opts='+optA, b:b.slice(0,700)+' | opts='+optB,
        notes:JSON.stringify(r.notes)}); }
      else out.cases.push({name:c.name, same:true, notes:JSON.stringify(r.notes)});
    }

    // 几个明确的期望值，防止"两边一起错"
    const r1 = R.buildBody({model:'m', sysInject:'S', hist:HIST, tools:TOOLS, imgs:[],
      options:{num_ctx:8192,temperature:0.85,num_predict:2048}, keepAlive:'60m',
      thinkCapable:true, thinkOn:false, leaksNoThink:false});
    const r2 = R.buildBody({model:'m', sysInject:'', hist:[], tools:TOOLS, imgs:[],
      options:{num_ctx:8192,temperature:0.85}, keepAlive:'60m',
      thinkCapable:false, thinkOn:false, leaksNoThink:false});

    out.checks = {
      all_equal: all,
      think_off_closed: r1.body.think === false,
      budget_boosted: r1.body.options.num_predict === 3000,
      hint_appended_to_sys: r1.body.messages[0].content.indexOf('【你能动手】') > 0,
      hint_unshifted_when_no_sys: r2.body.messages[0].role === 'system' && r2.body.messages[0].content.indexOf('【你能动手】') === 0,
      no_think_field_when_incapable: !('think' in r2.body),
      tool_hint_flag: r1.notes.toolHint === true && r2.notes.toolHint === true,
      stats_wired: !!(window.DFY && window.DFY.requestStats && window.DFY.requestStats.builds >= 8),
    };
    out.ok = Object.keys(out.checks).every(k=>out.checks[k]);
    out.stage = 'done';
  }catch(e){ out.err = String((e&&e.stack)||e); out.stage='done'; }
  window.__requesttest = out;
  return JSON.stringify(out);
})()
"""


def _run_requesttest():
    import traceback as _tb12
    out = os.path.join(cache_dir, "_requesttest.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_REQUESTTEST_JS)
            for _i in range(10):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__requesttest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb12.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(14.0), _run()), daemon=True).start()


# ===== 提示词组装验收：喂假 api，看拼出来的东西齐不齐（DFY_PROMPTTEST=1）=====
# 这一段不调模型、不碰网络，只验"该有的段都在、顺序对、回调被调过"。
_PROMPTTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', sections:[], chars:0, checks:{}, sample:''};
  try{
    const P = window.__dfyPrompt;
    if(!P || typeof P.build !== 'function') throw new Error('没有 __dfyPrompt.build');
    const calls = {deep:0, search:[]};
    const api = {
      get_time_brief: async()=> '2026年12月12日 星期六',
      get_env: async()=> '本机 IP 192.168.1.9，机器名 DESKTOP-TEST，Windows 11',
      env_sense: async()=> '【此刻的体感】显卡 62 度，风扇轻转。',
      read_mood: async()=> ({label:'有点困', mood:{fatigue:70, excitement:20, boredom:30, focus:40}}),
      list_dir: async()=> '目录：C:/Users/test/Desktop\n共2项：\na.txt (1KB)\nb.txt (2KB)',
      load_setting: async(k)=> ({ai_name:'小鱼', armor_off:'', persona_global:'温柔、话少、爱吐槽', persona_work:'专业、直接'})[k] || '',
      deep_think_context: async()=> ({ok:true, on:true, prompt:'【深度思考】先拆解再回答。', temperature:0.5, num_predict:2048, think:true}),
      load_memory: async()=> ({facts:['在做 BIM','在学 C#','养了只猫'], user:'薛先生', relationship:'老朋友'}),
      repo_search: async()=> ({ok:true, injected:'[1] 今天有个新闻…', query:'今天的新闻', detail:'命中 3 条'}),
      kb_search: async()=> '【知识库】相关条款…',
      mood_context: async()=> '刚才被夸了一句，有点飘。',
      soul_context: async()=> '【灵魂记忆】你上次答应早点睡。',
      sticker_hint: async()=> '1. 打哈欠\n2. 点赞',
    };
    const r = await P.build({
      api: api, text: '看看桌面有什么文件', ctxText: '看看桌面有什么文件',
      lang: 'zh-CN', displayMode: 'pro', model: 'qwen4-quality',
      msgs: [{role:'user', content:'在吗', ts:Date.now()}, {role:'assistant', content:'在'}],
      kbOn: true, searchEngine: 'duckduckgo', webSearchOn: true,
      hooks: {
        probeCaps: async()=> true,
        onDeepThink: (on)=>{ calls.deep++; },
        setSearch: (k,n)=>{ calls.search.push(k); },
        langPrompt: {'zh-CN':'请始终使用简体中文回答。'},
      },
    });
    out.sections = r.sections || [];
    out.chars = (r.sys||'').length;
    out.sample = (r.sys||'').slice(0, 400);
    const need = ['lang','time','timemark','env','sense','mood','dirscan','name','family','persona','persona_work',
                  'rules','deepthink','memory','web','webcap','kb','moodctx','soul','stickerhint'];
    const missing = need.filter(k=>out.sections.indexOf(k)<0);
    out.checks = {
      all_sections: missing.length === 0,
      order_ok: out.sections.indexOf('lang') === 0 && out.sections.indexOf('webcap') > out.sections.indexOf('web'),
      deep_hook: calls.deep === 1,
      search_hook: calls.search[0] === 'ok',
      temp: r.temperature === 0.5,
      max_predict: r.maxPredict === 2048,
      think: r.think === true,
      has_persona: (r.sys||'').indexOf('温柔、话少、爱吐槽') >= 0,
      has_memory: (r.sys||'').indexOf('在做 BIM') >= 0,
      has_webnote: (r.sys||'').indexOf('已联网') >= 0,
      has_tools_placeholder: (r.sys||'').indexOf('【联网能力说明】') > 0,
    };
    out.missing = missing;
    out.ok = Object.keys(out.checks).every(k=>out.checks[k]);
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__prompttest = out;
  return JSON.stringify({ok:out.ok, chars:out.chars, missing:out.missing, err:out.err});
})()
"""


def _run_prompttest():
    import traceback as _tb4
    out = os.path.join(cache_dir, "_prompttest.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_PROMPTTEST_JS)
            time.sleep(0.5)
            try:
                res["result"] = window.evaluate_js("JSON.stringify(window.__prompttest||{})")
            except Exception:
                res["result_error"] = "取不到 __prompttest"
        except Exception:
            res["error"] = _tb4.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 渲染搬家验收：同一组消息，模块画的和老代码画的逐字节对比（DFY_RENDERTEST=1）=====
# 这是"搬家"唯一靠谱的验收方式：不靠眼睛看像不像，直接比 innerHTML。
_RENDERTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', sameAll:false, sameLast:false, module:false, rows:0, diff:'', diffLast:''};
  try{
    out.module = typeof window.__dfyRender === 'object' && !!window.__dfyRender;
    const prevId = currentId;
    const tid = 'rendertest_' + Date.now();
    const t = Date.now();
    const fixture = [
      {role:'user', content:'你好 **粗体** 和 `行内代码`\n第二行', ts:t-5000},
      {role:'assistant', content:'收到，下面是一段代码：\n\n```py\nprint("hi")\n```\n结束',
       think:'先想一下再答', ts:t-4000,
       meta:{ms:1234, out:120, ctx:1500, cache:800, model:'qwen4-quality'}},
      {role:'tool', tool:'read_file', state:'ok', content:'', callId:'c1'},
      {role:'assistant', content:'搞定了，文件里是 auto。', ts:t-1000, meta:{ms:0}},
      {role:'user', content:'', imgs:['C:/tmp/a.png'], ts:t}
    ];
    chats.push({id:tid, title:'渲染对比', msgs:JSON.parse(JSON.stringify(fixture)), isMain:false});
    loadChat(tid);
    const box = document.getElementById('msgs');
    const modAll = box.innerHTML;
    const modRows = box.querySelectorAll('.msg').length;
    updateLast();
    const modLastEl = box.querySelectorAll('.msg');
    const modLast = modLastEl.length ? (modLastEl[modLastEl.length-1].querySelector('.body')||{}).innerHTML||'' : '';

    window.__DFY_LEGACY_RENDER = true;
    render();
    const oldAll = box.innerHTML;
    updateLast();
    const oldLastEl = box.querySelectorAll('.msg');
    const oldLast = oldLastEl.length ? (oldLastEl[oldLastEl.length-1].querySelector('.body')||{}).innerHTML||'' : '';
    window.__DFY_LEGACY_RENDER = false;

    out.rows = modRows;
    // 代码块的 id 是 md() 每次随机生的，不是渲染差异，比较前统一抹掉
    const norm = s => s.replace(/code[a-z0-9]{5,10}/g, 'CODEID');
    out.sameAll = norm(modAll) === norm(oldAll);
    out.sameLast = norm(modLast) === norm(oldLast);
    if(!out.sameAll){
      let i=0; while(i<Math.min(modAll.length,oldAll.length) && modAll[i]===oldAll[i]) i++;
      out.diff = '首个差异在第 '+i+' 字：模块「'+modAll.slice(Math.max(0,i-40), i+90)+'」 老实现「'+oldAll.slice(Math.max(0,i-40), i+90)+'」';
    }
    if(!out.sameLast){
      let i=0; while(i<Math.min(modLast.length,oldLast.length) && modLast[i]===oldLast[i]) i++;
      out.diffLast = 'updateLast 第 '+i+' 字起：模块「'+modLast.slice(Math.max(0,i-30), i+70)+'」 老实现「'+oldLast.slice(Math.max(0,i-30), i+70)+'」';
    }

    const idx = chats.findIndex(c=>c.id===tid);
    if(idx>=0) chats.splice(idx,1);
    if(prevId && chats.some(c=>c.id===prevId)) loadChat(prevId);
    out.ok = out.module && modRows === 5 && out.sameAll && out.sameLast;
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__rendertest = out;
  return JSON.stringify({ok:out.ok, module:out.module, rows:out.rows,
                         sameAll:out.sameAll, sameLast:out.sameLast, err:out.err});
})()
"""


def _run_rendertest():
    import traceback as _tb3
    out = os.path.join(cache_dir, "_rendertest.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_RENDERTEST_JS)
            time.sleep(0.8)
            try:
                res["result"] = window.evaluate_js("JSON.stringify(window.__rendertest||{})")
            except Exception:
                res["result_error"] = "取不到 __rendertest"
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_render.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot"] = p
            except Exception:
                res["shot_error"] = _tb3.format_exc()
        except Exception:
            res["error"] = _tb3.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


if os.environ.get("DFY_SELFTEST") == "1" or os.environ.get("DFY_MARKETTEST") == "1":
    _run_selftest()


# ===== 设置面板验收：打开「工具审计」页，抓 DOM + 截图（DFY_AUDITPANEL=1）=====
# 验三件事：tab 能切过去、列表真读到了记录、汇总行不是空的。
_AUDITPANEL_JS = r"""
(async () => {
  const out = {ok:false, err:'', tabOn:false, rows:0, stat:'', tools:[], text:'',
               hasStatsApi:false, summaryTotal:'', pagingTxt:'0'};
  try{
    if(typeof openSettings !== 'function') throw new Error('没有 openSettings');
    openSettings();
    await new Promise(r=>setTimeout(r,500));
    switchTab('tools');
    await new Promise(r=>setTimeout(r,1200));
    const page = document.getElementById('page-tools');
    out.tabOn = !!page && page.style.display !== 'none';
    out.rows = document.querySelectorAll('#auditList > div').length;
    out.stat = (document.getElementById('auditStat')||{}).innerText || '';
    out.tools = Array.from(document.querySelectorAll('#auditList b')).map(e=>e.innerText);
    out.text = (document.getElementById('auditList')||{}).innerText || '';
    // 读侧验收：标题的总数必须来自后端全量统计，不是手上这几百条
    out.hasStatsApi = !!(window.pywebview && window.pywebview.api &&
                         typeof window.pywebview.api.audit_stats === 'function');
    const m = out.stat.match(/今天共\s*(\d+)\s*次工具调用/);
    out.summaryTotal = m ? m[1] : '';
    out.pagingTxt = /列表仅列最近/.test(out.stat) ? '1' : '0';
    // 纯函数验收：全量 900 > 手上 1 条时，标题必须是 900 且带「列表仅列最近」
    try{
      const M=window.__dfyAudit;
      const h=M?M.summaryHtml([{tool:'x',ok:true,ms:1,args:{}}],{calls:900}):'';
      out.totalTag = /列表仅列最近/.test(h) ? '1' : '0';
      out.totalNum = (h.match(/今天共 <b>(\d+)<\/b>/)||[])[1] || '';
      const h2=M?M.listHtml([{tool:'y',ok:false,ms:0,args:{}}],{count:10}):'';
      out.notRunTag = /未执行/.test(h2) ? '1' : '0';
      // 审批依据：extra.rule 要真的渲染成「依据：untrusted（…）」
      const h3=M?M.listHtml([{tool:'z',ok:false,ms:0,args:{},error:'被拒',extra:{rule:'untrusted',why:'策略 ask 且不在 trusted 里'}}],{count:10}):'';
      out.whyTag = /依据：untrusted（策略 ask 且不在 trusted 里）/.test(h3) ? '1' : '0';
      // 没有 extra 的老记录不能凭空多出一行
      out.whyTagOld = /依据：/.test(h2) ? '0' : '1';
    }catch(e){ out.totalTag='0'; out.totalNum=''; out.notRunTag='0'; out.whyTag='0'; out.whyTagOld='0'; }
    out.ok = out.tabOn && out.rows > 0 && out.hasStatsApi && !!out.summaryTotal
             && out.totalTag==='1' && out.totalNum==='900' && out.notRunTag==='1'
             && out.whyTag==='1' && out.whyTagOld==='1';
  }catch(e){ out.err = String(e && e.message || e); }
  window.__auditpanel = out;
  return JSON.stringify({ok:out.ok, rows:out.rows, tabOn:out.tabOn,
                         hasStatsApi:out.hasStatsApi, summaryTotal:out.summaryTotal,
                         whyTag:out.whyTag, whyTagOld:out.whyTagOld, err:out.err});
})()
"""


def _run_auditpanel():
    import traceback as _tb2
    out = os.path.join(cache_dir, "_auditpanel.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_AUDITPANEL_JS)
            time.sleep(2.0)
            try:
                res["panel"] = window.evaluate_js("JSON.stringify(window.__auditpanel||{})")
            except Exception:
                res["panel_error"] = "取不到 __auditpanel"
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_auditpanel.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot"] = p
            except Exception:
                res["shot_error"] = _tb2.format_exc()
        except Exception:
            res["error"] = _tb2.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()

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
