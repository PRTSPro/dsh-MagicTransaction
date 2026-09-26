# -*- coding: utf-8 -*-
"""连续年报预增池指数 —— 时点成员区间构建 + 等权指数计算（研究打样，Python 口径层）

口径（2026-09-26 用户确认）：
  - 单季归母净利润 同比>0 且 环比>0（tushare q_netprofit_yoy / q_netprofit_qoq）
  - 滚动最新一期：最新披露财报满足双增即在池，新财报不满足即出池
  - 仅 A 股主板（pools.duckdb mainboard 时点区间，含退市股，无幸存者偏差）
  - 生效时点：财报公告日(ann_date) 的次一交易日（规避盘后公告前视）
  - 等权、日再平衡；停牌日沿用最近收盘（ffill 自然产生当日 0 收益）
输出：成员区间全史 CSV / 指数日序列 CSV / 统计汇总 CSV / 净值对比 PNG
"""
import duckdb
import numpy as np
import pandas as pd

FIN_DB = r"F:\A-data\financial.duckdb"
BIZ_DB = r"F:\A-data\minute_v2.duckdb"
POOL_DB = r"F:\A-data\pools.duckdb"
IDX_DB = r"F:\A-data\index.duckdb"
OUT_DIR = r"F:\A-data\工作区\连续年报预增池指数_20260926"

WIN_START = pd.Timestamp("2023-09-26")   # 最近三年起点
WIN_END = pd.Timestamp("2026-09-24")     # 日线数据最新日
CAL_PULL_START = "2023-08-01"            # 收益率需要窗口前一日收盘，留缓冲
BENCH = {"000001.SH": "上证指数", "000300.SH": "沪深300", "000905.SH": "中证500", "000852.SH": "中证1000"}

# ---------- 1. 财报事件 → 成员区间（全史，自 2009 有交易日历起） ----------
con = duckdb.connect(FIN_DB, read_only=True)
cal = duckdb.connect(BIZ_DB, read_only=True)
cal_dates = cal.execute(
    "SELECT DISTINCT trade_date FROM day_adj WHERE trade_date >= DATE '2009-01-01' ORDER BY 1"
).fetchall()
cal.close()
cal_df = pd.DataFrame(cal_dates, columns=["trade_date"])
con.register("cal_df", cal_df)

# 事件去重：(票, 报告期, 公告日) 内取 update_flag 优先；(票, 报告期) 首次公告 + 有不同值修正时补一条修正事件
ev_sql = """
WITH raw AS (
  SELECT ts_code,
         try_strptime(ann_date, '%Y%m%d')::DATE AS ann,
         try_strptime(end_date, '%Y%m%d')::DATE AS ed,
         coalesce(q_netprofit_yoy > 0 AND q_netprofit_qoq > 0, FALSE) AS ok,
         row_number() OVER (PARTITION BY ts_code, end_date, ann_date
                            ORDER BY update_flag DESC NULLS LAST) AS rn
  FROM tsh_fina_indicator
  WHERE ann_date IS NOT NULL AND length(ann_date) = 8
    AND try_strptime(ann_date, '%Y%m%d')::DATE <= DATE '2026-09-24'
),
ev0 AS (SELECT ts_code, ann, ed, ok FROM raw WHERE rn = 1),
ranked AS (
  SELECT *,
         row_number() OVER (PARTITION BY ts_code, ed ORDER BY ann)      AS seq_first,
         row_number() OVER (PARTITION BY ts_code, ed ORDER BY ann DESC) AS seq_last,
         count(*)       OVER (PARTITION BY ts_code, ed)                 AS n_ann
  FROM ev0
),
evd AS (
  SELECT ts_code, ann, ed, ok FROM ranked WHERE seq_first = 1
  UNION ALL
  SELECT ts_code, ann, ed, ok FROM ranked WHERE seq_last = 1 AND n_ann > 1
),
e2 AS (
  SELECT e.*, (SELECT min(c.trade_date) FROM cal_df c WHERE c.trade_date > e.ann) AS eff
  FROM evd e
),
seq AS (
  SELECT ts_code, ok, eff,
         lead(eff) OVER (PARTITION BY ts_code ORDER BY ann, ed) AS eff_next
  FROM e2 WHERE eff IS NOT NULL
)
SELECT ts_code, eff AS valid_from, coalesce(eff_next, DATE '9999-12-31') AS valid_to
FROM seq WHERE ok
"""
fin_int = con.execute(ev_sql).fetchdf()
n_corr = con.execute("""
    SELECT count(*) FROM (
      SELECT ts_code, end_date FROM tsh_fina_indicator
      WHERE ann_date IS NOT NULL AND length(ann_date)=8 AND try_strptime(ann_date, '%Y%m%d')::DATE <= DATE '2026-09-24'
      GROUP BY 1, 2 HAVING count(DISTINCT ann_date) > 1
    )""").fetchone()[0]
con.close()
print(f"[1] 财报事件区间（全史）：{len(fin_int)} 条；含修正重披露的(票,报告期) {n_corr} 个")

# ---------- 2. 与主板时点区间求交 ----------
pcon = duckdb.connect(POOL_DB, read_only=True)
mb = pcon.execute(
    "SELECT ts_code, valid_from, coalesce(valid_to, DATE '9999-12-31') AS valid_to "
    "FROM pool_members WHERE pool='mainboard'"
).fetchdf()
pcon.close()
m = fin_int.merge(mb, on="ts_code", suffixes=("_fin", "_mb"))
m["vf"] = m[["valid_from_fin", "valid_from_mb"]].max(axis=1)
m["vt"] = m[["valid_to_fin", "valid_to_mb"]].min(axis=1)
m = m[m["vf"] <= m["vt"]][["ts_code", "vf", "vt"]]
m.to_csv(f"{OUT_DIR}\\成员区间_全史.csv", index=False, encoding="utf-8-sig")
n_codes = m["ts_code"].nunique()
print(f"[2] ∩主板后区间 {len(m)} 条，涉及 {n_codes} 只；已写 成员区间_全史.csv")

# 窗口内裁剪
w = m[(m["vt"] >= WIN_START) & (m["vf"] <= WIN_END)].copy()
w["vf"] = w["vf"].clip(lower=WIN_START)
w["vt"] = w["vt"].clip(upper=WIN_END)

# 主板等权基线：主板区间裁剪到窗口（须在拉价格前算好，价格矩阵要覆盖基线代码）
wb = mb.rename(columns={"valid_from": "vf", "valid_to": "vt"})
wb = wb[(wb["vt"] >= WIN_START) & (wb["vf"] <= WIN_END)].copy()
wb["vf"] = wb["vf"].clip(lower=WIN_START)
wb["vt"] = wb["vt"].clip(upper=WIN_END)

# ---------- 3. 日线矩阵（后复权收盘，覆盖预增池+主板基线全部代码） ----------
bcon = duckdb.connect(BIZ_DB, read_only=True)
codes_all = sorted(set(w["ts_code"]) | set(wb["ts_code"]))
codes_ph = ",".join("'" + c + "'" for c in codes_all)
px = bcon.execute(
    f"SELECT ts_code, trade_date, close FROM day_adj "
    f"WHERE trade_date >= DATE '{CAL_PULL_START}' AND trade_date <= DATE '{WIN_END.date()}' "
    f"AND ts_code IN ({codes_ph})"
).fetchdf()
bcon.close()
P = px.pivot(index="trade_date", columns="ts_code", values="close").sort_index()
dates = P.index
print(f"[3] 日线矩阵 {P.shape[0]} 日 × {P.shape[1]} 票（{dates[0].date()} ~ {dates[-1].date()}）")

def build_membership(intervals: pd.DataFrame) -> pd.DataFrame:
    arr = np.zeros((len(dates), len(P.columns)), dtype=bool)   # pandas 3.0 的 .values 只读，直接用 numpy
    col_ix = {c: i for i, c in enumerate(P.columns)}
    dts = dates.values
    for code, grp in intervals.groupby("ts_code"):
        j = col_ix.get(code)
        if j is None:
            continue
        for vf, vt in zip(grp["vf"], grp["vt"]):
            i0 = dts.searchsorted(np.datetime64(pd.Timestamp(vf)), side="left")
            i1 = dts.searchsorted(np.datetime64(pd.Timestamp(vt)), side="right")
            if i1 > i0:
                arr[i0:i1, j] = True
    return pd.DataFrame(arr, index=dates, columns=P.columns)

M_pool = build_membership(w)

M_base = build_membership(wb)

# ---------- 4. 等权日再平衡指数 ----------
Pf = P.ffill()
R = Pf / Pf.shift(1) - 1

def ew_index(M: pd.DataFrame):
    Rm = R.where(M)
    r = Rm.mean(axis=1)                      # 等权均值，NaN 自动剔除当日无价成员
    n = M.sum(axis=1)
    valid = Rm.notna().sum(axis=1)
    v = 100.0 * (1.0 + r.shift(fill_value=0.0)).cumprod()   # 首日净值=100（与基准 rebase 对齐）
    return v, r, n, valid

v_pool, r_pool, n_pool, valid_pool = ew_index(M_pool)
v_base, r_base, n_base, valid_base = ew_index(M_base)

win_dates = dates[(dates >= WIN_START) & (dates <= WIN_END)]
v_pool, v_base = v_pool.loc[win_dates], v_base.loc[win_dates]
n_pool, n_base = n_pool.loc[win_dates], n_base.loc[win_dates]
r_pool, r_base = r_pool.loc[win_dates], r_base.loc[win_dates]
print(f"[4] 窗口 {win_dates[0].date()} ~ {win_dates[-1].date()} 共 {len(win_dates)} 个交易日")
print(f"    预增池成分数 min/中位/max = {n_pool.min()}/{int(n_pool.median())}/{n_pool.max()}，"
      f"主板等权基线中位 {int(n_base.median())}")
chg = (M_pool.loc[win_dates] != M_pool.loc[win_dates].shift(fill_value=False)).any(axis=1).sum()
print(f"    成分集合发生变化（调仓日）{chg} 天，占 {chg/len(win_dates):.0%}")

# ---------- 5. 基准 ----------
icon = duckdb.connect(IDX_DB, read_only=True)
bdf = {}
for code, name in BENCH.items():
    t = icon.execute(
        f"SELECT trade_date, close FROM idx_day WHERE ts_code='{code}' "
        f"AND trade_date >= DATE '{CAL_PULL_START}' AND trade_date <= DATE '{WIN_END.date()}' ORDER BY 1"
    ).fetchdf()
    s = t.set_index("trade_date")["close"].reindex(win_dates).ffill()
    bdf[name] = s / s.iloc[0] * 100.0
icon.close()

# ---------- 6. 统计 ----------
def stats(v: pd.Series, label: str) -> dict:
    r = v.pct_change().dropna()
    yrs = (v.index[-1] - v.index[0]).days / 365.25
    cagr = (v.iloc[-1] / 100.0) ** (1 / yrs) - 1
    vol = r.std() * np.sqrt(244)
    mdd = (v / v.cummax() - 1).min()
    return {"序列": label, "累计收益": v.iloc[-1] / 100 - 1, "年化收益": cagr,
            "年化波动": vol, "夏普(rf=0)": cagr / vol, "最大回撤": mdd}

def seg_ret(v: pd.Series, a: pd.Timestamp, b: pd.Timestamp) -> float:
    """(a, b] 区间收益；a 之前取最近净值，无则回 100 基点"""
    hi = v.loc[:b]
    if hi.empty:
        return np.nan
    prev = v.loc[: a - pd.Timedelta(days=1)]
    base = prev.iloc[-1] if not prev.empty else 100.0
    return hi.iloc[-1] / base - 1

rows = [stats(v_pool, "预增池等权"), stats(v_base, "主板等权基线")] + \
       [stats(s, nm) for nm, s in bdf.items()]
st = pd.DataFrame(rows)
segs = [("2023(9/26起)", pd.Timestamp("2023-09-26"), pd.Timestamp("2023-12-31")),
        ("2024年", pd.Timestamp("2024-01-01"), pd.Timestamp("2024-12-31")),
        ("2025年", pd.Timestamp("2025-01-01"), pd.Timestamp("2025-12-31")),
        ("2026YTD", pd.Timestamp("2026-01-01"), WIN_END)]
series_map = {"预增池等权": v_pool, "主板等权基线": v_base, **{nm: s for nm, s in bdf.items()}}
for label, a, b in segs:
    st[label] = [seg_ret(series_map[row["序列"]], a, b) for _, row in st.iterrows()]

fmt = st.copy()
for c in ["累计收益", "年化收益", "年化波动", "最大回撤"] + [s[0] for s in segs]:
    fmt[c] = (fmt[c] * 100).map("{:+.1f}%".format)
fmt["夏普(rf=0)"] = fmt["夏普(rf=0)"].map("{:.2f}".format)
print("\n=== 统计汇总 ===")
print(fmt.to_string(index=False))

# ---------- 7. 落盘 ----------
idx_df = pd.DataFrame({"成分数": n_pool.astype(int), "预增池等权": v_pool, "主板等权基线": v_base, **bdf})
idx_df.index.name = "trade_date"
idx_df.to_csv(f"{OUT_DIR}\\指数日序列.csv", encoding="utf-8-sig")
st.to_csv(f"{OUT_DIR}\\统计汇总.csv", index=False, encoding="utf-8-sig")
print(f"\n[7] 已写 指数日序列.csv / 统计汇总.csv")
