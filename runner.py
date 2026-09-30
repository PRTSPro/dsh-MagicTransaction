"""策略运行器 —— signals(ctx) → 决策序列（借 qlib 的信号/决策解耦，方案 §3.2）。

职责边界：
- **信号**：策略代码 + ctx 向量化原语（Python，研究迭代快）；
- **决策序列**：本模块把信号映射为 buy/sell/hold 事件（边沿触发，用 shift(1) 向后看，防前视）；
- **撮合**：**不在这里** —— 阶段 3 由 Rust 撮合层消费本模块的输出（lot 账本/T+1/约束/费用全走 sim_core 口径）。

输出（阶段 3 撮合层的输入契约）：
    DataFrame[ts_code, time, signal, action, note]
    action ∈ {buy, sell, hold}；qty/资金分配由撮合层按 CONFIG.sizing 决定。
"""
from __future__ import annotations

import os
import time
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from .ctx import SqlSignal, StrategyContext
from .errors import BadArgs
from .loader import LoadedStrategy

__all__ = ["run", "run_to_parquet"]


def run(
    strategy: LoadedStrategy,
    bars: "pd.DataFrame | str | os.PathLike",
    ind: "pd.DataFrame | str | os.PathLike | None" = None,
) -> pd.DataFrame:
    """执行策略信号，返回决策序列（含 hold 行，便于调试与落盘）。

    bars 支持 **parquet 快照路径（推荐，零中转，方案 §4.4）** 或 DataFrame；
    若策略全程用 ctx.sql()，parquet 路径不会物化到内存。
    """
    ctx = StrategyContext(
        bars, ind, freq=str(strategy.config["freq"]), requires=strategy.requires
    )

    # 执行信号（受限命名空间里加载的纯函数 + 向量化数据）
    try:
        raw = strategy.signals(ctx)
    except BadArgs:
        raise
    except Exception as e:
        raise BadArgs(f"signals(ctx) 执行失败：{type(e).__name__}: {e}") from e

    sig = _normalize_signal(raw, ctx.row_count(), ctx)

    # 边沿(0→1/1→0)必须在**时间序**上算：bars 原序不保证 (code,time) 序 ——
    # 2026-09-24 B2 对拍抓到：乱序下 groupby.shift 的"前一行"不是前一交易日，产生假边沿。
    _b = ctx.bars()[["ts_code", "time"]].reset_index(drop=True)
    _ord_t = _b.sort_values(["ts_code", "time"], kind="stable").index        # 时间序位置
    _back = pd.Series(np.arange(len(_b)), index=_ord_t).sort_index()         # 时间序 → 原序 映射
    sig_t = sig.loc[_ord_t].reset_index(drop=True)

    if strategy.decide is not None:
        try:
            out = strategy.decide(ctx, sig_t)
        except Exception as e:
            raise BadArgs(f"decide(ctx, sig) 执行失败：{type(e).__name__}: {e}") from e
        if not isinstance(out, pd.DataFrame) or "action" not in out.columns:
            raise BadArgs("decide(ctx, sig) 须返回带 action 列的 DataFrame")
        out = out.reset_index(drop=True)
    else:
        # 时间序下的 code 序列(与 sig_t 同构造方式):分组边沿防跨标的串扰(P0-6)
        out = _edges_to_actions(sig_t, _b["ts_code"].loc[_ord_t].reset_index(drop=True))
    # 结果回 bars 原序（契约：按位置对齐）
    sig = sig_t.loc[_back.to_numpy()].reset_index(drop=True)
    out = out.loc[_back.to_numpy()].reset_index(drop=True)

    # 与信号严格同源同序：取自 ctx.bars()（勿用无 ORDER BY 的 SQL —— 多标的下返回序不稳，
    # 2026-09-24 B2 迁移对拍抓到过按位置 concat 全错位）。
    base = ctx.bars()[["ts_code", "time"]].reset_index(drop=True)
    res = pd.concat([base,
                     sig.rename("signal").reset_index(drop=True),
                     out.reset_index(drop=True)], axis=1)
    if "note" not in res.columns:
        res["note"] = ""
    return res[["ts_code", "time", "signal", "action", "note"]]


def _normalize_signal(raw: Any, n: int, ctx: StrategyContext) -> pd.Series:
    """信号归一为长度 n、值域 {0,1} 的整型 Series（越界/长度错 → bad_args）。"""
    if isinstance(raw, pd.DataFrame):
        if "signal" in raw.columns:
            raw = raw["signal"]
        elif raw.shape[1] == 1:
            raw = raw.iloc[:, 0]
        else:
            raise BadArgs("signals(ctx) 返回 DataFrame 时须含 signal 列（或单列）")
    if not isinstance(raw, (pd.Series, pd.DataFrame, np.ndarray, list)):
        raise BadArgs(f"signals(ctx) 须返回 Series/array，得到 {type(raw).__name__}")

    s = pd.Series(np.asarray(raw).reshape(-1), name="signal")
    if len(s) != n:
        raise BadArgs(f"信号长度 {len(s)} != bars 行数 {n}（信号须与 bars 同序对齐）")
    if s.isna().any():
        raise BadArgs("信号含 NaN（策略需自行填 0：如预热期用 .fillna(0)）")
    vals = set(pd.unique(s.astype(np.int64) if np.isclose(s % 1, 0).all() else s))
    if not vals.issubset({0, 1}):
        raise BadArgs(f"信号值域须为 {{0,1}}，出现：{sorted(vals)[:6]}（一期不支持做空 -1）")
    return s.astype(np.int64).reset_index(drop=True)


def _edges_to_actions(sig: pd.Series, codes: "pd.Series | None" = None) -> pd.DataFrame:
    """缺省映射：0→1 边沿 = buy、1→0 边沿 = sell、其余 hold（shift(1) 只向后看）。

    多标的必须传 codes（与 sig 同序同 index）：按标的分组算边沿——整列 shift 会让
    后一标的的首行继承前一标的的末行信号，产生幻影买卖单（2026-09-26 审查 P0-6；
    SQL 路 run_to_parquet 的 lag OVER (PARTITION BY ts_code) 一直是正确口径）。"""
    if codes is None:
        prev = sig.shift(1)
    else:
        prev = sig.groupby(codes.reset_index(drop=True)).shift(1)
    prev = prev.fillna(0).astype(np.int64)
    action = np.where((sig == 1) & (prev == 0), "buy",
              np.where((sig == 0) & (prev == 1), "sell", "hold"))
    return pd.DataFrame({"action": action, "note": ""})


def run_to_parquet(
    strategy: LoadedStrategy,
    bars: "str | os.PathLike",
    out: "str | os.PathLike",
    ind: "pd.DataFrame | str | os.PathLike | None" = None,
    ind_sql: str | None = None,
) -> dict:
    """全量链路（方案 §4：决策序列 = parquet）：信号 SQL + 边沿动作 + 输出，一条 DuckDB 语句完成。

    **零 pandas 中转** —— 全市场 30min 实测：pandas 链路 62s（信号 .df() 41.5s +
    base 17.6s），本链路预期回到原生窗口量级（~22s，count-only 参照 21.7s）。
    ind_sql（2026-09-28 直连改造）：衍生视图 SQL 原文，与 ind 互斥（直连模式）。

    要求：strategy.signals 必须返回 ctx.sql_signal(...) 声明的 SQL（输出
    ts_code/time/signal 三列）。返回 {path, rows, seconds}。
    """
    bars_path = os.fspath(bars)
    out_path = os.fspath(out)
    ctx = StrategyContext(
        bars_path, ind, freq=str(strategy.config["freq"]),
        requires=strategy.requires, ind_sql=ind_sql,
    )
    try:
        sig = strategy.signals(ctx)
    except BadArgs:
        raise
    except Exception as e:
        raise BadArgs(f"signals(ctx) 执行失败：{type(e).__name__}: {e}") from e
    if not isinstance(sig, SqlSignal):
        raise BadArgs(
            "run_to_parquet 要求 signals(ctx) 返回 ctx.sql_signal(...)（全量零中转）；"
            "pandas 链路请用 run()")

    # 策略 SQL → 边沿动作（lag 只向后看，防前视）→ 直接 COPY，全程不进 pandas
    con = ctx._duck()  # noqa: SLF001 — 复用 ctx 的视图与连接
    # 可选 qty 列（manage 契约 v2）：信号 SQL 输出 qty 即直通（买入显式股数）；缺列写 NULL
    try:
        cols = [r[0] for r in con.execute(
            f"SELECT column_name FROM (DESCRIBE ({sig.sql}))").fetchall()]
    except duckdb.Error as e:
        raise BadArgs(f"信号 SQL 无法编译：{e}") from e
    qty_expr = "qty" if "qty" in cols else "NULL::BIGINT"
    # 可选 prio 列（契约 v3，2026-09-29）：信号 SQL 输出 prio 即直通（深度选股排序键）
    prio_expr = "prio" if "prio" in cols else "NULL::DOUBLE"
    full = f"""
    COPY (
      SELECT ts_code, time, signal,
             CASE WHEN signal = 1 AND prev = 0 THEN 'buy'
                  WHEN signal = 0 AND prev = 1 THEN 'sell'
                  ELSE 'hold' END AS action,
             '' AS note,
             {qty_expr} AS qty,
             {prio_expr} AS prio
      FROM (
        SELECT *, lag(signal, 1) OVER (PARTITION BY ts_code ORDER BY time) AS prev
        FROM ({sig.sql}) s
      ) e
      ORDER BY time, action, ts_code    -- 确定性行序（与 write_decisions 同键）→ 产物可复现
    ) TO '{out_path.replace(chr(39), chr(39) * 2)}' (FORMAT PARQUET)
    """
    t0 = time.perf_counter()
    try:
        con.execute(full)
        rows = int(con.execute(
            f"SELECT count(*) FROM read_parquet('{out_path.replace(chr(39), chr(39) * 2)}')"
        ).fetchone()[0])
    except duckdb.Error as e:
        raise BadArgs(f"全量信号链路执行失败：{e}") from e
    finally:
        con.close()
    return {"path": out_path, "rows": rows, "seconds": time.perf_counter() - t0}
