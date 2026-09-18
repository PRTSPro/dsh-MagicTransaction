# -*- coding: utf-8 -*-
"""数据清洗(全做版)
1) 备份元数据 → 修正 5 只假上市日(19700101)
2) 生成 元数据/标的可用性.csv(5,904 只:是否有数据/数据区间/是否有因子/无数据原因)
3) 生成 元数据/缺因子清单.csv(27 只退市股缺口明细)
4) 写入业务库:stock_universe 表 + factor_gap 表
事实层数据一律不动。
"""
import shutil
import time
from pathlib import Path

import duckdb
import pandas as pd
import pyarrow.parquet as pq

META_DIR = Path(r"F:\A-data\元数据")
META = META_DIR / "全量标的_含退市.csv"
V1 = Path(r"F:\A-data\parquet\1min")
DB = r"F:/A-data/minute_v2.duckdb"
t0 = time.time()


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


# ---------- 1) 备份 ----------
bak_dir = META_DIR / "_备份"
bak_dir.mkdir(exist_ok=True)
bak = bak_dir / f"全量标的_含退市_{time.strftime('%Y%m%d_%H%M')}.csv"
shutil.copy2(META, bak)
log(f"备份: {bak.name}")

meta = pd.read_csv(META, dtype=str).fillna("")

# ---------- 2) 每标的真实数据区间(读 v1 按标的文件的 parquet 元数据,不扫数据) ----------
log("读取 5,841 个标的文件的行数与时间区间…")
inv = []
for f in V1.glob("?????????.parquet"):
    try:
        md = pq.ParquetFile(f).metadata
        n = md.num_rows
        mn = mx = None
        for gi in range(md.num_row_groups):
            st = md.row_group(gi).column(1).statistics   # 第 2 列 = trade_time
            if st is not None and st.has_min_max:
                mn = st.min if mn is None else min(mn, st.min)
                mx = st.max if mx is None else max(mx, st.max)
        inv.append((f.stem.replace("_", "."), n,
                    str(mn)[:10] if mn else "", str(mx)[:10] if mx else ""))
    except Exception as e:
        inv.append((f.stem.replace("_", "."), -1, "", ""))
data = pd.DataFrame(inv, columns=["ts_code", "rows", "data_first", "data_last"])
log(f"  完成:{len(data):,} 只,总行数 {data['rows'].sum():,}")

# ---------- 3) 修正 5 只假上市日 ----------
fake = meta[meta["list_date"] == "19700101"]["ts_code"].tolist()
fixed = []
for c in fake:
    row = data[data["ts_code"] == c]
    if len(row):
        real = row.iloc[0]["data_first"].replace("-", "")
        if real:
            meta.loc[meta["ts_code"] == c, "list_date"] = real
            fixed.append((c, real))
log(f"修正假上市日 {len(fixed)} 只: {fixed}")
meta.to_csv(META, index=False, encoding="utf-8-sig")
log(f"已写回 {META.name}")

# ---------- 4) 标的可用性表 ----------
u = meta.merge(data, on="ts_code", how="left")
u["rows"] = u["rows"].fillna(0).astype("int64")
u["has_data"] = u["rows"] > 0
u["has_factor"] = u["ts_code"].isin(
    pd.read_parquet(r"F:\A-data\parquet_v2\adj_factor\2025.parquet", columns=["ts_code"])
    ["ts_code"].unique().tolist()) if False else False
# 因子覆盖:直接从因子 parquet 取全集(18 个年文件)
fac_codes = set()
for f in Path(r"F:\A-data\parquet_v2\adj_factor").glob("*.parquet"):
    fac_codes.update(pd.read_parquet(f, columns=["ts_code"])["ts_code"].unique().tolist())
u["has_factor"] = u["ts_code"].isin(fac_codes)
u["is_delisted"] = u["delist_date"] != ""


def reason(r):
    if r["has_data"]:
        return ""
    if r["is_delisted"] and r["delist_date"] < "20090105":
        return "退市早于数据起点(2009-01-05)"
    if not r["has_data"] and r["is_delisted"]:
        return "已退市且库内无数据,待查"
    return "无数据文件,待查"


u["no_data_reason"] = u.apply(reason, axis=1)
cols = ["ts_code", "name", "market", "list_date", "delist_date", "is_delisted",
        "has_data", "has_factor", "data_first", "data_last", "rows", "no_data_reason"]
u = u[cols].sort_values("ts_code")
u.to_csv(META_DIR / "标的可用性.csv", index=False, encoding="utf-8-sig")
log(f"标的可用性.csv: {len(u):,} 只(有数据 {u['has_data'].sum():,} / "
    f"有因子 {u['has_factor'].sum():,} / 已退市 {u['is_delisted'].sum():,})")
log(f"  无数据 {len(u[~u['has_data']])} 只;无因子(有数据) "
    f"{len(u[u['has_data'] & ~u['has_factor']])} 只")

# ---------- 5) 缺因子清单 ----------
con = duckdb.connect()
con.execute("SET threads=6")
con.execute("SET memory_limit='20GB'")
con.execute("SET preserve_insertion_order=false")
log("统计缺因子明细(约 1 分钟)…")
gap = con.execute("""
    WITH fac AS (SELECT DISTINCT ts_code,
                        CAST(strptime(trade_date,'%Y%m%d') AS DATE) AS d
                   FROM read_parquet('F:/A-data/parquet_v2/adj_factor/*.parquet'))
    SELECT m.ts_code, COUNT(*) AS gap_rows,
           MIN(CAST(m.trade_time AS DATE)) AS gap_first,
           MAX(CAST(m.trade_time AS DATE)) AS gap_last
      FROM read_parquet('F:/A-data/parquet_v2/1min/**/*.parquet') m
      LEFT JOIN fac f ON m.ts_code = f.ts_code AND CAST(m.trade_time AS DATE) = f.d
     WHERE m.open IS NOT NULL AND m.close IS NOT NULL AND f.d IS NULL
     GROUP BY 1 ORDER BY gap_rows DESC""").fetchdf()
gap = gap.merge(meta[["ts_code", "name", "delist_date"]], on="ts_code", how="left")
gap.to_csv(META_DIR / "缺因子清单.csv", index=False, encoding="utf-8-sig")
log(f"缺因子清单.csv: {len(gap)} 只 / {gap['gap_rows'].sum():,} 行")

# ---------- 6) 写入业务库 ----------
u_path = (META_DIR / "标的可用性.csv").as_posix()
g_path = (META_DIR / "缺因子清单.csv").as_posix()
con.execute(f"""CREATE OR REPLACE TABLE stock_universe AS
                SELECT * FROM read_csv_auto('{u_path}')""")
con.execute(f"""CREATE OR REPLACE TABLE factor_gap AS
                SELECT * FROM read_csv_auto('{g_path}')""")
n_u, n_g = (con.execute("SELECT COUNT(*) FROM stock_universe").fetchone()[0],
            con.execute("SELECT COUNT(*) FROM factor_gap").fetchone()[0])
con.close()
log(f"业务库已写入: stock_universe {n_u:,} 行 / factor_gap {n_g} 行")
log(f"总耗时 {time.time() - t0:.0f}s")
