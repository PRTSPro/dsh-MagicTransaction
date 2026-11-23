/**
 * dsh-data-daily「人工补跑槽位」参数校验回归（2026-11-16）。
 *
 * 跑法：`node --test apps/dsh_data_daily/test/manual-catchup.test.mjs`
 *
 * 背景（为什么要有这个入口）：
 *   `maybeCatchUp` 只补 `maxCatchUpMinutes` 窗口内**最近一次**漏跑。历史槽位
 *   （现场：2026-11-14 18:30 的 `derive-1830`，引擎停机 55 分钟但基线停在 25 小时前，
 *   重启后判超窗）永远出窗 ⇒ `日更自动化体检.py` ⑫ 恒红。缺陷单 DEF-20261115-01 ⑥4
 *   给定的唯一合规出口是「人工补跑」：显式指定被补槽位，引擎记
 *   `trigger=catchup` + `catchUpFor=<槽位>`，⑫ 出口②才能认成 recovered。
 *
 * 本组用例钉死的是**受控性**（防止把这个入口变成"随便改绿"的后门）：
 *   ① 真实 cron 槽位 + 在过去 ⇒ 接受，且原样回传槽位毫秒；
 *   ② 同一分钟之外的一分钟 ⇒ 拒绝（不是 cron 槽位）；
 *   ③ 未来槽位 ⇒ 拒绝（还没发生的槽位不能补）；
 *   ④ every 任务 ⇒ 拒绝（没有"槽位"概念）；
 *   ⑤ `catchUp != once` ⇒ 拒绝（不做补跑记账）；
 *   ⑥ 缺参数 / 非整数 ⇒ 拒绝（fail-closed，不猜）。
 *
 * ⚠️ 这些用例只调用纯函数，**不启动引擎、不读写** `~/.dsh` 的任何状态。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { compileCron, validateManualCatchUp } from '../engine.js'

/** 2026-11-14 18:30 本地时区（现场那个漏跑槽位；早于任何"现在"）。 */
const SLOT = new Date(2026, 10, 14, 18, 30, 0).getTime()

function task(opts = {}) {
  return {
    id: 'derive-1830',
    schedule: {
      kind: 'cron',
      expr: '30 18 * * *',
      label: 'cron 30 18 * * *',
      cron: compileCron('30 18 * * *'),
    },
    catchUp: opts.catchUp ?? 'once',
    maxCatchUpMinutes: 240,
    ...(opts.schedule ? { schedule: opts.schedule } : {}),
  }
}

test('① 真实 cron 槽位 + 在过去 ⇒ 接受并原样回传槽位', () => {
  const verdict = validateManualCatchUp(task(), String(SLOT), SLOT + 86_400_000)
  assert.equal(verdict.ok, true)
  assert.equal(verdict.catchUpFor, SLOT)
})

test('② 不是该任务 cron 命中的那一分钟 ⇒ 拒绝', () => {
  const verdict = validateManualCatchUp(task(), String(SLOT + 60_000), SLOT + 86_400_000)
  assert.equal(verdict.ok, false)
  assert.match(verdict.error, /不是该任务的 cron 槽位/)
})

test('③ 未来槽位 ⇒ 拒绝（不补未发生的槽位）', () => {
  const now = SLOT - 60_000
  const verdict = validateManualCatchUp(task(), String(SLOT), now)
  assert.equal(verdict.ok, false)
  assert.match(verdict.error, /不在过去/)
})

test('④ every 任务 ⇒ 拒绝（没有槽位概念）', () => {
  const verdict = validateManualCatchUp(
    task({ schedule: { kind: 'every', seconds: 3600, label: '每 3600 秒' } }),
    String(SLOT),
    SLOT + 60_000,
  )
  assert.equal(verdict.ok, false)
  assert.match(verdict.error, /只有 cron 任务/)
})

test('⑤ catchUp != once ⇒ 拒绝（不做补跑记账）', () => {
  const verdict = validateManualCatchUp(task({ catchUp: 'skip' }), String(SLOT), SLOT + 60_000)
  assert.equal(verdict.ok, false)
  assert.match(verdict.error, /catchUp 不是 once/)
})

test('⑥ 缺参数 / 非整数毫秒 ⇒ 拒绝（fail-closed，不猜）', () => {
  const empty = validateManualCatchUp(task(), '', SLOT + 60_000)
  assert.equal(empty.ok, false)
  assert.match(empty.error, /缺少槽位参数/)
  const bad = validateManualCatchUp(task(), 'abc', SLOT + 60_000)
  assert.equal(bad.ok, false)
  assert.match(bad.error, /正整数毫秒时间戳/)
  const float = validateManualCatchUp(task(), String(SLOT + 0.5), SLOT + 60_000)
  assert.equal(float.ok, false)
  assert.match(float.error, /正整数毫秒时间戳/)
})
