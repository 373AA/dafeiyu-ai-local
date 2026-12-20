/**
 * 全局错误隔离。
 *
 * 目标不是"不报错"，而是：任何一处报错都不许把整页拖死，并且事后能查到。
 * - 捕获 window.onerror / unhandledrejection
 * - 内存里留最近 50 条，localStorage 留最近 30 条（刷新后还在）
 * - 节流批量写后端日志 G:\dafeiyu\logs\ui-error.log
 * - 后端没实现 log_ui_error 时静默降级，不产生递归报错
 */

import { invoke, whenReady } from '../bridge/api';

export interface UiError {
  at: number;
  kind: string;
  message: string;
  detail?: string;
}

const MEM_MAX = 50;
const LS_KEY = 'dfy_ui_errors_v1';
const LS_MAX = 30;

export const recentErrors: UiError[] = [];

let outbox: UiError[] = [];
let flushTimer: number | null = null;
let logging = false;

function persist(): void {
  try {
    const keep = recentErrors.slice(-LS_MAX);
    localStorage.setItem(LS_KEY, JSON.stringify(keep));
  } catch {
    /* 存满了或隐私模式，忽略 */
  }
}

export function loadPersisted(): void {
  try {
    const raw = localStorage.getItem(LS_KEY);
    if (!raw) return;
    const arr = JSON.parse(raw) as UiError[];
    if (Array.isArray(arr)) recentErrors.push(...arr.slice(-LS_MAX));
  } catch {
    /* 坏数据直接丢 */
  }
}

function scheduleFlush(): void {
  if (flushTimer !== null) return;
  flushTimer = window.setTimeout(() => {
    flushTimer = null;
    void flush();
  }, 1200);
}

async function flush(): Promise<void> {
  if (logging || outbox.length === 0) return;
  logging = true;
  const batch = outbox;
  outbox = [];
  try {
    await whenReady(5_000);
    for (const item of batch) {
      try {
        await invoke('log_ui_error', [item.kind, item.message, item.detail ?? ''], { timeout: 4_000 });
      } catch {
        /* 后端还没有这个方法，或已退出，直接放弃这一批 */
        break;
      }
    }
  } catch {
    /* 桥不可用：只留本地 */
  } finally {
    logging = false;
  }
}

export function report(kind: string, message: string, detail = ''): UiError {
  const item: UiError = { at: Date.now(), kind, message: String(message).slice(0, 2000), detail: detail.slice(0, 8000) };
  recentErrors.push(item);
  if (recentErrors.length > MEM_MAX) recentErrors.splice(0, recentErrors.length - MEM_MAX);
  persist();
  outbox.push(item);
  scheduleFlush();
  // 保留原生表现，方便 DevTools 里看
  // eslint-disable-next-line no-console
  console.error(`[${kind}] ${message}`, detail);
  return item;
}

export function installErrorGuards(): void {
  loadPersisted();

  window.addEventListener('error', (e: ErrorEvent) => {
    report('error', e.message || 'unknown error', `${e.filename || ''}:${e.lineno || 0}:${e.colno || 0}\n${e.error?.stack || ''}`);
  });

  window.addEventListener('unhandledrejection', (e: PromiseRejectionEvent) => {
    const r = e.reason as { message?: string; stack?: string } | string | undefined;
    const msg = typeof r === 'string' ? r : r?.message || String(r);
    report('rejection', msg, typeof r === 'object' && r ? r.stack || '' : '');
  });
}

/** 供 UI 侧做崩溃兜底：包一层，出错时返回 fallback 而不是让整段逻辑中断 */
export function guard<T>(label: string, fn: () => T, fallback: T): T {
  try {
    return fn();
  } catch (e) {
    report('guard', `${label}: ${e instanceof Error ? e.message : String(e)}`, e instanceof Error ? e.stack || '' : '');
    return fallback;
  }
}

export async function guardAsync<T>(label: string, fn: () => Promise<T>, fallback: T): Promise<T> {
  try {
    return await fn();
  } catch (e) {
    report('guardAsync', `${label}: ${e instanceof Error ? e.message : String(e)}`, e instanceof Error ? e.stack || '' : '');
    return fallback;
  }
}

/** 给调试用：window.DFY.errors() */
export function listErrors(): UiError[] {
  return recentErrors.slice();
}