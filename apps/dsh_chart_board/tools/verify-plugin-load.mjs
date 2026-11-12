#!/usr/bin/env node
/**
 * verify-plugin-load.mjs —— **动态**判据：把 apps 里所有声明 `dsh.client` 的 web 包放进
 * 同一个"真实 loader 语义"的 boot graph 里，逐包加载入口 bundle、取 exports、按 Cordis 判据验收。
 *
 * 与 check-client-plugin-shape.mjs（静态、逐包隔离）的分工：
 *   · 静态：一个包一个隔离环境，抓"导出形态不对"（2026-11-12 白屏事故那一类）；
 *   · 动态（本文件）：所有包共享一个模块表、按 inject/external 声明的依赖补 stub，
 *     连"两个包注册同一个模块 id（第二份脚本会在真实浏览器里抛 duplicate factory
 *     registration，整棵插件树一起挂）"这种**只有同处一室才暴露**的错也能抓到。
 *
 * 判据（与宿主逐字同源）：
 *   dsh-cordis-client-runner\lib\client.js::isDynamicCordisPlugin
 *   cordis\lib\index.js::resolve → plugin() 报错：invalid plugin, expect function or object with an "apply" method
 *
 * 用法：node apps/dsh_chart_board/tools/verify-plugin-load.mjs [--root <仓库根>]
 *   --root 是故障注入用的：把 <root>/apps/** 换成一份故意写坏的树，证明判据真能判红。
 * 退出码：0 = 全部通过／1 = 有 FAIL（点名包 + 文件 + 实际形态）。
 */
import { dirname, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  ReactStub,
  createHarness,
  cordisResolve,
  describeForm,
  discoverClientPackages,
  isCordisPlugin,
  stripClientSuffix,
} from './lib/client-loader.mjs'

const argv = process.argv.slice(2)
const rootFlag = argv.indexOf('--root')
const defaultRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..', '..')
const root = rootFlag === -1 ? defaultRoot : resolve(argv[rootFlag + 1])
const out = (line = '') => process.stdout.write(line + '\n')
const rel = (path) => relative(root, path).replaceAll('\\', '/')
let failures = 0

out('判据源：dsh-cordis-client-runner\\lib\\client.js::isDynamicCordisPlugin · cordis\\lib\\index.js::resolve')
out(`仓库根：${root}`)

/* ------------------------------------------------------------------------------------------------
 * 1) 组 boot graph：本仓 web 包 + 声明依赖的 stub（宿主自带的包在这里不存在，但真实客户端里有）
 * ---------------------------------------------------------------------------------------------- */

const records = discoverClientPackages(root)
const errors = records.filter((pkg) => pkg.error !== undefined)
const web = records.filter((pkg) => pkg.error === undefined && pkg.platform === 'web')
const skipped = records.filter((pkg) => pkg.error === undefined && pkg.platform !== 'web')

const rows = web.map((pkg) => ({
  id: pkg.name,
  dir: pkg.dir,
  inject: pkg.inject,
  external: pkg.external,
  rev: 'repo',
}))
const repoIds = new Set(rows.map((row) => row.id))
const stubIds = new Set()
const warnings = []
for (const pkg of web) {
  for (const dep of [...pkg.inject, ...pkg.external]) {
    const id = stripClientSuffix(dep)
    if (repoIds.has(id) || stubIds.has(id)) continue
    if (id.startsWith('@local/')) {
      // 本仓命名空间里的依赖却找不到包：真实客户端里 arriveGraphRow 会**静默跳过**它，
      // 等到插件 apply 要用 ctx.slots 之类时才炸。这里只 WARN（可能由别的仓/别的 bundle 提供）。
      warnings.push(`${pkg.name} 声明的依赖 ${id} 不在本仓 apps 的 dsh.client 包里（真实客户端里会被静默跳过）`)
      continue
    }
    stubIds.add(id)
  }
}

const harness = createHarness({
  graphRows: [...rows, ...[...stubIds].map((id) => ({ id, inject: [], external: [], rev: 'stub' }))],
  seeds: [['react', ReactStub]],
})
for (const id of stubIds) {
  harness.loader.factories.set(id, { factory: () => ({ name: `${id}:stub`, apply() {} }) })
}

out(`boot graph：${rows.length} 个本仓 web 包 + ${stubIds.size} 个声明依赖 stub（react 走平台 seed）`)
if (stubIds.size > 0) out(`  stub：${[...stubIds].sort().join(', ')}`)
if (skipped.length > 0) out(`  非 web 平台跳过：${skipped.map((p) => `${p.name}(${p.platform})`).join(', ')}`)
out()

/* ------------------------------------------------------------------------------------------------
 * 2) 逐包：像宿主一样先执行 bundle（整份脚本注册工厂），再 import 建 fiber 拿 exports
 * ---------------------------------------------------------------------------------------------- */

const results = []
for (const pkg of [...web].sort((left, right) => left.name.localeCompare(right.name))) {
  const registeredId = stripClientSuffix(pkg.name)
  let exports
  try {
    harness.runFile(pkg.clientPath, rel(pkg.clientPath))
  } catch (error) {
    failures += 1
    results.push({ pkg, ok: false, reason: `执行 bundle 抛错：${error && error.message ? error.message : String(error)}` })
    continue
  }
  if (!harness.loader.factories.has(registeredId)) {
    failures += 1
    results.push({ pkg, ok: false, reason: '执行完没有注册自己的入口 id（缺 window.__ModuleLoader__.load）' })
    continue
  }
  try {
    exports = await harness.loader.import(pkg.name)
  } catch (error) {
    failures += 1
    results.push({ pkg, ok: false, reason: `loader.import 抛错：${error && error.message ? error.message : String(error)}` })
    continue
  }
  const resolved = cordisResolve(exports)
  if (!resolved.ok) {
    failures += 1
    results.push({ pkg, ok: false, form: describeForm(exports), reason: resolved.message })
    continue
  }
  results.push({ pkg, ok: true, form: describeForm(exports) })
}

for (const detail of errors) {
  failures += 1
  out(`FAIL   ${detail.name}`)
  out(`       文件：${rel(detail.pkgPath)}`)
  out(`       理由：${detail.error}`)
}

for (const result of results) {
  if (result.ok) {
    out(`PASS   ${result.pkg.name}`)
    out(`       文件：${rel(result.pkg.clientPath)}  →  形态：${result.form}`)
  } else {
    out(`FAIL   ${result.pkg.name}`)
    out(`       文件：${rel(result.pkg.clientPath)}`)
    if (result.form !== undefined) out(`       形态：${result.form}`)
    out(`       理由：${result.reason}`)
  }
}
out()

/* ------------------------------------------------------------------------------------------------
 * 3) 跨包懒加载（看得见的功能改动背后的真实链路）：仪表台 → 看板
 * ---------------------------------------------------------------------------------------------- */

const consoleId = '@local/dsh-adata-console-ui'
const boardId = '@local/dsh-chart-board-ui'
if (repoIds.has(consoleId) && repoIds.has(boardId)) {
  try {
    const cross = await harness.loader.makeRequire(consoleId).async(boardId)
    const ok = cross !== null && typeof cross === 'object' && typeof cross.ChartBoardPanel === 'function'
    if (!ok) failures += 1
    out(`${ok ? 'PASS' : 'FAIL'}   跨包 require.async：${consoleId} → ${boardId}（ChartBoardPanel=${typeof cross?.ChartBoardPanel}）`)
  } catch (error) {
    failures += 1
    out(`FAIL   跨包 require.async：${error && error.message ? error.message : String(error)}`)
  }
}
out(`模块表：${harness.loader.factories.size} 个已注册 id，loadCache ${harness.loader.loadCache.size} 个已物化`)

/* ------------------------------------------------------------------------------------------------
 * 4) 自检：动态路径必须能对"缺 apply"判红（内存变异体，不碰仓库文件）
 * ---------------------------------------------------------------------------------------------- */

const MUTANTS = [
  { id: '@local/__mutant-no-apply-ui', factory: () => ({ Panel() {}, version: '1.0.0' }), expect: false },
  { id: '@local/__mutant-function-ui', factory: () => (ctx) => void ctx, expect: true },
  { id: '@local/__mutant-forgot-return-ui', factory: () => {}, expect: false },
]
let mutantsMatched = 0
for (const mutant of MUTANTS) {
  harness.loader.factories.set(mutant.id, { factory: mutant.factory })
  const value = await harness.loader.materialize(mutant.id, mutant.id)
  const judged = isCordisPlugin(value)
  if (judged === mutant.expect) mutantsMatched += 1
  else {
    failures += 1
    out(`SELFTEST FAILED  变异体 ${mutant.id}：expect=${mutant.expect} actual=${judged}（${describeForm(value)}）`)
  }
}
out()
out(`SELFTEST ${mutantsMatched === MUTANTS.length ? 'PASS' : 'FAILED'}  ${mutantsMatched}/${MUTANTS.length}（内存变异体：缺 apply / 函数形态 / 忘 return）`)

for (const warning of warnings) out(`WARN   ${warning}`)
out()
const totalPackages = web.length + errors.length
const passedPackages = results.filter((result) => result.ok).length
out(`${failures === 0 ? 'RESULT PASS' : 'RESULT FAIL'}  ${passedPackages}/${totalPackages} 个包通过，${failures} 项失败`)
process.exit(failures === 0 ? 0 : 1)
