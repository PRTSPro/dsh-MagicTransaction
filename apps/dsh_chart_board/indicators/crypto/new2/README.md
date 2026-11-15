# NEW2 —— 净涨跌 × 有向效率 × 波动压缩倍数

`ts_new2` 策略族的信号本体。口径正本 = `工作区\ts_new2_20261113\ts_new2_4h.py`，
`工作区\new2_episode_20261113\_20_复算NEW2.py` 已与策略 SQL 对拍过。

## 口径

```
r1        = close/close[t−1] − 1
σ_short   = stddev_samp(r1, 4)          # 4 个收益，ddof=1
σ_long    = stddev_samp(r1, 16)         # 16 个收益，ddof=1
mult      = 2^((σ_short − σ_long) × 100)
net21     = (close/close[t−21] − 1) × 100
er42±     = (close − close[t−42]) / Σ_{42}|Δclose|
NEW2      = |net21| × er42± × mult
```

- `|net21|` 取绝对值 ⇒ NEW2 的**方向完全由 er42± 决定**；`mult>1` 表示短期波动压过长期（收缩后释放）。
- 前导窗口：`σ_long` 要 16 个收益、`net21` 要 21 根、`er42` 要 42 根 ⇒ 前 42 根为 `null`。

## 参数

| key | 含义 | 默认 |
|:--|:--|:--|
| `short` | 短波动窗口 | 4 |
| `long` | 长波动窗口 | 16 |
| `net` | 净涨跌回看根数 | 21 |
| `er` | 有向 ER 窗口 | 42 |
| `scale` | 波动倍数指数缩放（100 = 原口径） | 100 |

## 坑

- `stddev_samp` 是**样本标准差（ddof=1）**，不是 pandas 默认的 `std()` 也无所谓 —— pandas `std()` 默认 ddof=1，二者一致；但 numpy `std()` 默认 ddof=0，别用错。
- `mult` 用 `2^(Δσ×100)`：Δσ 为负时 mult<1（长波动更大 ⇒ 压缩），不是倒数。
- 该指标**不是**归一化振荡器，量纲随波动放大；副图 y 轴用自适应，别固定上下界。
