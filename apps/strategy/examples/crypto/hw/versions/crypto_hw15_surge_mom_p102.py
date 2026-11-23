# -*- coding: utf-8 -*-
"""crypto_hw15_surge_mom_p102.py —— 第一轮 P1 的 **102 只数据完备池** 版本（生产模式 2026-11-03 第三轮验证）。\n\n本文件由 crypto_hw15_surge_mom.py 派生（逻辑逐字相同），**只改 universe**：\n从 2 只裸清单扩到 工作区\\加密1m高胜率策略_20261103\\pool_complete.json 的 102 只。\n池判据 = 1m 内部零空洞 + 覆盖>=1500 天 + 15m 零空洞 + 资金费>=90%，**不含任何波动率/收益率/流动性筛选**。\n\n原文件说明见下方。\n\ncrypto_hw15_surge_mom.py —— 15m 极端上涨冲击的动量延续（生产模式 2026-11-02 研发）。

## 立项与来源
* 出处：Kim & Hansen, "The Quarter-Hour Effect: Periodic Algorithmic Trading and Return
  Predictability in Cryptocurrency Futures", arXiv:2607.09426
  （https://arxiv.org/abs/2607.09426）—— 用 Binance 永续逐笔数据证明**季度时点（15m 整点）
  开盘收益可预测**，且 order imbalance 的预测力在**日内低频**（4~12 小时）最强。
* 落地方向（本文件）：不追 order imbalance（本仓该表只有 30 天），改用**价格冲击**
  （单根 15m 收益 >= k*sigma）作为"算法参与度突变"的可观测代理，持有数小时。

## 本机实测（研究口径，2020-01-01~2026-11-01，BTC/ETH 15m 各 239,712 根，零缺口）
入口 = 触发根次根开盘价；出场 = 第 h 根收盘；"超额" = 条件均值 - 同段无条件均值。
| 触发 | 标的 | f8(2h) | f16(4h) | f32(8h) | f96(24h) | 次/日 |
|:--|:--|--:|--:|--:|--:|--:|
| z = r/sig96 >= 4 | BTC | +12.9bp(t+2.4) | +11.7(t+1.8) | +18.3(t+2.5) | **+41.0(t+3.6)** | 0.32 |
| z >= 4 | ETH | +24.1(t+3.8) | +20.3(t+2.7) | +30.9(t+3.2) | **+67.2(t+4.4)** | 0.31 |
| z >= 3 | BTC | +9.3(t+3.0) | +10.6(t+2.8) | +15.8(t+3.3) | +36.6(t+4.8) | 0.82 |
* IS(<=2024-12-31)/OOS(>=2025-01-01) 拆分（h96 超额）：BTC +28.5(t+3.4) / +20.2(t+1.2)；
  ETH +59.3(t+4.5) / +25.2(t+1.0) => **两段同号，方向在 OOS 存活**（强度衰减）。
* 反向（急涨做空）逐位为负镜像 => **只做多**。

## 口径
* 1x 敞口：weight = 1/max_positions（2 只 => 每仓 0.5 权益），leverage = 1.0（研究期不加杠杆）。
* 成本：走引擎缺省（开 taker 5bp + 平 maker 2bp + 两侧各 5bp 滑点，约 17bp/往返）；
  funding="live" 走真实费率表，不按固定 8h 估。
* 出场：hold_bars 根后平仓（状态机 rn - last_trig <= hold_bars）；
  可选 ATR 止损 sl_atr_mult（0=关）：触发根 (open-close)/open > sl*atr 记破位，其后 hold 根内强制空仓。
  引擎没有 stop_loss 列，止损只能写在信号状态机里（策略契约 9.3）。
"""
CONFIG = {
    "name": "crypto_hw15_surge_mom_p102",
    "desc": "P1 的 102 只数据完备池版本（池定义见 工作区\\加密1m高胜率策略_20261103\\01_数据完备池.md，只按数据完备、不含行情强弱）",
    "market": "crypto",
    "bars": "crypto:15m",
    "freq": "15min",
    "period": ["20200101", "20261101"],
    "funding": "live",
    "universe": ["crypto:BTCUSDT,BCHUSDT,ETHUSDT,XRPUSDT,LTCUSDT,TRXUSDT,ETCUSDT,LINKUSDT,XLMUSDT,ADAUSDT,XMRUSDT,DASHUSDT,ZECUSDT,XTZUSDT,ATOMUSDT,BNBUSDT,ONTUSDT,IOTAUSDT,BATUSDT,VETUSDT,NEOUSDT,QTUMUSDT,IOSTUSDT,THETAUSDT,ALGOUSDT,ZILUSDT,KNCUSDT,ZRXUSDT,COMPUSDT,DOGEUSDT,KAVAUSDT,BANDUSDT,RLCUSDT,SNXUSDT,DOTUSDT,YFIUSDT,CRVUSDT,TRBUSDT,SUSHIUSDT,RUNEUSDT,SOLUSDT,EGLDUSDT,UNIUSDT,AVAXUSDT,ENJUSDT,KSMUSDT,NEARUSDT,AAVEUSDT,FILUSDT,RSRUSDT,BELUSDT,AXSUSDT,ZENUSDT,SKLUSDT,GRTUSDT,1INCHUSDT,CHZUSDT,SANDUSDT,ANKRUSDT,RVNUSDT,SFPUSDT,COTIUSDT,CHRUSDT,MANAUSDT,ALICEUSDT,HBARUSDT,ONEUSDT,CELRUSDT,HOTUSDT,MTLUSDT,OGNUSDT,1000SHIBUSDT,GTCUSDT,BTCDOMUSDT,IOTXUSDT,C98USDT,MASKUSDT,DYDXUSDT,1000XECUSDT,GALAUSDT,CELOUSDT,ARUSDT,ARPAUSDT,CTSIUSDT,LPTUSDT,ENSUSDT,PEOPLEUSDT,ROSEUSDT,DUSKUSDT,FLOWUSDT,IMXUSDT,API3USDT,GMTUSDT,APEUSDT,WOOUSDT,JASMYUSDT,OPUSDT,INJUSDT,SPELLUSDT,1000LUNCUSDT,LUNA2USDT,LDOUSDT"],
    "params": {
        "surge_sigma": 4.0,
        "sigma_w": 96,
        "hold_bars": 96,
        "sl_atr_mult": 0.0,
        "atr_w": 96,
        "max_positions": 40,   # PORTFOLIO-102：40 槽 x (1/40=2.5%) 名义 => 名义敞口上限 1.0x，典型并发 ~31 仓
        "leverage": 3.0,        # PORTFOLIO-102：只决定保证金占用（0.833%/仓）；名义敞口仍 = sum(weight) <= 1.0x
        "weight_rebalance": True,
        "rebalance_tol": 0.005,
        "prio": 0.0,
        "bars_warmup_bars": 200,
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    p = CONFIG["params"]
    k = float(p["surge_sigma"]); sw = int(p["sigma_w"])
    hold = int(p["hold_bars"]); slm = float(p["sl_atr_mult"]); aw = int(p["atr_w"])
    nmax = int(p["max_positions"]); lev = float(p["leverage"])
    wt = round(1.0 / max(nmax, 1), 6); prio = float(p["prio"])
    if sw < 10:
        raise ValueError("sigma_w 须 >= 10，得到 %s" % sw)
    if hold < 1:
        raise ValueError("hold_bars 须 >= 1，得到 %s" % hold)
    if nmax < 1:
        raise ValueError("max_positions 须 >= 1，得到 %s" % nmax)
    if not (0 < k < 50):
        raise ValueError("surge_sigma 须在 (0,50)，得到 %s" % k)
    if slm < 0:
        raise ValueError("sl_atr_mult 须 >= 0，得到 %s" % slm)

    if slm > 0:
        src = "sl"
        sl_sql = """
, sl AS (
  SELECT ts_code, time, rn,
         CASE WHEN (open - close) / NULLIF(open, 0) > %s * atr THEN 1 ELSE 0 END AS brk
  FROM t0
)""" % repr(slm)
        mask = ("last_trig IS NOT NULL AND rn - last_trig <= %d "
                "AND (last_brk IS NULL OR rn - last_brk > %d)" % (hold, hold))
        cols_extra = (", max(CASE WHEN brk = 1 THEN rn END) OVER (PARTITION BY ts_code "
                      "ORDER BY rn ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS last_brk")
    else:
        src = "t0"
        sl_sql = ""
        mask = "last_trig IS NOT NULL AND rn - last_trig <= %d" % hold
        cols_extra = ", CAST(NULL AS BIGINT) AS last_brk"

    sql = """
WITH b AS (
  SELECT ts_code, time, open, high, low, close, vol,
         row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn,
         close / lag(close, 1) OVER (PARTITION BY ts_code ORDER BY time) - 1.0 AS r
  FROM bars
), t0 AS (
  SELECT ts_code, time, open, high, low, close, rn, r,
         stddev_samp(r) OVER (PARTITION BY ts_code ORDER BY rn
                              ROWS BETWEEN %d PRECEDING AND CURRENT ROW) AS sig,
         avg((high - low) / NULLIF(open, 0)) OVER (PARTITION BY ts_code ORDER BY rn
                              ROWS BETWEEN %d PRECEDING AND CURRENT ROW) AS atr
  FROM b
)%s, trg AS (
  SELECT ts_code, time, rn, sig, atr,
         CASE WHEN rn >= %d AND sig > 0 AND r >= %r * sig THEN 1 ELSE 0 END AS t
  FROM %s
), run AS (
  SELECT ts_code, time, rn, t,
         max(CASE WHEN t = 1 THEN rn END) OVER (PARTITION BY ts_code
             ORDER BY rn ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS last_trig%s
  FROM trg
), st AS (
  SELECT ts_code, time, rn, CASE WHEN %s THEN 1 ELSE 0 END AS s
  FROM run
), eg AS (
  SELECT ts_code, time, s, lag(s) OVER (PARTITION BY ts_code ORDER BY rn) AS s_prev
  FROM st
)
-- 🔴 只出 0/1 边沿：每根 bar 重发目标权重会被引擎当成"逐笔补仓"，
--    实测 14,930 笔 / 费用 7.0 万（本金 10 万）→ 读数作废（DEF-20261023-03）。
SELECT ts_code, time, s AS signal,
       CAST(%r AS DOUBLE) AS weight,
       CAST(%r AS DOUBLE) AS prio,
       CAST(%r AS DOUBLE) AS leverage
FROM eg
WHERE s_prev IS NULL OR s <> s_prev
ORDER BY time, ts_code
""" % (sw - 1, aw - 1, sl_sql, sw + 1, k, src, cols_extra, mask, wt, prio, lev)
    return ctx.sql_signal(sql)
