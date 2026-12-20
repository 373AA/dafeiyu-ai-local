// 模型层：装了哪些、能干什么、多大窗口、谁在场，以及下拉/徽标/切换的编排。
//
// 搬家边界（和 render.ts / finish.ts 一致）：
//   - 纯计算与网络变换留在模块里（能力判定 / 短名 / 权重判断 / 下拉文本 / 徽标文本 / 芯片）
//   - DOM 一律由调用方做：模块只产出"该显示什么"，legacy 负责塞进元素
//   - 编排（切换模型要做哪几步、顺序如何）搬进模块，具体动作由 host 注入
//
// 老代码一行没删：legacy-app.js 每个函数先看 window.__dfyModel 在不在、回退开关有没有开，
// 不在或开了就走原来的分支。强制回退：localStorage.dfy_model_legacy='1'。

export type ModelRow = {
  id: string;
  short: string;
  full: string;
  ctx: number;
  vision: boolean;
  thinking: boolean;
  tools: boolean;
  size: number;
  quant: string;
  family: string;
  param: string;
  loaded: boolean;
  vram: number;
  cloud: boolean;
};

type Res = { ok: boolean; status: number; json(): Promise<any> };
type FetchLike = (url: string, init?: any) => Promise<Res>;

export type ModelHost = {
  api: string;
  cloud: boolean;
  models: ModelRow[];
  preset?: ModelRow[];
  fetch?: FetchLike;
};

export type ChangeHost = {
  prev: string;
  next: string;
  cloud: boolean;
  setModel(v: string): void;
  unload(id: string): Promise<any>;
  preload(): Promise<any>;
  probe(id: string): Promise<any>;
  paint(): any;
  save(id: string): Promise<any>;
  initCtx(): Promise<any>;
};

export const stats = {
  detects: 0,
  syncs: 0,
  changes: 0,
  picks: 0,
  lastRows: 0,
  lastErr: '',
  since: Date.now(),
};

/** 最近一次检测的原始结果，等价于 legacy 的 _MODEL_SCAN。 */
export const scan: { at: number; rows: ModelRow[]; err: string } = { at: 0, rows: [], err: '' };

function f(host: ModelHost): FetchLike {
  return host.fetch || (window.fetch as any as FetchLike);
}

/** 字节数转成人看的单位，老函数一字不动搬过来。 */
export function fmtGB(n: any): string {
  n = Number(n || 0);
  if (!n) return '';
  return n >= 1073741824 ? (n / 1073741824).toFixed(1) + 'G' : Math.round(n / 1048576) + 'M';
}

/** 能力判定：优先信 /api/show 的 capabilities，老版本没有就按结构兜底。 */
export function capsFromShow(show: any, id: string) {
  const caps = (show && show.capabilities) || [];
  let vision = caps.indexOf('vision') >= 0 || !!(show && show.vision);
  let thinking = caps.indexOf('thinking') >= 0 || !!(show && show.thinking);
  const tools = caps.indexOf('tools') >= 0;
  const mi = (show && (show.model_info || show.modelinfo)) || {};
  const low = String(id || '').toLowerCase();
  // 老版本 Ollama 不返回 capabilities 数组，只能从模型结构兜底：
  // 有视觉塔（clip/vision projector）就一定看得懂图；架构是 qwen3/r1 这类必然带 think。
  if (!caps.length) {
    vision = vision || !!(mi['clip.has_vision_encoder'] || mi['vision.projector'] || /vl|vision|llava|minicpm-v/i.test(low));
    thinking = thinking || /(^|:)(qwen3|deepseek-r1|qwq|magistral|phi4-reasoning)/.test(low);
  }
  return { vision, thinking, tools };
}

/** 真实上下文窗口：从 model_info 里找 *context_length，退到 show.context。 */
export function ctxFromShow(show: any): number {
  const mi = (show && (show.model_info || show.modelinfo)) || {};
  for (const k in mi) if (/context_length$/i.test(k) && typeof mi[k] === 'number' && mi[k] > 0) return mi[k];
  const c = (show && show.context);
  if (typeof c === 'number' && c > 0) return c;
  return 0;
}

/** 下拉里的短名，别让一长串 tag 撑爆选择框。 */
export function shortOf(n: any): string {
  const low = String(n || '').toLowerCase();
  if (low.includes('qwen35') || low.includes('q35')) {
    if (low.includes('vision')) return '蒸馏9B视';
    if (low.includes('text')) return '蒸馏9B文';
    return '蒸馏9B';
  }
  if (low.includes('qwen3.6') && low.includes('35b')) return '深度ProMax';
  const b = String(n).split(':')[0];
  return b.length > 12 ? b.slice(0, 12) + '…' : b;
}

/** 大模型（MoE 几十 GB）驻留会把内存吃到见底，切走时立刻卸载、只保活 15 分钟。 */
export function heavyModel(id: any): boolean {
  return /qwen3\.[6-9]|qwen[4-9]|:30b|:32b|:70b|:72b/i.test(String(id || ''));
}

export function keepAliveFor(id: any): string {
  return heavyModel(id) ? '15m' : '60m';
}

async function showOf(host: ModelHost, id: string) {
  try {
    const r = await f(host)(host.api + '/api/show', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: id }),
    });
    if (!r.ok) return null;
    return await r.json();
  } catch (e) {
    return null;
  }
}

async function psMap(host: ModelHost) {
  try {
    const r = await f(host)(host.api + '/api/ps');
    if (!r.ok) return {};
    const j = await r.json();
    const mp: Record<string, any> = {};
    (j.models || []).forEach(function (m: any) {
      if (m && m.name) mp[m.name] = m;
    });
    return mp;
  } catch (e) {
    return {};
  }
}

/**
 * 自动检测：/api/tags 说装了什么、/api/show 说能力与窗口、/api/ps 说谁在场。
 * 返回 rows，并把原始结果留在 scan 里（legacy 的 _MODEL_SCAN 从这里取）。
 */
export async function detect(host: ModelHost): Promise<ModelRow[]> {
  const rows: ModelRow[] = [];
  let err = '';
  try {
    const r = await f(host)(host.api + '/api/tags');
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const tags = ((await r.json()).models) || [];
    const ps = await psMap(host);
    const shows = await Promise.all(
      tags.map(function (t: any) {
        return showOf(host, t.name);
      })
    );
    tags.forEach(function (t: any, i: number) {
      const name = t.name || '';
      if (!name) return;
      const show = shows[i] || {};
      const caps = capsFromShow(show, name);
      const det = (show && show.details) || {};
      const p = ps[name] || {};
      rows.push({
        id: name,
        short: shortOf(name),
        full: name + '（' + (fmtGB(t.size) || '已装') + '）',
        ctx: ctxFromShow(show) || 32768,
        vision: caps.vision,
        thinking: caps.thinking,
        tools: caps.tools,
        size: t.size || 0,
        quant: det.quantization_level || '',
        family: det.family || '',
        param: det.parameter_size || '',
        loaded: !!p.name,
        vram: p.size_vram || 0,
        cloud: !!host.cloud,
      });
    });
  } catch (e: any) {
    err = String((e && e.message) || e);
  }
  scan.at = Date.now();
  scan.rows = rows;
  scan.err = err;
  stats.detects++;
  stats.lastRows = rows.length;
  stats.lastErr = err;
  return rows;
}

/** 检测结果落进下拉清单；一个都没有多半是连不上，不当作"全都删了"。 */
export async function syncInstalled(
  host: ModelHost & {
    refresh(): void;
    syncCtx(): void;
    getModel(): string;
    setModel(v: string): void;
    syncMeta(): void;
  }
) {
  // 云端模式走渠道清单，不掺本地 Ollama：这里只刷新徽标，不动下拉
  if (host.cloud) {
    host.syncMeta();
    return;
  }
  const rows = await detect(host);
  if (!rows.length) return;
  const keep = (host.preset || []).filter(function () {
    return true;
  });
  const next = rows.map(function (m) {
    const hit = keep.filter(function (x) {
      return x.id === m.id;
    })[0];
    return hit ? Object.assign({}, m, { short: hit.short, full: hit.full }) : m;
  });
  host.models.splice(0, host.models.length, ...next);
  if (!host.models.some(function (m) { return m.id === host.getModel(); }) && host.models.length) {
    host.setModel(host.models[0].id);
  }
  (window as any).__MODELS_READY = host.models.slice();
  stats.syncs++;
  host.refresh();
  host.syncCtx();
}

/** 下拉里的每一行：简写/全名 + 云端标记 + 能力小标。 */
export function optionText(m: ModelRow, displayMode: string): string {
  const marks = (m.vision ? '👁' : '') + (m.thinking ? '💭' : '');
  const base = displayMode === 'pro' ? m.full : m.short;
  // 行内 short/full 已带通道标记（☁/⚡）时不再重复补；只有 detect 出来的裸名才在这里补 ☁。
  const marked = /^[☁⚡]\s*/.test(base || '') ? base : (m.cloud ? '☁ ' : '') + base;
  return marked + (marks ? '  ' + marks : '');
}

export function options(models: ModelRow[], model: string, displayMode: string) {
  return models.map(function (m) {
    return { id: m.id, text: optionText(m, displayMode), selected: m.id === model };
  });
}

/** 头部下拉旁那枚小徽标：窗口 · 量化 · 显存 · 能力。 */
export function meta(models: ModelRow[], model: string, h: { ctxLabel(n: number): string }) {
  const m = models.filter(function (x) {
    return x.id === model;
  })[0];
  if (!m) return { text: '', title: '', hit: false };
  const bits: string[] = [];
  bits.push(h.ctxLabel(m.ctx || 32768));
  if (m.quant) bits.push(m.quant);
  if (m.loaded) bits.push('已加载 ' + (m.vram ? fmtGB(m.vram) : ''));
  const cap = (m.vision ? '👁' : '') + (m.thinking ? '💭' : '') + (m.tools ? '🛠' : '');
  if (cap) bits.push(cap);
  return {
    text: bits.join(' · '),
    title: (m.cloud ? '☁ 云端模型' : '本地模型') + ' · 点一下打开模型目录',
    hit: true,
  };
}

/** 模型目录卡片里的能力芯片。 */
export function chips(m: ModelRow, h: { ctxLabel(n: number): string; esc(s: string): string }): string {
  const a: string[] = [];
  a.push('<span class="mdl-chip ' + (m.vision ? 'on' : 'off') + '">👁 看图</span>');
  a.push('<span class="mdl-chip ' + (m.thinking ? 'on' : 'off') + '">💭 思考链</span>');
  a.push('<span class="mdl-chip ' + (m.tools ? 'on' : 'off') + '">🛠 工具</span>');
  a.push('<span class="mdl-chip">窗口 ' + h.ctxLabel(m.ctx || 32768) + '</span>');
  if (m.quant) a.push('<span class="mdl-chip">' + h.esc(m.quant) + '</span>');
  if (m.param) a.push('<span class="mdl-chip">' + h.esc(m.param) + '</span>');
  if (m.size) a.push('<span class="mdl-chip">' + fmtGB(m.size) + '</span>');
  if (m.loaded) a.push('<span class="mdl-chip live">在场' + (m.vram ? ' · 显存 ' + fmtGB(m.vram) : '') + '</span>');
  // 配置清单里的模型没有「加载」这回事（本机 Basalt/云端），标来源而不是谎报未加载
  else if ((m as any).source) a.push('<span class="mdl-chip">' + h.esc((m as any).source) + '</span>');
  else a.push('<span class="mdl-chip off">未加载</span>');
  return a.join(' ');
}

/**
 * 切换模型：先把重模型卸掉把内存还回去，再按本地/云端决定预热还是探能力，
 * 然后存设置、重算上下文拨杆。顺序不能乱 —— 预热必须在 save 之前，
 * 否则重启后模型还没进显存就先换了上下文上限。
 */
export async function change(host: ChangeHost): Promise<void> {
  host.setModel(host.next);
  // 卸载（keep_alive=0 那次空请求）是 Ollama 的语义，只有直连 Ollama 时才成立。
  // 本机 Basalt / 云端服务都没有「把模型从显存卸下来」这回事，白打一次请求只会多等几秒。
  // 老分支当年用 cloudManaged 一起兜了这件事，导致本机自建模式下切模型也去 /api/chat 卸一次。
  if (!host.cloud && host.prev && host.prev !== host.next && heavyModel(host.prev)) await host.unload(host.prev);
  // 云端模型不用预热：预热是"提前把模型灌进显存"，云端没有显存这回事。
  // 而预热那一下是真实调用 —— 切一次模型就白烧一次免费额度。
  if (!host.cloud) await host.preload();
  else {
    try {
      await host.probe(host.next);
      host.paint();
    } catch (e) {}
  }
  try {
    await host.save(host.next);
  } catch (e) {}
  try {
    await host.initCtx();
  } catch (e) {}
  stats.changes++;
}

/** 目录里点"设为当前"：同步下拉、切模型、重绘列表、提示。 */
export async function pick(id: string, host: {
  setModel(v: string): void;
  refresh(): void;
  changeModel(): any;
  reload(): any;
  toast?: (s: string) => any;
}) {
  host.setModel(id);
  host.refresh();
  try {
    host.changeModel();
  } catch (e) {}
  host.reload();
  if (host.toast) host.toast('已切到 ' + id);
  stats.picks++;
}

// —— 第三十五块：卸模型 / 预热 / 能力探测的请求体与判据 ——
// 这三个原来都在 legacy 里拼字符串，现在把「请求体长什么样」和「名字兜底怎么判」搬走，
// fetch、进度条 DOM、pywebview 调用照旧留在 legacy。

// qwen 3 到 9 全系都带思考链。只认 qwen3 的写法在本机 Basalt 上会直接谎报「没有思考链」——
// 因为 8090 没有 Ollama 的 capabilities 接口，名字兜底是唯一判据。
export const CAPS_RX = /^(qwen[3-9]|deepseek-r1|qwq|magistral|phi4-reasoning)/i;
export const VIS_RX = /vl|vision/i;

/** 服务没应答时按名字猜「有没有思考链」 */
export function capsFallback(id: string): boolean {
  return CAPS_RX.test(String(id));
}

/** 服务没应答时按名字猜「能不能看图」 */
export function visionFallback(id: string): boolean {
  return VIS_RX.test(String(id));
}

/** 卸模型那一下：num_predict=1 的最小请求 + keep_alive=0s */
export function unloadBody(id: string) {
  return {
    model: id,
    messages: [{ role: 'user', content: '.' }],
    stream: false,
    keep_alive: '0s',
    options: { num_predict: 1 },
  };
}

/** 预热请求：num_ctx 必须和正式对话一致，否则会加载两次 */
export function preloadBody(model: string, limit: number, keepAlive: string) {
  return {
    model,
    messages: [{ role: 'user', content: '.' }],
    stream: false,
    keep_alive: keepAlive,
    options: { num_predict: 1, num_ctx: limit },
  };
}

export function preloadLabel(short: string): string {
  return '正在加载 ' + short + '...';
}

/** 进度条每次前进 2%，到 80 就停（剩下的等 /api/ps 确认） */
export function nextWidth(w: number): number | null {
  return w < 80 ? w + 2 : null;
}

/** /api/ps 返回里这个模型在不在 */
export function loadedIn(pd: any, model: string): boolean {
  return ((pd && pd.models) || []).some((x: any) => x.name === model);
}

export type CapsCache = Record<string, boolean>;
export const capsCache: CapsCache = {};
export const visCache: CapsCache = {};

/** 问 pywebview 的 model_caps；同 id 只问一次，答不出就用名字兜底 */
export async function probeCaps(id: string, api: (i: string) => Promise<any>, cache: CapsCache = capsCache): Promise<boolean> {
  if (!id) return false;
  if (id in cache) return cache[id];
  let g = capsFallback(id);
  try {
    const c = await api(id);
    if (c && c.ok) g = !!c.thinking;
  } catch (e) {}
  cache[id] = g;
  return g;
}

export async function probeVision(id: string, api: (i: string) => Promise<any>, cache: CapsCache = visCache): Promise<boolean> {
  if (!id) return false;
  if (id in cache) return cache[id];
  let g = visionFallback(id);
  try {
    const c = await api(id);
    if (c && c.ok) g = !!c.vision;
  } catch (e) {}
  cache[id] = g;
  return g;
}

/**
 * 配置清单模式的模型目录行：不去问 /api/tags。
 *
 * 存在的原因：模型目录页原来只有一条取数路径——打 Ollama 的 /api/tags + /api/show + /api/ps。
 * 但本机起 Basalt（OpenAI 兼容，127.0.0.1:8090）时那几个接口根本不存在，
 * 于是页面上永远显示「没检测到任何模型」，而实际上 cloud_config.json 里明明写着 qwen4-quality。
 * 这种情况下事实来源就是配置本身，行里也不该出现「未加载 / 显存」这种只对 Ollama 成立的字段。
 */
export function configRows(
  models: any[],
  opts: { host?: string; srcLabel?: string }
): (ModelRow & { source: string })[] {
  const host = (opts && opts.host) || '';
  const src = (opts && opts.srcLabel) || '配置清单';
  const out: (ModelRow & { source: string })[] = [];
  (models || []).forEach(function (m: any) {
    const id = String((m && (m.id || m.model)) || '');
    if (!id) return;
    out.push({
      id,
      short: shortOf(id),
      full: id + '（' + src + (host ? ' · ' + host : '') + '）',
      ctx: Number((m && (m.context || m.ctx))) || 32768,
      vision: !!(m && m.vision),
      thinking: !!(m && m.thinking),
      tools: !!(m && m.tools),
      size: 0,
      quant: '',
      family: '',
      param: '',
      loaded: false,
      vram: 0,
      cloud: !!(m && m.cloud),
      source: src + (host ? ' · ' + host : ''),
    });
  });
  return out;
}

/** 回退开关：环境变量或 localStorage 任一为真就走老代码。 */
export function legacyOn(): boolean {
  try {
    if ((window as any).__DFY_LEGACY_MODEL) return true;
    return localStorage.getItem('dfy_model_legacy') === '1';
  } catch (e) {
    return false;
  }
}

export function install() {
  (window as any).__dfyModel = {
    detect,
    syncInstalled,
    configRows,
    options,
    optionText,
    meta,
    chips,
    change,
    pick,
    shortOf,
    heavyModel,
    keepAliveFor,
    fmtGB,
    ctxFromShow,
    capsFromShow,
    scan,
    capsFallback,
    visionFallback,
    unloadBody,
    preloadBody,
    preloadLabel,
    nextWidth,
    loadedIn,
    probeCaps,
    probeVision,
    capsCache,
    visCache,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}