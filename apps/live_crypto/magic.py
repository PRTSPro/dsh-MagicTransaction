# -*- coding: utf-8 -*-
r"""magic.py —— **5m 目标权重**实盘执行器（`crypto_magic_r1_b` 这类多腿策略专用）。

## 为什么需要第三颗引擎（2026-10-27）

现有两颗：

| 引擎 | 口径 | 跑 Magic R1 b 会怎样 |
|:--|:--|:--|
| `tick.py` | **日频**目标权重 | 把 5m 信号压成"当天最后一次" ⇒ 严重失真 |
| `intraday.py` | 5m **事件**（恐慌腿 sl/trail/expiry） | `load_spec()` **不报错**，但只跑恐慌腿 ⇒ **静默丢掉布林上/下轨两条腿（2/3）** |

`crypto_magic_r1_b` 是 **5m 目标权重 + 三条腿**（恐慌反转 / 布林上轨 / 布林下轨），
所以需要这颗：**每根 5m bar 算一次目标权重，与当前持仓比差额下单**。

## 零本地库依赖（2026-10-25 老板问「部署后策略需要的历史数据怎么解决」后的方向）

* 服务器 `ducklake_crypto` **只有 `1d`**（实测），没有 5m；
* 本模块**完全不读 lake**：每轮从币安 `GET /fapi/v1/klines` 拉 `limit=1500` 根
  5m（≈5.2 天），**足够**满足策略 `bars_warmup_bars=600` + `band_w=20`；
* 拉了就写临时 parquet，喂给 `strategy.runner.run_to_parquet` ⇒ **信号逻辑一行不重写**。

## 与回测等价（唯一正确性来源）

```
bars(实时 5m) → StrategyContext → strategy.signals(ctx) → decisions
                                                    ↓ weight_rebalance=True（每根 bar 都出决策）
                                          最新 time 那批 = {symbol: signal × weight}
```
🔴 `weight_rebalance=True` 是必须的：缺省只在**信号边沿**出决策，
而目标权重口径要**每根 bar 都有**目标（否则平不掉、调不了仓）。

## 三条硬口径

1. **只吃已收盘 bar**（`close_time ≤ now`）—— 用未收盘 bar 判信号 = 前视；
2. **`time` 用 bar 的 `open_time`（UTC）**，与回测 bars 表同义；
3 **下单前过 `risk`**，与 `tick.py` / `executor.py` 同一套闸门（不另开口子）。

## 未验证（诚实登记）

* 与回测的**逐笔对拍**尚未跑（`test_magic_parity.py` 待补）——
  本模块先保证"信号算得出、目标权重拿得到、差额下得去"，逐笔等价是下一步；
* `amount` 取币安 klines 的 `quoteVolume`（第 8 列），与 lake 的 `amount` 口径
  需对拍确认（lake 侧是 `close*vol` 还是真实成交额，见 `test_magic_parity.py`）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BAR_MS = 300_000
INTERVAL = "5m"
DEFAULT_LIMIT = 1500          # 币安 klines 单次上限；5.2 天，覆盖 bars_warmup_bars=600


def _root() -> Path:
    """仓根：容器里由 `ADATA_ROOT` 给；本机从 `__file__` 反推（**不写死盘符** —— 路径单一来源，
    判据 = 门禁「跨盘一致性」D1）。本文件位于 `<仓根>/apps/live_crypto/magic.py`。"""
    env = os.environ.get("ADATA_ROOT")
    return Path(env) if env else Path(__file__).resolve().parents[2]


def _state() -> Path:
    return Path(os.environ.get("ADATA_STATE_DIR") or os.environ.get("LIVE_DATA") or ".")


# ────────────────────────── bars：币安 klines → BAR_COLUMNS ──────────────────────────

def klines_to_frame(rows_by_sym: dict[str, list], *, now_ms: int) -> "Any":
    """把 `{symbol: [[openTime, o, h, l, c, vol, closeTime, quoteVol, ...], ...]}`
    转成 `BAR_COLUMNS` 口径的 DataFrame（**只留已收盘 bar**）。

    币安 klines 行格式（USDⓈ-M）：
        [0] openTime  [1] open  [2] high  [3] low  [4] close
        [5] volume    [6] closeTime  [7] quoteAssetVolume  …
    `time` 用 **openTime**（与回测 bars 同义）；`amount` 用 **quoteAssetVolume**。
    """
    import pandas as pd                                # noqa: PLC0415

    recs = []
    for sym, rows in rows_by_sym.items():
        for r in rows or []:
            try:
                close_ms = int(r[6])
                if close_ms > now_ms:               # 🔴 未收盘的不要（前视）
                    continue
                recs.append({
                    "ts_code": sym,
                    "time": datetime.fromtimestamp(int(r[0]) / 1000, tz=timezone.utc)
                            .replace(tzinfo=None),
                    "open": float(r[1]), "high": float(r[2]),
                    "low": float(r[3]), "close": float(r[4]),
                    "vol": float(r[5]), "amount": float(r[7]),
                })
            except (IndexError, TypeError, ValueError):
                continue
    if not recs:
        return pd.DataFrame(columns=["ts_code", "time", "open", "high", "low",
                                     "close", "vol", "amount"])
    df = pd.DataFrame(recs)
    return df.sort_values(["ts_code", "time"], kind="stable").reset_index(drop=True)


# ────────────────────────── 目标权重：跑策略自己的 signals() ──────────────────────────

def targets_from_bars(bars_df, strategy_path: str, work_dir: Path, *,
                      allow_short: bool = True) -> dict:
    """bars → `run_to_parquet(weight_rebalance=True)` → 最新 time 那批目标权重。

    返回 `{"targets": {sym: signed_weight}, "as_of": "YYYY-MM-DDTHH:MM:SS",
           "sizing": "weight", "rows": int, "seconds": float}`。
    """
    apps = _root() / "apps"
    if str(apps) not in sys.path:
        sys.path.insert(0, str(apps))
    import duckdb                                       # noqa: PLC0415
    from strategy.loader import load                    # noqa: PLC0415
    from strategy.runner import run_to_parquet          # noqa: PLC0415

    t0 = time.time()
    work_dir.mkdir(parents=True, exist_ok=True)
    bars_pq = str(work_dir / "bars_magic.parquet")   # DuckDB 不接受 Path 对象
    dec_pq = str(work_dir / "dec_magic.parquet")
    bars_df.to_parquet(bars_pq, index=False)

    strat = load(str(strategy_path))
    run_to_parquet(strat, bars_pq, dec_pq, allow_short=allow_short,
                   weight_rebalance=True)          # 🔴 每根 bar 都出决策

    con = duckdb.connect(":memory:")
    try:
        # 🔴 **目标权重怎么提取**（2026-10-27 实测策略输出后定，别凭直觉写）：
        #    策略 `weight_out` 的语义（`crypto_magic_r1_b.py` 的 sg2 CTE）是
        #        CASE WHEN sig=1 AND lag(sig)=0 THEN w_tgt ELSE 0.000001 END
        #    ⇒ **`1e-06` 是占位**（"这一刻没有新目标"），**不是**真实权重。
        #    而 `signal` 是**持续态**（`sig=1` 连出 N 根 = 持有中）⇒ 真正要的是：
        #      · 最新那根 `signal=1` ⇒ 目标 = 它所在信号段的 `w_tgt`（往回找最近的非占位 weight）
        #      · 最新那根 `signal=0` ⇒ 无目标（平掉）
        #    直接 `signal × weight` 相乘会把占位值当成 0.000001 的目标 ⇒ 静默建出错误仓位。
        latest = con.execute(
            "SELECT max(time) FROM read_parquet(?)", [dec_pq]).fetchone()[0]
        cols = {r[0] for r in con.execute(
            "DESCRIBE SELECT * FROM read_parquet(?)", [dec_pq]).fetchall()}
        size_col = "weight" if "weight" in cols else "frac"
        PLACEHOLDER = 1e-4        # ≤ 这个值一律视为"无目标"
        rows = con.execute(
            "WITH d AS (SELECT * FROM read_parquet(?)),\n"
            "     cur AS (SELECT ts_code, time, signal FROM d\n"
            "             WHERE time = (SELECT max(time) FROM d)),\n"
            f"    real AS (SELECT ts_code, time, {size_col} AS w FROM d\n"
            f"             WHERE abs({size_col}) > {PLACEHOLDER})\n"
            "SELECT c.ts_code, c.signal,\n"
            "       (SELECT r.w FROM real r WHERE r.ts_code = c.ts_code AND r.time <= c.time\n"
            "        ORDER BY r.time DESC LIMIT 1) AS w_src\n"
            "FROM cur c WHERE c.signal IS NOT NULL",
            [dec_pq]).fetchall()
        n_rows = con.execute("SELECT count(*) FROM read_parquet(?)", [dec_pq]).fetchone()[0]
    finally:
        con.close()

    targets: dict[str, float] = {}
    for sym, sig, w_src in rows:
        if int(sig) == 0 or w_src is None:
            continue                          # 无信号 / 该信号段没有真实权重 ⇒ 不设目标
        w = float(sig) * float(w_src)
        if abs(w) > 1e-9:
            targets[sym] = w
    return {"targets": targets, "as_of": str(latest),
            "sizing": "weight" if size_col == "weight" else "frac_legacy",
            "gross": round(sum(abs(v) for v in targets.values()), 6),
            "rows": int(n_rows), "seconds": round(time.time() - t0, 2)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="live_crypto.magic",
        description="5m 目标权重执行器（crypto_magic_r1_b 这类多腿策略）")
    ap.add_argument("--strategy", required=True, help="策略文件路径")
    ap.add_argument("--env", default="testnet", help="testnet | live")
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT,
                    help=f"每只标的拉多少根 5m（默认 {DEFAULT_LIMIT}，币安上限 1500）")
    ap.add_argument("--dry-run", action="store_true", help="只算目标，不下单")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    # 只算目标（本轮先交付这一步；下单在 tick 侧接 executor，见 run_round）
    from .binance_um import UmClient                       # noqa: PLC0415
    from .intraday import fetch_bars, load_spec            # noqa: PLC0415

    spec = load_spec(a.strategy)
    client = UmClient(env=a.env)
    bars_by_sym, meta = fetch_bars(client, spec["symbols"], INTERVAL, limit=a.limit)
    now_ms = int(time.time() * 1000)
    df = klines_to_frame(bars_by_sym, now_ms=now_ms)
    res = targets_from_bars(df, a.strategy, _state() / "magic_work")
    out = {"schema": 1, "ok": True, "strategy": spec["name"], "env": a.env,
           "bars": {"symbols": len(bars_by_sym), "rows": len(df),
                    "errors": len(meta.get("errors") or {}), "limit": a.limit},
           **res}
    if a.json:
        print(json.dumps(out, ensure_ascii=False, default=str))
    else:
        print(f"=== {spec['name']} {INTERVAL} · as_of {res['as_of']} ===")
        print(f"bars {len(df)} 行 / {len(bars_by_sym)} 只（错误 {len(meta.get('errors') or {})}）")
        print(f"目标 {len(res['targets'])} 只  gross={res['gross']}  ({res['seconds']}s)")
        for s, w in sorted(res["targets"].items(), key=lambda x: -abs(x[1]))[:10]:
            print(f"  {s:14s} {w:+.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
