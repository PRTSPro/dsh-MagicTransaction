# -*- coding: utf-8 -*-
r"""门禁判据：**待处理日全集**（DEF-20261026-35）。

为什么单独一条（而不是塞进 `md_tools status`）：
- 实测把 `status` 的中段缺日改成全历史后，**status 从秒级变 29.5s**（215 个月目录在 D 盘逐月
  `read_dir`）⇒ 秒级面板不能背这个成本（"先逼走看门的人"比"看不见"更糟）。
- 所以口径分工：**status 看近 2 个月**（够回答"最近有没有断"）；
  **全历史缺口由本条判**，且它与 `build-biz --auto` 的待处理集合 `P` **同源**（同一个事实两个口径）。

口径（与 `main.rs::cmd_build_biz` 的 P 集合一致）：
    P = 事实层有日文件的日期  −  `biz.import_log` 里 status='ok' 的日期
- 事实层 = `FACT_ROOT/1min/<YYYY-MM>/<YYYY-MM-DD>.parquet`；
- **归档月**（该月有 `data.parquet`，日文件已合并）**跳过并如实计数**（读归档包做逐日对账太慢，
  这是已知限制，不是"这里没问题"）；
- 非归档月**全历史逐日**比对。

退出码：`P` 非空 ⇒ 1（带明细）；否则 0。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO / "scripts" / "v2"))

_YM = re.compile(r"^\d{4}-\d{2}$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def scan_fact_days(fact_root: str) -> tuple[list[str], list[str]]:
    """→ (非归档月的日文件列表, 归档月列表)。只读目录项元数据，不读 parquet。"""
    root = Path(fact_root) / "1min"
    days: list[str] = []
    archived: list[str] = []
    if not root.is_dir():
        return days, archived
    for m in sorted(root.iterdir()):
        if not (m.is_dir() and _YM.match(m.name)):
            continue
        if (m / "data.parquet").exists():
            archived.append(m.name)
            continue
        for f in m.iterdir():
            if f.suffix == ".parquet" and _DAY.match(f.stem):
                days.append(f.stem)
    return days, archived


def imported_days(con) -> set:
    """`biz.import_log` 里**已导入**的日期集合（与 build-biz 的 P 集合同口径）。

    ⚠️ `biz.import_log` 的列是 `freq/trade_date/rows/imported_at/dropped` —— **没有 `status`**
    （那是 `ducklake_crypto.import_log` 的字段）。"有这一行"即"已导入"。
    """
    rows = con.execute(
        "SELECT DISTINCT CAST(trade_date AS VARCHAR) FROM import_log WHERE freq='1min'"
    ).fetchall()
    return {str(r[0])[:10] for r in rows if r[0] is not None}


def archived_month_check(con, fact_root: str, archived: list[str], limit: int = 20) -> dict:
    r"""归档月对账：每月包 `data.parquet` 的 `count(distinct 日期)` vs `import_log` 该月的日数。

    为什么要单独一档（默认不跑）：213 个归档包逐个扫，实测分钟级 —— 适合**一次性核查**，
    不适合常驻判据。默认档只比"非归档月的日文件"。

    ⚠️ 它只能判"这个月**导入了几天**对不上"，判不出"具体缺哪天"（归档包没有逐日文件名）。
    缺日明细要等 `build-biz` 从包内 `trade_date` 反查。
    """
    bad: list[dict] = []
    for ym in archived:
        p = Path(fact_root) / "1min" / ym / "data.parquet"
        if not p.exists():
            continue
        try:
            fact_n = con.execute(
                "SELECT COUNT(DISTINCT CAST(trade_time AS DATE)) FROM read_parquet(?)",
                [str(p).replace("\\", "/")]).fetchone()[0]
            imp_n = con.execute(
                "SELECT COUNT(*) FROM import_log WHERE freq='1min' "
                "AND CAST(trade_date AS VARCHAR) LIKE ?", [ym + "%"]).fetchone()[0]
        except Exception as e:                                          # noqa: BLE001
            bad.append({"ym": ym, "error": f"{type(e).__name__}: {e}"[:120]})
            continue
        if int(fact_n) != int(imp_n):
            bad.append({"ym": ym, "fact_days": int(fact_n), "import_days": int(imp_n),
                        "delta": int(fact_n) - int(imp_n)})
    return {"checked": len(archived), "mismatch_n": len(bad), "mismatch": bad[:limit]}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="待处理日全集（DEF-20261026-35）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--archived", action="store_true",
                    help="额外对账**归档月**（读 data.parquet，分钟级；一次性核查用）")
    ap.add_argument("--limit", type=int, default=30, help="明细最多列几条")
    a = ap.parse_args(argv)

    import duckdb                                                      # noqa: PLC0415
    from lakedb import lake_attach                                     # noqa: PLC0415
    from 路径 import FACT_ROOT                                         # noqa: PLC0415

    fact_days, archived = scan_fact_days(str(FACT_ROOT))
    con = duckdb.connect()
    try:
        lake_attach(con, "biz", ro=True, use=True)
        imp = imported_days(con)
    finally:
        con.close()

    pending = sorted(set(fact_days) - imp)
    out = {
        "fact_days_nonarchived": len(fact_days),
        "archived_months_skipped": archived,
        "import_log_ok_days": len(imp),
        "pending_n": len(pending),
        "pending": pending[: a.limit],
        "note": ("归档月已跳过（无日文件可比）—— 这是已知限制，不是通过；"
                 "非归档月为全历史逐日对账。要核归档月请加 --archived"),
    }
    if a.archived:
        con = duckdb.connect()
        try:
            lake_attach(con, "biz", ro=True, use=True)   # ⚠️ 新连接必须自己 attach，否则 import_log 不可见
            out["archived_check"] = archived_month_check(con, str(FACT_ROOT), archived, a.limit)
        finally:
            con.close()
    arch_bad = int((out.get("archived_check") or {}).get("mismatch_n") or 0)
    ok = not pending and arch_bad == 0
    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": "待处理日全集",
                          "data": out}, ensure_ascii=False))
    else:
        print(f"事实层非归档日 {len(fact_days)} 天 / 归档月 {len(archived)} 个（跳过）"
              f" / import_log ok {len(imp)} 天")
        if pending:
            print(f"✗ 待处理 {len(pending)} 天（事实层有、import_log 无）——"
                  f" `build-biz --auto` 会去补：{pending[:a.limit]}")
        else:
            print("✓ 非归档月全历史无待处理日")
        if a.archived:
            ac = out.get("archived_check") or {}
            if ac.get("mismatch_n"):
                print(f"✗ 归档月对账 {ac['mismatch_n']}/{ac['checked']} 个月不一致："
                      f"{ac.get('mismatch')}")
            else:
                print(f"✓ 归档月对账 {ac.get('checked')} 个月，日期数全部一致")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
