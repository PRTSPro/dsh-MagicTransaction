# MACD —— 指数平滑异同移动平均

KLineChart 内置（`engine=kc`），独立副图。

## 口径（KLineChart 实现）

- `DIF = EMA(close, fast) − EMA(close, slow)`
- `DEA = EMA(DIF, signal)`
- `MACD = DIF − DEA`（柱，正绿负红；KLineChart 内置按 `bars[0].upColor/downColor` 着色）

EMA 的首值 = 前 `n` 根 close 的算术均值（从第 n 根开始），与"首值 = 第一根 close"的变体不同；
跨系统对比 MACD 前几十根会有差异，之后收敛。

## 参数

| key | 默认 | 说明 |
|:--|:--|:--|
| `fast` | 12 | 快线 EMA |
| `slow` | 26 | 慢线 EMA |
| `signal` | 9 | DEA 平滑 |

## 坑

- 参数顺序必须按 `kcParams: ["fast","slow","signal"]` 映射到 `[12,26,9]`。
- 内置 MACD 的柱用的是 `series:'normal'`（副图），不要当价格叠加。
