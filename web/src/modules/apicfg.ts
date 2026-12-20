/**
 * 检索与视觉 API（百炼那套）：改写的模型、向量的模型、截图转述的模型 + 一个 key。
 *
 * 为什么要单独一块：这三个能力以前各自读 search_config.json，key 写了两遍，
 * 换个源码目录就得重填。现在后端收到 <DFY_DATA_DIR>/api_config.json 一份，
 * 这里只负责「让用户在界面上填一次」。
 *
 * 页面 DOM 在 index.html 的 page-cloud 末尾（和模型接入放一起，都是接外部 API）。
 * 事件用 addEventListener 绑，不在 HTML 里写内联脚本。
 */

type ApiCfg = {
  provider?: string;
  base_url?: string;
  api_key?: string;
  text_model?: string;
  embed_model?: string;
  vision_model?: string;
  has_key?: boolean;
  path?: string;
  error?: string;
};

export const stats = { loads: 0, saves: 0, tests: 0, since: Date.now() };

function el<T extends HTMLElement>(id: string): T | null {
  return document.getElementById(id) as T | null;
}

function waitApi(timeoutMs = 8000): Promise<any> {
  return new Promise((resolve, reject) => {
    const t0 = Date.now();
    const tick = () => {
      const api = (window as any).pywebview?.api;
      if (api && typeof api.api_cfg_get === 'function') return resolve(api);
      if (Date.now() - t0 > timeoutMs) return reject(new Error('pywebview api 未就绪'));
      setTimeout(tick, 120);
    };
    tick();
  });
}

function fill(c: ApiCfg) {
  const base = el<HTMLInputElement>('retBase');
  const key = el<HTMLInputElement>('retKey');
  const tx = el<HTMLInputElement>('retTextModel');
  const em = el<HTMLInputElement>('retEmbedModel');
  const vi = el<HTMLInputElement>('retVisionModel');
  if (base) base.value = c.base_url || '';
  if (key) {
    // 不回显全文：把「sk-ws-…YFdQ（115 位）」放在 placeholder，输入框留空。
    key.value = '';
    key.placeholder = c.has_key ? String(c.api_key || '') + '（已存，留空即不改）' : '还没存 key，粘贴一个';
  }
  if (tx) tx.value = c.text_model || '';
  if (em) em.value = c.embed_model || '';
  if (vi) vi.value = c.vision_model || '';
  const msg = el('retMsg');
  if (msg) {
    msg.textContent = c.has_key
      ? '已存：' + (c.path || '')
      : '还没存 key。改写、语义重排、截图转述都会退化成「没有这个能力」，检索仍能跑。';
  }
}

export async function load(): Promise<void> {
  try {
    const api = await waitApi();
    const c: ApiCfg = await api.api_cfg_get();
    stats.loads++;
    fill(c || {});
  } catch (e) {
    const msg = el('retMsg');
    if (msg) msg.textContent = '读取配置失败：' + String((e as Error).message || e);
  }
}

export async function save(): Promise<void> {
  const msg = el('retMsg');
  const payload: ApiCfg = {
    base_url: el<HTMLInputElement>('retBase')?.value.trim() || '',
    api_key: el<HTMLInputElement>('retKey')?.value.trim() || '',
    text_model: el<HTMLInputElement>('retTextModel')?.value.trim() || '',
    embed_model: el<HTMLInputElement>('retEmbedModel')?.value.trim() || '',
    vision_model: el<HTMLInputElement>('retVisionModel')?.value.trim() || '',
  };
  try {
    const api = await waitApi();
    const r = await api.api_cfg_save(JSON.stringify(payload));
    stats.saves++;
    if (r && r.ok) {
      if (msg) msg.textContent = '已保存到 ' + ((r.cfg && r.cfg.path) || '用户数据目录') + '，立即生效，不用重启。';
      fill((r.cfg || {}) as ApiCfg);
    } else {
      if (msg) msg.textContent = '保存失败：' + ((r && r.msg) || '未知原因');
    }
  } catch (e) {
    if (msg) msg.textContent = '保存失败：' + String((e as Error).message || e);
  }
}

export async function test(): Promise<void> {
  const msg = el('retMsg');
  if (msg) msg.textContent = '正在问 /models…';
  try {
    const api = await waitApi();
    const r = await api.api_cfg_test();
    stats.tests++;
    if (!r || !r.ok) {
      if (msg) msg.textContent = '✗ ' + ((r && r.msg) || '测试失败');
      return;
    }
    const bad = Object.keys(r.models_ok || {}).filter((k) => !r.models_ok[k]);
    if (msg) {
      msg.textContent = bad.length
        ? '✓ key 可用（' + r.count + ' 个模型），但这几个没在清单里：' + bad.join('、')
        : '✓ key 可用，' + r.count + ' 个模型，改写 / 向量 / 看图用的三个都在。';
    }
  } catch (e) {
    if (msg) msg.textContent = '✗ 测试失败：' + String((e as Error).message || e);
  }
}

export function install() {
  (window as any).__dfyApiCfg = { load, save, test, stats, version: '0.1.0' };
  // HTML 里是 onclick="apiCfgSave()" 这种老写法，所以还得挂到 window 上
  (window as any).apiCfgLoad = load;
  (window as any).apiCfgSave = save;
  (window as any).apiCfgTest = test;

  const bind = () => {
    const b = el('retSaveBtn');
    const t = el('retTestBtn');
    if (b && !b.dataset.bound) {
      b.dataset.bound = '1';
      b.addEventListener('click', () => void save());
    }
    if (t && !t.dataset.bound) {
      t.dataset.bound = '1';
      t.addEventListener('click', () => void test());
    }
    // 第一次打开设置页时把已有配置填进去（页面还没显示也不影响，填的是隐藏 DOM）
    void load();
  };
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bind, { once: true });
  } else {
    bind();
  }
}