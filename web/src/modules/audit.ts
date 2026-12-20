// 工具审计面板 + 工具审批策略（第二十八块）
// 只做「纯字符串渲染 + 纯取数」：不碰 window.pywebview，api 与 DOM 都由 legacy 传入。
// 等价搬运，不顺手改行为——文案/省略号/排序/切片顺序都照抄老代码。

export type AuditRow = {
  ts?: string;
  tool?: string;
  src?: string;
  ok?: boolean;
  ms?: number;
  chars?: number;
  args?: unknown;
  error?: string;
  /** 审批依据（第八十六块）：{rule:"trusted", why:"在 trusted 清单里"} */
  extra?: { rule?: string; why?: string };
};

export type RenderOpts = { src?: string; count?: number };

export const stats = { args: 0, renders: 0, policies: 0 };

/** 与 legacy 的 escHtml 完全一致（& < > "），不引入额外转义 */
export function esc(s: unknown): string {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/** 参数摘要：非对象返回空串；值取 String()，超 70 字截断加省略号；两项之间两个空格 */
export function argsText(a: unknown): string {
  stats.args++;
  if (!a || typeof a !== 'object') return '';
  return Object.keys(a as Record<string, unknown>)
    .map((k) => {
      let v = String((a as Record<string, unknown>)[k] == null ? '' : (a as Record<string, unknown>)[k]);
      if (v.length > 70) v = v.slice(0, 70) + '…';
      return k + '=' + v;
    })
    .join('  ');
}

export type AuditTotal = { calls?: number; fail?: number; tools?: number } | null;

/** 「今天共 N 次工具调用 · tool 3次（失败1）…」——汇总按传入的全部行算，不按筛选

 *  total 来自后端全量扫描（audit_stats）。列表只取最近几百条，但总数必须按全量算，
 *  否则日志一多「今天共 N 次」反而比实际少——面板越忙越不准。
 *  传了 total 且比手上行数多，就补一句「列表仅列最近 N 条」，别让人以为列表=全部。
 */
export function summaryHtml(rows: AuditRow[], total?: AuditTotal): string {
  const sum: Record<string, { c: number; f: number; ms: number }> = {};
  rows.forEach((r) => {
    const k = r.tool || '?';
    const s = sum[k] || (sum[k] = { c: 0, f: 0, ms: 0 });
    s.c++;
    if (!r.ok) s.f++;
    s.ms += r.ms || 0;
  });
  const keys = Object.keys(sum).sort((a, b) => sum[b].c - sum[a].c);
  const full = total && typeof total.calls === 'number' && total.calls > rows.length ? total.calls : 0;
  if (!rows.length) return '今天还没有工具调用记录。';
  const more = full ? '　<span style="color:var(--text2);font-size:11.5px">（列表仅列最近 ' + rows.length + ' 条）</span>' : '';
  return (
    '今天共 <b>' +
    (full || rows.length) +
    '</b> 次工具调用　·　' +
    (keys.length ? keys.map((k) => esc(k) + ' ' + sum[k].c + '次' + (sum[k].f ? '（失败' + sum[k].f + '）' : '')).join('　·　') : '') +
    more
  );
}

/** 列表：先按来源过滤，再取最后 N 条并倒序（最新的在上面） */
export function listHtml(rows: AuditRow[], opts: RenderOpts): string {
  const src = opts.src || '';
  const n = opts.count || 50;
  const shown = rows
    .filter((r) => !src || r.src === src)
    .slice(-n)
    .reverse();
  if (!shown.length) {
    return '<div style="padding:14px;font-size:12.5px;color:var(--text2)">没有匹配的记录。</div>';
  }
  return shown
    .map((r) => {
      const ok = r.ok ? '<span style="color:#2f9e68">OK</span>' : '<span style="color:#e53e3e">失败</span>';
      const srcName = r.src === 'legacy-pump' ? '前端' : r.src === 'agent' ? '后端' : esc(r.src || '-');
      // 被拒/被跳过的那笔毫秒数必然是 0，直接写「0ms」看着像瞬间跑完了，写「未执行」才不误导
      const msTxt = !r.ok && !r.ms ? '<span style="color:#e53e3e">未执行</span>' : esc(String(r.ms || 0)) + 'ms';
      const err = r.error
        ? '<div style="color:#e53e3e;font-size:11.5px;margin-top:2px">' + esc(r.error) + '</div>'
        : '';
      // 审批依据：问「这步为什么没拦」时直接看这一行，不用去翻 tools_policy.json
      const why = r.extra && (r.extra.rule || r.extra.why)
        ? '<div style="color:var(--text2);font-size:11.5px;margin-top:2px">依据：' +
          esc(r.extra.rule || '') +
          (r.extra.why ? '（' + esc(r.extra.why) + '）' : '') +
          '</div>'
        : '';
      return (
        '<div style="padding:8px 10px;border-bottom:1px solid var(--border)">' +
        '<div style="display:flex;gap:8px;align-items:baseline;font-size:12px">' +
        '<span style="color:var(--text2)">' +
        esc(String(r.ts || '').slice(11)) +
        '</span>' +
        '<b style="font-size:12.5px">' +
        esc(r.tool || '') +
        '</b>' +
        '<span style="color:var(--text2)">' +
        srcName +
        '</span>' +
        ok +
        '<span style="color:var(--text2);margin-left:auto">' +
        msTxt +
        ' · ' +
        (r.chars || 0) +
        '字</span>' +
        '</div>' +
        '<div style="font-family:Consolas,monospace;font-size:11.5px;color:var(--text2);margin-top:3px;word-break:break-all">' +
        esc(argsText(r.args)) +
        '</div>' +
        why +
        err +
        '</div>'
      );
    })
    .join('');
}

/** 一次算好两块 HTML，legacy 只负责塞进 DOM */
export function renderAll(rows: AuditRow[], opts: RenderOpts, total?: AuditTotal) {
  stats.renders++;
  return { summary: summaryHtml(rows, total), list: listHtml(rows, opts) };
}

/** 读策略：只回 {policy, trusted:数量}，DOM 由 legacy 写 */
export async function readPolicy(api: { tool_policy_get: () => Promise<unknown> }) {
  stats.policies++;
  const p = (await api.tool_policy_get()) as
    | { policy?: string; trusted?: unknown; session_trusted?: unknown; danger_always?: unknown }
    | null;
  return {
    policy: (p && p.policy) || 'ask',
    trusted: p && Array.isArray(p.trusted) ? p.trusted.length : 0,
    sessionTrusted: p && Array.isArray(p.session_trusted) ? p.session_trusted.length : 0,
    dangerAlways: !p || p.danger_always !== false,
  };
}

/** 写策略：后端只接受 auto/ask/deny，返回 bool */
export async function writePolicy(
  api: { tool_policy_set: (p: string, dangerAlways?: boolean) => Promise<unknown> },
  want: string,
  dangerAlways?: boolean
): Promise<boolean> {
  stats.policies++;
  return !!(await api.tool_policy_set(want, dangerAlways));
}

export function legacyOn(): boolean {
  const w = window as unknown as Record<string, unknown>;
  return !!(w.__DFY_LEGACY_AUDIT || w.dfy_audit_legacy);
}

export function install() {
  (window as any).__dfyAudit = {
    esc,
    argsText,
    summaryHtml,
    listHtml,
    renderAll,
    readPolicy,
    writePolicy,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}