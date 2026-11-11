# -*- coding: utf-8 -*-
r"""signals.py —— 入场信号（**只出信号，不出撮合**）。

复用 `strategy.runner.run_to_parquet`（策略层"全量信号 + 边沿动作"的零中转链路）：
  · 输入 = 物化好的 bars 快照（双视图）+ 策略自己的 fin_sql 衍生视图；
  · 输出 = 每 (码, 日) 一行 {ts_code, time, signal, action, note, qty, prio}；
  · 本模块只做"取目标日的 buy 边沿 + 汇总统计"，**不碰引擎**（撮合/资金/槽位是回测的事）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import duckdb

from . import config


def run_signal_scan(strat, bars_path: str, ind_sql: str, out_dir: Path) -> dict:
    """跑一遍策略信号，落 decisions parquet，返回路径与行数。"""
    if str(config.APPS) not in sys.path:
        sys.path.insert(0, str(config.APPS))
    from strategy.runner import run_to_parquet
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    dec = str(out / "decisions.parquet")
    res = run_to_parquet(strat, bars_path, dec, ind_sql=ind_sql)
    return {"decisions": dec, "rows": res.get("rows"), "seconds": res.get("seconds")}


def day_slice(decisions: str, date: str) -> "object":
    """目标日的信号切片（DataFrame：ts_code, signal, action, note）。"""
    d = str(date).replace("-", "")
    con = duckdb.connect(":memory:")
    try:
        return con.execute(
            f"SELECT ts_code, signal, action, note FROM read_parquet('{decisions}') "
            # 🔴 `CAST(time AS TIMESTAMP)`（2026-10-13 加）：**期货的 `time` 是 VARCHAR**
            # （装配器刻意 `CAST(k.ts AS VARCHAR)`，见 strategy/sources.py L522），
            # 而 A 股/加密是 TIMESTAMP ⇒ 直接 `strftime(time,…)` 在期货上会 BinderException
            # （"选不出最佳重载"）。CAST 对 TIMESTAMP 是 no-op ⇒ 其他域逐位不变。
            f"WHERE strftime(CAST(time AS TIMESTAMP),'%Y%m%d')='{d}' ORDER BY ts_code").df()
    finally:
        con.close()


def entry_candidates(decisions: str, date: str) -> "object":
    """目标日 **buy 边沿**（0→1）—— 实盘的候选清单。"""
    df = day_slice(decisions, date)
    return df.loc[df["action"] == "buy"].reset_index(drop=True)


def scan_summary(decisions: str, date: str) -> dict:
    """当日信号全貌：参与标的数、signal=1 只数、buy 边沿只数（报告用）。"""
    df = day_slice(decisions, date)
    return {"rows": int(len(df)), "signal_on": int((df["signal"] == 1).sum()) if len(df) else 0,
            "buy_edges": int((df["action"] == "buy").sum()) if len(df) else 0}
