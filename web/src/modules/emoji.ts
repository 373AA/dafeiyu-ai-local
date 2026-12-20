/**
 * 表情面板（第一批迁出 legacy 的模块）。
 *
 * 迁移原则：DOM 一行不改、CSS 一行不改、行为一模一样，
 * 只把 window.pywebview.api 换成带超时/错误类型的 invoke，
 * 并让所有状态待在本模块里，出问题最多是这个面板打不开，不影响聊天。
 */

import { invoke } from '../bridge/api';
import { report } from '../core/errors';

interface StickerItem {
  id: number;
  name?: string;
  emotion?: string;
  use?: string;
}

interface BrowseResult {
  ok?: boolean;
  error?: string;
  total?: number;
  offset?: number;
  items?: StickerItem[];
  hasMore?: boolean;
}

interface LocalResult {
  ok?: boolean;
  error?: string;
  path?: string;
  thumb?: string;
  name?: string;
}

const EMJ = { on: false, emo: '', off: 0, total: 0, busy: false, loaded: false };

const queue: HTMLElement[] = [];
let running = 0;
let io: IntersectionObserver | null = null;
let debounceTimer: number | null = null;

const $ = (id: string): HTMLElement | null => document.getElementById(id);

function esc(s: unknown): string {
  const fn = (window as unknown as { esc?: (v: unknown) => string }).esc;
  if (typeof fn === 'function') return fn(s);
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

function fileUrl(p: string): string {
  return 'file:///' + String(p).replace(/\\/g, '/');
}

export function toggleEmojiPanel(force?: boolean): void {
  const p = $('emjPanel');
  if (!p) return;
  const want = force === undefined ? !EMJ.on : !!force;
  EMJ.on = want;
  p.classList.toggle('on', want);
  if (want) {
    void emjTabs();
    if (!EMJ.loaded) void emjLoad(true);
    const q = $('emjQ');
    if (q) window.setTimeout(() => q.focus(), 60);
  }
}

async function emjTabs(): Promise<void> {
  const box = $('emjTabs');
  if (!box) return;
  let list: string[] = [];
  try {
    const r = await invoke<string[]>('sticker_emotions', [], { timeout: 8000 });
    if (Array.isArray(r)) list = r;
  } catch (e) {
    report('emoji.tabs', String(e), '');
  }
  box.innerHTML = '';
  const mk = (label: string, val: string) => {
    const b = document.createElement('button');
    b.className = 'emj-tab' + (EMJ.emo === val ? ' on' : '');
    b.textContent = label;
    b.onclick = () => {
      EMJ.emo = val;
      void emjTabs();
      void emjLoad(true);
    };
    box.appendChild(b);
  };
  mk('全部', '');
  list.forEach((e) => mk(e, e));
}

export function emjDebounce(): void {
  if (debounceTimer !== null) window.clearTimeout(debounceTimer);
  debounceTimer = window.setTimeout(() => void emjLoad(true), 260);
}

export async function emjLoad(reset: boolean): Promise<void> {
  if (EMJ.busy) return;
  EMJ.busy = true;
  const grid = $('emjGrid');
  const info = $('emjInfo');
  if (reset) {
    EMJ.off = 0;
    EMJ.total = 0;
    EMJ.loaded = true;
    if (grid) grid.innerHTML = '';
    if (info) info.textContent = '读取中…';
  }
  const qv = (($('emjQ') as HTMLInputElement | null)?.value || '').trim();
  let r: BrowseResult | null = null;
  try {
    r = await invoke<BrowseResult>('sticker_browse', [EMJ.emo, qv, EMJ.off, 48], { timeout: 30_000 });
  } catch (e) {
    report('emoji.load', String(e), '');
  }
  EMJ.busy = false;
  if (!r || !r.ok) {
    if (info) info.textContent = '表情包插件没起来' + (r && r.error ? '：' + r.error : '');
    return;
  }
  EMJ.total = r.total || 0;
  EMJ.off = (r.offset || 0) + (r.items || []).length;
  emjAppend(r.items || []);
  if (info) info.textContent = EMJ.total ? '共 ' + EMJ.total + ' 张　已显示 ' + EMJ.off + ' 张' : '没找到这张，换个关键词试试';
  const more = $('emjMore');
  if (more) more.style.visibility = r.hasMore ? 'visible' : 'hidden';
}

export function emjMore(): void {
  void emjLoad(false);
}

function emjAppend(items: StickerItem[]): void {
  const grid = $('emjGrid');
  if (!grid) return;
  const frag = document.createDocumentFragment();
  items.forEach((it) => {
    const c = document.createElement('div');
    c.className = 'emj-cell';
    c.dataset.sid = String(it.id);
    c.title = (it.name || '') + (it.emotion ? ' · ' + it.emotion : '') + (it.use ? '\n' + it.use : '');
    c.innerHTML = '<span class="emj-ph">' + esc(it.name || '…') + '</span>';
    c.onclick = () => void emjSend(it.id, it.name);
    frag.appendChild(c);
  });
  grid.appendChild(frag);
  grid.querySelectorAll<HTMLElement>('.emj-cell').forEach((c) => {
    if (!c.dataset.seen) {
      c.dataset.seen = '1';
      emjObserve(c);
    }
  });
}

function emjObserve(cell: HTMLElement): void {
  if (!io) {
    const grid = $('emjGrid');
    io = new IntersectionObserver(
      (es) => {
        es.forEach((e) => {
          if (e.isIntersecting) {
            io?.unobserve(e.target);
            queue.push(e.target as HTMLElement);
            emjPump();
          }
        });
      },
      { root: grid, rootMargin: '300px' }
    );
  }
  io.observe(cell);
}

function emjPump(): void {
  while (running < 4 && queue.length) {
    const cell = queue.shift();
    if (!cell || !cell.isConnected) continue;
    running++;
    invoke<LocalResult>('sticker_local', [cell.dataset.sid], { timeout: 30_000 })
      .then((r) => {
        running--;
        if (r && r.ok && r.path && cell.isConnected) {
          const gifSrc = fileUrl(r.path);
          const tp = r.thumb || '';
          // 先秒显静态首帧，后台把原 gif 加载好再替换成会动的图
          if (tp) {
            const ph = document.createElement('img');
            ph.onerror = () => {
              ph.onerror = null;
              cell.innerHTML = '<span class="emj-ph">' + esc(r.name || '表情') + '</span>';
            };
            ph.src = fileUrl(tp);
            cell.innerHTML = '';
            cell.appendChild(ph);
          }
          const live = new Image();
          live.onload = () => {
            if (cell.isConnected) {
              cell.innerHTML = '';
              cell.appendChild(live);
            }
          };
          live.onerror = () => {};
          live.src = gifSrc;
        }
        emjPump();
      })
      .catch(() => {
        running--;
        emjPump();
      });
  }
}

async function emjSend(id: number, name?: string): Promise<void> {
  const state = (window as unknown as { __dfy?: { busy?: boolean; send?: () => void } }).__dfy;
  if (state?.busy) {
    window.alert('等这条回复说完再发～');
    return;
  }
  toggleEmojiPanel(false);
  let r: LocalResult | null = null;
  try {
    r = await invoke<LocalResult>('sticker_local', [id], { timeout: 30_000 });
  } catch (e) {
    report('emoji.send', String(e), '');
  }
  if (!r || !r.ok || !r.path) {
    window.alert('这张图取不到：' + (r?.error || '网络或索引问题'));
    return;
  }
  (window as unknown as { _pendSticker: { src: string; name: string } | null })._pendSticker = {
    src: fileUrl(r.path),
    name: name || ''
  };
  if (typeof state?.send === 'function') state.send();
}

export function initEmoji(): void {
  const w = window as unknown as Record<string, unknown>;
  // legacy 里的 var _pendSticker 声明要删掉，这里补上同名全局，send() 才读得到
  if (w._pendSticker === undefined) w._pendSticker = null;

  w.toggleEmojiPanel = toggleEmojiPanel;
  w.emjDebounce = emjDebounce;
  w.emjLoad = emjLoad;
  w.emjMore = emjMore;

  // 点面板外自动收起
  document.addEventListener(
    'click',
    (e) => {
      if (!EMJ.on) return;
      const p = $('emjPanel');
      const b = $('emjBtn');
      const t = e.target as Node;
      if ((p && p.contains(t)) || (b && b.contains(t))) return;
      toggleEmojiPanel(false);
    },
    true
  );

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && EMJ.on) toggleEmojiPanel(false);
  });

  // 滚到底自动续一页
  const g = $('emjGrid');
  if (g) {
    g.addEventListener('scroll', () => {
      if (!EMJ.on || EMJ.busy) return;
      const more = $('emjMore');
      if (more && more.style.visibility === 'hidden') return;
      if (g.scrollTop + g.clientHeight >= g.scrollHeight - 180) void emjLoad(false);
    });
  }
}