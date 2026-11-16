/**
 * client.indicators.js —— 加密指标库（**生成文件，请勿手改**）
 *
 * 由 `tools/build-indicator-chunk.mjs` 从 `indicators/` 编译生成。
 *   sourceHash = 67ea9ee11e8e46d5b36ff9d05f76ab4ef9ba5d2a7a7b35bdaa13b089dc3e08d0
 *   files      = 32
 *   variants   = 13
 *   生成时间   = 2026-11-16T02:09:53.155Z
 *
 * 改指标：改 indicators/<market>/<family>/ 下的 json/calc/README，然后重跑构建脚本。
 * Host 端 /chart-board/api/indicators 会返回实时 sourceHash；与这里不一致 ⇒ 页面提示需重建。
 */
window.__ModuleLoader__.load({
  id: '@local/dsh-chart-board-ui',
  chunk: 'client.indicators.js',
  factory: (require) => {
    var meta = {
  "sourceHash": "67ea9ee11e8e46d5b36ff9d05f76ab4ef9ba5d2a7a7b35bdaa13b089dc3e08d0",
  "builtAt": "2026-11-16T02:09:53.156Z",
  "markets": {
    "crypto": {
      "market": "crypto",
      "families": [
        {
          "id": "cmo",
          "label": "CMO 钱德动量",
          "variants": [
            {
              "id": "cmo",
              "family": "cmo",
              "familyLabel": "CMO 钱德动量",
              "label": "CMO 7",
              "market": "crypto",
              "kind": "pane",
              "engine": "cb",
              "order": 10,
              "precision": 2,
              "description": "钱德动量振荡器：100×(bC[j]−bC[j−N]) / Σ|ΔbC|，M 根重采样后计算；>0 多头动量、<0 空头动量。",
              "params": [
                {
                  "key": "n",
                  "label": "回看桶数 N",
                  "type": "int",
                  "default": 7,
                  "min": 2,
                  "max": 200,
                  "step": 1
                },
                {
                  "key": "m",
                  "label": "重采样桶宽 M（根）",
                  "type": "int",
                  "default": 1,
                  "min": 1,
                  "max": 288,
                  "step": 1
                }
              ],
              "figures": [
                {
                  "key": "cmo",
                  "title": "CMO: ",
                  "type": "line",
                  "color": "#4c9aff"
                }
              ],
              "lines": [
                {
                  "value": 0,
                  "label": "零轴",
                  "color": "#666666",
                  "dashed": true
                }
              ],
              "calc": "cmo.calc.mjs"
            }
          ]
        },
        {
          "id": "vhf",
          "label": "VHF 趋势强度",
          "variants": [
            {
              "id": "vhf",
              "family": "vhf",
              "familyLabel": "VHF 趋势强度",
              "label": "VHF 20",
              "market": "crypto",
              "kind": "pane",
              "engine": "cb",
              "order": 20,
              "precision": 4,
              "description": "垂直水平过滤：a×(前 P 高收盘均值 − 前 P 低收盘均值) / Σ|Δclose|；高=趋势干净，低=震荡。",
              "params": [
                {
                  "key": "n",
                  "label": "窗口 N",
                  "type": "int",
                  "default": 20,
                  "min": 2,
                  "max": 500,
                  "step": 1
                },
                {
                  "key": "a",
                  "label": "幅度系数 a",
                  "type": "float",
                  "default": 1,
                  "min": 0.01,
                  "max": 10,
                  "step": 0.01
                },
                {
                  "key": "p",
                  "label": "极值根数 P",
                  "type": "int",
                  "default": 1,
                  "min": 1,
                  "max": 20,
                  "step": 1
                }
              ],
              "figures": [
                {
                  "key": "vhf",
                  "title": "VHF: ",
                  "type": "line",
                  "color": "#ffb454"
                }
              ],
              "lines": [
                {
                  "value": 0.3,
                  "label": "vhf_min 0.3",
                  "color": "#666666",
                  "dashed": true
                }
              ],
              "calc": "vhf.calc.mjs"
            }
          ]
        },
        {
          "id": "er",
          "label": "ER 效率比",
          "variants": [
            {
              "id": "er",
              "family": "er",
              "familyLabel": "ER 效率比",
              "label": "ER 42（无向）",
              "market": "crypto",
              "kind": "pane",
              "engine": "cb",
              "order": 30,
              "precision": 4,
              "description": "Kaufman 效率比：|净位移| / 路径长度，0..1；高=趋势干净，低=来回磨。",
              "params": [
                {
                  "key": "n",
                  "label": "窗口 N",
                  "type": "int",
                  "default": 42,
                  "min": 2,
                  "max": 1000,
                  "step": 1
                }
              ],
              "figures": [
                {
                  "key": "er",
                  "title": "ER: ",
                  "type": "line",
                  "color": "#26c6da"
                }
              ],
              "lines": [],
              "calc": "er.calc.mjs"
            },
            {
              "id": "er_signed",
              "family": "er",
              "familyLabel": "ER 效率比",
              "label": "ER 42（有向）",
              "market": "crypto",
              "kind": "pane",
              "engine": "cb",
              "order": 31,
              "precision": 4,
              "description": "有向效率比：净位移（带符号）/ 路径长度，−1..+1；正=净涨、负=净跌，绝对值=效率。",
              "params": [
                {
                  "key": "n",
                  "label": "窗口 N",
                  "type": "int",
                  "default": 42,
                  "min": 2,
                  "max": 1000,
                  "step": 1
                }
              ],
              "figures": [
                {
                  "key": "er",
                  "title": "ER±: ",
                  "type": "line",
                  "color": "#ab7df6"
                }
              ],
              "lines": [
                {
                  "value": 0,
                  "label": "零轴",
                  "color": "#666666",
                  "dashed": true
                }
              ],
              "calc": "er_signed.calc.mjs"
            }
          ]
        },
        {
          "id": "corr",
          "label": "CORR 价格相关系数",
          "variants": [
            {
              "id": "price_corr",
              "family": "corr",
              "familyLabel": "CORR 价格相关系数",
              "label": "价格相关系数 42",
              "market": "crypto",
              "kind": "pane",
              "engine": "cb",
              "order": 35,
              "precision": 4,
              "description": "N 根收盘价与时间序号的 Pearson 相关系数（−1..+1）；+1=完美上升直线，−1=完美下降直线，0=无线性趋势。",
              "params": [
                {
                  "key": "n",
                  "label": "窗口 N",
                  "type": "int",
                  "default": 42,
                  "min": 2,
                  "max": 1000,
                  "step": 1
                }
              ],
              "figures": [
                {
                  "key": "corr",
                  "title": "CORR: ",
                  "type": "line",
                  "color": "#b388ff"
                }
              ],
              "lines": [
                {
                  "value": 0,
                  "label": "零轴",
                  "color": "#666666",
                  "dashed": true
                },
                {
                  "value": 0.5,
                  "label": "+0.5",
                  "color": "#555555",
                  "dashed": true
                },
                {
                  "value": -0.5,
                  "label": "−0.5",
                  "color": "#555555",
                  "dashed": true
                }
              ],
              "calc": "price_corr.calc.mjs"
            }
          ]
        },
        {
          "id": "new2",
          "label": "NEW2 复合信号",
          "variants": [
            {
              "id": "new2",
              "family": "new2",
              "familyLabel": "NEW2 复合信号",
              "label": "NEW2（4/16/21/42）",
              "market": "crypto",
              "kind": "pane",
              "engine": "cb",
              "order": 40,
              "precision": 4,
              "description": "|net21| × 有向 ER42 × 2^((σ4−σ16)×100)：方向由 ER 定，波动压缩时放大。",
              "params": [
                {
                  "key": "short",
                  "label": "短波动窗口",
                  "type": "int",
                  "default": 4,
                  "min": 2,
                  "max": 60,
                  "step": 1
                },
                {
                  "key": "long",
                  "label": "长波动窗口",
                  "type": "int",
                  "default": 16,
                  "min": 3,
                  "max": 240,
                  "step": 1
                },
                {
                  "key": "net",
                  "label": "净涨跌根数",
                  "type": "int",
                  "default": 21,
                  "min": 2,
                  "max": 500,
                  "step": 1
                },
                {
                  "key": "er",
                  "label": "有向 ER 窗口",
                  "type": "int",
                  "default": 42,
                  "min": 2,
                  "max": 1000,
                  "step": 1
                },
                {
                  "key": "scale",
                  "label": "倍数缩放",
                  "type": "float",
                  "default": 100,
                  "min": 1,
                  "max": 1000,
                  "step": 1
                }
              ],
              "figures": [
                {
                  "key": "new2",
                  "title": "NEW2: ",
                  "type": "line",
                  "color": "#ffd166"
                }
              ],
              "lines": [
                {
                  "value": 0,
                  "label": "零轴",
                  "color": "#666666",
                  "dashed": true
                }
              ],
              "calc": "new2.calc.mjs"
            }
          ]
        },
        {
          "id": "ma",
          "label": "均线 MA/EMA",
          "variants": [
            {
              "id": "ma",
              "family": "ma",
              "familyLabel": "均线 MA/EMA",
              "label": "MA 5/10/20",
              "market": "crypto",
              "kind": "overlay",
              "engine": "kc",
              "kcName": "MA",
              "kcParams": [
                "p1",
                "p2",
                "p3"
              ],
              "order": 50,
              "description": "简单移动平均，默认 5/10/20，叠加主图。",
              "params": [
                {
                  "key": "p1",
                  "label": "MA1",
                  "type": "int",
                  "default": 5,
                  "min": 1,
                  "max": 500,
                  "step": 1
                },
                {
                  "key": "p2",
                  "label": "MA2",
                  "type": "int",
                  "default": 10,
                  "min": 1,
                  "max": 500,
                  "step": 1
                },
                {
                  "key": "p3",
                  "label": "MA3",
                  "type": "int",
                  "default": 20,
                  "min": 1,
                  "max": 500,
                  "step": 1
                }
              ]
            },
            {
              "id": "ema",
              "family": "ma",
              "familyLabel": "均线 MA/EMA",
              "label": "EMA 6/12/20",
              "market": "crypto",
              "kind": "overlay",
              "engine": "kc",
              "kcName": "EMA",
              "kcParams": [
                "p1",
                "p2",
                "p3"
              ],
              "order": 51,
              "description": "指数移动平均，默认 6/12/20，叠加主图。",
              "params": [
                {
                  "key": "p1",
                  "label": "EMA1",
                  "type": "int",
                  "default": 6,
                  "min": 1,
                  "max": 500,
                  "step": 1
                },
                {
                  "key": "p2",
                  "label": "EMA2",
                  "type": "int",
                  "default": 12,
                  "min": 1,
                  "max": 500,
                  "step": 1
                },
                {
                  "key": "p3",
                  "label": "EMA3",
                  "type": "int",
                  "default": 20,
                  "min": 1,
                  "max": 500,
                  "step": 1
                }
              ]
            }
          ]
        },
        {
          "id": "boll",
          "label": "布林带",
          "variants": [
            {
              "id": "boll",
              "family": "boll",
              "familyLabel": "布林带",
              "label": "BOLL 20/2",
              "market": "crypto",
              "kind": "overlay",
              "engine": "kc",
              "kcName": "BOLL",
              "kcParams": [
                "n",
                "k"
              ],
              "order": 52,
              "description": "布林带：中轨 MA20，上下轨 ±2 倍总体标准差。",
              "params": [
                {
                  "key": "n",
                  "label": "中轨窗口",
                  "type": "int",
                  "default": 20,
                  "min": 2,
                  "max": 500,
                  "step": 1
                },
                {
                  "key": "k",
                  "label": "标准差倍数",
                  "type": "float",
                  "default": 2,
                  "min": 0.1,
                  "max": 10,
                  "step": 0.1
                }
              ]
            }
          ]
        },
        {
          "id": "macd",
          "label": "MACD",
          "variants": [
            {
              "id": "macd",
              "family": "macd",
              "familyLabel": "MACD",
              "label": "MACD 12/26/9",
              "market": "crypto",
              "kind": "pane",
              "engine": "kc",
              "kcName": "MACD",
              "kcParams": [
                "fast",
                "slow",
                "signal"
              ],
              "order": 60,
              "description": "DIF/DEA/柱：EMA(12)−EMA(26)，DEA=EMA(DIF,9)。",
              "params": [
                {
                  "key": "fast",
                  "label": "快线",
                  "type": "int",
                  "default": 12,
                  "min": 1,
                  "max": 200,
                  "step": 1
                },
                {
                  "key": "slow",
                  "label": "慢线",
                  "type": "int",
                  "default": 26,
                  "min": 2,
                  "max": 400,
                  "step": 1
                },
                {
                  "key": "signal",
                  "label": "DEA",
                  "type": "int",
                  "default": 9,
                  "min": 1,
                  "max": 200,
                  "step": 1
                }
              ]
            }
          ]
        },
        {
          "id": "kdj",
          "label": "KDJ",
          "variants": [
            {
              "id": "kdj",
              "family": "kdj",
              "familyLabel": "KDJ",
              "label": "KDJ 9/3/3",
              "market": "crypto",
              "kind": "pane",
              "engine": "kc",
              "kcName": "KDJ",
              "kcParams": [
                "n",
                "m1",
                "m2"
              ],
              "order": 61,
              "description": "随机指标 K/D/J，窗口 9、平滑 3/3；J=3K−2D。",
              "params": [
                {
                  "key": "n",
                  "label": "RSV 窗口",
                  "type": "int",
                  "default": 9,
                  "min": 2,
                  "max": 200,
                  "step": 1
                },
                {
                  "key": "m1",
                  "label": "K 平滑",
                  "type": "int",
                  "default": 3,
                  "min": 1,
                  "max": 50,
                  "step": 1
                },
                {
                  "key": "m2",
                  "label": "D 平滑",
                  "type": "int",
                  "default": 3,
                  "min": 1,
                  "max": 50,
                  "step": 1
                }
              ]
            }
          ]
        },
        {
          "id": "rsi",
          "label": "RSI",
          "variants": [
            {
              "id": "rsi",
              "family": "rsi",
              "familyLabel": "RSI",
              "label": "RSI 6/12/24",
              "market": "crypto",
              "kind": "pane",
              "engine": "kc",
              "kcName": "RSI",
              "kcParams": [
                "p1",
                "p2",
                "p3"
              ],
              "order": 62,
              "description": "相对强弱指标三条线，默认 6/12/24。",
              "params": [
                {
                  "key": "p1",
                  "label": "RSI1",
                  "type": "int",
                  "default": 6,
                  "min": 1,
                  "max": 200,
                  "step": 1
                },
                {
                  "key": "p2",
                  "label": "RSI2",
                  "type": "int",
                  "default": 12,
                  "min": 1,
                  "max": 200,
                  "step": 1
                },
                {
                  "key": "p3",
                  "label": "RSI3",
                  "type": "int",
                  "default": 24,
                  "min": 1,
                  "max": 400,
                  "step": 1
                }
              ]
            }
          ]
        },
        {
          "id": "vol",
          "label": "成交量",
          "variants": [
            {
              "id": "vol",
              "family": "vol",
              "familyLabel": "成交量",
              "label": "VOL 5/10/20",
              "market": "crypto",
              "kind": "pane",
              "engine": "kc",
              "kcName": "VOL",
              "kcParams": [
                "p1",
                "p2",
                "p3"
              ],
              "order": 63,
              "description": "成交量柱 + 三条均量线（5/10/20）。",
              "params": [
                {
                  "key": "p1",
                  "label": "MA1",
                  "type": "int",
                  "default": 5,
                  "min": 1,
                  "max": 200,
                  "step": 1
                },
                {
                  "key": "p2",
                  "label": "MA2",
                  "type": "int",
                  "default": 10,
                  "min": 1,
                  "max": 200,
                  "step": 1
                },
                {
                  "key": "p3",
                  "label": "MA3",
                  "type": "int",
                  "default": 20,
                  "min": 1,
                  "max": 200,
                  "step": 1
                }
              ]
            }
          ]
        }
      ]
    }
  }
};
    var calc = {
    "cmo": (function () {
/* ---- crypto/cmo/cmo.calc.mjs ---- */
/**
 * CMO —— 钱德动量振荡器（口径见同目录 README.md）
 * bars: KLineChart dataList（timestamp 为毫秒 UTC）
 * params: { n, m }
 * 返回 { cmo: (number|null)[] }，与 bars 等长。
 */
function calc(bars, params) {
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

        return calc;
      })(),
    "price_corr": (function () {
/* ---- crypto/corr/price_corr.calc.mjs ---- */
/**
 * 价格相关系数（CTI / Correlation Trend Indicator）
 * r = Pearson(close_{i−N+1..i}, x = 0..N−1)
 *   = Σ(x−x̄)(y−ȳ) / sqrt(Σ(x−x̄)² · Σ(y−ȳ)²)
 *
 * 窗口含当前根，前 N−1 根为 null。
 * 每个窗口以最老一根收盘价为基准做中心化（d = y − ref），
 * 避免价格绝对值大时 N·Σy² 与 (Σy)² 相减的灾难性抵消。
 */
function calc(bars, params) {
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

        return calc;
      })(),
    "er": (function () {
/* ---- crypto/er/er.calc.mjs ---- */
/**
 * ER —— Kaufman 效率比（无向）
 * ER = |c[i] − c[i−N]| / Σ_{k=i−N+1..i} |c[k] − c[k−1]|
 */
function calc(bars, params) {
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

        return calc;
      })(),
    "er_signed": (function () {
/* ---- crypto/er/er_signed.calc.mjs ---- */
/**
 * ER —— Kaufman 效率比（有向变体）
 * ER = (c[i] − c[i−N]) / Σ|c[k] − c[k−1]|，取值 −1..+1
 */
function calc(bars, params) {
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
    out[i] = dv > 0 ? (c[i] - c[i - N]) / dv : 0
  }
  return { er: out }
}

        return calc;
      })(),
    "new2": (function () {
/* ---- crypto/new2/new2.calc.mjs ---- */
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

function calc(bars, params) {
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

        return calc;
      })(),
    "vhf": (function () {
/* ---- crypto/vhf/vhf.calc.mjs ---- */
/**
 * VHF —— 垂直水平过滤（口径见同目录 README.md）
 * bars: KLineChart dataList；params: { n, a, p }
 * 返回 { vhf: (number|null)[] }
 */
function calc(bars, params) {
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

        return calc;
      })(),
    };
    return { meta: meta, calc: calc };
  },
});
