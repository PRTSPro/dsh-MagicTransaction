#!/usr/bin/env node
/**
 * build-indicator-chunk.mjs —— 把 indicators/ 编译成客户端 chunk（ui/client.indicators.js）。
 *
 * 为什么需要这一步：浏览器读不到仓库文件系统；指标库必须落成一个 client chunk，
 * 由 `require.async('./client.indicators.js')` 取（与 client.vendor-klinecharts.js 同一外壳）。
 *
 * 用法：
 *   node apps/dsh_chart_board/tools/build-indicator-chunk.mjs            # 生成
 *   node apps/dsh_chart_board/tools/build-indicator-chunk.mjs --check    # 只校验不写（判据用）
 *
 * 判据（可证伪）：
 *   - 每个 `<market>/<family>/*.json` 的 id/family/market/kind/engine/params 合法；
 *   - engine=cb 的 calc 文件存在，且是 `export default function calc(bars, params)` 形态；
 *   - 族 README 必须提到族内**每个**变体 id；市场 README 必须提到**每个**族文件夹名；
 *   - chunk 里写入 sourceHash，Host 端 `/chart-board/api/indicators` 算同一个 hash 比对。
 */
import { createHash } from 'node:crypto'
import { readFileSync, readdirSync, writeFileSync, statSync } from 'node:fs'
import { join, dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { hashLibrary, LIBRARY_DIR } from './lib/library-hash.mjs'

const args = process.argv.slice(2)
const CHECK_ONLY = args.includes('--check')

const hereDir = dirname(fileURLToPath(import.meta.url))
const pkgDir = resolve(hereDir, '..')
const outFile = join(pkgDir, 'ui', 'client.indicators.js')

const KINDS = new Set(['pane', 'overlay'])
const ENGINES = new Set(['cb', 'kc'])
const FIGURE_TYPES = new Set(['line', 'bar'])
const PARAM_TYPES = new Set(['int', 'float'])

const errors = []
const fail = (msg) => errors.push(msg)

function readJson(p) {
  try {
    return JSON.parse(readFileSync(p, 'utf8'))
  } catch (err) {
    fail(`${p}：JSON 解析失败（${err.message}）`)
    return null
  }
}

function isNum(v) {
  return typeof v === 'number' && Number.isFinite(v)
}

function validateVariant(v, market, family, file) {
  const where = `${market}/${family}/${file}`
  if (!v || typeof v !== 'object') return fail(`${where}：内容不是对象`)
  for (const key of ['id', 'family', 'familyLabel', 'label', 'market', 'kind', 'engine', 'description']) {
    if (typeof v[key] !== 'string' || v[key].trim() === '') fail(`${where}：缺少字符串字段 ${key}`)
  }
  if (v.market !== market) fail(`${where}：market=${v.market} 与目录 ${market} 不一致`)
  if (v.family !== family) fail(`${where}：family=${v.family} 与目录 ${family} 不一致`)
  if (!/^[a-z][a-z0-9_]{1,40}$/.test(v.id || '')) fail(`${where}：id 必须匹配 ^[a-z][a-z0-9_]{1,40}$`)
  if (!KINDS.has(v.kind)) fail(`${where}：kind=${v.kind} 必须是 pane|overlay`)
  if (!ENGINES.has(v.engine)) fail(`${where}：engine=${v.engine} 必须是 cb|kc`)
  if (!Array.isArray(v.params) || v.params.length === 0) fail(`${where}：params 必须是非空数组（所有指标都要可调参）`)
  const seen = new Set()
  for (const p of v.params || []) {
    if (!p || typeof p.key !== 'string') { fail(`${where}：param 缺少 key`); continue }
    if (seen.has(p.key)) fail(`${where}：param key 重复 ${p.key}`)
    seen.add(p.key)
    if (!PARAM_TYPES.has(p.type)) fail(`${where}：param ${p.key} type=${p.type} 必须是 int|float`)
    if (!isNum(p.default) || !isNum(p.min) || !isNum(p.max) || !isNum(p.step)) {
      fail(`${where}：param ${p.key} 的 default/min/max/step 必须是有限数字`)
    } else if (p.min >= p.max) fail(`${where}：param ${p.key} 的 min >= max`)
    else if (p.default < p.min || p.default > p.max) fail(`${where}：param ${p.key} default=${p.default} 不在 [${p.min}, ${p.max}]`)
    else if (p.step <= 0) fail(`${where}：param ${p.key} step 必须 > 0`)
  }
  if (v.engine === 'cb') {
    if (typeof v.calc !== 'string' || !v.calc.endsWith('.calc.mjs')) fail(`${where}：engine=cb 必须给 calc=<name>.calc.mjs`)
    else {
      const cp = join(LIBRARY_DIR, market, family, v.calc)
      if (!statSync(cp, { throwIfNoEntry: false })) fail(`${where}：calc 文件不存在 ${v.calc}`)
    }
    if (!Array.isArray(v.figures) || v.figures.length === 0) fail(`${where}：engine=cb 必须给 figures 数组`)
    const fk = new Set()
    for (const f of v.figures || []) {
      if (!f || typeof f.key !== 'string') fail(`${where}：figure 缺少 key`)
      if (fk.has(f.key)) fail(`${where}：figure key 重复 ${f.key}`)
      fk.add(f.key)
      if (!FIGURE_TYPES.has(f.type)) fail(`${where}：figure ${f.key} type 必须是 line|bar`)
    }
  } else {
    if (typeof v.kcName !== 'string' || v.kcName.trim() === '') fail(`${where}：engine=kc 必须给 kcName`)
    if (!Array.isArray(v.kcParams) || v.kcParams.length !== (v.params || []).length) {
      fail(`${where}：engine=kc 的 kcParams 长度必须等于 params 长度`)
    } else {
      for (const k of v.kcParams) if (!seen.has(k)) fail(`${where}：kcParams 含未知参数 ${k}`)
    }
  }
  for (const l of v.lines || []) {
    if (!l || !isNum(l.value)) fail(`${where}：lines 项缺少数字 value`)
  }
  return v
}

function collectCalcSources() {
  const sources = new Map()
  const markets = readdirSync(LIBRARY_DIR, { withFileTypes: true }).filter((e) => e.isDirectory())
  const variants = []
  for (const m of markets) {
    const mdir = join(LIBRARY_DIR, m.name)
    const marketReadme = join(mdir, 'README.md')
    if (!statSync(marketReadme, { throwIfNoEntry: false })) fail(`${m.name}/：缺少市场 README.md`)
    const familyDirs = readdirSync(mdir, { withFileTypes: true }).filter((e) => e.isDirectory())
    for (const fam of familyDirs) {
      const fdir = join(mdir, fam.name)
      const freadme = join(fdir, 'README.md')
      const freadmeText = statSync(freadme, { throwIfNoEntry: false }) ? readFileSync(freadme, 'utf8') : ''
      if (!freadmeText) fail(`${m.name}/${fam.name}/：缺少 README.md（每族必须有 help 文档）`)
      const jsonFiles = readdirSync(fdir).filter((n) => n.endsWith('.json')).sort()
      if (jsonFiles.length === 0) fail(`${m.name}/${fam.name}/：没有 *.json 变体`)
      for (const jf of jsonFiles) {
        const v = readJson(join(fdir, jf))
        if (!v) continue
        validateVariant(v, m.name, fam.name, jf)
        if (freadmeText && !freadmeText.toLowerCase().includes(v.id.toLowerCase())) fail(`${m.name}/${fam.name}/README.md：未提到变体 id「${v.id}」`)
        variants.push({ market: m.name, family: fam.name, variant: v })
        if (v.engine === 'cb' && typeof v.calc === 'string') {
          const cp = join(fdir, v.calc)
          if (statSync(cp, { throwIfNoEntry: false })) {
            sources.set(`${m.name}/${fam.name}/${v.calc}`, readFileSync(cp, 'utf8'))
          }
        }
      }
    }
    const marketText = statSync(marketReadme, { throwIfNoEntry: false }) ? readFileSync(marketReadme, 'utf8') : ''
    for (const fam of familyDirs) {
      if (marketText && !marketText.includes(fam.name)) fail(`${m.name}/README.md：未提到族文件夹「${fam.name}」`)
    }
  }
  return { variants, sources }
}

const { variants, sources } = collectCalcSources()

// 全局 id 唯一
const byId = new Map()
for (const { market, family, variant } of variants) {
  if (byId.has(variant.id)) fail(`id 重复：${variant.id}（${byId.get(variant.id).market}/${byId.get(variant.id).family} 与 ${market}/${family}）`)
  else byId.set(variant.id, { market, family, variant })
}

// calc 源必须能塞进 IIFE：只接受 `export default function calc(...)`，且不得有 import
for (const [rel, src] of sources) {
  if (/^\s*import\s/m.test(src)) fail(`${rel}：calc 文件不得 import（会破坏打包内联）`)
  if (!/export\s+default\s+function\s+calc\s*\(/.test(src)) {
    fail(`${rel}：calc 必须是 \`export default function calc(bars, params) { ... }\``)
  }
}

if (errors.length > 0) {
  console.error(`指标库校验失败（${errors.length} 项）：`)
  for (const e of errors) console.error('  - ' + e)
  process.exit(1)
}

const { hash, files: fileCount, bytes } = hashLibrary()

// 组装 meta：按市场 → 族（order+label）→ 变体（order+id）
const markets = {}
for (const { market, family, variant } of variants) {
  const mk = (markets[market] ||= { market, families: [] })
  let fam = mk.families.find((f) => f.id === family)
  if (!fam) {
    fam = { id: family, label: variant.familyLabel || family, variants: [] }
    mk.families.push(fam)
  }
  if (fam.label !== (variant.familyLabel || family)) fail(`族 ${market}/${family} 内 familyLabel 不一致`)
  fam.variants.push({ ...variant })
}
for (const mk of Object.values(markets)) {
  mk.families.sort((a, b) => {
    const oa = Math.min(...a.variants.map((v) => v.order ?? 999))
    const ob = Math.min(...b.variants.map((v) => v.order ?? 999))
    return oa - ob || a.id.localeCompare(b.id)
  })
  for (const fam of mk.families) fam.variants.sort((a, b) => (a.order ?? 999) - (b.order ?? 999) || a.id.localeCompare(b.id))
}

// 内联 calc：去掉 `export default `，放进独立 IIFE，避免多个文件的 helper 重名
const calcChunks = []
for (const { market, family, variant } of variants) {
  if (variant.engine !== 'cb') continue
  const rel = `${market}/${family}/${variant.calc}`
  const src = sources.get(rel)
  const body = src.replace(/export\s+default\s+function\s+calc/, 'function calc')
  calcChunks.push(
    `    ${JSON.stringify(variant.id)}: (function () {\n` +
    `/* ---- ${rel} ---- */\n${body}\n        return calc;\n      })(),`,
  )
}

const header = `/**
 * client.indicators.js —— 加密指标库（**生成文件，请勿手改**）
 *
 * 由 \`tools/build-indicator-chunk.mjs\` 从 \`indicators/\` 编译生成。
 *   sourceHash = ${hash}
 *   files      = ${fileCount}
 *   variants   = ${variants.length}
 *   生成时间   = ${new Date().toISOString()}
 *
 * 改指标：改 indicators/<market>/<family>/ 下的 json/calc/README，然后重跑构建脚本。
 * Host 端 /chart-board/api/indicators 会返回实时 sourceHash；与这里不一致 ⇒ 页面提示需重建。
 */
window.__ModuleLoader__.load({
  id: '@local/dsh-chart-board-ui',
  chunk: 'client.indicators.js',
  factory: (require) => {
    var meta = ${JSON.stringify({ sourceHash: hash, builtAt: new Date().toISOString(), markets }, null, 2)};
    var calc = {
${calcChunks.join('\n')}
    };
    return { meta: meta, calc: calc };
  },
});
`

const outBytes = Buffer.byteLength(header, 'utf8')
if (CHECK_ONLY) {
  const existing = statSync(outFile, { throwIfNoEntry: false }) ? readFileSync(outFile, 'utf8') : ''
  const m = /sourceHash = ([0-9a-f]{64})/.exec(existing)
  if (!m) {
    console.error(`--check 失败：${outFile} 不存在或没有 sourceHash`)
    process.exit(1)
  }
  if (m[1] !== hash) {
    console.error(`--check 失败：chunk 已过期（built=${m[1]} current=${hash}），请重跑 build-indicator-chunk.mjs`)
    process.exit(1)
  }
  console.log(`ok --check files=${fileCount} variants=${variants.length} hash=${hash}`)
  process.exit(0)
}

writeFileSync(outFile, header, { encoding: 'utf8' })
console.log(
  `ok files=${fileCount} variants=${variants.length} families=${Object.values(markets).reduce((n, m) => n + m.families.length, 0)} ` +
  `bytes=${bytes} outBytes=${outBytes} hash=${hash}\n   out=${outFile}`,
)
