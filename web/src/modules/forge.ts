// DSH 框里"写插件"（forge）这一页：从 legacy-app.js 搬出来。
//
// 流程很直白：写一句需求 → 让本地模型生成一个插件 → 落盘。真正容易出错的是
// 每一步的提示文案和按钮状态（生成中要禁用、失败要把错误和半成品代码都摆出来、
// 保存成功要刷新插件列表）。这些以前散在四个函数里，现在收在一处，顺手能测。

/* eslint-disable @typescript-eslint/no-explicit-any */
type Any = any;

export type ForgeHost = {
  api: () => Any;
  /** 底部那行小提示 */
  tip: (s: string) => void;
  /** 保存成功后刷新插件列表（legacy 里的 hubLoad / _dfLoadInstalled） */
  onSaved: () => void;
};

export const stats = { opens: 0, gens: 0, saves: 0, contracts: 0, errors: 0 };

/** 当前这份代码：生成成功才有值，保存时用它 */
let code = '';

export function getCode(): string {
  return code;
}

export function open(): void {
  stats.opens++;
  const b = document.getElementById('forgeBox');
  if (b) b.style.display = 'flex';
  const t = document.getElementById('forgeDesc') as HTMLTextAreaElement | null;
  if (t && !t.value) {
    try {
      t.focus();
    } catch {
      /* 忽略 */
    }
  }
}

export function close(): void {
  const b = document.getElementById('forgeBox');
  if (b) b.style.display = 'none';
}

/** 让模型按一句需求写一个插件 */
export async function gen(host: ForgeHost): Promise<void> {
  const api = host.api();
  if (!api) {
    host.tip('接口还没就绪');
    return;
  }
  const descEl = document.getElementById('forgeDesc') as HTMLTextAreaElement | null;
  const d = (descEl && descEl.value ? descEl.value : '').trim();
  if (!d) {
    host.tip('先写一句你要什么插件');
    return;
  }
  const btn = document.getElementById('forgeGenBtn') as HTMLButtonElement | null;
  if (btn) btn.disabled = true;
  code = '';
  host.tip('大肥鱼在写…（本地模型跑一遍可能要几十秒）');
  const codeEl = document.getElementById('forgeCode');
  if (codeEl) codeEl.textContent = '（生成中…）';
  stats.gens++;
  try {
    const r = await api.plugin_forge_generate(d);
    if (!r || !r.ok) {
      stats.errors++;
      host.tip((r && r.error) || '生成失败');
      if (codeEl) codeEl.textContent = (r && (r.code || r.raw)) || '（这次没写出能编译的代码）';
      return;
    }
    code = r.code;
    if (codeEl) codeEl.textContent = r.code;
    host.tip('写好了：' + (r.name || r.id) + '（id: ' + r.id + '），先看一眼再保存');
    const sb = document.getElementById('forgeSaveBtn') as HTMLButtonElement | null;
    if (sb) sb.disabled = false;
  } catch (e: Any) {
    stats.errors++;
    host.tip('出错：' + e);
  } finally {
    if (btn) btn.disabled = false;
  }
}

/** 把生成的代码落盘成插件 */
export async function save(host: ForgeHost): Promise<void> {
  const api = host.api();
  if (!api) return;
  if (!code) {
    host.tip('还没有代码');
    return;
  }
  const sb = document.getElementById('forgeSaveBtn') as HTMLButtonElement | null;
  if (sb) sb.disabled = true;
  host.tip('落盘中…');
  try {
    const r = await api.plugin_forge_save(code);
    if (!r || !r.ok) {
      stats.errors++;
      host.tip((r && r.error) || '保存失败');
      if (sb) sb.disabled = false;
      return;
    }
    stats.saves++;
    host.tip((r.note || '已保存') + '（' + r.id + '）');
    host.onSaved();
  } catch (e: Any) {
    stats.errors++;
    host.tip('出错：' + e);
    if (sb) sb.disabled = false;
  }
}

/** 把"写插件必须遵守的契约"拉出来摆给人看 */
export async function contract(host: ForgeHost): Promise<void> {
  const api = host.api();
  if (!api) return;
  stats.contracts++;
  try {
    const r = await api.plugin_forge_prompt();
    const el = document.getElementById('forgeCode');
    if (el) el.textContent = (r && r.contract) || '';
    host.tip('这是它写插件必须遵守的规矩');
  } catch (e: Any) {
    stats.errors++;
    host.tip('出错：' + e);
  }
}

export function install(): void {
  const w = window as unknown as Record<string, any>;
  w.__dfyForge = {
    open,
    close,
    gen,
    save,
    contract,
    getCode,
    stats,
    legacyOn: () => {
      try {
        return w.__DFY_LEGACY_FORGE === true || localStorage.getItem('dfy_forge_legacy') === '1';
      } catch {
        return w.__DFY_LEGACY_FORGE === true;
      }
    }
  };
}