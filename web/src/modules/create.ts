// AI 创作（第 127 块）：豆包式一级入口的第三项 —— 说一句话出图。
//
// 引擎在后端 dfy_create.py（百炼万相，和聊天模型同一把 key），作品落 <DATA>/create。
// 这里只管界面：写描述、挑比例/精细度/张数、等结果、看历史。
// 出一次图要 10~20 秒，所以按钮要锁住、计时器要转，别让人以为卡死了。

export const stats = { opens: 0, gens: 0, errors: 0, views: 0 };

let busy = false;
let ratio = '1:1';
let model = 'turbo';
let lastPrompt = '';
let lastNames: string[] = [];
let timer: any = 0;
let t0 = 0;

function api(): any {
  return (window as any).pywebview?.api || {};
}

async function call(name: string, ...args: any[]): Promise<any> {
  const a = api();
  const f = a[name];
  if (typeof f !== 'function') return { ok: false, error: '接口不在：' + name };
  try {
    return await f.apply(a, args);
  } catch (e: any) {
    return { ok: false, error: String((e && e.message) || e) };
  }
}

function byId(id: string): HTMLElement | null {
  return document.getElementById(id);
}

function esc(s: any): string {
  return String(s == null ? '' : s).replace(/[&<>"]/g, (c) =>
    c === '&' ? '&amp;' : c === '<' ? '&lt;' : c === '>' ? '&gt;' : '&quot;');
}

function tip(s: string, bad = false): void {
  const el = byId('crtTip');
  if (!el) return;
  el.textContent = s;
  el.style.color = bad ? '#ff9b9b' : '#8b98ab';
}

function ensureSkin(): void {
  if (byId('crtSkin')) return;
  const st = document.createElement('style');
  st.id = 'crtSkin';
  st.textContent = [
    '#crtBox{display:none;position:fixed;inset:0;z-index:9997;background:rgba(0,0,0,.6);align-items:center;justify-content:center}',
    '#crtBox.on{display:flex}',
    '.crt-win{width:min(1120px,94vw);height:min(780px,90vh);display:flex;flex-direction:column;background:#0b0e13;',
    '  border:1px solid rgba(255,255,255,.1);border-radius:14px;overflow:hidden;box-shadow:0 24px 80px rgba(0,0,0,.6)}',
    '.crt-head{display:flex;align-items:center;gap:12px;padding:14px 18px;border-bottom:1px solid rgba(255,255,255,.07);flex:0 0 auto}',
    '.crt-title{font-size:15.5px;font-weight:650;color:#eaf1fa}',
    '.crt-sub{font-size:11.5px;color:#8b98ab;margin-top:3px;max-width:620px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.crt-hact{margin-left:auto;display:flex;gap:7px}',
    '.crt-body{flex:1;display:flex;min-height:0}',
    '.crt-form{width:330px;flex:0 0 330px;border-right:1px solid rgba(255,255,255,.07);padding:16px 16px 12px;display:flex;flex-direction:column;gap:10px;overflow:auto}',
    '.crt-lb{font-size:11.5px;color:#8b98ab}',
    '.crt-ta{width:100%;height:132px;resize:none;border-radius:10px;border:1px solid rgba(255,255,255,.12);',
    '  background:#10151c;color:#dbe6f5;padding:10px 12px;font-size:13px;line-height:1.6;font-family:inherit;outline:none}',
    '.crt-ta:focus{border-color:rgba(76,154,255,.55)}',
    '.crt-seg{display:flex;gap:6px;flex-wrap:wrap}',
    '.crt-chip{padding:6px 11px;border-radius:8px;border:1px solid rgba(255,255,255,.13);background:#10151c;',
    '  color:#b9c7db;font-size:12px;cursor:pointer;font-family:inherit}',
    '.crt-chip:hover{background:#151c26}',
    '.crt-chip.on{background:rgba(76,154,255,.18);border-color:rgba(76,154,255,.6);color:#dceaff}',
    '.crt-sel{height:32px;border-radius:8px;border:1px solid rgba(255,255,255,.13);background:#10151c;color:#dbe6f5;',
    '  font-size:12.5px;font-family:inherit;padding:0 8px;outline:none}',
    '.crt-go{margin-top:auto;height:40px;border-radius:10px;border:0;background:#2f6fed;color:#fff;font-size:13.5px;',
    '  font-weight:600;cursor:pointer;font-family:inherit}',
    '.crt-go:hover{background:#3b7bf5}',
    '.crt-go:disabled{background:#24354f;color:#7f93ad;cursor:default}',
    '.crt-tip{font-size:11.5px;color:#8b98ab;min-height:16px;line-height:1.5;max-height:60px;overflow:auto;word-break:break-word}',
    '.crt-out{flex:1;display:flex;flex-direction:column;min-width:0}',
    '.crt-canvas{flex:1;display:flex;align-items:center;justify-content:center;padding:16px;min-height:0;overflow:hidden}',
    '.crt-canvas img{max-width:100%;max-height:100%;border-radius:10px;box-shadow:0 8px 30px rgba(0,0,0,.5)}',
    '.crt-empty{color:#6d7b8d;font-size:12.5px;text-align:center;line-height:1.9}',
    '.crt-hist{flex:0 0 auto;display:flex;gap:8px;padding:10px 14px;border-top:1px solid rgba(255,255,255,.06);overflow-x:auto}',
    '.crt-th{width:64px;height:64px;flex:0 0 64px;border-radius:8px;overflow:hidden;border:1px solid rgba(255,255,255,.1);cursor:pointer}',
    '.crt-th img{width:100%;height:100%;object-fit:cover;display:block}',
    '.crt-th:hover{border-color:rgba(76,154,255,.6)}',
  ].join('');
  document.head.appendChild(st);

  const box = document.createElement('div');
  box.id = 'crtBox';
  box.innerHTML = [
    '<section class="crt-win">',
    '  <div class="crt-head">',
    '    <div style="min-width:0"><div class="crt-title">🎨 AI 创作</div>',
    '      <div class="crt-sub" id="crtSub">说一句话出图 · 百炼万相</div></div>',
    '    <div class="crt-hact">',
    '      <button class="hub-btn" id="crtOpenDir">打开文件夹</button>',
    '      <button class="hub-btn" id="crtRefresh">⟳ 刷新</button>',
    '      <button class="hub-btn hub-x" id="crtX">×</button>',
    '    </div>',
    '  </div>',
    '  <div class="crt-body">',
    '    <div class="crt-form">',
    '      <div class="crt-lb">想要什么画面</div>',
    '      <textarea class="crt-ta" id="crtPrompt" placeholder="例如：一只橘猫坐在窗台上，水彩风格，柔和光线"></textarea>',
    '      <div class="crt-lb">比例</div>',
    '      <div class="crt-seg" id="crtRatio"></div>',
    '      <div class="crt-lb">精细度</div>',
    '      <div class="crt-seg" id="crtModel"></div>',
    '      <div class="crt-lb">张数</div>',
    '      <select class="crt-sel" id="crtN"><option value="1">1 张</option><option value="2">2 张</option><option value="4">4 张</option></select>',
    '      <button class="crt-go" id="crtGo">生成图片</button>',
    '      <div class="crt-tip" id="crtTip">大约 10–20 秒出一张，别急着关</div>',
    '    </div>',
    '    <div class="crt-out">',
    '      <div class="crt-canvas" id="crtCanvas"><div class="crt-empty">左边写一句描述，点「生成图片」。<br>作品会自动存到本机创作目录。</div></div>',
    '      <div class="crt-hist" id="crtHist"></div>',
    '    </div>',
    '  </div>',
    '</section>',
  ].join('');
  document.body.appendChild(box);

  const ratios = [['1:1', '方图 1:1'], ['3:4', '竖图 3:4'], ['4:3', '横图 4:3'], ['16:9', '宽屏 16:9']];
  const models = [['turbo', '标准'], ['plus', '精绘']];
  const rBox = byId('crtRatio');
  if (rBox) rBox.innerHTML = ratios.map(([k, t]) => '<button class="crt-chip" data-k="' + k + '">' + t + '</button>').join('');
  const mBox = byId('crtModel');
  if (mBox) mBox.innerHTML = models.map(([k, t]) => '<button class="crt-chip" data-k="' + k + '">' + t + '</button>').join('');

  const paint = (): void => {
    rBox?.querySelectorAll('.crt-chip').forEach((c) => {
      c.classList.toggle('on', (c as HTMLElement).getAttribute('data-k') === ratio);
    });
    mBox?.querySelectorAll('.crt-chip').forEach((c) => {
      c.classList.toggle('on', (c as HTMLElement).getAttribute('data-k') === model);
    });
  };
  rBox?.addEventListener('click', (e) => {
    const k = (e.target as HTMLElement).getAttribute('data-k');
    if (k) { ratio = k; paint(); }
  });
  mBox?.addEventListener('click', (e) => {
    const k = (e.target as HTMLElement).getAttribute('data-k');
    if (k) { model = k; paint(); }
  });
  paint();

  box.addEventListener('click', (e) => {
    if (e.target === box) close();
  });
  byId('crtX')?.addEventListener('click', () => close());
  byId('crtOpenDir')?.addEventListener('click', () => { void call('create_open'); });
  byId('crtRefresh')?.addEventListener('click', () => { void refresh(); });
  byId('crtGo')?.addEventListener('click', () => { void gen(); });

  const ta = byId('crtPrompt') as HTMLTextAreaElement | null;
  ta?.addEventListener('keydown', (e) => {
    // Ctrl+Enter 直接出图，和豆包的手感一致
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      void gen();
    }
  });

  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const b = byId('crtBox');
    if (b && b.classList.contains('on')) {
      e.stopPropagation();
      close();
    }
  });
}

function showBig(b64: string): void {
  const c = byId('crtCanvas');
  if (!c) return;
  c.innerHTML = '<img src="data:image/jpeg;base64,' + b64 + '" alt="" />';
}

async function view(name: string): Promise<void> {
  stats.views++;
  tip('读取中…');
  const r = await call('create_image', name);
  if (!r || !r.ok) {
    tip('打不开：' + ((r && r.error) || '未知'));
    return;
  }
  showBig(r.b64);
  tip(name + (r.w ? ' · ' + r.w + '×' + r.h : ''));
}

async function refresh(): Promise<void> {
  const r = await call('create_list', 60);
  const info = await call('create_info');
  const sub = byId('crtSub');
  if (sub) {
    const dir = (r && r.dir) || (info && info.dir) || '';
    const n = r && r.total != null ? r.total : (info && info.count) || 0;
    sub.textContent = '说一句话出图 · 百炼万相 · 本机共 ' + n + ' 张';
    sub.title = dir;
  }
  const hist = byId('crtHist');
  if (!hist) return;
  const t = await call('create_thumbs', 14);
  const rows = (t && t.rows) || [];
  if (!rows.length) {
    hist.innerHTML = '';
    return;
  }
  hist.innerHTML = rows.map((x: any) =>
    '<div class="crt-th" data-n="' + esc(x.name) + '" title="' + esc(x.prompt || x.name) + '">' +
    '<img src="data:image/jpeg;base64,' + x.b64 + '" alt="" /></div>').join('');
  hist.querySelectorAll('.crt-th').forEach((el) => {
    el.addEventListener('click', () => {
      void view((el as HTMLElement).getAttribute('data-n') || '');
    });
  });
}

async function gen(): Promise<void> {
  if (busy) return;
  const ta = byId('crtPrompt') as HTMLTextAreaElement | null;
  const p = (ta?.value || '').trim();
  if (!p) {
    tip('先写一句你想要什么画面');
    ta?.focus();
    return;
  }
  const sel = byId('crtN') as HTMLSelectElement | null;
  const n = parseInt((sel && sel.value) || '1', 10) || 1;
  busy = true;
  stats.gens++;
  lastPrompt = p;
  const go = byId('crtGo') as HTMLButtonElement | null;
  if (go) { go.disabled = true; go.textContent = '生成中…'; }
  t0 = Date.now();
  tip('排队中…');
  clearInterval(timer);
  timer = setInterval(() => {
    const s = Math.round((Date.now() - t0) / 1000);
    tip('生成中… ' + s + ' 秒' + (s > 8 ? '（精绘会再慢一点）' : ''));
  }, 500);

  const r = await call('create_t2i', p, ratio, model, n);
  clearInterval(timer);
  timer = 0;
  busy = false;
  if (go) { go.disabled = false; go.textContent = '生成图片'; }

  if (!r || !r.ok) {
    stats.errors++;
    tip('没出图：' + ((r && r.error) || '未知原因'), true);
    return;
  }
  lastNames = (r.names as string[]) || [];
  tip('完成 · ' + Math.round((r.ms || 0) / 1000) + ' 秒 · ' + (r.size || '') + ' · 共 ' + lastNames.length + ' 张');
  await refresh();
  if (lastNames.length) await view(lastNames[0]);
}

export function open(): void {
  stats.opens++;
  ensureSkin();
  const b = byId('crtBox');
  if (b) b.classList.add('on');
  void refresh();
  const ta = byId('crtPrompt') as HTMLTextAreaElement | null;
  if (ta && !ta.value) setTimeout(() => ta.focus(), 60);
}

export function close(): void {
  const b = byId('crtBox');
  if (b) b.classList.remove('on');
  if (timer) { clearInterval(timer); timer = 0; }
}

export function install(): void {
  const w = window as any;
  w.createOpen = open;
  w.createClose = close;
  w.__dfyCreate = { open, close, refresh, gen, stats, version: '0.1.0' };
}