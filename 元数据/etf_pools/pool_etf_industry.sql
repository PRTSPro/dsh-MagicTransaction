-- etf_industry：ETF 行业轮动候选（2026-10-10 修订：先归类 -> 同指数去重 -> 每类前N）
-- 继承 etf_liquid 成员（先刷新 liquid 再刷新本池）；排除词只取 类别 in (海外,商品,债券货币)
-- 宽基不再靠关键词排除 —— 归不了行业的自然被挡在外面（避免"中证800汽车与零部件"这类误伤）
SELECT ts_code FROM (
  SELECT ts_code, 行业, 每类只数,
         row_number() OVER (PARTITION BY 行业 ORDER BY amt_med DESC, ts_code) AS rk
  FROM (
    SELECT ts_code, 行业, amt_med, 每类只数,
           row_number() OVER (PARTITION BY 行业, 索引键 ORDER BY amt_med DESC, ts_code) AS clone_rk
    FROM (
      SELECT m.ts_code AS ts_code, kw.行业 AS 行业, l.amt_med AS amt_med, c.每类只数 AS 每类只数,
             coalesce(nullif(regexp_extract(b.name, '(中证.*|国证.*|上证.*|深证.*|科创.*|创业板.*|恒生.*|纳斯达克.*|标普.*|MSCI.*)$'), ''), b.name) AS 索引键,
             row_number() OVER (PARTITION BY m.ts_code ORDER BY kw.优先级) AS pri
      FROM pool_members m
      JOIN read_parquet('E:/A-data/parquet_v2/etf/etf_basic.parquet') b ON b.ts_code = m.ts_code
      JOIN (
        SELECT ts_code, median(amount) AS amt_med
        FROM read_parquet('E:/A-data/parquet_v2/etf/etf_day/*.parquet') GROUP BY ts_code
      ) l ON l.ts_code = m.ts_code
      CROSS JOIN (SELECT CAST(每类只数 AS INTEGER) AS 每类只数
                  FROM read_csv_auto('E:/A-data/元数据/etf_pools/池标准.csv', header=true)
                  WHERE 池名='etf_industry') c
      JOIN read_csv_auto('E:/A-data/元数据/etf_pools/行业关键词.csv', header=true) kw
        ON contains(b.name, kw.关键词)
      WHERE m.pool = 'etf_liquid'
        AND NOT EXISTS (
          SELECT 1 FROM read_csv_auto('E:/A-data/元数据/etf_pools/排除关键词.csv', header=true) ex
          WHERE contains(b.name, ex.关键词) AND ex.类别 IN ('海外', '商品', '债券货币')
        )
    ) t1 WHERE t1.pri = 1
  ) t2 WHERE t2.clone_rk = 1
) t3 WHERE t3.rk <= t3.每类只数 AND t3.每类只数 > 0
