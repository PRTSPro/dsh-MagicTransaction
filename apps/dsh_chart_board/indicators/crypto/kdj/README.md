# KDJ —— 随机指标

KLineChart 内置（`engine=kc`），独立副图。

## 口径

- `RSV = (close − LLV(low, n)) / (HHV(high, n) − LLV(low, n)) × 100`（分母 0 时按 1 处理）
- `K = ((m1−1)×prevK + RSV) / m1`，`prevK` 初始 50
- `D = ((m2−1)×prevD + K) / m2`，`prevD` 初始 50
- `J = 3K − 2D`

## 参数

| key | 默认 | 说明 |
|:--|:--|:--|
| `n` | 9 | RSV 窗口 |
| `m1` | 3 | K 平滑 |
| `m2` | 3 | D 平滑 |

## 坑

- KDJ 用 high/low，不是只用 close；与 `cmo_vhf` 族的纯 close 指标不同源。
- J 可以超出 0~100（3K−2D），副图不要固定 0~100。
