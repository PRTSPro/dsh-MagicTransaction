# -*- coding: utf-8 -*-
"""预增池画像与规则优化 —— 数据准备（复用指数任务已验证的事件管线）

产出（本目录 parquet，供 01_画像 / 02_规则优化 复用）：
  events.parquet     财报事件表：首披露 + 修正双事件，eff=公告次一交易日
  mainboard.parquet  主板时点区间（valid_to NULL → 9999-12-31）
  universe.parquet   代码元信息（名称/上市日/退市日/板块）
  close.parquet      窗口内后复权收盘矩阵（日期×主板代码）
  amount.parquet     窗口内日成交额矩阵（元，未复权——流动性与金额类过滤用）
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

# lake 键（2026-09-30 前为旧单体库路径，已退役）
FIN_DB = "fin"
BIZ_DB = "biz"
POOL_DB = "pools"
OUT = r"F:\A-data\工作区\预增池画像与规则优化_20260926"

WIN_START = pd.Timestamp("2023-09-26")
WIN_END = pd.Timestamp("2026-09-24")
CAL_PULL_START = "2023-08-01"   # 价格缓冲（动量/20日均额需要窗口前数据）

# ---------- 交易日历 ----------
biz = _lake(BIZ_DB)
cal = pd.DataFrame(
    biz.execute("SELECT DISTINCT trade_date FROM day_adj WHERE trade_date >= DATE '2009-01-01'").fetchall(),
    columns=["trade_date"])
univ = biz.execute(
    "SELECT ts_code, name, market, list_date, delist_date, is_delisted FROM stock_universe"
).fetchdf()
biz.close()
con = _lake(FIN_DB)
con.register("cal_df", cal)

# ---------- 1. 财报事件（与指数任务同一套去重/修正折叠，已 oracle 对拍） ----------
ev_sql = """
WITH raw AS (
  SELECT ts_code,
         try_strptime(ann_date, '%Y%m%d')::DATE AS ann,
         try_strptime(end_date, '%Y%m%d')::DATE AS ed,
         q_netprofit_yoy AS yoy, q_netprofit_qoq AS qoq, q_sales_yoy AS sales_yoy,
         q_eps AS eps, roe, q_roe, netprofit_margin, grossprofit_margin,
         debt_to_assets AS debt_ratio, or_yoy AS rev_yoy,
         row_number() OVER (PARTITION BY ts_code, end_date, ann_date
                            ORDER BY update_flag DESC NULLS LAST) AS rn
  FROM tsh_fina_indicator
  WHERE ann_date IS NOT NULL AND length(ann_date) = 8
    AND try_strptime(ann_date, '%Y%m%d')::DATE <= DATE '2026-09-24'
),
ev0 AS (SELECT * FROM raw WHERE rn = 1),
ranked AS (
  SELECT *,
         row_number() OVER (PARTITION BY ts_code, ed ORDER BY ann)      AS seq_first,
         row_number() OVER (PARTITION BY ts_code, ed ORDER BY ann DESC) AS seq_last,
         count(*)       OVER (PARTITION BY ts_code, ed)                 AS n_ann
  FROM ev0
),
evd AS (
  SELECT * FROM ranked WHERE seq_first = 1
  UNION ALL
  SELECT * FROM ranked WHERE seq_last = 1 AND n_ann > 1
),
e2 AS (
  SELECT e.*, (SELECT min(c.trade_date) FROM cal_df c WHERE c.trade_date > e.ann) AS eff
  FROM evd e
)
SELECT ts_code, ann, ed, eff, yoy, qoq, sales_yoy, eps,
       roe, q_roe, netprofit_margin, grossprofit_margin, debt_ratio, rev_yoy
FROM e2 WHERE eff IS NOT NULL ORDER BY ts_code, ann, ed
"""
ev = con.execute(ev_sql).fetchdf()
con.close()
ev.to_parquet(f"{OUT}\\events.parquet", index=False)
print(f"[1] events.parquet {ev.shape}（首披露+修正双事件；eff=公告次一交易日）")

# ---------- 2. 主板时点区间 + 代码元信息 ----------
pcon = _lake(POOL_DB)
mb = pcon.execute(
    "SELECT ts_code, valid_from, coalesce(valid_to, DATE '9999-12-31') AS valid_to "
    "FROM pool_members WHERE pool='mainboard'").fetchdf()
pcon.close()
mb.to_parquet(f"{OUT}\\mainboard.parquet", index=False)
univ.to_parquet(f"{OUT}\\universe.parquet", index=False)
print(f"[2] mainboard.parquet {mb.shape}，universe.parquet {univ.shape}")

# ---------- 3. 价格/成交额矩阵（主板全部代码） ----------
codes = sorted(mb["ts_code"].unique())
codes_ph = ",".join("'" + c + "'" for c in codes)
biz = _lake(BIZ_DB)
px = biz.execute(
    f"SELECT ts_code, trade_date, close, amount FROM day_adj "
    f"WHERE trade_date >= DATE '{CAL_PULL_START}' AND trade_date <= DATE '{WIN_END.date()}' "
    f"AND ts_code IN ({codes_ph})"
).fetchdf()
biz.close()
close = px.pivot(index="trade_date", columns="ts_code", values="close").sort_index()
amount = px.pivot(index="trade_date", columns="ts_code", values="amount").sort_index()
close.to_parquet(f"{OUT}\\close.parquet")
amount.to_parquet(f"{OUT}\\amount.parquet")
print(f"[3] close/amount.parquet {close.shape[0]} 日 × {close.shape[1]} 票（{close.index[0].date()} ~ {close.index[-1].date()}）")
