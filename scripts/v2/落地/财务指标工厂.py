# -*- coding: utf-8 -*-
"""
⑩ 财务指标工厂:gpcw 三大报表 → fina_indicator 派生指标(ind_calc 表)
====================================================================
公式来源 = dic_ind_formula 注册表(由工作区 09_指标工厂校准.py 用 tushare 冻结基线
13.3 万键暴力校准得出,tier∈{精确,可用});本脚本持有各候选公式的 SQL 实现,
按注册表物化 ind_calc。gpcw 日更后重跑本脚本即可再生全部指标(秒级)。

口径要点(校准实证):
  - 比率/增长类 tushare 存百分数(×100),周转/每股类存原值
  - roe = 2×归母净利/(期末归母权益+期初归母权益)×100(99.0% 键精确)
  - adminexp_of_gr = (管理费用+研发费用)/营收×100
  - yoy = (本期-去年同期)/|去年同期|×100(必须按去年同期对齐,不能 lag 错位)
  - q_ 单季 = 本期累计 - 同年上季累计(Q1=累计本身)

用法:
    python 财务指标工厂.py            # 按 dic_ind_formula 重建 ind_calc
    python 财务指标工厂.py --报表     # 打印各指标校准质量
    python 财务指标工厂.py --dry-run  # 只读算计划(不建视图/不物化/不落文件),rc=0
"""
_KNOWN_FLAGS = ('--json', '--报表', '--dry-run')   # CLI 参数白名单（2026-09-30 审计 P0-2；--dry-run 2026-10-21 批 C）

import os, sys, time, json

sys.path.insert(0, r"E:\A-data\scripts\v2")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # 同目录（`_写后核对`）
from lakedb import LAKES, lake_attach, notify_backup                    # noqa: E402
from 路径 import ROOT                                                   # noqa: E402
from _写后核对 import write_verified                                    # noqa: E402

# 2026-09-29 DuckLake 化：财务库 = ducklake_fin（catalog.db + parquet 数据）；
# 旧 financial.duckdb 保留作回滚（ADATA_DB_MODE=legacy 可一键切回）
FIN_DIR = LAKES["fin"].catalog.parent
FDB = LAKES["fin"].legacy

# 基座视图:gpcw 去重 + 去年同期(_ly)/期初(_bop)/同年上季(_pq) 对齐列
VIEW_SQL = """
CREATE OR REPLACE VIEW v_ind_base AS
WITH dedup AS (
    SELECT DISTINCT ON (code, period) * FROM v_gpcw_core ORDER BY code, period
),
pq AS (
    SELECT code, period,
        CASE WHEN SUBSTR(period,1,4)=SUBSTR(LAG(period) OVER w,1,4)
             THEN LAG(period) OVER w END AS pq_period,
        CASE WHEN SUBSTR(period,1,4)=SUBSTR(LAG(period) OVER w,1,4)
             THEN LAG(income_revenue) OVER w END AS revenue_pq,
        CASE WHEN SUBSTR(period,1,4)=SUBSTR(LAG(period) OVER w,1,4)
             THEN LAG(income_n_income) OVER w END AS n_income_pq,
        CASE WHEN SUBSTR(period,1,4)=SUBSTR(LAG(period) OVER w,1,4)
             THEN LAG(income_n_income_attr_p) OVER w END AS n_income_attr_p_pq,
        CASE WHEN SUBSTR(period,1,4)=SUBSTR(LAG(period) OVER w,1,4)
             THEN LAG(income_oper_cost) OVER w END AS oper_cost_pq,
        CASE WHEN SUBSTR(period,1,4)=SUBSTR(LAG(period) OVER w,1,4)
             THEN LAG(income_sell_exp) OVER w END AS sell_exp_pq,
        CASE WHEN SUBSTR(period,1,4)=SUBSTR(LAG(period) OVER w,1,4)
             THEN LAG(income_admin_exp) OVER w END AS admin_exp_pq,
        CASE WHEN SUBSTR(period,1,4)=SUBSTR(LAG(period) OVER w,1,4)
             THEN LAG(income_rd_exp) OVER w END AS rd_exp_pq,
        CASE WHEN SUBSTR(period,1,4)=SUBSTR(LAG(period) OVER w,1,4)
             THEN LAG(income_fin_exp) OVER w END AS fin_exp_pq,
        CASE WHEN SUBSTR(period,1,4)=SUBSTR(LAG(period) OVER w,1,4)
             THEN LAG(cashflow_n_cashflow_act) OVER w END AS ocf_pq,
        CASE WHEN SUBSTR(period,1,4)=SUBSTR(LAG(period) OVER w,1,4)
             THEN LAG(fina_indicator_profit_dedt) OVER w END AS pdt_pq
    FROM dedup
    WINDOW w AS (PARTITION BY code ORDER BY period)
)
SELECT d.*,
    ly.income_revenue AS revenue_ly,
    ly.income_n_income AS n_income_ly,
    ly.income_n_income_attr_p AS n_income_attr_p_ly,
    ly.cashflow_n_cashflow_act AS ocf_ly,
    ly.balancesheet_total_assets AS total_assets_ly,
    ly.balancesheet_total_hldr_eqy_exc_min_int AS eqe_ly,
    ly.balancesheet_total_share AS total_share_ly,
    bop.balancesheet_total_assets AS total_assets_bop,
    bop.balancesheet_inventories AS inventories_bop,
    bop.balancesheet_accounts_receiv AS accounts_receiv_bop,
    bop.balancesheet_total_cur_assets AS total_cur_assets_bop,
    bop.balancesheet_fix_assets AS fix_assets_bop,
    bop.balancesheet_total_share AS total_share_bop,
    bop.balancesheet_total_hldr_eqy_exc_min_int AS eqe_bop,
    bop.balancesheet_total_hldr_eqy_inc_min_int AS eqi_bop,
    pq.revenue_pq, pq.n_income_pq, pq.n_income_attr_p_pq, pq.oper_cost_pq,
    pq.sell_exp_pq, pq.admin_exp_pq, pq.rd_exp_pq, pq.fin_exp_pq, pq.ocf_pq, pq.pdt_pq
FROM dedup d
LEFT JOIN dedup ly ON ly.code = d.code
    AND ly.period = CAST(CAST(SUBSTR(d.period,1,4) AS INT)-1 AS VARCHAR)||SUBSTR(d.period,5)
LEFT JOIN dedup bop ON bop.code = d.code
    AND bop.period = CAST(CAST(SUBSTR(d.period,1,4) AS INT)-1 AS VARCHAR)||'1231'
LEFT JOIN pq ON pq.code = d.code AND pq.period = d.period
"""

# 获胜公式的 SQL 实现(与校准脚本候选一一对应;NULLIF 防除零)
CO = lambda n: f"COALESCE({n}, 0)"                    # 单季差分用
FIELD_SQL = {
    # ── 比率/结构(×100) ──
    "debt_to_assets":       "balancesheet_total_liab / NULLIF(balancesheet_total_assets,0) * 100",
    "current_ratio":        "balancesheet_total_cur_assets / NULLIF(balancesheet_total_cur_liab,0)",
    "quick_ratio":          "(balancesheet_total_cur_assets - balancesheet_inventories) / NULLIF(balancesheet_total_cur_liab,0)",
    "grossprofit_margin":   "(income_revenue - income_oper_cost) / NULLIF(income_revenue,0) * 100",
    "netprofit_margin":     "income_n_income / NULLIF(income_revenue,0) * 100",
    "cogs_of_sales":        "income_oper_cost / NULLIF(income_revenue,0) * 100",
    "saleexp_to_gr":        "income_sell_exp / NULLIF(income_revenue,0) * 100",
    "adminexp_of_gr":       "(income_admin_exp + income_rd_exp) / NULLIF(income_revenue,0) * 100",
    "finaexp_of_gr":        "income_fin_exp / NULLIF(income_revenue,0) * 100",
    "debt_to_eqt":          "balancesheet_total_liab / NULLIF(balancesheet_total_hldr_eqy_inc_min_int,0)",
    "eqt_to_debt":          "balancesheet_total_hldr_eqy_exc_min_int / NULLIF(balancesheet_total_liab,0)",
    "ca_to_assets":         "balancesheet_total_cur_assets / NULLIF(balancesheet_total_assets,0) * 100",
    "nca_to_assets":        "(balancesheet_total_assets - balancesheet_total_cur_assets) / NULLIF(balancesheet_total_assets,0) * 100",
    "currentdebt_to_debt":  "balancesheet_total_cur_liab / NULLIF(balancesheet_total_liab,0) * 100",
    # ── 同比(去年同期对齐 + |基数|,×100) ──
    "netprofit_yoy":        "(income_n_income_attr_p - n_income_attr_p_ly) / NULLIF(abs(n_income_attr_p_ly),0) * 100",
    "or_yoy":               "(income_revenue - revenue_ly) / NULLIF(abs(revenue_ly),0) * 100",
    "ocf_yoy":              "(cashflow_n_cashflow_act - ocf_ly) / NULLIF(abs(ocf_ly),0) * 100",
    # ── 比年初(tushare 名为 yoy 实为年初口径,二轮校准确认) ──
    "eqt_yoy":              "(balancesheet_total_hldr_eqy_exc_min_int - eqe_bop) / NULLIF(abs(eqe_bop),0) * 100",
    "assets_yoy":           "(balancesheet_total_assets - total_assets_bop) / NULLIF(abs(total_assets_bop),0) * 100",
    "bps_yoy":              "((balancesheet_total_hldr_eqy_exc_min_int / NULLIF(balancesheet_total_share,0)) - (eqe_bop / NULLIF(total_share_bop,0))) / NULLIF(abs(eqe_bop / NULLIF(total_share_bop,0)),0) * 100",
    # ── 每股(原值) ──
    "ocfps":                "fina_indicator_ocfps",
    "cfps":                 "cashflow_n_incr_cash_cash_equ / NULLIF(balancesheet_total_share,0)",
    "bps":                  "balancesheet_total_hldr_eqy_exc_min_int / NULLIF(balancesheet_total_share,0)",
    "eps":                  "income_basic_eps",
    "q_eps":                f"(income_n_income_attr_p - {CO('n_income_attr_p_pq')}) / NULLIF(balancesheet_total_share,0)",
    # ── 周转(原值) ──
    "assets_turn":          "income_revenue / NULLIF((balancesheet_total_assets + total_assets_bop)/2, 0)",
    "ar_turn":              "income_revenue / NULLIF((balancesheet_accounts_receiv + accounts_receiv_bop)/2, 0)",
    "ca_turn":              "income_revenue / NULLIF((balancesheet_total_cur_assets + total_cur_assets_bop)/2, 0)",
    "fa_turn":              "income_revenue / NULLIF((balancesheet_fix_assets + fix_assets_bop)/2, 0)",
    "inv_turn":             "income_oper_cost / NULLIF((balancesheet_inventories + inventories_bop)/2, 0)",
    # ── roe 家族 ──
    "roe":                  "2 * income_n_income_attr_p / NULLIF(balancesheet_total_hldr_eqy_exc_min_int + eqe_bop, 0) * 100",
    "roe_waa":              "fina_indicator_roe_waa",
    # ── 单季 q_ 家族(×100) ──
    "q_netprofit_margin":   f"({CO('income_n_income')} - {CO('n_income_pq')}) / NULLIF({CO('income_revenue')} - {CO('revenue_pq')}, 0) * 100",
    "q_gsprofit_margin":    f"(({CO('income_revenue')} - {CO('revenue_pq')}) - ({CO('income_oper_cost')} - {CO('oper_cost_pq')})) / NULLIF({CO('income_revenue')} - {CO('revenue_pq')}, 0) * 100",
    "q_saleexp_to_gr":      f"({CO('income_sell_exp')} - {CO('sell_exp_pq')}) / NULLIF({CO('income_revenue')} - {CO('revenue_pq')}, 0) * 100",
    "q_adminexp_to_gr":     f"(({CO('income_admin_exp')} - {CO('admin_exp_pq')}) + ({CO('income_rd_exp')} - {CO('rd_exp_pq')})) / NULLIF({CO('income_revenue')} - {CO('revenue_pq')}, 0) * 100",
    "q_finaexp_to_gr":      f"({CO('income_fin_exp')} - {CO('fin_exp_pq')}) / NULLIF({CO('income_revenue')} - {CO('revenue_pq')}, 0) * 100",
    "q_ocf_to_sales":       f"({CO('cashflow_n_cashflow_act')} - {CO('ocf_pq')}) / NULLIF({CO('income_revenue')} - {CO('revenue_pq')}, 0) * 100",
    # ── 倍率(原值) ──
    "ocf_to_or":            "cashflow_n_cashflow_act / NULLIF(income_revenue, 0)",
}


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("财务指标工厂")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def dry_run(as_json: bool = False) -> int:
    r"""`--dry-run`：**只读**算计划后 rc=0（不建视图、不物化、不落任何文件）。

    🔴 短路点必须在**第一次写入之前**：真跑的第一笔写是 `lake_attach(..., ro=False)` 的写挂载
    紧接着 `CREATE OR REPLACE VIEW v_ind_base`（视图 = catalog 写），所以本函数**只开只读挂载**
    （`ro=True`）算「要写哪张表 / 多少行 / 多少指标」，一笔不落。
    口径 = `工作区\CLI升级_20261020\dry_run矩阵.md` §4；判据 = `质检\CLI体检.py` 的 W11。
    """
    import duckdb
    plan = {"lake": "fin", "writes": ["v_ind_base(view)", "ind_calc(table)"],
            "indicators": None, "rows": None, "periods": None,
            "current_ind_calc_rows": None, "missing_sql": []}
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='4GB'")
    # H79：内存超限时溢写到盘（防 OOM，AGENTS 硬约束 8）；根目录从 路径.ROOT 派生（不写盘符字面量）
    con.execute(f"SET temp_directory='{(ROOT / '_tmp' / 'duck_spill').as_posix()}'")
    lake_attach(con, "fin", alias="fin2", ro=True)             # 🔴 只读：计划期不许有写挂载
    try:
        reg = con.execute("""
            SELECT field, tier FROM fin2.dic_ind_formula
            WHERE tier IN ('精确', '可用') ORDER BY field""").fetchdf()
        plan["indicators"] = int(len(reg))
        plan["precise"] = int((reg["tier"] == "精确").sum())
        plan["usable"] = int((reg["tier"] == "可用").sum())
        plan["missing_sql"] = [f for f in reg["field"] if f not in FIELD_SQL]
        n, p = con.execute("""
            SELECT count(*), count(DISTINCT period) FROM (
                SELECT DISTINCT code, period FROM fin2.v_gpcw_core)""").fetchone()
        plan["rows"], plan["periods"] = int(n), int(p)
        try:
            plan["current_ind_calc_rows"] = int(
                con.execute("SELECT count(*) FROM fin2.ind_calc").fetchone()[0])
        except Exception:                                      # noqa: BLE001
            plan["current_ind_calc_rows"] = None               # 还没建过
    finally:
        con.close()

    if as_json:
        # 2026-12-01（DEF-20261110-37）：走共享层正本 `_cli.emit_envelope`。
        # ⚠️ 口径变化（已记单）：`missing_sql` 子态旧形态只有 `error{code,message}`，
        # 共享实现按契约 §1.A **额外补扁平 `code`/`msg`**（兼容到 2027-02-28）；
        # 无缺失（正常态）时逐字节一致。
        from _cli import emit_envelope                              # noqa: PLC0415
        _miss = plan["missing_sql"]
        emit_envelope("财务指标工厂 --dry-run", not _miss,
                      data=dict(plan, dry_run=True),
                      code="missing_sql" if _miss else "",
                      msg=("注册表字段缺 SQL 实现（真跑会 rc=1）: %s" % _miss) if _miss else "",
                      ensure_ascii=False)
        return 0
    cur = plan["current_ind_calc_rows"]
    print("== 财务指标工厂 --dry-run（只出计划：不写库 / 不建视图 / 不落文件）==")
    print("  目标库：fin（本次只读挂载；真跑是 ro=False 写挂载 + 自动 USE fin2）")
    print("  写入 1/2：CREATE OR REPLACE VIEW v_ind_base —— gpcw 去重 + 去年同期/期初/上季对齐")
    print("  写入 2/2：CREATE OR REPLACE TABLE ind_calc ← 注册表 dic_ind_formula（精确+可用）")
    print("  指标 %d 个（精确 %d / 可用 %d）；输入 v_gpcw_core 去重后 %s 行 × %s 期"
          % (plan["indicators"], plan["precise"], plan["usable"],
             f"{plan['rows']:,}", f"{plan['periods']:,}"))
    print("  预计写入 ind_calc：%s 行 × %d 指标（整表重建，非增量）"
          % (f"{plan['rows']:,}", plan["indicators"]))
    print("  现状：ind_calc %s" % ("（表还不存在，真跑会新建）" if cur is None
                                  else f"{cur:,} 行（会被**整表替换**，行数可能变）"))
    print("  不写：src_gpcw / fin_import_log（只读输入）；不落任何文件；不触发 notify_backup")
    if plan["missing_sql"]:
        print("  ✗ 注册表有 %d 个字段缺 SQL 实现 ⇒ 真跑会 rc=1（missing_sql）：%s"
              % (len(plan["missing_sql"]), plan["missing_sql"]))
    else:
        print("  ✓ 注册表字段与 FIELD_SQL 实现一一对应（%d/%d）"
              % (plan["indicators"], plan["indicators"]))
    return 0


def materialize(con, fields) -> int:
    r"""按注册表**整表重建** `ind_calc`，并做**写后读回**（DEF-20261110-92 E-021）。

    `expect` 口径（唯一可信的独立期望）= `SELECT count(*) FROM v_ind_base`：
    下面的 `CREATE OR REPLACE TABLE ... AS SELECT <逐字段表达式> FROM v_ind_base` 是
    **逐行 1:1 投影**（不聚合、不去重、不按条件过滤），所以"写进去的行数"必须**逐行等于**
    源视图行数。反过来，"先写再数自己"（原写法只 `SELECT COUNT(*) FROM ind_calc` 打日志）
    没有任何独立性 —— 少写一截也自洽，这正是本单要修的病。

    返回**回读值**（写完那一刻 `ind_calc` 的行数）：调用方的日志与 envelope 一律用它。
    写入语句被改窄（加了 WHERE/DISTINCT 之类）、批量落库只落了一部分 ⇒ 抛
    `WriteVerifyError` ⇒ rc≠0，不再"日志照打、账本照绿"。
    """
    cols = ",\n       ".join(f"{FIELD_SQL[f]} AS {f}" for f in fields)
    expect = int(con.execute("SELECT count(*) FROM v_ind_base").fetchone()[0])
    return write_verified(con, f"""
        CREATE OR REPLACE TABLE ind_calc AS
        SELECT code, ts_code, period, report_date,
       {cols}
        FROM v_ind_base""",
                          table="ind_calc", expect=expect,
                          label="财务指标工厂 ind_calc")


def main() -> int:
    import duckdb
    as_json = "--json" in sys.argv

    def emit(ok, data=None, code="", msg=""):
        # 2026-12-01（DEF-20261110-37）：改走共享层正本 `_cli.emit_envelope` ——
        # 「JSON envelope」只许一份实现；失败路径按契约 §1.A 补 `error{code,message}` + 扁平 `code`/`msg`，
        # 并**保留 data**。`ensure_ascii=True` 与旧形态一致。
        if not as_json:
            return
        from _cli import emit_envelope                              # noqa: PLC0415
        emit_envelope("财务指标工厂", ok, data=data, code=code, msg=msg, ensure_ascii=True)

    # 🔴 `--dry-run` 短路（2026-10-21 批 C）：**必须在建连写挂载/建视图之前**，
    #    否则"试跑"就已经把视图写进 catalog 了（视图 = 写，不是只读）。
    if "--dry-run" in sys.argv:
        return dry_run(as_json)

    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    # H79：内存超限时溢写到盘（防 OOM，AGENTS 硬约束 8）；根目录从 路径.ROOT 派生（不写盘符字面量）
    con.execute(f"SET temp_directory='{(ROOT / '_tmp' / 'duck_spill').as_posix()}'")
    lake_attach(con, "fin", alias="fin2", ro=False)      # 写方：自动 USE fin2
    con.execute(VIEW_SQL)
    reg = con.execute("""
        SELECT field, match_exact, match_5pct, n, tier FROM dic_ind_formula
        WHERE tier IN ('精确', '可用') ORDER BY field""").df()
    missing = [f for f in reg["field"] if f not in FIELD_SQL]
    if missing:
        log(f"注册表中有字段缺 SQL 实现: {missing}")
        emit(False, code="missing_sql", msg=f"注册表中有字段缺 SQL 实现: {missing}")
        return 1
    t0 = time.time()
    n = materialize(con, list(reg["field"]))
    c = int(con.execute("SELECT COUNT(DISTINCT period) FROM ind_calc").fetchone()[0])
    log(f"ind_calc 物化并写后读回:{n:,} 行 × {len(reg)} 指标 / {c} 期,{time.time()-t0:.0f}s")
    log(f"质量:精确 {int((reg['tier']=='精确').sum())} 个 / 可用 {int((reg['tier']=='可用').sum())} 个"
        f"(明细见 dic_ind_formula)")
    if "--报表" in sys.argv:
        print(reg.to_string(index=False))
    con.close()
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    emit(True, {"rows": n, "periods": c, "indicators": len(reg),
                "precise": int((reg['tier'] == '精确').sum()),
                "usable": int((reg['tier'] == '可用').sum()),
                "elapsed_s": round(time.time() - t0)})
    return 0


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=('--报表',), command='财务指标工厂',
                allow_positional=False)
    sys.exit(_LOG.run(main))
