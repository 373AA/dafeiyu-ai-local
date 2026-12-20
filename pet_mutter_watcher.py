# -*- coding: utf-8 -*-
"""
大肥鱼 · 碎碎念守望者（独立进程）

每隔 mutterMin 分钟，用大肥鱼 persona 模型（dfy_models.chat("persona")，
自动跟随 11435 代理与当前模型档，和主程序 pet_mutter() 同源）生成一句短念叨，
然后两条腿送达桌宠：

  1) 覆盖写 <CACHE>/pet_say.txt —— 桌宠喂话桥的文件通道 / 旧契约兜底；
  2) 桌宠喂话桥在跑时即时 POST http://127.0.0.1:19399/say —— 不用等文件轮询。

桥内部对同一文本有短窗去重，文件 + HTTP 不会让桌宠重复弹两次。
本脚本不弹窗、不碰桌宠本体；桌宠没开时 HTTP 静默失败，只留文件。
"""
import os, sys, json, time, datetime, urllib.request, re

import dfy_paths as _paths

_DATA_DIR = _paths.data_dir()
_CACHE_DIR = _paths.cache_dir()
ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

SETTINGS = os.path.join(ROOT, "ds图片", "settings.json")
MEMORY = os.path.join(_DATA_DIR, "memory.json")
SAY_FILE = os.path.join(_CACHE_DIR, "pet_say.txt")
# 桌宠进程内 dfy_bridge 的本机喂话接口；置空 DFY_PET_SAY_URL 可关掉 HTTP。
PET_SAY_URL = os.environ.get("DFY_PET_SAY_URL", "http://127.0.0.1:19399/say")

# 本机回环绝不走系统代理（Clash 的 http_proxy 会把 127.0.0.1 也塞进代理导致 502）。
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def read_settings():
    try:
        return json.load(open(SETTINGS, encoding="utf-8"))
    except Exception:
        return {}


def mutter_minutes():
    try:
        v = int(read_settings().get("mutterMin", "20"))
        return max(5, min(180, v))
    except Exception:
        return 20


def load_facts():
    try:
        m = json.load(open(MEMORY, encoding="utf-8"))
        return "；".join((m.get("facts") or [])[-10:])
    except Exception:
        return ""


def ask_model():
    now = datetime.datetime.now(); h = now.hour
    tz = "凌晨" if h < 6 else "早上" if h < 11 else "中午" if h < 14 else "下午" if h < 18 else "晚上" if h < 23 else "深夜"
    facts = load_facts()
    prompt = (
        "你是大肥鱼，一个像女儿一样住在用户电脑里的本地AI，"
        "现在是" + tz + str(h) + "点。请用一句不超过30字、自然亲昵、像女儿在旁边自言自语的话："
        "可以提醒休息/喝水/早睡，或结合你知道的用户近况给点小建议；深夜要催他睡觉。"
        "只输出那句话本身，不要引号、不要解释、不要思考过程。\n"
        "你对用户的了解：" + (facts or "你还不太了解他")
    )
    # 延迟导入：dfy_models 跟随主程序的 api_base / 模型档 / persona 配置。
    import dfy_models
    txt = (dfy_models.chat(
        "persona", [{"role": "user", "content": prompt}], max_tokens=80) or "").strip()
    txt = re.sub(r"<think>[\s\S]*?</think>", "", txt).strip().strip('"').strip()
    return txt[:80] if txt else ""


def push_http(line, timeout=3):
    """即时推给桌宠喂话桥；桌宠没启动 / 端口不通时静默返回 False。"""
    if not PET_SAY_URL:
        return False
    try:
        body = json.dumps(
            {"text": line, "duration_ms": 6000}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            PET_SAY_URL, data=body,
            headers={"Content-Type": "application/json; charset=utf-8"})
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as r:
            r.read()
        return True
    except Exception:
        return False


def deliver(line):
    # 1) 文件通道（覆盖写；桌宠文件监听与旧链路都认它）
    try:
        os.makedirs(os.path.dirname(SAY_FILE), exist_ok=True)
        with open(SAY_FILE, "w", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass
    # 2) 即时 HTTP（桥的短窗去重会压掉与文件通道重复的同一句）
    push_http(line)


def assoc_line():
    """资料库自主联想出口：push_pet 开且门控允许时，取一条未展示候选。

    真正取用即标记 surfaced；异常静默回退到普通碎碎念，不影响桌宠。"""
    try:
        import dfy_assoc as A
        c = A.cfg()
        if not c.get("push_pet") or not c.get("enabled", True):
            return ""
        if A.in_quiet_hours(datetime.datetime.now().hour, c):
            return ""
        it = A.latest_unseen()
        if not it:
            return ""
        line = A.pop_line()
        if line:
            A.mark_surfaced(it.get("cid"))
        return line
    except Exception:
        return ""


def _has_assoc():
    """有没有可推给桌宠的联想候选（只看不取；真取要等显著性总线放行）。"""
    try:
        import dfy_assoc as A
        c = A.cfg()
        if not c.get("push_pet") or not c.get("enabled", True):
            return False
        if A.in_quiet_hours(datetime.datetime.now().hour, c):
            return False
        return bool(A.latest_unseen())
    except Exception:
        return False


def _think_once():
    """一轮：联想优先、否则普通碎碎念；总线在听就先提案，胜出才生成/投递。"""
    bus = None
    try:
        import dfy_salience as S
        if S.is_enabled():
            bus = S
    except Exception:
        bus = None
    if bus is None:
        line = assoc_line() or ask_model()
        if line:
            deliver(line)
        return {"sent": bool(line)}
    src = "assoc" if _has_assoc() else "mutter"
    p = bus.propose(src, urgency=(0.62 if src == "assoc" else 0.35), kind=src, channel="pet")
    if not p.get("id"):
        line = assoc_line() or ask_model()
        if line:
            deliver(line)
        return {"sent": bool(line)}
    c = bus.claim(p["id"])
    if not c.get("accepted"):
        return {"sent": False, "gate": c}
    line = (assoc_line() if src == "assoc" else "") or ask_model()
    if line:
        deliver(line)
    return {"sent": bool(line), "src": src}


def main():
    time.sleep(90)  # 开机后先等 90 秒
    while True:
        try:
            _think_once()
        except Exception:
            pass  # 模型/代理没就绪就静默跳过，下一轮再试
        time.sleep(mutter_minutes() * 60)


if __name__ == "__main__":
    main()
