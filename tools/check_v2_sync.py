# -*- coding: utf-8 -*-
"""校验仓库副本与 G:\\dafeiyu_v2 部署副本是否一致（防「游离副本」悄悄漂移）。

背景：更新器只管 src 仓库；部署目录里的 proxy / 前端 / 启动器 / ov-server / tools 脚本 /
内核 fork 插件是运行副本。仓库 `deploy\\v2\\`、仓根 `cloud_proxy.py`、`web\\` 与各 `dfy-*`
插件目录是源。本脚本逐一比对 SHA1，全部一致返回 0；缺失或不一致列出并返回 1。

不校验运行数据/产物：ov.conf、venv、data、cache、node_modules、web/dist、*.bak*、*.log。

    python tools/check_v2_sync.py            # 校验默认 G:\\dafeiyu_v2
    python tools/check_v2_sync.py --v2 D:\\x # 指定部署根
    python tools/check_v2_sync.py --selftest # 用临时目录自检本脚本
"""
import hashlib
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)

SKIP_TREE_DIRS = {".git", "node_modules", "dist", "__pycache__", ".dfy-tmp"}


def _sha1(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _walk_files(root, base=None):
    """递归列出源码文件相对路径（posix 风格），跳过运行产物/备份。"""
    base = base or root
    out = []
    if not os.path.isdir(root):
        return out
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in SKIP_TREE_DIRS and not d.startswith("dist.bak"))
        for fn in sorted(fns):
            if ".bak" in fn or fn.endswith(".log") or fn in ("Thumbs.db", ".DS_Store"):
                continue
            rel = os.path.relpath(os.path.join(dp, fn), base).replace(os.sep, "/")
            out.append(rel)
    return out


def pairs(v2, repo=REPO):
    """(标签, 仓库源文件, 部署副本)。ov.conf / venv / data 等本机配置与运行数据不在此列。"""
    p = []
    p.append(("cloud_proxy.py", os.path.join(repo, "cloud_proxy.py"),
              os.path.join(v2, "proxy", "cloud_proxy.py")))
    for rel in ("proxy/start-proxy.ps1", "start-v2.ps1", "stop-v2.ps1", "check-v2.ps1",
                "update-deepbuddy.ps1",
                "ov-server/run_server.py", "ov-server/start-ov-server.ps1"):
        p.append((rel, os.path.join(repo, "deploy", "v2", *rel.split("/")), os.path.join(v2, *rel.split("/"))))
    p.append(("LauncherV2.cs", os.path.join(repo, "deploy", "v2", "LauncherV2.cs"),
              os.path.join(v2, "tools", "LauncherV2.cs")))
    p.append(("AudioDefault.cs", os.path.join(repo, "deploy", "v2", "AudioDefault.cs"),
              os.path.join(v2, "tools", "AudioDefault.cs")))
    p.append(("novalcard/index.html", os.path.join(repo, "deploy", "v2", "novalcard", "index.html"),
              os.path.join(v2, "tools", "novalcard", "index.html")))
    # deploy/v2/tools 下全部源码/配置 → v2/tools（不含 novalcard 与 .bak）
    tsrc = os.path.join(repo, "deploy", "v2", "tools")
    for rel in _walk_files(tsrc):
        p.append(("tools/" + rel, os.path.join(tsrc, *rel.split("/")), os.path.join(v2, "tools", *rel.split("/"))))
    # web 源文件（dist/node_modules/备份除外）→ v2/web
    wsrc = os.path.join(repo, "web")
    for rel in _walk_files(wsrc):
        p.append(("web/" + rel, os.path.join(wsrc, *rel.split("/")), os.path.join(v2, "web", *rel.split("/"))))
    # 内核 fork 插件：仓库目录 → profile 同步副本（dfy_dshsdk._sync_fork 的落点）
    prof = os.path.join(v2, "src", "dafeiyu-ai-local", "dsh_web", "dshhome", "profiles", "dfysdk")
    for name, rels in (("dfy-sdk-steer", ("package.json", "lib/index.js")),
                       ("dfy-delete-guard", ("package.json", "lib/index.js")),
                       ("dfy-approval-guard", ("package.json", "lib/index.js")),
                       ("dfy-pdf-form", ("package.json", "lib/index.js", "lib/dfy_pdf_form.py")),
                       ("dfy-memory-search", ("package.json", "lib/index.js"))):
        for rel in rels:
            if name == "dfy-pdf-form" and rel == "lib/dfy_pdf_form.py":
                src = os.path.join(repo, "tools", "dfy_pdf_form.py")
            else:
                src = os.path.join(repo, name, *rel.split("/"))
            p.append(("%s/%s" % (name, rel), src, os.path.join(prof, name, *rel.split("/"))))
    return p


def check(v2, repo=REPO, verbose=True):
    """返回 (ok_count, problems[], skipped[])。"""
    ok = 0
    problems = []
    skipped = []
    for label, src, dst in pairs(v2, repo):
        if not os.path.exists(src):
            problems.append((label, "仓库源缺失: %s" % src))
            continue
        if not os.path.exists(dst):
            # profile 目录没生成过（未跑过工作模式/新机）不算漂移，只提示
            if label.startswith("dfy-") and not os.path.isdir(os.path.dirname(os.path.dirname(dst))):
                skipped.append((label, "部署侧未生成"))
            else:
                problems.append((label, "部署副本缺失: %s" % dst))
            continue
        a, b = _sha1(src), _sha1(dst)
        if a != b:
            problems.append((label, "哈希不一致 仓库=%s 部署=%s" % (a[:10], b[:10])))
        else:
            ok += 1
            if verbose:
                print("OK    %s" % label)
    return ok, problems, skipped


def _selftest():
    tmp = tempfile.mkdtemp(prefix="dfy_v2sync_")
    try:
        repo = os.path.join(tmp, "repo")
        v2 = os.path.join(tmp, "v2")
        # 铺一份最小仓库与部署副本
        files = ["cloud_proxy.py", "deploy/v2/proxy/start-proxy.ps1", "deploy/v2/start-v2.ps1",
                 "deploy/v2/stop-v2.ps1", "deploy/v2/check-v2.ps1", "deploy/v2/update-deepbuddy.ps1",
                 "deploy/v2/ov-server/run_server.py",
                 "deploy/v2/ov-server/start-ov-server.ps1", "deploy/v2/LauncherV2.cs",
                 "deploy/v2/AudioDefault.cs", "deploy/v2/novalcard/index.html",
                 "deploy/v2/tools/demo_tool.ps1", "deploy/v2/tools/demo_embed.py",
                 "web/package.json", "web/src/main.ts", "web/public/a.js", "web/.gitignore",
                 "web/dist/ignored.js", "web/src/x.ts.bak-20261212",
                 "tools/dfy_pdf_form.py"]
        for name in ("dfy-sdk-steer", "dfy-delete-guard", "dfy-approval-guard", "dfy-pdf-form", "dfy-memory-search"):
            files += [name + "/package.json", name + "/lib/index.js"]
        for rel in files:
            p = os.path.join(repo, *rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w", encoding="utf-8").write("content:" + rel)
        dst_map = {
            "cloud_proxy.py": "proxy/cloud_proxy.py",
            "deploy/v2/proxy/start-proxy.ps1": "proxy/start-proxy.ps1",
            "deploy/v2/start-v2.ps1": "start-v2.ps1", "deploy/v2/stop-v2.ps1": "stop-v2.ps1",
            "deploy/v2/check-v2.ps1": "check-v2.ps1",
            "deploy/v2/update-deepbuddy.ps1": "update-deepbuddy.ps1",
            "deploy/v2/ov-server/run_server.py": "ov-server/run_server.py",
            "deploy/v2/ov-server/start-ov-server.ps1": "ov-server/start-ov-server.ps1",
            "deploy/v2/LauncherV2.cs": "tools/LauncherV2.cs",
            "deploy/v2/AudioDefault.cs": "tools/AudioDefault.cs",
            "deploy/v2/novalcard/index.html": "tools/novalcard/index.html",
            "deploy/v2/tools/demo_tool.ps1": "tools/demo_tool.ps1",
            "deploy/v2/tools/demo_embed.py": "tools/demo_embed.py",
            "web/package.json": "web/package.json", "web/src/main.ts": "web/src/main.ts",
            "web/public/a.js": "web/public/a.js", "web/.gitignore": "web/.gitignore",
        }
        prof = "src/dafeiyu-ai-local/dsh_web/dshhome/profiles/dfysdk"
        for rel in files:
            if rel in dst_map:
                dst = os.path.join(v2, *dst_map[rel].split("/"))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copyfile(os.path.join(repo, *rel.split("/")), dst)
        for name in ("dfy-sdk-steer", "dfy-delete-guard", "dfy-approval-guard", "dfy-pdf-form", "dfy-memory-search"):
            for sub in ("package.json", "lib/index.js"):
                dst = os.path.join(v2, *prof.split("/"), name, *sub.split("/"))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copyfile(os.path.join(repo, name, *sub.split("/")), dst)
        dst = os.path.join(v2, *prof.split("/"), "dfy-pdf-form", "lib", "dfy_pdf_form.py")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(os.path.join(repo, "tools", "dfy_pdf_form.py"), dst)

        ok, problems, skipped = check(v2, repo, verbose=False)
        total = len(pairs(v2, repo))
        labels = [x[0] for x in pairs(v2, repo)]
        checks = []
        checks.append(("all match", ok == total and not problems, "%d/%d %s" % (ok, total, problems)))
        checks.append(("web/tools included, dist & bak excluded",
                       "web/src/main.ts" in labels and "tools/demo_tool.ps1" in labels
                       and not any(x.startswith("web/dist/") or ".bak" in x for x in labels),
                       [x for x in labels if x.startswith("web/") or x.startswith("tools/")]))
        # 改一个部署副本 → 必须报不一致
        with open(os.path.join(v2, "proxy", "cloud_proxy.py"), "a", encoding="utf-8") as f:
            f.write("\n# drift")
        ok2, problems2, _ = check(v2, repo, verbose=False)
        checks.append(("detect drift (proxy)", ok2 == ok - 1 and any("cloud_proxy" in p[0] for p in problems2), problems2))
        # 改一个 web 源副本 → 必须报不一致
        with open(os.path.join(v2, "web", "src", "main.ts"), "a", encoding="utf-8") as f:
            f.write("\n// drift")
        ok2b, problems2b, _ = check(v2, repo, verbose=False)
        checks.append(("detect drift (web)", any(p[0] == "web/src/main.ts" for p in problems2b), problems2b))
        # 删一个部署副本 → 必须报缺失
        os.remove(os.path.join(v2, "tools", "LauncherV2.cs"))
        ok3, problems3, _ = check(v2, repo, verbose=False)
        checks.append(("detect missing", any("LauncherV2" in p[0] for p in problems3), problems3))
        good = True
        for name, cond, detail in checks:
            print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else "  << %s" % (detail,)))
            good = good and cond
        print("SELFTEST " + ("PASS" if good else "FAIL"))
        return 0 if good else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--selftest" in argv:
        return _selftest()
    v2 = r"G:\dafeiyu_v2"
    if "--v2" in argv:
        i = argv.index("--v2")
        if i + 1 < len(argv):
            v2 = argv[i + 1]
    if not os.path.isdir(v2):
        print("部署目录不存在: %s" % v2)
        return 1
    ok, problems, skipped = check(v2)
    for label, why in skipped:
        print("SKIP  %-34s %s" % (label, why))
    for label, why in problems:
        print("DRIFT %-34s %s" % (label, why))
    print("SUMMARY ok=%d drift=%d skipped=%d" % (ok, len(problems), len(skipped)))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())