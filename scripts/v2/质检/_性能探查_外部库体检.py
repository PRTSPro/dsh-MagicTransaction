# -*- coding: utf-8 -*-
"""quant.duckdb 聚簇形态 + 查询速度(只读)"""
import re
import time

import duckdb

con = duckdb.connect()
con.execute("SET threads=4")
con.execute("SET memory_limit='6GB'")
con.execute("ATTACH 'D:/CHESHI/data/quant.duckdb' AS q (READ_ONLY)")
T = "q.daily_kline_data"
PAT = re.compile(r"\[Min: (.*?), Max: (.*?),")


def cluster_report(col):
    rows = con.execute(f"""
        SELECT row_group_id, stats FROM pragma_storage_info('{T}')
         WHERE column_name = '{col}'""").fetchall()
    tot, wide, samples = 0, 0, []
    for _, s in rows:
        m = PAT.match(s or "")
        if not m:
            continue
        tot += 1
        lo, hi = m.group(1), m.group(2)
        if lo != hi:
            wide += 1
            if len(samples) < 3:
                samples.append((lo, hi))
    if tot:
        print(f"  {col}: {tot} 个 row group,min≠max 的 {wide} 个 ({wide / tot * 100:.0f}%)"
              f"   ← 越低越聚簇")
        print(f"     样例范围: {samples}")


print("【聚簇形态】daily_kline_data")
for c in ("symbol", "trade_date"):
    cluster_report(c)

# ---- 计时 ----
sym = con.execute(f"SELECT symbol FROM {T} GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 1").fetchone()[0]
last_d = con.execute(f"SELECT MAX(trade_date) FROM {T}").fetchone()[0]
print(f"\n【查询速度】{sym} / 最新 {last_d}(4 线程;后台 bootstrap 在跑,偏保守)")

CASES = [
    ("单只·全历史", f"SELECT * FROM {T} WHERE symbol='{sym}'"),
    ("单只·近1年", f"SELECT * FROM {T} WHERE symbol='{sym}' AND trade_date>='2025-09-18'"),
    ("某日·全市场", f"SELECT * FROM {T} WHERE trade_date=DATE '{last_d}'"),
    ("近5日·全市场", f"SELECT * FROM {T} WHERE trade_date>=DATE '{last_d}'-7"),
    ("全表聚合", f"SELECT AVG(close_raw) FROM {T}"),
]
for name, sql in CASES:
    t0 = time.perf_counter()
    r = con.execute(sql).fetchall()
    dt = time.perf_counter() - t0
    print(f"  {name:<14}: {dt * 1000:>9.0f} ms   返回 {len(r):,} 行")
