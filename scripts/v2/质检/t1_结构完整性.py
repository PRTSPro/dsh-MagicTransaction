"""T1 结构完整性:事实层文件级体检
用法：%PY% scripts\\v2\\质检\\t1_结构完整性.py [--json]（也由 run_all.py 以模块方式调用）
- 1min 全部 parquet footer 可读
- 月目录自 2009-01 起连续齐全(缺失即 FAIL)
- 形态规则(不依赖归档进度):含 data.parquet 的月目录只准有 data.parquet;
  无 data.parquet 的月目录只准有日文件(YYYY-MM-DD.parquet)
- adj_factor 年文件 2009..最新数据年 齐全且可读
(2026-09-21 去硬编码:原先写死 2009-01..2026-08 / 2009..2026,10 月起误判)
"""
_KNOWN_FLAGS = ("--json",)   # CLI 参数白名单（2026-09-30 审计 P0-2）

import re
from _common import V2, ADJ_DIR, scan_parquet_files, out


def month_range(y0, m0, y1, m1):
    r = []
    y, m = y0, m0
    while (y, m) <= (y1, m1):
        r.append(f"{y}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return r


def main():
    fails, warns = [], []
    out("【T1 结构完整性】")

    # --- 1min ---
    root = V2 / "1min"
    good, bad = scan_parquet_files(root)
    out(f"  1min parquet: {len(good)} 好 / {len(bad)} 坏")
    for p, e in bad[:10]:
        out(f"    坏: {p}  {e}")
    if bad:
        fails.append(f"1min 坏文件 {len(bad)} 个(半截/损坏)")

    months = sorted(d.name for d in root.iterdir()
                    if d.is_dir() and re.fullmatch(r"\d{4}-\d{2}", d.name))
    day_dates = sorted(p.stem for mo in months for p in (root / mo).glob("*.parquet")
                       if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem))
    if day_dates:
        latest = day_dates[-1]                            # YYYY-MM-DD
    elif months:
        latest = months[-1] + "-01"
    else:
        latest = "2009-01-01"
    latest_y, latest_m = int(latest[:4]), int(latest[5:7])
    expect_months = month_range(2009, 1, latest_y, latest_m)
    missing = [x for x in expect_months if x not in months]
    out(f"  月目录: 期望 2009-01~{latest_y}-{latest_m:02d} 共 {len(expect_months)},"
        f"实有 {len([m for m in months if m in set(expect_months)])},"
        f"缺 {missing[:5]}{'…' if len(missing) > 5 else ''}")
    if missing:
        fails.append(f"缺月目录 {len(missing)} 个")

    # 形态规则:有 data.parquet 的月只准有 data.parquet;无 data.parquet 的月只准有日文件
    stray_files, stray_dirs = [], []
    for mo in months:
        dd = root / mo
        names = {f.name for f in dd.iterdir()}
        if "data.parquet" in names:
            if names != {"data.parquet"}:
                stray_files.append((mo, sorted(names)))
        else:
            bad_names = [n for n in names if not re.fullmatch(r"\d{4}-\d{2}-\d{2}\.parquet", n)]
            if bad_names:
                stray_files.append((mo, bad_names))
    for f in root.iterdir():
        if f.is_file():
            stray_files.append(("<根>", [f.name]))
        elif f.is_dir() and not re.fullmatch(r"\d{4}-\d{2}", f.name) and not f.name.startswith("_"):
            stray_dirs.append(f.name)
    if stray_files:
        out(f"  [!] 形态异常 {len(stray_files)} 处: {stray_files[:4]}")
        fails.append(f"目录形态异常 {len(stray_files)} 处")
    if stray_dirs:
        out(f"  [!] 非月目录: {stray_dirs}")
        warns.append(f"根下非常规目录 {stray_dirs}")

    # --- adj_factor ---
    years = sorted(p.stem for p in ADJ_DIR.glob("*.parquet")) if ADJ_DIR.exists() else []
    expect_years = [str(y) for y in range(2009, latest_y + 1)]
    miss_y = [y for y in expect_years if y not in years]
    out(f"  因子年文件: {len(years)}/{len(expect_years)},缺 {miss_y}")
    if miss_y:
        fails.append(f"缺因子年文件 {miss_y}")
    _, adj_bad = scan_parquet_files(ADJ_DIR) if ADJ_DIR.exists() else ([], [])
    if adj_bad:
        fails.append(f"因子坏文件 {len(adj_bad)} 个")

    for w in warns:
        out(f"  WARN: {w}")
    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    out(f"  ==> T1 {verdict}")
    return verdict, fails + warns


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='T1 结构完整性',
                allow_positional=False)
    verdict, notes = main()
    if "--json" in _sys_cli.argv:
        from _common import emit_verdict
        emit_verdict("T1 结构完整性", verdict, notes)
    _sys_cli.exit(0 if verdict in ("PASS", "WARN") else 1)
