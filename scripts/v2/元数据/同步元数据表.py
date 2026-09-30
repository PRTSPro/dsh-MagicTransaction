# -*- coding: utf-8 -*-
"""把元数据映射表写入业务层 lake(2026-09-28 起;原 minute_v2.duckdb 已退役)"""
_KNOWN_FLAGS = ("--table", "--json")   # CLI 参数白名单（2026-09-30 审计 P0-2）

# CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
# （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
import os as _os_cli, sys as _sys_cli
_sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
from _cli import guard_argv as _guard_argv
_guard_argv(_KNOWN_FLAGS, __doc__, value_flags=('--table',), command='同步元数据表',
            allow_positional=False)

import json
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
SRC = {"stock_universe": u, "factor_gap": g}   # --table 可选值（2026-09-30 CLI 审计 P1-6）
if "--table" in _sys_cli.argv:
    _want = _sys_cli.argv[_sys_cli.argv.index("--table") + 1]
    sel = ["stock_universe", "factor_gap"] if _want == "all" else \
        [x.strip() for x in _want.split(",") if x.strip()]
    _bad = [x for x in sel if x not in SRC]
    if _bad:
        print(f"bad_args: --table 未知表 {','.join(_bad)}（可选 stock_universe|factor_gap|all）",
              file=_sys_cli.stderr)
        raise SystemExit(2)
else:
    sel = ["stock_universe", "factor_gap"]
counts = {}
for t in sel:
    con.execute(f"CREATE OR REPLACE TABLE {t} AS SELECT * FROM read_csv_auto('{SRC[t]}')")
    counts[t] = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    print(f"  {t}: {counts[t]:,} 行")
print("库内表:", [r[0] for r in con.execute(
    "SELECT table_name FROM duckdb_tables() WHERE database_name = current_database() ORDER BY 1"
).fetchall()])
con.close()
print(f"耗时 {time.time() - t0:.1f}s")
if "--json" in _sys_cli.argv:
    print(json.dumps({"schema": 1, "ok": True, "command": "同步元数据表",
                      "data": {"tables": counts, "elapsed_s": round(time.time() - t0, 1)}}))
