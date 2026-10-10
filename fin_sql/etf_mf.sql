-- ETF 多因子指标视图（2026-10-10，第二轮扩展：加正交因子族）
-- 第一轮（量能/流动性族）在组合层被证伪，见 工作区/ETF轮动迁移_20261010/多因子ETF策略_20261010.md
-- 本轮加 5 个**价格族**因子（与动量正交性更强）：
--   trendq = mom20 / (vol20*sqrt(20))   趋势质量（动量/波动，Sharpe 式）
--   dd60   = close/max(close,60d)-1     距 60 日高点（越接近 0 越好）
--   accel  = mom20 - mom60/3            动量加速度
--   rev5   = -(5 日涨幅)                短期反转（IC 通常为负 ⇒ 取负号）
--   vol20  = 20 日已实现波动            方向待实测
-- 口径：价列一律后复权（close = close_adj）；vol=股、amount=元；闸门列同前。
CREATE OR REPLACE VIEW ind AS
WITH base AS (
  SELECT b.ts_code, b.time, b.close, b.high, b.low, b.close_raw, b.adj_factor, b.vol, b.amount,
         b.close / nullif(lag(b.close) OVER wp, 0) - 1.0 AS ret,
         avg(b.vol) OVER w60 AS v60,
         log(coalesce(b.vol, 0) + 1.0) AS lnv
  FROM bars b
  WINDOW wp  AS (PARTITION BY b.ts_code ORDER BY b.time),
         w60 AS (PARTITION BY b.ts_code ORDER BY b.time ROWS BETWEEN 59 PRECEDING AND CURRENT ROW)
),
lv AS (SELECT *, log(coalesce(v60, 0) + 1.0) AS lv60 FROM base),
f1 AS (
  SELECT l.ts_code, l.time, l.close, l.high, l.low, l.close_raw, l.adj_factor, l.vol, l.amount, l.ret, l.lv60,
         avg(l.close) OVER w5                             AS ma5,
         avg(l.close) OVER w20                            AS ma20,
         avg(l.close) OVER w10                            AS ma10,
         l.close / nullif(lag(l.close, 20) OVER wp, 0) - 1.0 AS mom20,
         l.close / nullif(lag(l.close, 60) OVER wp, 0) - 1.0 AS mom60,
         l.close / nullif(lag(l.close, 10) OVER wp, 0) - 1.0 AS mom10,
         l.close / nullif(lag(l.close, 30) OVER wp, 0) - 1.0 AS mom30,
         l.close / nullif(lag(l.close, 120) OVER wp, 0) - 1.0 AS mom120,
         l.close / nullif(lag(l.close, 250) OVER wp, 0) - 1.0 AS mom250,
         avg(l.vol) OVER w5  AS v5m,
         avg(l.vol) OVER w60 AS v60m,
         avg(l.amount) OVER w60                           AS amt60,
         -(l.lv60 - lag(l.lv60, 60) OVER wp)              AS voltr60,
         avg(abs(coalesce(l.ret, 0)) / nullif(l.close * l.vol, 0)) OVER w21 AS illiq21,
         (60.0 * avg(l.close * l.lnv) OVER w60 - avg(l.close) OVER w60 * avg(l.lnv) OVER w60)
           / nullif(sqrt(greatest(60.0 * avg(l.close * l.close) OVER w60 - avg(l.close) OVER w60 * avg(l.close) OVER w60, 1e-12)
                         * greatest(60.0 * avg(l.lnv * l.lnv) OVER w60 - avg(l.lnv) OVER w60 * avg(l.lnv) OVER w60, 1e-12)), 0) AS pvcorr60,
         g.idx_close, g.idx_ma30, g.gate_ok,
         g.gate_ok_20, g.gate_ok_60
  FROM lv l
  LEFT JOIN (
    SELECT CAST(trade_date AS TIMESTAMP) AS time, close AS idx_close,
           avg(close) OVER (ORDER BY trade_date ROWS BETWEEN 29 PRECEDING AND CURRENT ROW) AS idx_ma30,
           (close > avg(close) OVER (ORDER BY trade_date ROWS BETWEEN 29 PRECEDING AND CURRENT ROW)) AS gate_ok,
           (close > avg(close) OVER (ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW)) AS gate_ok_20,
           (close > avg(close) OVER (ORDER BY trade_date ROWS BETWEEN 59 PRECEDING AND CURRENT ROW)) AS gate_ok_60
    FROM idx.idx_day WHERE ts_code = '000300.SH'
  ) g ON g.time = l.time
  WINDOW wp  AS (PARTITION BY l.ts_code ORDER BY l.time),
         w5  AS (PARTITION BY l.ts_code ORDER BY l.time ROWS BETWEEN 4  PRECEDING AND CURRENT ROW),
         w10 AS (PARTITION BY l.ts_code ORDER BY l.time ROWS BETWEEN 9  PRECEDING AND CURRENT ROW),
         w20 AS (PARTITION BY l.ts_code ORDER BY l.time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
         w21 AS (PARTITION BY l.ts_code ORDER BY l.time ROWS BETWEEN 20 PRECEDING AND CURRENT ROW),
         w60 AS (PARTITION BY l.ts_code ORDER BY l.time ROWS BETWEEN 59 PRECEDING AND CURRENT ROW)
),
f2 AS (
  SELECT f1.*,
         sqrt(greatest(avg(f1.ret * f1.ret) OVER w20 - avg(f1.ret) OVER w20 * avg(f1.ret) OVER w20, 0.0)) AS vol20,
         log(coalesce(f1.v5m, 0) + 1.0) - log(coalesce(lag(f1.v5m, 5) OVER wp2, 0) + 1.0)
           - (log(coalesce(f1.v60m, 0) + 1.0) - log(coalesce(lag(f1.v60m, 60) OVER wp2, 0) + 1.0)) AS amtchg
  FROM f1
  WINDOW w20 AS (PARTITION BY f1.ts_code ORDER BY f1.time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
         wp2 AS (PARTITION BY f1.ts_code ORDER BY f1.time)
)
SELECT f2.ts_code, f2.time, f2.close, f2.close_raw, f2.adj_factor, f2.vol, f2.amount,
         -- 2026-10-10 因子系统筛选结果接线：qlib158_rsv30（宽池 t_h10 7.58，强于 trendq 6.18）
         -- 口径与 zoo 完全一致：safe_div(close - ts_min(low,30), ts_max(high,30) - ts_min(low,30))
         (f2.close - min(f2.low) OVER w30) / nullif(max(f2.high) OVER w30 - min(f2.low) OVER w30, 0) AS rsv30,
       f2.ma5, f2.ma10, f2.ma20, f2.mom20, f2.mom60, f2.mom10, f2.mom30, f2.mom120, f2.amt60,
       f2.mom250, f2.mom250 - f2.mom20 AS umd12_1, f2.amtchg, f2.voltr60, f2.illiq21, f2.pvcorr60, f2.vol20,
       f2.idx_close, f2.idx_ma30, f2.gate_ok, f2.gate_ok_20, f2.gate_ok_60,
       f2.mom20 / nullif(f2.vol20 * sqrt(20.0), 0)                       AS trendq,
       f2.close / nullif(max(f2.close) OVER w60, 0) - 1.0                AS dd60,
       f2.mom20 - f2.mom60 / 3.0                                         AS accel,
       f2.mom10 - f2.mom30 / 3.0                                         AS accel_10_30,
       f2.mom60 - f2.mom120 / 3.0                                        AS accel_60_120,
       f2.mom20 - f2.mom120 / 3.0                                        AS accel_20_120,
       -(f2.close / nullif(lag(f2.close, 5) OVER wp, 0) - 1.0)           AS rev5
FROM f2
WINDOW wp  AS (PARTITION BY f2.ts_code ORDER BY f2.time),
w30 AS (PARTITION BY f2.ts_code ORDER BY f2.time ROWS BETWEEN 29 PRECEDING AND CURRENT ROW),
       w60 AS (PARTITION BY f2.ts_code ORDER BY f2.time ROWS BETWEEN 59 PRECEDING AND CURRENT ROW)
