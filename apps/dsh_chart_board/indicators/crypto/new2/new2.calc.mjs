/**
 * NEW2 —— |net21| × signedER42 × 2^((σ_short−σ_long)×scale)
 * 口径见同目录 README.md；ddof=1（样本标准差）。
 */
function stddevSamp(a, from, count) {
  let mean = 0
  for (let i = from; i < from + count; i++) mean += a[i]
  mean /= count
  let ss = 0
  for (let i = from; i < from + count; i++) {
    const d = a[i] - mean
    ss += d * d
  }
  return Math.sqrt(ss / (count - 1))
}

export default function calc(bars, params) {
  const n = bars.length
  const out = new Array(n).fill(null)
  if (n === 0) return { new2: out }

  const S = Math.max(2, Math.round(Number(params.short)))
  const L = Math.max(S + 1, Math.round(Number(params.long)))
  const NET = Math.max(2, Math.round(Number(params.net)))
  const ER = Math.max(2, Math.round(Number(params.er)))
  const scale = Number(params.scale)

  const c = new Array(n)
  const r1 = new Float64Array(n)
  const pre = new Float64Array(n)
  for (let i = 0; i < n; i++) c[i] = Number(bars[i].close)
  for (let i = 1; i < n; i++) {
    r1[i] = c[i] / c[i - 1] - 1
    pre[i] = pre[i - 1] + Math.abs(c[i] - c[i - 1])
  }

  const need = Math.max(L, NET, ER)
  for (let i = need; i < n; i++) {
    const ss = stddevSamp(r1, i - S + 1, S)
    const sl = stddevSamp(r1, i - L + 1, L)
    const exp = Math.max(-100, Math.min(100, (ss - sl) * scale))
    const mult = Math.pow(2, exp)
    const net = (c[i] / c[i - NET] - 1) * 100
    const dv = pre[i] - pre[i - ER]
    const er = dv > 0 ? (c[i] - c[i - ER]) / dv : 0
    out[i] = Math.abs(net) * er * mult
  }
  return { new2: out }
}
