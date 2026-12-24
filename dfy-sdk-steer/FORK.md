# dfy-sdk-steer —— 手改 fork 说明（FORK）

## 来源

- 上游：`@deepseek-ai/dsh-sdk-jsonrpc-server@0.3.0-rc.5`
  （官方仓库 `deepseek-ai/deepseek-harness`，`packages/sdk/server`）
- `package.json` 的 `version` 保持 `0.3.0-rc.5`，是因为内核插件解析按该版本对齐；`dfyFork` 字段标记这是修改版。
- 目录里只有 `lib/index.js`、`lib/types/`、`locale/*.json`、`LICENSE` 与 `package.json`，**没有 `src/`，也没有构建链**：
  这份 `lib/index.js` 是上游编译产物直接手改的（2026-12-17 加入 steer/interrupt，见下）。

## 改了什么

上游 `sdk-jsonrpc-server` 只把 `session/prompt` 接到 followup，未暴露 `session/steer` 与 `session/interrupt`，
导致工作模式无法向运行中的一轮追加指令或中止当前轮。本 fork 在 `lib/index.js` 中新增两个 JSON-RPC 方法：

1. `session/steer`（约 line 935）：把用户文本投入该会话的 next-step 槽，当前工具调用结束后立即注入；
2. `session/interrupt`（约 line 939）：中止当前轮但保留已排队消息。

另有一处配置字段 `maxTokensAsSuccess`（`cordis.patch.yml` 的插件 config 传入），把 `max-tokens` 结束视为可续跑。

排查方法（在上游同版本 `lib/index.js` 上对比）：

```powershell
# 上游包在 pnpm store 或 dsh_web/node_modules 里，解出后与本地 fork 做 diff
git diff --no-index <upstream>\lib\index.js dfy-sdk-steer\lib\index.js
```

## 升级注意

1. 内核升级到 >0.3.0-rc.5 时，先取上游新版 `lib/index.js`；
2. 用上面的 diff 找到 steer/interrupt 两段改动及 `maxTokensAsSuccess` 分支，平移到新版；
3. `package.json` 的 `version` 改成新版号、`peerDependencies`/`dependencies` 跟随上游；
4. 跑 `cache`→`tests\integration` 或实机工作模式验证 steer/interrupt 仍生效；
5. `dfy_dshsdk._sync_fork()` 会把本目录 `package.json` 与 `lib/index.js` 复制到
   `dshhome/profiles/dfysdk/dfy-sdk-steer/`，改完记得重启 v2 或重建 profile。
## 升级记录

- 2026-12-25 内核升 0.3.0-rc.3 → 0.3.0-rc.5：上游 `packages/sdk/server` 源码零改动（仅 package.json 版本号），
  `lib/index.js` 与 rc.5 官方包 diff 仍只有 steer/interrupt 两段（45 插入 / 1 删除）；本目录只改版本元数据。