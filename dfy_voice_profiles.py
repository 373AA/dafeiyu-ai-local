# -*- coding: utf-8 -*-
"""按人物存档的音色配置：三引擎统一档案 + 人设绑定。

为什么单独一份档案：
  以前 GPT-SoVITS 的参考音频 / 参考台词 / 采样参数写死在单个模型目录的 config.json，
  要给另一个人物配音就得手改文件；edge / Kurena 也各走各的开关。这里把「一个人物用谁的声音、
  用什么参数」收成一条可复用档案，存在 <DFY_DATA_DIR>/voice_profiles.json。

档案结构（每条 profile）：
  id        唯一键（缺省按名称生成）
  name      人物名 / 显示名
  persona   绑定人设槽：global（主对话人设）/ work（工作任务人设）/ none（不绑定，仅当前档案）
  engine    用哪个引擎：edge | kurena | sovits
  edge      { voice: "zh-CN-XiaoxiaoNeural" }
  kurena    { voice, pitch, index_rate, protect, f0, rate }（RVC 覆盖参数）
  sovits    { model_dir, gpt_ckpt, sovits_pth, ref_audio, ref_text, text_lang,
              prompt_lang, port, speed_factor, top_k, top_p, temperature,
              repetition_penalty, seed, text_split_method }
  note      备注

解析优先级（resolve）：
  1. 传入人设槽且有绑定该槽的档案 → 用它；
  2. 否则用「当前档案」active；
  3. 都没有返回 None，由主程序退回旧 voice_engine 兼容路径。
"""
import json
import os
import re

# 与 dfy_sovits 同一套默认值；档案缺字段时兜底
SOVITS_DEFAULTS = {
    "version": "v2Pro",
    "device": "cuda",
    "is_half": True,
    "text_lang": "zh",
    "prompt_lang": "zh",
    "port": 9880,
    "speed_factor": 1.0,
    "top_k": 15,
    "top_p": 1.0,
    "temperature": 0.8,
    "repetition_penalty": 1.35,
    "seed": -1,
    "text_split_method": "cut5",
}

DEFAULT_MODEL_DIR = os.environ.get(
    "DFY_SOVITS_MODEL_DIR", r"G:\dafeiyu\models\gptsovits\olivia"
)

ENGINES = ("edge", "kurena", "sovits")
PERSONAS = ("global", "work", "none")


def _data_dir():
    return os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu_v2\data"


def path():
    return os.path.join(_data_dir(), "voice_profiles.json")


def _seed():
    """首份档案：把现有林离 SoVITS 配置收成一条 global 绑定档案。"""
    cfg = {}
    cfg_path = os.path.join(DEFAULT_MODEL_DIR, "config.json")
    try:
        if os.path.isfile(cfg_path):
            with open(cfg_path, encoding="utf-8") as f:
                cfg = json.load(f) or {}
    except Exception:
        cfg = {}
    sovits = dict(SOVITS_DEFAULTS)
    sovits.update({
        "model_dir": DEFAULT_MODEL_DIR,
        "gpt_ckpt": cfg.get("gpt_ckpt") or cfg.get("t2s_weights_path") or "gpt.ckpt",
        "sovits_pth": cfg.get("sovits_pth") or cfg.get("vits_weights_path") or "sovits.pth",
        "ref_audio": cfg.get("ref_audio") or "ref.wav",
        "ref_text": cfg.get("ref_text") or cfg.get("prompt_text") or "",
    })
    for k in ("version", "device", "is_half", "text_lang", "prompt_lang", "port",
              "speed_factor", "top_k", "top_p", "temperature", "repetition_penalty",
              "seed", "text_split_method"):
        if cfg.get(k) is not None:
            sovits[k] = cfg[k]
    prof = {
        "id": "olivia",
        "name": cfg.get("voice") or "林离",
        "persona": "global",
        "engine": "sovits",
        "edge": {"voice": "zh-CN-XiaoxiaoNeural"},
        "kurena": {"voice": "zh-CN-XiaoxiaoNeural", "pitch": 0, "index_rate": 0.6,
                   "protect": 0.33, "f0": "fcpe", "rate": 0},
        "sovits": sovits,
        "note": "",
    }
    return {"active": "olivia", "profiles": [prof]}


def _load():
    """每次现读；文件坏了退回种子，不抛。"""
    try:
        with open(path(), encoding="utf-8-sig") as f:
            d = json.load(f) or {}
        if not isinstance(d, dict):
            return _seed()
        if not isinstance(d.get("profiles"), list) or not d["profiles"]:
            return _seed()
        d.setdefault("active", "")
        return d
    except Exception:
        return _seed()


def _save(store):
    os.makedirs(_data_dir(), exist_ok=True)
    tmp = path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path())


def _slug(name):
    s = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", str(name).strip().lower()).strip("-")
    return s or "voice"


def normalize(raw):
    """规整一条档案：补默认、卡枚举、剔脏字段。"""
    r = dict(raw or {})
    engine = str(r.get("engine") or "edge").strip().lower()
    if engine not in ENGINES:
        engine = "edge"
    persona = str(r.get("persona") or "none").strip().lower()
    if persona not in PERSONAS:
        persona = "none"

    edge = dict(r.get("edge") or {})
    edge.setdefault("voice", "zh-CN-XiaoxiaoNeural")

    kurena = dict(r.get("kurena") or {})
    kurena.setdefault("voice", "zh-CN-XiaoxiaoNeural")
    kurena.setdefault("pitch", 0)
    kurena.setdefault("index_rate", 0.6)
    kurena.setdefault("protect", 0.33)
    kurena.setdefault("f0", "fcpe")
    kurena.setdefault("rate", 0)

    sovits = dict(SOVITS_DEFAULTS)
    sovits.update(r.get("sovits") or {})
    sovits["model_dir"] = sovits.get("model_dir") or DEFAULT_MODEL_DIR
    sovits.setdefault("gpt_ckpt", "gpt.ckpt")
    sovits.setdefault("sovits_pth", "sovits.pth")
    sovits.setdefault("ref_audio", "ref.wav")
    sovits.setdefault("ref_text", "")

    return {
        "id": str(r.get("id") or "").strip(),
        "name": str(r.get("name") or "未命名").strip(),
        "persona": persona,
        "engine": engine,
        "edge": edge,
        "kurena": kurena,
        "sovits": sovits,
        "note": str(r.get("note") or "").strip(),
    }


def _models_root():
    """GPT-SoVITS 音色模型根目录（每个子目录一个音色）。"""
    env = os.environ.get("DFY_SOVITS_ROOT")
    if env:
        return env
    return os.path.dirname(DEFAULT_MODEL_DIR)


def discover():
    """自动检测模型根目录下新增的 GPT-SoVITS 音色目录，缺档案就补一条。
    判定条件：目录里有 config.json + gpt.ckpt + sovits.pth（其余半成品目录忽略）。
    已建档的 model_dir 不重复建；返回本次新增的档案 id 列表。字段规则与 _seed 一致。"""
    root = _models_root()
    if not root or not os.path.isdir(root):
        return []
    store = _load()
    profs = store.get("profiles") or []
    known = set()
    for p in profs:
        if str(p.get("engine") or "").lower() != "sovits":
            continue
        md = (p.get("sovits") or {}).get("model_dir")
        if md:
            known.add(os.path.normcase(os.path.abspath(md)))
    added = []
    try:
        names = sorted(os.listdir(root))
    except Exception:
        return []
    for name in names:
        d = os.path.join(root, name)
        if not os.path.isdir(d):
            continue
        key = os.path.normcase(os.path.abspath(d))
        if key in known:
            continue
        cfg_path = os.path.join(d, "config.json")
        if not os.path.isfile(cfg_path):
            continue
        try:
            with open(cfg_path, encoding="utf-8-sig") as f:
                cfg = json.load(f) or {}
        except Exception:
            cfg = {}
        gpt = cfg.get("gpt_ckpt") or "gpt.ckpt"
        pth = cfg.get("sovits_pth") or "sovits.pth"
        if not (os.path.isfile(os.path.join(d, gpt)) and os.path.isfile(os.path.join(d, pth))):
            continue
        sovits = dict(SOVITS_DEFAULTS)
        sovits.update({
            "model_dir": d,
            "gpt_ckpt": gpt,
            "sovits_pth": pth,
            "ref_audio": cfg.get("ref_audio") or "ref.wav",
            "ref_text": cfg.get("ref_text") or cfg.get("prompt_text") or "",
        })
        for k in ("version", "device", "is_half", "text_lang", "prompt_lang", "port",
                  "speed_factor", "top_k", "top_p", "temperature", "repetition_penalty",
                  "seed", "text_split_method"):
            if cfg.get(k) is not None:
                sovits[k] = cfg[k]
        base = _slug(name)
        pid, n = base, 2
        used = {str(p.get("id") or "") for p in profs}
        while pid in used:
            pid = "%s-%d" % (base, n)
            n += 1
        prof = normalize({
            "id": pid,
            "name": str(cfg.get("voice") or "").strip() or name,
            "persona": "none",
            "engine": "sovits",
            "sovits": sovits,
            "note": "自动检测到的新音色",
        })
        profs.append(prof)
        known.add(key)
        added.append(pid)
    if added:
        store["profiles"] = profs
        try:
            _save(store)
        except Exception:
            pass
    return added


def list_profiles():
    try:
        discover()
    except Exception:
        pass
    store = _load()
    return [normalize(p) for p in store["profiles"]]


def get(pid):
    for p in list_profiles():
        if p["id"] == pid:
            return p
    return None


def save(profile):
    """新建或更新。缺 id 按名称生成；返回落盘后的档案。"""
    store = _load()
    prof = normalize(profile)
    if not prof["id"]:
        base = _slug(prof["name"])
        pid, n = base, 2
        while any(p.get("id") == pid for p in store["profiles"]):
            pid = "%s-%d" % (base, n)
            n += 1
        prof["id"] = pid
    else:
        pid = prof["id"]
    for i, p in enumerate(store["profiles"]):
        if p.get("id") == pid:
            store["profiles"][i] = prof
            break
    else:
        store["profiles"].append(prof)
    if not store.get("active"):
        store["active"] = pid
    _save(store)
    return prof


def delete(pid):
    store = _load()
    before = len(store["profiles"])
    store["profiles"] = [p for p in store["profiles"] if p.get("id") != pid]
    if store.get("active") == pid:
        store["active"] = store["profiles"][0]["id"] if store["profiles"] else ""
    _save(store)
    return {"ok": len(store["profiles"]) < before}


def activate(pid):
    store = _load()
    if not any(p.get("id") == pid for p in store["profiles"]):
        return {"ok": False, "msg": "档案不存在"}
    store["active"] = pid
    _save(store)
    return {"ok": True, "active": pid}


def active_id():
    return _load().get("active") or ""


def resolve(persona=None):
    """按人设槽解析当前该用的档案；没有就返回 None。"""
    store = _load()
    if persona:
        for p in store["profiles"]:
            if p.get("persona") == persona:
                return normalize(p)
    if store.get("active"):
        return get(store["active"])
    return None


def summary(prof):
    """给设置页下拉看的一句话摘要（不含敏感信息）。"""
    if not prof:
        return ""
    eng = prof["engine"]
    if eng == "edge":
        return "在线 · " + prof["edge"].get("voice", "")
    if eng == "kurena":
        return "RVC · " + prof["kurena"].get("voice", "")
    sv = prof["sovits"]
    return "SoVITS · " + os.path.basename(sv.get("model_dir") or "")
