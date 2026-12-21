// 心情页 + B站鱼塘页的按钮动作（第三十七块）
// 搬迁范围：mood 两条 toast、跑一轮的三段提示、二维码四种返回该渲染成什么、轮询进度的百分比与文案。
// pgCall / pgShow / pgTxt / setInterval / DOM 全留 legacy。

export const stats = { plans: 0, msgs: 0 };

export function moodOnMsg(v: boolean, r: any): string {
  stats.msgs++;
  if (r && r.ok === false) return r.error || '改不了';
  return v ? '已启用' : '已停用';
}

export function moodResetMsg(r: any): string {
  stats.msgs++;
  if (r && r.ok === false) return r.error || '改不了';
  return '已重置';
}

/** 输入框为空 / 非数字时回落到 6 */
export function parseMax(v: any): number {
  return parseInt(String(v || '6'), 10) || 6;
}

/** 这一轮跑了几成（total 为 0 时算 0，不除零） */
export function roundPct(st: any): number {
  return st.total ? Math.round((100 * (st.done || 0)) / st.total) : 0;
}

/** 「阶段　3/6　最后一行日志」 */
export function progText(st: any): string {
  stats.plans++;
  const last = (st.log || []).slice(-1)[0] || '';
  return (
    (st.stage || '准备中') +
    '　' +
    (st.done || 0) +
    '/' +
    (st.total || 0) +
    (last ? '　' + String(last) : '')
  );
}

/** 收尾一句：出错优先展示 lastError */
export function endText(st: any): string {
  return '这一轮结束：' + (st.lastError ? '出错 · ' + st.lastError : st.lastWhy || '正常');
}

export function runFailText(r: any): string {
  return '没跑起来：' + ((r && (r.__err || r.error)) || '未知');
}

export function qrFailHtml(r: any, esc: (s: any) => string): string {
  return (
    '<div class="pg-note">拿不到二维码：' +
    esc((r && (r.__err || r.error)) || '未知') +
    '</div><div class="pg-row" style="justify-content:center"><button class="opt" onclick="hubBLogin()">重试 / 刷新二维码</button></div>'
  );
}

/** 拿到图的那一段：图不转义（老代码也没转），其余是固定文案；可随时点「刷新二维码」 */
export function qrOkHtml(r: any): string {
  return (
    '<img src="' +
    r.qrcode_image +
    '" style="width:180px;border-radius:10px;background:#fff">' +
    '<div class="pg-note" style="margin-top:6px">用 B 站 App 扫码，扫完会自动检查（180 秒有效，过期点刷新）</div>' +
    '<div class="pg-row" style="justify-content:center">' +
    '<button class="opt" onclick="hubBCheck()">我扫完了</button>' +
    '<button class="opt" onclick="hubBLogin()">刷新二维码</button>' +
    '</div>' +
    '<div class="pg-note" id="bQmsg" style="margin-top:4px"></div>'
  );
}

export function qrNoImgHtml(r: any, esc: (s: any) => string): string {
  const t = (r.text || JSON.stringify(r)).slice(0, 240);
  return '<div class="pg-note">没拿到二维码图片：' + esc(t) + '</div>';
}

export type CheckPlan = { kind: 'done' | 'timeout' | 'tooMany' | 'wait'; text: string; count: number };

/** 登录检查的四种结局；count 是「这是第几次检查」，超过 60 次就放弃 */
export function checkPlan(r: any, count: number): CheckPlan {
  const st = (r && (r.status || '')) || '';
  if (st === 'done') return { kind: 'done', text: '✅ 登录成功', count: 0 };
  if (st === 'timeout') return { kind: 'timeout', text: '二维码过期了，点「刷新二维码」重新生成', count: 0 };
  const n = count + 1;
  if (n > 60) return { kind: 'tooMany', text: '等太久了，点「刷新二维码」重来一次', count: 0 };
  return { kind: 'wait', text: '还没确认（第 ' + n + ' 次检查）', count: n };
}

export function legacyOn(): boolean {
  const w = window as unknown as Record<string, unknown>;
  return !!(w.__DFY_LEGACY_HUBBILIACT || w.dfy_hubbiliact_legacy);
}

export function install() {
  (window as any).__dfyHubBiliAct = {
    moodOnMsg,
    moodResetMsg,
    parseMax,
    roundPct,
    progText,
    endText,
    runFailText,
    qrFailHtml,
    qrOkHtml,
    qrNoImgHtml,
    checkPlan,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}