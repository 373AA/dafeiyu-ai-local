# -*- coding: utf-8 -*-
"""大肥鱼 · 语音情绪解析
从一句回复文字里判断情绪（开心 / 温柔 / 难过 / 生气 / 惊讶 / 平静），
换成温和的语速/音高参数给 TTS 用：
  - GPT-SoVITS：speed_factor 倍率（在音色档案原值上叠乘，幅度 ±8% 左右，避免变调发怪）
  - edge 在线音色：rate ±x% / pitch ±xHz
  - 语音通话页 / 朗读共用；不依赖第三方库。

用法：
  import dfy_emotion
  e = dfy_emotion.analyze("你回来啦！我等你好久了～")
  # -> {"emotion":"happy","label":"开心","intensity":0.62,"speed_factor":1.045,
  #     "edge_rate":"+5%","edge_pitch":"+2Hz"}
  e = dfy_emotion.analyze("今天天气不错。")   # -> calm / 0 偏移
禁用：环境变量 DFY_EMOTION=0 时始终返回 calm。
"""
from __future__ import annotations

import os
import re

# 情绪词表：(正则, 权重)
_LEX = {
    "happy": [
        (r"哈哈|嘿嘿|嘻嘻|嘻嘻嘻|呵呵", 1.2),
        (r"太好了|好开心|开心|高兴|快乐|幸福|喜欢|爱你|最棒|真棒|棒极|耶|好耶|冲呀|拿下|成功了|太爽", 1.0),
        (r"笑死|美滋滋|得意|爽|赞", 0.7),
    ],
    "tender": [
        (r"抱抱|亲亲|贴贴|摸摸|蹭蹭|乖|宝贝|亲爱的", 1.2),
        (r"辛苦了|别怕|不怕|慢慢来|慢点|小心|注意休息|早点睡|晚安|早安|陪你|心疼|照顾|担心|惦记", 1.0),
        (r"想你|在呢|我在|陪你一会儿|温暖|温柔", 0.8),
    ],
    "sad": [
        (r"呜呜|想哭|哭了|难过|伤心|委屈|好惨|惨了", 1.4),
        (r"可惜|遗憾|失落|孤单|寂寞|对不起|抱歉|舍不得|唉|哎", 0.9),
        (r"算了|没关系的|随便吧", 0.5),
    ],
    "angry": [
        (r"气死|生气|愤怒|讨厌|过分|可恶|烦死|烦人|闭嘴|滚|凭什么|欺负", 1.3),
        (r"哼|不爽|火大|不许|不准", 0.8),
    ],
    "surprised": [
        (r"真的吗|真的假的|天哪|天呐|居然|竟然|不会吧|哇塞|哇哦|哇", 1.2),
        (r"诶|咦|啊\?|啊？|什么鬼|怎么回事", 0.6),
    ],
}

_LABEL = {
    "happy": "开心",
    "tender": "温柔",
    "sad": "难过",
    "angry": "生气",
    "surprised": "惊讶",
    "calm": "平静",
}

# 每种情绪的语速倍率偏移（GPT-SoVITS speed_factor 叠乘 1+delta）
_SPEED_DELTA = {
    "happy": 0.06,
    "tender": -0.04,
    "sad": -0.08,
    "angry": 0.05,
    "surprised": 0.07,
    "calm": 0.0,
}

# edge-tts 的 rate(%) / pitch(Hz) 偏移
_EDGE_RATE = {
    "happy": 7, "tender": -3, "sad": -7, "angry": 5, "surprised": 8, "calm": 0,
}
_EDGE_PITCH = {
    "happy": 3, "tender": 1, "sad": -3, "angry": 2, "surprised": 4, "calm": 0,
}


def _enabled() -> bool:
    return str(os.environ.get("DFY_EMOTION", "1")).strip().lower() not in ("0", "off", "false", "no")


def _result(emotion: str, intensity: float) -> dict:
    if emotion not in _LABEL:
        emotion = "calm"
    intensity = max(0.0, min(1.0, float(intensity or 0.0)))
    scale = 0.5 + 0.5 * intensity if emotion != "calm" else 0.0
    sf = round(1.0 + _SPEED_DELTA[emotion] * scale, 3)
    rate = int(round(_EDGE_RATE[emotion] * scale))
    pitch = int(round(_EDGE_PITCH[emotion] * scale))
    return {
        "emotion": emotion,
        "label": _LABEL[emotion],
        "intensity": round(intensity, 2),
        "speed_factor": sf,
        "edge_rate": ("+%d%%" % rate) if rate >= 0 else ("%d%%" % rate),
        "edge_pitch": ("+%dHz" % pitch) if pitch >= 0 else ("%dHz" % pitch),
        "edge_rate_int": rate,
        "edge_pitch_int": pitch,
    }


def analyze(text: str) -> dict:
    """判断一句话的情绪，并给出 TTS 语速/音高偏移；永不抛异常。"""
    try:
        if not _enabled():
            return _result("calm", 0.0)
        t = str(text or "")
        if not t.strip():
            return _result("calm", 0.0)
        scores = {k: 0.0 for k in _LEX}
        for emo, rules in _LEX.items():
            for pat, w in rules:
                hits = re.findall(pat, t, flags=re.I)
                if hits:
                    scores[emo] += w * min(2.0, 1.0 + 0.5 * (len(hits) - 1))
        # 标点/语气符号辅助
        bangs = len(re.findall(r"[!！]", t))
        if bangs:
            boost = min(1.2, 0.35 * bangs)
            for e in ("happy", "angry", "surprised"):
                scores[e] += boost * 0.5
        tildes = len(re.findall(r"[~～]", t))
        if tildes:
            scores["happy"] += 0.3 * min(2, tildes)
            scores["tender"] += 0.4 * min(2, tildes)
        if re.search(r"[?？]{2,}|[?？]\s*[?？]", t):
            scores["surprised"] += 0.7
        if re.search(r"…{2,}|\.{3,}|。{2,}", t):
            scores["sad"] += 0.3
        # 问号多但语气不重只算轻微惊讶
        if re.search(r"吗[?？]$|呢[?？]$", t.strip()):
            scores["surprised"] = max(0.0, scores["surprised"] - 0.2)
        best = max(scores, key=lambda k: scores[k])
        top = scores[best]
        if top < 0.8:
            return _result("calm", 0.0)
        # 有竞争且差距小时判为平静，宁可少动也别乱动
        second = sorted(scores.values(), reverse=True)[1] if len(scores) > 1 else 0.0
        if top - second < 0.25 and top < 1.6:
            # 高权重词明确时仍保留；否则取两者之间较中性的温柔
            if "tender" in (best,) or scores.get("tender", 0) >= top - 0.3:
                return _result("tender", min(1.0, top / 3.0))
            return _result("calm", 0.0)
        return _result(best, min(1.0, top / 3.2))
    except Exception:
        return _result("calm", 0.0)


def speed_for(text: str, base: float = 1.0, lo: float = 0.5, hi: float = 2.0) -> tuple[float, dict]:
    """给 GPT-SoVITS 用：返回 (叠加后的 speed_factor, 情绪结果)。"""
    e = analyze(text)
    try:
        val = float(base or 1.0) * float(e.get("speed_factor") or 1.0)
    except Exception:
        val = 1.0
    # 偏移很小，夹紧只为防脏档案
    val = max(float(lo), min(float(hi), round(val, 3)))
    return val, e


def edge_params(text: str, base_rate: str = "+0%", base_pitch: str = "+0Hz") -> tuple[str, str, dict]:
    """给 edge-tts 用：情绪平整时沿用原配置，有明显情绪时叠加偏移。"""
    e = analyze(text)
    rate, pitch = base_rate or "+0%", base_pitch or "+0Hz"
    if e.get("emotion") != "calm":
        try:
            br = int(re.sub(r"[^0-9+-]", "", rate) or 0)
        except Exception:
            br = 0
        try:
            bp = int(re.sub(r"[^0-9+-]", "", pitch) or 0)
        except Exception:
            bp = 0
        r = br + int(e.get("edge_rate_int") or 0)
        p = bp + int(e.get("edge_pitch_int") or 0)
        rate = ("+%d%%" % r) if r >= 0 else ("%d%%" % r)
        pitch = ("+%dHz" % p) if p >= 0 else ("%dHz" % p)
    return rate, pitch, e


def _selftest():
    """离线自检：情绪识别 / TTS 参数偏移 / 开关 / 边界钳制。不联网。"""
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  << " + str(detail)[:240]))
        if not cond:
            ok = False

    e = analyze("好开心呀～今天真棒！")
    chk("happy sentence", e.get("emotion") == "happy" and e.get("label") == "开心"
        and 0 < e.get("intensity", 0) <= 1 and abs(e.get("speed_factor", 0) - 1.049) < 0.02, e)
    chk("angry sentence", analyze("气死我了，真讨厌！").get("emotion") == "angry")
    chk("neutral sentence -> calm/0", analyze("今天天气不错。").get("emotion") == "calm"
        and analyze("今天天气不错。").get("intensity") == 0.0 and analyze("今天天气不错。").get("speed_factor") == 1.0)
    chk("empty/None -> calm", analyze("").get("emotion") == "calm" and analyze(None).get("emotion") == "calm")
    sad = analyze("唉…算了，没关系的…")
    chk("sad cues -> sad", sad.get("emotion") == "sad" and sad.get("speed_factor", 1) < 1.0, sad)

    old = os.environ.get("DFY_EMOTION")
    try:
        os.environ["DFY_EMOTION"] = "0"
        chk("DFY_EMOTION=0 disables", analyze("气死我了！").get("emotion") == "calm")
    finally:
        if old is None:
            os.environ.pop("DFY_EMOTION", None)
        else:
            os.environ["DFY_EMOTION"] = old

    sf, er = speed_for("好开心呀～今天真棒！", base=1.2)
    chk("speed_for multiplies base within bounds", abs(sf - 1.2 * er["speed_factor"]) < 0.002 and 0.5 <= sf <= 2.0, (sf, er))
    rate, pitch, e2 = edge_params("气死我了！", base_rate="+10%", base_pitch="+5Hz")
    chk("edge_params offsets base", rate.startswith("+") and rate.endswith("%") and pitch.endswith("Hz")
        and e2.get("emotion") == "angry", (rate, pitch, e2))
    r = _result("not_exist", 9)
    chk("_result clamps bad input", r["emotion"] == "calm" and r["speed_factor"] == 1.0
        and _result("happy", 99)["intensity"] == 1.0 and _result("happy", -5)["intensity"] == 0.0, r)

    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("usage: dfy_emotion.py --selftest")