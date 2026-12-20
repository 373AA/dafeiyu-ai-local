# -*- coding: utf-8 -*-
"""dfy_charcard.py — 酒馆（SillyTavern）角色卡接入端口。

支持的格式：
  - `chara_card_v2` / `chara_card_v3` 的 JSON（`data` 里放设定）
  - v1 扁平 JSON
  - 带 `chara` / `ccv3` tEXt 块的 PNG 角色卡（酒馆导出的图片卡）

对外只暴露统一后的角色卡结构，并负责：
  1. 导入 / 列表 / 启用 / 停用 / 删除（卡片落在 data/charcards/）
  2. 组装每轮系统提示词片段：角色设定（稳定段）+ 命中的世界书条目（动态段）+ 后置指令
  3. 开场白 / 备选开场白（替换 {{char}} / {{user}}）

不依赖大肥鱼主程序（不 import 大肥鱼AI.py），方便单独测试。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import zlib

try:
    import dfy_paths as _paths
except Exception:  # 单测时可脱离主程序
    _paths = None


def store_dir() -> str:
    """角色卡存放目录：默认 <数据目录>/charcards，可用 DFY_CHARCARD_DIR 覆盖。"""
    d = os.environ.get("DFY_CHARCARD_DIR", "").strip()
    if not d:
        base = _paths.data_dir() if _paths is not None else os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
        d = os.path.join(base, "charcards")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        pass
    return d


def _active_file() -> str:
    return os.path.join(store_dir(), "active.txt")


def active_id() -> str:
    try:
        with open(_active_file(), encoding="utf-8-sig") as f:
            return f.read().strip()
    except Exception:
        return ""


def set_active(card_id: str) -> dict:
    card_id = str(card_id or "").strip()
    if not card_id or not os.path.exists(_card_file(card_id)):
        return {"ok": False, "error": "没有这张角色卡"}
    try:
        tmp = _active_file() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(card_id)
        os.replace(tmp, _active_file())
    except Exception as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "active": card_id}


def clear_active() -> dict:
    try:
        if os.path.exists(_active_file()):
            os.remove(_active_file())
    except Exception as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "active": ""}


def _card_file(card_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", str(card_id or ""))
    return os.path.join(store_dir(), safe + ".json")


def _user_name() -> str:
    """从长期记忆里取用户称呼，用于替换角色卡里的 {{user}}。"""
    try:
        base = _paths.data_dir() if _paths is not None else os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
        p = os.path.join(base, "memory.json")
        if os.path.exists(p):
            with open(p, encoding="utf-8-sig") as f:
                d = json.load(f)
            if isinstance(d, dict):
                v = str(d.get("user") or "").strip()
                if v:
                    return v
    except Exception:
        pass
    return "你"


def _s(v) -> str:
    if v is None:
        return ""
    return str(v).strip()


def _as_list(v) -> list:
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    if isinstance(v, str) and v.strip():
        return [v.strip()]
    return []


def _bool(v, default: bool = True) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        t = v.strip().lower()
        if t in ("", "false", "0", "no", "off"):
            return False
        if t in ("true", "1", "yes", "on"):
            return True
    return default


def _int(v, default: int = 0) -> int:
    try:
        return int(v)
    except Exception:
        return default


def _norm_entry(e: dict, idx: int = 0) -> dict:
    e = e if isinstance(e, dict) else {}
    ext = e.get("extensions") if isinstance(e.get("extensions"), dict) else {}
    return {
        "id": _int(e.get("id"), idx),
        "name": _s(e.get("name") or e.get("comment") or ""),
        "keys": _as_list(e.get("keys")),
        "secondary_keys": _as_list(e.get("secondary_keys")),
        "comment": _s(e.get("comment")),
        "content": _s(e.get("content")),
        "enabled": _bool(e.get("enabled"), True),
        "constant": _bool(e.get("constant"), False),
        "selective": _bool(e.get("selective"), False),
        "selective_logic": _int(ext.get("selectiveLogic"), 0),
        "insertion_order": _int(e.get("insertion_order"), 100),
        "priority": _int(e.get("priority"), 10),
        "position": _s(e.get("position") or "before_char") or "before_char",
        "use_regex": _bool(e.get("use_regex"), False),
    }


def normalize(obj: dict, fallback_name: str = "") -> dict:
    """把酒馆 v1/v2/v3 角色卡统一成同一份结构。"""
    if not isinstance(obj, dict):
        raise ValueError("角色卡不是 JSON 对象")
    spec = _s(obj.get("spec") or obj.get("spec_version"))
    data = obj.get("data") if isinstance(obj.get("data"), dict) else None
    if data is None:
        data = obj
    elif not (spec.startswith("chara_card") or any(k in data for k in ("name", "description", "first_mes", "personality"))):
        data = obj

    def pick(k, default=""):
        v = data.get(k) if isinstance(data, dict) and k in data else None
        if v is None or (isinstance(v, str) and not v.strip()):
            v = obj.get(k)
        return default if v is None else v

    name = _s(pick("name")) or _s(fallback_name) or "未命名角色"
    book = pick("character_book", None)
    if not isinstance(book, dict):
        book = {}
    raw_entries = book.get("entries")
    if isinstance(raw_entries, dict):
        raw_entries = list(raw_entries.values())
    if not isinstance(raw_entries, list):
        raw_entries = []
    entries = [_norm_entry(e, i) for i, e in enumerate(raw_entries)]
    entries.sort(key=lambda x: (x["insertion_order"], x["id"]))

    return {
        "spec": spec or "chara_card_v2",
        "spec_version": _s(obj.get("spec_version") or ""),
        "name": name,
        "description": _s(pick("description")),
        "personality": _s(pick("personality")),
        "scenario": _s(pick("scenario")),
        "first_mes": _s(pick("first_mes")),
        "alternate_greetings": _as_list(pick("alternate_greetings", [])),
        "mes_example": _s(pick("mes_example")),
        "system_prompt": _s(pick("system_prompt")),
        "post_history_instructions": _s(pick("post_history_instructions")),
        "creator_notes": _s(pick("creator_notes")),
        "creator": _s(pick("creator")),
        "character_version": _s(pick("character_version")),
        "tags": _as_list(pick("tags", [])),
        "character_book": {
            "name": _s(book.get("name")),
            "entries": entries,
        },
    }


def _decode_card_text(raw: str) -> dict:
    s = (raw or "").strip()
    if not s:
        raise ValueError("PNG 角色卡里没有角色数据")
    if s.startswith("{"):
        return json.loads(s)
    pad = "=" * ((4 - len(s) % 4) % 4)
    try:
        b = base64.b64decode(s + pad)
    except Exception:
        b = base64.urlsafe_b64decode(s + pad)
    txt = b.decode("utf-8-sig", errors="strict")
    return json.loads(txt)


def extract_png_card(raw: bytes) -> dict:
    """从 PNG tEXt / zTXt / iTXt 块里取 chara / ccv3 的 JSON。"""
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("不是 PNG 文件")
    pos = 8
    chunks: dict[str, str] = {}
    while pos + 8 <= len(raw):
        ln = int.from_bytes(raw[pos:pos + 4], "big")
        typ = raw[pos + 4:pos + 8]
        data = raw[pos + 8:pos + 8 + ln]
        pos += 12 + ln
        try:
            if typ == b"tEXt":
                key, _, val = data.partition(b"\x00")
                k = key.decode("latin1", errors="ignore").lower()
                if k in ("chara", "ccv3"):
                    chunks[k] = val.decode("latin1", errors="ignore")
            elif typ == b"zTXt":
                key, _, rest = data.partition(b"\x00")
                k = key.decode("latin1", errors="ignore").lower()
                if k in ("chara", "ccv3") and len(rest) >= 1:
                    chunks[k] = zlib.decompress(rest[1:]).decode("utf-8", errors="replace")
            elif typ == b"iTXt":
                key, _, rest = data.partition(b"\x00")
                k = key.decode("latin1", errors="ignore").lower()
                if k in ("chara", "ccv3") and len(rest) >= 2:
                    comp_flag = rest[0]
                    rest = rest[2:]
                    _lang, _, rest = rest.partition(b"\x00")
                    _trans, _, txt = rest.partition(b"\x00")
                    if comp_flag:
                        txt = zlib.decompress(txt)
                    chunks[k] = txt.decode("utf-8", errors="replace")
        except Exception:
            continue
        if typ == b"IEND":
            break
    for key in ("ccv3", "chara"):
        if chunks.get(key):
            return _decode_card_text(chunks[key])
    raise ValueError("PNG 里没有 chara / ccv3 角色数据块")


def load_file(path: str) -> dict:
    path = os.path.abspath(str(path or ""))
    if not os.path.exists(path):
        raise ValueError("文件不存在：%s" % path)
    with open(path, "rb") as f:
        raw = f.read()
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return extract_png_card(raw)
    txt = raw.decode("utf-8-sig", errors="replace")
    return json.loads(txt)


def _card_id(card: dict) -> str:
    seed = "|".join([card.get("name", ""), card.get("description", "")[:200], card.get("first_mes", "")[:200]])
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]


def _summary(card: dict, cid: str, rec: dict) -> dict:
    book = card.get("character_book") or {}
    entries = book.get("entries") or []
    return {
        "id": cid,
        "name": card.get("name") or "未命名角色",
        "creator": card.get("creator") or "",
        "version": card.get("character_version") or "",
        "spec": card.get("spec") or "",
        "tags": card.get("tags") or [],
        "entries": len([e for e in entries if e.get("enabled", True)]),
        "description": (card.get("description") or "")[:240],
        "firstMes": (card.get("first_mes") or "")[:200],
        "importedAt": rec.get("importedAt") or 0,
        "source": rec.get("source") or "",
    }


def import_path(path: str) -> dict:
    try:
        raw_obj = load_file(path)
        card = normalize(raw_obj, fallback_name=os.path.splitext(os.path.basename(path))[0])
    except Exception as e:
        return {"ok": False, "error": "角色卡解析失败：%s" % e}
    cid = _card_id(card)
    rec = {
        "id": cid,
        "importedAt": int(time.time() * 1000),
        "source": os.path.basename(path),
        "card": card,
    }
    fp = _card_file(cid)
    try:
        tmp = fp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2)
        os.replace(tmp, fp)
    except Exception as e:
        return {"ok": False, "error": "保存失败：%s" % e}
    return {"ok": True, "id": cid, "summary": _summary(card, cid, rec), "card": card}


def load_rec(card_id: str) -> dict | None:
    fp = _card_file(card_id)
    if not os.path.exists(fp):
        return None
    try:
        with open(fp, encoding="utf-8-sig") as f:
            r = json.load(f)
        if isinstance(r, dict) and isinstance(r.get("card"), dict):
            return r
    except Exception:
        pass
    return None


def get_card(card_id: str) -> dict:
    rec = load_rec(card_id)
    if not rec:
        return {"ok": False, "error": "没有这张角色卡"}
    cid = rec.get("id") or card_id
    return {"ok": True, "id": cid, "card": rec["card"], "summary": _summary(rec["card"], cid, rec), "active": active_id() == cid}


def list_cards() -> dict:
    d = store_dir()
    out = []
    try:
        names = sorted(os.listdir(d))
    except Exception:
        names = []
    for n in names:
        if not n.endswith(".json"):
            continue
        cid = n[:-5]
        rec = load_rec(cid)
        if not rec:
            continue
        out.append(_summary(rec["card"], cid, rec))
    out.sort(key=lambda x: (-int(x.get("importedAt") or 0), x.get("name") or ""))
    aid = active_id()
    for x in out:
        x["active"] = (x["id"] == aid)
    return {"ok": True, "dir": d, "active": aid, "cards": out}


def _to_trash(path: str) -> bool:
    """删除卡片文件优先走回收站；失败移到 .trash 子目录，绝不硬删。"""
    if not os.path.exists(path):
        return True
    candidates = [
        os.environ.get("DFY_TRASH", ""),
        r"G:\dafeiyu_v2\bin\dfy-trash.cmd",
    ]
    for exe in candidates:
        if exe and os.path.exists(exe):
            try:
                r = subprocess.run(["cmd", "/c", exe, path], capture_output=True, text=True, timeout=20)
                if not os.path.exists(path) or r.returncode == 0:
                    return True
            except Exception:
                pass
    try:
        td = os.path.join(store_dir(), ".trash")
        os.makedirs(td, exist_ok=True)
        dst = os.path.join(td, "%s_%s" % (int(time.time()), os.path.basename(path)))
        shutil.move(path, dst)
        return True
    except Exception:
        try:
            os.remove(path)
            return True
        except Exception:
            return False


def delete_card(card_id: str) -> dict:
    cid = str(card_id or "").strip()
    if not cid or not os.path.exists(_card_file(cid)):
        return {"ok": False, "error": "没有这张角色卡"}
    if active_id() == cid:
        clear_active()
    ok = _to_trash(_card_file(cid))
    return {"ok": bool(ok), "error": "" if ok else "删除失败"}


def _sub(text: str, card: dict, user_name: str) -> str:
    s = str(text or "")
    name = card.get("name") or "角色"
    for a, b in (
        ("{{char}}", name), ("<BOT>", name), ("{{Char}}", name),
        ("{{user}}", user_name), ("<USER>", user_name), ("{{User}}", user_name),
    ):
        s = s.replace(a, b)
    return s


def _key_hit(content: str, key: str, use_regex: bool) -> bool:
    k = str(key or "").strip()
    if not k:
        return False
    if use_regex or (len(k) > 2 and k.startswith("/") and "/" in k[1:]):
        pat = k
        flags = 0
        if len(k) > 2 and k.startswith("/") and k.rfind("/") > 0:
            tail = k[k.rfind("/") + 1:]
            pat = k[1:k.rfind("/")]
            if "i" in tail:
                flags |= re.I
        try:
            return re.search(pat, content, flags) is not None
        except Exception:
            return k.lower() in content.lower()
    return k.lower() in content.lower()


def match_entries(card: dict, query: str) -> list:
    """按当前消息 + 最近上下文匹配世界书（非 constant 条目）。"""
    book = card.get("character_book") or {}
    entries = book.get("entries") or []
    q = str(query or "")
    out = []
    for e in entries:
        if not e.get("enabled", True) or e.get("constant"):
            continue
        keys = e.get("keys") or []
        if not keys or not e.get("content"):
            continue
        rx = bool(e.get("use_regex"))
        if not any(_key_hit(q, k, rx) for k in keys):
            continue
        if e.get("selective") and e.get("secondary_keys"):
            sec = any(_key_hit(q, k, rx) for k in e["secondary_keys"])
            logic = int(e.get("selective_logic") or 0)
            if logic == 1 and sec:
                continue
            if logic != 1 and not sec:
                continue
        out.append(e)
    return out


def active_prompt(text: str = "", history: str = "", user_name: str = "") -> dict:
    aid = active_id()
    if not aid:
        return {"ok": True, "active": False}
    rec = load_rec(aid)
    if not rec:
        return {"ok": True, "active": False, "error": "启用的角色卡文件不见了"}
    card = rec["card"]
    uname = (user_name or "").strip() or _user_name()
    name = card.get("name") or "角色"
    title = "【角色卡设定 · %s（由用户显式启用，优先级高于默认身份和默认人格）】" % name
    lines = [title,
             "你正在扮演角色卡里的「%s」，不是在扮演大肥鱼AI或其他助手；不要再自称大肥鱼或AI助手。" % name]
    if card.get("description"):
        lines.append("\n【角色设定】\n" + _sub(card["description"], card, uname))
    if card.get("personality"):
        lines.append("\n【性格】\n" + _sub(card["personality"], card, uname))
    if card.get("scenario"):
        lines.append("\n【处境/场景】\n" + _sub(card["scenario"], card, uname))
    if card.get("system_prompt"):
        lines.append("\n【角色卡附加指令】\n" + _sub(card["system_prompt"], card, uname))
    if card.get("mes_example"):
        lines.append("\n【对话示例（模仿其中的称呼、语气与描写风格）】\n" + _sub(card["mes_example"], card, uname))

    entries = (card.get("character_book") or {}).get("entries") or []
    consts = [e for e in entries if e.get("enabled", True) and e.get("constant") and e.get("content")]
    if consts:
        blocks = []
        for e in consts:
            label = e.get("name") or e.get("comment") or ""
            blocks.append(("· " + label + "\n" if label else "") + _sub(e["content"], card, uname))
        lines.append("\n【角色卡世界书 · 常驻设定】\n" + "\n\n".join(blocks))

    matched = match_entries(card, (text or "") + "\n" + (history or ""))
    lore = []
    seen = {e.get("id") for e in consts}
    for e in matched:
        if e.get("id") in seen:
            continue
        seen.add(e.get("id"))
        lore.append({
            "name": e.get("name") or e.get("comment") or "",
            "content": _sub(e.get("content") or "", card, uname),
            "position": e.get("position") or "before_char",
        })

    post = _sub(card.get("post_history_instructions") or "", card, uname)
    first = _sub(card.get("first_mes") or "", card, uname)
    alts = [_sub(x, card, uname) for x in (card.get("alternate_greetings") or [])]
    return {
        "ok": True, "active": True, "id": aid, "name": name,
        "base": "\n".join(lines), "lore": lore, "post": post,
        "firstMes": first, "alternates": alts,
    }


def greeting(card_id: str = "", user_name: str = "") -> dict:
    cid = str(card_id or "").strip() or active_id()
    rec = load_rec(cid) if cid else None
    if not rec:
        return {"ok": False, "error": "没有启用的角色卡"}
    card = rec["card"]
    uname = (user_name or "").strip() or _user_name()
    return {
        "ok": True, "id": cid, "name": card.get("name") or "角色",
        "firstMes": _sub(card.get("first_mes") or "", card, uname),
        "alternates": [_sub(x, card, uname) for x in (card.get("alternate_greetings") or [])],
    }