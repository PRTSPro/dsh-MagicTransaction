# -*- coding: utf-8 -*-
r"""executor.py —— 加密实盘的**执行层**：目标权重 → 风控 → 下单 → 台账。

## 职责边界（别把它写成策略）

| 归这里 | 不归这里 |
|:--|:--|
| 目标权重 → 差额 → 订单 | 怎么算目标权重（策略的事，`live_crypto/tick.py` 决定来源） |
| 每笔过 `risk.evaluate` 闸门 | 风控规则本身（`risk.py`，纯函数，30 例自测） |
| 下单 / 撤单 / 幂等 / 台账 | 交易所协议（`binance_um.py`，149 例自测） |
| 失败隔离（一笔失败不拖垮整轮） | 对账（`reconcile.py`，纯函数） |

## 五条硬口径（每条都有实测依据，别改）

1. **只做 MARKET + reduceOnly**：日频调仓不需要挂单排队；`reduceOnly` 保证平仓单绝不会
   反手开新仓（币安在单向持仓下会拒多余减仓量，`-2022`）。
2. **cid 由我们给**：`<UTC日期>-<symbol>-<序号>`（≤36 字符，合法字符集），
   **不用它当长期幂等键** —— 官方只保证"未结束订单内唯一"（2026-10-23 查证）。
   真正的幂等靠 `place_order` 内部"先回查再决定"。
3. **数量必须量化到 `stepSize`**、名义额必须 ≥ `MIN_NOTIONAL`（testnet 实测 50 USDT）；
   不满足就**不发单**（发出去也是 `-4164`，白烧拒单额度）。
4. **每笔都先判风控**：拒了就写 `risk_events` 进台账，**不静默跳过**。
5. **失败隔离**：单个标的失败只记 `verdict`，继续下一个 —— 一轮里一半仓位建上比全军覆没强。

## 本版**刻意不做**（诚实登记，别当成已实现）

* 部分成交跟踪 / 挂单撤改（只下 MARKET，瞬间成交或立即拒）；
* 反向开仓（先平后开分两笔，由调用方给两条权重）；
* HEDGE 双向持仓（只支持单向 `positionSide=BOTH`）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from . import risk as risk_mod


@dataclass
class ExecResult:
    """一轮执行的结果（进台账 + 报告）。"""

    placed: list[dict] = field(default_factory=list)      # 成功下的单
    rejected: list[dict] = field(default_factory=list)    # 风控/过滤器拒掉的
    failed: list[dict] = field(default_factory=list)      # 下单异常
    skipped: list[dict] = field(default_factory=list)     # 无需动作（已在目标附近）
    lev_errors: list[str] = field(default_factory=list)   # 杠杆设置失败（D3；不静默吞）
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.failed

    def summary(self) -> dict:
        d = {"placed": len(self.placed), "rejected": len(self.rejected),
             "failed": len(self.failed), "skipped": len(self.skipped),
             "seconds": round(self.seconds, 2)}
        if self.lev_errors:
            d["lev_errors"] = len(self.lev_errors)
        return d


def _dec(x: Any) -> Decimal | None:
    try:
        return Decimal(str(x))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _filters(symbol_info: dict) -> dict[str, dict]:
    """把 `exchangeInfo.filters` 归一成 `{filterType: 该过滤器}`。

    🔴 2026-10-23 实测踩过：币安给的 `filters` 是**列表**
    `[{"filterType":"PRICE_FILTER",...},{"filterType":"LOT_SIZE",...},...]`，
    当 dict 用会 `AttributeError: 'list' object has no attribute 'get'`。
    """
    raw = (symbol_info or {}).get("filters") or []
    if isinstance(raw, dict):
        return raw
    return {f.get("filterType"): f for f in raw if isinstance(f, dict)}


def quantize_qty(qty: Decimal, symbol_info: dict) -> Decimal | None:
    """把数量量化到 `stepSize`；≤0 或不可量化 ⇒ None（**不许瞎发**）。"""
    filt = _filters(symbol_info)
    lot = filt.get("LOT_SIZE") or filt.get("MARKET_LOT_SIZE") or {}
    step = _dec(lot.get("stepSize") or filt.get("stepSize") or "0.001")
    if not step or step <= 0:
        return None
    try:
        n = (qty / step).to_integral_value(rounding="ROUND_DOWN")
    except (InvalidOperation, TypeError):
        return None
    out = n * step
    mn = _dec(lot.get("minQty") or "0")
    if out <= 0 or (mn is not None and out < mn):
        return None
    return out


def min_notional(symbol_info: dict) -> Decimal:
    """该合约的最小名义额（缺省 50 USDT，testnet/live 实测都是 50）。"""
    filt = _filters(symbol_info)
    for k in ("MIN_NOTIONAL", "NOTIONAL", "minNotional"):
        if k in filt:
            v = filt[k]
            return _dec(v.get("notional") or v.get("minNotional")
                        if isinstance(v, dict) else v) or Decimal("50")
    return Decimal("50")


def build_client_order_id(utc_date: str, symbol: str, seq: int) -> str:
    """`<YYYYMMDD>-<SYMBOL>-<seq>`（≤36 字符、只含 `[A-Za-z0-9_-]`，符合官方规则）。"""
    return f"{utc_date}-{symbol}-{seq}"


def plan_orders(targets: dict[str, float], *, equity: float,
                positions: list[dict], price_of: dict[str, float],
                limits: risk_mod.RiskLimits) -> list[dict]:
    """目标权重 → 差额订单清单（**纯函数**，不发单、不读盘）。

    `targets`：{symbol: 目标权重}（正=多，0=平掉）。
    `positions`：币安 `positionRisk` 的行（要 `symbol`/`positionAmt`/`markPrice`）。
    差额口径：目标名义 = equity × weight；差额 = 目标名义 − 当前名义（`positionAmt × markPrice`）。
    """
    cur = {p["symbol"]: p for p in positions or []}
    out: list[dict] = []
    for sym in sorted(set(targets) | {s for s in cur if abs(float(cur[s].get("positionAmt") or 0)) > 0}):
        w = float(targets.get(sym, 0.0))
        pos = cur.get(sym) or {}
        amt = float(pos.get("positionAmt") or 0.0)
        px = float(price_of.get(sym) or pos.get("markPrice") or 0.0)
        if px <= 0:
            out.append({"symbol": sym, "action": "skip", "reason": "no_price"})
            continue
        cur_notional = amt * px
        tgt_notional = equity * w
        delta = tgt_notional - cur_notional
        # 死区：差额小于权益的 0.5% 不动（避免频繁微调烧手续费）
        if abs(delta) < equity * 0.005:
            out.append({"symbol": sym, "action": "skip", "reason": "within_deadband",
                        "delta": round(delta, 2)})
            continue
        side = "BUY" if delta > 0 else "SELL"
        reduce_only = (delta < 0 and cur_notional > 0 and tgt_notional <= 0)
        out.append({"symbol": sym, "action": "order", "side": side,
                    "notional": abs(delta), "reduce_only": reduce_only,
                    "cur_notional": round(cur_notional, 2),
                    "tgt_notional": round(tgt_notional, 2), "price": px})
    return out


def execute(plans: list[dict], *, client, ledger, limits: risk_mod.RiskLimits,
            utc_date: str, dry_run: bool = False,
            allowed_symbols: frozenset[str] | None = None) -> ExecResult:
    """按计划下单。**逐笔隔离**：一笔失败不影响其它。

    🔴 `allowed_symbols` 必须由调用方按**流动性**算出来（`tick.top_liquid_symbols`）。
    ⚠️ 曾经把它写成"= 本次计划里的标的"——那让白名单检查形同虚设（自证自），
    2026-10-23 自查发现并改掉。传 None 时**全部拒绝**（fail-closed），不是全部放行。
    """
    t0 = time.time()
    res = ExecResult()
    seq = 0

    # 账户状态（风控输入）：权益/总敞口/日初权益/当日笔数
    acct = client.account()
    equity = float(acct.get("totalMarginBalance") or acct.get("totalWalletBalance") or 0)
    positions_live = client.position_risk()
    gross = sum(abs(float(p.get("positionAmt") or 0) * float(p.get("markPrice") or 0))
                for p in positions_live)
    day_start = ledger.day_start_equity(utc_date) or 0.0

    # 🔴 D3 杠杆对齐（2026-10-23 失真勘察）：币安的杠杆是**符号级设置**（`POST /fapi/v1/leverage`
    #    一次性生效），**不是每单参数**；回测里 `--leverage` 却是每单可给。
    #    ⇒ 两件事必须做，否则 `ADATA_RISK_MAX_LEVERAGE` 这道闸是**空的**：
    #    ① 下单前把符号杠杆设成配置值（让实盘与策略假设 `lev=1` 一致）；
    #    ② 风控用**账户实际杠杆**（`positionRisk.leverage`）而不是配置值 ——
    #       外部若把杠杆改成 20x，敞口不变但保证金占用变 1/20 ⇒ 必须能看出来。
    want_lev = int(limits.max_leverage)
    lev_by_sym = {p.get("symbol"): float(p.get("leverage") or 0) for p in positions_live
                  if p.get("symbol")}
    symbols_to_trade = sorted({p["symbol"] for p in plans if p["action"] == "order"})
    lev_errors: list[str] = []
    for sym in symbols_to_trade:
        try:
            client.set_leverage(sym, want_lev)
            lev_by_sym[sym] = float(want_lev)
        except Exception as e:                                 # noqa: BLE001
            # 设置失败不阻断（可能"已有持仓不允许改"），但**后面用实际值判风控** ⇒ 超配会被拦
            lev_errors.append(f"{sym}: {type(e).__name__}: {str(e)[:120]}")

    allowed = allowed_symbols if allowed_symbols is not None else frozenset()
    state = risk_mod.AccountState(
        equity=equity, gross_notional=gross, day_start_equity=day_start,
        orders_today=ledger.orders_today(utc_date),
        allowed_symbols=allowed,
    )

    for p in plans:
        if p["action"] != "order":
            res.skipped.append(p)
            continue
        sym = p["symbol"]
        notional = float(p["notional"])
        side = p["side"]
        # 实际杠杆（设过就是配置值；设失败就是账户原值 —— 超配会被 LEVERAGE_EXCEEDED 拦）
        actual_lev = lev_by_sym.get(sym) or float(limits.max_leverage)
        intent = risk_mod.OrderIntent(
            symbol=sym, side=side, notional=notional,
            reduce_only=bool(p.get("reduce_only")), leverage=actual_lev)
        d = risk_mod.evaluate(intent, state, limits)
        if not d.ok:
            ledger.record_risk(d.code, sym, side, notional,
                               {"reason": d.reason, "snapshot": d.snapshot})
            res.rejected.append({"symbol": sym, "code": d.code, "reason": d.reason})
            continue

        # 数量：名义 / 价格 → 量化到 stepSize；名义不足 MIN_NOTIONAL ⇒ 不发
        info = client.symbol_info(sym)
        px = float(p["price"])
        qty = quantize_qty(Decimal(str(notional / px)), info)
        if qty is None:
            res.rejected.append({"symbol": sym, "code": "QTY_UNQUANTIZABLE",
                                 "reason": f"notional={notional:.2f} px={px} 量化后≤0"})
            continue
        if not p.get("reduce_only") and qty * Decimal(str(px)) < min_notional(info):
            res.rejected.append({"symbol": sym, "code": "BELOW_MIN_NOTIONAL",
                                 "reason": f"{qty}x{px} < MIN_NOTIONAL"})
            continue

        seq += 1
        cid = build_client_order_id(utc_date, sym, seq)
        if dry_run:
            res.placed.append({"symbol": sym, "side": side, "qty": str(qty), "cid": cid,
                               "dry_run": True})
            continue
        ledger.record_intent(cid, sym, side, float(qty), reduce_only=bool(p.get("reduce_only")))
        try:
            r = client.place_order(symbol=sym, side=side, order_type="MARKET",
                                   new_client_order_id=cid, quantity=qty,
                                   reduce_only=True if p.get("reduce_only") else None)
            # 🔴 `PlaceResult` 的证据在 `.order`（dict）里，**不是** `.order_id`
            #    （2026-10-23 实测：写 `getattr(r,"order_id")` 拿到的永远是 None ⇒
            #     台账 exch_order_id 全空 ⇒ 对账只能按 (symbol,side,qty,price) 模糊配对）
            raw = r.to_dict() if hasattr(r, "to_dict") else {"order": r}
            order = raw.get("order") or {}
            exch_id = order.get("orderId")
            status = order.get("status") or "UNKNOWN"
            ledger.record_order_result(cid, exch_id, str(status), raw)
            res.placed.append({"symbol": sym, "side": side, "qty": str(qty), "cid": cid,
                               "exch_order_id": exch_id, "status": str(status)})
        except Exception as e:                              # noqa: BLE001
            ledger.record_order_result(cid, None, "ERROR", {"error": f"{type(e).__name__}: {e}"})
            res.failed.append({"symbol": sym, "cid": cid,
                               "error": f"{type(e).__name__}: {str(e)[:200]}"})

    res.seconds = time.time() - t0
    if lev_errors:
        res.lev_errors = lev_errors                       # 供 tick 报告（不静默吞）
    return res
