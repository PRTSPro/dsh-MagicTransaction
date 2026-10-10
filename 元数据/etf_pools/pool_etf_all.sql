-- etf_all：ETF 全量（真时点，2026-10-10）
-- 区间 = 每只基金的上市首根 K 线 → 开口（NULL=9999-12-31）。成员随时间真实增加 ⇒ pit=true
-- 用途：完整 ETF 池（做池研究/自选/基准），不做任何筛选；行业轮动用 etf_industry
-- 数据 = parquet_v2/etf（CHESHI 迁移）；刷新 = strategy.exe pool refresh etf_all
SELECT ts_code, CAST(min(trade_date) AS DATE) AS valid_from, CAST(NULL AS DATE) AS valid_to
FROM read_parquet('E:/A-data/parquet_v2/etf/etf_day/*.parquet')
GROUP BY ts_code
