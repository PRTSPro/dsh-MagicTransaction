-- 衍生列视图：市盈错位回归（pe_now / pe_lag / diff / ttm_yoy）—— 直连版
-- 与旧 fin_sql/pe_gap.sql（快照版）口径对应，差异全部来自 fin_point_views.sql 的
-- 事件溯源 PIT 修正（更正公告/年报晚公告两类前视消除），基础算式逐字一致：
--   pe_now = 当前市值 / TTM（最近四个季度）   pe_lag = 当前市值 / TTM 错位（上一报告期）
--   diff   = pe_now − pe_lag（两 PE 共用当前市值）   ttm_yoy = TTM 同比（仅 >0 分母）
-- 消费方式：会话级 CREATE VIEW ind（bars 视图须已存在且含 d8 列）。
CREATE OR REPLACE VIEW ind AS
WITH j AS (
  SELECT b.ts_code, b.time, b.d8, b.close_raw, e.ttm, e.ttm_lag, e.ttm_yoy
  FROM bars b
  ASOF JOIN fin_ttm_ev e
    ON e.ts_code = b.ts_code AND e.eff_date <= b.d8
),
j2 AS (
  SELECT j.ts_code, j.time, j.close_raw, j.ttm, j.ttm_lag, j.ttm_yoy, s.total_share
  FROM j
  ASOF JOIN fin_share_ev s
    ON s.ts_code = j.ts_code AND s.eff_date <= j.d8
)
SELECT ts_code, time,
       close_raw * total_share / ttm     AS pe_now,
       close_raw * total_share / ttm_lag AS pe_lag,
       close_raw * total_share / ttm
         - close_raw * total_share / ttm_lag AS diff,
       ttm_yoy
FROM j2;
