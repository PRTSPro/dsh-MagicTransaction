# -*- coding: utf-8 -*-
"""
T3b · 落地_派生频率
===================
从业务层 minute_1_adj(后复权 1min)派生 5min/15min/30min/日K 物理表 + 周K 视图。
后复权历史价不随新除权变动 → 派生表纯增量追加,无"除权重建"问题。

产出:
    minute_5_adj / minute_15_adj / minute_30_adj   同构 minute_1_adj
    day_adj                                        日K(trade_date DATE)
    minute_60_adj                                  60min视图(由 minute_30_adj 两桶合成,
                                                   桶结束时刻:10:30/11:30/14:00/15:00)
    week_adj                                       周K视图(day_adj 按 ISO 周现算)
    import_log                                     复用,freq='5min'/'15min'/'30min'/'1day'
                                                   (60min 为视图,不记账不物化)

分桶规则(与 v1 聚合及 tushare 原生多分钟线口径一致):
    原始 1min 根的时间戳 = 该根覆盖区间的结束时刻(09:35 根覆盖 09:34~09:35),
    按上限归桶(09:35 根 ∈ 09:35 桶);派生线时间戳 = 桶结束时刻。
    5min 首根 label=09:35(含 09:30 集合竞价根),15min 首根 label=09:45。
    上午 09:30~11:30 / 下午 13:00~15:00 /
    北交所 15:01+ 盘后根并入当日尾根(label=15:00)。
    物理布局:每块按 ts_code 聚簇写入(与 minute_1_adj 一致)——单只全历史可剪枝到
    ~每月 1 个行组;按时间窗的全市场扫描仍享月级剪枝。

用法(幂等,可断点续跑;写入走事务,断电零损坏):
    python 派生频率落地.py              # 对账补齐:1min 已入库而派生缺失的日期全部补上
                                        #   首跑=全量构建(按月分块,约 20~40 分钟)
                                        #   日更=补当日(build-biz 之后跑,秒级)
    python 派生频率落地.py --dry-run    # 只看补齐计划,不写库
    python 派生频率落地.py --date 20260918              # 只处理指定日
    python 派生频率落地.py --date 20260918 --force      # 该日先删后重算(修复用)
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

import argparse
import json
import sys
import time
from pathlib import Path

import duckdb

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import notify_backup                         # noqa: E402

# 2026-09-28 DuckLake 切换:业务层 = ducklake(catalog+data),连接见 main 内 ATTACH 段
TMP_DIR = r"E:\A-data\_tmp"

# (freq 名, 表名, 桶分钟数; None=日K)
FREQS = [
    ("5min", "minute_5_adj", 5),
    ("15min", "minute_15_adj", 15),
    ("30min", "minute_30_adj", 30),
    ("1day", "day_adj", None),
]


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("派生频率落地")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def bucket_sql(n):
    """1min → n 分钟桶的 SELECT(输入列 ts_code,trade_time,open..amount → 输出同构)"""
    return f"""
        WITH x AS (
            SELECT ts_code, trade_time, open, high, low, close, vol, amount,
                   hour(trade_time) * 60 + minute(trade_time) AS m
              FROM minute_1_adj
             WHERE trade_time >= {{lo}} AND trade_time < {{hi}}
        ), y AS (
            SELECT ts_code, trade_time, open, high, low, close, vol, amount,
                   CASE WHEN m <= 690
                        THEN 570 + {n} + least(greatest(m - 571, 0) // {n}, 120 // {n} - 1) * {n}
                        ELSE 780 + {n} + least(greatest(m - 781, 0) // {n}, 120 // {n} - 1) * {n}
                   END AS bl
              FROM x)
        SELECT ts_code,
               CAST(trade_time AS DATE) + make_time(bl // 60, bl % 60, 0) AS trade_time,
               arg_min(open, trade_time), max(high), min(low), arg_max(close, trade_time),
               CAST(sum(vol) AS BIGINT), sum(amount)
          FROM y
         GROUP BY ts_code, 2
         ORDER BY ts_code, trade_time"""


def day_sql():
    return """
        SELECT ts_code, CAST(trade_time AS DATE) AS trade_date,
               arg_min(open, trade_time), max(high), min(low), arg_max(close, trade_time),
               CAST(sum(vol) AS BIGINT), sum(amount)
          FROM minute_1_adj
         WHERE trade_time >= {lo} AND trade_time < {hi}
         GROUP BY ts_code, 2
         ORDER BY ts_code, trade_date"""


def day_range(d):
    """datetime.date → (lo, hi) 半开区间字符串"""
    from datetime import timedelta
    return f"DATE '{d.isoformat()}'", f"DATE '{(d + timedelta(days=1)).isoformat()}'"


def month_range(d):
    from datetime import date, timedelta
    ny, nm = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
    return f"DATE '{d.year:04d}-{d.month:02d}-01'", f"DATE '{ny:04d}-{nm:02d}-01'"


def insert_chunk(con, freq, tab, n, lo, hi, date_expr, day_dates):
    """事务内:派生 INSERT + import_log 逐日记账(从落库数据反推,保证账实一致)"""
    sql = day_sql() if n is None else bucket_sql(n)
    sql = sql.replace("{lo}", lo).replace("{hi}", hi)
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(f"INSERT INTO {tab} {sql}")
        con.execute(f"""
            INSERT INTO import_log (freq, trade_date, rows, imported_at)
            SELECT '{freq}', {date_expr}, COUNT(*), now()
              FROM {tab}
             WHERE {date_expr} >= DATE '{day_dates[0]}' AND {date_expr} <= DATE '{day_dates[-1]}'
             GROUP BY {date_expr}""")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def delete_day(con, tab, n, d):
    if n is None:
        con.execute(f"DELETE FROM {tab} WHERE trade_date = DATE '{d.isoformat()}'")
    else:
        lo, hi = day_range(d)
        con.execute(f"DELETE FROM {tab} WHERE trade_time >= {lo} AND trade_time < {hi}")


def ensure_objects(con):
    # 2026-09-27 优化 P1:CHECK 约束对「未来新建的表」生效(存量表 ALTER 不支持 CHECK,
    # 由 t5 不可能值护栏兜底);day_adj 已于 2026-09-27 重建激活。
    cols = """ts_code VARCHAR NOT NULL, {k} NOT NULL,
              open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
              vol BIGINT, amount DOUBLE,
              CHECK (open > 0 AND high > 0 AND low > 0 AND close > 0 AND vol >= 0)"""
    for _, tab, n in FREQS:
        key = "trade_time TIMESTAMP" if n is not None else "trade_date DATE"
        con.execute(f"CREATE TABLE IF NOT EXISTS {tab} ({cols.format(k=key)})")
    con.execute("""
        CREATE OR REPLACE VIEW week_adj AS
        SELECT ts_code, date_trunc('week', trade_date) AS week_start,
               arg_min(open, trade_date) AS open, max(high) AS high,
               min(low) AS low, arg_max(close, trade_date) AS close,
               CAST(sum(vol) AS BIGINT) AS vol, sum(amount) AS amount
          FROM day_adj
         GROUP BY ts_code, date_trunc('week', trade_date)""")
    # 60min 视图:minute_30_adj 两桶合成(30min 标签=桶结束时刻)
    # 10:00+10:30→10:30 / 11:00+11:30→11:30 / 13:30+14:00→14:00 / 14:30+15:00→15:00
    con.execute("""
        CREATE OR REPLACE VIEW minute_60_adj AS
        WITH x AS (
            SELECT *,
                   CASE WHEN hour(trade_time) * 60 + minute(trade_time) <= 630 THEN 630
                        WHEN hour(trade_time) * 60 + minute(trade_time) <= 690 THEN 690
                        WHEN hour(trade_time) * 60 + minute(trade_time) <= 840 THEN 840
                        ELSE 900 END AS bl
              FROM minute_30_adj)
        SELECT ts_code,
               CAST(trade_time AS DATE) + make_time(bl // 60, bl % 60, 0) AS trade_time,
               arg_min(open, trade_time) AS open, max(high) AS high,
               min(low) AS low, arg_max(close, trade_time) AS close,
               CAST(sum(vol) AS BIGINT) AS vol, sum(amount) AS amount
          FROM x
         GROUP BY ts_code, 2""")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--date", type=str, default="", help="只处理该日 YYYYMMDD")
    ap.add_argument("--force", action="store_true", help="配合 --date:先删后重算")
    ap.add_argument("--json", action="store_true", help="机器接口:末尾输出 JSON envelope")
    args = ap.parse_args()

    def emit(ok, data=None, code="", msg=""):
        if not args.json:
            return
        env = {"schema": 1, "ok": ok, "command": "派生频率落地"}
        env["data" if ok else "error"] = data if ok else {"code": code, "message": msg}
        print(json.dumps(env, default=str), flush=True)

    t0 = time.time()
    only = None
    if args.date:
        from datetime import datetime
        only = {datetime.strptime(args.date, "%Y%m%d").date()}

    # 2026-09-28 DuckLake 切换:业务层主库 = ducklake(SQLite catalog + parquet,须 WAL)
    con = duckdb.connect()
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute("ATTACH 'ducklake:sqlite:E:/A-data/ducklake/catalog.db' AS biz "
                "(DATA_PATH 'E:/A-data/ducklake/data')")
    con.execute("USE biz")
    con.execute("SET threads=6")
    con.execute("SET memory_limit='10GB'")
    Path(TMP_DIR).mkdir(parents=True, exist_ok=True)
    con.execute(f"SET temp_directory='{TMP_DIR}'")

    n1 = con.execute("SELECT COUNT(*) FROM import_log WHERE freq='1min'").fetchone()[0]
    if n1 == 0:
        log("import_log 无 1min 记录,业务层未建成,退出")
        emit(False, code="no_data", msg="import_log 无 1min 记录,业务层未建成")
        return 1
    ensure_objects(con)

    one_dates = {r[0] for r in con.execute(
        "SELECT trade_date FROM import_log WHERE freq='1min'").fetchall()}
    log(f"1min 已入库 {len(one_dates)} 个交易日({min(one_dates)} ~ {max(one_dates)})")

    plan_total, done = 0, 0
    for freq, tab, n in FREQS:
        have = {r[0] for r in con.execute(
            "SELECT trade_date FROM import_log WHERE freq=?", [freq]).fetchall()}
        if only and args.force:
            d = sorted(only)[0]
            if d in have:
                delete_day(con, tab, n, d)
                con.execute("DELETE FROM import_log WHERE freq=? AND trade_date=?", [freq, d])
                log(f"[{freq}] {d} 已删旧数据(--force)")
            have.discard(d)
        miss = sorted((only or one_dates) - have)
        if not miss:
            log(f"[{freq}] 无缺失 ✓")
            continue
        # 缺失日按月归并:整月全缺 → 月块;残月 → 逐日
        by_month = {}
        for d in miss:
            by_month.setdefault((d.year, d.month), []).append(d)
        full_keys = [k for k, v in by_month.items()
                     if v == sorted(x for x in one_dates if (x.year, x.month) == k)]
        n_full = sum(len(by_month[k]) for k in full_keys)
        log(f"[{freq}] 缺失 {len(miss)} 日({miss[0]} ~ {miss[-1]}),"
            f"整月块 {len(full_keys)} 个({n_full} 日) + 残日 {len(miss) - n_full}")
        if args.dry_run:
            plan_total += len(miss)
            continue

        date_expr = "trade_date" if n is None else "CAST(trade_time AS DATE)"
        cum = 0
        for (y, m), dts in sorted(by_month.items()):
            month_dates = sorted(x for x in one_dates if (x.year, x.month) == (y, m))
            if dts == month_dates:                      # 整月全缺 → 一块Insert
                lo, hi = month_range(dts[0])
                insert_chunk(con, freq, tab, n, lo, hi, date_expr, month_dates)
                cum += len(month_dates)
            else:                                       # 残月 → 逐日
                for d in dts:
                    lo, hi = day_range(d)
                    insert_chunk(con, freq, tab, n, lo, hi, date_expr, [d])
                    cum += 1
            done += len(dts)
            log(f"  [{freq}] {y:04d}-{m:02d} 完成,累计 {cum}/{len(miss)} 日,"
                f"总进度 {done} 日块,耗时 {time.time() - t0:.0f}s")

    if args.dry_run:
        log(f"dry-run 结束:共缺 {plan_total} 日块 × 4 频率")
        emit(True, {"dry_run": True, "planned_days": plan_total,
                    "elapsed_s": round(time.time() - t0)})
        con.close()
        return 0

    log("== 产出核对 ==")
    produced = {}
    for freq, tab, n in FREQS:
        key = "trade_date" if n is None else "trade_time"
        r = con.execute(f"SELECT COUNT(*), MIN({key}), MAX({key}) FROM {tab}").fetchone()
        produced[tab] = {"rows": r[0], "min": str(r[1]), "max": str(r[2])}
        log(f"  {tab:<14}{r[0]:>13,} 行  {r[1]} ~ {r[2]}")
    nw = con.execute("SELECT COUNT(*) FROM week_adj").fetchone()[0]
    log(f"  {'week_adj(视图)':<14}{nw:>13,} 行")
    log(f"DONE ✓ 耗时 {time.time() - t0:.0f}s")
    emit(True, {"mode": "force" if args.force else "reconcile",
                "date": args.date or None, "produced": produced,
                "elapsed_s": round(time.time() - t0)})
    con.close()
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    return 0


if __name__ == "__main__":
    raise SystemExit(_LOG.run(main))
