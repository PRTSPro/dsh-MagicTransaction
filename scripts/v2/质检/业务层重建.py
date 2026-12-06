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
  `fin`   —— **已实现（可重建子集）**（2026-11-11，DEF-20261110-62/64）：结构取自
             `落地\财务库DDL.py`（生产 DDL 正本），数据取自事实层 `fact/gpcw_src/*.parquet`，
             逐期/逐值对拍 `src_gpcw` 与 `fin_import_log`；`tsh_*` 九表等 17 张**显式豁免**
             （tushare 死通道 ⇒ 物理不可再生，见 `财务库DDL.NON_REBUILDABLE`）。
             ⚠️ 事实层当前 **0 期**（`--fact-coverage` 实测 0/121）⇒ 现在跑出的是
             **SKIP（不可判定，不是通过）**；补数需 `财务免费源日更.py --fact-backfill`（写 D 盘）。
  `fut`   —— **已实现（可重建子集）**（2026-11-11，同上 DEF-62）：`fut_kline` / `fut_main` /
             `fut_oi_daily` 三表按 `trading_day` 从事实层 `fact/fut/<dataset>/<月>/<日>.parquet`
             重建并逐值对拍；`fut_contract`/`fut_variety`（快照类，在役只留最新一版）与
             `fut_import_log`（账本）**显式豁免**。事实层同样**当前为空** ⇒ 报 SKIP。

  **未实现（传了就 rc=2 fail-closed，不静默当通过）** —— 2026-10-18 逐域查清的**卡点**：
  ⚠️ 例外：**已登记为「不适用（无业务层）」的域**（`etf` / `news`）传 `--domain` ⇒ **rc=0 +
  明确结论**（`not_applicable`），不是 bad_args（DEF-20261110-97）；未知域名仍 rc=2。

  | 域 | 卡在哪 |
  |:--|:--|
  | `fin` | ~~缺建库 DDL~~ **2026-11-11 已解**：①= `财务库DDL.py`（生产 DDL 正本）、② 事实层已由 `财务免费源日更.py` 落（DEF-62）；`tsh_*` 九表仍不可再生 ⇒ 列入豁免 |
  | `ind` | `build-ind --out` 已允许非注册目录且**真的分流 ATTACH**（2026-10-18）；但**端到端没验证**（1.3 亿行，跑一次成本高） |
  | `biz` | `build-biz --db DB` 支持异路径，但 **35 亿行** ⇒ 只能抽样日对拍，不能全量 |
  | `fut` | ~~需原始层快照回放~~ **2026-11-11 已解**：`期货日更.py` 落三张时点表到事实层（DEF-62），重建不再依赖原始层回放 |
  | `ann`/`crypto` | **当前物理不可重建** —— 原始层 10-13 才上线、当时无事实层承接，源侧只留 ann ~11 天 / crypto ~30 天窗口（老板 2026-10-18 拍板：诚实登记，不假造数据） |
  | `etf` | **不属于 J3** —— 业务层只有 3 个 ETF **池**（`etf_all`/`etf_liquid`/`etf_industry`），没有独立业务表；`ETF日更.py` 写的是**事实层** `D:\A-data\fact\etf` |
  | `news` | 只有原始层/事实层，**无业务层表** ⇒ 不适用 |

  ⚠️ 支撑能力：`lakedb.lake_attach` 新增 `catalog_override` / `data_override`（2026-10-18），
  可把 lake 挂到**别处**的目录 —— J3 的任何重建对拍都靠它（两者省略时行为与改前逐字节相同）。

用法：
  %PY% scripts\v2\质检\业务层重建.py [--domain idx|pools|fin|fut] [--out 目录] [--keep] [--json]
  %PY% scripts\v2\质检\业务层重建.py --domain idx,pools --json   # 多域一条命令
  %PY% scripts\v2\质检\业务层重建.py --list-domains              # 9 个 lake 逐域结论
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


# ── fin / fut 域（2026-11-11，DEF-20261110-62 落事实层写方 + DEF-20261110-64 补 DDL）──
#: fin 事实层落点（写方 = `落地/财务免费源日更.py::write_period_fact`）
FACT_FIN_GPCW = FACT_ROOT / "gpcw_src"
#: fut 事实层落点（写方 = `落地/期货日更.py::write_fact`）
FACT_FUT = FACT_ROOT / "fut"
#: fut 可重建表 ← 事实层数据集（`trading_day` = 对拍分区键；夜盘归属已在写时算好）
FUT_REBUILD = (("kline", "fut_kline"), ("main", "fut_main"), ("oi_daily", "fut_oi_daily"))
#: fut PK（D4 用）
FUT_PK = {"fut_kline": ("symbol", "freq", "ts"), "fut_main": ("trading_day", "variety"),
          "fut_oi_daily": ("trading_day", "symbol")}
#: fut 在役有、事实层没有 ⇒ **显式豁免**（不是放宽：事实层不落账本/快照，重建侧无从比）
FUT_LAKE_ONLY = {
    "fut_import_log": "账本：created_at/elapsed_ms 取决于当时运行（同 idx import_log 先例），事实层不落账本",
    "fut_contract": "快照类：在役只留最新一版，无逐日版本可比（事实层按日存快照，缺在役侧对照）",
    "fut_variety": "快照类：同上（品种参数为人工维护 + 源侧最新态）",
}
#: fin 在役有、事实层没有的表（理由正本 = `财务库DDL.NON_REBUILDABLE`，此处只补"对拍视角"）
FIN_LAKE_NOTE = {
    "v_gpcw_core": "视图：由 src_gpcw + dic_gpcw_item 派生，随基表一致",
    "dic_gpcw_item": "人工维护的科目字典（标注知识，非可推导数据）⇒ 重建侧只能建空表",
}
#: 对拍主键（D4 用）：src_gpcw / v_gpcw_core 逐股逐期，账本逐期
FIN_PK = {"src_gpcw": ("period", "code"), "v_gpcw_core": ("period", "code"),
          "fin_import_log": ("period", "source")}
#: 对拍时**不比**的列（重建只能给"现在"，同 idx `import_log.imported_at` 先例）
FIN_EXCLUDED_COLS = {"fin_import_log": ["imported_at"]}
QUOTE = chr(34)


def _load_gw_ddl():
    """按**本文件所在仓**加载生产 DDL 模块（不写死 ROOT ⇒ 工作树里也加载工作树版本）。"""
    import importlib.util
    p = Path(__file__).resolve().parent.parent / "落地" / "财务库DDL.py"
    spec = importlib.util.spec_from_file_location("财务库DDL", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _open_rb(out: Path):
    """建临时 lake 并打开连接（与 `rebuild_idx` 同口径：catalog 先落 WAL、限内存/线程）。"""
    if out.exists():
        shutil.rmtree(out)
    (out / "data").mkdir(parents=True, exist_ok=True)
    cat, dat = out / "catalog.db", out / "data"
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
    return con


def _fact_files(base: Path) -> list:
    """事实层某数据集下的 parquet **显式列表**（按月目录扫，不用 glob —— AGENTS 硬约束 2）。"""
    if not base.is_dir():
        return []
    out: list = []
    for m in sorted(base.iterdir()):
        if m.is_dir():
            out += sorted(str(f) for f in m.glob("*.parquet") if not f.name.endswith(".tmp"))
        elif m.suffix == ".parquet" and not m.name.endswith(".tmp"):
            out.append(str(m))
    return out


def _common_cols(con, a: str, b: str) -> tuple:
    """两侧列名 → `(共同列, 仅 a 有, 仅 b 有)`（列集不同就 EXCEPT 不了，必须先求交）。"""
    ca = [r[0] for r in con.execute(f"DESCRIBE {a}").fetchall()]
    cb = [r[0] for r in con.execute(f"DESCRIBE {b}").fetchall()]
    return ([c for c in ca if c in cb], [c for c in ca if c not in cb], [c for c in cb if c not in ca])


def _cmp_restricted(con, lake: str, rb: str, keys: tuple, where_lake: str, where_rb: str,
                    skip_cols: list | None = None) -> dict:
    """按共同列双向 EXCEPT，并给行数/水位/PK。

    `where_lake` / `where_rb` 把两侧**限定到可比范围**（fin 按期、fut 按 trading_day）——
    否则「重建侧只有 3 天、在役有 220 天」会永远红：那不是发现缺陷，是判据写错了。
    """
    common, only_l, only_r = _common_cols(con, lake, rb)
    use = [c for c in common if c not in (skip_cols or [])]
    sel = ", ".join(f'{QUOTE}{c}{QUOTE}' for c in use)
    wl = f"SELECT {sel} FROM {lake} WHERE {where_lake}"
    wr = f"SELECT {sel} FROM {rb} WHERE {where_rb}"
    d = {"cols_compared": len(use),
         "rows_lake": con.execute(f"SELECT COUNT(*) FROM ({wl})").fetchone()[0],
         "rows_rebuild": con.execute(f"SELECT COUNT(*) FROM ({wr})").fetchone()[0]}
    d["rows_equal"] = d["rows_lake"] == d["rows_rebuild"]
    d["value_diff_lake_only"] = _excnt_sql(con, wl, wr)
    d["value_diff_rebuild_only"] = _excnt_sql(con, wr, wl)
    if skip_cols:
        d["excluded_cols"] = list(skip_cols)
    if only_l or only_r:
        d["cols_only_in_lake"] = only_l
        d["cols_only_in_rebuild"] = only_r
    kexpr = ", ".join(f"{QUOTE}{k}{QUOTE}" for k in keys)
    tot, uniq = con.execute(
        f"SELECT COUNT(*), COUNT(DISTINCT ({kexpr})) FROM {rb} WHERE {where_rb}").fetchone()
    tot_l, uniq_l = con.execute(
        f"SELECT COUNT(*), COUNT(DISTINCT ({kexpr})) FROM {lake} WHERE {where_lake}").fetchone()
    d["pk_unique"] = (tot == uniq)
    # D4 的**真实判据**（2026-11-11）：重建侧的唯一键重数必须与在役侧**一致**。
    # 为什么不再要求"重建侧必须 0 重复"：`fin.src_gpcw` 自身就有重复键（实测 199 个
    # (period, code) 重复 —— 源侧同一期同一代码两行，mootdx 解析原样带进来）。若要求
    # 重建侧为 0，就等于要求重建**顺手清洗源数据** ⇒ 行数/逐值必然与在役不同（那些判据
    # 已经在管），D4 会变成一个"永远红且与重建无关"的假红。重数一致同样能抓住"重建
    # 偷偷去重"（dup_rebuild < dup_lake）。
    d["pk_dup_rebuild"] = tot - uniq
    d["pk_dup_lake"] = tot_l - uniq_l
    d["pk_multiplicity_equal"] = d["pk_dup_rebuild"] == d["pk_dup_lake"]
    return d


def _finish(res: dict, detail: dict, bad: list) -> None:
    """把逐表明细汇总成 D2~D5（与 idx/pools 同名同义，调用方不必分支）。"""
    res["detail"] = detail
    res["D1_tables_equal"] = res.get("D1_tables_equal", False)
    res["D2_rows_equal"] = bool(detail) and all(v.get("rows_equal", True) for v in detail.values())
    res["D3_watermark_equal"] = bool(detail) and all(v.get("watermark_equal", True) for v in detail.values())
    res["D4_pk_unique"] = bool(detail) and all(
        v.get("pk_multiplicity_equal", v.get("pk_unique", True)) for v in detail.values())
    res["D5_no_value_diff"] = bool(detail) and all(
        (v.get("value_diff_lake_only", 0) == 0 and v.get("value_diff_rebuild_only", 0) == 0)
        for v in detail.values())
    # D6（2026-11-12 修）：fin 的 `md5` 归属判据原来只进 `bad_tables`，不进 verdict ⇒
    # 自检负例「md5 不在该期 ok 历史 ⇒ 必须判红」永远 PASS（判据静默失效，门禁 [72] 抓出来的）。
    # 现在并进 verdict：`md5_not_in_history > 0` 即 FAIL。其余域无此键 ⇒ 默认 True。
    res["D6_ledger_md5_in_history"] = bool(detail) and all(
        v.get("md5_not_in_history", 0) == 0 for v in detail.values())
    res["bad_tables"] = bad


def rebuild_fin(out: Path, res: dict, mutate=None, fact_root=None) -> None:
    """fin 域：事实层 `gpcw_src/*.parquet` → 临时 lake（结构取自 `财务库DDL.py`，非手抄）。

    `mutate`：**仅供自检** —— 对拍前把重建侧改坏，验证判据真能红。
    `fact_root`：**仅供自检** —— 指到合成事实层（缺省 = 生产事实层）。
    """
    fact_root = Path(fact_root or FACT_ROOT)
    GW = _load_gw_ddl()
    con = _open_rb(out)
    try:
        GW.ensure_core(con)
        res["steps"].append("结构：src_gpcw / fin_import_log / dic_gpcw_item ← 财务库DDL.py（生产 DDL 正本）")
        fb = fact_root / "gpcw_src"
        files = _fact_files(fb)
        if files:
            con.execute("CREATE OR REPLACE TABLE src_gpcw AS "
                        "SELECT * FROM read_parquet(?, union_by_name=true)", [files])
        n_src = con.execute("SELECT COUNT(*) FROM src_gpcw").fetchone()[0]
        res["steps"].append(f"src_gpcw ← 事实层 gpcw_src：{len(files)} 个 parquet / {n_src:,} 行")

        vals = []
        for mp in sorted(fb.glob("*_meta.json")) if fb.is_dir() else []:
            try:
                md = json.loads(mp.read_bytes().decode("utf-8"))
            except Exception:                                    # noqa: BLE001
                continue
            per = str(md.get("period", ""))
            # **同期多来源**（2026-11-19）：`财务东财补期.py` 合并 TDX + 东财后，事实层 meta 带
            # `ledger=[{source,filename,md5,rows,status}]`（逐来源的台账凭证）⇒ 逐条复现。
            # 旧 meta（单来源，只有 filename/source_md5/rows）照旧只出 1 条 `gpcw` 行。
            led = md.get("ledger")
            if isinstance(led, list) and led:
                for e in led:
                    if not isinstance(e, dict):
                        continue
                    vals.append("('%s','%s','%s','%s',%d,now(),'ok')" % (
                        str(e.get("source") or "gpcw")[:20], str(e.get("filename", ""))[:80],
                        per, str(e.get("md5", ""))[:40], int(e.get("rows") or 0)))
            elif md.get("filename") or md.get("source_md5"):
                vals.append("('%s','%s','%s','%s',%d,now(),'ok')" % (
                    "gpcw", str(md.get("filename", ""))[:80], per,
                    str(md.get("source_md5", ""))[:40], int(md.get("rows") or 0)))
        if vals:
            con.execute("INSERT INTO fin_import_log VALUES " + ",".join(vals))
        res["steps"].append(f"fin_import_log ← 事实层 _meta.json（逐来源 ledger）：{len(vals)} 行")
        con.execute(GW.core_view_ddl(con))
        res["steps"].append("v_gpcw_core ← 生产 DDL 同款视图（字典表为空 ⇒ 只剩 4 个键列）")

        if mutate is not None:
            mutate(con)
        lake_attach(con, "fin", ro=True, use=False)
        tl, tr = _tables(con, "fin"), _tables(con, "rb")
        res["tables_lake"], res["tables_rebuild"] = tl, tr
        want = set(GW.REBUILDABLE)
        missing = sorted(want - set(tl))
        extra = sorted(set(tl) - want)
        unexempt = [t for t in extra if t not in GW.NON_REBUILDABLE]
        res["D1_tables_equal"] = (not missing) and (not unexempt)
        res["exempt"] = {"rebuildable": sorted(want),
                         "lake_only": {t: GW.NON_REBUILDABLE.get(t) or FIN_LAKE_NOTE.get(t)
                                       or "**未登记**" for t in extra}}
        if missing:
            res["missing_in_lake"] = missing
        if unexempt:
            res["unexempt_in_lake"] = unexempt

        per = [r[0] for r in con.execute(
            "SELECT DISTINCT period FROM rb.src_gpcw ORDER BY 1").fetchall()]
        detail, bad = {}, []
        if not per:
            res["comparable_units"] = 0
            res["skip_reason"] = (
                "事实层 `gpcw_src` 为空（0 期）⇒ 没有可比单元：本域**不是通过**，是「不可判定」。"
                " 补数：`财务免费源日更.py --fact-backfill`（写 D 盘事实层，**需老板授权**）")
            _finish(res, detail, bad)
            return
        ph = "('" + "','".join(per) + "')"
        n_dict = 0
        try:
            n_dict = con.execute(
                "SELECT COUNT(*) FROM fin.dic_gpcw_item WHERE verified").fetchone()[0]
        except Exception:                                        # noqa: BLE001
            n_dict = 0
        for t in sorted(want):
            if t not in tr or t not in tl:
                continue
            lake_src, where_lake = f'fin."{t}"', f"period IN {ph}"
            if t == "fin_import_log":
                # 账本是**追加式**：每期每跑一次导入写一行（实测 148 期 / 6,172 行，每期 2~72 行，
                # 含 empty/unavailable 的失败重试）。"跑过几次""何时跑的"取决于当时运维，**不可重建**。
                # ⇒ 只核**每期每来源最新一次成功导入**的内容（source/filename/period/rows/status）。
                # 2026-11-19：`period` 改为 `period + source` —— 同期多来源（TDX `gpcw` + 东财
                # `gpcw-em`）时，单按 period 取"最新一条"会把补充来源误当权威来源，正例必红。
                con.execute("CREATE OR REPLACE TEMP TABLE _fin_ledger AS "
                            "SELECT * EXCLUDE (rn) FROM ("
                            "  SELECT *, row_number() OVER (PARTITION BY period, source "
                            "                             ORDER BY imported_at DESC) AS rn "
                            f"  FROM fin.fin_import_log WHERE status = 'ok' AND period IN {ph}"
                            ") WHERE rn = 1")
                lake_src, where_lake = "_fin_ledger", "TRUE"
            skip = list(FIN_EXCLUDED_COLS.get(t) or [])
            if t == "fin_import_log":
                # `md5` 不比"逐值相等"，改判**归属**（见下面 compare_rule）。原因：md5 是"导入当时
                # 那份文件的字节指纹"，同一内容重新 zip 打包就会变 —— 实测 121 期里最新一次 ok 行
                # 的 md5 全都 ≠ 原始层那份，而原始层那份的 md5 **121/121 都在该期 ok 历史里**。
                skip = skip + ["md5"]
            d = _cmp_restricted(con, lake_src, f'rb."{t}"', keys=FIN_PK.get(t, ("period",)),
                                where_lake=where_lake, where_rb="TRUE",
                                skip_cols=skip or None)
            wl = con.execute(f"SELECT MIN(period), MAX(period) FROM {lake_src}"
                             f" WHERE {where_lake}").fetchone()
            wr = con.execute(f'SELECT MIN(period), MAX(period) FROM rb."{t}"').fetchone()
            d["watermark_lake"] = [str(x) for x in wl]
            d["watermark_rebuild"] = [str(x) for x in wr]
            d["watermark_equal"] = (wl == wr)
            if t == "fin_import_log":
                # md5 改判**归属**：原始层那份字节的 md5 必须出现在**同来源**该期的 ok 历史里
                # （证明"我们留的字节确实被导入过"），不要求等于最新一次 ok 行。
                # `md5` 为空的凭证（旧 meta 已被覆盖、来源 hash 不可证）不参与归属判定，
                # 但它在 `source_md5_verified` 里被显式标 False ⇒ 不是"通过"，见 compare_rule。
                n_hist = con.execute(
                    "SELECT COUNT(*) FROM rb.fin_import_log r WHERE r.md5 <> '' AND EXISTS ("
                    "  SELECT 1 FROM fin.fin_import_log h WHERE h.period = r.period"
                    "    AND h.source = r.source"
                    "    AND h.md5 = r.md5 AND h.status = 'ok')").fetchone()[0]
                n_blank = con.execute(
                    "SELECT COUNT(*) FROM rb.fin_import_log WHERE md5 = ''").fetchone()[0]
                d["md5_in_history"] = n_hist
                d["md5_blank_provenance"] = n_blank
                d["md5_not_in_history"] = int(d["rows_rebuild"]) - n_hist - n_blank
                d["md5_compared"] = False
                d["compare_rule"] = (
                    "账本追加式 ⇒ 只比**每期每来源**最新一次 status='ok' 行的 "
                    "source/filename/period/rows/status；历史尝试次数与 imported_at 不可重建（不比）。"
                    "`md5` 不逐值比（同一内容重打包 md5 会变，实测最新行 md5 全≠原始层那份）"
                    "⇒ 改判归属：该来源该期的 md5 必须在其 ok 历史里；md5 为空的凭证"
                    "（事实层 meta 已被合并覆盖、来源侧 hash 不可证）单列 `md5_blank_provenance`")
            if t == "v_gpcw_core" and d.get("cols_only_in_lake"):
                # 视图的命名科目列来自 `dic_gpcw_item` 里 verified 的条目 —— 那是**人工锚定**的
                # 标注知识（豁免项：DDL 模块把它列进 NON_REBUILDABLE）。重建侧字典为空 ⇒ 少这些列。
                # 属实登记：列数与**这些列的值都未对拍**，不是"通过"；字典为空却缺列 ⇒ 真红。
                if n_dict:
                    d["cols_deferred_to_dictionary"] = len(d.pop("cols_only_in_lake"))
                    d["cols_deferred_reason"] = (
                        f"在役字典 dic_gpcw_item 有 {n_dict} 条 verified ⇒ 视图多出命名科目列；"
                        "字典为人工维护（豁免）⇒ 重建侧为空，这些列的**值未对拍**")
                else:
                    d["cols_deferred_to_dictionary"] = 0
            detail[t] = d
            if (not d["rows_equal"] or d["value_diff_lake_only"] or d["value_diff_rebuild_only"]
                    or d.get("cols_only_in_lake") or d.get("md5_not_in_history")):
                bad.append(t)
        res["comparable_units"] = len(per)
        res["periods_compared"] = len(per)
        res["steps"].append(f"对拍：{len(per)} 期（{per[0]} … {per[-1]}）；"
                            "在役侧未覆盖的对象见「豁免」清单")
        _finish(res, detail, bad)
    finally:
        con.close()


def rebuild_fut(out: Path, res: dict, mutate=None, fact_root=None) -> None:
    """fut 域：事实层 `fut/<dataset>/<月>/<日>.parquet` → 临时 lake，按 `trading_day` 对拍。"""
    fact_root = Path(fact_root or FACT_ROOT)
    con = _open_rb(out)
    try:
        built = []
        for ds, tbl in FUT_REBUILD:
            files = _fact_files(fact_root / "fut" / ds)
            if not files:
                continue
            con.execute(f'CREATE OR REPLACE TABLE "{tbl}" AS '
                        "SELECT * FROM read_parquet(?, union_by_name=true)", [files])
            n = con.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]
            built.append(tbl)
            res["steps"].append(f"{tbl} ← 事实层 fut/{ds}：{len(files)} 个 parquet / {n:,} 行")
        for ds in ("contract", "variety"):
            if _fact_files(fact_root / "fut" / ds):
                res["steps"].append(f"事实层 fut/{ds} 存在但**不重建**："
                                    + FUT_LAKE_ONLY.get(f"fut_{ds}", "快照类"))

        if not built:
            res["D1_tables_equal"] = False
            res["comparable_units"] = 0
            res["skip_reason"] = (
                "事实层 `fut` 为空（0 天）⇒ 没有可比单元：本域**不是通过**，是「不可判定」。"
                " 补数：`期货日更.py --fact-backfill`（写 D 盘事实层，**需老板授权**）")
            _finish(res, {}, [])
            return

        if mutate is not None:
            mutate(con)
        lake_attach(con, "fut", ro=True, use=False)
        tl, tr = _tables(con, "fut"), _tables(con, "rb")
        res["tables_lake"], res["tables_rebuild"] = tl, tr
        want = set(built)
        missing = sorted(want - set(tl))
        extra = sorted(set(tl) - want)
        unexempt = [t for t in extra if t not in FUT_LAKE_ONLY]
        res["D1_tables_equal"] = (not missing) and (not unexempt)
        res["exempt"] = {"rebuildable": sorted(want),
                         "lake_only": {t: FUT_LAKE_ONLY.get(t, "**未登记**") for t in extra}}
        if missing:
            res["missing_in_lake"] = missing
        if unexempt:
            res["unexempt_in_lake"] = unexempt

        detail, bad, n_units = {}, [], 0
        for ds, tbl in FUT_REBUILD:
            if tbl not in want or tbl not in tr or tbl not in tl:
                continue
            days = [r[0] for r in con.execute(
                f'SELECT DISTINCT trading_day FROM rb."{tbl}" ORDER BY 1').fetchall()]
            if not days:
                continue
            n_units += len(days)
            ph = "('" + "','".join(str(dd) for dd in days) + "')"
            d = _cmp_restricted(con, f'fut."{tbl}"', f'rb."{tbl}"',
                                keys=FUT_PK.get(tbl, ("trading_day",)),
                                where_lake=f"trading_day IN {ph}", where_rb="TRUE")
            wl = con.execute(f'SELECT MIN(trading_day), MAX(trading_day) FROM fut."{tbl}"'
                             f' WHERE trading_day IN {ph}').fetchone()
            wr = con.execute(f'SELECT MIN(trading_day), MAX(trading_day) FROM rb."{tbl}"').fetchone()
            d["watermark_lake"] = [str(x) for x in wl]
            d["watermark_rebuild"] = [str(x) for x in wr]
            d["watermark_equal"] = (wl == wr)
            d["days"] = len(days)
            detail[tbl] = d
            if (not d["rows_equal"] or d["value_diff_lake_only"] or d["value_diff_rebuild_only"]
                    or d.get("cols_only_in_lake")):
                bad.append(tbl)
        res["comparable_units"] = n_units
        res["steps"].append(f"对拍：{n_units} 个 (表,交易日) 单元，在役侧按 trading_day 限定")
        _finish(res, detail, bad)
    finally:
        con.close()


DOMAINS = {"idx": rebuild_idx, "pools": rebuild_pools,
           "fin": rebuild_fin, "fut": rebuild_fut}

#: **9 个 lake 逐域结论**（DEF-20261110-98）。判据要求「`--domain <各域>` 逐域有明确结论
#: （通 / 明确不做）」—— 只有 `DOMAINS` 字典时，未实现的域只回一句 `bad_args`，
#: 读的人分不清「没做」和「域名字拼错了」，更不知道为什么没做。
#: 结构：域名 → (结论, 理由/依据/下一步)。**结论只有三种**：
#:   `通`                  = 有可执行载体，`--domain <名>` 真跑并 D1~D5 对拍；
#:   `明确不做（未实现）`   = 技术上该做、暂时没载体（写清卡在哪 + 下一步）；
#:   `明确不做（不可重建）` = **物理不可再生**（老板 2026-10-18 拍板口径，不许当缺陷去「修」）。
#: ⚠️ 这张表是**声明**不是证据：只有 `通` 的域有对拍读数；改表不改代码不会让域变绿
#: （`--domain <通>` 真跑）。自检里有一条钉死「9 个 lake 一个不许漏登记」。
DOMAIN_VERDICTS: dict[str, tuple[str, str]] = {
    "idx": ("通", "唯一数据源 = 事实层 `index_day`；AST 取载体 `INDEXES`（不手抄）；"
                  "实测 97,304 行逐值 0/0、1.4s ⇒ 门禁默认档就在跑。"),
    "pools": ("通", "`strategy pool --db <tmp>` + `中证成分区间重建.py --db <tmp>` 预重建；"
                    "实测 31 池逐值 0/0（710s）⇒ 挂门禁**交付档**（默认档太慢，见门禁第 6 项轻档命令）。"),
    "fin": ("通（可重建子集）",
            "2026-11-11 解：①结构 = `财务库DDL.py`（生产 DDL 正本，DEF-64）②数据 = 事实层"
            " `fact/gpcw_src`（DEF-62）；逐期逐值对拍 `src_gpcw` / `fin_import_log`。"
            " `tsh_*` 九表 + 4 派生 + 3 ann 投影 + 1 PDF 索引 + 2 字典 = **19 张不可再生** +"
            " **2 张条件可重建**（`ind_calc`/`v_ind_base`，需 `财务指标工厂.py` + 人工字典）＝ 21 张显式豁免（"
            " 见 `财务库DDL.NON_REBUILDABLE` / `CONDITIONAL_REBUILDABLE`）。"
            "⚠️ 事实层当前 **0 期** ⇒ 现在跑出 SKIP（不是通过）。"),
    "ind": ("明确不做（未实现）",
            "`build-ind --out` 已支持异路径且真分流 ATTACH，但端到端没验证过；1.3 亿行 ⇒ 跑一次成本高。"
            "下一步 = 抽一天抽样对拍，先证通路再谈全量。"),
    "biz": ("明确不做（未实现）",
            "`build-biz --db` 支持异路径，但 35 亿行 ⇒ 只能抽样日对拍、不能全量；"
            "且复权链路依赖事实层 1min 全量。下一步 = 定「抽样日集合」口径（写进本文件 docstring）。"),
    "fut": ("通（可重建子集）",
            "2026-11-11 解：事实层 `fact/fut/{kline,main,oi_daily}` 由 `期货日更.py` 落（DEF-62），"
            " 重建按 `trading_day`（夜盘归属已在写时算好）逐值对拍三表；快照两表 + 账本 = 显式豁免。"
            " ⚠️ 事实层当前 **0 天** ⇒ 现在跑出 SKIP（不是通过）。"),
    "tradfi": ("明确不做（未实现）",
               "阶段 A（DEF-20261205-01）只落事实层 `fact/tradfi/{symbol_meta,kline_1d}` 与业务层两张表，"
               "**尚未写 `rebuild_tradfi` 载体**：事实层两份 parquet 就在 D 盘、物理上可逐值重建，"
               "但本域还没接判据。下一步 = 阶段 B 加 `rebuild_tradfi`（读 fact → 临时 lake → 按 "
               "symbol/date 对拍；账本 `tradfi_import_log` 显式豁免）。"
               "⚠️ 这张表是声明不是证据：`--domain tradfi` 现在会走「未实现」分支，不是通过。"),
    "rep": ("明确不做（未实现）",
            "业务层 8 张表里 5 张是派生（`研报汇总.py`）、主表来自东财 reportapi；"
            "缺「从 PDF/正文重建」的载体。下一步 = 先只重建派生表（成本低、可逐值对拍）。"),
    "ann": ("明确不做（不可重建）",
            "**物理不可再生**：原始层 2026-10-13 才上线、当时无事实层承接，源侧只留 ~11 天窗口；"
            "J3 实测覆盖 **7.52%**。老板 2026-10-18 拍板：诚实登记、不假造数据，"
            "不为此破「业务层不参与备份」的原口径。"),
    "crypto": ("明确不做（不可重建）",
               "同 `ann`：原始层上线前历史不可再生（`crypto.kline` 覆盖 **19.79%**）；"
               "**2026-10-13 之后的新数据可重建**（`加密重建.py` 在做这件事，"
               "但它写生产库、不产 tmp lake 对拍）。"),
}
#: 无业务层表 / 不属 J3 的域（**显式登记**，免得被当成「漏了」）：
DOMAIN_NOT_APPLICABLE = {
    "etf": "业务层只有 3 个 ETF **池**（etf_all/etf_liquid/etf_industry），"
           "`ETF日更.py` 写的是事实层 `fact\\etf` ⇒ 无独立业务表",
    "news": "只有原始层/事实层，无业务层表",
}


def domain_verdict(name: str) -> tuple:
    """→ `(结论, 理由)`；未知域名给 `("未登记", ...)`（调用方据此 fail-closed rc=2）。"""
    if name in DOMAIN_VERDICTS:
        return DOMAIN_VERDICTS[name]
    if name in DOMAIN_NOT_APPLICABLE:
        return ("不适用（无业务层）", DOMAIN_NOT_APPLICABLE[name])
    return ("未登记",
            f"`{name}` 不在 9 个 lake 里、也没在 DOMAIN_NOT_APPLICABLE 登记"
            "（拼错？或新增了 lake 却没登记结论）")


def verdict_rows() -> list:
    """→ `[(域名, 结论, 理由)]`，9 个 lake 按名字排序，再跟"不适用"那批。"""
    rows = [(n, *DOMAIN_VERDICTS[n]) for n in sorted(DOMAIN_VERDICTS)]
    rows += [(n, "不适用（无业务层）", DOMAIN_NOT_APPLICABLE[n])
             for n in sorted(DOMAIN_NOT_APPLICABLE)]
    return rows


def print_verdicts(as_json: bool = False) -> int:
    """打印逐域结论（人类视图 + `--json` 机器接口）。**rc=0**：这是"查表"，不是判据。"""
    rows = verdict_rows()
    n_ok = sum(1 for _n, v, _w in rows if v.startswith("通"))
    if as_json:
        from _cli import emit_envelope      # 共享层正本（门禁「跨域写登记」D3）
        emit_envelope(CMD, True,
                      {"domains": [{"domain": n, "verdict": v, "why": w}
                                   for n, v, w in rows],
                       "n_ok": n_ok,
                       "n_lakes": len(DOMAIN_VERDICTS)}, indent=2)
        return 0
    print(f"== {CMD} · 逐域结论（{len(DOMAIN_VERDICTS)} 个 lake + "
          f"{len(DOMAIN_NOT_APPLICABLE)} 个不适用）==")
    for n, v, w in rows:
        print(f"  {n:7s} {v:16s} {w}")
    print(f"  ⇒ 有可执行载体（通）**{n_ok}/{len(DOMAIN_VERDICTS)}** 域；"
          "「明确不做」不是通过，是**登记过的没做**（理由与下一步见上）")
    return 0


def _split_domains(spec: str) -> list:
    """`--domain idx` / `--domain idx,pools` / `--domain 'idx pools'` → 去重保序列表。

    支持多域是为了 DEF-20261110-98 的第二半：门禁要在**一条命令**里同时跑 idx 与 pools
    （两条命令 = 两处真相，迟早有一条被漏跑）。
    """
    out: list = []
    for part in str(spec or "").replace("，", ",").replace(" ", ",").split(","):
        p = part.strip()
        if p and p not in out:
            out.append(p)
    return out


def _run_domain(a, domain: str, out: Path) -> tuple:
    """跑一个**已实现**域 → `(ok, res)`；异常收进 res（不炸掉多域循环）。"""
    t0 = time.time()
    res = {"domain": domain, "out": str(out), "watch_old_before": _watch_old(), "steps": []}
    try:
        if domain == "pools":
            DOMAINS[domain](out, res, with_ic=getattr(a, "with_ic", False))
        else:
            DOMAINS[domain](out, res)
    except Exception as e:                                       # noqa: BLE001
        res["error"] = f"{type(e).__name__}: {e}"
        res["verdict"] = "ERROR"
        res["elapsed_s"] = round(time.time() - t0, 1)
        return False, res
    res["watch_old_after"] = _watch_old()
    res["touched_old_copy"] = (res["watch_old_before"].get("mtime") !=
                               res["watch_old_after"].get("mtime"))
    res["elapsed_s"] = round(time.time() - t0, 1)
    ok = all(res.get(k, True) for k in ("D1_tables_equal", "D2_rows_equal", "D3_watermark_equal",
                                        "D4_pk_unique", "D5_no_value_diff",
                                        "D6_ledger_md5_in_history")) \
        and not res["touched_old_copy"]
    res["verdict"] = "PASS" if ok else "FAIL"
    if res.get("skip_reason"):
        # 事实层为空 ⇒ **0 个可比单元**。这不是 PASS（什么都没验），也不是 FAIL（没发现差异）。
        # 先例 = `加密质检.py` C17：「SKIP … 不适用（不是通过）」；rc=0 只表示"命令跑通、结论已给出"。
        # ⚠️ 因此本域**不许进 critical 门禁**，直到事实层有数（否则门禁会常年绿着"没验"）。
        res["verdict"] = "SKIP（不可判定 —— 不是通过）"
        ok = True
    # 证据：结果 JSON 永久留（小），临时 lake 默认删（大）
    outj = out.parent / f"{domain}_对拍结果.json"
    outj.parent.mkdir(parents=True, exist_ok=True)
    outj.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    res["evidence"] = str(outj)
    return ok, res


def _print_domain(a, res: dict, ok: bool) -> None:
    if res.get("error"):
        print(f"== {CMD} · 域 {res['domain']} ==  [ERROR] {res['error']}")
        return
    print(f"== {CMD} · 域 {res['domain']} ==")
    for s in res["steps"]:
        print("  ·", s)
    _tl = res.get("tables_lake") or []      # skip 域（事实层为空）没有可比表 ⇒ 打空表，别 KeyError
    print(f"  D1 对象集合相等      {'✓' if res['D1_tables_equal'] else '✗'}  "
          f"{len(_tl)} 个：{_tl}")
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
    if "D6_ledger_md5_in_history" in res:
        print(f"  D6 账本 md5 在历史  {'✓' if res['D6_ledger_md5_in_history'] else '✗'}")
    print(f"  旧副本未被触碰       {'✓' if not res['touched_old_copy'] else '✗ 有 mtime 变化'}")
    if res.get("skip_reason"):
        print(f"  ⚠ {res['skip_reason']}")
    if res.get("exempt"):
        _lk = res["exempt"].get("lake_only") or {}
        print(f"  豁免（在役有、重建不比）{len(_lk)} 张：" + "、".join(sorted(_lk)))
        for k in sorted(_lk):
            print(f"      · {k}：{_lk[k]}")
    print(f"  ==> {res['verdict']}（{res['elapsed_s']}s）  证据：{res.get('evidence', '')}")


def main(argv: list) -> int:
    ap = argparse.ArgumentParser(description="业务层可重建性验证（J3）")
    ap.add_argument("--domain", default="idx",
                    help="域名单；可用逗号给多个（如 `idx,pools`）—— 多域一起跑、各自对拍")
    ap.add_argument("--list-domains", action="store_true",
                    help="只打印 9 个 lake 的逐域结论（通 / 明确不做 + 理由），rc=0")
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

    if a.list_domains:
        return print_verdicts(a.json)

    names = _split_domains(a.domain)
    if not names:
        print("[bad_args] --domain 不能为空", file=sys.stderr)
        return 2

    # 未实现 / 未登记的域：**逐个给出明确结论**后 fail-closed rc=2。
    # 为什么不许静默跳过：跳过 = "这条命令跑绿了"而其实一个域都没验（假绿的正统形态）。
    todo = [n for n in names if n in DOMAINS]
    skipped = [(n, *domain_verdict(n)) for n in names if n not in DOMAINS]
    for n, verdict, why in skipped:
        print(f"[not-implemented] 域 {n}：{verdict} —— {why}", file=sys.stderr)
    if not todo:
        # 已登记的「不适用（无业务层）」= **明确结论**，不是 bad_args（DEF-20261110-97）：
        #   `--domain etf` 必须给出机器可读结论并 rc=0；**未知域名仍 rc=2**（fail-closed 不放宽）。
        if names and all(n in DOMAIN_NOT_APPLICABLE for n in names):
            if a.json:
                from _cli import emit_envelope      # 共享层正本（门禁「跨域写登记」D3）
                emit_envelope(CMD, True, {
                    "not_applicable": [
                        {"domain": n, "verdict": "不适用（无业务层）",
                         "why": DOMAIN_NOT_APPLICABLE[n]} for n in names],
                })
            else:
                for n in names:
                    print(f"[not-applicable] 域 {n}：不适用（无业务层） —— "
                          f"{DOMAIN_NOT_APPLICABLE[n]}")
                print("⇒ 明确不做（已登记），不是 bad_args；口径见 .agents/docs/投资系统总纲.md")
            return 0
        print(f"[bad_args] 本次请求的域都没有可执行载体（{', '.join(n for n, *_ in skipped)}）；"
              f"已实现：{sorted(DOMAINS)}。逐域结论：`--list-domains`", file=sys.stderr)
        return 2

    base = (ROOT / "工作区" / ("业务层重建_" + time.strftime("%Y%m%d")))
    results: dict = {}
    all_ok = True
    for n in todo:
        out = Path(a.out) / n if a.out and len(todo) > 1 else (
            Path(a.out) if a.out else base / n)
        ok, res = _run_domain(a, n, out)
        all_ok = all_ok and ok
        results[n] = res
        if not a.keep:
            shutil.rmtree(out, ignore_errors=True)
        res["tmp_kept"] = bool(a.keep)

    # 只要有域没实现 ⇒ 整体 rc=2（未实现的域不许被"其它域通过"盖过去）
    rc = 0 if all_ok else 1
    if skipped:
        rc = 2

    if a.json:
        from _cli import emit_envelope      # 共享层正本（门禁「跨域写登记」D3）
        if len(todo) == 1:
            res = results[todo[0]]
            emit_envelope(CMD, all_ok and not skipped, res)
        else:
            emit_envelope(CMD, all_ok and not skipped,
                          {"domains": todo, "results": results,
                           "skipped": [{"domain": n, "verdict": v, "why": w}
                                       for n, v, w in skipped]})
    else:
        for n in todo:
            _print_domain(a, results[n], all_ok)
        if len(todo) > 1:
            print(f"== 合计：{len(todo)} 域 {'全部 PASS' if all_ok else '有域 FAIL'}；"
                  f"{len(skipped)} 域未实现（见上） ==")
    return rc


def _selftest_out_conflict(out: Path) -> str:
    """自检临时目录必须与在役 lake 隔离（DEF-20261203-05）。返回冲突描述；空串 = 无冲突。

    为什么要有它：自检会**真写**一个临时 lake（rebuild → 对拍）。若落点在在役 lake 目录下，
    轻则与并发域抢写、重则把在役数据写坏 —— 这类冲突必须 fail-closed 并点名，不能靠"刚好
    用了 mkdtemp"来保证。
    """
    try:
        o = out.resolve()
    except OSError:
        return ""
    for lk in sorted(Path(ROOT).glob("ducklake*")):
        try:
            lr = lk.resolve()
        except OSError:
            continue
        if o == lr or lr in o.parents:
            return f"落在在役 lake 目录 {lk.name} 下（自检会往那儿写）"
    return ""


def self_test() -> int:
    """判据自证：**故意把重建结果改坏，判据必须判红**（不然它就是摆设）。

    两例：① 干净重建 ⇒ 五项判据全过；② 对拍前删掉重建侧 1 行 ⇒ **必须**有判据变 ✗。
    例数动态报（写死数字会在加用例后变成假陈述）。
    """
    # 落点必须是**真临时目录**（2026-11-20 改）：原来写 `工作区\_业务层重建自检`，
    # 而 `自检覆盖.py::WRITE_BASELINE_WHY` 里那条豁免的理由却写「`out` 由 `mkdtemp()` 派生」
    # ⇒ 理由与代码不符（豁免理由造假）。改到 mkdtemp 后该豁免已删除，并把"改回 ROOT 必红"
    # 做成 `自检覆盖.py` 的回归（那一域的 C5 棘轮会当场点名）。
    import os as _os                                          # noqa: PLC0415
    import tempfile as _tf                                     # noqa: PLC0415

    # 🔴 2026-12-06（DEF-20261203-05）：临时目录可被**显式注入**（负例用），注入后先过隔离闸；
    #    冲突 ⇒ 不写、不跑，直接 rc=1 并点名（fail-closed，不静默改用别的目录）。
    _inj = _os.environ.get("ADATA_BIZ_REBUILD_SELFTEST_OUT", "").strip()
    out = Path(_inj) if _inj else Path(_tf.mkdtemp(prefix="biz_rebuild_selftest_"))
    _conf = _selftest_out_conflict(out)
    print(f"  自检临时目录：{out}" + ("（环境变量注入）" if _inj else ""))
    if _conf:
        print(f"  ✗ 自检临时目录与在役路径冲突：{_conf} ⇒ fail-closed（不写、不跑）")
        print("自检结论 FAIL（隔离不足：临时目录必须与在役 lake 分离）")
        return 1
    chk = ("D1_tables_equal", "D2_rows_equal", "D3_watermark_equal",
           "D4_pk_unique", "D5_no_value_diff", "D6_ledger_md5_in_history")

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
            got_pass = all(res.get(k, True) for k in chk)
            ok = (got_pass == want_pass)
            ok_all = ok_all and ok
            red = [k.split("_", 1)[1] for k in chk if not res.get(k, True)]
            print(f"  {'✓' if ok else '✗'} {label}：判据={'PASS' if got_pass else 'FAIL'}"
                  + (f"（红了：{red}）" if red else "") + f"｜坏表={res.get('bad_tables')}")
        except Exception as e:                                   # noqa: BLE001
            print(f"  ✗ {label}：异常 {type(e).__name__}: {e}")
            ok_all = False
    shutil.rmtree(out, ignore_errors=True)

    # ── 声明完整性三例（DEF-20261110-98 的判据本体；不连库、秒级）─────────────────
    # 为什么必须自证：「逐域结论表」是**声明**，声明最容易在加/删 lake 时静默过期
    #（新加一个 lake 没人登记 ⇒ `--domain <新域>` 只回一句 bad_args，读的人以为拼错了）。
    extra: list = []

    def _chk(label: str, ok: bool, detail: str = "") -> None:
        extra.append(1)
        ok_all_local = ok
        print(f"  {'✓' if ok else '✗'} {label}" + (f"：{detail}" if detail else ""))
        return ok_all_local

    from lakedb import LAKES as _LAKES                       # noqa: PLC0415

    _live = {k for k, v in _LAKES.items() if v.catalog.parent.is_dir()}
    _retired = sorted(set(_LAKES) - _live)
    _missing = sorted(_live - set(DOMAIN_VERDICTS) - set(DOMAIN_NOT_APPLICABLE))
    ok_all = _chk(f"在役 lake 逐个有结论（共 {len(_live)} 个；退役 {_retired or '无'}）",
                  not _missing,
                  f"漏登记：{_missing}" if _missing else "一个不漏") and ok_all
    ok_all = _chk("漏登记必须判红（负例：故意塞一个假 lake 名）",
                  bool({"__fake_lake__"} - set(DOMAIN_VERDICTS) - set(DOMAIN_NOT_APPLICABLE))) and ok_all

    _legal = {"通", "通（可重建子集）", "明确不做（未实现）", "明确不做（不可重建）"}
    _bad_v = sorted(k for k, (v, _w) in DOMAIN_VERDICTS.items() if v not in _legal)
    _bad_tong = sorted(k for k, (v, _w) in DOMAIN_VERDICTS.items()
                       if v.startswith("通") != (k in DOMAINS))
    ok_all = _chk("结论取值合法 · `通` ⇔ 有可执行载体（声明不许冒充证据）",
                  not _bad_v and not _bad_tong,
                  f"非法结论={_bad_v} 通却不实现/实现却不标通={_bad_tong}"
                  if (_bad_v or _bad_tong) else f"{len(DOMAIN_VERDICTS)} 域 · 通 {len(DOMAINS)} 个") and ok_all

    _rc_bad = main(["--domain", "fni", "--json"])
    _rc_empty = main(["--domain", " ", "--json"])
    ok_all = _chk("未知域 / 空域名 ⇒ fail-closed rc=2（不静默跳过）",
                  _rc_bad == 2 and _rc_empty == 2, f"fni={_rc_bad} 空={_rc_empty}") and ok_all

    # 🔴 2026-12-06（DEF-20261203-05 ②）：隔离判据自身的负例 —— 把自检落点指到在役 lake 下，
    #    必须判红并**点名**冲突（证明"临时目录与在役 lake 分离"这条判据活着，不是恒真）。
    _probe_conf = _selftest_out_conflict(Path(ROOT) / "ducklake" / "_selftest_conflict_probe")
    ok_all = _chk("负例：自检临时目录指到在役 lake ⇒ 必须判红并点名冲突",
                  bool(_probe_conf) and "ducklake" in _probe_conf,
                  _probe_conf or "未判红（隔离判据失效）") and ok_all

    _sp = (_split_domains("idx,pools"), _split_domains("idx pools"), _split_domains("idx，pools"))
    ok_all = _chk("多域分隔符等价（半角逗号 / 空格 / 全角逗号）",
                  _sp[0] == _sp[1] == _sp[2] == ["idx", "pools"], f"{_sp}") and ok_all

    # ── fin / fut 重建链路（DEF-20261110-62）────────────────────────────────
    # 生产事实层现在是**空的** ⇒ 只测空路径等于只测 skip 分支。这里用生产库**只读**造一个
    # 单期/单日事实层切片（正是日更写方将来的产物），走完整重建 + 逐值对拍：
    # 干净切片必须 PASS、改一个值必须 FAIL（判据能红才不是摆设）。
    import tempfile
    _t = Path(tempfile.mkdtemp(prefix="bl_62_"))

    def _mk_fin_fact(root: Path):
        (root / "gpcw_src").mkdir(parents=True, exist_ok=True)
        c = duckdb.connect()
        try:
            lake_attach(c, "fin", ro=True, use=False)
            r = c.execute("SELECT period FROM fin.src_gpcw WHERE period IS NOT NULL "
                          "ORDER BY period DESC LIMIT 1").fetchone()
            if not r:
                return None
            per = str(r[0])
            dst = root / "gpcw_src" / (per + ".parquet")
            c.execute("COPY (SELECT * FROM fin.src_gpcw WHERE period = '" + per + "') "
                      "TO '" + dst.as_posix() + "' (FORMAT PARQUET)")
            n = c.execute("SELECT COUNT(*) FROM fin.src_gpcw WHERE period = '"
                          + per + "'").fetchone()[0]
            # 夹具要**忠实复现**在役侧的凭证形态（含 2026-11-19 起同期多来源）：
            # 逐来源取该期最新一条 ok 台账行，写进 meta 的 `ledger`（正是生产写方的产物）。
            led = [{"source": str(s), "filename": str(fn or ""), "md5": str(mm or ""),
                    "rows": int(nn or 0), "status": "ok"}
                   for s, fn, mm, nn in c.execute(
                       "SELECT source, filename, md5, rows FROM ("
                       "  SELECT *, row_number() OVER (PARTITION BY period, source "
                       "                             ORDER BY imported_at DESC) AS rn "
                       "  FROM fin.fin_import_log WHERE status = 'ok' AND period = '" + per
                       + "') WHERE rn = 1 ORDER BY source").fetchall()]
            (root / "gpcw_src" / (per + "_meta.json")).write_text(json.dumps(
                {"dataset": "gpcw_src", "period": per, "rows": n, "rebuildable": True,
                 "sources": {e["source"]: e["rows"] for e in led}, "ledger": led}),
                encoding="utf-8")
            return per
        finally:
            c.close()

    def _mk_fut_fact(root: Path):
        c = duckdb.connect()
        try:
            lake_attach(c, "fut", ro=True, use=True)
            r = c.execute("SELECT MAX(trading_day) FROM fut_oi_daily").fetchone()
            if not r or not r[0]:
                return None
            day = str(r[0])
            for ds, tbl in FUT_REBUILD:
                d = root / "fut" / ds / day[:7]
                d.mkdir(parents=True, exist_ok=True)
                c.execute("COPY (SELECT * FROM " + QUOTE + tbl + QUOTE
                          + " WHERE trading_day = DATE '" + day + "') TO '"
                          + (d / (day + ".parquet")).as_posix() + "' (FORMAT PARQUET)")
            return day
        finally:
            c.close()

    def _run_case(label, fn, root, out, mutate, want_ok, unit):
        nonlocal ok_all
        _res = {"domain": "", "out": "", "steps": []}
        try:
            fn(out, _res, mutate=mutate, fact_root=root)
            _got = all(_res.get(k, True) for k in chk)
            _ok = (_got == want_ok) and _res.get("comparable_units", 0) > 0
            ok_all = _ok and ok_all
            print(f"  {'✓' if _ok else '✗'} {label}（{unit}，单元 {_res.get('comparable_units')}）："
                  f"判据={'PASS' if _got else 'FAIL'}｜坏表={_res.get('bad_tables')}")
        except Exception as e:                                   # noqa: BLE001
            print(f"  ✗ {label}：异常 {type(e).__name__}: {e}")
            ok_all = False

    _fin_per = _mk_fin_fact(_t / "fact_fin")
    if _fin_per is None:
        print("  ✗ fin 域自检：生产 fin.src_gpcw 无数据（无法造对照切片）")
        ok_all = False
    else:
        _run_case("fin 单期干净重建 ⇒ 五项判据全过", rebuild_fin,
                  _t / "fact_fin", _t / "rb_fin", None, True, "期 " + _fin_per)
        _run_case("fin 对拍前改一个值 ⇒ 必须判红", rebuild_fin,
                  _t / "fact_fin", _t / "rb_fin",
                  lambda cc: cc.execute("UPDATE rb.src_gpcw SET report_date = report_date + 1 "
                                        "WHERE report_date IS NOT NULL"), False, "期 " + _fin_per)
        # 可证伪：把事实层 meta 里**补充来源**（`gpcw-em`）那条凭证的 md5 换成"没被导入过"的假值
        # ⇒ 账本归属判据必须判红（证明多来源认得出来、且确实还在核 md5，不是绕过）。
        _bad = _t / "fact_fin_badmd5"
        shutil.copytree(_t / "fact_fin", _bad)
        _mp = _bad / "gpcw_src" / (_fin_per + "_meta.json")
        _mj = json.loads(_mp.read_text(encoding="utf-8"))
        _hit = 0
        for _e in _mj.get("ledger") or []:
            if _e.get("source") == "gpcw-em":
                _e["md5"] = "0" * 32
                _hit += 1
        if not _hit:
            for _e in _mj.get("ledger") or []:
                _e["md5"] = "0" * 32
                _hit += 1
                break
        _mp.write_text(json.dumps(_mj), encoding="utf-8")
        _run_case("fin 补充来源账本 md5 不在该来源 ok 历史 ⇒ 必须判红", rebuild_fin,
                  _bad, _t / "rb_fin_bad", None, False, "期 " + _fin_per)

    _fut_day = _mk_fut_fact(_t / "fact_fut")
    if _fut_day is None:
        print("  ✗ fut 域自检：生产 fut_oi_daily 无数据（无法造对照切片）")
        ok_all = False
    else:
        _run_case("fut 单日干净重建 ⇒ 五项判据全过", rebuild_fut,
                  _t / "fact_fut", _t / "rb_fut", None, True, "交易日 " + _fut_day)
        _run_case("fut 对拍前改一个值 ⇒ 必须判红", rebuild_fut,
                  _t / "fact_fut", _t / "rb_fut",
                  lambda cc: cc.execute("UPDATE rb.fut_main SET oi = oi + 1 "
                                        "WHERE oi IS NOT NULL"), False, "交易日 " + _fut_day)
    shutil.rmtree(_t, ignore_errors=True)

    print(f"自检结论 {'PASS（%d 例全部符合预期）' % (len(cases) + len(extra)) if ok_all else 'FAIL'}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
