# -*- coding: utf-8 -*-
"""DEF-20261024-06：对账窗口必须**本地与交易所同源**（不许一边 2 天、一边全历史）。

病例（2026-10-23 实测）：容器长期 unhealthy，`reconcile.json` 恒 `ANOMALIES_FOUND(3)` ——
2 笔 BTCUSDT 成交（trade_id 550012337/338）被判 `MISSING_ORDER`。改按 2 天窗口拉成交后，
那两笔**在交易所侧完好存在** ⇒ 旧对账的 1 天窗口把它们排除在外了。

变红方式：
- 把 `reconcile_window_since` 的 days 改错（如写死 1）⇒ 第 3 条红（窗口太窄，2 天前的成交被排除）；
- 把 `days` 写成负数 / 0 ⇒ 第 1 条红（起点不早于 now）；
- 把 `intraday._win` 改回硬编码（不再调本函数）⇒ 第 4 条红（两处又分开算）。
"""
from __future__ import annotations

import datetime as _dt
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO / "apps"))

from live_crypto.intraday import reconcile_window_since as f   # noqa: E402

PASS = FAIL = SKIP = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {desc}")
    else:
        FAIL += 1
        print(f"  FAIL  {desc}  {detail}")


def main() -> int:
    print("== 对账窗口：本地与交易所必须同源 ==")
    now = _dt.datetime(2026, 10, 24, 12, 0, 0, tzinfo=_dt.timezone.utc)

    w2 = f(2, now=now)
    w1 = f(1, now=now)

    # ① 形状 + 起点必须早于 now
    ok("2 天窗返回 ISO 秒级字符串", len(w2) == 19 and w2[4] == "-" and w2[10] == "T", w2)
    ok("2 天窗起点早于 now", w2 < now.strftime("%Y-%m-%dT%H:%M:%S"), w2)

    # ② 精确值：2026-10-24T12:00 − 2d = 2026-10-22T12:00
    ok("2 天窗精确 = 2026-10-22T12:00:00", w2 == "2026-10-22T12:00:00", w2)
    ok("1 天窗精确 = 2026-10-23T12:00:00", w1 == "2026-10-23T12:00:00", w1)

    # ③ 关键：那两笔成交在 2026-10-23T08:44:22 —— 1 天窗**够不到**，2 天窗**够得到**
    trade_ts = "2026-10-23T08:44:22"
    ok("1 天窗会把 10-23T08:44 的成交排除在外（这正是原 bug）", trade_ts < w1,
       f"{trade_ts} vs {w1}")
    ok("2 天窗能覆盖 10-23T08:44 的成交", trade_ts >= w2, f"{trade_ts} vs {w2}")

    # ④ 同源：`intraday` 里必须调本函数，不许再硬编码
    src = (_REPO / "apps" / "live_crypto" / "intraday.py").read_text(encoding="utf-8",
                                                                   errors="replace")
    ok("intraday 调 reconcile_window_since（单一来源）", "reconcile_window_since(" in src)
    ok("intraday 里不再有硬编码的 timedelta(days=2) 窗口",
       'timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%S")' not in src)

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
