// 灵魂记忆页（第五十七块）：人格卡查看/编辑/重新生成、记忆库、话题条目（删/恢复）、加笔记、测试召回明细。
// 模板在 hubPages.ts 的 soulMountHtml()；后端接口是 plugins/soul_md.py 暴露的 memory_* / soul_*（v1.1）。
// legacy 只留 hubS* 薄委托，不再放逻辑。

export const stats = { refresh: 0, cardSave: 0, cardRegen: 0, add: 0, forget: 0, unhide: 0, recall: 0, topics: 0 };

type Any = any;
function W(): Any { return window as unknown as Any; }
function el(id: string): Any { return document.getElementById(id); }
function txt(id: string, s: string): void { const e = el(id); if (e) e.textContent = s; }
function esc(s: Any): string {
  const f = W().pgEsc;
  if (typeof f === 'function') return f(String(s == null ? '' : s));
  return String(s == null ? '' : s).replace(/[&<>]/g, (c) => (c === '&' ? '&amp;' : (c === '<' ? '&lt;' : '&gt;')));
}
function toast(s: string): void { const f = W().pgToast; if (typeof f === 'function') f(s); }
function when(ts: Any): string {
  const f = W().pgWhen;
  if (typeof f === 'function' && ts) return f(ts);
  if (!ts) return '—';
  const d = new Date(Number(ts) * 1000);
  const p = (n: number) => (n < 10 ? '0' + n : '' + n);
  return p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
}

const KIND_LABEL: Any = { profile: '画像', pref: '偏好', fact: '事实', topic: '话题', note: '笔记' };
function kindLabel(k: string): string { return KIND_LABEL[k] || k || '记忆'; }

function renderCard(card: Any, meta: Any, name: string): void {
  const c = String((card && card.card) || '');
  const m = (card && card.meta) || meta || {};
  const ta = el('scText');
  if (ta && document.activeElement !== ta) ta.value = c;
  const src = m.src === 'manual' ? '手改' : (c ? '自动生成' : '空');
  txt('scBadge', c ? (m.src === 'manual' ? '手改' : '自动') : '空');
  if (c) {
    txt('scState', name + ' · ' + c.length + ' 字 · ' + src +
      (m.at ? (' · 更新于 ' + when(m.at)) : '') + (m.from ? (' · 参考 ' + m.from + ' 条长期记忆') : ''));
  } else {
    txt('scState', '还没有人格卡：后台会自动生成（本机 4B，失败不影响聊天），也可以点「重新生成」。');
  }
}

function setBadgeFromList(r: Any): void {
  const hidden = Number(r.hidden || 0);
  txt('sBadge', (r.version ? 'v' + r.version : '') + ' · ' + (r.totalItems || 0) + ' 条');
  txt('sStat',
    '话题 ' + (r.topics || []).length + ' 个 · 共 ' + (r.totalItems || 0) + ' 条 / ' + (r.totalChars || 0) + ' 字' +
    (r.lastSync ? ('\n上次同步：' + when(r.lastSync)) : '') +
    (hidden ? ('\n已隐藏：' + hidden + ' 条（不参与召回，可在话题内容下方恢复）') : ''));
}

function renderTopics(list: Any[]): void {
  const box = el('sTopics');
  if (!box) return;
  box.innerHTML = '';
  if (!Array.isArray(list) || !list.length) {
    box.innerHTML = '<div class="pg-note">还没有话题</div>';
    return;
  }
  for (const t of list) {
    const b = document.createElement('button');
    b.className = 'opt';
    b.style.margin = '2px 6px 2px 0';
    b.textContent = (t.topic === 'core' ? 'core（主记忆镜像）' : t.topic) + ' · ' + t.count;
    b.addEventListener('click', () => { topic(t.topic); });
    box.appendChild(b);
  }
}

export async function refresh(): Promise<void> {
  stats.refresh++;
  const r = await W().pgCall('memory_list');
  if (!r || r.__err || r.ok === false) {
    txt('sBadge', '不可用');
    txt('sStat', (r && (r.__err || r.error)) || '灵魂记忆插件没加载');
    txt('scBadge', '—');
    txt('scState', '读不到灵魂记忆插件');
    return;
  }
  setBadgeFromList(r);
  renderTopics(r.topics || []);
  const g = await W().pgCall('soul_get', '');
  if (g && g.ok !== false && !g.__err) renderCard(g, r.card, g.name || (r.card && r.card.name) || '大肥鱼');
  await refreshHidden();
}

async function refreshHidden(): Promise<void> {
  const box = el('sHidden');
  if (!box) return;
  const h = await W().pgCall('memory_hidden');
  box.innerHTML = '';
  if (!Array.isArray(h) || !h.length) {
    box.textContent = '';
    return;
  }
  box.appendChild(document.createTextNode('已隐藏（不再召回）：'));
  for (const it of h) {
    const row = document.createElement('div');
    row.style.cssText = 'padding:3px 0';
    row.innerHTML = '· ' + esc(String(it.text || '').slice(0, 50)) + ' ';
    const b = document.createElement('button');
    b.className = 'opt';
    b.textContent = '恢复';
    b.addEventListener('click', () => { unhide(it.mid); });
    row.appendChild(b);
    box.appendChild(row);
  }
}

export async function topic(t: string): Promise<void> {
  stats.topics++;
  const name = String(t || 'core');
  const box = el('sItems');
  const list = await W().pgCall('memory_show', name, 80);
  if (!box) return;
  if (!Array.isArray(list)) {
    box.textContent = '读不到：' + ((list && (list.__err || list.error)) || '');
    return;
  }
  if (!list.length) {
    box.textContent = '这个话题是空的';
    return;
  }
  box.innerHTML = '';
  const arr = list.slice().reverse();
  for (const it of arr) {
    const row = document.createElement('div');
    row.style.cssText = 'border-bottom:1px dashed var(--border);padding:5px 0;display:flex;gap:6px;align-items:flex-start';
    const tags = '[' + kindLabel(it.kind) + ']' + (it.pin ? ' ★' : '') +
      (it.always ? ' 每轮必带' : '') + (it.expired ? ' 已过7天·不召回' : '');
    const body = document.createElement('div');
    body.style.cssText = 'flex:1;' + (it.expired ? 'opacity:.55' : '');
    body.innerHTML = '<span class="pg-note">' + esc(tags) + (it.when ? (' ' + esc(it.when)) : '') + '</span><br>' + esc(it.text);
    row.appendChild(body);
    const b = document.createElement('button');
    b.className = 'opt';
    b.textContent = '删除';
    b.addEventListener('click', () => { itemForget(name, it.text, it.mid || ''); });
    row.appendChild(b);
    box.appendChild(row);
  }
}

export async function cardSave(): Promise<void> {
  stats.cardSave++;
  const ta = el('scText');
  const card = ta ? String(ta.value || '') : '';
  const r = await W().pgCall('soul_update', '', card);
  toast(r && r.ok ? '人格卡已保存（手改卡不会被自动覆盖）' : ('保存失败：' + ((r && (r.error || r.__err)) || '')));
  await refresh();
}

export async function cardRegen(): Promise<void> {
  stats.cardRegen++;
  toast('🧠 正在想自己是谁…（本机 4B，几秒钟）');
  const r = await W().pgCall('soul_card_refresh', 1);
  if (r && r.ok) toast('人格卡已更新（' + r.chars + ' 字，参考 ' + r.from + ' 条长期记忆）');
  else toast('没生成成：' + ((r && (r.error || r.__err)) || '未知原因'));
  await refresh();
}

export async function addItem(): Promise<void> {
  stats.add++;
  const ti = el('sNewText'), pi = el('sNewTopic');
  const text = ti ? String(ti.value || '').trim() : '';
  let tp = pi ? String(pi.value || '').trim() : '';
  if (!tp) tp = 'core';
  if (!text) { toast('先写一句再点添加'); return; }
  const r = await W().pgCall('memory_append', text, tp);
  if (r && r.ok) {
    toast('已加到话题「' + (r.topic || tp) + '」');
    if (ti) ti.value = '';
    await refresh();
    await topic(r.topic || tp);
  } else {
    toast('没加成：' + ((r && (r.error || r.__err)) || '未知原因'));
  }
}

export async function itemForget(topicName: string, text: string, mid: string): Promise<void> {
  stats.forget++;
  const r = await W().pgCall('memory_forget', topicName, text || '', mid || '');
  if (r && r.ok) {
    toast(r.hidden ? '已从灵魂层移除（主记忆还在，不会自动复活）' : '已删除');
  } else {
    toast('删不掉：' + ((r && (r.error || r.__err)) || '未知原因'));
  }
  await refresh();
  await topic(topicName);
}

export async function unhide(mid: string): Promise<void> {
  stats.unhide++;
  const r = await W().pgCall('memory_unhide', mid);
  toast(r && r.ok ? '已恢复（重新镜像回来）' : ('恢复失败：' + ((r && (r.error || r.__err)) || '')));
  await refresh();
}

export async function recall(): Promise<void> {
  stats.recall++;
  const qi = el('sQ');
  const q = qi ? String(qi.value || '').trim() : '';
  const box = el('sRecall');
  const show = W().pgShow;
  if (typeof show === 'function') show('sRecall', true);
  else if (box) box.style.display = '';
  if (!box) return;
  box.textContent = '召回中…';
  const r = await W().pgCall('memory_recall_ex', q);
  if (!r || r.__err || r.ok === false) {
    box.textContent = '读不到：' + ((r && (r.__err || r.error)) || '');
    return;
  }
  const toks: string[] = r.tokens || [];
  const f = r.filtered || {};
  const items: Any[] = r.items || [];
  let html = '<div class="pg-note">分词：' + esc(toks.length ? toks.join(' / ') : '（无有效词）') +
    '　候选 ' + (r.eligible || 0) + ' 条；过滤：每轮必带 ' + (f.always_on || 0) + ' · 过期 ' + (f.expired || 0) + ' · 分不够 ' + (f.low_score || 0) +
    '；结果 ' + items.length + ' 条 / ' + (r.chars || 0) + ' 字</div>';
  if (!items.length) {
    html += '<div class="pg-note" style="margin-top:4px">没想起什么相关的</div>';
  } else {
    for (const it of items) {
      html += '<div style="border-bottom:1px dashed var(--border);padding:4px 0">' +
        '<b>[' + esc(it.topic) + ']</b> ' + esc(it.text) +
        '<div class="pg-note">分数 ' + esc(it.score) + ' · 命中词 ' + esc((it.hits || []).join('、')) + '</div></div>';
    }
  }
  box.innerHTML = html;
}

export function install(): void {
  (window as any).__dfySoul = {
    refresh, topic, recall, cardSave, cardRegen, addItem, itemForget, unhide,
    stats, version: '1.1.0',
  };
}