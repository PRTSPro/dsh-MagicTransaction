# -*- coding: utf-8 -*-
"""连续两期预增池（E1）等权指数 —— 近十年表现（2016-09-26 ~ 2026-09-24）
复用全史区间 CSV（连续两期预增池_20260926/01 生成，2009 起、含退市股无幸存者偏差）；
价格 day_adj 后复权；基准 index.duckdb；主板等权基线同机制对拍。
口径注记：002（中小板）在 2021-04 两板合并前按 universe 现口径计入"主板"。
"""
import duckdb
import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from _pool_lib import membership_matrix, ew_index, stats

SRC_IV = r"F:\A-data\工作区\连续两期预增池_20260926\成员区间_连续两期双增_全史.csv"
SRC_MB = r"F:\A-data\工作区\预增池画像与规则优化_20260926\mainboard.parquet"
OUT = r"F:\A-data\工作区\连续两期池十年表现_20260926"
WIN_START, WIN_END = pd.Timestamp("2016-09-26"), pd.Timestamp("2026-09-24")
PULL_START = "2016-08-01"
BENCH = {"000001.SH": "上证指数", "000300.SH": "沪深300", "000905.SH": "中证500", "000852.SH": "中证1000"}
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False

iv = pd.read_csv(SRC_IV, parse_dates=["valid_from", "valid_to"]).rename(
    columns={"valid_from": "vf", "valid_to": "vt"})
mb = pd.read_parquet(SRC_MB)
codes = sorted(mb["ts_code"].unique())
codes_ph = ",".join("'" + c + "'" for c in codes)
biz = duckdb.connect(r"F:\A-data\minute_v2.duckdb", read_only=True)
px = biz.execute(
    f"SELECT ts_code, trade_date, close FROM day_adj "
    f"WHERE trade_date >= DATE '{PULL_START}' AND trade_date <= DATE '{WIN_END.date()}' "
    f"AND ts_code IN ({codes_ph})").fetchdf()
biz.close()
close = px.pivot(index="trade_date", columns="ts_code", values="close").sort_index()
cf = close.ffill()
R = cf / cf.shift(1) - 1
win_dates = R.index[(R.index >= WIN_START) & (R.index <= WIN_END)]
print(f"[1] 价格矩阵 {R.shape[0]} 日 × {R.shape[1]} 票；窗口 {win_dates[0].date()} ~ {win_dates[-1].date()} 共 {len(win_dates)} 交易日")

def pool_run(ivf):
    w = ivf[(ivf["vt"] >= WIN_START) & (ivf["vf"] <= WIN_END)].copy()
    w["vf"] = w["vf"].clip(lower=WIN_START)
    w["vt"] = w["vt"].clip(upper=WIN_END)
    M = membership_matrix(w, R.index, R.columns)
    v, r, n = ew_index(R, M)
    chg = (M.loc[win_dates] != M.loc[win_dates].shift(fill_value=False)).any(axis=1).sum()
    return v.loc[win_dates], r.loc[win_dates], n.loc[win_dates], chg

v_e1, r_e1, n_e1, chg_e1 = pool_run(iv)
v_base, r_base, n_base, _ = pool_run(mb.rename(columns={"valid_from": "vf", "valid_to": "vt"}))
print(f"[2] E1 成分数 min/中位/max = {n_e1.min()}/{int(n_e1.median())}/{n_e1.max()}，"
      f"期末 {int(n_e1.iloc[-1])}；调仓日占比 {chg_e1/len(win_dates):.0%}；主板等权中位 {int(n_base.median())}")

icon = duckdb.connect(r"F:\A-data\index.duckdb", read_only=True)
bench = {}
for code, name in BENCH.items():
    t = icon.execute(
        f"SELECT trade_date, close FROM idx_day WHERE ts_code='{code}' "
        f"AND trade_date >= DATE '{PULL_START}' AND trade_date <= DATE '{WIN_END.date()}' ORDER BY 1"
    ).fetchdf()
    s = t.set_index("trade_date")["close"].reindex(win_dates).ffill()
    bench[name] = s / s.iloc[0] * 100.0
icon.close()

rows = [stats(v_e1, "连续两期双增池", n_e1), stats(v_base, "主板等权基线", n_base)] + \
       [stats(s, nm) for nm, s in bench.items()]
st = pd.DataFrame(rows)
fmt = st.copy()
for c in ["累计", "年化", "波动", "最大回撤"]:
    fmt[c] = (fmt[c] * 100).map("{:+.1f}%".format)
fmt["夏普"] = fmt["夏普"].map("{:.2f}".format)
print("\n=== 十年统计（2016-09-26 ~ 2026-09-24）===")
print(fmt.to_string(index=False))
st.to_csv(f"{OUT}\\十年统计.csv", index=False, encoding="utf-8-sig")

segs = [("2016(9/26起)", WIN_START, pd.Timestamp("2016-12-31"))] + \
       [(f"{y}年", pd.Timestamp(f"{y}-01-01"), pd.Timestamp(f"{y}-12-31")) for y in range(2017, 2026)] + \
       [("2026YTD", pd.Timestamp("2026-01-01"), WIN_END)]
def seg_ret(v, a, b):
    hi = v.loc[:b]
    prev = v.loc[: a - pd.Timedelta(days=1)]
    return hi.iloc[-1] / (prev.iloc[-1] if not prev.empty else 100.0) - 1

series_map = {"连续两期双增池": v_e1, "主板等权基线": v_base, **{nm: s for nm, s in bench.items()}}
yearly = pd.DataFrame({lbl: {nm: seg_ret(v, a, b) for nm, v in series_map.items()} for lbl, a, b in segs}).T
yearly["超额(E1-主板等权)"] = yearly["连续两期双增池"] - yearly["主板等权基线"]
print("\n=== 分年收益 ===")
print((yearly * 100).map("{:+.1f}".format).to_string())
yearly.to_csv(f"{OUT}\\分年收益.csv", encoding="utf-8-sig")
pos = (yearly["超额(E1-主板等权)"] > 0).mean()
print(f"\n正超额年份占比 {pos:.0%}；年均超额 {yearly['超额(E1-主板等权)'].mean()*100:+.1f}pp")

pd.DataFrame({"成分数": n_e1.astype(int), "连续两期双增池": v_e1, "主板等权基线": v_base, **bench}) \
    .to_csv(f"{OUT}\\指数日序列_十年.csv", encoding="utf-8-sig")

# ---------- 图1：净值 + 成分数 ----------
fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(13, 8.4), sharex=True,
                               gridspec_kw={"height_ratios": [3, 1], "hspace": 0.06})
series = [("连续两期双增池", v_e1, dict(color="#c0392b", lw=2.4)),
          ("主板等权基线", v_base, dict(color="#7f8c8d", lw=1.8, ls="--")),
          ("上证指数", bench["上证指数"], dict(color="#8ea9d1", lw=1.1)),
          ("沪深300", bench["沪深300"], dict(color="#2e6fb7", lw=1.3)),
          ("中证500", bench["中证500"], dict(color="#e8a838", lw=1.1)),
          ("中证1000", bench["中证1000"], dict(color="#9467bd", lw=1.1))]
for name, s, kw in series:
    ax1.plot(s.index, s.values, label=f"{name}（{s.iloc[-1]:.0f}）", **kw)
ax1.axhline(100, color="#bbbbbb", lw=0.8, ls=":")
ax1.set_ylabel("净值（起点=100）")
ax1.legend(loc="upper left", frameon=False, fontsize=10, ncol=2)
ax1.grid(alpha=0.25)
ax1.set_title("连续两期预增池等权指数 · 近十年（主板 · 连续两期单季归母净利同比>0且环比>0 · 滚动）\n"
              "2016-09-26 ~ 2026-09-24，后复权收盘，公告次日生效，等权日再平衡",
              fontsize=12.5, loc="left")
ax2.fill_between(win_dates, n_e1, color="#2e6fb7", alpha=0.35, step="post")
ax2.plot(win_dates, n_e1, color="#2e6fb7", lw=0.9, drawstyle="steps-post")
ax2.set_ylabel("池成分数")
ax2.grid(alpha=0.25)
ax2.set_ylim(bottom=0)
ax2.annotate(f"中位 {int(n_e1.median())}", xy=(win_dates[int(len(win_dates)*0.3)], int(n_e1.median())),
             fontsize=9, color="#1a4a80", va="bottom")
ax2.xaxis.set_major_locator(mdates.YearLocator())
ax2.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
fig.text(0.99, 0.005, "数据：financial.duckdb(tsh_fina_indicator) × pools.duckdb(mainboard) × minute_v2.duckdb(day_adj 后复权) × index.duckdb",
         ha="right", fontsize=7.5, color="#888888")
fig.savefig(f"{OUT}\\十年净值对比_20260926.png", dpi=150, bbox_inches="tight")
plt.close(fig)

# ---------- 图2：分年收益 ----------
fig, ax = plt.subplots(figsize=(13, 5.2))
labels = list(yearly.index)
x = np.arange(len(labels))
w = 0.27
ax.bar(x - w, yearly["连续两期双增池"] * 100, w, label="连续两期双增池", color="#c0392b")
ax.bar(x, yearly["主板等权基线"] * 100, w, label="主板等权基线", color="#95a5a6")
ax.bar(x + w, yearly["沪深300"] * 100, w, label="沪深300", color="#2e6fb7")
for i, ex in enumerate(yearly["超额(E1-主板等权)"]):
    ax.text(i, max(yearly.iloc[i][["连续两期双增池", "主板等权基线", "沪深300"]]) * 100 + 2.5,
            f"{ex*100:+.0f}", ha="center", fontsize=9,
            color="#1a7a1a" if ex > 0 else "#a03030", fontweight="bold")
ax.axhline(0, color="#666666", lw=0.8)
ax.set_xticks(x, labels, rotation=30, ha="right")
ax.set_ylabel("年度收益（%）")
ax.set_title("分年收益：连续两期双增池 vs 主板等权 vs 沪深300（顶部数字为对主板等权的超额 pp）",
             fontsize=12, loc="left")
ax.legend(frameon=False, fontsize=10, loc="upper left")
ax.grid(axis="y", alpha=0.3)
fig.tight_layout()
fig.savefig(f"{OUT}\\分年收益对比_20260926.png", dpi=150, bbox_inches="tight")
print("\n[3] 已写 十年净值对比_20260926.png / 分年收益对比_20260926.png / 十年统计.csv / 分年收益.csv / 指数日序列_十年.csv")
