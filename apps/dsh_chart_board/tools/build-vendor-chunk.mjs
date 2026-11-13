#!/usr/bin/env node
/**
 * build-vendor-chunk.mjs —— 把 KLineChart 的 UMD 原文包进 DSH 客户端模块外壳。
 *
 * 为什么不用 `<script src>` 直接引：
 *   DSH 的 Web 服务只把**插件包的 Client 半**（`exports["./client"]` 指向的 `client.js`
 *   及其同级 `client.*.js` chunk）当脚本发给浏览器；`/plugins/<pkg>/assets/*` 只服务
 *   svg/png/webp/jpg/jpeg（`dsh-client-modules\lib\index.js:14-29`），`.js` 一律 404。
 *   ⇒ 第三方 UMD 必须**落到 Client 包里成为一个 chunk**，并由 `require.async('./client.<name>.js')` 取。
 *
 * 外壳契约（照 `@deepseek-ai/dsh-experimental-inspector\lib\client.page.js` 的真实形态）：
 *   window.__ModuleLoader__.load({
 *     id: '<包名>',            // register() 用 stripClientSuffix(id)
 *     chunk: 'client.xxx.js',  // 内部 id = `<包名>/client.xxx.js`，正是 importChunk 查的键
 *     factory: (require) => { var module = {exports:{}}; var exports = module.exports; ...; return module.exports }
 *   })
 *   UMD 顶部检测 `typeof exports === 'object' && typeof module !== 'undefined'` ⇒ 命中第一个分支，
 *   `factory(exports)` 把具名导出（init/dispose/version/utils/...）挂到我们的局部 exports 上。
 *
 * 用法：
 *   node apps/dsh_chart_board/tools/build-vendor-chunk.mjs --src <klinecharts.umd.min.js> \
 *        [--out apps/dsh_chart_board/ui/client.vendor-klinecharts.js] [--pkg @local/dsh-chart-board-ui]
 *
 * 判据（可复跑）：脚本打印 `srcBytes / outBytes / srcSha256`，且 outBytes - srcBytes = 外壳长度；
 * 跑完 `node tools/verify-chunk.mjs` 会真正执行 chunk 并断言 `version() === '10.1.0'`。
 */
import { createHash } from 'node:crypto'
import { createReadStream, readFileSync, writeFileSync, mkdirSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const args = process.argv.slice(2)
function argOf(name, fallback) {
  const i = args.indexOf('--' + name)
  if (i === -1) return fallback
  const v = args[i + 1]
  if (v === undefined || v.startsWith('--')) throw new Error(`--${name} 后面要跟值`)
  return v
}

/**
 * 🔴 2026-11-14：`URL.pathname` 是 **percent-encoded** 的字符串，只能拼 URL，不能当路径用 ——
 * 旧写法 `new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1')` 在中文目录下会得到
 * `E:/A-data/%E5%B7%A5%E4%BD%9C%E5%8C%BA/...`，`mkdirSync` 会**静默建出字面量 `%E5...` 目录**
 * （同族事故：2026-11-14 仓根 `E:\A-data\%E5%B7%A5%E4%BD%9C%E5%8C%BA\` 整棵 Chrome profile）。
 * 取目录一律 `fileURLToPath()`（自带 decode）；下面这个守卫把"已编码的串被当路径"挡在任何 IO 之前。
 */
function assertRawPath(p, what = '路径') {
  const hit = String(p).match(/%(?:[0-9A-Fa-f]{2})/)
  if (hit !== null) {
    throw new Error(
      `${what} 含 percent-encoded 痕迹 ${hit[0]}，拒绝当作文件系统路径使用：${p}\n` +
      '  正确做法：从 import.meta.url 取目录用 fileURLToPath()（自带 decode）；' +
      'encodeURIComponent/quote 的结果只能拼 URL，不能拼路径。',
    )
  }
  return p
}

const hereDir = dirname(fileURLToPath(import.meta.url))
const pkgDir = assertRawPath(resolve(hereDir, '..'), '包目录')
const src = assertRawPath(resolve(argOf('src', 'E:\\A-data\\工作区\\K线看板调研_20261112\\_src\\klinecharts.umd.min.js')), '源文件路径')
const out = assertRawPath(resolve(argOf('out', resolve(pkgDir, 'ui', 'client.vendor-klinecharts.js'))), '输出路径')
const pkg = argOf('pkg', '@local/dsh-chart-board-ui')
const chunkName = 'client.vendor-klinecharts.js'

const umd = readFileSync(src, 'utf8')
const sha = createHash('sha256').update(readFileSync(src)).digest('hex')

// 防呆：必须是 KLineChart 的 UMD，且版本写死在注释里（升级时这里会红）。
if (!umd.includes('KLineChart v')) throw new Error('源文件不像 KLineChart UMD（找不到 "KLineChart v" 版本注释）')
const versionMatch = /KLineChart v(\d+\.\d+\.\d+)/.exec(umd)
const version = versionMatch === null ? 'unknown' : versionMatch[1]
if (!umd.includes('typeof exports') || !umd.includes('typeof module')) {
  throw new Error('源文件不像 UMD（找不到 exports/module 分支）')
}

const header = `/**
 * ${chunkName} —— KLineChart v${version}（Apache-2.0）**UMD 原文** + DSH 客户端模块外壳。
 *
 * 本文件由 \`tools/build-vendor-chunk.mjs\` 生成，**请勿手改**；升级/回滚做法见 ui/README.md。
 *   源：klinecharts@${version} dist/umd/klinecharts.min.js
 *   sha256(UMD) = ${sha}
 * 许可证：Apache-2.0（全文见包内 LICENSE-klinecharts.txt；署名与 NOTICE 义务见 THIRD-PARTY-NOTICES.md）。
 * 外壳之后的内容与上游 UMD 逐字节相同（只有缩进不变、无重排），外壳只做三件事：
 * 声明包 id、声明 chunk 名、把 UMD 的具名导出挂到 module.exports 上。
 */
window.__ModuleLoader__.load({
  id: ${JSON.stringify(pkg)},
  chunk: ${JSON.stringify(chunkName)},
  factory: (require) => {
    var module = { exports: {} };
    var exports = module.exports;
`

const footer = `
    return module.exports;
  },
});
`

const body = header + umd + footer
mkdirSync(dirname(out), { recursive: true })
writeFileSync(out, body, { encoding: 'utf8' })

process.stdout.write(
  `ok src=${src}\n` +
  `   out=${out}\n` +
  `   version=${version} srcBytes=${Buffer.byteLength(umd, 'utf8')} outBytes=${Buffer.byteLength(body, 'utf8')} shellBytes=${Buffer.byteLength(header + footer, 'utf8')}\n` +
  `   srcSha256=${sha}\n`,
)
