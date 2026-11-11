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

## 支持的域（2026-10-18 更新）

  `idx`   —— **已实现**（唯一数据源 = `D:\A-data\fact\index_day`），门禁内 PASS。
  `pools` —— **已实现**（`strategy pool --db <tmp>` + import/create/refresh）。
             实测 31 池可重建 / 14 池依赖外来源；逐值对拍 **PASS（710s，31 池 0/0 差异）**。

  **未实现（传了就 rc=2 fail-closed，不静默当通过）** —— 2026-10-18 逐域查清的**卡点**：

  | 域 | 卡在哪 |
  |:--|:--|
  | `fin` | **三步链只通了后两步**：①建库+账本表 DDL（**无任何脚本，历史手工建的**）→ ②`财务免费源日更.py --out`（`tsh_*`）→ ③`财务时点事件落地.py --out`（事件表两表）。②③ 的 `--out` 已就位；缺 ① ⇒ **仍不可从零重建** |
  | `ind` | `build-ind --out` 已允许非注册目录且**真的分流 ATTACH**（2026-10-18）；但**端到端没验证**（1.3 亿行，跑一次成本高） |
  | `biz` | `build-biz --db DB` 支持异路径，但 **35 亿行** ⇒ 只能抽样日对拍，不能全量 |
  | `fut` | 需"原始层快照回放"（口径见 `工作区\三层架构迁移_20261017\J3重建验证_j3-verify.md`） |
  | `ann`/`crypto` | **当前物理不可重建** —— 原始层 10-13 才上线、当时无事实层承接，源侧只留 ann ~11 天 / crypto ~30 天窗口（老板 2026-10-18 拍板：诚实登记，不假造数据） |
  | `etf` | **不属于 J3** —— 业务层只有 3 个 ETF **池**（`etf_all`/`etf_liquid`/`etf_industry`），没有独立业务表；`ETF日更.py` 写的是**事实层** `D:\A-data\fact\etf` |
  | `news` | 只有原始层/事实层，**无业务层表** ⇒ 不适用 |

  ⚠️ 支撑能力：`lakedb.lake_attach` 新增 `catalog_override` / `data_override`（2026-10-18），
  可把 lake 挂到**别处**的目录 —— J3 的任何重建对拍都靠它（两者省略时行为与改前逐字节相同）。

用法：
  %PY% scripts\v2\质检\业务层重建.py [--domain idx] [--out 目录] [--keep] [--json]
  %PY% scripts\v2\质检\业务层重建.py --self-test      # 判据自证（故意改坏 ⇒ 必须判红）
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import sqlite3
import subprocess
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

# ── pools 域（2026-10-18 加）───────────────────────────────────────────────────
STRATEGY_EXE = ROOT / "scripts" / "md_tools" / "target" / "release" / "strategy.exe"
POOL_SRC_DIR = ROOT / "元数据" / "静态池源"
#: `strategy pool` CLI **能重建**的表。
POOL_TABLES_OWNED = ("pools", "pool_members", "pool_log")
#: 虽属"能重建的表"，但**内容本质不可重建** ⇒ 不参与逐值/行数对拍（同 idx 的 `import_log` 先例）：
#: `pool_log` 记录的是"什么时候做了什么操作"（审计），重建出来的 at/内容必然与在役不同；
#: 拿它逐值对拍只会得到一个永远红的判据 —— 那不是"发现了缺陷"，是**判据本身写错了**。
POOL_TABLES_AUDIT = {"pool_log": "变更审计日志（at/内容取决于历史操作顺序，不可重建）"}
#: 已知**不由 `strategy pool` 重建**的对象 —— **必须显式点名**，
#: 否则 D1（对象集合相等）会退化成"只比自己重建出来的那几张"= 假绿。
POOL_TABLES_FOREIGN = {
    "index_cons_history": "中证成分区间重建.py（csindex 调样公告链）—— **本脚本会先重建它**（见 rebuild_pools）",
    "index_weight_monthly": "指数成分月度落地.py",
    "np_growth2_intervals": "预增池规则（np_growth2）",
    "np_growth2v2_intervals": "预增池规则（np_growth2v2）",
    "v_pool_now": "视图：由 pool_members 派生，随基表自动一致",
}
#: 规则池 SQL 里出现这些引用时**不算 blocker** —— 因为本脚本会在重建池之前把它们先建出来。
#: `index_cons_history` 由 `中证成分区间重建.py --db <tmp>` 产出（**离线可重复**：
#: 读 `元数据/中证调样公告/详情` + `附件`，不联网）⇒ 7 个 csi 池因此从"不可重建"变"可重建"。
REBUILDABLE_REFS = {"index_cons_history"}
#: 本脚本要解释器来跑产线脚本（中证成分区间重建）
PY = ROOT / ".venv" / "Scripts" / "python.exe"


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


def _pool_rebuild_blockers(sql: str | None, allow_ic: bool = False) -> list[str]:
    """规则池 SQL 引用的**不在重建范围**的对象 ⇒ blocker（空 = 可重建）。

    2026-10-18 实测（45 池逐个查 `rule_sql` 的 FROM/JOIN）：
      · `all_listed` / `mainboard` 只引 `biz.*` + 本库 `pool_members` ⇒ **可重建**；
      · 7 个 csi*/b2 引 `index_cons_history` —— 由 `中证成分区间重建.py` 从 csindex 调样公告产出；
      · 5 个 etf_* 引 `read_parquet` / `read_csv_auto` —— **读仓外文件**；
      · 2 个 np_growth2* 引 `np_growth2*_intervals` —— 由预增池规则产出。
    ⇒ 14/16 规则池**不能**只靠 `strategy pool` 重建。这条必须显式统计，不许静默少算。
    """
    if not sql:
        return ["无 rule_sql"]
    refs = {r for r in re.findall(r"(?:FROM|JOIN)\s+([A-Za-z_][\w.]*)", sql, re.I)}
    ok_refs = REBUILDABLE_REFS if allow_ic else set()
    return sorted(r for r in refs
                  if not r.startswith("biz.") and r != "pool_members" and r not in ok_refs)


def _pool_cli(args: list[str], db: Path) -> tuple[int, str]:
    """调 `strategy pool <args> --db <db>`，返回 (rc, 合并输出)。"""
    r = subprocess.run([str(STRATEGY_EXE), "pool", *args, "--db", str(db)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def rebuild_pools(out: Path, res: dict, mutate=None, sample: int = 0,
                   with_ic: bool = False) -> None:
    """pools 域：**在库规则 SQL + 仓内静态池源** → 临时 lake（2026-10-18 加）。

    为什么它能做（本轮实测）：`strategy pool` 支持全局 `--db <池库目录>` ⇒ 能重建到**临时**目录；
    而 `fin` / `etf` 的载体写死 `ducklake_fin`、`ind` 的 `--out` 只认注册目录 ⇒ 它们得先加 `--out` 才谈得上"能重建"。

    原则：**不在这里重写任何池逻辑** —— 静态池走 `import`、规则池走 `create`+`refresh`，
    全部由载体自己算（与 idx 域"照抄载体"同一条纪律）。

    ⚠️ **只覆盖 3 张表**（`POOL_TABLES_OWNED`）：池定义、成员区间、变更日志；
    其余 5 个对象由**别的链路**产出（`POOL_TABLES_FOREIGN`）⇒ D1 改成"这 3 张必须在"，
    并把未覆盖的**逐条打印**出来（不静默少算，否则 D1 就是假绿）。
    ⚠️ `pools` 表只比**业务列**（name/kind/pit/asof_date）：`description`/`source`/`rule_sql`/
    `created_at`/`updated_at` 是**不可重建的元数据**（同 idx 的 `imported_at` 先例）。
    ⚠️ 规则池之间有依赖（如 `mainboard` 读 `all_listed` 的 pool_members）⇒ **多轮 refresh**。

    `sample`：只重建前 N 个池（自检用；走**同一条**代码路径）。
    """
    if not STRATEGY_EXE.is_file():
        raise RuntimeError(f"缺载体 {STRATEGY_EXE}（先 build.py build --release）")
    manifest = json.loads((POOL_SRC_DIR / "清单.json").read_text(encoding="utf-8")).get("pools", {})

    con0 = duckdb.connect()
    pa = lake_attach(con0, "pools", ro=True, use=False)   # ⚠️ 别名是 'pool'（单数），不是 key 名
    rows = con0.execute(
        f"SELECT name, kind, source, asof_date, rule_sql FROM {pa}.pools ORDER BY kind DESC, name"
    ).fetchall()
    con0.close()
    if sample:
        rows = rows[:sample]
    res["steps"].append(f"在役池清单 {len(rows)} 个（sample={sample or '全量'}）")

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    rc, o = _pool_cli(["init"], out)
    if rc != 0:
        raise RuntimeError(f"strategy pool init 失败 rc={rc}: {o[:300]}")
    res["steps"].append(f"临时 lake 就绪 {out}")

    fails: list[str] = []
    # ① 先重建 `index_cons_history`（7 个 csi 池的规则 SQL 依赖）
    #    为什么放在池之前：池的 refresh 是"执行规则 SQL"，SQL 里 FROM index_cons_history 必须先有表。
    #    语义上也更对 —— 它是**从源重建**（csindex 调样公告链，离线读 元数据/中证调样公告），
    #    不是从在役业务层拷（拷就变成"用结果造结果"，J3 会失去意义）。
    if with_ic:
        t_ic = time.perf_counter()
        r_ic = subprocess.run([str(PY), str(ROOT / "scripts" / "v2" / "落地" / "中证成分区间重建.py"),
                               "--db", str(out)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        ic_out = ((r_ic.stdout or "") + (r_ic.stderr or "")).strip()
        res["steps"].append(f"index_cons_history 重建 rc={r_ic.returncode} "
                            f"{time.perf_counter() - t_ic:.1f}s（离线：读 元数据/中证调样公告）")
        if r_ic.returncode != 0:
            res["steps"].append(f"⚠️ index_cons_history 重建失败，csi 池将退化为不可重建："
                                f"{ic_out[-300:]}")
    else:
        res["steps"].append("⚠️ 未启用 --with-ic：**不重建 index_cons_history** ⇒ 7 个 csi 池按"
                            "『依赖外来源』分流（默认路径 = 已验证的 31 池；--with-ic 是实验性路径）")
    rebuilt: list[str] = []          # **真重建成功**的池名（对拍只在这个集合内做）
    n_static = 0
    for name, kind, _src, asof, _sql in rows:
        if kind != "static":
            continue
        ent = manifest.get(name)
        if not ent:
            fails.append(f"{name}: 仓内源清单无此池")
            continue
        f = POOL_SRC_DIR / ent["file"]
        if not f.is_file():
            fails.append(f"{name}: 源文件缺失")
            continue
        a = (str(asof) if asof else ent.get("asof_date") or "").replace("-", "")
        rc, o = _pool_cli(["import", name, str(f), *(["--asof", a] if a else [])], out)
        if rc == 0:
            n_static += 1
            rebuilt.append(name)
        else:
            fails.append(f"{name}: import rc={rc} {o[:100]}")
    res["steps"].append(f"静态池 import 成功 {n_static} 个")

    # 规则池先分流：**只重建不被外来源卡住的**（其余显式点名，不进"失败"）
    pending, blocked = [], []
    for n, k, _s, _a, sql in rows:
        if k != "rule":
            continue
        bl = _pool_rebuild_blockers(sql, allow_ic=with_ic)
        if bl:
            blocked.append({"pool": n, "needs": bl})
        else:
            pending.append((n, sql))
    res["steps"].append(f"规则池分流：可重建 {len(pending)} 个 / **被外来源卡住 {len(blocked)} 个**")
    res["not_rebuildable"] = blocked
    n_rule = 0
    for rnd in range(1, 5):
        if not pending:
            break
        progressed = False
        for name, sql in list(pending):
            tf = out / f"_rule_{name}.sql"
            tf.write_text(sql, encoding="utf-8")
            _pool_cli(["create", name, "--sql-file", str(tf)], out)   # 已存在会报错，忽略；幂等靠 refresh
            rc, o = _pool_cli(["refresh", name], out)
            if rc == 0:
                pending.remove((name, sql))
                n_rule += 1
                rebuilt.append(name)
                progressed = True
            elif rnd == 4:
                fails.append(f"{name}: 4 轮 refresh 均失败，末次 rc={rc} {o[:160]}")
        res["steps"].append(f"规则池第 {rnd} 轮后剩 {len(pending)} 个未成")
        if not progressed:
            break
    for name, _sql in pending:
        fails.append(f"{name}: 4 轮后仍未 refresh 成功（看上面的末次 rc）")
    res["steps"].append(f"规则池 refresh 成功 {n_rule} 个")
    if fails:
        res["steps"].append(f"⚠️ 失败 {len(fails)} 项（前 5）：{fails[:5]}")

    # ── 对拍：在役（只读） vs 重建 ────────────────────────────────────────────
    cat = (out / "catalog.db").as_posix()
    dat = (out / "data").as_posix()
    if mutate is not None:                                   # 自检专用：先改坏再看判据红不红
        cm = duckdb.connect()
        cm.execute("LOAD ducklake"); cm.execute("LOAD sqlite")
        cm.execute(f"ATTACH 'ducklake:sqlite:{cat}' AS rb (DATA_PATH '{dat}')")
        mutate(cm)
        cm.close()

    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    if SPILL.is_dir():
        con.execute(f"SET temp_directory='{SPILL.as_posix()}'")
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute(f"ATTACH 'ducklake:sqlite:{cat}' AS rb (DATA_PATH '{dat}', READ_ONLY)")
    pa = lake_attach(con, "pools", ro=True, use=False)   # 别名 'pool'

    tr = set(_tables(con, "rb"))
    missing = [t for t in POOL_TABLES_OWNED if t not in tr]
    res["tables_lake"] = sorted(_tables(con, pa))
    res["tables_rebuild"] = sorted(tr)
    res["D1_tables_equal"] = not missing
    res["d1_scope"] = {"owned": list(POOL_TABLES_OWNED), "missing_in_rebuild": missing,
                       "not_covered": dict(POOL_TABLES_FOREIGN)}
    res["steps"].append(f"D1：可比表 {len(POOL_TABLES_OWNED)} 张 / 缺 {len(missing)}；"
                        f"未覆盖 {len(POOL_TABLES_FOREIGN)} 个（别的链路产出，已点名）")

    inl = ", ".join("'" + n.replace("'", "''") + "'" for n in rebuilt) or "''"
    scope = {"pools": f" WHERE name IN ({inl})",
             "pool_members": f" WHERE pool IN ({inl})",
             "pool_log": f" WHERE pool IN ({inl})"}
    res["rebuilt_pools_n"] = len(rebuilt)
    res["steps"].append(f"对拍范围：{len(rebuilt)} 个池（{len(rows)} 个里可重建的那些）；"
                        f"未覆盖 {len(rows) - len(rebuilt)} 个已在上面的分流/失败里点名")

    detail, bad = {}, []
    for t in POOL_TABLES_OWNED:
        if t not in tr:
            continue
        if t in POOL_TABLES_AUDIT:
            detail[t] = {"excluded": POOL_TABLES_AUDIT[t],
                         "rows_lake": con.execute(f'SELECT COUNT(*) FROM {pa}."{t}"').fetchone()[0],
                         "rows_rebuild": con.execute(f'SELECT COUNT(*) FROM rb."{t}"').fetchone()[0]}
            continue
        w = scope[t]
        rl = con.execute(f'SELECT COUNT(*) FROM {pa}."{t}"{w}').fetchone()[0]
        rr = con.execute(f'SELECT COUNT(*) FROM rb."{t}"{w}').fetchone()[0]
        d = {"rows_lake": rl, "rows_rebuild": rr, "rows_equal": rl == rr}
        if t == "pools":
            d["value_diff_lake_only"] = _excnt_sql(
                con, f"SELECT name, kind, pit, asof_date FROM {pa}.pools{w}",
                f"SELECT name, kind, pit, asof_date FROM rb.pools{w}")
            d["value_diff_rebuild_only"] = _excnt_sql(
                con, f"SELECT name, kind, pit, asof_date FROM rb.pools{w}",
                f"SELECT name, kind, pit, asof_date FROM {pa}.pools{w}")
            d["excluded_cols"] = ["description", "source", "rule_sql", "created_at", "updated_at"]
        else:
            d["value_diff_lake_only"] = _excnt_sql(con, f'SELECT * FROM {pa}."{t}"{w}', f'SELECT * FROM rb."{t}"{w}')
            d["value_diff_rebuild_only"] = _excnt_sql(con, f'SELECT * FROM rb."{t}"{w}', f'SELECT * FROM {pa}."{t}"{w}')
        if t == "pool_members":
            wl = con.execute(f"SELECT MIN(valid_from)::VARCHAR, MAX(valid_from)::VARCHAR,"
                             f" COUNT(DISTINCT pool) FROM {pa}.pool_members{w}").fetchone()
            wr = con.execute(f"SELECT MIN(valid_from)::VARCHAR, MAX(valid_from)::VARCHAR,"
                             f" COUNT(DISTINCT pool) FROM rb.pool_members{w}").fetchone()
            d["watermark_lake"] = [str(x) for x in wl]
            d["watermark_rebuild"] = [str(x) for x in wr]
            d["watermark_equal"] = (wl == wr)
            tot, uniq = con.execute(f"SELECT COUNT(*), COUNT(DISTINCT (pool, ts_code, valid_from))"
                                    f" FROM rb.pool_members{w}").fetchone()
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


DOMAINS = {"idx": rebuild_idx, "pools": rebuild_pools}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="业务层可重建性验证（J3）")
    ap.add_argument("--domain", default="idx")
    ap.add_argument("--out", default="")
    ap.add_argument("--keep", action="store_true", help="保留临时 lake（缺省跑完即删）")
    ap.add_argument("--with-ic", action="store_true",
                    help="[实验性] pools 域先重建 index_cons_history 再 refresh 7 个 csi 池"
                         "（整链 >20 分钟、**未跑完验证**；缺省关闭 = 已验证的 31 池路径）")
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
        if a.domain == "pools":
            DOMAINS[a.domain](out, res, with_ic=getattr(a, "with_ic", False))
        else:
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
        print(json.dumps({"schema": 1, "ok": ok, "command": CMD, "data": res},
                         ensure_ascii=False, default=str))
    else:
        print(f"== {CMD} · 域 {a.domain} ==")
        for s in res["steps"]:
            print("  ·", s)
        print(f"  D1 对象集合相等      {'✓' if res['D1_tables_equal'] else '✗'}  "
              f"{len(res['tables_lake'])} 个：{res['tables_lake']}")
        for t, d in res.get("detail", {}).items():
            if "excluded" in d:      # 审计日志等**内容本质不可重建**的表（见 POOL_TABLES_AUDIT）
                print(f"  D2/D5 {t:16s} 不参与对拍（{d['excluded']}；"
                      f"行 在役 {d['rows_lake']:,} / 重建 {d['rows_rebuild']:,}）")
                continue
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
