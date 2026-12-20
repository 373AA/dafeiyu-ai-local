// 工具授权弹窗（主对话后端 Agent / DSH 工作模式 / 前端 pump 共用）
//
// 后端在需要用户确认时调 window.__dfyToolAsk({kind:'request', ...})；
// 界面弹卡片后调 pywebview.api.tool_approve(id, 'allow'|'deny', remember)。
// 超时、取消、后端已处理都通过 kind:'resolved' 收掉弹窗；所有路径失败关闭。

type Risk = {
  dangerous?: boolean;
  level?: string;
  tags?: string[];
  labels?: string[];
  reasons?: string[];
};

export type ToolAskRequest = {
  id?: string;
  name?: string;
  label?: string;
  source?: string;
  args?: unknown;
  summary?: string;
  risk?: Risk;
  rule?: string;
  detail?: string;
  timeout_sec?: number;
  allow_remember?: boolean;
};

type Pending = {
  id: string;
  req: ToolAskRequest;
  local?: boolean;
  resolve?: (d: 'allow' | 'deny' | 'session') => void;
  remaining: number;
  timer?: number;
  tick?: number;
  busy?: boolean;
};

const queue: Pending[] = [];
let cur: Pending | null = null;
let mask: HTMLElement | null = null;
let builtFor = '';

function api(): any {
  return (window as any).pywebview?.api;
}

function esc(s: unknown): string {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function ensureSkin(): void {
  if (document.getElementById('dfyApprovalSkin')) return;
  const st = document.createElement('style');
  st.id = 'dfyApprovalSkin';
  st.textContent = [
    '.dfy-ap-mask{position:fixed;inset:0;z-index:99990;background:rgba(0,0,0,.52);display:flex;',
    '  align-items:center;justify-content:center;padding:20px;box-sizing:border-box;backdrop-filter:blur(2px)}',
    '.dfy-ap-card{width:min(560px,96vw);max-height:88vh;display:flex;flex-direction:column;',
    '  background:var(--card,#1f2126);color:var(--text,#eee);border:1px solid var(--border,#3a3d45);',
    '  border-radius:18px;box-shadow:0 24px 70px rgba(0,0,0,.45);overflow:hidden;font-family:inherit}',
    '.dfy-ap-card.danger{border-color:rgba(229,62,62,.55)}',
    '.dfy-ap-head{display:flex;align-items:flex-start;gap:10px;padding:18px 20px 10px}',
    '.dfy-ap-ico{flex:0 0 auto;font-size:20px;line-height:1.3}',
    '.dfy-ap-title{flex:1;min-width:0;font-size:15px;font-weight:650;line-height:1.45}',
    '.dfy-ap-sub{font-size:12px;font-weight:400;color:var(--text2,#9aa0aa);margin-top:3px}',
    '.dfy-ap-body{padding:0 20px 6px;overflow-y:auto;font-size:13px;line-height:1.65}',
    '.dfy-ap-line{margin:6px 0;color:var(--text,#eee);word-break:break-word}',
    '.dfy-ap-line b{font-weight:650}',
    '.dfy-ap-tags{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}',
    '.dfy-ap-tag{font-size:11px;padding:2px 8px;border-radius:999px;background:rgba(229,62,62,.14);',
    '  color:#f56565;border:1px solid rgba(229,62,62,.28)}',
    '.dfy-ap-tag.med{background:rgba(230,162,60,.14);color:#e6a23c;border-color:rgba(230,162,60,.3)}',
    '.dfy-ap-pre{margin:8px 0 4px;padding:10px 12px;border-radius:10px;background:var(--bg,#14151a);',
    '  border:1px solid var(--border,#33363d);font:12px/1.55 Consolas,ui-monospace,monospace;',
    '  white-space:pre-wrap;word-break:break-all;max-height:230px;overflow:auto;color:var(--text,#eee)}',
    '.dfy-ap-err{margin:8px 0 0;color:#f56565;font-size:12px}',
    '.dfy-ap-foot{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:12px 20px 18px}',
    '.dfy-ap-time{margin-right:auto;font-size:11.5px;color:var(--text2,#9aa0aa)}',
    '.dfy-ap-btn{border:1px solid var(--border,#3a3d45);background:var(--hover,#2a2d34);color:var(--text,#eee);',
    '  border-radius:10px;padding:8px 14px;font:inherit;font-size:12.5px;cursor:pointer;transition:opacity .15s}',
    '.dfy-ap-btn:hover{opacity:.88}',
    '.dfy-ap-btn:disabled{opacity:.45;cursor:default}',
    '.dfy-ap-btn.allow{background:#3b6ef6;border-color:#3b6ef6;color:#fff}',
    '.dfy-ap-btn.deny{background:transparent}',
    '.dfy-ap-btn.trust{background:rgba(59,110,246,.14);border-color:rgba(59,110,246,.35);color:#8fb0ff}',
  ].join('\n');
  document.head.appendChild(st);
}

function removeModal(): void {
  if (mask) {
    try {
      mask.remove();
    } catch {
      /* ignore */
    }
  }
  mask = null;
  builtFor = '';
}

function closeCur(): void {
  if (!cur) return;
  if (cur.timer) window.clearInterval(cur.timer);
  if (cur.tick) window.clearInterval(cur.tick);
  cur = null;
  removeModal();
  showNext();
}

function sourceName(s?: string): string {
  if (s === 'dsh') return '工作模式';
  if (s === 'agent') return '主对话';
  return '工具调用';
}

function labelFor(r: ToolAskRequest): string {
  return String(r.label && r.label !== r.name ? r.label + '（' + (r.name || '') + '）' : r.label || r.name || '工具');
}

function argsPreview(r: ToolAskRequest): string {
  try {
    if (typeof r.args === 'string') return r.args.slice(0, 4000);
    return JSON.stringify(r.args ?? {}, null, 2).slice(0, 4000);
  } catch {
    return String(r.args ?? '').slice(0, 4000);
  }
}

function showNext(): void {
  if (cur || !queue.length) return;
  cur = queue.shift() || null;
  if (!cur) return;
  render(cur);
}

function render(p: Pending): void {
  ensureSkin();
  removeModal();
  const r = p.req;
  const dangerous = !!(r.risk && r.risk.dangerous);
  const labels = (r.risk && (r.risk.labels || [])) || [];
  const reasons = (r.risk && r.risk.reasons) || [];
  mask = document.createElement('div');
  mask.className = 'dfy-ap-mask';
  mask.setAttribute('role', 'dialog');
  mask.setAttribute('aria-modal', 'true');
  const card = document.createElement('div');
  card.className = 'dfy-ap-card' + (dangerous ? ' danger' : '');
  const title = dangerous ? '危险操作需要你授权' : '工具操作需要你授权';
  const sub = sourceName(r.source) + ' · ' + labelFor(r);
  const argsText = argsPreview(r);
  const tagsHtml = labels
    .map((l) => '<span class="dfy-ap-tag' + (dangerous ? '' : ' med') + '">' + esc(l) + '</span>')
    .join('');
  const ruleTxt = r.detail || r.rule || '';
  card.innerHTML =
    '<div class="dfy-ap-head">' +
    '<div class="dfy-ap-ico">' + (dangerous ? '⚠️' : '🔐') + '</div>' +
    '<div class="dfy-ap-title">' + esc(title) + '<div class="dfy-ap-sub">' + esc(sub) + '</div></div>' +
    '</div>' +
    '<div class="dfy-ap-body">' +
    (r.summary ? '<div class="dfy-ap-line"><b>要做的事：</b>' + esc(r.summary) + '</div>' : '') +
    (tagsHtml ? '<div class="dfy-ap-tags">' + tagsHtml + '</div>' : '') +
    (reasons.length ? '<div class="dfy-ap-line"><b>风险：</b>' + esc(reasons.join('；')) + '</div>' : '') +
    (ruleTxt && !reasons.length ? '<div class="dfy-ap-line"><b>依据：</b>' + esc(ruleTxt) + '</div>' : '') +
    '<div class="dfy-ap-line" style="color:var(--text2,#9aa0aa);font-size:12px">工具：' + esc(labelFor(r)) + '</div>' +
    '<pre class="dfy-ap-pre"></pre>' +
    '<div class="dfy-ap-err" hidden></div>' +
    '</div>' +
    '<div class="dfy-ap-foot">' +
    '<span class="dfy-ap-time"></span>' +
    '<button class="dfy-ap-btn deny" data-act="deny">拒绝</button>' +
    (r.allow_remember !== false
      ? '<button class="dfy-ap-btn trust" data-act="session">本会话信任此工具</button>'
      : '') +
    '<button class="dfy-ap-btn allow" data-act="allow">仅本次允许</button>' +
    '</div>';
  (card.querySelector('.dfy-ap-pre') as HTMLElement).textContent = argsText || '（无参数）';
  mask.appendChild(card);
  document.body.appendChild(mask);
  builtFor = p.id;

  const denyBtn = card.querySelector('[data-act="deny"]') as HTMLButtonElement;
  const allowBtn = card.querySelector('[data-act="allow"]') as HTMLButtonElement;
  const trustBtn = card.querySelector('[data-act="session"]') as HTMLButtonElement | null;
  const errEl = card.querySelector('.dfy-ap-err') as HTMLElement;
  const timeEl = card.querySelector('.dfy-ap-time') as HTMLElement;

  const updateTime = () => {
    const n = Math.max(0, Math.ceil(p.remaining));
    timeEl.textContent = n > 0 ? `${n} 秒内不选将自动拒绝` : '已超时，正在拒绝…';
  };
  updateTime();
  p.timer = window.setInterval(() => {
    p.remaining -= 1;
    updateTime();
    if (p.remaining <= 0) {
      decide('deny', false);
    }
  }, 1000);

  const setBusy = (b: boolean) => {
    p.busy = b;
    denyBtn.disabled = b;
    allowBtn.disabled = b;
    if (trustBtn) trustBtn.disabled = b;
  };

  async function decide(act: 'allow' | 'deny' | 'session', remember: boolean): Promise<void> {
    if (!cur || cur.id !== p.id || p.busy) return;
    setBusy(true);
    if (p.local) {
      const res = act === 'session' ? 'session' : act === 'allow' ? 'allow' : 'deny';
      const fn = p.resolve;
      closeCur();
      if (fn) fn(res);
      return;
    }
    const dec = act === 'deny' ? 'deny' : 'allow';
    try {
      const a = api();
      if (!a || typeof a.tool_approve !== 'function') throw new Error('授权接口不可用（pywebview 未就绪）');
      const ret = await a.tool_approve(p.id, dec, remember && act === 'session');
      if (ret && ret.ok === false) throw new Error(ret.error || '授权失败');
      closeCur();
    } catch (e: any) {
      setBusy(false);
      errEl.hidden = false;
      errEl.textContent = '提交授权结果失败：' + ((e && e.message) || String(e));
    }
  }

  denyBtn.onclick = () => decide('deny', false);
  allowBtn.onclick = () => decide('allow', false);
  if (trustBtn) trustBtn.onclick = () => decide('session', true);
  window.setTimeout(() => {
    if (cur && cur.id === p.id) denyBtn.focus();
  }, 30);
}

function onKey(e: KeyboardEvent): void {
  if (!cur || e.key !== 'Escape') return;
  const deny = mask?.querySelector('[data-act="deny"]') as HTMLButtonElement | null;
  if (deny) deny.click();
}
document.addEventListener('keydown', onKey);

function enqueue(p: Pending): void {
  queue.push(p);
  showNext();
}

export function handleAsk(payload: any): void {
  if (!payload || typeof payload !== 'object') return;
  if (payload.kind === 'resolved') {
    const id = String(payload.id || '');
    // 从队列里移除（还没弹出来的）
    for (let i = queue.length - 1; i >= 0; i--) {
      if (queue[i].id === id) {
        const p = queue.splice(i, 1)[0];
        if (p.local && p.resolve) p.resolve('deny');
      }
    }
    if (cur && cur.id === id) closeCur();
    return;
  }
  if (!payload.id) return;
  const req = payload as ToolAskRequest;
  const tmo = Number(req.timeout_sec || 90);
  enqueue({ id: String(req.id), req, remaining: tmo });
}

/** 前端 pump / 其它本地路径也可调用：返回 'allow' | 'session' | 'deny' */
export function askLocal(req: ToolAskRequest): Promise<'allow' | 'deny' | 'session'> {
  return new Promise((resolve) => {
    const id = req.id || 'local_' + Date.now() + '_' + Math.random().toString(36).slice(2, 7);
    const tmo = Number(req.timeout_sec || 90);
    enqueue({ id, req: { ...req, id }, local: true, resolve, remaining: tmo });
  });
}

export function install(): void {
  const w = window as unknown as Record<string, any>;
  w.__dfyToolAsk = handleAsk;
  w.__dfyToolAskReady = true;
  w.__dfyToolApproval = {
    handle: handleAsk,
    ask: askLocal,
    pending: () => queue.length + (cur ? 1 : 0),
    version: '1.0.0',
  };
}