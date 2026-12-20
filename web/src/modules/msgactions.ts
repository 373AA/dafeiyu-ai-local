// 消息操作：复制 / 追问 / 删除（对齐豆包消息下方的小动作栏）。
// 不碰渲染模板本身：render.ts / work.ts 只调 actionsHtml(m) 把按钮拼进去，
// 点击后通过行上的 data-mi（消息在 msgs 数组里的下标）找回原消息，
// 再交给 legacy 暴露的 __dfyChatHost（msgs / chat / render / save）落盘。

type Any = any;

function host(): Any {
  return (window as any).__dfyChatHost;
}
function toast(msg: string): void {
  const f = (window as any).pgToast;
  if (typeof f === 'function') {
    try { f(msg); return; } catch { /* 走兜底 */ }
  }
  let t = document.getElementById('dfyActToast');
  if (!t) {
    t = document.createElement('div');
    t.id = 'dfyActToast';
    t.style.cssText = 'position:fixed;left:50%;bottom:34px;transform:translateX(-50%);background:rgba(38,38,46,.94);'
      + 'color:#fff;padding:9px 16px;border-radius:10px;font-size:13px;z-index:99999;pointer-events:none;transition:opacity .3s';
    document.body.appendChild(t);
  }
  t.textContent = msg;
  t.style.opacity = '1';
  clearTimeout((t as any)._t);
  (t as any)._t = setTimeout(() => { if (t) t.style.opacity = '0'; }, 2200);
}

/** 一条消息实际要复制/引用的纯文本：任务卡取最终回答，普通消息取原文。 */
export function msgText(m: Any): string {
  if (!m) return '';
  if (m.role === 'work') {
    const w = m.w || {};
    return String(w.answer || w.task || '').trim();
  }
  if (m.role === 'assistant' || m.role === 'user') return String(m.content || '').trim();
  return String(m.content || '').trim();
}

function rowOf(el: HTMLElement | null): HTMLElement | null {
  return el && typeof el.closest === 'function' ? (el.closest('.msg') as HTMLElement | null) : null;
}

function idxOf(el: HTMLElement | null): number {
  const row = rowOf(el);
  if (!row) return -1;
  const raw = row.getAttribute('data-mi');
  if (raw == null || raw === '') return -1;
  const n = parseInt(raw, 10);
  return isNaN(n) ? -1 : n;
}

function msgOf(el: HTMLElement | null): { idx: number; m: Any } | null {
  const H = host();
  const idx = idxOf(el);
  if (!H || !H.msgs || idx < 0 || idx >= H.msgs.length) return null;
  return { idx, m: H.msgs[idx] };
}

/** 消息动作栏 HTML。普通消息和任务卡共用。 */
export function actionsHtml(m: Any): string {
  if (!m || m.pending) return '';
  const text = msgText(m);
  if (!text) return '';
  const isU = m.role === 'user';
  let h = '<div class="msg-actions dfy-msg-actions">';
  h += '<button type="button" onclick="window.__dfyMsgAct.copy(this)" title="复制这条消息">⧉ 复制</button>';
  if (!isU) {
    // 朗读交给 voice.ts：按句完整读、可再点一次停止（任务卡读最终回答）
    h += '<button type="button" class="act-read" onclick="readMessage(this)" title="朗读这条回复（再点一次停止）">🔊 朗读</button>';
  }
  h += '<button type="button" onclick="window.__dfyMsgAct.followup(this)" title="引用这条消息继续追问">↳ 追问</button>';
  h += '<button type="button" class="act-del" onclick="window.__dfyMsgAct.del(this)" title="删除这条消息">🗑 删除</button>';
  h += '</div>';
  return h;
}

async function writeClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch { /* WebView 里可能被拒，走 execCommand 兜底 */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  } catch {
    return false;
  }
}

export async function copy(el: HTMLElement | null): Promise<void> {
  const hit = msgOf(el);
  if (!hit) return;
  const text = msgText(hit.m);
  if (!text) { toast('这条消息没有可复制的文字'); return; }
  const ok = await writeClipboard(text);
  toast(ok ? '已复制' : '复制失败，请手动选择文字');
}

let confirmEl: HTMLElement | null = null;
let confirmKey: ((e: KeyboardEvent) => void) | null = null;

function closeConfirm(): void {
  if (confirmEl) { confirmEl.remove(); confirmEl = null; }
  if (confirmKey) { document.removeEventListener('keydown', confirmKey); confirmKey = null; }
}

function confirmDelete(hit: { idx: number; m: Any }): void {
  closeConfirm();
  const text = msgText(hit.m).replace(/\s+/g, ' ').trim();
  const preview = text.length > 42 ? text.slice(0, 42) + '…' : text;
  const mask = document.createElement('div');
  mask.id = 'dfyConfirm';
  mask.className = 'dfy-confirm-mask';
  mask.innerHTML = ''
    + '<div class="dfy-confirm" role="dialog" aria-modal="true" aria-labelledby="dfyConfirmTitle">'
    + '  <div class="dfy-confirm-title" id="dfyConfirmTitle">删除这条消息？</div>'
    + '  <div class="dfy-confirm-desc">' + (preview ? '即将删除：「' + preview.replace(/[<>&]/g, (c) => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;' } as Any)[c]) + '」' : '这条消息会从当前对话中移除。') + '</div>'
    + '  <div class="dfy-confirm-note">删除后无法恢复。</div>'
    + '  <div class="dfy-confirm-actions">'
    + '    <button type="button" class="dfy-cancel">取消</button>'
    + '    <button type="button" class="dfy-ok">删除</button>'
    + '  </div>'
    + '</div>';
  const cancel = mask.querySelector('.dfy-cancel') as HTMLElement | null;
  const ok = mask.querySelector('.dfy-ok') as HTMLElement | null;
  if (cancel) cancel.onclick = closeConfirm;
  if (ok) ok.onclick = () => { closeConfirm(); doDelete(hit); };
  mask.addEventListener('mousedown', (e) => { if (e.target === mask) closeConfirm(); });
  confirmKey = (e: KeyboardEvent) => {
    if (e.key === 'Escape') closeConfirm();
  };
  document.addEventListener('keydown', confirmKey);
  document.body.appendChild(mask);
  confirmEl = mask;
  // 默认焦点放在「取消」上，误按回车不会直接删掉
  try { (cancel || ok)?.focus(); } catch { /* ignore */ }
}

export function del(el: HTMLElement | null): void {
  const hit = msgOf(el);
  if (!hit) return;
  const H = host();
  if (!H || !H.msgs) return;
  const m = hit.m;
  if (m && m.role === 'work' && m.w && m.w.state === 'run') {
    toast('任务还在运行，跑完再删这条记录');
    return;
  }
  if (m && m.role === 'work' && m.w && m.w.state === 'queue') {
    toast('排队中的任务请点卡片上的「取消排队」');
    return;
  }
  confirmDelete(hit);
}

function doDelete(hit: { idx: number; m: Any }): void {
  const H = host();
  if (!H || !H.msgs) return;
  if (hit.idx < 0 || hit.idx >= H.msgs.length || H.msgs[hit.idx] !== hit.m) return;
  H.msgs.splice(hit.idx, 1);
  // 先把删除写回会话对象，避免某些情况下 saveCurrentChat 提前返回把删除吞掉
  try {
    const chat = H.chat;
    if (chat) chat.msgs = JSON.parse(JSON.stringify(H.msgs));
  } catch { /* ignore */ }
  try { H.render(); } catch { /* ignore */ }
  try { H.save(); } catch { /* ignore */ }
  // 老前端可能没走到 save 的 renderList，兜底刷一下会话列表标题
  try {
    const rr = (window as any).renderList;
    if (typeof rr === 'function') rr();
  } catch { /* ignore */ }
  toast('已删除这条消息');
}

// —— 追问引用：输入框上方显示一条引用条，发送时自动把被引用消息带进上下文 ——
type Quote = { text: string; snippet: string; role: string };
let quote: Quote | null = null;

function ensureSkin(): void {
  if (document.getElementById('msgActSkin')) return;
  const st = document.createElement('style');
  st.id = 'msgActSkin';
  st.textContent = [
    // 消息动作栏：默认半透明常驻，鼠标移上去变清楚（豆包样式，不用猜哪里能点）
    '.dfy-msg-actions{opacity:.55!important;flex-wrap:wrap;align-items:center}',
    '.msg:hover .dfy-msg-actions,.msg:hover .dfy-msg-actions:hover,.dfy-msg-actions:hover{opacity:1!important}',
    '.dfy-msg-actions button{display:inline-flex;align-items:center;gap:3px;white-space:nowrap;line-height:1.4}',
    '.dfy-msg-actions button.act-del:hover{color:#e0525e;border-color:rgba(224,82,94,.45);background:rgba(224,82,94,.08)}',
    '.dfy-msg-actions button.act-read.reading,.msg-actions button.reading{color:var(--accent);border-color:var(--accent);background:var(--accent-light)}',
    '.msg.user-row .dfy-msg-actions{justify-content:flex-end}',
    '.work-card .dfy-msg-actions{font-size:11px}',
    // 追问引用条
    '.quote-bar{display:flex;align-items:center;gap:8px;max-width:800px;margin:0 auto 8px;padding:7px 10px;',
    '  border:1px solid var(--border);border-left:3px solid var(--accent);border-radius:10px;background:var(--card);',
    '  font-size:12px;line-height:1.5;color:var(--text2);box-shadow:var(--shadow)}',
    '.quote-bar .qb-label{flex:0 0 auto;color:var(--accent);font-weight:600}',
    '.quote-bar .qb-text{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.quote-bar .qb-x{flex:0 0 auto;border:0;background:transparent;color:var(--text2);cursor:pointer;font-size:13px;',
    '  line-height:1;padding:2px 4px;border-radius:5px;font-family:inherit}',
    '.quote-bar .qb-x:hover{background:var(--hover);color:var(--text)}',
    // 删除确认弹窗
    '.dfy-confirm-mask{position:fixed;inset:0;z-index:100002;background:rgba(0,0,0,.46);backdrop-filter:blur(2px);',
    '  display:flex;align-items:center;justify-content:center;padding:16px}',
    '.dfy-confirm{width:min(360px,calc(100vw - 32px));background:var(--card);color:var(--text);border:1px solid var(--border);',
    '  border-radius:16px;padding:18px 18px 14px;box-shadow:0 18px 50px rgba(0,0,0,.35);box-sizing:border-box}',
    '.dfy-confirm-title{font-size:15px;font-weight:650;line-height:1.5}',
    '.dfy-confirm-desc{margin-top:8px;font-size:13px;line-height:1.65;color:var(--text);word-break:break-word}',
    '.dfy-confirm-note{margin-top:4px;font-size:11.5px;line-height:1.5;color:var(--text2)}',
    '.dfy-confirm-actions{display:flex;justify-content:flex-end;gap:8px;margin-top:16px}',
    '.dfy-confirm-actions button{border:1px solid var(--border);border-radius:9px;padding:6px 16px;font-size:13px;',
    '  line-height:1.5;cursor:pointer;font-family:inherit}',
    '.dfy-confirm-actions .dfy-cancel{background:transparent;color:var(--text)}',
    '.dfy-confirm-actions .dfy-cancel:hover{background:var(--hover)}',
    '.dfy-confirm-actions .dfy-ok{background:#e0525e;border-color:#e0525e;color:#fff;font-weight:600}',
    '.dfy-confirm-actions .dfy-ok:hover{background:#d0404d;border-color:#d0404d}',
  ].join('\n');
  document.head.appendChild(st);
}

function renderQuoteBar(): void {
  ensureSkin();
  const old = document.getElementById('quoteBar');
  if (old) old.remove();
  if (!quote) return;
  const area = document.querySelector('.input-area');
  if (!area) return;
  const box = area.querySelector('.box');
  if (!box) return;
  const bar = document.createElement('div');
  bar.id = 'quoteBar';
  bar.className = 'quote-bar';
  const ico = document.createElement('span');
  ico.className = 'qb-label';
  ico.textContent = '↳ 追问引用';
  const txt = document.createElement('span');
  txt.className = 'qb-text';
  txt.textContent = quote.snippet;
  txt.title = quote.text.slice(0, 600);
  const x = document.createElement('button');
  x.type = 'button';
  x.className = 'qb-x';
  x.title = '取消引用';
  x.textContent = '✕';
  x.onclick = () => clearQuote();
  bar.appendChild(ico);
  bar.appendChild(txt);
  bar.appendChild(x);
  box.parentElement?.insertBefore(bar, box);
}

export function followup(el: HTMLElement | null): void {
  const hit = msgOf(el);
  if (!hit) return;
  const text = msgText(hit.m);
  if (!text) return;
  const clean = text.replace(/\s+/g, ' ').trim();
  // 带上整条会被塞进提示词，太长时截一段够模型接住语境
  const keep = text.length > 2000 ? text.slice(0, 2000) + '…' : text;
  quote = {
    text: keep,
    snippet: clean.length > 48 ? clean.slice(0, 48) + '…' : clean,
    role: String(hit.m.role || ''),
  };
  renderQuoteBar();
  const inp = document.getElementById('input') as HTMLTextAreaElement | null;
  if (inp) {
    inp.focus();
    try { inp.setSelectionRange(inp.value.length, inp.value.length); } catch { /* ignore */ }
  }
  toast('已引用，输入你的追问后发送');
}

export function clearQuote(): void {
  quote = null;
  const old = document.getElementById('quoteBar');
  if (old) old.remove();
}

export function peekQuote(): Quote | null {
  return quote ? { ...quote } : null;
}

/** 供 legacy send() 用：把引用内容拼到用户这一问前面。 */
export function withQuote(text: string): string {
  if (!quote || !text) return text;
  return '【引用上一条消息】\n' + quote.text + '\n\n【追问】\n' + text;
}

/** 切换会话时清掉引用，避免把上一个会话的消息带到新会话里。 */
export function resetQuote(): void {
  clearQuote();
}

export function install(): void {
  ensureSkin();
  (window as any).__dfyMsgAct = {
    actionsHtml, msgText,
    copy, del, followup,
    clearQuote, peekQuote, withQuote, resetQuote,
    version: '1.0.0',
  };
}