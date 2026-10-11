# -*- coding: utf-8 -*-
r"""ETF 公司行为（分红 / 份额折算）事件表落地 —— 2026-10-11

**为什么需要**：ETF 事实层是「原始价 + 复权因子」双视图，信号走后复权（连续）、撮合走原始价。
但 ETF **没有** A 股那套除权除息事件表（parquet_v2/xdxr 是 A 股域）⇒ 撮合引擎按原始价
mark 持仓时，**份额折算/分红当日持仓市值凭空跳空**（实测 588200.SH 2026-07-21 原始价
3.539 → 1.349，一天 −61.9%，而当日真实收益 +14.3%；513100.SH 2022-01-14 k=5.0）。
实测影响：一个 8 只 ETF 的组合在 10.7 年里因此**少算约 130pct 累计收益**。

**来源**：ETF 事实层的复权因子阶跃（腾讯 qfq/bfq 比例口径，ETF日更.py 维护）。
  k = adj_factor[t] / adj_factor[t-1]      （= 除权调整比例，close_adj = close_raw × adj_factor）
  |k-1| <= 1e-3            → 非事件（舍入/噪声）
  k >= 1.15 或 k <= 0.87   → 份额折算：send_per_share = k - 1（k<1 = 反向折算 ⇒ 负值）
  1.001 < k < 1.15         → 现金分红：div_per_share = close_raw[t] × (k-1)/k
      （推导：价值连续 ⇒ (1+send)·raw_ratio + div/prev_close = adj_ratio = k·raw_ratio；
        send=0 时 div = prev_close·raw_ratio·(k-1) = close_raw[t]·(k-1)/k）

**输出**：parquet_v2/etf/etf_ca.parquet，列契约与 parquet_v2/xdxr 同构（引擎 ca.rs 直读）：
  ts_code, ex_date(YYYYMMDD 字符串), category, div_per_share, send_per_share, pei_per_share, pei_price

**自检**：逐事件复算价值连续性误差 |(1+send)·raw_ratio + div/prev_close − adj_ratio|，
中位/最大误差打印（份额折算类应 <= 1e-3 量级）。原子落盘 .tmp → os.replace。
"""
from __future__ import annotations
import argparse
import json
import os
import sys
from pathlib import Path

import duckdb

ROOT = Path(r"E:\A-data")
ETF_DAY = ROOT / "parquet_v2" / "etf" / "etf_day"
OUT = ROOT / "parquet_v2" / "etf" / "etf_ca.parquet"
TOL = 1e-3          # |k-1| 低于此值不算事件
SPLIT_UP = 1.15     # k >= 此值 ⇒ 份额折算（拆细）
SPLIT_DOWN = 0.87   # k <= 此值 ⇒ 反向折算（合并）

SQL = """
WITH s AS (
  SELECT ts_code, trade_date, close_raw, adj_factor,
         lag(adj_factor) OVER w AS pf, lag(close_raw) OVER w AS pr
  FROM read_parquet('{glob}') WINDOW w AS (PARTITION BY ts_code ORDER BY trade_date)
)
SELECT ts_code, trade_date, close_raw, pr, adj_factor, pf,
       adj_factor / nullif(pf, 0) AS k,
       close_raw / nullif(pr, 0) AS raw_ratio
FROM s
WHERE pf IS NOT NULL AND pr IS NOT NULL AND pr > 0 AND pf > 0
  AND abs(adj_factor / nullif(pf, 0) - 1.0) > {tol}
ORDER BY ts_code, trade_date
"""


def build() -> "duckdb.DuckDBPyRelation":
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'; SET threads=4")
    df = con.execute(SQL.format(glob=str(ETF_DAY / "*.parquet").replace("\\", "/"), tol=TOL)).fetchdf()
    con.close()
    import pandas as pd
    if df.empty:
        return pd.DataFrame(columns=["ts_code", "ex_date", "category", "div_per_share",
                                     "send_per_share", "pei_per_share", "pei_price"])
    k = df["k"].astype(float)
    is_split = (k >= SPLIT_UP) | (k <= SPLIT_DOWN)
    send = (k - 1.0).where(is_split, 0.0)
    div = (df["close_raw"].astype(float) * (k - 1.0) / k).where(~is_split, 0.0)
    # 价值连续性自检：误差 = |(1+send)·raw_ratio + div/prev_close − k·raw_ratio|
    err = ((1.0 + send) * df["raw_ratio"].astype(float)
           + div / df["pr"].astype(float) - k * df["raw_ratio"].astype(float)).abs()
    out = pd.DataFrame({
        "ts_code": df["ts_code"].astype(str),
        "ex_date": df["trade_date"].dt.strftime("%Y%m%d"),
        "category": 1,
        "div_per_share": div.round(8),
        "send_per_share": send.round(8),
        "pei_per_share": 0.0,
        "pei_price": 0.0,
        "_err": err,
    })
    out.attrs["err_median"] = float(err.median())
    out.attrs["err_max"] = float(err.max())
    out.attrs["n_split"] = int(is_split.sum())
    out.attrs["n_div"] = int((~is_split).sum())
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ETF 公司行为事件表落地（分红/份额折算）")
    ap.add_argument("--dry-run", action="store_true", help="只算不写")
    ap.add_argument("--json", action="store_true", help="机器接口")
    a = ap.parse_args(argv)
    df = build()
    err = df.pop("_err") if "_err" in df.columns else None
    meta = {
        "rows": int(len(df)),
        "codes": int(df.ts_code.nunique()) if len(df) else 0,
        "split_events": int((df.send_per_share != 0).sum()) if len(df) else 0,
        "div_events": int((df.div_per_share != 0).sum()) if len(df) else 0,
        "err_median": float(err.median()) if err is not None and len(err) else 0.0,
        "err_max": float(err.max()) if err is not None and len(err) else 0.0,
        "out": str(OUT),
        "dry_run": bool(a.dry_run),
    }
    if not a.dry_run:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        tmp = OUT.with_suffix(".parquet.tmp")
        df.to_parquet(tmp, index=False)
        os.replace(tmp, OUT)
        try:
            sys.path.insert(0, str(ROOT / "scripts" / "v2"))
            from lakedb import notify_backup  # noqa: PLC0415
            notify_backup()
        except Exception:
            pass
    if a.json:
        print(json.dumps({"schema": 1, "ok": True, "command": "etf-ca", "data": meta}, ensure_ascii=False))
    else:
        print("ETF 公司行为事件表：%d 条 / %d 只（份额折算 %d、分红 %d）"
              % (meta["rows"], meta["codes"], meta["split_events"], meta["div_events"]))
        print("  价值连续性误差：中位 %.2e 最大 %.2e" % (meta["err_median"], meta["err_max"]))
        print("  产物：%s%s" % (meta["out"], "（dry-run 未写）" if a.dry_run else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
