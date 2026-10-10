-- etf_liquid：ETF 可交易全集（真时点，2026-10-10 定稿）
-- 口径 = 每月末用「只用当时及以前数据」的 120 日滚动成交额中位额做快照，次月 1 日生效、当月末止
--        （月度重选；区间真实变化 ⇒ pool refresh 自动 pit=true）
-- 参数 = 元数据/etf_pools/池标准.csv 的 池名=etf_liquid 行（类型/均额/上市年限）——改 CSV 后重跑 refresh
-- 数据 = parquet_v2/etf（CHESHI 迁移；单位已归一 vol=股 amount=元）
-- 注意：规则 SQL 必须字面以 SELECT 开头（本仓 Rust 侧校验，WITH 会被拒）；3 列契约 = ts_code,valid_from,valid_to
SELECT s.ts_code, s.ym AS valid_from,
       CAST(s.ym + INTERVAL 1 MONTH - INTERVAL 1 DAY AS DATE) AS valid_to
FROM (
      SELECT ts_code, CAST(date_trunc('month', trade_date) + INTERVAL 1 MONTH AS DATE) AS ym, med AS amt_med
      FROM (
        SELECT ts_code, trade_date,
               median(amount) OVER (PARTITION BY ts_code ORDER BY trade_date
                                    RANGE BETWEEN INTERVAL 120 DAY PRECEDING AND CURRENT ROW) AS med,
               row_number() OVER (PARTITION BY ts_code, date_trunc('month', trade_date)
                                  ORDER BY trade_date DESC) AS rn
        FROM read_parquet('E:/A-data/parquet_v2/etf/etf_day/*.parquet')
      ) WHERE rn = 1
    ) s
JOIN read_parquet('E:/A-data/parquet_v2/etf/etf_basic.parquet') b ON b.ts_code = s.ts_code
JOIN (
  SELECT ts_code, min(trade_date) AS d0
  FROM read_parquet('E:/A-data/parquet_v2/etf/etf_day/*.parquet') GROUP BY ts_code
) h ON h.ts_code = s.ts_code
CROSS JOIN (SELECT * FROM read_csv_auto('E:/A-data/元数据/etf_pools/池标准.csv', header=true) WHERE 池名='etf_liquid') c
CROSS JOIN (SELECT max(trade_date) AS dmax FROM read_parquet('E:/A-data/parquet_v2/etf/etf_day/*.parquet')) ld
WHERE b.fund_type = c.基金类型
  AND s.amt_med >= c.最低均额元
  AND h.d0 <= s.ym - to_years(CAST(c.最低上市年数 AS INTEGER))
  AND s.ym <= ld.dmax
