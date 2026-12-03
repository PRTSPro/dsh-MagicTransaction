# -*- coding: utf-8 -*-
"""最小行情缓存（2026-12-03 老板令）：运行期**不依赖 lake**，只维护容器自己的一份小数据。

## 老板原话

「你这个实盘信号应该只需要最小的数据缓存就可以运行呀，为什么要读数据库呢？
 你这部署上实盘，部署到服务器又没有数据库，我整个服务器的容量才 40G。」

## 设计

| 阶段 | 数据来源 | 说明 |
|:--|:--|:--|
| **构建期**（一次性） | lake 离线导出 → 镜像内两份 parquet | `base_kline_4h.parquet` 2.08 MB + `base_metrics_4h.parquet` 2.17 MB |
| **首启** | 镜像内 parquet → 命名卷 `<state>/market.duckdb` | 此后与镜像无关，卷在数据在 |
| **每轮** | 交易所 API 追加尾巴 | 4h kline（`/fapi/v1/klines`）+ 5m 多空账户比与持仓量（`/futures/data/*`） |

## 🔴 硬限制（必须写进文档，别让人以为能无限回溯）

币安的 `/futures/data/globalLongShortAccountRatio` 与 `/futures/data/openInterestHist`
**只保留最近 30 天**。⇒ 基线只能靠构建期那份快照；**断更超过 30 天就补不回来**
（要么重新构建镜像，要么接受缺口）。kline 是常规 K 线接口，可以往前补。

## 口径（与生成器 `load()` 同一口径）

* kline：`symbol, ts, high, low, close`，`freq='4h'`，10 币；
* metrics：每 `(symbol, 240min 桶)` 取该桶**最后一条 5m** 的
  `count_long_short_ratio` / `sum_open_interest`（等价于生成器的 `arg_max(x, ts)`）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SYMS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
        "DOGEUSDT", "ADAUSDT", "LINKUSDT", "NEARUSDT", "ZECUSDT"]
FAPI = "https://fapi.binance.com"
BUCKET_MIN = 240
DEFAULT_BASE_KLINE = "/opt/adata/data/base_kline_4h.parquet"
DEFAULT_BASE_METRICS = "/opt/adata/data/base_metrics_4h.parquet"
DEFAULT_DB = "/state/market.duckdb"


def _proxies() -> dict | None:
    p = (os.environ.get("ADATA_CRYPTO_PROXY") or "").strip()
    if not p or p.lower() == "direct":
        return None
    return {"http": p, "https": p}


def _get(path: str, **params) -> Any:
    import requests                                        # noqa: PLC0415
    r = requests.get(FAPI + path, params=params, proxies=_proxies(), timeout=30)
    r.raise_for_status()
    return r.json()


def _dt(ms: int) -> datetime:
    return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).replace(tzinfo=None)


def fetch_klines_4h(sym: str, start_ms: int, end_ms: int) -> list[tuple]:
    out: list[tuple] = []
    cur = start_ms
    while cur < end_ms:
        raw = _get("/fapi/v1/klines", symbol=sym, interval="4h",
                   startTime=cur, endTime=end_ms, limit=1500)
        if not raw:
            break
        out.extend((sym, _dt(k[0]), float(k[2]), float(k[3]), float(k[4])) for k in raw)
        nxt = int(raw[-1][0]) + BUCKET_MIN * 60_000
        if nxt <= cur or len(raw) < 1500:
            break
        cur = nxt
    return out


def fetch_stats(sym: str, start_ms: int, end_ms: int) -> list[tuple]:
    """5m 的 OI + 多空账户比合并成 `(symbol, ts, lsr, oi)`；按 41h 窗口翻页。"""
    oi: dict[int, float] = {}
    lsr: dict[int, float] = {}
    step = 500 * 5 * 60_000
    cur = start_ms
    while cur < end_ms:
        win_end = min(cur + step - 1, end_ms)
        for d in _get("/futures/data/openInterestHist", symbol=sym, period="5m",
                      startTime=cur, endTime=win_end, limit=500):
            oi[int(d["timestamp"])] = float(d["sumOpenInterest"])
        for d in _get("/futures/data/globalLongShortAccountRatio", symbol=sym, period="5m",
                      startTime=cur, endTime=win_end, limit=500):
            lsr[int(d["timestamp"])] = float(d["longShortRatio"])
        cur = win_end + 1
    return [(sym, _dt(ts), lsr[ts], oi[ts]) for ts in sorted(set(oi) & set(lsr))]


def _bucket_last(rows: list[tuple]) -> list[tuple]:
    """把 5m 行压成"每 4h 桶最后一条"（与生成器 arg_max 口径逐值相同）。"""
    best: dict[tuple, tuple] = {}
    for sym, ts, lsr, oi in rows:
        b = ts.replace(minute=0, second=0, microsecond=0)
        b = b - timedelta(minutes=b.minute % BUCKET_MIN)
        key = (sym, b)
        if key not in best or ts > best[key][1]:
            best[key] = (sym, ts, lsr, oi)
    return list(best.values())


def ensure_db(db: Path, base_k: Path, base_m: Path) -> tuple[int, int]:
    """建库 + 首启用镜像内 parquet 播种。返回 (kline 行数, metrics 行数)。"""
    import duckdb                                          # noqa: PLC0415
    db.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db))
    try:
        con.execute("""CREATE TABLE IF NOT EXISTS kline(
                         symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,
                         high DOUBLE, low DOUBLE, close DOUBLE)""")
        con.execute("""CREATE TABLE IF NOT EXISTS metrics_5m(
                         symbol VARCHAR, ts TIMESTAMP,
                         count_long_short_ratio DOUBLE, sum_open_interest DOUBLE)""")
        nk = con.execute("SELECT count(*) FROM kline").fetchone()[0]
        nm = con.execute("SELECT count(*) FROM metrics_5m").fetchone()[0]
        if nk == 0 and base_k.exists():
            con.execute(f"INSERT INTO kline SELECT symbol, '4h', ts, high, low, close "
                        f"FROM read_parquet('{base_k.as_posix()}')")
            nk = con.execute("SELECT count(*) FROM kline").fetchone()[0]
        if nm == 0 and base_m.exists():
            con.execute(f"INSERT INTO metrics_5m SELECT symbol, ts, count_long_short_ratio, "
                        f"sum_open_interest FROM read_parquet('{base_m.as_posix()}')")
            nm = con.execute("SELECT count(*) FROM metrics_5m").fetchone()[0]
        return int(nk), int(nm)
    finally:
        con.close()


def update(db: Path, *, lookback_days: float = 3.0) -> dict:
    """从交易所追加尾巴（只追加比库里更新的行）。"""
    import duckdb                                          # noqa: PLC0415
    con = duckdb.connect(str(db))
    try:
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        kmax = con.execute("SELECT max(ts) FROM kline").fetchone()[0]
        mmax = con.execute("SELECT max(ts) FROM metrics_5m").fetchone()[0]
        # 起点：库里最大值（没有则回看 lookback_days）；
        # 多留 1 个桶的重叠，靠 "> max" 去重，避免边界漏一条
        k_from = int(((kmax or (datetime.now(timezone.utc).replace(tzinfo=None)
                                - timedelta(days=lookback_days)))
                      ).replace(tzinfo=timezone.utc).timestamp() * 1000) - BUCKET_MIN * 60_000
        m_from = int(((mmax or (datetime.now(timezone.utc).replace(tzinfo=None)
                                - timedelta(days=lookback_days)))
                      ).replace(tzinfo=timezone.utc).timestamp() * 1000) - 5 * 60_000
        nk = nm = 0
        for sym in SYMS:
            rows = [r for r in fetch_klines_4h(sym, k_from, now_ms)
                    if kmax is None or r[1] > kmax]
            if rows:
                con.executemany("INSERT INTO kline VALUES (?,?,?,?,?,?)",
                                [(r[0], "4h", r[1], r[2], r[3], r[4]) for r in rows])
                nk += len(rows)
            srows = _bucket_last([r for r in fetch_stats(sym, m_from, now_ms)
                                  if mmax is None or r[1] > mmax])
            if srows:
                con.executemany("INSERT INTO metrics_5m VALUES (?,?,?,?)", srows)
                nm += len(srows)
        return {"added_kline": nk, "added_metrics": nm,
                "kline_max": str(con.execute("SELECT max(ts) FROM kline").fetchone()[0]),
                "metrics_max": str(con.execute("SELECT max(ts) FROM metrics_5m").fetchone()[0]),
                "rows_kline": con.execute("SELECT count(*) FROM kline").fetchone()[0],
                "rows_metrics": con.execute("SELECT count(*) FROM metrics_5m").fetchone()[0]}
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.market_cache",
                                 description="最小行情缓存（本地卷；构建期播种 + API 追加）")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--base-kline", default=DEFAULT_BASE_KLINE)
    ap.add_argument("--base-metrics", default=DEFAULT_BASE_METRICS)
    ap.add_argument("--no-update", action="store_true", help="只播种/只报读数，不拉 API")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    t0 = time.time()
    out: dict[str, Any] = {"schema": 1, "ok": False, "db": a.db}
    try:
        nk, nm = ensure_db(Path(a.db), Path(a.base_kline), Path(a.base_metrics))
        out.update(seeded_kline=nk, seeded_metrics=nm)
        if not a.no_update:
            out.update(update(Path(a.db)))
        out["ok"] = True
        out["size_mb"] = round(Path(a.db).stat().st_size / 1024 / 1024, 2)
        out["seconds"] = round(time.time() - t0, 2)
        print(json.dumps(out, ensure_ascii=False) if a.json else
              f"缓存 OK｜kline {out.get('rows_kline', nk):,} 到 {out.get('kline_max')}｜"
              f"metrics {out.get('rows_metrics', nm):,} 到 {out.get('metrics_max')}｜"
              f"{out['size_mb']} MB｜{out['seconds']}s")
        return 0
    except Exception as e:                                  # noqa: BLE001
        out["reason"] = f"{type(e).__name__}: {str(e)[:300]}"
        out["seconds"] = round(time.time() - t0, 2)
        print(json.dumps(out, ensure_ascii=False) if a.json else f"缓存 FAIL｜{out['reason']}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
