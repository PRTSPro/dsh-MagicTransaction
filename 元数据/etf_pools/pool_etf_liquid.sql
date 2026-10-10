-- etf_liquid：ETF 可交易全集（2026-10-10 修订：本池不做宽基/海外排除，只过滤 类型+流动性+年限）
-- 参数：元数据/etf_pools/池标准.csv（池名=etf_liquid 行）；数据：parquet_v2/etf（单位已归一 vol=股 amount=元）
-- 刷新：strategy.exe pool refresh etf_liquid
SELECT b.ts_code
FROM read_parquet('E:/A-data/parquet_v2/etf/etf_basic.parquet') b
JOIN (
  SELECT x.ts_code, median(x.amount) AS amt_med
  FROM read_parquet('E:/A-data/parquet_v2/etf/etf_day/*.parquet') x
  CROSS JOIN (SELECT max(trade_date) AS d FROM read_parquet('E:/A-data/parquet_v2/etf/etf_day/*.parquet')) ld2
  WHERE x.trade_date >= ld2.d - to_days(CAST((SELECT 流动性窗口天数 FROM read_csv_auto('E:/A-data/元数据/etf_pools/池标准.csv', header=true) WHERE 池名='etf_liquid') AS INTEGER))
  GROUP BY x.ts_code
) l ON l.ts_code = b.ts_code
JOIN (
  SELECT ts_code, min(trade_date) AS d0
  FROM read_parquet('E:/A-data/parquet_v2/etf/etf_day/*.parquet') GROUP BY ts_code
) h ON h.ts_code = b.ts_code
CROSS JOIN (SELECT * FROM read_csv_auto('E:/A-data/元数据/etf_pools/池标准.csv', header=true) WHERE 池名='etf_liquid') c
CROSS JOIN (SELECT max(trade_date) AS d FROM read_parquet('E:/A-data/parquet_v2/etf/etf_day/*.parquet')) ld
WHERE b.fund_type = c.基金类型
  AND l.amt_med >= c.最低均额元
  AND h.d0 <= ld.d - to_years(CAST(c.最低上市年数 AS INTEGER))
