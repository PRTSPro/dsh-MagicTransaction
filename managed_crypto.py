# -*- coding: utf-8 -*-
r"""加密域 manage(ctx) 两遍路径（manage 契约 · **加密版**）。

## 🔴 为什么不复用 `managed.py`

`managed.py` 是按 **A 股语义**写的，逐条都不适用于加密：

| 维度 | `managed.py`（A 股） | 本模块（加密） |
|:--|:--|:--|
| 持仓量 | `qty`（**整股**，`Int64`） | `size`（**小数**，`float`） |
| 方向 | 恒多头（**无 `direction` 列**） | `direction` ∈ `long/short` |
| 价格换算 | `entry_price_hfq`/`close_hfq`（复权因子） | **恒等**（加密无复权） |
| 平仓 | `ctx.sell(qty=...)` 可部分减仓 | **恒全平**（引擎 `pf.close` 不接受部分量） |
| 保证金 | 无 | `margin` / `leverage` / `unrealized` |
| 风控约束 | T+1 / 涨跌停 / 停牌 | 7×24 无约束，但有**强平** |

直接喂 A 股 ctx 会**静默错判**（整手截断小数仓位、把空头当多头算止损方向），
故单开本模块。**不共用**是结构保证，不靠纪律。

## ✅ 复用什么

**决策文件契约两域完全相同**（引擎侧 `input.rs`：`ts_code,time,action` + 可选 `qty`/`frac`/`prio`）
—— `materialize_bars_crypto` 已把 symbol 装进 `ts_code`。故：

- `merge()` / `write_decisions()` / `entries_have_clock()` **原样复用** `managed.py`
- 本模块只负责：**状态读取**（列契约不同）+ **ctx 语义**（方向/小数仓位）

## 给策略作者的 API

```python
def manage(ctx):
    for sym in ctx.held:
        p = ctx.pos(sym)                       # {"symbol","size","direction","entry_price",
                                               #  "mark_price","unrealized","leverage","margin",...}
        if p["direction"] == "long" and p["mark_price"] <= p["entry_price"] * 0.92:
            ctx.close(sym, reason="止损")       # 按当前方向自动选 action（多→sell / 空→buy）
        elif p["direction"] == "short" and p["mark_price"] >= p["entry_price"] * 1.08:
            ctx.close(sym, reason="止损")
```

### ⚠️ 止损/止盈**必须带方向**

多头亏在**价跌**、空头亏在**价涨**。`mark_price vs entry_price` 的比值判定
**不加方向就是错的**（这正是 A 股 ctx 不能复用的原因之一）。

### `ctx.target()` —— 目标方向（自动展开成所需决策序列）

引擎的协议是「每条决策朝目标走**一步**」（见 `engine_crypto.rs` 模块头）：
`sell` 持多时是**平多**，不是反手开空。故 `target()` 会自动发出**足够的决策条数**：

| 当前 | `target(code,"short")` 发出 |
|:--|:--|
| 持多 | `sell`（平多）→ `sell`（开空）—— **两条** |
| 空仓 | `sell`（开空）—— 一条 |
| 持空 | 无（已是目标态） |

⇒ **0/1 翻转信号做不了空**，因为框架每个边沿只发一条决策；要真做空就用 `target()`。
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from .errors import BadArgs
from .loader import LoadedStrategy

STATE_FILES = ("trades.parquet", "positions.parquet", "equity.parquet")

#: 加密状态三件套的列契约（正本 = `apps/strategy_rs/src/state_crypto.rs`）。
#: 加载时**逐列断言** —— 缺列或混入 A 股列要立刻报错，不能让下游静默按 A 股语义读。
REQUIRED_COLS = {
    "trades": ["decision_time", "symbol", "time", "date", "action", "side", "size",
               "price", "notional", "fee", "pnl", "note"],
    "positions": ["symbol", "time", "date", "size", "direction", "entry_price",
                  "entry_time", "leverage", "margin", "mark_price", "unrealized"],
    "equity": ["date", "cash", "equity", "margin_used", "unrealized"],
}

#: A 股契约的特征列 —— 出现即说明喂错了状态目录（或引擎版本不对）
ASHARE_MARKERS = ("ts_code", "qty", "entry_date", "defers", "gross")


@dataclass
class CryptoTrialState:
    """加密试跑状态三件套（只读）。"""

    trades: pd.DataFrame
    positions: pd.DataFrame
    equity: pd.DataFrame

    @classmethod
    def load(cls, state_dir: str | os.PathLike) -> "CryptoTrialState":
        d = os.fspath(state_dir)
        got: dict[str, pd.DataFrame] = {}
        for name in ("trades", "positions", "equity"):
            p = os.path.join(d, f"{name}.parquet")
            if not os.path.exists(p):
                raise BadArgs(f"加密状态三件套缺失：{p}（先跑 --trial --emit-state）")
            got[name] = pd.read_parquet(p)
        # 列契约断言：fail-closed，别让 A 股状态表静默通过
        for name, want in REQUIRED_COLS.items():
            cols = list(got[name].columns)
            missing = [c for c in want if c not in cols]
            if missing:
                leaked = [c for c in ASHARE_MARKERS if c in cols]
                hint = (f"；检测到 A 股契约列 {leaked} —— 这个状态目录是 A 股的？"
                        if leaked else "")
                raise BadArgs(f"{name}.parquet 列契约不符，缺 {missing}{hint}")
        st = cls(**got)
        st.positions["_t"] = st.positions["time"].astype(str)
        st.positions["_d"] = st.positions["date"].astype(str)
        st.trades["_t"] = st.trades["time"].astype(str)
        # 🔴 **预索引（2026-10-03 性能修复）**：`held_at` 原先每次事件都对**全表**做
        # `positions["date"].astype(str) == t`（实测 45,243 行 × 1,734 事件 ⇒ 单轮
        # manage **60.7 秒**，占整条回测管线的大头 —— 违反 AGENTS.md 硬约束 8 的
        # ≤3 分钟目标）。改成 groupby 查表后单次取值 O(1)。
        st._by_t = {str(k): v for k, v in st.positions.groupby("_t", sort=False)}
        st._by_d = {str(k): v for k, v in st.positions.groupby("_d", sort=False)}
        return st

    def events(self) -> list[str]:
        """事件时间轴 = positions 的**去重时刻**（持有期逐时刻一行 → 逐时刻事件）。

        ⚠️ `run_manage_crypto` 会把它与 `equity.date`（**纯日期**）取并集，
        故 `held_at` 必须两种形状都认（见下）。
        """
        return sorted(self.positions["_t"].unique().tolist())

    def held_at(self, t: str) -> pd.DataFrame:
        """某时刻（或某日）的持仓明细（加密列）。

        🔴 **纯日期事件也要取到持仓**（2026-10-02 交付评估 B4）：事件轴 =
        `positions` 时刻（`YYYY-MM-DD HH:MM:SS`）∪ `equity.date`（**纯日期**），
        而原先只按 `_t` 精确匹配 ⇒ 日结事件上 `held=[]`、`pos()→None`
        ⇒ `close_all()` / `target(flat)` **静默 no-op**（真 run 里 91 个日结事件全如此）。
        日结事件正是"组合风控在空仓期持续推进"的载体（清仓后暂停开仓、回撤收窄才恢复），
        静默失效 = 把 A 股模板（`b2_lowvol` 的 DD 清仓）移植过来**根本不清仓**。

        匹配规则：`t` 为纯日期（10 字符）→ 取该日**最后一个时刻**的持仓
        （日结决策依据的是当日末态权益）；否则按 `_t` 精确匹配。
        """
        if len(t) == 10:
            same_day = self._by_d.get(t)
            if same_day is None or same_day.empty:
                return self.positions.iloc[0:0]
            last_t = same_day["_t"].max()
            return same_day.loc[same_day["_t"] == last_t]
        g = self._by_t.get(t)
        return self.positions.iloc[0:0] if g is None else g


@dataclass
class CryptoManageResult:
    decisions: pd.DataFrame                      # ts_code,time,action,qty,frac,note（决策契约）
    #: A 股的 `block_entries`/`entry_scale`（窗口内拦单/缩仓）**加密暂未实现** ——
    #: 留空列表是为**接口兼容**（`pipeline` 会读 `mgr.blocks`/`mgr.scales`）。
    #: 要加请照 A 股语义重做：加密的"缩仓"是**改 frac**（保证金比例），不是改股数。
    blocks: list[dict[str, Any]] = field(default_factory=list)
    scales: list[dict[str, Any]] = field(default_factory=list)
    events: int = 0
    seconds: float = 0.0


class CryptoManageCtx:
    """加密 manage 上下文。**每次事件一个实例**，`st` 跨调用持久。"""

    def __init__(self, state: CryptoTrialState, today: str, held: pd.DataFrame,
                 st: dict[str, Any], *, bars_path: str | os.PathLike | None = None,
                 fields: list[str] | None = None,
                 cache: dict[str, Any] | None = None,
                 equity_df: pd.DataFrame | None = None) -> None:
        self._state = state
        self.today = str(today)
        self._held = held
        self.st = st
        self._bars_path = os.fspath(bars_path) if bars_path else None
        self._fields = [f for f in (fields or []) if f not in ("ts_code", "time")]
        self._cache = cache if cache is not None else {}
        self._decisions: list[dict[str, Any]] = []
        #: 权益来源（**当前轮真实试跑**）；None = 退回锚点状态（单状态调用时）
        self._equity = equity_df

    # ---------- 只读视图 ----------

    @property
    def held(self) -> list[str]:
        """当前持有标的（symbol 列表）。"""
        return sorted(self._held["symbol"].astype(str).tolist())

    def pos(self, symbol: str) -> dict[str, Any] | None:
        """单个持仓明细；未持有返回 None。

        返回的 `mark_price` = 该 bar 收盘，`entry_price` = 开仓价，`unrealized` = 浮动盈亏
        （与引擎账本同公式 `direction × size × (mark − entry)`）。
        ⚠️ 止损/止盈判定**必须带 `direction`**：多头亏在价跌、空头亏在价涨。
        """
        r = self._held.loc[self._held["symbol"].astype(str) == symbol]
        if r.empty:
            return None
        r = r.iloc[0]
        return {
            "symbol": symbol,
            "size": float(r["size"]),
            "direction": str(r["direction"]),
            "entry_price": float(r["entry_price"]),
            "entry_time": str(r["entry_time"]),
            "mark_price": float(r["mark_price"]),
            "unrealized": float(r["unrealized"]),
            "leverage": float(r["leverage"]),
            "margin": float(r["margin"]),
        }

    def positions(self) -> pd.DataFrame:
        """当前持仓表（加密列，见 `REQUIRED_COLS`）。"""
        return self._held.drop(columns=["_t", "_d"], errors="ignore").copy()

    def equity(self) -> pd.DataFrame:
        """日级权益（`date, cash, equity, margin_used, unrealized`）。

        来源 = `equity_state_dir`（**当前轮真实试跑**）优先，未给时退回锚点状态。
        ⚠️ 两者**不能混**：锚点（首轮幻想态）的权益是 `--capital 1e9` 的平坦直线，
        拿它算滚动回撤 ⇒ 风控永不触发（见 `run_manage_crypto` 的说明）。
        """
        src = self._equity if self._equity is not None else self._state.equity
        return src.copy()

    def trades(self) -> pd.DataFrame:
        """试跑成交明细（加密列）。"""
        return self._state.trades.drop(columns=["_t"], errors="ignore").copy()

    def bars(self) -> pd.DataFrame:
        """持仓标的的 bars 快照（`ts_code,t,<REQUIRES.fields>`）。"""
        return self._ensure_bars()["df"]

    def code_bars(self, symbol: str) -> pd.DataFrame:
        b = self.bars()
        return b.loc[b["ts_code"].astype(str) == symbol]

    def field(self, symbol: str, name: str, at: str | None = None) -> Any:
        """取某标的某字段在 `at`（缺省 `self.today`）的值；无数据返回 None。"""
        df = self._ensure_bars()["df"]
        t = str(at or self.today)
        r = df.loc[(df["ts_code"].astype(str) == symbol) & (df["t"].astype(str) == t)]
        if r.empty or name not in r.columns:
            return None
        v = r.iloc[0][name]
        return None if pd.isna(v) else v

    def _ensure_bars(self) -> dict[str, Any]:
        """按需物化持仓标的的 bars 快照（跨事件缓存；空仓时返回空表不报错）。

        🔴 **基础列与计算列必须分开判**（2026-10-03 review `crypto-manage/close` 残留）：
        原先 `sel = [c for c in cols if c.split(" AS ")[-1] in have or c == "ts_code"]`
        把计算列 `CAST(time AS VARCHAR) AS t` 的**别名 `t`** 当成"快照里没有的列"剔除，
        而下面的 SQL 仍 `ORDER BY ts_code, t` ⇒ **恒 BinderException**：`ctx.bars()` /
        `ctx.field()` / `ctx.code_bars()` 三个文档化原语**全不可用**（加密的 ATR 类
        止损根本写不出来），且报错指向 SQL 而不是调用方，排查成本高。
        A 股同名函数（`managed._ensure_bars`）用**固定 sel**、缺列由 SELECT 显性报错，
        这里同向，但把"缺列"提前成人读 `BadArgs`，不让 DuckDB 的 Binder Error 兜底。
        """
        key = "bars"
        if key in self._cache:
            return self._cache[key]
        # 计算列（别名，恒保留）：ts_code 与 t=CAST(time AS VARCHAR)
        calc = ["ts_code", "CAST(time AS VARCHAR) AS t"]
        # 基础列（`REQUIRES.fields` 声明的字段）**必须**在快照里，缺则 fail-closed
        empty = {"df": pd.DataFrame(columns=["ts_code", "t"] + self._fields)}
        if not self._bars_path:
            self._cache[key] = empty
            return empty
        import duckdb

        codes = sorted(set(self._state.positions["symbol"].astype(str).tolist()))
        if not codes:
            self._cache[key] = empty
            return empty
        lit = ", ".join("'" + c.replace("'", "''") + "'" for c in codes)
        con = duckdb.connect(":memory:")
        try:
            con.execute(
                f"CREATE VIEW bars AS SELECT * FROM read_parquet('"
                f"{self._bars_path.replace(chr(39), chr(39) * 2)}')")
            have = {r[0] for r in con.execute("DESCRIBE bars").fetchall()}
            lack = [c for c in ("ts_code", "time") if c not in have]
            if lack:
                raise BadArgs(f"加密 bars 快照缺基础列 {lack}（快照列：{sorted(have)}）"
                              f"—— ctx.bars()/field()/code_bars() 的时间轴依赖它们")
            missing = [c for c in self._fields if c not in have]
            if missing:
                raise BadArgs(
                    f"加密 bars 快照缺 REQUIRES.fields 声明的列 {missing}"
                    f"（快照列：{sorted(have)}）—— ctx.bars()/ctx.field()/ctx.code_bars() "
                    f"要的就是这些字段；装配侧须把它们装进 bars")
            sel = ", ".join(calc + list(self._fields))
            df = con.execute(
                f"SELECT {sel} FROM bars WHERE ts_code IN ({lit}) ORDER BY ts_code, t").df()
        finally:
            con.close()
        out = {"df": df}
        self._cache[key] = out
        return out

    # ---------- 决策 ----------

    def _emit(self, symbol: str, action: str, *, frac: float | None,
              reason: str, at: str | None, step: int | None = None,
              reduce_only: bool = False) -> None:
        self._decisions.append({
            "ts_code": symbol,               # 决策契约的通用键；加密域承载 symbol
            "time": str(at or self.today),
            "action": action,
            "qty": None,                     # 加密小数仓位走 frac（引擎 qty 是 i64）
            "frac": None if frac is None else float(frac),
            "note": reason,
            # `reduce_only`（契约 v4，2026-10-03 review C-2）：**平仓单必须带** ——
            # 本模块的 `pos()` 读的是冻结参考态，与终跑实时态可能分叉，而加密引擎是
            # 目标方向协议（空仓 buy = 开多、持多 buy = 加多）⇒ 不带这个位，陈旧的
            # 平仓单就会变成反向开仓（实测终跑 125 笔成交全是 buy、0 笔平仓）。
            "reduce_only": bool(reduce_only),
            # `step`：**同刻同标的同 action 的序号** —— 让「刻意多步」与「重复决策」
            # 在 `merge` 的去重里能区分开（详见 managed.merge 的注释）。
            # 只有 `target()` 反手会用到（0=平旧、1=开新）；其余决策为 None。
            "step": step,
        })

    def close(self, symbol: str, reason: str = "", at: str | None = None,
              *, step: int | None = None) -> None:
        """**平掉当前持仓**（全平 —— 引擎 `pf.close` 不接受部分量）。

        按当前方向自动选 action：持多 → `sell`；持空 → `buy`。
        ⚠️ 空仓时调用是**开仓**（`sell` 在空仓时开空）—— 故本方法先查方向，
        空仓直接报错，避免"想平仓结果开了空"。

        `step` 由 `target()` 内部传入（同刻多步的序号）；策略直接调用时留空。

        🔴 **决策带 `reduce_only=True`**（2026-10-03 review C-2）：本方法的 action 由
        `self.pos()`（**冻结参考态**）的方向决定，而终跑实时态可能与参考态分叉 ——
        没有这个位，一条"本意平空"的 buy 在空仓/持多的终态里会变成**开多/加多**。
        引擎对 reduce_only 的决策只允许「平掉反向持仓」，空仓或同向**一律拒单**
        （进 rejects 可观测），这才是平仓语义的可靠兜底。
        """
        p = self.pos(symbol)
        if p is None:
            raise BadArgs(f"ctx.close({symbol}) 但当前未持有 —— 空仓发 sell 会**开空**，"
                          f"不是平仓。要开仓请用 ctx.open()/ctx.target()")
        self._emit(symbol, "sell" if p["direction"] == "long" else "buy",
                   frac=None, reason=reason or "平仓", at=at, step=step,
                   reduce_only=True)      # 🔴 C-2：引擎侧只允许「平掉反向持仓」

    def open(self, symbol: str, direction: str, frac: float | None = None,
             reason: str = "", at: str | None = None,
             *, step: int | None = None) -> None:
        """开/加仓到指定方向。`frac` = 投入**可用现金**的比例作为保证金（引擎口径）。

        ⚠️ 已持同向时是**加仓**；已持反向时引擎会**平掉**（一步），要反手请用 `target()`。
        """
        if direction not in ("long", "short"):
            raise BadArgs(f"ctx.open 的 direction 须为 'long'/'short'，实际 {direction!r}")
        if frac is not None and not (0.0 < frac <= 1.0):
            raise BadArgs(f"ctx.open 的 frac 须在 (0,1]，实际 {frac!r}")
        self._emit(symbol, "buy" if direction == "long" else "sell",
                   frac=frac, reason=reason or f"开{direction}", at=at, step=step)

    def target(self, symbol: str, direction: str, frac: float | None = None,
               reason: str = "", at: str | None = None) -> None:
        """把持仓调到**目标方向**（`long`/`short`/`flat`），自动展开成所需决策条数。

        引擎协议是「每条决策朝目标走**一步**」（`sell` 持多时只平多，不反手），
        故反手需要**两条**决策 —— 本方法替你发。详见模块头部的对照表。

        🔴 两条决策带 `step` 序号（0=平旧、1=开新）。**没有它这两条会在 `merge` 的
        `(time, ts_code, action)` 去重里被折叠成一条**，反手静默退化成平仓
        （2026-10-02 审查发现的真 bug，见 `managed.merge` 的注释）。
        """
        if direction not in ("long", "short", "flat"):
            raise BadArgs(f"ctx.target 的 direction 须为 'long'/'short'/'flat'，实际 {direction!r}")
        p = self.pos(symbol)
        cur = "flat" if p is None else p["direction"]
        if cur == direction:
            return
        if direction == "flat":
            self.close(symbol, reason=reason or "平仓", at=at)
            return
        if cur != "flat":
            # 第一步：平掉当前反向持仓（step=0）
            self.close(symbol, reason=reason or "反手-平", at=at, step=0)
        # 第二步：开新方向（step=1；无旧仓时也标 1，与"平旧"永不同键）
        self.open(symbol, direction, frac=frac,
                  reason=reason or f"反手-开{direction}", at=at, step=1)

    def close_all(self, reason: str = "", at: str | None = None) -> None:
        """平掉全部持仓。"""
        for s in self.held:
            self.close(s, reason=reason, at=at)


def run_manage_crypto(strategy: LoadedStrategy, state_dir: str | os.PathLike,
                      bars_path: str | os.PathLike | None = None, *,
                      equity_state_dir: str | os.PathLike | None = None
                      ) -> CryptoManageResult:
    """逐事件驱动 `manage(ctx)`：**持仓时刻 ∪ 全部交易日**各调用一次；`st` 跨调用持久。

    日结事件的理由与 A 股一致：组合风控在**空仓期**仍需推进（清仓后暂停开仓要持续
    发决策、滚动回撤收窄后才恢复）；只按持仓时刻调用会让"暂停"失去载体。

    🔴 **`state_dir` 与 `equity_state_dir` 必须分开传**（2026-10-03 修的结构性缺陷，
    与 A 股 `run_manage(..., anchors_dir=state_dir)` 同构）：

    - `state_dir` = **首轮幻想试跑**（不限槽位、只喂买入）⇒ 持仓/成交锚点。用它做锚点，
      才能保证"**每一笔信号买入都有出场计划**"（跑到区间末都在表里）。
    - `equity_state_dir` = **当前轮真实试跑** ⇒ 权益曲线。风控（滚动回撤）要真实权益，
      用幻想态（`--capital 1e9` 平坦）算 DD 会**永不触发**。

    原先只有 `state_dir` 且 pipeline 传的是**随轮次变化的 ref_state** ⇒ 第 2 轮起，manage
    看到的持仓是"第 1 轮决策已经平掉后的" ⇒ **对已平标的不再发出场决策**，而终跑里这些
    标的又被买入（决策集不同）⇒ **无人平仓**。实测：BEAMXUSDT 持有 696 天、−86%，
    组合最大回撤 69.6% 全由这类"孤儿仓位"贡献。
    """
    if strategy.manage is None:
        raise BadArgs("策略未定义 manage(ctx)")
    t0 = time.perf_counter()
    state = CryptoTrialState.load(state_dir)
    eq_state = state if equity_state_dir is None else CryptoTrialState.load(equity_state_dir)
    st: dict[str, Any] = {}
    cache: dict[str, Any] = {}
    fields = list((strategy.requires or {}).get("fields") or [])
    decisions: list[dict[str, Any]] = []
    ev = set(state.events())
    if "date" in eq_state.equity.columns:
        ev |= set(eq_state.equity["date"].astype(str).tolist())
    events = sorted(ev)
    for t in events:
        ctx = CryptoManageCtx(state, t, state.held_at(t), st,
                              bars_path=bars_path, fields=fields, cache=cache,
                              equity_df=eq_state.equity)
        try:
            strategy.manage(ctx)
        except BadArgs:
            raise
        except Exception as e:  # noqa: BLE001 —— 策略代码错误归 bad_args（与 signals 同口径）
            raise BadArgs(f"manage(ctx) 执行失败 @ {t}：{type(e).__name__}: {e}") from e
        decisions.extend(ctx._decisions)  # noqa: SLF001 —— 同一模块内的收集
    dec = pd.DataFrame(decisions,
                       columns=["ts_code", "time", "action", "qty", "frac", "note", "step",
                                "reduce_only"])
    return CryptoManageResult(decisions=dec, events=len(events),
                              seconds=time.perf_counter() - t0)
