// 云端渠道配置：预设填充、Key 格式校验、地址补全、模型清单合并、保存/切换/回本地/测试。
//
// 搬家边界（同 model.ts / settings.ts）：判断与文案在模块，DOM 由 legacy 落；
// 网络与磁盘都通过 host 注入，模块自己不碰 window.pywebview。
//
// 老实现一行没删：legacy-app.js 的同名函数先看 window.__dfyCloud。
// 强制回退：localStorage.dfy_cloud_legacy='1'。

export type Row = {
  id: string;
  name: string;
  /** local=本机后端  cloud=外网服务商  空=两边通用（老数据） */
  scope?: string;
  /** openai（默认）| anthropic；单条模型覆盖顶层 wire */
  wire?: string;
  vision: boolean;
  thinking: boolean;
  tools: boolean;
  context: number;
  max_tokens: number;
  note: string;
  probe: any;
};

export type CloudFormData = {
  enabled: boolean;
  base_url: string;
  api_key: string;
  model: string;
  models: Row[];
  proxy: string;
  vision: boolean;
  thinking: boolean;
  fallback_local: boolean;
};

export const stats = { norms: 0, saves: 0, toggles: 0, fetches: 0, applies: 0, renders: 0, scopes: 0, since: Date.now() };

/**
 * base_url 是否指向本机。
 *
 * 这一条是整块「引擎状态文案」的地基：`enabled` 只说明「走兼容代理这条路」，
 * 不说明数据出了本机。本机起 Basalt（127.0.0.1:8090）时 enabled 也是 true，
 * 但一个字都没出网卡。以前只看 enabled，于是底栏说「数据不出本机」、
 * 上下文面板同时说「云端模型，窗口由服务商决定」，同一屏两句话互相打脸。
 */
export function isLoopback(baseUrl: string): boolean {
  const s = String(baseUrl || '').trim().toLowerCase();
  if (!s) return false;
  const m = s.match(/^[a-z][a-z0-9+.-]*:\/\/([^/?#]+)/);
  const hostport = m ? m[1] : s;
  // IPv6 要连方括号一起剥，否则 [::1]:8090 会被 split(':') 切出一个空串
  if (hostport.charAt(0) === '[') {
    const e = hostport.indexOf(']');
    if (e > 0) return hostport.slice(1, e) === '::1';
  }
  const host = hostport.split(':')[0];
  return host === '127.0.0.1' || host === 'localhost' || host === '::1' || host === '0.0.0.0';
}

/** 把 base_url 里的 host:port 抠出来，给文案用 */
export function hostOf(baseUrl: string): string {
  const s = String(baseUrl || '').trim();
  if (!s) return '';
  const m = s.match(/^[a-z][a-z0-9+.-]*:\/\/([^/?#]+)/);
  const hp = m ? m[1] : s.split('/')[0];
  return hp.replace(/\/+$/, '');
}

export type Scope = {
  /** local = 纯本地 Ollama；self-hosted = 本机上自建服务；remote = 真的发到外网 */
  kind: 'local' | 'self-hosted' | 'remote';
  host: string;
  /** 数据会不会离开本机——界面上所有「云端/本地」判断都只看这一个布尔 */
  leaves: boolean;
  foot: string;
  mark: string;
  srcLabel: string;
};

/** 请求到底往哪儿走。foot / 下拉标记 / 上下文面板全从这一处派生。 */
export function scopeOf(cfg: any): Scope {
  stats.scopes++;
  const c = cfg || {};
  const base = String(c.base_url || '');
  const enabled = !!c.enabled;
  const llama = String(c.local_backend || '').toLowerCase() === 'llamacpp';
  // 云端关着的时候，base_url 留在那儿也不代表会用：请求一定落在本机。
  // 以前这里只看 base_url，人在百炼地址上关掉开关，底栏仍然喊「对话会离开本机」，
  // 下拉也继续列云端模型，于是选中的云端 id 被拿去向本机 8080 要，一句 404。
  if (!enabled) {
    if (!llama) {
      return { kind: 'local', host: '', leaves: false, foot: '本地部署 - 数据不出本机', mark: '⚡', srcLabel: '本地' };
    }
    const lh = hostOf(String(c.llamacpp_url || '')) || '127.0.0.1:8080';
    return {
      kind: 'self-hosted',
      host: lh,
      leaves: false,
      foot: '⚡ 本地服务 ' + lh + ' · 数据不出本机',
      mark: '⚡',
      srcLabel: '本机服务',
    };
  }
  const host = hostOf(base) || '127.0.0.1';
  // 显式 mode 是事实源：OFM 网关虽挂在 127.0.0.1 回环，但 mode=cloud 时对话经它出网；
  // 不能因为回环就把云端出口误判成本地自建服务。老配置没写 mode 才退回按地址判。
  const mode = String(c.mode || '').toLowerCase();
  if (mode === 'cloud') {
    return { kind: 'remote', host, leaves: true, foot: '☁ ' + host + ' · 对话会离开本机', mark: '☁', srcLabel: '云端 API' };
  }
  if (mode === 'local') {
    const lh = hostOf(String(c.llamacpp_url || '')) || host;
    return { kind: 'self-hosted', host: lh, leaves: false, foot: '⚡ 本地服务 ' + lh + ' · 数据不出本机', mark: '⚡', srcLabel: '本机服务' };
  }
  if (isLoopback(base)) {
    return {
      kind: 'self-hosted',
      host,
      leaves: false,
      foot: '⚡ 本地服务 ' + host + ' · 数据不出本机',
      mark: '⚡',
      srcLabel: '本机服务',
    };
  }
  return {
    kind: 'remote',
    host,
    leaves: true,
    foot: '☁ ' + host + ' · 对话会离开本机',
    mark: '☁',
    srcLabel: '云端 API',
  };
}

/** 一行模型条目归一化。空值留空，让输入框显示"自动"，不假装自己有数据。 */
export function normRow(m: any): Row {
  const o = m || {};
  return {
    id: o.id || o.model || '',
    name: o.name || '',
    scope: String(o.scope || '').toLowerCase(),
    wire: String(o.wire || '').toLowerCase(),
    vision: !!o.vision,
    thinking: !!o.thinking,
    tools: !!o.tools,
    context: Number(o.context) || 0,
    max_tokens: Number(o.max_tokens) || 0,
    note: o.note || '',
    probe: o.probe && typeof o.probe === 'object' ? o.probe : null,
  };
}

/** 地址只填到哪一层都行，这里补成真正会请求的完整地址（与 cloud_proxy.upstream_url 一致）。 */
export function finalUrl(b: string): string {
  let u = (b || '').trim().replace(/\/+$/, '');
  if (!u) return '';
  if (/\/chat\/completions$/.test(u)) return u;
  try {
    const p = new URL(u);
    if (!p.pathname.replace(/\//g, '')) u += '/v1';
  } catch (e) {}
  return u + '/chat/completions';
}

export function providerKeyFormat(b: string): string {
  b = (b || '').toLowerCase();
  if (b.indexOf('bigmodel') >= 0) return '智谱：32 位ID.16 位密钥，共 49 位';
  if (b.indexOf('openrouter') >= 0) return 'OpenRouter：sk-or-v1- 开头';
  if (b.indexOf('groq') >= 0) return 'Groq：gsk_ 开头';
  if (b.indexOf('googleapis') >= 0) return 'Google：AIza 开头';
  return 'sk- 开头';
}

/**
 * 保存前先看 Key 的格式和地址对不对得上 —— 401 里绝大多数是"张冠李戴"。
 * 返回空串表示没意见（含"还没填 Key"）。
 */
export function keyHostWarn(b: string, k: string): string {
  b = (b || '').toLowerCase();
  k = (k || '').trim();
  if (!k || k === '********') return '';
  const sk = k.indexOf('sk-') === 0;
  if (b.indexOf('bigmodel') >= 0)
    return /^[0-9a-fA-F]{32}\.[A-Za-z0-9_-]{16}$/.test(k)
      ? ''
      : '这是智谱的地址，但 Key 不是智谱格式。智谱的 Key 是「32 位ID.16 位密钥」共 49 位、中间一个点，别家的 Key 用不了。';
  if (b.indexOf('deepseek') >= 0 && !sk)
    return '这是 DeepSeek 的地址，Key 却不是 sk- 开头——多半是把别家（比如智谱）的 Key 复制过来了，两家不通用。';
  if (b.indexOf('siliconflow') >= 0 && !sk) return '这是硅基流动的地址，Key 应该以 sk- 开头。';
  if (b.indexOf('dashscope') >= 0 && !sk) return '这是阿里百炼的地址，Key 应该以 sk- 开头。';
  if (b.indexOf('openrouter') >= 0 && k.indexOf('sk-or-v1-') !== 0) return 'OpenRouter 的 Key 以 sk-or-v1- 开头。';
  if (b.indexOf('groq') >= 0 && k.indexOf('gsk_') !== 0) return 'Groq 的 Key 以 gsk_ 开头。';
  if (b.indexOf('googleapis') >= 0 && k.indexOf('AIza') !== 0) return 'Google AI Studio 的 Key 以 AIza 开头。';
  return '';
}

/** 预设填充器：换平台就必须换 Key，同一平台的其它改动不动 Key。 */
export function presetPick(
  p: any,
  oldBase: string,
  label: string
): { values: { base: string; model: string; proxy: string; vision: boolean; thinking: boolean; placeholder: string }; clearKey: boolean; rows: Row[] | null; msg: string } {
  const oldHost = oldBase.trim().split('/')[2] || '';
  const newHost = p.b.split('/')[2] || '';
  const switched = !!oldHost && oldHost !== newHost;
  const rows = p.models && p.models.length ? p.models.map((m: any) => normRow(m)) : null;
  const msg =
    '已填入「' + label + '」。' +
    (switched
      ? '已清空上一个平台的 Key —— 各家的 Key 不通用，请粘贴 ' + p.n + ' 的 Key（' + p.ph + '）：'
      : '请填 API Key（' + p.ph + '），') +
    '再点「保存并应用」和「测试连接」。' +
    (p.px ? ' 海外渠道已自动填代理端口 7897，需要先开着代理。' : '');
  return {
    values: { base: p.b, model: p.m, proxy: p.px, vision: p.v, thinking: p.t, placeholder: p.ph || '粘贴该平台的 API Key' },
    clearKey: switched,
    rows,
    msg,
  };
}

/** 表单组装。model 空着就用默认的 deepseek-chat；清单里没 id 的整行丢掉。 */
export function form(raw: {
  enabled: boolean;
  base: string;
  key: string;
  model: string;
  rows: Row[];
  proxy: string;
  vision: boolean;
  thinking: boolean;
  fallback: boolean;
}): CloudFormData {
  return {
    enabled: raw.enabled,
    base_url: (raw.base || '').trim(),
    api_key: raw.key,
    model: (raw.model || '').trim() || 'deepseek-chat',
    models: (raw.rows || []).filter(function (m) {
      return m && m.id;
    }),
    proxy: (raw.proxy || '').trim(),
    vision: !!raw.vision,
    thinking: !!raw.thinking,
    fallback_local: !!raw.fallback,
  };
}

/**
 * 拉取清单的合并：已在清单里的不重复加，能力标注沿用已有记录；
 * 内置免费目录里、厂商没返回的也要补进去（厂商的 /models 不列免费模型）。
 */
export function mergeFetched(
  rows: Row[],
  list: string[],
  free: any[],
  hints: Record<string, any>,
  freeIds: Record<string, any>
): { rows: Row[]; added: number } {
  const out = rows.slice();
  const exist: Record<string, boolean> = {};
  out.forEach(function (m) {
    exist[m.id] = true;
  });
  const freeBy: Record<string, any> = {};
  (free || []).forEach(function (f: any) {
    freeBy[f.id] = f;
  });
  const push = function (r: Row) {
    out.push(r);
    exist[r.id] = true;
  };
  (list || []).forEach(function (id: string) {
    if (exist[id]) return;
    const f = freeBy[id];
    const h = hints[id] || {};
    push(
      normRow({
        id: id,
        scope: 'cloud',   // 从厂商 /models 拉来的，只属于云端这一边
        vision: f ? !!f.vision : false,
        thinking: f ? !!f.thinking : false,
        note: (f && f.note) || '',
        context: h.context || 0,
        max_tokens: h.max_tokens || 0,
      })
    );
  });
  Object.keys(freeIds || {}).forEach(function (id: string) {
    if ((list || []).indexOf(id) >= 0) return;
    if (exist[id]) return;
    const f = freeIds[id];
    const h = hints[id] || {};
    push(normRow({ id: id, scope: 'cloud', vision: !!f.vision, thinking: !!f.thinking, note: f.note || '', context: h.context || 0, max_tokens: h.max_tokens || 0 }));
  });
  return { rows: out, added: out.length - rows.length };
}

/**
 * 云端配置生效后要变成什么：API 指向、下拉清单、当前模型、底栏文案。
 * 读配置失败时也必须能显示本地模型（legacy 的 catch 分支走 fallbackPlan）。
 */
export function applyPlan(
  cfg: any,
  ctx: { proxyUrl: string; localUrl: string; localPreset: any[]; current: string }
): { api: string; models: any[]; model: string | null; foot: string; isLlama: boolean; remote: boolean; managed: boolean; scope: Scope } {
  stats.applies++;
  const isLlama = String(cfg.local_backend || '').toLowerCase() === 'llamacpp';
  const scope = scopeOf(cfg);
  if (cfg.enabled || isLlama) {
    const cmAll = cfg.models && cfg.models.length ? cfg.models : [{ id: cfg.model }];
    // 显式 mode 优先：OFM 网关也挂在 127.0.0.1 回环上，但它是云端出口，
    // 不能按"回环=本机"把云端档误滤成本地档。mode=cloud 只列云端，mode=local 只列本机；
    // 老配置没写 mode 时才退回 scope.kind 判。
    const mode = String(cfg.mode || '').toLowerCase();
    const wantLocal = mode ? mode === 'local' : scope.kind === 'self-hosted';
    const isCloud = !wantLocal;
    const cmFiltered = cmAll.filter(function (m: any) {
      const s = String((m && m.scope) || '').toLowerCase();
      if (!s) return true;                       // 没标 scope 的老条目两边都留
      return wantLocal ? s === 'local' : s === 'cloud';
    });
    const cm = cmFiltered.length ? cmFiltered : cmAll;   // 过滤空了就退回全量，别把下拉清空
    const mark = isCloud ? '☁' : scope.mark;
    const srcLabel = isCloud ? '云端 API' : scope.srcLabel;
    const models = cm.map(function (m: any) {
      const id = m.id || m;
      const tag = m.vision ? ' · 看图' : '';
      const th = m.thinking ? ' · 思考' : '';
      return { id: id, short: mark + ' ' + id + tag, full: mark + ' ' + id + '（' + srcLabel + '）' + tag + th, cloud: isCloud, ctx: Number(m.context) || 32768 };
    });
    const localPick = String((cfg.local && cfg.local.model) || cfg.local_model || '').trim();
    let model: string | null = null;
    if (wantLocal && localPick && models.some((m: any) => m.id === localPick)) model = localPick;
    else if (!models.some((m: any) => m.id === cfg.model) && models.length) model = models[0].id;
    else if (cfg.model) model = cfg.model;
    const foot = scope.foot;   // 与 scopeOf 保持同一口径（一致性不变量），不在这另起一套文案
    return {
      api: ctx.proxyUrl,
      models,
      model,
      foot,
      isLlama,
      remote: isCloud,
      managed: true,
      scope,
    };
  }
  const models = ctx.localPreset.map((m: any) => ({ ...m }));
  let model: string | null = null;
  if (!models.some((m: any) => m.id === ctx.current)) model = models[0].id;
  return { api: ctx.localUrl, models, model, foot: scope.foot, isLlama, remote: scope.leaves, managed: false, scope };
}

/** 读配置失败时的兜底：无论如何都要能显示本地模型，否则下拉会一直挂在"云端"上。 */
export function fallbackPlan(ctx: { localUrl: string; localPreset: any[]; current: string }) {
  const models = ctx.localPreset.map((m: any) => ({ ...m }));
  return {
    api: ctx.localUrl,
    models,
    model: models.some((m: any) => m.id === ctx.current) ? null : ctx.localPreset[0].id,
    foot: '',
    isLlama: false,
    remote: false,
    managed: false,
    scope: { kind: 'local' as const, host: '', leaves: false, foot: '', mark: '⚡', srcLabel: '本地' },
  };
}

export type SaveHost = {
  form(): CloudFormData;
  confirm(msg: string): boolean;
  saveCfg(json: string): Promise<any>;
  apply(): Promise<any>;
  reload(): Promise<any>;
  msg(text: string, ok: boolean): void;
};

export async function save(host: SaveHost): Promise<void> {
  try {
    const f = host.form();
    if (f.enabled) {
      if (!/^https?:\/\//i.test(f.base_url || '')) {
        host.msg('接口地址要以 http:// 或 https:// 开头。可以直接粘贴完整地址，例如 https://api.deepseek.com/v1/chat/completions', false);
        return;
      }
      if (!f.api_key.trim()) {
        host.msg('云端已开启但 API Key 是空的。请粘贴该平台的 API Key（' + providerKeyFormat(f.base_url) + '）再保存。', false);
        return;
      }
      const w = keyHostWarn(f.base_url, f.api_key);
      if (w && !host.confirm(w + '\n\n仍要保存吗？（这样存下去，对话里大概率会报 401）')) return;
    }
    // 关闭云端不做任何校验：地址写歪了、Key 清空了，都必须能痛痛快快退出去
    const r = await host.saveCfg(JSON.stringify(f));
    if (!r.ok) {
      host.msg('保存失败：' + r.msg, false);
      return;
    }
    await host.apply();
    await host.reload();
    host.msg(
      (r.msg || '已保存') + (f.enabled ? ' · 实际请求：' + finalUrl(f.base_url) : ' · 请求已回到 127.0.0.1:11434'),
      true
    );
    stats.saves++;
  } catch (e) {
    host.msg('保存失败：' + e, false);
  }
}

/** 开关本身就该有用：点一下立刻写盘生效，不用再找「保存并应用」。 */
export async function toggle(host: SaveHost & { enabled(): boolean; base(): string; key(): string }): Promise<void> {
  const want = !host.enabled();
  if (want) {
    const base = host.base().trim();
    if (!/^https?:\/\//i.test(base)) {
      host.msg('先把接口地址填对（http:// 或 https:// 开头），或者从上面的「快速选渠道」里挑一个免费平台。', false);
      return;
    }
    if (!host.key().trim()) {
      host.msg('开启前先填 API Key（' + providerKeyFormat(base) + '）。也可以先从上面的「快速选渠道」里挑一个免费平台。', false);
      return;
    }
  }
  try {
    const f = host.form();
    (f as any).enabled = want;
    const r = await host.saveCfg(JSON.stringify(f));
    if (!r.ok) {
      host.msg('切换失败：' + r.msg, false);
      return;
    }
    await host.apply();
    await host.reload();
    host.msg(want ? '已开启云端：请求会发到 ' + finalUrl(host.base()) : '已回到纯本地：请求走 127.0.0.1:11434，云端地址和 Key 都还留着', true);
    stats.toggles++;
  } catch (e) {
    host.msg('切换失败：' + e, false);
  }
}

/** 点一下立刻回本地：不保存、不校验、不等测试。 */
export async function goLocal(host: { saveCfg(json: string): Promise<any>; apply(): Promise<any>; reload(): Promise<any>; msg(t: string, ok: boolean): void }): Promise<void> {
  try {
    await host.saveCfg(JSON.stringify({ enabled: false, mode: 'local' }));
    await host.apply();
    await host.reload();
    host.msg('已切到本地模型：云端地址和 Key 都保留着，随时能切回。', true);
  } catch (e) {
    host.msg('切换失败：' + e, false);
  }
}

export async function test(host: { run(): Promise<any>; msg(t: string, ok: boolean): void }): Promise<void> {
  host.msg('正在测试…', true);
  try {
    const r = await host.run();
    host.msg(r.ok ? '✅ 通了 · ' + (r.model || '') + ' 回复：' + (r.reply || '(空)') : '❌ ' + r.msg, !!r.ok);
  } catch (e) {
    host.msg('测试失败：' + e, false);
  }
}

export type FetchHost = {
  base(): string;
  key(): string;
  rows(): Row[];
  setRows(rows: Row[]): void;
  render(): void;
  msg(t: string, ok: boolean): void;
  fetchJson(url: string): Promise<any>;
  apiFetch(base: string, key: string): Promise<any>;
  freeIds: Record<string, any>;
};

/** 拉取厂商模型清单：先问本机代理 11435，代理没起就直接问厂商。 */
export async function fetchModels(host: FetchHost): Promise<void> {
  const base = host.base().trim();
  const key = host.key().trim();
  if (!/^https?:\/\//i.test(base)) {
    host.msg('先填好接口地址，再点「拉取这个 Key 能用的模型」。', false);
    return;
  }
  host.msg('正在拉取模型清单…', true);
  try {
    let r: any = null;
    try {
      r = await host.fetchJson(
        'http://127.0.0.1:11435/_models?base=' + encodeURIComponent(base) + '&key=' + encodeURIComponent(key)
      );
    } catch (e) {
      r = null;
    }
    if (!r || !r.ok) r = await host.apiFetch(base, key);
    if (!r || !r.ok) {
      host.msg('拉取失败：' + (r && r.msg ? r.msg : '未知错误'), false);
      return;
    }
    const list: string[] = r.models || [];
    if (!list.length) {
      host.msg('厂商返回了空清单。', false);
      return;
    }
    const merged = mergeFetched(host.rows(), list, r.free || [], r.hints || {}, host.freeIds);
    host.setRows(merged.rows);
    host.render();
    stats.fetches++;
    host.msg(
      '拉到 ' + list.length + ' 个模型：' + list.slice(0, 8).join('、') + (list.length > 8 ? ' 等' : '') + '。' +
        '已按名字先填好上下文和输出上限；能力标的是经验值，' +
        '点每张卡片的「⚡ 探测能力」实测一次再保存最稳。',
      true
    );
  } catch (e) {
    host.msg('拉取失败：' + e, false);
  }
}

export function legacyOn(): boolean {
  try {
    if ((window as any).__DFY_LEGACY_CLOUD) return true;
    return localStorage.getItem('dfy_cloud_legacy') === '1';
  } catch (e) {
    return false;
  }
}

// ---- 云端模型卡片渲染（原 legacy renderCloudModelRows，194 行 DOM）----
//
// 边界照旧：这里只造 DOM，数据源 / 重渲染 / 探测入口全部由 host 注入，
// 所以同一份 rows 能被老函数和新函数各渲染一次做逐字比对。

export type RowsHost = {
  box(): HTMLElement | null;
  rows(): Row[];
  free: Record<string, { note?: string }>;
  probe(i: number): void;
  rerender(): void;
  esc(s: any): string;
};

export function renderRows(host: RowsHost): void {
  stats.renders++;
  const box = host.box();
  if (!box) return;
  box.innerHTML = '';
  const rows = host.rows();
  if (!rows.length) {
    const d = document.createElement('div');
    d.style.cssText = 'font-size:12px;color:var(--text2);padding:6px 2px';
    d.textContent = '还没有模型。点上面的「拉取这个 Key 能用的模型」自动获取，或手动加一个。';
    box.appendChild(d);
    return;
  }
  rows.forEach(function (m, i) {
    const card = document.createElement('div');
    card.className = 'cm-card';
    if (m.probe && m.probe.ok && m.probe.flash) card.classList.add('flash');

    /* ---- 第一行：id + 徽标 + 探测/删除 ---- */
    const top = document.createElement('div');
    top.className = 'cm-top';
    const inp = document.createElement('input');
    inp.className = 'cm-id';
    inp.type = 'text';
    inp.value = m.id;
    inp.placeholder = '模型 id，如 glm-4.7-flash / deepseek-chat';
    inp.oninput = function () {
      // 换了 id，旧的实测结论就不属于这个模型了，当场作废
      if (m.probe && m.probe.model !== inp.value.trim()) {
        m.probe = null;
        const b = card.querySelector('.cm-tag.probed, .cm-tag.fail');
        if (b) b.remove();
      }
      m.id = inp.value.trim();
    };
    top.appendChild(inp);

    // 归属标签：这一行属于本机后端还是外网服务商。清单里两种混着放，
    // 不标出来就只能靠模型名猜，猜错了就是一次 model not found。
    const rowScope = String((m as any).scope || '').toLowerCase();
    if (rowScope === 'local' || rowScope === 'cloud') {
      const st = document.createElement('span');
      st.className = 'cm-tag';
      st.textContent = rowScope === 'local' ? '本机' : '云端';
      st.title = rowScope === 'local'
        ? '关掉云端（走本机后端）时才出现在左侧下拉里'
        : '云端开启时才出现在左侧下拉里';
      top.appendChild(st);
    }

    const fr = host.free[m.id];
    if (fr) {
      const tag = document.createElement('span');
      tag.className = 'cm-tag free';
      tag.textContent = '免费';
      tag.title = fr.note || '';
      top.appendChild(tag);
    }
    if (m.probe) {
      const tag = document.createElement('span');
      tag.className = 'cm-tag ' + (m.probe.ok ? 'probed' : 'fail');
      const capTxt = [
        m.vision ? '看图 ✓' : '',
        m.thinking ? '思考 ✓' : '',
        m.probe.toolsUnknown ? '工具 ?' : m.tools ? '工具 ✓' : '',
      ]
        .filter(Boolean)
        .join(' · ');
      tag.textContent = m.probe.ok
        ? '实测' +
          (m.probe.latency ? ' ' + Math.round(m.probe.latency / 100) / 10 + 's' : '') +
          (capTxt ? '｜' + capTxt : '')
        : '实测失败';
      tag.title = m.probe.ok
        ? '探测于 ' + new Date(m.probe.ts || Date.now()).toLocaleString()
        : m.probe.msg || '探测失败';
      top.appendChild(tag);
    }

    const probe = document.createElement('button');
    probe.className = 'cm-mini';
    probe.textContent = '⚡ 探测能力';
    probe.onclick = function () {
      host.probe(i);
    };
    top.appendChild(probe);

    if (m.probe) {
      const info = document.createElement('button');
      info.className = 'cm-mini';
      info.textContent = '详情';
      info.onclick = function () {
        const d = card.querySelector('.cm-detail');
        if (d) d.classList.toggle('show');
      };
      top.appendChild(info);
    }

    const del = document.createElement('button');
    del.className = 'cm-mini del';
    del.textContent = '✕';
    del.title = '从清单里删掉这个模型';
    del.onclick = function () {
      host.rows().splice(i, 1);
      host.rerender();
    };
    top.appendChild(del);
    card.appendChild(top);

    /* ---- 第二行：别名 / 上下文窗口 / 单次输出上限 ---- */
    const fields = document.createElement('div');
    fields.className = 'cm-fields';
    const mkField = function (
      label: string,
      cls: string,
      val: any,
      ph: string,
      hint: string,
      on: (v: string) => void
    ) {
      const box2 = document.createElement('label');
      box2.className = 'cm-field';
      box2.appendChild(document.createTextNode(label));
      const x = document.createElement('input');
      x.className = cls;
      x.value = val === 0 || val == null ? '' : String(val);
      if (ph) x.placeholder = ph;
      if (cls === 'cm-num') {
        x.type = 'number';
        x.min = '0';
        x.step = '1024';
      }
      x.oninput = function () {
        on(x.value);
      };
      box2.appendChild(x);
      if (hint) {
        const h = document.createElement('span');
        h.textContent = hint;
        h.style.opacity = '.65';
        box2.appendChild(h);
      }
      return box2;
    };
    fields.appendChild(
      mkField('别名', 'cm-name', m.name, '可选，仅显示用', '', function (v) {
        m.name = v;
      })
    );
    fields.appendChild(
      mkField('上下文', 'cm-num', m.context, '自动', 'tok', function (v) {
        m.context = Number(v) || 0;
      })
    );
    fields.appendChild(
      mkField('输出上限', 'cm-num', m.max_tokens, '自动', 'tok', function (v) {
        m.max_tokens = Number(v) || 0;
      })
    );
    card.appendChild(fields);

    /* ---- 第三行：能力矩阵 ---- */
    const caps = document.createElement('div');
    caps.className = 'cm-caps';
    const mkCap = function (txt: string, key: 'vision' | 'thinking' | 'tools', title: string) {
      const l = document.createElement('label');
      l.title = title || '';
      const c = document.createElement('input');
      c.type = 'checkbox';
      c.checked = !!m[key];
      c.onchange = function () {
        m[key] = c.checked;
        // 手改过能力就等于覆盖了实测结论，徽标不该再显示"实测"
        if (m.probe) {
          m.probe = null;
          host.rerender();
        }
      };
      l.appendChild(c);
      l.appendChild(document.createTextNode(txt));
      return l;
    };
    caps.appendChild(mkCap('看图', 'vision', '支持图片输入（image part）'));
    caps.appendChild(mkCap('思考链', 'thinking', '会输出 reasoning_content，且需要更大的输出预算'));
    caps.appendChild(mkCap('工具调用', 'tools', '支持 tools / tool_choice，能回 tool_calls'));
    if (m.note) {
      const nt = document.createElement('span');
      nt.className = 'cm-note';
      nt.textContent = m.note;
      caps.appendChild(nt);
    }
    card.appendChild(caps);

    /* ---- 探测详情（默认收起） ---- */
    if (m.probe && m.probe.ok && m.probe.detail) {
      const d = document.createElement('div');
      d.className = 'cm-detail';
      const dd = m.probe.detail;
      d.innerHTML =
        '<b>文本</b>：' +
        host.esc(dd.text || '') +
        '<br>' +
        '<b>看图</b>：' +
        host.esc(dd.vision || '') +
        '<br>' +
        '<b>工具</b>：' +
        host.esc(dd.tools || '');
      card.appendChild(d);
    }
    box.appendChild(card);
  });
}

export function install() {
  (window as any).__dfyCloud = {
    normRow,
    finalUrl,
    providerKeyFormat,
    keyHostWarn,
    presetPick,
    form,
    mergeFetched,
    applyPlan,
    fallbackPlan,
    isLoopback,
    hostOf,
    scopeOf,
    save,
    toggle,
    goLocal,
    test,
    fetchModels,
    renderRows,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}