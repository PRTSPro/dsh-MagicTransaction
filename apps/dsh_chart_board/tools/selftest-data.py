#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""selftest-data.py —— 判据 2：看板返回的 bar 与 lake 只读 SQL **逐位**对拍。

前置：先跑 `node apps/dsh_chart_board/tools/selftest-host.mjs`，它会落盘
      `工作区\K线看板实现_20261112\_evidence\bars_dump.json`（48 根 BTCUSDT@1h，end=2026-11-08 00:00 UTC）。

判据：
  1) 48 根 bar 的时间戳集合与 SQL 完全一致（多一根/少一根都判红）；
  2) open/high/low/close/volume/quote_volume 全部逐位相等（CSV 往返不引入误差，
     严格用 == 比；若出现不等，打印最大差值与可疑行）；
  3) 随机抽 3 根打印两边的数（判据要求的"贴两边数"）。

只读：lakedb.lake_attach(con, 'crypto', ro=True)。

退出码：0 一致 / 1 不一致 / 2 证据缺失。
"""
from __future__ import annotations

import json
import os
import random
import sys
from pathlib import Path

# 仓根由本文件位置推出（不写盘符字面量 —— 门禁「跨盘一致性」D1 判红，口径见 scripts\v2\路径.py）
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "v2"))

# 证据目录：默认本次实现轮的任务目录；换轮次用环境变量 CHART_BOARD_EVIDENCE 覆盖
EVID = Path(os.environ.get("CHART_BOARD_EVIDENCE") or (ROOT / "工作区" / "K线看板实现_20261112" / "_evidence"))
DUMP = EVID / "bars_dump.json"


def main() -> int:
    if not DUMP.exists():
        print(f"[SKIP] 证据缺失：{DUMP}（先跑 tools/selftest-host.mjs）")
        return 2

    dump = json.loads(DUMP.read_text(encoding="utf-8"))
    bars = dump["bars"]
    symbol = dump["symbol"]
    freq = dump["freq"]
    if not bars:
        print("[FAIL] dump 里没有 bar")
        return 1

    import duckdb
    from lakedb import lake_attach  # type: ignore

    first_ms = bars[0]["t"]
    last_ms = bars[-1]["t"]

    def to_ts(ms: int) -> str:
        import datetime as _dt

        return _dt.datetime.fromtimestamp(ms / 1000, _dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    start_ts = to_ts(first_ms)
    end_ts = to_ts(last_ms)

    con = duckdb.connect()
    lake_attach(con, "crypto", ro=True, use=False)
    rows = con.execute(
        """
        SELECT ts, open, high, low, close, volume, quote_volume
        FROM crypto.kline
        WHERE symbol = ? AND freq = ?
          AND ts >= CAST(? AS TIMESTAMP) AND ts <= CAST(? AS TIMESTAMP)
        ORDER BY ts
        """,
        [symbol, freq, start_ts, end_ts],
    ).fetchall()
    con.close()

    def key(ts: str) -> str:
        return str(ts)[:19]

    sql_by_ts = {key(r[0]): r for r in rows}
    dump_by_ts = {to_ts(b["t"]): b for b in bars}

    missing_in_sql = sorted(set(dump_by_ts) - set(sql_by_ts))
    missing_in_dump = sorted(set(sql_by_ts) - set(dump_by_ts))
    print(f"对拍：{symbol}@{freq}  {start_ts} ~ {end_ts}")
    print(f"  bar 数：dump={len(dump_by_ts)}  sql={len(sql_by_ts)}")
    ok = True
    if missing_in_sql:
        print(f"  [FAIL] dump 有而 SQL 没有：{missing_in_sql[:5]}")
        ok = False
    if missing_in_dump:
        print(f"  [FAIL] SQL 有而 dump 没有：{missing_in_dump[:5]}")
        ok = False

    fields = [("o", 1), ("h", 2), ("l", 3), ("c", 4), ("v", 5), ("qv", 6)]
    worst = 0.0
    worst_where = None
    bad_rows = []
    for ts, b in dump_by_ts.items():
        r = sql_by_ts.get(ts)
        if r is None:
            continue
        for name, idx in fields:
            left = float(b[name])
            right = float(r[idx])
            diff = abs(left - right)
            if diff > worst:
                worst, worst_where = diff, (ts, name, left, right)
            if left != right:
                bad_rows.append((ts, name, left, right, diff))

    print(f"  逐位相等：{'是' if not bad_rows else '否'}（最大绝对差 {worst:.12g}）")
    if worst_where is not None and worst > 0:
        ts, name, left, right = worst_where
        print(f"    最大差在 {ts} 字段 {name}: dump={left!r} sql={right!r}")
    if bad_rows:
        ok = False
        for row in bad_rows[:5]:
            print(f"    [FAIL] {row[0]} {row[1]}: dump={row[2]!r} sql={row[3]!r} diff={row[4]:.3e}")

    # 判据要求：随机抽 3 根贴两边数
    rnd = random.Random(20261112)
    picks = sorted(rnd.sample(sorted(dump_by_ts), 3))
    print("  抽样 3 根（dump | sql）：")
    print("    " + "-" * 96)
    print(f"    {'ts':<20}{'字段':<6}{'看板返回':>18}{'lake SQL':>18}{'差':>12}")
    for ts in picks:
        b = dump_by_ts[ts]
        r = sql_by_ts.get(ts)
        for name, idx in fields:
            left = float(b[name])
            right = float(r[idx]) if r else float("nan")
            print(f"    {ts:<20}{name:<6}{left:>18.10g}{right:>18.10g}{abs(left-right):>12.1e}")
        print("    " + "-" * 96)

    print("\n" + ("ALL PASS" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
