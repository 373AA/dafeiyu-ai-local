/**
 * 构建前自检：把这次踩过的两个坑钉死，让它们在构建阶段就炸，而不是在界面上"看起来生效了"。
 *
 * 1. legacy-app.js 必须能过语法解析。改 fetch / 流式解析这类大段替换时最容易少个 catch，
 *    而浏览器对语法错误的处理是"整份脚本静默不执行"——现象是界面照常、改动全无。
 * 2. index.html 里不许再出现内联应用脚本。整套 UI 只能有一份实现（public/legacy-app.js）。
 *    两份经典脚本里的顶层 const/let 会互相判重，后加载的那份整份作废。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import vm from 'node:vm';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const fails = [];

const legacyPath = resolve(root, 'public/legacy-app.js');
const legacy = readFileSync(legacyPath, 'utf8');
try {
  new vm.Script(legacy, { filename: legacyPath });
} catch (e) {
  fails.push(`legacy-app.js 语法错误：${e.message}\n  ${String(e.stack || '').split('\n')[1] || ''}`);
}

const html = readFileSync(resolve(root, 'index.html'), 'utf8');
const inlineScripts = [...html.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/g)];
for (const m of inlineScripts) {
  const body = m[1].trim();
  if (body.length > 2000) {
    fails.push(`index.html 里有 ${body.length} 字节的内联脚本，应用脚本必须只在 legacy-app.js 里`);
  }
}
if (!/src="\.\/legacy-app\.js"/.test(html)) {
  fails.push('index.html 没有引用 ./legacy-app.js');
}

if (fails.length) {
  console.error('\n✗ 构建前自检未通过：');
  for (const f of fails) console.error('  - ' + f);
  process.exit(1);
}
console.log(`✓ 构建前自检通过（legacy-app.js ${(Buffer.byteLength(legacy) / 1024).toFixed(0)} kB，无内联应用脚本）`);