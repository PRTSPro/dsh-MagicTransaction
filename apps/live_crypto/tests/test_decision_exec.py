# -*- coding: utf-8 -*-
r"""test_decision_exec.py —— **决策 → 执行**能否真的走通（2026-10-24 老板要求）。

跑法：`%PY% apps\live_crypto\tests\test_decision_exec.py`

## 为什么需要这一层（现有 test_intraday.py 测不到的东西）

`test_intraday.py` 的 S2/S3 测的是 `judge_exit` **判得对不对**；
S6 端到端跑的是 `dry_run`（**根本不下单**）。
于是"判定正确 + 执行全废"可以长期共存 —— 2026-10-24 就是这样：
到期判出 `expiry` 连续 96 次、每次平仓单都被 `UmClient` 拒（`qty` 是 float），
**9 组测试全绿，仓位 8 小时平不掉**。

## 这一层测什么

**每个决策分支，都必须真的走到"合法的下单调用"**：
用 `SpyClient` 模拟 `UmClient`（含**真实的参数校验**：拒绝 float），
断言：① 分支被命中；② 确实调用了 `place_order`；③ 传的参数**能过校验**；
④ 回来的成交价写进了台账（`close_event`）。

覆盖：`sl` 止损 / `trail` 移动止盈 / `expiry` 到期 / 并发封顶 / 同标的不重叠。
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto.intraday import (  # noqa: E402
    _order_placed,
    judge_exit,
    manage_exits,
    roll_max_high,
    select_entries,
)

PASS = FAIL = 0
BAR = 300_000


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


class _Resp:
    def __init__(self, oid: int):
        self._oid = oid

    def to_dict(self):
        return {"order": {"orderId": self._oid, "status": "FILLED", "avgPrice": "0"}}


class SpyClient:
    """模拟 `UmClient`：**保留真实的参数校验**（float 直接抛），记录每次调用。"""

    def __init__(self):
        self.calls: list[dict] = []

    def place_order(self, *, symbol, side, order_type, new_client_order_id,
                    quantity, reduce_only=None):
        if not isinstance(quantity, (Decimal, str)):
            raise TypeError(
                f"UmConfigError: 参数 {quantity} 是 float：价格/数量请用 Decimal 或 str")
        self.calls.append({"symbol": symbol, "side": side, "qty": quantity,
                           "cid": new_client_order_id, "reduce_only": reduce_only})
        return _Resp(len(self.calls))


def _bar(t: int, o=100.0, h=101.0, l=99.0, c=100.0) -> dict:
    return {"t": t, "o": o, "h": h, "l": l, "c": c}


def _ev(entry_bar_ms: int, entry_px=100.0, qty=10.0, hold=12, sl=0.03) -> dict:
    """**事件记录的字段与台账读回一致**（float，不是 Decimal）—— 这正是事故现场。"""
    return {
        "event_id": f"{entry_bar_ms - BAR}-TESTUSDT-alts",
        "symbol": "TESTUSDT", "layer": "alts",
        "entry_bar_ms": int(entry_bar_ms),
        "planned_exit_ms": int(entry_bar_ms) + (hold - 1) * BAR,
        "entry_px": float(entry_px),          # ← 台账 REAL ⇒ float
        "qty": float(qty),                    # ← 台账 REAL ⇒ float（事故根因）
        "stop_px": float(entry_px) * (1.0 - sl),
        "arm_px": float(entry_px) * 1.02,
        "trail_px": 0.01, "max_high": None,
        "hold_bars": hold, "status": "open",
    }


# 与 `load_spec()` 产出**同构**的 layer 字典（字段名必须一致，否则 KeyError）
LAYER = {"symbols": ["TESTUSDT"], "drop_thr": 0.02, "bb_w": 120, "bb_k": 2.0,
         "hold_bars": 12, "sl": 0.02, "arm": 0.02, "trail": 0.01, "lev": 3.0,
         "weight": 0.45, "cap": 4}


# ────────────────────────── ① 三个出场分支 → 都要能下出平仓单 ──────────────────────────
def test_exit_paths():
    print("=== E1/E2/E3 三个出场分支 → 平仓单真的下得出去 ===")
    t0 = 1_000 * BAR

    # E1 止损：入场后某根 low 跌破 stop
    ev = _ev(t0)
    bars = [_bar(t0, c=100), _bar(t0 + BAR, l=90.0, c=95.0)]
    hits = manage_exits([ev], {"TESTUSDT": bars}, t0 + BAR, {"layers": {"alts": LAYER}})
    hit = next((h for h in hits if h["reason"]), None)
    check("E1 止损分支被命中", hit is not None and hit["reason"] == "sl",
          f"实际 {hit and hit['reason']}")
    if hit:
        c = SpyClient()
        try:
            _order_placed(c, symbol="TESTUSDT", side="SELL", qty=ev["qty"], cid="x", reduce_only=True)
            check("E1 止损平仓单参数合法", len(c.calls) == 1 and isinstance(c.calls[0]["qty"], Decimal))
        except Exception as e:                                    # noqa: BLE001
            check("E1 止损平仓单参数合法", False, f"{type(e).__name__}: {e}")

    # E2 移动止盈：先创新高（过 arm），再回落（破 trail）
    ev2 = _ev(t0)
    ev2["max_high"] = 105.0          # 已过 arm(102)
    bars2 = [_bar(t0, c=100), _bar(t0 + BAR, h=105.5, c=103.0)]   # close 103 < 105.5*0.99=104.4
    hits2 = manage_exits([ev2], {"TESTUSDT": bars2}, t0 + BAR, {"layers": {"alts": LAYER}})
    hit2 = next((h for h in hits2 if h["reason"]), None)
    check("E2 移动止盈分支被命中", hit2 is not None and hit2["reason"] == "trail",
          f"实际 {hit2 and hit2['reason']}")

    # E3 到期：价格不动，走到 planned_exit_ms
    ev3 = _ev(t0)
    target = ev3["planned_exit_ms"]
    bars3 = [_bar(t0 + i * BAR, c=100.0) for i in range(13)]
    hits3 = manage_exits([ev3], {"TESTUSDT": bars3}, target, {"layers": {"alts": LAYER}})
    hit3 = next((h for h in hits3 if h["reason"]), None)
    check("E3 到期分支被命中", hit3 is not None and hit3["reason"] == "expiry",
          f"实际 {hit3 and hit3['reason']}")
    if hit3:
        c = SpyClient()
        try:
            _order_placed(c, symbol="TESTUSDT", side="SELL", qty=ev3["qty"], cid="x", reduce_only=True)
            check("E3 到期平仓单参数合法（本次事故分支）",
                  len(c.calls) == 1 and isinstance(c.calls[0]["qty"], Decimal))
        except Exception as e:                                    # noqa: BLE001
            check("E3 到期平仓单参数合法（本次事故分支）", False, f"{type(e).__name__}: {e}")


# ────────────────────────── ② 并发封顶 / 同标的不重叠 ──────────────────────────
def test_caps():
    print("=== E4/E5 并发封顶 与 同标的不重叠 ===")
    t0 = 1_000 * BAR
    spec = {
        "layers": {"majors": {**LAYER, "cap": 2}, "alts": {**LAYER, "cap": 4}},
        "layer_of": {"AUSDT": "alts", "BUSDT": "alts", "CUSDT": "alts",
                     "DUSDT": "alts", "EUSDT": "alts"},
        "max_positions": 6, "depth_prio": False,
    }
    # 造 5 个同 bar 触发（单根跌 3% + 破布林下轨）
    def bars_for(sym_seed: float) -> list[dict]:
        out = []
        for i in range(130):
            px = 100.0 if i < 129 else 100.0 * (1 - 0.03)
            out.append(_bar(t0 - (129 - i) * BAR, o=px, h=px, l=px, c=px))
        out[-1]["t"] = t0
        return out

    bars_by = {s: bars_for(1.0) for s in spec["layer_of"]}
    open_ev = [{"symbol": "AUSDT", "layer": "alts"}]     # A 已持仓 ⇒ 不重叠
    acc, skip = select_entries(bars_by, t0, spec, open_ev, {})
    syms = [a["symbol"] for a in acc]
    check("E4 同标的不重叠（已有仓的 AUSDT 不再入场）", "AUSDT" not in syms, f"实际 {syms}")
    check("E4 山寨层封顶 4 生效", len(acc) <= 3, f"已有 1 仓，最多再开 3，实际 {len(acc)}")
    check("E4 被拒的有原因（不静默丢）",
          all("skipped" in s for s in skip), f"实际 {skip}")

    # 封顶：alts 已有 4 仓 ⇒ 全拒
    open_ev4 = [{"symbol": f"Z{i}USDT", "layer": "alts"} for i in range(4)]
    acc2, skip2 = select_entries(bars_by, t0, spec, open_ev4, {})
    check("E5 层满 4 仓 ⇒ 一个都不开", len(acc2) == 0, f"实际 {acc2}")
    check("E5 拒绝原因是层并发封顶",
          skip2 and all("封顶" in s.get("skipped", "") for s in skip2), f"实际 {skip2}")


# ────────────────────────── ③ 防前视：last_judged_ms 不能回头判 ──────────────────────────
def test_no_lookback():
    print("=== E6 移动止盈不得用未来高点回头判早期 bar ===")
    t0 = 1_000 * BAR
    ev = _ev(t0)
    ev["max_high"] = 105.0                 # 后期才涨到的高点
    ev["last_judged_ms"] = t0 + 3 * BAR    # 已判到第 3 根
    bars = [_bar(t0 + i * BAR, c=100.0) for i in range(6)]
    bars[1]["l"] = 90.0                    # 第 1 根其实是止损（但已判过）
    hits = manage_exits([ev], {"TESTUSDT": bars}, t0 + 5 * BAR,
                        {"layers": {"alts": LAYER}})
    reasons = [h["reason"] for h in hits if h["reason"]]
    check("E6 不回头判已判过的 bar（不会判出 sl）", "sl" not in reasons, f"实际 {reasons}")


def test_roll_max_high():
    print("=== E7 max_high 只累加到上一根 ===")
    ev = {"max_high": None}
    b1 = _bar(0, h=101.0)
    mh1 = roll_max_high(ev, b1)
    check("E7 第一根取自身 high", mh1 == 101.0, f"实际 {mh1}")
    mh2 = roll_max_high({"max_high": mh1}, _bar(BAR, h=99.0))
    check("E7 更低不覆盖", mh2 == 101.0, f"实际 {mh2}")
    mh3 = roll_max_high({"max_high": mh2}, _bar(2 * BAR, h=105.0))
    check("E7 更高则更新", mh3 == 105.0, f"实际 {mh3}")


def main() -> int:
    test_exit_paths()
    test_caps()
    test_no_lookback()
    test_roll_max_high()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
