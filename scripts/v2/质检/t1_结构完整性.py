"""T1 结构完整性:事实层文件级体检
- 1min 全部 parquet footer 可读
- 月目录 2009-01..2026-08 齐全,每月恰好 data.parquet
- 当前月目录只允许日文件(YYYY-MM-DD.parquet)
- adj_factor 年文件 2009..2026 齐全且可读
"""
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
    expect_hist = month_range(2009, 1, 2026, 8)          # 应为完整月文件
    missing = [x for x in expect_hist if x not in months]
    out(f"  历史月目录: 期望 {len(expect_hist)},实有 {len([m for m in months if m in set(expect_hist)])},"
        f"缺 {missing[:5]}{'…' if len(missing) > 5 else ''}")
    if missing:
        fails.append(f"缺历史月目录 {len(missing)} 个")

    # 历史月内只准有 data.parquet;当月及以后只准有日文件
    stray_files, stray_dirs = [], []
    for mo in months:
        dd = root / mo
        if mo in set(expect_hist):
            names = {f.name for f in dd.iterdir()}
            if names != {"data.parquet"}:
                stray_files.append((mo, sorted(names)))
        else:
            bad_names = [f.name for f in dd.iterdir() if not re.fullmatch(r"\d{4}-\d{2}-\d{2}\.parquet", f.name)]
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
    expect_years = [str(y) for y in range(2009, 2027)]
    miss_y = [y for y in expect_years if y not in years]
    out(f"  因子年文件: {len(years)}/18,缺 {miss_y}")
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
    main()
