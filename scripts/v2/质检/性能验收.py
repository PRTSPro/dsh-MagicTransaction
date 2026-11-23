# -*- coding: utf-8 -*-
"""T4 验收 + 性能矩阵:业务层(DuckLake) vs 事实层(parquet_v2)

验收:行数对账 / import_log 完整性 / 复权值抽查
矩阵:6 类查询 × 2 层,各跑 2 轮(第一轮冷、第二轮热),报告命中行数

用法: E:/A-data/.venv/Scripts/python.exe -u 性能验收.py
(2026-09-21 去硬编码:抽验日/查询窗口/年窗口改为按事实层最新日动态推导)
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

# CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
# （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
import os as _os_cli, sys as _sys_cli
_sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
from _cli import guard_argv as _guard_argv
_guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='性能验收',
            allow_positional=False)

import time
from datetime import date, timedelta
from pathlib import Path

import sys as _sys_w

_sys_w.path.insert(0, str(Path(__file__).resolve().parents[1]))
from 宽度 import ljust as _wljust, rjust as _wrjust  # noqa: E402  中文列按显示宽度补位（DEF-20261110-78）

import duckdb

import sys as _sys_lake
_sys_lake.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import lake_attach                       # noqa: E402
from 路径 import RAW_ROOT, FACT_ROOT, ROOT           # noqa: E402  必须在下面 RAW_ALL/V2/FAC_DIR 之前

LAKE_DESC = "ducklake(catalog+data, 2026-09-28 起)"
RAW_ALL = FACT_ROOT.as_posix() + "/1min/**/*.parquet"
V2 = FACT_ROOT / "1min"
FAC_DIR = FACT_ROOT / "adj_factor"
#: 复权因子全量 glob（2026-11-11 修：原 SQL 里写成裸标识符 FACT_ROOT.as_posix()，
#: f-string 未插值 ⇒ 运行到 diff_check 必抛 CatalogException（主仓同病，非本轮引入）。
FAC_ALL = (FAC_DIR / "*.parquet").as_posix()
CODE = "000014.SZ"          # 长历史标的(103 万根)
OUT = ROOT / "_state" / "质检"
#: DuckDB 溢写目录（DEF-20261111-01 / -79）：基准 SQL 也可能超限 ⇒ 缺溢写会直接 OOM。
_SPILL = (ROOT / "_tmp" / "duck_spill").as_posix()


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup

_LOG = _日志setup("性能验收")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def latest_files():
    """事实层最新日文件(无日文件则退最新月文件),返回(路径, 该文件最大交易日)"""
    days = sorted(p for p in V2.glob("*/*.parquet") if p.stem.count("-") == 2)
    if days:
        p = days[-1]
        return p, date(*map(int, p.stem.split("-")))
    months = sorted(d for d in V2.iterdir()
                    if d.is_dir() and (d / "data.parquet").exists())
    p = months[-1] / "data.parquet"
    c0 = duckdb.connect()
    mx = c0.execute(
        f"SELECT max(trade_time) FROM read_parquet('{p.as_posix()}')").fetchone()[0]
    c0.close()
    return p, date(*map(int, str(mx)[:10].split("-")))


RAW_DAY_F, D = latest_files()
RAW_DAY = RAW_DAY_F.as_posix()
FAC_YEAR = FAC_DIR / f"{D.year}.parquet"

lines = []


def w(s=""):
    print(s, flush=True)
    lines.append(s)


def conn(attach_biz=False):
    c = duckdb.connect()
    c.execute("SET threads=6")
    # 4GB 档（DEF-20261110-69，2026-11-11 实测：本脚本全流程峰值 WorkingSet **2.647GB**
    # (PeakWorkingSet64 2.667GB)，最重的「单年·全市场扫描」(2.71 亿行) 才用到这个量级 ⇒
    # 4GB 有 1.5 倍余量，不必占 10GB）。溢写目录仍配上：真超限时降级落盘而不是 OOM。
    c.execute("SET memory_limit='4GB'")
    c.execute(f"SET temp_directory='{_SPILL}'")
    if attach_biz:
        # 2026-09-30 CLI 审计 P1-3 修复：原写法 ATTACH '{catalog.db}' (DATA_PATH …) 少了
        # 'ducklake:sqlite:' 前缀 → NotImplementedException: Unsupported parameter for
        # SQLite Attach: data_path（本脚本自 2026-09-28 lake 化起就跑不通）。
        # 改走统一挂载层 lakedb.lake_attach（内含 LOAD ducklake/sqlite + 形态回落）。
        lake_attach(c, "biz", ro=True, use=True)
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
_lake_root = Path(r"E:\A-data\ducklake")
_lake_gb = sum(p.stat().st_size for p in _lake_root.rglob("*") if p.is_file()) / 1024**3
w(f"  库: {LAKE_DESC}  {_lake_gb:.2f} GB")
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
w(f"  差额:               {raw_n - biz_n:,} 行(构成见下:NULL价占位 + 无因子标的行 + 过滤坏值)")


def diff_check():
    nullp = c.execute(f"SELECT COUNT(*) FROM read_parquet('{RAW_ALL}') "
                      f"WHERE open IS NULL OR close IS NULL").fetchone()[0]
    nofac = c.execute(f"""
        WITH fac AS (SELECT DISTINCT ts_code,
                            CAST(strptime(trade_date,'%Y%m%d') AS DATE) AS d
                       FROM read_parquet('{FAC_ALL}'))
        SELECT COUNT(*) FROM read_parquet('{RAW_ALL}') m
          LEFT JOIN fac f ON m.ts_code=f.ts_code AND CAST(m.trade_time AS DATE)=f.d
         WHERE m.open IS NOT NULL AND m.close IS NOT NULL AND f.d IS NULL""").fetchone()[0]
    # 第三桶:build-biz 过滤的"不可能值"(任一价≤0 或 vol<0),记 quality_events(2026-09-27 起)
    bad = c.execute("SELECT COUNT(*) FROM biz.quality_events "
                    "WHERE layer='minute_1_adj' AND action='dropped_at_build_biz'").fetchone()[0]
    return nullp, nofac, bad


nullp, nofac, bad = diff_check()
w(f"  差额构成:           NULL占位 {nullp:,} + 无因子标的 {nofac:,} + 过滤坏值 {bad:,} = {nullp + nofac + bad:,}")
w(f"  对账判定:           {'✓ 完全一致' if nullp + nofac + bad == raw_n - biz_n else '✗ 不一致!'}")

log_n, log_sum = c.execute(
    "SELECT COUNT(*), SUM(rows) FROM biz.import_log WHERE freq='1min'").fetchone()
w(f"  import_log(1min):   {log_n:,} 条 / 合计 {log_sum:,} 行 "
  f"({'✓ 与表一致' if log_sum == biz_n else '✗ 与表不一致'})")

# 复权值抽查(用事实层最新日文件)
sp = c.execute(f"""
    WITH raw AS (SELECT * FROM read_parquet('{RAW_DAY}')
                  WHERE ts_code='600519.SH' AND CAST(trade_time AS DATE)=DATE '{D}' LIMIT 3),
         f AS (SELECT CAST(strptime(trade_date,'%Y%m%d') AS DATE) AS d, adj_factor
                 FROM read_parquet('{FAC_YEAR.as_posix()}')
                WHERE ts_code='600519.SH')
    SELECT COUNT(*) FROM raw JOIN f ON CAST(raw.trade_time AS DATE)=f.d
      JOIN biz.minute_1_adj b USING (ts_code, trade_time)
     WHERE ABS(raw.close*f.adj_factor - b.close) < 1e-9""").fetchone()[0]
w(f"  复权值抽查:          {sp}/3 精确匹配({D}) ({'✓' if sp == 3 else '✗'})")

# ============ 二、性能矩阵 ============
w("\n【二、性能矩阵】(threads=6 / 4GB;每类查两轮,取第 2 轮为稳定值)")

_D20 = (D - timedelta(days=20)).isoformat()
_D5 = (D - timedelta(days=5)).isoformat()
PAIRS = [
    ("单只·全历史", f"SELECT * FROM {{T}} WHERE ts_code='{CODE}'", None),
    ("单只·近20日", f"SELECT * FROM {{T}} WHERE ts_code='{CODE}' AND trade_time >= '{_D20}'", None),
    ("某日·全市场截面", f"SELECT * FROM {{T}} WHERE CAST(trade_time AS DATE)=DATE '{D}'", None),
    ("某分钟·全市场", f"SELECT * FROM {{T}} WHERE trade_time = TIMESTAMP '{D} 10:00:00'", None),
    ("近5日·全市场", f"SELECT * FROM {{T}} WHERE trade_time >= TIMESTAMP '{_D5}'", None),
    ("单年·全市场扫描", f"SELECT COUNT(*), AVG(close) FROM {{T}} WHERE CAST(trade_time AS DATE) >= DATE '{D.year}-01-01' AND CAST(trade_time AS DATE) < DATE '{D}' + INTERVAL 1 DAY", None),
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

w(f"\n  {_wljust('查询', 18)}{_wrjust('业务层(表)', 18)}{_wrjust('事实层(parquet)', 20)}{_wrjust('倍数', 10)}   命中行数")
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
# 🔴 2026-10-05 review ASHARE-QUALITY-03：判据原先只在 --json 分支里算，而全文**没有 sys.exit**
# ⇒ --json 输出 ok:false 时 rc 仍 0（违反 CLI 接口规范「ok=false → rc1」）。现移出分支 + 收尾取值。
_ok = (nullp + nofac + bad == raw_n - biz_n) and (log_sum == biz_n) and (sp == 3)
if not _ok:
    w("  ==> 判据未过（对账差额 / import_log 行数 / 复权抽查 之一不过）")
if "--json" in _sys_cli.argv:
    import json as _json
    print(_json.dumps({"schema": 1, "ok": bool(_ok), "command": "性能验收",
                      "data": {"date": str(D),
                               "accept": {"biz_rows": biz_n, "biz_codes": biz_codes,
                                          "raw_rows": raw_n, "null_price": nullp,
                                          "no_factor": nofac, "dropped_bad": bad,
                                          "diff_matched": nullp + nofac + bad == raw_n - biz_n,
                                          "import_log_days": log_n, "import_log_rows": log_sum,
                                          "recheck_hits": sp, "recheck_total": 3},
                               "matrix": [{"name": r["name"],
                                           "biz_ms": (round(r["业务层"][0] * 1000)
                                                      if r["业务层"][0] else None),
                                           "fact_ms": (round(r["事实层"][0] * 1000)
                                                       if r["事实层"][0] else None),
                                           "rows": (r["业务层"][1]
                                                    if isinstance(r["业务层"][1], int) else None),
                                           "error": (None if r["业务层"][0]
                                                     else str(r["业务层"][1]))}
                                          for r in results],
                               "out": str(fp)}}))
_sys_cli.exit(0 if _ok else 1)
