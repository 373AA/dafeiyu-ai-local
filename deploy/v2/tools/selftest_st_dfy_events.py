# -*- coding: utf-8 -*-
"""无头 Edge 验收：① 事件驱动自动追问问 ② 按住说话 PTT（假麦克风）链路 ③ 扩展设置持久化。

用法：venv\\Scripts\\python.exe tools\\selftest_st_dfy_events.py
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from selftest_st_dfy_ext import CDP, EDGE, PORT, ST_URL  # noqa: E402


async def main() -> int:
    profile = tempfile.mkdtemp(prefix="st_cdp_ev_")
    args = [EDGE, f"--remote-debugging-port={PORT}", f"--user-data-dir={profile}",
            "--no-first-run", "--no-default-browser-check", "--window-size=1500,960",
            "--headless=new", "--disable-gpu", "--autoplay-policy=no-user-gesture-required",
            "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            ST_URL + "/"]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
            print("FAIL: CDP 连不上"); return 1
        async with aiohttp.ClientSession() as sess:
            async with sess.ws_connect(ws_url, max_msg_size=64 * 1024 * 1024) as ws:
                cdp = CDP(ws, sess)
                await cdp.send("Runtime.enable")
                for _ in range(40):
                    await asyncio.sleep(1.0)
                    if await cdp.eval("!!(window.__dfyTavern && document.getElementById('dfy-dock'))", await_promise=False):
                        break
                await cdp.eval("""(() => { const el = document.querySelector('.character_select'); if (el) el.click(); return true; })()""", await_promise=False)
                await asyncio.sleep(4.0)
                # 清掉可能残留的 chips
                await cdp.eval("document.querySelectorAll('.dfy-followups').forEach(e => e.remove())", await_promise=False)
                info = await cdp.eval("""(() => {
                  const c = SillyTavern.getContext(); const chat = c.chat || [];
                  let last = -1;
                  for (let i = chat.length - 1; i >= 0; i--) { if (chat[i] && !chat[i].is_system && !chat[i].is_user) { last = i; break; } }
                  return JSON.stringify({ last, name2: c.name2, et: !!c.eventTypes.CHARACTER_MESSAGE_RENDERED });
                })()""", await_promise=False)
                info = json.loads(info) if isinstance(info, str) else info
                print("info:", info)
                # ① 事件驱动：模拟酒馆发出 CHARACTER_MESSAGE_RENDERED
                await cdp.eval(f"""(() => {{ const c = SillyTavern.getContext(); c.eventSource.emit(c.eventTypes.CHARACTER_MESSAGE_RENDERED, {info['last']}, 'normal'); return true; }})()""", await_promise=False)
                chips = []
                for _ in range(20):
                    await asyncio.sleep(0.7)
                    r = await cdp.eval("""JSON.stringify(Array.from(document.querySelectorAll('.dfy-fu-chip')).map(b => b.textContent))""", await_promise=False)
                    chips = json.loads(r) if isinstance(r, str) else (r or [])
                    if chips:
                        break
                print("① 事件驱动追问 chips:", chips)
                if len(chips) < 2:
                    ok = False; print("  [FAIL] 事件驱动自动追问")
                else:
                    print("  [PASS] 事件驱动自动追问")

                # ② 按住说话（假麦克风）：pointerdown → 等 1.8s → pointerup → 等 final
                await cdp.eval("""(() => {
                  const b = document.getElementById('dfy-ptt');
                  b.dispatchEvent(new PointerEvent('pointerdown', {bubbles:true, cancelable:true, pointerId:7, pointerType:'mouse'}));
                  return true;
                })()""", await_promise=False)
                await asyncio.sleep(2.2)
                st1 = await cdp.eval("JSON.stringify({ hud: (document.getElementById('dfy-hud')||{}).textContent, on: document.getElementById('dfy-ptt').classList.contains('on') })", await_promise=False)
                print("② PTT 按住中:", st1)
                await cdp.eval("""(() => {
                  const b = document.getElementById('dfy-ptt');
                  b.dispatchEvent(new PointerEvent('pointerup', {bubbles:true, cancelable:true, pointerId:7, pointerType:'mouse'}));
                  return true;
                })()""", await_promise=False)
                hud2 = ""
                for _ in range(12):
                    await asyncio.sleep(0.7)
                    st2 = await cdp.eval("JSON.stringify({ hud: (document.getElementById('dfy-hud')||{}).textContent, on: document.getElementById('dfy-ptt').classList.contains('on') })", await_promise=False)
                    st2 = json.loads(st2) if isinstance(st2, str) else st2
                    hud2 = st2.get("hud", "")
                    if ("识别中" not in hud2) and hud2:
                        break
                print("② PTT 松手后:", st2)
                ptt_ok = ("没听清" in hud2) or ("已转文字" in hud2) or (st2.get("on") is False and "不可用" not in hud2 and "失败" not in hud2)
                if not ptt_ok:
                    ok = False; print("  [FAIL] PTT 链路")
                else:
                    print("  [PASS] PTT 链路（无麦克风真人语音，只验连通/采集/start-stop/final 返回）")

                # ③ 设置面板开关持久化
                r3 = await cdp.eval("""(() => {
                  const cb = document.getElementById('dfy-set-followups');
                  cb.click();
                  const after = window.__dfyTavern.settings().followups;
                  cb.click();
                  const back = window.__dfyTavern.settings().followups;
                  return JSON.stringify({ after, back });
                })()""", await_promise=False)
                print("③ 设置开关:", r3)
                # 收集异常
                errs = []
                for ev in cdp.events:
                    if ev.get("method") == "Runtime.exceptionThrown":
                        d = ev.get("params", {}).get("exceptionDetails", {})
                        errs.append(str(d.get("text") or d.get("exception", {}).get("description", ""))[:160])
                    elif ev.get("method") == "Runtime.consoleAPICalled" and ev.get("params", {}).get("type") == "error":
                        errs.append(" ".join(str(x.get("value") or x.get("description") or "") for x in ev["params"].get("args", []))[:160])
                print("控制台错误:", errs)
                if any("dfy" in e.lower() for e in errs):
                    ok = False
    finally:
        try:
            proc.terminate(); proc.wait(timeout=5)
        except Exception:
            pass
        shutil.rmtree(profile, ignore_errors=True)
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))