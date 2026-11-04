# -*- coding: utf-8 -*-
"""crypto_magic_r5.py —— Magic R5（**版本B = 四腿全部 3x**）· 正式注册策略文件。

> 注册依据：老板 2026-11-03 批准「选 B（3x，推荐）」；母任务 `REQ-20261103-10`。
> 口径正本 = `报告\\回测\\crypto_magic_r5\\NOTES.md`（逐腿依据 / 三线读数 / 成本 ±50% / 逐年 /
> 9 笔强平明细 / 三条已知局限 + panic·ub 未归一）。**改本文件前先读那份 NOTES。**
> 锚点 run（唯一读数真源）= `报告\\回测\\magicr5_candI\\20261104_000038_20240201-20261030_full`
> ⇒ 本文件必须能**逐位复现**该 run：+3142.54% / 夏普 2.7405（verdict 日口径，bar 口径 2.5720）/
> MDD −19.5691% / β中性α（同池）+138.72% / 成交 2207 / 拒单 554 / 保证金闸拒单 0 /
> 保证金峰值 76.56% / 强平 9 笔 −348,060。

## 出处（🔴 本文件**不是** `compose.py` 的产物）

结构来自 `crypto_magic_r4b.py`（compose 产物：四腿组合）**加**调度层四腿杠杆参数化
（`sh_lev`/`lb_lev`/`pn_lev`/`ub_lev`，研发期载体 = `工作区\\MagicR5研发_20261103\\候选\\候选I_全腿杠杆可调.py`），
再把版本B 的 frac / 杠杆**烘焙成本文件的 CONFIG 缺省值**（不再需要 `--params`）。
**SQL 主体逐字取自候选**（一字未改；含其历史注释里的 `budget=…` 旧预算标注 ——
名义请读下表，**不要按注释读**，那些 budget 是 R4b 时代的跨腿排序标签）。

## 腿间资金配置（版本B；保证金 frac = 每个持仓的保证金/权益；杠杆 = 交易所整数杠杆；名义 = frac × 杠杆）

| 腿 | 语义 | 保证金 frac | 杠杆 | 每笔名义 | 依据 |
|:--|:--|--:|:--:|--:|:--|
| sh    | 下跌后反弹做空（bear-rally-fade） | 6.18485%   | 3x | 18.5546% | 风险归一 `frac = (20.41% ÷ 5.5) ÷ (20% × 3)` |
| lb    | 布林下轨回归做多 | 6.18485%   | 3x | 18.5546% | 同上（连亏笔数 5→**5.5**：3x 实测最坏连亏 > 5 笔） |
| panic | 恐慌反转做多 | 5.00000%   | 3x | 15.0000% | **原值 0.15 ÷ 3**（1x→3x 后名义不变） |
| ub    | 布林上轨回归做多 | 3.33333%   | 3x | 10.0000% | **原值 0.10 ÷ 3**（`0.0333333333` = 0.10÷3） |
| **合计** | — | **20.703%** | — | **62.1091%** | 同腿可多仓 ⇒ 实际占用会叠加，看产物 `crypto.book.margin_peak` |

⚠️ 合计名义 **62.11% < 版本A 的 65.8%**：sh/lb 被风险归一后名义
**30% / 15%（R4b 原档）→ 20.4% / 20.4%（版本A：0.102 × 2x）→ 18.55% / 18.55%（版本B：0.0618485 × 3x）**，
panic/ub 名义不变（15% / 10%）。**归一不是降风险，是把"每笔风险"换成"连亏 5.5 笔不破产"的尺度。**

> ⚠️ **这里的"名义不变"= 杠杆归一（特定需求），不是研究探索的默认框架**（老板 2026-11-04 定）：
> 它回答的是"同一策略从 1x 提到 3x 时，为了让读数与 1x 版可比、且每笔风险尺度不变 ⇒ 把 frac 除以 3"，
> 属**结构性理由**（可比的同名义对照）。**禁止**把它推广成"研发时先假定名义不变再调杠杆" ——
> 探索的默认顺序是**保证金 → 杠杆 → 名义**（正本 = `.agents/docs/策略研发方法论.md` §4.5）。

## 架构（老板 2026-11-01 定的分工）

* **信号层** = 四条腿（各自独立策略文件的 SQL，已逐字内联）：决定"买什么"（方向 + 腿内优先级 + 目标名义）。
* **调度层** = 本文件 `u / best / out_rows` 三段：决定"何时买/买多少"（跨腿优先级 `prio` 升序 = 优先、
  每个 bar 每个标的最多一个目标、没有腿持仓时显式写 `weight=0.000001` 当平仓标记）。
  **开仓一律 `frac` + `leverage`**（保证金 = 权益×frac，名义 = 保证金×杠杆）；平仓只能走 `weight` 目标语义。
* **栅格 = 4h**（`crypto:4h` 口径）：信号由 15m bar **精确重采样**成 4h bar（`b4`，OHLCV 逐位相同），
  信号时间戳再对齐到 **4h 桶末（+13500s）**；`bars="crypto:15m"` 只是**执行/盯市栅格**，
  不是信号栅格 —— 两者别混（强平在 15m 极值上判，这是 9 笔强平的成因，见 NOTES §局限 2）。

## 🔴 自包含（老板 2026-11-02 硬约束）

本文件**运行期零依赖**：不 import、不读文件、不用 `__file__`；四条腿的 SQL 已逐字内联。
部署只传这一个 `.py`（`远端实盘.py deploy-strategy`）。判据 = 门禁「策略契约」域 ④。

## 账户级闸（版本B 口径 —— 只有一道，且当前不触发）

* `max_margin_ratio = 1.00`（Σ保证金/权益）：**声明**，作为**制度兜底**；
  但版本B 保证金占用峰值只有 **76.56%** ⇒ **当前配置下一次都不触发（闸拒单 0）**。
  🔴 **别以为它提供了账户级保护** —— 这一点必须随读数一起交付（NOTES §局限 1）。
* `max_gross_ratio`：**不声明**（老板 2026-11-02 令：敞口闸 10.0 + **不拦单**）。
  实测敞口峰值 **2.2453** < 10.0 ⇒ 即便声明也不会触发。
"""

CONFIG = {
    "name": "crypto_magic_r5",
    "market": "crypto",
    # 版本B 的说话方式：四腿全 3x；闸只有保证金闸 1.00（不触发），敞口闸不声明
    "desc": "MagicR5 注册版（版本B）· 四腿全 3x + 四腿 20% adverse 止损 + 保证金闸 1.00",
    "bars": "crypto:15m",
    "freq": "15min",
    "period": ["20240201", "20261030"],
    "funding": "live",
    "bars_start": "20230920",
    "crypto_columns": ["funding_3d"],
    "universe": ["crypto:1000BONKUSDT,1000LUNCUSDT,1000PEPEUSDT,1000SHIBUSDT,AAVEUSDT,ADAUSDT,APEUSDT,APTUSDT,ARBUSDT,ARKUSDT,ATOMUSDT,AVAXUSDT,AXSUSDT,BCHUSDT,BIGTIMEUSDT,BLURUSDT,BNBUSDT,BTCUSDT,CFXUSDT,DOGEUSDT,DOTUSDT,DYDXUSDT,EGLDUSDT,ETCUSDT,ETHUSDT,FETUSDT,FILUSDT,GALAUSDT,GASUSDT,GMTUSDT,ICPUSDT,IMXUSDT,INJUSDT,IOTAUSDT,LDOUSDT,LINKUSDT,LTCUSDT,LUNA2USDT,MASKUSDT,MEMEUSDT,MINAUSDT,NEARUSDT,OPUSDT,ORDIUSDT,PYTHUSDT,RUNEUSDT,SANDUSDT,SEIUSDT,SOLUSDT,STXUSDT,SUIUSDT,SUSHIUSDT,TIAUSDT,TRBUSDT,UNIUSDT,WLDUSDT,XRPUSDT,YFIUSDT"],
    "params": {
        # 前伸：取各腿最大 SQL 窗口（sh 的 MA300）与 400 的较大者 ⇒ 杜绝"窗口函数短窗估计"
        "bars_warmup_bars": 12800,
        "trade_start": "2024-02-01",
        "max_positions": 10,
        # 引擎全局杠杆缺省（每笔决策自带 leverage 列 ⇒ 该键只是兜底；版本B 四腿都是 3x）
        "leverage": 3.0,
        "rebalance_tol": 0.005,
        "weight_rebalance": True,
        # ── 版本B：sh/lb 风险归一后的保证金 frac（frac = (20.41% ÷ 5.5) ÷ (20% × 3) = 0.0618485）──
        "sh_frac": 0.0618485,
        # lb 腿 adverse 止损幅度（该腿原设计零 downside 出口，阶段1 补的结构）
        "lb_stop": 0.20,
        "lb_frac": 0.0618485,
        # ── 账户级闸（引擎已支持，声明即生效）：None = 不拦；数值 = 上限 ──
        # max_gross_ratio（Σ名义/权益）**不声明** = 老板 2026-11-02 令「敞口闸 10.0 + 不拦单」
        "max_margin_ratio": 1.00,   # Σ保证金/权益 上限：制度兜底，版本B 峰值 76.56% ⇒ 不触发
        # 阶段7：panic / ub 的 adverse 价格止损（与 sh/lb 同一口径）
        "pn_stop": 0.20,
        "ub_stop": 0.20,
        # panic/ub 的 frac = 原值 ÷3（1x→3x，名义不变：0.15→0.05 / 0.10→0.0333333333）
        "pn_frac": 0.05,
        "ub_frac": 0.0333333333,
        # 调度层杠杆（版本B：四腿全部 3x。L* = 4.55x 是硬上限 ⇒ 3x 是「止损先于强平」成立的档）
        "sh_lev": 3.0,
        "lb_lev": 3.0,
        "pn_lev": 3.0,
        "ub_lev": 3.0,
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    _sf = float(CONFIG["params"]["sh_frac"])
    _lb = float(CONFIG["params"]["lb_stop"])
    sql = """WITH
    -- 15m 栅格迁移层：把 15m bar 精确重采样成 4h bar（实测 OHLCV 逐位相同 10440/10440）
    b4 AS (
      SELECT ts_code,
             time_bucket(INTERVAL '4 hours', time) AS time,
             arg_min(open, time)   AS open,
             max(high)             AS high,
             min(low)              AS low,
             arg_max(close, time)  AS close,
             sum(vol)              AS vol,
             sum(amount)           AS amount,
             arg_max(funding_3d, time) AS funding_3d
      FROM bars
      GROUP BY ts_code, time_bucket(INTERVAL '4 hours', time)
    ),
    -- ═══ 腿「sh」 ← crypto_bear_rally_fade_4h.py@a14cdf528c8498a3（调度层预算 budget=0.1 名义/权益 · 跨腿 prio=-1000.0）
     sh_s AS (
WITH b AS (
      SELECT ts_code, time, open, high, low, close, amount,
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn
      FROM b4
    ), f1 AS (
      SELECT ts_code, time, open, close, rn, amount,
             (high - low) / NULLIF(close, 0.0) AS tr1,
             avg(close) OVER (PARTITION BY ts_code ORDER BY rn
                              ROWS BETWEEN 299 PRECEDING AND CURRENT ROW) AS ma_t,
             close / lag(close, 30) OVER (PARTITION BY ts_code ORDER BY rn) - 1.0 AS ret5,
             count(*) OVER (PARTITION BY ts_code) AS n_bars,
             avg(amount) OVER (PARTITION BY ts_code ORDER BY rn
                                    ROWS BETWEEN 119 PRECEDING AND CURRENT ROW) * 6.0 AS qv20
      FROM b
    ), f2 AS (
      SELECT ts_code, time, open, close, rn, amount, ma_t, ret5, n_bars, qv20,
             avg(tr1) OVER (PARTITION BY ts_code ORDER BY rn
                            ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS atr20,
             avg(tr1) OVER (PARTITION BY ts_code ORDER BY rn
                            ROWS BETWEEN 719 PRECEDING AND CURRENT ROW) AS atr_base
      FROM f1
    ), g AS (
      SELECT ts_code, time, open, close, rn, amount, qv20, atr20, atr_base, ma_t, ret5, n_bars,
             CASE WHEN ret5 >= 0.15 AND close < ma_t AND qv20 >= 100000000.0 AND rn >= 2400 THEN 1 ELSE 0 END AS trig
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
      FROM ent WHERE day_rank <= 999999
    ), path AS (
      SELECT e.ts_code, e.ev_rn, e.entry_px, e.entry_atr, p.rn, p.close
      FROM ent2 e JOIN g p ON p.ts_code = e.ts_code AND p.rn BETWEEN e.ev_rn + 1 AND e.ev_rn + 40
    ), ex AS (
      SELECT ts_code, ev_rn, min(rn) AS exit_rn
      FROM path
      WHERE (0.09 > 0 AND close <= entry_px * (1.0 - 0.09))
         OR (0.0 <= 0 AND 0.2 > 0 AND close >= entry_px * (1.0 + 0.2))
         OR (0.0 > 0 AND close >= entry_px * (1.0 + 0.0 * coalesce(entry_atr, 0.0)))
      GROUP BY ts_code, ev_rn
    ), span AS (
      SELECT e.ts_code, e.ev_rn, e.ev_ret5,
             least(coalesce(x.exit_rn, e.ev_rn + 40), e.ev_rn + 40) AS end_rn
      FROM ent2 e LEFT JOIN ex x ON x.ts_code = e.ts_code AND x.ev_rn = e.ev_rn
    ), cover AS (
      SELECT s.ts_code, p.rn, max(s.ev_ret5) AS ev_ret5
      FROM span s JOIN g p ON p.ts_code = s.ts_code AND p.rn >= s.ev_rn AND p.rn < s.end_rn
      GROUP BY s.ts_code, p.rn
    )
    SELECT g.ts_code, g.time,
           CAST(CASE WHEN g.time >= TIMESTAMP '2022-02-01' AND c.rn IS NOT NULL THEN -1 ELSE 0 END AS INTEGER) AS signal,
           CASE WHEN 0 > 0 AND c.rn IS NOT NULL
                THEN 0.1 * least(greatest(g.atr_base / NULLIF(g.atr20, 0.0), 0.6), 1.6666666666666667)
                ELSE 0.1 END AS frac,
           -coalesce(c.ev_ret5, 0.0) AS prio,
           CASE WHEN 2.0 > 1.0 AND g.qv20 >= 200000000.0 THEN 2.0 ELSE 1.0 END AS leverage
    FROM g LEFT JOIN cover c ON c.ts_code = g.ts_code AND c.rn = g.rn
    ORDER BY g.time, g.ts_code
    )
    -- ═══ 腿「lb」 ← crypto_boll_lb_4h.py@544a733eff9134e2（调度层预算 budget=0.1 名义/权益 · 跨腿 prio=-100.0）
    , lb_s AS (
WITH base AS (
      SELECT ts_code, time, open, close, funding_3d,
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn,
             avg(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma20,
             stddev_samp(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS sd20
      FROM b4
    ), r AS (
      SELECT ts_code, time, open, close, rn, ma20, funding_3d,
             (ma20 - 2 * sd20) / NULLIF(close, 0) AS ratio
      FROM base WHERE ma20 IS NOT NULL AND sd20 IS NOT NULL
    ), t AS (
      -- ⚠️ 拥挤度闸（funding_max=0.0008，r4b 的 leg_params 覆盖值）**逐字保留** ——
      --    第一版我漏了它，惰性对照立刻判红（+2729.43% vs 基准 +2912.29%，682,726 vs 686,192 边沿）。
      SELECT ts_code, time, close, rn, ma20, ratio,
             CASE WHEN ratio >= 1.05 AND funding_3d IS NOT NULL AND funding_3d <= 0.0008 THEN 1 ELSE 0 END AS trig
      FROM r
    ), h AS (
      SELECT ts_code, time, close, rn, ratio, trig,
             CASE WHEN close >= ma20 THEN 1 ELSE 0 END AS back_above
      FROM t
    ), st AS (
      SELECT *,
             max(CASE WHEN trig = 1 THEN rn END) OVER w AS last_trig_rn,
             max(CASE WHEN trig = 1 THEN time END) OVER w AS last_trig,
             max(CASE WHEN back_above = 1 THEN time END) OVER w AS last_back
      FROM h
      WINDOW w AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
    ), ep AS (
      -- 本游程开仓价 = 「最近一次触发」的**下一根开盘**（与引擎 next_open 成交同价）
      SELECT s.ts_code, s.time, s.close, s.rn, s.ratio, s.trig,
             s.last_trig_rn, s.last_trig, s.last_back, b.open AS entry_px
      FROM st s LEFT JOIN (SELECT ts_code, rn, open FROM base) b
        ON b.ts_code = s.ts_code AND b.rn = s.last_trig_rn + 1
    ), sb AS (
      -- ★ 本阶段的**唯一结构改动**：给 lb 腿加"adverse 价格止损"出口（收盘价判定，与引擎 next_open 成交一致）
      SELECT *,
             CASE WHEN entry_px IS NOT NULL AND rn > last_trig_rn AND entry_px > 0
                   AND close <= entry_px * (1.0 - __LB_STOP__) THEN 1 ELSE 0 END AS stop_hit
      FROM ep
    ), sx AS (
      SELECT *,
             max(CASE WHEN stop_hit = 1 THEN time END) OVER w AS last_stop
      FROM sb
      WINDOW w AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
    ), k AS (
      SELECT *, (last_trig IS NOT NULL
                 AND (last_back IS NULL OR last_trig > last_back)
                 AND (last_stop IS NULL OR last_trig > last_stop)) AS held
      FROM sx WHERE time >= TIMESTAMP '2024-02-01'
    )
    SELECT ts_code, time, CASE WHEN held THEN 1 ELSE 0 END AS signal,
           0.25 AS weight, ratio AS prio, 2.0 AS leverage
    FROM k
    ORDER BY time, ts_code
    )
    -- ═══ 腿「panic」 ← crypto_panic_4h.py@949fce4d50618e90（调度层预算 budget=0.1 名义/权益 · 跨腿 prio=0.0）
    , panic_s AS (
WITH RECURSIVE b AS (
      SELECT ts_code, time, open, high, low, close, vol,
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn
      FROM b4
    ), y AS (
      SELECT ts_code, time, close, rn, vol,
             close/lag(close,1) OVER (PARTITION BY ts_code ORDER BY time) - 1 AS r1,
             close/lag(close,3) OVER (PARTITION BY ts_code ORDER BY time) - 1 AS r3
      FROM b
    ), x AS (
      SELECT ts_code, time, close, rn, r1, r3,
             stddev_samp(r1) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) AS sig,
             vol/avg(vol) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 29 PRECEDING AND CURRENT ROW) AS volr
      FROM y
    ), ev AS (
      SELECT ts_code, time AS t0, rn AS r0, sig,
             (CASE WHEN r1 <= -0.08 THEN 1.5 ELSE 1.0 END * ABS(COALESCE(r3, r1))) AS prio
      FROM x
      WHERE r1 IS NOT NULL AND time >= TIMESTAMP '2024-02-01' AND ((r1 <= -0.08) OR (r3 <= -0.12)) AND volr >= 0.0
        
    ), plan0 AS (
      SELECT ts_code, t0, r0, sig, prio,
             row_number() OVER (PARTITION BY ts_code ORDER BY t0) AS k
      FROM ev
    ), plan AS (
      -- 阶段7：panic 腿的 adverse 价格止损（持有期内 close <= 入场x(1-stop) 即出场；entry=次根开盘）
      SELECT p.ts_code, p.t0, p.sig, p.prio, p.k, po.open AS entry_px,
             least(coalesce(
               CASE WHEN __PN_STOP__ > 0 AND po.open > 0 AND pb1.close <= po.open * (1.0 - __PN_STOP__) THEN p.r0 + 1 END,
               CASE WHEN __PN_STOP__ > 0 AND po.open > 0 AND pb2.close <= po.open * (1.0 - __PN_STOP__) THEN p.r0 + 2 END,
               CASE WHEN __PN_STOP__ > 0 AND po.open > 0 AND pb3.close <= po.open * (1.0 - __PN_STOP__) THEN p.r0 + 3 END,
               p.r0 + 3), p.r0 + 3) AS r_exit
      FROM plan0 p
      LEFT JOIN b AS po ON po.ts_code = p.ts_code AND po.rn = p.r0 + 1
      LEFT JOIN b AS pb1 ON pb1.ts_code = p.ts_code AND pb1.rn = p.r0 + 1
      LEFT JOIN b AS pb2 ON pb2.ts_code = p.ts_code AND pb2.rn = p.r0 + 2
      LEFT JOIN b AS pb3 ON pb3.ts_code = p.ts_code AND pb3.rn = p.r0 + 3
    ), plan2 AS (
      SELECT p.ts_code, p.t0, p.sig, p.prio, p.r_exit, p.k, x2.time AS t_exit
      FROM plan p LEFT JOIN x x2 ON x2.ts_code = p.ts_code AND x2.rn = p.r_exit
    ), walk AS (
      SELECT ts_code, k, t0, r_exit, t_exit, t_exit AS last_exit, sig, prio, TRUE AS kept
      FROM plan2 WHERE k = 1
      UNION ALL
      SELECT n.ts_code, n.k, n.t0, n.r_exit, n.t_exit,
             CASE WHEN n.t0 > w.last_exit THEN n.t_exit ELSE w.last_exit END,
             n.sig, n.prio, (n.t0 > w.last_exit)
      FROM walk w JOIN plan2 n ON n.ts_code = w.ts_code AND n.k = w.k + 1
    ), kept AS (SELECT ts_code, t0, t_exit, sig, prio FROM walk WHERE kept),
    raw AS (
      SELECT ts_code, t0 AS time, 1 AS signal, 0.06 * LEAST(2.0, GREATEST(0.5, 0.04 / NULLIF(sig,0))) AS weight, prio, 2.0 AS leverage FROM kept
      UNION ALL
      SELECT ts_code, t_exit AS time, 0 AS signal, 0.06 * LEAST(2.0, GREATEST(0.5, 0.04 / NULLIF(sig,0))) AS weight, prio, 2.0 AS leverage FROM kept
    ), ranked AS (
      SELECT *, row_number() OVER (PARTITION BY time, signal ORDER BY prio DESC, ts_code) AS ord FROM raw
    )
    SELECT ts_code, time, signal, weight, prio, leverage FROM ranked
    WHERE signal = 0 OR ord <= 10
    ORDER BY time, ts_code
    )
    -- ═══ 腿「ub」 ← crypto_boll_ub_4h_v2.py@39f1a586006834e1（调度层预算 budget=0.04 名义/权益 · 跨腿 prio=100.0）
    , ub_s AS (
WITH base AS (
      SELECT ts_code, time, open, high, low, close, amount,
             avg(close)         OVER wb  AS ma_b,
             stddev_samp(close) OVER wb  AS sd_b,
             avg(close)         OVER w50 AS ma50,
             avg(amount)        OVER w60 AS amt_lb,
             max(close)         OVER wt  AS hi_n
      FROM b4
      WINDOW wb  AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
             w50 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 49 PRECEDING AND CURRENT ROW),
             w60 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 59 PRECEDING AND CURRENT ROW),
             wt  AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 29 PRECEDING AND CURRENT ROW)
    ), mk AS (
      SELECT *, avg(CASE WHEN ma50 IS NOT NULL AND close > ma50 THEN 1.0 ELSE 0.0 END)
                   OVER (PARTITION BY time) AS breadth
      FROM base
    ), sg AS (
      SELECT *, CASE WHEN ma_b IS NOT NULL AND sd_b IS NOT NULL AND close > 0
                      AND (ma_b + 2.0 * sd_b) / close <= 0.95
                      AND (3.0 <= 0 OR amt_lb IS NULL OR amount >= 3.0 * amt_lb)
                 THEN 1 ELSE 0 END AS trig
      FROM mk
    ), en AS (
      SELECT *, CASE WHEN trig = 1
                      AND coalesce(lag(trig) OVER (PARTITION BY ts_code ORDER BY time), 0) = 0
                      AND (0.2 <= 0 OR breadth >= 0.2)
                 THEN 1 ELSE 0 END AS entry,
               row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn,
               lead(open)     OVER (PARTITION BY ts_code ORDER BY time) AS next_open
      FROM sg
    ), st AS (
      SELECT *,
             max(CASE WHEN entry = 1 THEN rn   END) OVER wrun AS last_entry_rn,
             max(CASE WHEN entry = 1 THEN time END) OVER wrun AS last_entry_t
      FROM en
      WINDOW wrun AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
    ), px AS (
      SELECT s.*, e.next_open AS entry_px
      FROM st s LEFT JOIN en e ON e.ts_code = s.ts_code AND e.rn = s.last_entry_rn
    ), ex AS (
      SELECT *,
             CASE WHEN last_entry_rn IS NOT NULL
                   AND rn > last_entry_rn + 1 - 1
                   AND (   (1 = 1 AND ma_b IS NOT NULL AND close < ma_b)
                        OR (0 = 1 AND hi_n IS NOT NULL AND close <= hi_n * (1 - 0.08))
                        OR (1 = 1 AND (rn - last_entry_rn) >= 4)
                        OR (__UB_STOP__ > 0 AND entry_px IS NOT NULL AND close <= entry_px * (1 - __UB_STOP__)) )
                  THEN time END AS exit_t
      FROM px
    ), lst AS (
      SELECT *,
             max(exit_t) OVER wprev AS last_exit
      FROM ex
      WINDOW wprev AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)
    ), kk AS (
      SELECT * FROM lst WHERE time >= TIMESTAMP '2024-02-01'
    )
    SELECT ts_code, time,
           CASE WHEN last_entry_t IS NOT NULL
                 AND time >= last_entry_t
                 AND (last_exit IS NULL OR last_entry_t > last_exit)
                THEN 1 ELSE 0 END AS signal,
           0.1 AS weight,
           (ma_b + 2.0 * sd_b) / NULLIF(close, 0) AS prio,
           2.0 AS leverage
    FROM kk
    ORDER BY time, ts_code
    ),
    -- ── 调度层 ①：合并成候选集（每腿每 bar 一行）──
    u AS (
    SELECT 'sh' AS leg, ts_code, time, signal,
           CAST(__SH_FRAC__ AS DOUBLE) AS w_leg,
           CAST(-1000.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__SH_LEV__ AS DOUBLE) AS leverage
    FROM (SELECT ts_code, time + INTERVAL 13500 SECOND AS time, signal, prio, leverage FROM sh_s) sh_s
    UNION ALL
    SELECT 'lb' AS leg, ts_code, time, signal,
           CAST(__LB_FRAC__ AS DOUBLE) AS w_leg,
           CAST(-100.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__LB_LEV__ AS DOUBLE) AS leverage
    FROM (SELECT ts_code, time + INTERVAL 13500 SECOND AS time, signal, prio, leverage FROM lb_s) lb_s
    UNION ALL
    SELECT 'panic' AS leg, ts_code, time, signal,
           CAST(__PN_FRAC__ AS DOUBLE) AS w_leg,
           CAST(0.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__PN_LEV__ AS DOUBLE) AS leverage
    FROM (SELECT ts_code, time + INTERVAL 13500 SECOND AS time, signal, prio, leverage FROM panic_s) panic_s
    UNION ALL
    SELECT 'ub' AS leg, ts_code, time, signal,
           CAST(__UB_FRAC__ AS DOUBLE) AS w_leg,
           CAST(100.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__UB_LEV__ AS DOUBLE) AS leverage
    FROM (SELECT ts_code, time + INTERVAL 13500 SECOND AS time, signal, prio, leverage FROM ub_s) ub_s
    ), mkt_ret AS (
      -- 调度层的"风险预算"输入：全池逐 bar 平均收益 → 20 根滚动波动 + 等权指数（用于回撤刹车）
      SELECT time, stddev_samp(mr) OVER (ORDER BY time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS vol,
             1.0 + sum(mr) OVER (ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS idx
      FROM (
        SELECT time, avg(r) AS mr FROM (
          SELECT ts_code, time, close / NULLIF(lag(close) OVER (PARTITION BY ts_code ORDER BY time), 0) - 1.0 AS r
          FROM b4
        ) t GROUP BY time
      ) s
    ), mkt_dd AS (
      SELECT time, vol, idx / max(idx) OVER (ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) - 1.0 AS pdd
      FROM mkt_ret
    ), live_sig AS (
      SELECT * FROM u WHERE signal <> 0
    ), best AS (
      -- 同一个 (标的, bar) 只留一个：prio 越小越优先（与引擎一致）
      SELECT *, row_number() OVER (PARTITION BY ts_code, time ORDER BY prio ASC, leg) AS rn FROM live_sig
    ), out_rows AS (
      -- 🔴 **开仓腿一律用 `frac` + `leverage`**（老板 2026-11-02 裁决 A：投多少保证金 × 加几倍）：
      --   引擎侧 `保证金 = 权益 × frac`、`名义 = 保证金 × 杠杆` ⇒ 名义/权益 = 原 w_leg×缩放。
      --   两种写法名义完全等价（`frac = w_leg_eff / leverage`），但**说人话**只需一个乘号。
      SELECT b.ts_code, b.time, b.signal,
             b.w_leg
               * CASE WHEN 0.0 > 0 AND v.vol IS NOT NULL AND v.vol > 0
                      THEN least(1.0, greatest(0.35, 0.0 / v.vol)) ELSE 1.0 END
               * CASE WHEN 0.0 > 0 AND v.pdd IS NOT NULL AND v.pdd < -(0.0) THEN 0.5 ELSE 1.0 END
               AS frac,
             CAST(NULL AS DOUBLE) AS weight,
             b.prio, b.leverage
      FROM best b LEFT JOIN mkt_dd v ON v.time = b.time WHERE b.rn = 1
      UNION ALL
      -- ── 调度层 ②：本 bar 没有任何腿想法 ⇒ **目标权重 ≈ 0**（`weight` = 目标语义：清了就平；
      --    `frac` 是"开仓/加仓多少保证金"，**没有平仓语义** ⇒ 平仓这一路必须留 weight）──
      SELECT u.ts_code, u.time, 0 AS signal, CAST(NULL AS DOUBLE) AS frac,
             0.000001 AS weight, 9.0 AS prio, u.leverage
      FROM (SELECT DISTINCT ts_code, time, leverage FROM u) u
      WHERE NOT EXISTS (SELECT 1 FROM live_sig s WHERE s.ts_code = u.ts_code AND s.time = u.time)
    )
    -- 两列都在、但**每行只填一列**（开仓 → frac；平仓 → weight）⇒ 满足"定仓只许一列"的策略层闸
    SELECT ts_code, time, CAST(signal AS INTEGER) AS signal, frac, weight, prio, leverage
    FROM out_rows ORDER BY time, ts_code
    """
    sql = sql.replace("__SH_FRAC__", str(float(_sf)))
    sql = sql.replace("__LB_STOP__", str(float(_lb)))
    sql = sql.replace("__LB_FRAC__", str(float(CONFIG["params"]["lb_frac"])))
    sql = sql.replace("__PN_STOP__", str(float(CONFIG["params"]["pn_stop"])))
    sql = sql.replace("__UB_STOP__", str(float(CONFIG["params"]["ub_stop"])))
    sql = sql.replace("__PN_FRAC__", str(float(CONFIG["params"]["pn_frac"])))
    sql = sql.replace("__UB_FRAC__", str(float(CONFIG["params"]["ub_frac"])))
    for _k, _tag in (("sh_lev","__SH_LEV__"),("lb_lev","__LB_LEV__"),("pn_lev","__PN_LEV__"),("ub_lev","__UB_LEV__")):
        sql = sql.replace(_tag, str(float(CONFIG["params"][_k])))
    return ctx.sql_signal(sql)
