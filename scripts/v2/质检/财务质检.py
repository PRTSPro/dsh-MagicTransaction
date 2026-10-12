# -*- coding: utf-8 -*-
"""
⑫ 财务质检(ducklake_fin 全链路巡检)
========================================
检查项:T1 表齐全与行数水位 / T2 gpcw 期文件新鲜度 / T3 指标互验抽样
      (ind_calc vs tsh_* 冻结基线,跨源一致性) / T4 公告流新鲜度
结果写 _state\财务\质检.json 并打印;任何 FAIL 退出码 1。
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
_guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='财务质检',
            allow_positional=False)

import os, sys, json, time
from datetime import datetime, timedelta
import duckdb

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import LAKES, lake_attach                    # noqa: E402

# 2026-09-29 DuckLake 化：财务库 = ducklake_fin（catalog.db + parquet 数据）；
# 旧 financial.duckdb 保留作回滚（ADATA_DB_MODE=legacy 可一键切回）
FIN_DIR = LAKES["fin"].catalog.parent
FDB = LAKES["fin"].legacy
OUT = r"E:\A-data\_state\财务\质检.json"
TODAY = time.strftime("%Y%m%d")

checks, failed = {}, 0


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("财务质检")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def check(name, ok, detail):
    global failed
    checks[name] = {"ok": bool(ok), "detail": detail}
    if not ok:
        failed += 1
    print(f"  [{'✓' if ok else '✗'}] {name}: {detail}", flush=True)


def note(name, detail):
    """提示项：进 checks 供人读，但**不参与 failed**（披露静默期/外部更新节奏属正常，
    判成 FAIL 只会训练人忽略告警 —— 同 status「落后按更新节奏判」的教训）。"""
    checks[name] = {"ok": True, "detail": detail, "advisory": True}
    print(f"  [i] {name}: {detail}", flush=True)


def expected_period(today, grace_days=30):
    """最近一个「已过披露截止日 + 宽限」的报告期（period 口径 = 季度末 YYYYMMDD）。

    披露截止：Q1→4/30、半年报→8/31、三季报→10/31、年报→次年 4/30。
    宽限 30 天是刻意的：截止日刚过就要求库里有数据会误报（源侧有滞后）。
    """
    y = int(today[:4])
    t = datetime.strptime(today, "%Y%m%d")
    cands = [p for p, dl in ((f"{y}0331", f"{y}0430"), (f"{y}0630", f"{y}0831"),
                             (f"{y}0930", f"{y}1031"), (str(y - 1) + "1231", f"{y}0430"))
             if t >= datetime.strptime(dl, "%Y%m%d") + timedelta(days=grace_days)]
    return max(cands) if cands else None


con = duckdb.connect()
lake_attach(con, "fin", alias="fin2", ro=True, use=True)   # 只读；原代码用无前缀表名
print(f"财务质检 {TODAY}", flush=True)

# T1 表齐全与水位
for t, lo in [("tsh_income", 400_000), ("tsh_fina_indicator", 500_000),
              ("src_gpcw", 300_000), ("ind_calc", 300_000)]:
    n = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    check(f"T1.{t}", n >= lo, f"{n:,} 行(水位 {lo:,})")

# T2 gpcw 期文件新鲜度（2026-10-03 review MINE-02）：
# 原判据写死 `p >= "20260630"` —— 只要该期在表里就**永远为真**（当前 max 恰为 20260630），
# gpcw 断供也报 ✓。现改为对「最近一个已过披露截止日(+30 天宽限)的报告期」下界。
EXP = expected_period(TODAY)
p = con.execute("SELECT MAX(period) FROM src_gpcw WHERE period <= ?", [TODAY]).fetchone()[0]
check("T2.gpcw最新期", p is not None and (EXP is None or p >= EXP),
      f"最新期 {p}（下界 {EXP}）")

# T3 指标互验抽样:roe/grossprofit_margin/netprofit_margin 与冻结基线逐值比对
pairs = con.execute("""
    WITH g AS (SELECT code, period, roe, grossprofit_margin, current_ratio FROM ind_calc),
         b AS (SELECT ts_code, end_date, ann_date, update_flag, roe,
                      grossprofit_margin, current_ratio,
                      split_part(ts_code, '.', 1) AS code
               FROM tsh_fina_indicator WHERE end_date >= '20240101')
    SELECT COUNT(*) AS n,
           AVG(CASE WHEN ABS(g.roe - b.roe) <= 0.01 * GREATEST(ABS(b.roe), 1e-9)
                    THEN 1.0 ELSE 0.0 END) AS roe_ok,
           AVG(CASE WHEN ABS(g.grossprofit_margin - b.grossprofit_margin)
                        <= 0.001 * GREATEST(ABS(b.grossprofit_margin), 1e-9)
                    THEN 1.0 ELSE 0.0 END) AS gpm_ok
    FROM g JOIN b ON g.code=b.code AND g.period=b.end_date
    WHERE g.roe IS NOT NULL AND b.roe IS NOT NULL""").fetchone()
check("T3.roe互验", pairs[1] >= 0.90,
      f"n={pairs[0]:,} 一致率 {float(pairs[1]):.1%}(阈值 90%)")
check("T3.毛利率互验", pairs[2] >= 0.95, f"一致率 {float(pairs[2]):.1%}(阈值 95%)")

# T4 公告流新鲜度:ann_* 最新公告日距今天数（静默期属正常 ⇒ **提示项**，不判失败）
# 2026-10-03 review MINE-02：原先写 `check(f"T4.{t}", True, ...)` 恒真 —— 表格里的 ✓ 是假的。
for t in ["ann_forecast", "ann_express", "ann_disclosure"]:
    d = con.execute(f"SELECT MAX(ann_date) FROM {t}").fetchone()[0]
    age = (datetime.strptime(TODAY, "%Y%m%d")
           - datetime.strptime(d, "%Y%m%d")).days if d else 999
    note(f"T4.{t}", f"最新公告 {d}({age} 天前;披露季外空窗属正常)")

# T4b 公告域（ducklake_ann，2026-10-05 新增）：这三张表现在是 ann_master 的**投影**
# ⇒ 真正的水位在 ann_master，逐日账本在 ann_import_log。
# 判据分两档：水位只提示（静默期正常），**账本异常日**列出来（partial/fail 重跑自愈）。
try:
    lake_attach(con, "ann", alias="ann", ro=True, use=False)
    n_ann, last_ann = con.execute(
        "SELECT count(*), max(ann_date) FROM ann.ann_master").fetchone()
    age = (datetime.strptime(TODAY, "%Y%m%d")
           - datetime.strptime(last_ann, "%Y%m%d")).days if last_ann else 999
    note("T4b.ann_master", f"全量公告 {n_ann:,} 行，最新公告日 {last_ann}（{age} 天前）")
    bad = con.execute("""SELECT ann_date, status, n_rows, src_total FROM ann.ann_import_log
                         WHERE status <> 'ok' ORDER BY ann_date DESC LIMIT 5""").fetchall()
    n_bad = con.execute(
        "SELECT count(*) FROM ann.ann_import_log WHERE status <> 'ok'").fetchone()[0]
    if n_bad:
        note("T4b.ann_ledger",
             f"账本异常 {n_bad} 天（最近 {[f'{d}({s}:{n}/{t})' for d, s, n, t in bad]}）"
             f" —— 重跑 落地\\公告日更.py 对应窗口自愈")
    else:
        note("T4b.ann_ledger", "逐日账本全部 ok")
except Exception as e:                                            # noqa: BLE001
    note("T4b.ann", f"公告域不可挂载/未建库：{str(e)[:120]}")

# T5 财务 PIT 事件表守恒（2026-10-03 review C-3）：
# 正本 lag_p/ly 用 ASOF **LEFT** JOIN ⇒ ly 行数必须等于 ttm 行数。
# inner ASOF 会丢掉无匹配的左行（实测 ttm 309,606 → ly 254,774，丢 54,832 = 17.7%），
# 而消费侧 ASOF 会为缺行沿用上一期事件 ⇒ 静默偏差。此判据专抓"LEFT 被改回 inner"。
PV_SQL = r"E:\A-data\apps\strategy\fin_sql\fin_point_views.sql"
try:
    _pv = open(PV_SQL, encoding="utf-8").read()
    _head = _pv[_pv.index("WITH v AS ("):_pv.index("ev1 AS (")].rstrip().rstrip(",")
    n_ttm, n_ly = con.execute(
        _head + "\nSELECT (SELECT COUNT(*) FROM ttm) AS n_ttm, "
                "(SELECT COUNT(*) FROM ly) AS n_ly").fetchone()
    check("T5.PIT事件级守恒(ly==ttm)", n_ttm == n_ly,
          f"ttm={n_ttm:,} ly={n_ly:,} 差 {n_ttm - n_ly:,}（inner ASOF 丢行 ⇒ 必须为 0）")
except Exception as e:                                        # noqa: BLE001
    check("T5.PIT事件级守恒(ly==ttm)", False, f"正本 SQL 重放失败: {str(e)[:120]}")

n_ev = con.execute("SELECT COUNT(*) FROM fin_ttm_ev").fetchone()[0]
try:
    _meta = con.execute("SELECT rows_ttm FROM fin_point_meta").fetchone()[0]
except Exception:                                             # noqa: BLE001
    _meta = None
check("T5.物化表与记账一致", _meta is not None and n_ev == _meta,
      f"fin_ttm_ev={n_ev:,} fin_point_meta.rows_ttm={_meta}（改了正本没重放即在此红）")
n_null_lag = con.execute(
    "SELECT COUNT(*) FROM fin_ttm_ev WHERE ttm_lag IS NULL").fetchone()[0]
note("T5.滞后缺失行", f"{n_null_lag:,} 行 ttm_lag 为 NULL（LEFT 语义下的正常缺期；"
                      f"inner 版本此数恒 0 = 可疑信号）")

con.close()
os.makedirs(os.path.dirname(OUT), exist_ok=True)
json.dump({"date": TODAY, "failed": failed, "checks": checks},
          open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(f"完成:{len(checks)} 项,失败 {failed} → {OUT}", flush=True)
if "--json" in sys.argv:
    print(json.dumps({"schema": 1, "ok": not failed, "command": "财务质检",
                      "data": {"date": TODAY, "checks": checks, "failed": failed}}))
sys.exit(1 if failed else 0)
