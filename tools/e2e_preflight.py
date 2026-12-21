# -*- coding: utf-8 -*-
"""大肥鱼 v2 端到端自检前准备（只读体检，不改配置、不启动/停止服务）。

用法：
    python tools/e2e_preflight.py                 # 默认部署根 G:\\dafeiyu_v2
    python tools/e2e_preflight.py --v2 D:\\x --json out.json

输出：人读摘要 + JSON 报告；exit 0 = 无 FAIL（warning 例如外部账号缺口不阻断）。
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)

REQUIRED_PORTS = [8081, 8082, 8083, 1933, 11435, 11437, 11439, 11440]
OPTIONAL_PORTS = [8090, 19399, 6811, 6812]
HTTP_PROBES = {
    11435: ("/v1/models", "/health"),
    1933: ("/health", "/"),
    8081: ("/health", "/"),
    8082: ("/health", "/"),
    8083: ("/health", "/"),
    11437: ("/health", "/"),
    11439: ("/health", "/"),
    11440: ("/health", "/"),
    8090: ("/v1/models", "/health"),
}
IMPORT_MODULES = [
    "dfy_paths", "dfy_agent", "dfy_runtime", "dfy_swarm", "dfy_market",
    "dfy_market_verify", "dfy_skill_api", "dfy_toolask_api", "dfy_agent_api",
    "dfy_swarm_api", "dfy_win_api", "dfy_policy_api", "dfy_memory_api",
    "dfy_market_api", "dfy_dshsdk", "dfy_dsh_doctor", "dfy_tools",
]


def _tcp(port, host="127.0.0.1", timeout=0.8):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def _http(port, paths, timeout=2.5):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last = ""
    for path in paths:
        url = "http://127.0.0.1:%d%s" % (port, path)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "dfy-preflight/1.0"})
            with opener.open(req, timeout=timeout) as r:
                return {"url": url, "status": getattr(r, "status", 200)}
        except urllib.error.HTTPError as e:
            return {"url": url, "status": e.code}
        except Exception as e:
            last = "%s: %s" % (type(e).__name__, e)
    return {"url": "http://127.0.0.1:%d%s" % (port, paths[0]), "error": last}


def run(v2):
    src = os.path.join(v2, "src", "dafeiyu-ai-local")
    py = os.path.join(v2, "venv", "Scripts", "python.exe")
    data = os.path.join(v2, "data")
    cache = os.path.join(v2, "cache")
    logs = os.path.join(v2, "logs")
    report = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "v2": v2,
              "checks": {}, "warnings": [], "fails": [], "info": {}}

    def rec(group, key, ok, detail="", warn_only=False):
        report["checks"].setdefault(group, {})[key] = {"ok": bool(ok), "detail": detail}
        if not ok:
            if warn_only:
                report["warnings"].append("%s.%s: %s" % (group, key, detail))
            else:
                report["fails"].append("%s.%s: %s" % (group, key, detail))

    # 1. 路径与运行时
    paths = {
        "src": src,
        "web_dist_index": os.path.join(v2, "web", "dist", "index.html"),
        "venv_python": py,
        "data_dir": data,
        "cache_dir": cache,
        "deepbuddy": os.path.join(v2, "DeepBuddy"),
        "update_deepbuddy": os.path.join(v2, "update-deepbuddy.ps1"),
        "web_dist_legacy_app": os.path.join(v2, "web", "dist", "legacy-app.js"),
    }
    for k, p in paths.items():
        rec("paths", k, os.path.exists(p), p)
    pyver = ""
    try:
        pyver = subprocess.check_output(
            [py, "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])"],
            cwd=src, text=True, timeout=20).strip()
    except Exception as e:
        pyver = "error: %r" % (e,)
    report["info"]["python"] = pyver
    rec("runtime", "venv_python_3_11", pyver.startswith("3.11."), pyver)
    try:
        out = subprocess.check_output(
            [py, "-c", "import pystray; print('ok')"], cwd=src, text=True,
            stderr=subprocess.STDOUT, timeout=20).strip()
        rec("runtime", "pystray", out == "ok", out[-160:])
    except Exception as e:
        rec("runtime", "pystray", False, str(e)[-160:])

    # 2. 源码仓 ↔ 部署副本同步
    sync_script = os.path.join(src, "tools", "check_v2_sync.py")
    try:
        p = subprocess.run([py, sync_script, "--v2", v2], cwd=src, text=True,
                           capture_output=True, timeout=120)
        tail = "\n".join((p.stdout or "").strip().splitlines()[-3:])
        rec("sync", "check_v2_sync", p.returncode == 0, tail or (p.stderr or "")[-200:])
    except Exception as e:
        rec("sync", "check_v2_sync", False, repr(e))

    # 3. 关键模块导入（临时 DATA/CACHE，避免碰真实运行数据）
    tmp = os.path.join(data, ".dfy-tmp", "preflight-%d" % int(time.time() * 1000))
    os.makedirs(os.path.join(tmp, "data"), exist_ok=True)
    os.makedirs(os.path.join(tmp, "cache"), exist_ok=True)
    env = dict(os.environ)
    env.update({"DFY_DATA_DIR": os.path.join(tmp, "data"),
                "DFY_CACHE_DIR": os.path.join(tmp, "cache"),
                "PYTHONIOENCODING": "utf-8"})
    code = ("import json, importlib, sys\n"
            "bad = {}\n"
            "for n in %r:\n"
            "    try:\n"
            "        importlib.import_module(n)\n"
            "    except Exception as e:\n"
            "        bad[n] = '%%s: %%s' %% (type(e).__name__, e)\n"
            "print(json.dumps(bad, ensure_ascii=False))\n") % (IMPORT_MODULES,)
    try:
        out = subprocess.check_output([py, "-c", code], cwd=src, env=env,
                                      text=True, timeout=90).strip()
        bad = json.loads(out.splitlines()[-1]) if out else {}
        rec("imports", "modules", not bad,
            ("全部 %d 个可导入" % len(IMPORT_MODULES)) if not bad else json.dumps(bad, ensure_ascii=False)[:600])
    except Exception as e:
        rec("imports", "modules", False, repr(e))

    # 4. 端口与 HTTP
    ports = {}
    for port in REQUIRED_PORTS + OPTIONAL_PORTS:
        listen = _tcp(port)
        item = {"listen": listen, "required": port in REQUIRED_PORTS}
        if listen and port in HTTP_PROBES:
            paths_try = HTTP_PROBES[port]
            item.update(_http(port, paths_try))
            if "status" in item and item["status"] >= 500:
                if port == 11437:
                    # 采样中转 11437 → 8090：本机 Basalt 未开时 /health 会返回 502，端口本身是活的
                    item["ok"] = True
                    item["note"] = "采样中转在听；上游 8090 未开（云模式正常）"
                else:
                    item["ok"] = False
            else:
                item["ok"] = item.get("status") is not None
        else:
            item["ok"] = listen
        ports[str(port)] = item
        if port in REQUIRED_PORTS:
            rec("ports", str(port), bool(item.get("ok")),
                "listen=%s status=%s%s" % (listen, item.get("status"),
                                           (" " + item.get("error", "")) if item.get("error") else ""))
        elif listen:
            report["info"].setdefault("optional_ports_listening", []).append(port)
    report["info"]["ports"] = ports

    # 5. 日志基线
    for fn in ("main.err.log", "proxy.err.log"):
        p = os.path.join(logs, fn)
        try:
            sz = os.path.getsize(p)
            rec("logs", fn, sz == 0, "%d bytes" % sz)
        except Exception as e:
            rec("logs", fn, False, "missing/unreadable: %r" % (e,))
    ui_log = os.path.join(logs, "ui-error.log")
    non_diag = []
    try:
        with open(ui_log, encoding="utf-8", errors="replace") as f:
            for line in f:
                t = line.strip()
                if t and "[diag]" not in t:
                    non_diag.append(t)
        rec("logs", "ui-error non-diag", not non_diag,
            "0 条" if not non_diag else "%d 条（历史/待查，最新：%s）" % (
                len(non_diag), non_diag[-1][:160]), warn_only=True)
    except FileNotFoundError:
        rec("logs", "ui-error non-diag", True, "无文件（正常）")

    # 6. 可写性
    for name, p in (("data", data), ("cache", cache), ("tmp", tmp)):
        ok = False
        try:
            probe = os.path.join(p, ".preflight_write_probe")
            with open(probe, "w", encoding="utf-8") as f:
                f.write("ok")
            ok = os.path.isfile(probe)
            os.remove(probe)
        except Exception:
            ok = False
        rec("writable", name, ok, p)

    # 7. 关键配置 & 外部能力缺口（只读；密钥只报是否配置，不打印内容）
    cfg = {}
    cfg_path = os.path.join(data, "cloud_config.json")
    try:
        cfg = json.load(open(cfg_path, encoding="utf-8"))
        summary = {"enabled": bool(cfg.get("enabled")), "mode": cfg.get("mode") or "",
                   "has_base_url": bool(cfg.get("base_url")),
                   "has_model": bool(cfg.get("model")),
                   "has_api_key": bool(cfg.get("api_key"))}
        report["info"]["cloud_config"] = summary
        ok = (not summary["enabled"]) or (summary["has_model"] and summary["has_api_key"]
                                           and (summary["has_base_url"] or summary["mode"] == "cloud"))
        rec("config", "cloud_config 可用", ok, json.dumps(summary, ensure_ascii=False), warn_only=True)
    except Exception as e:
        rec("config", "cloud_config 可读", False, repr(e), warn_only=True)
    api_cfg = os.path.join(data, "api_config.json")
    try:
        ac = json.load(open(api_cfg, encoding="utf-8"))
        nkeys = sum(1 for k, v in ac.items() if isinstance(v, str) and v.strip()) if isinstance(ac, dict) else 0
        report["info"]["api_config"] = {"keys_nonempty": nkeys}
        rec("config", "api_config 可读", True, "非空字段=%d" % nkeys, warn_only=True)
    except Exception as e:
        rec("config", "api_config 可读", False, repr(e), warn_only=True)

    # 8. 外部能力：按真实落点检查，不再猜 config 文件名
    from urllib.parse import urlparse
    ext = {}
    gaps = []
    disabled = []
    base_url = str(cfg.get("base_url") or "")
    chat_host = urlparse(base_url).hostname or ""
    chat_is_dash = "dashscope.aliyuncs.com" in chat_host
    own_dash = bool(str(cfg.get("dashscope_api_key") or cfg.get("create_api_key") or "").strip()
                    or os.environ.get("DASHSCOPE_API_KEY"))
    image_ok = own_dash or (chat_is_dash and bool(str(cfg.get("api_key") or "").strip()))
    ext["image_create"] = {"ok": image_ok, "has_dashscope_api_key": own_dash,
                           "chat_is_dashscope": chat_is_dash, "chat_host": chat_host,
                           "status": "ok" if image_ok else "disabled_no_key"}
    if not image_ok:
        # 用户已明确停用百炼 Key：出图记 disabled，不作为阻塞缺口
        disabled.append("出图（百炼 Key 已停用；恢复时在 cloud_config.json 配 dashscope_api_key）")

    # B站：鱼塘 + 养鱼共用 dshhome/bili-duty（mcp_server + .venv + 扫码凭证）
    dsh_root = os.environ.get("DSH_HOME") or os.path.join(src, "dsh_web", "dshhome")
    bili_dir = os.path.join(dsh_root, "bili-duty")
    bili_script = os.path.isfile(os.path.join(bili_dir, "mcp_server.py"))
    bili_venv = os.path.isfile(os.path.join(bili_dir, ".venv", "Scripts", "python.exe"))
    cred = os.path.join(bili_dir, "bili_credential.json")
    bili_login = False
    try:
        cj = json.load(open(cred, encoding="utf-8"))
        bili_login = bool(str(cj.get("sessdata") or "").strip()
                          and str(cj.get("dedeuserid") or "").strip())
    except Exception:
        bili_login = False
    bili_ok = bili_script and bili_venv and bili_login
    ext["bilibili_and_whale"] = {"ok": bili_ok, "workspace": bili_script,
                                 "venv": bili_venv, "logged_in": bili_login, "home": bili_dir}
    if not bili_script:
        gaps.append("B站鱼塘/养鱼缺工作区脚本：%s" % bili_dir)
    elif not bili_venv:
        gaps.append("B站鱼塘/养鱼缺 bili-duty/.venv（依赖 bilibili-api-python、mcp<2、qrcode）")
    elif not bili_login:
        gaps.append("B站未登录：工作区已就绪，需在界面点「扫码登录」或调用 bili_login_qr 扫码")

    # 直播：不依赖外部账号/Key（本机模型 + Edge TTS），配置是 settings.json 里的 live_* 默认值
    live_plugin = os.path.isfile(os.path.join(src, "plugins", "live_cast.py"))
    ext["live_cast"] = {"ok": live_plugin, "external_account": False, "config": "settings.json 的 live_*（有默认值）"}
    if not live_plugin:
        gaps.append("直播插件文件缺失：plugins/live_cast.py")

    # TTS：音色档案 + 本机 GPT-SoVITS 模型（无外部 Key）
    voice_ok = False
    voice_detail = {}
    try:
        vp = json.load(open(os.path.join(data, "voice_profiles.json"), encoding="utf-8"))
        active = vp.get("active") or "olivia"
        prof = next((p for p in vp.get("profiles") or [] if p.get("id") == active), None)
        if prof:
            md = ((prof.get("sovits") or {}).get("model_dir") or "")
            voice_detail = {"active": active, "engine": prof.get("engine"),
                            "model_dir": md, "model_dir_exists": bool(md and os.path.isdir(md))}
            voice_ok = bool(md and os.path.isdir(md))
    except Exception as e:
        voice_detail = {"error": repr(e)}
    ext["tts"] = dict(voice_detail, ok=voice_ok)
    if not voice_ok:
        gaps.append("TTS 音色档案或 GPT-SoVITS 模型目录缺失（data/voice_profiles.json）")

    # QQ：按用户决定最后接入，这里只报 deferred，不算缺口
    ext["qq"] = {"ok": True, "status": "deferred",
                 "note": "按决定最后接入；配置在 settings.json 的 qq_*，需 NapCat/OneBot 在线"}
    report["info"]["external_caps"] = ext
    report["info"]["external_gaps"] = gaps
    report["info"]["external_disabled"] = disabled
    if gaps:
        report["warnings"].append("外部能力待补：" + "；".join(gaps))

    try:
        os.rmdir(os.path.join(tmp, "data"))
        os.rmdir(os.path.join(tmp, "cache"))
        os.rmdir(tmp)
    except Exception:
        pass
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--v2", default=r"G:\dafeiyu_v2")
    ap.add_argument("--json", default="")
    args = ap.parse_args()
    r = run(os.path.abspath(args.v2))
    print("== 大肥鱼 v2 端到端自检前准备 %s ==" % r["at"])
    for group, items in r["checks"].items():
        for k, v in items.items():
            print("[%s] %s.%s  %s" % ("PASS" if v["ok"] else "WARN/FAIL", group, k, v["detail"]))
    print("-- warnings (%d) --" % len(r["warnings"]))
    for w in r["warnings"]:
        print("  WARN", w)
    print("-- fails (%d) --" % len(r["fails"]))
    for f in r["fails"]:
        print("  FAIL", f)
    if args.json:
        os.makedirs(os.path.dirname(os.path.abspath(args.json)), exist_ok=True)
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(r, f, ensure_ascii=False, indent=2)
        print("JSON:", args.json)
    print("RESULT:", "OK" if not r["fails"] else "FAIL")
    return 0 if not r["fails"] else 1


if __name__ == "__main__":
    sys.exit(main())