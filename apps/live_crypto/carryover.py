# -*- coding: utf-8 -*-
r"""carryover.py —— 换策略时的「旧策略遗留持仓」接续与清理（2026-12-07 老板令）。

## 为什么要有这个模块（病灶，实测两轮）

换策略 = 换容器 + **换新卷**（新台账，`adata-momo` 用 `adata-momo_state`，不复用 lsr4h 的卷）。
交易所账户是**同一个** ⇒ 账户上还压着上一个策略容器开的仓，而新台账里没有它们的开仓侧：

1. **对账判 `POSITION_MISMATCH`**：本地按 `fills` 聚合持仓（`intraday._reconcile`），新台账里
   没有这些标的的成交 ⇒ 本地 0 / 交易所有 ⇒ 每标的一条 ⇒ 容器永远 `unhealthy`；
2. **只平仓不补历史 ⇒ 更糟（2026-12-07 10:24 实测）**：平仓成交被 `sync_fills` 拉进来后，
   本地持仓变成 `-qty`（没有开仓侧可抵）⇒ 仍 `POSITION_MISMATCH`；那几笔"交易所有成交、
   本地 `orders` 没有对应行"的平仓单还各报一条 `EXTRA_ORDER`。

⇒ 正确做法不是"多报几条就登记豁免"（那是放宽判据，红线①），而是**把事实补全**：
**先用台账自己的 `sync_fills` 把窗口内的真实成交补进来、用 `allOrders` 把真实订单补进来**，
再逐笔 `reduceOnly` 平掉。补完两侧同时归零，对账自然干净。

## 一次教训（2026-12-07 10:21 → 10:24，别再犯）

第一版用的是「合成接续基线」：给每个遗留仓写一行 `carryover-…` 的**假成交**（`trade_id` 为负、
`fee=0`、`realized_pnl=0`），把当前持仓"搬"进台账。实测**失败**：基线的 `ts` 落在对账的
成交窗口（2 天）内 ⇒ 它自己对不上交易所的成交 ⇒ 7 条 `MISSING_ORDER`；而被它"包含"进去的
窗口内老成交（12-05 那几笔）又被 `sync_fills` 拉了一遍 ⇒ 重复计数 ⇒ 2 条 `POSITION_MISMATCH`。
**结论：能用真事实就别造合成行**。合成基线只保留给"持仓比可查历史更老"的残余量（`residual`），
且 `ts` 必须落在窗口起点**之前**。

## 老板口径（2026-12-07 18:07，逐字）

「平掉啊，不然不是会污染刚刚做好的容器里运行的策略的数据吗，**每次更换策略都要先处理好
上一个策略容器遗留下来的数据和持仓状态**」

⇒ 这是**流程**，不是一次性决定 ⇒ 固化成模块 + CLI（本文件），不再写一次性脚本。

## 判据（`tests/test_carryover.py`，改哪边都会红）

| 用例 | 把哪条改宽/改窄会红 |
|:--|:--|
| `A 方向由 positionAmt 符号决定` | 多头发 BUY / 空头发 SELL ⇒ 开反向仓 ⇒ A 红 |
| `B 一律 reduceOnly=True` | 某一笔回退成 False ⇒ B 红 |
| `C 数量 = abs(positionAmt)` 且按 `stepSize` 量化 | 少平/多平/不量化 ⇒ C 红 |
| `D 回填真成交 + 真订单后本地净仓 == 交易所` | 不补历史 / 只补一半 ⇒ D 红 |
| `E 平完必须回读为 0 才继续` | 不回读就平下一笔 ⇒ E 红 |
| `F 平完出现反向仓 ⇒ REVERSED 并停` | 把反向当"已平" ⇒ F 红 |
| `G 非遗留仓（本地已有成交）不许碰` | 把 ACTUSDT 当遗留 ⇒ G 红 |
| `H 幂等` | 重复跑重复写成交/订单 ⇒ H 红 |
| `I dry-run 不下单` | dry 也发 `place_order` ⇒ I 红 |
| `J 只有"历史比窗口更老"的残余才写合成基线，且不进成交窗口` | 拿合成行顶替真历史 ⇒ J 红 |
| `K 回填后对账不再报 EXTRA_ORDER / MISSING_ORDER` | 账实不符（只补 fills 不补 orders）⇒ K 红 |
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Sequence

#: 残余基线的 cid 前缀（**故意**不匹配 `executor.SYSTEM_CID_PATTERN`：它不是策略动作）
CARRYOVER_CID_PREFIX = "carryover-"

#: 判定"平干净"/"账实一致"的数量容差（与 `reconcile.Tolerances.position_qty_abs` 同量级）
FLAT_TOL = 1e-9

#: 平仓单在 cid 里的标识（`<YYYYMMDD>-<SYMBOL>-CARRY-<seq>`，人眼可读）
CLOSE_TAG = "CARRY"

#: 默认回补窗口（天）：`userTrades` 单次上限 7 天，取满
DEFAULT_DAYS = 7


def carryover_cid(utc_date: str, symbol: str) -> str:
    """残余基线的 `client_order_id`（台账里的来源标记，**不是**交易所订单号）。"""
    return f"{CARRYOVER_CID_PREFIX}{utc_date}-{symbol}"


# ---------------------------------------------------------------- 台账读取（只读）
def _net_by_symbol(led) -> dict[str, float]:
    """本地台账按 `fills` 聚合的净持仓（与 `intraday._reconcile` 同一口径）。"""
    out: dict[str, float] = {}
    for f in led.fills_since():
        sign = 1.0 if str(f.get("side") or "").upper() == "BUY" else -1.0
        s = str(f.get("symbol") or "")
        if not s:
            continue
        out[s] = out.get(s, 0.0) + sign * float(f.get("qty") or 0)
    return out


def _carryover_rows(led) -> dict[str, dict]:
    """已有的残余基线行（按 cid 索引）—— 幂等判据就靠它。"""
    import duckdb                                            # noqa: PLC0415

    p = Path(led.path)
    if not p.exists():
        return {}
    con = duckdb.connect(str(p), read_only=True)
    try:
        rows = con.execute(
            "SELECT client_order_id, symbol, side, qty, price, ts FROM fills "
            "WHERE client_order_id LIKE ?", [CARRYOVER_CID_PREFIX + "%"]).fetchall()
    finally:
        con.close()
    return {str(r[0]): {"cid": str(r[0]), "symbol": r[1], "side": r[2], "qty": r[3],
                        "price": r[4], "ts": r[5]} for r in rows}


def _next_negative_trade_id(led) -> int:
    """残余基线的 `trade_id`（负数，与真实 `userTrades.id` 永不冲突）。

    ⚠️ 空台账（文件还不存在）⇒ 直接 -1：`read_only=True` 打不开不存在的库（实测
    `IOException: database does not exist`），而"还没写过任何成交"本来就是合法状态。
    """
    import duckdb                                            # noqa: PLC0415

    if not Path(led.path).exists():
        return -1
    con = duckdb.connect(str(Path(led.path)), read_only=True)
    try:
        r = con.execute("SELECT min(trade_id) FROM fills").fetchone()
    finally:
        con.close()
    cur = int(r[0]) if r and r[0] is not None else 0
    return (cur - 1) if cur < 0 else -1


# ---------------------------------------------------------------- ① 识别遗留仓
def foreign_positions(cli, led, *, only: Sequence[str] | None = None,
                      skip: Sequence[str] | None = None) -> list[dict]:
    """交易所**有仓、台账里没有**（净额对不上）的持仓 = 上一个策略的遗留。

    `only` 给了就只报这些（其它一律不碰）；`skip` 里的永不返回（兜底，如策略自己的仓）。
    """
    net = _net_by_symbol(led)
    skip_set = {s.upper() for s in (skip or [])}
    only_set = {s.upper() for s in (only or [])} if only else None
    out: list[dict] = []
    for p in cli.position_risk() or []:
        sym = str(p.get("symbol") or "").upper()
        if not sym or sym in skip_set:
            continue
        if only_set is not None and sym not in only_set:
            continue
        try:
            amt = float(p.get("positionAmt") or 0)
        except (TypeError, ValueError):
            continue
        if abs(amt) <= FLAT_TOL:
            continue
        local = float(net.get(sym, 0.0))
        if abs(local - amt) <= FLAT_TOL:
            continue                                   # 本地与交易所一致 ⇒ 不是遗留（策略自己的仓）
        out.append({
            "symbol": sym, "positionAmt": amt, "local_net": local,
            "entry_price": float(p.get("entryPrice") or 0) or None,
            "mark_price": float(p.get("markPrice") or 0) or None,
            "unrealized": float(p.get("unRealizedProfit") or 0) or None,
            "leverage": p.get("leverage"), "margin_type": p.get("marginType"),
            "position_side": p.get("positionSide") or "BOTH",
        })
    return out


def exchange_amounts(cli, symbols: Sequence[str]) -> dict[str, float]:
    """按标的读交易所净持仓（`positionRisk` 逐标的，读不到当 0 但要能区分）。"""
    out: dict[str, float] = {}
    for s in symbols:
        rows = cli.position_risk(s) or []
        out[s.upper()] = float(sum(float(r.get("positionAmt") or 0) for r in rows))
    return out


# ---------------------------------------------------------------- ② 回填真实历史
def backfill_history(cli, led, symbols: Sequence[str], *, days: int = DEFAULT_DAYS,
                     dry_run: bool = False) -> dict:
    """把窗口内的**真实**成交与订单补进台账，并把本地净仓核到与交易所一致。

    顺序很关键（否则 `fills.client_order_id` 反查不到）：
    1. `allOrders` → 补 `orders`（补上后 `sync_fills` 才能按 `exch_order_id` 反填 cid）；
    2. `tick.sync_fills(days=days)` → 补 `fills`（按 `trade_id` 去重，天然幂等）；
    3. 核对 `local_net == positionAmt`；差出来的**残余**（持仓比可查历史更老）才写一行
       合成基线，`ts` 落在窗口起点**之前**（否则它自己会被当成窗口内成交 ⇒ `MISSING_ORDER`）。
    """
    from .tick import sync_fills                                # noqa: PLC0415

    syms = [s.upper() for s in symbols]
    end = int(time.time() * 1000)
    start = end - int(days) * 86_400_000
    win_ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime((start - 1000) / 1000))
    out: dict[str, Any] = {"days": days, "window_start_ms": start, "residual": [],
                           "orders_added": [], "fills_sync": {}, "check": [],
                           "dry_run": dry_run}
    if dry_run:
        out["note"] = "dry-run：不写台账"
        return out

    known = {int(o["exch_order_id"]) for o in led.recent_orders() if o.get("exch_order_id")}
    for s in syms:
        try:
            rows = cli._request("GET", "/fapi/v1/allOrders",               # noqa: SLF001
                                [("symbol", s), ("limit", 1000)]) or []
        except Exception as e:                                  # noqa: BLE001
            out.setdefault("order_errors", []).append(f"{s}: {type(e).__name__}: {str(e)[:120]}")
            rows = []
        for o in rows:
            try:
                oid = int(o.get("orderId"))
            except (TypeError, ValueError):
                continue
            if oid in known:
                continue
            qty = float(o.get("origQty") or 0)
            if qty <= 0:
                continue
            px = None
            try:
                eq = float(o.get("executedQty") or 0)
                cq = float(o.get("cumQuote") or 0)
                px = (cq / eq) if eq > 0 else None
            except (TypeError, ValueError):
                px = None
            led.record_adopted_order(
                oid, client_order_id=(str(o.get("clientOrderId") or "")
                                      or f"{CARRYOVER_CID_PREFIX}ORD-{oid}"),
                symbol=str(o.get("symbol") or s), side=str(o.get("side") or "").upper(),
                qty=qty, price=px, order_type=str(o.get("type") or "MARKET"),
                reduce_only=bool(o.get("reduceOnly", False)),
                status=str(o.get("status") or "UNKNOWN"),
                intent_ts=_iso_ms(o.get("time")), result_ts=_iso_ms(o.get("updateTime")),
                raw=o)
            out["orders_added"].append(oid)
            known.add(oid)

    sync = sync_fills(cli, led, syms, days=days)
    out["fills_sync"] = sync

    net = _net_by_symbol(led)
    amts = exchange_amounts(cli, syms)
    next_tid = _next_negative_trade_id(led)
    for s in syms:
        got, want = float(net.get(s, 0.0)), float(amts.get(s, 0.0))
        item = {"symbol": s, "local_net": got, "exchange_amt": want, "ok": False}
        if abs(got - want) > FLAT_TOL:
            resid = want - got
            cid = carryover_cid(time.strftime("%Y%m%d", time.gmtime()), s)
            have = _carryover_rows(led)
            if cid in have:
                item.update({"residual": resid, "why": "已有残余基线但仍不一致 ⇒ fail-closed"})
                out["check"].append(item)
                continue
            led.record_fills([{
                "trade_id": next_tid, "order_id": 0, "client_order_id": cid, "symbol": s,
                "side": "BUY" if resid > 0 else "SELL", "price": _entry_of(cli, s),
                "qty": abs(resid), "quote_qty": 0.0, "fee": 0.0, "fee_asset": "USDT",
                "realized_pnl": 0.0, "is_maker": False, "ts": win_ts,
            }])
            next_tid -= 1
            got2 = float(_net_by_symbol(led).get(s, 0.0))
            item.update({"residual": resid, "local_net": got2,
                         "ok": abs(got2 - want) <= FLAT_TOL,
                         "why": "持仓比可查历史更老 ⇒ 写残余基线"})
            out["residual"].append({"symbol": s, "qty": resid, "cid": cid, "ts": win_ts})
        else:
            item["ok"] = True
        out["check"].append(item)
    bad = [c for c in out["check"] if not c["ok"]]
    if bad:
        raise RuntimeError(f"回填后账实仍不一致（不许继续平仓）：{bad}")
    return out


def _entry_of(cli, symbol: str) -> float:
    rows = cli.position_risk(symbol) or []
    for r in rows:
        px = float(r.get("entryPrice") or 0)
        if px > 0:
            return px
    return 0.0


def _iso_ms(ms) -> str | None:
    try:
        n = int(ms)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(n / 1000))


# ---------------------------------------------------------------- ③ 逐笔平仓
def close_one(cli, led, pos: dict, *, utc_date: str, seq: int, dry_run: bool = False,
              verify: bool = True) -> dict:
    """平掉**一个**遗留仓：`MARKET` + `reduceOnly=true` + `qty=|positionAmt|`。

    🔴 平完**立刻**回读该标的 `positionAmt`：必须为 0 才算这一笔成功；
    出现**反向** ⇒ 返回 `REVERSED`（最坏的情况，调用方必须立刻停）。
    """
    from . import executor as ex                              # noqa: PLC0415

    sym = str(pos["symbol"]).upper()
    amt = float(pos["positionAmt"])
    side = "SELL" if amt > 0 else "BUY"                       # 多头卖出、空头买回
    info = cli.symbol_info(sym)
    qty = ex.quantize_qty(Decimal(str(abs(amt))), info)
    if qty is None or qty <= 0:
        return {"ok": False, "symbol": sym, "code": "QTY_UNQUANTIZABLE",
                "amt": amt, "note": "数量不可量化（step/min/max 越界）⇒ 不发单"}
    cid = ex.build_client_order_id(utc_date, sym, seq, tag=CLOSE_TAG)
    out: dict = {"ok": False, "symbol": sym, "side": side, "qty": str(qty),
                 "amt_before": amt, "cid": cid, "request": {
                     "type": "MARKET", "reduceOnly": True, "quantity": str(qty),
                     "newClientOrderId": cid}}
    if dry_run:
        out.update({"ok": True, "dry_run": True, "amt_after": amt, "note": "dry-run 未发单"})
        return out
    led.record_intent(cid, sym, side, float(qty), order_type="MARKET", reduce_only=True)
    try:
        res = cli.place_order(symbol=sym, side=side, order_type="MARKET",
                              new_client_order_id=cid, quantity=qty, reduce_only=True,
                              new_order_resp_type="RESULT")
    except Exception as e:                                    # noqa: BLE001
        out.update({"code": "PLACE_FAILED", "error": f"{type(e).__name__}: {str(e)[:300]}"})
        return out
    order = dict(getattr(res, "order", {}) or {})
    oid = order.get("orderId")
    status = str(order.get("status") or "")
    px, px_src = ex.fill_price(cli, sym, order)
    led.record_order_result(cid, int(oid) if oid else None, status or "UNKNOWN",
                            raw=order, price=(px if px > 0 else None), px_source=px_src)
    out.update({"order": order, "exch_order_id": oid, "status": status,
                "fill_px": px, "px_source": px_src})
    if verify:
        left = float(sum(float(r.get("positionAmt") or 0)
                         for r in (cli.position_risk(sym) or [])))
        out["amt_after"] = left
        if abs(left) <= FLAT_TOL:
            out["ok"] = True
        elif (left > 0) == (amt < 0):
            out.update({"code": "REVERSED",
                        "note": f"平完仍是 {left}（与平仓前 {amt} 反号）⇒ 出现反向仓，立刻停"})
        else:
            out.update({"code": "NOT_FLAT",
                        "note": f"平完剩余 {left}（未平干净）⇒ 停，不继续下一笔"})
    else:
        out["ok"] = status == "FILLED"
    return out


def close_all(cli, led, positions: Sequence[dict], *, utc_date: str, dry_run: bool = False,
              start_seq: int = 1) -> dict:
    """逐笔平（**一笔一笔来，任何一笔不干净立刻停**）。"""
    done, stopped = [], None
    for i, p in enumerate(positions):
        r = close_one(cli, led, p, utc_date=utc_date, seq=start_seq + i, dry_run=dry_run)
        done.append(r)
        if not r.get("ok"):
            stopped = {"symbol": r.get("symbol"), "code": r.get("code"),
                       "note": r.get("note") or r.get("error")}
            break
    return {"ok": stopped is None, "closed": done, "stopped_at": stopped,
            "n_ok": sum(1 for d in done if d.get("ok")), "dry_run": dry_run}


# ---------------------------------------------------------------- CLI
def _human(res: dict) -> str:
    lines: list[str] = []
    if "foreign" in res:
        lines.append(f"遗留仓 {len(res['foreign'])} 个：")
        for p in res["foreign"]:
            lines.append(f"  {p['symbol']:<10} amt={p['positionAmt']:>14} "
                         f"entry={p.get('entry_price')} 本地净额={p['local_net']}")
    if "backfill" in res:
        b = res["backfill"]
        lines.append(f"回填：订单 +{len(b.get('orders_added') or [])}，"
                     f"成交 {b.get('fills_sync', {}).get('added')} 条"
                     f"{'（dry-run）' if b.get('dry_run') else ''}")
        for c in b.get("check") or []:
            lines.append(f"  {c['symbol']:<10} 本地={c['local_net']} 交易所={c['exchange_amt']} "
                         f"{'OK' if c['ok'] else 'MISMATCH'}")
        for r in b.get("residual") or []:
            lines.append(f"  残余基线 {r['symbol']} {r['qty']} @ {r['ts']}（{r['cid']}）")
    if "close" in res:
        c = res["close"]
        if c.get("skipped"):
            lines.append(f"平仓：跳过（{c.get('note')}）")
            return "\n".join(lines)
        lines.append(f"平仓：成功 {c['n_ok']}/{len(c['closed'])}"
                     f"{'（dry-run）' if c['dry_run'] else ''}")
        for d in c["closed"]:
            tail = (f"orderId={d.get('exch_order_id')} status={d.get('status')} "
                    f"px={d.get('fill_px')} 后={d.get('amt_after')}")
            lines.append(f"  {d['symbol']:<10} {d.get('side')} qty={d.get('qty')} "
                         f"{'OK' if d.get('ok') else 'FAIL ' + str(d.get('code'))} {tail}")
        if c.get("stopped_at"):
            lines.append(f"  🔴 停在此：{c['stopped_at']}")
    return "\n".join(lines)


def _split(v: str | None) -> list[str]:
    return [s.strip().upper() for s in (v or "").split(",") if s.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="live_crypto.carryover",
        description="换策略：把上一个策略容器的遗留持仓接续进台账并逐笔平掉")
    ap.add_argument("--state", default=os.environ.get("ADATA_STATE_DIR"),
                    help="状态目录（含 ledger.duckdb）")
    ap.add_argument("--env", default=os.environ.get("BINANCE_ENV", "testnet"),
                    choices=["testnet", "live"])
    ap.add_argument("--symbols", default=None,
                    help="强制处理这些（逗号分隔；交易所已无持仓时走修复模式：只回填不平仓）")
    ap.add_argument("--skip", default=None, help="永不处理这些（逗号分隔，兜底）")
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS,
                    help=f"回补窗口（天，上限 7；缺省 {DEFAULT_DAYS}）")
    ap.add_argument("--apply", action="store_true", help="真执行（缺省 dry-run）")
    ap.add_argument("--no-close", action="store_true", help="只回填、不平仓")
    ap.add_argument("--no-backfill", action="store_true", help="只平仓、不回填（不推荐）")
    ap.add_argument("--utc-date", default=None, help="YYYYMMDD（缺省=今天 UTC）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not 1 <= a.days <= 7:
        ap.error("--days 必须在 1..7（userTrades 单次窗口上限 7 天）")

    from .binance_um import UmClient                            # noqa: PLC0415
    from .ledger import Ledger                                  # noqa: PLC0415

    utc_date = a.utc_date or time.strftime("%Y%m%d", time.gmtime())
    st = Path(a.state) if a.state else Path(os.environ.get("ADATA_STATE_DIR") or ".")
    led = Ledger(st / "ledger.duckdb")
    dry = not a.apply
    only, skip = _split(a.symbols), _split(a.skip)

    cli = UmClient(env=a.env, recv_window_ms=60_000)
    cli.sync_time()
    out: dict = {"env": a.env, "state": str(st), "utc_date": utc_date, "dry_run": dry}
    out["foreign"] = foreign_positions(cli, led, only=(only or None), skip=skip)

    syms: list[str] = [p["symbol"] for p in out["foreign"]]
    if only:                                     # 修复模式：显式指定，不要求在仓
        syms = sorted(set(syms) | {s for s in only if s not in skip})
    if not syms:
        out["note"] = "没有遗留仓（交易所与台账一致）"
        print(json.dumps(out, ensure_ascii=False, indent=2) if a.json else _human(out))
        return 0
    out["symbols"] = syms
    if a.no_backfill:
        out["backfill"] = {"skipped": True, "note": "--no-backfill"}
    else:
        out["backfill"] = backfill_history(cli, led, syms, days=a.days, dry_run=dry)
    todo = [p for p in out["foreign"] if abs(float(p["positionAmt"])) > FLAT_TOL]
    if a.no_close or not todo:
        out["close"] = {"skipped": True, "note": "无仓可平（或 --no-close）", "ok": True}
    else:
        out["close"] = close_all(cli, led, todo, utc_date=utc_date, dry_run=dry)
    out["ok"] = bool((out.get("close") or {}).get("ok", True))
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str) if a.json else _human(out))
    return 0 if out["ok"] else 1


if __name__ == "__main__":                                   # pragma: no cover
    sys.exit(main())
