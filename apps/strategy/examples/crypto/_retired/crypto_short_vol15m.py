# -*- coding: utf-8 -*-
r"""加密永续 · 15m 只做空 + 波动率定杠杆（crypto_short_vol15m，2026-10-15）。

需求（老板原话）：专门做空 / 15min 频率 / 杠杆倍率依据波动率 / 只做流通性最好、市值较大的币种。

## 一、研究先行：因子筛选结论（决定本策略为什么长这样）
脚本 工作区\加密做空策略_20261015\_factor_screen_15m.py（18 个候选因子 x 4 个持有期）
面板：12 只大币 x 15m x 2025-10-01~2026-10-15（43.5 万根）；IC = 逐时刻横截面 rank IC。

| 因子 | IC(1根) | IC(16根,4h) | IC(96根,24h) | 净/笔(24h,扣10bp) |
|:--|--:|--:|--:|--:|
| ret96（1 日动量） | -0.0220 | -0.0481 | -0.0324 | +11.5bp |
| ret1/ret4/ret16（短反转） | -0.040 | -0.031~-0.044 | -0.009~-0.026 | +3~5bp |
| md96（偏离 1 日均线） | -0.031 | -0.051 | -0.040 | +8.5bp |
| vol96（已实现波动） | -0.015 | -0.045 | -0.090 | +7.9bp |
| funding（资金费） | -0.002 | -0.008 | -0.020 | +9.2bp |
| 超涨后做空族（up_wick / qv_spike / range） | 约 0 | 约 0 | 约 0 | 约 0 |

三条落地含义：
1. 能站住的是「最强的继续跌」（空头动量），不是「涨多了回落」（反转）。
2. 成本是硬约束：1 根持有净收益约 -9.9bp（往返 10bp 全吃掉）；96 根才有正净收益。
   15min 频率的正确含义 = 每 15 分钟评估一次、持有约 1 天，不是 15 分钟进出一趟。
3. 15m 只有 12 只币有 1 年历史，样本有限，结论按弱证据对待。

## 二、策略定义（纯信号版，无 manage）
- 宇宙：12 只最大市值/最流动的 USDT 永续。
- 信号：x = 截面 z(ret96) + w_ma x 截面 z(偏离 96 根均线)；池内 rank <= top_n 且 x > min_score
  → 目标持空。
- 持有：固定 hold_bars 后平；同标的平仓后 cooldown 内不再进。
- 风控：硬止损 stop_atr_mult x ATR96；ATR96 = 入场前一根收盘的 96 根 close-to-close 绝对幅度均值。
- 杠杆/仓位（波动率定）：frac = min(max_frac, risk_budget / (stop_dist x leverage))。
  ATR 越大 ⇒ 止损距离越宽 ⇒ 仓位越小 ⇒ 波动率越大名义杠杆越低；每笔风险约等于 risk_budget x 权益。
  杠杆本身不产生 alpha：同名义敞口下 1x 与 5x 盈亏相同，杠杆只决定保证金占用与强平距离。

## 三、已知局限（读结论前必看）
1. 样本仅 1 年、12 只币高度同涨同跌（分散化有限）。
2. 窗口内 BTC 由约 12 万跌到约 8.6 万（-28%）⇒ 做空的方向暴露本身是正收益；
   本策略必须与「等权做空同池」基准比较才有意义。
3. 未建模：下单精度 step/tick/min_notional、维持保证金逐标的差异、部分减仓式强平、
   全仓/逐仓差异、滑点与下单量的关系。
4. 资金费按真实费率表结算；表未覆盖区间/缺标的 ⇒ 引擎 fail-closed 拒跑。
5. 无 manage ⇒ 仓位只在开仓那一刻确定。

## 四、参数（全部在 CONFIG.params，可用 --params 覆盖）
"""

CONFIG = {
    "name": "crypto_short_vol15m",
    "freq": "15min",
    "bars": "crypto:15m",
    "universe": [
        "crypto:BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,BNBUSDT,DOGEUSDT,ADAUSDT,"
        "LINKUSDT,AVAXUSDT,LTCUSDT,1000PEPEUSDT,SUIUSDT",
    ],
    "period": ["20250925", "20261015"],
    "funding": r"E:\A-data\工作区\加密做空策略_20261015\funding_12.parquet",
    # =========================================================================
    # 【实测结论 · 2026-10-15】2025-10-01 ~ 2026-10-14（378 天，UTC，12 只大币 15m）
    #   跑批：工作区/加密做空策略_20261015/_matrix2.py（含波动率定仓位；标准入口不含 frac）
    #   成本：开 taker 5bp / 平 maker_no_slip 或 taker 5bp / 滑点 5bp / 真实资金费表
    #
    #   配置                         总收益   年化   夏普   回撤   上半年  下半年   笔数  费率占本金
    #   hold96  / top2 / taker       -6.1%   +4.7%  0.10  -44%  +27.7%  -26.5%  2504   30.7%
    #   hold192 / top2 / taker       -0.7%   +8.5%  0.20  -37%  +16.6%  -14.9%  1161   13.7%
    #   hold288 / top2 / taker      +20.1%  +22.6%  0.72  -25%  +29.5%   -4.3%   554    7.2%
    #   hold288 / top2 / maker      +25.6%  +27.0%  0.86  -24%  +27.6%   -1.6%   554    5.2%
    #   hold288 / top1 / maker      +84.4%  +71.4%  1.44  -34% +109.0%  -11.9%   874   11.9%
    #   零成本上界（top2）          +34.9%  +33.9%  1.08  -23%  +31.8%   +2.4%   554      0
    #
    #   基准（同批交易日）：同池 12 只等权做空、日度再平衡、零成本 = +44.7%（夏普 0.88、回撤 -45%）
    #   ⇒ **最优配置跑不赢最简单的零成本基准**，且最近一季（2026Q3~）为负（top1: -26.7%）
    #   ⇒ 这段收益主要是**方向暴露**（窗口内 BTC -28%），不是择时 alpha。
    #
    #   ⚠️ 已知局限：样本仅 1 年（15m 只有这 12 只币有历史）、已扫约 35 组配置（多重检验未校正）、
    #      未建模 下单精度/逐标的维持保证金/部分强平/存活偏差；成本假设决定结论（零成本→实盘乐观档差 20pp）。
    #   暴露度（实测）：单仓名义/权益 中位 0.28~0.40、最大 0.61（5x 下保证金 5~8%）；
    #     即便有 ATR 止损仍发生 6~10 次强平 ⇒ 5x 下跳空跨止损是真实事件（已计入收益）。
    #   出场规则对照（2026-10-15 追加）：固定持有 288 根 +25.6% / 夏普 0.86 为最优；
    #     加止损 2xATR 降到 +6.2%、止损+止盈 1xATR 降到 -2.5% ⇒ 持有期本身就是最优出场。
    #     （止损/止盈/因子失效类出场在同一引擎上全部更差；见 NOTES §3.3）
    #     hold=96 档扫描：止损 5xATR 反而最好（+10.8% vs 2xATR -2.1%）；加止盈一律为负。
    #   ⚠️ 参数取舍：本文件缺省仍是 hold_bars=96（研究上 hold288 明显更优，但"3 天持有"已偏离
    #      「15min 频率」的直觉口径）⇒ 想用研究最优档请显式传 --params（见 NOTES §3 与研究报告 §3）。
    # =========================================================================
    "params": {
        "mom_bars": 96,
        "ma_bars": 96,
        "top_n": 2,
        "min_score": 0.0,
        "w_ma": 1.0,
        "trade_start": "2025-10-01",
        "hold_bars": 96,
        "cooldown_bars": 96,
        "stop_atr_mult": 2.0,
        "tp_atr_mult": 0.0,       # 止盈（波动率口径）：名义回撤 >= tp x ATR96 即平；0 = 关闭
        "atr_bars": 96,
        "atr_mode": 1,            # 1 = 真实波幅 TR（high-low 含跳空）；0 = close-to-close 绝对幅度
        "leverage": 5.0,
        "risk_budget": 0.0030,
        "max_frac": 0.125,
        "base_frac": 0.0,
        "max_positions": 4,
        "bear_only": 0,
        "bear_ma_bars": 96,
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}



def signals(ctx):
    r"""做空信号（全 SQL；稀疏边沿 + 状态机 + 前向止损扫描）。

    为什么全 SQL：策略函数在受限命名空间执行（白名单 builtins，无 __import__），
    碰 pandas 对象会触发懒加载导致 KeyError；43 万根 bar 上矢量 SQL 也快两个数量级。

    防前视：入场依据只用 lag/rolling（向后看）；止损扫描读未来 bar 的 high 仅用于
    决定在哪一根发平仓决策，成交价一律由引擎按下一根开盘撮合（next_open）。
    出场行刻意标 0（而非保持 -1）：同刻两行不同目标时行序会决定谁先执行，单行更确定。
    """
    p = CONFIG["params"]
    mom = int(p["mom_bars"]); ma = int(p["ma_bars"]); topn = int(p["top_n"])
    hold = int(p["hold_bars"]); cool = int(p["cooldown_bars"])
    atr_b = int(p["atr_bars"]); stop_mult = float(p["stop_atr_mult"])
    lev = float(p["leverage"]); risk = float(p["risk_budget"])
    max_frac = float(p["max_frac"]); base_frac = float(p["base_frac"])
    tp_mult = float(p["tp_atr_mult"])
    atr_mode = int(p["atr_mode"])
    start = str(p["trade_start"]); w_ma = float(p["w_ma"])
    min_score = float(p["min_score"]); bear_only = int(p["bear_only"])
    if mom < 2 or ma < 2 or atr_b < 2:
        raise ValueError("窗口须 >=2：mom=%d ma=%d atr=%d" % (mom, ma, atr_b))
    if topn < 1 or hold < 1 or cool < 0:
        raise ValueError("top_n/hold_bars 须 >=1、cooldown >=0")
    if not (0.0 < risk < 0.5):
        raise ValueError("risk_budget 须在 (0,0.5)：%r" % (risk,))
    if not (0.0 < max_frac <= 1.0):
        raise ValueError("max_frac 须在 (0,1]：%r" % (max_frac,))
    if not (1.0 <= lev <= 125.0):
        raise ValueError("leverage 须在 [1,125]：%r" % (lev,))
    if stop_mult < 0:
        raise ValueError("stop_atr_mult 须 >=0：%r" % (stop_mult,))
    if tp_mult < 0:
        raise ValueError("tp_atr_mult 须 >=0：%r" % (tp_mult,))

    # 出场条件（波动率口径）：止损 = 价格上行越 2*ATR96；止盈 = 价格下行越 tp*ATR96。
    # 用真实波幅 atr96（比率）而非绝对价 —— 同一套阈值适配所有价位。
    conds = []
    if stop_mult > 0:
        conds.append("b2.next_hi >= e2.lc * (1.0 + %s * e2.atr96)" % stop_mult)
    if tp_mult > 0:
        conds.append("e2.lc - b2.next_lo >= %s * e2.atr96" % tp_mult)
    right_cond = " OR ".join(conds) if conds else "FALSE"
    sql = r"""
    WITH base AS (
      SELECT ts_code, time, high, low, close,
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS brn
      FROM bars
    ), rnum AS (
      SELECT ts_code, time, brn AS rn FROM base
    ), b0 AS (
      SELECT ts_code, time, high, close,
             close - lag(close, 1) OVER (PARTITION BY ts_code ORDER BY time) AS d1,
             greatest(high - low,
                      abs(high - lag(close, 1) OVER (PARTITION BY ts_code ORDER BY time)),
                      abs(low  - lag(close, 1) OVER (PARTITION BY ts_code ORDER BY time))) AS tr,
             close / nullif(lag(close, @@MOM@@) OVER (PARTITION BY ts_code ORDER BY time), 0) - 1.0 AS rmom,
             close / nullif(avg(close) OVER (PARTITION BY ts_code ORDER BY time
                          ROWS BETWEEN @@MA1@@ PRECEDING AND CURRENT ROW), 0) - 1.0 AS devm,
             lag(close, 1) OVER (PARTITION BY ts_code ORDER BY time) AS lc
      FROM base
    ), dd AS (
      SELECT ts_code, time, high, close, rmom, devm, lc,
             avg(CASE WHEN @@ATRMODE@@ = 1 THEN tr ELSE abs(d1) END)
               OVER (PARTITION BY ts_code ORDER BY time
                     ROWS BETWEEN @@ATR1@@ PRECEDING AND CURRENT ROW) AS atr96
      FROM b0
    ), st AS (
      SELECT ts_code, time, high, close, rmom, devm, atr96, lc,
             (rmom - avg(rmom) OVER (PARTITION BY time)) /
               nullif(stddev_pop(rmom) OVER (PARTITION BY time), 0) AS zr,
             (devm - avg(devm) OVER (PARTITION BY time)) /
               nullif(stddev_pop(devm) OVER (PARTITION BY time), 0) AS zd
      FROM dd
    ), sc AS (
      SELECT *, (coalesce(zr, 0) + @@WMA@@ * coalesce(zd, 0)) AS x
      FROM st WHERE zr IS NOT NULL
    ), ent AS (
      SELECT ts_code, time, x, atr96, lc, rank() OVER (PARTITION BY time ORDER BY x DESC) AS rkx
      FROM sc WHERE x > @@MINS@@ AND zr > 0
    ), j AS (
      SELECT r.ts_code, r.time, r.rn, e.x, e.rkx, e.atr96, e.lc,
             CASE WHEN e.x IS NOT NULL AND e.rkx <= @@TOPN@@ THEN 1 END AS raw
      FROM rnum r LEFT JOIN ent e USING (ts_code, time)
    ), wid AS (
      SELECT ts_code, time, rn, x, rkx, atr96, lc, raw,
             count(raw) OVER (PARTITION BY ts_code ORDER BY time
                              ROWS BETWEEN @@HOLD1@@ PRECEDING AND 1 PRECEDING) AS prev_raw
      FROM j
    ), take AS (
      SELECT ts_code, time, rn, x, rkx, atr96, lc
      FROM wid WHERE raw = 1 AND coalesce(prev_raw, 0) = 0
    ), ex AS (
      SELECT ts_code, t0, te, atr96, lc_0 AS lc0, rkx0 AS rkx FROM (
        SELECT ts_code, t0, te, atr96, lc_0, rkx0,
               row_number() OVER (PARTITION BY ts_code, t0) AS _k
        FROM (
          SELECT e2.ts_code, e2.time AS t0, e2.lc AS lc_0, e2.atr96, e2.rkx AS rkx0,
                 coalesce(min(CASE WHEN @@RIGHTCOND@@ THEN b2.next_t END), max(b2.next_t)) AS te
          FROM take e2
          JOIN LATERAL (
            SELECT b3.time AS next_t, b3.high AS next_hi, b3.low AS next_lo
            FROM base b3
            WHERE b3.ts_code = e2.ts_code AND b3.time > e2.time
            ORDER BY b3.time LIMIT @@HOLD@@
          ) b2 ON TRUE
          GROUP BY e2.ts_code, e2.time, e2.lc, e2.atr96, e2.rkx
        ) g
      ) z WHERE _k = 1
    ), ps AS (
      SELECT ts_code, t0, te, atr96, lc0, rkx FROM ex
    ), rows2 AS (
      SELECT ts_code, t0 AS time, -1 AS gt, rkx, atr96, lc0 FROM ps
      UNION ALL
      SELECT ts_code, te AS time, 0 AS gt, NULL, NULL, NULL FROM ps WHERE te IS NOT NULL
    ), agg AS (
      SELECT ts_code, time, max(gt) AS gt, max(rkx) AS rkx, max(atr96) AS atr96, max(lc0) AS lc0
      FROM rows2 GROUP BY ts_code, time
    ), mk AS (
      SELECT ts_code, time, gt, rkx, atr96, lc0,
             abs(gt - coalesce(lag(gt) OVER (PARTITION BY ts_code ORDER BY time), 0)) >= 1 AS edge
      FROM agg
    ), sz AS (
      SELECT *, least(@@MAXFRAC@@, greatest(0.0, @@RISK@@ / nullif(
                 @@LEV@@ * (CASE WHEN @@STOPM@@ > 0 THEN @@STOPM@@ * atr96 / nullif(lc0, 0)
                                 ELSE 9.99 END), 0))) AS _f
      FROM mk
    ), res AS (
      SELECT ts_code, time,
             CASE WHEN edge THEN gt ELSE 0 END AS signal,
             CASE WHEN edge AND gt = -1 THEN 1 END AS qty,
             CASE WHEN edge AND gt = -1 THEN rkx END AS prio,
             CASE WHEN edge AND gt = -1 THEN _f END AS frac
      FROM sz
      UNION ALL
      SELECT ts_code, min(time), 0, NULL, NULL, NULL FROM bars GROUP BY ts_code
    )
    SELECT ts_code, time,
           max(signal) AS signal, max(qty) AS qty, max(prio) AS prio,
           CASE WHEN max(signal) = -1 THEN max(frac) END AS frac
    FROM res
    WHERE time >= TIMESTAMP '@@START@@'
    GROUP BY ts_code, time
    ORDER BY ts_code, time
    """
    subs = {
        "@@MOM@@": mom, "@@MA1@@": ma - 1, "@@ATR1@@": atr_b - 1, "@@WMA@@": w_ma,
        "@@MINS@@": min_score, "@@TOPN@@": topn,
        "@@HOLD@@": hold, "@@HOLD1@@": hold,
        "@@STOPM@@": stop_mult,
        "@@RIGHTCOND@@": right_cond, "@@ATRMODE@@": atr_mode,
        "@@MAXFRAC@@": max_frac, "@@RISK@@": risk, "@@LEV@@": lev,
        "@@START@@": start,
    }
    for k, v in subs.items():
        sql = sql.replace(k, str(v))
    return ctx.sql_signal(sql)
