# -*- coding: utf-8 -*-
r"""test_recon_truth.py —— 对账**真的是对账**吗（DEF-20261031-06 的回归）。

跑法：`%PY% apps\live_crypto\tests\test_recon_truth.py`

## 这张单钉的四件事（= 缺陷单 acceptance 四条）

| # | 判据 | 变红方式（把哪行改回去） |
|:--|:--|:--|
| ① | 交易所 account 权益篡改 −50% ⇒ **判红** | 删掉 `reconcile()` 里的 `equity_basis == EXCHANGE_COPY` 判红块 ⇒ A2/A3 红 |
| ② | 交易所有一笔已成交 MARKET 单、本地 `orders` 缺失 ⇒ **判红** | 删掉「成交反查下单意向」块 ⇒ B2/B3 红 |
| ③ | 正常对账仍 `ZERO_ANOMALY`（10-24 那 27 条历史红不得被误判） | 把来源判定改成"只要两侧相等就判红" ⇒ A1 红 |
| ④ | `checked.orders/trades` 长期为 0 ⇒ **判红**（防判据自证空转） | `ReconcileReport.vacuous` 恒 False ⇒ D1/D2 红 |

## 为什么 ① 必须用「来源」判而不是「数值」判

旧实现里调用方把**同一个** `account` 字典同时塞进 `local["equity"]` 与
`exchange["account"]`（`intraday.py` / `tick.py` 的旧写法）。篡改交易所权益时两侧一起变
⇒ **逐字段比对恒等** ⇒ 任何"比数值"的判据都抓不到。所以判据必须是
「**本地权益是不是交易所读数的副本**」（结构判据），而不是"两个数是否相等"（数值判据）。
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import account as A            # noqa: E402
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


def eq(name: str, got: object, want: object) -> None:
    ok(name, got == want, f"got={got!r} want={want!r}")


# ---------------------------------------------------------------- 合成两侧

#: 交易所 `/fapi/v2/account` 的**原始响应**（camelCase）—— 生产调用方当年就是把它当本地权益传的
ACC = {
    "totalWalletBalance": "10000.00",
    "totalMarginBalance": "10050.00",
    "availableBalance": "8550.00",
    # R1（2026-12-27）：交易所 available 自洽断言需要的三个字段
    "totalCrossWalletBalance": "8550.00",
    "positions": [{"symbol": "BTCUSDT", "positionAmt": "0.05",
                   "isolatedWallet": "1450.00"}],
    "totalUnrealizedProfit": "50.00",
    "totalPositionInitialMargin": "1500.00",
    "updateTime": 1_792_732_600_000,
}


def exchange_side(acc: dict | None = None) -> dict:
    return {
        "orders": [],
        "trades": [{"id": 7001, "orderId": 9001, "symbol": "BTCUSDT", "side": "BUY",
                    "qty": "0.05", "price": "110000", "commission": "5.5"}],
        "positions": [{"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "0.05",
                       "entryPrice": "110000", "markPrice": "110100"}],
        "account": dict(acc or ACC),
    }


def local_side(acc: dict | None = None, *, basis: str | None = None) -> dict:
    """本地台账侧。`acc` 非 None ⇒ 模拟**旧调用方**：把交易所 account 当本地权益。"""
    out = {
        "orders": [{"client_order_id": "AD-1-9001", "exchange_order_id": 9001,
                    "symbol": "BTCUSDT", "side": "BUY", "type": "MARKET",
                    "status": "FILLED", "qty": "0.05", "price": "110000"}],
        "trades": [{"trade_id": 7001, "exchange_order_id": 9001, "symbol": "BTCUSDT",
                    "side": "BUY", "qty": "0.05", "price": "110000", "commission": "5.5"}],
        "positions": [{"symbol": "BTCUSDT", "position_side": "BOTH", "qty": "0.05",
                       "entry_price": "110000"}],
    }
    if acc is not None:
        out["equity"] = dict(acc)                     # ← 旧写法：交易所读数当本地真值
    else:
        # 本地**推导**权益（`account.local_equity_snapshot`）：钱包 = 初始 + 已实现 − 手续费
        out["equity"] = A.local_equity_snapshot(
            wallet=10000.0, unrealized=50.0, available=8550.0, margin_used=1500.0,
            as_of_ms=1_792_732_600_000)
        if basis:
            out["equity"]["equity_basis"] = basis
    return out


def kinds(rep) -> list[str]:
    return [a.kind for a in rep.anomalies]


# ---------------------------------------------------------------- A 权益维度

def t_equity() -> None:
    print("\n== A 权益维度：两侧必须独立（自比自 = 假绿）==")

    # A1 回归：两侧独立且数值一致 ⇒ ZERO_ANOMALY（③ 不许把正常对账判红）
    rep = rc.reconcile(local_side(), exchange_side())
    eq("A1 本地推导权益 vs 交易所读数一致 ⇒ ZERO_ANOMALY", rep.verdict, "ZERO_ANOMALY")
    eq("A1 权益来源标记为 ledger", rep.equity_basis, rc.EQUITY_BASIS_LEDGER)

    # A2 负例①：交易所权益篡改 −50%，旧调用方把**同一份** account 传给两侧（最真实的形态）
    tampered = dict(ACC, totalWalletBalance="5000.00", totalMarginBalance="5025.00",
                    availableBalance="4275.00")
    rep2 = rc.reconcile(local_side(tampered), exchange_side(tampered))
    eq("A2 交易所权益 −50% 且本地是副本 ⇒ 必须判红", rep2.verdict, "ANOMALIES_FOUND")
    ok("A2 命中 EQUITY_MISMATCH", rc.KIND_EQUITY_MISMATCH in kinds(rep2), kinds(rep2))
    eq("A2 来源标记为 exchange_copy", rep2.equity_basis, rc.EQUITY_BASIS_EXCHANGE_COPY)
    ok("A2 note 说清是『自比自』", any("副本" in (a.note or "") for a in rep2.anomalies),
       [a.note for a in rep2.anomalies])

    # A3 负例①的严格形态：**同一个对象**（`is`）—— 数值完全相等，但物理上不可能独立
    shared = dict(ACC)
    rep3 = rc.reconcile({"equity": shared}, {"account": shared})
    eq("A3 两侧同一个 account 对象 ⇒ 判红（数值相等也不行）", rep3.verdict, "ANOMALIES_FOUND")

    # A4 显式声明来源也必须自洽：声明 exchange_copy 就判红（不给"声明一下就能变绿"的后门）
    rep4 = rc.reconcile(local_side(basis=rc.EQUITY_BASIS_EXCHANGE_COPY), exchange_side())
    eq("A4 显式标 exchange_copy ⇒ 判红", rep4.verdict, "ANOMALIES_FOUND")

    # A5 变红点：本地推导权益与交易所差 100 USDT ⇒ 数值判据照旧命中（来源独立时不留死角）
    bad = A.local_equity_snapshot(wallet=9900.0, unrealized=50.0, available=8450.0,
                                  margin_used=1500.0)
    rep5 = rc.reconcile({**local_side(), "equity": bad}, exchange_side())
    eq("A5 独立来源 + 数值不符 ⇒ 判红", rep5.verdict, "ANOMALIES_FOUND")
    ok("A5 命中的是 wallet/equity 字段级差异",
       any(a.key in ("total_wallet_balance", "total_margin_balance") for a in rep5.anomalies),
       [(a.key, a.local, a.exchange) for a in rep5.anomalies])


# ---------------------------------------------------------------- B 订单维度

def t_orders() -> None:
    print("\n== B 订单维度：MARKET 单不会进 openOrders（旧口径恒 0 命中）==")

    # B1 回归：一笔 FILLED MARKET 单两侧都有 ⇒ 零异常，且 checked["orders"] 不再是 0
    rep = rc.reconcile(local_side(), exchange_side())
    eq("B1 已成交单两侧一致 ⇒ ZERO_ANOMALY", rep.verdict, "ZERO_ANOMALY")
    ok("B1 checked['orders'] > 0（订单维度真的比过了）",
       int(rep.checked.get("orders") or 0) > 0, rep.checked)

    # B2 负例②：交易所有一笔已成交 MARKET 单，本地 orders 里**没有下单意向**
    #     （成交已同步 ⇒ ② 成交维度不会报，这正是旧口径漏掉的那一格）
    l = local_side()
    l["orders"] = []
    rep2 = rc.reconcile(l, exchange_side())
    eq("B2 有成交无下单意向 ⇒ 判红", rep2.verdict, "ANOMALIES_FOUND")
    ok("B2 命中 EXTRA_ORDER", rc.KIND_EXTRA_ORDER in kinds(rep2), kinds(rep2))
    ok("B2 key 指出是哪笔 orderId",
       any("trade-without-order:oid:9001" == a.key for a in rep2.anomalies),
       [a.key for a in rep2.anomalies])

    # B3 负例②的"完全没记"形态（成交也没有）：仍判红（由成交维度兜住，不许两处都漏）
    l3 = local_side()
    l3["orders"], l3["trades"] = [], []
    rep3 = rc.reconcile(l3, exchange_side())
    eq("B3 订单+成交全缺 ⇒ 判红", rep3.verdict, "ANOMALIES_FOUND")

    # B4 同一条事实只报一次（不许既 trades 维度报、又 orders 维度报 ⇒ 假红加倍）
    eq("B4 一条事实一条差异（不重复计）", len(rep3.anomalies), 1)

    # B5 手工下单（cid/orderId 都不认识）⇒ 判红，且能从报告里看到交易所那笔
    e5 = exchange_side()
    e5["trades"] = [{"id": 7002, "orderId": 9002, "symbol": "ETHUSDT", "side": "SELL",
                     "qty": "1", "price": "4000"}]
    rep5 = rc.reconcile({"orders": [], "trades": [], "positions": [],
                         "equity": local_side()["equity"]},
                        {**e5, "positions": [{"symbol": "ETHUSDT", "positionAmt": "-1",
                                              "entryPrice": "4000"}]})
    ok("B5 手工单被认出（EXTRA_ORDER）", rc.KIND_EXTRA_ORDER in kinds(rep5), kinds(rep5))


# ---------------------------------------------------------------- C 历史不误判

def t_history_no_false_red() -> None:
    print("\n== C 10-24 那 27 条历史红不得被误判（窗口外的旧账不参与）==")
    # 10-24 的病因是"本地全历史 vs 交易所 2 天窗" ⇒ 窗口内的记录必须一致才算绿。
    # 这里只用窗口内一致的数据构造：两层判据（来源 + 成交反查）都不许把它们打成红。
    l, e = local_side(), exchange_side()
    for i in range(27):                      # 27 笔窗口内成交，逐笔两侧对齐
        tid, oid = 7100 + i, 9100 + i
        l["trades"].append({"trade_id": tid, "exchange_order_id": oid, "symbol": "BTCUSDT",
                            "side": "BUY", "qty": "0.01", "price": "110000"})
        l["orders"].append({"client_order_id": f"AD-{i}", "exchange_order_id": oid,
                            "symbol": "BTCUSDT", "side": "BUY", "type": "MARKET",
                            "status": "FILLED", "qty": "0.01", "price": "110000"})
        e["trades"].append({"id": tid, "orderId": oid, "symbol": "BTCUSDT", "side": "BUY",
                            "qty": "0.01", "price": "110000"})
    rep = rc.reconcile(l, e)
    eq("C1 窗口内 28 笔全对齐 ⇒ ZERO_ANOMALY", rep.verdict, "ZERO_ANOMALY")
    ok("C1 核对条数覆盖到 28 笔成交", int(rep.checked.get("trades") or 0) >= 56, rep.checked)


# ---------------------------------------------------------------- D 空转自证

def t_vacuous() -> None:
    print("\n== D 判据自证：orders/trades 都没比到 ⇒ 不许当『账对得上』 ==")
    rep = rc.reconcile({"orders": [], "trades": [], "positions": [],
                        "equity": local_side()["equity"]},
                       {"orders": [], "trades": [], "positions": [], "account": dict(ACC)},
                       require_positions=False)
    eq("D1 空输入 ⇒ zero_anomaly=True（数值上确实没差异）", rep.verdict, "ZERO_ANOMALY")
    ok("D1 但 vacuous=True（判据自己承认『什么都没比』）", rep.vacuous is True, rep.checked)
    ok("D1 to_dict 暴露 vacuous", rep.to_dict().get("vacuous") is True, rep.to_dict().keys())

    rep2 = rc.reconcile(local_side(), exchange_side())
    ok("D2 有东西可比 ⇒ vacuous=False", rep2.vacuous is False, rep2.checked)

    ok("D3 checked 里 orders_open/orders_filled 分项可见",
       {"orders_open", "orders_filled"} <= set(rep2.checked), rep2.checked)


def t_ledger_column_names() -> None:
    """台账**真实列名**必须被对账认出来（DEF-20261101-07 的真根因）。

    `ledger.recent_orders()` / `fills_since()` 返回的键是 DDL 里的 **`exch_order_id`**，
    而 `norm_order`/`norm_trade` 只认 `exchange_order_id`/`orderId`/`order_id` ⇒
    取出来恒 None ⇒ `l_order_oids` 空集 ⇒ **每一笔成交都被判「交易所有、本地无下单意向」**。

    实测后果：生产上 12 笔 EXTRA_ORDER 全是引擎自己下的单，而缺陷单 07 据此
    推出"台账上线前的手工成交"——**被这个 bug 误导**。

    ⚠️ 夹具必须用**台账列名**（`exch_order_id`）；旧夹具用规范名 `exchange_order_id`
    ⇒ 测试永远绿、生产永远红（这正是它一直没被发现的原因）。
    """
    local = {
        "orders": [{"client_order_id": "AD-1-9001", "exch_order_id": 9001,
                    "symbol": "BTCUSDT", "side": "BUY", "status": "FILLED",
                    "qty": 0.05, "price": 110000.0}],
        "trades": [{"trade_id": 7001, "exch_order_id": 9001, "client_order_id": "AD-1-9001",
                    "symbol": "BTCUSDT", "side": "BUY", "qty": 0.05, "price": 110000.0,
                    "fee": 5.5}],
        "positions": [{"symbol": "BTCUSDT", "position_side": "BOTH", "qty": 0.05,
                       "entry_price": 110000.0}],
        "equity": {"wallet_balance": 10000.0, "unrealized_profit": 50.0,
                   "available_balance": 8550.0, "margin_used": 1500.0,
                   "equity_basis": "ledger"},
    }
    rep = rc.reconcile(local, exchange_side())
    kinds_ = kinds(rep)
    extra = [k for k in kinds_ if k == "EXTRA_ORDER"]
    ok("recon 认台账列名 exch_order_id（否则每笔成交都判孤儿）", not extra,
           f"EXTRA_ORDER {len(extra)} 条：{[a.key for a in rep.anomalies if a.kind == 'EXTRA_ORDER'][:3]}")


def t_accepted_gaps() -> None:
    """C3 按 key 分拣「已登记缺口」—— **只豁免登记过的 key**（DEF-20261101-07，老板选 C）。

    五态必须这样（漏一个就等于放宽判据）：
      ① 全登记 ⇒ 绿 ② 只登记一部分 ⇒ 红（未登记的点名）
      ③ 复核日过期 ⇒ 红 ④ 状态 open ⇒ 红 ⑤ 账本文件缺失 ⇒ 红（fail-closed）
    """
    import json
    import tempfile
    from pathlib import Path

    from live_crypto import selfcheck as S

    keys = ("total_wallet_balance", "total_margin_balance", "available_balance")
    anoms = [{"kind": "EQUITY_MISMATCH", "key": k} for k in keys]

    def run(gaps):
        d = Path(tempfile.mkdtemp(prefix="c3gap_"))
        (d / "reconcile.json").write_text(json.dumps({
            "zero_anomaly": False, "verdict": "ANOMALIES_FOUND", "n_anomalies": len(anoms),
            "ts": "2099-01-01T00:00:00", "anomalies": anoms}), encoding="utf-8")
        if gaps is not None:
            (d / "accepted_gaps.json").write_text(json.dumps({"items": gaps}), encoding="utf-8")
        r = S.check(d)
        return [c for c in r["checks"] if c["id"] == "C3"][0]["ok"]

    acc = [{"键": k, "状态": "accepted", "复核日": "2099-12-31"} for k in keys]
    ok("C3 已登记缺口 ⇒ 绿", run(acc))
    ok("C3 部分登记 ⇒ 红（未登记的点名）", not run(acc[:2]))
    ok("C3 复核日过期 ⇒ 红",
       not run([{"键": k, "状态": "accepted", "复核日": "2020-01-01"} for k in keys]))
    ok("C3 状态 open ⇒ 红",
       not run([{"键": k, "状态": "open", "复核日": "2099-12-31"} for k in keys]))
    ok("C3 账本缺失 ⇒ 红（fail-closed）", not run(None))


def main() -> int:
    print("== DEF-20261031-06：对账不能是假绿 ==")
    t_equity()
    t_orders()
    t_history_no_false_red()
    t_vacuous()
    t_ledger_column_names()
    t_accepted_gaps()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
