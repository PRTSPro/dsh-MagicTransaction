#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""数据水位 —— 九域「数据更新到哪了」的直接判据（不是代理指标）。

## 为什么需要它

老板 2026-11-12 原话：「这实际上是数据更新的问题」「所有的数据都更新得正常呀！」。
既有判据大多是**间接**的：看计划任务跑没跑、看台账 rc、看文件在不在。
这些都能全绿而数据其实停在更早的一天（2026-11-02 就发生过：A 股分钟数据一天没进库，
而机械层台账只显示「0 失败」）。本判据改为**直接查库**：

    实测水位 = 该域**唯一真相表**里时间列的最大值（不是「跑没跑过」、不是「文件在不在」）
    应有水位 = 按该域**自己的更新节奏与法定/约定截止**算出的、此刻本应到的那一天
    落后     = 二者相差多少个记账单位（交易日 / 日历日 / UTC 日 / 报告期）
    判定     = 落后 0 ⇒ PASS；> 0 ⇒ FAIL（rc=1），并在 `failed` 里点名该域

## 九域与来源（每条都写清「查哪张表哪一列」——换表就是换判据，必须改这里）

| 域 | 实测水位来源 | 记录单位 | 应有水位口径 |
|:--|:--|:--|:--|
| biz | `biz.day_adj.max(trade_date)` | 交易日 | 最近一个**已完成**的交易日（19:30 前算前一交易日） |
| crypto | `crypto.kline.max(ts)` 取 UTC 日 | UTC 日 | 最近一次 08:15 批处理覆盖到的 UTC 昨天 |
| ann | `ann.ann_master.max(ann_date)` | 交易日 | 同 biz（公告当日即入库，实测常**超前**于应有水位） |
| rep | `rep.rep_master.max(pub_date)` | 日历日 | 最近一次 22:40 研究任务已跑完的那一天 |
| fut | `fut.fut_kline.max(trading_day)` | 交易日 | 同 biz（夜盘归下一交易日 ⇒ 实测常超前一天） |
| idx | `idx.idx_day.max(trade_date)` | 交易日 | 同 biz |
| etf | `fact/etf/etf_day/<年>.parquet` 的 `max(trade_date)` | 交易日 | 同 biz |
| pools | `pool.pool_members` 逐池 `max(valid_to)` 的**有限末端最小值** | 日历日 | 今天（覆盖末端不得早于今天） |
| fin | `fin.src_gpcw.max(period)`（**活路径**） | 报告期 | 最近一个「法定披露截止 + 宽限 10 天」已过的报告期 |

🔴 **fin 为什么不看 `fin.tsh_income`**：`tsh_*` 是 tushare 时代的历史表（token 已死，
`end_date` 停在 `20260630`），而现在的免费源链路落在 `src_gpcw` / `ind_calc`
（2026-11-12 实测 `src_gpcw.period` 已到 `20260930`）。拿 `tsh_*` 当水位 = **判据读错路径**
（正是「判据用代理指标」那一类病，见 DEF-20261112-…）。故本判据只认活路径。
⚠️ `src_gpcw` 的 `20260930` 当期只有 **4 行**（上一期 `20260630` 有 5,568 行）——
水位到 ≠ 覆盖满：此时判 `WARN`（提示源侧刚开闸），不判 FAIL（水位判据只管"到没到那期"；
覆盖是否够由 C14/C16 一族负责）。阈值 = 上一期的 10%。

## 可证伪（这是本判据的验收方式）

    # ① 基线：绿
    %PY% scripts\\v2\\质检\\数据水位.py --only biz
    # ② 造假：把 biz 水位按“落后一个交易日”压旧 ⇒ 必须 rc=1 且点名 biz
    %PY% scripts\\v2\\质检\\数据水位.py --only biz --stub biz=2026-11-10
    # ③ 恢复：去掉 --stub ⇒ 必须 rc=0
    %PY% scripts\\v2\\质检\\数据水位.py --only biz

`--stub 域=YYYY-MM-DD` **只能把实测水位改旧**（取 min）；给一个比实测更新的日期
⇒ 直接 bad_args rc=2（**不许拿它把红刷成绿**）。

## 自检

`--self-test` 纯构造、不连库、秒级：A 股 19:30 前后 / 周末、crypto 08:15 前后、
rep 23:30 前后、fin 四个报告期截止、交易日落后计数、stub 单调性（新日期必须被拒）、
判定阈值。任一例不过 ⇒ 本脚本 rc=1（判据自己失效不许静默）。

## 退出码

0 = 九域全部 PASS/WARN ｜ 1 = 有域 FAIL 或自检不过 ｜ 2 = bad_args
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))       # scripts\v2
from 路径 import ROOT, FACT_ROOT                                      # noqa: E402
from lakedb import lake_attach                                        # noqa: E402
from _cli import emit_envelope                                        # noqa: E402  envelope 唯一共享实现
from 宽度 import ljust as _wljust, rjust as _wrjust                    # noqa: E402  中文列按显示宽度补位（DEF-20261110-78）

COMMAND = "数据水位"

#: 判据覆盖的九域（顺序即输出顺序）
DOMAINS = ("biz", "crypto", "ann", "rep", "fut", "idx", "etf", "pools", "fin")

#: A 股族「当日已入库」的时刻线：17:00 ingest + 150 分钟宽限
ASHARE_CUTOFF = _dt.time(19, 30)
#: 研究族：22:40 任务 + 50 分钟宽限
REP_CUTOFF = _dt.time(23, 30)
#: 加密批处理：08:15 起跑，给 180 分钟跑完
CRYPTO_CUTOFF = _dt.time(11, 15)
#: 财务：法定截止后再宽限 10 天（避免截止当天判红）
FIN_GRACE_DAYS = 10
#: 财务当期行数 < 上一期 × 该比例 ⇒ WARN（水位到了但源侧只开了个口）
FIN_COVERAGE_WARN_RATIO = 0.10

#: 域 → 记录单位（人读与 JSON 共用）
UNIT = {
    "biz": "交易日", "crypto": "UTC日", "ann": "交易日", "rep": "日历日",
    "fut": "交易日", "idx": "交易日", "etf": "交易日", "pools": "日历日",
    "fin": "报告期",
}

#: 域 → 实测水位来源（写进输出，省得读的人再猜）
SOURCE = {
    "biz": "biz.day_adj.max(trade_date)",
    "crypto": "crypto.kline.max(ts) → UTC 日",
    "ann": "ann.ann_master.max(ann_date)",
    "rep": "rep.rep_master.max(pub_date)",
    "fut": "fut.fut_kline.max(trading_day)",
    "idx": "idx.idx_day.max(trade_date)",
    "etf": "fact/etf/etf_day/<年>.parquet.max(trade_date)",
    "pools": "pool.pool_members 逐池 max(valid_to) 的有限末端最小值",
    "fin": "fin.src_gpcw.max(period)（活路径）",
}


# ────────────────────────────── 纯函数（自检直接钉） ──────────────────────────────
def parse_date(x) -> _dt.date:
    """把 DATE / datetime / 'YYYY-MM-DD' / 'YYYYMMDD' / 'YYYYMMDD.0' 统一成 date。"""
    if isinstance(x, _dt.datetime):
        return x.date()
    if isinstance(x, _dt.date):
        return x
    s = str(x).strip()
    if s.endswith(".0"):
        s = s[:-2]
    digits = s.replace("-", "").replace("/", "")
    if len(digits) < 8:
        raise ValueError(f"无法识别的日期：{x!r}")
    return _dt.date(int(digits[0:4]), int(digits[4:6]), int(digits[6:8]))


def prev_open_day(today: _dt.date, open_days: set[str]) -> _dt.date:
    """今天之前最近的一个开市日（今天不是开市日也照样从"之前"找）。"""
    d = today - _dt.timedelta(days=1)
    for _ in range(400):
        if d.strftime("%Y-%m-%d") in open_days:
            return d
        d -= _dt.timedelta(days=1)
    raise ValueError("交易日历里找不到今天之前 400 天内的开市日（日历过期？）")


def expected_ashare(today: _dt.date, now_t: _dt.time, open_days: set[str]) -> _dt.date:
    """A 股族应有水位 = 最近一个**已完成**的交易日。

    当且仅当「今天是开市日 且 已过 19:30」⇒ 今天；否则 ⇒ 今天之前最近的开市日。
    """
    if today.strftime("%Y-%m-%d") in open_days and now_t >= ASHARE_CUTOFF:
        return today
    return prev_open_day(today, open_days)


def expected_crypto(today: _dt.date, now_t: _dt.time) -> _dt.date:
    """加密应有水位（UTC 日）。

    批次 08:15（= 00:15 UTC）覆盖到「UTC 昨天」。今天这一轮若还没跑完（< 11:15），
    最近一轮是昨天 08:15 ⇒ 只能是 UTC 前天。
    """
    anchor = today if now_t >= CRYPTO_CUTOFF else today - _dt.timedelta(days=1)
    return anchor - _dt.timedelta(days=1)


def expected_rep(today: _dt.date, now_t: _dt.time) -> _dt.date:
    """研报应有水位 = 最近一次 22:40 任务已跑完的那一天（含 50 分钟宽限）。"""
    return today if now_t >= REP_CUTOFF else today - _dt.timedelta(days=1)


#: 报告期 → (法定披露截止的月, 日)；年报截止落在**次年**
_PERIOD_DEADLINE = {(3, 31): (4, 30), (6, 30): (8, 31), (9, 30): (10, 31), (12, 31): (4, 30)}


def expected_fin_period(today: _dt.date, grace_days: int = FIN_GRACE_DAYS) -> _dt.date:
    """财务应有报告期 = 最近一个「法定披露截止 + 宽限」已过的报告期。"""
    passed: list[_dt.date] = []
    for year in range(today.year - 2, today.year + 1):
        for (m, d), (dm, dd) in _PERIOD_DEADLINE.items():
            period = _dt.date(year, m, d)
            deadline = _dt.date(year + 1, dm, dd) if (m, d) == (12, 31) else _dt.date(year, dm, dd)
            if deadline + _dt.timedelta(days=grace_days) <= today:
                passed.append(period)
    if not passed:
        raise ValueError("找不到已过披露截止的报告期（today 太早？）")
    return max(passed)


def trading_lag(measured: _dt.date, expected: _dt.date, open_days: set[str]) -> int:
    """相差多少个**开市日**（measured 之后的、到 expected 为止的开市日个数）。"""
    if measured >= expected:
        return 0
    n, d = 0, measured + _dt.timedelta(days=1)
    while d <= expected:
        if d.strftime("%Y-%m-%d") in open_days:
            n += 1
        d += _dt.timedelta(days=1)
    return n


def calendar_lag(measured: _dt.date, expected: _dt.date) -> int:
    return max(0, (expected - measured).days)


def verdict_of(lag: int) -> str:
    return "PASS" if lag <= 0 else "FAIL"


class _StubNotAllowed(ValueError):
    """--stub 给了一个比实测更新（或无法比较）的日期 ⇒ bad_args，不是数据落后。"""


def apply_stub(domain: str, measured: _dt.date | None, stub: _dt.date | None) -> _dt.date | None:
    """stub 只能把水位改**旧**（取 min）；比实测新 ⇒ 抛错（fail-closed，不许刷绿）。"""
    if stub is None or measured is None:
        return measured
    if stub > measured:
        raise _StubNotAllowed(
            f"--stub {domain}={stub} 比实测 {measured} 更新 —— stub 只能制造红、不能制造绿")
    return stub


def load_open_days() -> set[str]:
    """读仓内交易日历（`交易日历.read_calendar`），返回 'YYYY-MM-DD' 集合。"""
    sys.path.insert(0, str(ROOT / "scripts" / "v2"))
    import 交易日历 as cal_mod  # noqa: PLC0415

    cal = cal_mod.read_calendar()
    # 日历给的是 'YYYYMMDD'；本脚本内部统一用 'YYYY-MM-DD'（自检也按这个口径钉）
    return {f"{s[:4]}-{s[4:6]}-{s[6:8]}" for s in cal_mod.open_days(cal)}


# ────────────────────────────── 实测（每域一条，写清来源） ──────────────────────────────
class _Conns:
    """按需 attach 的 duckdb 连接（每域一个 key；pools 的别名是 `pool`）。"""

    def __init__(self) -> None:
        import duckdb  # noqa: PLC0415

        self.con = duckdb.connect()
        try:
            self.con.execute("SET enable_progress_bar=false")
            self.con.execute("SET memory_limit='2GB'")
            self.con.execute("SET temp_directory='" + (ROOT / "_state" / "tmp").as_posix() + "'")
            self.con.execute("SET threads=2")
        except Exception:  # noqa: BLE001
            pass
        self.attached: set[str] = set()

    def use(self, key: str) -> None:
        if key not in self.attached:
            lake_attach(self.con, key, ro=True, use=False)
            self.attached.add(key)


def measure(domain: str, conns: _Conns, today: _dt.date) -> tuple[_dt.date, dict]:
    """→ (实测水位 date, 附注 dict)。任何异常由调用方转成该域 FAIL（fail-closed）。"""
    extra: dict = {}
    if domain == "biz":
        conns.use("biz")
        x = conns.con.execute("select max(trade_date) from biz.day_adj").fetchone()[0]
        return parse_date(x), extra
    if domain == "crypto":
        conns.use("crypto")
        x = conns.con.execute("select max(ts) from crypto.kline").fetchone()[0]
        return parse_date(x), extra
    if domain == "ann":
        conns.use("ann")
        x = conns.con.execute("select max(ann_date) from ann.ann_master").fetchone()[0]
        return parse_date(x), extra
    if domain == "rep":
        conns.use("rep")
        x = conns.con.execute("select max(pub_date) from rep.rep_master").fetchone()[0]
        return parse_date(x), extra
    if domain == "fut":
        conns.use("fut")
        x = conns.con.execute("select max(trading_day) from fut.fut_kline").fetchone()[0]
        return parse_date(x), extra
    if domain == "idx":
        conns.use("idx")
        x = conns.con.execute("select max(trade_date) from idx.idx_day").fetchone()[0]
        return parse_date(x), extra
    if domain == "etf":
        fp = FACT_ROOT / "etf" / "etf_day" / f"{today.year}.parquet"
        if not fp.exists():
            fp = FACT_ROOT / "etf" / "etf_day" / f"{today.year - 1}.parquet"
        if not fp.exists():
            raise FileNotFoundError(f"ETF 年度事实层不存在：{FACT_ROOT / 'etf' / 'etf_day'}")
        x = conns.con.execute(
            "select max(trade_date) from read_parquet(?)", [str(fp)]).fetchone()[0]
        extra["file"] = str(fp)
        return parse_date(x), extra
    if domain == "pools":
        conns.use("pools")
        # 与 池库体检.py:343-357 逐池 max(COALESCE(valid_to,'9999-12-31')) 同口径；
        # 只取有限末端（开放池 9999-12-31 不参与"覆盖到期"判断）。
        x = conns.con.execute("""
            select min(end_d) from (
              select pool, max(coalesce(valid_to, DATE '9999-12-31')) as end_d
              from pool.pool_members group by pool
            ) where end_d < DATE '9999-12-31'
        """).fetchone()[0]
        if x is None:
            raise ValueError("池库没有任何有限覆盖末端（全是 9999-12-31？）")
        n_pools = conns.con.execute(
            "select count(distinct pool) from pool.pool_members").fetchone()[0]
        extra["pools"] = int(n_pools)
        return parse_date(x), extra
    if domain == "fin":
        conns.use("fin")
        rows = conns.con.execute("""
            select period, count(*) as n from fin.src_gpcw
            group by 1 order by 1 desc limit 2
        """).fetchall()
        if not rows:
            raise ValueError("fin.src_gpcw 为空")
        latest, n_latest = rows[0]
        extra["rows_latest"] = int(n_latest)
        if len(rows) > 1:
            extra["rows_prev"] = int(rows[1][1])
            extra["prev_period"] = str(rows[1][0])
        return parse_date(latest), extra
    raise KeyError(f"未知域：{domain}")


# ────────────────────────────── 自检（纯构造，不连库） ──────────────────────────────
def self_test() -> int:
    cases: list[tuple[str, bool, str]] = []

    def chk(name: str, cond: bool, detail: str = "") -> None:
        cases.append((name, bool(cond), detail))

    open_days = {"2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13"}
    d12 = _dt.date(2026, 11, 12)

    # ① A 股：19:30 前 ⇒ 前一交易日（这才是"已完成"）
    chk("11-12 11:00 ⇒ 应有 11-11",
        expected_ashare(d12, _dt.time(11, 0), open_days) == _dt.date(2026, 11, 11),
        str(expected_ashare(d12, _dt.time(11, 0), open_days)))
    # ② A 股：19:30 后 ⇒ 当日
    chk("11-12 20:00 ⇒ 应有 11-12",
        expected_ashare(d12, _dt.time(20, 0), open_days) == d12,
        str(expected_ashare(d12, _dt.time(20, 0), open_days)))
    # ③ A 股：周六 ⇒ 周五（11-14 是周六）
    sat = _dt.date(2026, 11, 14)
    chk("周六 ⇒ 应有 11-13（周五）",
        expected_ashare(sat, _dt.time(11, 0), open_days) == _dt.date(2026, 11, 13),
        str(expected_ashare(sat, _dt.time(11, 0), open_days)))
    # ④ crypto：11:15 前 ⇒ UTC 前天；之后 ⇒ UTC 昨天
    chk("crypto 09:00 ⇒ UTC 11-10",
        expected_crypto(d12, _dt.time(9, 0)) == _dt.date(2026, 11, 10),
        str(expected_crypto(d12, _dt.time(9, 0))))
    chk("crypto 12:00 ⇒ UTC 11-11",
        expected_crypto(d12, _dt.time(12, 0)) == _dt.date(2026, 11, 11),
        str(expected_crypto(d12, _dt.time(12, 0))))
    # ⑤ rep：23:30 前 ⇒ 昨天；之后 ⇒ 今天
    chk("rep 11:00 ⇒ 11-11",
        expected_rep(d12, _dt.time(11, 0)) == _dt.date(2026, 11, 11),
        str(expected_rep(d12, _dt.time(11, 0))))
    chk("rep 23:40 ⇒ 11-12",
        expected_rep(d12, _dt.time(23, 40)) == d12, str(expected_rep(d12, _dt.time(23, 40))))
    # ⑥ fin：11-12 ⇒ Q3 已过截止+宽限
    chk("fin 2026-11-12 ⇒ 20260930",
        expected_fin_period(d12) == _dt.date(2026, 9, 30), str(expected_fin_period(d12)))
    # ⑦ fin：08-15 ⇒ H1 截止（08-31）未到 ⇒ Q1
    chk("fin 2026-08-15 ⇒ 20260331",
        expected_fin_period(_dt.date(2026, 8, 15)) == _dt.date(2026, 3, 31),
        str(expected_fin_period(_dt.date(2026, 8, 15))))
    # ⑧ fin：01-05 ⇒ 上一年 Q3（年报截止 04-30 未到）
    chk("fin 2026-01-05 ⇒ 20250930",
        expected_fin_period(_dt.date(2026, 1, 5)) == _dt.date(2025, 9, 30),
        str(expected_fin_period(_dt.date(2026, 1, 5))))
    # ⑨ 交易日落后计数：11-10 → 11-12 缺 2 个开市日
    chk("交易日落后 11-10→11-12 = 2",
        trading_lag(_dt.date(2026, 11, 10), d12, open_days) == 2,
        str(trading_lag(_dt.date(2026, 11, 10), d12, open_days)))
    # ⑩ 超前不算落后
    chk("实测超前 ⇒ 落后 0",
        trading_lag(_dt.date(2026, 11, 12), _dt.date(2026, 11, 11), open_days) == 0)
    # ⑪ stub 只能改旧
    chk("stub 改旧 ⇒ 生效",
        apply_stub("biz", d12, _dt.date(2026, 11, 10)) == _dt.date(2026, 11, 10))
    try:
        apply_stub("biz", d12, _dt.date(2026, 11, 13))
        chk("stub 改新 ⇒ 必须抛错", False, "未抛错（会让人把红刷绿）")
    except ValueError:
        chk("stub 改新 ⇒ 必须抛错", True)
    # ⑫ 判定
    chk("落后 0 ⇒ PASS", verdict_of(0) == "PASS")
    chk("落后 1 ⇒ FAIL", verdict_of(1) == "FAIL")

    bad = [c for c in cases if not c[1]]
    for name, ok, detail in cases:
        print(f"  {'✓' if ok else '✗'} {name}" + (f"  [{detail}]" if (detail and not ok) else ""))
    print(f"自检：{len(cases) - len(bad)}/{len(cases)} 通过")
    return 0 if not bad else 1


# ────────────────────────────── 人读视图 ──────────────────────────────
def render(rows: list[dict], checked_at: str) -> None:
    print(f"{COMMAND}  检查时刻 {checked_at}")
    print("-" * 92)
    print(f"{_wljust('域', 8)}{_wljust('实测水位', 14)}{_wljust('应有水位', 14)}"
          f"{_wrjust('落后', 5)}  {_wljust('判定', 6)}{_wljust('单位', 8)}来源")
    for r in rows:
        lag = "-" if r["lag"] is None else str(r["lag"])
        print(f"{_wljust(r['domain'], 8)}{_wljust(str(r['measured']), 14)}"
              f"{_wljust(str(r['expected']), 14)}{_wrjust(lag, 5)}  "
              f"{_wljust(r['verdict'], 6)}{_wljust(r['unit'], 8)}{r['source']}")
        if r.get("note"):
            print(f"        └ {r['note']}")
    print("-" * 92)
    bad = [r["domain"] for r in rows if r["verdict"] == "FAIL"]
    warn = [r["domain"] for r in rows if r["verdict"] == "WARN"]
    print("结论：" + ("全部 PASS" if not bad else f"FAIL {len(bad)} 域：{','.join(bad)}")
          + (f"｜WARN：{','.join(warn)}" if warn else ""))


def main() -> int:
    ap = argparse.ArgumentParser(
        description="九域数据水位判据（直接查库；落后 ⇒ rc=1 并点名该域）")
    ap.add_argument("--json", action="store_true", help="机器视图（stdout 纯 JSON）")
    ap.add_argument("--only", help="只查这些域（逗号分隔）")
    ap.add_argument("--stub", action="append", default=[],
                    help="域=YYYY-MM-DD：把该域实测水位压旧（只能改旧，用于可证伪演示）")
    ap.add_argument("--today", help="覆盖今天（YYYY-MM-DD，仅复现用）")
    ap.add_argument("--now", help="覆盖当前时刻（HH:MM，仅复现用）")
    ap.add_argument("--self-test", action="store_true", help="纯函数自检（不连库）")
    a = ap.parse_args()

    if a.self_test:
        rc = self_test()
        if a.json:
            emit_envelope(COMMAND, rc == 0, data={"self_test": "PASS" if rc == 0 else "FAIL"})
        return rc

    only = [x.strip() for x in (a.only or "").split(",") if x.strip()]
    unknown = [d for d in only if d not in DOMAINS]
    if unknown:
        print(f"bad_args：未知域 {unknown}（可选 {list(DOMAINS)}）", file=sys.stderr)
        return 2
    picked = tuple(only) if only else DOMAINS

    try:
        today = parse_date(a.today) if a.today else _dt.date.today()
        now_t = (_dt.datetime.strptime(a.now, "%H:%M").time()
                 if a.now else _dt.datetime.now().time())
    except Exception as e:  # noqa: BLE001
        print(f"bad_args：{e}", file=sys.stderr)
        return 2

    stubs: dict[str, _dt.date] = {}
    for s in a.stub:
        try:
            d, v = s.split("=", 1)
            if d not in DOMAINS:
                raise ValueError(f"未知域 {d}")
            stubs[d] = parse_date(v)
        except Exception as e:  # noqa: BLE001
            print(f"bad_args：--stub {s!r} 解析失败（{e}）", file=sys.stderr)
            return 2

    open_days = load_open_days()
    try:
        conns = _Conns()
    except Exception as e:  # noqa: BLE001
        # 挂载层都起不来 ⇒ 九域全 FAIL（fail-closed，不许静默跳过）
        rows = [{"domain": d, "measured": None, "expected": "-", "lag": None,
                 "verdict": "FAIL", "unit": UNIT[d], "source": SOURCE[d],
                 "note": f"duckdb/挂载层不可用：{e}"} for d in picked]
        return _emit(rows, a.json)

    rows: list[dict] = []
    for d in picked:
        row = {"domain": d, "measured": None, "expected": "-", "lag": None,
               "verdict": "FAIL", "unit": UNIT[d], "source": SOURCE[d], "note": ""}
        extra: dict = {}
        try:
            # 应有水位**先算**：即使读库失败，也要能说清「本该到哪天」
            if d == "fin":
                expected = expected_fin_period(today)
                row["expected"] = expected.strftime("%Y%m%d")
            elif d == "pools":
                expected = today
                row["expected"] = str(today)
            elif d == "crypto":
                expected = expected_crypto(today, now_t)
                row["expected"] = str(expected)
            elif d == "rep":
                expected = expected_rep(today, now_t)
                row["expected"] = str(expected)
            else:
                expected = expected_ashare(today, now_t, open_days)
                row["expected"] = str(expected)

            measured, extra = measure(d, conns, today)
            measured = apply_stub(d, measured, stubs.get(d))
            row["measured"] = str(measured)

            if d == "fin":
                lag = calendar_lag(measured, expected)
                row["lag"] = lag
                row["verdict"] = verdict_of(lag)
                n_latest, n_prev = extra.get("rows_latest"), extra.get("rows_prev")
                if row["verdict"] == "PASS" and n_latest is not None and n_prev:
                    if n_latest < n_prev * FIN_COVERAGE_WARN_RATIO:
                        row["verdict"] = "WARN"
                        row["note"] = (f"{measured.strftime('%Y%m%d')} 当期仅 {n_latest} 行，"
                                       f"上一期 {extra.get('prev_period')} 有 {n_prev} 行 "
                                       f"（<{int(FIN_COVERAGE_WARN_RATIO * 100)}% ⇒ 源侧刚开闸）")
                if n_latest is not None and n_prev and not row["note"]:
                    row["note"] = f"当期 {n_latest} 行 / 上一期 {n_prev} 行"
            elif d == "pools":
                lag = calendar_lag(measured, expected)
                row["lag"] = lag
                row["verdict"] = verdict_of(lag)
                if extra.get("pools"):
                    row["note"] = f"{extra['pools']} 个池；有限覆盖末端最小值"
            elif d in ("crypto", "rep"):
                lag = calendar_lag(measured, expected)
                row["lag"] = lag
                row["verdict"] = verdict_of(lag)
            else:
                lag = trading_lag(measured, expected, open_days)
                row["lag"] = lag
                row["verdict"] = verdict_of(lag)
                if d == "etf" and extra.get("file"):
                    row["note"] = extra["file"]
        except _StubNotAllowed as e:
            print(f"bad_args：{e}", file=sys.stderr)
            return 2
        except Exception as e:  # noqa: BLE001
            row["note"] = f"查询失败（fail-closed）：{e}"
            row["verdict"] = "FAIL"
        rows.append(row)

    return _emit(rows, a.json)


def _emit(rows: list[dict], as_json: bool) -> int:
    bad = [r["domain"] for r in rows if r["verdict"] == "FAIL"]
    ok = not bad
    if as_json:
        emit_envelope(COMMAND, ok, data={
            "checked_at": _dt.datetime.now().isoformat(timespec="seconds"),
            "domains": rows, "failed": bad,
            "warned": [r["domain"] for r in rows if r["verdict"] == "WARN"],
        })
    else:
        render(rows, _dt.datetime.now().isoformat(timespec="seconds"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
