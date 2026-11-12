#!/usr/bin/env node
/**
 * verify-chunk.mjs —— 无浏览器验证 Client 半能不能被 DSH 的模块加载器真正跑起来。
 *
 * 它做两件事（都能变红）：
 *   1) 用 `tools/lib/client-loader.mjs`（照抄 dsh-client-modules 语义的迷你加载器：
 *      `register` / `materialize` / `makeRequire` / `importChunk` / `import` 的判定顺序与报错文案同源，
 *      **与另外两个判据工具共用同一份实现**）在 `node:vm` 里**真的执行**
 *      `ui/client.js` 与 `ui/client.vendor-klinecharts.js`；
 *   2) 断言 `require.async('./client.vendor-klinecharts.js')` 拿到 KLineChart、
 *      `version() === '10.1.0'`、`init` 是函数、内置指标含 VOL/MACD/KDJ/BOLL/RSI/MA。
 *
 * 为什么不是"读文件 grep 一下"：判据要能抓住"chunk id 写错 / 外壳接口不对 / UMD 导出没挂上"
 * 这三类只在运行时才炸的错。真实渲染（canvas）仍需浏览器，见 README「自检 / 复验」。
 *
 * ⚠️ 本工具**不检查插件形态**（factory 返回值有没有 apply）—— 那是
 *    `check-client-plugin-shape.mjs`（静态）与 `verify-plugin-load.mjs`（动态）的职责；
 *    2026-11-12 白屏事故正是因为只跑了本工具（17/17 全绿）就交付。
 *
 * 用法：node apps/dsh_chart_board/tools/verify-chunk.mjs
 * 退出码：0 = 全绿／1 = 有 FAIL。
 */
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { ReactStub, createHarness } from './lib/client-loader.mjs'

const uiDir = resolve(dirname(fileURLToPath(import.meta.url)), '..', 'ui')
const CLIENT_ID = '@local/dsh-chart-board-ui'

const failures = []
const checks = []
function check(name, ok, extra) {
  checks.push({ name, ok, extra })
  if (!ok) failures.push(name + (extra === undefined ? '' : ' — ' + extra))
}

/* ---- 执行环境：vm 上下文 + 迷你加载器 + `window.__ModuleLoader__`（见 lib/client-loader.mjs） ---- */
const harness = createHarness({
  graphRows: [{ id: CLIENT_ID, dir: uiDir, url: 'client.js' }],
  seeds: [['react', ReactStub]],
  chunkBaseDir: uiDir,
})
const loader = harness.loader

/* ---------------------------------- 跑 ---------------------------------- */

const mainCode = join(uiDir, 'client.js')
let mainExports = null
try {
  harness.runFile(mainCode, 'client.js')
  check(`client.js 注册了 ${CLIENT_ID}`, loader.factories.has(CLIENT_ID))
  mainExports = await loader.import(CLIENT_ID)
} catch (error) {
  check('client.js 能执行并 materialize', false, String(error && error.message))
}

if (mainExports !== null) {
  // 集成契约（形态 A 的关键一步）：仪表台是**另一个包**，它用
  // `require.async('@local/dsh-chart-board-ui')` 跨包懒加载本看板。
  // 这里用**别的 ownerId** 走同一条 require.async → import() → graphRows 路径，
  // 证明"看得见的功能改动"背后那条链路是通的（浏览器侧仍需人开页面，见 README）。
  try {
    const cross = await loader.makeRequire('@local/dsh-adata-console-ui').async(CLIENT_ID)
    check(
      `跨包 require.async('${CLIENT_ID}') 能解析到本看板`,
      cross !== null && typeof cross === 'object' && typeof cross.ChartBoardPanel === 'function',
      cross === mainExports ? 'same module instance' : 'fresh instance',
    )
  } catch (error) {
    check(`跨包 require.async('${CLIENT_ID}') 能解析到本看板`, false, String(error && error.message))
  }

  // 反向对照：同一入口传**裸 npm 包名**必须抛文档里那句 `cannot resolve …`
  // —— 证明这里走的是 boot graph（`ui\cordis.patch.yml` 必须进图），不是 npm 解析。
  // 断言文案与 dsh-client-modules\lib\client.js:881-895 逐字同源（含 `client-modules: ` 前缀）。
  let bareMessage = ''
  try {
    await loader.makeRequire('@local/dsh-adata-console-ui').async('klinecharts')
  } catch (error) {
    bareMessage = String(error && error.message)
  }
  check(
    '裸包名 klinecharts 抛 cannot resolve（反证：必须进 boot graph）',
    bareMessage.startsWith('client-modules: cannot resolve "klinecharts"') && bareMessage.includes('boot graph'),
    bareMessage,
  )

  check('导出 ChartBoardPanel 组件', typeof mainExports.ChartBoardPanel === 'function')
  check('导出 loadVendor()', typeof mainExports.loadVendor === 'function')

  let kc = null
  try {
    kc = await mainExports.loadVendor()
    check('require.async 拿到 vendor chunk', kc !== null && typeof kc === 'object')
  } catch (error) {
    check('require.async 拿到 vendor chunk', false, String(error && error.message))
  }

  if (kc !== null) {
    check('klinecharts.version() === 10.1.0', typeof kc.version === 'function' && kc.version() === '10.1.0', String(kc.version && kc.version()))
    check('klinecharts.init 是函数', typeof kc.init === 'function')
    check('klinecharts.dispose 是函数', typeof kc.dispose === 'function')
    const indic = typeof kc.getSupportedIndicators === 'function' ? kc.getSupportedIndicators() : []
    check('内置指标 ≥20 个', Array.isArray(indic) && indic.length >= 20, String(indic.length))
    for (const need of ['VOL', 'MACD', 'KDJ', 'BOLL', 'RSI', 'MA']) {
      check(`内置指标含 ${need}`, Array.isArray(indic) && indic.includes(need))
    }
    const locales = typeof kc.getSupportedLocales === 'function' ? kc.getSupportedLocales() : []
    check('支持 zh-CN 语言包', Array.isArray(locales) && locales.includes('zh-CN'), JSON.stringify(locales))
  }
}

/* --------------------------------- 输出 --------------------------------- */

for (const row of checks) {
  process.stdout.write(`${row.ok ? 'PASS' : 'FAIL'}  ${row.name}${row.extra === undefined ? '' : '  [' + row.extra + ']'}\n`)
}
process.stdout.write(`\n${failures.length === 0 ? 'ALL PASS' : 'FAILED'}  ${checks.length - failures.length}/${checks.length}\n`)
process.exit(failures.length === 0 ? 0 : 1)
