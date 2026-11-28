# -*- coding: utf-8 -*-
"""PIT 池装配容差的回归（`sources.pit_absent_symbols`）。

判据（4 例，能变红）：
  M1 全部存在 ⇒ 返回空（不放行任何标的）；
  M2 部分不存在 ⇒ 只返回不存在的那些，且**保持传入顺序**；
  M3 全部不存在 ⇒ 全量返回；
  M4 负对照：`freq` 不同 ⇒ 判定随 freq 变（4h 有、1d 没有的标的必须被认出）。

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\strategy\\tests\\test_crypto_pit_missing.py`
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import duckdb  # noqa: E402

from strategy.sources import pit_absent_symbols  # noqa: E402

_PASS: list[int] = [0]
_FAIL: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        _PASS[0] += 1
        print(f"[PASS] {name}")
    else:
        _FAIL.append(name)
        print(f"[FAIL] {name}  {detail}")


def make_con(rows: list[tuple[str, str]]) -> duckdb.DuckDBPyConnection:
    """合成最小 `crypto.kline`（只用到 symbol/freq 两列）。"""
    con = duckdb.connect()
    con.execute("CREATE SCHEMA crypto")
    con.execute("CREATE TABLE crypto.kline(symbol VARCHAR, freq VARCHAR)")
    if rows:
        vals = ",".join("('" + r[0] + "','" + r[1] + "')" for r in rows)
        con.execute("INSERT INTO crypto.kline VALUES " + vals)
    return con


def main() -> int:
    # M1 全部存在
    con = make_con([("AAA", "4h"), ("BBB", "4h"), ("CCC", "4h")])
    got = pit_absent_symbols(con, ["AAA", "BBB"], "4h")
    ok("M1 全部存在 ⇒ 空（不放行）", got == [], f"{got}")

    # M2 部分不存在、保序
    got = pit_absent_symbols(con, ["ZZZ", "AAA", "YYY"], "4h")
    ok("M2 只返回不存在的那些且保序", got == ["ZZZ", "YYY"], f"{got}")

    # M3 全部不存在
    got = pit_absent_symbols(con, ["X1", "X2"], "4h")
    ok("M3 全部不存在 ⇒ 全量返回", got == ["X1", "X2"], f"{got}")

    # M4 freq 敏感：只有 1d 有
    con2 = make_con([("ONLYDAY", "1d")])
    ok("M4a 只落 1d 的标的在 4h 下算「不存在」",
       pit_absent_symbols(con2, ["ONLYDAY"], "4h") == ["ONLYDAY"])
    ok("M4b 同一标的在 1d 下算「存在」（判定随 freq 变，不是恒真）",
       pit_absent_symbols(con2, ["ONLYDAY"], "1d") == [])

    print(f"=== PASS={_PASS[0]} FAIL={len(_FAIL)} ===")
    if _FAIL:
        print("FAILED: " + "; ".join(_FAIL))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
