// 回退路径计数器。
//
// 17 处「模块优先 / 老代码 else」都挂着 legacyOn()，但它只回答「开关开没开」，
// 没人统计「到底被问过几次、有没有真回退」。于是有个说不清的状态：
// 老代码到底还有没有在跑？没有数字，只能靠猜。
//
// 这里统一给所有 __dfyXxx 门面包一层 legacyOn：调用一次 +1，返回 true +1。
// 不侵入任何模块内部，扫一遍 window 就行。

export type LegacyStat = { calls: number; on: number };

const store: Record<string, LegacyStat> = ((window as any).__dfyLegacyHits =
  (window as any).__dfyLegacyHits || {});

const seen = new WeakSet<object>();

function wrapAll(): number {
  const w = window as unknown as Record<string, any>;
  let n = 0;
  Object.keys(w).forEach((k) => {
    if (!/^__dfy[A-Z]/.test(k)) return;
    const m = w[k];
    if (!m || typeof m !== 'object' || typeof m.legacyOn !== 'function') return;
    if (seen.has(m)) return;
    const name = k.replace(/^__dfy/, '');
    if (!store[name]) store[name] = { calls: 0, on: 0 };
    const orig = m.legacyOn;
    // 原函数单独留一份：「当前哪些模块处于回退态」要用它查，不能走统计入口，否则污染计数
    m.__origLegacyOn = orig;
    m.legacyOn = function () {
      let v = false;
      try {
        v = !!orig.call(m);
      } catch {
        v = false;
      }
      store[name].calls++;
      if (v) store[name].on++;
      return v;
    };
    seen.add(m);
    n++;
  });
  return n;
}

export function installLegacyHits(): void {
  (window as any).__dfyLegacyWrapCount = wrapAll();
}

export function legacyHits(): { wrapped: number; stats: Record<string, LegacyStat>; on: string[] } {
  const w = window as unknown as Record<string, any>;
  const on: string[] = [];
  Object.keys(w).forEach((k) => {
    if (!/^__dfy[A-Z]/.test(k)) return;
    const m = w[k];
    if (m && typeof m.__origLegacyOn === 'function') {
      try {
        if (m.__origLegacyOn.call(m) === true) on.push(k.replace(/^__dfy/, ''));
      } catch {
        /* 查不动就当没开 */
      }
    }
  });
  return {
    wrapped: wrapAll(),
    stats: JSON.parse(JSON.stringify(store)),
    on
  };
}