/**
 * dsh-data-daily 终止归因回归（DEF-20261130-05，2026-12-02）。
 *
 * 跑法：`node --test apps/dsh_data_daily/test/terminator.test.mjs`
 *
 * 背景（为什么有这个入口）：
 *   11-24 / 11-29 / 11-30 三次「进程族无终态终止」，其中 11-30 那轮只留下
 *   `exitCode=4294967295`，**没有任何一方记下"谁杀的"**。本单 acceptance 要求：
 *   0xFFFFFFFF 复现时台账能指认终止者（父进程退出码 / OS 事件 / job 对象三者之一）。
 *   本组用例钉死 `classifyTerminator` 的**判定顺序与"不知道就说不知道"**：
 *     ① 正常码 0~4 ⇒ normal（不该采集任何归因）；
 *     ② 超时被杀 ⇒ timeout_self（自己杀的，不赖外部）；
 *     ③ 引擎停用 ⇒ engine_shutdown（dispose 路径）；
 *     ④ OS 事件命中 ⇒ os_event（带事件摘要）；
 *     ⑤ 引擎父进程已死 ⇒ ancestor_died（父链/Job 随杀）；
 *     ⑥ 什么都没有 ⇒ unknown_abnormal + 十六进制码（**不许猜**）；
 *     ⑦ 十六进制格式：4294967295 ⇒ 0xFFFFFFFF、3221225477 ⇒ 0xC0000005。
 *
 * ⚠️ 只调用纯函数：**不启动引擎、不读 `~/.dsh`、不跑 PowerShell 探针**。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { classifyTerminator, isAbnormalTermination } from '../engine.js'

const base = { exitCode: 4294967295, signal: null, timedOut: false }

test('⓪ 触发面：只有 NTSTATUS 段/-1 才算异常终止（ADATA_SKIP 跳过码 75 不算）', () => {
  for (const code of [4294967295, -1, 3221225477, -1073741819, 3221225786]) {
    assert.equal(isAbnormalTermination(code), true, `code=${code} 应算异常终止`)
  }
  // 🔴 2026-12-02 实测：75 是 ADATA_SKIP（memory/disk skip）的合法跳过码；
  //    把它当异常会让每次正常跳过都去跑 OS 事件探针 ⇒ memory-skip ③ 超时变红。
  for (const code of [0, 1, 2, 3, 4, 75, 137, null, undefined]) {
    assert.equal(isAbnormalTermination(code), false, `code=${code} 不该算异常终止`)
  }
})

test('① 正常退出码 0~4 ⇒ normal（不采集归因）', () => {
  for (const code of [0, 1, 2, 3, 4]) {
    const r = classifyTerminator({ ...base, exitCode: code }, { engineStopping: true })
    assert.equal(r.verdict, 'normal')
  }
})

test('② timedOut ⇒ timeout_self（优先级高于引擎停用/OS 事件）', () => {
  const r = classifyTerminator({ ...base, timedOut: true }, {
    engineStopping: true,
    windowsEvents: [{ id: 1000 }],
  })
  assert.equal(r.verdict, 'timeout_self')
})

test('③ 引擎停用 ⇒ engine_shutdown', () => {
  const r = classifyTerminator(base, { engineStopping: true })
  assert.equal(r.verdict, 'engine_shutdown')
})

test('④ OS 事件命中 ⇒ os_event，且事件摘要进记录', () => {
  const ev = [{ ts: '2026-12-02 08:54:02', id: 1000, provider: 'Application Error', msg: 'python.exe' }]
  const r = classifyTerminator(base, { engineStopping: false, windowsEvents: ev })
  assert.equal(r.verdict, 'os_event')
  assert.equal(r.windowsEvents.length, 1)
  assert.equal(r.windowsEvents[0].id, 1000)
})

test('⑤ 引擎父进程已死 ⇒ ancestor_died', () => {
  const r = classifyTerminator(base, { engineParentAlive: false })
  assert.equal(r.verdict, 'ancestor_died')
})

test('⑥ 无任何证据 ⇒ unknown_abnormal（如实说不知道，不猜）', () => {
  const r = classifyTerminator(base, { engineParentAlive: true, windowsEvents: [] })
  assert.equal(r.verdict, 'unknown_abnormal')
  assert.match(r.why, /不知道|需 Job|审计/)
})

test('⑦ 十六进制与标签：0xFFFFFFFF / 0xC0000005', () => {
  const a = classifyTerminator({ ...base, exitCode: 4294967295 })
  assert.equal(a.exitCodeHex, '0xFFFFFFFF')
  assert.match(String(a.knownLabel), /-1/)
  const b = classifyTerminator({ ...base, exitCode: 3221225477 })
  assert.equal(b.exitCodeHex, '0xC0000005')
  const c = classifyTerminator({ ...base, exitCode: -1073741819 })
  assert.equal(c.exitCodeHex, '0xC0000005')
})

test('⑧ 无退出码（null）也能判定，且 hex 为 null', () => {
  const r = classifyTerminator({ exitCode: null, signal: null, timedOut: false },
    { engineParentAlive: true, windowsEvents: [] })
  assert.equal(r.exitCodeHex, null)
  assert.equal(r.verdict, 'unknown_abnormal')
})
