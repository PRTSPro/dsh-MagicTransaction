# -*- coding: utf-8 -*-
r"""test_exec_parity.py —— **决策 → 执行**逐笔对拍（C1-c，实盘重构档 1，2026-12-02）。

跑法：`%PY% apps\live_crypto\tests\test_exec_parity.py`

## 什么算「一致」（可执行定义，不是形容词）

对同一组 (目标权重, 持仓, 价格, 权益)，**决策层的表态**与**执行层产出的单**必须满足下表。
每一行都是"改回错语义就必红"的判据：

| 用例 | 决策层给的事实 | 执行层必须产出 | 反例（改回去就红） |
|:--|:--|:--|:--|
| **P1 显式 0 ⇒ 必平** | `targets = {sym: 0.0}` | 1 张 `SELL`、`reduce_only=True`、`notional = 当前名义` | 把 0.0 当"没目标"跳过（旧病）= 仓位永远挂着 |
| **P2 缺席 ⇒ 不平**（核心防回退） | `targets = {}` + 有持仓 | **0 张单**，且出一条 `skip(no_target)` | 改回 `absent="close"`/`targets.get(sym,0.0)` ⇒ 1 张市价平仓（2026-10-27 事故） |
| **P3 数据异常 ⇒ 不上单** | `map_targets([(sym, None, None)])` ⇒ `absent` | `targets` 里没有它、`absent` 有它、**0 张单** | 把 NULL 当 0 ⇒ 平仓；把 NULL 当 1 ⇒ 开仓 |
| **P4 差额口径 + 死区** | `equity=10000, w=0.2, 持仓 5500` | `notional = |10000×0.2 − 5500| = 3500`；`|delta| ≤ 1e-9` ⇒ `no_delta`；`0 < |delta| < equity×deadband` 且目标>0 ⇒ `within_deadband` | 用"当前名义"或"目标名义"直接当单量；把死区做成"目标 0 也吃死区"（残仓永存） |

⚠️ **P2 是这一组里最重要的一条**：它钉的是「任何路径都不许走 `absent="close"`」
（老板 2026-11-04 明令保留的语义）。P2b 故意用 `close` 跑一遍并断言"确实会平"，
用来证明 P2 的 0 张单**不是**因为夹具本身产不出单（不是恒真）。
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto import executor as EX                      # noqa: E402
from apps.live_crypto import magic as MG                          # noqa: E402
from apps.live_crypto import risk as RK                           # noqa: E402

PASS = FAIL = 0


def chk(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _pos(sym: str, amt: float, px: float) -> dict:
    return {"symbol": sym, "positionAmt": str(amt), "markPrice": str(px)}


def _orders(plans: list[dict]) -> list[dict]:
    return [p for p in plans if p.get("action") == "order"]


def _skips(plans: list[dict]) -> list[dict]:
    return [p for p in plans if p.get("action") == "skip"]


def main() -> int:
    lim = RK.RiskLimits()
    equity = 10_000.0

    print("=== P1 决策显式 0（策略说要平）⇒ 执行层必须产出平仓单 ===")
    plans = EX.plan_orders({"BTCUSDT": 0.0}, equity=equity,
                           positions=[_pos("BTCUSDT", 0.05, 110_000.0)],
                           price_of={"BTCUSDT": 110_000.0}, limits=lim)
    o = _orders(plans)
    chk("P1 产出 1 张单", len(o) == 1, str(plans))
    if o:
        chk("P1 side=SELL", o[0]["side"] == "SELL", str(o[0]))
        chk("P1 reduce_only=True", o[0]["reduce_only"] is True, str(o[0]))
        chk("P1 notional = 当前名义 5500", abs(float(o[0]["notional"]) - 5500.0) < 0.01,
            str(o[0]["notional"]))
        chk("P1 tgt_notional = 0", abs(float(o[0]["tgt_notional"])) < 1e-9, str(o[0]["tgt_notional"]))

    print("=== P2 决策**没提**这个标的（缺席）⇒ 一张单都不许有（核心防回退）===")
    plans = EX.plan_orders({}, equity=equity,
                           positions=[_pos("BTCUSDT", 0.05, 110_000.0)],
                           price_of={"BTCUSDT": 110_000.0}, limits=lim, absent="skip")
    chk("P2 0 张单", len(_orders(plans)) == 0, str(plans))
    sk = _skips(plans)
    chk("P2 有 1 条 skip(no_target) 留痕", len(sk) == 1 and sk[0].get("reason") == "no_target",
        str(sk))
    print("=== P2b 负例自证：同一夹具用 absent='close' ⇒ 确实会平（证明 P2 非恒真）===")
    plans_c = EX.plan_orders({}, equity=equity,
                             positions=[_pos("BTCUSDT", 0.05, 110_000.0)],
                             price_of={"BTCUSDT": 110_000.0}, limits=lim, absent="close")
    oc = _orders(plans_c)
    chk("P2b close ⇒ 1 张平仓单（所以 P2 的 0 张是真判出来的）",
        len(oc) == 1 and oc[0]["reduce_only"] is True, str(plans_c))

    print("=== P3 数据异常（signal IS NULL）⇒ 进 absent、不下单 ===")
    targets, absent = MG.map_targets([("SOLUSDT", None, None)])
    chk("P3 targets 里没有它", "SOLUSDT" not in targets, str(targets))
    chk("P3 absent 里有它", absent == ["SOLUSDT"], str(absent))
    plans = EX.plan_orders(targets, equity=equity,
                           positions=[_pos("SOLUSDT", 1.0, 100.0)],
                           price_of={"SOLUSDT": 100.0}, limits=lim, absent="skip")
    chk("P3 0 张单（数据异常 ≠ 平仓）", len(_orders(plans)) == 0, str(plans))

    print("=== P4 差额口径 = equity×w − 持仓名义；死区与零差额各有明确 reason ===")
    plans = EX.plan_orders({"ETHUSDT": 0.2}, equity=equity,
                           positions=[_pos("ETHUSDT", 0.05, 110_000.0)],
                           price_of={"ETHUSDT": 110_000.0}, limits=lim)
    o = _orders(plans)
    chk("P4 差额 = 2000 − 5500 = −3500 ⇒ SELL 3500",
        len(o) == 1 and o[0]["side"] == "SELL" and abs(float(o[0]["notional"]) - 3500.0) < 0.01,
        str(o))
    # 正好在目标上 ⇒ 零差额 ⇒ 不许造"幻影单"（DEF-20261101-06）
    plans = EX.plan_orders({"ETHUSDT": 0.55}, equity=equity,
                           positions=[_pos("ETHUSDT", 0.05, 110_000.0)],
                           price_of={"ETHUSDT": 110_000.0}, limits=lim)
    chk("P4 delta=0 ⇒ 0 张单 + skip(no_delta)",
        len(_orders(plans)) == 0 and any(p.get("reason") == "no_delta" for p in _skips(plans)),
        str(plans))
    # 死区：delta 20 < 10000×0.005=50 且目标 > 0 ⇒ 不动（省手续费）
    plans = EX.plan_orders({"ETHUSDT": 0.552}, equity=equity,
                           positions=[_pos("ETHUSDT", 0.05, 110_000.0)],
                           price_of={"ETHUSDT": 110_000.0}, limits=lim)
    chk("P4 小额微调吃死区 ⇒ skip(within_deadband)",
        len(_orders(plans)) == 0
        and any(p.get("reason") == "within_deadband" for p in _skips(plans)), str(plans))
    # 反向：目标为 0 的清零**不吃**死区（否则残仓永存）
    plans = EX.plan_orders({"ETHUSDT": 0.0}, equity=equity,
                           positions=[_pos("ETHUSDT", 0.0002, 110_000.0)],
                           price_of={"ETHUSDT": 110_000.0}, limits=lim)
    o = _orders(plans)
    chk("P4 目标 0 的清零不吃死区（残仓必须能平）", len(o) == 1, str(plans))
    # equity_cap 收口：真实权益 20000 > cap 10000 ⇒ 目标名义按 10000 算
    plans = EX.plan_orders({"ETHUSDT": 0.2}, equity=20_000.0, positions=[],
                           price_of={"ETHUSDT": 110_000.0}, limits=lim)
    o = _orders(plans)
    chk("P4 equity 经 sizing_equity 收口到 equity_cap=10000（目标名义 2000）",
        len(o) == 1 and abs(float(o[0]["notional"]) - 2000.0) < 0.01,
        str(o[0].get("notional") if o else plans))
    chk("P4 sizing 基数 = 10000（不是 20000）",
        abs(float(EX.risk_mod.sizing_equity(20_000.0, lim)) - 10_000.0) < 1e-9,
        str(EX.risk_mod.sizing_equity(20_000.0, lim)))

    print(f"\n合计：PASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
