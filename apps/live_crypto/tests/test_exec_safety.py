# -*- coding: utf-8 -*-
r"""test_exec_safety.py —— 下单安全性回归（DEF-20261031-05 / -07 的护栏）。

跑法：`%PY% apps\live_crypto\tests\test_exec_safety.py`

## 这两条缺陷（本文件就是让它们再也不能发生）

**DEF-20261031-07（critical）**：`plan_orders` 的 `reduce_only` 判据原来是

    reduce_only = (delta < 0 and cur_notional > 0 and tgt_notional <= 0)

⇒ **只有"目标清零"才带 reduceOnly**，部分减仓（0 < 目标 < 当前）产出**普通 SELL**。
若仓位在"计划 → 下单"之间被外部缩小（另一引擎 / 手动平仓 / 部分成交），这张 SELL 会
**反手开空** —— 而本系统是纯多头语义，敞口符号一错，风控与台账全部按多头算。
生产实证：`20261031-MASKUSDT-112500-1 SELL 75.0 reduce_only=False`。

**DEF-20261031-05（high）**：死区原来对**所有**差额生效

    if abs(delta) < equity * 0.005: skip("within_deadband")

⇒ 权益 4444 时死区 22.2U，一笔 **20U 的残仓**永远平不掉（目标明明写着 0）。
实盘 `skipped` 明细里长期有 `reason=within_deadband & tgt_notional=0` 的行。

## 判据取向（改回去必红）

| 用例 | 把哪一行改回去会红 |
|:--|:--|
| `partial_reduce_gets_reduce_only` | `reduce_only = (delta < 0 and cur_notional > 0)` 加回 `and tgt_notional <= 0` |
| `zero_target_ignores_deadband` | 死区条件去掉 `and tgt_notional > 0` |
| `reduce_only_clamped_to_live_position` | 删掉 `execute` 里 `pos_amt_live` 夹紧段 |
| `reduce_only_rejected_when_no_position` | 同上（删夹紧段 ⇒ 会照发一张 800 张的 SELL = 开空） |
| `legacy_non_reduce_only_sell_flagged` | 台账历史遗留判据 `scan_legacy_sells` 失效 |

⚠️ **反向不许放宽**：`nonzero_target_still_uses_deadband`（目标非 0 的小额微调仍须跳过）
与 `add_position_not_reduce_only`（加仓不得带 reduceOnly，否则币安拒单）也在本文件里。
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto import executor, magic, risk  # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f" —— {detail}" if detail else ""))


# ─────────────────────────── 假交易所 / 假台账（不联网） ───────────────────────────
class _PlaceRes:
    def __init__(self, order: dict) -> None:
        self._order = order

    def to_dict(self) -> dict:
        return {"order": self._order}


class FakeClient:
    """最小假交易所。`positions` 决定 position_risk() 返回什么（execute 用它夹紧数量）。"""

    def __init__(self, positions: list[dict] | None = None, equity: float = 4_444.0,
                 step: str = "0.001", px: float = 1.0) -> None:
        self.positions = list(positions or [])
        self.equity = equity
        self.step = step
        self.px = px
        self.orders: list[dict] = []
        #: 2026-11-02 P4：`set_margin_type` 的记录（executor 会逐标的设 ISOLATED 并回读）
        self.margin_types: dict[str, str] = {}

    def account(self) -> dict:
        return {"totalMarginBalance": self.equity, "totalWalletBalance": self.equity,
                "availableBalance": self.equity, "totalUnrealizedProfit": 0.0,
                "totalPositionInitialMargin": 0.0}

    def position_risk(self) -> list:
        return list(self.positions)

    def symbol_info(self, symbol: str) -> dict:
        return {"symbol": symbol, "pricePrecision": 2, "filters": [
            {"filterType": "LOT_SIZE", "stepSize": self.step, "minQty": self.step},
            {"filterType": "MIN_NOTIONAL", "notional": "5"}]}

    def set_leverage(self, symbol: str, leverage: int) -> dict:
        return {"leverage": leverage}

    def set_margin_type(self, symbol: str, margin_type: str) -> dict:
        """2026-11-02 P4：executor 逐标的设 ISOLATED，再回读 `positionRisk.marginType` 确认。"""
        self.margin_types[symbol] = str(margin_type).upper()
        return {"symbol": symbol, "marginType": str(margin_type).upper()}

    def place_order(self, *, symbol: str, side: str, quantity=None,
                    reduce_only: bool | None = None, **kw) -> _PlaceRes:
        self.orders.append({"symbol": symbol, "side": side,
                            "qty": str(quantity), "reduce_only": reduce_only})
        return _PlaceRes({"orderId": 900000 + len(self.orders), "status": "FILLED",
                          "avgPrice": str(self.px), "executedQty": str(quantity)})


class FakeLedger:
    def __init__(self) -> None:
        self.intents: list[dict] = []
        self.results: list[dict] = []
        self.risks: list[dict] = []

    def day_start_equity(self, utc_date: str):
        return None

    def orders_today(self, utc_date: str) -> int:
        return 0

    def record_intent(self, cid, symbol, side, qty, **kw) -> bool:
        self.intents.append({"cid": cid, "symbol": symbol, "side": side, "qty": qty, **kw})
        return True

    def record_order_result(self, cid, exch_id, status, raw, **kw) -> None:
        self.results.append({"cid": cid, "status": status})

    def record_risk(self, code, symbol, side, notional, detail=None, dry=False) -> None:
        self.risks.append({"code": code, "symbol": symbol, "dry": bool(dry)})


# ─────────────────────────── 台账历史遗留判据（DEF-20261031-07 ④） ───────────────────────────
def scan_legacy_sells(orders: list[dict]) -> list[dict]:
    """识别「纯多头系统里不带 reduceOnly 的 SELL」= 历史遗留（不是合规的开空）。

    判据：按 (symbol, 时间顺序) 扫，某符号一旦出现过 BUY，则其后所有
    `side=SELL and reduce_only=False` 的行都是**减仓却未标 reduceOnly** ——
    本系统不开空，所以不存在"合法的非 reduceOnly SELL"。
    **只识别 + 登记，不改台账**（台账是事实）。
    """
    seen_buy: set[str] = set()
    out: list[dict] = []
    for row in orders:
        sym = str(row.get("symbol") or "")
        side = str(row.get("side") or "").upper()
        if side == "BUY":
            seen_buy.add(sym)
            continue
        if side == "SELL" and not bool(row.get("reduce_only")):
            if sym in seen_buy:
                out.append({"client_order_id": row.get("client_order_id"),
                            "symbol": sym, "qty": row.get("qty"),
                            "status": row.get("status"),
                            "verdict": "历史遗留：减仓未标 reduceOnly（敞口符号风险）"})
    return out


# ─────────────────────────── plan 层 ───────────────────────────
def test_plan_layer() -> None:
    print("\n[plan_orders 死区 / reduceOnly]")
    limits = risk.RiskLimits()
    eq = 4_444.0
    dead = eq * limits.deadband_ratio          # 22.22

    # ① DEF-20261031-07：部分减仓（目标 0.125 / 当前 0.30）必须带 reduceOnly
    plans = executor.plan_orders(
        {"MASKUSDT": 0.125}, equity=eq,
        positions=[{"symbol": "MASKUSDT", "positionAmt": "1000", "markPrice": "1.0"}],
        price_of={"MASKUSDT": 1.0}, limits=limits)
    o = [p for p in plans if p["action"] == "order"]
    check("partial_reduce_gets_reduce_only",
          len(o) == 1 and o[0]["side"] == "SELL" and o[0]["reduce_only"] is True,
          f"产出={o}")
    check("partial_reduce_notional_correct",
          len(o) == 1 and abs(float(o[0]["notional"]) - (1000 - eq * 0.125)) < 0.01,
          f"notional={o[0]['notional'] if o else None}")

    # ② DEF-20261031-07 ③（回归，不许改坏）：目标清零的全平单仍必须 reduceOnly
    plans = executor.plan_orders(
        {"X": 0.0}, equity=eq,
        positions=[{"symbol": "X", "positionAmt": "1000", "markPrice": "1.0"}],
        price_of={"X": 1.0}, limits=limits)
    o = [p for p in plans if p["action"] == "order"]
    check("full_close_keeps_reduce_only",
          len(o) == 1 and o[0]["side"] == "SELL" and o[0]["reduce_only"] is True,
          f"产出={o}")

    # ③ 反向不得放宽：加仓不带 reduceOnly（带了币安直接拒单）
    plans = executor.plan_orders(
        {"X": 0.30}, equity=eq, positions=[], price_of={"X": 1.0}, limits=limits)
    o = [p for p in plans if p["action"] == "order"]
    check("add_position_not_reduce_only",
          len(o) == 1 and o[0]["side"] == "BUY" and o[0]["reduce_only"] is False,
          f"产出={o}")

    # ④ DEF-20261031-05：目标 0 的 20U 残仓必须出平仓单（旧实现判 within_deadband）
    plans = executor.plan_orders(
        {"X": 0.0}, equity=eq,
        positions=[{"symbol": "X", "positionAmt": "20", "markPrice": "1.0"}],
        price_of={"X": 1.0}, limits=limits)
    o = [p for p in plans if p["action"] == "order"]
    sk = [p for p in plans if p["action"] == "skip"]
    check("zero_target_ignores_deadband",
          len(o) == 1 and o[0]["side"] == "SELL" and o[0]["reduce_only"] is True,
          f"产出 orders={o} skips={sk}（20 < 死区 {dead:.2f} 也必须平）")

    # ⑤ 反向不得放宽：目标非 0 的小额微调仍须跳过（省手续费）
    plans = executor.plan_orders(
        {"X": 0.00225}, equity=eq, positions=[], price_of={"X": 1.0}, limits=limits)
    o = [p for p in plans if p["action"] == "order"]
    sk = [p for p in plans if p["action"] == "skip"]
    check("nonzero_target_still_uses_deadband",
          not o and len(sk) == 1 and sk[0]["reason"] == "within_deadband",
          f"orders={o} skips={sk}（delta≈{eq * 0.00225:.1f} < 死区 {dead:.2f}）")

    # ⑥ 死区比例可配（DEF-20261031-05 ③：回测 rebalance_tol 要对齐）
    tight = risk.RiskLimits(deadband_ratio=0.0)
    plans = executor.plan_orders(
        {"X": 0.00225}, equity=eq, positions=[], price_of={"X": 1.0}, limits=tight)
    o = [p for p in plans if p["action"] == "order"]
    check("deadband_ratio_configurable", len(o) == 1,
          f"deadband_ratio=0 时同一笔必须下单，产出={plans}")


# ─────────────────────────── execute 层 ───────────────────────────
def _plans_sell(notional: float) -> list[dict]:
    return [{"symbol": "X", "action": "order", "side": "SELL", "notional": notional,
             "reduce_only": True, "exposure_delta": -notional,
             "cur_notional": notional, "tgt_notional": 0.0, "price": 1.0}]


def test_execute_layer() -> None:
    print("\n[execute 减仓夹紧]")
    limits = risk.RiskLimits()
    allowed = frozenset({"X"})

    # ① 外部把仓位从 800 缩到 500 ⇒ 下单量必须夹到 500（旧实现照发 800）
    cli = FakeClient(positions=[{"symbol": "X", "positionAmt": "500", "markPrice": "1.0"}])
    led = FakeLedger()
    res = executor.execute(_plans_sell(800.0), client=cli, ledger=led,
                           limits=limits, utc_date="2026-11-01",
                           allowed_symbols=allowed, round_tag="T1")
    got = [o for o in cli.orders if o["symbol"] == "X"]
    check("reduce_only_clamped_to_live_position",
          len(got) == 1 and Decimal(got[0]["qty"]) == Decimal("500"),
          f"下单={got}")

    # ② 外部已平光（持仓 0）⇒ 必须拒单，不得发出去变开空
    cli = FakeClient(positions=[])
    led = FakeLedger()
    res = executor.execute(_plans_sell(800.0), client=cli, ledger=led,
                           limits=limits, utc_date="2026-11-01",
                           allowed_symbols=allowed, round_tag="T2")
    codes = [r.get("code") for r in res.rejected]
    check("reduce_only_rejected_when_no_position",
          not cli.orders and "NO_POSITION_TO_REDUCE" in codes,
          f"rejected={res.rejected} orders={cli.orders}")

    # ③ 正常减仓（持仓够）⇒ 照发且带 reduceOnly=True
    cli = FakeClient(positions=[{"symbol": "X", "positionAmt": "900", "markPrice": "1.0"}])
    led = FakeLedger()
    res = executor.execute(_plans_sell(800.0), client=cli, ledger=led,
                           limits=limits, utc_date="2026-11-01",
                           allowed_symbols=allowed, round_tag="T3")
    check("normal_reduce_sends_reduce_only",
          len(cli.orders) == 1 and cli.orders[0]["reduce_only"] is True,
          f"下单={cli.orders}")


# ─────────────────────────── 台账历史遗留（DEF-20261031-07 ④） ───────────────────────────
def test_legacy_scan() -> None:
    print("\n[台账历史遗留识别]")
    rows = [
        {"client_order_id": "20261031-MASKUSDT-100000-1", "symbol": "MASKUSDT",
         "side": "BUY", "qty": 3490.0, "reduce_only": True, "status": "FILLED"},
        {"client_order_id": "20261031-MASKUSDT-112500-1", "symbol": "MASKUSDT",
         "side": "SELL", "qty": 75.0, "reduce_only": False, "status": "FILLED"},
        {"client_order_id": "20261031-MASKUSDT-120000-1", "symbol": "MASKUSDT",
         "side": "SELL", "qty": 100.0, "reduce_only": True, "status": "FILLED"},
    ]
    hits = scan_legacy_sells(rows)
    ids = [h["client_order_id"] for h in hits]
    check("legacy_non_reduce_only_sell_flagged",
          ids == ["20261031-MASKUSDT-112500-1"], f"命中={ids}")
    check("legacy_scan_ignores_reduce_only_sells",
          all(h["client_order_id"] != "20261031-MASKUSDT-120000-1" for h in hits),
          f"命中={ids}")

    # 反向：没有 BUY 前缀的 SELL（=真开空）不算"历史遗留"，要单独报
    bare = [{"client_order_id": "SHORT-1", "symbol": "ZZZ", "side": "SELL",
             "qty": 1.0, "reduce_only": False, "status": "FILLED"}]
    check("legacy_scan_ignores_bare_short", scan_legacy_sells(bare) == [],
          f"命中={scan_legacy_sells(bare)}")


def test_freshness() -> None:
    """DEF-20261031-04：目标权重的**来源时刻**必须有下界。"""
    print("\n[目标权重新鲜度 DEF-20261031-04]")
    as_of = datetime(2026, 10, 31, 7, 35, 0)

    # ① 负例（ac ①）：27h55m 前的恐慌腿权重 0.30 必须失效 → 0
    t_old = datetime(2026, 10, 30, 3, 40, 0)
    tg, exp = magic.apply_freshness({"MASKUSDT": 0.30}, {"MASKUSDT": t_old}, as_of=as_of)
    check("stale_weight_zeroed",
          tg.get("MASKUSDT") == 0.0 and "MASKUSDT" in exp,
          f"targets={tg} expired={exp}")
    check("stale_reports_age",
          abs(float(exp["MASKUSDT"]["age_s"]) - (27 * 3600 + 55 * 60)) < 1.0,
          f"age={exp.get('MASKUSDT', {}).get('age_s')}（期望 {27 * 3600 + 55 * 60}）")

    # ② 正例（ac ②）：距今 2 根 bar（600s）内仍必须按该权重执行
    t_new = as_of - timedelta(seconds=600)
    tg, exp = magic.apply_freshness({"X": 0.125}, {"X": t_new}, as_of=as_of)
    check("fresh_weight_kept", tg.get("X") == 0.125 and not exp, f"targets={tg} expired={exp}")

    # ③ fail-closed：拿不到来源时刻 ⇒ 不建仓（0）
    tg, exp = magic.apply_freshness({"Y": 0.5}, {}, as_of=as_of)
    check("no_weight_time_fail_closed", tg.get("Y") == 0.0 and "Y" in exp, f"targets={tg}")

    # ④ 显式平仓（0）不需要新鲜度证据，也不该被记成"过期"
    tg, exp = magic.apply_freshness({"Z": 0.0}, {}, as_of=as_of)
    check("explicit_zero_untouched", tg.get("Z") == 0.0 and not exp, f"targets={tg} expired={exp}")

    # ⑤ 不许关闸：max_age_s ≤ 0 必须抛（非法配置不放宽）
    try:
        magic.apply_freshness({"W": 0.1}, {"W": t_new}, as_of=as_of, max_age_s=0)
        check("cannot_disable_freshness_gate", False, "max_age_s=0 竟然没抛")
    except ValueError:
        check("cannot_disable_freshness_gate", True)

    # ⑥ 缺省窗口必须同时满足：挡住 27h55m（ac①）且不误伤 8h 常态持仓
    check("default_window_between_8h_and_27h55m",
          8 * 3600 < magic.DEFAULT_MAX_WEIGHT_AGE_S < 27 * 3600 + 55 * 60,
          f"缺省={magic.DEFAULT_MAX_WEIGHT_AGE_S}s")
    tg, _ = magic.apply_freshness({"P": 0.3}, {"P": as_of - timedelta(hours=8)}, as_of=as_of)
    check("8h_position_not_wiped", tg.get("P") == 0.3, f"targets={tg}")


def test_limits_reachable() -> None:
    """DEF-20261031-14：限额必须**真的能约束**（不可达的闸 = 假风控）。"""
    print("\n[限额可达性 DEF-20261031-14]")

    # ① 在役档（intraday，2x 杠杆）必须自洽
    lim = risk.RiskLimits.intraday_testnet()
    check("intraday_limits_reachable", lim.validate() == [], f"问题={lim.validate()}")
    # 🔴 2026-11-02 老板令：敞口闸 1.60 → **10**，且 `gross_cap_enforced=False`（显式不拦单）。
    #    判据改成"两个字段一起对"：数值是 10、且明确声明不生效 —— 只查数值会让
    #    "10 配 True" 这种必报错的组合蒙混过关（validate 会因 10>5 判不可达 ⇒ 启动即拒单）。
    check("intraday_gross_set_to_10_and_not_enforced",
          abs(lim.max_gross_ratio - 10.0) < 1e-9 and lim.gross_cap_enforced is False,
          f"max_gross_ratio={lim.max_gross_ratio} gross_cap_enforced={lim.gross_cap_enforced}"
          f"（老板 2026-11-02 令：放到 10 并显式声明不拦）")
    check("conservative_limits_reachable", risk.RiskLimits().validate() == [],
          f"问题={risk.RiskLimits().validate()}")

    # ② 负例：旧配置 3.8 gross × 2.0 杠杆 = 不可达，必须被 validate 抓到
    bad = risk.RiskLimits(max_gross_ratio=3.80, max_leverage=2.0)
    msgs = bad.validate()
    check("unreachable_gross_detected", any("不可达" in m for m in msgs), f"问题={msgs}")

    # ③ 负例：单笔上限超过 gross 上限也不可达
    bad2 = risk.RiskLimits(max_notional=99_999.0, max_gross_ratio=1.6, equity_cap=4_444.0)
    check("unreachable_notional_detected", bad2.validate() != [], f"问题={bad2.validate()}")

    # ④ 端到端：**闸开着时真的能拒单**。intraday 档已显式关闭 ⇒ 这里用一份"开着的"限额，
    #    保证能力没被删掉（关的是这一档的配置，不是这段逻辑）。
    eq = 4_444.0
    lim_on = risk.RiskLimits(equity_cap=eq, max_notional=eq, max_gross_ratio=1.60,
                             max_leverage=5.0, gross_cap_enforced=True)
    st = risk.AccountState(equity=eq, gross_notional=7_000.0, day_start_equity=eq,
                           orders_today=0, allowed_symbols=frozenset({"BTCUSDT"}),
                           margin_used=0.0)   # 2026-11-03：占用闸取 0（本组只验 gross）
    d = risk.evaluate(risk.OrderIntent("BTCUSDT", "BUY", 500.0, leverage=2.0), st, lim_on)
    # 上限 = 4444 × 1.6 = 7110.4；7000 + 500 = 7500 > 上限 ⇒ 必须拒
    check("gross_cap_actually_rejects",
          (d.ok, d.code) == (False, risk.R_GROSS),
          f"ok={d.ok} code={d.code}")

    # ④b 反向：**同一张单在 intraday 档（闸已关）必须放行** —— 这才是老板要的效果
    d_off = risk.evaluate(risk.OrderIntent("BTCUSDT", "BUY", 500.0, leverage=2.0), st, lim)
    check("gross_cap_disabled_passes_same_order", d_off.ok,
          f"ok={d_off.ok} code={d_off.code} reason={d_off.reason}")

    # ⑤ 反向（不许放宽）：上限内的同一张单必须放行
    st2 = risk.AccountState(equity=eq, gross_notional=6_000.0, day_start_equity=eq,
                            orders_today=0, allowed_symbols=frozenset({"BTCUSDT"}),
                            margin_used=0.0)   # 同上：本组只验 gross
    d2 = risk.evaluate(risk.OrderIntent("BTCUSDT", "BUY", 500.0, leverage=2.0), st2, lim)
    check("gross_cap_allows_within", d2.ok, f"ok={d2.ok} code={d2.code} reason={d2.reason}")


def test_magic_single_flight() -> None:
    """DEF-20261031-13 ③：**同一 state 目录并发跑 magic 必须拒跑**（不排队、不照跑）。

    实测事故形态：2026-10-31 15:36:46 有一条 dry 记录出现在 EXEC=on 的 state 里
    ⇒ 容器外 `docker exec … -m live_crypto.magic` 绕过了调度器的 `_guarded()`。
    """
    print("\n[magic 单飞锁 DEF-20261031-13③]")
    import os
    import tempfile

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))   # <repo>/apps
    try:
        from live_core.state_lock import single_flight
    except Exception as e:                                          # noqa: BLE001
        check("magic_single_flight_available", False, f"导入 state_lock 失败：{e}")
        return
    d = tempfile.mkdtemp(prefix="lockprobe_")
    old = os.environ.get("ADATA_STATE_DIR")
    os.environ["ADATA_STATE_DIR"] = d
    try:
        with single_flight(d, key="magic", tag="probe"):
            out = magic.run_round(env="testnet", dry_run=True)
        check("magic_concurrent_round_rejected", out.get("code") == "LOCK_HELD",
              f"code={out.get('code')!r}（锁被占时必须 LOCK_HELD，而不是照跑）")
        check("magic_lock_rejection_is_not_a_failure",
              bool(out.get("ok")) and bool(out.get("skipped")),
              f"ok={out.get('ok')} skipped={out.get('skipped')}")
        # 反向（不许过严）：锁释放后必须能再次抢到，否则 magic 会永久跑不动
        with single_flight(d, key="magic", tag="probe2"):
            check("magic_lock_reacquirable_after_release", True)
    finally:
        if old is None:
            os.environ.pop("ADATA_STATE_DIR", None)
        else:
            os.environ["ADATA_STATE_DIR"] = old


def test_round_log_per_symbol() -> None:
    """DEF-20261031-16 ①：`magic_rounds.jsonl` 必须记 **per-symbol 目标**。

    旧明细只有 `"targets": 40`（标的**计数**）⇒ 任何「该平没平 / 该开没开」类判据都做不出来
    （C4' magic 盲、C7 假红都栽在这里）。
    """
    print("\n[轮日志 per-symbol 目标 DEF-20261031-16①]")
    import json
    import tempfile

    d = Path(tempfile.mkdtemp(prefix="roundlog_"))
    out = {"strategy": "x",
           "targets": {"AUSDT": 0.125, "BUSDT": 0.0, "CUSDT": 1e-12},
           "gross": 0.125, "exec": {},
           "targets_absent": {"symbols": ["DUSDT"]},
           "targets_expired": {"symbols": []},
           "protective_stops": {"enabled": False}}
    magic._append_round_log(d, out, cur_bar_ms=0, exec_on=True, dry_run=False)
    rec = json.loads((d / "magic_rounds.jsonl").read_text(encoding="utf-8").strip())
    check("round_log_has_per_symbol_targets",
          rec.get("targets_full") == {"AUSDT": 0.125}, f"targets_full={rec.get('targets_full')}")
    check("round_log_counts_zero_targets", rec.get("targets_zero") == 2,
          f"targets_zero={rec.get('targets_zero')}（B=0.0 显式平 + C=1e-12 占位）")
    check("round_log_records_absent", rec.get("targets_absent_symbols") == ["DUSDT"],
          f"absent={rec.get('targets_absent_symbols')}")


def test_reconcile_detail_parsable() -> None:
    """DEF-20261101-07 配套：对账明细超 4000 字符时**必须仍是合法 JSON**。

    旧写法 `json.dumps(detail)[:4000]` 直接切字符串 ⇒ 库里存半截 JSON
    （实测 `Unterminated string starting at char 3994`）⇒ 人读不出、判据也读不出
    "到底哪 12 笔成交是孤儿"。对账明细的唯一价值就是可读，切坏了等于没有。
    """
    print("\n[对账明细结构化截断]")
    import json
    import tempfile

    from live_crypto.ledger import Ledger

    big = {"verdict": "ANOMALIES_FOUND", "zero_anomaly": False,
           "by_kind": {"EXTRA_ORDER": 12},
           "checked": {"orders": 21, "trades": 24, "k" * 40: "v" * 400},
           "items": [{"kind": "EXTRA_ORDER", "trade_id": i, "note": "z" * 200}
                     for i in range(40)]}
    assert len(json.dumps(big, ensure_ascii=False)) > 4000, "夹具不够大，测不到截断"
    # 🔴 必须**走写库路径**再读回来 —— 直接测 `_slim_json` 抓不到"退回 [:4000]"的变异
    #    （实测：只测私有函数时，把 record_reconcile 改回切字符串，37 例仍全绿）。
    d = Path(tempfile.mkdtemp(prefix="recon_"))
    led = Ledger(d / "ledger.duckdb")
    led.record_reconcile(zero_anomaly=False, verdict="ANOMALIES_FOUND",
                         n_anomalies=15, detail=big)
    con = led._con()
    try:
        raw = con.execute("SELECT detail FROM reconcile ORDER BY ts DESC LIMIT 1").fetchone()[0]
    finally:
        con.close()
    try:
        parsed, ok_parse = json.loads(raw), True
    except Exception as e:                                    # noqa: BLE001
        parsed, ok_parse = {}, False
        print("   解析失败：", e)
    check("reconcile_detail_stays_valid_json", ok_parse and len(raw) <= 4000,
          f"长度 {len(raw)}")
    check("reconcile_detail_counts_conserved",
          len(parsed.get("items") or [])
          + (parsed.get("_truncated") or {}).get("items", 0) == 40,
          f"items={len(parsed.get('items') or [])} "
          f"trunc={(parsed.get('_truncated') or {}).get('items')}")
    check("reconcile_detail_keeps_verdict",
          parsed.get("verdict") == "ANOMALIES_FOUND" or parsed.get("_truncated") is True,
          f"verdict={parsed.get('verdict')} trunc={parsed.get('_truncated')}")


# ─────────────────── 保证金模式（2026-11-02 P4，缺陷单 20261102-01）───────────────────
def test_margin_mode_enforcement() -> None:
    """实盘必须是**逐仓**（回测按逐仓建模），且**回读为准**、不信设置调用返回值。

    判据（改回去必红）：
    · 交易所回读 `cross` ⇒ 该标的订单**必须拒**（`MARGIN_MODE`），一单都不发；
    · 回读 `isolated` ⇒ 照发；
    · 读不到（新标的无持仓行）但本次设置调用成功 ⇒ 放行（不以"读不到"当全仓）；
    · 每个要下单的标的都必须**调用过** `set_margin_type(..., "ISOLATED")`。
    """
    print("\n[保证金模式 = 逐仓（P4）]")
    limits = risk.RiskLimits()
    allowed = frozenset({"X"})

    # ① 交易所是 cross ⇒ 必须拒单
    cli = FakeClient(positions=[{"symbol": "X", "positionAmt": "900",
                                 "markPrice": "1.0", "marginType": "cross"}])
    led = FakeLedger()
    res = executor.execute(_plans_sell(800.0), client=cli, ledger=led,
                           limits=limits, utc_date="2026-11-01",
                           allowed_symbols=allowed, round_tag="M1")
    codes = [r.get("code") for r in res.rejected]
    check("cross_margin_rejects_order", not cli.orders and "MARGIN_MODE" in codes,
          f"orders={cli.orders} rejected={res.rejected}")
    check("isolated_was_requested", cli.margin_types.get("X") == "ISOLATED",
          f"margin_types={cli.margin_types}")

    # ② 交易所已是 isolated ⇒ 照发
    cli = FakeClient(positions=[{"symbol": "X", "positionAmt": "900",
                                 "markPrice": "1.0", "marginType": "isolated"}])
    led = FakeLedger()
    res = executor.execute(_plans_sell(800.0), client=cli, ledger=led,
                           limits=limits, utc_date="2026-11-01",
                           allowed_symbols=allowed, round_tag="M2")
    check("isolated_allows_order", len(cli.orders) == 1,
          f"orders={cli.orders} rejected={res.rejected}")

    # ③ 读不到（无持仓行）但设置成功 ⇒ 放行（不拿"读不到"当全仓）
    cli = FakeClient(positions=[])
    led = FakeLedger()
    res = executor.execute(_plans_sell(800.0), client=cli, ledger=led,
                           limits=limits, utc_date="2026-11-01",
                           allowed_symbols=allowed, round_tag="M3")
    # 无持仓时减仓单会被夹成 0 → NO_POSITION_TO_REDUCE；关键判据是**没有** MARGIN_MODE
    codes = [r.get("code") for r in res.rejected]
    check("unknown_margin_but_set_ok_not_blocked", "MARGIN_MODE" not in codes,
          f"rejected={res.rejected}")


def main() -> int:
    print("== test_exec_safety（DEF-20261031-04 / -05 / -07 / -13③ / -14 / -16① / 20261102-01）==")
    test_plan_layer()
    test_execute_layer()
    test_margin_mode_enforcement()
    test_legacy_scan()
    test_freshness()
    test_limits_reachable()
    test_magic_single_flight()
    test_round_log_per_symbol()
    test_reconcile_detail_parsable()
    print(f"\n== {PASS} PASS / {FAIL} FAIL ==")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
