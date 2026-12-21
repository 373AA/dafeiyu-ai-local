# -*- coding: utf-8 -*-
"""阶段 4 补齐：插件安装包完整性与可选 Ed25519 验签。

三层校验（均不联网，纯本地计算）：
  1. registry SRI：npm registry 的 dist.integrity（sha512/sha384/sha256-<base64>）
     或旧 dist.shasum（sha1 hex）——有就给，必须匹配，不匹配拒绝解包；
  2. 信任清单钉死：data/market_trust.json 的 packages 里可写 "name@version" 或 "name"
     对应 {"sha256": "..."}（也兼容直接写 hex 字符串）；命中则必须一致；
  3. 可选 Ed25519 签名：公钥来自环境变量 DFY_MARKET_PUBKEY（hex）或
     data/market_pubkey.txt；签名（对安装包原始字节）来自环境变量 DFY_MARKET_SIG（hex）
     或同目录 <包文件>.sig；设 DFY_MARKET_REQUIRE_SIGNATURE=1 时缺签名即拒绝。

没有配置公钥也没有信任项时，不伪造“已验签”——返回 signature="not_configured"、
trust="unpinned"，只保证下载字节的哈希被记录并写入收据。
"""
import base64
import hashlib
import json
import os

# ---------------------------------------------------------------- Ed25519 verify (RFC 8032)
_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _xrecover(y):
    xx = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = x * _I % _P
    if (x * x - xx) % _P != 0:
        return None
    if x % 2 != 0:
        x = _P - x
    return x


_BY = 4 * pow(5, _P - 2, _P) % _P
_BX = _xrecover(_BY)
if _BX % 2 != 0:
    _BX = _P - _BX
_B = (_BX, _BY, 1, _BX * _BY % _P)


def _point_add(P, Q):
    # extended coordinates (X, Y, Z, T)
    X1, Y1, Z1, T1 = P
    X2, Y2, Z2, T2 = Q
    A = (Y1 - X1) * (Y2 - X2) % _P
    B = (Y1 + X1) * (Y2 + X2) % _P
    C = 2 * T1 * T2 * _D % _P
    D = 2 * Z1 * Z2 % _P
    E = (B - A) % _P
    F = (D - C) % _P
    G = (D + C) % _P
    H = (B + A) % _P
    return (E * F % _P, G * H % _P, F * G % _P, E * H % _P)


def _point_mul(s, P):
    Q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            Q = _point_add(Q, P)
        P = _point_add(P, P)
        s >>= 1
    return Q


def _point_equal(P, Q):
    # X1/Z1 == X2/Z2 and Y1/Z1 == Y2/Z2
    return ((P[0] * Q[2] - Q[0] * P[2]) % _P == 0
            and (P[1] * Q[2] - Q[1] * P[2]) % _P == 0)


def _decode_point(b):
    if len(b) != 32:
        return None
    y = int.from_bytes(b, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    if y >= _P:
        return None
    x = _xrecover(y)
    if x is None:
        return None
    if (x & 1) != sign:
        if x == 0:
            return None
        x = _P - x
    # on-curve: -x^2 + y^2 = 1 + d*x^2*y^2
    if (-x * x + y * y - 1 - _D * x * x * y * y) % _P != 0:
        return None
    return (x, y, 1, x * y % _P)


def ed25519_verify(public_key, msg, signature):
    """RFC 8032 Ed25519 验证。public_key/signature 为 bytes；成功返回 True。"""
    try:
        if len(public_key) != 32 or len(signature) != 64:
            return False
        A = _decode_point(public_key)
        if A is None:
            return False
        R_b = signature[:32]
        R = _decode_point(R_b)
        if R is None:
            return False
        S = int.from_bytes(signature[32:], "little")
        if S >= _L:
            return False
        h = int.from_bytes(hashlib.sha512(R_b + public_key + msg).digest(), "little") % _L
        lhs = _point_mul(S, _B)
        rhs = _point_add(R, _point_mul(h, A))
        return _point_equal(lhs, rhs)
    except Exception:
        return False


# ---------------------------------------------------------------- file / policy checks

def _load_trust():
    data_dir = os.environ.get("DFY_DATA_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    p = os.path.join(data_dir, "market_trust.json")
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _load_pubkey(data_dir=""):
    v = (os.environ.get("DFY_MARKET_PUBKEY") or "").strip()
    if v:
        try:
            b = bytes.fromhex(v)
            return b if len(b) == 32 else None
        except Exception:
            return None
    if not data_dir:
        data_dir = os.environ.get("DFY_DATA_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    p = os.path.join(data_dir, "market_pubkey.txt")
    try:
        with open(p, encoding="utf-8") as f:
            s = f.read().strip()
        b = bytes.fromhex(s)
        return b if len(b) == 32 else None
    except Exception:
        return None


def _norm_hex(v):
    if not isinstance(v, str):
        return ""
    s = v.strip().lower()
    if s.startswith("0x"):
        s = s[2:]
    return s if all(c in "0123456789abcdef" for c in s) else ""


def _load_sig(path, explicit=""):
    if explicit:
        s = _norm_hex(explicit)
        return s
    try:
        for cand in (path + ".sig", os.path.splitext(path)[0] + ".sig"):
            if os.path.isfile(cand):
                return _norm_hex(open(cand, encoding="utf-8").read())
    except Exception:
        pass
    return _norm_hex(os.environ.get("DFY_MARKET_SIG") or "")


def sri_matches(path, integrity):
    """校验 npm SRI 字符串（可含多段，取任一匹配且支持的强哈希）。"""
    if not integrity:
        return None
    data = open(path, "rb").read()
    checked = False
    for tok in str(integrity).split():
        if "-" not in tok:
            continue
        algo, b64 = tok.split("-", 1)
        if algo not in ("sha256", "sha384", "sha512"):
            continue
        checked = True
        got = base64.b64encode(hashlib.new(algo, data).digest()).decode("ascii")
        if got == b64:
            return True
    return False if checked else None


def verify_file(path, name="", version="", integrity="", shasum="", signature="", require_signature=None):
    """校验一个下载好的插件包，返回 {ok, sha256, digest, trust, signature, ...}。"""
    out = {"ok": False, "sha256": "", "digest": "absent", "trust": "unpinned",
           "signature": "not_configured"}
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        sha256 = h.hexdigest()
        out["sha256"] = sha256
    except Exception as e:
        out["error"] = "读取安装包失败：%s" % e
        return out

    # 1) registry 声明的摘要（SRI 优先，其次 sha1 shasum）
    if integrity:
        ok = sri_matches(path, integrity)
        if ok is True:
            out["digest"] = "sri_ok"
        elif ok is False:
            out["error"] = "安装包摘要与 registry integrity 不一致"
            return out
    elif shasum:
        got = hashlib.sha1(open(path, "rb").read()).hexdigest().lower()
        if got == str(shasum).strip().lower():
            out["digest"] = "sha1_ok"
        else:
            out["error"] = "安装包摘要与 registry shasum 不一致"
            return out

    # 2) 本地信任清单（钉版本 / 钉包名）
    trust = _load_trust()
    pkgs = trust.get("packages") if isinstance(trust.get("packages"), dict) else {}
    pin = None
    for key in (("%s@%s" % (name, version)) if (name and version) else "", name):
        if key and key in pkgs:
            pin = pkgs[key]
            break
    if pin is not None:
        want = pin.get("sha256") if isinstance(pin, dict) else pin
        want = _norm_hex(want)
        if not want:
            out["error"] = "market_trust.json 中 %s 的 sha256 无效" % (name or "?")
            return out
        if sha256 != want:
            out["trust"] = "mismatch"
            out["error"] = "安装包 sha256 与本地信任清单不一致（疑似被替换）"
            return out
        out["trust"] = "pinned"

    # 3) 可选 Ed25519 签名（对安装包原始字节）
    pub = _load_pubkey()
    sig_hex = _load_sig(path, signature)
    req = (os.environ.get("DFY_MARKET_REQUIRE_SIGNATURE") == "1"
           or bool(trust.get("require_signature"))
           if require_signature is None else bool(require_signature))
    if pub:
        out["signature"] = "missing"
        if sig_hex:
            try:
                sig = bytes.fromhex(sig_hex)
            except Exception:
                sig = b""
            data = open(path, "rb").read()
            if ed25519_verify(pub, data, sig):
                out["signature"] = "verified"
            else:
                out["signature"] = "invalid"
                out["error"] = "Ed25519 签名校验失败"
                return out
        elif req:
            out["error"] = "已开启强制验签，但安装包没有有效签名"
            return out
    elif sig_hex:
        # 有签名但没配置公钥：不能声称验签通过
        out["signature"] = "no_key"
        if req:
            out["error"] = "安装包带签名，但未配置可信公钥"
            return out
    elif req:
        out["signature"] = "missing"
        out["error"] = "已开启强制验签，但未配置可信公钥"
        return out

    out["ok"] = True
    return out