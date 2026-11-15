/**
 * dsh-chart-board —— K 线看板（Host 半）。
 *
 * 为什么单独一个文件：Cordis 的 ESM 插件模块被 Node 模块缓存（loader 用裸 `import(name)`，
 * 不做 cache-busting），所以 `index.js` 每次激活都用 `./engine.js?v=<ts>` 重新 import 本文件
 * —— 改完代码只需「停用→启用」插件，不必重启 DSH 进程（同一进程还承载 GUI 会话）。
 *
 * 本文件**只做只读取数**，绝不写数据层（lake / fact / raw 一律不碰）：
 *   1) `GET /chart-board/api/kline?market=crypto&symbol=BTCUSDT&freq=1h&limit=500[&end=...]`
 *      → 起 `md_tools crypto query` 导出 CSV（唯一取数通道）→ 解析 → 适配成
 *        KLineChart 的 KLineData（`{t,o,h,l,c,v,qv}`，t = 开盘时刻毫秒，UTC）；
 *   2) `GET /chart-board/api/symbols`  → 标的清单（包内 `data/symbols.json`，由 `tools/gen-symbols.py`
 *      从 crypto lake 只读生成；库里没有的符号仍可手输，走 kline 接口自然报空）；
 *   3) `GET /chart-board/api/health|markets` + `POST /chart-board/api/cache/clear`（排障用）。
 *
 * 口径与陷阱（全部实测，改之前先读 README「已知陷阱」）：
 *   - 加密 `ts` 是 **UTC naive**（无时区）；本看板一律按 UTC 解释并在 UI 显式标注。
 *   - `--end` 是 **日粒度含当日**（`ts < end + INTERVAL 1 DAY`）⇒ 本文件**不传 --end**，
 *     只用 `--start` + JS 侧上界过滤，避免"想取 06:00 却拿到次日 05:00"。
 *   - `--limit` 作用在 `ORDER BY ts ASC LIMIT n` 上 ⇒ 拿到的是**窗口内最早的 n 根**；
 *     要看"最近 n 根"必须自己算窗口起点后取尾部。
 *   - envelope 的 `rows/min_ts/max_ts` 是 WHERE 窗口统计，**不是导出文件行数** ⇒ 行数一律数 CSV。
 *
 * fail-closed：CLI 非 0 / 超时 / CSV 列数不符 / 解析失败 ⇒ 返回 `ok:false` + 错误码，
 * **绝不返回半截数据或填 0 冒充**。窗口内确实没有数据 ⇒ `ok:true, bars:[]` + `emptyReason`。
 */
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, unlinkSync, writeFileSync } from 'node:fs'
import { spawn } from 'node:child_process'
import { createHash, randomBytes, timingSafeEqual } from 'node:crypto'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { hashLibrary } from './tools/lib/library-hash.mjs'

/* ------------------------------------------------------------------ 常量 */

/** 单次 POST body 上限（本插件只有 cache/clear 一个 POST，无 body）。 */
const MAX_BODY_BYTES = 16 * 1024
/** 子进程输出保留上限（字节）；超出截断并标注。 */
const MAX_CHILD_OUTPUT = 4 * 1024 * 1024
/** 数据滞后容忍窗口：用来把"最近 n 根"的窗口往前放，避免整体落在新数据还没到的空档里。
 *  依据：`crypto status` 实测 cadence_hours=26、median lag ≈11h ⇒ 48h 足够且不至于读太多行。 */
const LAG_ALLOWANCE_MS = 48 * 3600 * 1000
/** CSV 单行最大字节（防畸形行把内存吃满；正常一行 <200 B）。 */
const MAX_CSV_LINE_BYTES = 4096
/** 日志文件保留上限（字节）；超出后截断重写（本插件日志只用于排障）。 */
const MAX_LOG_BYTES = 512 * 1024
/** run.json 读取上限（正常 <20 KB；防畸形文件把内存吃满）。 */
const MAX_RUN_JSON_BYTES = 256 * 1024
/** trades.json 读取上限（实测 17,794 腿 ≈ 4.5 MB；32 MB 足够覆盖大样本）。 */
const MAX_TRADES_BYTES = 32 * 1024 * 1024
/** 单次列出的回测 run 上限（按 created_at 倒序截断）。 */
const MAX_RUNS = 200
/** 回测目录名只允许这些字符（防路径穿越；报告目录全是 ASCII 名字）。 */
const RUN_SEGMENT_RE = /^[A-Za-z0-9._-]{1,120}$/

/* -------------------------------------------------------------- 频率表 */

/**
 * 加密域在役 8 个周期（`crypto status --json` 的 `freqs` 实测值）。
 * `kc` = 交给 KLineChart `chart.setPeriod({span, type})` 的映射。
 */
const FREQS = [
  { id: '1m', ms: 60_000, label: '1 分', kc: { type: 'minute', span: 1 } },
  { id: '5m', ms: 300_000, label: '5 分', kc: { type: 'minute', span: 5 } },
  { id: '15m', ms: 900_000, label: '15 分', kc: { type: 'minute', span: 15 } },
  { id: '30m', ms: 1_800_000, label: '30 分', kc: { type: 'minute', span: 30 } },
  { id: '1h', ms: 3_600_000, label: '1 时', kc: { type: 'hour', span: 1 } },
  { id: '4h', ms: 14_400_000, label: '4 时', kc: { type: 'hour', span: 4 } },
  { id: '8h', ms: 28_800_000, label: '8 时', kc: { type: 'hour', span: 8 } },
  { id: '1d', ms: 86_400_000, label: '日', kc: { type: 'day', span: 1 } },
]
const FREQ_BY_ID = new Map(FREQS.map((f) => [f.id, f]))

/**
 * 市场清单。A 股/期货当前**没有** K 线查询 CLI（`adata help` 里没有对应动词），
 * 本单不补通道 ⇒ 显式 `enabled:false` + reason，前端置灰并原样显示理由（不假装支持）。
 */
const MARKETS = [
  {
    id: 'crypto',
    label: '加密（USDT 永续）',
    enabled: true,
    timezone: 'UTC',
    barTimeBasis: 'bar 开盘时刻（UTC naive，来自 ducklake_crypto_v2.kline.ts）',
    source: 'ducklake_crypto_v2.kline',
    via: 'md_tools crypto query',
    freqs: FREQS.map((f) => f.id),
  },
  {
    id: 'ashare',
    label: 'A 股',
    enabled: false,
    reason: 'A 股（biz 库）没有 K 线查询 CLI，本单未补通道；架构已留位（expand: 加 query 动词后填 enabled=true）',
  },
  {
    id: 'fut',
    label: '期货',
    enabled: false,
    reason: '期货（fut 库）没有 K 线查询 CLI，本单未补通道；架构已留位（同上）',
  },
]
const MARKET_BY_ID = new Map(MARKETS.map((m) => [m.id, m]))

/* -------------------------------------------------------------- 小工具 */

const nowMs = () => Date.now()

/** 本地时区 ISO 时间（人读，带 +08:00 偏移）。 */
function isoLocal(ms) {
  if (ms === undefined || ms === null) return '—'
  const d = new Date(ms)
  const pad = (n, w = 2) => String(n).padStart(w, '0')
  const off = -d.getTimezoneOffset()
  const sign = off >= 0 ? '+' : '-'
  const abs = Math.abs(off)
  return (
    d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) +
    ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds()) +
    ' ' + sign + pad(Math.floor(abs / 60)) + ':' + pad(abs % 60)
  )
}

/** UTC naive `YYYY-MM-DD HH:MM:SS`（md_tools 的 --start 只认这个形态）。 */
function fmtUtcNaive(ms) {
  const d = new Date(ms)
  const pad = (n, w = 2) => String(n).padStart(w, '0')
  return (
    d.getUTCFullYear() + '-' + pad(d.getUTCMonth() + 1) + '-' + pad(d.getUTCDate()) +
    ' ' + pad(d.getUTCHours()) + ':' + pad(d.getUTCMinutes()) + ':' + pad(d.getUTCSeconds())
  )
}

/** `YYYY-MM-DD[ HH:MM[:SS]]`（UTC naive，本地不做时区换算）→ epoch ms；非法返回 null。 */
function parseUtcNaive(text) {
  const m = /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?$/.exec(String(text ?? '').trim())
  if (m === null) return null
  const ms = Date.UTC(
    Number(m[1]), Number(m[2]) - 1, Number(m[3]),
    Number(m[4] ?? 0), Number(m[5] ?? 0), Number(m[6] ?? 0),
  )
  return Number.isFinite(ms) ? ms : null
}

function clamp(value, lo, hi) {
  if (!Number.isFinite(value)) return lo
  return Math.min(hi, Math.max(lo, value))
}

/** 取 stderr 末 n 行（错误细节只回尾部，避免把整段日志塞进响应）。 */
const tail = (text, n = 6) => String(text ?? '').trim().split(/\r?\n/).slice(-n).join('\n')

function safeEqual(a, b) {
  const ba = Buffer.from(String(a))
  const bb = Buffer.from(String(b))
  if (ba.length !== bb.length) return false
  return timingSafeEqual(ba, bb)
}

/** 读 UTF-8 JSON（去 BOM；文件不存在返回 undefined，坏 JSON 抛错由调用方定性）。 */
function readJsonUtf8(file) {
  if (!existsSync(file)) return undefined
  const raw = readFileSync(file, 'utf8').replace(/^\uFEFF/, '')
  if (raw.trim() === '') return undefined
  return JSON.parse(raw)
}

/**
 * 有界读 JSON：返回 `{ok,value,size,mtime}` 或 `{ok:false,code,message}`。
 * 回测产物属于**用户目录**，不外抛异常（一个坏文件不能让整个接口 500）。
 */
function readJsonBounded(file, maxBytes) {
  const st = statSync(file, { throwIfNoEntry: false })
  if (st === undefined || !st.isFile()) return { ok: false, code: 'missing', message: `文件不存在：${file}` }
  if (st.size > maxBytes) {
    return { ok: false, code: 'too_large', message: `文件 ${st.size} 字节，超过上限 ${maxBytes}：${file}` }
  }
  try {
    return { ok: true, value: JSON.parse(readFileSync(file, 'utf8').replace(/^\uFEFF/, '')), size: st.size, mtime: st.mtimeMs }
  } catch (error) {
    return { ok: false, code: 'bad_json', message: `JSON 解析失败：${file}（${String(error?.message ?? error)}）` }
  }
}

/** 符号合法性：Binance USDT 永续的常见形态；只允许字母数字，2~24 位。 */
const SYMBOL_RE = /^[A-Z0-9]{2,24}$/

/** 价格精度：按数量级给"够用又不糊"的小数位（UI 用，不影响数据）。 */
function pricePrecisionFor(price) {
  const p = Number(price)
  if (!Number.isFinite(p) || p <= 0) return 2
  if (p >= 1000) return 1
  if (p >= 100) return 2
  if (p >= 10) return 3
  if (p >= 1) return 4
  if (p >= 0.1) return 5
  if (p >= 0.01) return 6
  if (p >= 0.001) return 7
  return 8
}

/* ---------------------------------------------------------------- 入口 */

export async function start(ctx, config = {}) {
  const dshHome = process.env.DSH_HOME || path.join(os.homedir(), '.dsh')
  const stateDir = path.join(dshHome, 'storages', 'chart-board')
  mkdirSync(stateDir, { recursive: true })
  const tmpDir = path.join(stateDir, 'tmp')
  mkdirSync(tmpDir, { recursive: true })
  const tokenFile = path.join(stateDir, 'control.token')
  const logFile = path.join(stateDir, 'board.log')

  const packageDir = path.dirname(fileURLToPath(import.meta.url))
  const mdToolsBin = String(config.mdTools || 'E:\\A-data\\scripts\\md_tools\\target\\release\\md_tools.exe')
  const repoRoot = path.resolve(String(config.repoRoot || 'E:\\A-data'))
  /** 回测产物根（只读）：`报告/回测/<strategy>/<run_id>/`。 */
  const reportRoot = path.join(repoRoot, '报告', '回测')
  const indicatorsDir = path.join(packageDir, 'indicators')
  const indicatorChunkFile = path.join(packageDir, 'ui', 'client.indicators.js')
  const defaultBars = clamp(Number(config.defaultBars ?? 500), 50, 5000)
  const maxBars = clamp(Number(config.maxBars ?? 1500), defaultBars, 5000)
  const cacheTtlMs = clamp(Number(config.cacheTtlMs ?? 60_000), 1_000, 600_000)
  const cacheMax = clamp(Number(config.cacheMax ?? 64), 4, 512)
  const barTimeoutMs = clamp(Number(config.barTimeoutMs ?? 30_000), 5_000, 180_000)

  const log = (level, message) => {
    const line = isoLocal(nowMs()) + ' [' + level + '] ' + message
    try {
      try {
        if (statSync(logFile).size > MAX_LOG_BYTES) writeFileSync(logFile, '', 'utf8')
      } catch {
        /* 文件不存在：直接追加即可 */
      }
      writeFileSync(logFile, line + '\n', { flag: 'a', encoding: 'utf8' })
    } catch {
      /* 落盘失败不阻断服务 */
    }
    const logger = ctx.logger
    if (level === 'error') logger?.warn?.('chart-board: ' + message)
    else logger?.info?.('chart-board: ' + message)
  }

  /* ---- 控制令牌（CLI/Agent 的第二把钥匙；浏览器侧仍走 DSH 同源栅栏）---- */
  let token = ''
  try {
    token = existsSync(tokenFile) ? readFileSync(tokenFile, 'utf8').trim() : ''
  } catch {
    token = ''
  }
  if (token === '') {
    token = randomBytes(32).toString('hex')
    try {
      writeFileSync(tokenFile, token + '\n', 'utf8')
    } catch (error) {
      log('error', 'control.token 写失败: ' + String(error))
    }
  }

  /* ------------------------------------------------------- 标的清单 */

  const symbolsFile = path.join(packageDir, 'data', 'symbols.json')
  let catalog = { schema: 0, symbols: [], count: 0, lastDay: null, generatedAt: null, error: 'symbols.json 未载入' }
  const loadCatalog = () => {
    try {
      const raw = readJsonUtf8(symbolsFile)
      if (raw === undefined) {
        catalog = { schema: 0, symbols: [], count: 0, lastDay: null, generatedAt: null, error: 'symbols.json 不存在（跑 tools/gen-symbols.py 生成）' }
        log('error', catalog.error)
        return
      }
      const list = Array.isArray(raw.symbols) ? raw.symbols : []
      catalog = {
        schema: Number(raw.schema ?? 0),
        generatedAt: raw.generatedAt ?? null,
        lastDay: raw.lastDay ?? null,
        source: raw.source ?? null,
        count: list.length,
        symbols: list
          .filter((row) => row && typeof row.s === 'string' && SYMBOL_RE.test(row.s))
          .map((row) => ({
            symbol: row.s,
            qv: Number(row.qv ?? 0),
            last: Number(row.p ?? 0),
            precision: Number.isFinite(Number(row.prec)) ? Number(row.prec) : pricePrecisionFor(row.p),
            firstTs: typeof row.firstTs === 'string' ? row.firstTs : null,
            lastTs: typeof row.lastTs === 'string' ? row.lastTs : null,
          })),
        error: null,
      }
      log('info', `标的清单载入：${catalog.count} 个（数据日 ${catalog.lastDay ?? '—'}）`)
    } catch (error) {
      catalog = { schema: 0, symbols: [], count: 0, lastDay: null, generatedAt: null, error: 'symbols.json 解析失败: ' + String(error) }
      log('error', catalog.error)
    }
  }
  loadCatalog()
  const catalogIndex = () => new Map(catalog.symbols.map((row) => [row.symbol, row]))

  /* --------------------------------------------------------- LRU 缓存 */

  /** key = 归一化参数；value = { payload, createdAtMs }。Map 的插入顺序即 LRU 顺序。 */
  const cache = new Map()
  /** 同 key 并发请求合并（KLineChart 会连发 init/forward，避免重复起 CLI）。 */
  const pending = new Map()
  const cacheStats = { hits: 0, misses: 0, evictions: 0, expirations: 0, shared: 0, cliRuns: 0, cliMsTotal: 0, lastCliMs: null }

  const cacheGet = (key) => {
    const hit = cache.get(key)
    if (hit === undefined) return null
    if (nowMs() - hit.createdAtMs > cacheTtlMs) {
      cache.delete(key)
      cacheStats.expirations += 1
      return null
    }
    cache.delete(key)
    cache.set(key, hit)
    return hit
  }
  const cacheSet = (key, payload) => {
    cache.set(key, { payload, createdAtMs: nowMs() })
    while (cache.size > cacheMax) {
      const oldest = cache.keys().next().value
      cache.delete(oldest)
      cacheStats.evictions += 1
    }
  }

  /* ------------------------------------------------------- 子进程封装 */

  /**
   * 跑一个子进程并收 stdout/stderr：输出有界、可超时、超时整树 kill（不留孤儿进程）。
   * @returns { rc, stdout, stderr, ms, timedOut, spawnError? }
   */
  const runCli = (file, args, { cwd = repoRoot, timeoutMs = barTimeoutMs, env = {} } = {}) => new Promise((resolve) => {
    const started = nowMs()
    let out = ''
    let err = ''
    let timedOut = false
    let child
    try {
      child = spawn(file, args, {
        cwd,
        windowsHide: true,
        env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1', ...env },
      })
    } catch (error) {
      resolve({ rc: -1, stdout: '', stderr: String(error), ms: 0, timedOut: false, spawnError: true })
      return
    }
    const timer = setTimeout(() => {
      timedOut = true
      try {
        spawn('taskkill', ['/pid', String(child.pid), '/T', '/F'], { windowsHide: true })
      } catch {
        /* 忽略 */
      }
      try {
        child.kill()
      } catch {
        /* 忽略 */
      }
    }, timeoutMs)
    child.stdout?.on('data', (chunk) => {
      if (out.length < MAX_CHILD_OUTPUT) out += chunk.toString('utf8')
    })
    child.stderr?.on('data', (chunk) => {
      if (err.length < MAX_CHILD_OUTPUT) err += chunk.toString('utf8')
    })
    child.on('error', (error) => { err += '\n' + String(error) })
    child.on('close', (code) => {
      clearTimeout(timer)
      resolve({ rc: code ?? -1, stdout: out, stderr: err, ms: nowMs() - started, timedOut })
    })
  })

  /** 取 CLI 的 envelope（`--json` 契约：stdout 末行 schema=1）；拿不到就 null，不猜。 */
  const parseEnvelope = (stdout) => {
    const lines = String(stdout ?? '').split(/\r?\n/).filter((line) => line.trim() !== '')
    for (let i = lines.length - 1; i >= 0; i -= 1) {
      const line = lines[i].trim()
      if (!line.startsWith('{')) continue
      try {
        const parsed = JSON.parse(line)
        if (parsed !== null && typeof parsed === 'object') return parsed
      } catch {
        /* 继续往前找 */
      }
    }
    return null
  }

  /* ----------------------------------------------------- CSV → K 线 */

  const KLINE_COLUMNS = ['symbol', 'freq', 'ts', 'open', 'high', 'low', 'close', 'volume', 'quote_volume', 'trades', 'taker_buy_volume', 'taker_buy_quote_volume']

  /**
   * 解析 `md_tools crypto query --out *.csv` 的导出文件。
   * 列契约固定 12 列（见 README）；列数/表头不符、行字段非数字 ⇒ 抛错（调用方转 bad_csv）。
   */
  const parseKlineCsv = (text) => {
    const rows = []
    let header = null
    let lineNo = 0
    for (const rawLine of String(text ?? '').split(/\r?\n/)) {
      lineNo += 1
      const line = rawLine.trim()
      if (line === '') continue
      if (Buffer.byteLength(line) > MAX_CSV_LINE_BYTES) throw new Error(`第 ${lineNo} 行超长（>${MAX_CSV_LINE_BYTES} B）`)
      const cells = line.split(',')
      if (header === null) {
        header = cells
        if (header.length !== KLINE_COLUMNS.length) {
          throw new Error(`CSV 表头列数 ${header.length} ≠ ${KLINE_COLUMNS.length}：${header.join(',')}`)
        }
        for (let i = 0; i < KLINE_COLUMNS.length; i += 1) {
          if (header[i].trim() !== KLINE_COLUMNS[i]) {
            throw new Error(`CSV 第 ${i + 1} 列应为 "${KLINE_COLUMNS[i]}"，实际 "${header[i]}"`)
          }
        }
        continue
      }
      if (cells.length !== KLINE_COLUMNS.length) throw new Error(`第 ${lineNo} 行列数 ${cells.length} ≠ ${KLINE_COLUMNS.length}`)
      const ms = parseUtcNaive(cells[2])
      if (ms === null) throw new Error(`第 ${lineNo} 行 ts 非法：${cells[2]}`)
      const o = Number(cells[3])
      const hi = Number(cells[4])
      const lo = Number(cells[5])
      const c = Number(cells[6])
      const v = Number(cells[7])
      const qv = Number(cells[8])
      if (![o, hi, lo, c, v, qv].every((x) => Number.isFinite(x))) throw new Error(`第 ${lineNo} 行数值列非法`)
      rows.push({ symbol: cells[0], freq: cells[1], t: ms, o, h: hi, l: lo, c, v, qv })
    }
    if (header === null) throw new Error('CSV 没有表头')
    return rows
  }

  /* ------------------------------------------------------ 取数主流程 */

  /**
   * 取一段 K 线。
   * @param {{ symbol: string, freq: string, limit: number, end?: number|null }} q
   */
  const fetchKline = async (q) => {
    const freq = FREQ_BY_ID.get(q.freq)
    const catIndex = catalogIndex()
    const known = catIndex.get(q.symbol) || null

    // 窗口：以 end（缺省 = 现在）为右边界，向前放 limit + lagBars 根。
    const lagBars = Math.ceil(LAG_ALLOWANCE_MS / freq.ms)
    const spanBars = Math.min(20_000, q.limit + lagBars)
    const endRef = q.end ?? nowMs()
    const startMs = endRef - spanBars * freq.ms
    const startStr = fmtUtcNaive(startMs)

    const stamp = nowMs().toString(36) + '-' + process.pid.toString(36) + '-' + Math.random().toString(36).slice(2, 8)
    const csvPath = path.join(tmpDir, 'kline-' + stamp + '.csv')
    const args = [
      'crypto', 'query',
      '--symbol', q.symbol,
      '--freq', q.freq,
      '--start', startStr,
      '--limit', String(spanBars),
      '--out', csvPath,
      '--json',
    ]

    cacheStats.cliRuns += 1
    const cli = await runCli(mdToolsBin, args, { timeoutMs: barTimeoutMs })
    cacheStats.cliMsTotal += cli.ms
    cacheStats.lastCliMs = cli.ms

    let csvText = ''
    let csvBytes = 0
    try {
      if (existsSync(csvPath)) {
        csvBytes = statSync(csvPath).size
        csvText = readFileSync(csvPath, 'utf8')
      }
    } finally {
      try {
        if (existsSync(csvPath)) unlinkSync(csvPath)
      } catch {
        /* 临时文件删不掉不影响结果 */
      }
    }

    if (cli.timedOut) {
      return { ok: false, code: 'cli_timeout', message: `md_tools 超时（>${barTimeoutMs} ms）`, detail: { args, stderrTail: tail(cli.stderr) } }
    }
    if (cli.rc !== 0) {
      const env = parseEnvelope(cli.stdout)
      return {
        ok: false,
        code: 'cli_failed',
        message: `md_tools crypto query 退出码 ${cli.rc}${env?.error?.code ? ' / ' + env.error.code : ''}`,
        detail: { args, rc: cli.rc, stderrTail: tail(cli.stderr), envelope: env ?? null },
      }
    }
    if (csvText === '') {
      return { ok: false, code: 'no_csv', message: 'md_tools 返回成功但没有导出 CSV 文件', detail: { args } }
    }

    let rows
    try {
      rows = parseKlineCsv(csvText)
    } catch (error) {
      return { ok: false, code: 'bad_csv', message: 'CSV 解析失败：' + String(error?.message ?? error), detail: { args, csvBytes } }
    }

    // 上界过滤（--end 语义是"含当日"，所以本插件不传 --end，自己按毫秒裁）+ 去重排序。
    const seen = new Set()
    const bars = []
    for (const row of rows) {
      if (q.end !== undefined && q.end !== null && row.t >= q.end) continue
      if (seen.has(row.t)) continue
      seen.add(row.t)
      bars.push(row)
    }
    bars.sort((a, b) => a.t - b.t)
    const rowsRead = bars.length
    const kept = bars.length > q.limit ? bars.slice(bars.length - q.limit) : bars
    const trimmed = rowsRead - kept.length

    const firstTs = kept.length > 0 ? kept[0].t : null
    const lastTs = kept.length > 0 ? kept[kept.length - 1].t : null
    // 左侧是否还有更早的数据：用标的清单里的首个 1d 时刻做下界（拿不到就假定还有，让前端再试一页）。
    const floorMs = known?.firstTs ? parseUtcNaive(known.firstTs) : null
    const moreForward = kept.length === 0 ? false : (floorMs === null ? true : firstTs > floorMs + freq.ms)

    return {
      ok: true,
      data: {
        market: 'crypto',
        symbol: q.symbol,
        freq: q.freq,
        freqLabel: freq.label,
        timezone: 'UTC',
        source: 'ducklake_crypto_v2.kline',
        via: 'md_tools crypto query',
        bars: kept.map((row) => ({ t: row.t, o: row.o, h: row.h, l: row.l, c: row.c, v: row.v, qv: row.qv })),
        meta: {
          count: kept.length,
          requestedLimit: q.limit,
          window: { start: startStr, end: fmtUtcNaive(endRef), spanBars, lagBars },
          firstTs,
          lastTs,
          firstIso: firstTs === null ? null : fmtUtcNaive(firstTs),
          lastIso: lastTs === null ? null : fmtUtcNaive(lastTs),
          rowsRead,
          trimmed,
          csvBytes,
          cliMs: cli.ms,
          more: { forward: moreForward, backward: false, basis: floorMs === null ? 'no-catalog-floor' : 'catalog-first-ts' },
          precision: known?.precision ?? pricePrecisionFor(kept.length > 0 ? kept[kept.length - 1].c : 0),
          emptyReason: kept.length === 0
            ? `窗口 ${startStr} ~ ${fmtUtcNaive(endRef)}（UTC）内没有 K 线：该标的可能已停止更新，或周期/标的写错`
            : null,
        },
      },
    }
  }

  /* ------------------------------------------------ 回测 run / 成交点（只读） */

  const runSegmentOk = (s) => typeof s === 'string' && RUN_SEGMENT_RE.test(s) && s !== '.' && s !== '..'

  /** 从 run.json 推断市场：优先 `run.market`，其次池成员 `crypto:BTCUSDT` 前缀，最后看策略名。 */
  const inferRunMarket = (run, strategyName) => {
    if (typeof run.market === 'string' && run.market !== '') return run.market
    const members = Array.isArray(run.pool && run.pool.members) ? run.pool.members : []
    for (const m of members) {
      const hit = /^([a-z]+):/.exec(String((m && m.source) || ''))
      if (hit !== null) return hit[1]
    }
    const name = String(run.strategy ?? strategyName ?? '')
    if (/crypto/i.test(name)) return 'crypto'
    return 'unknown'
  }

  const runSymbols = (run) => {
    const members = Array.isArray(run.pool && run.pool.members) ? run.pool.members : []
    const out = []
    for (const m of members) {
      const src = String((m && m.source) || '')
      const hit = /^[a-z]+:(.+)$/.exec(src)
      const sym = (hit === null ? src : hit[1]).toUpperCase()
      if (SYMBOL_RE.test(sym) && !out.includes(sym)) out.push(sym)
    }
    return out
  }

  /** 列回测 run（只读，按 created_at 倒序）；坏 run.json 跳过、不阻断整表。 */
  const listRuns = (marketFilter, limit) => {
    let strategies = []
    try {
      strategies = readdirSync(reportRoot, { withFileTypes: true })
    } catch (error) {
      return { ok: false, code: 'report_root_missing', message: `回测目录不可读：${reportRoot}（${String(error?.code ?? error)}）` }
    }
    const out = []
    for (const s of strategies) {
      if (!s.isDirectory() || !runSegmentOk(s.name)) continue
      let runs = []
      try {
        runs = readdirSync(path.join(reportRoot, s.name), { withFileTypes: true })
      } catch {
        continue
      }
      for (const r of runs) {
        if (!r.isDirectory() || !runSegmentOk(r.name)) continue
        const dir = path.join(reportRoot, s.name, r.name)
        const parsed = readJsonBounded(path.join(dir, 'run.json'), MAX_RUN_JSON_BYTES)
        if (!parsed.ok) continue
        const run = parsed.value !== null && typeof parsed.value === 'object' ? parsed.value : {}
        const market = inferRunMarket(run, s.name)
        if (marketFilter !== 'all' && market !== marketFilter) continue
        const tradesStat = statSync(path.join(dir, 'trades.json'), { throwIfNoEntry: false })
        const tradesExists = tradesStat !== undefined && tradesStat.isFile()
        const createdAt = String(run.created_at ?? isoLocal(parsed.mtime))
        out.push({
          strategy: s.name,
          runId: r.name,
          market,
          createdAt,
          start: run.start ?? null,
          end: run.end ?? null,
          bars: run.bars ?? null,
          mode: run.mode ?? null,
          symbols: runSymbols(run),
          trades: { exists: tradesExists, bytes: tradesExists ? tradesStat.size : 0, mtime: tradesExists ? isoLocal(tradesStat.mtimeMs) : null },
          _sortKey: createdAt + '|' + r.name,
        })
      }
    }
    out.sort((a, b) => (a._sortKey < b._sortKey ? 1 : a._sortKey > b._sortKey ? -1 : 0))
    const runs = out.slice(0, limit).map(({ _sortKey, ...rest }) => rest)
    return { ok: true, runs, total: out.length, root: reportRoot, market: marketFilter }
  }

  /** 读某个 run 的成交腿（只读）；返回裁剪后的字段，避免把无关大字段回给浏览器。 */
  const loadTrades = (strategy, runId) => {
    if (!runSegmentOk(strategy) || !runSegmentOk(runId)) {
      return { ok: false, code: 'bad_path', message: `策略名/run id 非法："${strategy}" / "${runId}"` }
    }
    const dir = path.resolve(reportRoot, strategy, runId)
    const rel = path.relative(reportRoot, dir)
    if (rel.startsWith('..') || path.isAbsolute(rel)) {
      return { ok: false, code: 'bad_path', message: '解析出的路径不在回测目录内' }
    }
    const parsed = readJsonBounded(path.join(dir, 'trades.json'), MAX_TRADES_BYTES)
    if (!parsed.ok) {
      return {
        ok: false,
        code: parsed.code === 'missing' ? 'trades_missing' : parsed.code,
        message: parsed.code === 'missing' ? `该 run 没有 trades.json：${dir}` : parsed.message,
      }
    }
    if (!Array.isArray(parsed.value)) return { ok: false, code: 'bad_trades', message: 'trades.json 不是腿数组' }
    const legs = []
    let opens = 0
    let closes = 0
    let win = 0
    let loss = 0
    let pnlSum = 0
    for (const row of parsed.value) {
      if (row === null || typeof row !== 'object') continue
      const action = row.action === 'open' || row.action === 'close' ? row.action : null
      const price = Number(row.price)
      if (action === null || !Number.isFinite(price)) continue
      const pnlRaw = Number(row.pnl)
      const pnl = Number.isFinite(pnlRaw) ? pnlRaw : null
      if (action === 'open') opens += 1
      else {
        closes += 1
        if (pnl !== null) {
          pnlSum += pnl
          if (pnl > 0) win += 1
          else if (pnl < 0) loss += 1
        }
      }
      legs.push({
        action,
        side: row.side === 'sell' ? 'sell' : 'buy',
        time: String(row.time ?? ''),
        price,
        size: Number.isFinite(Number(row.size)) ? Number(row.size) : null,
        pnl,
        symbol: String(row.symbol ?? ''),
        fee: Number.isFinite(Number(row.fee)) ? Number(row.fee) : null,
      })
    }
    const runParsed = readJsonBounded(path.join(dir, 'run.json'), MAX_RUN_JSON_BYTES)
    const run = runParsed.ok && runParsed.value !== null && typeof runParsed.value === 'object' ? runParsed.value : {}
    return {
      ok: true,
      data: {
        strategy,
        runId,
        dir,
        legs,
        summary: {
          legs: legs.length,
          opens,
          closes,
          roundTrips: closes,
          win,
          loss,
          winRate: closes > 0 ? win / closes : null,
          pnlSum,
        },
        meta: {
          start: run.start ?? null,
          end: run.end ?? null,
          bars: run.bars ?? null,
          mode: run.mode ?? null,
          symbols: runSymbols(run),
          createdAt: String(run.created_at ?? ''),
          sizeBytes: parsed.size,
        },
      },
    }
  }

  /** 指标库状态：源码指纹（实时）vs 已构建 chunk 的指纹。 */
  const indicatorStatus = () => {
    let source = null
    try {
      const h = hashLibrary(indicatorsDir)
      source = { hash: h.hash, files: h.files, bytes: h.bytes, dir: indicatorsDir }
    } catch (error) {
      source = { error: String(error?.message ?? error), dir: indicatorsDir }
    }
    let built = { present: false, file: indicatorChunkFile }
    try {
      const st = statSync(indicatorChunkFile)
      const head = readFileSync(indicatorChunkFile, 'utf8').split('\n', 24).join('\n')
      const hashMatch = /sourceHash\s*=\s*([0-9a-f]{64})/.exec(head)
      const filesMatch = /files\s*=\s*(\d+)/.exec(head)
      const variantsMatch = /variants\s*=\s*(\d+)/.exec(head)
      const builtAtMatch = /生成时间\s*=\s*([^\s*]+)/.exec(head)
      built = {
        present: true,
        file: indicatorChunkFile,
        bytes: st.size,
        sourceHash: hashMatch === null ? null : hashMatch[1],
        files: filesMatch === null ? null : Number(filesMatch[1]),
        variants: variantsMatch === null ? null : Number(variantsMatch[1]),
        builtAt: builtAtMatch === null ? null : builtAtMatch[1],
      }
    } catch (error) {
      built = { present: false, file: indicatorChunkFile, error: String(error?.code ?? error) }
    }
    const stale = source === null || source.hash === undefined ? true : (!built.present || built.sourceHash !== source.hash)
    return { source, built, stale, buildCommand: 'node tools/build-indicator-chunk.mjs（在 apps/dsh_chart_board 下）' }
  }

  /* ---------------------------------------------------------- HTTP 层 */

  const pageAllowed = (req) => ctx.connection.requestRejection(req) === undefined
  const apiAllowed = (req) => {
    const header = req.headers['x-chart-board-token']
    if (typeof header === 'string' && token !== '' && safeEqual(header, token)) return true
    return pageAllowed(req)
  }
  const send = (res, status, type, body, extra = {}) => {
    const buf = Buffer.isBuffer(body) ? body : Buffer.from(String(body), 'utf8')
    res.statusCode = status
    res.setHeader('content-type', type)
    res.setHeader('cache-control', 'no-store')
    res.setHeader('content-length', buf.length)
    for (const [k, v] of Object.entries(extra)) res.setHeader(k, v)
    res.end(buf)
  }
  const sendJson = (res, status, value) => send(res, status, 'application/json; charset=utf-8', JSON.stringify(value))
  const fail = (res, status, code, message, detail) => sendJson(res, status, {
    schema: 1,
    ok: false,
    error: { code, message, ...(detail === undefined ? {} : { detail }) },
  })

  /** 读 POST body（有界；解析失败返回 null，不猜）。 */
  const readJsonBody = (req) => new Promise((resolve) => {
    let size = 0
    const chunks = []
    req.on('data', (chunk) => {
      size += chunk.length
      if (size > MAX_BODY_BYTES) {
        resolve(null)
        req.destroy()
        return
      }
      chunks.push(chunk)
    })
    req.on('end', () => {
      const text = Buffer.concat(chunks).toString('utf8').trim()
      if (text === '') {
        resolve({})
        return
      }
      try {
        resolve(JSON.parse(text))
      } catch {
        resolve(null)
      }
    })
    req.on('error', () => resolve(null))
  })

  const renderPage = () => {
    const rows = MARKETS.map((m) => `<tr><td>${m.id}</td><td>${m.label}</td><td>${m.enabled ? '可用' : '未接通'}</td><td>${m.enabled ? (m.timezone + ' / ' + m.source) : (m.reason ?? '')}</td></tr>`).join('\n')
    return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>A-data K 线看板 API</title>
<style>body{font:14px/1.6 system-ui,"Segoe UI",sans-serif;margin:28px;max-width:1100px;color:#1f2328}
h1{font-size:20px;margin:0 0 6px}h2{font-size:15px;margin:22px 0 8px}
table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid #e5e7eb;padding:6px 8px;text-align:left;vertical-align:top}
code{background:#f3f4f6;padding:1px 5px;border-radius:4px;font-family:ui-monospace,Consolas,monospace}
.note{color:#6b7280;font-size:12.5px}</style></head><body>
<h1>A-data K 线看板 · Host API</h1>
<p class="note">这是**降级页**（无 GUI / CLI 审计用）。完整看板在 DSH 会话顶部「仪表台」→「K 线看板」分区里（KLineChart 10.1.0 渲染）。</p>
<h2>市场</h2><table><thead><tr><th>id</th><th>名称</th><th>状态</th><th>时区 / 来源</th></tr></thead><tbody>
${rows}
</tbody></table>
<h2>接口</h2>
<table><tbody>
<tr><td><code>GET /chart-board/api/health</code></td><td>自检：md_tools 是否在、清单载入情况、缓存统计、令牌文件路径</td></tr>
<tr><td><code>GET /chart-board/api/markets</code></td><td>市场 × 周期矩阵（含未接通市场的原因）</td></tr>
<tr><td><code>GET /chart-board/api/symbols?market=crypto&amp;q=BTC&amp;limit=50</code></td><td>标的清单（包内 <code>data/symbols.json</code>，按最近 3 日成交额降序）</td></tr>
<tr><td><code>GET /chart-board/api/kline?market=crypto&amp;symbol=BTCUSDT&amp;freq=1h&amp;limit=500</code></td><td>K 线（可加 <code>&amp;end=YYYY-MM-DD HH:MM:SS</code> 向前翻页；时间一律 UTC）</td></tr>
<tr><td><code>GET /chart-board/api/indicators</code></td><td>指标库状态：源码指纹 vs 已构建 chunk 指纹（stale=true 表示要重建）</td></tr>
<tr><td><code>GET /chart-board/api/runs?market=crypto&amp;limit=100</code></td><td>回测 run 清单（只读 <code>报告/回测/</code>，按 created_at 倒序）</td></tr>
<tr><td><code>GET /chart-board/api/trades?strategy=S&amp;run=R</code></td><td>某次回测的成交腿（开/平仓点，UTC naive）</td></tr>
<tr><td><code>POST /chart-board/api/cache/clear</code></td><td>清内存缓存（排障用）</td></tr>
</tbody></table>
<h2>取数通道</h2>
<p class="note">唯一通道 = <code>md_tools crypto query --symbol S --freq F --start T --limit N --out X.csv --json</code>（只读取数，不写任何库）。
已知：<code>--end</code> 日粒度含当日 ⇒ 本插件不传 <code>--end</code>；<code>--limit</code> 是窗口内最早的 N 根 ⇒ 本插件自己算窗口后取尾部。</p>
</body></html>`
  }

  const routeHandler = async (req, res) => {
    const url = new URL(req.url ?? '/', 'http://127.0.0.1')
    const p = url.pathname
    try {
      if (p === '/chart-board' || p === '/chart-board/') {
        if (!pageAllowed(req)) {
          const status = ctx.connection.requestRejection(req) || 401
          return send(res, status, 'text/plain; charset=utf-8', 'dsh web authentication required; 请在已登录的 DSH 页面里打开本页\n')
        }
        return send(res, 200, 'text/html; charset=utf-8', renderPage())
      }

      if (!p.startsWith('/chart-board/api/')) return send(res, 404, 'text/plain; charset=utf-8', 'not found\n')
      if (!apiAllowed(req)) return fail(res, 401, 'unauthorized', '需要 DSH 同源会话或 x-chart-board-token 头')

      const action = p.slice('/chart-board/api/'.length)
      const q = url.searchParams

      if (action === 'health') {
        const mdToolsExists = existsSync(mdToolsBin)
        let mdToolsSize = null
        let mdToolsMtime = null
        if (mdToolsExists) {
          try {
            const st = statSync(mdToolsBin)
            mdToolsSize = st.size
            mdToolsMtime = isoLocal(st.mtimeMs)
          } catch {
            /* 忽略 */
          }
        }
        return sendJson(res, 200, {
          schema: 1,
          ok: true,
          data: {
            plugin: '@local/dsh-chart-board',
            version: '1.0.0',
            generatedAt: isoLocal(nowMs()),
            tz: Intl.DateTimeFormat().resolvedOptions().timeZone,
            nowUtc: fmtUtcNaive(nowMs()),
            mdTools: { path: mdToolsBin, exists: mdToolsExists, size: mdToolsSize, mtime: mdToolsMtime },
            repoRoot,
            stateDir,
            tokenFile,
            bars: { default: defaultBars, max: maxBars },
            cache: { ttlMs: cacheTtlMs, max: cacheMax, size: cache.size, pending: pending.size, ...cacheStats },
            catalog: {
              path: symbolsFile,
              ok: catalog.error === null,
              error: catalog.error,
              count: catalog.count,
              lastDay: catalog.lastDay,
              generatedAt: catalog.generatedAt,
              source: catalog.source,
            },
            markets: MARKETS.map((m) => ({ id: m.id, label: m.label, enabled: m.enabled, reason: m.reason ?? null, freqs: m.freqs ?? null, timezone: m.timezone ?? null })),
          },
        })
      }

      if (action === 'markets') {
        return sendJson(res, 200, {
          schema: 1,
          ok: true,
          data: {
            markets: MARKETS,
            freqs: FREQS,
            bars: { default: defaultBars, max: maxBars },
            klinecharts: { name: 'klinecharts', version: '10.1.0', license: 'Apache-2.0' },
          },
        })
      }

      if (action === 'symbols') {
        const market = String(q.get('market') ?? 'crypto')
        if (market !== 'crypto') {
          const m = MARKET_BY_ID.get(market)
          return fail(res, 400, 'unsupported_market', m === undefined ? `未知市场 "${market}"` : `${market} 未接通：${m.reason ?? '未实现'}`)
        }
        const needle = String(q.get('q') ?? '').trim().toUpperCase()
        const limit = clamp(Number(q.get('limit') ?? 400), 1, 2000)
        const list = catalog.symbols
          .filter((row) => needle === '' || row.symbol.includes(needle))
          .slice(0, limit)
          .map((row) => row.symbol)
        return sendJson(res, 200, {
          schema: 1,
          ok: true,
          data: {
            market: 'crypto',
            total: catalog.count,
            matched: list.length,
            query: needle,
            source: 'data/symbols.json（crypto lake 1d，按近 3 日 quote_volume 降序）',
            lastDay: catalog.lastDay,
            generatedAt: catalog.generatedAt,
            symbols: list,
            note: '清单是快照；不在清单里的符号可直接手输（形如 XXXUSDT），取数通道不依赖清单。',
          },
        })
      }

      if (action === 'indicators') {
        return sendJson(res, 200, {
          schema: 1,
          ok: true,
          data: indicatorStatus(),
        })
      }

      if (action === 'runs') {
        const market = String(q.get('market') ?? 'crypto').trim()
        if (!/^[a-z]+$/.test(market) && market !== 'all') {
          return fail(res, 400, 'bad_market', `market 非法："${market}"（crypto / ashare / fut / all）`)
        }
        const limit = clamp(Number(q.get('limit') ?? 100), 1, MAX_RUNS)
        const listed = listRuns(market, limit)
        if (!listed.ok) return fail(res, 500, listed.code, listed.message)
        return sendJson(res, 200, {
          schema: 1,
          ok: true,
          data: {
            market,
            total: listed.total,
            root: listed.root,
            runs: listed.runs,
            note: '按 run.json 的 created_at 倒序；只有存在 run.json 的目录才会列出。',
          },
        })
      }

      if (action === 'trades') {
        const strategy = String(q.get('strategy') ?? '').trim()
        const runId = String(q.get('run') ?? '').trim()
        if (strategy === '' || runId === '') return fail(res, 400, 'bad_args', 'trades 需要 strategy 与 run 两个参数')
        const loaded = loadTrades(strategy, runId)
        if (!loaded.ok) {
          const status = loaded.code === 'trades_missing' ? 404 : 400
          return fail(res, status, loaded.code, loaded.message)
        }
        return sendJson(res, 200, { schema: 1, ok: true, data: loaded.data })
      }

      if (action === 'kline') {
        const market = String(q.get('market') ?? 'crypto')
        const symbolRaw = String(q.get('symbol') ?? '').trim().toUpperCase()
        const freqRaw = String(q.get('freq') ?? '1h').trim()
        const limitRaw = q.get('limit')
        const endRaw = q.get('end')

        if (market !== 'crypto') {
          const m = MARKET_BY_ID.get(market)
          return fail(res, 400, 'unsupported_market', m === undefined ? `未知市场 "${market}"` : `${market} 未接通：${m.reason ?? '未实现'}`)
        }
        if (!SYMBOL_RE.test(symbolRaw)) return fail(res, 400, 'bad_symbol', `标的非法："${symbolRaw}"（要形如 BTCUSDT，2~24 位大写字母数字）`)
        if (!FREQ_BY_ID.has(freqRaw)) return fail(res, 400, 'bad_freq', `周期非法："${freqRaw}"（可用：${FREQS.map((f) => f.id).join(',')}）`)
        if (limitRaw !== null && (!/^\d+$/.test(limitRaw) || Number(limitRaw) < 1)) return fail(res, 400, 'bad_limit', `limit 非法："${limitRaw}"`)
        let endMs = null
        if (endRaw !== null && String(endRaw).trim() !== '') {
          endMs = parseUtcNaive(endRaw)
          if (endMs === null) return fail(res, 400, 'bad_end', `end 非法："${endRaw}"（要 UTC naive，形如 2026-11-11 12:00:00）`)
        }
        const limit = clamp(limitRaw === null ? defaultBars : Number(limitRaw), 1, maxBars)
        if (!existsSync(mdToolsBin)) {
          return fail(res, 500, 'md_tools_missing', `找不到 md_tools：${mdToolsBin}（先 cargo build --release 或改插件 config.mdTools）`)
        }

        const key = [market, symbolRaw, freqRaw, limit, endMs ?? 'now'].join('|')
        const hit = cacheGet(key)
        if (hit !== null) {
          cacheStats.hits += 1
          const payload = JSON.parse(JSON.stringify(hit.payload))
          payload.data.meta.cached = true
          payload.data.meta.cachedAgeMs = nowMs() - hit.createdAtMs
          payload.data.meta.shared = false
          payload.data.meta.totalMs = nowMs() - hit.createdAtMs
          return sendJson(res, 200, payload)
        }
        cacheStats.misses += 1

        let task = pending.get(key)
        const shared = task !== undefined
        if (task === undefined) {
          task = fetchKline({ symbol: symbolRaw, freq: freqRaw, limit, end: endMs })
          pending.set(key, task)
          void task.finally(() => { if (pending.get(key) === task) pending.delete(key) })
        } else {
          cacheStats.shared += 1
        }
        const started = nowMs()
        const result = await task
        if (!result.ok) {
          const status = result.code === 'cli_timeout' ? 504 : 502
          return sendJson(res, status, { schema: 1, ok: false, error: { code: result.code, message: result.message, detail: result.detail ?? null } })
        }
        cacheSet(key, result)
        const payload = JSON.parse(JSON.stringify(result))
        payload.data.meta.cached = false
        payload.data.meta.cachedAgeMs = 0
        payload.data.meta.shared = shared
        payload.data.meta.totalMs = nowMs() - started
        return sendJson(res, 200, payload)
      }

      if (action === 'cache/clear') {
        if (req.method !== 'POST') return fail(res, 405, 'method_not_allowed', 'cache/clear 只接受 POST')
        const body = await readJsonBody(req)
        if (body === null) return fail(res, 400, 'bad_body', 'body 不是合法 JSON')
        const before = cache.size
        cache.clear()
        log('info', `缓存已清空（${before} 项）`)
        return sendJson(res, 200, { schema: 1, ok: true, data: { cleared: before, cache: { size: cache.size, ...cacheStats } } })
      }

      return fail(res, 404, 'not_found', `未知 action "${action}"（可用：health / markets / symbols / kline / indicators / runs / trades / cache/clear）`)
    } catch (error) {
      log('error', 'routeHandler 异常: ' + String(error?.stack ?? error))
      try {
        return fail(res, 500, 'internal_error', String(error?.message ?? error))
      } catch {
        return undefined
      }
    }
  }

  /* ------------------------------------------------------------ 生命周期 */

  ctx.effect(() => ctx.webServer.register({
    kind: 'prefix',
    path: '/chart-board',
    handler: routeHandler,
  }), 'dsh-chart-board: /chart-board route')

  ctx.effect(() => () => {
    log('info', 'K 线看板 Host 半卸载')
  }, 'dsh-chart-board: dispose')

  log('info', `K 线看板 Host 半启动：mdTools=${mdToolsBin} state=${stateDir} catalog=${catalog.count} 个`)

  return {
    stop() {
      pending.clear()
      cache.clear()
    },
    token,
    paths: { stateDir, tokenFile, logFile, symbolsFile, packageDir },
    get catalog() { return catalog },
    get cacheSize() { return cache.size },
    routeHandler,
  }
}
