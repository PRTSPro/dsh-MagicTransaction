# -*- coding: utf-8 -*-
"""策略数据源 —— kline 模式：直连回测冻结库（DuckLake `ducklake_bt`），替代按实验打快照。

设计（2026-09-27，用户定：放弃快照机制，冻结库直接用于回测；2026-09-29 冻结库迁 DuckLake）：
- `bars="kline"`（默认 `ducklake_bt`；或 "kline:<lake目录>" / "kline:<旧库.duckdb>"）：
  按策略 **REQUIRES.fields** 现场装配宽表 →
  物化到 `<out_dir>/inputs/bars.<freq>.parquet` 供 Rust 引擎消费（引擎仍吃 parquet 文件，
  本模块把它变成自动化内部环节，不再有 bespoke 导出脚本）。
- `bars_intraday="kline"`（或 "kline:5min"）：从**决策日**出发自动生成 41 交易日窗口的
  5min 成交快照（沿用 B2 分钟化的窗口化配方），物化到 `<out_dir>/inputs/`。

装配口径（与既有快照链路逐位对拍过，2026-09-27）：
- 基础列 ← 冻结库 `day_qfq`/`min5_qfq`/…（**已是前复权**，无需再缩放 —— kfq 环节整体消失）；
- 派生列：ma5/10/20/30、pct_chg 按 REQUIRES 需求现场窗口计算（与 B2 导出脚本同配方）；
- 指标列（kdj_j/atr_14/…）：LEFT JOIN 指标库 `ind_day`（2026-09-29 起 = DuckLake
  `ducklake_ind`，别名 `ind`；形态与回落见 INDICATORS_DB / dblink.attach_ind）；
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

from . import dblink
from .errors import BadArgs

# 2026-09-29 回测冻结库消费切 lake：默认连 ducklake_bt(别名 kline；DuckLake 原生 MVCC，
# 读者与任何写入方互不阻塞——冻结库本就独立静态)。STRATEGY_KLINE_DB 覆盖形态
# (运行时解析,见 dblink.bt_spec/attach_bt):
#   F:\A-data\backtest_kline.duckdb 等 *.duckdb → 旧单体库只读连接(回滚/对拍;旧库保留勿删);
#   目录 → 该 DuckLake 目录;未设 → 权威 lake(ADATA_DB_MODE=legacy 回落旧单体库)。
# 本常量 = import 时的"有效默认目标"（自省/兼容引用用）；真正解析以 dblink.bt_spec() 为准
# （每次调用读环境变量，进程内后设也生效）。
KLINE_DB = os.environ.get("STRATEGY_KLINE_DB") or dblink.BT_LAKE_DIR
# 2026-09-29 指标库消费切 lake:默认连 ducklake_ind(别名 ind;DuckLake 原生 MVCC,
# 读者不再阻塞 build-ind → ⑨b 只读镜像 F:\A-data\mirror\indicators.duckdb 退役)。
# STRATEGY_IND_DB 覆盖形态(运行时解析,见 dblink.ind_spec/attach_ind):
#   F:\A-data\indicators.duckdb 等 *.duckdb → 旧单体库只读连接(回滚/对拍);
#   目录 → 该 DuckLake 目录;未设 → 权威 lake(ADATA_DB_MODE=legacy 回落旧单体库)。
INDICATORS_DB = os.environ.get("STRATEGY_IND_DB") or None

# ---- lake 直连源（2026-09-28 直连改造：快照退役，bars/ind 现场从大库装配） ----
# bars="lake"：业务层 day_adj×raw_adj_factor 前复权化（口径与旧快照逐位同源）→
#   物化到 <out_dir>/inputs/bars.<freq>.parquet 供引擎（引擎仍吃 parquet，内部环节）；
# ind：由策略 CONFIG["fin_sql"] 指定的衍生视图 SQL 现算（fin_ttm_ev/fin_share_ev 事件表
#   来自口径正本 fin_point_views.sql 的物化，新鲜度由 dblink.check_point_freshness 守门）。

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


def is_lake_spec(x: Any) -> bool:
    return isinstance(x, str) and x == "lake"


def _db_path(spec: str) -> tuple[str, str, str | None]:
    """kline 源目标解析（**形态感知**）→ (mode, target, data)；mode ∈ {"lake", "legacy"}。

    2026-09-29 冻结库迁 lake：
    - `spec == "kline"` → `dblink.bt_spec()`（权威 lake `ducklake_bt`；`STRATEGY_KLINE_DB` /
      `ADATA_DB_MODE=legacy` 可回落旧 `backtest_kline.duckdb`）；
    - `"kline:<路径>"` → 显式指定：`.duckdb` 结尾走旧单体库只读连接，其它视为 DuckLake 目录。

    存在性判据随形态走（legacy → 库文件；lake → 目录内 catalog.db）。
    """
    raw: str | None = None if spec == "kline" else spec.split(":", 1)[1].strip()
    if raw == "":
        raise BadArgs('kline 源须形如 "kline"、"kline:<DuckLake目录>" 或 "kline:<旧库.duckdb>"')
    mode, target, data = dblink.bt_spec(raw)
    if mode == "legacy":
        if not os.path.exists(target):
            raise BadArgs(f"冻结 K 线库单体文件不存在：{target}"
                          f"（旧库回滚/对拍用；建库脚本：工作区/预增池v2_B2回测_20260926/d_建冻结K线库.py）")
    elif not os.path.exists(target):
        raise BadArgs(
            f"冻结 K 线库 DuckLake catalog 不存在：{target}"
            f"（目录内须有 catalog.db + data\\；回滚可设 STRATEGY_KLINE_DB={dblink.BT_LEGACY}"
            f" 走旧单体库）")
    return mode, target, data


def _sha256(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def _ind_day_columns() -> list[str]:
    """ind_day 列名探测（只读）—— 形态由 dblink.ind_spec 解析，DuckLake / 旧单体库通用。"""
    from . import dblink

    con = duckdb.connect()
    try:
        dblink.attach_ind(con)
        cols = [d[0] for d in con.execute("SELECT * FROM ind.ind_day LIMIT 0").description]
    finally:
        con.close()
    if not cols:
        raise BadArgs(f"指标库缺 ind_day 表：{dblink.ind_spec()[1]}")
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
    from . import dblink
    from .universe import resolve as _resolve

    db_mode, db, db_data = _db_path(spec)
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
    ind_avail = _ind_day_columns()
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
        dblink.attach_bt(con, spec=(db_mode, db, db_data))   # 只读；别名仍是 kline（下游 SQL 用 kline.<表>）
        if ind_fields:
            dblink.attach_ind(con)          # 只读；默认 ducklake_ind，STRATEGY_IND_DB 可回落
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
        "source": "kline", "db": db, "db_mode": db_mode, "table": table, "freq": freq,
        "codes": len(codes), "rows": int(n), "rows_codes": int(nc),
        "ind_fields": ind_fields, "scaled_ind_fields": scale,
        "period": [p0, p1], "path": out, "sha256": _sha256(out),
    }
    if ind_fields:      # 指标列来源进产物元数据（回测可追溯"指标取自哪个库/形态"）
        meta["ind_mode"], meta["ind_target"] = dblink.ind_spec()[:2]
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

    db_mode, db, db_data = _db_path(spec)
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
        dblink.attach_bt(con, spec=(db_mode, db, db_data))   # 只读；别名仍是 kline（下游 SQL 用 kline.<表>）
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

    meta = {"source": "kline", "db": db, "db_mode": db_mode, "table": table, "win_days": win_days,
            "seed_pairs": int(len(s)), "rows": int(n), "rows_codes": int(nc),
            "path": out, "sha256": _sha256(out)}
    (dest / f"{Path(out).stem}.source.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return out, meta


# ---------------------------------------------------------------------------
# lake 直连源（2026-09-28）：bars 从业务层现场前复权化装配；ind 由策略 fin_sql 现算
# ---------------------------------------------------------------------------

_FIN_SQL_DIR = Path(__file__).parent / "fin_sql"


def lake_ind_sql(strat) -> str:
    """策略 CONFIG["fin_sql"] 指定的衍生视图 SQL 原文（含 CREATE OR REPLACE VIEW ind）。"""
    name = str((strat.config or {}).get("fin_sql") or "")
    if not name:
        raise BadArgs('bars="lake" 要求策略 CONFIG 声明 fin_sql（衍生视图 SQL 文件名）')
    path = _FIN_SQL_DIR / name
    if not path.exists():
        raise BadArgs(f"fin_sql 不存在：{path}")
    return path.read_text(encoding="utf-8")


def materialize_bars_lake(strat, out_dir: Path, *,
                          period: tuple[str | None, str | None] | None = None
                          ) -> tuple[str, dict]:
    """bars="lake"：业务层现场装配日线宽表（前复权化 + close_raw + d8）并物化 parquet。

    口径与旧快照 _export_base 逐字同源（÷期末因子 f_end；close_raw = 后复权 ÷ 当日因子）；
    数据版本锚 = bars 内最大交易日（进 meta，替代快照的"定格"复现语义）。
    返回 (path, meta)。"""
    from . import dblink
    from .universe import resolve as _resolve

    freq = str(strat.config.get("freq", "day"))
    if freq != "day":
        raise BadArgs(f'bars="lake" 当前仅支持 freq="day"（分钟直连待需求出现再加），得到 {freq!r}')

    spec_u = strat.config.get("universe") or []
    p = list(strat.config.get("period") or [])
    # 装配起点：CONFIG["bars_start"]（预热起点，如 pe_gap 的 250 日分位窗口）>
    # pl 传入 period[0] > CONFIG.period[0]。下单窗口裁剪由 pipeline 的 start/end 负责，
    # 与装配起点解耦（旧快照流程里"快照自 2022 起 / period 自 2024 起"的语义显式化）。
    if strat.config.get("bars_start"):
        p0 = str(strat.config["bars_start"])
    elif period and period[0]:
        p0 = str(period[0])
    else:
        p0 = str(p[0]) if p else "20220101"
    p1 = str(period[1]) if period and period[1] else (str(p[1]) if len(p) > 1 else "20991231")
    for v, nm in ((p0, "start"), (p1, "end")):
        if not (len(v) == 8 and v.isdigit()):
            raise BadArgs(f"period.{nm} 须为 8 位日期，得到 {v!r}")
    codes = _resolve(spec_u, p0, p1)["codes"]
    if not codes:
        raise BadArgs(f"池解析为空：{spec_u}（检查池名与区间）")

    d0, d1 = f"{p0[:4]}-{p0[4:6]}-{p0[6:]}", f"{p1[:4]}-{p1[4:6]}-{p1[6:]}"
    codes_lit = ",".join(_q(c) for c in codes)

    dest = Path(out_dir) / "inputs"
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / "tmp"
    tmp.mkdir(exist_ok=True)
    out = str(dest / f"bars.{freq}.parquet")

    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")   # 温和上限（硬约束 8）
    con.execute(f"SET temp_directory='{tmp}'")
    try:
        dblink.attach_biz(con)
        con.execute(f"""
        COPY (
          SELECT ts_code, time, strftime(time, '%Y%m%d') AS d8,
                 open, high, low, close, vol, amount, close_raw
          FROM (
            SELECT ts_code, trade_date AS time,
                   open  / f_end AS open,
                   high  / f_end AS high,
                   low   / f_end AS low,
                   close / f_end AS close,
                   vol, amount,
                   close / f0 AS close_raw
            FROM (
              SELECT d.*, f.adj_factor AS f0,
                     last_value(f.adj_factor) OVER (
                         PARTITION BY d.ts_code ORDER BY d.trade_date
                         ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING) AS f_end
              FROM biz.day_adj d
              JOIN biz.raw_adj_factor f
                ON f.ts_code = d.ts_code AND f.trade_date = strftime(d.trade_date, '%Y%m%d')
              WHERE d.ts_code IN ({codes_lit}) AND d.trade_date BETWEEN DATE '{d0}' AND DATE '{d1}'
            )
          )
          ORDER BY ts_code, time
        ) TO {_q(out)} (FORMAT PARQUET)
        """)
        n, nc, max_d = con.execute(
            f"SELECT count(*), count(DISTINCT ts_code), max(time) FROM read_parquet({_q(out)})"
        ).fetchone()
    finally:
        con.close()
    if not n:
        raise BadArgs(f"lake 装配为空：{spec_u} × [{p0}, {p1}]（检查池与区间）")

    meta = {
        "source": "lake", "freq": freq, "codes": len(codes), "rows": int(n),
        "rows_codes": int(nc), "period": [p0, p1],
        "data_version": str(max_d),          # 数据版本锚：bars 内最大交易日
        "path": out, "sha256": _sha256(out),
    }
    (dest / f"bars.{freq}.source.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return out, meta
