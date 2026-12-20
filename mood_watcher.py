# -*- coding: utf-8 -*-
"""
大肥鱼 · 情绪守望者（独立后台进程）
每 20 秒采样一次：更新情绪(mood.json)、检测事件；
有事件就把一句反应写进桌宠气泡(pet_say.txt)。不弹窗、不碰桌宠本体、不调大模型，开销极低。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mood_engine as eng

INTERVAL = 20        # 秒；纯本地 ctypes，开销小

# 事件 → 开口紧迫度（类脑总线的 urgency）：用户回来/高负载这类值得打断，关闭窗口之类只算低优
URGENCY = {
    "user_back": 0.85, "high_load": 0.60, "late_night": 0.65, "high_ping": 0.50,
    "unlock": 0.50, "online": 0.45, "lock": 0.40, "offline": 0.40,
    "user_leave": 0.40, "desktop_add": 0.35,
}


_LAST_BOOST = 1.0   # 类脑四期 P1：预测误差对情绪信号的加成（由主循环每轮更新）


def _mood_pred_boost():
    """预测误差驱动显著性：当前情绪相对自身 EWMA 基线偏离越大，事件紧迫度加成越高（1.0~1.3）。"""
    try:
        import dfy_prederr as pe
        md = (eng.read_mood() or {}).get("mood") or {}
        b = 1.0
        for k in ("excitement", "fatigue"):
            if k in md:
                r = pe.observe_boost("mood_" + k, md[k])
                b = max(b, float(r.get("boost") or 1.0))
        return b
    except Exception:
        return 1.0


def _allow(event, boost=1.0):
    """过统一显著性总线；总线关着/异常一律放行（保持旧行为）。"""
    try:
        import dfy_salience as S
        if not S.is_enabled():
            return True
        urg = min(0.95, float(URGENCY.get(event, 0.55)) * float(boost or 1.0))
        p = S.propose("mood_event", urgency=urg, kind=event, channel="pet")
        if not p.get("id"):
            return True
        c = S.claim(p["id"])
        return bool(c.get("accepted"))
    except Exception:
        return True


def main():
    global _LAST_BOOST
    time.sleep(60)    # 开机先等系统稳定
    while True:
        try:
            for event in eng.tick():
                line = eng.say_for(event)
                if line and _allow(event, _LAST_BOOST):
                    eng.deliver(line)
            _LAST_BOOST = _mood_pred_boost()
        except Exception:
            pass      # 任一采样失败不影响下一轮
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
