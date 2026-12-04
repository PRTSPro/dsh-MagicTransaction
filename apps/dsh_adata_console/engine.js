/**
 * dsh-adata-console — 仪表台（Host 半，进程内）。
 *
 * 为什么单独一个文件：Cordis 的 ESM 插件模块被 Node 缓存（loader 用裸 `import(name)`，
 * 不做 cache-busting），所以 `index.js` 每次激活都用 `./engine.js?v=<ts>` 重新 import 本文件
 * —— 改完代码只需「停用→启用」插件，不用重启 DSH 进程（本进程同时承载 GUI 会话）。
 *
 * 本文件只做三件事（**只读**，绝不写 `报告\回测` 下任何文件）：
 *   1) 扫 `报告\回测\<策略名>\<YYYYMMDD_HHMMSS>_<起>-<止>_<模式>\` 的 run.json + metrics.json，
 *      建一份索引缓存落 `$DSH_HOME/storages/adata-console/index.json`（首屏只读缓存）；
 *   2) 在既有 Web 载体上注册 `/adata-console` 路由，给 GUI 的「仪表台」tab 与 CLI 供数；
 *   3) 版本链的事实依据 = run.json 的 `strategy_sha256`；再叠加一份**实时**策略文件 sha256，
 *      与历史节点都不同 ⇒ 前端显示灰色「未回测的新版本」节点。
 *
 * 口径对齐（必须与 `python -m strategy runs list <策略> --json` 逐值一致）：
 *   - 策略目录/run 目录名以 `_` 开头 ⇒ 跳过（与 apps\strategy\reports.py::list_runs 同规则）；
 *   - run 目录名必须匹配 `^\d{8}_\d{6}_(\d{8})-(\d{8})_(full|rolling|signal)$`
 *     （旧式 `<时刻>_<模式>` 兼容）；
 *   - 指标取自 metrics.json：perf.{total_return,annualized,max_drawdown,sharpe} / stats.trades /
 *     manage.converged / inputs_dirty —— 与 CLI 同源同字段，不做二次换算。
 *
 * fail-closed：metrics.json 缺失/读不到/解析失败 ⇒ `metricsState ∈ {missing,unreadable,invalid}`，
 * 所有数值字段返回 `null`（**绝不填 0 或旧值冒充绿**），前端显示「未验证」。
 */
import {
  closeSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  openSync,
  readFileSync,
  readSync,
  readdirSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs'
import { spawn } from 'node:child_process'
import { createHash, randomBytes, timingSafeEqual } from 'node:crypto'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

/* ------------------------------------------------------------------ 进程树 */

/**
 * 整树 kill（跨平台）。
 *
 * - Windows：`taskkill /T /F`（沿用原行为，逐字节语义不变）。
 * - POSIX：子进程一律以 `detached: true` 启动 ⇒ 它就是进程组组长，`kill(-pid)` 一次带走整棵树
 *   （python 子进程树必须整棵杀，否则留孤儿）。组不在（ESRCH）时退回单 pid，不抛异常。
 *
 * 返回 `{ ok, rc, stdout, stderr }`，与原来 taskkill 的返回形状一致（路由层直接透传）。
 */
export function killTreePid(pid) {
  if (!Number.isInteger(pid) || pid <= 0) {
    return Promise.resolve({ ok: false, rc: -1, stdout: '', stderr: 'bad_pid' })
  }
  if (process.platform === 'win32') {
    return new Promise((resolve) => {
      let out = ''
      let err = ''
      let child
      try {
        child = spawn('taskkill', ['/pid', String(pid), '/T', '/F'], { windowsHide: true })
      } catch (error) {
        resolve({ ok: false, rc: -1, stdout: out, stderr: String(error) })
        return
      }
      child.stdout?.on('data', (chunk) => { out += chunk.toString('utf8') })
      child.stderr?.on('data', (chunk) => { err += chunk.toString('utf8') })
      child.on('error', (error) => resolve({ ok: false, rc: -1, stdout: out, stderr: String(error) }))
      child.on('close', (code) => resolve({ ok: true, rc: code ?? -1, stdout: out, stderr: err }))
    })
  }
  try {
    process.kill(-pid, 'SIGKILL')
    return Promise.resolve({ ok: true, rc: 0, stdout: `process-group SIGKILL pid=${pid}`, stderr: '' })
  } catch (error) {
    if (error?.code === 'ESRCH') {
      return Promise.resolve({ ok: true, rc: 0, stdout: `SIGKILL pid=${pid}（组已不存在）`, stderr: '' })
    }
    try {
      process.kill(pid, 'SIGKILL')
    } catch {
      /* 已退出 */
    }
    return Promise.resolve({ ok: true, rc: 0, stdout: `single SIGKILL pid=${pid}`, stderr: String(error) })
  }
}

/* ------------------------------------------------------------------ 常量 */

/** 索引缓存 schema；字段语义变了就 +1（旧缓存会被丢弃重建）。 */
const INDEX_SCHEMA = 2
/** 与 apps\strategy\reports.py 完全一致的 run 目录名规则。 */
const RUN_RE = /^(\d{8}_\d{6})_(\d{8})-(\d{8})_(full|rolling|signal)$/
const LEGACY_RE = /^(\d{8}_\d{6})_(full|rolling|signal)$/
/** 曲线最多回传的点数（超出即等距采样；采样时前端会显示「已采样」）。 */
const MAX_CURVE_POINTS = 1200
/** 单次 POST body 上限。 */
const MAX_BODY_BYTES = 16 * 1024
/** report.md 内联回传上限（超出截断并标注）。 */
const MAX_REPORT_BYTES = 512 * 1024
/** 索引默认刷新间隔（毫秒）；过期则后台增量重建。 */
const DEFAULT_REFRESH_MS = 15 * 60 * 1000
/** 建索引时每处理多少 run 让出一次事件循环（保证 /api/status 能回话）。 */
const YIELD_EVERY = 40
/** 索引文件里保留的「策略文件」候选路径上限（防止越滚越大）。 */
const MAX_FILE_CANDIDATES = 4000
/** 子进程输出保留上限（字节）；超出截断并标注。 */
const MAX_CHILD_OUTPUT = 4 * 1024 * 1024
/** 数据健康（md_tools status）缓存 TTL：实测单次 ~20 秒，绝不随刷新重跑。 */
const HEALTH_TTL_MS = 5 * 60 * 1000
/** 门禁域清单缓存 TTL（--dry-run --full --json，实测 <1 秒）。 */
const GATE_DOMAINS_TTL_MS = 60 * 60 * 1000
/** 实盘台账缓存 TTL。 */
const LIVE_TTL_MS = 60 * 1000
/** 实盘操作单（单次 report）缓存 TTL。 */
const LIVE_REPORT_TTL_MS = 5 * 60 * 1000
/** 门禁单次运行硬超时（毫秒）——超时整树 kill，不无限等。 */
const GATE_RUN_TIMEOUT_MS = 20 * 60 * 1000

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

/** HTML 转义（降级页只渲染自己的文本，仍然一律转义）。 */
function esc(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;').replaceAll("'", '&#39;')
}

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

/** 原子写（同目录 tmp + rename）。 */
function writeJsonAtomic(file, value) {
  const tmp = file + '.' + process.pid + '.tmp'
  writeFileSync(tmp, JSON.stringify(value) + '\n', 'utf8')
  renameSync(tmp, file)
}

/** 流式算文件 sha256（策略文件很小，直接整读亦可，但保持与大仓口径一致）。 */
function sha256File(file) {
  const h = createHash('sha256')
  h.update(readFileSync(file))
  return h.digest('hex')
}

/** `YYYYMMDD_HHMMSS` → epoch ms（本地时区）。 */
function parseWhen(when) {
  if (typeof when !== 'string' || when.length < 15) return 0
  const y = Number(when.slice(0, 4))
  const mo = Number(when.slice(4, 6))
  const d = Number(when.slice(6, 8))
  const hh = Number(when.slice(9, 11))
  const mi = Number(when.slice(11, 13))
  const ss = Number(when.slice(13, 15))
  return new Date(y, mo - 1, d, hh, mi, ss).getTime()
}

function parseRunDirName(name) {
  const m = RUN_RE.exec(name)
  if (m) return { when: m[1], start: m[2], end: m[3], mode: m[4] }
  const l = LEGACY_RE.exec(name)
  if (l) return { when: l[1], start: null, end: null, mode: l[2] }
  return null
}

/** 数值化（null/undefined/非数 → null，绝不把缺失当 0）。 */
function numOrNull(value) {
  const n = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(n) ? n : null
}

/**
 * run 目录签名（目录 mtime + run.json mtime + metrics.json mtime），用于增量复用。
 * ⚠️ 必须包含 **run.json**：改写 run.json 不会改目录 mtime，只签 metrics.json 会让
 * `strategy_sha256` / `strategy_file` 的改动在缓存里"看不见"（2026-11-05 夹具实测踩到）。
 */
function runSignature(dir) {
  const mtimeOf = (name) => {
    try {
      return Math.round(statSync(path.join(dir, name)).mtimeMs)
    } catch {
      return 0
    }
  }
  let dirMtime = 0
  try {
    dirMtime = Math.round(statSync(dir).mtimeMs)
  } catch {
    dirMtime = 0
  }
  return `${dirMtime}:${mtimeOf('run.json')}:${mtimeOf('metrics.json')}`
}

/* ------------------------------------------------------- 曲线 CSV 解析 */

/**
 * 解析 equity_curve.csv（列 `date,equity`）。
 * @param text - 文件原文（UTF-8）
 * @returns `{rows, points, first, last, error}`
 */
function parseEquityCsv(text) {
  const points = []
  let header = null
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim()
    if (line === '' || line.startsWith('#')) continue
    const cells = line.split(',')
    if (header === null) {
      header = cells.map((s) => s.trim().toLowerCase())
      continue
    }
    const date = (cells[0] ?? '').trim()
    const value = numOrNull(cells[1])
    if (date === '' || value === null) continue
    points.push([date, value])
  }
  return {
    rows: points.length,
    points,
    first: points.length > 0 ? points[0] : null,
    last: points.length > 0 ? points[points.length - 1] : null,
    header,
  }
}

/**
 * 解析 benchmark_curve.csv。
 * ⚠️ 实测有两种表头：`date,equal_weight,index_000300.SH`（2749 个 run）与 `date,return`
 * （2347 个 run，加密域），且 `#` 注释行数不定、**一行一根 bar（同一日期多行）**。
 * 因此按「表头通用解析 + 按日期取末值」处理，不假设列名。
 * @param text - 文件原文（UTF-8）
 * @returns `{rows, series:[{name, points:[[date,value]], lastByDate:Map}], notes}`
 */
function parseBenchmarkCsv(text) {
  const notes = []
  let header = null
  const raw = []
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim()
    if (line === '') continue
    if (line.startsWith('#')) {
      if (notes.length < 8) notes.push(line.replace(/^#\s?/, ''))
      continue
    }
    const cells = line.split(',')
    if (header === null) {
      header = cells.map((s) => s.trim())
      continue
    }
    raw.push(cells)
  }
  if (header === null) return { rows: 0, series: [], notes }
  const names = header.slice(1).map((name, i) => name === '' ? `bench${i + 1}` : name)
  const series = names.map((name, i) => {
    const lastByDate = new Map()
    const points = []
    for (const cells of raw) {
      const date = (cells[0] ?? '').trim()
      const value = numOrNull(cells[i + 1])
      if (date === '' || value === null) continue
      if (lastByDate.has(date)) {
        // 同一日期多行（逐 bar）：末值覆盖，points 里只留一条
        lastByDate.set(date, value)
        points[points.length - 1][1] = value
      } else {
        lastByDate.set(date, value)
        points.push([date, value])
      }
    }
    return { name, points, lastByDate }
  })
  return { rows: raw.length, series, notes }
}

/**
 * 等距采样（保首尾）；点数 ≤ max 时原样返回并标 `sampled:false`。
 * @param points - 点列
 * @param max - 上限
 * @returns `{points, sampled}`
 */
function samplePoints(points, max) {
  if (points.length <= max) return { points, sampled: false }
  const out = []
  const step = (points.length - 1) / (max - 1)
  for (let i = 0; i < max; i += 1) out.push(points[Math.round(i * step)])
  return { points: out, sampled: true }
}

/** 由净值序列算回撤序列（相对历史峰值），返回 `[date, dd]`。 */
function drawdownSeries(points) {
  let peak = -Infinity
  const out = []
  for (const [date, value] of points) {
    if (value > peak) peak = value
    out.push([date, peak > 0 ? value / peak - 1 : 0])
  }
  return out
}

/**
 * 把基准序列按权益曲线的日期对齐（取「该日期当日或之前最近的」基准值）。
 * 两边都是升序日期 ⇒ 双指针，O(n+m)。
 */
function alignBenchmark(equityPoints, benchPoints) {
  const out = []
  let j = 0
  let last = null
  for (const [date] of equityPoints) {
    while (j < benchPoints.length && benchPoints[j][0] <= date) {
      last = benchPoints[j][1]
      j += 1
    }
    out.push([date, last])
  }
  return out
}

/* ------------------------------------------------------------ 索引构建 */

/**
 * 扫一个根目录下的策略 → run → 记录（增量复用上一份索引里签名未变的条目）。
 * @param root - 产物根（`报告\回测`）
 * @param prev - 上一份索引（可空）
 * @param progress - 进度对象（就地更新，供 /api/status 读）
 * @param reuse - 复用的记录表 `strategy/run → record`
 */
async function scanRuns(root, progress, reuse) {
  const strategies = []
  const skipped = { strategyDirs: 0, runDirs: 0, nonStandardDirs: 0 }
  let runTotal = 0
  let dirs = []
  try {
    dirs = readdirSync(root, { withFileTypes: true })
      .filter((d) => d.isDirectory())
      .map((d) => d.name)
      .sort()
  } catch (error) {
    progress.error = '读取产物根失败: ' + String(error)
    return { strategies, runTotal, skipped }
  }

  const tasks = []
  for (const name of dirs) {
    if (name.startsWith('_')) {
      skipped.strategyDirs += 1
      continue
    }
    const dir = path.join(root, name)
    let runDirs = []
    try {
      runDirs = readdirSync(dir, { withFileTypes: true })
        .filter((d) => d.isDirectory())
        .map((d) => d.name)
        .sort()
    } catch {
      continue
    }
    const runs = []
    for (const runName of runDirs) {
      if (runName.startsWith('_')) {
        skipped.runDirs += 1
        continue
      }
      const meta = parseRunDirName(runName)
      if (meta === null) {
        skipped.nonStandardDirs += 1
        continue
      }
      runs.push({ runName, meta, dir: path.join(dir, runName) })
    }
    if (runs.length === 0) continue
    runTotal += runs.length
    strategies.push({ name, dir, runs })
    tasks.push(...runs.map((run) => ({ strategy: name, ...run })))
  }

  progress.total = tasks.length
  const out = new Map()
  for (let i = 0; i < tasks.length; i += 1) {
    const task = tasks[i]
    const key = task.strategy + '/' + task.runName
    const sig = runSignature(task.dir)
    const cached = reuse.get(key)
    if (cached !== undefined && cached.sig === sig) {
      out.set(key, cached)
      progress.done = i + 1
      progress.reused = (progress.reused ?? 0) + 1
    } else {
      out.set(key, readRunRecord(task.strategy, task.runName, task.meta, task.dir, sig))
      progress.done = i + 1
    }
    /* 每 YIELD_EVERY 个 run 让出一次事件循环：首建索引期间 /api/status 仍能回话，
     * 前端才显示得出「建索引中 N/M」而不是白屏（C5 判据）。 */
    if ((i + 1) % YIELD_EVERY === 0) {
      // eslint-disable-next-line no-await-in-loop
      await new Promise((resolve) => setImmediate(resolve))
    }
  }
  return { strategies, runTotal, skipped, records: out }
}

/**
 * 读单个 run 的记录（run.json + metrics.json）。
 * @param strategy - 策略名
 * @param runName - run 目录名
 * @param meta - 由目录名反解出的 when/start/end/mode
 * @param dir - run 目录绝对路径
 * @param sig - 目录签名
 */
function readRunRecord(strategy, runName, meta, dir, sig) {
  const rec = {
    strategy,
    run: runName,
    when: meta.when,
    start: meta.start,
    end: meta.end,
    mode: meta.mode,
    dir,
    sig,
    strategy_sha256: null,
    strategy_file: null,
    created_at: null,
    runJsonState: 'ok',
    metricsState: 'ok',
    metricsError: null,
    total_return: null,
    annualized: null,
    max_drawdown: null,
    sharpe: null,
    trades: null,
    win_rate: null,
    converged: null,
    inputs_dirty: null,
    obs: null,
  }
  const runJsonPath = path.join(dir, 'run.json')
  if (!existsSync(runJsonPath)) {
    rec.runJsonState = 'missing'
    rec.metricsState = 'missing'
    rec.metricsError = 'run.json 与 metrics.json 都不存在（目录不是完整产物）'
    return rec
  }
  try {
    const rj = readJsonUtf8(runJsonPath)
    if (rj && typeof rj === 'object') {
      rec.strategy_sha256 = typeof rj.strategy_sha256 === 'string' ? rj.strategy_sha256 : null
      rec.strategy_file = typeof rj.strategy_file === 'string' ? rj.strategy_file : null
      rec.created_at = typeof rj.created_at === 'string' ? rj.created_at : null
    }
  } catch (error) {
    rec.runJsonState = 'invalid'
    rec.metricsError = 'run.json 解析失败: ' + String(error && error.message ? error.message : error)
  }
  const metricsPath = path.join(dir, 'metrics.json')
  if (!existsSync(metricsPath)) {
    rec.metricsState = 'missing'
    rec.metricsError = 'metrics.json 不存在'
    return rec
  }
  try {
    const m = readJsonUtf8(metricsPath)
    if (m === undefined || typeof m !== 'object') {
      rec.metricsState = 'invalid'
      rec.metricsError = 'metrics.json 为空或不是对象'
      return rec
    }
    const perf = m.perf && typeof m.perf === 'object' ? m.perf : {}
    const stats = m.stats && typeof m.stats === 'object' ? m.stats : {}
    const manage = m.manage && typeof m.manage === 'object' ? m.manage : null
    rec.total_return = numOrNull(perf.total_return)
    rec.annualized = numOrNull(perf.annualized)
    rec.max_drawdown = numOrNull(perf.max_drawdown)
    rec.sharpe = numOrNull(perf.sharpe)
    rec.obs = numOrNull(perf.obs)
    rec.trades = numOrNull(stats.trades)
    rec.win_rate = numOrNull(stats.win_rate)
    rec.converged = manage === null ? null : (manage.converged === true)
    rec.inputs_dirty = m.inputs_dirty === undefined ? null : m.inputs_dirty
    if (rec.total_return === null && rec.sharpe === null && rec.max_drawdown === null) {
      rec.metricsState = 'invalid'
      rec.metricsError = 'metrics.json 里没有 perf 块（或 perf 全空）'
    }
  } catch (error) {
    rec.metricsState = 'unreadable'
    rec.metricsError = 'metrics.json 读取/解析失败: ' + String(error && error.message ? error.message : error)
  }
  return rec
}

/**
 * 建策略文件名 → 路径 的候选表（供「当前工作区策略文件」定位用）。
 * 只扫两个根、限深、跳过 junction（工作区里有指向 G 盘归档的 junction，跟进去会拖垮索引）。
 * @param roots - `[{root, maxDepth}]`
 */
function scanStrategyFiles(roots) {
  const map = new Map()
  for (const { root, maxDepth } of roots) {
    if (!existsSync(root)) continue
    const walk = (dir, depth) => {
      let entries = []
      try {
        entries = readdirSync(dir, { withFileTypes: true })
      } catch {
        return
      }
      for (const entry of entries) {
        const full = path.join(dir, entry.name)
        if (entry.isDirectory()) {
          if (depth >= maxDepth) continue
          if (entry.name === 'node_modules' || entry.name === '.git' || entry.name.startsWith('_tmp')) continue
          try {
            if (statSync(full, { throwIfNoEntry: false }) === undefined) continue
          } catch {
            continue
          }
          walk(full, depth + 1)
          continue
        }
        if (!entry.isFile() || !entry.name.endsWith('.py')) continue
        if (map.size >= MAX_FILE_CANDIDATES) return
        const list = map.get(entry.name) ?? []
        list.push(full)
        map.set(entry.name, list)
      }
    }
    walk(root, 0)
  }
  return map
}

/* --------------------------------------------------------------- 引擎 */

/**
 * 起引擎。所有资源都用 ctx.effect 注册，插件停用即撤掉（路由 / 定时器）。
 * @param ctx - Cordis 上下文（已 inject webServer / connection）
 * @param config - 行配置（reportRoot / canvasRoot / refreshMinutes）
 * @returns 句柄 `{ stop, index, buildIndex }`（也给自测脚本用）
 */
export async function start(ctx, config = {}) {
  const dshHome = process.env.DSH_HOME || path.join(os.homedir(), '.dsh')
  /* 独立服务（standalone.mjs）用 ADATA_CONSOLE_STATE_DIR 把索引缓存放进容器卷；
     不设该变量时（DSH 插件）路径与原来逐字节一致。 */
  const stateDir = process.env.ADATA_CONSOLE_STATE_DIR
    ? path.resolve(String(process.env.ADATA_CONSOLE_STATE_DIR))
    : path.join(dshHome, 'storages', 'adata-console')
  mkdirSync(stateDir, { recursive: true })
  const indexFile = path.join(stateDir, 'index.json')
  const tokenFile = path.join(stateDir, 'control.token')
  const logFile = path.join(stateDir, 'console.log')

  const packageDir = path.dirname(fileURLToPath(import.meta.url))
  /* 数据根默认值全部可被 env 覆盖（独立服务/容器用；DSH 插件不设 env ⇒ 行为不变）。 */
  const REPORT_DEFAULT = 'E:\\A-data\\报告\\回测'
  const CANVAS_DEFAULT = 'E:\\A-data\\报告\\仪表台\\自定义'
  const REPO_DEFAULT = String(process.env.ADATA_CONSOLE_REPO_ROOT || 'E:\\A-data')
  const reportRoot = path.resolve(String(config.reportRoot || process.env.ADATA_CONSOLE_REPORT_ROOT || REPORT_DEFAULT))
  const canvasRoot = path.resolve(String(config.canvasRoot || process.env.ADATA_CONSOLE_CANVAS_ROOT || CANVAS_DEFAULT))
  const refreshMs = Math.max(60_000, Number(config.refreshMinutes ?? 15) * 60_000 || DEFAULT_REFRESH_MS)
  const fileRoots = Array.isArray(config.fileRoots) && config.fileRoots.length > 0
    ? config.fileRoots.map((row) => ({ root: path.resolve(String(row.root)), maxDepth: Number(row.maxDepth ?? 3) }))
    : [
      { root: path.resolve(REPO_DEFAULT, '工作区'), maxDepth: 3 },
      { root: path.resolve(REPO_DEFAULT, 'apps', 'strategy'), maxDepth: 6 },
    ]

  const log = (level, message) => {
    const line = isoLocal(nowMs()) + ' [' + level + '] ' + message
    try {
      writeFileSync(logFile, line + '\n', { flag: 'a', encoding: 'utf8' })
    } catch {
      /* 落盘失败不阻断服务 */
    }
    const logger = ctx.logger
    if (level === 'error') logger?.warn?.('adata-console: ' + message)
    else logger?.info?.('adata-console: ' + message)
  }

  /* ---- clientModules：index.js 已声明进 inject（未声明时任何属性访问都会抛
   * 「cannot get property "clientModules" without inject」，Cordis 反射代理实测踩到）。
   * 只用于 /api/uigraph 自证「Client 半进了浏览器模块图」。 ---- */

  /* ---- 控制令牌（CLI/Agent 的第二把钥匙；浏览器侧仍走 cookie + fence）---- */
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

  /* ---------------------------------------------------------- 索引状态 */

  /** 内存索引（首屏只读它；后台重建后整体替换）。 */
  let index = null
  /** 建索引进度（/api/status 直接回它 —— C5「建索引中」不白屏靠这个）。 */
  const progress = { building: false, phase: 'idle', done: 0, total: 0, startedAt: null, finishedAt: null, reused: 0, error: null }

  const loadIndexFromDisk = () => {
    try {
      const loaded = readJsonUtf8(indexFile)
      if (loaded && loaded.schema === INDEX_SCHEMA && Array.isArray(loaded.strategies)) {
        index = loaded
        log('info', `索引缓存已载入：${loaded.strategyCount} 策略 / ${loaded.runCount} run（建于 ${loaded.builtAt}）`)
        return true
      }
      if (loaded) log('info', '索引缓存 schema 不匹配，丢弃重建')
    } catch (error) {
      log('error', '索引缓存读取失败（将重建）: ' + String(error))
    }
    return false
  }

  const buildIndex = async () => {
    if (progress.building) return
    progress.building = true
    progress.phase = 'scan'
    progress.done = 0
    progress.total = 0
    progress.reused = 0
    progress.error = null
    progress.startedAt = nowMs()
    const started = nowMs()
    try {
      const reuse = new Map()
      if (index && Array.isArray(index.strategies)) {
        for (const s of index.strategies) {
          for (const run of s.runs ?? []) reuse.set(s.name + '/' + run.run, run)
        }
      }
      const scan = await scanRuns(reportRoot, progress, reuse)
      progress.phase = 'files'
      const fileMap = scanStrategyFiles(fileRoots)
      progress.phase = 'assemble'
      const byStrategy = new Map()
      for (const [key, rec] of scan.records) {
        const name = key.slice(0, key.indexOf('/'))
        const list = byStrategy.get(name) ?? []
        list.push(rec)
        byStrategy.set(name, list)
      }
      const strategies = scan.strategies.map((s) => {
        const runs = (byStrategy.get(s.name) ?? []).slice().sort((a, b) => (a.when < b.when ? 1 : -1))
        return { name: s.name, runs }
      })
      const files = {}
      for (const [name, list] of fileMap) files[name] = list
      index = {
        schema: INDEX_SCHEMA,
        builtAt: isoLocal(nowMs()),
        builtAtMs: nowMs(),
        root: reportRoot,
        strategyCount: strategies.length,
        runCount: strategies.reduce((n, s) => n + s.runs.length, 0),
        skipped: scan.skipped,
        strategies,
        files,
        buildMs: nowMs() - started,
      }
      try {
        writeJsonAtomic(indexFile, index)
      } catch (error) {
        log('error', '索引缓存写失败: ' + String(error))
      }
      progress.phase = 'done'
      log('info', `索引建成：${index.strategyCount} 策略 / ${index.runCount} run，用时 ${index.buildMs} ms`)
    } catch (error) {
      progress.error = String(error && error.message ? error.message : error)
      log('error', '建索引失败: ' + progress.error)
    } finally {
      progress.building = false
      progress.finishedAt = nowMs()
      if (progress.phase !== 'done') progress.phase = 'failed'
    }
  }

  const ensureFresh = () => {
    if (index === null) {
      if (!progress.building) void buildIndex()
      return
    }
    const age = nowMs() - (index.builtAtMs ?? 0)
    if (age > refreshMs && !progress.building) void buildIndex()
  }

  const indexAgeMs = () => (index === null ? null : nowMs() - (index.builtAtMs ?? 0))

  /* ---------------------------------------------------- 策略/版本视图 */

  const classify = (name, lastWhenMs) => {
    if (name.startsWith('_')) return 'experiment'
    if (lastWhenMs === 0) return 'unknown'
    const days = (nowMs() - lastWhenMs) / 86_400_000
    if (days <= 30) return 'active'
    if (days > 180) return 'retired'
    return 'dormant'
  }

  const latestOf = (runs) => (runs.length > 0 ? runs[0] : null)

  /** 一条 run 的对外投影（只暴露页面要用的字段，数值原样不做换算）。 */
  const runBrief = (run) => ({
    run: run.run,
    when: run.when,
    start: run.start,
    end: run.end,
    mode: run.mode,
    created_at: run.created_at,
    strategy_sha256: run.strategy_sha256,
    strategy_file: run.strategy_file,
    metricsState: run.metricsState,
    metricsError: run.metricsError,
    total_return: run.total_return,
    annualized: run.annualized,
    max_drawdown: run.max_drawdown,
    sharpe: run.sharpe,
    trades: run.trades,
    win_rate: run.win_rate,
    obs: run.obs,
    converged: run.converged,
    inputs_dirty: run.inputs_dirty,
  })

  const strategySummaries = () => {
    if (index === null) return []
    return index.strategies.map((s) => {
      const latest = latestOf(s.runs)
      const okRuns = s.runs.filter((r) => r.metricsState === 'ok')
      const best = okRuns.reduce((acc, r) => {
        if (acc === null) return r
        if ((r.total_return ?? -Infinity) > (acc.total_return ?? -Infinity)) return r
        return acc
      }, null)
      const lastWhenMs = latest === null ? 0 : parseWhen(latest.when)
      const shas = new Set(s.runs.map((r) => r.strategy_sha256 ?? 'unknown'))
      return {
        name: s.name,
        runs: s.runs.length,
        metricsOk: okRuns.length,
        metricsBad: s.runs.length - okRuns.length,
        status: classify(s.name, lastWhenMs),
        lastWhen: latest === null ? null : latest.when,
        lastWhenMs,
        latest: latest === null ? null : runBrief(latest),
        best: best === null ? null : runBrief(best),
        versions: shas.size,
      }
    })
  }

  /** 定位「当前工作区策略文件」：先信 run.json 的 strategy_file，再按文件名候选表。 */
  const resolveLiveFile = (strategyName, runs) => {
    const fromRun = runs
      .map((r) => r.strategy_file)
      .filter((p) => typeof p === 'string' && p !== '')
      .map((p) => path.resolve(p))
      .find((p) => existsSync(p))
    if (fromRun !== undefined) return { path: fromRun, source: 'run.json' }
    const candidates = (index?.files ?? {})[strategyName + '.py'] ?? []
    const alive = candidates.filter((p) => existsSync(p))
    if (alive.length === 0) return { path: null, source: 'none' }
    alive.sort((a, b) => {
      try {
        return statSync(b).mtimeMs - statSync(a).mtimeMs
      } catch {
        return 0
      }
    })
    return { path: alive[0], source: 'name-search' }
  }

  const versionsOf = (strategyName) => {
    const entry = index?.strategies.find((s) => s.name === strategyName)
    if (entry === undefined) return null
    const runs = entry.runs
    const groups = new Map()
    for (const run of runs) {
      const sha = run.strategy_sha256 ?? 'unknown'
      const group = groups.get(sha) ?? { sha256: sha, runs: [] }
      group.runs.push(run)
      groups.set(sha, group)
    }
    const versions = [...groups.values()].map((g) => {
      const sorted = g.runs.slice().sort((a, b) => (a.when < b.when ? 1 : -1))
      const okRuns = sorted.filter((r) => r.metricsState === 'ok')
      const best = okRuns.reduce((acc, r) => {
        if (acc === null) return r
        if ((r.total_return ?? -Infinity) > (acc.total_return ?? -Infinity)) return r
        return acc
      }, null)
      const firstSeen = sorted.length > 0 ? sorted[sorted.length - 1].when : null
      const lastSeen = sorted.length > 0 ? sorted[0].when : null
      return {
        sha256: g.sha256,
        sha8: g.sha256 === 'unknown' ? 'unknown' : g.sha256.slice(0, 8),
        runCount: sorted.length,
        metricsOk: okRuns.length,
        firstSeen,
        lastSeen,
        firstSeenMs: firstSeen === null ? 0 : parseWhen(firstSeen),
        latest: runBrief(sorted[0]),
        best: best === null ? null : runBrief(best),
        runs: sorted.map(runBrief),
      }
    }).sort((a, b) => a.firstSeenMs - b.firstSeenMs)
    versions.forEach((v, i) => { v.label = 'v' + (i + 1) })

    const live = resolveLiveFile(strategyName, runs)
    let liveSha = null
    let liveError = null
    if (live.path !== null) {
      try {
        liveSha = sha256File(live.path)
      } catch (error) {
        liveError = '策略文件读取失败: ' + String(error && error.message ? error.message : error)
      }
    }
    const matched = liveSha === null ? null : versions.find((v) => v.sha256 === liveSha) ?? null
    return {
      strategy: strategyName,
      runCount: runs.length,
      versions,
      live: {
        path: live.path,
        source: live.source,
        sha256: liveSha,
        sha8: liveSha === null ? null : liveSha.slice(0, 8),
        mtime: live.path === null ? null : (() => {
          try {
            return isoLocal(statSync(live.path).mtimeMs)
          } catch {
            return null
          }
        })(),
        error: liveError,
        matchedLabel: matched === null ? null : matched.label,
        isNew: liveSha !== null && matched === null,
      },
    }
  }

  /* ------------------------------------------------------- run 详情视图 */

  const loadRunDetail = (strategyName, runName) => {
    const entry = index?.strategies.find((s) => s.name === strategyName)
    if (entry === undefined) return { error: { status: 404, code: 'no_strategy', message: '策略不存在: ' + strategyName } }
    const run = entry.runs.find((r) => r.run === runName)
    if (run === undefined) return { error: { status: 404, code: 'no_run', message: 'run 不存在: ' + strategyName + '/' + runName } }
    const dir = run.dir
    const detail = {
      strategy: strategyName,
      run: runBrief(run),
      dir,
      metricsState: run.metricsState,
      metricsError: run.metricsError,
      perf: null,
      stats: null,
      manage: null,
      windowPerf: null,
      benchmarksSummary: null,
      equity: null,
      benchmark: null,
      drawdown: null,
      reportMd: null,
      reportTruncated: false,
      artifacts: [],
      /* 交易复盘弹窗的默认周期：run.json 的 `bars`（如 bars.crypto.4h.parquet ⇒ 4h）。
         读不到就是 null，前端按策略名兜底，不猜。 */
      bars: null,
      fillMode: null,
      capital: null,
    }
    const runJsonPath = path.join(dir, 'run.json')
    if (existsSync(runJsonPath)) {
      try {
        const runDoc = readJsonUtf8(runJsonPath)
        if (runDoc !== null && typeof runDoc === 'object') {
          detail.bars = typeof runDoc.bars === 'string' ? runDoc.bars : null
          detail.fillMode = typeof runDoc.fill_mode === 'string' ? runDoc.fill_mode : null
          const cap = Number(runDoc.capital)
          detail.capital = Number.isFinite(cap) ? cap : null
        }
      } catch {
        /* run.json 读不到不影响详情（周期留 null，前端兜底） */
      }
    }
    const metricsPath = path.join(dir, 'metrics.json')
    if (existsSync(metricsPath)) {
      try {
        const m = readJsonUtf8(metricsPath)
        const perf = m?.perf && typeof m.perf === 'object' ? m.perf : null
        detail.perf = perf === null ? null : {
          total_return: numOrNull(perf.total_return),
          annualized: numOrNull(perf.annualized),
          max_drawdown: numOrNull(perf.max_drawdown),
          sharpe: numOrNull(perf.sharpe),
          obs: numOrNull(perf.obs),
          annual_days: numOrNull(perf.annual_days),
        }
        const stats = m?.stats && typeof m.stats === 'object' ? m.stats : null
        detail.stats = stats === null ? null : {
          trades: numOrNull(stats.trades),
          wins: numOrNull(stats.wins),
          losses: numOrNull(stats.losses),
          win_rate: numOrNull(stats.win_rate),
          sells: numOrNull(stats.sells),
          decisions: numOrNull(stats.decisions),
          rejects: numOrNull(stats.rejects),
          equity_final: numOrNull(stats.equity_final),
          total_fees: numOrNull(stats.total_fees),
          codes: numOrNull(stats.codes),
          equity_points: numOrNull(stats.equity_points),
        }
        detail.manage = m?.manage && typeof m.manage === 'object' ? m.manage : null
        detail.windowPerf = m?.window_perf && typeof m.window_perf === 'object' ? m.window_perf : null
        detail.benchmarksSummary = m?.benchmarks && typeof m.benchmarks === 'object' ? m.benchmarks : null
      } catch {
        /* 已在索引里定性过（metricsState），这里静默 —— 详情面板按 metricsState 显示 */
      }
    }

    /* 权益曲线 */
    const equityPath = path.join(dir, 'equity_curve.csv')
    if (existsSync(equityPath)) {
      try {
        const parsed = parseEquityCsv(readFileSync(equityPath, 'utf8'))
        const sampled = samplePoints(parsed.points, MAX_CURVE_POINTS)
        const ddFull = drawdownSeries(parsed.points)
        const ddSampled = samplePoints(ddFull, MAX_CURVE_POINTS)
        let maxDd = 0
        for (const [, value] of ddFull) if (value < maxDd) maxDd = value
        detail.equity = {
          rows: parsed.rows,
          header: parsed.header,
          sampled: sampled.sampled,
          points: sampled.points,
          first: parsed.first,
          last: parsed.last,
        }
        detail.drawdown = {
          rows: ddFull.length,
          sampled: ddSampled.sampled,
          points: ddSampled.points,
          max: maxDd,
        }
      } catch (error) {
        detail.equity = { rows: 0, points: [], sampled: false, error: 'equity_curve.csv 读取失败: ' + String(error) }
      }
    }

    /* 基准曲线（叠加用；按权益日期对齐） */
    const benchPath = path.join(dir, 'benchmark_curve.csv')
    if (existsSync(benchPath) && detail.equity !== null && Array.isArray(detail.equity.points)) {
      try {
        const parsed = parseBenchmarkCsv(readFileSync(benchPath, 'utf8'))
        const series = parsed.series.map((s) => {
          const aligned = alignBenchmark(detail.equity.points, s.points)
          const sampled = samplePoints(aligned, MAX_CURVE_POINTS)
          return { name: s.name, rows: s.points.length, sampled: sampled.sampled, points: sampled.points }
        })
        detail.benchmark = { rows: parsed.rows, notes: parsed.notes, series }
      } catch (error) {
        detail.benchmark = { rows: 0, series: [], notes: [], error: 'benchmark_curve.csv 读取失败: ' + String(error) }
      }
    }

    /* report.md 原文 */
    const reportPath = path.join(dir, 'report.md')
    if (existsSync(reportPath)) {
      try {
        const text = readFileSync(reportPath, 'utf8')
        if (text.length > MAX_REPORT_BYTES) {
          detail.reportMd = text.slice(0, MAX_REPORT_BYTES)
          detail.reportTruncated = true
        } else {
          detail.reportMd = text
        }
      } catch (error) {
        detail.reportMd = null
        detail.reportError = 'report.md 读取失败: ' + String(error)
      }
    }

    /* 9 件套存在性（缺哪件一眼可见，不猜） */
    const names = [
      'run.json', 'metrics.json', 'report.md', 'trades.json', 'equity_curve.csv',
      'benchmark_curve.csv', 'performance.png', 'decisions_final.parquet',
    ]
    detail.artifacts = names.map((name) => {
      const full = path.join(dir, name)
      let size = null
      let mtime = null
      let exists = false
      try {
        const st = statSync(full)
        exists = true
        size = st.size
        mtime = isoLocal(st.mtimeMs)
      } catch {
        exists = false
      }
      return {
        name,
        exists,
        size,
        mtime,
        url: exists && (name.endsWith('.png') || name.endsWith('.md'))
          ? '/adata-console/api/raw?path=' + encodeURIComponent(full)
          : null,
      }
    })
    return detail
  }

  /* ------------------------------------------------------ 版本/run 对比 */

  /** 深比较（params 可能是数字/字符串/数组/对象；一律按 JSON 规范化比）。 */
  const sameValue = (a, b) => {
    if (a === b) return true
    if (a === null || a === undefined || b === null || b === undefined) return false
    try {
      return JSON.stringify(sortKeysDeep(a)) === JSON.stringify(sortKeysDeep(b))
    } catch {
      return false
    }
  }
  const sortKeysDeep = (value) => {
    if (Array.isArray(value)) return value.map(sortKeysDeep)
    if (value !== null && typeof value === 'object') {
      const out = {}
      for (const key of Object.keys(value).sort()) out[key] = sortKeysDeep(value[key])
      return out
    }
    return value
  }

  /** 读 run.json 的 params（对比用；读不到就是 null，不猜）。 */
  const paramsOf = (dir) => {
    try {
      const rj = readJsonUtf8(path.join(dir, 'run.json'))
      if (rj && typeof rj === 'object' && rj.params && typeof rj.params === 'object') return rj.params
      return null
    } catch {
      return null
    }
  }

  /**
   * 对比两侧的投影：只保留能逐值对拍得上的字段（perf/stats 原样 + 曲线 + params）。
   * @param detail - loadRunDetail 的结果
   */
  const compareSide = (detail) => ({
    run: detail.run,
    dir: detail.dir,
    metricsState: detail.metricsState,
    metricsError: detail.metricsError,
    perf: detail.perf,
    stats: detail.stats,
    windowPerf: detail.windowPerf,
    equity: detail.equity,
    benchmark: detail.benchmark,
    params: paramsOf(detail.dir),
    artifactsMissing: (detail.artifacts ?? []).filter((a) => a.exists !== true).map((a) => a.name),
  })

  /** 参数逐键 diff：变了的前排，没变的折叠（前端只默认展开 changed）。 */
  const diffParams = (a, b) => {
    const left = a ?? {}
    const right = b ?? {}
    const keys = [...new Set([...Object.keys(left), ...Object.keys(right)])].sort()
    const rows = keys.map((key) => ({
      key,
      a: Object.prototype.hasOwnProperty.call(left, key) ? left[key] : null,
      b: Object.prototype.hasOwnProperty.call(right, key) ? right[key] : null,
      onlyInA: Object.prototype.hasOwnProperty.call(left, key) && !Object.prototype.hasOwnProperty.call(right, key),
      onlyInB: !Object.prototype.hasOwnProperty.call(left, key) && Object.prototype.hasOwnProperty.call(right, key),
      changed: !sameValue(left[key], right[key]),
    }))
    return {
      rows,
      changed: rows.filter((r) => r.changed).map((r) => r.key),
      unchanged: rows.filter((r) => !r.changed).map((r) => r.key),
    }
  }

  const numDelta = (a, b) => (a === null || a === undefined || b === null || b === undefined ? null : b - a)

  /**
   * 两个 run 并排对比。
   * @param strategyName - 策略名
   * @param runA - A 侧 run 目录名
   * @param runB - B 侧 run 目录名
   */
  const loadCompare = (strategyName, runA, runB) => {
    const detailA = loadRunDetail(strategyName, runA)
    if (detailA.error !== undefined) return { error: { ...detailA.error, side: 'a' } }
    const detailB = loadRunDetail(strategyName, runB)
    if (detailB.error !== undefined) return { error: { ...detailB.error, side: 'b' } }
    const a = compareSide(detailA)
    const b = compareSide(detailB)
    const pick = (obj, key) => (obj === null || obj === undefined ? null : (obj[key] ?? null))
    const delta = {
      total_return: numDelta(pick(a.perf, 'total_return'), pick(b.perf, 'total_return')),
      annualized: numDelta(pick(a.perf, 'annualized'), pick(b.perf, 'annualized')),
      max_drawdown: numDelta(pick(a.perf, 'max_drawdown'), pick(b.perf, 'max_drawdown')),
      sharpe: numDelta(pick(a.perf, 'sharpe'), pick(b.perf, 'sharpe')),
      trades: numDelta(pick(a.stats, 'trades'), pick(b.stats, 'trades')),
      win_rate: numDelta(pick(a.stats, 'win_rate'), pick(b.stats, 'win_rate')),
    }
    const counts = {}
    for (const key of ['decisions', 'trades', 'rejects', 'sells', 'wins', 'losses']) {
      counts[key] = {
        a: pick(a.stats, key),
        b: pick(b.stats, key),
        delta: numDelta(pick(a.stats, key), pick(b.stats, key)),
      }
    }
    return {
      strategy: strategyName,
      a,
      b,
      delta,
      counts,
      params: diffParams(a.params, b.params),
      sameWindow: a.run?.start === b.run?.start && a.run?.end === b.run?.end,
    }
  }

  /* -------------------------------------------------------------- 画布 */

  const canvasListing = () => {
    const out = { root: canvasRoot, exists: existsSync(canvasRoot), files: [], error: null }
    if (!out.exists) return out
    try {
      const entries = readdirSync(canvasRoot, { withFileTypes: true })
        .filter((d) => d.isFile())
        .map((d) => d.name)
        .sort()
      for (const name of entries) {
        const full = path.join(canvasRoot, name)
        const lower = name.toLowerCase()
        const kind = lower.endsWith('.svg') ? 'svg'
          : lower.endsWith('.png') ? 'png'
            : lower.endsWith('.md') ? 'md'
              : lower.endsWith('.json') ? 'json' : 'other'
        let size = null
        let mtime = null
        try {
          const st = statSync(full)
          size = st.size
          mtime = isoLocal(st.mtimeMs)
        } catch {
          /* 忽略 */
        }
        out.files.push({
          name,
          kind,
          size,
          mtime,
          url: '/adata-console/api/raw?path=' + encodeURIComponent(full),
        })
      }
    } catch (error) {
      out.error = '读取画布目录失败: ' + String(error)
    }
    return out
  }

  /* ------------------------------------------- P1-2 数据健康 / 门禁 / 实盘 */

  const pythonBin = String(config.python || process.env.ADATA_CONSOLE_PYTHON || 'E:\\A-data\\.venv\\Scripts\\python.exe')
  const mdToolsBin = String(config.mdTools || process.env.ADATA_CONSOLE_MDTOOLS || 'E:\\A-data\\scripts\\md_tools\\target\\release\\md_tools.exe')
  const gateScript = String(config.gateScript || process.env.ADATA_CONSOLE_GATE_SCRIPT || 'E:\\A-data\\scripts\\v2\\质检\\门禁.py')
  const appsDir = path.resolve(String(config.appsDir || process.env.ADATA_CONSOLE_APPS_DIR || 'E:\\A-data\\apps'))
  const repoRoot = path.resolve(String(config.repoRoot || process.env.ADATA_CONSOLE_REPO_ROOT || 'E:\\A-data'))

  const healthFile = path.join(stateDir, 'health.json')
  /* 数据健康两种模式：cli（宿主直跑 md_tools.exe）/ hostbridge（容器内没 Windows 二进制，走宿主 agent） */
  const hostBridgeDir = process.env.ADATA_CONSOLE_HOSTBRIDGE
    ? path.resolve(String(process.env.ADATA_CONSOLE_HOSTBRIDGE))
    : null
  const healthMode = process.env.ADATA_CONSOLE_HEALTH_MODE === 'hostbridge' && hostBridgeDir !== null
    ? 'hostbridge'
    : 'cli'
  const gateDomainsFile = path.join(stateDir, 'gate-domains.json')
  const gateStateFile = path.join(stateDir, 'gate-state.json')

  /**
   * 跑一个子进程并收 stdout/stderr：输出有界、可超时、超时整树 kill（不留孤儿 python）。
   * @param file - 可执行文件
   * @param args - 参数数组
   * @param options - cwd / timeoutMs / env
   */
  const runCli = (file, args, { cwd = repoRoot, timeoutMs = 120_000, env = {} } = {}) => new Promise((resolve) => {
    const started = nowMs()
    let out = ''
    let err = ''
    let timedOut = false
    let child
    try {
      child = spawn(file, args, {
        cwd,
        windowsHide: true,
        /* POSIX：自成进程组（组长 = child.pid）⇒ 超时/停止时 kill(-pid) 一次带走整棵树 */
        detached: process.platform !== 'win32',
        env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1', ...env },
      })
    } catch (error) {
      resolve({ rc: -1, stdout: '', stderr: String(error), ms: 0, timedOut: false, spawnError: true })
      return
    }
    const timer = setTimeout(() => {
      timedOut = true
      /* 跨平台整树 kill：POSIX 走进程组 SIGKILL（detached 组长），Windows 仍 taskkill /T /F */
      try {
        void killTreePid(child.pid)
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

  const saveJson = (file, value) => {
    try {
      writeJsonAtomic(file, value)
    } catch (error) {
      log('error', '状态写失败 ' + file + ': ' + String(error))
    }
  }

  /* ---- 数据健康（md_tools status --json；实测单次 ~20s ⇒ 只缓存 + 按需采集 ---- */

  const healthState = {
    data: null,
    cachedAtMs: null,
    lastMs: null,
    running: false,
    startedAt: null,
    lastError: null,
    source: null,
  }
  try {
    const cached = readJsonUtf8(healthFile)
    if (cached && typeof cached === 'object') {
      healthState.data = cached.data ?? null
      healthState.cachedAtMs = cached.cachedAtMs ?? null
      healthState.lastMs = cached.lastMs ?? null
      healthState.source = cached.source ?? null
    }
  } catch (error) {
    log('error', 'health.json 读取失败: ' + String(error))
  }

  const collectHealth = async () => {
    if (healthState.running) return { ok: true, started: false, reason: 'already-running' }
    healthState.running = true
    healthState.startedAt = nowMs()
    healthState.lastError = null

    /* 宿主桥模式（容器用）：md_tools.exe 是 Windows 二进制，Linux 容器跑不了。
       host 侧 agent 轮询 /data/hostbridge/status.request、执行 md_tools status --json、
       把结果原子写到 /data/hostbridge/status.json；这里写请求文件并等新结果。 */
    if (healthMode === 'hostbridge') {
      const bridge = hostBridgeDir
      const statusFile = path.join(bridge, 'status.json')
      const requestFile = path.join(bridge, 'status.request')
      const startedMs = nowMs()
      try {
        writeFileSync(requestFile, JSON.stringify({ at: isoLocal(startedMs), pid: process.pid }), 'utf8')
      } catch (error) {
        healthState.lastError = '宿主桥请求写失败：' + String(error)
        healthState.running = false
        healthState.startedAt = null
        return { ok: false, started: false, error: 'hostbridge_unwritable' }
      }
      void (async () => {
        let payload = null
        for (let i = 0; i < 140; i += 1) { /* 最多等 ~70s（md_tools status 实测 ~28s） */
          await new Promise((resolve) => setTimeout(resolve, 500))
          try {
            const raw = readFileSync(statusFile, 'utf8').replace(/^\uFEFF/, '')
            const obj = JSON.parse(raw)
            if (Number(obj?.builtAtMs ?? 0) >= startedMs) {
              payload = obj
              break
            }
          } catch {
            /* agent 还没写出来 */
          }
        }
        if (payload === null) {
          /* 没等到新结果：有旧的就先用旧的，但把错误如实记上 */
          const stale = readJsonFile(statusFile)
          if (stale && stale.data) {
            healthState.data = stale.data
            healthState.cachedAtMs = Number(stale.builtAtMs ?? 0) || null
            healthState.source = { cmd: 'hostbridge(旧缓存): md_tools status --json', rc: 0, ms: null }
          }
          healthState.lastError = '宿主桥 70s 内没有新结果：hostbridge agent 是否在跑？（' + bridge + '）'
        } else {
          healthState.data = payload.data ?? null
          healthState.cachedAtMs = nowMs()
          healthState.lastMs = Number(payload.ms ?? 0) || null
          healthState.source = { cmd: 'hostbridge: md_tools status --json', rc: 0, ms: healthState.lastMs }
          saveJson(healthFile, {
            data: healthState.data,
            cachedAtMs: healthState.cachedAtMs,
            lastMs: healthState.lastMs,
            source: healthState.source,
          })
        }
        healthState.running = false
        healthState.startedAt = null
      })()
      return { ok: true, started: true, mode: 'hostbridge' }
    }

    void (async () => {
      const r = await runCli(mdToolsBin, ['status', '--json'], { cwd: repoRoot, timeoutMs: 180_000 })
      const env = parseEnvelope(r.stdout)
      if (env === null || env.ok !== true || env.data === undefined || env.data === null) {
        healthState.lastError = 'md_tools status --json 解析失败（rc=' + r.rc + (r.timedOut ? ' 超时' : '') + '）：'
          + String(r.stderr || r.stdout).slice(-400)
      } else {
        healthState.data = env.data
        healthState.cachedAtMs = nowMs()
        healthState.lastMs = r.ms
        healthState.source = { cmd: mdToolsBin + ' status --json', rc: r.rc, ms: r.ms }
        saveJson(healthFile, {
          data: healthState.data,
          cachedAtMs: healthState.cachedAtMs,
          lastMs: healthState.lastMs,
          source: healthState.source,
        })
      }
      healthState.running = false
      healthState.startedAt = null
    })()
    return { ok: true, started: true }
  }

  /* ---- 门禁：域清单（--dry-run --full --json）+ 最近一次运行记录（自己落盘）---- */

  const gateDomainsState = { data: null, cachedAtMs: null, running: false, lastError: null }
  try {
    const cached = readJsonUtf8(gateDomainsFile)
    if (cached && typeof cached === 'object') {
      gateDomainsState.data = cached.data ?? null
      gateDomainsState.cachedAtMs = cached.cachedAtMs ?? null
    }
  } catch (error) {
    log('error', 'gate-domains.json 读取失败: ' + String(error))
  }

  const collectGateDomains = async () => {
    if (gateDomainsState.running) return { ok: true, started: false, reason: 'already-running' }
    gateDomainsState.running = true
    void (async () => {
      const r = await runCli(pythonBin, [gateScript, '--dry-run', '--full', '--json'], { cwd: repoRoot, timeoutMs: 120_000 })
      const env = parseEnvelope(r.stdout)
      if (env === null || env.ok !== true || env.data === undefined) {
        gateDomainsState.lastError = '门禁 --dry-run --full --json 解析失败（rc=' + r.rc + '）：' + String(r.stderr || r.stdout).slice(-400)
      } else {
        gateDomainsState.data = env.data
        gateDomainsState.cachedAtMs = nowMs()
        saveJson(gateDomainsFile, { data: gateDomainsState.data, cachedAtMs: gateDomainsState.cachedAtMs })
      }
      gateDomainsState.running = false
    })()
    return { ok: true, started: true }
  }

  const gateState = { running: false, startedAt: null, args: null, last: null }
  try {
    const cached = readJsonUtf8(gateStateFile)
    if (cached && typeof cached === 'object' && cached.last) gateState.last = cached.last
  } catch (error) {
    log('error', 'gate-state.json 读取失败: ' + String(error))
  }

  /**
   * 跑一次门禁（**只允许按需触发**；GET 永远不会走到这里）。
   * 允许 sec / dev / only / affect 四种档；**禁止 full**（全量 76 域约 44 分钟，只能人去跑）。
   * @param request - `{tier, only, affect}`
   */
  const runGate = (request) => {
    if (gateState.running) return { ok: false, error: 'busy', message: '已有一轮门禁在跑，等它结束' }
    const tier = String(request?.tier ?? '')
    const args = []
    if (tier === 'only') {
      const only = String(request?.only ?? '').trim()
      if (only === '') return { ok: false, error: 'bad_args', message: 'only 档需要 only=<域名子串>' }
      args.push('--only', only)
    } else if (tier === 'affect') {
      const affect = Array.isArray(request?.affect) ? request.affect.map(String).filter((s) => s !== '') : []
      if (affect.length === 0) return { ok: false, error: 'bad_args', message: 'affect 档需要 affect=[路径…]' }
      args.push('--affect', ...affect)
    } else if (tier === 'sec' || tier === 'dev') {
      args.push('--' + tier)
    } else if (tier === 'full') {
      return { ok: false, error: 'rejected', message: '全量门禁（76 域 / ~44 分钟）不允许从界面触发，请人在终端跑 --full --yes' }
    } else {
      return { ok: false, error: 'bad_args', message: 'tier 只能是 sec / dev / only / affect' }
    }
    args.push('--json')
    const runId = 'gate-' + Date.now().toString(36)
    gateState.running = true
    gateState.startedAt = nowMs()
    gateState.args = args
    void (async () => {
      const r = await runCli(pythonBin, [gateScript, ...args], { cwd: repoRoot, timeoutMs: GATE_RUN_TIMEOUT_MS })
      const env = parseEnvelope(r.stdout)
      const gates = Array.isArray(env?.data?.gates)
        ? env.data.gates.map((g) => ({
          name: g.name,
          rc: g.rc,
          seconds: g.seconds,
          verdict: g.verdict ?? null,
          warn: g.warn === true,
          skip: g.skip === true,
        }))
        : []
      gateState.last = {
        runId,
        at: isoLocal(nowMs()),
        startedAtMs: gateState.startedAt,
        ms: r.ms,
        rc: r.rc,
        args,
        tier,
        only: request?.only ?? null,
        affect: request?.affect ?? null,
        timedOut: r.timedOut,
        parseOk: env !== null,
        coverage: gates.length,
        gates,
        failed: env?.data?.failed ?? [],
        warned: env?.data?.warned ?? [],
        skipped: env?.data?.skipped_marked ?? [],
        stderrTail: String(r.stderr).slice(-600),
      }
      gateState.running = false
      gateState.startedAt = null
      saveJson(gateStateFile, { last: gateState.last })
      log('info', `门禁跑完：${args.join(' ')} rc=${r.rc} ${gates.length} 域 ${r.ms}ms`)
    })()
    return { ok: true, started: true, runId, args }
  }

  /* ---- 实盘（只读：live logs / positions / report；绝不写台账、绝不下单）---- */

  const liveCache = new Map()
  const cachedCli = async (key, ttl, producer) => {
    const hit = liveCache.get(key)
    if (hit !== undefined && nowMs() - hit.at < ttl) return { ...hit.value, cached: true, cachedAtMs: hit.at }
    const value = await producer()
    liveCache.set(key, { at: nowMs(), value })
    return { ...value, cached: false, cachedAtMs: nowMs() }
  }

  const liveOverview = () => cachedCli('overview', LIVE_TTL_MS, async () => {
    const logsRun = await runCli(pythonBin, ['-m', 'live', 'logs', '--json'], { cwd: appsDir, timeoutMs: 120_000 })
    const logsEnv = parseEnvelope(logsRun.stdout)
    const runs = Array.isArray(logsEnv?.data?.runs) ? logsEnv.data.runs : []
    const strategies = [...new Set(runs.map((row) => String(row.strategy ?? '')).filter((s) => s !== ''))]
    const positions = {}
    await Promise.all(strategies.map(async (name) => {
      const pr = await runCli(pythonBin, ['-m', 'live', 'positions', '--strategy', name, '--json'], { cwd: appsDir, timeoutMs: 120_000 })
      const env = parseEnvelope(pr.stdout)
      positions[name] = {
        ok: env?.ok === true,
        rc: pr.rc,
        cash: env?.data?.cash ?? null,
        positions: Array.isArray(env?.data?.positions) ? env.data.positions : null,
        error: env?.error ?? null,
      }
    }))
    return {
      ok: logsEnv?.ok === true,
      runs,
      strategies,
      positions,
      logs: { rc: logsRun.rc, ms: logsRun.ms, error: logsEnv?.error ?? null },
    }
  })

  const liveReport = (strategyName, date) => cachedCli(
    'report:' + strategyName + ':' + date,
    LIVE_REPORT_TTL_MS,
    async () => {
      const r = await runCli(pythonBin, ['-m', 'live', 'report', '--strategy', strategyName, '--date', date, '--json'],
        { cwd: appsDir, timeoutMs: 180_000 })
      const env = parseEnvelope(r.stdout)
      const payload = env?.data?.payload ?? null
      return {
        ok: env?.ok === true,
        rc: r.rc,
        ms: r.ms,
        error: env?.error ?? null,
        strategy: strategyName,
        date,
        markdownPath: env?.data?.markdown ?? null,
        jsonPath: env?.data?.json ?? null,
        mode: env?.data?.mode ?? null,
        summary: payload === null ? null : {
          gate: payload.gate ?? null,
          candidates: payload.candidates ?? null,
          targetHold: payload.target_hold ?? null,
          unheldTargets: payload.unheld_targets ?? null,
          positions: payload.positions ?? null,
          suggestions: payload.suggestions ?? null,
          plannedExits: payload.planned_exits ?? null,
          state: payload.state ?? null,
          risk: payload.risk ?? null,
          account: payload.account ?? null,
          generatedAt: payload.generated_at ?? null,
          strategySha: payload.strategy_sha ?? null,
          mode: payload.mode ?? null,
        },
      }
    },
  )

  /* ------------------------------------------------------------ 路由 */

  /* ------------------------------------ P3：本机信号监测（加密 / A股 / 期货） */

  /**
   * 隔离根（老板 2026-11-06：「在本机跑……像服务器端隔离出一个环境，但是只负责产出信号」）。
   * 与 `apps\live_crypto\monitor.py` 共用同一默认值；三个市场各一个子目录 ⇒ 独立锁 / 独立 bars_cache / 独立 jsonl。
   */
  const monitorRoot = path.resolve(String(config.monitorRoot || process.env.ADATA_CONSOLE_MONITOR_ROOT
    || path.join(repoRoot, '_state', 'console_monitor')))

  /** 市场 → 引擎入口（`fut` 还没有策略，占位） */
  const MONITOR_MARKETS = {
    crypto: {
      label: '加密',
      module: 'live_crypto.monitor',
      engines: ['magic', 'intraday'],
      strategiesDir: path.join(appsDir, 'strategy', 'examples', 'crypto'),
      reportSubdir: reportRoot,
    },
    ashare: {
      label: 'A 股',
      module: 'live.monitor',
      engines: ['live-signals'],
      strategiesDir: path.join(appsDir, 'strategy', 'examples', 'ashare'),
      reportSubdir: reportRoot,
    },
    fut: {
      label: '期货', module: null, engines: [], strategiesDir: null, reportSubdir: null,
      placeholder: '暂无期货实盘（占位）',
    },
  }

  /** 本进程启动的子进程（`market:slug` → child）；停止时优先杀它，其次按 status.json 的 pid 杀。 */
  const monitorProcs = new Map()

  const runKey = (market, slug) => `${market}:${slug}`

  /** 策略名 → 隔离根目录名。🔴 一个策略一个根：独立锁 / 独立 bars_cache / 独立 dec_magic.parquet，
   *  两个策略共用一个 state 会互相覆盖决策表（2026-11-18 多策略改造）。 */
  const slugOf = (strategy) => String(strategy ?? '').trim()
    .replace(/\.py$/i, '')
    .replace(/[^A-Za-z0-9_.-]+/g, '_')
    .replace(/^[._]+|[._]+$/g, '')
    .slice(0, 80)

  const monitorBase = (market) => path.join(monitorRoot, market)

  /**
   * `slug === ''` = 2026-11-18 之前的单策略根（旧布局，**只读兼容 + 可停**）；
   * 新启动一律落在 `<market>/<slug>/`。
   */
  const monitorPaths = (market, slug = '') => {
    const base = monitorBase(market)
    const root = slug === '' ? base : path.join(base, slug)
    return {
      root,
      slug,
      stateDir: path.join(root, 'state'),
      jsonl: path.join(root, 'monitor.jsonl'),
      status: path.join(root, 'monitor_status.json'),
      log: path.join(root, 'monitor.stdout.log'),
    }
  }

  const normalizeMarket = (raw) => {
    const key = String(raw ?? '').trim().toLowerCase()
    return Object.prototype.hasOwnProperty.call(MONITOR_MARKETS, key) ? key : null
  }

  const readJsonFile = (file) => {
    try {
      return JSON.parse(readFileSync(file, 'utf8'))
    } catch {
      return null
    }
  }

  /**
   * 读文件**尾部**最多 maxBytes 字节。
   * 🔴 为什么不能 `readFileSync` 整份：monitor.jsonl 已 6MB 且**无轮转**，页面每 10 秒轮询一次，
   * 整文件读 + split 会随日志增长线性变慢（2026-11-18 实测 1294 轮 / 6.1MB）。
   */
  const readTail = (file, maxBytes) => {
    let fd
    try {
      const st = statSync(file)
      if (!(st.size > 0)) return { text: '', truncated: false, bytes: 0 }
      const start = Math.max(0, st.size - maxBytes)
      const len = st.size - start
      const buf = Buffer.alloc(len)
      fd = openSync(file, 'r')
      readSync(fd, buf, 0, len, start)
      return { text: buf.toString('utf8'), truncated: start > 0, bytes: st.size }
    } catch {
      return null
    } finally {
      if (fd !== undefined) {
        try { closeSync(fd) } catch { /* ignore */ }
      }
    }
  }

  /** 读 monitor.jsonl 的**尾部** N 行（单行坏掉只跳过那一行，不改写）。 */
  /** 统计目录占用（删除实例前报给用户看；读不动就跳过，不因统计失败阻断删除）。 */
  const dirUsage = (dir) => {
    let files = 0
    let bytes = 0
    const walk = (d) => {
      let entries = []
      try { entries = readdirSync(d, { withFileTypes: true }) } catch { return }
      for (const entry of entries) {
        const p = path.join(d, entry.name)
        if (entry.isDirectory()) {
          walk(p)
        } else {
          files += 1
          try { bytes += statSync(p).size } catch { /* 被占用/已删就跳过 */ }
        }
      }
    }
    walk(dir)
    return { files, bytes }
  }

  const readMonitorRounds = (market, slug, limit) => {
    const { jsonl } = monitorPaths(market, slug)
    const tail = readTail(jsonl, Math.max(256 * 1024, limit * 2048))
    if (tail === null) return { rounds: [], total: 0, bytes: 0, truncated: false }
    let lines = tail.text.split(/\r?\n/).filter((line) => line.trim() !== '')
    /* 从中间截断时首行可能是半截 JSON ⇒ 丢掉它（否则整行解析失败被跳过，等价但更明确） */
    if (tail.truncated && lines.length > 0) lines = lines.slice(1)
    const rounds = []
    for (const line of lines.slice(-limit)) {
      try {
        rounds.push(JSON.parse(line))
        continue
      } catch {
        /* 落到下面的宽容解析 */
      }
      /* 🔴 2026-12-04 实测：后端 `json.dumps` 默认 allow_nan=True，会把 `NaN`/`Infinity` 原样写进 jsonl
         ⇒ 整行不是合法 JSON（浏览器 JSON.parse 同样炸），页面「轮次」全空、卡片也没有目标数。
         这里做**最小宽容**：只把 `: NaN / : Infinity / : -Infinity` 换成 null 再解析一次，
         成功就打个 `__lenient` 标记（页面知道这行被修过），绝不去改后端文件。 */
      const fixed = line.replace(/:\s*(NaN|-?Infinity)(?=\s*[,}])/g, ': null')
      if (fixed === line) continue
      try {
        const row = JSON.parse(fixed)
        if (row !== null && typeof row === 'object') row.__lenient = true
        rounds.push(row)
      } catch {
        /* 真坏行跳过 */
      }
    }
    return { rounds, total: lines.length, bytes: tail.bytes, truncated: tail.truncated }
  }

  const pidAlive = (pid) => {
    if (!Number.isInteger(pid) || pid <= 0) return false
    try {
      process.kill(pid, 0)
      return true
    } catch (error) {
      return error?.code === 'EPERM'
    }
  }

  /** 整树 kill（Windows：taskkill /T /F；POSIX：进程组 SIGKILL —— 见 killTreePid）。 */
  const killTree = async (pid) => {
    if (!Number.isInteger(pid) || pid <= 0) return { ok: false, reason: 'bad_pid' }
    const r = await killTreePid(pid)
    return { ok: true, rc: r.rc, stdout: String(r.stdout ?? '').trim(), stderr: String(r.stderr ?? '').trim() }
  }

  /**
   * 健康度：**停机 / 卡死 / 连续失败 / 漏 bar** 必须一眼看见，而不是"页面上还写着 running"。
   * 判据全部来自落盘（status.json + 最后一轮记录），不猜。
   */
  const monitorHealth = (status, last, running) => {
    const interval = Number(status?.interval ?? last?.interval ?? 0) || 300
    const tsMs = Number(last?.ts_ms ?? 0) || (last?.ts ? Date.parse(String(last.ts)) : NaN)
    const ageSec = Number.isFinite(tsMs) && tsMs > 0 ? Math.max(0, Math.round((Date.now() - tsMs) / 1000)) : null
    const staleAfterSec = Math.max(interval * 2 + 120, 600)
    const stale = running && ageSec !== null && ageSec > staleAfterSec
    const failures = Number(status?.consecutive_failures ?? 0)
    const missedBars = Number(status?.last_gap_missed_bars ?? 0)
    const lastComputed = last?.computed === true
      || (last?.computed === undefined && last?.ok === true && (last?.code === null || last?.code === undefined))
    // 已停止的实例不能报「正常」：那会让页面把历史实例误读成在跑的实例（2026-11-18 修）
    const level = !running
      ? 'idle'
      : ((stale || failures >= 3) ? 'bad'
        : ((failures > 0 || missedBars > 0 || (last !== null && !lastComputed)) ? 'warn' : 'ok'))
    const summary = !running
      ? (ageSec === null ? '已停止（无轮次记录）' : `已停止（最后 ${ageSec}s 前）`)
      : (stale
        ? `已 ${ageSec}s 没有新轮次（阈值 ${staleAfterSec}s）⇒ 监测可能卡死`
        : (failures > 0
            ? `连续失败 ${failures} 轮`
            : (missedBars > 0 ? `上一轮跳过了 ${missedBars} 根 bar` : '正常')))
    return {
      interval,
      lastRoundAgeSec: ageSec,
      staleAfterSec,
      stale,
      consecutiveFailures: failures,
      missedBars,
      lastComputed,
      level,
      summary,
    }
  }

  const readRunSummary = (market, slug, limit) => {
    const paths = monitorPaths(market, slug)
    const status = readJsonFile(paths.status)
    const { rounds, total, bytes, truncated } = readMonitorRounds(market, slug, limit)
    const last = rounds.length > 0 ? rounds[rounds.length - 1] : null
    const child = monitorProcs.get(runKey(market, slug))
    const statusPid = Number(status?.pid ?? 0)
    const pid = (Number.isInteger(child?.pid) && child.pid > 0) ? child.pid : statusPid
    const running = (child !== undefined && child.exitCode === null)
      || (status?.running === true && pidAlive(statusPid))
    return { paths, status, rounds, last, total, bytes, truncated, child, pid, running }
  }

  /**
   * 虚拟账户账本读数（`<root>/virtual/readout.json`，由 `live_crypto.virtual_account` 写）。
   * 只读 + 投影成卡片要的字段；**不做任何换算/补点**（口径正本在账本里，这里只排版）。
   */
  const readVirtualReadout = (root) => {
    try {
      const file = path.join(root, 'virtual', 'readout.json')
      if (!existsSync(file)) return null
      const ro = readJsonUtf8(file)
      if (ro === null || typeof ro !== 'object') return null
      const positions = Array.isArray(ro.positions) ? ro.positions : []
      const equity = Number(ro.account?.equity)
      const cash = Number(ro.account?.cash)
      let notionalSum = 0
      let upnlSum = 0
      for (const row of positions) {
        const n = Number(row?.notional)
        const u = Number(row?.upnl)
        if (Number.isFinite(n)) notionalSum += Math.abs(n)
        if (Number.isFinite(u)) upnlSum += u
      }
      const exposure = Number.isFinite(equity) && equity > 0 ? notionalSum / equity : null
      const curve = Array.isArray(ro.equity_curve) ? ro.equity_curve : []
      const step = Math.max(1, Math.ceil(curve.length / 80))
      const spark = []
      for (let i = 0; i < curve.length; i += step) spark.push(curve[i])
      if (curve.length > 0 && spark[spark.length - 1] !== curve[curve.length - 1]) spark.push(curve[curve.length - 1])
      return {
        exists: ro.exists !== false,
        mode: String(ro.mode ?? 'virtual'),
        equity: Number.isFinite(equity) ? equity : null,
        ret_pct: Number.isFinite(Number(ro.metrics?.total_return_pct))
          ? Number(ro.metrics.total_return_pct)
          : (Number.isFinite(Number(ro.metrics?.ret_pct)) ? Number(ro.metrics.ret_pct) : null),
        max_drawdown_pct: Number.isFinite(Number(ro.metrics?.max_drawdown_pct)) ? Number(ro.metrics.max_drawdown_pct) : null,
        turnover_x: Number.isFinite(Number(ro.metrics?.turnover_x)) ? Number(ro.metrics.turnover_x) : null,
        unrealized_pnl: Number.isFinite(Number(ro.account?.unrealized_pnl)) ? Number(ro.account.unrealized_pnl) : null,
        fees_paid: Number.isFinite(Number(ro.account?.fees_paid)) ? Number(ro.account.fees_paid) : null,
        n_fills: Number.isFinite(Number(ro.account?.n_fills)) ? Number(ro.account.n_fills) : null,
        cash: Number.isFinite(cash) ? cash : null,
        positions_n: positions.length,
        notional_sum: notionalSum,
        upnl_sum: upnlSum,
        exposure,
        positions: positions.slice(0, 8).map((row) => ({
          symbol: String(row?.symbol ?? ''),
          side: String(row?.side ?? ''),
          side_zh: String(row?.side_zh ?? ''),
          qty: Number(row?.qty ?? NaN),
          avg_entry: Number(row?.avg_entry ?? NaN),
          mark_px: Number(row?.mark_px ?? NaN),
          notional: Number(row?.notional ?? NaN),
          upnl: Number(row?.upnl ?? NaN),
          weight_pct: Number(row?.weight_pct ?? NaN),
        })),
        targets_n: ro.targets === undefined || ro.targets === null ? null : Object.keys(ro.targets).length,
        pending_n: Array.isArray(ro.pending) ? ro.pending.length : null,
        basis: typeof ro.basis === 'string' ? ro.basis : null,
        spec: ro.spec !== null && typeof ro.spec === 'object' ? {
          fill_mode: ro.spec.fill_mode ?? null,
          fee_bps: ro.spec.fee_bps ?? null,
          mark: ro.spec.mark ?? null,
          qty: ro.spec.qty ?? null,
          initial_cash: ro.spec.initial_cash ?? null,
        } : null,
        spark,
        curve_n: curve.length,
      }
    } catch {
      return null
    }
  }

  /**
   * 本控制台自己起的实例，把「当时选的运行方式」记在实例根下的 `console_meta.json`。
   * 为什么需要：main 上的 `monitor.py` 还不写 `mode`（`--mode` 属 wt/live）⇒ `monitor_status.json` 里没有 mode，
   * 卡片只能标「信号扫描·未记录」。而**刚从这里启动**的实例，控制台自己知道用户选的是什么 —— 记下来，
   * 列表就按**记录值**显示；旧实例没有这个文件，才退回「未记录」。
   */
  const readConsoleMeta = (root) => {
    try {
      const doc = readJsonUtf8(path.join(root, 'console_meta.json'))
      return doc !== null && typeof doc === 'object' ? doc : null
    } catch {
      return null
    }
  }

  /** 本控制台启动时记的 mode（后端不写时的兜底；旧实例没有这个文件 ⇒ null）。 */
  const readConsoleMode = (root) => {
    const doc = readConsoleMeta(root)
    const mode = String(doc?.mode ?? '').trim()
    return mode === 'virtual' || mode === 'signal' ? mode : null
  }

  /**
   * 某策略**最近一次回测**的 params（给「新建监测实例」的默认参数用）。
   *
   * 为什么从回测取：`signal_path` 这类参数由调用方注入，策略文件的 `DEFAULT_SIGNAL` 是空串；
   * 而最近一次回测的 `run.json.params` 就是**这份策略上次真正跑通的参数**（可追溯，不猜）。
   * 取不到就 `found:false`，前端留空并提示 —— **绝不自己拼一个默认 signal 路径**。
   */
  const monitorParams = (market, strategy) => {
    const meta = MONITOR_MARKETS[market]
    const base = {
      market,
      strategy,
      found: false,
      run: null,
      params: null,
      paramsSource: null,
      signalPath: null,
      signalFile: null,
      signalRows: null,
      signalExists: null,
      candidates: 0,
      hint: null,
    }
    if (meta.reportSubdir === null) {
      return { ...base, hint: `${meta.label}没有回测产物目录，取不到默认参数` }
    }
    if (strategy === '') return { ...base, hint: '缺少 strategy 参数' }
    const dir = path.join(meta.reportSubdir, strategy)
    let names = []
    try {
      names = readdirSync(dir).filter((name) => /^\d{8}_\d{6}_/.test(name))
    } catch {
      return { ...base, hint: '该策略没有回测产物目录（报告\\回测\\' + strategy + '）⇒ 没有可追溯的默认参数' }
    }
    names.sort().reverse()
    base.candidates = names.length
    for (const name of names) {
      const runJson = path.join(dir, name, 'run.json')
      if (!existsSync(runJson)) continue
      let doc = null
      try {
        doc = readJsonUtf8(runJson)
      } catch {
        continue
      }
      const params = doc !== null && typeof doc.params === 'object' && doc.params !== null ? doc.params : null
      if (params === null) continue
      const signalPath = typeof params.signal_path === 'string' && params.signal_path !== '' ? params.signal_path : null
      let signalExists = null
      let signalRows = null
      if (signalPath !== null) {
        try {
          signalExists = existsSync(signalPath)
        } catch {
          signalExists = null
        }
        const rows = Number(params.signal_rows)
        signalRows = Number.isFinite(rows) && rows > 0 ? rows : null
      }
      return {
        ...base,
        found: true,
        run: name,
        params,
        paramsSource: 'last_run',
        signalPath,
        signalFile: signalPath === null ? null : path.basename(String(signalPath).replace(/\\/g, '/')),
        signalRows,
        signalExists,
        hint: signalPath !== null && signalExists === false
          ? '最近回测用的信号表现在不在盘上（' + signalPath + '）—— 照抄路径启动会失败，请确认新位置'
          : null,
      }
    }
    return { ...base, hint: '该策略有 ' + String(names.length) + ' 个回测目录，但都没有 run.json.params ⇒ 没有可追溯的默认参数' }
  }

  /** 一个监测实例的**摘要**（多策略总览表用；不含整轮记录，避免 N 个策略 × 60 轮）。 */
  const monitorRunSummary = (market, slug) => {
    const s = readRunSummary(market, slug, 1)
    const consoleMeta = readConsoleMeta(s.paths.root)
    const consoleMetaMode = (() => {
      const mode = String(consoleMeta?.mode ?? '').trim()
      return mode === 'virtual' || mode === 'signal' ? mode : null
    })()
    const consoleParams = consoleMeta !== null && typeof consoleMeta.params === 'object' && consoleMeta.params !== null
      ? consoleMeta.params
      : null
    return {
      slug,
      strategy: String(s.status?.strategy ?? (s.last?.strategy ?? '')),
      engine: String(s.status?.engine ?? (s.last?.engine ?? '')),
      interval: Number(s.status?.interval ?? 0) || null,
      running: s.running,
      pid: s.pid > 0 ? s.pid : null,
      lastBar: s.last?.bar ?? null,
      lastTs: s.last?.ts ?? s.status?.last_round_ts ?? null,
      lastOk: s.status?.last_ok ?? s.last?.ok ?? null,
      lastCode: s.status?.last_code ?? s.last?.code ?? null,
      rounds: Number(s.status?.rounds ?? s.total ?? 0),
      root: s.paths.root,
      health: monitorHealth(s.status, s.last, s.running),
      /* 卡片制要的：运行方式 + 上轮耗时/rc + 本轮目标摘要 + 虚拟账本读数（读不到就是 null，不装）
         mode 优先取后端状态（wt/live 合并后会写），否则读本控制台启动时记的 console_meta.json，
         两者都没有才是 null（前端标「信号扫描·未记录」）。 */
      mode: String(s.status?.mode ?? '') || consoleMetaMode,
      /* 本次用的是哪份参数（老板 2026-12-04：同一策略不同信号表必须能分辨）
         优先后端（Magic 在 wt/live 加的 params_source/signal_path/signal_rows），否则读控制台记的参数。 */
      paramsSource: String(s.status?.params_source ?? '') || (consoleParams !== null ? 'console_start' : null),
      signalPath: String(s.status?.signal_path ?? '')
        || (typeof consoleParams?.signal_path === 'string' ? consoleParams.signal_path : null),
      signalRows: Number.isFinite(Number(s.status?.signal_rows))
        ? Number(s.status.signal_rows)
        : (Number.isFinite(Number(consoleParams?.signal_rows)) ? Number(consoleParams.signal_rows) : null),
      lastMs: s.last?.ms ?? null,
      lastRc: s.last?.rc ?? null,
      lastComputed: s.last?.computed ?? null,
      targetsN: s.last?.targets !== undefined && s.last?.targets !== null ? Object.keys(s.last.targets).length : null,
      gross: Number.isFinite(Number(s.last?.gross)) ? Number(s.last.gross) : null,
      ordersN: (() => {
        const o = s.last?.orders
        if (o === null || o === undefined || typeof o !== 'object') return null
        const buy = Array.isArray(o.buy) ? o.buy.length : 0
        const sell = Array.isArray(o.sell) ? o.sell.length : 0
        return buy + sell
      })(),
      virtual: readVirtualReadout(s.paths.root),
    }
  }

  /** 列出该市场所有监测实例：旧单策略根（slug=''）+ 每个子目录（slug=目录名）。 */
  const listMonitorRuns = (market) => {
    const base = monitorBase(market)
    const runs = []
    const push = (slug) => {
      const paths = monitorPaths(market, slug)
      if (!existsSync(paths.status) && !existsSync(paths.jsonl)) return
      runs.push(monitorRunSummary(market, slug))
    }
    push('')
    let names = []
    try {
      names = readdirSync(base)
    } catch {
      names = []
    }
    for (const name of names) {
      if (name === 'state' || name.startsWith('_') || name.startsWith('.')) continue
      let isDir = false
      try {
        isDir = statSync(path.join(base, name)).isDirectory()
      } catch {
        isDir = false
      }
      if (isDir) push(name)
    }
    runs.sort((a, b) => String(b.lastTs ?? '').localeCompare(String(a.lastTs ?? '')))
    return { market, base, runs }
  }

  /**
   * 宿主重启后自动接上「上次在跑」的监测实例（2026-11-19）。
   * 为什么需要：monitor 是宿主 node 进程的子进程，宿主重启（升级/重开窗口）会把它一起带走，
   * 以前只能人工点启动，页面看起来像「策略自己停了」。
   * 判据：`status.running === true` 且记录的 pid 已经不在 ⇒ 视为「被宿主带走」，按原
   * strategy/engine/interval 拉起同一个 slug；用户主动停止过的实例 `status.running === false`，不会被拉起。
   * `ADATA_MONITOR_AUTO_RESUME=0` 可关（演练/排查时）。
   */
  const autoResumeMonitors = () => {
    if (String(process.env.ADATA_MONITOR_AUTO_RESUME ?? '1') === '0') return
    for (const market of Object.keys(MONITOR_MARKETS)) {
      if (MONITOR_MARKETS[market].module === null) continue
      let names = []
      const base = monitorBase(market)
      try {
        names = readdirSync(base)
      } catch {
        names = []
      }
      for (const slug of names) {
        if (slug === 'state' || slug.startsWith('_') || slug.startsWith('.')) continue
        const paths = monitorPaths(market, slug)
        let isDir = false
        try {
          isDir = statSync(paths.root).isDirectory()
        } catch {
          isDir = false
        }
        if (!isDir) continue
        const status = readJsonFile(paths.status)
        if (!status || status.running !== true) continue
        const pid = Number(status.pid) || 0
        if (pid > 0 && pidAlive(pid)) continue
        const strategy = String(status.strategy ?? '').trim()
        if (strategy === '') continue
        log('info', `自动接上监测实例 ${market}/${slug}（宿主重启前在跑，pid=${pid || '?'} 已不在）`)
        void startMonitor(market, {
          strategy,
          slug,
          engine: String(status.engine ?? 'magic'),
          interval: Number(status.interval) || 300,
        }).then((r) => {
          if (!r.ok) log('warn', `自动接上失败 ${market}/${slug}：${r.message ?? r.error}`)
        }).catch((e) => log('warn', `自动接上异常 ${market}/${slug}：${e?.message ?? e}`))
      }
    }
  }

  const monitorStatus = (market, slug = '', limit = 60) => {
    const meta = MONITOR_MARKETS[market]
    const s = readRunSummary(market, slug, limit)
    const { status, rounds, last, total, bytes, truncated, child, pid, running, paths } = s
    /* 🔴 老板 2026-11-06：「ok 不许只看子进程 rc」——
       `computed=true` 才叫"算过"（引擎内层 code 非空 = 没算，如 BARS_UNAVAILABLE / SEEDING）。
       老记录没有 computed 字段时按「ok 且无 code」视为算过（只为向后兼容旧 jsonl 行）。 */
    const isComputed = (row) => (row?.computed === true
      || (row?.computed === undefined && row?.ok === true
        && (row?.code === null || row?.code === undefined)))
    const computedRounds = rounds.filter((row) => isComputed(row)).length
    let files = []
    try {
      files = readdirSync(paths.root).map((name) => {
        const full = path.join(paths.root, name)
        const st = statSync(full)
        return { name, size: st.size, mtime: st.mtime.toISOString(), dir: st.isDirectory() }
      })
    } catch {
      files = []
    }
    return {
      market,
      label: meta.label,
      slug,
      placeholder: meta.placeholder ?? null,
      engines: meta.engines,
      running,
      pid: pid > 0 ? pid : null,
      ownedByThisProcess: child !== undefined,
      /* 🔴 2026-11-17 事故（老板：「怎么切都还是 R4b」）：前端原来只能从下拉框（= 本地 state）
         看出当前策略，Host 也没单独给"在跑的是哪只"，于是页面显示与真实运行态脱钩。
         这里显式给出运行态策略名（唯一真相 = monitor_status.json 的 strategy），
         不跑就返回空串 —— 前端据此判断"下拉选的和在跑的不是同一只"并提示切换。 */
      runningStrategy: running ? String(status?.strategy ?? '') : '',
      status,
      lastRound: last,
      rounds,
      roundsTotal: Number(status?.rounds ?? 0) || total,
      counts: {
        rounds: rounds.length,
        computed: computedRounds,
        notComputed: rounds.length - computedRounds,
      },
      lastComputed: isComputed(last),
      health: monitorHealth(status, last, running),
      jsonlBytes: bytes,
      jsonlTruncated: truncated,
      paths: { root: paths.root, stateDir: paths.stateDir, jsonl: paths.jsonl, status: paths.status, log: paths.log },
      files,
      note: '只产出信号：EXEC 恒 off、不读账户（本机无 key）、不写事实表、不下单；隔离根与生产 state 零共享',
    }
  }

  /**
   * 可监测策略清单 —— 必须按**策略库布局**扫（`apps\strategy\layout.py` 是单一真相），
   * 不能只 `readdirSync(<domain>)`：2026-11-22 起策略改为 `<domain>/<家族>/<name>.py`，
   * 域根下已经没有 .py ⇒ 旧实现返回 **0 个**（老板 2026-12-04「新建监测实例：策略 0 个」的根因）。
   *
   * 位置 ⇔ 身份（与 layout.classify 一致）：
   *   `<domain>/<家族>/<name>.py`           = 正式注册（formal）
   *   `<domain>/<家族>/versions/<name>.py`  = 迭代版本（version）
   *   `<domain>/<name>.py`                  = 扁平遗留（legacy，仍可跑）
   *   `<domain>/_retired/`                  = 退役（**不给选**，反面证据；门禁不扫、loader 可读）
   * 同名多份 ⇒ 后端 `strategy.layout.find()` 会报「重名」 ⇒ 这里只留身份最高的一份（formal > version > legacy），
   * 并在 `counts.duplicates` 里记账，不悄悄丢。
   */
  const monitorStrategies = (market) => {
    const meta = MONITOR_MARKETS[market]
    if (meta.strategiesDir === null) return { market, dir: null, strategies: [], counts: null }
    const rank = { formal: 0, version: 1, legacy: 2 }
    const found = []
    const push = (full, kind) => {
      try {
        const st = statSync(full)
        if (!st.isFile()) return
        found.push({
          name: path.basename(full, '.py'),
          path: full,
          kind,
          mtime: st.mtime.toISOString(),
          mtimeMs: st.mtimeMs,
        })
      } catch {
        /* 读不到就跳过（不编） */
      }
    }
    const isPy = (name) => name.endsWith('.py') && !name.startsWith('_')
    let topLevel = []
    try {
      topLevel = readdirSync(meta.strategiesDir, { withFileTypes: true })
    } catch {
      topLevel = []
    }
    for (const entry of topLevel) {
      if (!entry.isDirectory()) {
        if (isPy(entry.name)) push(path.join(meta.strategiesDir, entry.name), 'legacy')
        continue
      }
      /* 退役 / 缓存不列 */
      if (entry.name === '_retired' || entry.name === '__pycache__' || entry.name.startsWith('.')) continue
      const familyDir = path.join(meta.strategiesDir, entry.name)
      let inner = []
      try {
        inner = readdirSync(familyDir, { withFileTypes: true })
      } catch {
        inner = []
      }
      for (const item of inner) {
        if (!item.isDirectory() && isPy(item.name)) push(path.join(familyDir, item.name), 'formal')
        if (item.isDirectory() && item.name === 'versions') {
          let versions = []
          try {
            versions = readdirSync(path.join(familyDir, 'versions'))
          } catch {
            versions = []
          }
          for (const name of versions) {
            if (isPy(name)) push(path.join(familyDir, 'versions', name), 'version')
          }
        }
      }
    }
    const best = new Map()
    for (const row of found) {
      const prev = best.get(row.name)
      if (prev === undefined || rank[row.kind] < rank[prev.kind]) best.set(row.name, row)
    }
    const strategies = Array.from(best.values())
      .sort((a, b) => (b.mtimeMs - a.mtimeMs) || a.name.localeCompare(b.name))
      .map((row) => ({ name: row.name, path: row.path, mtime: row.mtime, kind: row.kind }))
    const counts = { total: strategies.length, duplicates: found.length - strategies.length }
    for (const row of strategies) counts[row.kind] = (counts[row.kind] ?? 0) + 1
    return { market, dir: meta.strategiesDir, strategies, counts }
  }

  /** 后端 monitor.py 认不认 `--mode` / `--params`（wt/live 合并前后能力不同；探测一次，进程内缓存）。 */
  let monitorCliSupport = null
  const monitorSupports = async (meta) => {
    if (monitorCliSupport !== null) return monitorCliSupport
    const r = await runCli(pythonBin, ['-m', meta.module, '--help'], { cwd: appsDir, timeoutMs: 45_000 })
    const text = String(r.stdout ?? '') + String(r.stderr ?? '')
    monitorCliSupport = { ok: r.rc === 0, mode: r.rc === 0 && text.includes('--mode'), params: r.rc === 0 && text.includes('--params') }
    return monitorCliSupport
  }

  const startMonitor = async (market, body) => {
    const meta = MONITOR_MARKETS[market]
    if (meta.module === null) {
      return { ok: false, error: 'bad_args', message: `${meta.label}还没有实盘策略（占位，不启动监测）` }
    }
    const strategy = String(body?.strategy ?? '').trim()
    if (strategy === '') return { ok: false, error: 'bad_args', message: 'monitor/start 需要 strategy' }
    const slug = String(body?.slug ?? '').trim() || slugOf(strategy)
    if (slug === '') return { ok: false, error: 'bad_args', message: '策略名无法转成目录名（slug 为空）' }
    const engine = String(body?.engine ?? meta.engines[0]).trim()
    if (!meta.engines.includes(engine)) {
      return { ok: false, error: 'bad_args', message: `engine 必须是 ${meta.engines.join(' | ')}` }
    }
    /* fail-closed：容器里没有 python 时明确拒绝，不报「已启动」却什么都没跑 */
    if (!existsSync(pythonBin)) {
      return {
        ok: false, error: 'python_missing',
        message: `监测引擎需要 python，但 ${pythonBin} 不存在（P0 容器内不含 python；请用宿主 Node 跑 standalone.mjs）`,
      }
    }
    const interval = Number(body?.interval ?? 300)
    if (!Number.isFinite(interval) || interval < 30) {
      return { ok: false, error: 'bad_args', message: 'interval 必须 ≥ 30 秒' }
    }
    /* 运行方式（老板 2026-12-03 卡片制的两种模式）：signal=只出信号（缺省，行为不变）；virtual=虚拟账户记账。
       ⚠️ virtual 要后端 `monitor.py --mode` 支持（wt/live 分支）；不支持就**明确拒绝**，不许起一个静默回落成 signal 的实例。 */
    const mode = String(body?.mode ?? 'signal').trim() || 'signal'
    if (mode !== 'signal' && mode !== 'virtual') {
      return { ok: false, error: 'bad_args', message: 'mode 必须是 signal | virtual' }
    }
    if (mode === 'virtual') {
      const support = await monitorSupports(meta)
      if (!support.mode) {
        return {
          ok: false, error: 'backend_outdated',
          message: '后端 monitor.py 还不认 --mode（wt/live 分支未合入 main）⇒ 虚拟账户起不来；先合后端或改用 signal',
        }
      }
    }
    /* 参数注入（老板 2026-12-04：signal_path 这类参数必须由调用方给）：
       传了 params 就**逐键覆盖**策略自带 CONFIG.params；后端不认 --params 时明确拒绝，
       不许"收下参数却不用"——那会跑成 bad_args 并让人以为参数已经生效。 */
    let params = null
    if (body?.params !== undefined && body?.params !== null) {
      const raw = body.params
      if (typeof raw !== 'object' || Array.isArray(raw)) {
        return { ok: false, error: 'bad_args', message: 'params 必须是 JSON 对象（键 → 值）' }
      }
      const clean = {}
      for (const [key, value] of Object.entries(raw)) {
        if (!/^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(key)) {
          return { ok: false, error: 'bad_args', message: 'params 键名不合法：' + JSON.stringify(key) }
        }
        const t = typeof value
        if (t !== 'string' && t !== 'number' && t !== 'boolean' && value !== null) {
          return { ok: false, error: 'bad_args', message: 'params[' + key + '] 只能是字符串/数字/布尔（收到 ' + t + '）' }
        }
        if (t === 'string' && value === '') continue
        if (value === null) continue
        clean[key] = value
      }
      if (Object.keys(clean).length > 0) {
        const support = await monitorSupports(meta)
        if (!support.params) {
          return {
            ok: false, error: 'backend_outdated',
            message: '后端 monitor.py 还不认 --params（Magic 正在 wt/live 分支加）⇒ 参数注入不了，'
              + '硬起会跑成 bad_args: params.signal_path 未提供。先合后端，或改用不带参数的策略。',
          }
        }
        params = clean
      }
    }
    const virtualCash = Number(body?.virtualCash ?? 0)
    const paths = monitorPaths(market, slug)
    const current = monitorStatus(market, slug, 1)
    if (current.running) {
      return { ok: false, error: 'busy', message: `该监测实例已在跑（pid=${current.pid}）——先停止再启动` }
    }
    /* 多实例护栏：同一策略不许开两份（双份取数只会互相抢限频，读数还各自不同）；
       总实例数封顶，防止把本机内存/限频打爆。 */
    const runningRuns = listMonitorRuns(market).runs.filter((run) => run.running)
    const stem = slugOf(strategy)
    /* 同一策略（按 stem 比，slug 可能被自定义）不许开两份。 */
    if (runningRuns.some((run) => run.slug === stem || String(run.strategy ?? '') === stem)) {
      return { ok: false, error: 'busy', message: `策略 ${stem} 已在另一个监测实例里运行——先停掉旧的` }
    }
    const maxRuns = Math.max(1, Number(process.env.ADATA_MONITOR_MAX_RUNS || 4) || 4)
    if (runningRuns.length >= maxRuns) {
      return {
        ok: false, error: 'busy',
        message: `已同时运行 ${runningRuns.length} 个监测实例（上限 ${maxRuns}，ADATA_MONITOR_MAX_RUNS 可调）——先停掉不用的`,
      }
    }
    mkdirSync(paths.root, { recursive: true })
    /* 记下「这次是按什么模式/参数起的」——后端（main）还不写 mode，卡片否则只能标「未记录」 */
    try {
      writeFileSync(path.join(paths.root, 'console_meta.json'), JSON.stringify({
        mode, strategy, engine, interval: Math.round(interval), params, at: new Date().toISOString(),
      }, null, 1) + '\n', 'utf8')
    } catch {
      /* 写不进去不影响启动（最坏就是卡片回到「未记录」） */
    }
    const args = ['-m', meta.module, '--strategy', strategy, '--interval', String(Math.round(interval)),
      '--root', paths.root]
    if (market === 'crypto') args.push('--engine', engine)
    if (mode === 'virtual') {
      args.push('--mode', 'virtual')
      if (Number.isFinite(virtualCash) && virtualCash > 0) args.push('--virtual-cash', String(virtualCash))
    }
    if (params !== null) args.push('--params', JSON.stringify(params))
    const out = openSync(paths.log, 'a')
    let child
    try {
      child = spawn(pythonBin, args, {
        cwd: appsDir,
        windowsHide: true,
        detached: process.platform !== 'win32',
        stdio: ['ignore', out, out],
        env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' },
      })
    } catch (error) {
      closeSync(out)
      return { ok: false, error: 'spawn_failed', message: String(error) }
    }
    closeSync(out)
    monitorProcs.set(runKey(market, slug), child)
    child.on('exit', () => { monitorProcs.delete(runKey(market, slug)) })
    log('info', `监测启动 ${market}/${slug} pid=${child.pid} ${strategy} ${engine} ${Math.round(interval)}s`)
    return {
      ok: true, started: true, pid: child.pid, market, slug, strategy, engine,
      interval: Math.round(interval), root: paths.root, mode,
    }
  }

  const stopMonitor = async (market, body) => {
    const hasSlug = body !== null && typeof body === 'object'
      && Object.prototype.hasOwnProperty.call(body, 'slug')
    let slug = hasSlug ? String(body.slug ?? '').trim() : null
    if (slug === null) {
      /* 兼容旧调用（只传 market）：只有在唯一实例在跑时才允许不指定 slug。 */
      const running = listMonitorRuns(market).runs.filter((run) => run.running)
      if (running.length === 0) return { ok: true, stopped: false, reason: '没有在跑的监测会话' }
      if (running.length > 1) {
        return {
          ok: false, error: 'bad_args',
          message: `有 ${running.length} 个监测实例在跑，请指定 slug：${running.map((r) => r.slug || '(旧单策略根)').join(' / ')}`,
        }
      }
      slug = running[0].slug
    }
    const paths = monitorPaths(market, slug)
    const child = monitorProcs.get(runKey(market, slug))
    const status = readJsonFile(paths.status) ?? {}
    const targetPid = Number.isInteger(child?.pid) && child.pid > 0 ? child.pid : Number(status.pid ?? 0)
    if (!(targetPid > 0)) return { ok: true, stopped: false, reason: '没有在跑的监测会话' }
    const killed = await killTree(targetPid)
    monitorProcs.delete(runKey(market, slug))
    /* 复核：整树杀完 pid 必须消失（M6「停止后不留孤儿」） */
    let aliveAfter = pidAlive(targetPid)
    for (let i = 0; i < 10 && aliveAfter; i += 1) {
      await new Promise((resolve) => setTimeout(resolve, 300))
      aliveAfter = pidAlive(targetPid)
    }
    const fixed = readJsonFile(paths.status)
    if (fixed !== null) {
      fixed.running = false
      fixed.stopped_at = new Date().toISOString()
      try {
        writeFileSync(paths.status, JSON.stringify(fixed, null, 1), 'utf8')
      } catch {
        /* 状态文件写不动不阻断"已停"这个事实 */
      }
    }
    log('info', `监测停止 ${market}/${slug || '(旧)'} pid=${targetPid} killed=${killed.ok} aliveAfter=${aliveAfter}`)
    return { ok: !aliveAfter, stopped: true, slug, pid: targetPid, killed, aliveAfter }
  }

  /**
   * 删除一个「不想要了」的监测实例：只允许删已停止的，连实例目录（缓存/日志/账本）一起删。
   * 在跑的不删——它正在写 jsonl 与缓存，删目录等于删正在写的文件。
   */
  const removeMonitor = (market, body) => {
    const meta = MONITOR_MARKETS[market]
    if (meta.module === null) {
      return { ok: false, error: 'bad_args', message: `${meta.label}还没有实盘策略（占位）` }
    }
    const hasSlug = body !== null && typeof body === 'object'
      && Object.prototype.hasOwnProperty.call(body, 'slug')
    const slug = hasSlug ? String(body.slug ?? '').trim() : ''
    if (slug === '') {
      return { ok: false, error: 'bad_args', message: '删除实例需要 slug（旧单策略根不是实例，不能删）' }
    }
    if (!/^[A-Za-z0-9._-]{1,80}$/.test(slug) || slug === '.' || slug === '..') {
      return { ok: false, error: 'bad_args', message: `slug 不合法：${slug}` }
    }
    const base = path.resolve(monitorBase(market))
    const root = path.resolve(base, slug)
    if (!root.startsWith(base + path.sep)) {
      return { ok: false, error: 'bad_args', message: '路径越界，拒绝删除' }
    }
    if (!existsSync(root)) return { ok: true, removed: false, slug, reason: '实例目录不存在（可能已删）' }
    const paths = monitorPaths(market, slug)
    const current = monitorStatus(market, slug, 1)
    const statusPid = Number(readJsonFile(paths.status)?.pid ?? 0)
    if (current.running || (statusPid > 0 && pidAlive(statusPid))) {
      return { ok: false, error: 'busy', message: `实例还在跑（pid=${current.pid || statusPid}）——先停止再删除` }
    }
    const usage = dirUsage(root)
    try {
      rmSync(root, { recursive: true, force: true })
    } catch (error) {
      return { ok: false, error: 'remove_failed', message: String(error) }
    }
    monitorProcs.delete(runKey(market, slug))
    log('info', `监测实例删除 ${market}/${slug} files=${usage.files} bytes=${usage.bytes}`)
    return { ok: true, removed: true, slug, files: usage.files, bytes: usage.bytes, root }
  }

  /** 跑一轮（同步等结果，最多 300s；落盘由 monitor.py 自己写 jsonl，这里只回传那一轮 record）。 */
  const monitorOnce = async (market, body) => {
    const meta = MONITOR_MARKETS[market]
    if (meta.module === null) {
      return { ok: false, error: 'bad_args', message: `${meta.label}还没有实盘策略（占位）` }
    }
    const strategy = String(body?.strategy ?? '').trim()
    if (strategy === '') return { ok: false, error: 'bad_args', message: 'monitor/once 需要 strategy' }
    const slug = String(body?.slug ?? '').trim() || slugOf(strategy)
    const engine = String(body?.engine ?? meta.engines[0]).trim()
    if (!meta.engines.includes(engine)) {
      return { ok: false, error: 'bad_args', message: `engine 必须是 ${meta.engines.join(' | ')}` }
    }
    if (!existsSync(pythonBin)) {
      return {
        ok: false, error: 'python_missing',
        message: `monitor/once 需要 python，但 ${pythonBin} 不存在（P0 容器内不含 python；请用宿主 Node 跑 standalone.mjs）`,
      }
    }
    const paths = monitorPaths(market, slug)
    mkdirSync(paths.root, { recursive: true })
    const args = ['-m', meta.module, '--strategy', strategy, '--once', '--json', '--root', paths.root]
    if (market === 'crypto') args.push('--engine', engine)
    const r = await runCli(pythonBin, args, { cwd: appsDir, timeoutMs: 300_000 })
    const env = parseEnvelope(r.stdout)
    /* stdout 有内容却解析不出 envelope ⇒ 多半是上游输出了非标准 JSON（Python 的 NaN/Infinity）。
       如实回传错误，不假装 record=null 是「没跑」。 */
    const envelopeError = env === null && r.stdout.trim() !== ''
      ? 'stdout 不是合法 JSON（上游可能输出了 NaN/Infinity 等非标准 JSON）'
      : null
    const debug = process.env.ADATA_CONSOLE_DEBUG === '1'
      ? {
        python: pythonBin,
        cwd: appsDir,
        stdoutLen: r.stdout.length,
        stdoutTail: r.stdout.slice(-400),
        stderrLen: r.stderr.length,
        stderrTail: r.stderr.slice(-400),
      }
      : undefined
    return {
      ok: env?.ok === true,
      rc: r.rc,
      ms: r.ms,
      timedOut: r.timedOut,
      slug,
      record: env?.record ?? null,
      envelopeError,
      stderrTail: r.stderr.trim().split(/\r?\n/).slice(-4).join('\n'),
      paths: { root: paths.root, jsonl: paths.jsonl },
      ...(debug === undefined ? {} : { debug }),
    }
  }

  const pageAllowed = (req) => ctx.connection.requestRejection(req) === undefined
  const apiAllowed = (req) => {
    const header = req.headers['x-adata-console-token']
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

  /** 路径栅栏：只允许 `报告\回测` 与 `报告\仪表台` 两个根下的真实文件。 */
  const allowedRoots = () => [reportRoot, path.resolve(repoRoot, '报告', '仪表台')]
  const insideAllowed = (full) => {
    const normalized = path.resolve(full)
    return allowedRoots().some((root) => normalized === root || normalized.startsWith(root + path.sep))
  }

  const CONTENT_TYPES = {
    '.png': 'image/png',
    '.svg': 'image/svg+xml; charset=utf-8',
    '.md': 'text/markdown; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.csv': 'text/csv; charset=utf-8',
    '.txt': 'text/plain; charset=utf-8',
  }

  /* ============================ 交易复盘：标的 K 线（宿主侧 md_tools 桥） ============================
     `trades.json` 里有价、有量、有时间，**缺的是标的 K 线本身**。K 线走现成命令：
       md_tools crypto query --symbol BTCUSDT --freq 4h --start 2022-01-01 --end 2022-02-01 --out <temp.csv>
     DSH 插件跑在宿主 Node 上 ⇒ 直接 spawn，不需要走容器桥（容器里没有 md_tools 是有意如此）。
     只读：临时 CSV 落在系统 temp、读完即删；**绝不写 `报告\回测`、不碰容器与 8787**。
     fail-closed：二进制缺失 / 执行失败 / 空区间一律给明确错误码，前端如实报「缺 K 线」，不画假蜡烛。 */

  const KLINE_FREQ_MS = {
    '1m': 60_000,
    '5m': 300_000,
    '15m': 900_000,
    '30m': 1_800_000,
    '1h': 3_600_000,
    '4h': 14_400_000,
    '1d': 86_400_000,
  }
  const KLINE_MAX_BARS = 1500
  const KLINE_TTL_MS = 10 * 60 * 1000
  const KLINE_CACHE_MAX = 60
  const KLINE_CONCURRENCY = 2
  const klineCache = new Map()
  const klineInflight = new Map()

  /** `YYYY-MM-DD` → UTC 起的 epoch ms（不做本地时区换算）。 */
  const parseDateOnly = (text) => {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(text ?? '').trim())
    if (m === null) return null
    const ms = Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
    return Number.isFinite(ms) ? ms : null
  }

  /** md_tools 可执行文件：环境变量 > 仓内 release（Windows 优先 .exe）。找不到返回 null，不猜。 */
  const findMdTools = () => {
    const candidates = []
    const explicit = String(process.env.ADATA_CONSOLE_MD_TOOLS ?? '').trim()
    if (explicit !== '') candidates.push(path.resolve(explicit))
    const dir = path.join(repoRoot, 'scripts', 'md_tools', 'target', 'release')
    candidates.push(path.join(dir, process.platform === 'win32' ? 'md_tools.exe' : 'md_tools'))
    candidates.push(path.join(dir, 'md_tools.exe'))
    candidates.push(path.join(dir, 'md_tools'))
    for (const file of candidates) {
      try {
        if (existsSync(file)) return file
      } catch {
        /* 没有权限之类的读不到 —— 继续试下一个 */
      }
    }
    return null
  }

  /**
   * md_tools crypto query 的 CSV → `[{t,o,h,l,c,v}]`。
   * 列名按实测：symbol,freq,ts,open,high,low,close,volume,quote_volume,trades,...
   * 非法行跳过（不补 0、不插值）—— 画出来的每根蜡烛都必须有源数据。
   */
  const parseKlineCsv = (text) => {
    const lines = String(text ?? '').split(/\r?\n/).filter((row) => row.trim() !== '')
    if (lines.length < 2) return []
    const header = lines[0].split(',').map((cell) => cell.trim().toLowerCase())
    const pick = (names) => {
      for (const name of names) {
        const at = header.indexOf(name)
        if (at >= 0) return at
      }
      return -1
    }
    const iTs = pick(['ts', 'time', 'date'])
    const iO = pick(['open'])
    const iH = pick(['high'])
    const iL = pick(['low'])
    const iC = pick(['close'])
    const iV = pick(['volume'])
    if (iTs < 0 || iO < 0 || iH < 0 || iL < 0 || iC < 0) return []
    const out = []
    for (let i = 1; i < lines.length; i += 1) {
      const cells = lines[i].split(',')
      const t = String(cells[iTs] ?? '').trim()
      const o = Number(cells[iO])
      const h = Number(cells[iH])
      const l = Number(cells[iL])
      const c = Number(cells[iC])
      if (t.length < 10 || !Number.isFinite(o) || !Number.isFinite(h) || !Number.isFinite(l) || !Number.isFinite(c)) continue
      const v = iV >= 0 ? Number(cells[iV]) : Number.NaN
      out.push({ t, o, h, l, c, v: Number.isFinite(v) ? v : null })
    }
    return out
  }

  /* md_tools 并发上限：连点「周期切换」不能把机器拖死（每台北 2 个查询并行）。 */
  let klineRunning = 0
  const klineWaiters = []
  const klineAcquire = () => new Promise((resolve) => {
    if (klineRunning < KLINE_CONCURRENCY) {
      klineRunning += 1
      resolve()
    } else {
      klineWaiters.push(resolve)
    }
  })
  const klineRelease = () => {
    const next = klineWaiters.shift()
    if (next !== undefined) next()
    else klineRunning -= 1
  }

  /** 跑一个子进程并收 stdout/stderr/rc（带超时；不抛，交给调用方判）。 */
  const runChild = (bin, args, timeoutMs) => new Promise((resolve) => {
    const out = { rc: -1, stdout: '', stderr: '', timedOut: false }
    let settled = false
    const finish = (extra) => {
      if (settled) return
      settled = true
      resolve({ ...out, ...extra })
    }
    let child
    try {
      child = spawn(bin, args, { windowsHide: true })
    } catch (error) {
      finish({ error: String(error && error.message ? error.message : error) })
      return
    }
    const timer = setTimeout(() => {
      out.timedOut = true
      try {
        child.kill()
      } catch {
        /* 已经退出 */
      }
    }, timeoutMs)
    child.stdout?.on('data', (chunk) => { out.stdout += String(chunk) })
    child.stderr?.on('data', (chunk) => { out.stderr += String(chunk) })
    child.on('error', (error) => {
      clearTimeout(timer)
      finish({ error: String(error && error.message ? error.message : error) })
    })
    child.on('close', (code) => {
      clearTimeout(timer)
      out.rc = Number.isInteger(code) ? code : -1
      finish({})
    })
  })

  /**
   * 取一段 K 线（带缓存 + 同参数去重 + 并发闸）。
   * 抛出的 error 带 `code`（md_tools_missing / md_tools_timeout / md_tools_failed / symbol_not_found / empty_range）。
   */
  const klineFetch = (symbol, freq, start, end, command) => {
    const key = [symbol, freq, start, end].join('|')
    const pending = klineInflight.get(key)
    if (pending !== undefined) return pending
    const task = (async () => {
      const bin = findMdTools()
      if (bin === null) {
        const error = new Error('宿主上没有 md_tools（找不到 scripts\\md_tools\\target\\release\\md_tools[.exe]）⇒ K 线取不到。生成命令：' + command)
        error.code = 'md_tools_missing'
        throw error
      }
      await klineAcquire()
      let tmpDir = null
      try {
        tmpDir = mkdtempSync(path.join(os.tmpdir(), 'adata-kline-'))
        const outFile = path.join(tmpDir, 'kline.csv')
        const args = ['crypto', 'query', '--symbol', symbol, '--freq', freq, '--start', start, '--end', end, '--out', outFile]
        const result = await runChild(bin, args, 60_000)
        if (result.timedOut) {
          const error = new Error('md_tools 60s 未返回：' + command)
          error.code = 'md_tools_timeout'
          throw error
        }
        if (result.rc !== 0) {
          const detail = String(result.stderr || result.stdout || result.error || '').trim().slice(0, 500)
          const error = new Error('md_tools rc=' + result.rc + (detail === '' ? '' : '：' + detail))
          error.code = /symbol/i.test(detail) && /(not\s*found|no\s*data|unknown|不存在)/i.test(detail) ? 'symbol_not_found' : 'md_tools_failed'
          throw error
        }
        if (!existsSync(outFile)) {
          const error = new Error('md_tools 返回成功但没产出文件（' + outFile + '）')
          error.code = 'md_tools_failed'
          throw error
        }
        const bars = parseKlineCsv(readFileSync(outFile, 'utf8'))
        /* md_tools 的读数一般打在 stderr（rc=0）：「AAAABBB kline 4h：0 行，-- ~ --」 */
        const said = [String(result.stdout ?? ''), String(result.stderr ?? '')]
          .join('\n').trim().split(/\r?\n/).filter((row) => row !== '').pop() ?? ''
        if (bars.length === 0) {
          const looksEmpty = /0\s*行/.test(said)
          const error = new Error('这个区间没有 K 线：' + symbol + ' ' + freq + ' ' + start + '~' + end
            + (looksEmpty ? '（md_tools 返回 0 行 —— 标的可能不存在，或该周期在这个区间没有数据）' : '')
            + (said === '' ? '' : '；md_tools 原话：' + said))
          error.code = 'empty_range'
          error.symbolSuspected = looksEmpty
          throw error
        }
        return {
          symbol,
          freq,
          start,
          end,
          count: bars.length,
          first: bars[0].t,
          last: bars[bars.length - 1].t,
          bars,
          mdTools: bin,
          mdToolsSay: said,
        }
      } finally {
        klineRelease()
        if (tmpDir !== null) {
          try {
            rmSync(tmpDir, { recursive: true, force: true })
          } catch {
            /* 临时目录删不掉不影响结果 */
          }
        }
      }
    })()
    klineInflight.set(key, task)
    return task.finally(() => { klineInflight.delete(key) })
  }

  const routeHandler = async (req, res) => {
    const url = new URL(req.url ?? '/', 'http://127.0.0.1')
    const p = url.pathname
    try {
      if (p === '/adata-console' || p === '/adata-console/') {
        if (!pageAllowed(req)) {
          const status = ctx.connection.requestRejection(req) || 401
          return send(res, status, 'text/plain; charset=utf-8', 'dsh web authentication required; 请在已登录的 DSH 页面里打开本页\n')
        }
        ensureFresh()
        return send(res, 200, 'text/html; charset=utf-8', renderFallbackHtml())
      }

      if (!p.startsWith('/adata-console/api/')) {
        return send(res, 404, 'text/plain; charset=utf-8', 'not found\n')
      }
      if (!apiAllowed(req)) return sendJson(res, 401, { schema: 1, ok: false, error: 'unauthorized' })

      const action = p.slice('/adata-console/api/'.length)
      ensureFresh()

      if (action === 'page.html') {
        // 与浏览器降级页**同一个渲染函数**的输出，供 CLI/审计存档（同用户令牌）。
        return send(res, 200, 'text/html; charset=utf-8', renderFallbackHtml())
      }

      if (action === 'status') {
        return sendJson(res, 200, {
          schema: 1,
          ok: true,
          roots: { report: reportRoot, canvas: canvasRoot },
          index: {
            builtAt: index?.builtAt ?? null,
            ageMs: indexAgeMs(),
            strategyCount: index?.strategyCount ?? 0,
            runCount: index?.runCount ?? 0,
            skipped: index?.skipped ?? null,
            buildMs: index?.buildMs ?? null,
            file: indexFile,
          },
          progress: { ...progress },
          hasIndex: index !== null,
        })
      }

      if (action === 'strategies') {
        if (index === null) {
          return sendJson(res, 200, { schema: 1, ok: true, ready: false, progress: { ...progress }, strategies: [] })
        }
        const q = (url.searchParams.get('q') ?? '').trim().toLowerCase()
        const sort = url.searchParams.get('sort') ?? 'active'
        const limit = Math.min(1000, Math.max(1, Number(url.searchParams.get('limit') ?? 400) || 400))
        let rows = strategySummaries()
        if (q !== '') {
          rows = rows.filter((row) => row.name.toLowerCase().includes(q))
        }
        const cmp = {
          active: (a, b) => b.lastWhenMs - a.lastWhenMs || (a.name < b.name ? -1 : 1),
          name: (a, b) => (a.name < b.name ? -1 : 1),
          runs: (a, b) => b.runs - a.runs || (a.name < b.name ? -1 : 1),
          return: (a, b) => (b.latest?.total_return ?? -Infinity) - (a.latest?.total_return ?? -Infinity),
          sharpe: (a, b) => (b.latest?.sharpe ?? -Infinity) - (a.latest?.sharpe ?? -Infinity),
        }[sort] ?? null
        if (cmp !== null) rows = rows.slice().sort(cmp)
        return sendJson(res, 200, {
          schema: 1,
          ok: true,
          ready: true,
          builtAt: index.builtAt,
          total: rows.length,
          limit,
          strategies: rows.slice(0, limit),
          counts: {
            strategies: index.strategyCount,
            runs: index.runCount,
            shown: Math.min(rows.length, limit),
            metricsBad: index.strategies.reduce((n, s) => n + s.runs.filter((r) => r.metricsState !== 'ok').length, 0),
          },
        })
      }

      if (action === 'versions') {
        const strategyName = url.searchParams.get('strategy') ?? ''
        if (strategyName === '') return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: '缺少 strategy 参数' })
        if (index === null) return sendJson(res, 200, { schema: 1, ok: true, ready: false, progress: { ...progress } })
        const payload = versionsOf(strategyName)
        if (payload === null) return sendJson(res, 404, { schema: 1, ok: false, error: 'no_strategy', message: '策略不存在: ' + strategyName })
        return sendJson(res, 200, { schema: 1, ok: true, ready: true, ...payload })
      }

      if (action === 'run') {
        const strategyName = url.searchParams.get('strategy') ?? ''
        const runName = url.searchParams.get('run') ?? ''
        if (strategyName === '') return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: '缺少 strategy 参数' })
        if (index === null) return sendJson(res, 200, { schema: 1, ok: true, ready: false, progress: { ...progress } })
        const entry = index.strategies.find((s) => s.name === strategyName)
        if (entry === undefined) return sendJson(res, 404, { schema: 1, ok: false, error: 'no_strategy', message: '策略不存在: ' + strategyName })
        const resolvedRun = runName === '' ? (entry.runs[0]?.run ?? '') : runName
        const detail = loadRunDetail(strategyName, resolvedRun)
        if (detail.error !== undefined) return sendJson(res, detail.error.status, { schema: 1, ok: false, error: detail.error.code, message: detail.error.message })
        return sendJson(res, 200, { schema: 1, ok: true, ready: true, ...detail })
      }

      if (action === 'compare') {
        const strategyName = url.searchParams.get('strategy') ?? ''
        const runA = url.searchParams.get('a') ?? ''
        const runB = url.searchParams.get('b') ?? ''
        if (strategyName === '' || runA === '' || runB === '') {
          return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: 'compare 需要 strategy + a + b 三个参数' })
        }
        if (index === null) return sendJson(res, 200, { schema: 1, ok: true, ready: false, progress: { ...progress } })
        const payload = loadCompare(strategyName, runA, runB)
        if (payload.error !== undefined) {
          return sendJson(res, payload.error.status, {
            schema: 1, ok: false, error: payload.error.code,
            message: payload.error.message, side: payload.error.side,
          })
        }
        return sendJson(res, 200, { schema: 1, ok: true, ready: true, ...payload })
      }

      if (action === 'canvas') {
        return sendJson(res, 200, { schema: 1, ok: true, ...canvasListing() })
      }

      if (action === 'uigraph') {
        // Client 半自证：浏览器模块图里有没有「仪表台」这个 tab 的包（有 = 刷新后能看到入口），
        // 并且**真去取一次浏览器会拿到的那份 bundle**，看里面有没有 tab 注册代码。
        let graph = null
        try {
          graph = ctx.clientModules?.graph?.() ?? null
        } catch (error) {
          log('error', '读取 clientModules.graph() 失败: ' + String(error))
        }
        const entries = Array.isArray(graph?.entries) ? graph.entries : []
        const mineRaw = entries.filter((row) => String(row.id ?? '').includes('adata-console'))
        const mine = mineRaw.map((row) => {
          const entryKeys = Object.keys(row)
          const metaKeys = row.meta === undefined || row.meta === null ? [] : Object.keys(row.meta)
          return {
            id: row.id,
            entryKeys,
            metaKeys,
            clientPath: row.meta?.clientPath ?? null,
            rev: row.rev ?? row.meta?.rev ?? null,
            url: row.url ?? row.meta?.url ?? row.artifact?.url ?? null,
          }
        })
        let served = null
        try {
          const url = mine[0]?.url
          if (typeof url === 'string' && typeof ctx.clientModules?.fetchBundle === 'function') {
            const response = await ctx.clientModules.fetchBundle({ method: 'GET', url })
            const body = response.status === 200 ? Buffer.from(await response.arrayBuffer()).toString('utf8') : ''
            served = {
              url,
              status: response.status,
              bytes: body.length,
              hasConversationView: body.includes('conversation.view'),
              hasAdataConsoleId: body.includes('adata-console'),
              hasLabel: body.includes('仪表台'),
              // 末轮改动才加的标记：用于确认「服务端给浏览器的就是当前磁盘上的代码」
              hasLateEditDrawdownFmt: body.includes('fmtDrawdown'),
              hasLateEditCanvasAttr: body.includes('data-canvas-file'),
              hasCompareUi: body.includes('data-compare-version') && body.includes('compare-equity'),
            }
          }
        } catch (error) {
          served = { error: String(error && error.message ? error.message : error) }
        }
        return sendJson(res, 200, {
          schema: 1,
          ok: true,
          graphAvailable: graph !== null,
          graphRev: graph?.rev ?? null,
          entryCount: entries.length,
          adataConsole: mine,
          servedBundle: served,
          tab: { slot: 'conversation.view', id: 'adata-console', order: 20, label: '仪表台' },
        })
      }

      if (action === 'raw') {
        const target = url.searchParams.get('path') ?? ''
        if (target === '') return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: '缺少 path 参数' })
        const full = path.resolve(target)
        if (!insideAllowed(full)) {
          return sendJson(res, 403, { schema: 1, ok: false, error: 'path_outside_allowed_roots', message: '只允许读取 报告\\回测 与 报告\\仪表台 下的文件' })
        }
        if (!existsSync(full)) return sendJson(res, 404, { schema: 1, ok: false, error: 'no_file', message: '文件不存在: ' + full })
        let buf
        try {
          buf = readFileSync(full)
        } catch (error) {
          return sendJson(res, 500, { schema: 1, ok: false, error: 'read_failed', message: String(error) })
        }
        const type = CONTENT_TYPES[path.extname(full).toLowerCase()] ?? 'application/octet-stream'
        return send(res, 200, type, buf, { 'content-security-policy': "default-src 'none'; style-src 'unsafe-inline'" })
      }

      /* ---- 策略家族精确分类覆盖表（Javes 产出；读不到 ⇒ found:false，前端自动聚类兜底） ----
         这是「只读一个外部 JSON」的最小读取机制：不硬编码任何分组，换表不用改代码。 */
      if (action === 'groups') {
        const candidates = []
        const explicit = String(process.env.ADATA_CONSOLE_GROUP_OVERRIDES ?? '').trim()
        if (explicit !== '') candidates.push(path.resolve(explicit))
        candidates.push(path.join(repoRoot, '工作区', '策略家族分类_20261203', 'group_overrides.json'))
        if (typeof stateDir === 'string' && stateDir !== '') candidates.push(path.join(stateDir, 'group_overrides.json'))
        const tried = []
        for (const file of candidates) {
          tried.push(file)
          if (!existsSync(file)) continue
          try {
            const doc = readJsonUtf8(file)
            const raw = doc !== null && typeof doc === 'object' && doc.overrides !== undefined && doc.overrides !== null
              && typeof doc.overrides === 'object'
              ? doc.overrides
              : (doc !== null && typeof doc === 'object' ? doc : {})
            const overrides = {}
            for (const [key, value] of Object.entries(raw)) {
              if (typeof value === 'string' && value !== '') overrides[key] = value
            }
            return sendJson(res, 200, {
              schema: 1,
              ok: true,
              found: true,
              path: file,
              source: (doc !== null && typeof doc === 'object' && doc.source) ? String(doc.source) : 'group_overrides.json',
              generatedAt: (doc !== null && typeof doc === 'object' && doc.generated_at) ? String(doc.generated_at) : null,
              count: Object.keys(overrides).length,
              overrides,
            })
          } catch (error) {
            return sendJson(res, 200, {
              schema: 1,
              ok: false,
              found: true,
              path: file,
              error: 'parse_failed',
              message: 'group_overrides.json 解析失败：' + String(error),
              count: 0,
              overrides: {},
            })
          }
        }
        return sendJson(res, 200, {
          schema: 1,
          ok: true,
          found: false,
          tried,
          count: 0,
          overrides: {},
          source: 'auto（没有覆盖表，用自动聚类）',
        })
      }

      /* ---- 可叠加的「标的序列」（老板 2026-12-03：BTC/ETH 等同时段）----
         数据源 = 预生成好的日线 CSV（报告\仪表台\基准\*.csv），一次生成、运行期零依赖：
           报告\仪表台\基准\BTCUSDT_1d.csv
           生成：md_tools crypto query --symbol BTCUSDT --freq 1d --start 2022-01-01 --end 2026-12-31
                 --out 报告\仪表台\基准\BTCUSDT_1d.csv
         前端按权益曲线日期轴前值填充 + 归一到 1；本路由只给**目录清单**（不读全量、不换算）。 */
      if (action === 'benchmarks') {
        const dir = path.join(path.dirname(canvasRoot), '基准')
        const out = { schema: 1, ok: true, dir, exists: existsSync(dir), items: [] }
        if (out.exists) {
          let names = []
          try {
            names = readdirSync(dir).filter((name) => name.toLowerCase().endsWith('.csv'))
          } catch (error) {
            out.error = '目录读不了: ' + String(error)
            names = []
          }
          names.sort()
          for (const name of names) {
            const full = path.join(dir, name)
            try {
              const stat = statSync(full)
              const text = readFileSync(full, 'utf8')
              const rows = text.split(/\r?\n/).filter((row) => row.trim() !== '')
              const header = (rows[0] ?? '').split(',').map((cell) => cell.trim().toLowerCase())
              const iTs = header.findIndex((cell) => cell === 'ts' || cell === 'date' || cell === 'time')
              const iClose = header.findIndex((cell) => cell === 'close' || cell === 'value' || cell === 'price' || cell === 'equity')
              const firstRow = (rows[1] ?? '').split(',')
              const lastRow = (rows[rows.length - 1] ?? '').split(',')
              out.items.push({
                name,
                label: name.replace(/\.csv$/i, ''),
                path: full,
                bytes: stat.size,
                rows: Math.max(0, rows.length - 1),
                usable: iTs >= 0 && iClose >= 0,
                first: iTs >= 0 ? String(firstRow[iTs] ?? '').slice(0, 10) : null,
                last: iTs >= 0 ? String(lastRow[iTs] ?? '').slice(0, 10) : null,
              })
            } catch (error) {
              out.items.push({ name, label: name, path: full, usable: false, error: String(error) })
            }
          }
        }
        return sendJson(res, 200, out)
      }

      /* ---- 交易复盘：单笔成交弹窗要的标的 K 线（老板 2026-12-04）----
         GET /adata-console/api/kline?symbol=BTCUSDT&freq=4h&start=2022-01-01&end=2022-02-01
         错误码：bad_args / bad_freq / range_too_large / md_tools_missing / md_tools_timeout /
                 md_tools_failed / symbol_not_found / empty_range —— 前端逐条翻成人话，
                 **取不到就是取不到，绝不画假蜡烛**。 */
      if (action === 'kline') {
        const symbol = String(url.searchParams.get('symbol') ?? '').trim().toUpperCase()
        const freq = String(url.searchParams.get('freq') ?? '').trim().toLowerCase()
        const start = String(url.searchParams.get('start') ?? '').trim()
        const end = String(url.searchParams.get('end') ?? '').trim()
        const rawLimit = Number(url.searchParams.get('limit') ?? KLINE_MAX_BARS)
        const limit = Math.min(KLINE_MAX_BARS, Math.max(1, Number.isFinite(rawLimit) && rawLimit > 0 ? Math.floor(rawLimit) : KLINE_MAX_BARS))
        if (!/^[A-Z0-9]{2,24}$/.test(symbol)) {
          return sendJson(res, 400, {
            schema: 1, ok: false, error: 'bad_args',
            message: 'symbol 不合法（大写字母/数字，2~24 位）：' + JSON.stringify(symbol),
          })
        }
        if (!Object.prototype.hasOwnProperty.call(KLINE_FREQ_MS, freq)) {
          return sendJson(res, 400, {
            schema: 1, ok: false, error: 'bad_freq',
            message: 'freq 只支持 ' + Object.keys(KLINE_FREQ_MS).join(' / ') + '（收到 ' + JSON.stringify(freq) + '）',
          })
        }
        const startMs = parseDateOnly(start)
        const endMs = parseDateOnly(end)
        if (startMs === null || endMs === null) {
          return sendJson(res, 400, {
            schema: 1, ok: false, error: 'bad_args',
            message: 'start/end 必须是 YYYY-MM-DD（收到 ' + JSON.stringify(start) + ' / ' + JSON.stringify(end) + '）',
          })
        }
        if (startMs > endMs) {
          return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: 'start 不能晚于 end' })
        }
        const expected = Math.ceil((endMs - startMs) / KLINE_FREQ_MS[freq]) + 1
        if (expected > limit) {
          return sendJson(res, 400, {
            schema: 1, ok: false, error: 'range_too_large',
            message: '区间约 ' + expected + ' 根，超过 limit=' + limit + '（逐笔窗口只需成交前后各若干根）',
          })
        }
        const command = 'md_tools crypto query --symbol ' + symbol + ' --freq ' + freq
          + ' --start ' + start + ' --end ' + end + ' --out <temp.csv>'
        const cacheKey = [symbol, freq, start, end].join('|')
        const cached = klineCache.get(cacheKey)
        if (cached !== undefined && nowMs() - cached.at < KLINE_TTL_MS) {
          return sendJson(res, 200, { schema: 1, ok: true, cached: true, command, ...cached.payload })
        }
        try {
          const payload = await klineFetch(symbol, freq, start, end, command)
          if (klineCache.size >= KLINE_CACHE_MAX) {
            let oldestKey = null
            let oldestAt = Infinity
            for (const [key, value] of klineCache) {
              if (value.at < oldestAt) {
                oldestAt = value.at
                oldestKey = key
              }
            }
            if (oldestKey !== null) klineCache.delete(oldestKey)
          }
          klineCache.set(cacheKey, { at: nowMs(), payload })
          return sendJson(res, 200, { schema: 1, ok: true, cached: false, command, ...payload })
        } catch (error) {
          const code = typeof error?.code === 'string' ? error.code : 'md_tools_failed'
          const status = code === 'md_tools_missing' ? 503 : (code === 'empty_range' ? 200 : 502)
          return sendJson(res, status, {
            schema: 1,
            ok: false,
            error: code,
            message: String(error && error.message ? error.message : error),
            symbolSuspected: Boolean(error && error.symbolSuspected),
            command,
            symbol,
            freq,
            start,
            end,
            bars: [],
            count: 0,
          })
        }
      }

      /* ---- P1-2：数据健康（GET 纯读缓存，POST 才采集）---- */

      if (action === 'health') {
        const ageMs = healthState.cachedAtMs === null ? null : nowMs() - healthState.cachedAtMs
        return sendJson(res, 200, {
          schema: 1,
          ok: true,
          ready: healthState.data !== null,
          running: healthState.running,
          startedAt: healthState.startedAt,
          cachedAt: healthState.cachedAtMs === null ? null : isoLocal(healthState.cachedAtMs),
          ageMs,
          ttlMs: HEALTH_TTL_MS,
          lastMs: healthState.lastMs,
          error: healthState.lastError,
          source: healthState.source,
          data: healthState.data,
        })
      }

      if (action === 'health/refresh') {
        if (req.method !== 'POST') return sendJson(res, 405, { schema: 1, ok: false, error: 'method_not_allowed', message: 'health/refresh 只接受 POST' })
        const started = await collectHealth()
        return sendJson(res, 200, { schema: 1, ok: true, ...started, running: healthState.running })
      }

      /* ---- P1-2：门禁（域清单只读缓存；运行只接受显式 POST）---- */

      if (action === 'gate/domains') {
        return sendJson(res, 200, {
          schema: 1,
          ok: true,
          ready: gateDomainsState.data !== null,
          running: gateDomainsState.running,
          cachedAt: gateDomainsState.cachedAtMs === null ? null : isoLocal(gateDomainsState.cachedAtMs),
          ageMs: gateDomainsState.cachedAtMs === null ? null : nowMs() - gateDomainsState.cachedAtMs,
          ttlMs: GATE_DOMAINS_TTL_MS,
          error: gateDomainsState.lastError,
          data: gateDomainsState.data,
        })
      }

      if (action === 'gate/domains/refresh') {
        if (req.method !== 'POST') return sendJson(res, 405, { schema: 1, ok: false, error: 'method_not_allowed', message: 'gate/domains/refresh 只接受 POST' })
        const started = await collectGateDomains()
        return sendJson(res, 200, { schema: 1, ok: true, ...started, running: gateDomainsState.running })
      }

      if (action === 'gate/state') {
        return sendJson(res, 200, {
          schema: 1,
          ok: true,
          running: gateState.running,
          startedAt: gateState.startedAt,
          elapsedMs: gateState.startedAt === null ? null : nowMs() - gateState.startedAt,
          args: gateState.args,
          last: gateState.last,
        })
      }

      if (action === 'gate/run') {
        if (req.method !== 'POST') return sendJson(res, 405, { schema: 1, ok: false, error: 'method_not_allowed', message: 'gate/run 只接受 POST' })
        const body = await readJsonBody(req)
        if (body === null) return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_body', message: 'body 必须是 JSON' })
        const result = runGate(body)
        if (result.ok !== true) {
          const status = result.error === 'busy' ? 409 : 400
          return sendJson(res, status, { schema: 1, ...result })
        }
        return sendJson(res, 200, { schema: 1, ...result })
      }

      /* ---- P1-2：实盘（只读；信号=建议 / 持仓=事实 / 不自动下单）---- */

      if (action === 'live') {
        const data = await liveOverview()
        return sendJson(res, 200, {
          schema: 1,
          ok: true,
          note: '信号=建议 · 持仓=事实 · 不自动下单（本页只读，无下单/改台账入口）',
          ttlMs: LIVE_TTL_MS,
          ...data,
        })
      }

      if (action === 'live/report') {
        const strategyName = (url.searchParams.get('strategy') ?? '').trim()
        const date = (url.searchParams.get('date') ?? '').trim()
        if (strategyName === '' || date === '') {
          return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: 'live/report 需要 strategy + date' })
        }
        /* 台账 logs 的 date 是 `2026-10-13` 形态，CLI 要 `20261013` ⇒ 统一归一（两种都收） */
        const compact = date.replace(/-/g, '')
        if (!/^\d{8}$/.test(compact)) return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: 'date 必须是 YYYYMMDD 或 YYYY-MM-DD' })
        const report = await liveReport(strategyName, compact)
        return sendJson(res, 200, { schema: 1, ok: true, ttlMs: LIVE_REPORT_TTL_MS, ...report })
      }

      /* ---- P3：本机信号监测（GET 只读缓存/落盘；启动·停止·跑一轮只接受 POST）---- */

      if (action === 'monitor/virtual') {
        const market = normalizeMarket(url.searchParams.get('market'))
        if (market === null) return sendJson(res, 200, { schema: 1, ok: false, error: 'bad_market', message: 'market 必须是 crypto | ashare | fut' })
        const slug = String(url.searchParams.get('slug') ?? '')
        const paths = monitorPaths(market, slug)
        const virtual = readVirtualReadout(paths.root)
        return sendJson(res, 200, {
          schema: 1,
          ok: virtual !== null,
          market,
          slug,
          root: paths.root,
          virtual,
          message: virtual === null ? '该实例没有虚拟账本（<root>/virtual/readout.json 不存在）' : null,
        })
      }

      if (action === 'monitor/status') {
        const market = normalizeMarket(url.searchParams.get('market') ?? 'crypto')
        if (market === null) {
          return sendJson(res, 400, {
            schema: 1, ok: false, error: 'bad_args',
            message: 'market 必须是 crypto | ashare | fut',
          })
        }
        const limit = Math.min(200, Math.max(1, Number(url.searchParams.get('limit') ?? 50) || 50))
        const slug = String(url.searchParams.get('slug') ?? '').trim()
        return sendJson(res, 200, { schema: 1, ok: true, ...monitorStatus(market, slug, limit) })
      }

      /* 多策略总览：一次拿全部实例的摘要（不含整轮记录），页面 10s 轮询只调这一个 */
      if (action === 'monitor/runs') {
        const market = normalizeMarket(url.searchParams.get('market') ?? 'crypto')
        if (market === null) {
          return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: 'market 必须是 crypto | ashare | fut' })
        }
        return sendJson(res, 200, { schema: 1, ok: true, ...listMonitorRuns(market) })
      }

      if (action === 'monitor/strategies') {
        const market = normalizeMarket(url.searchParams.get('market') ?? 'crypto')
        if (market === null) {
          return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: 'market 必须是 crypto | ashare | fut' })
        }
        return sendJson(res, 200, { schema: 1, ok: true, ...monitorStrategies(market) })
      }

      /* 新建监测实例的**默认参数**：该策略最近一次回测的 run.json.params（可追溯，不猜）。
         前端用它把 signal_path 等填进输入框并标来源；取不到就 found:false + hint，让用户别点了启动才发现。 */
      if (action === 'monitor/params') {
        const market = normalizeMarket(url.searchParams.get('market') ?? 'crypto')
        if (market === null) {
          return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: 'market 必须是 crypto | ashare | fut' })
        }
        const strategy = String(url.searchParams.get('strategy') ?? '').trim()
        if (strategy === '') {
          return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: 'monitor/params 需要 strategy' })
        }
        return sendJson(res, 200, { schema: 1, ok: true, ...monitorParams(market, strategy) })
      }

      if (action === 'monitor/start') {
        if (req.method !== 'POST') return sendJson(res, 405, { schema: 1, ok: false, error: 'method_not_allowed', message: 'monitor/start 只接受 POST' })
        const body = await readJsonBody(req)
        if (body === null) return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_body', message: 'body 必须是 JSON' })
        const market = normalizeMarket(body.market ?? 'crypto')
        if (market === null) return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: 'market 必须是 crypto | ashare | fut' })
        const result = await startMonitor(market, body)
        return sendJson(res, result.ok ? 200 : (result.error === 'busy' ? 409 : 400), { schema: 1, ...result })
      }

      if (action === 'monitor/stop') {
        if (req.method !== 'POST') return sendJson(res, 405, { schema: 1, ok: false, error: 'method_not_allowed', message: 'monitor/stop 只接受 POST' })
        const body = await readJsonBody(req)
        const market = normalizeMarket(body?.market ?? 'crypto')
        if (market === null) return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: 'market 必须是 crypto | ashare | fut' })
        const result = await stopMonitor(market, body)
        return sendJson(res, 200, { schema: 1, ...result })
      }

      if (action === 'monitor/once') {
        if (req.method !== 'POST') return sendJson(res, 405, { schema: 1, ok: false, error: 'method_not_allowed', message: 'monitor/once 只接受 POST' })
        const body = await readJsonBody(req)
        if (body === null) return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_body', message: 'body 必须是 JSON' })
        const market = normalizeMarket(body.market ?? 'crypto')
        if (market === null) return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: 'market 必须是 crypto | ashare | fut' })
        const result = await monitorOnce(market, body)
        return sendJson(res, result.ok ? 200 : (result.error === 'bad_args' ? 400 : 200), { schema: 1, ...result })
      }

      /* 删除已停止的实例（不想要了 → 连目录一起删，别一直挂在列表里） */
      if (action === 'monitor/remove') {
        if (req.method !== 'POST') return sendJson(res, 405, { schema: 1, ok: false, error: 'method_not_allowed', message: 'monitor/remove 只接受 POST' })
        const body = await readJsonBody(req)
        if (body === null) return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_body', message: 'body 必须是 JSON' })
        const market = normalizeMarket(body.market ?? 'crypto')
        if (market === null) return sendJson(res, 400, { schema: 1, ok: false, error: 'bad_args', message: 'market 必须是 crypto | ashare | fut' })
        const result = removeMonitor(market, body)
        return sendJson(res, result.ok ? 200 : (result.error === 'busy' ? 409 : 400), { schema: 1, ...result })
      }

      if (action === 'reindex') {
        if (req.method !== 'POST') return sendJson(res, 405, { schema: 1, ok: false, error: 'method_not_allowed', message: 'reindex 只接受 POST' })
        const started = !progress.building
        if (started) void buildIndex()
        return sendJson(res, 200, { schema: 1, ok: true, started, progress: { ...progress } })
      }

      return sendJson(res, 404, { schema: 1, ok: false, error: 'unknown_action', message: '未知接口: ' + action })
    } catch (error) {
      log('error', '路由异常: ' + String(error && error.stack ? error.stack : error))
      try {
        sendJson(res, 500, { schema: 1, ok: false, error: 'internal', message: String(error && error.message ? error.message : error) })
      } catch {
        /* 响应已发出 */
      }
    }
  }

  /* ------------------------------------------------- 降级页（人读视图） */

  /**
   * 服务端渲染的策略清单（非 GUI 场景/CLI 审计用）。
   * 硬性约定「非交互可降级」：没有 GUI 也要能看数。
   */
  function renderFallbackHtml() {
    const rows = strategySummaries()
      .slice()
      .sort((a, b) => b.lastWhenMs - a.lastWhenMs)
      .slice(0, 60)
    const fmtPct = (v) => (v === null || v === undefined ? '—' : (v >= 0 ? '+' : '') + (v * 100).toFixed(2) + '%')
    // perf.max_drawdown 存正幅值（与 CLI 一致），人读按惯例加负号
    const fmtDd = (v) => (v === null || v === undefined ? '—' : '-' + Math.abs(v * 100).toFixed(2) + '%')
    const fmtNum = (v, d = 4) => (v === null || v === undefined ? '—' : Number(v).toFixed(d))
    const body = rows.map((row) => {
      const bad = row.latest !== null && row.latest.metricsState !== 'ok'
      const cells = [
        `<td class="name">${esc(row.name)}</td>`,
        `<td class="num">${row.runs}</td>`,
        `<td class="when">${esc(row.lastWhen ?? '—')}</td>`,
        `<td class="num">${bad ? '<span class="bad">未验证</span>' : fmtPct(row.latest?.total_return)}</td>`,
        `<td class="num">${bad ? '—' : fmtPct(row.latest?.annualized)}</td>`,
        `<td class="num">${bad ? '—' : fmtDd(row.latest?.max_drawdown)}</td>`,
        `<td class="num">${bad ? '—' : fmtNum(row.latest?.sharpe)}</td>`,
        `<td class="num">${bad ? '—' : String(row.latest?.trades ?? '—')}</td>`,
      ]
      return '<tr>' + cells.join('') + '</tr>'
    }).join('\n')
    const status = index === null
      ? `<p class="warn">索引正在建立：${progress.done}/${progress.total}（阶段 ${esc(progress.phase)}）—— 请稍后刷新</p>`
      : `<p class="meta">索引建于 ${esc(index.builtAt)}　·　${index.strategyCount} 策略 / ${index.runCount} run　·　
         <a href="/adata-console/api/status">/api/status</a>　·　
         <a href="/adata-console/api/strategies">/api/strategies</a>　·　
         <a href="/adata-console/api/canvas">/api/canvas</a></p>`
    return `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>A-data 仪表台 · 策略研发（降级页）</title>
<style>
  :root { color-scheme: light dark; }
  body { font: 13px/1.5 -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif; margin: 24px; color: #1f2328; background: #fff; }
  @media (prefers-color-scheme: dark) { body { color: #e6edf3; background: #0d1117; } th { background: #161b22 !important; } tr:nth-child(even) td { background: #11161d; } a { color: #6cb6ff; } }
  h1 { font-size: 17px; margin: 0 0 4px; }
  .meta, .warn { color: #666; margin: 0 0 12px; }
  .warn { color: #b26a00; }
  table { border-collapse: collapse; width: 100%; max-width: 1100px; }
  th, td { border-bottom: 1px solid #d0d7de; padding: 4px 8px; text-align: left; white-space: nowrap; }
  th { background: #f6f8fa; font-weight: 600; }
  td.num { text-align: right; font-variant-numeric: tabular-nums; }
  td.name { font-family: ui-monospace, Consolas, monospace; }
  td.when { font-variant-numeric: tabular-nums; }
  .bad { color: #cf222e; font-weight: 600; }
  .note { color: #666; margin-top: 14px; max-width: 1100px; }
</style></head>
<body>
<h1>A-data 仪表台 · 策略研发</h1>
${status}
<table>
<thead><tr><th>策略</th><th>run 数</th><th>最新 run</th><th>总收益</th><th>年化</th><th>回撤</th><th>夏普</th><th>成交</th></tr></thead>
<tbody>
${body}
</tbody></table>
<p class="note">这是**降级页**（无 GUI 时人读 / CLI 审计用），只列最近活跃的 60 个策略。
完整三栏界面（策略清单 / 版本链 / 回测详情+图表 / 画布）在 DSH 会话顶部「仪表台」tab 里。
数值与 <code>python -m strategy runs list &lt;策略&gt; --json</code> 同源（metrics.json 的 perf 原值）。</p>
</body></html>`
  }

  /* ------------------------------------------------------------ 生命周期 */

  loadIndexFromDisk()
  if (index === null) void buildIndex()

  ctx.effect(() => ctx.webServer.register({
    kind: 'prefix',
    path: '/adata-console',
    handler: routeHandler,
  }), 'dsh-adata-console: /adata-console route')

  ctx.effect(() => () => {
    log('info', '仪表台 Host 半卸载')
  }, 'dsh-adata-console: dispose')

  /* 宿主重启把监测子进程一起带走 ⇒ 启动时按 status 自动接回（用户主动停的不会被接回） */
  autoResumeMonitors()

  log('info', `仪表台 Host 半启动：root=${reportRoot} canvas=${canvasRoot} state=${stateDir}`)

  return {
    stop() {
      /* 没有常驻定时器；索引构建是一次性的，交给 GC */
    },
    /** 自测脚本用：直接拿内存索引与构建函数。 */
    get index() {
      return index
    },
    buildIndex,
    progress,
    token,
    paths: { reportRoot, canvasRoot, stateDir, indexFile },
  }
}
