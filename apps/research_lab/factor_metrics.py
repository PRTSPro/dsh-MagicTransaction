# -*- coding: utf-8 -*-
r"""研究工场 · 因子层（L1）指标 —— 把「因子好不好」与「策略赚不赚」分开算。

## 为什么要拆（老板 2026-11-27 令）

「因子筛选」与「策略回测」必须分开。病根是：此前**用一个策略层数字**（`price_net_ann`，
= 某个固定模板跑出来的扣费净年化）当因子排序依据 ⇒ 测出来的是「**模板 × 因子**」，
不是因子本身。同日实测证据（三个因子的读数互相打架）：

| 因子 | 延续性指标 | 策略层读数 | 说明 |
|:--|:--|:--|:--|
| `DirectionalPersistence` | — | H=1 净 **−95.6%** / H=48 净 **+32.0%** | 同一个因子换持有期就翻面 ⇒ 策略层排序测的是持有期 |
| `MergeCooldownBreak` | IC **0.0025** | OOS 净 **+18.7%** | 几乎无截面信息，却"赚钱" ⇒ 赚的是模板/beta |
| `CloseCushionScore` | IC **−0.030** | 组合毛 **+1.6%** | 截面信息是**反的**，组合却是正的 |

⇒ 结论：**因子层只能看因子自己的截面预测力**（IC / ICIR / 分桶单调 / 换手性 / 半衰期），
**策略层（L2）是另一件事**（模板、换手、成本、吃不吃得到），两者不能互相顶替。
本模块只做 L1；L2 由 `rd_loop.L2_TEMPLATES` 固定模板报告承担，**且绝不参与排序/判定/SOTA**。

## L1（本模块）与 L2（策略层）的分工

- **L1 = 因子层**：输入「一份因子分数 + 面板」，窗口内逐 bar 做横截面。产出 IC / RankIC /
  ICIR / 分桶单调 / top−next 价差 / IC 衰减半衰期 / 退化检测。**没有模板、没有换手、没有成本。**
  这是唯一允许用来给**因子**排序的口径。
- **L2 = 策略层**：输入「因子 + 固定模板（`exit_rank=5/10/22`）」，跑 `eval_core.simulate_strategy`。
  产出净年化 / 纯价格腿 / 成本腿 / 换手 / 胜率 / 盈亏比 / 回合数。**只作报告，不排序。**

## 对 RD-Agent 1.0.0 的两处引用（源码解包在 `工作区\接续会话_20261125\_rdagent_pkg\src`）

1. `rdagent/scenarios/qlib/developer/feedback.py:17-21`：
   ```python
   IMPORTANT_METRICS = [
       "IC",
       "1day.excess_return_with_cost.annualized_return",
       "1day.excess_return_with_cost.max_drawdown",
   ]
   ```
   ⇒ 原版给 LLM 判 SOTA 时**只喂 3 个数**（IC / 年化超额 / 最大回撤），而且其中 2 个是
   **策略层**数字。这就是"因子层与策略层被一个数字糊住"的来源 —— 我们保留它的 IC 项，
   把策略层那两项挪到 L2、并从排序里拿掉。

2. `rdagent/scenarios/qlib/proposal/bandit.py:11-33`：`Metrics` 只有 8 维
   `ic/icir/rank_ic/rank_icir/arr/ir/mdd/sharpe`；同文件 `:47` 是
   `sharpe = arr / -mdd if mdd != 0 else 0.0` —— 这是**类 Calmar**（年化收益 ÷ 最大回撤），
   **不是真夏普**。原版把它当"夏普"喂进 bandit 探索，等于用回撤大小冒充波动率。
   ⇒ 我们**不抄这个口径**：L1 里不用 `sharpe` 这个名字，也不拿回撤折算伪夏普。

## 与 `eval_core` 的关系（刻意不 import）

本模块是**纯面板数学**（只吃 `close` 与因子），不需要 `BARS_YEAR/H_MAIN/H_ALT` 那套频率常量。
`eval_core` 的三个常量在**模块导入时**由环境变量求值（见 `freq_adapt` 的说明）⇒ 若本模块
import `eval_core`，就会把"必须先 `freq_adapt.apply_env()` 再 import"这条陷阱传染给所有
调用方。所以这里**刻意不 import eval_core**：`MIN_CS` 与它同值（20）并在下面注明出处。

窗口切片用 `.loc[start:end]`（与 `eval_core._stats` / `_wide(...).loc[start:end]` 同口径），
`start`/`end` 一律**显式传入**（本模块不设默认窗口；老板标准窗口是 2022-01-01~2024-12-31，
而 `eval_core.DEV_START` 是 2021-01-01 —— 两者不同，别混用）。
"""
from __future__ import annotations

import math
import warnings

import numpy as np
import pandas as pd

#: 每根 bar 至少要有的截面标的数（与 `eval_core.MIN_CS` 同值；见模块 docstring 为何不 import）
MIN_CS = 20
#: `l1_score` 要求的最少有效 bar 数（样本太少的分不打分，避免"两根 bar 的 IC"排到第一）
MIN_BARS_FOR_SCORE = 50
#: 面板收盘价的候选列名（`$close` 是本仓口径，`close` 兼容外部造的面板）
CLOSE_CANDIDATES = ("$close", "close")
#: 打分的四项权重（**初值，未调参** —— 见 `l1_score` docstring）
W_RANK_IC, W_RANK_ICIR, W_TOP_NEXT, W_TOPBOT_T = 0.40, 0.25, 0.20, 0.15
#: `top_minus_next` / `top_minus_bottom` / `bottom` 桶的每侧名数（与 `narrow_loop.TOP_N` 同值 5，
#: 但**刻意不 import narrow_loop**：本模块是纯面板数学，不该拖进 LLM/提示词那一堆常量）
K_SPREAD = 5


# --------------------------------------------------------------------- 形状
def as_wide(obj) -> pd.DataFrame:
    """把因子摊成宽表（index=datetime, columns=instrument）。

    接受两种输入：
      * `pd.Series`，MultiIndex 形如 `(instrument, datetime)`（层序反了会自动 `swaplevel`）；
      * 已经是宽表的 `pd.DataFrame`（原样返回副本，按 index 排序）。

    刻意与 `eval_core._factor_wide` 同语义，但**不 import** 它（见模块 docstring）。
    """
    if isinstance(obj, pd.DataFrame):
        if not isinstance(obj.index, pd.DatetimeIndex):
            raise TypeError(f"宽表因子必须 index=datetime，实得 index={type(obj.index).__name__}")
        return obj.sort_index().copy()
    if not isinstance(obj, pd.Series):
        raise TypeError(f"因子必须是 Series 或宽表 DataFrame，实得 {type(obj).__name__}")
    idx = obj.index
    if not isinstance(idx, pd.MultiIndex):
        raise TypeError(
            f"因子 Series 必须带 MultiIndex (instrument, datetime)，实得单层 index={idx.name!r}"
            "（单层 Series 无法判断哪个轴是标的）")
    names = list(idx.names)
    if names != ["instrument", "datetime"]:
        if set(names) == {"instrument", "datetime"}:
            obj = obj.swaplevel("instrument", "datetime")
        else:
            raise ValueError(
                f"因子 Series 的 index 层名必须是 instrument/datetime，实得 {names}"
                "（层名不对就无法安全 unstack）")
    return obj.unstack("instrument").sort_index()


def _pick_close(panel: pd.DataFrame) -> str:
    for col in CLOSE_CANDIDATES:
        if col in panel.columns:
            return col
    raise ValueError(f"面板缺收盘价列（找过 {list(CLOSE_CANDIDATES)}，"
                     f"实有列 {list(panel.columns)[:10]}…）")


def _col_wide(panel: pd.DataFrame, col: str) -> pd.DataFrame:
    """取面板某一列成宽表；面板 index 层序反了也能救回来。"""
    if not isinstance(panel, pd.DataFrame):
        raise TypeError(f"panel 必须是 DataFrame，实得 {type(panel).__name__}")
    if col not in panel.columns:
        raise ValueError(f"面板缺列 {col!r}")
    s = panel[col]
    if isinstance(s.index, pd.MultiIndex):
        return as_wide(s)
    return s.to_frame().sort_index()


# ----------------------------------------------------------------- 数学工具
def _row_corr(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """逐行（每根 bar）截面 Pearson 相关；只用两端都有限的单元格。

    用 `nansum` 而不是 `dropna`：既快，又天然处理"本 bar 只有一部分标的在场"。
    某一行有效点不足 2 个 / 任一侧方差为 0 ⇒ 该行给 NaN（由调用方决定丢弃）。
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        am = np.nanmean(a, axis=1, keepdims=True)
        bm = np.nanmean(b, axis=1, keepdims=True)
        da, db = a - am, b - bm
        num = np.nansum(da * db, axis=1)
        den = np.sqrt(np.nansum(da * da, axis=1) * np.nansum(db * db, axis=1))
        r = num / den
    r[~np.isfinite(r)] = np.nan
    return r


def _row_ranks(a: np.ndarray) -> np.ndarray:
    """逐行秩（NaN 保持 NaN）—— 用来算 RankIC（= 秩上的 Pearson）。"""
    return pd.DataFrame(a).rank(axis=1).to_numpy(dtype=float)


def _row_mean(y: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """按 mask 取逐行均值；该行没有任何入选单元格 ⇒ NaN。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        return np.nanmean(np.where(mask, y, np.nan), axis=1)


def _f(x) -> float | None:
    """转成可 JSON 化的 float（NaN/Inf/None ⇒ None，**绝不编成 0**）。"""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _tstat(x: np.ndarray) -> float | None:
    """单样本 t（均值/(标准差/√n)）；样本 <2 或零方差 ⇒ None（不编数）。"""
    v = np.asarray(x, dtype=float)
    v = v[np.isfinite(v)]
    if v.size < 2:
        return None
    sd = float(np.std(v, ddof=1))
    if not math.isfinite(sd) or sd == 0.0:
        return None
    return _f(float(np.mean(v)) / (sd / math.sqrt(v.size)))


def _bucket_specs(buckets) -> tuple[list[tuple[str, int, int]], int]:
    """把 `buckets=(1,3,5,10,20)` 展开成桶区间（名字即判据，别随手改）。

    **前三个 k** 用**嵌套前缀**：`b1_1`（第 1 名）/ `b1_3`（前 3）/ `b1_5`（前 5）
    —— 这是"手上只拿 1/3/5 只"的敏感度检查，必须互相嵌套才比得出来。
    **其余 k** 用相邻区间：`b6_10`（第 6~10 名）/ `b11_20`（第 11~20 名），
    末尾再补一个尾部桶 `b{20+1}_{40}`（第 21~40 名）。
    缺省 `buckets=(1,3,5,10,20)` ⇒ 键恰好是
    `b1_1 / b1_3 / b1_5 / b6_10 / b11_20 / b21_40`（另有 `bottom`，见 `l1_metrics`）。
    """
    ks = sorted({int(k) for k in buckets if int(k) > 0})
    if not ks:
        raise ValueError(f"buckets 必须含至少一个正整数，实得 {buckets!r}")
    specs: list[tuple[str, int, int]] = []
    prev = 0
    for i, k in enumerate(ks):
        lo = 1 if i < 3 else prev + 1
        specs.append((f"b{lo}_{k}", lo, k))
        prev = k
    kmax = ks[-1]
    specs.append((f"b{kmax + 1}_{2 * kmax}", kmax + 1, 2 * kmax))
    return specs, kmax


# --------------------------------------------------------------- L1 主口径
def l1_metrics(factor, panel: pd.DataFrame, *, start: str, end: str, horizon: int = 1,
               buckets=(1, 3, 5, 10, 20),
               lags=(1, 2, 3, 6, 12, 24, 48)) -> dict:
    """因子层指标：窗口内逐 bar 横截面，**不碰任何策略模板/成本/换手**。

    参数
    ----
    factor : Series(MultiIndex (instrument, datetime)) 或宽表 DataFrame —— 因子分数（越大越看多）。
    panel  : MultiIndex(instrument, datetime) 的面板，收盘价列名 `$close`（兼容 `close`）。
    start/end : 评估窗口（`.loc[start:end]`，与 `eval_core` 同口径）。**必须显式给**。
    horizon : 前瞻持有期（根 bar）。`horizon=1` ⇒ `ret_next` 就是下一根 bar 的收益
              （`close.shift(-1)/close - 1`，与 `close.pct_change().shift(-1)` 等价）。
    buckets : 分桶上界序列（见 `_bucket_specs`）。
    lags    : IC 衰减用的滞后序列（根 bar）。

    产出（键全部可 JSON 化；算不出来的一律 `None`，**不编 0**）
    ---------------------------------------------------------
    `n_bars` 参与统计的 bar 数（该 bar 有效标的三 ≥ `MIN_CS`）；`n_ic` IC 真正可算的 bar 数；
    `coverage` 因子有值格 / 面板有收盘价格；`ic_mean/ic_std/icir/ic_t/ic_pos_share`（Pearson IC）；
    `rank_ic_mean/rank_ic_std/rank_icir/rank_ic_t`（Spearman）；
    `buckets` `{桶名: {mean_bp, t}}`，按分数**降序**分桶（`b1_1` = 第 1 名；键名规则见
    `_bucket_specs`；`bottom` = 分数最低的 `K_SPREAD`=5 名，与 `top_minus_bottom` 同口径）；
    `top_minus_next_bp/t`（前 5 名等权 − 紧接其后 5 名等权，单位 bp/根）；
    `top_minus_bottom_bp/t`（前 5 名 − 最低 5 名，bp/根）；
    `ic_by_lag` `{lag: rank_ic_mean}`（**滞后** L 根 bar 的**RankIC** vs 同一前瞻收益 ⇒ 衰减曲线；
    2026-11-28 起与 `rank_ic_mean` 同口径，原为原始值 Pearson）；
    `half_life_bars`（首个 `|rank_ic(L)| <= |rank_ic(1)|/2` 的 L，否则 None）。
    ⚠️ 判读注意：`|rank_ic(lag=1)|` 本身接近 0（因子在 1 根 bar 上就没有延续性）时，这个"减半"判据
    只是拿噪声比噪声 ⇒ 半衰期 `None`，评分卡按「算不出 ⇒ 不过闸」处理（**不解释成长半衰期**）。
    `distinct_med`（每 bar 不同值个数的中位数）；`degenerate`（`distinct_med < 3`）。

    🔴 **窗口边界**（2026-11-28 收紧）：前瞻收益**只在窗口内**算 ⇒ 窗口末 `horizon` 根 bar
    没有标签（不进 IC/分桶统计）；**绝不用窗口之外的未来数据**。滞后因子（`ic_by_lag`）
    读的是窗口之前的**历史**，属于允许方向。生产窗口（T/O 段）末 = 面板末 ⇒ 读数不变；
    但**中段窗口**（如旧 dev 2022-01-01~2024-12-31）会比旧实现少最后一根 bar 的标签。

    fail-closed：因子空 / 全 NaN / 窗口内没有一根 bar 凑够 `MIN_CS` 个标的 ⇒ `ValueError`
    （消息里点名病因；**绝不返回 0 分**）。
    """
    fw = as_wide(factor)
    if fw.size == 0:
        raise ValueError("因子为空（as_wide 后 0 个单元格）")
    close = _col_wide(panel, _pick_close(panel))
    if close.empty:
        raise ValueError("面板收盘价为空")
    f_all = fw.reindex(index=close.index, columns=close.columns)
    if int(f_all.notna().to_numpy().sum()) == 0:
        raise ValueError(
            "因子与面板对齐后全为空（因子 index/columns 与面板不匹配？"
            f"因子 {fw.shape[0]} 行 × {fw.shape[1]} 列；面板 {close.shape[0]} × {close.shape[1]}）")

    h = max(1, int(horizon))
    # 🔴 边界口径（2026-11-28 收紧）：**前瞻收益只在窗口内算** —— 先切片再 shift，
    # 窗口末 h 根没有标签（NaN）⇒ **绝不读窗口之后的未来**。
    # 旧实现是「先 shift 再切片」，窗口最后 h 根用的是窗口外的收益 ⇒ 窗口读数被窗后数据
    # 污染（判据 S5 抓到：把 dev 窗口之后的数据全部置乱，dev 的 RankIC 会跟着变）。
    # 提醒：**滞后因子用全历史**（`f_all.shift(L)`）是**有意**的 —— 那只读过去，不是泄漏。
    c = close.loc[start:end]
    f = f_all.loc[start:end]
    y = c.shift(-h) / c - 1.0
    if c.empty:
        raise ValueError(f"窗口 {start}~{end} 内面板没有任何 bar")

    valid = f.notna() & y.notna() & c.notna()
    n_pair = valid.sum(axis=1)
    keep = (n_pair >= MIN_CS).to_numpy()
    n_bars = int(keep.sum())
    coverage = _f(valid.to_numpy().sum() / max(int(c.notna().to_numpy().sum()), 1))
    if n_bars == 0:
        raise ValueError(
            f"窗口 {start}~{end} 内没有一根 bar 有 ≥{MIN_CS} 个可用标的"
            f"（面板 {int(c.shape[0])} 根 bar / 窗口内最多 {int(n_pair.max() if len(n_pair) else 0)} 个标的"
            f" / 因子覆盖 {coverage if coverage is not None else 0:.1%}）")

    F = f.where(valid).to_numpy(dtype=float)
    Y = y.where(valid).to_numpy(dtype=float)
    N = n_pair.to_numpy(dtype=float)[:, None]

    # ---- IC（Pearson）与 RankIC（Spearman）--------------------------------
    ic_all = _row_corr(F, Y)
    ric_all = _row_corr(_row_ranks(F), _row_ranks(Y))
    ic = ic_all[keep]
    ric = ric_all[keep]
    ic_ok = ic[np.isfinite(ic)]
    ric_ok = ric[np.isfinite(ric)]

    def _dist(x: np.ndarray) -> dict:
        """均值/标准差/IR/t（IR = 均值/标准差，**不年化**；t = IR × √n）。"""
        if x.size == 0:
            return {"mean": None, "std": None, "ir": None, "t": None, "pos": None}
        m = float(np.mean(x))
        sd = float(np.std(x, ddof=1)) if x.size > 1 else 0.0
        ir = _f(m / sd) if sd > 0 else None
        return {"mean": _f(m), "std": _f(sd), "ir": ir,
                "t": _f(ir * math.sqrt(x.size)) if ir is not None else None,
                "pos": _f(float((x > 0).mean()))}

    dic = _dist(ic_ok)
    dric = _dist(ric_ok)

    # ---- 分桶（按分数降序）------------------------------------------------
    R = f.where(valid).rank(axis=1, ascending=False, method="first").to_numpy(dtype=float)
    specs, _kmax = _bucket_specs(buckets)
    buckets_out: dict[str, dict] = {}
    for name, lo, hi in specs + [("bottom", -1, -1)]:
        if name == "bottom":
            mask = R > (N - float(K_SPREAD))
        else:
            mask = (R >= float(lo)) & (R <= float(hi))
        ser = _row_mean(Y, mask)[keep]
        buckets_out[name] = {"mean_bp": _f(float(np.nanmean(ser)) * 1e4) if np.any(np.isfinite(ser)) else None,
                             "t": _tstat(ser)}

    # ---- top − next / top − bottom（每侧 K_SPREAD 名）----------------------
    k = K_SPREAD
    top5 = _row_mean(Y, R <= float(k))
    nxt5 = _row_mean(Y, (R > float(k)) & (R <= float(2 * k)))
    bot5 = _row_mean(Y, R > (N - float(k)))
    tn = (top5 - nxt5)[keep]
    tb = (top5 - bot5)[keep]
    top_minus_next_bp = _f(float(np.nanmean(tn)) * 1e4) if np.any(np.isfinite(tn)) else None
    top_minus_bottom_bp = _f(float(np.nanmean(tb)) * 1e4) if np.any(np.isfinite(tb)) else None

    # ---- IC 衰减 / 半衰期（滞后 L 根 bar 的因子 vs 同一前瞻收益）----------
    ic_by_lag: dict[int, float | None] = {}
    for lag in lags:
        L = int(lag)
        if L <= 0:
            continue
        fl = f_all.shift(L).loc[start:end]
        vl = fl.notna() & y.notna() & c.notna()
        ok_rows = (vl.sum(axis=1).to_numpy() >= MIN_CS)
        if not ok_rows.any():
            ic_by_lag[L] = None
            continue
        # 与四闸头条指标同口径：**RankIC**（逐行秩后求 Pearson）。
        # 2026-11-28 修正：原用原始值 Pearson ⇒ 与 `rank_ic_mean` 不是一回事，
        # 尾部型因子会算出 `ic(1)≈0.001` 而 `rank_ic≈0.037`，半衰期因此退化成 None（判据无从评估）。
        r_l = _row_corr(_row_ranks(fl.where(vl).to_numpy(dtype=float)),
                        _row_ranks(y.where(vl).to_numpy(dtype=float)))
        sel = ok_rows & np.isfinite(r_l)
        ic_by_lag[L] = _f(float(np.mean(r_l[sel]))) if sel.any() else None

    half_life = None
    ref = ic_by_lag.get(1)
    if ref is not None and abs(ref) > 0.0:
        for L in sorted(ic_by_lag):
            v = ic_by_lag[L]
            if v is None:
                continue
            if abs(v) <= abs(ref) / 2.0:
                half_life = int(L)
                break

    # ---- 退化检测 ---------------------------------------------------------
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        distinct = f.where(valid).nunique(axis=1).to_numpy(dtype=float)[keep]
    dmed = _f(float(np.nanmedian(distinct))) if distinct.size else None
    degenerate = bool(dmed is not None and dmed < 3.0)

    return {
        "window": f"{start}~{end}", "horizon": h, "min_cs": int(MIN_CS),
        "n_bars": n_bars, "n_ic": int(ic_ok.size), "coverage": coverage,
        "ic_mean": dic["mean"], "ic_std": dic["std"], "icir": dic["ir"], "ic_t": dic["t"],
        "ic_pos_share": dic["pos"],
        "rank_ic_mean": dric["mean"], "rank_ic_std": dric["std"],
        "rank_icir": dric["ir"], "rank_ic_t": dric["t"],
        "buckets": buckets_out,
        "top_minus_next_bp": top_minus_next_bp, "top_minus_next_t": _tstat(tn),
        "top_minus_bottom_bp": top_minus_bottom_bp, "top_minus_bottom_t": _tstat(tb),
        "ic_by_lag": ic_by_lag, "half_life_bars": half_life,
        "distinct_med": dmed, "degenerate": degenerate,
    }


def l1_score(m: dict) -> float | None:
    """把 L1 明细压成一个可排序的标量（`[-1, 1]`）。

    ```
    0.40*clip(rank_ic_mean / 0.03, -1, 1)
  + 0.25*clip(rank_icir     / 0.50, -1, 1)
  + 0.20*clip(top_minus_next_bp / 5.0, -1, 1)
  + 0.15*clip(top_minus_bottom_t / 2.0, -1, 1)
    ```

    🔴 **这组权重是初值、未调参**（2026-11-27 落地时的先验：拿 IC 量级作主轴，收益价差与
    多空 t 只作方向性佐证）。调参需要留样本外证据，别在挖掘循环里边跑边改。

    `degenerate=True`（每 bar 不同值中位数 < 3）或 `n_bars < MIN_BARS_FOR_SCORE`（50）⇒ `None`；
    `rank_ic_mean` 缺失 ⇒ `None`；其余分项缺失（None/NaN）⇒ 该分项按 0 计（不编分）。
    **例外一条**：`rank_ic_std == 0` 且 `rank_ic_mean != 0` 时 IR 数学上无界（零离散 + 非零均值），
    按 `±1` 满分计 —— 否则一个"每根 bar IC 都恰好 1.0"的完美因子反而会被判 `None`。
    """
    if not isinstance(m, dict):
        return None
    if bool(m.get("degenerate")):
        return None
    if int(m.get("n_bars") or 0) < MIN_BARS_FOR_SCORE:
        return None
    ric = _f(m.get("rank_ic_mean"))
    if ric is None:
        return None
    ricir = _f(m.get("rank_icir"))
    if ricir is None:
        if _f(m.get("rank_ic_std")) == 0.0 and ric != 0.0:
            ricir = math.inf if ric > 0 else -math.inf
        else:
            return None
    tnext = _f(m.get("top_minus_next_bp")) or 0.0
    tb_t = _f(m.get("top_minus_bottom_t")) or 0.0
    total = (W_RANK_IC * float(np.clip(ric / 0.03, -1.0, 1.0))
             + W_RANK_ICIR * float(np.clip(ricir / 0.50, -1.0, 1.0))
             + W_TOP_NEXT * float(np.clip(tnext / 5.0, -1.0, 1.0))
             + W_TOPBOT_T * float(np.clip(tb_t / 2.0, -1.0, 1.0)))
    return round(float(total), 6)


def l1_text(m: dict) -> str:
    """一行摘要（给人看/给 LLM 看）：RankIC / ICIR / 多空 t / 半衰期 / 退化 / L1 分。"""
    def _n(v, nd=4, scale=1.0):
        fv = _f(v)
        return "—" if fv is None else f"{fv * scale:.{nd}f}"

    if not isinstance(m, dict) or not m:
        return "L1：无明细"
    hl = m.get("half_life_bars")
    sc = l1_score(m)
    return (f"L1 窗口{m.get('window', '?')} bar={m.get('n_bars', 0)} "
            f"RankIC={_n(m.get('rank_ic_mean'))} ICIR={_n(m.get('rank_icir'), 2)} "
            f"多空t={_n(m.get('top_minus_bottom_t'), 2)} 半衰期={hl if hl is not None else '—'}根 "
            f"top−next={_n(m.get('top_minus_next_bp'), 2)}bp "
            f"退化={'是' if m.get('degenerate') else '否'}(不同值中位 {_n(m.get('distinct_med'), 0)}) "
            f"L1分={'—' if sc is None else f'{sc:+.3f}'}")


def _to_mi(wide: pd.DataFrame, name: str) -> pd.Series:
    """宽表 → MultiIndex(instrument, datetime) 的 Series（面板/因子的标准形状）。"""
    s = wide.stack()
    s.index = s.index.set_names(["datetime", "instrument"])
    return s.swaplevel("instrument", "datetime").sort_index().rename(name)


if __name__ == "__main__":  # 自检：造一个完美前视因子，L1 必须给满分档
    import sys

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    rng = np.random.default_rng(0)
    n_bar, n_inst = 220, 40
    idx = pd.date_range("2022-01-01", periods=n_bar, freq="4h")
    cols = [f"C{i:02d}USDT" for i in range(n_inst)]
    ret = pd.DataFrame(rng.normal(0, 0.01, (n_bar, n_inst)), index=idx, columns=cols)
    close = (1.0 + ret).cumprod()
    panel = pd.DataFrame({"$close": _to_mi(close, "$close")})
    fac = _to_mi(close.shift(-1) / close - 1.0, "fwd")       # 完美前视因子
    mm = l1_metrics(fac, panel, start="2022-01-01", end="2024-12-31", horizon=1)
    print(l1_text(mm))
    print(f"L1分={l1_score(mm)}（完美前视因子应接近 +1）")
    print(f"取负后 L1分={l1_score(l1_metrics(fac * -1.0, panel, start='2022-01-01', end='2024-12-31'))}"
          "（应接近 −1）")
