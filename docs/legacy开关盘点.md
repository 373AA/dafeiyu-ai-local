# legacy 开关盘点（D 包前置）

> 由 `python dfy_legacy_audit.py` 生成数据（`docs/legacy_switches.json`），本文件是给人看的版本。只读盘点，没有改任何业务代码。

## 一、先说清楚现在到底在跑哪套界面

这一步会决定后面所有判断，实测结果和方案里的假设不完全一样：

| 事实 | 证据 |
| --- | --- |
| 启动脚本默认把 `DFY_UI` 设成 `next` | `启动大肥鱼.ps1` L22：`if (-not $env:DFY_UI) { $env:DFY_UI = 'next' }` |
| 不设时才回落到仓库根的 `大肥鱼AI.html`（374 KB 老单文件） | 主文件 L64-71 |
| `web/dist/index.html` **同时**加载 Vite 包和 `legacy-app.js` | dist/index.html 里两个 `<script>`，注释写着「旧版整份内联脚本已移除：唯一实现是 legacy-app.js」 |

所以 `legacy-app.js` **不是死代码**，它在新界面里也是活的：新包负责模块逻辑，`legacy-app.js` 负责 DOM 拼装，里面 183 处 `legacyOn()` 门控决定「这一块调 TS 模块还是走自己的老实现」。开关默认关闭 = 走 TS 模块；老实现是回退分支。

体量：`legacy-app.js` 6,669 行 / 363 KB（dist 里那份是同一份拷贝），`web/src` 57 个 TS 模块，`dist` 50 个文件 14.1 MB。

## 二、38 个开关的分布

| 档 | 数量 | 含义 |
| --- | --- | --- |
| 死开关 | 0 | 老前端一次都没问过它（现在没有） |
| 在用·有对拍 | 20 | 老前端会问；有探针把开关切到两面比对过输出，删回退分支有据可依 |
| 在用·无对拍 | 18 | 老前端会问，但没有探针覆盖；删之前得先补一个「切两面比结果」的对照 |
| 仅老前端有 | 17 个命名空间 | TS 侧根本没有对应模块，这部分是 D 包真正的工作量 |

## 三、逐项清单

「老前端引用」= 该模块的 `window.__dfyXxx` 在 `legacy-app.js` 里出现的次数（含门控与属性访问），次数多说明这块耦合深；「对拍」= 探针里切换该开关的次数。

| 模块 | 开关（window / localStorage） | 老前端引用 | 对拍 | 判定 | 建议 |
| --- | --- | --- | --- | --- | --- |
| `hub.ts` | `__DFY_LEGACY_HUB / dfy_hub_legacy` | 83 | 26 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `cloud.ts` | `__DFY_LEGACY_CLOUD / dfy_cloud_legacy` | 37 | 5 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `model.ts` | `__DFY_LEGACY_MODEL / dfy_model_legacy` | 37 | 1 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `hubQQ.ts` | `__DFY_LEGACY_HUBQQ / dfy_hubqq_legacy` | 22 | 5 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `settings.ts` | `__DFY_LEGACY_SETTINGS / dfy_settings_legacy` | 22 | 5 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `hubqqact.ts` | `__DFY_LEGACY_HUBQQACT / dfy_hubqqact_legacy` | 16 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `hubPages.ts` | `__DFY_LEGACY_HUBPAGES / dfy_hubpages_legacy` | 15 | 3 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `hubBili.ts` | `__DFY_LEGACY_HUBBILI / dfy_hubbili_legacy` | 12 | 5 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `voice.ts` | `__DFY_LEGACY_VOICE / dfy_voice_legacy` | 12 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `send.ts` | `__DFY_LEGACY_SEND / dfy_send_legacy` | 11 | 4 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `ctxpanel.ts` | `__DFY_LEGACY_CTXPANEL / dfy_ctxpanel_legacy` | 10 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `dfchat.ts` | `__DFY_LEGACY_DFCHAT / dfy_dfchat_legacy` | 9 | 2 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `plugins.ts` | `__DFY_LEGACY_PLUGINS / dfy_plugins_legacy` | 8 | 7 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `zone.ts` | `__DFY_LEGACY_ZONE / dfy_zone_legacy` | 8 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `persona.ts` | `__DFY_LEGACY_PERSONA / dfy_persona_legacy` | 7 | 4 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `engine.ts` | `__DFY_LEGACY_ENGINE / dfy_engine_legacy` | 6 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `forge.ts` | `__DFY_LEGACY_FORGE / dfy_forge_legacy` | 6 | 2 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `hubbiliact.ts` | `__DFY_LEGACY_HUBBILIACT / dfy_hubbiliact_legacy` | 6 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `hubsoul.ts` | `__DFY_LEGACY_HUBSOUL / dfy_hubsoul_legacy` | 6 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `hubwhale.ts` | `__DFY_LEGACY_HUBWHALE / dfy_hubwhale_legacy` | 6 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `qqpanel.ts` | `__DFY_LEGACY_QQPANEL / dfy_qqpanel_legacy` | 6 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `agentEvents.ts` | `__DFY_LEGACY_AGEV / dfy_agev_legacy` | 5 | 5 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `chat.ts` | `__DFY_LEGACY_CHAT / dfy_chat_legacy` | 5 | 6 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `dock.ts` | `__DFY_LEGACY_DOCK / dfy_dock_legacy` | 5 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `audit.ts` | `__DFY_LEGACY_AUDIT / dfy_audit_legacy` | 4 | 14 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `hubSwitch.ts` | `__DFY_LEGACY_HUBSWITCH / dfy_hubswitch_legacy` | 4 | 3 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `main.ts` | `__DFY_LEGACY_REQUEST` | 4 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `qqlaunch.ts` | `__DFY_LEGACY_QQLAUNCH / dfy_qqlaunch_legacy` | 4 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `deepthink.ts` | `__DFY_LEGACY_DEEPTHINK / dfy_deepthink_legacy` | 3 | 6 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `hubLive.ts` | `__DFY_LEGACY_HUBLIVE / dfy_hublive_legacy` | 3 | 3 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `sendtrace.ts` | `__DFY_LEGACY_SENDTRACE / dfy_sendtrace_legacy` | 3 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `update.ts` | `__DFY_LEGACY_UPDATE / dfy_update_legacy` | 3 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `chatlist.ts` | `__DFY_LEGACY_CHATLIST / dfy_chatlist_legacy` | 2 | 5 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |
| `agentloop.ts` | `__DFY_LEGACY_AGENTLOOP / dfy_agentloop_legacy` | 1 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `attachment.ts` | `__DFY_LEGACY_ATTACH / dfy_attach_legacy` | 1 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `finish.ts` | `__DFY_LEGACY_FINISH / dfy_finish_legacy` | 1 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `request.ts` | `__DFY_LEGACY_REQUEST / dfy_request_legacy` | 1 | 0 | 在用·无对拍（删前要补对照） | 先补对拍，再删 |
| `sendPlan.ts` | `__DFY_LEGACY_SENDPLAN / dfy_sendplan_legacy` | 1 | 1 | 在用·有对拍（探针切两面比过） | 删 fallback（先跑对拍探针留证） |

## 四、只有老前端才有的能力（不能删 legacy，只能迁）

这 17 个命名空间在 `legacy-app.js` 里被用到，但 `web/src` 里没有对应模块：

- `__dfyChatHost`
- `__dfyCtx`
- `__dfyCurrentModel`
- `__dfyDebugPrompt`
- `__dfyEngineEvent`
- `__dfyEvent`
- `__dfyHist`
- `__dfyHubState`
- `__dfyMarket`
- `__dfyPrompt`
- `__dfyRender`
- `__dfySendMode`
- `__dfySendSeq`
- `__dfyTemp`
- `__dfyToast`
- `__dfyToolBubble`
- `__dfyWork`

其中 `__dfyChatHost` / `__dfyPrompt` / `__dfyToolBubble` / `__dfyWork` / `__dfyMarket` / `__dfyRender` / `__dfyToast` 这几组是「渲染与提示」这条主线的老实现，要迁必须先有 TS 侧等价物，否则界面直接缺块。

## 五、给 D 包的施工顺序（建议）

1. **先删有对拍的 20 个回退分支**：探针已经能切两面比结果，删完跑一遍对拍，输出一致才算过。这批的收益是 legacy-app.js 直接瘦一圈，风险最低。
2. **18 个无对拍的，先补对照再删**：补对照的方式和 B 包一样——同一份输入，开关切两面，比对 `innerHTML`/返回值；补一个删一个，不批量。
3. **17 个仅老前端的能力，登记为待迁**：明确写清「迁到哪个 TS 模块、谁负责、截止哪个版本」，在此之前 `legacy-app.js` 不能整份删。
4. **最后才动 `dist` 结构**：等上面三档清完，`dist/index.html` 才能真正去掉 `legacy-app.js` 那条 `<script>`。

## 六、怎么复跑

```powershell
$py = 'G:\dafeiyu_v2\venv\Scripts\python.exe'
& $py dfy_legacy_audit.py            # 重新生成 json + 打印表格
& $py dfy_legacy_audit.py --check    # 开关数量比基线多就报错（防止悄悄加开关）
```
