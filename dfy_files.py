# -*- coding: utf-8 -*-
"""
大肥鱼 · 本机媒体文件桥

背景：为了 DSH iframe 授权，界面走 http://127.0.0.1:<port> 起源（不是 file://）。
Chromium/WebView2 出于安全策略，会拦截 http 页面里的 file:// 图片/音视频，
表现为表情面板、聊天气泡、截图、头像全部裂图（后端文件其实都在）。

本模块在回环起一个**只读媒体服务**，并由前端注入层把 file:/// 地址改写成
http://127.0.0.1:<port>/f?token=...&p=... 。

安全边界：
  · 只绑定 127.0.0.1，不监听局域网；
  · 每次启动生成随机 token，前端页面注入后才知道；
  · 只允许媒体类扩展名（图片/音视频），不返回 .py/.json/.txt/.key 等；
  · 仅 GET/HEAD，不提供列目录、上传、删除；
  · 校验 Host 为回环，缓解 DNS rebinding。
"""
import os
import json
import secrets
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 只放行浏览器会当媒体加载的类型；其余一律 403，避免变成任意文件读取。
MEDIA_EXT = {
    ".gif", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".ico", ".svg", ".avif",
    ".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac",
    ".mp4", ".webm", ".mov", ".m4v",
}

_STATE = {"httpd": None, "port": 0, "token": "", "base": ""}
_LOCK = threading.Lock()


def _is_loopback_host(host):
    if not host:
        return False
    h = host.split(":")[0].strip().lower()
    # 去掉可能的方括号（IPv6）
    h = h.strip("[]")
    return h in ("127.0.0.1", "localhost", "::1")


class _Handler(BaseHTTPRequestHandler):
    server_version = "DfyMedia/1.0"

    def log_message(self, fmt, *args):  # pythonw 无控制台，静默
        return

    def _deny(self, code, msg="forbidden"):
        try:
            body = msg.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except Exception:
            pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        self._serve(head=True)

    def do_GET(self):
        self._serve(head=False)

    def _serve(self, head=False):
        try:
            if not _is_loopback_host(self.headers.get("Host", "")):
                return self._deny(403, "bad host")

            parsed = urllib.parse.urlparse(self.path)
            if parsed.path not in ("/f", "/dfy/file"):
                return self._deny(404, "not found")

            qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            token = (qs.get("token") or [""])[0]
            if not token or not secrets.compare_digest(token, _STATE["token"]):
                return self._deny(403, "bad token")

            raw = (qs.get("p") or [""])[0]
            if not raw:
                return self._deny(400, "missing p")

            # query 已由 parse_qs 解码；规范化后再做扩展名校验。
            path = os.path.realpath(raw)
            ext = os.path.splitext(path)[1].lower()
            if ext not in MEDIA_EXT:
                return self._deny(403, "type not allowed")
            if not os.path.isfile(path):
                return self._deny(404, "file not found")

            try:
                size = os.path.getsize(path)
            except OSError:
                return self._deny(404, "stat failed")

            ctype = _guess_type(ext)
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            # 表情按 hash 命名、不可变，可长缓存；其他媒体保守 1 小时。
            self.send_header("Cache-Control", "public, max-age=3600")
            self.send_header("Accept-Ranges", "bytes")
            self._cors()
            self.end_headers()

            if head:
                return

            with open(path, "rb") as f:
                # 大视频/音频分块拷贝，避免一次性读进内存。
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        break
        except Exception:
            # 任何未预期错误都不要让线程崩；连接级错误忽略。
            try:
                self._deny(500, "server error")
            except Exception:
                pass


def _guess_type(ext):
    table = {
        ".gif": "image/gif", ".png": "image/png", ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg", ".webp": "image/webp", ".bmp": "image/bmp",
        ".ico": "image/x-icon", ".svg": "image/svg+xml", ".avif": "image/avif",
        ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4",
        ".ogg": "audio/ogg", ".aac": "audio/aac", ".flac": "audio/flac",
        ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
        ".m4v": "video/mp4",
    }
    return table.get(ext, "application/octet-stream")


def start_server(port=19398):
    """幂等启动；返回 (base_url, token)。端口被占则让系统分配。"""
    with _LOCK:
        if _STATE["httpd"] is not None:
            return _STATE["base"], _STATE["token"]

        token = secrets.token_urlsafe(24)
        httpd = None
        for candidate in ([port, 0] if port else [0]):
            try:
                httpd = ThreadingHTTPServer(("127.0.0.1", candidate), _Handler)
                break
            except OSError:
                continue
        if httpd is None:
            # 最后兜底：随机端口
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)

        actual = httpd.server_address[1]
        _Handler.token = token
        t = threading.Thread(target=httpd.serve_forever, name="dfy-media", daemon=True)
        t.start()

        base = "http://127.0.0.1:%d/f" % actual
        _STATE.update(httpd=httpd, port=actual, token=token, base=base)
        return base, token


def bridge_js(base=None, token=None):
    """返回要注入页面的兼容层 JS（配置 + 静态改写器）。"""
    base = base or _STATE["base"]
    token = token or _STATE["token"]
    here = os.path.dirname(os.path.abspath(__file__))
    js_path = os.path.join(here, "dfy-filebridge.js")
    try:
        with open(js_path, "r", encoding="utf-8") as f:
            body = f.read()
    except OSError:
        body = ""
    cfg = json.dumps({"base": base, "token": token}, ensure_ascii=False)
    return "window.__DFY_FILE_CFG=%s;\n%s" % (cfg, body)
