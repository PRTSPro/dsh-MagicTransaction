# -*- coding: utf-8 -*-
"""加密 manage(ctx) 示例：趋势入场 + **双向止损**（managed_crypto 的活文档）。

## 这份示例演示什么

加密的 `manage(ctx)` 与 A 股**不是同一套语义**，逐条差异见 `managed_crypto.py` 头部。
这里只演示最关键的三件事：

1. **止损必须带方向** —— 多头亏在价跌、空头亏在价涨。
   `mark_price vs entry_price` 的比值判定**不加方向就是错的**。
2. **`ctx.close()` 按当前方向自动选 action**（多→`sell` / 空→`buy`），
   且**空仓调用会报错** —— 因为空仓发 `sell` 是**开空**，不是平仓。
3. **`ctx.target()` 会自动展开反手所需的决策条数** —— 引擎协议是「每条决策朝目标走
   **一步**」（`sell` 持多时只平多），反手要两条。

## ⚠️ 与信号层的关系

`signals()` 出的 0/1 翻转边沿**做不了空**（框架每个边沿只发一条决策：
`buy` 无仓开多 / `sell` 持多平多 → 只在「多/空仓」间切换）。
本示例的 `manage()` 也不反手 —— 它只管**止损**。要真做空用 `ctx.target(sym, "short")`。
"""

CONFIG = {
    "name": "crypto_manage_demo",
    "freq": "60min",
    "bars": "crypto:1h",
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT"],
    "period": ["20251001", "20251231"],
    # 资金费口径（B4a，2026-11-10）：**必须显式声明**，否则 pipeline 直接 BadArgs。
    # 显式写 `0.0001` = 把此前隐含的引擎缺省摆到明面上（读数与旧 run 逐位可比）。
    "funding_rate": 0.0001,
    "params": {
        "lookback": 168,          # 均线窗口（小时）—— 168h = 7 天
        "max_positions": 3,
        "size_fraction": 0.30,
        "leverage": 1.0,
        "stop_pct": 0.08,         # 双向止损：多跌 8% / 空涨 8%
        "take_pct": 0.25,         # 双向止盈
    },
}

REQUIRES = {
    "fields": [],                 # manage 只用持仓字段（entry_price/mark_price/direction）
    "warmup_bars": 0,
}


def signals(ctx):
    """趋势状态机（与 crypto_momentum 同构）：收盘在均线上 = 目标持多。"""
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
           CASE WHEN rn >= {lb} AND close > ma THEN 1 ELSE 0 END AS signal
    FROM j
    """
    return ctx.sql_signal(q)


def manage(ctx):
    """逐事件调用（持仓时刻 ∪ 每个 UTC 日）。本示例只做**双向止损/止盈**。

    `ctx.held` 是 symbol 列表；`ctx.pos(sym)` 给出 `direction`/`entry_price`/`mark_price`/
    `unrealized`/`margin`/`leverage`（列契约见 `managed_crypto.REQUIRED_COLS`）。
    """
    p = CONFIG["params"]
    stop = float(p["stop_pct"])
    take = float(p["take_pct"])
    for sym in ctx.held:
        q = ctx.pos(sym)
        if q is None:
            continue
        entry, mark, d = q["entry_price"], q["mark_price"], q["direction"]
        if entry <= 0:
            continue
        # 🔴 方向分叉：多头看跌、空头看涨 —— 少一个分支就是"把空头当多头算"
        if d == "long":
            if mark <= entry * (1.0 - stop):
                ctx.close(sym, reason=f"多头止损 {mark / entry - 1:.1%}")
            elif mark >= entry * (1.0 + take):
                ctx.close(sym, reason=f"多头止盈 +{mark / entry - 1:.1%}")
        elif d == "short":
            if mark >= entry * (1.0 + stop):
                ctx.close(sym, reason=f"空头止损 {mark / entry - 1:+.1%}")
            elif mark <= entry * (1.0 - take):
                ctx.close(sym, reason=f"空头止盈 {mark / entry - 1:+.1%}")
