-- 基础B2战法（b2_managed.py）衍生视图 —— bars="lake" 直连模式
-- 2026-10-01 全项目 review 补：原 b2_managed.py **没有 fin_sql**，而 `bars="lake"` 要求
-- CONFIG 声明它（sources.py::lake_ind_sql 守门）→ 该文件在直连改造（2026-09-28）后
-- **直接 bad_args 跑不动**，且无任何"已过期"标注（按名字看它最像 B2 正身，最容易踩）。
--
-- 与 b2_lowvol 用的 b2_ind.sql 的差别：**本视图额外输出价量列**（open/high/low/vol/amount）。
-- 原因：ctx._open_con 的 REQUIRES 校验要求**声明列全部**出现在 ind 视图里
-- （ctx.py:196-200），而 b2_managed 的 REQUIRES.fields 含 open/high/vol/amount。
--
--   ① 价量：直通 bars（双视图下 bars 的 open/high/low/close 是**后复权**信号价）
--   ② 均线与涨幅：ma5/10/20/30、pct_chg —— 现场窗口计算，配方与 b2_ind.sql 逐字一致
--   ③ KDJ(9,3,3) 的 J + ATR(14)：取指标库 ind_day（Rust build-ind 口径，与 bars 同尺度）
CREATE OR REPLACE VIEW ind AS
WITH b AS (
  SELECT ts_code, time, open, high, low, close, vol, amount,
         avg(close) OVER w5  AS ma5,
         avg(close) OVER w10 AS ma10,
         avg(close) OVER w20 AS ma20,
         avg(close) OVER w30 AS ma30,
         close / lag(close) OVER (PARTITION BY ts_code ORDER BY time) - 1 AS pct_chg
  FROM bars
  WINDOW w5  AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 4 PRECEDING AND CURRENT ROW),
         w10 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 9 PRECEDING AND CURRENT ROW),
         w20 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
         w30 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 29 PRECEDING AND CURRENT ROW)
)
SELECT b.ts_code, b.time, b.open, b.high, b.low, b.close, b.vol, b.amount,
       b.ma5, b.ma10, b.ma20, b.ma30, b.pct_chg,
       d.kdj_j, d.atr_14
FROM b
LEFT JOIN indlake.ind_day d
       ON d.ts_code = b.ts_code AND d.trade_date = b.time;
