-- ETF 轮动专属 ind 视图（bars="etf"，2026-10-10 新增）
-- 契约：策略 REQUIRES.fields 的每一列都必须出现在本视图里（ctx.py 校验）；
--       bars 原生列（close/amount/raw_*/adj_factor/vol）由 bars 视图提供，这里补齐指标列。
-- 口径：全部基于 **后复权 close**（bars 的 open/high/low/close = raw × adj_factor），
--       与 CHESHI 原策略的 adj_nav 复权口径同层（比例不变 ⇒ 动量/均线判定等价）。
CREATE OR REPLACE VIEW ind AS
SELECT b.ts_code, b.time,
       b.close, b.close_raw, b.adj_factor, b.vol, b.amount,
       avg(b.close) OVER w5  AS ma5,
       avg(b.close) OVER w20 AS ma20,
       avg(b.close) OVER w30 AS ma30,
       b.close / nullif(lag(b.close, 20) OVER (PARTITION BY b.ts_code ORDER BY b.time), 0) - 1.0 AS mom20,
       g.idx_close, g.idx_ma30, g.gate_ok
FROM bars b
LEFT JOIN (
  -- 市场闸门（原策略：沪深300 收盘跌破 MA30 -> 清仓且不开新仓）。
  -- 为什么在这里算：manage 路径下 ctx 只装 ind 快照、没有 idx 前缀；
  -- 而 ind 快照在 build_ind_env 环境里物化，那里 idx 已挂载。
  -- ⚠️ 闸门周期写死 30（= 原策略 gate_ma_period）；改周期要同时改本文件。
  SELECT CAST(trade_date AS TIMESTAMP) AS time,
         close AS idx_close,
         avg(close) OVER (ORDER BY trade_date ROWS BETWEEN 29 PRECEDING AND CURRENT ROW) AS idx_ma30,
         (close > avg(close) OVER (ORDER BY trade_date
                          ROWS BETWEEN 29 PRECEDING AND CURRENT ROW)) AS gate_ok
  FROM idx.idx_day WHERE ts_code = '000300.SH'
) g ON g.time = b.time
WINDOW w5  AS (PARTITION BY b.ts_code ORDER BY b.time ROWS BETWEEN 4  PRECEDING AND CURRENT ROW),
       w20 AS (PARTITION BY b.ts_code ORDER BY b.time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
       w30 AS (PARTITION BY b.ts_code ORDER BY b.time ROWS BETWEEN 29 PRECEDING AND CURRENT ROW)
