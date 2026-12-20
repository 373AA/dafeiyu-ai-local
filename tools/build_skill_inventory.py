# -*- coding: utf-8 -*-
"""大肥鱼 · 能力盘点扫描器（只读，不改任何代码）

用途
----
按《大肥鱼Skill能力盘点方案》第 3 节实现"第一步静态清单"：
把内置工具、Python 插件、会被加载的 SKILL.md 扫成一份 JSON + 一份 Markdown 表。

原则
----
* 只读：不 import 被扫模块、不执行 setup、不改任何文件；输出只写 --out 指定目录。
* 纯标准库，Python 3.8+ 可跑。
* token 为估算值（中文按 1 token/字，ASCII 按 4 字符/token），仅用于横向比较，不是账单。

用法
----
    python build_skill_inventory.py
    python build_skill_inventory.py --repo E:\\doubaozhuangyong\\dafeiyu\\src\\dafeiyu-ai-local --out .\\ 
"""

import argparse
import ast
import io
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_REPO = os.path.dirname(HERE)  # tools\ 的上一级即源码根

LEVELS = ("read", "exec", "write")


# ----------------------------------------------------------------- 估算

def est_tokens(text):
    """粗估 token：中文/全角按 1，ASCII 按 4 字符 1 token。"""
    if not text:
        return 0
    cjk = 0
    ascii_n = 0
    for ch in text:
        if ord(ch) < 128:
            ascii_n += 1
        else:
            cjk += 1
    return int(round(cjk + ascii_n / 4.0))


def read_text(path, limit=None):
    try:
        with io.open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(limit) if limit else f.read()
    except Exception:
        return ""


# ----------------------------------------------------------------- 工具表

def scan_tools(repo):
    """从 dfy_tools.py 的 TOOLS 赋值语句里取工具清单（ast，不执行模块）。"""
    path = os.path.join(repo, "dfy_tools.py")
    if not os.path.isfile(path):
        return [], ["未找到 %s" % path]
    src = read_text(path)
    notes = []
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return [], ["dfy_tools.py 解析失败: %s" % e]

    tools = None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "TOOLS":
                    try:
                        tools = ast.literal_eval(node.value)
                    except Exception as e:
                        notes.append("TOOLS 非纯字面量，退回正则：%r" % e)
    if tools is None:
        return [], notes + ["未找到模块级 TOOLS 赋值"]

    out = []
    for t in tools:
        params = t.get("params") or {}
        blob = json.dumps(params, ensure_ascii=False) + (t.get("desc") or "")
        out.append({
            "id": t.get("name"),
            "type": "tool",
            "label": t.get("label"),
            "level": t.get("level"),
            "timeout": t.get("timeout"),
            "tok": est_tokens(blob),
            "params_chars": len(json.dumps(params, ensure_ascii=False)),
            "entry": "dfy_tools.py::TOOLS",
        })
    return out, notes


# ----------------------------------------------------------------- 插件表

def _module_consts(path):
    """取模块级常量赋值（literal），不 import。"""
    src = read_text(path)
    consts = {}
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return consts
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            t = node.targets[0]
            if isinstance(t, ast.Name):
                try:
                    consts[t.id] = ast.literal_eval(node.value)
                except Exception:
                    pass
    return consts


def scan_plugins(repo):
    pdir = os.path.join(repo, "plugins")
    out, notes = [], []
    if not os.path.isdir(pdir):
        return out, ["未找到 plugins 目录"]
    for name in sorted(os.listdir(pdir)):
        if not name.endswith(".py") or name.startswith("_"):
            continue
        path = os.path.join(pdir, name)
        c = _module_consts(path)
        pid = c.get("PLUGIN_ID")
        if not pid:
            notes.append("plugins\\%s 没有 PLUGIN_ID（不是插件或读取失败）" % name)
            continue
        # 统计 apis() 里的函数名（静态看 return 列表中的字符串/Name）
        api_names = []
        src = read_text(path)
        try:
            tree = ast.parse(src)
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and node.name == "apis":
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Return) and isinstance(sub.value, (ast.List, ast.Tuple)):
                            for el in sub.value.elts:
                                if isinstance(el, ast.Name):
                                    api_names.append(el.id)
                                elif isinstance(el, ast.Constant) and isinstance(el.value, str):
                                    api_names.append(el.value)
        except SyntaxError:
            pass
        out.append({
            "id": pid,
            "type": "plugin",
            "name": c.get("PLUGIN_NAME") or pid,
            "version": c.get("PLUGIN_VERSION") or "",
            "depends": c.get("DEPENDS") or [],
            "isolation": c.get("ISOLATION") or "thread",
            "apis": api_names,
            "entry": "plugins\\%s" % name,
            "tok": 0,  # 插件不进 prompt（走接口），计 0
        })
    return out, notes


# ----------------------------------------------------------------- 技能表

FRONT_KEYS = ("name", "description", "when_to_use", "requires", "level", "allowed-tools")


def _frontmatter(text):
    """极简 YAML frontmatter 读取：只认 `key: value` 单行，够用即可。"""
    meta = {}
    if not text.startswith("---"):
        return meta
    end = text.find("\n---", 3)
    if end == -1:
        return meta
    for line in text[3:end].splitlines():
        if ":" in line and not line.strip().startswith("#"):
            k, v = line.split(":", 1)
            k = k.strip().lower()
            v = v.strip().strip('"').strip("'")
            if k in FRONT_KEYS and v:
                meta[k] = v
    return meta


def _bundle_of(path):
    """从 SKILL.md 路径反推它属于哪个 npm 包（node_modules 之后的一到两段）。"""
    low = path.replace("/", "\\")
    i = low.lower().rfind("\\node_modules\\")
    if i < 0:
        return ""
    rest = low[i + len("\\node_modules\\"):].split("\\")
    if not rest:
        return ""
    return "/".join(rest[:2]) if rest[0].startswith("@") else rest[0]


def _collect_skill_files(root, max_depth=6, followlinks=False):
    found = []
    root = os.path.abspath(root)
    base_depth = root.rstrip("\\/").count(os.sep)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=followlinks):
        depth = dirpath.rstrip("\\/").count(os.sep) - base_depth
        if depth >= max_depth:
            dirnames[:] = []
        for fn in filenames:
            if fn.upper() == "SKILL.MD":
                found.append(os.path.join(dirpath, fn))
    return found


def scan_skills(repo):
    # (根目录, 选项)。profile 里的包是 pnpm 软链，必须 followlinks + 更深的层级，
    # 否则 playwright-core/lib/tools/skills/* 会漏（深度 6 刚好被截断）。
    roots = [
        (os.path.join(repo, "dsh_web", "node_modules", "@deepseek-ai"), {}),
        (os.path.join(repo, "cache", "plugin-stage2", "node_modules"), {}),
        (r"G:\dafeiyu_v2\cache\plugin-stage2\node_modules", {}),   # 运行目录里的 dsh-ppt 等
        (r"G:\dafeiyu_v2\skills", {}),                             # 自建技能目录（主对话网关读这里）
        (os.path.join(repo, "dsh_web", "dshhome", "profiles", "dfyheadless"),
         {"followlinks": True, "max_depth": 9}),                # 工作任务·一次性内核
        (os.path.join(repo, "dsh_web", "dshhome", "profiles", "dfysdk"),
         {"followlinks": True, "max_depth": 9}),                # 工作任务·常驻内核
    ]
    out, notes = [], []
    for root, opt in roots:
        if not os.path.isdir(root):
            notes.append("技能根不存在，跳过：%s" % root)
            continue
        for path in _collect_skill_files(root, **opt):
            text = read_text(path)
            meta = _frontmatter(text)
            lines = text.count("\n") + 1
            rel = path.replace(os.sep, "\\")
            low = rel.lower()
            # 归属分类：工作任务内核 / office 文档能力 / DSH 框架自带 / 第三方样例 / 自建
            if "\\dshhome\\profiles\\" in low:
                cat = "work-kernel"
            elif "\\dafeiyu\\skills\\" in low:
                cat = "self"
            elif "dsh-skill-office" in low:
                cat = "office"
            elif "dsh-agent-preset" in low or "dsh-sandbox" in low or "dsh-ppt" in low:
                cat = "dsh-framework"
            elif any(m in low for m in ("\\fastapi\\", "\\typer\\", "\\vikingbot\\",
                                        "\\openviking\\", "example-skills",
                                        "\\site-packages\\")):
                cat = "third-party"
            else:
                cat = "dsh-framework"
            out.append({
                "id": meta.get("name") or os.path.basename(os.path.dirname(path)),
                "type": "skill",
                "cat": cat,
                "bundle": _bundle_of(path),
                # 跟着 playwright 依赖混进来的技能，和本机干活无关，单独标出来
                "noise": "playwright" in low,
                "desc": meta.get("description", ""),
                "when": meta.get("when_to_use", ""),
                "lines": lines,
                "tok_head": est_tokens(meta.get("description", "")) + 20,
                "tok_full": est_tokens(text),
                "third_party": cat == "third-party",
                "entry": rel,
            })
    return out, notes


# ----------------------------------------------------------------- 输出

def build(repo):
    tools, n1 = scan_tools(repo)
    plugins, n2 = scan_plugins(repo)
    skills, n3 = scan_skills(repo)
    cnt = {"office": 0, "dsh-framework": 0, "self": 0, "third-party": 0, "work-kernel": 0}
    tok = {"office": 0, "dsh-framework": 0, "self": 0, "third-party": 0, "work-kernel": 0}
    for s in skills:
        cnt[s["cat"]] = cnt.get(s["cat"], 0) + 1
        tok[s["cat"]] = tok.get(s["cat"], 0) + s["tok_full"]
    data = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "repo": repo,
        "summary": {
            "tools": len(tools),
            "tools_tok": sum(t["tok"] for t in tools),
            "plugins": len(plugins),
            "plugin_apis": sum(len(p["apis"]) for p in plugins),
            "skills_total": len(skills),
            "skills_noise": sum(1 for s in skills if s.get("noise")),
            "skill_cat_count": cnt,
            "skill_cat_tok": tok,
        },
        "tools": tools,
        "plugins": plugins,
        "skills": skills,
        "notes": n1 + n2 + n3,
    }
    return data


def to_markdown(d):
    L = []
    s = d["summary"]
    L.append("# 大肥鱼能力盘点（静态扫描初稿）")
    L.append("")
    L.append("> 生成时间：%s ｜ 源码根：`%s`" % (d["generated_at"], d["repo"]))
    L.append("> token 为估算值（中文 1 字≈1 token，ASCII 4 字符≈1 token），仅用于横向比较。")
    L.append("")
    L.append("## 汇总")
    L.append("")
    L.append("| 项 | 数量 |")
    L.append("|---|---|")
    L.append("| 内置工具 | %d 个，合计约 %d token |" % (s["tools"], s["tools_tok"]))
    L.append("| Python 插件 | %d 个，对外暴露 %d 个 api |" % (s["plugins"], s.get("plugin_apis", 0)))
    L.append("| SKILL.md 全盘 | %d 个 |" % s["skills_total"])
    cc, ct = s.get("skill_cat_count", {}), s.get("skill_cat_tok", {})
    L.append("| ├ office 文档能力 | %d 个，全文约 %d token |" % (cc.get("office", 0), ct.get("office", 0)))
    L.append("| ├ DSH 框架自带 | %d 个，全文约 %d token |" % (cc.get("dsh-framework", 0), ct.get("dsh-framework", 0)))
    L.append("| ├ 自建技能（主对话网关） | %d 个，全文约 %d token |" % (cc.get("self", 0), ct.get("self", 0)))
    L.append("| ├ 工作任务内核（profile） | %d 个，全文约 %d token |" % (cc.get("work-kernel", 0), ct.get("work-kernel", 0)))
    L.append("| └ 第三方样例（不计） | %d 个 |" % cc.get("third-party", 0))
    if s.get("skills_noise"):
        L.append("")
        L.append("> 其中跟着 playwright 依赖混进来的：%d 个（与本机干活无关，见第五节 noise 标记）。" % s["skills_noise"])
    L.append("")

    L.append("## 一、内置工具（每轮随请求发送）")
    L.append("")
    L.append("| name | label | level | timeout | 估算 token |")
    L.append("|---|---|---|---|---|")
    for t in sorted(d["tools"], key=lambda x: -x["tok"]):
        L.append("| `%s` | %s | %s | %s | %d |" % (
            t["id"], t.get("label") or "", t.get("level") or "",
            t.get("timeout") or "", t["tok"]))
    L.append("")
    L.append("合计：**%d token**（占 32k 上下文的 %.1f%%）" % (
        s["tools_tok"], s["tools_tok"] / 32768.0 * 100))
    L.append("")

    L.append("## 二、Python 插件（不进 prompt，走接口）")
    L.append("")
    if d["plugins"]:
        L.append("| PLUGIN_ID | 名称 | 版本 | 依赖 | 隔离 | apis | 文件 |")
        L.append("|---|---|---|---|---|---|---|")
        for p in d["plugins"]:
            L.append("| `%s` | %s | %s | %s | %s | %s | `%s` |" % (
                p["id"], p["name"], p["version"] or "-",
                ",".join(p["depends"]) or "-", p["isolation"],
                ", ".join(p["apis"]) or "-", p["entry"]))
    else:
        L.append("（未扫到）")
    L.append("")

    L.append("## 三、SKILL.md 清单")
    L.append("")
    order = [("self", "3.1 自建技能目录（主对话网关读这里）"),
             ("work-kernel", "3.2 工作任务内核能看见的（profile 内）"),
             ("office", "3.3 office 文档能力（内核包原始副本）"),
             ("dsh-framework", "3.4 DSH 框架自带（开发/诊断用，非业务能力）"),
             ("third-party", "3.5 第三方样例（不纳入清单）")]
    for cat, title in order:
        group = [x for x in d["skills"] if x["cat"] == cat]
        L.append("### %s：%d 个" % (title, len(group)))
        L.append("")
        if not group:
            L.append("（无）")
            L.append("")
            continue
        L.append("| 目录名 | 来自包 | 行数 | 全文约 token | 描述 | 路径 |")
        L.append("|---|---|---|---|---|---|")
        for x in sorted(group, key=lambda y: y["id"]):
            desc = (x["desc"] or "").replace("|", "/")[:60]
            mark = " ⚠noise" if x.get("noise") else ""
            L.append("| `%s`%s | %s | %d | %d | %s | `%s` |" % (
                x["id"], mark, x.get("bundle") or "-", x["lines"], x["tok_full"], desc, x["entry"]))
        L.append("")

    if d["notes"]:
        L.append("## 四、扫描备注")
        L.append("")
        for n in d["notes"]:
            L.append("- %s" % n)
        L.append("")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="大肥鱼能力盘点扫描器（只读）")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="源码根，默认取脚本上一级")
    ap.add_argument("--out", default=os.path.join(DEFAULT_REPO, ".dfy-tmp"),
                    help="输出目录，默认 <repo>\\.dfy-tmp")
    args = ap.parse_args(argv)

    repo = os.path.abspath(args.repo)
    if not os.path.isdir(repo):
        print("repo 不存在: %s" % repo)
        return 2
    if not os.path.isdir(args.out):
        os.makedirs(args.out)

    data = build(repo)
    md = to_markdown(data)
    jpath = os.path.join(args.out, "skill-inventory.json")
    mpath = os.path.join(args.out, "skill-inventory.md")
    with io.open(jpath, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2))
    with io.open(mpath, "w", encoding="utf-8") as f:
        f.write(md)

    s = data["summary"]
    print("tools=%d tok=%d plugins=%d apis=%d skills=%d %s"
          % (s["tools"], s["tools_tok"], s["plugins"], s.get("plugin_apis", 0),
             s["skills_total"], s.get("skill_cat_count")))
    print("out: %s" % mpath)
    print("out: %s" % jpath)
    return 0


if __name__ == "__main__":
    sys.exit(main())
