// 请求体怎么拼：把 send() 里那段"组装 _body"搬出来。
//
// 这一段看着只是拼个对象，但里面藏了四个坑，每个都曾经导致过"模型不干活"或"贵得离谱"：
// 1) 不带 tools，模型不会吐标准 tool_calls，只会把"我想读文件"写进正文；
// 2) 只带 tools 不够，人格提示里"像发微信一两句"会把模型压成纯聊天，得补一句能力说明；
// 3) 图片只能挂在"这一轮"的用户消息上，挂进历史的话每轮都要重发 base64；
// 4) 思考链和正文共用 num_predict 预算，预算小了正文只剩几个字。
//
// 所以这里保持和老实现完全相同的顺序与副作用（会就地改传入的 options），
// 只是把判断集中到一处，并且能被 fixture 直接验证。

/* eslint-disable @typescript-eslint/no-explicit-any */
type Any = any;

export type BuildOptions = { num_ctx: number; temperature: number; num_predict?: number; [k: string]: any };

export type BuildIn = {
  model: string;
  /** 系统提示词（可能为空） */
  sysInject: string;
  /** 云端前缀缓存用：每轮会变的动态上下文（见 prompt.ts PromptOut.tail）。有值就追加成末尾一条 system */
  tail?: string;
  /** 历史消息（已经过 history 模块裁剪） */
  hist: Any[];
  /** 工具 schema；空/未定义就不注入 */
  tools: Any[] | null;
  /** 这一轮的图片 base64 */
  imgs: string[];
  /** 会被就地修改（num_predict 可能被抬到 3000） */
  options: BuildOptions;
  keepAlive: string;
  /** 模型支不支持思考链 */
  thinkCapable: boolean;
  /** 用户开关：深度思考 */
  thinkOn: boolean;
  /** 这个模型关掉思考会不会把"想的过程"漏进正文（qwen3 / R1 这一代） */
  leaksNoThink: boolean;
};

export type BuildOut = {
  body: Any;
  /** 便于排查：这轮到底注入了什么 */
  notes: { toolHint: boolean; imgs: number; think?: boolean; numPredict: number };
};

export const TOOL_HINT =
  '\n\n【你能动手】你手上有本机工具（读文件、列目录、联网搜索、跑 Python、截屏、打开路径）。' +
  '要目录清单、文件内容、实时信息或计算结果时，直接调工具去拿，别凭记忆猜、也别让用户自己去看。';

export const stats = { builds: 0, toolHints: 0, withImgs: 0, thinkBoost: 0 };

export function buildBody(i: BuildIn): BuildOut {
  stats.builds++;
  const options = i.options;
  const body: Any = {
    model: i.model,
    messages: [...(i.sysInject ? [{ role: 'system', content: i.sysInject }] : []), ...i.hist],
    stream: true,
    keep_alive: i.keepAlive,
    options
  };

  let toolHint = false;
  // 带上工具清单，模型才会吐标准 tool_calls；同时补一句正面能力说明
  if (i.tools && i.tools.length) {
    body.tools = i.tools;
    const sys0 = body.messages[0];
    if (sys0 && sys0.role === 'system') sys0.content += TOOL_HINT;
    else body.messages.unshift({ role: 'system', content: TOOL_HINT.trim() });
    toolHint = true;
    stats.toolHints++;
  }

  // 图片只挂在"这一轮"的用户消息上
  if (i.imgs && i.imgs.length) {
    const lastM = body.messages[body.messages.length - 1];
    if (lastM && lastM.role === 'user') lastM.images = i.imgs;
    stats.withImgs++;
  }

  // 云端前缀缓存：动态上下文单独作为末尾一条 system（不能并进第一条 system，也不能拼进用户消息）。
  // 必须放在图片挂载之后——否则最后一条不是 user，本轮图片挂不上去。
  // 下一轮这条 system 不在历史里（历史只存 user/assistant/tool），所以前面整段「稳定系统词 + 历史」逐字不变，能命中缓存。
  if (i.tail) {
    body.messages.push({ role: 'system', content: i.tail });
  }

  // 思考链怎么传要分模型：会漏的那一代只能一直开着收、关的时候不显示
  let think: boolean | undefined;
  if (i.thinkCapable) {
    think = i.thinkOn || i.leaksNoThink;
    body.think = think;
    // 思考链和正文共用 num_predict：不抬到 3000，正文会被思考吃光
    if (!options.num_predict || options.num_predict < 3000) {
      options.num_predict = 3000;
      stats.thinkBoost++;
    }
  }

  return {
    body,
    notes: { toolHint, imgs: (i.imgs || []).length, think, numPredict: options.num_predict || 0 }
  };
}

export function install(): void {
  const w = window as unknown as Record<string, any>;
  w.__dfyRequest = {
    buildBody,
    TOOL_HINT,
    stats,
    legacyOn: () => {
      try {
        return w.__DFY_LEGACY_REQUEST === true || localStorage.getItem('dfy_request_legacy') === '1';
      } catch {
        return w.__DFY_LEGACY_REQUEST === true;
      }
    }
  };
}