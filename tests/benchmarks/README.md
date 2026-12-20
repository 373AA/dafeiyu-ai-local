# tests/benchmarks —— 需要真实服务/GPU 的手工基准（不纳入无依赖回归）

这两个脚本会自己拉起 Basalt（`G:\doubaoG\basalt\bin\basalt.exe serve --config quality.json`，端口 8090）做实测，
**不要在 v2 正在使用 Basalt 时运行**；2026-12-21 从 `cache\` 迁入，本轮只做路径自推导适配，未重跑。

| 脚本 | 内容 | 实测结果（2026-12-21 备忘录记录，未在本轮复测） |
| --- | --- | --- |
| `basalt_spec_test.py` | quality 档对比：默认（dflash2+spec8）vs `--drafter mtp` vs `--spec 0`，同一 prompt temp=0 各 2 次 | 默认 142.4/149.9 t/s（acc 40%/47%）vs `--spec 0` 111.7/114.8 t/s，提速 +27%~+31%；`--drafter mtp` 默认预算报 RAM 不足 |
| `basalt_spec_test2.py` | 补测 `--drafter mtp --resident-budget-gib 14`；同进程同请求 ×3 看 temp=0 逐字节确定性 | mtp 加预算后 106.1/105.9 t/s，更慢不推荐；同 prompt 3 次输出 sha 不同 |

跑法：`G:\dafeiyu_v2\venv\Scripts\python.exe tests\benchmarks\basalt_spec_test.py`；
输出默认写 `<v2>\data\.dfy-tmp\basalt_spec_test*\`，可用环境变量 `DFY_BASALT_BENCH_OUT` 改根目录。
路径推导：`REPO` = 仓库根（`__file__` 上三级），`_V2 = dirname(dirname(REPO))`；Basalt 的 `EXE/CFG/cuda13\bin` 仍按本机 `G:\doubaoG` 写死（换机需改这两行）。