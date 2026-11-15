# RSI —— 相对强弱指标

KLineChart 内置（`engine=kc`），独立副图，三条线。

## 口径

- `U = max(Δclose, 0)`，`D = max(−Δclose, 0)`
- 第 n 根之后：`avgU = (avgU×(n−1) + U) / n`，`avgD` 同
- `RSI = avgD==0 ? 100 : (avgU==0 ? 0 : 100 − 100/(1+avgU/avgD))`
- 首根 Δ 按 0 计。

## 参数

`p1` / `p2` / `p3`：三条 RSI 的窗口，默认 6 / 12 / 24。

## 坑

- 参数个数决定线条数（`regenerateFigures`）；传 3 个就是 3 条线。
- 0 分母的边界（全涨 = 100，全跌 = 0）要保留，别改成 null。
