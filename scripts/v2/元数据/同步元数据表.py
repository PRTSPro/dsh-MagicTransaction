# -*- coding: utf-8 -*-
"""把元数据映射表写入业务层 lake(2026-09-28 起;原 minute_v2.duckdb 已退役)"""
import time
from pathlib import Path

import duckdb

# 2026-09-28 DuckLake 切换:业务层 = ducklake(catalog+data)
META = Path(r"F:\A-data\元数据")
u = (META / "标的可用性.csv").as_posix()
g = (META / "缺因子清单.csv").as_posix()

# 2026-09-28 DuckLake 切换:业务层 = ducklake(catalog+data,目录必须 WAL)
t0 = time.time()
con = duckdb.connect()
con.execute("LOAD ducklake")
con.execute("LOAD sqlite")
con.execute("ATTACH 'ducklake:sqlite:F:/A-data/ducklake/catalog.db' AS biz "
            "(DATA_PATH 'F:/A-data/ducklake/data')")
con.execute("USE biz")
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
