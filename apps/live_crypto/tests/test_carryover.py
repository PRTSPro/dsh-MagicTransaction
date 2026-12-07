# -*- coding: utf-8 -*-
r"""test_carryover.py —— 换策略遗留持仓的「接续 + 清理」判据（2026-12-07 老板令）。

跑法：`%PY% apps\live_crypto\tests\test_carryover.py`

## 病灶（2026-12-07 实测，两轮）

换策略 = 新容器 + 新卷（新台账）。交易所账户上还压着上一个策略的 7 个仓，新台账没有它们的
开仓侧 ⇒ 对账 8 条 `POSITION_MISMATCH` ⇒ 容器 `unhealthy`。
第一版用"合成接续基线"（假成交）补，实测更糟：基线自己落在 2 天成交窗口内 ⇒ 7 条
`MISSING_ORDER`，窗口内的老成交又被拉一遍 ⇒ 2 条重复计数 ⇒ 16 条异常。
⇒ 本版改为**回填真实成交 + 真实订单**，合成行只留给"比可查历史更老"的残余。

## 判据取向（改哪边都会红）

| 用例 | 把哪条改宽/改窄会红 |
|:--|:--|
| `A 方向由 positionAmt 符号决定` | 多头发 BUY / 空头发 SELL ⇒ 开反向仓 ⇒ A 红 |
| `B 一律 reduceOnly=True` | 某一笔回退成 False ⇒ B 红 |
| `C 数量 = abs(positionAmt)` 且按 stepSize 量化 | 少平/多平/不量化 ⇒ C 红 |
| `D 回填真成交 + 真订单后本地净仓 == 交易所` | 不补历史 / 只补一半 ⇒ D 红 |
| `E 平完必须回读为 0 才继续` | 不回读就平下一笔 ⇒ E 红 |
| `F 平完出现反向仓 ⇒ REVERSED 并停` | 把反向当"已平" ⇒ F 红 |
| `G 非遗留仓（本地已有成交）不许碰` | 把 ACTUSDT 当遗留 ⇒ G 红 |
| `H 幂等` | 重复跑重复写成交/订单 ⇒ H 红 |
| `I dry-run 不下单` | dry 也发 `place_order` ⇒ I 红 |
| `J 残余基线：只有历史比窗口更老才写，且 ts 在窗口之前` | 拿合成行顶替真历史 ⇒ J 红 |
| `K 回填后对账不报 EXTRA_ORDER / MISSING_ORDER` | 只补 fills 不补 orders ⇒ K 红 |
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO / "apps"))
sys.path.insert(0, str(_REPO))

from live_crypto import carryover as CO                      # noqa: E402
from live_crypto import reconcile as RC                      # noqa: E402
from live_crypto.executor import SYSTEM_CID_RE               # noqa: E402
from live_crypto.ledger import Ledger                        # noqa: E402

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {desc}")
    else:
        FAIL += 1
        print(f"  FAIL  {desc}  {detail}")


_SPEC = {
    "DOGEUSDT": ("1", "1", "10000000"),
    "BTCUSDT": ("0.0001", "0.0001", "1000"),
    "BNBUSDT": ("0.01", "0.01", "10000"),
    "ACTUSDT": ("1", "1", "10000000"),
}


def _symbol_info(sym: str) -> dict:
    step, mn, mx = _SPEC.get(sym, ("0.001", "0.001", "1000000"))
    return {"symbol": sym, "filters": [
        {"filterType": "LOT_SIZE", "stepSize": step, "minQty": mn, "maxQty": mx},
        {"filterType": "MARKET_LOT_SIZE", "stepSize": step, "minQty": mn, "maxQty": mx},
    ]}


class FakeClient:
    """只实现 carryover 用到的接口；`on_close` 决定平完之后的 `positionAmt`。"""

    def __init__(self, positions: dict[str, float], *, trades: dict[str, list] | None = None,
                 orders: dict[str, list] | None = None, on_close=None) -> None:
        self.pos = dict(positions)
        self.trades = trades or {}
        self.orders = orders or {}
        self.on_close = on_close or (lambda sym, amt, side: 0.0)
        self.placed: list[dict] = []
        self._oid = 1000

    # ---- 读 ----
    def position_risk(self, symbol: str | None = None):
        items = list(self.pos.items()) if not symbol else [(symbol, self.pos.get(symbol, 0.0))]
        return [{"symbol": s, "positionAmt": str(v), "entryPrice": "2.0",
                 "markPrice": "2.0", "positionSide": "BOTH", "leverage": "2",
                 "marginType": "isolated", "unRealizedProfit": "0"} for s, v in items]

    def symbol_info(self, symbol: str, *, refresh: bool = False) -> dict:
        return _symbol_info(symbol)

    def user_trades(self, symbol: str, *, start_ms=None, end_ms=None, **kw) -> list:
        return [t for t in (self.trades.get(symbol) or [])
                if t.get("time", 0) >= (start_ms or 0)]

    def _request(self, method, path, pairs=(), **kw):
        if path == "/fapi/v1/allOrders":
            sym = dict(pairs).get("symbol", "")
            return list(self.orders.get(sym) or [])
        raise AssertionError(f"unexpected _request {path}")

    # ---- 写 ----
    def place_order(self, **kw):
        self.placed.append(kw)
        self._oid += 1
        sym = kw["symbol"]
        self.pos[sym] = self.on_close(sym, self.pos.get(sym, 0.0), kw["side"])
        q = float(kw["quantity"])
        return type("R", (), {"order": {
            "orderId": self._oid, "symbol": sym, "status": "FILLED",
            "side": kw["side"], "type": "MARKET", "origQty": str(q),
            "executedQty": str(q), "avgPrice": "2.0",
            "clientOrderId": kw["new_client_order_id"]},
            "client_order_id": kw["new_client_order_id"],
            "post_attempts": 1, "dedupe": "none"})()


def _fresh(tmp: Path, *, fills: list[dict] | None = None) -> Ledger:
    led = Ledger(tmp / "ledger.duckdb")
    if fills:
        led.record_fills(fills)
    return led


def _fill(sym: str, side: str, qty: float, tid: int, *, price: float = 2.0,
          ts: str = "2026-12-06T00:00:00") -> dict:
    return {"trade_id": tid, "order_id": tid, "client_order_id": None, "symbol": sym,
            "side": side, "price": price, "qty": qty, "quote_qty": qty * price,
            "fee": 0.01, "fee_asset": "USDT", "realized_pnl": 0.0, "is_maker": False,
            "ts": ts}


def _trade(sym: str, side: str, qty: float, tid: int, *, px: float = 2.0) -> dict:
    now = int(time.time() * 1000) - 3600_000
    return {"id": tid, "orderId": 50000 + tid, "symbol": sym, "side": side,
            "price": str(px), "qty": str(qty), "quoteQty": str(qty * px),
            "commission": "0.1", "commissionAsset": "USDT", "realizedPnl": "0",
            "maker": False, "time": now}


def _order(sym: str, oid: int, side: str, qty: float, *, status: str = "FILLED",
           cid: str | None = None) -> dict:
    now = int(time.time() * 1000) - 3600_000
    return {"orderId": oid, "symbol": sym, "side": side, "type": "MARKET",
            "origQty": str(qty), "executedQty": str(qty), "cumQuote": str(qty * 2.0),
            "status": status, "clientOrderId": cid if cid is not None
            else f"20261205-{sym}-000000-1", "reduceOnly": False,
            "time": now, "updateTime": now}


def main() -> int:
    print("=== A/B/C 方向、reduceOnly、数量 ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        led = _fresh(tmp)
        legacy = {"DOGEUSDT": 11516.0, "BTCUSDT": -0.0085, "BNBUSDT": 1.18}
        cli = FakeClient(dict(legacy))
        foreign = CO.foreign_positions(cli, led)
        ok("A0 识别出 3 个遗留仓", sorted(p["symbol"] for p in foreign) == sorted(legacy),
           [p["symbol"] for p in foreign])
        res = CO.close_all(cli, led, foreign, utc_date="20261207")
        ok("A1 平仓全部成功", res["ok"] and res["n_ok"] == 3, res.get("stopped_at"))
        by_sym = {p["symbol"]: p for p in cli.placed}
        ok("A2 多头发 SELL", by_sym["DOGEUSDT"]["side"] == "SELL", by_sym["DOGEUSDT"]["side"])
        ok("A3 空头发 BUY", by_sym["BTCUSDT"]["side"] == "BUY", by_sym["BTCUSDT"]["side"])
        ok("B  全部 reduceOnly=True",
           all(p.get("reduce_only") is True for p in cli.placed),
           [p.get("reduce_only") for p in cli.placed])
        ok("C1 数量 = |positionAmt|（DOGE 11516）",
           float(by_sym["DOGEUSDT"]["quantity"]) == 11516.0, by_sym["DOGEUSDT"]["quantity"])
        ok("C2 BTC 按 stepSize=0.0001 量化", str(by_sym["BTCUSDT"]["quantity"]) == "0.0085",
           by_sym["BTCUSDT"]["quantity"])

    print("=== D 回填真成交 + 真订单后本地净仓 == 交易所 ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        led = _fresh(tmp)
        cli = FakeClient(
            {"DOGEUSDT": 100.0, "BNBUSDT": -5.0},
            trades={"DOGEUSDT": [_trade("DOGEUSDT", "BUY", 100.0, 1)],
                    "BNBUSDT": [_trade("BNBUSDT", "SELL", 5.0, 2)]},
            orders={"DOGEUSDT": [_order("DOGEUSDT", 50001, "BUY", 100.0)],
                    "BNBUSDT": [_order("BNBUSDT", 50002, "SELL", 5.0)]})
        b = CO.backfill_history(cli, led, ["DOGEUSDT", "BNBUSDT"], days=7)
        net = CO._net_by_symbol(led)
        ok("D1 补进 2 条真成交", b["fills_sync"]["added"] == 2, b["fills_sync"])
        ok("D2 补进 2 个真订单", len(b["orders_added"]) == 2, b["orders_added"])
        ok("D3 DOGE 本地净仓 100", net.get("DOGEUSDT") == 100.0, net)
        ok("D4 BNB 本地净仓 -5", net.get("BNBUSDT") == -5.0, net)
        ok("D5 账实核对 2/2 OK", all(c["ok"] for c in b["check"]), b["check"])
        ok("D6 不需残余基线", b["residual"] == [], b["residual"])

    print("=== E 平完回读不为 0 ⇒ 停，不许平下一笔 ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        led = _fresh(tmp)
        cli = FakeClient({"DOGEUSDT": 100.0, "BNBUSDT": 1.0},
                         on_close=lambda s, amt, side: 40.0)      # 平不干净
        fo = CO.foreign_positions(cli, led)
        res = CO.close_all(cli, led, fo, utc_date="20261207")
        ok("E1 第一笔就停（NOT_FLAT）", (not res["ok"]) and
           (res["stopped_at"] or {}).get("code") == "NOT_FLAT", res.get("stopped_at"))
        ok("E2 只发了 1 笔单", len(cli.placed) == 1, len(cli.placed))
        ok("E3 剩余数量进读数", res["closed"][0].get("amt_after") == 40.0, res["closed"][0])

    print("=== F 平完出现反向仓 ⇒ REVERSED ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        led = _fresh(tmp)
        cli = FakeClient({"DOGEUSDT": 100.0},
                         on_close=lambda s, amt, side: -100.0)    # 反向残余
        fo = CO.foreign_positions(cli, led)
        res = CO.close_all(cli, led, fo, utc_date="20261207")
        ok("F1 判 REVERSED", (res["stopped_at"] or {}).get("code") == "REVERSED",
           res.get("stopped_at"))
        ok("F2 反向不许算成功", res["n_ok"] == 0, res["n_ok"])

    print("=== G 非遗留仓（本地已有成交）不许碰 ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        led = _fresh(tmp, fills=[_fill("ACTUSDT", "BUY", 12008.0, 95273840, price=0.00997)])
        cli = FakeClient({"ACTUSDT": 12008.0, "DOGEUSDT": 11516.0})
        fo = CO.foreign_positions(cli, led)
        ok("G1 只识别 DOGE（ACT 本地已有成交）", [p["symbol"] for p in fo] == ["DOGEUSDT"],
           [p["symbol"] for p in fo])
        ok("G2 skip 兜底", all(p["symbol"] != "ACTUSDT" for p in
                              CO.foreign_positions(cli, led, skip=["ACTUSDT"])))
        ok("G3 only 限定", [p["symbol"] for p in
                           CO.foreign_positions(cli, led, only=["DOGEUSDT"])] == ["DOGEUSDT"])

    print("=== H 幂等：重复 backfill 不重复写 ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        led = _fresh(tmp)
        cli = FakeClient({"DOGEUSDT": 100.0},
                         trades={"DOGEUSDT": [_trade("DOGEUSDT", "BUY", 100.0, 7)]},
                         orders={"DOGEUSDT": [_order("DOGEUSDT", 50007, "BUY", 100.0)]})
        b1 = CO.backfill_history(cli, led, ["DOGEUSDT"], days=7)
        b2 = CO.backfill_history(cli, led, ["DOGEUSDT"], days=7)
        ok("H1 第一次：1 成交 + 1 订单",
           b1["fills_sync"]["added"] == 1 and len(b1["orders_added"]) == 1, b1)
        ok("H2 第二次：0 成交 + 0 订单",
           b2["fills_sync"]["added"] == 0 and b2["orders_added"] == [], b2)
        ok("H3 第二次账实仍一致", all(c["ok"] for c in b2["check"]), b2["check"])

    print("=== I dry-run 不写不下单 ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        led = _fresh(tmp)
        cli = FakeClient({"DOGEUSDT": 100.0})
        fo = CO.foreign_positions(cli, led)
        b = CO.backfill_history(cli, led, ["DOGEUSDT"], days=7, dry_run=True)
        ok("I1 dry 回填不写", b.get("note", "").startswith("dry-run") and
           led.stats().get("fills", 0) == 0, led.stats())
        res = CO.close_all(cli, led, fo, utc_date="20261207", dry_run=True)
        ok("I2 dry 不发单", cli.placed == [], cli.placed)
        ok("I3 dry 结果标 dry_run", res["dry_run"] is True and res["n_ok"] == 1, res)

    print("=== J 残余基线：只有历史比窗口更老才写，且 ts 在窗口之前 ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        led = _fresh(tmp)
        cli = FakeClient({"DOGEUSDT": 500.0})        # 有仓、窗口内没有任何成交
        b = CO.backfill_history(cli, led, ["DOGEUSDT"], days=2)
        ok("J1 写了 1 条残余基线", len(b["residual"]) == 1, b["residual"])
        rows = [r for r in led.fills_since() if str(r.get("client_order_id", ""))
                .startswith(CO.CARRYOVER_CID_PREFIX)]
        ok("J2 cid 带 carryover- 前缀", rows and
           str(rows[0]["client_order_id"]).startswith("carryover-"), rows)
        ok("J3 cid 不匹配系统 cid 形状", rows and
           not SYSTEM_CID_RE.match(str(rows[0]["client_order_id"])), rows)
        ok("J4 trade_id 为负", rows and int(rows[0]["trade_id"]) < 0, rows)
        import duckdb                                        # noqa: PLC0415
        _c = duckdb.connect(str(led.path), read_only=True)
        try:
            _pnl, _fee = _c.execute(
                "SELECT realized_pnl, fee FROM fills WHERE client_order_id LIKE 'carryover-%'"
            ).fetchone()
        finally:
            _c.close()
        ok("J5 realized_pnl/fee 均为 0",
           float(_pnl or 0) == 0 and float(_fee or 0) == 0, (_pnl, _fee))
        ok("J6 ts 严格早于窗口起点（否则会被当成窗口内成交 ⇒ MISSING_ORDER）",
           rows and str(rows[0]["ts"]) <
           time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(b["window_start_ms"] / 1000)),
           rows)
        ok("J7 账实一致", all(c["ok"] for c in b["check"]), b["check"])

    print("=== K 回填后对账不报 EXTRA_ORDER / MISSING_ORDER ===")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        led = _fresh(tmp)
        tr = [_trade("DOGEUSDT", "BUY", 100.0, 11)]
        cli = FakeClient({"DOGEUSDT": 100.0}, trades={"DOGEUSDT": tr},
                         orders={"DOGEUSDT": [_order("DOGEUSDT", 50011, "BUY", 100.0)]})
        CO.backfill_history(cli, led, ["DOGEUSDT"], days=7)
        win = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 2 * 86400))
        local = {"orders": led.recent_orders(since_ts=win), "trades": led.fills_since(since_ts=win),
                 "positions": [{"symbol": "DOGEUSDT", "positionAmt": 100.0, "entryPrice": 2.0}]}
        exch = {"orders": [], "trades": tr,
                "positions": [{"symbol": "DOGEUSDT", "positionAmt": "100.0",
                               "entryPrice": "2.0"}]}
        rep = RC.reconcile(local, exch, require_equity=False)
        kinds = [a.kind for a in rep.anomalies]
        ok("K1 无 EXTRA_ORDER", RC.KIND_EXTRA_ORDER not in kinds, kinds)
        ok("K2 无 MISSING_ORDER", RC.KIND_MISSING_ORDER not in kinds, kinds)
        ok("K3 无 POSITION_MISMATCH", RC.KIND_POSITION_MISMATCH not in kinds, kinds)
        # 反向证伪：不补订单就该报 EXTRA_ORDER（说明 K1 不是空判）
        rep2 = RC.reconcile({"orders": [], "trades": led.fills_since(since_ts=win),
                             "positions": []}, exch, require_equity=False,
                            require_positions=False)
        ok("K4 对照：不补订单 ⇒ 报 EXTRA_ORDER", RC.KIND_EXTRA_ORDER in
           [a.kind for a in rep2.anomalies], [a.kind for a in rep2.anomalies])

    print(f"=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
