# -*- coding: utf-8 -*-
"""无头 Edge + CDP 验收酒馆本地扩展 dfy-tavern（不弹窗、不改酒馆数据文件）。

步骤：
  1) 起 msedge --headless=new --remote-debugging-port=9333 打开 http://127.0.0.1:8010
  2) 等前端起来：检查 window.__dfyTavern、工具条 #dfy-dock、设置面板 #dfy-panel、网关连通文字
  3) 截图 cache/st_dfy_01_boot.png
  4) 若当前已有角色/聊天：对最后一条角色消息强制生成追问 → 等 chips 出现 → 截图
  5) 打印控制台异常（过滤无关噪音）

用法：venv\\Scripts\\python.exe tools\\selftest_st_dfy_ext.py [--headful] [--keep-open]
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import aiohttp

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
ST_URL = "http://127.0.0.1:8010"
PORT = 9333
CACHE = Path(r"G:\dafeiyu_v2\cache")


class CDP:
    def __init__(self, ws, session):
        self.ws = ws
        self.session = session
        self.seq = 0
        self.events = []

    async def send(self, method: str, params: dict | None = None, timeout: float = 60.0):
        self.seq += 1
        mid = self.seq
        await self.ws.send_json({"id": mid, "method": method, "params": params or {}})
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = await self.ws.receive(timeout=deadline - time.time())
            if msg.type != aiohttp.WSMsgType.TEXT:
                continue
            data = json.loads(msg.data)
            if data.get("id") == mid:
                if "error" in data:
                    raise RuntimeError(f"CDP {method} 失败: {data['error']}")
                return data.get("result", {})
            self.events.append(data)
        raise TimeoutError(f"CDP {method} 超时")

    async def collect(self, seconds: float):
        end = time.time() + seconds
        while time.time() < end:
            try:
                msg = await self.ws.receive(timeout=max(0.05, end - time.time()))
            except asyncio.TimeoutError:
                break
            if msg.type == aiohttp.WSMsgType.TEXT:
                self.events.append(json.loads(msg.data))

    async def eval(self, expr: str, await_promise: bool = True, timeout: float = 80.0):
        r = await self.send("Runtime.evaluate", {
            "expression": expr, "awaitPromise": await_promise, "returnByValue": True,
        }, timeout=timeout)
        if r.get("exceptionDetails"):
            raise RuntimeError("JS 异常: " + json.dumps(r["exceptionDetails"], ensure_ascii=False)[:800])
        return (r.get("result") or {}).get("value")

    async def screenshot(self, name: str):
        CACHE.mkdir(parents=True, exist_ok=True)
        r = await self.send("Page.captureScreenshot", {"format": "png"}, timeout=30)
        p = CACHE / name
        p.write_bytes(base64.b64decode(r["data"]))
        return str(p)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--keep-open", action="store_true")
    ap.add_argument("--speakup", action="store_true", help="额外测主动搭话立刻搭一句（会往当前酒馆聊天写一条，慎用）")
    a = ap.parse_args()

    profile = tempfile.mkdtemp(prefix="st_cdp_")
    args = [
        EDGE, f"--remote-debugging-port={PORT}", f"--user-data-dir={profile}",
        "--no-first-run", "--no-default-browser-check", "--window-size=1500,960",
        "--autoplay-policy=no-user-gesture-required",
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
    ]
    if not a.headful:
        args += ["--headless=new", "--disable-gpu"]
    args.append(ST_URL + "/")
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    results = {}
    ok = True
    try:
        ws_url = None
        for _ in range(60):
            await asyncio.sleep(0.5)
            try:
                async with aiohttp.ClientSession() as s:
                    async with s.get(f"http://127.0.0.1:{PORT}/json", timeout=aiohttp.ClientTimeout(total=2)) as r:
                        tabs = await r.json()
                for t in tabs:
                    if t.get("type") == "page" and "8010" in (t.get("url") or ""):
                        ws_url = t.get("webSocketDebuggerUrl")
                        break
                if ws_url:
                    break
            except Exception:
                continue
        if not ws_url:
            print("FAIL: 无法连接 Edge CDP"); return 1

        async with aiohttp.ClientSession() as sess:
            async with sess.ws_connect(ws_url, max_msg_size=64 * 1024 * 1024) as ws:
                cdp = CDP(ws, sess)
                await cdp.send("Runtime.enable")
                await cdp.send("Page.enable")
                await cdp.send("Log.enable")
                # 等酒馆前端 + 扩展加载
                boot = None
                for _ in range(40):
                    await asyncio.sleep(1.0)
                    try:
                        boot = await cdp.eval("""(() => {
                          const c = (window.SillyTavern && SillyTavern.getContext) ? SillyTavern.getContext() : null;
                          return JSON.stringify({
                            dfy: !!window.__dfyTavern,
                            dock: !!document.getElementById('dfy-dock'),
                            panel: !!document.getElementById('dfy-panel'),
                            form: !!document.querySelector('#send_form'),
                            title: document.title,
                            charCount: c && c.characters ? c.characters.length : -1,
                            charId: c ? (c.characterId ?? null) : null,
                            name2: c ? c.name2 : null,
                            chatLen: c && Array.isArray(c.chat) ? c.chat.length : -1,
                            gw: (document.getElementById('dfy-gw-status') || {}).textContent || '',
                          });
                        })()""", await_promise=False)
                        b = json.loads(boot)
                        if b.get("dfy") and b.get("dock") and b.get("panel"):
                            break
                    except Exception:
                        continue
                print("boot:", boot)
                results["boot"] = (json.loads(boot) if isinstance(boot, str) else boot) if boot else None
                if not results["boot"] or not results["boot"].get("dfy"):
                    ok = False
                await asyncio.sleep(1.5)
                results["boot"]["gw"] = await cdp.eval("(document.getElementById('dfy-gw-status')||{}).textContent||''", await_promise=False)
                print("gateway status text:", results["boot"]["gw"])
                if "已连通" not in results["boot"]["gw"]:
                    ok = False
                p1 = await cdp.screenshot("st_dfy_01_boot.png")
                print("screenshot:", p1)

                # 如需：点第一个角色打开聊天
                _stv = await cdp.eval("""(() => {
                  const c = SillyTavern.getContext();
                  return JSON.stringify({ charCount: (c.characters||[]).length, charId: c.characterId ?? null, sel: !!document.querySelector('.character_select'), chatLen: (c.chat||[]).length });
                })()""", await_promise=False)
                st = json.loads(_stv) if isinstance(_stv, str) else _stv
                print("state:", st)
                if st.get("charId") is None and st.get("sel"):
                    await cdp.eval("""(() => { const el = document.querySelector('.character_select'); if (el) el.click(); return true; })()""", await_promise=False)
                    await asyncio.sleep(4.0)
                # 若酒馆打开的是欢迎屏/没聊天，不强求；有聊天则强制对最后一条角色消息生成追问
                info = await cdp.eval("""(() => {
                  const c = SillyTavern.getContext();
                  const chat = c.chat || [];
                  let last = -1;
                  for (let i = chat.length - 1; i >= 0; i--) { if (chat[i] && !chat[i].is_system && !chat[i].is_user) { last = i; break; } }
                  return JSON.stringify({ chatLen: chat.length, name2: c.name2, last });
                })()""", await_promise=False)
                print("chat info:", info)
                ci = json.loads(info) if isinstance(info, str) else info
                results["chat"] = ci
                if ci.get("last", -1) >= 0:
                    await cdp.eval(f"window.__dfyTavern.generateFollowups({ci['last']}, {{force: true}})", await_promise=True, timeout=90)
                    chips = ""
                    for _ in range(15):
                        chips = await cdp.eval("""JSON.stringify(Array.from(document.querySelectorAll('#chat .mes .dfy-fu-chip')).map(b => b.textContent))""", await_promise=False)
                        if chips and chips != "[]":
                            break
                        await asyncio.sleep(0.6)
                    results["chips"] = json.loads(chips or "[]") if isinstance(chips, str) else (chips or [])
                    print("followup chips:", chips)
                    if not results["chips"]:
                        ok = False
                    await cdp.eval("""(() => { const el = document.querySelector('#chat .mes .dfy-followups'); if (el) el.scrollIntoView({block:'center'}); return true; })()""", await_promise=False)
                    await asyncio.sleep(0.5)
                    p2 = await cdp.screenshot("st_dfy_02_followups.png")
                    print("screenshot:", p2)
                else:
                    print("当前没有可用的角色聊天，跳过追问渲染测试")

                # 收集控制台错误
                errs = []
                for ev in cdp.events:
                    if ev.get("method") == "Runtime.exceptionThrown":
                        d = ev.get("params", {}).get("exceptionDetails", {})
                        errs.append("EXC " + str(d.get("text") or d.get("exception", {}).get("description", ""))[:200])
                    elif ev.get("method") == "Runtime.consoleAPICalled" and ev.get("params", {}).get("type") == "error":
                        args_ = ev["params"].get("args", [])
                        errs.append("ERR " + " ".join(str(x.get("value") or x.get("description") or "") for x in args_)[:200])
                dfy_errs = [e for e in errs if "dfy" in e.lower()]
                results["consoleErrors"] = len(errs)
                results["dfyErrors"] = dfy_errs
                print("console errors:", len(errs), "| dfy related:", dfy_errs)
                if a.keep_open:
                    await asyncio.sleep(300)
    finally:
        if not a.keep_open:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
            shutil.rmtree(profile, ignore_errors=True)
    print("RESULT:", "PASS" if ok else "FAIL")
    Path(CACHE / "st_dfy_selftest.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))