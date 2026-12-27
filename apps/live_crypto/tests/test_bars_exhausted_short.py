# -*- coding: utf-8 -*-
r"""test_bars_exhausted_short.py —— 2026-12-27 晚到上架标的（EXHAUSTED_CONTINUOUS）判据回归。

跑法：`%PY% apps\live_crypto\tests\test_magic_bars_exhausted.py`
（rc=0 全绿 / rc=1 有 FAIL；`run_all.py` 会自动 glob 到本文件）

## 守什么（改回旧实现必须让它红）

旧实现：晚到上架 + 源侧穷尽（`bars_exhausted.json`）的标的**一律跳过**（不进策略窗口）；
而 `stats()`/`verify()`/selfcheck C9 又不认 exhausted ⇒ RAVEUSDT（2268 根 < 2400）让 C9 恒红。

新口径（2026-12-27）：
  * **源侧穷尽且自其首根到窗口末端连续** ⇒ 照常**进窗口**、按"自首根起完整覆盖"验收
    （`EXHAUSTED_CONTINUOUS`，不再 skip）；
  * 未标 exhausted 的短标的 ⇒ 照旧判红（LATE_UNCONFIRMED / missing），不许被豁免；
  * 标了 exhausted 但中间有洞 ⇒ 仍按 RANGE_TOO_SHORT 跳过（不编造覆盖）。

| id | 断言 |
|:--|:--|
| E1 | 无 exhausted：`verify` missing 含短标的 / `stats` ok=False |
| E2 | 有 exhausted 且连续：`stats` ok=True、`verify` missing 不含它；`detail` 点名豁免只数 |
| E3 | `classify_short`：连续源尽 → `EXHAUSTED_CONTINUOUS` 且**不进 skipped**；有洞 → `RANGE_TOO_SHORT` 进 skipped |
| E4 | 未标 exhausted 的短标的：仍 missing（fail-closed 不放宽） |
| E5 | `read_window(exhausted=…)` 返回短标的行（照常进窗口） |
| E6 | `merge(exhausted=…)` 后 `cinfo.ok=True`（否则引擎每轮误触发 seed） |
"""
from __future__ import annotations

import sys
import tempfile
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import pandas as pd                                      # noqa: E402

from live_crypto import bars_cache as BC                 # noqa: E402

FAIL = 0
PASS = 0


def _check(name: str, cond, detail: str = "") -> None:
    global FAIL, PASS
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f"：{detail}" if detail else ""))


END = pd.Timestamp("2026-12-27 08:00:00")
NOW_MS = int(pd.Timestamp("2026-12-27 12:00:00").value // 10 ** 6)  # 最后已收盘 bar = 08:00
NEED = BC.window_need("4h", min_4h_rows=100)              # min_bars=100（判据走 4h_rows）


def _bars(sym: str, n: int, *, drop_middle: bool = False) -> pd.DataFrame:
    times = pd.date_range(end=END, periods=n, freq="4h")
    if drop_middle:
        times = times.delete(len(times) // 2)
    return pd.DataFrame({
        "ts_code": sym, "time": times,
        "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0,
        "vol": 1.0, "amount": 1.0,
    })


def main() -> int:
    df = pd.concat([_bars("FULL", 100), _bars("SHORT", 48),
                    _bars("HOLE", 48, drop_middle=True)], ignore_index=True)
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "bars_cache_4h.parquet"
        df.to_parquet(p, index=False)

        print("=== E1 无 exhausted：短标的照旧 missing ===")
        v0 = BC.verify(df, ["FULL", "SHORT"], need=NEED)
        _check("E1a verify 无 exhausted ⇒ missing 含 SHORT",
               "SHORT" in v0["missing"] and "FULL" not in v0["missing"], str(v0["missing"]))
        s0 = BC.stats(path=p, now_ms=NOW_MS, interval="4h", need=NEED)
        _check("E1b stats 无 exhausted ⇒ ok=False", s0.get("ok") is False, str(s0)[:200])

        print("=== E2 有 exhausted 且连续 ⇒ 验收 ===")
        v1 = BC.verify(df, ["FULL", "SHORT"], need=NEED, exhausted=["SHORT"])
        _check("E2a verify(exhausted=['SHORT']) ⇒ missing 为空",
               not v1["missing"], str(v1["missing"]))
        _check("E2b verify 返回 exhausted_short_ok=['SHORT']",
               v1.get("exhausted_short_ok") == ["SHORT"], str(v1.get("exhausted_short_ok")))
        s1 = BC.stats(path=p, now_ms=NOW_MS, interval="4h", need=NEED,
                      symbols=["FULL", "SHORT"], exhausted=["SHORT"])
        _check("E2c stats(exhausted, symbols=[FULL,SHORT]) ⇒ ok=True",
               s1.get("ok") is True, str(s1)[:300])
        _check("E2d detail 点名源侧穷尽豁免", "源侧穷尽" in str(s1.get("detail") or ""),
               str(s1.get("detail")))

        print("=== E3 classify_short ===")
        c = BC.classify_short(p, ["FULL", "SHORT", "HOLE"], need=NEED, now_ms=NOW_MS,
                              exhausted=["SHORT", "HOLE"])
        _check("E3a SHORT(连续) ⇒ EXHAUSTED_CONTINUOUS",
               c["kinds"].get("SHORT") == "EXHAUSTED_CONTINUOUS", str(c["kinds"]))
        _check("E3b SHORT 不进 skipped", "SHORT" not in c["skipped"], str(c["skipped"]))
        _check("E3c HOLE(中间有洞) ⇒ RANGE_TOO_SHORT 且进 skipped",
               c["kinds"].get("HOLE") == "RANGE_TOO_SHORT" and "HOLE" in c["skipped"],
               str({k: c["kinds"].get(k) for k in ("FULL", "SHORT", "HOLE")}))

        print("=== E4 未标 exhausted 的短标的仍判红 ===")
        c2 = BC.classify_short(p, ["SHORT"], need=NEED, now_ms=NOW_MS, exhausted=[])
        _check("E4 未标 exhausted ⇒ LATE_UNCONFIRMED（不跳过）",
               c2["kinds"].get("SHORT") == "LATE_UNCONFIRMED" and not c2["skipped"],
               str(c2["kinds"]))

        print("=== E5 read_window 含短标的 ===")
        need2 = BC.need_for_live("4h", min_4h_rows=100)
        w = BC.read_window(path=p, symbols=["FULL", "SHORT"], now_ms=NOW_MS, need=need2,
                           skip=[], exhausted=["SHORT"])
        _check("E5 read_window 返回 FULL+SHORT 的行（148 行）",
               len(w) == 148 and {"FULL", "SHORT"} <= set(w["ts_code"].astype(str)),
               f"rows={len(w)}")

        print("=== E6 merge(exhausted=...) ⇒ cinfo.ok=True ===")
        with tempfile.TemporaryDirectory() as td2:
            p2 = Path(td2) / "bars_cache_4h.parquet"
            df.to_parquet(p2, index=False)
            ci = BC.merge(_bars("FULL", 1), path=p2, symbols=["FULL", "SHORT"],
                          now_ms=NOW_MS, interval="4h", need=NEED,
                          keep_days=30, exhausted=["SHORT"])
            _check("E6 cinfo.ok=True（否则引擎每轮白 seed）", ci.get("ok") is True,
                   str(ci)[:300])

        print("=== E7 data_plane WINDOW_DEPTH 同一豁免口径 ===")
        from live_crypto import data_plane as DP
        spec = {"min_obs": 100}
        w0 = DP.check_window(df[df["ts_code"].isin(["FULL", "SHORT"])], spec, need=NEED)
        w1 = DP.check_window(df[df["ts_code"].isin(["FULL", "SHORT"])], spec, need=NEED,
                             exhausted=["SHORT"])
        _check("E7a 无 exhausted ⇒ WINDOW_DEPTH 红", w0.get("ok") is False)
        _check("E7b exhausted 且连续 ⇒ 绿且点名豁免", w1.get("ok") is True
               and w1.get("exhausted_short_ok") == ["SHORT"], str(w1)[:300])

    print(f"\n=== 结果：PASS {PASS} / FAIL {FAIL} ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
