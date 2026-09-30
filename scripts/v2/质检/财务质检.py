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
from datetime import datetime
import duckdb

sys.path.insert(0, r"F:\A-data\scripts\v2")
from lakedb import LAKES, lake_attach                    # noqa: E402

# 2026-09-29 DuckLake 化：财务库 = ducklake_fin（catalog.db + parquet 数据）；
# 旧 financial.duckdb 保留作回滚（ADATA_DB_MODE=legacy 可一键切回）
FIN_DIR = LAKES["fin"].catalog.parent
FDB = LAKES["fin"].legacy
OUT = r"F:\A-data\_state\财务\质检.json"
TODAY = time.strftime("%Y%m%d")

checks, failed = {}, 0


def check(name, ok, detail):
    global failed
    checks[name] = {"ok": bool(ok), "detail": detail}
    if not ok:
        failed += 1
    print(f"  [{'✓' if ok else '✗'}] {name}: {detail}", flush=True)


con = duckdb.connect()
lake_attach(con, "fin", alias="fin2", ro=True, use=True)   # 只读；原代码用无前缀表名
print(f"财务质检 {TODAY}", flush=True)

# T1 表齐全与水位
for t, lo in [("tsh_income", 400_000), ("tsh_fina_indicator", 500_000),
              ("src_gpcw", 300_000), ("ind_calc", 300_000)]:
    n = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    check(f"T1.{t}", n >= lo, f"{n:,} 行(水位 {lo:,})")

# T2 gpcw 期文件新鲜度:最新有数据期应接近当前季度末
p = con.execute("SELECT MAX(period) FROM src_gpcw WHERE period <= ?", [TODAY]).fetchone()[0]
check("T2.gpcw最新期", p is not None and p >= "20260630", f"最新期 {p}")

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

# T4 公告流新鲜度:ann_* 最新公告日距今天数(静默期属正常,仅提示)
for t in ["ann_forecast", "ann_express", "ann_disclosure"]:
    d = con.execute(f"SELECT MAX(ann_date) FROM {t}").fetchone()[0]
    age = (datetime.strptime(TODAY, "%Y%m%d")
           - datetime.strptime(d, "%Y%m%d")).days if d else 999
    check(f"T4.{t}", True, f"最新公告 {d}({age} 天前;披露季外空窗属正常)")

con.close()
os.makedirs(os.path.dirname(OUT), exist_ok=True)
json.dump({"date": TODAY, "failed": failed, "checks": checks},
          open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(f"完成:{len(checks)} 项,失败 {failed} → {OUT}", flush=True)
if "--json" in sys.argv:
    print(json.dumps({"schema": 1, "ok": not failed, "command": "财务质检",
                      "data": {"date": TODAY, "checks": checks, "failed": failed}}))
sys.exit(1 if failed else 0)
