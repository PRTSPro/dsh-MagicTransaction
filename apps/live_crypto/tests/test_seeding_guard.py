# -*- coding: utf-8 -*-
r"""`test_seeding_guard.py` —— SEEDING 三条判据的回归（2026-12-07，Stage 5）。

覆盖：
  A. `_seed_made_progress` 的**净增量**判据 —— 三条历史负例 + 两条正例 + 一条 fail-closed；
     其中 A3 是**本轮事故形态**（`pages=6 / bars=6409` 但 `min` 与 `rows` 都不变）：
     **旧实现 `pages>0 or bars>0` 会判 True**，本用例就是钉死这个漏洞的红灯。
  B. `_short_kind` 的形态判别 —— `HOLE` 允许 drop，`RANGE_TOO_SHORT` 不许 drop。
  C. `_seeding_record` 对 `RANGE_TOO_SHORT` 必须给 `SEED_FAILED` 且在 reason 里点名。

跑法：`%PY% apps\live_crypto\tests\test_seeding_guard.py`（rc=0 全绿 / rc=1 有红）。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
_APPS = Path(__file__).resolve().parents[2]
if str(_APPS) not in sys.path:
    sys.path.insert(0, str(_APPS))

from live_crypto import bars_cache, monitor  # noqa: E402

_N = [0, 0]


def ok(name: str, cond: bool, detail=None) -> None:
    _N[0] += 1
    if cond:
        print(f"  [PASS] {name}")
    else:
        _N[1] += 1
        print(f"  [FAIL] {name}  {detail if detail is not None else ''}")


def seg_a() -> None:
    print("\n== A `_seed_made_progress`：只认净增量 ==")
    prog = monitor._seed_made_progress
    # A1 2026-11-12 BAD_SYMBOL：一页都没拉到
    ok("A1 11-12 形态（pages=0/bars=0/min 0→0）必须判 False",
       prog({"pages": 0, "bars": 0, "min_before": 0, "min_after": 0,
             "rows_before": 0, "rows_after": 0}) is False)
    # A2 2026-11-16：缓存残留旧标的，min_after>0 但零进展
    ok("A2 11-16 形态（min 1925→1925>0 零进展）必须判 False",
       prog({"pages": 0, "bars": 0, "min_before": 1925, "min_after": 1925,
             "rows_before": 229702, "rows_after": 229702}) is False)
    # A3 🔴 2026-12-07 空转：删 6409 行又拉回 6409 行
    case = {"pages": 6, "bars": 6409, "min_before": 1925, "min_after": 1925,
            "rows_before": 229702, "rows_after": 229702}
    ok("A3 12-07 空转形态（pages=6/bars=6409 但净增 0）必须判 False",
       prog(case) is False)
    old = bool(int(case["pages"]) > 0 or int(case["bars"]) > 0
               or int(case["min_after"]) > int(case["min_before"]))
    ok("A3b 证明这条用例**能钉死旧实现**（旧判据在 A3 上会判 True）", old is True)
    # A4/A5 正例
    ok("A4 正例：min 1900→1925 ⇒ True",
       prog({"pages": 1, "bars": 25, "min_before": 1900, "min_after": 1925,
             "rows_before": 100, "rows_after": 125}) is True)
    ok("A5 正例：min 不变但总行数增加 ⇒ True",
       prog({"pages": 1, "bars": 50, "min_before": 2400, "min_after": 2400,
             "rows_before": 1000, "rows_after": 1050}) is True)
    # A6 fail-closed：拿不到净增量读数 ⇒ 不许判"有进展"
    ok("A6 fail-closed：缺 rows_* 且 min 不变 ⇒ False",
       prog({"pages": 6, "bars": 6409, "min_before": 1925, "min_after": 1925}) is False)


def _mk_cache(p: Path, *, sym: str, n: int, first_ms: int, bar_ms: int) -> None:
    rows = [{"ts_code": sym, "time": pd.Timestamp(first_ms + i * bar_ms, unit="ms"),
             "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "vol": 1.0,
             "amount": 1.0, "taker_buy_quote": 0.5} for i in range(n)]
    pd.DataFrame(rows).to_parquet(p, index=False)


def seg_b() -> None:
    print("\n== B `_short_kind`：洞 vs 上架太晚 ==")
    need = bars_cache.need_for_live("4h")
    bar_ms = int(need["bar_ms"])
    now_ms = 1_796_600_000_000                      # 固定时钟，读数可复算
    end_ms = bars_cache.last_closed_open_ms(now_ms, bar_ms=bar_ms)
    need_start = end_ms - (int(need["min_bars"]) - 1) * bar_ms
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "bars_cache_4h.parquet"
        # 造三只：HOLE（**跨度完整**：首根正好在要求起点、末根在 end，但中间只有 98 根）、
        #         RANGE（首根晚 30 天）、缺一只
        hole = [{"ts_code": "HOLEUSDT", "time": pd.Timestamp(need_start, unit="ms"),
                 "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0,
                 "vol": 1.0, "amount": 1.0, "taker_buy_quote": 0.5}]
        for i in range(99):
            hole.append({"ts_code": "HOLEUSDT",
                         "time": pd.Timestamp(end_ms - i * bar_ms, unit="ms"),
                         "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0,
                         "vol": 1.0, "amount": 1.0, "taker_buy_quote": 0.5})
        rng = []
        for i in range(100):
            rng.append({"ts_code": "RANGEUSDT",
                        "time": pd.Timestamp(end_ms - 30 * 86_400_000 - i * bar_ms, unit="ms"),
                        "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0,
                        "vol": 1.0, "amount": 1.0, "taker_buy_quote": 0.5})
        pd.DataFrame(hole + rng).to_parquet(p, index=False)
        kinds = monitor._short_kind(p, "4h", need,
                                    ["HOLEUSDT", "RANGEUSDT", "MISSINGUSDT"], now_ms=now_ms,
                                    exhausted={"RANGEUSDT"})
        ok("B1 跨度够但根数不足 ⇒ HOLE", kinds.get("HOLEUSDT") == "HOLE", kinds)
        ok("B2 首根晚 **且** 源侧有穷尽标记 ⇒ RANGE_TOO_SHORT（可跳过）",
           kinds.get("RANGEUSDT") == "RANGE_TOO_SHORT", kinds)
        ok("B3 缓存里没有 ⇒ EMPTY", kinds.get("MISSINGUSDT") == "EMPTY", kinds)
        # 🔴 B3b 判据 ③ 的负例：**同样首根晚、但没有源侧证据**（可能只是缓存被截断）
        #    ⇒ 必须落在 LATE_UNCONFIRMED（不跳过、照常判红），不许当成"物理不可达"放过。
        kinds2 = monitor._short_kind(p, "4h", need,
                                     ["HOLEUSDT", "RANGEUSDT", "MISSINGUSDT"], now_ms=now_ms)
        ok("B3b 首根晚但无源侧证据 ⇒ LATE_UNCONFIRMED（不跳过）",
           kinds2.get("RANGEUSDT") == "LATE_UNCONFIRMED", kinds2)
        # B4 判据边界自证：RANGE 的首根确实晚于 need_start
        _first = pd.Timestamp(end_ms - 30 * 86_400_000, unit="ms").value // 10 ** 6
        ok("B4 边界自证：RANGE 首根 > need_start", int(_first) > int(need_start),
           (_first, need_start))


def seg_c() -> None:
    print("\n== C `_seeding_record`：RANGE_TOO_SHORT 必须 SEED_FAILED 且点名 ==")
    info = {"needed": True, "ok": False, "interval": "4h", "need_bars": 2400,
            "min_before": 1925, "min_after": 1925, "n_short_before": 3,
            "n_short_after": 3, "pages": 6, "bars": 6409, "seconds": 7.4,
            "partial": False, "errors": {}, "rows_before": 229702, "rows_after": 229702,
            "range_too_short": ["AIAUSDT", "RAVEUSDT", "BEATUSDT"],
            "n_range_too_short": 3}
    rec = monitor._seeding_record(engine="magic", strategy_path=Path("x.py"),
                                  state_dir=Path("."), seed_info=info)
    ok("C1 code = SEED_FAILED", rec.get("code") == "SEED_FAILED", rec.get("code"))
    ok("C2 reason 点名 RANGE_TOO_SHORT",
       "RANGE_TOO_SHORT" in str(rec.get("reason") or ""), str(rec.get("reason"))[:160])
    ok("C3 reason 里带净增行数（可核空转）",
       "净增行数 0" in str(rec.get("reason") or ""), str(rec.get("reason"))[:200])
    # 对照：没有任何 RANGE 且真有进展 ⇒ 仍应 SEEDING
    info2 = dict(info, range_too_short=[], n_range_too_short=0,
                 min_after=1950, rows_after=229900)
    rec2 = monitor._seeding_record(engine="magic", strategy_path=Path("x.py"),
                                   state_dir=Path("."), seed_info=info2)
    ok("C4 对照：真进展 ⇒ SEEDING", rec2.get("code") == "SEEDING", rec2.get("code"))


def seg_d() -> None:
    print("\n== D 穷尽标记：只认「跑过 + 没补上」，不认「首根晚」 ==")
    mk = monitor._exhaustion_marks
    base = dict(short_after_all=["T"], short_kinds={"T": "LATE_UNCONFIRMED"},
                counts_before={"T": 1200}, counts_after={"T": 1200})
    # D1 没跑过 seed（pages=0）⇒ 不许标记（"先跳过再验"被禁）
    ok("D1 pages=0 ⇒ 不标记（没证据不许跳过）",
       mk(**base, pages=0) == [], mk(**base, pages=0))
    # D2 跑过、首根晚、行数没涨 ⇒ 标记（物理不可达）
    ok("D2 pages>0 + 行数没涨 ⇒ 标记", mk(**base, pages=2) == ["T"], mk(**base, pages=2))
    # D3 🔴 判据 ③ 的核心负例：跑过但**行数涨了**（可补齐）⇒ **不许标记**
    grew = dict(base, counts_after={"T": 2401})
    ok("D3 pages>0 但行数涨了（可补齐）⇒ 不标记", mk(**grew, pages=2) == [], mk(**grew, pages=2))
    # D4 形态不是 LATE_UNCONFIRMED（例如 HOLE 有洞）⇒ 不标记，走 drop+重拉
    hole = dict(base, short_kinds={"T": "HOLE"})
    ok("D4 HOLE（中间有洞）⇒ 不标记", mk(**hole, pages=2) == [], mk(**hole, pages=2))


def main() -> int:
    seg_a()
    seg_b()
    seg_c()
    seg_d()
    print(f"\n结果：PASS={_N[0]} FAIL={_N[1]} SKIP=0")
    return 0 if _N[1] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
