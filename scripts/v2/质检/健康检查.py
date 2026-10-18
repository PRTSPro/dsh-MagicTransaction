"""v2 健康检查:日更后跑一条命令,30 秒内给出全库健康结论
检查项:磁盘/内存、数据新鲜度、坏文件、因子新鲜度、残留与重复拉取进程、
垃圾体积(临时库/实验区/试跑区)、业务层状态。
输出:控制台报告 + _state 目录下 v2_health.json;--json 末尾输出 envelope schema=1
用法: E:/A-data/.venv/Scripts/python.exe 健康检查.py [--json]
"""
_KNOWN_FLAGS = ('--json',)   # CLI 参数白名单（2026-09-30 审计 P0-2）

import json
import sys
import time
from pathlib import Path

from _common import (V2, V2_GLOB, ADJ_DIR, STATE, duck, out,
                     scan_parquet_files, pullers_running, run_log)

JUNK_DIRS = [
    ("T0 迁移临时库", Path(r"E:\A-data\工作区\架构迁移_20260917\_T0临时库")),
    ("试跑区 parquet_v2_test", Path(r"E:\A-data\parquet_v2_test")),
    ("实验区(架构审视)", Path(r"E:\A-data\工作区\架构审视_20260917\实验区")),
    ("溢写缓冲 _tmp", Path(r"E:\A-data\_tmp")),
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


#: 交易日历（SSE；日更脚本同源）—— 数据新鲜度按**交易日**判，不按日历天（2026-10-04 修）
#: 🔴 2026-10-18（L-01）：路径改走**正本常量**（原为硬编码 `E:\A-data\...`）——
#: 硬编码的后果不是"报错"而是「换盘后读不到日历 ⇒ 水位判据静默退化」；
#: 同族已修三处（lake 视图 / 池 rule_sql / 策略 fin_sql），这是第四次。
from 交易日历 import DEFAULT_PATH as CALENDAR  # noqa: E402


def _trading_day_lag(last: "date"):
    """`(滞后交易日数, 基准日)`；基准 = ≤今天 的最后一个开市日。

    日历不可读/无覆盖 ⇒ `(None, None)`（调用方退回日历天口径并写明日历不可读）。
    """
    try:
        import csv
        from datetime import date as _date
        today = _date.today()
        days = []
        with open(CALENDAR, encoding="utf-8-sig", newline="") as fh:
            for r in csv.DictReader(fh):
                if r.get("is_open") == "1" and r.get("cal_date"):
                    s = r["cal_date"]
                    days.append(_date(int(s[:4]), int(s[4:6]), int(s[6:8])))
        past = [x for x in days if x <= today]
        if not past:
            return None, None
        expected = max(past)
        return sum(1 for x in days if last < x <= expected), expected
    except Exception:                                    # noqa: BLE001
        return None, None


def main():
    t0 = time.time()
    report = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "checks": {}, "warns": [], "fails": []}

    # --- 1 磁盘 / 内存 ---
    import shutil
    import psutil
    # 🔴 2026-10-05 review MIG-E-01：迁库后仓库在 E:\A-data，而这里仍 `disk_usage("F:/")`
    # （实测 F free=621.2GB / E free=305.8GB）⇒ **活库盘**跌破 50GB 不告警、掉盘也不告警
    # （全仓仅此一处磁盘判据）。现口径：活库盘 = V2 所在盘，是 FAIL 判据；F: 只作提示。
    live_root = V2.drive + "/"
    du = shutil.disk_usage(live_root)
    vm = psutil.virtual_memory()
    free_gb = du.free / 1024**3
    avail_gb = vm.available / 1024**3
    report["checks"][f"磁盘{V2.drive}(活库)剩余"] = f"{free_gb:.0f} GB"
    report["checks"]["内存可用"] = f"{avail_gb:.1f} GB"
    if free_gb < 50:
        report["fails"].append(f"活库盘 {V2.drive} 仅剩 {free_gb:.0f} GB")
    if avail_gb < 4:
        report["fails"].append(f"内存仅剩 {avail_gb:.1f} GB")
    try:
        fdu = shutil.disk_usage("F:/")
        report["checks"]["磁盘F(仅提示,已非活库)"] = f"{fdu.free / 1024**3:.0f} GB"
    except OSError as _e:
        report["checks"]["磁盘F(仅提示,已非活库)"] = f"不可用({type(_e).__name__})"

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
        # 🔴 **2026-10-04 修：原判据按"日历天 >= 4"判 ⇒ 长假必假红。**
        # 实测：10-03 22:5x 还 PASS，跨过零点到 10-04 立刻 WARN ⇒ 门禁红一个域，
        # 而 10-01~10-07 全休市（元数据\交易日历.csv），数据**根本不可能**前进
        # —— 与 `crypto status` 那次的教训同型：按"更新节奏"判，不按日历判。
        # 现口径：基准 = ≤今天 的**最后一个开市日**；滞后 = 基准之前还差几个交易日。
        #   0 个 = 跟得上（长假期间恒为 0）；1 个 = 当日数据尚未落（正常，不告警）；
        #   >=2 个 = 真的掉队 ⇒ WARN。日历不可读时退回旧口径并在告警里写明。
        lag_td, expected = _trading_day_lag(d)
        report["checks"]["数据滞留"] = (
            f"{lag_td} 个交易日 / {age} 日历天" if lag_td is not None else f"{age} 天")
        if lag_td is None:
            if age >= 4:
                report["warns"].append(
                    f"数据滞留 {age} 天(最新 {last_data})；交易日历不可读，按日历天判")
        elif lag_td >= 2:
            report["warns"].append(
                f"数据滞留 {lag_td} 个交易日(最新 {last_data}，应至 {expected})")

    # --- 2b 交易日历水平线（2026-10-05 全项目 review ASHARE-PIPE-01）---
    # 日历停在 20261231 且全仓无写方 ⇒ 到期后四个日更脚本 missing=[] 静默 rc=0；
    # 而上面 _trading_day_lag 的期望日**同取自该 CSV**（lag 恒 0）⇒ 三处守门全绿。
    # 这里把「日历必须领先今天 >= MIN_HORIZON_DAYS 天」变成显式 FAIL（提前 ~7 周报警）。
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from 交易日历 import (MIN_HORIZON_DAYS, CalendarTooOld, horizon_days,
                              read_calendar)
        try:
            _h = horizon_days(read_calendar())
            report["checks"]["交易日历水平线"] = f"{_h} 天(要求>={MIN_HORIZON_DAYS})"
            if _h < MIN_HORIZON_DAYS:
                report["fails"].append(
                    f"交易日历水平线不足：领先今天 {_h} 天 < {MIN_HORIZON_DAYS} 天"
                    f"（到期后日更会静默空转、分钟源只留 ~3.3 日 ⇒ 不可回补）；"
                    f"处置 python scripts\\v2\\落地\\交易日历刷新.py --from-csv <官方日历>")
        except CalendarTooOld as e:
            report["checks"]["交易日历水平线"] = "不可读"
            report["fails"].append(f"交易日历不可用：{e}")
    except Exception as e:  # noqa: BLE001 —— 本判据自身坏掉也要可见
        report["checks"]["交易日历水平线"] = f"检查异常({str(e)[:40]})"
        report["fails"].append(f"交易日历水平线判据异常：{str(e)[:120]}")

    # --- 3 坏文件 ---
    _, bad = scan_parquet_files(V2 / "1min")
    report["checks"]["坏文件"] = len(bad)
    if bad:
        report["fails"].append(f"1min 坏文件 {len(bad)} 个(半截写入)")

    # --- 3b 挂载层注册表一致性（2026-10-01 全项目 review #17 新增）---
    # 背景：同一份 lake 注册信息存在**三份** —— Python 权威 `scripts\v2\lakedb.py::LAKES`、
    # Rust `scripts\md_tools\src\backup.rs::LAKE_DIRS`（注释自称"与 lakedb.py 同构"），
    # 以及**至少 15 处在役脚本里硬编码的** biz catalog 路径（另有 6 处别名写成 `bizck`）。
    # （此处刻意不把那条路径写全 —— 否则本文件自己会被下面的统计计成一处，属自计数陷阱）
    # 三份任一漂移都不会被发现 —— 迁移/回滚/改目录时
    # 漏改一处即**静默读错库**。此处做两件低成本高价值的事：
    #   ① 权威 vs Rust：逐 lake 比 catalog 目录名（漂移即 FAIL，避免"看着同构、实则不同"）；
    #   ② 硬编码存量：只统计不判失败（改 15 处属独立任务，见 review #17 建议），
    #      数字上升即提示"新代码又绕过了统一挂载层"。
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from lakedb import LAKES as _LAKES
        _rs = (Path(r"E:\A-data\scripts\md_tools\src\backup.rs")).read_text(encoding="utf-8")
        _keys = set()
        for _m in __import__("re").finditer(r'\("(\w+)",\s*"(ducklake\w*)"\)', _rs):
            _keys.add((_m.group(1), _m.group(2)))
        # 🔴 XD-01（2026-10-11 全项目深度review，high）：**main.rs::LAKES（Rust 引擎的
        # 挂载注册表）也要逐键核对** —— 修复前本判据只对 backup.rs::LAKE_DIRS，
        # main.rs 缺键（md_tools 挂载即失败）无机验判据，冻结清单 §1.B 形同虚设。
        _mainrs = (Path(r"E:\A-data\scripts\md_tools\src\main.rs")).read_text(encoding="utf-8")
        _l0 = _mainrs.find("const LAKES")
        _lake_region = _mainrs[_l0:_mainrs.find("];", _l0)] if _l0 >= 0 else ""
        _mkeys = set(__import__("re").findall(r'key:\s*"(\w+)"', _lake_region))
        _drift = []
        for _k, _v in _LAKES.items():
            _dir = _v.catalog.parent.name
            if _k in ("biz",):
                _want = "ducklake"
            else:
                _want = f"ducklake_{_k}"
            if _dir != _want:
                _drift.append(f"lakedb.{_k} 目录 {_dir} ≠ 约定 {_want}")
            if _k not in {x[0] for x in _keys}:
                _drift.append(f"backup.rs::LAKE_DIRS 缺 {_k}")
            if _k not in _mkeys:
                _drift.append(f"main.rs::LAKES 缺 {_k}")
        report["checks"]["挂载层注册表"] = (
            f"lakedb {len(_LAKES)} 条 / backup.rs {len(_keys)} 条 / main.rs {len(_mkeys)} 条")
        if _drift:
            report["fails"].append("挂载层注册表漂移：" + "；".join(_drift))
        # 硬编码存量统计（仅提示）
        import re as _re
        _hard = 0
        for _p in (Path(r"E:\A-data\scripts\v2")).rglob("*.py"):
            if _p.name == "lakedb.py":
                continue
            try:
                _t = _p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            # 模式串故意拆开拼：否则本文件自己会被计成一处硬编码（自计数）
            _pat = "ducklake:sqlite:" + "E:/A-data/ducklake/" + "catalog.db"
            _hard += len(_re.findall(_re.escape(_pat), _t))
        report["checks"]["硬编码 biz catalog"] = f"{_hard} 处（统一挂载层外的存量）"
        if _hard > 15:
            report["warns"].append(
                f"硬编码 biz catalog 增至 {_hard} 处（基线 15）—— 新代码请用 "
                f"`from lakedb import lake_attach`，勿再复制路径（review #17）")
    except Exception as _e:                     # noqa: BLE001 —— 检查自身失败不阻断体检
        report["warns"].append(f"挂载层一致性检查未执行：{type(_e).__name__}: {_e}")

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
    biz = Path(r"E:\A-data\ducklake")
    biz_gb = dir_size(biz)
    report["checks"]["业务层"] = fmt_gb(biz_gb) if biz.exists() else "未建成"

    # --- 7 派生频率(5/15/30min/日K)滞后 ---
    if biz.exists():
        try:
            con = duck()
            # 2026-10-01 review #17：改用统一挂载层（此前这里硬编码 catalog 路径 + 别名 bizck，
            # 是"15 处绕过"的一员）。lakedb 内部会 LOAD ducklake/sqlite 并按注册表 ATTACH，
            # 形态开关 ADATA_DB_MODE 与目录变更自此一处生效。
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
            from lakedb import lake_attach as _lake_attach
            _lake_attach(con, "biz", ro=True, use=False, alias="bizck")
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
        # 🔴 AQ-01（2026-10-11）：ok/rc 只由 **fails** 决定 —— WARN 按全项目契约「不算失败」
        # （门禁.py 对 WARN 域自扫标记、rc=0 归入 warned 而非 failed）。修复前 WARN 折成
        # ok=false/rc=1 ⇒ 假红：门禁把它当失败，真失败时人反而不惊讶。status 标签仍保留
        # WARN（供人读与 v2_health.json 存档），只是不再变成退出码。
        env = {"schema": 1, "ok": not report["fails"], "command": "健康检查",
               "data": {"status": status, "time": report["time"],
                        "checks": report["checks"],
                        "warns": report["warns"], "fails": report["fails"]}}
        print(json.dumps(env, default=str))
    return 1 if report["fails"] else 0


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='健康检查',
                allow_positional=False)
    raise SystemExit(run_log(main))
