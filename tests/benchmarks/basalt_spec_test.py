# -*- coding: utf-8 -*-
"""Basalt 投机解码实测：quality 档下 默认(dflash2, spec8) vs --drafter mtp vs --spec 0。
每个变体起一次 8090，同一 prompt、temperature=0、max_tokens=384，各发 2 次，比 decode 速度与输出一致性。
日志与结果默认写 <v2>\data\.dfy-tmp\basalt_spec_test\（可用 DFY_BASALT_BENCH_OUT 覆盖）。
"""
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

EXE = r"G:\doubaoG\basalt\bin\basalt.exe"
CFG = r"G:\doubaoG\configs\quality.json"
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_V2 = os.path.dirname(os.path.dirname(REPO))
OUT = os.environ.get("DFY_BASALT_BENCH_OUT") or os.path.join(_V2, "data", ".dfy-tmp", "basalt_spec_test")
os.makedirs(OUT, exist_ok=True)
PROMPT = "请用中文详细解释：为什么晴朗的天空是蓝色的，而日落时又变成红橙色？要求条理清晰、有生活化的类比，约500字。"
BODY = {
    "model": "qwen4-quality",
    "messages": [{"role": "user", "content": PROMPT}],
    "temperature": 0,
    "max_tokens": 384,
    "stream": False,
}
VARIANTS = [
    ("default", []),
    ("drafter_mtp", ["--drafter", "mtp"]),
    ("spec_off", ["--spec", "0"]),
]
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_json(url, body=None, timeout=300):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"_raw": raw[:500]}


def port_free_wait(sec=20):
    for _ in range(sec):
        try:
            with _OPENER.open("http://127.0.0.1:8090/health", timeout=2):
                time.sleep(1)
        except Exception:
            return True
        time.sleep(1)
    return False


def run_variant(name, extra):
    logp = os.path.join(OUT, name + ".log")
    errp = os.path.join(OUT, name + ".err.log")
    env = os.environ.copy()
    env["PATH"] = r"G:\doubaoG\cuda13\bin;" + env["PATH"]
    fo = open(logp, "w", encoding="utf-8", errors="replace")
    fe = open(errp, "w", encoding="utf-8", errors="replace")
    t0 = time.time()
    p = subprocess.Popen([EXE, "serve", "--config", CFG] + extra, cwd=r"G:\doubaoG\basalt", env=env,
                         stdout=fo, stderr=fe, creationflags=subprocess.CREATE_NO_WINDOW)
    res = {"name": name, "args": extra, "ok": False, "requests": []}
    try:
        # 1) 等就绪
        ready = False
        last = None
        while time.time() - t0 < 240:
            if p.poll() is not None:
                last = {"exited": p.returncode}
                break
            try:
                st, j = http_json("http://127.0.0.1:8090/health", timeout=5)
                last = {"status": st, "body": j}
                if st == 200 and (j.get("loaded") is True or j.get("status") == "ok" or j.get("ready") is True):
                    ready = True
                    break
                # 503 加载中
            except Exception as e:
                last = {"err": repr(e)[:120]}
            time.sleep(2)
        res["load_s"] = round(time.time() - t0, 1)
        res["health_last"] = last
        if not ready:
            res["fail"] = "not ready"
            return res
        # 2) 请求 2 次
        for i in range(2):
            b = json.loads(json.dumps(BODY))
            if i == 1:
                b["messages"][0]["content"] = PROMPT + "\n（第二遍）"
            t1 = time.time()
            st, j = http_json("http://127.0.0.1:8090/v1/chat/completions", b, timeout=420)
            el = round(time.time() - t1, 2)
            if st != 200:
                res["requests"].append({"i": i, "status": st, "err": str(j)[:300], "wall_s": el})
                continue
            ch = (j.get("choices") or [{}])[0]
            msg = ch.get("message") or {}
            txt = msg.get("content") or ""
            ctk = ((j.get("usage") or {}).get("completion_tokens"))
            tim = j.get("timings") or {}
            res["requests"].append({
                "i": i, "status": st, "wall_s": el, "completion_tokens": ctk,
                "finish_reason": ch.get("finish_reason"),
                "tps_wall": round(ctk / el, 1) if ctk and el else None,
                "timings": tim, "text_sha1": hashlib.sha1(txt.encode("utf-8")).hexdigest()[:12],
                "text_len": len(txt), "text_head": txt[:120].replace("\n", " "),
            })
            if i == 0:
                res["text0"] = txt
        res["ok"] = all(r.get("status") == 200 for r in res["requests"]) and len(res["requests"]) == 2
        return res
    finally:
        try:
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, timeout=30)
        except Exception:
            pass
        time.sleep(1)
        subprocess.run(["taskkill", "/IM", "basalt.exe", "/F"], capture_output=True, timeout=30)
        fo.close()
        fe.close()
        res["log_done_lines"] = []
        try:
            for ln in open(logp, encoding="utf-8", errors="replace"):
                s = ln.strip()
                if any(k in s for k in ("[server] s", "placed", "loaded", "auto ", "ram  ", "kv   ", "done ", "spec=", "engine log", "drafter", "error", "Error", "oom", "OOM")):
                    res["log_done_lines"].append(s[:240])
        except Exception:
            pass
        res["log_tail"] = "".join(open(logp, encoding="utf-8", errors="replace").readlines()[-6:])[-600:]
        res["err_tail"] = "".join(open(errp, encoding="utf-8", errors="replace").readlines()[-6:])[-600:]
        port_free_wait(20)


def main():
    out = []
    for name, extra in VARIANTS:
        print("=== variant", name, extra, flush=True)
        r = run_variant(name, extra)
        print("ok=%s load_s=%s" % (r.get("ok"), r.get("load_s")), flush=True)
        out.append(r)
        with open(os.path.join(OUT, "result.json"), "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
    # 摘要
    print("\n=== SUMMARY ===")
    for r in out:
        print("\n[%s] ok=%s load=%ss" % (r["name"], r.get("ok"), r.get("load_s")))
        for ln in r.get("log_done_lines", []):
            print("   log:", ln)
        for q in r.get("requests", []):
            print("   req%d status=%s wall=%ss ctk=%s wall_tps=%s sha=%s len=%s" % (q.get("i"), q.get("status"), q.get("wall_s"), q.get("completion_tokens"), q.get("tps_wall"), q.get("text_sha1"), q.get("text_len")))
            print("        timings:", json.dumps(q.get("timings"), ensure_ascii=False)[:400])
        if r.get("fail"):
            print("   FAIL:", r["fail"], "health:", json.dumps(r.get("health_last"), ensure_ascii=False)[:300])
            print("   logtail:", r.get("log_tail", "")[-400:])
            print("   errtail:", r.get("err_tail", "")[-300:])


if __name__ == "__main__":
    main()