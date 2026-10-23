# -*- coding: utf-8 -*-
r"""交易日历：载入 + **水平线守卫**（2026-10-05 全项目 review ASHARE-PIPE-01）。

背景（实测）
------------
`元数据\交易日历.csv` 2026-10-05 实测 `max(is_open=1 的 cal_date) = 20261231`、mtime 2026-09-13，
而**全仓没有写方**（`git grep 交易日历.csv` 只有读方）。四个日更脚本
（`分钟腾讯日更` / `日切片落地` / `复权因子xdxr` / `指数日线腾讯`）都以它算交易日：
超过文件末日 ⇒ `missing=[]` ⇒ 打印「无缺失交易日 ✓」`return 0` —— **静默空转**。
更糟的是三处"守门"同源或自指：`健康检查._trading_day_lag` 的期望日取自同一 CSV（lag 恒 0）、
`md_tools status` 的基准是事实层自身最新日 ⇒ 门禁/健康检查/status 全绿。

而**恢复窗口极窄**：腾讯 m1 只保留 800 根≈3.3 日、东财分钟备用通道近 5 个交易日、
TDX 实测 0 根、tushare token 已失效（40101）⇒ 迟发现 = 不可恢复缺数据。

因此本模块把「日历必须领先今天 N 天」做成 **fail-closed**：落后就抛 `CalendarTooOld`，
调用方走 `load_calendar_or_exit()` 打 `rejected` 并以 rc=1 退出，而不是继续空转。
刷新写方见 `scripts\v2\落地\交易日历刷新.py`。
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime
from pathlib import Path

import os

import pandas as pd

#: 仓根：`ADATA_ROOT` 优先，缺省仍是 E 盘字面量（本机行为不变）。
#: 🔴 2026-10-23 实盘容器化修：原为硬编码 `Path(r"E:\A-data")` ⇒ 容器里日历路径算成
#: `E:\A-data/元数据/交易日历.csv`（Linux 上不存在）⇒ `live run` 直接
#: 「交易日历不可用 ⇒ 拒绝猜目标日」（fail-closed 是对的，但根因是路径）。
ROOT = Path(os.environ.get("ADATA_ROOT") or r"E:\A-data")
#: 权威文件（四个日更脚本与健康检查同源）
DEFAULT_PATH = ROOT / "元数据" / "交易日历.csv"
#: 水平线（天）：最后一个**开市日**必须领先今天这么多天。
#: 45 天 ≈ 一个半月提前量：2027-01-04 触发日的前 ~7 周就会 fail-closed，
#: 又不会因为"次年安排尚未公布"而在正常年份误报（交易所通常 11~12 月公布次年安排）。
MIN_HORIZON_DAYS = 45
#: 水平线不足时的处置提示（fail-closed 文案里带出来，别让人再查文档）
FIX_HINT = (r"处置：python scripts\v2\落地\交易日历刷新.py --from-csv <官方日历.csv>"
            r"（补历史用 --from-index；仅体检用 --check）")


class CalendarTooOld(RuntimeError):
    """交易日历水平线不足（文件缺失/缺列/无开市日/领先天数不够）—— 必须 fail-closed。"""


def _to_date(s: str) -> date:
    return datetime.strptime(str(s).strip(), "%Y%m%d").date()


def read_calendar(path: Path | str | None = None) -> pd.DataFrame:
    """只读载入 + 结构校验（**不做水平线判断**，供刷新脚本与体检共用）。"""
    p = Path(path) if path else DEFAULT_PATH
    if not p.exists():
        raise CalendarTooOld(f"交易日历不存在：{p}")
    cal = pd.read_csv(p, dtype={"cal_date": str})
    for col in ("cal_date", "is_open"):
        if col not in cal.columns:
            raise CalendarTooOld(f"交易日历缺列 {col}（实际列：{list(cal.columns)}）：{p}")
    return cal


def open_days(cal: pd.DataFrame) -> list[str]:
    """全部开市日（升序，YYYYMMDD 字符串）。"""
    s = cal["is_open"].astype(str).str.strip()
    return sorted(str(x).strip() for x in cal.loc[s == "1", "cal_date"])


def horizon_days(cal: pd.DataFrame, today: date | None = None) -> int:
    """最后一个开市日距今天还有几天（可为负 = 已过期）。"""
    days = open_days(cal)
    if not days:
        raise CalendarTooOld("交易日历没有任何开市日")
    return (_to_date(days[-1]) - (today or date.today())).days


def load_calendar(path: Path | str | None = None, *,
                  min_horizon_days: int = MIN_HORIZON_DAYS,
                  today: date | None = None) -> pd.DataFrame:
    """载入并**断言水平线**；不足即抛 `CalendarTooOld`。"""
    cal = read_calendar(path)
    days = open_days(cal)
    if not days:
        raise CalendarTooOld("交易日历没有任何开市日")
    last = days[-1]
    h = horizon_days(cal, today)
    if h < min_horizon_days:
        raise CalendarTooOld(
            f"交易日历水平线不足：最后开市日 {last}，领先今天仅 {h} 天（要求 >= {min_horizon_days} 天）。"
            f"日历一旦到期，以它算交易日的日更会**静默空转**（missing=[] → rc=0），"
            f"而分钟源只保留约 3.3 日、迟发现不可回补。{FIX_HINT}")
    return cal


def load_calendar_or_exit(path: Path | str | None = None, *,
                          min_horizon_days: int = MIN_HORIZON_DAYS,
                          cmd: str = "", log=print) -> pd.DataFrame:
    """`load_calendar` 的 fail-closed 包装：落后 ⇒ 打 rejected（含 `--json` envelope）+ rc=1。"""
    try:
        return load_calendar(path, min_horizon_days=min_horizon_days)
    except CalendarTooOld as e:
        log(f"rejected: {e}")
        if "--json" in sys.argv:
            print(json.dumps({"schema": 1, "ok": False,
                              "command": cmd or Path(sys.argv[0]).stem,
                              "code": "calendar_too_old", "msg": str(e)},
                             ensure_ascii=False), flush=True)
        raise SystemExit(1) from None


def trade_days_upto(cal: pd.DataFrame, *, now: datetime | None = None) -> list[str]:
    """日历里 <= 今天的开市日（**15:30 前不含当日**，与四个日更脚本原口径一致）。"""
    now = now or datetime.now()
    today = now.strftime("%Y%m%d")
    days = open_days(cal)
    if now.hour < 15 or (now.hour == 15 and now.minute < 30):
        return [d for d in days if d < today]
    return [d for d in days if d <= today]
