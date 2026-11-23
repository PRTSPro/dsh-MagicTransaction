# -*- coding: utf-8 -*-
r"""crypto_trend_daily_v2.py — 加密永续「日线趋势跟踪」定稿版（2026-10-22）

= `apps/strategy/examples/crypto/crypto_trend_daily.py`（基线 v1）**+ 三处已验证改动**：

  1. **权重曲率 score_pow = 1.3**（本版核心）
     `w_i = |score_i|^1.3 / SUM|score_j|^1.3` —— 让"三窗口全同向"的标的拿更多权重，
     **持仓只数不变**（这是它相对"缩池"的关键差别）。
     实测（W1 20240201–20261018，990 天，100k USD，空头 1.5x 固定）：

       p=1.0（v1 线性）  +445.30% / 夏普 1.5381 / MDD 29.88%
       p=1.1             +458.97% / 1.5444 / 30.00%
       p=1.2             +534.47% / 1.6006 / 30.23%
       p=1.25            +539.99% / 1.6027 / 30.47%
       **p=1.3（本版）    +545.37% / 夏普 1.6044 / MDD 30.74%**  <- 夏普峰值
       p=1.4             +532.73% / 1.5798 / 33.69%   <- 凹陷，见下
       p=1.5             +541.14% / 1.5806 / 34.26%
       p=1.6             +549.09% / 1.5811 / 34.72%
       p=1.7             +557.33% / 1.5817 / 35.08%

     !! **p 曲线非单调**（1.4 处有凹陷），说明 p 与成交路径之间有离散耦合
     （score 取 +/-1/2/3，取幂后与引擎的 least(...,1.0) 截断、强平阈值交互）。
     => **1.3 相对 1.5 的夏普 +0.024 可能是单窗口噪声，未做 W2/W3 验证，不要当稳定优势。**
     稳健的结论只有一条：**p 在 [1.2, 1.7] 区间全面优于 p=1.0**（收益 +90~160pp、夏普 +0.03~0.04）。

  2. **空头腿杠杆 short_lev = 1.5**（契约 v7 的 `leverage` 列）
     语义 = **名义敞口不变、只减少空头腿的保证金占用**（`frac = w/denom/short_lev`）。
     实测 p=1.0 时：空头 1.5x 把收益从 +395.58% 抬到 +445.30%（+49.7pp），夏普只掉 0.032。
     ⚠️ 这个效果**依赖仓位结构**：同一参数在 swAprio（空头是主力腿）上是 **−42.3pp**。
  3. 其余（top_n=20 / windows 15,20,25,30,35 / vol_target 0.30 / gate_ma 100 / gate_cut 0.5 /
     frac_mode runsum / 多空同窗）**与 v1 逐字相同**。

## 已证伪、不要再试的方向（同批实测）
  · 缩池 top_n=5 ⇒ +395%→−2.6%（崩）；top_n=10 ⇒ MDD 43.54%
  · 池 20 但只交易信号最强 K 只 ⇒ K=5 也是 −1.72%（**崩的原因是持仓只数，不是选谁**）
  · 全局杠杆 / 多头杠杆 ⇒ MDD 非线性放大（1.5x 就 39.59%）+ 强平 3→11→26
  · 月度削峰（reduce_all）⇒ MDD 只降 1pp，收益掉 88pp
  · 降 vol_target 压 MDD ⇒ 与权重曲率非线性耦合，MDD 非单调（0.25 是局部最优 27.09%）

## 未过线（照实）
  MDD 34.26% > 判据线 20.41%。本版是"收益/夏普最优"，不是"风险最优"。
  要压 MDD 需另加机制（回撤闸门 / 两腿再平衡），不是在 p 上继续调。

口径：日线 crypto:1d、100k USD、funding=live（逐笔真实费率）、开仓 taker 5bp / 平仓 maker 2bp /
双边滑点 5bp、fill=next_open、无止损无止盈（出场只由信号翻转驱动）。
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
    "name": "crypto_trend_daily_v2",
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
        "frac_mode": "runsum",
        "lev": 1.0,
        # 引擎原生仓位口径（frac_mode=flat 或 frac 未透传时生效）：
        "size_fraction": 0.05,   # 每笔保证金 = 可用现金 x 该值
        "max_positions": 50,     # 槽位上限
        # ===== 分腿杠杆（契约 v7 的 leverage 列，DEF-20261022-03 ②）=====
        # 语义与全局 --leverage 一致：**名义敞口不变**，杠杆只减少该腿的保证金占用
        # （frac 除以该腿 lev）⇒ 同一笔钱能同时持更多标的，但强平距离变近。
        # ===== 集中度（不改持仓数，只改权重曲率）2026-10-22 =====
        # w_i = |score_i|^p / Σ|score_j|^p 。p=1 与基线逐位相同；p>1 让**信号更强的标的**
        # 拿更大权重（集中度↑），但**持仓只数不变** —— 这是"提高集中度"唯一没被证伪的方向：
        #   · 缩池 top_n=5      ⇒ 收益 395%→−2.6%（崩）
        #   · 池20 但只交易最强K ⇒ K=5 也崩到 −1.7%（同样崩）
        # ⇒ 崩的原因不是"选谁"，是"持仓只数少"（分散化溢价）。
        "score_pow": 1.3,
        "long_lev": 1.0,
        "short_lev": 1.5,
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
           avg(amount) OVER (PARTITION BY ts_code ORDER BY time
                             ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS amt20,
           count(*)    OVER (PARTITION BY ts_code ORDER BY time
                             ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS age_bars,
           close / lag(close, 1) OVER w - 1.0 AS r1
    FROM bars
    WINDOW w AS (PARTITION BY ts_code ORDER BY time)
), s AS (
    SELECT *, (%s) / %d.0 AS score
    FROM b
    WHERE m%d IS NOT NULL
), rk AS (
    SELECT *,
           CASE WHEN age_bars >= %d AND amt20 > 0
                THEN row_number() OVER (PARTITION BY time ORDER BY amt20 DESC, ts_code)
           END AS liq_rk,
           -- 池**每 30 天重排一次**（相位与研究层同源：距 2019-09-08 的天数 %% 30 == 0）。
           -- 实测：每日重排把换手推到 97/年、同区间收益由 +126 pct 掉到 +23 pct ——
           -- 池成员稳定性本身就是这条策略的一部分（见 NOTES §4）。
           datediff('day', DATE '2019-09-08', CAST(time AS DATE)) %% 30 AS reb_phase
    FROM s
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
    SELECT time, avg(CASE WHEN in_pool = 1 THEN score * r1 END) AS pr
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
    SELECT p.ts_code, p.time, p.score, p.in_pool, c.scale,
           (CASE WHEN p.score > 0 AND coalesce(bt.bull, TRUE) = FALSE THEN %s ELSE 1.0 END) AS gf,
           -- 🔴 分母用**未缩放**的 |score| 求和 ⇒ 闸门降的是**总敞口**，不是把剩下的腿重新归一化。
           --    2026-10-16 实测：若分母也乘 gate_cut，多头清零时空头会被放大到满仓（相当于加倍做空），
           --    把引擎读数从 +74.7pct（无闸门）打到 +24.8pct —— 与研究层「降总敞口」的口径相反。
           sum(__WP_EXPR__) FILTER (WHERE p.in_pool = 1) OVER (PARTITION BY p.time) AS denom
    FROM pk p JOIN sc c USING (time) LEFT JOIN btc bt USING (time)
), tgt AS (
    SELECT ts_code, time, score, in_pool, gf,
           CASE WHEN in_pool = 1 AND score <> 0 AND denom > 0
                THEN __WP_EXPR_BARE__ / denom * scale ELSE 0.0 END AS w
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
    SELECT ts_code, time, w, gf, in_pool, score, expo_prev,
           sum(w) OVER (PARTITION BY time ORDER BY ts_code
                        ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS w_before
    FROM tgt JOIN pe USING (time)
)
SELECT f.ts_code, f.time,
       CAST(CASE WHEN f.in_pool = 1 AND f.score <> 0 THEN sign(f.score) ELSE 0 END AS INTEGER) AS signal,
       CASE WHEN f.in_pool = 1 AND f.score <> 0 THEN
            least(f.w * f.gf / (%s) / (CASE WHEN f.score > 0 THEN %s ELSE %s END), 1.0)
            ELSE 0.0 END AS %s,
       CASE WHEN f.score > 0 THEN %s ELSE %s END AS leverage
FROM f
ORDER BY f.ts_code, f.time
""" % (mom_cols, sgn_sum, n, wins[-1], int(p["min_age_bars"]), int(p["top_n"]),
       float(p["vol_target"]), int(p["vol_win"]), float(p["vol_cap"]),
       int(p["gate_ma"]) - 1, float(p["gate_cut"]),
       denom_expr,
       float(p.get("long_lev", 1.0)), float(p.get("short_lev", 1.0)), frac_col,
       float(p.get("long_lev", 1.0)), float(p.get("short_lev", 1.0)))

    _pw = float(p.get("score_pow", 1.0) or 1.0)
    if abs(_pw - 1.0) < 1e-12:
        _sql = (_sql.replace("__WP_EXPR__", "abs(p.score)")
                    .replace("__WP_EXPR_BARE__", "abs(score)"))
    else:
        _sql = (_sql.replace("__WP_EXPR__", "pow(abs(p.score), %.6f)" % _pw)
                    .replace("__WP_EXPR_BARE__", "pow(abs(score), %.6f)" % _pw))
    return _sql


def signals(ctx):
    """目标方向 + 逐笔仓位（frac = 保证金占可用现金比例）。"""
    return ctx.sql_signal(_signal_sql(CONFIG["params"]))


def manage(ctx):
    """无止损、无止盈、无时间止损 —— 出场只由信号翻转驱动。"""
    return None
