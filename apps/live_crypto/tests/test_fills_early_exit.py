# -*- coding: utf-8 -*-
r"""test_fills_early_exit.py —— **早退轮也要补 fills**（DEF-20261207-05）。

## 病灶（2026-12-07）

4h 策略同一根 bar 内每 60 秒一轮、240 轮全部走早退（bar 幂等闸）；`_fills_sync` 只在**主路径末尾**
被调用 ⇒ 刚下完单那一轮交易所还没回流成交（`fetched=0`），此后 240 轮早退轮都碰不到它 ⇒
`fills` 表里的成交**永久补不上**（实测 `client_order_id=20261207-ACTUSDT-040000-1` 40+ 轮没进）。

## 判据（每条可证伪）

| 用例 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| P1 | `_pending_fill_symbols`：有 exch_order_id 无 fill ⇒ 欠账；已 fill 且 >6h ⇒ 不欠；6h 内新单 ⇒ 欠账 | 去掉「无 fill」或「6h 窗口」任一条 ⇒ 红 |
| P2 | 早退轮无欠账 ⇒ 0 次网络调用、`skipped=no_pending` | 把 `pending_only` 的早返回删掉 ⇒ 红 |
| P3 | 早退轮有欠账 ⇒ 只查欠账符号（不扫全历史订单符号） | 把早退轮改回全量符号集 ⇒ 红 |
| P4 | **端到端**早退轮：`skipped=True` 且 `out.fills_sync` 含 fetched/added/symbols，stderr 有 `[info] 早退轮也同步 fills` | 把早退分支的 `_fills_sync` 调用删掉 ⇒ red |
| P5 | **负例**：`fetched=0` 不写任何水位 ⇒ 同一状态立即再跑一轮仍再次调 `userTrades`（计数翻倍） | 在 fetched=0 时写"已同步"水位 ⇒ 第二轮不调 ⇒ 红 |
| P6 | 成交回流后下一轮早退即补上（`added=1`、台账 `fills` 有该行、client_order_id 回填） | 不查欠账/写错符号 ⇒ 红 |
| P7 | 慢路径 `_fills_sync` 一次调用只按符号各查一次（`userTrades` 次数 == 符号数，不翻倍） | 在慢路径里把同一批符号查两遍 ⇒ 红 |
"""
from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

_APPS = Path(__file__).resolve().parents[2]                 # <repo>/apps
sys.path.insert(0, str(_APPS))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import magic                                # noqa: E402
from live_crypto import ledger as ledger_mod                 # noqa: E402

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {desc}")
    else:
        FAIL += 1
        print(f"  FAIL  {desc}  {detail}")


class _UnitLedger:
    """`_fills_sync` / `_pending_fill_symbols` 只需这两个读接口 + record_fills。"""

    def __init__(self, orders: list[dict], fills: list[dict] | None = None) -> None:
        self._orders = list(orders)
        self._fills = list(fills or [])
        self.recorded: list[dict] = []

    def recent_orders(self):
        return list(self._orders)

    def fills_since(self, since_ts=None):
        return list(self._fills)

    def record_fills(self, rows):
        self.recorded.extend(rows)
        return len(rows)


class _CallClient:
    """只实现 user_trades（记录调用符号）；all_algo_orders 给空。"""

    def __init__(self, trades: list[dict] | None = None) -> None:
        self.trades = list(trades or [])
        self.trade_calls: list[str] = []

    def user_trades(self, symbol: str, *, start_ms=None, end_ms=None, **kw):
        self.trade_calls.append(symbol)
        return [t for t in self.trades if t.get("symbol") == symbol]

    def all_algo_orders(self, symbol: str, **kw):
        return []


class FakeExchange:
    """假 `UmClient`：够 `run_round` 走到早退分支（无网络）。"""

    base_url = "https://testnet.binancefuture.com"
    has_credentials = False

    def __init__(self, symbols: list[str]) -> None:
        self.symbols = list(symbols)
        self.trades: list[dict] = []
        self.trade_calls: list[str] = []

    def exchange_info(self):
        return {"symbols": [{"symbol": s, "status": "TRADING"} for s in self.symbols]}

    def account(self):
        return {"totalMarginBalance": "1000", "totalWalletBalance": "1000",
                "availableBalance": "1000", "totalUnrealizedProfit": "0",
                "totalPositionInitialMargin": "0", "positions": []}

    def position_risk(self, symbol=None):
        return []

    def income(self, **kw):
        return []

    def user_trades(self, symbol: str, *, start_ms=None, end_ms=None, **kw):
        self.trade_calls.append(symbol)
        return [t for t in self.trades if t.get("symbol") == symbol]

    def all_algo_orders(self, symbol: str, **kw):
        return []


def _trade(tid: int, oid: int, *, symbol: str = "ACTUSDT", side: str = "BUY",
           price: str = "1.0", qty: str = "100", ts_ms: int = 0) -> dict:
    return {"id": tid, "orderId": oid, "symbol": symbol, "side": side, "price": price,
            "qty": qty, "quoteQty": "100.0", "commission": "0.0001",
            "commissionAsset": "USDT", "realizedPnl": "0.0", "maker": False,
            "time": ts_ms}


def test_pending_symbols_unit() -> None:
    print("=== P1 _pending_fill_symbols：欠账 = 未回填 exch_order_id ∪ 近 6h 新单 ===")
    # 本地时间口径：2026-12-07 04:30:00
    now_ms = int(datetime(2026, 12, 7, 4, 30, tzinfo=timezone.utc).timestamp() * 1000)
    lt = time.localtime(now_ms / 1000)
    fmt = lambda h, m=0: time.strftime("%Y-%m-%dT%H:%M:%S",
                                       time.localtime(now_ms / 1000 - (h * 3600 + m * 60)))
    led = _UnitLedger(
        orders=[
            # 有 exch_order_id 且 fills 已有 ⇒ 不欠
            {"symbol": "AAAUSDT", "exch_order_id": 111, "intent_ts": fmt(8)},
            # 有 exch_order_id 但 fills 没有 ⇒ 欠
            {"symbol": "BBBUSDT", "exch_order_id": 222, "intent_ts": fmt(8)},
            # 没回填单号、2h 内新单 ⇒ 欠（成交可能还没回流）
            {"symbol": "CCCUSDT", "exch_order_id": 0, "intent_ts": fmt(2)},
            # 没回填单号、8h 前 ⇒ 不欠
            {"symbol": "DDDUSDT", "exch_order_id": 0, "intent_ts": fmt(8)},
        ],
        fills=[{"exch_order_id": 111, "symbol": "AAAUSDT"}],
    )
    got = magic._pending_fill_symbols(led, now_ms=int(time.mktime(lt) * 1000))
    ok("P1 欠账 = {BBBUSDT(未回填), CCCUSDT(近 6h)}", got == ["BBBUSDT", "CCCUSDT"], got)
    ok("P1b 已 fill 的老单不算欠账", "AAAUSDT" not in got, got)
    ok("P1c 8h 前且无单号不算欠账", "DDDUSDT" not in got, got)


def test_fills_sync_unit() -> None:
    print("=== P2/P3/P7 _fills_sync：早退只查欠账、慢路径按符号各查一次 ===")
    now_ms = int(datetime(2026, 12, 7, 4, 30, tzinfo=timezone.utc).timestamp() * 1000)
    recent = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now_ms / 1000 - 7200))
    old8 = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now_ms / 1000 - 8 * 3600))

    # P2：无欠账（已 fill 且已过 6h 窗口）⇒ 0 次调用
    led0 = _UnitLedger(orders=[{"symbol": "AAAUSDT", "exch_order_id": 111,
                                "intent_ts": old8}],
                       fills=[{"exch_order_id": 111, "symbol": "AAAUSDT"}])
    c0 = _CallClient()
    r0 = magic._fills_sync(c0, led0, early_exit=True, pending_only=True, now_ms=now_ms)
    ok("P2 无欠账 ⇒ 0 次网络调用", c0.trade_calls == [], c0.trade_calls)
    ok("P2b 返回 skipped=no_pending + symbols/fetched/added=0",
       r0.get("skipped") == "no_pending" and r0.get("symbols") == 0
       and r0.get("fetched") == 0 and r0.get("added") == 0, r0)

    # P3：有欠账 ⇒ 只查欠账符号
    led1 = _UnitLedger(orders=[
        {"symbol": "AAAUSDT", "exch_order_id": 111, "intent_ts": old8},
        {"symbol": "BBBUSDT", "exch_order_id": 222, "intent_ts": old8},
    ], fills=[{"exch_order_id": 111, "symbol": "AAAUSDT"}])
    c1 = _CallClient()
    r1 = magic._fills_sync(c1, led1, early_exit=True, pending_only=True, now_ms=now_ms)
    ok("P3 早退只查欠账那只（BBBUSDT）", c1.trade_calls == ["BBBUSDT"], c1.trade_calls)
    ok("P3b symbols=1", r1.get("symbols") == 1, r1)

    # P7：慢路径 = 最近订单 ∪ 持仓 ∪ 目标，每个符号恰好一次（不翻倍）
    led2 = _UnitLedger(orders=[
        {"symbol": "AAAUSDT", "exch_order_id": 111, "intent_ts": recent},
        {"symbol": "BBBUSDT", "exch_order_id": 222, "intent_ts": recent},
    ], fills=[{"exch_order_id": 111, "symbol": "AAAUSDT"}])
    c2 = _CallClient()
    magic._fills_sync(c2, led2, positions=[{"symbol": "BBBUSDT", "positionAmt": "1"}],
                      tgts={"CCCUSDT": 0.1}, now_ms=now_ms)
    ok("P7 慢路径 userTrades 次数 == 符号数（3，不翻倍）",
       len(c2.trade_calls) == 3 and len(set(c2.trade_calls)) == 3, c2.trade_calls)


def _run_early_exit_e2e() -> None:
    print("=== P4/P5/P6 端到端：早退轮补 fills、fetched=0 不写水位、回流即补上 ===")
    import live_crypto.binance_um as bum
    import live_crypto.intraday as intraday

    now_ms = int(datetime(2026, 12, 7, 4, 5, tzinfo=timezone.utc).timestamp() * 1000)
    t0 = now_ms - 300_000                                   # 04:00:00 UTC 的 5m bar
    bars = {"BTCUSDT": [{"t": t0, "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.5,
                         "v": 10.0, "ct": t0 + 299_999, "amt": 1000.0}]}
    strat = str(Path(_APPS) / "strategy" / "examples" / "crypto" / "magic"
                / "crypto_magic_r1_b.py")
    old = {k: os.environ.get(k) for k in ("ADATA_STATE_DIR", "ADATA_CRYPTO_EXEC",
                                          "ADATA_CRYPTO_NO_ACCOUNT_READS")}
    real_um = bum.UmClient
    real_ts = magic._ensure_time_sync
    real_fb = intraday.fetch_bars
    try:
        with tempfile.TemporaryDirectory() as td:
            st = Path(td)
            os.environ["ADATA_STATE_DIR"] = td
            os.environ.pop("ADATA_CRYPTO_EXEC", None)
            os.environ.pop("ADATA_CRYPTO_NO_ACCOUNT_READS", None)

            led = ledger_mod.Ledger(st / "ledger.duckdb")
            led.record_intent("20261207-ACTUSDT-040000-1", "ACTUSDT", "BUY", 100.0,
                              price=1.0)
            led.record_order_result("20261207-ACTUSDT-040000-1", 286568425, "FILLED", {},
                                    price=1.0)
            # 把 intent_ts 拨到 8h 前（台账时间是本机本地时；不这样，刚写的 intent_ts 落在
            # 「近 6h 新单」窗口里 ⇒ 成交补上后仍算欠账，P4g 测不到「补齐即不再欠」）
            _con = led._con()
            _con.execute("UPDATE orders SET intent_ts = ? WHERE client_order_id = ?",
                         ["2026-12-07T03:00:00", "20261207-ACTUSDT-040000-1"])
            _con.close()
            (st / "magic_last_bar").write_text(f"{t0}:0", encoding="utf-8")

            fake = FakeExchange(["BTCUSDT", "ETHUSDT"])
            bum.UmClient = lambda *a, **kw: fake
            magic._ensure_time_sync = lambda c: {"offset_ms": 0}
            intraday.fetch_bars = lambda *a, **kw: (bars, {"errors": {}})

            def _round():
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    out = magic.run_round(env="testnet", strategy_path=strat,
                                          limit=100, now_ms=now_ms)
                return out, err.getvalue()

            out1, err1 = _round()
            fs = out1.get("fills_sync") or {}
            ok("P4 早退轮 skipped=True", out1.get("skipped") is True,
               f"skipped={out1.get('skipped')} code={out1.get('code')}")
            ok("P4b out.fills_sync 含 fetched/added/symbols",
               all(k in fs for k in ("fetched", "added", "symbols")), fs)
            ok("P4c 不是 LOCK_HELD 字典", fs.get("code") is None and "LOCK_HELD" not in str(fs),
               fs)
            ok("P4d stderr 出现 [info] 早退轮也同步 fills",
               "[info] 早退轮也同步 fills" in err1, err1[-300:])
            ok("P4e 早退轮真的查了欠账符号（ACTUSDT）",
               fake.trade_calls == ["ACTUSDT"], fake.trade_calls)
            ok("P4f fetched=0（交易所还没回流）", fs.get("fetched") == 0, fs)

            # P5 负例：fetched=0 不写任何水位 ⇒ 立即再跑一轮仍要再查一次
            out2, _ = _round()
            ok("P5 fetched=0 后立即再跑一轮仍调 userTrades（不记已同步）",
               len(fake.trade_calls) == 2, fake.trade_calls)
            ok("P5b 第二轮仍 skipped 且 fills_sync.fetched=0",
               out2.get("skipped") is True
               and (out2.get("fills_sync") or {}).get("fetched") == 0,
               out2.get("fills_sync"))

            # P6 成交回流 ⇒ 下一轮早退补上
            fake.trades = [_trade(9001, 286568425, symbol="ACTUSDT", qty="100",
                                  price="1.0", ts_ms=now_ms)]
            out3, _ = _round()
            fs3 = out3.get("fills_sync") or {}
            ok("P6 成交回流后早退轮 added=1、fetched=1",
               fs3.get("added") == 1 and fs3.get("fetched") == 1, fs3)
            rows = led.fills_since(None)
            ok("P6b 台账 fills 有该成交行", len(rows) == 1 and rows[0].get("symbol") == "ACTUSDT",
               rows)
            ok("P6c client_order_id 回填", rows and rows[0].get("client_order_id")
               == "20261207-ACTUSDT-040000-1", rows)

            # P4g 已不欠账 ⇒ 下一轮 0 次调用
            out4, _ = _round()
            fs4 = out4.get("fills_sync") or {}
            ok("P4g 补齐后下一轮 skipped=no_pending 且 0 次调用",
               fs4.get("skipped") == "no_pending" and len(fake.trade_calls) == 3,
               f"{fs4} calls={fake.trade_calls}")
    finally:
        bum.UmClient = real_um
        magic._ensure_time_sync = real_ts
        intraday.fetch_bars = real_fb
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def main() -> int:
    test_pending_symbols_unit()
    test_fills_sync_unit()
    _run_early_exit_e2e()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
