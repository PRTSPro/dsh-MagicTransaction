# -*- coding: utf-8 -*-
r"""P3「bar 闸新鲜度」必须按**策略自己的周期**折算（2026-11-04，magicr5 15m 上实盘前置）。

跑法：`%PY% apps\live_crypto\tests\test_preflight_p3_interval.py`（离线，秒级）

## 病灶

`check_bar_freshness` 原先写死 `BAR_MS`=5m 与 `MAX_BAR_LAG`=3 ⇒ 15m 策略的 `magic_last_bar`
只在**它自己的** bar 边界推进（每 15 分钟一次），按 5m 折算 **必然**超 3 根 ⇒
**非 5m 策略的 P3 大部分时间是红的**，而引擎完全正常（r5 实测：marker 12:30、墙钟 12:57 ⇒ 判红）。

## 判据（四条，全部能变红）

| 例 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| T1 | **5m 策略**：落后 3 根 ⇒ ok（与旧行为逐位一致） | 把周期改坏 ⇒ T1 红 |
| T2 | **5m 策略**：落后 6 根 ⇒ blocked | 把上限放大 ⇒ T2 红 |
| T3 | **15m 策略**：落后 2 根（= 30 分钟）⇒ **ok**（旧实现会判红 ← 病灶） | 把 bar_ms 退回 5m ⇒ T3 红 |
| T4 | **15m 策略**：落后 4 根（= 60 分钟）⇒ blocked（真滞后照红） | 让它恒 ok ⇒ T4 红 |
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")      # type: ignore[union-attr]
    except Exception:                                           # noqa: BLE001
        pass

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "apps"))

from live_crypto import preflight as PF                         # noqa: E402

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def run_case(interval: str, bar_ms: int, marker_ms: int, now_ms: int) -> dict:
    """把 `load_spec` 换成给定周期，写一个 marker 文件，跑真函数。"""
    import live_crypto.intraday as IN

    tmp = Path(tempfile.mkdtemp(prefix="_p3_"))
    (tmp / "magic_last_bar").write_text(str(marker_ms), encoding="utf-8")
    old = IN.load_spec
    try:
        IN.load_spec = lambda *a, **k: {"name": "t", "interval": interval,
                                        "bar_ms": bar_ms}          # noqa: ARG005
        return PF.check_bar_freshness(tmp, now_ms)
    finally:
        IN.load_spec = old


def main() -> int:
    print("=" * 78)
    print("P3 bar 闸 · 按策略周期折算")
    print("=" * 78)
    now = 1793796000000                       # 固定时钟：2026-11-04T13:00Z
    m5, m15 = 300_000, 900_000

    print("\n== T1 5m 策略 · 落后 3 根 ⇒ ok（与旧行为一致）==")
    r1 = run_case("5m", m5, now - 3 * m5, now)
    ok("T1 state=ok", r1.get("state") == "ok", r1)

    print("\n== T2 5m 策略 · 落后 6 根 ⇒ blocked ==")
    r2 = run_case("5m", m5, now - 6 * m5, now)
    ok("T2 state=blocked", r2.get("state") == "blocked", r2)

    print("\n== T3 15m 策略 · 落后 2 根（30 分钟）⇒ ok（旧实现会判红）==")
    r3 = run_case("15m", m15, now - 2 * m15, now)
    ok("T3 state=ok", r3.get("state") == "ok", r3)
    ok("T3 明细标明周期", "15m" in str(r3.get("detail")), str(r3.get("detail"))[:120])

    print("\n== T4 15m 策略 · 落后 4 根（60 分钟）⇒ blocked（真滞后照红）==")
    r4 = run_case("15m", m15, now - 4 * m15, now)
    ok("T4 state=blocked", r4.get("state") == "blocked", r4)

    print()
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
