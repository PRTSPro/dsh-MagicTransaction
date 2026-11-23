/**
 * 趋势状态（金融状态指标 v6c 的 B 层）
 *
 * 输入 = 价格滚动分位 pct（见 regime_px_pct.calc.mjs，同一口径）
 * 规则 = 双阈值滞回：
 *   pct > hi        → 1（多头区）
 *   pct < lo        → 0（空仓/离场区）
 *   lo ≤ pct ≤ hi   → 维持上一状态（前 window 根内首次有效值之前为 0）
 *
 * 为什么用滞回而不是单阈值：单阈值在阈值附近会来回抖动，每次翻面都付一次交易成本。
 * 实测（报告\策略研发\加密市场状态指标_20261118.md §5 v2 归因）：
 *   B2 单阈值价格分位 52.5% / MDD −31.5% / 夏普 1.41
 *   B4 滞回 0.55/0.45 55.0% / MDD −27.6% / 夏普 1.46   ← v6c 采用
 *   B3 只用 ΔLSR      29.0% / MDD −53.5% / 夏普 0.91   ← 更差，未采用
 *
 * 输出 state（0/1）与 pct（原始分位，便于看阈值卡在哪）。
 */

function intParam(v, def, lo, hi) {
  const x = Math.round(Number(v))
  if (!Number.isFinite(x)) return def
  return Math.min(hi, Math.max(lo, x))
}

function numParam(v, def, lo, hi) {
  const x = Number(v)
  if (!Number.isFinite(x)) return def
  return Math.min(hi, Math.max(lo, x))
}

export default function calc(bars, params) {
  const n = bars.length
  const pct = new Array(n).fill(null)
  const state = new Array(n).fill(null)
  if (n === 0) return { state, pct }

  const W = intParam(params.window, 540, 20, 1500)
  const HI = numParam(params.hi, 0.55, 0.51, 0.99)
  const LO = numParam(params.lo, 0.45, 0.01, 0.49)
  const hi = Math.max(HI, LO + 0.01)
  const lo = LO

  const close = bars.map((b) => Number(b.close))

  let held = 0
  let started = false

  for (let i = 0; i < n; i += 1) {
    let p = null
    if (i >= W - 1) {
      const c = close[i]
      if (Number.isFinite(c)) {
        let less = 0
        let equal = 0
        let valid = 0
        for (let k = i - W + 1; k <= i; k += 1) {
          const x = close[k]
          if (!Number.isFinite(x)) continue
          valid += 1
          if (x < c) less += 1
          else if (x === c) equal += 1
        }
        if (valid > 0) p = (less + (equal + 1) / 2) / valid
      }
    }
    pct[i] = p
    if (p === null) continue

    if (p > hi) held = 1
    else if (p < lo) held = 0
    else if (!started) held = p >= 0.5 ? 1 : 0
    started = true
    state[i] = held
  }

  return { state, pct }
}
