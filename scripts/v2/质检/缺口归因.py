# -*- coding: utf-8 -*-
"""差额精确归因(动态):事实层 1min 行数 − 业务层 minute_1_adj 行数 的逐项对平

用法：%PY% scripts\v2\质检\缺口归因.py [--json]（门禁 T8 用；详见 --help）

构成(互斥两类):
    ① NULL 价占位行(源固有,如 2026-09-11)
    ② 有价但该(标的,日)无因子 → build-biz 联表丢弃
判定:① + ② == 事实层行数 − 业务层行数 即完全对平。
(2026-09-21 去硬编码:原 3133/546,588 为 9/18 快照,数据前进后失效)
(2026-09-26 审查 P0-4 重构:包成 main() 纳入 run_all T8——全库对账 ~2 分钟,
 此前只能人工记得跑,"事实层有而业务层缺"的中段缺口靠它兜底)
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
_KNOWN_FLAGS = ('--json',)   # CLI 参数白名单（2026-09-30 审计 P0-2）

import json
import sys
import time

import duckdb

# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 必须在下面 RAW/FAC **之前**（原先插在下方 = NameError，只有真跑才炸）
import sys as _sys_path
_sys_path.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT, ROOT            # noqa: E402
from lakedb import lake_attach                       # noqa: E402  (DEF-20261110-68)

# 业务层(2026-09-28 DuckLake 切换):catalog=SQLite + 数据=parquet,ATTACH 见 main
RAW = FACT_ROOT.as_posix() + "/1min/**/*.parquet"
FAC = FACT_ROOT.as_posix() + "/adj_factor/*.parquet"

#: DuckDB 溢写目录（DEF-20261110-69 / -79）：根跟着 `路径.ROOT`，不再写死 `E:/A-data`。
_SPILL = (ROOT / "_tmp" / "duck_spill").as_posix()
(ROOT / "_tmp" / "duck_spill").mkdir(parents=True, exist_ok=True)


_LAST_NOTES: list[str] = []   # run_all 归档 notes 载体（见 _run_all_entry）
#: T8 的 PENDING 标记（DEF-20261019-05）：残差全部由「事实层领先、派生尚未跑到该日」解释时置位，
#: `_run_all_entry` 据此返回 WARN（**不是 PASS**）—— 不算红，但必须在读数里看得见。
_LAST_PENDING: list[str] = []


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup

_LOG = _日志setup("缺口归因")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main(as_json=False):
    t0 = time.time()
    con = duckdb.connect()
    con.execute("SET threads=6")
    # 2026-11-11 · DEF-20261110-69：20GB → **4GB**。本机 31.4GB、红线 85% ≈ 26.7GB ⇒
    # 一个顶格 20GB 的连接再配任何第二个重连接就逼近红线（这是本单的原始动机）。
    # CAST 等值连接不靠顶格内存顶，靠下面 temp_directory 溢写（缺内存时优雅降级为落盘）。
    con.execute("SET memory_limit='4GB'")
    con.execute("SET preserve_insertion_order=false")
    # 溢写目录（2026-10-01 全项目 review #52）：本脚本对事实层全量 35.4 亿行做
    # `CAST(trade_time AS DATE)` 等值连接（无日期预过滤），改前 20GB 顶格却**没有** temp_directory
    # —— 内存压力下直接 OutOfMemory（不是优雅降级），在日更与快照/其它任务并发时最先崩。
    # 按硬约束 8「长时间窗口排序必须配 temp_directory 溢写」补上（与 _common.py 同口径）。
    # ⚠️ 路径不再写死盘符：沿用仓库既有 `_tmp/duck_spill` 约定，根跟着 `路径.ROOT`（容器里也在仓内）。
    con.execute(f"SET temp_directory='{_SPILL}'")

    n_all = con.execute(f"SELECT COUNT(*) FROM read_parquet('{RAW}')").fetchone()[0]
    n_nullp = con.execute(
        f"SELECT COUNT(*) FROM read_parquet('{RAW}') "
        f"WHERE open IS NULL OR close IS NULL").fetchone()[0]
    n_nofac, codes, pairs = con.execute(f"""
        WITH fac AS (SELECT DISTINCT ts_code,
                            CAST(strptime(trade_date, '%Y%m%d') AS DATE) AS d
                       FROM read_parquet('{FAC}'))
        SELECT COUNT(*), COUNT(DISTINCT m.ts_code),
               COUNT(DISTINCT m.ts_code || '|' || CAST(CAST(m.trade_time AS DATE) AS VARCHAR))
          FROM read_parquet('{RAW}') m
          LEFT JOIN fac f ON m.ts_code = f.ts_code AND CAST(m.trade_time AS DATE) = f.d
         WHERE m.open IS NOT NULL AND m.close IS NOT NULL AND f.d IS NULL""").fetchone()

    lake_attach(con, "biz", ro=True)
    n_adj = con.execute("SELECT COUNT(*) FROM biz.minute_1_adj").fetchone()[0]
    # 第三桶(2026-09-27):build-biz 过滤的"不可能值"(价<=0/vol<0),台账按 码×日×问题 记账
    has_qe = con.execute("SELECT COUNT(*) FROM duckdb_tables() WHERE database_name='biz' "
                         "AND table_name='quality_events'").fetchone()[0] > 0
    n_bad = (con.execute("SELECT COUNT(*) FROM biz.quality_events "
                         "WHERE layer='minute_1_adj'").fetchone()[0] if has_qe else 0)

    diff = n_all - n_adj
    comp = n_nullp + n_nofac + n_bad
    print(f"事实层 1min      : {n_all:,} 行")
    print(f"业务层 minute_1_adj: {n_adj:,} 行")
    print(f"差额             : {diff:,} 行")
    print(f"差额构成         : NULL价占位 {n_nullp:,} + 无因子 {n_nofac:,} + 不可能值(台账) {n_bad:,}"
          f" = {comp:,} 行"
          f" / {codes} 只标的 / {pairs:,} 个(标的,日期)组合")
    matched = comp == diff
    print(f"对账判定         : {'✓ 完全对平' if matched else f'✗ 未对平,残差 {diff - comp:+,}'}"
          f"  ({time.time() - t0:.0f}s)")
    # 🔴 2026-10-27（缺陷单 DEF-20261019-05）：**残差先分「未到派生时点」与「真缺口」**。
    #   病：23:00 质检档早于派生族（01:30）⇒ 事实层已经进了当天、业务层还没 build-biz ⇒
    #   残差 = 该日整日行数，T8 每晚结构性红；而派生**真失败**的那晚读数一模一样。
    #   口径 = `_派生时点.classify_lag`（落后 ≥2 切片 ⇒ FAIL；派生已跑过该日仍落后 ⇒ FAIL；
    #   只有"落后 1 天 + 派生确实还没跑" ⇒ PENDING ⇒ 本域记 WARN）。
    _LAST_PENDING.clear()
    pending = False
    if not matched:
        try:
            from _派生时点 import classify_lag, derive_last_success_days
            _biz_day = con.execute(
                "SELECT MAX(strftime(trade_date, '%Y-%m-%d')) FROM biz.import_log "
                "WHERE freq='1min'").fetchone()[0]
            from pathlib import Path as _P
            from 路径 import FACT_ROOT as _FR
            _slices = sorted(p.stem for p in (_FR / "1min").glob("*/*.parquet")
                             if p.stem.count("-") == 2)
            _fact_day = _slices[-1] if _slices else ""
            _st = classify_lag(_fact_day, _biz_day or "",
                               slices_after=sum(1 for d in _slices if d > (_biz_day or "")),
                               derive_days=derive_last_success_days())
            if _st["state"] == "PENDING":
                pending = True
                _LAST_PENDING.append(f"PENDING（未到派生时点）：残差 {diff - comp:+,} 行；{_st['why']}")
                print(f"判定             : [PENDING] {_st['why']}")
            else:
                print(f"判定             : [FAIL] {_st['why']}")
        except Exception as _e:                                    # noqa: BLE001
            # 判定链本身出错 ⇒ **保持 FAIL**（fail-closed：判不了就不许当"没到点"）
            print(f"判定             : [FAIL] 派生时点判定不可用（{type(_e).__name__}: "
                  f"{str(_e)[:80]}）⇒ 按未对平处理")
    # 2026-10-01（全项目 review #67）：把关键数字回填给 run_all 的归档 notes ——
    # 此前 T8 的 `_run_all_entry` 恒返回空 notes，归档档里 T8 FAIL 只有"FAIL"没有原因，
    # 事后无法归因（其余 T 模块都给了 notes）。
    _LAST_NOTES.clear()
    _LAST_NOTES.append(
        f"事实层 {n_all:,} - 业务层 {n_adj:,} = {diff:,}；构成 NULL价 {n_nullp:,} + "
        f"无因子 {n_nofac:,} + 不可能值 {n_bad:,} = {comp:,}"
        + ("" if matched else f"；✗ 残差 {diff - comp:+,}")
    )
    _LAST_NOTES.extend(_LAST_PENDING)

    rows = con.execute(f"""
        WITH fac AS (SELECT DISTINCT ts_code,
                            CAST(strptime(trade_date, '%Y%m%d') AS DATE) AS d
                       FROM read_parquet('{FAC}'))
        SELECT m.ts_code, COUNT(*) AS n,
               MIN(CAST(m.trade_time AS DATE)) AS d0, MAX(CAST(m.trade_time AS DATE)) AS d1
          FROM read_parquet('{RAW}') m
          LEFT JOIN fac f ON m.ts_code = f.ts_code AND CAST(m.trade_time AS DATE) = f.d
         WHERE m.open IS NOT NULL AND m.close IS NOT NULL AND f.d IS NULL
         GROUP BY 1 ORDER BY n DESC LIMIT 10""").fetchall()
    print("无因子分布(前 10 只):")
    for x in rows:
        print(f"   {x[0]:<12}{x[1]:>8,} 行   {x[2]} ~ {x[3]}")
    con.close()
    if as_json or "--json" in sys.argv:
        print(json.dumps({
            "schema": 1, "ok": matched, "command": "缺口归因",
            "data": {"fact_rows": n_all, "biz_rows": n_adj, "delta": diff,
                     "null_price": n_nullp, "no_factor": n_nofac, "invalid_value": n_bad,
                     "matched": matched, "elapsed_s": round(time.time() - t0)},
        }, ensure_ascii=False))
    return matched


def _run_all_entry():
    """run_all T8 入口:返回 (verdict, notes) 元组。

    notes 由 `main()` 写入 `_LAST_NOTES`（见其内注释）—— 2026-10-01 全项目 review #67
    修复「归档丢 FAIL 原因」：此前恒返回 `[]`，T8 FAIL 的归档档事后无法归因。
    """
    ok = main()
    # DEF-20261019-05：残差若全部由「事实层领先、派生未跑到该日」解释 ⇒ WARN（不是 PASS、不是 FAIL）
    if not ok and _LAST_PENDING:
        return "WARN", list(_LAST_NOTES)
    return ("PASS" if ok else "FAIL"), list(_LAST_NOTES)


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='缺口归因',
                allow_positional=False)
    ok = main()
    sys.exit(0 if ok else 1)
