/**
 * pywebview 桥接层。
 *
 * 旧前端直接裸调 window.pywebview.api.xxx，有四个问题：
 *   1) 桥还没注入时就调用 -> TypeError，整段逻辑直接断
 *   2) 没有任何超时，Python 卡住 -> 前端永久 pending
 *   3) 并发无上限，Python 侧同时被塞几十个调用，线程池打满
 *   4) 报错信息只有 "undefined is not a function"，看不出是哪个方法
 *
 * 这里统一收口：就绪等待、并发信号量、超时、明确的错误类型。
 */

export type BridgeKind = 'not-ready' | 'timeout' | 'failed' | 'missing';

export class BridgeError extends Error {
  kind: BridgeKind;
  method: string;
  constructor(kind: BridgeKind, method: string, message: string) {
    super(message);
    this.name = 'BridgeError';
    this.kind = kind;
    this.method = method;
  }
}

type ApiMap = Record<string, (...args: unknown[]) => Promise<unknown>>;

const MAX_INFLIGHT = 4;
const DEFAULT_TIMEOUT = 20_000;

let apiRef: ApiMap | null = null;
let readyPromise: Promise<void> | null = null;
let inflight = 0;
const waiting: Array<() => void> = [];

function detect(): ApiMap | null {
  const w = window as unknown as { pywebview?: { api?: ApiMap } };
  return w.pywebview && w.pywebview.api ? w.pywebview.api : null;
}

export function isReady(): boolean {
  return apiRef !== null || detect() !== null;
}

export function whenReady(timeoutMs = 20_000): Promise<void> {
  const now = detect();
  if (now) {
    apiRef = now;
    return Promise.resolve();
  }
  if (readyPromise) return readyPromise;

  readyPromise = new Promise<void>((resolve, reject) => {
    const started = Date.now();
    const timer = window.setInterval(() => {
      const api = detect();
      if (api) {
        apiRef = api;
        window.clearInterval(timer);
        resolve();
        return;
      }
      if (Date.now() - started > timeoutMs) {
        window.clearInterval(timer);
        readyPromise = null; // 允许后续重试
        reject(new BridgeError('not-ready', '*', `pywebview 桥在 ${timeoutMs}ms 内未就绪`));
      }
    }, 50);
  });
  return readyPromise;
}

function acquire(): Promise<void> {
  if (inflight < MAX_INFLIGHT) {
    inflight++;
    return Promise.resolve();
  }
  return new Promise<void>((resolve) => {
    waiting.push(() => {
      inflight++;
      resolve();
    });
  });
}

function release(): void {
  inflight--;
  const next = waiting.shift();
  if (next) next();
}

export interface InvokeOptions {
  /** 毫秒，默认 20s。长任务（生图、语音、插件安装）务必显式放大 */
  timeout?: number;
  /** 额外重试次数，默认 0。只对 timeout / not-ready 生效 */
  retry?: number;
}

export async function invoke<T = unknown>(
  method: string,
  args: unknown[] = [],
  opts: InvokeOptions = {}
): Promise<T> {
  const timeout = opts.timeout ?? DEFAULT_TIMEOUT;
  const retry = opts.retry ?? 0;

  for (let attempt = 0; ; attempt++) {
    await whenReady(Math.min(timeout, 20_000));
    const api = apiRef ?? detect();
    if (!api) throw new BridgeError('not-ready', method, 'pywebview 桥未就绪');

    const fn = api[method];
    if (typeof fn !== 'function') {
      throw new BridgeError('missing', method, `后端没有暴露 ${method}()`);
    }

    await acquire();
    try {
      const result = await new Promise<unknown>((resolve, reject) => {
        let settled = false;
        const timer = window.setTimeout(() => {
          if (settled) return;
          settled = true;
          reject(new BridgeError('timeout', method, `${method}() 超过 ${timeout}ms 未返回`));
        }, timeout);

        Promise.resolve()
          .then(() => fn.apply(api, args))
          .then((v) => {
            if (settled) return;
            settled = true;
            window.clearTimeout(timer);
            resolve(v);
          })
          .catch((e: unknown) => {
            if (settled) return;
            settled = true;
            window.clearTimeout(timer);
            const msg = e instanceof Error ? e.message : String(e);
            reject(new BridgeError('failed', method, `${method}() 失败：${msg}`));
          });
      });
      return result as T;
    } catch (e) {
      const err = e as BridgeError;
      const transient = err.kind === 'timeout' || err.kind === 'not-ready';
      if (!transient || attempt >= retry) throw err;
    } finally {
      release();
    }
  }
}

/** 便捷写法：api.save_setting('a','b') */
export const api = new Proxy({} as Record<string, (...args: unknown[]) => Promise<unknown>>, {
  get(_t, prop: string) {
    return (...args: unknown[]) => invoke(prop, args);
  }
});

/** 把桥接能力挂到 window，方便 legacy 代码与调试面板复用 */
export function exposeForDebug(): void {
  (window as unknown as { DFY: unknown }).DFY = {
    get api() {
      return api;
    },
    invoke,
    whenReady,
    isReady
  };
}