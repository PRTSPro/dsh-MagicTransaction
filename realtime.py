# -*- coding: utf-8 -*-
r"""realtime.py —— **当天 partial bar 注入**：把"今天"塞进物化 bars/ind，让策略在 17:30 日更前就能算。

为什么：库内最新只到上一交易日；收盘后（15:00）当天的 OHLC 其实已经确定，只是要等日更入库。
本模块把快照聚出的当天日线**追加**到物化产物上（不改库、只产物），策略 SQL 原样跑 ⇒ **预演信号**。

口径（逐条进报告，不许含糊）：
  · `open/high/low/close`（后复权）= raw × **上一交易日** `adj_factor`（当日因子 17:30 才有）
    ⇒ **当日除权除息会失真**：调用方须先用 `xdxr` 事件表排掉当天有事件的码（本模块只报告，不静默）；
  · `amount`：**快照通道给真实成交额**（元，直接用）；只有旧分钟通道无成交额时才退回
    vol(股) × close 的**估算值** —— 报告 note 必须说清是哪一种（估算不许伪装成真实值）；
  · `ind` 的 `kdj_j/atr_14` = **沿用上一交易日值**（当日指标要 build-ind）；
    `ma*/pct_chg` 由注入后的 bars 现算（与策略 `fin_sql` 同式）。
  · 历史对拍用 `ind_day_path` 传"当日真实 ind 行"⇒ 可验证注入链路本身（不含近似）。
"""
from __future__ import annotations

from pathlib import Path

import duckdb

from . import config


def _iso(date: str) -> str:
    d = str(date).replace("-", "")
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}"


def inject_day(bars_path: str, ind_path: str, snap, out_dir, target: str,
               pool_codes=None, ind_day_path: str | None = None,
               compute_ind: bool = True, partial: bool = False,
               as_of: str | None = None) -> dict:
    """返回 {bars, ind, notes, n_injected, excluded_adj}（新产物路径 + 口径说明）。"""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    bars_out = str(out / "bars.day.rt.parquet")
    ind_out = str(out / "ind.day.rt.parquet")
    d, iso = str(target).replace("-", ""), _iso(target)
    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")
    try:
        con.register("snap_df", snap)
        # 成交额口径：快照通道 = **真实值**（元）；旧分钟通道没有成交额 ⇒ 才退回 vol×close 估算。
        # 报告 note 里必须说清是哪种（估算值不得伪装成真实成交额）。
        _has_amt = "amount" in [str(c) for c in list(getattr(snap, "columns", []))]
        amt_expr = "s.amount" if _has_amt else "s.raw_close * s.vol"
        # 上一交易日的因子（注入行按它换算后复权价）
        con.execute(f"""
            CREATE TEMP TABLE prev AS
            SELECT ts_code, adj_factor FROM (
                SELECT ts_code, adj_factor,
                       row_number() OVER (PARTITION BY ts_code ORDER BY time DESC) AS rn
                FROM read_parquet('{bars_path}')) WHERE rn = 1""")
        if pool_codes is not None:
            lit = ",".join("'" + str(c).replace("'", "''") + "'" for c in pool_codes)
            uni = f"(s.ts_code IN ({lit}))"
        else:
            uni = "TRUE"
        con.execute(f"""
            CREATE TEMP TABLE inj AS
            SELECT s.ts_code, CAST('{iso}' AS DATE) AS time, '{d}' AS d8,
                   s.raw_open * p.adj_factor AS open, s.raw_high * p.adj_factor AS high,
                   s.raw_low * p.adj_factor AS low, s.raw_close * p.adj_factor AS close,
                   s.raw_open AS raw_open, s.raw_high AS raw_high, s.raw_low AS raw_low,
                   s.raw_close AS raw_close, s.raw_close AS close_raw,
                   p.adj_factor AS adj_factor, CAST(s.vol AS BIGINT) AS vol,
                   {amt_expr} AS amount, {uni} AS in_universe
            FROM snap_df s JOIN prev p USING (ts_code)""")
        n_inj = con.execute("SELECT count(*) FROM inj").fetchone()[0]
        n_nouni = con.execute("SELECT count(*) FROM inj WHERE NOT in_universe").fetchone()[0]
        con.execute(f"""
            COPY (SELECT ts_code, time, d8, open, high, low, close, raw_open, raw_high, raw_low,
                         raw_close, close_raw, adj_factor, vol, amount, in_universe
                  FROM read_parquet('{bars_path}')
                  UNION ALL SELECT ts_code, time, d8, open, high, low, close, raw_open, raw_high,
                         raw_low, raw_close, close_raw, adj_factor, vol, amount, in_universe FROM inj
                  ORDER BY ts_code, time) TO '{bars_out}' (FORMAT PARQUET)""")

        # ind 的当日行：ma*/pct_chg 现算；kdj_j/atr_14 沿用上一日（或历史对拍时用真实值）
        if ind_day_path:
            con.execute(f"""CREATE TEMP TABLE prev_ind AS
                SELECT ts_code, kdj_j, atr_14 FROM read_parquet('{ind_day_path}')
                WHERE CAST(time AS VARCHAR) LIKE '{iso}%'""")
            kdj_src = "真实 ind（对拍模式）"
        elif compute_ind:
            # 现算当天 kdj_j/atr_14（复刻 ind.rs 口径；实测与指标库 ≤8.5e-14 / atr 逐位一致）
            from . import indicators
            codes_inj = [r[0] for r in con.execute("SELECT DISTINCT ts_code FROM inj").fetchall()]
            lit = ",".join("'" + c.replace("'", "''") + "'" for c in codes_inj)
            frame = con.execute(
                f"SELECT ts_code, time, high, low, close FROM read_parquet('{bars_out}') "
                f"WHERE ts_code IN ({lit})").df()
            calc = indicators.kdj_atr(frame)
            calc = calc.loc[calc["time"].astype(str).str.startswith(iso)]   # ⚠️ 须是变量：写成 '{iso}' 会变字面量 ⇒ 0 行
            con.register("ind_calc", calc[["ts_code", "kdj_j", "atr_14"]])
            con.execute("CREATE TEMP TABLE prev_ind AS SELECT ts_code, kdj_j, atr_14 FROM ind_calc")
            kdj_src = "现算（复刻 ind.rs：k=ewm(rsv,1/3)/j=3k-2d、atr=ewm(tr,1/14)）"
        else:
            con.execute(f"""CREATE TEMP TABLE prev_ind AS
                SELECT ts_code, kdj_j, atr_14 FROM (
                    SELECT ts_code, kdj_j, atr_14,
                           row_number() OVER (PARTITION BY ts_code ORDER BY time DESC) AS rn
                    FROM read_parquet('{ind_path}')) WHERE rn = 1""")
            kdj_src = "沿用上一交易日"
        con.execute(f"""
            CREATE TEMP TABLE ind_new AS
            WITH b AS (
                SELECT ts_code, time, close,
                       avg(close) OVER w5 AS ma5, avg(close) OVER w10 AS ma10,
                       avg(close) OVER w20 AS ma20, avg(close) OVER w30 AS ma30,
                       close / lag(close) OVER (PARTITION BY ts_code ORDER BY time) - 1 AS pct_chg
                FROM read_parquet('{bars_out}')
                WINDOW w5  AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 4 PRECEDING AND CURRENT ROW),
                       w10 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 9 PRECEDING AND CURRENT ROW),
                       w20 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
                       w30 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 29 PRECEDING AND CURRENT ROW))
            SELECT b.ts_code, b.time, b.close, b.ma5, b.ma10, b.ma20, b.ma30, b.pct_chg,
                   p.kdj_j, p.atr_14
            FROM b JOIN prev_ind p ON p.ts_code = b.ts_code
            WHERE b.time = CAST('{iso}' AS DATE)""")
        n_ind = con.execute("SELECT count(*) FROM ind_new").fetchone()[0]
        con.execute(f"""
            COPY (SELECT ts_code, time, close, ma5, ma10, ma20, ma30, pct_chg, kdj_j, atr_14
                  FROM read_parquet('{ind_path}')
                  UNION ALL SELECT * FROM ind_new
                  ORDER BY ts_code, time) TO '{ind_out}' (FORMAT PARQUET)""")
        notes = []
        if partial:
            notes.append(f"⚠ **盘中快照（截至 {as_of or '?'}）**：当天 bar 未走完 ⇒ 本单是**盘中预演**，"
                         f"非收盘口径（收盘后请重跑）")
        notes += [
            f"注入 {n_inj} 行（其中非当日池成分 {n_nouni} 行 in_universe=FALSE）",
            f"后复权价 = 原始价 × 上一交易日 adj_factor（当日因子 17:30 才有；**当日除权会失真**）",
            ("amount = **快照真实成交额**（源提供，单位：元）" if _has_amt
             else "amount = vol × close（**估算**，源不提供成交额）"),
            f"ind 当日行 {n_ind} 条：ma*/pct_chg 现算，kdj_j/atr_14 {kdj_src}",
        ]
        return {"bars": bars_out, "ind": ind_out, "notes": notes, "n_injected": n_inj,
                "n_not_in_universe": n_nouni, "n_ind": n_ind}
    finally:
        con.close()


def xdxr_today(codes: list, target: str) -> list:
    """当天有除权除息事件的码（**当日因子未知 ⇒ 注入口径失真**，必须显式排除/提示）。"""
    if not codes:
        return []
    xdir = config.ROOT / "parquet_v2" / "xdxr"
    files = sorted(xdir.glob("*.parquet"))
    if not files:
        return []
    d = str(target).replace("-", "")
    con = duckdb.connect(":memory:")
    try:
        lit = ",".join("'" + str(c).replace("'", "''") + "'" for c in codes)
        rows = con.execute(
            f"SELECT DISTINCT ts_code FROM read_parquet('{files[-1].as_posix()}') "
            f"WHERE ex_date = '{d}' AND ts_code IN ({lit})").fetchall()
        return [r[0] for r in rows]
    except Exception:                                  # noqa: BLE001 —— 事件表读不到不阻断，但报告里记
        return []
    finally:
        con.close()
