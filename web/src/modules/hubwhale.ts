// 鱼塘「鲸鱼」页（bili_whale）按钮动作的纯逻辑层（第三十六块）
// 搬迁范围：hubWSet / hubWNum / hubWStart / hubWReply 的 toast 文案，
// 以及 hubWScan / hubWDm 的「这段返回该渲染成什么」。
// DOM 创建、pgCall、pgShow、hubRefresh 一律留在 legacy。

export const stats = { plans: 0, msgs: 0 };

/** bvid / rpid 只留 [A-Za-z0-9_] */
export function cleanId(v: any): string {
  return String(v || '').replace(/[^\w]/g, '');
}

export function setMsg(r: any, on: boolean): string {
  stats.msgs++;
  return r && r.ok ? '已' + (on ? '开启' : '关闭') : '改不了：' + ((r && (r.error || r.__err)) || '');
}

export function numMsg(r: any): string {
  stats.msgs++;
  return r && r.ok ? '已保存' : '改不了：' + ((r && (r.error || r.__err)) || '');
}

export function startMsg(r: any): string {
  stats.msgs++;
  return r && r.ok ? r.note || '已开始' : '没起来：' + ((r && (r.error || r.__err)) || '');
}

export function replyMsg(r: any): string {
  stats.msgs++;
  return r && r.ok ? '回了：' + (r.text || '（已发出）') : '没回：' + ((r && (r.error || r.__err)) || '');
}

export type ScanRow = { bv: string; rp: string; btn: boolean; html: string };
export type ScanPlan = { kind: 'err' | 'empty' | 'list'; text?: string; rows?: ScanRow[] };

export function scanPlan(r: any, esc: (s: any) => string): ScanPlan {
  stats.plans++;
  if (!r || r.__err || r.ok === false) {
    return { kind: 'err', text: '扫不了：' + ((r && (r.error || r.__err)) || '未知') };
  }
  const items = r.items || [];
  if (!items.length) return { kind: 'empty', text: '评论区没有值得回的，或者风控限额到了' };
  const rows = items.map((c: any) => {
    const bv = cleanId(c.bvid);
    const rp = cleanId(c.rpid);
    const btn = !!(c.worth && bv && rp);
    const html =
      '<div>' +
      (c.worth ? '✅ 值得回' : '· 跳过') +
      '　分 ' +
      c.score +
      '　' +
      esc(c.why) +
      '</div>' +
      '<div style="color:var(--text);margin:3px 0">' +
      esc(c.text) +
      '</div>' +
      (btn ? '<button class="opt" style="padding:2px 9px;font-size:11px">让大肥鱼回一句</button>' : '');
    return { bv, rp, btn, html };
  });
  return { kind: 'list', rows };
}

export type DmRow = { who: string; txt: string; html: string };
export type DmPlan = { kind: 'err' | 'empty' | 'list'; text?: string; rows?: DmRow[] };

export function dmPlan(r: any, esc: (s: any) => string): DmPlan {
  stats.plans++;
  if (!r || r.__err || r.ok === false) {
    return { kind: 'err', text: '读不到：' + ((r && (r.error || r.__err)) || '') };
  }
  const items = r.items || [];
  if (!items.length) return { kind: 'empty', text: '私信是空的' };
  const rows = items.map((m: any) => {
    const who = m.sender_name || m.name || m.uid || m.sender_uid || '某人';
    const txt = m.content || m.text || m.msg_content || JSON.stringify(m).slice(0, 120);
    return { who: String(who), txt: String(txt), html: '<b>' + esc(who) + '</b>：' + esc(txt) };
  });
  return { kind: 'list', rows };
}

export function legacyOn(): boolean {
  const w = window as unknown as Record<string, unknown>;
  return !!(w.__DFY_LEGACY_HUBWHALE || w.dfy_hubwhale_legacy);
}

export function install() {
  (window as any).__dfyHubWhale = {
    cleanId,
    setMsg,
    numMsg,
    startMsg,
    replyMsg,
    scanPlan,
    dmPlan,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}