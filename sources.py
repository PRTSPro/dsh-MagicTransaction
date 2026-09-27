# -*- coding: utf-8 -*-
"""策略数据源 —— kline 模式：直连回测冻结库（backtest_kline.duckdb），替代按实验打快照。

设计（2026-09-27，用户定：放弃快照机制，冻结库直接用于回测）：
- `bars="kline"`（或 "kline:<db路径>"）：按策略 **REQUIRES.fields** 现场装配宽表 →
  物化到 `<out_dir>/inputs/bars.<freq>.parquet` 供 Rust 引擎消费（引擎仍吃 parquet 文件，
  本模块把它变成自动化内部环节，不再有 bespoke 导出脚本）。
- `bars_intraday="kline"`（或 "kline:5min"）：从**决策日**出发自动生成 41 交易日窗口的
  5min 成交快照（沿用 B2 分钟化的窗口化配方），物化到 `<out_dir>/inputs/`。

装配口径（与既有快照链路逐位对拍过，2026-09-27）：
- 基础列 ← 冻结库 `day_qfq`/`min5_qfq`/…（**已是前复权**，无需再缩放 —— kfq 环节整体消失）；
- 派生列：ma5/10/20/30、pct_chg 按 REQUIRES 需求现场窗口计算（与 B2 导出脚本同配方）；
- 指标列（kdj_j/atr_14/…）：LEFT JOIN indicators.duckdb `ind_day`；
  **价格量纲指标**（PRICE_SCALE_IND_COLS）须 ÷f_end（冻结库 qfq_factor）与价格同尺度
  —— kdj/macd/rsi 无量纲不缩放（2026-09-25 B2 实锤：atr 缩放口径错一方，止损线两侧错位）。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import duckdb

from .errors import BadArgs

KLINE_DB = os.environ.get("STRATEGY_KLINE_DB", r"F:\A-data\backtest_kline.duckdb")
# 2026-09-27 下游升级:默认连指标镜像(日更 ⑨b mirror 刷新);回测期长连接不再阻塞 build-ind
INDICATORS_DB = os.environ.get("STRATEGY_IND_DB", r"F:\A-data\mirror\indicators.duckdb")

KLINE_TABLES = {
    "day": "day_qfq", "5min": "min5_qfq", "15min": "min15_qfq",
    "30min": "min30_qfq", "60min": "min60_qfq",
}
BASE_COLS = ("ts_code", "time", "open", "high", "low", "close", "vol", "amount")
DERIVED_WINDOWS = {"ma5": 5, "ma10": 10, "ma20": 20, "ma30": 30}  # 收盘均线（与 B2 导出同配方）
"""价格量纲指标列：必须 ÷f_end 与冻结库前复权价同尺度（其余 kdj/macd/rsi 无量纲）"""
PRICE_SCALE_IND_COLS = {"atr_14"}


def is_kline_spec(x: Any) -> bool:
    return isinstance(x, str) and (x == "kline" or x.startswith("kline:"))


def _db_path(spec: str) -> str:
    db = KLINE_DB if spec == "kline" else spec.split(":", 1)[1]
    if not os.path.exists(db):
        raise BadArgs(f"冻结库不存在：{db}（建库脚本：工作区/预增池v2_B2回测_20260926/d_建冻结K线库.py）")
    return db


def _sha256(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def _ind_day_columns(db: str) -> list[str]:
    con = duckdb.connect(db, read_only=True)
    try:
        cols = [r[0] for r in con.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='ind_day'"
        ).fetchall()]
    finally:
        con.close()
    if not cols:
        raise BadArgs(f"指标库缺 ind_day 表：{db}")
    return cols


def _q(s: str) -> str:
    """SQL 单引号字面量转义。"""
    return "'" + s.replace("'", "''") + "'"


def materialize_bars(strat, spec: str, out_dir: Path, *, period: tuple[str | None, str | None] | None = None
                     ) -> tuple[str, dict]:
    """按策略装配宽表 bars 并物化 parquet。返回 (path, meta)。

    codes = universe.resolve(CONFIG.universe, CONFIG.period) —— 与既有快照链路同口径
    （区间重叠并集；period 用策略 CONFIG.period，含预热余量，2026-09-27 对拍锁定）。
    """
    from .universe import resolve as _resolve

    db = _db_path(spec)
    freq = str(strat.config.get("freq", "day"))
    if freq not in KLINE_TABLES:
        raise BadArgs(f"kline 源不支持 freq={freq!r}（可用：{'/'.join(KLINE_TABLES)}）")
    table = KLINE_TABLES[freq]

    spec_u = strat.config.get("universe") or []
    p = list(strat.config.get("period") or [])
    if period and period[0]:
        p0 = str(period[0])
    else:
        p0 = str(p[0]) if p else "20090101"
    p1 = str(period[1]) if period and period[1] else (str(p[1]) if len(p) > 1 else "20991231")
    codes = _resolve(spec_u, p0, p1)["codes"]

    fields = list(strat.requires.get("fields") or [])
    ind_avail = _ind_day_columns(INDICATORS_DB)
    ind_fields: list[str] = []
    for f in fields:
        if f in BASE_COLS or f in DERIVED_WINDOWS or f == "pct_chg":
            continue
        if f in ind_avail:
            ind_fields.append(f)
        else:
            raise BadArgs(f"REQUIRES.fields 声明 {f!r}，kline 源无法提供"
                          f"（基础列 ∪ 派生 {{{'/'.join(DERIVED_WINDOWS)}}}/pct_chg ∪ ind_day）")

    codes_lit = ",".join(_q(c) for c in codes)
    select = ["b.ts_code", "b.time", "b.open", "b.high", "b.low", "b.close", "b.vol", "b.amount"]
    for f, n in DERIVED_WINDOWS.items():
        if f in fields:
            select.append(f"avg(b.close) OVER (PARTITION BY b.ts_code ORDER BY b.time "
                          f"ROWS BETWEEN {n - 1} PRECEDING AND CURRENT ROW) AS {f}")
    if "pct_chg" in fields:
        select.append("b.close / lag(b.close, 1) OVER (PARTITION BY b.ts_code ORDER BY b.time) - 1 AS pct_chg")
    joins, scale = [], []
    if ind_fields:
        joins.append(f"LEFT JOIN ind.ind_day i ON i.ts_code = b.ts_code AND i.trade_date = CAST(b.time AS DATE)")
        if any(f in PRICE_SCALE_IND_COLS for f in ind_fields):
            joins.append("LEFT JOIN kline.qfq_factor q ON q.ts_code = b.ts_code")
        for f in ind_fields:
            if f in PRICE_SCALE_IND_COLS:
                select.append(f"i.{f} / q.f_end AS {f}")
                scale.append(f)
            else:
                select.append(f"i.{f}")

    dest = Path(out_dir) / "inputs"
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / "tmp"
    tmp.mkdir(exist_ok=True)
    out = str(dest / f"bars.{freq}.parquet")
    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")   # 温和上限：交互机 32GB，勿抄快照脚本的 14GB
    con.execute(f"SET temp_directory='{tmp}'")             # 窗口排序可溢写，防顶内存
    try:
        con.execute(f"ATTACH {_q(db)} AS kline (READ_ONLY)")
        if ind_fields:
            con.execute(f"ATTACH {_q(INDICATORS_DB)} AS ind (READ_ONLY)")
        con.execute(f"""
        COPY (
          SELECT {', '.join(select)}
          FROM kline.{table} b
          {' '.join(joins)}
          WHERE b.ts_code IN ({codes_lit})
          ORDER BY b.ts_code, b.time
        ) TO {_q(out)} (FORMAT PARQUET)
        """)
        n, nc = con.execute(f"SELECT count(*), count(DISTINCT ts_code) FROM read_parquet({_q(out)})").fetchone()
    finally:
        con.close()

    meta = {
        "source": "kline", "db": db, "table": table, "freq": freq,
        "codes": len(codes), "rows": int(n), "rows_codes": int(nc),
        "ind_fields": ind_fields, "scaled_ind_fields": scale,
        "period": [p0, p1], "path": out, "sha256": _sha256(out),
    }
    (dest / f"bars.{freq}.source.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return out, meta


def materialize_intraday(seeds, spec: str, out_dir: Path, *,
                         win_days: int = 41) -> tuple[str, dict]:
    """从**决策边沿的 (代码, 日) 对**生成分钟成交快照（冻结库 min5/…）。

    seeds：DataFrame(ts_code, time) 或 (ts_code, time) 列表 —— manage 模式传 buy 边沿行；
    单遍模式传全部决策行。窗口 = 每个 (代码, 决策日) + 后续 win_days 个交易日
    （15 到期 + 15 重试 + 3 defer + 8 缓冲，与 B2 分钟化 m1b 同配方）。
    ⚠ 必须带 ts_code 维度：只按"日"过滤会把全市场股票装进来（2026-09-27 実锤：
    4.6GB/1.68 亿行 vs 正确 274MB/919 万行，引擎每组轮全读 → 单次回测十几分钟）。
    冻结库分钟表**已是前复权**，不再有 k 反推环节。
    """
    import pandas as pd

    db = _db_path(spec)
    if spec == "kline":
        table = "min5_qfq"
    else:
        gran = spec.split(":", 1)[1]
        if gran not in KLINE_TABLES or gran == "day":
            raise BadArgs(f"intraday kline 源须为 5min/15min/30min/60min，得到 {gran!r}")
        table = KLINE_TABLES[gran]

    if isinstance(seeds, pd.DataFrame):
        s = seeds[["ts_code", "time"]].copy()
    elif isinstance(seeds, (list, tuple)):
        s = pd.DataFrame(list(seeds), columns=["ts_code", "time"])
    else:
        raise BadArgs(f"seeds 须为 DataFrame(ts_code,time) 或 (ts_code,time) 列表，得到 {type(seeds).__name__}")
    if s.empty:
        raise BadArgs("intraday 种子为空（决策未产生任何买入边沿？）")
    s["d8"] = pd.to_datetime(s["time"]).dt.strftime("%Y%m%d")
    s = s[["ts_code", "d8"]].drop_duplicates().reset_index(drop=True)

    from datetime import datetime, timedelta
    d_first = s["d8"].min()
    # 41 交易日窗 ≤ 约 62 自然日，取 92 天上界：预过滤让分钟表走 zonemap 裁剪，
    # 避免在 5.3 亿行全表上做 CAST 连接（2026-09-27 内存事件修复）
    d_ub = (datetime.strptime(s["d8"].max(), "%Y%m%d") + timedelta(days=92)).strftime("%Y%m%d")
    d_first_s = f"{d_first[:4]}-{d_first[4:6]}-{d_first[6:8]}"
    d_ub_s = f"{d_ub[:4]}-{d_ub[4:6]}-{d_ub[6:8]}"

    dest = Path(out_dir) / "inputs"
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / "tmp"
    tmp.mkdir(exist_ok=True)
    out = str(dest / f"bars_intraday.{table}.parquet")
    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")   # 温和上限：交互机 32GB，勿抄快照脚本的 14GB
    con.execute(f"SET temp_directory='{tmp}'")
    try:
        con.register("seeds_df", s)
        con.execute(f"ATTACH {_q(db)} AS kline (READ_ONLY)")
        codes_lit = ",".join(_q(c) for c in sorted(s["ts_code"].unique()))
        con.execute(f"""
        COPY (
          WITH daycal AS (SELECT DISTINCT time AS d FROM kline.day_qfq WHERE time <= DATE '{d_ub_s}'),
               cal AS (SELECT d, row_number() OVER (ORDER BY d) - 1 AS idx FROM daycal),
               seed0 AS (SELECT DISTINCT p.ts_code, c.idx AS idx0
                         FROM seeds_df p
                         JOIN cal c ON c.d = CAST(strptime(p.d8, '%Y%m%d') AS DATE)),
               win AS (SELECT w.ts_code, c2.d AS d1
                       FROM seed0 w JOIN cal c1 ON c1.idx = w.idx0
                       JOIN cal c2 ON c2.idx BETWEEN w.idx0 AND w.idx0 + {int(win_days) - 1})
          SELECT m.ts_code, m.time, m.open, m.high, m.low, m.close, m.vol, m.amount
          FROM kline.{table} m
          SEMI JOIN win ON win.ts_code = m.ts_code AND win.d1 = CAST(m.time AS DATE)
          WHERE m.time >= TIMESTAMP '{d_first_s}' AND m.time < TIMESTAMP '{d_ub_s} 23:59:59'
            AND m.ts_code IN ({codes_lit})
          ORDER BY m.ts_code, m.time
        ) TO {_q(out)} (FORMAT PARQUET)
        """)
        n, nc = con.execute(f"SELECT count(*), count(DISTINCT ts_code) FROM read_parquet({_q(out)})").fetchone()
    finally:
        con.close()

    meta = {"source": "kline", "db": db, "table": table, "win_days": win_days,
            "seed_pairs": int(len(s)), "rows": int(n), "rows_codes": int(nc),
            "path": out, "sha256": _sha256(out)}
    (dest / f"{Path(out).stem}.source.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return out, meta
