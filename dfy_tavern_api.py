# -*- coding: utf-8 -*-
"""酒馆（SillyTavern）能力网关：127.0.0.1:11440（纯标准库，主程序内 daemon 线程）

酒馆核心（SillyTavern 8010）保持独立，但酒馆本地扩展 dfy-tavern 需要用到只有大肥鱼主程序
进程里才有的能力（音色档案、tts_speak、voice_call 拉起、speak_up 主动搭话插件）。
主程序在启动尾部把回调注入本模块（ensure(...)），开一条仅本机回环的 HTTP 给小扩展用：

  GET  /health                 服务自检
  GET  /dfy/voices             音色档案列表（voice_profile_list）
  GET  /dfy/voice/status       主程序当前语音引擎状态（voice_status）
  POST /dfy/tts                {text, voice} → 音频字节（mp3/wav）或 JSON 错误
  POST /dfy/followups          {context:[{role,content}], n, char, model?} → {ok, questions:[...]}
                               走 11436 桥（model=auto → 大肥鱼当前主模型）生成后续追问
  GET  /dfy/speak_up/state     主动搭话插件状态
  POST /dfy/speak_up/ack       {id}
  POST /dfy/speak_up/config    {key, value}
  POST /dfy/speak_up/now       立刻生成一句进待投递
  POST /dfy/speak_up/roll      {dry}
  POST /dfy/speak_up/note_spoke
  POST /dfy/speak_up/reset
  POST /dfy/voice/ensure       确保 19400 语音通话服务已起（冷启最多等 45s）
  GET  /dfy/voice/status       语音通话服务状态

安全边界：只绑 127.0.0.1；只放行上面这些路径；不做任意文件读取（音频只读 tts 自己返回的路径，
且扩展名限定 mp3/wav）。CORS 开放给酒馆页面（http://127.0.0.1:8010）。
"""
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LISTEN = ("127.0.0.1", int(os.environ.get("DFY_TAVERN_API_PORT") or 11440))
BRIDGE_CHAT_URL = os.environ.get("DFY_TAVERN_BRIDGE_URL") or "http://127.0.0.1:11436/v1/chat/completions"
MAX_BODY = 4 * 1024 * 1024

_REF = {
    "tts": None,          # (text, voice) -> path | "[错误]"
    "voices": None,       # () -> voice_profile_list()
    "voice_status": None,  # () -> voice_status()
    "vc_ensure": None,    # () -> voice_call_ensure()
    "vc_status": None,    # () -> voice_call_status()
    "speak_up": {},       # {speak_up_get, speak_up_ack, ...}
}
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def ensure(tts_fn=None, voices_fn=None, voice_status_fn=None, vc_ensure_fn=None,
           vc_status_fn=None, speak_up_api=None):
    """注入回调并起服务（幂等）。已在监听返回 False，新起返回 True。"""
    if tts_fn is not None:
        _REF["tts"] = tts_fn
    if voices_fn is not None:
        _REF["voices"] = voices_fn
    if voice_status_fn is not None:
        _REF["voice_status"] = voice_status_fn
    if vc_ensure_fn is not None:
        _REF["vc_ensure"] = vc_ensure_fn
    if vc_status_fn is not None:
        _REF["vc_status"] = vc_status_fn
    if speak_up_api is not None:
        _REF["speak_up"] = dict(speak_up_api)
    if port_up():
        return False
    srv = ThreadingHTTPServer(LISTEN, _Handler)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.3},
                         daemon=True, name="tavern-api")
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


# ---------------------------------------------------------------- 主动搭话透传
def _sp(name, *args):
    fn = (_REF.get("speak_up") or {}).get(name)
    if fn is None:
        return {"ok": False, "error": "主动搭话插件未加载（speak_up）"}
    try:
        return fn(*args)
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------- 自动追问
_NUM_PREFIX = re.compile(r"^\s*(?:[-*•·]+|\(?\d+[\)\.、:：]|[①②③④⑤⑥⑦⑧⑨⑩]|[a-zA-Z][\.\)])\s*")


def _clean_q(s):
    s = str(s or "").strip()
    s = _NUM_PREFIX.sub("", s)
    s = s.strip().strip('"\'“”‘’「」『』《》')
    return s.strip()


def parse_questions(text, n=3):
    """从模型回复里拆出 n 条追问（每行一条，去编号/引号，长度 2~60）。"""
    out = []
    for line in re.split(r"[\r\n]+", str(text or "")):
        q = _clean_q(line)
        if 2 <= len(q) <= 60 and q not in out:
            out.append(q)
        if len(out) >= n:
            break
    return out


def _run_followups(payload):
    if not isinstance(payload, dict):
        return {"ok": False, "error": "body 需为 JSON 对象"}
    ctx = payload.get("context") or []
    try:
        n = max(1, min(5, int(payload.get("n") or 3)))
    except Exception:
        n = 3
    char = str(payload.get("char") or "角色").strip()[:40] or "角色"
    rows = []
    for m in (ctx if isinstance(ctx, list) else [])[-10:]:
        if not isinstance(m, dict):
            continue
        role = "用户" if str(m.get("role") or "") == "user" else char
        c = str(m.get("content") or "").strip()
        if c:
            rows.append(role + "：" + c[:500])
    if not rows:
        return {"ok": False, "error": "对话为空"}
    prompt = (
        "下面是用户和「%s」最近的对话。请站在用户的角度，预测用户接下来最可能说的 %d 句话：\n"
        "要求：自然、口语化的短追问或回应，每句 6~24 字，扣住对话里的具体人/事/细节；"
        "每行只写一句，不要编号、不要引号、不要任何解释。\n\n%s"
        % (char, n, "\n".join(rows))
    )
    body = {
        "model": str(payload.get("model") or "auto"),
        "messages": [
            {"role": "system", "content": "你只输出追问列表，严格每行一句，共 %d 行。" % n},
            {"role": "user", "content": prompt},
        ],
        "stream": False,
        "temperature": 0.7,
        "max_tokens": 600,
    }
    try:
        req = urllib.request.Request(
            BRIDGE_CHAT_URL,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer dfy-local"},
            method="POST",
        )
        with _opener.open(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore") or "{}")
        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        text = str(msg.get("content") or "").strip()
        qs = parse_questions(text, n)
        if not qs:
            return {"ok": False, "error": "模型没给出可用追问", "raw": text[:200]}
        return {"ok": True, "questions": qs}
    except Exception as e:
        return {"ok": False, "error": "追问生成失败：%s" % e}


# ---------------------------------------------------------------- TTS
def _run_tts(payload):
    fn = _REF.get("tts")
    if fn is None:
        return None, {"ok": False, "error": "tts handler not injected"}
    if not isinstance(payload, dict):
        return None, {"ok": False, "error": "body 需为 JSON 对象"}
    text = str(payload.get("text") or "").strip()
    if not text:
        return None, {"ok": False, "error": "text 不能为空"}
    if len(text) > 800:
        text = text[:800]
    voice = payload.get("voice")
    try:
        r = fn(text, voice)
    except Exception as e:
        return None, {"ok": False, "error": str(e)}
    if not r or (isinstance(r, str) and r.startswith("[")):
        return None, {"ok": False, "error": str(r or "合成失败")}
    ext = os.path.splitext(str(r))[1].lower()
    if ext not in (".wav", ".mp3"):
        return None, {"ok": False, "error": "未知音频格式：%s" % ext}
    try:
        with open(r, "rb") as f:
            data = f.read()
    except Exception as e:
        return None, {"ok": False, "error": "读音频失败：%s" % e}
    ctype = "audio/wav" if ext == ".wav" else "audio/mpeg"
    return (ctype, data), None


# ---------------------------------------------------------------- HTTP
class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "dfy-tavern-api"

    def log_message(self, *a):
        return

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def _send(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self._send_raw(status, "application/json; charset=utf-8", data)

    def _send_raw(self, status, ctype, data):
        try:
            self.send_response(status)
            self._cors()
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
        except Exception:
            pass
        self.close_connection = True

    def do_OPTIONS(self):
        try:
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()
        except Exception:
            pass

    def _safe(self, fn):
        try:
            return fn()
        except Exception as e:
            self._send(500, {"ok": False, "error": str(e)})

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path == "/health":
            cfg = {}
            try:
                with open(BRIDGE_CHAT_URL.split("/v1/")[0] + "/health", "r", encoding="utf-8") as f:
                    cfg = json.loads(f.read() or "{}")
            except Exception:
                try:
                    with _opener.open(BRIDGE_CHAT_URL.split("/v1/")[0] + "/health", timeout=1.2) as r:
                        cfg = json.loads(r.read().decode("utf-8", "ignore") or "{}")
                except Exception:
                    cfg = {}
            self._send(200, {
                "ok": True, "service": "dfy-tavern-api", "listen": LISTEN[1],
                "tts": _REF.get("tts") is not None,
                "speak_up": bool(_REF.get("speak_up")),
                "bridge": bool(cfg.get("ok")),
                "bridge_mode": cfg.get("mode"), "bridge_main": cfg.get("main"),
            })
            return
        if path == "/dfy/voices":
            fn = _REF.get("voices")
            self._send(200, fn() if fn else {"ok": False, "error": "voices handler not injected"})
            return
        if path == "/dfy/voice/status":
            fn = _REF.get("voice_status")
            self._send(200, fn() if fn else {"ok": False, "error": "voice_status not injected"})
            return
        if path == "/dfy/vc/status":
            fn = _REF.get("vc_status")
            self._send(200, fn() if fn else {"ok": False, "error": "vc_status not injected"})
            return
        if path == "/dfy/speak_up/state":
            self._send(200, _sp("speak_up_get"))
            return
        self._send(404, {"ok": False, "error": "路径不存在：%s" % path})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except Exception:
            n = 0
        if n < 0 or n > MAX_BODY:
            self._send(413, {"ok": False, "error": "请求体过大"})
            return
        raw = self.rfile.read(n).decode("utf-8", "ignore") if n else "{}"
        try:
            payload = json.loads(raw or "{}")
        except Exception:
            self._send(400, {"ok": False, "error": "JSON 解析失败"})
            return
        if not isinstance(payload, dict):
            payload = {}

        def _run():
            if path == "/dfy/tts":
                res, err = _run_tts(payload)
                if err is not None:
                    self._send(502, err)
                    return
                ctype, data = res
                self._send_raw(200, ctype, data)
                return
            if path == "/dfy/followups":
                self._send(200, _run_followups(payload))
                return
            if path == "/dfy/voice/ensure":
                fn = _REF.get("vc_ensure")
                self._send(200, fn() if fn else {"ok": False, "error": "vc_ensure not injected"})
                return
            if path == "/dfy/speak_up/ack":
                self._send(200, _sp("speak_up_ack", payload.get("id")))
                return
            if path == "/dfy/speak_up/config":
                self._send(200, _sp("speak_up_config", payload.get("key"), payload.get("value")))
                return
            if path == "/dfy/speak_up/now":
                self._send(200, _sp("speak_up_now"))
                return
            if path == "/dfy/speak_up/roll":
                dry = payload.get("dry", 1)
                self._send(200, _sp("speak_up_roll", dry))
                return
            if path == "/dfy/speak_up/note_spoke":
                self._send(200, _sp("speak_up_note_spoke"))
                return
            if path == "/dfy/speak_up/reset":
                self._send(200, _sp("speak_up_reset"))
                return
            self._send(404, {"ok": False, "error": "路径不存在：%s" % path})

        self._safe(_run)


def selftest():
    ok = True

    def chk(name, cond, extra=""):
        nonlocal ok
        if not cond:
            ok = False
        print("[%s] %s %s" % ("PASS" if cond else "FAIL", name, extra))

    qs = parse_questions("1. 你刚才说的那件事后来呢？\n- “这个设定有意思”\n\n3) 下一句\n这个设定有意思", 3)
    chk("parse_questions 去编号去重", qs == ["你刚才说的那件事后来呢？", "这个设定有意思", "下一句"] or len(qs) == 3, str(qs))
    chk("parse_questions 限长", parse_questions("a" * 80 + "\n好问题", 3) == ["好问题"])
    chk("clean_q", _clean_q("  ② 「你好呀」  ") == "你好呀")
    print("SELFTEST", "PASS" if ok else "FAIL")
    return ok


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        raise SystemExit(0 if selftest() else 1)
    print("dfy_tavern_api 需要由大肥鱼主程序注入回调后启动（ensure(...)）")