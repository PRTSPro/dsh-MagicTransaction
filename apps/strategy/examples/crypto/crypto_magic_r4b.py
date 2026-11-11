# -*- coding: utf-8 -*-
"""crypto_magic_r4b.py —— Magic R4：**生成文件，勿手改**。

由 `apps/strategy/compose.py` 从下列腿文件生成（每条腿 = 一个独立策略文件，本文件只做组合）：
（2026-11-02 质检轮：路径分隔符改 `/` —— 旧模板写的是反斜杠路径，落到生成文件的
 **非 raw docstring** 里就成了无效转义（反斜杠 + s），`文本完整性` R1/R2/R3 判红，
 且每次 import 抛 SyntaxWarning 顶掉门禁结论列。见 IMP-20261102-02。）

  · sh     ← crypto_bear_rally_fade_4h.py @ 3dafda65cf3ee7b9
  · lb     ← crypto_boll_lb_4h.py @ 544a733eff9134e2
  · panic  ← crypto_panic_4h.py @ 949fce4d50618e90
  · ub     ← crypto_boll_ub_4h_v2.py @ 39f1a586006834e1

## 腿间资金配置（保证金 frac = 每个持仓的保证金/权益；杠杆 = 交易所整数杠杆；名义 = frac × 杠杆）

  | 腿      | 腿文件                                   | 保证金 frac | 杠杆 | 每笔名义 |
  |:--|:--|--:|:--:|--:|
  | sh     | crypto_bear_rally_fade_4h.py           | 15.000% | 2x |   30.0% |
  | lb     | crypto_boll_lb_4h.py                   |  7.500% | 2x |   15.0% |
  | panic  | crypto_panic_4h.py                     | 15.000% | 1x |   15.0% |
  | ub     | crypto_boll_ub_4h_v2.py                | 10.000% | 1x |   10.0% |
  | **合计** |                                          | **47.50%** | — | **70.0%** |

⚠️ `frac` 是**每个持仓**的保证金比例 ⇒ 同一腿可同时持多仓，组合保证金占用会叠加
（是否够用看产物 `crypto.book.margin_peak`，>1.0 表示靠拒单截断）。

## 架构（老板 2026-11-01 定的分工）

* **信号层** = 各腿文件：决定"买什么"（方向 + 腿内优先级 + 目标权重）。SQL 由各腿自己的 `signals()` 产出，
  本文件**逐字拼接**、不重写 —— 所以腿改了必须重跑 `compose.py`，`--check` 会判红。
* **调度层** = 本文件的 `u/best/out_rows` 三段：决定"何时买/买多少"（跨腿优先级、预算缩放、
  每个 bar 只留一个目标、没有腿持仓时**显式写 0**）。

## 🔴 自包含（老板 2026-11-02 硬约束）

本文件**运行期零依赖**：不 import、不读文件、不用 `__file__`；腿的 SQL 已逐字内联。
部署只传这一个 `.py`（`远端实盘.py deploy-strategy`）。判据 = 门禁「策略契约」域 ④。
⚠️ **构建期**依赖腿文件（重新生成时要读），那是 compose 的事，与部署无关。

## 口径

* 栅格 = crypto:4h（4 条腿全是 4h 原生 ⇒ **没有投影层**，这是 R3 那堆 `bend`/`桶末根` 规则的替代品）
* 跨腿优先级：`prio` 升序 = 优先（引擎 `engine_crypto.rs` 的 `total_cmp` 正序）；
* 组合组成 = sh + lb + panic + ub（共 4 条腿）—— **本行由 `compose.py::LEGS` 生成**，增删腿自动同步（别再手写腿名单）
* 逐腿取舍备忘（来自 `compose.py::LEGS` 的 `note`；**预算以上方资金配置表为准**）：
  * `ub`：单腿夏普 0.855（< 1.00），但组合内分散价值把组合夏普 2.263→2.51 ⇒ **在组合内**（2026-11-01 轮4 定稿；`LEGS` 缺省预算 0.04，本文件实际预算见上方资金配置表）
* 🔴 **绝对起算点 = `CONFIG.bars_start = “20230920”`（校准常量，勿随手改）**
  · 为什么有它：腿 SQL 的「N 根日龄」门槛用 `row_number()` = **本轮装载窗口内**的行号；
    不钉起算点时它的含义随回测窗口漂移（门槛放行日 = 起跑点 + (N − 前伸根数) 根）。
  · 钉住后该行号 = 「自 20230920 起的绝对行号」⇒ **同一段行情在任何窗口里判定一致**
    （子窗 = 全窗同段；判据 `apps/strategy/tests/test_sh_age_gate_window.py`）。
  · ⚠️ 它**不等于真实上市年龄**（真实年龄要用装配层的 `age_bars`，先例见 `crypto_magic_r3`）；
  · ⚠️ **改这个常量 = 改行为**（会改变全窗读数，须老板拍板）；
  · ⚠️ 数据/锚点变化后它需要**重新校准**（当前值 = 锚点 run
    `20261103_224622_20240201-20261030_full` 的实际装载起点附近）。
* 生成元数据：{"legs": [{"leg": "sh", "file": "crypto_bear_rally_fade_4h.py", "sha256": "3dafda65cf3ee7b9", "budget": 0.15, "leverage": 2.0, "prio": -1000.0, "lev_expr": "2"}, {"leg": "lb", "file": "crypto_boll_lb_4h.py", "sha256": "544a733eff9134e2", "budget": 0.075, "leverage": 2.0, "prio": -100.0, "lev_expr": "2"}, {"leg": "panic", "file": "crypto_panic_4h.py", "sha256": "949fce4d50618e90", "budget": 0.15, "leverage": 1.0, "prio": 0.0, "lev_expr": "1"}, {"leg": "ub", "file": "crypto_boll_ub_4h_v2.py", "sha256": "39f1a586006834e1", "budget": 0.1, "leverage": 1.0, "prio": 100.0, "lev_expr": "1"}], "warmup": 800, "leg_params": {"sh": {"hold_bars": 40}, "lb": {"funding_max": 0.0008}}, "bars_start": "20230920"}
"""

CONFIG = {
    "name": "crypto_magic_r4b",
    "market": "crypto",
    "desc": "Magic R4 · 生成式组合（4h 原生、单层恐慌、PIT 池）：信号层=腿文件，调度层=本文件",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20240201", "20261030"],
    "funding": "live",
    "bars_start": "20230920",
    "crypto_columns": ["funding_3d"],
    "universe": ["crypto:1000BONKUSDT,1000LUNCUSDT,1000PEPEUSDT,1000SHIBUSDT,AAVEUSDT,ADAUSDT,APEUSDT,APTUSDT,ARBUSDT,ARKUSDT,ATOMUSDT,AVAXUSDT,AXSUSDT,BCHUSDT,BIGTIMEUSDT,BLURUSDT,BNBUSDT,BTCUSDT,CFXUSDT,DOGEUSDT,DOTUSDT,DYDXUSDT,EGLDUSDT,ETCUSDT,ETHUSDT,FETUSDT,FILUSDT,GALAUSDT,GASUSDT,GMTUSDT,ICPUSDT,IMXUSDT,INJUSDT,IOTAUSDT,LDOUSDT,LINKUSDT,LTCUSDT,LUNA2USDT,MASKUSDT,MEMEUSDT,MINAUSDT,NEARUSDT,OPUSDT,ORDIUSDT,PYTHUSDT,RUNEUSDT,SANDUSDT,SEIUSDT,SOLUSDT,STXUSDT,SUIUSDT,SUSHIUSDT,TIAUSDT,TRBUSDT,UNIUSDT,WLDUSDT,XRPUSDT,YFIUSDT"],
    "params": {
        # 前伸：取各腿最大 SQL 窗口（sh 的 MA300）与 400 的较大者 ⇒ 杜绝"窗口函数短窗估计"
        "bars_warmup_bars": 800,
        "trade_start": "2024-02-01",
        "max_positions": 10,
        "leverage": 2.0,
        "rebalance_tol": 0.005,
        "weight_rebalance": True,
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    sql = """WITH
    -- ═══ 腿「sh」 ← crypto_bear_rally_fade_4h.py@3dafda65cf3ee7b9（调度层预算 budget=0.1 名义/权益 · 跨腿 prio=-1000.0）
     sh_s AS (
WITH b AS (
      SELECT ts_code, time, open, high, low, close, amount,
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn
      FROM bars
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
      SELECT ts_code, time, close, funding_3d,
             avg(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma20,
             stddev_samp(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS sd20
      FROM bars
    ), r AS (
      SELECT ts_code, time, close, funding_3d,
             (ma20 - 2 * sd20) / NULLIF(close, 0) AS ratio
      FROM base WHERE ma20 IS NOT NULL AND sd20 IS NOT NULL
    ), t AS (
      SELECT ts_code, time, close, ratio, ma20,
             -- 拥挤度闸：funding_max=0 ⇒ 生成的 SQL 里**没有**这一段（见上）；开启时缺列 fail-closed
             CASE WHEN ratio >= 1.05 AND funding_3d IS NOT NULL AND funding_3d <= 0.0008 THEN 1 ELSE 0 END AS trig
      FROM r JOIN (SELECT ts_code AS s2, time AS t2, avg(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma20
                   FROM bars) mm ON mm.s2 = r.ts_code AND mm.t2 = r.time
      WHERE 1 = 1
    ), h AS (
      -- 状态机：跌破下轨 → 持有；回到 MA20 上方 → 平仓（另设最大持有根数兜底）
      SELECT ts_code, time, close, ratio, trig,
             max(trig) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 2 PRECEDING AND CURRENT ROW) AS trig_win,
             CASE WHEN close >= ma20 THEN 1 ELSE 0 END AS back_above
      FROM t
    ), st AS (
      -- 用「最近一次回到 MA20 上方」与「最近一次触发」的相对位置判断持仓状态
      SELECT *,
             max(CASE WHEN trig = 1 THEN time END) OVER (PARTITION BY ts_code ORDER BY time
                 ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS last_trig,
             max(CASE WHEN back_above = 1 THEN time END) OVER (PARTITION BY ts_code ORDER BY time
                 ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS last_back
      FROM h
    ), k AS (
      SELECT *, (last_trig IS NOT NULL AND (last_back IS NULL OR last_trig > last_back)) AS held
      FROM st WHERE time >= TIMESTAMP '2024-02-01'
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
      FROM bars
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
      SELECT p.ts_code, p.t0, p.sig, p.prio, p.r0 + 3 AS r_exit, p.k, x2.time AS t_exit
      FROM plan0 p LEFT JOIN x x2 ON x2.ts_code = p.ts_code AND x2.rn = p.r0 + 3
    ), walk AS (
      SELECT ts_code, k, t0, r_exit, t_exit, t_exit AS last_exit, sig, prio, TRUE AS kept
      FROM plan WHERE k = 1
      UNION ALL
      SELECT n.ts_code, n.k, n.t0, n.r_exit, n.t_exit,
             CASE WHEN n.t0 > w.last_exit THEN n.t_exit ELSE w.last_exit END,
             n.sig, n.prio, (n.t0 > w.last_exit)
      FROM walk w JOIN plan n ON n.ts_code = w.ts_code AND n.k = w.k + 1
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
      FROM bars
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
                        OR (0.0 > 0 AND entry_px IS NOT NULL AND close <= entry_px * (1 - 0.0)) )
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
           CAST(0.15 AS DOUBLE) AS w_leg,
           CAST(-1000.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(2 AS DOUBLE) AS leverage
    FROM sh_s
    UNION ALL
    SELECT 'lb' AS leg, ts_code, time, signal,
           CAST(0.075 AS DOUBLE) AS w_leg,
           CAST(-100.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(2 AS DOUBLE) AS leverage
    FROM lb_s
    UNION ALL
    SELECT 'panic' AS leg, ts_code, time, signal,
           CAST(0.15 AS DOUBLE) AS w_leg,
           CAST(0.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(1 AS DOUBLE) AS leverage
    FROM panic_s
    UNION ALL
    SELECT 'ub' AS leg, ts_code, time, signal,
           CAST(0.1 AS DOUBLE) AS w_leg,
           CAST(100.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(1 AS DOUBLE) AS leverage
    FROM ub_s
    ), mkt_ret AS (
      -- 调度层的"风险预算"输入：全池逐 bar 平均收益 → 20 根滚动波动 + 等权指数（用于回撤刹车）
      SELECT time, stddev_samp(mr) OVER (ORDER BY time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS vol,
             1.0 + sum(mr) OVER (ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS idx
      FROM (
        SELECT time, avg(r) AS mr FROM (
          SELECT ts_code, time, close / NULLIF(lag(close) OVER (PARTITION BY ts_code ORDER BY time), 0) - 1.0 AS r
          FROM bars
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
    return ctx.sql_signal(sql)
