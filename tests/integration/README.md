# tests/integration —— 进程外集成探针（类脑 1–4 期 + 工作模式长任务 + 工具层回归）

2026-12-21 从运行缓存 `G:\dafeiyu_v2\cache\` 迁入仓库，防止清缓存/换机丢失。
每个脚本都是独立进程：自建临时 `DFY_DATA_DIR`，不碰真实数据、不启真实内核；`SRC` 由脚本位置自动推导出仓库根。

跑法（v2 venv Python，在仓库根）：

```powershell
$py = 'G:\dafeiyu_v2\venv\Scripts\python.exe'
& $py tests\integration\brain_selftest.py
& $py tests\integration\brain2_selftest.py
& $py tests\integration\brain3_selftest.py
& $py tests\integration\brain4_selftest.py
& $py tests\integration\longtask_selftest.py
& $py tests\integration\tooltest.py        # 139 项，约 25s，输出为 JSON
& $py tests\integration\tavern_res_probe.py
```

通过判据：输出末尾为 `ALL PASS` / `PASS` / `SELFTEST PASS` 等汇总，退出码 0；失败行以 `FAIL` 开头。

| 脚本 | 覆盖 |
| --- | --- |
| `brain_selftest.py` | 类脑一期：统一显著性总线跨进程竞争/四提案方/全局冷却/夜间记忆巩固（规则+模型候选、去重、遗忘、add→memory.json、forget→archived、reject）与主程序接线静态检查 |
| `brain2_selftest.py` | 类脑二期：ACE 经验手册 + 记忆质量指标（巩固报告质量统计） |
| `brain3_selftest.py` | 类脑三期：汤普森采样显著性 + 记忆召回时间衰减 + 自适应推理预算 |
| `brain4_selftest.py` | 类脑四期：P0 剩余（SM-2、退避抖动、EWMA 阈值、重复早停、MMR）+ P1（经验条目 bandit、预测误差、NLI、RRF、语义缓存、滚动摘要、预测误差、集成、ToT）与 `cloud_proxy.py` 接线检查 |
| `longtask_selftest.py` | 工作模式长任务治理（[v2 longtask]）：compaction 配置、参数指纹、空答复追问、max-tokens 续跑、重复调用提醒/中止、压缩熔断、沉默看门狗/步数上限、poll 新字段与结算回调 |
| `tooltest.py` | 工具层回归（`dfy_tools` + `dfy_audit`，139 项）：schema/风险分析/策略/执行器/审计/附件等；原先 `SRC` 还指着 v1 `E:\...`，迁入时改为按 `__file__` 指向当前仓库（实测对 v2 源码 139/139） |
| `tavern_res_probe.py` | tavern-res 外置技能探针：扫描 42 个技能、打开成本、触发词匹配、skill_run 确定性 handler（临时 stats 文件，不启动主程序） |

可选环境变量：`DFY_SRC` 覆盖仓库路径（默认按 `__file__` 推导）；`DFY_PY` 覆盖 brain_selftest 拉起子进程用的 Python（默认 `sys.executable`）。