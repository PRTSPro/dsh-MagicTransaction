# -*- coding: utf-8 -*-
r"""test_protective_stops.py —— 交易所侧兜底止损的回归（DEF-20261031-08）。

跑法：`%PY% apps\live_crypto\tests\test_protective_stops.py`

## 这条缺陷（本文件是它的护栏）

2026-10-31 实盘自查：实盘 5 笔订单**全是 MARKET，没有一张 STOP**，
止损只活在"5m bar 收盘后由策略算 `held_p`/`sig`"里 ⇒ 容器 OOM / 代理断 = 持仓裸奔。
`liquidationPrice` 全仓模式恒 0 ⇒ 强平距离也没监控。

## 判据取向（改回去必红）

* 把 `ensure` 的挂单段删掉/关掉 ⇒ `places_stop_for_position` 红
* 把幂等判断去掉 ⇒ `idempotent_keeps_existing` 红（每轮重挂会撞 -4045）
* 把"数量不符先撤后挂"去掉 ⇒ `mismatched_qty_cancel_and_replace` 红
* 把 `audit` 的 `unprotected` 算成空 ⇒ `audit_reports_unprotected` 红
  （这一条是 **ac ①「现状产物化」**：修复前真实账户必须报 `n_protected=0`）

⚠️ 本文件**不连交易所**：ac ③「kill 容器后 30 分钟仍有兜底」只能部署后验，
本轮（2026-11-01 不部署）**未验证**。
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto import protective_stops as ps  # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f" —— {detail}" if detail else ""))


class _Res:
    def __init__(self, order: dict) -> None:
        self._o = order

    def to_dict(self) -> dict:
        return {"order": self._o}


class FakeClient:
    def __init__(self, positions=None, open_orders=None, step="0.001", boom_symbol=None):
        self.positions = list(positions or [])
        self._oo = list(open_orders or [])
        self.step = step
        self.boom_symbol = boom_symbol
        self.placed: list[dict] = []
        self.canceled: list = []

    def position_risk(self):
        return list(self.positions)

    def open_orders(self, symbol=None):
        return list(self._oo)

    def symbol_info(self, symbol):
        return {"symbol": symbol, "pricePrecision": 4, "filters": [
            {"filterType": "LOT_SIZE", "stepSize": self.step, "minQty": self.step}]}

    def place_algo_stop(self, *, symbol, side, quantity, trigger_price,
                        client_algo_id, reduce_only=True, working_type="MARK_PRICE"):
        if self.boom_symbol and symbol == self.boom_symbol:
            raise RuntimeError("simulated exchange failure")
        self.placed.append({"symbol": symbol, "side": side, "type": "STOP_MARKET",
                            "qty": str(quantity), "stop_price": str(trigger_price),
                            "reduce_only": reduce_only, "cid": client_algo_id})
        o = {"algoId": 800000 + len(self.placed), "symbol": symbol, "side": side,
             "type": "STOP_MARKET", "origQty": str(quantity),
             "triggerPrice": str(trigger_price), "reduceOnly": bool(reduce_only),
             "algoStatus": "NEW"}
        self._oo.append(o)
        return o

    def cancel_algo_order(self, *, algo_id=None, client_algo_id=None):
        self.canceled.append(("algo", algo_id))
        self._oo = [o for o in self._oo if o.get("algoId") != algo_id]
        return {"algoId": algo_id}

    def cancel_order(self, symbol, *, order_id=None, **kw):
        self.canceled.append((symbol, order_id))
        self._oo = [o for o in self._oo if o.get("orderId") != order_id]
        return {"orderId": order_id}

    def place_order(self, *, symbol, side, order_type, new_client_order_id,
                    quantity=None, stop_price=None, reduce_only=None, **kw):
        if self.boom_symbol and symbol == self.boom_symbol:
            raise RuntimeError("simulated exchange failure")
        self.placed.append({"symbol": symbol, "side": side, "type": order_type,
                            "qty": str(quantity), "stop_price": str(stop_price),
                            "reduce_only": reduce_only, "cid": new_client_order_id})
        o = {"orderId": 700000 + len(self.placed), "symbol": symbol, "side": side,
             "type": order_type, "origQty": str(quantity), "stopPrice": str(stop_price),
             "reduceOnly": bool(reduce_only), "status": "NEW"}
        self._oo.append(o)
        return _Res(o)


POS = [{"symbol": "MASKUSDT", "positionAmt": "1000", "entryPrice": "0.40",
        "markPrice": "0.38"}]


def test_audit() -> None:
    print("\n[audit 现状产物化（ac ①）]")
    c = FakeClient(positions=POS, open_orders=[])
    a = ps.audit(c, c.positions)
    check("audit_reports_unprotected",
          a["ok"] and a["n_positions"] == 1 and a["n_protected"] == 0
          and a["unprotected"] == ["MASKUSDT"],
          f"audit={a}")

    # 挂上之后再审计 ⇒ 必须转成已保护
    c2 = FakeClient(positions=POS, open_orders=[])
    ps.ensure(c2, c2.positions, pct=0.06)
    a2 = ps.audit(c2, c2.positions)
    check("audit_sees_protection", a2["n_protected"] == 1 and not a2["unprotected"],
          f"audit={a2}")


def test_place() -> None:
    print("\n[ensure 挂单 / 幂等 / 撤重挂]")
    c = FakeClient(positions=POS, open_orders=[])
    r = ps.ensure(c, c.positions, pct=0.06, utc_date="20261101")
    got = c.placed
    check("places_stop_for_position",
          len(got) == 1 and got[0]["side"] == "SELL" and got[0]["type"] == "STOP_MARKET"
          and got[0]["reduce_only"] is True,
          f"placed={got}")
    want = round(0.40 * (1 - 0.06), 8)
    check("stop_price_from_entry",
          len(got) == 1 and abs(float(got[0]["stop_price"]) - want) < 1e-6,
          f"stop_price={got[0]['stop_price'] if got else None} 期望≈{want}")
    check("ensure_ok_no_errors", r["ok"] and not r["errors"], f"res={r}")

    # 幂等：同一 client 再跑一次 ⇒ 不新增（交易所已有 1000 张的 stop）
    r2 = ps.ensure(c, c.positions, pct=0.06, utc_date="20261101")
    check("idempotent_keeps_existing",
          len(c.placed) == 1 and len(r2["kept"]) == 1 and not r2["placed"],
          f"placed={len(c.placed)} kept={r2['kept']}")

    # 数量不符（持仓变 1500）⇒ 先撤后挂
    c.positions = [{"symbol": "MASKUSDT", "positionAmt": "1500", "entryPrice": "0.40",
                    "markPrice": "0.38"}]
    r3 = ps.ensure(c, c.positions, pct=0.06, utc_date="20261101")
    check("mismatched_qty_cancel_and_replace",
          len(c.canceled) == 1 and len(c.placed) == 2
          and Decimal(c.placed[-1]["qty"]) == Decimal("1500"),
          f"canceled={c.canceled} placed={[p['qty'] for p in c.placed]}")


def test_safety() -> None:
    print("\n[安全边界：dry_run / 异常隔离 / 参数闸]")
    c = FakeClient(positions=POS, open_orders=[])
    r = ps.ensure(c, c.positions, pct=0.06, dry_run=True, utc_date="20261101")
    check("dry_run_places_nothing", not c.placed and len(r["placed"]) == 1, f"placed={c.placed}")

    # 一个标的失败不影响另一个
    c2 = FakeClient(positions=[
        {"symbol": "BOOMUSDT", "positionAmt": "10", "entryPrice": "2.0", "markPrice": "2.0"},
        {"symbol": "OKUSDT", "positionAmt": "20", "entryPrice": "3.0", "markPrice": "3.0"},
    ], boom_symbol="BOOMUSDT")
    r2 = ps.ensure(c2, c2.positions, pct=0.06, utc_date="20261101")
    check("error_isolated_per_symbol",
          (not r2["ok"]) and any(e["symbol"] == "BOOMUSDT" for e in r2["errors"])
          and [p["symbol"] for p in c2.placed] == ["OKUSDT"],
          f"placed={[p['symbol'] for p in c2.placed]} errors={r2['errors']}")

    # 太窄的 pct（会和策略信号打架）必须拒绝，不许静默夹紧
    try:
        ps.ensure(FakeClient(positions=POS), POS, pct=0.001, utc_date="20261101")
        check("too_narrow_pct_rejected", False, "pct=0.001 竟然没抛")
    except ValueError:
        check("too_narrow_pct_rejected", True)

    # 缺省开关 off（新机制首次上线不自动生效）
    check("guard_off_by_default", ps.guard_enabled({}) is False, "")
    check("guard_on_by_env", ps.guard_enabled({"ADATA_STOP_GUARD": "on"}) is True, "")
    # 非法 pct 回缺省（不静默放宽/收紧）
    check("bad_pct_falls_back", ps.stop_pct({"ADATA_STOP_LOSS_PCT": "abc"}) == ps.DEFAULT_STOP_PCT,
          f"got={ps.stop_pct({'ADATA_STOP_LOSS_PCT': 'abc'})}")
    check("pct_too_wide_falls_back", ps.stop_pct({"ADATA_STOP_LOSS_PCT": "0.9"}) == ps.DEFAULT_STOP_PCT,
          f"got={ps.stop_pct({'ADATA_STOP_LOSS_PCT': '0.9'})}")


def test_no_position() -> None:
    print("\n[无持仓不打单]")
    c = FakeClient(positions=[], open_orders=[])
    r = ps.ensure(c, [], pct=0.06, utc_date="20261101")
    check("no_positions_no_orders", not c.placed and r["checked"] == 0, f"res={r}")


def main() -> int:
    print("== test_protective_stops（DEF-20261031-08）==")
    test_audit()
    test_place()
    test_safety()
    test_no_position()
    print(f"\n== {PASS} PASS / {FAIL} FAIL ==")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
