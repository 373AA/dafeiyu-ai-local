# -*- coding: utf-8 -*-
"""阶段 4 可选增强自检（project_doc / worktree_util / apply_patch）。

跑法： G:\\dafeiyu_v2\\venv\\Scripts\\python.exe tests\\integration\\stage4_selftest.py
所有读写都在临时目录里，不碰真实数据与仓库。
"""
import os
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
TMP = tempfile.mkdtemp(prefix="stage4_st_")
os.environ["DFY_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["DFY_CACHE_DIR"] = os.path.join(TMP, "cache")
os.environ["DFY_WORKTREE_DIR"] = os.path.join(TMP, "worktrees")
for _k in ("DFY_NO_PROJECT_DOC", "DFY_PROJECT_DIR", "DFY_WORKSPACE",
           "DFY_WORK_MODE", "DFY_DSH_WORK_MODE"):
    os.environ.pop(_k, None)
os.makedirs(os.environ["DFY_DATA_DIR"], exist_ok=True)
os.makedirs(os.environ["DFY_CACHE_DIR"], exist_ok=True)
sys.path.insert(0, SRC)

import dfy_project_doc as PD
import dfy_worktree as WT
import dfy_tools as T

checks = []


def chk(name, cond, detail=""):
    checks.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  << " + str(detail)[:300]))


def read_text(p):
    with open(p, "r", encoding="utf-8", newline="") as f:
        return f.read()


def git(args, cwd=None, check=True):
    p = subprocess.run(["git"] + list(args), cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and p.returncode != 0:
        raise RuntimeError("git %s 失败: %s %s" % (args, p.stdout, p.stderr))
    return p


# ---------------------------------------------------------------- A. project_doc
proj_root = os.path.join(TMP, "doc_root")
proj = os.path.join(proj_root, "myproj")
sub = os.path.join(proj, "src", "sub")
os.makedirs(sub)
with open(os.path.join(proj_root, "AGENTS.md"), "w", encoding="utf-8") as f:
    f.write("ROOT-SHOULD-NOT-LOAD")
with open(os.path.join(proj, "AGENTS.md"), "w", encoding="utf-8") as f:
    f.write("# 规则\nAlways use tabs.\n")
with open(os.path.join(proj, "大肥鱼.md"), "w", encoding="utf-8") as f:
    f.write("第二份约定：回复用中文。")

files = PD.find_docs(sub)
chk("project_doc 就近同时收 AGENTS.md 与大肥鱼.md",
    len(files) == 2 and files[0].endswith("AGENTS.md") and files[1].endswith("大肥鱼.md"), files)
blk = PD.build_block(sub)
chk("project_doc 块含两份内容且不含更上层旧约定",
    "Always use tabs" in blk and "第二份约定" in blk and "ROOT-SHOULD-NOT-LOAD" not in blk, blk)
chk("project_doc 块 ≤ 4096 字节", len(blk.encode("utf-8")) <= 4096, len(blk.encode("utf-8")))

msgs = [{"role": "system", "content": "你是助手"}, {"role": "user", "content": "hi"}]
out = PD.inject(msgs, start=sub)
chk("project_doc 追加到首条 system 且不丢原内容",
    len(out) == 2 and out[0]["content"].startswith("你是助手")
    and "Always use tabs" in out[0]["content"] and len(msgs[0]["content"]) == 4, out)
out2 = PD.inject([{"role": "user", "content": "hi"}], start=sub)
chk("project_doc 无 system 时插到最前",
    out2[0]["role"] == "system" and "[/项目约定]" in out2[0]["content"], out2)

os.environ["DFY_NO_PROJECT_DOC"] = "1"
chk("project_doc DFY_NO_PROJECT_DOC=1 关闭",
    PD.status(sub)["active"] is False and PD.inject(msgs, start=sub) is msgs)
os.environ.pop("DFY_NO_PROJECT_DOC", None)

big_dir = os.path.join(TMP, "doc_big")
os.makedirs(big_dir)
with open(os.path.join(big_dir, "AGENTS.md"), "w", encoding="utf-8") as f:
    f.write("大" * 6000)
big = PD.build_block(big_dir)
chk("project_doc 超长截断且仍 ≤4096 字节",
    len(big.encode("utf-8")) <= 4096 and "截断" in big and big.startswith("[项目约定"), len(big.encode("utf-8")))
chk("project_doc 无约定文件目录返回空块", PD.build_block(os.path.join(TMP, "empty_dir")) == ""
    or not os.path.isdir(os.path.join(TMP, "empty_dir")))
os.makedirs(os.path.join(TMP, "empty_dir"), exist_ok=True)
chk("project_doc 无约定文件目录返回空块(2)", PD.build_block(os.path.join(TMP, "empty_dir")) == "")

# ---------------------------------------------------------------- B. 默认关闭 / 开启挂工具
os.environ.pop("DFY_WORK_MODE", None)
os.environ.pop("DFY_DSH_WORK_MODE", None)
names_off = [(t.get("function") or {}).get("name") for t in T.schemas()]
chk("默认关闭：schemas 不含 worktree_util/apply_patch",
    "worktree_util" not in names_off and "apply_patch" not in names_off)
r_off = T.execute("apply_patch", {"patch": "x"})
chk("默认关闭：execute apply_patch 拒绝为未知工具",
    not r_off.get("ok") and "未知工具" in (r_off.get("error") or ""), r_off)

os.environ["DFY_WORK_MODE"] = "1"
chk("DFY_WORK_MODE=1 开启", WT.enabled() is True)
names_on = [(t.get("function") or {}).get("name") for t in T.schemas()]
chk("开启后 schemas/public_list 含两个工具",
    "worktree_util" in names_on and "apply_patch" in names_on
    and any(x["name"] == "apply_patch" for x in T.public_list()))
rp = T.analyze("apply_patch", {"patch": "--- a/a\n+++ b/a\n"})
chk("apply_patch 风险分级为 write", rp.get("level") == "write", rp)

# ---------------------------------------------------------------- C. worktree_util
plain = os.path.join(TMP, "not_a_repo")
os.makedirs(plain)
try:
    WT.worktree_create(plain, "x")
    ok_plain = False
    err_plain = ""
except Exception as e:
    ok_plain = "不是 git 仓库" in str(e)
    err_plain = str(e)
chk("非 git 目录明确报错", ok_plain, err_plain)

repo = os.path.join(TMP, "demo_repo")
os.makedirs(repo)
git(["init", "-q"], cwd=repo)
# 默认分支名可能是 master/main，直接取当前分支做初始提交
with open(os.path.join(repo, "a.txt"), "w", encoding="utf-8", newline="") as f:
    f.write("line1\nold\nline3\n")
with open(os.path.join(repo, "crlf.txt"), "w", encoding="utf-8", newline="") as f:
    f.write("x\r\nold\r\ny\r\n")
git(["add", "."], cwd=repo)
git(["-c", "user.name=Tester", "-c", "user.email=t@example.com", "commit", "-q", "-m", "init"], cwd=repo)

try:
    WT.worktree_create(repo, "bad name")
    ok_name = False
except Exception as e:
    ok_name = "name" in str(e)
chk("worktree name 非法被拒", ok_name)

wt = WT.worktree_create(repo, "feat1")
chk("worktree create 返回目录与默认分支",
    os.path.isdir(wt["path"]) and wt["branch"] == "dfy/feat1"
    and os.path.normcase(wt["path"]).startswith(os.path.normcase(os.environ["DFY_WORKTREE_DIR"])), wt)
lst = WT.worktree_list(repo)
chk("worktree list 含主树+新树",
    lst["count"] == 2 and any(x.get("branch") == "dfy/feat1" for x in lst["worktrees"]), lst)
try:
    WT.worktree_create(repo, "feat1")
    ok_dup = False
except Exception as e:
    ok_dup = "分支已存在" in str(e) or "目录已存在" in str(e)
chk("重复创建同名 worktree 被拒", ok_dup)

try:
    WT.worktree_remove(repo, repo)
    ok_main = False
except Exception as e:
    ok_main = "主工作树" in str(e)
chk("拒绝移除主工作树", ok_main)

with open(os.path.join(wt["path"], "a.txt"), "w", encoding="utf-8") as f:
    f.write("dirty\n")
try:
    WT.worktree_remove(repo, wt["path"])
    ok_dirty = False
except Exception as e:
    ok_dirty = "未提交改动" in str(e)
chk("脏 worktree 拒绝移除", ok_dirty)

git(["checkout", "--", "a.txt"], cwd=wt["path"])
rm = WT.worktree_remove(repo, wt["path"])
chk("干净 worktree 移除成功", rm.get("ok") and not os.path.exists(wt["path"]), rm)
chk("移除后 list 只剩主树", WT.worktree_list(repo)["count"] == 1)

r_exec = T.execute("worktree_util", {"action": "list", "repo": repo})
chk("dfy_tools.execute worktree_util 走通", r_exec.get("ok") and "worktrees" in r_exec.get("content", ""), r_exec)

# ---------------------------------------------------------------- D. apply_patch
patch1 = """diff --git a/a.txt b/a.txt
index 111..222 100644
--- a/a.txt
+++ b/a.txt
@@ -1,3 +1,3 @@
 line1
-old
+new
 line3
--- /dev/null
+++ b/c.txt
@@ -0,0 +1,2 @@
+hello
+world
--- a/crlf.txt
+++ b/crlf.txt
@@ -1,3 +1,3 @@
 x
-old
+new2
 y
"""
res = WT.apply_patch(patch1, repo)
chk("apply_patch 多文件更新+新建成功",
    res["ok"] and res["total_added"] == 4 and res["total_removed"] == 2
    and len(res["files"]) == 3, res)
chk("apply_patch 更新内容正确",
    read_text(os.path.join(repo, "a.txt")) == "line1\nnew\nline3\n", read_text(os.path.join(repo, "a.txt")))
chk("apply_patch 新建内容正确",
    read_text(os.path.join(repo, "c.txt")) == "hello\nworld\n", read_text(os.path.join(repo, "c.txt")))
chk("apply_patch 保留 CRLF",
    read_text(os.path.join(repo, "crlf.txt")) == "x\r\nnew2\r\ny\r\n")

before_a = read_text(os.path.join(repo, "a.txt"))
bad_ctx = """--- a/a.txt
+++ b/a.txt
@@ -1,3 +1,3 @@
 line1
-WRONG
+boom
 line3
--- /dev/null
+++ b/never.txt
@@ -0,0 +1,1 @@
+should-not-exist
"""
try:
    WT.apply_patch(bad_ctx, repo)
    ok_bad = False
except Exception as e:
    ok_bad = "上下文不匹配" in str(e)
chk("上下文不匹配报错且零写入",
    ok_bad and read_text(os.path.join(repo, "a.txt")) == before_a
    and not os.path.exists(os.path.join(repo, "never.txt")))

for bad_name, bad_patch, needle in [
    ("越界路径", "--- /dev/null\n+++ b/../evil.txt\n@@ -0,0 +1,1 @@\n+x\n", ".."),
    ("绝对路径", "--- /dev/null\n+++ C:/evil.txt\n@@ -0,0 +1,1 @@\n+x\n", "绝对路径"),
    ("改 .git", "--- a/.git/config\n+++ b/.git/config\n@@ -1,1 +1,1 @@\n-a\n+b\n", ".git"),
]:
    try:
        WT.apply_patch(bad_patch, repo)
        okp = False
        msg = "未报错"
    except Exception as e:
        msg = str(e)
        okp = needle in msg
    chk("apply_patch 拒绝" + bad_name, okp, msg)

del_patch = """--- a/c.txt
+++ /dev/null
@@ -1,2 +0,0 @@
-hello
-world
"""
res_del = WT.apply_patch(del_patch, repo)
chk("apply_patch 删除文件成功",
    res_del.get("ok") and not os.path.exists(os.path.join(repo, "c.txt")) and res_del["files"][0]["action"] == "delete",
    res_del)

r_bad_exec = T.execute("apply_patch", {"patch": "not a diff", "base": repo})
chk("dfy_tools.execute 坏补丁返回 ok=False",
    not r_bad_exec.get("ok") and r_bad_exec.get("error"), r_bad_exec)
r_ok_exec = T.execute("apply_patch", {"patch": "--- a/a.txt\n+++ b/a.txt\n@@ -1,3 +1,3 @@\n line1\n-new\n+newest\n line3\n",
                                     "base": repo})
chk("dfy_tools.execute 好补丁返回 ok=True",
    r_ok_exec.get("ok") and "newest" in read_text(os.path.join(repo, "a.txt")), r_ok_exec)

# ---------------------------------------------------------------- E. 主程序静态接线
main_src = read_text(os.path.join(SRC, "大肥鱼AI.py"))
skill_src = read_text(os.path.join(SRC, "dfy_skill_api.py"))
agent_api_src = read_text(os.path.join(SRC, "dfy_agent_api.py"))
chk("主程序 _with_project_doc 与 _with_stage4_context",
    "def _with_project_doc(" in skill_src and "def _with_stage4_context(" in skill_src
    and "from dfy_skill_api import" in main_src)
chk("主程序 agent_run/agent_send 都套 _with_stage4_context",
    agent_api_src.count("_with_stage4_context(_with_pet_bridge(_with_skill_cards(") >= 2)
chk("主程序 _agent_impls 条件注入 worktree/apply_patch",
    'impls["worktree_util"]' in agent_api_src and 'impls["apply_patch"]' in agent_api_src
    and "dfy_worktree" in agent_api_src)
chk("dfy_tools 通过 _work_tools 接入可选工具",
    "def _work_tools(" in read_text(os.path.join(SRC, "dfy_tools.py")))

# ---------------------------------------------------------------- F. 场景自动开关
os.environ.pop("DFY_WORK_MODE", None)
os.environ.pop("DFY_DSH_WORK_MODE", None)
chk("场景缺省：无场景无 env 关闭", WT.enabled() is False)
chk("场景识别：普通聊天不开", WT.detect_scene([{"role": "user", "content": "今天天气怎么样"}]).get("active") is False)
chk("场景识别：纯代码问答不开",
    WT.detect_scene([{"role": "user", "content": "这段代码是什么意思，解释一下"}]).get("active") is False)
sc_code = WT.detect_scene([{"role": "user", "content": "帮我修改代码，修复这个 bug 并提交"}])
chk("场景识别：改代码/修 bug -> coding", sc_code.get("active") is True and sc_code.get("scene") == "coding", sc_code)
sc_cont = WT.detect_scene([{"role": "user", "content": "帮我重构 dfy_worktree.py 代码"},
                           {"role": "assistant", "content": "好"},
                           {"role": "user", "content": "继续"}])
chk("场景识别：短追问沿用上一轮编码场景", sc_cont.get("active") is True, sc_cont)
chk("场景识别：opts.scene 可显式覆盖",
    WT.detect_scene([{"role": "user", "content": "改代码"}], {"scene": "chat"}).get("active") is False
    and WT.detect_scene([{"role": "user", "content": "你好"}], {"scene": "coding"}).get("active") is True)
with WT.scene_scope(sc_code):
    names_sc = [(t.get("function") or {}).get("name") for t in T.schemas()]
    chk("编码场景内自动暴露两个工具", WT.enabled() is True
        and "worktree_util" in names_sc and "apply_patch" in names_sc, names_sc)
    chk("编码场景提示词带开启原因", "本轮已开启" in WT.context_hint())
    chk("agent_api._agent_impls 场景内注入执行器",
        "worktree_util" in __import__("dfy_agent_api")._agent_impls())
    os.environ["DFY_WORK_MODE"] = "0"
    chk("显式 DFY_WORK_MODE=0 可强制关", WT.enabled() is False)
    os.environ.pop("DFY_WORK_MODE", None)
names_sc2 = [(t.get("function") or {}).get("name") for t in T.schemas()]
chk("退出场景后自动关闭", WT.enabled() is False
    and "worktree_util" not in names_sc2 and "apply_patch" not in names_sc2, names_sc2)
os.environ["DFY_WORK_MODE"] = "1"
chk("显式 DFY_WORK_MODE=1 仍可强制开", WT.enabled() is True)
os.environ.pop("DFY_WORK_MODE", None)
chk("agent_api 两个入口都套 _scene_of",
    read_text(os.path.join(SRC, "dfy_agent_api.py")).count("with _scene_of(messages") >= 2)

passed = sum(1 for _, ok in checks if ok)
print("\nSTAGE4_SELFTEST %d/%d" % (passed, len(checks)))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(0 if passed == len(checks) else 1)