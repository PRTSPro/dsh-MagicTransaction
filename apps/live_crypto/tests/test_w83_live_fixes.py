# -*- coding: utf-8 -*-
r"""test_w83_live_fixes.py —— W83（2026-12-29）live 侧 F3/F6/F9/F10/F11/F4 回归。

跑法：`%PY% apps\live_crypto\tests\test_w83_live_fixes.py`（离线、秒级；rc=0 全绿）

| 段 | 断言 | 能变红的变异 |
|:--|:--|:--|
| W1 F3 | scaled 只作用于**同方向、同一仓位段**的续持；平仓(w=0)/翻向(反号) 不缩放新方向；旧段 trimmed 清掉 | 去掉 targets 方向判据 / 清掉 prune / scaled_targets 不看方向 |
| W2 F6 | `read_window(floor_ms=…)` 精确裁到 floor（缓存可多留、喂策略从 floor 起）；裁后覆盖不足仍 fail-closed | 不裁 / 裁在 verify 之后 / 裁后不判覆盖 |
| W3 F9 | `PARTIALLY_FILLED` 用 executedQty 推进轮内持仓/leg：后续 reduce 夹紧到剩余仓位；后续异 leg 单被 LEG_CONFLICT 拒；trim 不提交（下轮重试） | 只看 FILLED 才 `_track_fill` / 部分成交也算 FILLED 提交 trim |
| W4 F10 | `merge_trim_plans` 遇同标的 flip:close+flip:open 时保留两张、不吞 flip:open（covered_by_flip） | 先全删再只回填 covered（旧 bug） |
| W5 F11 | `write_decisions` 缺省落盘按 `time, action, ts_code, step`（NULLS LAST）确定性排序；step 不落盘 | 去掉 step 排序键 |
| W6 F4 | g1 专属档流动性白名单豁免 PNUTUSDT（仅 g1；conservative 不豁免）；liquidity.json 记 exempt | 给 conservative 也加 / 不并进 allowed |
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import pandas as pd                                                  # noqa: E402

from live_crypto import bars_cache as BC                             # noqa: E402
from live_crypto import executor as EX                               # noqa: E402
from live_crypto import manage_live as ML                            # noqa: E402
from live_crypto import risk                                          # noqa: E402
from live_crypto import tick as TK                                    # noqa: E402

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


def _read_decisions(path) -> pd.DataFrame:
    """读回 decisions 小夹具（DuckDB 带 ts_code 谓词的有界读；保持落盘行序）。"""
    import duckdb                                                    # noqa: PLC0415

    con = duckdb.connect()
    try:
        return con.execute(
            "SELECT * FROM read_parquet(?) WHERE ts_code = '1000BONKUSDT'",
            [str(path)]).fetchdf()
    finally:
        con.close()


class _NoTrim:
    """最小策略：manage 什么都不做（只测 scaled/cleared 状态机）。"""

    def manage(self, ctx):                                           # noqa: ARG002
        return None


def _pos(sym: str, amt: float, px: float = 100.0) -> dict:
    return {"symbol": sym, "positionAmt": str(amt), "entryPrice": str(px),
            "markPrice": str(px), "leverage": "2", "positionInitialMargin": "10",
            "liquidationPrice": str(px * 0.7)}


# ─────────────────────────────── W1：F3 scaled 翻向 ───────────────────────────────

def test_w1_f3_scaled_flip() -> None:
    print("=== W1 F3 scaled 只作用同方向同仓位段 ===")
    sym = "FARTCOINUSDT"
    old_et = "2025-06-29T16:00:00"
    new_et = "2025-07-01T16:00:00"
    with tempfile.TemporaryDirectory() as td:
        sp = Path(td) / "manage_state.json"
        ML.save_state(sp, {"trimmed": {(sym, old_et): {
            "symbol": sym, "entry_time": old_et, "scale": 2 / 3,
            "close_frac": 1 / 3, "note": "trim 0.3333", "at": "2025-06-29T20:00:00",
            "leg": "iso"}}}, strategy="_w83")
        args = dict(strategy=_NoTrim(), marks={sym: 100.0}, state_path=sp,
                    today="2025-07-01T20:00:00", commit=False)
        # ① 续持：同方向目标 ⇒ 乘 2/3
        r_hold = ML.run_live_manage(positions=[_pos(sym, 10.0)],
                                    entry_times={sym: old_et},
                                    targets={sym: 0.18}, **args)
        _check("W1a 同向续持 ⇒ scaled 命中 2/3",
               abs(float((r_hold.get("scaled") or {}).get(sym, 0)) - 2 / 3) < 1e-9,
               str(r_hold.get("scaled")))
        # ② 翻向：目标反号 ⇒ 不缩放新方向（FARTCOIN 2025-07-01 场景）
        r_flip = ML.run_live_manage(positions=[_pos(sym, 10.0)],
                                    entry_times={sym: old_et},
                                    targets={sym: -0.18}, **args)
        _check("W1b 翻向（target 反号）⇒ scaled 不作用新方向",
               not (r_flip.get("scaled") or {}), str(r_flip.get("scaled")))
        # ③ 平仓：目标 0 ⇒ 不缩放
        r_close = ML.run_live_manage(positions=[_pos(sym, 10.0)],
                                     entry_times={sym: old_et},
                                     targets={sym: 0.0}, **args)
        _check("W1c 平仓（target=0）⇒ scaled 空",
               not (r_close.get("scaled") or {}), str(r_close.get("scaled")))
        # ④ 翻向后新段：entry_time 变了 ⇒ 旧 record 被清掉（cleared）+ scaled 空
        r_new = ML.run_live_manage(positions=[_pos(sym, -10.0)],
                                   entry_times={sym: new_et},
                                   targets={sym: -0.18}, **args)
        _check("W1d 新段（entry_time 变）⇒ 旧 trimmed 进 cleared、scaled 空",
               len(r_new.get("cleared") or []) == 1
               and r_new["cleared"][0].get("entry_time") == old_et
               and not (r_new.get("scaled") or {}),
               f"cleared={r_new.get('cleared')} scaled={r_new.get('scaled')}")
        _check("W1e 新段 trimmed_n=0", r_new.get("trimmed_n") == 0, str(r_new.get("trimmed_n")))
        # ⑤ clear_manage_trims 落盘清旧键（幂等）
        cl = ML.clear_manage_trims(sp, r_new.get("cleared") or [], strategy_name="_w83")
        doc = json.loads(sp.read_text(encoding="utf-8"))
        _check("W1f clear_manage_trims 把旧段从盘上删掉（saved/removed=1）",
               cl.get("saved") is True and cl.get("removed") == 1
               and doc.get("trimmed") == [], f"{cl} / {doc}")
        cl2 = ML.clear_manage_trims(sp, r_new.get("cleared") or [])
        _check("W1g clear_manage_trims 幂等（第二次 removed=0 不写盘）",
               cl2.get("saved") is False and cl2.get("removed") == 0, str(cl2))
        # ⑥ 平仓后（无持仓/无 entry_time）也会清掉旧段
        r_flat = ML.run_live_manage(positions=[], entry_times={},
                                    targets={}, strategy=_NoTrim(), marks={},
                                    state_path=sp, today="2025-07-01T20:00:00",
                                    commit=False)
        _check("W1h 持仓归零+entry_times 空 ⇒ cleared 空（盘上已无旧键）",
               r_flat.get("cleared_n") == 0, str(r_flat.get("cleared")))
    # ⑦ scaled_targets 方向判据
    stt = {"trimmed": {(sym, "E1"): {"scale": 2 / 3}}}
    t_ok, a_ok = ML.scaled_targets({sym: 0.18}, held_entries={sym: "E1"},
                                   state=stt, pos_dirs={sym: 1})
    t_bad, a_bad = ML.scaled_targets({sym: -0.18}, held_entries={sym: "E1"},
                                     state=stt, pos_dirs={sym: 1})
    t_zero, a_zero = ML.scaled_targets({sym: 0.0}, held_entries={sym: "E1"},
                                       state=stt, pos_dirs={sym: 1})
    _check("W1i scaled_targets 同向续持 ⇒ 乘 2/3",
           abs(t_ok[sym] - 0.12) < 1e-9 and a_ok.get(sym) is not None, str(t_ok))
    _check("W1j scaled_targets 翻向 ⇒ 不缩放",
           abs(t_bad[sym] - (-0.18)) < 1e-9 and not a_bad, str(t_bad))
    _check("W1k scaled_targets 平仓 0 ⇒ 不缩放（0 不变、applied 空）",
           t_zero[sym] == 0.0 and not a_zero, str(t_zero))


# ─────────────────────────────── W2：F6 floor 裁窗 ───────────────────────────────

def _mk_4h_bars(sym: str, start: datetime, n: int) -> pd.DataFrame:
    rows = []
    for i in range(n):
        t = start + timedelta(hours=4 * i)
        px = 100.0 + i
        rows.append({"ts_code": sym, "time": t, "open": px, "high": px + 1,
                     "low": px - 1, "close": px + 0.5, "vol": 10.0,
                     "amount": 1000.0 + i, "taker_buy_quote": 500.0})
    return pd.DataFrame(rows)


def test_w2_f6_floor_clip() -> None:
    print("=== W2 F6 read_window(floor_ms=…) 精确裁窗 ===")
    now = int(datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    bms = 14_400_000
    end_ms = BC.last_closed_open_ms(now, bar_ms=bms)
    t_end = datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc).replace(tzinfo=None)
    n = 80
    start = t_end - timedelta(hours=4 * (n - 1))
    df = _mk_4h_bars("AAAUSDT", start, n)
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "bars_cache_4h.parquet"
        df.to_parquet(p, index=False)
        floor = start + timedelta(hours=4 * 20)
        _floor_ms = int(floor.replace(tzinfo=timezone.utc).timestamp() * 1000)
        w = BC.read_window(p, symbols=["AAAUSDT"], now_ms=now, interval="4h",
                           need=BC.window_need("4h"), floor_ms=_floor_ms)
        _check("W2a 裁到 floor 后行数 = 60（80-20）", len(w) == 60, f"实际 {len(w)}")
        _check("W2b 最早行 == floor（更早 20 根不进窗口）",
               str(w["time"].min()) == str(pd.Timestamp(floor)), str(w["time"].min()))
        # 裁后覆盖不足（<60 根）必须 fail-closed（不能裁完就绕过 verify）
        floor2 = start + timedelta(hours=4 * 30)
        try:
            BC.read_window(p, symbols=["AAAUSDT"], now_ms=now, interval="4h",
                           need=BC.window_need("4h"),
                           floor_ms=int(floor2.replace(tzinfo=timezone.utc).timestamp() * 1000))
            ok = False
            msg = "没有抛"
        except BC.BarsCacheError as e:
            ok = True
            msg = str(e)[:120]
        _check("W2c 裁后只剩 50 根 < 60 ⇒ 仍抛 BarsCacheError", ok, msg)
        w0 = BC.read_window(p, symbols=["AAAUSDT"], now_ms=now, interval="4h",
                            need=BC.window_need("4h"))
        _check("W2d 不传 floor_ms ⇒ 行为不变（80 根全给）", len(w0) == 80, f"实际 {len(w0)}")


# ─────────────────────────────── W3：F9 部分成交 ───────────────────────────────

class _PlaceRes:
    def __init__(self, order: dict):
        self._order = order

    def to_dict(self) -> dict:
        return {"order": self._order}


class _FakeExecClient:
    """假执行客户端：account/position_risk/place_order（按队列回不同 status/executedQty）。"""

    base_url = "https://testnet.binancefuture.com"
    has_credentials = True

    def __init__(self, positions: list[dict], replies: list[tuple[str, float]]):
        self._positions = positions
        self._replies = list(replies)
        self.orders: list[dict] = []

    def exchange_info(self):
        return {"symbols": [{"symbol": "TESTUSDT", "status": "TRADING"}]}

    def symbol_info(self, sym: str, *, refresh: bool = False):       # noqa: ARG002
        return {"symbol": sym, "filters": [
            {"filterType": "LOT_SIZE", "stepSize": "0.01", "minQty": "0.01",
             "maxQty": "1000000"},
            {"filterType": "MIN_NOTIONAL", "notional": "1"}]}

    def account(self):
        return {"totalMarginBalance": "5000", "totalWalletBalance": "5000",
                "availableBalance": "4000", "totalUnrealizedProfit": "0",
                "totalPositionInitialMargin": "100", "totalMaintMargin": "10",
                "positions": self._positions}

    def position_risk(self, symbol: str | None = None):              # noqa: ARG002
        return self._positions

    def set_leverage(self, symbol: str, leverage: int):
        return {"symbol": symbol, "leverage": int(leverage)}

    def set_margin_type(self, symbol: str, margin_type: str):
        return {"symbol": symbol, "marginType": str(margin_type).upper()}

    def place_order(self, *, symbol, side, order_type, new_client_order_id, quantity=None,
                    reduce_only=None, **kw):                         # noqa: ARG002
        self.orders.append({"symbol": symbol, "side": side, "qty": str(quantity),
                            "reduce_only": bool(reduce_only)})
        st, fq = self._replies.pop(0) if self._replies else ("FILLED", float(quantity))
        return _PlaceRes({
            "orderId": 700 + len(self.orders), "symbol": symbol, "side": side,
            "status": st, "avgPrice": "100.0",
            "executedQty": str(fq), "reduceOnly": bool(reduce_only),
            "clientOrderId": new_client_order_id})

    def query_order(self, *a, **kw):                                 # noqa: ARG002
        return None

    def now_ms(self) -> int:
        return 1_800_000_000_000

    def user_trades(self, *a, **kw):                                 # noqa: ARG002
        return []


class _FakeLedger:
    def orders_today(self, *_a) -> int:                              # noqa: ARG002
        return 0

    def day_start_equity(self, *_a) -> float:                        # noqa: ARG002
        return 5000.0

    def record_risk(self, *_a, **_kw) -> None:
        return None

    def record_intent(self, *_a, **_kw) -> bool:
        return True

    def record_order_result(self, *_a, **_kw) -> None:
        return None


def _run_exec(positions: list[dict], plans: list[dict], replies: list[tuple[str, float]]):
    cli = _FakeExecClient(positions, replies)
    res = EX.execute(plans, client=cli, ledger=_FakeLedger(),
                     limits=risk.RiskLimits(max_leverage=3.0),
                     utc_date="2026-12-29", dry_run=False,
                     allowed_symbols=frozenset({"TESTUSDT"}),
                     round_tag="120000")
    return res, cli


def test_w3_f9_partial_fill() -> None:
    print("=== W3 F9 PARTIALLY_FILLED 用 executedQty 推进轮内状态 ===")
    pos = [_pos("TESTUSDT", 10.0, 100.0)]
    plans = [
        {"symbol": "TESTUSDT", "action": "order", "side": "SELL", "notional": 400.0,
         "reduce_only": True, "exposure_delta": -400.0, "price": 100.0},
        {"symbol": "TESTUSDT", "action": "order", "side": "SELL", "notional": 1000.0,
         "reduce_only": True, "exposure_delta": -1000.0, "price": 100.0},
    ]
    # 第一单只成交 2（下单 4），第二单计划 10 必须按剩余持仓 8 夹紧
    res, cli = _run_exec(pos, plans, [("PARTIALLY_FILLED", 2.0), ("FILLED", 8.0)])
    p0 = (res.placed or [{}])[0]
    _check("W3a 部分成交进 placed 且带 partial/executed_qty/remaining_qty",
           p0.get("status") == "PARTIALLY_FILLED" and p0.get("partial") is True
           and abs(float(p0.get("executed_qty") or 0) - 2.0) < 1e-9
           and abs(float(p0.get("remaining_qty") or 0) - 2.0) < 1e-9, str(p0))
    q2 = str(cli.orders[1]["qty"]) if len(cli.orders) > 1 else None
    _check("W3b 同轮第二张 reduce_only 夹紧到剩余持仓 8（不是 10）",
           len(cli.orders) == 2 and abs(float(q2) - 8.0) < 1e-9,
           f"orders={cli.orders}")
    # 部分成交开仓 → 轮内 leg_state 已有 iso ⇒ 同轮异 leg 单被 LEG_CONFLICT 拒
    plans2 = [
        {"symbol": "TESTUSDT", "action": "order", "side": "BUY", "notional": 100.0,
         "reduce_only": False, "exposure_delta": 100.0, "price": 100.0, "leg": "iso"},
        {"symbol": "TESTUSDT", "action": "order", "side": "BUY", "notional": 50.0,
         "reduce_only": False, "exposure_delta": 50.0, "price": 100.0, "leg": "r5"},
    ]
    res2, cli2 = _run_exec([], plans2, [("PARTIALLY_FILLED", 0.4), ("FILLED", 0.5)])
    codes = [r.get("code") for r in res2.rejected]
    _check("W3c 部分成交开仓 ⇒ 轮内 leg_state=iso ⇒ 同轮异 leg 单 LEG_CONFLICT 拒",
           "LEG_CONFLICT" in codes and len(cli2.orders) == 1,
           f"rejected={res2.rejected} orders={cli2.orders}")
    # trim 提交语义：PARTIALLY_FILLED ⇒ 不提交，显式 why，下轮重试
    tr = {"symbol": "TESTUSDT", "entry_time": "2026-12-29T00:00:00",
          "close_frac": 1 / 3, "scale": 2 / 3}
    info = [{"symbol": "TESTUSDT", "status": "placed", "side": "SELL"}]
    placed = [{"symbol": "TESTUSDT", "side": "SELL", "qty": "4", "cid": "c1",
               "status": "PARTIALLY_FILLED", "partial": True,
               "executed_qty": 2.0, "remaining_qty": 2.0}]
    com, unc = ML.trims_after_exec([tr], info, placed)
    _check("W3d trim 部分成交 ⇒ committed 空、uncommitted why=status_PARTIALLY_FILLED",
           com == [] and len(unc) == 1 and unc[0].get("why") == "status_PARTIALLY_FILLED",
           f"{com} / {unc}")


# ─────────────────────────────── W4：F10 flip 不被吞 ───────────────────────────────

def test_w4_f10_merge_flip() -> None:
    print("=== W4 F10 merge_trim_plans 遇 flip:open 优先反手不吞单 ===")
    pos = [_pos("XUSDT", 10.0, 100.0)]
    plans = EX.plan_orders({"XUSDT": -0.1}, equity=1000.0, positions=pos,
                           price_of={"XUSDT": 100.0}, limits=risk.RiskLimits(),
                           legs={"XUSDT": "r5"}, leverage={"XUSDT": 2.0},
                           pos_legs={"XUSDT": "iso"})
    orders0 = [p for p in plans if p.get("action") == "order"]
    _check("W4a 前置：plan_orders 给 flip:close + flip:open 两张",
           len(orders0) == 2 and orders0[1].get("note") == "flip:open", str(orders0))
    trim = [{"symbol": "XUSDT", "entry_time": "E1", "close_frac": 1 / 3,
             "scale": 2 / 3, "leg": "iso"}]
    merged, info = ML.merge_trim_plans(plans, trim, pos, {"XUSDT": 100.0})
    mo = [p for p in merged if p.get("action") == "order" and p.get("symbol") == "XUSDT"]
    _check("W4b 合并后 flip:close + flip:open 两张都在（flip:open 不被吞）",
           len(mo) == 2 and any(p.get("note") == "flip:open" for p in mo)
           and any(p.get("note") == "flip:close" for p in mo)
           and not any(p.get("note") == "manage:trim" for p in mo), str(mo))
    _check("W4c info 状态 = covered_by_flip",
           bool(info) and info[0].get("status") == "covered_by_flip", str(info))
    com, unc = ML.trims_after_exec(trim, info, [])
    _check("W4d covered_by_flip ⇒ trim 不提交（why=plan_covered_by_flip）",
           com == [] and len(unc) == 1 and unc[0].get("why") == "plan_covered_by_flip",
           f"{com} / {unc}")


# ─────────────────────────────── W5：F11 ORDER BY step ───────────────────────────────

def test_w5_f11_order_by_step() -> None:
    print("=== W5 F11 write_decisions ORDER BY 含 step ===")
    from strategy.managed import write_decisions
    t = "2025-01-20 04:00:00"
    base = {"ts_code": "1000BONKUSDT", "time": t, "qty": None, "frac": None,
            "prio": 100.0, "weight": 0.185546, "leverage": 3.0, "leg": "r5"}
    # 故意把 step=1 的 wgt:rebalance 放前面、step=0 的 sig:close 放后面
    df = pd.DataFrame([
        {**base, "action": "sell", "note": "wgt:rebalance", "step": 1,
         "reduce_only": False},
        {**base, "action": "sell", "note": "sig:close", "step": 0,
         "reduce_only": True},
    ])
    with tempfile.TemporaryDirectory() as td:
        out1 = Path(td) / "d1.parquet"
        write_decisions(df, "unused", out1, t_ty="TIMESTAMP")
        r1 = _read_decisions(out1)
        _check("W5a 落盘行序 = step 升序（sig:close 在前，与输入顺序无关）",
               len(r1) == 2 and str(r1.iloc[0]["note"]) == "sig:close"
               and str(r1.iloc[1]["note"]) == "wgt:rebalance", str(r1[["note"]]))
        _check("W5b step 不落盘（列集不变）", "step" not in r1.columns, str(list(r1.columns)))
        # 输入反序也应得到同一行序（确定性）
        df2 = df.iloc[::-1].reset_index(drop=True)
        out2 = Path(td) / "d2.parquet"
        write_decisions(df2, "unused", out2, t_ty="TIMESTAMP")
        r2 = _read_decisions(out2)
        _check("W5c 输入反序 ⇒ 输出行序一致（确定性）",
               list(r2["note"]) == list(r1["note"]), str(r2[["note"]]))
        # 没有 step 列 ⇒ 退回旧排序键、不报错
        df3 = df.drop(columns=["step"])
        out3 = Path(td) / "d3.parquet"
        write_decisions(df3, "unused", out3, t_ty="TIMESTAMP")
        _check("W5d 无 step 列 ⇒ 仍可落盘（旧键兜底）",
               len(_read_decisions(out3)) == 2)


# ─────────────────────────────── W6：F4 g1 白名单豁免 ───────────────────────────────

def test_w6_f4_liquidity_exempt() -> None:
    print("=== W6 F4 g1 专属档流动性白名单豁免 PNUTUSDT ===")
    _check("W6a RiskLimits.g1().liquidity_exempt == ('PNUTUSDT',)",
           risk.RiskLimits.g1().liquidity_exempt == ("PNUTUSDT",),
           str(risk.RiskLimits.g1().liquidity_exempt))
    _check("W6b 保守档不豁免", risk.RiskLimits().liquidity_exempt == (),
           str(risk.RiskLimits().liquidity_exempt))
    env_g1 = {"ADATA_RISK_PROFILE": "g1"}
    env_c = {"ADATA_RISK_PROFILE": "conservative"}
    _check("W6c from_env(g1) 保留豁免",
           risk.RiskLimits.from_env(env_g1).liquidity_exempt == ("PNUTUSDT",))
    _check("W6d from_env(conservative) 不豁免",
           risk.RiskLimits.from_env(env_c).liquidity_exempt == ())
    orig_qv = TK.quote_volumes
    old_env = {k: os.environ.get(k) for k in ("ADATA_LIQUIDITY_SOURCE",)}
    try:
        TK.quote_volumes = lambda client, source: {                 # noqa: ARG005
            "PNUTUSDT": 0.0, "AAAUSDT": 1e9, "BBBUSDT": 1.0}
        os.environ["ADATA_LIQUIDITY_SOURCE"] = "env"
        with tempfile.TemporaryDirectory() as td:
            st = Path(td)
            a_g1 = TK.liquidity_whitelist(None, risk.RiskLimits.g1(), state=st,
                                         now_ts=1_800_000_000.0)
            doc_g1 = json.loads((st / TK.LIQ_STATE_FILE).read_text(encoding="utf-8"))
            _check("W6e g1 白名单含 PNUTUSDT（量=0 也放行）+ AAAUSDT，不含 BBBUSDT",
                   "PNUTUSDT" in a_g1 and "AAAUSDT" in a_g1 and "BBBUSDT" not in a_g1,
                   str(sorted(a_g1)))
            _check("W6f liquidity.json 记 exempt=['PNUTUSDT']",
                   doc_g1.get("exempt") == ["PNUTUSDT"], str(doc_g1.get("exempt")))
            a_c = TK.liquidity_whitelist(None, risk.RiskLimits(), state=st,
                                         now_ts=1_800_000_000.0)
            doc_c = json.loads((st / TK.LIQ_STATE_FILE).read_text(encoding="utf-8"))
            _check("W6g 保守档白名单不含 PNUTUSDT、exempt=[]",
                   "PNUTUSDT" not in a_c and doc_c.get("exempt") == [],
                   f"{sorted(a_c)} / {doc_c.get('exempt')}")
    finally:
        TK.quote_volumes = orig_qv
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def main() -> int:
    for fn in (test_w1_f3_scaled_flip, test_w2_f6_floor_clip, test_w3_f9_partial_fill,
               test_w4_f10_merge_flip, test_w5_f11_order_by_step,
               test_w6_f4_liquidity_exempt):
        fn()
    print(f"\n=== 结果：PASS {PASS} / FAIL {FAIL} ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:                                                # noqa: BLE001
        import traceback
        traceback.print_exc()
        sys.exit(1)
