# -*- coding: utf-8 -*-
r"""test_w71_g1_live.py —— W71（2026-12-28）G1 接入 live_crypto 的 C1~C9 / Q1 / Q4 / Q5 回归。

跑法：`%PY% apps\live_crypto\tests\test_w71_g1_live.py`（离线、秒级；假交易所、临时状态目录）

## 覆盖（每组都能被"把对应实现删掉/改回去"变红）

| 组 | 断言 | 变红方式 |
|:--|:--|:--|
| R1 | G1 专属档 `g1`：`max_leverage=3.0`/`max_positions=4` 只对白名单策略生效；v1 默认仍 2.0 | 把 `from_env` g1 分支删掉/把 guard 白名单去掉 |
| R2 | 每决策杠杆：leverage=3 在 conservative 档被 `R_LEVERAGE` 拒且不下发 3x；在 g1 档放行；leverage 缺省仍按 max_leverage（v1=2x） | 删掉订单级 `x_lev` 分支或去掉 max 检查 |
| R3 | `targets_from_decisions` 返回 `legs`/`leverage`；`bar` 语义只执行 `time==as_of` 行（无行 0 单、显式 0 仍平仓），`state_targets` 保留状态视图 | 把 bar 当 state 或丢 leg/leverage |
| R4 | C2 ledger：`orders`/`fills` 加 leg（幂等 ALTER），fills 由 cid→order 回填；`fills_since` 带 leg | 删 record_fills 的回填/删列 |
| R5 | C1/C8 manage：trades 注入后只有 iso 腿触发 trim（r5 不触发）；trades=None 时 0 触发；`trimmed.leg` 落盘、重启/重载不再重复；同币多腿冲突 fail-closed | 把 trades 传空/去掉 leg 字段 |
| R6 | C5 同轮反手：long→short 拆「先平旧 reduce_only + 后开新」，short 减/平按带符号口径；执行层顺序与 leg 冲突 | 回到单张净差额单 / 去掉 reduce_only |
| R7 | C6 max_positions：当前持仓 + 本轮新开超限拒 `MAX_POSITIONS`；减仓免检 | 删 open_like 计数 |
| R8 | C9/Q1 虚拟子账户：V=300+(real−baseline)、baseline 持久化/锚定/冲突 fail-closed；日亏 5% 与保证金分母按 V | 用 real_equity 当日亏分母 |
| R9 | Q5 执行层精度预检：`3×min_open_qty×px > 实际槽名义` ⇒ `SLOT_PRECISION_SKIP`（结构化+risk_events）；默认关 | 删 slot precheck 分支 |
| R10 | Q4 自检适配：hold 策略 C4 不因 24h 腿寿命判红（no_target 仍判红）；hold+4h 长空窗 C11 只告警不判红（硬判据仍在；strict env 可回滚） | 把 hold 分支删掉 |
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "apps"))
sys.path.insert(0, str(REPO))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import pandas as pd                                          # noqa: E402

from live_crypto import executor as EX                       # noqa: E402
from live_crypto import ledger as LG                         # noqa: E402
from live_crypto import magic as M                           # noqa: E402
from live_crypto import manage_live as ML                    # noqa: E402
from live_crypto import risk as R                            # noqa: E402
from live_crypto import selfcheck as S                       # noqa: E402
from live_crypto import subaccount as SA                     # noqa: E402

PASS = FAIL = 0
TODAY = time.strftime("%Y%m%d")


def ck(name: str, cond, detail= "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f"：{detail}" if detail else ""))


class _PlaceRes:
    def __init__(self, order: dict) -> None:
        self._o = order

    def to_dict(self) -> dict:
        return {"order": self._o}


class FakeClient:
    base_url = "https://testnet.binancefuture.com"
    has_credentials = True

    def __init__(self, *, equity: float = 1000.0, positions: list[dict] | None = None,
                 margin_used: float = 0.0, fill_px: float = 100.0,
                 order_status: str = "FILLED", filters: list[dict] | None = None) -> None:
        self.equity = float(equity)
        self.positions = list(positions or [])
        self.margin_used = float(margin_used)
        self.fill_px = float(fill_px)
        self.order_status = order_status
        self.filters = filters or [
            {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001",
             "maxQty": "1000000"},
            {"filterType": "MIN_NOTIONAL", "notional": "5"}]
        self.placed: list[dict] = []
        self.lev_calls: list[tuple] = []
        self.margin_calls: list[tuple] = []
        self._next = 900

    def account(self) -> dict:
        return {"totalMarginBalance": str(self.equity),
                "totalWalletBalance": str(self.equity),
                "availableBalance": str(self.equity),
                "totalUnrealizedProfit": "0",
                "totalPositionInitialMargin": str(self.margin_used),
                "totalMaintMargin": "0"}

    def position_risk(self, symbol=None):                    # noqa: ARG002
        return [dict(p) for p in self.positions]

    def set_leverage(self, symbol: str, leverage: int) -> dict:
        self.lev_calls.append((symbol, int(leverage)))
        return {"symbol": symbol, "leverage": int(leverage)}

    def set_margin_type(self, symbol: str, margin_type: str) -> dict:
        self.margin_calls.append((symbol, margin_type))
        return {"symbol": symbol, "marginType": str(margin_type).upper()}

    def symbol_info(self, symbol: str) -> dict:
        return {"symbol": symbol, "filters": list(self.filters)}

    def place_order(self, *, symbol, side, order_type, new_client_order_id,
                    quantity=None, reduce_only=None, **kw):     # noqa: ARG002
        self._next += 1
        self.placed.append({"symbol": symbol, "side": side, "qty": str(quantity),
                            "cid": new_client_order_id,
                            "reduce_only": bool(reduce_only)})
        return _PlaceRes({"orderId": self._next, "symbol": symbol, "side": side,
                          "status": self.order_status, "avgPrice": str(self.fill_px),
                          "executedQty": str(quantity), "reduceOnly": bool(reduce_only),
                          "clientOrderId": new_client_order_id})

    def query_order(self, *a, **kw):                            # noqa: ARG002
        return None

    def _request(self, *a, **kw):                               # noqa: ARG002
        raise AssertionError("FakeClient._request 不应被调用")

    def now_ms(self) -> int:
        return int(time.time() * 1000)


def _led_with_snapshot(td: str, equity: float = 1000.0) -> LG.Ledger:
    led = LG.Ledger(Path(td) / "ledger.duckdb")
    led.snapshot_account(equity=equity, wallet=equity, available=equity,
                         unrealized=0.0, margin_used=0.0, positions=[])
    return led


def _limits(**kw):
    base = dict(max_gross_ratio=1.7, max_leverage=2.0, max_notional=1000.0,
                equity_cap=0.0, max_margin_ratio=1.0, max_orders_per_day=60)
    base.update(kw)
    return R.RiskLimits(**base)


def _order(sym: str, side: str, notional: float, *, price: float = 100.0,
           reduce_only: bool = False, **kw) -> dict:
    d = {"symbol": sym, "action": "order", "side": side, "notional": notional,
         "reduce_only": reduce_only,
         "exposure_delta": (-notional if reduce_only else notional),
         "price": price}
    d.update(kw)
    return d


def _dec_file(p: Path, rows: list[dict]) -> str:
    df = pd.DataFrame(rows)
    df["time"] = pd.to_datetime(df["time"]).astype("datetime64[ms]")
    df["signal"] = df["signal"].astype("Int64")
    df["weight"] = df["weight"].astype("float64")
    df["leverage"] = df["leverage"].astype("float64")
    df.to_parquet(p, index=False)
    return str(p)


# ───────────────────────────────── R1 G1 专属档 / v1 默认 2.0 ─────────────────────────
def test_r1_profile() -> None:
    print("=== R1 G1 专属风控档 + v1 默认不放松 ===")
    ck("R1a conservative 缺省 max_leverage=2.0",
       R.RiskLimits().max_leverage == 2.0, R.RiskLimits().max_leverage)
    ck("R1b from_env({}) 仍 2.0", R.RiskLimits.from_env({}).max_leverage == 2.0)
    g1 = R.RiskLimits.g1()
    ck("R1c g1() max_leverage=3.0 / max_positions=4",
       (g1.max_leverage, g1.max_positions) == (3.0, 4), (g1.max_leverage, g1.max_positions))
    ck("R1d g1() validate 通过", g1.validate() == [], g1.validate())
    le = R.RiskLimits.from_env({"ADATA_RISK_PROFILE": "g1",
                                "ADATA_RISK_EQUITY_CAP": "300"})
    ck("R1e from_env(g1,cap300): lev=3/pos=4/notional 夹到 510",
       (le.max_leverage, le.max_positions, round(le.max_notional, 6)) == (3.0, 4, 510.0),
       (le.max_leverage, le.max_positions, le.max_notional))
    le2 = R.RiskLimits.from_env({"ADATA_RISK_PROFILE": "g1", "ADATA_MAX_POSITIONS": "3"})
    ck("R1f env 只能收紧 max_positions", le2.max_positions == 3, le2.max_positions)
    le3 = R.RiskLimits.from_env({"ADATA_RISK_PROFILE": "g1", "ADATA_MAX_POSITIONS": "9"})
    ck("R1g env 放宽 max_positions 无效", le3.max_positions == 4, le3.max_positions)
    ok_raised = False
    try:
        R.guard_profile("g1", "testnet", strategy_name="crypto_magic_isoI_momo_v1")
    except RuntimeError:
        ok_raised = True
    ck("R1h g1 档 + v1 策略名 ⇒ 抛错（fail-closed）", ok_raised)
    R.guard_profile("g1", "testnet", strategy_name="crypto_magic_w69_g1")
    ck("R1i g1 档 + G1 策略名 ⇒ 放行", True)
    R.guard_profile("g1", "testnet", strategy_name="crypto_magic_w77_a2")
    ck("R1k g1 档 + W78 A2 正式候选件策略名 ⇒ 放行", True)
    ck("R1j v1 走 conservative 仍 2.0",
       R.load_limits_for_trading("testnet", "conservative",
                                 strategy_name="crypto_magic_isoI_momo_v1").max_leverage == 2.0)


# ───────────────────────────────── R2 每决策杠杆 ─────────────────────────
def test_r2_leverage() -> None:
    print("=== R2 每决策杠杆（execute 订单级 set_leverage / 缺省回退） ===")
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 1000.0)
        cli = FakeClient(equity=1000.0)
        plans = [_order("ETHUSDT", "BUY", 100.0, leverage=3.0)]
        r = EX.execute(plans, client=cli, ledger=led, limits=_limits(),
                       utc_date=TODAY, allowed_symbols=frozenset({"ETHUSDT"}),
                       round_tag="000001")
        ck("R2a conservative 档 leverage=3 ⇒ 拒 R_LEVERAGE",
           [x["code"] for x in r.rejected] == [R.R_LEVERAGE], r.rejected)
        ck("R2b 被拒时**不**向交易所下发 3x",
           ("ETHUSDT", 3) not in cli.lev_calls, cli.lev_calls)
        ck("R2c 也没下单", not cli.placed, cli.placed)
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 10000.0)
        cli = FakeClient(equity=10000.0)
        plans = [_order("ETHUSDT", "BUY", 100.0, leverage=3.0)]
        r = EX.execute(plans, client=cli, ledger=led, limits=R.RiskLimits.g1(),
                       utc_date=TODAY, allowed_symbols=frozenset({"ETHUSDT"}),
                       round_tag="000002")
        ck("R2d g1 档 leverage=3 放行并 set_leverage(3)",
           ("ETHUSDT", 3) in cli.lev_calls and len(r.placed) == 1,
           (cli.lev_calls, r.rejected, r.placed))
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 1000.0)
        cli = FakeClient(equity=1000.0)
        plans = [_order("SOLUSDT", "BUY", 100.0)]           # 无 leverage 键 = 旧路径
        r = EX.execute(plans, client=cli, ledger=led, limits=_limits(),
                       utc_date=TODAY, allowed_symbols=frozenset({"SOLUSDT"}),
                       round_tag="000003")
        ck("R2e 缺省 leverage（v1 路径）仍按 max_leverage=2 下发",
           ("SOLUSDT", 2) in cli.lev_calls and len(r.placed) == 1,
           (cli.lev_calls, r.rejected))
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 1000.0)
        cli = FakeClient(equity=1000.0)
        plans = [_order("BNBUSDT", "BUY", 100.0, leverage=2.0)]
        EX.execute(plans, client=cli, ledger=led, limits=_limits(),
                   utc_date=TODAY, allowed_symbols=frozenset({"BNBUSDT"}),
                   round_tag="000004")
        ck("R2f v1 决策 leverage=2 仍 2x（g1 档/每决策改动不影响）",
           ("BNBUSDT", 2) in cli.lev_calls and ("BNBUSDT", 3) not in cli.lev_calls,
           cli.lev_calls)


# ───────────────────────────────── R3 决策 leg/leverage + bar 语义 ─────────────────────────
def test_r3_targets() -> None:
    print("=== R3 targets_from_decisions：leg/leverage + bar 语义 ===")
    T0, T1, T2, T3 = (pd.Timestamp(x) for x in
                      ("2026-12-01 00:00", "2026-12-01 04:00",
                       "2026-12-01 08:00", "2026-12-01 12:00"))
    ms = lambda t: int(t.value // 10 ** 6)          # noqa: E731
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "dec.parquet"
        _dec_file(p, [
            {"ts_code": "AAAUSDT", "time": T0, "signal": 1, "weight": 0.15,
             "leverage": 2.0, "leg": "iso"},
            {"ts_code": "BBBUSDT", "time": T1, "signal": -1, "weight": 0.1855455,
             "leverage": 3.0, "leg": "r5"},
            {"ts_code": "AAAUSDT", "time": T2, "signal": 0, "weight": 1e-6,
             "leverage": 2.0, "leg": None},
            {"ts_code": "CCCUSDT", "time": T2, "signal": -1, "weight": 0.1855455,
             "leverage": 3.0, "leg": "r5"},
        ])
        rs = M.targets_from_decisions(str(p), as_of_ms=ms(T3), semantics="state")
        ck("R3a state：leg/leverage 随同源行返回（AAA exit 不留在 legs）",
           rs["legs"].get("BBBUSDT") == "r5" and rs["legs"].get("CCCUSDT") == "r5"
           and "AAAUSDT" not in rs["legs"]
           and rs["leverage"].get("BBBUSDT") == 3.0 and rs["leverage"].get("CCCUSDT") == 3.0,
           (rs["legs"], rs["leverage"]))
        ck("R3b state：AAA 显式 0 平仓在 targets", rs["targets"].get("AAAUSDT") == 0.0,
           rs["targets"])
        # ── bar 语义：T1 只有 BBB 的 entry 行 ⇒ 只执行 BBB ──
        rb = M.targets_from_decisions(str(p), as_of_ms=ms(T1), semantics="bar")
        ck("R3c bar(T1)：只执行当根行 BBB（不含旧仓 AAA）",
           set(rb["targets"]) == {"BBBUSDT"}
           and abs(rb["targets"]["BBBUSDT"] + 0.1855455) < 1e-9, rb["targets"])
        ck("R3d bar(T1)：leg/leverage 来自当根决策行",
           rb["legs"] == {"BBBUSDT": "r5"} and rb["leverage"] == {"BBBUSDT": 3.0},
           (rb["legs"], rb["leverage"]))
        ck("R3e bar(T1)：state 视图保留 AAA+BBB（给 C4/C17 观测）",
           abs(rb["state_targets"].get("AAAUSDT", 0) - 0.15) < 1e-9
           and abs(rb["state_targets"].get("BBBUSDT", 0) + 0.1855455) < 1e-9,
           rb.get("state_targets"))
        # ── bar 语义：T3 没有任何决策行 ⇒ 0 目标（plan_orders 0 单）──
        rb3 = M.targets_from_decisions(str(p), as_of_ms=ms(T3), semantics="bar")
        ck("R3f bar(T3) 无新行 ⇒ targets={}（不产生订单）", rb3["targets"] == {},
           rb3["targets"])
        ck("R3g bar(T3) 状态视图仍有 BBB/CCC（持仓目标不变，不误判）",
           "BBBUSDT" in rb3["state_targets"] and "CCCUSDT" in rb3["state_targets"],
           rb3["state_targets"])
        # ── bar 语义：T2 有 AAA 显式 0 + CCC entry ⇒ 显式 0 仍平仓 ──
        rb2 = M.targets_from_decisions(str(p), as_of_ms=ms(T2), semantics="bar")
        ck("R3h bar(T2)：AAA 显式 signal=0 仍在 targets（0.0 平仓）",
           rb2["targets"].get("AAAUSDT") == 0.0
           and rb2["targets"].get("CCCUSDT") is not None
           and rb2["legs"].get("CCCUSDT") == "r5", rb2["targets"])
        ok_raise = False
        try:
            M.targets_from_decisions(str(p), as_of_ms=None, semantics="bar")
        except ValueError:
            ok_raise = True
        ck("R3i bar 语义缺 as_of_ms ⇒ 抛错（fail-closed）", ok_raise)
        k_bar = M._dec_cache_key(pd.DataFrame({"x": [1]}), str(p), None, True, "bar")
        k_state = M._dec_cache_key(pd.DataFrame({"x": [1]}), str(p), None, True, "state")
        ck("R3j 决策缓存键并入 bar 语义", k_bar != k_state)
        # ── target→plan：leg/leverage 透传 ──
        rb1 = M.targets_from_decisions(str(p), as_of_ms=ms(T1), semantics="bar")
        plans = EX.plan_orders(rb1["targets"], equity=1000.0, positions=[],
                               price_of={"BBBUSDT": 100.0}, limits=_limits(max_leverage=3.0),
                               legs=rb1["legs"], leverage=rb1["leverage"])
        ck("R3k plan_orders 订单带 leg/leverage",
           len(plans) == 1 and plans[0].get("leg") == "r5"
           and plans[0].get("leverage") == 3.0, plans)


# ───────────────────────────────── R4 ledger leg ─────────────────────────
def test_r4_ledger_leg() -> None:
    print("=== R4 ledger orders/fills leg（含老库幂等 ALTER 回填） ===")
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "ledger.duckdb"
        # 模拟**老库**：手工建不带 leg 列的表，然后交给 Ledger（migration 必须补列）
        import duckdb
        con = duckdb.connect(str(db))
        con.execute("CREATE TABLE orders (client_order_id VARCHAR, exch_order_id BIGINT, "
                    "symbol VARCHAR, side VARCHAR, order_type VARCHAR, qty DOUBLE, price DOUBLE, "
                    "reduce_only BOOLEAN, status VARCHAR, intent_ts VARCHAR, result_ts VARCHAR, "
                    "raw VARCHAR, px_source VARCHAR)")
        con.execute("CREATE TABLE fills (trade_id BIGINT, exch_order_id BIGINT, "
                    "client_order_id VARCHAR, symbol VARCHAR, side VARCHAR, price DOUBLE, "
                    "qty DOUBLE, quote_qty DOUBLE, fee DOUBLE, fee_asset VARCHAR, "
                    "realized_pnl DOUBLE, is_maker BOOLEAN, ts VARCHAR)")
        con.close()
        led = LG.Ledger(db)
        ck("R4a record_intent 落 leg",
           led.record_intent("cid1", "AAAUSDT", "SELL", 10.0, reduce_only=True, leg="iso"))
        # fills 不带 leg（sync_fills 的原始行）⇒ 由 cid→orders.leg 回填
        n = led.record_fills([{"trade_id": 1, "order_id": 123, "client_order_id": "cid1",
                               "symbol": "AAAUSDT", "side": "SELL", "price": 100.0,
                               "qty": 10.0, "quote_qty": 1000.0, "fee": 0.01,
                               "fee_asset": "USDT", "realized_pnl": 0.0, "is_maker": False,
                               "ts": "2026-12-28T00:00:00"}])
        ck("R4b fills 新写入 1 行", n == 1, n)
        fills = led.fills_since()
        ck("R4c fills_since 返回 leg 且由 cid→orders 回填为 iso",
           len(fills) == 1 and fills[0].get("leg") == "iso", fills)
        ro = led.recent_orders()
        ck("R4d recent_orders 带 leg", ro and ro[0].get("leg") == "iso", ro)
        # 旧行/无 leg 单保持 NULL（容错）
        led.record_intent("cid2", "BBBUSDT", "BUY", 1.0)
        led.record_fills([{"trade_id": 2, "order_id": 124, "client_order_id": "cid2",
                           "symbol": "BBBUSDT", "side": "BUY", "price": 10.0, "qty": 1.0,
                           "ts": "2026-12-28T00:00:01"}])
        f2 = [f for f in led.fills_since() if f["trade_id"] == 2][0]
        ck("R4e 无 leg 的单 ⇒ fills.leg 为 NULL（旧策略兼容）", f2.get("leg") is None, f2)


# ───────────────────────────────── R5 manage/trades/leg 持久化 ─────────────────────────
def _tiny_leg_strategy(dirp: Path) -> Path:
    p = dirp / "_tiny_leg_manage.py"
    p.write_text(
        'CONFIG = {"name": "_tiny_leg_manage", "market": "crypto", "bars": "crypto:4h",\n'
        '          "freq": "240min", "period": ["20240201", "20261231"],\n'
        '          "universe": ["crypto:AAAUSDT,BBBUSDT"], "params": {"leverage": 2.0}}\n'
        'REQUIRES = {"fields": [], "warmup_bars": 0}\n\n'
        'def signals(ctx):\n'
        '    return ctx.sql_signal("""SELECT ts_code, time, CAST(0 AS INTEGER) AS signal,\n'
        '                             0.0 AS weight FROM bars WHERE 1 = 0""")\n\n'
        'def manage(ctx):\n'
        '    idx = {}\n'
        '    tr = ctx.trades()\n'
        '    if tr is not None and len(tr) > 0 and "leg" in tr.columns:\n'
        '        for _, r in tr.iterrows():\n'
        '            if str(r.get("action")) == "open" and r.get("leg") is not None:\n'
        '                idx[(str(r["symbol"]), str(r["time"]))] = str(r["leg"])\n'
        '    for s in ctx.held:\n'
        '        p = ctx.pos(s)\n'
        '        key = (str(s), str(p["entry_time"]))\n'
        '        if idx.get(key) == "iso" and key not in ctx.st["trimmed"]:\n'
        '            ctx.reduce(s, 1.0 / 3.0, "trim")\n'
        '            ctx.st["trimmed"].add(key)\n',
        encoding="utf-8")
    return p


def _spos(sym: str, amt: float = -10.0) -> dict:
    return {"symbol": sym, "positionAmt": str(amt), "entryPrice": "100",
            "markPrice": "90", "leverage": "2", "positionInitialMargin": "450"}


def test_r5_manage() -> None:
    print("=== R5 manage：带 leg 的 trades 注入 / 只减 iso / 持久化 / 冲突 ===")
    from strategy.loader import load as load_strat
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        strat = load_strat(str(_tiny_leg_strategy(tdp)))
        fills = [
            {"trade_id": 1, "symbol": "AAAUSDT", "side": "SELL", "qty": 10.0,
             "price": 100.0, "ts": "2026-12-26T00:00:00", "leg": "iso"},
            {"trade_id": 2, "symbol": "BBBUSDT", "side": "SELL", "qty": 10.0,
             "price": 100.0, "ts": "2026-12-26T00:00:00", "leg": "r5"},
        ]
        tr = ML.trades_from_fills(fills)
        ck("R5a trades_from_fills 产出 action=open + leg（段起点同 ts）",
           len(tr) == 2 and set(tr["action"]) == {"open"}
           and set(tr["leg"]) == {"iso", "r5"}, tr.to_dict("records"))
        et = ML.entry_times_from_fills(fills)
        el = ML.entry_legs_from_fills(fills)
        ck("R5b entry_times / entry_legs 同段口径",
           et == {"AAAUSDT": "2026-12-26T00:00:00", "BBBUSDT": "2026-12-26T00:00:00"}
           and el == {"AAAUSDT": "iso", "BBBUSDT": "r5"}, (et, el))
        positions = [_spos("AAAUSDT"), _spos("BBBUSDT")]
        marks = {"AAAUSDT": 90.0, "BBBUSDT": 90.0}
        sp = tdp / "manage_state.json"
        r0 = ML.run_live_manage(strategy=strat, positions=positions, marks=marks,
                                entry_times=et, state_path=sp, today="2026-12-27T00:00:00",
                                commit=False, trades=None)
        ck("R5c trades=None（旧行为）⇒ 0 触发（证明 C1 注入是必要条件）",
           len(r0["new_trims"]) == 0, r0.get("new_trims"))
        r1 = ML.run_live_manage(strategy=strat, positions=positions, marks=marks,
                                entry_times=et, state_path=sp, today="2026-12-27T00:00:00",
                                commit=True, defer_commit=True, trades=tr)
        nt = r1["new_trims"]
        ck("R5d 只减 iso 腿（AAA），r5 腿（BBB）不触发；new_trims 带 leg",
           len(nt) == 1 and nt[0]["symbol"] == "AAAUSDT" and nt[0].get("leg") == "iso",
           nt)
        paths, info = ML.merge_trim_plans([], nt, positions, marks)
        ck("R5e merge_trim_plans 单带 leg + 沿用持仓杠杆（2x）",
           len(paths) == 1 and paths[0].get("leg") == "iso"
           and paths[0].get("leverage") == 2.0, paths)
        cr = ML.commit_manage_trims(sp, nt, strategy_name="_tiny_leg_manage")
        doc = json.loads(sp.read_text(encoding="utf-8"))
        ck("R5f manage_state 记录带 leg=iso",
           cr.get("saved") is True and doc["trimmed"][0].get("leg") == "iso", doc)
        r2 = ML.run_live_manage(strategy=strat, positions=positions, marks=marks,
                                entry_times=et, state_path=sp, today="2026-12-27T04:00:00",
                                commit=True, defer_commit=True, trades=tr)
        ck("R5g 重启（重读 state + 重建 trades）后不重复减档",
           r2["new_trims"] == [] and r2["scaled"].get("AAAUSDT") is not None,
           (r2["new_trims"], r2["scaled"]))
        # 旧 state（无 leg 键）仍可读
        old = tdp / "old_state.json"
        old.write_text(json.dumps({"schema": 1, "strategy": "x", "trimmed": [
            {"symbol": "AAAUSDT", "entry_time": "E1", "scale": 0.6666,
             "close_frac": 0.3333, "note": "", "at": "t"}]}), encoding="utf-8")
        st_old = ML.load_state(old)
        ck("R5h 旧 manage_state（无 leg）仍可读（leg=None）",
           st_old["trimmed"][("AAAUSDT", "E1")].get("leg") is None)
        # 同币多腿冲突 ⇒ fail-closed
        conflict_tr = [{"symbol": "AAAUSDT", "entry_time": "E1", "close_frac": 1 / 3,
                        "leg": "iso"},
                       {"symbol": "AAAUSDT", "entry_time": "E2", "close_frac": 1 / 3,
                        "leg": "r5"}]
        pl2, info2 = ML.merge_trim_plans([_order("AAAUSDT", "BUY", 100.0)],
                                         conflict_tr, positions, marks)
        ck("R5i 同币多腿 trim 冲突 ⇒ 不产任何单 + info leg_conflict",
           not [p for p in pl2 if p.get("symbol") == "AAAUSDT"]
           and any(i.get("status") == "leg_conflict" for i in info2), (pl2, info2))
        cm, unc = ML.trims_after_exec(conflict_tr, info2, [])
        ck("R5j 冲突的 trim 不提交（uncommitted why=plan_leg_conflict）",
           cm == [] and len(unc) == 2
           and all(u.get("why") == "plan_leg_conflict" for u in unc), (cm, unc))


# ───────────────────────────────── R6 同轮反手 / 空头口径 ─────────────────────────
def test_r6_flip() -> None:
    print("=== R6 同轮反手（先平旧 reduce_only + 后开新）/ 空头减仓符号 ===")
    pos_long = [{"symbol": "XUSDT", "positionAmt": "1.0", "markPrice": "100",
                 "leverage": "2", "entryPrice": "100"}]
    plans = EX.plan_orders({"XUSDT": -0.1}, equity=1000.0, positions=pos_long,
                           price_of={"XUSDT": 100.0}, limits=_limits(),
                           legs={"XUSDT": "r5"}, leverage={"XUSDT": 2.0},
                           pos_legs={"XUSDT": "iso"})
    orders = [p for p in plans if p.get("action") == "order"]
    ck("R6a long→short 拆 2 单：先平旧（SELL reduce_only）后开新（SELL 非 reduce）",
       len(orders) == 2
       and (orders[0]["side"], orders[0]["reduce_only"], orders[0]["notional"],
            orders[0]["exposure_delta"], orders[0].get("note"))
           == ("SELL", True, 100.0, -100.0, "flip:close")
       and (orders[1]["side"], orders[1]["reduce_only"], orders[1]["notional"],
            orders[1]["exposure_delta"], orders[1].get("note"))
           == ("SELL", False, 100.0, 100.0, "flip:open"),
       orders)
    ck("R6b 平旧带当前 leg=iso / 开新带目标 leg=r5",
       orders[0].get("leg") == "iso" and orders[1].get("leg") == "r5",
       [o.get("leg") for o in orders])
    # 空头减仓 / 平仓（带符号口径）
    pos_short = [{"symbol": "XUSDT", "positionAmt": "-1.0", "markPrice": "100",
                  "leverage": "2", "entryPrice": "100"}]
    red = EX.plan_orders({"XUSDT": -0.05}, equity=1000.0, positions=pos_short,
                         price_of={"XUSDT": 100.0}, limits=_limits())
    o = [p for p in red if p.get("action") == "order"][0]
    ck("R6c 空头部分减仓 = BUY、reduce_only=True、敞口 -50",
       (o["side"], o["reduce_only"], o["notional"], o["exposure_delta"])
       == ("BUY", True, 50.0, -50.0), o)
    close = EX.plan_orders({"XUSDT": 0.0}, equity=1000.0, positions=pos_short,
                           price_of={"XUSDT": 100.0}, limits=_limits())
    o2 = [p for p in close if p.get("action") == "order"][0]
    ck("R6d 空头平仓 = BUY、reduce_only=True、名义 100",
       (o2["side"], o2["reduce_only"], o2["notional"], o2["exposure_delta"])
       == ("BUY", True, 100.0, -100.0), o2)
    # 执行端到端：flip 两单都落地（close 成交后 leg_state 清掉 ⇒ 开新不被 LEG_CONFLICT 拦）
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 1000.0)
        cli = FakeClient(equity=1000.0, positions=[
            {"symbol": "XUSDT", "positionAmt": "1.0", "markPrice": "100",
             "leverage": "2", "marginType": "isolated", "entryPrice": "100"}],
            margin_used=50.0)
        r = EX.execute(plans, client=cli, ledger=led, limits=_limits(),
                       utc_date=TODAY, allowed_symbols=frozenset({"XUSDT"}),
                       round_tag="000010", pos_legs={"XUSDT": "iso"})
        ck("R6e 执行层同轮 flip 两单 FILLED（close 在前、open 在后）",
           len(cli.placed) == 2 and cli.placed[0]["reduce_only"] is True
           and cli.placed[1]["reduce_only"] is False
           and cli.placed[0]["side"] == cli.placed[1]["side"] == "SELL",
           (cli.placed, r.rejected))
    # 同向换腿（叠仓）⇒ LEG_CONFLICT
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 1000.0)
        cli = FakeClient(equity=1000.0, positions=[
            {"symbol": "XUSDT", "positionAmt": "1.0", "markPrice": "100",
             "leverage": "2", "marginType": "isolated", "entryPrice": "100"}],
            margin_used=50.0)
        p2 = EX.plan_orders({"XUSDT": 0.2}, equity=1000.0, positions=[
            {"symbol": "XUSDT", "positionAmt": "1.0", "markPrice": "100",
             "leverage": "2"}], price_of={"XUSDT": 100.0}, limits=_limits(),
            legs={"XUSDT": "r5"}, leverage={"XUSDT": 2.0}, pos_legs={"XUSDT": "iso"})
        r = EX.execute(p2, client=cli, ledger=led, limits=_limits(), utc_date=TODAY,
                       allowed_symbols=frozenset({"XUSDT"}), round_tag="000011",
                       pos_legs={"XUSDT": "iso"})
        ck("R6f 同向换腿（iso→r5 叠仓）⇒ LEG_CONFLICT 拒单、0 成交",
           not cli.placed
           and [x["code"] for x in r.rejected] == [R.R_LEG_CONFLICT],
           (cli.placed, r.rejected))


# ───────────────────────────────── R7 max_positions ─────────────────────────
def test_r7_max_positions() -> None:
    print("=== R7 C6 引擎侧 max_positions 并发闸 ===")
    positions = [
        {"symbol": "AAAUSDT", "positionAmt": "1", "markPrice": "100",
         "leverage": "2", "marginType": "isolated", "entryPrice": "100"},
        {"symbol": "BBBUSDT", "positionAmt": "1", "markPrice": "100",
         "leverage": "2", "marginType": "isolated", "entryPrice": "100"},
    ]
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 1000.0)
        cli = FakeClient(equity=1000.0, positions=positions, margin_used=50.0)
        plans = [_order("CCCUSDT", "BUY", 100.0, price=100.0, leverage=2.0),
                 _order("AAAUSDT", "SELL", 100.0, price=100.0, reduce_only=True,
                        leverage=2.0)]
        r = EX.execute(plans, client=cli, ledger=led, limits=_limits(max_positions=2),
                       utc_date=TODAY,
                       allowed_symbols=frozenset({"AAAUSDT", "BBBUSDT", "CCCUSDT"}),
                       round_tag="000020")
        ck("R7a 新开第 3 个标的 ⇒ 拒 MAX_POSITIONS",
           any(x["code"] == R.R_MAX_POSITIONS and x["symbol"] == "CCCUSDT"
               for x in r.rejected), r.rejected)
        ck("R7b 同轮减仓免检、照常发出",
           [p["symbol"] for p in cli.placed] == ["AAAUSDT"]
           and cli.placed[0]["reduce_only"] is True, cli.placed)
    # max_positions=4（g1 档）：4 个持仓 + 第 5 个新开被拒；已持有标的不重复计数
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 1000.0)
        pos4 = [{"symbol": s, "positionAmt": "0.1", "markPrice": "100",
                 "leverage": "2", "marginType": "isolated", "entryPrice": "100"}
                for s in ("AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT")]
        cli = FakeClient(equity=1000.0, positions=pos4, margin_used=20.0)
        plans = [_order("EEEUSDT", "BUY", 50.0, price=100.0, leverage=2.0),
                 _order("AAAUSDT", "BUY", 10.0, price=100.0, leverage=2.0)]
        r = EX.execute(plans, client=cli, ledger=led,
                       limits=_limits(max_positions=4), utc_date=TODAY,
                       allowed_symbols=frozenset({"AAAUSDT", "BBBUSDT", "CCCUSDT",
                                                  "DDDUSDT", "EEEUSDT"}),
                       round_tag="000021")
        ck("R7c 4 仓时新开第 5 只 ⇒ MAX_POSITIONS；加仓已持有标的不计数",
           any(x["code"] == R.R_MAX_POSITIONS and x["symbol"] == "EEEUSDT"
               for x in r.rejected)
           and [p["symbol"] for p in cli.placed] == ["AAAUSDT"],
           (r.rejected, cli.placed))


# ───────────────────────────────── R8 虚拟子账户 ─────────────────────────
def test_r8_subaccount() -> None:
    print("=== R8 C9/Q1 虚拟子账户 V=300+(real−baseline) ===")
    with tempfile.TemporaryDirectory() as td:
        s1 = SA.resolve(td, real_equity=5000.0, env={"ADATA_CAPITAL_CAP_USDT": "300"})
        ck("R8a 首次锚定基线 5000 ⇒ V=300",
           s1 and abs(s1["baseline_equity"] - 5000.0) < 1e-9
           and abs(s1["virtual_equity"] - 300.0) < 1e-9, s1)
        ck("R8b baseline 落盘可持久化（capital_baseline.json）",
           (Path(td) / SA.BASELINE_FILE).exists())
        s2 = SA.resolve(td, real_equity=5300.0, env={"ADATA_CAPITAL_CAP_USDT": "300"})
        ck("R8c 权益 +300 ⇒ V=600（等比复利）",
           abs(s2["virtual_equity"] - 600.0) < 1e-9, s2)
        s3 = SA.resolve(td, real_equity=4985.0, env={"ADATA_CAPITAL_CAP_USDT": "300"})
        ck("R8d 权益 −15 ⇒ V=285", abs(s3["virtual_equity"] - 285.0) < 1e-9, s3)
        ck("R8e 日初虚拟权益 = 300（real 5000）",
           SA.virtual_day_start(5000.0, 300.0, 5000.0) == 300.0)
        bad = False
        try:
            SA.resolve(td, real_equity=5300.0,
                       env={"ADATA_CAPITAL_CAP_USDT": "300",
                            "ADATA_CAPITAL_BASELINE_EQUITY": "4999"})
        except SA.SubaccountError:
            bad = True
        ck("R8f 落盘 baseline 与 env 冲突 ⇒ fail-closed", bad)
        bad2 = False
        try:
            SA.resolve(td, real_equity=5300.0, env={"ADATA_CAPITAL_CAP_USDT": "400"})
        except SA.SubaccountError:
            bad2 = True
        ck("R8g 本金封顶变更（300→400）⇒ fail-closed", bad2)
        ck("R8h 未配置 cap ⇒ None（旧口径逐字不变）",
           SA.resolve(td, real_equity=5000.0, env={}) is None)
    # 日亏分母用 V：real 只跌 15（0.3%）但在 V=300 上是 5% ⇒ DAILY_LOSS_HALT
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 5000.0)
        cli = FakeClient(equity=4985.0)
        plan = [_order("AAAUSDT", "BUY", 20.0, price=10.0, leverage=2.0)]
        sub = {"capital_cap_usdt": 300.0, "baseline_equity": 5000.0}
        r = EX.execute(plan, client=cli, ledger=led, limits=_limits(),
                       utc_date=TODAY, allowed_symbols=frozenset({"AAAUSDT"}),
                       round_tag="000030", subaccount=sub)
        ck("R8i 日亏 5% 按 V 判：real −0.3% ⇒ V −5% ⇒ 拒 DAILY_LOSS_HALT",
           [x["code"] for x in r.rejected] == [R.R_DAILY_LOSS], r.rejected)
    # 对照：不启用虚拟子账户同一笔放行
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 5000.0)
        cli = FakeClient(equity=4985.0)
        plan = [_order("AAAUSDT", "BUY", 20.0, price=10.0, leverage=2.0)]
        r = EX.execute(plan, client=cli, ledger=led, limits=_limits(),
                       utc_date=TODAY, allowed_symbols=frozenset({"AAAUSDT"}),
                       round_tag="000031")
        ck("R8j 旧口径同一笔放行（证明 R8i 是 V 口径导致）",
           len(r.placed) == 1 and not r.rejected, (r.rejected, r.placed))
    # 保证金分母用 V：margin_used=295 + 本笔 10 = 305 > 300 ⇒ MARGIN_EXCEEDED
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 5000.0)
        cli = FakeClient(equity=5000.0, margin_used=295.0)
        plan = [_order("AAAUSDT", "BUY", 20.0, price=10.0, leverage=2.0)]
        sub = {"capital_cap_usdt": 300.0, "baseline_equity": 5000.0}
        r = EX.execute(plan, client=cli, ledger=led, limits=_limits(),
                       utc_date=TODAY, allowed_symbols=frozenset({"AAAUSDT"}),
                       round_tag="000032", subaccount=sub)
        ck("R8k 保证金闸分母也用 V：295+10 > 300 ⇒ R_MARGIN",
           [x["code"] for x in r.rejected] == [R.R_MARGIN], r.rejected)
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 5000.0)
        cli = FakeClient(equity=5000.0, margin_used=295.0)
        plan = [_order("AAAUSDT", "BUY", 20.0, price=10.0, leverage=2.0)]
        r = EX.execute(plan, client=cli, ledger=led, limits=_limits(),
                       utc_date=TODAY, allowed_symbols=frozenset({"AAAUSDT"}),
                       round_tag="000033")
        ck("R8l 旧口径（分母 5000）同一笔放行", len(r.placed) == 1, r.rejected)


# ───────────────────────────────── R9 Q5 精度预检 ─────────────────────────
def test_r9_slot_precheck() -> None:
    print("=== R9 Q5 执行层槽精度预检（3×min_open_qty×px） ===")
    filters = [{"filterType": "LOT_SIZE", "stepSize": "0.1", "minQty": "0.1",
                "maxQty": "1000000"},
               {"filterType": "MIN_NOTIONAL", "notional": "5"}]
    # px=1000 ⇒ min_open_qty=0.1（minQty 臂）; MIN_NOTIONAL 臂=ceil(5/1000/0.1)*0.1=0.1
    # ⇒ 3×0.1×1000 = 300 USDT
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 1000.0)
        cli = FakeClient(equity=1000.0, filters=filters)
        plan = [_order("AAAUSDT", "BUY", 250.0, price=1000.0, leverage=2.0,
                       tgt_notional=250.0)]
        r = EX.execute(plan, client=cli, ledger=led, limits=_limits(),
                       utc_date=TODAY, allowed_symbols=frozenset({"AAAUSDT"}),
                       round_tag="000040", slot_precheck=True)
        ck("R9a 槽名义 250 < 门槛 300 ⇒ SLOT_PRECISION_SKIP（不下单）",
           not cli.placed
           and [x["code"] for x in r.rejected] == ["SLOT_PRECISION_SKIP"]
           and abs(float(r.rejected[0].get("required_notional", 0)) - 300.0) < 1e-6
           and abs(float(r.rejected[0].get("slot_notional", 0)) - 250.0) < 1e-6,
           r.rejected)
        import duckdb
        con = duckdb.connect(str(Path(td) / "ledger.duckdb"), read_only=True)
        ev = con.execute("SELECT code, detail FROM risk_events").fetchall()
        con.close()
        ck("R9b 结构化告警落台账 risk_events（code=SLOT_PRECISION_SKIP + JSON detail）",
           any(c == "SLOT_PRECISION_SKIP" for c, _ in ev)
           and any('"slot_notional"' in (d or "") for _, d in ev), ev)
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 1000.0)
        cli = FakeClient(equity=1000.0, filters=filters)
        plan = [_order("AAAUSDT", "BUY", 400.0, price=1000.0, leverage=2.0,
                       tgt_notional=400.0)]
        r = EX.execute(plan, client=cli, ledger=led, limits=_limits(),
                       utc_date=TODAY, allowed_symbols=frozenset({"AAAUSDT"}),
                       round_tag="000041", slot_precheck=True)
        ck("R9c 槽名义 400 ≥ 门槛 300 ⇒ 放行", len(r.placed) == 1 and not r.rejected,
           (r.rejected, r.placed))
    with tempfile.TemporaryDirectory() as td:
        led = _led_with_snapshot(td, 1000.0)
        cli = FakeClient(equity=1000.0, filters=filters)
        plan = [_order("AAAUSDT", "BUY", 250.0, price=1000.0, leverage=2.0,
                       tgt_notional=250.0)]
        r = EX.execute(plan, client=cli, ledger=led, limits=_limits(),
                       utc_date=TODAY, allowed_symbols=frozenset({"AAAUSDT"}),
                       round_tag="000042")
        ck("R9d 缺省（未开预检）逐字旧行为：放行",
           len(r.placed) == 1 and not r.rejected, r.rejected)


# ───────────────────────────────── R10 Q4 C4/C11 ─────────────────────────
def test_r10_selfcheck() -> None:
    print("=== R10 Q4 C4/C11 自检适配（hold；留痕可回滚） ===")
    now = 1_800_000_000_000
    old = now - 10 * 86_400_000
    pos = [("AAAUSDT", 5.0)]
    rec_hold = {"targets_full": {"AAAUSDT": 0.15}, "targets_absent_symbols": [],
                "stale_policy": "hold"}
    ok_hold, det_hold = S._magic_target_gap(rec_hold, pos, now_ms=now,
                                           entry_ms={"AAAUSDT": old})
    ck("R10a hold 策略持仓 10 天 >24h ⇒ 不判红（原 24h 腿寿命不适用）",
       ok_hold is True and "hold" in det_hold, det_hold)
    ok_exp, det_exp = S._magic_target_gap({"targets_full": {"AAAUSDT": 0.15},
                                          "targets_absent_symbols": []},
                                         pos, now_ms=now,
                                         entry_ms={"AAAUSDT": old})
    ck("R10b 非 hold（缺省 expire）同形状 ⇒ 仍判红（对照组）",
       ok_exp is False and "超寿命" in det_exp, det_exp)
    ok_nt, det_nt = S._magic_target_gap({"targets_full": {}, "targets_absent_symbols": [],
                                         "stale_policy": "hold"},
                                        pos, now_ms=now,
                                        entry_ms={"AAAUSDT": now - 3600_000})
    ck("R10c hold 策略仍保留「该平没平」检查（目标 0 却有仓 ⇒ 红）",
       ok_nt is False and "该平没平" in det_nt, det_nt)

    def _round(ts_ms: int, **kw) -> dict:
        r = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts_ms / 1000)),
             "bar": None, "targets": 0, "gross": 0.0, "planned": 0, "placed": 0,
             "rejected": 0, "failed": 0, "exec_on": True, "dry": False,
             "stale_policy": "hold"}
        r.update(kw)
        return r

    def _write(tmp: Path, recs: list[dict]) -> Path:
        (tmp / "magic_rounds.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n",
            encoding="utf-8")
        return tmp

    # 13 天 × 96 轮（15m 执行）覆盖 = 78 个 4h 点 > 红线 73
    n = 13 * 96
    recs = [_round(now - (n - 1 - i) * 900_000) for i in range(n)]
    spec = {"name": "crypto_magic_w69_g1", "interval": "4h", "bar_ms": 14_400_000,
            "params": {}, "stale_policy": "hold"}
    with tempfile.TemporaryDirectory() as td:
        d = _write(Path(td), recs)
        v = S._idle_check(d, now_ms=now, spec=spec)
        ck("R10d hold+4h 长空窗（≈78 点 >73）⇒ 只告警不判红（W71 Q4）",
           v["ok"] is True and v["level"] == "warn" and "W71 Q4" in v["detail"], v)
    with tempfile.TemporaryDirectory() as td:
        d = _write(Path(td), [{**r, "stale_policy": "expire"} for r in recs])
        v = S._idle_check(d, now_ms=now, spec=spec)
        ck("R10e 同形状但 stale_policy=expire ⇒ 仍判红（对照组）",
           v["ok"] is False, v["detail"][:160])
    old_env = os.environ.get("ADATA_SELFCHECK_HOLD_IDLE_STRICT")
    try:
        os.environ["ADATA_SELFCHECK_HOLD_IDLE_STRICT"] = "1"
        with tempfile.TemporaryDirectory() as td:
            d = _write(Path(td), recs)
            v = S._idle_check(d, now_ms=now, spec=spec)
            ck("R10f 回滚开关 ADATA_SELFCHECK_HOLD_IDLE_STRICT=1 ⇒ 恢复判红",
               v["ok"] is False, v["detail"][:160])
    finally:
        if old_env is None:
            os.environ.pop("ADATA_SELFCHECK_HOLD_IDLE_STRICT", None)
        else:
            os.environ["ADATA_SELFCHECK_HOLD_IDLE_STRICT"] = old_env
    # 独立硬判据仍生效：hold + 最后 3 轮 planned>0 placed=0 ⇒ 红
    recs_bad = [dict(r) for r in recs]
    for rr in recs_bad[-3:]:
        rr.update({"planned": 2, "placed": 0, "rejected": 2,
                   "rejected_codes": {"SLOT_PRECISION_SKIP": 2}})
    with tempfile.TemporaryDirectory() as td:
        d = _write(Path(td), recs_bad)
        v = S._idle_check(d, now_ms=now, spec=spec)
        ck("R10g 独立硬判据保留（hold 下 planned>0 但 placed==0 连续 3 轮 ⇒ 红）",
           v["ok"] is False and "planned>0" in v["detail"], v["detail"][:200])


def test_r11_prewarm() -> None:
    print("=== R11 P1-5 funding_3d 预热（分批 / 缓存 / 不碰交易） ===")
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        specf = tdp / "shadow_funding.py"
        specf.write_text(
            'CONFIG = {"name": "_shadow_funding", "market": "crypto", "bars": "crypto:4h",\n'
            '          "freq": "240min", "period": ["20240101", "20261231"],\n'
            '          "crypto_columns": ["funding_3d"],\n'
            '          "universe": ["crypto:AAAUSDT,BBBUSDT,CCCUSDT,DDDUSDT,EEEUSDT"],\n'
            '          "params": {}}\n'
            'REQUIRES = {"fields": [], "warmup_bars": 0}\n'
            'def signals(ctx):\n'
            '    return ctx.sql_signal("""SELECT ts_code, time, CAST(0 AS INTEGER) AS signal,\n'
            '                             0.0 AS weight FROM bars WHERE 1 = 0""")\n',
            encoding="utf-8")
        calls = []

        def fake_fetch(sym, a, b):
            calls.append((sym, int(a), int(b)))
            return [{"fundingTime": int(a) + 3_600_000, "fundingRate": "0.0001"}]

        st = tdp / "state"
        old = os.environ.pop("ADATA_BARS_HISTORY_FROM", None)
        try:
            r = M.prewarm_funding(strategy_path=str(specf), state_dir=st,
                                  batch_size=2, workers=1, sleep_s=0, fetch=fake_fetch,
                                  now_ms=1_800_000_000_000)
        finally:
            if old is not None:
                os.environ["ADATA_BARS_HISTORY_FROM"] = old
        ck("R11a 5 只 / batch=2 ⇒ 3 批、5 请求、ok",
           r.get("ok") is True and len(r.get("batches") or []) == 3
           and r.get("requests") == 5 and len(calls) == 5,
           (r.get("ok"), r.get("batches"), r.get("requests"), len(calls)))
        ck("R11b funding_cache.parquet + funding_meta.json 落盘",
           (st / "funding_cache.parquet").exists()
           and (st / "funding_meta.json").exists()
           and int(r.get("cache_rows") or 0) == 5, r.get("cache_rows"))
        ck("R11c 不创建台账/不写 manage_state（只预热缓存）",
           not (st / "ledger.duckdb").exists() and not (st / "manage_state.json").exists())


def main() -> int:
    test_r1_profile()
    test_r2_leverage()
    test_r3_targets()
    test_r4_ledger_leg()
    test_r5_manage()
    test_r6_flip()
    test_r7_max_positions()
    test_r8_subaccount()
    test_r9_slot_precheck()
    test_r10_selfcheck()
    test_r11_prewarm()
    print(f"\n=== 结果：PASS {PASS} / FAIL {FAIL} ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
