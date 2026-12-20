# -*- coding: utf-8 -*-
"""阶段 2b：TTS / 音色档案 / 实时语音通话 / 酒馆朗读（从大肥鱼AI.py 机械搬运，行为不变）。"""
import json
import os
import subprocess
import sys
import time
import urllib.request

import dfy_paths as _paths
from dfy_settings_api import load_setting, save_setting

base = os.path.dirname(os.path.abspath(__file__))
cache_dir = _paths.ensure(_paths.cache_dir())
DATA_DIR = _paths.ensure(_paths.data_dir())


def _voice_profile(persona=None):
    """解析当前该用的音色档案；档案模块异常或无档案时返回 None（退回旧 voice_engine）。
    林离的合成设备读设置 voice_sovits_device（cuda/cpu），支持设置页实时切换。"""
    try:
        import dfy_voice_profiles as vp
        # 设置页「朗读音色」下拉手动选了内置音色（晓伊/Kurena）：优先于档案，不改写任何档案
        try:
            builtin = (load_setting("voice_builtin_pick") or "").strip().lower()
        except Exception:
            builtin = ""
        if builtin in ("edge", "kurena"):
            p = vp.normalize({
                "id": "",
                "name": "晓伊（在线）" if builtin == "edge" else "Kurena（自训 RVC）",
                "persona": "none",
                "engine": builtin,
                "note": "设置页手动选择",
            })
            try:  # 沿用当前档案里存的 edge / kurena 细项（音色名、音高、索引率等）
                base = vp.resolve(None)
                if base:
                    p["edge"] = dict(base.get("edge") or p["edge"])
                    p["kurena"] = dict(base.get("kurena") or p["kurena"])
            except Exception:
                pass
            return p
        prof = vp.resolve(persona)
        if prof and str(prof.get("engine") or "").lower() == "sovits":
            try:
                dev = (load_setting("voice_sovits_device") or "cuda").strip().lower()
            except Exception:
                dev = "cuda"
            if dev not in ("cuda", "cpu"):
                dev = "cuda"
            prof.setdefault("sovits", {})["device"] = dev
        return prof
    except Exception:
        return None


def _legacy_engine():
    try:
        return (load_setting("voice_engine") or "edge").strip().lower()
    except Exception:
        return "edge"


def tts_speak(text, persona=None, profile=None):
    """朗读一句话。音色优先按「当前/人设绑定档案」，没有再退回旧 voice_engine：
    - sovits：GPT-SoVITS 原声（本机 api 进程，首句约 20 秒、之后 2~3 秒）
    - kurena：自训 Kiriziki Kurena 2.0（RVC 变声，常驻进程，首句约 20 秒、之后 2~3 秒）
    - edge  ：微软在线音色（免费、不用显卡）
    本地引擎出任何问题都自动退回 edge —— 念不出来比念得不像更难受。
    profile：调用方直接指定的档案 dict（酒馆能力网关按扩展选的音色传入），优先于 persona。"""
    prof = profile if profile else _voice_profile(persona)
    engine = prof["engine"] if prof else _legacy_engine()
    edge_voice = prof["edge"]["voice"] if prof else "zh-CN-XiaoxiaoNeural"
    # 语音情绪：按这句话的语气轻微调语速/音高（幅度很小，失败就按原样念）
    emo = {"emotion": "calm", "label": ""}
    try:
        import dfy_emotion
        emo = dfy_emotion.analyze(text)
    except Exception:
        dfy_emotion = None
    if engine == "sovits":
        try:
            import dfy_sovits
            over = {}
            if dfy_emotion is not None:
                base_sp = float((prof.get("sovits") or {}).get("speed_factor") or 1.0)
                over["speed_factor"], emo = dfy_emotion.speed_for(text, base=base_sp)
            r = dfy_sovits.say(text, profile=prof, **over)
            if r and not r.startswith("["):
                return r
            _voice_log("sovits 失败，退回 edge：" + str(r))
        except Exception as e:
            _voice_log("sovits 异常，退回 edge：" + str(e))
    elif engine == "kurena":
        try:
            import dfy_voice
            params = dict(prof["kurena"]) if prof else {}
            r = dfy_voice.say(text, **params)
            if r and not r.startswith("["):
                return r
            _voice_log("kurena 失败，退回 edge：" + str(r))
        except Exception as e:
            _voice_log("kurena 异常，退回 edge：" + str(e))
    try:
        import edge_tts
        out_path = os.path.join(cache_dir, "tts_" + str(int(time.time())) + ".mp3")
        rate, pitch = "+0%", "+0Hz"
        if dfy_emotion is not None:
            try:
                rate, pitch, emo = dfy_emotion.edge_params(text)
            except Exception:
                pass
        async def _gen():
            communicate = edge_tts.Communicate(text, edge_voice, rate=rate, pitch=pitch)
            await communicate.save(out_path)
        import asyncio
        asyncio.run(_gen())
        return out_path
    except ImportError:
        return "[需要安装edge-tts: pip install edge-tts]"
    except Exception as e:
        try:
            import traceback as _tb
            _voice_log("edge 异常：\n" + _tb.format_exc())
        except Exception:
            pass
        return "[语音失败: " + str(e) + "]"


def _voice_log(msg):
    try:
        with open(os.path.join(cache_dir, "_voice.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def voice_status(persona=None):
    """给设置面板看的：档案/引擎能不能用、现在在不在显存里。"""
    try:
        prof = _voice_profile(persona)
        engine = prof["engine"] if prof else _legacy_engine()
        if engine == "sovits":
            import dfy_sovits
            st = dfy_sovits.status(profile=prof)
            st["available"] = dfy_sovits.available(profile=prof)
            st["engine"] = engine
            st["profile"] = (prof or {}).get("name", "")
            return st
        if engine == "kurena":
            import dfy_voice
            st = dfy_voice.status()
            st["available"] = dfy_voice.available()
            st["engine"] = engine
            st["profile"] = (prof or {}).get("name", "")
            return st
        return {"engine": "edge", "available": True, "ready": True,
                "voice": (prof["edge"]["voice"] if prof and prof.get("edge") else "zh-CN-XiaoxiaoNeural"),
                "profile": (prof or {}).get("name", "")}
    except Exception as e:
        return {"available": False, "ready": False, "error": str(e), "engine": "edge"}


def voice_stop():
    """立刻把本地引擎从显存里请出去（打游戏前想腾显卡就点这个）。两档本地引擎都清掉。"""
    s1 = s2 = {"ok": False, "stopped": False}
    try:
        import dfy_sovits
        s1 = dfy_sovits.stop()
    except Exception:
        pass
    try:
        import dfy_voice
        s2 = dfy_voice.stop()
    except Exception:
        pass
    return {"ok": bool(s1.get("ok") or s2.get("ok")),
            "stopped": bool(s1.get("stopped") or s2.get("stopped"))}


def voice_warm(persona=None):
    """预热：把模型先载进显存，之后第一句就是 2~3 秒（约 20 秒一次）。"""
    try:
        prof = _voice_profile(persona)
        engine = prof["engine"] if prof else _legacy_engine()
        if engine == "sovits":
            import dfy_sovits
            return {"ok": bool(dfy_sovits.warm(profile=prof))}
        if engine == "edge":
            return {"ok": True}
        import dfy_voice
        return {"ok": bool(dfy_voice.warm())}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def voice_profile_list():
    import dfy_voice_profiles as vp
    profs = vp.list_profiles()
    try:
        builtin = (load_setting("voice_builtin_pick") or "").strip().lower()
    except Exception:
        builtin = ""
    if builtin not in ("edge", "kurena"):
        builtin = ""
    return {"active": vp.active_id(), "builtin": builtin,
            "personas": vp.PERSONAS,
            "engines": vp.ENGINES,
            "profiles": [dict(p, summary=vp.summary(p)) for p in profs]}


def voice_profile_save(profile):
    import dfy_voice_profiles as vp
    return vp.save(profile or {})


def voice_profile_delete(pid):
    import dfy_voice_profiles as vp
    return vp.delete(pid)


def voice_profile_activate(pid):
    import dfy_voice_profiles as vp
    r = vp.activate(pid)
    if r.get("ok"):
        try:  # 选了具体档案就取消内置音色覆盖
            save_setting("voice_builtin_pick", "")
        except Exception:
            pass
    return r


VOICE_CALL_URL = "http://127.0.0.1:19400/"


def _voice_call_health(timeout=1.5):
    """探 19400/health；必须绕开系统代理（127.0.0.1 走代理会误判没起）。"""
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with op.open("http://127.0.0.1:19400/health", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))
    except Exception:
        return None


def voice_call_status():
    h = _voice_call_health()
    return {"ok": bool(h), "running": bool(h), "url": VOICE_CALL_URL, "health": h or {}}


def voice_call_ensure():
    """确保实时语音服务（19400）在跑；只拉起服务，不打开浏览器。

    主界面内嵌语音通话浮层、以及「按住说话」都先调这个。"""
    try:
        h = _voice_call_health()
        if not h:
            ps1 = os.path.join(os.path.dirname(DATA_DIR), "start-voice-call.ps1")
            if not os.path.isfile(ps1):
                return {"ok": False, "error": "找不到启动脚本：" + ps1}
            flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
            subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden",
                 "-ExecutionPolicy", "Bypass", "-File", ps1],
                creationflags=flags, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            t0 = time.time()
            while time.time() - t0 < 45:
                time.sleep(0.5)
                h = _voice_call_health()
                if h:
                    break
        if not h:
            return {"ok": False, "error": "语音服务 45 秒内没起来，看 G:\\dafeiyu_v2\\data\\voice_call\\server.log.err"}
        return {"ok": True, "url": VOICE_CALL_URL, "ws": "ws://127.0.0.1:19400/ws",
                "tts": h.get("tts"), "device": h.get("device"), "profile": h.get("profile")}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def voice_call_open():
    """在系统浏览器打开实时语音通话（备用入口；应用内浮层走 voice_call_ensure）。"""
    try:
        import webbrowser
        r = voice_call_ensure()
        if not r.get("ok"):
            return r
        try:
            webbrowser.open(VOICE_CALL_URL)
        except Exception:
            pass
        return r
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _tavern_voice_profile(voice):
    """扩展选的音色 → 音色档案 dict；返回 None 表示「跟随大肥鱼当前设置」。
    voice: ''/auto/active=跟随；edge/晓伊=微软晓伊；olivia/林离/sovits=林离；
           其余按档案 id 或名字子串匹配（如 raiden / 雷电将军）。"""
    v = str(voice or "").strip()
    if not v or v.lower() in ("auto", "active", "default", "跟随"):
        return None
    try:
        import dfy_voice_profiles as vp
    except Exception:
        return None
    low = v.lower()
    if low in ("edge", "xiaoxiao") or v == "晓伊":
        try:
            p = vp.normalize({"id": "", "name": "晓伊（在线）", "persona": "none",
                              "engine": "edge", "note": "酒馆扩展选择"})
            try:
                base = vp.resolve(None)
                if base:
                    p["edge"] = dict(base.get("edge") or p["edge"])
            except Exception:
                pass
            p.setdefault("edge", {})["voice"] = "zh-CN-XiaoxiaoNeural"
            return p
        except Exception:
            return None
    alias = {"sovits": "olivia", "linli": "olivia", "林离": "olivia"}
    pid = alias.get(low, v)
    try:
        p = vp.get(pid)
        if p is None:
            for q in vp.list_profiles():
                qid = str(q.get("id") or "")
                qname = str(q.get("name") or "")
                if pid and (pid == qid or pid.lower() == qid.lower() or pid in qname):
                    p = q
                    break
    except Exception:
        p = None
    if p is not None and str(p.get("engine") or "").lower() == "sovits":
        try:
            dev = (load_setting("voice_sovits_device") or "cuda").strip().lower()
        except Exception:
            dev = "cuda"
        if dev not in ("cuda", "cpu"):
            dev = "cuda"
        p.setdefault("sovits", {})["device"] = dev
    return p


def _tavern_tts(text, voice=None):
    """酒馆朗读：按扩展选的音色调 tts_speak；出错返回 "[...]"（与 tts_speak 契约一致）。"""
    try:
        prof = _tavern_voice_profile(voice)
        return tts_speak(text, profile=prof)
    except Exception as e:
        try:
            import traceback as _tb
            _voice_log("[酒馆tts] voice=%r 异常：\n%s" % (voice, _tb.format_exc()))
        except Exception:
            pass
        return "[语音失败: %s]" % (e,)
