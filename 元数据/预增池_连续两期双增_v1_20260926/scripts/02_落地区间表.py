# -*- coding: utf-8 -*-
"""把 E1 区间落地为 ducklake_pools 侧表 np_growth2_intervals（csi800_mainboard 的 index_cons_history 同模式）
floor=2022-01-01（回测主区间起点，先例 csi800 floor=2025-01；更早时点 resolve 返回空）。
刷新流程：重跑 01_生成区间与指数.py（更新 CSV）→ 重跑本脚本 → strategy.exe pool refresh np_growth2_mainboard
"""
import duckdb
import pandas as pd

# ── 2026-09-30 池资产化：旧单体库（financial / minute_v2 / pools / index.duckdb）
#    已随 DuckLake 迁移删除 —— 本脚本改挂**在役 lake**：lake_attach(use=True) 后
#    无前缀表名照旧可用，其余代码零改动。
import sys as _sys
_sys.path.insert(0, r"F:\A-data\scripts\v2")
from lakedb import lake_attach as _lake_attach, notify_backup


def _lake(key: str, ro: bool = True):
    """按 lake 键取连接（use=True → 表名无前缀；ro=False 用于写侧表）。"""
    con = duckdb.connect()
    _lake_attach(con, key, ro=ro, use=True)
    return con

OUT = r"F:\A-data\工作区\连续两期预增池_20260926"
POOL_DB = "pools"    # lake 键（2026-09-30 前为旧单体库 pools.duckdb，已退役）
FLOOR = pd.Timestamp("2022-01-01")

iv = pd.read_csv(f"{OUT}\\成员区间_连续两期双增_全史.csv", parse_dates=["valid_from", "valid_to"])
iv = iv[iv["valid_to"] >= FLOOR].copy()
iv["valid_from"] = iv["valid_from"].clip(lower=FLOOR)
iv = iv.sort_values(["ts_code", "valid_from"]).reset_index(drop=True)
print(f"[1] floor {FLOOR.date()} 后区间 {len(iv)} 条、{iv['ts_code'].nunique()} 只")

# DuckLake 不支持 PRIMARY KEY/UNIQUE，CREATE OR REPLACE 语义也不保证 ——
# 改用正式脚本同款「建表 IF NOT EXISTS + 先删后插」（2026-09-30 池资产化）
con = _lake(POOL_DB, ro=False)
con.register("iv_df", iv)
con.execute("CREATE TABLE IF NOT EXISTS np_growth2_intervals ("
            "ts_code VARCHAR, valid_from DATE, valid_to DATE)")
con.execute("DELETE FROM np_growth2_intervals")
con.execute("INSERT INTO np_growth2_intervals "
            "SELECT ts_code, valid_from, valid_to FROM iv_df")
n = con.execute("SELECT count(*), count(DISTINCT ts_code) FROM np_growth2_intervals").fetchone()
con.close()
notify_backup()      # 数据写方钩子（与其它落地脚本一致）
print(f"[2] 侧表 np_growth2_intervals 已写：{n[0]} 条 / {n[1]} 只（先删后插）")
