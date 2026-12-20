// QQ 空间「圈子发布」页 —— 从 legacy-app.js 搬出来。
//
// 这一页有三块纯 HTML 拼装（状态条、历史列表）和三段判定（配置回填、发布前校验、
// 预览/发布结果提示）。api 调用（qq_zone_*）与 DOM 读写仍在 legacy。
//
// 回退：window.__DFY_LEGACY_ZONE === true 或 localStorage.dfy_zone_legacy === '1'

/* eslint-disable @typescript-eslint/no-explicit-any */
type Any = any;

export const MSG = {
  emptyHist: '还没发过。上面的「发到空间」或「让大肥鱼写一条」试试。',
  noOnline: '⭕ NapCat 未连接（先启动 QQ 对话并登录）',
  online: '✅ NapCat 已连接',
  needText: '先写点内容，或点「让大肥鱼写一条」',
  needName: '选了「指定表情」但没填名字',
  unknown: '未知',
  genFail: '生成失败',
  genFailPrefix: '生成失败：',
  publishFail: '发布失败',
  publishFailPrefix: '❌ ',
  publishedPrefix: '✅ 已发到空间',
  imageYesTail: '（可直接改，改完点「发到空间」）',
  imageNo: '没配图，可直接发',
  deleteConfirm: '确定删掉这条说说？',
  deleteFail: '删除失败',
  deleteFailPrefix: '删除失败：'
};

export const stats = { loads: 0, saves: 0, refreshes: 0, previews: 0, publishes: 0, deletes: 0 };

/** 与 legacy 的 _qzEsc 逐字一致：只转 & < >（引号不转） */
export function esc(s: Any): string {
  return String(s || '').replace(/[&<>]/g, function (c) {
    return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' } as Record<string, string>)[c];
  });
}

/** 状态条那一块 HTML */
export function statusHtml(st: Any): string {
  const nxt = st.next_auto_at
    ? new Date(st.next_auto_at * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
    : '—';
  return (
    (st.online ? MSG.online : MSG.noOnline) +
    ' · QQ ' +
    (st.uin || '?') +
    (st.nick ? ' ' + esc(st.nick) : '') +
    '<br>图库 ' +
    st.sticker_count +
    ' 张 · 今日已发 <b>' +
    st.today +
    '</b>/' +
    st.daily_limit +
    ' 条' +
    ' · 自动发 ' +
    (st.auto ? '开' + (st.dry_run ? '（试运行）' : '') + '，下次 ' + nxt : '关') +
    (st.last_error ? '<br><span style="color:#e08080">上次错误：' + esc(st.last_error) + '</span>' : '')
  );
}

/** 历史列表那一块 HTML */
export function historyHtml(list: Any[]): string {
  if (!list || !list.length) return '<div class="pg-note">' + MSG.emptyHist + '</div>';
  return list
    .map(function (h: Any) {
      return (
        '<div style="padding:7px 0;border-bottom:1px solid var(--border)">' +
        '<div style="color:var(--text2);font-size:11px">' +
        esc(h.time) +
        ' · ' +
        (h.mode === 'auto' ? '自动' : h.mode === 'ai' ? 'AI 代写' : '手动') +
        (h.ok ? ' · <span style="color:#5fbf7f">已发布</span>' : ' · <span style="color:#e08080">失败</span>') +
        (h.images && h.images.length ? ' · 🖼' : '') +
        '</div>' +
        '<div style="margin:3px 0;line-height:1.5">' +
        esc(h.text) +
        '</div>' +
        (h.err ? '<div style="color:#e08080;font-size:11px">' + esc(h.err) + '</div>' : '') +
        (h.tid
          ? '<button class="opt" style="padding:1px 8px;font-size:11px;margin-top:3px" onclick="qzDelete(\'' +
            esc(h.tid) +
            '\')">删除这条</button>'
          : '') +
        '</div>'
      );
    })
    .join('');
}

export type CfgWrite = { id: string; kind: 'value' | 'checked'; v: Any };

/**
 * 空间配置的键名，后端正本是 dfy_qzone.CFG_KEYS。
 * 这里只是「页面控件 ↔ 键名」的那张对照表；启动时用 keysCheck() 跟后端对一次，
 * 一漂移就往 ui-error.log 里落一条——别再靠人对。
 */
export const CFG_KEYS = [
  '总开关',
  '自动发', '试运行', '自动配图',
  '间隔分钟', '每日上限', '查看权限',
  '安静起', '安静止', '风格'
] as const;

/** 三份清单的一致性自检：后端 keys / 返回的 cfg / 页面控件 */
export function keysCheck(keys: string[] | undefined, cfg: Any): {
  ok: boolean; missingInCfg: string[]; extraInCfg: string[]; missingInUi: string[];
} {
  const ui: string[] = CFG_KEYS.slice();
  const ref = Array.isArray(keys) && keys.length ? keys.map(String) : ui;
  const got = cfg && typeof cfg === 'object' ? Object.keys(cfg) : [];
  const missingInCfg = ref.filter((k) => !got.includes(k));
  const extraInCfg = got.filter((k) => !ref.includes(k));
  const missingInUi = ref.filter((k) => !ui.includes(k));
  return {
    ok: !missingInCfg.length && !extraInCfg.length && !missingInUi.length,
    missingInCfg,
    extraInCfg,
    missingInUi
  };
}

/** 读到的配置 → 要往哪几个控件写什么（顺序与老代码一致） */
export function applyPlan(c: Any): CfgWrite[] {
  const cfg = c || {};
  return [
    { id: 'qzMaster', kind: 'checked', v: cfg['总开关'] },
    { id: 'qzAuto', kind: 'checked', v: cfg['自动发'] },
    { id: 'qzDry', kind: 'checked', v: cfg['试运行'] },
    { id: 'qzAutoImg', kind: 'checked', v: cfg['自动配图'] },
    { id: 'qzInterval', kind: 'value', v: cfg['间隔分钟'] },
    { id: 'qzDaily', kind: 'value', v: cfg['每日上限'] },
    { id: 'qzRight', kind: 'value', v: cfg['查看权限'] },
    { id: 'qzQuietA', kind: 'value', v: cfg['安静起'] },
    { id: 'qzQuietB', kind: 'value', v: cfg['安静止'] },
    { id: 'qzStyle', kind: 'value', v: cfg['风格'] || '' }
  ];
}

/** 页面控件 → 要提交的配置对象（默认值 180/3/1/1/8 与老代码一致） */
export function cfgPayload(g: (id: string) => string, ck: (id: string) => boolean): Any {
  return {
    '总开关': ck('qzMaster'),
    '自动发': ck('qzAuto'),
    '试运行': ck('qzDry'),
    '自动配图': ck('qzAutoImg'),
    '间隔分钟': parseInt(g('qzInterval') || '180', 10),
    '每日上限': parseInt(g('qzDaily') || '3', 10),
    '查看权限': parseInt(g('qzRight') || '1', 10),
    '安静起': parseInt(g('qzQuietA') || '1', 10),
    '安静止': parseInt(g('qzQuietB') || '8', 10),
    '风格': g('qzStyle')
  };
}

/** 「指定表情」名字框要不要显示 */
export function imgNameVisible(mode: string): boolean {
  return mode === 'pick';
}

/** 发布前校验：返回 ok=false 时 hint 就是页面要显示的提示 */
export function publishCheck(text: string, mode: string, name: string): { ok: boolean; hint: string } {
  if (!text) return { ok: false, hint: MSG.needText };
  if (mode === 'pick' && !name) return { ok: false, hint: MSG.needName };
  return { ok: true, hint: '' };
}

/** 预览返回后的提示（成功/失败两态合一） */
export function previewHint(r: Any): string {
  if (r && r.ok) {
    return r.image ? '已配图：' + r.image + MSG.imageYesTail : MSG.imageNo;
  }
  return MSG.genFailPrefix + ((r && r.error) || MSG.unknown);
}

/** 发布返回后的提示 */
export function publishHint(r: Any): string {
  if (r && r.ok) {
    return (
      MSG.publishedPrefix +
      (r.sticker ? '（配图：' + r.sticker + '）' : r.warn ? '（' + r.warn + '）' : '')
    );
  }
  return MSG.publishFailPrefix + ((r && r.error) || MSG.publishFail);
}

export type ZoneApi = {
  MSG: typeof MSG;
  stats: typeof stats;
  esc: typeof esc;
  statusHtml: typeof statusHtml;
  historyHtml: typeof historyHtml;
  applyPlan: typeof applyPlan;
  cfgPayload: typeof cfgPayload;
  CFG_KEYS: typeof CFG_KEYS;
  keysCheck: typeof keysCheck;
  imgNameVisible: typeof imgNameVisible;
  publishCheck: typeof publishCheck;
  previewHint: typeof previewHint;
  publishHint: typeof publishHint;
  legacyOn: () => boolean;
  version: string;
};

export function install(): void {
  const w = window as unknown as Record<string, any>;
  w.__dfyZone = {
    MSG,
    stats,
    esc,
    statusHtml,
    historyHtml,
    applyPlan,
    cfgPayload,
    CFG_KEYS,
    keysCheck,
    imgNameVisible,
    publishCheck,
    previewHint,
    publishHint,
    legacyOn: () => {
      try {
        return w.__DFY_LEGACY_ZONE === true || localStorage.getItem('dfy_zone_legacy') === '1';
      } catch {
        return w.__DFY_LEGACY_ZONE === true;
      }
    },
    version: '0.1.0'
  } as ZoneApi;
}