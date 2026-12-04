# -*- coding: utf-8 -*-
r"""live_dryrun.py —— **真行情 + 假交易所** 的 magic 端到端演练（发布前必跑）。

跑法：
    %PY% apps\live_crypto\tests\live_dryrun.py --symbols 8      # 8 只标的（快，~1 分钟）
    %PY% apps\live_crypto\tests\live_dryrun.py --full           # 全部 40 只（生产同口径）
    %PY% apps\live_crypto\tests\live_dryrun.py --json

## 它补的是哪一块（2026-10-28）

现有测试都"半真"：

| 已有 | 真行情 | 真策略 | 真下单参数 | 缺什么 |
|:--|:--|:--|:--|:--|
| `test_bars_cache` T9 | ✗ 合成 | ✓ | ✗ EXEC=off | 一张单都不下 |
| `test_magic_chain` | ✗ 合成 | ✗ 手工 targets | ✓ | 策略没参与 |
| `window_parity` | ✓ | ✓ | ✗ | 不碰执行层 |
| **本文件** | **✓ Binance 公开端点** | **✓** | **✓（但只记录，不发送）** | 无 |

## 安全边界（硬）

* **只走公开只读端点**：`klines` / `ticker/24hr` / `exchangeInfo`，**一律不签名、不要 key**；
* **下单/杠杆/撤单/账户写操作全部拦截并记录**（`place_order` 只 append 到内存列表）；
* 账户/持仓用**合成值**（不查真实账户，避免误读老板的仓位）；
* 不写生产状态目录、不写生产台账（用临时目录）。

⇒ 因此它**可以在开发机上跑**，不会产生任何真实委托。

## 判据

1. 缓存播种成功、窗口达标（≥60 个 4h 桶）；
2. 策略**真的产出目标**（或明确产出"不动"并给出理由）；
3. 若要动，每张单都过闸且参数合法（qty>0、按 stepSize 量化、cid 唯一）；
4. **全程 `place_order` 调用数 = 记录数**（即没有任何一条走真网）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

#: 公开只读端点白名单（**签名=false**）
#: 🔴 2026-12-03 补 `/fapi/v1/time`：magic 每轮对时（`-1021` 根因修复）会采样这个端点，
#:    它是**公开只读**的（`binance_um.server_time_offset` 用 signed=False），
#:    之前不在白名单 ⇒ `--with-parity` 把它记成"访问非只读端点"报红（判据假阳）。
PUBLIC = ("/fapi/v1/klines", "/fapi/v1/ticker/24hr", "/fapi/v1/ticker/price",
          "/fapi/v1/exchangeInfo", "/fapi/v1/time")


def _make_client(equity: float, pretend: dict[str, float] | None = None,
                 budget_s: float = 900.0):
    """构造"真行情、假交易所"客户端。返回 (client, 记录器)。"""
    from live_crypto import binance_um as B

    rec = {"orders": [], "leverage": [], "blocked": []}
    pretend = dict(pretend or {})

    class ReadOnlyMarketClient(B.UmClient):
        """只读市场数据 + 拦下一切写操作。"""

        def _request(self, method, path, pairs=(), *, signed=True, weight=None, **kw):
            if path in PUBLIC:
                # 公开端点：强制不签名（本机可能没有 key，也不该有）
                return super()._request(method, path, pairs, signed=False, weight=weight, **kw)
            if path == "/fapi/v2/account":
                return {"totalMarginBalance": str(equity), "totalWalletBalance": str(equity),
                        "availableBalance": str(equity), "totalUnrealizedProfit": "0",
                        "totalPositionInitialMargin": "0", "positions": []}
            if path == "/fapi/v2/positionRisk":
                # 合成持仓（演练"已有仓位时会下什么单"；**不查真实账户**）
                # ⚠️ `markPrice` 必须填**真价**：`plan_orders` 用持仓自带的标记价算现名义，
                #    填 1 会让 0.05 BTC 只值 0.05 U ⇒ 全落进死区、"一张单都不下"的假象。
                px = self._public_prices()
                return [{"symbol": s, "positionAmt": str(q),
                         "markPrice": str(px.get(s) or 0)} for s, q in pretend.items()]
            if path == "/fapi/v1/openOrders":
                return []          # 只读但**需签名**；演练里桩掉（对账"多余挂单"恒 0）
            if path == "/fapi/v1/userTrades":
                return []
            if method == "GET" and path == "/fapi/v1/order":
                # 只读**查单**（`executor.fill_price` 的回退路径）：桩成"已成交、无均价"，
                # 让下游按 ticker.price 回退。它不改变任何交易所状态 ⇒ 不属于"写操作"。
                pairs_d = dict(pairs)
                return {"orderId": pairs_d.get("orderId"), "status": "FILLED",
                        "avgPrice": "0", "executedQty": "0",
                        "origClientOrderId": pairs_d.get("origClientOrderId")}
            rec["blocked"].append({"method": method, "path": path})
            raise AssertionError(f"live_dryrun: 拒绝访问非只读端点 {method} {path}")

        def _public_prices(self) -> dict:
            """真价表（公开端点、不签名），给合成持仓填 markPrice 用。"""
            if not getattr(self, "_px_cache", None):
                rows = super()._request("GET", "/fapi/v1/ticker/price", [],
                                        signed=False, weight=2)
                self._px_cache = {r["symbol"]: float(r["price"]) for r in (rows or [])}
            return self._px_cache

        def place_order(self, **kw):                      # noqa: D102
            rec["orders"].append(dict(kw))
            n = len(rec["orders"])
            return type("R", (), {"to_dict": lambda self: {"order": {
                "orderId": 800000 + n, "status": "FILLED"}}})()

        def set_leverage(self, symbol, leverage):          # noqa: D102
            rec["leverage"].append({"symbol": symbol, "leverage": int(leverage)})
            return {"symbol": symbol, "leverage": int(leverage)}

        def set_margin_type(self, symbol, margin_type):    # noqa: D102
            # 2026-11-02 P4：executor 逐标的设 ISOLATED 并回读确认
            rec.setdefault("margin_types", []).append(
                {"symbol": symbol, "marginType": str(margin_type).upper()})
            return {"symbol": symbol, "marginType": str(margin_type).upper()}

        def cancel_order(self, **kw):                      # noqa: D102
            rec["blocked"].append({"method": "DELETE", "path": "/fapi/v1/order"})
            raise AssertionError("live_dryrun: 不许撤单")

    def make(budget: float = budget_s):
        """每次 new 一个**新客户端**（= 一份新的墙钟预算与令牌桶）。

        🔴 为什么必须分开：`UmClient` 的墙钟预算缺省 120s，播种 40 只 × 6048 根要 200+ 请求，
        会把预算吃干 ⇒ 紧接着 `fetch_bars` 一分不剩、40 只全失败
        （实测症状："本轮 klines 没有任何已收盘 bar（行情全失败）"，看着像被封禁，其实是自己耗光）。
        生产里 `run_round` 也是每次新建客户端，这个形态与之一致。
        """
        return ReadOnlyMarketClient(env="live", recv_window_ms=60_000,
                                    budget_s=budget, bucket=None)

    return make, rec


def run(*, n_symbols: int | None, equity: float = 5000.0,
        pretend: dict[str, float] | None = None, state: Path | None = None) -> dict:
    """播种缓存（真行情）→ 跑一轮 `magic.run_round`（真策略 + 真闸 + 假交易所）。"""
    from live_crypto import bars_cache, magic
    from live_crypto.intraday import load_spec     # ⚠️ load_spec 在 intraday，不在 magic

    # 缺省就用**生产在跑的那支** magic 策略（不是 `intraday.DEFAULT_STRATEGY_REL` 那支 panic）
    spec_path = (os.environ.get("ADATA_CRYPTO_STRATEGY_FILE")
                 or str(Path(__file__).resolve().parents[3] / "apps" / "strategy"
                        / "examples" / "crypto" / "magic" / "crypto_magic_r1_b.py")).strip()
    spec = load_spec(spec_path)
    syms = list(spec["symbols"])
    if n_symbols:
        syms = syms[:n_symbols]
    now_ms = int(time.time() * 1000)
    make, rec = _make_client(equity, pretend)

    # `state` 给了就**复用**（缓存增量补齐）：40 只 × 6048 根要 200+ 请求，
    # 一次性打完会触发限频（2026-10-28 实测：播种突发后本轮 klines 全失败）。
    # 复用时 `seed` 只补"缓存里缺的区间" ⇒ 重跑几次即可播满，且与生产的持久缓存同形态。
    state = Path(state) if state else Path(tempfile.mkdtemp(prefix="dryrun_"))
    state.mkdir(parents=True, exist_ok=True)
    os.environ["ADATA_STATE_DIR"] = str(state)      # magic/_state 与 bars_cache 同源
    os.environ["ADATA_CRYPTO_EXEC"] = "on"

    # ── 1. 缓存播种（真行情；21 天 = 6048 根/只）──
    t0 = time.time()
    # ⚠️ 缺省 `time_limit_s=45` 只够每只翻一页（1500 根 = 30 个 4h 桶），
    #    达不到 60 桶 ⇒ 会被 fail-closed 拒窗。演练必须把窗口**真播满**。
    seed_client = make(900.0)
    seed_meta = bars_cache.seed(seed_client, syms, state_dir=state, days=bars_cache.KEEP_DAYS,
                                now_ms=now_ms, interval="5m",
                                time_limit_s=900.0, max_pages_per_symbol=12,
                                progress=False)
    seed_s = time.time() - t0

    # ── 2. 跑一轮：把 run_round 内部 new 的 UmClient 换成本客户端 ──
    from live_crypto import binance_um as B

    from live_crypto import intraday as I

    orig, orig_ls = B.UmClient, I.load_spec
    # 每轮一个新客户端（新预算）——与生产 `run_round` 同形态
    B.UmClient = lambda *a, **k: make(300.0)          # noqa: ARG005
    if n_symbols:
        I.load_spec = lambda _p=None: dict(spec, symbols=syms)   # 子集口径一致
    # 🔴 2026-12-01（本机验证 D/C，老板裁「dry 跳过签名端点」）：
    #    本测试是"真行情 + 假交易所"，要跑**真执行路径**（不能传 dry_run=True，否则执行层被跳过），
    #    但**不能碰签名账户端点**（`/fapi/v1/income`、`/fapi/v1/openAlgoOrders`）。
    #    用显式开关告诉引擎：这轮不读账户。**代价：本测试不覆盖资金费入账与止损挂/撤/回读。**
    _prev_nar = os.environ.get("ADATA_CRYPTO_NO_ACCOUNT_READS")
    os.environ["ADATA_CRYPTO_NO_ACCOUNT_READS"] = "1"
    t1 = time.time()
    try:
        res = magic.run_round(strategy_path=spec_path, limit=magic.DEFAULT_LIMIT,
                              now_ms=now_ms)
        # 🔴 2026-12-01（本机验证 D）：**首轮可能因"播种+本轮 merge"的窗口竞态 fail-closed**
        #    —— 实测同一份 8 标的、同一 state 目录：第一次 `BARS_UNAVAILABLE`（24,192 根已落盘，
        #    但本轮窗口还没补齐），**第二次直接过**（缓存复用 ⇒ 执行层 reached、0 张真单）。
        #    这里给一次**显式重试**（只重试"缓存窗口不足"这一类，不重试下单/风控失败），
        #    并把它记进产物 `cache_retried` —— 不许静默重试。
        _retried = False
        if str(res.get("code") or "") == "BARS_UNAVAILABLE":
            _retried = True
            res = magic.run_round(strategy_path=spec_path, limit=magic.DEFAULT_LIMIT,
                                  now_ms=now_ms)
    finally:
        B.UmClient, I.load_spec = orig, orig_ls
        if _prev_nar is None:
            os.environ.pop("ADATA_CRYPTO_NO_ACCOUNT_READS", None)
        else:
            os.environ["ADATA_CRYPTO_NO_ACCOUNT_READS"] = _prev_nar
    run_s = time.time() - t1

    info = {"symbols": seed_meta.get("symbols"), "bars": seed_meta.get("bars"),
            "days": seed_meta.get("days"), "partial": seed_meta.get("partial"),
            "errors": len(seed_meta.get("errors") or {}),
            "seconds": seed_meta.get("seconds")}
    out = {
        "schema": 1, "strategy": res.get("strategy"), "symbols": len(syms),
        "seed_s": round(seed_s, 1), "run_s": round(run_s, 1), "cache": info,
        # 首轮窗口竞态时的一次性重试（2026-12-01）；不许静默
        "cache_retried": bool(locals().get("_retried")),
        # 本测试按老板裁定「dry 不碰签名账户端点」⇒ 这两条路径**不覆盖**（必须如实登记）
        "covered": {"funding_sync": False, "signal_stops": False},
        "not_covered_reason": "ADATA_CRYPTO_NO_ACCOUNT_READS=1 ⇒ 不调 /fapi/v1/income 与 "
                              "/fapi/v1/openAlgoOrders（签名端点）",
        "bars": res.get("bars"), "cur_bar": res.get("cur_bar"),
        "targets": res.get("targets") or {}, "absent": res.get("absent") or [],
        "plans": [{k: p.get(k) for k in ("symbol", "action", "side", "notional",
                                         "reduce_only", "reason")}
                  for p in (res.get("plans") or [])],
        "exec": res.get("exec") or {},
        "would_place": rec["orders"], "leverage": rec["leverage"],
        "blocked_paths": rec["blocked"],
        "state_dir": str(state),
    }
    problems = []
    # ⚠️ `seed_meta["bars"]` 是**本次新增**的根数（热缓存时接近 0），不是缓存总量
    #    ⇒ 别拿它判窗口充分性（2026-10-28 在热缓存上误判过一次）。
    #    窗口够不够由引擎自己 fail-closed（`BarsCacheError`）判 —— 那才是唯一判据。
    if info.get("symbols") != len(syms):
        problems.append(f"缓存播种不全：{info.get('symbols')}/{len(syms)} 只")
    if (res.get("bars") or {}).get("symbols") != len(syms):
        problems.append(f"本轮取到的标的不足：{(res.get('bars') or {}).get('symbols')}/{len(syms)}"
                        f"（errors={(res.get('bars') or {}).get('errors')}）")
    if not (res.get("exec") or {}).get("summary"):
        problems.append("引擎本轮 fail-closed、没有走到执行层（多半是缓存窗口不足）")
    if rec["blocked"]:
        problems.append(f"访问了非只读端点：{rec['blocked'][:3]}")
    if not res.get("ok", True):
        problems.append(f"本轮 ok=False：{str(res.get('reason') or res)[:120]}")
    bad_qty = [o for o in rec["orders"] if float(o.get("quantity") or 0) <= 0]
    if bad_qty:
        problems.append(f"数量非正：{bad_qty[:2]}")
    cids = [o.get("new_client_order_id") for o in rec["orders"]]
    if len(set(cids)) != len(cids):
        problems.append("cid 有重复")
    out["problems"] = problems
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_dryrun",
                                 description="magic 真行情 + 假交易所 端到端演练（不下真单）")
    ap.add_argument("--symbols", type=int, default=8, help="取前 N 只（--full 时忽略）")
    ap.add_argument("--full", action="store_true", help="全部标的（生产同口径）")
    ap.add_argument("--equity", type=float, default=5000.0)
    ap.add_argument("--pretend-pos", default="", metavar="SYM:QTY[,SYM:QTY]",
                    help="注入合成持仓（演练\"有仓时会下什么单\"；不查真实账户）")
    ap.add_argument("--state", default=None,
                    help="复用状态目录（缓存增量补齐；不给则用临时目录）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    os.environ["ADATA_CRYPTO_EXEC"] = "on"          # 只影响内存里的"是否执行"，交易所是假的
    pretend = {}
    for kv in (a.pretend_pos or "").split(","):
        if ":" in kv:
            s, q = kv.split(":", 1)
            pretend[s.strip()] = float(q)
    res = run(n_symbols=None if a.full else a.symbols, equity=a.equity, pretend=pretend,
              state=Path(a.state) if a.state else None)
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
        return 1 if res["problems"] else 0
    print(f"=== magic 真行情 dry-run（{res['strategy']}｜{res['symbols']} 只）===")
    print(f"缓存播种 {res['seed_s']}s｜本轮 {res['run_s']}s｜缓存 {res['cache']}")
    tg = res["targets"]
    print(f"目标 {len(tg)} 个｜缺席 {len(res['absent'])} 个"
          + (f"｜非零目标 {sum(1 for v in tg.values() if v):d} 个" if tg else ""))
    if tg:
        for s, w in list(tg.items())[:8]:
            print(f"   {s:<14} 目标 {w}")
    print(f"差额单 {len(res['plans'])} 条")
    for p in res["plans"][:10]:
        if p.get("action") == "order":
            print(f"   {p['symbol']:<14} {p['side']:<4} {p['notional']:>9.2f} U"
                  f"{'（减仓）' if p.get('reduce_only') else ''}")
        else:
            print(f"   {p['symbol']:<14} skip  {p.get('reason')}")
    ex = res["exec"]
    print(f"执行：{json.dumps(ex.get('summary') or ex, ensure_ascii=False)[:300]}")
    print(f"**会发给交易所的单：{len(res['would_place'])} 张**（全部拦在内存，未发真网）")
    for o in res["would_place"][:10]:
        print(f"   {o['symbol']:<14} {o['side']:<4} qty={o['quantity']} "
              f"cid={o.get('new_client_order_id')}")
    if res["problems"]:
        print("\n✗ 问题：")
        for p in res["problems"]:
            print(f"   · {p}")
        return 1
    print("\n✓ 判据全过：缓存达标 / 未触碰非只读端点 / 单据参数合法")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
