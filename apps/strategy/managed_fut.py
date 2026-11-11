# -*- coding: utf-8 -*-
r"""期货 manage 两遍路径的**状态读取 + ctx**（**期货版**，2026-10-13 接续轮）。

## 🔴 为什么不复用 `managed.py` / `managed_crypto.py`

| 维度 | A 股 `managed.py` | 加密 `managed_crypto.py` | **期货（本文件）** |
|:--|:--|:--|:--|
| 数量 | `qty: int`（**股**）、整手 100 股 | `size: float`（**名义/杠杆**） | `lots: int`（**手**）+ 合约乘数 |
| 方向 | 恒多头 | `direction` + 杠杆 | `direction` + **保证金占用** |
| 时间轴 | 逐 bar + 日结（15:00） | 逐 bar + 日结（23:59:59） | **交易日级** + 末日末根 bar 时刻 |
| 费用 | 佣金/印花/过户 | maker/taker/资金费 | **三档手续费（平今/平昨）+ 滑点按 tick** |
| 特有 | T+1、涨跌停、复权批次 | 强平、资金费 | **换月**、涨跌停封板、保证金 |
| 日结时刻 | 固定 15:00 | 固定 23:59:59 | 🔴 **不固定**（15:00 / 23:00 / 次日 02:30…）|

硬套任一份都会产出"看着像、语义不同"的行为。**日结时刻**这条尤其致命：期货的收市时刻
随品种与日/夜盘变化 ⇒ 没有任何固定 offset 能把"交易日"变成可执行时刻 ⇒ 决策对不上任何 bar
⇒ **一条都不成交而且不报错**（本项目最忌的静默失败）。故本模块的 `ctx.today` = 该交易日的
**末根 bar 时刻**（由 `state_fut` 三件套如实给出）。

## 决策契约

与另两域**逐列相同**（引擎 `input.rs` 共用）：`ts_code,time,action,qty,frac,reduce_only,step`。
- `action` 走**目标方向协议**：`buy`=目标做多 / `sell`=目标做空；持反向仓时**只平不反手**，
  反手要**两条**决策（本模块的 `target()`/`roll()` 替你展开并带 `step`）。
- `qty` = **整手**；`frac` = 保证金占权益比（引擎口径，二者只能给一个）。
- 平仓类决策**一律带 `reduce_only=True`**（本模块 `pos()` 读的是冻结参考态，与终跑实时态
  可能分叉 ⇒ 没有这个位，一条"本意平仓"的反向决策在终跑里会变成**开反向仓** —— 加密域
  2026-10-03 实测过这个真 bug）。
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from .errors import BadArgs
from .loader import LoadedStrategy, restricted_ns_hint

#: 三件套列契约（`state_fut` 的 `--emit-state` 产物）。缺列即 bad_args —— 别让
#: A 股/加密的状态表静默通过（它们的列名与语义都不同）。
REQUIRED_COLS: dict[str, list[str]] = {
    "trades": ["decision_time", "symbol", "time", "trading_day", "action", "side", "lots",
               "price", "fee", "fee_approx", "close_today", "pnl", "note"],
    "positions": ["trading_day", "time", "symbol", "side", "lots", "lots_today",
                  "entry_price", "entry_trading_day", "mark_price", "margin", "unrealized"],
    "equity": ["trading_day", "time", "cash", "equity", "margin_used", "unrealized"],
}
#: 混入这些列 ⇒ 状态目录是别的域的（报错时给出提示，别让人猜）
FOREIGN_MARKERS = ["qty", "ts_code", "adj_factor", "size", "direction", "leverage", "notional"]


@dataclass
class FutTrialState:
    """期货试跑状态三件套（只读）。"""

    trades: pd.DataFrame
    positions: pd.DataFrame
    equity: pd.DataFrame

    @classmethod
    def load(cls, state_dir: str | os.PathLike) -> "FutTrialState":
        d = os.fspath(state_dir)
        got: dict[str, pd.DataFrame] = {}
        for name in ("trades", "positions", "equity"):
            p = os.path.join(d, f"{name}.parquet")
            if not os.path.exists(p):
                raise BadArgs(f"期货状态三件套缺失：{p}（先跑 --market fut --trial --emit-state）")
            got[name] = pd.read_parquet(p)
        for name, want in REQUIRED_COLS.items():
            cols = list(got[name].columns)
            missing = [c for c in want if c not in cols]
            if missing:
                leaked = [c for c in FOREIGN_MARKERS if c in cols]
                hint = (f"；检测到异域契约列 {leaked} —— 这个状态目录是 A 股/加密的？"
                        if leaked else "")
                raise BadArgs(f"{name}.parquet 列契约不符，缺 {missing}{hint}")
        st = cls(**got)
        for k in ("positions", "equity"):
            st.__dict__[k] = st.__dict__[k].copy()
            st.__dict__[k]["_d"] = st.__dict__[k]["trading_day"].astype(str)
            st.__dict__[k]["_t"] = st.__dict__[k]["time"].astype(str)
        st.trades = st.trades.copy()
        st.trades["_d"] = st.trades["trading_day"].astype(str)
        # 预索引：按交易日查持仓/时刻（O(1)；逐事件扫全表在长区间上会拖垮管线）
        st._by_d = {str(k): v for k, v in st.positions.groupby("_d", sort=False)}
        st._eq_by_d = {str(k): v for k, v in st.equity.groupby("_d", sort=False)}
        return st

    def events(self) -> list[str]:
        """事件轴 = **交易日**（positions ∪ equity）。

        ⚠️ 与加密"逐 bar 时刻"不同：期货三件套是**交易日级**（口径天然按交易日，
        夜盘归下一交易日）。`equity` 也要并入 —— **空仓日没有 positions 行**，
        而那些日子正是"清仓后暂停开仓 / 择机再入"的载体（漏了它们，风控与再入
        就失去执行点）。
        """
        return sorted(set(self.positions["_d"].tolist()) | set(self.equity["_d"].tolist()))

    def held_at(self, day: str) -> pd.DataFrame:
        """某交易日的持仓明细（期货列）。空仓日返回空表。"""
        g = self._by_d.get(str(day))
        return self.positions.iloc[0:0] if g is None else g

    def time_of(self, day: str) -> str:
        """该交易日的**末根 bar 时刻**（= 决策可执行时刻）。

        优先取 positions 行；空仓日取 equity 行（两处同源同值）。取不到即**报错** ——
        返回空/猜测值会让决策对不上 bar 而静默不成交。
        """
        for tbl in (self.positions, self.equity):
            g = tbl.loc[tbl["_d"] == str(day), "_t"]
            if len(g):
                return str(g.iloc[0])
        raise BadArgs(f"状态三件套里没有交易日 {day} 的末根 bar 时刻（取不到就无法构造决策时刻）")


@dataclass
class FutManageResult:
    decisions: pd.DataFrame                  # ts_code,time,action,qty,frac,note,step,reduce_only
    events: int = 0
    seconds: float = 0.0
    #: 与另两域**接口兼容**：A 股的 `block_entries`/`entry_scale` 期货暂未实现。
    blocks: list[dict[str, Any]] = field(default_factory=list)
    scales: list[dict[str, Any]] = field(default_factory=list)
    #: 本 run 里 manage **实际调用过**的状态反馈型原语（判据来源，DEF-20261026-09）。
    #: 与 A 股 `ManageResult.primitives` / 加密 `CryptoManageResult.primitives` **同形同义**：
    #: `pipeline` 的 D1/D2 两条 fail-closed 用 `getattr(mgr, "primitives", ())` 取，
    #: 🔴 此前本类**没有这个字段** ⇒ 两条护栏对期货是死代码、产物 `primitives_used` 恒 `[]`
    #: （看起来像"没用任何原语"，实际是"没记账"）。
    primitives: set[str] = field(default_factory=set)


@dataclass
class FutManageCtx:
    """`manage(ctx)` 的上下文（期货语义）。"""

    state: FutTrialState
    today: str                       # 当前**交易日**（YYYYMMDD）
    held_df: pd.DataFrame
    st: dict[str, Any]               # 策略自己的跨调用状态
    bars_path: str | os.PathLike | None = None
    fields: list[str] = field(default_factory=list)
    cache: dict[str, Any] = field(default_factory=dict)
    equity_df: pd.DataFrame | None = None

    def __post_init__(self) -> None:
        self._decisions: list[dict[str, Any]] = []
        self._bars: dict[str, pd.DataFrame] | None = None
        #: 只记名、不改行为；供 `run_manage_fut` 汇总进 `FutManageResult.primitives`（判据用）。
        #: 名字取 `loader.TARGET_PRIMITIVES` / `FEEDBACK_PRIMITIVES` 里**已有**的键（不新造口径），
        #: 否则 `pipeline` 的 `used_primitives & set(_TGT_PRIMS)` 交集恒空 = 护栏继续是死代码。
        self.used_primitives: set[str] = set()
        #: 可执行时刻：本交易日的末根 bar 时刻（**不是** today 本身）
        self.at = self.state.time_of(self.today)

    # ---------- 只读视图 ----------

    @property
    def held(self) -> list[str]:
        """当前持仓标的（`ts_code` 口径的合约码）。"""
        return [] if self.held_df is None or self.held_df.empty else \
            self.held_df["symbol"].astype(str).tolist()

    def pos(self, symbol: str) -> dict[str, Any] | None:
        """某标的的持仓（无仓 ⇒ None）。

        返回：`symbol, side, lots, lots_today, entry_price, entry_trading_day,
        mark_price, margin, unrealized`。其中
        - `side` ∈ `long|short`
        - `lots` 是**手数绝对值**（方向看 `side`，不要用负手数）
        - `lots_today` = 该交易日开的今仓手数（**只作展示**：平今/平昨分档由引擎按批次判）
        ⚠️ 读的是**冻结参考态**（该交易日的日终快照），与终跑实时态可能分叉 ——
        故所有平仓决策必须带 `reduce_only`（见 `close()`）。
        """
        if self.held_df is None or self.held_df.empty:
            return None
        g = self.held_df.loc[self.held_df["symbol"].astype(str) == str(symbol)]
        if g.empty:
            return None
        r = g.iloc[0]
        return {"symbol": str(r["symbol"]), "side": str(r["side"]), "lots": int(r["lots"]),
                "lots_today": int(r["lots_today"]), "entry_price": float(r["entry_price"]),
                "entry_trading_day": str(r["entry_trading_day"]),
                "mark_price": float(r["mark_price"]), "margin": float(r["margin"]),
                "unrealized": float(r["unrealized"]), "trading_day": str(r["trading_day"])}

    @property
    def positions(self) -> pd.DataFrame:
        return self.held_df

    @property
    def equity(self) -> pd.DataFrame:
        return self.state.equity if self.equity_df is None else self.equity_df

    @property
    def trades(self) -> pd.DataFrame:
        return self.state.trades

    def equity_now(self, at: str | None = None) -> float:
        """当前权益（`equity_state_dir` 的**交易日级**权益表；`at` 缺省 = `self.today`）。

        DEF-20261026-09 同批补的只读原语：修前期货域**没有**这个入口，`fut_manage_demo.py`
        只能自己 `eq.loc[eq["trading_day"]==ctx.today,"equity"].iloc[-1]` 手搓（手搓的等价写法
        在参考态是幻想态时不会有任何提示）。

        - `at` 只接受**交易日**（8 位 `YYYYMMDD`）：期货状态是交易日级（夜盘归下一交易日），
          传时刻会静默取错日 ⇒ 直接拒绝（与 `field()` 同口径）；
        - 取"≤ 该交易日"的**最后一行**权益（停更/无持仓日不返回空）；
        - `at` 早于权益首行 ⇒ 用首行（返回 0 会让折算变成"清仓"）；
        - 取不到 / 非正 / NaN ⇒ **bad_args**（不静默按 0 算）。

        ⚠️ 分母口径：这是**当前轮/试跑**的权益（`equity_state_dir` 优先）。在 `trial` 锚点下
        它就是 `--capital 1e9` 的**幻想权益** ⇒ 拿它算目标手数会得到幻想规模的下单量
        （D2 拦的正是"目标原语 + 幻想参考态"这个组合；本方法只负责**把这件事记进
        `used_primitives`**，不改变任何行为）。
        """
        self.used_primitives.add("equity_now")      # 判据用（DEF-20261026-09）
        at = self.today if at is None else str(at)
        if len(at) != 8 or not at.isdigit():
            raise BadArgs(f"ctx.equity_now 的 at 须为 8 位交易日（如 20261013），实际 {at!r}")
        src = self.equity
        if src is None or len(src) == 0 or "equity" not in getattr(src, "columns", []):
            raise BadArgs("ctx.equity_now 取不到权益（试算权益表为空）—— 目标手数/风控需要权益作分母")
        s = src.copy()
        s["_d"] = s["trading_day"].astype(str)
        row = s.loc[s["_d"] <= at]
        if row.empty:
            row = s
        v = float(row.iloc[-1]["equity"])
        if not (v == v) or v <= 0:              # NaN 或非正
            raise BadArgs(f"ctx.equity_now 的权益非正（{v!r}）—— 无法按权益折算目标手数")
        return v

    # ---------- bars / 字段 ----------

    def _ensure_bars(self) -> dict[str, pd.DataFrame]:
        if self._bars is not None:
            return self._bars
        if not self.bars_path:
            raise BadArgs("ctx.field/code_bars 需要 bars 路径（run_manage_fut 会传）")
        if "bars" not in self.cache:
            df = pd.read_parquet(self.bars_path)
            col = "ts_code" if "ts_code" in df.columns else "symbol"
            df = df.copy()
            df["_sym"] = df[col].astype(str)
            df["_d"] = df["trading_day"].astype(str)
            self.cache["bars"] = df
            self.cache["bars_by"] = {s: g for s, g in df.groupby("_sym", sort=False)}
        self._bars = self.cache["bars_by"]
        return self._bars

    def code_bars(self, symbol: str) -> pd.DataFrame:
        return self._ensure_bars().get(str(symbol), pd.DataFrame())

    def ids(self) -> list[str]:
        """本轮回测**物化过的标的**（从 bars 里取；无 bars 时退化为状态表里出现过的标的）。

        用途：manage 在**空仓日**也要能遍历候选（`ctx.held` 只看持仓 ⇒ 清仓后就再也
        选不出标的，那正是"清仓后不再进"这类静默失效的来源）。
        """
        if self.bars_path:
            return sorted(self._ensure_bars().keys())
        return sorted(set(self.state.trades["symbol"].astype(str))
                      | set(self.state.positions["symbol"].astype(str)))

    def history(self, symbol: str, n: int, name: str = "close") -> list[float]:
        """本交易日（含）之前最近 `n` 根 bar 的某字段（**升序**）。

        防前视：只回看 `trading_day <= ctx.today`（夜盘归属已由装配层算好）。
        manage 里算均线/波动一律用它，**不要**自己去读全量 bars 再截 —— 那样很容易
        把未来几天也算进窗口（本仓最贵的一类错：错一天 = 前视一天，而且判据全绿）。
        """
        g = self.code_bars(symbol)
        if g is None or g.empty:
            return []
        g = g.loc[g["_d"] <= self.today].sort_values("time")
        return [float(x) for x in g[name].tail(int(n)).tolist()]

    def field(self, symbol: str, name: str, at: str | None = None) -> Any:
        """某标的在某交易日的字段（缺省 = 本交易日）——取该日**最后一根 bar** 的值。

        `at` 只接受**交易日**（期货状态是交易日级；传时刻会静默取错日 ⇒ 直接拒绝）。
        """
        at = self.today if at is None else str(at)
        if len(at) != 8 or not at.isdigit():
            raise BadArgs(f"ctx.field 的 at 须为 8 位交易日（如 20261013），实际 {at!r}")
        g = self.code_bars(symbol)
        if g is None or g.empty:
            return None
        g = g.loc[g["_d"] == at]
        if g.empty:
            return None
        return g.sort_values("time").iloc[-1][name]

    # ---------- 决策 ----------

    def _emit(self, symbol: str, action: str, *, lots: int | None, frac: float | None,
              reason: str, at: str | None, step: int | None = None,
              reduce_only: bool = False) -> None:
        if lots is not None and frac is not None:
            raise BadArgs("决策只能给一个数量口径（lots 或 frac）")
        self._decisions.append({
            "ts_code": symbol,                     # 决策契约的通用键
            "time": str(at or self.at),            # **末根 bar 时刻**（否则对不上 bar）
            "action": action,
            "qty": None if lots is None else int(lots),
            "frac": None if frac is None else float(frac),
            "note": reason,
            "reduce_only": bool(reduce_only),
            "step": step,
        })

    def close(self, symbol: str, reason: str = "", at: str | None = None,
              lots: int | None = None, *, step: int | None = None) -> None:
        """**平掉持仓**（缺省全平；`lots` 给部分手数）。

        按当前方向自动选 action：持多 → `sell`；持空 → `buy`。
        ⚠️ **空仓调用直接报错**：空仓发 `sell` 是**开空**、不是平仓。
        决策带 `reduce_only=True` ⇒ 引擎侧只允许"平掉反向持仓"，空仓/同向一律拒单
        （进 `rejects` 可观测），这是平仓语义的兜底。
        """
        p = self.pos(symbol)
        if p is None:
            raise BadArgs(f"ctx.close({symbol}) 但当前未持有 —— 空仓发反向决策会**开反向仓**；"
                          f"要开仓请用 ctx.open()/ctx.target()")
        n = p["lots"] if lots is None else min(int(lots), p["lots"])
        if n <= 0:
            raise BadArgs(f"ctx.close({symbol}, lots={lots}) 手数须为正")
        self._emit(symbol, "sell" if p["side"] == "long" else "buy", lots=n, frac=None,
                   reason=reason or "平仓", at=at, step=step, reduce_only=True)

    def open(self, symbol: str, direction: str, lots: int | None = None,
             frac: float | None = None, reason: str = "", at: str | None = None,
             *, step: int | None = None) -> None:
        """开/加仓到指定方向。数量二选一：

        - `lots` = **整手数**（1 万元档最常用：先看 `ctx.pos()` 的保证金再算能开几手）；
        - `frac` = **保证金占权益比**（引擎口径；`1.0` = 把全部权益当保证金 ⇒ 高杠杆，
          实测 `0.95` ≈ 9.5 倍名义、1 万元下撞 10 次强平）。

        ⚠️ 已持**同向**时是加仓；已持**反向**时引擎只**平掉**（一步），要反手请用 `target()`。
        """
        if direction not in ("long", "short"):
            raise BadArgs(f"ctx.open 的 direction 须为 'long'/'short'，实际 {direction!r}")
        if (lots is None) == (frac is None):
            raise BadArgs("ctx.open 须给且只给一个数量口径：lots（整手）或 frac（保证金占比）")
        if lots is not None and int(lots) <= 0:
            raise BadArgs(f"ctx.open 的 lots 须为正整数，实际 {lots!r}")
        if frac is not None and not (0.0 < float(frac) <= 1.0):
            raise BadArgs(f"ctx.open 的 frac 须在 (0,1]，实际 {frac!r}")
        self._emit(symbol, "buy" if direction == "long" else "sell",
                   lots=None if lots is None else int(lots),
                   frac=None if frac is None else float(frac),
                   reason=reason or f"开{direction}", at=at, step=step)

    def target(self, symbol: str, direction: str, lots: int | None = None,
               frac: float | None = None, reason: str = "", at: str | None = None) -> None:
        """把持仓调到**目标方向**（`long`/`short`/`flat`），自动展开成所需条数。

        引擎是「每条决策朝目标走**一步**」（持多时 `sell` 只平多、不反手）⇒ 反手要
        **两条**决策。两条带 `step`（0=平旧、1=开新）—— **没有 `step` 这两条会在
        `merge` 的 `(time, ts_code, action)` 去重里被折叠成一条**，反手静默退化成平仓。

        🔴 **记账（DEF-20261026-09）**：非 `flat` 的一律记 `target_qty` —— 这是期货域的
        **目标仓位原语**，它的决策量（平旧手数、开仓手数/`frac`）全部由 `pos()` 读的
        **冻结参考态**折出来 ⇒ 参考态是 `trial` 的幻想试跑态（`--capital 1e9`）时，
        平仓手数与开仓规模都按幻想持仓算，与加密 `target_weight` 同一个病。
        `flat` 只是 `close()` 的别名（只减不增、带 `reduce_only`）⇒ 与 `close()` 同口径，
        **不记**原语（否则"只用 close 的止损 manage"会被 D1/D2 误伤 —— 见
        `test_manage_anchor_failclosed.py` 的负对照④）。
        名字取 `loader.TARGET_PRIMITIVES` 里**已有**的键：期货没有 weight/notional 口径的
        目标原语（`frac` 是**开仓保证金占比**、不是目标权重）⇒ 不新造口径名，统一记 `target_qty`。
        """
        if direction not in ("long", "short", "flat"):
            raise BadArgs(f"ctx.target 的 direction 须为 'long'/'short'/'flat'，实际 {direction!r}")
        if direction != "flat":
            self.used_primitives.add("target_qty")     # 判据用（DEF-20261026-09）
        p = self.pos(symbol)
        cur = "flat" if p is None else p["side"]
        if cur == direction:
            return
        if direction == "flat":
            self.close(symbol, reason=reason or "平仓", at=at)
            return
        if cur != "flat":
            self.close(symbol, reason=reason or "反手-平", at=at, step=0)
        self.open(symbol, direction, lots=lots, frac=frac,
                  reason=reason or f"反手-开{direction}", at=at, step=1)

    def close_all(self, reason: str = "", at: str | None = None) -> None:
        """平掉全部持仓。"""
        for s in self.held:
            self.close(s, reason=reason, at=at)

    def roll(self, old_symbol: str, new_symbol: str, lots: int | None = None,
             frac: float | None = None, reason: str = "", at: str | None = None) -> None:
        """**换月**：平旧主力、开新主力（两条决策，`step` 0/1 保证不被去重折叠）。

        ⚠️ 引擎**自己**也会在 `in_universe` 落下时平掉旧主力（记 `action=roll`）——
        两条路不要同时用：要么交给引擎（`roll_close` 缺省开），要么用本方法显式换月
        （此时建议 `pl["no_roll"]=True`，避免平两次）。
        旧主力无仓时只开新主力（不报错）。
        """
        if old_symbol == new_symbol:
            raise BadArgs("ctx.roll 的旧/新主力不能是同一个合约")
        p = self.pos(old_symbol)
        if p is not None:
            self.close(old_symbol, reason=reason or f"换月-平{old_symbol}", at=at, step=0)
        self.open(new_symbol, "long" if (p is None or p["side"] == "long") else "short",
                  lots=lots, frac=frac, reason=reason or f"换月-开{new_symbol}", at=at, step=1)


def run_manage_fut(strategy: LoadedStrategy, state_dir: str | os.PathLike,
                   bars_path: str | os.PathLike | None = None, *,
                   equity_state_dir: str | os.PathLike | None = None) -> FutManageResult:
    """逐事件驱动 `manage(ctx)`：**每个交易日**调用一次（持仓日 ∪ 空仓日）；`st` 跨调用持久。

    🔴 **`state_dir` 与 `equity_state_dir` 必须分开传**（与 A 股 `anchors_dir=state_dir`、
    加密 `equity_state_dir` 同构，理由同源）：`state_dir` = **首轮幻想试跑**（锚点，保证
    "每一笔信号开仓都有出场计划"）；`equity_state_dir` = **当前轮真实试跑**（权益曲线，
    滚动回撤类风控要真实权益才可能触发）。两者混用会让 manage 看到的持仓是"上一轮已平掉的"
    ⇒ 对已平标的**不再发出场决策**、而终跑里它们又被开仓 ⇒ **孤儿仓位永不平仓**
    （加密域实测 BEV 持有 696 天 −86%、回撤 69.6% 全由这类仓位贡献）。
    """
    if strategy.manage is None:
        raise BadArgs("策略未定义 manage(ctx)")
    t0 = time.perf_counter()
    state = FutTrialState.load(state_dir)
    eq_state = state if equity_state_dir is None else FutTrialState.load(equity_state_dir)
    st: dict[str, Any] = {}
    cache: dict[str, Any] = {}
    fields = list((strategy.requires or {}).get("fields") or [])
    decisions: list[dict[str, Any]] = []
    #: 跨日**并集**：manage 实际调用过的状态反馈型原语（与另两域同形，判据来源）
    used_primitives: set[str] = set()
    events = sorted(set(state.events()) | set(eq_state.events()))
    for day in events:
        ctx = FutManageCtx(state, day, state.held_at(day), st, bars_path=bars_path,
                           fields=fields, cache=cache, equity_df=eq_state.equity)
        try:
            strategy.manage(ctx)
        except BadArgs:
            raise
        except Exception as e:  # noqa: BLE001 —— 策略代码错误归 bad_args（与 signals 同口径）
            raise BadArgs(f"manage(ctx) 执行失败 @ {day}：{type(e).__name__}: {e}"
                          + restricted_ns_hint(e)) from e
        used_primitives |= ctx.used_primitives  # noqa: SLF001 —— 判据：用了哪些状态反馈原语
        decisions.extend(ctx._decisions)  # noqa: SLF001 —— 同一模块内的收集
    dec = pd.DataFrame(decisions,
                       columns=["ts_code", "time", "action", "qty", "frac", "note", "step",
                                "reduce_only"])
    return FutManageResult(decisions=dec, events=len(events),
                           seconds=time.perf_counter() - t0,
                           primitives=used_primitives)
