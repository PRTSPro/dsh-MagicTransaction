# -*- coding: utf-8 -*-
"""临时脚本：导出 np_growth2_mainboard 池当前状态做灾备（元数据/预增池_连续两期双增_v1_20260926/池备份/）"""
import duckdb
import pandas as pd

ARCH = r"F:\A-data\元数据\预增池_连续两期双增_v1_20260926\池备份"
con = duckdb.connect(r"F:\A-data\pools.duckdb", read_only=True)
meta = con.execute(
    "SELECT name, kind, description, source, rule_sql, pit, created_at, updated_at "
    "FROM pools WHERE name='np_growth2_mainboard'").fetchdf()
meta.to_csv(f"{ARCH}\\池元数据.csv", index=False, encoding="utf-8-sig")
mem = con.execute(
    "SELECT ts_code, valid_from, valid_to FROM pool_members "
    "WHERE pool='np_growth2_mainboard' ORDER BY ts_code, valid_from").fetchdf()
mem.to_csv(f"{ARCH}\\池成员_np_growth2_mainboard.csv", index=False, encoding="utf-8-sig")
iv = con.execute(
    "SELECT ts_code, valid_from, valid_to FROM np_growth2_intervals ORDER BY ts_code, valid_from").fetchdf()
iv.to_csv(f"{ARCH}\\侧表_np_growth2_intervals.csv", index=False, encoding="utf-8-sig")
con.close()
print(f"池元数据 {meta.shape}，成员 {mem.shape}，侧表 {iv.shape} → {ARCH}")
