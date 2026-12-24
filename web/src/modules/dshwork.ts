// DSH 工作区：把 DSH（DeepSeek Harness）的 headless 内核接成大肥鱼的一个工作区。
//
// 内核在 E:\...\dafeiyu-ai-local\dsh_web（官方 npm 包，不动它），后端 dfy_dshwork.py
// 负责起进程、读 JSONL 事件流。这里只管界面：写任务、看它调用工具、看答案。
// 模型默认走 dsh-our-free-model 的免费车道，不吃百炼余额。

export const stats = { opens: 0, runs: 0, errors: 0, plugins: 0 };

let busy = false;
let jid = '';
let cursor = 0;
let timer: any = 0;
let t0 = 0;
let model = '';
let sid = '';
// 支线（第 132 块）：从某次历史任务开一条新会话，把那次任务的结论当背景带过去。
// 关键点是 sid 清空——内核按 session-id 续写，不清就是接着改原会话。
let branchCtx = '';
let parentSid = '';
let histRows: any[] = [];
let effort = 'high';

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
  const el = byId('dswTip');
  if (!el) return;
  el.textContent = s;
  el.style.color = bad ? '#ff9b9b' : '#8b98ab';
}

function ensureSkin(): void {
  if (byId('dswSkin')) return;
  const st = document.createElement('style');
  st.id = 'dswSkin';
  st.textContent = [
    // 融合进大肥鱼主界面：不是弹窗，是 header 下面的一整页
    '#dswBox{display:none;flex:1 1 auto;width:100%;min-height:0;flex-direction:column;background:#0b0e13}',
    '#dswBox.on{display:flex}',
    'body.dsw-on #msgs,body.dsw-on .input-area{display:none!important}',
    '.dsw-win{position:relative;flex:1;min-height:0;display:flex;flex-direction:column;background:transparent;',
    '  border:0;border-radius:0;overflow:hidden}',
    '.dsw-head{display:flex;align-items:center;gap:12px;padding:14px 18px;border-bottom:1px solid rgba(255,255,255,.07);flex:0 0 auto}',
    '.dsw-title{font-size:15.5px;font-weight:650;color:#eaf1fa}',
    '.dsw-sub{font-size:11.5px;color:#8b98ab;margin-top:3px;max-width:640px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.dsw-hact{margin-left:auto;display:flex;gap:7px}',
    '.dsw-body{flex:1;display:flex;min-height:0}',
    '.dsw-form{width:340px;flex:0 0 340px;border-right:1px solid rgba(255,255,255,.07);padding:16px;display:flex;flex-direction:column;gap:10px;min-height:0}',
    '.dsw-lb{font-size:11.5px;color:#8b98ab}',
    '.dsw-ta{width:100%;height:150px;resize:none;border-radius:10px;border:1px solid rgba(255,255,255,.12);',
    '  background:#10151c;color:#dbe6f5;padding:10px 12px;font-size:13px;line-height:1.6;font-family:inherit;outline:none}',
    '.dsw-ta:focus{border-color:rgba(76,154,255,.55)}',
    '.dsw-eff{display:flex;align-items:center;gap:8px}',
    '.dsw-eff .dsw-lb{flex:0 0 auto}',
    '.dsw-sel{flex:1 1 auto;min-width:0;height:30px;border-radius:8px;border:1px solid rgba(255,255,255,.12);',
    '  background:#10151c;color:#dbe6f5;font-size:12px;padding:0 8px;font-family:inherit;outline:none;cursor:pointer}',
    '.dsw-sel:focus{border-color:rgba(76,154,255,.55)}',
    '.dsw-sel:disabled{color:#6d7b8d;cursor:default}',
    '.dsw-go{height:40px;border-radius:10px;border:0;background:#2f6fed;color:#fff;font-size:13.5px;font-weight:600;cursor:pointer;font-family:inherit}',
    '.dsw-go:hover{background:#3b7bf5}',
    '.dsw-go:disabled{background:#24354f;color:#7f93ad;cursor:default}',
    '.dsw-go.stop{background:#8c2f3a}',
    '.dsw-tip{font-size:11.5px;color:#8b98ab;min-height:16px;line-height:1.5;word-break:break-word}',
    '.dsw-hist{flex:1;min-height:0;overflow:auto;border-top:1px solid rgba(255,255,255,.06);padding-top:8px;margin-top:4px}',
    '.dsw-hi{padding:7px 9px;border-radius:8px;cursor:pointer;font-size:12px;color:#a9b8cd;line-height:1.45;',
    '  display:flex;align-items:flex-start;gap:8px}',
    '.dsw-hi .tx{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;display:-webkit-box;',
    '  -webkit-line-clamp:2;-webkit-box-orient:vertical}',
    '.dsw-hi:hover{background:#151c26;color:#dbe6f5}',
    '.dsw-hi b{color:#7f93ad;font-weight:500;font-size:10.5px;margin-right:6px}',
    '.dsw-br{flex:0 0 auto;font-size:10.5px;color:#7ea4d8;padding:2px 7px;line-height:16px;border-radius:5px;',
    '  border:1px solid rgba(110,150,210,.32);cursor:pointer;user-select:none}',
    '.dsw-br:hover{background:rgba(76,154,255,.18);color:#a9c8f0}',
    '.dsw-out{flex:1;display:flex;flex-direction:column;min-width:0}',
    '.dsw-steps{flex:1;min-height:0;overflow:auto;padding:14px 18px;display:flex;flex-direction:column;gap:6px}',
    '.dsw-empty{color:#6d7b8d;font-size:12.5px;text-align:center;line-height:2;margin:auto}',
    '.dsw-step{font-size:12px;line-height:1.6;padding:6px 9px;border-radius:8px;background:#10151c;color:#b9c7db;word-break:break-all}',
    '.dsw-step.tool{background:rgba(76,154,255,.1);color:#9dc0f0;border:1px solid rgba(76,154,255,.22)}',
    '.dsw-step.err{background:rgba(200,80,90,.12);color:#f0a6ab;border:1px solid rgba(200,80,90,.28)}',
    '.dsw-ans{flex:0 0 auto;max-height:46%;overflow:auto;border-top:1px solid rgba(255,255,255,.08);padding:14px 18px;',
    '  font-size:13.5px;line-height:1.85;color:#e6eef9;white-space:pre-wrap;word-break:break-word;display:none}',
    '.dsw-ans.on{display:block}',
    '.dsw-ans.run{color:#8b98ab}',
    // 插件面板（覆盖在同一浮层里，不另开窗口）
    '.dsp-wrap{position:absolute;inset:0;display:none;background:rgba(6,9,13,.84);z-index:6;align-items:center;justify-content:center}',
    '.dsp-wrap.on{display:flex}',
    '.dsp-panel{width:min(760px,90%);max-height:84%;display:flex;flex-direction:column;background:#0e131a;',
    '  border:1px solid rgba(255,255,255,.12);border-radius:12px;overflow:hidden;box-shadow:0 20px 60px rgba(0,0,0,.6)}',
    '.dsp-head{display:flex;align-items:center;gap:10px;padding:13px 16px;border-bottom:1px solid rgba(255,255,255,.07)}',
    '.dsp-title{font-size:14px;font-weight:650;color:#eaf1fa}',
    '.dsp-sub{font-size:11px;color:#8b98ab;margin-top:2px}',
    '.dsp-list{flex:1;min-height:140px;overflow:auto;padding:10px 12px;display:flex;flex-direction:column;gap:6px}',
    '.dsp-row{display:flex;gap:10px;align-items:center;padding:9px 11px;border-radius:9px;background:#121821}',
    '.dsp-nm{font-size:12.5px;color:#dbe6f5;font-weight:600}',
    '.dsp-ds{font-size:11px;color:#8b98ab;margin-top:3px;line-height:1.5;max-height:34px;overflow:hidden}',
    '.dsp-bd{font-size:10px;padding:1px 6px;border-radius:5px;margin-left:6px;font-weight:500}',
    '.dsp-bd.on{background:rgba(80,200,140,.16);color:#7fd6a6}',
    '.dsp-bd.off{background:rgba(200,160,80,.16);color:#e0c07a}',
    '.dsp-del{margin-left:auto;flex:0 0 auto;font-size:11px;padding:5px 9px;border-radius:7px;',
    '  border:1px solid rgba(255,90,110,.35);background:transparent;color:#f0a6ab;cursor:pointer;font-family:inherit}',
    '.dsp-del:hover{background:rgba(255,90,110,.12)}',
    '.dsp-foot{padding:11px 14px;border-top:1px solid rgba(255,255,255,.07);display:flex;gap:8px;align-items:center;flex-wrap:wrap}',
    '.dsp-note{font-size:11px;color:#8b98ab;flex:1 1 100%;line-height:1.55}',
    '.dsp-note.bad{color:#ff9b9b}',
    '.dsp-path{flex:1 1 100%;height:31px;border-radius:8px;border:1px solid rgba(255,255,255,.13);background:#10151c;',
    '  color:#dbe6f5;font-size:12px;padding:0 10px;font-family:inherit;outline:none;margin-bottom:2px}',
    '.dsp-path:focus{border-color:rgba(76,154,255,.55)}',
  ].join('');
  document.head.appendChild(st);

  const box = document.createElement('div');
  box.id = 'dswBox';
  box.innerHTML = [
    '<section class="dsw-win">',
    '  <div class="dsw-head">',
    '    <div style="min-width:0"><div class="dsw-title">🎯 新工作任务</div>',
    '      <div class="dsw-sub" id="dswSub">独立工作区 · 本机内核 · 免费模型车道 · 产出在这里</div></div>',
    '    <div class="dsw-hact">',
    '      <button class="hub-btn" id="dswPlug">📦 插件</button>',
    '      <button class="hub-btn" id="dswOpenDir">打开目录</button>',
    '      <button class="hub-btn" id="dswNew">＋ 新会话</button>',
    '      <button class="hub-btn" id="dswX">← 回到对话</button>',
    '    </div>',
    '  </div>',
    '  <div class="dsw-body">',
    '    <div class="dsw-form">',
    '      <div class="dsw-lb">给它一个任务（能读文件、跑命令、查资料）</div>',
    '      <textarea class="dsw-ta" id="dswTask" placeholder="例如：看一下 G:\\dafeiyu\\data\\cron_jobs.json 里有几个任务"></textarea>',
    '      <div id="dswBranch" style="display:none;align-items:center;gap:8px;background:rgba(76,154,255,.12);',
    '        border:1px solid rgba(76,154,255,.35);border-radius:9px;padding:7px 10px;margin:0 0 8px;font-size:11.5px;color:#a9c8f5">',
    '        <span id="dswBranchTxt" style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"></span>',
    '        <span id="dswBranchX" style="cursor:pointer;color:#8b98ab;flex:0 0 auto">取消</span>',
    '      </div>',
    '      <div class="dsw-eff" id="dswEffWrap">',
    '        <span class="dsw-lb">思考强度</span>',
    '        <select class="dsw-sel" id="dswEffort">',
    '          <option value="off">关</option><option value="low">低</option>',
    '          <option value="high">高</option><option value="xhigh">极高</option>',
    '        </select>',
    '      </div>',
    '      <button class="dsw-go" id="dswGo">运行</button>',
    '      <div class="dsw-tip" id="dswTip">本机内核 · 无需 key · Ctrl+Enter 运行</div>',
    '      <div class="dsw-lb" style="margin-top:4px">最近跑过</div>',
    '      <div class="dsw-hist" id="dswHist"></div>',
    '    </div>',
    '    <div class="dsw-out">',
    '      <div class="dsw-steps" id="dswSteps"><div class="dsw-empty">左边写个任务，点「运行」。<br>它调用工具的每一步都会显示在这里。</div></div>',
    '      <div class="dsw-ans" id="dswAns"></div>',
    '    </div>',
    '  </div>',
    '  <div class="dsp-wrap" id="dspWrap">',
    '    <div class="dsp-panel">',
    '      <div class="dsp-head">',
    '        <div style="min-width:0"><div class="dsp-title">📦 工作区插件</div>',
    '          <div class="dsp-sub" id="dspSub">装进当前工作区，跑任务时自动挂载</div></div>',
    '        <div style="margin-left:auto"><button class="hub-btn hub-x" id="dspX">×</button></div>',
    '      </div>',
    '      <div class="dsp-list" id="dspList"></div>',
    '      <div class="dsp-foot">',
    '        <input class="dsp-path" id="dspPath" placeholder="或直接粘插件目录 / .tgz 路径" />',
    '        <button class="hub-btn" id="dspPathGo">按路径装</button>',
    '        <button class="hub-btn" id="dspFolder">＋ 选文件夹装</button>',
    '        <button class="hub-btn" id="dspFile">＋ 选 .tgz / .zip</button>',
    '        <button class="hub-btn" id="dspReload">⟳ 刷新</button>',
    '        <div class="dsp-note" id="dspNote">本机 pnpm 建不了软链，所以插件是「复制落地 + 写 bundle」装的；带 dsh.bundle 声明的包会自动挂载，下一次运行生效。</div>',
    '      </div>',
    '    </div>',
    '  </div>',
    '</section>',
  ].join('');
  // 插在消息区和输入框之间，占住 header 下面这一块；不再盖在整窗上
  const host = document.querySelector('.main');
  const inp = host ? host.querySelector('.input-area') : null;
  if (host && inp) host.insertBefore(box, inp);
  else document.body.appendChild(box);

  byId('dswX')?.addEventListener('click', () => close());
  byId('dswOpenDir')?.addEventListener('click', () => { void call('dshwork_open'); });
  byId('dswPlug')?.addEventListener('click', () => { void openPlugins(); });
  byId('dspX')?.addEventListener('click', () => closePlugins());
  byId('dspReload')?.addEventListener('click', () => { void renderPlugins(); });
  byId('dspFolder')?.addEventListener('click', () => { void installFolder(); });
  byId('dspFile')?.addEventListener('click', () => { void installFile(); });
  byId('dspPathGo')?.addEventListener('click', () => { void installPath(); });
  (byId('dspPath') as HTMLInputElement | null)?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); void installPath(); }
  });
  byId('dswNew')?.addEventListener('click', () => { reset(); });
  byId('dswGo')?.addEventListener('click', () => { void run(); });
  byId('dswBranchX')?.addEventListener('click', () => { cancelBranch(); });
  const efSel = byId('dswEffort') as HTMLSelectElement | null;
  efSel?.addEventListener('change', () => { void saveEffort(efSel.value); });

  const ta = byId('dswTask') as HTMLTextAreaElement | null;
  ta?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      void run();
    }
  });

  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const pw = byId('dspWrap');
    if (pw && pw.classList.contains('on')) {
      e.stopPropagation();
      closePlugins();
      return;
    }
    const b = byId('dswBox');
    if (b && b.classList.contains('on')) {
      e.stopPropagation();
      close();
    }
  });
}

// ---------------------------------------------------------------- 插件面板

function pluginNote(s: string, bad = false): void {
  const el = byId('dspNote');
  if (!el) return;
  el.textContent = s;
  el.className = bad ? 'dsp-note bad' : 'dsp-note';
}

function openPlugins(): void {
  const w = byId('dspWrap');
  if (w) w.classList.add('on');
  void renderPlugins();
}

function closePlugins(): void {
  const w = byId('dspWrap');
  if (w) w.classList.remove('on');
}

async function renderPlugins(): Promise<void> {
  const list = byId('dspList');
  if (!list) return;
  list.innerHTML = '<div style="color:#6d7b8d;font-size:12px;padding:10px">读取中…</div>';
  const r = await call('dshwork_plugins');
  const rows = (r && r.rows) || [];
  const sub = byId('dspSub');
  if (sub) {
    sub.textContent = 'profile ' + ((r && r.profile) || '?') + ' · 第三方插件 ' + rows.length + ' 个';
    sub.title = (r && r.dir) || '';
  }
  if (!rows.length) {
    list.innerHTML = '<div style="color:#6d7b8d;font-size:12px;padding:12px;line-height:1.9">' +
      '还没有第三方插件。<br>点下面「选文件夹装」，挑一个插件目录（里面要有 package.json）。<br>' +
      '带 <code>dsh.bundle</code> 声明的包会自动挂进 profile，下次运行就生效。</div>';
    return;
  }
  list.innerHTML = rows.map((x: any) => {
    const bd = x.mounted
      ? '<span class="dsp-bd on">已挂载</span>'
      : '<span class="dsp-bd off">未挂载</span>';
    const ver = x.version ? ' <span style="color:#7f93ad;font-weight:400">v' + esc(x.version) + '</span>' : '';
    return '<div class="dsp-row"><div style="min-width:0">' +
      '<div class="dsp-nm">' + esc(x.name) + ver + bd + '</div>' +
      (x.desc ? '<div class="dsp-ds">' + esc(x.desc) + '</div>' : '') +
      '</div><button class="dsp-del" data-n="' + esc(x.name) + '">卸载</button></div>';
  }).join('');
  list.querySelectorAll('.dsp-del').forEach((el) => {
    el.addEventListener('click', () => { void uninstall((el as HTMLElement).getAttribute('data-n') || ''); });
  });
}

async function installFolder(): Promise<void> {
  pluginNote('选一个插件目录…（会弹系统窗口）');
  const r = await call('dshwork_install_folder');
  if (!r || !r.ok) {
    pluginNote('没装上：' + ((r && r.error) || '未知原因'), true);
    return;
  }
  stats.plugins++;
  pluginNote('装好了：' + r.name + (r.version ? ' v' + r.version : '') +
    (r.mounted ? ' · 已挂载，下次运行生效' : ' · ' + (r.note || '未挂载')));
  await renderPlugins();
}

async function installFile(): Promise<void> {
  pluginNote('选一个 .tgz / .zip…（会弹系统窗口）');
  const r = await call('dshwork_install_file');
  if (!r || !r.ok) {
    pluginNote('没装上：' + ((r && r.error) || '未知原因'), true);
    return;
  }
  stats.plugins++;
  pluginNote('装好了：' + r.name + (r.version ? ' v' + r.version : '') +
    (r.mounted ? ' · 已挂载，下次运行生效' : ' · ' + (r.note || '未挂载')));
  await renderPlugins();
}

async function installPath(): Promise<void> {
  const inp = byId('dspPath') as HTMLInputElement | null;
  const p = (inp?.value || '').trim();
  if (!p) {
    pluginNote('先把插件目录或 .tgz 的路径粘进来', true);
    inp?.focus();
    return;
  }
  pluginNote('装 ' + p + ' …');
  const r = await call('dshwork_install_path', p);
  if (!r || !r.ok) {
    pluginNote('没装上：' + ((r && r.error) || '未知原因'), true);
    return;
  }
  stats.plugins++;
  pluginNote('装好了：' + r.name + (r.version ? ' v' + r.version : '') +
    (r.mounted ? ' · 已挂载，下次运行生效' : ' · ' + (r.note || '未挂载')));
  if (inp) inp.value = '';
  await renderPlugins();
}

async function uninstall(name: string): Promise<void> {
  pluginNote('正在卸载 ' + name + '…');
  const r = await call('dshwork_uninstall', name);
  if (!r || !r.ok) {
    pluginNote('卸载失败：' + ((r && r.error) || '未知原因'), true);
    return;
  }
  pluginNote('已卸载 ' + name + '（目录进回收站了，要找回可以去回收站）');
  await renderPlugins();
}

function stepDom(kind: string, text: string): string {
  const cls = kind === 'tool' ? 'dsw-step tool' : kind === 'err' ? 'dsw-step err' : 'dsw-step';
  const icon = kind === 'tool' ? '🔧 ' : kind === 'err' ? '⚠ ' : '';
  return '<div class="' + cls + '">' + icon + esc(text) + '</div>';
}

// 思考强度（推理强度）：只对工作区本地档（Basalt）生效，手动选档，默认 高。
const EFFORT_NAMES: Record<string, string> = { off: '关', low: '低', high: '高', xhigh: '极高' };

async function loadEffort(): Promise<void> {
  const sel = byId('dswEffort') as HTMLSelectElement | null;
  if (!sel) return;
  const r = await call('dshwork_effort_get');
  if (r && r.ok && r.level) {
    effort = String(r.level);
    const lv = Array.isArray(r.levels) ? r.levels : [];
    const opts = lv.map((x: any) => '<option value="' + esc(x.id) + '">' + esc(x.label) + '</option>').join('');
    if (opts && sel.dataset.opts !== opts) { sel.innerHTML = opts; sel.dataset.opts = opts; }
    sel.value = effort;
  }
}

async function saveEffort(lv: string): Promise<void> {
  effort = lv;
  const r = await call('dshwork_effort_set', lv);
  if (r && r.ok) tip('思考强度：' + (EFFORT_NAMES[lv] || lv) + ' · 下一次任务生效');
  else tip('没改成功：' + ((r && r.error) || '未知'), true);
}

function reset(): void {
  if (timer) { clearInterval(timer); timer = 0; }
  jid = '';
  cursor = 0;
  sid = '';
  branchCtx = '';
  parentSid = '';
  branchBanner(false);
  busy = false;
  const st = byId('dswSteps');
  if (st) st.innerHTML = '<div class="dsw-empty">左边写个任务，点「运行」。<br>它调用工具的每一步都会显示在这里。</div>';
  const an = byId('dswAns');
  if (an) { an.className = 'dsw-ans'; an.textContent = ''; }
  const go = byId('dswGo') as HTMLButtonElement | null;
  if (go) { go.disabled = false; go.textContent = '运行'; go.classList.remove('stop'); }
  tip('新会话 · 上下文已清空');
}

async function refreshHead(): Promise<void> {
  const r = await call('dshwork_info');
  const sub = byId('dswSub');
  if (!sub) return;
  model = (r && r.model) || '';
  const ok = r && r.ok && r.engine;
  sub.textContent = (ok ? '本机内核' : '内核不可用') +
    (model ? ' · ' + model : '') + ' · 免 key';
  sub.title = (r && r.dir) || '';
  // 思考强度只对本地档（basalt）生效；云端档由云端模型决定，下拉置灰免得误导
  const local = !r || !r.provider || r.provider === 'basalt';
  const sel = byId('dswEffort') as HTMLSelectElement | null;
  if (sel) {
    sel.disabled = !local;
    sel.title = local ? '工作区本地模型的思考强度（默认 高）；切换后下一次任务生效'
      : '仅本地档生效（当前是云端档）';
  }
}

// ---- 支线（第 132 块）----
function branchBanner(show: boolean, text = ''): void {
  const b = byId('dswBranch');
  if (!b) return;
  b.style.display = show ? 'flex' : 'none';
  const t = byId('dswBranchTxt');
  if (t) t.textContent = text;
}

/** 从某次历史任务开一条支线：结论当背景带走，sid 清空，原会话一个字不动。 */
function setBranch(parent: any): void {
  const raw = String((parent && parent.task) || '').replace(/\s+/g, ' ').slice(0, 400);
  if (!raw) return;
  const ans = String((parent && parent.answer) || '').replace(/\s+/g, ' ').slice(0, 900);
  branchCtx = '【支线背景】下面这个任务，本工作区之前已经做过一次，只作为背景参考，不要重复执行。\n'
    + '原任务：' + raw + '\n'
    + (ans ? ('它当时的结论：' + ans + '\n') : '')
    + '\n现在接着往下做新的事。\n\n本次任务：\n';
  parentSid = sid;
  sid = ''; // 新会话；不清就会写回原会话
  branchBanner(true, '支线：承接「' + raw.slice(0, 26) + (raw.length > 26 ? '…' : '') + '」');
  tip('支线模式 · 新会话（原会话保留）· 写个新任务再运行');
  const ta = byId('dswTask') as HTMLTextAreaElement | null;
  if (ta) { ta.value = ''; ta.focus(); }
  const an = byId('dswAns');
  if (an) { an.className = 'dsw-ans'; an.textContent = ''; }
  const st = byId('dswSteps');
  if (st) st.innerHTML = '<div class="dsw-empty">支线起点：' + esc(raw.slice(0, 70)) + '</div>';
}

function cancelBranch(): void {
  branchCtx = '';
  if (parentSid) { sid = parentSid; parentSid = ''; }
  branchBanner(false);
  tip('已取消支线，回到原会话');
  const st = byId('dswSteps');
  if (st) st.innerHTML = '<div class="dsw-empty">左边写个任务，点「运行」。<br>它调用工具的每一步都会显示在这里。</div>';
}

/** 历史条目标题：支线任务前面带着一大段背景，取「本次任务：」之后的部分 */
function histTitle(x: any): string {
  let t = String((x && x.task) || '');
  const i = t.lastIndexOf('本次任务：');
  if (i >= 0) t = t.slice(i + 5);
  return t.replace(/\s+/g, ' ').trim();
}

async function loadHist(): Promise<void> {
  const h = byId('dswHist');
  if (!h) return;
  const rows = await call('dshwork_hist', 20);
  const list = Array.isArray(rows) ? rows : [];
  histRows = list;
  if (!list.length) {
    h.innerHTML = '<div style="color:#5d6b7d;font-size:11.5px;padding:6px 2px">还没跑过任务</div>';
    return;
  }
  h.innerHTML = list.map((x: any, i: number) => {
    const t = histTitle(x).slice(0, 80);
    const ans = (x.answer || x.error || '').replace(/\s+/g, ' ').slice(0, 60);
    const ms = x.ms ? (Math.round(x.ms / 100) / 10) + 's' : '';
    return '<div class="dsw-hi" data-i="' + i + '" title="' + esc(ans) + '">' +
      '<div class="tx"><b>' + esc(ms) + '</b>' + esc(t) + '</div>' +
      '<span class="dsw-br" data-i="' + i + '" title="从这次任务开一条支线：新会话，承接它的结论，原会话不动">支线</span></div>';
  }).join('');
  h.querySelectorAll('.dsw-hi').forEach((el) => {
    el.addEventListener('click', (ev) => {
      const tgt = ev.target as HTMLElement | null;
      const i = Number(el.getAttribute('data-i') || '0');
      if (tgt && tgt.classList && tgt.classList.contains('dsw-br')) {
        ev.stopPropagation();
        setBranch(histRows[i]);
        return;
      }
      const ta = byId('dswTask') as HTMLTextAreaElement | null;
      if (ta) { ta.value = String((histRows[i] && histRows[i].task) || ''); ta.focus(); }
    });
  });
}

function appendSteps(steps: any[]): void {
  const box = byId('dswSteps');
  if (!box || !steps || !steps.length) return;
  const empty = box.querySelector('.dsw-empty');
  if (empty) empty.remove();
  const html = steps.map((s: any) => stepDom(s.k || '', s.t || '')).join('');
  box.insertAdjacentHTML('beforeend', html);
  box.scrollTop = box.scrollHeight;
}

async function tick(): Promise<void> {
  if (!jid) return;
  const r = await call('dshwork_poll', jid, cursor);
  if (!r || !r.ok) {
    tip('查询失败：' + ((r && r.error) || '未知'), true);
    return;
  }
  appendSteps(r.steps || []);
  cursor = r.cursor || cursor;
  const an = byId('dswAns');
  if (r.state === 'run') {
    const s = Math.round((Date.now() - t0) / 1000);
    const n = (r.steps || []).length;
    tip('运行中… ' + s + ' 秒' + (n ? ' · 已执行 ' + n + ' 步' : ''));
    if (an && r.answer) {
      an.className = 'dsw-ans on run';
      an.textContent = r.answer + ' ▌';
    }
    return;
  }

  // 结束
  if (timer) { clearInterval(timer); timer = 0; }
  busy = false;
  borrowStop(false);
  const go = byId('dswGo') as HTMLButtonElement | null;
  if (go) { go.disabled = false; go.textContent = '运行'; go.classList.remove('stop'); }
  sid = r.sid || '';
  if (r.stopped) {
    tip('已停止');
    return;
  }

  if (r.answer) {
    if (an) {
      an.className = 'dsw-ans on';
      an.textContent = r.answer;
    }
    tip('完成 · ' + (Math.round((r.ms || 0) / 100) / 10) + ' 秒' + (sid ? ' · 会话可续聊' : ''), !!r.error);
    if (r.error) tip('完成但有问题：' + r.error, true);
  } else {
    if (an) { an.className = 'dsw-ans'; an.textContent = ''; }
    stats.errors++;
    tip('没跑通：' + (r.error || '没有返回内容'), true);
    if (r.error) appendSteps([{ k: 'err', t: r.error }]);
  }
  void loadHist();
}

/** 借主界面的悬浮停止件：工作区自己管 busy，主界面那个 busy 管不到这里，
    所以以前跑起来之后只有左边表单底部那个「停止」，聊到一半根本够不着。 */
function borrowStop(on: boolean): void {
  try {
    const w = window as any;
    if (on) w.__dfyStopShow?.(true, () => { void cancelRun(); });
    else w.__dfyStopShow?.(false);
  } catch {
    /* 宿主没加载也不影响运行 */
  }
}

async function cancelRun(): Promise<void> {
  if (!busy) return;
  tip('正在停止…');
  if (jid) await call('dshwork_cancel', jid);
}

async function run(): Promise<void> {
  const go = byId('dswGo') as HTMLButtonElement | null;
  if (busy) {
    // 第二次点击 = 停止
    if (jid) await call('dshwork_cancel', jid);
    return;
  }
  const ta = byId('dswTask') as HTMLTextAreaElement | null;
  const task = (ta?.value || '').trim();
  if (!task) {
    tip('先写一个任务');
    ta?.focus();
    return;
  }
  stats.runs++;
  busy = true;
  cursor = 0;
  const st = byId('dswSteps');
  if (st) st.innerHTML = '';
  const an = byId('dswAns');
  if (an) { an.className = 'dsw-ans'; an.textContent = ''; }
  if (go) { go.disabled = false; go.textContent = '停止'; go.classList.add('stop'); }
  borrowStop(true);

  t0 = Date.now();
  tip('启动内核…');
  // 支线模式：背景拼在任务前面，一次发出去
  const payload = branchCtx ? branchCtx + task : task;
  const sentBranch = !!branchCtx;
  const r = await call('dshwork_run', payload, sid);
  if (sentBranch) { branchCtx = ''; parentSid = ''; branchBanner(false); }
  if (!r || !r.ok) {
    busy = false;
    borrowStop(false);
    stats.errors++;
    if (go) { go.disabled = false; go.textContent = '运行'; go.classList.remove('stop'); }
    tip('起不来：' + ((r && r.error) || '未知'), true);
    return;
  }
  jid = r.id;
  tip('运行中…');
  if (timer) clearInterval(timer);
  timer = setInterval(() => { void tick(); }, 700);
  void tick();
}

export function open(): void {
  stats.opens++;
  ensureSkin();
  const b = byId('dswBox');
  if (b) b.classList.add('on');
  document.body.classList.add('dsw-on');
  void refreshHead();
  void loadEffort();
  void loadHist();
  const ta = byId('dswTask') as HTMLTextAreaElement | null;
  if (ta && !ta.value) setTimeout(() => ta.focus(), 60);
}

export function close(): void {
  const b = byId('dswBox');
  if (b) b.classList.remove('on');
  document.body.classList.remove('dsw-on');
  closePlugins();
  // 回到对话不杀任务：内核还在跑，下次打开点「运行」会先停掉它
}

export function install(): void {
  const w = window as any;
  w.dshworkOpen = open;
  w.dshworkClose = close;
  // 侧栏切到别的项，工作页自动退回对话（它现在占的就是聊天区）
  document.addEventListener('click', (e) => {
    const t = (e.target as HTMLElement)?.closest?.('.side-item');
    if (!t) return;
    if (/新工作任务/.test(t.textContent || '')) return;
    const b = byId('dswBox');
    if (b && b.classList.contains('on')) close();
  }, true);
  w.__dfyDshwork = {
    open, close, run, reset, stats,
    openPlugins, closePlugins, renderPlugins,
    version: '0.3.0',
  };
}