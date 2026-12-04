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
                                        #   ★ 同时自愈「陈旧日」:1min 被 --force 重导过而本频
                                        #     没重算的日子(记账时间 + 内容级恒等式双判,见
                                        #     stale_candidates / day_identity)
    python 派生频率落地.py --dry-run    # 只看补齐/陈旧计划,不写库
                                        #   ★ C-03(2026-10-18 修复包 D)：**真不写** ——
                                        #     连 DDL 都不跑(此前 ensure_objects 无条件执行,含
                                        #     2×CREATE OR REPLACE VIEW ⇒ 诊断动作会改写生产视图)
    python 派生频率落地.py --date 20260918              # 只处理指定日
    python 派生频率落地.py --date 20260918 --force      # 该日先删后重算(修复用)
    python 派生频率落地.py --force      # ✗ bad_args rc=2：--force 必须配 --date
                                        #   (此前静默忽略,照常打印「无缺失 ✓/DONE ✓」rc=0)
    python 派生频率落地.py --self-test  # 内置自检(内存库,不连生产、不写库),见 self_test()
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

import sys as _sys_w

_sys_w.path.insert(0, str(Path(__file__).resolve().parents[1]))
from 宽度 import ljust as _wljust, rjust as _wrjust  # noqa: E402  中文列按显示宽度补位（DEF-20261110-78）

import duckdb

sys.path.insert(0, r"E:\A-data\scripts\v2")
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from lakedb import lake_attach, notify_backup            # noqa: E402
from _写后核对 import WriteVerifyError                   # noqa: E402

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


# ── 🔴 C-02（2026-10-18 数据层审查 · 修复包 D）：陈旧日检测 ──────────────────────────
# 发现：对账此前**纯记账驱动**（`one_dates − have`）⇒ `build-biz --date X --force` 重导历史日
# 之后，派生 4 频对 X 的旧值永远留库：重导只删写 `minute_1_adj` 与 `freq='1min'` 的 import_log
# （main.rs:369-386），派生 4 频的记账与数据一个字不动 ⇒ 每晚第 ⑤ 步都打印「无缺失 ✓」。
# 修法（两层，缺一不可）：
#   ① `stale_candidates()`：用**记账时间**捞候选（重导会把 freq='1min' 的 imported_at 刷新成
#      「现在」，而派生 4 频的还是旧值）—— import_log 只有 4,318×5 行，全窗口秒级；
#   ② `day_identity()`：候选日做**内容级**恒等式核对（不能只看时间：冗余重导内容一致时
#      不该白重算，也不该在判据里制造假红）。
# ⚠️ 与 `scripts\v2\质检\t5_业务层.py` 的「派生 陈旧/记账 vs 实存」判据是**同一口径的两侧**：
#    改这里必须同步改那里（t5 侧注释里有对应行号指引）。
def stale_candidates(con, freq):
    """全窗口内「1min 记账比本频更新」的候选日（set[date]）。"""
    return {r[0] for r in con.execute(
        "SELECT o.trade_date FROM ("
        "  SELECT trade_date, MAX(imported_at) t FROM import_log WHERE freq='1min' GROUP BY 1) o "
        "JOIN ("
        "  SELECT trade_date, MAX(imported_at) t FROM import_log WHERE freq=? GROUP BY 1) h "
        "  ON h.trade_date = o.trade_date WHERE o.t > h.t", [freq]).fetchall()}


def day_identity(con, tab, n, d):
    """单日内容级恒等式：1min 与派生表在该日的 (SUM(vol), MAX(high), MIN(low)) 必须相等。

    返回 `(True|False|None, 明细)`：`None` = 无法核对（1min 该日无行，交给人工/判据点名）。
    **为什么是这三个量**：它们对分桶不变（桶内 max/min 是不变式；vol 为 BIGINT，求和可精确
    比较）⇒ 是"同一批 1min 行"的充分指纹。`COUNT(*)` 会随频率变化、`SUM(amount)` 是 DOUBLE
    有求和次序误差，都不能用来判等。区间必须是**半开**（`>= 当日 00:00` 且 `< 次日 00:00`），
    与 bucket_sql/day_sql 一致。
    """
    lo, hi = day_range(d)
    where = (f"trade_date = DATE '{d.isoformat()}'" if n is None
             else f"trade_time >= {lo} AND trade_time < {hi}")
    exp = con.execute(
        f"SELECT SUM(vol), MAX(high), MIN(low) FROM minute_1_adj "
        f"WHERE trade_time >= {lo} AND trade_time < {hi}").fetchone()
    got = con.execute(
        f"SELECT SUM(vol), MAX(high), MIN(low) FROM {tab} WHERE {where}").fetchone()
    detail = f"1min vol={exp[0]} high={exp[1]} low={exp[2]} vs 派生 vol={got[0]} " \
             f"high={got[1]} low={got[2]}"
    if exp[0] is None:
        return None, detail
    return (got[0] is not None and int(got[0]) == int(exp[0])
            and got[1] == exp[1] and got[2] == exp[2]), detail


def _as_dates(day_dates):
    """`day_dates` 元素可能是 date / datetime / 'YYYY-MM-DD' / 'YYYYMMDD' ⇒ 归一成 `date`。"""
    from datetime import date as _d, datetime as _dt
    out = []
    for d in day_dates:
        if isinstance(d, _dt):
            out.append(d.date())
        elif isinstance(d, _d):
            out.append(d)
        else:
            s = str(d).replace("-", "")[:8]
            out.append(_d(int(s[:4]), int(s[4:6]), int(s[6:])))
    return out


def _day_counts(con, tab, date_expr, day_dates):
    """目标表在给定日子里的逐日行数 `{date: n}`（不存在 ⇒ 0）。"""
    if not day_dates:
        return {}
    got = dict(con.execute(
        f"SELECT {date_expr} d, count(*) FROM {tab} "
        f"WHERE {date_expr} >= DATE '{day_dates[0]}' AND {date_expr} <= DATE '{day_dates[-1]}' "
        f"GROUP BY 1").fetchall())
    return {d: int(got.get(d, 0)) for d in _as_dates(day_dates)}


def insert_chunk(con, freq, tab, n, lo, hi, date_expr, day_dates):
    """事务内:派生 INSERT + import_log 逐日记账 + **写后读回对账**（DEF-20261026-32）。

    🔴 原先的病灶：`import_log.rows` 由**目标表反推**（账实同源）⇒ 少写就一起少记，
    两边永远对得上、永远看不见（这正是缺陷单说的"出问题时连对账都查不出来"）。
    现在改成三步：
      ① 用**同一条派生 SQL** 外包一层 `count(*)` 算出**源侧应有**的逐日行数（口径零漂移）；
      ② 插入前/后各数一次目标表的逐日行数 ⇒ **增量**必须逐日等于源侧应有值
         （用增量而不是绝对值：该日若已有历史行，绝对值本来就对不上）；
      ③ 不符 ⇒ `ROLLBACK` + 抛 `WriteVerifyError`（账本连写都不写）。
    代价：多一次源侧聚合 + 两次窄窗口 count（走分区裁剪，实测秒级）。
    """
    sql = day_sql() if n is None else bucket_sql(n)
    sql = sql.replace("{lo}", lo).replace("{hi}", hi)
    _days = _as_dates(day_dates)
    con.execute("BEGIN TRANSACTION")
    try:
        # ① 源侧应有（同一条 SQL 外包 count；不另写一份分桶逻辑 ⇒ 不会口径漂移）
        # 🔴 2026-10-28（DEF-20261028-02）：这里**必须用调用方给的 `date_expr`**，不能写死
        #    `CAST(trade_time AS DATE)` —— 日K分支（`day_sql()`）只产出 `trade_date`，没有
        #    `trade_time` ⇒ 每个新交易日的日K插入都 Binder Error（10-27 18:30 首次真红）。
        #    潜伏原因：10-26 加这段写后核对时没带回归，而当时所有日子都已派生 ⇒ 不插入就永不触发。
        exp = {d: int(c) for d, c in con.execute(
            f"SELECT {date_expr} d, count(*) FROM ({sql}) GROUP BY 1").fetchall()}
        before = _day_counts(con, tab, date_expr, day_dates)      # ② 插入前基数
        con.execute(f"INSERT INTO {tab} {sql}")
        after = _day_counts(con, tab, date_expr, day_dates)
        bad = [(d, exp.get(d, 0), after.get(d, 0) - before.get(d, 0)) for d in _days
               if (after.get(d, 0) - before.get(d, 0)) != exp.get(d, 0)]
        if bad:
            raise WriteVerifyError(
                f"{tab}（freq={freq}）写后读回不符 —— 逐日 (日, 源侧应有, 实增)："
                + "、".join(f"{d}({e},{g})" for d, e, g in bad[:5])
                + "；**拒绝当作成功**（已 ROLLBACK，账本不写）")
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


# ── 🔴 C-03（2026-10-18 数据层审查 · 修复包 D）：`--dry-run` 必须真不写 ──────────────
# 发现：docstring 一直写「--dry-run 只看补齐计划,不写库」，而 ensure_objects(con) 在
# main() 里**无条件**执行（在任何 dry-run 判断之前）⇒ 一次"只看一眼计划"的诊断动作会跑完
# 4×CREATE TABLE IF NOT EXISTS + **2×CREATE OR REPLACE VIEW** ⇒ 生产 biz 的两个视图定义被
# 当时源码静默替换、并取 catalog 写锁（同族先例：ind.rs:352-356 的 MDT-01「旗标要么说实话、
# 要么报错，不再有第三种状态」）。
# 修法：把 DDL 收敛到**唯一入口** `prepare_schema()`，dry-run 直接返回 —— 自检里既跑行为
# （内存库：dry-run 后表/视图都不许出现；正例：非 dry-run 必须建出来），也钉结构
# （`ensure_objects(con)` 的调用点只能有一个，且在 `if dry_run: return` **之后**）。
def prepare_schema(con, dry_run):
    """建表/视图的唯一入口（main 只经这里落 DDL）。`dry_run=True` ⇒ 一行都不写。"""
    if dry_run:
        return False
    ensure_objects(con)
    return True


def self_test():
    """`--self-test`：全部在**内存 DuckDB** 上跑，不连生产库、不写任何库。

    每条判据都对着一次真实发现（能红才算）：
      C03-1  `--dry-run` 不建 DDL（含 2×CREATE OR REPLACE VIEW）—— 修前无条件建
      C03-1b 结构钉：`ensure_objects(con)` 只有一个调用点且在 `if dry_run` 之后
      C03-2  `--force` 不带 `--date` ⇒ rc=2（子进程实跑；校验在建连之前，不碰库）
      C02-1  `stale_candidates` 能捞出「1min 记账更新」的日子
      C02-2  `day_identity` 内容级复核：一致 True / 旧值留库 False / 1min 无行 None
      C32-1  `insert_chunk` **日K分支**（n=None）真插一次：账实相符（修前 100% Binder Error）
      C32-2  `insert_chunk` **5min 桶分支**真插一次（防只顾日K把桶分支改坏）
    """
    from datetime import date
    import subprocess

    fails = []

    def chk(name, cond, extra=""):
        print(("  [ok]   " if cond else "  [FAIL] ") + name + (f" | {extra}" if extra else ""))
        if not cond:
            fails.append(name)

    # ── C03-1 行为：dry-run 不建表/视图；正例必须建出来（防"函数什么都不做"的假绿）
    con = duckdb.connect()          # in-memory
    prepare_schema(con, True)
    n_tab = con.execute("SELECT count(*) FROM duckdb_tables() "
                        "WHERE table_name IN ('minute_5_adj','minute_15_adj',"
                        "'minute_30_adj','day_adj')").fetchone()[0]
    n_view = con.execute("SELECT count(*) FROM duckdb_views() "
                         "WHERE view_name IN ('week_adj','minute_60_adj')").fetchone()[0]
    chk("C03-1 dry-run 不写库（0 表 0 视图）", n_tab == 0 and n_view == 0,
        f"tables={n_tab} views={n_view}")
    prepare_schema(con, False)
    n_tab2 = con.execute("SELECT count(*) FROM duckdb_tables() "
                         "WHERE table_name IN ('minute_5_adj','minute_15_adj',"
                         "'minute_30_adj','day_adj')").fetchone()[0]
    n_view2 = con.execute("SELECT count(*) FROM duckdb_views() "
                          "WHERE view_name IN ('week_adj','minute_60_adj')").fetchone()[0]
    chk("C03-1 正例（非 dry-run）仍必须建出 4 表 2 视图", n_tab2 == 4 and n_view2 == 2,
        f"tables={n_tab2} views={n_view2}")

    # ── C03-1b 结构钉：调用点唯一且在守卫之后
    # ⚠️ 只认**整行就是那条调用**的行（`ln.strip() == "ensure_objects(con)"`）——
    #    否则本自检自己的源码行/注释里提到这个名字就会被数成调用点（实测踩过一次）。
    lines = Path(__file__).read_text(encoding="utf-8").splitlines()
    defs = [i for i, ln in enumerate(lines) if ln.startswith("def prepare_schema")]
    calls = [i for i, ln in enumerate(lines) if ln.strip() == "ensure_objects(con)"]
    ok_struct = (len(defs) == 1 and len(calls) == 1 and calls[0] > defs[0]
                 and any("if dry_run" in ln for ln in lines[defs[0]:calls[0]]))
    chk("C03-1b ensure_objects(con) 唯一调用点在 prepare_schema 的守卫之后",
        ok_struct, f"def@{defs} call@{calls}")

    # ── C03-2 子进程实跑：--force 无 --date ⇒ bad_args rc=2（且不建连）
    r = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--force", "--json"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    chk("C03-2 --force 无 --date ⇒ rc=2 + bad_args envelope",
        r.returncode == 2 and '"bad_args"' in (r.stdout or ""),
        f"rc={r.returncode} out={(r.stdout or '').strip()[:100]}")

    # ── C02-1/C02-2 陈旧检测（内存库，合成 1min/派生/记账）
    con2 = duckdb.connect()
    con2.execute("CREATE TABLE import_log (freq VARCHAR, trade_date DATE, rows BIGINT,"
                 " imported_at TIMESTAMP, dropped BIGINT)")
    con2.execute("""
        INSERT INTO import_log VALUES
          ('1min', DATE '2026-10-15', 10, TIMESTAMP '2026-10-16 09:00:00', 0),
          ('5min', DATE '2026-10-15',  2, TIMESTAMP '2026-10-15 17:00:00', 0),
          ('1min', DATE '2026-10-16', 10, TIMESTAMP '2026-10-16 17:30:00', 0),
          ('5min', DATE '2026-10-16',  2, TIMESTAMP '2026-10-16 17:31:00', 0)""")
    con2.execute("CREATE TABLE minute_1_adj (ts_code VARCHAR, trade_time TIMESTAMP,"
                 " open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, vol BIGINT, amount DOUBLE)")
    con2.execute("CREATE TABLE minute_5_adj (ts_code VARCHAR, trade_time TIMESTAMP,"
                 " vol BIGINT, high DOUBLE, low DOUBLE)")
    con2.execute("INSERT INTO minute_1_adj VALUES"
                 " ('a.SH', TIMESTAMP '2026-10-15 09:35:00', 1, 2, 1, 2, 100, 1.0),"
                 " ('a.SH', TIMESTAMP '2026-10-15 09:40:00', 2, 3, 2, 3, 50, 1.0)")
    con2.execute("INSERT INTO minute_5_adj VALUES"
                 " ('a.SH', TIMESTAMP '2026-10-15 09:35:00', 100, 2, 1),"
                 " ('a.SH', TIMESTAMP '2026-10-15 09:40:00', 50, 3, 2)")
    got = stale_candidates(con2, "5min")
    chk("C02-1 陈旧候选 = {2026-10-15}（10-16 记账更晚 ⇒ 不算）",
        got == {date(2026, 10, 15)}, f"{sorted(got)}")
    ok, detail = day_identity(con2, "minute_5_adj", 5, date(2026, 10, 15))
    chk("C02-2a 内容一致 ⇒ True", ok is True, detail)
    con2.execute("UPDATE minute_5_adj SET vol = 999"
                 " WHERE trade_time = TIMESTAMP '2026-10-15 09:40:00'")
    ok, detail = day_identity(con2, "minute_5_adj", 5, date(2026, 10, 15))
    chk("C02-2b 旧值留库（1min 已重导）⇒ False（这正是 C-02 的静默面）", ok is False, detail)
    con2.execute("DELETE FROM minute_1_adj")
    ok, detail = day_identity(con2, "minute_5_adj", 5, date(2026, 10, 15))
    chk("C02-2c 1min 该日无行 ⇒ None（不删不写，点名人工确认）", ok is None, detail)
    con2.close()

    # ── DEF-20261028-02 回归：`insert_chunk` 的**两个分支都要真插一次** ────────────────
    # 病灶：源侧应有行数的外包 count 写死 `CAST(trade_time AS DATE)`，而日K分支（`day_sql()`）
    # 只产出 `trade_date` ⇒ 每个新交易日的日K插入都 Binder Error（2026-10-27 18:30 起实红，
    # 潜伏一天因为当时所有历史日都已派生、`insert_chunk` 根本没被调用）。
    # ⚠️ 只测 SQL 字符串或只测桶分支都拦不住 ⇒ 这条必须是行为级、必须覆盖 n=None。
    con3 = duckdb.connect()
    prepare_schema(con3, False)
    con3.execute("CREATE TABLE import_log (freq VARCHAR, trade_date DATE, rows BIGINT,"
                 " imported_at TIMESTAMP, dropped BIGINT)")
    con3.execute("CREATE TABLE minute_1_adj (ts_code VARCHAR, trade_time TIMESTAMP,"
                 " open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, vol BIGINT, amount DOUBLE)")
    con3.execute(
        "INSERT INTO minute_1_adj VALUES"
        " ('a.SH', TIMESTAMP '2026-10-15 09:35:00', 10, 12,  9, 11, 100, 1000.0),"
        " ('a.SH', TIMESTAMP '2026-10-15 09:40:00', 11, 13, 10, 12,  50,  600.0),"
        " ('b.SZ', TIMESTAMP '2026-10-15 14:59:00',  5,  6,  4,  5,  70,  350.0)")
    d0 = date(2026, 10, 15)
    lo, hi = day_range(d0)
    try:
        insert_chunk(con3, "1day", "day_adj", None, lo, hi, "trade_date", [d0])
        ok_day, why = True, ""
    except Exception as e:                      # noqa: BLE001 —— 自检要把真实异常原样报出来
        ok_day, why = False, f"{type(e).__name__}: {e}"
    n_day = con3.execute("SELECT count(*) FROM day_adj").fetchone()[0]
    n_day_log = con3.execute("SELECT count(*) FROM import_log WHERE freq='1day'").fetchone()[0]
    id_ok, id_detail = day_identity(con3, "day_adj", None, d0)
    chk("C32-1 insert_chunk 日K分支（n=None）跑通 + 账实相符",
        ok_day and n_day == 2 and n_day_log == 1 and id_ok is True,
        f"ok={ok_day} rows={n_day} log={n_day_log} {why or id_detail}")
    try:
        insert_chunk(con3, "5min", "minute_5_adj", 5, lo, hi, "CAST(trade_time AS DATE)", [d0])
        ok_5, why5 = True, ""
    except Exception as e:                      # noqa: BLE001
        ok_5, why5 = False, f"{type(e).__name__}: {e}"
    n5 = con3.execute("SELECT count(*) FROM minute_5_adj").fetchone()[0]
    n5_log = con3.execute("SELECT count(*) FROM import_log WHERE freq='5min'").fetchone()[0]
    chk("C32-2 insert_chunk 5min 桶分支跑通（防只顾日K把桶分支改坏）",
        ok_5 and n5 == 3 and n5_log == 1, f"ok={ok_5} rows={n5} log={n5_log} {why5}")
    con3.close()
    con.close()

    print(f"  ==> 自检 {'PASS' if not fails else f'FAIL（{len(fails)} 项）: ' + '；'.join(fails)}")
    return 0 if not fails else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--date", type=str, default="", help="只处理该日 YYYYMMDD")
    ap.add_argument("--force", action="store_true", help="配合 --date:先删后重算")
    ap.add_argument("--json", action="store_true", help="机器接口:末尾输出 JSON envelope")
    ap.add_argument("--self-test", action="store_true", help="只跑内置自检（内存库,不连生产）")
    args = ap.parse_args()

    def emit(ok, data=None, code="", msg=""):
        if not args.json:
            return
        # 2026-12-01（DEF-20261110-37）：走共享层正本；成功路径逐字节一致
        # （`{schema,ok,command,data}`、ensure_ascii=True），失败路径按契约 §1.A 多扁平 code/msg。
        from _cli import emit_envelope                              # noqa: PLC0415
        emit_envelope("派生频率落地", ok, data=data, code=code, msg=msg, ensure_ascii=True)

    if args.self_test:
        return self_test()

    # C-03：`--force` 不带 `--date` 原先是**静默无效**（`if only and args.force:` 在
    # `only is None` 时整段跳过，仍打印「无缺失 ✓ / DONE ✓」rc=0）。改为 fail-closed：
    # 校验在**建连之前** ⇒ 连库都不碰（自检 C03-2 就靠这一点当负例）。
    if args.force and not args.date:
        log("bad_args: --force 必须配合 --date（否则无从指定要删哪一天）")
        emit(False, code="bad_args", msg="--force 必须配合 --date（此前被静默忽略）")
        return 2

    t0 = time.time()
    only = None
    if args.date:
        from datetime import datetime
        only = {datetime.strptime(args.date, "%Y%m%d").date()}

    # 2026-09-28 DuckLake 切换:业务层主库 = ducklake(SQLite catalog + parquet,须 WAL)
    con = duckdb.connect()
    lake_attach(con, "biz", ro=False, use=True)
    con.execute("SET threads=6")
    # 4GB = **实测后下调**（DEF-20261110-69；原 10GB 是历史拍脑袋值，无实测依据）。
    # 2026-11-11 实测（月级 = 本脚本内存大头，chunk 区间就是整月，见 `month_range(dts[0])`）：
    #   · 只读聚合（`SELECT day, count(*) FROM (<bucket_sql>) GROUP BY 1`，2026-09，5min）：
    #     2.2s / 峰值 WorkingSet **0.485GB** / 0 溢写；
    #   · **真写路径**（同一段 INSERT 写进工作区临时 DuckLake，代码路径与生产一致）：
    #     1 个月 5min 5,477,996 行 = 5.5s / **1.180GB**；3 个月（2026-07~09）= 14.1s / **1.299GB** / 0 溢写；
    #     30min（最重桶）1 个月 = 2.4s / 0.430GB；**10GB 档跑同一 3 个月峰值同样 1.300GB**
    #     ⇒ 峰值由数据规模决定、与 memory_limit 无关，10GB 档纯属浪费预算。
    #   ⇒ 4GB 留 3 倍余量；超限时仍有 `temp_directory` 溢写兜底（下一条 SET）。
    con.execute("SET memory_limit='4GB'")
    # C-03：dry-run 连临时目录都不建（此前的 `--dry-run` 会 mkdir + 跑完 DDL 再报计划）
    if not args.dry_run:
        Path(TMP_DIR).mkdir(parents=True, exist_ok=True)
        con.execute(f"SET temp_directory='{TMP_DIR}'")

    n1 = con.execute("SELECT COUNT(*) FROM import_log WHERE freq='1min'").fetchone()[0]
    if n1 == 0:
        log("import_log 无 1min 记录,业务层未建成,退出")
        emit(False, code="no_data", msg="import_log 无 1min 记录,业务层未建成")
        return 1
    # C-03：DDL 的唯一入口（dry-run 时**一行都不写**，见 prepare_schema 的注释）
    prepare_schema(con, args.dry_run)

    one_dates = {r[0] for r in con.execute(
        "SELECT trade_date FROM import_log WHERE freq='1min'").fetchall()}
    log(f"1min 已入库 {len(one_dates)} 个交易日({min(one_dates)} ~ {max(one_dates)})")

    plan_total, done, healed = 0, 0, {}
    for freq, tab, n in FREQS:
        have = {r[0] for r in con.execute(
            "SELECT trade_date FROM import_log WHERE freq=?", [freq]).fetchall()}
        # ── C-02：先捞陈旧日（1min 记账比本频新），再内容级复核 —— 只在**内容真不一致**时动手
        stale = []
        for d in sorted(stale_candidates(con, freq)):
            ok, detail = day_identity(con, tab, n, d)
            if ok is False:
                stale.append(d)
                log(f"[{freq}] {d} **陈旧**（1min 重导后本频未重算）: {detail}")
            elif ok is None:
                log(f"[{freq}] {d} 记账比 1min 旧但 1min 该日无行 ⇒ 无法核对,跳过(人工确认)")
            else:
                log(f"[{freq}] {d} 记账比 1min 旧但内容一致(冗余重导) ⇒ 不重算")
        if stale and not args.dry_run:
            for d in stale:
                delete_day(con, tab, n, d)
                con.execute("DELETE FROM import_log WHERE freq=? AND trade_date=?", [freq, d])
                have.discard(d)          # 删完记账 ⇒ 自动落回 miss，走正常重建路径
                healed.setdefault(freq, []).append(str(d))
                log(f"[{freq}] {d} 已删旧数据(陈旧重算)")
        if only and args.force:
            d = sorted(only)[0]
            if d in have:
                delete_day(con, tab, n, d)
                con.execute("DELETE FROM import_log WHERE freq=? AND trade_date=?", [freq, d])
                log(f"[{freq}] {d} 已删旧数据(--force)")
            have.discard(d)
        miss = sorted((only or one_dates) - have)
        if not miss:
            if stale:                       # dry-run 才会到这（真跑时陈旧日已并入 miss）
                log(f"[{freq}] 无缺失但有陈旧 {len(stale)} 日待重算:"
                    f" {stale[0]} ~ {stale[-1]}")
                plan_total += len(stale)
            else:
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
        log(f"dry-run 结束:共缺 {plan_total} 日块 × 4 频率（**未写库**：DDL/删/插都没跑）")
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
    log(f"  {_wljust('week_adj(视图)', 14)}{nw:>13,} 行")
    if healed:                              # C-02：陈旧重算必须出现在人读输出与机器接口里
        n_healed = sum(len(v) for v in healed.values())
        log(f"  陈旧重算(C-02): {n_healed} 日块 —— "
            + "; ".join(f"{k}: {len(v)} 日({v[0]} ~ {v[-1]})" for k, v in sorted(healed.items())))
    log(f"DONE ✓ 耗时 {time.time() - t0:.0f}s")
    emit(True, {"mode": "force" if args.force else "reconcile",
                "date": args.date or None, "produced": produced,
                "stale_healed": {k: len(v) for k, v in sorted(healed.items())},
                "elapsed_s": round(time.time() - t0)})
    con.close()
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    return 0


if __name__ == "__main__":
    raise SystemExit(_LOG.run(main))
