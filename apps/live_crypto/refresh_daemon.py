# -*- coding: utf-8 -*-
"""容器内的信号表刷新守护（2026-12-03「一个策略一个容器」）。

## 为什么是一个**长驻进程**而不是 shell 里的 `while; do …; sleep; done`

* shell 循环每个周期 fork 一个 python ⇒ 子进程退出后由 PID 1 回收；而本容器的 PID 1 是
  决策进程（`exec` 进 scheduler，不负责 reap）⇒ 僵尸会一直堆（4 个/小时）。
* 长驻进程只有一个子进程、从不退出，且能自己写**心跳**，让 healthcheck 判"刷新还活着"。

## 心跳（判据：刷新死了必须能被发现）

每轮写 `<state>/refresh_heartbeat.json`：`ts` / `rc` / `t_max` / `seconds` / `db`。
`live_crypto.refresh_health` 读它 + 读信号表 mtime ⇒ 任一超期或上一轮 rc≠0 ⇒ 容器 unhealthy。

## 失败不影响决策（硬要求）

单轮失败**不退出**、不抛：`refresh_signal` 自己的语义就是"失败不替换旧表"，这里再兜一层，
把 rc 记进心跳后继续下一轮。决策进程完全独立（它的读取是原子的 `os.replace`）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from live_crypto import refresh_signal as RS             # noqa: E402


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.refresh_daemon",
                                 description="信号表刷新守护（写心跳，供 healthcheck 判活）")
    ap.add_argument("--generator", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--expect-coins", type=int, default=None)
    ap.add_argument("--interval", type=int,
                    default=int(os.environ.get("ADATA_REFRESH_INTERVAL_S") or 900))
    ap.add_argument("--heartbeat", default="/state/refresh_heartbeat.json")
    ap.add_argument("--cache-db", default="/state/market.duckdb",
                    help="本地最小行情缓存（market_cache 维护，运行期不读 lake）")
    ap.add_argument("--base-kline", default="/opt/adata/data/base_kline_4h.parquet")
    ap.add_argument("--base-metrics", default="/opt/adata/data/base_metrics_4h.parquet")
    ap.add_argument("--once", action="store_true", help="只跑一轮（测试用）")
    a = ap.parse_args(argv)

    hb = Path(a.heartbeat)
    hb.parent.mkdir(parents=True, exist_ok=True)
    print(f"[daemon] 启动：每 {a.interval}s 重算一次 → {a.out}（心跳 {hb}）", flush=True)

    while True:
        t0 = time.time()
        rc = 1
        cache: dict = {}
        try:
            # ① 先把本地最小缓存补到最新（**只读交易所 API，不碰 lake**）
            from live_crypto import market_cache as MC      # noqa: PLC0415
            try:
                # 首启播种（镜像内 parquet → 卷），之后每轮只追加尾巴
                MC.ensure_db(Path(a.cache_db), Path(a.base_kline), Path(a.base_metrics))
                cache = MC.update(Path(a.cache_db))
            except Exception as e:                          # noqa: BLE001
                # 补数失败不影响用旧缓存重算（缓存里已有的数据仍然有效）
                cache = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
                print(f"[daemon] 行情补数失败（用现有缓存继续）：{cache['error']}", flush=True)
            # ② 用缓存重算信号表
            rc = RS.main(["--generator", a.generator, "--out", a.out,
                          "--source-db", a.cache_db] +
                         (["--expect-coins", str(a.expect_coins)] if a.expect_coins else []))
        except BaseException as e:                      # noqa: BLE001 —— 单轮异常不许拖垮守护
            print(f"[daemon] 本轮异常（继续下一轮）：{type(e).__name__}: {e}", flush=True)
            rc = 1
        # 心跳：无论成败都写（成败在 rc 里），healthcheck 据此判"活着"与"上一轮成功"
        try:
            rec = {"ts": _now(), "rc": int(rc), "interval_s": a.interval,
                   "seconds": round(time.time() - t0, 2), "out": a.out,
                   "cache": {k: v for k, v in cache.items()
                             if k in ("added_kline", "added_metrics", "kline_max",
                                      "metrics_max", "error")},
                   "t_max": _t_max(a.out)}
            hb.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        except Exception as e:                          # noqa: BLE001
            print(f"[daemon] 心跳写失败：{type(e).__name__}: {e}", file=sys.stderr, flush=True)
        if a.once:
            return 0 if rc == 0 else 1
        time.sleep(max(5, a.interval))


def _t_max(path: str) -> str | None:
    """读信号表的 t_max（读不到 ⇒ None，不抛）。"""
    try:
        import pandas as pd                             # noqa: PLC0415
        p = Path(path)
        if not p.exists():
            return None
        return str(pd.read_parquet(p, columns=["time"])["time"].max())
    except Exception:                                   # noqa: BLE001
        return None


if __name__ == "__main__":
    sys.exit(main())
