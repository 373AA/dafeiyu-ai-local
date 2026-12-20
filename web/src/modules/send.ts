// 发送入口的路由判断。
//
// `send()` 开头那几十行其实只做四件事：判空/判忙、纯时间问题本地短路、联网搜索模式分流、
// 其余走正常聊天。这里把"该走哪条路"抽成纯函数，`send()` 只按结果执行。
//
// 老代码的两个隐含行为必须照抄：
// 1) 忙碌时 `_pendSticker` 被丢弃（老写法 `if((!text&&!stk)||busy){if(!busy)_pendSticker=stk;return}`，
//    busy 为真时那个 `if` 不成立，表情就没了）。
// 2) 「纯时间问题」如果本地取时间失败，会**继续往下**进联网搜索分支，所以路由返回的是一串候选步骤，
//    不是一个最终动作。

export const stats = { routes: 0, time: 0, web: 0, chat: 0, blocked: 0, since: Date.now() };

/** 纯时间问题：直接读本机时钟回答，不给模型猜的机会。 */
export const PURE_TIME_RE =
  /^[\s，。？?！!]*(?:现在|当前|今天|此刻)?(?:的)?(?:系统|本机|本地|精确|准确|具体)?(?:的)?(?:时间|几点|几点了|日期|几号|多少号|星期几|周几|礼拜几)[\s，。？?！!]*$/;

export function pureTimeQ(text: string): boolean {
  return PURE_TIME_RE.test(String(text == null ? '' : text).trim());
}

export type RouteState = {
  text: string;
  hasSticker: boolean;
  busy: boolean;
  webOn: boolean;
};

export type RoutePlan = {
  /** 依次尝试的步骤；空数组表示这一轮什么都不做。 */
  steps: ('time' | 'web' | 'chat')[];
  /** 被拦下的原因（steps 为空时才有值）。 */
  blockedBy: '' | 'empty' | 'busy';
  /** 老代码只在没忙的时候把表情还回去。 */
  keepSticker: boolean;
  pureTime: boolean;
};

export function route(s: RouteState): RoutePlan {
  stats.routes++;
  const text = String(s.text == null ? '' : s.text);
  const hasSticker = !!s.hasSticker;

  if ((!text.trim() && !hasSticker) || s.busy) {
    stats.blocked++;
    return {
      steps: [],
      blockedBy: s.busy ? 'busy' : 'empty',
      // 忙的时候老代码不回填表情（那行 if 不成立），空输入时才回填
      keepSticker: !s.busy,
      pureTime: false,
    };
  }

  const pt = pureTimeQ(text);
  const steps: ('time' | 'web' | 'chat')[] = [];
  // 带表情包发送时不走这两条短路：老代码两个分支都写了 `&&!stk`
  if (pt && !hasSticker) steps.push('time');
  if (s.webOn && !hasSticker) steps.push('web');
  steps.push('chat');

  if (steps[0] === 'time') stats.time++;
  else if (steps[0] === 'web') stats.web++;
  else stats.chat++;

  return { steps, blockedBy: '', keepSticker: false, pureTime: pt && !hasSticker };
}

export function legacyOn(): boolean {
  try {
    if ((window as any).__DFY_LEGACY_SEND) return true;
    return localStorage.getItem('dfy_send_legacy') === '1';
  } catch (e) {
    return false;
  }
}

export function install() {
  (window as any).__dfySend = {
    PURE_TIME_RE,
    pureTimeQ,
    route,
    stats,
    legacyOn,
    version: '0.1.0',
  };
}