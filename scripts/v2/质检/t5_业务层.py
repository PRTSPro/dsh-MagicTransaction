"""T5 业务层:import_log 对账 + 复权抽样 + 不可能值护栏 + 派生频率核对 + 60min 视图 + 元数据表检查
成本受控:只查最近 5 个交易日对账;复权抽样用固定 3 只 × 最新日(小切片),不做全表抽样;
派生频率(5/15/30min/日K)对最近 1 日做重算往返;60min 视图按 30min 汇总核对。
(2026-09-21:抽验日/因子年文件改为按事实层最新日动态推导)
(2026-09-22:抽验日改为"事实层 ∩ 业务层"共同覆盖的最新日——事实层领先时不再崩;
 业务层落后事实层单列为 FAIL 提示,属未跑日更而非数据错误)
(2026-09-28:DuckLake 切换——业务层 = ducklake catalog+data,原 minute_v2 退役)
"""
# ── stdout/stderr 编码兜底（2026-09-30 CLI 审计 P0-1）─────────────────────────
# Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码，打印 ✓/✗/⚠ 会
# UnicodeEncodeError → rc=1 且 --json envelope 丢失（实测 5 例）。统一转 UTF-8。
import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
_KNOWN_FLAGS = ("--json",)   # CLI 参数白名单（2026-09-30 审计 P0-2）

from pathlib import Path

from _common import duck, out

# 业务层 = DuckLake(2026-09-28 切换):catalog + parquet 数据目录;须 LOAD ducklake 后 ATTACH
LAKE_ATTACH = "ducklake:sqlite:F:/A-data/ducklake/catalog.db"
LAKE_DATA = "F:/A-data/ducklake/data"
V2_1MIN = Path(r"F:\A-data\parquet_v2\1min")
FAC_DIR = Path(r"F:\A-data\parquet_v2\adj_factor")
CHECK_CODES = ["600519.SH", "000001.SZ", "000014.SZ"]
N_DATES = 5
DERIVED = [("5min", "minute_5_adj"), ("15min", "minute_15_adj"),
           ("30min", "minute_30_adj"), ("1day", "day_adj")]


def latest_day_file(biz_max=None):
    """事实层最新切片;给定业务层最新日时取 <= 该日 的最新切片(保证两侧可比)"""
    days = sorted(p for p in V2_1MIN.glob("*/*.parquet") if p.stem.count("-") == 2)
    if biz_max is not None:
        bd = biz_max.strftime("%Y-%m-%d")
        days = [p for p in days if p.stem <= bd]
    if days:
        return days[-1]
    months = sorted(d for d in V2_1MIN.iterdir()
                    if d.is_dir() and (d / "data.parquet").exists())
    return months[-1] / "data.parquet"


def fact_last_day():
    """事实层最新日切片日期(YYYY-MM-DD);无日切片时返回 None"""
    days = sorted(p.stem for p in V2_1MIN.glob("*/*.parquet") if p.stem.count("-") == 2)
    return days[-1] if days else None


def main():
    out("【T5 业务层】")
    fails = []
    con = duck()
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute(f"ATTACH '{LAKE_ATTACH}' AS biz (DATA_PATH '{LAKE_DATA}', READ_ONLY)")

    # --- 0 抽验日:取事实层 ∩ 业务层的共同最新日(事实层领先时不崩) ---
    one_max = con.execute(
        "SELECT MAX(trade_date) FROM biz.import_log WHERE freq='1min'").fetchone()[0]
    fl = fact_last_day()
    if fl and one_max and fl > one_max.strftime("%Y-%m-%d"):
        out(f"  [!] 事实层领先业务层: 事实层 {fl} vs 业务层已入库 {one_max}"
            f"(该日未跑 build-biz,抽验退到共同日)")
        fails.append(f"业务层落后事实层({fl} > {one_max}),需 build-biz --date {fl.replace('-', '')}")
    DAY_F = latest_day_file(one_max)
    if DAY_F.stem.count("-") == 2:
        DAY_DATE, DAY_YEAR = DAY_F.stem, DAY_F.stem[:4]
    else:
        DAY_DATE, DAY_YEAR = None, DAY_F.parent.name[:4]
    DAY = DAY_F.as_posix()
    DAY_LABEL = DAY_DATE if DAY_DATE else f"{DAY_F.parent.name} 全月"
    FAC = (FAC_DIR / f"{DAY_YEAR}.parquet").as_posix()

    tabs = {r[0] for r in con.execute(
        "SELECT table_name FROM duckdb_tables() WHERE database_name='biz'").fetchall()}
    views = {r[0] for r in con.execute(
        "SELECT view_name FROM duckdb_views() WHERE database_name='biz'").fetchall()}
    out("  业务层: DuckLake(catalog=SQLite + parquet 数据,2026-09-28 切换)")
    out(f"  表: {sorted(tabs)}")
    out(f"  视图: {sorted(views)}")

    # --- 1 import_log 对账(最近 N 日,1min) ---
    rows = con.execute(
        f"SELECT trade_date, rows FROM biz.import_log WHERE freq='1min' "
        f"ORDER BY trade_date DESC LIMIT {N_DATES}"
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
    n_s, ok_s = (r[0] or 0), (r[1] or 0)
    out(f"  复权抽样({len(CHECK_CODES)} 只 × {DAY_LABEL}): {ok_s}/{n_s} 精确匹配")
    if n_s == 0:
        fails.append(f"复权抽样无交集({DAY_LABEL} 业务层无数据?)")
    elif ok_s != n_s:
        fails.append(f"复权抽样不匹配 {n_s - ok_s} 行")

    # --- 2b 不可能值护栏(2026-09-27):价<=0 或 vol<0 不得存在于业务层 ---
    # 事故背景:事实层 101 行 low=0 + 6 行 vol<0 曾被 build-biz 原样透传,污染 day_adj/ind_day
    # (600355.SH 2026-04-27 rsi_6 跳 0.30)。修复后 build-biz 过滤,此处全量兜底;计数查询实测秒级。
    guard = con.execute("""
        SELECT
          (SELECT COUNT(*) FROM biz.minute_1_adj
            WHERE open<=0 OR high<=0 OR low<=0 OR close<=0 OR vol<0) AS m1,
          (SELECT COUNT(*) FROM biz.day_adj
            WHERE open<=0 OR high<=0 OR low<=0 OR close<=0 OR vol<0) AS d1,
          (SELECT COUNT(*) FROM biz.minute_5_adj
            WHERE open<=0 OR high<=0 OR low<=0 OR close<=0 OR vol<0) AS m5,
          (SELECT COUNT(*) FROM biz.minute_15_adj
            WHERE open<=0 OR high<=0 OR low<=0 OR close<=0 OR vol<0) AS m15,
          (SELECT COUNT(*) FROM biz.minute_30_adj
            WHERE open<=0 OR high<=0 OR low<=0 OR close<=0 OR vol<0) AS m30""").fetchone()
    out(f"  不可能值护栏(价<=0/vol<0): 1min={guard[0]} 日K={guard[1]} "
        f"5min={guard[2]} 15min={guard[3]} 30min={guard[4]}")
    names = ["minute_1_adj", "day_adj", "minute_5_adj", "minute_15_adj", "minute_30_adj"]
    for tab, n in zip(names, guard):
        if n:
            fails.append(f"{tab} 存在不可能值 {n} 行(价<=0/vol<0)")

    # --- 3 派生频率(5/15/30min/日K):滞后检查 + 最近共同日重算往返 ---
    for freq, tab in DERIVED:
        dmax = con.execute(
            "SELECT MAX(trade_date) FROM biz.import_log WHERE freq=?", [freq]).fetchone()[0]
        if dmax is None:
            fails.append(f"{tab} 未建成")
            continue
        if dmax < one_max:
            fails.append(f"{tab} 落后 1min(至 {dmax},1min 至 {one_max})")
        d = min(dmax, one_max)
        key = "trade_date" if freq == "1day" else "trade_time"
        lo, hi = f"DATE '{d}'", f"DATE '{d}' + INTERVAL 1 DAY"
        w = f"{key} >= {lo} AND {key} < {hi}"
        exp_vol, exp_amt = con.execute(
            f"SELECT SUM(vol), SUM(amount) FROM biz.minute_1_adj "
            f"WHERE trade_time >= {lo} AND trade_time < {hi}").fetchone()
        got_n, got_vol, got_amt = con.execute(
            f"SELECT COUNT(*), SUM(vol), SUM(amount) FROM biz.{tab} WHERE {w}").fetchone()
        bad = (got_vol != exp_vol or got_n is None
               or abs((got_amt or 0) - (exp_amt or 0)) > 1e-6 * max(abs(exp_amt or 0), 1.0))
        if bad:
            fails.append(f"{tab} {d} 往返不一致")
        lag = "落后!" if dmax < one_max else "同步"
        out(f"  派生 {tab:<14}{got_n:,} 行 @{d} vs 1min 重算: "
            f"{'不一致!' if bad else '一致 ✓'}({lag})")

    # --- 3b 60min 视图(30min 两桶合成,不物化不记账) ---
    if "minute_60_adj" in views:
        d = min(one_max, con.execute(
            "SELECT MAX(trade_date) FROM biz.import_log WHERE freq='30min'").fetchone()[0])
        lo, hi = f"DATE '{d}'", f"DATE '{d}' + INTERVAL 1 DAY"
        n30, v30, a30 = con.execute(
            f"SELECT COUNT(*), SUM(vol), SUM(amount) FROM biz.minute_30_adj "
            f"WHERE trade_time >= {lo} AND trade_time < {hi}").fetchone()
        n60, v60, a60 = con.execute(
            f"SELECT COUNT(*), SUM(vol), SUM(amount) FROM biz.minute_60_adj "
            f"WHERE trade_time >= {lo} AND trade_time < {hi}").fetchone()
        ok = (v60 == v30 and n60 * 2 == n30
              and abs((a60 or 0) - (a30 or 0)) <= 1e-6 * max(abs(a30 or 0), 1.0))
        if not ok:
            fails.append(f"minute_60_adj {d} 与 30min 汇总不一致")
        out(f"  视图 minute_60_adj @{d}: {n60:,} 行 vs 30min {n30:,}/2: "
            f"{'一致 ✓' if ok else '不一致!'}")
    else:
        out("  视图 minute_60_adj: 未创建(跑 派生频率落地.py 生成)")

    # --- 4 元数据表 ---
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
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='T5 业务层',
                allow_positional=False)
    verdict, notes = main()
    if "--json" in _sys_cli.argv:
        from _common import emit_verdict
        emit_verdict("T5 业务层", verdict, notes)
    _sys_cli.exit(0 if verdict in ("PASS", "WARN") else 1)
