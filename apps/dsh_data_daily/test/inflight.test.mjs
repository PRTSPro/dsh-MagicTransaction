/**
 * dsh-data-daily 在飞/中断记账回归（2026-11-11，DEF-20261111-07）。
 *
 * 跑法：`node --test apps/dsh_data_daily/test/inflight.test.mjs`
 *
 * 为什么要这组用例（每条都对应一次真实事故形态）：
 *   · 2026-11-10 22:40 `research` 被 DSH 自动升级杀掉进程树（22:42:25）——
 *     旧引擎没有启动态账本、重启后 `maybeCatchUp` 又因 `lastScheduledAt` 已推进算出
 *     "漏跑 0 次" ⇒ 既没补跑也没人知道。用例 1 锁住"有 start 无 finish ⇒ interrupted + 补跑一次"。
 *   · 补跑必须只补一次、且只有 `catchUp=once` 的任务补（retry 类 `catchUp=skip` 不许补）。
 *   · 已经有终态的 start 不许再判中断（重启竞态：终态写完后进程才退）。
 *   · 超出 `maxCatchUpMinutes` 只记 interrupted、不补跑（窗口是策略，不许静默绕过）。
 *
 * ⚠️ 全部跑在临时 DSH_HOME 里（mkdtemp），**不读写真实** `C:\Users/<user>\.dsh` 状态。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { start } from '../engine.js'

const NOW = Date.now()
const MIN = 60_000
const HOUR = 60 * MIN

/* ------------------------------------------------------------ 夹具工具 */

function writeJsonl(file, rows) {
  writeFileSync(file, rows.map((row) => JSON.stringify(row)).join('\n') + '\n', 'utf8')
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

/** 假 ctx：只实现 engine.js 真正用到的 5 个服务（缺一个就该红，别静默降级）。 */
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
    // every 3600s：nextFire 恒在未来 1 小时，测试期间只有"补跑"这一条路径会真起进程
    schedule: { kind: 'every', seconds: 3600 },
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

function startRecord(id, runId, startedAt, opts = {}) {
  return {
    kind: 'start',
    runId,
    task: id,
    trigger: opts.trigger ?? 'schedule',
    startedAt,
    engineId: opts.engineId ?? 'old-engine-instance',
    enginePid: 11111,
    catchUpFor: opts.catchUpFor ?? null,
    logPath: 'C:\\fake\\run.log',
  }
}

/** 建临时 DSH_HOME + tasks/state/账本；返回路径。 */
function fixture({ tasks, stateTasks, starts = [], runs = [] }) {
  const root = mkdtempSync(path.join(os.tmpdir(), 'dd-inflight-'))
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
  return { root, stateDir, tasksFile, runsFile: path.join(stateDir, 'runs.jsonl'),
    startsFile: path.join(stateDir, 'runs_started.jsonl'), stateFile: path.join(stateDir, 'state.json') }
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

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

async function boot(fx) {
  process.env.DSH_HOME = fx.root
  const ctx = makeCtx(okSpawn())
  const handle = await start(ctx, { tasksFile: fx.tasksFile })
  return { ctx, handle }
}

/* ---------------------------------------------------------------- 用例 */

test('有 start 无 finish（catchUp=once）⇒ 判 interrupted 终态 + 自动补跑一次（带 catchUpFor）', async () => {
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
      runs: [{
        runId: 'old-success', task: 'research', trigger: 'schedule',
        startedAt: NOW - 28 * HOUR, endedAt: NOW - 28 * HOUR + 1000,
        exitCode: 0, status: 'success', durationMs: 1000, catchUpFor: null,
      }],
    }))
    const { ctx, handle } = await boot(fx)
    await sleep(1600)          // 1 个 tick（1000ms）+ 余量
    ctx.disposeAll()
    handle?.stop?.()

    const runs = readJsonl(fx.runsFile)
    const interrupted = runs.filter((r) => r.task === 'research' && r.status === 'interrupted')
    assert.equal(interrupted.length, 1, '应写出 1 条 interrupted 终态')
    assert.equal(interrupted[0].runId, 'old-run-1')
    assert.equal(interrupted[0].interrupted?.reason, 'start_without_finish')
    assert.equal(interrupted[0].interrupted?.source, 'runs_started.jsonl')

    const catchups = runs.filter((r) => r.task === 'research' && r.trigger === 'catchup')
    assert.equal(catchups.length, 1, 'catchUp=once ⇒ 必须补跑，且只补一次')
    assert.equal(catchups[0].status, 'success')
    assert.equal(catchups[0].catchUpFor, startedAt, '补跑记录必须挂回被中断的原槽位')

    const state = readJson(fx.stateFile)
    assert.equal(state.tasks.research.inFlight, null, '补跑结束后在飞必须清空')
    assert.equal(state.tasks.research.interrupted?.reason, 'start_without_finish')
    assert.equal(state.tasks.research.lastRun?.trigger, 'catchup')

    const starts = readJsonl(fx.startsFile)
    const catchupStart = starts.find((s) => s.task === 'research' && s.trigger === 'catchup')
    assert.ok(catchupStart, '补跑也必须有启动态记录（否则补跑被杀又看不见）')
    assert.equal(catchupStart.catchUpFor, startedAt)
  })
})

test('catchUp=skip（retry 类）⇒ 只记 interrupted，不补跑', async () => {
  await withEnv(async (capture) => {
    const startedAt = NOW - 20 * MIN
    const fx = capture(fixture({
      tasks: [taskDef('crypto-retry-1115', { catchUp: 'skip', maxCatchUpMinutes: 0 })],
      stateTasks: {
        'crypto-retry-1115': taskStateRow({
          lastScheduledAt: startedAt,
          inFlight: startRecord('crypto-retry-1115', 'old-run-2', startedAt),
        }),
      },
      starts: [startRecord('crypto-retry-1115', 'old-run-2', startedAt)],
      runs: [{
        runId: 'old-success', task: 'crypto-retry-1115', trigger: 'schedule',
        startedAt: NOW - 26 * HOUR, endedAt: NOW - 26 * HOUR + 500,
        exitCode: 0, status: 'success', durationMs: 500, catchUpFor: null,
      }],
    }))
    const { ctx, handle } = await boot(fx)
    await sleep(1600)
    ctx.disposeAll()
    handle?.stop?.()

    const runs = readJsonl(fx.runsFile)
    assert.equal(runs.filter((r) => r.status === 'interrupted').length, 1)
    assert.equal(runs.filter((r) => r.trigger === 'catchup').length, 0, 'catchUp=skip 不许补跑')
  })
})

test('已有终态的 start 不许再判中断（重启竞态：终态写完后进程才退）', async () => {
  await withEnv(async (capture) => {
    const startedAt = NOW - 40 * MIN
    const fx = capture(fixture({
      tasks: [taskDef('derive-0130')],
      stateTasks: {
        'derive-0130': taskStateRow({
          lastScheduledAt: startedAt,
          inFlight: startRecord('derive-0130', 'done-run', startedAt),
        }),
      },
      starts: [startRecord('derive-0130', 'done-run', startedAt)],
      runs: [{
        runId: 'done-run', task: 'derive-0130', trigger: 'schedule',
        startedAt, endedAt: startedAt + 3000, exitCode: 0, status: 'success',
        durationMs: 3000, catchUpFor: null,
      }],
    }))
    const before = readJsonl(fx.runsFile)
    const { ctx, handle } = await boot(fx)
    await sleep(1200)
    ctx.disposeAll()
    handle?.stop?.()

    const after = readJsonl(fx.runsFile)
    assert.equal(after.length, before.length, '有终态 ⇒ 不许再追加 interrupted')
    assert.equal(after.filter((r) => r.status === 'interrupted').length, 0)
    const state = readJson(fx.stateFile)
    assert.equal(state.tasks['derive-0130'].inFlight, null, '已收尾的 inFlight 只需清掉')
  })
})

test('超出 maxCatchUpMinutes ⇒ 记 interrupted 但不补跑（窗口是策略，不静默绕过）', async () => {
  await withEnv(async (capture) => {
    const startedAt = NOW - 5 * HOUR          // 240 分钟窗口之外
    const fx = capture(fixture({
      tasks: [taskDef('rawbackfill', { maxCatchUpMinutes: 240 })],
      stateTasks: {
        rawbackfill: taskStateRow({
          lastScheduledAt: startedAt,
          inFlight: startRecord('rawbackfill', 'stale-run', startedAt),
        }),
      },
      starts: [startRecord('rawbackfill', 'stale-run', startedAt)],
      runs: [{
        runId: 'old-success', task: 'rawbackfill', trigger: 'schedule',
        startedAt: NOW - 30 * HOUR, endedAt: NOW - 30 * HOUR + 1000,
        exitCode: 0, status: 'success', durationMs: 1000, catchUpFor: null,
      }],
    }))
    const { ctx, handle } = await boot(fx)
    await sleep(1600)
    ctx.disposeAll()
    handle?.stop?.()

    const runs = readJsonl(fx.runsFile)
    assert.equal(runs.filter((r) => r.status === 'interrupted').length, 1)
    assert.equal(runs.filter((r) => r.trigger === 'catchup').length, 0, '超窗不许补跑')

    const log = readFileSync(path.join(fx.stateDir, 'scheduler.log'), 'utf8')
    assert.match(log, /已超出补跑窗口（240 分钟/, '超窗必须留下可读原因（不是静默）')
    // 版本号随引擎能力推进（2026-11-19 DEF-20261118-07：/2 → /3 + skip-memory）——
    // 这里钉的是"启动日志里能看到当前代码版本"，不是某个具体编号，所以升版时同步改。
    assert.match(log, /引擎代码版本: catchup-window\/3/, '启动日志必须能证明新代码生效')
  })
})
