#!/usr/bin/env node
/**
 * selftest-indicators-lib.mjs —— 指标库自检（可证伪，rc=1 即红）。
 *
 * 覆盖：
 *   A. 生成的 chunk 能执行，meta 齐全（13 变体 / 11 族 / 每变体有参数与描述）；
 *   B. chunk 的 sourceHash 与**当前源码**重算的 hash 一致（防"改了库没重建"）；
 *   C. 5 个 cb 指标与**独立的朴素实现**逐点对拍（≤1e-9），含前导 null 与等长断言；
 *   D. `er` 与 `er_signed` 绝对值恒等（口径交叉校验）。
 */
import { readFileSync } from 'node:fs'
import { join, dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import vm from 'node:vm'
import { hashLibrary } from './lib/library-hash.mjs'

const hereDir = dirname(fileURLToPath(import.meta.url))
const pkgDir = resolve(hereDir, '..')
const chunkFile = join(pkgDir, 'ui', 'client.indicators.js')

let failed = 0
const ok = (cond, msg) => { if (!cond) { console.error('  ✗ ' + msg); failed++ } }
const near = (a, b, eps = 1e-9) => (a === null || b === null) ? a === b : Math.abs(a - b) <= eps
const report = (name, got, want, eps = 1e-9) => {
  ok(got.length === want.length, `${name}: 长度 ${got.length} != ${want.length}`)
  let bad = 0, first = -1
  for (let i = 0; i < Math.min(got.length, want.length); i++) {
    if (!near(got[i], want[i], eps)) { bad++; if (first < 0) first = i }
  }
  ok(bad === 0, `${name}: ${bad} 点不一致（首处 i=${first} got=${first >= 0 ? got[first] : '-'} want=${first >= 0 ? want[first] : '-'}）`)
}

// ---------- 1. 载入 chunk ----------
let captured = null
globalThis.window = { __ModuleLoader__: { load: (o) => { captured = o } } }
vm.runInThisContext(readFileSync(chunkFile, 'utf8'), { filename: chunkFile })
ok(captured !== null, 'chunk 没有调用 __ModuleLoader__.load')
ok(captured && captured.chunk === 'client.indicators.js', 'chunk 名不是 client.indicators.js')
const exp = captured.factory(null)
const { meta, calc } = exp
ok(meta && typeof meta.sourceHash === 'string', 'meta.sourceHash 缺失')
ok(meta.builtAt, 'meta.builtAt 缺失')

// ---------- 2. hash 一致 ----------
const live = hashLibrary()
ok(live.hash === meta.sourceHash, `sourceHash 过期：built=${meta.sourceHash} live=${live.hash}（重跑 build-indicator-chunk.mjs）`)

// ---------- 3. meta 结构 ----------
const variants = []
for (const mk of Object.values(meta.markets)) {
  for (const fam of mk.families) {
    ok(fam.label && fam.id, `${mk.market}/${fam.id}: family label 缺失`)
    for (const v of fam.variants) {
      variants.push(v)
      ok(v.params.length > 0, `${v.id}: 没有参数（所有指标必须可调参）`)
      ok(v.description && v.description.length >= 8, `${v.id}: description 太短`)
      ok(v.kind === 'pane' || v.kind === 'overlay', `${v.id}: kind 非法`)
      if (v.engine === 'cb') ok(typeof calc[v.id] === 'function', `${v.id}: calc 函数缺失`)
    }
  }
}
ok(variants.length > 0, '指标库没有任何变体')
const cbIds = variants.filter((v) => v.engine === 'cb').map((v) => v.id)
ok(Object.keys(calc).length === cbIds.length, `cb calc 数 ${Object.keys(calc).length} != meta 里的 cb 变体数 ${cbIds.length}`)
for (const id of ['cmo', 'vhf', 'er', 'er_signed', 'price_corr', 'new2']) ok(typeof calc[id] === 'function', `${id}: 缺 calc`)

// ---------- 4. 合成 bars ----------
const N = 240
const bars = []
let price = 100
for (let i = 0; i < N; i++) {
  price *= 1 + 0.004 * Math.sin(i / 7) + 0.0015 * Math.cos(i / 3)
  const o = price * (1 + 0.0005 * Math.sin(i))
  const h = Math.max(o, price) * 1.001
  const l = Math.min(o, price) * 0.999
  bars.push({ timestamp: 1700000000000 + i * 300000, open: o, high: h, low: l, close: price, volume: 100 + i })
}
const C = bars.map((b) => b.close)
const prefix = (() => { const p = new Array(N).fill(0); for (let i = 1; i < N; i++) p[i] = p[i - 1] + Math.abs(C[i] - C[i - 1]); return p })()

// ---------- 5. 朴素 oracle ----------
function naiveER(n) {
  const out = new Array(N).fill(null)
  for (let i = n; i < N; i++) out[i] = C[i] - C[i - n]
  return out
}
function naiveERabs(n) {
  const out = new Array(N).fill(null)
  for (let i = n; i < N; i++) out[i] = Math.abs(C[i] - C[i - n])
  return out
}
function naiveVHF(n, a, p) {
  const out = new Array(N).fill(null)
  for (let i = n; i < N; i++) {
    const win = C.slice(i - n + 1, i + 1).sort((x, y) => x - y)
    const k = Math.min(p, win.length)
    const top = win.slice(win.length - k).reduce((s, v) => s + v, 0) / k
    const bot = win.slice(0, k).reduce((s, v) => s + v, 0) / k
    const dv = prefix[i] - prefix[i - n]
    out[i] = dv > 0 ? (a * (top - bot) / dv) : 0
  }
  return out
}
function naivePriceCorr(n) {
  const out = new Array(N).fill(null)
  for (let i = n - 1; i < N; i++) {
    const win = C.slice(i - n + 1, i + 1)
    const xm = (n - 1) / 2
    let ym = 0
    for (const v of win) ym += v
    ym /= n
    let sxy = 0, sxx = 0, syy = 0
    for (let k = 0; k < n; k++) {
      const dx = k - xm
      const dy = win[k] - ym
      sxy += dx * dy
      sxx += dx * dx
      syy += dy * dy
    }
    const den = Math.sqrt(sxx * syy)
    out[i] = den > 0 ? sxy / den : 0
  }
  return out
}
function naiveCMO(n, m) {
  const out = new Array(N).fill(null)
  const step = m * 300000
  const bC = [], P = []
  let curB = null, j = -1
  for (let i = 0; i < N; i++) {
    const b = Math.floor(bars[i].timestamp / step) * step
    if (b !== curB) {
      curB = b
      bC.push(C[i])
      P.push(bC.length === 1 ? 0 : P[P.length - 1] + Math.abs(bC[bC.length - 1] - bC[bC.length - 2]))
      j = bC.length - 1
    } else {
      bC[j] = C[i]
      P[j] = j === 0 ? 0 : P[j - 1] + Math.abs(bC[j] - bC[j - 1])
    }
    if (j >= n) {
      const dv = P[j] - P[j - n]
      out[i] = dv > 0 ? (100 * (bC[j] - bC[j - n]) / dv) : 0
    }
  }
  return out
}
function naiveStd(a, from, count) {
  let mean = 0
  for (let i = from; i < from + count; i++) mean += a[i]
  mean /= count
  let ss = 0
  for (let i = from; i < from + count; i++) { const d = a[i] - mean; ss += d * d }
  return Math.sqrt(ss / (count - 1))
}
function naiveNEW2(s, l, net, er, scale) {
  const out = new Array(N).fill(null)
  const r1 = new Array(N).fill(0)
  for (let i = 1; i < N; i++) r1[i] = C[i] / C[i - 1] - 1
  for (let i = Math.max(l, net, er); i < N; i++) {
    const mult = Math.pow(2, Math.max(-100, Math.min(100, (naiveStd(r1, i - s + 1, s) - naiveStd(r1, i - l + 1, l)) * scale)))
    const netv = (C[i] / C[i - net] - 1) * 100
    const dv = prefix[i] - prefix[i - er]
    out[i] = Math.abs(netv) * (dv > 0 ? (C[i] - C[i - er]) / dv : 0) * mult
  }
  return out
}

// ---------- 6. 对拍 ----------
report('cmo(7,1)', calc.cmo(bars, { n: 7, m: 1 }).cmo, naiveCMO(7, 1))
report('cmo(7,3)', calc.cmo(bars, { n: 7, m: 3 }).cmo, naiveCMO(7, 3))
report('vhf(20,1,1)', calc.vhf(bars, { n: 20, a: 1, p: 1 }).vhf, naiveVHF(20, 1, 1))
report('vhf(12,1.5,3)', calc.vhf(bars, { n: 12, a: 1.5, p: 3 }).vhf, naiveVHF(12, 1.5, 3))
report('er(42)', calc.er(bars, { n: 42 }).er, (() => { const o = naiveERabs(42); for (let i = 42; i < N; i++) o[i] = o[i] / (prefix[i] - prefix[i - 42]); return o })())
const erSigned = calc.er_signed(bars, { n: 42 }).er
const erAbs = calc.er(bars, { n: 42 }).er
for (let i = 0; i < N; i++) {
  ok(near(Math.abs(erSigned[i] ?? 0), erAbs[i] ?? 0, 1e-12), `er/er_signed 绝对值不等 @${i}`)
}
report('price_corr(42)', calc.price_corr(bars, { n: 42 }).corr, naivePriceCorr(42))
report('price_corr(7)', calc.price_corr(bars, { n: 7 }).corr, naivePriceCorr(7))
report('new2(4,16,21,42)', calc.new2(bars, { short: 4, long: 16, net: 21, er: 42, scale: 100 }).new2, naiveNEW2(4, 16, 21, 42, 100))

// 前导 null 断言
ok(calc.er(bars, { n: 42 }).er.slice(0, 42).every((v) => v === null), 'er 前 42 根不是 null')
ok(calc.price_corr(bars, { n: 42 }).corr.slice(0, 41).every((v) => v === null), 'price_corr 前 41 根不是 null')
ok(calc.price_corr(bars, { n: 7 }).corr.slice(0, 6).every((v) => v === null), 'price_corr(7) 前 6 根不是 null')
ok(calc.vhf(bars, { n: 20, a: 1, p: 1 }).vhf.slice(0, 20).every((v) => v === null), 'vhf 前 20 根不是 null')
ok(calc.new2(bars, { short: 4, long: 16, net: 21, er: 42, scale: 100 }).new2.slice(0, 42).every((v) => v === null), 'new2 前 42 根不是 null')
ok(calc.cmo(bars, { n: 7, m: 1 }).cmo.length === N, 'cmo 长度 != bars')

if (failed > 0) {
  console.error(`selftest-indicators-lib: FAIL（${failed} 项）`)
  process.exit(1)
}
console.log(`selftest-indicators-lib: PASS（变体 ${variants.length} / cb ${Object.keys(calc).length} / hash ${meta.sourceHash.slice(0, 12)}…）`)
