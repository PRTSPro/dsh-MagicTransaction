# -*- coding: utf-8 -*-
"""
建立 DuckDB 查询入口 (视图方式, 不复制数据)
===========================================
生成 F:\\A-data\\minute.duckdb, 内含指向 Parquet 的视图:
    minute_1 / minute_5 / minute_15 / minute_30 / minute_60
    以及 basic_stock (标的清单) / trade_calendar (交易日历)

用法: python 建立查询入口.py [--check]
      默认跳过自检(全表 COUNT(*) 要扫全库, 数亿行需数分钟);
      加 --check 才做逐视图自检
"""
import os, argparse
from pathlib import Path
import duckdb
import pandas as pd

_ap = argparse.ArgumentParser()
_ap.add_argument("--check", action="store_true", help="建完后对每个视图做全表自检(慢)")
_args = _ap.parse_args()

DIR = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(DIR, "11_建库_结果.txt")
lines = []
def w(s=""):
    lines.append(str(s))
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

ROOT = Path(r"F:\A-data")
DB = ROOT / "minute.duckdb"
META = ROOT / "元数据"

w("=" * 92)
w("建立 DuckDB 查询入口")
w("=" * 92)

con = duckdb.connect(str(DB))
w(f"  库文件: {DB}")

# ---- 视图: 各频率 ----
for freq, view in [("1min", "minute_1"), ("5min", "minute_5"), ("15min", "minute_15"),
                   ("30min", "minute_30"), ("60min", "minute_60")]:
    p = ROOT / "parquet" / freq
    n = len(list(p.glob("*.parquet"))) if p.exists() else 0
    if n == 0:
        w(f"  {view:<12s} 跳过 (无数据, 目录 {p})")
        continue
    # 通配符用 9 个字符 + .parquet：只匹配正式文件，
    # 避开主拉取器的临时文件 <code>.parquet.tmp.parquet（glob 展开与读取之间被 rename 会报 IO Error）
    glob = str(p / "?????????.parquet").replace("\\", "/")
    con.execute(f"""
        CREATE OR REPLACE VIEW {view} AS
        SELECT * FROM read_parquet('{glob}', union_by_name=true)
    """)
    w(f"  {view:<12s} 已建视图 -> {n} 个 parquet")

# ---- 元数据表 ----
for name, csv in [("basic_stock", "全量标的_含退市.csv"),
                  ("trade_calendar", "交易日历.csv"),
                  ("pull_plan", "拉取计划_明细.csv")]:
    f = META / csv
    if f.exists():
        df = pd.read_csv(f)
        con.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT * FROM df")
        w(f"  {name:<16s} {len(df):>8,} 行")
    else:
        w(f"  {name:<16s} 跳过 (缺 {csv})")

# ---- 自检(默认跳过: 全表 COUNT(*) 要扫全库, 数亿行需数分钟) ----
if _args.check:
    w("")
    w("-" * 92)
    w("自检 (--check)")
    w("-" * 92)
    con.execute("PRAGMA preserve_insertion_order=false")
    for v in ["minute_1", "minute_5", "minute_15", "minute_30", "minute_60"]:
        try:
            r = con.execute(f"SELECT COUNT(*) AS n, MIN(trade_time), MAX(trade_time) FROM {v}").fetchone()
            w(f"  {v:<12s} {r[0]:>14,} 行   {r[1]} ~ {r[2]}")
        except Exception as e:
            w(f"  {v:<12s} [未就绪] {str(e)[:80]}")
else:
    w("")
    w("-" * 92)
    w("自检已跳过（默认）。轻量校验：逐视图取 1 行确认可查询")
    w("-" * 92)
    for v in ["minute_1", "minute_5", "minute_15", "minute_30", "minute_60"]:
        try:
            r = con.execute(f"SELECT * FROM {v} LIMIT 1").fetchall()
            w(f"  {v:<12s} 可查询 ✓  ({len(r)} 行样本)")
        except Exception as e:
            w(f"  {v:<12s} [未就绪] {str(e)[:80]}")

w("")
w("  表/视图清单:")
for r in con.execute("SHOW TABLES").fetchdf()["name"].tolist():
    w(f"    {r}")

con.close()
w("")
w("=" * 92)
w("查询示例:")
w("  import duckdb")
w("  con = duckdb.connect(r'F:\\A-data\\minute.duckdb')")
w("  con.execute(\"SELECT * FROM minute_15 WHERE ts_code='600519.SH' ORDER BY trade_time DESC LIMIT 10\").fetchdf()")
print("done")
