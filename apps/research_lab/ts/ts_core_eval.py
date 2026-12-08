# -*- coding: utf-8 -*-
"""时序多空口径层 v5（ts_core_eval）—— 从 multi_eval5.py 逐位移植，自包含。

设计边界
--------
* 本文件是**时序多空赛道**的口径正本，与 Lead 的「1h 横截面赛道」(apps/research_lab/
  eval_core.py) 完全隔离：不 import、不复用其任何读数或 key。
* 口径逐位对齐 `工作区/研究工场_多币赛道_20261119/multi_eval5.py`（v5：2× 杠杆、
  满仓、逐仓、复利、10 仓上限、入库优先+24h 冷却重排、相对回撤改善 ≥1.6×）。
  数据工具内联自 multi_eval2.py（M2），回合/统计内联自 multi_eval.py（V1）。
* 对拍：`_parity_probe.py` 用同一面板/同一因子逐键比对两边读数一致（容差 0）。

唯一有效读数 = evaluate_factor() 返回的 metrics Series；人读文本仅供人看，不进结论。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- 常量（逐位对齐 multi_eval5）
#: 一年多少根 bar。**必须随面板频率变**：1h=8760 / 4h=2190 / 日频=365。
#: W21（2026-12-07）：原为硬编码 8760 —— 换成 4h 面板时年化、费用、夏普会**静默放大 4 倍**
#: （同 `eval_core` 2026-11-26 踩过的那个坑）。现改为读 `freq_adapt.apply_env()` 写的环境变量，
#: **缺省 8760 ⇒ 1h 与全部历史 run 逐位不变**；4h 跑批由 `freq_adapt` 自动写 2190。
#: ⚠️ 频率写错的兜底不看这里 —— 见 `ts_evaluator.TsEvaluator.setup()` 的面板频率自检（fail-closed）。
BARS_YEAR = int(os.environ.get("ADATA_RESEARCH_BARS_YEAR", "8760") or 8760)
COST_MAKER = 0.0004
COST_TAKER = 0.0010
COST = COST_MAKER                      # V1 round_trips 默认费率
# ---- 资金费（2026-12-03 老板批「补资金费口径」）----
# 口径：把资金费计入**净年化**（收与支都算），旧 `TS_ann` 保留为**价格口径**（不含资金费）。
# 🔴 面板列语义（实测，别混）：
#   `$funding_sum` = 该 bar 内**结算费率之和**（`sum(funding_rate)`，panel_crypto 出）⇒ 直接乘权重；
#   `$fund`        = **ffill 后的单次结算费率**（`multi_panel2.py:135,172`：
#                    `date_trunc('hour', funding_time)` 落桶后按标的 ffill 到每根 bar）
#                    ⇒ 每根 bar 只能按 1/周期 折算，否则会按 8 倍重复计费。
# 结算周期逐标的实测（2026-12-03，`crypto.funding` 全库 663 只）：
#   4h = 479 只 / 8h = 184 只（mode = median，逐标的稳定）⇒ **必须逐标的取周期**，
#   用常数 8h 会让 4h 标的少收一半。取不到周期时回落本常量并在 `TS_fund_note` 记明。
FUNDING_PERIOD_H = 8.0

LEV = 2.0
MAX_HOLD = 10
MIN_AVG_NOTIONAL = 1.2
MDD_BUDGET = 0.2041
DD_IMPROVE_GATE = 1.6
MMR = 0.004
REBAL_BARS = 24
FEE_CAP = 0.30

PERM_N = 30
PERM_SEED = 20261122
PERM_GATE = 90.0

#: 🔴 **`MAE95` 门按频率分档（单一定义处，别处一律用 `mae_gate()`，不许再写死数值）**。
#: 老板 2026-12-03 定「MAE_GATE 按频率分档（1h 保持 0.10，4h 值待基线实测后填）」；
#: 2026-12-07 18:47 拍板 **4h = 0.20**（依据见 `.agents\docs\研究工场.md` §20.6.14：
#: W21 基线 4h/1h 的 `TS_mae_p95` 中位比 **1.91×**、`≤0.20` 通过 **12/24** vs 1h 的 9/24）。
#: 回滚：把本表 4h 项改回 0.10（或 `ADATA_TS_MAE_GATE=0.10` 临时覆盖），再跑 `tests\test_ts_migration_fixes.py`。
MAE_GATE_BY_FREQ = {"1h": 0.10, "4h": 0.20}
#: 表里查不到（日频/未知）时的兜底 = 历史值 0.10
MAE_GATE_FALLBACK = 0.10
#: `BARS_YEAR → 频率标签`（8760=1h / 2190=4h / 365=日频）
FREQ_OF_BARS_YEAR = {8760: "1h", 2190: "4h", 365: "1d"}


def mae_gate(bars_year: int | None = None) -> float:
    """当前生效的 MAE95 门（**按频率分档**）。

    - 频率由 `bars_year`（缺省取模块级 `BARS_YEAR`，它会由 `TsEvaluator._apply_bars_year()` 自愈）推出；
    - `ADATA_TS_MAE_GATE` 可**显式覆盖**（只给实验用，覆盖会在 `evaluate_factor` 的 note 里留痕）；
    - 表里查不到 ⇒ `MAE_GATE_FALLBACK`（0.10，与历史一致）。
    """
    env = os.environ.get("ADATA_TS_MAE_GATE", "").strip()
    if env:
        try:
            return float(env)
        except ValueError:
            print(f"⚠ ADATA_TS_MAE_GATE={env!r} 不是数字 ⇒ 忽略，按分档表取", flush=True)
    by = int(bars_year if bars_year is not None else BARS_YEAR)
    return float(MAE_GATE_BY_FREQ.get(FREQ_OF_BARS_YEAR.get(by, ""), MAE_GATE_FALLBACK))


MIN_TRADES = 60
MIN_BARS = 5000

SCORE_SEGMENTS = (
    ("is2324", "2023-01-01", "2024-12-31"),
    ("is25h1", "2025-01-01", "2025-06-30"),
    ("is_all", "2023-01-01", "2025-06-30"),
)
HOLDOUT_SEGMENTS = (
    ("oos_h2", "2025-07-01", "2025-12-31"),
    ("y2026", "2026-01-01", None),
)
SEGMENTS = SCORE_SEGMENTS + HOLDOUT_SEGMENTS

# 仓根：相对自身定位（parents[3] = 仓根），遵守「路径单一来源」铁律，不写死盘符
# 与 cli.py ROOT 同款写法；此处刻意不 import 横截面 路径.py，保持两赛道零耦合/自包含。
_ROOT = Path(__file__).resolve().parents[3]
# 默认面板 = 多币时序面板（只读来源；driver/对拍显式传 path 覆盖）
DEFAULT_PANEL = _ROOT / "工作区" / "研究工场_多币赛道_20261119" / "_panel2" / "daily_pv.parquet"

_HOLDOUT_LEDGER = os.environ.get("HOLDOUT_LEDGER", "")


# ---------------------------------------------------------------- 数据工具（内联 M2）
def load_panel(path: str | None = None, columns=None) -> pd.DataFrame:
    """读面板 parquet（自动还原 MultiIndex(instrument, datetime)）。

    ⚠️ **默认全列**：`ts_native_driver` 把 `full.columns` 原样交给 agent（`cols_str`），
    自写时序因子可以引用任意列 ⇒ 不许按"评价核心只用到 $close/$high/$low"裁剪。
    只读评价的场景（oracle / parity / verify）传窄 `columns=` 才真省内存。

    🔴 内存红线（2026-11-24）：改走 pyarrow 显式读（`columns=None` ⇒ 全列，等价于
    `pd.read_parquet`）。**这一改本身不降低峰值内存**（默认面板 1.05GB / 7M 行 × 16 列，
    全列读取是设计需求），真降内存靠调用方传 `columns=`。
    """
    import pyarrow.parquet as pq  # noqa: PLC0415

    p = Path(path) if path else Path(DEFAULT_PANEL)
    if not p.exists():
        raise FileNotFoundError(f"找不到时序面板: {p}")
    names = pq.read_schema(str(p)).names
    use = None
    if columns:
        idx = [c for c in ("instrument", "datetime") if c in names]  # 索引列必须一起投影
        use = sorted({str(c) for c in columns} | set(idx), key=names.index)
    df = pq.read_table(str(p), columns=use).to_pandas()
    if not isinstance(df.index, pd.MultiIndex):
        cols = [c for c in ("instrument", "datetime") if c in df.columns]
        if len(cols) == 2:
            df = df.set_index(cols)
    if list(df.index.names) != ["instrument", "datetime"]:
        df = df.reorder_levels(["instrument", "datetime"]).sort_index()
    return df


def to_wide(panel: pd.DataFrame, col: str) -> pd.DataFrame:
    return panel[col].unstack("instrument").sort_index()


def forward_ret(panel: pd.DataFrame) -> pd.DataFrame:
    c = to_wide(panel, "$close")
    return (c.shift(-1) / c - 1.0).fillna(0.0)


# ---------------------------------------------------------------- 资金费（2026-12-03 补口径）
_FUND_PERIOD_CACHE: dict = {}


def _funding_period_map(symbols) -> tuple[dict, str]:
    """逐标的结算周期（小时）：从 `crypto.funding` 现算一次并缓存。

    自包含例外（已登记）：本模块其余部分只吃面板，但 `_panel2` 面板**没有** `$funding_period_h`，
    而 `$fund` 是 ffill 后的**单次结算费率** ⇒ 不折算周期就会按 8 倍重复计费。周期只能回数据层取。
    取不到（无库 / 无 duckdb / 标的不在表里）⇒ 返回空 dict，调用方回落 `FUNDING_PERIOD_H` 并记 note。
    """
    syms = tuple(sorted({str(s) for s in symbols}))
    if syms in _FUND_PERIOD_CACHE:
        return _FUND_PERIOD_CACHE[syms]
    out: dict = {}
    note = ""
    try:
        import duckdb
        sys.path.insert(0, str(_ROOT / "scripts" / "v2"))
        from lakedb import lake_attach  # noqa: E402  （只读挂载；非横截面 eval，不破坏两赛道零耦合）
        con = duckdb.connect()
        con.execute("SET autoinstall_known_extensions=false")
        con.execute("SET autoload_known_extensions=false")
        lake_attach(con, "crypto", ro=True, use=True)
        q = """
        WITH t AS (
          SELECT symbol, funding_time,
                 lag(funding_time) OVER (PARTITION BY symbol ORDER BY funding_time) AS prev
          FROM crypto.funding
          WHERE src = 'raw'
        )
        SELECT symbol, mode(date_diff('minute', prev, funding_time)) AS m
        FROM t WHERE prev IS NOT NULL GROUP BY 1
        """
        for sym, m in con.execute(q).fetchall():
            if m:
                out[str(sym)] = float(m) / 60.0
        con.close()
        if not out:
            note = "周期表为空"
    except Exception as e:                                    # noqa: BLE001
        note = f"周期表不可用({type(e).__name__})"
    _FUND_PERIOD_CACHE[syms] = (out, note)
    return out, note


def funding_cost_rate(panel: pd.DataFrame) -> tuple[pd.DataFrame | None, str]:
    """每根 bar / 每个标的的**资金费率**（多头应付为正；×权重即成本）。

    三种面板三种口径（都由列语义决定，不猜）：
      1. `$funding_sum` = 该 bar 内结算费率**之和**（`panel_crypto` 的 `sum(funding_rate)`）⇒ 原样用；
      2. `$fund` + `$funding_period_h` ⇒ 逐 bar 周期折算（4h/日面板）；
      3. `$fund` only（`_panel2` 1h）⇒ `$fund` 是 ffill 后的单次费率，按**逐标的周期**折算；
         周期取不到时回落 `FUNDING_PERIOD_H` 并在 note 里写明（不静默）。
    返回 (宽表, 口径说明)；面板无资金费列 ⇒ (None, "…")，评测视为无资金费。
    """
    if "$funding_sum" in panel.columns:
        return to_wide(panel, "$funding_sum").fillna(0.0), "bar 内结算费率之和（$funding_sum）"
    if "$fund" not in panel.columns:
        return None, "面板无资金费列（$fund/$funding_sum 均缺）⇒ 净口径 = 价格口径"
    rate = to_wide(panel, "$fund")
    if "$funding_period_h" in panel.columns:
        per = to_wide(panel, "$funding_period_h").replace(0.0, np.nan).ffill().fillna(FUNDING_PERIOD_H)
        return rate.div(per), "逐 bar 结算周期折算（$funding_period_h）"
    pmap, pnote = _funding_period_map(rate.columns)
    miss = [c for c in rate.columns if c not in pmap]
    per = pd.Series({c: float(pmap.get(c, FUNDING_PERIOD_H)) for c in rate.columns})
    if not miss:
        note = "逐标的结算周期折算（crypto.funding 实测：4h/8h）"
    else:
        note = (f"周期表覆盖 {len(rate.columns) - len(miss)}/{len(rate.columns)} 只，"
                f"缺者按 {FUNDING_PERIOD_H:g}h" + (f"；{pnote}" if pnote else ""))
    return rate.div(per, axis=1), note


def _mask(idx: pd.DatetimeIndex, lo, hi) -> np.ndarray:
    m = np.ones(len(idx), dtype=bool)
    if lo is not None:
        m &= idx >= pd.Timestamp(lo)
    if hi is not None:
        m &= idx <= pd.Timestamp(hi)
    return m


def split_factor(f, index: pd.MultiIndex) -> tuple[np.ndarray, np.ndarray]:
    """把因子产出对齐成 (exp, score) 数组；Series 时用 |exp| 当 score。逐位对齐 M2。"""
    if isinstance(f, pd.DataFrame):
        cols = list(f.columns)
        ecol = cols[0] if len(cols) == 1 or "exposure" not in cols else "exposure"
        scol = "score" if "score" in cols else (cols[1] if len(cols) > 1 else None)
        e = f[ecol]
        s = f[scol] if scol is not None else e.abs()
    else:
        e = f
        s = f.abs()
    e = e.copy()
    s = s.copy()
    for x in (e, s):
        if x.index.names[0] == "datetime" and x.index.nlevels == 2:
            x = x.reorder_levels(["instrument", "datetime"])
    e.index = e.index.set_names(["instrument", "datetime"])
    s.index = s.index.set_names(["instrument", "datetime"])
    e = e.sort_index()
    s = s.sort_index()
    ev = e.reindex(index=index).to_numpy(dtype="float64", na_value=0.0) if len(e) else np.zeros(len(index))
    sv = s.reindex(index=index).to_numpy(dtype="float64", na_value=np.nan) if len(s) else np.zeros(len(index))
    return ev, sv


# ---------------------------------------------------------------- 回合制（内联 V1）
def round_trips(pos: pd.DataFrame, high: pd.DataFrame, low: pd.DataFrame,
                close: pd.DataFrame, ret: pd.DataFrame, cost: float = COST) -> pd.DataFrame:
    """按 sign(exposure) 切回合：0→持仓→回 0（或翻向）算一笔。逐 bar 复利。"""
    rows = []
    idx = pos.index
    for sym in pos.columns:
        p = pos[sym].to_numpy(float)
        hi = high[sym].to_numpy(float)
        lo = low[sym].to_numpy(float)
        cl = close[sym].to_numpy(float)
        rr = ret[sym].to_numpy(float)
        i, n = 0, len(p)
        while i < n:
            s = 0.0 if not np.isfinite(p[i]) else np.sign(p[i])
            if s == 0:
                i += 1
                continue
            j = i
            while j + 1 < n:
                nxt = 0.0 if not np.isfinite(p[j + 1]) else np.sign(p[j + 1])
                if nxt != s:
                    break
                j += 1
            entry = cl[i]
            if not np.isfinite(entry) or entry <= 0:
                i = j + 1
                continue
            acc = 1.0
            prev = 0.0
            for k in range(i, j + 1):
                if not np.isfinite(rr[k]):
                    continue
                acc *= (1.0 + s * rr[k] - abs(s - prev) * cost)
                prev = s
            acc *= (1.0 - abs(0.0 - s) * cost)
            seg_lo = np.nanmin(lo[i + 1:j + 2]) if j + 1 <= n - 1 else np.nan
            seg_hi = np.nanmax(hi[i + 1:j + 2]) if j + 1 <= n - 1 else np.nan
            if s > 0:
                mae = (seg_lo / entry - 1.0) if np.isfinite(seg_lo) else np.nan
            else:
                mae = -(seg_hi / entry - 1.0) if np.isfinite(seg_hi) else np.nan
            rows.append({
                "sym": sym, "side": int(s), "entry_i": i, "exit_i": j,
                "ret": float(acc - 1.0), "mae": float(mae), "bars": int(j - i + 1),
                "t_entry": idx[i], "t_exit": idx[min(j + 1, n - 1)],
            })
            i = j + 1
    return pd.DataFrame(rows)


def trip_stats(tr: pd.DataFrame) -> dict:
    if tr is None or len(tr) < MIN_TRADES:
        return {"n_trades": 0, "win_rate": float("nan"), "pl_ratio": float("nan"),
                "expc": float("nan"), "hold_med": float("nan"),
                "mae_p50": float("nan"), "mae_p90": float("nan"),
                "mae_p95": float("nan"), "mae_worst": float("nan")}
    r = tr["ret"].to_numpy(float)
    win = r > 0
    aw = float(r[win].mean()) if win.any() else 0.0
    al = float(-r[~win].mean()) if (~win).any() else 0.0
    mae = -tr["mae"].to_numpy(float)
    return {
        "n_trades": int(len(tr)),
        "win_rate": float(win.mean()),
        "pl_ratio": float(aw / al) if al > 0 else float("inf"),
        "expc": float(r.mean()),
        "hold_med": float(tr["bars"].median()),
        "mae_p50": float(np.nanpercentile(mae, 50)),
        "mae_p90": float(np.nanpercentile(mae, 90)),
        "mae_p95": float(np.nanpercentile(mae, 95)),
        "mae_worst": float(np.nanmax(mae)),
    }


# ---------------------------------------------------------------- 槽位规则
def cap_slots(exp: np.ndarray, score: np.ndarray, k: int = MAX_HOLD,
              rebal: int = REBAL_BARS) -> np.ndarray:
    """入库优先 + 冷却重排的 10 仓截断（逐位对齐 v5）。"""
    T, N = exp.shape
    out = np.zeros_like(exp)
    held = np.zeros(N, dtype=bool)
    if rebal is None or rebal <= 0:
        rebal = 1
    for t in range(T):
        e = exp[t]
        s = score[t]
        ok = np.abs(e) > 1e-12
        held &= ok
        if (t % rebal) == 0:
            held[:] = False
        free = k - int(held.sum())
        if free > 0:
            cand = np.where(ok & ~held)[0]
            if cand.size:
                if cand.size > free:
                    cand = cand[np.argsort(-s[cand])[:free]]
                held[cand] = True
        out[t, held] = e[held]
    return out


# ---------------------------------------------------------------- 2× 复利引擎
def bt_lev(W: pd.DataFrame, r: pd.DataFrame, cost: float = COST_MAKER,
           lev: float | None = None, fund: pd.DataFrame | None = None) -> dict:
    """满仓 × lev 倍杠杆、逐仓、复利（逐位对齐 v5）。

    `fund` = 每 bar 资金费率（多头应付为正，见 `funding_cost_rate`）。给了就**同时**算净口径：
      `ann_net` / `mdd_net` / `fund_ann`（资金费腿年化，负=支出）/ `fund_sum`（累计净值占比）。
    🔴 **价格口径的 ann/mdd/shp/liq 一字不变**（闸用它们，2026-12-03 老板只批补口径、没批改闸）。
    """
    lev = LEV if lev is None else lev
    Wn = W * lev
    Rn = r.reindex_like(Wn).fillna(0.0)
    slot = Wn * Rn
    margin = 1.0 / MAX_HOLD
    liq = slot <= -margin
    pnl = slot.clip(lower=-margin).sum(axis=1) - Wn.diff().abs().sum(axis=1) * cost
    pnl = pnl.fillna(0.0)
    fpnl = None
    if fund is not None:
        fr = fund.reindex_like(Wn).fillna(0.0)
        fpnl = (-(Wn * fr).sum(axis=1)).fillna(0.0)
    logp = np.log1p(pnl.clip(lower=-0.9999))
    s_log = logp.cumsum()
    eq = np.exp(s_log.clip(upper=700.0))
    eq_min = float(eq.min()) if len(eq) else 1.0
    blew = bool((eq <= 0).any())
    if len(pnl) == 0:
        return dict(ann=0.0, mdd=0.0, shp=0.0, cal=0.0, expo=0.0, turn=0.0,
                    flip=0, liq=0, blew=False, eq_min=1.0, first_liq=None,
                    ann_net=0.0, mdd_net=0.0, fund_ann=0.0, fund_sum=0.0)
    first_liq = None
    if bool(liq.any().any()):
        pos = np.argwhere(liq.to_numpy())
        first_liq = str(eq.index[int(pos[:, 0].min())])
    tot_log = float(s_log.iloc[-1])
    ann = float(np.expm1(min(tot_log * BARS_YEAR / len(pnl), 20.0))) if tot_log > -20.0 else -1.0
    mdd = float((eq / eq.cummax() - 1.0).min()) if (eq > 0).all() else -1.0
    sd = pnl.std(ddof=0)
    shp = float(pnl.mean() / sd * np.sqrt(BARS_YEAR)) if sd > 0 else 0.0
    turn = float(Wn.diff().abs().sum(axis=1).mean() * BARS_YEAR)
    out = dict(ann=ann, mdd=mdd, shp=shp,
               cal=ann / abs(mdd) if mdd < 0 else 0.0,
               expo=float(Wn.abs().sum(axis=1).mean()),
               turn=turn,
               flip=int((np.sign(Wn).diff().abs() > 0).sum().sum()),
               liq=int(liq.to_numpy().sum()), blew=blew, eq_min=eq_min,
               first_liq=first_liq)
    # —— 净口径（含资金费；只在给了 fund 时与价格口径分叉）——
    if fpnl is None:
        out.update(ann_net=ann, mdd_net=mdd, fund_ann=0.0, fund_sum=0.0)
    else:
        net = pnl + fpnl
        nlog = np.log1p(net.clip(lower=-0.9999)).cumsum()
        eqn = np.exp(nlog.clip(upper=700.0))
        tot_n = float(nlog.iloc[-1])
        ann_net = (float(np.expm1(min(tot_n * BARS_YEAR / len(net), 20.0)))
                   if tot_n > -20.0 else -1.0)
        mdd_net = float((eqn / eqn.cummax() - 1.0).min()) if (eqn > 0).all() else -1.0
        flog = np.log1p(fpnl.clip(lower=-0.9999)).cumsum()
        tot_f = float(flog.iloc[-1])
        fund_ann = (float(np.expm1(max(min(tot_f * BARS_YEAR / len(fpnl), 20.0), -20.0)))
                    if len(fpnl) else 0.0)
        out.update(ann_net=ann_net, mdd_net=mdd_net, fund_ann=fund_ann,
                   fund_sum=float(fpnl.sum()))
    return out


# ---------------------------------------------------------------- 基准回撤
_BASE_CACHE: dict = {}
#: W19：段毛腿的基准日集合缓存（key = (id(panel), seg)）—— 与因子无关，只算一次
_BASE_SEG_CACHE: dict = {}


def seg_baseline_days(panel: pd.DataFrame, seg: str = "is_all") -> tuple[set, set]:
    """同池等权基准（1×、零成本、与 `baseline_mdd` 同源）按**自然日**切出的（上涨日, 下跌日）。

    口径与 W18 `_h2_segment_gross.csv` 的 `gross_ann_lin` **逐位同源**（对拍 |Δ| ≤ 1e-6）：
      ① 基准逐 bar 毛收益 = `(W_eq * 1.0 * r).clip(lower=-1/MAX_HOLD).sum(axis=1)`，`W_eq = live/n_live`；
      ② 按 `index.normalize()`（自然日）聚合求和；
      ③ 日收益 **> 0** ⇒ 上涨日；**< 0** ⇒ 下跌日；**= 0** ⇒ 两边都不算。

    ⚠️ 这是**只报不判**的读数（W19）：不进四门、不改 `ts_gate` 计数。
    """
    key = (id(panel), seg)
    if key in _BASE_SEG_CACHE:
        return _BASE_SEG_CACHE[key]
    lo = hi = None
    for n, a, b in SCORE_SEGMENTS:
        if n == seg:
            lo, hi = a, b
    r = forward_ret(panel)
    m = _mask(r.index, lo, hi)
    rr = r.loc[m]
    live = rr.notna()
    n_live = live.sum(axis=1).replace(0, np.nan)
    Weq = live.div(n_live, axis=0).fillna(0.0)
    bar = (Weq * 1.0 * rr.fillna(0.0)).clip(lower=-1.0 / MAX_HOLD).sum(axis=1)
    day = pd.Series(bar.index.normalize(), index=bar.index)
    bd = bar.groupby(day).sum()
    out = (set(bd[bd > 0].index), set(bd[bd < 0].index))
    _BASE_SEG_CACHE[key] = out
    return out


def gross_bar(W: pd.DataFrame, r: pd.DataFrame) -> pd.Series:
    """逐 bar 的**零成本毛收益**（与 `bt_lev` 的 `pnl` 同式，**不减 cost**）。

    单仓亏损裁剪到 `-1/MAX_HOLD`（与 `bt_lev` 的 `margin` 一致）；`seg_gross_pair` 与
    `seg_gross_total` **共用这一份**，保证「分段毛腿」与「全期毛腿合计」逐位同源（W20）。
    """
    Wn = W * LEV
    slot = (Wn * r.reindex_like(Wn).fillna(0.0)).clip(lower=-1.0 / MAX_HOLD)
    return slot.sum(axis=1)


def seg_gross_pair(W: pd.DataFrame, r: pd.DataFrame,
                   up: set, dn: set) -> tuple[float, float]:
    """该因子在「上涨日 / 下跌日」上的**零成本毛收益简单年化**（一次算完两段）。

    - 毛收益 = `gross_bar(W, r)`（见上，与 `bt_lev` 的 `pnl` 同式，**不减 cost**）；
    - 年化用 **简单收益**（`Σ / 该组 bar 数 × BARS_YEAR`）：多/空单腿会撞 `log1p(-0.9999)`，
      复利会被顶到 `expm1(20)` 的假天花板（W18 实测，见研究工场.md §20.6.10）。
    """
    gross = gross_bar(W, r)
    gv = gross.to_numpy()
    day_of = pd.Series(gross.index.normalize(), index=gross.index)
    out = []
    for days in (up, dn):
        if not days:
            out.append(0.0)
            continue
        sel = day_of.isin(days).to_numpy()
        n = int(sel.sum())
        out.append(float(gv[sel].sum() / n * BARS_YEAR) if n > 0 else 0.0)
    return out[0], out[1]


def seg_gross_total(W: pd.DataFrame, r: pd.DataFrame) -> float:
    """**毛腿合计**：全期零成本毛收益的**简单年化**（W20 新增读数）。

    口径（写死，别再换）：
      `Σ_t gross_bar(W, r)_t / N_bar × BARS_YEAR`，`gross_bar` 与 `TS_gross_up/dn` **同一份**；
      分母 = **全部 dev bar**（不是「上涨段 bar 数」或「下跌段 bar 数」）。

    🔴 **为什么不能用 `TS_gross_up + TS_gross_dn`**：那两个数各自除以**自己那段的 bar 数**再年化，
    相加是两个不同分母的年化值之和，段越短越失真（极端情况：10 根 bar 的段也能年化出巨大数）。
    改名「合计」但分母统一成 N_bar，才等于「全期零成本毛收益年化」。

    🔴 **为什么它和 `TS_fee_drag` 可以相减**：`TS_fee_drag = 年换手 × 单边成本`（`fee = s["turn"] * cost`），
    `s["turn"]` 是 `mean(|ΔWn|) × BARS_YEAR` —— 两者都是「**每净值每年**的年化比例」且都是简单量，
    所以 `TS_gross_all - TS_fee_drag` 就是「毛利扣掉交易成本后的余量」。

    ⚠️ **只报不判**：不进四门、不改 `ts_gate` 计数（W20 工单明令）。
    """
    gross = gross_bar(W, r)
    n = int(len(gross))
    return float(gross.to_numpy().sum() / n * BARS_YEAR) if n > 0 else 0.0


def baseline_mdd(panel: pd.DataFrame, seg: str) -> float:
    key = (id(panel), seg)
    if key in _BASE_CACHE:
        return _BASE_CACHE[key]
    lo, hi = None, None
    for n, a, b in SCORE_SEGMENTS:
        if n == seg:
            lo, hi = a, b
    r = forward_ret(panel)
    m = _mask(r.index, lo, hi)
    rr = r.loc[m]
    live = (rr.notna())
    n_live = live.sum(axis=1).replace(0, np.nan)
    W = live.div(n_live, axis=0).fillna(0.0)
    st = bt_lev(W, rr.fillna(0.0))
    _BASE_CACHE[key] = st["mdd"]
    return st["mdd"]


def perm_pct(wexp: pd.DataFrame, score: pd.DataFrame, r: pd.DataFrame,
             base_ann: float, n: int = PERM_N, seed: int = PERM_SEED) -> float:
    rng = np.random.default_rng(seed)
    e0 = wexp.to_numpy(dtype="float64")
    s0 = score.to_numpy(dtype="float64")
    t = len(e0)
    if t < 100:
        return float("nan")
    got = []
    for _ in range(n):
        m = int(rng.integers(50, t - 50))
        c = cap_slots(np.roll(e0, m, axis=0), np.roll(s0, m, axis=0))
        w = pd.DataFrame(c / MAX_HOLD, index=wexp.index, columns=wexp.columns)
        got.append(bt_lev(w, r)["ann"])
    got = np.asarray(got)
    return float((got < base_ann).mean() * 100.0)


# ---------------------------------------------------------------- 主评测
def _empty_metrics() -> dict:
    met = {k: 0.0 for k in (
        "TS_score TS_pass_seg TS_min_perm TS_win_rate TS_pl TS_expectancy TS_trades "
        "TS_hold_med TS_mae_p95 TS_mae_worst TS_ann TS_mdd TS_cal TS_shp "
        "TS_expo_mean TS_nhold_mean TS_nhold_max TS_turnover TS_fee_drag TS_flips "
        "TS_blowups TS_first_liq TS_eq_min TS_holdout_pass TS_qualified "
        "TS_cost_drag TS_bars TS_cov TS_nan_frac TS_out_frac TS_min_perm_pct "
        "TS_dd_base TS_dd_ratio TS_net_ann TS_mdd_net TS_fund_ann").split()}
    for pre in ("s1", "s2", "s3"):
        met.update({f"{pre}_ann": 0.0, f"{pre}_mdd": 0.0, f"{pre}_shp": 0.0,
                    f"{pre}_calmar": 0.0, f"{pre}_perm_pct": 0.0,
                    f"{pre}_const_ann": 0.0, f"{pre}_excess_ann": 0.0,
                    f"{pre}_net_ann": 0.0, f"{pre}_fund_ann": 0.0})
    met["TS_expo_mean"] = 0.0
    met["TS_fail_segs"] = ""
    met["TS_holdout_note"] = ""
    met["TS_fund_note"] = ""
    met["factor_name"] = ""
    return met


def _holdout_dump(rec: dict) -> None:
    if not _HOLDOUT_LEDGER:
        return
    try:
        with open(_HOLDOUT_LEDGER, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass


def evaluate_factor(f, panel: pd.DataFrame, cost: float = COST_MAKER):
    """返回 (metrics Series[name='0'], 人读文本)。口径 = v5 逐位对齐。"""
    r = forward_ret(panel)
    hi, lo, cl = to_wide(panel, "$high"), to_wide(panel, "$low"), to_wide(panel, "$close")
    met = _empty_metrics()
    # W22：MAE95 门按频率分档（1h=0.10 / 4h=0.20）⇒ 这里取**当前生效值**，不在下面写死。
    mg = mae_gate()
    fund_w, fund_note = funding_cost_rate(panel)
    met["TS_fund_note"] = fund_note
    met["TS_mae_gate"] = mg

    ev, sv = split_factor(f, panel.index)
    E = pd.Series(ev, index=panel.index).unstack("instrument").sort_index()
    S = pd.Series(sv, index=panel.index).unstack("instrument").sort_index()
    S = S.reindex(index=E.index, columns=E.columns)
    idx, cols = E.index, E.columns

    if not np.isfinite(E.to_numpy()).any() or np.nanmax(np.abs(E.to_numpy())) == 0:
        met["TS_fail_segs"] = "空因子"
        return pd.Series(met, name="0"), "### 空因子\n因子全为零或全 NaN，未成交。\n"

    EC = cap_slots(E.to_numpy(dtype="float64"), S.to_numpy(dtype="float64"))
    W = pd.DataFrame(EC / MAX_HOLD, index=idx, columns=cols)

    n_hold = (W.abs() > 1e-12).sum(axis=1)
    met["TS_nhold_mean"] = float(n_hold.mean())
    met["TS_nhold_max"] = int(n_hold.max())
    if int(n_hold.max()) > MAX_HOLD:
        met["TS_fail_segs"] = f"容量违规：最多同时持 {int(n_hold.max())} 仓 > {MAX_HOLD}"
        return pd.Series(met, name="0"), f"### 容量违规\n同时持仓 {int(n_hold.max())} > {MAX_HOLD}。\n"

    seg_rows, lines = {}, []
    for name, a, b in SCORE_SEGMENTS:
        m = _mask(idx, a, b)
        seg_rows[name] = (W.loc[m], r.loc[m])
    hold_rows = {name: (W.loc[_mask(idx, a, b)], r.loc[_mask(idx, a, b)])
                 for name, a, b in HOLDOUT_SEGMENTS}

    ok_segs, perms, fail = 0, [], []
    for i, (name, _, _) in enumerate(SCORE_SEGMENTS):
        w0, rr = seg_rows[name]
        s = bt_lev(w0, rr, fund=(fund_w.loc[w0.index] if fund_w is not None else None))
        trip = trip_stats(round_trips(w0, hi.loc[w0.index], lo.loc[w0.index],
                                      cl.loc[w0.index], rr, cost))
        p = perm_pct(w0, S.loc[w0.index], rr, s["ann"])
        means = w0.mean()
        cw = pd.DataFrame(np.tile(means.to_numpy(dtype="float64"), (len(w0), 1)),
                          index=w0.index, columns=w0.columns)
        const = bt_lev(cw, rr)
        pre = f"s{i+1}"
        met[f"{pre}_perm_pct"] = p
        met[f"{pre}_ann"] = s["ann"]
        met[f"{pre}_net_ann"] = s["ann_net"]
        met[f"{pre}_fund_ann"] = s["fund_ann"]
        met[f"{pre}_mdd"] = s["mdd"]
        met[f"{pre}_shp"] = s["shp"]
        met[f"{pre}_calmar"] = s["cal"]
        met[f"{pre}_const_ann"] = const["ann"]
        met[f"{pre}_excess_ann"] = s["ann"] - const["ann"]
        perms.append(p)
        fee = s["turn"] * cost
        passed = (trip["expc"] > 0) and (p >= PERM_GATE) and (trip["mae_p95"] <= mg) \
            and (not s["blew"]) and (s["ann"] > 0) and (fee <= FEE_CAP)
        ok_segs += int(passed)
        if not passed:
            fail.append(name)
        if name == "is_all":
            met.update({"TS_win_rate": trip["win_rate"], "TS_pl": trip["pl_ratio"],
                        "TS_expectancy": trip["expc"], "TS_trades": trip["n_trades"],
                        "TS_hold_med": trip["hold_med"], "TS_mae_p95": trip["mae_p95"],
                        "TS_mae_worst": trip["mae_worst"],
                        "TS_ann": s["ann"], "TS_mdd": s["mdd"], "TS_cal": s["cal"],
                        "TS_shp": s["shp"], "TS_expo_mean": s["expo"],
                        # 净口径（2026-12-03）：含资金费；价格口径的 TS_ann/TS_mdd 保留不动
                        "TS_net_ann": s["ann_net"], "TS_mdd_net": s["mdd_net"],
                        "TS_fund_ann": s["fund_ann"],
                        "TS_turnover": s["turn"], "TS_fee_drag": fee,
                        "TS_flips": s["flip"],
                        "TS_blowups": float(s["liq"]), "TS_eq_min": s["eq_min"],
                        "TS_first_liq": s["first_liq"] or ""})
            met["TS_cost_drag"] = max(0.0, bt_lev(w0, rr, cost=0.0)["ann"] - s["ann"])
            # W19（只报不判）：上涨段 / 下跌段的零成本毛收益简单年化。
            # 切段 = 同池等权 1× 的自然日涨跌（`seg_baseline_days`），与 W18 离线口径逐位同源。
            # ⚠️ **不进四门、不改 ts_gate 计数** —— 它是「双正」这个优先目标的读数，不是闸。
            _up, _dn = seg_baseline_days(panel, "is_all")
            met["TS_gross_up"], met["TS_gross_dn"] = seg_gross_pair(w0, rr, _up, _dn)
            # W20：毛腿合计（全期零成本简单年化）—— 与 `TS_fee_drag` 同量纲，用来回答
            # 「双正的两段加起来盖不盖得住费用」。同样**只报不判**。
            met["TS_gross_all"] = seg_gross_total(w0, rr)
            met["TS_gross_note"] = ("零成本毛收益简单年化；上涨/下跌段按同池等权 1× 的自然日涨跌切；"
                                    "all = 全期（分母 = 全部 dev bar，可直接减 TS_fee_drag）")
            base_m = baseline_mdd(panel, "is_all")
            met["TS_dd_base"] = base_m
            met["TS_dd_ratio"] = (abs(base_m) / abs(s["mdd"])) if s["mdd"] < 0 else 99.0

    # holdout：只给 PASS/FAIL，数字进侧账本
    hp, hnote = True, []
    for name, _, _ in HOLDOUT_SEGMENTS:
        w0, rr = hold_rows[name]
        if w0.abs().sum().sum() == 0 or len(w0) < 200:
            hnote.append(f"{name}:无样本")
            hp = False
            continue
        sh = bt_lev(w0, rr, fund=(fund_w.loc[w0.index] if fund_w is not None else None))
        tr = trip_stats(round_trips(w0, hi.loc[w0.index], lo.loc[w0.index],
                                    cl.loc[w0.index], rr, cost))
        ph = perm_pct(w0, S.loc[w0.index], rr, sh["ann"])
        good = (tr["expc"] > 0) and (sh["ann"] > 0) and (not sh["blew"]) \
            and (tr["mae_p95"] <= mg)
        hp = hp and good
        hnote.append(f"{name}:{'P' if good else 'F'}")
        _holdout_dump({"seg": name, "ann": sh["ann"], "ann_net": sh["ann_net"],
                       "fund_ann": sh["fund_ann"], "mdd": sh["mdd"], "shp": sh["shp"],
                       "expc": tr["expc"], "win": tr["win_rate"], "pl": tr["pl_ratio"],
                       "n": tr["n_trades"], "perm": ph, "expo": sh["expo"],
                       "fee": sh["turn"] * cost, "turn": sh["turn"],
                       "liq": sh["liq"], "blew": sh["blew"], "ts": str(pd.Timestamp.now())})
    met["TS_holdout_pass"] = int(hp)
    met["TS_holdout_note"] = " ".join(hnote)

    met["TS_pass_seg"] = ok_segs
    met["TS_min_perm"] = min(perms) if perms else 0.0
    met["TS_min_perm_pct"] = met["TS_min_perm"]
    met["TS_fail_segs"] = ",".join(fail)
    met["TS_bars"] = int(len(idx))
    met["TS_cov"] = float(np.isfinite(panel["$close"]).mean())
    met["TS_nan_frac"] = float(1.0 - np.isfinite(E.to_numpy()).mean())
    met["TS_out_frac"] = float((np.abs(E.to_numpy()) > 1.0).mean())

    # 打分（逐位对齐 v5）
    dead = []
    if float(met["TS_blowups"]) > 0 or met["TS_eq_min"] <= 0:
        dead.append("逐仓强平/爆仓")
    if met["TS_expectancy"] <= 0:
        dead.append("每笔期望≤0")
    if met["TS_expo_mean"] < MIN_AVG_NOTIONAL:
        dead.append(f"资金利用率不足（平均名义 {met['TS_expo_mean']:.2f}× < {MIN_AVG_NOTIONAL:.1f}×）")
    if met["TS_mae_p95"] > mg:
        dead.append(f"MAE95 {met['TS_mae_p95']:.1%} > {mg:.0%}")
    if met["TS_fee_drag"] > FEE_CAP:
        dead.append(f"重费超限（年费用 {met['TS_fee_drag']:.0%} > {FEE_CAP:.0%}；"
                    f"年换手 {met['TS_turnover']:.0f}）")
    if met["TS_dd_ratio"] < DD_IMPROVE_GATE:
        dead.append(f"回撤改善不足（同 2× 敞口：因子 {met['TS_mdd']:.1%} vs "
                    f"等权买入持有 {met['TS_dd_base']:.1%} ⇒ {met['TS_dd_ratio']:.2f}× "
                    f"< {DD_IMPROVE_GATE:.1f}×）")
    if not (np.isfinite(met["TS_ann"]) and np.isfinite(met["TS_mdd"])
            and np.isfinite(met["TS_expo_mean"]) and np.isfinite(met["TS_cal"])):
        dead.append("读数非有限（nan/inf：持仓含 NaN 收益或权益已归零）")

    if dead:
        met["TS_qualified"] = 0
        met["TS_score"] = -1000.0
    else:
        dd_bonus = max(0.0, met["TS_dd_ratio"] - DD_IMPROVE_GATE)
        perm = float(met["TS_min_perm"])
        if not np.isfinite(perm):
            perm = 0.0
            met["TS_min_perm"] = 0.0
        score = (3000.0 * float(np.clip(met["TS_ann"], -1.0, 3.0))
                 + 1500.0 * float(np.clip(met["TS_cal"], 0.0, 3.0))
                 + 800.0 * float(np.clip(dd_bonus, 0.0, 2.4))
                 + 300.0 * ok_segs
                 + 500.0 * met["TS_holdout_pass"]
                 + perm
                 + 100.0 * float(np.clip(met["TS_pl"], 0.0, 5.0)))
        if not np.isfinite(score):
            dead.append("打分非有限（nan/inf）")
        else:
            met["TS_score"] = score
            met["TS_qualified"] = int(met["TS_dd_ratio"] >= DD_IMPROVE_GATE)
    if dead and not np.isfinite(met["TS_score"]):
        met["TS_qualified"] = 0
        met["TS_score"] = -1000.0

    # 人读
    lines.append(f"### 口径 v5：满仓 × {LEV:.0f}× 杠杆、逐仓、复利（无缩放；"
                 f"敞口下限 {MIN_AVG_NOTIONAL:.1f}×；费用上限 {FEE_CAP:.0%}/年；"
                 f"回撤闸 = 相对等权买入持有改善 ≥{DD_IMPROVE_GATE:.1f}×）")
    lines.append(f"平均名义敞口 {met['TS_expo_mean']:.2f}× 净值 / 同时持仓 {met['TS_nhold_mean']:.2f} 个"
                 f"（峰值 {int(met['TS_nhold_max'])}，上限 {MAX_HOLD}）")
    lines.append(f"回撤改善：因子 {met['TS_mdd']:.2%} vs 同 2× 敞口等权买入持有 "
                 f"{met['TS_dd_base']:.2%} ⇒ **{met['TS_dd_ratio']:.2f}×**"
                 f"（门槛 {DD_IMPROVE_GATE:.1f}×）")
    lines.append("")
    lines.append("| 段 | 年化 | MDD | 夏普 | Calmar | 置换 | 同剂量常数 | 超额 |")
    lines.append("|:--|--:|--:|--:|--:|--:|--:|--:|")
    for i, (name, _, _) in enumerate(SCORE_SEGMENTS):
        p = f"s{i+1}"
        lines.append(f"| {name} | {met[p+'_ann']:.2%} | {met[p+'_mdd']:.2%} | {met[p+'_shp']:.2f} | "
                     f"{met[p+'_calmar']:.2f} | {met[p+'_perm_pct']:.1f} | "
                     f"{met[p+'_const_ann']:.2%} | {met[p+'_excess_ann']:+.2%} |")
    lines.append("")
    lines.append(f"回合：{met['TS_trades']} 笔 / 胜率 {met['TS_win_rate']:.1%} / "
                 f"盈亏比 {met['TS_pl']:.2f} / 期望 {met['TS_expectancy']:+.3%} / "
                 f"中位持有 {met['TS_hold_med']:.0f} 根 / 年换手 {met['TS_turnover']:.0f}")
    lines.append(f"费用：{met['TS_fee_drag']:.1%} 净值/年（上限 {FEE_CAP:.0%}）"
                 f" · MAE95 {met['TS_mae_p95']:.2%}")
    lines.append(f"资金费：{met['TS_fund_ann']:+.1%}/年（负=支出）· 含资金费净年化 "
                 f"{met['TS_net_ann']:+.2%}（价格口径 {met['TS_ann']:+.2%}）"
                 f"｜口径：{met['TS_fund_note']}")
    lines.append(f"逐仓强平 {int(met['TS_blowups'])} 次 / 权益最低 {met['TS_eq_min']:.3f}"
                 + (f" / 首次强平 {met['TS_first_liq']}" if met["TS_first_liq"] else ""))
    lines.append(f"HOLDOUT（2025H2 + 2026）：{'PASS' if hp else 'FAIL'} —— {met['TS_holdout_note']}")
    if dead:
        lines.append(f"判死：{'；'.join(dead)}")
    else:
        lines.append(f"过段 {ok_segs}/3 · 合格({'是' if met['TS_qualified'] else '否'})"
                     f" · TS_score {met['TS_score']:.1f}")
    return pd.Series(met, name="0"), "\n".join(lines)


def baseline_metrics(panel: pd.DataFrame):
    met = _empty_metrics()
    met["factor_name"] = "v5_baseline"
    return pd.Series(met, name="0")


def _selftest_funding() -> int:
    """资金费口径自检：**手工可复算**（Σ exposure×费率），容差 1e-9。

    用例：
      ① 常数费率两标的（一正一负）：逐 bar 净值变动 = −Σ(w×lev×f)，手算与实现比；
      ② 不给 fund ⇒ 净口径必须逐位等于价格口径，资金费腿 = 0；
      ③ `funding_cost_rate` 的三种列语义：`$funding_sum` 原样 / `$fund`+周期折算 / 无列 ⇒ None。
    """
    fails = []

    def chk(name: str, cond: bool, detail: str = "") -> None:
        print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
        if not cond:
            fails.append(name)

    idx = pd.date_range("2024-01-01", periods=8, freq="1h")
    cols = ["AUSDT", "BUSDT"]
    W = pd.DataFrame(1.0, index=idx, columns=cols)
    zeros = pd.DataFrame(0.0, index=idx, columns=cols)
    fr = pd.DataFrame({"AUSDT": 0.0002, "BUSDT": -0.0001}, index=idx)
    out = bt_lev(W, zeros, cost=0.0, fund=fr)
    bar = -float((W * LEV * fr).sum(axis=1).iloc[0])            # 手算：每根净值变动
    want = (1.0 + bar) ** BARS_YEAR - 1.0                       # 手算：几何年化
    chk("① 净年化 = (1+每根变动)^BARS_YEAR−1", abs(out["ann_net"] - want) <= 1e-9,
        f"impl={out['ann_net']:.12g} hand={want:.12g} bar={bar:.6g}")
    chk("① 资金费腿年化 = 同一手算值", abs(out["fund_ann"] - want) <= 1e-9,
        f"impl={out['fund_ann']:.12g}")
    chk("① 资金费累计 = Σ(每根变动)", abs(out["fund_sum"] - bar * len(idx)) <= 1e-12,
        f"impl={out['fund_sum']:.12g} hand={bar * len(idx):.12g}")
    chk("① 价格口径不受资金费影响", abs(out["ann"]) <= 1e-12, f"ann={out['ann']:.12g}")

    out0 = bt_lev(W, zeros, cost=0.0)
    chk("② 无 fund ⇒ ann_net==ann 且 fund_ann==0",
        out0["ann_net"] == out0["ann"] and out0["fund_ann"] == 0.0 and out0["fund_sum"] == 0.0)

    mi = pd.MultiIndex.from_product([["AUSDT"], idx], names=["instrument", "datetime"])
    r1, n1 = funding_cost_rate(pd.DataFrame({"$fund": 0.0008, "$funding_period_h": 4.0}, index=mi))
    chk("③ $fund + 4h 周期 ⇒ ÷4", r1 is not None and abs(float(r1.iloc[0, 0]) - 0.0002) <= 1e-15,
        f"{float(r1.iloc[0, 0]):.6g}｜{n1}")
    r2, n2 = funding_cost_rate(pd.DataFrame({"$funding_sum": 0.0008}, index=mi))
    chk("③ $funding_sum ⇒ 原样（已是 bar 内之和）",
        r2 is not None and abs(float(r2.iloc[0, 0]) - 0.0008) <= 1e-15, f"{float(r2.iloc[0, 0]):.6g}｜{n2}")
    r3, n3 = funding_cost_rate(pd.DataFrame({"$close": 1.0}, index=mi))
    chk("③ 无资金费列 ⇒ None（净=价格口径）", r3 is None, n3)

    print(f"SELFTEST: {'ALL PASS' if not fails else 'FAILED'}  ({6} 例)")
    return 0 if not fails else 1


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if "--self-test" in sys.argv[1:]:
        raise SystemExit(_selftest_funding())
    print("ts_core_eval: 口径层已加载。常量:",
          "LEV", LEV, "MAX_HOLD", MAX_HOLD, "DD_IMPROVE_GATE", DD_IMPROVE_GATE,
          "FEE_CAP", FEE_CAP, "PERM_N", PERM_N, "FUNDING_PERIOD_H", FUNDING_PERIOD_H)
    print("默认面板:", DEFAULT_PANEL, "exists=", os.path.exists(DEFAULT_PANEL))
