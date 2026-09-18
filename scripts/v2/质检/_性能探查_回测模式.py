# -*- coding: utf-8 -*-
"""回测真实访问模式实测(事实层;业务层在建被锁,完成后再补)
模式 1 单年全市场扫描(时间窗 swept all symbols)
模式 2 单年全市场 + 复权 join(回测实际要的数据形态)
模式 3 单年全市场 5min 重采样(回测预处理典型操作)
模式 4 单只全历史(事实层无业务层时的代价)
"""
import time

import duckdb

con = duckdb.connect()
con.execute("SET threads=4")
con.execute("SET memory_limit='6GB'")

M2026 = "[" + ", ".join(
    f"'F:/A-data/parquet_v2/1min/2026-{m:02d}/data.parquet'" for m in range(1, 9)) + "]"
FAC26 = "['F:/A-data/parquet_v2/adj_factor/2026.parquet']"

CASES = [
    ("1 单年全市场扫描(8个月)", f"""
        SELECT COUNT(*), AVG(close) FROM read_parquet({M2026})"""),
    ("2 单年全市场+复权join", f"""
        SELECT COUNT(*), AVG(m.close * f.adj_factor)
          FROM read_parquet({M2026}) m
          JOIN (SELECT ts_code, CAST(strptime(trade_date,'%Y%m%d') AS DATE) AS d, adj_factor
                  FROM read_parquet({FAC26})) f
            ON m.ts_code = f.ts_code AND CAST(m.trade_time AS DATE) = f.d"""),
    ("3 单年全市场 5min 重采样", f"""
        SELECT ts_code, time_bucket(INTERVAL '5 min', trade_time) AS t5,
               arg_min(open, trade_time), max(high), min(low), arg_max(close, trade_time)
          FROM read_parquet({M2026})
         GROUP BY 1, 2"""),
    ("4 单只全历史(扫全部月文件)", """
        SELECT COUNT(*), AVG(close)
          FROM read_parquet('F:/A-data/parquet_v2/1min/**/*.parquet')
         WHERE ts_code='000014.SZ'"""),
]
for name, sql in CASES:
    t0 = time.perf_counter()
    try:
        r = con.execute(sql).fetchall()
        dt = time.perf_counter() - t0
        n = r[0][0] if r and r[0] else len(r)
        print(f"{name:<26}: {dt*1000:>9.0f} ms   返回 {n:,} 行")
    except Exception as e:
        print(f"{name:<26}: 失败 {str(e)[:70]}")
