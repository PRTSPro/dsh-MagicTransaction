# -*- coding: utf-8 -*-
r"""test_target_semantics.py —— **目标语义 → 差额订单 → 轮级闸门** 的回归（2026-10-27 新建）。

跑法：`%PY% apps\live_crypto\tests\test_target_semantics.py`（rc=0 全绿 / rc=1 有 FAIL）

## 这个文件守的是什么（每条都对应一次实测缺陷，且**改回旧实现必须让它红**）

| id | 缺陷单 | 旧行为（会红） | 新行为（本文件断言） |
|:--|:--|:--|:--|
| A* | DEF-20261027-22 | 持仓不在 targets 里 ⇒ **市价全平**（`plan_orders({}, 3 持仓)` = 3 张 SELL） | 缺席 ⇒ `skip(no_target)`，**0 张 order**；显式 `0.0` 才平 |
| B* | DEF-20261027-21 | 部分减仓走开仓类限额 ⇒ 满仓时**降不了仓** | 净减敞口（`exposure_delta<0`）⇒ **绕过且被受理**，gross 递减 |
| C* | DEF-20261027-17 | 轮初拍一次状态不推进 ⇒ 一轮 N 单**各自合法、合计越界** | `RoundGate` 逐单推进 ⇒ 第 N 单 `GROSS_EXCEEDED` |
| D* | DEF-20261027-20 | `guard_profile` 只有 intraday 一条路径调 | `load_limits_for_trading` 是唯一落点 ⇒ 任何入口都 raise |
| E* | DEF-20261027-22 | `signal=0` 从 targets 里消失（与缺数据不可区分） | `magic.map_targets` ⇒ 显式 `0.0`；数据异常进 `absent` |
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import risk as R                      # noqa: E402
from live_crypto.executor import plan_orders           # noqa: E402
from live_crypto.magic import map_targets              # noqa: E402

FAIL = 0
PASS = 0


def chk(name: str, got, want) -> None:
    global FAIL, PASS
    if got == want:
        PASS += 1
    else:
        FAIL += 1
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")


def close(name: str, got, want, tol: float = 1e-12) -> None:
    """浮点断言（`frac × leverage` 这种不可能逐位相等的场合；判据口径 = ≤tol）。"""
    global FAIL, PASS
    ok = got is not None and want is not None and abs(float(got) - float(want)) <= tol
    if ok:
        PASS += 1
    else:
        FAIL += 1
        print(f"  [FAIL] {name}: got={got!r} want≈{want!r} (tol={tol:g})")


# 🔴 2026-12-07：本文件测的是「轮级闸逐单推进」这套**机制**，不是策略阈值本身。
#    缺省 `max_gross_ratio` 已随在跑策略从 1.0 调到 1.70 ⇒ 这里**显式钉住 1.0**，
#    否则每换一次策略阈值，这套机制用例都要跟着改数（阈值生效读数见
#    `工作区\档2_SEEDING修复与阈值_20261207\证据_02_drop场景判别.txt` §④）。
LIM = R.RiskLimits(max_gross_ratio=1.0)
SYMS = frozenset({"BTCUSDT", "ETHUSDT", "SOLUSDT"})
EQUITY = 10_000.0
#: 三个持仓：6000 + 6000 + 7000 = 19000 名义（≈ 1.9× 权益；consevative 档 gross 上限 = 1.0×）
POS = [{"symbol": "BTCUSDT", "positionAmt": "0.1", "markPrice": "60000"},
       {"symbol": "ETHUSDT", "positionAmt": "2.0", "markPrice": "3000"},
       {"symbol": "SOLUSDT", "positionAmt": "46.6666", "markPrice": "150"}]
PX = {p["symbol"]: float(p["markPrice"]) for p in POS}


def orders(plans):
    return [p for p in plans if p.get("action") == "order"]


def acct(**kw) -> R.AccountState:
    base = dict(equity=EQUITY, gross_notional=0.0, day_start_equity=EQUITY,
                orders_today=0, allowed_symbols=SYMS,
                # 2026-11-03：保证金占用闸的分子**必须显式给**（缺省 None ⇒ fail-closed
                # 拒开仓）。本文件测的是目标语义/敞口，占用取 0 让这道闸透明。
                margin_used=0.0)
    base.update(kw)
    return R.AccountState(**base)


# ─────────────────────── A. 缺席 ≠ 零目标（DEF-20261027-22）───────────────────────
def test_absent_is_not_zero():
    print("=== A 目标缺席 ≠ 零目标：策略异常/缺数据**不许**平仓 ===")
    plans = plan_orders({}, equity=EQUITY, positions=POS, price_of=PX, limits=LIM)
    chk("A1 targets={} + 3 个持仓 ⇒ 0 张 order（旧实现 = 3 张全平）", len(orders(plans)), 0)
    chk("A2 每只持仓各留一条 no_target 证据",
        sorted(p["symbol"] for p in plans if p.get("reason") == "no_target"),
        ["BTCUSDT", "ETHUSDT", "SOLUSDT"])

    # 只有 BTC 有目标 ⇒ ETH/SOL 缺数据 ⇒ 仍然不许动它们
    plans = plan_orders({"BTCUSDT": 0.2}, equity=EQUITY, positions=POS,
                        price_of=PX, limits=LIM)
    chk("A3 只给 BTC 目标 ⇒ 只有 BTC 一张单", [p["symbol"] for p in orders(plans)], ["BTCUSDT"])
    chk("A4 ETH/SOL 走 no_target",
        sorted(p["symbol"] for p in plans if p.get("reason") == "no_target"),
        ["ETHUSDT", "SOLUSDT"])

    # 显式 0.0 = 策略真的说"平掉" ⇒ **必须**能平（否则修成永远不平）
    plans = plan_orders({"BTCUSDT": 0.0}, equity=EQUITY, positions=POS,
                        price_of=PX, limits=LIM)
    one = orders(plans)
    chk("A5 显式 0.0 ⇒ 1 张平仓单", len(one), 1)
    chk("A6 平仓单是 SELL + reduce_only", (one[0]["side"], one[0]["reduce_only"]),
        ("SELL", True))
    chk("A7 平仓单敞口 = −当前名义", one[0]["exposure_delta"], -6000.0)

    # 显式 absent="close" 保留旧语义（只给"确知目标是全集"的调用方用）
    plans = plan_orders({}, equity=EQUITY, positions=POS, price_of=PX, limits=LIM,
                        absent="close")
    chk("A8 absent='close' ⇒ 3 张全平（兼容开关仍可用）", len(orders(plans)), 3)
    try:
        plan_orders({}, equity=EQUITY, positions=POS, price_of=PX, limits=LIM,
                    absent="yolo")
        chk("A9 非法 absent 必须报错", "no-raise", "raise")
    except ValueError:
        chk("A9 非法 absent 必须报错", "raise", "raise")


# ──────────── A10~A12 **差额为 0 不是单**（DEF-20261101-06，2026-11-01）────────────
def test_zero_delta_is_not_an_order():
    """显式 `0.0` 且**本来就没仓** ⇒ 不许产出 `notional=0.0` 的幻影单。

    生产实测（2026-11-01 05:52:39 轮，部署后第一根新 bar）：策略对 40 只里 37 只写显式 `0.0`
    而账户在这 37 只上没仓 ⇒ 旧实现把它们都变成 `action="order"`、`notional=0.0`
    ⇒ 风控按 `INPUT_INVALID 名义额非法 0.0` 全拒（`planned=37 / rejected=36`）。
    后果不止噪声：`planned` 是 **C7/C11 判据的输入**（"本轮想下几单"）——
    被幻影单顶高后，**真正无事可做的稳态轮**会被 C7 判"有信号没落单"（假红），
    而 C11 的"24h 零业务动作"永远判不出来（假绿）。
    """
    print("=== A10~ 差额为 0 ⇒ skip(no_delta)，不是一张 notional=0 的单 ===")
    # 无仓 + 显式 0.0（生产里 37 只都是这个形态）
    plans = plan_orders({"BTCUSDT": 0.0}, equity=EQUITY, positions=[], price_of=PX, limits=LIM)
    chk("A10 无仓 + 显式 0.0 ⇒ 0 张 order（旧实现产出 notional=0.0 的 SELL 幻影单）",
        len(orders(plans)), 0)
    chk("A11 但留一条 no_delta 证据（不是静默丢弃）",
        [p.get("reason") for p in plans if p["symbol"] == "BTCUSDT"], ["no_delta"])
    # 反向：有仓时显式 0.0 **必须**照旧平仓（别把这条修成"永远不平"）
    plans = plan_orders({"BTCUSDT": 0.0}, equity=EQUITY, positions=POS, price_of=PX, limits=LIM)
    one = orders(plans)
    chk("A12 有仓 + 显式 0.0 ⇒ 仍然 1 张平仓单（死区/零差额都不许挡平仓）",
        (len(one), one[0]["side"] if one else None), (1, "SELL"))


# ─────────────────────── B. 敞口带符号（DEF-20261027-21）───────────────────────
def test_signed_exposure():
    print("=== B 敞口按方向推进：部分减仓不该被当开仓拒 ===")
    plans = plan_orders({"BTCUSDT": 0.2}, equity=EQUITY, positions=POS,
                        price_of=PX, limits=LIM)
    p = orders(plans)[0]
    chk("B1 0.6→0.2 是 SELL", p["side"], "SELL")
    # 🔴 2026-11-01 改（DEF-20261031-07）：本条原期望是 `False`（"部分减仓不带 reduceOnly"），
    #    那正是缺陷本身 —— 部分减仓产出普通 SELL，仓位若在"计划→下单"之间被外部缩小
    #    （另一引擎 / 手动平仓 / 部分成交）就会**反手开空**（纯多头系统里最坏形态）。
    #    生产实证 `20261031-MASKUSDT-112500-1 SELL 75.0 reduce_only=False`。
    #    ⚠️ 与 B3 的分工：`exposure_delta` 是"敞口方向"（风控判据，不变），
    #    `reduce_only` 只是**交易所下单标志** —— 两者不再绑在一起。
    chk("B2 部分减仓**带** reduce_only（2026-11-01 起；旧期望 False 已废）",
        p["reduce_only"], True)
    chk("B3 但敞口变化是负的（−4000）", p["exposure_delta"], -6000.0 + 2000.0)

    plans = plan_orders({"BTCUSDT": 0.9}, equity=EQUITY, positions=POS,
                        price_of=PX, limits=LIM)
    p = orders(plans)[0]
    chk("B4 加仓 ⇒ BUY 且敞口为正", (p["side"], p["exposure_delta"]), ("BUY", 3000.0))

    # risk 侧纵深防御：即使调用方忘了传 exposure_delta，`SELL` 也按"减敞口"算
    # （本仓三颗引擎都是多头语义）。旧实现是 `+notional` ⇒ 满仓时同一笔必被 GROSS 拒。
    d_fb = R.evaluate(R.OrderIntent("BTCUSDT", "SELL", 4000.0, reduce_only=False),
                      acct(gross_notional=EQUITY), LIM)
    chk("B5 忘传 exposure_delta 的 SELL 仍按减敞口放行（纵深防御）",
        (d_fb.ok, d_fb.code), (True, "OK"))
    d_new = R.evaluate(R.OrderIntent("BTCUSDT", "SELL", 4000.0,
                                     exposure_delta=-4000.0),
                       acct(gross_notional=EQUITY), LIM)
    chk("B6 新口径（带符号敞口）同一笔必须放行", (d_new.ok, d_new.code), (True, "OK"))


# ─────────────────────── C. 轮级闸随单推进（DEF-20261027-17）───────────────────────
def test_round_gate():
    print("=== C 轮级闸：一轮 N 单必须逐单推进（旧实现各判各的）===")
    # 手写"旧实现"：同一个 AccountState 反复 evaluate ⇒ 全过
    # 单笔 1000（< conservative 档 max_notional 2000），起始敞口 8000，上限 1.0×权益=10000
    st = acct(gross_notional=8000.0)
    n_old = sum(1 for _ in range(3)
                if R.evaluate(R.OrderIntent("BTCUSDT", "BUY", 1000.0), st, LIM).ok)
    chk("C1 旧实现（状态不推进）三张 1000 的单**全过**（合计 11000 > 10000）", n_old, 3)

    gate = R.RoundGate(limits=LIM, state=acct(gross_notional=8000.0))
    codes = [gate.consider(R.OrderIntent("BTCUSDT", "BUY", 1000.0)).code for _ in range(3)]
    chk("C2 新实现：第 1、2 张过，第 3 张 GROSS_EXCEEDED",
        codes, ["OK", "OK", R.R_GROSS])
    chk("C3 被拒的没占额度（gross 停在 10000）", gate.state.gross_notional, EQUITY)
    chk("C4 受理 2 单 ⇒ orders_today=2", gate.state.orders_today, 2)

    # 减仓让 gross **递减**，且不占开仓额度
    gate = R.RoundGate(limits=LIM, state=acct(gross_notional=EQUITY))
    d = gate.consider(R.OrderIntent("BTCUSDT", "SELL", 4000.0, exposure_delta=-4000.0))
    chk("C5 满仓部分减仓必须受理", (d.ok, d.code), (True, "OK"))
    chk("C6 受理后 gross 递减到 6000", gate.state.gross_notional, 6000.0)

    # 敞口不会变负
    gate = R.RoundGate(limits=LIM, state=acct(gross_notional=1000.0))
    gate.consider(R.OrderIntent("BTCUSDT", "SELL", 5000.0, exposure_delta=-5000.0))
    chk("C7 敞口下限 0（不许负数）", gate.state.gross_notional, 0.0)

    # 减仓单仍然绕过笔数闸（铁律 2：只停开仓、不锁止损）
    gate = R.RoundGate(limits=LIM, state=acct(orders_today=999))
    d = gate.consider(R.OrderIntent("BTCUSDT", "SELL", 100.0, exposure_delta=-100.0))
    chk("C8 笔数打满时减仓仍可下", (d.ok, d.code), (True, "OK"))


# ─────────────────────── D. testnet-only 守卫三入口统一（DEF-20261027-20）───────────
def test_guard_profile_single_source():
    print("=== D 风控档守卫：唯一落点，任何入口都 raise ===")
    try:
        R.load_limits_for_trading("live", "intraday")
        chk("D1 intraday 档 + live ⇒ raise", "no-raise", "raise")
    except RuntimeError:
        chk("D1 intraday 档 + live ⇒ raise", "raise", "raise")

    lim = R.load_limits_for_trading("testnet", "intraday")
    # 🔴 2026-11-01 改（DEF-20261031-14）：gross 上限从 3.80 降到 **1.60**。
    #    理由：3.80 配 `max_leverage=2.0` 时**数学上不可达**（保证金×杠杆就 2.0 倍权益），
    #    ⇒ R_GROSS 永远拦不到单，真实约束落到交易所 -2019（记 failed 不计 rejected），
    #    "风控拦住了多少单"长期为 0。1.60 = 在跑策略 `crypto_magic_r1_b` 满配 1.55 + 余量。
    #    `max_leverage` 不动（5.0 是这一档的杠杆上限，labor 由 validate() 保证不越界）。
    # 🔴 2026-11-02 老板令：敞口闸 1.60 → 10 且显式不拦（`gross_cap_enforced=False`）。
    #    10 > 杠杆 5 ⇒ 数学不可达；不再让 validate() 因此判红（否则启动即拒单）。
    chk("D2 intraday 档 + testnet ⇒ 放行，敞口放到 10 且声明不拦",
        (lim.max_leverage, lim.max_gross_ratio, lim.gross_cap_enforced), (5.0, 10.0, False))

    lim = R.load_limits_for_trading("live", "conservative")
    chk("D3 conservative 档 + live ⇒ 放行（保守档不受限）",
        lim.max_leverage, R.RiskLimits().max_leverage)

    try:
        R.load_limits_for_trading("testnet", "yolo")
        chk("D4 未知档必须 raise", "no-raise", "raise")
    except RuntimeError:
        chk("D4 未知档必须 raise", "raise", "raise")

    # 只读盘点路径仍能读配置（不该被守卫误伤）
    chk("D5 from_env 仍然可直接读（观测路径不受影响）",
        R.RiskLimits.from_env(profile="intraday").max_leverage, 5.0)


# ─────────────────────── E. 策略信号 → 目标的翻译（DEF-20261027-22 上游）───────────
def test_map_targets():
    print("=== E map_targets：signal=0 / 有信号 / 数据异常 三分 ===")
    rows = [
        ("BTCUSDT", 1, 0.45),      # 有信号、有权重 ⇒ 目标 0.45
        ("ETHUSDT", 0, None),      # 信号 0 ⇒ **显式平仓**
        ("SOLUSDT", None, None),   # 信号 NULL ⇒ 数据异常
        ("XRPUSDT", 1, None),      # 有信号但回溯不到权重 ⇒ 数据异常
        ("DOGEUSDT", 1, 0.0),      # 权重恰好 0 ⇒ 视作零目标
    ]
    t, a = map_targets(rows)
    chk("E1 有信号 ⇒ 权重", t.get("BTCUSDT"), 0.45)
    chk("E2 signal=0 ⇒ 显式 0.0（要平仓）", ("ETHUSDT" in t and t["ETHUSDT"]), 0.0)
    chk("E3 signal=None ⇒ absent 不是 0", "SOLUSDT" in t, False)
    chk("E4 有信号无权重 ⇒ absent 不是 0", "XRPUSDT" in t, False)
    chk("E5 权重 0 ⇒ 零目标", t.get("DOGEUSDT"), 0.0)
    chk("E6 absent 名单", a, ["SOLUSDT", "XRPUSDT"])


# ─────────────────────── F. cid 跨轮唯一（DEF-20261027-23）───────────────────────
class _FakeClient:
    """最小 fake：够 `execute()` 走完一遍，不联网。"""

    def __init__(self, equity: float = 10_000.0) -> None:
        self.placed: list[dict] = []
        self.equity = float(equity)
        self._next_id = 1000
        self.margin_types: dict[str, str] = {}   # 2026-11-02 P4

    def account(self):
        return {"totalMarginBalance": str(self.equity), "totalWalletBalance": str(self.equity),
                "availableBalance": str(self.equity), "totalUnrealizedProfit": "0"}

    def position_risk(self, symbol=None):
        return []

    def set_leverage(self, symbol, lev):
        return {"leverage": lev}

    def set_margin_type(self, symbol, margin_type):
        """2026-11-02 P4：executor 逐标的设 ISOLATED（假交易所照做并留记录）。"""
        self.margin_types[symbol] = str(margin_type).upper()
        return {"symbol": symbol, "marginType": str(margin_type).upper()}

    def symbol_info(self, symbol):
        return {"symbol": symbol,
                "filters": [{"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
                            {"filterType": "MIN_NOTIONAL", "notional": "50"}]}

    def place_order(self, **kw):
        self._next_id += 1
        self.placed.append(kw)

        class _R:
            def to_dict(self_inner):
                return {"order": {"orderId": self._next_id, "status": "FILLED"}}

        return _R()


def test_cid_unique_across_rounds():
    print("=== F cid 跨轮唯一：同日多轮不许压成一行（DEF-20261027-23）===")
    import tempfile

    from live_crypto.executor import execute
    from live_crypto.ledger import Ledger

    today = time.strftime("%Y%m%d")           # 用当天，避免"随日期腐烂"的假红
    plan = [{"symbol": "BTCUSDT", "action": "order", "side": "BUY", "notional": 1000.0,
             "reduce_only": False, "exposure_delta": 1000.0, "price": 60000.0}]
    with tempfile.TemporaryDirectory() as d:
        led = Ledger(Path(d) / "ledger.duckdb")
        led.snapshot_account(equity=10000.0, wallet=10000.0, available=10000.0,
                             unrealized=0.0, margin_used=0.0, positions=[])
        cli = _FakeClient()
        r1 = execute(plan, client=cli, ledger=led, limits=LIM, utc_date=today,
                     allowed_symbols=SYMS, round_tag="100000")
        r2 = execute(plan, client=cli, ledger=led, limits=LIM, utc_date=today,
                     allowed_symbols=SYMS, round_tag="100500")
        cids = [p["cid"] for p in (r1.placed + r2.placed)]
        chk("F1 两轮各下一单", len(cids), 2)
        chk("F2 两个 cid 不同（旧实现会同名）", len(set(cids)), 2)
        chk("F3 台账真的两行", led.orders_today(today), 2)
        chk("F4 cid 带轮次标识", "100500" in cids[1], True)

        # 同一轮重复执行 ⇒ 撞 cid ⇒ 必须当**失败**处理，且不再发单
        r3 = execute(plan, client=cli, ledger=led, limits=LIM, utc_date=today,
                     allowed_symbols=SYMS, round_tag="100500")
        chk("F5 撞 cid 不许静默跳过", [f.get("code") for f in r3.failed], ["DUPLICATE_CID"])
        chk("F6 撞 cid 的单不下发", len(r3.placed), 0)
        chk("F7 台账仍是两行（没被覆盖成一行）", led.orders_today(today), 2)


def test_round_gate_via_execute():
    print("=== C9 端到端：`execute()` 一串 intent，第 N 单被 GROSS_EXCEEDED（DEF-20261027-17 验收原文）===")
    import tempfile

    from live_crypto.executor import execute
    from live_crypto.ledger import Ledger

    today = time.strftime("%Y%m%d")
    # 权益 10000、上限 1.0× ⇒ cap 10000；三张 4000 的单：1 过 2 过 3 拒
    plans = [{"symbol": s, "action": "order", "side": "BUY", "notional": 4000.0,
              "reduce_only": False, "exposure_delta": 4000.0, "price": 1.0}
             for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT")]
    with tempfile.TemporaryDirectory() as d:
        led = Ledger(Path(d) / "ledger.duckdb")
        led.snapshot_account(equity=10000.0, wallet=10000.0, available=10000.0,
                             unrealized=0.0, margin_used=0.0, positions=[])
        cli = _FakeClient()
        cli.symbol_info = lambda sym: {"symbol": sym, "filters": [
            {"filterType": "LOT_SIZE", "stepSize": "1", "minQty": "1"},
            {"filterType": "MIN_NOTIONAL", "notional": "1"}]}
        # 单笔上限抬到 5000 只是为了让"总敞口闸"成为先触发的那条（缺省 2000 会先撞 NOTIONAL）；
        # `max_gross_ratio=1.0` 同样**显式钉住**（2026-12-07：缺省已随策略调到 1.70）
        _lim = R.RiskLimits(max_notional=5000.0, max_gross_ratio=1.0)
        r = execute(plans, client=cli, ledger=led, limits=_lim, utc_date=today,
                    allowed_symbols=SYMS, round_tag="120000")
        chk("C9 前两单下出去", len(r.placed), 2)
        chk("C9 第三单被风控拒（不是下单失败）",
            [x.get("code") for x in r.rejected], [R.R_GROSS])
        chk("C9 当日笔数=2（轮内真的累加）", led.orders_today(today), 2)


def test_equity_basis_end_to_end():
    """DEF-20261031-02 端到端：`execute()` 的日亏基准与下单基数必须同源。

    事故形态（服务器实测）：真实权益 5000、`ADATA_RISK_EQUITY_CAP=4444`、日初权益 5000。
    旧实现把 sizing 后的 4444 当权益、与未截断的 5000 相减 ⇒ 假亏 11.12% ⇒ 每张开仓单被拒。
    本用例走**与生产同一条路径**（fake 交易所 + 临时台账），改回旧实现必红。
    """
    print("=== H 日亏两侧同源（DEF-20261031-02）：execute() 端到端 ===")
    import tempfile

    from live_crypto.executor import execute
    from live_crypto.ledger import Ledger

    today = time.strftime("%Y%m%d")
    lim = R.RiskLimits(equity_cap=4_444.0, max_notional=4_444.0, max_gross_ratio=3.8,
                       max_leverage=2.0, daily_loss_halt=0.05)
    plan = [{"symbol": "OGNUSDT", "action": "order", "side": "BUY", "notional": 555.5,
             "reduce_only": False, "exposure_delta": 555.5, "price": 0.5}]
    syms = frozenset({"OGNUSDT"})

    def _run(cli, d):
        led = Ledger(Path(d) / "ledger.duckdb")
        # 日初权益 = 台账当天首条（真实值 5000，**不截断**）—— 生产里由引擎每轮写心跳
        led.snapshot_account(equity=5000.0, wallet=5000.0, available=5000.0,
                             unrealized=0.0, margin_used=0.0, positions=[])
        return execute(plan, client=cli, ledger=led, limits=lim, utc_date=today,
                       allowed_symbols=syms, round_tag="000000"), led

    with tempfile.TemporaryDirectory() as d:                     # 正例：未亏损
        r, _ = _run(_FakeClient(equity=5000.0), d)
        chk("H1 真实 5000 / cap 4444 / 日初 5000 ⇒ 拒单为空（旧口径必 DAILY_LOSS_HALT）",
            [x.get("code") for x in r.rejected], [])
        chk("H2 单真的下出去了", len(r.placed), 1)

    with tempfile.TemporaryDirectory() as d:                     # 负例：真亏 6%
        cli = _FakeClient(equity=4700.0)
        r, _ = _run(cli, d)
        chk("H3 真亏 6%（4700 vs 日初 5000）⇒ 仍被 DAILY_LOSS 拒",
            [x.get("code") for x in r.rejected], [R.R_DAILY_LOSS])
        chk("H4 真亏时一单不发", len(r.placed), 0)
        chk("H5 拒单原因进摘要（code 计数，不必再翻台账）",
            r.summary().get("rejected_codes"), {R.R_DAILY_LOSS: 1})


def test_three_entries_refuse_live_intraday_profile():
    """DEF-20261027-20 验收原文：daily / intraday / magic **三条入口**都必须 raise。

    这是防"守卫只挂在 1/3 条路径上"的**唯一**硬判据 —— 单测 `guard_profile` 纯函数抓不到它
    （删掉 `intraday.py:535` 那行调用，纯函数测试照样全绿）。
    三条入口都在**建客户端/联网之前**拿限额，所以这里不会真的连出去。
    """
    print("=== G 三条引擎入口：intraday 档 + live ⇒ 必须全部 raise ===")
    import os
    import tempfile

    from live_crypto import intraday as I
    from live_crypto import magic as M
    from live_crypto import tick as T

    old = {k: os.environ.get(k) for k in
           ("ADATA_RISK_PROFILE", "BINANCE_ENV", "ADATA_STATE_DIR")}
    try:
        os.environ["ADATA_RISK_PROFILE"] = "intraday"
        os.environ["BINANCE_ENV"] = "live"
        with tempfile.TemporaryDirectory() as d:
            os.environ["ADATA_STATE_DIR"] = d
            for name, fn in (
                    ("tick.run_tick", lambda: T.run_tick(env="live", dry_run=True)),
                    ("magic.run_round", lambda: M.run_round(env="live", dry_run=True)),
                    ("intraday.run_round", lambda: I.run_round(env="live", dry_run=True))):
                try:
                    fn()
                    chk(f"G {name} 必须 raise", "no-raise", "raise")
                except RuntimeError:
                    chk(f"G {name} 必须 raise", "raise", "raise")
                except Exception as e:            # noqa: BLE001
                    chk(f"G {name} 必须 raise（实际 {type(e).__name__}）", "other", "raise")
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# ─────────────── G. **尺寸口径**：frac 必须乘杠杆（DEF-20261102-10，2026-11-04）──────────────
# 背景：magicr5（frac 语义）的决策表里 `weight` 列**永远存在但全是占位 1e-6**，
# 旧实现按"列在不在"挑列 ⇒ 挑中 weight ⇒ `|weight|>1e-4` 一行都没有 ⇒ 全部 absent
# ⇒ **实盘一单都不开且全绿**。本组钉住：按"有没有真实值"挑列 + frac 必须乘杠杆 +
# 两列都没真值 ⇒ fail-closed（不许静默给全 0）。
#
# 🔴 这里喂的是**合成决策表**（自己写 parquet），所以离线、确定、不依赖任何回测产物。


def _write_decisions(p: Path, rows: list[dict], *, with_frac: bool = True) -> str:
    """写一份最小 `decisions` parquet（列名与 `run_to_parquet` 的输出同名）。"""
    import pandas as pd                                   # noqa: PLC0415

    cols = ["ts_code", "time", "signal", "frac", "weight", "leverage"]
    df = pd.DataFrame([{c: r.get(c) for c in cols} for r in rows])
    if not with_frac:
        df = df.drop(columns=["frac"])
    df["time"] = pd.to_datetime(df["time"])
    df.to_parquet(str(p), index=False)
    return str(p)


def test_sizing_basis_frac_def20261102_10() -> None:
    import tempfile                                     # noqa: PLC0415

    from live_crypto import magic as M                  # noqa: PLC0415

    print("=== G frac 尺寸语义（DEF-20261102-10）：挑列 / 乘杠杆 / fail-closed ===")
    tmp = Path(tempfile.mkdtemp(prefix="frac_sizing_"))
    T0 = "2026-10-30 19:45:00"
    T1 = "2026-10-30 20:00:00"

    # ① frac 语义（magicr5 形态）：开仓行 frac 有值、weight=1e-6 占位；平仓行 frac=NULL
    pq = _write_decisions(tmp / "frac_strategy.parquet", [
        {"ts_code": "BTCUSDT", "time": T0, "signal": 1, "frac": 0.0618485,
         "weight": 0.000001, "leverage": 3.0},
        {"ts_code": "BTCUSDT", "time": T1, "signal": 1, "frac": 0.0618485,
         "weight": 0.000001, "leverage": 3.0},     # 持续态：最新那根仍 signal=1
        {"ts_code": "ETHUSDT", "time": T1, "signal": 0, "frac": None,
         "weight": 0.000001, "leverage": 3.0},     # 明确平仓
    ])
    r = M.targets_from_decisions(pq)
    nz = {s: w for s, w in r["targets"].items() if abs(w) > 1e-9}
    chk("G1 frac 策略：口径标 frac_x_lev", r["sizing"], M.SIZING_FRAC_X_LEV)
    chk("G2 frac 策略：有非零目标（旧实现=0 个 ⇒ 会红）", len(nz), 1)
    chk("G3 w == frac×leverage（逐位）", r["targets"].get("BTCUSDT"), 0.0618485 * 3.0)
    chk("G4 乘了杠杆（≠ 原 frac；不乘 1x 就红）", r["targets"].get("BTCUSDT") != 0.0618485, True)
    chk("G5 gross = Σ|w|", r["gross"], round(0.0618485 * 3.0, 6))
    chk("G6 signal=0 ⇒ 显式 0.0（平仓语义没变）",
        ("ETHUSDT" in r["targets"] and r["targets"]["ETHUSDT"]), 0.0)
    chk("G7 无 absent（旧实现里 BTC 会进 absent ⇒ 会红）", r["absent"], [])

    # ② 旧契约（r1_b 形态）：只有 weight 列、且是真值 ⇒ 用 weight、**不乘杠杆**
    pq2 = _write_decisions(tmp / "weight_strategy.parquet", [
        {"ts_code": "BTCUSDT", "time": T0, "signal": 1, "frac": None,
         "weight": 0.45, "leverage": 5.0},
        {"ts_code": "BTCUSDT", "time": T1, "signal": 1, "frac": None,
         "weight": 0.000001, "leverage": 5.0},
    ], with_frac=False)
    r2 = M.targets_from_decisions(pq2)
    chk("G8 weight 策略：口径标 weight", r2["sizing"], M.SIZING_WEIGHT)
    chk("G9 weight 策略：值原样（**不乘杠杆**，乘了就是 2.25）",
        r2["targets"].get("BTCUSDT"), 0.45)

    # ③ 两列都没有真实值 ⇒ **fail-closed 抛错**（不是静默产出全 0）
    pq3 = _write_decisions(tmp / "all_placeholder.parquet", [
        {"ts_code": "BTCUSDT", "time": T1, "signal": 1, "frac": 0.0000001,
         "weight": 0.000001, "leverage": 3.0},
    ])
    try:
        M.targets_from_decisions(pq3)
        chk("G10 两列都无真值 ⇒ 必须抛", "no-raise", "raise")
    except M.SizingUnavailable as e:
        chk("G10 两列都无真值 ⇒ 必须抛", "raise", "raise")
        chk("G11 报错里带计数（可诊断）", "weight_real=0" in str(e), True)

    # ④ frac 有值但 leverage 缺失/非法 ⇒ 也 fail-closed（**不许静默按 1x 把名义算小**）
    pq4 = _write_decisions(tmp / "frac_no_lev.parquet", [
        {"ts_code": "BTCUSDT", "time": T1, "signal": 1, "frac": 0.06,
         "weight": 0.000001, "leverage": None},
    ])
    try:
        M.targets_from_decisions(pq4)
        chk("G12 frac 缺 leverage ⇒ 必须抛", "no-raise", "raise")
    except M.SizingUnavailable as e:
        chk("G12 frac 缺 leverage ⇒ 必须抛", "raise", "raise")
        chk("G13 报错点名标的", str(e).startswith("BTCUSDT"), True)

    # ④b leverage = 0（读到了但不可用）⇒ 同样必须抛（否则 w 恒 0 = 静默不开仓）
    pq4b = _write_decisions(tmp / "frac_zero_lev.parquet", [
        {"ts_code": "BTCUSDT", "time": T1, "signal": 1, "frac": 0.06,
         "weight": 0.000001, "leverage": 0.0},
    ])
    try:
        M.targets_from_decisions(pq4b)
        chk("G13b leverage=0 ⇒ 必须抛（否则 w 恒 0）", "no-raise", "raise")
    except M.SizingUnavailable:
        chk("G13b leverage=0 ⇒ 必须抛（否则 w 恒 0）", "raise", "raise")

    # ⑤ 两列都有真值 ⇒ 以 frac 为准（Lead 2026-11-04 规则），并给出 note
    pq5 = _write_decisions(tmp / "both_real.parquet", [
        {"ts_code": "BTCUSDT", "time": T0, "signal": 1, "frac": 0.10,
         "weight": 0.10, "leverage": 3.0},
        {"ts_code": "BTCUSDT", "time": T1, "signal": 1, "frac": 0.10,
         "weight": 0.10, "leverage": 3.0},
    ])
    r5 = M.targets_from_decisions(pq5)
    chk("G14 两列都有真值 ⇒ 取 frac", r5["sizing"], M.SIZING_FRAC_X_LEV)
    close("G15 ⇒ w = 0.10×3（不是 0.10）", r5["targets"].get("BTCUSDT"), 0.30)
    chk("G16 note 非空（要能看见这次选了哪列）", bool(r5["size_basis"]["note"]), True)

    # ⑥ 占位阈值边界：|v| 恰好 1e-4 ⇒ 不算真实值（严格大于）
    pq6 = _write_decisions(tmp / "placeholder_edge.parquet", [
        {"ts_code": "BTCUSDT", "time": T1, "signal": 1, "frac": 1e-4,
         "weight": 0.000001, "leverage": 3.0},
    ])
    try:
        M.targets_from_decisions(pq6)
        chk("G17 |frac|=1e-4（等于阈值）⇒ 仍算占位 ⇒ 抛", "no-raise", "raise")
    except M.SizingUnavailable:
        chk("G17 |frac|=1e-4（等于阈值）⇒ 仍算占位 ⇒ 抛", "raise", "raise")


def main() -> int:
    test_absent_is_not_zero()
    test_zero_delta_is_not_an_order()
    test_signed_exposure()
    test_round_gate()
    test_round_gate_via_execute()
    test_guard_profile_single_source()
    test_three_entries_refuse_live_intraday_profile()
    test_map_targets()
    test_sizing_basis_frac_def20261102_10()
    test_cid_unique_across_rounds()
    test_equity_basis_end_to_end()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
