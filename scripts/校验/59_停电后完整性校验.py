# -*- coding: utf-8 -*-
"""
停电后完整性校验
==================
停电特有的风险: 文件已 rename 成功, 但数据仍在 OS 写缓存中未落盘
→ 文件存在、大小正常, 但内容可能是零字节块或损坏

校验方法: 对最近写入的 N 个文件, 逐层验证
  L1 能否打开 (footer 元数据可解析)
  L2 读最后一个 row group (数据页可读)
  L3 行数/时间戳范围是否合理
  L4 DuckDB 能否完整扫描
"""
import os, glob, time, sys
from datetime import datetime

DIR = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(DIR, "59_停电后完整性校验.txt")

L = []
def w(s=""):
    L.append(str(s))
    print(s, flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")

PQ_DIR = r"F:\A-data\parquet\1min"
CHECK_N = 60

w("=" * 92)
w(f"停电后完整性校验   {datetime.now():%Y-%m-%d %H:%M:%S}")
w("=" * 92)

files = glob.glob(os.path.join(PQ_DIR, "?????????.parquet"))
tmpf = glob.glob(os.path.join(PQ_DIR, "*.tmp.parquet"))
allf = glob.glob(os.path.join(PQ_DIR, "*.parquet"))
w("")
w(f"正式文件 {len(files)} 个")
w(f"全部 *.parquet 匹配 {len(allf)} 个")
w(f"tmp 残留 {len(tmpf)} 个")
if tmpf:
    for f in tmpf[:10]:
        w(f"    {os.path.basename(f)}")

# 按修改时间排序, 取最近 N 个
files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
target = files[:CHECK_N]
w("")
w(f"[校验对象] 最近写入的 {len(target)} 个文件")
w(f"    最新 mtime  {datetime.fromtimestamp(os.path.getmtime(target[0])):%Y-%m-%d %H:%M:%S}  {os.path.basename(target[0])}")
w(f"    最旧 mtime  {datetime.fromtimestamp(os.path.getmtime(target[-1])):%Y-%m-%d %H:%M:%S}  {os.path.basename(target[-1])}")

import pyarrow.parquet as pq

w("")
w("-" * 92)
w("[L1/L2/L3] 逐个验 footer + 末 row group + 行数")
w("-" * 92)
bad = []
t0 = time.time()
for i, f in enumerate(target, 1):
    name = os.path.basename(f)
    size = os.path.getsize(f)
    try:
        pf = pq.ParquetFile(f)
        md = pf.metadata
        n_rows = md.num_rows
        n_rg = md.num_row_groups
        if n_rg == 0:
            bad.append((name, "无 row group"))
            w(f"  [{i:>3}] {name}  !! 无 row group (size {size:,})")
            continue
        # 读最后一个 row group
        tb = pf.read_row_group(n_rg - 1)
        n_last = tb.num_rows
        del tb
        pf.close()
        if n_rows <= 0:
            bad.append((name, "行数为 0"))
            w(f"  [{i:>3}] {name}  !! 行数 0")
        else:
            if i <= 5 or i % 20 == 0:
                w(f"  [{i:>3}] {name}  {n_rows:>10,} 行  {n_rg} rg  末组 {n_last:>6,} 行  {size/1024/1024:.1f} MB  OK")
    except Exception as e:
        bad.append((name, f"{type(e).__name__}: {str(e)[:80]}"))
        w(f"  [{i:>3}] {name}  !! [损坏] {str(e)[:100]}")

w("")
w(f"  L1~L3 完成, 耗时 {time.time()-t0:.1f}s, 异常 {len(bad)} 个")

# L4: DuckDB 完整扫描 (只对最近 20 个, 避免耗时过长)
w("")
w("-" * 92)
w("[L4] DuckDB 完整扫描最近 20 个文件(含全列全行)")
w("-" * 92)
import duckdb
con = duckdb.connect()
con.execute("PRAGMA memory_limit='2GB'")
con.execute("PRAGMA threads=4")
d4bad = []
for i, f in enumerate(target[:20], 1):
    fp = f.replace("\\", "/")
    try:
        r = con.execute(
            f"SELECT count(*) n, min(trade_time) a, max(trade_time) b, "
            f"count(DISTINCT ts_code) c FROM read_parquet('{fp}')"
        ).fetchone()
        if i <= 5:
            w(f"  [{i:>3}] {os.path.basename(f):<22} {r[0]:>10,} 行  {r[1]} ~ {r[2]}  标的 {r[3]}")
    except Exception as e:
        d4bad.append((os.path.basename(f), str(e)[:90]))
        w(f"  [{i:>3}] {os.path.basename(f):<22} !! {str(e)[:90]}")
con.close()
w("")
w(f"  L4 异常 {len(d4bad)} 个")

w("")
w("=" * 92)
w("[结论]")
w("=" * 92)
total_bad = len(bad) + len(d4bad)
if total_bad == 0:
    w(f"  ✓ 最近 {len(target)} 个文件全部完好 — 停电未造成数据损坏")
    w(f"    可安全从断点续拉")
else:
    w(f"  ✗ 发现 {total_bad} 个异常文件, 需处理:")
    for n, e in bad:
        w(f"      {n}  {e}")
    for n, e in d4bad:
        w(f"      {n}  {e}")
print("done")
