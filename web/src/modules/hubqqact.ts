// QQ 对话页 / DSH 转接口 / 语音设置 / 插件市场状态（第三十九块）
// 搬迁范围：所有「这段返回渲染成什么」——状态行、插件行、市场卡片、注入上下文、语音下拉与提示。
// pywebview 调用、DOM 读写、confirm/alert、openPluginHub/hubShow 全留 legacy。

export const stats = { rows: 0, msgs: 0 };

/** 后端没给语音列表时的三条兜底（顺序和名字都是原文） */
export const VOICE_FALLBACK: [string, string][] = [
  ['zh-CN-XiaoyiNeural', '晓伊（少女，默认）'],
  ['zh-CN-XiaoxiaoNeural', '晓晓（温柔女声）'],
  ['zh-CN-YunxiNeural', '云希（少年男声）'],
];

/** 空列表也算没拿到，回落兜底 */
export function voiceList(r: any): any[] {
  const v = (r && r.voices) || [];
  return v && v.length ? v : VOICE_FALLBACK;
}

export function voiceOptions(voices: any[]): string {
  return voices.map((v: any) => '<option value="' + v[0] + '">' + v[1] + '</option>').join('');
}

/** 概率：null / 空串回 25，其余 parseInt（不夹范围，老代码也不夹） */
export function voiceProb(v: any): number {
  return v == null || v === '' ? 25 : parseInt(v, 10);
}

/** 路径检查结果：缺什么就列什么 */
export function pathMsg(p: any): string {
  return p && p.ok ? '文件都在 ✓' : '缺：' + ((p && p.missing) || []).join('、');
}

export function buddyStatHtml(s: any): string {
  stats.rows++;
  return (
    (s.running ? '🟢 运行中' : '⚪ 未启动') +
    (s.loaded ? ' · 工具 ' + (s.tools || 0) + ' 个' : '') +
    (s.exists === false ? ' · 找不到文件' : '')
  );
}

export function buddyToolsText(r: any): string {
  const ts = (r && r.tools) || [];
  return ts.length
    ? ts
        .map((t: any) => '· ' + t.name + (t.description ? '  — ' + t.description.slice(0, 70) : ''))
        .join('\n')
    : '（没加载到工具）';
}

export function buddyLaunchFail(r: any): string {
  return '启动失败：' + ((r && r.error) || '');
}

export function dshStatHtml(st: any): string {
  stats.rows++;
  return (
    (st.online ? '✅ 在线' : '⚪ 离线') +
    (st.online ? ' · 注入 ' + (st.context_len || 0) + ' 字 · 工具 ' + (st.tools || 0) + ' 个' : '') +
    (st.enabled ? '' : '（设置里已关闭）')
  );
}

/** 一个 DSH 插件的勾选行；`onchange` 里把名字原样塞进单引号 */
export function dshPluginRow(p: any): string {
  const ok = p.loaded
    ? '<span style="color:#2e9e5b">已加载</span>'
    : '<span style="opacity:.6">未加载</span>';
  return (
    '<label class="pg-chk" style="display:block;margin:6px 0">' +
    '<input type="checkbox" ' +
    (p.enabled ? 'checked' : '') +
    ' onchange="hubDshToggle(\'' +
    p.name +
    '\',this.checked)"> ' +
    '<b>' +
    p.name +
    '</b> <span class="pg-note">v' +
    (p.version || '?') +
    ' · ' +
    ok +
    '</span>' +
    '<div class="pg-note" style="margin-left:22px">' +
    (p.description || '').slice(0, 110) +
    '</div></label>'
  );
}

export function dshPluginsHtml(list: any[]): string {
  return (list || []).map(dshPluginRow).join('');
}

export function dshToggleConfirm(name: string, on: boolean): string {
  stats.msgs++;
  return (on ? '已启用 ' : '已停用 ') + name + '，需要重启宿主才生效。现在重启？';
}

export function dshRestartFail(r: any): string {
  return '重启失败：' + ((r && r.error) || '');
}

/** 市场卡片：已装的显示「已装」，没装的给安装按钮（名字里的单引号要去掉，否则会撑破 onclick） */
export function dshMarketHtml(items: any[]): string {
  stats.rows++;
  return (items || [])
    .map((p: any) => {
      return (
        '<div style="display:flex;gap:8px;align-items:flex-start;padding:6px 0;border-bottom:1px solid rgba(128,128,128,.15)">' +
        '<div style="flex:1"><b>' +
        p.name +
        '</b> ' +
        '<span class="pg-note">[' +
        (p.source || 'npm') +
        ']</span>' +
        (p.version ? ' <span class="pg-note">v' + p.version + '</span>' : '') +
        (p.stars ? ' <span class="pg-note">★' + p.stars + '</span>' : '') +
        '<div class="pg-note">' +
        (p.description || '').slice(0, 120) +
        '</div></div>' +
        (p.installed
          ? '<span class="pg-note" style="white-space:nowrap">已装</span>'
          : '<button class="opt" onclick="hubDshInstall(\'' +
            (p.install || p.name).replace(/'/g, '') +
            '\')">安装</button>') +
        '</div>'
      );
    })
    .join('');
}

export function dshInstallConfirm(name: string): string {
  return '安装 ' + name + ' 到 DSH profile？装完需要重启宿主。';
}

export function dshInstallTipHtml(name: string): string {
  return '<div id="qqDshInstalling" class="pg-note">正在安装 ' + name + '…（可能要 1~2 分钟）</div>';
}

export function dshInstallFailText(r: any): string {
  return '安装失败：\n' + ((r && r.error) || '').slice(0, 400);
}

/** 注入上下文：心情一段 + 每个 part 一段，都没有时给一句「没有」 */
export function dshCtxText(r: any): string {
  const rows = ((r && r.parts) || []).map((p: any) => '【' + p.name + ' / ' + p.kind + '】\n' + p.text).join('\n\n');
  return ((r && r.mood) ? '心情：' + r.mood + '\n\n' : '') + (rows || '（当前没有注入内容）');
}

export function voiceTryMsg(r: any, voiceName: string): string {
  stats.msgs++;
  return r && r.ok
    ? '已发到你 QQ（' + r.kb + 'KB，音色 ' + voiceName + '）'
    : '发不出去：' + ((r && r.error) || '未知');
}

export function savePathMsg(r: any): string {
  return r && r.ok ? '已保存 ✓' : '保存失败';
}

/** 市场状态一行：总数 / 窗口 / 联网中或多久前 / 报错 */
export function marketBits(s: any): string {
  const bits: string[] = [];
  if (s.total) bits.push(s.total + ' 个插件');
  if (s.pid) bits.push('窗口开着');
  if (s.fetching) bits.push('联网中');
  else if (s.age != null) bits.push(s.age < 90 ? '刚更新' : Math.round(s.age / 60) + ' 分钟前');
  if (s.error) bits.push('⚠ ' + String(s.error).slice(0, 40));
  return bits.join(' · ') || '与 DSH 同源 · 联网';
}

export type MarketOpen = { kind: 'embedded' | 'already' | 'opened' | 'fail'; text: string };

export function marketOpenMsg(r: any): MarketOpen {
  if (r && r.embedded) return { kind: 'embedded', text: '已在应用内打开插件市场' };
  if (r && r.ok) {
    return r.already
      ? { kind: 'already', text: '窗口已开着（已切到前面）' }
      : { kind: 'opened', text: '窗口已打开' };
  }
  return { kind: 'fail', text: '打开失败：' + ((r && r.error) || '') };
}

export function legacyOn(): boolean {
  const w = window as unknown as Record<string, unknown>;
  return !!(w.__DFY_LEGACY_HUBQQACT || w.dfy_hubqqact_legacy);
}

// ===== 动作层（第 119 块：DeepBuddy 执行层从 legacy 搬进来）=====
// 以前这里只「算字符串」，DOM 与 pywebview 调用全留在 legacy-app.js；
// DeepBuddy 那三个函数整体搬过来，legacy 只留一行转发 + 回退实现。
// 回退：window.__DFY_LEGACY_HUBQQACT=true 或 localStorage.dfy_hubqqact_legacy='1'。

function api(): any {
  return (window as any).pywebview?.api || {};
}

function byId(id: string): HTMLElement | null {
  return document.getElementById(id);
}

/** 读 DeepBuddy 状态，写进 #qqBuddyStat */
export async function buddyLoad(): Promise<void> {
  const el = byId('qqBuddyStat');
  if (!el) return;
  let s: any = {};
  try {
    s = await api().qq_buddy_status();
  } catch (e) {
    el.textContent = '读不到状态';
    return;
  }
  el.innerHTML = buddyStatHtml(s);
}

/** 拉起 DeepBuddy；失败弹一句，1.5 秒后重读状态 */
export async function buddyLaunch(): Promise<void> {
  const el = byId('qqBuddyStat');
  if (el) el.textContent = '启动中…';
  let r: any = {};
  try {
    r = await api().qq_buddy_launch();
  } catch (e) {
    r = { ok: false, error: String(e) };
  }
  if (!r.ok) window.alert(buddyLaunchFail(r));
  setTimeout(function () {
    void buddyLoad();
  }, 1500);
}

/** 工具清单：再点一次收起；第一次展开时现拉 */
export async function buddyTools(): Promise<void> {
  const box = byId('qqBuddyTools');
  if (!box) return;
  if (box.style.display !== 'none') {
    box.style.display = 'none';
    return;
  }
  box.style.display = 'block';
  box.textContent = '读取中…';
  let r: any = { tools: [] };
  try {
    r = await api().qq_buddy_tools();
  } catch (e) {
    r = { tools: [] };
  }
  box.textContent = buddyToolsText(r);
}

export function install() {
  (window as any).__dfyHubQQAct = {
    VOICE_FALLBACK,
    voiceList,
    voiceOptions,
    voiceProb,
    pathMsg,
    buddyStatHtml,
    buddyToolsText,
    buddyLaunchFail,
    dshStatHtml,
    dshPluginRow,
    dshPluginsHtml,
    dshToggleConfirm,
    dshRestartFail,
    dshMarketHtml,
    dshInstallConfirm,
    dshInstallTipHtml,
    dshInstallFailText,
    dshCtxText,
    voiceTryMsg,
    savePathMsg,
    marketBits,
    marketOpenMsg,
    buddyLoad,
    buddyLaunch,
    buddyTools,
    stats,
    legacyOn,
    version: '0.2.0',
  };
}