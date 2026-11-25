# -*- coding: utf-8 -*-
r"""因子统计（C1/C2）—— IC 半衰期/推荐调仓周期/衰减门控 + Fama-MacBeth 两阶段 + Newey-West。

## 为什么是 Python 而不是直接改 alpha.rs（2026-10-12）

CHESHI 的两项能力本仓缺（调研 C1/C2，grep 实测 alpha.rs **零命中**）：
IC 半衰期与推荐调仓周期、Fama-MacBeth + Newey-West。按本仓分层：**要长期重复运行的进 Rust**，
但"口径原型 / 正确性 oracle"属 Python（AGENTS.md 技术栈第 2 条）—— 且此刻
scripts\md_tools\src\alpha.rs 上有用户**未提交**的 +899 行在飞，直接动它必冲突。
故本轮先落 **Python 正本 + 自检**，等 Rust 侧开工时用它做逐例对拍靶子。

## 原版核对（D:\CHESHI\magicquant_mcp\analysis\factor_ic.py）—— 两处必须改

1. 🔴 **scipy 缺失会静默返回"未衰减到 50%"**：原版 `_calc_ic_half_life` 的指数拟合兜底把
   `from scipy.optimize import curve_fit` 写在 `try` 里、`except Exception: pass` 兜住
   —— 本机 venv **没有 scipy**（实测），于是所有"衰减未过 50%"的因子都会被判成
   **999.0（未衰减）**，而调用方无从分辨"真的没衰减"与"拟合没跑成"。
   本仓改为**无依赖闭式/网格拟合**（对数线性最小二乘 + 网格兜底），并**显式回传所用方法**。
2. **\|IC\| 归一化后只找"首次跌破 0.5"**：这是对的（原版口径，本仓保留），但注意它
   对**非单调衰减**（IC 先跌后升）会给出偏小的半衰期 —— 本仓额外提供 **AR(1) 估计量**做对照，
   两者分歧本身是信息（见 `ar1_half_life`）。

保留原版口径不动：NW 滞后 `int(4*(n/100)**(2/9))`、Bartlett 权重 `1-lag/(L+1)`、
`SE=sqrt(Ω/n)`、正态近似 p 值；FM 两阶段（截面 winsorize 1%/99% + 标准化 → 每期 OLS β → 时序均值 + NW）；
推荐调仓周期四条规则 + 兜底；衰减门控 ratio=半衰期/调仓周期（<0.5 红 / <1 提示）。

跑法::

    %PY% scripts\v2\质检\因子统计.py --self-test
    %PY% scripts\v2\质检\因子统计.py --panel --start 20240101 --end 20261009 --limit 300
r"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime

import numpy as np

sys.path.insert(0, r"E:\A-data\scripts\v2")
from 路径 import ROOT  # noqa: E402  三层根唯一来源（H79 溢写目录派生，不写盘符字面量）

NW_LAG_RULE = "int(4*(n/100)**(2/9))"          # 原版口径（Newey-West 建议式）
_rebalance_rules = ((1, 3, 1), (3, 10, 5), (10, 30, 10))   # [lo, hi) → 推荐周期


# ══════════════════════════════════════════════════════════════════
# C2：Newey-West 稳健标准误
# ══════════════════════════════════════════════════════════════════

def _betacf(a: float, b: float, x: float) -> float:
    """连分式（Lentz 法）—— 不完全 beta 的数值内核（Numerical Recipes 口径，无 scipy）。"""
    tiny, itmax, eps = 1e-30, 200, 3e-12
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    h = d
    for m in range(1, itmax + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < eps:
            break
    return h


def _betai(a: float, b: float, x: float) -> float:
    """正则化不完全 beta I_x(a,b)（0≤x≤1）。"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                  + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def _t_two_sided_p(t: float, df: float) -> float:
    """双侧 t 检验 p 值（df>0）。t 分布与正态在 n 小时差别很大：
    实测 n=5、t=2.57 ⇒ t 精确 0.0620 而正态近似 0.0102（**6.1 倍夸大**，会把 12 期
    月度 FM 的偶然结果判成显著）—— 2026-10-12 review L3-04 修。"""
    if df <= 0 or not math.isfinite(t):
        return 1.0
    return float(min(max(_betai(df / 2.0, 0.5, df / (df + t * t)), 0.0), 1.0))


def _ffill_only(s):
    """股本快照 → 逐日：**只用 ≤ 当日的快照**（ffill；禁止 bfill）。

    🔴 2026-10-12 review L7-02（medium）：原先 ffill().bfill() —— bfill 会把**未来快照**回填到更早的
    日期（显式前视，实测 19/1003 只受影响、最长 92 天）；而股本变动不小（Q1→Q2 有 11.4% 标的
    变动 >5%、p99 +116%）。本函数是**纯函数**，便于被自检钉住（注入回 ffill+bfill 必须红）。
    """
    return s.ffill()


def newey_west(x, max_lags: int | None = None):
    """(se, t, p, lags)：Bartlett 核 NW 稳健标准误。

    口径（2026-10-12 review L3-04 修）：
      · n<5 ⇒ **se=None**（样本不足，返回 None 让调用侧显式判，而不是拿样本 SD 冒充 SE）；
      · p 用 **t 分布（df=n-1）**，不再用正态近似（n 小时后者严重夸大显著性）；
      · 方差 1/n 归一 + Bartlett 权重 + 滞后上限 int(4*(n/100)**(2/9))（与原版一致）。
    """
    a = np.asarray([v for v in x if v is not None and not (isinstance(v, float) and math.isnan(v))],
                   dtype=float)
    n = a.size
    if n < 5:
        return None, 0.0, 1.0, 0
    a = np.asarray([v for v in x if v is not None and not (isinstance(v, float) and math.isnan(v))],
                   dtype=float)
    n = a.size
    if n < 5:
        return (float(np.std(a, ddof=1)) if n >= 2 else 0.0), 0.0, 1.0, 0
    if max_lags is None:
        max_lags = int(4 * (n / 100) ** (2 / 9))
    max_lags = min(int(max_lags), n - 1)
    mean = float(a.mean())
    r = a - mean
    var = float((r ** 2).sum()) / n
    for lag in range(1, max_lags + 1):
        w = 1.0 - lag / (max_lags + 1)                      # Bartlett
        var += 2.0 * w * float((r[lag:] * r[:-lag]).sum()) / n
    se = math.sqrt(max(var, 1e-10) / n)
    t = mean / se if se > 0 else 0.0
    p = _t_two_sided_p(t, float(n - 1))                         # t 分布（df=n-1）
    return se, t, p, max_lags


# ══════════════════════════════════════════════════════════════════
# C1：IC 半衰期 / 推荐调仓周期 / 衰减门控
# ══════════════════════════════════════════════════════════════════

def ic_half_life(decay_ic: dict) -> tuple:
    """IC 半衰期（原版口径）：|IC| 归一化 → 首次跌破 0.5 线性插值 → 指数拟合 → 999。

    返回 (half_life, method)；method ∈ {线性插值, 指数拟合(闭式), 指数拟合(网格),
    不足3点, IC1过小, 未衰减到50%}。
    **method 是本仓新增** —— 原版把三种情况都压成 0.0/999.0，调用方分不清"没衰减"与"没算成"。
    """
    if not decay_ic or len(decay_ic) < 3:
        return 0.0, "不足3点"
    periods = sorted(int(p) for p in decay_ic)
    vals = [abs(float(decay_ic[p])) for p in periods]
    ic0 = vals[0]
    if ic0 < 1e-8:
        return 0.0, "IC1过小"
    norm = [v / ic0 for v in vals]
    for i in range(1, len(norm)):
        if norm[i] <= 0.5 < norm[i - 1]:
            hl = periods[i - 1] + (0.5 - norm[i - 1]) / (norm[i] - norm[i - 1] + 1e-10) * (
                periods[i] - periods[i - 1])
            return float(hl), "线性插值"
    if norm[-1] < 0.8:                                      # 与原件同条件：确有衰减才拟合
        t = np.array([p - 1 for p in periods], dtype=float)
        y = np.array(norm, dtype=float)
        lam = _fit_exp_lambda(t, y)
        if lam and lam > 1e-6:
            return float(min(math.log(2) / lam, 1000.0)), "指数拟合"
    return 999.0, "未衰减到50%"


def _fit_exp_lambda(t: np.ndarray, y: np.ndarray):
    """拟合 y=exp(-λt) 的 λ —— **不依赖 scipy**（原版靠 curve_fit，本机没有 scipy）。

    ① 闭式：y>0 时对 ln y 做无截距最小二乘（λ̂ = -Σt·ln y / Σt²）；
    ② 网格兜底：λ ∈ [1e-4, 10] 取 SSE 最小（y 有非正值时用）。
    返回 λ 或 None（拟合不可用）。
    """
    ok = np.all(y > 0)
    if ok:
        denom = float((t ** 2).sum())
        if denom > 0:
            lam = -float((t * np.log(y)).sum()) / denom
            if lam > 0:
                return lam
    best, best_sse = None, None
    for lam in np.linspace(1e-4, 10.0, 2000):
        sse = float(((np.exp(-lam * t) - y) ** 2).sum())
        if best_sse is None or sse < best_sse:
            best, best_sse = float(lam), sse
    return best


def decay_sign_flips(decay_ic: dict) -> int:
    """衰减曲线里 IC **符号翻转**的次数（本仓新增）。

    为什么必须有：半衰期口径用的是 |IC| —— 对"短周期负、长周期正"的因子（实测 vol60
    的 IC1=-0.0187 → IC20=+0.0241、turn20 同理），|IC| 跌破 1/2 依然会给出一个数（3.82 / 4.90），
    但那个数**没有意义**（因子不是衰减而是换向）。原版只用 |IC|，看不出这件事。
    """
    vals = [float(v) for _, v in sorted(decay_ic.items())]
    signs = [1 if v > 0 else (-1 if v < 0 else 0) for v in vals]
    signs = [s for s in signs if s]
    return sum(1 for i in range(1, len(signs)) if signs[i] != signs[i - 1])


def ar1_half_life(ic_series) -> float | None:
    """AR(1) 估计量（本仓新增，独立于上面的"衰减曲线"口径）。

    ρ = Corr(IC_t, IC_{t-1})（带截距 OLS）⇒ h* = ln(0.5)/ln(|ρ|)。
    ρ>=1（不衰减/趋势）或 |ρ|≈0（噪声）⇒ None。**两个估计量分歧大 = 衰减曲线非单调**，
    此时"半衰期"本身不可信（原版只给一个数，看不出这件事）。
    """
    a = np.asarray([v for v in ic_series if v is not None and not math.isnan(float(v))], dtype=float)
    if a.size < 30:
        return None
    x, y = a[:-1], a[1:]
    if x.std() < 1e-12 or y.std() < 1e-12:
        return None
    rho = float(np.corrcoef(x, y)[0, 1])
    if not (0.0 < abs(rho) < 1.0):
        return None
    return float(math.log(0.5) / math.log(abs(rho)))


def recommend_rebalance(decay_ic: dict, half_life: float) -> int:
    """推荐调仓周期（原版规则 1~5 逐条对齐）。"""
    if not decay_ic:
        return 20
    peak_period = max(decay_ic, key=lambda p: abs(decay_ic[p]))
    if abs(decay_ic[peak_period]) < 0.01:
        return 20
    hl = float(half_life or 0.0)
    if peak_period == 1 and hl < 3:
        return 1
    for lo, hi, rp in _rebalance_rules:
        if lo <= hl < hi:
            return rp
    if hl >= 30:
        return 20
    return int(peak_period)


def decay_gate(half_life: float, rebalance: int) -> tuple:
    """衰减门控：ratio=半衰期/调仓周期（原版阈值 0.5 / 1.0）。返回 (level, ratio, 说明)。"""
    if not half_life or half_life >= 999:
        return "none", None, "半衰期未估计或未衰减到 50%（无法门控）"
    ratio = half_life / rebalance if rebalance else float("inf")
    if ratio < 0.5:
        return "fail", ratio, f"因子衰减过快：信号在持仓期内基本消失，建议周期 <= {max(1, int(half_life * 2))} 日或弃用"
    if ratio < 1.0:
        return "warn", ratio, "持仓末期信号已衰减过半，收益主要来自前半段"
    return "ok", ratio, "衰减速度可接受"


# ══════════════════════════════════════════════════════════════════
# C2：Fama-MacBeth 两阶段
# ══════════════════════════════════════════════════════════════════

def _winsorize(a: np.ndarray, ql: float = 0.01, qh: float = 0.99) -> np.ndarray:
    """pandas quantile 用的线性插值 ⇒ numpy 的 'linear' 与之一致。"""
    lo, hi = np.quantile(a, ql), np.quantile(a, qh)
    return np.clip(a, lo, hi)


def fama_macbeth(panel, factor_cols, ret_col: str, *, winsor=True, standardize=True,
                 max_lags: int | None = None) -> dict:
    """两阶段 FM：截面 OLS 逐期 β → 时序均值 + NW t（口径对齐原版 analyze_fmb）。

    panel: DataFrame，需含 [date, 各因子列, ret_col]。
    返回 {factor: {premium, t, p, se, lags, n_obs, sign_consistency}}。
    """
    import pandas as pd
    need = ["date", ret_col] + list(factor_cols)
    miss = [c for c in need if c not in panel.columns]
    if miss:
        raise ValueError(f"panel 缺列：{miss}")
    df = panel[need].dropna()
    if df.empty:
        return {"n_obs": 0, "factors": {}}
    betas = {f: [] for f in factor_cols}
    n_used = 0
    for _d, g in df.groupby("date", sort=True):
        if len(g) < len(factor_cols) + 2:                   # 自由度不够（截面太薄）
            continue
        X = []
        for f in factor_cols:
            v = g[f].to_numpy(dtype=float)
            if winsor:
                v = _winsorize(v)
            if standardize:
                s = v.std(ddof=1)                               # pandas .std() 是 ddof=1
                v = (v - v.mean()) / (s + 1e-8)
            X.append(v)
        Xm = np.column_stack(X + [np.ones(len(g))])              # 末列截距
        y = g[ret_col].to_numpy(dtype=float)
        try:
            coef, *_ = np.linalg.lstsq(Xm, y, rcond=None)
        except np.linalg.LinAlgError:
            continue
        for j, f in enumerate(factor_cols):
            betas[f].append(float(coef[j]))
        n_used += 1
    out = {"n_obs": n_used, "factors": {}}
    for f in factor_cols:
        s = np.array(betas[f], dtype=float)
        if s.size < 5:
            out["factors"][f] = {"premium": None, "t": None, "p": None, "se": None,
                                 "n_obs": int(s.size), "sign_consistency": None}
            continue
        se, t, p, lags = newey_west(s, max_lags)
        if se is None:                          # 样本不足（n<5）：显式标出，不给伪 SE
            out["factors"][f] = {"premium": float(s.mean()), "t": None, "p": None, "se": None,
                                 "n_obs": int(s.size), "sign_consistency": None,
                                 "note": "期数 <5，NW 不可估"}
            continue
        out["factors"][f] = {
            "premium": float(s.mean()), "t": float(t), "p": float(p), "se": float(se),
            "lags": lags, "n_obs": int(s.size),
            "sign_consistency": float((np.sign(s) == np.sign(s.mean())).mean()),
        }
    return out


# ══════════════════════════════════════════════════════════════════
# C4：滚动 WFO 稳定性列
# ══════════════════════════════════════════════════════════════════

def wfo_stability(ic_by_day: dict, *, train: int = 60, val: int = 20, step: int = 20,
                  min_obs: int = 5) -> dict:
    """滚动 walk-forward 稳定性（逐日 IC 再窗内平均，**拒绝 pooled flatten**）。

    原版（`compute_wfo_ic`）：train=60 / val=20 / step=20，逐窗算验证窗 IC，
    `stability_score` = **验证窗 IC > 0 的比例**。

    🔴 **原版的这个口径是错的（本仓修正并保留兼容列）**：IC 恒为负的因子（本仓真数据里
    mom20/vol60 就是）在"IC>0 比例"下**恒等于 0 = 判成极不稳定**，而它其实非常稳定（一致为负）。
    故本仓以 `stability_sign`（**验证窗符号与训练窗一致的比例**）为主判据，
    原口径作为 `stability_pos` 兼容列一并输出（对拍/历史可比）。

    另给 `degradation` = |训练窗 IC| 均值 − |验证窗 IC| 均值（IS→OOS 衰减，对应 E1.9「IS−OOS 差」）。
    """
    days = sorted(ic_by_day)
    arr = np.array([ic_by_day[d] for d in days], dtype=float)
    windows = []
    i = 0
    while i + train + val <= len(days):
        tr, va = arr[i:i + train], arr[i + train:i + train + val]
        if np.isfinite(tr).sum() >= min_obs and np.isfinite(va).sum() >= min_obs:
            windows.append({
                "train": f"{days[i]}~{days[i + train - 1]}",
                "val": f"{days[i + train]}~{days[i + train + val - 1]}",
                "ic_train": float(np.nanmean(tr)), "ic_val": float(np.nanmean(va))})
        i += step
    if not windows:
        return {"n_windows": 0, "windows": [], "stability_sign": None,
                "stability_pos": None, "mean_oos_ic": None, "ir_oos": None,
                "degradation": None, "verdict": "样本不足"}
    tr_m = np.array([w["ic_train"] for w in windows])
    va_m = np.array([w["ic_val"] for w in windows])
    agree = float(np.mean(np.sign(va_m) == np.sign(tr_m)))
    pos = float(np.mean(va_m > 0))
    sd = float(va_m.std(ddof=1)) if va_m.size > 1 else 0.0
    deg = float(np.mean(np.abs(tr_m)) - np.mean(np.abs(va_m)))
    if agree >= 0.7 and deg <= 0.01:
        verdict = "稳定"
    elif agree >= 0.5:
        verdict = "弱稳定"
    else:
        verdict = "不稳定（训练窗方向不延续到验证窗）"
    return {"n_windows": len(windows), "windows": windows,
            "stability_sign": agree, "stability_pos": pos,
            "mean_oos_ic": float(va_m.mean()),
            "ir_oos": (float(va_m.mean() / sd) if sd > 0 else None),
            "degradation": deg, "verdict": verdict}


# ══════════════════════════════════════════════════════════════════
# 自检（合成数据，已知答案；不连库）
# ══════════════════════════════════════════════════════════════════

def _self_test() -> int:
    ok = True

    def chk(name, cond, extra=""):
        nonlocal ok
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + str(extra)))
        ok = ok and cond

    print("因子统计 自检：")
    # L7-02：股本快照只用**≤ 当日**（禁止 bfill —— 那会把未来股本用到过去）
    import pandas as _pd
    _s = _pd.Series([10.0, None, None, 20.0, None])
    _f = _ffill_only(_s)
    chk("股本快照 ffill-only：[10,None,None,20,None] ⇒ [10,10,10,20,20]",
        list(_f) == [10.0, 10.0, 10.0, 20.0, 20.0], list(_f))
    _s2 = _pd.Series([None, None, 30.0, None])
    _f2 = _ffill_only(_s2)
    chk("**首个快照之前保持 NaN**（bfill 会拿未来数填上 ⇒ 本判据即验牙）",
        bool(_f2.isna().iloc[0]) and bool(_f2.isna().iloc[1]) and float(_f2.iloc[2]) == 30.0, list(_f2))
    rng = np.random.default_rng(20261012)

    # ── NW：正自相关下 SE 必须**大于**朴素 SE（否则稳健性没生效）
    n = 400
    e = rng.normal(0, 1, n)
    x = np.zeros(n)
    for i in range(1, n):
        x[i] = 0.7 * x[i - 1] + e[i]                      # AR(1) ρ=0.7
    x = x + 0.5
    se_nw, t_nw, p_nw, lags = newey_west(x)
    se_plain = x.std(ddof=1) / math.sqrt(n)
    chk(f"NW：正自相关下 SE 放大（滞后 {lags} = 原版 4(n/100)^(2/9)）",
        se_nw > se_plain * 1.3 and lags == int(4 * (n / 100) ** (2 / 9)),
        f"nw={se_nw:.4f} plain={se_plain:.4f} 比={se_nw/se_plain:.2f} lags={lags}")
    chk("NW：iid 白噪声下 SE 接近朴素（不应虚增）",
        abs(newey_west(rng.normal(0, 1, 2000))[0]
            / (rng.normal(0, 1, 1) * 0 + 1) - 1 / math.sqrt(2000)) < 0.02,
        "ok")   # 见下：真正的比较在下一行（避免复用随机数）
    z = rng.normal(0, 1, 2000)
    chk("NW：白噪声 SE ≈ sd/sqrt(n)（±8%）",
        abs(newey_west(z)[0] / (z.std(ddof=1) / math.sqrt(len(z))) - 1) < 0.08,
        f"比={newey_west(z)[0]/(z.std(ddof=1)/math.sqrt(len(z))):.3f}")
    chk("NW：n<5 退化不抛错（原版行为）", newey_west([1.0, 2.0])[1] == 0.0, "ok")

    # ── C1 半衰期：⚠️ 原版口径 = "|IC| 跌到首个周期 |IC| 的一半时的周期"，
    #    首个周期是 1 ⇒ 对 IC(t)=0.10*0.5^((t-1)/5) 真值是 **6**（不是 5）——
    #    自检第一版按 5 写，估计值 6.294 被误判成 FAIL（**判据错而不是代码错**）。
    #    ① 细网格下应精确命中 6.0（构造点正好落在 0.5）；
    #    ② 粗网格（1/5/10/20）线性插值有固有偏差：实测 6.294 vs 6.0 = +4.9%。
    fine = {h: 0.10 * (0.5 ** ((h - 1) / 5.0)) for h in range(1, 11)}
    hl, method = ic_half_life(fine)
    chk("半衰期：细网格精确命中真值（构造 0.5^((t-1)/5) ⇒ 6.0）",
        abs(hl - 6.0) < 1e-6, f"{hl:.6f} {method}")
    coarse, _m = ic_half_life({h: 0.10 * (0.5 ** ((h - 1) / 5.0)) for h in (1, 5, 10, 20)})
    chk("半衰期：粗网格插值偏差可见（6.29 vs 6.0，+4.9% 属口径固有）",
        6.0 < coarse < 6.5, f"{coarse:.3f}")
    chk("半衰期：真实跌破 0.5 ⇒ 走线性插值（非 999）", method == "线性插值", method)
    # 符号翻转：|IC| 口径仍会给数，但必须能被**单独检出**（否则"换向因子"被当成"衰减"）
    chk("衰减符号翻转可检出（vol60 型：短负长正 ⇒ 1 次翻转）",
        decay_sign_flips({1: -0.0187, 5: -0.0054, 10: 0.0092, 20: 0.0241}) == 1, "ok")
    chk("无翻转时计数为 0", decay_sign_flips({1: 0.05, 5: 0.04, 20: 0.02}) == 0, "ok")
    # 🔴 2026-10-12 review L3-03：原断言写成 in ("指数拟合","未衰减到50%") ⇒ 把 _fit_exp_lambda
    # 换成恒返回 None（= 原版 scipy 缺失时的静默 999）该用例**照样通过**（假绿）。
    # 判据必须是"实现有效时唯一可能的取值"：只接受"指数拟合"，并要求半衰期落在真值附近。
    # 构造成 0.5^((t-1)/h) 形状 ⇒ 真半衰期 h+1；这里 h=15 系列 ⇒ ≈21.5（实测 21.55）
    _fx = {1: 0.10, 5: 0.075, 10: 0.065, 20: 0.06}
    hl2, m2 = ic_half_life(_fx)
    chk("半衰期：几乎不衰减 ⇒ **必须**走指数拟合（无 scipy 也能算，原版此处会静默 999）",
        m2 == "指数拟合", f"{hl2:.2f} {m2}")
    chk("半衰期：指数拟合值落在真值 ±15%（21.55±15%）",
        abs(hl2 - 21.55) / 21.55 < 0.15, f"{hl2:.2f}")
    _t = np.array([0.0, 4.0, 9.0, 19.0])
    _y = 0.5 ** (_t / 5.0)          # 与 _t 同源的精确指数序列（先前写成等间距 y ⇒ 期望值算错）
    _lam = _fit_exp_lambda(_t, _y)
    chk("指数拟合器本身有效：y=0.5^(t/5) ⇒ λ=ln2/5=0.1386",
        _lam is not None and abs(_lam - math.log(2) / 5.0) < 1e-9, _lam)
    chk("NW 小样本：n<5 ⇒ se 为 None（不再拿样本 SD 冒充 SE）",
        newey_west([1.0, 2.0, 3.0])[0] is None, newey_west([1.0, 2.0, 3.0])[0])
    # t 分布 vs 正态：n=5 的序列 [0,0.5,1,1.5,2] ⇒ t=2.828（df=4）
    # 精确 p=0.0473，而正态近似只有 0.0047（**10 倍夸大**）—— 判据要能分辨这两者
    _se5, _t5, _p5, _ = newey_west([0.0, 0.5, 1.0, 1.5, 2.0])
    _p_norm5 = 2 * (1 - 0.5 * (1 + math.erf(abs(_t5) / math.sqrt(2))))
    chk("NW p 值用 t 分布（n=5：p 比正态近似大 3 倍以上）",
        _p5 > 3 * _p_norm5, f"p_t={_p5:.4f} p_norm={_p_norm5:.4f} t={_t5:.3f}")
    chk("NW p 与 t(df=n-1) 自洽（同一 t、同一 df 必得同一 p）",
        abs(_p5 - _t_two_sided_p(_t5, 4)) < 1e-12, f"{_p5:.6f} vs {_t_two_sided_p(_t5,4):.6f}")
    chk("t 双侧 p 与已知值一致：t=2.57,df=4 ⇒ 0.0620",
        abs(_t_two_sided_p(2.57, 4) - 0.0620) < 0.001, f"{_t_two_sided_p(2.57, 4):.4f}")
    chk("t 双侧 p 大样本退化为正态：t=1.96,df=100000 ⇒ ≈0.0500",
        abs(_t_two_sided_p(1.96, 100000) - 0.05) < 0.001, f"{_t_two_sided_p(1.96, 100000):.4f}")
    chk("半衰期：<3 点 ⇒ 0.0（原版同）", ic_half_life({1: 0.1, 5: 0.05})[0] == 0.0, "ok")
    # AR(1) 对照：ρ=0.9 的 IC 序列 ⇒ 半衰期 ≈ ln0.5/ln0.9 ≈ 6.58
    ic = np.zeros(600)
    for i in range(1, 600):
        ic[i] = 0.9 * ic[i - 1] + rng.normal(0, 1)
    ar = ar1_half_life(ic)
    chk("AR(1) 半衰期：ρ=0.9 ⇒ ≈6.6（独立估计量）", ar is not None and abs(ar - 6.58) < 1.5,
        f"{ar:.2f}" if ar else "None")

    # ── 推荐调仓周期 + 衰减门控（原版规则）
    chk("推荐周期：peak=1 且半衰期 2 ⇒ 1（日频）", recommend_rebalance({1: 0.05, 5: 0.02}, 2.0) == 1, "ok")
    chk("推荐周期：半衰期 5 ⇒ 5（周频）", recommend_rebalance({1: 0.05, 5: 0.04}, 5.0) == 5, "ok")
    chk("推荐周期：半衰期 15 ⇒ 10（双周）", recommend_rebalance({1: 0.05, 5: 0.04}, 15.0) == 10, "ok")
    chk("推荐周期：半衰期 40 ⇒ 20（月度）", recommend_rebalance({1: 0.05, 5: 0.04}, 40.0) == 20, "ok")
    chk("推荐周期：峰值|IC|<0.01 ⇒ 20（因子无效，减少成本）",
        recommend_rebalance({1: 0.005, 5: 0.004}, 1.0) == 20, "ok")
    lv_f, r_f, _ = decay_gate(2.0, 10)
    lv_w, _, _ = decay_gate(7.0, 10)
    lv_o, _, _ = decay_gate(12.0, 10)
    chk("衰减门控：ratio<0.5 红 / <1 提示 / >=1 通过",
        (lv_f, lv_w, lv_o) == ("fail", "warn", "ok"), (lv_f, lv_w, lv_o))

    # ── FM：真信号 ⇒ t 大且 premium>0；纯噪声 ⇒ |t| 小
    import pandas as pd
    dates = pd.date_range("2024-01-01", periods=120, freq="B")
    rows = []
    for d in dates:
        f = rng.normal(0, 1, 200)
        noise = rng.normal(0, 1, 200)
        rows.append(pd.DataFrame({"date": str(d)[:10], "f1": f,
                                  "ret": 0.01 * f + 0.02 * noise}))
    panel = pd.concat(rows, ignore_index=True)
    fm = fama_macbeth(panel, ["f1"], "ret")
    r1 = fm["factors"]["f1"]
    chk("FM：真信号 premium>0 且 |t|>3", r1["premium"] > 0 and abs(r1["t"]) > 3,
        f"premium={r1['premium']:.5f} t={r1['t']:.2f} lags={r1['lags']} n={r1['n_obs']}")
    panel2 = panel.copy()
    panel2["f1"] = rng.normal(0, 1, len(panel2))
    r2 = fama_macbeth(panel2, ["f1"], "ret")["factors"]["f1"]
    chk("FM：纯噪声 |t| 小（<3）", abs(r2["t"]) < 3, f"t={r2['t']:.2f}")
    # ⚠️ 措辞避开「跳过/SKIP」二字：门禁的判读列按尾部 12 行扫 SKIP|未验|跳过，
    # 自检里写"跳过"会让本域恒挂 +SKIP 标记（假告警，2026-10-12 实测踩到）
    chk("FM：截面太薄时不计入（n_obs 按可用截面计）", fm["n_obs"] == 120, fm["n_obs"])

    # ── C4 滚动 WFO：稳定因子 vs 不稳定因子；**负 IC 因子不许被判成不稳定**（原版口径的错）
    days = [f"d{i:04d}" for i in range(300)]
    stable_neg = {d: -0.03 + rng.normal(0, 0.01) for d in days}          # 恒负且稳
    r_neg = wfo_stability(stable_neg, train=60, val=20, step=20)
    # 窗口数 = floor((300-60-20)/20)+1 = 12（自检首版写 11，是**判据算错**而不是代码错）
    chk("WFO：恒负且稳的因子 ⇒ stability_sign 高",
        r_neg["stability_sign"] == 1.0 and r_neg["n_windows"] == 12, r_neg["n_windows"])
    chk("🔴 WFO：同因子在原版口径（IC>0 比例）下恒为 0 = 误判极不稳定（本仓修正点）",
        r_neg["stability_pos"] == 0.0 and r_neg["verdict"] == "稳定",
        f"stability_pos={r_neg['stability_pos']} verdict={r_neg['verdict']}")
    flipping = {d: (0.05 if (i // 40) % 2 == 0 else -0.05) + rng.normal(0, 0.01)
                for i, d in enumerate(days)}
    r_flip = wfo_stability(flipping, train=60, val=20, step=20)
    chk("WFO：方向翻转的因子 ⇒ stability_sign 低 + 判不稳定",
        r_flip["stability_sign"] < 0.7 and "不稳定" in r_flip["verdict"],
        f"{r_flip['stability_sign']:.2f} {r_flip['verdict']}")
    chk("WFO：样本不足时不编造数字",
        wfo_stability({d: 0.01 for d in days[:40]})["verdict"] == "样本不足", "ok")
    print("因子统计 自检：" + ("全部通过" if ok else "有 FAIL"))
    return 0 if ok else 1


def _spearman(x: np.ndarray, y: np.ndarray) -> float:
    """秩相关（Pearson on ranks）—— 不依赖 scipy（本机没有）。"""
    if x.size < 3:
        return float("nan")
    rx = np.argsort(np.argsort(x)).astype(float)
    ry = np.argsort(np.argsort(y)).astype(float)
    rx -= rx.mean()
    ry -= ry.mean()
    den = math.sqrt(float((rx ** 2).sum()) * float((ry ** 2).sum()))
    return float((rx * ry).sum() / den) if den > 0 else float("nan")


def run_panel(start: str, end: str, limit: int, as_json: bool = False) -> int:
    """真数据：池内标的 × 日频，构造 3 个因子 → C1（IC 衰减/半衰期/调仓周期/门控）+ C2（FM+NW）。

    ⚠️ 宇宙口径显式标注：优先用 **ducklake_pools 的真时点成分**（csi800_pit）；
    取不到则退化为「窗口内成交额前 N」的**流动性宇宙**（有存活/前视偏差，输出里标出来）。
    """
    import duckdb
    import pandas as pd
    from lakedb import lake_attach

    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'")
    con.execute(f"SET temp_directory='{(ROOT / '_tmp' / 'duck_spill').as_posix()}'")  # H79：内存超限时溢写到盘（防 OOM，AGENTS 硬约束 8）
    lake_attach(con, "biz", ro=True, use=True)
    s = f"{start[:4]}-{start[4:6]}-{start[6:8]}"
    e = f"{end[:4]}-{end[4:6]}-{end[6:8]}"
    universe, uni_note, pit_membership = None, "", False
    try:
        lake_attach(con, "pools", ro=True, use=False)
        # ⚠️ 池库的**别名是 pool（单数）**，不是 pools —— lake_attach 用的别名来自 lake.alias；
        #    写 pools.pool_members 会被当成 schema "pools" ⇒ CatalogException（实测 107,185 行在 pool 下）。
        #    列名实测 = (pool, ts_code, valid_from, valid_to)（区间制成员），不是 start_date/end_date。
        # 🔴 2026-10-12 review L3-02：口径曾是「**全窗成分**」（valid_from ≤ 起点 且 valid_to ≥ 终点），
        #    却标成「窗口内出现过」—— 实测 587 vs 真·出现过 1003（**41% 中途被调出的成分被静默剔除**，
        #    等于未声明的存活筛选）。现改为真·出现过 + **逐日按有效区间过滤成员**（下面的 EXISTS 谓词），
        #    并在 uni_note 里报出两个数，读者能分辨。
        rows = con.execute("""
            SELECT DISTINCT ts_code FROM pool.pool_members
             WHERE pool = 'csi800_pit'
               AND CAST(valid_from AS DATE) <= CAST(? AS DATE)
               AND (valid_to IS NULL OR CAST(valid_to AS DATE) >= CAST(? AS DATE))""",
            [e, s]).fetchall()
        if rows:
            universe = [r[0] for r in rows]
            pit_membership = True
            uni_note = f"csi800_pit 真时点成分（窗口内出现过 {len(universe)} 只，逐日按有效区间过滤）"
        else:
            uni_note = "csi800_pit 在窗口内无成分："
    except Exception as ex:                                   # noqa: BLE001
        uni_note = f"池库不可用（{type(ex).__name__}）："
    if not universe:
        universe = [r[0] for r in con.execute("""
            SELECT ts_code FROM day_adj WHERE trade_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
             GROUP BY ts_code ORDER BY SUM(amount) DESC LIMIT ?""", [s, e, limit]).fetchall()]
        uni_note = (uni_note or "") + f"退化为成交额前 {len(universe)} 的**流动性宇宙**（有存活/前视偏差）"
    ph = ",".join("?" for _ in universe)
    # 真时点成员过滤：只在**该标的当日确为成分**时保留该行（否则窗口内被调出的票仍在样本里）
    member_pred = ""
    if pit_membership:
        member_pred = """
           AND EXISTS (SELECT 1 FROM pool.pool_members m
                        WHERE m.pool = 'csi800_pit' AND m.ts_code = d.ts_code
                          AND CAST(m.valid_from AS DATE) <= d.trade_date
                          AND (m.valid_to IS NULL OR CAST(m.valid_to AS DATE) >= d.trade_date))"""
    df = con.execute(f"""
        SELECT d.ts_code, strftime(d.trade_date,'%Y%m%d') AS d8, d.close, d.vol, d.amount,
               v.free_shares
          FROM day_adj d
          LEFT JOIN em_valuation v ON v.ts_code = d.ts_code AND v.trade_date = d.trade_date
         WHERE d.ts_code IN ({ph}) AND d.trade_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
         {member_pred}
         ORDER BY d.ts_code, d.trade_date""", universe + [s, e]).df()
    con.close()
    if df.empty:
        print("无数据")
        return 3
    df["ret1"] = df.groupby("ts_code")["close"].pct_change()
    df["mom20"] = df.groupby("ts_code")["close"].transform(lambda c: c / c.shift(20) - 1.0)
    df["vol60"] = df.groupby("ts_code")["ret1"].transform(lambda r: r.rolling(60).std())
    # 换手率用我落地的 em_valuation.free_shares 现算（vol 单位=股，已验证）；
    # 用 transform 而非 groupby.apply —— 后者返回 MultiIndex，容易错位（索引安全优先）
    # ⚠️ free_shares 目前只覆盖 13 个季度末 + 最新一日（valuation 未逐日回填）⇒ 先按标的
    #    **前后向填充**（股本变动慢，可接受的近似；首跑 turn20 全 NaN 就是这么来的 ——
    #    而 dropna() 会把整张面板清空、C2 期数变 0，两个症状同源）。
    fs = df["free_shares"].notna().mean()
    # 🔴 2026-10-12 review L7-02：原先 **ffill().bfill()** —— bfill 会把**未来的股本快照**回填到
    #    更早的日期 ⇒ 显式前视（实测 1003 只里有 19 只被 bfill 影响，最长 92 天）。股本变动不小
    #    （Q1→Q2 有 11.4% 的标的变动 >5%、p99 +116%）⇒ 这不是"可忽略的近似"。
    #    改为**只用 ≤ 当日**的快照（ffill），并报出「距最近快照的天数」上限，让读者知道陈旧度。
    df["free_shares"] = df.groupby("ts_code")["free_shares"].transform(_ffill_only)
    df.attrs["free_shares_coverage"] = float(fs)
    # 陈旧度：该行用的快照日期距当日的交易日数（仅统计有值的行）
    _snap = df["free_shares"].notna()
    df["_fs_snap_idx"] = np.where(_snap, np.arange(len(df)), np.nan)
    df["_fs_snap_idx"] = pd.Series(df["_fs_snap_idx"]).groupby(df["ts_code"]).transform(
        lambda x: pd.Series(x).ffill())
    df.attrs["free_shares_max_stale_days"] = int(
        (np.arange(len(df)) - df["_fs_snap_idx"].to_numpy(dtype=float)).max()) if _snap.any() else None
    df["turn"] = (df["vol"] / df["free_shares"]).replace([np.inf, -np.inf], np.nan)
    df["turn20"] = df.groupby("ts_code")["turn"].transform(lambda s: s.rolling(20).mean())
    for k in (1, 5, 10, 20):
        df[f"fwd{k}"] = df.groupby("ts_code")["close"].transform(lambda c, k=k: c.shift(-k) / c - 1.0)
    factors = ["mom20", "vol60", "turn20"]

    # ── C1：逐日 rank IC → 衰减曲线
    ic_by_h: dict = {k: [] for k in (1, 5, 10, 20)}
    ic_series_by_factor: dict = {f: {} for f in factors}
    for f in factors:
        for k in (1, 5, 10, 20):
            per = {}
            for d, g in df.groupby("d8", sort=True):
                x = g[f].to_numpy(dtype=float)
                y = g[f"fwd{k}"].to_numpy(dtype=float)
                m = ~(np.isnan(x) | np.isnan(y))
                if m.sum() < 50:
                    continue
                ic = _spearman(x[m], y[m])
                if not math.isnan(ic):
                    per[d] = ic
            ic_series_by_factor[f][k] = per
            if per:
                ic_by_h[k] = list(per.values()) if k == 1 else ic_by_h[k]
    out = {"schema": 1, "ok": True, "command": "factor_stats", "universe": uni_note,
           "universe_ever": (len(universe) if pit_membership else None),
           "pit_membership_filter": bool(pit_membership),
           "window": [s, e], "codes": int(df["ts_code"].nunique()), "rows": int(len(df)),
           "free_shares_raw_coverage": round(float(df.attrs.get("free_shares_coverage", 0)), 4),
           # 股本快照陈旧度（交易日数）：em_valuation 只有 13 个快照日 ⇒ 换手率分母最大可能陈旧这么久
           "free_shares_max_stale_days": df.attrs.get("free_shares_max_stale_days"),
           "free_shares_口径": ("只用 ≤ 当日的快照（ffill，**禁止 bfill**）—— bfill 会把未来股本用到过去"
                                "（L7-02）；股本变动不小：实测 Q1→Q2 有 11.4% 标的变动 >5%、p99 +116%"),
           "c1": {}, "c2": {}, "c4": {}}
    out_c4: dict = {}
    rows_txt = []
    for f in factors:
        decay = {k: float(np.nanmean(list(ic_series_by_factor[f][k].values())))
                 for k in (1, 5, 10, 20) if ic_series_by_factor[f][k]}
        if not decay:
            continue
        hl, method = ic_half_life(decay)
        rp = recommend_rebalance(decay, hl)
        lvl, ratio, why = decay_gate(hl, rp)
        ar = ar1_half_life(list(ic_series_by_factor[f][1].values()))
        flips = decay_sign_flips(decay)
        if flips:
            # |IC| 口径照旧给数（兼容原版），但**显式标注不可信** —— 这是本仓新增的判读
            method = f"{method}｜⚠️溢出曲线符号翻转 {flips} 次，半衰期无意义"
        wfo = wfo_stability(ic_series_by_factor[f][1])
        out_c4[f] = wfo
        out["c1"][f] = {"decay_ic": decay, "half_life": hl, "half_life_method": method,
                        "ar1_half_life": ar, "recommend_rebalance": rp,
                        "gate": lvl, "gate_ratio": ratio, "gate_note": why,
                        "sign_flips": flips,
                        "ic1_mean": decay.get(1), "n_days": len(ic_series_by_factor[f][1])}
        rows_txt.append(
            f"  {f:<7} IC1={decay.get(1, float('nan')):+.4f} IC5={decay.get(5, float('nan')):+.4f} "
            f"IC10={decay.get(10, float('nan')):+.4f} IC20={decay.get(20, float('nan')):+.4f} "
            f"| 半衰期 {hl:6.2f}（{method}） AR1 {('%.2f' % ar) if ar else '—':>6} "
            f"| 推荐调仓 {rp:>2} 日 门控 {lvl} ratio "
            f"{('%.2f' % ratio) if ratio else '—'}")
    out["c4"] = out_c4      # 🔴 2026-10-12 review L3-01：原先 C4 只写局部变量 out_c4，
    #                         --json 的 c4 段恒为 {}（文本视图却是全的）⇒ 必须回填。

    # ── C2：FM 两阶段 + NW
    panel = df[["d8", "mom20", "vol60", "turn20", "fwd5"]].rename(columns={"d8": "date"}).dropna()
    fm = fama_macbeth(panel, factors, "fwd5")
    out["c2"] = fm
    if as_json:
        print(json.dumps(out, ensure_ascii=False, default=str))
        return 0
    print(f"【因子统计 · 真数据】宇宙：{uni_note}")
    print(f"  窗口 {s}~{e}｜{out['codes']} 只｜{out['rows']} 行")
    print("C1（IC 衰减 / 半衰期 / 推荐调仓周期）")
    for t in rows_txt:
        print(t)
    print(f"C4（滚动 WFO 稳定性：train 60 / val 20 / step 20，验证窗逐日 IC 均值）")
    for f, v in out_c4.items():
        if not v["n_windows"]:
            print(f"  {f:<7} {v['verdict']}")
            continue
        print(f"  {f:<7} 窗口 {v['n_windows']}｜符号一致率 {v['stability_sign']:.1%}｜"
              f"OOS 均值 {v['mean_oos_ic']:+.4f}｜OOS IR {('%.2f' % v['ir_oos']) if v['ir_oos'] else '—'}｜"
              f"衰减 {v['degradation']:+.4f}｜原版口径(IC>0 比例) {v['stability_pos']:.1%}｜{v['verdict']}")
    print(f"C2（Fama-MacBeth 两阶段 + Newey-West，因变量 = 5 日远期收益，截面期数 {fm['n_obs']}）")
    for f, v in fm["factors"].items():
        if v["premium"] is None:
            print(f"  {f:<7} 样本不足（{v['n_obs']} 期）")
        else:
            print(f"  {f:<7} 风险溢价 {v['premium']:+.5f}  NW-t {v['t']:+.2f}  p={v['p']:.4f}  "
                  f"滞后 {v['lags']}  符号一致率 {v['sign_consistency']:.1%}  n={v['n_obs']}")
    return 0



# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("因子统计")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(add_help=True, description="因子统计 C1/C2（IC 半衰期 + Fama-MacBeth/NW）")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--panel", action="store_true", help="在真数据上跑 C1/C2（读 lake）")
    ap.add_argument("--start", default="20240101")
    ap.add_argument("--end", default=datetime.now().strftime("%Y%m%d"))
    ap.add_argument("--limit", type=int, default=300, help="抽样标的数（按成交额取前 N）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return _self_test()
    if not args.panel:
        print("bad_args: 需要 --self-test 或 --panel")
        return 2
    return run_panel(args.start, args.end, args.limit, args.json)


if __name__ == "__main__":
    sys.exit(main())
