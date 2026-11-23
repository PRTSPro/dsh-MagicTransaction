/**
 * client.indicators.js —— 加密指标库（**生成文件，请勿手改**）
 *
 * 由 `tools/build-indicator-chunk.mjs` 从 `indicators/` 编译生成。
 *   sourceHash = c2d7ad30246062597c893fe8bf5df9366eec87d39e720a548b975a24b564b82c
 *   files      = 45
 *   variants   = 18
 *   生成时间   = 2026-11-19T07:02:46.839Z
 *
 * 改指标：改 indicators/<market>/<family>/ 下的 json/calc/README，然后重跑构建脚本。
 * Host 端 /chart-board/api/indicators 会返回实时 sourceHash；与这里不一致 ⇒ 页面提示需重建。
 */
window.__ModuleLoader__.load({
  id: '@local/dsh-chart-board-ui',
  chunk: 'client.indicators.js',
  factory: (require) => {
    var meta = {
  "sourceHash": "c2d7ad30246062597c893fe8bf5df9366eec87d39e720a548b975a24b564b82c",
  "builtAt": "2026-11-19T07:02:46.840Z",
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
          "id": "vwap",
          "label": "VWAP 成交量加权均价",
          "variants": [
            {
              "id": "vwap",
              "family": "vwap",
              "familyLabel": "VWAP 成交量加权均价",
              "label": "VWAP 20/60/120",
              "market": "crypto",
              "kind": "overlay",
              "engine": "cb",
              "order": 40,
              "precision": 4,
              "description": "三根不同周期的滚动成交量加权均价：窗口内 Σ成交额 / Σ成交量（p1/p2/p3 根，含当前根），叠加主图；常作机构持仓成本与趋势强弱基准。",
              "params": [
                {
                  "key": "p1",
                  "label": "VWAP1",
                  "type": "int",
                  "default": 20,
                  "min": 2,
                  "max": 5000,
                  "step": 1
                },
                {
                  "key": "p2",
                  "label": "VWAP2",
                  "type": "int",
                  "default": 60,
                  "min": 2,
                  "max": 5000,
                  "step": 1
                },
                {
                  "key": "p3",
                  "label": "VWAP3",
                  "type": "int",
                  "default": 120,
                  "min": 2,
                  "max": 5000,
                  "step": 1
                }
              ],
              "figures": [
                {
                  "key": "vwap1",
                  "title": "VWAP1: ",
                  "type": "line",
                  "color": "#f6c85f"
                },
                {
                  "key": "vwap2",
                  "title": "VWAP2: ",
                  "type": "line",
                  "color": "#4fc3f7"
                },
                {
                  "key": "vwap3",
                  "title": "VWAP3: ",
                  "type": "line",
                  "color": "#ff8a65"
                }
              ],
              "calc": "vwap.calc.mjs"
            }
          ]
        },
        {
          "id": "brick",
          "label": "砖型图",
          "variants": [
            {
              "id": "brick",
              "family": "brick",
              "familyLabel": "砖型图",
              "label": "砖型图（A股原版）",
              "market": "crypto",
              "kind": "pane",
              "engine": "cb",
              "order": 50,
              "precision": 2,
              "description": "通达信短期砖型图：max(S6(S6(pos)) + S4(pos) − 14, 0)，pos 为 4 根 RSV；≡ 价格在过去 4 根区间的相对位置再双 EMA 平滑。灰色 = 逆着 VWAP 与布林中轨的关系那一边（VWAP 在上方时绿砖变灰、下方时红砖变灰）。",
              "params": [
                {
                  "key": "n",
                  "label": "RSV 窗口 N",
                  "type": "int",
                  "default": 4,
                  "min": 2,
                  "max": 200,
                  "step": 1
                },
                {
                  "key": "n1",
                  "label": "第一层平滑 n1",
                  "type": "int",
                  "default": 4,
                  "min": 2,
                  "max": 200,
                  "step": 1
                },
                {
                  "key": "n2",
                  "label": "第二层平滑 n2",
                  "type": "int",
                  "default": 6,
                  "min": 2,
                  "max": 200,
                  "step": 1
                },
                {
                  "key": "dedband",
                  "label": "死区扣减",
                  "type": "float",
                  "default": 4,
                  "min": 0,
                  "max": 100,
                  "step": 0.5
                },
                {
                  "key": "bb_n",
                  "label": "布林中轨窗口",
                  "type": "int",
                  "default": 20,
                  "min": 2,
                  "max": 500,
                  "step": 1
                },
                {
                  "key": "vwap_n",
                  "label": "VWAP 窗口",
                  "type": "int",
                  "default": 6,
                  "min": 2,
                  "max": 5000,
                  "step": 1
                },
                {
                  "key": "dim_on",
                  "label": "灰化(1开/0关)",
                  "type": "int",
                  "default": 1,
                  "min": 0,
                  "max": 1,
                  "step": 1
                }
              ],
              "figures": [
                {
                  "key": "brick",
                  "title": "砖型图: ",
                  "type": "bar",
                  "stick": "prev",
                  "colorBy": "prev",
                  "color": "#2e9e5b",
                  "colorUp": "#e5484d",
                  "colorDown": "#2e9e5b",
                  "dimKey": "vwap_side",
                  "colorUpAlt": "#8a5cf6",
                  "colorDownAlt": "#2f7ff0"
                }
              ],
              "aux": [
                "vwap_side"
              ],
              "lines": [],
              "calc": "brick.calc.mjs"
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
          "id": "regime",
          "label": "市场状态",
          "variants": [
            {
              "id": "regime_px_pct",
              "family": "regime",
              "familyLabel": "市场状态",
              "label": "价格滚动分位",
              "market": "crypto",
              "kind": "pane",
              "engine": "cb",
              "order": 53,
              "precision": 3,
              "description": "收盘价在过去 N 根中的百分位（0~1，因果滚动）；惯性/趋势状态机的原始输入。",
              "params": [
                {
                  "key": "window",
                  "label": "回看根数",
                  "type": "int",
                  "default": 540,
                  "min": 20,
                  "max": 1500,
                  "step": 10
                }
              ],
              "figures": [
                {
                  "key": "pct",
                  "title": "分位: ",
                  "type": "line",
                  "color": "#5b8ff9"
                }
              ],
              "lines": [
                {
                  "value": 0.55,
                  "color": "#e0713c",
                  "dashed": true
                },
                {
                  "value": 0.45,
                  "color": "#2e9e5b",
                  "dashed": true
                }
              ],
              "calc": "regime_px_pct.calc.mjs"
            },
            {
              "id": "regime_trend",
              "family": "regime",
              "familyLabel": "市场状态",
              "label": "趋势状态（滞回）",
              "market": "crypto",
              "kind": "pane",
              "engine": "cb",
              "order": 54,
              "precision": 2,
              "description": "价格滚动分位 + 双阈值滞回：>55% 进多头区、<45% 离场、中间维持；输出 1/0 与原始分位。",
              "params": [
                {
                  "key": "window",
                  "label": "回看根数",
                  "type": "int",
                  "default": 540,
                  "min": 20,
                  "max": 1500,
                  "step": 10
                },
                {
                  "key": "hi",
                  "label": "进场阈值",
                  "type": "float",
                  "default": 0.55,
                  "min": 0.51,
                  "max": 0.99,
                  "step": 0.01
                },
                {
                  "key": "lo",
                  "label": "离场阈值",
                  "type": "float",
                  "default": 0.45,
                  "min": 0.01,
                  "max": 0.49,
                  "step": 0.01
                }
              ],
              "figures": [
                {
                  "key": "state",
                  "title": "状态: ",
                  "type": "line",
                  "color": "#e0713c"
                },
                {
                  "key": "pct",
                  "title": "分位: ",
                  "type": "line",
                  "color": "#5b8ff9",
                  "dashed": true
                }
              ],
              "lines": [
                {
                  "value": 0.55,
                  "label": "进场 0.55",
                  "color": "#e0713c",
                  "dashed": true
                },
                {
                  "value": 0.45,
                  "label": "离场 0.45",
                  "color": "#2e9e5b",
                  "dashed": true
                }
              ],
              "calc": "regime_trend.calc.mjs"
            },
            {
              "id": "regime_dist200",
              "family": "regime",
              "familyLabel": "市场状态",
              "label": "距长期均线 %",
              "market": "crypto",
              "kind": "pane",
              "engine": "cb",
              "order": 55,
              "precision": 2,
              "description": "收盘价相对 N 根简单均线的偏离百分比（绝对刻度）；用于看「离均线有多远」而不是「相对自己多高」。",
              "params": [
                {
                  "key": "window",
                  "label": "均线窗口",
                  "type": "int",
                  "default": 200,
                  "min": 5,
                  "max": 1000,
                  "step": 5
                }
              ],
              "figures": [
                {
                  "key": "dist",
                  "title": "偏离: ",
                  "type": "line",
                  "color": "#a45bd8"
                }
              ],
              "lines": [
                {
                  "value": 0,
                  "label": "均线",
                  "color": "#888888",
                  "dashed": false
                }
              ],
              "calc": "regime_dist200.calc.mjs"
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
    "brick": (function () {
/* ---- crypto/brick/brick.calc.mjs ---- */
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

function calc(bars, params) {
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

        return calc;
      })(),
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
    "regime_dist200": (function () {
/* ---- crypto/regime/regime_dist200.calc.mjs ---- */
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

function calc(bars, params) {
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

        return calc;
      })(),
    "regime_px_pct": (function () {
/* ---- crypto/regime/regime_px_pct.calc.mjs ---- */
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

function calc(bars, params) {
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

        return calc;
      })(),
    "regime_trend": (function () {
/* ---- crypto/regime/regime_trend.calc.mjs ---- */
/**
 * 趋势状态（金融状态指标 v6c 的 B 层）
 *
 * 输入 = 价格滚动分位 pct（见 regime_px_pct.calc.mjs，同一口径）
 * 规则 = 双阈值滞回：
 *   pct > hi        → 1（多头区）
 *   pct < lo        → 0（空仓/离场区）
 *   lo ≤ pct ≤ hi   → 维持上一状态（前 window 根内首次有效值之前为 0）
 *
 * 为什么用滞回而不是单阈值：单阈值在阈值附近会来回抖动，每次翻面都付一次交易成本。
 * 实测（报告\策略研发\加密市场状态指标_20261118.md §5 v2 归因）：
 *   B2 单阈值价格分位 52.5% / MDD −31.5% / 夏普 1.41
 *   B4 滞回 0.55/0.45 55.0% / MDD −27.6% / 夏普 1.46   ← v6c 采用
 *   B3 只用 ΔLSR      29.0% / MDD −53.5% / 夏普 0.91   ← 更差，未采用
 *
 * 输出 state（0/1）与 pct（原始分位，便于看阈值卡在哪）。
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

function calc(bars, params) {
  const n = bars.length
  const pct = new Array(n).fill(null)
  const state = new Array(n).fill(null)
  if (n === 0) return { state, pct }

  const W = intParam(params.window, 540, 20, 1500)
  const HI = numParam(params.hi, 0.55, 0.51, 0.99)
  const LO = numParam(params.lo, 0.45, 0.01, 0.49)
  const hi = Math.max(HI, LO + 0.01)
  const lo = LO

  const close = bars.map((b) => Number(b.close))

  let held = 0
  let started = false

  for (let i = 0; i < n; i += 1) {
    let p = null
    if (i >= W - 1) {
      const c = close[i]
      if (Number.isFinite(c)) {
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
        if (valid > 0) p = (less + (equal + 1) / 2) / valid
      }
    }
    pct[i] = p
    if (p === null) continue

    if (p > hi) held = 1
    else if (p < lo) held = 0
    else if (!started) held = p >= 0.5 ? 1 : 0
    started = true
    state[i] = held
  }

  return { state, pct }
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
    "vwap": (function () {
/* ---- crypto/vwap/vwap.calc.mjs ---- */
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

function calc(bars, params) {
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

        return calc;
      })(),
    };
    return { meta: meta, calc: calc };
  },
});
