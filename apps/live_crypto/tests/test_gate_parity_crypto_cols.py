# -*- coding: utf-8 -*-
r"""G4 必须给「声明了 `crypto_columns` 的策略」补派生列（2026-11-04，magicr5 上实盘前置）。

跑法：`%PY% apps\live_crypto\tests\test_gate_parity_crypto_cols.py`（离线，秒级）

## 病灶（本文件钉的就是它）

`deploy-strategy` 的 G4（`deploy.gate_parity`）把**研究侧 bars**（`load_research_bars`，
只有 OHLCV+vol+amount）直接喂给 `magic.targets_from_bars` ⇒ 任何声明 `crypto_columns`
（如 `funding_3d`）的策略在 `DESCRIBE (sql)` 处 **`Binder Error: column "funding_3d" not found`**，
`deploy-strategy` 抛 `[internal] BadArgs`（不是可读的闸门结论）。实测 r4b 与 r5 **都中**。
生产路径没这个问题（`magic.run_round` 调 `attach_funding_for_round` 补列）⇒ **是 gate 漏了一步**。

## 判据（三例，全部能变红）

| 例 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| R1 | 不给 `spec`（= 旧行为）⇒ 必须**抛** `BadArgs` 且消息含 `funding_3d` | 把补列删掉 ⇒ R3 变红；把 R1 断言改成"不抛" ⇒ R1 红 |
| R2 | 声明了列但**资金费拿不到** ⇒ 必须 `ok=False, state="nodata"`（fail-closed） | 把 `except FundingUnavailable` 改成 `pass`（静默放过）⇒ R2 红 |
| R3 | 声明了列 + 有资金费 ⇒ `ok=True` 且 `n_signal>0`（证明 R1/R2 不是"永远红"） | 去掉补列调用 ⇒ R3 红 |

⚠️ 与生产**同一个函数**（`magic.attach_funding_for_round`）是刻意的：两套算法 = 口径分裂。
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

from live_crypto import deploy as dep                           # noqa: E402
from live_crypto import magic                                   # noqa: E402
from strategy.errors import BadArgs                             # noqa: E402

PASS = FAIL = 0
SYMS = ["AAAUSDT", "BBBUSDT"]
NBARS = 2400
BAR_MS = 900_000
T0 = pd.Timestamp("2026-01-01 00:00:00")

STRAT = '''# -*- coding: utf-8 -*-
CONFIG = {
    "name": "t_parity_cc",
    "market": "crypto",
    "bars": "crypto:15m",
    "freq": "15min",
    "period": ["20240101", "20260101"],
    "funding": "live",
    "crypto_columns": ["funding_3d"],
    "universe": ["crypto:AAAUSDT,BBBUSDT"],
    "params": {},
}
REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    sql = """
    SELECT ts_code, time, CAST(sig AS INTEGER) AS signal,
           CASE WHEN sig = 1 THEN frac ELSE NULL END AS frac,
           CASE WHEN sig = 0 THEN w ELSE NULL END AS weight,
           prio, lev AS leverage
    FROM (
      SELECT ts_code, time, frac, w, prio, lev, funding_3d,
             CASE WHEN rn >= 100 AND (funding_3d IS NULL OR funding_3d > -1e9) THEN 1 ELSE 0 END AS sig
      FROM (
        SELECT ts_code, time, 0.05 AS frac, 0.000001 AS w, 2.0 AS lev, -1000.0 AS prio,
               funding_3d,
               row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn
        FROM bars
      ) r
    ) q
    """
    return ctx.sql_signal(sql)
'''


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def make_bars() -> pd.DataFrame:
    rows = []
    for i, sym in enumerate(SYMS):
        for k in range(NBARS):
            px = 100.0 + 0.01 * k
            rows.append({"ts_code": sym, "time": T0 + pd.Timedelta(milliseconds=k * BAR_MS),
                         "open": px, "high": px * 1.001, "low": px * 0.999, "close": px,
                         "vol": 10.0, "amount": 1000.0})
    return pd.DataFrame(rows)


def fake_fetch(sym: str, start_ms: int, end_ms: int) -> list:
    """每 8h 一笔资金费（覆盖请求区间）—— 与 Binance `/fapi/v1/fundingRate` 同形状。"""
    out = []
    step = 8 * 3600 * 1000
    t = (int(start_ms) // step) * step
    while t <= int(end_ms):
        out.append({"symbol": sym, "fundingTime": t, "fundingRate": "0.0001",
                    "markPrice": "100"})
        t += step
    return out


def empty_fetch(sym: str, start_ms: int, end_ms: int) -> list:
    return []


def main() -> int:
    print("=" * 78)
    print("G4 派生列补全回归（crypto_columns / funding_3d）")
    print("=" * 78)
    tmp = Path(tempfile.mkdtemp(prefix="_parity_cc_"))
    strat = tmp / "t_parity_cc.py"
    strat.write_text(STRAT, encoding="utf-8")
    bars = make_bars()
    wd = tmp / "wd"
    spec = {"name": "t_parity_cc", "symbols": SYMS, "interval": "15m", "bar_ms": BAR_MS,
            "crypto_columns": ["funding_3d"], "params": {}, "market": "crypto",
            "mode": "target_weight", "path": str(strat)}

    # ── R1：不给 spec（旧行为）⇒ 必须抛 BadArgs，且点名 funding_3d ─────────
    print("\n== R1 不给 spec ⇒ 必须抛（旧行为 = Binder 崩）==")
    try:
        dep.gate_parity(bars.copy(), strat, cache_bars=480, long_bars=1440, work_dir=wd)
        ok("R1 没给 spec 时应当抛 Binder 错（否则说明补列是空的）", False, "没有抛异常")
    except BadArgs as e:
        ok("R1 抛出 BadArgs 且点名 funding_3d", "funding_3d" in str(e), str(e)[:160])
    except Exception as e:                                      # noqa: BLE001
        ok("R1 抛的是 BadArgs（不是别的异常）", False, f"{type(e).__name__}: {e}")

    # ── R2：声明了列但拿不到资金费 ⇒ fail-closed ─────────────────────────
    print("\n== R2 声明了 funding_3d 但资金费拿不到 ⇒ state=nodata（不静默放过）==")
    r2 = dep.gate_parity(bars.copy(), strat, cache_bars=480, long_bars=1440,
                         work_dir=wd / "r2", spec=spec, funding_fetch=empty_fetch)
    ok("R2 ok=False", r2.get("ok") is False, r2)
    ok('R2 state="nodata"', r2.get("state") == "nodata", r2.get("state"))
    ok("R2 明细含装配失败原因", "装配失败" in str(r2.get("detail")), str(r2.get("detail"))[:160])

    # ── R3：给了资金费 ⇒ 必须真的对拍并通过 ──────────────────────────────
    print("\n== R3 声明了 funding_3d + 有资金费 ⇒ ok=True 且 n_signal>0 ==")
    r3 = dep.gate_parity(bars.copy(), strat, cache_bars=480, long_bars=1440,
                         work_dir=wd / "r3", spec=spec, funding_fetch=fake_fetch)
    ok("R3 ok=True（gate 真的跑起来了）", r3.get("ok") is True, r3)
    ok("R3 有非零目标证据（n_signal≥1）", int(r3.get("n_signal") or 0) >= 1,
       f"n_signal={r3.get('n_signal')}")
    ok("R3 无逐位差异", not r3.get("diffs"), str(r3.get("diffs"))[:200])

    print()
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
