#!/usr/bin/env node
/**
 * selftest-indicators.mjs —— 判据 3 的「库侧」取证：把 KLineChart 10.1.0 **真实注册的**
 * MACD / KDJ 计算函数从 UMD 里取出来，喂同一批 bar 跑一遍，输出对比基线 JSON。
 *
 * 为什么这么做（而不是"读文档抄个公式"）：判据要回答的是"看板上画出来的数，是不是
 * 用 KLineChart 默认参数、按它自己的算法算的"。库把指标算法写在 bundle 里、没有对外导出
 * `getIndicatorClass`，所以唯一不靠浏览器又能拿到**库自己的算法**的办法，就是把
 * `calcParams` 与 `calc` 函数从 bundle 里原样取出（同字节执行）后跑数据。
 *
 * 取出的东西（脚本会打印，用于核对）：
 *   MACD.calcParams = [12,26,9]、KDJ.calcParams = [9,3,3]、辅助函数 L(window) = [max(high), min(low)]
 *
 * 输出：<evidence>/indicator_lib.json（{ params, bars, macd[], kdj[] }），
 *       交给 `tools/selftest-indicators.py` 与独立实现逐点对拍。
 *
 * 用法：node apps/dsh_chart_board/tools/selftest-indicators.mjs [--dump <bars.json>] [--out <文件>]
 * 退出码：0 取到并算完 / 1 取不到（bundle 结构变了 ⇒ 升级 KLineChart 时这里必须跟着红）
 */
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import vm from 'node:vm'

const args = process.argv.slice(2)
const argOf = (name, fallback) => {
  const i = args.indexOf('--' + name)
  return i !== -1 && args[i + 1] !== undefined ? args[i + 1] : fallback
}

const umdPath = resolve(argOf('umd', 'E:\\A-data\\工作区\\K线看板调研_20261112\\_src\\klinecharts.umd.min.js'))
const dumpPath = resolve(argOf('dump', 'E:\\A-data\\工作区\\K线看板实现_20261112\\_evidence\\bars_dump.json'))
const outPath = resolve(argOf('out', 'E:\\A-data\\工作区\\K线看板实现_20261112\\_evidence\\indicator_lib.json'))

const umd = readFileSync(umdPath, 'utf8')
const dump = JSON.parse(readFileSync(dumpPath, 'utf8'))
const bars = dump.bars
if (!Array.isArray(bars) || bars.length < 40) throw new Error('dump 里 bar 太少（至少要 40 根才算得出 MACD 尾部）')

/** 从 start 位置的 `{` 开始做括号配对（跳过字符串/注释），返回配对 `}` 的下标。 */
function matchBrace(text, startOffset) {
  let depth = 0
  for (let i = startOffset; i < text.length; i += 1) {
    const ch = text[i]
    if (ch === '"' || ch === "'" || ch === '`') {
      const quote = ch
      i += 1
      while (i < text.length && text[i] !== quote) {
        if (text[i] === '\\') i += 1
        i += 1
      }
      continue
    }
    if (ch === '/' && text[i + 1] === '/') {
      while (i < text.length && text[i] !== '\n') i += 1
      continue
    }
    if (ch === '/' && text[i + 1] === '*') {
      i += 2
      while (i < text.length && !(text[i] === '*' && text[i + 1] === '/')) i += 1
      i += 1
      continue
    }
    if (ch === '{') depth += 1
    else if (ch === '}') {
      depth -= 1
      if (depth === 0) return i
    }
  }
  throw new Error('括号没配平')
}

/** 取出 `{name:"MACD", ..., calcParams:[..], ... calc:function(...){...}}` 里的 calcParams 与 calc。 */
function extractIndicator(name) {
  const at = umd.indexOf(`{name:"${name}"`)
  if (at === -1) throw new Error(`bundle 里找不到 {name:"${name}"}（升级 KLineChart 后这里要重新适配）`)
  const end = matchBrace(umd, at)
  const obj = umd.slice(at, end + 1)
  const calcParams = /calcParams:\[([^\]]*)\]/.exec(obj)
  if (calcParams === null) throw new Error(`${name} 找不到 calcParams`)
  const calcAt = obj.indexOf('calc:function(')
  if (calcAt === -1) throw new Error(`${name} 找不到 calc:function`)
  // 参数表右括号之后第一个 `{` 起算函数体
  const paramsEnd = obj.indexOf(')', obj.indexOf('(', calcAt))
  const bodyStart = obj.indexOf('{', paramsEnd)
  const bodyEnd = matchBrace(obj, bodyStart)
  return {
    params: calcParams[1].split(',').map((v) => Number(v.trim())),
    source: obj.slice(calcAt + 'calc:'.length, bodyEnd + 1),
    members: Array.from(obj.matchAll(/key:"([a-z][a-z0-9]*)"/g)).map((m) => m[1]),
  }
}

const macd = extractIndicator('MACD')
const kdj = extractIndicator('KDJ')

const lAt = umd.indexOf('function L(')
if (lAt === -1) throw new Error('bundle 里找不到辅助函数 L（KDJ 用它取窗口高低点）')
const lBodyStart = umd.indexOf('{', umd.indexOf(')', umd.indexOf('(', lAt)))
const lEnd = matchBrace(umd, lBodyStart)
const lSource = umd.slice(lAt, lEnd + 1)
if (!lSource.includes('Math.max') || !lSource.includes('Math.min')) throw new Error('辅助函数 L 不像窗口高/低点函数，拒绝继续')

// 在同一上下文里执行：库代码原样，不改造
const sandbox = { Math, Number, console }
const context = vm.createContext(sandbox)
const bridge = vm.runInContext(`(function(){ ${lSource}; return { L: L, MACD: ${macd.source}, KDJ: ${kdj.source} } })()`, context)

// KLineChart 内部喂给指标的是 { open, high, low, close, volume, turnover }
const series = bars.map((b) => ({ open: b.o, high: b.h, low: b.l, close: b.c, volume: b.v, turnover: b.qv }))
const macdOut = bridge.MACD(series, { calcParams: macd.params })
const kdjOut = bridge.KDJ(series, { calcParams: kdj.params })

const round = (value) => (value === undefined || value === null ? null : Number(value.toPrecision(15)))
const payload = {
  schema: 1,
  library: `klinecharts@${(/KLineChart v(\d+\.\d+\.\d+)/.exec(umd) ?? [])[1] ?? 'unknown'}`,
  bundle: umdPath,
  dump: dumpPath,
  symbol: dump.symbol,
  freq: dump.freq,
  barCount: bars.length,
  params: { MACD: macd.params, KDJ: kdj.params },
  figures: { MACD: macd.members, KDJ: kdj.members },
  bars: bars.map((b) => ({ t: b.t, o: b.o, h: b.h, l: b.l, c: b.c })),
  macd: macdOut.map((row) => ({ dif: round(row.dif), dea: round(row.dea), macd: round(row.macd) })),
  kdj: kdjOut.map((row) => ({ k: round(row.k), d: round(row.d), j: round(row.j) })),
}

mkdirSync(dirname(outPath), { recursive: true })
writeFileSync(outPath, JSON.stringify(payload, null, 1), 'utf8')

process.stdout.write(
  `ok MACD.calcParams=[${macd.params}] figures=[${macd.members}]  KDJ.calcParams=[${kdj.params}] figures=[${kdj.members}]\n` +
  `   bars=${bars.length}  MACD 尾部=${JSON.stringify(payload.macd[payload.macd.length - 1])}\n` +
  `   KDJ 尾部=${JSON.stringify(payload.kdj[payload.kdj.length - 1])}\n` +
  `   out=${outPath}\n`,
)
