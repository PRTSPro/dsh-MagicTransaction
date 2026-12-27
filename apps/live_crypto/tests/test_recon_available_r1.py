# -*- coding: utf-8 -*-
r"""test_recon_available_r1.py —— R1（2026-12-27 老板拍板）回归：
`available_balance` 不再拿本地全仓式去比；改交易所侧自洽断言 + 本地仍严比 wallet/margin。

跑法：`%PY% apps\live_crypto\tests\test_recon_available_r1.py`（rc=0 全绿 / rc=1 红）

| id | 断言 | 变红方式 |
|:--|:--|:--|
| R1-1 | 真实逐仓形态（wallet 5060.23 / isolated 775.10 / available 4285.13 = cross；本地 available 4351.68 差 +66.55）⇒ **不再判红** | 把 available 加回本地↔交易所比对 |
| R1-2 | 交易所自洽断言：available 与 cross / wallet−Σiso 差 1 USDT ⇒ 判红 key=available_balance | 删掉自洽断言，或把容差放宽到 available_abs(20)（1<20 就会漏） |
| R1-3 | 缺 totalCrossWalletBalance / 非零持仓缺 isolatedWallet ⇒ fail-closed 判红（note 说明无法执行） | 缺字段时静默跳过 |
| R1-4 | 本地 wallet / margin 仍逐字段严比（差 0.3 > 0.20 判红；差 0.1 不判红） | 放宽 equity_abs 或跳过 wallet/margin 比对 |
| R1-5 | `available_abs` 仍 = 20.0（没有调大/改小；只是不再用于本地↔交易所比对） | 改 Tolerances.available_abs 默认值 |
| R1-6 | multiAssets 翻转/字段错位（available 被填成 wallet 值，cross 仍 4285.13）⇒ 判红 | 不查 available≈cross |
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import reconcile as rc            # noqa: E402

PASS = FAIL = 0


def ok(name: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def acc(**over) -> dict:
    base = {
        "totalWalletBalance": "5060.23290348",
        "totalMarginBalance": "5097.05686689",
        "availableBalance": "4285.13156445",
        "totalCrossWalletBalance": "4285.13156445",
        "totalUnrealizedProfit": "36.82396341",
        "positions": [
            {"symbol": "1000PEPEUSDT", "positionAmt": "-189337",
             "isolatedWallet": "394.33498193"},
            {"symbol": "HYPEUSDT", "positionAmt": "-11.48",
             "isolatedWallet": "380.76635710"},
        ],
    }
    base.update(over)
    return base


def run(account: dict, *, local_wallet="5060.23290348", local_margin="5097.05686689",
        local_avail="4351.67843244", tol=None):
    local = {"orders": [], "trades": [], "positions": [],
             "equity": {"total_wallet_balance": local_wallet,
                        "total_margin_balance": local_margin,
                        "available_balance": local_avail,
                        "equity_basis": "ledger"}}
    exch = {"orders": [], "trades": [], "positions": [], "account": account}
    return rc.reconcile(local, exch, require_positions=False,
                        tolerances=tol)


def eq_kinds(rep) -> set[str]:
    return {a.key for a in rep.anomalies if a.kind == rc.KIND_EQUITY_MISMATCH}


# R1-5 容差本身没被改大
ok("R1-5 Tolerances.available_abs 仍 = 20.0（未改）",
   rc.Tolerances().available_abs == Decimal("20.0"), str(rc.Tolerances()))
ok("R1-5b Tolerances.equity_abs = 0.20（R1 断言沿用，未改）",
   rc.Tolerances().equity_abs == Decimal("0.20"), str(rc.Tolerances()))

# R1-1 真实逐仓形态：本地 available +66.55 不再判红
rep = run(acc())
eq_anom = [a for a in rep.anomalies if a.kind == rc.KIND_EQUITY_MISMATCH]
ok("R1-1 逐仓真实形态（本地 available 差 +66.55）⇒ 无 EQUITY_MISMATCH",
   not eq_anom, f"anomalies={[(a.kind, a.key, a.delta) for a in rep.anomalies]}")
ok("R1-1b 交易所自洽断言已执行并记录 checked",
   abs(float(rep.checked.get("equity_selfcheck.delta_avail_vs_cross", "nan"))) < 1e-12
   and abs(float(rep.checked.get("equity_selfcheck.delta_avail_vs_wallet_minus_iso", "nan"))) < 1e-12,
   str(rep.checked)[:400])
ok("R1-1c 本地 available 差仍作为诊断留痕（equity_delta.available_balance）",
   "equity_delta.available_balance" in rep.checked, str(rep.checked)[:400])

# R1-2 交易所自洽差 1 USDT（> equity_abs 0.20，< available_abs 20）⇒ 必须判红
_bad_av = acc(availableBalance="4284.13156445")
rep = run(_bad_av)
ok("R1-2 available 比 cross/wallet−Σiso 低 1 USDT ⇒ 判红 key=available_balance",
   "available_balance" in eq_kinds(rep), str(eq_kinds(rep)))
ok("R1-2b note 写清自洽断言 + 容差 0.20（用的不是 available_abs）",
   any("自洽断言" in (a.note or "") and "0.20" in (a.note or "") for a in rep.anomalies),
   [a.note for a in rep.anomalies])
# 0.1 的差在 0.20 内 ⇒ 不判红
rep = run(acc(availableBalance="4285.03156445", totalCrossWalletBalance="4285.03156445"))
ok("R1-2c 自洽差 0.10 ≤ 0.20 ⇒ 不判红", "available_balance" not in eq_kinds(rep),
   str(eq_kinds(rep)))

# R1-3 缺字段 / 缺 isolatedWallet ⇒ fail-closed
_a = acc()
_a.pop("totalCrossWalletBalance")
rep = run(_a)
ok("R1-3a 缺 totalCrossWalletBalance ⇒ 判红 key=available_balance",
   "available_balance" in eq_kinds(rep), str(eq_kinds(rep)))
ok("R1-3b note 说明无法执行（fail-closed）",
   any("无法执行" in (a.note or "") and "totalCrossWalletBalance" in (a.note or "")
       for a in rep.anomalies), [a.note for a in rep.anomalies])
_a = acc(positions=[{"symbol": "1000PEPEUSDT", "positionAmt": "-189337"}])
rep = run(_a)
ok("R1-3c 非零持仓缺 isolatedWallet ⇒ 判红（不能把它当 0）",
   "available_balance" in eq_kinds(rep), str(eq_kinds(rep)))

# R1-4 本地 wallet/margin 仍严比
rep = run(acc(), local_wallet="5060.53290348")
ok("R1-4a 本地 wallet 差 0.3 > 0.20 ⇒ 判红 total_wallet_balance",
   eq_kinds(rep) == {"total_wallet_balance"}, str(eq_kinds(rep)))
rep = run(acc(), local_margin="5097.35686689")
ok("R1-4b 本地 margin 差 0.3 > 0.20 ⇒ 判红 total_margin_balance",
   eq_kinds(rep) == {"total_margin_balance"}, str(eq_kinds(rep)))
rep = run(acc(), local_wallet="5060.33290348")
ok("R1-4c 本地 wallet 差 0.1 ≤ 0.20 ⇒ 不判红", not eq_kinds(rep), str(eq_kinds(rep)))

# R1-6 multiAssets 翻转 / 字段错位：available 被填成 wallet 值
rep = run(acc(availableBalance="5060.23290348"))
ok("R1-6 available 被填成 wallet 值（cross 仍 4285.13）⇒ 判红",
   "available_balance" in eq_kinds(rep), str(eq_kinds(rep)))

print(f"\n=== R1 结果：PASS {PASS} / FAIL {FAIL} ===")
sys.exit(1 if FAIL else 0)
