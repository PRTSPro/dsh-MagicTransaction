# -*- coding: utf-8 -*-
r"""crypto_bear_rally_fade_4h.py — 加密永续「熊市反弹衰竭」事件驱动做空（日线 · 稀疏 · 胜率优先）

研发 2026-10-31 · 生产模式。事件逻辑筛选正本：工作区\加密做空事件_20261031\01_事件逻辑筛选.md

## 一句话
**5 个 UTC 日急涨 >=15%（事件，30 根 4h）但仍收在 MA300（= 50 日线）之下（下跌趋势）
=> 次根开盘做空；声明出场 = 止盈 9% / 止损 20% / 最长 hold_bars 根（腿缺省 120 根 = 20 日；
`crypto_magic_r4b` 用 `--leg-params sh:hold_bars=40` 覆盖成 40 根）—— 全部按 4h 收盘触发、
次根开盘执行 => 平仓。**
🔴 **这三条只在「单段 span 内」成立：同一标的连续触发时它们全部失效** —— 见下
《§ 声明与行为的差距（已知缺陷 DEF-20261103-19）》，**别把"20% 止损"当这条腿的风险预算**。

## 为什么是这一条（筛选结论，见正本）
8 族候选里只有「卖反弹」族在 IS/OOS 与逐年上同时站得住：
  · 5 日 +15% 且 <MA50：39 只池 n=862、20 日胜率 67.7%、单笔净 +411bp、扣基线 +773bp；
  · 扩到 335 只流动性池后 n=2942、h=10 胜率 62.7%、+113bp；IS 62.7%/+127bp vs OOS 62.6%/+98bp；
  · 已证伪：追空（1h 大跌+放量）、30 日破位追空、长上影拒绝、资金费拥挤做空（年化>=50% 做空 = -922bp）、
    BTC 领跌->山寨补跌（山寨不跟跌）、横截面涨幅榜做空（强动量币 -748bp）、BTC 均线闸门（分层后无改善）。

## 口径（与筛选阶段一致，否则数字不可比）
  · 频率 = 日线（crypto:1d）。1m~5m 做空已被本库 5 次独立证伪（examples\crypto\README），本策略不碰分钟级。
  · 事件只用当日及以前：ret5 = close/lag(close,5)-1；MA50 = 49 PREV + CURRENT；流动性 = 20 日均成交额。
  · 🔴 出场**全部在信号 SQL 里**（不用 manage）：TP/SL/超时都是收盘触发、次根开盘执行；
    这样决策不依赖账户状态 => 没有 manage 两遍不收敛/陈旧平仓单打掉新仓的问题（首版踩过）。
  · 池 = crypto:ALL + 逐日流动性闸（20 日均成交额 >= min_qv）=> 不用手写清单、不靠"今天谁还活着"。
    ⚠️ 天生偏差：kline 只含**当前仍上市**的合约 => 有生存偏差（已死标的的历史事件看不到）。
  · 尺寸：frac = 可用现金比例（作保证金），lev=1 => 名义额约等于 frac；单标的不超过 1 倍杠杆。

## 风险与已知偏差
  · 生存偏差（见上）+ 2021-2022 的流动性分层用到了后来的成交额（qv20 是滚动窗口，本身无前视）。
  · 事件研究 t 约 1.3（按日聚类），显著性偏弱 => 靠 IS/OOS + 逐年一致，不靠 t。
  · 资金费：做空在正费率期收费（本库 85% 观测为正）=> 实盘略好于回测；4h 结算合约未单独建模。
  · 满槽（max-positions）会拒单：同一轮广谱反弹里多标的会同时触发，prio 按反弹强度排序（反弹越猛越优先）。

## 🔴 声明与行为的差距（已知缺陷 DEF-20261103-19，**代码行为未改**）

上面「止盈 9% / 止损 20% / 最长 hold_bars 根」是 **单段（span）内**的规则。
**同一标的连续触发时，这三条同时不生效**，机制如下（都在 `_signal_sql()` 里）：

  · 每个触发都新开一段 span + 一个新 `entry_px`（次根开盘）⇒ 止损线 = `entry_px × (1+sl)`
    被**一路抬高**，价格越冲越高、止损线跟着上移 ⇒ **永不触发**；
  · `cover` 对每段 span 取并集（`max(ev_ret5)`）⇒ 相邻 span **无缝衔接** ⇒ `signal` 恒 −1
    ⇒ 持仓**不产生任何出场边沿**；
  · `end_rn = ev_rn + hold_bars` 每次触发都**重置** ⇒ 时间兜底同样失效。

实测（TIAUSDT 2025-07；bars 与锚点 run `20261103_211447_20240201-20261030_full` 同源同参，
`hold_bars` 取 r4b 的覆盖值 40）：
  · 07-06 20:00 ~ 07-13 00:00 **11 次触发**；持仓 **77 根**（设计上限 40 根）；
  · 首笔入场 1.6197 ⇒ 声明止损线 **1.9436**；段内 **21 根收盘已在 1.9436 之上**
    （首根 07-11 16:00 close **2.0209**）而信号**仍为 −1** ⇒ 07-11 16:00 就该出场的仓，
    一直扛到 07-19 20:00 才成交（@1.9949）；
  · 最后一次触发（07-13 00:00）的止损线已被抬到 **2.2343**（价格最高约 2.02 ⇒ 永不触发）。

⇒ **这条腿的单笔最坏亏损不可由止损解释（不可上界）**：止损可整段失效、时间兜底可被无界重置。
上线口径必须按此理解 —— 拿"20% 止损"当风险预算是**错的**（唯一可算的机械边界只有
"保证金归零/强平"，那不是策略口径的风险预算）。

  · **复现/判据**：`apps/strategy/tests/test_bear_rally_fade_consecutive.py`（12 例；其中
    「登记判据」把"连续触发时声明语义不成立"钉成**已知行为**：现在判绿，将来若有人把行为
    改对（一仓一 span）该断言会**自动判红**，届时须显式翻转 `DECLARED_SEMANTICS_HOLDS`
    并同步本文件与 NOTES.md）。
  · **为什么没直接修**：一仓一 span 的实现实测 总收益 +2912.29% → **+2330.78%（−581.51pp）**、
    MDD −25.9472% → **−28.0091%（恶化 2.06pp）** ⇒ **原行为是承重的**（抬高出场线 ≈ 反向漂移
    宽止损，让空头扛过反弹）。改不改属**策略决策（须老板拍板）**；要真实风险边界应在
    `manage()` 层另开单，而不是修 span。
  · 正本：`工作区\缺陷单\20261103-19\缺陷单.md`（含逐根表与反方考量）。
"""

CONFIG = {
    "name": "crypto_bear_rally_fade_4h",
    "market": "crypto",
    "desc": "4h 熊市反弹衰竭做空：5日急涨>=15% 且收盘<MA50 => 次根开盘做空，止盈5%/止损15%/最长20日",
    "freq": "240min",
    "bars": "crypto:4h",
    "bars_start": "20200101",     # 起算点：让 rn>=min_bars 的口径反映**真实上市年龄**（2022 年才有时点池）
    "bars_warmup_bars": 60,       # SQL 窗口 ≥ 60 根（MA50+ret5），否则前段是短窗估计
    "period": ["20220101", "20261030"],
    "funding": "live",            # 引擎按库内真实资金费逐笔结算（做空在正费率期收钱）
    "universe": ["crypto:ALL"],
    # 资金费源侧覆盖不足 ⇒ 守卫 fail-closed（物理不可补）：JUP 首笔晚 28h、LIT 表里 2025-12 才有
    "exclude_symbols": ["JUPUSDT", "LITUSDT"],
    "params": {
        "rally_win": 30, "rally_ret": 0.15,  # 30 根 4h = 5 个 UTC 日，涨幅 >= 15%
        "trend_ma": 300,                     # 300 根 4h = 50 日
        # 🔴 2026-11-02 老板令·R4B 优化轮实测：**hold_bars 的最优值取决于组合的定仓口径**，
        #    所以它不该被腿文件一刀切 —— 缺省留 120（`crypto_magic_r4` 的 weight 口径在用），
        #    `crypto_magic_r4b`（frac×杠杆，每笔名义 30%）用 **compose --leg-params 覆盖成 40**。
        #    实测（20240201~20261101，其余条件全同）：
        #      口径 A（r4b，sh 名义 30%）：120 根 ⇒ 211.96%/−39.17%/夏普 2.170；
        #                                  40 根 ⇒ 209.14%/−32.43%/夏普 2.203  ← 年化只降 2.8pp、回撤改善 6.74pp
        #      口径 B（r4，sh 名义 8.5%） ：120 根 ⇒ 118.73%/−19.43%/夏普 2.395；
        #                                  40 根 ⇒  77.91%/−16.19%/夏普 2.445  ← 年化掉 40.8pp，不划算
        #    正本：工作区\magicr4b腿分析_20261102\优化报告_阶段1_20261102.md §2
        "hold_bars": 120,                    # 120 根 4h = 20 日（时间窗出场；r4b 用 --leg-params 覆盖 40）
        # 🔴 2026-10-31 老板定档（4h 版）：止损 15%→20%（4h 尺度上 15% 太紧：止损后 96% 反弹）+ 单笔 10% + 杠杆分档
        # 🔴 2026-11-02 老板令·R4B 优化轮：**止盈 5% → 9%**（本条腿是"高胜率低盈亏比"：胜率 88.65% / 盈亏比 0.373，
        #    赢 2.7 次才够补 1 次亏 ⇒ 放宽止盈直接改善盈亏比）。
        #    全窗口实测（组合 r4b 口径，20240201~20261101）：5% ⇒ 202.90%/MDD −29.55%/夏普 2.326；
        #    9% ⇒ **237.70% / −29.55% / 2.416**（MDD 一点没动）。
        #    单调性（防刀锋）：6%=206.55% / 7%=209.98% / 8%=224.20% / 9%=237.70%，MDD 全程 −29.55%；
        #    10% 起 MDD 破线（230.08%/−33.16%）⇒ **0.09 是 MDD 不破线的上界**。
        #    分段 OOS（三段各自独立回测）：2024 141.74%（基线 143.33%）/ 2025 **154.59%（基线 143.58%）** /
        #    2026 37.64%（与基线**完全相同**）⇒ 不是靠某一段的偶然。
        #    正本：工作区\magicr4b腿分析_20261102\优化报告_阶段4_OOS验证_20261102.md
        "tp": 0.09, "sl": 0.20,              # 收盘触发、次根开盘执行；置 0 = 关闭该腿
        "min_qv": 100000000.0,               # 流动性闸：20 日均成交额 >= 1 亿 U（防小币 3x 跳空打穿止损）
        "min_bars": 2400,                    # 2400 根 4h = 400 日
        # 🔴 2026-10-31 老板定档（第三轮）：**单笔 10% × 10 只 + 杠杆分档**（OOS/滚动回撤验证后拍板，MDD 超 20.41% 线 3.4pp 已由老板明示接受）
        "frac": 0.10, "lev": 1.0, "max_positions": 10,  # 1x 基准；cap 由 params 声明，CLI --max-positions 可覆盖
        # ── 风控开关（默认全关 ⇒ 读数与定稿逐位一致；开启后必须登记新读数）──
        "sl_atr": 0.0,          # >0：止损改用「入场价 + sl_atr × ATR20%」（波动自适应止损），0 = 用固定 sl
        "lev_hi": 2.0,          # 🔴 定档：qv20 >= lev_hi_qv 用 2x（大币吃杠杆、小币保命）
        "lev_hi_qv": 200000000.0,   # 2 亿 U/日 分界
        "vol_scale": 0,         # 1：按「ATR20% / 120 日中位」缩放 frac（高波动小仓）
        "vol_clip": 0.6,        # 缩放系数下限（上限 = 1/clip）
        "max_per_day": 0,       # >0：同日最多开仓数（按事件强度 ret5 取前 N）
        # ── 频率换算用窗口（日线默认 20/120 根；4h 版传 120/720）──
        "qv_win": 120, "atr_base_win": 720,
        "bars_per_day": 6.0,     # 每根 bar 覆盖的"日"数（日线=1、4h=0.25、1h=1/24）；qv 阈值统一按"日均额"口径
        "trade_start": "2022-02-01",         # 预热期内不交易
    },
}

REQUIRES = {"fields": [], "warmup_bars": 320}


def _signal_sql(p):
    """返回信号 SQL：ts_code, time, signal(-1 做空/0 空仓), frac, prio, leverage。

    1) 事件（只用向后窗口）：ret5 = close/lag(close,5)-1；ma_t = MA(trend_ma)；liq = 20 日均成交额。
       trig = (ret5 >= rally_ret) AND (close < ma_t) AND (liq >= min_qv)
    2) 以行号（rn）做窗口：事件在 ev_rn，次根 ev_rn+1 开盘进场（引擎 next_open 成交价同源）。
    3) 出场（收盘触发、次根开盘执行，全部在 SQL 里，不依赖账户状态）：
         exit_rn = 路径内首个 close <= entry*(1-tp) 或 close >= entry*(1+sl) 的 rn；
         无触发则 end_rn = ev_rn + hold_bars。
       signal = -1 覆盖 [ev_rn, end_rn-1]；信号回 0 => runner 发 reduce_only buy（只平空、不反手开多）。
       ⚠️ **上述三条只在本段 span 内成立**：同一标的连续触发时每段各有一个 entry_px 与
       end_rn，span 在 cover 里被并集合并 ⇒ 止损线被抬高、signal 恒 −1（出场被吞）。
       实测与判据见模块头《§ 声明与行为的差距（已知缺陷 DEF-20261103-19）》。
    4) prio = -event_ret5（反弹越猛越先占槽；引擎 prio 升序）。
    """
    rw = int(p["rally_win"]); thr = float(p["rally_ret"])
    ma = int(p["trend_ma"]); hold = int(p["hold_bars"])
    tp = float(p["tp"]); sl = float(p["sl"]); min_qv = float(p["min_qv"])
    min_bars = int(p["min_bars"])
    frac = float(p["frac"]); lev = float(p["lev"]); start = str(p["trade_start"])
    # ── 风控开关（默认全关 ⇒ 与定稿读数逐位一致）──
    sl_atr = float(p.get("sl_atr", 0.0))            # >0：止损 = entry*(1+sl_atr*ATR20%)（波动自适应）
    lev_hi = float(p.get("lev_hi", 0.0))            # >1：qv20 >= lev_hi_qv 用该杠杆
    lev_hi_qv = float(p.get("lev_hi_qv", 5.0e8))
    vol_scale = int(p.get("vol_scale", 0))          # 1：frac 按 ATR20%/120 日中位 缩放
    vol_clip = float(p.get("vol_clip", 0.6))
    vol_cap = (1.0 / vol_clip) if vol_clip > 0 else 1.0
    max_per_day = int(p.get("max_per_day", 0)) or 999999
    qv_m1 = int(p.get("qv_win", 20)) - 1
    bpd = float(p.get("bars_per_day", 1.0)) or 1.0
    atr_m1 = int(p.get("atr_base_win", 120)) - 1
    sql = """
    WITH b AS (
      SELECT ts_code, time, open, high, low, close, amount,
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn
      FROM bars
    ), f1 AS (
      SELECT ts_code, time, open, close, rn, amount,
             (high - low) / NULLIF(close, 0.0) AS tr1,
             avg(close) OVER (PARTITION BY ts_code ORDER BY rn
                              ROWS BETWEEN {ma_m1} PRECEDING AND CURRENT ROW) AS ma_t,
             close / lag(close, {rw}) OVER (PARTITION BY ts_code ORDER BY rn) - 1.0 AS ret5,
             count(*) OVER (PARTITION BY ts_code) AS n_bars,
             avg(amount) OVER (PARTITION BY ts_code ORDER BY rn
                                    ROWS BETWEEN {qv_m1} PRECEDING AND CURRENT ROW) * {bpd} AS qv20
      FROM b
    ), f2 AS (
      SELECT ts_code, time, open, close, rn, amount, ma_t, ret5, n_bars, qv20,
             avg(tr1) OVER (PARTITION BY ts_code ORDER BY rn
                            ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS atr20,
             avg(tr1) OVER (PARTITION BY ts_code ORDER BY rn
                            ROWS BETWEEN {atr_m1} PRECEDING AND CURRENT ROW) AS atr_base
      FROM f1
    ), g AS (
      SELECT ts_code, time, open, close, rn, amount, qv20, atr20, atr_base, ma_t, ret5, n_bars,
             CASE WHEN ret5 >= {thr} AND close < ma_t AND qv20 >= {min_qv} AND rn >= {min_bars} THEN 1 ELSE 0 END AS trig
      FROM f2
      WHERE ma_t IS NOT NULL AND ret5 IS NOT NULL AND qv20 IS NOT NULL
    ), ent AS (
      SELECT g.ts_code, g.rn AS ev_rn, g.ret5 AS ev_ret5,
             n.open AS entry_px, n.atr20 AS entry_atr,
             row_number() OVER (PARTITION BY CAST(g.time AS DATE) ORDER BY g.ret5 DESC, g.ts_code) AS day_rank
      FROM g JOIN g AS n ON n.ts_code = g.ts_code AND n.rn = g.rn + 1
      WHERE g.trig = 1
    ), ent2 AS (
      SELECT ts_code, ev_rn, ev_ret5, entry_px, entry_atr
      FROM ent WHERE day_rank <= {max_per_day}
    ), path AS (
      SELECT e.ts_code, e.ev_rn, e.entry_px, e.entry_atr, p.rn, p.close
      FROM ent2 e JOIN g p ON p.ts_code = e.ts_code AND p.rn BETWEEN e.ev_rn + 1 AND e.ev_rn + {hold}
    ), ex AS (
      SELECT ts_code, ev_rn, min(rn) AS exit_rn
      FROM path
      WHERE ({tp} > 0 AND close <= entry_px * (1.0 - {tp}))
         OR ({sl_atr} <= 0 AND {sl} > 0 AND close >= entry_px * (1.0 + {sl}))
         OR ({sl_atr} > 0 AND close >= entry_px * (1.0 + {sl_atr} * coalesce(entry_atr, 0.0)))
      GROUP BY ts_code, ev_rn
    ), span AS (
      SELECT e.ts_code, e.ev_rn, e.ev_ret5,
             least(coalesce(x.exit_rn, e.ev_rn + {hold}), e.ev_rn + {hold}) AS end_rn
      FROM ent2 e LEFT JOIN ex x ON x.ts_code = e.ts_code AND x.ev_rn = e.ev_rn
    ), cover AS (
      SELECT s.ts_code, p.rn, max(s.ev_ret5) AS ev_ret5
      FROM span s JOIN g p ON p.ts_code = s.ts_code AND p.rn >= s.ev_rn AND p.rn < s.end_rn
      GROUP BY s.ts_code, p.rn
    )
    SELECT g.ts_code, g.time,
           CAST(CASE WHEN g.time >= TIMESTAMP '{start}' AND c.rn IS NOT NULL THEN -1 ELSE 0 END AS INTEGER) AS signal,
           CASE WHEN {vol_scale} > 0 AND c.rn IS NOT NULL
                THEN {frac} * least(greatest(g.atr_base / NULLIF(g.atr20, 0.0), {vol_clip}), {vol_cap})
                ELSE {frac} END AS frac,
           -coalesce(c.ev_ret5, 0.0) AS prio,
           CASE WHEN {lev_hi} > 1.0 AND g.qv20 >= {lev_hi_qv} THEN {lev_hi} ELSE {lev} END AS leverage
    FROM g LEFT JOIN cover c ON c.ts_code = g.ts_code AND c.rn = g.rn
    ORDER BY g.time, g.ts_code
    """.format(ma_m1=ma - 1, rw=rw, thr=thr, hold=hold, tp=tp, sl=sl,
               sl_atr=sl_atr, min_qv=min_qv, min_bars=min_bars, max_per_day=max_per_day,
               vol_scale=vol_scale, vol_clip=vol_clip, vol_cap=vol_cap,
               qv_m1=qv_m1, atr_m1=atr_m1, bpd=bpd,
               lev_hi=lev_hi, lev_hi_qv=lev_hi_qv,
               start=start, frac=frac, lev=lev)
    return sql


def signals(ctx):
    return ctx.sql_signal(_signal_sql(CONFIG["params"]))
