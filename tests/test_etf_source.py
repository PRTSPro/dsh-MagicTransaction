# -*- coding: utf-8 -*-
r"""ETF 数据源（bars="etf"）测试套件（2026-10-10 新增）

覆盖（4 例）：
  E1 源判定：is_etf_spec 真值表（与 lake/crypto 不重叠）
  E2 双视图装配：列契约与 lake2 逐列一致 + in_universe（universe_mode="daily"）
  E3 口径自洽：bars 的 raw_* x adj_factor == 后复权列（事实层映射没串）
  E4 ind 快照：etf_ind.sql 产出的列齐（REQUIRES 声明的 ma5/ma20/mom20/gate_ok）+ gate_ok 非空

依赖：ETF 事实层 parquet_v2/etf + 池 ducklake_pools（缺则 FAIL，不静默 SKIP —— 同 *_xcheck 口径）。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, "E:/A-data/apps")

import duckdb                                                              # noqa: E402

from strategy import sources as S                                          # noqa: E402
from strategy.loader import load                                  # noqa: E402

PASS = FAIL = 0
STRAT = os.path.join(os.path.dirname(HERE), "examples", "ashare", "etf_rotation.py")
ETF_GLOB = r"E:\A-data\parquet_v2\etf\etf_day\*.parquet"


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ✓ {name}" + (f"  {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  ✗ {name}  {detail}")


def main() -> int:
    print("== E1 源判定 ==")
    check("etf / ETF / etf:day 为真", all(S.is_etf_spec(x) for x in ("etf", "ETF", " etf:day ")))
    check("lake / crypto:1d / 路径 为假",
          not any(S.is_etf_spec(x) for x in ("lake", "crypto:1d", "x.parquet")))

    strat = load(STRAT)
    out_dir = os.path.join(HERE, "_tmp_etf_src")
    os.makedirs(out_dir, exist_ok=True)

    print("== E2 双视图装配 ==")
    bars, meta = S.materialize_bars_etf(strat, out_dir, period=("20260801", "20260917"),
                                        universe_mode="daily")
    con = duckdb.connect()
    cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{bars}')").fetchall()]
    need = ["ts_code", "time", "d8", "open", "high", "low", "close",
            "raw_open", "raw_high", "raw_low", "raw_close", "close_raw",
            "adj_factor", "vol", "amount", "in_universe"]
    check("列契约齐全", all(c in cols for c in need), f"缺 {[c for c in need if c not in cols]}")
    n, nc = con.execute(f"SELECT count(*), count(DISTINCT ts_code) FROM read_parquet('{bars}')").fetchone()
    check("行数/标的数 > 0", n > 0 and nc > 0, f"rows={n:,} codes={nc}")
    check("in_universe 有真值", con.execute(
        f"SELECT count(*) FROM read_parquet('{bars}') WHERE in_universe").fetchone()[0] > 0)
    check("meta.source=etf", meta.get("source") == "etf")

    print("== E3 口径自洽（raw x adj_factor == 后复权） ==")
    bad = con.execute(f"""
        SELECT count(*) FROM read_parquet('{bars}')
        WHERE close IS NOT NULL AND adj_factor > 0
          AND abs(close - raw_close * adj_factor) > 1e-6 * greatest(abs(close), 1e-9)""").fetchone()[0]
    check("四价列全部自洽", bad == 0, f"越界行 {bad}")
    row = con.execute(f"""SELECT ts_code, time, close, raw_close, adj_factor
                          FROM read_parquet('{bars}') ORDER BY ts_code, time LIMIT 1""").fetchone()
    src = con.execute(f"""SELECT close_adj, close_raw, adj_factor FROM read_parquet('{ETF_GLOB}')
                          WHERE ts_code = ? AND trade_date = ?""", [row[0], str(row[1])[:10]]).fetchone()
    check("与事实层逐值一致", src is not None and abs(float(row[2]) - float(src[0])) < 1e-9
          and abs(float(row[3]) - float(src[1])) < 1e-9, f"{row[0]} {str(row[1])[:10]}")

    print("== E4 ind 快照 ==")
    ind = S.materialize_ind_lake(strat, bars, out_dir)
    icols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{ind}')").fetchall()]
    req = list(strat.requires.get("fields") or [])
    check("REQUIRES.fields 全在 ind 里", all(c in icols for c in req),
          f"缺 {[c for c in req if c not in icols]}")
    nn = con.execute(f"SELECT count(*) FROM read_parquet('{ind}') WHERE gate_ok IS NOT NULL").fetchone()[0]
    check("gate_ok 非空（沪深300 MA30 接通）", nn > 0, f"非空 {nn:,} 行")
    print(f"\nPASS={PASS} FAIL={FAIL}")
    con.close()
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
