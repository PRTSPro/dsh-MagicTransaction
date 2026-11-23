# 数据说明：加密永续 · 日频横截面面板

> 这个文件会被 RD-Agent 的 `get_file_desc()` 原样读进 prompt，**模型据此写因子**。
> 改这里的措辞 = 改模型的先验，改完要跑 `selftest.py` 并重跑一轮看假设质量。

## 1 是什么

- 市场：Binance USDT 永续合约（perpetual），**日频**（UTC 日界），不是 A 股、不是股票。
- universe：每个交易日只保留 `daily_universe.is_tradable = TRUE` 的标的，再按**当日 qv_20d**
  （过去 20 日成交额均值，滚动口径，不含未来）取前 60。**每日成分会变**，所以横截面比较必须每天独立做。
- 表结构：`MultiIndex(instrument, datetime)`，`instrument` = 形如 `BTCUSDT` 的字符串，
  `datetime` = 日频时间戳（收盘时刻）。每个 `(instrument, datetime)` 一行。

## 2 列（列名带 `$` 前缀，是 qlib 的字段命名习惯，不是表达式）

| 列 | 含义 | 单位/量级 |
|:--|:--|:--|
| `$open` `$high` `$low` `$close` | 当日 OHLC | USDT |
| `$volume` | 成交量 | 标的数量（币） |
| `$amount` | 成交额 = `quote_volume` | USDT |
| `$factor` | 复权因子，这里恒为 **1.0**（加密没有除权除息） | — |
| `$trades` | 成交笔数 | 次 |
| `$taker_buy_ratio` | 主动买占比 = `taker_buy_volume / volume`，∈[0,1] | 无量纲 |
| `$funding_sum` | 当日 3 次资金费（8h 一次）之和 | 小数，如 0.0003 = 3bp |
| `$funding_n` | 当日资金费结算次数（正常 3） | 次 |

## 3 成本（决定因子能不能活）

- **taker 5bp/边**（`0.0005`）：一次完整多空往返 ≈ 10bp × 换手。
- 日频每天全换 ⇒ 年化成本 ≈ **18%**；5 天换一次 ⇒ ≈ **3.6%**。
- ⇒ **任何期望收益 < 20bp/次 的因子，在日频上基本被成本吃掉**。写因子时优先想"换手低、能拿几天"的构造，
  或者明确写清"这是短线信号，需要更低的成本结构"。

## 4 防前视（硬规则，违反即作废）

- 只能使用 **t 日收盘及之前**已知的量。t+1 及以后的价格、成交量、资金费**都不许用**。
- 面板是"按 instrument 分组的时序"，用 `df.groupby(level='instrument')` 之后再做 `shift` / `rolling` / `pct_change`；
  **不要**先 `unstack` 再随手 `shift` 后 `stack` 回去（会跨标的错位）。
- 不要用 `rank` 之外的"全样本统计量"（如全期均值、全期波动）做标准化 —— 那是未来信息。
- 缺日不要填补成 0：`dropna()` 或原样保留。

## 5 输出契约

因子实现必须写 `result.h5`（`key="data"`），是**与输入面板同索引**的 Series/DataFrame：
每个 `(instrument, datetime)` 一个因子值；值越大表示越看多。**不要**在这里算收益、不要输出持仓。

## 6 评价口径（模型看不到我们的分数，写在这里是为了让它的想法可落地）

- IC = 每日横截面 Spearman(因子, 未来 h 日收益)，h=1 与 h=5 都算。
- 组合 = 每日因子值分 5 档等权，多 Q5 / 空 Q1，总敞口 1.0。
- 门槛（供参考）：|IC| ≥ 0.02 且 IC_t ≥ 3 才是"有方向"的起点；dev 与 OOS 必须同号。
