-- B2 战法衍生视图（bars="lake" 直连模式；ctx 建 ind 视图，策略 SQL JOIN bars）
-- 提供两类列（直连模式下 REQUIRES.fields 校的就是本视图的列）：
--   ① 均线与涨幅：ma5/10/20/30、pct_chg —— 现场窗口计算，配方与 B2 原导出脚本逐字一致
--      （简单均线 ROWS BETWEEN n-1 PRECEDING；pct_chg = close/lag(close) − 1）；
--   ② KDJ(9,3,3) 的 J 值 + ATR(14) —— 直接取指标库 ind_day（Rust build-ind 口径、基于
--      day_adj 后复权收盘，与 bars 的 close 同尺度；双视图下**不做 f_end 缩放**——旧缩放环节已删除）。
-- 成分过滤不在这里做：由框架物化的 bars.in_universe 承担
--   （CONFIG universe=["pool:b2_lowvol_800"] + universe_mode="daily"）。
-- 预热：bars 起点须早于下单窗口 ≥30 个交易日（CONFIG["bars_start"]）。
CREATE OR REPLACE VIEW ind AS
WITH b AS (
  SELECT ts_code, time, close,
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
SELECT b.ts_code, b.time, b.close, b.ma5, b.ma10, b.ma20, b.ma30, b.pct_chg,
       d.kdj_j, d.atr_14
FROM b
LEFT JOIN indlake.ind_day d
       ON d.ts_code = b.ts_code AND d.trade_date = b.time;
