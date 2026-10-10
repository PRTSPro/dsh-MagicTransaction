-- etf_industry_lc：行业池 ∩ 低量价相关（因子用于池构建的实验池，2026-10-10）
-- 动机：多因子选品在组合层被证伪（工作区/ETF轮动迁移_20261010/多因子ETF策略_20261010.md），
--       改问「把因子用在池层、策略层保持纯动量」是否有效。
-- 口径：与 pool_etf_industry.sql 完全同构，仅额外要求 月末快照处的 60 日量价相关 pvcorr60 处于当月池内下半区
--       （qlib158_corr60 在 ETF 两窗实测 reversed_strict ⇒ 低相关方向）。
SELECT ts_code, valid_from, valid_to FROM (
  SELECT ts_code, valid_from, valid_to, pvcorr,
         row_number() OVER (PARTITION BY valid_from, 行业 ORDER BY amt_med DESC, ts_code) AS rk,
         row_number() OVER (PARTITION BY valid_from ORDER BY pvcorr ASC, ts_code) AS pv_rk,
         count(*) OVER (PARTITION BY valid_from) AS pv_n,
         每类只数
  FROM (
    SELECT ts_code, valid_from, valid_to, amt_med, 行业, 每类只数, pvcorr,
           row_number() OVER (PARTITION BY valid_from, 行业, 索引键 ORDER BY amt_med DESC, ts_code) AS clone_rk
    FROM (
      SELECT s.ts_code AS ts_code, s.ym AS valid_from,
             CAST(s.ym + INTERVAL 1 MONTH - INTERVAL 1 DAY AS DATE) AS valid_to,
             s.amt_med AS amt_med, pv.pvcorr AS pvcorr, kw.行业 AS 行业, c.每类只数 AS 每类只数,
             coalesce(nullif(regexp_extract(b.name, '(中证.*|国证.*|上证.*|深证.*|科创.*|创业板.*|恒生.*|纳斯达克.*|标普.*|MSCI.*)$'), ''), b.name) AS 索引键,
             row_number() OVER (PARTITION BY s.ts_code, s.ym ORDER BY kw.优先级) AS pri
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
      CROSS JOIN (SELECT CAST(每类只数 AS INTEGER) AS 每类只数, * FROM read_csv_auto('E:/A-data/元数据/etf_pools/池标准.csv', header=true) WHERE 池名='etf_industry') c
      CROSS JOIN (SELECT max(trade_date) AS dmax FROM read_parquet('E:/A-data/parquet_v2/etf/etf_day/*.parquet')) ld
    LEFT JOIN (
      SELECT ts_code, CAST(date_trunc('month', trade_date) + INTERVAL 1 MONTH AS DATE) AS ym, pvcorr FROM (
        SELECT ts_code, trade_date, pvcorr,
               row_number() OVER (PARTITION BY ts_code, date_trunc('month', trade_date) ORDER BY trade_date DESC) AS rn
        FROM (
          SELECT ts_code, trade_date,
                 corr(close_adj, log(coalesce(vol, 0) + 1.0)) OVER w AS pvcorr
          FROM read_parquet('E:/A-data/parquet_v2/etf/etf_day/*.parquet')
          WINDOW w AS (PARTITION BY ts_code ORDER BY trade_date ROWS BETWEEN 59 PRECEDING AND CURRENT ROW)
        )
      ) WHERE rn = 1
    ) pv ON pv.ts_code = s.ts_code AND pv.ym = s.ym
      JOIN read_csv_auto('E:/A-data/元数据/etf_pools/行业关键词.csv', header=true) kw ON contains(b.name, kw.关键词)
      WHERE b.fund_type = c.基金类型
        AND s.amt_med >= c.最低均额元
        AND h.d0 <= s.ym - to_years(CAST(c.最低上市年数 AS INTEGER))
        AND s.ym <= ld.dmax
        AND NOT EXISTS (
          SELECT 1 FROM read_csv_auto('E:/A-data/元数据/etf_pools/排除关键词.csv', header=true) ex
          WHERE contains(b.name, ex.关键词) AND ex.类别 IN ('海外', '商品', '债券货币')
        )
    ) t1 WHERE t1.pri = 1
  ) t2 WHERE t2.clone_rk = 1
) t3 WHERE t3.rk <= t3.每类只数 AND t3.每类只数 > 0 AND t3.pv_rk <= greatest(1, CAST(ceil(t3.pv_n / 2.0) AS BIGINT))
