# -*- coding: utf-8 -*-
"""临时诊断：1) read_csv 规则 SQL 单独跑是否正常 2) 连续段合并后行数与语义等价性"""
import time
import duckdb
import pandas as pd

OUT = r"F:\A-data\工作区\连续两期预增池_20260926"
POOL_DB = r"F:\A-data\pools.duckdb"

sql = """
SELECT ts_code,
       CAST(valid_from AS DATE) AS valid_from,
       nullif(CAST(valid_to AS DATE), DATE '9999-12-31') AS valid_to
FROM read_csv('F:/A-data/工作区/连续两期预增池_20260926/成员区间_连续两期双增_全史.csv', header = true)
"""
con = duckdb.connect()
con.execute("SET autoinstall_known_extensions=false; SET autoload_known_extensions=false;")
t0 = time.time()
df = con.execute(sql).fetchdf()
print(f"[1] read_csv 规则 SQL 单独跑: {len(df)} 行, {time.time()-t0:.2f} 秒, 列型: "
      f"{[str(t) for t in df.dtypes]}")
con.close()

# 连续段合并（vf/vt 双闭区间，相邻且触碰即合并；语义=区间并集不变）
iv = pd.read_csv(f"{OUT}\\成员区间_连续两期双增_全史.csv", parse_dates=["valid_from", "valid_to"])
iv = iv.sort_values(["ts_code", "valid_from", "valid_to"]).reset_index(drop=True)
merged = []
cur_code, cur_vf, cur_vt = None, None, None
for code, vf, vt in iv.itertuples(index=False):
    if code != cur_code or vf > cur_vt:
        if cur_code is not None:
            merged.append((cur_code, cur_vf, cur_vt))
        cur_code, cur_vf, cur_vt = code, vf, vt
    elif vt > cur_vt:
        cur_vt = vt
merged.append((cur_code, cur_vf, cur_vt))
mg = pd.DataFrame(merged, columns=["ts_code", "valid_from", "valid_to"])
print(f"[2] 合并: {len(iv)} → {len(mg)} 条（{iv['ts_code'].nunique()} 只）")

# 语义等价性:随机抽 3 个时点对拍并集成员数
for d in ["2022-06-30", "2024-06-28", "2026-09-24"]:
    ts = pd.Timestamp(d)
    n0 = int(((iv.valid_from <= ts) & (iv.valid_to >= ts)).sum())
    n1 = int(((mg.valid_from <= ts) & (mg.valid_to >= ts)).sum())
    print(f"    {d}: 原始 {n0} vs 合并 {n1} {'✓' if n0 == n1 else '✗ 不等!'}")
mg.to_csv(f"{OUT}\\成员区间_连续两期双增_全史.csv", index=False, encoding="utf-8-sig")
print("[3] 合并后区间已覆盖写回 成员区间_连续两期双增_全史.csv")
