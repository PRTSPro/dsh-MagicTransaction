# -*- coding: utf-8 -*-
"""v2 两段式预增池 —— 区间构建
设计（2026-09-26 用户确认）：
  预入池（预告触发，早 1~2.5 个月）：上一期正式财报已双增（ok1）+ 当季预告为增类（预增/略增）
    + 区间减法推单季（下限法）：单季净利区间下限>0 且 环比下限>0（即 预告净利下限−上期累计 > 上期单季）
  转正复核：正式财报日按 单季同比>0 且 环比>0 复核；不过 = 当日出池（窗口自然截断）
  无预告票：回落 v1 时点 —— v2 = v1 区间 ∪ 预告前置窗口，是 v1 的严格超集
简化（保守方向）：预告取每(票,报告期)最新一次公告（修正只会让窗口变短/变晚，不会产生不该有的成员）。
"""
import duckdb
import numpy as np
import pandas as pd

from _pool_lib import build_intervals, intersect_mainboard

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

SRC = r"F:\A-data\工作区\预增池画像与规则优化_20260926"
OUT = r"F:\A-data\工作区\预增池v2两段式_20260926"
FIN_DB = "fin"    # lake 键（2026-09-30 前为旧单体库路径，已退役）
BIZ_DB = "biz"

# ---------- 正式财报事件（每(票,报告期)最终披露，含单季同比/环比） ----------
ev = pd.read_parquet(f"{SRC}\\events.parquet").sort_values(["ts_code", "ann", "ed"]).reset_index(drop=True)
fin = ev.sort_values(["ts_code", "ed", "ann"]).groupby(["ts_code", "ed"], as_index=False).tail(1)
fin = fin.sort_values(["ts_code", "ed"]).reset_index(drop=True)
fin["ok1"] = (fin["yoy"] > 0) & (fin["qoq"] > 0)
print(f"[1] 正式财报事件（每票每期最终）{len(fin)} 条")

# ---------- 预告事件：增类、有数值区间、每(票,报告期)最新一次 ----------
con = _lake(FIN_DB)
fc = con.execute("""
  SELECT ts_code, end_date, ann_date, type, net_profit_min, net_profit_max,
         row_number() OVER (PARTITION BY ts_code, end_date ORDER BY ann_date DESC) rn
  FROM tsh_forecast
  WHERE type IN ('预增','略增') AND net_profit_min IS NOT NULL AND net_profit_max IS NOT NULL
    AND ann_date IS NOT NULL AND length(ann_date)=8
    AND try_strptime(ann_date,'%Y%m%d')::DATE <= DATE '2026-09-24'
""").fetchdf()
# 累计归母净利（元，每(票,报告期)最新一次）——Q1/H1/9M/FY 全要（Q1 预告的环比基数=去年Q4单季）
inc = con.execute("""
  SELECT ts_code, end_date, n_income_attr_p,
         row_number() OVER (PARTITION BY ts_code, end_date ORDER BY ann_date DESC) rn
  FROM tsh_income
  WHERE n_income_attr_p IS NOT NULL AND end_date IS NOT NULL AND length(end_date)=8
""").fetchdf()
con.close()
fc = fc[fc["rn"] == 1].copy()
inc = inc[inc["rn"] == 1]
CUM = inc.pivot(index="ts_code", columns="end_date", values="n_income_attr_p")
print(f"[2] 预告（增类有数值，最新版）{len(fc)} 条；累计基数矩阵 {CUM.shape}")

# ---------- 下限法判定：单季区间 = [f_min,f_max]−上期累计；环比下限 = 单季下限/上期单季 − 1 > 0 ----------
def cum(ts, ym):
    try:
        return CUM.at[ts, ym]
    except KeyError:
        return np.nan

rows = []
for r in fc.itertuples(index=False):
    ed = str(r.end_date)
    y, md = ed[:4], ed[4:]
    prev_ym = {"0331": None, "0630": y + "0331", "0930": y + "0630", "1231": y + "0930"}[md]
    c_prev = 0.0 if prev_ym is None else cum(r.ts_code, prev_ym)          # 上期累计（当年）
    if md == "0331":                                                       # Q1：环比基数=去年Q4单季
        yp = str(int(y) - 1)
        q_prev = cum(r.ts_code, yp + "1231") - cum(r.ts_code, yp + "0930")
    else:                                                                  # 其余：上期单季 = 上期累计 − 上上期累计
        pp = {"0630": None, "0930": y + "0331", "1231": y + "0630"}[md]
        q_prev = c_prev if pp is None else c_prev - cum(r.ts_code, pp)
    s_lo = r.net_profit_min * 1e4 - c_prev                                 # 单季净利下限（元）
    ok = (pd.notna(s_lo) and pd.notna(q_prev) and s_lo > 0 and q_prev > 0 and s_lo > q_prev)
    rows.append((r.ts_code, ed, r.ann_date, r.type, s_lo, q_prev, ok))
fq = pd.DataFrame(rows, columns=["ts_code", "ed", "ann_date", "type", "s_lo", "q_prev", "f_ok"])
fq["ed"] = pd.to_datetime(fq["ed"], format="%Y%m%d")
print(f"[3] 下限法判定：预告 {len(fq)} 条 → 通过 {int(fq['f_ok'].sum())} 条"
      f"（{fq['f_ok'].mean():.0%}）；按类型通过率 "
      f"{fq.groupby('type')['f_ok'].mean().round(2).to_dict()}")

# ---------- 生效日（公告次一交易日） ----------
biz = _lake(BIZ_DB)
cal = pd.DataFrame(
    biz.execute("SELECT DISTINCT trade_date FROM day_adj WHERE trade_date >= DATE '2009-01-01'").fetchall(),
    columns=["trade_date"])
biz.close()
cal_s = pd.to_datetime(cal["trade_date"]).sort_values().reset_index(drop=True)
def next_td(d):
    i = cal_s.searchsorted(pd.Timestamp(d), side="right")
    return cal_s.iloc[i] if i < len(cal_s) else pd.NaT
fq["eff_g"] = fq["ann_date"].map(lambda s: next_td(pd.Timestamp(str(s))))

# ---------- 组装前置窗口：ok1(上一期正式) & f_ok & eff_G < eff(F_T)；起点≥上一期正式生效日 ----------
fin_prev = fin[["ts_code", "ed", "eff", "ok1"]].rename(
    columns={"ed": "ed", "eff": "eff_prev", "ok1": "ok1_prev"})
fq = fq.sort_values(["ts_code", "ed"]).reset_index(drop=True)
fin_s = fin_prev.sort_values(["ts_code", "ed"]).reset_index(drop=True)
prev = pd.merge_asof(fq.sort_values("ed").reset_index(drop=True),
                     fin_s.sort_values("ed").reset_index(drop=True),
                     on="ed", by="ts_code", direction="backward", allow_exact_matches=False)
cur = fin.rename(columns={"eff": "eff_f", "ok1": "ok1_f"})[["ts_code", "ed", "eff_f", "ok1_f"]]
w = fq.merge(prev[["ts_code", "ed", "eff_prev", "ok1_prev"]], on=["ts_code", "ed"], how="left") \
      .merge(cur, on=["ts_code", "ed"], how="left")
w["start"] = w[["eff_g", "eff_prev"]].max(axis=1)
w["vt"] = w["eff_f"].fillna(pd.Timestamp("9999-12-31"))
w = w[w["ok1_prev"].fillna(False) & w["f_ok"] & (w["start"] < w["vt"]) & w["eff_g"].notna()].copy()
n_trunc = int((w["ok1_f"] == False).sum())
adv_days = (w["vt"] - w["start"]).dt.days
w = w[["ts_code", "start", "vt", "ed", "type"]].rename(columns={"start": "vf"})
print(f"[4] 前置窗口 {len(w)} 条（预告生效→正式生效；其中被正式财报截断（假阳窗口）{n_trunc} 条）；"
      f"提前天数中位 {adv_days[adv_days < 2000].median():.0f} 天；按报告期月分布 "
      f"{w['ed'].dt.month.value_counts().sort_index().to_dict()}")

# ---------- v2 = (v1 区间 ∪ 前置窗口) ∩ 主板，连续段合并 ----------
mb = pd.read_parquet(f"{SRC}\\mainboard.parquet")
ok1 = fin["ok1"]
ok2 = ok1 & ok1.groupby(fin["ts_code"], sort=False).shift(1).fillna(False)
iv1 = intersect_mainboard(build_intervals(fin, ok2), mb)
win_iv = intersect_mainboard(w[["ts_code", "vf", "vt"]].rename(columns={"vf": "valid_from", "vt": "valid_to"}), mb) \
         .rename(columns={"valid_from": "vf", "valid_to": "vt"})
uni = pd.concat([iv1, win_iv], ignore_index=True).sort_values(["ts_code", "vf", "vt"]).reset_index(drop=True)
merged = []
cc, cvf, cvt = None, None, None
for code, vf, vt in uni.itertuples(index=False):
    if code != cc or vf > cvt:
        if cc is not None:
            merged.append((cc, cvf, cvt))
        cc, cvf, cvt = code, vf, vt
    elif vt > cvt:
        cvt = vt
merged.append((cc, cvf, cvt))
v2 = pd.DataFrame(merged, columns=["ts_code", "valid_from", "valid_to"])
v2.to_csv(f"{OUT}\\成员区间_v2两段式_全史.csv", index=False, encoding="utf-8-sig")
print(f"[5] v1 区间 {len(iv1)} ∪ 窗口 {len(win_iv)} → v2 全史 {len(v2)} 条 / {v2['ts_code'].nunique()} 只"
      f"（v1 单独 {iv1['ts_code'].nunique()} 只）→ 成员区间_v2两段式_全史.csv")

# ---------- 抽查：任取 2 家打印事件链人工核对 ----------
for ts in v2["ts_code"].sample(2, random_state=7):
    print(f"\n--- 抽查 {ts} ---")
    print("正式（ed, eff, yoy, qoq, ok1）:")
    print(fin[fin["ts_code"] == ts].tail(5)[["ed", "eff", "yoy", "qoq", "ok1"]].to_string(index=False))
    print("预告（ed, ann, type, s_lo/万, q_prev/万, f_ok）:")
    print(fq[fq["ts_code"] == ts].tail(3)[["ed", "ann_date", "type", "s_lo", "q_prev", "f_ok"]].to_string(index=False))
    print("v2 窗口/区间（近 5 段）:")
    print(v2[v2["ts_code"] == ts].tail(5).to_string(index=False))
