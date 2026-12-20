// 设置页外壳：打开/关闭、四个页签的显隐计划、主题解析、打开时读回哪些设置。
//
// 搬家边界（同 model.ts）：逻辑与顺序在模块，DOM 由 legacy 落。
// 这一层没有业务状态，只有"该把哪些元素设成什么"。
//
// 老实现一行没删：legacy-app.js 的 openSettings / switchTab / applyTheme / setThemeMode
// 都先看 window.__dfySettings 在不在。强制回退：localStorage.dfy_settings_legacy='1'。

export type TabPlan = {
  stabs: { id: string; on: boolean }[];
  pages: { id: string; display: string }[];
  updateRow: string;
  run: 'persona' | 'cloud' | 'tools' | 'policy' | null;
};

export const stats = { opens: 0, tabs: 0, themes: 0, reads: 0, since: Date.now() };

/** 设置页两张头像的选中边框：选中的那点亮，另一个透明。 */
export function avatarBorders(cur: string): [string, string] {
  return [cur === 'avatar.jpg' ? 'var(--accent)' : 'transparent', cur === 'avatar2.jpg' ? 'var(--accent)' : 'transparent'];
}

/**
 * 打开设置页时读回三个开关。顺序必须照老代码：先把 autoCheck 和 autoUpdate 两个都读完，
 * 才开始落 DOM —— 所以第二个读失败时，第一个也不会落（老行为如此，别"顺手修好"）。
 * 语音引擎是第三次读，读完立刻落。
 */
export async function readState(
  api: any,
  apply: (what: 'autoCheck' | 'autoUpdate' | 'voiceEngine', value: any) => void
): Promise<{ ok: boolean; autoCheck: boolean | null; autoUpdate: boolean | null; voiceEngine: string | null }> {
  const st = { ok: true, autoCheck: null as boolean | null, autoUpdate: null as boolean | null, voiceEngine: null as string | null };
  stats.reads++;
  try {
    const ac = await api.load_setting('autoCheck');
    const au = await api.load_setting('autoUpdate');
    st.autoCheck = ac === '1';
    st.autoUpdate = au === '1';
    apply('autoCheck', st.autoCheck);
    apply('autoUpdate', st.autoUpdate);

    const ve = await api.load_setting('voice_engine');
    st.voiceEngine = ve === 'kurena' || ve === 'sovits' ? ve : 'edge';
    apply('voiceEngine', st.voiceEngine);
  } catch (e) {
    st.ok = false;
  }
  return st;
}

/**
 * 切换页签：四个 stab 的 on 类、四个 page 的 display、程序更新那一行的显隐，
 * 以及切到该页后要拉什么数据。display 用 '' / 'none' 是照抄老写法，别改成 'block'。
 */
export function tabPlan(t: string): TabPlan {
  const plan: TabPlan = {
    stabs: [
      { id: 'stab-general', on: t === 'general' },
      { id: 'stab-persona', on: t === 'persona' },
      { id: 'stab-cloud', on: t === 'cloud' },
      { id: 'stab-tools', on: t === 'tools' },
      { id: 'stab-policy', on: t === 'policy' },
    ],
    pages: [
      { id: 'page-general', display: t === 'general' ? '' : 'none' },
      { id: 'page-persona', display: t === 'persona' ? '' : 'none' },
      { id: 'page-cloud', display: t === 'cloud' ? '' : 'none' },
      { id: 'page-tools', display: t === 'tools' ? '' : 'none' },
      { id: 'page-policy', display: t === 'policy' ? '' : 'none' },
    ],
    // 程序更新那块是各页共用的，审计页里塞在列表下面反而碍事，切走时藏起来
    updateRow: t === 'tools' ? 'none' : '',
    run: t === 'persona' ? 'persona' : t === 'cloud' ? 'cloud' : t === 'tools' ? 'tools' : t === 'policy' ? 'policy' : null,
  };
  stats.tabs++;
  return plan;
}

/** auto 跟随系统，其余照字面。 */
export function themeResolve(mode: string, prefersDark: boolean): string {
  if (mode === 'auto') return prefersDark ? 'dark' : 'light';
  return mode;
}

/** 切主题：先算、再涂、再标按钮、最后存。顺序别换 —— 存失败不该影响已经生效的外观。 */
export function setTheme(
  mode: string,
  host: { prefersDark(): boolean; paint(t: string): void; mark(m: string): void; save(m: string): void }
): void {
  const t = themeResolve(mode, host.prefersDark());
  host.paint(t);
  host.mark(mode);
  host.save(mode);
  stats.themes++;
}

export function legacyOn(): boolean {
  try {
    if ((window as any).__DFY_LEGACY_SETTINGS) return true;
    return localStorage.getItem('dfy_settings_legacy') === '1';
  } catch (e) {
    return false;
  }
}

// ==== 设置页小项（第三十块）====
// 只搬「取值规则 + 文案」：changeEngine / saveMutterMin / saveAiName / showMemory / clearMemory / copyAccount
// 的 DOM 读写与 alert 时序仍在 legacy，模块负责决定存什么、显示什么字。

export const MSG = {
  readFail: '读取记忆失败',
  cleared: '记忆已清空',
  clearFail: '清空失败',
  emptyMemory: '（还没有记住任何事，多聊聊它就会记住你）',
  copyFailTip: '复制失败，请手动选择',
  confirmClear: '确定清空大肥鱼对你的所有长期记忆吗？',
};

export const STATS2 = { fields: 0, copies: 0, memos: 0, search: 0 };

/** 单键保存：把「抛错要不要吞」留给调用方（老代码是 try 包住的） */
export function saveField(api: any, key: string, val: string): void {
  STATS2.fields++;
  api.save_setting(key, val);
}

/** 提醒间隔：空值回落到 20（老写法 `value||'20'`，'0' 也算真值） */
export function mutterMin(v: string): string {
  return v || '20';
}

export function aiName(v: string): string {
  return v.trim();
}

/** 账号复制：句柄统一加 @，提示文案二选一 */
export function copyHandle(txt: string): string {
  STATS2.copies++;
  return '@' + txt;
}

export function copyTip(ok: boolean, handle: string): string {
  return ok ? '已复制 ' + handle : MSG.copyFailTip;
}

/** 记忆弹窗正文：facts 逐行，空则给一句引导语 */
export function memoryText(m: any): string {
  STATS2.memos++;
  const facts = (m && m.facts ? m.facts : []).join('\n') || MSG.emptyMemory;
  return '📒 大肥鱼记住的事：\n\n' + facts;
}

export type SearchPlan = { cls: string[]; text: string; title: string };

/** 联网按钮三态：off / ok / warn / on。class 与文案必须成对，别只改一边 */
export function searchPlan(kind: string, note: string, on: boolean): SearchPlan {
  STATS2.search++;
  if (!on) return { cls: [], text: '离线', title: '联网已关闭（点一下开启，开启后会自动判断什么时候该搜）' };
  if (kind === 'ok') return { cls: ['on', 'ok'], text: '联网 ✓', title: note || '已联网搜索' };
  if (kind === 'warn') return { cls: ['on', 'warn'], text: '联网 ⚠', title: note || '联网搜索失败' };
  return { cls: ['on'], text: '联网', title: '联网已开启：会自动判断是否需要搜索' + (note ? '｜' + note : '') };
}

export type SearchTogglePlan = { label: string; saveVal: string; barTip: string; doneTip: string };

/** 点一下联网按钮：按钮文案 + 存什么值 + 进度条两段提示（动画时序仍留 legacy） */
export function searchTogglePlan(on: boolean): SearchTogglePlan {
  return {
    label: on ? '联网' : '离线',
    saveVal: on ? '1' : '0',
    barTip: on ? '正在开启联网（开启后会自动判断何时该搜）...' : '正在切换为离线模式...',
    doneTip: on ? '联网已开启 ✓ 会自动判断何时该搜' : '已切换离线 ✓',
  };
}

export type WbPlan = { label: string; stop: boolean; call: 'wb_reset' | 'wb_cancel'; tip: string };

/** 工作模式开关：开=重置并提示，关=取消并提示。wbStop 的极性照抄老代码（开=false） */
export function wbPlan(on: boolean): WbPlan {
  return on
    ? {
        label: '工作模式（点我停）',
        stop: false,
        call: 'wb_reset',
        tip: '🖥 工作模式已开启：用读图模型看屏幕。每步操作会先问你确认再执行；随时点上面按钮停，停止会立即中断模型。',
      }
    : { label: '工作模式', stop: true, call: 'wb_cancel', tip: '⏹ 工作模式已停止' };
}

export function install() {
  (window as any).__dfySettings = {
    avatarBorders,
    readState,
    tabPlan,
    themeResolve,
    setTheme,
    MSG,
    saveField,
    mutterMin,
    aiName,
    copyHandle,
    copyTip,
    memoryText,
    searchPlan,
    searchTogglePlan,
    wbPlan,
    stats,
    stats2: STATS2,
    legacyOn,
    version: '0.1.0',
  };
}