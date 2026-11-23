/**
 * dsh-data-daily 「被内存守卫拒绝 ≠ 业务失败」回归（DEF-20261118-07，2026-11-19）。
 *
 * 跑法：`node --test apps/dsh_data_daily/test/memory-skip.test.mjs`
 *
 * 现场（本组用例钉死的缺陷）：
 *   · 2026-11-18 08:45:56 `crypto-batch` 的 catchup：`status=failed` / `3565ms` / **`reason=null`**；
 *     真相是生产者（`scripts\v2\日更机械.py`）被内存守卫拒绝启动（占用 94.8% / 红线 85%）⇒ rc=1；
 *   · 引擎把它当业务失败：账本没有理由字段、该槽位不再重试（`catchUp=once` 在启动前就被消费）；
 *   · 于是「机器状态问题」被记成了「日更失败」，人要翻 stdout 尾巴才能猜出原因。
 *
 * 本组的 7 条用例各钉一条判据（Lead 2026-11-19 批：**每条性质都要有能变红的夹具**）：
 *   ① 非零退出必须带 `reason.code='exit_nonzero'`；成功仍 `success` + `reason=null`（只加字段不加判定）；
 *   ② 内存守卫文案兜底 ⇒ `skipped_memory`，且 memPct/limitPct/availGb 结构化进 reason；
 *   ③ 机器标记 `ADATA_SKIP code=…` 优先；枚举外的码要能看出来（`unknown:<原文前 80 字>`）；
 *   ④ **不消费 catchUp=once**：被拒后仍挂回原槽位，内存回落后的下一轮真跑成；
 *   ⑤ **不消耗 retries**：`retries=2` 也只起 1 次；告警首/末各一条、中间静默，且 runs.jsonl 每轮照落账；
 *   ⑥ **重启能续补**：`state.deferred` 被 `resumeDeferred()` 重挂（拔掉这段 ⇒ 本用例必红）；
 *   ⑦ **改引擎不许漏槽**：常态到点照常触发（`lastScheduledAt` 推进 + `runs_started.jsonl` 有 start 记录）。
 *
 * 变红指北（改引擎的人照此自查，别把判据改松）：
 *   · 把 `runTask` 里 `record.status === 'skipped_memory'` 的 break 删掉 ⇒ ⑤ 红（会起 3 次）；
 *   · 把 `resumeDeferred()` 的调用删掉 ⇒ ⑥ 红（不会续补）；
 *   · 把 `classifyOutcome` 的兜底文案分支删掉 ⇒ ② 红；
 *   · 把 `attempt()` 里的 `record.reason = verdict.reason` 删掉 ⇒ ①③ 红（reason 缺失）。
 *
 * ⚠️ 全部跑在临时 DSH_HOME（mkdtemp）里，**不读写真实** `C:\Users/<user>\.dsh` 状态、不 spawn 真进程。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { start } from '../engine.js'

const MIN = 60_000
const HOUR = 60 * MIN

/** 生产者被内存守卫拒绝时打在 stdout 的原文（2026-11-18 08:45 现场，逐字抄）。 */
const GUARD_STDOUT = [
  '内存自检：占用 94.8% / 红线 85%（可用 1.6 GB） ✗',
  '✗ 内存已超红线 85% ⇒ **不启动日更**（不是数据问题，是机器状态问题）',
  '',
].join('\n')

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
        try {
          disposers.pop()()
        } catch {
          /* 停用时清理失败不改变断言 */
        }
      }
    },
  }
}

/**
 * 按"任务标签"给不同的假子进程：`argv[1]` 就是 tasks.json 里的 `command.args[0]`。
 * 每个标签给一串行为，按调用次序取（用完重复最后一个），用来做"第一次被拒、第二次真跑成"。
 */
function fakeSpawn(behaviors) {
  const calls = []
  const spawn = (spec) => {
    const tag = spec.argv[1]
    const seq = behaviors[tag] ?? [{ exitCode: 0 }]
    const idx = calls.filter((c) => c.tag === tag).length
    const pick = seq[Math.min(idx, seq.length - 1)]
    calls.push({ tag, exitCode: pick.exitCode ?? 0 })
    return {
      terminate() {},
      done: Promise.resolve({ exitCode: pick.exitCode ?? 0, signal: null }),
      collected: {
        stdout: { readFrom: () => ({ text: pick.stdout ?? '' }) },
        stderr: { readFrom: () => ({ text: pick.stderr ?? '' }) },
      },
    }
  }
  spawn.calls = calls
  return spawn
}

/** 距现在 `ms` 毫秒前、**向下取整到分钟**的时刻（cron 只到分钟）。 */
function slotBefore(ms) {
  return new Date(Math.floor((Date.now() - ms) / MIN) * MIN)
}

/** 该时刻的每日一次 cron 表达式（本机时区，与引擎一致）。 */
function dailyCronAt(date) {
  return `${date.getMinutes()} ${date.getHours()} * * *`
}

function taskDef(id, opts = {}) {
  return {
    id,
    title: id,
    enabled: true,
    schedule: opts.schedule ?? { kind: 'every', seconds: 3600 },
    command: { exe: 'C:\\fake\\python.exe', args: [opts.tag ?? id + '.py'], cwd: 'C:\\fake' },
    timeoutSec: 60,
    retries: opts.retries ?? 0,
    retryDelaySec: 0,
    catchUp: opts.catchUp ?? 'once',
    maxCatchUpMinutes: opts.maxCatchUpMinutes ?? 240,
    ...(opts.memoryRetryMinutes === undefined ? {} : { memoryRetryMinutes: opts.memoryRetryMinutes }),
    ...(opts.memoryRetryMax === undefined ? {} : { memoryRetryMax: opts.memoryRetryMax }),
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
    ...(opts.deferred === undefined ? {} : { deferred: opts.deferred }),
  }
}

/** 建临时 DSH_HOME + tasks/state/空账本；返回路径。 */
function fixture({ tasks, stateTasks }) {
  const root = mkdtempSync(path.join(os.tmpdir(), 'dd-memskip-'))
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
  writeFileSync(path.join(stateDir, 'alerts.jsonl'), '', 'utf8')
  return {
    root,
    stateDir,
    tasksFile,
    runsFile: path.join(stateDir, 'runs.jsonl'),
    startsFile: path.join(stateDir, 'runs_started.jsonl'),
    alertsFile: path.join(stateDir, 'alerts.jsonl'),
  }
}

function withEnv(fn) {
  const prevHome = process.env.DSH_HOME
  let fx = null
  const restore = () => {
    if (prevHome === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = prevHome
    if (fx?.root) rmSync(fx.root, { recursive: true, force: true })
  }
  try {
    return Promise.resolve(fn((v) => { fx = v; return v })).finally(restore)
  } catch (error) {
    restore()
    throw error
  }
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

async function boot(fx, spawnImpl) {
  process.env.DSH_HOME = fx.root
  const ctx = makeCtx(spawnImpl)
  const handle = await start(ctx, { tasksFile: fx.tasksFile })
  return { ctx, handle }
}

function finish(ctx, handle) {
  try {
    ctx.disposeAll()
  } finally {
    handle?.stop?.()
  }
}

const readState = (fx) => JSON.parse(readFileSync(path.join(fx.stateDir, 'state.json'), 'utf8'))
const readLog = (fx) => readFileSync(path.join(fx.stateDir, 'scheduler.log'), 'utf8')

/* ---------------------------------------------------------------- 用例 */

test('① 非零退出必须带 reason（exit_nonzero）；成功仍是 success 且 reason=null（只加字段不加判定）', async () => {
  await withEnv(async (capture) => {
    // cron 槽位 55 分钟前 + catchUp=once ⇒ 首个 tick 触发且只触发一次补跑
    const slot = slotBefore(55 * MIN)
    const baseline = slot.getTime() - 24 * HOUR + MIN
    const retrySlot = { kind: 'cron', expr: dailyCronAt(slot) }
    const fx = capture(fixture({
      tasks: [
        taskDef('bad-task', { tag: 'bad.py', schedule: retrySlot }),
        taskDef('ok-task', { tag: 'ok.py', schedule: retrySlot }),
      ],
      stateTasks: {
        'bad-task': taskStateRow({ lastScheduledAt: baseline }),
        'ok-task': taskStateRow({ lastScheduledAt: baseline }),
      },
    }))
    const spawn = fakeSpawn({
      'bad.py': [{ exitCode: 1, stderr: 'Traceback (most recent call last):\nKeyError: memory\n' }],
      'ok.py': [{ exitCode: 0 }],
    })
    const { ctx, handle } = await boot(fx, spawn)
    await sleep(1700)
    finish(ctx, handle)

    const runs = readJsonl(fx.runsFile)
    const bad = runs.find((r) => r.task === 'bad-task')
    const ok = runs.find((r) => r.task === 'ok-task')
    assert.ok(bad, '非零退出必须落账（不许因为失败就不记账）')
    assert.equal(bad.status, 'failed')
    assert.ok(bad.reason, '失败的账本行必须带 reason（这正是 2026-11-18 缺的那一栏）')
    assert.equal(bad.reason.code, 'exit_nonzero')
    assert.match(bad.reason.msg, /KeyError: memory/, 'msg 取 stderr 尾行（人一眼能看出原因）')
    assert.equal(bad.reason.exitCode, 1)
    assert.ok(ok, '成功任务照常落账')
    assert.equal(ok.status, 'success')
    assert.equal(ok.reason, null, '成功不需要理由；reason 字段存在但为 null')
    // 人读日志里也要有 status/reason（否则只能去翻机器格式的 runs.jsonl）
    const logText = readFileSync(bad.logPath, 'utf8')
    assert.match(logText, /status=failed/)
    assert.match(logText, /^# reason=.*exit_nonzero/m)
  })
})

test('② 内存守卫文案兜底 ⇒ skipped_memory（memPct/limitPct/availGb 结构化进 reason）', async () => {
  await withEnv(async (capture) => {
    const slot = slotBefore(55 * MIN)
    const baseline = slot.getTime() - 24 * HOUR + MIN
    const fx = capture(fixture({
      tasks: [taskDef('crypto-batch', {
        tag: 'guard.py',
        schedule: { kind: 'cron', expr: dailyCronAt(slot) },
        memoryRetryMax: 0,
      })],
      stateTasks: { 'crypto-batch': taskStateRow({ lastScheduledAt: baseline }) },
    }))
    const spawn = fakeSpawn({ 'guard.py': [{ exitCode: 1, stdout: GUARD_STDOUT }] })
    const { ctx, handle } = await boot(fx, spawn)
    await sleep(1700)
    finish(ctx, handle)

    const rec = readJsonl(fx.runsFile).find((r) => r.task === 'crypto-batch')
    assert.ok(rec, '被拒也要落账（每轮都要有 record）')
    assert.equal(rec.status, 'skipped_memory', '被内存守卫拒绝 ≠ 业务失败')
    assert.equal(rec.reason.code, 'memory_guard')
    assert.equal(rec.reason.memPct, 94.8, '占用百分比要结构化（不是只塞一串文案）')
    assert.equal(rec.reason.limitPct, 85)
    assert.equal(rec.reason.availGb, 1.6)
    assert.match(rec.reason.msg, /memory_guard: 94\.8% > 85%/)
    const st = readState(fx)
    assert.equal(st.tasks['crypto-batch'].counters.fail, 0, 'skipped_memory 不许记进 fail 计数')
    assert.equal(st.tasks['crypto-batch'].counters.skipped, 1)
  })
})

test('③ 机器标记 ADATA_SKIP 优先；枚举外的码要能看出来（unknown:…）', async () => {
  await withEnv(async (capture) => {
    const slot = slotBefore(55 * MIN)
    const baseline = slot.getTime() - 24 * HOUR + MIN
    const oneCron = { kind: 'cron', expr: dailyCronAt(slot) }
    const fx = capture(fixture({
      tasks: [
        taskDef('marked', { tag: 'marked.py', schedule: oneCron, memoryRetryMax: 0 }),
        taskDef('weird', { tag: 'weird.py', schedule: oneCron }),
      ],
      stateTasks: {
        marked: taskStateRow({ lastScheduledAt: baseline }),
        weird: taskStateRow({ lastScheduledAt: baseline }),
      },
    }))
    const spawn = fakeSpawn({
      // 标记优先于文案：这里文案故意写成另一种占用率，断言取标记里的 91.0 / 85
      'marked.py': [{
        exitCode: 75,
        stdout: 'ADATA_SKIP code=memory_guard mem=91.0 limit=85 avail_gb=2.4\n内存自检：占用 55.5% / 红线 85%\n',
      }],
      'weird.py': [{ exitCode: 75, stdout: 'ADATA_SKIP code=disk_full pct=99\n' }],
    })
    const { ctx, handle } = await boot(fx, spawn)
    await sleep(1700)
    finish(ctx, handle)

    const runs = readJsonl(fx.runsFile)
    const marked = runs.find((r) => r.task === 'marked')
    assert.equal(marked.status, 'skipped_memory')
    assert.equal(marked.reason.memPct, 91.0, 'ADATA_SKIP 标记必须优先于兜底文案')
    assert.equal(marked.reason.availGb, 2.4)

    const weird = runs.find((r) => r.task === 'weird')
    assert.equal(weird.status, 'failed', '枚举外的跳过码不许当成功、也不许当内存跳过')
    assert.match(weird.reason.code, /^unknown:ADATA_SKIP code=disk_full/,
      '枚举外必须留原形（unknown:<原文前 80 字>），否则新码静默变成普通失败')
    assert.match(weird.reason.msg, /不认识的跳过码/)
  })
})

test('④ 被拒**不消费 catchUp=once**：仍挂回原槽位，内存回落后的下一轮真跑成', async () => {
  await withEnv(async (capture) => {
    const slot = slotBefore(55 * MIN)
    const baseline = slot.getTime() - 24 * HOUR + MIN
    const fx = capture(fixture({
      tasks: [taskDef('derive-1830', {
        tag: 'derive.py',
        schedule: { kind: 'cron', expr: dailyCronAt(slot) },
        maxCatchUpMinutes: 240,
        memoryRetryMinutes: 0, // 下一个 tick 就重试（生产默认 15 分钟）
      })],
      stateTasks: { 'derive-1830': taskStateRow({ lastScheduledAt: baseline }) },
    }))
    // 第一次被内存守卫拒，第二次（内存回落）真跑成
    const spawn = fakeSpawn({
      'derive.py': [
        { exitCode: 1, stdout: GUARD_STDOUT },
        { exitCode: 0 },
      ],
    })
    const { ctx, handle } = await boot(fx, spawn)
    await sleep(2900)
    finish(ctx, handle)

    const catchups = readJsonl(fx.runsFile)
      .filter((r) => r.task === 'derive-1830' && r.trigger === 'catchup')
    assert.ok(catchups.length >= 2, `被拒后必须自动重试（实得 ${catchups.length} 次 catchup）`)
    assert.equal(catchups[0].status, 'skipped_memory')
    assert.equal(catchups[0].catchUpFor, slot.getTime(), '被拒的补跑也要挂回原槽位（可追溯）')
    const last = catchups[catchups.length - 1]
    assert.equal(last.status, 'success', '内存回落后的下一轮必须真跑成')
    assert.equal(last.catchUpFor, slot.getTime(), '重试仍补原槽位（catchUp=once 没有被吃两次）')

    const st = readState(fx)
    assert.equal(st.tasks['derive-1830'].deferred, null, '跑成后延后标记必须清掉')
    assert.match(readLog(fx), /被内存守卫拒绝.*不消费 catchUp=once/s)
  })
})

test('⑤ 被拒**不消耗 retries**（retries=2 也只起 1 次）+ 告警首/末各一条、中间静默', async () => {
  await withEnv(async (capture) => {
    const slot = slotBefore(55 * MIN)
    const baseline = slot.getTime() - 24 * HOUR + MIN
    const fx = capture(fixture({
      tasks: [taskDef('fin-daily', {
        tag: 'fin.py',
        schedule: { kind: 'cron', expr: dailyCronAt(slot) },
        retries: 2,               // 业务重试配额：被内存守卫拒绝时一次都不许吃
        maxCatchUpMinutes: 240,
        memoryRetryMinutes: 0,
        memoryRetryMax: 1,        // 只延后 1 次：第 2 次仍被拒 ⇒ 放弃 + 末条告警
      })],
      stateTasks: { 'fin-daily': taskStateRow({ lastScheduledAt: baseline }) },
    }))
    const spawn = fakeSpawn({ 'fin.py': [{ exitCode: 1, stdout: GUARD_STDOUT }] })
    const { ctx, handle } = await boot(fx, spawn)
    await sleep(2900)
    finish(ctx, handle)

    const runs = readJsonl(fx.runsFile).filter((r) => r.task === 'fin-daily')
    assert.equal(runs.length, 2, `延后重试应产生 2 条记录（实得 ${runs.length}）`)
    for (const r of runs) assert.equal(r.status, 'skipped_memory')
    // 每次 run 只 spawn 一次 ⇒ 旧实现（retries=2 会把同一内存高压窗口烧 3 次）
    assert.equal(spawn.calls.filter((c) => c.tag === 'fin.py').length, 2,
      'retries=2 不许被内存守卫拒绝消费（每次 run 只能起 1 个进程）')
    const st = readState(fx)
    assert.equal(st.tasks['fin-daily'].counters.retries, undefined) // 计数器面保持原样（不加新桶）
    assert.match(String(st.tasks['fin-daily'].lastRun?.note ?? ''), /放弃自动补跑/, '放弃时必须留痕')
    assert.equal(st.tasks['fin-daily'].deferred, null)

    const alerts = readJsonl(fx.alertsFile).filter((a) => a.task === 'fin-daily')
    assert.equal(alerts.length, 2, '告警首（第 1 次被拒）+ 末（放弃）各一条，中间静默')
    for (const a of alerts) assert.equal(a.reason?.code, 'memory_guard', '告警里也要带 reason')
  })
})

test('⑥ 重启能续补：state.deferred 被 resumeDeferred() 重挂（拔掉 ⇒ 必红）', async () => {
  await withEnv(async (capture) => {
    const slot = slotBefore(55 * MIN)
    const baseline = slot.getTime() - 24 * HOUR + MIN
    const fx = capture(fixture({
      tasks: [taskDef('crypto-batch', {
        tag: 'cb.py',
        schedule: { kind: 'cron', expr: dailyCronAt(slot) },
        maxCatchUpMinutes: 240,
      })],
      stateTasks: {
        'crypto-batch': taskStateRow({
          lastScheduledAt: baseline,
          // 上一实例留下的延后标记（at 已过 ⇒ 起来就该跑）
          deferred: {
            code: 'memory_guard',
            forSlot: slot.getTime(),
            at: Date.now() - 500,
            tries: 1,
            memPct: 94.8,
            availGb: 1.6,
            retryMinutes: 15,
          },
        }),
      },
    }))
    const spawn = fakeSpawn({ 'cb.py': [{ exitCode: 0 }] })
    const { ctx, handle } = await boot(fx, spawn)
    await sleep(1900)
    finish(ctx, handle)

    const catchups = readJsonl(fx.runsFile)
      .filter((r) => r.task === 'crypto-batch' && r.trigger === 'catchup')
    assert.equal(catchups.length, 1, '延后标记应在重启后被续补（不是丢掉）')
    assert.equal(catchups[0].catchUpFor, slot.getTime(), '续补必须回到原槽位')
    assert.match(readLog(fx), /续补内存守卫延后的补跑/, '续补要在日志里说清楚')
  })
})

test('⑦ 改引擎不许漏槽：常态到点照常触发（lastScheduledAt 推进 + runs_started 有 start）', async () => {
  await withEnv(async (capture) => {
    const baseline = Date.now() - 3700 * 1000
    const fx = capture(fixture({
      // ⚠️ engine 装载时 nextFire = computeNext(now)（不从上轮基线推）⇒ every 只能等满一个间隔。
      //    seconds 下限 5（normalizeTask 硬校验），所以本用例等 6.5 s 才是唯一不用改生产代码的办法。
      tasks: [taskDef('pools', { tag: 'pools.py', schedule: { kind: 'every', seconds: 5 }, catchUp: 'skip' })],
      stateTasks: { pools: taskStateRow({ lastScheduledAt: baseline }) },
    }))
    const spawn = fakeSpawn({ 'pools.py': [{ exitCode: 0 }] })
    const { ctx, handle } = await boot(fx, spawn)
    await sleep(6500)   // every 5s：装载时 nextFire = now+5s，约第 6 个 tick 真触发
    finish(ctx, handle)

    const st = readState(fx)
    assert.ok(st.tasks.pools.lastScheduledAt > baseline,
      'schedule 到点必须推进 lastScheduledAt（漏槽的第一现场判据）')
    const starts = readJsonl(fx.startsFile)
    assert.ok(starts.length >= 1, '启动态账本必须有 start（进程被杀时这是唯一证据）')
    assert.equal(starts[0].task, 'pools')
    assert.equal(starts[0].trigger, 'schedule', '常态触发的 trigger 必须是 schedule（不是 catchup）')
    const runs = readJsonl(fx.runsFile)
    assert.ok(runs.length >= 1)
    assert.equal(runs[0].status, 'success')
    assert.equal(runs[0].reason, null)
  })
})

/* ------------------------------------------- P0：通过行≠拒绝行（2026-11-19 假绿） */

/**
 * 现场原文（`内存守卫.check_or_die` 在**通过**时也打这一行，尾标 ` ✓`）。
 * 2026-11-19 的 bug：兜底正则没钉尾标 ⇒ 任何 rc≠0 的 run 只要 stdout 里路过这行，
 * 就被判成 `skipped_memory`；盘上 14/14 条 `reason.code=memory_guard` 全是这么来的
 * （daily-ingest / futures / derive-1830 / crypto-archive-1400 / crypto-retry-1515）。
 */
const PASS_STDOUT = [
  '内存自检：占用 52.5% / 红线 85%（可用 14.9 GB） ✓',
  '[17:01:08] 步骤 1/14 …',
  '结论 FAIL：成功 11 / 失败 3，失败步 0 / 6c / 8a2',
  '',
].join('\n')

/** 只有拒绝提示、没有自检行、也没有机器标记（老生产者）—— 兜底的第二条路径。 */
const HINT_ONLY_STDOUT = [
  '✗ 内存已超红线 85% ⇒ **不启动日更**（不是数据问题，是机器状态问题）',
  '',
].join('\n')

/** 人为构造的"自相矛盾"文案（占用 ≤ 红线却带 ✗）：自洽闸必须把它按真实失败记。 */
const CONTRADICTION_STDOUT = [
  '内存自检：占用 52.5% / 红线 85%（可用 14.9 GB） ✗',
  '',
].join('\n')

test('⑧ P0：只有「通过行（✓）」+ rc≠0 ⇒ exit_nonzero（**绝不许** skipped_memory）', async () => {
  await withEnv(async (capture) => {
    const slot = slotBefore(55 * MIN)
    const baseline = slot.getTime() - 24 * HOUR + MIN
    const fx = capture(fixture({
      tasks: [taskDef('daily-ingest', {
        tag: 'pass.py',
        schedule: { kind: 'cron', expr: dailyCronAt(slot) },
        memoryRetryMax: 0,
      })],
      stateTasks: { 'daily-ingest': taskStateRow({ lastScheduledAt: baseline }) },
    }))
    const spawn = fakeSpawn({ 'pass.py': [{ exitCode: 1, stdout: PASS_STDOUT }] })
    const { ctx, handle } = await boot(fx, spawn)
    await sleep(1700)
    finish(ctx, handle)

    const rec = readJsonl(fx.runsFile).find((r) => r.task === 'daily-ingest')
    assert.ok(rec, '非零退出必须落账')
    assert.notEqual(rec.status, 'skipped_memory',
      '把"内存自检通过行"当成拒绝 ⇒ 真失败被洗成良性跳过（2026-11-19 的 14/14 假绿）')
    assert.equal(rec.status, 'failed')
    assert.equal(rec.reason.code, 'exit_nonzero')
    assert.equal(rec.reason.exitCode, 1)
    assert.notEqual(rec.reason.contradiction, true, '这不是自洽闸那条路（它根本没解析出拒绝文案）')
    assert.match(rec.reason.msg, /结论 FAIL/, 'msg 取输出尾行，一眼能看出是真失败')
    const st = readState(fx)
    assert.equal(st.tasks['daily-ingest'].counters.skipped, 0, '真失败不许记进 skipped 计数')
    assert.equal(st.tasks['daily-ingest'].counters.fail, 1)
  })
})

test('⑨ 只有 `✗ 内存已超红线` 提示（无自检行/无标记）⇒ skipped_memory，数字为空', async () => {
  await withEnv(async (capture) => {
    const slot = slotBefore(55 * MIN)
    const baseline = slot.getTime() - 24 * HOUR + MIN
    const fx = capture(fixture({
      tasks: [taskDef('legacy-deny', {
        tag: 'hint.py',
        schedule: { kind: 'cron', expr: dailyCronAt(slot) },
        memoryRetryMax: 0,
      })],
      stateTasks: { 'legacy-deny': taskStateRow({ lastScheduledAt: baseline }) },
    }))
    const spawn = fakeSpawn({ 'hint.py': [{ exitCode: 1, stdout: HINT_ONLY_STDOUT }] })
    const { ctx, handle } = await boot(fx, spawn)
    await sleep(1700)
    finish(ctx, handle)

    const rec = readJsonl(fx.runsFile).find((r) => r.task === 'legacy-deny')
    assert.ok(rec)
    assert.equal(rec.status, 'skipped_memory', '拒绝提示是拒绝路径独有的字样，仍要认')
    assert.equal(rec.reason.code, 'memory_guard')
    assert.equal(rec.reason.memPct, null, '没有自检行就没有数字（不许编）')
    assert.equal(rec.reason.limitPct, null)
  })
})

test('⑩ 带 ✗ 的自检行（老生产者，无机器标记）⇒ skipped_memory + 数字结构化', async () => {
  await withEnv(async (capture) => {
    const slot = slotBefore(55 * MIN)
    const baseline = slot.getTime() - 24 * HOUR + MIN
    const fx = capture(fixture({
      tasks: [taskDef('legacy-deny2', {
        tag: 'reject.py',
        schedule: { kind: 'cron', expr: dailyCronAt(slot) },
        memoryRetryMax: 0,
      })],
      stateTasks: { 'legacy-deny2': taskStateRow({ lastScheduledAt: baseline }) },
    }))
    // 真拒绝：占用 94.8% > 红线 85%
    const spawn = fakeSpawn({ 'reject.py': [{ exitCode: 1, stdout: GUARD_STDOUT }] })
    const { ctx, handle } = await boot(fx, spawn)
    await sleep(1700)
    finish(ctx, handle)

    const rec = readJsonl(fx.runsFile).find((r) => r.task === 'legacy-deny2')
    assert.ok(rec)
    assert.equal(rec.status, 'skipped_memory', '真拒绝仍判良性跳过（语义没变）')
    assert.equal(rec.reason.memPct, 94.8)
    assert.equal(rec.reason.limitPct, 85)
    assert.equal(rec.reason.availGb, 1.6)
  })
})

test('⑫ 自洽闸：`占用 ≤ 红线` 却带 ✗（文案自相矛盾）⇒ failed + contradiction=true', async () => {
  await withEnv(async (capture) => {
    const slot = slotBefore(55 * MIN)
    const baseline = slot.getTime() - 24 * HOUR + MIN
    const fx = capture(fixture({
      tasks: [taskDef('contradiction', {
        tag: 'contra.py',
        schedule: { kind: 'cron', expr: dailyCronAt(slot) },
        memoryRetryMax: 0,
      })],
      stateTasks: { contradiction: taskStateRow({ lastScheduledAt: baseline }) },
    }))
    const spawn = fakeSpawn({ 'contra.py': [{ exitCode: 1, stdout: CONTRADICTION_STDOUT }] })
    const { ctx, handle } = await boot(fx, spawn)
    await sleep(1700)
    finish(ctx, handle)

    const rec = readJsonl(fx.runsFile).find((r) => r.task === 'contradiction')
    assert.ok(rec)
    assert.equal(rec.status, 'failed', '数字自相矛盾就不可能是"被守卫拒绝" ⇒ fail-closed 按真失败记')
    assert.equal(rec.reason.code, 'exit_nonzero')
    assert.equal(rec.reason.contradiction, true)
    assert.match(rec.reason.msg, /判据自相矛盾/)
    assert.equal(rec.reason.exitCode, 1)
  })
})

/* --------------------- ⑬ 延后重试的**归位**：调度轮 catchUpFor=null 也要指回被拒那一轮（2026-11-19） */

/**
 * 事故形状（2026-11-19 真机）：`derive-1830` / `futures` 的延后重试记账 `trigger=catchup` 但
 * `catchUpFor=null` —— 因为原轮是 **schedule**（catchUpFor 本来就是 null），而旧代码
 * `forSlot = catchUpFor ?? record.catchUpFor ?? null` 回退到 null。
 * 后果：`deferred.forSlot` 失去意义（重启续补指不回原槽位），且 ⑫ 的 `recovered` 靠
 * `catchUpFor` 归位（`_near(None, …)` 恒 False）⇒ **补跑成功也认不出来**（假红）。
 *
 * 判据：延后重试的那条 record 必须带 `catchUpFor == 被拒那一轮的 startedAt`。
 * 拔掉 `?? record.startedAt` ⇒ 本条必红。
 */
test('⑬ 调度轮被拒后的延后重试必须归位到被拒那一轮（catchUpFor = 该轮 startedAt，不是 null）', async () => {
  await withEnv(async (capture) => {
    // ⚠️ 基线只能取"最近一个间隔之内"（3s < 5s）：`maybeCatchUp()` 对 `every` 用
    //    `k=floor((now-from)/interval)`、`lastMissedAt=from+k*interval`，对任何更早的 from 都会算出
    //    `lastMissedAt≈now`（在窗口内）⇒ 装载时就挂一次 catchup，第一条记录就变成 catchup 了。
    //    k=0 ⇒ missed≤0 ⇒ 不挂补跑，才测得到真正的 schedule 分支。
    const baseline = Date.now() - 3000
    const fx = capture(fixture({
      // every 5s：装载时 nextFire = now+5s ⇒ 约第 6 个 tick 真走 **schedule** 分支（catchUpFor=null）
      // ⚠️ `maxCatchUpMinutes: 1`：基线在 3700s 前，若窗口是默认 240 分钟，`maybeCatchUp()` 会在装载时
      //    先挂一次 catchup（第一条就变成 catchup 了，测不到 schedule 分支）；窗口 1 分钟 ⇒ 那条错过槽位
      //    早出窗，不挂补跑。延后重试的窗口判断用 forSlot≈now，1 分钟照样容得下。
      tasks: [taskDef('slotfix', {
        tag: 'slotfix.py',
        schedule: { kind: 'every', seconds: 5 },
        catchUp: 'once',
        maxCatchUpMinutes: 1,
        memoryRetryMinutes: 0,   // 下个 tick 就重试
        memoryRetryMax: 1,
      })],
      stateTasks: { slotfix: taskStateRow({ lastScheduledAt: baseline }) },
    }))
    // 两次都被内存守卫拒：第一次= 调度轮，第二次= 延后重试
    const spawn = fakeSpawn({ 'slotfix.py': [{ exitCode: 1, stdout: GUARD_STDOUT }] })
    const { ctx, handle } = await boot(fx, spawn)
    await sleep(8500)
    finish(ctx, handle)

    const runs = readJsonl(fx.runsFile)
    assert.ok(runs.length >= 2, `应至少有 schedule + 延后重试 两条终态，实得 ${runs.length}`)
    const first = runs[0]
    const retry = runs.find((r) => r.trigger === 'catchup')
    assert.equal(first.trigger, 'schedule', '第一条必须是到点触发的 schedule 轮')
    assert.equal(first.catchUpFor, null, 'schedule 轮的 catchUpFor 本来就是 null（这正是要修的前提）')
    assert.equal(first.status, 'skipped_memory')
    assert.ok(retry, '被拒之后必须挂回一次延后重试（catchup）')
    assert.equal(retry.catchUpFor, first.startedAt,
      '🔴 延后重试必须归位到"被拒那一轮"的 startedAt（回退成 null ⇒ ⑫ 的 recovered 永远认不出来）')
    assert.ok(!/原槽位 —/.test(readLog(fx)),
      '日志里的"原槽位"必须是具体时刻，不能是 —（— 说明 forSlot 又变成 null 了）')
  })
})


