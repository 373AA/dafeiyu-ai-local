# -*- coding: utf-8 -*-
"""真模型蜂群冒烟（默认云端 deepseek-flash；只读蜂群，读本机 README 两节做对比汇总）。

用法： G:\\dafeiyu_v2\\venv\\Scripts\\python.exe tests\\integration\\swarm_smoke.py [--timeout 240] [--model deepseek-flash]
- 模型路由与主程序一致：llm_params.payload + api_base.chat_target + dfy_llm.chat_once（不流式）。
- 子代理默认只读（READ_TOOLS），不写任何文件；只有蜂群自身的落盘（data/swarm/runs/<run_id>/）。
- 数据目录：DFY_DATA_DIR 未设时用 G:\\dafeiyu_v2\\data（运行目录的 cloud_config.json 在那），
  所以这次冒烟在真实索引里也会留一条记录；跑完可以按 run_id 在「🐝 蜂群监工」面板看到。
"""
import argparse
import json
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
sys.path.insert(0, SRC)
# 注意：本机用户级环境变量 DFY_DATA_DIR 仍指向 v1 的 G:\dafeiyu\data，会盖掉 setdefault，
# 所以这里显式覆盖为 v2 运行数据目录（要换目录用 SWARM_SMOKE_DATA_DIR / SWARM_SMOKE_CACHE_DIR）。
os.environ["DFY_DATA_DIR"] = os.environ.get("SWARM_SMOKE_DATA_DIR") or r"G:\dafeiyu_v2\data"
os.environ["DFY_CACHE_DIR"] = os.environ.get("SWARM_SMOKE_CACHE_DIR") or r"G:\dafeiyu_v2\cache"

import api_base          # noqa: E402
import llm_params        # noqa: E402
import dfy_llm           # noqa: E402
import dfy_tools as T    # noqa: E402
import dfy_swarm as S    # noqa: E402

# 注意：read_file 回填给模型的上限约 4000 字，所以只对比 README 开头两节（目录结构 / 怎么用）；
# 末尾的「工具运行时治理」「并行只读工具」超出只读可见范围，需要 run_python 分段读才能覆盖。
DEFAULT_GOAL = ("只读打开 G:\\dafeiyu_v2\\README.md，对比开头「## 目录结构」和「## 怎么用」两节："
                "每节各列 3 条要点，再给 2 条差异。不要修改任何文件；结论里写明你读到的章节标题作为依据。")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--goal", default=DEFAULT_GOAL)
    ap.add_argument("--model", default="deepseek-flash")
    ap.add_argument("--timeout", type=float, default=240)
    ap.add_argument("--max-subtasks", type=int, default=4)
    ap.add_argument("--max-workers", type=int, default=2)
    ap.add_argument("--no-audit", action="store_true")
    a = ap.parse_args()

    mdl = api_base.normalize_model(a.model) or a.model
    c = api_base.config()
    if api_base.active_mode(c) == "local":
        print("[smoke] 警告：当前 cloud_config 是本地模式，model=%r 可能不对应已加载档位" % mdl)
    print("[smoke] data_dir=%s model=%s target=%s" % (os.environ["DFY_DATA_DIR"], mdl, api_base.chat_target(mdl)[0]))

    def _once(msgs, tools, think):
        body = llm_params.payload(mdl, msgs, stream=False, num_predict=1200, think=think)
        if tools:
            body["tools"] = tools
        u = api_base.chat_target(mdl)[0]
        return dfy_llm.chat_once(u, body, timeout=180, opener=api_base.opener())

    chat = S.wrap_chat_once(_once)

    events = []
    sw = S.start(a.goal, chat, impls=T.default_impls(), schemas=T.schemas(),
                 opts={"model": mdl, "max_subtasks": a.max_subtasks, "max_workers": a.max_workers,
                       "worker_timeout": 180, "run_timeout": max(150, int(a.timeout)),
                       "audit_on": not a.no_audit, "audit_timeout": 90, "audit_max_steps": 4},
                 on_event=lambda k, p: events.append(k))
    print("run_id=%s dir=%s" % (sw.run_id, sw.run_dir))
    t0 = time.time()
    last = ""
    while time.time() - t0 < a.timeout:
        snap = S.snapshot(sw.run_id) or {}
        st = snap.get("status")
        if st not in S.ACTIVE_STATUSES:
            break
        if st != last:
            print("[+%.0fs] status=%s" % (time.time() - t0, st))
            last = st
        time.sleep(2)
    snap = S.snapshot(sw.run_id) or {}
    brief = {
        "run_id": sw.run_id, "status": snap.get("status"), "plan_source": snap.get("plan_source"),
        "waves": snap.get("waves"), "elapsed_ms": snap.get("elapsed_ms"), "stats": snap.get("stats"),
        "audit": {k: (snap.get("audit") or {}).get(k) for k in ("status", "verdict", "issues", "issues_reworked", "note", "steps")},
        "subtasks": [{"id": s.get("id"), "title": s.get("title"), "status": s.get("status"),
                      "verdict": s.get("verdict"), "rework": s.get("rework"),
                      "steps": [(x.get("name"), x.get("ok")) for x in (s.get("steps") or [])],
                      "summary": s.get("summary"), "error": s.get("error")}
                     for s in (snap.get("subtasks") or [])],
        "final_chars": len(snap.get("final") or ""), "error": snap.get("error"),
    }
    print(json.dumps(brief, ensure_ascii=False, indent=2))
    print("\n=== FINAL ===\n" + (snap.get("final") or "（无）"))
    ok = snap.get("status") in ("done", "partial")
    print("\n[smoke] %s status=%s elapsed=%ss run_id=%s" % ("PASS" if ok else "FAIL", snap.get("status"),
                                                          int(time.time() - t0), sw.run_id))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())