# 大肥鱼 v2 开发约定（主程序红线）

适用仓库：`G:\dafeiyu_v2\src\dafeiyu-ai-local`（部署根 `G:\dafeiyu_v2`）。

## 1. 主程序行数硬上限

- **`大肥鱼AI.py` 必须 `< 3000` 行**（2026-12-21 18:20 基线：2618 行）。
- 任何改动不得突破 3000 行；接近上限时先拆模块再合入。
- `tests\integration\split_selftest.py` 的 **G1** 检查会硬性校验 `< 3000`，超限即回归失败。

## 2. 新功能一律写独立模块

- 新功能/新 API/新业务逻辑放到独立的 `dfy_<域>_api.py` 或 `dfy_<能力>.py` 模块，不写进 `大肥鱼AI.py`。
- 主程序**只允许**：
  - 同名兼容导入：`from dfy_xxx_api import ...`（需要模块对象时 `import dfy_xxx_api as _xxx_api`）；
  - 极薄的转发函数：`def name(...): return _xxx_api.name(...)`，不得夹带业务逻辑；
  - 运行期钩子赋值：`_xxx_api.WINDOW = window`、`_xxx_api.UI_PUSH = _ui_push`、`_xxx_api.AGENT_RUN = agent_run` 等。
- 已有兼容导入与 `window.expose(...)` 暴露名称保持不变，保证前端与旧调用点无感。

## 3. 模块拆分规范

- 运行期依赖主程序对象时用模块级 hook 变量注入（`WINDOW = None` / `UI_PUSH = None` / `AGENT_RUN = None` / `SHOT_FOR_MODEL = None`），主程序在对象就绪后赋值。
- 需要主程序或其他域函数时优先从已拆模块直接导入；出现循环风险时改为**函数内惰性导入**（参考 `dfy_agent_api._swarm_tool_call`）。
- 新模块导出名同步加入 `tests\integration\split_selftest.py` 的 `STAGE2B_GROUPS`，钩子 token 同步加入 C4 断言；静态读取主程序的测试（runtime/stage4/swarm/brain 等）同步改读新模块。
- 拆分前备份 `大肥鱼AI.py` 与受影响的 `split_selftest.py` 到 `G:\dafeiyu_v2\backups\20261221-<批次>\`。

## 4. 交付门禁

1. `python -m py_compile 大肥鱼AI.py <新模块>`
2. `tests\integration\split_selftest.py`（84 项 + G1 行数门禁）
3. 14 个 integration 全过、`tests\integration\tooltest.py` 141/141
4. `python tools\e2e_preflight.py --json G:\dafeiyu_v2\logs\e2e-preflight.json` 无 FAIL（warning 为外部账号/历史日志缺口）
5. `check-v2.ps1 -Deep` exit 0；重启后 8 端口 LISTEN，`main.err.log` / `proxy.err.log` 0 字节，`ui-error.log` 仅 `[diag]`
5. 提交并 push，回填 `G:\dafeiyu_v2\README.md`、`E:\doubaozhuangyong\dafeiyu\备忘-未完成清单.md` 与当轮工作文档。