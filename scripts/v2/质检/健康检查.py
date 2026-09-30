"""v2 健康检查:日更后跑一条命令,30 秒内给出全库健康结论
检查项:磁盘/内存、数据新鲜度、坏文件、因子新鲜度、残留与重复拉取进程、
垃圾体积(临时库/实验区/试跑区)、业务层状态。
输出:控制台报告 + _state 目录下 v2_health.json;--json 末尾输出 envelope schema=1
用法: F:/A-data/.venv/Scripts/python.exe 健康检查.py [--json]
"""
_KNOWN_FLAGS = ('--json',)   # CLI 参数白名单（2026-09-30 审计 P0-2）

import json
import sys
import time
from pathlib import Path

from _common import (V2, V2_GLOB, ADJ_DIR, STATE, duck, out,
                     scan_parquet_files, pullers_running)

JUNK_DIRS = [
    ("T0 迁移临时库", Path(r"F:\A-data\工作区\架构迁移_20260917\_T0临时库")),
    ("试跑区 parquet_v2_test", Path(r"F:\A-data\parquet_v2_test")),
    ("实验区(架构审视)", Path(r"F:\A-data\工作区\架构审视_20260917\实验区")),
    ("溢写缓冲 _tmp", Path(r"F:\A-data\_tmp")),
]


def dir_size(p: Path):
    if not p.exists():
        return None
    if p.is_file():
        return p.stat().st_size
    n = 0
    for r, _, fs in p.walk():
        for f in fs:
            try:
                n += (r / f).stat().st_size if isinstance(r, Path) else 0
            except OSError:
                pass
    return n


def fmt_gb(n):
    return f"{n / 1024**3:.1f} GB" if n is not None else "不存在"


def main():
    t0 = time.time()
    report = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "checks": {}, "warns": [], "fails": []}

    # --- 1 磁盘 / 内存 ---
    import shutil
    import psutil
    du = shutil.disk_usage("F:/")
    vm = psutil.virtual_memory()
    free_gb = du.free / 1024**3
    avail_gb = vm.available / 1024**3
    report["checks"]["磁盘F剩余"] = f"{free_gb:.0f} GB"
    report["checks"]["内存可用"] = f"{avail_gb:.1f} GB"
    if free_gb < 50:
        report["fails"].append(f"F 盘仅剩 {free_gb:.0f} GB")
    if avail_gb < 4:
        report["fails"].append(f"内存仅剩 {avail_gb:.1f} GB")

    # --- 2 数据新鲜度 ---
    con = duck()
    daily = sorted(p for p in (V2 / "1min").glob("*/*.parquet"))
    last_data = None
    if daily:
        last_daily = daily[-1]
        last_data = str(con.execute(
            f"SELECT max(trade_time) FROM read_parquet('{last_daily.as_posix()}')"
        ).fetchone()[0])
    else:
        months = sorted(d for d in (V2 / "1min").iterdir() if d.is_dir())
        if months:
            last_data = str(con.execute(
                f"SELECT max(trade_time) FROM read_parquet('{(months[-1] / 'data.parquet').as_posix()}')"
            ).fetchone()[0])
    n_v2 = con.execute(f"SELECT COUNT(*) FROM read_parquet('{V2_GLOB}')").fetchone()[0]
    con.close()
    report["checks"]["1min总行数"] = f"{n_v2:,}"
    report["checks"]["最新数据"] = str(last_data) if last_data else "无"
    if last_data:
        from datetime import date
        d = date(*map(int, str(last_data)[:10].split("-")))
        age = (date.today() - d).days
        report["checks"]["数据滞留"] = f"{age} 天"
        if age >= 4:
            report["warns"].append(f"数据滞留 {age} 天(最新 {last_data})")

    # --- 3 坏文件 ---
    _, bad = scan_parquet_files(V2 / "1min")
    report["checks"]["坏文件"] = len(bad)
    if bad:
        report["fails"].append(f"1min 坏文件 {len(bad)} 个(半截写入)")

    # --- 4 因子 ---
    fac_max, fac_rows = None, 0
    if ADJ_DIR.exists():
        con = duck()
        files = sorted(ADJ_DIR.glob("*.parquet"))
        if files:
            lst = "[" + ", ".join(f"'{p.as_posix()}'" for p in files) + "]"
            fac_rows = con.execute(f"SELECT COUNT(*) FROM read_parquet({lst})").fetchone()[0]
            fac_max = str(con.execute(
                f"SELECT max(trade_date) FROM read_parquet({lst})").fetchone()[0])
        con.close()
    report["checks"]["因子行数"] = f"{fac_rows:,}"
    report["checks"]["因子最新日"] = str(fac_max) if fac_max else "无"
    pullers = pullers_running()
    report["checks"]["落地拉取进程"] = pullers
    if pullers > 2:
        report["warns"].append(f"落地拉取进程 {pullers} 个——疑似重复拉取,同一 token 并行会互相限频")
    if pullers == 0 and fac_max and fac_max < str(last_data or "")[:10]:
        report["warns"].append(f"因子落后于行情(因子至 {fac_max},行情至 {last_data[:10]})")

    # --- 5 垃圾体积 ---
    junk = {}
    for name, p in JUNK_DIRS:
        sz = dir_size(p)
        junk[name] = fmt_gb(sz)
        if sz and sz > 10 * 1024**3:
            report["warns"].append(f"{name} 占 {fmt_gb(sz)},可考虑清理")
    report["checks"]["垃圾体积"] = junk

    # --- 6 业务层 ---
    # 2026-09-28 起 = DuckLake 目录(catalog + data);minute_v2.duckdb 已退役
    biz = Path(r"F:\A-data\ducklake")
    biz_gb = dir_size(biz)
    report["checks"]["业务层"] = fmt_gb(biz_gb) if biz.exists() else "未建成"

    # --- 7 派生频率(5/15/30min/日K)滞后 ---
    if biz.exists():
        try:
            con = duck()
            con.execute("LOAD ducklake")
            con.execute("LOAD sqlite")
            con.execute("ATTACH 'ducklake:sqlite:F:/A-data/ducklake/catalog.db' "
                        "AS bizck (DATA_PATH 'F:/A-data/ducklake/data', READ_ONLY)")
            rows = con.execute(
                "SELECT freq, MAX(trade_date) FROM bizck.import_log GROUP BY freq").fetchall()
            con.close()
            dmax = dict(rows)
            one = dmax.get("1min")
            report["checks"]["派生最新日"] = ", ".join(
                f"{f}:{dmax.get(f) or '缺'}" for f in ("5min", "15min", "30min", "1day"))
            miss = [f for f in ("5min", "15min", "30min", "1day") if not dmax.get(f)]
            lag = [f for f in ("5min", "15min", "30min", "1day")
                   if one and dmax.get(f) and dmax[f] < one]
            if miss:
                report["warns"].append(f"派生表未建成:{miss}")
            if lag:
                report["warns"].append(f"派生表落后 1min:{lag}(跑 派生频率落地.py 补齐)")
        except Exception as e:
            report["checks"]["派生最新日"] = f"无法读取(库占用? {str(e)[:40]})"

    # --- 结论 ---
    status = "FAIL" if report["fails"] else ("WARN" if report["warns"] else "HEALTHY")
    report["status"] = status
    out("=" * 62)
    out(f"v2 健康检查  {report['time']}   ==> {status}")
    out("=" * 62)
    for k, v in report["checks"].items():
        out(f"  {k:<14}: {v}")
    for w in report["warns"]:
        out(f"  WARN: {w}")
    for f_ in report["fails"]:
        out(f"  FAIL: {f_}")
    out(f"耗时 {time.time() - t0:.0f}s")

    STATE.mkdir(parents=True, exist_ok=True)
    (STATE / "v2_health.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if "--json" in sys.argv:
        env = {"schema": 1, "ok": status == "HEALTHY", "command": "健康检查",
               "data": {"status": status, "time": report["time"],
                        "checks": report["checks"],
                        "warns": report["warns"], "fails": report["fails"]}}
        print(json.dumps(env, default=str))
    return 0 if status == "HEALTHY" else 1


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='健康检查',
                allow_positional=False)
    raise SystemExit(main())
