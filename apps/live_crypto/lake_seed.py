# -*- coding: utf-8 -*-
r"""lake_seed.py —— 把 lake 的 K 线搬进实盘 bars 缓存（**只读 lake、只写 cache**）。

## 用途

有些标的的**交易所历史被重置过**：实测 `AIAUSDT` 在 mainnet/testnet 的 4h 都只从
`2026-01-20 08:00Z` 起（1925 根），而 lake `crypto.kline` 里从 `2025-09-18` 起（2666 根）。
对这类标的 `bars_cache.seed()`（走交易所 REST）**永远补不到 2400 根**，
只能从自己的库里搬 —— 本命令就是那条通道。

## 边界（🔴 写死）

* lake 侧 **只读**（`lake_attach(..., ro=True)`）—— 不改 lake、不改事实层、不动原始层；
* 只写 `<state>/magic_work/bars_cache_<interval>.parquet` —— **不碰任何台账**；
* 缓存按 `source` 打标（缺省 `live` = 主网），与生产 bars 源一致；异源行会被 `merge` 丢弃。

## 用法

```bat
:: 补一只（默认取 need.min_bars 根，4h 策略 = 2400 根 = 400 天）
%PY% -m live_crypto.lake_seed --state <隔离 state> --symbols AIAUSDT --interval 4h --json

:: 补多只 + 指定天数
%PY% -m live_crypto.lake_seed --state <state> --symbols "AIAUSDT,RAVEUSDT" --days 420
```

退出码：`0` 有行写入 / `1` 一行都没写（lake 也补不出来）/ `2` 参数错。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.lake_seed",
                                 description="lake → bars 缓存（只读 lake、只写 cache）")
    ap.add_argument("--state", required=True, help="实盘 state 目录（写 magic_work/bars_cache_*.parquet）")
    ap.add_argument("--symbols", required=True, help="逗号分隔（⚠️ PowerShell 里要加引号）")
    ap.add_argument("--interval", default="4h")
    ap.add_argument("--days", type=int, default=0, help="保留天数（缺省 = 够 need.min_bars 的天数）")
    ap.add_argument("--lake", default="crypto")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    from . import bars_cache                                    # noqa: PLC0415

    syms = [s.strip() for s in str(a.symbols).split(",") if s.strip()]
    if not syms:
        print("[bad_args] --symbols 为空", file=sys.stderr)
        return 2
    need = bars_cache.need_for_live(a.interval)
    got = bars_cache.seed_from_lake(syms, state_dir=Path(a.state), interval=a.interval,
                                    need=need, days=(a.days or None), lake=a.lake)
    ok = int(got.get("rows") or 0) > 0
    if a.json:
        print(json.dumps({"schema": 1, "ok": bool(ok), "command": "lake_seed",
                          "data": got}, ensure_ascii=False, default=str))
    else:
        print(("✓ " if ok else "✗ ") + f"lake → cache：{got.get('rows', 0):,} 行 / "
              f"{len(got.get('per_symbol') or {})} 只｜{got.get('range')}")
        for s, n in (got.get("per_symbol") or {}).items():
            print(f"    {s:16s} {n:5d} 根")
        st = got.get("stats") or {}
        print(f"  缓存统计：ok={st.get('ok')} {st.get('detail') or ''}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
