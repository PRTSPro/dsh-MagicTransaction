# -*- coding: utf-8 -*-
r"""test_algo_fill_resolve.py —— 条件单触发的成交必须归回我方台账（DEF-20261113-06）。

跑法：`%PY% apps\live_crypto\tests\test_algo_fill_resolve.py`

## 病灶（2026-11-13 演练暴露的 R4 缺口）

实盘止损 = `magic.sync_signal_stops` 挂的 `closePosition=true` 条件单（2026-11-11 老板令）。
条件单触发时是**交易所**生成真实订单，我们没发单 ⇒ `orders` 表没有行 ⇒
`userTrades` 的 `clientOrderId` 恒空 ⇒ `fills.client_order_id` 永远 NULL ⇒
对账把这笔成交判 `EXTRA_ORDER`（"有人绕过引擎动了账户"）。**真触发时它一定会误报**。

## 判据取向（双向可证伪 —— 改哪边都会红）

| 用例 | 把哪条改宽/改窄会红 |
|:--|:--|
| `A 正常单不发反查请求` | 去掉"只查有未归成交的符号" ⇒ 每轮 57 次全量查询（用例 A 断言 `calls == 0`） |
| `B 条件单触发 ⇒ 归到 orders 且不再 EXTRA_ORDER` | 反查只填 `fills.client_order_id` 而不补 `orders` 行 ⇒ 对账仍报 EXTRA_ORDER |
| `C 来源不明 ⇒ 仍报 EXTRA_ORDER` | 对不上就"猜一个 cid" / 判据放宽 ⇒ 用例 C 红 |
| `D 别人的条件单不许认领` | 去掉前缀校验 ⇒ 任意 algo 单都被认成我方的 ⇒ 用例 D 红 |
| `E 反查接口炸了不许打断成交入库` | 反查异常不兜住 ⇒ `sync_fills` 抛异常 ⇒ 用例 E 红 |
| `F actualOrderId 空 ⇒ 不认领` | 把空串当 0 / 或不做非空校验 ⇒ 用例 F 红 |
| `G 幂等` | `record_algo_fill_order` 不去重 ⇒ 跑两遍多一行 orders ⇒ 用例 G 红 |
| `H 前缀不许漂移` | 改了 `magic.SIGNAL_STOP_CID_PREFIX` 却没同步 `tick.ALGO_CID_PREFIX` ⇒ 用例 H 红 |
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO / "apps"))
sys.path.insert(0, str(_REPO))

from live_crypto import magic, tick                       # noqa: E402
from live_crypto.ledger import Ledger                     # noqa: E402
from live_crypto.reconcile import KIND_EXTRA_ORDER, reconcile  # noqa: E402

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {desc}")
    else:
        FAIL += 1
        print(f"  FAIL  {desc}  {detail}")


class FakeClient:
    """只实现 `sync_fills` 用到的两个读接口（`user_trades` / `all_algo_orders`）。"""

    def __init__(self, trades: list[dict], algos: dict[str, list] | None = None,
                 algo_raises: Exception | None = None) -> None:
        self.trades = trades
        self.algos = algos or {}
        self.algo_raises = algo_raises
        self.calls: list[str] = []

    def user_trades(self, symbol: str, *, start_ms=None, end_ms=None, **kw) -> list:
        return [t for t in self.trades if t.get("symbol") == symbol]

    def all_algo_orders(self, symbol: str, *, start_ms=None, end_ms=None, limit=100,
                        algo_status=None) -> list:
        self.calls.append(symbol)
        if self.algo_raises is not None:
            raise self.algo_raises
        return list(self.algos.get(symbol, []))


def _trade(tid: int, oid: int, *, symbol="BTCUSDT", side="SELL", price="100.0",
           qty="0.002", quote="0.2000", ts_ms=1794543610000) -> dict:
    return {"id": tid, "orderId": oid, "symbol": symbol, "side": side, "price": price,
            "qty": qty, "quoteQty": quote, "commission": "0.0001",
            "commissionAsset": "USDT", "realizedPnl": "0.0", "maker": False,
            "time": ts_ms}


def _algo(aoid, cid, *, symbol="BTCUSDT", side="SELL") -> dict:
    return {"algoId": 1000000285415461, "clientAlgoId": cid, "algoType": "CONDITIONAL",
            "orderType": "STOP_MARKET", "symbol": symbol, "side": side,
            "positionSide": "BOTH", "quantity": "0.0000", "algoStatus": "TRIGGERED",
            "actualOrderId": aoid, "actualPrice": "99.5", "triggerPrice": "99.0",
            "closePosition": True, "reduceOnly": True, "createTime": 1794543000000,
            "triggerTime": 1794543610000, "workingType": "MARK_PRICE"}


def _recon(led: Ledger, client: FakeClient) -> dict:
    """只关心**订单/成交维度**的异常（权益口径另有专项测试，这里两侧都不给权益）。"""
    rep = reconcile({"orders": led.recent_orders(), "trades": led.fills_since(None)},
                    {"trades": client.trades},
                    require_equity=False, require_positions=False)
    kinds = [a.kind for a in rep.anomalies]
    return {"n_anomalies": len(kinds),
            "extra_order": sum(1 for k in kinds if k == KIND_EXTRA_ORDER),
            "kinds": kinds,
            "orphan": rep.checked.get("orders_orphan_trades")}


def main() -> int:                                            # noqa: C901
    print("== 条件单触发成交 → 归回我方台账（双向可证伪）==")

    # ---- H：前缀不许漂移（先跑，后面都靠它）
    ok("H tick.ALGO_CID_PREFIX == magic.SIGNAL_STOP_CID_PREFIX",
       tick.ALGO_CID_PREFIX == magic.SIGNAL_STOP_CID_PREFIX,
       f"{tick.ALGO_CID_PREFIX!r} vs {magic.SIGNAL_STOP_CID_PREFIX!r}")

    with tempfile.TemporaryDirectory() as td:
        # ---- A：正常单（台账已有 exch_order_id）⇒ 不发任何 algo 反查请求
        led = Ledger(Path(td) / "a.duckdb")
        led.record_intent("20261113-BTCUSDT-1", "BTCUSDT", "BUY", 0.002)
        led.record_order_result("20261113-BTCUSDT-1", 111, "FILLED", price=100.0)
        c = FakeClient([_trade(9001, 111, side="BUY")])
        out = tick.sync_fills(c, led, ["BTCUSDT"], days=1)
        ok("A 正常单：不查 allAlgoOrders（calls == 0）", c.calls == [], c.calls)
        ok("A 正常单：fills 的 cid 已回填", led.fills_since(None)[0]["client_order_id"]
           == "20261113-BTCUSDT-1", led.fills_since(None))
        ok("A 正常单：algo_resolved == 0", out.get("algo_resolved") == 0, out)

        # ---- B：条件单触发 ⇒ 补 orders 行 + fills 填 cid + 对账不再 EXTRA_ORDER
        led = Ledger(Path(td) / "b.duckdb")
        cid = "mxsl-r5e-BTCUSDT-041942-2026-11-13"
        c = FakeClient([_trade(9002, 222)], {"BTCUSDT": [_algo("222", cid)]})
        out = tick.sync_fills(c, led, ["BTCUSDT"], days=1)
        orders = led.recent_orders()
        ok("B 补了 1 行 orders（cid=clientAlgoId）",
           len(orders) == 1 and orders[0]["client_order_id"] == cid, orders)
        ok("B orders.exch_order_id == actualOrderId(222)",
           orders and int(orders[0]["exch_order_id"]) == 222, orders)
        ok("B orders.status == FILLED", orders and orders[0]["status"] == "FILLED", orders)
        ok("B fills.client_order_id 非空且等于 cid",
           led.fills_since(None)[0]["client_order_id"] == cid, led.fills_since(None))
        r = _recon(led, c)
        ok("B 对账 0 条 EXTRA_ORDER（不再报孤儿单）", r["extra_order"] == 0, r)
        ok("B checked.orders_orphan_trades == 0", r["orphan"] == 0, r)
        ok("B 返回值带 algo_resolved / algo_claimed",
           out.get("algo_resolved") == 1 and len(out.get("algo_claimed") or []) == 1, out)

        # ---- C：来源不明（绝大多数真实情况）⇒ 必须照旧报 EXTRA_ORDER
        led = Ledger(Path(td) / "c.duckdb")
        c = FakeClient([_trade(9003, 333)], {"BTCUSDT": []})
        out = tick.sync_fills(c, led, ["BTCUSDT"], days=1)
        ok("C 来源不明：fills.client_order_id 仍为 NULL",
           led.fills_since(None)[0]["client_order_id"] is None, led.fills_since(None))
        ok("C 来源不明：不补 orders 行", led.recent_orders() == [], led.recent_orders())
        r = _recon(led, c)
        ok("C 对账仍报 1 条 EXTRA_ORDER", r["extra_order"] == 1, r)
        ok("C checked.orders_orphan_trades == 1", r["orphan"] == 1, r)
        ok("C algo_resolved == 0", out.get("algo_resolved") == 0, out)

        # ---- D：别人的条件单（前缀不符）不许认领
        led = Ledger(Path(td) / "d.duckdb")
        c = FakeClient([_trade(9004, 444)],
                       {"BTCUSDT": [_algo("444", "otherapp-btcusdt-1")]})
        out = tick.sync_fills(c, led, ["BTCUSDT"], days=1)
        ok("D 前缀不符：不补 orders", led.recent_orders() == [], led.recent_orders())
        ok("D 前缀不符：algo_resolved == 0", out.get("algo_resolved") == 0, out)
        ok("D 前缀不符：对账仍报 EXTRA_ORDER", _recon(led, c)["extra_order"] == 1, _recon(led, c))

        # ---- E：反查接口抛异常 ⇒ 不打断成交入库，孤儿单照旧报
        led = Ledger(Path(td) / "e.duckdb")
        c = FakeClient([_trade(9005, 555)],
                       algo_raises=RuntimeError("-5000 UNRECOGNIZED"))
        out = tick.sync_fills(c, led, ["BTCUSDT"], days=1)
        ok("E 反查异常：成交照样入库（fetched==1, added==1）",
           out.get("fetched") == 1 and out.get("added") == 1, out)
        ok("E 反查异常：algo_errors 非空", bool(out.get("algo_errors")), out)
        ok("E 反查异常：对账仍报 EXTRA_ORDER", _recon(led, c)["extra_order"] == 1, _recon(led, c))

        # ---- F：actualOrderId 为空（条件单未触发）⇒ 不认领
        led = Ledger(Path(td) / "f.duckdb")
        c = FakeClient([_trade(9006, 666)],
                       {"BTCUSDT": [_algo("", "mxsl-r5e-BTCUSDT-x-1")]})
        c.algos["BTCUSDT"][0]["actualOrderId"] = ""
        c.algos["BTCUSDT"][0]["algoStatus"] = "CANCELED"
        out = tick.sync_fills(c, led, ["BTCUSDT"], days=1)
        ok("F 空 actualOrderId：不补 orders",
           led.recent_orders() == [] and out.get("algo_resolved") == 0, out)

        # ---- G：幂等（同一批成交跑两遍）
        led = Ledger(Path(td) / "g.duckdb")
        cid = "mxsl-r5e-BTCUSDT-041942-2026-11-13"
        c = FakeClient([_trade(9007, 777)], {"BTCUSDT": [_algo("777", cid)]})
        tick.sync_fills(c, led, ["BTCUSDT"], days=1)
        tick.sync_fills(c, led, ["BTCUSDT"], days=1)
        ok("G 幂等：orders 仍 1 行", len(led.recent_orders()) == 1, led.recent_orders())
        ok("G 幂等：fills 仍 1 行", len(led.fills_since(None)) == 1, led.fills_since(None))

        # ---- I：同一 orderId 的两笔成交 ⇒ qty 求和、price 取成交额加权
        led = Ledger(Path(td) / "i.duckdb")
        cid = "mxsl-r5e-BTCUSDT-041942-2026-11-13"
        c = FakeClient([_trade(9008, 888, qty="0.001", quote="0.1000"),
                        _trade(9009, 888, qty="0.001", quote="0.1020")],
                       {"BTCUSDT": [_algo("888", cid)]})
        tick.sync_fills(c, led, ["BTCUSDT"], days=1)
        o = led.recent_orders()[0]
        ok("I 两笔成交：orders.qty == 0.002", abs(float(o["qty"]) - 0.002) < 1e-12, o)
        ok("I 两笔成交：orders.price == 101.0（成交额加权）",
           abs(float(o["price"]) - 101.0) < 1e-9, o)

    print(f"\n== 结果：{PASS} PASS / {FAIL} FAIL ==")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
