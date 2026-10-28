"""v2 健康检查:日更后跑一条命令,30 秒内给出全库健康结论
检查项:磁盘/内存、数据新鲜度(**外部锚 = 交易日历**)、坏文件、因子新鲜度、残留与重复拉取进程、
垃圾体积(临时库/实验区/试跑区)、业务层状态、派生层水位、**分域水位(加密/公告,只读输入)**。
输出:控制台报告 + _state 目录下 v2_health.json;--json 末尾输出 envelope schema=1
用法: E:/A-data/.venv/Scripts/python.exe 健康检查.py [--json]

🔴 2026-10-26（DEF-20261026-36）：本判据曾是**自指式假绿** —— 同一时段 crypto 落后 39h、
公告账本 partial、北交所 347 只连续零行，它照样报 `HEALTHY / fails=[] / warns=[]`。
根因不是阈值松，而是**基准自指**：`数据滞留` 拿事实层自身最新日当"该到哪天"、
`派生最新日` 只跟同表 `1min` 行比、派生/因子之外的分域根本不在视野里。
现口径（三条）：
  ① **外部锚**：一切水位判据的基准 = 交易日历换算出"今天该到哪天"（见 `fact_expect`/`derive_expect`）；
  ② **派生纳入判定**：`派生最新日` 不再只打印，落后外部锚 ≥2 开市日 ⇒ FAIL（1 个 ⇒ WARN）；
  ③ **分域水位只读输入**：加密/公告只读各自水位（不重算、不替各域判档），停更至少 WARN。
判定逻辑抽成**纯函数**（`anchor_day`/`fact_expect`/`derive_expect`/`assess_lag`/`assess_hours`），
`_self_test()` 在主路径**无条件执行**（不是 `--self-test` 旗标 —— 门禁跑本脚本时不带旗标，
带旗标的自检历史上从没被执行过，见 `质检\\自检覆盖.py` 的来由）。
"""
_KNOWN_FLAGS = ('--json', '--long-run-hours')   # CLI 参数白名单（2026-09-30 审计 P0-2）

import json
import os
import sys
import time
from datetime import date, datetime
from pathlib import Path

from _common import (V2, V2_GLOB, ADJ_DIR, STATE, duck, out,
                     scan_parquet_files, pullers_running, run_log)
#: 🔴 仓根走**单一来源**（DEF-20261026-38）：本文件原写 8 处 `Path(r"E:\A-data\…")` ——
#: 换盘/异机恢复时字面量会指到别处，而"读到别的树"是静默失败（历史上 E→D 迁库踩过两次）。
from 路径 import ROOT  # noqa: E402 —— `_common` 已把 scripts\v2 放进 sys.path

#: 长跑进程阈值（DEF-20261026-40）：> N 小时还在跑的计算进程 = 孤儿嫌疑，**只报不杀**。
#: 实测来由：2026-10-26 21:36 的进程表里 4 个 python.exe 全部启动于 2026-10-25 12:28:35
#: （`工作区\加密1m数据评估_20261025\_run1m.py` ×2 + `strategy backtest` ×2，累计 CPU 数万秒），
#: 已跑 >33 小时；而当时的健康检查只数「落地拉取进程」，**看不见它们** ——
#: 孤儿进程占 CPU/内存会把后续重活推向 85% 内存红线（AGENTS.md 硬约束 8），
#: 且会让"某次门禁红是不是并发写造成的"无法判断。
LONG_RUN_H = 6.0
#: 长跑扫描的进程名匹配（计算口径：python 系 + 引擎制品）；`tasklist` 之外不需要额外权限。
LONG_RUN_NAMES = ("python", "pythonw", "md_tools")
#: 🔴 2026-10-29 质检夜修（**误报机理**）：原口径只看进程名 ∈ {python,pythonw,md_tools}
#: ⇒ 把**与本项目无关**的常驻 python 也当成"孤儿计算进程"。实测：`pythonw -m hermes_cli.main
#: gateway run`（pid 28512，已跑 185.6h，非本仓）每天顶一条 WARN —— 真孤儿会被这条噪声淹掉
#: （"长期红训练人忽略告警"的入口）。口径改为：**命令行或 exe 必须指向本仓**。
#: ⚠️ 取不到命令行/exe 的进程仍计入 `errors`（不静默当作"没有孤儿"）。
_PROJ_MARKS = (str(ROOT).lower(), "a-data", "md_tools")

JUNK_DIRS = [
    ("T0 迁移临时库", ROOT / "工作区" / "架构迁移_20260917" / "_T0临时库"),
    ("试跑区 parquet_v2_test", ROOT / "parquet_v2_test"),
    ("实验区(架构审视)", ROOT / "工作区" / "架构审视_20260917" / "实验区"),
    ("溢写缓冲 _tmp", ROOT / "_tmp"),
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


def long_running_procs(min_hours: float = LONG_RUN_H) -> list:
    """列出运行时长 > `min_hours` 小时的 python/引擎进程（DEF-20261026-40；**只报不杀**）。

    口径与排除项（每一条都是"否则读数是假的"）：
      · 只看 `python*` / `md_tools*` 名字 —— 本仓的计算/回测/落地全走这两类；
      · **排除自己和自己的祖先链**：门禁/日更机械自己也是 python，算进去就是每轮恒 WARN；
      · 用 `create_time`（墙钟）而非 CPU 时间：孤儿进程的特征是"挂着不动"，CPU 可能很低；
      · `psutil` 不可用 / 取不到的进程 ⇒ **跳过并计数**（`errors`），不假装"没有孤儿"；
      · 返回值只做展示（pid / 名字 / 小时 / CPU 秒 / 命令行前 120 字）—— **不杀、不告警驱动动作**。
    """
    try:
        import psutil
    except Exception as e:                                          # noqa: BLE001
        return [{"error": f"psutil 不可用（{type(e).__name__}）"}]
    now = time.time()
    skip_pids = set()
    try:
        me = psutil.Process(os.getpid())
        skip_pids.add(me.pid)
        skip_pids.update(p.pid for p in me.parents())
    except Exception:                                               # noqa: BLE001
        skip_pids.add(os.getpid())
    hot, errs = [], 0
    for p in psutil.process_iter(["pid", "name", "create_time", "cmdline", "exe"]):
        try:
            if p.pid in skip_pids:
                continue
            nm = (p.info.get("name") or "").lower()
            if not any(k in nm for k in LONG_RUN_NAMES):
                continue
            # 🔴 2026-10-29：只算**本项目**的进程（命令行或 exe 指向本仓）——
            #    无关常驻 python（如 hermes 网关）不是本仓孤儿，计入就是每天一条假 WARN。
            _blob = (" ".join(p.info.get("cmdline") or []) + " "
                     + (p.info.get("exe") or "")).lower()
            if not any(m in _blob for m in _PROJ_MARKS):
                continue
            ct = p.info.get("create_time") or 0
            hours = (now - ct) / 3600.0 if ct else 0.0
            if hours < min_hours:
                continue
            try:
                cpu = p.cpu_times()
                cpu_s = round(cpu.user + cpu.system, 1)
            except Exception:                                       # noqa: BLE001
                cpu_s = None
            hot.append({"pid": p.pid, "name": p.info.get("name"),
                        "hours": round(hours, 1), "cpu_s": cpu_s,
                        "cmdline": (" ".join(p.info.get("cmdline") or []))[:120]})
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            errs += 1
            continue
        except Exception:                                           # noqa: BLE001
            errs += 1
            continue
    hot.sort(key=lambda x: -x["hours"])
    if errs:
        hot.append({"error": f"{errs} 个进程取不到信息（AccessDenied/消失）—— 读数可能少报"})
    return hot


#: 交易日历（SSE；日更脚本同源）—— 数据新鲜度按**交易日**判，不按日历天（2026-10-04 修）
#: 🔴 2026-10-18（L-01）：路径改走**正本常量**（原为硬编码 `E:\A-data\...`）——
#: 硬编码的后果不是"报错"而是「换盘后读不到日历 ⇒ 水位判据静默退化」；
#: 同族已修三处（lake 视图 / 池 rule_sql / 策略 fin_sql），这是第四次。
from 交易日历 import DEFAULT_PATH as CALENDAR  # noqa: E402

#: 🔴 **外部锚的节奏常量（DEF-20261026-36，2026-10-26）**
#:
#: 判据不能自指：如果"该到哪天"由数据自己算出来，那么上游一停，基准跟着停，判据恒绿。
#: 所以基准一律取**交易日历**（外部事实），再按各层自己的**更新节奏**换算成"今天该到哪天"：
#:   · 事实层 ingest 每天 **17:00** 跑（`.agents\docs\日更编排.md` §调度表）⇒
#:     `FACT_READY_HOUR`(20) 之后，**今天**这个开市日的数据必须已在事实层；20 点前不要求
#:     （当日还没拉，要求了就是跨整点假红）。
#:   · 业务层由 `derive` **次日 01:30** 建 ⇒ `DERIVE_READY_HOUR`(4) 之后才要求**上一**开市日
#:     的 biz；04 点前只要求再前一个（derive 可能还在跑 —— 02:10 的每日质检正好落在这个窗口）。
#:   · 加密入库是 **23:00 一次性**（老板 2026-10-20 令）⇒ 库里天然落后 ≤1 天 = 24h，
#:     容差取 **26h**，与 `质检\加密质检.py::LAG_LIMIT_FOLLOW_DAILY` 同值（两处口径不许各写一份）。
#: 三个时刻都留了余量：宁可"少报一小时"，也不要跨整点假红 —— 假红会训练人忽略告警。
FACT_READY_HOUR = 20
DERIVE_READY_HOUR = 4
CRYPTO_LAG_LIMIT_H = 26.0

#: 派生频率（`biz.import_log` 的 freq 取值）—— 判定用的固定集合
DERIVED_FREQS = ("5min", "15min", "30min", "1day")


def _open_days(path=None):
    """交易日历里的**开市日**（升序去重）；读不到 ⇒ `None`。

    `None` 的语义是"**没有外部锚**" —— 调用方必须显式降级并写明日历不可读，
    绝不许静默当成"没滞后"（那正是 DEF-20261026-36 的形态）。
    """
    try:
        import csv
        p = path or CALENDAR
        days = []
        with open(p, encoding="utf-8-sig", newline="") as fh:
            for r in csv.DictReader(fh):
                if r.get("is_open") == "1" and r.get("cal_date"):
                    s = r["cal_date"]
                    days.append(date(int(s[:4]), int(s[4:6]), int(s[6:8])))
        return sorted(set(days)) or None
    except Exception:                                    # noqa: BLE001 —— 不可读就返回 None
        return None


def _as_date(v):
    """把 `'YYYY-MM-DD'` / `'YYYYMMDD'` / `date` / `datetime` 统一成 `date`。

    判据里这三种口径**同时存在**（事实层 parquet 给 `datetime`、`biz.import_log` 给
    `'YYYY-MM-DD'`、`ann_master` 给 `'YYYYMMDD'`）—— 各写一份转换就是下一处漂移。
    """
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    try:
        if len(s) >= 8 and s[:8].isdigit():
            return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
        return date(int(s[:4]), int(s[5:7]), int(s[8:10]))
    except (ValueError, IndexError):
        return None


def anchor_day(days, today):
    """**外部锚** = 最后一个 ≤ `today` 的开市日（长假期间自动停在假期前最后一个开市日）。"""
    past = [d for d in days if d <= today]
    return max(past) if past else None


def prev_open(days, d):
    """`d` **之前**的最后一个开市日（不含 `d`）。"""
    if d is None:
        return None
    prev = [x for x in days if x < d]
    return max(prev) if prev else None


def td_lag(days, latest, expect):
    """`latest` 落后 `expect` 几个**开市日**（= 开市日落在 `(latest, expect]` 的个数）。

    `latest >= expect`（数据超前/正好）⇒ 0。
    """
    if latest is None or expect is None:
        return 0
    return sum(1 for x in days if latest < x <= expect)


def fact_expect(days, now):
    """事实层"今天该到哪天"：过了 `FACT_READY_HOUR` ⇒ 锚；否则锚的前一个开市日。"""
    a = anchor_day(days, now.date())
    if a is None:
        return None
    return a if now.hour >= FACT_READY_HOUR else prev_open(days, a)


def derive_expect(days, now):
    """biz 层"今天该到哪天"：`derive` 次日 01:30 建库 ⇒ 过了 `DERIVE_READY_HOUR` 才要求上一开市日。"""
    a = anchor_day(days, now.date())
    p1 = prev_open(days, a)
    if p1 is None:
        return None
    return p1 if now.hour >= DERIVE_READY_HOUR else prev_open(days, p1)


def assess_lag(label, latest, expect, days, warn_at=1, fail_at=2):
    """某层"最新日 vs 外部锚换算出的应到日" ⇒ `{verdict, line, msg}`（**纯函数**）。

    口径：落后 0 个开市日 = OK；1 个 = WARN（差一天的常见形态：当日还没拉/derive 未跑完）；
    ≥2 个 = FAIL（连续两个开市日没前进 = 真停更，不是节奏差）。
    """
    if latest is None or expect is None or days is None:
        return {"verdict": "SKIP", "line": "无数据/无日历 ⇒ 未判（不当通过）", "msg": None}
    lag = td_lag(days, latest, expect)
    line = f"{latest}（应至 {expect}，落后 {lag} 个开市日）"
    if lag >= fail_at:
        return {"verdict": "FAIL", "line": line,
                "msg": f"{label} 落后外部锚 {lag} 个开市日（最新 {latest}，应至 {expect}）"}
    if lag >= warn_at:
        return {"verdict": "WARN", "line": line,
                "msg": f"{label} 落后外部锚 {lag} 个开市日（最新 {latest}，应至 {expect}）"}
    return {"verdict": "OK", "line": line, "msg": None}


def assess_hours(label, latest, now, limit_h):
    """小时口径的水位判据（加密这类 7×24、无交易日历概念的域；**纯函数**）。"""
    if latest is None:
        return {"verdict": "SKIP", "line": "无数据 ⇒ 未判", "msg": None}
    h = (now - latest).total_seconds() / 3600.0
    line = f"{latest}（落后 {h:.1f}h，容差 {limit_h:.0f}h）"
    if h > limit_h:
        return {"verdict": "WARN", "line": line,
                "msg": f"{label} 落后 {h:.1f}h > 容差 {limit_h:.0f}h（最新 {latest} UTC）"}
    return {"verdict": "OK", "line": line, "msg": None}


def _self_test(verbose: bool = False):
    """判据自证（**纯函数喂合成日历/水位**，不碰库；返回失败清单，空 = 全过）。

    为什么在主路径无条件执行（而不是 `--self-test` 旗标）：门禁跑本脚本时不带旗标，
    而"带旗标却从没人跑"正是 `质检\自检覆盖.py` 记录过的复发 4 次的病。
    成本 = 十几次列表运算，毫秒级。`verbose=True` 逐例打印（人工取证/排查用，主路径不带）。
    """
    fails = []
    total = [0]

    def chk(name, ok, detail=""):
        total[0] += 1
        if verbose:
            print(("  ✓ " if ok else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        if not ok:
            fails.append(f"{name}   [实际] {detail}")

    # 合成日历：2026-10-19(一) ~ 10-23(五) + 10-26(一) + 10-27(二)
    days = [date(2026, 10, d) for d in (19, 20, 21, 22, 23, 26, 27)]

    # ① 外部锚：周日看上周五；开市日看当天
    chk("① 外部锚 = 最后一个 ≤today 的开市日",
        anchor_day(days, date(2026, 10, 25)) == date(2026, 10, 23)
        and anchor_day(days, date(2026, 10, 26)) == date(2026, 10, 26),
        (anchor_day(days, date(2026, 10, 25)), anchor_day(days, date(2026, 10, 26))))

    # ② 健康：20 点后事实层=锚 ⇒ OK
    r = assess_lag("事实层", date(2026, 10, 26), fact_expect(days, datetime(2026, 10, 26, 21, 0)), days)
    chk("② 20 点后事实层=当日 ⇒ OK（不误伤）", r["verdict"] == "OK", r)

    # ③ 🔴 负例：事实层**停更一天**（20 点后仍是上一开市日）⇒ 必须非健康
    r = assess_lag("事实层", date(2026, 10, 23), fact_expect(days, datetime(2026, 10, 26, 21, 0)), days)
    chk("③ 事实层停更一天 ⇒ WARN（HEALTHY 必须变非健康）", r["verdict"] == "WARN", r)

    # ④ 停更两天 ⇒ FAIL
    r = assess_lag("事实层", date(2026, 10, 23), fact_expect(days, datetime(2026, 10, 27, 21, 0)), days)
    chk("④ 事实层停更两天 ⇒ FAIL", r["verdict"] == "FAIL", r)

    # ⑤ 盘中不误伤：10 点看 10-26，事实层到 10-23（当日还没拉）⇒ OK
    r = assess_lag("事实层", date(2026, 10, 23), fact_expect(days, datetime(2026, 10, 26, 10, 0)), days)
    chk("⑤ 盘中（当日未拉）⇒ OK（跨整点不假红）", r["verdict"] == "OK", r)

    # ⑥ 🔴 自指负例：biz 的 `1min` 行与 派生频率**一起冻结**在 10-22（两个开市日没动）
    #    —— 旧口径 `lag = [f for f in 派生 if dmax[f] < one]` 恒为 [] ⇒ 绿；
    #    新口径以外部锚为准 ⇒ 落后 2 个开市日 ⇒ FAIL
    r = assess_lag("biz", date(2026, 10, 22), derive_expect(days, datetime(2026, 10, 27, 21, 0)), days)
    chk("⑥ 派生自指负例（1min 与派生一起冻结两个开市日）⇒ FAIL", r["verdict"] == "FAIL", r)

    # ⑦ 派生正常节奏不误伤：10-26 21 点，biz 到 10-23（derive 次日 01:30 才建）⇒ OK
    r = assess_lag("biz", date(2026, 10, 23), derive_expect(days, datetime(2026, 10, 26, 21, 0)), days)
    chk("⑦ biz 按节奏落后一天 ⇒ OK（不误伤）", r["verdict"] == "OK", r)

    # ⑧ 02:10（derive 可能仍在跑）⇒ 期望日放宽到再前一个开市日
    chk("⑧ 04 点前 derive 期望日再退一个开市日",
        derive_expect(days, datetime(2026, 10, 27, 2, 10)) == date(2026, 10, 23)
        and derive_expect(days, datetime(2026, 10, 27, 21, 0)) == date(2026, 10, 26),
        (derive_expect(days, datetime(2026, 10, 27, 2, 10)),
         derive_expect(days, datetime(2026, 10, 27, 21, 0))))

    # ⑨ 加密夹具：落后 32h（2026-10-26 审计实测值）⇒ WARN；20h（正常节奏）⇒ OK
    now = datetime(2026, 10, 26, 15, 0)
    r32 = assess_hours("加密", datetime(2026, 10, 25, 7, 0), now, CRYPTO_LAG_LIMIT_H)
    r20 = assess_hours("加密", datetime(2026, 10, 25, 19, 0), now, CRYPTO_LAG_LIMIT_H)
    chk("⑨ 加密落后 32h ⇒ WARN（审计现状夹具）", r32["verdict"] == "WARN", r32)
    chk("⑨b 加密落后 20h ⇒ OK（23:00 入库节奏内，不误伤）", r20["verdict"] == "OK", r20)

    # ⑩ 长假不误伤：10-03（长假）锚停在 09-30，数据到 09-30 ⇒ OK
    _hd = [date(2026, 9, 29), date(2026, 9, 30), date(2026, 10, 8)]
    r = assess_lag("事实层", date(2026, 9, 30),
                   fact_expect(_hd, datetime(2026, 10, 3, 21, 0)), _hd)
    chk("⑩ 长假期间 ⇒ OK（锚自动停在假期前）", r["verdict"] == "OK", r)

    # ⑪ 日历不可读 ⇒ `_open_days` 必须给 None（不许静默当"没滞后"）
    chk("⑪ 日历不可读 ⇒ None（fail-closed，不当绿）", _open_days("Z:/不存在/交易日历.csv") is None)
    chk("⑪b 无外部锚时 assess_lag 判 SKIP 而不是 OK",
        assess_lag("x", date(2026, 10, 23), None, None)["verdict"] == "SKIP")

    # ⑫ 日期口径归一：三种写法同一结果
    chk("⑫ `_as_date` 认 YYYY-MM-DD / YYYYMMDD / datetime",
        _as_date("2026-10-26") == _as_date("20261026")
        == _as_date(datetime(2026, 10, 26, 15, 0)) == date(2026, 10, 26),
        (_as_date("2026-10-26"), _as_date("20261026")))
    if verbose:
        print(f"【健康检查 判据自证】{total[0]} 例，失败 {len(fails)} 例")
    return fails


def main():
    t0 = time.time()
    report = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "checks": {}, "warns": [], "fails": []}

    # `--long-run-hours N`（DEF-20261026-40 的可证伪入口）：判据的**回归**就是把它调小到
    # 1 分钟再跑一次 —— 那么"刚起来的 python"也会被列出来 ⇒ 证明这条判据真的在看进程表。
    a_long_h = LONG_RUN_H
    for _i, _x in enumerate(sys.argv[1:]):
        if _x == "--long-run-hours" and _i + 2 <= len(sys.argv[1:]):
            try:
                a_long_h = float(sys.argv[1:][_i + 1])
            except (ValueError, IndexError):
                print("bad_args: --long-run-hours 需要数字", file=sys.stderr)
                return 2

    # --- 0 判据自证（无条件执行；见 `_self_test` 的说明）---
    _st = _self_test()
    report["checks"]["判据自证"] = "全过" if not _st else f"{len(_st)} 例失败"
    report["fails"].extend(f"判据自证失败：{m}" for m in _st)

    now = datetime.now()
    days = _open_days()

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

    # --- 2 数据新鲜度（**外部锚 = 交易日历**；DEF-20261026-36）---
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

    # 🔴 **外部锚**（2026-10-26，DEF-20261026-36）：基准必须是**日历**，不能是数据自己。
    # 历史（2026-10-04）已修过一次"按日历天判 ⇒ 长假假红"，但那次只换了**日历天→交易日**，
    # 基准仍是"事实层自己最新日"⇒ 上游一停，基准跟着停（自指）。现在锚显式算出来、写进报告，
    # 后面的事实层/派生层/公告水位**全部用它**（一处口径，不许各写一份）。
    anchor = anchor_day(days, now.date()) if days else None
    fexp = fact_expect(days, now) if days else None
    dex = derive_expect(days, now) if days else None
    report["checks"]["交易日锚"] = (
        f"{anchor}（今天 {now.date()}；应到 事实层 {fexp} / biz {dex}）"
        if anchor else "日历不可读 ⇒ 水位判据退回日历天口径（不当绿）")

    if last_data:
        d = _as_date(last_data)
        age = (now.date() - d).days if d else -1
        if days and d:
            # 0 个开市日 = 跟得上（长假期间恒为 0）；1 个 = 当日还没拉/derive 未跑完 ⇒ WARN；
            # >=2 个 = 连续两个开市日没前进 ⇒ FAIL（真停更，不是节奏差）。
            r = assess_lag("事实层 1min", d, fexp, days)
            report["checks"]["数据滞留"] = f"{r['line']} / {age} 日历天"
            if r["verdict"] == "FAIL":
                report["fails"].append(r["msg"])
            elif r["verdict"] == "WARN":
                report["warns"].append(r["msg"])
        else:
            # 日历不可读 ⇒ 退回日历天口径，并**写明这不是外部锚判据**（降级可见，不静默）
            report["checks"]["数据滞留"] = f"{age} 日历天（日历不可读，按日历天判）"
            if age >= 4:
                report["warns"].append(
                    f"数据滞留 {age} 天(最新 {last_data})；交易日历不可读，按日历天判")

    # --- 2b 交易日历水平线（2026-10-05 全项目 review ASHARE-PIPE-01）---
    # 日历停在 20261231 且全仓无写方 ⇒ 到期后四个日更脚本 missing=[] 静默 rc=0；
    # 而上面 fact_expect / derive_expect 的期望日**同取自该 CSV**（lag 恒 0）⇒ 三处守门全绿。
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
        _rs = (ROOT / "scripts" / "md_tools" / "src" / "backup.rs").read_text(encoding="utf-8")
        _keys = set()
        for _m in __import__("re").finditer(r'\("(\w+)",\s*"(ducklake\w*)"\)', _rs):
            _keys.add((_m.group(1), _m.group(2)))
        # 🔴 XD-01（2026-10-11 全项目深度review，high）：**main.rs::LAKES（Rust 引擎的
        # 挂载注册表）也要逐键核对** —— 修复前本判据只对 backup.rs::LAKE_DIRS，
        # main.rs 缺键（md_tools 挂载即失败）无机验判据，冻结清单 §1.B 形同虚设。
        _mainrs = (ROOT / "scripts" / "md_tools" / "src" / "main.rs").read_text(encoding="utf-8")
        _l0 = _mainrs.find("const LAKES")
        _lake_region = _mainrs[_l0:_mainrs.find("];", _l0)] if _l0 >= 0 else ""
        _mkeys = set(__import__("re").findall(r'key:\s*"(\w+)"', _lake_region))
        _drift = []
        # 目录名约定的**单一来源** = `路径.py::lake_dir()`（2026-10-28 P4 加密换库时改的：
        # `crypto` → `ducklake_crypto_v2`；硬编码 `ducklake_<key>` 的旧写法会把**健康态**判成漂移）
        from 路径 import lake_dir as _lake_dir
        for _k, _v in _LAKES.items():
            _dir = _v.catalog.parent.name
            _want = _lake_dir(_k).name
            if _dir != _want:
                _drift.append(f"lakedb.{_k} 目录 {_dir} ≠ 约定 {_want}（来源 路径.py::lake_dir）")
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
        for _p in (ROOT / "scripts" / "v2").rglob("*.py"):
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

    # --- 3c 分域水位（**只读输入**；DEF-20261026-36）---
    # 为什么加：2026-10-26 同一时段 crypto 落后 39h、公告账本 `partial`，本判据报
    # `HEALTHY / fails=[] / warns=[]` —— 它当时只看得见 A 股 1min 链，其他域**根本不在视野里**。
    # 口径（刻意窄，避免把本判据变成"第二个门禁"）：
    #   · **只读各域自己的水位**（不重算、不逐标的、不替各域判档）；判定权仍在
    #     `加密质检`（C1~C11）/`公告质检`（A1~A7）；
    #   · 目的只有一个：**跨域停更不许再被一句 `HEALTHY` 洗干净** ⇒ 这里最多到 WARN；
    #   · 读不到就当 WARN（"看不见"不等于"没问题"）。
    try:
        import datetime as _dt
        con = duck()
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
            from lakedb import lake_attach as _lake_attach

            # ── 加密：7×24 无交易日历 ⇒ 小时口径；入库 23:00 一次（老板 2026-10-20 令）──
            try:
                _lake_attach(con, "crypto", ro=True, use=False)
                _now_utc = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
                # 45 天下限只为**走 zonemap 剪枝**（实测 3.9s → 1.0s）；超 45 天没动 = 早就该红
                _floor = (_now_utc - _dt.timedelta(days=45)).strftime("%Y-%m-%d")
                _cmax = con.execute(
                    "SELECT max(ts) FROM crypto.kline WHERE freq='1m' AND ts >= CAST(? AS TIMESTAMP)",
                    [_floor]).fetchone()[0]
                _rc = assess_hours("加密 kline 1m", _cmax, _now_utc, CRYPTO_LAG_LIMIT_H)
                report["checks"]["加密水位(1m,UTC)"] = _rc["line"]
                if _rc["msg"]:
                    report["warns"].append(
                        _rc["msg"] + "（分档见 加密质检 C1~C11；本处只保证跨域停更可见）")
            except Exception as _e:                     # noqa: BLE001
                report["checks"]["加密水位(1m,UTC)"] = f"不可读({type(_e).__name__})"
                report["warns"].append(
                    f"加密水位不可读（≠ 没问题）：{type(_e).__name__}: {str(_e)[:80]}")

            # ── 公告：与 ingest 同节奏（17:00 ⑧c）⇒ 复用事实层那根外部锚 ──
            try:
                _lake_attach(con, "ann", ro=True, use=False)
                _amax = con.execute("SELECT max(ann_date) FROM ann.ann_master").fetchone()[0]
                _ra = assess_lag("公告 ann_master", _as_date(_amax), fexp, days)
                report["checks"]["公告水位"] = _ra["line"]
                if _ra["msg"]:
                    report["warns"].append(_ra["msg"])
                # 已结算日（严格早于今天）的账本状态 —— **行数类**缺陷水位看不出来
                # （2026-10-26 实测 A5：源声明 873 / 入库 858），这里只把它**变可见**。
                _row = con.execute(
                    "SELECT ann_date, status, note FROM ann.ann_import_log "
                    "WHERE ann_date < ? ORDER BY ann_date DESC LIMIT 1",
                    [now.strftime("%Y%m%d")]).fetchone()
                if _row:
                    report["checks"]["公告账本(已结算)"] = f"{_row[0]} {_row[1]}"
                    if str(_row[1]) != "ok":
                        report["warns"].append(
                            f"公告账本 {_row[0]} status={_row[1]}（{str(_row[2] or '')[:60]}）"
                            f"—— 行数类判据归 公告质检 A5，本处只保证它可见")
            except Exception as _e:                     # noqa: BLE001
                report["checks"]["公告水位"] = f"不可读({type(_e).__name__})"
                report["warns"].append(
                    f"公告水位不可读（≠ 没问题）：{type(_e).__name__}: {str(_e)[:80]}")
        finally:
            con.close()
    except Exception as _e:                         # noqa: BLE001
        report["warns"].append(f"分域水位检查未执行：{type(_e).__name__}: {_e}")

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
    # --- 4b 长跑进程（DEF-20261026-40）---
    # 为什么放在"落地拉取进程"后面：那两个数回答的是不同问题 ——
    #   「落地拉取进程」= 有没有重复拉取（数据侧）；「长跑进程」= 有没有**孤儿计算进程**（资源侧）。
    # 实测缺口：2026-10-26 4 个 python 已跑 >33 小时，而旧判据只看前者 ⇒ 完全看不见。
    # 只报不杀：杀进程要人判（可能是正在跑的回测），本判据只让它**可见**。
    _lh = float(os.environ.get("ADATA_HEALTH_LONG_RUN_H") or a_long_h)
    try:
        hot = long_running_procs(_lh)
    except Exception as e:                                          # noqa: BLE001
        hot = [{"error": f"长跑扫描失败（{type(e).__name__}: {e}）"}]
    _bad = [x for x in hot if "error" not in x]
    report["checks"][f"长跑进程(>{_lh:g}h)"] = (
        f"{len(_bad)} 个" + (f"（最久 {_bad[0]['hours']}h）" if _bad else ""))
    for _x in hot:
        if "error" in _x:
            report["warns"].append(f"长跑进程扫描不完整：{_x['error']}")
    if _bad:
        report["warns"].append(
            f"有 {len(_bad)} 个计算进程已运行 >{_lh:g} 小时（孤儿嫌疑，**只报不杀**）："
            + "；".join(f"pid {x['pid']} {x['hours']}h cpu={x['cpu_s']}s {x['cmdline'][:60]}"
                       for x in _bad[:4])
            + ("…" if len(_bad) > 4 else "")
            + "（处置：确认是不是正在跑的回测/评估；不要的直接 kill，占着内存会把后续重活推向 85% 红线）")
    # ⚠️ 2026-10-26（同轮修）：原判据 `fac_max < str(last_data)[:10]` 拿 `'20261026'`
    # （`YYYYMMDD`）跟 `'2026-10-26'`（`YYYY-MM-DD`）**比字符串** ⇒ 第 5 个字符 `'1'`(0x31)
    # 永远大于 `'-'`(0x2d) ⇒ 这条"因子落后"**从未触发过**（格式不一致造成的恒绿）。
    # 现口径：两边都归成 `date`，基准仍用外部锚 `fexp`（不跟事实层自己比）。
    _fd = _as_date(fac_max)
    if pullers == 0 and _fd and days:
        _rf = assess_lag("复权因子", _fd, fexp, days)
        if _rf["verdict"] in ("WARN", "FAIL"):
            report["warns"].append(_rf["msg"] + "（跑 落地\\复权因子xdxr.py）")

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
    biz = ROOT / "ducklake"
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
                f"{f}:{dmax.get(f) or '缺'}" for f in DERIVED_FREQS)
            miss = [f for f in DERIVED_FREQS if not dmax.get(f)]
            lag = [f for f in DERIVED_FREQS
                   if one and dmax.get(f) and str(dmax[f]) < str(one)]
            if miss:
                report["warns"].append(f"派生表未建成:{miss}")
            if lag:
                report["warns"].append(f"派生表落后 1min:{lag}(跑 派生频率落地.py 补齐)")
            # 🔴 **外部锚判据（DEF-20261026-36）** —— 旧口径只把派生跟**同表的 `1min` 行**比
            # （`dmax[f] < one`）：build-biz 与 `派生频率落地` 一起停摆时两个数**一起冻结**
            # ⇒ `lag=[]` 恒绿。实测 2026-10-26 20:58 就是这样：派生停在 10-23，判据全绿。
            # 现口径：取 5 档里**最弱**的一档，与 `derive_expect`（日历换算出该到哪天）比。
            _vals = {f: _as_date(dmax.get(f)) for f in ("1min",) + DERIVED_FREQS if dmax.get(f)}
            if _vals:
                _worst = min(_vals, key=lambda k: _vals[k])
                _rb = assess_lag("biz 层", _vals[_worst], dex, days)
                report["checks"]["biz水位(vs 交易日锚)"] = f"{_worst}:{_vals[_worst]}；{_rb['line']}"
                if _rb["verdict"] == "FAIL":
                    report["fails"].append(_rb["msg"] + f"（最弱档 {_worst}；derive 次日 01:30 建库）")
                elif _rb["verdict"] == "WARN":
                    report["warns"].append(_rb["msg"] + f"（最弱档 {_worst}；derive 次日 01:30 建库）")
        except Exception as e:
            report["checks"]["派生最新日"] = f"无法读取(库占用? {str(e)[:40]})"
            # 读不到 = 看不见 ⇒ 至少 WARN（"看不见"不等于"没问题"）
            report["warns"].append(f"派生层水位不可读（≠ 没问题）：{type(e).__name__}: {str(e)[:80]}")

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
    # 🔴 2026-10-26（DEF-20261026-36 同轮）：**结论行必须是门禁认的形态**。
    # `门禁.py::scan_verdict` 只在**尾部 12 行**里找 `(总体|结论|verdict|==>)…WARN`；
    # 修复前本脚本的人读尾部只有 `WARN: xxx` 这种**行首**标记 ⇒ 门禁「判读」列永远空，
    # 于是 status=WARN 的域在门禁表里长得跟 HEALTHY 一模一样（假绿的第二层）。
    out(f"==> v2 健康检查 {status}")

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
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=('--long-run-hours',), command='健康检查',
                allow_positional=False)
    raise SystemExit(run_log(main))
