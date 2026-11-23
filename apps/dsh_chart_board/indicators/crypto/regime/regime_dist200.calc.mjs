/**
 * 相对长期均线的距离（过热/超跌的绝对刻度）
 *
 * dist[i] = (close[i] / SMA(close, N) − 1) × 100   （单位：%）
 *
 * 与「滚动分位」的区别（这条很关键）：
 *   分位说"相对自己最近这一段有多高"，绝对距离说"离均线有多远"。
 *   整段行情都处在高波动 regime 时，相对分位会告诉你"正常"，而绝对距离仍然是 30%+。
 *   报告 §15.1 用它诊断回撤：v6c 五段最深回撤的峰值日 dist200 全部在 +0.305~+0.847，
 *   即「每次大回撤都从价格远离 MA200 的位置开始」。
 *
 * ⚠️ 实测边界（§15.3）：拿它当「过热就减仓」的闸门，全样本上跑输同剂量均匀降仓，
 *    2023+ 的改善只是 2024 单年凑的。**它只适合当描述性刻度，不是已验证的择时信号。**
 */

function intParam(v, def, lo, hi) {
  const x = Math.round(Number(v))
  if (!Number.isFinite(x)) return def
  return Math.min(hi, Math.max(lo, x))
}

export default function calc(bars, params) {
  const n = bars.length
  const dist = new Array(n).fill(null)
  if (n === 0) return { dist }

  const N = intParam(params.window, 200, 5, 1000)
  const close = bars.map((b) => Number(b.close))

  let sum = 0
  let cnt = 0
  for (let i = 0; i < n; i += 1) {
    const c = close[i]
    sum += Number.isFinite(c) ? c : 0
    cnt += 1
    if (cnt > N) {
      const drop = close[i - N]
      sum -= Number.isFinite(drop) ? drop : 0
      cnt -= 1
    }
    if (cnt === N && sum > 0 && Number.isFinite(c)) {
      const ma = sum / N
      dist[i] = (c / ma - 1) * 100
    }
  }

  return { dist }
}
