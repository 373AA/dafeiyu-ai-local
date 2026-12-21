# -*- coding: utf-8 -*-
"""市场插件验签 / 信任钉 / 原子回滚 自测（全程临时目录，不碰真实部署数据）。"""
import base64
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, SRC)

ROOT = tempfile.mkdtemp(prefix="dfy_market_verify_")
DATA = os.path.join(ROOT, "data")
CACHE = os.path.join(ROOT, "cache")
DSH = os.path.join(ROOT, "dshhome")
SKILLS = os.path.join(ROOT, "skills")
for p in (DATA, CACHE, SKILLS, os.path.join(DSH, "profiles", "dfysdk"),
          os.path.join(DSH, "profiles", "web"), os.path.join(DSH, "profiles", "dfyweb")):
    os.makedirs(p, exist_ok=True)
os.environ["DFY_DATA_DIR"] = DATA
os.environ["DFY_CACHE_DIR"] = CACHE
os.environ["DFY_DSH_HOME"] = DSH
os.environ["DFY_DSH_PROFILE"] = "dfysdk"
os.environ["DFY_MARKET_MIRROR"] = "web,dfyweb"
os.environ["DFY_SKILLS_DIR"] = SKILLS
for k in ("DFY_MARKET_PUBKEY", "DFY_MARKET_SIG", "DFY_MARKET_REQUIRE_SIGNATURE"):
    os.environ.pop(k, None)

import dfy_market as m

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS]", name)
    else:
        FAIL += 1
        print("  [FAIL]", name, detail)


# RFC 8032 测试向量（空消息）
PK = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
SIG = ("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e0652249015"
       "55fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
WRONG_SIG = ("f5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e0652249015"
             "55fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")

print("== 1. 基础文件/SRI ==")
empty = os.path.join(ROOT, "empty.bin")
open(empty, "wb").close()
hello = os.path.join(ROOT, "hello.bin")
open(hello, "wb").write(b"hello-dafeiyu")
h512 = base64.b64encode(hashlib.sha512(open(hello, "rb").read()).digest()).decode()
h256hex = hashlib.sha256(open(hello, "rb").read()).hexdigest()
sha1hex = hashlib.sha1(open(hello, "rb").read()).hexdigest()
vr = m._verify_pkg_file(hello, integrity="sha512-" + h512)
check("SRI 正确通过", vr.get("ok") and vr.get("digest") == "sri_ok", vr)
vr = m._verify_pkg_file(hello, integrity="sha512-" + base64.b64encode(b"x" * 64).decode())
check("SRI 不匹配拒绝", not vr.get("ok") and "integrity" in str(vr.get("error")), vr)
vr = m._verify_pkg_file(hello, shasum="0" * 40)
check("shasum 不匹配拒绝", not vr.get("ok"), vr)
vr = m._verify_pkg_file(hello, shasum=sha1hex)
check("shasum 匹配通过", vr.get("ok") and vr.get("digest") == "sha1_ok", vr)

print("== 2. 信任清单钉 ==")
tp = os.path.join(DATA, "market_trust.json")
json.dump({"packages": {"demo@1.0.0": {"sha256": h256hex}}}, open(tp, "w"))
vr = m._verify_pkg_file(hello, name="demo", version="1.0.0")
check("钉住的 sha256 匹配 -> pinned", vr.get("ok") and vr.get("trust") == "pinned", vr)
json.dump({"packages": {"demo": {"sha256": "1" * 64}}}, open(tp, "w"))
vr = m._verify_pkg_file(hello, name="demo", version="1.0.0")
check("钉住的 sha256 不匹配 -> 拒绝", not vr.get("ok") and "信任清单" in str(vr.get("error")), vr)
os.remove(tp)
vr = m._verify_pkg_file(hello, name="free", version="1.0.0")
check("未钉且未配置签名 -> unpinned 不伪造通过", vr.get("ok") and vr.get("trust") == "unpinned"
      and vr.get("signature") == "not_configured", vr)

print("== 3. Ed25519 验签 ==")
os.environ["DFY_MARKET_PUBKEY"] = PK
os.environ["DFY_MARKET_SIG"] = SIG
vr = m._verify_pkg_file(empty, name="signed", version="1.0.0")
check("RFC 向量签名通过", vr.get("ok") and vr.get("signature") == "verified", vr)
os.environ["DFY_MARKET_SIG"] = WRONG_SIG
vr = m._verify_pkg_file(empty, name="signed", version="1.0.0")
check("错误签名拒绝", not vr.get("ok") and "签名" in str(vr.get("error")), vr)
os.environ.pop("DFY_MARKET_SIG")
os.environ["DFY_MARKET_REQUIRE_SIGNATURE"] = "1"
vr = m._verify_pkg_file(empty, name="signed", version="1.0.0")
check("强制验签缺签名 -> 拒绝", not vr.get("ok"), vr)
os.environ.pop("DFY_MARKET_REQUIRE_SIGNATURE")
os.environ.pop("DFY_MARKET_PUBKEY")
vr = m._verify_pkg_file(empty, name="signed", version="1.0.0")
check("无公钥 -> not_configured", vr.get("ok") and vr.get("signature") == "not_configured", vr)

print("== 4. tarball 摘要不符拒绝安装 ==")
tgz_bytes = io.BytesIO()
with tarfile.open(fileobj=tgz_bytes, mode="w:gz") as tf:
    ti = tarfile.TarInfo("demo/package.json")
    payload = json.dumps({"name": "demo", "version": "1.0.0"}).encode()
    ti.size = len(payload)
    tf.addfile(ti, io.BytesIO(payload))
tgz_payload = tgz_bytes.getvalue()
orig_download = m._download
orig_http = m._http_json


def fake_http(url, timeout=25):
    if "registry" in url or "demo" in url:
        return {"name": "demo", "dist-tags": {"latest": "1.0.0"},
                "versions": {"1.0.0": {"dist": {"tarball": "https://example.invalid/demo.tgz",
                                                  "integrity": "sha512-" + base64.b64encode(b"0" * 64).decode()}}}}
    raise RuntimeError("unexpected url " + url)


def fake_download(url, dest, timeout=240, max_mb=300):
    with open(dest, "wb") as f:
        f.write(tgz_payload)
    return len(tgz_payload)


m._http_json = fake_http
m._download = fake_download
try:
    r = m._install_via_tarball("demo@1.0.0")
    check("摘要不符返回失败", not r.get("ok") and "校验失败" in str(r.get("error")), r)
    tgt = os.path.join(DSH, "profiles", "dfysdk", "node_modules", "demo")
    check("摘要不符未落盘插件目录", not os.path.exists(tgt))
    # 同一 tarball：改为记录正确摘要后应可解包校验通过
    good_sri = "sha512-" + base64.b64encode(hashlib.sha512(tgz_payload).digest()).decode()
    fake_http_orig = m._http_json

    def fake_http2(url, timeout=25):
        d = fake_http_orig(url, timeout)
        d["versions"]["1.0.0"]["dist"]["integrity"] = good_sri
        return d
    m._http_json = fake_http2
    # 用 monkeypatch 拦住真正安装，只验证到解包前
    r2 = m._install_via_tarball("demo@1.0.0")
    check("正确摘要进入解包安装流程", r2.get("ok") or "校验失败" not in str(r2.get("error")), r2)
finally:
    m._http_json = orig_http
    m._download = orig_download

print("== 5. 安装事务回滚 / 提交 ==")
# 上一步真实走完了解包安装，先清掉它留下的 demo，再验证事务
for _p in ("dfysdk", "web", "dfyweb"):
    shutil.rmtree(os.path.join(DSH, "profiles", _p, "node_modules", "demo"), ignore_errors=True)
    _pk0 = os.path.join(DSH, "profiles", _p, "package.json")
    if os.path.isfile(_pk0):
        os.remove(_pk0)
prof_dir = os.path.join(DSH, "profiles", "dfysdk")
pkg_path = os.path.join(prof_dir, "package.json")
orig_pkg = json.dumps({"name": "profile-dfysdk", "dependencies": {"keep": "1.0.0"}}).encode()
open(pkg_path, "wb").write(orig_pkg)
mirror_dir = os.path.join(DSH, "profiles", "web")
mirror_pkg = os.path.join(mirror_dir, "package.json")
orig_mirror = json.dumps({"name": "web", "dependencies": {}}).encode()
open(mirror_pkg, "wb").write(orig_mirror)
os.makedirs(os.path.join(prof_dir, "node_modules", "keep"), exist_ok=True)
open(os.path.join(prof_dir, "node_modules", "keep", "x.js"), "w").write("1")
os.makedirs(os.path.join(mirror_dir, "node_modules", "keep"), exist_ok=True)

orig_impl = m._install_impl


def fake_fail_impl(spec, name_hint=""):
    os.makedirs(os.path.join(prof_dir, "node_modules", "demo"), exist_ok=True)
    open(os.path.join(prof_dir, "node_modules", "demo", "a.js"), "w").write("x")
    os.makedirs(os.path.join(mirror_dir, "node_modules", "demo"), exist_ok=True)
    d = json.loads(open(pkg_path, "rb").read())
    d.setdefault("dependencies", {})["demo"] = "1.0.0"
    open(pkg_path, "wb").write(json.dumps(d).encode())
    open(mirror_pkg, "wb").write(json.dumps({"name": "web", "dependencies": {"demo": "1.0.0"}}).encode())
    return {"ok": False, "error": "模拟中途失败"}


m._install_impl = fake_fail_impl
try:
    r = m.install("demo@1.0.0")
    check("失败返回 ok=False", r.get("ok") is False, r)
    check("新增插件目录被清除", not os.path.exists(os.path.join(prof_dir, "node_modules", "demo")), r)
    check("镜像目录新增被清除", not os.path.exists(os.path.join(mirror_dir, "node_modules", "demo")), r)
    check("profile package.json 还原", open(pkg_path, "rb").read() == orig_pkg)
    check("镜像 package.json 还原", open(mirror_pkg, "rb").read() == orig_mirror)
    check("回滚记录 removed 含 demo", "demo" in (r.get("rolled_back", {}).get("removed") or []), r)
    check("原有插件 keep 保留", os.path.exists(os.path.join(prof_dir, "node_modules", "keep", "x.js")))
finally:
    m._install_impl = orig_impl


def fake_ok_impl(spec, name_hint=""):
    os.makedirs(os.path.join(prof_dir, "node_modules", "good"), exist_ok=True)
    return {"ok": True, "name": "good", "version": "2.0.0",
            "verify": {"ok": True, "sha256": h256hex, "digest": "sri_ok", "trust": "pinned",
                       "signature": "verified"}}

m._install_impl = fake_ok_impl
try:
    r = m.install("good@2.0.0")
    check("成功提交保留目录", r.get("ok") is True and os.path.exists(os.path.join(prof_dir, "node_modules", "good")))
    rp = os.path.join(DATA, "market_receipts.json")
    rc = json.load(open(rp)) if os.path.isfile(rp) else {}
    check("成功写入收据", "good" in rc and rc["good"].get("sha256") == h256hex
          and rc["good"].get("signature") == "verified", rc)
finally:
    m._install_impl = orig_impl

shutil.rmtree(ROOT, ignore_errors=True)
print("\n结果：%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)