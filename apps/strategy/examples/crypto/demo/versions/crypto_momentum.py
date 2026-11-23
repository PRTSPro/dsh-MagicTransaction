# -*- coding: utf-8 -*-
r"""加密趋势翻转（crypto momentum flip）—— 加密域**示例策略**。

这是 `bars="crypto:1h"` 的最小可用样板，同时是**两域语义差异的活文档**：

## 与 A 股策略的三处根本不同

| 维度 | A 股策略 | 本策略（加密） |
|:--|:--|:--|
| 时间 | `Asia/Shanghai` 交易日，有开收盘 | **UTC naive，7×24 连续** |
| 复权 | 后复权做信号 / 原始价撮合（双视图） | **无复权概念** → 恒等双视图（`adj_factor=1`） |
| 决策语义 | `buy`=建多、`sell`=**减多头** | `buy`=目标持多、`sell`=**目标持空**（可做空） |

## 信号 → 决策的映射（**这是加密策略最容易搞错的地方**）

框架把信号边沿转成决策：`0→1` 出 `buy`，`1→0` 出 `sell`（见 `runner.run_to_parquet`）。
引擎的协议是**每条决策朝目标走一步**（不是"一步到位"）：

| 决策 | 无仓 | 持多 | 持空 |
|:--|:--|:--|:--|
| `buy` | 开多 | 加多 | **平空**（全部） |
| `sell` | 开空 | **平多**（全部） | 加空 |

### 🔴 关键推论：**0/1 翻转信号做不了空**

交替边沿（buy, sell, buy, sell…）在**各自独立 bar** 上的实际序列是：

```text
open buy（开多）→ close sell（平多）→ open buy（开多）→ close sell（平多）…
```

即**只在「多 / 空仓」两态之间切换**，**永远不会持空**。
（实测：本策略 1h × 2 年跑出 2095 笔成交，`positions.direction` **全部是 long**。）

要做空必须**连发两条 `sell`**（第一条平多 → 第二条开空），或**从空仓起步直接 sell**。
三条场景的实测见 `工作区\加密支持_20261002\_probe_short.py`：

| 决策序列 | 实际成交 |
|:--|:--|
| `buy, sell, buy, sell`（各落不同 bar） | open buy / close sell / open buy / close sell —— **无空单** |
| `buy, sell, sell` | open buy / close sell / **open sell（开空）** |
| `sell`（空仓起步） | **open sell（开空）** |

⚠️ 另有一条**同刻重排**规则会让人误判：落在**同一根 bar** 的决策按「**卖先于买**」处理
（见 `state.rs` 的同名注释）。若把 `buy`/`sell` 排在同一根 bar 上，看到的序列会与直觉不符
—— 排查时先确认两条决策是否落在不同 bar。

## 已知取舍（如实声明）

- 趋势判据只看 `close` vs 均线，**不追止损**：加密 7×24 无涨跌停，单边行情下回撤可以很大；
  真实使用应加 ATR 止损（见 A 股 `b2_lowvol.py` 的写法，但**止损语义在加密是"平到空仓"**）。
- **本策略实际上是个「多/空仓」择时策略**，不是多空对冲 —— 想真做空请参考上面的"连发两条 sell"。
- 资金费：**本策略显式声明 `funding_rate = 0.0001`**（B4a，2026-11-10）—— 这正是此前**隐含**的
  引擎缺省（≈10.95%/年），现在摆到明面上，**读数与旧 run 逐位可比**。
  ⇒ 现在**不声明就不许跑**（`BadArgs`，三条路任选其一）。想要**真实费率表**（库内 4h 周期占
  62.3%，比 8h 假设准）就显式给 `--funding`（`pl` 优先于 CONFIG）或把这里改成 `"funding": "live"`。
"""

CONFIG = {
    "name": "crypto_momentum",
    # 数据源声明（2026-10-16，P1-3 同族）：CLI 现在会读它 ⇒ **不带 --bars 也能跑**
    "bars": "crypto:1h",
    "freq": "60min",                              # 与 bars="crypto:1h" 必须一致（pipeline 会校验）
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT"],   # 加密标的声明（与 A 股池语法不混用）
    "period": ["20241002", "20261002"],
    # 资金费口径（B4a，2026-11-10）：**必须显式声明**，否则 pipeline 直接 BadArgs。
    # 显式写 `0.0001` = 把此前隐含的引擎缺省摆到明面上（读数与旧 run 逐位可比）；
    # 要真实费率表请给 `--funding`（pl 优先）或把本键换成 `"funding": "live"`。
    "funding_rate": 0.0001,
    "params": {
        "lookback": 168,          # 均线窗口（小时）—— 168h = 7 天
        "max_positions": 3,
        "size_fraction": 0.30,    # 单标的名义仓位占比（加密支持小数仓位）
        "leverage": 1.0,          # 杠杆（1.0 = 无杠杆；引擎侧 --leverage）
    },
}

REQUIRES = {
    "fields": [],                 # 只用价量列，不需要 A 股指标库
    "warmup_bars": 0,
}


def signals(ctx):
    """趋势状态机（全量化 SQL，零 pandas 中转）。

    防前视：只用 `lag()` 与窗口函数向后看；成交错位由引擎承担
    （`fill_mode=next_open` = 决策 T → **严格晚于决策时刻**的下一根 bar）。
    """
    p = CONFIG["params"]
    lb = int(p["lookback"])
    q = f"""
    WITH j AS (
      SELECT b.ts_code, b.time, b.close,
             avg(b.close) OVER (PARTITION BY b.ts_code
                                ORDER BY b.time
                                ROWS BETWEEN {lb - 1} PRECEDING AND CURRENT ROW) AS ma,
             row_number() OVER (PARTITION BY b.ts_code ORDER BY b.time) AS rn
      FROM bars b
    )
    SELECT ts_code, time,
           -- 状态：1 = 收盘在均线上（目标持多）；0 = 均线下（目标持空）
           -- 预热期内强制 0，避免用不足 lb 根的均线出信号
           CASE WHEN rn >= {lb} AND close > ma THEN 1 ELSE 0 END AS signal
    FROM j
    """
    return ctx.sql_signal(q)
