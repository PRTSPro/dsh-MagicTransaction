-- 口径正本：财务时点事件视图（event-sourced PIT，2026-09-28 直连改造）
-- 消费方式：会话级 CREATE VIEW（sources._apply_point_views 统一应用，不入库、零存储、零刷新）。
-- 依赖：会话须先 ATTACH 业务层 AS biz（ducklake）与财务库 AS fin2（tsh_*）。
--
-- 设计（对旧 fin-sql 快照口径的三点修正，对拍差异来源）：
--   1. 多版本事件流：tsh_* 的每个 (报告期, 公告日) 版本都是独立事件，TTM 三段/滞后/同比
--      一律取「公告当时已知」的最新版本（ASOF JOIN f_ann_date <= 事件公告日）——
--      旧口径按导出日去重，区间内的更正公告与"年报晚于一季报公告"两类前视就此消除
--      （旧已知陷阱 P0-9 残留的完整修复，即当时留待的"策略轮口径重构"）。
--   2. 严格报告期相邻：ttm_lag/同比分母按报告期序列精确匹配（0331←上一年1231，其余←上季），
--      报告期缺失时为 NULL（旧 lag OVER 会跳档取更早期）。
--   3. 日历取业务层全史交易日（day_adj DISTINCT），事件生效日 = 公告日次一交易日；
--      同一生效日多事件取（公告日, 报告期）最新——保 ASOF 右侧键唯一（确定性要求）。
--   4. 🔴「缺失为 NULL」必须用 **ASOF LEFT JOIN**（2026-10-03 review C-3）：inner ASOF 是
--      「丢弃无匹配的左行」，不是把右列置 NULL —— 实测 inner 把 ttm 309,606 行砍到
--      ly 254,774 行（丢 54,832 = 17.7%），消费侧 ASOF 随即为缺行**沿用上一期事件**
--      （TTM 偏差中位 22.7%，1,747 个事件连更早事件都没有 ⇒ 静默无信号）。
--   5. 同公告日多报告期取最新时用 `first(x ORDER BY end_date DESC)` 而非 `arg_max`：
--      **arg_max 忽略 NULL**，最新期 ttm_lag/ttm_yoy 为 NULL 时会**借更早报告期的值**
--      （2026-10-03 review FIN-04 实测 793 行 yoy 与同行 ttm 不同期，149 行能过 ttm_yoy>0 门槛）。
-- 日期口径全链路 8 位串（tsh_* 原生形态，与 d8 同构；已知陷阱：横线日期严禁混比）。

CREATE OR REPLACE VIEW fin_ttm_ev AS
WITH v AS (              -- 版本流：同(码,报告期,公告日)取最新 update_flag
  SELECT ts_code, end_date, f_ann_date,
         arg_max(n_income_attr_p, update_flag) AS np
  FROM fin2.tsh_income
  WHERE report_type = '1'
    AND f_ann_date IS NOT NULL AND end_date IS NOT NULL AND n_income_attr_p IS NOT NULL
  GROUP BY ts_code, end_date, f_ann_date
),
seg_y AS (               -- 上年年报段（公告当时已知）：TTM = 累计 + 上年年报 − 去年同期
  SELECT e.ts_code, e.end_date, e.f_ann_date, e.np, y.np AS np_y
  FROM v e ASOF JOIN v y
    ON y.ts_code = e.ts_code
   AND y.end_date = CAST(CAST(substr(e.end_date, 1, 4) AS INT) - 1 AS VARCHAR) || '1231'
   AND y.f_ann_date <= e.f_ann_date
),
seg_l AS (               -- 去年同期累计段（公告当时已知）
  SELECT s.ts_code, s.end_date, s.f_ann_date, s.np, s.np_y, l.np AS np_l
  FROM seg_y s ASOF JOIN v l
    ON l.ts_code = s.ts_code
   AND l.end_date = CAST(CAST(substr(s.end_date, 1, 4) AS INT) - 1 AS VARCHAR) || substr(s.end_date, 5)
   AND l.f_ann_date <= s.f_ann_date
),
ttm AS (                 -- 三段齐全才算（与旧口径一致）
  SELECT ts_code, end_date, f_ann_date, np + np_y - np_l AS ttm
  FROM seg_l WHERE np_y IS NOT NULL AND np_l IS NOT NULL
),
lag_p AS (               -- 上一报告期 TTM（公告当时已知；严格相邻，缺失为 NULL）
  -- ⚠️ LEFT：inner ASOF 会丢行而非置 NULL（见头注 4），缺行会让消费侧沿用上一期（C-3）
  SELECT t.ts_code, t.end_date, t.f_ann_date, t.ttm, p.ttm AS ttm_lag
  FROM ttm t ASOF LEFT JOIN ttm p
    ON p.ts_code = t.ts_code
   AND p.end_date = CASE substr(t.end_date, 5)
        WHEN '0331' THEN CAST(CAST(substr(t.end_date, 1, 4) AS INT) - 1 AS VARCHAR) || '1231'
        WHEN '0630' THEN substr(t.end_date, 1, 4) || '0331'
        WHEN '0930' THEN substr(t.end_date, 1, 4) || '0630'
        ELSE             substr(t.end_date, 1, 4) || '0930' END
   AND p.f_ann_date <= t.f_ann_date
),
ly AS (                  -- 去年同期 TTM（同比分母，公告当时已知）
  -- ⚠️ 同样必须 LEFT（理由同上）；同比在此处算好，供 ev1 严格取「最新报告期」用
  SELECT g.ts_code, g.end_date, g.f_ann_date, g.ttm, g.ttm_lag, k.ttm AS ttm_ly,
         CASE WHEN k.ttm > 0 THEN g.ttm / k.ttm - 1.0 END AS ttm_yoy
  FROM lag_p g ASOF LEFT JOIN ttm k
    ON k.ts_code = g.ts_code
   AND k.end_date = CAST(CAST(substr(g.end_date, 1, 4) AS INT) - 1 AS VARCHAR) || substr(g.end_date, 5)
   AND k.f_ann_date <= g.f_ann_date
),
ev1 AS (                 -- 事件化：同公告日多报告期取最新报告期
  -- ⚠️ first(...ORDER BY) 而非 arg_max：arg_max 忽略 NULL ⇒ 最新期缺失时借更早期值（FIN-04）
  SELECT ts_code, f_ann_date,
         first(end_date ORDER BY end_date DESC) AS end_date,
         first(ttm      ORDER BY end_date DESC) AS ttm,
         first(ttm_lag  ORDER BY end_date DESC) AS ttm_lag,
         first(ttm_yoy  ORDER BY end_date DESC) AS ttm_yoy
  FROM ly GROUP BY ts_code, f_ann_date
),
cal AS (                 -- 业务层全史交易日（8 位串）
  SELECT DISTINCT strftime(trade_date, '%Y%m%d') AS d8 FROM biz.day_adj
),
ev2 AS (                 -- 生效日 = 公告日次一交易日
  SELECT e.ts_code, min(c.d8) AS eff_date, e.end_date, e.f_ann_date,
         e.ttm, e.ttm_lag, e.ttm_yoy
  FROM ev1 e JOIN cal c ON c.d8 > e.f_ann_date
  GROUP BY e.ts_code, e.f_ann_date, e.end_date, e.ttm, e.ttm_lag, e.ttm_yoy
)
SELECT ts_code, eff_date, ttm, ttm_lag, ttm_yoy
FROM (SELECT *, row_number() OVER (PARTITION BY ts_code, eff_date
              ORDER BY f_ann_date DESC, end_date DESC) AS rn FROM ev2)
WHERE rn = 1;            -- 同生效日去重（ASOF 右侧键唯一）

CREATE OR REPLACE VIEW fin_share_ev AS
WITH v AS (              -- 股本版本流（资产负债表总股本）
  SELECT ts_code, end_date, f_ann_date,
         arg_max(total_share, update_flag) AS total_share
  FROM fin2.tsh_balancesheet
  WHERE f_ann_date IS NOT NULL AND end_date IS NOT NULL AND total_share IS NOT NULL
  GROUP BY ts_code, end_date, f_ann_date
),
ev1 AS (                 -- 同公告日多报告期取最新
  SELECT ts_code, f_ann_date, arg_max(total_share, end_date) AS total_share
  FROM v GROUP BY ts_code, f_ann_date
),
cal AS (
  SELECT DISTINCT strftime(trade_date, '%Y%m%d') AS d8 FROM biz.day_adj
),
ev2 AS (
  SELECT e.ts_code, min(c.d8) AS eff_date, e.f_ann_date, e.total_share
  FROM ev1 e JOIN cal c ON c.d8 > e.f_ann_date
  GROUP BY e.ts_code, e.f_ann_date, e.total_share
)
SELECT ts_code, eff_date, total_share
FROM (SELECT *, row_number() OVER (PARTITION BY ts_code, eff_date
              ORDER BY f_ann_date DESC) AS rn FROM ev2)
WHERE rn = 1;
