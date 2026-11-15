/**
 * ER —— Kaufman 效率比（无向）
 * ER = |c[i] − c[i−N]| / Σ_{k=i−N+1..i} |c[k] − c[k−1]|
 */
export default function calc(bars, params) {
  const n = bars.length
  const out = new Array(n).fill(null)
  if (n === 0) return { er: out }
  const N = Math.max(2, Math.round(Number(params.n)))

  const c = new Array(n)
  const pre = new Float64Array(n)
  for (let i = 0; i < n; i++) c[i] = Number(bars[i].close)
  for (let i = 1; i < n; i++) pre[i] = pre[i - 1] + Math.abs(c[i] - c[i - 1])

  for (let i = N; i < n; i++) {
    const dv = pre[i] - pre[i - N]
    out[i] = dv > 0 ? Math.abs(c[i] - c[i - N]) / dv : 0
  }
  return { er: out }
}
