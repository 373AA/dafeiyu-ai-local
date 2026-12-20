# 大肥鱼 Skill 梳理 · 现状（T1 执行产物）

生成 2026-12-14 · 数据来自 `skill-inventory.json`（`tools\build_skill_inventory.py` 只读扫描，含两个内核 profile）

## 一、全盘数字

| 项 | 数量 | token（估算） |
|---|---|---|
| 内置工具（主对话，每轮随请求发） | 10 | 1,132 |
| Python 插件 / 对外 api | 11 / 77 | 不进 prompt |
| SKILL.md 全盘（含重复） | 42 | — |
| ├ 自建技能（`G:\dafeiyu_v2\skills`，主对话读） | 7 | 5,632 全文 · 目录卡约 122 |
| ├ 工作任务内核（两个 profile 各 11，去重 11） | 22 条 / 11 个 | 57,424（去重 28,712）· 目录卡 1,015 |
| ├ office 原始副本（内核包内） | 7 | 5,505 |
| └ DSH 框架自带（cordis 开发诊断用） | 6 | 8,829 |

## 二、十二条技能（内核侧，去重后）

| 技能 | 来自包 | 全文 tok | 目录卡 tok | 备注 |
|---|---|---|---|---|
| `archify` | `@tt-a1i/archify-dsh` | 6,388 | 278 | 画架构/流程/时序图，工作模式真会用 |
| `dsh-ppt` | `dsh-ppt` | 2,352 | 216 | 一句话到成稿 PPT |
| `install-dsh-image-gen` | `dsh-image-gen` | 475 | 95 | 只是"怎么装出图包"的说明书 |
| `openviking-memory` | `@openviking/dsh-memory-plugin` | 2,162 | 20 | 记忆检索；desc 是 YAML 折叠块，见下 |
| `openviking-rule-search` | 同上 | 515 | 54 | 规则检索 |
| `openviking-skills` | 同上 | 2,582 | 20 | 技能索引自身；desc 折叠块 |
| `ov-experience-memory` | 同上 | 1,743 | 121 | 经验记忆 |
| `ov-memory-doctor` | 同上 | 4,746 | 20 | 记忆排障；desc 折叠块 |
| `playwright-cli` | `playwright-core` | 3,926 | 39 | ⚠ 噪声 |
| `playwright-component-testing` | `playwright-core` | 2,607 | 100 | ⚠ 噪声 |
| `playwright-trace` | `playwright-core` | 1,216 | 52 | ⚠ 噪声 |

内核的目录卡 1,015 tok，其中 **191 tok 是 playwright 三条噪声**（占 19%），全文口径下噪声是 7,749 tok。

另有一处值得注意：`openviking-memory` / `openviking-skills` / `ov-memory-doctor` 三个的 `description` 用的是 YAML 折叠块（`description: >` 换行写），扫描器只读到 20 tok 的空描述。如果内核也这么解析，模型在目录卡里看到的这三条等于"没说明"，选不中它们。

## 三、office 的两份副本：现在一致，机制上会漂

同一个包 `@deepseek-ai/dsh-skill-office` 的 7 个技能，在 `G:\dafeiyu_v2\skills` 有一份复制。逐条对比：

| 技能 | 内核包 head / full | 自建副本 head / full | 差异 |
|---|---|---|---|
| `office` | 52 / 239 | 52 / 254 | +15（补了 `when_to_use`） |
| `office-docx` | 34 / 931 | 34 / 952 | +21 |
| `office-pptx` | 36 / 1,104 | 36 / 1,123 | +19 |
| `office-xlsx` | 39 / 1,145 | 39 / 1,165 | +20 |
| `office-render` | 40 / 1,215 | 40 / 1,234 | +19 |
| `office-export-pdf` | 37 / 440 | 37 / 453 | +13 |
| `office-recalculate` | 41 / 431 | 41 / 451 | +20 |

**结论**：id 与描述完全同源，差异只是我加的那行 `when_to_use`。也就是说两份内容今天还一致，但没有任何机制保证明天一致 —— 内核包升级一次，`G:\dafeiyu_v2\skills` 就落后一版，而且没人会发现。

## 四、四个待确认点

1. **image-gen 到底挂没挂**：`dfysdk` 的 bundle 清单里没有 `dsh-image-gen`，`dfyheadless` 有；两个 profile 的 `node_modules` 里却都躺着它和它的 SKILL.md。注释与实际不一致，需要真机看一次目录卡。
2. **playwright 三条是否真进目录卡**：它们来自 `playwright-core` 的 `lib/tools/skills`，不是业务技能。磁盘上有，是否被发现取决于内核的根注册方式，需要真机核对。
3. **`$DSH_HOME\skills` 空着**：`dsh-skill-filesystem` 六个根里，user 级那个（`dsh_web\dshhome\skills`）**不存在**。这是内核原生、带 fs watch、改文件即生效的位置，现在没用上。
4. **`when_to_use` 只有自建副本有**：内核包原始 SKILL.md 没有这个字段，所以同一个技能在两个模式里的"什么时候该用"描述不一样。

## 五、T1 结论

- 四条链路的能力来源已全部落到磁盘路径，可以按 id 逐条对齐，没有"看不见的第五处"。
- 真正的成本大头不是工具 schema（主对话 1,132 tok），而是 **内核侧的技能全文**（去重 28,712 tok）。但内核是渐进加载，实际常驻只有 1,015 tok 目录卡，所以现状并不危险 —— 危险的是 **没有单一真源**。
- 因此 T2（把内核的 `customSkillDirs` 指向 `G:\dafeiyu_v2\skills`）是收益最高、改动最小的一步：一处修改，换来两边同一份技能、改完即生效、且不用再手工同步副本。

原始明细：`skill-inventory.md`（人读）/ `skill-inventory.json`（机读），同目录。

## 六、T2 执行后的变化（2026-12-14 23:5x）

- `$DSH_HOME\skills`（`dshhome\skills`）建成指向 `G:\dafeiyu_v2\skills` 的目录联接，由 `dfy_dshsdk.ensure_profile()` 里的 `_link_shared_skills()` 幂等创建。
- 内核实跑的技能目录（10 个）：`archify`、`diagnose-windows-sandbox-acl`、`dsh-ppt`、`office`、`office-docx`、`office-pptx`、`office-xlsx`、`office-render`、`office-recalculate`、`office-export-pdf`。
- 内核读 office 技能时解析到 `…\dshhome\skills\office-docx\SKILL.md`，即联接路径 —— 与主对话网关读的是同一份文件。
- playwright 三条、`install-dsh-image-gen`、openviking 五条都 **不在** 内核技能目录里：前两条只是磁盘上的包，未注册成技能。
- 顺带确认：`dfysdk\node_modules` 本身是指向 `dfyheadless\node_modules` 的目录联接，所以"两个 profile 各 11 个"物理上只有一份。

代价：user 根优先级（400）高于包自带（600），共用目录里的 office 副本现在遮蔽了 `@deepseek-ai/dsh-skill-office` 自带的版本。升级那个包以后，内核仍读旧副本，除非有人把包内 `assets\*\SKILL.md` 同步回 `G:\dafeiyu_v2\skills`。这条目前没有护栏。
