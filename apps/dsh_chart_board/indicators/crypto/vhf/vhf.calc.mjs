/**
 * VHF —— 垂直水平过滤（口径见同目录 README.md）
 * bars: KLineChart dataList；params: { n, a, p }
 * 返回 { vhf: (number|null)[] }
 */
export default function calc(bars, params) {
  const n = bars.length
  const out = new Array(n).fill(null)
  if (n === 0) return { vhf: out }

  const N = Math.max(2, Math.round(Number(params.n)))
  const a = Number(params.a)
  const P = Math.max(1, Math.round(Number(params.p)))

  const c = new Array(n)
  for (let i = 0; i < n; i++) c[i] = Number(bars[i].close)

  const pre = new Float64Array(n)
  for (let i = 1; i < n; i++) pre[i] = pre[i - 1] + Math.abs(c[i] - c[i - 1])

  // 升序窗口（多重集）。N 很小（默认 20），二分插入 + 移位足够快。
  const win = []
  const lowerBound = (x) => {
    let lo = 0, hi = win.length
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      if (win[mid] < x) lo = mid + 1
      else hi = mid
    }
    return lo
  }

  for (let i = 0; i < n; i++) {
    const v = c[i]
    const pos = lowerBound(v)
    win.splice(pos, 0, v)
    if (i >= N) {
      const old = c[i - N]
      const q = lowerBound(old)
      if (q < win.length && win[q] === old) win.splice(q, 1)
    }
    if (i >= N) {
      const k = Math.min(P, win.length)
      let top = 0, bot = 0
      for (let q = 0; q < k; q++) {
        top += win[win.length - 1 - q]
        bot += win[q]
      }
      const dv = pre[i] - pre[i - N]
      out[i] = dv > 0 ? (a * (top / k - bot / k) / dv) : 0
    }
  }
  return { vhf: out }
}
