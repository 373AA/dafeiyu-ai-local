# -*- coding: utf-8 -*-
"""大肥鱼 ⇄ SillyTavern OpenAI 兼容桥（仅本机 127.0.0.1:11436）

把大肥鱼的模型配置（G:\\dafeiyu_v2\\data\\cloud_config.json）暴露成标准 OpenAI 接口，
SillyTavern 这类前端填 base URL=http://127.0.0.1:11436/v1、key 随便写就能用：
  - models 里 scope=cloud 的（deepseek-flash / deepseek-v4-pro）→ 转发到 cfg.base_url + cfg.api_key
  - models 里 scope=local 的（qwen4-quality / qwen4-speed / qwen4-uncensored）→ 转发到 cfg.llamacpp_url
    （需 Basalt 8090 对应档位已启动，由 G:\\doubaoG\\AI启动器.exe 切换）
  - model 写 auto / dfy-auto / 留空 → 用 cfg.model（大肥鱼当前主模型）
每次请求按 mtime 重读 cloud_config.json：大肥鱼换 key、换模型、切云端/本地，酒馆下次请求自动跟随。
不落任何密钥副本，不改大肥鱼任何文件。

用法：python dfy_st_bridge.py [--selftest] [--port 11436]
"""
from __future__ import print_function

import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CFG_PATH = os.environ.get("DFY_CLOUD_CONFIG") or r"G:\dafeiyu_v2\data\cloud_config.json"
LOG_PATH = os.environ.get("DFY_ST_BRIDGE_LOG") or r"G:\dafeiyu_v2\cache\st_bridge.log"
# 外置工具「角色卡提取工具（大肥鱼外置版）」本地页面：同源托管在 /novalcard/，免 CORS
NOVALCARD_HTML = os.environ.get("DFY_NOVALCARD_HTML") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "novalcard", "index.html")
HOST = "127.0.0.1"
PORT = int(os.environ.get("DFY_ST_BRIDGE_PORT") or 11436)
MAX_BODY = 64 * 1024 * 1024

# 绕开系统代理：本机/直连上游都不走代理
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_cfg_cache = {"mtime": 0.0, "data": None}


def _log(msg):
    try:
        d = os.path.dirname(LOG_PATH)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        if os.path.isfile(LOG_PATH) and os.path.getsize(LOG_PATH) > 512 * 1024:
            with io.open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                tail = f.readlines()[-300:]
            with io.open(LOG_PATH, "w", encoding="utf-8") as f:
                f.writelines(tail)
        with io.open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def load_cfg(force=False):
    """按 mtime 缓存重读 cloud_config.json。"""
    try:
        mt = os.path.getmtime(CFG_PATH)
    except Exception:
        mt = 0.0
    if (not force and _cfg_cache["data"] is not None
            and _cfg_cache["mtime"] == mt):
        return _cfg_cache["data"]
    cfg = {}
    try:
        with io.open(CFG_PATH, "r", encoding="utf-8-sig") as f:
            cfg = json.load(f) or {}
    except Exception as e:
        _log("[cfg] 读取失败：%r" % (e,))
    _cfg_cache.update({"mtime": mt, "data": cfg})
    return cfg


def models_payload(cfg):
    out = []
    for m in (cfg.get("models") or []):
        if not isinstance(m, dict) or not m.get("id"):
            continue
        out.append({
            "id": m.get("id"),
            "object": "model",
            "created": 0,
            "owned_by": "dfy-" + str(m.get("scope") or "model"),
            "name": m.get("name") or m.get("id"),
            "context_length": m.get("context"),
        })
    return {"object": "list", "data": out}


def resolve(cfg, model):
    """请求里的 model → (真实模型 id, 上游 chat/completions 地址, 上游 key)。未知模型抛 KeyError。"""
    mid = str(model or "").strip()
    if mid in ("", "auto", "dfy-auto", "dfy"):
        mid = cfg.get("model") or "deepseek-flash"
    models = [m for m in (cfg.get("models") or []) if isinstance(m, dict)]
    entry = next((m for m in models if m.get("id") == mid), None)
    if entry is None:
        # 兼容 provider 前缀写法：deepseek/deepseek-flash、dfy/qwen4-speed
        if "/" in mid:
            tail = mid.rsplit("/", 1)[-1]
            entry = next((m for m in models if m.get("id") == tail), None)
            if entry is not None:
                mid = entry.get("id")
    if entry is None:
        raise KeyError(mid)
    scope = entry.get("scope") or ("cloud" if cfg.get("mode") == "cloud" else "local")
    if scope == "cloud":
        base = str(cfg.get("base_url") or "https://api.deepseek.com/v1").rstrip("/")
        if base.endswith("/chat/completions"):
            url, key = base, str(cfg.get("api_key") or "")
        else:
            url, key = base + "/chat/completions", str(cfg.get("api_key") or "")
    else:
        base = str(cfg.get("llamacpp_url") or "http://127.0.0.1:8090/v1").rstrip("/")
        if base.endswith("/chat/completions"):
            url, key = base, str(cfg.get("local_key") or "sk-basalt-local")
        else:
            url, key = base + "/chat/completions", str(cfg.get("local_key") or "sk-basalt-local")
    return mid, url, key


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "dfy-st-bridge/1.0"

    def log_message(self, fmt, *args):  # 别把默认访问日志刷到 stderr
        return

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _static_html(self):
        """外置工具页面：/novalcard/ → tools/novalcard/index.html（不缓存，改完刷新即生效）。"""
        try:
            with io.open(NOVALCARD_HTML, "rb") as f:
                body = f.read()
        except Exception as e:
            _log("[novalcard] 读取页面失败：%r" % (e,))
            self._json(404, {"error": {"message": "dfy-st-bridge: 找不到角色卡工具页面 %s" % NOVALCARD_HTML, "type": "not_found"}})
            return
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/health":
            cfg = load_cfg()
            self._json(200, {"ok": True, "service": "dfy-st-bridge", "cfg": CFG_PATH,
                             "mode": cfg.get("mode"), "main": cfg.get("model"),
                             "models": [m.get("id") for m in (cfg.get("models") or []) if isinstance(m, dict)]})
            return
        if path in ("/v1/models", "/models"):
            self._json(200, models_payload(load_cfg()))
            return
        if path in ("/novalcard", "/novalcard/index.html"):
            self._static_html()
            return
        self._json(404, {"error": {"message": "dfy-st-bridge: 提供 /v1/models、/v1/chat/completions、/novalcard/", "type": "not_found"}})

    def do_POST(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        if path not in ("/v1/chat/completions", "/chat/completions"):
            self._json(404, {"error": {"message": "dfy-st-bridge: 未知路径 %s" % path, "type": "not_found"}})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except Exception:
            n = 0
        if n <= 0 or n > MAX_BODY:
            self._json(400, {"error": {"message": "dfy-st-bridge: 请求体为空或过大", "type": "invalid_request"}})
            return
        raw = self.rfile.read(n)
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception as e:
            self._json(400, {"error": {"message": "dfy-st-bridge: JSON 解析失败 %r" % (e,), "type": "invalid_request"}})
            return
        cfg = load_cfg()
        try:
            mid, url, key = resolve(cfg, body.get("model"))
        except KeyError as e:
            self._json(404, {"error": {"message": "dfy-st-bridge: 大肥鱼配置里没有模型 %s（可用：%s）" % (
                e.args[0], ", ".join(m.get("id", "") for m in (cfg.get("models") or []) if isinstance(m, dict))),
                "type": "model_not_found"}})
            return
        body["model"] = mid
        stream = bool(body.get("stream"))
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key}
        if stream:
            headers["Accept"] = "text/event-stream"
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        t0 = time.time()
        try:
            resp = _opener.open(req, timeout=600)
        except urllib.error.HTTPError as e:
            try:
                eb = e.read()
            except Exception:
                eb = b""
            _log("[up] %s model=%s HTTP %s %r" % (url, mid, e.code, eb[:160]))
            self.send_response(e.code)
            self._cors()
            self.send_header("Content-Type", e.headers.get("Content-Type") or "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(eb)))
            self.end_headers()
            try:
                self.wfile.write(eb)
            except Exception:
                pass
            return
        except Exception as e:
            _log("[up] %s model=%s 不可达：%r" % (url, mid, e))
            self._json(502, {"error": {"message": "dfy-st-bridge: 上游不可达（%s）：%r" % (url, e), "type": "upstream_error"}})
            return
        ctype = resp.headers.get("Content-Type") or ("text/event-stream" if stream else "application/json")
        try:
            if stream:
                self.send_response(resp.status)
                self._cors()
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                while True:
                    chunk = resp.read(2048)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
                _log("[ok] %s model=%s stream=1 %.1fs" % (url, mid, time.time() - t0))
            else:
                data = resp.read()
                self.send_response(resp.status)
                self._cors()
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                _log("[ok] %s model=%s stream=0 %.1fs" % (url, mid, time.time() - t0))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            _log("[cli] 客户端提前断开 %s model=%s" % (url, mid))
        except Exception as e:
            _log("[err] 转发中断 %s model=%s %r" % (url, mid, e))
        finally:
            try:
                resp.close()
            except Exception:
                pass


def _selftest():
    print("== dfy_st_bridge selftest ==")
    cfg = load_cfg(force=True)
    ids = [m.get("id") for m in (cfg.get("models") or []) if isinstance(m, dict)]
    assert ids, "cloud_config.json 里没有 models"
    mp = models_payload(cfg)
    assert [x["id"] for x in mp["data"]] == ids, mp
    print("models:", ids, "| main:", cfg.get("model"), "| mode:", cfg.get("mode"))
    for mid in ids:
        m, url, key = resolve(cfg, mid)
        assert m == mid and url.startswith("http"), (mid, url)
        print("  %-18s -> %s (key %s)" % (mid, url, "set" if key else "EMPTY"))
    auto = resolve(cfg, "auto")
    assert auto[0] == cfg.get("model"), auto
    assert resolve(cfg, "dfy/" + ids[-1])[0] == ids[-1]
    assert os.path.isfile(NOVALCARD_HTML), "角色卡工具页面缺失：" + NOVALCARD_HTML
    with io.open(NOVALCARD_HTML, "r", encoding="utf-8", errors="replace") as f:
        page = f.read()
    assert "角色卡提取工具" in page and "127.0.0.1:11436/v1" in page, "角色卡工具页面内容不对"
    print("novalcard page:", NOVALCARD_HTML, "%d bytes" % os.path.getsize(NOVALCARD_HTML))
    try:
        resolve(cfg, "no-such-model")
        raise AssertionError("未知模型应该报 KeyError")
    except KeyError:
        pass
    print("== selftest passed ==")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    if "--port" in sys.argv:
        PORT = int(sys.argv[sys.argv.index("--port") + 1])
    print("dfy-st-bridge listening on http://%s:%d/v1  cfg=%s" % (HOST, PORT, CFG_PATH))
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()