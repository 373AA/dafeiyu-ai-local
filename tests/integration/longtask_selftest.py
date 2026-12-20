# -*- coding: utf-8 -*-
"""工作模式长任务治理自检（[v2 longtask]）——不启真实内核，用假 rt 驱动事件/看门狗/结算/轮询。

覆盖：
  A 内核 compaction 配置生成与阈值计算
  B 参数指纹规范化
  C 空答复自动追问一次 / 两次后判错 / 仅交付文件合成答复
  D max-tokens 续跑仍正常
  E 重复调用提醒（3 次）与硬中止（5 次），PTC 子调用同样计数，排除表不计数
  F 压缩事件步骤、失败计数、连续失败熔断、总次数熔断
  G 沉默看门狗（警告/中止/挂问答豁免）、步数软硬上限、总墙钟
  H poll 新字段、结算回调 _ON_SETTLE、stopped 状态、_run_code_step

跑法： G:\dafeiyu_v2\venv\Scripts\python.exe tests\integration\longtask_selftest.py
"""
import json
import os
import sys
import tempfile
import time
import threading

TMP = tempfile.mkdtemp(prefix="dfy_longtask_selftest_")
os.environ["DFY_DATA_DIR"] = TMP
os.environ["DFY_DSH_HOME"] = os.path.join(TMP, "dshhome")
os.environ["DFY_SKILLS_DIR"] = os.path.join(TMP, "noskills")
os.environ["DFY_BIN_DIR"] = os.path.join(TMP, "bin")
os.environ["DFY_DSH_TIMEOUT"] = "3600"

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
sys.path.insert(0, SRC)
import dfy_dshsdk as dsh  # noqa: E402

PASS = 0
FAIL = []
FAILED = []


def check(name, cond, info=""):
    global PASS
    if cond:
        PASS += 1
        print("PASS  " + name)
    else:
        FAIL.append((name, info))
        print("FAIL  %s  %s" % (name, info))


class FakeRt(dsh._Rt):
    def __init__(self):
        self.key = "test"
        self.sid = "sdk-test"
        self.job = None
        self.lock = threading.RLock()
        self.interrupted = 0
        self.steers = []
        self.prompts = []

    def interrupt(self):
        self.interrupted += 1
        return {"ok": True}

    def steer(self, text):
        self.steers.append(text)
        return {"messageId": "m1"}

    def prompt(self, j, text):
        self.prompts.append(text)
        self.job = j
        return {"ok": True}


def new_job(**kw):
    now = time.time()
    j = {"id": "j-" + os.urandom(3).hex(), "task": "测试任务", "sid": "sdk-test", "key": "test",
         "state": "run", "steps": [], "answer": "", "error": "", "think": "", "ms": 0,
         "answer_carry": "", "t0": now, "step": 0, "phase": "starting",
         "last_activity": now, "n_tools": 0, "compacts": 0, "compact_fail": 0,
         "compact_streak": 0, "empty_retries": 0, "loop_warned": [], "_calls": [],
         "step_soft_warned": False, "silence_warned": False,
         "subagents": {}, "child_done": set(), "waiting": 0, "turns": 0,
         "resume_pending": False, "in_turn": False, "sub_finished_in_turn": False,
         "limit_retries": 0, "continuation_pending": False, "continue_prompt": "",
         "deliverables": []}
    j.update(kw)
    return j


def ev(rt, j, t, d=None):
    rt.job = j
    rt._on_event({"sessionId": rt.sid, "event": {"type": t, "data": d or {}}})


def asst(rt, j, text):
    ev(rt, j, "assistant/message", {"message": {"content": [{"type": "text", "text": text}]}})


def turn_end(rt, j, kind="completed", extra=None):
    reason = {"kind": kind}
    if extra:
        reason.update(extra)
    ev(rt, j, "turn/end", {"reason": reason})


def wait_state(j, want=("done", "err"), timeout=3.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if j.get("state") in want:
            return True
        time.sleep(0.02)
    return j.get("state") in want


def wait_until(fn, timeout=2.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if fn():
            return True
        time.sleep(0.02)
    return fn()


# ---------------------------------------------------------------- A 内核压缩配置
info = dsh.ensure_profile()
pf = dsh.PROFILE_DIR / "cordis.patch.yml"
pt = pf.read_text(encoding="utf-8")
check("A1 ensure_profile 生成 patch", bool(info.get("ok")) and pf.exists(), str(info))
check("A2 patch 含 compaction-basic 段", "- id: compaction-basic" in pt)
check("A3 headroomTokens=4096", "headroomTokens: 4096" in pt)
check("A4 compactionRetries=1 且 maxOverflowRetries=1",
      "compactionRetries: 1" in pt and "maxOverflowRetries: 1" in pt)


def _spec_threshold(ctx, out, headroom=4096, ratio=0.8):
    return int(min(ctx * ratio, ctx - out - headroom))


check("A5 阈值 cloud/deepseek-flash=94208", _spec_threshold(131072, 32768) == 94208, str(_spec_threshold(131072, 32768)))
check("A6 阈值 cloud/deepseek-v4-pro=209715", _spec_threshold(262144, 16384) == 209715, str(_spec_threshold(262144, 16384)))
check("A7 阈值 basalt/32K=20480", _spec_threshold(32768, 8192) == 20480, str(_spec_threshold(32768, 8192)))
check("A8 旧默认 65536 确实会把云端阈值压到 32768（根因复核）", _spec_threshold(131072, 32768, headroom=65536) == 32768)

# ---------------------------------------------------------------- B 指纹规范化
fp1 = dsh._call_fp("run_code", json.dumps({"description": "a", "code": "1+1"}))
fp2 = dsh._call_fp("run_code", json.dumps({"code": "1+1", "description": "另一句描述"}))
fp3 = dsh._call_fp("run_code", json.dumps({"code": "1+2"}))
check("B1 description 不同但代码相同指纹一致", fp1 == fp2, fp1 + " vs " + fp2)
check("B2 代码不同指纹不同", fp1 != fp3)
check("B3 畸形参数不抛异常", bool(dsh._call_fp("pwsh", "{not json")))

# ---------------------------------------------------------------- C 空答复
rt = FakeRt()
j = new_job()
ev(rt, j, "turn/start")
ev(rt, j, "step/start", {"step": 1})
ev(rt, j, "assistant/message", {"message": {"content": [{"type": "reasoning", "text": "只想不说"}]}})
turn_end(rt, j, "completed")
check("C1 空答复不直接结算", j["state"] == "run")
check("C2 设置自动追问一次", j.get("continuation_pending") is True and j.get("continue_prompt") == dsh.EMPTY_CONTINUE_PROMPT)
check("C3 步骤含空答复提示", any("没有给出文字结论" in s.get("t", "") for s in j["steps"]))
check("C4 empty_retries=1", j.get("empty_retries") == 1)
# 模拟续跑一轮给了答复
j["continuation_pending"] = False
j["continue_prompt"] = ""
ev(rt, j, "turn/start")
asst(rt, j, "做完了：已生成 a.txt")
turn_end(rt, j, "completed")
check("C5 续问后正常结算", j["state"] == "done" and "a.txt" in j["answer"] and not j["error"])

j = new_job()
ev(rt, j, "turn/start")
turn_end(rt, j, "completed")
j["continuation_pending"] = False
ev(rt, j, "turn/start")
turn_end(rt, j, "completed")
check("C6 两次空答复判错", j["state"] == "err" and "没有给出任何文字结论" in j["error"], "%s/%s" % (j["state"], j["error"]))

rt2 = FakeRt()
j = new_job()
ev(rt2, j, "turn/start")
ev(rt2, j, "deliverables/presented", {"files": [{"path": r"G:\x\out.docx", "description": "报告"}]})
turn_end(rt2, j, "completed")
check("C7 仅交付文件不算空答复", j["state"] == "done" and "G:\\x\\out.docx" in j["answer"] and not j["error"],
      "%s/%s" % (j["state"], j["answer"][:40]))

# ---------------------------------------------------------------- D max-tokens 续跑
rt3 = FakeRt()
j = new_job()
ev(rt3, j, "turn/start")
asst(rt3, j, "第一段")
turn_end(rt3, j, "max-tokens")
check("D1 max-tokens 设续跑与提示", j["continuation_pending"] is True and j["continue_prompt"] == dsh.MAX_TOKENS_CONTINUE_PROMPT
      and j["answer_carry"] == "第一段" and j["limit_retries"] == 1)
j["continuation_pending"] = False
ev(rt3, j, "turn/start")
asst(rt3, j, "第二段")
turn_end(rt3, j, "completed")
check("D2 续跑后拼接答复", j["state"] == "done" and j["answer"] == "第一段第二段", repr(j.get("answer")))

# ---------------------------------------------------------------- E 重复调用
rt4 = FakeRt()
j = new_job()
ev(rt4, j, "turn/start")
arg = json.dumps({"description": "看一眼", "command": "Get-ChildItem"})
for i in range(3):
    ev(rt4, j, "tool/call", {"name": "pwsh", "arguments": arg})
ok_steer = wait_until(lambda: len(rt4.steers) >= 1)
check("E1 同调用 3 次追加提醒步骤", any("重复调用 pwsh" in s.get("t", "") for s in j["steps"]))
check("E2 3 次时后台投引导", ok_steer and "pwsh" in rt4.steers[0], str(rt4.steers[:1]))
check("E3 3 次仅提醒不中止", j["state"] == "run" and rt4.interrupted == 0)
# 继续到第 5 次
ev(rt4, j, "tool/call", {"name": "pwsh", "arguments": arg})
ev(rt4, j, "tool/call", {"name": "pwsh", "arguments": arg})
settled = wait_state(j, timeout=3.0)
check("E4 同调用 5 次硬中止", settled and j["state"] == "err" and "重复调用循环" in j["error"], "%s/%s" % (j["state"], j["error"]))
check("E5 中止时 interrupt 内核", wait_until(lambda: rt4.interrupted >= 1))

rt5 = FakeRt()
j = new_job()
ev(rt5, j, "turn/start")
for i in range(3):
    ev(rt5, j, "tool/ptc-dispatch", {"name": "pwsh", "arguments": {"description": "d%d" % i, "command": "dir"}})
ok_steer = wait_until(lambda: len(rt5.steers) >= 1)
check("E6 PTC 子调用重复也提醒", any("重复调用 pwsh" in s.get("t", "") for s in j["steps"]) and ok_steer)

rt6 = FakeRt()
j = new_job()
ev(rt6, j, "turn/start")
for i in range(8):
    ev(rt6, j, "tool/call", {"name": "job_output", "arguments": json.dumps({"id": "job-1"})})
time.sleep(0.15)
check("E7 排除表工具不触发", j["state"] == "run" and not rt6.steers and not any("重复调用" in s.get("t", "") for s in j["steps"]))

# ---------------------------------------------------------------- F 压缩事件
rt7 = FakeRt()
j = new_job()
ev(rt7, j, "turn/start")
ev(rt7, j, "compaction/start", {"compactionId": "c1"})
check("F1 压缩开始进步骤且 phase=compacting", j["compacts"] == 1 and j["phase"] == "compacting"
      and any("正在压缩上下文" in s.get("t", "") for s in j["steps"]))
ev(rt7, j, "compaction/end", {"compactionId": "c1", "error": "summary is not smaller"})
check("F2 压缩失败计数", j["compact_fail"] == 1 and j["compact_streak"] == 1
      and any("上下文压缩失败" in s.get("t", "") for s in j["steps"]))
ev(rt7, j, "compaction/start", {"compactionId": "c2"})
ev(rt7, j, "compaction/end", {"compactionId": "c2"})
check("F3 压缩成功清零连续失败", j["compact_streak"] == 0 and j["compact_fail"] == 1 and j["compacts"] == 2)

rt8 = FakeRt()
j = new_job()
ev(rt8, j, "turn/start")
for i in range(dsh.COMPACT_LOOP_ERR):
    ev(rt8, j, "compaction/start", {"compactionId": "x%d" % i})
    ev(rt8, j, "compaction/end", {"compactionId": "x%d" % i, "error": "summary is not smaller"})
settled = wait_state(j, timeout=3.0)
check("F4 连续压缩失败熔断", settled and j["state"] == "err" and "上下文压缩连续失败" in j["error"], "%s/%s" % (j["state"], j["error"]))
check("F5 熔断后 interrupt", wait_until(lambda: rt8.interrupted >= 1))

rt9 = FakeRt()
j = new_job()
ev(rt9, j, "turn/start")
for i in range(dsh.COMPACT_LOOP_TOTAL + 1):
    ev(rt9, j, "compaction/start", {"compactionId": "y%d" % i})
    ev(rt9, j, "compaction/end", {"compactionId": "y%d" % i})
    if j.get("_aborting"):
        break
settled = wait_state(j, timeout=3.0)
check("F6 压缩总次数熔断", settled and j["state"] == "err" and "压缩次数过多" in j["error"], "%s/%s" % (j["state"], j["error"]))

# ---------------------------------------------------------------- G 看门狗
rt10 = FakeRt()
j = new_job()
ev(rt10, j, "turn/start")
now = time.time()
j["last_activity"] = now - dsh.SILENCE_WARN - 1
rt10._watchdog(j, now)
check("G1 沉默超警告线追加提醒", j["state"] == "run" and j.get("silence_warned") and any("没有新动静" in s.get("t", "") for s in j["steps"]))
n_before = len(j["steps"])
rt10._watchdog(j, now)
check("G2 同一次沉默不重复提醒", len(j["steps"]) == n_before)
j["last_activity"] = time.time() - dsh.SILENCE_ABORT - 1
rt10._watchdog(j, time.time())
settled = wait_state(j, timeout=3.0)
check("G3 超中止线判卡死", settled and j["state"] == "err" and "没有任何新事件" in j["error"], "%s/%s" % (j["state"], j["error"]))
check("G4 卡死中止也 interrupt", wait_until(lambda: rt10.interrupted >= 1))

rt11 = FakeRt()
j = new_job()
ev(rt11, j, "turn/start")
with dsh._QLOCK:
    dsh._QUESTIONS["req-x"] = {"requestId": "req-x", "sessionId": "sdk-test", "job": j["id"], "key": "test",
                               "questions": [], "ev": threading.Event(), "result": None, "state": "open",
                               "created": time.time()}
j["last_activity"] = time.time() - dsh.SILENCE_ABORT - 5
j["t0"] = time.time() - dsh.TIMEOUT - 5
rt11._watchdog(j, time.time())
check("G5 挂起问答时不判沉默/超时", j["state"] == "run" and rt11.interrupted == 0)
with dsh._QLOCK:
    dsh._QUESTIONS.pop("req-x", None)

rt12 = FakeRt()
j = new_job(n_tools=dsh.STEP_SOFT)
ev(rt12, j, "turn/start")
rt12._watchdog(j, time.time())
ok_steer = wait_until(lambda: len(rt12.steers) >= 1)
check("G6 步数软上限提醒收尾", j["state"] == "run" and j.get("step_soft_warned") and ok_steer and "收尾" in rt12.steers[0])
check("G7 软上限只提醒一次", len(j["steps"]) == 1)
j["n_tools"] = dsh.STEP_HARD
rt12._watchdog(j, time.time())
settled = wait_state(j, timeout=3.0)
check("G8 步数硬上限中止", settled and j["state"] == "err" and "步数达到上限" in j["error"], "%s/%s" % (j["state"], j["error"]))

rt13 = FakeRt()
j = new_job()
ev(rt13, j, "turn/start")
j["t0"] = time.time() - dsh.TIMEOUT - 2
j["last_activity"] = time.time()
rt13._watchdog(j, time.time())
settled = wait_state(j, timeout=3.0)
check("G9 总墙钟超时中止", settled and j["state"] == "err" and "超时" in j["error"], "%s/%s" % (j["state"], j["error"]))
check("G10 TIMEOUT 默认 3600", dsh.TIMEOUT == 3600, str(dsh.TIMEOUT))

# ---------------------------------------------------------------- H 其它
rt14 = FakeRt()
j = new_job(task="轮询字段测试")
ev(rt14, j, "turn/start")
ev(rt14, j, "step/start", {"step": 1})
ev(rt14, j, "tool/call", {"name": "run_code", "arguments": json.dumps({"description": "跑一下", "code": "await tools.pwsh({command:'1'})"})})
ev(rt14, j, "compaction/start", {"compactionId": "z1"})
with dsh._LOCK:
    dsh._JOBS[j["id"]] = j
p = dsh.poll(j["id"])
check("H1 poll 返回新字段", all(k in p for k in ("elapsed_s", "phase", "activity_s", "compacts", "compact_fail", "step", "n_tools")))
check("H2 poll 阶段与计数", p["phase"] == "compacting" and p["compacts"] == 1 and p["n_tools"] == 1 and p["step"] == 1,
      "%s %s %s %s" % (p.get("phase"), p.get("compacts"), p.get("n_tools"), p.get("step")))
st0 = p["steps"][0]
check("H3 run_code 步骤带 hint/详情", "终端" in (st0.get("hint") or "") and "pwsh" in (st0.get("detail") or ""), str(st0)[:80])
check("H4 压缩开始步骤可在 poll 看到", any("正在压缩上下文" in s.get("t", "") for s in p["steps"]))

cbs = []
dsh._ON_SETTLE = lambda job: cbs.append(job.get("id"))
j2 = new_job()
ev(rt14, j2, "turn/start")
asst(rt14, j2, "结论")
turn_end(rt14, j2, "completed")
check("H5 _ON_SETTLE 结算回调生效（修复 _base 未定义）", j2["state"] == "done" and j2["id"] in cbs, str(cbs))
dsh._ON_SETTLE = None

rt15 = FakeRt()
j = new_job(stopped=True)
turn_end(rt15, j, "aborted")
check("H6 stopped 无答复时不会被误判为空答复（保留已停止标记）",
      j["state"] in ("done", "err") and j.get("stopped") and "没有给出任何文字结论" not in (j.get("error") or ""),
      "%s/%s" % (j["state"], j["error"]))
j = new_job()
ev(rt15, j, "turn/start")
turn_end(rt15, j, "error", {"error": {"message": "HTTP 502 Bad Gateway"}})
settled = wait_state(j, timeout=2.0)
check("H7 错误回合仍能结算为 err", settled and j["state"] == "err" and "502" in j["error"], "%s/%s" % (j["state"], j.get("error")))

# 有答复同时出错：状态 done 但 error 保留给前端显示
rt16 = FakeRt()
j = new_job()
ev(rt16, j, "turn/start")
asst(rt16, j, "已完成一半")
turn_end(rt16, j, "error", {"error": {"message": "HTTP 500"}})
check("H8 有部分答复时保留答复与错误", j["state"] == "done" and "已完成一半" in j["answer"] and "500" in j["error"])

print("")
print("TOTAL PASS=%d FAIL=%d" % (PASS, len(FAIL)))
if FAIL:
    for n, i in FAIL:
        print("  FAILED:", n, i)
    sys.exit(1)