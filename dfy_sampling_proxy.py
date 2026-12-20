"""工作区专用的采样中转：11437 → 8090，补上 DSH 内核不给的采样参数。

为什么要有这个进程：DSH 的 llm-pi-ai 只在调用方传 temperature 时才转发，
而 agent-loop 从来不传（内核里 LlmCallConfig.temperature 有字段、无赋值点），
于是工作区的请求全靠服务端默认。主对话的温度由前端控制，工作区没人管，
表现是干活时也带着聊天的发散度。

做法：只给「缺省时才填」，不覆盖调用方显式传的值；
主对话走 11435 直连 8090，不经过这里，互不影响。

参数放 <DFY_DATA_DIR>/sampling.json，四档温度都可以在设置页里改：
  work     工作区（DSH）   —— 这里用
  chat     主对话闲聊      —— 前端读
  realtime 联网/知识问答   —— 前端读
  create   创作            —— 前端读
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
    "note": "四档采样温度。work 由 11437 中转使用，chat/realtime/create 由前端提示词模块使用。保存后下一句生效（中转每次请求现读文件）。",
    "work": 0.35,
    "chat": 0.85,
    "realtime": 0.55,
    "create": 0.95,
    "top_p": 0.9,
    # 类脑三期：自适应推理预算——调用方没显式给 reasoning_effort/budget 时，按难度注入低/中/高三档
    "adaptive_budget": True,
    "budget_low": 512,
    "budget_medium": 2048,
    "budget_high": 6144,
}

_KEYS = ("work", "chat", "realtime", "create", "top_p")

_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
        "te", "trailer", "transfer-encoding", "upgrade", "content-length", "host"}


def _cfg_path():
    return os.path.join(os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu_v2\data", "sampling.json")


def load_all():
    """给设置页/前端用：完整四档 + top_p，缺的用默认补。"""
    c = dict(DEFAULTS)
    try:
        with open(_cfg_path(), "r", encoding="utf-8-sig") as f:
            d = json.load(f) or {}
        for k in _KEYS:
            if isinstance(d.get(k), (int, float)):
                c[k] = float(d[k])
        # 老格式只有一个 temperature（当初只给工作区用）
        if isinstance(d.get("temperature"), (int, float)) and not isinstance(d.get("work"), (int, float)):
            c["work"] = float(d["temperature"])
        if "adaptive_budget" in d:
            c["adaptive_budget"] = bool(d.get("adaptive_budget"))
        for k in ("budget_low", "budget_medium", "budget_high"):
            if isinstance(d.get(k), (int, float)):
                c[k] = int(max(128, min(32768, int(d[k]))))
    except Exception:
        pass
    return c


def save_all(d):
    """四档温度 + top_p（夹在 0~2 / 0~1）；类脑三期的 adaptive_budget 开关与三档预算也可改（不传则保留原值）。"""
    d = d if isinstance(d, dict) else {}
    cur = load_all()
    try:
        for k in _KEYS:
            if k not in d:
                continue
            try:
                v = float(d[k])
            except Exception:
                continue
            if k == "top_p":
                cur[k] = max(0.05, min(1.0, v))
            else:
                cur[k] = max(0.0, min(2.0, v))
        if "adaptive_budget" in d:
            cur["adaptive_budget"] = bool(d.get("adaptive_budget"))
        for bk in ("budget_low", "budget_medium", "budget_high"):
            if bk in d:
                try:
                    cur[bk] = int(max(128, min(32768, int(d[bk]))))
                except Exception:
                    pass
        p = _cfg_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
        return {"ok": True, "cfg": cur}
    except Exception as e:
        return {"ok": False, "error": str(e), "cfg": cur}


def _cfg():
    c = load_all()
    return {"work": c.get("work"), "top_p": c.get("top_p")}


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
            c = load_all()
            changed = False
            if d.get("temperature") is None and c.get("work") is not None:
                d["temperature"] = c["work"]
                changed = True
            if d.get("top_p") is None and c.get("top_p") is not None:
                d["top_p"] = c["top_p"]
                changed = True
            # 类脑三期：自适应推理预算（只在调用方完全没表达思考意图时注入，显式值一律不覆盖）
            bg = None
            if c.get("adaptive_budget", True):
                ctk = d.get("chat_template_kwargs") if isinstance(d.get("chat_template_kwargs"), dict) else {}
                explicit = any(k in d and d.get(k) is not None for k in (
                    "reasoning_effort", "reasoning_budget_tokens", "thinking_budget_tokens",
                    "reasoning_budget", "enable_thinking", "thinking")) or ctk.get("reasoning_effort") is not None \
                    or ctk.get("enable_thinking") is False
                if not explicit:
                    try:
                        import dfy_budget as _bgt
                        bg = _bgt.estimate(d.get("messages"), d.get("tools"),
                                           levels={"low": c.get("budget_low", 512),
                                                   "medium": c.get("budget_medium", 2048),
                                                   "high": c.get("budget_high", 6144)})
                        d["reasoning_effort"] = bg["effort"]
                        d["reasoning_budget_tokens"] = int(bg["budget_tokens"])
                        changed = True
                    except Exception:
                        bg = None
            if not changed:
                return raw
            rec = {"path": self.path, "temp": d.get("temperature"), "top_p": d.get("top_p")}
            if bg:
                rec.update({"budget": bg.get("level"), "budget_tokens": bg.get("budget_tokens"), "why": bg.get("why")})
            _log(rec)
            return json.dumps(d, ensure_ascii=False).encode("utf-8")
        except Exception:
            return raw

    def do_POST(self):
        self._relay("POST")

    def do_GET(self):
        self._relay("GET")


def _log(rec):
    try:
        p = os.path.join(os.environ.get("DFY_CACHE_DIR") or r"G:\dafeiyu_v2\cache", "sampling.log")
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
    # 第一次跑落一份默认配置，用户想调直接改这个文件或在设置页改
    try:
        if not os.path.exists(_cfg_path()):
            save_all(load_all())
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
    while time.time() < 1e12:
        time.sleep(3600)