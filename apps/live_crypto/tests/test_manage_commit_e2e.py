# -*- coding: utf-8 -*-
r"""test_manage_commit_e2e.py —— W57（2026-12-28）`magic.run_round` 端到端：manage 的
trimmed 只在 reduce-only 单**真的 FILLED** 之后才写进 `manage_state.json`。

跑法：`%PY% apps\live_crypto\tests\test_manage_commit_e2e.py`（离线、秒级；假交易所、不联网）

## 为什么要端到端这一条（纯函数单测不够）

`test_manage_commit_after_exec.py` 钉住了 `trims_after_exec` / `commit_manage_trims` 的
语义与 `run_round` 的源码顺序；本文件再**真跑 `magic.run_round`**（假 UmClient + 合成 bars
+ 临时台账/状态目录），证明：
  R1 被拒单（流动性白名单挡住 ⇒ reject）⇒ `placed=0`、manage_state.json **不出现**、
     轮明细 `manage.commit.uncommitted_n=1`、`state_saved=false`；
  R2 下一根 bar 白名单恢复 ⇒ 同一仓位段**仍触发**（重试）⇒ reduce-only 单 FILLED ⇒
     state 写入 trimmed（entry_time = 台账 fills 反推的 2026-12-26T00:00:00）；
  R3 再下一根 bar ⇒ `new_trims=0`（不重复减），state 文件 sha256 不变；
  R4 变异对照：把 trim 单改用 `status="NEW"`（未成交）⇒ 不写 state（FILLED 才是判据）。

假交易所只实现被走到的端点 —— 多一条通路就 AttributeError（证明没绕开假体）。
`_reconcile` 不在本测试范围（它会调签名端点；本测试只判 manage_state，reconcile 的
异常由 run_round 自己的 try/except 收在 out["reconcile"]["error"] 里，不影响被测断言）。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BAR_MS = 900_000
PASS = 0
FAIL = 0


def _check(name: str, cond, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"：{detail}" if detail else ""))


def _last_closed_ms(now_ms: int) -> int:
    return (now_ms // BAR_MS) * BAR_MS - BAR_MS


class _FakeBars:
    """env=live 假客户端：klines（分页 seed + 非分页最近 N 根）+ ticker/24hr + ticker/price。"""

    base_url = "https://fapi.binance.com"
    has_credentials = False

    def __init__(self, now_ms: int, *, low_volume: bool = False, rows: int = 40):
        self.now_ms = now_ms
        self.low_volume = low_volume
        self.rows = rows
        self.calls: list[dict] = []

    @staticmethod
    def _bar(sym: str, t: int) -> list:                    # noqa: ARG004
        px = 90.0
        return [t, px, px + 1.0, px - 1.0, px, 10.0, t + BAR_MS - 1, 1000.0]

    def _request(self, method, path, pairs=(), *, signed=True, weight=None, **kw):  # noqa: ARG002
        d = dict(pairs)
        self.calls.append({"path": path, "symbol": d.get("symbol")})
        if path == "/fapi/v1/klines":
            sym = d["symbol"]
            last = _last_closed_ms(self.now_ms)
            if "startTime" in d:
                a, b = int(d["startTime"]), int(d.get("endTime") or last)
                lim = int(d["limit"])
                out, t = [], a
                while t <= min(b, last) and len(out) < lim:
                    out.append(self._bar(sym, t))
                    t += BAR_MS
                return out
            n = int(d.get("limit") or self.rows)
            return [self._bar(sym, last - (n - 1 - k) * BAR_MS) for k in range(n)]
        if path == "/fapi/v1/ticker/24hr":
            qv = "1" if self.low_volume else "1000000000000"
            return [{"symbol": "TESTUSDT", "quoteVolume": qv}]
        if path == "/fapi/v1/ticker/price":
            return {"symbol": d.get("symbol"), "price": "90.0"}
        raise AssertionError(f"_FakeBars 未实现 {path}")


class _PlaceResult:
    def __init__(self, order: dict):
        self._order = order

    def to_dict(self) -> dict:
        return {"order": self._order}


class _FakeExec:
    """env=testnet 假客户端：账户/持仓/下单（可配订单回报 status）。"""

    base_url = "https://testnet.binancefuture.com"
    has_credentials = True

    def __init__(self, now_ms: int, *, order_status: str = "FILLED"):
        self.now_ms = now_ms
        self.order_status = order_status
        self.orders: list[dict] = []

    def exchange_info(self):
        return {"symbols": [{"symbol": "TESTUSDT", "status": "TRADING"}]}

    def symbol_info(self, sym: str, *, refresh: bool = False):  # noqa: ARG002
        return {"symbol": sym, "filters": [
            {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001",
             "maxQty": "1000000"},
            {"filterType": "MIN_NOTIONAL", "notional": "50"}]}

    def account(self):
        return {"totalMarginBalance": "5000", "totalWalletBalance": "5000",
                "availableBalance": "4550", "totalUnrealizedProfit": "100",
                "totalPositionInitialMargin": "450", "totalMaintMargin": "50",
                "positions": [{"symbol": "TESTUSDT", "positionAmt": "-10",
                               "entryPrice": "100", "markPrice": "90",
                               "unRealizedProfit": "100", "positionInitialMargin": "450",
                               "leverage": "2", "marginType": "isolated"}]}

    def position_risk(self, symbol: str | None = None):       # noqa: ARG002
        return [{"symbol": "TESTUSDT", "positionAmt": "-10", "entryPrice": "100",
                 "markPrice": "90", "leverage": "2", "positionInitialMargin": "450",
                 "liquidationPrice": "150", "marginType": "isolated",
                 "notional": "-900", "unRealizedProfit": "100"}]

    def set_leverage(self, symbol: str, leverage: int):
        return {"symbol": symbol, "leverage": int(leverage)}

    def set_margin_type(self, symbol: str, margin_type: str):
        return {"symbol": symbol, "marginType": str(margin_type).upper()}

    def place_order(self, *, symbol, side, order_type, new_client_order_id, quantity=None,
                    reduce_only=None, **kw):               # noqa: ARG002
        self.orders.append({"symbol": symbol, "side": side, "order_type": order_type,
                            "cid": new_client_order_id, "qty": str(quantity),
                            "reduce_only": bool(reduce_only)})
        return _PlaceResult({
            "orderId": 900 + len(self.orders), "symbol": symbol, "side": side,
            "status": self.order_status, "avgPrice": "90.0",
            "executedQty": str(quantity), "reduceOnly": bool(reduce_only),
            "clientOrderId": new_client_order_id})

    def query_order(self, *a, **kw):                          # noqa: ARG002
        return None

    def now_ms(self) -> int:
        return int(self.now_ms)

    def user_trades(self, *a, **kw):                          # noqa: ARG002
        return []

    def _request(self, method, path, pairs=(), **kw):         # noqa: ARG002
        raise AssertionError(f"_FakeExec 未实现 {method} {path}")


def _tiny_strategy(dirp: Path) -> Path:
    p = dirp / "_tiny_manage.py"
    p.write_text(
        'CONFIG = {"name": "_tiny_manage", "market": "crypto", "bars": "crypto:15m",\n'
        '          "freq": "15min", "period": ["20240201", "20261231"],\n'
        '          "universe": ["crypto:TESTUSDT"],\n'
        '          "params": {"leverage": 1.0}}\n'
        'REQUIRES = {"fields": [], "warmup_bars": 0}\n\n'
        'def signals(ctx):\n'
        '    return ctx.sql_signal("""SELECT ts_code, time, CAST(0 AS INTEGER) AS signal,\n'
        '                             0.0 AS weight FROM bars WHERE 1 = 0""")\n\n'
        'def manage(ctx):\n'
        '    for sym in ctx.held:\n'
        '        p = ctx.pos(sym)\n'
        '        key = (sym, p["entry_time"])\n'
        '        if key not in ctx.st["trimmed"]:\n'
        '            ctx.reduce(sym, 1.0 / 3.0, "test 减档")\n'
        '            ctx.st["trimmed"].add(key)\n',
        encoding="utf-8")
    return p


def _fake_targets(*_a, **_kw) -> dict:
    return {"targets": {}, "as_of": None, "gross": 0.0, "seconds": 0.0,
            "semantics": "state", "sizing": "weight", "size_basis": "weight",
            "params_applied": {}, "absent": [], "expired": {}, "stale": {},
            "stale_policy": "expire", "max_weight_age_s": None, "stops": {}}


def _run_round(td: Path, strat: Path, now_ms: int, *, low_volume: bool,
               order_status: str = "FILLED") -> dict:
    """在 td 下真跑一轮 magic.run_round（假交易所；EXEC=on）。"""
    import live_crypto.binance_um as BUM
    import live_crypto.bars_cache as BC
    import live_crypto.tick as TK
    from live_crypto import magic as M

    fake_bars = _FakeBars(now_ms, low_volume=low_volume)
    fake_exec = _FakeExec(now_ms, order_status=order_status)
    real_cls = BUM.UmClient
    # tick.quote_volumes 用的是 tick 模块顶层的 UmClient（不随 BUM 的运行时替换变）
    # ⇒ 不替换它就会去连真网（liquidity_whitelist 的空集/超时），本测试要离线且可控
    real_tick_cls = TK.UmClient

    def factory(env="testnet", *a, **kw):                      # noqa: ARG001
        return fake_bars if str(env) == "live" else fake_exec

    old_env = {k: os.environ.get(k) for k in (
        "ADATA_STATE_DIR", "ADATA_CRYPTO_EXEC", "ADATA_CRYPTO_NO_ACCOUNT_READS",
        "ADATA_BARS_ENV")}
    old_need = M.live_need
    old_tfb = M.targets_from_bars
    old_afr = M.attach_funding_for_round
    try:
        os.environ["ADATA_STATE_DIR"] = str(td)
        os.environ["ADATA_CRYPTO_EXEC"] = "on"
        os.environ["ADATA_CRYPTO_NO_ACCOUNT_READS"] = "1"
        os.environ["ADATA_BARS_ENV"] = "live"
        BUM.UmClient = factory
        TK.UmClient = factory
        M.live_need = lambda spec: BC.window_need("15m", warmup_bars=20, bucket_4h=False)
        M.targets_from_bars = _fake_targets
        M.attach_funding_for_round = lambda win, **kw: (win, {"ok": True, "stub": True})
        out = M.run_round(env="testnet", strategy_path=str(strat), limit=40, now_ms=now_ms)
        return {"out": out, "orders": fake_exec.orders}
    finally:
        BUM.UmClient = real_cls
        TK.UmClient = real_tick_cls
        M.live_need = old_need
        M.targets_from_bars = old_tfb
        M.attach_funding_for_round = old_afr
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _seed_ledger_fill(db: Path) -> None:
    """台账里种一笔 2026-12-26 的 SELL 成交 ⇒ entry_time 反推 = 2026-12-26T00:00:00。"""
    from live_crypto import ledger as L
    led = L.Ledger(db)
    led.record_fills([{
        "trade_id": 1, "order_id": 100, "client_order_id": None, "symbol": "TESTUSDT",
        "side": "SELL", "price": 100.0, "qty": 10.0, "quote_qty": 1000.0, "fee": 0.0,
        "fee_asset": "USDT", "realized_pnl": 0.0, "is_maker": False,
        "ts": "2026-12-26T00:00:00"}])


def _doc(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> int:
    # 2026-12-27T12:00:00Z 之后的一根 5m bar（不是整点边界也没关系）
    t0 = 1798372800000 + 5 * 60_000
    with tempfile.TemporaryDirectory() as td_s:
        td = Path(td_s)
        strat = _tiny_strategy(td)
        sp = td / "manage_state.json"
        _seed_ledger_fill(td / "ledger.duckdb")

        # ── R1 被拒单（流动性白名单把 TESTUSDT 挡在外面）⇒ 不写 state ──
        print("=== R1 被拒单（白名单挡住）⇒ state 不写 ===")
        r1 = _run_round(td, strat, t0, low_volume=True)
        o1 = r1["out"]
        _check("R1a 本轮走到 manage 且触发 1 条减档",
               (o1.get("manage") or {}).get("enabled") is True
               and len((o1.get("manage") or {}).get("new_trims") or []) == 1,
               str(o1.get("manage")))
        _check("R1b 下单被拒：placed=0 / rejected=1",
               o1.get("exec", {}).get("placed") == []
               and len(o1.get("exec", {}).get("rejected") or []) == 1,
               f"placed={o1.get('exec', {}).get('placed')} "
               f"rejected={o1.get('exec', {}).get('rejected')}")
        _check("R1c 被拒 ⇒ manage_state.json 不存在（没写死 trimmed）", not sp.exists())
        m1 = o1.get("manage") or {}
        _check("R1d manage 摘要：state_saved=False / state_pending=1 / trimmed_n=0",
               m1.get("state_saved") is False and m1.get("state_pending") == 1
               and m1.get("trimmed_n") == 0, str(m1))
        _check("R1e 轮明细留痕 manage.commit.uncommitted_n=1（why=not_placed）",
               (m1.get("commit") or {}).get("uncommitted_n") == 1
               and ((m1.get("commit") or {}).get("uncommitted") or [{}])[0].get("why")
               == "not_placed", str(m1.get("commit")))

        # ── R2 下一根 bar 恢复白名单 ⇒ 重试并 FILLED ⇒ 写 state ──
        #   ⚠️ 策略 interval=15min ⇒ bar 步长是 15 分钟（+5m 还在同一根 bar，会被幂等闸早退）
        #   ⚠️ 白名单 24h 量缓存 TTL=3600s（`liquidity_volumes.json`）⇒ 删掉才会重新取量
        #      （不删的话 R1 的低量缓存把 R2 也挡成空集，重试测不出来）
        (td / "liquidity_volumes.json").unlink(missing_ok=True)
        print("=== R2 下一根 bar 重试 ⇒ FILLED ⇒ 写入 trimmed ===")
        t1 = t0 + 15 * 60_000
        r2 = _run_round(td, strat, t1, low_volume=False)
        o2 = r2["out"]
        m2 = o2.get("manage") or {}
        _check("R2a 减档单真的发出去且 FILLED（placed=1）",
               len(o2.get("exec", {}).get("placed") or []) == 1
               and (o2["exec"]["placed"][0].get("status") == "FILLED"),
               str(o2.get("exec", {}).get("placed")))
        _check("R2b 是 reduce_only BUY 单（对 short 减档）",
               len(r2["orders"]) == 1 and r2["orders"][0]["side"] == "BUY"
               and r2["orders"][0]["reduce_only"] is True, str(r2["orders"]))
        _check("R2c state 已写盘（state_saved=True / trimmed_n=1 / commit.committed_n=1）",
               m2.get("state_saved") is True and m2.get("trimmed_n") == 1
               and (m2.get("commit") or {}).get("committed_n") == 1, str(m2))
        doc2 = _doc(sp) if sp.exists() else {}
        tr2 = (doc2.get("trimmed") or [{}])[0]
        _check("R2d trimmed = TESTUSDT + entry_time 2026-12-26T00:00:00 + scale≈2/3",
               len(doc2.get("trimmed") or []) == 1 and tr2.get("symbol") == "TESTUSDT"
               and tr2.get("entry_time") == "2026-12-26T00:00:00"
               and abs(float(tr2.get("scale") or 0) - 2 / 3) < 1e-6, str(doc2)[:300])
        recs = [json.loads(x) for x in
                (td / "magic_rounds.jsonl").read_text(encoding="utf-8").splitlines()
                if x.strip()]
        mrec = (recs[-1].get("manage") or {})
        _check("R2e 轮明细 manage 摘要带 state_saved=True / commit.committed_n=1",
               mrec.get("state_saved") is True
               and (mrec.get("commit") or {}).get("committed_n") == 1, str(mrec))

        # ── R3 再下一根 bar ⇒ 同一仓位段不再触发；state 字节不变 ──
        print("=== R3 再下一根 bar ⇒ 不重复减档 ===")
        t2 = t1 + 15 * 60_000
        sha_before = _sha(sp)
        r3 = _run_round(td, strat, t2, low_volume=False)
        o3 = r3["out"]
        m3 = o3.get("manage") or {}
        _check("R3a 不再触发（new_trims=[] / state_saved=False）",
               len(m3.get("new_trims") or []) == 0 and m3.get("state_saved") is False, str(m3))
        _check("R3b 没再发单（orders 数不变）", len(r3["orders"]) == 0, str(r3["orders"]))
        _check("R3c manage_state.json sha256 不变", _sha(sp) == sha_before)

    # ── R4 变异对照：非 FILLED（status=NEW）⇒ 不写 state ──
    print("=== R4 变异对照：status=NEW（未成交）⇒ 不写 state ===")
    with tempfile.TemporaryDirectory() as td_s:
        td = Path(td_s)
        strat = _tiny_strategy(td)
        sp = td / "manage_state.json"
        _seed_ledger_fill(td / "ledger.duckdb")
        r4 = _run_round(td, strat, t0, low_volume=False, order_status="NEW")
        o4 = r4["out"]
        m4 = o4.get("manage") or {}
        _check("R4a 单下出去了（placed=1）但回报 status=NEW",
               len(o4.get("exec", {}).get("placed") or []) == 1
               and o4["exec"]["placed"][0].get("status") == "NEW",
               str(o4.get("exec", {}).get("placed")))
        _check("R4b 非 FILLED ⇒ state 不写（文件不存在 / trimmed_n=0）",
               not sp.exists() and m4.get("state_saved") is False
               and m4.get("trimmed_n") == 0, str(m4))
        _check("R4c uncommitted 原因 = status_NEW",
               ((m4.get("commit") or {}).get("uncommitted") or [{}])[0].get("why")
               == "status_NEW", str(m4.get("commit")))

    print(f"\n=== 结果：PASS {PASS} / FAIL {FAIL} ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
