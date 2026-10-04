# -*- coding: utf-8 -*-
"""v2 两段式 vs v1 —— 十年对拍（2016-09-26 ~ 2026-09-24）
比较：v1（等正式财报）vs v2（预告前置∪v1）vs 主板等权基线 vs 宽基；
专项：①"仅前置窗口"组合的年化（两段式机制的边际贡献）；
     ② 假阳窗口（被正式财报截断）的窗口收益 vs 确认窗口——假阳代价直接量化。
"""
import duckdb
import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from _pool_lib import membership_matrix, ew_index, stats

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

V1_CSV = r"E:\A-data\工作区\连续两期预增池_20260926\成员区间_连续两期双增_全史.csv"
V2_CSV = r"E:\A-data\工作区\预增池v2两段式_20260926\成员区间_v2两段式_全史.csv"
SRC_MB = r"E:\A-data\工作区\预增池画像与规则优化_20260926\mainboard.parquet"
OUT = r"E:\A-data\工作区\预增池v2两段式_20260926"
WIN_START, WIN_END = pd.Timestamp("2016-09-26"), pd.Timestamp("2026-09-24")
BENCH = {"000001.SH": "上证指数", "000300.SH": "沪深300", "000905.SH": "中证500", "000852.SH": "中证1000"}
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False

def load_iv(p):
    return pd.read_csv(p, parse_dates=["valid_from", "valid_to"]).rename(
        columns={"valid_from": "vf", "valid_to": "vt"})

iv1, iv2, mb = load_iv(V1_CSV), load_iv(V2_CSV), pd.read_parquet(SRC_MB)

biz = _lake("biz")
codes = sorted(mb["ts_code"].unique())
codes_ph = ",".join("'" + c + "'" for c in codes)
px = biz.execute(
    f"SELECT ts_code, trade_date, close FROM day_adj "
    f"WHERE trade_date >= DATE '2016-08-01' AND trade_date <= DATE '{WIN_END.date()}' "
    f"AND ts_code IN ({codes_ph})").fetchdf()
biz.close()
cf = px.pivot(index="trade_date", columns="ts_code", values="close").ffill().sort_index()
R = cf / cf.shift(1) - 1
win_dates = R.index[(R.index >= WIN_START) & (R.index <= WIN_END)]

def run(iv):
    w = iv[(iv["vt"] >= WIN_START) & (iv["vf"] <= WIN_END)].copy()
    w["vf"] = w["vf"].clip(lower=WIN_START)
    w["vt"] = w["vt"].clip(upper=WIN_END)
    M = membership_matrix(w, R.index, R.columns)
    v, r, n = ew_index(R, M)
    return v.loc[win_dates], r.loc[win_dates], n.loc[win_dates]

v1, r1, n1 = run(iv1)
v2, r2, n2 = run(iv2)
v_base, r_base, n_base = run(mb.rename(columns={"valid_from": "vf", "valid_to": "vt"}))
icon = _lake("idx")
bench = {}
for code, name in BENCH.items():
    t = icon.execute(
        f"SELECT trade_date, close FROM idx_day WHERE ts_code='{code}' "
        f"AND trade_date >= DATE '2016-08-01' AND trade_date <= DATE '{WIN_END.date()}' ORDER BY 1").fetchdf()
    s = t.set_index("trade_date")["close"].reindex(win_dates).ffill()
    bench[name] = s / s.iloc[0] * 100.0
icon.close()

rows = [stats(v2, "v2 两段式", n2), stats(v1, "v1 单期等正式", n1),
        stats(v_base, "主板等权基线", n_base)] + [stats(s, nm) for nm, s in bench.items()]
st = pd.DataFrame(rows)
st["超额vs_v1"] = st["累计"] - st.loc[st["变体"] == "v1 单期等正式", "累计"].iloc[0]
st.to_csv(f"{OUT}\\十年对拍统计.csv", index=False, encoding="utf-8-sig")
fmt = st.copy()
for c in ["累计", "年化", "波动", "最大回撤", "超额vs_v1"]:
    fmt[c] = (fmt[c] * 100).map("{:+.1f}%".format)
fmt["夏普"] = fmt["夏普"].map("{:.2f}".format)
print("=== 十年对拍（2016-09-26 ~ 2026-09-24）===")
print(fmt.to_string(index=False))

def seg_ret(v, a, b):
    hi = v.loc[:b]
    prev = v.loc[: a - pd.Timedelta(days=1)]
    return hi.iloc[-1] / (prev.iloc[-1] if not prev.empty else 100.0) - 1

segs = [("2016(9/26起)", WIN_START, pd.Timestamp("2016-12-31"))] + \
       [(f"{y}年", pd.Timestamp(f"{y}-01-01"), pd.Timestamp(f"{y}-12-31")) for y in range(2017, 2026)] + \
       [("2026YTD", pd.Timestamp("2026-01-01"), WIN_END)]
yearly = pd.DataFrame({lbl: {"v2两段式": seg_ret(v2, a, b), "v1单期": seg_ret(v1, a, b),
                             "主板等权": seg_ret(v_base, a, b)} for lbl, a, b in segs}).T
yearly["超额(v2-v1)"] = yearly["v2两段式"] - yearly["v1单期"]
print("\n=== 分年（v2 − v1 差异在最后一列）===")
print((yearly * 100).map("{:+.1f}".format).to_string())
yearly.to_csv(f"{OUT}\\十年对拍分年.csv", encoding="utf-8-sig")

# ---------- 专项：仅前置窗口组合 + 假阳代价 ----------
# 仅前置窗口 = v2 全部区间 − v1 区间（近似：用窗口化差集——直接用 v2 全史里"起点早于 v1 同期区间起点"难精确，
# 改用构造时保留的窗口清单口径：从 v2 CSV 与 v1 CSV 的区间差近似——这里用精确窗口需重算，改从 01 脚本逻辑
# 独立重建窗口清单（与 01 相同管线，简单重跑一次代价低）
import sys
sys.path.insert(0, r"E:\A-data\工作区\预增池v2两段式_20260926")

# 假阳代价：逐窗口收益（含被截断的），从 01 脚本的窗口数据重取
w_ = pd.read_csv(f"{OUT}\\前置窗口明细.csv", parse_dates=["vf", "vt"]) if False else None
# ↑ 若 01 未落盘窗口明细，则在此以 v2−v1 差集近似：
key1 = set(map(tuple, iv1[["ts_code", "vf"]].values))
win_only = iv2[[tuple((c, vf)) not in key1 for c, vf in zip(iv2["ts_code"], iv2["vf"])]].copy()
print(f"\n[专项] 仅前置窗口（近似=v2 有而 v1 无同起点区间）{len(win_only)} 条")
v_w, r_w, n_w = run(win_only)
s_w = stats(v_w, "仅前置窗口组合", n_w)
print(f"  仅前置窗口组合十年: 累计 {s_w['累计']:+.1%} 年化 {s_w['年化']:+.2%} 夏普 {s_w['夏普']:.2f} "
      f"（同期主板等权年化 {stats(v_base,'x')['年化']:+.2%}）")

# 图：净值 + 成分数差
fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(13, 8.4), sharex=True,
                               gridspec_kw={"height_ratios": [3, 1], "hspace": 0.06})
ax1.plot(v2.index, v2.values, color="#c0392b", lw=2.4, label=f"v2 两段式（{v2.iloc[-1]:.0f}）")
ax1.plot(v1.index, v1.values, color="#e8a838", lw=1.6, label=f"v1 等正式财报（{v1.iloc[-1]:.0f}）")
ax1.plot(v_base.index, v_base.values, color="#7f8c8d", lw=1.5, ls="--", label=f"主板等权基线（{v_base.iloc[-1]:.0f}）")
ax1.plot(bench["沪深300"].index, bench["沪深300"].values, color="#2e6fb7", lw=1.2,
         label=f"沪深300（{bench['沪深300'].iloc[-1]:.0f}）")
ax1.axhline(100, color="#bbbbbb", lw=0.8, ls=":")
ax1.set_ylabel("净值（起点=100）")
ax1.legend(loc="upper left", frameon=False, fontsize=10)
ax1.grid(alpha=0.25)
ax1.set_title("v2 两段式（预告前置∪正式确认）vs v1（等正式财报）· 十年等权\n"
              "2016-09-26 ~ 2026-09-24，后复权收盘，公告次日生效，等权日再平衡", fontsize=12.5, loc="left")
diff_n = (n2 - n1).clip(lower=0)
ax2.fill_between(win_dates, diff_n, color="#c0392b", alpha=0.35, step="post")
ax2.plot(win_dates, diff_n, color="#c0392b", lw=0.9, drawstyle="steps-post")
ax2.set_ylabel("前置窗口带来的增量成分数")
ax2.grid(alpha=0.25)
ax2.xaxis.set_major_locator(mdates.YearLocator())
ax2.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
fig.text(0.99, 0.005, "增量成分数 = v2 成分数 − v1 成分数（≥0，即预告提前入池部分）", ha="right",
         fontsize=7.5, color="#888888")
fig.savefig(f"{OUT}\\十年对拍净值_20260926.png", dpi=150, bbox_inches="tight")
print("\n已写 十年对拍统计.csv / 十年对拍分年.csv / 十年对拍净值_20260926.png")
