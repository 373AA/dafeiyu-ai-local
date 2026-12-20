# 大肥鱼能力盘点（静态扫描初稿）

> 生成时间：2026-12-15 00:24:21 ｜ 源码根：`E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local`
> token 为估算值（中文 1 字≈1 token，ASCII 4 字符≈1 token），仅用于横向比较。

## 汇总

| 项 | 数量 |
|---|---|
| 内置工具 | 10 个，合计约 1132 token |
| Python 插件 | 11 个，对外暴露 77 个 api |
| SKILL.md 全盘 | 50 个 |
| ├ office 文档能力 | 7 个，全文约 5505 token |
| ├ DSH 框架自带 | 6 个，全文约 8829 token |
| ├ 自建技能（主对话网关） | 15 个，全文约 25351 token |
| ├ 工作任务内核（profile） | 22 个，全文约 57424 token |
| └ 第三方样例（不计） | 0 个 |

> 其中跟着 playwright 依赖混进来的：6 个（与本机干活无关，见第五节 noise 标记）。

## 一、内置工具（每轮随请求发送）

| name | label | level | timeout | 估算 token |
|---|---|---|---|---|
| `dsh_task` | 派给工作区 | exec | 140 | 210 |
| `memory_search` | 查记忆 | read | 10 | 193 |
| `skill` | 技能目录 | read | 15 | 149 |
| `skill_run` | 执行技能 | exec | 600 | 113 |
| `run_python` | 跑代码 | exec | 40 | 112 |
| `read_file` | 读文件 | read | 20 | 88 |
| `list_dir` | 列目录 | read | 20 | 86 |
| `web_search` | 联网搜索 | read | 30 | 73 |
| `open_path` | 打开 | write | 15 | 68 |
| `take_screenshot` | 截屏 | read | 25 | 40 |

合计：**1132 token**（占 32k 上下文的 3.5%）

## 二、Python 插件（不进 prompt，走接口）

| PLUGIN_ID | 名称 | 版本 | 依赖 | 隔离 | apis | 文件 |
|---|---|---|---|---|---|---|
| `bili_pond` | B站鱼塘 | 1.0.0 | - | thread | bili_status, bili_run, bili_round_status, bili_round, bili_report, bili_diary, bili_wall, bili_memory, bili_say, bili_seen, bili_config, bili_login_qr, bili_login_check, bili_tools, bili_bridge_restart | `plugins\bili_pond.py` |
| `bili_whale` | B站养鱼 | 1.0.0 | - | thread | whale_status, whale_config, whale_poll, whale_start, whale_stop, whale_dm, whale_send_dm, whale_scan, whale_reply, whale_unblock | `plugins\bili_whale.py` |
| `deep_think` | 深度思考 | 1.0.0 | - | thread | deep_think_state, deep_think_set, deep_think_context | `plugins\deep_think.py` |
| `feiyu_mood` | 鱼的心情 | 1.0.0 | - | thread | mood_get, mood_judge, mood_context, mood_timeline, mood_set_enabled, mood_reset | `plugins\feiyu_mood.py` |
| `live_cast` | 大肥鱼直播 | 0.1.0 | - | thread | live_start, live_stop, live_state, live_config, live_open_screen, live_say, live_voices, live_selftest | `plugins\live_cast.py` |
| `nekowhale_stickers` | 大肥鱼表情包 | 1.0.0 | - | thread | sticker_search, sticker_local, sticker_hint, sticker_sync, sticker_stats, sticker_emotions, sticker_pick, sticker_resolve, sticker_browse | `plugins\nekowhale_stickers.py` |
| `qq_chat` | QQ 对话 | 1.0.0 | - | thread | - | `plugins\qq_chat.py` |
| `qq_zone` | QQ 空间 | 1.0.0 | - | thread | qq_zone_status, qq_zone_cfg, qq_zone_set_cfg, qq_zone_preview, qq_zone_publish, qq_zone_ai_publish, qq_zone_delete, qq_zone_stickers | `plugins\qq_zone.py` |
| `skill_gateway` | 技能网关 | 0.1.0 | - | thread | skill_list, skill_open, skill_run, cards_text | `plugins\skill_gateway.py` |
| `soul_md` | 灵魂记忆 | 1.0.0 | - | thread | soul_get, soul_update, memory_append, memory_recall, soul_context, memory_list, memory_show, memory_forget, memory_sync | `plugins\soul_md.py` |
| `speak_up` | 主动搭话 | 1.0.0 | - | thread | speak_up_get, speak_up_roll, speak_up_config, speak_up_note_spoke, speak_up_reset | `plugins\speak_up.py` |

## 三、SKILL.md 清单

### 3.1 自建技能目录（主对话网关读这里）：15 个

| 目录名 | 来自包 | 行数 | 全文约 token | 描述 | 路径 |
|---|---|---|---|---|---|
| `archify` | - | 161 | 6388 | Create validated architecture, workflow, sequence, data-flow | `G:\dafeiyu_v2\skills\archify\SKILL.md` |
| `dsh-market` | - | 62 | 1108 | 大肥鱼插件市场（dfy_market）：搜插件、装插件、启用/停用、卸载、把 DSH 页面装的插件同步回工作任务内核。 | `G:\dafeiyu_v2\skills\dsh-market\SKILL.md` |
| `install-dsh-image-gen` | - | 23 | 475 | Install, configure, verify, or remove the dsh-image-gen Bund | `G:\dafeiyu_v2\skills\install-dsh-image-gen\SKILL.md` |
| `office` | - | 17 | 254 | Create, edit, inspect, or convert Office documents, spreadsh | `G:\dafeiyu_v2\skills\office\SKILL.md` |
| `office-docx` | - | 42 | 952 | Create, read, edit, and validate Word documents (.docx). | `G:\dafeiyu_v2\skills\office-docx\SKILL.md` |
| `office-export-pdf` | - | 20 | 453 | Convert an Office document to a requested PDF with LibreOffi | `G:\dafeiyu_v2\skills\office-export-pdf\SKILL.md` |
| `office-pptx` | - | 66 | 1123 | Create, read, edit, and validate PowerPoint presentations (. | `G:\dafeiyu_v2\skills\office-pptx\SKILL.md` |
| `office-recalculate` | - | 20 | 451 | Refresh spreadsheet formula caches and verify calculated val | `G:\dafeiyu_v2\skills\office-recalculate\SKILL.md` |
| `office-render` | - | 33 | 1234 | Render requested document images or inspect visual layout wi | `G:\dafeiyu_v2\skills\office-render\SKILL.md` |
| `office-xlsx` | - | 54 | 1165 | Read, create, edit, and validate Excel workbooks, data, and  | `G:\dafeiyu_v2\skills\office-xlsx\SKILL.md` |
| `openviking-memory` | - | 160 | 2162 | > | `G:\dafeiyu_v2\skills\openviking-memory\SKILL.md` |
| `openviking-rule-search` | - | 40 | 515 | Retrieve applicable OpenViking Rules and check compliance. U | `G:\dafeiyu_v2\skills\openviking-rule-search\SKILL.md` |
| `openviking-skills` | - | 201 | 2582 | > | `G:\dafeiyu_v2\skills\openviking-skills\SKILL.md` |
| `ov-experience-memory` | - | 138 | 1743 | Retrieve and apply OpenViking Experience memories through th | `G:\dafeiyu_v2\skills\ov-experience-memory\SKILL.md` |
| `ov-memory-doctor` | - | 143 | 4746 | > | `G:\dafeiyu_v2\skills\ov-memory-doctor\SKILL.md` |

### 3.2 工作任务内核能看见的（profile 内）：22 个

| 目录名 | 来自包 | 行数 | 全文约 token | 描述 | 路径 |
|---|---|---|---|---|---|
| `archify` | @tt-a1i/archify-dsh | 161 | 6388 | Create validated architecture, workflow, sequence, data-flow | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfyheadless\node_modules\@tt-a1i\archify-dsh\skills\archify\SKILL.md` |
| `archify` | @tt-a1i/archify-dsh | 161 | 6388 | Create validated architecture, workflow, sequence, data-flow | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfysdk\node_modules\@tt-a1i\archify-dsh\skills\archify\SKILL.md` |
| `dsh-ppt` | dsh-ppt | 82 | 2352 | Turn one sentence or a Markdown document into a complete, pr | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfyheadless\node_modules\dsh-ppt\skills\dsh-ppt\SKILL.md` |
| `dsh-ppt` | dsh-ppt | 82 | 2352 | Turn one sentence or a Markdown document into a complete, pr | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfysdk\node_modules\dsh-ppt\skills\dsh-ppt\SKILL.md` |
| `install-dsh-image-gen` | dsh-image-gen | 23 | 475 | Install, configure, verify, or remove the dsh-image-gen Bund | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfyheadless\node_modules\dsh-image-gen\skills\install-dsh-image-gen\SKILL.md` |
| `install-dsh-image-gen` | dsh-image-gen | 23 | 475 | Install, configure, verify, or remove the dsh-image-gen Bund | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfysdk\node_modules\dsh-image-gen\skills\install-dsh-image-gen\SKILL.md` |
| `openviking-memory` | @openviking/dsh-memory-plugin | 160 | 2162 | > | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfyheadless\node_modules\@openviking\dsh-memory-plugin\skills\openviking-memory\SKILL.md` |
| `openviking-memory` | @openviking/dsh-memory-plugin | 160 | 2162 | > | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfysdk\node_modules\@openviking\dsh-memory-plugin\skills\openviking-memory\SKILL.md` |
| `openviking-rule-search` | @openviking/dsh-memory-plugin | 40 | 515 | Retrieve applicable OpenViking Rules and check compliance. U | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfyheadless\node_modules\@openviking\dsh-memory-plugin\skills\openviking-rule-search\SKILL.md` |
| `openviking-rule-search` | @openviking/dsh-memory-plugin | 40 | 515 | Retrieve applicable OpenViking Rules and check compliance. U | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfysdk\node_modules\@openviking\dsh-memory-plugin\skills\openviking-rule-search\SKILL.md` |
| `openviking-skills` | @openviking/dsh-memory-plugin | 201 | 2582 | > | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfyheadless\node_modules\@openviking\dsh-memory-plugin\skills\openviking-skills\SKILL.md` |
| `openviking-skills` | @openviking/dsh-memory-plugin | 201 | 2582 | > | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfysdk\node_modules\@openviking\dsh-memory-plugin\skills\openviking-skills\SKILL.md` |
| `ov-experience-memory` | @openviking/dsh-memory-plugin | 138 | 1743 | Retrieve and apply OpenViking Experience memories through th | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfyheadless\node_modules\@openviking\dsh-memory-plugin\skills\ov-experience-memory\SKILL.md` |
| `ov-experience-memory` | @openviking/dsh-memory-plugin | 138 | 1743 | Retrieve and apply OpenViking Experience memories through th | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfysdk\node_modules\@openviking\dsh-memory-plugin\skills\ov-experience-memory\SKILL.md` |
| `ov-memory-doctor` | @openviking/dsh-memory-plugin | 143 | 4746 | > | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfyheadless\node_modules\@openviking\dsh-memory-plugin\skills\ov-memory-doctor\SKILL.md` |
| `ov-memory-doctor` | @openviking/dsh-memory-plugin | 143 | 4746 | > | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfysdk\node_modules\@openviking\dsh-memory-plugin\skills\ov-memory-doctor\SKILL.md` |
| `playwright-cli` ⚠noise | playwright-core | 494 | 3926 | Automate browser interactions, test web pages and work with  | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfyheadless\node_modules\playwright-core\lib\tools\skills\playwright-cli\SKILL.md` |
| `playwright-cli` ⚠noise | playwright-core | 494 | 3926 | Automate browser interactions, test web pages and work with  | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfysdk\node_modules\playwright-core\lib\tools\skills\playwright-cli\SKILL.md` |
| `playwright-component-testing` ⚠noise | playwright-core | 137 | 2607 | Set up component testing with Playwright using a story galle | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfyheadless\node_modules\playwright-core\lib\tools\skills\playwright-component-testing\SKILL.md` |
| `playwright-component-testing` ⚠noise | playwright-core | 137 | 2607 | Set up component testing with Playwright using a story galle | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfysdk\node_modules\playwright-core\lib\tools\skills\playwright-component-testing\SKILL.md` |
| `playwright-trace` ⚠noise | playwright-core | 175 | 1216 | Inspect Playwright trace files from the command line — list  | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfyheadless\node_modules\playwright-core\lib\tools\skills\playwright-trace\SKILL.md` |
| `playwright-trace` ⚠noise | playwright-core | 175 | 1216 | Inspect Playwright trace files from the command line — list  | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\dshhome\profiles\dfysdk\node_modules\playwright-core\lib\tools\skills\playwright-trace\SKILL.md` |

### 3.3 office 文档能力（内核包原始副本）：7 个

| 目录名 | 来自包 | 行数 | 全文约 token | 描述 | 路径 |
|---|---|---|---|---|---|
| `office` | @deepseek-ai/dsh-skill-office | 16 | 239 | Create, edit, inspect, or convert Office documents, spreadsh | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\node_modules\@deepseek-ai\dsh-skill-office\assets\office\SKILL.md` |
| `office-docx` | @deepseek-ai/dsh-skill-office | 41 | 931 | Create, read, edit, and validate Word documents (.docx). | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\node_modules\@deepseek-ai\dsh-skill-office\assets\office-docx\SKILL.md` |
| `office-export-pdf` | @deepseek-ai/dsh-skill-office | 19 | 440 | Convert an Office document to a requested PDF with LibreOffi | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\node_modules\@deepseek-ai\dsh-skill-office\assets\office-export-pdf\SKILL.md` |
| `office-pptx` | @deepseek-ai/dsh-skill-office | 65 | 1104 | Create, read, edit, and validate PowerPoint presentations (. | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\node_modules\@deepseek-ai\dsh-skill-office\assets\office-pptx\SKILL.md` |
| `office-recalculate` | @deepseek-ai/dsh-skill-office | 19 | 431 | Refresh spreadsheet formula caches and verify calculated val | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\node_modules\@deepseek-ai\dsh-skill-office\assets\office-recalculate\SKILL.md` |
| `office-render` | @deepseek-ai/dsh-skill-office | 32 | 1215 | Render requested document images or inspect visual layout wi | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\node_modules\@deepseek-ai\dsh-skill-office\assets\office-render\SKILL.md` |
| `office-xlsx` | @deepseek-ai/dsh-skill-office | 53 | 1145 | Read, create, edit, and validate Excel workbooks, data, and  | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\node_modules\@deepseek-ai\dsh-skill-office\assets\office-xlsx\SKILL.md` |

### 3.4 DSH 框架自带（开发/诊断用，非业务能力）：6 个

| 目录名 | 来自包 | 行数 | 全文约 token | 描述 | 路径 |
|---|---|---|---|---|---|
| `agent-experience` | @deepseek-ai/dsh-agent-preset | 20 | 524 | Use when writing or changing a model-facing tool definition  | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\node_modules\@deepseek-ai\dsh-agent-preset\skills\agent-experience\SKILL.md` |
| `cordis-composition-reference` | @deepseek-ai/dsh-agent-preset | 30 | 702 | Use when writing or reading a Cordis bundle patch or agent p | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\node_modules\@deepseek-ai\dsh-agent-preset\skills\cordis-composition-reference\SKILL.md` |
| `cordis-plugin-development` | @deepseek-ai/dsh-agent-preset | 51 | 2037 | Use when designing, reviewing, adding, enabling, disabling,  | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\node_modules\@deepseek-ai\dsh-agent-preset\skills\cordis-plugin-development\SKILL.md` |
| `diagnose-windows-sandbox-acl` | @deepseek-ai/dsh-sandbox-windows-acl | 64 | 1779 | Use on Windows for unexpected DSH sandbox access denials: wo | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\node_modules\@deepseek-ai\dsh-sandbox-windows-acl\assets\diagnose-windows-sandbox-acl\SKILL.md` |
| `dsh-ppt` | dsh-ppt | 82 | 2352 | Turn one sentence or a Markdown document into a complete, pr | `G:\dafeiyu_v2\cache\plugin-stage2\node_modules\dsh-ppt\skills\dsh-ppt\SKILL.md` |
| `editing-cordis-compositions` | @deepseek-ai/dsh-agent-preset | 85 | 1435 | Use when creating, changing, or validating an agent preset o | `E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\dsh_web\node_modules\@deepseek-ai\dsh-agent-preset\skills\editing-cordis-compositions\SKILL.md` |

### 3.5 第三方样例（不纳入清单）：0 个

（无）

## 四、扫描备注

- 技能根不存在，跳过：E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local\cache\plugin-stage2\node_modules
