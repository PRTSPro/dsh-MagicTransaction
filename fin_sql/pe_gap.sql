-- 衍生列配方：市盈错位回归（pe_now / pe_lag / diff / ttm_yoy）
-- 口径正本：工作区\市盈回归策略_20260925\_01_口径打样.py（2026-09-25 打样 4/4 通过）
-- 由 `python -m strategy snapshot --fin-sql <本文件>` 注入占位符：
--   {codes} → '600519.SH',…   {start}/{end} → 8 位日期   {bars} → 基础层 parquet 路径
-- 输出：ts_code, time(DATE), pe_now, pe_lag, diff, ttm_yoy
-- 陷阱备忘（已知陷阱.md）：公告日 8 位串与带横线日期串严禁直接比较 —— 本配方全链路 8 位（d8）
-- 2026-09-26 审查 P0-9（财报重述前视）：inc/sh 去重此前取全史最新版本，end 之后发布的
--   更正公告会改写历史段 TTM/PE（且同一 {end} 重导结果随时间漂移、不可复现）。
--   现去重窗口加 f_ann_date <= {end}：同一 {end} 重导恒定，end 之后的更正不再前视。
--   残留（已知）：区间 [start,end] **内**发生的更正仍会让更正前的历史行用到更正版——
--   完整修复需多版本事件流 + TTM 三段按公告日 PIT 对齐，留待策略轮口径重构。
WITH cal AS (
  SELECT DISTINCT d8 FROM read_parquet('{bars}')
),
inc AS (                 -- 利润表去重：同报告期取 {end} 前实际公告日最新版本（合并报表，限池内码）
  SELECT ts_code, end_date, n_income_attr_p AS np, f_ann_date
  FROM (
    SELECT t.*, row_number() OVER (PARTITION BY ts_code, end_date
             ORDER BY f_ann_date DESC, update_flag DESC) rn
    FROM fin2.tsh_income t
    WHERE report_type = '1' AND ts_code IN ({codes})
      AND f_ann_date <= '{end}'
  ) WHERE rn = 1
),
ttm AS (                 -- 三段式 TTM：累计归母 + 上年年报 − 去年同期累计（三段齐全才算）
  SELECT k.ts_code, k.end_date, k.f_ann_date, k.np + y.np - l.np AS ttm
  FROM inc k
  JOIN inc y ON y.ts_code = k.ts_code
            AND y.end_date = CAST(CAST(substr(k.end_date,1,4) AS INT)-1 AS VARCHAR) || '1231'
  JOIN inc l ON l.ts_code = k.ts_code
            AND l.end_date = CAST(CAST(substr(k.end_date,1,4) AS INT)-1 AS VARCHAR) || substr(k.end_date,5)
),
ttmsq AS (               -- 错位 TTM（报告期序 lag1）+ 去年同期 TTM（同比分母）
  SELECT ts_code, end_date, f_ann_date, ttm, ttm_ly,
         lag(ttm) OVER (PARTITION BY ts_code ORDER BY end_date) AS ttm_lag
  FROM (
    SELECT a.ts_code, a.end_date, a.f_ann_date, a.ttm, b.ttm AS ttm_ly
    FROM ttm a
    LEFT JOIN ttm b ON b.ts_code = a.ts_code
      AND b.end_date = CAST(CAST(substr(a.end_date,1,4) AS INT)-1 AS VARCHAR) || substr(a.end_date,5)
  )
),
ev AS (                  -- 财报事件：生效日 = 公告日次一交易日（池内日历，8 位串比较）
  SELECT t.ts_code, min(c.d8) AS eff_date,
         arg_max(t.ttm,     t.end_date) AS ttm,
         arg_max(t.ttm_lag, t.end_date) AS ttm_lag,
         arg_max(CASE WHEN t.ttm_ly > 0 THEN t.ttm / t.ttm_ly - 1.0 END, t.end_date) AS ttm_yoy
  FROM ttmsq t JOIN cal c ON c.d8 > t.f_ann_date
  GROUP BY t.ts_code, t.f_ann_date
),
sh AS (                  -- 股本事件（资产负债表总股本，同去重口径 + PIT 上界）
  SELECT ts_code, end_date, total_share, f_ann_date
  FROM (
    SELECT t.*, row_number() OVER (PARTITION BY ts_code, end_date
             ORDER BY f_ann_date DESC, update_flag DESC) rn
    FROM fin2.tsh_balancesheet t
    WHERE ts_code IN ({codes})
      AND f_ann_date <= '{end}'
  ) WHERE rn = 1 AND total_share IS NOT NULL
),
sh_ev AS (
  SELECT t.ts_code, min(c.d8) AS eff_date, arg_max(t.total_share, t.end_date) AS total_share
  FROM sh t JOIN cal c ON c.d8 > t.f_ann_date
  GROUP BY t.ts_code, t.f_ann_date
)
SELECT p.ts_code, p.time,
       p.close_raw * s.total_share / e.ttm     AS pe_now,
       p.close_raw * s.total_share / e.ttm_lag AS pe_lag,
       p.close_raw * s.total_share / e.ttm
         - p.close_raw * s.total_share / e.ttm_lag AS diff,
       e.ttm_yoy
FROM read_parquet('{bars}') p
ASOF JOIN ev    e ON p.ts_code = e.ts_code AND p.d8 >= e.eff_date
ASOF JOIN sh_ev s ON p.ts_code = s.ts_code AND p.d8 >= s.eff_date
ORDER BY p.ts_code, p.time
