// 上下文面板（第三十四块）
// ctx.ts 搬的是「算」，这块搬的是「这一屏该显示什么」：档位收敛、两条 note 文案、面板 HTML、按钮标题。
// DOM 写入、load_setting/save_setting/set_ctx_size 调用全部留在 legacy。

export type CtxModel = { id: string; short?: string; ctx?: number; cloud?: boolean };
export type CtxParts = Record<string, number>;
export type CtxState = { total: number; output: number; cached: number; parts: CtxParts; at: number; model?: string };

export const DEFAULT_CAP = 32768;
export const TICKS_FALLBACK = [2048, 4096, 8192, 16384, 32768, 65536];

export const ROWS = [
  { k: 'system', label: '系统提示词', color: '#7c6cf0' },
  { k: 'tools', label: '工具及子智能体', color: '#2f9e6f' },
  { k: 'chat', label: '对话消息', color: '#e0a13a' },
  { k: 'mcp', label: '连接器及MCP', color: '#5b7fd0' },
  { k: 'skills', label: '技能/表情包', color: '#d05a7a' },
];

export const stats = { renders: 0, notes: 0, plans: 0 };

/** 2048 → '2K'，8192 → '8K'，512 → '512'（和 legacy 的 _ctxLabel 逐字一致） */
export function ctxLabel(n: number): string {
  return n >= 1024 ? n / 1024 + 'K' : String(n);
}

export function curModel(models: CtxModel[], modelId: string): CtxModel | null {
  return models.find((m) => m.id === modelId) || null;
}

export function isCloudModel(cloudEnabled: boolean, models: CtxModel[], modelId: string): boolean {
  const m = models.find((x) => x.id === modelId);
  return !!(cloudEnabled || (m && m.cloud));
}

/** 本地模型用预设表里的 ctx，云端/未知一律 32768 */
export function ctxCap(m: CtxModel | null): number {
  return m && m.ctx ? m.ctx : DEFAULT_CAP;
}

/** 该模型可选档位；一档都放不下时补一个 min(8192,cap) */
export function stepsForCap(cap: number, all: number[] = TICKS_FALLBACK): number[] {
  const steps = all.filter((n) => n <= cap);
  if (!steps.length) steps.push(Math.min(8192, cap));
  return steps;
}

/** 把当前值收敛到上限内，并算出滑块下标（找不到就用 8192 的下标，再不行用最后一档） */
export function rangePlan(limit: number, cap: number, steps: number[]): { limit: number; idx: number } {
  stats.plans++;
  let l = limit;
  if (l > cap) l = steps[steps.length - 1];
  let idx = steps.indexOf(l);
  if (idx < 0) idx = Math.max(0, steps.indexOf(8192));
  if (idx < 0) idx = steps.length - 1;
  return { limit: l, idx };
}

/** 初始档位：读到的记忆值必须正好在档位表里，否则回落到 8192（没有就最后一档） */
export function initLimit(saved: number, steps: number[]): number {
  return saved && steps.indexOf(saved) >= 0 ? saved : steps.indexOf(8192) >= 0 ? 8192 : steps[steps.length - 1];
}

/** 滑块下方说明：云端讲「不实际改变请求」，本地讲“上限/当前/显存” */
export function sliderNote(modelId: string, cap: number, limit: number, cloud: boolean): string {
  stats.notes++;
  if (cloud) {
    return '☁ 云端模型：实际窗口由服务商决定（上限约 ' + ctxLabel(cap) + '）。这里只用于显示占用比例，不实际改变请求。';
  }
  return (
    '「' +
    (modelId || '当前模型') +
    '」上限 ' +
    ctxLabel(cap) +
    ' · 当前 ' +
    limit +
    ' tokens。窗口越大记得越多，但占显存更多、可能变慢，改完立即生效。'
  );
}

/** 拖动过程中：只改 label 和一句「松手后生效」，不动真实值 */
export function dragNote(n: number, cur: number): string {
  return (n > cur ? '调大到 ' : '调小到 ') + ctxLabel(n) + ' ——松手后生效';
}

export function btnText(pct: number): string {
  return '上下文 ' + Math.round(pct) + '%';
}

/** 没发消息时给引导语；有数据时给「本轮 x / y tokens（时:分）」 */
export function btnTitle(total: number, limit: number, at: number): string {
  if (!total) return '发一条消息后显示上下文用量';
  const t = new Date(at).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
  return '本轮 ' + total + ' / ' + limit + ' tokens（' + t + '）';
}

export type PanelInput = {
  pct: number;
  used: number;
  limit: number;
  parts: CtxParts;
  cloud: boolean;
  cp: number | null;
  tps: number | null | undefined;
  output: number;
  cached: number;
  modelShort: string;
};

/** 整段面板 HTML：占比条 + 五分项 + 脚注（有数据/没数据 × 本地/云端 = 四条文案） */
export function panelHtml(o: PanelInput): string {
  stats.renders++;
  const t = Math.max(1, o.used);
  let html =
    '<div class="ctx-pct">' +
    o.pct.toFixed(1) +
    '%<span> 已使用 ' +
    o.used +
    ' / ' +
    o.limit +
    ' tokens</span></div>' +
    '<div class="ctx-bar"><i style="width:' +
    Math.max(1, o.pct) +
    '%"></i></div>' +
    '<div class="ctx-rows">';
  ROWS.forEach((r) => {
    const v = o.parts[r.k] || 0;
    const pp = (v / t) * 100;
    html +=
      '<div class="ctx-row"><span class="ctx-dot" style="background:' +
      r.color +
      '"></span>' +
      '<span class="ctx-label">' +
      r.label +
      '</span><span class="ctx-val">' +
      (o.used ? pp.toFixed(1) : '0.0') +
      '% <em>' +
      v +
      ' tok</em></span></div>';
  });
  const foot = o.used
    ? '窗口 ' +
      ctxLabel(o.limit) +
      ' (' +
      o.limit +
      ' tok) · 输出 ' +
      o.output +
      ' tok' +
      (o.tps ? ' · ' + o.tps + ' tok/s' : '') +
      ' · 缓存命中 ' +
      (o.cp === null ? '—' : o.cp + '%（' + o.cached + ' tok）') +
      ' · ' +
      o.modelShort +
      '<br>' +
      (o.cloud
        ? '☁ 云端模型：占用来自服务商返回的 usage，分项按文本量分摊；窗口上限由服务商决定。缓存命中数由厂商 usage 给出（DeepSeek/豆包/Anthropic 会报）。'
        : '真实占用来自 Ollama 返回的 token 计数，分项按文本量分摊。本地推理没有服务端缓存，命中率这里显示「—」是正常的。')
    : o.cloud
    ? '☁ 云端模型：发一条消息后这里会显示服务商返回的真实占用。'
    : '还没统计到数据——发一条消息后这里会显示真实用量。';
  return html + '</div><div class="ctx-foot">' + foot + '</div>';
}

export function legacyOn(): boolean {
  const w = window as unknown as Record<string, unknown>;
  return !!(w.__DFY_LEGACY_CTXPANEL || w.dfy_ctxpanel_legacy);
}

export function install() {
  (window as any).__dfyCtxPanel = {
    ctxLabel,
    curModel,
    isCloudModel,
    ctxCap,
    stepsForCap,
    rangePlan,
    initLimit,
    sliderNote,
    dragNote,
    btnText,
    btnTitle,
    panelHtml,
    ROWS,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}