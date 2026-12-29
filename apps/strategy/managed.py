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

import math
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .errors import BadArgs
from .loader import LoadedStrategy, restricted_ns_hint

__all__ = ["TrialState", "ManageCtx", "ManageResult", "run_manage", "merge"]

STATE_FILES = ("trades.parquet", "positions.parquet", "equity.parquet")

#: `_to_td_scalar` 的 ISO 快路径（见该函数注释；只匹配**严格 ISO**，其余走 pandas 原路径）
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_ISO_TS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})$")


@dataclass
class TrialState:
    """试跑状态三件套（只读；事件时间轴 = positions 的去重时刻）。"""

    trades: pd.DataFrame
    positions: pd.DataFrame  # ts_code, time, date, qty, entry_price, entry_date, close
    equity: pd.DataFrame     # date, cash, equity
    #: `_t` → 该时刻行的**原表位置数组**（惰性建；不重排原表、不改行序，见 `held_at`）
    _idx: dict[str, "np.ndarray"] | None = field(default=None, repr=False, compare=False)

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
        if "date" in st.equity.columns:
            st.equity["_d"] = st.equity["date"].astype(str)
        return st

    def events(self) -> list[str]:
        """有持仓的时刻（去重升序）—— manage 的调用时间轴。"""
        return sorted(self.positions["_t"].unique().tolist())

    def _index(self) -> dict[str, "np.ndarray"]:
        """按 `_t` 建位置索引（惰性、一次）—— 2026-10-11 性能修复。

        🔴 为什么：`held_at` 原先逐事件做 `positions["_t"] == t` 的**全列字符串比较 + 布尔索引**，
        代价 = 事件数 × 持仓行数。长区间下两者都上万（风险平价全期 run 因此 >2 小时未收敛）
        ⇒ 改成"一次 argsort + 连续段"索引，单次查询降为 O(组大小)。
        **行序保证**：argsort 用 `kind="stable"` ⇒ 组内保持原表顺序，与布尔掩码的结果**逐行一致**。
        """
        if self._idx is not None:
            return self._idx
        tarr = self.positions["_t"].to_numpy()
        if len(tarr) == 0:
            self._idx = {}
            return self._idx
        order = np.argsort(tarr, kind="stable")
        st = tarr[order]
        b = np.flatnonzero(st[1:] != st[:-1]) + 1
        starts = np.concatenate([[0], b])
        ends = np.concatenate([b, [len(st)]])
        self._idx = {st[s]: order[s:e] for s, e in zip(starts, ends)}
        return self._idx

    def held_at(self, t: str) -> pd.DataFrame:
        """某时刻的持仓明细（ts_code, qty, entry_price, entry_date, close）。

        走 `_index()` 的位置索引（结果与"布尔掩码"逐行一致，见 `_index` 的行序保证）。
        """
        cols = ["ts_code", "qty", "entry_price", "entry_date", "close"]
        idx = self._index().get(t)
        if idx is None:
            return self.positions.iloc[0:0][cols]
        return self.positions.iloc[idx][cols]


class ManageCtx:
    """manage(ctx) 的上下文（契约 §3）：只读视图 + 决策原语 + 跨调用状态 st。

    决策原语只**登记**决策（不直接改账本），统一由 merge → 终跑执行。
    数据视图：试跑三件套（持仓/权益/成交）+ bars 快照字段（`bars()/field()`，
    持仓标的的 REQUIRES.fields 列，含指标如 atr_14 —— 惰性加载、跨事件缓存）。
    """

    def __init__(self, state: TrialState, today: str, held: pd.DataFrame, st: dict[str, Any],
                 bars_path: str | os.PathLike | None = None,
                 fields: list[str] | None = None,
                 cache: dict[str, Any] | None = None,
                 anchors_state: "TrialState | None" = None,
                 intraday_path: str | os.PathLike | None = None,
                 intraday_cache: dict[str, Any] | None = None,
                 ind_path: str | os.PathLike | None = None,
                 capital: float | None = None):
        # 真实本金（2026-10-11）：试跑态是**幻想资金**（引擎按 1e9 跑，避免试跑被资金约束），
        # 而 `target_weight` 的分母必须是**真实账户权益** ⇒ 按 `capital / 试跑首行权益` 缩放。
        # 不缩放会把目标金额算成 3e8（实测：1e9×0.3）而真实本金只有 1e5 ⇒ 拒单/畸形成交。
        self._capital = float(capital) if capital else None
        self._state = state
        self.today = today
        self.held = sorted(held["ts_code"].tolist())
        self.st = st  # 跨调用状态（策略自由使用，如每标的峰值/已部分止盈标记）
        self._held = held
        self._decisions: list[dict[str, Any]] = []
        self._blocks: list[dict[str, Any]] = []
        self._scales: list[dict[str, Any]] = []
        self._bars_path = os.fspath(bars_path) if bars_path is not None else None
        self._intraday_path = os.fspath(intraday_path) if intraday_path is not None else None
        # ind 快照（REQUIRES.fields 的指标列，如 atr_14/kdj_j）：bars 快照只有价量列时，
        # ctx.bars()/ctx.field() 的列从这里补（2026-09-29：此前 pipeline 传了 ind 但没接进 ctx，
        # manage 取指标列一律 binder error —— lake 直连 + 快照指标的组合走不通）。
        self._ind_path = os.fspath(ind_path) if ind_path is not None else None
        # 分钟 df 与轮次/持仓无关（整文件读取）→ 可安全跨轮共享（2026-09-27 性能优化：
        # manage 每轮重读 274MB/919 万行转 pandas ≈30s×轮数；bars df 仍按状态∪锚点缓存，
        # 不跨轮共享——标的集合随轮次变化，共享会静默丢计划，见 _ensure_bars 注释）
        self._intraday_cache = intraday_cache if intraday_cache is not None else {}
        self._fields = [f for f in (fields or []) if f not in ("ts_code", "time")]
        self._cache = cache if cache is not None else {}
        # 锚点来源（契约 §3 修订）：**固定为幻想试跑**，不随迭代轮次漂移（否则锚点集合
        # 依赖上一轮结果 → 震荡不收敛）。默认与 state 相同（单状态调用场景）。
        self._anchors_state = anchors_state if anchors_state is not None else state
        #: 本事件里**实际调用过**的状态反馈型原语（`target_*` / `equity_now`）。
        #: 只记名、不改行为；供 `run_manage` 汇总进 `ManageResult.primitives`（判据用）。
        self.used_primitives: set[str] = set()

    # ---------- 只读视图 ----------

    def pos(self, code: str) -> dict[str, Any] | None:
        """单标的持仓 dict 或 None。

        **价格口径（2026-10-01 明确）**：`entry_price` / `close` 是引擎 state 口径 =
        **原始价**（成交价与当日市值价），与 `code_bars()/field()` 的 **后复权** 列
        **相差该票 adj_factor**（实锤：000001.SZ 2026-08-28 state.close=11.65 vs
        bars.close=1619.44）。比值型运算（盈亏%）不受影响；**绝对量运算**
        （如 `close - k*atr`、与 `code_bars().close` 直接比较）必须先统一口径 ——
        用下面同时返回的 `entry_price_hfq` / `close_hfq`，它们已换算到 bars 价格列口径。
        """
        row = self._held.loc[self._held["ts_code"] == code]
        if row.empty:
            return None
        r = row.iloc[0]
        out = {"ts_code": code, "qty": int(r["qty"]), "entry_price": float(r["entry_price"]),
               "entry_date": str(r["entry_date"]), "close": float(r["close"])}
        scaled = self._hfq_scale(row.iloc[[0]])
        for col in ("close_hfq", "entry_price_hfq"):
            if col in scaled.columns:
                out[col] = float(scaled.iloc[0][col])
        return out

    def positions(self) -> pd.DataFrame:
        """当前持仓表（state 口径 = **原始价**）+ 换算列 `entry_price_hfq`/`close_hfq`。

        口径说明同 `pos()`：原列供账户/绝对量场景，`*_hfq` 列供与 `code_bars()` 同尺度比较。
        """
        return self._hfq_scale(self._held.copy())

    def timeline(self) -> pd.DataFrame:
        """持有期逐 bar 表（positions 同构，逐 bar 版本）—— 向量化/批量计算用。

        同 `positions()`：原列 = 原始价，`entry_price_hfq`/`close_hfq` = bars 价格列口径。
        """
        return self._hfq_scale(self._state.positions.copy())

    def _hfq_scale(self, df: pd.DataFrame) -> pd.DataFrame:
        """给账户视图补 `*_hfq` 列（原始价 × 当日 adj_factor → 与 `code_bars()` 同尺度）。

        - `close_hfq` 按行内 `date`（timeline 逐 bar；positions 无 date 列时用 `self.today`）；
        - `entry_price_hfq` 按 `entry_date`；
        - bars 无 `adj_factor` 列（旧快照/单尺度）→ 原样返回（不新增列），行为逐位向后兼容。
        """
        if df.empty or "close" not in df.columns:
            return df
        out = df.copy()
        rows = pd.DataFrame({"ts_code": out["ts_code"].astype(str), "date": str(self.today)})
        if "date" in out.columns:
            rows["date"] = out["date"].astype(str).str[:10]
        close_adj = self._adj_factors(rows)
        if close_adj is None:
            return df
        out["close_hfq"] = out["close"].astype("float64") * close_adj.to_numpy()
        if "entry_price" in out.columns and "entry_date" in out.columns:
            pairs = pd.DataFrame({"ts_code": out["ts_code"].astype(str),
                                  "date": out["entry_date"].astype(str).str[:10]})
            ea = self._adj_factors(pairs)
            if ea is not None:
                out["entry_price_hfq"] = out["entry_price"].astype("float64") * ea.to_numpy()
        return out

    def equity(self) -> pd.DataFrame:
        """日级权益表（date/cash/equity + 预格式化 `_d` 日期串，供字符串比较）。"""
        return self._state.equity.copy()

    def trades(self) -> pd.DataFrame:
        return self._state.trades.copy()

    def anchors(self) -> pd.DataFrame:
        """入场锚点 = 试跑成交的**每一笔买入**（ts_code, time, date, price, qty, raw_price）。

        契约 §3 修订：一次试跑买入 = 一个独立持有期（多笔买入不合并为一条持仓）——
        引擎的成交 bar 只由市场规则决定（与槽位/资金无关），因此锚点的日期/价格在终跑里恒等；
        出场规划以锚点为单位，终跑只会执行"真实成交了的那部分锚点"的出场计划。

        **price 口径（2026-10-01 修正）**：与 `code_bars()` 的价格列**同口径**
        （bars 的 open/high/low/close = **后复权**）。双视图（bars="lake"）下引擎按
        `raw_*` **原始价** 撮合，而策略侧 `_plan_anchor` 拿 `code_bars().close`（后复权）
        与锚点价混算 → `(close-entry)/entry` 被放大 ≈ 该票 adj_factor（实锤：002092.SZ
        entry=5.4105 原始价 vs close=18.9483 后复权 → note 记成「止损 +220.5%」，
        并连带使部分止盈/硬止损/保本抬损全部失效）。此处按成交日 adj_factor 换算，
        `raw_price` 保留原始成交价供需要绝对量的场景；bars 无 `adj_factor` 列
        （旧快照/单尺度）时不换算 —— 行为与改造前逐位一致。
        """
        t = self._anchors_state.trades
        if t.empty or "side" not in t.columns:
            return pd.DataFrame(columns=["ts_code", "time", "date", "price", "qty", "raw_price"])
        b = t.loc[t["side"] == "buy", ["ts_code", "time", "date", "price", "qty"]].copy()
        b["time"] = b["time"].astype(str)
        b["date"] = b["date"].astype(str)
        b["raw_price"] = b["price"]
        adj = self._adj_factors(b)
        if adj is not None:
            b["price"] = b["price"] * adj
        return b.sort_values(["time", "ts_code"]).reset_index(drop=True)

    def _adj_factors(self, pairs: pd.DataFrame) -> "pd.Series | None":
        """按 (ts_code, date) 取当日复权因子（原始价 → bars 价格列口径）；bars 无该列时返回 None。

        `pairs` 需含 `ts_code` 与 `date` 两列（date 取前 10 位）。
        调用方：`anchors()`（锚点成交日）、`_hfq_scale()`（账户视图当日/入场日）。
        只读物化 bars 的 (ts_code, date, adj_factor) 三列，跨事件缓存于 `self._cache["anchor_adj"]`。
        """
        if "anchor_adj" in self._cache:
            cached = self._cache["anchor_adj"]
        else:
            cached = None
            if self._bars_path is not None:
                import duckdb
                con = duckdb.connect(":memory:")
                try:
                    con.execute(
                        f"CREATE VIEW bars AS SELECT * FROM read_parquet("
                        f"'{self._bars_path.replace(chr(39), chr(39) * 2)}')")
                    cols = {r[0] for r in con.execute("DESCRIBE bars").fetchall()}
                    if "adj_factor" in cols:
                        cached = con.execute(
                            "SELECT ts_code, CAST(time AS VARCHAR) AS d, adj_factor FROM bars").df()
                except duckdb.Error:
                    cached = None
                finally:
                    con.close()
            self._cache["anchor_adj"] = cached
        if cached is None:
            return None
        key = pd.MultiIndex.from_arrays([pairs["ts_code"], pairs["date"].astype(str).str[:10]])
        m = cached.assign(d=cached["d"].str[:10]).drop_duplicates(["ts_code", "d"])
        m = m.set_index(pd.MultiIndex.from_arrays([m["ts_code"], m["d"]]))["adj_factor"]
        out = m.reindex(key).to_numpy(dtype=float)
        # 找不到因子（停牌/不在物化集）→ 视为 1.0（不换算，宁可保守也不引入错尺度）
        return pd.Series(out, index=pairs.index).fillna(1.0)

    # ---------- bars 快照字段（含指标列，惰性 + 跨事件缓存） ----------

    def intraday(self) -> pd.DataFrame:
        """分钟成交快照（双快照模式；未提供 → None）—— 锚点规划的盘中 touch 推演用。

        窗口化快照（每 buy 决策日 +N 交易日），列 ts_code,time,open,high,low,close,vol,amount；
        时间列 t（字符串 "YYYY-MM-DD HH:MM:SS"，桶**结束**时刻标签）、d（YYYY-MM-DD）。
        与日线快照同因子前复权化 —— 价格同尺度，止损线可直接比较。
        """
        if self._intraday_path is None:
            return None
        if "m5" not in self._intraday_cache:
            import duckdb
            con = duckdb.connect(":memory:")
            try:
                p = self._intraday_path.replace("'", "''")
                self._intraday_cache["m5"] = con.execute(
                    f"SELECT ts_code, CAST(time AS VARCHAR) AS t, "
                    f"CAST(substr(CAST(time AS VARCHAR),1,10) AS VARCHAR) AS d, "
                    f"open, high, low, close, vol FROM read_parquet('{p}')").df()
            except duckdb.Error as e:
                raise BadArgs(f"ctx.intraday() 读取分钟快照失败：{e}") from e
            finally:
                con.close()
        return self._intraday_cache["m5"]

    def _ensure_bars(self) -> dict[str, Any]:
        if "runs" in self._cache:
            return self._cache
        if self._bars_path is None:
            raise BadArgs("ctx.bars()/field() 需要 bars 快照路径（pipeline 自动传入）")
        import duckdb
        # 标的范围 = 当前状态 ∪ **锚点来源**（幻想试跑全量）——只按当前状态加载会让
        # 未在状态中的标的取不到 bars、计划被静默丢弃（2026-09-24 实测：计划集随轮次漂移）
        codes = set(self._state.positions["ts_code"].unique().tolist())
        codes |= set(self._anchors_state.positions["ts_code"].unique().tolist())
        codes = sorted(codes)
        if not codes:
            self._cache["df"] = pd.DataFrame()
            self._cache["runs"] = {}
            self._cache["tarr"] = np.array([], dtype=object)
            self._cache["cols"] = set()
            return self._cache
        sel = ", ".join(["ts_code", "CAST(time AS VARCHAR) AS t"] + self._fields)
        lit = ",".join("'" + c.replace("'", "''") + "'" for c in codes)
        con = duckdb.connect(":memory:")
        try:
            con.execute(
                f"CREATE VIEW bars AS SELECT * FROM read_parquet('{self._bars_path.replace(chr(39), chr(39) * 2)}')")
            if self._ind_path is None:
                src = "bars"
            else:
                # ind 快照补列：bars 只带价量列时，指标列（atr_14/kdj_j…）从 ind 快照 LEFT JOIN 补。
                # 只取 bars 里**缺**的声明列（价量列两边同名，不重复输出）；缺失列由 SELECT 报错显性暴露。
                ip = self._ind_path.replace(chr(39), chr(39) * 2)
                bars_cols = {r[0] for r in con.execute("DESCRIBE bars").fetchall()}
                con.execute(f"CREATE VIEW inds AS SELECT * FROM read_parquet('{ip}')")
                ind_cols = {r[0] for r in con.execute("DESCRIBE inds").fetchall()}
                want = [f for f in self._fields if f not in bars_cols and f in ind_cols]
                extra = (", " + ", ".join(f"i.{c}" for c in want)) if want else ""
                con.execute(
                    "CREATE VIEW wide AS SELECT b.*" + extra +
                    " FROM bars b LEFT JOIN inds i"
                    " ON i.ts_code = b.ts_code AND i.time = b.time")
                src = "wide"
            df = con.execute(
                f"SELECT {sel} FROM {src} WHERE ts_code IN ({lit})").df()
        except duckdb.Error as e:
            raise BadArgs(f"ctx.bars() 读取快照失败（REQUIRES.fields 列齐？）：{e}") from e
        finally:
            con.close()
        # 查找结构（2026-09-27 性能）：pandas3 的 MultiIndex `.loc` 每次触发 is_unique 全量
        # 扫描（760 万行 ×27ms × 5,653 次 ≈ 单轮 195s 热点）→ 换成"每码连续段 + 段内二分"。
        # 契约不变：缺行/NaN → None。bars 物化本就 ORDER BY ts_code,time；非有序时兜底排序。
        codes_all = df["ts_code"].to_numpy()
        if len(codes_all) and not bool((codes_all[1:] >= codes_all[:-1]).all()):
            df = df.sort_values(["ts_code", "t"], kind="stable").reset_index(drop=True)
            codes_all = df["ts_code"].to_numpy()
        t_all = df["t"].to_numpy()
        if len(codes_all):
            b = np.flatnonzero(codes_all[1:] != codes_all[:-1]) + 1
            starts = np.concatenate([[0], b])
            ends = np.concatenate([b, [len(codes_all)]])
            runs = {c: (int(s), int(e)) for c, s, e in zip(codes_all[starts], starts, ends)}
        else:
            runs = {}
        self._cache["df"] = df
        self._cache["runs"] = runs
        self._cache["tarr"] = t_all
        self._cache["cols"] = set(df.columns) - {"ts_code", "t"}
        return self._cache

    def bars(self) -> pd.DataFrame:
        """持仓标的的 bars 快照字段表（ts_code,t,<REQUIRES.fields>；跨事件缓存）。"""
        return self._ensure_bars()["df"].copy()

    def code_bars(self, code: str) -> pd.DataFrame:
        """单标的 bars 切片（按 t 升序；**只读视图**——需要修改请先 .copy()）。

        缺该码 → 空 DataFrame（列同 bars，调用方按空处理）。
        2026-09-27 性能：锚点规划逐锚点需要单标的序列，旧写法 ctx.bars()（深拷贝 760 万行）
        + 全表过滤 + 排序 ≈ 30ms × 锚点数（单轮 42s+ 热点）；本 API 用缓存里的每码连续段
        O(1) 零拷贝返回。口径不变：同一批行（物化本按 ts_code,time 有序）。
        """
        c = self._ensure_bars()
        sl = c["runs"].get(code)
        if sl is None:
            return c["df"].iloc[0:0]
        return c["df"].iloc[sl[0]:sl[1]]

    def _code_frame(self, code: str) -> pd.DataFrame:
        """任意码的 bars 切片（**不限于** 持仓 ∪ 锚点）。

        🔴 为什么需要（2026-10-11，目标仓位原语）：`_ensure_bars` 只加载 状态∪锚点 的码，
        而"目标权重再平衡"必须能给**尚未持有**的候选码定价（买多少股）——
        旧契约下 `code_bars(未持有码)` 返回空 ⇒ 目标金额算不出来、只能退到单遍 qty + 代理估计。
        冷码按 ts_code 过滤读一次（谓词下推，单码毫秒级）并缓存；已有码走缓存零拷贝。
        """
        c = self._ensure_bars()
        if code in c["runs"]:
            s, e = c["runs"][code]
            f = c["df"].iloc[s:e]
            # ⚠️ 缓存子集只含 `REQUIRES.fields`（**不含价格列**）⇒ 命中缓存也可能定价不了；
            #    缺价格列时继续走冷读（实测踩到：夹具未声明 REQUIRES ⇒ 命中缓存返回 2 列，
            #    price_now 恒 None、target_value 直接 bad_args）。
            if "close_raw" in f.columns or "close" in f.columns:
                return f
        cold = self._cache.setdefault("cold", {})
        if code in cold:
            return cold[code]
        if self._bars_path is None:
            cold[code] = c["df"].iloc[0:0]
            return cold[code]
        import duckdb
        con = duckdb.connect(":memory:")
        try:
            bp = self._bars_path.replace(chr(39), chr(39) * 2)
            cols = {r[0] for r in con.execute(
                f"DESCRIBE SELECT * FROM read_parquet('{bp}')").fetchall()}
            # 价格列恒取（目标金额定价要用）；REQUIRES.fields 里**快照真有的**列一并取
            want = [f for f in self._fields if f in cols]
            for pc in ("close_raw", "close"):
                if pc in cols and pc not in want:
                    want.append(pc)
            sel = ", ".join(["ts_code", "CAST(time AS VARCHAR) AS t"] + want)
            df = con.execute(
                f"SELECT {sel} FROM read_parquet('{bp}') WHERE ts_code = ?",
                [code]).df()
        except duckdb.Error as e:
            raise BadArgs(f"ctx._code_frame 读取快照失败（码 {code}）：{e}") from e
        finally:
            con.close()
        if len(df):
            df = df.sort_values("t", kind="stable").reset_index(drop=True)
        cold[code] = df
        return df

    def price_now(self, code: str, at: str | None = None) -> float | None:
        """该码在 `at`（缺省 ctx.today）之前的最近收盘**原始价**（= 引擎撮合口径）。

        取不到 → None（调用方须显式处理，不静默按 0 算）。
        """
        df = self._code_frame(code)
        if df is None or df.empty:
            return None
        col = "close_raw" if "close_raw" in df.columns else ("close" if "close" in df.columns else None)
        if col is None:
            return None
        t = self._norm_t(str(at or self.today), str(df["t"].iloc[0]))
        sub = df[df["t"] <= t]
        if sub.empty:
            # ⚠️ 取不到"≤ 查询时刻"的行 ⇒ 该码此刻还没有行情 ⇒ **返回 None**，
            #    绝不回退到整段（那是未来价 = 前视，实测踩到）。
            return None
        v = sub[col].iloc[-1]
        return None if pd.isna(v) else float(v)

    def equity_now(self, at: str | None = None) -> float:
        """当前账户权益（试跑权益表里 ≤ `at` 的最后一行；无则 0.0）。

        口径 = 引擎试跑权益（含持仓市值与现金），是"目标权重"的分母。
        ⚠️ 已按 `capital / 试跑首行权益` 缩放到**真实本金尺度**（见 `__init__` 注释）——
        与加密域的 `equity_now` 不同：加密没有本金缩放，`trial` 锚点下会拿到 1e9 幻想权益
        （DEF-20261022-12，那条在装配层被 fail-closed 拦住）。
        """
        self.used_primitives.add("equity_now")
        e = self.equity()
        if e is None or e.empty:
            return 0.0
        col = "equity" if "equity" in e.columns else None
        if col is None:
            return 0.0
        t = str(at or self.today)[:10]
        dcol = "_d" if "_d" in e.columns else ("date" if "date" in e.columns else None)
        sub = e[e[dcol].astype(str).str[:10] <= t] if dcol else e
        if sub.empty:
            sub = e
        v = sub[col].iloc[-1]
        if pd.isna(v):
            return 0.0
        v = float(v)
        if self._capital and self._capital > 0:
            first = float(e[col].iloc[0]) if not pd.isna(e[col].iloc[0]) else 0.0
            if first > 0:
                v = v * (self._capital / first)      # 试跑权益 → 真实本金尺度（见 __init__ 注释）
        return v

    @staticmethod
    def _norm_t(t: str, sample: str) -> str:
        """把查询时刻对齐到快照 `t` 的格式（2026-10-11）。

        🔴 为什么需要：**ETF 快照的 time 是 TIMESTAMP**（`CAST(time AS VARCHAR)` = "2025-09-01 00:00:00"），
        而 manage 事件里**权益日期是裸日期**（"2025-09-01"）⇒ `field()` 的精确匹配必然失败
        （实测：ETF 风险平价策略 manage 全部取不到 `tgt_w` ⇒ 0 决策），
        而 `price_now` 的字符串比较 "…00:00:00" <= "2025-09-01" 为假 ⇒ **回退到整段最后一行 = 未来价**
        （前视！）⇒ 目标金额按未来价算。两条都由此函数消掉。
        """
        if not sample:
            return t
        if " " in sample and " " not in t:
            return t + " 00:00:00"
        if " " not in sample and " " in t:
            return t[:10]
        return t

    def field(self, code: str, name: str, at: str | None = None) -> Any:
        """单标的字段值（默认 ctx.today 时刻；无该行/NaN → None；列未声明 → bad_args）。

        查找 = 每码连续段内二分（2026-09-27：替代 MultiIndex .loc 的 is_unique 全量扫描）。
        """
        c = self._ensure_bars()
        if name not in c["cols"]:
            raise BadArgs(f"ctx.field 列未在 REQUIRES.fields 声明或快照中不存在：{name!r}")
        t = at or self.today
        sl = c["runs"].get(code)
        if sl is None:
            return None
        s, e = sl
        i = s + int(np.searchsorted(c["tarr"][s:e], t, side="left"))
        if i >= e or c["tarr"][i] != t:
            # 格式错配回退（见 _norm_t）：**只在格式确实不同**时按对齐后的时刻重查，
            # 避免把"真缺行"变成有值（既有策略的 None 语义逐位不变）。
            t2 = self._norm_t(t, str(c["tarr"][s]) if e > s else "")
            if t2 == t:
                return None
            i = s + int(np.searchsorted(c["tarr"][s:e], t2, side="left"))
            if i >= e or c["tarr"][i] != t2:
                return None
        v = c["df"][name].iat[i]
        return None if pd.isna(v) else v

    # ---------- 决策原语 ----------

    def sell(self, code: str, qty: int | None = None, reason: str = "", at: str | None = None,
             frac: float | None = None) -> None:
        """卖出决策：缺省全部可卖；qty = 显式股数；**frac = 可卖量比例**（相对真实持仓，
        部分止盈/缩仓的推荐表达 —— 不依赖试跑 qty）。qty 与 frac 二选一。"""
        if qty is not None and frac is not None:
            raise BadArgs("ctx.sell 的 qty 与 frac 只能给一个")
        if qty is not None and (not isinstance(qty, (int, float)) or qty <= 0):
            raise BadArgs(f"ctx.sell qty 须为正整数或 None：{qty!r}")
        if frac is not None and not (isinstance(frac, (int, float)) and 0.0 < frac <= 1.0):
            raise BadArgs(f"ctx.sell frac 须在 (0,1]：{frac!r}")
        self._decisions.append({
            "ts_code": code, "time": at or self.today, "action": "sell",
            "qty": int(qty) if qty is not None else None,
            "frac": float(frac) if frac is not None else None, "note": reason,
        })

    def buy(self, code: str, qty: int, reason: str = "", at: str | None = None) -> None:
        """买入决策（**显式股数**）。与 `sell` 一样只**登记**，由 merge → 终跑执行。

        🔴 2026-10-11 新增（契约 v5）：此前 manage **只有卖**，而单遍路径没有账户态 ⇒
        "目标权重再平衡"在框架里**表达不了**（只能退到 qty + NAV 代理估计，见
        strategy-dev 契约速查 §8.2b）。两遍路径有账户态（`pos()/equity()`）⇒ 这里补齐。
        """
        if not isinstance(qty, (int, float)) or int(qty) <= 0:
            raise BadArgs(f"ctx.buy qty 须为正整数：{qty!r}")
        self._decisions.append({
            "ts_code": code, "time": at or self.today, "action": "buy",
            "qty": int(qty), "frac": None, "note": reason,
        })

    def target_qty(self, code: str, qty: int, reason: str = "", at: str | None = None) -> None:
        """把该标的持仓调到**恰好 qty 股**（差额下单：多则卖、少则买、qty<=0 = 清仓）。

        目标权重再平衡的最小原语 —— 策略不必自己读持仓/判方向。
        """
        self.used_primitives.add("target_qty")
        cur = 0
        p = self.pos(code)
        if p is not None:
            cur = int(p["qty"])
        d = int(qty) - cur
        if d > 0:
            self.buy(code, d, reason or f"target_qty {int(qty)}", at)
        elif d < 0:
            self.sell(code, -d, reason or f"target_qty {int(qty)}", at)

    def target_value(self, code: str, amount: float, price: float | None = None,
                     lot: int = 100, reason: str = "", at: str | None = None) -> None:
        """按**目标金额**调仓：股数 = 就近取整(amount / price / lot) × lot，再走 `target_qty`。

        price 缺省 = `price_now(code)`（**原始价**，引擎撮合口径；与 `pos().close` 同尺度）。
        取不到价且未显式给 ⇒ **bad_args**（不静默按 0 算）。

        三种边界（2026-10-21 老板拍板的口径）：
        · `amount<=0` ⇒ **清仓**（显式意图）；
        · `0 < amount < 半手` ⇒ **不动**（做不到一手，不许当"目标 0 股"去清仓）；
        · 其余 ⇒ 就近取整到整手（≥0.5 手进 1 手）。
        """
        self.used_primitives.add("target_value")
        if amount is not None and float(amount) < 0:
            raise BadArgs(f"ctx.target_value amount 须 ≥0：{amount!r}")
        if float(amount) <= 0:
            self.target_qty(code, 0, reason or "target_value 0", at)
            return
        p = float(price) if price else self.price_now(code, at)
        if not p or p <= 0:
            raise BadArgs(
                f"ctx.target_value 取不到 {code} 的价格（不在 bars 快照内？）—— 请显式传 price=")
        # 就近取整（**不是 floor**）：目标金额不足一手时 floor 会给出 0 股 ⇒ `target_qty` 把它当
        # "清仓"执行 —— 实测夹具的 600519（价格 1302 元/手 130,293 元）因目标金额略降被整只卖掉
        # （期末只剩 2 只）。就近取整下"不足一手"取 1 手、真 0 元才清仓。
        # 🔴 2026-10-21 **老板拍板：做不到一手 ⇒ 不动**（不许当"目标持仓 0"去清仓）。
        #    修前：q=0 直接进 `target_qty(0)`，而它的契约是"目标持仓 0 股 = 清仓"
        #    ⇒ 策略本意"这只票少配一点/别超配"被执行成**整只卖光**（静默、rc=0、rejects 里也没有）。
        #    实测形态：目标金额 3 万、茅台一手 13 万 ⇒ 0.23 手 ⇒ 0 手 ⇒ 全卖。
        #    （`amount<=0` 的**显式清仓**在上面已 return，走不到这里。）
        _lot = max(int(lot), 1)
        _lots = float(amount) / p / _lot
        q = int(math.floor(_lots + 0.5)) * _lot
        if q <= 0:
            return
        self.target_qty(code, q, reason or f"target_value {float(amount):.0f}@{p:.4f}", at)

    def target_weight(self, code: str, weight: float, lot: int = 100,
                      reason: str = "", at: str | None = None) -> None:
        """按**权益比例**调仓：目标金额 = `equity_now()` × weight（weight=0 ⇒ 清仓）。

        取值域：**weight ∈ [0, 1]**（A 股不支持做空；越界 ⇒ BadArgs）。
        落地字段：**qty**（整数股）—— 经 `target_value`（就近取整到整手 `lot`，缺省 100 股）
        → `target_qty`，产出决策带 `qty`、**不带 `weight`**。
        ⚠️ 与加密 `CryptoManageCtx.target_weight` 的口径差异（DEF-20261110-72）：
        加密取值域 **[-1, 1]**（正多 / 负空）、落地字段是契约 v7 的 **weight** 列（支持小数）；
        两者在「目标名义额 ÷ 权益」这一层等价（0.3 ⇒ 约 0.3×权益）。

        这是"等权 K 只 / 风险平价 / 波动率目标"的通用表达 —— 组合侧只需给出权重。
        """
        self.used_primitives.add("target_weight")
        w = float(weight)
        if not (0.0 <= w <= 1.0):
            raise BadArgs(f"ctx.target_weight weight 须在 [0,1]：{weight!r}")
        eq = self.equity_now(at)
        if eq <= 0:
            raise BadArgs("ctx.target_weight 取不到权益（试跑权益表为空）")
        self.target_value(code, eq * w, lot=lot, reason=reason or f"target_weight {w:.4f}", at=at)

    def sell_all(self, reason: str = "", at: str | None = None) -> None:
        for c in self.held:
            self.sell(c, None, reason, at)

    def liquidate(self, reason: str = "", at: str | None = None) -> None:
        """组合级清仓（语义别名，便于风控表达）。"""
        self.sell_all(reason, at)

    def block_entries(self, from_t: str, to_t: str | None = None,
                      codes: list[str] | None = None) -> None:
        """滤除 [from_t, to_t] 窗口内的买单（暂停开新仓）；codes=None 表示全部标的。

        to_t 缺省 = 远未来；**只给日期（无时刻）时自动补 23:59:59** —— 分钟频下
        日期窗口须覆盖当日全部 bar 时刻（字符串比较）。
        """
        to = to_t or "9999-12-31 23:59:59"
        if to and " " not in to:
            to = to + " 23:59:59"
        self._blocks.append({"from": from_t, "to": to,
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
    #: 本 run **实际调用过**的状态反馈型原语名（升序；见 `loader.FEEDBACK_PRIMITIVES`）。
    #: 与加密/期货两域同口径（`pipeline` 用 getattr 兜底读取）；缺省空集 ⇒ 行为不变。
    primitives: set[str] = field(default_factory=set)


def run_manage(strategy: LoadedStrategy, state_dir: str | os.PathLike,
               bars_path: str | os.PathLike | None = None,
               anchors_dir: str | os.PathLike | None = None,
               bars_intraday_path: str | os.PathLike | None = None,
               intraday_cache: dict[str, Any] | None = None,
               ind_path: str | os.PathLike | None = None,
               capital: float | None = None) -> ManageResult:
    """逐事件驱动 manage(ctx)：**持仓时刻 ∪ 全部交易日（日结）**各调用一次；st 跨调用持久。

    日结事件的理由（契约 §3 修订）：组合风控在**空仓期**仍需推进 —— 清仓后暂停开仓
    必须持续发 block、滚动回撤收窄后才恢复；只按持仓时刻调用会让"暂停"失去载体。
    bars_path 供 ctx.bars()/ctx.field()（REQUIRES.fields 声明的指标列）使用；
    bars_intraday_path 供 ctx.intraday()（锚点规划的分钟 touch 推演，双快照模式）；
    ind_path 供 ctx.bars()/ctx.field() 补**指标列**（bars 快照只有价量列时，如 lake 直连装配）。
    """
    if strategy.manage is None:
        raise BadArgs("策略未定义 manage(ctx)")
    t0 = time.perf_counter()
    state = TrialState.load(state_dir)
    anchors_state = TrialState.load(anchors_dir) if anchors_dir else None
    st: dict[str, Any] = {}
    cache: dict[str, Any] = {}
    fields = list((strategy.requires or {}).get("fields") or [])
    decisions: list[dict[str, Any]] = []
    blocks: list[dict[str, Any]] = []
    scales: list[dict[str, Any]] = []
    #: 本次 manage 遍历里**实际调用过**的状态反馈型原语（跨事件并集；判据见 DEF-20261022-11/-12）
    used_primitives: set[str] = set()
    ev = set(state.events())
    if "date" in state.equity.columns:
        ev |= set(state.equity["date"].astype(str).tolist())
    events = sorted(ev)
    for t in events:
        ctx = ManageCtx(state, t, state.held_at(t), st,
                        bars_path=bars_path, fields=fields, cache=cache,
                        anchors_state=anchors_state,
                        intraday_path=bars_intraday_path,
                        intraday_cache=intraday_cache,
                        ind_path=ind_path, capital=capital)
        try:
            strategy.manage(ctx)
        except BadArgs:
            raise
        except Exception as e:  # noqa: BLE001 —— 策略代码错误归 bad_args（与 signals 同口径）
            raise BadArgs(f"manage(ctx) 执行失败 @ {t}：{type(e).__name__}: {e}"
                          + restricted_ns_hint(e)) from e
        decisions.extend(ctx._decisions)  # noqa: SLF001 —— 同一模块内的收集
        blocks.extend(ctx._blocks)
        scales.extend(ctx._scales)
        used_primitives |= ctx.used_primitives  # noqa: SLF001 —— 判据：用了哪些状态反馈原语
    dec = pd.DataFrame(decisions, columns=["ts_code", "time", "action", "qty", "frac", "note"])
    return ManageResult(decisions=dec, blocks=blocks, scales=scales,
                        events=len(events), seconds=time.perf_counter() - t0,
                        primitives=used_primitives)


def _side_rank(action: str) -> int:
    return 0 if action == "sell" else 1


#: A 股日结决策的"收盘确认时刻"偏移（秒）—— 15:00
ASHARE_DAY_OFFSET_S = 15 * 3600
#: 加密日结决策的"当日末刻"偏移（秒）—— 23:59:59
#:
#: 🔴 加密 7×24 **没有收盘时刻**，不能照抄 A 股的 15:00（2026-10-02 交付评估 B5）：
#: 日结决策的依据是 `equity[D]`（当日**末根**收盘算出，D 24:00 才可知），
#: 而 1h 网格上"补 15:00"会让引擎在 **D 16:00** 成交 ⇒ **前视 ≤8h**（1m 约 9h）。
#: 补当日末刻后 `next_open` 落到 **D+1 00:00**，与"日终信息次日开盘成交"一致。
CRYPTO_DAY_OFFSET_S = 23 * 3600 + 59 * 60 + 59


def _to_td_scalar(s: str, is_ts: bool, *, day_offset_s: float = ASHARE_DAY_OFFSET_S):
    """manage 决策的 ISO 字符串 → entries.time 同 dtype（带时刻模式保留时刻）。

    **纯日期补偏移**（带时刻模式专属）：日结/风控决策以日期串发出（DD 用当日
    收盘权益算出）——不补会 CAST 成当日 00:00，分钟层在**当日开盘**成交 = 前视。

    - **A 股**：补 `15:00`（收盘确认时刻）→ 下一根成交 = 次日开盘，与日线 NextOpen 语义一致。
    - **加密**：补 `23:59:59`（当日末刻，见 [`CRYPTO_DAY_OFFSET_S`]）——
      由 pipeline 按 market 传 `day_offset_s`；**缺省仍是 A 股的 15:00**，
      所以既有 A 股调用方逐位不变。
    """
    # 🔴 ISO 快路径（2026-10-11 性能修复）：原实现对**每一行**调 `pd.to_datetime`，
    #    它会做格式猜测（正则）——实测 2 年 manage run 里 83,668 次 `_guess_datetime_format_for_array`
    #    + 1,460 万次 `re.search`，是 manage 单轮 122 秒的主因。纯 ISO 串直接构造 Timestamp
    #    （免格式猜测），非 ISO 输入仍走原路径 ⇒ **语义与返回类型完全一致**。
    if isinstance(s, str):
        m = _ISO_DATE_RE.match(s)
        if m:
            y, mo, d = (int(x) for x in m.groups())
            ts = pd.Timestamp(y, mo, d)
            return ts + pd.Timedelta(seconds=day_offset_s) if is_ts else ts
        m = _ISO_TS_RE.match(s)
        if m:
            y, mo, d, h, mi, se = (int(x) for x in m.groups())
            ts = pd.Timestamp(y, mo, d, h, mi, se)
            return ts if is_ts else ts.normalize()
    ts = pd.to_datetime(s)
    if is_ts:
        if isinstance(s, str) and len(s) == 10:
            ts = ts + pd.Timedelta(seconds=day_offset_s)
        return ts
    return ts.normalize() if hasattr(ts, "normalize") else ts


#: **公开别名**（2026-10-18，task-3 阶段 2）：`pipeline` 一直 import 本模块的**私有**函数
#: `_to_td_scalar`（`pipeline._mgr_row_keys`）—— 架构审查把它列为"会被漏掉的 4 个地雷"之一：
#: 私有名跨模块调用 ⇒ 任何重构（合并三分域 / 改名 / 搬去域插件）都会**静默崩在运行时**，
#: 而门禁与静态检查都不管（`契约冻结清单.md` 只钉了 `runner.py` 的 `allow_short`）。
#: 这里给公开别名并让管线引用它：**行为逐位不变**（同一函数对象），只是把"事实上的公开面"
#: 变成"显式声明的公开面"。`_to_td_scalar` 保留（本模块内与既有测试仍在用）。
to_td_scalar = _to_td_scalar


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


def write_parquet_atomic(df: pd.DataFrame, path: str | os.PathLike) -> str:
    r"""**原子 + 读回**落 parquet —— 策略层落盘纪律的唯一正本（DEF-20261110-83，2026-11-11）。

    病灶（修复前）：`paper.py` 的权益合并与 `pipeline.py` 的段间累计权益**直接**
    `df.to_parquet(path)`：
      · **非原子** —— 中途抛错/磁盘满/进程被杀会在目标路径留下**半截 parquet**；
      · **无读回** —— 只信返回值，写成功与否没人核对。
    而 `equity_hist.parquet` / `state/equity.parquet` 正是**跨进程续跑的状态载体**
    （paper 的下一日 manage、account_loop 的下一段 manage 都从它算回撤）⇒ 被截断 =
    下一段用残缺权益曲线算风控，**没有任何一层会报错**（教科书式静默腐烂）。

    口径（与 `reports._write_text_atomic` 同款，文本版 vs parquet 版）：
      ① 写 `<name>.tmp`；
      ② **读回来核行数**（`len(df)` 必须相等，否则抛 —— 不许"写成功"就返回）；
      ③ `os.replace` 原子换名（同卷 rename 是原子操作，读者要么看到旧的、要么看到新的）。
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    df.to_parquet(tmp, index=False)
    back = pd.read_parquet(tmp)
    if len(back) != len(df):
        raise RuntimeError(
            f"落盘读回行数不符：{p} 期望 {len(df)} 行，实得 {len(back)} 行（写不完整）")
    os.replace(tmp, p)
    return os.fspath(p)


def write_decisions(df: pd.DataFrame, bars_path: str | os.PathLike,
                    out: str | os.PathLike, t_ty: str | None = None,
                    *, out_diag: dict | None = None,
                    keep_hold: bool = False) -> str:
    """最终决策序列落盘：time 列按 **bars 快照类型** CAST（引擎的 bars/decisions 类型一致性检查）。

    t_ty 显式给定时跳过探测（双快照模式：决策 CAST 成 intraday 的 TIMESTAMP 类型，
    而非 --bars 日线的 DATE —— 引擎在有 intraday 时按 decisions↔intraday 检查一致性）。

    `out_diag`（DEF-20261026-20，缺省 None）：落盘前**最后一道**列审计 —— 本函数同样只
    COPY 已声明列，非契约列在这里也会被丢掉。传 dict 即回填 `{"stage","extra_cols",…}`。

    `keep_hold`（**仅关键字、缺省 False**，方案 A / DEF-20261108-04 §7）：把单遍产物有的
    `signal` / `step` 两列**一并落盘**，并用与 `runner.run_to_parquet` 加密分支**同款的
    `ORDER BY time, action, ts_code, step`** —— 这样 `--keep-hold` 打开的 run 与单遍产物的
    **列集 + 行序**对齐，`sha256` 才有资格当等价性判据。
    🔴 缺省 False = 既有产物**逐字节不变**（`sel` 与 `ORDER BY` 都不动）。
    """
    if t_ty is None:
        t_ty = bars_time_type(bars_path)
    import duckdb
    d = df.copy()
    # 🔴 DEF-20261026-20：落盘前的最后一道列审计（`sel` 只挑已声明列 ⇒ 其余列在这里消失）。
    if out_diag is not None:
        from .decision_cols import warn_extra
        out_diag.update(warn_extra("write", d.columns))
    d["time"] = fmt_times(d["time"], t_ty)
    # 方案 A（keep_hold=True）：单遍产物里"策略没给显式数量"的 qty 是 **DOUBLE+NaN**
    # （`runner.run_to_parquet` 直出）⇒ 这里不转 Int64，否则 dtype 不同、sha 必不相等。
    # 缺省（keep_hold=False）路径**逐字不变**（照旧转 Int64）。
    _qty_nullish = bool(keep_hold and "qty" in d.columns and d["qty"].isna().all())
    if "qty" in d.columns and not _qty_nullish:
        d["qty"] = d["qty"].astype("Int64")
    elif "qty" not in d.columns:
        d["qty"] = pd.Series([pd.NA] * len(d), dtype="Int64")
    if "frac" in d.columns:
        d["frac"] = d["frac"].astype("Float64")
    else:
        d["frac"] = pd.Series([pd.NA] * len(d), dtype="Float64")
    con = duckdb.connect(":memory:")
    try:
        con.register("dec", d)
        p = os.fspath(out).replace("'", "''")
        # prio 透传（2026-10-01 review 修复）：见 merge 内注释 —— 原先只 COPY 6 列，
        # 使 manage 路径声明的同刻排序键在落盘时再次被丢弃。
        sel = "ts_code, CAST(time AS {}) AS time, action, qty, frac, note".format(t_ty)
        if "prio" in d.columns:
            d["prio"] = pd.to_numeric(d["prio"], errors="coerce").astype("Float64")
            sel += ", prio"
        # reduce_only 条件落盘（契约 v4，2026-10-03 review C-2）：只有加密 manage 平仓单
        # 会带该列 ⇒ A 股决策文件 schema 与改动前**逐位一致**（引擎按列存在性启用守门）。
        if "reduce_only" in d.columns:
            d["reduce_only"] = d["reduce_only"].fillna(False).astype(bool)
            sel += ", reduce_only"
        # weight 条件落盘（契约 v6 / P4，2026-10-19）：策略给出**目标权重**时才带该列
        # ⇒ 没有 weight 的决策文件 schema 与改动前**逐位一致**（引擎按列存在性启用协议）。
        if "weight" in d.columns:
            d["weight"] = pd.to_numeric(d["weight"], errors="coerce").astype("Float64")
            sel += ", weight"
        # 🔴 leverage / close_frac 条件落盘（契约 v7，2026-10-22；DEF-20261022-03）：
        #    · `leverage`   = 每笔杠杆（缺行/缺列 ⇒ 引擎回落全局 `--leverage`）；
        #    · `close_frac` = 部分平仓比例（缺 ⇒ 全平）。
        #    与 weight/prio/reduce_only 同款：**没有这两列时不写**（不是恒填 NULL）⇒
        #    既有 run 的 decisions 文件 schema 与改动前**逐位一致**（sha256 可核）。
        #    顺序固定在末尾（prio→reduce_only→weight→leverage→close_frac），
        #    保证"新增列只追加、不改既有列位置"。
        for _c in ("leverage", "close_frac"):
            if _c in d.columns:
                d[_c] = pd.to_numeric(d[_c], errors="coerce").astype("Float64")
                sel += f", {_c}"
        # 契约 v8（2026-11-08 / DEF-20261108-03 腿账本）：`leg` 腿标签**条件落盘**。
        # 与 leverage/close_frac 同款"列存在才 COPY"，但**不做数值归一**（leg 是字符串，
        # 强行 to_numeric 会把它整列变成 NULL = 三条同款"列在、值没了"的病）。
        # 缺列 ⇒ `sel` 不动 ⇒ 既有 run 的 decisions 文件逐字节不变（sha256 可核）。
        if "leg" in d.columns:
            sel += ", leg"
        # 契约 v9（B5 `stop_px`）：**列存在才 COPY**（与 leg/leverage 同款）⇒ 缺列时既有
        # run 的 decisions 文件逐字节不变；带列时按 DOUBLE 落盘（引擎按 Option<f64> 读）。
        if "stop_px" in d.columns:
            d["stop_px"] = pd.to_numeric(d["stop_px"], errors="coerce").astype("Float64")
            sel += ", stop_px"
        # 方案 A（DEF-20261108-04 §7，**仅 keep_hold=True 时**）：单遍产物还有 `signal`/`step`
        # 两列、**列顺序**与 `runner.run_to_parquet` 的加密分支一致，且按
        # `ORDER BY time, action, ts_code, step` 落盘 ⇒ 这里整段对齐（列序 + dtype + 行序），
        # sha256 才可能逐字节相等。**缺省关**（sel 与 ORDER BY 一个字都不动）。
        # W83 F11（2026-12-29）：缺省落盘排序补 `step`（同刻同标的同 action 的序号：反手 0=平旧/
        #   1=开新；`NULLS LAST` 显式钉死 NULL 位置）—— 旧 `ORDER BY time, action, ts_code`
        #   对同键多行顺序只靠 DuckDB 排序稳定性（审计 B-D8：8/8 当前 close 在前但非 SQL 保证）。
        #   `step` 不新增落盘列（sel 不变，只作为 ORDER BY 键；无 step 列时退回原键，A 股逐位不变）。
        _order = ("ORDER BY time, action, ts_code, step NULLS LAST"
                  if "step" in d.columns else "ORDER BY time, action, ts_code")
        if keep_hold:
            # 单遍产物的列序（runner 的 COPY 投影顺序）：
            _canon = ["ts_code", "time", "signal", "qty", "prio", "frac", "weight",
                      "leverage", "action", "note", "step", "reduce_only"]
            _cast = {"signal": "INTEGER", "step": "INTEGER", "qty": "DOUBLE",
                     "prio": "DOUBLE", "frac": "DOUBLE", "weight": "DOUBLE",
                     "leverage": "DOUBLE", "reduce_only": "BOOLEAN"}
            for _c, _t in _cast.items():
                if _c in d.columns:
                    if _t == "BOOLEAN":
                        d[_c] = d[_c].fillna(False).astype(bool)
                    else:
                        d[_c] = pd.to_numeric(d[_c], errors="coerce").astype(
                            "Int32" if _t == "INTEGER" else "float64")
            _parts = []
            for _c in _canon:
                if _c not in d.columns:
                    continue
                if _c == "time":
                    _parts.append("CAST(time AS %s) AS time" % t_ty)
                elif _c in ("signal", "step"):
                    # 显式 CAST：pandas 可空 Int32 经 register 后可能落成 BIGINT，
                    # 而单遍产物是 INTEGER ⇒ 不 CAST 就永远差一个 dtype、sha 必不等。
                    _parts.append("CAST(%s AS INTEGER) AS %s" % (_c, _c))
                else:
                    _parts.append(_c)
            if "leg" in d.columns:          # 契约外列只追加在末尾（保持 12 列前缀不变）
                _parts.append("leg")
            sel = ", ".join(_parts)
            _order = ("ORDER BY time, action, ts_code, step" if "step" in d.columns
                      else "ORDER BY time, action, ts_code")
            # 🔴 **写盘器也要同款**（2026-11-08 实测）：单遍产物是 pandas/`pyarrow` 写的
            # （`created_by = parquet-cpp-arrow 25.0.1`，1 row group，pandas metadata 带
            # RangeIndex），而 DuckDB `COPY` 写的是 `created_by = DuckDB v1.5.5`、3 row groups
            # ⇒ **内容逐位相同也会 sha 不等**。实测：把 keep-hold 产物用 pandas `to_parquet()`
            # 写盘后，与单遍产物 **sha256 逐字节相等**（2bf969be…）。
            # 所以 keep_hold 分支走 pandas 写盘；缺省分支照旧走 DuckDB COPY（一字不动）。
            _d2 = d.copy()
            _d2["time"] = pd.to_datetime(_d2["time"])
            _pcols = [_c for _c in _canon if _c in _d2.columns]
            if "leg" in _d2.columns:
                _pcols.append("leg")
            _d2 = _d2[_pcols].sort_values(
                ["time", "action", "ts_code"] + (["step"] if "step" in _pcols else []),
                kind="stable", na_position="last").reset_index(drop=True)
            # dtype 归一：pandas 可空扩展类型（Int32/Float64）写出去与单遍产物（numpy
            # int32/float64）的 arrow schema 不同 ⇒ 仍然 sha 不等。走一次
            # 「DuckDB 落临时 → pandas 读回 → to_parquet」把 dtype 归到同一套（实测 sha 相等）。
            _tmp = os.fspath(out) + ".tmp_normalize.parquet"
            con.register("dec2", _d2)
            con.execute(f"COPY (SELECT * FROM dec2) TO '{_tmp.replace(chr(39), chr(39) * 2)}' "
                        f"(FORMAT PARQUET)")
            pd.read_parquet(_tmp).to_parquet(os.fspath(out))
            try:
                os.remove(_tmp)
            except OSError:
                pass
            return os.fspath(out)
        con.execute(
            f"COPY (SELECT {sel} FROM dec {_order}) "
            f"TO '{p}' (FORMAT PARQUET)")
    finally:
        con.close()
    # 🔴 **写后读回**（DEF-20261110-83 / D-020，2026-11-11）：缺省分支此前 COPY 完就返回，
    # 只信 DuckDB 的返回值。单遍 runner 的同款路径已读回，两遍没有 —— 同一件事两套做法。
    # 判据：文件行数必须等于输入行数（`SELECT {sel} FROM dec` 无 WHERE，不丢行）。
    _con = duckdb.connect()
    try:
        _n_file = int(_con.execute(
            f"SELECT count(*) FROM read_parquet('{os.fspath(out).replace(chr(92), '/').replace(chr(39), chr(39) * 2)}')"
        ).fetchone()[0])
    finally:
        _con.close()
    if _n_file != len(d):
        raise RuntimeError(
            f"决策落盘读回行数不符：{out} 期望 {len(d)} 行，实得 {_n_file} 行（写不完整）")
    return os.fspath(out)


def entries_have_clock(entries: pd.DataFrame) -> bool:
    """entries.time 是否含时刻（>00:00:00）—— merge 与 pipeline 算拒单键**必须同源**。

    2026-10-01（全项目 review）：merge 用本判据决定是否给 manage 决策补 15:00，
    而 pipeline::_mgr_time_keys 原先用「bars 时间类型是否 TIMESTAMP」推断 —— 两者在
    「bars 为 TIMESTAMP 但 entries 值全为 00:00:00」（测试夹具/部分快照形态）时分歧：
    merge 不补而 pipeline 补，导致 (time, code, side) 键对不上引擎回传的 decision_time，
    **剪枝与 manage_rejects 计数静默为 0**（收敛判据失效；tests/test_manage.py 期望
    pruned==1 的用例即因此 FAIL）。现统一由本函数判定。
    """
    t = entries["time"]
    if not pd.api.types.is_datetime64_any_dtype(t):
        t = pd.to_datetime(t)
    return bool((t.dt.normalize() != t).any())


def merge(entries: pd.DataFrame, mgr: ManageResult,
          bars_has_clock: bool = False, *,
          day_offset_s: float = ASHARE_DAY_OFFSET_S,
          out_diag: dict | None = None,
          keep_hold: bool = False) -> pd.DataFrame:
    """entries（信号边沿）+ manage 决策 → 最终决策序列（契约 §4）。

    - **只保留 entry 的 buy 行**：manage 存在时出场由 manage 接管（信号下跌沿不自动卖）
    - blocks：窗口内买单滤除；scales：窗口内买单 qty × factor（要求显式 qty，否则 bad_args）
    - 排序：time 升序 → **同刻卖先于买** → ts_code；重复 (time, code, action) 去重保首个
    - time 列与 entries 同 dtype（引擎要求 bars/decisions 时间类型一致）
    - `day_offset_s`：日结决策（纯日期串）补的偏移秒数 —— A 股 `15:00`（缺省，
      **既有行为逐位不变**）/ 加密 `23:59:59`（见 [`CRYPTO_DAY_OFFSET_S`]，pipeline 按 market 传）
    - `out_diag`（DEF-20261026-20，**仅关键字、缺省 None**）：传入一个 dict 即回填本段的
      **列审计**（`{"stage","extra_cols"}`）。这里返回 DataFrame（不改返回类型
      —— 调用方含测试与 loop），所以用出参带回。它抓的是 **manage() 自己多写的列**
      （如决策 dict 里塞 `stop_loss`）：下面的 `_cols` 投影会把它们**静默丢掉**，
      引擎根本看不到 ⇒ 必须在这一层（= drop 现场）点出来。
    - `keep_hold`（**仅关键字、缺省 False**，方案 A / DEF-20261108-04 §7）：crypto 双向
      分支**保留 `action='hold'` 行**（并把 `signal`/`step` 一并透传），使两遍产物与单遍
      产物的**行集 + 列集**一致 ⇒ `sha256` 重新可作等价性判据。
      🔴 **缺省 False = 既有行为逐字节不变**（hold 行照旧被丢）；只有对拍时显式打开
      （CLI `--keep-hold`）。⚠️ 为什么默认不打开：hold 行占 99.15%（锚点 346,088/349,064），
      打开后所有两遍 run 的 decisions 体积 +99%，且**旧 run 不变 ⇒ 新旧不可 sha 互比**。
    """
    if entries.empty:
        raise BadArgs("entries 为空（信号未产生任何买入边沿？）")
    if not pd.api.types.is_datetime64_any_dtype(entries["time"]):
        entries = entries.copy()
        entries["time"] = pd.to_datetime(entries["time"])
    t_dtype = entries["time"].dtype
    is_ts = entries_have_clock(entries)

    def _to_td(s: str) -> Any:
        """manage 的 ISO 字符串时间 → entries.time 同 dtype（纯日期补偏移，见 _to_td_scalar）。"""
        return _to_td_scalar(s, is_ts, day_offset_s=day_offset_s)

    # 🔴 entries 侧的保留口径**按域分流**（2026-10-03）：
    # - A 股（缺省）：只保留 `buy` 行，出场由 manage 接管（`sell` 边沿不进决策）——既有行为逐位不变；
    # - 加密双向（runner 的 allow_short 分支产 `sig:*` note）：**开仓与平仓都要进**
    #   （空头靠 `sell` 开仓；信号平仓带 `reduce_only` 与 manage 互为兜底），
    #   只留 buy 会把**全部空头丢光**；但 `hold` 行必须排除 —— 引擎对未知 action 宽松，
    #   实测 `hold` 会被当 `buy` 执行（17 根保持窗 ⇒ 17 次连环加仓）。
    _notes = entries["note"].astype(str) if "note" in entries.columns else None
    _dual = bool(_notes is not None and _notes.str.startswith("sig:").any())
    if _dual:
        # 🔴 DEF-20261108-04 方案 A：`keep_hold=True` 时**保留 hold 行**（缺省 False = 既有行为
        #    逐字节不变）。为什么要它：放弃 hold 行 ⇒ 两遍产物与单遍产物形状不同 ⇒ `sha256`
        #    结构性永远不可能相等（锚点：丢 346,088/349,064 = 99.15% 的行）。
        #    ⚠️ 保留 hold 行的**风险已知**：引擎对未知 action 宽松（旧实测：`hold` 会被当 `buy`
        #    执行）；现引擎的 `decisions()` 用 `WHERE action IN ('buy','sell')` 过滤
        #    （`input.rs:927`）⇒ 保留是安全的，但**上游若换实现要重新核**。
        df = (entries.copy() if keep_hold
              else entries.loc[entries["action"] != "hold"].copy())
    else:
        df = entries.loc[entries["action"] == "buy"].copy()
    if "qty" not in df.columns:
        df["qty"] = pd.NA
    df["qty"] = df["qty"].astype("Int64")
    # 🔴 **entries 侧的逐笔仓位 `frac` 必须直通**（契约 v5 的**第二层**，缺陷单 DEF-20261016-07）：
    #     `signals()` 算出的逐笔仓位由 `runner.run_to_parquet` 写进 entries（那是 DEF-20261016-05
    #     修的第一层），而这里原先**无条件 `df["frac"] = pd.NA`** ⇒ 只要策略带 `manage`
    #     （**哪怕它一条决策都不发** —— 如 `crypto_trend_daily` 的 `manage()` 直接 return None）
    #     就走两遍路径、于是策略的仓位设计在**合并环节被静默抹平**，引擎退回全局
    #     `size_fraction`（每笔相同）：`engine_crypto.rs` 走 `(None, None) => cash × size_fraction`。
    #     实测（同策略、同区间 2023-11-01~2026-10-15、同成本与真实资金费、同 bars）：
    #       固定 size_fraction=0.05 → **+30.00%**（夏普 0.433 / MDD −29.2%）
    #       逐笔 frac（vol target）  → **+74.68%**（夏普 0.759 / MDD −27.5%）
    #       两跑**决策集逐位相同**（9,662 条 / 成交 6,944 笔 / 拒单 2,721 —— 只有仓位口径不同）
    #     ⇒ 不是精度差异，是**口径完全不同**；受害面 = vol target / 风险平价 / 仓位型市场闸门 /
    #       回撤闸门（一切"逐笔仓位"语言）。
    #     ⚠️ **缺列时保持原样（不加列、不填值）**：与 runner 的 frac / 契约 v4 的 `reduce_only`
    #     同款约定 —— 既有 run 的 decisions 文件**逐字节不变**（sha256 可核）。
    #     ⚠️ 用可空 `Float64`（与下面 manage 侧 `mg["frac"].astype("Float64")` 同源）：
    #     entries 从 parquet 读进来是 `float64 + NaN`，两侧不统一的话"空值"落盘口径会分叉。
    #     ⚠️ **非数值列 fail-closed**（不是静默 coerce 成 NULL）：把 VARCHAR/布尔占位悄悄变成
    #     "没有仓位"就是本单的同款病（列在、值没了），宁可报错。
    if "frac" in df.columns:
        try:
            df["frac"] = df["frac"].astype("Float64")
        except (TypeError, ValueError) as e:
            raise BadArgs(
                f"entries 的 frac 列不是数值（{type(e).__name__}: {e}）—— 契约 v5："
                f"frac = 保证金占可用现金比例（DOUBLE，值域 (0,1]），"
                f"请让 signals() 的 SQL 输出数值列（如 CAST(... AS DOUBLE)）") from e
    else:
        df["frac"] = pd.NA

    # ------- 契约 v6/v7 的可选列（weight / leverage / close_frac）：**条件**透传 -------
    #
    # 🔴 判据 = entries 侧有该列 **或** manage 侧有该列。两侧都没有 ⇒ 既不建列、也不落盘
    #    ⇒ 既有 run 的 decisions 文件**逐字节不变**（A 股全部落在"两侧都没有"这一支）。
    #    · `weight`     = 目标权重（契约 v6/P4）；manage 的 `ctx.target_weight` 也走它
    #      （2026-10-22 补：原先 manage 侧被无条件置 NA ⇒ 目标权重只能靠信号腿表达）；
    #    · `leverage`   = 每笔杠杆（契约 v7 / DEF-20261022-03 ②）；缺行/缺列 ⇒ 引擎回落全局；
    #    · `close_frac` = 部分平仓比例（契约 v7 / DEF-20261022-03 ③）；缺 ⇒ 全平。
    _mgr_cols = set(mgr.decisions.columns) if not mgr.decisions.empty else set()
    _opt_cols = [c for c in ("weight", "leverage", "close_frac")
                 if (c in df.columns) or (c in _mgr_cols)]
    for _c in _opt_cols:
        if _c not in df.columns:
            df[_c] = pd.NA
        df[_c] = pd.to_numeric(df[_c], errors="coerce").astype("Float64")
    # reduce_only（契约 v4）**提前归一**：下面的 `exit_scale` 要按"是不是平仓决策"筛行。
    # 判据与原来逐字一致（entries 侧或 manage 侧带该列即启用），只是把归一提到用之前。
    _has_ro = (((not mgr.decisions.empty) and ("reduce_only" in mgr.decisions.columns))
               or ("reduce_only" in df.columns))
    if _has_ro:
        df["reduce_only"] = (df["reduce_only"].fillna(False).astype(bool)
                             if "reduce_only" in df.columns else False)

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

    # prio 透传（2026-10-01 全项目 review 修复）：prio 是策略在信号 SQL 里声明的**同刻排序键**，
    # 引擎按它升序决定同刻多买的成交次序（input.rs / engine.rs）；但 merge 与 write_decisions
    # 原先只输出 6 列 → **manage 路径的 prio 静默失效**（同刻多买退化回代码序，槽位有限时
    # 成交对象不同、结果静默变化；真实产物对照：单遍 macd_csi1000 的 decisions_final 含 prio，
    # 两遍 b2_lowvol 只有 6 列）。manage 自身决策不带 prio → 置 NA 由引擎按缺省处理。
    _cols = ["ts_code", "time", "action", "qty", "frac", "note"]
    if "prio" in df.columns:
        _cols.append("prio")
    # 🔴 契约 v6（P4）`weight`（目标权重）与 prio 同族：它是**策略在信号 SQL 里声明**的口径，
    #    修前 `_cols` 不含 weight ⇒ 两遍路径**静默丢列** ⇒ 引擎退回 `size_fraction`
    #    （2026-10-21 实测：同一策略单遍 qty=25000、两遍掉到 95000 = 5.5 亿 vs 1 亿口径混用）。
    #    条件透传：entries 侧不带该列时输出 schema 与改动前逐位一致（A 股既有 run 不受影响）。
    #    ⚠️ 2026-10-22：判据从"entries 有该列"扩到 `_opt_cols`（entries **或** manage 有）——
    #    加密 `ctx.target_weight` 是 manage 侧产的，只按 entries 判会把目标权重静默丢掉。
    #    `leverage`/`close_frac`（契约 v7 / DEF-20261022-03）同族，一起条件透传。
    _cols.extend(_opt_cols)
    # reduce_only（契约 v4，2026-10-03 review C-2）：**只有加密 manage 产**（`ctx.close()`
    # 发的平仓单带 true）。条件透传，理由与 prio 同：A 股两侧都不带该列 ⇒ 输出 schema
    # 与改动前逐位一致；而加密侧两侧都带 ⇒ 引擎 input.rs 按列存在性启用「仅减仓」守门，
    # 把"参考态与终跑分叉后变成反向开仓"的陈旧平仓单改成**拒单**（可见、可计数）。
    # ⚠️ 2026-10-03 扩宽：**entries 侧也可能带该列**（加密双向策略的反手第一步 = 平旧，
    # 必须带该位 —— 否则同刻两条 sell 顺序颠倒时会变成"加空"）。
    # ⚠️ 2026-10-22：`_has_ro` 与 df["reduce_only"] 的归一已提前到 `exit_scale` 之前
    #    （那里要按"是不是平仓决策"筛行），此处只负责进 `_cols`。
    if _has_ro:
        _cols.append("reduce_only")
        if "reduce_only" in df.columns:
            df["reduce_only"] = df["reduce_only"].fillna(False).astype(bool)
        else:
            df["reduce_only"] = False      # entries（A 股信号买单）从来不是仅减仓
    # 契约 v8（2026-11-08 / DEF-20261108-03 腿账本）：`leg` 腿标签 **原样直通**。
    # 与 leverage/close_frac 同款"**列存在才透传**"（不做数值归一 —— leg 是字符串）：
    # 两侧都没有该列 ⇒ 不加列、不落盘 ⇒ 既有 run 的 decisions 逐字节不变。
    # （缺了这一句时：`write_decisions` 只 COPY 已声明列 ⇒ 策略写进 entries 的 leg 会在这里
    #   被 `_cols` 投影**静默丢掉**，引擎腿账本永远空表 —— 与 `stop_loss` 同款病。）
    if ("leg" in df.columns) or ("leg" in _mgr_cols):
        if "leg" not in df.columns:
            df["leg"] = pd.NA
        _cols.append("leg")
    # 🔴 契约 v9（2026-11-10/11，B5 的 `stop_px`）：价格触发型止损价位，**列存在才透传**。
    #    与 leg/leverage 同款：两侧都没有该列 ⇒ 不建列、不落盘 ⇒ 既有 run 逐字节不变。
    #    ⚠️ 这是"三处闸"里的第二处（runner 的 COPY 投影 → **这里 `_cols`** → write_decisions 的 `sel`）：
    #    只补一处的话列照样静默消失（B5 首版就漏了这三处，报告见 工作区 下 R5E止损改造_20261111 目录）。
    if ("stop_px" in df.columns) or ("stop_px" in _mgr_cols):
        if "stop_px" not in df.columns:
            df["stop_px"] = pd.NA
        df["stop_px"] = pd.to_numeric(df["stop_px"], errors="coerce").astype("Float64")
        _cols.append("stop_px")
    # ⚠️ 与上面的 `_opt_cols` 分开处理（Lead 2026-11-08 的写法建议是"加进 `_opt_cols`"，
    #    但那段会对列做 `pd.to_numeric(...).astype("Float64")` ⇒ 字符串 `leg` 会被整列
    #    变成 NULL（正是"列在、值没了"那种病）。所以走**独立分支**：只入 `_cols`、不做数值归一。
    #    语义与 `_opt_cols` 相同：两侧都没有该列 ⇒ 不建列、不落盘 ⇒ 既有产物逐字节不变。
    # 方案 A（DEF-20261108-04）`keep_hold=True` 时的列集对齐：单遍产物是 **12 列**
    # （含 `signal`/`step`），两遍缺这两列 ⇒ 形状不同、sha 不可比。这里**只在显式开
    # `keep_hold` 时**把 `signal` 透传；`step` 平时只做去重/排序键、**不进 `_cols`**
    # （不落盘），对拍时也一并放进落盘列（否则 `return out[_cols]` 会把它丢掉）。
    # 缺省不加 ⇒ 既有行为逐位不变。
    if keep_hold and ("signal" in df.columns):
        _cols.append("signal")
    if keep_hold and ("step" in df.columns):
        _cols.append("step")
    # `step`：**同刻同标的同 action 的序号**，只参与下面的去重键、不进 `_cols`（不落盘给引擎）。
    #
    # 🔴 为什么需要它（2026-10-02 审查修的真 bug）：加密的 `ctx.target()` 反手要发
    #    **两条同刻 sell**（先平多、再开空 —— 引擎协议是「每条决策朝目标走一步」），
    #    而原去重键 `(time, ts_code, action)` 把两条**当成重复**、只留第一条
    #    ⇒ `target(sym,"short")` 静默退化成「平仓」。实测复现：发 2 条 → merge 后 1 条。
    #
    #    去重本身不能删：它要挡的是**跨来源**重复（信号 entries 与 manage 对同一标的
    #    同刻发同向单）。所以给「刻意多步」一个显式区分位，而不是放宽判据。
    #    A 股侧不产 `step`（恒 NA）→ 去重键与改动前逐位等价。
    df = df.copy()
    # step：**entries 侧也可能产**（2026-10-03，加密反手的 0=平旧 / 1=开新 两步）；
    # A 股 entries 无该列 ⇒ 恒 NA ⇒ 去重键与改动前逐位等价。
    if "step" in df.columns:
        df["step"] = pd.to_numeric(df["step"], errors="coerce").astype("Int64")
    else:
        df["step"] = pd.NA
    # 🔴 **列审计**（DEF-20261026-20，2026-10-27）：`_cols` 投影就是"静默丢列"的现场。
    #    两侧（entries 侧信号列 + manage 侧决策列）里凡是**不在 decisions 契约**的列，
    #    从这里起就再也不会出现在产物里 ⇒ 引擎白名单也无从发现 ⇒ 必须现在出声。
    #    `step` 按设计不落盘（见上面的长注释），`INTENTIONAL_DROP` 里已登记，不算异常。
    if out_diag is not None:
        from .decision_cols import warn_extra
        _seen_cols = list(df.columns)
        if not mgr.decisions.empty:
            _seen_cols += [c for c in mgr.decisions.columns if c not in _seen_cols]
        out_diag.update(warn_extra("merge", _seen_cols))
    # `step` 通常**只做排序/去重键、不落盘**；但 `keep_hold=True` 时它已经在 `_cols` 里
    # （方案 A 要 12 列对齐）⇒ 这里去重，避免投影出同名列（pandas 会直接报"列名不唯一"）。
    _proj = _cols if "step" in _cols else _cols + ["step"]
    # 🔴 `stop_px` 兜底（B5，2026-11-11）：`_cols` 里声明了它，但 **entries 侧不一定带**
    #    （信号 SQL 没输出该列 / 单遍路径的中间产物没有它）⇒ `df[_proj]` 会 KeyError。
    #    这里与 `leg` 的同款处理一致：**只补到投影用的帧上**，值全 NA ⇒ 落盘仍 DOUBLE、
    #    语义等于"没声明价位"。
    if "stop_px" in _cols and "stop_px" not in df.columns:
        df["stop_px"] = pd.Series([pd.NA] * len(df), dtype="Float64")
    parts = [df[_proj]]
    if not mgr.decisions.empty:
        mg = mgr.decisions.copy()
        for col in ("qty", "frac", "note"):
            if col not in mg.columns:
                mg[col] = pd.NA
        # 契约 v8（腿账本）：`leg` 进了 `_cols` 但 manage 侧没产该列 ⇒ 补 NA，
        # 否则下面的 `mg[_proj]` 会 KeyError（字符串列，**不做数值归一**）。
        if ("leg" in _cols) and ("leg" not in mg.columns):
            mg["leg"] = pd.NA
        if ("stop_px" in _cols) and ("stop_px" not in mg.columns):
            mg["stop_px"] = pd.NA
        mg["time"] = mg["time"].map(_to_td)
        mg["qty"] = mg["qty"].astype("Int64")
        mg["frac"] = mg["frac"].astype("Float64")
        if "prio" in df.columns:
            mg["prio"] = pd.NA
        # weight / leverage / close_frac（契约 v6/v7）：**manage 侧有就用它**，没有则 NA。
        # ⚠️ 修前这里是 `mg["weight"] = pd.NA` 无条件置空 —— 加密 `ctx.target_weight`
        #    因此**永远发不出身份**（目标权重只能靠信号腿表达，2026-10-22 补）。
        # ⚠️ 缺该列时 `mg[col] = pd.NA`：与原来逐位一致（A 股 manage 从不产这三列）。
        for _c in ("weight", "leverage", "close_frac"):
            if _c in _cols:
                mg[_c] = (pd.to_numeric(mg[_c], errors="coerce").astype("Float64")
                          if _c in mg.columns else pd.NA)
        if _has_ro:
            mg["reduce_only"] = mg["reduce_only"].fillna(False).astype(bool)
        # manage 侧未声明 step 的（A 股全部、加密非 target 的）也置 NA
        mg["step"] = pd.to_numeric(mg.get("step"), errors="coerce").astype("Int64") \
            if "step" in mg.columns else pd.NA
        parts.append(mg[_proj])
    out = pd.concat(parts, ignore_index=True)
    # 🔴 `exit_scale`（契约 v7，2026-10-22 / DEF-20261022-03 ③）：与 `entry_scale` **严格对称** ——
    #    entry_scale 缩放窗口内**开仓**的 qty；exit_scale 缩放窗口内**平仓**的 `close_frac`。
    #    为什么需要：加密域原先没有任何"对已持仓生效"的缩仓手段（`entry_scale` 只作用于
    #    买单）⇒ 「回撤闸门 / 月度削峰 / 目标波动率再平衡」这一族表达不出来。
    #
    #    ⚠️ **必须放在 concat 之后**（第一版写在 entries 段 ⇒ 只作用于信号平仓边沿，
    #    而 manage 的 close/reduce 决策在 concat 前还不在表里 ⇒ "窗口内缩仓"对 manage
    #    平仓单**静默失效**；判据见 tests/test_crypto_manage.py ⑦c）。
    #    · 只作用在 `reduce_only=True` 的行（平仓语义）；非平仓行带 close_frac 会被引擎
    #      **拒单**（fail-closed），所以这里绝不无差别写列；
    #    · 行内已有 `close_frac=f` ⇒ `f × factor`；没有 ⇒ `1.0 × factor`（"全平"被缩成 factor）；
    #    · 缺 `exit_scales`（A 股、既有策略）⇒ 一根都不碰 ⇒ 与本改动前**逐字节一致**。
    _xs = getattr(mgr, "exit_scales", None) or []
    if _xs:
        t_out = out["time"].astype(str)
        is_close = (out["reduce_only"].fillna(False).astype(bool)
                    if "reduce_only" in out.columns
                    else pd.Series(False, index=out.index))
        if "close_frac" not in out.columns:
            out["close_frac"] = pd.Series(pd.NA, index=out.index, dtype="Float64")
        if "close_frac" not in _cols:
            _cols.append("close_frac")
        for s in _xs:
            f, t = str(s["from"]), str(s["to"])
            mask = (t_out >= f) & (t_out <= t) & is_close
            if s.get("codes"):
                mask &= out["ts_code"].isin(s["codes"])
            if bool(mask.any()):
                cur = pd.to_numeric(out.loc[mask, "close_frac"], errors="coerce")
                out.loc[mask, "close_frac"] = (
                    cur.fillna(1.0) * float(s["factor"])).astype("Float64")
    out["_rank"] = out["action"].map(_side_rank)
    # step 必须**显式**参与排序（2026-10-05 review CRITICAL-1 的连带加固）：加密反手的
    # 两条决策同刻、同标的、**同 action（都是 sell）**，只按 (time,_rank,ts_code) 排时
    # 先后只能靠 concat 顺序「碰巧」正确（信号腿 step=0 恒在 manage 的 NA 之前）。
    # 显式按 step 升序 + na_position='last' 后，无论 parts 顺序如何都是「先平旧(0) → 开新(1)
    # → manage(NA)」，与引擎 input.rs 的稳定排序（同键保文件序）合成完整保证。
    # A 股全部 step=NA ⇒ 键全等、稳定排序不动 ⇒ 逐位不变。
    out = (out.sort_values(["time", "_rank", "ts_code", "step"], kind="stable",
                           na_position="last")
              .drop(columns="_rank")
              .drop_duplicates(subset=["time", "ts_code", "action", "step"], keep="first")
              .reset_index(drop=True))
    # 方案 A 的 dtype 对齐：单遍产物由 `runner.run_to_parquet` 落盘，**策略不声明 qty 时
    # 那一列是 DOUBLE+NaN**；merge 上面统一转成 Int64 ⇒ 字节必不相等。仅 keep_hold 时、
    # 且整列都是空（策略没给显式数量）⇒ 转回 float64，与单遍 ref 对齐。
    # 有真实 qty 值时**保持 Int64**（那是契约口径，不为对拍改语义）。
    if keep_hold and "qty" in out.columns and out["qty"].isna().all():
        out["qty"] = out["qty"].astype("float64")
    # 🔴 `stop_px` 兜底（B5，2026-11-11）：`_cols` 里声明了它，但 `out` 可能来自
    #    entries/manage 两侧都**没有**该列的 concat ⇒ 投影会 KeyError。
    #    这里补一列全 NA ⇒ 落盘类型仍是 DOUBLE、值全 NULL（与"策略没声明"语义一致）。
    if "stop_px" in _cols and "stop_px" not in out.columns:
        out["stop_px"] = pd.Series([pd.NA] * len(out), dtype="Float64")
    return out[_cols]
