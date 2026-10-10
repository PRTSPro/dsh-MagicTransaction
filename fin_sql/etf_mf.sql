-- ETF 多因子指标视图（2026-10-10）—— etf_multifactor 策略专用（不动 etf_ind.sql，避免影响已验收的 etf_rotation）
-- 因子来源：2026-10-10 因子系统实测（工作区/ETF轮动迁移_20261010/因子接入与有效性_20261010.md）
--   · academic_smb   = -(log1p(mean(close*vol,60)))        → amt60（成交额越小分越高）
--   · academic_cma   = -delta(log(mean(vol,60)+1), 60)     → voltr60（量能趋势向下分越高）
--   · academic_illiq = mean(|ret|/(close*vol), 21)         → illiq21（越不流动分越高）
--   · qlib158_corr60 = corr(close, log1p(vol), 60)         → pvcorr60（量价相关越低分越高，实测反向有效）
--   · 价格动量 mom20/mom60（原 etf_rotation 的 edge）
-- 口径：close/ma/mom 全用后复权价；amount/vol 用事实层原值（vol=股、amount=元）
CREATE OR REPLACE VIEW ind AS
WITH base AS (
  SELECT b.ts_code, b.time, b.close, b.close_raw, b.adj_factor, b.vol, b.amount,
         b.close / nullif(lag(b.close) OVER wp, 0) - 1.0 AS ret,
         avg(b.vol) OVER w60 AS v60,
         log(coalesce(b.vol, 0) + 1.0) AS lnv
  FROM bars b
  WINDOW wp  AS (PARTITION BY b.ts_code ORDER BY b.time),
         w60 AS (PARTITION BY b.ts_code ORDER BY b.time ROWS BETWEEN 59 PRECEDING AND CURRENT ROW)
),
lv AS (
  SELECT *, log(coalesce(v60, 0) + 1.0) AS lv60 FROM base
)
SELECT l.ts_code, l.time, l.close, l.close_raw, l.adj_factor, l.vol, l.amount,
       avg(l.close) OVER w5                            AS ma5,
       avg(l.close) OVER w20                           AS ma20,
       l.close / nullif(lag(l.close, 20) OVER wp, 0) - 1.0 AS mom20,
       l.close / nullif(lag(l.close, 60) OVER wp, 0) - 1.0 AS mom60,
       avg(l.amount) OVER w60                          AS amt60,
       -(l.lv60 - lag(l.lv60, 60) OVER wp)             AS voltr60,
       avg(abs(coalesce(l.ret, 0)) / nullif(l.close * l.vol, 0)) OVER w21 AS illiq21,
       (60.0 * avg(l.close * l.lnv) OVER w60 - avg(l.close) OVER w60 * avg(l.lnv) OVER w60)
         / nullif(sqrt(greatest(60.0 * avg(l.close * l.close) OVER w60 - avg(l.close) OVER w60 * avg(l.close) OVER w60, 1e-12)
                       * greatest(60.0 * avg(l.lnv * l.lnv) OVER w60 - avg(l.lnv) OVER w60 * avg(l.lnv) OVER w60, 1e-12)), 0) AS pvcorr60,
       g.idx_close, g.idx_ma30, g.gate_ok
FROM lv l
LEFT JOIN (
  SELECT CAST(trade_date AS TIMESTAMP) AS time, close AS idx_close,
         avg(close) OVER (ORDER BY trade_date ROWS BETWEEN 29 PRECEDING AND CURRENT ROW) AS idx_ma30,
         (close > avg(close) OVER (ORDER BY trade_date ROWS BETWEEN 29 PRECEDING AND CURRENT ROW)) AS gate_ok
  FROM idx.idx_day WHERE ts_code = '000300.SH'
) g ON g.time = l.time
WINDOW wp  AS (PARTITION BY l.ts_code ORDER BY l.time),
       w5  AS (PARTITION BY l.ts_code ORDER BY l.time ROWS BETWEEN 4  PRECEDING AND CURRENT ROW),
       w20 AS (PARTITION BY l.ts_code ORDER BY l.time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
       w21 AS (PARTITION BY l.ts_code ORDER BY l.time ROWS BETWEEN 20 PRECEDING AND CURRENT ROW),
       w60 AS (PARTITION BY l.ts_code ORDER BY l.time ROWS BETWEEN 59 PRECEDING AND CURRENT ROW)
