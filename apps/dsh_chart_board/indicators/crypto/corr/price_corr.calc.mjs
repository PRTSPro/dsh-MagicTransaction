/**
 * 价格相关系数（CTI / Correlation Trend Indicator）
 * r = Pearson(close_{i−N+1..i}, x = 0..N−1)
 *   = Σ(x−x̄)(y−ȳ) / sqrt(Σ(x−x̄)² · Σ(y−ȳ)²)
 *
 * 窗口含当前根，前 N−1 根为 null。
 * 每个窗口以最老一根收盘价为基准做中心化（d = y − ref），
 * 避免价格绝对值大时 N·Σy² 与 (Σy)² 相减的灾难性抵消。
 */
export default function calc(bars, params) {
  const n = bars.length
  const out = new Array(n).fill(null)
  if (n === 0) return { corr: out }

  const N = Math.max(2, Math.round(Number(params.n)))
  if (!Number.isFinite(N) || N > n) return { corr: out }

  // x = 0..N−1：Σx、Σ(x−x̄)² 都是常数。
  const Sx = (N * (N - 1)) / 2
  const denomX = (N * N * (N * N - 1)) / 12

  for (let i = N - 1; i < n; i++) {
    const start = i - N + 1
    const ref = Number(bars[start].close)
    let Sd = 0
    let Sd2 = 0
    let Swd = 0
    for (let k = 0; k < N; k++) {
      const d = Number(bars[start + k].close) - ref
      Sd += d
      Sd2 += d * d
      Swd += k * d
    }

    const denomY = N * Sd2 - Sd * Sd
    // 价格不变（或方差小于浮点噪声）时线性相关无定义，约定输出 0。
    if (denomY > 1e-12 * Math.max(N * Sd2, 1)) {
      let r = (N * Swd - Sx * Sd) / Math.sqrt(denomX * denomY)
      if (r > 1) r = 1
      else if (r < -1) r = -1
      out[i] = r
    } else {
      out[i] = 0
    }
  }

  return { corr: out }
}
