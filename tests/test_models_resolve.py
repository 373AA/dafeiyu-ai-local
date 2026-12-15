# -*- coding: utf-8 -*-
"""dfy_models.chat() 的请求构造基线：不真发网络，只录「打哪个 URL、body 是什么」。

重构前后必须逐字段一致，否则就是行为漂移。
    python tests/test_models_resolve.py --record    # 录基线
    python tests/test_models_resolve.py            # 比对
"""
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

BASE = os.path.join(HERE, "models_resolve_baseline.json")

# 固定场景表，不读用户真实 models.json
SCENES = {
    "fallback_scene": "chat",
    "scenes": {
        "chat": {"enabled": True, "api": "openai", "gateway": "proxy",
                 "source": "main", "base_url": "", "model": "",
                 "max_tokens": 8192, "temperature": 0.8, "timeout": 180},
        "vision": {"enabled": True, "api": "openai", "gateway": "proxy",
                   "source": "main", "base_url": "", "model": "",
                   "max_tokens": 512, "temperature": 0.1, "timeout": 90},
        "title": {"enabled": True, "api": "openai",
                  "base_url": "http://127.0.0.1:8081/v1",
                  "model": "Qwen3-1.7B-Q4_K_M.gguf",
                  "max_tokens": 48, "temperature": 0.2, "timeout": 40,
                  "no_think": True},
        "rewrite": {"enabled": True, "api": "ollama",
                    "base_url": "http://127.0.0.1:8090",
                    "model": "qwen4-quality",
                    "max_tokens": 40, "temperature": 0, "timeout": 6},
        "off": {"enabled": False, "api": "openai", "model": "x"},
    },
}

MAIN_LOCAL = {"mode": "local", "base_url": "http://127.0.0.1:8090/",
              "model": "local-main", "api_key": ""}
MAIN_CLOUD = {"mode": "cloud", "base_url": "", "model": "cloud-main",
              "api_key": "sk-x"}


class _FakeResp:
    def __init__(self, body):
        self._b = json.dumps(body).encode("utf-8")

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeOpener:
    def __init__(self, sink):
        self.sink = sink

    def open(self, req, timeout=None):
        raw = req.data.decode("utf-8") if req.data else ""
        self.sink.append({"url": req.full_url,
                          "timeout": timeout,
                          "body": json.loads(raw) if raw else None})
        # 两种响应形态都兜住
        return _FakeResp({"message": {"content": "ok"},
                          "choices": [{"message": {"content": "ok"}}]})


class _FakeURLLib:
    class request:  # noqa: N801
        Request = staticmethod(lambda url, data=None, headers=None:
                               type("R", (), {"full_url": url, "data": data,
                                              "headers": headers})())
        ProxyHandler = staticmethod(lambda *a, **k: None)

        @staticmethod
        def build_opener(*a, **k):
            return _FakeOpener(CURRENT["sink"])


CURRENT = {"sink": []}


def run_case(dm, scene, main, proxy, **kw):
    sink = []
    CURRENT["sink"] = sink

    dm._load = lambda: dict(SCENES)
    dm._proxy_base = lambda: proxy
    dm._proxy_base = (lambda: proxy)  # noqa: F811

    import api_base
    api_base.active_main = lambda: dict(main)

    dm.urllib = _FakeURLLib
    out = dm.chat(scene, [{"role": "user", "content": "hi"}], **kw)
    return {"out": out, "reqs": sink}


def main(argv):
    import dfy_models as dm
    # 固化依赖：api_base 里的模块级常量可能不存在
    cases = {}
    for scene in ("chat", "vision", "title", "rewrite", "off"):
        for mname, main_cfg in (("local", MAIN_LOCAL), ("cloud", MAIN_CLOUD)):
            for pname, proxy in (("noproxy", ""),
                                 ("proxy", "http://127.0.0.1:11435")):
                key = "%s|%s|%s" % (scene, mname, pname)
                cases[key] = run_case(dm, scene, main_cfg, proxy)

    # 带 images 的 vision
    cases["vision|images|local"] = run_case(
        dm, "vision", MAIN_LOCAL, "", images=["QUJD"])

    if "--record" in argv:
        json.dump(cases, io.open(BASE, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2, sort_keys=True)
        print("已录基线：%d 个用例 → %s" % (len(cases), os.path.basename(BASE)))
        return 0

    old = json.load(io.open(BASE, encoding="utf-8"))
    bad = []
    for k in sorted(set(old) | set(cases)):
        a, b = old.get(k), cases.get(k)
        if a != b:
            bad.append(k)
    if bad:
        print("不一致 %d 处：" % len(bad))
        for k in bad:
            print("  ✗ " + k)
            print("     基线：" + json.dumps(old.get(k), ensure_ascii=False)[:400])
            print("     现在：" + json.dumps(cases.get(k), ensure_ascii=False)[:400])
        return 1
    print("一致：%d 个用例全部不变" % len(cases))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))