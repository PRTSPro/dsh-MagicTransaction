# -*- coding: utf-8 -*-
"""manage 契约 §3–§4：试跑状态读取 + ManageCtx + 事件驱动 + merge（2026-09-24 批准版）。

两遍管线（pipeline 分流）：
    entries.parquet ──(strategy.exe backtest --trial --emit-state)──► state/{trades,positions,equity}
    → run_manage(strategy, state)：按「有持仓 bar 的时刻」逐事件调用 manage(ctx)
    → merge(entries, manage 结果)：时间升序、**同刻卖先于买**、block/scale 只作用在 entry 行
    → decisions_final.parquet → 终跑

语义边界（契约 §4，如实声明）：
- manage 基于**试跑**持仓/权益决策；终跑若因资金/槽位差异拒绝部分 manage 决策，
  由 pipeline 计入 `manage_rejects` 上报；`--converge N` 可迭代收敛（默认单次）。
- 无 manage 的策略走原单遍路径（本模块不参与，零回归）。
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from .errors import BadArgs
from .loader import LoadedStrategy

__all__ = ["TrialState", "ManageCtx", "ManageResult", "run_manage", "merge"]

STATE_FILES = ("trades.parquet", "positions.parquet", "equity.parquet")


@dataclass
class TrialState:
    """试跑状态三件套（只读；事件时间轴 = positions 的去重时刻）。"""

    trades: pd.DataFrame
    positions: pd.DataFrame  # ts_code, time, date, qty, entry_price, entry_date, close
    equity: pd.DataFrame     # date, cash, equity

    @classmethod
    def load(cls, state_dir: str | os.PathLike) -> "TrialState":
        d = os.fspath(state_dir)
        for f in STATE_FILES:
            if not os.path.exists(os.path.join(d, f)):
                raise BadArgs(f"试跑状态缺失 {f}（先 strategy backtest --trial --emit-state）：{d}")
        st = cls(
            trades=pd.read_parquet(os.path.join(d, "trades.parquet")),
            positions=pd.read_parquet(os.path.join(d, "positions.parquet")),
            equity=pd.read_parquet(os.path.join(d, "equity.parquet")),
        )
        st.positions["_t"] = st.positions["time"].astype(str)
        return st

    def events(self) -> list[str]:
        """有持仓的时刻（去重升序）—— manage 的调用时间轴。"""
        return sorted(self.positions["_t"].unique().tolist())

    def held_at(self, t: str) -> pd.DataFrame:
        """某时刻的持仓明细（ts_code, qty, entry_price, entry_date, close）。"""
        return self.positions.loc[self.positions["_t"] == t,
                                  ["ts_code", "qty", "entry_price", "entry_date", "close"]]


class ManageCtx:
    """manage(ctx) 的上下文（契约 §3）：只读视图 + 决策原语 + 跨调用状态 st。

    决策原语只**登记**决策（不直接改账本），统一由 merge → 终跑执行。
    """

    def __init__(self, state: TrialState, today: str, held: pd.DataFrame, st: dict[str, Any]):
        self._state = state
        self.today = today
        self.held = sorted(held["ts_code"].tolist())
        self.st = st  # 跨事件持久（策略自由使用，如每标的峰值/已部分止盈标记）
        self._held = held
        self._decisions: list[dict[str, Any]] = []
        self._blocks: list[dict[str, Any]] = []
        self._scales: list[dict[str, Any]] = []

    # ---------- 只读视图 ----------

    def pos(self, code: str) -> dict[str, Any] | None:
        row = self._held.loc[self._held["ts_code"] == code]
        if row.empty:
            return None
        r = row.iloc[0]
        return {"ts_code": code, "qty": int(r["qty"]), "entry_price": float(r["entry_price"]),
                "entry_date": str(r["entry_date"]), "close": float(r["close"])}

    def positions(self) -> pd.DataFrame:
        return self._held.copy()

    def timeline(self) -> pd.DataFrame:
        """持有期逐 bar 表（positions 同构）—— 向量化/批量计算用。"""
        return self._state.positions.copy()

    def equity(self) -> pd.DataFrame:
        return self._state.equity.copy()

    def trades(self) -> pd.DataFrame:
        return self._state.trades.copy()

    # ---------- 决策原语 ----------

    def sell(self, code: str, qty: int | None = None, reason: str = "", at: str | None = None) -> None:
        """卖出决策：qty=None 全部可卖；显式 qty = 部分卖出（引擎 lot 取整、上限可卖）。"""
        if qty is not None and (not isinstance(qty, (int, float)) or qty <= 0):
            raise BadArgs(f"ctx.sell qty 须为正整数或 None：{qty!r}")
        self._decisions.append({
            "ts_code": code, "time": at or self.today, "action": "sell",
            "qty": int(qty) if qty is not None else None, "note": reason,
        })

    def sell_all(self, reason: str = "", at: str | None = None) -> None:
        for c in self.held:
            self.sell(c, None, reason, at)

    def liquidate(self, reason: str = "", at: str | None = None) -> None:
        """组合级清仓（语义别名，便于风控表达）。"""
        self.sell_all(reason, at)

    def block_entries(self, from_t: str, to_t: str | None = None,
                      codes: list[str] | None = None) -> None:
        """滤除 [from_t, to_t] 窗口内的买单（暂停开新仓）；codes=None 表示全部标的。"""
        self._blocks.append({"from": from_t, "to": to_t or "9999-12-31 23:59:59",
                             "codes": list(codes) if codes else None})

    def entry_scale(self, from_t: str, to_t: str | None, factor: float,
                    codes: list[str] | None = None) -> None:
        """窗口内买单规模 × factor（缩仓口径）；要求 entries 带显式 qty（merge 阶段校验）。"""
        if not (0.0 < factor <= 1.0):
            raise BadArgs(f"ctx.entry_scale factor 须在 (0,1]：{factor!r}")
        self._scales.append({"from": from_t, "to": to_t or "9999-12-31 23:59:59",
                             "factor": float(factor), "codes": list(codes) if codes else None})


@dataclass
class ManageResult:
    decisions: pd.DataFrame                      # ts_code,time,action,qty,note
    blocks: list[dict[str, Any]] = field(default_factory=list)
    scales: list[dict[str, Any]] = field(default_factory=list)
    events: int = 0
    seconds: float = 0.0


def run_manage(strategy: LoadedStrategy, state_dir: str | os.PathLike) -> ManageResult:
    """逐事件驱动 manage(ctx)：每个「有持仓 bar 的时刻」调用一次；st 跨调用持久。"""
    if strategy.manage is None:
        raise BadArgs("策略未定义 manage(ctx)")
    t0 = time.perf_counter()
    state = TrialState.load(state_dir)
    st: dict[str, Any] = {}
    decisions: list[dict[str, Any]] = []
    blocks: list[dict[str, Any]] = []
    scales: list[dict[str, Any]] = []
    events = state.events()
    for t in events:
        ctx = ManageCtx(state, t, state.held_at(t), st)
        try:
            strategy.manage(ctx)
        except BadArgs:
            raise
        except Exception as e:  # noqa: BLE001 —— 策略代码错误归 bad_args（与 signals 同口径）
            raise BadArgs(f"manage(ctx) 执行失败 @ {t}：{type(e).__name__}: {e}") from e
        decisions.extend(ctx._decisions)  # noqa: SLF001 —— 同一模块内的收集
        blocks.extend(ctx._blocks)
        scales.extend(ctx._scales)
    dec = pd.DataFrame(decisions, columns=["ts_code", "time", "action", "qty", "note"])
    return ManageResult(decisions=dec, blocks=blocks, scales=scales,
                        events=len(events), seconds=time.perf_counter() - t0)


def _side_rank(action: str) -> int:
    return 0 if action == "sell" else 1


def bars_time_type(bars_path: str | os.PathLike) -> str:
    """bars 快照 time 列的 DuckDB 类型（DATE / TIMESTAMP / TIMESTAMP_NS…）——引擎要求两侧一致。"""
    import duckdb
    con = duckdb.connect(":memory:")
    try:
        return str(con.execute(
            f"SELECT column_type FROM (DESCRIBE SELECT * FROM read_parquet('{os.fspath(bars_path).replace(chr(39), chr(39) * 2)}')) "
            "WHERE column_name = 'time'").fetchone()[0])
    finally:
        con.close()


def fmt_times(times: "Any", t_ty: str) -> "Any":
    """决策时间列 → 与引擎 CAST(time AS VARCHAR) 同格式的字符串（拒单匹配/落盘共用）。"""
    fmt = "%Y-%m-%d" if "DATE" == t_ty.upper() else "%Y-%m-%d %H:%M:%S"
    return pd.to_datetime(times).dt.strftime(fmt)


def write_decisions(df: pd.DataFrame, bars_path: str | os.PathLike,
                    out: str | os.PathLike) -> str:
    """最终决策序列落盘：time 列按 **bars 快照类型** CAST（引擎的 bars/decisions 类型一致性检查）。"""
    import duckdb
    t_ty = bars_time_type(bars_path)
    d = df.copy()
    d["time"] = fmt_times(d["time"], t_ty)
    if "qty" in d.columns:
        d["qty"] = d["qty"].astype("Int64")
    else:
        d["qty"] = pd.Series([pd.NA] * len(d), dtype="Int64")
    con = duckdb.connect(":memory:")
    try:
        con.register("dec", d)
        p = os.fspath(out).replace("'", "''")
        con.execute(
            f"COPY (SELECT ts_code, CAST(time AS {t_ty}) AS time, action, qty, note "
            f"FROM dec ORDER BY time, action, ts_code) TO '{p}' (FORMAT PARQUET)")
    finally:
        con.close()
    return os.fspath(out)


def merge(entries: pd.DataFrame, mgr: ManageResult,
          bars_has_clock: bool = False) -> pd.DataFrame:
    """entries（信号边沿）+ manage 决策 → 最终决策序列（契约 §4）。

    - **只保留 entry 的 buy 行**：manage 存在时出场由 manage 接管（信号下跌沿不自动卖）
    - blocks：窗口内买单滤除；scales：窗口内买单 qty × factor（要求显式 qty，否则 bad_args）
    - 排序：time 升序 → **同刻卖先于买** → ts_code；重复 (time, code, action) 去重保首个
    - time 列与 entries 同 dtype（引擎要求 bars/decisions 时间类型一致）
    """
    if entries.empty:
        raise BadArgs("entries 为空（信号未产生任何买入边沿？）")
    if not pd.api.types.is_datetime64_any_dtype(entries["time"]):
        entries = entries.copy()
        entries["time"] = pd.to_datetime(entries["time"])
    t_dtype = entries["time"].dtype
    is_ts = bool((entries["time"].dt.normalize() != entries["time"]).any())

    def _to_td(s: str) -> Any:
        """manage 的 ISO 字符串时间 → entries.time 同 dtype。"""
        ts = pd.to_datetime(s)
        if is_ts:
            return ts
        return ts.normalize() if hasattr(ts, "normalize") else ts

    df = entries.loc[entries["action"] == "buy"].copy()
    if "qty" not in df.columns:
        df["qty"] = pd.NA
    df["qty"] = df["qty"].astype("Int64")

    # blocks / scales（按时间窗与代码集合作用在 entry 行）
    t_str = df["time"].astype(str)
    for b in mgr.blocks:
        f, t = str(b["from"]), str(b["to"])
        mask = (t_str >= f) & (t_str <= t)
        if b["codes"]:
            mask &= df["ts_code"].isin(b["codes"])
        df = df.loc[~mask]
    for s in mgr.scales:
        f, t = str(s["from"]), str(s["to"])
        mask = (t_str >= f) & (t_str <= t)
        if s["codes"]:
            mask &= df["ts_code"].isin(s["codes"])
        if mask.any():
            if df.loc[mask, "qty"].isna().any():
                raise BadArgs(
                    "ctx.entry_scale 要求被缩放的 entry 带显式 qty"
                    "（信号 SQL 输出 qty 列；缺省 size-fraction 口径无法缩放）")
            df.loc[mask, "qty"] = (df.loc[mask, "qty"].astype("float64") * s["factor"]).astype("Int64")

    parts = [df[["ts_code", "time", "action", "qty", "note"]]]
    if not mgr.decisions.empty:
        mg = mgr.decisions.copy()
        mg["time"] = mg["time"].map(_to_td)
        mg["qty"] = mg["qty"].astype("Int64")
        parts.append(mg[["ts_code", "time", "action", "qty", "note"]])
    out = pd.concat(parts, ignore_index=True)
    out["_rank"] = out["action"].map(_side_rank)
    out = (out.sort_values(["time", "_rank", "ts_code"], kind="stable")
              .drop(columns="_rank")
              .drop_duplicates(subset=["time", "ts_code", "action"], keep="first")
              .reset_index(drop=True))
    return out[["ts_code", "time", "action", "qty", "note"]]
