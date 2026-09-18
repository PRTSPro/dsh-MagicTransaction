# -*- coding: utf-8 -*-
"""把元数据映射表写入业务库(修正:显式连接 minute_v2.duckdb)"""
import time
from pathlib import Path

import duckdb

DB = r"F:/A-data/minute_v2.duckdb"
META = Path(r"F:\A-data\元数据")
u = (META / "标的可用性.csv").as_posix()
g = (META / "缺因子清单.csv").as_posix()

t0 = time.time()
con = duckdb.connect(DB)                       # ← 关键:连到业务库
con.execute("SET threads=6")
con.execute(f"CREATE OR REPLACE TABLE stock_universe AS SELECT * FROM read_csv_auto('{u}')")
con.execute(f"CREATE OR REPLACE TABLE factor_gap AS SELECT * FROM read_csv_auto('{g}')")
for t in ("stock_universe", "factor_gap"):
    n = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    print(f"  {t}: {n:,} 行")
print("库内表:", [r[0] for r in con.execute(
    "SELECT table_name FROM duckdb_tables() WHERE database_name = current_database() ORDER BY 1"
).fetchall()])
con.close()
print(f"耗时 {time.time() - t0:.1f}s")
