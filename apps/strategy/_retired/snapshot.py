# -*- coding: utf-8 -*-
r"""快照导出（strategy snapshot）—— 回测数据定格的统一入口（2026-09-25 固化，取代工作区一次性脚本）。

🔴 **已退役（2026-09-28 直连改造；2026-11-11 移入 `_retired/`，DEF-20261110-36）**：
本模块造的基础层是**前复权**，与双视图消费侧（后复权信号 + 原始价撮合）口径不一致；
生产回测一律用 `CONFIG.bars="lake"`。保留它只为**复现历史快照产物**，且只能经
`python -m strategy snapshot --i-know` 走到（缺省 rc=2，见 `cli._snapshot`）。

三层契约（2026-09-25 架构讨论定稿）：事实层管真（原始凭证）、业务层管稳（后复权物化）、
快照管用（按消费场景现场缩放）。本模块把"缩放"从各工作区临时脚本收编为体系内正式命令：

  基础层（bars）= 行情定格，几乎不变：
      day_adj（后复权）JOIN raw_adj_factor → 前复权化 OHLC（÷该码期末因子，B2 正本）
      + close_raw（真实价 = 后复权 ÷ 当日因子，市值/PE 等绝对值口径的原料）
      + d8（8 位日期串，与 tushare 公告日同构 —— 字节序安全的事件对齐键）
  衍生层（ind）= 口径常变的派生列，与基础层分离（改口径只重写小文件）：
      由 --fin-sql 插件定义（任意 SELECT），运行时挂财务库 AS fin2（ducklake_fin，2026-09-29 迁 lake）

fin-sql 占位符（显式 replace，不用 str.format —— SQL 中的 {} 不受影响）：
      {codes} → '600519.SH','000001.SZ',…   {start}/{end} → 8 位日期
      {bars}  → 基础层 parquet 路径（正斜杠，可 read_parquet 直查）
  输出要求：首列 ts_code、次列 time（DATE，与基础层对齐键）；行数可少于基础层
  （策略侧 SQL 用 LEFT JOIN ind 兜底，缺行 = 衍生列 NULL = 信号安全置 0）。

用法：
  python -m strategy snapshot --pool pool:csi800_mainboard \
      --start 20220101 --end 20260828 --out base.parquet \
      [--ind-out ind.parquet --fin-sql f.sql] [--limit N] [--manifest m.json] [--json]

既有实例迁移：工作区\策略层设计_20260923\_export_b2_snapshot.py（B2）、
工作区\市盈回归策略_20260925\_02_导出快照.py（pe_gap）→ 本模块 + fin_sql\pe_gap.sql。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any

import duckdb

from .. import dblink
from ..errors import BadArgs

# 财务库：2026-09-29 由单体 financial.duckdb 迁入 DuckLake（ducklake_fin）。
# 2026-09-30 CLI 审计 P1-2：原先直连已删除的 financial.duckdb → rc=3
# "Cannot open database ... database does not exist"；改走统一挂载层 dblink.attach_fin
# （内含 lake/legacy 形态回落，与策略层其余消费口径一致）。


def _connect_biz():
    """业务层(DuckLake)只读连接:USE biz 后表名无前缀(2026-09-28 切换)"""
    con = duckdb.connect()
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute("ATTACH 'ducklake:sqlite:E:/A-data/ducklake/catalog.db' AS biz "
                "(DATA_PATH 'E:/A-data/ducklake/data', READ_ONLY)")
    con.execute("USE biz")
    return con


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _qcodes(codes: list[str]) -> str:
    return ",".join(f"'{c}'" for c in codes)


def _validate_period(start: str, end: str) -> None:
    for name, v in (("start", start), ("end", end)):
        if not (len(v) == 8 and v.isdigit()):
            raise BadArgs(f"--{name} 须为 8 位日期（YYYYMMDD），得到 {v!r}")
    if start > end:
        raise BadArgs(f"--start {start} 晚于 --end {end}")


def _export_base(biz: duckdb.DuckDBPyConnection, codes: list[str],
                 start: str, end: str, out: str) -> int:
    """基础层：前复权化 OHLC + close_raw + d8。返回行数（含守恒校验）。"""
    d0, d1 = f"{start[:4]}-{start[4:6]}-{start[6:]}", f"{end[:4]}-{end[4:6]}-{end[6:]}"
    lst = _qcodes(codes)
    n_px = biz.execute(
        f"SELECT count(*) FROM day_adj WHERE ts_code IN ({lst}) "
        f"AND trade_date BETWEEN DATE '{d0}' AND DATE '{d1}'").fetchone()[0]
    biz.execute(f"""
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
          FROM day_adj d
          JOIN raw_adj_factor f
            ON f.ts_code = d.ts_code AND f.trade_date = strftime(d.trade_date, '%Y%m%d')
          WHERE d.ts_code IN ({lst}) AND d.trade_date BETWEEN DATE '{d0}' AND DATE '{d1}'
        )
      )
      ORDER BY ts_code, time
    ) TO '{out}' (FORMAT PARQUET)
    """)
    n_out = duckdb.connect().execute(
        f"SELECT count(*) FROM read_parquet('{out}')").fetchone()[0]
    if n_out != n_px:
        raise BadArgs(f"基础层行数不守恒：day_adj={n_px:,} 导出={n_out:,}"
                      f"（前复权化 join 丢失，勿使用该快照）")
    return n_out


def _export_ind(con: duckdb.DuckDBPyConnection, fin_sql_path: str, bars_path: str,
                codes: list[str], start: str, end: str, out: str) -> dict[str, Any]:
    """衍生层：fin-sql 插件（显式 replace 占位符）→ parquet。"""
    with open(fin_sql_path, encoding="utf-8") as f:
        sql = f.read()
    for k, v in (("{codes}", _qcodes(codes)), ("{start}", start), ("{end}", end),
                 ("{bars}", bars_path.replace("\\", "/"))):
        sql = sql.replace(k, v)
    con.execute(f"""
    COPY ({sql}) TO '{out}' (FORMAT PARQUET)
    """)
    # schema 校验：首列 ts_code、次列 time(DATE)
    schema = duckdb.connect().execute(
        f"DESCRIBE SELECT * FROM read_parquet('{out}')").fetchall()
    names = [r[0] for r in schema]
    if names[:2] != ["ts_code", "time"]:
        raise BadArgs(f"fin-sql 输出前两列须为 ts_code, time（得到 {names[:3]}）")
    if schema[1][1].upper() != "DATE":
        raise BadArgs(f"fin-sql 输出 time 列须为 DATE 类型（得到 {schema[1][1]}）")
    rows = duckdb.connect().execute(
        f"SELECT count(*), count(DISTINCT ts_code) FROM read_parquet('{out}')").fetchone()
    return {"path": out, "rows": int(rows[0]), "codes": int(rows[1]),
            "columns": names[2:]}


def run_snapshot(*, spec: list[str], start: str, end: str, out: str,
                 ind_out: str | None = None, fin_sql: str | None = None,
                 limit: int = 0, manifest_path: str | None = None) -> dict[str, Any]:
    """快照导出主入口（CLI 与测试共用）。返回 envelope data。"""
    _validate_period(start, end)
    if (ind_out is None) != (fin_sql is None):
        raise BadArgs("--ind-out 与 --fin-sql 必须成对给出（衍生层两件套）")
    out = os.fspath(out)
    if os.path.exists(out):
        raise BadArgs(f"--out 已存在，拒绝覆盖（快照即版本，重导请改名或先删）：{out}")

    from ..universe import resolve
    res = resolve(spec, start, end)
    codes = res["codes"][:limit] if limit else res["codes"]
    if not codes:
        raise BadArgs(f"池解析为空：{spec}（检查池名与区间）")

    t0 = time.perf_counter()
    biz = _connect_biz()
    try:
        # 资源纪律（2026-09-27，AGENTS.md 硬约束 8）：温和上限 + 溢写目录；
        # 遗留快照路径勿再抄历史 14GB 惯例（交互机 32GB 会被顶满）
        biz.execute("PRAGMA memory_limit='4GB'")
        biz.execute("PRAGMA threads=4")
        _tmp = os.path.join(os.path.dirname(out) or ".", "_snapshot_tmp")
        os.makedirs(_tmp, exist_ok=True)
        biz.execute(f"PRAGMA temp_directory='{_tmp}'")
        base_rows = _export_base(biz, codes, start, end, out)
        ind_info: dict[str, Any] | None = None
        if fin_sql:
            dblink.attach_fin(biz)
            ind_info = _export_ind(biz, fin_sql, out, codes, start, end,
                                   os.fspath(ind_out))  # type: ignore[arg-type]
    finally:
        biz.close()

    seconds = round(time.perf_counter() - t0, 1)
    data: dict[str, Any] = {
        "base": {"path": out, "rows": base_rows, "codes": len(codes),
                 "sha256": _sha256(out)},
        "spec": spec, "period": [start, end], "seconds": seconds,
        "members": res["members"],
    }
    if ind_info:
        ind_info["sha256"] = _sha256(ind_info["path"])
        data["ind"] = ind_info
    if manifest_path is None:
        manifest_path = os.path.splitext(out)[0] + "_manifest.json"
    with open(manifest_path, "w", encoding="utf-8", newline="") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    data["manifest"] = manifest_path
    return data
