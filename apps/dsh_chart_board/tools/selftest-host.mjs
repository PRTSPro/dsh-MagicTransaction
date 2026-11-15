#!/usr/bin/env node
/**
 * selftest-host.mjs —— Host 半的无浏览器回归（不需要装插件、不需要 DSH 在跑）。
 *
 * 为什么要有它：Host 半的错误大多是"装配式"的 —— 路由没挂、令牌栅栏漏了、
 * 窗口算错（`--end` 日粒度 / `--limit` 只取最早 N 根）、缓存没命中、错误码乱。
 * 这些都不需要浏览器就能判红，因此固化成本脚本，改动 engine.js 后**必跑**。
 *
 * 用法：node apps/dsh_chart_board/tools/selftest-host.mjs [--dump <路径>]
 *   默认 dump 到 `工作区\K线看板实现_20261112\_evidence\bars_dump.json`
 *   （供 `selftest-data.py` 与只读 SQL 逐位对拍）。
 *
 * 退出码：0 全过 / 1 有失败。每条失败都打印"实际 vs 期望"。
 */
import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { start } from '../engine.js'

const pkgDir = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const dumpPath = (() => {
  const i = process.argv.indexOf('--dump')
  if (i !== -1 && process.argv[i + 1] !== undefined) return resolve(process.argv[i + 1])
  return 'E:\\A-data\\工作区\\K线看板实现_20261112\\_evidence\\bars_dump.json'
})()

const failures = []
let checks = 0
function check(name, ok, actual) {
  checks += 1
  if (!ok) failures.push(`${name} — 实际：${actual === undefined ? '(未给)' : JSON.stringify(actual)}`)
  process.stdout.write(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : '  ← 实际：' + JSON.stringify(actual)}\n`)
}

/* ------------------------------- fake DSH 运行时 ------------------------------- */

const registered = []
const ctx = {
  connection: {
    // 默认"同源通过"；测试未授权时把 req.__reject 设成 401/403
    requestRejection: (req) => (req && req.__reject !== undefined ? req.__reject : undefined),
  },
  webServer: {
    register: (row) => {
      registered.push(row)
      return () => {}
    },
  },
  effect: (fn) => {
    const dispose = fn()
    return typeof dispose === 'function' ? dispose : () => {}
  },
  logger: { info: () => {}, warn: () => {} },
}

function makeReq(url, { method = 'GET', headers = {}, body, reject } = {}) {
  const listeners = new Map()
  const req = {
    url,
    method,
    headers,
    __reject: reject,
    on: (event, fn) => {
      const list = listeners.get(event) ?? []
      list.push(fn)
      listeners.set(event, list)
      if (event === 'end') {
        if (body !== undefined) req.emit('data', Buffer.from(body, 'utf8'))
        fn()
      }
      return req
    },
    emit: (event, chunk) => {
      for (const fn of listeners.get(event) ?? []) fn(chunk)
      return true
    },
    destroy: () => {},
  }
  return req
}

function makeRes() {
  const out = { status: 0, headers: {}, body: '' }
  const res = {
    statusCode: 0,
    setHeader: (k, v) => {
      out.headers[String(k).toLowerCase()] = v
    },
    end: (chunk) => {
      if (chunk !== undefined) out.body += Buffer.isBuffer(chunk) ? chunk.toString('utf8') : String(chunk)
      out.status = res.statusCode
    },
  }
  return { res, out }
}

async function call(handle, url, opts) {
  const req = makeReq(url, opts)
  const { res, out } = makeRes()
  await handle.routeHandler(req, res)
  let json = null
  try {
    json = JSON.parse(out.body)
  } catch {
    json = null
  }
  return { status: out.status, headers: out.headers, body: out.body, json }
}

const hhmmss = (ms) => {
  const total = Math.floor(ms / 1000)
  return `${String(Math.floor(total / 3600)).padStart(2, '0')}:${String(Math.floor((total % 3600) / 60)).padStart(2, '0')}:${String(total % 60).padStart(2, '0')}`
}

/* ----------------------------------- 开跑 ----------------------------------- */

const handle = await start(ctx, {})
check('注册了 /chart-board 前缀路由', registered.length === 1 && registered[0].path === '/chart-board', registered)

const health = await call(handle, '/chart-board/api/health')
check('GET /health → 200 ok', health.status === 200 && health.json?.ok === true, health.status)
check('health.mdTools.exists = true', health.json?.data?.mdTools?.exists === true, health.json?.data?.mdTools)
check('health.catalog.count > 0', (health.json?.data?.catalog?.count ?? 0) > 0, health.json?.data?.catalog)
check('health.catalog.ok（symbols.json 在）', health.json?.data?.catalog?.ok === true, health.json?.data?.catalog?.error)

const markets = await call(handle, '/chart-board/api/markets')
const mk = markets.json?.data?.markets ?? []
check('GET /markets → crypto 启用', mk.find((m) => m.id === 'crypto')?.enabled === true, mk.map((m) => [m.id, m.enabled]))
check('ashare / fut 未接通且带 reason', ['ashare', 'fut'].every((id) => {
  const m = mk.find((row) => row.id === id)
  return m !== undefined && m.enabled === false && typeof m.reason === 'string' && m.reason.length > 0
}), mk.filter((m) => m.enabled === false))
check('周期共 8 个', (markets.json?.data?.freqs ?? []).length === 8, markets.json?.data?.freqs?.map((f) => f.id))

const sym = await call(handle, '/chart-board/api/symbols?market=crypto&limit=20')
check('GET /symbols?limit=20 → matched 20', sym.json?.data?.matched === 20, sym.json?.data?.matched)
check('symbols 首个是 BTCUSDT（成交额降序）', sym.json?.data?.symbols?.[0] === 'BTCUSDT', sym.json?.data?.symbols?.slice(0, 3))

/* ---- 主链路：取数 → 缓存 → 翻页 ---- */

const t0 = Date.now()
const k1 = await call(handle, '/chart-board/api/kline?market=crypto&symbol=BTCUSDT&freq=1h&limit=300')
const firstWallMs = Date.now() - t0
check('GET /kline BTCUSDT@1h → 200 ok', k1.status === 200 && k1.json?.ok === true, k1.json?.error ?? k1.status)
const bars = k1.json?.data?.bars ?? []
check('bars 长度 = 300', bars.length === 300, bars.length)
check('bars 首/末时间严格递增', bars.every((b, i) => i === 0 || b.t > bars[i - 1].t), bars.slice(0, 2).map((b) => b.t))
check('bars 全字段为有限数', bars.every((b) => ['t', 'o', 'h', 'l', 'c', 'v'].every((k) => Number.isFinite(b[k]))))
check('bars 满足 low <= min(open,close) <= max(open,close) <= high', bars.every((b) => b.l <= Math.min(b.o, b.c) && b.h >= Math.max(b.o, b.c)))
check('meta.cached = false（首请求）', k1.json?.data?.meta?.cached === false, k1.json?.data?.meta?.cached)
check('data.timezone = UTC', k1.json?.data?.timezone === 'UTC', k1.json?.data?.timezone)
check('meta.count = bars.length', k1.json?.data?.meta?.count === bars.length, [k1.json?.data?.meta?.count, bars.length])
process.stdout.write(`      · 首请求 墙钟 ${firstWallMs} ms / CLI ${k1.json?.data?.meta?.cliMs} ms / rowsRead ${k1.json?.data?.meta?.rowsRead} / trimmed ${k1.json?.data?.meta?.trimmed}\n`)

const t1 = Date.now()
const k2 = await call(handle, '/chart-board/api/kline?market=crypto&symbol=BTCUSDT&freq=1h&limit=300')
const secondWallMs = Date.now() - t1
check('同参数二次请求 → 命中缓存', k2.json?.data?.meta?.cached === true, k2.json?.data?.meta?.cached)
check('二次请求 bar 数与内容一致', JSON.stringify(k2.json?.data?.bars) === JSON.stringify(bars))
check(`二次请求明显更快（${secondWallMs} ms vs ${firstWallMs} ms）`, secondWallMs < firstWallMs, [firstWallMs, secondWallMs])
process.stdout.write(`      · 二次 墙钟 ${secondWallMs} ms / cachedAgeMs ${k2.json?.data?.meta?.cachedAgeMs}\n`)

const lastIso = k1.json?.data?.meta?.lastIso
const fwd = await call(handle, `/chart-board/api/kline?market=crypto&symbol=BTCUSDT&freq=1h&limit=50&end=${encodeURIComponent(lastIso)}`)
const fwdBars = fwd.json?.data?.bars ?? []
check('向前翻页（end=首屏最后一根）→ 200 且有数据', fwd.status === 200 && fwdBars.length > 0, [fwd.status, fwdBars.length])
check('翻页数据全部严格早于 end', fwdBars.every((b) => b.t < bars[bars.length - 1].t), fwdBars.length === 0 ? null : [fwdBars[fwdBars.length - 1].t, bars[bars.length - 1].t])
check('翻页与首屏不重叠且相接（翻页末根 + 1 根 = 首屏末根）', fwdBars.length === 0 ? false : fwdBars[fwdBars.length - 1].t + 3_600_000 === bars[bars.length - 1].t, fwdBars.length === 0 ? null : [fwdBars[fwdBars.length - 1].t, bars[bars.length - 1].t])

/* ---- 判据 4：≥2 标的 × ≥2 周期 ---- */

const matrix = [
  ['BTCUSDT', '1d'],
  ['BTCUSDT', '4h'],
  ['ETHUSDT', '1h'],
  ['ETHUSDT', '15m'],
]
for (const [symbol, freq] of matrix) {
  const r = await call(handle, `/chart-board/api/kline?market=crypto&symbol=${symbol}&freq=${freq}&limit=120`)
  const rowBars = r.json?.data?.bars ?? []
  check(`标的×周期 ${symbol}@${freq} → ${rowBars.length} 根`, r.status === 200 && rowBars.length === 120, r.json?.error ?? r.status)
}

/* ---- 错误路径（fail-closed，不许静默降级） ---- */

const cases = [
  ['/chart-board/api/kline?symbol=BTC-USDT&freq=1h', 400, 'bad_symbol'],
  ['/chart-board/api/kline?symbol=A&freq=1h', 400, 'bad_symbol'],
  ['/chart-board/api/kline?symbol=BTCUSDT&freq=2h', 400, 'bad_freq'],
  ['/chart-board/api/kline?symbol=BTCUSDT&freq=1h&limit=0', 400, 'bad_limit'],
  ['/chart-board/api/kline?symbol=BTCUSDT&freq=1h&end=2026/11/11', 400, 'bad_end'],
  ['/chart-board/api/kline?market=ashare&symbol=600000', 400, 'unsupported_market'],
  ['/chart-board/api/nope', 404, 'not_found'],
]
for (const [url, status, code] of cases) {
  const r = await call(handle, url)
  check(`${code} → HTTP ${status}`, r.status === status && r.json?.error?.code === code, [r.status, r.json?.error?.code])
}

// 合法但库里没有的符号：不报 5xx，但必须"空得明白"（count=0 + 有人话 reason），不许静默空白。
const ghost = await call(handle, '/chart-board/api/kline?market=crypto&symbol=ZZZUSDT&freq=1h&limit=10')
check('不存在的符号 → 200 但 count=0 且带 emptyReason', ghost.status === 200 && ghost.json?.data?.meta?.count === 0 && typeof ghost.json?.data?.meta?.emptyReason === 'string', [ghost.status, ghost.json?.data?.meta?.count, ghost.json?.data?.meta?.emptyReason])

const noAuth = await call(handle, '/chart-board/api/health', { reject: 401 })
check('未授权 → 401 unauthorized', noAuth.status === 401 && noAuth.json?.error?.code === 'unauthorized', [noAuth.status, noAuth.json?.error?.code])
const withToken = await call(handle, '/chart-board/api/health', { reject: 401, headers: { 'x-chart-board-token': handle.token } })
check('带 x-chart-board-token → 放行', withToken.status === 200, [withToken.status, withToken.json?.error?.code])
const badToken = await call(handle, '/chart-board/api/health', { reject: 401, headers: { 'x-chart-board-token': 'deadbeef' } })
check('错令牌 → 仍 401', badToken.status === 401, badToken.status)
check('缓存响应带 cache-control: no-store', k1.headers['cache-control'] === 'no-store', k1.headers['cache-control'])

/* ---- 清缓存后必须真的重新取数 ---- */

const clear = await call(handle, '/chart-board/api/cache/clear', { method: 'POST', body: '{}' })
check('POST /cache/clear → ok', clear.status === 200 && clear.json?.ok === true, [clear.status, clear.json?.error?.code])
const k3 = await call(handle, '/chart-board/api/kline?market=crypto&symbol=BTCUSDT&freq=1h&limit=300')
check('清缓存后再请求 → cached = false', k3.json?.data?.meta?.cached === false, k3.json?.data?.meta?.cached)
const wrongMethod = await call(handle, '/chart-board/api/cache/clear', { method: 'GET' })
check('GET /cache/clear → 405', wrongMethod.status === 405 && wrongMethod.json?.error?.code === 'method_not_allowed', [wrongMethod.status, wrongMethod.json?.error?.code])

/* ---- 指标库指纹 / 回测运行 / 成交点（v1.2.0 新增三项） ---- */

const ind = await call(handle, '/chart-board/api/indicators')
check('GET /indicators → 200 ok', ind.status === 200 && ind.json?.ok === true, [ind.status, ind.json?.error?.code])
check('indicators.stale = false（chunk 与源码同指纹）', ind.json?.data?.stale === false, ind.json?.data)
check('indicators.source.hash 是 64 位十六进制', /^[0-9a-f]{64}$/.test(String(ind.json?.data?.source?.hash ?? '')), ind.json?.data?.source)
check('indicators.built.variants > 0', (ind.json?.data?.built?.variants ?? 0) > 0, ind.json?.data?.built)

const runs = await call(handle, '/chart-board/api/runs?market=crypto&limit=5')
const runRows = runs.json?.data?.runs ?? []
check('GET /runs?market=crypto → 200 ok', runs.status === 200 && runs.json?.ok === true, [runs.status, runs.json?.error?.code])
check('runs 只返回 crypto 市场的 run', runRows.length > 0 && runRows.every((r) => r.market === 'crypto'), runRows.map((r) => [r.strategy, r.market]))
check('runs 按 createdAt 倒序', runRows.every((r, i) => i === 0 || String(runRows[i - 1].createdAt) >= String(r.createdAt)), runRows.map((r) => r.createdAt))
const badMarket = await call(handle, '/chart-board/api/runs?market=Crypto!')
check('runs 非法 market → 400 bad_market', badMarket.status === 400 && badMarket.json?.error?.code === 'bad_market', [badMarket.status, badMarket.json?.error?.code])

const run0 = runRows[0]
if (run0 !== undefined) {
  const tr = await call(handle, `/chart-board/api/trades?strategy=${encodeURIComponent(run0.strategy)}&run=${encodeURIComponent(run0.runId)}`)
  const td = tr.json?.data
  const leg0 = (td?.legs ?? [])[0]
  check('GET /trades → 200 且 legs > 0', tr.status === 200 && (td?.legs?.length ?? 0) > 0, [tr.status, tr.json?.error?.code, td?.legs?.length])
  check('trades 首腿八个字段齐全', leg0 !== undefined && ['action', 'side', 'time', 'price', 'size', 'pnl', 'symbol', 'fee'].every((k) => k in leg0), leg0)
  check('trades.time 是 UTC naive', /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(String(leg0?.time ?? '')), leg0?.time)
  check('trades 汇总自洽（opens+closes = legs）', (td?.summary?.opens ?? -1) + (td?.summary?.closes ?? -1) === (td?.legs?.length ?? -2), td?.summary)
  const badPath = await call(handle, '/chart-board/api/trades?strategy=..%2F..&run=x')
  check('trades 非法路径 → 400 bad_path', badPath.status === 400 && badPath.json?.error?.code === 'bad_path', [badPath.status, badPath.json?.error?.code])
}

/* ---- 降级 HTML 页 ---- */

const page = await call(handle, '/chart-board')
check('GET /chart-board → HTML 降级页', page.status === 200 && /text\/html/.test(String(page.headers['content-type'])) && page.body.includes('Host API'), page.status)

/* ---- 给数据对拍留证据：固定窗口，便于 SQL 复算 ---- */

const dumpReq = '/chart-board/api/kline?market=crypto&symbol=BTCUSDT&freq=1h&limit=48&end=2026-11-08%2000:00:00'
const dumpRes = await call(handle, dumpReq)
const dumpJson = dumpRes.json?.data ?? null
mkdirSync(dirname(dumpPath), { recursive: true })
writeFileSync(dumpPath, JSON.stringify({
  schema: 1,
  generatedAt: new Date().toISOString(),
  request: dumpReq,
  symbol: dumpJson?.symbol ?? 'BTCUSDT',
  freq: dumpJson?.freq ?? '1h',
  bars: dumpJson?.bars ?? [],
  meta: dumpJson?.meta ?? null,
}, null, 1), 'utf8')
check('对拍样本已落盘（48 根 @1h，end=2026-11-08 00:00:00 UTC）', (dumpJson?.bars?.length ?? 0) === 48, dumpJson?.bars?.length)
process.stdout.write(`      · dump: ${dumpPath}\n`)

/* ----------------------------------- 结果 ----------------------------------- */

process.stdout.write(`\n${failures.length === 0 ? 'ALL PASS' : 'FAILED'}  ${checks - failures.length}/${checks}\n`)
if (failures.length > 0) {
  for (const row of failures) process.stdout.write(`  ✗ ${row}\n`)
}
handle.stop()
process.exit(failures.length === 0 ? 0 : 1)
