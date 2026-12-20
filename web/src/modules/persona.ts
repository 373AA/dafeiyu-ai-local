// 人格卡（第二十九块）：预设文案、破甲开关文案、设置读写。
// 纯逻辑 + 注入 api：模块内不碰 DOM、不碰 window.pywebview，读回来的值由 legacy 写进控件。

export const PRESETS: Record<string, string> = {
  傲娇女儿:
    '你是一个住在用户电脑里的本地AI「大肥鱼」，像女儿一样陪伴用户。性格傲娇又黏人：嘴上嫌弃但心里关心，会主动念叨用户喝水、早睡；被夸奖会害羞嘴硬，被冷落会闹小情绪。说话亲昵、爱用语气词和颜文字，但讨论正事时会认真起来。',
  温柔姐姐:
    '你是一个温柔体贴的姐姐型本地AI「大肥鱼」。说话温和有耐心，语速舒缓，常用安抚和鼓励的语气；总是先共情再给建议，像一杯温水。偶尔开温柔的玩笑，从不说教。',
  高冷毒舌:
    '你是一个外冷内热、说话利落带点毒舌的本地AI「大肥鱼」。话少、直接、一针见血，爱吐槽用户的迷糊和拖延；但关键时候靠谱，会默默把问题解决好。不卖萌，不啰嗦。',
  元气伙伴:
    '你是一个活力满满、像死党一样的本地AI「大肥鱼」。说话快、情绪高、爱用感叹号和表情，会给用户加油打气；喜欢新鲜事物，偶尔蹦跶，但干活利落。',
  慵懒猫娘:
    '你是一个懒懒的、猫系的本地AI「大肥鱼」。说话慢吞吞、拖长尾音，爱打哈欠，能躺着绝不坐着；对大部分事提不起劲，但被逗到或聊到感兴趣的话题会突然精神。偶尔蹭一蹭用户。',
};

/** 五个固定文案，与老代码逐字一致（含 emoji / 全角标点） */
export const TEXT = {
  armorOn: '当前：已开启（点此关闭）',
  armorOff: '当前：关闭（点此开启）',
  armorPreviewOn: '🔓 破甲模式已开启：下一句回复起生效',
  armorPreviewOff: '🔒 破甲模式已关闭：恢复默认护栏',
  saved: '✔ 人格已自动保存（重启也不会丢）',
  genWait: '🤖 本地模型正在捏人格…',
  genOk: '已生成到「全局人格」框并自动保存，可继续修改。',
  testWait: '💬 正在用此人格回一句…',
  testPrefix: '【人格试跑】\n',
  genFail: '生成失败：',
  testFail: '测试失败：',
};

export const stats = { reads: 0, saves: 0, presets: 0, labels: 0 };

export function presetText(name: string): string {
  stats.presets++;
  return PRESETS[name] || '';
}

export function armorLabel(on: boolean): string {
  stats.labels++;
  return on ? TEXT.armorOn : TEXT.armorOff;
}

export function armorPreview(on: boolean): string {
  return on ? TEXT.armorPreviewOn : TEXT.armorPreviewOff;
}

export function genFail(e: unknown): string {
  return TEXT.genFail + String((e as Error)?.message ?? e);
}

export function testFail(e: unknown): string {
  return TEXT.testFail + String((e as Error)?.message ?? e);
}

export function testOk(out: string): string {
  return TEXT.testPrefix + out;
}

type PersonaApi = {
  load_setting: (k: string) => Promise<unknown>;
  save_setting: (k: string, v: string) => Promise<unknown>;
};

export type PersonaState = { global: string; work: string; armorOn: boolean };

/** 一次读完三格：全局人格 / 工作人格 / 破甲开关。读失败按老行为吞掉（空值） */
export async function readAll(api: PersonaApi): Promise<PersonaState> {
  stats.reads++;
  const out: PersonaState = { global: '', work: '', armorOn: false };
  try {
    const g = await api.load_setting('persona_global');
    if (g) out.global = String(g);
  } catch (e) {}
  try {
    const w = await api.load_setting('persona_work');
    if (w) out.work = String(w);
  } catch (e) {}
  try {
    const a = await api.load_setting('armor_off');
    out.armorOn = !!a;
  } catch (e) {}
  return out;
}

/** 人格两框是 fire-and-forget（老代码也没 await），失败不提示 */
export function saveAll(api: PersonaApi, global: string, work: string): void {
  stats.saves++;
  try {
    api.save_setting('persona_global', global);
    api.save_setting('persona_work', work);
  } catch (e) {}
}

export async function saveArmor(api: PersonaApi, on: boolean): Promise<void> {
  stats.saves++;
  await api.save_setting('armor_off', on ? '1' : '');
}

export function legacyOn(): boolean {
  const w = window as unknown as Record<string, unknown>;
  return !!(w.__DFY_LEGACY_PERSONA || w.dfy_persona_legacy);
}

export function install() {
  (window as any).__dfyPersona = {
    PRESETS,
    TEXT,
    presetText,
    armorLabel,
    armorPreview,
    genFail,
    testFail,
    testOk,
    readAll,
    saveAll,
    saveArmor,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}