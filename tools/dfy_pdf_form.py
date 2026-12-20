# -*- coding: utf-8 -*-
"""PDF 表单：枚举字段 / 填值（大肥鱼工作模式用，随 dfy-pdf-form 插件调用）。

依赖 pypdf（装在 G:\\dafeiyu_v2\\data\\pdf-kit，插件侧用 PYTHONPATH 指过去，
不动随包 Python 的 site-packages）。

用法：
    python dfy_pdf_form.py fields <in.pdf> [--pretty]
    python dfy_pdf_form.py fill <in.pdf> --values <values.json 或内联 JSON> \
        [--out <out.pdf>] [--flatten]

约定：
  · 输出一律是 UTF-8 JSON，stdout 一行；非 0 退出码表示失败，错误也在 JSON 里。
  · fill 不认识的字段名会原样回在 "unknown" 里，方便模型回去重新枚举，
    而不是静默丢掉（静默丢字段是这类工具最常见的坑）。
"""
import argparse
import json
import sys
from pathlib import Path

try:
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import ArrayObject, IndirectObject, NameObject
except Exception as exc:  # pragma: no cover
    print(json.dumps({"ok": False, "error": "pypdf 不可用: %s" % exc}, ensure_ascii=False))
    sys.exit(3)

FT_NAMES = {"/Tx": "text", "/Btn": "checkbox", "/Ch": "choice", "/Sig": "signature"}
FF_READONLY = 1
FF_REQUIRED = 2
FF_RADIO = 1 << 15
FF_PUSHBUTTON = 1 << 16


def _resolve(obj):
    while isinstance(obj, IndirectObject):
        obj = obj.get_object()
    return obj


def _text(v):
    if v is None:
        return ""
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return str(v)


def _walk(field, prefix, out, page_index):
    """递归走 /Fields 树，把终端字段摊平成一行一条。"""
    field = _resolve(field)
    if not isinstance(field, dict):
        return
    name = _text(field.get("/T"))
    full = (prefix + "." + name) if (prefix and name) else (name or prefix)
    kids = _resolve(field.get("/Kids")) or []
    ft = field.get("/FT")
    is_terminal = ft is not None and not any(_resolve(k).get("/T") for k in kids)
    if is_terminal:
        ft = _text(ft)
        ff = int(field.get("/Ff") or 0)
        kind = FT_NAMES.get(ft, ft.lstrip("/").lower())
        if kind == "checkbox" and (ff & FF_RADIO):
            kind = "radio"
        if kind == "checkbox" and (ff & FF_PUSHBUTTON):
            kind = "button"
        states = []
        # 只有按钮类字段的 /AP /N 才是「状态名 -> 外观」的字典；文本框的 /N 是
        # 外观流本身，硬读会读出一堆 BBox/Filter 之类的键，必须按类型分流。
        if kind in ("checkbox", "radio"):
            for holder in [field] + list(kids):
                holder = _resolve(holder)
                ap = _resolve(holder.get("/AP")) or {}
                normal = _resolve(ap.get("/N")) or {}
                if not isinstance(normal, dict):
                    continue
                for st in normal.keys():
                    st = _text(st).lstrip("/")
                    if st and st != "Off" and st not in states:
                        states.append(st)
        row = {
            "name": full,
            "type": kind,
            "value": _text(_resolve(field.get("/V"))),
            "required": bool(ff & FF_REQUIRED),
            "readOnly": bool(ff & FF_READONLY),
        }
        opt = _resolve(field.get("/Opt"))
        if opt:
            labels = []
            for o in opt:
                o = _resolve(o)
                if isinstance(o, list) and len(o) >= 2:  # [导出值, 显示标签]
                    labels.append("%s（值 %s）" % (_text(_resolve(o[1])), _text(_resolve(o[0]))))
                else:
                    labels.append(_text(o))
            row["options"] = labels
        # /V 对按钮类字段是状态名（/Off、/Yes），去掉斜杠更好读
        row["value"] = row["value"].lstrip("/")
        if states:
            row["states"] = states
        if page_index is not None:
            row["page"] = page_index + 1
        out.append(row)
        return
    for k in kids:
        _walk(k, full, out, page_index)


def _field_page_map(reader):
    """字段全名 -> 页码（1 起）。拿不到就不写。"""
    names = {}
    try:
        for i, page in enumerate(reader.pages):
            annots = _resolve(page.get("/Annots")) or []
            for a in annots:
                a = _resolve(a)
                if not isinstance(a, dict):
                    continue
                if _text(a.get("/Subtype")) != "/Widget":
                    continue
                t = ""
                node = a
                while isinstance(node, dict):
                    if node.get("/T"):
                        t = _text(node.get("/T")) + ("." + t if t else "")
                    parent = node.get("/Parent")
                    node = _resolve(parent) if parent is not None else None
                if t and t not in names:
                    names[t] = i + 1
    except Exception:
        return {}
    return names


def cmd_fields(args):
    reader = PdfReader(args.pdf)
    pages = _field_page_map(reader)
    root = _resolve(reader.trailer.get("/Root")) or {}
    acro = _resolve(root.get("/AcroForm")) or {}
    rows = []
    for f in (_resolve(acro.get("/Fields")) or []):
        _walk(f, "", rows, None)
    for row in rows:
        p = pages.get(row["name"])
        if p:
            row["page"] = p
    has_acro = bool(_resolve(root.get("/AcroForm")) is not None and (_resolve(acro.get("/Fields")) or []))
    return {
        "ok": True,
        "pdf": str(Path(args.pdf).resolve()),
        "pages": len(reader.pages),
        "hasForm": bool(has_acro),
        "count": len(rows),
        "fields": rows,
        "hint": "" if has_acro else "这份 PDF 没有 AcroForm 表单域，填不了；只能当底图另画（不属于本工具范围）",
    }


def cmd_fill(args):
    raw = args.values
    p = Path(raw)
    values = json.loads(p.read_text(encoding="utf-8") if p.exists() else raw)
    if not isinstance(values, dict) or not values:
        raise SystemExit("values 必须是非空对象：{字段名: 值}")

    reader = PdfReader(args.pdf)
    known = {r["name"]: r for r in cmd_fields(argparse.Namespace(pdf=args.pdf))["fields"]}
    unknown = [k for k in values if k not in known]
    if unknown and not args.force:
        return {
            "ok": False,
            "error": "这些字段名在 PDF 里不存在：%s" % "、".join(unknown),
            "knownFields": sorted(known.keys()),
            "hint": "先用 pdf_form_fields 看字段名；确认要强行填时加 force。",
        }

    writer = PdfWriter(clone_from=args.pdf)
    cleaned = {k: v for k, v in values.items() if k in known} or values

    # 布尔值要翻成字段自己的「开」状态名（Yes/On/1…），而且 pypdf 只认带斜杠的
    # 名字（"Yes" 会被写成 Off，"/Yes" 才对）——这两点探针都实测过。
    normalized = {}
    for k, v in cleaned.items():
        meta = known.get(k) or {}
        kind = meta.get("type")
        if isinstance(v, bool):
            if kind in ("checkbox", "radio"):
                normalized[k] = "/" + (meta.get("states") or ["Yes"])[0] if v else "/Off"
            else:
                normalized[k] = "是" if v else "否"
        elif v is None:
            normalized[k] = ""
        elif kind in ("checkbox", "radio"):
            s = str(v).strip()
            if not s.startswith("/"):
                s = "/" + s if (s.lower() in ("off", "yes", "on", "1")
                                or s in (meta.get("states") or [])) else "/" + s
            normalized[k] = s
        else:
            normalized[k] = v
    cleaned = normalized

    if args.flatten:
        # pypdf 的 flatten 只用表单域自带的字体（多半是标准 14 号 Helvetica）画外观，
        # 中文会变成 ??，而且它不删注解、不留静态件。所以：只放行纯 ASCII，
        # 中文场景直接明说走「打印为 PDF」，不糊一份看着像成功其实乱码的文件。
        bad = [k for k, v in cleaned.items() if isinstance(v, str) and any(ord(c) > 127 for c in v)]
        if bad:
            return {
                "ok": False,
                "error": "flatten 只能渲染 ASCII，这些字段是中文：%s" % "、".join(bad),
                "hint": "去掉 flatten 直接填（值会写进 PDF，阅读器自己渲染中文）；"
                        "要不可编辑的锁定版，用 Acrobat/WPS/Chrome 打开后「打印为 PDF」。",
            }
        for page in writer.pages:
            writer.update_page_form_field_values(page, cleaned, auto_regenerate=False, flatten=True)
        # 把已经并进页面内容的域注解和 AcroForm 一并摘掉，避免“看着扁了其实还能改”
        for page in writer.pages:
            annots = _resolve(page.get("/Annots"))
            if not annots:
                continue
            keep = [_resolve(a) for a in annots
                    if _text((_resolve(a) or {}).get("/Subtype")) != "/Widget"]
            if keep:
                page[NameObject("/Annots")] = ArrayObject(keep)
            else:
                del page["/Annots"]
        root_obj = _resolve(writer._root_object)
        if "/AcroForm" in root_obj:
            del root_obj["/AcroForm"]
    else:
        writer.update_page_form_field_values(None, cleaned, auto_regenerate=False)
        try:
            writer.set_need_appearances_writer(True)
        except Exception:
            pass

    out = Path(args.out) if args.out else Path(args.pdf).with_name(Path(args.pdf).stem + "_filled.pdf")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("wb") as f:
        writer.write(f)

    # 读回校验
    back = PdfReader(str(out))
    root = _resolve(back.trailer.get("/Root")) or {}
    acro = _resolve(root.get("/AcroForm")) or {}
    rows = []
    for f2 in (_resolve(acro.get("/Fields")) or []):
        _walk(f2, "", rows, None)
    got = {r["name"]: r["value"] for r in rows}
    if args.flatten:
        # 扁平件里域已经没了，读回没有意义；页面文本能提取到值就当写入成功
        page_text = "".join((p.extract_text() or "") for p in back.pages)
        applied = {k: v for k, v in cleaned.items()
                   if not isinstance(v, str) or v.lstrip("/") in page_text or v in page_text}
        note = "已扁平化：字段与注解已移除，值进了页面内容，不可再编辑。"
    else:
        applied = {k: got.get(k, "") for k in cleaned}
        note = ("值已写进 PDF（NeedAppearances），Acrobat/WPS/Chrome 打开即见中文；"
                "要不可编辑的锁定版，用阅读器「打印为 PDF」，别依赖工具的 flatten。")
    return {
        "ok": True,
        "out": str(out.resolve()),
        "bytes": out.stat().st_size,
        "flatten": bool(args.flatten),
        "applied": applied,
        "missing": [k for k, v in cleaned.items() if k not in applied and not args.flatten],
        "unknown": unknown,
        "note": note,
    }


def main():
    ap = argparse.ArgumentParser(description="PDF 表单枚举与填写")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fields")
    f.add_argument("pdf")
    f.add_argument("--pretty", action="store_true")
    g = sub.add_parser("fill")
    g.add_argument("pdf")
    g.add_argument("--values", required=True)
    g.add_argument("--out")
    g.add_argument("--flatten", action="store_true")
    g.add_argument("--force", action="store_true")
    args = ap.parse_args()

    try:
        res = cmd_fields(args) if args.cmd == "fields" else cmd_fill(args)
    except SystemExit:
        raise
    except Exception as exc:
        res = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    print(json.dumps(res, ensure_ascii=False, indent=2 if getattr(args, "pretty", False) else None))
    sys.exit(0 if res.get("ok") else 1)


if __name__ == "__main__":
    main()