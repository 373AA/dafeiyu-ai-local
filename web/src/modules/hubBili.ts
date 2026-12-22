// hub 大厅「B站鱼塘」「B站养鱼」两页外壳。
//
// 两页的 mount 都只是纯模板（没有插值、没有 mount 后的副作用调用），所以模块只导出模板与 mount。
// refresh / 各种 hubB* hubW* 动作仍留在 legacy（它们全是 api 调用 + DOM 赋值）。
//
// 回退：localStorage.dfy_hubbili_legacy='1' 或 window.__DFY_LEGACY_HUBBILI=true。

export const stats = { pond: 0, whale: 0, since: Date.now() };

/** B站鱼塘：运行环境 + 看板（六个 tab）。 */
export function pondMountHtml(): string {
  return (
    '<div class="pg-card"><div class="pg-h"><span>运行环境</span><span class="pg-badge" id="bBadge">检测中…</span></div>' +
    '<div class="pg-note" id="bStat">正在查登录态（首次要预热桥接，等 10~30 秒）…</div>' +
    '<div class="pg-row"><button class="opt" onclick="hubBLogin()">扫码登录</button>' +
    '<button class="opt" onclick="hubBRun()" id="bRunBtn">立即跑一轮</button>' +
    '<label class="pg-chk"><input type="checkbox" id="bDry" checked> 试运行（只看不改）</label></div>' +
    '<div class="pg-row"><input class="pg-input" id="bKw" placeholder="关键词，逗号分隔；留空=按口味自动找">' +
    '<input class="pg-input pg-num" id="bMax" type="number" min="1" max="30" value="6" title="这一轮看几条"></div>' +
    '<div id="bQr" style="display:none;text-align:center;margin-top:8px"></div>' +
    '<div id="bProg" style="display:none"><div class="pg-note" id="bProgTxt" style="margin-top:6px"></div><div class="pg-bar"><i id="bProgBar"></i></div></div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>看板</span></div>' +
    '<div class="pg-tabs">' +
    '<button class="pg-tab on" data-k="report" onclick="hubBView(\'report\',this)">今日日报</button>' +
    '<button class="pg-tab" data-k="diary" onclick="hubBView(\'diary\',this)">鱼日记</button>' +
    '<button class="pg-tab" data-k="wall" onclick="hubBView(\'wall\',this)">封面墙</button>' +
    '<button class="pg-tab" data-k="memory" onclick="hubBView(\'memory\',this)">跨天记忆</button>' +
    '<button class="pg-tab" data-k="say" onclick="hubBView(\'say\',this)">鱼说</button>' +
    '<button class="pg-tab" data-k="seen" onclick="hubBView(\'seen\',this)">判重表</button>' +
    '</div><div class="pg-view" id="bView">点标签看内容</div></div>'
  );
}

/** B站养鱼：状态 + 监听开关 + 四个动作按钮 + 输出区。 */
export function whaleMountHtml(): string {
  return (
    '<div class="pg-card"><div class="pg-h"><span>状态</span><span class="pg-badge" id="wBadge">读取中…</span></div><div class="pg-note" id="wStat">…</div></div>' +
    '<div class="pg-card"><div class="pg-h"><span>监听</span></div>' +
    '<label class="pg-chk"><input type="checkbox" id="wDm" onchange="hubWSet(\'listenDm\',this.checked)"> 听私信</label>' +
    '<label class="pg-chk"><input type="checkbox" id="wCm" onchange="hubWSet(\'listenComment\',this.checked)"> 守评论</label>' +
    '<div class="pg-row"><input class="pg-input" id="wWatchBvids" placeholder="守评论的视频 BV 号（逗号/空格分隔，最多 5 个；留空=只扫 @）" onchange="hubWStr(\'watchBvids\',this.value)"></div>' +
    '<div class="pg-note" style="margin:2px 0 6px">填了 BV 后每轮会扫这些视频的新评论（也可直接粘贴视频链接）；留空只看 @ 提及。</div>' +
    '<label class="pg-chk"><input type="checkbox" id="wRep" onchange="hubWSet(\'replyEnabled\',this.checked)"> 允许回复</label>' +
    '<label class="pg-chk"><input type="checkbox" id="wConfirm" onchange="hubWSet(\'requireConfirm\',this.checked)"> 回复前人工确认</label>' +
    '<label class="pg-chk"><input type="checkbox" id="wTopic" onchange="hubWSet(\'topicFilterEnabled\',this.checked)"> 主题黑名单过滤</label>' +
    '<label class="pg-chk"><input type="checkbox" id="wWin" onchange="hubWSet(\'onlyWindow\',this.checked)"> 只在作息窗口动</label>' +
    '<div class="pg-row"><input class="pg-input" id="wTopicList" placeholder="自定义黑名单词，逗号/空格分隔" onchange="hubWStr(\'topicBlacklist\',this.value)"></div>' +
    '<div class="pg-row"><span>每轮</span><input class="pg-input pg-num" id="wPoll" type="number" min="3" max="120" onchange="hubWNum(\'pollMinutes\',this.value)">' +
    '<span>分钟　每天最多回</span><input class="pg-input pg-num" id="wPerDay" type="number" min="1" max="20" onchange="hubWNum(\'replyPerDay\',this.value)"><span>条</span></div>' +
    '<div class="pg-row"><button class="opt" onclick="hubWStart()">开始监听</button><button class="opt" onclick="hubWStop()">停止</button>' +
    '<button class="opt" onclick="hubWScan()">扫一遍评论</button><button class="opt" onclick="hubWDm()">看私信</button>' +
    '<button class="opt" onclick="hubWPending()">待确认回复</button></div></div>' +
    '<div class="pg-view" id="wOut" style="display:none"></div>'
  );
}

export function mountPond(b: HTMLElement): void {
  stats.pond++;
  b.innerHTML = pondMountHtml();
}

export function mountWhale(b: HTMLElement): void {
  stats.whale++;
  b.innerHTML = whaleMountHtml();
}

export function legacyOn(): boolean {
  try {
    if ((window as any).__DFY_LEGACY_HUBBILI) return true;
    return localStorage.getItem('dfy_hubbili_legacy') === '1';
  } catch (e) {
    return false;
  }
}

export function install() {
  (window as any).__dfyHubBili = {
    pondMountHtml,
    whaleMountHtml,
    mountPond,
    mountWhale,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}