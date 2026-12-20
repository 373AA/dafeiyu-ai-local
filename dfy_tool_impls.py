# -*- coding: utf-8 -*-
"""大肥鱼 v2 纯工具实现（阶段 2a 从 大肥鱼AI.py 机械搬运）。

约束：函数名、签名、参数默认值、返回结构与主程序原实现完全一致；
本模块只做原样搬运，不含新逻辑。主程序通过
`from dfy_tool_impls import ...` 保留同名兼容入口。
"""
import ctypes
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request

import dfy_paths as _paths

base = os.path.dirname(os.path.abspath(__file__))
cache_dir = _paths.ensure(_paths.cache_dir())
os.makedirs(cache_dir, exist_ok=True)


# ---- 文件读写 / 目录 / 打开路径 ----
def _novel_note(total: int, path: str) -> str:
    """read_file 只回 8000 字，长文档要在最前面说清楚「后面还有多少、整本怎么处理」。"""
    if total <= 8000:
        return ""
    return ("【这文件共 %d 字，下面只给前 8000 字。整本要处理（比如小说转角色卡）请直接\n"
            "skill_run(id=\"novel-rolecard\", task=\"%s 做成 10 张角色卡\")；\n"
            "要看别处用 run_python 按关键字分段读。】\n\n" % (total, path))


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
            # 小说 TXT 大量是 GBK/GB18030，按 utf-8 硬读会满屏乱码（模型只能说「内容看不懂」）
            with open(path, "rb") as f:
                raw = f.read()
            try:
                import dfy_rolecard as _rc
                text = _rc._decode_bytes(raw)
            except Exception:
                text = raw.decode("utf-8", "ignore")
            return {"name": os.path.basename(path), "text": _novel_note(len(text), path) + text[:8000]}
        elif ext in (".epub", ".docx"):
            # EPUB/DOCX 是 zip 二进制，以前这里只回「[不支持 .epub]」，模型于是说「我看不到文件」
            try:
                import dfy_rolecard as _rc
                got = _rc.load_novel(path)
                text = _rc.clean_text(got.get("text") or "")
                return {"name": os.path.basename(path),
                        "text": _novel_note(len(text), path) + text[:8000]}
            except Exception as e:
                return {"name": os.path.basename(path), "text": "[EPUB/DOCX 解包失败: %s]" % e}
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


def open_folder(path=None):
    try:
        if not path:
            path = base
        os.startfile(path)
        return "ok"
    except Exception as e:
        return str(e)


def dshwork_open_file(path):
    """打开 present 交付的文件（用系统默认程序）。"""
    p = str(path or "").strip().strip('"').strip("'")
    if not p:
        return {"ok": False, "error": "路径为空"}
    if not os.path.exists(p):
        return {"ok": False, "error": "文件不存在：%s" % p}
    try:
        os.startfile(p)
        return {"ok": True, "path": p}
    except Exception as e:
        return {"ok": False, "error": str(e)}



# ---- 受限 Python 执行 ----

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



# ---- 联网搜索 ----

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



# ---- 截图 ----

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



# ---- 剪贴板 ----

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
