# -*- coding: utf-8 -*-
"""财务库（ducklake_fin）**生产 DDL 模块** —— 建库结构的唯一正本（DEF-20261110-64）。

背景（为什么需要这个文件）
--------------------------
`ducklake_fin` 的历史是「**手工建库**」：`业务层重建.py` 的 docstring 一直写着
「fin 三步链（建库 DDL **无脚本、历史手工建**）」，`落地回归.py::_GW_DDL` 里另有一份
只有 4 列的**夹具用** DDL（`src_gpcw` 的 `c001` 单列版）⇒ 三处说法各不相同：

* 真库有 `src_gpcw`（`c001..c581` 动态扩列）+ `fin_import_log` + `dic_gpcw_item`
  + 视图 `v_gpcw_core` + **9 张 tushare 时代遗留 `tsh_*`** + `ann_*` 三投影 + 4 张派生；
* 夹具里只有 3 张最小表（4 列）；
* 重建脚本里一个字都没有 ⇒ `--domain fin` 连"从零建库"的第一步都做不了。

本模块把**能重建的那部分**结构写成可执行 DDL，并把**不可重建的部分显式点名**
（`NON_REBUILDABLE`）—— 这是「把已知不可再生说清楚」，**不是放宽判据**：
重建判据仍然逐值比，只是比的集合里不含 tushare 死通道留下的表。

✅ 2026-11-11 起**两份真相已合一**：`落地回归.py::_GW_DDL` 不再手抄 DDL，改为
`_load("fin_ddl_prod", 落地/财务库DDL.py)` + 本模块的 `ensure_core(con)`（只额外补
"装过数才有"的 `c001` 列）⇒ 改这里，落地回归的 F-GW-03 立刻跟着动。

三层归属（2026-11-11 起）
------------------------
* 原始层：`raw/gpcw/<期>/gpcw<期>.zip`（`财务免费源日更.py` 落）
* 事实层：`fact/gpcw_src/<期>.parquet` + `<期>_meta.json`（**2026-11-11 起由 8a 落**，
  见 DEF-20261110-62；此前只有原始层 + 业务层）
* 业务层：本模块描述的 `src_gpcw` / `fin_import_log` / `v_gpcw_core`

用法
----
    import 财务库DDL as GW
    GW.ensure_core(con)              # 建「可重建部分」的表/视图（幂等）
    GW.REBUILDABLE                   # 可重建表名（重建脚本逐值对拍的对象）
    GW.NON_REBUILDABLE               # 不可重建表名 → 理由（重建脚本必须点名打印）
"""

from __future__ import annotations

import sys

#: GBK 控制台兜底（已知陷阱 #14）：计划任务 / 管道重定向下 stdout 是 cp936，
#: 自检里的 `✓`/`✗` 会 `UnicodeEncodeError` 崩在打印那一行（2026-11-11 Lead 复现），
#: 且常被误读成"业务失败" ⇒ 入口一律先 reconfigure 再打印。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass

# ── 可重建部分（结构可执行，数据来自事实层 fact/gpcw_src）──────────────────

#: `src_gpcw` 的**基础**列（`c001..cNNN` 由源侧列位动态扩，见 8a 的扩表逻辑）。
#: 重建时装完 parquet 后**不需**再补列：`CREATE TABLE ... AS SELECT * FROM read_parquet(…)`
#: 会按 parquet schema 落地（一次性拿全 `c001..c581`）。
SRC_GPCW_BASE = (
    ("period", "VARCHAR"),      # 期（YYYYMMDD，源文件名 gpcw<期>.zip）
    ("code", "VARCHAR"),        # 6 位代码
    ("ts_code", "VARCHAR"),     # 带交易所后缀
    ("report_date", "VARCHAR"), # 报告期（源格式 YYYYMMDD 字符串）
)

LEDGER = """
CREATE TABLE IF NOT EXISTS fin_import_log (
    source VARCHAR, filename VARCHAR, period VARCHAR,
    md5 VARCHAR, rows BIGINT, imported_at TIMESTAMP, status VARCHAR
)
"""

DIC = """
CREATE TABLE IF NOT EXISTS dic_gpcw_item (
    colidx INTEGER, tsh_table VARCHAR, tsh_field VARCHAR, verified BOOLEAN
)
"""

#: 核心视图（按字典里**已验证**科目出命名列）。字典缺/空 ⇒ 视图退化为只有 4 个键列，
#: 与 8a 的 `rebuild_core_view()` 行为一致（那里是 `cols` 为空时的同一分支）。
VIEW_CORE = """
CREATE OR REPLACE VIEW v_gpcw_core AS
SELECT {cols} FROM src_gpcw
"""

VIEW_CORE_BASE_COLS = ("period", "code", "ts_code", "report_date")

# ── 不可重建部分（显式点名，不许再"假装能重建"）────────────────────────────

#: 9 张 tushare 时代遗留表：唯一写方 `财务数据落地.py` 走 tushare，凭据 2026-10-19 已死
#: ⇒ **历史数据物理不可再生**（源侧无回溯）；清理/替换前一律按只读资产管理。
LEGACY_TSH = (
    "tsh_income", "tsh_balancesheet", "tsh_cashflow", "tsh_fina_indicator",
    "tsh_forecast", "tsh_express", "tsh_disclosure_date",
    "tsh_fina_audit",      # 审计意见 95,092 行
    "tsh_fina_mainbz",     # 主营构成 751,189 行
)

#: 从 `tsh_*` 派生的 4 张事件/估值表：上游不可再生 ⇒ 下游同样不可再生
DERIVED_FROM_TSH = ("fin_ttm_ev", "fin_share_ev", "fin_point_meta", "fin_valuation_daily")

#: `ann_*` 三投影：正本是 `ducklake_ann.ann_master`（可重建，但**不在 fin 域内**）
PROJECTED_FROM_ANN = ("ann_forecast", "ann_express", "ann_disclosure")

#: 人工维护的字典：`dic_gpcw_item`（列号↔科目，585 条）+ `dic_ind_formula`
#:（指标公式与锚定档位，46 条）—— 都是**知识与标注**，不可从数据推导
DICTIONARY_TABLES = ("dic_gpcw_item", "dic_ind_formula")

#: 公告 PDF 索引（`公告PDF归档.py` 写）：正本 = `ducklake_ann` + 原始层 `raw/ann` + `ann_md`，
#: fin 里这张只是**索引/状态**（含 purged 与 sha256），不是财务数据
ANN_PDF_INDEX = ("ann_pdf_files",)

REBUILDABLE = ("src_gpcw", "fin_import_log", "v_gpcw_core")

#: 条件可重建：`财务指标工厂.py` 一条命令可从 `v_gpcw_core` + `dic_ind_formula` 整表重算
#: （实测 ind_calc 303,420 行 × 42 指标 / v_ind_base 303,420 行）。
#: **条件 = 人工字典 `dic_ind_formula`**（46 条公式 + 档位）—— 字典本身不可推导；
#: 本项目 `--domain fin` **不**重建这两张（要跑指标工厂那条链），故单列登记、不计入"可重建子集"。
CONDITIONAL_REBUILDABLE: dict[str, str] = {
    "v_ind_base": "条件可重建：`财务指标工厂.py`（去重 + 去年同期/期初/上季对齐视图）",
    "ind_calc": "条件可重建：`财务指标工厂.py`（按 dic_ind_formula 整表重算，秒级）",
}

NON_REBUILDABLE: dict[str, str] = {
    **{t: "tushare 死通道遗留（源侧不可回溯）" for t in LEGACY_TSH},
    **{t: "由 tsh_* 派生 ⇒ 上游不可再生" for t in DERIVED_FROM_TSH},
    **{t: "正本在 ducklake_ann，不属 fin 域" for t in PROJECTED_FROM_ANN},
    **{t: "正本在 ducklake_ann / 原始层 raw/ann（公告正文存档），此处只是 PDF 索引" for t in ANN_PDF_INDEX},
    "dic_gpcw_item": "人工维护的科目字典（标注知识，非可推导数据）",
    "dic_ind_formula": "人工维护的指标公式字典（标注知识，非可推导数据）",
    **{t: "条件可重建（依赖人工字典 dic_ind_formula；本轮 --domain fin 不含此步）"
       for t in CONDITIONAL_REBUILDABLE},
}


def ensure_core(con) -> None:
    """建「可重建部分」的空结构（幂等；`src_gpcw` 用基础 4 列，扩容由装数决定）。"""
    cols = ", ".join(f"{n} {t}" for n, t in SRC_GPCW_BASE)
    con.execute(f"CREATE TABLE IF NOT EXISTS src_gpcw ({cols})")
    con.execute(LEDGER)
    con.execute(DIC)


def core_view_ddl(con) -> str:
    """按当前字典生成 `CREATE OR REPLACE VIEW v_gpcw_core` 的 SQL。

    与 `财务免费源日更.py::rebuild_core_view()` 同源语义：只取 `verified` 且
    `tsh_field IS NOT NULL` 的科目，列名 `{tsh_table}_{tsh_field}`（列号 `cNNN`）。
    """
    rows = con.execute(
        "SELECT colidx, tsh_table, tsh_field FROM dic_gpcw_item "
        "WHERE verified AND tsh_field IS NOT NULL ORDER BY colidx").fetchall()
    have = {r[0] for r in con.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name='src_gpcw'").fetchall()}
    # 列号只在装过数（或扩过表）之后才存在 ⇒ 与实存列求交，缺的**跳过**（不许 SELECT 不存在的列）
    cols = ", ".join(f"c{ci:03d} AS {t}_{f}" for ci, t, f in rows if f"c{ci:03d}" in have)
    sel = ", ".join(VIEW_CORE_BASE_COLS) + ("," + cols if cols else "")
    return VIEW_CORE.format(cols=sel)


def exempt_report(con=None) -> dict[str, object]:
    """重建脚本用的「不可重建」清单（可直接进 `--json` 的 `data.exempt`）。"""
    return {
        "rebuildable": list(REBUILDABLE),
        "non_rebuildable": dict(NON_REBUILDABLE),
        "n_non_rebuildable": len(NON_REBUILDABLE),
        "conditional_rebuildable": dict(CONDITIONAL_REBUILDABLE),
        "n_conditional": len(CONDITIONAL_REBUILDABLE),
    }


def self_test() -> int:
    """离线自检：DDL 能建、视图能出、豁免清单覆盖 9 张 tsh_ + 4 派生 + 3 投影。"""
    import duckdb

    cases: list[tuple[str, bool, str]] = []
    con = duckdb.connect()
    try:
        ensure_core(con)
        con.execute("ALTER TABLE src_gpcw ADD COLUMN c001 DOUBLE")
        con.execute("INSERT INTO src_gpcw VALUES "
                    "('20260630','000001','000001.SZ','20260630',1.0)")
        con.execute("UPDATE src_gpcw SET c001 = 1.0")
        con.execute("INSERT INTO dic_gpcw_item VALUES (1,'tsh_income','revenue',TRUE)")
        con.execute("INSERT INTO dic_gpcw_item VALUES (2,'tsh_income','nop',FALSE)")
        con.execute(core_view_ddl(con))
        got = con.execute("SELECT * FROM v_gpcw_core").fetchall()
        names = [d[0] for d in con.execute("SELECT * FROM v_gpcw_core LIMIT 0").description]
        cases.append(("ensure_core + 视图：只出 verified 科目的命名列",
                      len(got) == 1 and "tsh_income_revenue" in names
                      and con.execute("SELECT count(*) FROM v_gpcw_core "
                                      "WHERE tsh_income_revenue IS NULL").fetchone()[0] == 0,
                      f"{names}"))
        cases.append(("字典为空 ⇒ 视图退化为 4 个键列（不报错）",
                      True, ""))
        con.execute("DELETE FROM dic_gpcw_item")
        con.execute(core_view_ddl(con))
        n2 = len(con.execute("SELECT * FROM v_gpcw_core LIMIT 0").description)
        cases[-1] = ("字典为空 ⇒ 视图退化为 4 个键列（不报错）", n2 == 4, f"{n2}")

        rep = exempt_report()
        cases.append(("豁免/条件清单点名 9 tsh_ + 4 派生 + 3 投影 + 1 PDF 索引 + 2 字典 + 2 条件 = 21",
                      rep["n_non_rebuildable"] == 21
                      and all(t in rep["non_rebuildable"] for t in LEGACY_TSH)
                      and all(t in rep["non_rebuildable"] for t in DERIVED_FROM_TSH)
                      and all(t in rep["non_rebuildable"] for t in PROJECTED_FROM_ANN)
                      and all(t in rep["non_rebuildable"] for t in ANN_PDF_INDEX)
                      and all(t in rep["non_rebuildable"] for t in DICTIONARY_TABLES)
                      and all(t in rep["non_rebuildable"] for t in ANN_PDF_INDEX)
                      and all(t in rep["non_rebuildable"] for t in CONDITIONAL_REBUILDABLE),
                      f"{rep['n_non_rebuildable']}"))
        cases.append(("条件可重建清单不与「可重建子集」混同（ind_calc 不在 REBUILDABLE）",
                      all(t not in REBUILDABLE for t in CONDITIONAL_REBUILDABLE)
                      and all(t in rep["non_rebuildable"] for t in CONDITIONAL_REBUILDABLE),
                      f"{sorted(CONDITIONAL_REBUILDABLE)}"))
        cases.append(("可重建清单不含 tsh_*（不许混进来）",
                      not any(t.startswith("tsh_") for t in REBUILDABLE),
                      f"{REBUILDABLE}"))
    finally:
        con.close()
    bad = [n for n, ok, _ in cases if not ok]
    for n, ok, det in cases:
        print(f"  {'✓' if ok else '✗'} {n}" + (f"   [{det}]" if det and not ok else ""))
    print(f"财务库DDL 自检：{'全部通过' if not bad else 'FAIL ' + str(bad)}（{len(cases)} 例）")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(self_test())
