# -*- coding: utf-8 -*-
"""
由 1min Parquet 聚合出 5/15/30/60min
=====================================
聚合规则 (已逐根验证, close/vol/amount 三项全等):
    每根目标 K 线覆盖满足 (上一边界, 本边界] 的 1min 根
    等价于: label = 最小的频率边界 T, 使得 t <= T
    注: 1min 的首根 09:30 为开盘集合竞价根, 会被并入第一根目标 K 线

输入: F:\\A-data\\parquet\\1min\\<code>.parquet
输出: F:\\A-data\\parquet\\<freq>\\<code>.parquet

用法:
    python 由1min生成多频率.py                # 全部频率
    python 由1min生成多频率.py --freqs 15,30  # 指定频率
    python 由1min生成多频率.py --limit 10     # 试跑
"""
import os, sys, time, argparse, traceback
from pathlib import Path
import numpy as np
import pandas as pd

DIR = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(DIR, "10_聚合日志.txt")
lines = []
def w(s=""):
    lines.append(str(s))
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

ROOT = Path(r"F:\A-data")
SRC_DIR = ROOT / "parquet" / "1min"
STATE_DIR = ROOT / "_state"
STATE_DIR.mkdir(parents=True, exist_ok=True)


def make_bounds(step):
    """上午 09:30-11:30, 下午 13:00-15:00, 按 step 切边界"""
    b = []
    for start, end in [(9 * 60 + 30, 11 * 60 + 30), (13 * 60, 15 * 60)]:
        t = start
        while t + step <= end:
            t += step
            b.append(t)
    return b


def aggregate(df1, step):
    """df1: 含 trade_time/open/high/low/close/vol/amount 的 1min 数据
    注意: 必须按 (日期, 分钟数) 双键分组, 否则跨天的同一时刻会被错误合并"""
    b = np.array(sorted(make_bounds(step)), dtype=np.int64)
    d = df1.copy()
    t = d["trade_time"]
    d["d"] = t.dt.normalize()
    tmin = (t.dt.hour * 60 + t.dt.minute).to_numpy(dtype=np.int64)
    idx = np.searchsorted(b, tmin, side="left")
    idx = np.clip(idx, 0, len(b) - 1)     # 越界保护
    d["lab"] = b[idx]
    d["ts_code"] = d["ts_code"].iloc[0]
    g = d.groupby(["d", "lab"], sort=True).agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        vol=("vol", "sum"),
        amount=("amount", "sum"),
    ).reset_index()
    g["trade_time"] = g["d"] + pd.to_timedelta(g["lab"], unit="m")
    g["ts_code"] = d["ts_code"].iloc[0]
    return g[["ts_code", "trade_time", "open", "high", "low", "close", "vol", "amount"]]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--freqs", type=str, default="5,15,30,60")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    freqs = [int(x) for x in args.freqs.split(",") if x.strip()]
    # 用 *.parquet 再过滤掉 .tmp. —— 比长度型通配符更稳(兼容 8/9/10 字符的异常代码)
    files = sorted(f for f in SRC_DIR.glob("*.parquet") if ".tmp." not in f.name)
    if args.limit:
        files = files[:args.limit]

    w("=" * 92)
    w(f"由 1min 聚合多频率   目标频率 {freqs}   源文件 {len(files)} 个")
    w("=" * 92)
    for fq in freqs:
        w(f"  {fq}min 边界: {[f'{x//60:02d}:{x%60:02d}' for x in make_bounds(fq)]}")

    out_dirs = {}
    for fq in freqs:
        d = ROOT / "parquet" / f"{fq}min"
        d.mkdir(parents=True, exist_ok=True)
        out_dirs[fq] = d

    t0 = time.time()
    ok = 0
    err = 0
    for i, f in enumerate(files, 1):
        try:
            df1 = pd.read_parquet(f)
            if not len(df1):
                continue
            df1["trade_time"] = pd.to_datetime(df1["trade_time"])
            df1 = df1.sort_values("trade_time")
            for fq in freqs:
                g = aggregate(df1, fq)
                g.to_parquet(out_dirs[fq] / f.name, index=False, compression="snappy")
            ok += 1
        except Exception as e:
            err += 1
            w(f"  {f.stem} [异常] {type(e).__name__}: {str(e)[:140]}")
        if i % 100 == 0 or i == len(files):
            el = time.time() - t0
            w(f"  [{i}/{len(files)}] 成功 {ok} 失败 {err} | {i/el*60:.0f} 只/分 | "
              f"已用 {el/60:.1f} 分 | 剩余约 {(len(files)-i)/(i/el)/60:.1f} 分")

    w("")
    w(f"完成: 成功 {ok} / 失败 {err}, 耗时 {(time.time()-t0)/60:.1f} 分钟")
    for fq in freqs:
        n = len(list(out_dirs[fq].glob("*.parquet")))
        sz = sum(x.stat().st_size for x in out_dirs[fq].glob("*.parquet"))
        w(f"  {fq}min: {n} 个文件, {sz/1024**3:.2f} GB")
    print("done")


if __name__ == "__main__":
    main()
