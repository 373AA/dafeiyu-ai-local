# -*- coding: utf-8 -*-
"""工作内核记忆端点（M3 / #45；L3 写入口扩展）。

为什么要有这条线：DSH 工作任务内核（外部 Node 进程）按拍板不挂回 OV 全量 MCP
工具（`mcpEnabled=false`），但任务过程中要能**主动**翻长期记忆（画像/偏好/dsh 池）。
主动检索由主程序侧一个精简 `memory_search` 承接：

  - GET 只读路由 `127.0.0.1:11439/api/memory/search`，检索函数由主程序注入
    （`ensure(search_fn=...)`），复用主程序 `memory_search`（向量排序 + 字面兜底），
    返回条目原文。
  - POST 写路由 `127.0.0.1:11439/api/memory/add`（L3 扩展）：olivia 信箱等外部
    本机进程回环写入长期记忆；写函数同样由主程序注入（`add_fn=...`），复用现有
    `memory_add` 去重/容量/锁，**禁止外部直写 memory.json**。
  - POST 情绪路由 `127.0.0.1:11439/api/mood/extras`（L4 扩展）：外部本机进程把回信
    情绪落到 mood_engine 的隔离 extras 槽（如 `extras.olivia`），写函数由主程序注入。
  - 除上述路径外，其余路径与 PUT/DELETE 一律 405；仅绑 127.0.0.1，不对外。

检索参数（query/scope/topK）与主对话工具一致：
  scope  all（默认）/ dsh（只翻 DSH 工作区）/ global（只翻全局）/ proj:<id>（只翻某个项目）
"""

import json
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LISTEN = ("127.0.0.1", int(os.environ.get("DFY_MEM_API_PORT") or 11439))

_SAFE_LITERALS = ("all", "dsh", "global")
_HANDLER_REF = {"search": None, "add": None, "mood": None, "chat_ctx": None, "chat_push": None, "chat_persona": None, "tool_ask": None}


def _safe_scope(scope):
    """放行 all/dsh/global 字面量与 proj:<id> 项目域；其余回落 all。

    proj: 后的项目 id 保留原大小写——主程序按 `s == want` 精确匹配，
    统一 lower() 会把含大写的 id 匹配不上，故这里只对前缀做大小写不敏感判断。
    """
    s = str(scope or "all").strip()
    if s in _SAFE_LITERALS:
        return s
    if s.lower().startswith("proj:"):
        return s
    return "all"


def ensure(search_fn=None, add_fn=None, mood_fn=None, chat_ctx_fn=None, chat_push_fn=None, chat_persona_fn=None, tool_ask_fn=None):
    """注入检索/写入/情绪/对话/授权桥函数并起服务（幂等）。已在监听返回 False，新起返回 True。"""
    if search_fn is not None:
        _HANDLER_REF["search"] = search_fn
    if add_fn is not None:
        _HANDLER_REF["add"] = add_fn
    if mood_fn is not None:
        _HANDLER_REF["mood"] = mood_fn
    if chat_ctx_fn is not None:
        _HANDLER_REF["chat_ctx"] = chat_ctx_fn
    if chat_push_fn is not None:
        _HANDLER_REF["chat_push"] = chat_push_fn
    if chat_persona_fn is not None:
        _HANDLER_REF["chat_persona"] = chat_persona_fn
    if tool_ask_fn is not None:
        _HANDLER_REF["tool_ask"] = tool_ask_fn
    if port_up():
        return False
    srv = ThreadingHTTPServer(LISTEN, _Handler)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.3},
                         daemon=True, name="mem-api")
    t.start()
    return True


def port_up(timeout=0.3):
    import socket
    s = socket.socket()
    s.settimeout(timeout)
    try:
        return s.connect_ex((LISTEN[0], LISTEN[1])) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _run_search(query, scope, top_k):
    fn = _HANDLER_REF.get("search")
    if fn is None:
        return {"ok": False, "error": "memory_search handler not injected"}
    try:
        top = max(1, min(20, int(top_k or 8)))
    except Exception:
        top = 8
    try:
        return fn(query, _safe_scope(scope), top=top)
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _run_add(payload):
    """L3 写入口：把一条事实交给主程序注入的 add_fn；入口不做记忆规则判定，
    过滤/去重/容量由主程序 memory_add 与注入侧包装函数负责。"""
    fn = _HANDLER_REF.get("add")
    if fn is None:
        return {"ok": False, "error": "memory_add handler not injected"}
    if not isinstance(payload, dict):
        return {"ok": False, "error": "body 需为 JSON 对象"}
    text = str(payload.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "text 不能为空"}
    try:
        return fn(
            text,
            kind=payload.get("kind"),
            scope=str(payload.get("scope") or "global"),
            tags=payload.get("tags"),
            pin=bool(payload.get("pin", False)),
        )
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _run_mood(payload):
    """L4 情绪 extras 写入口：把回信情绪交给主程序注入的 mood_fn，隔离写 extras 槽。"""
    fn = _HANDLER_REF.get("mood")
    if fn is None:
        return {"ok": False, "error": "mood handler not injected"}
    if not isinstance(payload, dict):
        return {"ok": False, "error": "body 需为 JSON 对象"}
    try:
        return fn(payload)
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _run_chat_ctx(limit, chat_id=None):
    fn = _HANDLER_REF.get("chat_ctx")
    if fn is None:
        return {"ok": False, "error": "chat_ctx handler not injected"}
    try:
        return fn(limit, chat_id)
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _run_chat_persona(text, history):
    fn = _HANDLER_REF.get("chat_persona")
    if fn is None:
        return {"ok": False, "active": False, "error": "chat_persona handler not injected"}
    try:
        return fn(text, history)
    except Exception as e:
        return {"ok": False, "active": False, "error": str(e)}


def _run_chat_push(payload):
    fn = _HANDLER_REF.get("chat_push")
    if fn is None:
        return {"ok": False, "error": "chat_push handler not injected"}
    try:
        return fn(payload)
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _run_tool_ask(payload):
    fn = _HANDLER_REF.get("tool_ask")
    if fn is None:
        return {"ok": False, "decision": "deny", "reason": "tool_ask handler not injected"}
    if not isinstance(payload, dict):
        return {"ok": False, "decision": "deny", "reason": "body 需为 JSON 对象"}
    try:
        return fn(payload)
    except Exception as e:
        # 授权链路异常一律失败关闭
        return {"ok": False, "decision": "deny", "reason": str(e)}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "dfy-mem-api"

    def log_message(self, *a):
        pass  # 不刷 stderr

    def _send(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass
        self.close_connection = True

    def do_GET(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/api/chat/context":
                limit = q.get("limit", ["12"])[0]
                chat_id = q.get("chat_id", [None])[0]
                self._send(200, _run_chat_ctx(limit, chat_id))
                return
            if parsed.path == "/api/chat/persona":
                text = (q.get("text", [""])[0] or "").strip()
                history = (q.get("history", [""])[0] or "").strip()
                self._send(200, _run_chat_persona(text, history))
                return
            if parsed.path != "/api/memory/search":
                self._send(404, {"ok": False, "error": "路径不存在"})
                return
            query = (q.get("query", [""])[0] or "").strip()
            scope = (q.get("scope", ["all"])[0] or "all").strip()
            top_k = q.get("topK", ["8"])[0]
            if not query:
                self._send(400, {"ok": False, "error": "缺少 query 参数"})
                return
            self._send(200, _run_search(query, scope, top_k))
        except Exception as e:
            self._send(500, {"ok": False, "error": str(e)})

    # 本服务只放行 GET /api/memory/search、POST /api/memory/add、POST /api/mood/extras
    def do_POST(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n).decode("utf-8", "ignore") if n else "{}"
            payload = json.loads(raw or "{}")
            if parsed.path == "/api/memory/add":
                if not str(payload.get("text") or "").strip():
                    self._send(400, {"ok": False, "error": "text 不能为空"})
                    return
                self._send(200, _run_add(payload))
                return
            if parsed.path == "/api/mood/extras":
                self._send(200, _run_mood(payload))
                return
            if parsed.path == "/api/chat/push":
                self._send(200, _run_chat_push(payload))
                return
            if parsed.path == "/api/tool/ask":
                # DSH 工作内核在每次非只读工具执行前回连这里，由主界面统一弹授权
                self._send(200, _run_tool_ask(payload))
                return
            self._send(405, {"ok": False, "error": "该路径不支持 POST"})
        except json.JSONDecodeError:
            self._send(400, {"ok": False, "error": "JSON 解析失败"})
        except Exception as e:
            self._send(500, {"ok": False, "error": str(e)})

    def do_PUT(self):
        self._send(405, {"ok": False, "error": "端点不支持 PUT"})

    def do_DELETE(self):
        self._send(405, {"ok": False, "error": "端点不支持 DELETE"})


if __name__ == "__main__":
    print("mem-api listening:", ensure())
    import time
    while time.time() < 1e12:
        time.sleep(3600)
