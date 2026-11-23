# 加密指标库（crypto）

时间轴 = **UTC naive**，与 `ducklake_crypto_v2.kline` 一致；所有指标只吃 K 线（close 为主；VWAP 另吃 volume/turnover）。

| 族 | 变体 | 类型 | 一句话 |
|:--|:--|:--|:--|
| `cmo` | `cmo` | 副图 | 钱德动量振荡器（按 M 根重采样） |
| `vhf` | `vhf` | 副图 | 垂直水平过滤：趋势强度 / 噪音 |
| `er` | `er`、`er_signed` | 副图 | Kaufman 效率比；有向版取值 −1..+1 |
| `corr` | `price_corr` | 副图 | N 根收盘价与时间序号的 Pearson 相关（CTI，−1..+1） |
| `new2` | `new2` | 副图 | 净涨跌 × 有向 ER42 × 波动压缩倍数（策略 `ts_new2` 的信号本体） |
| `vwap` | `vwap` | 主图叠加 | 成交量加权均价：三根不同周期滚动 VWAP（p1/p2/p3） |
| `ma` | `ma`、`ema` | 主图叠加 | 简单均线 / 指数均线 |
| `macd` | `macd` | 副图 | KLineChart 内置 MACD |
| `kdj` | `kdj` | 副图 | KLineChart 内置 KDJ |
| `rsi` | `rsi` | 副图 | KLineChart 内置 RSI |
| `boll` | `boll` | 主图叠加 | KLineChart 内置布林带 |
| `vol` | `vol` | 副图 | KLineChart 内置成交量 + 三条均量 |
| `brick` | `brick` | 副图 | 通达信短期砖型图：`max(S6(S6(pos))+S4(pos)−14, 0)`，pos 为 N 根 RSV |
| `regime` | `regime_px_pct`、`regime_trend`、`regime_dist200` | 副图 | 市场状态 B 层：价格滚动分位 / 滞回趋势状态（v6c 本体）/ 距长期均线 % |

新增族/变体时：本表加一行，族内 `README.md` 写清口径，再重建 chunk
（`node tools\build-indicator-chunk.mjs`）。构建脚本会校验本表是否覆盖所有 `*.json`。
