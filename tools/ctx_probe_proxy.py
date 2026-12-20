# -*- coding: utf-8 -*-
"""上下文占用探针：11438 → 11437，逐条记录 prompt/completion token。

用途：查清「一挂技能就 max-tokens」到底卡在哪 —— 是提示词本身太大，
还是模型输出被截。只做诊断，平时不常开：

    python tools/ctx_probe_proxy.py            # 起在 11438
    # 把 dfy_dshsdk 的 baseURL 临时指到 11438，跑一次任务
    # 看 G:\\dafeiyu_v2\\cache\\ctx-probe.log
"""
import json
import os
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UP = "http://127.0.0.1:11437"
LOG = os.path.join(os.environ.get("DFY_CACHE_DIR") or r"G:\dafeiyu_v2\cache", "ctx-probe.log")


def note(rec: dict) -> None:
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):  # 静音
        pass

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def do_GET(self):
        self._proxy(b"", "GET")

    def do_POST(self):
        self._proxy(self._body(), "POST")

    def _proxy(self, body: bytes, method: str):
        url = UP + self.path
        req = urllib.request.Request(url, data=body or None, method=method)
        for k in ("Content-Type", "Authorization", "Accept"):
            v = self.headers.get(k)
            if v:
                req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                data = r.read()
                code = r.status
                ctype = r.headers.get("Content-Type") or "application/json"
        except urllib.error.HTTPError as e:
            data, code = e.read(), e.code
            ctype = e.headers.get("Content-Type") or "application/json"
        except Exception as e:
            data, code, ctype = json.dumps({"error": str(e)}).encode(), 502, "application/json"
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        # 只记 chat/completions 的用量（流式要自己拼 SSE 里的 usage）
        try:
            if self.path.endswith("/chat/completions"):
                req = json.loads(body or b"{}")
                rec = {"code": code, "model": req.get("model"),
                       "max_tokens": req.get("max_tokens"),
                       "max_completion_tokens": req.get("max_completion_tokens"),
                       "stream": bool(req.get("stream")),
                       "msgs": len(req.get("messages") or []), "tools": len(req.get("tools") or [])}
                if code >= 400:
                    rec["http_err"] = data.decode("utf-8", "replace")[:1200]
                # 转储完整请求/响应，便于离线回放与定位膨胀段（本机诊断，不外发）
                try:
                    with open(LOG + ".lastreq.json", "wb") as f:
                        f.write(body or b"")
                    with open(LOG + ".lastresp.txt", "wb") as f:
                        f.write(data or b"")
                    _sys = req.get("system")
                    _parts = []
                    if isinstance(_sys, str):
                        _parts.append(("system-field", len(_sys)))
                    elif isinstance(_sys, list):
                        _parts.append(("system-field", len(json.dumps(_sys, ensure_ascii=False))))
                    for _m in (req.get("messages") or []):
                        _c = _m.get("content")
                        if isinstance(_c, list):
                            _n = len(json.dumps(_c, ensure_ascii=False))
                        else:
                            _n = len(str(_c or ""))
                        _parts.append((str(_m.get("role")), _n))
                    rec["chars"] = _parts
                except Exception:
                    pass
                if rec["stream"]:
                    usage, finish, err = {}, None, None
                    for ln in data.decode("utf-8", "replace").splitlines():
                        if not ln.startswith("data:"):
                            continue
                        raw = ln[5:].strip()
                        if raw in ("", "[DONE]"):
                            continue
                        try:
                            j = json.loads(raw)
                        except Exception:
                            continue
                        usage = j.get("usage") or usage
                        ch = (j.get("choices") or [{}])[0]
                        finish = ch.get("finish_reason") or finish
                        if j.get("error"):
                            err = j["error"]
                    rec.update({"prompt": usage.get("prompt_tokens"), "completion": usage.get("completion_tokens"),
                                "finish": finish, "err": err})
                else:
                    res = json.loads(data)
                    u = res.get("usage") or {}
                    rec.update({"prompt": u.get("prompt_tokens"), "completion": u.get("completion_tokens"),
                                "finish": ((res.get("choices") or [{}])[0] or {}).get("finish_reason"),
                                "err": (res.get("error") or {}).get("message") if isinstance(res.get("error"), dict) else res.get("error")})
                note(rec)
                # 首次请求顺手把工具清单的体积记下来（谁最占上下文）
                if not os.path.exists(LOG + ".tools"):
                    rows = []
                    for t in (req.get("tools") or []):
                        fn = t.get("function") or t
                        rows.append((len(json.dumps(t, ensure_ascii=False)), fn.get("name")))
                    rows.sort(reverse=True)
                    with open(LOG + ".tools", "w", encoding="utf-8") as f:
                        f.write("合计工具 %d 个，schema 总字符 %d\n" % (len(rows), sum(r[0] for r in rows)))
                        for n, name in rows:
                            f.write("%6d  %s\n" % (n, name))
        except Exception as exc:
            note({"path": self.path, "log_error": str(exc), "bytes": len(data)})


if __name__ == "__main__":
    print("ctx probe on 127.0.0.1:11438 -> 11437, log:", LOG)
    ThreadingHTTPServer(("127.0.0.1", 11438), H).serve_forever()