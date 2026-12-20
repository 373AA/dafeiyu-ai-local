# ov-server 部署配置说明（ov.conf 不入库）

`ov.conf` 由 OpenViking server 读取（`OPENVIKING_CONFIG_FILE` 指向它），字段：

| 字段 | 当前值（2026-12-21） | 说明 |
| --- | --- | --- |
| `storage.workspace` | `G:\dafeiyu_v2\data\openviking` | 记忆/向量数据目录 |
| `storage.agfs.backend` / `vectordb.backend` | `local` | 本地文件后端 |
| `embedding.dense.api_base` | `http://127.0.0.1:8082/v1` | 复用 v1 的小车 embedding 服务 |
| `embedding.dense.api_key` | `local-no-auth` | 占位值，本机服务不校验 |
| `embedding.dense.model` | `Qwen3-Embedding-0.6B-Q8_0.gguf` | 1024 维 |
| `vlm.api_base` | `http://127.0.0.1:8090/v1` | 复用 Basalt 本地模型（8090） |
| `vlm.api_key` | 本地占位 key（`sk-basalt-local`） | 仅本机 Basalt 使用，不是云厂商密钥 |
| `vlm.model` | `qwen4-quality` | |
| `memory.extraction_enabled` | `true` | 自动抽取记忆；`session_skill_extraction_enabled=false` |
| `server.host/port/auth_mode` | `127.0.0.1` / `1933` / `dev` | 仅本机，无鉴权 |

因为 `vlm.api_key` 形如 `sk-*`，即使只是本地占位值也不把真实 `ov.conf` 放进 git（仓库约定已跟踪文件不得出现 `sk-` 字样）。
换机时照上表在 `G:\dafeiyu_v2\ov-server\ov.conf` 重建即可；另需在 `~/.openviking/ov.conf` 与 `ovcli.conf` 配 CLI 侧（见备忘）。