# -*- coding: utf-8 -*-
r"""test_monitor_orders.py —— 仪表台「怎么买 / 怎么卖」操作单（`monitor.orders_block`）回归。

跑法：`%PY% apps\live_crypto\tests\test_monitor_orders.py`
（`apps\live_crypto\tests\run_all.py` 会自动收编本文件 —— 门禁「加密实盘测试（快档）」的载体）

## 为什么要有这个文件（老板 2026-11-17 15:15 需求）

> 「我觉得目前我们的策略实盘信号监测功能，在显示最近信号的时候，
>   应该同步显示该怎么买入以及该怎么卖出。」

监测页原来只显示**目标权重**（`AKEUSDT -0.2000`）。权重是内部口径，不是"我该做什么"：
老板要的是**哪只、什么方向、下多少、多少钱、多少倍、止损在哪、什么时候卖**。

`monitor.orders_block` 就是把 `targets` 翻译成这份操作单，并且**只翻译、不推算**：

* 方向按**交易所真实下单方向**分组（`buy` / `sell`）——
  做空开仓在交易所就是 **SELL**，所以"怎么卖"必须先分清是哪一类 SELL；
* 名义 = 本金 × |敞口|，数量 = 名义 ÷ 参考价，保证金 = 名义 ÷ 交易所杠杆；
* 交易所杠杆取策略 decisions 的 `leverage` 列，**取不到给 null**；
* 参考价取 bars 缓存最后一根已收盘 bar 的 `close`，**取不到给 null 并说明**；
* 本机无账户（keyless）⇒ 平/减仓数量按**上轮目标**反推，必须标 `est_from_prev`。

## 判据取向（改回去必红）

| 用例 | 把哪一处改回去会红 |
|:--|:--|
| `T1_no_delta_no_orders` | 目标与上一轮一致时仍编出订单 |
| `T2_open_short_is_sell` | 把做空开仓算成 BUY（方向错 = 反向交易） |
| `T3_open_long_is_buy` | 做多开仓不是 BUY |
| `T4_close_long_is_sell` | 平多不是 SELL / 不用上轮目标估数量 |
| `T5_close_short_is_buy` | 平空不是 BUY（平空要买入） |
| `T6_flip_described` | 反手当成单笔普通单（不说"先平后开两笔"） |
| `T7_add_reduce` | 加/减仓方向或意图标错 |
| `T8_leverage_missing_not_guessed` | 杠杆缺失时瞎算保证金 |
| `T9_no_price_explained` | 没有参考价时仍编数量/名义 |
| `T10_blocked_skipped` | 被挡标的（NOT_TRADABLE）照样下成单 |
| `T11_absent_skipped` | 尺寸回溯不到的标的不解释就跳过 |
| `T12_exit_rules_from_params` | 出场规则自己推算、不照抄策略参数 |
| `T13_no_targets_returns_none` | 引擎没算也硬造一张空操作单 |
| `T14_expired_close_reason` | 目标过期（fail-closed 平仓）不写原因 |
| `T15_positions_table` | 目标持仓表口径（只含有目标的、带价与杠杆） |
| `T16_last_jsonl_record` | 上一轮目标读不出（增量判定退化成全开仓） |
| `T17_intent_edges` | `_intent` 边界（抖动/EPS/同号同值） |
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto import monitor  # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f" —— {detail}" if detail else ""))


#: 现役 magic 策略决策表的**真实列**（frac 口径；2026-11-17 实测自本机 state 目录）
FRAC_COLS = ["ts_code", "time", "signal", "qty", "prio", "frac", "leverage", "action", "note"]

#: 4h bar 的开盘时刻（UTC naive；epoch ms 是 5m 栅格的整数倍，`bars_cache.load` 会校验）
BAR = "2026-11-17T00:00:00"

#: 参数（照抄 `crypto_bear_rally_fade_4h` 实测的 21 键里的出场相关项）
PARAMS = {"tp": 0.09, "sl": 0.2, "hold_bars": 120, "bars_per_day": 6.0, "sl_atr": 0.0,
          "max_positions": 10, "frac": 0.1, "lev": 1.0}


def _state(tmp: Path, *, dec_rows: list[dict] | None = None, cols: list[str] | None = None,
           prices: dict[str, float] | None = None, interval: str = "4h") -> Path:
    """造一个最小 state 目录：决策表（给杠杆/备注）+ bars 缓存（给参考价）。"""
    import pandas as pd                                    # noqa: PLC0415

    st = tmp / "state"
    mw = st / "magic_work"
    mw.mkdir(parents=True, exist_ok=True)
    if dec_rows is not None:
        cs = cols if cols is not None else FRAC_COLS
        pd.DataFrame([{c: r.get(c) for c in cs} for r in dec_rows]).to_parquet(
            mw / "dec_magic.parquet", index=False)
    if prices:
        rows = []
        for sym, px in prices.items():
            rows.append({"ts_code": sym, "time": pd.Timestamp(BAR), "open": px, "high": px,
                         "low": px, "close": px, "vol": 1.0, "amount": px})
        pd.DataFrame(rows).to_parquet(mw / f"bars_cache_{interval}.parquet", index=False)
    return st


def _dec(sym: str, *, lev: float | None = 2.0, signal: int = 1, frac: float = 0.1,
         action: str = "hold", note: str | None = None) -> dict:
    return {"ts_code": sym, "time": BAR, "signal": signal, "qty": 0.0, "prio": 1.0,
            "frac": frac, "leverage": lev, "action": action, "note": note}


def _res(targets: dict[str, float], *, gross: float | None = None, interval: str = "4h",
         blocked: list[dict] | None = None, absent: list[str] | None = None,
         expired: dict | None = None, stops: dict | None = None) -> dict:
    """本轮引擎输出（够 `orders_block` 用的最小形状）。"""
    return {"targets": targets, "gross": gross, "interval": interval,
            "blocked": blocked or [], "absent": absent or [],
            "expired": expired or {}, "stops": stops or {}}


def t1_no_delta_no_orders() -> None:
    print("\n[T1] 目标与上一轮一致 ⇒ 不该有任何单")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("BTCUSDT")], prices={"BTCUSDT": 50000.0})
        ob = monitor.orders_block(res=_res({"BTCUSDT": 0.2}), state_dir=st, params=PARAMS,
                                  prev_targets={"BTCUSDT": 0.2})
        check("T1_buy_empty", ob["buy"] == [], str(ob["buy"]))
        check("T1_sell_empty", ob["sell"] == [], str(ob["sell"]))
        check("T1_hold_n", ob["hold_n"] == 1, str(ob["hold_n"]))
        check("T1_summary", "需 BUY 单 0 笔" in ob["summary"] and "需 SELL 单 0 笔" in ob["summary"],
              ob["summary"])


def t2_open_short_is_sell() -> None:
    print("\n[T2] 开空 = 交易所 SELL（不是 BUY）")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("AKEUSDT", lev=2.0)], prices={"AKEUSDT": 0.0102})
        ob = monitor.orders_block(res=_res({"AKEUSDT": -0.2}), state_dir=st, params=PARAMS,
                                  prev_targets={})
        check("T2_in_sell", len(ob["sell"]) == 1 and ob["buy"] == [], str(ob["sell"]))
        row = ob["sell"][0]
        check("T2_order_side_sell", row["order_side"] == "SELL", str(row))
        check("T2_intent_open_short", row["intent"] == "open" and row["intent_zh"] == "开空", str(row))
        check("T2_exposure", row["exposure_pct"] == 20.0, str(row["exposure_pct"]))
        check("T2_notional_base_1000", row["notional_usdt"] == 200.0, str(row["notional_usdt"]))
        check("T2_qty_from_px", abs(row["qty"] - round(200.0 / 0.0102, 6)) < 1e-9, str(row["qty"]))
        check("T2_margin_div_leverage", row["margin_usdt"] == 100.0, str(row["margin_usdt"]))
        check("T2_ref_px", row["ref_px"] == 0.0102, str(row["ref_px"]))


def t3_open_long_is_buy() -> None:
    print("\n[T3] 开多 = BUY")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("ETHUSDT", lev=3.0)], prices={"ETHUSDT": 2000.0})
        ob = monitor.orders_block(res=_res({"ETHUSDT": 0.3}), state_dir=st, params=PARAMS,
                                  prev_targets={})
        check("T3_in_buy", len(ob["buy"]) == 1 and ob["sell"] == [], str(ob["buy"]))
        row = ob["buy"][0]
        check("T3_order_side_buy", row["order_side"] == "BUY", str(row))
        check("T3_intent_open_long", row["intent_zh"] == "开多", str(row))
        # 🔴 2026-12-06 口径变更：保证金按**执行层杠杆**（executor `set_leverage` = max_leverage = 2），
        #    不是策略列（这里 3.0）⇒ 300 ÷ 2 = 150（旧口径会算成 100）。
        check("T3_margin_exec_lev", row["margin_usdt"] == 150.0, str(row["margin_usdt"]))
        check("T3_leverage_is_exec", row["leverage"] == 2.0, str(row.get("leverage")))
        check("T3_leverage_strategy_kept", row["leverage_strategy"] == 3.0,
              str(row.get("leverage_strategy")))


def t4_close_long_is_sell() -> None:
    print("\n[T4] 平多 = SELL，数量按上轮目标估")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("BTCUSDT")], prices={"BTCUSDT": 50000.0})
        ob = monitor.orders_block(res=_res({"BTCUSDT": 0.0}), state_dir=st, params=PARAMS,
                                  prev_targets={"BTCUSDT": 0.25})
        check("T4_in_sell", len(ob["sell"]) == 1 and ob["buy"] == [], str(ob["sell"]))
        row = ob["sell"][0]
        check("T4_side", row["order_side"] == "SELL" and row["intent_zh"] == "平多", str(row))
        check("T4_est_flag", row["est_from_prev"] is True, str(row["est_from_prev"]))
        check("T4_notional_from_prev", row["notional_usdt"] == 250.0, str(row["notional_usdt"]))
        check("T4_qty_from_prev", abs(row["qty"] - round(250.0 / 50000.0, 6)) < 1e-9, str(row["qty"]))


def t5_close_short_is_buy() -> None:
    print("\n[T5] 平空 = BUY（买回）")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("AKEUSDT")], prices={"AKEUSDT": 0.01})
        ob = monitor.orders_block(res=_res({"AKEUSDT": 0.0}), state_dir=st, params=PARAMS,
                                  prev_targets={"AKEUSDT": -0.3})
        check("T5_in_buy", len(ob["buy"]) == 1 and ob["sell"] == [], str(ob["buy"]))
        row = ob["buy"][0]
        check("T5_side", row["order_side"] == "BUY" and row["intent_zh"] == "平空", str(row))
        check("T5_notional_from_prev", row["notional_usdt"] == 300.0, str(row["notional_usdt"]))


def t6_flip_described() -> None:
    print("\n[T6] 反手 = 先平后开两笔单")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("BTCUSDT")], prices={"BTCUSDT": 50000.0})
        ob = monitor.orders_block(res=_res({"BTCUSDT": 0.2}), state_dir=st, params=PARAMS,
                                  prev_targets={"BTCUSDT": -0.2})
        rows = ob["buy"] + ob["sell"]
        check("T6_one_row", len(rows) == 1, str(rows))
        row = rows[0]
        check("T6_intent_flip", row["intent"] == "flip" and "反手" in row["intent_zh"], str(row))
        check("T6_order_side_new_dir", row["order_side"] == "BUY", str(row))
        check("T6_note_two_orders", "两笔单" in str(row["note"]), str(row["note"]))


def t7_add_reduce() -> None:
    print("\n[T7] 加仓 / 减仓")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("BTCUSDT")], prices={"BTCUSDT": 50000.0})
        add = monitor.orders_block(res=_res({"BTCUSDT": 0.2}), state_dir=st, params=PARAMS,
                                   prev_targets={"BTCUSDT": 0.1})
        check("T7_add_buy", len(add["buy"]) == 1 and add["buy"][0]["intent"] == "add"
              and add["buy"][0]["intent_zh"] == "加多", str(add["buy"]))
        red = monitor.orders_block(res=_res({"BTCUSDT": 0.1}), state_dir=st, params=PARAMS,
                                   prev_targets={"BTCUSDT": 0.3})
        check("T7_reduce_sell", len(red["sell"]) == 1 and red["sell"][0]["intent"] == "reduce"
              and red["sell"][0]["intent_zh"] == "减多", str(red["sell"]))
        # 做空的加/减方向相反
        add_s = monitor.orders_block(res=_res({"BTCUSDT": -0.2}), state_dir=st, params=PARAMS,
                                     prev_targets={"BTCUSDT": -0.1})
        check("T7_short_add_sell", len(add_s["sell"]) == 1 and add_s["sell"][0]["intent_zh"] == "加空",
              str(add_s["sell"]))
        red_s = monitor.orders_block(res=_res({"BTCUSDT": -0.1}), state_dir=st, params=PARAMS,
                                     prev_targets={"BTCUSDT": -0.3})
        check("T7_short_reduce_buy", len(red_s["buy"]) == 1 and red_s["buy"][0]["intent_zh"] == "减空",
              str(red_s["buy"]))


def t8_leverage_missing_not_guessed() -> None:
    print("\n[T8] 杠杆缺失 ⇒ 保证金 null（不猜）")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("BTCUSDT", lev=None)], prices={"BTCUSDT": 50000.0})
        ob = monitor.orders_block(res=_res({"BTCUSDT": 0.2}), state_dir=st, params=PARAMS,
                                  prev_targets={})
        row = ob["buy"][0]
        # 🔴 2026-12-06 口径变更：策略列缺失 **不等于** 保证金不可算 —— 保证金按执行层杠杆
        #    （executor 恒 set_leverage(2)），策略那一列只留档在 `leverage_strategy`。
        check("T8_lev_strategy_none", row["leverage_strategy"] is None, str(row.get("leverage_strategy")))
        check("T8_leverage_is_exec", row["leverage"] == 2.0, str(row.get("leverage")))
        check("T8_margin_from_exec", row["margin_usdt"] == 100.0, str(row["margin_usdt"]))
        check("T8_notional_still", row["notional_usdt"] == 200.0, str(row["notional_usdt"]))
        # 真正"不可知"的形态：执行杠杆读不到 ⇒ 保证金必须 null（不凭空给数）
        ob2 = monitor.orders_block(res=_res({"BTCUSDT": 0.2}), state_dir=st, params=PARAMS,
                                   prev_targets={}, exec_leverage=-1.0)
        row2 = ob2["buy"][0]
        check("T8_exec_unknown_margin_none", row2["margin_usdt"] is None, str(row2))
        check("T8_exec_unknown_basis", row2["margin_basis"] == monitor.MARGIN_BASIS_UNKNOWN,
              str(row2.get("margin_basis")))
        check("T8_exec_unknown_leverage_none", row2["leverage"] is None, str(row2.get("leverage")))


def t9_no_price_explained() -> None:
    print("\n[T9] 没有参考价 ⇒ 数量/名义 null + 明说原因")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("BTCUSDT")], prices=None)
        ob = monitor.orders_block(res=_res({"BTCUSDT": 0.2}), state_dir=st, params=PARAMS,
                                  prev_targets={})
        row = ob["buy"][0]
        check("T9_px_none", row["ref_px"] is None and row["qty"] is None, str(row))
        check("T9_notional_none", row["notional_usdt"] is None, str(row))
        check("T9_basis_explained", "bars 缓存不存在" in ob["basis"], ob["basis"])
        check("T9_price_src_none", ob["price_src"] is None, str(ob["price_src"]))
        check("T9_direction_kept", row["order_side"] == "BUY", str(row))


def t10_blocked_skipped() -> None:
    print("\n[T10] 被挡标的（NOT_TRADABLE）不下单")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("EVAAUSDT"), _dec("BTCUSDT")],
                    prices={"EVAAUSDT": 1.0, "BTCUSDT": 50000.0})
        ob = monitor.orders_block(
            res=_res({"EVAAUSDT": 0.2, "BTCUSDT": 0.1}, blocked=[{
                "code": "NOT_TRADABLE", "why": "交易所不给该标的可用状态", "symbols": ["EVAAUSDT"]}]),
            state_dir=st, params=PARAMS, prev_targets={})
        syms = [r["symbol"] for r in ob["buy"] + ob["sell"]]
        check("T10_not_ordered", "EVAAUSDT" not in syms, str(syms))
        check("T10_in_skip", any(s["symbol"] == "EVAAUSDT" and s["code"] == "NOT_TRADABLE"
                                for s in ob["skip"]), str(ob["skip"]))
        pos = [p for p in ob["positions"] if p["symbol"] == "EVAAUSDT"]
        check("T10_position_flagged", len(pos) == 1 and pos[0]["blocked"] == "NOT_TRADABLE", str(pos))


def t11_absent_skipped() -> None:
    print("\n[T11] 尺寸回溯不到（absent）⇒ 跳过并说明")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("BTCUSDT")], prices={"BTCUSDT": 50000.0})
        ob = monitor.orders_block(res=_res({"BTCUSDT": 0.0}, absent=["BTCUSDT"]),
                                  state_dir=st, params=PARAMS, prev_targets={})
        check("T11_skip_code", any(s["symbol"] == "BTCUSDT" and s["code"] == "SIZING_ABSENT"
                                  for s in ob["skip"]), str(ob["skip"]))
        check("T11_no_orders", ob["buy"] == [] and ob["sell"] == [], str(ob["buy"] + ob["sell"]))


def t12_exit_rules_from_params() -> None:
    print("\n[T12] 出场规则 = 策略参数原样")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("BTCUSDT")], prices={"BTCUSDT": 50000.0})
        ob = monitor.orders_block(res=_res({"BTCUSDT": 0.2}), state_dir=st, params=PARAMS,
                                  prev_targets={})
        ex = ob["exit"]
        check("T12_tp_sl", ex["tp"] == 0.09 and ex["sl"] == 0.2, str(ex))
        check("T12_hold_days", ex["hold_days"] == 20.0, str(ex))
        check("T12_text", "止盈 9.00%" in ex["text"] and "≈20 天" in ex["text"], ex["text"])
        empty = monitor.orders_block(res=_res({"BTCUSDT": 0.2}), state_dir=st, params={},
                                     prev_targets={})
        check("T12_no_params_none", empty["exit"] is None, str(empty["exit"]))


def t13_no_targets_returns_none() -> None:
    print("\n[T13] 引擎没算（没有 targets）⇒ 不编空操作单")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td))
        check("T13_none", monitor.orders_block(res={}, state_dir=st, params=PARAMS) is None)
        check("T13_none_res", monitor.orders_block(res=None, state_dir=st, params=PARAMS) is None)
        check("T13_empty_targets", monitor.orders_block(res={"targets": {}}, state_dir=st) is None)


def t14_expired_close_reason() -> None:
    print("\n[T14] 目标过期（fail-closed 平仓）要写原因")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("BTCUSDT")], prices={"BTCUSDT": 50000.0})
        ob = monitor.orders_block(
            res=_res({"BTCUSDT": 0.0}, expired={"BTCUSDT": {"reason": "frac_stale：尺寸超过 86400s 未更新"}}),
            state_dir=st, params=PARAMS, prev_targets={"BTCUSDT": 0.2})
        row = ob["sell"][0]
        check("T14_reason", "frac_stale" in str(row["note"]), str(row["note"]))


def t15_positions_table() -> None:
    print("\n[T15] 目标持仓表：只含有目标的标的")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("AKEUSDT", lev=2.0), _dec("BTCUSDT", lev=5.0)],
                    prices={"AKEUSDT": 0.01, "BTCUSDT": 50000.0})
        ob = monitor.orders_block(res=_res({"AKEUSDT": -0.2, "BTCUSDT": 0.0}),
                                  state_dir=st, params=PARAMS, prev_targets={"AKEUSDT": -0.2})
        check("T15_only_nonzero", [p["symbol"] for p in ob["positions"]] == ["AKEUSDT"],
              str(ob["positions"]))
        p = ob["positions"][0]
        check("T15_side_short", p["side"] == "short" and p["side_zh"] == "做空", str(p))
        check("T15_hold_zh", p["action_now"] == "hold" and p["action_now_zh"] == "持有中", str(p))
        check("T15_has_px_lev", p["ref_px"] == 0.01 and p["leverage"] == 2.0, str(p))
        check("T15_margin", p["margin_usdt"] == 100.0, str(p))


def t16_last_jsonl_record() -> None:
    print("\n[T16] last_jsonl_record：读最后一行（大文件尾部读）、坏行跳过、空文件 None")
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "monitor.jsonl"
        p.write_text("", encoding="utf-8")
        check("T16_empty_none", monitor.last_jsonl_record(p) is None)
        lines = [json.dumps({"i": i, "targets": {"BTCUSDT": 0.1 * (i % 3)}}) for i in range(3000)]
        lines.append("{坏行不是 JSON")
        lines.append(json.dumps({"i": 9999, "targets": {"BTCUSDT": -0.2}}))
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        rec = monitor.last_jsonl_record(p)
        check("T16_last_ok", rec is not None and rec["i"] == 9999, str(rec))
        check("T16_targets_kept", rec["targets"] == {"BTCUSDT": -0.2}, str(rec))


def t17_intent_edges() -> None:
    print("\n[T17] _intent 边界")
    cases = [
        ((0.0, 0.0), "hold"), ((-0.2, 0.0), "open"), ((0.0, 0.2), "close"),
        ((0.2, -0.2), "flip"), ((0.2, 0.1), "add"), ((0.1, 0.2), "reduce"),
        ((0.2, 0.2), "hold"), ((0.2, 0.2 + 1e-12), "hold"),   # 抖动 < EPS ⇒ 不动
        ((-0.2, -0.1), "add"), ((-0.1, -0.2), "reduce"),
    ]
    for (w, prev), want in cases:
        got = monitor._intent(w, prev)
        check(f"T17_{w}_{prev}", got == want, f"got {got} want {want}")
    sides = [monitor._order_side("open", 1), monitor._order_side("open", -1),
             monitor._order_side("close", 1), monitor._order_side("close", -1)]
    check("T17_sides", sides == ["BUY", "SELL", "SELL", "BUY"], str(sides))


def t18_margin_uses_exec_leverage() -> None:
    """🔴 2026-12-06（Leader 令）：保证金必须按**执行层杠杆**算，不是策略 decisions 列。

    病灶现场：r5e 的策略列是 5x（lb_lev=5.0），执行层却恒 `set_leverage(2)`
    ⇒ 同一笔 309.24 名义：旧口径展示 61.85、真实 154.62（差 2.5×）。
    本用例把策略列设成 5x、执行杠杆注入 2x，两条数都断言 —— 改回策略列必红。
    """
    print("\n[T18] 保证金 = 名义 ÷ **执行层杠杆**（不是策略列）")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("AKEUSDT", lev=5.0)], prices={"AKEUSDT": 1.0})
        ob = monitor.orders_block(res=_res({"AKEUSDT": 0.3092425}), state_dir=st, params=PARAMS,
                                  prev_targets={}, exec_leverage=2.0)
        row = ob["buy"][0]
        check("T18_notional", row["notional_usdt"] == 309.24, str(row["notional_usdt"]))
        check("T18_margin_exec_2x", row["margin_usdt"] == 154.62, str(row["margin_usdt"]))
        check("T18_not_strategy_5x", row["margin_usdt"] != 61.85, str(row["margin_usdt"]))
        check("T18_leverage_exec", row["leverage"] == 2.0, str(row.get("leverage")))
        check("T18_leverage_strategy", row["leverage_strategy"] == 5.0, str(row.get("leverage_strategy")))
        check("T18_margin_basis", row["margin_basis"] == monitor.MARGIN_BASIS_EXEC,
              str(row.get("margin_basis")))
        check("T18_basis_text_exec", ("÷ 2x" in ob["basis"]) and ("不是策略列" in ob["basis"]), ob["basis"])


def t19_signal_mode_not_orderable() -> None:
    """🔴 2026-12-06（Leader 令）：signal 模式下这批单**不会发出去**，必须机械可判读。

    字段契约：行内 `executable=False` + `exec_basis="signal 模式：仅信号，不产生订单"`，
    块级同名字段 + `summary` 带同一句话；`exec_on=True` 时必须变 True（否则是恒假的假标记）。
    """
    print("\n[T19] signal 模式：行内 + summary 必须标「仅信号，不产生订单」")
    with tempfile.TemporaryDirectory() as td:
        st = _state(Path(td), dec_rows=[_dec("BTCUSDT", lev=2.0)], prices={"BTCUSDT": 50000.0})
        res = _res({"BTCUSDT": 0.2})
        res["exec_on"] = False                      # = 本机 ADATA_CRYPTO_EXEC=off 的那一轮
        ob = monitor.orders_block(res=res, state_dir=st, params=PARAMS, prev_targets={})
        row = ob["buy"][0]
        check("T19_row_executable_false", row["executable"] is False, str(row.get("executable")))
        check("T19_row_exec_basis", row["exec_basis"] == monitor.EXEC_BASIS_SIGNAL,
              str(row.get("exec_basis")))
        check("T19_block_executable_false", ob["executable"] is False, str(ob.get("executable")))
        check("T19_block_exec_basis", ob["exec_basis"] == monitor.EXEC_BASIS_SIGNAL,
              str(ob.get("exec_basis")))
        check("T19_summary_has_notice", monitor.EXEC_BASIS_SIGNAL in str(ob["summary"]), ob["summary"])
        # 正例（防"恒假"）：exec_on=True 的轮次必须 executable=True 且没有那句告警
        st2 = _state(Path(td) / "b", dec_rows=[_dec("BTCUSDT", lev=2.0)], prices={"BTCUSDT": 50000.0})
        res2 = _res({"BTCUSDT": 0.2})
        res2["exec_on"] = True
        ob2 = monitor.orders_block(res=res2, state_dir=st2, params=PARAMS, prev_targets={})
        check("T19_exec_on_true_row", ob2["buy"][0]["executable"] is True, str(ob2["buy"][0]))
        check("T19_exec_on_true_basis_none", ob2["buy"][0]["exec_basis"] is None,
              str(ob2["buy"][0].get("exec_basis")))
        check("T19_exec_on_no_notice", monitor.EXEC_BASIS_SIGNAL not in str(ob2["summary"]), ob2["summary"])
        # 空操作单也要有同一组字段（页面不必判空分支）
        eo = monitor._empty_orders("本轮无操作单")
        check("T19_empty_orders_fields",
              eo["executable"] is False and eo["exec_on"] is False and "exec_basis" in eo, str(eo))


def main() -> int:
    print("=" * 78)
    print("monitor.orders_block（怎么买 / 怎么卖）回归")
    print("=" * 78)
    t1_no_delta_no_orders()
    t2_open_short_is_sell()
    t3_open_long_is_buy()
    t4_close_long_is_sell()
    t5_close_short_is_buy()
    t6_flip_described()
    t7_add_reduce()
    t8_leverage_missing_not_guessed()
    t9_no_price_explained()
    t10_blocked_skipped()
    t11_absent_skipped()
    t12_exit_rules_from_params()
    t13_no_targets_returns_none()
    t14_expired_close_reason()
    t15_positions_table()
    t16_last_jsonl_record()
    t17_intent_edges()
    t18_margin_uses_exec_leverage()
    t19_signal_mode_not_orderable()
    print()
    print(f"==> PASS {PASS} · FAIL {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
