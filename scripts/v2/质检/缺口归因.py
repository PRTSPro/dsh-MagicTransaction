# -*- coding: utf-8 -*-
"""差额精确归因:行级 + 分布"""
import time

import duckdb

con = duckdb.connect()
con.execute("SET threads=6")
con.execute("SET memory_limit='20GB'")
con.execute("SET preserve_insertion_order=false")
RAW = "F:/A-data/parquet_v2/1min/**/*.parquet"
FAC = "F:/A-data/parquet_v2/adj_factor/*.parquet"

t0 = time.time()
r = con.execute(f"""
    WITH fac AS (SELECT DISTINCT ts_code,
                        CAST(strptime(trade_date, '%Y%m%d') AS DATE) AS d
                   FROM read_parquet('{FAC}'))
    SELECT COUNT(*) AS rows_missing,
           COUNT(DISTINCT m.ts_code) AS codes,
           COUNT(DISTINCT m.ts_code || '|' || CAST(CAST(m.trade_time AS DATE) AS VARCHAR)) AS pairs
      FROM read_parquet('{RAW}') m
      LEFT JOIN fac f ON m.ts_code = f.ts_code AND CAST(m.trade_time AS DATE) = f.d
     WHERE m.open IS NOT NULL AND m.close IS NOT NULL AND f.d IS NULL""").fetchone()
print(f"「有价但当日无因子」: {r[0]:,} 行 / {r[1]} 只标的 / {r[2]:,} 个(标的,日期)组合"
      f"  ({time.time() - t0:.0f}s)")
print(f"加 NULL 占位 3,133 = {r[0] + 3133:,}  vs 业务层差额 546,588  →",
      "✓ 完全对平" if r[0] + 3133 == 546588 else f"✗ 差 {546588 - r[0] - 3133:,}")

rows = con.execute(f"""
    WITH fac AS (SELECT DISTINCT ts_code,
                        CAST(strptime(trade_date, '%Y%m%d') AS DATE) AS d
                   FROM read_parquet('{FAC}'))
    SELECT m.ts_code, COUNT(*) AS n,
           MIN(CAST(m.trade_time AS DATE)) AS d0, MAX(CAST(m.trade_time AS DATE)) AS d1
      FROM read_parquet('{RAW}') m
      LEFT JOIN fac f ON m.ts_code = f.ts_code AND CAST(m.trade_time AS DATE) = f.d
     WHERE m.open IS NOT NULL AND m.close IS NOT NULL AND f.d IS NULL
     GROUP BY 1 ORDER BY n DESC LIMIT 10""").fetchall()
print("分布(前 10 只):")
for x in rows:
    print(f"   {x[0]:<12}{x[1]:>8,} 行   {x[2]} ~ {x[3]}")
