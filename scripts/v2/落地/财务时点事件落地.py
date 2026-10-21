# -*- coding: utf-8 -*-
r"""财务时点事件落地 —— 把口径正本 fin_point_views.sql 物化进 ducklake_fin。

用法：%PY% scripts\v2\落地\财务时点事件落地.py [--dry-run] [--json] [--out DIR]

口径正本：apps/strategy/fin_sql/fin_point_views.sql（视图形态，事件溯源 PIT）。
本脚本 = 正本重放（VIEW→TABLE 关键字替换，不做任何口径改写）：
  tsh_income/tsh_balancesheet 版本流 → fin_ttm_ev / fin_share_ev 事件表 + fin_point_meta 水位。

为什么物化（2026-09-28 直连改造定版）：
  - 事件 = 「公告当时已知」的不可变事实，新更正只追加新事件、不改写旧事件 →
    物化不破坏可重放性（与"清洗规则可重放"分层原则一致）；
  - 纯视图形态每次现算 ~45s（ASOF 链 × 字符串键排序），物化后消费侧零重复算力。
触发时机：**财务日更/落地之后必须重跑**（消费侧 dblink.check_point_freshness 按
水位守门，过期即报错，绝不静默用旧口径）。运行前确认无其他财务库写入方（写时独占）。

SQL 编排脚本（同 派生频率落地.py 家族；口径变更一律改正本 SQL，勿在此处改算式）。
"""
_KNOWN_FLAGS = ("--dry-run", "--json", "--out")   # CLI 参数白名单（2026-09-30 审计 P0-2；--out 2026-10-18 加）

import sys
import time

import duckdb

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import LAKES, lake_attach, notify_backup                    # noqa: E402

# 2026-09-29 DuckLake 化：财务库 = ducklake_fin；旧 financial.duckdb 留作回滚
FIN_DIR = LAKES["fin"].catalog.parent
FIN_DB = LAKES["fin"].legacy
LAKE_CATALOG = r"E:/A-data/ducklake/catalog.db"
LAKE_DATA = r"E:/A-data/ducklake/data"
POINT_VIEWS_SQL = r"E:\A-data\apps\strategy\fin_sql\fin_point_views.sql"

# 资源纪律（AGENTS.md 硬约束 8）：温和上限
MEM_LIMIT = "4GB"
THREADS = 4


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("财务时点事件落地")


def main() -> None:
    sql = open(POINT_VIEWS_SQL, encoding="utf-8").read()
    # 正本重放：视图 → fin2 内物化表（限定 catalog 名，避免落进内存库）
    sql = (sql
           .replace("CREATE OR REPLACE VIEW fin_ttm_ev AS",
                    "CREATE OR REPLACE TABLE fin2.fin_ttm_ev AS")
           .replace("CREATE OR REPLACE VIEW fin_share_ev AS",
                    "CREATE OR REPLACE TABLE fin2.fin_share_ev AS"))

    con = duckdb.connect()
    con.execute(f"SET memory_limit='{MEM_LIMIT}'; SET threads={THREADS}")
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    # 🔴 `--out <dir>`（2026-10-18 加）：把产物物化到**别处**的 DuckLake 目录，供 **J3
    #   「业务层可从原始层+事实层重建」** 的逐值对拍用（不覆盖生产库）。
    #   不传 ⇒ 与改前逐字节相同（照旧写 `ducklake_fin`）。
    #   ⚠️ 它只重建 **fin 的两张事件表**；输入仍读在役 `biz` 的财务九表 ——
    #   即"fin 的可重建性"以 `biz` 的财务表可重建为前提（后者是 J3 的 biz 域，35 亿行只能抽样日）。
    _argv = list(_sys_cli.argv)
    _out = _argv[_argv.index("--out") + 1] if "--out" in _argv and _argv.index("--out") + 1 < len(_argv) else None
    if _out:
        from pathlib import Path as _Path
        _o = _Path(_out)
        lake_attach(con, "fin", alias="fin2", ro=False, create=True,
                    catalog_override=_o / "catalog.db", data_override=_o / "data")
        print(f"[--out] 物化到临时 lake：{_o}（不碰生产 ducklake_fin）", flush=True)
    else:
        lake_attach(con, "fin", alias="fin2", ro=False)  # DuckLake 写挂载：MVCC，无写时独占
    con.execute(
        f"ATTACH 'ducklake:sqlite:{LAKE_CATALOG}' AS biz "
        f"(DATA_PATH '{LAKE_DATA}', READ_ONLY)")

    t0 = time.perf_counter()
    if "--dry-run" in _sys_cli.argv:
        # 只读预览（2026-09-30 CLI 审计 P1-6）：不执行重放、不写任何数据
        import json as _json
        _wm = con.execute(
            "SELECT greatest((SELECT max(f_ann_date) FROM fin2.tsh_income), "
            "                (SELECT max(f_ann_date) FROM fin2.tsh_balancesheet))").fetchone()[0]
        try:
            _cur = con.execute("SELECT watermark, rows_ttm, rows_share, built_at "
                               "FROM fin2.fin_point_meta").fetchone()
        except Exception:
            _cur = None
        con.close()
        _desc = "未建" if _cur is None else f"{_cur[1]:,}/{_cur[2]:,} 行（水位 {_cur[0]}）"
        print(f"[dry-run] 正本 {POINT_VIEWS_SQL}（{len(sql)} 字符）→ 将重放物化 "
              f"fin2.fin_ttm_ev / fin2.fin_share_ev；tsh_* 水位={_wm}；"
              f"当前事件表={_desc}；未写入任何数据")
        if "--json" in _sys_cli.argv:
            print(_json.dumps({"schema": 1, "ok": True, "command": "财务时点事件落地",
                               "data": {"dry_run": True, "sql_chars": len(sql),
                                        "watermark": _wm,
                                        "current": None if _cur is None else
                                        {"watermark": _cur[0], "rows_ttm": _cur[1],
                                         "rows_share": _cur[2], "built_at": _cur[3]}}}))
        return
    con.execute(sql)
    seconds = time.perf_counter() - t0

    n_ttm, n_share = con.execute(
        "SELECT (SELECT count(*) FROM fin2.fin_ttm_ev), "
        "       (SELECT count(*) FROM fin2.fin_share_ev)").fetchone()
    if n_ttm <= 0 or n_share <= 0:
        con.close()
        raise SystemExit("事件表为空，禁止落库（检查 tsh_* 与正本 SQL）")
    watermark = con.execute(
        "SELECT greatest((SELECT max(f_ann_date) FROM fin2.tsh_income), "
        "                (SELECT max(f_ann_date) FROM fin2.tsh_balancesheet))"
    ).fetchone()[0]
    con.execute("""
        CREATE OR REPLACE TABLE fin2.fin_point_meta AS
        SELECT current_localtimestamp()::VARCHAR AS built_at,
               ? AS watermark,
               ? AS rows_ttm, ? AS rows_share, ? AS seconds
    """, [watermark, n_ttm, n_share, round(seconds, 1)])
    con.close()
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    if "--json" in _sys_cli.argv:
        import json as _json2
        print(_json2.dumps({"schema": 1, "ok": True, "command": "财务时点事件落地",
                           "data": {"watermark": watermark, "rows_ttm": n_ttm,
                                    "rows_share": n_share, "seconds": round(seconds, 1)}}))
    print(f"事件表落地完成：fin_ttm_ev={n_ttm:,}  fin_share_ev={n_share:,}  "
          f"水位={watermark}  耗时={seconds:.1f}s")


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=("--out",), command='财务时点事件落地',
                allow_positional=False)
    _LOG.run(main)