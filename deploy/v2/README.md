# deploy/v2 —— v2 部署目录里「不在 src 仓里」的源码/胶水脚本

这些文件是 `G:\dafeiyu_v2` 里直接运行、但更新器（只管 src 仓）覆盖不到的源码。
仓库 `deploy/v2/` 保存它们的**唯一源快照**，部署目录保留运行副本：

| 仓库内（源） | 部署位置（运行副本） | 说明 |
| --- | --- | --- |
| `cloud_proxy.py`（仓根） | `G:\dafeiyu_v2\proxy\cloud_proxy.py` | 11435 代理；运行副本启动时自动把仓根提到 `sys.path` 首位，复用仓里的 `api_base` / `dfy_paths`（proxy 目录不再需要旧 `api_base.py`） |
| `proxy/start-proxy.ps1` | `G:\dafeiyu_v2\proxy\start-proxy.ps1` | 11435 独立启停脚本 |
| `LauncherV2.cs` / `AudioDefault.cs` | `G:\dafeiyu_v2\tools\` | 统一启动器 `AI启动器v2.exe` 的 C# 源码与音频辅助 |
| `novalcard/index.html` | `G:\dafeiyu_v2\tools\novalcard\index.html` | 角色卡网页工具 |
| `start-v2.ps1` / `stop-v2.ps1` | `G:\dafeiyu_v2\` | v2 整体启停（端口 11435/11437/11439/1933/6800） |
| `ov-server/run_server.py` | `G:\dafeiyu_v2\ov-server\run_server.py` | OpenViking 启动 shim（venv 为第三方安装产物，不入库） |
| `ov-server/start-ov-server.ps1` | `G:\dafeiyu_v2\ov-server\start-ov-server.ps1` | OpenViking 启动脚本 |

## 不在仓库里的东西

- `ov-server/venv/`：独立第三方安装目录。
- `ov-server/ov.conf`：本机配置（含工作区、embedding/VLM 端点、本地占位 key），属于部署配置，留在部署目录；字段说明见 `ov-server/README.md`。
- `data/`、`cache/`、`logs/`、`backups/`、`quarantine/`：运行数据。

## 改哪边 / 怎么校验

1. **改源码/脚本**：先改仓库 `deploy/v2/` 或 `cloud_proxy.py`，再复制到部署位置（或直接改完立即回抄仓库）。
2. **校验漂移**：在仓库根运行

   ```powershell
   G:\dafeiyu_v2\venv\Scripts\python.exe tools\check_v2_sync.py
   ```

   逐项比对仓库与部署副本的 SHA1；全部一致返回 0，有缺失/不一致列出差异并返回 1。
   同时会校验内核 fork 插件（`dfy-sdk-steer` 等 5 个）在 `dshhome/profiles/dfysdk/` 下的同步副本。
3. **启动器重新编译**：以 `LauncherV2.cs` + `AudioDefault.cs` 用 `csc`（C# 5 语法，.NET Framework 自带编译器）编出 `G:\dafeiyu_v2\AI启动器v2.exe`，旧 exe 先改名留存。