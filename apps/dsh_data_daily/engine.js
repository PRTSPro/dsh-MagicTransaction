/**
 * dsh-data-daily — 调度引擎（Host 半，进程内）。
 *
 * 为什么单独一个文件：Cordis 的 ESM 插件模块被 Node 缓存（loader 用裸
 * `import(name)`，不做 cache-busting，见 cordis-plugin-loader/lib/index.js:214-223），
 * 所以 `index.js` 每次激活都用 `./engine.js?v=<ts>` 重新 import 本文件 —— 改完代码
 * 只需「停用→启用」插件，不用重启 DSH 进程（本进程同时承载老板的 GUI 会话）。
 *
 * 本文件负责四件事：
 *   1) 读任务定义（tasks.json，仓内、可版本化、改时间不需要任何系统级授权）；
 *   2) 自己的时间机器：1 秒 tick + 五字段 cron 匹配 + every 秒（`cordis-plugin-timer`
 *      只提供 interval/timeout，没有 cron；DSH 现成的 cron 在 dsh-schedule 里，但它
 *      只做"到点把 prompt 投进会话"，正是老板否掉的那条路）；
 *   3) 到点用 `ctx.subprocess` 直接 spawn 外部可执行文件，收 stdout/stderr/rc
 *      （不用裸 child_process：subprocess seam 给的是 Windows Job 托管的进程范围，
 *      超时可整树终止，输出有界 + spill 全文）；
 *   4) 在既有 Web 载体上注册 `/data-daily`（服务端渲染 HTML + JSON API）——
 *      零前端构建、改完不用刷页面。
 *   5) **在飞记账**（2026-11-11 加，DEF-20261111-07）：每次 attempt 拿到子进程后，先把
 *      `kind=start` 记录追加到 `runs_started.jsonl`、并在 `state.json` 的
 *      `tasks[id].inFlight` 落一份；引擎重启时把「有 start 无 finish」对账成 `interrupted`
 *      **终态**（追加进 `runs.jsonl`），再按任务自己的 `catchUp` / `maxCatchUpMinutes`
 *      决定是否补跑一次（补跑记录带 `catchUpFor` = 被中断的那个槽位）。
 *      为什么：2026-11-10 22:40 `research` **被 DSH 自动升级杀掉进程树**（22:42:25），
 *      旧引擎既没有在飞账本、重启后的补跑判定又因 `lastScheduledAt` 已推进而算出
 *      「漏跑 0 次」⇒ 既没人补跑、也没人知道；⑫ 只能把它误读成「未触发」。
 *
 * 状态落点：$DSH_HOME/storages/data-daily/（state.json / runs.jsonl / runs_started.jsonl /
 * alerts.jsonl / control.token / runs/*.log）。任务定义入仓、运行状态不进仓。
 * 🔴 两个账本的分工（别混读）：
 *   · `runs_started.jsonl` = **启动态**：一次 attempt 一行 `{kind:'start', runId, task, trigger,
 *     startedAt, engineId, enginePid, catchUpFor, logPath}`。**不代表跑完**。
 *   · `runs.jsonl` = **终态**：一次 runTask 结束（或重启对账判为 `interrupted`）后一行，
 *     带 status / exitCode / endedAt / durationMs。⑫ 的「触发」口径以它为准。
 */
import {
  appendFileSync,
  closeSync,
  existsSync,
  mkdirSync,
  openSync,
  readFileSync,
  readSync,
  readdirSync,
  renameSync,
  statSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs'
import { randomBytes, timingSafeEqual } from 'node:crypto'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

/* ------------------------------------------------------------------ 常量 */

/** 调度 tick 间隔；秒级足够（最小 cron 粒度是 1 分钟）。 */
const TICK_MS = 1000
/** cron 每字段取值域（五字段 Vixie：分 时 日 月 周）。 */
const CRON_RANGES = [[0, 59], [0, 23], [1, 31], [1, 12], [0, 7]]
/** 向后搜索下一次 cron 命中的上限（分钟）；超过即视为永不命中。 */
const CRON_SEARCH_MINUTES = 366 * 24 * 60
/** 单次 POST body 上限。 */
const MAX_BODY_BYTES = 64 * 1024
/** 仪表盘每次渲染展示的尾部输出字节数。 */
const TAIL_BYTES = 4000
/** 保留的 run 日志文件条数（runs.jsonl 是审计流水，不裁）。 */
const KEEP_RUN_LOG_FILES = 200

/** 启动态账本文件名（每 attempt 一行 start；终态仍写 runs.jsonl）。 */
const STARTS_LEDGER_NAME = 'runs_started.jsonl'

/** 引擎代码版本 —— 启动日志里打出来，热重载后据此确认**新代码真的生效**（不是"以为生效"）。 */
const ENGINE_CODE_VERSION = 'inflight-ledger/1 (2026-11-11)'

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

/** 时长人读。 */
function humanMs(ms) {
  if (ms === undefined || ms === null) return '—'
  if (ms < 1000) return ms + ' ms'
  const s = ms / 1000
  if (s < 60) return s.toFixed(1) + ' s'
  const m = Math.floor(s / 60)
  return m + ' min ' + Math.round(s - m * 60) + ' s'
}

/** HTML 转义（仪表盘只渲染自己的文本，仍然一律转义）。 */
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

function readJsonFile(file) {
  if (!existsSync(file)) return undefined
  const raw = readFileSync(file, 'utf8')
  if (raw.trim() === '') return undefined
  return JSON.parse(raw)
}

/** 原子写：同目录 tmp + rename（状态/令牌都不会出现半截文件）。 */
function writeJsonAtomic(file, value) {
  const tmp = file + '.' + process.pid + '.tmp'
  writeFileSync(tmp, JSON.stringify(value, null, 2) + '\n', 'utf8')
  renameSync(tmp, file)
}

/** 逐行读 JSONL（坏行跳过并计数，不阻断调度；`bad` > 0 会进 scheduler.log）。 */
function readJsonlFile(file) {
  if (!existsSync(file)) return { rows: [], bad: 0 }
  const raw = readFileSync(file, 'utf8')
  const rows = []
  let bad = 0
  for (const line of raw.split(/\r?\n/)) {
    const text = line.trim()
    if (text === '') continue
    try {
      rows.push(JSON.parse(text))
    } catch {
      bad += 1
    }
  }
  return { rows, bad }
}

/** 一轮 runTask 的基准 runId：重试的 attempt 记作 `<base>.1`、`<base>.2`…；终态按基准配对。 */
function baseRunId(runId) {
  return String(runId ?? '').split('.')[0]
}

/* ------------------------------------------------------------ cron 实现 */

/**
 * 解析一个 cron 字段为取值集合。
 * 支持 `*` / `a` / `a-b` / `*\/n` / `a-b/n` / 逗号列表（与 DSH schedule 的方言一致；
 * 不支持 L/W/#/名字/宏 —— 真日更也用不到，遇到判错而不是猜）。
 * @param text - 字段原文
 * @param index - 字段下标（0 分 1 时 2 日 3 月 4 周）
 * @returns 命中值集合 + `star`（该字段原文是否以 `*` 开头，决定日/周取"与"还是"或"）
 */
export function parseCronField(text, index) {
  const [lo, hi] = CRON_RANGES[index]
  const values = new Set()
  const star = text.startsWith('*')
  for (const part of text.split(',')) {
    if (part === '') throw new Error('空字段项')
    let range = part
    let step = 1
    const slash = part.indexOf('/')
    if (slash >= 0) {
      range = part.slice(0, slash)
      step = Number(part.slice(slash + 1))
      if (!Number.isInteger(step) || step < 1) throw new Error('步长非法: ' + part)
    }
    let from
    let to
    if (range === '*') {
      from = lo
      to = hi
    } else if (range.includes('-')) {
      const [a, b] = range.split('-')
      from = Number(a)
      to = Number(b)
    } else {
      from = Number(range)
      to = slash >= 0 ? hi : from
    }
    if (!Number.isInteger(from) || !Number.isInteger(to)) throw new Error('数值非法: ' + part)
    if (from < lo || to > hi || from > to) throw new Error('越界或倒序: ' + part)
    for (let v = from; v <= to; v += step) values.add(v)
  }
  if (index === 4 && values.has(7)) values.add(0)
  return { values, star }
}

/**
 * 编译五字段 cron 表达式。
 * @param expr - `m h dom mon dow`
 * @returns `{ expr, match(date) }`；非法表达式抛错（fail-closed，不猜也不静默空转）
 */
export function compileCron(expr) {
  const fields = String(expr ?? '').trim().split(/\s+/)
  if (fields.length !== 5) throw new Error('cron 必须是 5 个字段: ' + expr)
  const parsed = fields.map((f, i) => parseCronField(f, i))
  const [minute, hour, dom, month, dow] = parsed
  const match = (date) => {
    if (!minute.values.has(date.getMinutes())) return false
    if (!hour.values.has(date.getHours())) return false
    if (!month.values.has(date.getMonth() + 1)) return false
    const d = date.getDate()
    const w = date.getDay()
    // Vixie 口径：两个日字段都不是 `*` 时取"或"，否则取"与"（按原文是否以 * 开头判定）
    if (dom.star && dow.star) return dom.values.has(d) && dow.values.has(w)
    if (dom.star) return dow.values.has(w)
    if (dow.star) return dom.values.has(d)
    return dom.values.has(d) || dow.values.has(w)
  }
  return { expr: fields.join(' '), match }
}

/**
 * 从 `fromMs` 的下一分钟起找下一次 cron 命中。
 * @returns 毫秒时间戳；一年内无命中返回 undefined
 */
export function nextCronAfter(cron, fromMs) {
  const start = new Date(fromMs)
  start.setSeconds(0, 0)
  const probe = new Date(start.getTime() + 60_000)
  for (let i = 0; i < CRON_SEARCH_MINUTES; i += 1) {
    if (cron.match(probe)) return probe.getTime()
    probe.setMinutes(probe.getMinutes() + 1)
  }
  return undefined
}

/* -------------------------------------------------------------- 任务定义 */

/** 校验并归一化一条任务定义；非法即抛错（装载时就红，不允许静默空转）。 */
function normalizeTask(raw, index) {
  if (!raw || typeof raw !== 'object') throw new Error('tasks[' + index + '] 不是对象')
  const id = String(raw.id ?? '').trim()
  if (!/^[a-z0-9][a-z0-9._-]{1,63}$/.test(id)) throw new Error(`tasks[${index}].id 非法: ${raw.id}`)
  const command = raw.command ?? {}
  const exe = String(command.exe ?? '').trim()
  if (exe === '') throw new Error(id + ': command.exe 必填')
  if (!path.isAbsolute(exe)) throw new Error(id + ': command.exe 必须是绝对路径（不做 PATH 猜测）')
  const args = Array.isArray(command.args) ? command.args.map(String) : []
  const cwd = String(command.cwd ?? path.dirname(exe))
  if (!path.isAbsolute(cwd)) throw new Error(id + ': command.cwd 必须是绝对路径')
  const schedule = raw.schedule ?? {}
  let scheduleSpec
  if (schedule.kind === 'every') {
    const seconds = Number(schedule.seconds)
    if (!Number.isFinite(seconds) || seconds < 5) throw new Error(id + ': schedule.seconds 必须 ≥ 5')
    scheduleSpec = { kind: 'every', seconds, label: '每 ' + seconds + ' 秒' }
  } else if (schedule.kind === 'cron') {
    const cron = compileCron(schedule.expr)
    scheduleSpec = { kind: 'cron', expr: cron.expr, label: 'cron ' + cron.expr, cron }
  } else {
    throw new Error(id + ': schedule.kind 只支持 every | cron')
  }
  const env = {}
  for (const [k, v] of Object.entries(raw.env ?? {})) {
    if (v === null || v === undefined) continue
    env[String(k)] = String(v)
  }
  return {
    id,
    title: String(raw.title ?? id),
    enabled: raw.enabled !== false,
    startPaused: raw.startPaused === true,
    schedule: scheduleSpec,
    command: { exe, args, cwd },
    env,
    timeoutSec: Number(raw.timeoutSec ?? 1800),
    retries: Math.max(0, Number(raw.retries ?? 0)),
    retryDelaySec: Math.max(0, Number(raw.retryDelaySec ?? 30)),
    catchUp: raw.catchUp === 'once' ? 'once' : 'skip',
    maxCatchUpMinutes: Number(raw.maxCatchUpMinutes ?? 180),
    dependsOn: Array.isArray(raw.dependsOn) ? raw.dependsOn.map(String) : [],
    alertOn: Array.isArray(raw.alertOn) ? raw.alertOn.map(String) : ['fail'],
    stdoutTailKiB: Number(raw.stdoutTailKiB ?? 64),
    probe: raw.probe === true,
    realTask: raw.realTask === undefined || raw.realTask === null ? null : String(raw.realTask),
  }
}

/* ---------------------------------------------------------------- 引擎 */

/**
 * 起引擎。所有资源都用 ctx.effect 注册，插件停用即整树撤掉（定时器 / 路由 / 子进程）。
 * @param ctx - Cordis 上下文（已 inject webServer / connection / subprocess）
 * @param config - 行配置（`tasksFile` 覆盖 tasks.json 路径）
 * @returns 句柄 `{ stop }`（Cordis 也通过 fiber 释放）
 */
export async function start(ctx, config = {}) {
  const dshHome = process.env.DSH_HOME || path.join(os.homedir(), '.dsh')
  const stateDir = path.join(dshHome, 'storages', 'data-daily')
  const runsDir = path.join(stateDir, 'runs')
  mkdirSync(runsDir, { recursive: true })
  const stateFile = path.join(stateDir, 'state.json')
  const runsLedger = path.join(stateDir, 'runs.jsonl')
  const startsLedger = path.join(stateDir, STARTS_LEDGER_NAME)
  const alertsLedger = path.join(stateDir, 'alerts.jsonl')
  const tokenFile = path.join(stateDir, 'control.token')
  const logFile = path.join(stateDir, 'scheduler.log')

  /** 本次引擎实例标识。⚠️ 不是 pid：插件「停用→启用」会换实例但 DSH 进程 pid 不变。 */
  const engineId = randomBytes(8).toString('hex')

  const packageDir = path.dirname(fileURLToPath(import.meta.url))
  const tasksFile = String(config.tasksFile || path.join(packageDir, 'tasks.json'))

  /** 活着的手柄集合（停用时整树终止）。 */
  const activeHandles = new Set()

  const log = (level, message) => {
    const line = isoLocal(nowMs()) + ' [' + level + '] ' + message
    try {
      appendFileSync(logFile, line + '\n', 'utf8')
    } catch {
      // 落盘失败不阻断调度
    }
    const logger = ctx.logger
    if (level === 'error') logger?.warn?.('data-daily: ' + message)
    else logger?.info?.('data-daily: ' + message)
  }

  /* ---- 控制令牌（给 CLI/Agent 的第二把钥匙；浏览器侧仍走 cookie+fence）---- */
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

  /* ------------------------------------------------------------ 状态 */

  const state = { schema: 1, updatedAt: null, tasks: {} }
  try {
    const loaded = readJsonFile(stateFile)
    if (loaded && typeof loaded === 'object') {
      state.updatedAt = loaded.updatedAt ?? null
      if (loaded.tasks && typeof loaded.tasks === 'object') state.tasks = loaded.tasks
    }
  } catch (error) {
    // 状态坏了不许"全量补跑"：记告警，按全新状态起（nextFire 从当下算）
    log('error', 'state.json 读取失败，按全新状态起: ' + String(error))
  }
  /** 当前引擎实例（⑫/人工判读"在飞记录是不是这一轮引擎留下的"用）。 */
  state.engine = {
    id: engineId,
    pid: process.pid,
    startedAt: nowMs(),
    codeVersion: ENGINE_CODE_VERSION,
  }
  const persist = () => {
    state.updatedAt = nowMs()
    try {
      writeJsonAtomic(stateFile, state)
    } catch (error) {
      log('error', 'state.json 写失败: ' + String(error))
    }
  }
  const taskState = (id) => {
    state.tasks[id] ??= {
      paused: null,
      lastScheduledAt: null,
      lastRun: null,
      counters: { success: 0, fail: 0, timeout: 0, skipped: 0 },
      inFlight: null,
      interrupted: null,
    }
    const st = state.tasks[id]
    // 老 state（schema 1 早期版本）可能没有 counters / 新字段：补齐而不是让 += 抛错
    if (!st.counters || typeof st.counters !== 'object') {
      st.counters = { success: 0, fail: 0, timeout: 0, skipped: 0 }
    }
    if (st.inFlight === undefined) st.inFlight = null
    if (st.interrupted === undefined) st.interrupted = null
    return st
  }

  /* ------------------------------------------------------- 任务定义装载 */

  /** 运行镜像（只在内存：nextFire / running / 补跑标记）。 */
  const runtime = new Map()
  let tasks = []
  let loadError = null

  const computeNext = (task, fromMs) => {
    if (task.schedule.kind === 'every') {
      return Math.floor(fromMs / 1000) * 1000 + task.schedule.seconds * 1000
    }
    return nextCronAfter(task.schedule.cron, fromMs) ?? null
  }

  /** 漏跑补跑：算上次基线到现在错过的次数，按策略决定是否补一次。 */
  const maybeCatchUp = (task, rt, st) => {
    if (task.catchUp !== 'once') return
    const from = st.lastScheduledAt
    if (!from || !Number.isFinite(from)) return
    let missed = 0
    if (task.schedule.kind === 'every') {
      missed = Math.floor((nowMs() - from) / (task.schedule.seconds * 1000)) - 1
    } else {
      const probe = new Date(from)
      probe.setSeconds(0, 0)
      for (let i = 0; i < 5000; i += 1) {
        probe.setMinutes(probe.getMinutes() + 1)
        if (probe.getTime() > nowMs()) break
        if (task.schedule.cron.match(probe)) missed += 1
      }
    }
    rt.lastMissed = Math.max(0, missed)
    const windowMs = task.maxCatchUpMinutes * 60_000
    if (rt.lastMissed > 0 && nowMs() - from <= windowMs) {
      rt.pendingCatchUp = true
      log('info', `${task.id}: 检测到漏跑 ${rt.lastMissed} 次，按 catchUp=once 补跑一次`)
    } else if (rt.lastMissed > 0) {
      log('warn', `${task.id}: 漏跑 ${rt.lastMissed} 次已超出补跑窗口（${task.maxCatchUpMinutes} 分钟），不补`)
      st.lastRun = { ...(st.lastRun ?? {}), status: 'skipped', note: '漏跑 ' + rt.lastMissed + ' 次超窗未补', at: nowMs() }
    }
  }

  const loadTasks = () => {
    const next = []
    let failure = null
    try {
      const doc = readJsonFile(tasksFile)
      if (!doc || !Array.isArray(doc.tasks)) throw new Error('tasks.json 缺少 tasks 数组')
      const seen = new Set()
      for (const [index, raw] of doc.tasks.entries()) {
        const task = normalizeTask(raw, index)
        if (seen.has(task.id)) throw new Error('任务 id 重复: ' + task.id)
        seen.add(task.id)
        next.push(task)
      }
    } catch (error) {
      failure = error instanceof Error ? error.message : String(error)
      log('error', 'tasks.json 装载失败，保留上一版定义: ' + failure)
      loadError = failure
      return failure
    }
    tasks = next
    loadError = null
    for (const task of tasks) {
      const st = taskState(task.id)
      if (st.paused === null || st.paused === undefined) st.paused = task.startPaused === true
      let rt = runtime.get(task.id)
      if (!rt) {
        rt = { id: task.id, nextFire: null, running: false, pendingCatchUp: false, catchUpFor: null, lastMissed: 0, currentRun: null }
        runtime.set(task.id, rt)
      }
      rt.nextFire = computeNext(task, nowMs())
      if (st.lastScheduledAt === null || st.lastScheduledAt === undefined) {
        // 首次见到：以当下为基线，不回补历史
        st.lastScheduledAt = nowMs()
      } else {
        maybeCatchUp(task, rt, st)
      }
    }
    for (const id of [...runtime.keys()]) {
      if (!tasks.some((t) => t.id === id)) runtime.delete(id)
    }
    persist()
    log('info', `任务定义装载完成：${tasks.length} 条（${tasksFile}）`)
    return null
  }

  /* ------------------------------------------------------------ 执行 */

  const pruneRunLogs = () => {
    try {
      const entries = readdirSync(runsDir)
        .map((name) => ({ name, at: statSync(path.join(runsDir, name)).mtimeMs }))
        .sort((a, b) => b.at - a.at)
      for (const extra of entries.slice(KEEP_RUN_LOG_FILES)) {
        try {
          unlinkSync(path.join(runsDir, extra.name))
        } catch {
          /* 单个删除失败忽略 */
        }
      }
    } catch {
      /* 忽略 */
    }
  }

  const tailOf = (file, bytes) => {
    try {
      const stat = statSync(file)
      if (stat.size === 0) return ''
      const start = Math.max(0, stat.size - bytes)
      const buf = Buffer.alloc(stat.size - start)
      const fd = openSync(file, 'r')
      try {
        readSync(fd, buf, 0, buf.length, start)
      } finally {
        closeSync(fd)
      }
      return buf.toString('utf8')
    } catch {
      return ''
    }
  }

  /** 单次尝试：spawn → 记启动态 → 收输出 → 落日志。 */
  const attempt = async (task, runId, trigger, catchUpFor = null) => {
    const startedAt = nowMs()
    const logPath = path.join(runsDir, `${startedAt}-${task.id}-${runId}.log`)
    const record = {
      runId,
      task: task.id,
      trigger,
      startedAt,
      endedAt: null,
      exitCode: null,
      signal: null,
      timedOut: false,
      spawnError: null,
      durationMs: null,
      logPath,
      /** 补跑时指向被中断的原槽位（ms）；普通调度/manual 为 null。⑫ 靠它把补跑挂回原槽位。 */
      catchUpFor: catchUpFor ?? null,
      stdoutTail: '',
      stderrTail: '',
    }
    let handle = null
    let executable = task.command.exe
    try {
      executable = await ctx.subprocess.resolveExecutable(task.command.exe)
    } catch (error) {
      record.spawnError = '可执行文件解析失败: ' + (error instanceof Error ? error.message : String(error))
    }
    let timer = null
    if (record.spawnError === null) {
      try {
        handle = ctx.subprocess.spawn({
          argv: [executable, ...task.command.args],
          cwd: task.command.cwd,
          stdio: {
            stdin: 'ignore',
            stdout: {
              maxBytes: Math.max(16 * 1024, task.stdoutTailKiB * 1024),
              spill: { maxBytes: 64 * 1024 * 1024 },
            },
            stderr: {
              maxBytes: Math.max(16 * 1024, task.stdoutTailKiB * 1024),
              spill: { maxBytes: 64 * 1024 * 1024 },
            },
          },
          graceMs: 5000,
          env: { ...task.env },
        })
        activeHandles.add(handle)
        // 🔴 **启动态先落盘再等**（本单核心）：进程被外部杀掉时，这是唯一能证明
        //    "这个槽位真的起跑过"的证据。顺序 = 账本 append → state.inFlight → persist。
        //    ⚠️ subprocess seam 的 SubprocessHandle 不暴露子进程 pid（实测
        //    `@deepseek-ai/dsh-subprocess` types.d.ts 的 SubprocessHandle 只有
        //    stdin/stdout/stderr/control/collected/done/terminate/waitForExit）⇒ 只能记
        //    "哪个引擎实例开的"；重启对账据此判断在飞记录已失联（子进程随 Job 一起终止）。
        const startRecord = {
          kind: 'start',
          runId,
          task: task.id,
          trigger,
          startedAt,
          engineId,
          enginePid: process.pid,
          catchUpFor: catchUpFor ?? null,
          logPath,
        }
        try {
          appendFileSync(startsLedger, JSON.stringify(startRecord) + '\n', 'utf8')
        } catch (error) {
          log('error', `${task.id}(${runId}) 启动态账本写失败: ` + String(error))
        }
        const st = taskState(task.id)
        st.inFlight = startRecord
        persist()
      } catch (error) {
        record.spawnError = 'spawn 抛错: ' + (error instanceof Error ? error.message : String(error))
      }
    }
    if (handle) {
      timer = setTimeout(() => {
        record.timedOut = true
        log('warn', `${task.id}(${runId}) 超过 ${task.timeoutSec}s，终止整棵进程树`)
        try {
          handle.terminate()
        } catch (error) {
          log('error', `${task.id}(${runId}) terminate 失败: ` + String(error))
        }
      }, Math.max(1000, task.timeoutSec * 1000))
      try {
        const outcome = await handle.done
        record.exitCode = outcome.exitCode
        record.signal = outcome.signal
      } catch (error) {
        record.spawnError = record.spawnError ?? 'done 拒绝: ' + (error instanceof Error ? error.message : String(error))
      } finally {
        if (timer) clearTimeout(timer)
        activeHandles.delete(handle)
      }
      const out = handle.collected.stdout?.readFrom(0)
      const err = handle.collected.stderr?.readFrom(0)
      record.stdoutTail = out?.text ?? ''
      record.stderrTail = err?.text ?? ''
      if (out?.spillPath) record.spillStdout = out.spillPath
      if (err?.spillPath) record.spillStderr = err.spillPath
    }
    try {
      writeFileSync(
        logPath,
        [
          '# task=' + task.id + ' run=' + runId + ' trigger=' + trigger,
          '# argv=' + JSON.stringify([executable, ...task.command.args]),
          '# cwd=' + task.command.cwd + ' startedAt=' + isoLocal(startedAt),
          '# spawnError=' + (record.spawnError ?? ''),
          '# ---- stdout ----',
          record.stdoutTail,
          '# ---- stderr ----',
          record.stderrTail,
          '',
        ].join('\n'),
        'utf8',
      )
    } catch (error) {
      log('error', `${task.id}(${runId}) run 日志写失败: ` + String(error))
    }
    record.endedAt = nowMs()
    record.durationMs = record.endedAt - startedAt
    record.status = record.spawnError
      ? 'spawn_error'
      : record.timedOut
        ? 'timeout'
        : record.exitCode === 0
          ? 'success'
          : 'failed'
    return record
  }

  const runTask = async (task, trigger, catchUpFor = null) => {
    const rt = runtime.get(task.id)
    const st = taskState(task.id)
    if (!rt || rt.running) {
      st.counters.skipped += 1
      log('warn', `${task.id}: 上一轮还没结束，跳过本次（trigger=${trigger}）`)
      return { ok: false, reason: 'busy' }
    }
    rt.running = true
    const runId = nowMs().toString(36) + '-' + randomBytes(3).toString('hex')
    const attempts = Math.max(0, task.retries) + 1
    try {
      let record = null
      for (let i = 0; i < attempts; i += 1) {
        if (i > 0) {
          log('info', `${task.id}: 第 ${i + 1}/${attempts} 次尝试（retryDelaySec=${task.retryDelaySec}）`)
          await new Promise((resolve) => setTimeout(resolve, task.retryDelaySec * 1000))
        }
        record = await attempt(task, runId + (i > 0 ? '.' + i : ''), trigger, catchUpFor)
        if (record.status === 'success') break
      }
      rt.currentRun = record
      st.lastRun = record
      if (record.status === 'success') st.counters.success += 1
      else if (record.status === 'timeout') st.counters.timeout += 1
      else st.counters.fail += 1
      try {
        appendFileSync(runsLedger, JSON.stringify(record) + '\n', 'utf8')
      } catch (error) {
        log('error', 'runs.jsonl 追加失败: ' + String(error))
      }
      // 终态已落账 ⇒ 清在飞（只清自己这条：重试时 record.runId 带 `.i` 后缀，按基准配对）
      if (st.inFlight && baseRunId(st.inFlight.runId) === baseRunId(record.runId)) {
        st.inFlight = null
      }
      if (record.status !== 'success' && task.alertOn.includes('fail')) {
        try {
          appendFileSync(
            alertsLedger,
            JSON.stringify({
              at: nowMs(),
              atLocal: isoLocal(nowMs()),
              task: task.id,
              runId: record.runId,
              status: record.status,
              exitCode: record.exitCode,
              timedOut: record.timedOut,
              logPath: record.logPath,
              stderrTail: record.stderrTail.slice(-500),
            }) + '\n',
            'utf8',
          )
        } catch (error) {
          log('error', 'alerts.jsonl 追加失败: ' + String(error))
        }
        log('warn', `${task.id}: 失败（status=${record.status} rc=${record.exitCode}）`)
      } else {
        log('info', `${task.id}: 完成（status=${record.status} rc=${record.exitCode} ${humanMs(record.durationMs)}）`)
      }
      persist()
      pruneRunLogs()
      return { ok: record.status === 'success', record }
    } finally {
      rt.running = false
      rt.currentRun = null
    }
  }

  /* ------------------------------------------------------ 重启对账（在飞） */

  /**
   * 把**上一引擎实例**留下的「有 start 无 finish」对账成 `interrupted` 终态。
   *
   * 触发时机：`start()` 末尾（装载任务定义之后、起 tick 之前）。
   * 判定（任一即中断，按保守顺序）：
   *   1) `runs_started.jsonl` 里最新一条 start 的 `runId` 在 `runs.jsonl` 里**没有任何终态**
   *      （含 `base.1`/`base.2` 重试后缀），且 `engineId` 不是本实例；
   *   2) `state.json` 的 `inFlight` 同样没有终态（账本写失败/老版本残留的兜底）。
   *   ⚠️ **不判 pid**：`SubprocessHandle` 不暴露子进程 pid（见 attempt 处注释）；
   *      旧引擎实例已随插件停用/DSH 退出而 dispose，其 Windows Job 会整树终止
   *      （DSH subprocess seam 的托管范围语义）⇒ `engineId` 不同即视为失联。
   *   副作用：写一条 `status:'interrupted'` 终态进 `runs.jsonl`、清 `inFlight`、
   *      按任务自己的 `catchUp`/`maxCatchUpMinutes` 决定补跑一次（`catchUpFor` 指向原槽位）。
   */
  const reconcileInflight = () => {
    const { rows: starts, bad } = readJsonlFile(startsLedger)
    if (bad > 0) log('warn', `启动态账本 ${startsLedger} 有 ${bad} 行坏数据（已跳过，不影响调度）`)
    const { rows: terminals } = readJsonlFile(runsLedger)
    const closed = new Set()
    for (const row of terminals) {
      const base = baseRunId(row?.runId)
      if (base) closed.add(base)
    }
    const processed = new Set()
    let reconciled = 0

    const markInterrupted = (taskId, start, source) => {
      const task = tasks.find((t) => t.id === taskId)
      const st = taskState(taskId)
      const rt = runtime.get(taskId)
      const detectedAt = nowMs()
      const startedAt = Number(start.startedAt)
      const record = {
        runId: start.runId,
        task: taskId,
        trigger: start.trigger ?? 'unknown',
        startedAt: Number.isFinite(startedAt) ? startedAt : null,
        endedAt: detectedAt,
        exitCode: null,
        signal: null,
        timedOut: false,
        spawnError: null,
        durationMs: Number.isFinite(startedAt) ? detectedAt - startedAt : null,
        logPath: start.logPath ?? null,
        catchUpFor: start.catchUpFor ?? null,
        stdoutTail: '',
        stderrTail: '',
        status: 'interrupted',
        interrupted: {
          reason: 'start_without_finish',
          source,
          detectedAt,
          engineIdAtStart: start.engineId ?? null,
          enginePidAtStart: start.enginePid ?? null,
          note: '引擎重启时该次运行有 start 记录、无终态（子进程随旧引擎/DSH 进程一起被杀）',
        },
      }
      try {
        appendFileSync(runsLedger, JSON.stringify(record) + '\n', 'utf8')
      } catch (error) {
        log('error', `${taskId}(${start.runId}) 中断终态写 runs.jsonl 失败: ` + String(error))
      }
      st.inFlight = null
      st.interrupted = { ...record.interrupted, runId: record.runId, at: record.startedAt, endedAt: detectedAt }
      reconciled += 1
      if (!task) {
        log('warn', `${taskId}(${start.runId}): 在飞记录对应任务已不在 tasks.json（来源=${source}），只记账不补跑`)
        persist()
        return
      }
      const ageMs = Number.isFinite(startedAt) ? detectedAt - startedAt : NaN
      const ageText = Number.isFinite(ageMs) ? humanMs(ageMs) + ' 前起跑' : '起跑时刻未知'
      const windowMs = task.maxCatchUpMinutes * 60_000
      const eligible = task.catchUp === 'once' && Number.isFinite(ageMs) && ageMs <= windowMs
      if (eligible && rt) {
        rt.pendingCatchUp = true
        rt.catchUpFor = startedAt
        log('warn', `${taskId}(${start.runId}): **触发后被中断**（${ageText}，来源=${source}）`
          + ` ⇒ 按 catchUp=once 补跑一次（原槽位 ${isoLocal(startedAt)}，窗口 ${task.maxCatchUpMinutes} 分钟）`)
      } else {
        const why = task.catchUp === 'once'
          ? `已超出补跑窗口（${task.maxCatchUpMinutes} 分钟，${ageText}）`
          : `catchUp=${task.catchUp}`
        log('warn', `${taskId}(${start.runId}): **触发后被中断**（来源=${source}）—— ${why} ⇒ 不补跑，`
          + `数据缺口需人工处理（先看 scheduler.log 与 runs.jsonl）`)
      }
      persist()
    }

    // (1) 启动态账本：按任务取**最新一条 start**（重试只有最后一次可能未收尾；
    //     早先 attempt 的 base runId 已被终态 base.1 的基准覆盖 ⇒ 不会误判）。
    const latestByTask = new Map()
    for (const row of starts) {
      if (!row || row.kind !== 'start' || !row.task || !row.runId) continue
      const prev = latestByTask.get(row.task)
      if (!prev || Number(row.startedAt) > Number(prev.startedAt)) latestByTask.set(row.task, row)
    }
    for (const [taskId, row] of latestByTask) {
      if (row.engineId === engineId) continue                 // 本实例刚写的（理论上不会在启动时出现）
      if (closed.has(baseRunId(row.runId))) continue           // 有终态 ⇒ 已收尾
      processed.add(baseRunId(row.runId))
      markInterrupted(taskId, row, 'runs_started.jsonl')
    }

    // (2) state.inFlight 兜底（账本 append 失败 / 更早版本残留）
    for (const [taskId, st] of Object.entries(state.tasks)) {
      if (!st || !st.inFlight) continue
      if (st.inFlight.engineId === engineId) continue
      const base = baseRunId(st.inFlight.runId)
      if (closed.has(base) || processed.has(base)) {
        st.inFlight = null
        persist()
        continue
      }
      processed.add(base)
      markInterrupted(taskId, st.inFlight, 'state.json.inFlight')
    }

    if (reconciled > 0) {
      log('warn', `重启对账：${reconciled} 条在飞记录判为 interrupted（已写入 runs.jsonl；补跑策略见上）`)
    } else {
      log('info', '重启对账：没有未收尾的在飞记录')
    }
    return reconciled
  }

  /* ---------------------------------------------------------- 调度 tick */

  const fireIfDue = (task) => {
    const rt = runtime.get(task.id)
    const st = taskState(task.id)
    if (!rt || !task.enabled || st.paused === true) return
    if (rt.pendingCatchUp && !rt.running) {
      rt.pendingCatchUp = false
      const catchUpFor = rt.catchUpFor ?? null
      rt.catchUpFor = null
      rt.nextFire = computeNext(task, nowMs())
      st.lastScheduledAt = nowMs()
      persist()
      void runTask(task, 'catchup', catchUpFor)
      return
    }
    if (rt.nextFire === null) rt.nextFire = computeNext(task, nowMs())
    if (rt.nextFire === null || nowMs() < rt.nextFire) return
    for (const depId of task.dependsOn) {
      const dep = tasks.find((t) => t.id === depId)
      if (!dep) continue
      const depState = taskState(depId)
      if (depState.lastRun && depState.lastRun.status !== 'success') {
        rt.nextFire = computeNext(task, nowMs())
        st.counters.skipped += 1
        st.lastRun = { ...(st.lastRun ?? {}), status: 'blocked', note: '上游 ' + depId + ' 最近一次不成功', at: nowMs() }
        log('warn', `${task.id}: 上游 ${depId} 非成功状态，本次跳过`)
        persist()
        return
      }
    }
    const scheduledAt = rt.nextFire
    // 先推进 nextFire 再跑：本轮跑不完也不会堆积
    rt.nextFire = computeNext(task, Math.max(nowMs(), scheduledAt))
    st.lastScheduledAt = nowMs()
    persist()
    void runTask(task, 'schedule')
  }

  const tick = () => {
    for (const task of tasks) {
      try {
        fireIfDue(task)
      } catch (error) {
        log('error', `${task.id}: 调度判定抛错: ` + String(error))
      }
    }
  }

  /* ------------------------------------------------------------ 路由 */

  const pageAllowed = (req) => ctx.connection.requestRejection(req) === undefined
  const apiAllowed = (req) => {
    const header = req.headers['x-data-daily-token']
    if (typeof header === 'string' && token !== '' && safeEqual(header, token)) return true
    return pageAllowed(req)
  }
  const readBody = (req) => new Promise((resolve) => {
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
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')))
    req.on('error', () => resolve(null))
  })
  const send = (res, status, type, body, extra = {}) => {
    const buf = Buffer.from(body, 'utf8')
    res.statusCode = status
    res.setHeader('content-type', type)
    res.setHeader('cache-control', 'no-store')
    res.setHeader('content-length', buf.length)
    for (const [k, v] of Object.entries(extra)) res.setHeader(k, v)
    res.end(buf)
  }

  const snapshot = () => {
    const rows = tasks.map((task) => {
      const st = taskState(task.id)
      const rt = runtime.get(task.id)
      return {
        id: task.id,
        title: task.title,
        enabled: task.enabled,
        paused: st.paused === true,
        schedule: task.schedule.label,
        probe: task.probe === true,
        realTask: task.realTask,
        nextFireAt: rt?.nextFire ?? null,
        nextFireLocal: isoLocal(rt?.nextFire ?? null),
        running: rt?.running === true,
        lastMissed: rt?.lastMissed ?? 0,
        counters: st.counters,
        /** 在飞（启动态已落盘、终态还没写）——重启对账的输入；null = 没有在飞。 */
        inFlight: st.inFlight ?? null,
        /** 最近一次被判中断的槽位（重启对账写入；供仪表盘/⑫ 归因，不参与补跑判定）。 */
        interrupted: st.interrupted
          ? { ...st.interrupted, atLocal: isoLocal(st.interrupted.at ?? null) }
          : null,
        lastRun: st.lastRun
          ? {
              status: st.lastRun.status,
              at: st.lastRun.at ?? st.lastRun.startedAt ?? null,
              atLocal: isoLocal(st.lastRun.at ?? st.lastRun.startedAt ?? null),
              endedAtLocal: isoLocal(st.lastRun.endedAt ?? null),
              exitCode: st.lastRun.exitCode ?? null,
              durationMs: st.lastRun.durationMs ?? null,
              trigger: st.lastRun.trigger ?? null,
              catchUpFor: st.lastRun.catchUpFor ?? null,
              catchUpForLocal: isoLocal(st.lastRun.catchUpFor ?? null),
              interrupted: st.lastRun.interrupted ?? null,
              note: st.lastRun.note ?? null,
              logPath: st.lastRun.logPath ?? null,
            }
          : null,
        command: { exe: task.command.exe, args: task.command.args, cwd: task.command.cwd },
      }
    })
    return {
      schema: 1,
      generatedAt: nowMs(),
      generatedAtLocal: isoLocal(nowMs()),
      tasksFile,
      loadError,
      stateDir,
      scheduler: { tickMs: TICK_MS, tasks: tasks.length, pid: process.pid, node: process.version },
      tasks: rows,
    }
  }

  const statusClass = (row) => {
    if (row.enabled === false) return 'off'
    if (row.paused) return 'paused'
    if (row.running) return 'running'
    const s = row.lastRun?.status
    if (s === 'success') return 'ok'
    if (s === 'interrupted') return 'bad'
    if (s === 'failed' || s === 'timeout' || s === 'spawn_error') return 'bad'
    if (s === 'skipped' || s === 'blocked') return 'warn'
    return 'idle'
  }

  const renderHtml = () => {
    const snap = snapshot()
    const rows = snap.tasks.map((row) => {
      const cls = statusClass(row)
      const tail = row.lastRun?.logPath ? tailOf(row.lastRun.logPath, TAIL_BYTES) : '（还没有运行记录）'
      const last = row.lastRun
        ? [
            '<b>' + esc(row.lastRun.status) + '</b>',
            'rc=' + esc(row.lastRun.exitCode ?? '—'),
            esc(humanMs(row.lastRun.durationMs)),
            'trigger=' + esc(row.lastRun.trigger ?? '—'),
            esc(row.lastRun.endedAtLocal),
          ].join(' · ')
        : '从未运行'
      const inflightNote = row.inFlight
        ? '<div class="sub warn">在飞：' + esc(row.inFlight.runId) + ' · 起于 ' + esc(isoLocal(row.inFlight.startedAt))
          + (row.inFlight.catchUpFor ? '（补 ' + esc(isoLocal(row.inFlight.catchUpFor)) + '）' : '') + '</div>'
        : ''
      const interruptedNote = row.lastRun?.interrupted
        ? '<div class="sub warn">中断：' + esc(row.lastRun.interrupted.reason ?? '') + '（'
          + esc(row.lastRun.interrupted.source ?? '') + '）</div>'
        : ''
      return [
        '<tr class="' + cls + '">',
        '<td><div class="tid">' + esc(row.id) + '</div><div class="sub">' + esc(row.title) + '</div>',
        (row.probe ? '<div class="sub"><span class="badge shadow">影子·只读探针</span>' +
          (row.realTask ? ' 对应 Windows 任务 ' + esc(row.realTask) : '') + '</div>' : ''),
        '<div class="sub mono">' + esc(row.command.exe) + ' ' + esc(row.command.args.join(' ')) + '</div>',
        '<div class="sub">cwd ' + esc(row.command.cwd) + '</div></td>',
        '<td>' + esc(row.schedule) + '<div class="sub">下次 ' + esc(row.nextFireLocal) + '</div>',
        (row.lastMissed ? '<div class="sub warn">漏跑 ' + esc(row.lastMissed) + ' 次</div>' : '') + '</td>',
        '<td><span class="badge ' + cls + '">' + esc(row.running ? 'running' : row.paused ? 'paused' : row.enabled ? 'armed' : 'disabled') + '</span></td>',
        '<td>' + last + (row.lastRun?.note ? '<div class="sub warn">' + esc(row.lastRun.note) + '</div>' : '') + inflightNote + interruptedNote + '</td>',
        '<td class="num">' + esc((row.counters.success ?? 0) + ' / ' + (row.counters.fail ?? 0) + ' / ' + (row.counters.timeout ?? 0) + ' / ' + (row.counters.skipped ?? 0)) + '</td>',
        '<td><form method="post" action="/data-daily/api/action"><input type="hidden" name="action" value="run"><input type="hidden" name="task" value="' + esc(row.id) + '"><button' + (row.running ? ' disabled' : '') + '>立即运行</button></form>',
        '<form method="post" action="/data-daily/api/action"><input type="hidden" name="action" value="' + (row.paused ? 'resume' : 'pause') + '"><input type="hidden" name="task" value="' + esc(row.id) + '"><button>' + (row.paused ? '恢复' : '暂停') + '</button></form></td>',
        '</tr>',
        '<tr class="detail"><td colspan="6"><details><summary>最近输出（' + esc(row.lastRun?.logPath ?? '—') + '）</summary><pre>' + esc(tail) + '</pre></details></td></tr>',
      ].join('')
    }).join('\n')

    return [
      '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
      '<meta name="viewport" content="width=device-width,initial-scale=1">',
      '<meta http-equiv="refresh" content="5">',
      '<title>数据日更调度台 · dsh-data-daily</title>',
      '<style>',
      ':root{color-scheme:light dark}',
      'body{font:13px/1.5 ui-sans-serif,system-ui,"Segoe UI",sans-serif;margin:0;padding:18px 22px 40px;background:#f7f8fa;color:#16202a}',
      '@media (prefers-color-scheme:dark){body{background:#11161c;color:#dbe3ec}}',
      'h1{font-size:17px;margin:0 0 6px}',
      '.meta{font-size:12px;opacity:.75;margin-bottom:14px;line-height:1.8}',
      '.meta code{font-size:11px}',
      'table{border-collapse:collapse;width:100%}',
      'th,td{text-align:left;vertical-align:top;padding:8px 10px;border-bottom:1px solid rgba(127,127,127,.25)}',
      'th{font-size:11px;letter-spacing:.04em;text-transform:uppercase;opacity:.65;font-weight:600}',
      'tr.detail td{padding-top:0}',
      '.tid{font-weight:600;font-family:ui-monospace,Consolas,monospace}',
      '.sub{font-size:11px;opacity:.66;margin-top:2px}',
      '.sub.mono{font-family:ui-monospace,Consolas,monospace;word-break:break-all}',
      '.num{font-variant-numeric:tabular-nums;font-family:ui-monospace,Consolas,monospace;font-size:12px}',
      '.badge{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;border:1px solid currentColor}',
      '.badge.ok,.badge.armed{color:#128a4a}.badge.bad{color:#c8362c}',
      '.badge.running{color:#1668c8}.badge.paused{color:#8a6d1f}',
      '.badge.idle,.badge.off{color:#68737f}',
      '.warn{color:#a06400}',
      'form{display:inline-block;margin:0 4px 2px 0}',
      'button{font:inherit;font-size:12px;padding:3px 10px;border-radius:6px;cursor:pointer;border:1px solid rgba(127,127,127,.45);background:transparent;color:inherit}',
      'button:hover{background:rgba(127,127,127,.14)}button:disabled{opacity:.4;cursor:default}',
      'pre{max-height:260px;overflow:auto;font-size:11px;line-height:1.45;padding:8px 10px;border-radius:8px;background:rgba(127,127,127,.12);white-space:pre-wrap;word-break:break-word;margin:6px 0 10px}',
      '.err{padding:10px 12px;border-radius:8px;background:rgba(200,54,44,.12);color:#c8362c;margin-bottom:12px}',
      '</style></head><body>',
      '<h1>数据日更调度台 <span class="sub">@local/dsh-data-daily · PoC</span></h1>',
      '<div class="meta">渲染于 ' + esc(snap.generatedAtLocal) + ' · 进程 ' + esc(snap.scheduler.pid) +
        ' · tick ' + esc(snap.scheduler.tickMs) + 'ms · 任务 ' + esc(snap.scheduler.tasks) + ' 条' +
        ' · 定义 <code>' + esc(snap.tasksFile) + '</code>' +
        ' · 状态 <code>' + esc(snap.stateDir) + '</code> · 每 5 秒自刷新' +
        ' · <form method="post" action="/data-daily/api/action" style="display:inline"><input type="hidden" name="action" value="reload"><button>重载任务定义</button></form></div>',
      snap.loadError ? '<div class="err">tasks.json 装载失败：' + esc(snap.loadError) + '</div>' : '',
      '<table><thead><tr><th style="width:32%">任务 / 命令</th><th style="width:14%">计划</th><th style="width:8%">状态</th>',
      '<th style="width:26%">上次运行</th><th>成功/失败/超时/跳过</th><th style="width:12%">操作</th></tr></thead><tbody>',
      rows || '<tr><td colspan="6">没有任务</td></tr>',
      '</tbody></table>',
      '<p class="meta">CLI 入口（本机同用户令牌，不再多开监听端口）：<code>curl -H "x-data-daily-token: $TOKEN" http://127.0.0.1:3080/data-daily/api/state</code>；',
      '令牌在 <code>' + esc(tokenFile) + '</code>。动作：<code>run|pause|resume|reload</code>。</p>',
      '</body></html>',
    ].join('\n')
  }

  const handleAction = async (body) => {
    const params = new URLSearchParams(body ?? '')
    const action = params.get('action') ?? ''
    const taskId = params.get('task') ?? ''
    if (action === 'reload') {
      const error = loadTasks()
      return { ok: error === null, action, error }
    }
    const task = tasks.find((t) => t.id === taskId)
    if (!task) return { ok: false, action, error: '未知任务: ' + taskId }
    const st = taskState(taskId)
    if (action === 'pause') {
      st.paused = true
      persist()
      log('info', `${taskId}: 已暂停（手动）`)
      return { ok: true, action, task: taskId, paused: true }
    }
    if (action === 'resume') {
      st.paused = false
      const rt = runtime.get(taskId)
      if (rt) {
        rt.nextFire = computeNext(task, nowMs())
        rt.pendingCatchUp = false
        rt.catchUpFor = null
      }
      persist()
      log('info', `${taskId}: 已恢复（手动）`)
      return { ok: true, action, task: taskId, paused: false }
    }
    if (action === 'run') {
      void runTask(task, 'manual')
      return { ok: true, action, task: taskId, note: '已排入（异步执行，几秒后可见结果）' }
    }
    return { ok: false, action, error: '未知动作: ' + action }
  }

  const routeHandler = async (req, res) => {
    const url = new URL(req.url ?? '/', 'http://127.0.0.1')
    const p = url.pathname
    try {
      if (p === '/data-daily' || p === '/data-daily/') {
        if (!pageAllowed(req)) {
          const status = ctx.connection.requestRejection(req) || 401
          return send(res, status, 'text/plain; charset=utf-8', 'dsh web authentication required; 请在已登录的 DSH 页面里打开本页\n')
        }
        return send(res, 200, 'text/html; charset=utf-8', renderHtml())
      }
      if (p === '/data-daily/api/state' || p === '/data-daily/api/health') {
        if (!apiAllowed(req)) return send(res, 401, 'application/json; charset=utf-8', JSON.stringify({ ok: false, error: 'unauthorized' }))
        if (p.endsWith('health')) {
          return send(res, 200, 'application/json; charset=utf-8', JSON.stringify({ ok: true, at: nowMs(), tasks: tasks.length }))
        }
        return send(res, 200, 'application/json; charset=utf-8', JSON.stringify(snapshot(), null, 2))
      }
      if (p === '/data-daily/api/page.html') {
        // 与浏览器页面**同一个渲染函数**的输出，供 CLI/审计存档（同用户令牌）。
        if (!apiAllowed(req)) return send(res, 401, 'text/plain; charset=utf-8', 'unauthorized\n')
        return send(res, 200, 'text/html; charset=utf-8', renderHtml())
      }
      if (p === '/data-daily/api/log') {
        // 单次运行的输出尾部（GUI 的"最近输出"用它，也方便 CLI 直取）。
        if (!apiAllowed(req)) return send(res, 401, 'application/json; charset=utf-8', JSON.stringify({ ok: false, error: 'unauthorized' }))
        const task = url.searchParams.get('task') ?? ''
        const bytes = Math.min(200_000, Math.max(512, Number(url.searchParams.get('bytes') ?? TAIL_BYTES) || TAIL_BYTES))
        const st = state.tasks[task]
        const logPath = st?.lastRun?.logPath
        if (!logPath) return send(res, 404, 'text/plain; charset=utf-8', '（该任务还没有运行记录）\n')
        return send(res, 200, 'text/plain; charset=utf-8', tailOf(logPath, bytes))
      }
      if (p === '/data-daily/api/ui') {
        // Client 半自证：浏览器模块图里有没有这个页面（有 = GUI 里能看到入口）。
        if (!apiAllowed(req)) return send(res, 401, 'application/json; charset=utf-8', JSON.stringify({ ok: false, error: 'unauthorized' }))
        let graph = null
        try {
          graph = ctx.clientModules?.graph?.() ?? null
        } catch (error) {
          log('error', '读取 clientModules.graph() 失败: ' + String(error))
        }
        const entries = Array.isArray(graph?.entries) ? graph.entries : []
        const ids = entries.map((row) => row.id).filter(Boolean)
        return send(res, 200, 'application/json; charset=utf-8', JSON.stringify({
          graphAvailable: graph !== null,
          graphRev: graph?.rev ?? null,
          release: graph?.release ?? null,
          entryCount: ids.length,
          uiPackage: '@local/dsh-data-daily-ui',
          uiPresent: ids.includes('@local/dsh-data-daily-ui'),
          dataDailyEntries: ids.filter((id) => String(id).includes('data-daily')),
          rows: entries.filter((row) => String(row.id).includes('data-daily')),
        }, null, 2))
      }
      if (p === '/data-daily/api/action') {
        if (!apiAllowed(req)) return send(res, 401, 'application/json; charset=utf-8', JSON.stringify({ ok: false, error: 'unauthorized' }))
        let body = null
        if (req.method === 'POST') body = await readBody(req)
        const result = await handleAction(body ?? url.searchParams.toString())
        const wantsJson = req.headers['x-data-daily-token'] !== undefined ||
          String(req.headers.accept ?? '').includes('application/json')
        if (wantsJson) {
          return send(res, result.ok ? 200 : 400, 'application/json; charset=utf-8', JSON.stringify(result))
        }
        res.statusCode = 303
        res.setHeader('location', '/data-daily')
        res.end()
        return undefined
      }
      return send(res, 404, 'text/plain; charset=utf-8', 'not found\n')
    } catch (error) {
      log('error', '路由处理抛错: ' + String(error))
      try {
        send(res, 500, 'text/plain; charset=utf-8', 'internal error\n')
      } catch {
        /* 响应可能已出 */
      }
      return undefined
    }
  }

  /* ------------------------------------------------------- 装配与清理 */

  loadTasks()
  // 🔴 重启对账必须早于第一个 tick：否则"在飞中断"的任务会被当成正常调度继续排队，
  //    补跑判定也拿不到 interrupted 证据。顺序：装定义 → 对账 → 起 tick。
  //    ⚠️ 对账失败**不许拦住调度**（否则一个坏账本文件就能让整个日更停摆）：
  //    记 error 继续起 tick；未对账的 start 记录仍会被 ⑫ 看见并判红。
  try {
    reconcileInflight()
  } catch (error) {
    log('error', '重启对账失败（调度继续启动；未对账的 start 记录由 ⑫ 判红）: ' + String(error))
  }

  ctx.effect(() => ctx.webServer.register({
    kind: 'prefix',
    path: '/data-daily',
    handler: routeHandler,
  }), 'dsh-data-daily: /data-daily route')

  ctx.effect(() => {
    const timer = setInterval(tick, TICK_MS)
    return () => clearInterval(timer)
  }, 'dsh-data-daily: scheduler tick')

  ctx.effect(() => () => {
    for (const handle of activeHandles) {
      log('warn', '插件停用时仍有子进程在跑，终止其进程树')
      try {
        handle.terminate()
      } catch {
        /* 忽略 */
      }
    }
    activeHandles.clear()
  }, 'dsh-data-daily: terminate children on dispose')

  log('info', `调度引擎启动：${tasks.length} 条任务，状态目录 ${stateDir}`)
  log('info', '引擎代码版本: ' + ENGINE_CODE_VERSION + '（启动态账本 ' + STARTS_LEDGER_NAME + '）')
  log('info', '行配置 config=' + JSON.stringify(config))

  return {
    stop() {
      for (const handle of activeHandles) {
        try {
          handle.terminate()
        } catch {
          /* 忽略 */
        }
      }
    },
  }
}
