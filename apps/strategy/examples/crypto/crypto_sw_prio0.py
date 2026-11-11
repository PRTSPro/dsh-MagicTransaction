# -*- coding: utf-8 -*-
r"""crypto_trend_daily.py — 加密永续「日线趋势跟踪」策略（多空双向 · 波动率目标仓位）

研发 2026-10-16 · 生产模式。研究记录：工作区\加密趋势跟踪_20261016\（scan1~scan7 + NOTES）。

一句话：**在每个 UTC 日按流动性取前 N 只永续，用多窗口时间序列动量投票决定做多/做空，
按组合已实现波动率缩放总敞口，日频调仓、无止损。**

设计要点（全部有实测依据，见 NOTES）：
  1. **日线**（crypto:1d）：1d 是本库唯一跨 regime 的周期（2019-09-08 起 2596 天）；
     1h 只有 745 天、15m 只有 381 天 ⇒ 不足以承载趋势跟踪。
  2. **多空双向**：单做空在 1m~5m 已被独立证伪（见 examples\crypto\README），
     但**日线级别**的时序动量空头腿在熊市段提供保护（实测 2022 年 ls 版 +3.0% vs
     long-only −47.7% vs BTC −65.2%）。
  3. **多窗口投票**：单窗口 sign 的参数面是**锯齿**（L=20 夏普 0.414 vs L=25 0.718），
     5 窗口投票把它摊平（L 从 15 到 40 全在 0.63~0.93）。
  4. **波动率目标**：组合已实现波动率缩放到目标（缺省 0.30 年化，上限 3x）——
     实测把夏普从 0.64 抬到 0.81、回撤从 −54.6% 压到 −37.6%。
  5. **无止损/无止盈**：与 crypto_short_vol15m 同结论 —— 止损止盈砍掉右尾。

风险口径：
  · 信号 = 目标方向（加密域：buy=持多 / sell=持空），引擎自管状态机
  · 无止损；仓位由 frac 逐笔给出（vol target），杠杆 lev=1
  · 出场仅由信号翻转驱动（趋势反转 ⇒ 目标反向）
"""

# 🔴 宇宙 = **全库**（`crypto:ALL`），不是手写清单 —— 这是**设计口径的一部分**，不是省事。
#    为什么（2026-10-16 开发模式实测，NOTES §20）：策略 SQL 的选池是
#    `row_number() OVER (PARTITION BY time ORDER BY amt20 DESC)` ⇒ **前 top_n 名**，
#    而排名的分母 = **数据宇宙**（引擎只物化 `universe` 声明的码）。
#    · 原先用手写 175 只清单 ⇒ 重排日「前 20 名」在这 175 只里取，
#      实测**入选 170/175**（清单里每一只都排得进前 20）⇒ 引擎实际持 50 只（槽位上限）、
#      敞口 0.37x（设计 1x）⇒ 引擎读数与研究层（全库 528 只里取前 50）**不同分母、不可比**；
#    · 改全库后两个分母一致。研究结论与引擎读数的比较自此成立。
#    ⚠️ 手写清单**不是**投资判断，只是当年的数据可用性筛选（见 DEF-20261016-06：那时
#    `crypto:ALL` 因非 ASCII 符号让 universe 整串失配、跑不了；该缺陷已修）。
UNIVERSE = "crypto:ALL"

CONFIG = {
    "name": "crypto_sw_prio0",
    "market": "crypto",
    "freq": "day",
    "bars": "crypto:1d",
    "universe": [UNIVERSE],
    "period": ["20190912", "20261015"],
    "funding": "live",          # 引擎逐笔按库内真实费率结算
    "params": {
        # 池：按 20 日滚动均成交额取前 top_n，且库内 bar 数 >= min_age_bars
        # 🔴 2026-10-17 定稿（开发模式，NOTES §25）：**top_n=20**。
        #    ⚠️ 曾按"研究层扫描"改成 50 —— **那次对照被污染**：研究层的 W 是**横截面归一化**
        #    （把 |score| 摊到**全部 50 只**），池越大 ⇒ 单只权重越小 ⇒ 它"测出来"50 更好；
        #    而引擎不做横截面归一化（每只独立按 frac 建仓、只在信号为正时开仓）⇒ 两者语义不同。
        #    同码集（522 只）引擎实测（2023-11-01~2026-10-15，同成本同真实资金费）：
        #      top_n=20 VT30：+462.5% / 年化vol 44.5% / **夏普 1.528** / MDD −21.6% / 拒单 254
        #      top_n=50 VT30：+82.1%  / 年化vol 29.1% / 夏普 0.842 / MDD −29.0% / 拒单 746
        #    ⇒ 引擎里 **20 完胜 50**（收益 5.6 倍、夏普 +0.69、MDD 小 7.4pct）。缺省回到 20。
        "top_n": 20,
        "min_age_bars": 90,
        # 信号：多窗口时间序列动量投票（逗号分隔）
        "windows": "15,20,25,30,35",
        # 波动率目标
        "vol_target": 0.30,
        "vol_win": 30,
        "vol_cap": 3.0,
        # 市场闸门：BTC 在其 MA(gate_ma) 之下时，做多 score 乘 gate_cut（空头不动）
        # 实测（NOTES §12）：夏普 0.800→1.032（基准窗口）、全期 1.059→1.086；gate_cut=1.0 等于关闭
        # 实测（NOTES §14）：MA100 在**三个窗口一致优于** MA200 ——
        #   全期夏普 1.131 vs 1.077（MDD −28.3% vs −35.7%）；
        #   2023-11 起 1.101 vs 0.912；2025-01 起 1.021 vs 0.994 ⇒ 默认取 MA100。
        "gate_ma": 100,
        # 市场闸门作用在**仓位**（frac）而非方向：引擎的 signal 是目标方向、不做横截面归一化，
        # 把多头 score 清零 ⇒ 空头变满仓单边做空（实测 +74.7pct 掉到 +23.9pct）。
        # 🔴 历史：DEF-20261016-07 修好（frac 在 merge 环节不再被丢）之前，0.5 在引擎里
        #    **读数逐位不变**（那时只有信号型能表达，故缺省曾取 0.0）；修好后 frac 生效，
        #    2026-10-16 起缺省回到 **0.5**（研究层 0.5 优于 0.0）。
        "gate_cut": 0.5,
        # 仓位口径：逐笔 frac 的**分母**怎么写（引擎按可用现金逐笔建仓，见 _signal_sql 注释）
        #   runsum   —— 抵消逐笔现金衰减 ⇒ Σfrac = Σ|w|（= 设计目标敞口），2026-10-16 缺省
        #   one      —— 不打折也不放大（对照；实测敞口只有设计的 ~1/3）
        #   amplified—— 历史口径 1/(1-前日已投敞口)，保留供对拍（这是"想用满现金"，
        #               已被证伪：实际敞口 0.44x，且不是设计意图）
        #   flat     —— 丢掉 frac 交给全局 size_fraction（对照）
        # ── 空头独立信号窗口（2026-10-22，缺省 = 基线行为）──
        #    short_windows 缺省与 windows 相同 ⇒ score_short ≡ score_long ⇒ 逐位复现基线。
        #    short_priority: 0 = 多头优先（= 基线冲突规则）| 1 = 空头优先。
        "short_windows": "5,10,15",
        "short_priority": 0,
        "short_scale": 1.0,
        "long_scale": 1.0,
        # 真杠杆（pipeline 读 CONFIG.params.leverage → 引擎 --leverage；与上面 frac 分母的 lev 是两回事）
        "leverage": 1.0,
        # 2026-10-23：预热前伸（消掉 bars 从 --start 物化造成的空转）+ 排除已知缺口标的
        "bars_warmup_bars": 260,
        "exclude_symbols": ["JUPUSDT"],
        "frac_mode": "runsum",
        "lev": 1.0,
        # 引擎原生仓位口径（frac_mode=flat 或 frac 未透传时生效）：
        "size_fraction": 0.05,   # 每笔保证金 = 可用现金 x 该值
        "max_positions": 50,     # 槽位上限
    },
}

REQUIRES = {
    "fields": [],
    "warmup_bars": 210,   # MA200 闸门需要 200 根预热
}


def _signal_sql(p):
    """返回信号 SQL：ts_code, time, signal, frac。

    时序（全部**只用当日及以前**）：
      · m<L>   = close/lag(close,L) - 1          —— 向后窗口
      · amt20  = 20 日均成交额（ROWS 19 PRECEDING..CURRENT）
      · liq_rk = 当日 amt20 降序名次 ⇒ 前 top_n 入池
      · port   = 池内 (score x 当日收益) 的均值（= 等权未缩放组合收益）
      · scale  = min(vt / (stddev(port) over 前 vol_win 日 x sqrt(365)), cap)
                 —— ROWS BETWEEN vol_win PRECEDING AND 1 PRECEDING **不含当日** ⇒ 无前视
      · W_i    = score_i / sum|score_j| x scale  （总名义 = scale x 100%）
      · frac_i = |W_i| / lev                     （保证金占可用现金比例）
      · frac_mode = runsum（缺省，抵消逐笔现金衰减）| one（不打折也不放大）| amplified（历史对拍）
    """
    wins = [int(x) for x in str(p["windows"]).split(",") if x.strip()]
    mom_cols = ",\n".join(
        "           close / lag(close, %d) OVER w - 1.0 AS m%d" % (w, w) for w in wins)
    sgn_sum = " + ".join("sign(m%d)" % w for w in wins)
    n = len(wins)
    # ── 空头独立窗口 ──
    _sw = str(p.get("short_windows", "") or "").strip()
    swins = [int(x) for x in _sw.split(",") if x.strip()] if _sw else list(wins)
    short_mom_cols = ",\n".join(
        "           close / lag(close, %d) OVER w - 1.0 AS s%d" % (w, w) for w in swins)
    short_sgn_sum = " + ".join("sign(s%d)" % w for w in swins)
    n_short = len(swins)
    _prio = int(p.get("short_priority", 0))
    dir_expr = ("CASE WHEN score_short < 0 THEN -1 WHEN score_long > 0 THEN 1 ELSE 0 END"
                if _prio else
                "CASE WHEN score_long > 0 THEN 1 WHEN score_short < 0 THEN -1 ELSE 0 END")
    mode = str(p.get("frac_mode", "one"))
    frac_col = "__unused" if mode == "flat" else "frac"
    # ⚠️ 不能在 SQL 里写 '%s' 再比字符串 —— 本模板用 printf 风格 %，SQL 里已有 `%% 30`
    #    （取模），两者混用会让 Python 把 `%s` 之后的 `v`(one 的 v) 当成格式码。
    #    故分母表达式**在 Python 侧拼好**再替换。
    if mode == "amplified":
        denom_expr = "greatest(1.0 - f.expo_prev, 0.20)"
    elif mode == "one":
        denom_expr = "1.0"
    else:                       # runsum / voltarget（缺省）：抵消逐笔现金衰减
        denom_expr = "greatest(1.0 - coalesce(f.w_before, 0.0), 0.05)"
    _sql = """
WITH b AS (
    SELECT ts_code, time, close, amount,
%s,
%s,
           avg(amount) OVER (PARTITION BY ts_code ORDER BY time
                             ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS amt20,
           count(*)    OVER (PARTITION BY ts_code ORDER BY time
                             ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS age_bars,
           close / lag(close, 1) OVER w - 1.0 AS r1
    FROM bars
    WINDOW w AS (PARTITION BY ts_code ORDER BY time)
 ), s AS (
    SELECT *, (%s) / %d.0 AS score_long, (%s) / %d.0 AS score_short
    FROM b
    WHERE m%d IS NOT NULL AND s%d IS NOT NULL
), s2 AS (
    SELECT *, __DIR_EXPR__ AS dir
    FROM s
), s3 AS (
    SELECT *, CASE WHEN dir = 1 THEN score_long WHEN dir = -1 THEN score_short END AS sc_used
    FROM s2
), rk AS (
    SELECT *,
           CASE WHEN age_bars >= %d AND amt20 > 0
                THEN row_number() OVER (PARTITION BY time ORDER BY amt20 DESC, ts_code)
           END AS liq_rk,
           -- 池**每 30 天重排一次**（相位与研究层同源：距 2019-09-08 的天数 %% 30 == 0）。
           -- 实测：每日重排把换手推到 97/年、同区间收益由 +126 pct 掉到 +23 pct ——
           -- 池成员稳定性本身就是这条策略的一部分（见 NOTES §4）。
           datediff('day', DATE '2019-09-08', CAST(time AS DATE)) %% 30 AS reb_phase
    FROM s3
), pk0 AS (
    -- 🔴 2026-10-16 修（开发模式；独立复审实测）：**重排日必须写 1/0 两个值**。
    --    原写法 `CASE ... THEN 1 ELSE NULL END` + `coalesce(last_value(...),0)` 只置 1、从不置 0
    --    ⇒ `in_pool` **单调累积**：标的掉出前 20 名后永久留池。实测只数从 1（2019-10）单调涨到
    --    **170（2026-10）**，而设计是"当时前 20 名" ⇒ 槽位被历史成员占满（拒单 1152 条
    --    「仓位已满」）、敞口只剩设计 0.37x、夏普被拖到 0.744（研究层同配置 1.040）。
    --    改法：重排日显式写 **1（选中）/ 0（未选中）**，非重排日 NULL ⇒ IGNORE NULLS 向前填充
    --    带的是"最近一次重排日的完整选择集合"，掉出者拿到 0。
    SELECT *, CASE WHEN reb_phase = 0
                   THEN CASE WHEN liq_rk <= %d THEN 1 ELSE 0 END
              END AS reb_pick
    FROM rk
), pk AS (
    -- 其余日子沿用最近一次重排日的选择（IGNORE NULLS 向前填充）
    SELECT *, coalesce(last_value(reb_pick IGNORE NULLS)
                       OVER (PARTITION BY ts_code ORDER BY time), 0) AS in_pool
    FROM pk0
), port AS (
    SELECT time, avg(CASE WHEN in_pool = 1 THEN coalesce(sc_used, 0.0) * r1 END) AS pr
    FROM pk GROUP BY time
), sc AS (
    SELECT time,
           coalesce(least(%s / nullif(
               stddev_samp(pr) OVER (ORDER BY time
                   ROWS BETWEEN %d PRECEDING AND 1 PRECEDING) * sqrt(365.0)
           , 0.0), %s), 1.0) AS scale
    FROM port
), btc AS (
    -- 市场闸门：BTC 在其 MA(gate_ma) 之上 = 允许做多；之下 = **多头仓位**乘 gate_cut。
    -- 🔴 作用在**仓位**（frac）而非**方向**（signal）：引擎的 signal 是目标方向、不做横截面归一化，
    --    把多头 score 清零 ⇒ 空头变**满仓单边做空**（研究层是空头约半仓）⇒ 实测 +74.7pct 掉到 +23.9pct。
    -- 缺 BTC 数据时 coalesce 到 TRUE（不施加闸门，保持原行为）。
    SELECT time,
           close > avg(close) OVER (ORDER BY time
                       ROWS BETWEEN %d PRECEDING AND CURRENT ROW) AS bull
    FROM bars WHERE ts_code = 'BTCUSDT'
), w AS (
    SELECT p.ts_code, p.time, p.sc_used, p.dir, p.score_long, p.in_pool, c.scale,
           (CASE WHEN p.score_long > 0 AND coalesce(bt.bull, TRUE) = FALSE THEN %s ELSE 1.0 END)
             * __SHORT_SCALE__ * __LONG_SCALE__ AS gf,
           -- 🔴 分母用**未缩放**的 |score| 求和 ⇒ 闸门降的是**总敞口**，不是把剩下的腿重新归一化。
           --    2026-10-16 实测：若分母也乘 gate_cut，多头清零时空头会被放大到满仓（相当于加倍做空），
           --    把引擎读数从 +74.7pct（无闸门）打到 +24.8pct —— 与研究层「降总敞口」的口径相反。
           sum(abs(p.sc_used)) FILTER (WHERE p.in_pool = 1 AND p.dir <> 0)
             OVER (PARTITION BY p.time) AS denom
    FROM pk p JOIN sc c USING (time) LEFT JOIN btc bt USING (time)
), tgt AS (
    SELECT ts_code, time, sc_used, dir, in_pool, gf,
           CASE WHEN in_pool = 1 AND dir <> 0 AND denom > 0
                THEN abs(sc_used) / denom * scale ELSE 0.0 END AS w
    FROM w
), dly AS (
    SELECT time, sum(w) AS expo FROM tgt GROUP BY time
), pe AS (
    SELECT time, coalesce(lag(expo) OVER (ORDER BY time), 0.0) AS expo_prev FROM dly
), f AS (
    -- frac = 保证金占**可用现金**比例（引擎口径：名义 = frac x cash x lev，lev=1）。
    --
    -- 🔴 2026-10-16 修正（开发模式，NOTES §20）：**必须抵消"可用现金"的乘性衰减**。
    --    引擎按 ts_code 顺序**逐笔**建仓，第 i 笔的 cash = 权益 x (1 - Σ_{j<i}|frac_j|)，
    --    所以"目标名义 = w x 权益"要求 frac_i = w_i / (1 - Σ_{j<i}|w_j|)。
    --    · 旧写法分母用 `1 - expo_prev`（上一日**已投**敞口）⇒ 意图是放大，
    --      但两个口径都对不上：实测实际持仓敞口只有 **0.44x**（设计 1x），
    --      而 NOTES §19 记的"4.46 倍"是**误读**（那是日均成交额/权益 = 换手强度，不是持仓杠杆）。
    --    · 恒等 1.0 ⇒ 强衰减，实测更糟（敞口 0.24x、年化 vol 20.3pct vs 设计 33pct）。
    --    · 本式用**同一次决策内的**运行和（execution order = ts_code，与引擎消费顺序一致）
    --      ⇒ 逐笔乘性衰减被逐笔抵消，Σfrac = Σ|w|（= 设计目标敞口）。
    --    `amplified` 保留为历史对拍口径；`one` 为"不打折也不放大"的对照。
    SELECT ts_code, time, w, gf, in_pool, dir, sc_used, expo_prev,
           sum(w) OVER (PARTITION BY time ORDER BY ts_code
                        ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS w_before
    FROM tgt JOIN pe USING (time)
)
SELECT f.ts_code, f.time,
       CAST(CASE WHEN f.in_pool = 1 AND f.dir <> 0 THEN f.dir ELSE 0 END AS INTEGER) AS signal,
       CASE WHEN f.in_pool = 1 AND f.dir <> 0 THEN
            least(f.w * f.gf / (%s) / %s, 1.0)
            ELSE 0.0 END AS %s
FROM f
ORDER BY f.ts_code, f.time
""" % (mom_cols, short_mom_cols, sgn_sum, n, short_sgn_sum, n_short,
       wins[-1], swins[-1], int(p["min_age_bars"]), int(p["top_n"]),
       float(p["vol_target"]), int(p["vol_win"]), float(p["vol_cap"]),
       int(p["gate_ma"]) - 1, float(p["gate_cut"]),
       denom_expr, float(p["lev"]), frac_col)
    _sql = _sql.replace("__DIR_EXPR__", dir_expr)
    _ss = float(p.get("short_scale", 1.0))
    _ls = float(p.get("long_scale", 1.0))
    _sql = _sql.replace("__LONG_SCALE__",
                        "1.0" if abs(_ls - 1.0) < 1e-12 else f"(CASE WHEN p.dir > 0 THEN {_ls} ELSE 1.0 END)")
    _sql = _sql.replace("__SHORT_SCALE__",
                        "1.0" if abs(_ss - 1.0) < 1e-12 else f"(CASE WHEN p.dir < 0 THEN {_ss} ELSE 1.0 END)")
    assert "__" not in _sql.split("ORDER BY")[0], "占位符未替换"
    return _sql


def signals(ctx):
    """目标方向 + 逐笔仓位（frac = 保证金占可用现金比例）。"""
    return ctx.sql_signal(_signal_sql(CONFIG["params"]))


def manage(ctx):
    """无止损、无止盈、无时间止损 —— 出场只由信号翻转驱动。"""
    return None
