# -*- coding: utf-8 -*-
"""v2 落池：floor 2022-01-01 → 侧表 np_growth2v2_intervals →（随后 CLI create/refresh/resolve）"""
import duckdb
import pandas as pd

SRC = r"F:\A-data\工作区\预增池v2两段式_20260926\成员区间_v2两段式_全史.csv"
POOL_DB = r"F:\A-data\pools.duckdb"
FLOOR = pd.Timestamp("2022-01-01")

iv = pd.read_csv(SRC, parse_dates=["valid_from", "valid_to"])
iv = iv[iv["valid_to"] >= FLOOR].copy()
iv["valid_from"] = iv["valid_from"].clip(lower=FLOOR)
iv = iv.sort_values(["ts_code", "valid_from"]).reset_index(drop=True)
print(f"[1] floor {FLOOR.date()} 后 {len(iv)} 条 / {iv['ts_code'].nunique()} 只")

con = duckdb.connect(POOL_DB)
con.register("iv_df", iv)
con.execute("CREATE OR REPLACE TABLE np_growth2v2_intervals AS "
            "SELECT ts_code, valid_from, valid_to FROM iv_df")
n = con.execute("SELECT count(*), count(DISTINCT ts_code) FROM np_growth2v2_intervals").fetchone()
con.close()
print(f"[2] 侧表 np_growth2v2_intervals：{n[0]} 条 / {n[1]} 只")
