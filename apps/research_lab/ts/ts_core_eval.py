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
from pathlib import Path

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- 常量（逐位对齐 multi_eval5）
BARS_YEAR = 8760
COST_MAKER = 0.0004
COST_TAKER = 0.0010
COST = COST_MAKER                      # V1 round_trips 默认费率
FUNDING_ANN = 0.10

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
MAE_GATE = 0.10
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
           lev: float | None = None) -> dict:
    """满仓 × lev 倍杠杆、逐仓、复利（逐位对齐 v5）。"""
    lev = LEV if lev is None else lev
    Wn = W * lev
    Rn = r.reindex_like(Wn).fillna(0.0)
    slot = Wn * Rn
    margin = 1.0 / MAX_HOLD
    liq = slot <= -margin
    pnl = slot.clip(lower=-margin).sum(axis=1) - Wn.diff().abs().sum(axis=1) * cost
    pnl = pnl.fillna(0.0)
    logp = np.log1p(pnl.clip(lower=-0.9999))
    s_log = logp.cumsum()
    eq = np.exp(s_log.clip(upper=700.0))
    eq_min = float(eq.min()) if len(eq) else 1.0
    blew = bool((eq <= 0).any())
    if len(pnl) == 0:
        return dict(ann=0.0, mdd=0.0, shp=0.0, cal=0.0, expo=0.0, turn=0.0,
                    flip=0, liq=0, blew=False, eq_min=1.0, first_liq=None)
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
    return dict(ann=ann, mdd=mdd, shp=shp,
                cal=ann / abs(mdd) if mdd < 0 else 0.0,
                expo=float(Wn.abs().sum(axis=1).mean()),
                turn=turn,
                flip=int((np.sign(Wn).diff().abs() > 0).sum().sum()),
                liq=int(liq.to_numpy().sum()), blew=blew, eq_min=eq_min,
                first_liq=first_liq)


# ---------------------------------------------------------------- 基准回撤
_BASE_CACHE: dict = {}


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
        "TS_dd_base TS_dd_ratio").split()}
    for pre in ("s1", "s2", "s3"):
        met.update({f"{pre}_ann": 0.0, f"{pre}_mdd": 0.0, f"{pre}_shp": 0.0,
                    f"{pre}_calmar": 0.0, f"{pre}_perm_pct": 0.0,
                    f"{pre}_const_ann": 0.0, f"{pre}_excess_ann": 0.0})
    met["TS_expo_mean"] = 0.0
    met["TS_fail_segs"] = ""
    met["TS_holdout_note"] = ""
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
        s = bt_lev(w0, rr)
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
        met[f"{pre}_mdd"] = s["mdd"]
        met[f"{pre}_shp"] = s["shp"]
        met[f"{pre}_calmar"] = s["cal"]
        met[f"{pre}_const_ann"] = const["ann"]
        met[f"{pre}_excess_ann"] = s["ann"] - const["ann"]
        perms.append(p)
        fee = s["turn"] * cost
        passed = (trip["expc"] > 0) and (p >= PERM_GATE) and (trip["mae_p95"] <= MAE_GATE) \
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
                        "TS_turnover": s["turn"], "TS_fee_drag": fee,
                        "TS_flips": s["flip"],
                        "TS_blowups": float(s["liq"]), "TS_eq_min": s["eq_min"],
                        "TS_first_liq": s["first_liq"] or ""})
            met["TS_cost_drag"] = max(0.0, bt_lev(w0, rr, cost=0.0)["ann"] - s["ann"])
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
        sh = bt_lev(w0, rr)
        tr = trip_stats(round_trips(w0, hi.loc[w0.index], lo.loc[w0.index],
                                    cl.loc[w0.index], rr, cost))
        ph = perm_pct(w0, S.loc[w0.index], rr, sh["ann"])
        good = (tr["expc"] > 0) and (sh["ann"] > 0) and (not sh["blew"]) \
            and (tr["mae_p95"] <= MAE_GATE)
        hp = hp and good
        hnote.append(f"{name}:{'P' if good else 'F'}")
        _holdout_dump({"seg": name, "ann": sh["ann"], "mdd": sh["mdd"], "shp": sh["shp"],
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
    if met["TS_mae_p95"] > MAE_GATE:
        dead.append(f"MAE95 {met['TS_mae_p95']:.1%} > {MAE_GATE:.0%}")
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
                 f"中位持有 {met['TS_hold_med']:.0f}h / 年换手 {met['TS_turnover']:.0f}")
    lines.append(f"费用：{met['TS_fee_drag']:.1%} 净值/年（上限 {FEE_CAP:.0%}）"
                 f" · MAE95 {met['TS_mae_p95']:.2%}")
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


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("ts_core_eval: 口径层已加载。常量:",
          "LEV", LEV, "MAX_HOLD", MAX_HOLD, "DD_IMPROVE_GATE", DD_IMPROVE_GATE,
          "FEE_CAP", FEE_CAP, "PERM_N", PERM_N)
    print("默认面板:", DEFAULT_PANEL, "exists=", os.path.exists(DEFAULT_PANEL))
