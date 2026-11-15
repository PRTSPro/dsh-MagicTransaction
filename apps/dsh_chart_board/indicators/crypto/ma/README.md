# MA / EMA —— 均线族

两个变体都是 **KLineChart 内置指标**（`engine=kc`），读 `close`，叠加在主图。

## 变体

| id | KLineChart 名 | 默认参数 | 说明 |
|:--|:--|:--|:--|
| `ma` | `MA` | 5 / 10 / 20 | 简单移动平均（SMA） |
| `ema` | `EMA` | 6 / 12 / 20 | 指数移动平均（首值 = 首根 close，α=2/(n+1)） |

KLineChart 的 MA/EMA 内置支持 1~N 条线，`regenerateFigures` 会按参数个数重建图例
（传 3 个参数 = 3 条线）。看板默认给 3 个参数；要 1 条就把 p2/p3 调成与 p1 相同（或后续给变体加单线版）。

## 参数

`p1` / `p2` / `p3`：三条线的窗口。**顺序 = 图例顺序**。

## 坑

- 内置 MA 的默认 `calcParams` 是 `[5,10,30,60]`；我们显式传 3 个，避免出现第 4 条线。
- 均线在 `series:'price'` 上，`createIndicator` 必须带 `paneId:'candle_pane'` + `isStack=true`，
  否则会把主图其它叠加指标顶掉。
