# -*- coding: utf-8 -*-
"""crypto_hw15_tod_session.py —— 15m 美盘时段（UTC 20:00-22:00）日内动量（生产模式 2026-11-02 研发）。

## 立项与来源
* 出处 1（学术）：Wen, Bouri, Xu, Zhao (2022), "Intraday return predictability in the
  cryptocurrency markets: Momentum, reversal, or both", North American Journal of
  Economics and Finance 62:101733, doi:10.1016/j.najef.2022.101733 —— 加密日内收益在
  **特定时钟相位**上存在可预测性，且动量/反转的符号随相位改变。
* 出处 2（工程统计）：本机 15m 实测（下表）显示 UTC 20-21 时（美股开盘）是唯一
  在两个标的上都稳定为正的时钟相位。

## 本机实测（2020-01-01~2026-11-01，BTC/ETH 15m，未扣成本）
按 UTC 小时的 fwd4（持有 4 根 = 1 小时）均值 / t 值：
  BTC: 20时 +3.8bp(t+5.7) 21时 +3.2(t+5.1) 07时 +2.1(t+3.5) | 01时 -1.4(t-2.1)
  ETH: 21时 +4.8bp(t+5.6) 20时 +4.2(t+4.9) 15时 +3.7(t+3.7) | 01时 -2.9(t-3.5)
叠加"当前 1 日波动 > 7 日波动"（波动放大才做）后更强：
  BTC 20-21h+高波 f4 **+6.2bp(t+7.7)** 4.05 次/日；ETH **+7.3bp(t+7.0)** 4.02 次/日
⚠️ IS(<=2024-12)/OOS(>=2025-01) 拆分：BTC h16 超额 +4.5(t+4.1) / **+0.2(t+0.1)**；
  ETH +10.0(t+5.9) / **+3.7(t+1.2)** => **OOS 显著衰减，只在 ETH 上勉强存活**。
  这是本策略最大的失效风险，报告里按"未通过稳健性"披露。

## 口径
* 1x 敞口：weight = 1/max_positions；leverage = 2.0（名义敞口仍 = 1.0，杠杆只决定保证金占用；
  用 1.0 会把现金占满，实测开仓被 `保证金不足` 拒）。
* 成本：引擎缺省（约 17bp/往返）；funding="live" 走真实费率表。
* 只做多（空侧实测为负，见报告）。
"""
CONFIG = {
    "name": "crypto_hw15_tod_session",
    "desc": "15m UTC 20-22 时（美盘）日内动量，波动放大时做多，持 hold_bars 根；1x 敞口",
    "market": "crypto",
    "bars": "crypto:15m",
    "freq": "15min",
    "period": ["20200101", "20261101"],
    "funding": "live",
    "universe": ["crypto:BTCUSDT,ETHUSDT"],
    "params": {
        "hour_lo": 20,
        "hour_hi": 22,
        "vol_ratio_min": 1.0,
        "rv_fast": 96,
        "rv_slow": 672,
        "hold_bars": 4,
        "max_positions": 2,
        "leverage": 2.0,
        "weight_rebalance": True,
        "rebalance_tol": 0.005,
        "prio": 0.0,
        "bars_warmup_bars": 800,
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    p = CONFIG["params"]
    hlo = int(p["hour_lo"]); hhi = int(p["hour_hi"])
    vr = float(p["vol_ratio_min"]); rf = int(p["rv_fast"]); rs = int(p["rv_slow"])
    hold = int(p["hold_bars"]); nmax = int(p["max_positions"]); lev = float(p["leverage"])
    wt = round(1.0 / max(nmax, 1), 6); prio = float(p["prio"])
    if not (0 <= hlo < hhi <= 24):
        raise ValueError("须满足 0 <= hour_lo < hour_hi <= 24，得到 %s/%s" % (hlo, hhi))
    if rf < 10 or rs < rf:
        raise ValueError("须 rv_slow >= rv_fast >= 10，得到 %s/%s" % (rf, rs))
    if hold < 1:
        raise ValueError("hold_bars 须 >= 1，得到 %s" % hold)

    sql = """
WITH b AS (
  SELECT ts_code, time, open, high, low, close, vol,
         row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn,
         close / lag(close, 1) OVER (PARTITION BY ts_code ORDER BY time) - 1.0 AS r,
         CAST(EXTRACT(hour FROM time) AS INTEGER) AS hh
  FROM bars
), t0 AS (
  SELECT ts_code, time, rn, hh,
         stddev_samp(r) OVER (PARTITION BY ts_code ORDER BY rn
                              ROWS BETWEEN %d PRECEDING AND CURRENT ROW) AS rvf,
         stddev_samp(r) OVER (PARTITION BY ts_code ORDER BY rn
                              ROWS BETWEEN %d PRECEDING AND CURRENT ROW) AS rvs
  FROM b
), trg AS (
  SELECT ts_code, time, rn,
         CASE WHEN rn >= %d AND rvf IS NOT NULL AND rvs IS NOT NULL AND rvs > 0
                   AND rvf >= %r * rvs
                   AND hh >= %d AND hh < %d
              THEN 1 ELSE 0 END AS t
  FROM t0
), run AS (
  SELECT ts_code, time, rn, t,
         max(CASE WHEN t = 1 THEN rn END) OVER (PARTITION BY ts_code
             ORDER BY rn ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS last_trig
  FROM trg
), st AS (
  SELECT ts_code, time, rn,
         CASE WHEN last_trig IS NOT NULL AND rn - last_trig <= %d THEN 1 ELSE 0 END AS s
  FROM run
), eg AS (
  SELECT ts_code, time, s, lag(s) OVER (PARTITION BY ts_code ORDER BY rn) AS s_prev
  FROM st
)
-- 只出 0/1 边沿（理由同 crypto_hw15_surge_mom：逐 bar 重发目标权重会被当成逐笔补仓）
SELECT ts_code, time, s AS signal,
       CAST(%r AS DOUBLE) AS weight,
       CAST(%r AS DOUBLE) AS prio,
       CAST(%r AS DOUBLE) AS leverage
FROM eg
WHERE s_prev IS NULL OR s <> s_prev
ORDER BY time, ts_code
""" % (rf - 1, rs - 1, rs + 1, vr, hlo, hhi, hold, wt, prio, lev)
    return ctx.sql_signal(sql)
