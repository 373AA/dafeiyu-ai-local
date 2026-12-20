# -*- coding: utf-8 -*-
"""无头 Edge 验收：酒馆扩展「📞 通话」内嵌实时语音通话（界面与使用逻辑对齐大肥鱼主界面）。

流程：点 📞 → 状态条出现（圆点/状态/提示/语音合成/打断/挂断）→ 19400 client=tavern WS 接入 + 麦克风采集 →
模拟服务端消息：speaking / reply_delta 流式写进角色气泡（黄字） / listening 落盘+追问 / final 落用户气泡 /
interrupted 打断保留半句 → 语音合成开关 → ⏹ 打断 → 📵 挂断断开 → 再拨号按 Esc 挂断。

用法：venv\\Scripts\\python.exe tools\\selftest_st_dfy_call.py
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from selftest_st_dfy_ext import CDP, EDGE, PORT, ST_URL  # noqa: E402


async def vc_health():
    async with aiohttp.ClientSession() as s:
        async with s.get("http://127.0.0.1:19400/health", timeout=aiohttp.ClientTimeout(total=5)) as r:
            return await r.json()


async def ev(cdp, js, timeout=15):
    r = await cdp.eval(js, await_promise=False, timeout=timeout)
    if isinstance(r, str):
        try:
            return json.loads(r)
        except Exception:
            return r
    return r


async def wait_for(cdp, js, timeout=30.0, step=0.4):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if await cdp.eval(js, await_promise=False):
            return True
        await asyncio.sleep(step)
    return False


STATE_JS = """(() => {
  const T = window.__dfyTavern, v = T.vc;
  const bar = document.getElementById('dfy-vc-inline');
  const btn = document.getElementById('dfy-call-btn');
  const dot = document.getElementById('dfy-vc-dot');
  return JSON.stringify({
    callOpen: T.state.callOpen, vcState: v.state, active: v.active, connecting: v.connecting,
    ws: !!(v.ws && v.ws.readyState === 1), ctxId: v.ctxId, autoMode: v.autoMode, sending: v.sending,
    hasStream: !!(v.stream && v.stream.active), hasNode: !!v.node, frames: v.frameCount,
    barOn: !!(bar && bar.classList.contains('on')), barH: bar ? bar.offsetHeight : 0,
    btnText: btn ? btn.textContent.trim() : '', btnOn: !!(btn && btn.classList.contains('on')),
    stateText: document.getElementById('dfy-vc-state') ? document.getElementById('dfy-vc-state').textContent : '',
    hint: document.getElementById('dfy-vc-hint') ? document.getElementById('dfy-vc-hint').textContent : '',
    dot: dot ? dot.className : '',
    ttsText: document.getElementById('dfy-vc-tts') ? document.getElementById('dfy-vc-tts').textContent.trim() : '',
    chatLen: (T.ctx().chat || []).length,
  });
})()"""


async def main() -> int:
    try:
        h0 = await vc_health()
        print("19400 ws_connections(before):", h0.get("ws_connections"), "llm:", (h0.get("llm_route") or {}).get("label"))
    except Exception as e:
        print("19400 未起（先调 11440 /dfy/voice/ensure）：", e)
        return 1
    profile = tempfile.mkdtemp(prefix="st_cdp_call_")
    args = [EDGE, f"--remote-debugging-port={PORT}", f"--user-data-dir={profile}",
            "--no-first-run", "--no-default-browser-check", "--window-size=1500,960",
            "--headless=new", "--disable-gpu", "--autoplay-policy=no-user-gesture-required",
            "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            ST_URL + "/"]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    checks = {}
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
                ok_boot = await wait_for(cdp, "!!(window.__dfyTavern && document.getElementById('dfy-dock') && document.querySelector('.character_select'))", 45)
                await asyncio.sleep(1.5)
                await cdp.eval("(() => { const el = document.querySelector('.character_select'); if (el) el.click(); return true; })()", await_promise=False)
                await wait_for(cdp, "(SillyTavern.getContext().name2 || '') !== 'SillyTavern System' && (SillyTavern.getContext().chat || []).length > 2", 25)
                await asyncio.sleep(1.5)
                nm = await cdp.eval("SillyTavern.getContext().name2", await_promise=False)
                print("boot:", ok_boot, "当前角色:", nm)
                s0 = await ev(cdp, STATE_JS)
                print("idle:", json.dumps(s0, ensure_ascii=False))
                checks["ui_present"] = await cdp.eval("!!(document.getElementById('dfy-vc-inline') && document.getElementById('dfy-vc-tts') && document.getElementById('dfy-vc-interrupt') && document.getElementById('dfy-vc-hangup') && document.getElementById('dfy-vc-dot') && document.getElementById('dfy-vc-state') && document.getElementById('dfy-vc-hint'))", await_promise=False)
                checks["idle_hidden"] = (not s0["barOn"]) and s0["btnText"].endswith("通话") and not s0["callOpen"]
                chat0 = int(s0["chatLen"])

                # ---- 拨号 ----
                await cdp.eval("document.getElementById('dfy-call-btn').click(); true", await_promise=False)
                up = await wait_for(cdp, "(() => { const T = window.__dfyTavern, v = T.vc; return !!(v.active && v.ws && v.ws.readyState === 1 && v.node && v.state === 'listening'); })()", 35)
                await asyncio.sleep(1.2)
                s1 = await ev(cdp, STATE_JS)
                print("dialed:", json.dumps(s1, ensure_ascii=False))
                h1 = await vc_health()
                print("19400 ws_connections(open):", h1.get("ws_connections"))
                checks["dial_active"] = bool(up and s1["active"] and s1["ws"] and s1["autoMode"] and s1["sending"] and s1["hasStream"] and s1["ctxId"])
                checks["bar_visible"] = bool(s1["barOn"] and s1["barH"] > 10)
                checks["state_listening"] = ("listening" in s1["dot"]) and ("在听" in s1["stateText"])
                checks["btn_toggle"] = s1["btnText"].endswith("挂断") and s1["btnOn"]
                checks["ws_open_server"] = int(h1.get("ws_connections") or 0) >= int(h0.get("ws_connections") or 0) + 1
                checks["audio_frames"] = int(s1["frames"]) > 0
                await cdp.screenshot("st_dfy_03_voicecall.png")

                # ---- 模拟服务端：speaking → 流式 delta → listening ----
                sim = "(o) => { const v = window.__dfyTavern.vc; v.ws.onmessage({ data: JSON.stringify(o) }); return true; }"
                await cdp.eval(f"({sim})({{type:'state', value:'speaking'}})", await_promise=False)
                await asyncio.sleep(0.3)
                s2 = await ev(cdp, STATE_JS)
                checks["state_speaking"] = ("speaking" in s2["dot"]) and ("说话中" in s2["stateText"])
                await cdp.eval(f"({sim})({{type:'reply_delta', text:'你'}})", await_promise=False)
                await asyncio.sleep(0.15)
                await cdp.eval(f"({sim})({{type:'reply_delta', text:'来了，坐吧。'}})", await_promise=False)
                await asyncio.sleep(0.5)
                stream = await ev(cdp, """(() => {
                  const c = SillyTavern.getContext(); const chat = c.chat || [];
                  const m = chat[chat.length - 1] || {};
                  const el = document.querySelector('#chat .mes[mesid="' + (chat.length - 1) + '"] .mes_text');
                  const q = el ? Array.from(el.querySelectorAll('q')).map(x => x.textContent).join('') : '';
                  return JSON.stringify({ len: chat.length, isUser: !!m.is_user, mes: m.mes || '', type: (m.extra || {}).type || '', text: el ? el.textContent : '', q });
                })()""")
                print("streaming bubble:", json.dumps(stream, ensure_ascii=False))
                checks["stream_msg"] = (stream["len"] == chat0 + 1) and (not stream["isUser"]) and ("你来了，坐吧。" in stream["mes"]) and (stream["type"] == "dfy-voice-reply")
                checks["stream_yellow"] = ("你来了，坐吧。" in stream["q"])
                await cdp.eval(f"({sim})({{type:'state', value:'listening'}})", await_promise=False)
                await asyncio.sleep(0.4)
                s3 = await ev(cdp, STATE_JS)
                checks["state_back_listening"] = ("listening" in s3["dot"])
                saved = await ev(cdp, "JSON.stringify({mes: (SillyTavern.getContext().chat.slice(-1)[0] || {}).mes || '', fu: document.querySelectorAll('#chat .mes .dfy-followups').length})")
                checks["reply_finalized"] = "你来了，坐吧。" in str(saved.get("mes", ""))
                fu_ok = await wait_for(cdp, "document.querySelectorAll('#chat .mes .dfy-followups .dfy-fu-chip').length > 0", 12)
                checks["reply_followups"] = bool(fu_ok)

                # ---- final → 用户气泡 ----
                await cdp.eval(f"({sim})({{type:'final', text:'测试用户说的话'}})", await_promise=False)
                await asyncio.sleep(0.6)
                u = await ev(cdp, """(() => { const chat = SillyTavern.getContext().chat || []; const m = chat[chat.length - 1] || {};
                  return JSON.stringify({ len: chat.length, isUser: !!m.is_user, mes: m.mes || '', type: (m.extra || {}).type || '' }); })()""")
                print("user msg:", json.dumps(u, ensure_ascii=False))
                checks["user_msg"] = (u["len"] == chat0 + 2) and u["isUser"] and u["mes"] == "测试用户说的话"

                # ---- interrupted：半句保留，圆点变红 ----
                await cdp.eval(f"({sim})({{type:'reply_delta', text:'这句会被打断'}})", await_promise=False)
                await asyncio.sleep(0.3)
                await cdp.eval(f"({sim})({{type:'state', value:'interrupted'}})", await_promise=False)
                await asyncio.sleep(0.4)
                s4 = await ev(cdp, STATE_JS)
                half = await ev(cdp, "JSON.stringify({mes: (SillyTavern.getContext().chat.slice(-1)[0] || {}).mes || ''})")
                print("interrupted:", s4["vcState"], s4["dot"], "partial:", half.get("mes"))
                checks["interrupted_state"] = ("interrupted" in s4["dot"]) and ("打断" in s4["stateText"])
                checks["interrupted_keeps_partial"] = "这句会被打断" in str(half.get("mes", ""))

                # ---- 语音合成开关 ----
                await cdp.eval("document.getElementById('dfy-vc-tts').click(); true", await_promise=False)
                await asyncio.sleep(0.3)
                s5 = await ev(cdp, STATE_JS)
                ls = await cdp.eval("localStorage.getItem('dfy_vc_tts')", await_promise=False)
                checks["tts_toggle_off"] = ("关" in s5["ttsText"]) and (str(ls) == "0")
                await cdp.eval("document.getElementById('dfy-vc-tts').click(); true", await_promise=False)
                await asyncio.sleep(0.3)
                s6 = await ev(cdp, STATE_JS)
                checks["tts_toggle_on"] = ("开" in s6["ttsText"])

                # ---- ⏹ 打断按钮：本地立刻画「已插话打断」，服务器回 interrupted→listening（与大肥鱼一致）----
                await cdp.eval("""(() => {
                  window.__vcStates = [];
                  const el = document.getElementById('dfy-vc-state');
                  window.__vcObs = new MutationObserver(() => { window.__vcStates.push(el.textContent); });
                  window.__vcObs.observe(el, { childList: true, characterData: true, subtree: true });
                  return true;
                })()""", await_promise=False)
                await cdp.eval("document.getElementById('dfy-vc-interrupt').click(); true", await_promise=False)
                await asyncio.sleep(0.8)
                s7 = await ev(cdp, STATE_JS)
                seen = await cdp.eval("JSON.stringify(window.__vcStates || [])")
                if isinstance(seen, str):
                    try:
                        seen = json.loads(seen)
                    except Exception:
                        seen = []
                print("interrupt btn states seen:", seen, "final:", s7["vcState"], s7["stateText"])
                checks["interrupt_btn"] = seen and any("打断" in x for x in seen) and s7["vcState"] in ("listening", "interrupted")

                # ---- 📵 挂断（按钮） ----
                await cdp.eval("document.getElementById('dfy-vc-hangup').click(); true", await_promise=False)
                await asyncio.sleep(1.2)
                s8 = await ev(cdp, STATE_JS)
                h2 = await vc_health()
                print("hangup:", json.dumps({k: s8[k] for k in ("callOpen", "active", "ws", "hasStream", "barOn", "btnText", "dot", "stateText")}, ensure_ascii=False))
                print("19400 ws_connections(closed):", h2.get("ws_connections"))
                checks["hangup"] = (not s8["callOpen"]) and (not s8["active"]) and (not s8["ws"]) and (not s8["hasStream"]) and (not s8["barOn"]) and s8["btnText"].endswith("通话") and ("idle" in s8["dot"])
                checks["ws_closed_server"] = int(h2.get("ws_connections") or 0) < int(h1.get("ws_connections") or 0)

                # ---- 再拨号 → Esc 挂断 ----
                await cdp.eval("document.getElementById('dfy-call-btn').click(); true", await_promise=False)
                up2 = await wait_for(cdp, "(() => { const v = window.__dfyTavern.vc; return !!(v.active && v.ws && v.ws.readyState === 1); })()", 25)
                await asyncio.sleep(0.6)
                await cdp.eval("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); true", await_promise=False)
                await asyncio.sleep(1.0)
                s9 = await ev(cdp, STATE_JS)
                print("esc hangup:", "up2=", up2, {k: s9[k] for k in ("callOpen", "active", "barOn", "btnText")})
                checks["dial_again"] = bool(up2)
                checks["esc_hangup"] = (not s9["callOpen"]) and (not s9["active"]) and (not s9["barOn"])

                errs = await cdp.eval("JSON.stringify((window.__dfyErrors || []).slice(0, 5))", await_promise=False)
                print("checks:", json.dumps(checks, ensure_ascii=False, indent=1))
                all_ok = all(bool(v) for v in checks.values())
                print("RESULT:", "PASS" if all_ok else "FAIL")
                return 0 if all_ok else 1
    finally:
        try:
            proc.terminate(); proc.wait(timeout=5)
        except Exception:
            pass
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))