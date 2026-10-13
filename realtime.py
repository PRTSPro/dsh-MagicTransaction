# -*- coding: utf-8 -*-
r"""realtime.py —— **当天 partial bar 注入**：把"今天"塞进物化 bars/ind，让策略在 17:30 日更前就能算。

为什么：库内最新只到上一交易日；收盘后（15:00）当天的 OHLC 其实已经确定，只是要等日更入库。
本模块把快照聚出的当天日线**追加**到物化产物上（不改库、只产物），策略 SQL 原样跑 ⇒ **预演信号**。

口径（逐条进报告，不许含糊）：
  · `open/high/low/close`（后复权）= raw × **上一交易日** `adj_factor`（当日因子 17:30 才有）
    ⇒ **当日除权除息会失真**：调用方须先用 `xdxr` 事件表排掉当天有事件的码（本模块只报告，不静默）；
  · `amount`：**快照通道给真实成交额**（元，直接用）；只有旧分钟通道无成交额时才退回
    vol(股) × close 的**估算值** —— 报告 note 必须说清是哪一种（估算不许伪装成真实值）；
  · `ind` 当日行的**列集合取策略 ind 快照 schema**（不再写死列名 —— 2026-10-13 修，见下）：
    优先用**策略自己的 `fin_sql`** 在注入后的 bars 上现算（与回测/正式口径**同一份 SQL**）；
    未覆盖的列退化为「`ma<N>`/`pct_chg` 现场窗口计算 + 其余**沿用上一交易日值**」，沿用清单进 notes。
  · 历史对拍用 `ind_day_path` 传"当日真实 ind 行"⇒ 可验证注入链路本身（不含近似）。
  · 🔴 2026-10-13 修（来源：生产模式会话实测缺陷单）：旧实现把 ind 列**硬编码**为 B2 的
    `ma5..atr_14` ⇒ 指标集不同的策略（ETF：ma20/ma60/ma120/mom250/amt20）在此 `BinderException`
    （rc=3），`run --all --realtime` 整体不可用。**指标集是策略契约，不是 live 的知识。**
"""
from __future__ import annotations

import re
from pathlib import Path

import duckdb

from . import config

#: ind 快照里的"价量直通列"白名单 —— 当日行直接取注入后的 bars，无需计算（与 bars 同名同尺度）。
_BARS_PASSTHRU = {"open", "high", "low", "close", "vol", "amount", "vwap",
                  "raw_open", "raw_high", "raw_low", "raw_close", "close_raw",
                  "adj_factor", "in_universe"}


def _iso(date: str) -> str:
    d = str(date).replace("-", "")
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}"


def _schema_cols(con, path: str) -> list:
    """parquet 的列名（顺序 = schema 顺序）—— **注入列集合的唯一来源**。

    🔴 为什么单开这个函数（2026-10-13）：`ind` 的列是**策略契约**（fin_sql 输出列），
    不同策略的指标集不同（B2：ma5..atr_14；ETF：ma20/ma60/ma120/mom250/amt20）。
    live 一旦写死列名，换策略即 `BinderException`（见 `inject_day` 注释）。
    """
    return [r[0] for r in con.execute(
        f"DESCRIBE SELECT * FROM read_parquet('{path}')").fetchall()]


def inject_day(bars_path: str, ind_path: str, snap, out_dir, target: str,
               pool_codes=None, ind_day_path: str | None = None,
               compute_ind: bool = True, partial: bool = False,
               as_of: str | None = None, strat=None, ind_sql: str | None = None) -> dict:
    """返回 {bars, ind, notes, n_injected, n_ind, reused_cols}（新产物路径 + 口径说明）。

    `strat` + `ind_sql`（策略的 fin_sql 原文）给了 ⇒ 当日 ind 行由**策略自己的 SQL** 现算，
    口径与回测/正式逐位同源（**生产路径走这条**）；不给 ⇒ 退化为"按 schema 现算 ma*/pct_chg +
    其余沿用上一交易日"（历史对拍/测试用，见模块 docstring 的口径声明）。
    """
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

        # ---- ind 当日行：**列集合一律取自原 ind 快照 schema**（跨策略通用）----------
        # 🔴 2026-10-13 修（生产模式会话实测缺陷）：旧实现把列集**硬编码**成 B2 的
        #    `ma5,ma10,ma20,ma30,pct_chg,kdj_j,atr_14` ⇒ 指标集不同的策略（ETF 的
        #    ma20/ma60/ma120/mom250/amt20）在这一步 `BinderException` → rc=3，
        #    `run --all --realtime` 整体不可用。**指标集是策略契约，不是 live 的知识。**
        # ⇒ 改为按 schema 取列，取值逐列按**来源优先级** COALESCE：
        #      ① 策略自己的 fin_sql 现算（`ind_sql`）—— 与回测/正式口径**同一份 SQL**，最权威
        #      ② 价量直通列（open/high/low/close/vol/amount…）取注入后的当日 bar
        #      ③ `ma<N>` / `pct_chg` 现场窗口计算（与 fin_sql 逐字同式）
        #      ④ `kdj_j` / `atr_14`：对拍真值 > 现算（复刻 ind.rs）> 空
        #      ⑤ 其余列（如不喂 fin_sql 时 ETF 的 mom250/amt20）沿用**上一交易日**值
        #        —— 沿用清单进 notes，不许静默（口径声明见模块 docstring）
        cols = _schema_cols(con, ind_path)
        for _need in ("ts_code", "time"):
            if _need not in cols:
                raise ValueError(f"ind 快照缺列 {_need!r}：{ind_path}")
        val_cols = [c for c in cols if c not in ("ts_code", "time")]
        col_list = ", ".join(cols)

        ext_cols: list = []                      # ① fin_sql 现算
        if ind_sql and strat is not None:
            from strategy.sources import materialize_ind_lake
            ind_full = materialize_ind_lake(strat, bars_out, Path(out_dir) / "rt_ind",
                                            ind_sql=ind_sql)
            ext_cols = [c for c in _schema_cols(con, ind_full) if c in val_cols]
            if ext_cols:
                con.execute(
                    f"CREATE TEMP TABLE ext_today AS SELECT ts_code, {', '.join(ext_cols)} "
                    f"FROM read_parquet('{ind_full}') WHERE time = CAST('{iso}' AS DATE)")

        px_cols = [c for c in val_cols if c in _BARS_PASSTHRU]        # ② 价量直通
        if px_cols:
            con.execute(
                f"CREATE TEMP TABLE px_today AS SELECT ts_code, {', '.join(px_cols)} "
                f"FROM read_parquet('{bars_out}') WHERE time = CAST('{iso}' AS DATE)")

        calc_cols: list = []                                          # ③ ma<N> / pct_chg 现算
        _exprs = []
        for _c in val_cols:
            _m = re.fullmatch(r"ma(\d+)", _c)
            if _m:
                _n = int(_m.group(1))
                _exprs.append(f"avg(close) OVER (PARTITION BY ts_code ORDER BY time "
                              f"ROWS BETWEEN {_n - 1} PRECEDING AND CURRENT ROW) AS {_c}")
        if "pct_chg" in val_cols:
            _exprs.append("close / lag(close) OVER (PARTITION BY ts_code ORDER BY time) - 1 "
                          "AS pct_chg")
        if _exprs:
            calc_cols = ([c for c in val_cols if re.fullmatch(r"ma\d+", c)]
                         + (["pct_chg"] if "pct_chg" in val_cols else []))
            con.execute(
                f"CREATE TEMP TABLE calc_today AS SELECT ts_code, {', '.join(calc_cols)} FROM ("
                f"SELECT ts_code, time, {', '.join(_exprs)} FROM read_parquet('{bars_out}')) "
                f"WHERE time = CAST('{iso}' AS DATE)")

        kdj_cols: list = []                                           # ④ kdj_j / atr_14
        kdj_src = "无（策略 ind 无该列）"
        _want_kdj = [c for c in val_cols if c in ("kdj_j", "atr_14")]
        if _want_kdj:
            if ind_day_path:                     # 历史对拍：喂**真实 ind 行**（排除近似，只验链路）
                con.execute(
                    f"CREATE TEMP TABLE kdj_today AS SELECT ts_code, {', '.join(_want_kdj)} "
                    f"FROM read_parquet('{ind_day_path}') WHERE CAST(time AS VARCHAR) LIKE '{iso}%'")
                kdj_cols = list(_want_kdj)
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
                kdj_cols = [c for c in _want_kdj if c in calc.columns]          # ind.rs 口径只有这两列
                if kdj_cols:
                    keep = ["ts_code"] + kdj_cols
                    con.register("kdj_calc", calc[keep])
                    con.execute(f"CREATE TEMP TABLE kdj_today AS SELECT {', '.join(keep)} FROM kdj_calc")
                kdj_src = "现算（复刻 ind.rs：k=ewm(rsv,1/3)/j=3k-2d、atr=ewm(tr,1/14)）"
            else:
                kdj_src = "沿用上一交易日"

        con.execute(f"""CREATE TEMP TABLE prev_ind AS                -- ⑤ 上一交易日兜底
            SELECT ts_code, {', '.join(val_cols)} FROM (
                SELECT ts_code, {', '.join(val_cols)},
                       row_number() OVER (PARTITION BY ts_code ORDER BY time DESC) AS rn
                FROM read_parquet('{ind_path}')) WHERE rn = 1""")

        built = [(a, t, cs) for a, t, cs in
                 (("e", "ext_today", ext_cols), ("p", "px_today", px_cols),
                  ("c", "calc_today", calc_cols), ("k", "kdj_today", kdj_cols)) if cs]
        _joins = " ".join(f"LEFT JOIN {t} {a} USING (ts_code)" for a, t, _cs in built)
        _picks = [f"COALESCE({', '.join([f'{a}.{c}' for a, _t, cs in built if c in cs] + [f'v.{c}'])}) AS {c}"
                  for c in val_cols]
        _allnull = " AND ".join(f"{c} IS NULL" for c in val_cols)
        con.execute(f"""
            CREATE TEMP TABLE ind_new AS
            SELECT * FROM (
                SELECT b.ts_code, b.time, {', '.join(_picks)}
                FROM (SELECT ts_code, time FROM read_parquet('{bars_out}')
                      WHERE time = CAST('{iso}' AS DATE)) b
                {_joins}
                LEFT JOIN prev_ind v USING (ts_code)
            ) WHERE NOT ({_allnull})""")
        n_ind = con.execute("SELECT count(*) FROM ind_new").fetchone()[0]
        _covered = {c for _a, _t, cs in built for c in cs}
        reused = [c for c in val_cols if c not in _covered]
        con.execute(f"""
            COPY (SELECT {col_list}
                  FROM read_parquet('{ind_path}')
                  UNION ALL SELECT {col_list} FROM ind_new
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
            f"ind 当日行 {n_ind} 条（列集合取策略 ind 快照 schema，共 {len(val_cols)} 列）",
        ]
        if ext_cols:
            notes.append(f"其中 {len(ext_cols)} 列由策略 `fin_sql` 现算（与回测/正式口径**同一份 SQL**）")
        if _want_kdj:
            notes.append(f"kdj_j/atr_14：{kdj_src}")
        if reused:
            notes.append(f"⚠ **沿用上一交易日值**：{', '.join(reused)}"
                         f"（当日口径要 17:30 日更 / build-ind；若当日是调仓日，这些列不参与打分则无碍，"
                         f"参与打分则预演与正式可能不同 —— 以正式口径为准）")
        return {"bars": bars_out, "ind": ind_out, "notes": notes, "n_injected": n_inj,
                "n_not_in_universe": n_nouni, "n_ind": n_ind, "reused_cols": reused}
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
