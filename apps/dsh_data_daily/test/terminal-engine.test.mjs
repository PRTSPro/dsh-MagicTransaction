/**
 * dsh-data-daily 终态归因字段回归（P2，2026-12-01 Lead 批）。
 *
 * 跑法：`node --test apps/dsh_data_daily/test/terminal-engine.test.mjs`
 *
 * 为什么要这组用例：2026-12-01 14:00 排查「两个 orchestrator 实例」时，终态账本
 * 不带 engineId/enginePid ⇒ 只能 join `runs_started.jsonl`；而 `C:\adata-venv\Scripts\python.exe`
 * 是 venv 转向器（一次调用 = 转向器父进程 + 真解释器子进程，两行命令行逐字相同），
 * 差点把「一次运行」误判成「双跑」。补上字段后，单看 `runs.jsonl` 就能归因。
 *
 * 判据（缺一条即红）：
 *   · 正常调度写出的终态带 `engineId` / `enginePid`，且与 `state.engine` 一致；
 *   · 重启对账写出的 `interrupted` 终态也带这两个字段，且 `interrupted.engineIdAtStart`
 *     仍指向「起跑的那台旧引擎」（两个语义不许混成一个）；
 *   · `stampEngineFields` 只加字段、不动其它内容，重复打是幂等的。
 *
 * ⚠️ 全部跑在临时 DSH_HOME（mkdtemp），**不读写真实** `C:\Users/<user>\.dsh` 状态。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { stampEngineFields, start } from '../engine.js'

const NOW = Date.now()
const MIN = 60_000
const HOUR = 60 * MIN
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

/* ------------------------------------------------------------ 夹具工具 */

function writeJsonl(file, rows) {
  writeFileSync(file, rows.map((row) => JSON.stringify(row)).join('\n') + (rows.length ? '\n' : ''), 'utf8')
}

function readJsonl(file) {
  if (!existsSync(file)) return []
  return readFileSync(file, 'utf8')
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => JSON.parse(line))
}

function readJson(file) {
  return JSON.parse(readFileSync(file, 'utf8'))
}

/** 假 ctx：只实现 engine.js 真正用到的服务（缺一个就该红，别静默降级）。 */
function makeCtx(spawnImpl) {
  const disposers = []
  return {
    logger: { info() {}, warn() {}, error() {} },
    effect(fn) {
      const disposer = fn()
      if (typeof disposer === 'function') disposers.push(disposer)
      return disposer
    },
    webServer: { register() { return () => {} } },
    connection: { requestRejection() { return undefined } },
    subprocess: { resolveExecutable: async (exe) => exe, spawn: spawnImpl },
    clientModules: { graph: () => null },
    disposeAll() {
      while (disposers.length > 0) {
        const disposer = disposers.pop()
        try {
          disposer()
        } catch {
          /* 停用时清理失败不改变断言 */
        }
      }
    },
  }
}

/** 立即成功退出的假子进程（进程树/输出/spill 不在本用例的判据里）。 */
function okSpawn() {
  return () => ({
    terminate() {},
    done: Promise.resolve({ exitCode: 0, signal: null }),
    collected: {
      stdout: { readFrom: () => ({ text: '' }) },
      stderr: { readFrom: () => ({ text: '' }) },
    },
  })
}

function taskDef(id, opts = {}) {
  return {
    id,
    title: id,
    enabled: true,
    // 缺省 every 3600s：nextFire 恒在未来，测试期间不会自己起进程；
    // seconds:5（引擎下限）用于"正常调度"用例（到点真起一次假子进程）。
    schedule: { kind: 'every', seconds: opts.seconds ?? 3600 },
    command: { exe: 'C:\\fake\\python.exe', args: ['fake.py'], cwd: 'C:\\fake' },
    timeoutSec: 60,
    retries: 0,
    retryDelaySec: 0,
    catchUp: opts.catchUp ?? 'once',
    maxCatchUpMinutes: opts.maxCatchUpMinutes ?? 240,
  }
}

function taskStateRow(opts = {}) {
  return {
    paused: false,
    lastScheduledAt: opts.lastScheduledAt ?? NOW - 10 * MIN,
    lastRun: opts.lastRun ?? {
      status: 'success',
      startedAt: NOW - 28 * HOUR,
      at: NOW - 28 * HOUR,
      endedAt: NOW - 28 * HOUR,
      exitCode: 0,
      durationMs: 1000,
    },
    counters: { success: 1, fail: 0, timeout: 0, skipped: 0 },
    inFlight: opts.inFlight ?? null,
    interrupted: null,
  }
}

function startRecord(id, runId, startedAt) {
  return {
    kind: 'start',
    runId,
    task: id,
    trigger: 'schedule',
    startedAt,
    engineId: 'old-engine-instance',
    enginePid: 11111,
    catchUpFor: null,
    logPath: 'C:\\fake\\run.log',
  }
}

/** 建临时 DSH_HOME + tasks/state/账本；返回路径。 */
function fixture({ tasks, stateTasks, starts = [], runs = [] }) {
  const root = mkdtempSync(path.join(os.tmpdir(), 'dd-terminal-'))
  const stateDir = path.join(root, 'storages', 'data-daily')
  mkdirSync(path.join(stateDir, 'runs'), { recursive: true })
  const tasksFile = path.join(root, 'tasks.json')
  writeFileSync(tasksFile, JSON.stringify({ schema: 1, tasks }, null, 2), 'utf8')
  writeFileSync(path.join(stateDir, 'state.json'), JSON.stringify({
    schema: 1,
    updatedAt: NOW,
    tasks: stateTasks,
    engine: { id: 'old-engine-instance', pid: 11111, startedAt: NOW - 4 * HOUR, codeVersion: 'old' },
  }, null, 2), 'utf8')
  writeJsonl(path.join(stateDir, 'runs.jsonl'), runs)
  writeJsonl(path.join(stateDir, 'runs_started.jsonl'), starts)
  return {
    root,
    stateDir,
    tasksFile,
    runsFile: path.join(stateDir, 'runs.jsonl'),
    startsFile: path.join(stateDir, 'runs_started.jsonl'),
    stateFile: path.join(stateDir, 'state.json'),
  }
}

function withEnv(fn) {
  const prevHome = process.env.DSH_HOME
  let fx = null
  try {
    return Promise.resolve(fn((v) => { fx = v; return v })).finally(() => {
      if (prevHome === undefined) delete process.env.DSH_HOME
      else process.env.DSH_HOME = prevHome
      if (fx?.root) rmSync(fx.root, { recursive: true, force: true })
    })
  } catch (error) {
    if (prevHome === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = prevHome
    if (fx?.root) rmSync(fx.root, { recursive: true, force: true })
    throw error
  }
}

async function boot(fx) {
  process.env.DSH_HOME = fx.root
  const ctx = makeCtx(okSpawn())
  const handle = await start(ctx, { tasksFile: fx.tasksFile })
  return { ctx, handle }
}

/* ---------------------------------------------------------------- 用例 */

test('stampEngineFields：只加两个归因字段，不动其它内容', () => {
  const record = { runId: 'r1', task: 't', status: 'success', catchUpFor: null, stdoutTail: '' }
  const out = stampEngineFields(record, 'engine-A', 12345)
  assert.equal(out, record, '原地打字段并返回同一条记录')
  assert.equal(record.engineId, 'engine-A')
  assert.equal(record.enginePid, 12345)
  assert.equal(record.status, 'success', '不许碰终态判定字段')
  assert.equal(record.catchUpFor, null, '补跑归位字段不许被改')
  assert.deepEqual(Object.keys(record).sort(),
    ['catchUpFor', 'engineId', 'enginePid', 'runId', 'status', 'stdoutTail', 'task'])
})

test('stampEngineFields：重复打是幂等的（覆盖为最新实例，不产生多余键）', () => {
  const record = { runId: 'r2' }
  stampEngineFields(record, 'engine-A', 1)
  stampEngineFields(record, 'engine-B', 2)
  assert.equal(record.engineId, 'engine-B')
  assert.equal(record.enginePid, 2)
  assert.deepEqual(Object.keys(record).sort(), ['engineId', 'enginePid', 'runId'])
})

test('正常调度的终态带 engineId/enginePid，且与 state.engine 一致', async () => {
  await withEnv(async (capture) => {
    const fx = capture(fixture({
      // every 的 seconds 由引擎校验为 ≥ 5（更小的值会整份 tasks.json 装载失败，不是本用例的判据）
      tasks: [taskDef('p2-probe', { seconds: 5 })],
      stateTasks: {},
    }))
    const { ctx, handle } = await boot(fx)
    await sleep(7000) // 至少一个 tick + 一次 spawn 收尾（5s 槽位 + 2s 余量）
    ctx.disposeAll()
    handle?.stop?.()

    const runs = readJsonl(fx.runsFile)
    const rec = runs.find((r) => r.task === 'p2-probe' && r.status === 'success')
    assert.ok(rec, '应有一轮成功终态（秒级 every 任务）')
    const state = readJson(fx.stateFile)
    assert.equal(rec.engineId, state.engine.id, '终态的 engineId = 写它的引擎实例')
    assert.equal(rec.enginePid, state.engine.pid, '终态的 enginePid = 该实例的 DSH 进程 pid')
    assert.notEqual(rec.engineId, 'old-engine-instance', '不许沿用旧引擎的实例号')
  })
})

test('中断对账的终态也带字段；起跑者仍是旧引擎（interrupted.engineIdAtStart）', async () => {
  await withEnv(async (capture) => {
    const startedAt = NOW - 30 * MIN
    const fx = capture(fixture({
      tasks: [taskDef('research')],
      stateTasks: {
        research: taskStateRow({
          lastScheduledAt: startedAt,
          inFlight: startRecord('research', 'old-run-1', startedAt),
        }),
      },
      starts: [startRecord('research', 'old-run-1', startedAt)],
      runs: [],
    }))
    const { ctx, handle } = await boot(fx)
    await sleep(1600)
    ctx.disposeAll()
    handle?.stop?.()

    const runs = readJsonl(fx.runsFile)
    const rec = runs.find((r) => r.status === 'interrupted')
    assert.ok(rec, '有 start 无 finish ⇒ 必须写 interrupted 终态')
    const state = readJson(fx.stateFile)
    assert.equal(rec.engineId, state.engine.id, '写这条终态的是当前引擎实例')
    assert.equal(rec.enginePid, state.engine.pid)
    assert.equal(rec.interrupted?.engineIdAtStart, 'old-engine-instance',
      '起跑者仍是旧引擎（两个语义别混）')
    assert.ok(rec.reason?.code === 'interrupted', '非 success 行仍必须有 reason')
  })
})
