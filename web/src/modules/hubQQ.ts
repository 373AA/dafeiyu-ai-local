// hub 大厅里的「QQ 对话」「QQ 空间」两页外壳。
//
// 这两页原来是把一大段 HTML 直接拼在 legacy-app.js 的 `_hubViews.qq_chat.mount` /
// `_hubViews.qq_zone.mount` 里，占了一百多行。搬出来只做一件事：
// 用同一个 `inp` 样式串生成**逐字相同**的 HTML。刷新/动作编排仍留在 legacy 的 refresh 里。
//
// 回退：localStorage.dfy_hubqq_legacy='1' 或 window.__DFY_LEGACY_HUBQQ=true。

export const INPUT_STYLE =
  'background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:7px;padding:5px 8px;font-family:inherit';

export const stats = { chats: 0, zones: 0, since: Date.now() };

/** QQ 对话页外壳（登录 / 连接状态 / 设置 / 语音 / DeepBuddy / DSH / 消息 / 手动发）。 */
export function chatMountHtml(inp: string): string {
  return (
    // ---- 一键登录（原来要双击 .bat 的活，全搬这里）----
    '<div class="pg-card"><div class="pg-h"><span>① 登录 QQ</span>' +
    '<button class="opt" style="padding:3px 10px;font-size:12px" onclick="hubQQRefresh()">重新检测</button></div>' +
    '<div class="pg-row" style="gap:8px;flex-wrap:wrap">' +
    '<button class="opt" id="qqHubGo" style="padding:7px 16px;font-size:13px;font-weight:600" onclick="hubQQLaunch()">🚀 启动 QQ 并登录</button>' +
    '<button class="opt" onclick="hubQQKill()" title="只关机器人那个，你自己的 QQ 不动">关掉机器人 QQ</button>' +
    '<button class="opt" onclick="hubQQBring()" title="把机器人 QQ 窗口提到最前面">看 QQ 窗口</button>' +
    '<button class="opt" id="qqHubForce" style="display:none;color:#e08080" onclick="hubQQForce()" title="会关掉机器上所有 QQ，包括你自己在用的">重启 QQ 并登录（关全部）</button></div>' +
    '<div class="pg-note" id="qqHubLaunchMsg" style="margin-top:8px">点上面按钮就行：自动关掉旧 QQ → 注入 NapCat → 拉起 QQ → 等扫码/自动登录 → 接上大肥鱼。全程不用管命令行。</div>' +
    // ---- 扫码面板：进页面就自己弹出来，不用先点按钮 ----
    '<div id="qqHubScan" style="display:none;margin-top:10px;padding:12px;border-radius:12px;border:1px solid rgba(96,165,250,.45);background:linear-gradient(180deg,rgba(96,165,250,.13),rgba(96,165,250,.04))">' +
    '<div style="display:flex;align-items:center;gap:10px;justify-content:space-between;flex-wrap:wrap">' +
    '<b id="qqScanTitle" style="font-size:13px;color:#9ec9ff">需要扫码登录</b>' +
    '<span class="pg-note" id="qqScanNote" style="margin:0;text-align:right"></span></div>' +
    '<div id="qqScanQrBox" style="display:none;margin-top:10px;text-align:center">' +
    '<div style="display:inline-block;padding:8px;border-radius:12px;background:#0b0f16;border:1px solid var(--border)">' +
    '<img id="qqHubQr" alt="QQ 登录二维码" style="display:block;width:100%;max-width:300px;border-radius:8px"></div>' +
    '<div class="pg-note" style="margin-top:8px">↑ 机器人 QQ 登录窗的实时画面 · 手机 QQ 扫里面的码</div></div>' +
    '<div id="qqScanEmpty" class="pg-note" style="display:none;margin-top:8px"></div>' +
    '<div class="pg-row" style="margin-top:10px;gap:8px;flex-wrap:wrap">' +
    '<button class="opt" onclick="hubQQScan(true,true,true)">🔄 刷新二维码</button>' +
    '<button class="opt" onclick="hubQQScanBring()">⬆ 把登录窗提到最前</button>' +
    '<button class="opt" onclick="hubQQScan(true)">✅ 我扫完了，检测一下</button>' +
    '<button class="opt" onclick="hubQQLaunch()">🚀 拉起 QQ 并登录</button></div></div>' +
    '<div id="qqHubSteps" style="margin-top:10px"></div>' +
    '<div id="qqHubQrWrap" style="display:none"></div>' +
    '<div id="qqHubLog" style="margin-top:8px;font-size:11px;line-height:1.7;color:var(--text2);max-height:110px;overflow:auto"></div></div>' +
    // ---- 连接状态 ----
    '<div class="pg-card"><div class="pg-h"><span>② 连接状态</span>' +
    '<button class="opt" style="padding:3px 10px;font-size:12px" onclick="hubQQRefresh()">刷新</button></div>' +
    '<div class="pg-note" id="qqHubStatus">读取中…</div>' +
    '<div id="qqHubReport" style="display:none;margin-top:8px;padding:9px 11px;border-radius:8px;background:rgba(224,176,96,.12);border:1px solid rgba(224,176,96,.4);font-size:12px;line-height:1.65">' +
    '<b>⚠ 消息进不来（能发不能收）</b><br><span id="qqHubReportMsg"></span>' +
    '<div class="pg-row" style="margin-top:7px"><button class="opt" onclick="hubQQFixReport()">修复上报配置</button>' +
    '<button class="opt" onclick="hubQQForce()">重启 QQ 并登录</button></div></div>' +
    '<div class="pg-row" id="qqHubWhoRow" style="display:none;align-items:center;gap:10px;margin-top:8px">' +
    '<img id="qqHubAvatar" alt="" style="width:44px;height:44px;border-radius:50%;border:1px solid var(--border);background:var(--bg)">' +
    '<div><div id="qqHubWho" style="font-size:13px;font-weight:600"></div>' +
    '<div class="pg-note" id="qqHubWhoSub" style="margin:0"></div></div></div>' +
    '<div class="pg-row" style="margin-top:8px">' +
    '<button class="opt" onclick="window.pywebview.api.qq_start(\'onebot\').then(hubQQRefresh)">只启动桥接</button>' +
    '<button class="opt" onclick="window.pywebview.api.qq_stop().then(hubQQRefresh)">停止桥接</button>' +
    '<button class="opt" onclick="window.pywebview.api.qq_reload()">重载人格/记忆</button></div></div>' +
    // ---- 设置 ----
    '<div class="pg-card"><div class="pg-h"><span>③ 设置</span></div>' +
    '<label class="pg-chk"><input type="checkbox" id="qqHubAuto" onchange="hubQQSave()"> 随大肥鱼自动启动</label>' +
    '<label class="pg-chk"><input type="checkbox" id="qqHubEmo" onchange="hubQQSave()"> 自动配表情包</label>' +
    '<div class="pg-row"><span>回答用谁的大脑：</span>' +
    '<select id="qqHubBrain" onchange="hubQQSave()" style="' +
    inp +
    '">' +
    '<option value="desktop">桌面大脑（共用人格记忆）</option><option value="standalone">独立大脑</option></select></div>' +
    '<div class="pg-row" style="margin-top:10px;flex-wrap:wrap;gap:10px">' +
    '<span>机器人 QQ 号 <input id="qqHubBot" style="width:120px;' +
    inp +
    '"></span>' +
    '<span>OneBot 端口 <input id="qqHubApiPort" style="width:70px;' +
    inp +
    '"></span>' +
    '<span>桥接端口 <input id="qqHubPort" style="width:70px;' +
    inp +
    '" disabled title="改端口要改 NapCat 上报地址，一般不用动"></span></div>' +
    '<div class="pg-row" style="margin-top:8px;flex-wrap:wrap;gap:10px">' +
    '<span>QQ.exe <input id="qqHubExe" style="width:200px;' +
    inp +
    '"></span>' +
    '<span>NapCat 目录 <input id="qqHubNap" style="width:170px;' +
    inp +
    '"></span></div>' +
    '<div class="pg-row" style="margin-top:8px"><button class="opt" onclick="hubQQSavePath()">保存路径/号码</button>' +
    '<span class="pg-note" id="qqHubPathMsg" style="margin:0"></span></div>' +
    '<div class="pg-note" style="margin-top:6px">表情包从 322 张本地图库自动配；QQ 里发「/表情 开心」可手动指定。</div></div>' +
    // ---- 语音 ----
    '<div class="pg-card"><div class="pg-h"><span>④ 语音条</span>' +
    '<span class="pg-note" id="qqVoiceStat" style="margin:0"></span></div>' +
    '<label class="pg-chk"><input type="checkbox" id="qqHubVoice" onchange="hubQQSave()"> 会发语音（文字念成语音条发出去）</label>' +
    '<div class="pg-row" style="margin-top:8px;flex-wrap:wrap;gap:10px">' +
    '<span>音色 <select id="qqHubVoiceName" onchange="hubQQSave()" style="' +
    inp +
    '"></select></span>' +
    '<span>语速 <select id="qqHubVoiceRate" onchange="hubQQSave()" style="' +
    inp +
    '">' +
    '<option value="-10%">慢</option><option value="+0%">正常</option><option value="+8%">稍快</option><option value="+18%">快</option></select></span></div>' +
    '<div class="pg-row" style="margin-top:8px;flex-wrap:wrap;gap:8px">' +
    '<span>随机发语音 <input id="qqHubVoiceProb" type="range" min="0" max="100" step="5" style="width:120px" oninput="document.getElementById(\'qqVoiceProbV\').textContent=this.value+\'%\'" onchange="hubQQSave()">' +
    '<b id="qqVoiceProbV" style="font-size:12px">25%</b></span>' +
    '<label class="pg-chk" style="margin:0"><input type="checkbox" id="qqHubVoiceText" onchange="hubQQSave()"> 语音之外也发文字</label></div>' +
    '<div class="pg-row" style="margin-top:8px"><input id="qqVoiceTry" placeholder="试听一句话…" style="flex:1;' +
    inp +
    '">' +
    '<button class="opt" onclick="hubQQVoiceTry()">发给我听听</button></div>' +
    '<div class="pg-note" style="margin-top:6px">用微软 edge-tts 合成（免费、不用显卡），NapCat 自动转 QQ 的 SILK 语音。' +
    'QQ 里说「发条语音」「用语音说」必发；说「/语音 文字」直接念这句；模型偶尔也会自己写 [语音] 只用嘴说。</div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>⑤ DeepBuddy（动手能力）</span>' +
    '<span class="pg-note" id="qqBuddyStat" style="margin:0">检测中…</span></div>' +
    '<div class="pg-note">本地 Agent 执行层：真能跑命令、读写文件、装东西。开大肥鱼AI 时会自动把它一起带起来，' +
    'QQ 里发「/执行 任务」就让它真去做。</div>' +
    '<div class="pg-row" style="margin-top:8px;flex-wrap:wrap;gap:8px">' +
    '<button class="opt" onclick="hubBuddyLaunch()">启动 DeepBuddy</button>' +
    '<button class="opt" onclick="hubBuddyLoad()">刷新</button>' +
    '<button class="opt" onclick="hubBuddyTools()">看工具</button></div>' +
    '<div class="pg-view" id="qqBuddyTools" style="display:none;max-height:150px;overflow:auto;margin-top:8px"></div>' +
    '<div class="pg-note" style="margin-top:6px">聊天里没人能点「允许执行」，所以危险命令（删除、格式化这类）' +
    '会被自动拒绝——这是故意的，别当成它做不到。</div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>⑥ DSH 插件（转接口）</span>' +
    '<span class="pg-note" id="qqDshStat" style="margin:0">检测中…</span></div>' +
    '<div class="pg-note">让 DSH 生态的插件（人设 soul-md、心情 feiyu-mood、贴纸 nekowhale…）直接作用在她身上：' +
    '插件往提示词里注入的人设/记忆/心情，以及它们注册的工具，都会自动接进来。</div>' +
    '<div class="pg-row" style="margin-top:8px;flex-wrap:wrap;gap:8px">' +
    '<button class="opt" onclick="hubDshStart()">启动宿主</button>' +
    '<button class="opt" onclick="hubDshRestart()">重启宿主</button>' +
    '<button class="opt" onclick="hubDshLoad()">刷新</button>' +
    '<button class="opt" onclick="hubDshCtx()">看注入内容</button></div>' +
    '<div id="qqDshPlugins" style="margin-top:8px">加载中…</div>' +
    '<div class="pg-view" id="qqDshCtxBox" style="display:none;max-height:180px;overflow:auto;margin-top:8px"></div>' +
    '<div class="pg-h" style="margin-top:12px"><span>插件市场</span><span class="pg-note" style="margin:0" id="qqMarketStat">与 DSH 同源 · 联网</span></div>' +
    '<div class="pg-note">内容与 DSH 内置市场完全一致（同一份官方目录），装下来的包也落在 DSH 的 profile 里，两边共用。联网不可关闭。</div>' +
    '<div class="pg-row" style="margin-top:8px;gap:8px;flex-wrap:wrap">' +
    '<button class="opt" onclick="hubMarketOpen()" style="font-weight:600">🛒 打开插件市场窗口</button>' +
    '<button class="opt" onclick="hubMarketStatus()">刷新状态</button></div>' +
    '<div class="pg-row" style="margin-top:6px"><input id="qqDshQ" placeholder="或在这里快速搜索：记忆 / 贴纸 / 心情" style="flex:1;' +
    inp +
    '">' +
    '<button class="opt" onclick="hubDshSearch()">搜索</button>' +
    '<button class="opt" onclick="hubDshSearch(1)">热门</button></div>' +
    '<div id="qqDshMarket" style="margin-top:8px"></div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>最近消息</span></div>' +
    '<div class="pg-view" id="qqHubMsgs" style="max-height:260px;overflow:auto">加载中…</div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>手动发一条</span></div>' +
    '<div class="pg-row"><select id="qqHubKind" style="' +
    inp +
    '"><option value="private">私聊</option><option value="group">群聊</option></select>' +
    '<input id="qqHubTarget" placeholder="QQ号/群号" style="width:110px;' +
    inp +
    '">' +
    '<input id="qqHubSticker" placeholder="表情名(可选)" style="width:90px;' +
    inp +
    '"></div>' +
    '<div class="pg-row" style="margin-top:6px"><input id="qqHubText" placeholder="发一句话…" style="flex:1;' +
    inp +
    '">' +
    '<button class="opt" onclick="hubQQSend()">发送</button></div></div>'
  );
}

/** QQ 空间页外壳（连接状态 / 发一条说说 / 自动发 / 最近发过的）。 */
export function zoneMountHtml(inp: string): string {
  return (
    '<div class="pg-card"><div class="pg-h"><span>连接状态</span>' +
    '<button class="opt" style="padding:3px 10px;font-size:12px" onclick="qzRefresh()">刷新</button></div>' +
    '<div class="pg-note" id="qzStatus">读取中…</div>' +
    '<div class="pg-note" style="margin-top:6px;opacity:.75">说说走 NapCat 的 QQ 空间接口发布，需要 QQ 已登录（与「QQ 对话」共用同一个登录态）。</div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>发一条说说</span></div>' +
    '<textarea id="qzText" rows="3" placeholder="写点什么…也可以先给个方向，再点「让大肥鱼写一条」" style="width:100%;box-sizing:border-box;' +
    inp +
    ';resize:vertical;line-height:1.6"></textarea>' +
    '<div class="pg-row" style="margin-top:8px"><span>配图</span>' +
    '<select id="qzImgMode" onchange="qzImgModeChange()" style="' +
    inp +
    '">' +
    '<option value="auto">自动配一张（322 张图库）</option>' +
    '<option value="none">不配图</option>' +
    '<option value="pick">指定表情</option></select>' +
    '<input id="qzImgName" placeholder="表情名，如 猫猫搓手" style="width:130px;display:none;' +
    inp +
    '"></div>' +
    '<div class="pg-row" style="margin-top:8px;flex-wrap:wrap;gap:8px">' +
    '<button class="opt" onclick="qzPreview()">让大肥鱼写一条</button>' +
    '<button class="opt" onclick="qzPublish()">发到空间</button>' +
    '<span class="pg-note" id="qzHint" style="margin:0"></span></div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>自动发</span></div>' +
    '<label class="pg-chk"><input type="checkbox" id="qzAuto" onchange="qzSaveCfg()"> 定时自动发说说</label>' +
    '<label class="pg-chk"><input type="checkbox" id="qzDry" onchange="qzSaveCfg()"> 试运行（只生成不发布，先看几轮效果）</label>' +
    '<label class="pg-chk"><input type="checkbox" id="qzAutoImg" onchange="qzSaveCfg()"> 自动配图</label>' +
    '<div class="pg-row" style="margin-top:10px;flex-wrap:wrap;gap:12px">' +
    '<span>间隔 <input id="qzInterval" type="number" min="10" style="width:66px;' +
    inp +
    '" onchange="qzSaveCfg()"> 分钟</span>' +
    '<span>每日上限 <input id="qzDaily" type="number" min="1" max="20" style="width:56px;' +
    inp +
    '" onchange="qzSaveCfg()"> 条</span>' +
    '<span>可见 <select id="qzRight" onchange="qzSaveCfg()" style="' +
    inp +
    '">' +
    '<option value="1">所有人</option><option value="4">仅好友</option><option value="64">仅自己</option></select></span></div>' +
    '<div class="pg-row" style="margin-top:8px"><span>安静时段 <input id="qzQuietA" type="number" min="0" max="23" style="width:50px;' +
    inp +
    '" onchange="qzSaveCfg()"> 点到 <input id="qzQuietB" type="number" min="0" max="23" style="width:50px;' +
    inp +
    '" onchange="qzSaveCfg()"> 点（起=止 不启用）</span></div>' +
    '<div class="pg-row" style="margin-top:8px"><input id="qzStyle" placeholder="文风要求，如：少用感叹号、别太正经" style="flex:1;' +
    inp +
    '" onchange="qzSaveCfg()"></div>' +
    '<div class="pg-note" style="margin-top:8px">自动发按人格 + 记忆 + 当前时间现写，配图从图库按文案挑。默认试运行，确认效果后再关掉。</div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>最近发过的</span></div>' +
    '<div class="pg-view" id="qzHist" style="max-height:300px;overflow:auto">加载中…</div></div>'
  );
}

export function mountChat(b: HTMLElement): void {
  stats.chats++;
  b.innerHTML = chatMountHtml(INPUT_STYLE);
}

export function mountZone(b: HTMLElement): void {
  stats.zones++;
  b.innerHTML = zoneMountHtml(INPUT_STYLE);
}

export function legacyOn(): boolean {
  try {
    if ((window as any).__DFY_LEGACY_HUBQQ) return true;
    return localStorage.getItem('dfy_hubqq_legacy') === '1';
  } catch (e) {
    return false;
  }
}

export function install() {
  (window as any).__dfyHubQQ = {
    INPUT_STYLE,
    chatMountHtml,
    zoneMountHtml,
    mountChat,
    mountZone,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}