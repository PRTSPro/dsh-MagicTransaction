# -*- coding: utf-8 -*-
"""回测冻结库落地 —— ducklake_bt（正本，2026-09-27 固化自工作区草稿；2026-09-29 迁 DuckLake）

用途：回测专用**冻结前复权 K 线库**（2016~2026 5/15/30/60min + 日线 2009 起供预热）。
用户定版（2026-09-26）：弃按实验打快照 → 一次冻结独立库，不参与日常更新，直接用于回测；
消费侧 `apps/strategy/sources.py`（`bars="kline"` 直连）。

口径：
  - qfq = 后复权 × (1/f_end)；f_end = 每码在**全年份** adj_factor(2009-2026) 中的末值
    （退市票=退市日因子 → 无幸存者偏差；2023-2026 四年拼法会静默丢票，此处修正）
  - 锚定日 = 数据末日；日后除权**再锚定** = 每码常数 × af(新锚)/af(旧锚)（qfq_factor 表换 f_end）
  - vol/amount 不缩放（与 B2 分钟快照同约定）；1min 不入库（用户指定 5min 以上）

重建：删库前先人工确认（脚本对已存在库直接拒跑）；新数据末日变化时重跑本脚本。
验证：跑同目录 `回测冻结库验证.py`。
资源：按 AGENTS.md 硬约束 8，4GB 级起步 + 溢写目录；全库重建实测 ~24min@14GB/8t，
若重建耗时不可接受，按组件实测上调（本脚本是最重的落地作业之一，允许实测调高并注明）。
"""
import os
import shutil
import sys
import time

import duckdb

sys.path.insert(0, r"F:\A-data\scripts\v2")
from lakedb import LAKES, lake_attach, notify_backup                    # noqa: E402

# 2026-09-29 DuckLake 化：回测冻结库 = ducklake_bt（catalog.db + parquet 数据）；
# 旧 backtest_kline.duckdb 保留作回滚（ADATA_DB_MODE=legacy 可一键切回）
BT_CATALOG = LAKES["bt"].catalog
NEW = LAKES["bt"].legacy
TMP = r"F:\A-data\.duckdb_tmp"
AF = "F:/A-data/parquet_v2/adj_factor/*.parquet"
DATA_END = "2026-09-24"
INTRADAY_FROM = "2016-01-01"

if BT_CATALOG.exists():
    raise SystemExit(f"{BT_CATALOG} 已存在——先人工确认再删，防误覆盖")
os.makedirs(TMP, exist_ok=True)
t0 = time.time()

con = duckdb.connect()
con.execute("SET threads=4; SET memory_limit='4GB'")
con.execute(f"SET temp_directory='{TMP}'")
lake_attach(con, "bt", alias="bt", ro=False, create=True)  # 写方：自动 USE bt；首次建库
# 2026-09-28 起:业务层 = ducklake(minute_v2.duckdb 已退役)
con.execute("LOAD ducklake")
con.execute("LOAD sqlite")
con.execute("ATTACH 'ducklake:sqlite:F:/A-data/ducklake/catalog.db' "
            "AS src (DATA_PATH 'F:/A-data/ducklake/data', READ_ONLY)")

# ---- 1. qfq_factor：每码锚定因子（全年份末值 + 锚定日） ----
con.execute(f"""
CREATE TABLE qfq_factor AS
SELECT ts_code,
       arg_max(adj_factor, strptime(trade_date, '%Y%m%d')::DATE) AS f_end,
       max(strptime(trade_date, '%Y%m%d')::DATE) AS f_end_date,
       count(*) AS n_factor_days
FROM read_parquet(['{AF}'])
GROUP BY ts_code
""")
print(f"[1] qfq_factor {con.execute('SELECT count(*) FROM qfq_factor').fetchone()[0]:,} 码 "
      f"{time.time()-t0:.0f}s")

# ---- 2. day_qfq（2009 起：指标预热 + 再锚定基数；带当日 adj_factor） ----
con.execute(f"""
CREATE TABLE day_qfq AS
WITH fac AS (
  SELECT ts_code, strptime(trade_date, '%Y%m%d')::DATE AS td, adj_factor
  FROM read_parquet(['{AF}'])
)
SELECT d.ts_code, d.trade_date AS time,
       d.open * (1.0/q.f_end) AS open, d.high * (1.0/q.f_end) AS high,
       d.low  * (1.0/q.f_end) AS low,  d.close * (1.0/q.f_end) AS close,
       d.vol, d.amount, f.adj_factor
FROM src.day_adj d
JOIN qfq_factor q USING (ts_code)
JOIN fac f ON f.ts_code = d.ts_code AND f.td = d.trade_date
WHERE d.trade_date <= DATE '{DATA_END}'
ORDER BY d.ts_code, d.trade_date
""")
print(f"[2] day_qfq {con.execute('SELECT count(*) FROM day_qfq').fetchone()[0]:,} 行 "
      f"{time.time()-t0:.0f}s")

# ---- 3. 分钟四表（2016 起，qfq；60min 来源为 minute_60_adj 视图） ----
for tbl in ["minute_60_adj", "minute_30_adj", "minute_15_adj", "minute_5_adj"]:
    out = tbl.replace("minute_", "min").replace("_adj", "_qfq")
    con.execute(f"""
    CREATE TABLE {out} AS
    SELECT m.ts_code, m.trade_time AS time,
           m.open * (1.0/q.f_end) AS open, m.high * (1.0/q.f_end) AS high,
           m.low  * (1.0/q.f_end) AS low,  m.close * (1.0/q.f_end) AS close,
           m.vol, m.amount
    FROM src.{tbl} m
    JOIN qfq_factor q USING (ts_code)
    WHERE m.trade_time >= TIMESTAMP '{INTRADAY_FROM}'
      AND m.trade_time < TIMESTAMP '{DATA_END} 23:59:59'
    ORDER BY m.ts_code, m.trade_time
    """)
    n = con.execute(f"SELECT count(*) FROM {out}").fetchone()[0]
    print(f"[3] {out} {n:,} 行 {time.time()-t0:.0f}s")

# ---- 4. stock_universe 副本（板块/退市过滤） ----
con.execute("CREATE TABLE stock_universe AS SELECT * FROM src.stock_universe")

# ---- 5. 元数据表 ----
con.execute(f"""
CREATE TABLE meta AS SELECT * FROM (VALUES
  ('purpose', '回测专用冻结前复权K线库（2016~2026，5min及以上；日线2009起供预热）'),
  ('built_at', '{time.strftime("%Y-%m-%d %H:%M")}' ),
  ('anchor_date', '{DATA_END}'),
  ('qfq_formula', 'close = 后复权 / f_end（qfq_factor 表）'),
  ('source', 'DuckLake 业务层(day_adj/minute_*_adj) × parquet_v2/adj_factor(2009-2026)'),
  ('update_policy', '静态冻结，不参与日更；再锚定=每码常数乘法(qfq_factor 换 f_end)'),
  ('vol_amount', '不缩放（原始口径，与 B2 分钟快照约定一致）'),
  ('landed_by', 'scripts/v2/落地/回测冻结库落地.py（正本）；消费 apps/strategy/sources.py')
) AS t(k, v)
""")
con.close()
# 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
notify_backup()
shutil.rmtree(TMP, ignore_errors=True)
print(f"[5] 建库完成 {time.time()-t0:.0f}s")
