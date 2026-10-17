# -*- coding: utf-8 -*-
r"""业务层「可从原始层+事实层重建」——**可复现的验证载体**（J3 契约，2026-10-17 立）。

## 它回答什么

老板 2026-10-17 的硬要求：**业务层所有数据都必须能从原始层+事实层重建**（⇒ 它才不参与备份）。
这条要求**必须有个能重复跑的载体**，否则真丢库时只能现场写脚本
—— 2026-10-17 J3 验收那轮就是这么干的（队友 `j3-verify` 现场写了 3 个脚本），
**"现场能重建" ≠ "系统能重建"**。本脚本把那条路固化成资产。

## 判据（任一不满足 ⇒ rc=1；这是它区别于"输出一份 JSON 报告"的地方）

  D1 **对象名集合相等**（表 + 视图）
  D2 **各表行数相等**
  D3 **水位相等**（min/max 日期 + 去重日数/标的数）
  D4 **唯一键唯一**（重建侧）
  D5 **逐值双向 EXCEPT = 0**（含 NULL 语义；这是唯一能抓"行数对但值错"的判据）

## 边界（硬，照 J3 验收口径）

  · 只读在役 lake（`lake_attach(ro=True)`）与 D 盘事实层；
  · 只写 `--out` 指定的临时目录（缺省在 `工作区\业务层重建_<日期>\`）；
  · **不联网**、**不读** `_old_parquet_v2_20261017`（旧副本只做 mtime watch，防"偷读"）；
  · 结构/清单**照抄载体源码**（AST 取字面量，不手抄）⇒ 载体改了口径这里会跟着变。

## 支持的域

  `idx` —— 已实现（唯一数据源 = `D:\A-data\fact\index_day`）。
  其余域（fut/ann/biz/fin/etf/ind/news/pools）见 `工作区\三层架构迁移_20261017\J3重建验证_j3-verify.md`：
  fut 需"原始层快照回放"、ann/crypto **当前不可重建**（原始层 10-13 才上线且无事实层）。
  传未实现域 ⇒ **rc=2 fail-closed**（不静默当通过）。

用法：
  %PY% scripts\v2\质检\业务层重建.py [--domain idx] [--out 目录] [--keep] [--json]
  %PY% scripts\v2\质检\业务层重建.py --self-test      # 判据自证（故意改坏 ⇒ 必须判红）
"""
from __future__ import annotations

import argparse
import ast
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from lakedb import lake_attach                                   # noqa: E402
from 路径 import FACT_ROOT, LEGACY_FACT_DIR_BAK, RAW_ROOT        # noqa: E402

import duckdb                                                    # noqa: E402

CMD = "业务层重建"
CARRIER_IDX = ROOT / "scripts" / "v2" / "落地" / "指数日线腾讯.py"
FACT_IDX = FACT_ROOT / "index_day"
SPILL = ROOT / "_state" / "tmp"


def carrier_indexes() -> list:
    """从载体源码 AST 提取 `INDEXES`（不 import、无副作用）—— 保证与产线同源。"""
    tree = ast.parse(CARRIER_IDX.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "INDEXES":
                    return ast.literal_eval(node.value)
    raise RuntimeError("载体里找不到 INDEXES：%s" % CARRIER_IDX)


def _watch_old() -> dict:
    """证据：重建期间**有没有读 E 侧旧副本** —— 旧副本目录的存在性与 mtime 快照。"""
    d = LEGACY_FACT_DIR_BAK
    try:
        return {"path": str(d), "exists": d.is_dir(),
                "mtime": (d.stat().st_mtime if d.is_dir() else None)}
    except Exception:                                            # noqa: BLE001
        return {"path": str(d), "exists": None, "mtime": None}


def _tables(con, alias: str) -> list:
    return sorted(r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_catalog = ?",
        [alias]).fetchall())


def _excnt(con, a: str, b: str) -> int:
    return con.execute(f"SELECT COUNT(*) FROM (SELECT * FROM {a} EXCEPT SELECT * FROM {b})").fetchone()[0]


def _excnt_sql(con, sa: str, sb: str) -> int:
    """同 `_excnt`，但两侧都传**完整 SELECT**（用于需要裁列的场合，如 `import_log` 排除 `imported_at`）。"""
    return con.execute(f"SELECT COUNT(*) FROM (({sa}) EXCEPT ({sb}))").fetchone()[0]


def rebuild_idx(out: Path, res: dict, mutate=None) -> None:
    """idx 域：事实层 `index_day` → 临时 lake（结构照抄载体 `ensure_db` / `refresh_universe`）。

    `mutate`：**仅供自检** —— 一个 `(con) -> None` 回调，在**对拍之前**执行，
    用来故意把重建侧改坏、验证判据真的能红（判据不能红 = 判据是摆设）。
    """
    if out.exists():
        shutil.rmtree(out)
    (out / "data").mkdir(parents=True, exist_ok=True)
    cat, dat = out / "catalog.db", out / "data"
    # 照 lakedb 建库口径：catalog 先落 WAL（否则读者共享锁阻塞写者提交）
    c = sqlite3.connect(str(cat))
    try:
        c.execute("PRAGMA journal_mode=WAL")
    finally:
        c.close()

    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    if SPILL.is_dir():
        con.execute(f"SET temp_directory='{SPILL.as_posix()}'")
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute(f"ATTACH 'ducklake:sqlite:{cat.as_posix()}' AS rb (DATA_PATH '{dat.as_posix()}')")
    con.execute("USE rb")

    con.execute("""CREATE TABLE IF NOT EXISTS idx_day(
        ts_code VARCHAR, trade_date DATE, open DOUBLE, high DOUBLE,
        low DOUBLE, close DOUBLE, vol BIGINT, amount DOUBLE)""")
    con.execute("""CREATE TABLE IF NOT EXISTS index_universe(
        ts_code VARCHAR, tx_code VARCHAR, name VARCHAR, market VARCHAR,
        first_date DATE, last_date DATE, rows BIGINT, source VARCHAR)""")
    con.execute("""CREATE TABLE IF NOT EXISTS import_log(
        freq VARCHAR, trade_date DATE, rows BIGINT, imported_at TIMESTAMP)""")
    con.execute(f"CREATE VIEW IF NOT EXISTS raw_index_day AS "
                f"SELECT * FROM read_parquet('{FACT_IDX.as_posix()}')")
    con.execute("""CREATE VIEW IF NOT EXISTS week_idx AS
        SELECT ts_code, date_trunc('week', trade_date)::DATE AS week_start,
               first(open ORDER BY trade_date) AS open, max(high) AS high,
               min(low) AS low, last(close ORDER BY trade_date) AS close,
               sum(vol) AS vol, sum(amount) AS amount
        FROM idx_day GROUP BY ts_code, week_start""")
    res["steps"].append("结构：3 表 + 2 视图（照抄载体 ensure_db）")

    g = (FACT_IDX / "*.parquet").as_posix()
    con.execute(f"""INSERT INTO idx_day
        SELECT ts_code, trade_date, open, high, low, close, vol, CAST(amount AS DOUBLE)
        FROM read_parquet('{g}')""")
    res["steps"].append(f"idx_day ← 事实层：{con.execute('SELECT COUNT(*) FROM idx_day').fetchone()[0]:,} 行")

    vals = ", ".join(f"('{tx}','{ts}','{nm}','{ts[-2:]}')" for tx, ts, nm in carrier_indexes())
    con.execute("DELETE FROM index_universe")
    con.execute(f"""INSERT INTO index_universe
        SELECT i.ts, i.tx, i.nm, i.mkt, MIN(d.trade_date), MAX(d.trade_date),
               COUNT(*), 'tencent'
        FROM (VALUES {vals}) AS i(tx, ts, nm, mkt)
        LEFT JOIN idx_day d ON d.ts_code = i.ts
        GROUP BY i.tx, i.ts, i.nm, i.mkt""")
    res["steps"].append("index_universe ← 载体同款 SQL × 事实层聚合")

    con.execute("""INSERT INTO import_log
        SELECT 'day', trade_date, COUNT(*), now() FROM idx_day GROUP BY trade_date""")
    res["steps"].append("import_log ← 逐日 COUNT(*)（imported_at = 重建时刻）")

    # ── 对拍：在役（只读） vs 重建 ──────────────────────────────────────────
    if mutate is not None:                                       # 自检专用：先改坏再看判据红不红
        mutate(con)
    lake_attach(con, "idx", ro=True, use=False)
    tl, tr = _tables(con, "idx"), _tables(con, "rb")
    res["tables_lake"], res["tables_rebuild"] = tl, tr
    res["D1_tables_equal"] = (tl == tr)

    detail, bad = {}, []
    for t in tl:
        if t not in tr:
            continue
        rl = con.execute(f'SELECT COUNT(*) FROM idx."{t}"').fetchone()[0]
        rr = con.execute(f'SELECT COUNT(*) FROM rb."{t}"').fetchone()[0]
        d = {"rows_lake": rl, "rows_rebuild": rr, "rows_equal": rl == rr}
        # 逐值双向 EXCEPT（表与视图都做；视图由基表派生，等价于对基表再验一次）
        d["value_diff_lake_only"] = _excnt(con, f'idx."{t}"', f'rb."{t}"')
        d["value_diff_rebuild_only"] = _excnt(con, f'rb."{t}"', f'idx."{t}"')
        if t == "import_log":
            # 🔴 `imported_at` = 「当时什么时候导的」—— **本质不可重建的元数据**（重建只能给"现在"）。
            # ⇒ 逐值对拍**只比业务列** `freq / trade_date / rows`。
            # **这不是放宽**：行数（D2）、水位（D3）、唯一键（D4）全都还在比，而
            # 「某交易日到底落了几行」这个事实一比就露（对不上一行就判红）。
            # —— 这条是 2026-10-17 本脚本 `--self-test` 的「干净重建必须全过」那一例**抓出来的**
            #    （第一版把 imported_at 也塞进 EXCEPT ⇒ 干净重建必然 FAIL ⇒ 判据自相矛盾）。
            d["value_diff_lake_only"] = _excnt_sql(
                con, 'SELECT freq, trade_date, rows FROM idx."import_log"',
                'SELECT freq, trade_date, rows FROM rb."import_log"')
            d["value_diff_rebuild_only"] = _excnt_sql(
                con, 'SELECT freq, trade_date, rows FROM rb."import_log"',
                'SELECT freq, trade_date, rows FROM idx."import_log"')
            d["excluded_cols"] = ["imported_at（不可重建的元数据，见注释）"]
        if t == "idx_day":
            wl = con.execute('SELECT MIN(trade_date)::VARCHAR, MAX(trade_date)::VARCHAR,'
                             ' COUNT(DISTINCT trade_date), COUNT(DISTINCT ts_code)'
                             ' FROM idx.idx_day').fetchone()
            wr = con.execute('SELECT MIN(trade_date)::VARCHAR, MAX(trade_date)::VARCHAR,'
                             ' COUNT(DISTINCT trade_date), COUNT(DISTINCT ts_code)'
                             ' FROM rb.idx_day').fetchone()
            d["watermark_lake"] = [str(x) for x in wl]
            d["watermark_rebuild"] = [str(x) for x in wr]
            d["watermark_equal"] = (wl == wr)
            tot, uniq = con.execute('SELECT COUNT(*), COUNT(DISTINCT (ts_code, trade_date))'
                                    ' FROM rb.idx_day').fetchone()
            d["pk_unique"] = (tot == uniq)
        detail[t] = d
        if not d["rows_equal"] or d["value_diff_lake_only"] or d["value_diff_rebuild_only"]:
            bad.append(t)
    res["detail"] = detail
    res["D2_rows_equal"] = all(v.get("rows_equal", True) for v in detail.values())
    res["D3_watermark_equal"] = all(v.get("watermark_equal", True) for v in detail.values())
    res["D4_pk_unique"] = all(v.get("pk_unique", True) for v in detail.values())
    res["D5_no_value_diff"] = all(
        (v.get("value_diff_lake_only", 0) == 0 and v.get("value_diff_rebuild_only", 0) == 0)
        for v in detail.values())
    res["bad_tables"] = bad
    con.close()


DOMAINS = {"idx": rebuild_idx}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="业务层可重建性验证（J3）")
    ap.add_argument("--domain", default="idx")
    ap.add_argument("--out", default="")
    ap.add_argument("--keep", action="store_true", help="保留临时 lake（缺省跑完即删）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()

    if a.domain not in DOMAINS:
        print(f"[bad_args] 未实现的域：{a.domain}（已实现：{sorted(DOMAINS)}）"
              f" —— 见 工作区\\三层架构迁移_20261017\\J3重建验证_j3-verify.md 的域清单",
              file=sys.stderr)
        return 2

    out = Path(a.out) if a.out else (ROOT / "工作区" /
                                     ("业务层重建_" + time.strftime("%Y%m%d")) / a.domain)
    t0 = time.time()
    res = {"domain": a.domain, "out": str(out), "watch_old_before": _watch_old(), "steps": []}
    try:
        DOMAINS[a.domain](out, res)
    except Exception as e:                                       # noqa: BLE001
        res["error"] = f"{type(e).__name__}: {e}"
        res["verdict"] = "ERROR"
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
        return 1
    res["watch_old_after"] = _watch_old()
    res["touched_old_copy"] = (res["watch_old_before"].get("mtime") !=
                               res["watch_old_after"].get("mtime"))
    res["elapsed_s"] = round(time.time() - t0, 1)
    ok = all(res.get(k) for k in ("D1_tables_equal", "D2_rows_equal", "D3_watermark_equal",
                                 "D4_pk_unique", "D5_no_value_diff")) and not res["touched_old_copy"]
    res["verdict"] = "PASS" if ok else "FAIL"
    # 证据：结果 JSON 永久留（小），临时 lake 默认删（大）
    outj = out.parent / f"{a.domain}_对拍结果.json"
    outj.parent.mkdir(parents=True, exist_ok=True)
    outj.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    res["evidence"] = str(outj)
    if not a.keep:
        shutil.rmtree(out, ignore_errors=True)
    res["tmp_kept"] = bool(a.keep)

    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "cmd": CMD, "data": res},
                         ensure_ascii=False, default=str))
    else:
        print(f"== {CMD} · 域 {a.domain} ==")
        for s in res["steps"]:
            print("  ·", s)
        print(f"  D1 对象集合相等      {'✓' if res['D1_tables_equal'] else '✗'}  "
              f"{len(res['tables_lake'])} 个：{res['tables_lake']}")
        for t, d in res.get("detail", {}).items():
            print(f"  D2/D5 {t:16s} 行 {d['rows_lake']:,} vs {d['rows_rebuild']:,}"
                  f"  逐值差 {d['value_diff_lake_only']}/{d['value_diff_rebuild_only']}"
                  f"  {'✓' if d['rows_equal'] and not (d['value_diff_lake_only'] or d['value_diff_rebuild_only']) else '✗'}")
        print(f"  D3 水位相等          {'✓' if res['D3_watermark_equal'] else '✗'}")
        print(f"  D4 唯一键唯一        {'✓' if res['D4_pk_unique'] else '✗'}")
        print(f"  D5 逐值 EXCEPT=0     {'✓' if res['D5_no_value_diff'] else '✗'}")
        print(f"  旧副本未被触碰       {'✓' if not res['touched_old_copy'] else '✗ 有 mtime 变化'}")
        print(f"  ==> {res['verdict']}（{res['elapsed_s']}s）  证据：{outj}")
    return 0 if ok else 1


def self_test() -> int:
    """判据自证：**故意把重建结果改坏，判据必须判红**（不然它就是摆设）。

    两例：① 干净重建 ⇒ 五项判据全过；② 对拍前删掉重建侧 1 行 ⇒ **必须**有判据变 ✗。
    例数动态报（写死数字会在加用例后变成假陈述）。
    """
    out = ROOT / "工作区" / "_业务层重建自检"
    chk = ("D1_tables_equal", "D2_rows_equal", "D3_watermark_equal",
           "D4_pk_unique", "D5_no_value_diff")

    def del_one(con):
        con.execute("DELETE FROM rb.idx_day WHERE ts_code IN "
                    "(SELECT ts_code FROM rb.idx_day LIMIT 1)")

    cases = [("干净重建 ⇒ 五项判据必须全过", None, True),
             ("对拍前删 1 行 ⇒ 必须有判据判红", del_one, False)]
    ok_all = True
    for label, mut, want_pass in cases:
        res = {"domain": "idx", "out": str(out), "steps": []}
        try:
            rebuild_idx(out, res, mutate=mut)
            got_pass = all(res.get(k) for k in chk)
            ok = (got_pass == want_pass)
            ok_all = ok_all and ok
            red = [k.split("_", 1)[1] for k in chk if not res.get(k)]
            print(f"  {'✓' if ok else '✗'} {label}：判据={'PASS' if got_pass else 'FAIL'}"
                  + (f"（红了：{red}）" if red else "") + f"｜坏表={res.get('bad_tables')}")
        except Exception as e:                                   # noqa: BLE001
            print(f"  ✗ {label}：异常 {type(e).__name__}: {e}")
            ok_all = False
    shutil.rmtree(out, ignore_errors=True)
    print(f"自检结论 {'PASS（%d 例全部符合预期）' % len(cases) if ok_all else 'FAIL'}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
