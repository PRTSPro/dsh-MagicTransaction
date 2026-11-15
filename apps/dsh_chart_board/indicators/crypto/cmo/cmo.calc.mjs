/**
 * CMO —— 钱德动量振荡器（口径见同目录 README.md）
 * bars: KLineChart dataList（timestamp 为毫秒 UTC）
 * params: { n, m }
 * 返回 { cmo: (number|null)[] }，与 bars 等长。
 */
export default function calc(bars, params) {
  const n = bars.length
  const out = new Array(n).fill(null)
  if (n === 0) return { cmo: out }

  const N = Math.max(2, Math.round(Number(params.n)))
  const M = Math.max(1, Math.round(Number(params.m)))

  let dt = 0
  for (let i = 1; i < n; i++) {
    const d = bars[i].timestamp - bars[i - 1].timestamp
    if (d > 0) { dt = d; break }
  }
  if (!(dt > 0)) dt = 60 * 1000
  const step = M * dt

  const bC = []   // 每个桶的 close（末桶持续更新）
  const P = []    // P[k] = Σ_{m=1..k} |bC[m]−bC[m−1]|，与 bC 等长
  let j = -1
  let curB = null

  for (let i = 0; i < n; i++) {
    const b = Math.floor(bars[i].timestamp / step) * step
    const c = Number(bars[i].close)
    if (b !== curB) {
      curB = b
      if (bC.length === 0) {
        bC.push(c)
        P.push(0)
      } else {
        bC.push(c)
        P.push(P[P.length - 1] + Math.abs(bC[bC.length - 1] - bC[bC.length - 2]))
      }
      j = bC.length - 1
    } else {
      bC[j] = c
      P[j] = j === 0 ? 0 : P[j - 1] + Math.abs(bC[j] - bC[j - 1])
    }
    if (j >= N) {
      const dv = P[j] - P[j - N]
      out[i] = dv > 0 ? (100 * (bC[j] - bC[j - N]) / dv) : 0
    }
  }
  return { cmo: out }
}
