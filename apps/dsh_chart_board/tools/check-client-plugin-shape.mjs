#!/usr/bin/env node
/**
 * check-client-plugin-shape.mjs —— **静态**判据：apps 里每个声明 `dsh.client` 的包，
 * 它导出的东西到底能不能被 DSH 当成 Cordis 插件挂上？
 *
 * 事故来源（2026-11-12）：`@local/dsh-chart-board-ui` 的 client.js 工厂返回了一个普通对象
 * （只有 ChartBoardPanel/version/loadVendor，没有 apply），宿主把它当插件条目交给 Cordis：
 *   Failed to load plugins
 *   invalid plugin, expect function or object with an "apply" method, received object
 * ⇒ 整个客户端插件树加载失败、仪表台白屏。当时 17 项 verify-chunk 全绿，
 *   因为它只验"chunk 能不能加载"，不验"导出的东西是不是插件"。
 *
 * 本判据 = 对每个包**在隔离环境里真跑一遍入口 bundle**，然后按 DSH 自己的判据验收：
 *   · dsh-cordis-client-runner\lib\client.js::isDynamicCordisPlugin
 *   · cordis\lib\index.js::resolve（plugin() 内部，报错源头）
 * 入口 exports 必须是「函数」或「对象且 apply 是函数」；undefined/null/缺 apply 一律判红。
 *
 * 用法：
 *   node apps/dsh_chart_board/tools/check-client-plugin-shape.mjs            # 扫描整个 apps/
 *   node apps/dsh_chart_board/tools/check-client-plugin-shape.mjs --root <仓库根>
 *                                                                            # 扫别的树（故障注入用）
 *   node apps/dsh_chart_board/tools/check-client-plugin-shape.mjs --self-test  # 只看内存夹具
 *   node apps/dsh_chart_board/tools/check-client-plugin-shape.mjs --fixture object-no-apply
 *                                                                            # 只跑一个夹具（演示判红）
 * 退出码：0 = 全部通过（SKIP 不算失败）／1 = 有 FAIL 或夹具预期不符。
 */
import { dirname, resolve } from 'node:path'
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
const hasFlag = (name) => argv.includes(name)
const flagValue = (name) => {
  const index = argv.indexOf(name)
  return index === -1 ? undefined : argv[index + 1]
}
const defaultRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..', '..')
const root = flagValue('--root') === undefined ? defaultRoot : resolve(flagValue('--root'))

/* ------------------------------------------------------------------------------------------------
 * 单包验收：跑入口 bundle → 取 exports → 按真实判据判形态
 * ---------------------------------------------------------------------------------------------- */

/**
 * @param {object} pkg discoverClientPackages 的 record（或夹具构造的同形对象）
 * @param {{source?:string, filename?:string}} [inline] 夹具用：直接给源码，不读盘
 */
function evaluatePackage(pkg, inline) {
  const id = pkg.name
  const registeredId = stripClientSuffix(id)
  const harness = createHarness({
    graphRows: [{ id: registeredId, inject: pkg.inject ?? [], external: pkg.external ?? [] }],
    seeds: [['react', ReactStub]],
    chunkBaseDir: pkg.dir,
  })
  // 声明的宿主依赖（inject/external 里的非本仓包）在真实客户端里是存在的模块：
  // 隔离环境下用 stub 补上，免得"模块作用域 require 了宿主包"被误判成形态问题。
  for (const dep of [...(pkg.inject ?? []), ...(pkg.external ?? [])]) {
    if (dep === id || harness.loader.graphRows.has(dep)) continue
    harness.loader.graphRows.set(dep, { id: dep, inject: [], external: [], rev: 'stub' })
    harness.loader.factories.set(dep, { factory: () => ({ name: `${dep}:stub`, apply() {} }) })
  }

  let exports
  try {
    if (inline !== undefined) harness.runScript(inline.source, inline.filename ?? 'client.js')
    else harness.runFile(pkg.clientPath, pkg.clientPath)
    if (!harness.loader.factories.has(registeredId)) {
      return { ok: false, reason: 'bundle 执行完没有用 window.__ModuleLoader__.load 注册入口（DSH 只认 chunk 形态）' }
    }
    exports = harness.loader.materialize(registeredId, registeredId)
  } catch (error) {
    return { ok: false, reason: `执行/物化抛错：${error && error.message ? error.message : String(error)}` }
  }

  const form = describeForm(exports)
  if (!isCordisPlugin(exports)) {
    const resolved = cordisResolve(exports)
    return { ok: false, form, reason: `不是合法 Cordis 插件：${resolved.message}` }
  }

  // ---- 负例自检（内存里做，绝不改仓库文件）----
  // 判据本身必须能变红：把 apply 摘掉 / 换成非函数后，同一个判据函数必须说"不行"。
  if (typeof exports === 'object' && exports !== null) {
    const withoutApply = { ...exports }
    delete withoutApply.apply
    const wrongApply = { ...exports, apply: 1 }
    if (isCordisPlugin(withoutApply) || isCordisPlugin(wrongApply)) {
      return { ok: false, form, reason: '判据失效：内存里剔除/破坏 apply 之后 isCordisPlugin 仍然返回 true' }
    }
  }
  return { ok: true, form, negativeOk: typeof exports === 'object' && exports !== null }
}

/* ------------------------------------------------------------------------------------------------
 * 内存夹具（证明判据能对"整类事故"判红，同时不依赖仓库现状）
 * ---------------------------------------------------------------------------------------------- */

const wrap = (body) => `window.__ModuleLoader__.load({ id: '__FIXTURE__', factory(require) { ${body} } })`

const FIXTURES = [
  {
    name: 'object-with-apply',
    pkgName: '@local/fixture-object-ok-ui',
    source: wrap(`return { ChatPanel() {}, version: '1.0.0', apply() {} }`),
    expect: 'pass',
  },
  {
    name: 'function-form',
    pkgName: '@local/fixture-function-ok-ui',
    source: wrap(`return (ctx) => { void ctx }`),
    expect: 'pass',
  },
  {
    // ⬅ 本次事故的形态：普通对象、没有 apply
    name: 'object-no-apply',
    pkgName: '@local/fixture-no-apply-ui',
    source: wrap(`return { ChatPanel() {}, version: '1.0.0' }`),
    expect: 'fail',
  },
  {
    name: 'forgot-return',
    pkgName: '@local/fixture-forgot-return-ui',
    source: wrap(`const Panel = () => null`),
    expect: 'fail',
  },
  {
    name: 'apply-not-function',
    pkgName: '@local/fixture-apply-num-ui',
    source: wrap(`return { ChatPanel() {}, apply: 1 }`),
    expect: 'fail',
  },
  {
    name: 'not-registered',
    pkgName: '@local/fixture-no-register-ui',
    source: `const x = 1 // 忘了 window.__ModuleLoader__.load(...)`,
    expect: 'fail',
  },
  {
    name: 'throws-at-load',
    pkgName: '@local/fixture-throws-ui',
    source: wrap(`throw new Error('boom at module scope')`),
    expect: 'fail',
  },
]

function runFixture(fixture) {
  const pkg = { name: fixture.pkgName, dir: root, inject: [], external: [] }
  // 夹具源码里的 id 用真实包名替换占位符，保证注册 id 与 graphRows 一致
  const source = fixture.source.replaceAll('__FIXTURE__', fixture.pkgName)
  const result = evaluatePackage(pkg, { source, filename: `<fixture:${fixture.name}>` })
  const actual = result.ok ? 'pass' : 'fail'
  return { ...result, actual, expected: fixture.expect, matched: actual === fixture.expect }
}

/* ------------------------------------------------------------------------------------------------
 * 主流程
 * ---------------------------------------------------------------------------------------------- */

const out = (line = '') => process.stdout.write(line + '\n')
let failures = 0 // 总失败项（包 + 夹具），决定退出码
let packageFailures = 0 // 只数"包"这一侧，用于 RESULT 行的 x/y 计数

out(`判据源：dsh-cordis-client-runner\\lib\\client.js::isDynamicCordisPlugin（function 或 object+apply）`)
out(`        cordis\\lib\\index.js::resolve（plugin() 报错源头：invalid plugin, expect function or object with an "apply" method）`)
out(`仓库根：${root}`)
out()

const onlyFixture = flagValue('--fixture')
if (onlyFixture !== undefined) {
  const fixture = FIXTURES.find((item) => item.name === onlyFixture)
  if (fixture === undefined) {
    out(`用法错误：没有名为 ${JSON.stringify(onlyFixture)} 的夹具。可用：${FIXTURES.map((f) => f.name).join(', ')}`)
    process.exit(2)
  }
  const result = runFixture(fixture)
  out(`${result.matched ? 'EXPECTED' : 'UNEXPECTED'}  夹具 ${fixture.name}  expect=${result.expected} actual=${result.actual}`)
  out(`  包名：${fixture.pkgName}`)
  out(`  形态：${result.form ?? '(未取到 exports)'}`)
  if (result.reason !== undefined) out(`  理由：${result.reason}`)
  // --fixture 的 rc 就是**这个夹具本身**的判定结果（用来演示判红），不是"预期是否符合"
  process.exit(result.ok ? 0 : 1)
}

if (hasFlag('--self-test')) {
  let matched = 0
  for (const fixture of FIXTURES) {
    const result = runFixture(fixture)
    if (result.matched) matched += 1
    out(`${result.matched ? 'OK  ' : 'BAD '}  ${fixture.name.padEnd(20)} expect=${fixture.expected} actual=${result.actual}`)
    if (!result.matched) out(`      实际理由：${result.reason ?? '(未判红)'}`)
  }
  out()
  out(`${matched === FIXTURES.length ? 'SELFTEST PASS' : 'SELFTEST FAILED'}  ${matched}/${FIXTURES.length}`)
  process.exit(matched === FIXTURES.length ? 0 : 1)
}

/* ---- 默认：扫仓库 ---- */
const packages = discoverClientPackages(root)
const webPackages = packages.filter((pkg) => pkg.platform === 'web' || pkg.error !== undefined)
out(`声明 dsh.client 的包：${packages.length} 个（其中 web 平台 ${webPackages.filter((p) => p.platform === 'web').length} 个）`)
out()

for (const pkg of packages) {
  const where = pkg.clientPath === undefined ? pkg.pkgPath : pkg.clientPath
  if (pkg.error !== undefined) {
    failures += 1
    packageFailures += 1
    out(`FAIL   ${pkg.name}`)
    out(`       文件：${where}`)
    out(`       理由：${pkg.error}`)
    continue
  }
  if (pkg.platform !== 'web') {
    out(`SKIP   ${pkg.name}   platform=${pkg.platform}（客户端插件形态判据只对 web 平台成立）`)
    continue
  }
  const result = evaluatePackage(pkg)
  if (result.ok) {
    out(`PASS   ${pkg.name}`)
    out(`       文件：${where}`)
    out(`       形态：${result.form}${result.negativeOk ? '  （内存剔除 apply 后判红：ok）' : ''}`)
  } else {
    failures += 1
    packageFailures += 1
    out(`FAIL   ${pkg.name}`)
    out(`       文件：${where}`)
    out(`       形态：${result.form ?? '(未取到 exports)'}`)
    out(`       理由：${result.reason}`)
    out(`       回滚/修法：给 factory 的 return 加 apply() {}（或 return (ctx) => {...}）—— 见 README「故障速查」`)
  }
}

/* ---- 夹具自检总是跑：判据本身必须能变红 ---- */
out()
let fixturesMatched = 0
for (const fixture of FIXTURES) {
  const result = runFixture(fixture)
  if (result.matched) fixturesMatched += 1
  else {
    failures += 1
    out(`SELFTEST FAILED  夹具 ${fixture.name}：expect=${fixture.expected} actual=${result.actual}｜${result.reason ?? ''}`)
  }
}
out(`SELFTEST ${fixturesMatched === FIXTURES.length ? 'PASS' : 'FAILED'}  ${fixturesMatched}/${FIXTURES.length}（内存夹具：object+apply / function / 缺 apply / 忘 return / apply 非函数 / 未注册 / 加载抛错）`)
out()

const total = packages.length
out(`${failures === 0 ? 'RESULT PASS' : 'RESULT FAIL'}  ${total - packageFailures}/${total} 个包通过，${packageFailures} 项失败（包侧）${failures === packageFailures ? '' : `，另有 ${failures - packageFailures} 项夹具自检失败`}`)
process.exit(failures === 0 ? 0 : 1)
