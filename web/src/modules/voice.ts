// 朗读 / 音色（晓伊 + 自训 Kurena RVC）—— 从 legacy-app.js 搬出来。
//
// 这一组是设置页「语音」区的全部行为：念一段文字、切音色、试听、释放显存。
// 模块只做流程与文案，真正的 api / 播放 / alert / DOM 由 legacy 通过 VoiceHost 注入，
// 所以这里不碰 window.pywebview，也不碰 document。
//
// 回退：window.__DFY_LEGACY_VOICE === true 或 localStorage.dfy_voice_legacy === '1'

/* eslint-disable @typescript-eslint/no-explicit-any */
type Any = any;

export const MSG = {
  kurenaSpeaking: '正在用 Kurena 的声音念…',
  kurenaNote:
    'Kurena 走本机 RVC（Kiriziki Kurena 2.0）：第一句要等模型载入（约 20 秒），之后每句 2~3 秒；同样一句会走缓存。空闲 5 分钟自动把显存还回去，也可以点「释放显存」。',
  kurenaUnavailable: '没找到 Applio 环境或 Kurena 模型，会退回晓伊。',
  sovitsSpeaking: '正在用林离的声音念…',
  sovitsNote:
    '林离（GPT-SoVITS）：本机原声克隆，合成推理走显卡显存（CUDA），第一句要等模型载入（约 20 秒），之后每句 2~3 秒；同样一句会走缓存。空闲 5 分钟自动把显存还回去，也可以点「释放显存」。',
  sovitsCpuNote:
    '林离（GPT-SoVITS · CPU）：合成走处理器，不占用显卡显存，但速度比显存慢；切回显存后需要重新载入模型（约 20 秒）。',
  sovitsUnavailable: '没找到 GPT-SoVITS 运行时或林离模型，会退回晓伊。',
  edgeNote: '晓伊：微软在线音色，免费、不占显卡，秒出。',
  previewLine: '这句话是用你选的声音念的，听听喜不喜欢。',
  previewToast: '正在合成试听…',
  speakFail: '朗读失败',
  previewFail: '试听失败',
  unloadOk: '已释放显存',
  unloadFail: '释放失败'
};

export const stats = { speaks: 0, sets: 0, previews: 0, unloads: 0, plays: 0 };

export type VoiceHost = {
  load: (k: string) => Promise<Any>;
  save: (k: string, v: string) => Promise<Any>;
  status: () => Promise<Any>;
  tts: (t: string) => Promise<Any>;
  stop: () => Promise<Any>;
  /** 播放一段音频；命中 onEnd / onError 方便按句续播和报错 */
  play: (url: string, onEnd?: () => void, onError?: (e: Any) => void) => Any;
  /** 停掉当前正在播放的音频（朗读/试听共用同一个播放器，避免叠音） */
  stopPlay?: () => void;
  /** 从消息操作栏按钮找回这条消息要朗读的文本 */
  textOf?: (btn: Any) => string;
  /** 更新按钮的「朗读中 / 停止朗读」状态 */
  markReading?: (btn: Any, on: boolean) => void;
  toast: (m: string) => void;
  alert: (m: string) => void;
  /** 写「音色说明」那一行；元素不存在时什么也不做 */
  note: (t: string) => void;
  /** 档案：拉取列表（含 active/personas/engines/profiles） */
  profiles: () => Promise<Any>;
  profileSave: (p: Any) => Promise<Any>;
  profileDelete: (id: string) => Promise<Any>;
  profileActivate: (id: string) => Promise<Any>;
};

/** 后端回的本地路径 → 网页能播的 file:// url */
export function playUrl(p: string): string {
  return 'file:///' + String(p).replace(/\\/g, '/');
}

/** 后端约定：以 [ 开头的是错误说明，不是路径 */
export function isOkPath(p: Any): boolean {
  return !!p && !(p as string).startsWith('[');
}

/** 一组音色按钮该谁亮：顺序与入参一致 */
export function markPlan(v: string, list: Array<{ voice: string }>): boolean[] {
  return list.map(function (o) {
    return o.voice === v;
  });
}

/** 念一段 base64 文本。失败时用 alert 说清楚，跟老代码一致。 */
export async function speak(b64: string, host: VoiceHost): Promise<void> {
  stats.speaks++;
  if (R.active) stopReading(host);
  try {
    const text = decodeURIComponent(escape(atob(b64)));
    let eng = 'edge';
    try {
      eng = await host.load('voice_engine');
    } catch (e) {}
    if (eng === 'kurena') host.toast(MSG.kurenaSpeaking);
    else if (eng === 'sovits') host.toast(MSG.sovitsSpeaking);
    const path = await host.tts(text);
    if (isOkPath(path)) {
      stats.plays++;
      host.play(playUrl(path), undefined, (e: Any) => host.alert(MSG.speakFail + '：' + String(e && e.message ? e.message : e)));
    } else {
      host.alert(path || MSG.speakFail);
    }
  } catch (e) {
    host.alert(MSG.speakFail + ': ' + e);
  }
}

/** 把 Markdown 回复整理成适合念出来的纯文本：去掉代码块/图片/链接地址/标记符号。 */
export function cleanForSpeech(raw: string): string {
  let t = String(raw || '');
  // 代码块只保留一句提示，不把整段代码念出来
  t = t.replace(/```[\s\S]*?```/g, '（代码块略）');
  t = t.replace(/!\[[^\]]*\]\([^)]*\)/g, '');
  t = t.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1');
  t = t.replace(/`([^`]*)`/g, '$1');
  t = t.replace(/^\s{0,3}#{1,6}\s*/gm, '');
  t = t.replace(/^\s{0,3}>\s?/gm, '');
  t = t.replace(/^\s{0,3}[-*+]\s+/gm, '');
  t = t.replace(/^\s{0,3}\d+[.、]\s+/gm, '');
  t = t.replace(/\*\*([^*]*)\*\*/g, '$1');
  t = t.replace(/__([^_]*)__/g, '$1');
  t = t.replace(/(^|[^\w])\*([^*\n]+)\*/g, '$1$2');
  t = t.replace(/~~([^~]*)~~/g, '$1');
  t = t.replace(/<[^>]+>/g, ' ');
  t = t.replace(/^\s*\|?\s*:?-{3,}.*$/gm, '');
  t = t.replace(/\|/g, ' ');
  t = t.replace(/[ \t]+/g, ' ');
  t = t.replace(/\n{3,}/g, '\n\n');
  return t.trim();
}

/** 按句子切成适合 TTS 的小段（每段 <= maxLen 字），避免后端 500 字截断和一次合成太久。 */
export function splitForSpeech(text: string, maxLen = 300): string[] {
  const src = String(text || '').trim();
  if (!src) return [];
  const sents = src.match(/[^。！？!?；;\n]+[。！？!?；;\n]*/g) || [src];
  const out: string[] = [];
  let cur = '';
  const push = () => { if (cur.trim()) out.push(cur.trim()); cur = ''; };
  for (const raw of sents) {
    const s = raw.trim();
    if (!s) continue;
    if (s.length > maxLen) {
      push();
      // 超长句优先按逗号断，实在没有再硬切
      const parts = s.match(/[^，,、]+[，,、]*/g) || [s];
      let buf = '';
      for (const p of parts) {
        if (p.length > maxLen) {
          if (buf) { out.push(buf.trim()); buf = ''; }
          for (let i = 0; i < p.length; i += maxLen) out.push(p.slice(i, i + maxLen).trim());
          continue;
        }
        if ((buf + p).length > maxLen) { if (buf) out.push(buf.trim()); buf = p; }
        else buf += p;
      }
      if (buf.trim()) out.push(buf.trim());
      continue;
    }
    if (cur.length + s.length > maxLen) push();
    cur += s;
  }
  push();
  return out.filter(Boolean);
}

type ReadState = {
  token: number;
  btn: Any;
  active: boolean;
  total: number;
  idx: number;
};
const R: ReadState = { token: 0, btn: null, active: false, total: 0, idx: 0 };
let stopResolve: (() => void) | null = null;

function stopReading(host: VoiceHost): void {
  R.token++;
  R.active = false;
  try { host.stopPlay && host.stopPlay(); } catch (e) {}
  if (stopResolve) { const f = stopResolve; stopResolve = null; try { f(); } catch (e) {} }
  if (R.btn) { try { host.markReading && host.markReading(R.btn, false); } catch (e) {} }
  R.btn = null;
  R.total = 0;
  R.idx = 0;
}

function playChunk(host: VoiceHost, url: string): Promise<void> {
  return new Promise((resolve, reject) => {
    let done = false;
    const fin = (err?: Any) => {
      if (done) return;
      done = true;
      if (stopResolve === cancel) stopResolve = null;
      if (err) reject(err); else resolve();
    };
    const cancel = () => fin();
    stopResolve = cancel;
    try {
      host.play(url, () => fin(), (e: Any) => fin(e || new Error('音频播放失败')));
    } catch (e) { fin(e); }
  });
}

/**
 * 朗读一条消息（点按钮触发）：完整分句朗读，再点一次同一按钮停止；
 * 点另一条会停掉上一条再开始，避免多个声音叠在一起。
 */
export async function toggleRead(btn: Any, host: VoiceHost): Promise<void> {
  if (R.active && R.btn === btn) {
    stopReading(host);
    host.toast('已停止朗读');
    return;
  }
  if (R.active) stopReading(host);
  const raw = host.textOf ? host.textOf(btn) : '';
  const text = cleanForSpeech(raw);
  if (!text) { host.toast('这条消息没有可朗读的文字'); return; }
  const chunks = splitForSpeech(text);
  if (!chunks.length) { host.toast('这条消息没有可朗读的文字'); return; }
  const token = ++R.token;
  R.active = true; R.btn = btn; R.total = chunks.length; R.idx = 0;
  try { host.markReading && host.markReading(btn, true); } catch (e) {}
  try {
    for (let i = 0; i < chunks.length; i++) {
      if (token !== R.token) return;
      R.idx = i + 1;
      if (chunks.length > 1) host.toast(`正在朗读 ${i + 1}/${chunks.length}…`);
      const path = await host.tts(chunks[i]);
      if (token !== R.token) return;
      if (!isOkPath(path)) throw new Error(String(path || MSG.speakFail));
      await playChunk(host, playUrl(path));
    }
    if (token === R.token) host.toast('朗读完毕');
  } catch (e: Any) {
    if (token === R.token) host.toast(MSG.speakFail + '：' + String(e && e.message ? e.message : e));
  } finally {
    if (token === R.token) {
      R.active = false; R.total = 0; R.idx = 0;
      const b = R.btn; R.btn = null;
      try { host.markReading && host.markReading(b, false); } catch (e) {}
      stopResolve = null;
    }
  }
}

/** 切音色：先亮按钮、再存设置、最后写备注（Kurena 要问一次后端能不能用） */
export async function setEngine(v: string, host: VoiceHost, hasNote: boolean): Promise<void> {
  stats.sets++;
  try {
    await host.save('voice_engine', v);
  } catch (e) {}
  // 内置音色（晓伊/Kurena）单独记一个覆盖项，不去改档案里保存的引擎，切回档案不会丢配置
  try {
    await host.save('voice_builtin_pick', v === 'edge' || v === 'kurena' ? v : '');
  } catch (e) {}
  if (!hasNote) return;
  if (v === 'kurena') {
    host.note(MSG.kurenaNote);
    try {
      const st = await host.status();
      if (st && st.available === false) host.note(MSG.kurenaUnavailable);
    } catch (e) {}
  } else if (v === 'sovits') {
    host.note(MSG.sovitsNote);
    try {
      let dv = 'cuda';
      try { dv = String((await host.load('voice_sovits_device')) || 'cuda').toLowerCase() === 'cpu' ? 'cpu' : 'cuda'; } catch (e) {}
      host.note(dv === 'cpu' ? MSG.sovitsCpuNote : MSG.sovitsNote);
      const st = await host.status();
      if (st && st.available === false) host.note(MSG.sovitsUnavailable);
      else if (st && st.device) host.note((st.device === 'cpu' ? MSG.sovitsCpuNote : MSG.sovitsNote));
    } catch (e) {}
  } else {
    host.note(MSG.edgeNote);
  }
}

/** 切换林离合成设备（cuda / cpu）。会存设置并停掉旧进程，下次合成按新设备重新载入。 */
export async function setDevice(v: string, host: VoiceHost, hasNote: boolean): Promise<void> {
  const dev = v === 'cpu' ? 'cpu' : 'cuda';
  try {
    await host.save('voice_sovits_device', dev);
  } catch (e) {}
  try { await host.stop(); } catch (e) {}
  if (!hasNote) return;
  const note = dev === 'cpu' ? MSG.sovitsCpuNote : MSG.sovitsNote;
  host.note(note);
  try {
    const st = await host.status();
    if (st && st.available === false) host.note(MSG.sovitsUnavailable);
  } catch (e) {}
  host.toast(dev === 'cpu' ? '已切换到 CPU 合成（已释放显存）' : '已切换到 GPU 显存合成');
}

/** 合成一句试听并播放 */
export async function preview(host: VoiceHost): Promise<void> {
  stats.previews++;
  if (R.active) stopReading(host);
  try {
    host.toast(MSG.previewToast);
    const p = await host.tts(MSG.previewLine);
    if (isOkPath(p)) {
      stats.plays++;
      host.play(playUrl(p), undefined, (e: Any) => host.alert(MSG.previewFail + '：' + String(e && e.message ? e.message : e)));
    } else {
      host.alert(p || MSG.previewFail);
    }
  } catch (e) {
    host.alert(MSG.previewFail + ': ' + e);
  }
}

/** 释放 Kurena 占的显存 */
export async function unload(host: VoiceHost): Promise<void> {
  stats.unloads++;
  if (R.active) stopReading(host);
  else { try { host.stopPlay && host.stopPlay(); } catch (e) {} }
  try {
    await host.stop();
    host.toast(MSG.unloadOk);
  } catch (e) {
    host.toast(MSG.unloadFail + ': ' + e);
  }
}

// ---------------------------------------------------------------- 音色档案
export type VoiceProfile = {
  id: string;
  name: string;
  persona: string;
  engine: string;
  edge: { voice: string };
  kurena: Record<string, any>;
  sovits: Record<string, any>;
  note: string;
  summary?: string;
};

export type ProfileStore = {
  active: string;
  /** 手动选中的内置音色（edge/kurena）；为空表示跟随当前档案 */
  builtin?: string;
  personas: string[];
  engines: string[];
  profiles: VoiceProfile[];
};

/** 拉取档案账本；失败退回空账本，不抛给界面 */
export async function loadStore(host: VoiceHost): Promise<ProfileStore> {
  try {
    const raw = await host.profiles();
    const list: VoiceProfile[] = Array.isArray(raw?.profiles) ? raw.profiles : [];
    return {
      active: raw?.active || '',
      builtin: raw?.builtin || '',
      personas: raw?.personas || ['global', 'work', 'none'],
      engines: raw?.engines || ['edge', 'kurena', 'sovits'],
      profiles: list,
    };
  } catch (e) {
    return { active: '', builtin: '', personas: ['global', 'work', 'none'], engines: ['edge', 'kurena', 'sovits'], profiles: [] };
  }
}

/** 当前激活档案（按 id 找），没有返回 null */
export function activeProfile(store: ProfileStore): VoiceProfile | null {
  return store.profiles.find((p) => p.id === store.active) || null;
}

/** 档案下拉文案：名字 + 一句话摘要 */
export function profileLabel(p: VoiceProfile): string {
  return p.summary ? `${p.name} · ${p.summary}` : p.name;
}

/** 激活指定档案；返回是否成功 */
export async function activate(host: VoiceHost, id: string): Promise<boolean> {
  try {
    const r = await host.profileActivate(id);
    return !r || r.ok !== false;
  } catch (e) {
    return false;
  }
}

/** 新建/更新档案；返回落盘后的档案 */
export async function saveProfile(host: VoiceHost, profile: Any): Promise<VoiceProfile | null> {
  try {
    return await host.profileSave(profile);
  } catch (e) {
    return null;
  }
}

/** 删除档案；返回是否删掉 */
export async function removeProfile(host: VoiceHost, id: string): Promise<boolean> {
  try {
    const r = await host.profileDelete(id);
    return !r || r.ok !== false;
  } catch (e) {
    return false;
  }
}

/** 把当前引擎 + 默认参数汇成一份新档案草稿（另存为用） */
export function draftFromEngine(engine: string, name: string): Any {
  return {
    id: '',
    name: name,
    persona: 'none',
    engine: engine === 'kurena' || engine === 'sovits' ? engine : 'edge',
    edge: { voice: 'zh-CN-XiaoxiaoNeural' },
    kurena: { voice: 'zh-CN-XiaoxiaoNeural', pitch: 0, index_rate: 0.6, protect: 0.33, f0: 'fcpe', rate: 0 },
    sovits: {},
    note: '',
  };
}

export type VoiceApi = {
  MSG: typeof MSG;
  stats: typeof stats;
  playUrl: typeof playUrl;
  isOkPath: typeof isOkPath;
  markPlan: typeof markPlan;
  speak: typeof speak;
  cleanForSpeech: typeof cleanForSpeech;
  splitForSpeech: typeof splitForSpeech;
  toggleRead: typeof toggleRead;
  setEngine: typeof setEngine;
  setDevice: typeof setDevice;
  preview: typeof preview;
  unload: typeof unload;
  loadStore: typeof loadStore;
  activeProfile: typeof activeProfile;
  profileLabel: typeof profileLabel;
  activate: typeof activate;
  saveProfile: typeof saveProfile;
  removeProfile: typeof removeProfile;
  draftFromEngine: typeof draftFromEngine;
  legacyOn: () => boolean;
  version: string;
};

export function install(): void {
  const w = window as unknown as Record<string, any>;
  w.__dfyVoice = {
    MSG,
    stats,
    playUrl,
    isOkPath,
    markPlan,
    speak,
    cleanForSpeech,
    splitForSpeech,
    toggleRead,
    setEngine,
    setDevice,
    preview,
    unload,
    loadStore,
    activeProfile,
    profileLabel,
    activate,
    saveProfile,
    removeProfile,
    draftFromEngine,
    legacyOn: () => {
      try {
        return w.__DFY_LEGACY_VOICE === true || localStorage.getItem('dfy_voice_legacy') === '1';
      } catch {
        return w.__DFY_LEGACY_VOICE === true;
      }
    },
    version: '0.2.0'
  } as VoiceApi;
}