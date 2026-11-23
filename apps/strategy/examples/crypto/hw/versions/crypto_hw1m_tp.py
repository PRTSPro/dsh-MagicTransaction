# -*- coding: utf-8 -*-
"""crypto_hw1m_tp.py —— 1m 目标涨幅止盈 + 定长持有（生产模式 2026-11-03 研发）。

## 定位
老板 2026-11-02/03 口径：1 分钟频率、小仓位高杠杆、快进快出、**靠高胜率 + 多数交易覆盖成本**。
本文件 = 把"目标涨幅 X / 持有根数 N / 可选止损 S"做成可扫参数的**同一套逻辑**，
用来回答"胜率 70% + 盈亏比>1 + 期望>0 的最小持仓时长是多少"（见 工作区\加密1m高胜率策略_20261103\02）。

## 撮合口径（**不用理想触价**）
* 入场：第 t 根出 signal=1 → 引擎**次根开盘**成交（fill_mode=next_open）。
* 止盈：在 (t, t+N] 内**第一根** high >= 入场价x(1+X) 的 bar 出 signal=0 → **次根开盘**成交。
  => 真实成交价是"触及那根的下一根开盘"，**不等于** X（这是本报告与"理想触价地图"的分界）。
* 止损（sl_pct>0 时）：同窗口内第一根 low <= 入场价x(1-S) 的 bar；与止盈同根**取止损**（保守）。
* 定长出场：都没触发 => 第 t+N 根出 signal=0 → 次根开盘成交。

## 非重叠
`cycle_bars = hold_bars + 1`（缺省）：入场点间隔 = N+1 根 => 同标的不重叠，
且"出场 bar"与"下一次入场 bar"**不撞在同一根**（撞同一根会让 signal 0/1 同时出现）。

## 仓位
`weight = 1 / max_positions`（占权益的名义比例），`leverage` 只决定保证金占用：
* 1x 敞口口径：weight=1/3、leverage=3
* 20x / 2% 保证金 / 40% 敞口口径：weight=0.4/3、leverage=20
🔴 实盘杠杆上限属三类红线，本文件只做研究读数，不改任何实盘配置。
"""
CONFIG = {
    "name": "crypto_hw1m_tp",
    "desc": "1m 目标涨幅止盈 + 定长持有（可扫 X/N/S）；次根开盘成交，不重叠",
    "market": "crypto",
    "bars": "crypto:1m",
    "freq": "1min",
    "period": ["20200101", "20261101"],
    "funding": "live",
    "universe": ["crypto:BTCUSDT,ETHUSDT,BCHUSDT"],
    "params": {
        "tp_pct": 0.010,
        "sl_pct": 0.0,
        "hold_bars": 5,
        "cycle_bars": 0,
        "max_positions": 3,
        "leverage": 3.0,
        "weight": 0.0,
        "weight_rebalance": True,
        "rebalance_tol": 0.005,
        "prio": 0.0,
        "bars_warmup_bars": 50,
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    p = CONFIG["params"]
    tp = float(p["tp_pct"]); sl = float(p["sl_pct"]); hold = int(p["hold_bars"])
    cyc = int(p["cycle_bars"]) or (hold + 1)
    nmax = int(p["max_positions"]); lev = float(p["leverage"])
    wt = float(p["weight"]) or round(1.0 / max(nmax, 1), 6)
    prio = float(p["prio"])
    if not (0 < tp < 0.5):
        raise ValueError("tp_pct 须在 (0,0.5)，得到 %s" % tp)
    if not (0 <= sl < 0.5):
        raise ValueError("sl_pct 须在 [0,0.5)，得到 %s" % sl)
    if hold < 1:
        raise ValueError("hold_bars 须 >= 1，得到 %s" % hold)
    if cyc <= hold:
        raise ValueError("cycle_bars 必须 > hold_bars（否则出场与下次入场撞同一根），得到 %s/%s" % (cyc, hold))
    if nmax < 1:
        raise ValueError("max_positions 须 >= 1，得到 %s" % nmax)

    sl_on = "TRUE" if sl > 0 else "FALSE"
    sql = """
WITH b AS (
  SELECT ts_code, time, open, high, low, close,
         row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn
  FROM bars
), g AS (
  -- 把序列切成互不重叠的"持仓块"：块首(off=0) = 入场决策根；块内 off=1..hold = 可成交窗口
  SELECT ts_code, time, rn, open, high, low, close,
         CAST((rn - 1) / %d AS BIGINT) AS grp,
         CAST((rn - 1) %% %d AS BIGINT) AS off
  FROM b
), e AS (
  SELECT ts_code, time, rn, grp, off, high, low,
         -- 入场成交价 = 块内 off=1 那根的 open（整块常量）
         max(CASE WHEN off = 1 THEN open END) OVER (PARTITION BY ts_code, grp) AS entry_px,
         min(rn) OVER (PARTITION BY ts_code, grp) AS rn0
  FROM g
), h AS (
  SELECT ts_code, time, rn, grp, off, entry_px, rn0,
         min(CASE WHEN off >= 1 AND entry_px IS NOT NULL AND high >= entry_px * (1.0 + %r) THEN rn END)
             OVER (PARTITION BY ts_code, grp) AS rn_tp,
         min(CASE WHEN off >= 1 AND entry_px IS NOT NULL AND %s AND low <= entry_px * (1.0 - %r) THEN rn END)
             OVER (PARTITION BY ts_code, grp) AS rn_sl
  FROM e
), k AS (
  SELECT ts_code, grp, rn0, rn_tp, rn_sl,
         CASE WHEN rn_tp IS NULL AND rn_sl IS NULL THEN CAST(%d AS BIGINT)
              WHEN rn_sl IS NULL THEN rn_tp - rn0
              WHEN rn_tp IS NULL THEN rn_sl - rn0
              WHEN rn_sl <= rn_tp THEN rn_sl - rn0 ELSE rn_tp - rn0 END AS off_exit
  FROM h GROUP BY ts_code, grp, rn0, rn_tp, rn_sl
), x AS (
  SELECT k.ts_code, k.grp, k.off_exit,
         max(CASE WHEN g3.off = 0 THEN g3.time END) AS t_in
  FROM k JOIN g g3 ON g3.ts_code = k.ts_code AND g3.grp = k.grp AND g3.off = 0
  GROUP BY k.ts_code, k.grp, k.off_exit
), ev AS (
  SELECT ts_code, t_in AS time, 1 AS signal FROM x WHERE t_in IS NOT NULL
  UNION ALL
  SELECT x.ts_code, g4.time, 0 AS signal
  FROM x JOIN g g4 ON g4.ts_code = x.ts_code AND g4.grp = x.grp AND g4.off = x.off_exit
)
SELECT ts_code, time, signal,
       CAST(%r AS DOUBLE) AS weight,
       CAST(%r AS DOUBLE) AS prio,
       CAST(%r AS DOUBLE) AS leverage
FROM ev
ORDER BY time, ts_code
""" % (cyc, cyc, tp, sl_on, sl, hold, wt, prio, lev)
    return ctx.sql_signal(sql)
