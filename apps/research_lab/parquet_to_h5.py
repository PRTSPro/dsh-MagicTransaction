# -*- coding: utf-8 -*-
"""研究工场 · parquet → h5（**容器内**跑；宿主 `.venv` 没有 pytables）。

为什么要这一步：`panel_crypto.py` 在宿主只落 parquet（宿主导入 pytables 报
`ImportError: Import pytables failed`），而 RD-Agent 的 factor coder 与 runner 都读 h5。
容器镜像 `adata-rdagent` 里 rdagent 已带 tables，转换放在这里只做形状与行数断言。

用法（容器内）：
    python parquet_to_h5.py [--in ../研究工场/_panel] [--out ./panel_h5]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def convert(src: Path, dst: Path, key: str) -> int:
    df = pd.read_parquet(src)
    if not isinstance(df.index, pd.MultiIndex):
        raise SystemExit(f"{src} 的索引不是 MultiIndex，拒绝转换")
    if list(df.index.names) != ["instrument", "datetime"]:
        raise SystemExit(f"{src} 的索引层级是 {list(df.index.names)}，期望 [instrument, datetime]")
    dst.parent.mkdir(parents=True, exist_ok=True)
    df.to_hdf(dst, key=key, mode="w")
    back = pd.read_hdf(dst, key=key)
    assert len(back) == len(df), f"行数不一致：{len(back)} vs {len(df)}"
    assert list(back.columns) == list(df.columns), "列名不一致"
    print(f"{dst}  {len(back):,} 行 × {len(back.columns)} 列  {dst.stat().st_size / 1e6:.2f} MB")
    return len(back)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default="panel", help="panel_crypto.py 的输出目录（含 parquet）")
    ap.add_argument("--out", dest="out", default="panel_h5")
    args = ap.parse_args()

    base = Path(args.inp)
    out = Path(args.out)
    n1 = convert(base / "daily_pv.parquet", out / "full" / "daily_pv.h5", "data")
    n2 = convert(base / "daily_pv_debug.parquet", out / "debug" / "daily_pv_debug.h5", "data")
    if n2 > n1:
        raise SystemExit(f"debug 面板比全量还大（{n2} > {n1}），检查 debug_start")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
