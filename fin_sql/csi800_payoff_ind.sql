-- 中证800 · 短持有因子策略（csi800_payoff_short）衍生视图
-- bars="lake" 直连模式：ctx 建本视图为 ind，策略 signals 的 SQL JOIN bars 取列；
-- REQUIRES.fields 校验的就是本视图的列名。
--
-- 复合因子 = z(alpha101_040) 与 z(gtja191_005) 的截面均值（两个 zoo 因子都过金标对拍）：
--   ① apv  = (-1) * rank(ts_std(high, 10)) * ts_corr(high, vol, 10)          [Alpha101 #40]
--        低波动 × 价量负相关；本池短期限 rank IC 为正（h1 +0.0305 / h3 +0.0416，t≈10）
--   ② g005 = (-1) * ts_max( ts_corr(ts_rank(vol,5), ts_rank(high,5), 5), 3 ) [国泰君安 191 #5]
--        量价时序次序同步性低（量价背离）得分高
--   复合 = (z_a + z_g) / 2，z 在**当日池成员**（in_universe）上标准化，与离线研究口径一致。
--
-- 算子口径（照搬 alpha_ops.rs，勿凭直觉改）：
--   ts_rank(x, n)  = 窗口内**末值**的百分位秩，平均秩并列：(less + 0.5*(eq+1)) / n；
--                    窗口含任何 NaN ⇒ NaN（本视图用 count(x) OVER w = n 兜住）。
--   ts_corr(x,y,n) = 滚动 Pearson，ddof=1；常数窗口 ⇒ NaN（不写 0）。
--   ts_max(x, n)   = 滚动最大；窗口含 NaN ⇒ NaN。
--   rank(x)        = 逐日**全截面**秩（1-based）。本策略只能在物化码集（池并集，1139 只）上算；
--   与 alpha 引擎的「全市场 rank」对拍：池成员上逐日 Spearman 均值 0.999999（min 0.999987，
--   1143 日）、top10 名单 Jaccard = 1.000 ⇒ 池内 rank 是可实现且等价的落地方案。
--
-- 列契约：REQUIRES.fields 声明的列必须都在本视图里。
--
-- 🔴 行集口径（C-01，2026-10-18 数据层审查 · 修复包 D）——**改之前先读这段，别"顺手"加过滤**：
--   本视图的 `bars` 来自策略层 `apps\strategy\sources.py::materialize_bars_lake`，
--   而该装配路径**不过滤** `day_adj` 里的 `vol = 0` 停牌占位 bar（`o=h=l=c=前收`、`amount=0`；
--   实测全史 62,968 行 / 2026 年内 1,066 行 257 只）。⇒ 本视图的 20/10/5 日窗口里
--   **会含占位日**（被当成一个平盘观测）：实测 2022-01-01~2026-09-30 有占位日的 584 只标的里，
--   窗口撞上占位行的格占 2.63%，其中 ts_std20/close 的相对差 p50 5.2% / p95 49% / max 97%
--   （68% 是"现状偏低"），mom20 绝对差 p50 0.029 / max 4.68。
--   库内指标 `build-ind` 则**已剔除**它们（`ind.rs` 的 `vol > 0`）⇒ 「库里」与「策略/面板」是两条线。
--   ⚠️ 两侧**语义天然不等价**：本视图按 code 序列开窗 ⇒ 剔行是"窗口跨真实 bar"；而因子面板
--   （`alpha_panel.rs`）是**日期轴** ⇒ 剔行会把该格变 NaN 并毒化其后 n-1 天（`alpha_ops.rs:590`）。
--   裁决权在老板 —— `.agents\docs\已知陷阱.md` 的 ③ 条「仍待处置」+
--   `工作区\数据系统深度审查_20261013\待拍板事项_20261014.md` 事项 B 的 (a)/(b)/(c) 三口径；
--   改口径 = 本策略的历史读数（盈亏比 1.682 / 全期 +32.41%）与全部因子报告**都会变**，须配 OPSET 递增。
CREATE OR REPLACE VIEW ind AS
WITH b AS (
  SELECT ts_code, time, open, high, low, close, vol, amount, in_universe,
         stddev_samp(high) OVER w10 AS std10,
         corr(high, vol)   OVER w10 AS corr10,
         list(vol)  OVER w5 AS lv,
         list(high) OVER w5 AS lh,
         count(*)   OVER w5 AS n5,
         count(vol) OVER w5 AS nv5,
         count(high) OVER w5 AS nh5
  FROM bars
  WINDOW w5  AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 4 PRECEDING AND CURRENT ROW),
         w10 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 9 PRECEDING AND CURRENT ROW)
), r AS (
  SELECT *,
    CASE WHEN n5 = 5 AND nv5 = 5 THEN
      (len(list_filter(lv, x -> x < vol)) + 0.5 * (1 + len(list_filter(lv, x -> x = vol)))) / 5.0
    END AS volr5,
    CASE WHEN n5 = 5 AND nh5 = 5 THEN
      (len(list_filter(lh, x -> x < high)) + 0.5 * (1 + len(list_filter(lh, x -> x = high)))) / 5.0
    END AS hghr5
  FROM b
), c AS (
  SELECT *, corr(volr5, hghr5) OVER w5 AS c5
  FROM r
  WINDOW w5 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 4 PRECEDING AND CURRENT ROW)
), g AS (
  SELECT *,
         CASE WHEN count(c5) OVER w3 = 3 THEN (-1.0) * max(c5) OVER w3 END AS g005_raw
  FROM c
  WINDOW w3 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 2 PRECEDING AND CURRENT ROW)
), v AS (
  -- qlib158_std60 = ts_std(close, 60) / close（20 日已实现波动的 60 日版）。
  -- 为什么加它：全库 240 因子 × 固定持有期盈亏比扫描（工作区 _63_all240.py）里，
  -- 它是**唯一同时满足**「BH 显著（IC t=-4.15）+ 前 10 均值显著为正（h5 +67.3bp, t=3.39）
  -- + 盈亏比最高（1.374）」的因子；且容量最大（cap_adv 5.1 亿）、换手最低（7.1x/年）。
  -- 盈亏比之所以高，是因为它选的是**高波动**篮子（avg_win 8.31% / avg_loss -6.05%）——
  -- 这正是 §一 的机制：盈亏比 ≈ 波动率量级，与 alpha 强度正交。
  SELECT *, CASE WHEN lag(close) OVER (PARTITION BY ts_code ORDER BY time) > 0
                 THEN close / lag(close) OVER (PARTITION BY ts_code ORDER BY time) - 1.0 END AS r1
  FROM g
), v2 AS (
  SELECT *, stddev_samp(r1) OVER (PARTITION BY ts_code ORDER BY time
                                  ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) AS std60
  FROM v
), f AS (
  SELECT *, (-1.0 * rank() OVER (PARTITION BY time ORDER BY std10) * corr10) AS apv_raw
  FROM v2
-- z 在「当日池成员且因子有限」的子集上标准化；非有限（NaN，含恒值窗口 / 暖机不足）
-- 一律排除出统计量（DuckDB 的 stddev_samp 遇到 NaN 会报 out of range，必须显式 isfinite 兜住）。
), z AS (
  SELECT *,
    (apv_raw - avg(CASE WHEN in_universe AND isfinite(apv_raw) THEN apv_raw END) OVER (PARTITION BY time))
      / nullif(stddev_samp(CASE WHEN in_universe AND isfinite(apv_raw) THEN apv_raw END)
               OVER (PARTITION BY time), 0) AS za,
    (g005_raw - avg(CASE WHEN in_universe AND isfinite(g005_raw) THEN g005_raw END) OVER (PARTITION BY time))
      / nullif(stddev_samp(CASE WHEN in_universe AND isfinite(g005_raw) THEN g005_raw END)
               OVER (PARTITION BY time), 0) AS zg,
    -- std60 的池内 z（可作 rank_key 直接与前两者同尺度比较）
    (std60 - avg(CASE WHEN in_universe AND isfinite(std60) THEN std60 END) OVER (PARTITION BY time))
      / nullif(stddev_samp(CASE WHEN in_universe AND isfinite(std60) THEN std60 END)
               OVER (PARTITION BY time), 0) AS zs60
  FROM f
)
SELECT ts_code, time, open, high, low, close, vol, amount, in_universe,
       apv_raw, g005_raw, std60, za, zg, zs60, ((za + zg) / 2.0) AS alpha_score
FROM z;
