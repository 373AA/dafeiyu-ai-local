# 外部能力与 Key 配置（v2）

> 口径：先在本机按真实代码路径实测，只记录布尔/长度/前缀，不落明文密钥。
> 最近核查：2026-12-21。

## 一览

| 能力 | 是否需要外部账号/Key | 配置落点 | 当前状态 |
|---|---|---|---|
| 云端聊天 | DeepSeek Key | `data/cloud_config.json` → `api_key` + `base_url` | ✅ 已配（base=`api.deepseek.com`，35 位） |
| 本地模型/视觉/嵌入 | 本地 Basalt，无外部 Key | `data/api_config.json`（`127.0.0.1:8090/v1`，`qwen4-quality` / `text-embedding-v4`） | ✅ 已配（sk-bas 占位 Key） |
| AI 出图（通义万相） | **百炼/DashScope Key（与聊天 Key 分开）** | `data/cloud_config.json` → `dashscope_api_key`；或环境变量 `DASHSCOPE_API_KEY` | ❌ 待你提供百炼 Key |
| B站鱼塘 `bili_pond` / B站养鱼 `bili_whale` | B站登录态（扫码） | `DSH_HOME/bili-duty/`（v2 = `src/dafeiyu-ai-local/dsh_web/dshhome/bili-duty/`） | ⚠️ 工作区+venv 已就绪，待扫码 |
| 直播 `live_cast` | 无外部账号/Key | `data/settings.json` 的 `live_*`（有默认值） | ✅ 默认值可用（Edge TTS 实测出声） |
| TTS 音色 | 无外部 Key | `data/voice_profiles.json` + `G:\dafeiyu\models\gptsovits\<id>` | ✅ 模型目录在；SoVITS 9880 按需拉起 |
| QQ 对话 / 空间 | NapCat + QQ 登录（OneBot HTTP） | `data/settings.json` 的 `qq_*` | ⏸ 按约定最后接入，本轮不算缺口 |
| 联网搜索 | 视线路而定（DSH 免费模型/云端） | DSH profile / `cloud_config.json` | 已有链路，E2E 阶段实测 |
| 酒馆资源 | 无 | `data/tavern_resources.json` | ✅ 在 |

## 1. 出图 Key（唯一真实 Key 缺口）

`dfy_create.py` 用阿里云百炼「通义万相」，接口是 `https://dashscope.aliyuncs.com/api/v1`。

- 现在 `cloud_config.json` 的 `api_key` 是 DeepSeek 的 Key；实测拿它请求百炼返回
  `401 InvalidApiKey`，**两家 Key 不通用**。
- 已改为分离读取：`dashscope_api_key` → `create_api_key` → 环境变量 `DASHSCOPE_API_KEY`
  → 仅当 `base_url` 含 `dashscope.aliyuncs.com` 时才复用 `api_key`。
- 没配时 `create_status().hasKey=false`，出图请求会提前报
  「没配百炼出图 Key」，不再把别家 Key 发出去撞 401。

**补齐步骤（二选一）：**
1. 在 `G:\dafeiyu_v2\data\cloud_config.json` 顶层加：
   ```json
   "dashscope_api_key": "sk-你的百炼Key"
   ```
   重启 v2（或重启后生效），在界面出图测试一张即可。
2. 或设置系统环境变量 `DASHSCOPE_API_KEY`，再重启 v2。

Key 在阿里云百炼控制台创建；出图按量计费，注意账号余额/免费额度。

## 2. B站登录态（鱼塘 + 养鱼共用）

来源：`dsh-bili-pond@1.3.14`（npm）里的 vendored `bilibili-mcp`。

已铺到 `src/dafeiyu-ai-local/dsh_web/dshhome/bili-duty/`：

- `mcp_server.py`（45 个 `bili_*` 工具）、`asr.py`、`duty.md`、`requirements.txt`
- `.venv/`（Python 3.11.5）已装：`bilibili-api-python 17.4.2`、`mcp 1.30.0`、
  `qrcode 8.3.1`、`aiohttp` 等
- 桥接自检：`__ping__ → pong`，`__tools__` 列出 45 个工具，
  `bili_check_credential → {"logged_in": false}`（符合预期）

**补齐步骤：**
1. 保持 v2 已启动，打开「B站鱼塘」页面点扫码，或调用 `bili_login_qr`。
2. 用 B站 App 扫码，再调用 `bili_login_check` 轮询到成功。
3. 凭证写入 `bili-duty/bili_credential.json`，之后 `bili_whale` 自动共用。

未登录时两个插件不会崩，只会提示未登录/不出数据。`bili_whale` 默认全部关闭。

## 3. 不需要外部账号/Key 的能力

- **直播 `live_cast`**：配置键 `live_voice`（默认 `zh-CN-XiaoxiaoNeural`）、
  `live_model`（`qwen2.5vl:7b`）、`live_port`（8899）等都在 `settings.json` 里按需覆盖，
  不读独立 `live_config.json`。Edge TTS 实测生成 13,248 字节 mp3 成功。
- **TTS**：`voice_profiles.json` 的 `active=raiden`，`G:\dafeiyu\models\gptsovits\raiden`
  存在（`gpt.ckpt`/`sovits.pth`/`ref.wav`）；GPT-SoVITS `api_v2` 由主程序按需拉起
  （当前 9880 未常驻），无外部 Key。Edge TTS 作为无 GPU/未起 SoVITS 时的兜底。
- **QQ**：按决定放最后；配置在 `settings.json` 的 `qq_*`，运行时依赖 NapCat/OneBot，
  当前未安装，`e2e_preflight.py` 只标 `deferred`，不计入缺口。

## 4. 自检与回归

```powershell
cd G:\dafeiyu_v2\src\dafeiyu-ai-local
G:\dafeiyu_v2\venv\Scripts\python.exe tools\e2e_preflight.py --json G:\dafeiyu_v2\logs\e2e-preflight.json
```

报告 `info.external_caps` 会给出每项布尔值，`info.external_gaps` 只列真实待补项；
当前应只剩：出图百炼 Key、B站扫码登录（QQ 为 `deferred`）。