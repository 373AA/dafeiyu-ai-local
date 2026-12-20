// DSH 框架里的那套聊天：从 legacy-app.js 搬出来。
//
// 它和大厅里的聊天是两份代码，共用同一份 chats 数据，但渲染、发请求、持久化
// 各写了一遍。搬到这里之后有两个好处：
// 1) 它和主聊天一样能单独测（同样的消息 fixture，生成的 DOM 结构逐字一致）；
// 2) 流解析可以直接复用 chat.ts 的 parseStream，不用再在这儿手写一遍 NDJSON 循环。
//
// 对外只暴露四个入口：paint / run / persist / listHtml，DOM 细节留在模块内部。

/* eslint-disable @typescript-eslint/no-explicit-any */
type Any = any;

export type DfChatHost = {
  /** HTML 转义（legacy 里是 pgEsc） */
  esc: (s: string) => string;
  api: () => Any;
  chats: () => Any[];
  model: () => string;
  setModel: (m: string) => void;
  models: () => { id: string }[];
  apiBase: () => string;
  ctxLimit: () => number;
  /** 会话列表重画（侧栏） */
  refreshList: () => void;
  /** 当前会话 {id, msgs}——真源留在 legacy，模块只读写它，避免两份状态打架 */
  state: () => { id: string | null; msgs: DfMsg[] };
  /** 流解析（chat.ts 的 parseStream）；没有就退回模块内的极简版本 */
  parseStream?: (res: Response, hooks: Any, t0?: number) => Promise<Any>;
};

export type DfMsg = { role?: string; content?: string; ts?: number; pending?: boolean; [k: string]: any };

export const stats = { paints: 0, rows: 0, runs: 0, errors: 0 };

let HOST: DfChatHost | null = null;
let busy = false;

export function install(hostIn?: DfChatHost): void {
  if (hostIn) HOST = hostIn;
  const w = window as unknown as Record<string, any>;
  w.__dfyDfChat = {
    msgEl,
    paint,
    run,
    persist,
    newChat,
    openChat,
    renderEmpty,
    listHtml,
    stats,
    isBusy: () => busy,
    legacyOn: () => {
      try {
        return w.__DFY_LEGACY_DFCHAT === true || localStorage.getItem('dfy_dfchat_legacy') === '1';
      } catch {
        return w.__DFY_LEGACY_DFCHAT === true;
      }
    }
  };
}

function host(): DfChatHost {
  // legacy 里的 chats / MODEL / MODELS / API / CTX_LIMIT 都是经典脚本里的 let/const，
  // 不是 window 属性，所以只能由 legacy 自己把访问器挂到 __dfyDfHost 上。
  if (!HOST) HOST = (window as unknown as Record<string, any>).__dfyDfHost || null;
  if (!HOST) throw new Error('dfchat 未安装');
  return HOST;
}

/** 一条消息的 DOM，结构与老 _dfMsgEl 完全一致（测试就靠这个对齐） */
export function msgEl(m: DfMsg): HTMLElement {
  const wrap = document.createElement('div');
  wrap.className = 'df-msg ' + (m.role === 'user' ? 'u' : 'a');
  const av = document.createElement('div');
  av.className = 'df-avatar';
  av.textContent = m.role === 'user' ? '🧑' : '🐟';
  const b = document.createElement('div');
  const bub = document.createElement('div');
  bub.className = 'df-bubble';
  bub.textContent = m.content || '';
  b.appendChild(bub);
  if (m.ts) {
    const tm = document.createElement('div');
    tm.className = 'df-msg-time';
    const d = new Date(m.ts);
    tm.textContent = ('0' + d.getHours()).slice(-2) + ':' + ('0' + d.getMinutes()).slice(-2);
    b.appendChild(tm);
  }
  wrap.appendChild(av);
  wrap.appendChild(b);
  return wrap;
}

/** 把整段会话画进 #dfChatMsgs；空会话画"选一个会话"的占位 */
export function paint(box: HTMLElement | null, list: DfMsg[]): void {
  if (!box) return;
  stats.paints++;
  if (!list || !list.length) {
    renderEmpty();
    return;
  }
  box.innerHTML = '';
  const frag = document.createDocumentFragment();
  for (const m of list) {
    if (!m.content) continue;
    frag.appendChild(msgEl(m));
    stats.rows++;
  }
  box.appendChild(frag);
  box.scrollTop = box.scrollHeight;
}

export function renderEmpty(): void {
  const box = document.getElementById('dfChatMsgs');
  if (!box) return;
  box.innerHTML =
    '<div class="df-chat-empty"><span class="big">🐟</span>选一个会话，或者点侧栏「＋ 新对话」<br>这里的聊天和主程序共用同一份会话数据</div>';
}

/** 侧栏会话列表（前 30 条），返回 HTML，交给调用方塞进 #dfChatList */
export function listHtml(chatsArr: Any[], esc: (s: string) => string, activeId: string | null): string {
  if (!chatsArr || !chatsArr.length) return '<div class="df-foot-note" style="padding:6px 12px">还没有会话</div>';
  return chatsArr
    .slice(0, 30)
    .map((ch) => {
      const on = activeId === ch.id ? ' on' : '';
      const title = esc(ch.title || ch.name || '未命名会话');
      return (
        '<div class="df-navrow' + on + '">' +
        '<span class="df-ic">💬</span><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' +
        title + '</span></div>'
      );
    })
    .join('');
}

export function newChat(): string {
  const h = host();
  const st = h.state();
  const id = 'c' + Date.now().toString(36) + Math.floor(Math.random() * 1e4).toString(36);
  const ch = { id, title: '新对话', msgs: [], ts: Date.now() };
  try {
    const arr = h.chats();
    arr.unshift(ch);
    if (arr.length > 200) arr.length = 200;
  } catch {
    /* 会话数组还没就绪也照样能聊，只是不落库 */
  }
  st.id = id;
  st.msgs = [];
  const inp = document.getElementById('dfChatInput') as HTMLInputElement | null;
  if (inp) {
    try {
      inp.focus();
    } catch {
      /* 忽略 */
    }
  }
  return id;
}

export function openChat(id: string): boolean {
  const h = host();
  const st = h.state();
  let ch: Any = null;
  try {
    ch = h.chats().filter((c: Any) => c.id === id)[0];
  } catch {
    ch = null;
  }
  if (!ch) return false;
  st.id = id;
  st.msgs = JSON.parse(JSON.stringify(ch.msgs || []));
  return true;
}

/** 发一句话：先把用户消息和"正在输入"摆上去，再流式填内容 */
export async function run(text: string): Promise<void> {
  if (busy) return;
  const h = host();
  const st = h.state();
  const box = document.getElementById('dfChatMsgs');
  const um: DfMsg = { role: 'user', content: text, ts: Date.now() };
  st.msgs.push(um);
  if (box) box.appendChild(msgEl(um));

  const ai: DfMsg = { role: 'assistant', content: '', ts: Date.now(), pending: true };
  st.msgs.push(ai);
  const aw = document.createElement('div');
  aw.className = 'df-msg a';
  aw.innerHTML =
    '<div class="df-avatar">🐟</div><div><div class="df-bubble"><span class="df-typing"><i></i><i></i><i></i></span></div></div>';
  if (box) {
    box.appendChild(aw);
    box.scrollTop = box.scrollHeight;
  }

  busy = true;
  stats.runs++;
  const sendBtn = document.querySelector('.df-send') as HTMLButtonElement | null;
  if (sendBtn) sendBtn.disabled = true;
  const sys =
    '你是大肥鱼AI，运行在用户本地。像微信聊天一样回：一两句口语，不分行、不啰嗦、不主动提时间。';
  const hist = st.msgs
    .filter((m) => m !== ai)
    .map((m) => ({ role: String(m.role || 'user'), content: String(m.content || '') }));
  const bubEl = aw.querySelector('.df-bubble');
  const paintDelta = (t: string) => {
    ai.content = (ai.content || '') + t;
    if (bubEl) bubEl.textContent = ai.content;
    if (box) box.scrollTop = box.scrollHeight;
  };

  try {
    let model = h.model();
    if (!h.models().some((m) => m.id === model)) {
      model = h.models()[0].id;
      h.setModel(model);
    }
    const body0 = {
      model,
      messages: [{ role: 'system', content: sys }].concat(hist),
      stream: true,
      options: { num_ctx: h.ctxLimit(), temperature: 0.8 }
    };
    const res = await fetch(h.apiBase() + '/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body0)
    });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    if (h.parseStream) {
      const r = await h.parseStream(res, { onDelta: paintDelta });
      if (r && r.error) throw new Error(r.error);
      if (r && r.content && !ai.content) paintDelta(r.content);
    } else {
      // 模块自带的最小版：老实现的等价物，chat.ts 不在时兜底
      const reader = (res.body as ReadableStream<Uint8Array>).getReader();
      const dec = new TextDecoder();
      let buf = '';
      for (;;) {
        const chunk = await reader.read();
        if (chunk.done) break;
        buf += dec.decode(chunk.value, { stream: true });
        const lines = buf.split('\n');
        buf = lines.pop() || '';
        for (const raw of lines) {
          if (!raw.trim()) continue;
          try {
            const j = JSON.parse(raw);
            if (j.message && j.message.content) paintDelta(j.message.content);
          } catch {
            /* 半行脏数据，丢掉 */
          }
        }
      }
    }
  } catch (e: Any) {
    stats.errors++;
    ai.content = '⚠️ 出错：' + (e && e.message);
    const be = aw.querySelector('.df-bubble');
    if (be) be.textContent = ai.content;
  }
  ai.pending = false;
  busy = false;
  if (sendBtn) sendBtn.disabled = false;
  persist();
  // DSH 框架内的聊天直连 /api/chat，不走 send()/agent，记忆提炼得在这里补
  try {
    const R = (window as Any).__dfyReflectOnce;
    if (typeof R === 'function') {
      const st2 = host().state();
      R('dsh', { chatId: st2.id, msgs: st2.msgs });
    }
  } catch {
    /* 提炼失败不影响这轮 */
  }
}

/** 把当前会话写回 chats 并落盘；标题还是"新对话"时用第一句用户消息顶上 */
export function persist(): void {
  const h = host();
  const st = h.state();
  try {
    const ch = h.chats().filter((c: Any) => c.id === st.id)[0];
    if (!ch) return;
    ch.msgs = JSON.parse(JSON.stringify(st.msgs));
    ch.ts = Date.now();
    if ((!ch.title || ch.title === '新对话') && ch.msgs.length) {
      const first = ch.msgs.filter((m: DfMsg) => m.role === 'user')[0];
      if (first) ch.title = String(first.content).slice(0, 18);
    }
    const api = h.api();
    if (api && api.save_chats) api.save_chats(h.chats());
    h.refreshList();
  } catch {
    /* 存不下也不该打断聊天 */
  }
}