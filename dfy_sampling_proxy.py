"""工作区专用的采样中转：11437 → 8090，补上 DSH 内核不给的采样参数。

为什么要有这个进程：DSH 的 llm-pi-ai 只在调用方传 temperature 时才转发，
而 agent-loop 从来不传（内核里 LlmCallConfig.temperature 有字段、无赋值点），
于是工作区的请求全靠服务端默认。主对话的温度由前端控制，工作区没人管，
表现是干活时也带着聊天的发散度。

做法：只给「缺省时才填」，不覆盖调用方显式传的值；
主对话走 11435 直连 8090，不经过这里，互不影响。
参数放 <DFY_DATA_DIR>/sampling.json，改完重启中转即可（不用动 DSH 内核）。
"""

import http.client
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UP_HOST = "127.0.0.1"
UP_PORT = 8090
LISTEN = ("127.0.0.1", 11437)

DEFAULTS = {
    "note": "工作区（DSH）请求缺省时补的采样参数。只填空值，不覆盖调用方。",
    "temperature": 0.35,
    "top_p": 0.9,
}

_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
        "te", "trailer", "transfer-encoding", "upgrade", "content-length", "host"}


def _cfg_path():
    return os.path.join(os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu\data", "sampling.json")


def _cfg():
    p = _cfg_path()
    c = dict(DEFAULTS)
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f) or {}
        for k in ("temperature", "top_p"):
            if isinstance(d.get(k), (int, float)):
                c[k] = float(d[k])
    except Exception:
        pass
    return c


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "dfy-sampling"

    def log_message(self, fmt, *args):
        pass          # 不往 stderr 刷每一条请求

    def _relay(self, method):
        try:
            n = int(self.headers.get("content-length") or 0)
        except Exception:
            n = 0
        body = self.rfile.read(n) if n > 0 else None
        ctype = self.headers.get("content-type") or ""
        if body and "json" in ctype.lower():
            body = self._patch(body)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in _HOP}
        conn = http.client.HTTPConnection(UP_HOST, UP_PORT, timeout=900)
        try:
            conn.request(method, self.path, body, headers)
            r = conn.getresponse()
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() in ("transfer-encoding", "content-length", "connection"):
                    continue
                self.send_header(k, v)
            # 不带长度、改成 close 收尾：流式 token 能立刻到客户端，不用缓存整段
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                chunk = r.read(4096)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass          # 客户端主动断开（用户点停止），不算错误
        except Exception:
            try:
                self.send_error(502)
            except Exception:
                pass
        finally:
            try:
                conn.close()
            except Exception:
                pass
            self.close_connection = True

    def _patch(self, raw):
        try:
            d = json.loads(raw.decode("utf-8"))
            if not isinstance(d, dict):
                return raw
            c = _cfg()
            changed = False
            if d.get("temperature") is None and "temperature" in c:
                d["temperature"] = c["temperature"]
                changed = True
            if d.get("top_p") is None and "top_p" in c:
                d["top_p"] = c["top_p"]
                changed = True
            if not changed:
                return raw
            _log({"path": self.path, "temp": d.get("temperature"), "top_p": d.get("top_p")})
            return json.dumps(d, ensure_ascii=False).encode("utf-8")
        except Exception:
            return raw

    def do_POST(self):
        self._relay("POST")

    def do_GET(self):
        self._relay("GET")


def _log(rec):
    try:
        p = os.path.join(os.environ.get("DFY_CACHE_DIR") or r"G:\dafeiyu\cache", "sampling.log")
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def port_up(port=LISTEN[1], timeout=0.3):
    import socket
    s = socket.socket()
    s.settimeout(timeout)
    try:
        return s.connect_ex(("127.0.0.1", int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def ensure(log_dir=None):
    """已在监听就返回 False；否则后台起线程，返回 True。"""
    # 第一次跑落一份默认配置，用户想调直接改这个文件
    try:
        p = _cfg_path()
        if not os.path.exists(p):
            d = os.path.dirname(p)
            if d:
                os.makedirs(d, exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                json.dump(DEFAULTS, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    if port_up():
        return False
    srv = ThreadingHTTPServer(LISTEN, _Handler)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.3},
                         daemon=True, name="sampling-proxy")
    t.start()
    return True


if __name__ == "__main__":
    print("listening:", ensure())
    import time
    while True:
        time.sleep(3600)