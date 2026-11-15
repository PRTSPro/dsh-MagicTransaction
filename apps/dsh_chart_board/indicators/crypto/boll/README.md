# BOLL —— 布林带

KLineChart 内置（`engine=kc`），叠加主图（`series:'price'`）。

## 口径

- `MID = MA(close, n)`
- `SD = 总体标准差（除以 n，不是 n−1）`，窗口同上
- `UP = MID + k×SD`，`DN = MID − k×SD`

## 参数

| key | 默认 | 说明 |
|:--|:--|:--|
| `n` | 20 | 中轨窗口 |
| `k` | 2 | 标准差倍数 |

## 坑

- KLineChart 这里用的是**总体标准差**（`sqrt(Σ(x−mean)²/n)`），与 pandas `std()`（ddof=1）差
  `sqrt(n/(n−1))`；与外部脚本对拍时先确认口径。
- 叠加主图必须 `paneId:'candle_pane'` + `isStack=true`。
