# -*- coding: utf-8 -*-
"""AI 创作：文生图，作品落在 <DATA>/create。

引擎用百炼「通义万相」——Key 与聊天分开配：优先读 cloud_config.json 的
`dashscope_api_key`，其次环境变量 DASHSCOPE_API_KEY；只有聊天本身也走百炼
（base_url 含 dashscope.aliyuncs.com）时才复用 `api_key`，避免把 DeepSeek 等
别家的 Key 误打到百炼报 InvalidApiKey。
实测 wanx2.1-t2i-turbo 1024 图 9~13 秒、plus 约 17 秒。

为什么不做本地 SD：本机出 1024 图要先起 WebUI、跑几十秒，日常"说一句出张图"
的体验差得远；本地 Forge/SD 留作可选后端（BACKENDS 里先只放云）。
"""
import base64
import io
import json
import os
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("DFY_DATA_DIR") or os.path.join(HERE, "data")
ROOT = os.path.join(DATA, "create")
INDEX = os.path.join(ROOT, "index.jsonl")

API = "https://dashscope.aliyuncs.com/api/v1"
MODELS = {
    "turbo": "wanx2.1-t2i-turbo",   # 快，日常够用
    "plus": "wanx2.1-t2i-plus",     # 慢一点，细节好
}
SIZES = {
    "1:1": "1024*1024",
    "3:4": "960*1280",
    "4:3": "1152*864",
    "16:9": "1280*720",
}
TIMEOUT = 240          # 单次出图最多等多久（秒）
POLL = 3.0


def _cfg():
    """程序目录里的默认配置 + 数据目录里的用户配置；数据目录优先（用户改的是这份）。"""
    merged = {}
    for p in (os.path.join(HERE, "cloud_config.json"),
              os.path.join(DATA, "cloud_config.json")):
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                merged.update(d)
        except Exception:
            continue
    return merged


def _key():
    """百炼出图 Key：dashscope_api_key（或环境变量）优先，聊天也走百炼才复用 api_key。"""
    cfg = _cfg()
    for name in ("dashscope_api_key", "create_api_key"):
        v = str(cfg.get(name) or "").strip()
        if v:
            return v
    v = str(os.environ.get("DASHSCOPE_API_KEY") or "").strip()
    if v:
        return v
    base = str(cfg.get("base_url") or "")
    if "dashscope.aliyuncs.com" in base:
        return str(cfg.get("api_key") or "").strip()
    return ""


def _req(path, body=None, async_hdr=False, timeout=40):
    key = _key()
    if not key:
        raise RuntimeError("没配百炼出图 Key：在 cloud_config.json 加 dashscope_api_key"
                           "（或设环境变量 DASHSCOPE_API_KEY）；它和聊天 Key 分开")
    headers = {"Authorization": "Bearer " + key}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    if async_hdr:
        headers["X-DashScope-Async"] = "enable"
    req = urllib.request.Request(API + path, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


# 百炼的错误码翻译成人话：原文是英文长句 + 帮助链接，界面上没法看
HINTS = {
    "Arrearage": "百炼账号欠费或免费额度用尽（聊天模型也走这把 key，会一起停）。"
                 "去阿里云百炼控制台充值/查用量后再试",
    "InvalidApiKey": "百炼 Key 无效：检查 cloud_config.json 的 dashscope_api_key（别把 DeepSeek 等别家的 Key 填进来）",
    "InvalidParameter": "参数不对（模型名或尺寸不被接受）",
    "DataInspectionFailed": "提示词被内容审核拦了，换个说法",
    "Throttling": "调用太频繁，等几秒再点",
    "ModelNotFound": "这个模型没开通，去百炼控制台开通万相文生图",
}


def _err(e):
    """把 HTTPError 的 body 翻成人话。"""
    try:
        body = e.read().decode()
        j = json.loads(body)
        code = j.get("code") or "HTTP %s" % e.code
        msg = j.get("message") or body[:200]
        hint = HINTS.get(code)
        return "%s：%s" % (hint or msg, code) if hint else "%s: %s" % (code, msg)
    except Exception:
        return "HTTP %s" % getattr(e, "code", e)


def _ensure():
    os.makedirs(ROOT, exist_ok=True)


def _save(url, name):
    _ensure()
    p = os.path.join(ROOT, name)
    with urllib.request.urlopen(url, timeout=120) as r:
        data = r.read()
    with open(p, "wb") as f:
        f.write(data)
    return p


def generate(prompt, ratio="1:1", model="turbo", n=1):
    """同步出一张/几张图，返回文件路径列表。前端调用会等这么久，别在 UI 线程想别的。"""
    prompt = (prompt or "").strip()
    if not prompt:
        return {"ok": False, "error": "提示词是空的"}
    if len(prompt) > 800:
        prompt = prompt[:800]
    size = SIZES.get(ratio) or SIZES["1:1"]
    m = MODELS.get(model) or MODELS["turbo"]
    try:
        n = max(1, min(4, int(n or 1)))
    except Exception:
        n = 1
    t0 = time.time()
    try:
        d = _req("/services/aigc/text2image/image-synthesis",
                 {"model": m, "input": {"prompt": prompt},
                  "parameters": {"size": size, "n": n}}, async_hdr=True)
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": _err(e)}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    out = d.get("output") or {}
    tid = out.get("task_id")
    if not tid:
        return {"ok": False, "error": json.dumps(d, ensure_ascii=False)[:300]}
    stamp = time.strftime("%Y%m%d-%H%M%S")
    files = []
    while time.time() - t0 < TIMEOUT:
        time.sleep(POLL)
        try:
            g = _req("/tasks/" + tid)
        except urllib.error.HTTPError as e:
            return {"ok": False, "error": _err(e), "task": tid}
        o = g.get("output") or {}
        st = o.get("task_status")
        if st == "SUCCEEDED":
            for i, r in enumerate(o.get("results") or []):
                u = r.get("url")
                if not u:
                    continue
                ext = ".png"
                low = u.lower()
                if ".jpeg" in low or ".jpg" in low:
                    ext = ".jpg"
                files.append(_save(u, "%s-%d%s" % (stamp, i + 1, ext)))
            if not files:
                return {"ok": False, "error": "任务成功但没拿到图片地址"}
            rec = {"ts": int(time.time()), "prompt": prompt, "ratio": ratio,
                   "size": size, "model": m, "files": [os.path.basename(f) for f in files],
                   "ms": int((time.time() - t0) * 1000)}
            try:
                with open(INDEX, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except Exception:
                pass
            return {"ok": True, "files": files, "names": rec["files"],
                    "ms": rec["ms"], "prompt": prompt, "size": size, "model": m}
        if st in ("FAILED", "CANCELED", "UNKNOWN"):
            msg = o.get("message") or o.get("code") or st
            return {"ok": False, "error": str(msg)[:300], "task": tid}
    return {"ok": False, "error": "等了 %d 秒还没出图（任务 %s）" % (TIMEOUT, tid), "task": tid}


def listing(limit=60):
    """最近的作品，新→旧。"""
    _ensure()
    rows = []
    try:
        names = [n for n in os.listdir(ROOT) if n.lower().endswith((".png", ".jpg", ".jpeg"))]
    except Exception:
        names = []
    names.sort(reverse=True)
    metas = {}
    try:
        with open(INDEX, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                for nm in r.get("files") or []:
                    metas[nm] = r
    except Exception:
        pass
    for n in names[:max(1, int(limit))]:
        p = os.path.join(ROOT, n)
        try:
            st = os.stat(p)
        except Exception:
            continue
        meta = metas.get(n) or {}
        rows.append({"name": n, "size": st.st_size, "mtime": int(st.st_mtime),
                     "prompt": meta.get("prompt") or "", "ratio": meta.get("ratio") or ""})
    return {"ok": True, "rows": rows, "dir": ROOT, "total": len(names)}


def image_b64(name, max_w=1280):
    """给界面显示用：重编码成 jpeg，1.5MB 的 png 压到两三百 KB，传 JSON 不卡。"""
    name = os.path.basename(str(name or ""))
    p = os.path.join(ROOT, name)
    if not name or not os.path.exists(p):
        return {"ok": False, "error": "文件不在了"}
    try:
        from PIL import Image
        im = Image.open(p).convert("RGB")
        if im.width > max_w:
            im = im.resize((max_w, int(im.height * max_w / im.width)), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=88)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return {"ok": True, "b64": b64, "w": im.width, "h": im.height}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def thumb_b64(name, max_w=320):
    return image_b64(name, max_w=max_w)


def thumbs(limit=12):
    """历史缩略图一把取回，省得前端为了一张张小图打十几次接口。"""
    rows = listing(limit).get("rows") or []
    out = []
    for r in rows:
        b = thumb_b64(r["name"], max_w=320)
        if b.get("ok"):
            out.append({"name": r["name"], "b64": b["b64"], "prompt": r.get("prompt") or ""})
    return {"ok": True, "rows": out}


def info():
    _ensure()
    n = 0
    try:
        n = len([x for x in os.listdir(ROOT) if x.lower().endswith((".png", ".jpg", ".jpeg"))])
    except Exception:
        pass
    return {"ok": True, "dir": ROOT, "count": n,
            "models": [{"id": k, "name": v} for k, v in MODELS.items()],
            "sizes": list(SIZES.keys()), "hasKey": bool(_key())}


def open_dir():
    try:
        _ensure()
        os.startfile(ROOT)
        return {"ok": True, "dir": ROOT}
    except Exception as e:
        return {"ok": False, "error": str(e)}