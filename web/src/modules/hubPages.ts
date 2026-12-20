// hub 大厅剩下五个小页的外壳（纯模板）。
//
// feiyu_mood 鱼的心情 / speak_up 主动搭话 / soul_md 灵魂记忆 / deep_think 深度思考 / nekowhale_stickers 表情包。
// 五个 mount 都只赋 innerHTML，没有插值、没有挂载后的副作用调用，所以模块里只放模板 + mount。
// 各自的 refresh 与动作函数（hubMoodOn/hubSpSave/hubSTopic/hubDToggle/hubKSearch 等）仍留 legacy —— 它们是 api 层。
//
// 回退：localStorage.dfy_hubpages_legacy='1' 或 window.__DFY_LEGACY_HUBPAGES=true。

export const stats = { mood: 0, speak: 0, soul: 0, think: 0, sticker: 0, since: Date.now() };

/** 鱼的心情：表情脸 + 七维情绪 + 时间线 + 设置。 */
export function moodMountHtml(): string {
  return (
    '<div class="pg-card"><div class="hub-face" id="hFace">🙂</div>' +
    '<div class="hub-mv" id="hMv">—</div><div class="pg-note" id="hReason" style="text-align:center;margin-top:4px"></div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>七维情绪</span></div><div id="hDims"></div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>时间线</span></div><div class="pg-view" id="hTl">加载中…</div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>设置</span></div>' +
    '<label class="pg-chk"><input type="checkbox" id="hOn" onchange="hubMoodOn(this.checked)"> 启用心情判断</label>' +
    '<div class="pg-row"><button class="opt" onclick="hubMoodReset()">重置到基线</button></div>' +
    '<div class="pg-note" style="margin-top:6px">心情基线 70，半衰期 12 小时自己回稳；单根情绪 90 分钟衰减。</div></div>'
  );
}

/** 主动搭话：状态 + 设置 + 掷骰记录。 */
export function speakMountHtml(): string {
  return (
    '<div class="pg-card"><div class="pg-h"><span>现在</span><span class="pg-badge" id="spBadge">读取中…</span></div><div class="pg-note" id="spStat">…</div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>设置</span></div>' +
    '<label class="pg-chk"><input type="checkbox" id="spOn" onchange="hubSpSave()"> 总开关</label>' +
    '<label class="pg-chk"><input type="checkbox" id="spDry" onchange="hubSpSave()"> 试运行（掷中只记账，不真开口）</label>' +
    '<div class="pg-row"><span>每隔</span><input class="pg-input pg-num" id="spGap" type="number" min="5" max="240" onchange="hubSpSave()">' +
    '<span>分钟掷一次骰子</span></div>' +
    '<div class="pg-row"><span>开口后冷却</span><input class="pg-input pg-num" id="spCool" type="number" min="5" max="480" onchange="hubSpSave()">' +
    '<span>分钟（桌宠那边共用）</span></div>' +
    '<div class="pg-row"><span>安静时段</span><input class="pg-input pg-num" id="spQa" type="number" min="0" max="23" onchange="hubSpSave()">' +
    '<span>点到</span><input class="pg-input pg-num" id="spQb" type="number" min="0" max="23" onchange="hubSpSave()"><span>点</span></div>' +
    '<div class="pg-row"><span>命中线 峰/谷</span><input class="pg-input pg-num" id="spPeak" type="number" min="0" max="100" onchange="hubSpSave()">' +
    '<input class="pg-input pg-num" id="spVal" type="number" min="0" max="100" onchange="hubSpSave()"><span>%</span></div>' +
    '<div class="pg-row"><button class="opt" onclick="hubSpRoll()">手动掷一次</button><button class="opt" onclick="hubSpNow()">立刻搭一句</button><button class="opt" onclick="hubSpReset()">清空记录</button></div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>最近的掷骰</span></div><div class="pg-view" id="spRec" style="max-height:240px">加载中…</div></div>'
  );
}

/** 灵魂记忆：人格卡 + 记忆库 + 话题内容 + 添加笔记 + 测试召回。 */
export function soulMountHtml(): string {
  return (
    '<div class="pg-card"><div class="pg-h"><span>人格卡（她自己是谁）</span><span class="pg-badge" id="scBadge">…</span></div>' +
    '<div class="pg-note" id="scState">读取中…</div>' +
    '<textarea class="pg-input" id="scText" style="width:100%;min-height:110px;margin-top:6px;box-sizing:border-box" placeholder="第一人称小卡片：她是谁、怎么称呼你、答应过什么"></textarea>' +
    '<div class="pg-row"><button class="opt" onclick="hubSCardSave()">保存人格卡</button><button class="opt" onclick="hubSCardRegen()">重新生成</button></div>' +
    '<div class="pg-note" style="margin-top:6px">重新生成：本机 4B 读你的画像/偏好/★ 记忆，写第一人称自画像（≤800 字，自动剔除照抄主记忆的句子）；后台每 7 天且记忆有变化才自动更新；手改过的卡不会被自动覆盖。</div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>记忆库</span><span class="pg-badge" id="sBadge">…</span></div>' +
    '<div class="pg-note" id="sStat">读取中…</div><div class="pg-list" id="sTopics" style="margin-top:6px"></div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>话题内容</span></div><div class="pg-view" id="sItems">点上面的话题</div>' +
    '<div class="pg-note" id="sHidden" style="margin-top:6px"></div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>加一条灵魂层笔记</span></div><div class="pg-row">' +
    '<input class="pg-input" id="sNewText" placeholder="一句话，4~120 字（主记忆里有的请去记忆面板改）" style="flex:2">' +
    '<input class="pg-input" id="sNewTopic" placeholder="话题（默认 core）" style="max-width:130px">' +
    '<button class="opt" onclick="hubSAdd()">添加</button></div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>测试召回</span></div><div class="pg-row">' +
    '<input class="pg-input" id="sQ" placeholder="随便说一句，看会想起什么"><button class="opt" onclick="hubSRecall()">召回</button></div>' +
    '<div class="pg-view" id="sRecall" style="display:none"></div></div>'
  );
}

/** 深度思考：模式开关 + 本轮注入指令 + 两模式说明。 */
export function thinkMountHtml(): string {
  return (
    '<div class="pg-card"><div class="pg-h"><span>模式</span><span class="pg-badge" id="dtBadge">…</span></div>' +
    '<div class="pg-note" id="dtStat">读取中…</div>' +
    '<div class="pg-row"><button class="opt" id="dtSw" onclick="hubDToggle()">切换</button></div>' +
    '<div class="pg-note" style="margin-top:6px">切换即时生效，不用重启。聊天窗口顶部也有一个「深度思考」按钮。</div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>这一轮会注入的指令</span></div><div class="pg-view" id="dtPrompt">读取中…</div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>两种模式的区别</span></div><div class="pg-note">' +
    '<b>开</b>：先拆问题 → 逐条核对 → 给能直接用的结论，准确性排在可爱前面；用「思考 / 深度 / 深度ProMax」这类模型时会额外打开思考链，气泡里能看到 💭 思考过程。<br>' +
    '<b>关</b>：不分析、不列步骤、不自查，人格和情绪优先，默认短句，宁可回一句有性格的话也不写正确的废话。</div></div>'
  );
}

/** 表情包：图库统计 + 搜索框 + 缩略图墙。 */
export function stickerMountHtml(): string {
  return (
    '<div class="pg-card"><div class="pg-h"><span>图库</span><span class="pg-badge" id="kBadge">…</span></div><div class="pg-note" id="kStat">读取中…</div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>找一张</span></div><div class="pg-row">' +
    '<input class="pg-input" id="kQ" placeholder="摸鱼 / 期待 / 无语 / 累了"><button class="opt" onclick="hubKSearch()">搜</button></div>' +
    '<div class="pg-thumbs" id="kOut"></div>' +
    '<div class="pg-note" style="margin-top:6px">搜到就自动下到本地，下过一次以后都在本机。</div></div>'
  );
}

export function mountMood(b: HTMLElement): void {
  stats.mood++;
  b.innerHTML = moodMountHtml();
}

export function mountSpeak(b: HTMLElement): void {
  stats.speak++;
  b.innerHTML = speakMountHtml();
}

export function mountSoul(b: HTMLElement): void {
  stats.soul++;
  b.innerHTML = soulMountHtml();
}

export function mountThink(b: HTMLElement): void {
  stats.think++;
  b.innerHTML = thinkMountHtml();
}

export function mountSticker(b: HTMLElement): void {
  stats.sticker++;
  b.innerHTML = stickerMountHtml();
}

export function legacyOn(): boolean {
  try {
    if ((window as any).__DFY_LEGACY_HUBPAGES) return true;
    return localStorage.getItem('dfy_hubpages_legacy') === '1';
  } catch (e) {
    return false;
  }
}

export function install() {
  (window as any).__dfyHubPages = {
    moodMountHtml,
    speakMountHtml,
    soulMountHtml,
    thinkMountHtml,
    stickerMountHtml,
    mountMood,
    mountSpeak,
    mountSoul,
    mountThink,
    mountSticker,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}