"""T5 业务层:import_log 对账 + 复权抽样 + 元数据表检查
成本受控:只查最近 5 个交易日对账;复权抽样用固定 3 只 × 1 日(小切片),不做全表抽样。
"""
from pathlib import Path

from _common import duck, out

BIZ_CANDIDATES = [
    Path(r"F:\A-data\minute_v2.duckdb"),
]
DAY = "F:/A-data/parquet_v2/1min/2026-09/2026-09-17.parquet"
FAC = "F:/A-data/parquet_v2/adj_factor/2026.parquet"
CHECK_CODES = ["600519.SH", "000001.SZ", "000014.SZ"]
N_DATES = 5


def find_biz():
    for p in BIZ_CANDIDATES:
        if p.exists() and p.stat().st_size > 100 * 1024 * 1024:
            return p
    return None


def main():
    out("【T5 业务层】")
    biz = find_biz()
    if biz is None:
        out("  业务层库不存在 ==> SKIP")
        return "SKIP", []
    fails = []
    con = duck()
    con.execute(f"ATTACH '{biz.as_posix()}' AS biz (READ_ONLY)")

    tabs = {r[0] for r in con.execute(
        "SELECT table_name FROM duckdb_tables() WHERE database_name='biz'").fetchall()}
    views = {r[0] for r in con.execute(
        "SELECT view_name FROM duckdb_views() WHERE database_name='biz'").fetchall()}
    out(f"  业务库: {biz.name} {biz.stat().st_size / 1024**3:.1f} GB")
    out(f"  表: {sorted(tabs)}")
    out(f"  视图: {sorted(views)}")

    # --- 1 import_log 对账(最近 N 日) ---
    rows = con.execute(
        f"SELECT trade_date, rows FROM biz.import_log ORDER BY trade_date DESC LIMIT {N_DATES}"
    ).fetchall()
    bad = 0
    for d, n_log in rows:
        n_act = con.execute(
            f"SELECT COUNT(*) FROM biz.minute_1_adj WHERE CAST(trade_time AS DATE)=DATE '{d}'"
        ).fetchone()[0]
        if n_act != n_log:
            bad += 1
            out(f"    [!] {d}: 日志 {n_log:,} vs 实际 {n_act:,}")
    out(f"  import_log 对账(最近 {len(rows)} 日): 不一致 {bad}")
    if bad:
        fails.append(f"import_log 不一致 {bad} 日")

    # --- 2 复权抽样(固定 3 只 × 1 日,小切片) ---
    codes = ", ".join(f"'{c}'" for c in CHECK_CODES)
    r = con.execute(f"""
        WITH raw AS (SELECT ts_code AS c, trade_time AS t, close AS cl
                       FROM read_parquet('{DAY}') WHERE ts_code IN ({codes})),
             f AS (SELECT ts_code, CAST(strptime(trade_date,'%Y%m%d') AS DATE) AS d,
                          adj_factor
                     FROM read_parquet('{FAC}'))
        SELECT COUNT(*) AS n,
               SUM(CASE WHEN ABS(raw.cl * f.adj_factor - b.close) < 1e-9
                        THEN 1 ELSE 0 END) AS ok
          FROM raw
          JOIN f ON f.ts_code = raw.c AND f.d = CAST(raw.t AS DATE)
          JOIN biz.minute_1_adj b ON b.ts_code = raw.c AND b.trade_time = raw.t""").fetchone()
    out(f"  复权抽样({len(CHECK_CODES)} 只 × 2026-09-17): {r[1]}/{r[0]} 精确匹配")
    if r[1] != r[0]:
        fails.append(f"复权抽样不匹配 {r[0] - r[1]} 行")

    # --- 3 元数据表 ---
    if "stock_universe" in tabs:
        n_u, n_d = con.execute(
            "SELECT COUNT(*), SUM(CASE WHEN has_data THEN 1 ELSE 0 END) "
            "FROM biz.stock_universe").fetchone()
        out(f"  stock_universe: {n_u:,} 只(有数据 {n_d:,})")
    if "factor_gap" in tabs:
        n_g, n_r = con.execute(
            "SELECT COUNT(*), SUM(gap_rows) FROM biz.factor_gap").fetchone()
        out(f"  factor_gap: {n_g} 只 / {n_r:,} 行缺口")
    con.close()

    verdict = "FAIL" if fails else "PASS"
    out(f"  ==> T5 {verdict}")
    return verdict, fails


if __name__ == "__main__":
    main()
