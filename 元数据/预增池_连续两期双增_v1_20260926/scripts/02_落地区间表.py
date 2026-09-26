# -*- coding: utf-8 -*-
"""把 E1 区间落地为 pools.duckdb 侧表 np_growth2_intervals（csi800_mainboard 的 index_cons_history 同模式）
floor=2022-01-01（回测主区间起点，先例 csi800 floor=2025-01；更早时点 resolve 返回空）。
刷新流程：重跑 01_生成区间与指数.py（更新 CSV）→ 重跑本脚本 → strategy.exe pool refresh np_growth2_mainboard
"""
import duckdb
import pandas as pd

OUT = r"F:\A-data\工作区\连续两期预增池_20260926"
POOL_DB = r"F:\A-data\pools.duckdb"
FLOOR = pd.Timestamp("2022-01-01")

iv = pd.read_csv(f"{OUT}\\成员区间_连续两期双增_全史.csv", parse_dates=["valid_from", "valid_to"])
iv = iv[iv["valid_to"] >= FLOOR].copy()
iv["valid_from"] = iv["valid_from"].clip(lower=FLOOR)
iv = iv.sort_values(["ts_code", "valid_from"]).reset_index(drop=True)
print(f"[1] floor {FLOOR.date()} 后区间 {len(iv)} 条、{iv['ts_code'].nunique()} 只")

con = duckdb.connect(POOL_DB)
con.register("iv_df", iv)
con.execute("CREATE OR REPLACE TABLE np_growth2_intervals AS "
            "SELECT ts_code, valid_from, valid_to FROM iv_df")
n = con.execute("SELECT count(*), count(DISTINCT ts_code) FROM np_growth2_intervals").fetchone()
con.close()
print(f"[2] 侧表 np_growth2_intervals 已写：{n[0]} 条 / {n[1]} 只（单事务 CREATE OR REPLACE）")
