# -*- coding: utf-8 -*-
"""
对齐截止日：裁剪 2026-09-17 及之后的数据
============================================
背景: 尾部补拉在 16:00 前后运行, 当时 tushare 已开始发布 9/17 分钟数据,
      导致部分标的数据止于 9/17、其余止于 9/16 —— 截止日不一致。
先生决定: 数据统一截止到 **2026-09-16**, 不追 9/17。

做法: 只读 footer 找出 max(trade_time) >= 2026-09-17 的文件,
      逐个 读入 -> 过滤 -> 原子重写。其余文件不动。

说明: 裁掉的数据可随时用 尾部增量补拉.py 重新拉回(幂等), 非破坏性操作。
"""
import os, glob, time
from datetime import datetime
import pyarrow.parquet as pq
import pandas as pd

PQ_DIR = r"F:\A-data\parquet\1min"
CUTOFF = "2026-09-17"          # 裁掉 >= 此时刻的所有行

DIR = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(DIR, "66_对齐截止日.txt")

L = []
def w(s=""):
    L.append(str(s))
    print(s, flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")

w("=" * 92)
w(f"对齐截止日: 裁剪 >= {CUTOFF} 的数据   {datetime.now():%Y-%m-%d %H:%M:%S}")
w("=" * 92)

files = sorted(glob.glob(os.path.join(PQ_DIR, "*.parquet")))
files = [f for f in files if ".tmp." not in os.path.basename(f)]
w(f"扫描 {len(files)} 个 parquet footer ...")

# ---- 只读 footer 找出需要裁剪的文件 ----
t0 = time.perf_counter()
targets = []
for f in files:
    try:
        md = pq.ParquetFile(f).metadata
        if md.num_row_groups == 0:
            continue
        st = md.row_group(md.num_row_groups - 1).column(1).statistics
        mx = st.max if st is not None else None
        if mx is not None and str(mx)[:10] >= CUTOFF:
            targets.append((f, mx))
    except Exception as e:
        w(f"  !! footer 读取失败 {os.path.basename(f)}: {str(e)[:80]}")
w(f"  footer 扫描 {time.perf_counter()-t0:.1f}s | 需裁剪 {len(targets)} 个文件")

if not targets:
    w("")
    w("无需裁剪 —— 所有文件均已 <= " + CUTOFF)
    print("done")
    raise SystemExit

w("")
w("-" * 92)
w("[裁剪]")
w("-" * 92)
ok = err = 0
rows_removed = 0
t1 = time.perf_counter()
for i, (f, mx) in enumerate(targets, 1):
    name = os.path.basename(f)
    try:
        df = pd.read_parquet(f)
        n0 = len(df)
        keep = df[df["trade_time"] < CUTOFF]
        n1 = len(keep)
        if n1 == n0:
            # footer 统计与实际不符(如当日停牌无 9/17 根), 无需重写
            ok += 1
            continue
        tmp = f + ".tmp"
        keep.to_parquet(tmp, index=False, compression="snappy")
        os.replace(tmp, f)
        rows_removed += n0 - n1
        ok += 1
        if i <= 5 or i % 200 == 0 or i == len(targets):
            w(f"  [{i:>5}/{len(targets)}] {name:<20} {n0:>10,} -> {n1:>10,} 行 "
              f"(-{n0-n1})  原上限 {mx}")
        del df, keep
    except Exception as e:
        err += 1
        w(f"  [{i:>5}/{len(targets)}] {name:<20} [异常] {type(e).__name__}: {str(e)[:90]}")

w("")
w(f"裁剪完成: 成功 {ok} / 失败 {err} | 移除 {rows_removed:,} 行 | 耗时 {time.perf_counter()-t1:.0f}s")

# ---- 终检: 全库 max(trade_time) ----
w("")
w("-" * 92)
w("[终检] 全库时间上限")
w("-" * 92)
import duckdb
con = duckdb.connect()
con.execute("PRAGMA memory_limit='2GB'")
con.execute("PRAGMA threads=4")
PQ = os.path.join(PQ_DIR, "*.parquet").replace("\\", "/")
r = con.execute(f"SELECT min(trade_time), max(trade_time), count(*) FROM read_parquet('{PQ}', union_by_name=true)").fetchone()
w(f"  全库范围   {r[0]} ~ {r[1]}")
w(f"  全库总行数 {r[2]:,}")
r2 = con.execute(f"SELECT count(*) FROM read_parquet('{PQ}', union_by_name=true) WHERE trade_time >= '{CUTOFF}'").fetchone()
w(f"  >= {CUTOFF} 的残留行数: {r2[0]:,}  (应为 0)")
con.close()
w("")
w(f"{'✓ 已对齐到 ' + CUTOFF[:-3] if r2[0] == 0 else '✗ 仍有残留, 需检查'}")
print("done")
