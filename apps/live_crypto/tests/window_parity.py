# -*- coding: utf-8 -*-
r"""window_parity.py —— **magic 窗口充分性对拍**（DEF-20261027-14 的常驻判据）。

## 判什么

实盘 magic 引擎喂给策略的 bars 是**有界窗口**（`bars_cache.KEEP_DAYS=21` 天 ≈ 6048 根 5m），
而回测/长窗口喂的是更长的一段。策略的 4h 腿要 **60 个 4h 桶 = 2880 根** 才算出 `amt60b`，
**窗口长短会改变信号** —— 这正是 DEF-20261027-14（实盘只跑 1/3 条腿、整段丢信号）。

本工具在一份**真实 5m 数据**上，把同一个策略分别喂：
* 长窗口（`--long 15000` 根，当地面真值）；
* 缓存窗口（`--cache 6048` 根 = 生产 `KEEP_DAYS`）；
* 老窗口（`--old 999` 根 = 缺陷前口径）；
在**多个窗口终点**（`--scan`）上逐 bar 比 `signal` / `weight`。

## 判据（怎么读）

* **缓存窗口**：剔除预热段（前 `60×48` 根）后 **signal 不一致必须 = 0**；
  > 0 ⇒ 窗口不够长 ⇒ 实盘信号与回测分叉 ⇒ **rc=1**。
* **老窗口**：整窗都是预热 ⇒ 4h 腿结构性算不出来；它对拍出差异是**预期**的
  （用来证明本判据真的敏感，不是"两边都空"的假绿）。

## 用法

    %PY% apps\live_crypto\tests\window_parity.py            # 默认 5 个扫描点
    %PY% apps\live_crypto\tests\window_parity.py --scan 1   # 只看最新一点（快）
    %PY% apps\live_crypto\tests\window_parity.py --json

⚠️ 需要本地 `ducklake_crypto.kline(freq='5m')` 有数据 ⇒ **不进快档门禁**（在 `run_all --with-parity`）。
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "v2"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BAR = 300_000
#: 策略 `amt60b` 需要 60 个 4h 桶 ⇒ 前 2880 根整段是预热，不可比
WARM = 60 * 48
#: 生产策略文件（与 `magic.DEFAULT_*` 同源口径：显式写死，避免依赖环境变量）
MAGIC_REL = "apps/strategy/examples/crypto/magic/crypto_magic_r1_b.py"


def _magic_path() -> Path:
    return Path(__file__).resolve().parents[3] / MAGIC_REL


def load_real(syms: list[str], n_bars: int):
    """从本地 crypto lake 读 5m bars，取**交集时间轴**（各标的水位不齐时必须取交集）。"""
    import duckdb

    from lakedb import lake_attach

    con = duckdb.connect()
    lake_attach(con, "crypto", ro=True, use=True)
    q = ",".join("'%s'" % s for s in syms)
    rows = con.execute(
        f"SELECT symbol, ts, open, high, low, close FROM crypto.kline "
        f"WHERE freq='5m' AND symbol IN ({q}) ORDER BY symbol, ts").fetchall()
    con.close()
    by: dict[str, list[dict]] = {}
    for sym, ts, o, h, lo, c in rows:
        t = int(ts.replace(tzinfo=timezone.utc).timestamp() * 1000)
        by.setdefault(sym, []).append({"t": t, "o": float(o), "h": float(h),
                                       "l": float(lo), "c": float(c), "v": 0.0,
                                       "ct": t + BAR - 1, "amt": 0.0})
    common: set[int] | None = None
    for bs in by.values():
        tset = {b["t"] for b in bs}
        common = tset if common is None else (common & tset)
    times = sorted(common or [])[-n_bars:]
    keep = set(times)
    out = {s: [b for b in bs if b["t"] in keep] for s, bs in by.items()}
    return {s: bs for s, bs in out.items() if len(bs) == len(times)}, times


def decisions(bars: dict, times: list[int]) -> dict:
    """跑的**就是生产那一套**（`klines_to_frame` → parquet → `run_to_parquet`）。"""
    from strategy.loader import load
    from strategy.runner import run_to_parquet

    from live_crypto.magic import klines_to_frame

    df = klines_to_frame(bars, now_ms=times[-1] + BAR)
    with tempfile.TemporaryDirectory() as d:
        bp, dp = Path(d) / "b.parquet", Path(d) / "d.parquet"
        df.to_parquet(bp, index=False)
        run_to_parquet(load(str(_magic_path())), str(bp), str(dp),
                       allow_short=False, weight_rebalance=True)
        import duckdb

        con = duckdb.connect()
        rows = con.execute("SELECT ts_code, time, signal, weight FROM read_parquet(?)",
                           [str(dp)]).fetchall()
        con.close()
    return {(r[0], str(r[1])): (int(r[2] or 0), r[3]) for r in rows}


def _slice(bars: dict, times: list[int], n: int):
    sub_t = times[-n:]
    ks = set(sub_t)
    return {s: [b for b in bs if b["t"] in ks] for s, bs in bars.items()}, sub_t


def compare_window(base: dict, bars: dict, times: list[int], n: int) -> dict:
    sub_b, sub_t = _slice(bars, times, n)
    v = decisions(sub_b, sub_t)
    keys = [k for k in v if k in base]
    cut = None
    if n > WARM:
        c_ms = sorted(sub_t)[WARM]
        cut = str(datetime.fromtimestamp(c_ms / 1000, tz=timezone.utc).replace(tzinfo=None))
        keys = [k for k in keys if k[1] >= cut]
    diff = [k for k in keys if base[k][0] != v[k][0]]
    wdiff = [k for k in keys if base[k][0] == v[k][0]
             and (base[k][1] or 0) != (v[k][1] or 0)]
    def _iso(ms: int) -> str:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")

    return {"window": n, "start": _iso(sub_t[0]), "end": _iso(sub_t[-1]),
            "warm_cut": cut, "comparable": len(keys),
            "n_signal_true": sum(1 for k in keys if base[k][0] == 1),
            "diff_signal": len(diff), "diff_weight": len(wdiff),
            "examples": [{"symbol": k[0], "bar": k[1], "long": base[k], "this": v[k]}
                         for k in diff[:5]]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="window_parity",
                                 description="magic 窗口充分性对拍（DEF-20261027-14）")
    ap.add_argument("--long", type=int, default=15000, help="长窗口根数（基准）")
    ap.add_argument("--cache", type=int, default=6048, help="缓存窗口根数（生产 = 21 天）")
    ap.add_argument("--old", type=int, default=999, help="老窗口根数（缺陷前口径，作证伪）")
    ap.add_argument("--scan", type=int, default=5, help="扫描点个数（窗口终点从末尾往前退）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    from live_crypto import intraday as I

    spec = I.load_spec(str(_magic_path()))
    bars, times = load_real(spec["symbols"], a.long)
    if len(times) < a.long // 2:
        print(f"[bad_args] 真实 5m 交集只有 {len(times)} 根（要 {a.long}）—— 数据不够，本判据没法判",
              file=sys.stderr)
        return 2
    base = decisions(bars, times)
    step = max(1, (len(times) - a.cache - 1) // max(1, a.scan - 1)) if a.scan > 1 else 0
    rows = []
    for i in range(a.scan):
        end = len(times) - i * step
        if end < a.cache:
            break
        tt = times[:end]
        for n in (a.cache, a.old):
            if n <= len(tt):
                rows.append(compare_window(base, bars, tt, n))

    cache_bad = sum(r["diff_signal"] for r in rows if r["window"] == a.cache)
    old_bad = sum(r["diff_signal"] for r in rows if r["window"] == a.old)
    ok = cache_bad == 0
    res = {"schema": 1, "strategy": spec["name"], "long": a.long,
           "bars": len(times), "symbols": len(bars),
           "base_signal_true": sum(1 for v in base.values() if v[0] == 1),
           "rows": rows, "cache_diff_total": cache_bad, "old_diff_total": old_bad,
           "ok": ok}
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
        return 0 if ok else 1

    print(f"=== magic 窗口充分性对拍（{spec['name']}）===")
    print(f"真实 5m 交集 {len(times)} 根 × {len(bars)} 只；长窗基准 signal=1 共 "
          f"{res['base_signal_true']} 行")
    print(f"{'窗口':<8}{'区间':<44}{'预热剔除':<22}{'可比':>7}{'sig=1':>7}{'不一致':>7}")
    for r in rows:
        print(f"{r['window']:<8}{r['start'][:16]}~{r['end'][:16]:<27}"
              f"{(r['warm_cut'] or '无(整窗预热)')[:20]:<22}"
              f"{r['comparable']:>7}{r['n_signal_true']:>7}{r['diff_signal']:>7}")
    if ok:
        print(f"\n✓ 缓存窗口（{a.cache} 根）在全部扫描点上 signal 不一致 = 0"
              f"（老窗口 {a.old} 根 = {old_bad} 条，符合预期：作证伪用）")
    else:
        print(f"\n✗ 缓存窗口出现 {cache_bad} 条 signal 不一致 ⇒ 窗口不够长，实盘与回测会分叉")
        for r in rows:
            if r["window"] == a.cache:
                for e in r["examples"][:3]:
                    print(f"   {e['symbol']} {e['bar']}  长窗={e['long']}  本窗={e['this']}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
