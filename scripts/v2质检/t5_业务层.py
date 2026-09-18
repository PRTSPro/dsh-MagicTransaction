"""T5 业务层(存在才测,否则 SKIP)
- import_log 对账:每个已导入日期的日志行数 vs 库内实际行数
- 复权抽样:随机抽 (标的, 日),用事实层原始价 × 因子 对照业务层复权价
业务层尚未建成(T4 复权模块待实施)时自动跳过。
"""
from pathlib import Path

from _common import V2, duck, out

BIZ_CANDIDATES = [
    Path(r"F:\A-data\minute_v2.duckdb"),
    Path(r"F:\A-data\minute.duckdb"),
]


def find_biz():
    for p in BIZ_CANDIDATES:
        if p.exists() and p.stat().st_size > 100 * 1024 * 1024:
            return p
    return None


def main():
    out("【T5 业务层】")
    biz = find_biz()
    if biz is None:
        out("  业务层库不存在(T4 复权模块未实施) ==> SKIP")
        return "SKIP", []
    fails = []
    con = duck()
    con.execute(f"ATTACH '{biz.as_posix()}' AS biz (READ_ONLY)")
    tabs = {r[0] for r in con.execute(
        "SELECT table_name FROM duckdb_tables() WHERE schema_name='main' "
        "AND database_name='biz'").fetchall()}
    out(f"  业务库: {biz.name},表 {sorted(tabs)}")

    if "import_log" in tabs:
        rows = con.execute("""
            SELECT freq, trade_date, rows FROM biz.import_log""").fetchall()
        bad = 0
        for freq, d, n_log in rows:
            tbl = {"1min": "minute_1_adj"}.get(freq)
            if not tbl or tbl not in tabs:
                continue
            n_act = con.execute(
                f"SELECT COUNT(*) FROM biz.{tbl} "
                f"WHERE CAST(trade_time AS DATE) = ?", [d]).fetchone()[0]
            if n_act != n_log:
                bad += 1
                out(f"    [!] {freq} {d}: 日志 {n_log:,} vs 实际 {n_act:,}")
        out(f"  import_log 对账: {len(rows)} 条记录,不一致 {bad}")
        if bad:
            fails.append(f"import_log 不一致 {bad} 条")

    if "adj_factor" in tabs and "minute_1_adj" in tabs:
        sample = con.execute("""
            SELECT ts_code, CAST(trade_time AS DATE) AS d, close
              FROM biz.minute_1_adj USING SAMPLE 5""").fetchall()
        ok = 0
        for code, d, close_adj in sample:
            r = con.execute("""
                SELECT m.close, f.adj_factor
                  FROM read_parquet('F:/A-data/parquet_v2/1min/**/*.parquet') m
                  JOIN biz.adj_factor f
                    ON m.ts_code = f.ts_code
                   AND CAST(m.trade_time AS DATE) = f.trade_date
                 WHERE m.ts_code = ? AND CAST(m.trade_time AS DATE) = ?
                 LIMIT 1""", [code, d]).fetchone()
            if r:
                raw, fac = r
                if abs(raw * fac - close_adj) < 1e-6 * max(1, close_adj):
                    ok += 1
                else:
                    out(f"    [!] 复权不符 {code} {d}: 原始 {raw} x {fac} != {close_adj}")
        out(f"  复权抽样: {ok}/{len(sample)} 一致")
        if ok < len(sample):
            fails.append("复权抽样存在不一致")

    con.close()
    verdict = "FAIL" if fails else "PASS"
    out(f"  ==> T5 {verdict}")
    return verdict, fails


if __name__ == "__main__":
    main()
