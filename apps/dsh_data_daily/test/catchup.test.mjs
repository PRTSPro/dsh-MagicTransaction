/**
 * dsh-data-daily 漏跑补跑窗口回归（2026-11-15）。
 *
 * 跑法：`node --test apps/dsh_data_daily/test/catchup.test.mjs`
 *
 * 现场（本组用例要钉死的缺陷）：
 *   · 2026-11-14 18:30 的 `derive-1830`（cron `30 18 * * *`，窗口 240 分钟）漏跑；
 *   · 引擎 19:25:48 / 19:27:29 重启，日志写「漏跑 1 次已超出补跑窗口（240 分钟），不补」；
 *     槽位距重启只有 55 分钟，凭什么超窗？因为旧实现拿 `lastScheduledAt`（上次落账 =
 *     11-13 18:30，约 25 小时前）当窗口基准 ⇒ **停机超过窗口后，连刚错过的那次也一起丢**。
 *   · `日更自动化体检.py` ⑫ 因此判红（该槽位未触发）。
 *
 * 改后的判据：窗口量的是**最近一个已错过的槽位**距现在多久；窗口外的漏跑仍然不补
 * （不是"永远补"），`catchUp=once` 仍然只补一次。三条用例分别钉：
 *   ① 基线 25h 前 + 槽位 55 分钟前 ⇒ 补跑 1 次（旧实现必红）；
 *   ② 槽位距 now > maxCatchUpMinutes ⇒ 仍然不补（反向断言，防止改成"永远补"）；
 *   ③ 窗口内多个槽位 ⇒ 只补最近一次（catchUp=once）。
 *
 * ⚠️ 全部跑在临时 DSH_HOME 里（mkdtemp），**不读写真实** `C:\Users/<user>\.dsh` 状态。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { start } from '../engine.js'

const MIN = 60_000
const HOUR = 60 * MIN

/* ------------------------------------------------------------ 夹具工具 */

function readJsonl(file) {
  if (!existsSync(file)) return []
  return readFileSync(file, 'utf8')
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => JSON.parse(line))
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

/** 距现在 `ms` 毫秒前、**向下取整到分钟**的时刻（cron 只到分钟）。 */
function slotBefore(ms) {
  return new Date(Math.floor((Date.now() - ms) / MIN) * MIN)
}

/** 该时刻的每日一次 cron 表达式（用本机本地时区，与引擎一致）。 */
function dailyCronAt(date) {
  return `${date.getMinutes()} ${date.getHours()} * * *`
}

function taskDef(id, opts) {
  return {
    id,
    title: id,
    enabled: true,
    schedule: opts.schedule,
    command: { exe: 'C:\\fake\\python.exe', args: ['fake.py'], cwd: 'C:\\fake' },
    timeoutSec: 60,
    retries: 0,
    retryDelaySec: 0,
    catchUp: opts.catchUp ?? 'once',
    maxCatchUpMinutes: opts.maxCatchUpMinutes ?? 240,
  }
}

function taskStateRow(opts) {
  return {
    paused: false,
    lastScheduledAt: opts.lastScheduledAt,
    lastRun: {
      status: 'success',
      startedAt: opts.lastScheduledAt,
      at: opts.lastScheduledAt,
      endedAt: opts.lastScheduledAt + 1000,
      exitCode: 0,
      durationMs: 1000,
    },
    counters: { success: 1, fail: 0, timeout: 0, skipped: 0 },
    inFlight: null,
    interrupted: null,
  }
}

/** 建临时 DSH_HOME + tasks/state/空账本；返回路径。 */
function fixture({ tasks, stateTasks }) {
  const root = mkdtempSync(path.join(os.tmpdir(), 'dd-catchup-'))
  const stateDir = path.join(root, 'storages', 'data-daily')
  mkdirSync(path.join(stateDir, 'runs'), { recursive: true })
  const tasksFile = path.join(root, 'tasks.json')
  writeFileSync(tasksFile, JSON.stringify({ schema: 1, tasks }, null, 2), 'utf8')
  writeFileSync(path.join(stateDir, 'state.json'), JSON.stringify({
    schema: 1,
    updatedAt: Date.now(),
    tasks: stateTasks,
    engine: { id: 'old-engine-instance', pid: 11111, startedAt: Date.now() - 4 * HOUR, codeVersion: 'old' },
  }, null, 2), 'utf8')
  writeFileSync(path.join(stateDir, 'runs.jsonl'), '', 'utf8')
  writeFileSync(path.join(stateDir, 'runs_started.jsonl'), '', 'utf8')
  return { root, stateDir, tasksFile, runsFile: path.join(stateDir, 'runs.jsonl') }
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

function readLog(fx) {
  return readFileSync(path.join(fx.stateDir, 'scheduler.log'), 'utf8')
}

function finish(ctx, handle) {
  try {
    ctx.disposeAll()
  } finally {
    handle?.stop?.()
  }
}

/* ---------------------------------------------------------------- 用例 */

test('① 基线 25h 前 + 槽位 55 分钟前 ⇒ 补跑 1 次（旧实现拿基线算窗口 ⇒ 必红）', async () => {
  await withEnv(async (capture) => {
    const slot = slotBefore(55 * MIN)
    // 上次落账 = 前一天的槽位后 1 分钟（保证探测从"昨天槽位之后"起，漏跑恰好 1 次）
    const baseline = slot.getTime() - 24 * HOUR + MIN
    assert.ok(Date.now() - baseline > 240 * MIN,
      '夹具前提：基线距 now 必须 > 240 分钟（旧写法正是在这一步判超窗）')

    const fx = capture(fixture({
      tasks: [taskDef('derive-1830', {
        schedule: { kind: 'cron', expr: dailyCronAt(slot) },
        maxCatchUpMinutes: 240,
      })],
      stateTasks: { 'derive-1830': taskStateRow({ lastScheduledAt: baseline }) },
    }))
    const { ctx, handle } = await boot(fx)
    await sleep(1800)
    finish(ctx, handle)

    const runs = readJsonl(fx.runsFile)
    const catchups = runs.filter((r) => r.task === 'derive-1830' && r.trigger === 'catchup')
    assert.equal(catchups.length, 1, '窗口内最近槽位 ⇒ 必须补跑，且只补一次')
    assert.equal(catchups[0].status, 'success')
    assert.equal(catchups[0].catchUpFor, slot.getTime(),
      '补跑记录必须挂回被补的槽位（⑫ 靠它把补跑认成 recovered）')

    const log = readLog(fx)
    assert.match(log, /检测到漏跑 1 次，最近一次 .*（距现在 55 min/, '日志要写明最近漏跑槽位与距离')
    assert.match(log, /按 catchUp=once 补跑一次/)
    assert.doesNotMatch(log, /已超出补跑窗口/, '槽位在窗口内，不该再报超窗')
  })
})

test('② 槽位距 now > maxCatchUpMinutes ⇒ 仍然不补（反向断言：不许变成"永远补"）', async () => {
  await withEnv(async (capture) => {
    const slot = slotBefore(300 * MIN)          // 240 分钟窗口之外
    const baseline = slot.getTime() - 24 * HOUR + MIN

    const fx = capture(fixture({
      tasks: [taskDef('derive-1830', {
        schedule: { kind: 'cron', expr: dailyCronAt(slot) },
        maxCatchUpMinutes: 240,
      })],
      stateTasks: { 'derive-1830': taskStateRow({ lastScheduledAt: baseline }) },
    }))
    const { ctx, handle } = await boot(fx)
    await sleep(1800)
    finish(ctx, handle)

    const runs = readJsonl(fx.runsFile)
    assert.equal(runs.filter((r) => r.trigger === 'catchup').length, 0, '超窗不许补跑')
    const log = readLog(fx)
    assert.match(log, /漏跑 1 次.*已超出补跑窗口（240 分钟），不补/, '超窗必须留下可读原因（不是静默）')
    assert.match(log, /最近一次 .*（距现在 300 min/, '日志要写明最近漏跑槽位与距离')

    const state = JSON.parse(readFileSync(path.join(fx.stateDir, 'state.json'), 'utf8'))
    assert.equal(state.tasks['derive-1830'].lastRun?.status, 'skipped', '超窗要记 skipped 留痕')

    // 🔴 2026-12-20（DEF-20261220-01）：超窗不补 = **明确告警 + 一条补数命令**（不能只有一句"不补"）
    assert.match(log, /\[超窗漏跑·需人工补数\].*--catchup-since \d{8}/,
      '超窗必须给出一条可执行的补数命令（--catchup-since <停摆起始日>）')
    const alerts = readJsonl(path.join(fx.stateDir, 'alerts.jsonl'))
      .filter((a) => a.task === 'derive-1830' && a.status === 'missed_over_window')
    assert.equal(alerts.length, 1, '超窗漏跑要写 alerts.jsonl 一条（机器可读）')
    assert.equal(alerts[0].missed, 1)
    assert.match(alerts[0].catchupCommand, /--catchup-since \d{8}/)
  })
})

test('③ 窗口内多个槽位 ⇒ 只补最近一次（catchUp=once）', async () => {
  await withEnv(async (capture) => {
    const baseline = Date.now() - 3.5 * HOUR     // every 1h ⇒ 错过 2 次，最近一次约 30 分钟前
    const fx = capture(fixture({
      tasks: [taskDef('poc-tick', {
        schedule: { kind: 'every', seconds: 3600 },
        maxCatchUpMinutes: 240,
      })],
      stateTasks: { 'poc-tick': taskStateRow({ lastScheduledAt: baseline }) },
    }))
    const { ctx, handle } = await boot(fx)
    await sleep(1800)
    finish(ctx, handle)

    const runs = readJsonl(fx.runsFile)
    const catchups = runs.filter((r) => r.task === 'poc-tick' && r.trigger === 'catchup')
    assert.equal(catchups.length, 1, 'catchUp=once ⇒ 多槽位也只补一次')
    const log = readLog(fx)
    assert.match(log, /检测到漏跑 2 次/, '漏跑次数照实报')
    assert.match(log, /按 catchUp=once 补跑一次/)
  })
})
