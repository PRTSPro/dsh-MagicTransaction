/**
 * dsh-data-daily 跨进程单例锁回归（DEF-20261201-08，Lead 2026-12-01 批）。
 *
 * 跑法：`node --test apps/dsh_data_daily/test/engine-lock.test.mjs`
 *
 * 为什么要有这组：插件「单实例」过去只是架构假设（README §7.2 的已知限制）——
 * 两个 DSH host 共用同一 `DSH_HOME` 时会按同一份 `tasks.json` 触发同一槽位 ⇒ 真双跑，
 * 后启动者覆盖 `state.json`、把先启动者的 `inFlight` 对账成 `interrupted`。
 *
 * 判据（缺一条即红）：
 *   · 同目录起第二个引擎 ⇒ **拒绝**（`refused=true / reason=engine_locked`），且**不写 state.json**、
 *     第一台的锁与状态**不受影响**；
 *   · 锁里 pid 已死 ⇒ **接管**：`state.engine.tookOverFrom` 记旧持有者，旧锁留档 `engine.lock.stale-<ts>`；
 *   · 正常起停 ⇒ 不留锁；
 *   · 被接管后原持有者 dispose ⇒ **不删新主的锁**（换手不误删）。
 *
 * ⚠️ 全部跑在临时 `DSH_HOME`（mkdtemp），**不读写真实** `C:\Users/<user>\.dsh` 状态。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { start } from '../engine.js'

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

/** 假 ctx：只实现 engine.js 真正用到的服务（缺一个就该红，别静默降级）。 */
function makeCtx() {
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
    subprocess: {
      resolveExecutable: async (exe) => exe,
      spawn: () => ({
        terminate() {},
        done: Promise.resolve({ exitCode: 0, signal: null }),
        collected: {
          stdout: { readFrom: () => ({ text: '' }) },
          stderr: { readFrom: () => ({ text: '' }) },
        },
      }),
    },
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

/** 一条永不触发的任务（every 3600s），只为让引擎能启动。 */
function taskDef(id) {
  return {
    id,
    title: id,
    enabled: true,
    schedule: { kind: 'every', seconds: 3600 },
    command: { exe: 'C:\\fake\\python.exe', args: ['fake.py'], cwd: 'C:\\fake' },
    timeoutSec: 60,
    retries: 0,
    catchUp: 'none',
  }
}

function makeFixture() {
  const home = mkdtempSync(path.join(os.tmpdir(), 'daily-lock-'))
  const stateDir = path.join(home, 'storages', 'data-daily')
  mkdirSync(stateDir, { recursive: true })
  const tasksFile = path.join(home, 'tasks.json')
  writeFileSync(tasksFile, JSON.stringify({ schema: 1, tasks: [taskDef('lock-probe')] }, null, 2), 'utf8')
  return { home, stateDir, tasksFile }
}

const lockPath = (stateDir) => path.join(stateDir, 'engine.lock')
const readJson = (file) => JSON.parse(readFileSync(file, 'utf8'))

/** 跑一个 start()，并保证测试结束时把它的锁/disposer 清掉。 */
async function startEngine(env) {
  process.env.DSH_HOME = env.home
  const ctx = makeCtx()
  const handle = await start(ctx, { tasksFile: env.tasksFile })
  return { ctx, handle }
}

/* ------------------------------------------------------------------ 用例 */

test('A 同目录起第二个引擎 ⇒ 拒绝且第一台不受影响', async () => {
  const env = makeFixture()
  const first = await startEngine(env)
  try {
    assert.equal(first.handle.refused, undefined, '第一台应正常启动')
    const lockA = readJson(lockPath(env.stateDir))
    const stateBefore = readFileSync(path.join(env.stateDir, 'state.json'), 'utf8')

    const second = await startEngine(env)
    try {
      assert.equal(second.handle.refused, true, '第二台必须被拒绝')
      assert.equal(second.handle.reason, 'engine_locked')
      assert.equal(second.handle.holder.pid, process.pid, '拒绝信息里要能点出持锁方 pid')

      // 第一台的锁没被改写、state.json 一字未变（fail-closed：拒绝方不写业务状态）
      const lockB = readJson(lockPath(env.stateDir))
      assert.equal(lockB.engineId, lockA.engineId, '拒绝方不许改写锁')
      assert.equal(readFileSync(path.join(env.stateDir, 'state.json'), 'utf8'), stateBefore,
        '拒绝方不许写 state.json')
    } finally {
      second.ctx.disposeAll()
    }
  } finally {
    first.ctx.disposeAll()
    rmSync(env.home, { recursive: true, force: true })
  }
})

test('B 僵尸锁（pid 已死）⇒ 接管 + tookOverFrom + 旧锁留档', async () => {
  const env = makeFixture()
  // 造一把死的锁：pid 4000000 在本机不存在
  writeFileSync(lockPath(env.stateDir), JSON.stringify({
    engineId: 'deadbeefdeadbeef',
    pid: 4_000_000,
    startedAt: Date.now() - 3600_000,
    codeVersion: 'old-engine',
  }, null, 2) + '\n', 'utf8')

  const { ctx } = await startEngine(env)
  try {
    const lock = readJson(lockPath(env.stateDir))
    assert.notEqual(lock.engineId, 'deadbeefdeadbeef', '锁必须换成新引擎')
    const state = readJson(path.join(env.stateDir, 'state.json'))
    assert.equal(state.engine.tookOverFrom.engineId, 'deadbeefdeadbeef', '旧持有者要留痕')
    assert.equal(state.engine.tookOverFrom.pid, 4_000_000)

    const stale = readdirSync(env.stateDir).filter((n) => n.startsWith('engine.lock.stale-'))
    assert.equal(stale.length, 1, '旧锁必须改名留档（不许静默覆盖）')
    const old = readJson(path.join(env.stateDir, stale[0]))
    assert.equal(old.engineId, 'deadbeefdeadbeef')
  } finally {
    ctx.disposeAll()
    rmSync(env.home, { recursive: true, force: true })
  }
})

test('C 正常起停 ⇒ 不留锁', async () => {
  const env = makeFixture()
  const { ctx } = await startEngine(env)
  assert.ok(existsSync(lockPath(env.stateDir)), '启动后应有锁')
  ctx.disposeAll()
  assert.equal(existsSync(lockPath(env.stateDir)), false, '停用后必须放锁（不留残留）')
  rmSync(env.home, { recursive: true, force: true })
})

test('D 被接管后原持有者 dispose ⇒ 不删新主的锁', async () => {
  const env = makeFixture()
  const first = await startEngine(env)
  const ossified = readJson(lockPath(env.stateDir))

  // 模拟"第一台被判定为僵尸后由第二台接管"：直接把锁换成另一个引擎（等价于接管完成）
  const newOwner = 'cafebabecafebabe'
  writeFileSync(lockPath(env.stateDir), JSON.stringify({
    engineId: newOwner, pid: process.pid, startedAt: Date.now(), codeVersion: 'new-engine',
  }, null, 2) + '\n', 'utf8')

  first.ctx.disposeAll()   // 原持有者退出
  assert.ok(existsSync(lockPath(env.stateDir)), '换手后原持有者退出不许删新主的锁')
  assert.equal(readJson(lockPath(env.stateDir)).engineId, newOwner)
  assert.notEqual(ossified.engineId, newOwner)
  rmSync(env.home, { recursive: true, force: true })
})
