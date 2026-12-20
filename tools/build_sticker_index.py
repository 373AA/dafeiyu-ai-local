# -*- coding: utf-8 -*-
"""
重建「大肥鱼哈基米表情包」本地索引 index.json（322 张）。

数据来自两处公开源（与 plugins/nekowhale_stickers.py 的字段契约一致）：
  1. 标注 meta：npm 包 dsh-nekowhale-stickers 内 meta/nekowhale.json
     （情绪 / 标签 / 使用场景 / 画面描述 / 梗 / 方向 / 英文）
  2. 资源清单：https://kiriyuki.com/api/kit/nekowhale
     （pack / file / hash / bytes / w / h / code；hash = 文件 SHA1 前 12 位）

图片本身不下载，运行时由插件按需拉取并缓存到 gif/<hash>.gif。

用法：
  python tools/build_sticker_index.py
  python tools/build_sticker_index.py --out G:\\dafeiyu_v2\\data\\plugins\\nekowhale_stickers\\index.json
  python tools/build_sticker_index.py --proxy http://127.0.0.1:7897

代理也可走环境变量 HTTPS_PROXY / HTTP_PROXY；kiriyuki.com 通常可直连，
npm registry 在国内可能需要代理。
"""
import argparse
import io
import json
import os
import sys
import tarfile
import time
import urllib.request

KIT_URL = "https://kiriyuki.com/api/kit/nekowhale"
NPM_LATEST = "https://registry.npmjs.org/dsh-nekowhale-stickers/latest"
UA = "DaFeiYuAI-nekowhale-index-builder (+local)"


def _opener(proxy):
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler(
            {"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def _get_json(opener, url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with opener.open(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw.decode("utf-8"))


def _fetch_meta_from_npm(opener):
    """下载 npm tarball，取出 package/meta/nekowhale.json。"""
    info = _get_json(opener, NPM_LATEST)
    tarball = (info.get("dist") or {}).get("tarball")
    if not tarball:
        raise RuntimeError("npm latest 缺少 dist.tarball")
    req = urllib.request.Request(tarball, headers={"User-Agent": UA})
    with opener.open(req, timeout=180) as r:
        blob = r.read()
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
        for m in tf.getmembers():
            if m.name.endswith("meta/nekowhale.json") and m.isfile():
                f = tf.extractfile(m)
                if f:
                    return json.loads(f.read().decode("utf-8"))
    raise RuntimeError("npm 包内未找到 meta/nekowhale.json")


def build(meta, kit):
    if not isinstance(meta, dict) or not isinstance(meta.get("stickers"), list):
        raise RuntimeError("meta.stickers 不是列表")
    items_meta = meta["stickers"]
    mani = {}
    for it in (kit.get("items") or []):
        if it.get("id"):
            mani[it["id"]] = it

    items = []
    missing = []
    for s in items_meta:
        sid = s.get("id", "")
        if not sid:
            continue
        m = mani.get(sid)
        if not m:
            missing.append(sid)
            # 没有资源清单也尽量按 id 推导，保证不丢标注
            pack = sid.split("/")[0] if "/" in sid else ""
            stem = sid.split("/")[-1]
            m = {"pack": pack, "file": stem + ".gif", "name": stem.split("_")[-1],
                 "code": "", "hash": s.get("hash", ""), "bytes": 0, "w": 0, "h": 0}
        items.append({
            "id": sid,
            "pack": m.get("pack", ""),
            "name": m.get("name", ""),
            "code": m.get("code", ""),
            "emotion": s.get("emotion", "") or "",
            "tags": list(s.get("tags") or []),
            "use": s.get("use", "") or "",
            "desc": s.get("desc", "") or "",
            "meme": s.get("meme", "") or "",
            "dir": s.get("dir", "") or "",
            "text": s.get("text", "") or "",
            "en": s.get("en", "") or "",
            "file": m.get("file", ""),
            "hash": s.get("hash") or m.get("hash", ""),
            "bytes": m.get("bytes", 0) or 0,
            "w": m.get("w", 0) or 0,
            "h": m.get("h", 0) or 0,
        })

    return {
        "version": "kit-%s/meta-%s" % (kit.get("version", ""), meta.get("version", "")),
        "built": int(time.time()),
        "total": len(items),
        "emotions": list(meta.get("emotions") or []),
        "items": items,
    }, missing


def default_out():
    data = os.environ.get("DFY_DATA_DIR")
    if not data:
        data = r"G:\dafeiyu_v2\data" if os.path.isdir(r"G:\dafeiyu_v2\data") else os.path.join(
            os.path.expanduser("~"), "AppData", "Roaming", "大肥鱼AI", "data")
    return os.path.join(data, "plugins", "nekowhale_stickers", "index.json")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=default_out())
    ap.add_argument("--proxy", default=os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or "")
    args = ap.parse_args()

    opener = _opener(args.proxy)
    print("[1/3] 拉取 kiriyuki 清单 %s ..." % KIT_URL)
    kit = _get_json(opener, KIT_URL)
    print("      kit v%s, %d items, gif_base=%s" % (
        kit.get("version"), len(kit.get("items") or []), kit.get("gif_base")))

    print("[2/3] 拉取 npm 标注 meta ...")
    meta = _fetch_meta_from_npm(opener)
    print("      meta v%s, %d stickers, %d emotions" % (
        meta.get("version"), len(meta.get("stickers") or []), len(meta.get("emotions") or [])))

    print("[3/3] 合并 ...")
    idx, missing = build(meta, kit)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    tmp = args.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(idx, f, ensure_ascii=False)
    os.replace(tmp, args.out)
    print("OK -> %s" % args.out)
    print("total=%d emotions=%d missing_in_kit=%d" % (
        idx["total"], len(idx["emotions"]), len(missing)))
    for sid in missing[:10]:
        print("  missing:", sid)


if __name__ == "__main__":
    sys.exit(main())
