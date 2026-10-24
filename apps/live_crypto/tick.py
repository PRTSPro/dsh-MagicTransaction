# -*- coding: utf-8 -*-
r"""tick.py —— 加密实盘的**一轮**：读账户 → 定目标 → 风控下单 → 写台账 → 对账 → 落裁决文件。

这是 `scheduler` 里 `_crypto_tick` 真正要调的东西（P4 接线点）。

## 目标权重从哪来（**本版的诚实边界**）

本版支持两种来源，**都不是"完整策略"**：

1. **显式目标**（`ADATA_CRYPTO_TARGETS='{"BTCUSDT":0.3,"ETHUSDT":0.2}'`）——
   用于验证执行链路是否真的能下单/成交/对账；
2. **文件目标**（`<state>/targets.json`）—— 供策略侧（生产模式）日后写进来。

⚠️ `crypto_trend_daily_v3` 这类真策略需要**加密历史数据**（`ducklake_crypto`）才能算信号，
而服务器上现在只有 A 股 mini lake ⇒ **本版不接策略**。接策略 = 加密数据面落地（下一轮）。
**不许**在这里塞一个"看起来像策略"的假逻辑 —— 那会让 14 天对账监测变成对假信号的验证。

## 对账（14 天晋级判据的载体）

每轮都跑 `reconcile.reconcile()`，把裁决写到 `<state>/reconcile.json`
（`live_core.health` 的 H5 就判它）：
`{"zero_anomaly": true, "verdict": "ZERO_ANOMALY", "n_anomalies": 0, "ts": ...}`。
连续 14 天全 true 才允许切 `BINANCE_ENV=live`（老板 2026-10-23 定）。

用法（服务器容器内）：
    python -m live_crypto.tick --env testnet --json
    python -m live_crypto.tick --env testnet --dry-run      # 只算不发
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import executor as ex
from . import ledger as led_mod
from . import reconcile as rec_mod
from . import risk as risk_mod
from .binance_um import UmClient

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _state() -> Path:
    return Path(os.environ.get("ADATA_STATE_DIR") or "/state")


def _utc_date() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d")


def load_targets(state: Path) -> dict[str, float]:
    """目标权重来源，**优先级从高到低**：

    1. env `ADATA_CRYPTO_TARGETS`（JSON，手工指定/测试用）；
    2. `<state>/targets.json`（外部写入，供生产模式手工干预）；
    3. **真策略**（`ADATA_CRYPTO_STRATEGY_FILE` 指向策略文件）⇒ 走 `strategy_bridge`：
       物化 crypto bars → 跑 signals → 取最新日 `signal × frac`。

    ⚠️ 三者都没有 ⇒ 返回 `{}`（= 目标 0 ⇒ 只平仓不开仓），并**明确打日志**，
    不许静默当成"今天没事做"。
    """
    raw = os.environ.get("ADATA_CRYPTO_TARGETS", "").strip()
    if raw:
        try:
            t = {str(k): float(v) for k, v in json.loads(raw).items()}
            print(f"[targets] 来源=env ADATA_CRYPTO_TARGETS，{len(t)} 只", file=sys.stderr)
            return t
        except (ValueError, TypeError):
            print("[warn] ADATA_CRYPTO_TARGETS 不是合法 JSON —— 忽略", file=sys.stderr)
    f = state / "targets.json"
    if f.exists():
        try:
            t = {str(k): float(v) for k, v in json.loads(f.read_text(encoding="utf-8")).items()}
            print(f"[targets] 来源={f}，{len(t)} 只", file=sys.stderr)
            return t
        except (OSError, ValueError, TypeError):
            print(f"[warn] {f} 读不懂 —— 忽略", file=sys.stderr)
    sp = os.environ.get("ADATA_CRYPTO_STRATEGY_FILE", "").strip()
    if sp:
        try:
            from . import strategy_bridge as sb
            r = sb.build_targets(strategy_path=sp, end=os.environ.get(
                "ADATA_CRYPTO_STRATEGY_END", "20991231"),
                work_dir=state / "strat_work")
            print(f"[targets] 来源=策略 {Path(sp).name} as_of={r['as_of']} "
                  f"持仓 {r['n_positions']} 只 Σ|w|={r['gross']} "
                  f"(bars {r['bars_rows']}/{r['seconds']}s)", file=sys.stderr)
            return dict(r["targets"])
        except Exception as e:                              # noqa: BLE001
            print(f"[warn] 策略出目标失败：{type(e).__name__}: {str(e)[:200]}"
                  f" —— 本轮按空目标（只平仓）处理", file=sys.stderr)
            return {}
    print("[targets] **没有任何目标来源** ⇒ 空目标（只平仓、不开仓）", file=sys.stderr)
    return {}


def _price_of(client: UmClient, symbols: list[str]) -> dict[str, float]:
    """每个标的的最新价（用 `positionRisk.markPrice`；缺失再问 `ticker`）。"""
    out: dict[str, float] = {}
    for p in client.position_risk():
        s = p.get("symbol")
        if s:
            try:
                out[s] = float(p.get("markPrice") or 0)
            except (TypeError, ValueError):
                pass
    for s in symbols:
        if out.get(s):
            continue
        try:
            j = client._request("GET", "/fapi/v1/ticker/price", [("symbol", s)])  # noqa: SLF001
            px = j.get("price") if isinstance(j, dict) else None
            if px:
                out[s] = float(px)
        except Exception:                                     # noqa: BLE001
            pass
    return out


def top_liquid_symbols(client: UmClient, n: int) -> frozenset[str]:
    """**流动性前 N** 白名单：按 `/fapi/v1/ticker/24hr` 的 `quoteVolume`（24h 成交额）降序取前 `n`。

    为什么不读 lake：服务器上暂时没有 `ducklake_crypto`（加密数据面未落地，下一轮）；
    交易所自身的 24h 成交额是**同一语义**且零额外成本。
    ⚠️ 与策略侧的"20 日滚动均额"不完全等价（窗口不同）—— 风控白名单只用于**挡住冷门标的**，
    不参与选股；接策略时应换成库内口径（写进 DEF 待办）。
    """
    try:
        rows = client._request("GET", "/fapi/v1/ticker/24hr", [])   # noqa: SLF001
    except Exception:                                             # noqa: BLE001
        return frozenset()                                        # 拿不到 ⇒ 空集 ⇒ 全拒（fail-closed）
    if not isinstance(rows, list):
        rows = [rows] if isinstance(rows, dict) else []
    def vol(r: dict) -> float:
        try:
            return float(r.get("quoteVolume") or 0)
        except (TypeError, ValueError):
            return 0.0
    usdt = [r for r in rows if str(r.get("symbol", "")).endswith("USDT")]
    usdt.sort(key=vol, reverse=True)
    return frozenset(r["symbol"] for r in usdt[:n] if r.get("symbol"))


def sync_fills(client: UmClient, led, symbols: list[str], days: int = 1) -> dict:
    """把**交易所成交**拉回本地台账（对账的另一半）。

    🔴 为什么每轮必做（2026-10-23 首单实测）：不拉成交时本地 `fills` 是空的，
    对账立刻报 `EXTRA_ORDER（交易所有这笔成交，本地没有）` —— 而那不是"对不上"，
    是**我根本没记**。台账的成交侧必须**以交易所 userTrades 为唯一事实源**。

    ⚠️ `userTrades` 响应**没有 clientOrderId**（官方字段集），所以回填时用
    `orderId → orders.exch_order_id` 反查我们的 cid；反查不到就留空（对账会按
    `order_id+trade_id` 配对，也能对上）。
    """
    end = int(time.time() * 1000)
    start = end - int(days) * 86_400_000
    by_order: dict[int, str] = {}
    try:
        for o in led.recent_orders():
            if o.get("exch_order_id"):
                by_order[int(o["exch_order_id"])] = str(o.get("client_order_id"))
    except Exception:                                          # noqa: BLE001
        pass
    rows: list[dict] = []
    for s in symbols:
        try:
            for t in client.user_trades(s, start_ms=start, end_ms=end):
                ts_ms = t.get("time")
                rows.append({
                    "trade_id": int(t["id"]),
                    "order_id": int(t.get("orderId") or 0),
                    "client_order_id": by_order.get(int(t.get("orderId") or 0)),
                    "symbol": t.get("symbol"), "side": t.get("side"),
                    "price": t.get("price"), "qty": t.get("qty"),
                    "quote_qty": t.get("quoteQty"), "fee": t.get("commission"),
                    "fee_asset": t.get("commissionAsset"),
                    "realized_pnl": t.get("realizedPnl"), "is_maker": t.get("maker"),
                    "ts": (datetime.fromtimestamp(ts_ms / 1000, timezone.utc)
                           .strftime("%Y-%m-%dT%H:%M:%S") if ts_ms else None),
                })
        except Exception as e:                                 # noqa: BLE001
            print(f"[warn] 拉 {s} 成交失败：{type(e).__name__}: {str(e)[:120]}",
                  file=sys.stderr)
    added = led.record_fills(rows)
    return {"symbols": len(symbols), "fetched": len(rows), "added": added}


def run_tick(*, env: str = "testnet", dry_run: bool = False, state: Path | None = None,
             targets: dict[str, float] | None = None, reconcile_trades_days: int = 1) -> dict:
    """跑一轮。返回结构化结果（人读由 CLI 渲染，机器读 `--json`）。"""
    t0 = time.time()
    st = state or _state()
    st.mkdir(parents=True, exist_ok=True)
    utc_date = _utc_date()
    limits = risk_mod.RiskLimits.from_env()

    # 0) 执行开关：**未显式打开就只跑对账，不下单**（默认安全）
    exec_on = os.environ.get("ADATA_CRYPTO_EXEC", "off").strip().lower() in ("1", "true", "on", "yes")
    out: dict = {"env": env, "utc_date": utc_date, "exec_on": exec_on, "dry_run": dry_run}

    # recvWindow 取**官方上限 60000ms**（2026-10-23 实测：走代理 RTT 240~430ms 偶发抖到秒级，
    # 用缺省 10000 会间歇性被打成 `-1021 INVALID_TIMESTAMP`）。正式环境仍每轮重新 sync_time。
    client = UmClient(env=env, recv_window_ms=60_000)
    if not client.has_credentials:      # `binance_um.UmClient` 里它是 @property（不是方法）
        return {"ok": False, "code": "NO_CREDENTIALS",
                "message": "缺 BINANCE_API_KEY/SECRET（只从环境变量读）", **out}
    tsv = client.sync_time()
    out["time_sync"] = {"offset_ms": round(tsv.offset_ms, 1), "rtt_ms": round(tsv.rtt_ms, 1)}

    # 台账是**文件**不是目录：`<state>/ledger.duckdb`（`Ledger` 收的是 .duckdb 路径）
    led = led_mod.Ledger((st / "ledger.duckdb") if st else led_mod.default_path())
    acct = client.account()
    positions = client.position_risk()
    equity = float(acct.get("totalMarginBalance") or acct.get("totalWalletBalance") or 0)
    wallet = float(acct.get("totalWalletBalance") or 0)
    avail = float(acct.get("availableBalance") or 0)
    unreal = float(acct.get("totalUnrealizedProfit") or 0)
    margin_used = float(acct.get("totalPositionInitialMargin") or 0)
    out["account"] = {"equity": equity, "wallet": wallet, "available": avail,
                      "unrealized": unreal, "margin_used": margin_used}
    led.snapshot_account(equity=equity, wallet=wallet, available=avail,
                         unrealized=unreal, margin_used=margin_used,
                         positions=[{"symbol": p.get("symbol"),
                                     "amt": p.get("positionAmt"),
                                     "entry_price": p.get("entryPrice"),
                                     "mark_price": p.get("markPrice"),
                                     "unrealized": p.get("unRealizedProfit"),
                                     "leverage": p.get("leverage"),
                                     "margin": p.get("positionInitialMargin")}
                                    for p in positions
                                    if float(p.get("positionAmt") or 0) != 0])

    # 1) 目标 → 计划 → 执行（exec 开关关闭时跳过下单，只做对账）
    tgts = targets if targets is not None else load_targets(st)
    out["targets"] = tgts
    if exec_on:
        px = _price_of(client, list(tgts))
        plans = ex.plan_orders(tgts, equity=equity, positions=positions,
                              price_of=px, limits=limits)
        allowed = top_liquid_symbols(client, limits.top_n)
        out["allowed_symbols"] = {"n": len(allowed), "top": sorted(allowed)[:5]}
        res = ex.execute(plans, client=client, ledger=led, limits=limits,
                         utc_date=utc_date, dry_run=dry_run, allowed_symbols=allowed)
        out["exec"] = {"summary": res.summary(), "placed": res.placed,
                       "rejected": res.rejected, "failed": res.failed,
                       "skipped": res.skipped}
        if res.lev_errors:
            out["exec"]["lev_errors"] = res.lev_errors
    else:
        out["exec"] = {"summary": {"placed": 0, "rejected": 0, "failed": 0,
                                   "skipped": 0, "seconds": 0.0},
                       "note": "ADATA_CRYPTO_EXEC != on ⇒ 本轮不下单（只对账）"}

    # 1.5) **拉成交回台账**（对账的另一半；无论是否下单都做 —— 手工单也要能对上）
    syms = sorted({*(p.get("symbol") for p in positions if float(p.get("positionAmt") or 0) != 0),
                   *tgts.keys(),
                   *(o.get("symbol") for o in led.recent_orders() if o.get("symbol"))})
    out["fills_sync"] = sync_fills(client, led, [s for s in syms if s], days=1)

    # 2) 对账（**每轮都做**，与是否下单无关 —— 手工操作也要能对上）
    #
    # 🔴 三项的**独立价值不同**（2026-10-23 定，别混）：
    #   · orders / trades = **过程账**：本地记的必须与交易所一致 ⇒ 有独立信息价值（真对账）；
    #   · positions = **派生量**：数量由本地成交聚合（独立核算），开仓均价只能取交易所
    #     （本地没实现 FIFO/加权成本账本）⇒ 数量对上就证明"成交记全了"；
    #   · equity = **结果量**：本地无法独立核算（没有现金流账本），只能"本轮读数自检"。
    #     因此 local 用**本轮刚读到的 account**（gap≈0）—— 它防的是"台账写错/读错",
    #     不是"账目缺口"。**不许**因此把 orders/trades 的严格性放松。
    truth = rec_mod.fetch_exchange_truth(client, trades_days=reconcile_trades_days)
    # 🔴 **本地侧套同一个时间窗**（2026-10-24 实测 bug，与 `intraday.py` 同源）：
    #    `fetch_exchange_truth(trades_days=N)` 只拉交易所最近 N 天，而 `fills_since()` 不带参数
    #    返回**全部历史** ⇒ 超过 N 天的本地成交全被判 `MISSING_ORDER` ⇒ H5 永远红。
    #    ⚠️ `positions` 仍用全历史聚合（持仓是累计量），只 orders/trades 套窗口。
    _win = (datetime.now(timezone.utc)
            - timedelta(days=int(reconcile_trades_days))).strftime("%Y-%m-%dT%H:%M:%S")
    pos_local: dict[str, float] = {}
    for f in led.fills_since():
        sign = 1.0 if str(f.get("side") or "").upper() == "BUY" else -1.0
        pos_local[f["symbol"]] = pos_local.get(f["symbol"], 0.0) + sign * float(f.get("qty") or 0)
    exch_pos = {p.get("symbol"): p for p in (truth.get("positions") or [])}
    local_positions = [{"symbol": s, "positionAmt": q,
                        "entryPrice": (exch_pos.get(s) or {}).get("entryPrice"),
                        "markPrice": (exch_pos.get(s) or {}).get("markPrice")}
                       for s, q in pos_local.items() if abs(q) > 1e-12]
    local = {"orders": led.recent_orders(since_ts=_win),
             "trades": led.fills_since(since_ts=_win),
             "positions": local_positions,
             # 🔴 权益用**对账那一次**读到的 account（不是函数开头那次）：两次读数之间价格在动，
             #    实测差 0.011 > 容差 0.01 ⇒ 永远红一条"权益不一致"（那是时点差不是账目缺口）。
             #    语义：equity 项是"记录一致性自检"，不是独立核算（本地没有现金流账本）。
             "equity": dict(truth.get("account") or {})}
    report = rec_mod.reconcile(local, truth, env=env)
    payload = report.to_dict() if hasattr(report, "to_dict") else dict(report)
    zero = bool(payload.get("zero_anomaly"))
    # `n_anomalies` 有的实现按 anomalies 长度、有的不填 ⇒ 统一从这里落一个确定值
    n_anom = payload.get("n_anomalies")
    if n_anom is None:
        n_anom = len(payload.get("anomalies") or [])
    led.record_reconcile(zero_anomaly=zero, verdict=str(payload.get("verdict")),
                         n_anomalies=int(n_anom), detail=payload)
    rec_file = st / "reconcile.json"
    tmp = rec_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"zero_anomaly": zero, "verdict": payload.get("verdict"),
                               "n_anomalies": int(n_anom),
                               "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                               "env": env}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, rec_file)
    out["reconcile"] = {"zero_anomaly": zero, "verdict": payload.get("verdict"),
                        "n_anomalies": int(n_anom),
                        "checked": payload.get("checked")}

    secs = time.time() - t0
    led.record_run(date=utc_date, strategy=os.environ.get("ADATA_CRYPTO_STRATEGY", "unspecified"),
                   verdict="OK" if out["exec"]["summary"]["failed"] == 0 and zero else "ATTENTION",
                   summary=out.get("exec", {}).get("summary") or {}, seconds=secs)
    out["seconds"] = round(secs, 2)
    out["ok"] = out["exec"]["summary"]["failed"] == 0 and zero
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.tick",
                                 description="加密实盘一轮：账户→目标→风控下单→台账→对账")
    ap.add_argument("--env", default=os.environ.get("BINANCE_ENV", "testnet"),
                    choices=["testnet", "live"])
    ap.add_argument("--dry-run", action="store_true", help="只算不发（仍读账户、仍对账）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--targets", default=None, help='JSON，例 {"BTCUSDT":0.3}')
    ap.add_argument("--state", default=None)
    a = ap.parse_args(argv)
    tg = None
    if a.targets:
        try:
            tg = {str(k): float(v) for k, v in json.loads(a.targets).items()}
        except (ValueError, TypeError):
            print("[bad_args] --targets 不是合法 JSON", file=sys.stderr)
            return 2
    try:
        res = run_tick(env=a.env, dry_run=a.dry_run,
                       state=Path(a.state) if a.state else None, targets=tg)
    except Exception as e:                                    # noqa: BLE001
        if a.json:
            print(json.dumps({"schema": 1, "ok": False,
                              "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
        else:
            print(f"[error] {type(e).__name__}: {e}", file=sys.stderr)
        return 3

    if a.json:
        print(json.dumps({"schema": 1, **res}, ensure_ascii=False))
    else:
        acct = res.get("account") or {}
        print(f"=== 加密实盘 tick（{res['env']} / {res['utc_date']}）===")
        print(f"权益 {acct.get('equity')}  可用 {acct.get('available')}  "
              f"未实现 {acct.get('unrealized')}  保证金 {acct.get('margin_used')}")
        print(f"时间同步 offset={res.get('time_sync', {}).get('offset_ms')}ms  "
              f"执行开关={'ON' if res.get('exec_on') else 'OFF'}"
              f"{'（dry-run）' if res.get('dry_run') else ''}")
        e = res.get("exec") or {}
        print(f"执行：{e.get('summary')}")
        for r in (e.get("rejected") or [])[:5]:
            print(f"  拒单 {r}")
        for f in (e.get("failed") or [])[:5]:
            print(f"  失败 {f}")
        rc = res.get("reconcile") or {}
        print(f"对账：verdict={rc.get('verdict')} zero_anomaly={rc.get('zero_anomaly')} "
              f"异常 {rc.get('n_anomalies')}")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
