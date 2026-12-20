/**
 * 新版入口。
 *
 * 第一阶段（当前）：HTML/CSS 一字节不动，legacy-app.js 作为经典脚本先跑，
 * 本文件只负责"底座"——错误隔离 + 桥接层 + 就绪自检。
 * 第二阶段起，legacy-app.js 里的模块逐个搬到 src/modules/，搬一个删一个，
 * 每搬完一个都用 DFY.selfCheck() 验证关键函数还在。
 */

import './styles/legacy.css';
import './styles/tool.css';
// text 模块在 import 时就挂 window（esc/md/timeUI…），legacy 里的调用靠它解析，必须第一个引入
import './modules/text';
import { installErrorGuards, report, listErrors, guard } from './core/errors';
import { exposeForDebug, isReady, whenReady } from './bridge/api';
import { initEmoji } from './modules/emoji';
import { exposeTools } from './modules/tools';
import { installChat, stats as chatStats } from './modules/chat';
import { install as installRender, stats as renderStats } from './modules/render';
import { install as installPrompt, stats as promptStats } from './modules/prompt';
import { install as installHistory, stats as histStats } from './modules/history';
import { install as installAttach, stats as attachStats } from './modules/attachment';
import { install as installDfChat, stats as dfchatStats } from './modules/dfchat';
import { install as installPlugins, stats as pluginStats } from './modules/plugins';
import { install as installForge, stats as forgeStats } from './modules/forge';
import { install as installCtx, stats as ctxStats } from './modules/ctx';
import { install as installRequest, stats as requestStats } from './modules/request';
import { install as installHub, stats as hubStats } from './modules/hub';
import { installFacade as installMarket, stats as marketStats } from './modules/market';
import { install as installFinish, stats as finishStats } from './modules/finish';
import { install as installAgentEvents, stats as agentEventStats } from './modules/agentEvents';
import { install as installApproval } from './modules/approval';
import { install as installModel, stats as modelStats } from './modules/model';
import { install as installSettings, stats as settingsStats } from './modules/settings';
import { install as installCloud, stats as cloudStats } from './modules/cloud';
import { install as installApiCfg, stats as apiCfgStats } from './modules/apicfg';
import { install as installHubQQ, stats as hubQQStats } from './modules/hubQQ';
import { install as installSend, stats as sendStats } from './modules/send';
import { install as installHubLive, stats as hubLiveStats } from './modules/hubLive';
import { install as installHubBili, stats as hubBiliStats } from './modules/hubBili';
import { install as installHubPages, stats as hubPagesStats } from './modules/hubPages';
import { install as installHubSwitch, stats as hubSwitchStats } from './modules/hubSwitch';
import { install as installSendPlan, stats as sendPlanStats } from './modules/sendPlan';
import { install as installAudit, stats as auditStats } from './modules/audit';
import { install as installPersona, stats as personaStats } from './modules/persona';
import { install as installCharcard } from './modules/charcard';
import { install as installChatList, stats as chatListStats } from './modules/chatlist';
import { install as installDeepThink, stats as deepThinkStats } from './modules/deepthink';
import { install as installAgentLoop, stats as agentLoopStats } from './modules/agentloop';
import { install as installCtxPanel, stats as ctxPanelStats } from './modules/ctxpanel';
import { install as installHubWhale, stats as hubWhaleStats } from './modules/hubwhale';
import { install as installHubBiliAct, stats as hubBiliActStats } from './modules/hubbiliact';
import { install as installHubSoul, stats as hubSoulStats } from './modules/hubsoul';
import { install as installSpeakUp, stats as speakUpStats } from './modules/speakup';
import { install as installSoulMod, stats as soulModStats } from './modules/soul';
import { install as installHubQQAct, stats as hubQQActStats } from './modules/hubqqact';
import { install as installQQLaunch, stats as qqLaunchStats } from './modules/qqlaunch';
import { install as installQQPage, stats as qqPageStats } from './modules/qqpage';
import { install as installDshUi, stats as dshUiStats } from './modules/dshui';
import { install as installLibrary, stats as libraryStats } from './modules/library';
import { install as installCron, stats as cronStats } from './modules/cron';
// 经验手册：夜间巩固候选的确认入口（侧栏「经验手册」弹窗）
import { install as installPlaybook, stats as playbookStats } from './modules/playbook';
import { install as installSwarm, stats as swarmStats } from './modules/swarm';
import { install as installCreate, stats as createStats } from './modules/create';
import { install as installDshwork, stats as dshworkStats } from './modules/dshwork';
import { install as installWork, stats as workStats } from './modules/work';
import { install as installMsgActions } from './modules/msgactions';
import { install as installQQPanel, stats as qqPanelStats } from './modules/qqpanel';
import { install as installDock, stats as dockStats } from './modules/dock';
import { install as installEngine, stats as engineStats } from './modules/engine';
import { install as installSendTrace, stats as sendTraceStats } from './modules/sendtrace';
import { install as installVoice, stats as voiceStats } from './modules/voice';
import { install as installUpdate, stats as updateStats } from './modules/update';
import { install as installZone, stats as zoneStats } from './modules/zone';
import { installLegacyHits, legacyHits } from './modules/legacyHits';

interface LegacyProbe {
  render: boolean;
  send: boolean;
  changeModel: boolean;
  openSettings: boolean;
}

function probeLegacy(): LegacyProbe {
  const w = window as unknown as Record<string, unknown>;
  return {
    render: typeof w.render === 'function',
    send: typeof w.send === 'function',
    changeModel: typeof w.changeModel === 'function',
    openSettings: typeof w.openSettings === 'function'
  };
}

function selfCheck(): { ok: boolean; legacy: LegacyProbe; bridge: boolean; errors: number } {
  const legacy = probeLegacy();
  const ok = legacy.render && legacy.send && legacy.changeModel && legacy.openSettings;
  if (!ok) {
    report('selfcheck', 'legacy 关键函数缺失', JSON.stringify(legacy));
  }
  return { ok, legacy, bridge: isReady(), errors: listErrors().length };
}

function boot(): void {
  installErrorGuards();
  exposeForDebug();

  // 已迁出的模块：每个都单独兜底，一个挂掉不影响其他
  guard('emoji', () => initEmoji(), undefined);
  // 工具授权弹窗：后端 Agent / DSH 工作模式 / 前端 pump 共用（越早装越好，页面加载即可响应）
  guard('approval', () => installApproval(), undefined);
  guard('tools', () => exposeTools(), undefined);
  // 聊天核心（请求 + 流解析）：legacy 里的 chatOnce 会优先用它，挂了就退回旧实现
  guard('chat', () => installChat(), undefined);
  // 消息渲染：legacy 的 render/updateLast 会优先用它，挂了整屏还是老代码画的
  guard('render', () => installRender(), undefined);
  // 消息动作：复制 / 追问 / 删除（放在渲染前装好，首屏画消息时按钮就能出来）
  guard('msgactions', () => installMsgActions(), undefined);
  // 系统提示词：send() 里那段上下文的组装搬来了；挂了退回一句最小提示词（不至于丢身份）
  guard('prompt', () => installPrompt(), undefined);
  // 历史裁剪：16 条 / 最多 2 条自己的回复 / 工具会话原样透传；挂了退回老实现
  guard('history', () => installHistory(), undefined);
  // 附件：图片/文本分流、看不了图的拦截、base64 读图；挂了 send() 退回老实现
  guard('attach', () => installAttach(), undefined);
  // DSH 框里的聊天：消息 DOM、流式填充、会话落盘；宿主由 legacy 通过 __dfyDfHost 递进来
  guard('dfchat', () => installDfChat(), undefined);
  // DSH 框里的插件页 / 市场页：列表分组、行、分类 chips、卡片、加载更多
  guard('plugins', () => installPlugins(), undefined);
  // "写插件"页：生成 → 看代码 → 落盘；提示文案和按钮状态都在模块里
  guard('forge', () => installForge(), undefined);
  // 上下文用量：系统提示词按标记拆分 + 真实 token 按权重分摊（分项加总必须等于总数）
  guard('ctx', () => installCtx(), undefined);
  // 请求体：工具注入 + 能力提示 + 图片挂载 + 思考链/预算；可按 __DFY_LEGACY_REQUEST 回退
  guard('request', () => installRequest(), undefined);
  // 插件市场取数层：hub 大厅与 DSH 市场共用（只有一份联网/翻页/安装逻辑）
  guard('market', () => installMarket(), undefined);
  // 插件中心的列表页 / 市场页 / 市场插件详情
  guard('hub', () => installHub(), undefined);
  // send() 收尾：擦时间标记 / 挂表情图 / 心情 / 记忆提炼（钩子注入，模块不留状态）
  guard('finish', () => installFinish(), undefined);
  // 后端 agent 事件（工具行插入 / 回填 / meta / done），状态仍在 legacy
  guard('agev', () => installAgentEvents(), undefined);
  // 模型层：检测（tags/show/ps）、下拉与徽标文本、切换编排；挂了退回老实现
  guard('model', () => installModel(), undefined);
  // 设置页外壳：页签显隐计划 / 主题解析 / 打开时读回哪些开关；挂了退回老实现
  guard('settings', () => installSettings(), undefined);
  // 云端渠道：预设填充 / Key 格式校验 / 清单合并 / 保存切换 / 生效计划
  guard('cloud', () => installCloud(), undefined);
  // 检索与视觉 API：改写 / 向量 / 截图转述共用的那份 key（用户数据目录 api_config.json）
  guard('apicfg', () => installApiCfg(), undefined);
  // hub 大厅的 QQ 对话页 / QQ 空间页外壳（一百多行 HTML 模板搬出 legacy）
  guard('hubqq', () => installHubQQ(), undefined);
  // 发送入口路由：判空/判忙 → 纯时间问题 → 联网搜索 → 正常聊天
  guard('send', () => installSend(), undefined);
  // hub 直播页：外壳模板 + 状态行/当前句/徽标文案 + 音色下拉
  guard('hublive', () => installHubLive(), undefined);
  // hub 的 B站两页：鱼塘 / 养鱼外壳模板
  guard('hubbili', () => installHubBili(), undefined);
  // hub 的五个小页：心情 / 搭话 / 灵魂记忆 / 深度思考 / 表情包
  guard('hubpages', () => installHubPages(), undefined);
  // hub 插件开关页（外壳 + 一行插件条目的内层 HTML）
  guard('hubswitch', () => installHubSwitch(), undefined);
  // send() 主链路的纯决策层（ctxText / 兜底提示词 / 兜底模型 / 采样参数 / agent 入参）
  guard('sendplan', () => installSendPlan(), undefined);

  // 工具审计面板 + 工具审批策略（纯渲染 / 纯取数）
  guard('audit', () => installAudit(), undefined);

  // 人格卡：预设文案 + 破甲开关文案 + 设置读写
  guard('persona', () => installPersona(), undefined);
  // 酒馆角色卡：chara_card_v2 导入/启用/开场白，设置页人格卡板块
  guard('charcard', () => installCharcard(), undefined);

  // 会话列表：过滤、分组、每项 HTML
  guard('chatlist', () => installChatList(), undefined);

  // 深度思考：漏思考链判定 + 按钮外观 + 切换文案
  guard('deepthink', () => installDeepThink(), undefined);

  // 工作模式循环：每步文案 + 确认框 + 动作 api
  guard('agentloop', () => installAgentLoop(), undefined);
guard('ctxpanel', () => installCtxPanel(), undefined);
guard('hubwhale', () => installHubWhale(), undefined);
guard('hubbiliact', () => installHubBiliAct(), undefined);
guard('hubsoul', () => installHubSoul(), undefined);
guard('speakup', () => installSpeakUp(), undefined);
  guard('soulmod', () => installSoulMod(), undefined);
guard('hubqqact', () => installHubQQAct(), undefined);
guard('qqlaunch', () => installQQLaunch(), undefined);
guard('qqpanel', () => installQQPanel(), undefined);
// QQ 对话页运行层：扫码面板 + 两个轮询（第 120 块从 legacy 搬过来）
guard('qqpage', () => installQQPage(), undefined);
// DSH 原生界面：iframe 里开 DSH 自己的前端（第 121 块从 legacy 搬过来）
guard('dshui', () => installDshUi(), undefined);
// 资料库：本机资料清单 + 整库检索 + 预览（第 124 块）
guard('library', () => installLibrary(), undefined);
// 定时任务：本机 cron 表 + 到点跑 agent（第 126 块）
guard('cron', () => installCron(), undefined);
// 经验手册：待确认候选（记忆新增/遗忘/经验）+ 已生效手册，侧栏「经验手册」弹窗
guard('playbook', () => installPlaybook(), undefined);
guard('swarm', () => installSwarm(), undefined);
// AI 创作：说一句话出图（第 127 块）
guard('create', () => installCreate(), undefined);
// DSH 工作区：直接驱动 DSH headless 内核（第 128 块）
guard('dshwork', () => installDshwork(), undefined);
// 工作模式：任务内核跑在主对话消息流里，一套界面（第 157 块）
guard('work', () => installWork(), undefined);
guard('dock', () => installDock(), undefined);
guard('engine', () => installEngine(), undefined);
// send() 的阶段时间线：每段打点，回答「是不是卡了、卡在哪段」
guard('sendtrace', () => installSendTrace(), undefined);
// 朗读 / 音色（晓伊 + Kurena）：流程与文案
guard('voice', () => installVoice(), undefined);
// 更新检查：角标样式 / 提醒文案 / 同一批提交只提一次
guard('update', () => installUpdate(), undefined);
// QQ 空间「圈子发布」页：状态条 / 历史列表 / 配置回填与发布判定
guard('zone', () => installZone(), undefined);

// 早期搬的 9 个模块（hub / chat / attach / request / plugins / forge / finish / dfchat / agentEvents）
// install 时没写 version。这里按「有 legacyOn 就算模块装载对象」统一补成 0.1.0，
// 这样体检脚本能一眼看出「装了哪些模块、是不是同一版」。
(function normalizeModuleVersions() {
  try {
    const w = window as unknown as Record<string, any>;
    Object.keys(w).forEach(function (k) {
      if (!/^__dfy[A-Z]/.test(k)) return;
      const m = w[k];
      if (!m || typeof m !== 'object') return;
      if (typeof m.legacyOn !== 'function') return;
      if (!m.version) m.version = '0.1.0';
    });
  } catch {
    /* 补不上版号不影响功能 */
  }
})();

// 回退计数器：包在所有门面的 legacyOn 上，记「问了几次、真回退几次」
guard('legacyhits', () => installLegacyHits(), undefined);

  (window as unknown as { DFY: Record<string, unknown> }).DFY = {
    ...((window as unknown as { DFY?: Record<string, unknown> }).DFY ?? {}),
    selfCheck,
    errors: listErrors,
    chatStats,
    renderStats,
    promptStats,
    histStats,
    attachStats,
    dfchatStats,
    pluginStats,
    forgeStats,
    ctxStats,
    requestStats,
    hubStats,
    marketStats,
    finishStats,
    agentEventStats,
    modelStats,
    settingsStats,
    cloudStats,
    hubQQStats,
    sendStats,
    hubLiveStats,
    hubBiliStats,
    hubPagesStats,
    hubSwitchStats,
    sendPlanStats,
    auditStats,
    personaStats,
    chatListStats,
    deepThinkStats,
    agentLoopStats,
    workStats,
  ctxPanelStats,
  hubWhaleStats,
  hubBiliActStats,
  hubSoulStats,
  soulModStats,
  hubQQActStats,
  qqLaunchStats,
  qqPageStats,
  dshUiStats,
  libraryStats,
  cronStats,
  createStats,
  dshworkStats,
  qqPanelStats,
  dockStats,
  engineStats,
  sendTraceStats,
  voiceStats,
  updateStats,
  zoneStats,
    legacyHits,
    version: '0.1.0'
  };

  // legacy 脚本是同步经典脚本，到这里应该已经执行完；
  // 给一个极短延迟，避免个别浏览器把 module 执行排在 legacy 之前。
  window.setTimeout(() => {
    const result = selfCheck();
    if (!result.bridge) {
      whenReady(8_000).catch(() => report('boot', 'pywebview 桥 8s 内未就绪，界面功能不可用'));
    }
    // 工具出口是否就位：写一行到后端日志，出问题时不用开控制台也能查
    void whenReady(6_000)
      .then(() => {
        const w = window as unknown as Record<string, any>;
        const n = typeof w.__dfyToolSchemas === 'function' ? (w.__dfyToolSchemas() as unknown[]).length : -1;
        const api = (window as any).pywebview?.api;
        api?.log_ui_error?.('diag', 'tools=' + typeof w.__dfyToolSchemas + ' n=' + n + ' pump=' + typeof w.__dfyPump);
      })
      .catch(() => undefined);
    // 只打日志，不弹窗：外观保持原样，不给用户添噪音
    // eslint-disable-next-line no-console
    console.info('[dfy] boot', result);
  }, 60);
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', boot, { once: true });
} else {
  boot();
}