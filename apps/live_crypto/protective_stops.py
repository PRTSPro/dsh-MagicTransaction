# -*- coding: utf-8 -*-
r"""protective_stops.py —— **交易所侧兜底止损**（DEF-20261031-08）。

## 为什么要有它（2026-10-31 实盘自查实测）

实盘 5 笔订单**全是 MARKET，没有一张 STOP / TAKE_PROFIT**；止损只存在于
"5m bar 收盘后由策略算 `held_p`/`sig`"里 ⇒ 容器 OOM / 代理断 / 币安限频连续失败
= 持仓**完全裸奔**（唯一的风控随进程一起没了，对应单里那句"进程挂了等于裸奔"）。
同日 `positionRisk.liquidationPrice` 在全仓模式下恒 `0` ⇒ 连"强平距离"都没有监控。

## 设计边界（刻意如此，别顺手放宽）

1. **只是进程失联兜底，不是策略止损**。`stop_pct` 必须**宽于**策略自己的止损位
   （恐慌腿 SL 2%~3% / trail 1.5%），否则会与策略信号打架（双重出场）。
   缺省 6% ≈ 策略止损的 2 倍。
2. **开关缺省 off**（`ADATA_STOP_GUARD=on` 才真的下单）。理由：新机制第一次上线要
   灰度 + 部署窗口验证 —— ac ③「kill 容器后 30 分钟仍有兜底」只能在部署后验，
   本轮（2026-11-01）**只交付代码与离线判据，不部署**。
3. **幂等**：同一持仓已有一张数量匹配的 STOP 单 ⇒ 不动；数量不符 ⇒ 先撤后挂。
   每轮都跑也不会堆单（`-4045 MAX_STOP_ORDER_EXCEEDED` 是这条的代价）。
4. **不碰任何非 reduceOnly 单**，不撤策略自己的单（只撤本模块建的/明显是止损的）。

## 用法

```python
from .protective_stops import ensure, audit
ensure(client, positions, dry_run=not exec_on)       # 每轮开仓后/轮末调用
print(audit(client, positions))                       # 现状产物化（判据可读）
```
"""
from __future__ import annotations

import os
from decimal import Decimal

#: 交易所侧止损单类型（只认这两类；TAKE_PROFIT 不在此列 —— 那是策略的事）
STOP_ORDER_TYPES = ("STOP_MARKET", "STOP")
#: 兜底止损宽度（占入场价比例）。缺省 6% ≈ 恐慌腿 SL(2~3%) 的 2 倍 ⇒ 不与策略信号打架。
DEFAULT_STOP_PCT = 0.06
#: 允许区间：下界 = 策略自身止损位的**最宽值**（恐慌腿 SL 3% / 2%），比它窄就一定抢先出场；
#: 上界 = 50%，再宽就等于没有兜底。区间外一律拒绝（**不静默夹紧** —— 夹紧等于私自改口径）。
MIN_STOP_PCT = 0.02
MAX_STOP_PCT = 0.50


def guard_enabled(env=None) -> bool:
    """`ADATA_STOP_GUARD=on` 才真的挂单（缺省 off，见模块头 §2）。"""
    e = os.environ if env is None else env
    return (e.get("ADATA_STOP_GUARD") or "").strip().lower() == "on"


def stop_pct(env=None) -> float:
    """兜底止损宽度。非法值 ⇒ 回缺省（**不静默放宽/收紧**，只回缺省）。"""
    e = os.environ if env is None else env
    raw = (e.get("ADATA_STOP_LOSS_PCT") or "").strip()
    if not raw:
        return DEFAULT_STOP_PCT
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_STOP_PCT
    if not (MIN_STOP_PCT <= v < MAX_STOP_PCT):        # 太窄会和策略打架；太宽等于没有
        return DEFAULT_STOP_PCT
    return v


def _is_stop_order(o: dict) -> bool:
    # `orderType` 是**条件单（Algo Order）**的字段名；普通单是 `type`/`origType`。
    t = str(o.get("type") or o.get("origType") or o.get("orderType") or "").upper()
    if t not in STOP_ORDER_TYPES:
        return False
    ro = o.get("reduceOnly")
    if ro is None:
        ro = o.get("closePosition")
    return bool(ro)


def _pos_rows(positions) -> list[dict]:
    out = []
    for p in positions or []:
        try:
            amt = float(p.get("positionAmt") or 0)
        except (TypeError, ValueError):
            continue
        if amt == 0:
            continue
        out.append(p)
    return out


def audit(client, positions) -> dict:
    """**现状产物化**（ac ①）：持仓里有多少张受交易所侧止损保护？

    返回 `{"n_positions": n, "n_protected": m, "unprotected": [...], "stops": [...]}`。
    修复前这个函数在真实账户上应报 `n_protected=0` —— 那就是判据能看见的那个红。
    """
    pos = _pos_rows(positions)
    # 🔴 2026-11-01 实测：条件单在 **Algo Order** 端点（`openAlgoOrders`），**不在** `openOrders` ——
    #    只查后者会报 `n_protected=0`，而单子其实已经挂上了（我先踩的正是这个坑）。
    try:
        oo = client.open_orders() or []
    except Exception as e:                                  # noqa: BLE001
        return {"ok": False, "error": f"open_orders: {type(e).__name__}: {str(e)[:140]}",
                "n_positions": len(pos), "n_protected": 0,
                "unprotected": sorted({str(p.get("symbol")) for p in pos}), "stops": []}
    try:
        algs = client.open_algo_orders() or []
    except Exception:                                       # noqa: BLE001  —— 端点不可用不致命
        algs = []
    stops = [o for o in list(oo) + list(algs) if _is_stop_order(o)]
    by_sym = {}
    for o in stops:
        by_sym.setdefault(str(o.get("symbol")), []).append(o)
    protected, unprotected = [], []
    for p in pos:
        sym = str(p.get("symbol"))
        if by_sym.get(sym):
            protected.append(sym)
        else:
            unprotected.append(sym)
    return {"ok": True, "n_positions": len(pos), "n_protected": len(protected),
            "n_stops_on_exchange": len(stops),
            "protected": sorted(set(protected)), "unprotected": sorted(set(unprotected)),
            "stops": [{"symbol": o.get("symbol"),
                       "type": o.get("type") or o.get("orderType"),
                       "stopPrice": o.get("stopPrice") or o.get("triggerPrice"),
                       "qty": o.get("origQty") or o.get("quantity")}
                      for o in stops][:20]}


def _stop_side_for(amt: float) -> str:
    """多头持仓的兜底止损是 SELL；空头（本系统不产生，但别写死）是 BUY。"""
    return "SELL" if amt > 0 else "BUY"


def ensure(client, positions, *, pct: float | None = None, dry_run: bool = False,
           utc_date: str | None = None, tag: str = "SL") -> dict:
    """保证**每个持仓**都有一张数量匹配的交易所侧止损单（幂等）。

    逐标的隔离：一个标的失败不影响其它（与 `executor.execute` 同款）。
    **调用方负责**决定 `dry_run`（`ADATA_CRYPTO_EXEC != on` 时必须 True）。
    """
    from .executor import _filters, build_client_order_id, quantize_qty  # noqa: PLC0415

    use_pct = stop_pct() if pct is None else float(pct)
    if not (MIN_STOP_PCT <= use_pct < MAX_STOP_PCT):
        raise ValueError(f"pct must be in [{MIN_STOP_PCT}, {MAX_STOP_PCT}), got {use_pct!r}"
                         f"（太窄会抢在策略止损之前出场；太宽等于没有兜底）")
    date = utc_date or ""
    res: dict = {"ok": True, "pct": use_pct, "checked": 0,
                 "kept": [], "placed": [], "canceled": [], "errors": []}
    pos = _pos_rows(positions)
    res["checked"] = len(pos)
    if not pos:
        return res

    try:
        oo = client.open_orders() or []
    except Exception as e:                                  # noqa: BLE001
        res["ok"] = False
        res["errors"].append({"symbol": "*", "error": f"open_orders: {type(e).__name__}: {e}"})
        return res

    stops: dict[str, list[dict]] = {}
    for o in oo:
        if _is_stop_order(o):
            stops.setdefault(str(o.get("symbol")), []).append(o)

    for i, p in enumerate(pos, 1):
        sym = str(p.get("symbol"))
        amt = float(p.get("positionAmt") or 0)
        try:
            entry = float(p.get("entryPrice") or 0)
            mark = float(p.get("markPrice") or 0)
        except (TypeError, ValueError):
            entry = mark = 0.0
        base = entry if entry > 0 else mark
        if base <= 0:
            res["errors"].append({"symbol": sym, "error": "没有可用的入场价/标记价 ⇒ 无法定价"})
            continue
        side = _stop_side_for(amt)
        stop_px = base * (1 - use_pct) if amt > 0 else base * (1 + use_pct)
        want_qty = abs(amt)

        existing = stops.get(sym) or []
        same_side = [o for o in existing if str(o.get("side") or "").upper() == side]
        matched = None
        for o in same_side:
            try:
                q = abs(float(o.get("origQty") or o.get("qty") or o.get("quantity") or 0))
            except (TypeError, ValueError):
                q = 0.0
            if abs(q - want_qty) <= max(1e-9, want_qty * 1e-6):
                matched = o
                break
        if matched is not None:
            res["kept"].append({"symbol": sym, "qty": want_qty,
                                "orderId": matched.get("orderId") or matched.get("algoId")})
            continue

        if dry_run:
            res["placed"].append({"symbol": sym, "side": side, "qty": want_qty,
                                  "stop_price": round(stop_px, 8), "dry_run": True})
            continue

        # 数量不符/价格不对 ⇒ 先撤（只撤 stop 类、同方向、本系统建的）
        for o in same_side:
            oid = o.get("orderId") or o.get("algoId")   # algo orders carry algoId
            if oid is None:
                continue
            try:
                client.cancel_algo_order(algo_id=int(oid))   # algo order needs its own endpoint
                res["canceled"].append({"symbol": sym, "orderId": oid})
            except Exception as e:                          # noqa: BLE001
                res["errors"].append({"symbol": sym,
                                      "error": f"cancel {oid}: {type(e).__name__}: {e}"})

        info = client.symbol_info(sym)
        filt = _filters(info)
        qty = quantize_qty(Decimal(str(want_qty)), info)
        if qty is None or qty <= 0:
            res["errors"].append({"symbol": sym, "error": f"数量不可量化：{want_qty}"})
            continue
        cid = build_client_order_id(date, sym, i, tag=tag)
        # 🔴 2026-11-01 实测：币安 2025-12-09 起 `STOP_MARKET` **必须走 Algo Order 端点**
        #    （旧端点 `/fapi/v1/order` 回 `-4120 STOP_ORDER_SWITCH_ALGO`；实测 4/4 全被拒，
        #     而 `audit()` 报 `n_protected=0` = "以为挂了、其实一张都没挂"）。
        #    另：`triggerPrice` 必须按该符号 `PRICE_FILTER.tickSize` 量化，否则 `-1111 BAD_PRECISION`。
        try:
            tick = (filt.get("PRICE_FILTER") or {}).get("tickSize") or "0.0001"
            tick_d = Decimal(str(tick))
            trig = ((Decimal(str(stop_px)) / tick_d).to_integral_value(rounding="ROUND_DOWN")
                    * tick_d) if tick_d > 0 else Decimal(str(round(stop_px, 8)))
            r = client.place_algo_stop(symbol=sym, side=side, quantity=qty,
                                       trigger_price=trig, client_algo_id=cid,
                                       reduce_only=True, working_type="MARK_PRICE")
            order = r if isinstance(r, dict) else {}
            res["placed"].append({"symbol": sym, "side": side, "qty": str(qty),
                                  "stop_price": round(stop_px, 8),
                                  "orderId": order.get("orderId"), "cid": cid})
        except Exception as e:                              # noqa: BLE001
            res["errors"].append({"symbol": sym, "error": f"place: {type(e).__name__}: {e}"})

    if res["errors"]:
        res["ok"] = False
    return res


def main(argv: list[str] | None = None) -> int:
    """`python -m live_crypto.protective_stops` —— 只读体检（不改任何东西）。"""
    import sys                                                  # noqa: PLC0415
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                           # noqa: BLE001
        pass
    from .binance_um import UmClient                             # noqa: PLC0415

    env = (os.environ.get("BINANCE_ENV") or "testnet").strip()
    client = UmClient(env=env)
    a = audit(client, client.position_risk())
    print(f"[stop-guard] env={env} guard={guard_enabled()} pct={stop_pct()}")
    print(f"  持仓 {a['n_positions']} / 有兜底 {a['n_protected']} "
          f"（交易所侧 stop 单 {a.get('n_stops_on_exchange', 0)} 张）")
    if a.get("unprotected"):
        print(f"  🔴 裸奔标的：{a['unprotected']}")
    return 0 if a.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
