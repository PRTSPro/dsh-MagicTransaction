"""T3 数据质量抽查:抽样月文件(随机 4 个)+ 全部日文件
用法：%PY% scripts\\v2\\质检\\t3_数据质量抽查.py [--json]（也由 run_all.py 以模块方式调用）
判据(经 2026-09-18 首轮实测校准):
- 价格非正(真坏)          → FAIL;NULL 价且 vol=0 为停牌占位行 → WARN(源固有)
- OHLC 关系,容差 1e-6      → FAIL(high=11.849999999999998 型浮点尾差忽略)
- vol<0 或 amount<-1e-6    → FAIL(amount ≈ -1e-11 的浮点零忽略)
- (ts_code,trade_time) 重复 → FAIL
- 零成交量占比              → WARN 统计
- 每标的 K 线数:日文件 200~250 之外、月文件 <100 → 列出
"""
_KNOWN_FLAGS = ("--json",)   # CLI 参数白名单（2026-09-30 审计 P0-2）

import random
import re
from pathlib import Path

from _common import V2, SEED, duck, out, is_daily

Q_QUALITY = """
SELECT
  COUNT(*)                                                     AS n,
  SUM(CASE WHEN open<=0 OR high<=0 OR low<=0 OR close<=0
           THEN 1 ELSE 0 END)                                  AS bad_price,
  SUM(CASE WHEN open IS NULL OR high IS NULL
           OR low IS NULL OR close IS NULL THEN 1 ELSE 0 END)  AS null_price,
  SUM(CASE WHEN high<low-1e-6 OR high<open-1e-6 OR high<close-1e-6
           OR low>open+1e-6 OR low>close+1e-6 THEN 1 ELSE 0 END) AS bad_ohlc,
  SUM(CASE WHEN vol<0 OR amount < -1e-6 THEN 1 ELSE 0 END)     AS bad_vol,
  SUM(CASE WHEN vol=0 THEN 1 ELSE 0 END)                       AS zero_vol
FROM read_parquet('{path}')
"""
Q_DUP = """
SELECT COALESCE(SUM(c-1), 0) FROM (
  SELECT COUNT(*) AS c FROM read_parquet('{path}')
  GROUP BY ts_code, trade_time HAVING COUNT(*) > 1)
"""
Q_BARS = """
SELECT min(c), max(c), median(c) FROM (
  SELECT COUNT(*) AS c FROM read_parquet('{path}') GROUP BY ts_code)
"""
# 日文件:每标的应 241 根;月文件:241×交易日,离群只看 <100(当月新股/退市部分月)
Q_BARS_DAILY = """
SELECT ts_code, c FROM (
  SELECT ts_code, COUNT(*) AS c FROM read_parquet('{path}') GROUP BY ts_code)
WHERE c < 200 OR c > 250 ORDER BY c LIMIT 8
"""
Q_BARS_MONTH = """
SELECT ts_code, c FROM (
  SELECT ts_code, COUNT(*) AS c FROM read_parquet('{path}') GROUP BY ts_code)
WHERE c < 100 ORDER BY c LIMIT 8
"""


def check_file(con, p: Path, is_month: bool):
    tag = p.parent.name + ("/月" if is_month else "/" + p.stem)
    q = str(p).replace("\\", "/")
    n, bad_price, null_price, bad_ohlc, bad_vol, zero_vol = con.execute(
        Q_QUALITY.format(path=q)).fetchone()
    dup = con.execute(Q_DUP.format(path=q)).fetchone()[0]
    bmin, bmax, bmed = con.execute(Q_BARS.format(path=q)).fetchone()
    odd = con.execute((Q_BARS_MONTH if is_month else Q_BARS_DAILY)
                      .format(path=q)).fetchall()
    out(f"  {tag}: {n:,} 行 | 非正价 {bad_price} NULL价 {null_price} "
        f"坏OHLC {bad_ohlc} 负量额 {bad_vol} | 重复 {dup} "
        f"| 零量 {zero_vol}({zero_vol / max(n, 1) * 100:.1f}%) "
        f"| K线 min/中位/max = {bmin}/{bmed:.0f}/{bmax}")
    if odd:
        out(f"      K线数离群: {odd}")
    fails = []
    if bad_price:
        fails.append(f"{tag}: 非正价 {bad_price}")
    if bad_ohlc:
        fails.append(f"{tag}: 坏OHLC(带容差) {bad_ohlc}")
    if bad_vol:
        fails.append(f"{tag}: 负量额 {bad_vol}")
    if dup:
        fails.append(f"{tag}: 重复键 {dup}")
    warns = []
    if null_price:
        warns.append(f"{tag}: NULL价占位 {null_price}(源固有)")
    return fails, warns, zero_vol


def main():
    out("【T3 数据质量抽查】")
    root = V2 / "1min"
    month_files = sorted(d / "data.parquet" for d in root.iterdir()
                         if d.is_dir() and re.fullmatch(r"\d{4}-\d{2}", d.name)
                         and (d / "data.parquet").exists())
    daily_files = sorted(p for p in root.glob("*/*.parquet") if is_daily(p.stem))
    rng = random.Random(SEED)
    sample = [(p, True) for p in rng.sample(month_files, min(4, len(month_files)))] \
        + [(p, False) for p in daily_files]

    con = duck()
    all_fails, all_warns, total_zero = [], [], 0
    for p, is_month in sample:
        f, w, zv = check_file(con, p, is_month)
        all_fails += f
        all_warns += w
        total_zero += zv
    con.close()

    if total_zero:
        all_warns.append(f"零成交量 K 线合计 {total_zero:,}(无成交分钟,正常现象)")
    out(f"  抽样 {len(sample)} 个文件")
    for w in all_warns:
        out(f"  WARN: {w}")
    verdict = "FAIL" if all_fails else "PASS"
    out(f"  ==> T3 {verdict}")
    return verdict, all_fails + all_warns


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='T3 数据质量抽查',
                allow_positional=False)
    verdict, notes = main()
    if "--json" in _sys_cli.argv:
        from _common import emit_verdict
        emit_verdict("T3 数据质量抽查", verdict, notes)
    _sys_cli.exit(0 if verdict in ("PASS", "WARN") else 1)
