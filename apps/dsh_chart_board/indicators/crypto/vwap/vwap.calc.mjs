/**
 * VWAP 三线版 —— 三根不同周期的滚动成交量加权均价（窗口含当前根，跨日不重置）。
 *
 * 口径见同目录 README.md：
 *   - PV_i = turnover_i                    （KLineChart dataList 的报价币成交额，最准确）
 *         或 (H_i+L_i+C_i)/3 × V_i          （缺 turnover 时的典型价回退）
 *   - VWAP_p = Σ PV / Σ V                   （最近 p 根；V 非正/非有限或 PV 非有限的 bar
 *                                            从分子分母同时剔除，即"坏根跳过"）
 *   - 前 p−1 根没有完整窗口 ⇒ null；三条线互相独立，p 的顺序不影响结果。
 *
 * bars: KLineChart dataList；params: { p1, p2, p3 }
 * 返回 { vwap1, vwap2, vwap3 }，三个数组均与 bars 等长。
 */
const DEF = [20, 60, 120]
const KEYS = ['p1', 'p2', 'p3']

export default function calc(bars, params) {
  const n = bars.length
  const out = [new Array(n).fill(null), new Array(n).fill(null), new Array(n).fill(null)]
  if (n === 0) return { vwap1: out[0], vwap2: out[1], vwap3: out[2] }

  const periods = KEYS.map((key, j) => {
    const x = Number(params && params[key])
    return Number.isFinite(x) ? Math.max(2, Math.min(5000, Math.round(x))) : DEF[j]
  })

  // 前缀和（坏根不计入；减法取窗口，O(n) 而非 O(n·p)）
  const cumPV = new Float64Array(n + 1)
  const cumV = new Float64Array(n + 1)
  for (let i = 0; i < n; i++) {
    const b = bars[i]
    const v = Number(b.volume)
    let pv = Number(b.turnover)
    if (!Number.isFinite(pv) || pv < 0) {
      const h = Number(b.high)
      const l = Number(b.low)
      const c = Number(b.close)
      pv = (Number.isFinite(h) && Number.isFinite(l) && Number.isFinite(c)) ? ((h + l + c) / 3) * v : NaN
    }
    const valid = Number.isFinite(v) && v > 0 && Number.isFinite(pv)
    cumPV[i + 1] = cumPV[i] + (valid ? pv : 0)
    cumV[i + 1] = cumV[i] + (valid ? v : 0)
  }

  for (let j = 0; j < periods.length; j++) {
    const p = periods[j]
    const dst = out[j]
    for (let i = p - 1; i < n; i++) {
      const dv = cumV[i + 1] - cumV[i + 1 - p]
      if (dv > 0) {
        const dpv = cumPV[i + 1] - cumPV[i + 1 - p]
        dst[i] = dpv / dv
      }
    }
  }

  return { vwap1: out[0], vwap2: out[1], vwap3: out[2] }
}
