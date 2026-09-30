"""T2 全量对账:v2 总行数 = v1 冻结基准行数 + v2 源覆盖之后新增的切片行数
v1 源已于 2026-09-22 退役删除,行数/末日以常量固化在 _common(V1_ROWS/V1_LAST);
切片按文件名日期与该冻结末日比较。
"""
_KNOWN_FLAGS = ("--json",)   # CLI 参数白名单（2026-09-30 审计 P0-2）

import os
import re
from pathlib import Path

import pyarrow.parquet as pq

from _common import V2, V2_GLOB, V1_ROWS, V1_LAST, duck, out, is_daily


def main():
    out("【T2 全量行数对账】")
    con = duck()
    n_v2 = con.execute(f"SELECT COUNT(*) FROM read_parquet('{V2_GLOB}')").fetchone()[0]
    con.close()
    n_old = V1_ROWS
    old_last = V1_LAST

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
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='T2 全量对账',
                allow_positional=False)
    verdict, notes = main()
    if "--json" in _sys_cli.argv:
        from _common import emit_verdict
        emit_verdict("T2 全量对账", verdict, notes)
    _sys_cli.exit(0 if verdict in ("PASS", "WARN") else 1)
