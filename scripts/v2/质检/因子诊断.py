# -*- coding: utf-8 -*-
r"""因子诊断（C3 regime 分层 + C5 分组缩尾）—— 只做**条件诊断**，不做择时。

## 来源与边界（2026-10-12）

移植自 CHESHI：C3 = `analysis/market_breadth.py`（广度指标 + `breadth_state` 分档），
C5 = `cpp/src/ic_kernels.cpp:267`（镜像 pandas quantile 线性插值的 winsorize）。
本仓此前：grep `winsor|去极值` 于 md_tools/src = **0 命中**；regime 分层在 alpha/bench 层零重叠。
与 C1/C2 同样先落 **Python 正本**（`scripts\md_tools\src\alpha.rs` 上有未提交改动，不动它）。

🔴 **只诊断不择时**（调研明确要求）：产出是"因子在不同市场状态下表现是否不同"的**条件统计**，
以及"该不该按状态分组看"的判断；**不产出**任何"状态转好就加仓"的开关。理由是众数结论：
按状态择时的样本量太小、状态定义本身有前视风险。

## 原版核对：两处差异

1. 原版叫 McClellan 但用的是 **SMA**（`AVG(...) OVER (ROWS BETWEEN n-1 PRECEDING ...)`），
   而标准 McClellan 用 **EMA**（19/39）。本仓**两种都算**（`mc_osc_sma` / `mc_osc_ema`）并标注差异 ——
   择时者常用 EMA 版，混用会让"信号线交叉"的时点整体偏移。
2. 原版 `_classify_state` 只用了 `breadth_ratio` 与 `nh_nl_ratio` 两个量（阈值 65/2.0/55/45），
   而它同时采集了 `pct_above_ma20/50/200` 却不参与分档 ⇒ 本仓保留原阈值（口径兼容），
   但把三个均线占比一并输出，便于换口径时对拍。

## PIT（无前视）硬要求

广度指标只用 **≤ 当日** 的数据算；IC 用 **t → t+k** 的远期收益 ⇒ 状态标签与 IC 天然分离。
**广度/状态类**实现全部走窗口函数（`ROWS ... PRECEDING`），不使用 `LEAD`。
⚠️ 措辞订正（2026-10-12 review L-01）：远期收益列**当然**要用 `shift(-k)`（IC 的定义就是
corr(因子_t, 收益_{t→t+k})，见本文件 `_panel` 里的 `fwd{k}`）—— 该用法正确且**不构成前视**，
因为本模块只产统计、不产交易决策；原句"不使用任何 shift(-1)"是绝对化措辞，容易让人
以为整份文件没有远期收益。判据应是「**信号/状态**不使用未来信息」。

跑法::

    %PY% scripts\v2\质检\因子诊断.py --self-test
    %PY% scripts\v2\质检\因子诊断.py --panel --start 20240101 --end 20261009
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime

import numpy as np

sys.path.insert(0, r"E:\A-data\scripts\v2")
sys.path.insert(0, r"E:\A-data\scripts\v2\质检")
from 路径 import ROOT  # noqa: E402  三层根唯一来源（H79 溢写目录派生，不写盘符字面量）

from 因子统计 import _spearman, newey_west          # noqa: E402  （同一 oracle 的统计量，单一来源）
from 宽度 import ljust as _wljust, rjust as _wrjust  # noqa: E402  中文列按显示宽度补位（DEF-20261110-78）


# ══════════════════════════════════════════════════════════════════
# C5：分组缩尾（镜像 pandas quantile 线性插值）
# ══════════════════════════════════════════════════════════════════

def _sma_avail(x, span: int):
    """移动平均：**前置不足处用已观测部分的均值**（docstring 口径，2026-10-12 review L4-02 落实）。

    span 之前：cumsum[0..i] / (i+1)；span 之后：cumsum 差分 / span（与 np.convolve 逐位相同）。
    """
    c = np.cumsum(x)
    n = np.arange(1, x.size + 1)
    tail = np.concatenate(([0.0], c[:-span])) if x.size > span else np.zeros(x.size)
    num = np.where(n >= span, c - tail, c)
    return num / np.minimum(n, span)


def winsorize(a, ql: float = 0.01, qh: float = 0.99):
    """极值缩尾：超出 [q_low, q_high] 分位的值截到分位点。

    分位口径 = **pandas `Series.quantile`（线性插值）**，与 `np.quantile(..., method='linear')` 一致 ——
    这是全仓对拍的前提（CHESHI 的 C++ 内核也是显式镜像 pandas）。NaN 原样保留（不参与分位）。
    """
    x = np.asarray(a, dtype=float)
    ok = ~np.isnan(x)
    # 🔴 2026-10-12 review L4-03：原先 ok.sum() < 3 直接原样返回 ⇒ n=2 时**偏离**本函数声明的
    #    「镜像 pandas quantile」（实测 mine [1,2] vs pandas [1.01,1.99]）。numpy 的 linear 插值在
    #    n=1/2 与 pandas 完全一致，故只在**全 NaN** 时短路，其余交给 quantile。
    if ok.sum() == 0:
        return x.copy()
    lo, hi = np.quantile(x[ok], ql), np.quantile(x[ok], qh)
    out = x.copy()
    out[ok] = np.clip(x[ok], lo, hi)
    return out


def winsorize_by_group(values, groups, ql: float = 0.01, qh: float = 0.99):
    """**分组**缩尾（如按行业/市值档）：每组独立取分位。

    为什么必须分组：全样本缩尾会把"某个行业整体就高"的合法横截面差异当成极值抹掉；
    反之分组缩尾若**跨组泄漏**（用全局分位），则等于没分。自检里两条都验。
    """
    v = np.asarray(values, dtype=float)
    g = np.asarray(groups)
    if v.shape != g.shape:
        raise ValueError(f"values/groups 形状不一致：{v.shape} vs {g.shape}")
    out = np.full_like(v, np.nan)
    for key in np.unique(g):
        m = (g == key)
        out[m] = winsorize(v[m], ql, qh)
    return out


# ══════════════════════════════════════════════════════════════════
# C3：市场广度（PIT）与 regime 分档
# ══════════════════════════════════════════════════════════════════

def classify_state(breadth_ratio: float, nh_nl_ratio: float) -> str:
    """原版分档口径（阈值 65 / 2.0 / 55 / 45），逐字保留以便对拍。"""
    if breadth_ratio > 65 and nh_nl_ratio > 2.0:
        return "strong"
    if breadth_ratio >= 55:
        return "healthy"
    if breadth_ratio >= 45:
        return "weak"
    return "dangerous"


def _ema(x: np.ndarray, span: int) -> np.ndarray:
    """EMA（alpha=2/(span+1)），首值用第一个观测初始化。"""
    a = 2.0 / (span + 1.0)
    out = np.empty_like(x, dtype=float)
    prev = x[0] if x.size else 0.0
    for i, v in enumerate(x):
        prev = v if i == 0 else a * v + (1 - a) * prev
        out[i] = prev
    return out


def market_breadth(con, start: str, end: str) -> list:
    """逐日市场广度（PIT）：涨跌家数/20 日新高新低/均线占比/McClellan（SMA 与 EMA 两版）。

    全部用窗口函数在 SQL 里算（day_adj 是后复权价，**涨跌判定用后复权收益率**，
    与策略层信号口径一致；不用原始价是为了避开除权日的假跌）。
    """
    s = f"{start[:4]}-{start[4:6]}-{start[6:8]}"
    e = f"{end[:4]}-{end[4:6]}-{end[6:8]}"
    q = """
    WITH r AS (
      SELECT ts_code, trade_date, close,
             close / lag(close) OVER (PARTITION BY ts_code ORDER BY trade_date) - 1 AS ret,
             max(close) OVER (PARTITION BY ts_code ORDER BY trade_date
                              ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS hi20,
             min(close) OVER (PARTITION BY ts_code ORDER BY trade_date
                              ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS lo20,
             avg(close) OVER (PARTITION BY ts_code ORDER BY trade_date
                              ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma20,
             avg(close) OVER (PARTITION BY ts_code ORDER BY trade_date
                              ROWS BETWEEN 49 PRECEDING AND CURRENT ROW) AS ma50,
             avg(close) OVER (PARTITION BY ts_code ORDER BY trade_date
                              ROWS BETWEEN 199 PRECEDING AND CURRENT ROW) AS ma200
        FROM day_adj
       WHERE trade_date BETWEEN CAST(? AS DATE) - INTERVAL 400 DAY AND CAST(? AS DATE)
    )
    SELECT strftime(trade_date,'%Y%m%d') AS d8,
           count(*) FILTER (WHERE ret > 0)  AS adv,
           count(*) FILTER (WHERE ret < 0)  AS dec,
           count(*) FILTER (WHERE ret = 0)  AS unch,
           count(*) FILTER (WHERE close >= hi20) AS nh,
           count(*) FILTER (WHERE close <= lo20) AS nl,
           avg(CASE WHEN close > ma20  THEN 1.0 ELSE 0 END) AS p20,
           avg(CASE WHEN close > ma50  THEN 1.0 ELSE 0 END) AS p50,
           avg(CASE WHEN close > ma200 THEN 1.0 ELSE 0 END) AS p200
      FROM r WHERE trade_date >= CAST(? AS DATE)
     GROUP BY 1 ORDER BY 1"""
    rows = con.execute(q, [s, e, s]).fetchall()
    out, diff_hist = [], []
    for d8, adv, dec, unch, nh, nl, p20, p50, p200 in rows:
        adv, dec = int(adv), int(dec)
        ratio = (adv / (adv + dec) * 100.0) if (adv + dec) else 0.0
        nh_nl = (nh / nl) if nl else (float(nh) if nh else 1.0)     # nl=0 时按原版语义给有限值
        diff_hist.append(adv - dec)
        out.append({"d8": d8, "adv": adv, "dec": dec, "unch": int(unch),
                    "breadth_ratio": ratio, "nh": int(nh), "nl": int(nl), "nh_nl_ratio": nh_nl,
                    "pct_above_ma20": float(p20 or 0), "pct_above_ma50": float(p50 or 0),
                    "pct_above_ma200": float(p200 or 0),
                    "state": classify_state(ratio, nh_nl)})
    dif = np.array(diff_hist, dtype=float)
    if dif.size:
        # 🔴 2026-10-12 review L4-02：原先直接 convolve/span —— 分子只累加**可得**观测、
        #    分母恒 19/39 ⇒ 前 18/38 行的值被系统性夸大（实测起点=库起点时 i=17 得 +179.8，
        #    而「可得观测均值」是 +0.0）。原 docstring 说「前置不足处用可得部分」，代码里却是个空循环。
        #    现按 docstring 实现：前 span-1 行用**已观测部分的均值**；span 之后与卷积逐位相同。
        sma19 = _sma_avail(dif, 19)
        sma39 = _sma_avail(dif, 39)
        ema19, ema39 = _ema(dif, 19), _ema(dif, 39)
        for i, rec in enumerate(out):
            rec["mc_osc_sma"] = float(sma19[i] - sma39[i])
            rec["mc_osc_ema"] = float(ema19[i] - ema39[i])
    return out


def conditional_ic(ic_by_day: dict, regime_by_day: dict, *, min_days: int = 20) -> dict:
    """把逐日 IC 按 regime 分组：每组均值/NW-t/占比；并给**状态依赖度**判断。

    `regime_dependence`：各组均值极差 / 全体 IC 的标准差 —— 越大说明"分状态看"越有必要；
    若各组 IC **符号不一致** ⇒ 标 `sign_flip=True`（此时"全样本平均 IC"会掩盖结构）。
    """
    common = sorted(set(ic_by_day) & set(regime_by_day))
    if not common:
        return {"n_days": 0, "groups": {}, "regime_dependence": None, "sign_flip": None}
    all_ic = np.array([ic_by_day[d] for d in common], dtype=float)
    groups: dict = {}
    for st in sorted({regime_by_day[d] for d in common}):
        vals = np.array([ic_by_day[d] for d in common if regime_by_day[d] == st], dtype=float)
        if vals.size < min_days:
            groups[st] = {"n_days": int(vals.size), "mean_ic": None, "t": None, "note": "样本不足"}
            continue
        se, t, p, lags = newey_west(vals)
        groups[st] = {"n_days": int(vals.size), "mean_ic": float(vals.mean()),
                      "t": float(t), "p": float(p), "lags": lags,
                      "share": float(vals.size / all_ic.size)}
    means = [v["mean_ic"] for v in groups.values() if v.get("mean_ic") is not None]
    sd = float(all_ic.std(ddof=1)) if all_ic.size > 1 else 0.0
    rng = (max(means) - min(means)) if len(means) > 1 else 0.0
    signs = {math.copysign(1, m) for m in means if abs(m) > 1e-12}
    return {"n_days": int(all_ic.size), "groups": groups,
            "mean_ic_all": float(all_ic.mean()),
            "regime_dependence": (rng / sd) if sd > 0 else None,
            "sign_flip": (len(signs) > 1) if signs else None,
            "range": rng}

# ══════════════════════════════════════════════════════════════════
# 自检（已知答案 + 正反例；不连库）
# ══════════════════════════════════════════════════════════════════

def _self_test() -> int:
    ok = True

    def chk(name, cond, extra=""):
        nonlocal ok
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + str(extra)))
        ok = ok and cond

    print("因子诊断 自检：")
    rng = np.random.default_rng(20261012)

    # ── C5 ①：与 pandas quantile **逐值一致**（C++ 内核镜像的就是它）
    import pandas as pd
    x = np.concatenate([rng.normal(0, 1, 500), [50.0, -50.0]])
    mine = winsorize(x, 0.01, 0.99)
    s = pd.Series(x)
    ref = s.clip(lower=s.quantile(0.01), upper=s.quantile(0.99)).to_numpy()
    chk("缩尾：与 pandas quantile(clip) 逐值一致（镜像口径）",
        np.allclose(mine, ref, atol=1e-12), f"最大差 {np.abs(mine-ref).max():.2e}")
    # 不变量要写成"落在两个分位之间的值一个都不许动"——
    # 首版断言"下标 100..400 不动"不成立：正态样本的超阈值点本来就散布在任意位置
    lo_, hi_ = np.quantile(x, 0.01), np.quantile(x, 0.99)
    mid_ok = (x > lo_) & (x < hi_)
    chk("缩尾：两个分位之间的值一个都不动（只截两端）",
        int((x != mine).sum()) >= 1 and bool(np.all(mine[mid_ok] == x[mid_ok])), "ok")
    y = np.array([1.0, np.nan, 3.0, 4.0, 100.0])
    chk("缩尾：NaN 原样保留", np.isnan(winsorize(y)[1]), "ok")

    # ── C5 ②：分组缩尾**不许跨组泄漏**
    g1 = rng.normal(0, 1, 200)          # 低水平组
    g2 = rng.normal(10, 1, 200)         # 高水平组
    vals = np.concatenate([g1, g2])
    grp = np.array(["A"] * 200 + ["B"] * 200)
    glob = winsorize(vals)
    byg = winsorize_by_group(vals, grp)
    # 🔴 判别性构造的关键：高组必须**小于全样本的 1%**（20/5020 = 0.4%）且水平远高。
    # 此时全样本 99% 分位落在低组尾部(≈2.3) ⇒ 全局缩尾把**整个高组压到 2.3**；
    # 分组缩尾保住 5.0。自检前两版都错了：200:200 等量（分位被高组主导）、400:40 = 9%
    # （>1%，99% 分位落进高组内部）⇒ 两种做法都看不出差别 —— **判据不判别 = 白写**。
    gA = rng.normal(0, 1, 5000)
    gB = rng.normal(5, 0.5, 20)
    vals = np.concatenate([gA, gB])
    grp = np.array(["A"] * 5000 + ["B"] * 20)
    glob = winsorize(vals)
    byg = winsorize_by_group(vals, grp)
    chk("分组缩尾：占比 <1% 的高组必须保住组内水平（全局缩尾会整组压平）",
        abs(np.nanmean(byg[5000:]) - 5.0) < 0.3 and np.nanmean(glob[5000:]) < 3.0,
        f"分组后高组均值 {np.nanmean(byg[5000:]):.3f}（应≈5） / 全局 {np.nanmean(glob[5000:]):.3f}（应≈2.3）")
    try:
        winsorize_by_group(np.array([1.0, 2.0]), np.array(["A"]))
        chk("分组缩尾：形状不一致 ⇒ 报错", False, "没报错")
    except ValueError:
        chk("分组缩尾：形状不一致 ⇒ 报错", True)

    # ── C3 ①：状态分档逐字对齐原版阈值（65/2.0/55/45）
    chk("分档：原版阈值（strong/healthy/weak/dangerous）",
        (classify_state(70, 3.0), classify_state(60, 1.0), classify_state(50, 1.0),
         classify_state(40, 1.0), classify_state(70, 1.5)) ==
        ("strong", "healthy", "weak", "dangerous", "healthy"),
        (classify_state(70, 3.0), classify_state(60, 1.0), classify_state(50, 1.0),
         classify_state(40, 1.0), classify_state(70, 1.5)))
    chk("EMA：常数序列 ⇒ 常数输出", np.allclose(_ema(np.full(30, 5.0), 19), 5.0), "ok")

    # ── C3 ②：条件诊断必须能**检出**状态依赖，且**不误报**无依赖
    days = [f"d{i:04d}" for i in range(400)]
    states = {d: ("dangerous" if i % 2 == 0 else "strong") for i, d in enumerate(days)}
    dep_ic = {d: (0.05 if states[d] == "dangerous" else -0.05) + rng.normal(0, 0.05)
              for d in days}
    r1 = conditional_ic(dep_ic, states)
    chk("条件诊断：状态依赖被检出（符号翻转 + 依赖度大）",
        r1["sign_flip"] is True and r1["regime_dependence"] > 0.5,
        f"dependence={r1['regime_dependence']:.2f} flip={r1['sign_flip']}")
    flat_ic = {d: rng.normal(0.02, 0.05) for d in days}
    r2 = conditional_ic(flat_ic, states)
    chk("条件诊断：无依赖时不误报（依赖度小、无符号翻转）",
        r2["sign_flip"] is False and r2["regime_dependence"] < 0.35,
        f"dependence={r2['regime_dependence']:.2f} flip={r2['sign_flip']}")
    # 「样本不足」夹具：必须把**有 IC 的日子**改名 —— 给无 IC 的日子造新状态的话，
    # 该状态不在交集里、组根本不出现（首版如此，KeyError 被自检当场抓住）
    rare_states = dict(states)
    for _d in days[:5]:
        rare_states[_d] = "rare"
    thin = conditional_ic(dep_ic, rare_states)
    chk("条件诊断：样本不足的组给「样本不足」而不是编造数字",
        thin["groups"]["rare"]["mean_ic"] is None and
        thin["groups"]["rare"]["note"] == "样本不足", thin["groups"].get("rare"))

    # ── PIT 守门：广度 SQL 不许出现前视算子
    src = market_breadth.__doc__ or ""
    import inspect
    body = inspect.getsource(market_breadth)
    chk("PIT：广度 SQL 无 LEAD/前视算子（只用 ROWS ... PRECEDING）",
        "LEAD" not in body.upper() and "PRECEDING" in body,
        "ok")
    print("因子诊断 自检：" + ("全部通过" if ok else "有 FAIL"))
    return 0 if ok else 1


# ══════════════════════════════════════════════════════════════════
# 真数据：广度状态 × 因子 IC 条件诊断（csi800_pit 真时点）
# ══════════════════════════════════════════════════════════════════

def run_panel(start: str, end: str, as_json: bool = False) -> int:
    import duckdb
    from lakedb import lake_attach

    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'")
    con.execute(f"SET temp_directory='{(ROOT / '_tmp' / 'duck_spill').as_posix()}'")  # H79：内存超限时溢写到盘（防 OOM，AGENTS 硬约束 8）
    lake_attach(con, "biz", ro=True, use=True)
    s = f"{start[:4]}-{start[4:6]}-{start[6:8]}"
    e = f"{end[:4]}-{end[4:6]}-{end[6:8]}"
    # 宇宙：csi800_pit 真时点（别名 pool 单数；valid_to IS NULL = 仍在池）
    # 🔴 2026-10-12 review L4-01：口径曾是「**终点仍在池**」（valid_from ≤ 起点 且 valid_to ≥ 终点）
    #    却标注为「真时点」—— 与 因子统计.py 的 L3-02 同一缺陷类，实测 587 只 vs 真·出现过 **1003** 只
    #    （排除 41.5%，且被排的正是期间被调出的成分）。现改为「出现过」+ 逐日 EXISTS 过滤成员。
    uni = None
    pit_membership = False
    try:
        lake_attach(con, "pools", ro=True, use=False)
        uni = [r[0] for r in con.execute("""
            SELECT DISTINCT ts_code FROM pool.pool_members
             WHERE pool='csi800_pit' AND CAST(valid_from AS DATE) <= CAST(? AS DATE)
               AND (valid_to IS NULL OR CAST(valid_to AS DATE) >= CAST(? AS DATE))""",
            [e, s]).fetchall()]
        pit_membership = bool(uni)
    except Exception:                                     # noqa: BLE001
        uni = None
    note = f"csi800_pit 真时点（窗口内出现过 {len(uni)} 只，逐日按有效区间过滤）" if pit_membership else "csi800_pit 真时点"
    if not uni:
        uni = [r[0] for r in con.execute("""
            SELECT ts_code FROM day_adj WHERE trade_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
             GROUP BY ts_code ORDER BY SUM(amount) DESC LIMIT 300""", [s, e]).fetchall()]
        note = "成交额前 300（流动性宇宙，有存活/前视偏差）"
    ph = ",".join("?" for _ in uni)
    member_pred = ""
    if pit_membership:                                    # 逐日成分过滤（否则窗口内被调出的票仍在样本里）
        member_pred = """
           AND EXISTS (SELECT 1 FROM pool.pool_members m
                        WHERE m.pool = 'csi800_pit' AND m.ts_code = d.ts_code
                          AND CAST(m.valid_from AS DATE) <= d.trade_date
                          AND (m.valid_to IS NULL OR CAST(m.valid_to AS DATE) >= d.trade_date))"""
    df = con.execute(f"""
        SELECT d.ts_code, strftime(d.trade_date,'%Y%m%d') AS d8, d.close
          FROM day_adj d
         WHERE d.ts_code IN ({ph}) AND d.trade_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
         {member_pred}
         ORDER BY d.ts_code, d.trade_date""", uni + [s, e]).df()
    breadth = market_breadth(con, start, end)
    con.close()
    df["mom20"] = df.groupby("ts_code")["close"].transform(lambda c: c / c.shift(20) - 1.0)
    df["ret1"] = df.groupby("ts_code")["close"].pct_change()
    df["vol60"] = df.groupby("ts_code")["ret1"].transform(lambda r: r.rolling(60).std())
    for k in (1, 5):
        df[f"fwd{k}"] = df.groupby("ts_code")["close"].transform(lambda c, k=k: c.shift(-k) / c - 1.0)
    state_by_day = {b["d8"]: b["state"] for b in breadth}
    out = {"schema": 1, "ok": True, "command": "factor_diag", "universe": note,
           "window": [s, e], "codes": int(df["ts_code"].nunique()), "days": len(breadth),
           "breadth_tail": breadth[-1] if breadth else None, "factors": {}}
    for f in ("mom20", "vol60"):
        for k in (1, 5):
            ic = {}
            for d8, g in df.groupby("d8", sort=True):
                x = g[f].to_numpy(dtype=float)
                y = g[f"fwd{k}"].to_numpy(dtype=float)
                m = ~(np.isnan(x) | np.isnan(y))
                if m.sum() < 50:
                    continue
                v = _spearman(x[m], y[m])
                if not math.isnan(v):
                    ic[d8] = v
            res = conditional_ic(ic, state_by_day)
            out["factors"][f"{f}_h{k}"] = res
    if as_json:
        print(json.dumps(out, ensure_ascii=False, default=str))
        return 0
    print(f"【因子诊断 · regime 分层】宇宙：{note}｜{out['codes']} 只｜广度 {out['days']} 天")
    bt = out["breadth_tail"]
    if bt:
        print(f"  最新广度 {bt['d8']}：涨/跌 {bt['adv']}/{bt['dec']}  breadth_ratio "
              f"{bt['breadth_ratio']:.1f}  新高/新低 {bt['nh']}/{bt['nl']}  "
              f"MA20/50/200 上方占比 {bt['pct_above_ma20']:.0%}/{bt['pct_above_ma50']:.0%}/"
              f"{bt['pct_above_ma200']:.0%}  状态 {bt['state']}")
    print(f"  {_wljust('因子(持有)', 12)}{_wrjust('全样本IC', 10)}"
          f"{_wrjust('依赖度', 8)}{_wrjust('符号翻转', 9)}   分状态 IC（NW-t，天数）")
    for key, v in out["factors"].items():
        parts = []
        for st, gv in v["groups"].items():
            if gv.get("mean_ic") is None:
                parts.append(f"{st}=样本不足({gv['n_days']})")
            else:
                parts.append(f"{st}={gv['mean_ic']:+.4f}(t{gv['t']:+.1f},n{gv['n_days']})")
        mean_all = v["mean_ic_all"] or 0
        dep = v["regime_dependence"] or 0
        print(f"  {_wljust(key, 12)}{_wrjust(f'{mean_all:.4f}', 10)}"
              f"{_wrjust(f'{dep:.2f}', 8)}{_wrjust(str(v['sign_flip']), 9)}   " + " ".join(parts))
    return 0


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("因子诊断")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(add_help=True, description="因子诊断 C3/C5（regime 分层 + 分组缩尾）")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--panel", action="store_true", help="真数据：广度状态 × IC 条件诊断")
    ap.add_argument("--breadth", action="store_true", help="只打广度序列摘要")
    ap.add_argument("--start", default="20240101")
    ap.add_argument("--end", default=datetime.now().strftime("%Y%m%d"))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return _self_test()
    if not (args.panel or args.breadth):
        print("bad_args: 需要 --self-test / --panel / --breadth")
        return 2
    if args.breadth:
        import duckdb
        from lakedb import lake_attach
        con = duckdb.connect()
        con.execute("SET memory_limit='4GB'")
        con.execute(f"SET temp_directory='{(ROOT / '_tmp' / 'duck_spill').as_posix()}'")  # H79：内存超限时溢写到盘（防 OOM，AGENTS 硬约束 8）
        lake_attach(con, "biz", ro=True, use=True)
        b = market_breadth(con, args.start, args.end)
        con.close()
        if not b:
            print("无广度数据")
            return 3
        print(f"广度序列 {len(b)} 天（{b[0]['d8']}~{b[-1]['d8']}）")
        from collections import Counter
        print("  状态分布:", dict(Counter(x["state"] for x in b)))
        for x in b[-5:]:
            print(f"  {x['d8']}  涨/跌 {x['adv']}/{x['dec']}  ratio {x['breadth_ratio']:.1f}  "
                  f"新高/低 {x['nh']}/{x['nl']}  MA50上方 {x['pct_above_ma50']:.0%}  "
                  f"MC(sma) {x['mc_osc_sma']:+.0f}  MC(ema) {x['mc_osc_ema']:+.0f}  {x['state']}")
        return 0
    return run_panel(args.start, args.end, args.json)


if __name__ == "__main__":
    sys.exit(main())

