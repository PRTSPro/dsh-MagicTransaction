# -*- coding: utf-8 -*-
"""T4 验收 + 性能矩阵:业务层(minute_v2.duckdb) vs 事实层(parquet_v2)

验收:行数对账 / import_log 完整性 / 复权值抽查
矩阵:6 类查询 × 2 层,各跑 2 轮(第一轮冷、第二轮热),报告命中行数

用法: F:/A-data/.venv/Scripts/python.exe -u bench_matrix.py
"""
import time
from pathlib import Path

import duckdb

BIZ = "F:/A-data/minute_v2.duckdb"
RAW_ALL = "F:/A-data/parquet_v2/1min/**/*.parquet"
RAW_DAY = "F:/A-data/parquet_v2/1min/2026-09/2026-09-17.parquet"
M2026 = ("[" + ", ".join(
    f"'F:/A-data/parquet_v2/1min/2026-{m:02d}/data.parquet'" for m in range(1, 9)) + "]")
FAC26 = "['F:/A-data/parquet_v2/adj_factor/2026.parquet']"
CODE = "000014.SZ"          # 长历史标的(103 万根)
OUT = Path(r"F:\A-data\_state\质检")

lines = []


def w(s=""):
    print(s, flush=True)
    lines.append(s)


def conn(attach_biz=False):
    c = duckdb.connect()
    c.execute("SET threads=6")
    c.execute("SET memory_limit='10GB'")
    if attach_biz:
        c.execute(f"ATTACH '{BIZ}' AS biz (READ_ONLY)")
    return c


def timed(c, sql, label):
    t0 = time.perf_counter()
    r = c.execute(sql).fetchall()
    dt = time.perf_counter() - t0
    n = r[0][0] if len(r) == 1 and isinstance(r[0][0], int) and "COUNT" in sql.upper() else len(r)
    return dt, n


w("=" * 78)
w(f"T4 验收 + 性能矩阵   {time.strftime('%Y-%m-%d %H:%M:%S')}")
w("=" * 78)

# ============ 〇、库内容(到底存了什么) ============
w("\n【〇、业务库内容】")
c = conn(attach_biz=True)
w(f"  文件: {BIZ}  {Path(BIZ).stat().st_size / 1024**3:.2f} GB")
objs = c.execute("""
    SELECT table_name, estimated_size FROM duckdb_tables()
     WHERE database_name='biz' ORDER BY table_name""").fetchall()
for t, _ in objs:
    n = c.execute(f"SELECT COUNT(*) FROM biz.{t}").fetchone()[0]
    w(f"  表 {t}: {n:,} 行")
    for col in c.execute(f"DESCRIBE biz.{t}").fetchall():
        w(f"      {col[0]:<12}{col[1]}")
for (v,) in c.execute("SELECT view_name FROM duckdb_views() "
                      "WHERE database_name='biz' ORDER BY 1").fetchall():
    w(f"  视图 {v}")
w("  --- 表 minute_1_adj 抽样 5 行 ---")
for r in c.execute("SELECT * FROM biz.minute_1_adj ORDER BY ts_code, trade_time LIMIT 5").fetchall():
    w(f"      {r}")
w("  --- import_log 尾部 3 条 ---")
for r in c.execute("SELECT * FROM biz.import_log ORDER BY trade_date DESC LIMIT 3").fetchall():
    w(f"      {r}")

# ============ 一、验收 ============
w("\n【一、验收:与事实层对账】")
biz_n, biz_codes, t_min, t_max = c.execute(
    "SELECT COUNT(*), COUNT(DISTINCT ts_code), MIN(trade_time), MAX(trade_time) "
    "FROM biz.minute_1_adj").fetchone()
w(f"  业务层 minute_1_adj: {biz_n:,} 行 / {biz_codes:,} 标的 / {t_min} ~ {t_max}")

raw_n = c.execute(f"SELECT COUNT(*) FROM read_parquet('{RAW_ALL}')").fetchone()[0]
w(f"  事实层 原始:        {raw_n:,} 行")
w(f"  差额:               {raw_n - biz_n:,} 行(预期 = NULL价占位 3,133 + 无因子标的行)")


def diff_check():
    nullp = c.execute(f"SELECT COUNT(*) FROM read_parquet('{RAW_ALL}') "
                      f"WHERE open IS NULL OR close IS NULL").fetchone()[0]
    nofac = c.execute(f"""
        SELECT COUNT(*) FROM read_parquet('{RAW_ALL}') m
         WHERE m.open IS NOT NULL AND m.ts_code NOT IN (
               SELECT DISTINCT ts_code FROM read_parquet('F:/A-data/parquet_v2/adj_factor/*.parquet'))""").fetchone()[0]
    return nullp, nofac


nullp, nofac = diff_check()
w(f"  差额构成:           NULL占位 {nullp:,} + 无因子标的 {nofac:,} = {nullp + nofac:,}")
w(f"  对账判定:           {'✓ 完全一致' if nullp + nofac == raw_n - biz_n else '✗ 不一致!'}")

log_n, log_sum = c.execute("SELECT COUNT(*), SUM(rows) FROM biz.import_log").fetchone()
w(f"  import_log:         {log_n:,} 条 / 合计 {log_sum:,} 行 "
  f"({'✓ 与表一致' if log_sum == biz_n else '✗ 与表不一致'})")

# 复权值抽查
sp = c.execute(f"""
    WITH raw AS (SELECT * FROM read_parquet('{RAW_DAY}')
                  WHERE ts_code='600519.SH' AND trade_time >= '2026-09-17 09:30:00' LIMIT 3),
         f AS (SELECT CAST(strptime(trade_date,'%Y%m%d') AS DATE) AS d, adj_factor
                 FROM read_parquet('F:/A-data/parquet_v2/adj_factor/2026.parquet')
                WHERE ts_code='600519.SH')
    SELECT COUNT(*) FROM raw JOIN f ON CAST(raw.trade_time AS DATE)=f.d
      JOIN biz.minute_1_adj b USING (ts_code, trade_time)
     WHERE ABS(raw.close*f.adj_factor - b.close) < 1e-9""").fetchone()[0]
w(f"  复权值抽查:          {sp}/3 精确匹配({'✓' if sp == 3 else '✗'})")

# ============ 二、性能矩阵 ============
w("\n【二、性能矩阵】(threads=6 / 10GB;每类查两轮,取第 2 轮为稳定值)")

PAIRS = [
    ("单只·全历史", f"SELECT * FROM {{T}} WHERE ts_code='{CODE}'", None),
    ("单只·近20日", f"SELECT * FROM {{T}} WHERE ts_code='{CODE}' AND trade_time >= '2026-08-19'", None),
    ("某日·全市场截面", "SELECT * FROM {T} WHERE CAST(trade_time AS DATE)=DATE '2026-09-17'", None),
    ("某分钟·全市场", "SELECT * FROM {T} WHERE trade_time = TIMESTAMP '2026-09-17 10:00:00'", None),
    ("近5日·全市场", "SELECT * FROM {T} WHERE trade_time >= TIMESTAMP '2026-09-10'", None),
    ("单年·全市场扫描", "SELECT COUNT(*), AVG(close) FROM {T} WHERE CAST(trade_time AS DATE) >= DATE '2026-01-01' AND CAST(trade_time AS DATE) < DATE '2026-09-01'", None),
]

BIZ_T = "biz.minute_1_adj"
# 事实层:当月走日文件(天然剪枝),跨月走全部;统一用 raw_1min 视图等价写法
FACT_T = f"read_parquet('{RAW_ALL}')"

results = []
for name, sql_tpl, _ in PAIRS:
    row = {"name": name}
    for layer, tbl in (("业务层", BIZ_T), ("事实层", FACT_T)):
        sql = sql_tpl.format(T=tbl)
        try:
            d1, n1 = timed(c, sql, name)
            d2, n2 = timed(c, sql, name)
            row[layer] = (d2, n2)
        except Exception as e:
            row[layer] = (None, f"失败 {str(e)[:40]}")
    results.append(row)

w(f"\n  {'查询':<18}{'业务层(表)':>18}{'事实层(parquet)':>20}{'倍数':>10}   命中行数")
w("  " + "-" * 78)
for r in results:
    b, f = r["业务层"], r["事实层"]
    if b[0] and f[0]:
        w(f"  {r['name']:<18}{b[0]*1000:>15.0f} ms{f[0]*1000:>17.0f} ms"
          f"{f[0]/b[0]:>9.2f}x   {b[1]:,}")
    else:
        w(f"  {r['name']:<18}{str(b):>20}{str(f):>22}")

w("\n  判读:倍数 <1 = 业务层更快;>1 = 事实层更快")
c.close()

OUT.mkdir(parents=True, exist_ok=True)
fp = OUT / f"性能矩阵_{time.strftime('%Y%m%d_%H%M')}.txt"
fp.write_text("\n".join(lines), encoding="utf-8")
w(f"\n已归档: {fp}")
