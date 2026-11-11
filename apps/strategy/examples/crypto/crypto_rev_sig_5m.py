# -*- coding: utf-8 -*-
r"""加密 5m 反转 **纯信号驱动版**（无 manage，2026-10-03）。

**为什么有这一版**：`crypto_rev_dual_5m.py`（带 manage）在 5m 上跑不出研究预期的收益，
追因发现**两遍管线的参考态机制在高换手策略上失效**：

| 口径 | 幻想态（首轮试跑：只喂买入） | 真实态 |
|:--|:--|:--|
| 持仓时长（实测 BTC/ETH） | **28 天 / 3 天** | **~1 小时** |
| manage 决策 | 27,266 条（**27,063 条被剪枝**） | — |

⇒ manage 基于"长持仓"判断出场 ⇒ 退化成"接手即平掉"（改止损阈值 0.45%→2% 后决策**逐位相同**）。
⇒ 本版**去掉 `manage`**，让 pipeline 走**单遍路径**：出场完全由信号边沿驱动
（**保持窗长度 = 持有期**，与研究的 96 根 = 8 小时对齐）。

**代价（必须明说）**：没有逐 bar 风控 —— 没有止损、没有组合回撤清仓。
本版是**为了验证 edge 能否在组合层面兑现**的诊断版本，不是可上线的成品；
若它证明 edge 能兑现，再谈"在单遍路径上补风控"；若不能兑现，说明 5m 组合层面不可行。
"""

CONFIG = {
    "name": "crypto_rev_sig_5m",
    "freq": "5min",
    "bars": "crypto:5m",
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,ZECUSDT,XRPUSDT,DOGEUSDT"],
    "period": ["20240901", "20261003"],
    "funding_rate": 0.0001,
    "params": {
        "trade_start": "2024-10-03",
        # 做多（研究最优区：门槛 2%、持有 96 根）
        "long_win": 12,
        "long_thr": 0.020,
        "long_close_pos": 0.50,
        "vol_win": 60,
        "vol_hi": 0.0040,
        # 做空（研究全档为负 ⇒ 保留开关做证伪）
        "enable_short": True,
        "short_win": 12,
        "short_thr": 0.020,
        "short_close_pos": 0.50,
        # 🔴 保持窗 = **持有期**（无 manage ⇒ 这是唯一的出场机制）
        "hold_bars": 96,              # 8 小时，与研究的持有期对齐
        # 仓位与杠杆
        "max_positions": 3,
        "size_fraction": 0.30,
        "leverage": 1.0,
    },
}

REQUIRES = {"fields": ["high", "low", "close"], "warmup_bars": 0}


def signals(ctx):
    """目标方向 `{-1,0,1}`：均值回复 + **保持窗即持有期**（无 manage 版）。

    信号触发后目标方向保持 `hold_bars` 根，窗满回落 0 ⇒ 框架按边沿发出
    `sig:close`（带 `reduce_only`）平仓。因此**持有期 = hold_bars**，与研究口径一致。
    """
    p = CONFIG["params"]
    vw = int(p["vol_win"])
    lw, sw = int(p["long_win"]), int(p["short_win"])
    hold = max(1, int(p["hold_bars"]))
    lcp, scp = float(p["long_close_pos"]), float(p["short_close_pos"])
    short_on = "TRUE" if p.get("enable_short", True) else "FALSE"
    q = f"""
    WITH r AS (
      SELECT ts_code, time, open, high, low, close,
             ln(close / lag(close) OVER (PARTITION BY ts_code ORDER BY time)) AS lr
      FROM bars
    ), w AS (
      SELECT ts_code, time, open, high, low, close, lr,
             count(lr) OVER wv AS n_lr,
             stddev_samp(lr) OVER wv AS vol60,
             lag(close, {lw}) OVER wo AS px_long,
             lag(close, {sw}) OVER wo AS px_short,
             count(*) OVER wo AS n_all
      FROM r
      WINDOW wv AS (PARTITION BY ts_code ORDER BY time
                    ROWS BETWEEN {vw - 1} PRECEDING AND CURRENT ROW),
             wo AS (PARTITION BY ts_code ORDER BY time)
    ), s AS (
      SELECT *,
        (n_lr >= {vw} AND vol60 IS NOT NULL AND vol60 <= {float(p['vol_hi'])}) AS ok_vol,
        (n_all > {lw} AND px_long IS NOT NULL) AS ok_long,
        (n_all > {sw} AND px_short IS NOT NULL) AS ok_short,
        (close > open) AS c_yang,
        (close < open) AS c_yin,
        ((high - close) <= {lcp} * nullif(high - low, 0)) AS c_top,
        ((close - low) <= {scp} * nullif(high - low, 0)) AS c_bot,
        (time >= TIMESTAMP '{p['trade_start']}') AS c_win
      FROM w
    ), raw AS (
      SELECT *,
        CASE WHEN ok_long AND ok_vol AND c_win AND c_yang AND c_top
                  AND (px_long / close - 1) >= {float(p['long_thr'])} THEN 1
             WHEN {short_on} AND ok_short AND ok_vol AND c_win AND c_yin AND c_bot
                  AND (close / px_short - 1) >= {float(p['short_thr'])} THEN -1
             ELSE 0 END AS raw_sig
      FROM s
    ), st AS (
      SELECT *,
        coalesce(last_value(nullif(raw_sig, 0) IGNORE NULLS) OVER (
          PARTITION BY ts_code ORDER BY time
          ROWS BETWEEN {hold - 1} PRECEDING AND CURRENT ROW), 0) AS signal
      FROM raw
    )
    SELECT ts_code, time, signal::INT AS signal FROM st ORDER BY ts_code, time
    """
    return ctx.sql_signal(q)
