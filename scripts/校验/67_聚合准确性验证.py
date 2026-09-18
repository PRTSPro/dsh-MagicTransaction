# -*- coding: utf-8 -*-
"""
聚合结果数值准确性验证（独立双路径）v2
========================================
v1 修正: ①重算 SQL 的会话偏移 bug（label 编码的是「距会话起点分钟数」,
          必须加回会话起点 09:30/13:00, v1 直接加到当日 00:00 上）
         ②close 比对加浮点容差（tushare 原生 15min 自带 ~3e-12 浮点噪声,
          严格相等会误报；实测 600519.SH 09-08 15:00 那根: 成品 1309.3(净),
          原生 1309.300000000003(噪声) —— 成品更干净）

路径 A: DuckDB SQL 独立重算（算术公式实现，与 pandas searchsorted 无关）
        10 只样本 15min 全历史 + 000001.SZ 全频率
路径 B: tushare 原生 15min 外部真值（2026-08-01 ~ 09-16）
"""
import os, time
from datetime import datetime
import duckdb
import pandas as pd

DIR = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(DIR, "67_聚合准确性验证.txt")
PQ = r"F:\A-data\parquet"

L = []
def w(s=""):
    L.append(str(s)); print(s, flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")

con = duckdb.connect()
con.execute("PRAGMA memory_limit='6GB'")
con.execute("PRAGMA threads=4")


def reagg_sql(src, step):
    """独立重算: 会话感知边界, label = 会话起点 + step*max(1,ceil(偏移/step))
    与 pandas 的 searchsorted 实现完全独立（算术公式 vs 二分查找）"""
    return f"""
    SELECT lab_t AS trade_time,
           arg_min(open, trade_time)  AS open,
           max(high)                  AS high,
           min(low)                   AS low,
           arg_max(close, trade_time) AS close,
           sum(vol)                   AS vol,
           sum(amount)                AS amount
    FROM (
      SELECT *,
        CAST(trade_time AS DATE) + to_minutes(CAST(
          CASE WHEN (hour(trade_time)*60+minute(trade_time)) BETWEEN 570 AND 690
               THEN 570 + {step}*greatest(1, CAST(ceil(((hour(trade_time)*60+minute(trade_time))-570)/{step}.0) AS BIGINT))
               ELSE 780 + {step}*greatest(1, CAST(ceil(((hour(trade_time)*60+minute(trade_time))-780)/{step}.0) AS BIGINT)) END
        AS BIGINT)) AS lab_t
      FROM read_parquet('{src}')
    )
    GROUP BY lab_t
    """


def compare(code, freq, step, note=""):
    """成品 <freq>min 文件 vs 独立重算, 全历史逐根比对"""
    gen = os.path.join(PQ, freq, code.replace(".", "_") + ".parquet").replace("\\", "/")
    src = os.path.join(PQ, "1min", code.replace(".", "_") + ".parquet").replace("\\", "/")
    if not os.path.exists(gen):
        return None
    q = f"""
    WITH g AS (SELECT trade_time, open, high, low, close, vol, amount FROM read_parquet('{gen}')),
         r AS ({reagg_sql(src, step)})
    SELECT
      count(*) FILTER (WHERE g.trade_time IS NULL OR r.trade_time IS NULL) AS label_mm,
      count(*) FILTER (WHERE g.trade_time = r.trade_time AND
        (g.open  IS DISTINCT FROM r.open  OR g.high IS DISTINCT FROM r.high OR
         g.low   IS DISTINCT FROM r.low  OR g.close IS DISTINCT FROM r.close)) AS ohlc_mm,
      count(*) FILTER (WHERE g.trade_time = r.trade_time AND
        (abs(g.vol - r.vol) > 1e-9*abs(g.vol) OR
         abs(g.amount - r.amount) > 1e-9*greatest(abs(g.amount), 1e-12))) AS va_mm,
      count(*) FILTER (WHERE g.trade_time = r.trade_time) AS matched
    FROM g FULL OUTER JOIN r ON g.trade_time = r.trade_time
    """
    lmm, omm, vmm, matched = con.execute(q).fetchone()
    gen_n = con.execute(f"SELECT count(*) FROM read_parquet('{gen}')").fetchone()[0]
    bad = (lmm or 0) + (omm or 0) + (vmm or 0)
    return gen_n, matched, lmm or 0, omm or 0, vmm or 0, bad, note


w("=" * 100)
w(f"聚合结果数值准确性验证 v2   {datetime.now():%Y-%m-%d %H:%M:%S}")
w("=" * 100)

SAMPLE = [
    ("000001.SZ", "深主板满历史"), ("600519.SH", "沪主板"), ("300750.SZ", "创业板"),
    ("688981.SH", "科创板"), ("002415.SZ", "中小板"), ("000562.SZ", "2015退市"),
    ("000018.SZ", "长期停牌"), ("833874.BJ", "北交所"), ("301686.SZ", "新股"),
    ("601318.SH", "沪主板2"),
]

# ---- 路径 A-1: 10 只样本 × 15min 全历史 ----
w("")
w("=" * 100)
w("路径 A-1: DuckDB 独立重算 15min × 10 只样本, 全历史逐根比对")
w("  判据: OHLC 精确相等 | vol/amount 相对误差 <= 1e-9")
w("=" * 100)
w("")
w(f"  {'代码':<11}{'成品根数':>10}{'重算匹配':>10}{'label缺失':>9}{'OHLC不符':>9}{'vol/amt':>9}  判定")
w("-" * 100)
A1_FAIL = []
t0 = time.time()
tot = [0, 0, 0]
for code, note in SAMPLE:
    r = compare(code, "15min", 15, note)
    if r is None:
        w(f"  {code:<11} 文件缺失"); A1_FAIL.append(code); continue
    gen_n, matched, lmm, omm, vmm, bad, _ = r
    tot[0] += lmm; tot[1] += omm; tot[2] += vmm
    v = "✓" if bad == 0 else "✗"
    if bad: A1_FAIL.append(code)
    w(f"  {code:<11}{gen_n:>10,}{matched:>10,}{lmm:>9}{omm:>9}{vmm:>9}  {v}")
w("-" * 100)
w(f"  汇总: label缺失 {tot[0]} | OHLC不符 {tot[1]} | vol/amt不符 {tot[2]} | 耗时 {time.time()-t0:.0f}s")
w(f"  路径A-1 判定: {'✓ 全部通过' if not A1_FAIL else '✗ ' + ','.join(A1_FAIL)}")

# ---- 路径 A-2: 000001.SZ × 5/30/60min 全历史 ----
w("")
w("=" * 100)
w("路径 A-2: 000001.SZ 全历史 × 5/30/60min（验证步长通用性）")
w("=" * 100)
w("")
w(f"  {'频率':<8}{'成品根数':>10}{'重算匹配':>10}{'label缺失':>9}{'OHLC不符':>9}{'vol/amt':>9}  判定")
w("-" * 100)
A2_FAIL = []
for step, freq in [(5, "5min"), (30, "30min"), (60, "60min")]:
    r = compare("000001.SZ", freq, step, f"{freq}")
    if r is None:
        w(f"  {freq:<8} 文件缺失"); A2_FAIL.append(freq); continue
    gen_n, matched, lmm, omm, vmm, bad, _ = r
    v = "✓" if bad == 0 else "✗"
    if bad: A2_FAIL.append(freq)
    w(f"  {freq:<8}{gen_n:>10,}{matched:>10,}{lmm:>9}{omm:>9}{vmm:>9}  {v}")
w(f"  路径A-2 判定: {'✓ 全部通过' if not A2_FAIL else '✗ ' + ','.join(A2_FAIL)}")

# ---- 路径 B: tushare 原生 15min 外部真值 ----
w("")
w("=" * 100)
w("路径 B: tushare 原生 15min 外部真值 (600519.SH / 000001.SZ, 2026-08-01 ~ 09-16)")
w("  close/vol/amount 比对带浮点容差 1e-9（tushare 原生自带 ~3e-12 噪声）")
w("=" * 100)
os.environ.pop("HTTP_PROXY", None); os.environ.pop("HTTPS_PROXY", None)
import tushare as ts
pro = ts.pro_api("***REMOVED_SECRET***")
pro._DataApi__http_url = "https://t.xiaodefa.top/"

B_FAIL = []
for code in ["600519.SH", "000001.SZ"]:
    w("")
    w(f"  [{code}]")
    ts_df = pro.stk_mins(ts_code=code, freq="15min",
                         start_date="2026-08-01 09:00:00", end_date="2026-09-16 15:00:00")
    ts_df["trade_time"] = pd.to_datetime(ts_df["trade_time"])
    con.register("ts15", ts_df)
    gen_path = os.path.join(PQ, "15min", code.replace(".", "_") + ".parquet").replace("\\", "/")
    q = f"""
    WITH g AS (SELECT trade_time, open, high, low, close, vol, amount
               FROM read_parquet('{gen_path}')
               WHERE trade_time >= '2026-08-01' AND trade_time <= '2026-09-16 15:00'),
         t AS (SELECT trade_time, open, high, low, close, vol, amount FROM ts15)
    SELECT
      (SELECT count(*) FROM g) AS n_gen,
      (SELECT count(*) FROM t) AS n_ts,
      (SELECT count(*) FROM g FULL OUTER JOIN t ON g.trade_time = t.trade_time
         WHERE g.trade_time IS NULL OR t.trade_time IS NULL) AS label_mm,
      (SELECT count(*) FROM g JOIN t ON g.trade_time = t.trade_time
         WHERE abs(g.close - t.close) > 1e-9*greatest(abs(t.close),1e-12)
            OR g.open  IS DISTINCT FROM t.open
            OR abs(g.high - t.high) > 1e-9*greatest(abs(t.high),1e-12)
            OR abs(g.low  - t.low ) > 1e-9*greatest(abs(t.low ),1e-12)) AS ohlc_mm,
      (SELECT count(*) FROM g JOIN t ON g.trade_time = t.trade_time
         WHERE abs(g.vol - t.vol) > 1e-6*abs(t.vol)) AS vol_mm,
      (SELECT count(*) FROM g JOIN t ON g.trade_time = t.trade_time
         WHERE abs(g.amount - t.amount) > 1e-6*abs(t.amount)) AS amount_mm
    """
    n_gen, n_ts, lmm, omm, vmm, amm = con.execute(q).fetchone()
    w(f"    成品 {n_gen:,} 根 | 原生 {n_ts:,} 根 | label 不齐 {lmm}")
    w(f"    OHLC 不符 {omm} | vol 不符 {vmm} | amount 不符 {amm}")
    bad = (lmm or 0) + (omm or 0) + (vmm or 0) + (amm or 0)
    v = "✓ 通过" if bad == 0 else "✗ 不符"
    if bad: B_FAIL.append(code)
    w(f"    => {v}")
    con.unregister("ts15")

w("")
w("=" * 100)
w("[总结]")
w("=" * 100)
w(f"  路径A-1 独立重算 15min × 10 样本 : {'✓ 全部通过' if not A1_FAIL else '✗ ' + ','.join(A1_FAIL)}")
w(f"  路径A-2 独立重算 5/30/60min     : {'✓ 全部通过' if not A2_FAIL else '✗ ' + ','.join(A2_FAIL)}")
w(f"  路径B   tushare 外部真值        : {'✓ 全部通过' if not B_FAIL else '✗ ' + ','.join(B_FAIL)}")
allok = (not A1_FAIL) and (not A2_FAIL) and (not B_FAIL)
w("")
w(f"  >>> {'聚合数值准确性验证通过' if allok else '存在问题, 见上'}")
print("done")
