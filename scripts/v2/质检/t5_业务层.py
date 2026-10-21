"""T5 业务层:import_log 对账 + 复权抽样 + 不可能值护栏 + 派生频率核对 + 60min 视图 + 元数据表检查
用法：%PY% scripts\v2\质检\t5_业务层.py [--json] [--self-test]（也由 run_all.py 以模块方式调用）
成本受控:只查最近 5 个交易日对账;复权抽样用固定 3 只 × 最新日(小切片),不做全表抽样;
派生频率(5/15/30min/日K)对最近 1 日做重算往返;60min 视图按 30min 汇总核对。
(2026-09-21:抽验日/因子年文件改为按事实层最新日动态推导)
(2026-09-22:抽验日改为"事实层 ∩ 业务层"共同覆盖的最新日——事实层领先时不再崩;
 业务层落后事实层单列为 FAIL 提示,属未跑日更而非数据错误)
(2026-09-28:DuckLake 切换——业务层 = ducklake catalog+data,原 minute_v2 退役)
(2026-10-18:C-02 修复包 D——新增「派生 4 频 记账 vs 实存」+「全窗口陈旧日(1min 重导后
 派生未重算)」两条判据,见 derived_ledger_report();自检 --self-test 可自证能红)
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
_KNOWN_FLAGS = ("--json", "--self-test")   # CLI 参数白名单（2026-09-30 审计 P0-2）

import os
from pathlib import Path

from _common import duck, out

# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 这个头**自足**（不依赖本文件已导入什么）：早期版本用裸 `sys`/`Path`，
#    碰上 `import sys as _sys_enc` 或只有 `pathlib.Path` 的文件就没绑定 ⇒ NameError，
#    而它只在**真跑/被 import 时**才炸（实测 t5_业务层 拖垮 run_all ⇒ T1~T10 全不可用）。
import sys as _sys_p
import pathlib as _pl_p
_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402

# 业务层 = DuckLake(2026-09-28 切换):catalog + parquet 数据目录;须 LOAD ducklake 后 ATTACH
LAKE_ATTACH = "ducklake:sqlite:E:/A-data/ducklake/catalog.db"
LAKE_DATA = "E:/A-data/ducklake/data"
V2_1MIN = FACT_ROOT / "1min"
FAC_DIR = FACT_ROOT / "adj_factor"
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


# ══════════════════════════════════════════════════════════════════════════════
# 🔴 C-02（2026-10-18 数据层审查 · 修复包 D）：派生层的「记账 vs 实存」+「陈旧日」对账
#
# 为什么需要：`build-biz --date X --force` 重导历史日后，派生 4 频对 X 的旧值**永远留库**
# —— 重导只删写 `minute_1_adj` 与 `freq='1min'` 的记账（main.rs:369-386），派生 4 频的
# 数据与记账一个字不动 ⇒ 每晚第 ⑤ 步照常打印「无缺失 ✓」。而旧判据覆盖不到：
#   ① 上面第 3 段的往返核对只比 `d = min(dmax, one_max)` **一天**；
#   ② 第 1 段的 import_log 对账**只对 freq='1min'** 做。
# ⇒ 历史日的内容漂移既不在往返面、也不在对账面（旧版 T5/健康检查/status 全绿）。
#
# 本函数两条判据（都只查 import_log 小表 + **按日预过滤**的派生表，秒级）：
#   A. 逐频 记账 vs 实存：最近 n_dates 个 1min 入库日，`import_log.rows` 必须等于当日实存行数；
#      「表里有行、记账没有」也算不一致。
#   B. 全窗口陈旧：`1min.imported_at > 本频.imported_at` 的候选日做**内容级**复核
#      （SUM(vol)/MAX(high)/MIN(low) 对分桶不变 ⇒ 同一批 1min 行的充分指纹），
#      真不一致 ⇒ 判红。⚠️ 只凭时间戳会**误判**（实测 2026-09-18 就是"冗余重导"：
#      1min 记账比派生新 2 天，而四个频的内容逐值一致）⇒ 必须内容级复核，否则判据会假红。
#      自愈入口 = `scripts\v2\落地\派生频率落地.py`（那边做同样的复核后删旧重算）。
# ⚠️ 与 `派生频率落地.py::stale_candidates/day_identity` 是**同一口径的两侧**：
#    那边是自愈、这边是判据；改一侧必须同步改另一侧。
# ══════════════════════════════════════════════════════════════════════════════
def day_identity(con, prefix, tab, is_day, d):
    """单日内容级恒等式 → `(True|False|None, 明细, 派生侧是否有行)`；None = 1min 该日无行，无法核对。"""
    lo, hi = f"DATE '{d}'", f"DATE '{d}' + INTERVAL 1 DAY"
    exp = con.execute(
        f"SELECT SUM(vol), MAX(high), MIN(low) FROM {prefix}minute_1_adj "
        f"WHERE trade_time >= {lo} AND trade_time < {hi}").fetchone()
    cond = f"trade_date = {lo}" if is_day else f"trade_time >= {lo} AND trade_time < {hi}"
    got = con.execute(
        f"SELECT SUM(vol), MAX(high), MIN(low) FROM {prefix}{tab} WHERE {cond}").fetchone()
    detail = f"1min vol={exp[0]} vs {tab} vol={got[0]}（high {exp[1]}/{got[1]}，low {exp[2]}/{got[2]}）"
    if exp[0] is None:
        return None, detail, got[0] is not None
    return (got[0] is not None and int(got[0]) == int(exp[0])
            and got[1] == exp[1] and got[2] == exp[2]), detail, got[0] is not None


def derived_ledger_report(con, prefix="biz.", n_dates=N_DATES):
    """C-02 判据本体（`prefix` 可注入 ⇒ 自检在内存库上跑同一段 SQL）。返回 (notes, fails)。"""
    notes, fails = [], []
    days = [r[0] for r in con.execute(
        f"SELECT trade_date FROM {prefix}import_log WHERE freq='1min' "
        f"ORDER BY trade_date DESC LIMIT {n_dates}").fetchall()]

    # ── A. 逐频 记账 vs 实存（最近 n_dates 个 1min 入库日）
    for freq, tab in DERIVED:
        for d in sorted(days):
            cond = (f"trade_date = DATE '{d}'" if freq == "1day"
                    else f"trade_time >= DATE '{d}' AND trade_time < DATE '{d}' + INTERVAL 1 DAY")
            n_act = con.execute(f"SELECT COUNT(*) FROM {prefix}{tab} WHERE {cond}").fetchone()[0]
            r = con.execute(
                f"SELECT rows FROM {prefix}import_log WHERE freq=? AND trade_date=?",
                [freq, d]).fetchone()
            n_log = r[0] if r else None
            if n_log is None or int(n_act) != int(n_log):
                fails.append(f"{tab} {d} 记账 vs 实存不一致（记账 {n_log} / 实存 {n_act:,}）")
        notes.append(f"  派生 {tab:<14}记账对账（最近 {len(days)} 日）: "
                     + ("一致 ✓" if not any(tab in f for f in fails) else "见 FAIL"))

    # ── B. 全窗口陈旧候选（1min 记账比本频新）→ 内容级复核
    for freq, tab in DERIVED:
        cand = [r[0] for r in con.execute(
            f"SELECT o.trade_date FROM (SELECT trade_date, MAX(imported_at) t FROM "
            f"{prefix}import_log WHERE freq='1min' GROUP BY 1) o JOIN (SELECT trade_date, "
            f"MAX(imported_at) t FROM {prefix}import_log WHERE freq=? GROUP BY 1) h "
            f"ON h.trade_date = o.trade_date WHERE o.t > h.t ORDER BY 1", [freq]).fetchall()]
        stale, unver = [], []
        for d in cand:
            ok, detail, has_derived = day_identity(con, prefix, tab, freq == "1day", d)
            if ok is False:
                stale.append((d, detail))
            elif ok is None and has_derived:
                # 1min 该日一行都没有、派生却留着行 ⇒ 派生数据无法由 1min 复现（"只删不建"的后遗症）
                unver.append((d, detail))
        if stale:
            for d, detail in stale:
                fails.append(f"{tab} {d} **陈旧**：1min 重导后本频未重算（{detail}）")
        if unver:
            for d, detail in unver:
                fails.append(f"{tab} {d} 1min 无行而派生有行（无法由 1min 复现，需人工确认）：{detail}")
        notes.append(f"  派生 {tab:<14}陈旧候选（全窗口 {len(cand)} 日）: "
                     f"{'内容级复核一致 ✓（冗余重导，不必重算）' if cand and not stale and not unver else ('无' if not cand else '见 FAIL')}")
    return notes, fails


def self_test():
    """`--self-test`：内存 DuckDB 造 5 频合成数据，验证 C-02 判据**能红能绿**（不连生产库）。"""
    import duckdb as _dd

    tables = (("minute_1_adj", "trade_time"), ("minute_5_adj", "trade_time"),
              ("minute_15_adj", "trade_time"), ("minute_30_adj", "trade_time"),
              ("day_adj", "trade_date"))
    fails = []

    def chk(name, cond, extra=""):
        print(("  [ok]   " if cond else "  [FAIL] ") + name + (f" | {extra}" if extra else ""))
        if not cond:
            fails.append(name)

    def build():
        c = _dd.connect()
        c.execute("CREATE TABLE import_log (freq VARCHAR, trade_date DATE, rows BIGINT,"
                  " imported_at TIMESTAMP, dropped BIGINT)")
        for tab, key in tables:
            c.execute(f"CREATE TABLE {tab} (ts_code VARCHAR, {key} {'TIMESTAMP' if key == 'trade_time' else 'DATE'},"
                      " vol BIGINT, high DOUBLE, low DOUBLE)")
        # 两天数据：D1 正常；D2 是 D1 + 一天
        for i, (day, vol1, vol5) in enumerate(
                ((("2026-10-15"), 300, 300), (("2026-10-16"), 200, 200))):
            c.execute(f"INSERT INTO {tables[0][0]} VALUES"
                      f" ('a.SH', TIMESTAMP '{day} 09:35:00', {vol1}, 8, 7)")
            for tab in ("minute_5_adj", "minute_15_adj", "minute_30_adj"):
                c.execute(f"INSERT INTO {tab} VALUES ('a.SH', TIMESTAMP '{day} 09:35:00',"
                          f" {vol5}, 8, 7)")
            c.execute(f"INSERT INTO day_adj VALUES ('a.SH', DATE '{day}', {vol5}, 8, 7)")
            c.execute(f"INSERT INTO import_log VALUES ('1min', DATE '{day}', 1,"
                      f" TIMESTAMP '{day} 17:30:00', 0)")
            for f in ("5min", "15min", "30min", "1day"):
                c.execute(f"INSERT INTO import_log VALUES ('{f}', DATE '{day}', 1,"
                          f" TIMESTAMP '{day} 17:31:00', 0)")
        return c

    # ① 干净 ⇒ 绿
    c = build()
    notes, f1 = derived_ledger_report(c, prefix="")
    chk("C02-A/B 干净数据 ⇒ 0 FAIL", not f1, f"{f1}")
    # ② 记账与实存不符 ⇒ 红
    c.execute("UPDATE import_log SET rows = 99 WHERE freq='5min' AND trade_date=DATE '2026-10-16'")
    _, f2 = derived_ledger_report(c, prefix="")
    chk("C02-A 记账错（99 vs 实存 1）⇒ 判红", any("记账 vs 实存" in x for x in f2), f"{f2[:1]}")
    c.close()
    # ③ 1min 重导 + 派生留旧值 ⇒ 红（C-02 的正身）
    c = build()
    c.execute("UPDATE import_log SET imported_at = TIMESTAMP '2026-10-16 18:00:00'"
              " WHERE freq='1min' AND trade_date=DATE '2026-10-16'")
    c.execute("UPDATE minute_5_adj SET vol = 999 WHERE trade_time = TIMESTAMP '2026-10-16 09:35:00'")
    _, f3 = derived_ledger_report(c, prefix="")
    chk("C02-B 1min 重导而 5min 留旧值 ⇒ 判红（旧版 T5 全绿的那一面）",
        any("陈旧" in x and "minute_5_adj" in x for x in f3), f"{f3[:1]}")
    c.close()
    # ④ 1min 重导但内容一致（冗余重导）⇒ 不许假红
    c = build()
    c.execute("UPDATE import_log SET imported_at = TIMESTAMP '2026-10-16 18:00:00'"
              " WHERE freq='1min' AND trade_date=DATE '2026-10-16'")
    _, f4 = derived_ledger_report(c, prefix="")
    chk("C02-B 冗余重导（内容逐值一致）⇒ 不许假红（实测 2026-09-18 就是这种）",
        not f4, f"{f4}")
    c.close()
    # ⑤ 1min 该日被删而派生留行（"只删不建"的后遗症）⇒ 判红，且**不自动删**
    c = build()
    c.execute("DELETE FROM minute_1_adj WHERE trade_time >= TIMESTAMP '2026-10-16 00:00:00'")
    c.execute("UPDATE import_log SET imported_at = TIMESTAMP '2026-10-16 18:00:00'"
              " WHERE freq='1min' AND trade_date=DATE '2026-10-16'")
    _, f5 = derived_ledger_report(c, prefix="")
    chk("C02-B 1min 该日无行而派生留行 ⇒ 判红（交人工确认，不自动删）",
        any("1min 无行而派生有行" in x for x in f5), f"{f5[:1]}")
    c.close()
    print(f"  ==> T5 自检 {'PASS' if not fails else f'FAIL（{len(fails)} 项）: ' + '；'.join(fails)}")
    return 0 if not fails else 1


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

    # --- 3c C-02(2026-10-18 修复包 D):派生 4 频 记账 vs 实存 + 全窗口陈旧日 ---
    # 旧版只比「最新一天」+ 只对 freq='1min' 做记账对账 ⇒ `build-biz --date X --force`
    # 重导历史日后 5/15/30min+日K 静默留旧值，T5/健康检查/status 全绿（详见函数 docstring）。
    _notes, _fails = derived_ledger_report(con)
    for _n in _notes:
        out(_n)
    fails.extend(_fails)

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
    if "quality_events" in tabs:
        # 处置闭环可见性（2026-10-03 review F-AD-01 连带）：台账原有 369 行里 open 359、
        # accepted 10（全是 2013-11-07 回填）—— 光看台账**分不清"没看"与"看过且确认真实"**。
        # 这里把分布与**最老未复核事件**打出来（不判 FAIL：历史事件属存量，逐条复核不现实）。
        # 本轮关单示范：301139.SZ 2026-09-30 return_jump → accepted（open 359 → 358）。
        qe = con.execute(
            "SELECT status, COUNT(*), MIN(trade_date) FROM biz.quality_events "
            "GROUP BY 1").fetchall()
        _dist = {s: int(n) for s, n, _ in qe}
        _oldest = min((d for s, _, d in qe if s == "open"), default=None)
        out(f"  quality_events: {_dist}"
            + (f"；最老未复核事件 {_oldest}"
               f"（open=从未看过 / accepted=看过且确认真实）" if _oldest else ""))

    # --- 4b 标的集合判据（2026-10-03 review QC-01）---
    # 背景：北交所分钟数据自 2026-09-21 起**整板消失**（09-18 有 343 只 / 82,663 行，
    # 09-21 起 0 只 / 0 行，至 09-30 仍 0 ⇒ 累计 ≈57.9 万行，且每交易日继续少 ≈8.3 万行），
    # 而 **T1~T10 与门禁 14 域里没有任何"标的集合"判据能发现它**：
    #   import_log 与 biz 逐日相等（两侧同源自减）、factor_gap 两侧同源自减、
    #   stock_universe.has_data 这 345 码仍 345/345。
    # 本判据补这一课：① 相邻入库日的标的数**骤降**；② 某板块**整板消失**；
    # ③ 板块覆盖 vs `stock_universe.has_data`（按板块缺失率，个股停牌是噪声故不逐只判）。
    # 已知项登记（例外白名单）：**落盘文件**优先，env 可临时覆盖
    #   文件：`E:\A-data\_state\质检\板块豁免.txt`（每行一个市场后缀，`#` 注释与理由）
    #   env ：ADATA_QC_BOARD_GAP_EXEMPT=BJ（逗号分隔，覆盖/追加都行）
    #   —— 与「对拍规范」的例外登记同精神：**显式登记才能静音，不许默默忽略**；
    #      之所以要落盘：env 只在当次进程有效，靠它静音等于"每次都忘了设"⇒ 门禁长期红
    #      ⇒ 训练人忽略告警（与 status「落后按更新节奏判」同一条教训）。
    #   2026-10-03：`BJ` 已按用户决策登记（北交所暂不使用；断更根因在数据源通道）。
    exempt = set()
    _ex_file = os.path.join(os.environ.get("ADATA_STATE_DIR") or r"E:\A-data\_state",
                            "质检", "板块豁免.txt")
    try:
        if os.path.exists(_ex_file):
            with open(_ex_file, encoding="utf-8") as _f:
                for _ln in _f:
                    _ln = _ln.split("#", 1)[0].strip()
                    if _ln:
                        exempt.add(_ln.upper())
    except Exception as _e:                                          # noqa: BLE001
        out(f"  WARN: 板块豁免文件不可读（{_ex_file}: {_e}），按未登记处理")
    exempt |= {x.strip().upper() for x in
               os.environ.get("ADATA_QC_BOARD_GAP_EXEMPT", "").split(",") if x.strip()}
    days = [r[0] for r in con.execute(
        "SELECT DISTINCT trade_date FROM biz.import_log WHERE freq='1min' "
        "ORDER BY trade_date DESC LIMIT 2").fetchall()]
    if len(days) >= 2:
        stat = {}
        for d in days:
            lo, hi = f"DATE '{d}'", f"DATE '{d}' + INTERVAL 1 DAY"
            r = con.execute(f"""
                SELECT COUNT(DISTINCT ts_code),
                       COUNT(DISTINCT CASE WHEN ts_code LIKE '%.BJ' THEN ts_code END),
                       COUNT(DISTINCT CASE WHEN ts_code LIKE '%.SH' THEN ts_code END),
                       COUNT(DISTINCT CASE WHEN ts_code LIKE '%.SZ' THEN ts_code END)
                  FROM biz.minute_1_adj
                 WHERE trade_time >= {lo} AND trade_time < {hi}""").fetchone()
            stat[d] = {"n": int(r[0]), "BJ": int(r[1]), "SH": int(r[2]), "SZ": int(r[3])}
        d1, d0 = days[0], days[1]                    # d1 较新
        s1, s0 = stat[d1], stat[d0]
        out(f"  标的集合: {d0} {s0['n']:,} 只 → {d1} {s1['n']:,} 只"
            f"(BJ {s0['BJ']}→{s1['BJ']}, SH {s0['SH']}→{s1['SH']}, SZ {s0['SZ']}→{s1['SZ']})")
        if s0["n"] - s1["n"] > 20 and s1["n"] < s0["n"] * 0.99:
            fails.append(f"标的集合骤降: {d0} {s0['n']:,} → {d1} {s1['n']:,}"
                         f"（整批标的消失，先查数据源通道）")
        for mkt in ("BJ", "SH", "SZ"):
            if s0[mkt] > 0 and s1[mkt] == 0:
                msg = f"板块 .{mkt} 整板消失: {d0} {s0[mkt]} 只 → {d1} 0 只"
                if mkt in exempt:
                    out(f"    [豁免] {msg}（已登记：{_ex_file}）")
                else:
                    fails.append(msg + "（新断更？查数据源；已知项请登记例外）")
        if "stock_universe" in tabs:
            uni = {m: int(n) for m, n in con.execute(
                "SELECT right(ts_code, 2) AS mkt, COUNT(*) FROM biz.stock_universe "
                "WHERE has_data GROUP BY 1").fetchall()}
            lo, hi = f"DATE '{d1}'", f"DATE '{d1}' + INTERVAL 1 DAY"
            act = {m: int(n) for m, n in con.execute(f"""
                SELECT right(ts_code, 2) AS mkt, COUNT(DISTINCT ts_code)
                  FROM biz.minute_1_adj
                 WHERE trade_time >= {lo} AND trade_time < {hi} GROUP BY 1""").fetchall()}
            for mkt, n_uni in sorted(uni.items()):
                n_act = act.get(mkt, 0)
                gap = n_uni - n_act
                if gap > 50 and gap > n_uni * 0.2:
                    msg = (f"板块 .{mkt} 最新入库日({d1})只有 {n_act}/{n_uni} 只"
                           f"（缺 {gap}，{gap / n_uni:.0%}）—— 整板断更？"
                           f"修复后需 build-biz 重跑该板块")
                    if mkt in exempt:
                        out(f"    [豁免] {msg}")
                    else:
                        fails.append(msg + f"；已知项请写入 {_ex_file} 登记（或临时用 ADATA_QC_BOARD_GAP_EXEMPT）")
    con.close()

    for f in fails:                     # 独立跑时要能直接看到原因（可读性硬性约定 3）
        out(f"  [FAIL] {f}")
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
    if "--self-test" in _sys_cli.argv:      # C-02 自检：内存库，不连生产
        _sys_cli.exit(self_test())
    verdict, notes = main()
    if "--json" in _sys_cli.argv:
        from _common import emit_verdict
        emit_verdict("T5 业务层", verdict, notes)
    _sys_cli.exit(0 if verdict in ("PASS", "WARN") else 1)
