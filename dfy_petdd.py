# -*- coding: utf-8 -*-
"""桌面日常（DesktopDaily）· Agent 接入 桥 —— 大肥鱼侧 MCP 客户端。

游戏侧（Steam Demo 4977930）在「设置 → 聊天 → 替 Agent 说话 → 允许 Agent 接入」
打开后，会起一个 Streamable HTTP 的 MCP 服务：

    地址   http://127.0.0.1:<随机端口>/mcp
    头     Authorization: Bearer <token>
    工具   get_character（读角色设定）/ speak（以她的身份说话，带语音和动作）

端口每次启动随机，token 由游戏写进 PlayerPrefs（注册表
HKCU\\Software\\DesksideWorks\\DesktopDaily 里的
`DesktopDaily.AgentBridge.Token_h<hash>`，REG_BINARY 存的是 UTF-8 字节）。
所以这里不写死端口：先按进程 DesktopDaily.exe 的 LISTEN 端口逐个试握手，
token 从注册表现读，成功后就缓存（端口 + Mcp-Session-Id）。

环境变量兜底：DFY_PETDD_URL（完整 /mcp 地址）、DFY_PETDD_TOKEN。
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request

_TOOL_PROTO = "2025-03-26"
_CLIENT = {"name": "dafeiyu", "version": "1.0"}

_cache = {"url": "", "session": "", "at": 0.0, "character": "", "read_session": ""}
_lock = threading.RLock()


# ---------------------------------------------------------------- token / 端口
def _token_from_registry() -> str:
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\DesksideWorks\DesktopDaily")
    except Exception:
        return ""
    try:
        n = winreg.QueryInfoKey(key)[1]
        for i in range(n):
            name, value, _typ = winreg.EnumValue(key, i)
            if not name.startswith("DesktopDaily.AgentBridge.Token"):
                continue
            if isinstance(value, (bytes, bytearray)):
                return bytes(value).decode("utf-8", "ignore").strip("\x00").strip()
            return str(value).strip()
    except Exception:
        pass
    finally:
        try:
            winreg.CloseKey(key)
        except Exception:
            pass
    return ""


def _token() -> str:
    return (os.environ.get("DFY_PETDD_TOKEN") or "").strip() or _token_from_registry()


def _ports() -> list[int]:
    """DesktopDaily.exe 当前 LISTEN 的端口（新→旧不重要，逐个试）。"""
    ports: list[int] = []
    try:
        import psutil
        for proc in psutil.process_iter(["pid", "name"]):
            if (proc.info.get("name") or "").lower() != "desktopdaily.exe":
                continue
            try:
                for conn in proc.net_connections(kind="inet"):
                    if conn.status == psutil.CONN_LISTEN and conn.laddr:
                        if conn.laddr.port not in ports:
                            ports.append(conn.laddr.port)
            except Exception:
                continue
    except Exception:
        pass
    return ports


def _urls() -> list[str]:
    env = (os.environ.get("DFY_PETDD_URL") or "").strip()
    out = [env] if env else []
    out += ["http://127.0.0.1:%d/mcp" % p for p in _ports()]
    return out


# ---------------------------------------------------------------- HTTP / JSON-RPC
def _post(url: str, payload: dict, session: str = "", timeout: float = 15.0):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    token = _token()
    if token:
        headers["Authorization"] = "Bearer " + token
    if session:
        headers["Mcp-Session-Id"] = session
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        sid = resp.headers.get("Mcp-Session-Id") or session
        ctype = (resp.headers.get("Content-Type") or "").lower()
        raw = resp.read().decode("utf-8", "ignore")
    body = _parse_body(raw, ctype)
    return body, sid


def _parse_body(raw: str, ctype: str):
    raw = (raw or "").strip()
    if not raw:
        return {}
    if "event-stream" in ctype:
        last = ""
        for line in raw.splitlines():
            if line.startswith("data:"):
                last = line[5:].strip()
        raw = last or raw
        if not raw:
            return {}
    try:
        return json.loads(raw)
    except Exception:
        return {"_raw": raw}


def _rpc(method: str, params: dict | None, url: str, session: str, timeout: float = 15.0):
    payload = {"jsonrpc": "2.0", "id": int(time.time() * 1000) % 100000, "method": method}
    if params is not None:
        payload["params"] = params
    body, sid = _post(url, payload, session=session, timeout=timeout)
    if isinstance(body, dict) and body.get("error"):
        raise RuntimeError(str(body["error"]))
    return (body or {}).get("result") or {}, sid


def _connect(force: bool = False) -> tuple[str, str]:
    """返回 (url, session)；连不上抛 RuntimeError。"""
    with _lock:
        if not force and _cache["url"] and _cache["session"]:
            if time.time() - _cache["at"] < 600:
                return _cache["url"], _cache["session"]
        token = _token()
        if not token:
            raise RuntimeError("没读到游戏的 Agent 接入密钥：先在游戏里 设置→聊天→替 Agent 说话→允许 Agent 接入")
        urls = _urls()
        if not urls:
            raise RuntimeError("没找到桌面日常进程的监听端口：游戏没开，或者 Agent 接入没打开")
        last = ""
        for url in urls:
            try:
                result, sid = _rpc("initialize", {
                    "protocolVersion": _TOOL_PROTO,
                    "capabilities": {},
                    "clientInfo": _CLIENT,
                }, url, "", timeout=8)
                if not sid and not result:
                    last = "握手没有返回"
                    continue
                try:
                    _rpc("notifications/initialized", None, url, sid, timeout=5)
                except Exception:
                    pass
                _cache.update({"url": url, "session": sid, "at": time.time()})
                return url, sid
            except urllib.error.HTTPError as e:
                last = "%s -> HTTP %s" % (url, e.code)
            except Exception as e:
                last = "%s -> %s" % (url, e)
        raise RuntimeError("连不上桌面日常的 MCP：%s" % (last or "未知错误"))


def call(name: str, args: dict | None = None, timeout: float = 20.0) -> str:
    """调用游戏侧 MCP 工具，返回文本结果。"""
    args = args or {}
    for attempt in (0, 1):
        try:
            url, sid = _connect(force=attempt > 0)
            result, _ = _rpc("tools/call", {"name": name, "arguments": args}, url, sid, timeout=timeout)
            parts = []
            for item in (result or {}).get("content") or []:
                if isinstance(item, dict) and item.get("type") == "text":
                    parts.append(item.get("text") or "")
            if result.get("isError"):
                raise RuntimeError("\n".join(parts) or "工具返回错误")
            return "\n".join(p for p in parts if p).strip()
        except Exception as e:
            if attempt:
                raise RuntimeError(str(e))
    return ""


# ---------------------------------------------------------------- 业务接口
def character(refresh: bool = False) -> str:
    """她的角色设定 + 演出规则（写台词前必须读）。"""
    with _lock:
        if _cache["character"] and not refresh:
            return _cache["character"]
    text = call("get_character", {}, timeout=15)
    with _lock:
        _cache["character"] = text
    return text


def speak(script: str) -> str:
    """以她的身份说话。script 是 J=/D= 成对的行（J 日文朗读、D 中文字幕）。

    游戏侧规定：一条连接在 speak 之前必须先读过 get_character，否则这一轮台词
    会被退回来（只回设定，不说）。所以这里在每条新连接上自动补一次。
    """
    script = (script or "").strip()
    if not script:
        raise RuntimeError("台词是空的")
    if not _cache.get("session") or _cache.get("read_session") != _cache.get("session"):
        character(refresh=True)
        with _lock:
            _cache["read_session"] = _cache.get("session", "")
    try:
        return call("speak", {"script": script}, timeout=25)
    except RuntimeError as e:
        msg = str(e)
        # 换了角色/语言，或者服务端重连后要求重读：读一次再发，只重试一次
        if "没有读过她的设定" in msg or "没有说" in msg:
            char_text = call("get_character", {}, timeout=15)
            with _lock:
                _cache["character"] = char_text
                _cache["read_session"] = _cache.get("session", "")
            raise RuntimeError("这次台词没说（服务端要求先读设定）。设定已读回，重发一次即可。")
        raise
    finally:
        with _lock:
            if _cache.get("session"):
                _cache["read_session"] = _cache["session"]


def alive() -> bool:
    try:
        _connect()
        return True
    except Exception:
        return False


def status() -> dict:
    ports = _ports()
    return {
        "game_running": bool(ports),
        "ports": ports,
        "token": bool(_token()),
        "connected": alive(),
        "url": _cache.get("url", ""),
    }


# ---------------------------------------------------------------- CLI（自测用）
def _main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="桌面日常 Agent 接入桥")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--character", action="store_true")
    ap.add_argument("--say", default="")
    a = ap.parse_args()

    if a.status:
        print(json.dumps(status(), ensure_ascii=False, indent=2))
    elif a.character:
        print(character())
    elif a.say:
        try:
            print(speak(a.say.replace("\\n", "\n")))
        except RuntimeError as e:
            head = str(e).split("角色：")[0].strip()
            print("说话失败：" + (head or "未知错误"))
            return 1
    else:
        ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())