# -*- coding: utf-8 -*-
r"""metrics_seed.py —— `lsr_last` / `oi_last` / `top_lsr_last` 的**历史 seed** 导出与校验
（`DEF-20261129-02`；2026-12-07 扩到三列）。

## 为什么需要 seed

源侧两个 REST 端点（`/futures/data/openInterestHist`、`/futures/data/globalLongShortAccountRatio`）
只保留最近 **30 天**（2026-11-29 实测：`now−30.5d` 可用、`now−31d` ⇒ 400 `-1130`），
而实盘窗口按 G4 的 keep 常常是 **133 天**（r5e 档 = 12800 根 15m）。
⇒ 纯 REST 物理上装不满；历史段必须由 lake `crypto.metrics_5m` 导出成
`<state>/metrics_seed.parquet`（**随部署走、不入日更**），magic 每轮再补最近段的 REST 增量。

## 用法

```bat
:: ① 按部署策略的标的清单导出 180 天
%PY% -m live_crypto.metrics_seed export ^
    --out _state\cache\parity_funding\metrics_seed.parquet ^
    --from-spec apps\strategy\examples\crypto\lsr\crypto_lsr_acd_1h.py --days 180

:: ② 显式给符号（逗号分隔；⚠️ PowerShell 里必须加引号）
%PY% -m live_crypto.metrics_seed export --out <path> --symbols "BTCUSDT,ETHUSDT" --days 200

:: ③ 校验：seed 与 lake 逐值对拍（最近 N 天；缺一行即红）
%PY% -m live_crypto.metrics_seed verify --seed <path> --days 3
```

退出码：`0` 成功 / `1` 取数或对拍失败（含"seed 为空"/"逐值不一致"）/ `2` 参数错。
（工作目录必须在 `E:\A-data\apps` 下，或把 `E:\A-data\apps` 放进 `PYTHONPATH`。）

## 口径

* 列名固定 `(symbol, ts, oi, lsr)`：`oi` = `sum_open_interest`、`lsr` = `count_long_short_ratio`
  —— 与引擎 `sources.py` 的 `oi_last` / `lsr_last` **同源同列**，装配时的桶内 `arg_max` 由
  `magic.attach_metrics_cols` 负责（本脚本只搬原始 5m 采样，**不做任何聚合**）。
* 窗口半开 `[start, end)`；只取 `period='5m'`。
* 🔴 不做任何"补齐/插值/前填"：lake 缺的桶在 seed 里也缺，装配后是 NULL ——
  这与回测同形态（证据见 `工作区\缺陷单\20261129-02\证据_live侧派生列方案.md` §0.4）。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT / "scripts" / "v2") not in sys.path:
    sys.path.insert(0, str(_ROOT / "scripts" / "v2"))

SEED_COLUMNS = ("symbol", "ts", "oi", "lsr", "top")
#: 逐列 ↔ lake 列名（**唯一映射**；导出/对拍共用，别在别处再写一份）
SEED_SOURCE_SQL = {"oi": "sum_open_interest",
                   "lsr": "count_long_short_ratio",
                   "top": "sum_toptrader_long_short_ratio"}
#: 单次导出的符号数上限（防"顺手导全市场"：669 只 × 180 天 ≈ 3,400 万行 / GB 级）
MAX_SYMBOLS_DEFAULT = 200


def _connect(lake: str):
    import duckdb                                               # noqa: PLC0415

    from lakedb import lake_attach                               # noqa: PLC0415

    con = duckdb.connect()
    lake_attach(con, lake, ro=True, use=False)
    return con


def _symbols_from_spec(spec_path: str) -> list[str]:
    """从策略文件读 `CONFIG.symbols`（走部署链同一个 loader，别自己解析源码）。"""
    from .deploy import gate_contract                            # noqa: PLC0415

    g = gate_contract(Path(spec_path).resolve())
    if not g.get("ok"):
        raise SystemExit(f"策略契约闸门没过：{g.get('detail')}")
    syms = (g.get("spec") or {}).get("symbols") or []
    return [str(s) for s in syms]


def export_seed(*, out: Path, symbols: list[str], days: int, lake: str = "crypto",
                now: datetime | None = None, allow_many: bool = False) -> dict:
    """从 lake 导出 `(symbol, ts, oi, lsr)` 到 `out`；返回读数（行数/跨度/逐符号行数）。

    🔴 **流式写**（`fetch_record_batch` + `ParquetWriter`，10 万行一批）：lake 全窗口一次
    `arrow()` 会把整段读进内存（亿级行表上就是事故），这里内存只驻留一个批次。
    """
    import pyarrow.compute as pc                                 # noqa: PLC0415
    import pyarrow.parquet as pq                                 # noqa: PLC0415

    if not symbols:
        raise ValueError("没有符号可导（给 --symbols 或 --from-spec）")
    if len(symbols) > MAX_SYMBOLS_DEFAULT and not allow_many:
        raise ValueError(f"符号数 {len(symbols)} > {MAX_SYMBOLS_DEFAULT}"
                         f"（确认要导就这么大就加 --allow-many）")
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    start = now - timedelta(days=int(days))
    con = _connect(lake)
    n = 0
    per: dict[str, int] = {}
    try:
        ph = ",".join("?" * len(symbols))
        # 🔴 有界：先按 period + 时间窗 + 符号列表过滤（走 zonemap），不是全表扫
        _sel = ", ".join(f"{SEED_SOURCE_SQL[c]} AS {c}" for c in SEED_COLUMNS
                         if c in SEED_SOURCE_SQL)
        sql = (f"SELECT symbol, ts, {_sel} FROM {lake}.metrics_5m "
               f"WHERE period = ? AND ts >= ? AND ts < ? AND symbol IN ({ph}) "
               f"ORDER BY symbol, ts")
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(out.suffix + ".tmp")
        writer = None
        try:
            rel = con.execute(sql, ["5m", start, now, *symbols])
            reader = (rel.to_arrow_reader(100_000) if hasattr(rel, "to_arrow_reader")
                      else rel.fetch_record_batch(100_000))          # duckdb <1.1 的旧名
            for batch in reader:
                if writer is None:
                    writer = pq.ParquetWriter(tmp, batch.schema, compression="zstd")
                writer.write_batch(batch)
                n += int(batch.num_rows)
                for d in pc.value_counts(batch.column("symbol")).to_pylist():
                    key = str(d["values"])
                    per[key] = per.get(key, 0) + int(d["counts"])
        finally:
            if writer is not None:
                writer.close()
    finally:
        con.close()
    if n == 0:
        raise ValueError("窗口内一行都没取到（检查符号/窗口/lake 水位）")
    tmp.replace(out)
    per = dict(sorted(per.items(), key=lambda x: -x[1]))
    return {"out": str(out), "rows": n, "symbols": len(symbols),
            "symbols_with_data": len(per), "missing": sorted(set(symbols) - set(per))[:20],
            "start": start.isoformat(sep=" "), "end": now.isoformat(sep=" "),
            "per_symbol": dict(list(per.items())[:10]),
            "bytes": out.stat().st_size if out.exists() else 0}


def verify_seed(*, seed: Path, days: int, lake: str = "crypto",
                now: datetime | None = None, tol: float = 0.0) -> dict:
    """把 seed 的最近 `days` 天与 lake **逐值**对拍（`tol=0` ⇒ 要求逐位相等）。

    判据：`matched` 必须等于 lake 行数、`missing_in_seed` 必须为 0、`max_abs_diff` ≤ tol。
    """
    import pandas as pd                                         # noqa: PLC0415
    import pyarrow.parquet as pq                                # noqa: PLC0415

    seed_p = Path(seed)
    if not seed_p.exists():
        return {"ok": False, "why": f"seed 不存在：{seed_p}"}
    df = pq.read_table(seed_p).to_pandas()
    if df is None or len(df) == 0:
        return {"ok": False, "why": "seed 是空表"}
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    start = now - timedelta(days=int(days))
    df = df[(df["ts"] >= pd.Timestamp(start)) & (df["ts"] < pd.Timestamp(now))]
    syms = sorted(df["symbol"].astype(str).unique().tolist())
    if not syms:
        return {"ok": False, "why": f"seed 在最近 {days} 天内没有行"}
    con = _connect(lake)
    try:
        ph = ",".join("?" * len(syms))
        # 只比 seed 里**真的有**的列（旧 seed 没有 top ⇒ 别拿它冒充缺列）
        want = [c for c in SEED_COLUMNS if c in df.columns and c in SEED_SOURCE_SQL]
        _sel = ", ".join(f"{SEED_SOURCE_SQL[c]} AS {c}" for c in want)
        sql = (f"SELECT symbol, ts, {_sel} "
               f"FROM {lake}.metrics_5m WHERE period = ? AND ts >= ? AND ts < ? "
               f"AND symbol IN ({ph}) ORDER BY symbol, ts")
        lake_df = con.execute(sql, ["5m", start, now, *syms]).df()
    finally:
        con.close()
    m = df.merge(lake_df, on=["symbol", "ts"], how="outer",
                 suffixes=("_seed", "_lake"), indicator=True)
    missing_in_seed = int((m["_merge"] == "right_only").sum())
    matched = int((m["_merge"] == "both").sum())
    diffs = {}
    for col in want:
        a = pd.to_numeric(m.get(f"{col}_seed"), errors="coerce")
        b = pd.to_numeric(m.get(f"{col}_lake"), errors="coerce")
        both = (m["_merge"] == "both")
        d = (a - b).abs()[both]
        diffs[col] = {"max_abs_diff": None if not len(d) else float(d.max()),
                      "n_diff": int((d.fillna(0) > tol).sum())}
    ok = (missing_in_seed == 0 and matched == len(lake_df)
          and all(v["n_diff"] == 0 for v in diffs.values()))
    return {"ok": bool(ok), "matched": matched, "lake_rows": int(len(lake_df)),
            "seed_rows_in_window": int(len(m) - missing_in_seed),
            "missing_in_seed": missing_in_seed, "diffs": diffs,
            "window": [start.isoformat(sep=" "), now.isoformat(sep=" ")],
            "why": "" if ok else "逐值对拍不过（seed 与 lake 不一致或缺行）"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.metrics_seed",
                                 description="lsr_last/oi_last 历史 seed（lake → parquet）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export", help="从 lake 导出 seed")
    e.add_argument("--out", required=True, help="目标 parquet 路径（通常 <state>/metrics_seed.parquet）")
    e.add_argument("--symbols", default="", help="逗号分隔的符号（与 --from-spec 二选一）")
    e.add_argument("--from-spec", default="", help="策略文件：取其 CONFIG.symbols")
    e.add_argument("--days", type=int, default=180)
    e.add_argument("--lake", default="crypto")
    e.add_argument("--allow-many", action="store_true", help=f"允许 > {MAX_SYMBOLS_DEFAULT} 只")
    e.add_argument("--json", action="store_true")
    v = sub.add_parser("verify", help="seed 与 lake 逐值对拍（最近 N 天）")
    v.add_argument("--seed", required=True)
    v.add_argument("--days", type=int, default=3)
    v.add_argument("--lake", default="crypto")
    v.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.cmd == "export":
        syms = [s.strip() for s in str(a.symbols).split(",") if s.strip()]
        if not syms and a.from_spec:
            syms = _symbols_from_spec(a.from_spec)
        if not syms:
            print("✗ 必须给 --symbols 或 --from-spec", file=sys.stderr)
            return 2
        try:
            got = export_seed(out=Path(a.out), symbols=syms, days=int(a.days),
                              lake=a.lake, allow_many=bool(a.allow_many))
        except ValueError as ex:
            print(f"✗ {ex}", file=sys.stderr)
            return 2
        if a.json:
            print(json.dumps({"schema": 1, "ok": got["rows"] > 0, "command": "metrics_seed.export",
                              "data": got}, ensure_ascii=False))
        else:
            print(f"seed → {got['out']}｜{got['rows']:,} 行 / {got['bytes'] / 1024:.0f} KB"
                  f"｜{got['symbols_with_data']}/{got['symbols']} 只｜{got['start']} → {got['end']}")
            if got["missing"]:
                print(f"  ⚠️ 无数据符号（{len(got['missing'])} 只，前 20）：{got['missing']}")
            print(f"  逐符号前 10：{got['per_symbol']}")
        return 0 if got["rows"] > 0 else 1

    got = verify_seed(seed=Path(a.seed), days=int(a.days), lake=a.lake)
    if a.json:
        print(json.dumps({"schema": 1, "ok": bool(got["ok"]), "command": "metrics_seed.verify",
                          "data": got}, ensure_ascii=False))
    else:
        print(("✓ " if got["ok"] else "✗ ") + json.dumps(got, ensure_ascii=False))
    return 0 if got["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
