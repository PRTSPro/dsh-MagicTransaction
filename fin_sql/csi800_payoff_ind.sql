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
), f AS (
  SELECT *, (-1.0 * rank() OVER (PARTITION BY time ORDER BY std10) * corr10) AS apv_raw
  FROM g
-- z 在「当日池成员且因子有限」的子集上标准化；非有限（NaN，含恒值窗口 / 暖机不足）
-- 一律排除出统计量（DuckDB 的 stddev_samp 遇到 NaN 会报 out of range，必须显式 isfinite 兜住）。
), z AS (
  SELECT *,
    (apv_raw - avg(CASE WHEN in_universe AND isfinite(apv_raw) THEN apv_raw END) OVER (PARTITION BY time))
      / nullif(stddev_samp(CASE WHEN in_universe AND isfinite(apv_raw) THEN apv_raw END)
               OVER (PARTITION BY time), 0) AS za,
    (g005_raw - avg(CASE WHEN in_universe AND isfinite(g005_raw) THEN g005_raw END) OVER (PARTITION BY time))
      / nullif(stddev_samp(CASE WHEN in_universe AND isfinite(g005_raw) THEN g005_raw END)
               OVER (PARTITION BY time), 0) AS zg
  FROM f
)
SELECT ts_code, time, open, high, low, close, vol, amount, in_universe,
       apv_raw, g005_raw, za, zg, ((za + zg) / 2.0) AS alpha_score
FROM z;
