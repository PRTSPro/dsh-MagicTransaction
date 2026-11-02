# -*- coding: utf-8 -*-
r"""test_magic_chain.py —— **magic 全链路下单**回归（2026-10-28 新建）。

跑法：`%PY% apps\live_crypto\tests\test_magic_chain.py`（rc=0 全绿）

## 为什么还要这一层（现有三层的盲区）

| 现有测试 | 覆盖 | 盲区 |
|:--|:--|:--|
| `test_bars_cache` T9 | 缓存窗口 / 冷启动 fail-closed | **EXEC=off**，一张单都不下 |
| `window_parity` | 策略信号 vs 长窗口 | 不碰执行层 |
| `test_target_semantics` | plan/gate 的**纯函数**语义 | 手工造 plans，不经过真实 target→plan 链 |

⇒ 本文件补的就是"**把真实策略目标一路变成真会发给币安的那张单**"：
`map_targets`（策略行 → 目标）→ `plan_orders`（目标 → 差额单）→ `execute`（闸门 → 下单 → 台账），
全程假 client（不联网），断言**座位上的每一个参数**。

判据取向：每条都能"改回错实现就变红"（例：把 `absent` 默认值改回 `close` 会红 A 组）。
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import risk as R                       # noqa: E402
from live_crypto.executor import execute, plan_orders   # noqa: E402
from live_crypto.ledger import Ledger                   # noqa: E402
from live_crypto.magic import map_targets               # noqa: E402

PASS = FAIL = 0
BAR = 300_000
TODAY = time.strftime("%Y%m%d")


def chk(name: str, got, want) -> None:
    global PASS, FAIL
    if got == want:
        PASS += 1
    else:
        FAIL += 1
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")


class FakeClient:
    """最小 `UmClient` 替身：够 `execute()` 走完整条链，并记下**真要发出去**的每一单。"""

    def __init__(self, *, equity: float = 5000.0, positions: list[dict] | None = None):
        self.equity = equity
        self._positions = positions or []
        self.orders: list[dict] = []          # place_order 的实参（要断言的原始证据）
        self.leveraged: list[tuple] = []
        self.margin_types: dict[str, str] = {}   # 2026-11-02 P4：executor 会设 ISOLATED
        self.ticker_px = "60000"
        self._id = 9000

    def _request(self, method, path, pairs=(), **kw):
        """只实现 `fill_price` 需要的那一个端点（真 `UmClient` 也是这么暴露的）。"""
        assert method == "GET" and path == "/fapi/v1/ticker/price", path
        d = {k: v for k, v in pairs}
        return {"symbol": d.get("symbol"), "price": self.ticker_px or "60000"}

    #: `query_order` 会回什么（`fill_price` 的第二级）
    query_avg = ""
    ticker_px = "0"

    def query_order(self, symbol, *, order_id=None, **kw):
        return {"avgPrice": self.query_avg or "0", "orderId": order_id}

    def _request_kline_price(self, symbol):
        return {"price": self.ticker_px}

    # --- UmClient 的方法面 ---
    def account(self):
        return {"totalMarginBalance": str(self.equity), "totalWalletBalance": str(self.equity),
                "availableBalance": str(self.equity), "totalUnrealizedProfit": "0",
                "totalPositionInitialMargin": "0"}

    def position_risk(self, symbol=None):
        return list(self._positions)

    def set_leverage(self, symbol, leverage):
        self.leveraged.append((symbol, int(leverage)))
        return {"symbol": symbol, "leverage": int(leverage)}

    def set_margin_type(self, symbol, margin_type):
        """2026-11-02 P4：executor 逐标的设 ISOLATED 并回读 `positionRisk.marginType`。"""
        self.margin_types[symbol] = str(margin_type).upper()
        return {"symbol": symbol, "marginType": str(margin_type).upper()}

    def symbol_info(self, symbol, *, refresh: bool = False):
        return {"symbol": symbol,
                "filters": [{"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
                            {"filterType": "MIN_NOTIONAL", "notional": "50"}]}

    def place_order(self, *, symbol, side, order_type, new_client_order_id,
                    quantity, reduce_only=None, **kw):
        self._id += 1
        self.orders.append({"symbol": symbol, "side": side, "type": order_type,
                            "cid": new_client_order_id, "qty": str(quantity),
                            "reduce_only": reduce_only})
        return SimpleNamespace(to_dict=lambda: {"order": {"orderId": self._id,
                                                          "status": "FILLED"}})


def _rows():
    """模拟策略在最新一根 bar 上的三类行（DEF-20261027-22 的三分）。"""
    return [
        ("BTCUSDT", 1, 0.45),      # 有信号 ⇒ 目标 0.45
        ("ETHUSDT", 1, 0.30),      # 有信号 ⇒ 目标 0.30
        ("SOLUSDT", 0, None),      # **显式平仓**
        ("XRPUSDT", None, None),   # 数据异常 ⇒ absent（不动）
    ]


def _positions():
    return [
        {"symbol": "BTCUSDT", "positionAmt": "0.02", "markPrice": "60000"},   # 1200
        {"symbol": "ETHUSDT", "positionAmt": "0.5", "markPrice": "3000"},     # 1500
        {"symbol": "SOLUSDT", "positionAmt": "10", "markPrice": "150"},       # 1500
        {"symbol": "XRPUSDT", "positionAmt": "1000", "markPrice": "0.5"},     # 500 ⇒ absent
    ]


def run_chain(*, limits=None, allowed=None, round_tag="120000"):
    targets, absent = map_targets(_rows())
    pos = _positions()
    px = {p["symbol"]: float(p["markPrice"]) for p in pos}
    lim = limits or R.RiskLimits()
    plans = plan_orders(targets, equity=5000.0, positions=pos, price_of=px, limits=lim)
    with tempfile.TemporaryDirectory() as d:
        led = Ledger(Path(d) / "ledger.duckdb")
        led.snapshot_account(equity=5000.0, wallet=5000.0, available=5000.0,
                            unrealized=0.0, margin_used=0.0, positions=[])
        cli = FakeClient(equity=5000.0, positions=pos)
        res = execute(plans, client=cli, ledger=led, limits=lim, utc_date=TODAY,
                      allowed_symbols=allowed if allowed is not None
                      else frozenset({"BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT"}),
                      round_tag=round_tag)
        # ⚠️ 临时目录在函数返回时就被清了 ⇒ 台账读数必须在**离开 with 之前**取出来
        snap = {"orders_rows": led.recent_orders(), "orders_today": led.orders_today(TODAY)}
    return {"targets": targets, "absent": absent, "plans": plans, "res": res,
            "cli": cli, **snap}


def test_chain_shape():
    print("=== A 全链路：策略行 → 目标 → 差额单 → 闸门 → 真下单 ===")
    out = run_chain()
    chk("A1 目标里 SOL 是**显式 0.0**（要平仓）", out["targets"].get("SOLUSDT"), 0.0)
    chk("A2 XRP 进 absent（数据异常，不设目标）", out["absent"], ["XRPUSDT"])
    chk("A3 缺席的 XRP 不下单", [o["symbol"] for o in out["cli"].orders].count("XRPUSDT"), 0)
    syms = sorted(o["symbol"] for o in out["cli"].orders)
    chk("A4 实际下单标的（BTC 补仓 + SOL 平仓；ETH 已在死区内不动）",
        syms, ["BTCUSDT", "SOLUSDT"])
    # 目标 0.45×5000=2250，现有 1200 ⇒ 补 1050 BUY
    btc = [o for o in out["cli"].orders if o["symbol"] == "BTCUSDT"][0]
    chk("A5 BTC 方向/类型", (btc["side"], btc["type"]), ("BUY", "MARKET"))
    chk("A6 BTC 数量按 stepSize 量化（1050/60000=0.0175→0.017）", btc["qty"], "0.017")
    # 目标 0.30×5000=1500，现有 1500 ⇒ 死区内跳过
    chk("A7 ETH 已在死区内 ⇒ 不下单", "ETHUSDT" in [o["symbol"] for o in out["cli"].orders], False)
    sol = [o for o in out["cli"].orders if o["symbol"] == "SOLUSDT"][0]
    chk("A8 SOL 平仓单是 SELL 且 reduceOnly=True", (sol["side"], sol["reduce_only"]),
        ("SELL", True))
    # 🔴 换仓轮的顺序判据（2026-10-28 实测缺陷）：减仓必须排在加仓**之前**，
    #    否则满仓时买单会被 GROSS_EXCEEDED 拦（而它本来是合法的换仓）。
    o_orders = [p for p in out["plans"] if p.get("action") == "order"]
    chk("A9 减仓单排在加仓单之前（先减后加）",
        [p["symbol"] for p in o_orders], ["SOLUSDT", "BTCUSDT"])


def test_cid_and_ledger():
    print("=== B cid 形状 + 台账落库 ===")
    out = run_chain(round_tag="123456")
    cids = [o["cid"] for o in out["cli"].orders]
    chk("B1 cid 带日期+标的+轮次+序号",
        all(c.startswith(TODAY) and "-123456-" in c for c in cids), True)
    chk("B2 cid 互不相同", len(set(cids)), len(cids))
    chk("B3 台账当日笔数 = 下出去的笔数",
        out["orders_today"], len(out["cli"].orders))
    chk("B4 台账记录到成交状态（FILLED）",
        sorted({r.get("status") for r in out["orders_rows"]}), ["FILLED"])
    # 🔴 成交价（2026-10-28）：没有它事后无法归因盈亏。市价单 `avgPrice` 常回 0
    #    ⇒ 必须落到 `ticker.price`，并把来源如实记下。
    chk("B5 台账记下了成交价", all(r.get("price") for r in out["orders_rows"]), True)
    chk("B6 记下成交价来源", sorted({r.get("px_source") for r in out["orders_rows"]}),
        ["ticker.price"])


def test_risk_blocks_reach_the_wire():
    print("=== C 风控真的挡在「发给交易所」之前 ===")
    # 白名单只放 BTC ⇒ SOL/ETH 必须被 R_SYMBOL 拦住，**不能出现在 place_order**
    out = run_chain(allowed=frozenset({"BTCUSDT"}))
    placed = {o["symbol"] for o in out["cli"].orders}
    chk("C1 白名单外的标的一单都没发出去", placed <= {"BTCUSDT"}, True)
    chk("C2 被拒的记进了 rejected（不是静默丢）",
        {r["symbol"] for r in out["res"].rejected} >= {"SOLUSDT"}, True)

    # 单笔上限压到 100 ⇒ 1050 的补仓必须被 R_NOTIONAL 拦
    out = run_chain(limits=R.RiskLimits(max_notional=100.0))
    # 单笔上限只约束**开仓**；SOL 是减仓 ⇒ 必须仍然发得出去（铁律 2：只停开仓、不锁止损）
    chk("C3 单笔上限压小后只剩减仓单（SOL）发出去",
        [o["symbol"] for o in out["cli"].orders], ["SOLUSDT"])
    chk("C4 加仓被 R_NOTIONAL 拦住", [r["code"] for r in out["res"].rejected][:1], [R.R_NOTIONAL])


def test_absent_does_not_liquidate():
    print("=== D 回归：策略异常（全 empty）时一单都不许发 ===")
    targets, absent = map_targets([("BTCUSDT", None, None)])
    pos = _positions()
    px = {p["symbol"]: float(p["markPrice"]) for p in pos}
    lim = R.RiskLimits()
    plans = plan_orders(targets, equity=5000.0, positions=pos, price_of=px, limits=lim)
    orders = [p for p in plans if p.get("action") == "order"]
    chk("D1 全 absent ⇒ 0 张 order（不是 4 张全平）", len(orders), 0)
    chk("D2 但它们都被记成 no_target", len([p for p in plans if p.get("reason") == "no_target"]), 4)


def test_day_start_invariant():
    """🔴 当日**第一笔开仓**依赖「先落 equity 快照、再评估风控」这个顺序。

    风控的日亏急停是 **fail-closed**：`day_start_equity` 不可用（<=0）⇒ **停开仓**
    （`risk.py` 的 `R_INPUT_INVALID` 分支，"不许默认没亏"）。
    所以引擎若在写快照之前就调 `execute()`，**当天第一笔开仓会被静默拒掉**——
    表现只是"有信号但没成交"，极难查。

    本用例把这条顺序钉死：**没有当日快照 ⇒ 拒（R_INPUT_INVALID）；有快照 ⇒ 放行**。
    """
    print("=== E 日初权益 invariants（先快照再下单）===")
    import tempfile as _tf

    from live_crypto import risk as _R
    from live_crypto.executor import execute as _exec, plan_orders as _plan
    from live_crypto.ledger import Ledger as _Led

    pos = [{"symbol": "BTCUSDT", "positionAmt": "0.0", "markPrice": "60000"}]
    plans = _plan({"BTCUSDT": 0.30}, equity=5000.0, positions=pos,
                  price_of={"BTCUSDT": 60000.0}, limits=_R.RiskLimits())
    with _tf.TemporaryDirectory() as d:
        led = _Led(Path(d) / "l.duckdb")
        cli = FakeClient(equity=5000.0, positions=pos)
        r = _exec(plans, client=cli, ledger=led, limits=_R.RiskLimits(),
                  utc_date=TODAY, allowed_symbols=frozenset({"BTCUSDT"}), round_tag="000001")
        codes = [x["code"] for x in r.rejected]
        chk("E1 没有当日快照 ⇒ 开仓被 R_INPUT_INVALID 拒（fail-closed 生效）",
            codes, ["INPUT_INVALID"])
        chk("E2 且一张单都没发出去", len(cli.orders), 0)

        # 落了快照之后（引擎每轮都会先做这一步）⇒ 放行
        led.snapshot_account(equity=5000.0, wallet=5000.0, available=5000.0,
                             unrealized=0.0, margin_used=0.0, positions=[])
        cli2 = FakeClient(equity=5000.0, positions=pos)
        r2 = _exec(plans, client=cli2, ledger=led, limits=_R.RiskLimits(),
                   utc_date=TODAY, allowed_symbols=frozenset({"BTCUSDT"}), round_tag="000002")
        chk("E3 有快照 ⇒ 正常放行", len(cli2.orders), 1)


def main() -> int:
    test_chain_shape()
    test_cid_and_ledger()
    test_risk_blocks_reach_the_wire()
    test_absent_does_not_liquidate()
    test_day_start_invariant()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
