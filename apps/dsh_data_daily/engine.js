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
 *     startedAt, engineId, enginePid, catchUpFor, logPath, codeVersion}`。**不代表跑完**。
 *     `codeVersion` = 写这条记录的引擎代码版本（2026-11-20 起；**旧记录没有它 ⇒ 读侧 fail-open**）。
 *   · `runs.jsonl` = **终态**：一次 runTask 结束（或重启对账判为 `interrupted`）后一行，
 *     带 status / exitCode / endedAt / durationMs。⑫ 的「触发」口径以它为准。
 *     2026-12-01（P2，Lead 批）起**每行都带 `engineId` / `enginePid`**（写这条终态的引擎实例），
 *     事后归因不必再 join `runs_started.jsonl`；旧记录没有这两个字段 ⇒ 读侧 fail-open。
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
import { execFile } from 'node:child_process'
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

/** 引擎代码版本 —— 启动日志里打出来，热重载后据此确认**新代码真的生效**（不是"以为生效"）。
 *  ⚠️ 前缀 `catchup-window/3` 被 `日更自动化体检.py` 的 ⑭ 当"能力已上线"的判据（子串匹配），
 *     只许**追加**说明，不许改名；2026-11-19 P0 追加 `+ reject-only`（内存兜底文案只认 ✗）。 */
const ENGINE_CODE_VERSION = 'catchup-window/3 + skip-memory + reject-only + forslot-startedAt + over-window-alarm (2026-12-20)'

/**
 * 终态 reason 的**封闭枚举**（DEF-20261118-07）。
 *
 * 为什么要有：旧引擎的终态 record 里根本没有 `reason` 键 ⇒
 * `runs.jsonl` 336 行里 `reason` 出现 0 次 ⇒ 判据 `reason==null` **恒真**（假绿）。
 * 现在每个非 success 终态都必须带 `reason.code`，取值只能是下面这几个；
 * 生产者声明了枚举外的码（`ADATA_SKIP code=xxx`）⇒ 记 `unknown:<原文前 80 字>` 且**按 failed 记**
 * （fail-closed：不认识的码不许静默变绿）。
 */
const REASON_CODES = Object.freeze(['spawn_error', 'timeout', 'exit_nonzero', 'memory_guard', 'interrupted'])

/** 被内存守卫拒绝后：隔多久再试（分钟）/ 最多试几次。任务可用 `memoryRetryMinutes`/`memoryRetryMax` 覆盖。 */
const DEFAULT_MEMORY_RETRY_MINUTES = 15
const DEFAULT_MEMORY_RETRY_MAX = 4

/**
 * 生产者契约（P2，由 `日更机械.py` 侧实现；未实现时走下方文案兜底）：
 *
 *     ADATA_SKIP code=memory_guard mem=94.8 limit=85 avail_gb=1.6
 *
 * 独占一行、纯 ASCII、无颜色码。引擎**优先**认这一行；认到枚举外的 code ⇒ failed + `unknown:<原文>`。
 */
const SKIP_MARK_RE = /^ADATA_SKIP\s+(.+)$/m

/**
 * 兜底文案（两处都认）。
 *
 * 🔴 2026-11-19 P0：`内存守卫.check_or_die` 的这行**通过时也会打**（尾标 ` ✓`），
 *    原正则只钉 `内存自检：占用 X% / 红线 Y%` ⇒ 任何 rc≠0 的 run 只要 stdout 里路过这一行
 *    就被判成 `skipped_memory`，把真失败写成"良性跳过"。实测 `runs.jsonl` 里
 *    **14/14** 条 `reason.code=memory_guard` 全是这种假绿（自检行尾标都是 ✓，
 *    且都没有 `ADATA_SKIP` 也没有 `内存已超红线`）。
 *    ⇒ 本正则**必须钉住 `✗`**（只有拒绝行才有；`内存守卫.py:472-473` 是 `' ✓' if ok else ' ✗'`）。
 *    ⇒ 另加一道自洽闸：解析出的数字若 `memPct <= limitPct`，一律**不许**判"良性跳过"（见 classifyOutcome）。
 */
const MEM_GUARD_RE = /内存自检：占用\s*([\d.]+)%\s*\/\s*红线\s*([\d.]+)%[^\n]*✗/
const MEM_GUARD_HINT_RE = /内存已超红线/
const MEM_AVAIL_RE = /可用(?:仅)?\s*([\d.]+)\s*GB/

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

/** 本地日期 YYYYMMDD（给 `日更机械.py --catchup-since` 用，DEF-20261220-01）。 */
function yyyymmddLocal(ms) {
  if (ms === undefined || ms === null) return ''
  const d = new Date(ms)
  const pad = (n) => String(n).padStart(2, '0')
  return d.getFullYear() + pad(d.getMonth() + 1) + pad(d.getDate())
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

/* ------------------------------------------------ 跨进程单例锁（2026-12-01） */

/**
 * 单例锁文件名 / 语义（DEF-20261201-08，Lead 2026-12-01 批）。
 *
 * 为什么需要它：两个 DSH host（desktop 与 `dsh web`，或排障时另起一份）共用同一
 * `DSH_HOME` 并都启用本插件时，两个引擎各自 1s tick、按**同一份** `tasks.json` 触发
 * 同一槽位 ⇒ 真双跑；后启动者还会覆盖 `state.json`、把先启动者的 `inFlight` 对账成
 * `interrupted`。README §7.2 原先把「单实例」当架构假设 —— 这里把它变成机制。
 *
 * 判据（缺一条即红，测试见 test/engine-lock.test.mjs）：
 *   · 无锁 ⇒ 建锁（`tmp+rename` 原子写）；
 *   · 有锁、`pid` 活着且 `engineId` 不是自己 ⇒ **fail-closed 拒绝启动**（不写 `state.json`、不装调度）；
 *   · 有锁但 `pid` 已死 ⇒ 接管：旧锁改名 `engine.lock.stale-<ts>` 留证，`tookOverFrom` 记旧值；
 *   · stop/dispose 只删**自己持有**的锁（换手不误删）；
 *   · **PID 复用**（pid 活着但不是本插件）按 fail-closed 拒绝 + 人工处置，**不自动接管**。
 */
const ENGINE_LOCK_NAME = 'engine.lock'

function engineLockPath(stateDir) {
  return path.join(stateDir, ENGINE_LOCK_NAME)
}

/** pid 是否活着：`kill(pid,0)`；Windows 上无权限（EPERM）同样说明进程存在。 */
function pidAlive(pid) {
  const n = Number(pid)
  if (!Number.isInteger(n) || n <= 0) return false
  if (n === process.pid) return true
  try {
    process.kill(n, 0)
    return true
  } catch (error) {
    return error?.code === 'EPERM'
  }
}

/* ---------------------------------------------------- 终止归因（DEF-20261130-05） */

/** 本仓 CLI 的合法退出码语义；**其余一律视为异常终止**（只用于取证，不参与任何判定）。 */
const NORMAL_EXIT_CODES = new Set([0, 1, 2, 3, 4])

/**
 * 是不是**异常终止**（Windows NTSTATUS 区间 0xC0000000+，或 -1/0xFFFFFFFF）。
 *
 * 🔴 只认这两种：`ADATA_SKIP` 的跳过码可以是**任意正整数**（实测 75 = memory/disk skip），
 * 把"非 0~4"一律当异常会在每次正常跳过时都跑一次 OS 事件探针 —— 实测直接让 memory-skip ③
 * 超时变红。异常终止的形状是**无符号值落在 NTSTATUS 段**，与跳过码不重叠。
 */
export function isAbnormalTermination(code) {
  if (!Number.isInteger(code)) return false
  const u = code >>> 0
  return code === -1 || u >= 0xC0000000
}

/** 已知异常码的人读标签（只是注释性信息；判据只认"不在 NORMAL_EXIT_CODES"）。 */
const ABNORMAL_RC_LABEL = new Map([
  [4294967295, '0xFFFFFFFF（有符号 -1）'],
  [-1, '0xFFFFFFFF（有符号 -1）'],
  [3221225477, '0xC0000005（访问冲突）'],
  [-1073741819, '0xC0000005（访问冲突）'],
  [3221225786, '0xC000013A（控制台中断）'],
])

/** 引擎是否正在停用/收尾（dispose 路径会 terminate 所有在跑子进程）—— 归因用。 */
let engineStopping = false

/**
 * 异常退出码 → **终止归因**（DEF-20261130-05，2026-12-02）。
 *
 * 病灶：11-24/11-29/11-30 三次「进程族无终态终止」，其中 11-30 那轮只留下
 * `exitCode=4294967295`，**没有任何一方记下"谁杀的"** ⇒ 本单要求复现时台账能指认终止者
 * （父进程退出码 / OS 事件 / job 对象三者之一）。
 *
 * 纯函数（可自检、不碰 IO）：`ctx` 里的证据由调用方采集。
 * 判定顺序 = 更具体的证据优先：超时（自己杀的）→ 引擎收尾（自己杀的）→ OS 事件 →
 * 父链已死 → 未知异常（**如实说不知道**，不猜）。
 *
 * @param {object} record - run 记录（用 exitCode/signal/timedOut）
 * @param {object} ctx - `{enginePid, engineParentPid, engineStopping, engineParentAlive, windowsEvents}`
 * @returns {{verdict: string, why: string, exitCode: number|null, exitCodeHex: string|null, ...}}
 */
export function classifyTerminator(record, ctx = {}) {
  const code = Number.isInteger(record?.exitCode) ? record.exitCode : null
  const hex = code === null ? null : '0x' + (code >>> 0).toString(16).toUpperCase().padStart(8, '0')
  const events = Array.isArray(ctx.windowsEvents) ? ctx.windowsEvents.slice(0, 5) : []
  const ev = {
    exitCode: code,
    exitCodeHex: hex,
    knownLabel: code === null ? null : (ABNORMAL_RC_LABEL.get(code) ?? null),
    signal: record?.signal ?? null,
    timedOut: record?.timedOut === true,
    enginePid: ctx.enginePid ?? null,
    engineParentPid: ctx.engineParentPid ?? null,
    engineStopping: ctx.engineStopping === true,
    engineParentAlive: ctx.engineParentAlive ?? null,
    windowsEvents: events,
  }
  if (code !== null && NORMAL_EXIT_CODES.has(code)) {
    return { verdict: 'normal', why: '退出码在本仓 0/1/2/3/4 语义内，无需归因', ...ev }
  }
  if (ev.timedOut) {
    return { verdict: 'timeout_self', why: '引擎自己的 timeoutSec 到点杀树（timedOut=true）', ...ev }
  }
  if (ev.engineStopping) {
    return { verdict: 'engine_shutdown', why: '引擎停用/收尾时终止进程树（dispose 路径）', ...ev }
  }
  if (events.length) {
    return { verdict: 'os_event', why: 'OS 事件日志命中该进程（见 windowsEvents）', ...ev }
  }
  if (ev.engineParentAlive === false) {
    return { verdict: 'ancestor_died', why: '引擎的父进程已不在 ⇒ 疑父链/Job 随杀（引擎仍活才能记这条）', ...ev }
  }
  return {
    verdict: 'unknown_abnormal',
    why: '异常退出码，但无 OS 事件、父链仍活 ⇒ 需 Job 对象或 4689 审计（本机默认未开）',
    ...ev,
  }
}

/**
 * 采「OS 事件」证据：近 5 分钟 Application 日志里提到该进程（pid 或镜像名）的条目。
 *
 * 只读、best-effort：非 Windows / 无权限 / 超时 6s / 解析失败 ⇒ 一律返回 `[]`（不许把
 * 取证失败变成任务失败）。事件 ID 1000（应用崩溃）/1001（WER）最常见，不按 ID 过滤是为了
 * 不漏掉别的终止迹象；条目上限 5 条。
 */
export async function probeWindowsEvents(atMs, { pid = null, image = null } = {}) {
  if (process.platform !== 'win32') return []
  const since = new Date(Number(atMs || Date.now()) - 5 * 60 * 1000)
  const sinceIso = since.toISOString().slice(0, 19).replace('T', ' ')
  const needles = []
  if (Number.isInteger(Number(pid)) && Number(pid) > 0) needles.push(String(Number(pid)))
  if (image) needles.push(String(image))
  if (!needles.length) return []
  const match = needles.map((x) => x.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')
  const ps = [
    "$ErrorActionPreference='SilentlyContinue';",
    `$s=[datetime]::ParseExact('${sinceIso}','yyyy-MM-dd HH:mm:ss',$null);`,
    "$e=Get-WinEvent -FilterHashtable @{LogName='Application';StartTime=$s} -MaxEvents 60;",
    `$e | Where-Object { $_.Message -match '${match}' } | Select-Object -First 5 |`,
    "ForEach-Object { $m=($_.Message -replace '\\s+',' ');",
    "[pscustomobject]@{ts=$_.TimeCreated.ToString('yyyy-MM-dd HH:mm:ss');id=$_.Id;",
    "provider=$_.ProviderName;msg=$m.Substring(0,[Math]::Min(160,$m.Length))} } |",
    'ConvertTo-Json -Compress',
  ].join(' ')
  return await new Promise((resolve) => {
    try {
      execFile('powershell', ['-NoProfile', '-NonInteractive', '-Command', ps],
        { timeout: 6000, windowsHide: true, maxBuffer: 256 * 1024 },
        (error, stdout) => {
          if (error || !stdout || !String(stdout).trim()) return resolve([])
          try {
            const v = JSON.parse(String(stdout))
            resolve(Array.isArray(v) ? v : [v])
          } catch {
            resolve([])
          }
        })
    } catch {
      resolve([])
    }
  })
}


/**
 * 取单例锁 ⇒ `{ ok: true, tookOverFrom }` 或 `{ ok: false, holder }`。
 *
 * 坏锁文件（半截/非法 JSON）按**僵尸**处理：改名留证后接管 —— 否则一个坏文件就能让日更永久停摆。
 */
function acquireEngineLock({ stateDir, engineId, pid = process.pid, startedAt = nowMs(),
  codeVersion = ENGINE_CODE_VERSION, log = () => {} } = {}) {
  mkdirSync(stateDir, { recursive: true })
  const file = engineLockPath(stateDir)
  const meta = { engineId, pid, startedAt, codeVersion }
  let existing
  try {
    existing = readJsonFile(file)
  } catch (error) {
    log('warn', 'engine.lock 解析失败（按僵尸锁处理）: ' + String(error))
    existing = undefined
  }
  if (existing && typeof existing === 'object' && Number(existing.pid) > 0) {
    if (existing.engineId === engineId) {
      writeJsonAtomic(file, meta)          // 同一实例重复 start：刷新心跳，不判冲突
      return { ok: true, tookOverFrom: null }
    }
    if (pidAlive(existing.pid)) {
      log('error', 'engine.lock 被另一实例占用：pid=' + existing.pid + ' engineId=' + existing.engineId +
        ' startedAt=' + isoLocal(Number(existing.startedAt) || 0) + ' codeVersion=' + existing.codeVersion +
        ' ⇒ 本实例拒绝启动调度（fail-closed，不写 state.json）')
      return { ok: false, holder: existing }
    }
    const stale = file + '.stale-' + nowMs()
    try {
      renameSync(file, stale)
      log('warn', '接管僵尸锁：旧 pid=' + existing.pid + '（已不存在）⇒ 旧锁留档 ' + stale)
    } catch (error) {
      log('error', '僵尸锁留档失败（继续接管）: ' + String(error))
    }
    writeJsonAtomic(file, meta)
    return { ok: true, tookOverFrom: existing, staleFile: stale }
  }
  writeJsonAtomic(file, meta)
  return { ok: true, tookOverFrom: null }
}

/** 只删**自己**持有的锁；换手后调用返回 false（不误删新主）。 */
function releaseEngineLock(stateDir, engineId) {
  const file = engineLockPath(stateDir)
  let cur
  try {
    cur = readJsonFile(file)
  } catch {
    return false
  }
  if (!cur || typeof cur !== 'object' || cur.engineId !== engineId) return false
  try {
    unlinkSync(file)
    return true
  } catch {
    return false
  }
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

/**
 * 校验「人工补跑」的槽位参数（2026-11-16）。
 *
 * 为什么需要：`maybeCatchUp` 只补 `maxCatchUpMinutes` 窗口内**最近一次**漏跑。
 * 历史槽位（现场：2026-11-14 18:30 的 `derive-1830`，引擎停机跨过了 240 分钟窗口）
 * 永远出窗 ⇒ `日更自动化体检.py` ⑫ 恒红；缺陷单 DEF-20261115-01 ⑥4 给的唯一合规
 * 出口是「人工补跑」：由人**显式指定**被补的槽位，引擎按 `trigger=catchup` +
 * `catchUpFor=<槽位>` 记账，⑫ 才能把它认成 recovered（出口②口径）。
 *
 * 这是**受控入口**，不是第二个调度器 —— 三条 fail-closed 校验（不猜、不兜底）：
 *   ① 只接受 cron 任务且 `catchUp=once`（every 任务没有"槽位"概念）；
 *   ② 槽位必须是该任务 cron **真实命中**的那一分钟（不是任意时刻）；
 *   ③ 槽位必须在过去（未来槽位 = 还没发生的事，不能补）。
 * 通过后仍受 `runTask` 的「上一轮未结束则跳过」约束。
 *
 * @param task - 归一化后的任务定义（需含 `schedule.cron` / `catchUp`）
 * @param rawValue - 请求参数原文（毫秒时间戳）
 * @param now - 判定用的当前时刻（毫秒；测试注入）
 * @returns `{ ok: true, catchUpFor }` 或 `{ ok: false, error }`
 */
export function validateManualCatchUp(task, rawValue, now = nowMs()) {
  if (!task || task.schedule?.kind !== 'cron') {
    return { ok: false, error: '只有 cron 任务有槽位，every 任务不支持人工补跑' }
  }
  if (task.catchUp !== 'once') {
    return { ok: false, error: '该任务 catchUp 不是 once，不做槽位补跑记账' }
  }
  const text = String(rawValue ?? '').trim()
  if (text === '') return { ok: false, error: '缺少槽位参数 for=<毫秒时间戳>' }
  const catchUpFor = Number(text)
  if (!Number.isInteger(catchUpFor) || catchUpFor <= 0) {
    return { ok: false, error: '槽位必须是正整数毫秒时间戳: ' + text }
  }
  if (catchUpFor > now) {
    return { ok: false, error: '槽位不在过去（' + isoLocal(catchUpFor) + '），拒绝补跑未发生的槽位' }
  }
  const slot = new Date(catchUpFor)
  slot.setSeconds(0, 0)
  if (!task.schedule.cron.match(slot)) {
    return { ok: false, error: '不是该任务的 cron 槽位: ' + isoLocal(catchUpFor) }
  }
  return { ok: true, catchUpFor }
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
    // 被内存守卫拒绝后的重试节奏（DEF-20261118-07）。0 分钟合法（排障/测试用），缺省 15。
    // ⚠️ 这两个键必须在这里登记：normalizeTask 是白名单，不写就等于 tasks.json 里写了也不生效。
    memoryRetryMinutes: Number.isFinite(Number(raw.memoryRetryMinutes)) && Number(raw.memoryRetryMinutes) >= 0
      ? Number(raw.memoryRetryMinutes)
      : DEFAULT_MEMORY_RETRY_MINUTES,
    memoryRetryMax: Number.isFinite(Number(raw.memoryRetryMax)) && Number(raw.memoryRetryMax) >= 1
      ? Math.floor(Number(raw.memoryRetryMax))
      : DEFAULT_MEMORY_RETRY_MAX,
    dependsOn: Array.isArray(raw.dependsOn) ? raw.dependsOn.map(String) : [],
    alertOn: Array.isArray(raw.alertOn) ? raw.alertOn.map(String) : ['fail'],
    stdoutTailKiB: Number(raw.stdoutTailKiB ?? 64),
    probe: raw.probe === true,
    realTask: raw.realTask === undefined || raw.realTask === null ? null : String(raw.realTask),
  }
}

/* ---------------------------------------------------------------- 引擎 */

/**
 * P2（2026-12-01 Lead 批）：给**终态**记录打上「哪个引擎实例写的」。
 *
 * 为什么加：`runs_started.jsonl` 的启动态一直有 engineId/enginePid，终态却没有 ⇒
 * 2026-12-01 14:00 排查「两个 orchestrator 实例」时只能 join 两个账本，而 venv 转向器
 * 让一次 python 调用出现两个同 argv 的 pid，差点把「一次运行」误判成「双跑」。
 *
 * 语义（append-only，只加字段）：
 *   · `engineId` = **写这条终态的引擎实例**（`state.engine.id`；停用→启用会换实例，不是 pid）；
 *   · `enginePid` = 该实例所在 DSH 进程 pid；
 *   · `interrupted` 行的「起跑者」仍记在 `interrupted.engineIdAtStart`（可能是上一台引擎），
 *     与顶层「写这条终态的实例」是两个不同的语义，别混。
 * ⚠️ 兼容：旧记录没有这两个字段，**读侧必须 fail-open**（缺字段 = 纳入，不许因此排除记录）。
 */
export function stampEngineFields(record, engineId, enginePid) {
  if (!record || typeof record !== 'object') return record
  record.engineId = engineId
  record.enginePid = enginePid
  return record
}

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

  /* -------------------------------------------- 单例锁（跨进程，DEF-20261201-08） */
  // 🔴 取锁必须在**任何状态写入之前**：拿不到锁 ⇒ 一个字节都不写、不装调度（fail-closed）。
  const lock = acquireEngineLock({ stateDir, engineId, log })
  if (!lock.ok) {
    log('error', '本实例拒绝启动：同一 DSH_HOME 已有活着的调度引擎（见上一条 engine.lock 日志）。' +
      '处置：确认那个 DSH host 是否还该跑；若确属残留，先停掉它、删除 ' + engineLockPath(stateDir) +
      ' 后重启本插件（PID 复用也按此人工处置，不自动接管）')
    return { refused: true, reason: 'engine_locked', holder: lock.holder, stop() {} }
  }

  /**
   * 终态账本的**唯一写入口**（P2，2026-12-01）：先断言两个归因字段，再 append。
   * 缺字段只记 error 不抛 —— 账本不能因为一条断言就丢掉终态；但 error 会让它
   * 在 `scheduler.log` 里可查（真发生时 = 有新的写入口绕过了 `stampEngineFields`）。
   */
  const appendTerminalRecord = (record) => {
    if (!record?.engineId || !record?.enginePid) {
      log('error', `终态记录缺 engineId/enginePid（task=${record?.task} run=${record?.runId}）`
        + ' —— 违反 P2 契约：归因字段必须由 stampEngineFields 写入')
    }
    appendFileSync(runsLedger, JSON.stringify(record) + '\n', 'utf8')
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
  // 僵尸锁接管留痕：旧持有者是谁（谁把引擎留在了半路），供人工判读，不进业务账本
  if (lock.tookOverFrom) state.engine.tookOverFrom = lock.tookOverFrom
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

  /**
   * 漏跑补跑：算上次基线到现在错过的次数，按策略决定是否补一次。
   *
   * 🔴 窗口基准 = **最近一个已错过的槽位**，不是 `lastScheduledAt`（2026-11-15 修）：
   *    · 旧写法用 `now - lastScheduledAt <= maxCatchUpMinutes` 判窗口。基线是"上次落账
   *      的时刻"，不是"错过的槽位" ⇒ 引擎停机一旦超过窗口，基线就落在窗口外，
   *      **连刚刚错过的那一次也一起丢掉**。现场：2026-11-14 18:30 的 `derive-1830`
   *      （窗口 240 分钟），引擎 19:25 才重启，距该槽位仅 55 分钟，但基线停在 11-13
   *      18:30（约 25 小时前）⇒ 判"超窗不补"，`日更自动化体检.py` ⑫ 判红。
   *    · 补跑策略的本意是"只补窗口内**最近一次**"（`catchUp=once` + `maxCatchUpMinutes`）：
   *      该量的是"错过的槽位离现在多久"，不是"上次落账离现在多久"。
   *    · 窗口外的漏跑**仍然不补**（`lastMissed` 照旧计数、`skipped` 留痕）——
   *      这不是"永远补"，只是把窗口的基准改对了。
   *
   * 计数口径**保持不变**（别顺手改触发频率）：
   *   · cron = `(lastScheduledAt, now]` 内匹配的分钟数（从基线后一分钟起逐分探测）；
   *   · every = `floor((now-from)/interval) - 1`（旧实现）。
   * `lastMissedAt`（窗口判据用）与计数同源：
   *   · cron = 探测循环里**最后一个**匹配分钟；
   *   · every = `from + k * interval`（`k = floor((now-from)/interval)` = 区间内最后一个
   *     槽位；`missed=0` 时不会被用到）。
   */
  const maybeCatchUp = (task, rt, st) => {
    if (task.catchUp !== 'once') return
    const from = st.lastScheduledAt
    if (!from || !Number.isFinite(from)) return
    const now = nowMs()
    let missed = 0
    let lastMissedAt = null
    let firstMissedAt = null
    if (task.schedule.kind === 'every') {
      const intervalMs = task.schedule.seconds * 1000
      const k = Math.floor((now - from) / intervalMs)
      missed = k - 1
      if (k >= 1) lastMissedAt = from + k * intervalMs
      if (k >= 2) firstMissedAt = from + intervalMs
    } else {
      const probe = new Date(from)
      probe.setSeconds(0, 0)
      for (let i = 0; i < 5000; i += 1) {
        probe.setMinutes(probe.getMinutes() + 1)
        if (probe.getTime() > now) break
        if (task.schedule.cron.match(probe)) {
          missed += 1
          if (firstMissedAt === null) firstMissedAt = probe.getTime()
          lastMissedAt = probe.getTime()
        }
      }
    }
    rt.lastMissed = Math.max(0, missed)
    const windowMs = task.maxCatchUpMinutes * 60_000
    const inWindow = rt.lastMissed > 0 && lastMissedAt !== null && now - lastMissedAt <= windowMs
    if (inWindow) {
      rt.pendingCatchUp = true
      // 补跑记录必须挂回**被补的那个槽位**：`日更自动化体检.py` ⑫ 只认 `catchUpFor`
      // 关联的补跑成功（容差 ±180 分）。窗口 240/360 分钟 > 容差 ⇒ 不挂 `catchUpFor`
      // 的话，补跑明明成功了 ⑫ 仍会判"槽位未触发"（假红）。
      rt.catchUpFor = lastMissedAt
      log('info', `${task.id}: 检测到漏跑 ${rt.lastMissed} 次，最近一次 ${isoLocal(lastMissedAt)}`
        + `（距现在 ${humanMs(now - lastMissedAt)}，补跑窗口 ${task.maxCatchUpMinutes} 分钟）`
        + '，按 catchUp=once 补跑一次')
    } else if (rt.lastMissed > 0) {
      const detail = lastMissedAt === null
        ? ''
        : `，最近一次 ${isoLocal(lastMissedAt)}（距现在 ${humanMs(now - lastMissedAt)}）`
      // 🔴 2026-12-20（DEF-20261220-01）：超窗不补 = **明确的告警 + 一条补数命令**（原先只有一句
      //    "不补"，5 天积压被重启后静默吞掉，没人知道该怎么补）。
      const sinceDay = yyyymmddLocal(firstMissedAt ?? lastMissedAt ?? from)
      const catchupCommand = `E:\\A-data\\.venv\\Scripts\\python.exe E:\\A-data\\scripts\\v2\\日更机械.py --catchup-since ${sinceDay} --dry-run`
      log('warn', `${task.id}: 漏跑 ${rt.lastMissed} 次${detail} 已超出补跑窗口（${task.maxCatchUpMinutes} 分钟），不补`
        + ` ⇒ [超窗漏跑·需人工补数] 补数计划：${catchupCommand}`)
      st.lastRun = { ...(st.lastRun ?? {}), status: 'skipped', note: '漏跑 ' + rt.lastMissed + ' 次超窗未补', at: nowMs() }
      try {
        appendFileSync(alertsLedger, JSON.stringify({
          at: nowMs(),
          atLocal: isoLocal(nowMs()),
          task: task.id,
          runId: null,
          status: 'missed_over_window',
          reason: {
            code: 'missed_over_window',
            msg: `漏跑 ${rt.lastMissed} 次已超出补跑窗口（${task.maxCatchUpMinutes} 分钟）未补`
              + ` ⇒ 补数计划：${catchupCommand}`,
          },
          missed: rt.lastMissed,
          firstMissedAt,
          lastMissedAt,
          catchupCommand,
        }) + '\n', 'utf8')
      } catch (error) {
        log('error', 'alerts.jsonl 追加失败: ' + String(error))
      }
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
        rt = {
      id: task.id,
      nextFire: null,
      running: false,
      pendingCatchUp: false,
      catchUpFor: null,
      /** 延后补跑的时间点（ms）：被内存守卫拒绝后设上，未到点 fireIfDue 直接 return。 */
      catchUpAt: null,
      /** 本轮延后补跑已经试了几次（不落 state 的那份计数在 st.deferred.tries）。 */
      deferredTries: 0,
      lastMissed: 0,
      currentRun: null,
    }
        runtime.set(task.id, rt)
      }
      rt.nextFire = computeNext(task, nowMs())
      if (st.lastScheduledAt === null || st.lastScheduledAt === undefined) {
        // 首次见到：以当下为基线，不回补历史
        st.lastScheduledAt = nowMs()
      } else if (!st.inFlight) {
        // 有在飞记录（上次引擎留下的 start 无 finish）⇒ **交给 reconcileInflight() 判**：
        // 它按"被中断的那个槽位"决定补不补。这里先不判，否则 every 类任务会把中断之后的
        // 槽位也数成"漏跑"，让一次超窗的中断被"另一次补跑"绕过（既有回归用例④钉着）。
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

  /** 输出尾的最后一条非空行（reason.msg 的人读部分）。 */
  const lastNonEmptyLine = (text, max = 300) => {
    const lines = String(text ?? '')
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean)
    const line = lines.length > 0 ? lines[lines.length - 1] : ''
    return line.length > max ? line.slice(0, max) + '…' : line
  }

  /**
   * 输出尾里"最像失败原因"的一行（fallback 用）。
   *
   * 为什么不直接取最后一条非空行：日更机械这类生产者的收尾是一片 `====` 分隔线和汇总表，
   * 最后一行常常是装饰 ⇒ `reason.msg` 变成 `=====`，⑫/告警里等于没说。
   * 从下往上找命中关键词的行；一条都不命中才退回最后一条非空行（不编造）。
   */
  const lastMeaningfulLine = (text, max = 300) => {
    const lines = String(text ?? '')
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean)
    const re = /(结论|FAIL|失败|错误|异常|超时|Traceback|Error|errno|rc=|不启动)/
    for (let i = lines.length - 1; i >= 0; i -= 1) {
      const line = lines[i]
      if (re.test(line)) return line.length > max ? line.slice(0, max) + '…' : line
    }
    return lastNonEmptyLine(text, max)
  }

  /**
   * 终态判定 + 理由归类（DEF-20261118-07）。
   *
   * 判定顺序**不许乱**：
   *   1. spawnError / timedOut —— 引擎自己知道的原因，最优先（此时进程可能根本没起来）；
   *   2. rc===0 ⇒ success（**不带 reason**，成功不需要理由）；
   *   3. 机器标记 `ADATA_SKIP code=…`（生产者契约）：`memory_guard` ⇒ `skipped_memory`；枚举外 ⇒ failed；
   *   4. 兜底文案 `内存自检：占用 X% / 红线 Y%`、`内存已超红线` ⇒ `skipped_memory`；
   *   5. 其余 ⇒ `exit_nonzero`，msg 取 stderr 尾行（空则 stdout 尾行）。
   *
   * 🔴 `skipped_memory` 与 `failed` 的区别是**语义**，不是宽松：被内存守卫拒绝说明这次根本没跑，
   *    数据没动、业务没失败 ⇒ 不该记 fail、不该消费 `catchUp=once`、也不该耗尽 retries。
   */
  const classifyOutcome = (record) => {
    if (record.spawnError) {
      return { status: 'spawn_error', reason: { code: 'spawn_error', msg: String(record.spawnError).slice(0, 300) } }
    }
    if (record.timedOut) {
      return {
        status: 'timeout',
        reason: {
          code: 'timeout',
          msg: `超时被杀（timeoutSec 到点，整棵进程树终止；rc=${record.exitCode ?? 'null'}）`,
        },
      }
    }
    if (record.exitCode === 0) return { status: 'success', reason: null }
    const stdout = String(record.stdoutTail ?? '')
    const stderr = String(record.stderrTail ?? '')
    const mark = SKIP_MARK_RE.exec(stdout) ?? SKIP_MARK_RE.exec(stderr)
    if (mark) {
      const kv = {}
      for (const token of mark[1].trim().split(/\s+/)) {
        const eq = token.indexOf('=')
        if (eq > 0) kv[token.slice(0, eq)] = token.slice(eq + 1)
      }
      const code = String(kv.code ?? '').trim()
      const num = (value) => {
        const parsed = Number(value)
        return Number.isFinite(parsed) ? parsed : null
      }
      if (!REASON_CODES.includes(code)) {
        return {
          status: 'failed',
          reason: {
            code: 'unknown:' + mark[0].trim().slice(0, 80),
            msg: '生产者声明了引擎不认识的跳过码（引擎枚举=' + REASON_CODES.join('/') + '）：'
              + mark[1].trim().slice(0, 160),
          },
        }
      }
      if (code === 'memory_guard') {
        const memPct = num(kv.mem)
        const limitPct = num(kv.limit)
        const availGb = num(kv.avail_gb)
        return {
          status: 'skipped_memory',
          reason: {
            code: 'memory_guard',
            msg: `memory_guard: ${memPct ?? '?'}% > ${limitPct ?? '?'}%（可用 ${availGb ?? '?'} GB）`,
            memPct,
            limitPct,
            availGb,
          },
        }
      }
      // 其它已知码（目前只有 interrupted 由对账路径产生，不会来自生产者）：照抄码但按 failed 记
      return {
        status: 'failed',
        reason: { code, msg: lastNonEmptyLine(stderr) || lastNonEmptyLine(stdout) || `rc=${record.exitCode}` },
      }
    }
    const guard = MEM_GUARD_RE.exec(stdout) ?? MEM_GUARD_RE.exec(stderr)
    const hinted = MEM_GUARD_HINT_RE.test(stdout) || MEM_GUARD_HINT_RE.test(stderr)
    if (guard || hinted) {
      const memPct = guard ? Number(guard[1]) : null
      const limitPct = guard ? Number(guard[2]) : null
      const avail = MEM_AVAIL_RE.exec(stdout)
      const availGb = avail ? Number(avail[1]) : null
      // 自洽闸（fail-closed，2026-11-19 P0）：兜底文案是**不可信文本**，数字自相矛盾
      // （占用 ≤ 红线）就绝不可能是"被守卫拒绝" ⇒ 不许降级成良性跳过，按真实失败记。
      // 宁可偶发一次假红，也不许把真失败洗成 skipped_memory（那会连带骗过 ⑫/⑭）。
      const contradictory = Number.isFinite(memPct) && Number.isFinite(limitPct) && memPct <= limitPct
      if (contradictory) {
        return {
          status: 'failed',
          reason: {
            code: 'exit_nonzero',
            msg: '判据自相矛盾：兜底文案里的数字是占用 ' + String(memPct) + '% ≤ 红线 '
              + String(limitPct) + '%，不可能是"被内存守卫拒绝" ⇒ 按真实失败记（rc='
              + String(record.exitCode) + '）；尾行：'
              + (lastNonEmptyLine(stderr) || lastNonEmptyLine(stdout) || '—'),
            exitCode: record.exitCode,
            signal: record.signal ?? null,
            contradiction: true,
          },
        }
      }
      return {
        status: 'skipped_memory',
        reason: {
          code: 'memory_guard',
          msg: `memory_guard: ${memPct ?? '?'}% > ${limitPct ?? '?'}%（可用 ${availGb ?? '?'} GB）`,
          memPct,
          limitPct,
          availGb,
        },
      }
    }
    return {
      status: 'failed',
      reason: {
        code: 'exit_nonzero',
        msg: lastMeaningfulLine(stderr) || lastMeaningfulLine(stdout) || `rc=${record.exitCode}`,
        exitCode: record.exitCode,
        signal: record.signal ?? null,
      },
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
    // P2（2026-12-01）：终态也要能自证「哪台引擎写的」——不再依赖 join 启动态账本。
    stampEngineFields(record, engineId, process.pid)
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
          // 🔴 2026-11-20（Lead m00819 批，**只加证据、不参与任何判定**）：
          //    引擎代码版本随启动态一起落盘。用途 = 事后能问"这条记录是**哪版引擎**
          //    写的"（例：`reject-only` 之前的 MEN_GUARD 记账口径与现在不同，
          //    `日更自动化体检.py` ⑭b 若按"当前引擎版本"收窄窗口需要这个字段）。
          //    ⚠️ 兼容：**旧记录没有这个字段** ⇒ 读侧一律 fail-open（缺字段=纳入全量，
          //    绝不因为"读不到版本"而把记录排除掉）。`runs.jsonl` 终态暂无此字段。
          codeVersion: ENGINE_CODE_VERSION,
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
    // 🔴 2026-12-02（DEF-20261130-05）：**异常终止必须留下"谁杀的"证据**。
    //    11-30 那轮只记了 `exitCode=4294967295`，事后无从归因 ⇒ 本单要求复现时台账能指认
    //    终止者（父进程退出码 / OS 事件 / job 对象三者之一）。只在 `isAbnormalTermination`
    //    （NTSTATUS 段 / -1）时采证据并写进终态 `terminator`；**ADATA_SKIP 的跳过码不取证**
    //    （实测：把"非 0~4"全当异常会让 memory-skip ③ 因探针超时变红）。
    if (record.spawnError === null && isAbnormalTermination(record.exitCode)) {
      const parentPid = process.ppid
      const events = await probeWindowsEvents(Date.now(), {
        image: (() => { try { return path.basename(executable) } catch { return null } })(),
      })
      record.terminator = classifyTerminator(record, {
        enginePid: process.pid,
        engineParentPid: parentPid,
        engineStopping,
        engineParentAlive: pidAlive(parentPid),
        windowsEvents: events,
      })
      log('warn', `${task.id}(${runId}) 异常退出码 ${record.exitCode}（${record.terminator.exitCodeHex}）`
        + ` ⇒ 终止归因=${record.terminator.verdict}：${record.terminator.why}`)
    }
    // 🔴 终态 + 理由**先算出来**再写 run 日志：人读日志里也要能看到 status/reason
    //    （否则出了问题只能去 runs.jsonl 里翻，而 runs.jsonl 是机器格式）。
    const verdict = classifyOutcome(record)
    record.status = verdict.status
    record.reason = verdict.reason
    record.endedAt = nowMs()
    record.durationMs = record.endedAt - startedAt
    try {
      writeFileSync(
        logPath,
        [
          '# task=' + task.id + ' run=' + runId + ' trigger=' + trigger,
          '# argv=' + JSON.stringify([executable, ...task.command.args]),
          '# cwd=' + task.command.cwd + ' startedAt=' + isoLocal(startedAt),
          '# spawnError=' + (record.spawnError ?? ''),
          '# exitCode=' + (record.exitCode ?? 'null') + ' timedOut=' + record.timedOut
            + ' status=' + record.status,
          '# reason=' + JSON.stringify(record.reason),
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
        // 被内存守卫拒绝 ⇒ 这次**根本没跑**（机器状态问题）⇒ 不吃重试配额：
        // 重试留给"内存回落后的下一轮"（见下面的 deferred 逻辑），否则 retries=2 会在
        // 同一个内存高压窗口里把 3 次重试全烧光，且每次都写一条 failed。
        if (record.status === 'success' || record.status === 'skipped_memory') break
      }
      rt.currentRun = record
      st.lastRun = record
      if (record.status === 'success') {
        st.counters.success += 1
        // 真跑成 ⇒ 延后的补跑目标已达成：清 deferred、重试计数归零
        if (st.deferred) st.deferred = null
        rt.deferredTries = 0
        rt.catchUpAt = null
      } else if (record.status === 'timeout') st.counters.timeout += 1
      else if (record.status === 'skipped_memory') st.counters.skipped += 1   // 机器状态问题，不算业务失败
      else st.counters.fail += 1
      try {
        appendTerminalRecord(record)
      } catch (error) {
        log('error', 'runs.jsonl 追加失败: ' + String(error))
      }
      // 终态已落账 ⇒ 清在飞（只清自己这条：重试时 record.runId 带 `.i` 后缀，按基准配对）
      if (st.inFlight && baseRunId(st.inFlight.runId) === baseRunId(record.runId)) {
        st.inFlight = null
      }
      // 🔴 被内存守卫拒绝 ≠ 业务失败（DEF-20261118-07）：**不消费 catchUp=once、不耗 retries**，
      //    内存回落后自动再试一次；`st.deferred` 落 state.json ⇒ 重启也能续补（见 resumeDeferred）。
      //    ⚠️ 回挂后仍然受 maxCatchUpMinutes 窗口约束（窗口是策略，不放宽）。
      let alertThis = record.status !== 'success'
      if (record.status === 'skipped_memory') {
        // 0 分钟 = 下一个 tick 就重试（测试与"人工喊一嗓子"用；生产默认 15 分钟）
        const retryMinutes = Math.max(0, Number(task.memoryRetryMinutes ?? DEFAULT_MEMORY_RETRY_MINUTES))
        const retryMax = Math.max(1, Number(task.memoryRetryMax ?? DEFAULT_MEMORY_RETRY_MAX))
        const tries = Number(rt.deferredTries ?? 0) + 1
        rt.deferredTries = tries
        // 归位口径（2026-11-19 Lead 批）：延后重试**属于它原来那一轮尝试的那个槽位**。
        // 调度轮的 `catchUpFor` 本来就是 null，若这里再回退到 null ⇒ `deferred.forSlot` 失去意义、
        // ⑫ 的 `recovered`（靠 catchUpFor 归位）恒假 ⇒ 补跑成功也认不出来（假红）。
        // ⇒ 最后一级回退到 `record.startedAt`（本次尝试的真实起点），不再回 null。
        const forSlot = catchUpFor ?? record.catchUpFor ?? record.startedAt
        const windowMs = Math.max(1, Number(task.maxCatchUpMinutes ?? 0)) * 60_000
        const slotOk = forSlot === null || (nowMs() + retryMinutes * 60_000 - forSlot) <= windowMs
        if (task.catchUp === 'once' && tries <= retryMax && slotOk) {
          rt.pendingCatchUp = true
          rt.catchUpFor = forSlot
          rt.catchUpAt = nowMs() + retryMinutes * 60_000
          st.deferred = {
            code: 'memory_guard',
            forSlot,
            at: rt.catchUpAt,
            tries,
            memPct: record.reason?.memPct ?? null,
            availGb: record.reason?.availGb ?? null,
            retryMinutes,
          }
          alertThis = tries === 1                 // 首条告警，中间静默（runs.jsonl 每轮照落账）
          log('warn', `${task.id}: 被内存守卫拒绝（${record.reason?.msg ?? '—'}）`
            + ` ⇒ 不消费 catchUp=once，${retryMinutes} 分钟后重试（第 ${tries}/${retryMax} 次，`
            + `原槽位 ${forSlot === null ? '—' : isoLocal(forSlot)}）`)
        } else {
          rt.pendingCatchUp = false
          rt.catchUpFor = null
          rt.catchUpAt = null
          st.deferred = null
          const giveUp = `内存守卫连续拒绝 ${tries} 次${slotOk ? '' : '，且已超出补跑窗口'}`
            + ' ⇒ 放弃自动补跑，数据缺口需人工处理'
          st.lastRun = { ...record, note: giveUp }
          alertThis = true                        // 放弃时再告警一次（末条）
          log('warn', `${task.id}: ${giveUp}`)
        }
      }
      if (alertThis && task.alertOn.includes('fail')) {
        try {
          appendFileSync(
            alertsLedger,
            JSON.stringify({
              at: nowMs(),
              atLocal: isoLocal(nowMs()),
              task: task.id,
              runId: record.runId,
              status: record.status,
              reason: record.reason ?? null,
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
        /** 顶层 reason（DEF-20261118-07 统一口径）：与下面 interrupted 对象并存，账本每行都能一眼看出原因。 */
        reason: { code: 'interrupted', msg: 'start_without_finish' },
        interrupted: {
          reason: 'start_without_finish',
          source,
          detectedAt,
          engineIdAtStart: start.engineId ?? null,
          enginePidAtStart: start.enginePid ?? null,
          note: '引擎重启时该次运行有 start 记录、无终态（子进程随旧引擎/DSH 进程一起被杀）',
        },
      }
      // P2（2026-12-01）：顶层 engineId/enginePid = **写这条终态的**本实例；
      // 起跑者是上一台引擎这件事仍由 `interrupted.engineIdAtStart` 表达（两个语义别混）。
      stampEngineFields(record, engineId, process.pid)
      try {
        appendTerminalRecord(record)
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
      // 被内存守卫拒绝后的**延后补跑**：时间未到就什么都不动（不推进 nextFire、不清旗标、
      // 不消耗 catchUpFor），否则 once 又被吃掉了 —— 这正是 DEF-20261118-07 的病灶。
      if (rt.catchUpAt !== null && rt.catchUpAt !== undefined && nowMs() < rt.catchUpAt) return
      rt.pendingCatchUp = false
      rt.catchUpAt = null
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

  /**
   * 重启续补（DEF-20261118-07）：上一实例因内存守卫被拒、把延后补跑记在 `state.deferred` 的任务，
   * 起来后接着等。没有这一步，"重启能续补"就只是句口号 —— 内存回落往往就跨一次 DSH 重启。
   */
  const resumeDeferred = () => {
    let armed = 0
    for (const task of tasks) {
      const st = taskState(task.id)
      const rt = runtime.get(task.id)
      const def = st.deferred
      if (!def || !rt) continue
      if (task.catchUp !== 'once') {
        st.deferred = null
        continue
      }
      const at = Number(def.at)
      const forSlot = def.forSlot ?? null
      const windowMs = Math.max(1, Number(task.maxCatchUpMinutes ?? 0)) * 60_000
      const expired = forSlot !== null && Number.isFinite(at) && at - forSlot > windowMs
      if (!Number.isFinite(at) || expired) {
        st.deferred = null
        log('warn', `${task.id}: 延后的补跑已失效（${Number.isFinite(at) ? '超出补跑窗口' : 'at 字段坏了'}）⇒ 丢弃`)
        continue
      }
      rt.pendingCatchUp = true
      rt.catchUpFor = forSlot
      rt.catchUpAt = at
      rt.deferredTries = Number(def.tries) || 0
      armed += 1
      log('info', `${task.id}: 续补内存守卫延后的补跑（原槽位 ${forSlot === null ? '—' : isoLocal(forSlot)}，`
        + `${isoLocal(at)} 后再试，已试 ${rt.deferredTries} 次）`)
    }
    persist()
    return armed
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
      '令牌在 <code>' + esc(tokenFile) + '</code>。动作：<code>run|pause|resume|reload</code>；人工补跑过期槽位：<code>catchup&amp;for=&lt;槽位毫秒&gt;</code>（受控：cron 真命中 + 在过去）。</p>',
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
        const def = st.deferred
        if (def) {
          // 🔴 恢复时**不丢**内存守卫的延后补跑（否则手滑 resume 一次就把缺口一起丢了）
          rt.pendingCatchUp = true
          rt.catchUpFor = def.forSlot ?? null
          rt.catchUpAt = Number(def.at) || nowMs()
          rt.deferredTries = Number(def.tries) || 0
        } else {
          rt.pendingCatchUp = false
          rt.catchUpFor = null
          rt.catchUpAt = null
          rt.deferredTries = 0
        }
      }
      persist()
      log('info', `${taskId}: 已恢复（手动）`)
      return { ok: true, action, task: taskId, paused: false }
    }
    if (action === 'catchup') {
      // 人工补跑（缺陷单 DEF-20261115-01 ⑥4 授权的唯一出口）：显式指定被补槽位。
      // 与 action=run 的区别只有两点：trigger 记 catchup、账本挂 catchUpFor=槽位。
      // 槽位校验见 validateManualCatchUp（cron 真命中 + 在过去 + catchUp=once）。
      const verdict = validateManualCatchUp(task, params.get('for'), nowMs())
      if (!verdict.ok) return { ok: false, action, task: taskId, error: verdict.error }
      if (st.paused === true) return { ok: false, action, task: taskId, error: '任务已暂停，先 resume' }
      log('warn', `${taskId}: 人工补跑槽位 ${isoLocal(verdict.catchUpFor)}`
        + `（不受 ${task.maxCatchUpMinutes} 分钟自动补跑窗口限制；trigger=catchup，账本 catchUpFor=该槽位）`)
      void runTask(task, 'catchup', verdict.catchUpFor)
      return {
        ok: true,
        action,
        task: taskId,
        trigger: 'catchup',
        catchUpFor: verdict.catchUpFor,
        catchUpForLocal: isoLocal(verdict.catchUpFor),
        note: '已排入（异步执行，几秒后可见结果）',
      }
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
  // 对账之后再续补一次：内存守卫把补跑延后的任务要在这里接上（同样不许拦住调度）
  try {
    const armed = resumeDeferred()
    if (armed > 0) log('warn', `续补延后：${armed} 条任务因内存守卫被拒后仍在等重试`)
  } catch (error) {
    log('error', '续补延后失败（调度继续启动）: ' + String(error))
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
    // 停用/收尾：先置旗标再杀子进程 —— 归因要能区分「引擎自己杀的」与「外部杀的」。
    engineStopping = true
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

  // 单例锁：停用时只删**自己持有**的那把（换手后不误删新主）
  ctx.effect(() => () => {
    try {
      releaseEngineLock(stateDir, engineId)
    } catch {
      /* 停用清理失败不改变其它清理 */
    }
  }, 'dsh-data-daily: release engine.lock on dispose')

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
      // 单例锁：stop 也放锁（只删自己那份）；dispose 里的同名调用是幂等兜底
      try {
        releaseEngineLock(stateDir, engineId)
      } catch {
        /* 放锁失败不改变 stop 语义 */
      }
    },
  }
}
