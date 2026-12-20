# -*- coding: utf-8 -*-
"""补测：drafter=mtp 带 --resident-budget-gib 14（上次加载 RAM 不足失败）；并在同一进程里重复同一请求 3 次看 temp=0 是否逐字节确定。"""
import hashlib
import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import basalt_spec_test as T

T.OUT = os.path.join(os.path.dirname(T.OUT), "basalt_spec_test2")


def determinism(name, extra, times=3):
    # 起服务（复用 run_variant 的启动逻辑太绕，这里内联）
    import subprocess
    logp = os.path.join(T.OUT, name + ".log")
    errp = os.path.join(T.OUT, name + ".err.log")
    env = os.environ.copy()
    env["PATH"] = r"G:\doubaoG\cuda13\bin;" + env["PATH"]
    fo = open(logp, "w", encoding="utf-8", errors="replace")
    fe = open(errp, "w", encoding="utf-8", errors="replace")
    t0 = time.time()
    p = subprocess.Popen([T.EXE, "serve", "--config", T.CFG] + extra, cwd=r"G:\doubaoG\basalt", env=env,
                         stdout=fo, stderr=fe, creationflags=subprocess.CREATE_NO_WINDOW)
    res = {"name": name, "args": extra, "ok": False, "requests": []}
    try:
        ready = False
        last = None
        while time.time() - t0 < 240:
            if p.poll() is not None:
                last = {"exited": p.returncode}
                break
            try:
                st, j = T.http_json("http://127.0.0.1:8090/health", timeout=5)
                last = {"status": st, "body": j}
                if st == 200 and (j.get("loaded") is True or j.get("status") == "ok" or j.get("ready") is True):
                    ready = True
                    break
            except Exception as e:
                last = {"err": repr(e)[:120]}
            time.sleep(2)
        res["load_s"] = round(time.time() - t0, 1)
        res["health_last"] = last
        if not ready:
            res["fail"] = "not ready"
            return res
        for i in range(times):
            b = json.loads(json.dumps(T.BODY))
            t1 = time.time()
            st, j = T.http_json("http://127.0.0.1:8090/v1/chat/completions", b, timeout=420)
            el = round(time.time() - t1, 2)
            if st != 200:
                res["requests"].append({"i": i, "status": st, "err": str(j)[:300], "wall_s": el})
                continue
            ch = (j.get("choices") or [{}])[0]
            msg = ch.get("message") or {}
            txt = msg.get("content") or ""
            ctk = ((j.get("usage") or {}).get("completion_tokens"))
            tim = j.get("timings") or {}
            res["requests"].append({"i": i, "status": st, "wall_s": el, "completion_tokens": ctk,
                                    "tps_wall": round(ctk / el, 1) if ctk and el else None,
                                    "timings": tim, "text_sha1": hashlib.sha1(txt.encode("utf-8")).hexdigest()[:12],
                                    "text_len": len(txt)})
        res["ok"] = all(r.get("status") == 200 for r in res["requests"])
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
                if any(k in s for k in ("[server] s", "placed", "loaded", "auto ", "ram  ", "kv   ", "spec=", "error", "resident")):
                    res["log_done_lines"].append(s[:240])
        except Exception:
            pass
        res["log_tail"] = "".join(open(logp, encoding="utf-8", errors="replace").readlines()[-4:])[-500:]
        T.port_free_wait(20)


if __name__ == "__main__":
    out = []
    for name, extra, times in [
        ("mtp_rb14", ["--drafter", "mtp", "--resident-budget-gib", "14"], 2),
        ("default_det3", [], 3),
    ]:
        print("=== variant", name, extra, flush=True)
        r = determinism(name, extra, times)
        print("ok=%s load_s=%s" % (r.get("ok"), r.get("load_s")), flush=True)
        out.append(r)
        with open(os.path.join(T.OUT, "result.json"), "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
    print("\n=== SUMMARY2 ===")
    for r in out:
        print("\n[%s] ok=%s load=%ss" % (r["name"], r.get("ok"), r.get("load_s")))
        for ln in r.get("log_done_lines", []):
            print("   log:", ln)
        for q in r.get("requests", []):
            print("   req%d status=%s wall=%ss ctk=%s wall_tps=%s sha=%s len=%s" % (q.get("i"), q.get("status"), q.get("wall_s"), q.get("completion_tokens"), q.get("tps_wall"), q.get("text_sha1"), q.get("text_len")))
            if q.get("timings"):
                print("        timings:", json.dumps(q["timings"], ensure_ascii=False)[:400])
        if r.get("fail"):
            print("   FAIL:", r["fail"], json.dumps(r.get("health_last"), ensure_ascii=False)[:300])
            print("   logtail:", r.get("log_tail", "")[-400:])