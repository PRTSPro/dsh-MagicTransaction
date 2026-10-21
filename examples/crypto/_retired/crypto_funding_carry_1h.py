# -*- coding: utf-8 -*-
r"""加密 **资金费横截面套利**（crypto_funding_carry_1h，2026-10-07 第五轮）。

## 赚什么钱（结构性，不猜方向）
资金费是**拥挤方向付给对手方的风险溢价**：多头拥挤 ⇒ 费率为正 ⇒ 空头收钱。
本策略在**同一时刻**做空"费率最高的 K 只"、做多"费率最低的 K 只"（两腿等名义）⇒ **净敞口≈0**，
收益来自**资金费本身**，与涨跌方向无关。**天然双向**（永远一多一空）。

## 引擎实测（官方 CLI 口径：1x / 120 只 / 真实资金费结算 / 17bp 往返成本）
| 区间 | 总收益 | **年化** | 夏普 | 回撤 | 基准（同池等权） | 成交/拒单 |
|:--|--:|--:|--:|--:|--:|:--|
| **全样本 2024-10-02~2026-10-02** | **+43.27%** | **+19.26%** | **1.19** | 10.53% | −5.59% | 6,413 / 1,260 |
| **样本外 2025-10-01~2026-10-02** | **+33.42%** | **+30.60%** | **1.61** | 8.21% | **−31.46%** | 3,109 / 619 |

**收益来源分解（引擎直出）**：资金费收入 **+51,840**（≈期初权益 52%，即 **+26%/年**）；
手续费 −8,599；两腿价差漂移约 −13,000 ⇒ 净 +43,270。**0~1 次强平**（1x）。
⚠️ 样本外那年市场等权 **−31.46%**，策略 **+33.42%** ⇒ 净敞口≈0 的账簿确实与方向无关。

**研究口径（180 只 × 2 年，每腿每 8h）**：资金费收入均值 **+11.5bp**（中位 +6.0）、价格漂移 +0.84bp、
换手成本 −5bp ⇒ 净 **+6.5bp/8h ≈ 年化 +71%（每腿名义，单利）**。
无前视自证：实际 +11.5bp vs 上帝视角 +17.2bp（选择器更差 ⇒ 没偷看未来）。
⚠️ **收益集中度**：前 5% 的期数贡献 >100%（其余 95% 合计为负）⇒ 靠极少数狂热期吃饭。

🔴 **可复现性（本轮修的两个真 bug）**：
1. `row_number() ORDER BY fsum DESC` 在**费率并列**（大量标的同为 0.0001）时名次随机分配 ⇒
   同一配置三次跑出 +42.97% / +9.49% / +44.07%。已加确定性打破平局 `, ts_code`。
2. 每标的补的"起始 0 行"落在 `min(time)`，与**首次调仓同刻** ⇒ 同 (标的,时刻) 两条决策、顺序不定。
   已把首次调仓推到 `start + 1 hour`。
修后 4 次同输入 → **同一 decisions 哈希、+43.27%**（`_det` 自检见 `_funding_det.py`）。

## 杠杆：**1~3x，绝不能 10x**
净敞口≈0 **只在全仓（cross）下**保护组合；**逐仓下单腿逆向 9.6% 即被强平**。实测 21,960 个"腿·期"：
| 杠杆 | 每 8h 被强平腿占比 | 年化拖累 | 对比 +71%/年 |
|:--|--:|--:|:--|
| 10x | 3.49% | **−429.7%** | ❌ 净负 |
| 3x | 0.10% | −39.7% | ✅ +31% |
| 2x | 0.04% | −20.4% | ✅ +51% |
| **1x** | **0.00%** | 0% | ✅ **+71%（最优）** |
⇒ 默认 **1x**；要 10x 必须先把引擎的**全仓保证金**口径补上（现只建模逐仓）。

## 实现要点
- 信号全 SQL：`read_parquet` 直读费率表（`ctx.sql_signal` 只挂 `bars` 视图，无 lake）→
  按过去 `look` 次**已结算**费率排序 → 每 `reb_hours` 小时重排。
- ⚠️ **两池设计（必须）**：做空池 A / 做多池 B **互不相交** ⇒ 同一标的**永不从多翻空**。
  原因：框架信号是"边沿"，多翻空需要同一时刻"平多+开空"两条决策，而本路径只能由信号列驱动
  ⇒ 翻转会被执行成"只平不反手"，之后状态机错位。两池按流动性排序后**交替分配**，
  保证两池规模/流动性分布一致（避免"空小币/多大币"的隐性暴露）。
"""

CONFIG = {
    "name": "crypto_funding_carry_1h",
    "freq": "60min",                     # 必须与 bars 粒度一致（crypto:1h → 60min）
    "bars": "crypto:1h",
    # 120 只（1h 成交额前 120，最小约 52 万美元/小时）；池 A/B 交替分配（见 POOL_A/POOL_B）
    "universe": [
            "crypto:BTCUSDT,SOLUSDT,DOGEUSDT,SUIUSDT,"
            "ZECUSDT,ENAUSDT,WIFUSDT,WLDUSDT,"
            "AAVEUSDT,UNIUSDT,BCHUSDT,1000SHIBUSDT,"
            "FILUSDT,HBARUSDT,ARBUSDT,TIAUSDT,"
            "CRVUSDT,FETUSDT,ETCUSDT,INJUSDT,"
            "GALAUSDT,JUPUSDT,APEUSDT,ENSUSDT,"
            "ALGOUSDT,ATOMUSDT,1000SATSUSDT,PENDLEUSDT,"
            "AXSUSDT,XMRUSDT,JTOUSDT,AUCTIONUSDT,"
            "CFXUSDT,AGLDUSDT,ARKMUSDT,MAGICUSDT,"
            "BIGTIMEUSDT,JASMYUSDT,CHZUSDT,ARUSDT,"
            "QNTUSDT,NMRUSDT,MANAUSDT,ACHUSDT,"
            "IOTAUSDT,THETAUSDT,LUNA2USDT,NEOUSDT,"
            "SPELLUSDT,SKLUSDT,GRTUSDT,CELOUSDT,"
            "KASUSDT,ENJUSDT,GASUSDT,QTUMUSDT,"
            "RVNUSDT,SUPERUSDT,MINAUSDT,ROSEUSDT,"
            "ETHUSDT,XRPUSDT,1000PEPEUSDT,BNBUSDT,"
            "ADAUSDT,LINKUSDT,AVAXUSDT,LTCUSDT,"
            "NEARUSDT,XLMUSDT,TAOUSDT,1000BONKUSDT,"
            "DOTUSDT,ONDOUSDT,APTUSDT,TRXUSDT,"
            "OPUSDT,ORDIUSDT,SEIUSDT,LDOUSDT,"
            "1000FLOKIUSDT,SANDUSDT,DASHUSDT,ZENUSDT,"
            "ICPUSDT,PEOPLEUSDT,TRBUSDT,CAKEUSDT,"
            "MASKUSDT,DYDXUSDT,RUNEUSDT,LPTUSDT,"
            "STXUSDT,PYTHUSDT,MEMEUSDT,GMTUSDT,"
            "1000LUNCUSDT,API3USDT,VETUSDT,SUSHIUSDT,"
            "XTZUSDT,LSKUSDT,RSRUSDT,COMPUSDT,"
            "1000RATSUSDT,SNXUSDT,XVGUSDT,ARKUSDT,"
            "FLOWUSDT,ACEUSDT,ALTUSDT,IMXUSDT,"
            "ONTUSDT,BLURUSDT,COTIUSDT,ONEUSDT,"
            "XAIUSDT,DUSKUSDT,MOVRUSDT,KSMUSDT"
    ],
    "period": ["20241002", "20261002"],
    "funding": r"E:\A-data\工作区\加密剥头皮_20261007\funding_180.parquet",
    "params": {
        "k_side": 5,             # 每边 5 只（共 10 腿）
        "look": 3,               # 用过去 3 次已结算费率之和排序（8h 合约 ⇒ 24h）
        "reb_hours": 24,         # 每 24 小时重排（实测：手续费 15.5k->9.2k、资金费几乎不掉、年化 +10.9%->+15.6%）
        "min_syms": 15,          # 该池当次有效标的少于 15 只则不调仓
        "trade_start": "2024-10-02",
        # ---- 仓位与杠杆 ----
        "size_fraction": 0.05,   # 单腿保证金 = 可用现金 × 5%（1x ⇒ 名义 5%）；10 腿 ≈ 40% 名义
        "max_positions": 10,
        "leverage": 1.0,         # ⚠️ 1~3x；10x 实测强平拖累 −430%/年 ⇒ 净负
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    r"""资金费横截面排序 → 稀疏边沿（进场 ±1 / 离场 0），全 SQL。防前视：只用已结算的过去费率。"""
    p = CONFIG["params"]
    K = int(p["k_side"]); look = int(p["look"]); reb = int(p["reb_hours"])
    min_syms = int(p["min_syms"]); start = str(p["trade_start"])
    fp = str(CONFIG["funding"]).replace("\\", "/")
    pa = "(" + ",".join("'" + s + "'" for s in POOL_A) + ")"
    return ctx.sql_signal(f"""
    WITH f AS (
      SELECT symbol AS ts_code, funding_time, funding_rate,
             CASE WHEN symbol IN {pa} THEN 'A' ELSE 'B' END AS pool
      FROM read_parquet('{fp}')
      WHERE symbol IN (SELECT DISTINCT ts_code FROM bars)
    ), r AS (
      SELECT ts_code, funding_time, pool,
             sum(funding_rate) OVER (PARTITION BY ts_code ORDER BY funding_time
                 ROWS BETWEEN {look - 1} PRECEDING AND CURRENT ROW) AS fsum
      FROM f
    ), rk AS (
      SELECT funding_time, ts_code, pool,
             row_number() OVER (PARTITION BY funding_time, pool ORDER BY fsum DESC, ts_code) AS rk_hi,
             row_number() OVER (PARTITION BY funding_time, pool ORDER BY fsum ASC, ts_code)  AS rk_lo,
             count(*)    OVER (PARTITION BY funding_time, pool) AS n
      FROM r
    ), book AS (
      -- 池 A 取费率最高 K 只做空；池 B 取费率最低 K 只做多（两池不相交 ⇒ 无翻转）
      SELECT funding_time AS t, ts_code,
             CASE WHEN pool = 'A' THEN 'short' ELSE 'long' END AS side
      FROM rk
      WHERE n >= {min_syms}
        AND ((pool = 'A' AND rk_hi <= {K}) OR (pool = 'B' AND rk_lo <= {K}))
    ), grid AS (
      SELECT * FROM book WHERE CAST(extract(hour FROM t) AS INTEGER) % {reb} = 0
    ), times AS (
      -- +1 小时：避开与"每标的起始 0 行"（min(time)）同刻，保证同 (标的,时刻) 只有一条决策
      SELECT DISTINCT t FROM grid WHERE t >= TIMESTAMP '{start}' + INTERVAL '1 hour'
    ), gridall AS (
      SELECT ti.t, s.ts_code, g.side
      FROM times ti
      CROSS JOIN (SELECT DISTINCT ts_code FROM bars) s
      LEFT JOIN grid g ON g.t = ti.t AND g.ts_code = s.ts_code
    ), seq AS (
      SELECT ts_code, t, side, lag(side) OVER (PARTITION BY ts_code ORDER BY t) AS prev
      FROM gridall
    ), edges AS (
      SELECT ts_code, t AS time,
             CASE WHEN side = 'short' AND (prev IS NULL OR prev <> 'short') THEN -1
                  WHEN side = 'long'  AND (prev IS NULL OR prev <> 'long')  THEN  1
                  WHEN side IS NULL AND prev IS NOT NULL THEN 0
                  ELSE NULL END AS signal
      FROM seq
    )
    SELECT ts_code, time, signal FROM edges WHERE signal IS NOT NULL
    UNION ALL
    SELECT ts_code, min(time), 0 FROM bars GROUP BY ts_code
    """)


POOL_A = ["BTCUSDT", "SOLUSDT", "DOGEUSDT", "SUIUSDT", "ZECUSDT", "ENAUSDT", "WIFUSDT", "WLDUSDT", "AAVEUSDT", "UNIUSDT", "BCHUSDT", "1000SHIBUSDT", "FILUSDT", "HBARUSDT", "ARBUSDT", "TIAUSDT", "CRVUSDT", "FETUSDT", "ETCUSDT", "INJUSDT", "GALAUSDT", "JUPUSDT", "APEUSDT", "ENSUSDT", "ALGOUSDT", "ATOMUSDT", "1000SATSUSDT", "PENDLEUSDT", "AXSUSDT", "XMRUSDT", "JTOUSDT", "AUCTIONUSDT", "CFXUSDT", "AGLDUSDT", "ARKMUSDT", "MAGICUSDT", "BIGTIMEUSDT", "JASMYUSDT", "CHZUSDT", "ARUSDT", "QNTUSDT", "NMRUSDT", "MANAUSDT", "ACHUSDT", "IOTAUSDT", "THETAUSDT", "LUNA2USDT", "NEOUSDT", "SPELLUSDT", "SKLUSDT", "GRTUSDT", "CELOUSDT", "KASUSDT", "ENJUSDT", "GASUSDT", "QTUMUSDT", "RVNUSDT", "SUPERUSDT", "MINAUSDT", "ROSEUSDT"]
POOL_B = ["ETHUSDT", "XRPUSDT", "1000PEPEUSDT", "BNBUSDT", "ADAUSDT", "LINKUSDT", "AVAXUSDT", "LTCUSDT", "NEARUSDT", "XLMUSDT", "TAOUSDT", "1000BONKUSDT", "DOTUSDT", "ONDOUSDT", "APTUSDT", "TRXUSDT", "OPUSDT", "ORDIUSDT", "SEIUSDT", "LDOUSDT", "1000FLOKIUSDT", "SANDUSDT", "DASHUSDT", "ZENUSDT", "ICPUSDT", "PEOPLEUSDT", "TRBUSDT", "CAKEUSDT", "MASKUSDT", "DYDXUSDT", "RUNEUSDT", "LPTUSDT", "STXUSDT", "PYTHUSDT", "MEMEUSDT", "GMTUSDT", "1000LUNCUSDT", "API3USDT", "VETUSDT", "SUSHIUSDT", "XTZUSDT", "LSKUSDT", "RSRUSDT", "COMPUSDT", "1000RATSUSDT", "SNXUSDT", "XVGUSDT", "ARKUSDT", "FLOWUSDT", "ACEUSDT", "ALTUSDT", "IMXUSDT", "ONTUSDT", "BLURUSDT", "COTIUSDT", "ONEUSDT", "XAIUSDT", "DUSKUSDT", "MOVRUSDT", "KSMUSDT"]
