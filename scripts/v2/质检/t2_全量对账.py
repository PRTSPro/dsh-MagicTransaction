"""T2 全量对账:v2 总行数 = v1 源行数 + v2 源覆盖之后新增的日切片行数
源(v1)已冻结,是行数基准;日切片按文件名日期与源最大交易日比较。
"""
import os
import re
from pathlib import Path

import pyarrow.parquet as pq

from _common import V2, V2_GLOB, OLD_GLOB, duck, out, is_daily


def main():
    out("【T2 全量行数对账】")
    con = duck()
    n_v2 = con.execute(f"SELECT COUNT(*) FROM read_parquet('{V2_GLOB}')").fetchone()[0]
    n_old = con.execute(f"SELECT COUNT(*) FROM read_parquet('{OLD_GLOB}')").fetchone()[0]
    old_last = str(con.execute(
        f"SELECT max(trade_time) FROM read_parquet('{OLD_GLOB}')").fetchone()[0])[:10]
    con.close()

    extra = 0
    extra_files = 0
    old_ym = old_last[:7]
    for r, _, fs in os.walk(V2 / "1min"):
        for f in fs:
            stem = Path(f).stem
            p = Path(r) / f
            if is_daily(stem) and stem.replace("-", "") > old_last.replace("-", ""):
                extra += pq.ParquetFile(p).metadata.num_rows
                extra_files += 1
            elif stem == "data" and Path(r).name > old_ym:
                extra += pq.ParquetFile(p).metadata.num_rows
                extra_files += 1

    expected = n_old + extra
    diff = n_v2 - expected
    out(f"  v1 源基准      : {n_old:,} 行(源覆盖至 {old_last})")
    out(f"  v2 新增日切片  : {extra:,} 行({extra_files} 个文件,晚于源覆盖)")
    out(f"  v2 实际        : {n_v2:,} 行")
    out(f"  期望           : {expected:,} 行   差异 {diff:+,}")
    verdict = "PASS" if diff == 0 else "FAIL"
    out(f"  ==> T2 {verdict}")
    return verdict, [f"行数差异 {diff:+,}"] if diff else []


if __name__ == "__main__":
    main()
