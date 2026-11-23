/**
 * 价格滚动分位（金融市场状态指标 v6c 的 B 层原始输入）
 *
 * pct[i] = close[i] 在过去 window 根收盘价中的百分位排名（0~1）
 *   - 用 average rank（并列取平均），与 pandas `rolling(W).rank(pct=True)` 一致
 *   - **因果**：只用 [i-window+1, i] 这一段，不碰未来
 *     （横截面 rank 可以全样本算，时间序列 rank 必须滚动 —— 这是本仓踩过的坑，
 *      见 .agents/docs/已知陷阱.md「时间序列研究里 rank(pct=True) / qcut 直接用 = 前视」）
 *
 * 用途：v6c 的 B 层用 `pct > 0.55 进场 / < 0.45 离场 / 中间维持` 的滞回决定方向，
 *       `regime_trend` 是它的可直接上图版本。
 */

function intParam(v, def, lo, hi) {
  const x = Math.round(Number(v))
  if (!Number.isFinite(x)) return def
  return Math.min(hi, Math.max(lo, x))
}

export default function calc(bars, params) {
  const n = bars.length
  const pct = new Array(n).fill(null)
  if (n === 0) return { pct }

  const W = intParam(params.window, 540, 20, 1500)
  const close = bars.map((b) => Number(b.close))

  for (let i = 0; i < n; i += 1) {
    if (i < W - 1) continue
    const c = close[i]
    if (!Number.isFinite(c)) continue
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
    if (valid === 0) continue
    // average rank（1-based）再除以有效根数
    const avgRank = less + (equal + 1) / 2
    pct[i] = avgRank / valid
  }

  return { pct }
}
