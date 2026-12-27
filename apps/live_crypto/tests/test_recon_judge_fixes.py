# -*- coding: utf-8 -*-
r"""test_recon_judge_fixes.py —— 对账**判据口径**的两处修正回归（2026-11-04，DEF-20261103-22）。

跑法：`%PY% apps\live_crypto\tests\test_recon_judge_fixes.py`

## 这张单钉的「判据口径」

| # | 修的是什么 | 变红方式（把哪行改回去） |
|:--|:--|:--|
| ① | **float 累加残差**（`2153.2000000000003` vs `"2153.2"`）不该判持仓不一致 | 把 `_dec()` 的 float 量化删掉（回到 `Decimal(str(v))`）⇒ F1/F5 红 |

⚠️ **另有一条「看起来该放宽、其实不许放宽」的**（写在这里防止后人再改错）：
「交易所有成交、本地 `orders` 没有下单意向」包括**引擎外下单**（手工点单 / 别的工具）——
那正是"有人绕过引擎动了账户"，**必须判红**（`test_recon_truth.py` B2/B5 的既有意图）。
2026-11-04 曾按"无 `clientOrderId` 就豁免"改过，被 B2/B5 打回并**撤回**（F6 就是这条的反向钉子）。

## 为什么 ① 是「判据错」而不是「放水」

**去表示噪声，不是抬阈值**：交易所最小 stepSize 量级 ≥1e-8、真实持仓差最小 1e-6 级，
`1e-12` 只吃 double 的表示误差。**反证在 F2/F3**：真实差异（1e-3 / 1e-10 价格）照旧判红。
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import reconcile as rc         # noqa: E402

PASS = FAIL = 0


def ok(name: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def kinds(rep) -> list[str]:
    return [a.kind for a in rep.anomalies]


# ── 两侧基准（本地是**独立推导**口径：snake_case 键 + equity_basis=ledger）
ACC = {
    "totalWalletBalance": "5000.00",
    "totalMarginBalance": "5100.00",
    "availableBalance": "4000.00",
    # R1（2026-12-27）：available 自洽断言夹具（wallet 5000 − isolated 1000 = available 4000 = cross）
    "totalCrossWalletBalance": "4000.00",
    "positions": [{"symbol": "CRVUSDT", "positionAmt": "-2153.2",
                   "isolatedWallet": "1000.00"}],
    "updateTime": 1_793_000_000_000,
}
LOCAL_EQ = {
    "total_wallet_balance": "5000.00",
    "total_margin_balance": "5100.00",
    "available_balance": "4000.00",
    "equity_basis": "ledger",
    "as_of_ms": 1_793_000_000_000,
}
#: 真实台账里 CRVUSDT 的持仓量（float 累加出来带 3e-13 残差）
QTY_RESIDUE = 2153.2 + 3e-13      # == 2153.2000000000003


def pos(sym: str, qty, px="0.2685", side="BOTH") -> dict:
    return {"symbol": sym, "position_side": side, "qty": qty, "entry_price": px}


print("=== ① float 累加残差：不该判持仓不一致（正向）===")
rep = rc.reconcile(
    {"orders": [], "trades": [], "positions": [pos("CRVUSDT", QTY_RESIDUE)], "equity": LOCAL_EQ},
    {"orders": [], "trades": [], "positions": [pos("CRVUSDT", "2153.2")], "account": ACC},
    env="testnet")
ok("F1 float 残差 2153.2000000000003 vs 2153.2 ⇒ 不判 POSITION_MISMATCH",
   rc.KIND_POSITION_MISMATCH not in kinds(rep),
   f"anomalies={[(a.kind, a.key, a.local, a.exchange, a.delta) for a in rep.anomalies]}")

print("=== ① 反证：真实差异照旧判红 ===")
rep = rc.reconcile(
    {"orders": [], "trades": [], "positions": [pos("CRVUSDT", 2153.2)], "equity": LOCAL_EQ},
    {"orders": [], "trades": [], "positions": [pos("CRVUSDT", "2153.201")], "account": ACC},
    env="testnet")
ok("F2 差 1e-3（真实差异）⇒ 仍判 POSITION_MISMATCH",
   rc.KIND_POSITION_MISMATCH in kinds(rep), f"anomalies={kinds(rep)}")

rep = rc.reconcile(
    {"orders": [], "trades": [], "positions": [pos("CRVUSDT", 2153.2, px=0.2685)], "equity": LOCAL_EQ},
    {"orders": [], "trades": [], "positions": [pos("CRVUSDT", "2153.2", px="0.2685000001")],
     "account": ACC}, env="testnet")
ok("F3 开仓均价差 1e-10 ⇒ 仍判（entryPrice）不一致",
   any(a.key.endswith("/entryPrice") for a in rep.anomalies), f"anomalies={kinds(rep)}")

print("=== ① 高精度价格不能被「去噪声」误伤（自造 bug 的反向钉子）===")
#: 实测真实值（CRVUSDT 的 entryPrice，13 位小数）。曾用"保留 12 位小数"的量化 ⇒ 被截成
#: 0.260839268549 ⇒ 反而新造出 entryPrice delta=-4E-13（2026-11-04 复算时抓到）。
PX13 = 0.2608392685494
rep = rc.reconcile(
    {"orders": [], "trades": [],
     "positions": [{"symbol": "CRVUSDT", "positionAmt": QTY_RESIDUE, "entryPrice": PX13}],
     "equity": LOCAL_EQ},
    {"orders": [], "trades": [],
     "positions": [{"symbol": "CRVUSDT", "positionAmt": "2153.2", "entryPrice": "0.2608392685494"}],
     "account": ACC},
    env="testnet")
ok("F3b 13 位小数价格 float vs 字符串 ⇒ 不得判 entryPrice 不一致",
   not any(a.key.endswith("/entryPrice") for a in rep.anomalies),
   f"anomalies={[(a.kind, a.key, a.delta) for a in rep.anomalies]}")

print("=== ① 旧实现为什么会红（自证残差是真的）===")
old = Decimal(str(QTY_RESIDUE))
ok("F4 旧写法 Decimal(str(2153.2+3e-13)) != Decimal('2153.2') ⇒ 旧实现必红",
   old != Decimal("2153.2"), f"{old!r}")
ok("F5 新写法（float 量化 12 位）== Decimal('2153.2')",
   rc._dec(QTY_RESIDUE) == Decimal("2153.2"), f"{rc._dec(QTY_RESIDUE)!r}")
ok("F5b NaN/inf 按缺字段处理（不再造 Decimal('NaN')）",
   (rc._dec(float("nan")), rc._dec(float("inf")), rc._dec(float("-inf"))) == (None, None, None))

print("=== ② 引擎外下单（成交无 clientOrderId）→ **仍然判红**（有意为之，别改宽）===")
#: 真实场景：**本地 `fills` 里有这笔**（sync_fills 从 userTrades 落表），
#: 交易所也有 ⇒ ②「逐笔成交」那步会配对成功，走到「成交反查下单意向」这一步才暴露
#: `orders` 缺行。夹具必须复刻这个形态。—— 实测台账里就有这一笔：
#: CRVUSDT SELL 1945.7 @0.2685 · 2026-11-02T17:45:26 · oid 325000506 · 无 cid。
EXT_TRADE = {"trade_id": 80661670, "orderId": 325000506, "symbol": "CRVUSDT", "side": "SELL",
             "qty": "1945.7", "price": "0.2685", "commission": "0.20896818",
             "realizedPnl": "-32.35446497", "time": 1_793_641_526_095}   # 无 clientOrderId
LOCAL_FILL = {"trade_id": 80661670, "exch_order_id": 325000506, "symbol": "CRVUSDT",
              "side": "SELL", "qty": 1945.7, "price": 0.2685,
              "realized_pnl": -32.35446497, "fee": 0.20896818}            # 台账里的成交行
rep = rc.reconcile(
    {"orders": [], "trades": [LOCAL_FILL], "positions": [], "equity": LOCAL_EQ},
    {"orders": [], "trades": [EXT_TRADE], "positions": [], "account": ACC},
    env="testnet", require_positions=False)
ok("F6 无 cid 的交易所成交（引擎外下单）⇒ **判 EXTRA_ORDER**（有人绕过引擎动了账户，必须红）",
   rc.KIND_EXTRA_ORDER in kinds(rep), f"anomalies={[(a.kind, a.key) for a in rep.anomalies]}")
ok("F6a key 点名是哪一笔 orderId",
   any(a.key == "trade-without-order:oid:325000506" for a in rep.anomalies),
   [a.key for a in rep.anomalies])
ok("F6b 且 checked.orders_orphan_trades 记数 = 1",
   rep.checked.get("orders_orphan_trades") == 1, f"checked={rep.checked}")

ENGINE_TRADE = dict(EXT_TRADE, orderId=325000686, clientOrderId="20261102-CRVUSDT-174000-1")
LOCAL_FILL2 = dict(LOCAL_FILL, exch_order_id=325000686)
rep = rc.reconcile(
    {"orders": [], "trades": [LOCAL_FILL2], "positions": [], "equity": LOCAL_EQ},
    {"orders": [], "trades": [ENGINE_TRADE], "positions": [], "account": ACC},
    env="testnet", require_positions=False)
ok("F7 带 cid 的成交缺 orders 行 ⇒ 同样判 EXTRA_ORDER（台账丢行）",
   rc.KIND_EXTRA_ORDER in kinds(rep), f"anomalies={[(a.kind, a.key) for a in rep.anomalies]}")

print("=== ③ 不误伤：正常对账仍是 ZERO_ANOMALY ===")
rep = rc.reconcile(
    {"orders": [{"clientOrderId": "c1", "exch_order_id": 1, "symbol": "BTCUSDT", "side": "BUY",
                 "qty": 0.001, "price": 100.0, "status": "FILLED"}],
     "trades": [], "positions": [pos("CRVUSDT", QTY_RESIDUE)], "equity": LOCAL_EQ},
    {"orders": [], "trades": [], "positions": [pos("CRVUSDT", "2153.2")], "account": ACC},
    env="testnet")
ok("F8 正常两侧 ⇒ ZERO_ANOMALY", rep.zero_anomaly,
   f"anomalies={[(a.kind, a.key, a.local, a.exchange) for a in rep.anomalies]}")

print("=== ④ 权益容差（2026-11-04 老板批 A：equity_abs 0.01 → 0.20，available 单独 20）===")
#
# 真实残差（2026-11-04 实测，本地推导 vs 交易所）：
#   wallet +0.162461 / margin +0.162443 / available +0.344690
# 前两条是「本地 fills 的 realized+手续费」与交易所 income 的小差（已知、无法在不改口径的前提下消掉），
# 第三条多出来的 0.18 是**交易所自己**的 `availableBalance` 与另两个字段不自洽（见 reconcile.Tolerances）。


def eq3(wallet: float, margin: float, avail: float) -> dict:
    return {"total_wallet_balance": f"{wallet:.8f}",
            "total_margin_balance": f"{margin:.8f}",
            "available_balance": f"{avail:.8f}"}


#: 交易所真值（2026-11-04 07:51 那一轮的快照）
EX3 = eq3(5160.28786237, 5167.70645458, 4882.99536431)
ACC3 = {"totalWalletBalance": "5160.28786237", "totalMarginBalance": "5167.70645458",
        "availableBalance": "4882.99536431",
        # R1：可用 = wallet − Σ isolatedWallet（5160.28786237 − 277.29249806 = 4882.99536431）
        "totalCrossWalletBalance": "4882.99536431",
        "positions": [{"symbol": "STXUSDT", "positionAmt": "-2292",
                       "isolatedWallet": "277.29249806"}]}

rep = rc.reconcile(
    {"orders": [], "trades": [], "positions": [], "equity": eq3(5160.45032363, 5167.86889713,
                                                               4883.34005428)},
    {"orders": [], "trades": [], "positions": [], "account": ACC3},
    env="testnet", require_positions=False)
ok("T1 真实残差（+0.162/+0.162/+0.345）⇒ **不再判红**（旧 0.01 会三条全红）",
   rc.KIND_EQUITY_MISMATCH not in kinds(rep),
   f"anomalies={[(a.kind, a.key, a.delta) for a in rep.anomalies]}")
ok("T1a 但差值仍记进 checked（可见，便于标定噪声）",
   "equity_delta.total_wallet_balance" in rep.checked, f"checked={rep.checked}")

#: 用**旧**容差复核同一组数 ⇒ 必须判红（证明这次改动确实是"0.01 会误红"，不是掩盖问题）
old = rc.Tolerances(equity_abs=rc.Decimal("0.01"), available_abs=rc.Decimal("0.01"))
rep_old = rc.reconcile(
    {"orders": [], "trades": [], "positions": [], "equity": eq3(5160.45032363, 5167.86889713,
                                                               4883.34005428)},
    {"orders": [], "trades": [], "positions": [], "account": ACC3},
    env="testnet", require_positions=False, tolerances=old)
# R1（2026-12-27）：available 已退出本地↔交易所比对，旧容差下只剩 wallet/margin 两条红
ok("T1b 同一组数在旧容差 0.01 下 ⇒ wallet/margin 两条红（证明改动必要，不是掩盖）",
   {a.key for a in rep_old.anomalies if a.kind == rc.KIND_EQUITY_MISMATCH}
   == {"total_wallet_balance", "total_margin_balance"},
   f"anomalies={[(a.kind, a.key, a.delta) for a in rep_old.anomalies]}")

print("=== ⑤ 仍然抓得住真实错误：漏一笔成交（CRVUSDT 那笔 32.35 USDT）===")
#
# 台账里**少记**一笔已实现 −32.35446497 的平仓成交 ⇒ 本地 wallet 会比交易所**多** 32.35
# （本地的 realized 少了负项）。这是最典型的"账错了但金额不大"的形态，容差必须抓住。
MISS = 32.35446497
rep = rc.reconcile(
    {"orders": [], "trades": [], "positions": [],
     "equity": eq3(5160.45032363 - MISS, 5167.86889713 - MISS, 4883.34005428 - MISS)},
    {"orders": [], "trades": [], "positions": [], "account": ACC3},
    env="testnet", require_positions=False)
eq_anom = [a for a in rep.anomalies if a.kind == rc.KIND_EQUITY_MISMATCH]
ok("T2 漏一笔 32.35 的成交 ⇒ wallet/margin 两条严比判红（R1：available 不再本地比）",
   len(eq_anom) == 2 and {a.key for a in eq_anom} == {"total_wallet_balance", "total_margin_balance"},
   f"anomalies={[(a.kind, a.key, a.delta) for a in rep.anomalies]}")
ok("T2a 且 delta 点名真实差额（≈ −32.35；差 0.16 是既有的 fills-vs-income 残差）",
   all(abs(abs(float(a.delta)) - MISS) < 0.5 for a in eq_anom), f"{[a.delta for a in eq_anom]}")

#: 更小的真实错误也要抓得住：5 USDT（远小于 available 的 20，但 wallet/margin 必须红）
SMALL = 5.0
rep = rc.reconcile(
    {"orders": [], "trades": [], "positions": [],
     "equity": eq3(5160.45032363 - SMALL, 5167.86889713 - SMALL, 4883.34005428 - SMALL)},
    {"orders": [], "trades": [], "positions": [], "account": ACC3},
    env="testnet", require_positions=False)
bad_keys = {a.key for a in rep.anomalies if a.kind == rc.KIND_EQUITY_MISMATCH}
ok("T3 差 5 USDT ⇒ wallet/margin 判红（0.2 抓得住 5 美元级错）",
   {"total_wallet_balance", "total_margin_balance"} <= bad_keys, f"red={bad_keys}")

print("=== ⑥ R1（2026-12-27）：available 不再拿本地全仓式比；改交易所侧自洽断言 ===")
# 本地 available 与交易所差 15/25：R1 下**不比**（逐仓下本地推不出来）⇒ 不判红
for _d in (15.0, 25.0):
    rep = rc.reconcile(
        {"orders": [], "trades": [], "positions": [],
         "equity": eq3(5160.45032363, 5167.86889713, 4883.34005428 - _d)},
        {"orders": [], "trades": [], "positions": [], "account": ACC3},
        env="testnet", require_positions=False)
    ok(f"T4 R1: 本地 available 差 {_d:g} 不再判红（wallet/margin 一致、交易所自洽）",
       rc.KIND_EQUITY_MISMATCH not in kinds(rep),
       f"anomalies={[(a.kind, a.key, a.delta) for a in rep.anomalies]}")
# 交易所侧自洽断言失败（available 对不上 cross / wallet − Σ isolated）⇒ 必须判红
_bad = dict(ACC3, availableBalance="4857.99536431")   # −25 vs cross
rep = rc.reconcile(
    {"orders": [], "trades": [], "positions": [],
     "equity": eq3(5160.45032363, 5167.86889713, 4882.99536431)},
    {"orders": [], "trades": [], "positions": [], "account": _bad},
    env="testnet", require_positions=False)
ok("T5 交易所自洽断言失败（available −25 vs cross/wallet−Σiso）⇒ 判红 key=available_balance",
   "available_balance" in {a.key for a in rep.anomalies
                           if a.kind == rc.KIND_EQUITY_MISMATCH},
   f"anomalies={[(a.kind, a.key, a.delta) for a in rep.anomalies]}")
ok("T5a 异常 note 写明清 R1 自洽断言与容差（0.20，不是 20）",
   any("自洽断言" in (a.note or "") and "0.20" in (a.note or "") for a in rep.anomalies),
   [a.note for a in rep.anomalies])
ok("T5b available_abs 容差保持 20.0（未改大）",
   rc.Tolerances().available_abs == Decimal("20.0"), str(rc.Tolerances()))

print(f"=== {PASS} PASS / {FAIL} FAIL ===")
sys.exit(1 if FAIL else 0)
