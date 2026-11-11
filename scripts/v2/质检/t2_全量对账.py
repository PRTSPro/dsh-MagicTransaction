"""T2 全量对账:v2 总行数 = v1 冻结基准行数 + v2 源覆盖之后新增的切片行数
用法：%PY% scripts\\v2\\质检\\t2_全量对账.py [--json]（也由 run_all.py 以模块方式调用）
v1 源已于 2026-09-22 退役删除,行数/末日以常量固化在 _common(V1_ROWS/V1_LAST);
切片按**文件实际覆盖的日期区间**与该冻结末日比较:日文件覆盖当日,归档月
`<月>/data.parquet` 覆盖该月整月(跨冻结末日的那个月只能按内容过滤,见 file_cover)。
"""
_KNOWN_FLAGS = ("--json",)   # CLI 参数白名单（2026-09-30 审计 P0-2）

import os
import re
from datetime import date, timedelta
from pathlib import Path

import pyarrow.parquet as pq

from _common import V2, V2_GLOB, V1_ROWS, V1_LAST, duck, out, is_daily

_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
#: 归档月横跨冻结末日时,按内容过滤所用的时间列(事实层 1min 列契约)
_TS_COL = "trade_time"


def file_cover(dir_name: str, fname: str, old_last: str) -> str:
    """一个事实层文件对「v2 新增行」的贡献口径(纯函数,可单测)。

    返回:
      "all"  —— 整个文件都晚于 v1 覆盖,行数可直接取 parquet 元数据
      "tail" —— 归档月包横跨冻结末日,只有该日之后的行算新增(必须读内容过滤)
      "none" —— 完全落在 v1 覆盖内(或不是可归属的数据文件)

    🔴 为什么不能只比目录名(2026-10-03 review QC-02):
    原实现 `Path(r).name > old_ym` 只对**现存日文件**成立。2026-09 归档成
    `2026-09/data.parquet` 后(archive-month 归档完会删掉该月日文件),
    `'2026-09' > '2026-09'` 为假 ⇒ 冻结日之后的 **11,455,354 行**凭空消失,
    残差恒正 ⇒ 次月首个交易日按配方归档后 **T2 必假 FAIL**(假红会训练人忽略告警)。
    归档月包覆盖的是**整月**(含已在 v1 基准里的 09-01..09-16),所以边界月只能
    按 `_TS_COL` 内容过滤,不能整包计入(否则重复计数、残差转负)。
    """
    if not fname.endswith(".parquet"):       # `.parquet.tmp` 半成品不计(v2 总数也不含)
        return "none"
    if not _MONTH_RE.fullmatch(dir_name):
        return "none"                        # 非月目录(如 _fails/)里的行无处归属 → 落进残差 FAIL
    stem = Path(fname).stem
    old_ym = old_last[:7]
    if stem == "data":
        if dir_name > old_ym:
            return "all"
        return "tail" if dir_name == old_ym else "none"
    if is_daily(stem) and stem[:7] == dir_name:
        return "all" if stem.replace("-", "") > old_last.replace("-", "") else "none"
    return "none"


def tail_rows(con, path: Path, old_last: str) -> int:
    """归档月横跨冻结末日:只数该日之后的行(元数据行数是整月的,不能用)。"""
    boundary = (date.fromisoformat(old_last) + timedelta(days=1)).isoformat()
    p = str(path).replace("\\", "/").replace("'", "''")
    return con.execute(
        f"SELECT COUNT(*) FROM read_parquet('{p}') "
        f"WHERE {_TS_COL} >= TIMESTAMP '{boundary} 00:00:00'").fetchone()[0]


def main():
    out("【T2 全量行数对账】")
    con = duck()
    n_v2 = con.execute(f"SELECT COUNT(*) FROM read_parquet('{V2_GLOB}')").fetchone()[0]
    n_old = V1_ROWS
    old_last = V1_LAST

    extra = 0
    extra_files = 0
    tail_files = 0
    for r, _, fs in os.walk(V2 / "1min"):
        dir_name = Path(r).name
        for f in fs:
            cov = file_cover(dir_name, f, old_last)
            if cov == "none":
                continue
            p = Path(r) / f
            if cov == "all":
                extra += pq.ParquetFile(p).metadata.num_rows
            else:                            # tail:归档月包横跨冻结末日,按内容过滤
                extra += tail_rows(con, p, old_last)
                tail_files += 1
            extra_files += 1
    con.close()

    expected = n_old + extra
    diff = n_v2 - expected
    out(f"  v1 源基准      : {n_old:,} 行(源覆盖至 {old_last})")
    out(f"  v2 新增切片    : {extra:,} 行({extra_files} 个文件,晚于源覆盖"
        + (f";其中 {tail_files} 个归档月包按内容过滤" if tail_files else "") + ")")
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
