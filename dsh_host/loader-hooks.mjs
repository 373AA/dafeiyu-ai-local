/**
 * 模块解析钩子：把插件的 `@deepseek-ai/*` 依赖重定向到本宿主的 shim。
 *
 * 为什么需要：插件装在 DSH 的 profile 里（E:\DSH-home\profiles\desktop\node_modules），
 * 它们 import 的内置包原本由 DSH 从 app 内部提供、磁盘上没有。Node 会从插件自身目录
 * 向上找 node_modules，够不到我们这里的 shim —— 所以在这一层截住。
 * 好处：完全不动 DSH 的目录，插件源码保持原样。
 *
 * 2026-11-20 补：只有 dsh-tools / dsh-home-paths / schemastery 三个手写 shim，
 * 插件一旦 import 别的内置包（dsh-llm、dsh-credentials、dsh-agent、dsh-session…）
 * 就直接 ERR_MODULE_NOT_FOUND，表现为「装上但加载不了」。所以加一条兜底：
 * shim 没有再落到真实 DSH 运行时里的那套 @deepseek-ai 包（D 盘 home，200+ 个齐全），
 * 这样插件拿到的是真实现，而不是我们编的假接口。
 */
import { existsSync, readFileSync } from 'node:fs'
import { join, dirname } from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HOST_DIR = dirname(fileURLToPath(import.meta.url))
const SHIM_ROOT = join(HOST_DIR, 'node_modules', '@deepseek-ai')
// 真实内置包所在目录（可用 DFY_SHIM_FALLBACK 覆盖；留空则关闭兜底）
const REAL_ROOT = process.env.DFY_SHIM_FALLBACK === ''
  ? ''
  : (process.env.DFY_SHIM_FALLBACK || 'D:/本地部署大肥鱼环境/dsh/profiles/desktop/node_modules/@deepseek-ai')
// 内置包的传递依赖（yaml / picomatch 之类）只在引擎自己那套 node_modules 里：
// profile 里的 @deepseek-ai 包都是 junction 指到引擎目录，按 junction 路径向上找
// 就找不到了。这里把引擎的 node_modules 作为解析兜底，省得往用户 profile 里塞链接。
const ENGINE_MODULES = process.env.DFY_RESOLVE_FALLBACK === ''
  ? ''
  : (process.env.DFY_RESOLVE_FALLBACK || 'D:/大肥鱼AI/dsh_web/node_modules')

let _engineRequire = null
function engineRequire() {
  if (!_engineRequire && ENGINE_MODULES && existsSync(ENGINE_MODULES)) {
    try { _engineRequire = createRequire(join(ENGINE_MODULES, 'noop.js')) } catch { _engineRequire = null }
  }
  return _engineRequire
}

const _exportsCache = new Map()

function readExports(pkgDir) {
  if (_exportsCache.has(pkgDir)) return _exportsCache.get(pkgDir)
  let pkg = null
  try {
    pkg = JSON.parse(readFileSync(join(pkgDir, 'package.json'), 'utf8'))
  } catch {
    pkg = null
  }
  _exportsCache.set(pkgDir, pkg)
  return pkg
}

/** 按 package.json 的 exports / main 把 `@scope/pkg/sub` 解析成磁盘文件 */
function resolveInPkg(pkgDir, subpath) {
  const pkg = readExports(pkgDir)
  if (!pkg) return ''
  const key = subpath ? `./${subpath}` : '.'
  const exp = pkg.exports
  if (exp !== undefined) {
    const table = typeof exp === 'string' || Array.isArray(exp) ? { '.': exp } : exp
    const target = table[key]
    if (target !== undefined) {
      const entry = typeof target === 'string' || Array.isArray(target) ? target : target.default
      const rel = Array.isArray(entry) ? entry[0] : entry
      if (typeof rel === 'string') {
        const abs = join(pkgDir, rel)
        if (existsSync(abs)) return abs
      }
    }
    // exports 里没写这个子路径就是私有子路径，不要瞎猜
    return ''
  }
  // 没有 exports：无子路径走 main，有子路径直接拼
  if (!subpath) {
    const main = pkg.main || 'index.js'
    const abs = join(pkgDir, main)
    return existsSync(abs) ? abs : ''
  }
  for (const cand of [`${subpath}.js`, `${subpath}.mjs`, `${subpath}/index.js`]) {
    const abs = join(pkgDir, cand)
    if (existsSync(abs)) return abs
  }
  return ''
}

function hit(path) {
  if (!path) return null
  return { url: pathToFileURL(path).href, shortCircuit: true, format: 'module' }
}

export async function resolve(specifier, context, nextResolve) {
  if (specifier.startsWith('@deepseek-ai/')) {
    const rest = specifier.slice('@deepseek-ai/'.length)
    const slash = rest.indexOf('/')
    const name = slash === -1 ? rest : rest.slice(0, slash)
    const sub = slash === -1 ? '' : rest.slice(slash + 1)

    // 1) 手写 shim 优先（它们是有意为之的最小实现，不能被动到真实包替换）
    if (!sub) {
      const shim = join(SHIM_ROOT, name, 'index.js')
      if (existsSync(shim)) return hit(shim)
    }

    // 2) 兜底到真实 DSH 内置包
    if (REAL_ROOT) {
      const pkgDir = join(REAL_ROOT, name)
      if (existsSync(pkgDir)) {
        const r = hit(resolveInPkg(pkgDir, sub))
        if (r) return r
      }
    }
  }

  try {
    return await nextResolve(specifier, context)
  } catch (err) {
    // 3) 真解析不到时，去引擎那份 node_modules 里找（只兜底，不覆盖正常解析）
    const req = engineRequire()
    if (req && !specifier.startsWith('node:') && !specifier.startsWith('file:')) {
      try {
        const abs = req.resolve(specifier)
        // 不要硬塞 format：yaml 这类包是 CJS，按 ESM 处理会丢命名导出
        const fmt = abs.endsWith('.mjs') ? 'module' : undefined
        return { url: pathToFileURL(abs).href, shortCircuit: true, ...(fmt ? { format: fmt } : {}) }
      } catch {}
    }
    throw err
  }
}
