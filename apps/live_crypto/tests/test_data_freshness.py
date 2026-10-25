# -*- coding: utf-8 -*-
r"""test_data_freshness.py —— **数据新鲜度守着**的回归（2026-10-25 老板问出来的缺口）。

跑法：`%PY% apps\live_crypto\tests\test_data_freshness.py`

## 缺口是什么

老板问「部署前是本地上传的，部署后呢，策略需要的历史数据怎么解决的」。
查下来：
* **5m 事件引擎（`intraday.py`）零本地库依赖** —— 每轮实时从币安拉 260 根，实测把
  `ADATA_LAKE_ROOT` 指向不存在的路径照常跑（40/40 行情、5.1 秒）；
* **日频（`tick.py` → `strategy_bridge.build_targets`）要读 `ducklake_crypto`**，
  而服务器上那份是**部署时传的快照**（kline 停在 10-22），且缺省按"数据最新日"取
  ⇒ **不守着就会静默拿 3 天前的日线在今天下单**。

## 判据取向

`_check_freshness` 必须：今天/昨天 ⇒ 放行（日频当天日线未收盘属正常）；
≥3 天 ⇒ **抛**。把它改成"永远放行"，本文件必红。
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto.strategy_bridge import _check_freshness  # noqa: E402

PASS = FAIL = 0
TODAY = date(2026, 10, 25)


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _rejects(latest, max_age=1) -> bool:
    try:
        _check_freshness(latest, max_age_days=max_age, today=TODAY)
        return False
    except RuntimeError:
        return True


def main() -> int:
    print("=== F1 新鲜度：今天/昨天放行，过期必拒 ===")
    check("今天（0 天）放行", not _rejects(date(2026, 10, 25)))
    check("昨天（1 天）放行", not _rejects(date(2026, 10, 24)))
    check("3 天前 → 拒绝", _rejects(date(2026, 10, 22)))
    check("2 个月前 → 拒绝", _rejects(date(2026, 9, 1)))

    print("=== F2 容忍天数可配 ===")
    check("max_age=0 ⇒ 昨天也拒", _rejects(date(2026, 10, 24), max_age=0))
    check("max_age=3 ⇒ 3 天前放行", not _rejects(date(2026, 10, 22), max_age=3))

    print("=== F3 非日期不误伤 ===")
    check("None 不抛", not _rejects(None))
    check("字符串不抛", not _rejects("2026-10-01"))

    print("=== F4 报错要能指导处置 ===")
    try:
        _check_freshness(date(2026, 10, 22), max_age_days=1, today=TODAY)
        check("F4 过期时抛错", False, "没有抛")
    except RuntimeError as e:
        msg = str(e)
        check("F4 过期时抛错", True)
        check("F4 报错含'数据过期'", "数据过期" in msg, msg[:60])
        check("F4 报错给出两条处置路径",
              "实盘数据面" in msg and "intraday" in msg, msg[:80])

    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
