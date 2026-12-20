// 消息渲染：把“一条消息长什么样”从 legacy-app.js 里搬出来。
//
// 搬家原则（和 chat.ts 一样）：只搬纯字符串拼装，不做 DOM 查询、不碰全局状态。
// 需要的东西（md / esc / 时间格式 / 头像 / 上下文上限）全部由调用方通过 host 传进来，
// 这样模块自己可测、可换，也不怕以后界面重写。
//
// 老代码一行没删：legacy-app.js 的 render() 先看 window.__dfyRender 在不在，
// 不在就走原来的循环。要强制回退：localStorage.dfy_render_legacy='1'。

/** 消息对象。字段沿用 legacy 的叫法，避免两边翻译。 */
export type Msg = {
  role?: string;
  content?: string;
  think?: string;
  pending?: boolean;
  imgs?: string[];
  sticker?: string;
  ts?: number;
  meta?: Record<string, any>;
  tool?: string;
  state?: string;
  callId?: string;
  [k: string]: any;
};

/** 渲染需要的外部能力。全部由 host 提供，模块不自己找。 */
export type RenderHost = {
  md(text: string): string;
  esc(text: string): string;
  timeUI(ts: number): string;
  timeFull(ts: number): string;
  aiAvatar(): string;
  ctxLimit: number;
  shortOf?(id: string): string;
  toolBubble?(m: Msg): string;
};

export const stats = { paints: 0, rows: 0, lasts: 0, since: Date.now() };


/** 每条回复下面那行小字：耗时 / 速度 / 上下文 / 缓存 / 输出 / 模型。没数据的项不显示。 */
export function metaLine(m: Msg, host: RenderHost): string {
  const p = m?.meta;
  if (!p) return '';
  const a: string[] = [];
  if (p.ms) a.push((p.ms / 1000).toFixed(1) + 's');
  if (p.out && p.ms) a.push(Math.round(p.out / (p.ms / 1000)) + ' tok/s');
  if (p.ctx) {
    a.push(p.ctx > host.ctxLimit
      ? '上下文 ' + p.ctx + ' tok（超过设定窗口 ' + host.ctxLimit + '）'
      : '上下文 ' + p.ctx + '/' + host.ctxLimit + ' tok');
  }
  if (p.ctx && p.cache) a.push('缓存命中 ' + Math.round((p.cache / p.ctx) * 100) + '%');
  else if (p.ctx) a.push('缓存 —');
  if (p.out) a.push('输出 ' + p.out + ' tok');
  if (p.model) a.push(host.shortOf ? host.shortOf(p.model) : p.model);
  return a.length ? '<div class="msg-meta">' + a.join(' · ') + '</div>' : '';
}

/** 气泡内部 HTML。opts 用来表达 render 和 updateLast 的细微差别。 */
export function bubbleHtml(
  m: Msg,
  host: RenderHost,
  opts: { think?: boolean; imgs?: boolean; speak?: boolean } = {},
): string {
  const withThink = opts.think !== false;
  const withImgs = opts.imgs !== false;
  const withSpeak = opts.speak !== false;
  const isU = m.role === 'user';
  let bubble = '';

  if (!isU && m.think && withThink) {
    bubble += '<div class="think' + (m.pending ? ' open' : '') + '" onclick="this.classList.toggle(\'open\')">'
      + '<b>💭 思考过程<span class="think-n">' + ((m.think || '').length) + ' 字</span></b>'
      + '<div class="think-c">' + host.esc(m.think) + '</div></div>';
  }
  if (m.imgs && m.imgs.length && withImgs) {
    bubble += '<div class="img-wrap">' + m.imgs.map((p) =>
      '<img src="file:///' + String(p).replace(/\\/g, '/') + '"'
      + ' onclick="event.stopPropagation();showLightbox(this.src)" title="点击查看大图">').join('') + '</div>';
  }
  bubble += (m.content || m.pending)
    ? '<div class="' + (isU ? 'ububble' : 'abubble') + '">' + host.md(m.content || '')
      + (m.pending ? '<span class="typing"></span>' : '') + '</div>'
    : '';
  if (m.sticker) {
    bubble += '<div class="sticker-wrap' + (isU ? ' mine' : '') + '">'
      + '<img src="' + m.sticker + '" onclick="event.stopPropagation();showLightbox(this.src)" title="点击查看大图"></div>';
  }
  if (!m.pending && (m.content || m.role === 'user')) {
    const MA = (window as any).__dfyMsgAct;
    if (MA && typeof MA.actionsHtml === 'function') {
      try { bubble += MA.actionsHtml(m); } catch { /* 动作栏失败不影响正文 */ }
    } else if (!isU && m.content && withSpeak) {
      bubble += '<div class="msg-actions"><button onclick="readMessage(this)" title="朗读这条回复（再点一次停止）">🔊 朗读</button></div>';
    }
  }
  if (m.ts && !m.pending) {
    bubble += '<div class="msg-time" title="' + host.timeFull(m.ts) + '">' + host.timeUI(m.ts) + '</div>';
  }
  if (!isU && !m.pending) bubble += metaLine(m, host);
  return bubble;
}

/** 头像那块（用户 / AI 各一种）。 */
export function avatarHtml(isU: boolean, host: RenderHost): string {
  if (isU) {
    return '<img src="ds图片/user_avatar.jpg"'
      + ' onerror="this.style.display=&quot;none&quot;;this.parentNode.textContent=&quot;你&quot;"'
      + ' style="width:100%;height:100%;object-fit:cover;cursor:zoom-in"'
      + ' onclick="event.stopPropagation();showLightbox(this.src)" title="点击查看大图">';
  }
  return '<img src="ds图片/' + host.aiAvatar() + '" style="width:100%;height:100%;object-fit:cover;cursor:zoom-in"'
    + ' onclick="event.stopPropagation();showLightbox(this.src)" title="点击查看大图">';
}

/** 一整条消息的 className 与内部 HTML。工具行是独立形态，单独返回。 */
export function rowHtml(m: Msg, host: RenderHost): { cls: string; html: string } {
  if (m.role === 'tool') {
    const body = typeof host.toolBubble === 'function' ? host.toolBubble(m) : '';
    return { cls: 'msg tool-row', html: '<div class="body">' + body + '</div>' };
  }
  // 工作模式的任务块：任务 + 步骤（可折叠）+ 结果。和 legacy 那边的分支保持一致，
  // 否则走新版渲染器时这一条会渲染成空行（只有头像、没有内容）。
  if (m.role === 'work') {
    const W = (window as any).__dfyWork;
    let body = '';
    try {
      body = W && typeof W.bubble === 'function' ? W.bubble(m) : '';
    } catch {
      body = '';
    }
    if (!body) {
      const t = (m as any).w && (m as any).w.task ? String((m as any).w.task) : '';
      body = '<div class="work-card wrun"><div class="work-h"><span class="work-ico">🎯</span>'
        + '<span class="work-task">' + host.esc(t) + '</span></div></div>';
    }
    return { cls: 'msg tool-row', html: '<div class="body">' + body + '</div>' };
  }
  const isU = m.role === 'user';
  return {
    cls: 'msg' + (isU ? ' user-row' : ''),
    html: '<div class="avatar ' + (isU ? 'u' : 'a') + '">' + avatarHtml(isU, host) + '</div>'
      + '<div class="body">' + bubbleHtml(m, host) + '</div>',
  };
}

/** 整屏重画。返回画了多少条，方便外面做断言。 */
export function paintAll(box: HTMLElement, msgs: Msg[], host: RenderHost): number {
  Array.from(box.querySelectorAll('.msg')).forEach((n) => n.remove());
  const frag = document.createDocumentFragment();
  for (let i = 0; i < msgs.length; i++) {
    const m = msgs[i];
    const { cls, html } = rowHtml(m, host);
    const d = document.createElement('div');
    d.className = cls;
    d.setAttribute('data-mi', String(i));
    d.innerHTML = html;
    frag.appendChild(d);
  }
  box.appendChild(frag);
  stats.paints++;
  stats.rows += msgs.length;
  return msgs.length;
}

/** 只重画最后一条（流式时用）。工具卡只在整屏重画里出现，这里直接跳过。 */
export function paintLast(box: HTMLElement, msgs: Msg[], host: RenderHost): boolean {
  const nodes = box.querySelectorAll('.msg');
  if (!nodes.length) return false;
  const d = nodes[nodes.length - 1] as HTMLElement;
  const m = msgs[msgs.length - 1];
  if (!m || m.role === 'tool' || m.role === 'work') return false;
  const body = d.querySelector('.body');
  if (!body) return false;
  body.innerHTML = bubbleHtml(m, host, { imgs: false, speak: false });
  stats.lasts++;
  return true;
}

export function install(): void {
  (window as any).__dfyRender = {
    paintAll, paintLast, bubbleHtml, metaLine, avatarHtml, rowHtml, stats,
  };
}