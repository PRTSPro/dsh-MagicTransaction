# -*- coding: utf-8 -*-
"""回测冻结库验证 —— ducklake_bt（正本，2026-09-27 固化自工作区草稿；2026-09-29 迁 DuckLake）

三项检查（重建后必跑）：
  1) 数学抽检：qfq × f_end == 源后复权（随机 500 样本，应 0 不符）
  2) B2 链路对拍：与历史快照产物逐位一致（参考文件在时跑；不在则跳过并提示）
  3) 表清单与时间范围（2016 起分钟 / 2009 起日线）
资源：按 AGENTS.md 硬约束 8，4GB 级上限。
"""
import os
import sys

import duckdb

sys.path.insert(0, r"F:\A-data\scripts\v2")
from lakedb import LAKES, lake_attach                    # noqa: E402

# 2026-09-29 DuckLake 化：冻结库 = ducklake_bt（catalog.db + parquet）；
# 旧 backtest_kline.duckdb 保留作回滚（ADATA_DB_MODE=legacy 可一键切回）
DB = LAKES["bt"].legacy
REF_B2 = r"F:\A-data\工作区\预增池v2_B2回测_20260926\b2v2_wide_qfq.parquet"

con = duckdb.connect()
lake_attach(con, "bt", alias="bt", ro=True, use=True)   # 原代码用无前缀表名
con.execute("LOAD ducklake")
# 2026-09-28 起:业务层 = ducklake(minute_v2.duckdb 已退役)
con.execute("LOAD ducklake")
con.execute("LOAD sqlite")
con.execute("ATTACH 'ducklake:sqlite:F:/A-data/ducklake/catalog.db' "
            "AS src (DATA_PATH 'F:/A-data/ducklake/data', READ_ONLY)")
# 2026-09-29 指标库 DuckLake 化（旧 indicators.duckdb 留作回滚）
con.execute("ATTACH 'ducklake:sqlite:F:/A-data/ducklake_ind/catalog.db' AS ind "
            "(DATA_PATH 'F:/A-data/ducklake_ind/data', READ_ONLY)")
con.execute("SET threads=4; SET memory_limit='4GB'")

# 1) 数学抽检：qfq × f_end == 源后复权（随机 500 样本）
r = con.execute("""
WITH s AS (
  SELECT d.ts_code AS c, d.trade_date::TIMESTAMP AS t, d.close AS adj_close
  FROM src.day_adj d USING Sample 500 ROWS)
SELECT count(*) AS n, sum(abs(k.close*q.f_end - s.adj_close) > 1e-6) AS bad
FROM s
JOIN day_qfq k ON k.ts_code = s.c AND k.time = s.t
JOIN qfq_factor q ON q.ts_code = s.c
""").fetchone()
print(f"[1] 数学抽检: {r[0]} 样本, 不符 {r[1]}（应为 0）")

# 2) B2 链路对拍（参考快照在时执行；快照已退役后本项自动跳过）
# 注：参考宽表的 atr_14 是**缩放后**口径（÷f_end），比对须还原：b2.atr × f_end == ind.atr
if os.path.exists(REF_B2):
    r = con.execute(f"""
    WITH b2 AS (SELECT ts_code, time, open, high, low, close, atr_14
                FROM read_parquet('{REF_B2}')),
         fz AS (SELECT d.ts_code, d.time, d.open, d.high, d.low, d.close,
                       i.atr_14 AS atr_raw, q.f_end
                FROM day_qfq d JOIN ind.ind_day i
                  ON i.ts_code = d.ts_code AND i.trade_date = d.time
                JOIN qfq_factor q ON q.ts_code = d.ts_code)
    SELECT count(*) AS n,
      sum(b2.open   IS DISTINCT FROM fz.open)   AS bad_open,
      sum(b2.high   IS DISTINCT FROM fz.high)   AS bad_high,
      sum(b2.low    IS DISTINCT FROM fz.low)    AS bad_low,
      sum(b2.close  IS DISTINCT FROM fz.close)  AS bad_close,
      sum(abs(b2.atr_14 * fz.f_end - fz.atr_raw) > 1e-6) AS bad_atr
    FROM b2 JOIN fz ON fz.ts_code = b2.ts_code AND fz.time = b2.time
    """).fetchone()
    print(f"[2] B2 链路对拍: {r[0]:,} 行 | open {r[1]} | high {r[2]} | low {r[3]} | "
          f"close {r[4]} | atr(缩放还原) {r[5]}（应全 0）")
else:
    print(f"[2] B2 链路对拍: 跳过（参考快照不存在：{REF_B2}）")

# 3) 表清单与时间范围
for t in ["day_qfq", "min60_qfq", "min30_qfq", "min15_qfq", "min5_qfq"]:
    rng = con.execute(f"SELECT min(time), max(time) FROM {t}").fetchone()
    print(f"[3] {t}: {rng[0]} ~ {rng[1]}")
con.close()
