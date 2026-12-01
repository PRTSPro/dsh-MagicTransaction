# -*- coding: utf-8 -*-
"""P0 回归（DEF-20261201-11）：`targets_from_bars` 里的 `as_of` 必须真的取到。

## 病灶（2026-12-01 本机验证实测）

`magic.py` 原写法：
```python
_cols = set(getattr(bars_df, "columns", []) or [])
```
`bars_df` 是 DataFrame，`df.columns` 是 pandas **Index** ⇒ `Index or []` 抛
`ValueError: The truth value of a Index is ambiguous` ⇒ 整段 try 落到 except
⇒ `_asof_ms = None` ⇒ `targets_from_decisions(as_of_ms=None)` **退回全表 max(time)**
⇒ DEF-20261117-02 的守卫在主路径上等于没开（只剩一句「⚠ as_of 取不到」在流血）。

## 为什么单测没抓到

`test_magic_future_as_of.py` 直接调 `targets_from_decisions` 并显式传 `as_of_ms`，
**绕过了** `targets_from_bars` 里"从 bars 算 as_of"这一步 —— 单测绿、集成红。

## 锁死什么（每条都能变红）

* 走**真集成路径** `targets_from_bars(bars_df, …)`（只桩掉"跑策略"这一步，不桩 as_of）；
* bars 末根 = T，decisions 里有 T 之后 3h45m 的未来行（weight 0.40）⇒ 目标必须是 **过去行 0.10**；
* **不许**出现「as_of 取不到」告警（旧代码必打）。
* 负例：把 `_cols` 改回 `... or []` ⇒ 本文件红（目标变 0.40 + 告警出现）。

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\live_crypto\\tests\\test_asof_integration.py`
"""
from __future__ import annotations

import contextlib
import io
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd  # noqa: E402

import live_crypto.magic as M  # noqa: E402
import strategy.loader as L  # noqa: E402
import strategy.runner as R  # noqa: E402

PASS = FAIL = 0


def chk(cond: bool, label: str, got: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}  got={got!r}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="_asof_int_"))
    T = pd.Timestamp("2026-11-15 00:00:00")
    fut = T + pd.Timedelta(hours=3, minutes=45)
    bars = pd.DataFrame({"ts_code": ["BTCUSDT", "BTCUSDT"], "time": [T - pd.Timedelta(minutes=15), T]})

    orig = (L.load, R.run_to_parquet, M._signal_cols)

    def _fake_load(_path):                       # 策略加载不重要：信号列探测已被桩掉
        return object()

    def _fake_run(_strat, bars_pq, dec_pq, **_kw):
        pd.DataFrame([
            {"ts_code": "BTCUSDT", "time": T, "signal": 1, "weight": 0.10,
             "frac": None, "leverage": 2.0, "stop_px": None},
            {"ts_code": "BTCUSDT", "time": fut, "signal": 1, "weight": 0.40,
             "frac": None, "leverage": 2.0, "stop_px": None},
        ]).to_parquet(dec_pq, index=False)

    L.load, R.run_to_parquet, M._signal_cols = _fake_load, _fake_run, lambda *a, **k: {"weight"}
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            out = M.targets_from_bars(bars, "dummy_strategy.py", tmp, allow_short=False)
    finally:
        L.load, R.run_to_parquet, M._signal_cols = orig

    stderr = err.getvalue()
    tg = out.get("targets") or {}

    chk("as_of 取不到" not in stderr, "I1 集成路径不打印「as_of 取不到」", stderr[:200])
    chk(abs(float(tg.get("BTCUSDT") or 0.0) - 0.10) < 1e-9,
        "I2 目标取过去行 0.10（不是未来行 0.40）", tg)
    chk(abs(float(tg.get("BTCUSDT") or 0.0) - 0.40) > 1e-9,
        "I3 绝没有把未来行的 0.40 当目标", tg)

    print(f"\n==> {'PASS' if FAIL == 0 else 'FAIL'} {PASS} PASS / {FAIL} FAIL")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
