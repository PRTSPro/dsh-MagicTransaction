# -*- coding: utf-8 -*-
r"""feeds.py —— 行情/数据面：**水位守门 + 物化复用 + 原始价查询**（只读，不写任何库）。

为什么单开一层：实盘最贵的错误是"拿昨天的数据当今天算"或"指标没到就出信号"。
本层把"目标日必须已入库"做成**硬判据**（fail-closed），并把策略层既有的物化路径
（`sources.materialize_bars_lake` / `materialize_ind_lake`）原样复用 —— 口径与回测逐位一致。
"""
from __future__ import annotations

import datetime as _dt

import duckdb

from . import config


def _con():
    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")
    config.lake_attach(con, config.BIZ_KEY)
    return con


def latest_trade_day() -> str:
    """业务层最新交易日（YYYYMMDD）——日线信号的可算上界。"""
    con = _con()
    try:
        d = con.execute("SELECT max(trade_date) FROM biz.day_adj").fetchone()[0]
        return d.strftime("%Y%m%d")
    finally:
        con.close()


def ind_latest_day() -> str:
    con = _con()
    try:
        config.lake_attach(con, config.IND_KEY, alias="indlake")
        d = con.execute("SELECT max(trade_date) FROM indlake.ind_day").fetchone()[0]
        return d.strftime("%Y%m%d")
    finally:
        con.close()


def gate(target: str) -> dict:
    """数据守门：目标日必须 <= biz/ind 水位；返回判据明细（供 doctor/报告引用）。

    ⚠️ 这是**唯一**能防"用旧数据出信号"的闸门：日更 17:30 才落当天数据，
    盘后运行前若水位没到 T，必须报错停手（`ok=False`），绝不"就近取前一天"。
    """
    t = _norm(target)
    biz = latest_trade_day()
    ind = ind_latest_day()
    notes = []
    ok = True
    if t > biz:
        ok = False
        notes.append(f"业务层最新交易日 {biz} < 目标日 {t}（日更未完成？先跑日更十步或改 --date）")
    if t > ind:
        ok = False
        notes.append(f"指标库最新日 {ind} < 目标日 {t}（build-ind 未完成：策略 REQUIRES 的 kdj_j/atr_14 会缺）")
    return {"target": t, "biz_latest": biz, "ind_latest": ind, "ok": ok, "notes": notes}


def _norm(date: str) -> str:
    d = str(date).replace("-", "")
    return d


def materialize(strat, end: str, work_dir=None) -> dict:
    """物化 bars（双视图）+ ind 快照（与回测同一条代码路径）。

    返回 {bars, ind, ind_sql, seconds, rows, codes}；产物落 `data/work/<策略>/<end>/`。
    """
    import sys
    import time
    if str(config.APPS) not in sys.path:
        sys.path.insert(0, str(config.APPS))
    from strategy.sources import (lake_ind_sql, materialize_bars_lake,
                                  materialize_ind_lake)

    end = _norm(end)
    out = (work_dir or (config.WORK_DIR / strat.name / end))
    out.mkdir(parents=True, exist_ok=True)
    um = str(strat.config.get("universe_mode") or "union")
    t0 = time.perf_counter()
    bars, meta = materialize_bars_lake(strat, out, period=(None, end), universe_mode=um)
    ind_sql = lake_ind_sql(strat)
    ind = materialize_ind_lake(strat, bars, out, ind_sql=ind_sql)
    return {"bars": bars, "ind": ind, "ind_sql": ind_sql,
            "seconds": round(time.perf_counter() - t0, 2),
            "rows": meta.get("rows"), "codes": meta.get("codes"),
            "data_version": meta.get("data_version"), "universe_mode": um}


def day_frame(bars_path: str, date: str, codes: list[str] | None = None) -> "object":
    """目标日的**原始价**行情（报告/规模建议用）：ts_code, raw_open/high/low/close, amount, in_universe。"""
    import pandas as pd
    d = _norm(date)
    con = duckdb.connect(":memory:")
    try:
        q = (f"SELECT ts_code, raw_open, raw_high, raw_low, raw_close, vol, amount, in_universe "
             f"FROM read_parquet('{bars_path}') WHERE strftime(time,'%Y%m%d')='{d}'")
        if codes:
            lit = ",".join("'" + str(c).replace("'", "''") + "'" for c in codes)
            q += f" AND ts_code IN ({lit})"
        return con.execute(q).df()
    finally:
        con.close()


def raw_close_map(bars_path: str, date: str) -> dict:
    df = day_frame(bars_path, date)
    return {r.ts_code: float(r.raw_close) for r in df.itertuples(index=False)
            if r.raw_close is not None}


def trading_days(bars_path: str, start: str | None = None, end: str | None = None) -> list[str]:
    """物化 bars 覆盖的交易日（YYYY-MM-DD，升序）—— 台账权益曲线与持有期都用它。"""
    con = duckdb.connect(":memory:")
    try:
        q = "SELECT DISTINCT strftime(time,'%Y-%m-%d') AS d FROM read_parquet(?)"
        params: list = [bars_path]
        cond = []
        if start:
            cond.append(f"d >= '{_iso(start)}'")
        if end:
            cond.append(f"d <= '{_iso(end)}'")
        if cond:
            q += " WHERE " + " AND ".join(cond)
        q += " ORDER BY d"
        return [r[0] for r in con.execute(q, params).fetchall()]
    finally:
        con.close()


def close_matrix(bars_path: str, codes: list[str], days: list[str]) -> dict:
    """(code, day) → 原始收盘价（权益曲线/持有期市值用）；缺失键不出现在结果里。"""
    if not codes or not days:
        return {}
    con = duckdb.connect(":memory:")
    try:
        cl = ",".join("'" + str(c).replace("'", "''") + "'" for c in codes)
        d0, d1 = days[0], days[-1]
        rows = con.execute(
            f"SELECT ts_code, strftime(time,'%Y-%m-%d'), raw_close FROM read_parquet('{bars_path}') "
            f"WHERE ts_code IN ({cl}) AND strftime(time,'%Y-%m-%d') BETWEEN '{d0}' AND '{d1}'"
        ).fetchall()
        return {(r[0], r[1]): float(r[2]) for r in rows if r[2] is not None}
    finally:
        con.close()


def _iso(date: str) -> str:
    d = _norm(date)
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}"


def today() -> str:
    return _dt.date.today().strftime("%Y%m%d")


def last_raw_close(codes: list) -> dict:
    """最近一个交易日的**原始收盘价**（盘中/盘后快照的涨跌基准）—— 直接查库，不物化。"""
    if not codes:
        return {}
    con = _con()
    try:
        config.lake_attach(con, config.BIZ_KEY)
        lit = ",".join("'" + str(c).replace("'", "''") + "'" for c in codes)
        rows = con.execute(f"""
            WITH d AS (SELECT max(trade_date) AS d FROM biz.day_adj)
            SELECT x.ts_code, x.close / f.adj_factor
            FROM biz.day_adj x JOIN d ON x.trade_date = d.d
            JOIN biz.raw_adj_factor f
              ON f.ts_code = x.ts_code AND f.trade_date = strftime(x.trade_date, '%Y%m%d')
            WHERE x.ts_code IN ({lit})""").fetchall()
        return {r[0]: float(r[1]) for r in rows if r[1] is not None}
    finally:
        con.close()


def last_trade_day() -> str:
    """上一交易日（YYYYMMDD）—— 与 latest_trade_day 同义，语义化别名供实时路径用。"""
    return latest_trade_day()
