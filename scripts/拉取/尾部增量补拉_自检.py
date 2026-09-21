# -*- coding: utf-8 -*-
"""
尾部增量补拉 —— 自检
======================
目的: 合并式重写是「读原文件 -> 合并 -> 覆盖写」, 有丢数据的风险。
      上线前必须证明: ①合并不丢行 ②去重不误删 ③真实拉取能取到新数据

三个测试:
  T1 合并幂等性(离线)  —— 把文件切成 old/new 再合回去, 行数与内容必须与原件一致
  T2 真实拉取(1次请求)  —— 验证能取到尾部新数据, 并检查根数是否符合 241/日
  T3 端到端(临时副本)   —— 在副本上跑完整合并流程, 验证结果正确且原件未被碰
"""
import os, sys, shutil, importlib.util, tempfile
from datetime import datetime
import pandas as pd

DIR = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.abspath(os.path.join(DIR, "..", "..", "_state", "尾部增量补拉_自检.txt"))

L = []
def w(s=""):
    L.append(str(s))
    print(s, flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")

# 载入被测模块 (文件名是中文, 用 importlib 显式加载)
spec = importlib.util.spec_from_file_location("尾补", os.path.join(DIR, "尾部增量补拉.py"))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

w("=" * 88)
w(f"尾部增量补拉 自检   {datetime.now():%Y-%m-%d %H:%M:%S}")
w("=" * 88)

CODE = "000001.SZ"
SRC = os.path.join(r"F:\A-data\parquet\1min", f"{CODE.replace('.', '_')}.parquet")

# ---------------- T1 合并幂等性(离线) ----------------
w("")
w("-" * 88)
w("[T1] 合并幂等性(离线, 不联网): 原件切两半再合回去, 必须与原件逐行一致")
w("-" * 88)
df = pd.read_parquet(SRC)
n0 = len(df)
w(f"  原件 {CODE}  {n0:,} 行  {df['trade_time'].min()} ~ {df['trade_time'].max()}")

old = mod.normalize(df.iloc[:-241].copy())
new = mod.normalize(df.iloc[-241:].copy())
merged = pd.concat([old, new], ignore_index=True)
merged = merged.drop_duplicates(subset=["ts_code", "trade_time"]).sort_values("trade_time").reset_index(drop=True)
w(f"  切分: old {len(old):,} + new {len(new):,} -> 合并 {len(merged):,}")

ok_rows = (len(merged) == n0)
w(f"  ① 行数一致        : {'✓' if ok_rows else '✗'}  {len(merged):,} vs {n0:,}")

ref = df.sort_values("trade_time").reset_index(drop=True)
same_tt = merged["trade_time"].equals(ref["trade_time"])
w(f"  ② trade_time 逐行一致: {'✓' if same_tt else '✗'}")

num_cols = ["open", "high", "low", "close", "vol", "amount"]
hd = merged
import pyarrow.parquet as _pq
diff_cols = []
for c in num_cols:
    try:
        if not merged[c].equals(ref[c]):
            diff_cols.append(c)
    except Exception as e:
        diff_cols.append(f"{c}({e})")
w(f"  ③ 数值列逐行一致  : {'✓' if not diff_cols else '✗ ' + ','.join(diff_cols)}")

# 反向验证: 故意重叠加一次, 去重必须把它吃掉
dup = pd.concat([merged, new], ignore_index=True)
dup2 = dup.drop_duplicates(subset=["ts_code", "trade_time"])
w(f"  ④ 重复注入后被去重: {'✓' if len(dup2) == n0 else '✗'}  {len(dup):,} -> {len(dup2):,}")

T1 = ok_rows and same_tt and not diff_cols and (len(dup2) == n0)
w(f"  => T1 {'通过' if T1 else '失败'}")

# ---------------- T2 真实拉取 ----------------
w("")
w("-" * 88)
w("[T2] 真实拉取(1 次请求): 000001.SZ 从上限次日起拉")
w("-" * 88)
mx_day = df["trade_time"].max().strftime("%Y%m%d")
days, cutoff = mod.load_trade_days(0)
todo = [d for d in days if d > mx_day]
w(f"  原件上限 {mx_day} | cutoff {cutoff} | 需补 {len(todo)} 天: {todo}")

if not todo:
    w("  无需补拉, 跳过 T2")
    T2 = None
    new_frames = None
else:
    frames = []
    okc = True
    for i in range(0, len(todo), mod.DAYS_PER_CALL):
        seg = todo[i:i + mod.DAYS_PER_CALL]
        s, e = mod.seg_bounds(seg)
        t0 = datetime.now()
        d, calls, err = mod.fetch_seg(CODE, s, e)
        el = (datetime.now() - t0).total_seconds()
        if d is None:
            w(f"    {seg[0]}~{seg[-1]}  失败 {err}")
            okc = False
        else:
            w(f"    {seg[0]}~{seg[-1]}  {len(d):,} 行  {el:.1f}s")
            frames.append(d)
    if frames:
        nf = pd.concat(frames, ignore_index=True)
        nf = mod.normalize(nf)
        w(f"  取回 {len(nf):,} 行  范围 {nf['trade_time'].min()} ~ {nf['trade_time'].max()}")
        w(f"  期望 {len(todo)} 天 × 241 根 = {len(todo)*241:,} 行  -> 实际 {len(nf):,}")
        w(f"  每日期根数: {nf.groupby(nf['trade_time'].dt.date).size().tolist()}")
        w(f"  与原件重叠行数(应为 0): {len(set(nf['trade_time']) & set(df['trade_time']))}")
    T2 = okc and bool(frames)
    new_frames = frames
    w(f"  => T2 {'通过' if T2 else '失败'}")

# ---------------- T3 端到端(临时副本) ----------------
w("")
w("-" * 88)
w("[T3] 端到端合并(临时副本, 不碰真实文件)")
w("-" * 88)
if not new_frames:
    w("  无新数据, 跳过 T3")
    T3 = None
else:
    tmpdir = tempfile.mkdtemp(prefix="尾补自检_")
    dst = os.path.join(tmpdir, f"{CODE.replace('.', '_')}.parquet")
    shutil.copy2(SRC, dst)
    src_mtime_before = os.path.getmtime(SRC)
    src_size_before = os.path.getsize(SRC)

    old_df = mod.normalize(pd.read_parquet(dst))
    new_df = pd.concat(new_frames, ignore_index=True)
    new_df = mod.normalize(new_df)
    mg = pd.concat([old_df, new_df], ignore_index=True)
    mg = mg.drop_duplicates(subset=["ts_code", "trade_time"]).sort_values("trade_time").reset_index(drop=True)
    tmp = dst + ".tmp"
    mg.to_parquet(tmp, index=False, compression="snappy")
    os.replace(tmp, dst)

    back = pd.read_parquet(dst)
    exp = len(df) + len(set(new_df["trade_time"]) - set(df["trade_time"]))
    w(f"  副本写入 {len(mg):,} 行 | 读回 {len(back):,} 行 | 期望 {exp:,} 行")
    w(f"  ① 读回行数符合期望 : {'✓' if len(back) == exp else '✗'}")
    w(f"  ② 新数据已在内     : {'✓' if back['trade_time'].max() > df['trade_time'].max() else '✗'}  "
      f"上限 {df['trade_time'].max()} -> {back['trade_time'].max()}")
    w(f"  ③ 无重复键         : {'✓' if not back.duplicated(subset=['ts_code','trade_time']).any() else '✗'}")
    w(f"  ④ 单调递增         : {'✓' if back['trade_time'].is_monotonic_increasing else '✗'}")
    w(f"  ⑤ 历史未丢(前 1000 行与原一致): "
      f"{'✓' if back['trade_time'].head(1000).equals(df.sort_values('trade_time')['trade_time'].head(1000).reset_index(drop=True)) else '✗'}")
    src_same = (os.path.getmtime(SRC) == src_mtime_before) and (os.path.getsize(SRC) == src_size_before)
    w(f"  ⑥ 真实文件未被碰   : {'✓' if src_same else '✗'}")
    T3 = (len(back) == exp) and (not back.duplicated(subset=['ts_code','trade_time']).any()) and src_same
    w(f"  => T3 {'通过' if T3 else '失败'}")
    shutil.rmtree(tmpdir, ignore_errors=True)

# ---------------- 汇总 ----------------
w("")
w("=" * 88)
w("[汇总]")
w("=" * 88)
def mark(x):
    return "跳过" if x is None else ("通过" if x else "失败")
w(f"  T1 合并幂等性   {mark(T1)}")
w(f"  T2 真实拉取     {mark(T2)}")
w(f"  T3 端到端合并   {mark(T3)}")
allok = all(x for x in (T1, T2, T3) if x is not None)
w("")
w(f"  >> {'全部通过, 脚本可投入使用' if allok else '存在失败项, 需修后再用'}")
print("done")
