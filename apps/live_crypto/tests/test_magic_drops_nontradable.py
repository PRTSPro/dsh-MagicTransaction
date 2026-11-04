# -*- coding: utf-8 -*-
r"""「本交易所不可交易的标的必须剔除」回归（2026-11-04，magicr5 实盘踩到）。

跑法：`%PY% apps\live_crypto\tests\test_magic_drops_nontradable.py`（离线，秒级）

## 病灶（实测）

`ICPUSDT` 在 **testnet 的 `exchangeInfo` 里不存在**（不可交易），但 `/fapi/v1/klines`
**仍返回它的历史**：实测 1000 根、最新只到 **2022-06-09**。于是每轮 `merge` 把它写回缓存，
而滚动保留按"**该标的自己的**最新 bar"算 ⇒ 2022 的行**永不裁剪** ⇒
`lag_bars ≈ 154,501`、`min_bars 1000 < 12800` ⇒ **`cache.ok` 永久 False**
⇒ preflight P8 / selfcheck C9 恒红（而引擎照常交易 ⇒ 判据失去意义、部署闸门永远过不去）。

## 判据（四条，全部能变红）

| 例 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| T1 | `_filter_tradable` 剔掉「exchangeInfo 里没有」和「非 TRADING」的标的 | 删掉过滤 ⇒ T1 红 |
| T2 | 取不到 exchangeInfo ⇒ **原样返回**（不误杀） | 让过滤在异常时返回空 ⇒ T2 红 |
| T3 | 缓存里混着**不可交易标的的远古行** ⇒ `stats.ok=False`（先把病灶复现出来） | 把 lag 判据删掉 ⇒ T3 红 |
| T4 | **按可交易集过滤后再 merge** ⇒ `stats.ok=True`（修好了）；而**可交易标的自己滞后** ⇒ 仍红 | 让过滤把滞后标的也放过 ⇒ T4 的"仍红"那半红 |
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

import pandas as pd                                             # noqa: E402

from live_crypto import bars_cache as BC                        # noqa: E402
from live_crypto import magic                                    # noqa: E402

PASS = FAIL = 0
BAR_MS = 900_000


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


class FakeClient:
    def __init__(self, rows=None, boom: bool = False):
        self._rows, self._boom = rows, boom

    def exchange_info(self):
        if self._boom:
            raise RuntimeError("exchangeInfo 不可用")
        return {"symbols": self._rows}


def bars(sym: str, n: int, last_ms: int) -> pd.DataFrame:
    t0 = last_ms - (n - 1) * BAR_MS
    ts = [pd.Timestamp(t0 + i * BAR_MS, unit="ms") for i in range(n)]
    return pd.DataFrame({"ts_code": sym, "time": ts, "open": 100.0, "high": 101.0,
                         "low": 99.0, "close": 100.5, "vol": 10.0, "amount": 1000.0})


def last_closed_ms(now_ms: int) -> int:
    return (now_ms // BAR_MS) * BAR_MS - BAR_MS


def main() -> int:
    print("=" * 78)
    print("不可交易标的剔除 · 回归")
    print("=" * 78)
    now_ms = 1793796000000                       # 固定时钟（避免随墙钟腐烂）
    fresh = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]
    dead = "ZZZDEADUSDT"                         # 本交易所没有（模拟 ICPUSDT）

    # ── T1：动态剔除（不硬编码任何标的名）──────────────────────────
    print("\n== T1 exchangeInfo 决定谁可交易 ==")
    cli = FakeClient([{"symbol": s, "status": "TRADING"} for s in fresh]
                     + [{"symbol": "HALTUSDT", "status": "BREAK"}])
    keep, drop = magic._filter_tradable(cli, fresh + [dead, "HALTUSDT"])
    ok("T1 可交易集保持不变", keep == fresh, keep)
    ok("T1 exchangeInfo 里没有的标的被剔", dead in drop, drop)
    ok("T1 非 TRADING 的标的被剔", "HALTUSDT" in drop, drop)

    # ── T2：exchangeInfo 拿不到 ⇒ 原样返回（不误杀）─────────────────
    print("\n== T2 exchangeInfo 不可用 ⇒ 不误杀 ==")
    keep2, drop2 = magic._filter_tradable(FakeClient(boom=True), fresh + [dead])
    ok("T2 原样返回全部", keep2 == fresh + [dead], keep2)
    ok("T2 不剔任何标的", drop2 == [], drop2)

    # ── T3：病灶复现 —— 缓存里混着远古行 ⇒ cache.ok=False ────────────
    print("\n== T3 不可交易标的的远古行 ⇒ stats.ok=False ==")
    tmp = Path(tempfile.mkdtemp(prefix="_nontradable_"))
    p = tmp / "bars_cache_15m.parquet"
    need = BC.window_need("15m", warmup_bars=960, bucket_4h=False)
    good = pd.concat([bars(s, 2000, last_closed_ms(now_ms)) for s in fresh],
                     ignore_index=True)
    ancient_ms = int(pd.Timestamp("2022-06-09 03:00", tz="UTC").timestamp() * 1000)
    ancient = bars(dead, 1000, ancient_ms)
    BC.merge(pd.concat([good, ancient], ignore_index=True), path=p, now_ms=now_ms,
             symbols=fresh + [dead], need=need)
    st3 = BC.stats(p, need=need, now_ms=now_ms)
    ok("T3 stats.ok=False（复现病灶）", st3.get("ok") is False, st3.get("detail"))
    ok("T3 明细点名那只标的", dead in str(st3.get("detail")), str(st3.get("detail"))[:200])

    # ── T4：过滤后再 merge ⇒ 绿；可交易标的自己滞后 ⇒ 仍红 ─────────────
    print("\n== T4 按可交易集过滤 ⇒ 绿；可交易标的滞后 ⇒ 仍红 ==")
    BC.merge(good, path=p, now_ms=now_ms, symbols=fresh, need=need)
    st4 = BC.stats(p, need=need, now_ms=now_ms)
    ok("T4 过滤后 stats.ok=True", st4.get("ok") is True, st4.get("detail"))
    # 换一个**干净**缓存来造「可交易标的自己滞后」：merge 是增量的，往已有缓存里塞旧数据
    # 不会把水位拉低（旧的更近的行还在）⇒ 必须另起一份。
    p2 = tmp / "bars_cache_15m_lag.parquet"
    lagging_set = pd.concat(
        [bars(fresh[1], 2000, last_closed_ms(now_ms)),
         bars(fresh[2], 2000, last_closed_ms(now_ms)),
         bars(fresh[0], 2000, last_closed_ms(now_ms) - 500 * BAR_MS)],   # 落后 500 根
        ignore_index=True)
    BC.merge(lagging_set, path=p2, now_ms=now_ms, symbols=fresh, need=need)
    st4b = BC.stats(p2, need=need, now_ms=now_ms)
    ok("T4 可交易标的滞后 ⇒ 仍判红（没被掩盖）", st4b.get("ok") is False, st4b.get("detail"))

    print()
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
