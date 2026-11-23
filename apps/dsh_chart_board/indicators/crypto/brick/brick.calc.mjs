/**
 * 砖型图（通达信「短期砖型图指标」的加密域复现，参数化版）
 *
 * 口径（与 报告\策略研发\加密砖型因子适配研究_20261118.md §1 完全一致）：
 *   pos    = (close − LLV(low,N)) / (HHV(high,N) − LLV(low,N)) × 100        // N 根窗口 RSV
 *   S_k(x) = 通达信 SMA(x, k, 1) ⇒ 等价于 alpha = 1/k 的 EMA
 *   brick  = max( S_n2(S_n2(pos)) + S_n1(pos) − 10 − dedband , 0 )
 *
 * 原版参数 N=4 / n1=4 / n2=6 / dedband=4 ⇒ brick = max(S6(S6(pos)) + S4(pos) − 14, 0)
 * （与原文 VAR1A=10−pos、VAR2A=110−S4(pos)、VAR5A=S6(S6(pos))+100、VAR6A=VAR5A−VAR2A 逐项等价）
 *
 * 除零保护：HHV==LLV（连续 N 根完全相同 / 停牌一字板）时 pos 取 50（中位），
 *   与原式 0/0 = NaN 不同 —— 回测里 NaN 会被丢，图上会断线，取中位更能看清"没信息"这件事。
 *
 * 灰化条件（2026-11-19 第 2 版，取代已废弃的「整幅背景带」方案）：
 *   VWAP(vwap_n) 用的是滚动成交量加权均价（口径与 vwap 族一致：优先 turnover 报价币成交额，
 *   缺省回退典型价 (H+L+C)/3 × volume；坏根从分子分母同时剔除）。
 *   中轨 = close 的 SMA(bb_n)（布林带的中轨就是它，上下轨不参与判定）。
 *   输出 vwap_side：1 = VWAP ≥ 中轨，0 = VWAP < 中轨，null = 预热段无法判定。
 *   上色规则在 figures 层（brick.json 的 dimKey），不在这里改 brick 的值：
 *     side=1 ⇒ 红（升）砖保持红、绿（降）砖变灰；side=0 ⇒ 绿保持绿、红变灰。
 *   ⚠️ 上上版把 VWAP 与布林「上/下轨」比、且用 bg_hi/bg_lo 画整幅背景 —— 那个方案已整条删除：
 *      VWAP(n) 与 SMA(n) 同为 n 根均价，天然贴在带内（(VWAP6−SMA6) 相对半带宽中位仅 −0.02），
 *      触发率极低；而且 attrs 里返回 width=整幅宽度会让每根命中 bar 都横跨全图（实测糊成一片）。
 *
 * bars: KLineChart dataList（timestamp 毫秒 UTC）
 * params: { n, n1, n2, dedband, bb_n, vwap_n, dim_on }
 * 返回 { brick, pos, pos_k, vwap_side }，与 bars 等长，前导无效值为 null。
 *   pos_k = 2·pos − (10 + dedband) —— pos 换到砖型图的刻度上，供两条线叠画同副图。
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

/** 滚动 VWAP：最近 len 根内 ΣPV / ΣV；坏根（V≤0 或 PV 非有限）分子分母同时剔除。 */
function rollingVwap(bars, len) {
  const n = bars.length
  const out = new Array(n).fill(null)
  if (len < 1) return out
  const cumPV = new Float64Array(n + 1)
  const cumV = new Float64Array(n + 1)
  for (let i = 0; i < n; i += 1) {
    const b = bars[i]
    const v = Number(b.volume)
    let pv = Number(b.turnover)
    if (!Number.isFinite(pv) || pv < 0) {
      const h = Number(b.high)
      const l = Number(b.low)
      const c = Number(b.close)
      pv = (Number.isFinite(h) && Number.isFinite(l) && Number.isFinite(c)) ? ((h + l + c) / 3) * v : NaN
    }
    const ok = Number.isFinite(v) && v > 0 && Number.isFinite(pv)
    cumPV[i + 1] = cumPV[i] + (ok ? pv : 0)
    cumV[i + 1] = cumV[i] + (ok ? v : 0)
  }
  for (let i = len - 1; i < n; i += 1) {
    const dv = cumV[i + 1] - cumV[i + 1 - len]
    if (dv > 0) out[i] = (cumPV[i + 1] - cumPV[i + 1 - len]) / dv
  }
  return out
}

/** 对 close 的简单均线（= 布林中轨）。 */
function rollingSma(bars, len) {
  const n = bars.length
  const out = new Array(n).fill(null)
  if (len < 1) return out
  for (let i = len - 1; i < n; i += 1) {
    let sum = 0
    let bad = false
    for (let j = i - len + 1; j <= i; j += 1) {
      const c = Number(bars[j].close)
      if (!Number.isFinite(c)) { bad = true; break }
      sum += c
    }
    if (!bad) out[i] = sum / len
  }
  return out
}

export default function calc(bars, params) {
  const n = bars.length
  const brick = new Array(n).fill(null)
  const posOut = new Array(n).fill(null)
  const posK = new Array(n).fill(null)
  const side = new Array(n).fill(null)
  if (n === 0) return { brick, pos: posOut, pos_k: posK, vwap_side: side }

  const N = intParam(params.n, 4, 2, 200)
  const N1 = intParam(params.n1, 4, 2, 200)
  const N2 = intParam(params.n2, 6, 2, 200)
  const DED = numParam(params.dedband, 4, 0, 100)
  const BB_N = intParam(params.bb_n, 20, 2, 500)
  const VW_N = intParam(params.vwap_n, 6, 2, 5000)
  const DIM_ON = intParam(params.dim_on, 1, 0, 1)

  const a1 = 1 / N1
  const a2 = 1 / N2
  let e1 = null   // S_n1(pos)
  let e2 = null   // S_n2(pos)
  let e3 = null   // S_n2(S_n2(pos))

  for (let i = 0; i < n; i++) {
    if (i < N - 1) continue          // 窗口不足，前导留 null
    let hh = -Infinity
    let ll = Infinity
    for (let k = i - N + 1; k <= i; k += 1) {
      const h = Number(bars[k].high)
      const l = Number(bars[k].low)
      if (h > hh) hh = h
      if (l < ll) ll = l
    }
    const c = Number(bars[i].close)
    const rng = hh - ll
    const pos = rng > 0 ? ((c - ll) / rng) * 100 : 50
    posOut[i] = pos
    // 与砖型图同刻度：位置恒定为 p 时 brick = 2p − 10 − dedband ⇒ 换回 p 用 (brick + 10 + dedband)/2，
    // 这里给出等价写法 2p − (10 + dedband)，让两条线能叠在同一副图直接比高低。
    posK[i] = 2 * pos - (10 + DED)

    e1 = e1 === null ? pos : e1 + a1 * (pos - e1)
    e2 = e2 === null ? pos : e2 + a2 * (pos - e2)
    e3 = e3 === null ? e2 : e3 + a2 * (e2 - e3)

    const v6 = e3 + e1 - 10 - DED
    brick[i] = v6 > 0 ? v6 : 0
  }

  if (DIM_ON === 1) {
    const vw = rollingVwap(bars, VW_N)
    const mid = rollingSma(bars, BB_N)
    for (let i = 0; i < n; i += 1) {
      const w = vw[i]
      const m = mid[i]
      if (w === null || m === null) continue
      side[i] = w >= m ? 1 : 0
    }
  }

  return { brick, pos: posOut, pos_k: posK, vwap_side: side }
}
