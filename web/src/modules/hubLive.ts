// hub 大厅「大肥鱼直播」页。
//
// 原来这段全在 legacy-app.js：mount 里 30 行 HTML，refresh 里三段文案拼接（状态行 / 当前句子 / 徽标）。
// 搬出来以后 legacy 只负责发 api 请求和往 DOM 上塞，判断与文案在模块里。
//
// 回退：localStorage.dfy_hublive_legacy='1' 或 window.__DFY_LEGACY_HUBLIVE=true。

export const stats = { mounts: 0, voices: 0, stats: 0, since: Date.now() };

/** 直播页外壳。没有插值，纯模板。 */
export function mountHtml(): string {
  return (
    '<div class="pg-card">' +
    '<div class="pg-h"><span>直播状态</span><span class="pg-badge" id="lcBadge">未开播</span></div>' +
    '<div class="pg-note" id="lcStat">还没开始。点「开播」之后它会自己找话说。</div>' +
    '<div class="pg-view" id="lcLine" style="margin-top:8px;min-height:46px">—</div>' +
    '<div class="pg-row"><button class="opt" onclick="hubLiveStart()">开播</button>' +
    '<button class="opt" onclick="hubLiveStop()">停播</button>' +
    '<button class="opt" onclick="hubLiveScreen()">打开直播画面</button></div>' +
    '<div class="pg-note" id="lcErr" style="color:#e06c75;margin-top:6px"></div>' +
    '</div>' +
    '<div class="pg-card"><div class="pg-h"><span>让它说一句</span></div>' +
    '<div class="pg-row"><input class="pg-input" id="lcSay" placeholder="临时接管，插一句话进去" ' +
    'onkeydown="if(event.key===\'Enter\')hubLiveSay()">' +
    '<button class="opt" onclick="hubLiveSay()">发送</button></div>' +
    '<div class="pg-note">不打断循环，当前这句念完就轮到它。</div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>设置</span></div>' +
    '<div class="pg-row"><span class="pg-note" style="margin:0;min-width:64px">音色</span>' +
    '<select class="pg-input" id="lcVoice" onchange="hubLiveCfg(\'live_voice\',this.value)"></select></div>' +
    '<div class="pg-row"><span class="pg-note" style="margin:0;min-width:64px">句间停顿</span>' +
    '<input class="pg-num" id="lcGapMin" type="number" min="1" max="120" onchange="hubLiveCfg(\'live_gap_min\',this.value)">' +
    '<span class="pg-note" style="margin:0">~</span>' +
    '<input class="pg-num" id="lcGapMax" type="number" min="1" max="120" onchange="hubLiveCfg(\'live_gap_max\',this.value)">' +
    '<span class="pg-note" style="margin:0">秒</span></div>' +
    '<div class="pg-row"><span class="pg-note" style="margin:0;min-width:64px">标题</span>' +
    '<input class="pg-input" id="lcTitle" onchange="hubLiveCfg(\'live_title\',this.value)"></div>' +
    '<div class="pg-note">模型固定用 qwen2.5vl:7b（qwen3:4b 在本机会复述任务，不适合直播）。</div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>怎么真的开播</span></div>' +
    '<div class="pg-note">① 点「打开直播画面」→ 浏览器按 <b>F11</b> 全屏<br>' +
    '② 装抖音「直播伴侣」→ 添加来源 → <b>窗口捕获</b> → 选这个浏览器窗口<br>' +
    '③ 声音：装 <b>VB-CABLE</b> 虚拟声卡，直播伴侣麦克风选 <b>CABLE Output</b><br>' +
    '④ 画面已标注「AI 生成内容」——抖音要求这么做，别删</div></div>'
  );
}

/** 音色下拉的 option 串。转义函数由外部注入（legacy 用的是 pgEsc）。 */
export function voiceOptions(list: any[], esc: (s: any) => string): string {
  stats.voices++;
  return (list || [])
    .map(function (v: any) {
      return '<option value="' + esc(v.id) + '">' + esc(v.name) + '</option>';
    })
    .join('');
}

/** 状态行：已播 mm 分 ss 秒 · 已说 N 句 · 队列 M。秒数补零两位。 */
export function statText(s: any): string {
  stats.stats++;
  const sec = Number(s && s.seconds) || 0;
  const mm = Math.floor(sec / 60);
  const ss = sec % 60;
  return (
    (s && s.running ? '已播 ' : '') +
    mm +
    ' 分 ' +
    (ss < 10 ? '0' : '') +
    ss +
    ' 秒 · 已说 ' +
    ((s && s.lines) || 0) +
    ' 句 · 队列 ' +
    ((s && s.queued) || 0)
  );
}

/** 正在说的那句，没说话时显示破折号。 */
export function lineText(s: any): string {
  return s && s.text ? '「' + s.text + '」' : '—';
}

/** 徽标文案。 */
export function badgeText(s: any): string {
  return s && s.running ? '直播中' : '未开播';
}

export function mount(b: HTMLElement): void {
  stats.mounts++;
  b.innerHTML = mountHtml();
}

export function legacyOn(): boolean {
  try {
    if ((window as any).__DFY_LEGACY_HUBLIVE) return true;
    return localStorage.getItem('dfy_hublive_legacy') === '1';
  } catch (e) {
    return false;
  }
}

export function install() {
  (window as any).__dfyHubLive = {
    mountHtml,
    voiceOptions,
    statText,
    lineText,
    badgeText,
    mount,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}