# -*- coding: utf-8 -*-
"""差额精确归因(动态):事实层 1min 行数 − 业务层 minute_1_adj 行数 的逐项对平

构成(互斥两类):
    ① NULL 价占位行(源固有,如 2026-09-11)
    ② 有价但该(标的,日)无因子 → build-biz 联表丢弃
判定:① + ② == 事实层行数 − 业务层行数 即完全对平。
(2026-09-21 去硬编码:原 3133/546,588 为 9/18 快照,数据前进后失效)
"""
import json
import sys
import time

import duckdb

BIZ = "F:/A-data/minute_v2.duckdb"
RAW = "F:/A-data/parquet_v2/1min/**/*.parquet"
FAC = "F:/A-data/parquet_v2/adj_factor/*.parquet"

con = duckdb.connect()
con.execute("SET threads=6")
con.execute("SET memory_limit='20GB'")
con.execute("SET preserve_insertion_order=false")

t0 = time.time()
n_all = con.execute(f"SELECT COUNT(*) FROM read_parquet('{RAW}')").fetchone()[0]
n_nullp = con.execute(
    f"SELECT COUNT(*) FROM read_parquet('{RAW}') "
    f"WHERE open IS NULL OR close IS NULL").fetchone()[0]
n_nofac, codes, pairs = con.execute(f"""
    WITH fac AS (SELECT DISTINCT ts_code,
                        CAST(strptime(trade_date, '%Y%m%d') AS DATE) AS d
                   FROM read_parquet('{FAC}'))
    SELECT COUNT(*), COUNT(DISTINCT m.ts_code),
           COUNT(DISTINCT m.ts_code || '|' || CAST(CAST(m.trade_time AS DATE) AS VARCHAR))
      FROM read_parquet('{RAW}') m
      LEFT JOIN fac f ON m.ts_code = f.ts_code AND CAST(m.trade_time AS DATE) = f.d
     WHERE m.open IS NOT NULL AND m.close IS NOT NULL AND f.d IS NULL""").fetchone()

con.execute(f"ATTACH '{BIZ}' AS biz (READ_ONLY)")
n_adj = con.execute("SELECT COUNT(*) FROM biz.minute_1_adj").fetchone()[0]

diff = n_all - n_adj
comp = n_nullp + n_nofac
print(f"事实层 1min      : {n_all:,} 行")
print(f"业务层 minute_1_adj: {n_adj:,} 行")
print(f"差额             : {diff:,} 行")
print(f"差额构成         : NULL价占位 {n_nullp:,} + 无因子 {n_nofac:,} = {comp:,} 行"
      f" / {codes} 只标的 / {pairs:,} 个(标的,日期)组合")
print(f"对账判定         : {'✓ 完全对平' if comp == diff else f'✗ 未对平,残差 {diff - comp:+,}'}"
      f"  ({time.time() - t0:.0f}s)")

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
print("无因子分布(前 10 只):")
for x in rows:
    print(f"   {x[0]:<12}{x[1]:>8,} 行   {x[2]} ~ {x[3]}")
con.close()
matched = comp == diff
if "--json" in sys.argv:
    print(json.dumps({
        "schema": 1, "ok": matched, "command": "缺口归因",
        "data": {"fact_rows": n_all, "biz_rows": n_adj, "delta": diff,
                 "null_price": n_nullp, "no_factor": n_nofac,
                 "matched": matched, "elapsed_s": round(time.time() - t0)},
    }, ensure_ascii=False))
sys.exit(0 if matched else 1)
