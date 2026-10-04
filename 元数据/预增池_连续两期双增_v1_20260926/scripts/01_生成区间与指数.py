# -*- coding: utf-8 -*-
"""连续两期预增池（E1）落地：全史区间 CSV + 等权指数与正式图
规则（用户 2026-09-26 拍板）：连续两期单季归母净利润 同比>0 且 环比>0（滚动最新两期），
仅主板，公告次日生效；等权日再平衡、后复权收盘。
数据依赖：预增池画像与规则优化_20260926/ 的 events/mainboard/close parquet（00_准备数据.py 生成）。
"""
import duckdb
import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from _pool_lib import build_intervals, intersect_mainboard, membership_matrix, ew_index, stats

# ── 2026-09-30 池资产化：旧单体库（financial / minute_v2 / pools / index.duckdb）
#    已随 DuckLake 迁移删除 —— 本脚本改挂**在役 lake**：lake_attach(use=True) 后
#    无前缀表名照旧可用，其余代码零改动。
import sys as _sys
_sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import lake_attach as _lake_attach, notify_backup


def _lake(key: str, ro: bool = True):
    """按 lake 键取连接（use=True → 表名无前缀；ro=False 用于写侧表）。"""
    con = duckdb.connect()
    _lake_attach(con, key, ro=ro, use=True)
    return con

SRC = r"E:\A-data\工作区\预增池画像与规则优化_20260926"
OUT = r"E:\A-data\工作区\连续两期预增池_20260926"
IDX_DB = "idx"    # lake 键（2026-09-30 前为旧单体库 index.duckdb，已退役）
WIN_START, WIN_END = pd.Timestamp("2023-09-26"), pd.Timestamp("2026-09-24")
BENCH = {"000001.SH": "上证指数", "000300.SH": "沪深300", "000905.SH": "中证500", "000852.SH": "中证1000"}
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False

ev = pd.read_parquet(f"{SRC}\\events.parquet").sort_values(["ts_code", "ann", "ed"]).reset_index(drop=True)
mb = pd.read_parquet(f"{SRC}\\mainboard.parquet")
close = pd.read_parquet(f"{SRC}\\close.parquet")

# ---------- 1. E1 事件（每(票,报告期)最终披露，期序内连续两期双增） ----------
fin = ev.sort_values(["ts_code", "ed", "ann"]).groupby(["ts_code", "ed"], as_index=False).tail(1)
fin = fin.sort_values(["ts_code", "ed"]).reset_index(drop=True)
ok1 = (fin["yoy"] > 0) & (fin["qoq"] > 0)
ok2 = ok1 & ok1.groupby(fin["ts_code"], sort=False).shift(1).fillna(False)

iv_e1 = intersect_mainboard(build_intervals(fin, ok2), mb)
iv_e1_out = iv_e1.rename(columns={"vf": "valid_from", "vt": "valid_to"})
iv_e1_out.to_csv(f"{OUT}\\成员区间_连续两期双增_全史.csv", index=False, encoding="utf-8-sig")
print(f"[1] E1 全史区间 {len(iv_e1_out)} 条、{iv_e1_out['ts_code'].nunique()} 只 → 成员区间_连续两期双增_全史.csv")

# 旧口径 R0（对照）
ok0 = (ev["yoy"] > 0) & (ev["qoq"] > 0)
iv_r0 = intersect_mainboard(build_intervals(ev, ok0), mb)

# ---------- 2. 等权指数（同窗口同机制） ----------
cf = close.ffill()
R = cf / cf.shift(1) - 1
win_dates = R.index[(R.index >= WIN_START) & (R.index <= WIN_END)]

def run(iv):
    w = iv[(iv["vt"] >= WIN_START) & (iv["vf"] <= WIN_END)].copy()
    w["vf"] = w["vf"].clip(lower=WIN_START)
    w["vt"] = w["vt"].clip(upper=WIN_END)
    M = membership_matrix(w, R.index, R.columns)
    v, r, n = ew_index(R, M)
    return v.loc[win_dates], n.loc[win_dates]

v_e1, n_e1 = run(iv_e1)
v_r0, n_r0 = run(iv_r0)
M_base = membership_matrix(
    mb.rename(columns={"valid_from": "vf", "valid_to": "vt"})
      .pipe(lambda d: d[(d["vt"] >= WIN_START) & (d["vf"] <= WIN_END)])
      .assign(vf=lambda d: d["vf"].clip(lower=WIN_START), vt=lambda d: d["vt"].clip(upper=WIN_END)),
    R.index, R.columns)
v_base, _, n_base = ew_index(R, M_base)
v_base = v_base.loc[win_dates]

icon = _lake(IDX_DB)
bench = {}
for code, name in BENCH.items():
    t = icon.execute(
        f"SELECT trade_date, close FROM idx_day WHERE ts_code='{code}' "
        f"AND trade_date >= DATE '2023-08-01' AND trade_date <= DATE '{WIN_END.date()}' ORDER BY 1"
    ).fetchdf()
    s = t.set_index("trade_date")["close"].reindex(win_dates).ffill()
    bench[name] = s / s.iloc[0] * 100.0
icon.close()

rows = [stats(v_e1, "连续两期双增池", n_e1), stats(v_r0, "旧口径：单期双增", n_r0), stats(v_base, "主板等权基线")] + \
       [stats(s, nm) for nm, s in bench.items()]
st = pd.DataFrame(rows)
st.to_csv(f"{OUT}\\指数统计_20260926.csv", index=False, encoding="utf-8-sig")
fmt = st.copy()
for c in ["累计", "年化", "波动", "最大回撤"]:
    fmt[c] = (fmt[c] * 100).map("{:+.1f}%".format)
fmt["夏普"] = fmt["夏普"].map("{:.2f}".format)
print("\n=== E1 指数统计（2023-09-26 ~ 2026-09-24）===")
print(fmt.to_string(index=False))
chg = (membership_matrix(
    iv_e1[(iv_e1["vt"] >= WIN_START) & (iv_e1["vf"] <= WIN_END)]
    .assign(vf=lambda d: d["vf"].clip(lower=WIN_START), vt=lambda d: d["vt"].clip(upper=WIN_END)),
    R.index, R.columns).loc[win_dates]
    != membership_matrix(
    iv_e1[(iv_e1["vt"] >= WIN_START) & (iv_e1["vf"] <= WIN_END)]
    .assign(vf=lambda d: d["vf"].clip(lower=WIN_START), vt=lambda d: d["vt"].clip(upper=WIN_END)),
    R.index, R.columns).loc[win_dates].shift(fill_value=False)).any(axis=1).sum()
print(f"\nE1 成分数 min/中位/max = {n_e1.min()}/{int(n_e1.median())}/{n_e1.max()}，"
      f"期末({win_dates[-1].date()}) {int(n_e1.iloc[-1])}，调仓日占比 {chg/len(win_dates):.0%}")

pd.DataFrame({"成分数": n_e1.astype(int), "连续两期双增池": v_e1, "旧口径_单期双增": v_r0,
              "主板等权基线": v_base, **bench}).to_csv(f"{OUT}\\指数日序列_20260926.csv", encoding="utf-8-sig")

# ---------- 3. 正式图 ----------
fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12.5, 8.2), sharex=True,
                               gridspec_kw={"height_ratios": [3, 1], "hspace": 0.06})
series = [("连续两期双增池", v_e1, dict(color="#c0392b", lw=2.4)),
          ("主板等权基线", v_base, dict(color="#7f8c8d", lw=1.8, ls="--")),
          ("上证指数", bench["上证指数"], dict(color="#8ea9d1", lw=1.1)),
          ("沪深300", bench["沪深300"], dict(color="#2e6fb7", lw=1.3)),
          ("中证500", bench["中证500"], dict(color="#e8a838", lw=1.1)),
          ("中证1000", bench["中证1000"], dict(color="#9467bd", lw=1.1))]
for name, s, kw in series:
    ax1.plot(s.index, s.values, label=f"{name}（{s.iloc[-1]:.1f}）", **kw)
ax1.axhline(100, color="#bbbbbb", lw=0.8, ls=":")
ax1.set_ylabel("净值（起点=100）")
ax1.legend(loc="upper left", frameon=False, fontsize=10)
ax1.grid(alpha=0.25)
ax1.set_title("连续两期预增池等权指数 vs 基准（主板 · 连续两期单季归母净利同比>0且环比>0 · 滚动）\n"
              "2023-09-26 ~ 2026-09-24，后复权收盘，公告次日生效，等权日再平衡",
              fontsize=12.5, loc="left")
ax2.fill_between(win_dates, n_e1, color="#2e6fb7", alpha=0.35, step="post")
ax2.plot(win_dates, n_e1, color="#2e6fb7", lw=0.9, drawstyle="steps-post")
ax2.set_ylabel("池成分数")
ax2.grid(alpha=0.25)
ax2.set_ylim(bottom=0)
ax2.annotate(f"中位 {int(n_e1.median())}", xy=(win_dates[int(len(win_dates)*0.35)], int(n_e1.median())),
             fontsize=9, color="#1a4a80", va="bottom")
for ax in (ax1, ax2):
    ax.xaxis.set_major_locator(mdates.YearLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
fig.text(0.99, 0.005, "数据：financial.duckdb(tsh_fina_indicator) × pools.duckdb(mainboard) × minute_v2.duckdb(day_adj 后复权) × index.duckdb",
         ha="right", fontsize=7.5, color="#888888")
fig.savefig(f"{OUT}\\连续两期池净值对比_20260926.png", dpi=150, bbox_inches="tight")

fig2, ax = plt.subplots(figsize=(12.5, 5.2))
ax.plot(v_r0.index, v_r0.values, color="#95a5a6", lw=1.5, ls=":",
        label=f"旧口径：单期双增（{v_r0.iloc[-1]:.1f}）")
ax.plot(v_base.index, v_base.values, color="#2c3e50", lw=1.5, ls="--",
        label=f"主板等权基线（{v_base.iloc[-1]:.1f}）")
ax.plot(v_e1.index, v_e1.values, color="#c0392b", lw=2.3,
        label=f"连续两期双增（{v_e1.iloc[-1]:.1f}）")
ax.axhline(100, color="#bbbbbb", lw=0.8, ls=":")
ax.set_ylabel("净值（起点=100）")
ax.set_title("规则升级效果：连续两期双增 vs 旧口径（单期双增）vs 主板等权\n"
             "2023-09-26 ~ 2026-09-24，等权日再平衡", fontsize=12.5, loc="left")
ax.legend(loc="upper left", frameon=False, fontsize=10)
ax.grid(alpha=0.3)
fig2.text(0.99, 0.005, "同窗口同机制对拍；差异全部来自选池规则", ha="right", fontsize=7.5, color="#888888")
fig2.savefig(f"{OUT}\\连续两期vs旧口径_20260926.png", dpi=150, bbox_inches="tight")
print("\n[3] 已写 连续两期池净值对比_20260926.png / 连续两期vs旧口径_20260926.png / 指数统计与日序列 CSV")
