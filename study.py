# -*- coding: utf-8 -*-
r"""研究统计（strategy study）—— 策略研发的高频统计固化（2026-09-26，市盈回归轮沉淀）。

动机：事件研究与成交配对此前每次由 Agent 手写 SQL（三轮踩了 8 位日串格式、ASOF 语法、
把未成交决策当实际买点三个坑），且口径随写随漂（1M=21交易日 / T+1 开盘 / 超额=同期指数
必须逐次声明）。本模块把链路固化为代码，**代码算数，Agent 解读**：

  study events  事件研究：事件日 → T+N 前瞻收益（绝对+超额 vs 指数），分布 + 分组
  study trades  成交配对：run 产物 trades.json → FIFO 买卖对、持有时间、盈亏清单

口径（固定，不随调用漂移）：
  - 事件 = 衍生层(ind) ttm_yoy 跳变首日且 > --yoy-min（默认 0 = 只统计增长财报）；
    可选 --diff-q：事件日 diff ≤ 该股近 250 日 q 分位（快照列 diff）才入选
  - 事件生效日 = 衍生层 time（导出时已按公告日次一交易日 PIT 对齐）
  - 买入价 = T+1 开盘（精确 join，无开盘价 = 不可执行，事件剔除）；
    T+N 收盘 = ASOF（停牌顺延 ffill）；窗口 = 全局交易日历 21/63/… 天
  - 超额 = 个股收益 − 同窗口指数（open→close 同口径）；指数读 ducklake_idx
    （2026-09-29 由单体 index.duckdb 迁入；旧库保留作回滚，挂载语句走 dblink 正本）
  - 全链路 8 位日期串（字节序陷阱见 已知陷阱.md）
"""
from __future__ import annotations

import json
import os
from collections import defaultdict, deque
from typing import Any

import duckdb
import pandas as pd

from .dblink import index_attach_sql
from .errors import BadArgs


def _windows_arg(windows: str) -> list[int]:
    try:
        ws = sorted({int(w) for w in windows.split(",") if w.strip()})
    except ValueError as e:
        raise BadArgs(f"--windows 须为逗号分隔整数（如 21,63）：{e}") from e
    if not ws or any(w < 1 for w in ws):
        raise BadArgs(f"--windows 非法：{windows}")
    return ws


def _stat(s: pd.Series) -> dict[str, Any]:
    return {"n": int(len(s)), "mean": round(float(s.mean()), 3),
            "median": round(float(s.median()), 3),
            "win_rate": round(float((s > 0).mean()), 4),
            "p25": round(float(s.quantile(0.25)), 3),
            "p75": round(float(s.quantile(0.75)), 3)}


def study_events(*, bars: str, ind: str, start: str, end: str,
                 windows: list[int], yoy_min: float = 0.0, diff_q: float = 0.0,
                 index_code: str = "000300.SH", out_csv: str | None = None) -> dict[str, Any]:
    """事件研究：增长财报生效日 → T+N 前瞻收益分布（绝对/超额 + ttm_yoy 分组）。"""
    wmax = max(windows)
    con = duckdb.connect()
    b, i = os.fspath(bars).replace("\\", "/"), os.fspath(ind).replace("\\", "/")
    con.execute(f"""
    {index_attach_sql('idx')}
    CREATE VIEW px  AS SELECT ts_code, d8, open, close FROM read_parquet('{b}');
    CREATE VIEW cal AS SELECT d8, row_number() OVER (ORDER BY d8) - 1 AS ix
      FROM (SELECT DISTINCT d8 FROM read_parquet('{b}'));
    CREATE VIEW idxb AS SELECT strftime(trade_date,'%Y%m%d') AS d8, open, close
      FROM idx.idx_day WHERE ts_code = '{index_code}';
    CREATE VIEW ev AS SELECT ts_code, strftime(time,'%Y%m%d') AS d8, ttm_yoy, diff,
      lag(ttm_yoy) OVER (PARTITION BY ts_code ORDER BY d8) AS prev
      {"" if diff_q <= 0 else f", quantile_cont(diff, {diff_q}) OVER (PARTITION BY ts_code ORDER BY d8 ROWS BETWEEN 250 PRECEDING AND 1 PRECEDING) AS d_q"}
      FROM read_parquet('{i}');
    """)
    extra = f"AND diff <= d_q" if diff_q > 0 else ""
    legs_where = " ".join(f"JOIN idxb w{k} ON w{k}.d8 = et.d_{k}" for k in windows)
    legs_asof = " ".join(
        f"ASOF JOIN px c{k} ON c{k}.ts_code=et.ts_code AND c{k}.d8 <= et.d_{k}"
        for k in windows)
    legs_sel = "bo.open AS b_open, " + ", ".join(f"c{k}.close AS px_{k}" for k in windows) + ", " + \
        ", ".join(f"w{k}.close AS b_{k}" for k in windows)
    tgt_sel = ", ".join(
        f"(SELECT max(d8) FROM cal WHERE ix=e1.ix+{k}) AS d_{k}" for k in windows)
    df = con.execute(f"""
    WITH e0 AS (SELECT * FROM ev
      WHERE ttm_yoy > {yoy_min} AND (prev IS NULL OR abs(ttm_yoy - prev) > 1e-12)
        AND d8 >= '{start}' AND d8 <= '{end}' {extra}),
    e1 AS (SELECT e0.*, c.ix FROM e0 JOIN cal c ON c.d8 = e0.d8), et AS (
      SELECT e1.*, (SELECT max(d8) FROM cal WHERE ix = e1.ix + 1) AS d_open, {tgt_sel}
      FROM e1
      WHERE (SELECT count(*) FROM cal WHERE ix BETWEEN e1.ix AND e1.ix + {wmax}) = {wmax + 1}
    ), legs AS (
      SELECT et.*, o.open AS buy_px, {legs_sel}
      FROM et
      JOIN px o ON o.ts_code = et.ts_code AND o.d8 = et.d_open
      {legs_asof}
      JOIN idxb bo ON bo.d8 = et.d_open
      {legs_where}
    ) SELECT * FROM legs
    """).df()
    if df.empty:
        raise BadArgs(f"事件研究 0 事件（检查 --start/--end/--yoy-min/--diff-q 与快照内容）")
    for k in windows:
        df[f"r{k}"] = (df[f"px_{k}"] / df["buy_px"] - 1) * 100
        df[f"x{k}"] = df[f"r{k}"] - (df[f"b_{k}"] / df["b_open"] - 1) * 100
    df["yoy_bucket"] = pd.cut(df["ttm_yoy"] * 100, [-1e9, 10, 30, 100, 1e9],
                              labels=["<=10%", "10~30%", "30~100%", ">100%"])
    summary: dict[str, Any] = {"events": int(len(df))}
    for k in windows:
        summary[f"abs_{k}d"] = _stat(df[f"r{k}"])
        summary[f"excess_{k}d"] = _stat(df[f"x{k}"])
    groups: dict[str, Any] = {}
    for g, sub in df.groupby("yoy_bucket", observed=True):
        groups[str(g)] = {f"excess_{k}d": _stat(sub[f"x{k}"]) for k in windows}
    summary["by_yoy_bucket"] = groups
    if out_csv:
        out_csv = os.fspath(out_csv)
        df.to_csv(out_csv, index=False, encoding="utf-8-sig")
        summary["out_csv"] = out_csv
    con.close()
    return summary


def study_trades(*, run_dir: str, bars: str | None = None,
                 out_csv: str | None = None) -> dict[str, Any]:
    """成交配对：官方 run 的 trades.json → FIFO 买卖对（持有时间/盈亏清单）。"""
    path = os.path.join(os.fspath(run_dir), "trades.json")
    if not os.path.exists(path):
        raise BadArgs(f"run 目录缺 trades.json：{run_dir}")
    with open(path, encoding="utf-8") as f:
        tr = pd.DataFrame(json.load(f)).sort_values("time")
    cal_ix: dict[str, int] = {}
    if bars:
        cal = duckdb.connect().execute(
            f"SELECT DISTINCT CAST(time AS VARCHAR) d FROM read_parquet('{os.fspath(bars)}')"
            " ORDER BY 1").fetchall()
        cal_ix = {d: i for i, (d,) in enumerate(cal)}
    q: dict[str, deque] = defaultdict(deque)
    rows: list[dict[str, Any]] = []
    for t in tr.itertuples():
        if t.side == "buy":
            q[t.ts_code].append(t)
        elif q[t.ts_code]:
            b = q[t.ts_code].popleft()
            rows.append(_pair(b, t, cal_ix, "已平仓"))
    for code, dq in q.items():
        for b in dq:
            rows.append(_pair(b, None, cal_ix, "持有中"))
    o = pd.DataFrame(rows).sort_values(["买决策日", "code"]).reset_index(drop=True)
    closed = o[o["状态"] == "已平仓"]
    summary: dict[str, Any] = {"buys": int((o["状态"]).notna().sum()),
                               "closed": int(len(closed)),
                               "open": int(len(o) - len(closed))}
    if len(closed):
        summary["ret_pct"] = _stat(closed["盈亏%"])
        if "持有交易日" in closed.columns and closed["持有交易日"].notna().any():
            s = closed["持有交易日"].dropna()
            summary["hold_days"] = {"mean": round(float(s.mean()), 1),
                                    "median": float(s.median()),
                                    "min": int(s.min()), "max": int(s.max())}
    if out_csv:
        out_csv = os.fspath(out_csv)
        o.to_csv(out_csv, index=False, encoding="utf-8-sig")
        summary["out_csv"] = out_csv
    summary["pairs"] = rows
    return summary


def _pair(b: Any, s: Any | None, cal_ix: dict[str, int], status: str) -> dict[str, Any]:
    bd, bx = str(b.decision_time)[:10], str(b.time)[:10]
    r = {"code": b.ts_code, "买决策日": bd, "买成交日": bx, "买价": round(float(b.price), 3),
         "状态": status}
    if s is not None:
        r.update({"卖决策日": str(s.decision_time)[:10], "卖成交日": str(s.time)[:10],
                  "卖价": round(float(s.price), 3),
                  "盈亏%": round((float(s.price) / float(b.price) - 1) * 100, 2),
                  "盈亏元": round(float(s.pnl or 0))})
        if cal_ix:
            k = cal_ix.get(str(s.time)[:10])
            j = cal_ix.get(bx)
            if k is not None and j is not None:
                r["持有交易日"] = k - j
    return r
