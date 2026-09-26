# -*- coding: utf-8 -*-
"""读取 01 脚本落盘的 指数日序列.csv，画净值对比 + 成分数双面板图"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd

OUT_DIR = r"F:\A-data\工作区\连续年报预增池指数_20260926"
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False

df = pd.read_csv(f"{OUT_DIR}\\指数日序列.csv", parse_dates=["trade_date"]).set_index("trade_date")
styles = {
    "预增池等权": dict(color="#c0392b", lw=2.4),
    "主板等权基线": dict(color="#7f8c8d", lw=1.8, ls="--"),
    "上证指数": dict(color="#8ea9d1", lw=1.1),
    "沪深300": dict(color="#2e6fb7", lw=1.3),
    "中证500": dict(color="#e8a838", lw=1.1),
    "中证1000": dict(color="#9467bd", lw=1.1),
}

fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12.5, 8.2), sharex=True,
                               gridspec_kw={"height_ratios": [3, 1], "hspace": 0.06})
for name in ["预增池等权", "主板等权基线", "上证指数", "沪深300", "中证500", "中证1000"]:
    s = df[name]
    ax1.plot(s.index, s.values, label=f"{name}（{s.iloc[-1]:.1f}）", **styles[name])
ax1.axhline(100, color="#bbbbbb", lw=0.8, ls=":")
ax1.set_ylabel("净值（起点=100）")
ax1.legend(loc="upper left", frameon=False, fontsize=10)
ax1.grid(alpha=0.25)
ax1.set_title("连续年报预增池等权指数 vs 基准（主板 · 单季归母净利润同比>0且环比>0 · 滚动最新一期）\n"
              "2023-09-26 ~ 2026-09-24，后复权收盘，公告次日生效，等权日再平衡",
              fontsize=12.5, loc="left")

ax2.fill_between(df.index, df["成分数"], color="#2e6fb7", alpha=0.35, step="post")
ax2.plot(df.index, df["成分数"], color="#2e6fb7", lw=0.9, drawstyle="steps-post")
ax2.set_ylabel("池成分数")
ax2.grid(alpha=0.25)
ax2.set_ylim(bottom=0)
ax2.annotate(f"中位 {int(df['成分数'].median())}", xy=(df.index[int(len(df)*0.35)], int(df["成分数"].median())),
             fontsize=9, color="#1a4a80", va="bottom")

for ax in (ax1, ax2):
    ax.xaxis.set_major_locator(mdates.YearLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
fig.text(0.99, 0.005, "数据：financial.duckdb(tsh_fina_indicator) × pools.duckdb(mainboard) × minute_v2.duckdb(day_adj 后复权) × index.duckdb",
         ha="right", fontsize=7.5, color="#888888")
fig.savefig(f"{OUT_DIR}\\净值对比_20260926.png", dpi=150, bbox_inches="tight")
print("已写 净值对比_20260926.png")
