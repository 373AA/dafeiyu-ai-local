# 外部能力与 Key 配置（v2）

> 口径：先在本机按真实代码路径实测，只记录布尔/长度/前缀，不落明文密钥。
> 最近核查：2026-12-21。

## 一览

| 能力 | 是否需要外部账号/Key | 配置落点 | 当前状态 |
|---|---|---|---|
| 云端聊天 | DeepSeek Key | `data/cloud_config.json` → `api_key` + `base_url` | ✅ 已配（base=`api.deepseek.com`，35 位） |
| 本地模型/视觉/嵌入 | 本地 Basalt，无外部 Key | `data/api_config.json`（`127.0.0.1:8090/v1`，`qwen4-quality` / `text-embedding-v4`） | ✅ 已配（sk-bas 占位 Key） |
| AI 出图（通义万相） | 百炼/DashScope Key（与聊天 Key 分开） | `data/cloud_config.json` → `dashscope_api_key`；或环境变量 `DASHSCOPE_API_KEY` | ⏸ 百炼 Key 已停用，出图暂不可用（不阻塞 E2E） |
| B站鱼塘 `bili_pond` / B站养鱼 `bili_whale` | B站登录态（扫码） | `DSH_HOME/bili-duty/`（v2 = `src/dafeiyu-ai-local/dsh_web/dshhome/bili-duty/`） | ⚠️ 工作区+venv 已就绪；登录解析已修，待重新扫码 |
| 直播 `live_cast` | 无外部账号/Key | `data/settings.json` 的 `live_*`（有默认值） | ✅ 默认值可用（Edge TTS 实测出声） |
| TTS 音色 | 无外部 Key | `data/voice_profiles.json` + `G:\dafeiyu\models\gptsovits\<id>` | ✅ 模型目录在；SoVITS 9880 按需拉起 |
| QQ 对话 / 空间 | NapCat + QQ 登录（OneBot HTTP） | `data/settings.json` 的 `qq_*` | ⏸ 按约定最后接入，本轮不算缺口 |
| 联网搜索 | 视线路而定（DSH 免费模型/云端） | DSH profile / `cloud_config.json` | 已有链路，E2E 阶段实测 |
| 酒馆资源 | 无 | `data/tavern_resources.json` | ✅ 在 |

## 1. 出图（百炼 Key 已停用）

`dfy_create.py` 用阿里云百炼「通义万相」，接口是 `https://dashscope.aliyuncs.com/api/v1`。

- 用户已明确停用阿里云百炼 Key，出图按 **disabled** 处理，不作为 E2E 阻塞项；
  `e2e_preflight.py` 把它记进 `info.external_disabled`，不再报缺口。
- 仍需保留 Key 分离读取：`dashscope_api_key` → `create_api_key` → 环境变量
  `DASHSCOPE_API_KEY` → 仅当 `base_url` 含 `dashscope.aliyuncs.com` 时才复用
  `api_key`（当前聊天 Key 是 DeepSeek 的，实测拿它请求百炼会 `401 InvalidApiKey`）。
- 没配时 `create_status().hasKey=false`，出图请求会提前报「没配百炼出图 Key」，
  属于预期的降级提示，不会把别家 Key 发出去。

**将来若要恢复出图**：在 `G:\dafeiyu_v2\data\cloud_config.json` 顶层加
`"dashscope_api_key": "sk-..."`（或设环境变量 `DASHSCOPE_API_KEY`）并重启 v2 即可，
无需改代码。本机另有一套 Forge Neo（`D:\002\sd-webui-forge-neo-v3.6.8`）可作本地
出图后端备选，但当前未接入 `dfy_create`（启动慢、占显存，需单独适配）。

## 2. B站登录态（鱼塘 + 养鱼共用）

来源：`dsh-bili-pond@1.3.14`（npm）里的 vendored `bilibili-mcp`。

已铺到 `src/dafeiyu-ai-local/dsh_web/dshhome/bili-duty/`：

- `mcp_server.py`（45 个 `bili_*` 工具）、`asr.py`、`duty.md`、`requirements.txt`
- `.venv/`（Python 3.11.5）已装：`bilibili-api-python 17.4.2`、`mcp 1.30.0`、
  `qrcode 8.3.1`、`aiohttp` 等
- 桥接自检：`__ping__ → pong`，`__tools__` 列出 45 个工具，
  `bili_check_credential → {"logged_in": false}`

**登录保存 bug（2026-12-21 修复）**：`bilibili-api-python 17.4.2` 的
`QrCodeLogin.check_state()` 从返回 URL 字符串里切 Cookie 在本机解析为空，
扫码确认后写出的是 66 字节全空 `bili_credential.json`，随后被误判「已登录」。
已在 `mcp_server.py` 中：
- `load_credential()` 把全空凭证当作未登录；
- `bili_login_check` 改为直接轮询 B站 web 登录接口，用 `parse_qsl` + `cookie_info`
  多路解析 Cookie；取不到有效 Cookie 时报 `status=error`，不再写空文件；
- 旧空凭证已备份到 `backups\20261221-bili-login-fix\bili_credential.empty.json`。

**补齐步骤（需重新扫一次）：**
1. 重启 v2 后打开「B站鱼塘」页面重新点扫码（或调用 `bili_login_qr`）。
2. 用 B站 App 扫码确认，页面自动轮询 `bili_login_check` 到 `done`。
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

报告 `info.external_caps` 会给出每项布尔值，`info.external_gaps` 只列真实待补项，
`info.external_disabled` 列出已明确停用的能力（当前：出图）。当前应只剩：
B站扫码登录（QQ 为 `deferred`，出图记 `disabled_no_key`）。