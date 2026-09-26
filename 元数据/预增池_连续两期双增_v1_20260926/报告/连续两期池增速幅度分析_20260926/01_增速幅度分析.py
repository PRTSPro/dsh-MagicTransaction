# -*- coding: utf-8 -*-
"""连续两期预增池（E1）增速幅度分析：同比/环比幅度对持有收益有没有预测力
三层证据（同池同机制，窗口 2023-09-26 ~ 2026-09-24）：
  1) 事件层：E1 入池事件持有收益（入池生效日→下一财报生效日收盘）按 同比/环比 五分位分层
     —— 分位在每个报告期内切（避免跨期宏观污染），t 用 Fama-MacBeth 式（按报告期聚类）；
  2) IC 层：每报告期 Spearman(幅度, 持有收益)，IC 均值 + t + IC>0 占比；
     对照组：全体主板财报事件（不限双增）的幅度 IC；
  3) 组合层：五分位等权日再平衡组合净值 + Q5-Q1 价差；加一期互相控制的截面回归。
数据依赖：预增池画像与规则优化_20260926/ 的 events/mainboard/close parquet。
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from _pool_lib import membership_matrix

SRC = r"F:\A-data\工作区\预增池画像与规则优化_20260926"
OUT = r"F:\A-data\工作区\连续两期池增速幅度分析_20260926"
WIN_START, WIN_END = pd.Timestamp("2023-09-26"), pd.Timestamp("2026-09-24")
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False

ev_all = pd.read_parquet(f"{SRC}\\events.parquet").sort_values(["ts_code", "ann", "ed"]).reset_index(drop=True)
mb = pd.read_parquet(f"{SRC}\\mainboard.parquet")
close = pd.read_parquet(f"{SRC}\\close.parquet")
cf = close.ffill()
R = cf / cf.shift(1) - 1
win_dates = R.index[(R.index >= WIN_START) & (R.index <= WIN_END)]

# ---------- 主板等权基线（相对超额基准） ----------
wbi = mb.rename(columns={"valid_from": "vf", "valid_to": "vt"})
wb = wbi[(wbi["vt"] >= WIN_START) & (wbi["vf"] <= WIN_END)].copy()
wb["vf"] = wb["vf"].clip(lower=WIN_START)
wb["vt"] = wb["vt"].clip(upper=WIN_END)
M_base = membership_matrix(wb, R.index, R.columns)
r_base = R.where(M_base).mean(axis=1)
g_base = (1 + r_base.fillna(0)).cumprod()          # 累计因子，窗口收益 = g[i1]/g[i0]

# ---------- E1 入池事件（带同比/环比幅度） ----------
fin = ev_all.sort_values(["ts_code", "ed", "ann"]).groupby(["ts_code", "ed"], as_index=False).tail(1)
fin = fin.sort_values(["ts_code", "ed"]).reset_index(drop=True)
ok1 = (fin["yoy"] > 0) & (fin["qoq"] > 0)
ok2 = ok1 & ok1.groupby(fin["ts_code"], sort=False).shift(1).fillna(False)
d = fin[["ts_code", "ann", "ed", "eff", "yoy", "qoq", "sales_yoy"]].copy()
d["ok2"] = ok2.values
d["eff_next"] = d.groupby("ts_code", sort=False)["eff"].shift(-1)
e1 = d[d["ok2"] & d["eff"].notna()].copy()
e1["open"] = e1["eff_next"].isna()
e1["exit"] = e1["eff_next"].fillna(WIN_END)
n_all_ev = len(e1)
e1 = e1[(e1["eff"] >= WIN_START) & (e1["eff"] <= WIN_END)].copy()
# ∩ 主板时点区间
e1 = e1.merge(mb, on="ts_code")
e1 = e1[(e1["eff"] >= e1["valid_from"]) & (e1["exit"] <= e1["valid_to"])].copy()
# 分位：每报告期内切五分位（rank 破并列；5=幅度最高）
e1["q_yoy"] = e1.groupby("ed")["yoy"].transform(
    lambda s: pd.qcut(s.rank(method="first"), 5, labels=[1, 2, 3, 4, 5])).astype(int)
e1["q_qoq"] = e1.groupby("ed")["qoq"].transform(
    lambda s: pd.qcut(s.rank(method="first"), 5, labels=[1, 2, 3, 4, 5])).astype(int)

# ---------- 持有收益 ----------
col = pd.Index(cf.columns).get_indexer(e1["ts_code"])
has_px = col >= 0
i0 = cf.index.searchsorted(e1["eff"].values)
i1 = cf.index.searchsorted(e1["exit"].values)
vals = cf.values
px0 = np.where(has_px, vals[np.clip(i0, 0, len(vals) - 1), np.clip(col, 0, vals.shape[1] - 1)], np.nan)
px1 = np.where(has_px, vals[np.clip(i1, 0, len(vals) - 1), np.clip(col, 0, vals.shape[1] - 1)], np.nan)
e1["ret"] = px1 / px0 - 1
j0 = R.index.searchsorted(e1["eff"].values)
j1 = R.index.searchsorted(e1["exit"].values)
e1["excess"] = (1 + e1["ret"]) / (g_base.values[j1] / g_base.values[j0]) - 1
n_nopx = int((~has_px | e1["ret"].isna()).sum())
e1 = e1[has_px & e1["ret"].notna()].copy()
e1["hold_days"] = i1 - i0
n_short = int((e1["hold_days"] < 5).sum())
e1 = e1[e1["hold_days"] >= 5].copy()
print(f"[1] E1 入池事件（窗口内∩主板）{n_all_ev} → 有价 {n_all_ev - n_nopx} → 持有≥5日 {len(e1)}"
      f"（剔除无价 {n_nopx}、过短 {n_short}；开放式持有 {int(e1['open'].sum())} 件按窗口末截断）")
print(f"    报告期 {e1['ed'].nunique()} 个（{e1['ed'].min().date()} ~ {e1['ed'].max().date()}），"
      f"持有天数中位 {e1['hold_days'].median():.0f}")

# ---------- 1) 事件层：五分位 + FM t ----------
def quint_stats(dim, qcol):
    rows = []
    for q in [1, 2, 3, 4, 5]:
        s = e1[e1[qcol] == q]
        pm = s.groupby("ed")["ret"].mean().dropna()
        px_ = s.groupby("ed")["excess"].mean().dropna()
        rows.append({"分位": f"Q{q}", "事件数": len(s),
                     "持有收益均值": s["ret"].mean(), "持有收益中位": s["ret"].median(),
                     "FM均值": pm.mean(),
                     "FM_t": pm.mean() / (pm.std(ddof=1) / np.sqrt(len(pm))) if len(pm) > 2 else np.nan,
                     "相对超额均值": s["excess"].mean(),
                     "FM超额t": px_.mean() / (px_.std(ddof=1) / np.sqrt(len(px_))) if len(px_) > 2 else np.nan})
    # Q5-Q1 价差（逐报告期配对差 → FM t）
    p5 = e1[e1[qcol] == 5].groupby("ed")["ret"].mean()
    p1 = e1[e1[qcol] == 1].groupby("ed")["ret"].mean()
    diff = (p5 - p1).dropna()
    rows.append({"分位": "Q5-Q1", "事件数": "", "持有收益均值": np.nan, "持有收益中位": np.nan,
                 "FM均值": diff.mean(),
                 "FM_t": diff.mean() / (diff.std(ddof=1) / np.sqrt(len(diff))),
                 "相对超额均值": np.nan, "FM超额t": np.nan})
    return pd.DataFrame(rows)

t_yoy = quint_stats("同比", "q_yoy")
t_qoq = quint_stats("环比", "q_qoq")
print("\n=== 事件层：按同比五分位（FM=按报告期聚类的均值检验）===")
print(t_yoy.to_string(index=False, float_format=lambda x: f"{x:+.4f}" if abs(x) < 10 else f"{x:.0f}"))
print("\n=== 事件层：按环比五分位 ===")
print(t_qoq.to_string(index=False, float_format=lambda x: f"{x:+.4f}" if abs(x) < 10 else f"{x:.0f}"))

# ---------- 2) IC 层 ----------
def ic_table(e_, val_cols, min_n=8):
    rows = []
    for val, name in val_cols:
        ic = e_.groupby("ed").apply(
            lambda g: g[val].rank().corr(g["ret"].rank()) if len(g) >= min_n else np.nan,
            include_groups=False).dropna()
        icx = e_.groupby("ed").apply(
            lambda g: g[val].rank().corr(g["excess"].rank()) if len(g) >= min_n else np.nan,
            include_groups=False).dropna()
        rows.append({"幅度": name, "样本": "E1入池事件", "期数": len(ic),
                     "IC均值": ic.mean(), "IC_t": ic.mean() / ic.std(ddof=1) * np.sqrt(len(ic)),
                     "IC>0占比": (ic > 0).mean(),
                     "超额IC均值": icx.mean(), "超额IC_t": icx.mean() / icx.std(ddof=1) * np.sqrt(len(icx))})
    return pd.DataFrame(rows), ic

ic_e1, ic_yoy_s = ic_table(e1, [("yoy", "同比"), ("qoq", "环比")])
# 对照组：全体主板事件（不限双增，每期最终披露行）
da = fin[(fin["eff"] >= WIN_START) & (fin["eff"] <= WIN_END) &
         fin["yoy"].notna() & fin["qoq"].notna()].copy()
da = da.merge(mb, on="ts_code")
da = da[(da["eff"] >= da["valid_from"])].copy()
da["exit"] = da.groupby("ts_code", sort=False)["eff"].shift(-1).fillna(WIN_END)
da = da[da["exit"] <= da["valid_to"]]
ca = pd.Index(cf.columns).get_indexer(da["ts_code"])
ha = ca >= 0
k0 = cf.index.searchsorted(da["eff"].values)
k1 = cf.index.searchsorted(da["exit"].values)
da["ret"] = np.where(ha, vals[np.clip(k1, 0, len(vals) - 1), np.clip(ca, 0, vals.shape[1] - 1)] /
                     vals[np.clip(k0, 0, len(vals) - 1), np.clip(ca, 0, vals.shape[1] - 1)] - 1, np.nan)
da["excess"] = np.where(ha, (1 + da["ret"]) / (g_base.values[k1] / g_base.values[k0]) - 1, np.nan)
da = da[ha & da["ret"].notna() & ((k1 - k0) >= 5)]
ic_all, _ = ic_table(da, [("yoy", "同比"), ("qoq", "环比")])
ic_all["样本"] = "全体主板事件(对照)"
ic_tab = pd.concat([ic_e1, ic_all], ignore_index=True)
print("\n=== IC 层：Spearman(幅度, 持有收益)，按报告期 ===")
print(ic_tab.to_string(index=False, float_format=lambda x: f"{x:+.3f}"))
ic_yoy_s.to_csv(f"{OUT}\\IC序列_同比.csv", encoding="utf-8-sig")

# ---------- 3) 组合层：五分位组合 ----------
def quint_portfolios(qcol):
    vs, rs = {}, {}
    for q in [1, 2, 3, 4, 5]:
        iv = e1[e1[qcol] == q][["ts_code", "eff", "exit"]].rename(columns={"eff": "vf", "exit": "vt"})
        w = iv[(iv["vt"] >= WIN_START) & (iv["vf"] <= WIN_END)].copy()
        w["vf"] = w["vf"].clip(lower=WIN_START)
        w["vt"] = w["vt"].clip(upper=WIN_END)
        M = membership_matrix(w, R.index, R.columns)
        v, r, _ = __import__("_pool_lib").ew_index(R, M)
        vs[q], rs[q] = v.loc[win_dates], r.loc[win_dates]
    return vs, rs

vs_y, rs_y = quint_portfolios("q_yoy")
vs_q, rs_q = quint_portfolios("q_qoq")

def layer_stats(vs, rs, tag):
    rows = []
    for q in [1, 2, 3, 4, 5]:
        rows.append({"层": f"Q{q}", **_stats(vs[q], rs[q])})
    sp = (rs[5] - rs[1]).fillna(0)
    vsp = 100 * (1 + sp).cumprod()
    yrs = (vsp.index[-1] - vsp.index[0]).days / 365.25
    rows.append({"层": "Q5-Q1", "累计": vsp.iloc[-1] / 100 - 1,
                 "年化": (vsp.iloc[-1] / 100) ** (1 / yrs) - 1,
                 "波动": sp.std() * np.sqrt(244),
                 "夏普": ((vsp.iloc[-1] / 100) ** (1 / yrs) - 1) / (sp.std() * np.sqrt(244)),
                 "最大回撤": (vsp / vsp.cummax() - 1).min()})
    return pd.DataFrame(rows)

def _stats(v, r):
    r = r.dropna()
    yrs = (v.index[-1] - v.index[0]).days / 365.25
    cagr = (v.iloc[-1] / 100) ** (1 / yrs) - 1
    vol = r.std() * np.sqrt(244)
    return {"累计": v.iloc[-1] / 100 - 1, "年化": cagr, "波动": vol,
            "夏普": cagr / vol if vol > 0 else np.nan,
            "最大回撤": (v / v.cummax() - 1).min()}

lay_y, lay_q = layer_stats(vs_y, rs_y, "同比"), layer_stats(vs_q, rs_q, "环比")
print("\n=== 组合层：同比五分位（等权日再平衡）===")
print(lay_y.to_string(index=False, float_format=lambda x: f"{x:+.3f}"))
print("\n=== 组合层：环比五分位 ===")
print(lay_q.to_string(index=False, float_format=lambda x: f"{x:+.3f}"))

# ---------- 截面回归：excess ~ z_yoy + z_qoq + 报告期固定效应，按期聚类 ----------
zy = e1.groupby("ed")["yoy"].transform(lambda s: (s - s.mean()) / (s.std() or 1))
zq = e1.groupby("ed")["qoq"].transform(lambda s: (s - s.mean()) / (s.std() or 1))
eds = sorted(e1["ed"].unique())
D = np.column_stack([(e1["ed"] == e).values.astype(float) for e in eds[1:]])
X = np.column_stack([np.ones(len(e1)), zy.values, zq.values, D])
y = e1["excess"].values
XtXi = np.linalg.pinv(X.T @ X)
b = XtXi @ (X.T @ y)
resid = y - X @ b
meat = np.zeros((X.shape[1], X.shape[1]))
for e in eds:
    m = (e1["ed"] == e).values
    Xg, eg = X[m], resid[m]
    meat += Xg.T @ np.outer(eg, eg) @ Xg
V = XtXi @ meat @ XtXi
se = np.sqrt(np.diag(V))
reg = pd.DataFrame({"系数": b[:3], "聚类t": b[:3] / se[:3]},
                   index=["截距", "z_同比", "z_环比"])
print("\n=== 截面回归（相对超额 ~ 同比+环比+报告期固定效应，按期聚类）===")
print(reg.to_string(float_format=lambda x: f"{x:+.3f}"))

# ---------- 落盘 ----------
t_yoy.to_csv(f"{OUT}\\事件层五分位_同比.csv", index=False, encoding="utf-8-sig")
t_qoq.to_csv(f"{OUT}\\事件层五分位_环比.csv", index=False, encoding="utf-8-sig")
ic_tab.to_csv(f"{OUT}\\幅度IC汇总.csv", index=False, encoding="utf-8-sig")
reg.to_csv(f"{OUT}\\截面回归.csv", encoding="utf-8-sig")
lay_y.to_csv(f"{OUT}\\组合层五分位_同比.csv", index=False, encoding="utf-8-sig")
lay_q.to_csv(f"{OUT}\\组合层五分位_环比.csv", index=False, encoding="utf-8-sig")
e1[["ts_code", "ed", "eff", "exit", "yoy", "qoq", "q_yoy", "q_qoq", "ret", "excess", "hold_days", "open"]] \
    .to_csv(f"{OUT}\\事件明细.csv", index=False, encoding="utf-8-sig")

# ---------- 图 ----------
COLORS = {1: "#2e6fb7", 2: "#7fa8d9", 3: "#95a5a6", 4: "#e8a838", 5: "#c0392b"}
def plot_q(vs, rs, spread, fname, dim_name):
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(12.5, 8), sharex=True,
                                 gridspec_kw={"height_ratios": [2.6, 1], "hspace": 0.07})
    for q in [5, 4, 3, 2, 1]:
        a1.plot(vs[q].index, vs[q].values, color=COLORS[q],
                lw=2.2 if q in (1, 5) else 1.1, label=f"Q{q}（{vs[q].iloc[-1]:.1f}）")
    a1.axhline(100, color="#bbbbbb", lw=0.8, ls=":")
    a1.set_ylabel("净值（起点=100）")
    a1.legend(loc="upper left", frameon=False, fontsize=9.5, ncol=2)
    a1.grid(alpha=0.25)
    a1.set_title(f"E1 池内按{dim_name}幅度五分位的等权组合（Q5=幅度最高）\n"
                 f"2023-09-26 ~ 2026-09-24，入池生效日→下一财报生效日持有，等权日再平衡",
                 fontsize=12.5, loc="left")
    vsp = 100 * (1 + spread.fillna(0)).cumprod()
    a2.plot(vsp.index, vsp.values, color="#c0392b", lw=1.8)
    a2.axhline(100, color="#bbbbbb", lw=0.8, ls=":")
    a2.set_ylabel("Q5−Q1 价差净值")
    a2.grid(alpha=0.25)
    a2.xaxis.set_major_locator(mdates.YearLocator())
    a2.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    fig.text(0.99, 0.005, "分位在每个报告期内切（rank 破并列）；价差=Q5日收益−Q1日收益复利",
             ha="right", fontsize=7.5, color="#888888")
    fig.savefig(f"{OUT}\\{fname}", dpi=150, bbox_inches="tight")
    plt.close(fig)

plot_q(vs_y, rs_y, rs_y[5] - rs_y[1], "分位组合_同比.png", "同比")
plot_q(vs_q, rs_q, rs_q[5] - rs_q[1], "分位组合_环比.png", "环比")
print("\n[9] 已写 事件层/IC/回归/组合层 CSV + 事件明细 + 两张分位组合图")
