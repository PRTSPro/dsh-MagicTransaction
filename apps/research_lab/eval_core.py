# -*- coding: utf-8 -*-
"""研究工场 · 原生评价层：crypto_runner.py 纯评价函数的宿主侧实现（无 rdagent / 无 Docker）。

复刻范围（crypto_runner.py）：_wide / _factor_wide / _stats / evaluate_factor / baseline_metrics 的纯数学部分。
唯一差异 = load_panel 读 parquet（宿主无 pytables/rdagent），其余数学逻辑**逐字相同**。
对拍判据 = native_parity.py 用"原版函数动态加载"验证逐位一致（max_abs_diff <= 1e-12）。

背景：2026-11-23 "完全原生融合"（B 方向）——把研究循环从 Docker+LiteLLM+rdagent
搬进 OpenCode 运行时；本文件是评价层的落地，口径必须与旧栈 crypto_runner 严格相等，
否则 dev/OOS 读数不可比、门禁 F2 判据失去意义。
"""
from __future__ import annotations
from pathlib import Path
import os
import numpy as np
import pandas as pd

TAKER_RATE = 0.0005
# 频率适配（2026-11-23）：默认日频 BARS_YEAR=365，与 crypto_runner 逐位一致（native-parity 仍过）。
# 1h 面板时设 ADATA_RESEARCH_BARS_YEAR=8760 / ADATA_RESEARCH_H=24 / ADATA_RESEARCH_H5=120：
#   BARS_YEAR 用于年化与夏普（一年多少根 bar）；H_MAIN/H_ALT 是主/对照持有期的 bar 数。
BARS_YEAR = int(os.environ.get("ADATA_RESEARCH_BARS_YEAR", "365"))
H_MAIN = int(os.environ.get("ADATA_RESEARCH_H", "1"))
H_ALT = int(os.environ.get("ADATA_RESEARCH_H5", "5"))
#: dev 窗口起点 = **2022-01-01**（2026-11-27 老板令「都统一到 2022 年起」）。
#: 🔴 老读数（2021 起）与新读数**不可直接比**：同一份因子换个起点，年化/超额/IC 都会变；
#: 报告里必须写明用的是哪个起点。`ADATA_EVAL_DEV_START` 只用于回看历史读数（如设 2021-01-01），
#: 不是调参旋钮 —— 同一批候选必须同一起点才可排序。
DEV_START = os.environ.get("ADATA_EVAL_DEV_START", "2022-01-01")
DEV_END = "2024-12-31"
OOS_START, OOS_END = "2025-01-01", "2026-10-31"
MIN_CS = 20


def load_panel(path: str | Path, columns=None) -> pd.DataFrame:
    """读面板（MultiIndex=instrument,datetime）。

    ⚠️ **默认全列**：`native_driver` 把 `full.columns` 原样交给 agent（`cols_str`），
    自写因子可以引用任意列 ⇒ 这里不许按"评价核心只用到 `$close`/`$funding_sum`"去裁剪，
    否则等于悄悄缩掉研究能力。只读评价的场景（oracle / parity / verify）请传
    `columns=["$close", "$funding_sum"]` 之类的窄清单，峰值内存才真降。

    🔴 内存红线（2026-11-24）：改走 pyarrow 显式读（`columns=None` ⇒ 全列，等价于
    `pd.read_parquet`）。**这一改本身不降低峰值内存**（面板 1.05GB / 7M 行 × 16 列，
    全列读取是设计需求）；真降内存靠调用方传 `columns=`。
    """
    import pyarrow.parquet as pq  # noqa: PLC0415

    names = pq.read_schema(str(path)).names
    use = None
    if columns:
        idx = [c for c in ("instrument", "datetime") if c in names]  # 索引列必须一起投影
        use = sorted({str(c) for c in columns} | set(idx), key=names.index)
    df = pq.read_table(str(path), columns=use).to_pandas()
    if list(df.index.names) == ["datetime", "instrument"]:
        df = df.swaplevel().sort_index()
    if not isinstance(df.index, pd.MultiIndex):
        df = df.set_index(["instrument", "datetime"])
    df.index = pd.MultiIndex.from_arrays(
        [df.index.get_level_values(0).astype(str), pd.to_datetime(df.index.get_level_values(1))],
        names=["instrument", "datetime"],
    )
    return df.sort_index()


def _wide(panel: pd.DataFrame, col: str) -> pd.DataFrame:
    return panel[col].unstack("instrument").sort_index()


def _factor_wide(s: pd.Series) -> pd.DataFrame:
    if not isinstance(s.index, pd.MultiIndex):
        raise TypeError(f"因子索引不是 MultiIndex：{s.index[:3]}")
    if list(s.index.names) == ["instrument", "datetime"]:
        s = s.swaplevel().sort_index()
    return s.unstack("instrument").sort_index()


def _stats(factor: pd.Series, panel: pd.DataFrame, start: str, end: str, h: int = 1,
           decompose: bool = False, mode: str = "ls") -> dict:
    """评价单窗口统计。

    decompose=False（默认）：返回 12 键，与 crypto_runner 原版逐位一致（native_parity 对拍）。
    decompose=True：额外返回价格腿/funding 腿/交易费的拆解键（缺陷7，2026-11-23）。
                    🔴 默认键集合绝不增加，否则 native_parity._maxdiff 的 set 断言必红。
    mode="ls"（默认）：多空组合 0.5*(q4-q0)，逐位不变。
    mode="long"（2026-11-24 老板令）：**纯做多**，只买 q4 组，收益按**相对同池等权的超额**计
        （excess = mean(q4) − mean(全截面)，每 bar 去 beta），多头付资金费，成本按满仓换手。
        ⇒ 纯做多的 G4 判"超额净年化 > 0"，比对多空更严（没有空头腿对冲 beta）。
        🔴 long 专属键只在 mode=="long" 时追加，ls 模式键集合一字不动（parity 保护）。
    """
    if mode not in ("ls", "long"):
        raise ValueError(f"mode 只支持 ls/long，收到 {mode!r}")
    close = _wide(panel, "$close")
    fwd = close.shift(-h) / close - 1.0
    fw = _wide(panel, "$funding_sum")
    fwd_fund = fw[::-1].rolling(h, min_periods=1).sum()[::-1].shift(-1)
    f = _factor_wide(factor)
    idx = close.loc[start:end].index
    f, fwd, fwd_fund = f.reindex(idx), fwd.reindex(idx), fwd_fund.reindex(idx)
    cost_day = 2 * TAKER_RATE * 0.5 * 1.0 / h          # 多空：每边半仓 ⇒ 系数 0.5
    cost_long = 2 * TAKER_RATE * 1.0 / h               # 纯多：满仓换手 ⇒ 无 0.5（是多空的 2 倍）
    ics, q_rets, mkt_means, n_used, used_days = [], [], [], [], []
    for d in idx:
        x, y = f.loc[d], fwd.loc[d]
        pair = pd.concat([x.rename("f"), y.rename("y")], axis=1, join="inner").dropna()
        if len(pair) < MIN_CS:
            continue
        if pair["f"].nunique() < 3 or pair["y"].nunique() < 3:
            continue
        ic = float(pair["f"].rank().corr(pair["y"].rank()))
        if ic != ic:
            continue
        ics.append(ic)
        n_used.append(int(len(pair)))
        pair = pair.sort_index()
        try:
            q = pd.qcut(pair["f"].rank(method="first"), 5, labels=False)
        except ValueError:
            continue
        fn = fwd_fund.loc[d].reindex(pair.index)
        r = pair["y"].groupby(q).mean()
        fq = fn.groupby(q).mean()
        q_rets.append((r, fq))
        # 纯做多的超额基准 = 当根 bar 全部参与标的的等权收益（同池等权，去 beta）
        mkt_means.append(float(pair["y"].mean()))
        used_days.append(d)
    if not ics:
        _nan_keys = (["IC", "n_days", "coverage"] if mode == "ls"
                     else ["IC", "n_days", "coverage", "LONG_excess_ann"])
        return {k: (float("nan") if k != "n_days" and k != "coverage" else 0) for k in _nan_keys}
    ic = pd.Series(ics)
    ic_std = float(ic.std(ddof=1)) if len(ic) > 1 else float("nan")
    icir = float(ic.mean() / ic_std) if ic_std and ic_std > 0 else float("nan")
    gross_l, net_l, price_l, funding_l = [], [], [], []
    long_gross_l, long_net_l, long_price_l, long_funding_l, long_days = [], [], [], [], []
    for i, (r, fn) in enumerate(q_rets):
        if 4 in r.index and 0 in r.index:
            # 默认表达式逐字不动（native_parity 逐位一致）；只额外累积两条腿供 decompose 自证。
            gross_l.append(0.5 * (r[4] - r[0]) / h)
            net_l.append((0.5 * (r[4] - r[0]) + 0.5 * (fn[0] - fn[4])) / h - cost_day)
            price_l.append(0.5 * (r[4] - r[0]) / h)
            funding_l.append(0.5 * (fn[0] - fn[4]) / h)
        if mode == "long" and 4 in r.index:
            ex = float(r[4]) - mkt_means[i]          # 超额：多头组减同池等权
            long_price_l.append(ex / h)
            long_funding_l.append(-float(fn[4]) / h)  # 纯多付资金费（fn 正=多头付费）
            long_gross_l.append(ex / h)
            long_net_l.append((ex - float(fn[4])) / h - cost_long)
            long_days.append(used_days[i])
    gross = pd.Series(gross_l, index=pd.DatetimeIndex(used_days))
    net = pd.Series(net_l, index=pd.DatetimeIndex(used_days))
    eq = (1 + net).cumprod()
    mdd = float((eq / eq.cummax() - 1).min())
    ann = float(eq.iloc[-1] ** (BARS_YEAR / max(len(net), 1)) - 1)
    gross_ann = float((1 + gross).cumprod().iloc[-1] ** (BARS_YEAR / max(len(gross), 1)) - 1)
    geq = (1 + gross).cumprod()
    gross_mdd = float((geq / geq.cummax() - 1).min())
    sharpe = float(net.mean() / net.std(ddof=1) * np.sqrt(BARS_YEAR)) if net.std(ddof=1) > 0 else float("nan")
    q_means = []
    for k in range(5):
        vals = [r[k] for r, _ in q_rets if k in r.index]
        q_means.append(float(np.mean(vals)) if vals else float("nan"))
    mono = float(np.corrcoef(np.arange(5), q_means)[0, 1]) if not any(np.isnan(q_means)) else float("nan")
    result = {
        "IC": float(ic.mean()), "ICIR": icir,
        "IC_t": float(icir * np.sqrt(len(ic))) if np.isfinite(icir) else float("nan"),
        "IC_pos": float((ic > 0).mean()),
        "L/S_gross_ann": gross_ann, "L/S_gross_mdd": gross_mdd,
        "L/S_net_ann": ann, "L/S_net_sharpe": sharpe, "L/S_net_mdd": mdd,
        "quantile_mono": mono, "n_days": int(len(ic)),
        "coverage": float(len(ic) / max(len(idx), 1)),
        "n_inst_med": int(np.median(n_used)) if n_used else 0,
    }
    if mode == "long":
        # 纯做多专属键（追加，不替换 L/S 键；ls 模式绝不出现这些键）
        lnet = pd.Series(long_net_l, index=pd.DatetimeIndex(long_days))
        lgross = pd.Series(long_gross_l, index=pd.DatetimeIndex(long_days))
        if len(lnet) > 0:
            leq = (1 + lnet).cumprod()
            l_mdd = float((leq / leq.cummax() - 1).min())
            l_ann = float(leq.iloc[-1] ** (BARS_YEAR / max(len(lnet), 1)) - 1)
            lg = (1 + lgross).cumprod()
            l_gross_ann = float(lg.iloc[-1] ** (BARS_YEAR / max(len(lgross), 1)) - 1)
            l_gross_mdd = float((lg / lg.cummax() - 1).min())
            l_sharpe = (float(lnet.mean() / lnet.std(ddof=1) * np.sqrt(BARS_YEAR))
                        if lnet.std(ddof=1) > 0 else float("nan"))
        else:
            l_ann = l_mdd = l_gross_ann = l_gross_mdd = l_sharpe = float("nan")
        result.update({
            "LONG_gross_ann": l_gross_ann, "LONG_gross_mdd": l_gross_mdd,
            "LONG_net_ann": l_ann, "LONG_net_mdd": l_mdd, "LONG_net_sharpe": l_sharpe,
            "LONG_n_days": int(len(lnet)),
            "LONG_cost_per_bar": cost_long,
        })
    if decompose:
        # 三腿各自几何年化（各自复利，仅展示方向与量级）：
        #   🔴 三腿几何年化之和 ≠ 净年化（复利非线性），不可相加当净；
        #   真正可证伪的自证 = 逐日恒等式 price + funding - cost == net（严格，能变红）。
        def _geo_ann(daily) -> float:
            d = pd.Series(daily, dtype=float)
            if len(d) == 0:
                return float("nan")
            return float((1 + d).cumprod().iloc[-1] ** (BARS_YEAR / len(d)) - 1)

        if mode == "long":
            identity_maxerr = max((abs(long_net_l[i] - (long_price_l[i] + long_funding_l[i] - cost_long))
                                   for i in range(len(long_net_l))), default=0.0)
            result.update({
                "leg_price_ann": _geo_ann(long_price_l),
                "leg_funding_ann": _geo_ann(long_funding_l),
                "leg_cost_ann": float((1 - cost_long) ** BARS_YEAR - 1),
                "leg_daily_identity_maxerr": float(identity_maxerr),
            })
        else:
            identity_maxerr = max((abs(net_l[i] - (price_l[i] + funding_l[i] - cost_day))
                                   for i in range(len(net_l))), default=0.0)
            result.update({
                "leg_price_ann": _geo_ann(price_l),        # 价格腿（r4−r0）
                "leg_funding_ann": _geo_ann(funding_l),    # funding 腿（fn0−fn4，正=吃到 carry）
                "leg_cost_ann": float((1 - cost_day) ** BARS_YEAR - 1),  # 交易费年化拖累（负）
                "leg_daily_identity_maxerr": float(identity_maxerr),     # 逐日严格自证，应<=1e-12
            })
    return result


def evaluate_factor(factor: pd.Series, panel: pd.DataFrame,
                    direction_adapt: bool = True, mode: str = "ls") -> tuple[pd.Series, str]:
    # h=H_MAIN/H_ALT 默认 1/5（日频，逐位不变）；1h 面板由环境变量切到 24/120（≈1/5 天）。
    # 下游键名保留 h1/h5 字样（oos_gate / native_parity 按此读取），仅代表主/对照持有期。
    #
    # 🔴 2026-11-23 修方向 bug：IC 为负的因子**不是无效因子**，反向使用即可。
    #   原实现无论 IC 正负都按「q4 减 q0」算多空腿，导致强负 IC 因子（实测 R1：IC=-0.0226
    #   IC_t=-27.77 mono=0.98）被 G1 的 `ic_t >= 3.0` 判红、G4 的净年化也跟着变负 ⇒ 误杀。
    #   修法：方向**只由 dev 段 h1 IC 符号**决定（OOS 不参与 —— 用 OOS 反推方向等于用未来信息）。
    #   `direction_adapt=False` 时完全走原逻辑，供 native_parity 对拍纯数学部分。
    #
    # 🔴 2026-11-24 老板令「切换方向，纯做多」：mode="long" 时**主口径换成纯多** ——
    #   只买 q4 组、按相对同池等权的超额计、多头付资金费、满仓换手成本。
    #   LS_* 键仍照算（多空读数留作对照），主口径三键与 LONG_* 键指向纯多。
    if mode not in ("ls", "long"):
        raise ValueError(f"mode 只支持 ls/long，收到 {mode!r}")
    flip = False
    if direction_adapt:
        probe = _stats(factor, panel, DEV_START, DEV_END, h=H_MAIN, mode=mode)
        ic0 = float(probe.get("IC", float("nan")))
        if np.isfinite(ic0) and ic0 < 0:
            flip = True
            factor = -factor
        else:
            dev = probe  # 正 IC：复用探针，少算一遍
    dev = (_stats(factor, panel, DEV_START, DEV_END, h=H_MAIN, mode=mode)
           if flip or not direction_adapt else dev)
    oos = _stats(factor, panel, OOS_START, OOS_END, h=H_MAIN, mode=mode)
    dev5 = _stats(factor, panel, DEV_START, DEV_END, h=H_ALT, mode=mode)
    oos5 = _stats(factor, panel, OOS_START, OOS_END, h=H_ALT, mode=mode)
    met = {
        "IC": dev.get("IC", float("nan")),
        "direction": -1.0 if flip else 1.0,
        "mode": mode,
        "1day.excess_return_with_cost.annualized_return": dev.get("L/S_net_ann", float("nan")),
        "1day.excess_return_with_cost.max_drawdown": dev.get("L/S_net_mdd", float("nan")),
        "1day.excess_return_without_cost.annualized_return": dev.get("L/S_gross_ann", float("nan")),
        "1day.excess_return_without_cost.max_drawdown": dev.get("L/S_gross_mdd", float("nan")),
        "LS_gross_ann(dev,h1)": dev.get("L/S_gross_ann", float("nan")),
        "LS_net_ann(dev,h1)": dev.get("L/S_net_ann", float("nan")),
        "LS_net_mdd(dev,h1)": dev.get("L/S_net_mdd", float("nan")),
        "LS_net_sharpe(dev,h1)": dev.get("L/S_net_sharpe", float("nan")),
        "LS_gross_ann(dev,h5)": dev5.get("L/S_gross_ann", float("nan")),
        "LS_net_ann(dev,h5)": dev5.get("L/S_net_ann", float("nan")),
        "LS_net_mdd(dev,h5)": dev5.get("L/S_net_mdd", float("nan")),
        "LS_net_sharpe(dev,h5)": dev5.get("L/S_net_sharpe", float("nan")),
        "IC(dev,h5)": dev5.get("IC", float("nan")),
        "ICIR(dev)": dev.get("ICIR", float("nan")),
        "IC_t(dev)": dev.get("IC_t", float("nan")),
        "IC_pos(dev)": dev.get("IC_pos", float("nan")),
        "LS_sharpe(dev)": dev.get("L/S_net_sharpe", float("nan")),
        "quantile_mono(dev)": dev.get("quantile_mono", float("nan")),
        "days(dev)": dev.get("n_days", 0),
        "cov(dev)": dev.get("coverage", 0.0),
        "cov(oos)": oos.get("coverage", 0.0),
        "IC(oos)": oos.get("IC", float("nan")),
        "LS_net_ann(oos,h1)": oos.get("L/S_net_ann", float("nan")),
        "LS_net_ann(oos,h5)": oos5.get("L/S_net_ann", float("nan")),
        "LS_net_mdd(oos,h5)": oos5.get("L/S_net_mdd", float("nan")),
        "LS_net_sharpe(oos,h5)": oos5.get("L/S_net_sharpe", float("nan")),
        "ICIR(oos)": oos.get("ICIR", float("nan")),
    }
    if mode == "long":
        # 纯做多专属键（追加；ls 模式绝不出现，键集合不变 ⇒ native_parity 保护不变）
        met.update({
            "LONG_gross_ann(dev,h1)": dev.get("LONG_gross_ann", float("nan")),
            "LONG_net_ann(dev,h1)": dev.get("LONG_net_ann", float("nan")),
            "LONG_net_mdd(dev,h1)": dev.get("LONG_net_mdd", float("nan")),
            "LONG_net_sharpe(dev,h1)": dev.get("LONG_net_sharpe", float("nan")),
            "LONG_gross_ann(dev,h5)": dev5.get("LONG_gross_ann", float("nan")),
            "LONG_net_ann(dev,h5)": dev5.get("LONG_net_ann", float("nan")),
            "LONG_net_mdd(dev,h5)": dev5.get("LONG_net_mdd", float("nan")),
            "LONG_net_sharpe(dev,h5)": dev5.get("LONG_net_sharpe", float("nan")),
            "LONG_net_ann(oos,h1)": oos.get("LONG_net_ann", float("nan")),
            "LONG_net_ann(oos,h5)": oos5.get("LONG_net_ann", float("nan")),
            "LONG_net_mdd(oos,h5)": oos5.get("LONG_net_mdd", float("nan")),
            "LONG_net_sharpe(oos,h5)": oos5.get("LONG_net_sharpe", float("nan")),
        })
        # 主口径三键改指纯多（报告与门禁读这三个键；LS_* 仍留作对照）
        met["1day.excess_return_with_cost.annualized_return"] = dev.get("LONG_net_ann", float("nan"))
        met["1day.excess_return_with_cost.max_drawdown"] = dev.get("LONG_net_mdd", float("nan"))
        met["1day.excess_return_without_cost.annualized_return"] = dev.get("LONG_gross_ann", float("nan"))
        met["1day.excess_return_without_cost.max_drawdown"] = dev.get("LONG_gross_mdd", float("nan"))
    if mode == "long":
        stdout = (
            f"[dev {DEV_START}~{DEV_END}] IC(h1)={met['IC']:.4f} ICIR={met['ICIR(dev)']:.3f} "
            f"t={met['IC_t(dev)']:.2f} days={met['days(dev)']} mono={met['quantile_mono(dev)']:.2f}"
            f"{' [反向使用 direction=-1]' if flip else ''}\n"
            f"[纯多 dev h1] 超额gross={met['LONG_gross_ann(dev,h1)']:.2%} → net={met['LONG_net_ann(dev,h1)']:.2%} "
            f"mdd={met['LONG_net_mdd(dev,h1)']:.2%} sharpe={met['LONG_net_sharpe(dev,h1)']:.2f}\n"
            f"[纯多 dev h5] IC={met['IC(dev,h5)']:.4f} gross={met['LONG_gross_ann(dev,h5)']:.2%} "
            f"→ net={met['LONG_net_ann(dev,h5)']:.2%} mdd={met['LONG_net_mdd(dev,h5)']:.2%} "
            f"sharpe={met['LONG_net_sharpe(dev,h5)']:.2f}\n"
            f"[纯多 oos] IC(h1)={met['IC(oos)']:.4f} net h1={met['LONG_net_ann(oos,h1)']:.2%} "
            f"net h5={met['LONG_net_ann(oos,h5)']:.2%} mdd h5={met['LONG_net_mdd(oos,h5)']:.2%}\n"
            f"[多空对照] dev h5 net={met['LS_net_ann(dev,h5)']:.2%} / oos h5 net={met['LS_net_ann(oos,h5)']:.2%}"
        )
    else:
        stdout = (
            f"[dev {DEV_START}~{DEV_END}] IC(h1)={met['IC']:.4f} ICIR={met['ICIR(dev)']:.3f} "
            f"t={met['IC_t(dev)']:.2f} days={met['days(dev)']} mono={met['quantile_mono(dev)']:.2f}"
            f"{' [反向使用 direction=-1]' if flip else ''}\n"
            f"[dev h1] gross={met['LS_gross_ann(dev,h1)']:.2%} → net={met['LS_net_ann(dev,h1)']:.2%} "
            f"mdd={met['LS_net_mdd(dev,h1)']:.2%} sharpe={met['LS_net_sharpe(dev,h1)']:.2f}\n"
            f"[dev h5] IC={met['IC(dev,h5)']:.4f} gross={met['LS_gross_ann(dev,h5)']:.2%} → net={met['LS_net_ann(dev,h5)']:.2%} "
            f"mdd={met['LS_net_mdd(dev,h5)']:.2%} sharpe={met['LS_net_sharpe(dev,h5)']:.2f}\n"
            f"[oos] IC(h1)={met['IC(oos)']:.4f} net h1={met['LS_net_ann(oos,h1)']:.2%} "
            f"net h5={met['LS_net_ann(oos,h5)']:.2%} mdd h5={met['LS_net_mdd(oos,h5)']:.2%}"
        )
    return pd.Series(met, name="0"), stdout


# ── 缺陷7/8：收益构成自证 + 成本敏感性（独立函数，默认评价契约一字不动）──────────
MAKER_RATE = 0.0002   # Binance USD-M VIP0 maker 挂单费率 0.02%（对照用，非主判据）
                      # 官方费率表 https://www.binance.me/zh-CN/support/faq/detail/360033544231
MAKER_TAKER_BLEND = 0.25  # 对照情景：25% 成交按 maker、75% 按 taker（carry 被动建仓假设）


def decompose_factor(factor: pd.Series, panel: pd.DataFrame,
                     start: str = DEV_START, end: str = DEV_END, h: int | None = None,
                     mode: str = "ls") -> dict:
    """缺陷7：输出价格腿/funding 腿/交易费拆解 + 逐日恒等式自证（可证伪）。

    用在交付报告，取代"只报一个净年化让人读源码猜方向"。不影响 evaluate_factor。
    mode="long" 时拆纯多（超额价格腿 / 多头付资金费 / 满仓换手成本）；默认 "ls" 逐位不变。
    """
    h = H_MAIN if h is None else h
    d = _stats(factor, panel, start, end, h=h, decompose=True, mode=mode)
    net_key = "LONG_net_ann" if mode == "long" else "L/S_net_ann"
    return {
        "window": f"{start}~{end}", "h": h, "mode": mode,
        "net_ann": d.get(net_key),
        "price_leg_ann": d.get("leg_price_ann"),
        "funding_leg_ann": d.get("leg_funding_ann"),
        "cost_leg_ann": d.get("leg_cost_ann"),
        "daily_identity_maxerr": d.get("leg_daily_identity_maxerr"),
        "self_check": "PASS" if d.get("leg_daily_identity_maxerr", 1) <= 1e-9 else "FAIL",
    }


def cost_sensitivity(factor: pd.Series, panel: pd.DataFrame,
                     start: str = DEV_START, end: str = DEV_END, h: int | None = None) -> dict:
    """缺陷8：taker-only（主判据）vs maker/taker 混合（对照）——不放宽主判据。

    funding carry 本质吃资金费，被动成交能否拿到 carry 需披露敏感性；
    主判据仍用 taker（TAKER_RATE），本函数只输出对照读数，不进 oos_gate。
    """
    h = H_MAIN if h is None else h
    cost_taker = 2 * TAKER_RATE * 0.5 * 1.0 / h
    blended = TAKER_RATE * (1 - MAKER_TAKER_BLEND) + MAKER_RATE * MAKER_TAKER_BLEND
    cost_blend = 2 * blended * 0.5 * 1.0 / h
    return {
        "window": f"{start}~{end}", "h": h,
        "taker_rate": TAKER_RATE, "maker_rate": MAKER_RATE,
        "maker_blend": MAKER_TAKER_BLEND, "blended_rate": blended,
        "cost_per_bar_taker": cost_taker, "cost_per_bar_blended": cost_blend,
        "note": "主判据仅 taker；maker 混合为敏感性对照，不进 oos_gate，不构成放宽",
        "source": "Binance USD-M VIP0 费率表 (web_search 2026-11-23, 仅作数据)",
    }


# ---------------------------------------------------------------- 可交易口径模拟
#: 下单滑点，与引擎 `crates/sim_core/src/crypto.rs:71` 的 `SLIPPAGE = 0.0005` 同值。
#: 放在这里而不是从 Rust 读，是为了让研究层能独立复现引擎成本口径（不需要编译）。
SLIPPAGE = 0.0005

#: 短样本门槛（天）：低于它时复合年化会指数外推，读数必须带 short_sample 标记。
SHORT_SAMPLE_DAYS = 60

_SIM_KEYS = (
    "net_ann", "gross_ann", "excess_ann", "mdd", "sharpe",
    "price_leg_ann", "funding_leg_ann", "cost_leg_ann",
    "turnover_per_bar", "turnover_per_day", "n_bars", "n_days",
    "n_buy", "n_sell", "n_names_med", "cost_rate",
    "short_sample", "ann_simple",
    # 分年贡献（2026-11-25 老板令：单年贡献 >70% 判「单期依赖」降档，
    # 防 agent 写一个只赚 2021 一年的因子）
    "year_contrib", "year_contrib_max",
    # 判据基座（2026-11-28 老板令「四闸改成扣资金费」）：
    # gate_* = 资金费只当成本、不当收益（收到 carry 剔除）；net_* 仍是全口径。
    "gate_ann", "gate_sharpe", "gate_funding_credit_ann",
    # 爆仓标记（2026-11-28 DEF-20261128-03）：权益归零/转负 ⇒ 几何年化不成立。
    # `blowup=True` 时 net_ann/gate_ann/excess_ann 一律 None（不是 NaN、不编 0），
    # `blowup_bar` = 第一个权益 ≤0 的**日度** bar 序号（1-based）；没爆仓 ⇒ False/None。
    "blowup", "blowup_bar",
)


def _blowup_of(eq: pd.Series) -> tuple[bool, int | None]:
    """**爆仓检测**：权益曲线是否归零/转负（`eq ≤ 0`）。

    为什么必须显式化：几何年化是 `(1+daily).prod() ** (365/n) - 1`，一旦乘积 ≤0
    就是「负数开分数次幂」⇒ `NaN`。爆仓时再报年化**不是「很差的收益」，而是口径不成立**：
    下游（`scorecard` / 反馈 prompt）拿到 NaN 分不清「策略亏钱」与「策略爆仓」，
    `gates['ann']=False` 也给不出原因。2026-11-28 DEF-20261128-03 实测样例：
    `TakerLSNetFlowLevel24H` / `TakerLSBreakoutShare` / `OiExpandBuyFadeShort`。

    返回 `(是否爆仓, 第一个爆仓 bar 的 1-based 序号)`；没爆仓 ⇒ `(False, None)`。
    """
    if eq is None or len(eq) == 0:
        return False, None
    bad = np.flatnonzero((eq <= 0.0).to_numpy())
    if bad.size == 0:
        return False, None
    return True, int(bad[0]) + 1          # 1-based：第几根（日度）bar 归零/转负


def _ann_fin(d: pd.Series, *, force_none: bool = False) -> float | None:
    """几何年化；**算不出就给 `None`**（`NaN`/`inf` 绝不进读数）。

    与旧实现**同一个表达式**（不改公式/成本口径/资金费口径），只多两件事：
      · `force_none=True`（由 `_blowup_of` 置位）⇒ 直接 None —— 爆仓时口径不成立；
      · 结果非有限（空样本、乘积 ≤0 等）⇒ None（缺值语义），而不是把 NaN 传下去。
    """
    if force_none or len(d) == 0:
        return None
    v = float((1.0 + d).prod() ** (365.0 / max(len(d), 1)) - 1.0)
    return v if np.isfinite(v) else None


def _gate_keys(dn: pd.Series, df_: pd.Series, blowup: bool = False) -> dict:
    """判据基座三键：**资金费只当成本、不当收益**。

    `dn` = 日度净收益（已含资金费与成本），`df_` = 日度资金费腿（正=吃到 carry、负=付出）。
    剔除「收到的资金费」⇒ 靠 carry 撑起来的曲线不能过闸；付出的资金费仍留在 `dn` 里当成本。
    报告里 `net_ann`/`sharpe` 是全口径，`gate_ann`/`gate_sharpe` 是判据口径 —— 两套一起给，
    免得「判据绿了但净值靠 carry」这种糊涂账。
    """
    credit = df_.clip(lower=0.0)                     # 只剔收益，不剔成本
    gate = dn - credit
    sd = float(gate.std(ddof=1)) if len(gate) > 1 else float("nan")
    return {
        # 爆仓 ⇒ None（口径不成立，不给 NaN、不编 0）；爆仓判定见 `_blowup_of`
        "gate_ann": _ann_fin(gate, force_none=blowup),
        "gate_sharpe": (float(gate.mean() / sd * (365 ** 0.5)) if sd and sd > 0 else float("nan")),
        "gate_funding_credit_ann": _ann_fin(credit),
    }


def _rank_ic_mean(factor: pd.Series, panel: pd.DataFrame, start: str, end: str,
                  min_cs: int = MIN_CS) -> float:
    """窗口内**逐 bar RankIC 均值**（`auto_flip` 的定向判据，2026-11-27 老板令）。

    口径与 `factor_metrics.l1_metrics(..., horizon=1)["rank_ic_mean"]` **一致**
    （这里内联而不是 import：`l1_metrics` 顺带算 7 条 IC 衰减 + 6 个分桶 + 半衰期，
    为了取一个数跑全量不值当；对拍判据见 `tests/test_rebalance_hold.py` 的 T5c）：
      · 预测 = bar t 的分数，目标 = `close[t+1]/close[t] - 1`
        （**先 `shift(-1)` 再切窗口**，保证窗口最后一根 bar 用的是窗口外的下一根）
      · 逐 bar 取「分数与目标都非 NaN」的截面，成员数 ≥ `min_cs` 才参与
      · bar 内对分数与目标各取平均秩后算 Pearson（= Spearman RankIC），
        相关系数非有限（如全并列）则丢弃该 bar
      · 返回参与 bar 的**算术均值**；一根都算不出 ⇒ `NaN`（调用方按「算不出 ⇒ 不翻」处理）

    🔴 **只看传进来的窗口**：`simulate_strategy` 传的是 `start`/`end`（dev 段）。
    方向绝不能由 OOS 决定 —— 那等于用未来数据选方向（回归 `T6`：把 OOS 段价格整体乘 3，
    dev 段的 IC 与翻向标志必须逐位不变）。
    """
    close = _wide(panel, "$close")
    if close.empty:
        return float("nan")
    idx = close.loc[start:end].index
    if len(idx) == 0:
        return float("nan")
    fwd = close.shift(-1) / close - 1.0
    f = _factor_wide(factor).reindex(index=close.index, columns=close.columns)
    ics: list[float] = []
    for d in idx:
        pair = pd.concat([f.loc[d].rename("f"), fwd.loc[d].rename("y")],
                         axis=1, join="inner").dropna()
        if len(pair) < int(min_cs):
            continue
        v = float(pair["f"].rank().corr(pair["y"].rank()))
        if v == v:                                  # 非 NaN（全并列 ⇒ NaN）
            ics.append(v)
    return float(np.mean(ics)) if ics else float("nan")


def simulate_strategy(factor: pd.Series, panel: pd.DataFrame, *, top_n: int = 20,
                      exit_rank: int | None = None, taker_rate: float | None = None,
                      slippage: float | None = None, tradable=None,
                      start: str = DEV_START, end: str = DEV_END,
                      min_names: int = MIN_CS,
                      bottom_n: int = 0, exit_rank_short: int | None = None,
                      weight_mode: str = "equal",
                      short_factor: pd.Series | None = None,
                      collect_targets: bool = False,
                      auto_flip: bool = False,
                      hold_band: bool = True,
                      rebalance_bars: int | None = None,
                      leg_frac: float | None = None,
                      leg_min: int = 3) -> dict:
    """**可交易口径**模拟：滞回带持仓 + 真实换手成本（2026-11-25 研究层对齐策略）。

    ## 为什么要它

    `_stats` 的口径是「每 h bar 重排分位、假设全量换仓、成本按 `2×5bp/h` 均摊」。
    实测这条口径把 r3 变体报成 **+34.04%**，而引擎真实跑出 **−77.17%** —— 差 77pp。
    偏差三源：池（512 全池 vs 92 可交易）、换手（全量 vs 滞回带）、执行（minNotional 拒单）。

    本函数拿下前两项（minNotional 只能进引擎验）：
      · **池**：`tradable` 只给引擎买得到的标的（有 K 线 + funding 覆盖）
      · **换手**：滞回带（进前 `top_n`、出前 `exit_rank`）+ 只在本 bar 目标变化时成交
      · **时点**：bar t 用 close[t] 算 score，在 t+1 的收益收割（与引擎 next-bar 成交一致）

    ## 与 `_stats` 的三点不同（都是"更接近引擎"，不是放宽）

    1. 成本 = **实际换手 × (taker + slippage)**，逐 bar 计；不再按 h 均摊
    2. 持仓只在**越带**时变（不是每 h bar 全换）
    3. 口径是**绝对收益 + 同池等权超额**，不是分位组收益

    ## 参数

    - `top_n`：进场名额（= 满仓时持仓数，单只权重固定 `1/top_n`，与引擎 `size_fraction` 同构）
    - `exit_rank`：出场阈值，**必须 ≥ top_n**（给出滞回带宽）；缺省 = `top_n`（无滞回带）
    - `tradable`：可交易标的集合（None = 全池）
    - **`bottom_n`**（2026-11-25 新增）：做空只数；`>0` ⇒ 多空组合，`=0` ⇒ 纯多
    - **`exit_rank_short`**：空头侧出场阈值（缺省 = `bottom_n`）
    - **`weight_mode`**：`"equal"`（等权）/ `"tiered"`（每侧前 3 名各拿该侧 30%，其余 70% 均分）
    - **`short_factor`**（2026-11-26 新增）：空头腿的独立分数（高=该做空）；缺省 `None` = 老行为
      （空头腿用同一分数的最差 `bottom_n` 名）。只有 `bottom_n>0` 时才生效。
    - **`collect_targets`**（2026-11-26 新增）：为 `True` 时在返回里多给一个 `targets` 键
      （`[(bar, {code: weight}), …]`，多空同表、正=多负=空）。它是**引擎侧评价**
      （`engine_eval.evaluate_engine`）的唯一来源 —— 目标组合由这里产出、执行交给引擎，
      这样"研究层"和"引擎"只在**执行层**上不同，不再有两套选股逻辑。
      缺省 `False` ⇒ 返回键集合逐字不变（既有读数/对拍一个字都不动）。
    - **`auto_flip`**（2026-11-27 新增）：`True` ⇒ 先用**本函数的 `start`/`end` 窗口**
      （= dev 段）算「分数 vs 下一根 bar 收益」的逐 bar RankIC 均值
      （口径见 `_rank_ic_mean`，与 `factor_metrics.l1_metrics` 的 `rank_ic_mean` 一致）：
        · 均值 **< 0** ⇒ 分数整体取负（「反向族正面立项」：把反向因子当正向用），
          返回 `flip_applied=True`
        · 均值 ≥ 0、或窗口内算不出来（NaN / 样本不足）⇒ **不动**，`flip_applied=False`
      🔴 **方向只由 dev 决定，绝不看 OOS**；`short_factor` 的自有方向不受影响
      （契约「越大越该做空」由调用方负责，本参数只翻 `factor` 一个）。
    - 返回 `_SIM_KEYS` 全键，无样本时值为 `None`
    - **`blowup` / `blowup_bar`**（2026-11-28 DEF-20261128-03）：权益曲线
      `eq = (1+daily_net).cumprod()` 只要有一根 ≤0 就是**爆仓**（几何年化的乘积 ≤0，
      分数次幂没有实数解）⇒ `blowup=True`、`blowup_bar` = 第一根爆仓的**日度** bar 序号
      （1-based），且 `net_ann`/`gate_ann`/`excess_ann`（多空还含 `alpha_ann`）一律 `None`
      —— **不给 NaN、不编 0**；没爆仓 ⇒ `blowup=False` / `blowup_bar=None`。
      年度化族里算出非有限值的（空样本等）同样折成 `None`。⇒ 无爆仓时既有读数逐位不变。
    - **`leg_frac` / `leg_min`**（2026-11-28 老板 m00374「持仓数量不能是五个，应该根据总可交易
      标的的 10% 来分配…多空就多头 5 个、空头 5 个」）：每侧只数**逐 bar**按当时截面宽度算
      `k_t = max(leg_min, round(leg_frac × n_av))`（空头侧用自己的截面宽度），不再用固定
      `top_n`/`bottom_n`。`leg_frac=0.10` ⇒ 单腿模板（纯多/纯空）每侧 10%；`0.05` ⇒ 多空每腿 5%。
      🔴 传了 `leg_frac` ⇒ 一律走 `_simulate_multi`（含纯多）：那条路径 `excess_ann` 恒等于
      `net_ann`（不减同池等权），基准另见 `bench_ann` —— **别把它当纯多内联路径的超额读**。
      `top_n=0` + `leg_frac` ⇒ 只做空腿（纯空模板），总敞口仍 1.0。
    - 返回键**只增不减**：另含 `rebalance_bars` / `hold_band` / `n_rebalances` /
      `flip_applied`（2026-11-27 新增，老键一个不变，便于报告里核对"这组读数是什么口径"）；
      `leg_frac` / `n_leg_med` **只在传了 `leg_frac` 时**出现（老调用方键集合逐字不变）。

    ## 三种持仓口径（`hold_band` × `rebalance_bars`，2026-11-27 老板令）

    老板原话：「取消滞回带吧，改为半衰期换仓」+「都统一到 2022 年起」。

    | `hold_band` | `rebalance_bars` | 行为 |
    |:--|:--|:--|
    | `True`（缺省） | `None`（缺省） | **老口径**：每根 bar 重排一次目标，滞回带 `top_n→exit_rank` 内不动。**读数逐位不变**（回归 T1） |
    | `False` | `None` | 每根 bar 重排，但**不留 keep 带**：目标 = 恰好当前前 `top_n` 名 / 后 `bottom_n` 名（排名掉到 `top_n+1` 立刻换出） |
    | `True`/`False` | `H ≥ 1` | **换仓节奏**：只在 `bar 序号 % H == 0` 重排，之间**股数不动** —— 权重随价格漂移（涨多的自动变大），**不是**每 bar 拉回目标权重；换手/成本只在重排 bar 计 |

    `rebalance_bars=H` 的典型用法：`H` 由因子的 IC 半衰期给
    （`factor_metrics.l1_metrics()["half_life_bars"]`），而不是拍一个数。
    `rebalance_bars ≤ 0` ⇒ `ValueError`（0 会退化成"永不重排"，是口径错误）；
    传 `None` 的 `hold_band` 按缺省 `True` 处理（老调用方从 JSON 透传 `None` 时不会翻转口径）。
    ⚠️ `hold_band=False` / `rebalance_bars=H` **只在多空/分层实现 `_simulate_multi` 里支持**；
    纯多等权内联路径（`bottom_n=0` 且 `weight_mode="equal"`）收到这两个参数会 `ValueError`
    （那条路径的 `excess_ann` 语义不同，静默路由会改口径）。
    """
    if int(top_n) <= 0 and int(bottom_n) <= 0:
        raise ValueError(
            "top_n 与 bottom_n 不能同时 ≤0：两侧都没位就没有持仓，"
            "纯多路径会静默退化成「只买 1 只」，是口径错误（2026-11-28 判据 L4c）")
    if short_factor is not None and bottom_n <= 0:
        raise ValueError("short_factor 只在多空模式（bottom_n > 0）下有意义："
                         "纯多路径没有空头腿，传它说明调用方口径写错了")
    # —— 换仓节奏参数（2026-11-27）：先校验，fail-closed 在任何计算之前 ——
    if hold_band is None:
        hold_band = True                     # 老调用方从 JSON 透传 None ⇒ 按缺省走
    if rebalance_bars is not None:
        _rb = int(rebalance_bars)
        if _rb <= 0:
            raise ValueError(
                f"rebalance_bars 必须 ≥1（收到 {rebalance_bars}）：0/负数会退化成"
                "「永不重排」，是口径错误而不是可选项")
        rebalance_bars = _rb
    if (rebalance_bars is not None or not hold_band) and bottom_n <= 0 \
            and weight_mode == "equal" and leg_frac is None:
        raise ValueError(
            "hold_band/rebalance_bars 只在多空或分层路径（bottom_n>0 或 "
            "weight_mode='tiered'）支持：纯多等权内联路径的 excess_ann 口径不同"
            "（减同池等权 vs 不减），静默路由会改读数")
    # —— 10% 规则（2026-11-28 老板 m00374）：动态只数同理，只走 _simulate_multi ——
    if leg_frac is not None:
        _lf = float(leg_frac)
        if not (0.0 < _lf <= 1.0):
            raise ValueError(f"leg_frac 必须 (0,1]（收到 {leg_frac}）：按可交易标的的比例取整，"
                             "0 会变成永远不持仓，是口径错误")
        if bottom_n <= 0 and top_n <= 0:
            raise ValueError("leg_frac 需要至少一侧有位（top_n 或 bottom_n > 0）")
        leg_frac, leg_min = _lf, max(1, int(leg_min))
    # —— 方向自适应（2026-11-27 老板令：反向族正面立项，按 IC 用法决定怎么用）——
    # 🔴 只由 start/end（dev 段）决定；OOS 绝不参与（回归 T6）。
    flip_applied = False
    if auto_flip:
        _ric = _rank_ic_mean(factor, panel, start, end)
        if np.isfinite(_ric) and float(_ric) < 0.0:
            factor = -factor
            flip_applied = True
    if bottom_n > 0 or weight_mode != "equal" or leg_frac is not None:
        # 多空 / 分层 / 动态只数：走独立实现（纯多等权路径一字不动，保证历史读数逐位不变）
        return _simulate_multi(
            factor, panel, top_n=top_n, bottom_n=bottom_n, exit_rank=exit_rank,
            exit_rank_short=exit_rank_short, weight_mode=weight_mode,
            taker_rate=taker_rate, slippage=slippage, tradable=tradable,
            start=start, end=end, min_names=min_names, short_factor=short_factor,
            collect_targets=collect_targets, hold_band=hold_band,
            rebalance_bars=rebalance_bars, flip_applied=flip_applied,
            leg_frac=leg_frac, leg_min=leg_min)
    taker = TAKER_RATE if taker_rate is None else float(taker_rate)
    slip = SLIPPAGE if slippage is None else float(slippage)
    k = max(1, int(top_n))
    xr = k if exit_rank is None else max(int(exit_rank), k)
    empty = {kk: (0 if kk in ("n_bars", "n_days") else None) for kk in _SIM_KEYS}
    empty.update({"rebalance_bars": None, "hold_band": bool(hold_band),
                  "n_rebalances": 0, "flip_applied": bool(flip_applied),
                  "blowup": False})          # 无样本 ⇒ 没爆仓可判（缺值，不是 False 的读数）

    close = _wide(panel, "$close").loc[start:end]
    if close.empty:
        return empty
    idx = close.index
    f = _factor_wide(factor).reindex(index=idx, columns=close.columns)
    if tradable is not None:
        keep_cols = [c for c in close.columns if c in set(tradable)]
        if not keep_cols:
            return empty
        close, f = close[keep_cols], f[keep_cols]
    has_fund = "$funding_sum" in set(panel.columns)
    fund = (_wide(panel, "$funding_sum").loc[start:end].reindex(columns=close.columns)
            if has_fund else None)

    ret_next = close.shift(-1) / close - 1.0          # t → t+1，与引擎 next-bar 成交一致
    fund_next = fund.shift(-1) if fund is not None else None

    held: list[str] = []
    prev: set[str] = set()
    rows: list[str] = []
    gross_l, net_l, price_l, fund_l, cost_l, turn_l, mkt_l, nname_l = [], [], [], [], [], [], [], []
    n_buy = n_sell = 0
    for d in idx:
        s, px = f.loc[d], close.loc[d]
        ok = s.notna() & px.notna()
        s_ok = s[ok]
        if len(s_ok) < min_names:
            continue                                   # 样本不足：空仓，不记 bar（不伪造收益）
        r = s_ok.rank(ascending=False, method="average")
        keep = [c for c in held if c in r.index and r[c] <= xr]
        cand = [c for c in r[r <= k].index if c not in keep]
        new_held = keep + cand[:max(k - len(keep), 0)]
        buys = [c for c in new_held if c not in prev]
        sells = [c for c in prev if c not in new_held]
        n_buy += len(buys)
        n_sell += len(sells)
        turn = (len(buys) + len(sells)) / k            # 每 bar 换手（满仓=1）
        mkt = float(ret_next.loc[d].reindex(s_ok.index).fillna(0.0).mean())
        if new_held:
            w = 1.0 / k
            rn = ret_next.loc[d].reindex(new_held).fillna(0.0)
            gross = float((rn * w).sum())
            fin = 0.0
            if fund_next is not None:
                fin = float((fund_next.loc[d].reindex(new_held).fillna(0.0) * w).sum())
            cost = turn * (taker + slip)
            net = gross - fin - cost
            price_l.append(gross)
            fund_l.append(-fin)                        # 纯多只付不收
            cost_l.append(cost)
            nname_l.append(len(new_held))
        else:
            gross = net = 0.0
            price_l.append(0.0)
            fund_l.append(0.0)
            cost_l.append(0.0)
            nname_l.append(0)
        rows.append(d)
        gross_l.append(gross)
        net_l.append(net)
        turn_l.append(turn)
        mkt_l.append(mkt)
        held, prev = new_held, set(new_held)

    if not rows:
        return empty
    didx = pd.DatetimeIndex(rows)
    day = didx.normalize()
    net_b = pd.Series(net_l, index=didx)
    gross_b = pd.Series(gross_l, index=didx)
    px_b = pd.Series(price_l, index=didx)
    fu_b = pd.Series(fund_l, index=didx)
    co_b = pd.Series(cost_l, index=didx)
    mk_b = pd.Series(mkt_l, index=didx)
    tr_b = pd.Series(turn_l, index=didx)

    def _daily(s: pd.Series) -> pd.Series:
        # bar 收益按日复合（加密 1h ⇒ 24 bar/日；用 groupby(day) 而不是 resample，免时区麻烦）
        return (1.0 + s).groupby(day).prod() - 1.0

    dn, dg, dp, df_, dc, dm = (_daily(net_b), _daily(gross_b), _daily(px_b),
                               _daily(fu_b), _daily(co_b), _daily(mk_b))
    n_days = int(len(dn))
    if n_days == 0:
        return empty
    # ⚠️ 复合年化对**短样本**会指数爆炸（30 根 bar 的完美择时能算出 1e10）：
    # 不是 bug，是外推的数学性质。短样本必须标注，避免把天文数字当读数引用。
    short_sample = n_days < SHORT_SAMPLE_DAYS
    eq = (1.0 + dn).cumprod()
    # 爆仓检测（2026-11-28 DEF-20261128-03）：权益 ≤0 ⇒ 几何年化不成立，年化族一律 None。
    blowup, blowup_bar = _blowup_of(eq)
    mdd = float((eq / eq.cummax() - 1.0).min())
    sd = float(dn.std(ddof=1)) if n_days > 1 else float("nan")
    sharpe = float(dn.mean() / sd * (365 ** 0.5)) if sd and sd > 0 else float("nan")
    # 分年贡献：正的年份里最大一年占多少 ⇒ 判断收益是否只靠某一年（单期依赖）
    _by_year = dn.groupby(dn.index.year).sum()
    _pos = _by_year[_by_year > 0]
    _pos_sum = float(_pos.sum()) if len(_pos) else 0.0
    return {
        # 爆仓（权益 ≤0）⇒ 年化族一律 None：几何年化在那种样本上不成立，给 NaN 会被
        # 下游当读数（评分退化成 None、闸只报 False 不给原因）。详见 `_blowup_of`。
        "net_ann": _ann_fin(dn, force_none=blowup), "gross_ann": _ann_fin(dg),
        "excess_ann": _ann_fin(dn - dm, force_none=blowup),
        "mdd": mdd, "sharpe": sharpe,
        "price_leg_ann": _ann_fin(dp), "funding_leg_ann": _ann_fin(df_),
        "cost_leg_ann": _ann_fin(dc),
        "turnover_per_bar": float(tr_b.mean()),
        "turnover_per_day": float(tr_b.groupby(day).sum().mean()),
        "n_bars": int(len(rows)), "n_days": n_days,
        "n_buy": int(n_buy), "n_sell": int(n_sell),
        "n_names_med": float(pd.Series(nname_l).median()),
        "cost_rate": float(taker + slip),
        "short_sample": bool(short_sample),
        "ann_simple": float(dn.mean() * 365.0),
        "year_contrib": {int(k): float(v) for k, v in _by_year.items()},
        "year_contrib_max": (float(_pos.max()) / _pos_sum if _pos_sum > 0 else None),
        # 2026-11-27 新增（只增不减）：本路径不吃换仓节奏参数，如实回报缺省值，
        # 这样报告里「这组读数是什么口径」不用猜。
        "rebalance_bars": None, "hold_band": True,
        "n_rebalances": int(len(rows)), "flip_applied": bool(flip_applied),
        # 判据基座（2026-11-28 老板令「四闸改成扣资金费」）：
        # **资金费只当成本、不当收益** —— 收到 carry 的部分从净收益里剔除，付出去的部分保留在成本里。
        # ⇒ 靠资金费 carry 撑起来的曲线过不了闸（这批因子的教训：单腿 funding +50.1% 全部来自 carry）。
        # 报告仍同时给全口径 `net_ann`/`sharpe`，两套数一起看。
        **_gate_keys(dn, df_, blowup=blowup),
        "blowup": bool(blowup), "blowup_bar": blowup_bar,
    }


def score_of(sim: dict, *, target_ann: float = 0.20, mdd_budget: float = 0.25,
             ic_target: float = 0.03, icir_target: float = 0.5,
             gates: dict | None = None) -> dict:
    """把一条因子的读数压成**一个可排序的标量分**（2026-11-26 老板 m03853）。

    ## 为什么需要

    老板原话：「你这个因子有评分体系吗，我记得 rdagent 是会对因子进行评分的，需要有一个评分公式」。
    在此之前我们只有「单一排序指标（超额 / `price_net_ann`）+ 一堆布尔闸 + 因子库秩均值合成」：
      · 单一指标会把「盈亏比 2.0 但年化略低」和「年化略高但盈亏比 0.9」排成一个顺序；
      · 闸只回答"过没过"，不回答"过得多好"，`stall` 与 SOTA 演进因此缺少梯度。
    RD-Agent 原版也不是单标量：它取 8 维指标（IC/ICIR/RankIC/RankICIR/ARR/IR/MDD/Sharpe）
    喂 **Linear Thompson bandit** 做探索（`rdagent/scenarios/qlib/proposal/bandit.py:36-49`），
    SOTA 由 LLM 在反馈里写 `Decision`。我们这边没有 bandit 预算，改用一个**显式、可复算、
    可回滚**的加权公式更合适（也便于报告里解释某个因子为什么排第一）。

    ## 公式（满分为 1，所有分项先 clip 到 [-1, 1] 再加权）

        base = 0.28·clip(price_net_ann / target_ann, -2, 1)     # 收益：纯价格腿年化
             + 0.20·clip(IC / ic_target, -1, 1)                 # **排序有效性**（横截面秩 IC 均值）
             + 0.12·clip(ICIR / icir_target, -1, 1)             # **排序稳定性**（IC 均值 / IC 标准差）
             + 0.12·clip((sharpe - 0.5) / 1.5, -1, 1)           # 风险调整
             + 0.10·clip((mdd_budget - |mdd|) / mdd_budget, -1, 1)  # 回撤预算内
             + 0.06·clip((payoff_price - 1.0) / 1.0, -1, 1)     # 盈亏比（老板要 >1.5）
             + 0.06·clip((win_rate_price - 0.5) / 0.2, -1, 1)   # 胜率（老板要 ≥60%）
             + 0.06·clip(1.0 - turnover_per_day / 1.0, 0, 1)    # 换手越省越好（上限 1/天）

    🔴 **IC/ICIR 是 2026-11-27 老板点名加进来的，合计权重 0.32 = 全公式最大一块**
    （原话：「IC，IR 的这个评分不应该放在评分体系里面吗？RD Agent 就是这么做的呀。
    直接算进最初始的评分体系里。并且它的权重应该不能太低的。」）。
    依据 = RD-Agent 原版的 bandit 指标集里 RankIC / RankICIR 各占一维
    （`rdagent/scenarios/qlib/proposal/bandit.py:36-49`），我们原来只有"排序后的组合收益"，
    等于**跳过了排序本身是否有效**：实测 1h 因子 `factor_r8_h3` 秩 IC = −0.011（t = −11.2）
    仍能靠滞回带持有期路径拿到 +2.43%/年，排名却是"第一" —— 这正是本条要堵的洞。

    硬闸：`gates` 里**任何一条为 False** ⇒ 分数**直接 0**（fail-closed，不给"接近合格"的部分分）。
    资金费腿**不进公式**（老板要求只对非资金费收益作要求），只在 `parts` 里报出来备查。

    返回 `{"score": float|None, "parts": {...}, "blocked": [闸名…]}`；
    **IC / ICIR 缺失或非有限值 ⇒ score=None**（它们已是评分核心项，缺了不许假装算得出分）。
    """
    def _f(key: str):
        v = sim.get(key)
        if not isinstance(v, (int, float)):
            return None
        v = float(v)
        return v if v == v and v not in (float("inf"), float("-inf")) else None

    pna, sh, po, wr = _f("price_net_ann"), _f("sharpe"), _f("payoff_price"), _f("win_rate_price")
    mdd, to = _f("mdd"), _f("turnover_per_day")
    ic, icir = _f("IC"), _f("ICIR")
    parts: dict[str, float | None] = {
        "price_net_ann": pna, "sharpe": sh, "payoff_price": po, "win_rate_price": wr,
        "mdd": mdd, "turnover_per_day": to, "IC": ic, "ICIR": icir,
        "funding_leg_ann": _f("funding_leg_ann"),
    }
    blocked = [k for k, v in (gates or {}).items() if v is False]
    if blocked:
        return {"score": 0.0, "parts": parts, "blocked": blocked}
    if None in (pna, sh, po, wr, mdd, to, ic, icir):
        return {"score": None, "parts": parts, "blocked": []}

    clip = lambda x, lo, hi: max(lo, min(hi, x))  # noqa: E731
    terms = {
        "收益": 0.28 * clip(pna / target_ann if target_ann else 0.0, -2.0, 1.0),
        "IC": 0.20 * clip(ic / ic_target if ic_target else 0.0, -1.0, 1.0),
        "ICIR": 0.12 * clip(icir / icir_target if icir_target else 0.0, -1.0, 1.0),
        "夏普": 0.12 * clip((sh - 0.5) / 1.5, -1.0, 1.0),
        "回撤": 0.10 * clip((mdd_budget - abs(mdd)) / mdd_budget, -1.0, 1.0),
        "盈亏比": 0.06 * clip((po - 1.0) / 1.0, -1.0, 1.0),
        "胜率": 0.06 * clip((wr - 0.5) / 0.2, -1.0, 1.0),
        "换手": 0.06 * clip(1.0 - to / 1.0, 0.0, 1.0),
    }
    parts.update(terms)
    return {"score": round(sum(terms.values()), 6), "parts": parts, "blocked": []}


def _rt_stats(rts: list, open_n: int = 0) -> dict:
    """逐回合（round-trip）统计：胜率 / 盈亏比 / 均盈亏（2026-11-26 加）。

    为什么需要：老板 2026-11-26 口径要求「盈亏比 > 1.5、基础胜率 ≥ 60%」，而原来的返回键只有
    逐 bar 组合收益，**算不出单笔胜负**。账本在 `_simulate_multi` 里按「单标的持仓区间」累计：
    持仓期每根 bar 累加该标的价格贡献 / 资金费贡献 / 成本分摊，出榜时结算一条。

    两套口径都给（报告必须分开写）：
      · **全成本**：`pnl = px + fd + cs`（价格腿 + 资金费 − 成本）
      · **纯价格腿**：`px + cs`（不含资金费）—— 老板要的「非资金费收益要求」用这组判。
    盈亏比 = 平均盈利 / |平均亏损|；某一侧没有样本 ⇒ `None`（**不编数**）。
    窗口末仍在场的持仓**不计入**（`rt_open` 单独报），避免把浮盈当已实现。
    """
    n = len(rts)
    if n == 0:
        return {"rt_n": 0, "rt_n_long": 0, "rt_n_short": 0, "rt_open": int(open_n),
                "win_rate": None, "payoff": None, "avg_win": None, "avg_loss": None,
                "win_rate_price": None, "payoff_price": None,
                "avg_win_price": None, "avg_loss_price": None}
    full = np.array([r["px"] + r["fd"] + r["cs"] for r in rts], dtype=float)
    pxo = np.array([r["px"] + r["cs"] for r in rts], dtype=float)

    def _one(x: "np.ndarray") -> dict:
        w, l = x[x > 0], x[x < 0]
        aw = float(w.mean()) if len(w) else None
        al = float(l.mean()) if len(l) else None
        pay = (aw / abs(al)) if (aw is not None and al not in (None, 0.0)) else None
        return {"win_rate": float(len(w) / len(x)), "avg_win": aw, "avg_loss": al, "payoff": pay}

    a, b = _one(full), _one(pxo)
    return {"rt_n": n,
            "rt_n_long": int(sum(1 for r in rts if r["side"] == "L")),
            "rt_n_short": int(sum(1 for r in rts if r["side"] == "S")),
            "rt_open": int(open_n),
            "win_rate": a["win_rate"], "payoff": a["payoff"],
            "avg_win": a["avg_win"], "avg_loss": a["avg_loss"],
            "win_rate_price": b["win_rate"], "payoff_price": b["payoff"],
            "avg_win_price": b["avg_win"], "avg_loss_price": b["avg_loss"]}


def _simulate_multi(factor: pd.Series, panel: pd.DataFrame, *, top_n: int,
                    bottom_n: int, exit_rank: int | None = None,
                    exit_rank_short: int | None = None, weight_mode: str = "equal",
                    taker_rate: float | None = None, slippage: float | None = None,
                    tradable=None, start: str = DEV_START, end: str = DEV_END,
                    min_names: int = MIN_CS, short_factor: pd.Series | None = None,
                    collect_targets: bool = False, hold_band: bool = True,
                    rebalance_bars: int | None = None,
                    flip_applied: bool = False,
                    leg_frac: float | None = None,
                    leg_min: int = 3) -> dict:
    """**多空 / 分层加权**版可交易模拟（2026-11-25 老板令：「下一步做成多空组合」）。

    ## 与 `simulate_strategy` 的关系

    `simulate_strategy` 是**纯多**：只做多前 `top_n` 名，权重各 `1/k`，总敞口 1.0。
    本函数加两个维度（纯多路径完全不受影响，因为 `simulate_strategy` 一字未改）：

      · **做空**（`bottom_n > 0`）：同时做空排名**最差**的 `bottom_n` 只
      · **分层加权**（`weight_mode="tiered"`）：每侧前 3 名各拿该侧的 30%，其余 70% 均分

    ## 三条口径约定（都要写进报告）

    1. **总敞口恒为 1.0**：多头合计 +0.5、空头合计 −0.5（`size_fraction = 0.5/top_n`
       与引擎对齐）。这样做多空**风险预算与纯多可比**，不会因为"多了一倍仓"而虚增收益。
    2. **多空组合 beta≈0** ⇒ `excess_ann = net_ann`（不再减同池等权）。
       纯多的超额要减基准（因为它是 beta 搬运工），多空本身就是 alpha，减基准会凭空引入暴露。
       🔴 **但「beta≈0」只是假设，必须实测**：R4.2 在 OOS（2025-01~2026-10）同池等权
       −23.71%/年、多空 +72.03%/年 ⇒ 它带着明显**负 beta**（做空腿在熊市里放大收益）。
       所以本函数**同时**给出 `beta_vs_pool`（对同池等权的日度 beta）与 `alpha_ann`
       （beta 中性化后的年化）—— 报告里两个都要写，只报 `net_ann` 会高估 alpha。
    3. **资金费按持仓符号**：`pnl_funding = −Σ(pos_i × funding_i)`。
       多头 pos>0、funding>0 ⇒ 付费；空头 pos<0、funding>0 ⇒ **收费**（这是多空的天然优势）。

    ## `short_factor`：空头腿的**独立分数**（2026-11-26 加）

    缺省 `None` = 老行为（空头腿 = 同一分数的最差 `bottom_n` 名），**逐位不变**。
    传入 `short_factor`（与 `factor` 同索引的 Series）时，**空头腿改用它排名**：
    分数**越大越该做空**（与多头相反，高=差）。这样多空两侧可以各有独立的经济含义，
    不必再靠「把多头分数取负」—— 多空种子 `seeds/crypto_xs_4h_ls_v1.md:73-74` 明令禁止那种写法。
    多头侧的 `min_names` 门槛只作用于多头分数（空头侧用自己的有效标的数）。

    ## 换仓节奏（2026-11-27 老板令，参数语义正本 = `simulate_strategy` docstring 的表）

    - `hold_band=True`（缺省）+ `rebalance_bars=None`（缺省）⇒ **老口径逐位不变**
      （每 bar 重排 + 滞回带 `top_n→exit_rank`）。
    - `hold_band=False` ⇒ 重排 bar 上目标 = 恰好前 `top_n` 名 / 后 `bottom_n` 名，无 keep 带。
    - `rebalance_bars=H` ⇒ 只在 `bar 序号 % H == 0` 重排；之间**股数不动**，权重随价格漂移
      （`w_i ← w_i·(1+r_i)/(1+net)`），换手/成本只在重排 bar 计；
      非重排 bar 的 `targets` 给出的是**漂移后的实际权重**（不是上次的重排目标）。
    - `rebalance_bars ≤ 0` ⇒ `ValueError`；`hold_band=None` ⇒ 按 `True`。
    - `flip_applied`：仅用于把 `simulate_strategy(auto_flip=True)` 的翻向标志回填进返回
      （直接调本函数时永远是 `False`；**本函数自己不做方向判定**）。
    """
    taker = TAKER_RATE if taker_rate is None else float(taker_rate)
    slip = SLIPPAGE if slippage is None else float(slippage)
    k = max(0, int(top_n))             # 0 = 不做多头（纯空模板，2026-11-28 加）
    m = max(0, int(bottom_n))          # m=0 ⇒ 纯多 + 分层加权（老板令「10 只改分层」）
    if k == 0 and m == 0:
        raise ValueError("top_n 与 bottom_n 不能同时为 0：两侧都没位就没有持仓")
    xr = (k if exit_rank is None else max(int(exit_rank), k)) if k else 0
    xrs = (m if exit_rank_short is None else max(int(exit_rank_short), m)) if m else 0
    # —— 10% 规则（2026-11-28 老板 m00374）：动态只数的校验，先于任何计算 fail-closed ——
    if leg_frac is not None:
        _lf = float(leg_frac)
        if not (0.0 < _lf <= 1.0):
            raise ValueError(f"leg_frac 必须 (0,1]（收到 {leg_frac}）")
        leg_frac, leg_min = _lf, max(1, int(leg_min))
    # —— 换仓节奏（2026-11-27）：直接调本函数也要 fail-closed ——
    if hold_band is None:
        hold_band = True
    if rebalance_bars is not None:
        _rb = int(rebalance_bars)
        if _rb <= 0:
            raise ValueError(
                f"rebalance_bars 必须 ≥1（收到 {rebalance_bars}）：0/负数会退化成"
                "「永不重排」，是口径错误而不是可选项")
        rebalance_bars = _rb
    keys = tuple(_SIM_KEYS) + ("mode", "n_short_med",
                               "beta_vs_pool", "alpha_ann", "bench_ann",
                               "rebalance_bars", "hold_band", "n_rebalances",
                               "flip_applied")
    empty = {kk: (0 if kk in ("n_bars", "n_days") else None) for kk in keys}
    empty["mode"] = "ls"
    empty["rebalance_bars"] = rebalance_bars
    empty["hold_band"] = bool(hold_band)
    empty["n_rebalances"] = 0
    empty["flip_applied"] = bool(flip_applied)
    empty["blowup"] = False                 # 无样本 ⇒ 没爆仓可判（缺值，不是 False 的读数）
    if leg_frac is not None:
        empty["leg_frac"] = float(leg_frac)
        empty["leg_min"] = int(leg_min)
        empty["n_leg_med"] = None
    if collect_targets:
        empty["targets"] = []
    close = _wide(panel, "$close").loc[start:end]
    if close.empty:
        return empty
    idx = close.index
    f = _factor_wide(factor).reindex(index=idx, columns=close.columns)
    fs = (_factor_wide(short_factor).reindex(index=idx, columns=close.columns)
          if short_factor is not None else None)
    if tradable is not None:
        keep_cols = [c for c in close.columns if c in set(tradable)]
        if not keep_cols:
            return empty
        close, f = close[keep_cols], f[keep_cols]
        if fs is not None:
            fs = fs[keep_cols]
    has_fund = "$funding_sum" in set(panel.columns)
    fund = (_wide(panel, "$funding_sum").loc[start:end].reindex(columns=close.columns)
            if has_fund else None)
    ret_next = close.shift(-1) / close - 1.0
    fund_next = fund.shift(-1) if fund is not None else None

    def _weights(n_side: int, side: float) -> list[float]:
        """单侧权重。**总敞口恒为 1.0**：多空（两侧都持仓）⇒ 每侧 0.5；单腿 ⇒ 全侧 1.0。

        tiered：该侧前 3 名合计拿 30%，其余 70% 均分（`exit_rank` 与 `top_n` 的
        关系决定了这能真正产生集中度，而不是均分换皮）。
        2026-11-28：`side` 由调用方按「本 bar 两侧是否都有位」算（纯空模板 k=0 ⇒ 空头侧 1.0）。
        """
        if n_side <= 0:
            return []
        if weight_mode != "tiered" or n_side <= 3:
            return [side / n_side] * n_side
        w_hi = side * 0.30 / 3.0
        w_lo = side * 0.70 / (n_side - 3)
        return [w_hi] * 3 + [w_lo] * (n_side - 3)

    held_l: list[str] = []
    held_s: list[str] = []
    prev_l: set[str] = set()
    prev_s: set[str] = set()
    rows: list = []
    #: `collect_targets=True` 时的目标组合流水：`[(bar, {code: weight})]`，
    #: 正=多、负=空、缺省=不在目标里（= 要平）。引擎侧评价拿它造决策（见 engine_eval）。
    targets: list = []
    #: 逐回合（round-trip）账本：`("L"|"S", code) -> {entry, w, px, fd, cs}`（2026-11-26 加）。
    #: 老板 2026-11-26 口径要求「盈亏比 > 1.5、基础胜率 ≥ 60%」⇒ 必须有逐回合 PnL，
    #: 而原来只有逐 bar 组合收益（算不出单笔胜负）。这里按「单标的持仓区间」计：
    #:   持仓期每根 bar 把该标的的价格贡献 / 资金费贡献 / 成本分摊累加到账本，
    #:   出榜（平仓）时结算成一条 round-trip。`px+cs` = 价格腿扣成本（不含资金费），
    #:   `px+fd+cs` = 该笔全成本净盈亏（资金费按持仓符号计入）。
    eps: dict = {}
    rts: list = []
    gross_l, net_l, price_l, fund_l, cost_l, turn_l, mkt_l = [], [], [], [], [], [], []
    nlong_l, nshort_l = [], []
    n_buy = n_sell = 0
    #: 换仓节奏（2026-11-27 老板令「取消滞回带，改半衰期换仓」）：
    #: `rebalance_bars=None` ⇒ 每根 bar 重排（**老口径，逐位不变**）；
    #: `=H` ⇒ 只在 `i_bar % H == 0` 重排，之间**股数不动**（权重随价格漂移，不拉回目标）。
    drift = rebalance_bars is not None
    #: 当前持仓权重（**含漂移**）：只有 drift 模式维护；老口径每 bar 从名字重算，不读它。
    cur_w: dict[str, float] = {}
    n_reb = 0
    for i_bar, d in enumerate(idx):
        s, px = f.loc[d], close.loc[d]
        ok = s.notna() & px.notna()
        s_ok = s[ok]
        enough = len(s_ok) >= min_names
        if not enough and not cur_w:
            continue                    # 老口径原样：样本不足 ⇒ 空仓、不记 bar
        # 重排时点：老口径每 bar；新口径每 H 根 bar。样本不足时无从重排 ⇒ 只能持有盯市
        # （**不能**像老口径那样整根跳过：持股不会因为因子缺值而消失，跳过会把 MDD 算轻）。
        decision = enough and (not drift or i_bar % rebalance_bars == 0)
        # ---- 决策 bar：重排目标（老口径的每一根 bar 都走这里，逐字不变）----
        if decision:
            n_reb += 1
            n_av = len(s_ok)
            r = s_ok.rank(ascending=False, method="average")
            # —— 10% 规则（2026-11-28 老板 m00374）：每侧只数按**本 bar 截面宽度**取整 ——
            # 传 leg_frac 时 k_u/m_u 逐 bar 变；不传时与老口径逐位相同（k_u=k 等）。
            if leg_frac is None:
                k_u, xr_u = k, xr
            else:
                k_u = (max(int(leg_min), int(round(leg_frac * n_av))) if k > 0 else 0)
                # 滞回带按原比例缩放（老口径 xr=2k 时仍是 2 倍带宽）
                xr_u = (max(k_u, int(round(xr * k_u / max(k, 1)))) if k_u else 0)
            # 多头侧：进 k、出 xr（滞回带）
            keep_l = ([] if not hold_band else
                      [c for c in held_l if c in r.index and r[c] <= xr_u])
            cand_l = [c for c in r[r <= k_u].index if c not in keep_l]
            new_l = keep_l + cand_l[:max(k_u - len(keep_l), 0)]
            # 空头侧：分数**越大越该做空**。独立分数时用它自己的排名与截面宽度，
            # 否则退回老行为（同一分数的最差 m 名，`r_s is r`）。
            #
            # 🔴 独立分数必须用 `ascending=True`（2026-11-26 修）：
            # 下面两条判据都是「排名**接近 n**」（`r_s[c] > n_av_s - m` / `> n_av_s - xrs`）。
            # `ascending=True` 时 rank 1 = 分数最低、rank n = 分数最高 ⇒「排名接近 n」= 分数最高的 m 只。
            # 写成 `ascending=False` 时这两条选中的是**分数最低**的 m 只 —— 与契约「越大越该做空」
            # 正相反：模型按契约写「分数高 = 该空」，回测却空在最不该空的名单上。
            # 实例：narrow-20261126-085947 前 16 条候选增量中位 −34%，多数是这条方向错误吃掉的。
            # `fs is None` 的老路径（镜像）一字未动。
            if fs is not None:
                s_sh = fs.loc[d]
                ok_sh = s_sh.notna() & px.notna()
                s_sh_ok = s_sh[ok_sh]
                r_s, n_av_s = (s_sh_ok.rank(ascending=True, method="average"),
                               len(s_sh_ok))
            else:
                r_s, n_av_s = r, n_av
            # 空头侧：进最差 m、出 xrs 外（对称滞回带）。`hold_band=False` ⇒ 无 keep 带。
            if leg_frac is None:
                m_u, xrs_u = m, xrs
            else:
                m_u = (max(int(leg_min), int(round(leg_frac * n_av_s))) if m > 0 else 0)
                xrs_u = (max(m_u, int(round(xrs * m_u / max(m, 1)))) if m_u else 0)
            keep_s = ([] if not hold_band else
                      [c for c in held_s if c in r_s.index and r_s[c] > n_av_s - xrs_u])
            cand_s = [c for c in r_s[r_s > n_av_s - m_u].index if c not in keep_s]
            new_s = keep_s + cand_s[:max(m_u - len(keep_s), 0)]
            # 不相交保护：分数并列时同一只可能同时落两端，多头优先
            new_s = [c for c in new_s if c not in set(new_l)]

            buys = [c for c in new_l if c not in prev_l]
            sells = [c for c in prev_l if c not in new_l]
            s_buys = [c for c in new_s if c not in prev_s]
            s_sells = [c for c in prev_s if c not in new_s]
            n_buy += len(buys) + len(s_buys)
            n_sell += len(sells) + len(s_sells)
            denom = max(k_u + m_u, 1)
            turn = (len(buys) + len(sells) + len(s_buys) + len(s_sells)) / denom
        else:
            # ---- 非重排 bar：**持有不动** ----
            # 目标 = 上一 bar 漂移后的实际权重（股数不变），无买卖、无换手、无成本。
            new_l, new_s = list(held_l), list(held_s)
            buys, sells, s_buys, s_sells = [], [], [], []
            turn = 0.0
        mkt = (float(ret_next.loc[d].reindex(s_ok.index).fillna(0.0).mean())
               if len(s_ok) else 0.0)

        pos: dict[str, float] = {}
        if decision:
            if leg_frac is None:
                # 老口径（逐位不变，判据 T1e）：静态看 bottom_n 是否 >0，不看本 bar 实际有没有空头
                _side = 0.5 if m > 0 else 1.0
            else:
                # 10% 规则：两侧本 bar 都有位 ⇒ 各 0.5；单腿（含纯空模板 k=0）⇒ 1.0
                _side = 0.5 if (bool(new_l) and bool(new_s)) else 1.0
            for c, w in zip(new_l, _weights(len(new_l), _side)):
                pos[c] = pos.get(c, 0.0) + w
            for c, w in zip(new_s, _weights(len(new_s), _side)):
                pos[c] = pos.get(c, 0.0) - w
            if drift:
                cur_w = dict(pos)      # 重排 bar：持仓拉回目标权重（成交只发生在这里）
        else:
            pos = dict(cur_w)          # 非重排 bar：股数不动 ⇒ 直接用漂移后的权重
        if pos:
            codes = list(pos)
            wv = np.array([pos[c] for c in codes], dtype=float)
            rn = ret_next.loc[d].reindex(codes).fillna(0.0).to_numpy(dtype=float)
            gross = float((wv * rn).sum())
            fin = 0.0
            if fund_next is not None:
                fv = fund_next.loc[d].reindex(codes).fillna(0.0).to_numpy(dtype=float)
                fin = float((wv * fv).sum())
        else:
            gross = fin = 0.0
        cost = turn * (taker + slip)
        net = gross - fin - cost
        # —— **股数不变** ⇒ 权重漂移（新口径；老口径 cur_w 恒空、不进这里）——
        # 下一根 bar 的持仓权重 `w ← w·(1+r)/(1+net)`：涨多的自动变大、跌多的自动变小，
        # 分母 (1+net) 是净值变化（含成本与资金费）⇒ 权重和不会被凭空放大。
        if drift and cur_w:
            _den = 1.0 + net
            if _den > 0.0:
                for _i, _c in enumerate(codes):
                    cur_w[_c] = cur_w[_c] * (1.0 + float(rn[_i])) / _den

        # —— 逐回合账本（2026-11-26）——
        # 新进榜 ⇒ 开一笔；本 bar 逐个标的累加三条腿；出榜 ⇒ 结算。
        for c in new_l:
            if ("L", c) not in eps:
                eps[("L", c)] = {"entry": d, "w": float(pos.get(c, 0.0)),
                                 "px": 0.0, "fd": 0.0, "cs": 0.0}
        for c in new_s:
            if ("S", c) not in eps:
                eps[("S", c)] = {"entry": d, "w": float(pos.get(c, 0.0)),
                                 "px": 0.0, "fd": 0.0, "cs": 0.0}
        if pos:
            _wsum = float(np.abs(wv).sum())
            _cshare = (np.abs(wv) / _wsum) * cost if _wsum > 0 else np.zeros_like(wv)
            for _i, _c in enumerate(codes):
                _px_i = float(wv[_i] * rn[_i])
                _fd_i = float(-(wv[_i] * fv[_i])) if fund_next is not None else 0.0
                _cs_i = float(-_cshare[_i])
                for _side in ("L", "S"):
                    _e = eps.get((_side, _c))
                    if _e is not None:
                        _e["px"] += _px_i
                        _e["fd"] += _fd_i
                        _e["cs"] += _cs_i
        for _c in sells:
            _e = eps.pop(("L", _c), None)
            if _e is not None:
                rts.append({**_e, "side": "L", "code": _c, "exit": d})
        for _c in s_sells:
            _e = eps.pop(("S", _c), None)
            if _e is not None:
                rts.append({**_e, "side": "S", "code": _c, "exit": d})

        rows.append(d)
        if collect_targets:
            targets.append((d, dict(pos)))
        gross_l.append(gross)
        net_l.append(net)
        price_l.append(gross)
        fund_l.append(-fin)
        cost_l.append(cost)
        turn_l.append(turn)
        mkt_l.append(mkt)
        nlong_l.append(len(new_l))
        nshort_l.append(len(new_s))
        held_l, prev_l = new_l, set(new_l)
        held_s, prev_s = new_s, set(new_s)

    if not rows:
        return empty
    didx = pd.DatetimeIndex(rows)
    day = didx.normalize()
    net_b = pd.Series(net_l, index=didx)
    gross_b = pd.Series(gross_l, index=didx)
    px_b = pd.Series(price_l, index=didx)
    fu_b = pd.Series(fund_l, index=didx)
    co_b = pd.Series(cost_l, index=didx)
    mk_b = pd.Series(mkt_l, index=didx)
    tr_b = pd.Series(turn_l, index=didx)

    def _daily(s: pd.Series) -> pd.Series:
        return (1.0 + s).groupby(day).prod() - 1.0

    dn, dg, dp, df_, dc, dm = (_daily(net_b), _daily(gross_b), _daily(px_b),
                               _daily(fu_b), _daily(co_b), _daily(mk_b))
    n_days = int(len(dn))
    if n_days == 0:
        return empty
    short_sample = n_days < SHORT_SAMPLE_DAYS
    eq = (1.0 + dn).cumprod()
    # 爆仓检测（2026-11-28 DEF-20261128-03）：权益 ≤0 ⇒ 几何年化不成立，年化族一律 None。
    blowup, blowup_bar = _blowup_of(eq)
    mdd = float((eq / eq.cummax() - 1.0).min())
    sd = float(dn.std(ddof=1)) if n_days > 1 else float("nan")
    sharpe = float(dn.mean() / sd * (365 ** 0.5)) if sd and sd > 0 else float("nan")
    _by_year = dn.groupby(dn.index.year).sum()
    _pos = _by_year[_by_year > 0]
    _pos_sum = float(_pos.sum()) if len(_pos) else 0.0
    # beta 与 beta 中性 alpha（2026-11-25 加）：
    # 「多空 beta≈0」是假设不是事实 —— 实测 R4.2 在 OOS 同池等权 −23.71%/年、
    # 多空 +72.03%/年 ⇒ 明显负 beta（做空腿熊市放大）。只报 net_ann 会把 beta 当 alpha。
    _db = dm  # 日度同池等权收益
    _net_ann = _ann_fin(dn, force_none=blowup)   # 爆仓 ⇒ None（口径不成立）
    beta_vs_pool = alpha_ann = bench_ann = None
    if len(_db) > 2 and float(_db.var(ddof=1)) > 0:
        _cov = float(pd.concat([dn, _db], axis=1).cov().iloc[0, 1])
        _var = float(_db.var(ddof=1))
        beta_vs_pool = _cov / _var
        bench_ann = _ann_fin(_db)
        alpha_ann = (None if (_net_ann is None or bench_ann is None)
                     else _net_ann - beta_vs_pool * bench_ann)
    out = {
        "net_ann": _net_ann, "gross_ann": _ann_fin(dg),
        # 多空 beta≈0 ⇒ 超额就是自身净收益（不减基准）
        "excess_ann": _net_ann,
        "mdd": mdd, "sharpe": sharpe,
        "price_leg_ann": _ann_fin(dp), "funding_leg_ann": _ann_fin(df_),
        "cost_leg_ann": _ann_fin(dc),
        # 纯价格腿（扣成本、**剔除资金费**）：老板 2026-11-26 的新挖掘要求按这条排/判，
        # 因为资金费 carry 已被证成独立的一族（`funding_carry`），不能拿它冒充价格 alpha。
        "price_net_ann": _ann_fin(dp - dc),
        # 判据基座（2026-11-28 老板令「四闸改成扣资金费」）：资金费只当成本、不当收益。
        **_gate_keys(dn, df_, blowup=blowup),
        **_rt_stats(rts, len(eps)),
        "turnover_per_bar": float(tr_b.mean()),
        "turnover_per_day": float(tr_b.groupby(day).sum().mean()),
        "n_bars": int(len(rows)), "n_days": n_days,
        "n_buy": int(n_buy), "n_sell": int(n_sell),
        "n_names_med": float(pd.Series(nlong_l).median()),
        "cost_rate": float(taker + slip),
        "short_sample": bool(short_sample),
        "ann_simple": float(dn.mean() * 365.0),
        "year_contrib": {int(k2): float(v) for k2, v in _by_year.items()},
        "year_contrib_max": (float(_pos.max()) / _pos_sum if _pos_sum > 0 else None),
        "mode": "ls",
        "n_short_med": float(pd.Series(nshort_l).median()),
        "beta_vs_pool": beta_vs_pool,
        "alpha_ann": alpha_ann,
        "bench_ann": bench_ann,
        # 2026-11-27 新增（只增不减）：把口径本身回报出来，报告不用猜这组读数怎么来的。
        "rebalance_bars": (None if rebalance_bars is None else int(rebalance_bars)),
        "hold_band": bool(hold_band),
        "n_rebalances": int(n_reb),
        "flip_applied": bool(flip_applied),
        "blowup": bool(blowup), "blowup_bar": blowup_bar,
    }
    if collect_targets:
        # 键只在开启时出现 ⇒ 缺省路径的返回键集合逐字不变（既有读数/对拍不动）。
        out["targets"] = targets
    if leg_frac is not None:
        # 10% 规则的口径自证（2026-11-28）：报告里要能看出"这批读数每侧几只"。
        _legs = [n for n in (list(nlong_l) + list(nshort_l)) if n > 0]
        out["leg_frac"] = float(leg_frac)
        out["leg_min"] = int(leg_min)
        out["n_leg_med"] = float(pd.Series(_legs).median()) if _legs else None
    return out


def _mk_panel(close_w: pd.DataFrame, fund_w: pd.DataFrame | None = None) -> pd.DataFrame:
    """合成面板（自检用）：宽表 → (instrument, datetime) MultiIndex 的 panel。"""
    parts = [close_w.stack().rename("$close")]
    if fund_w is not None:
        parts.append(fund_w.stack().rename("$funding_sum"))
    df = pd.concat(parts, axis=1)
    df.index.names = ["datetime", "instrument"]
    return df.swaplevel().sort_index()


def _to_factor(score_w: pd.DataFrame) -> pd.Series:
    s = score_w.stack().rename("factor")
    s.index.names = ["datetime", "instrument"]
    return s.swaplevel().sort_index()


def _sim_self_test() -> list[str]:
    """`simulate_strategy` 数学自检（每条判据都能变红）。

    造 4 标的 × 30 根 bar 的合成面板：close 恒定（无价格收益）、funding 恒 0，
    这样**任何收益都只能来自因子选择或成本**，期望值可以手算。
    """
    import numpy as np

    fails: list[str] = []
    n_bar, n_sym = 30, 4
    t = pd.date_range("2021-01-01", periods=n_bar, freq="h")
    syms = [f"S{i}" for i in range(n_sym)]
    flat = pd.DataFrame(1.0, index=t, columns=syms)
    zero_f = pd.DataFrame(0.0, index=t, columns=syms)
    panel = _mk_panel(flat, zero_f)

    def run(score_w, **kw):
        return simulate_strategy(_to_factor(score_w), panel,
                                 start="2021-01-01", end="2021-01-31",
                                 min_names=2, **kw)

    # ① 恒定因子 ⇒ 第一根建仓后零换手、零成本（只有首 bar 的建仓成本）
    const = pd.DataFrame({s: float(i) for i, s in enumerate(syms)}, index=t)
    m = run(const, top_n=2, exit_rank=2)
    if m["n_buy"] != 2 or m["n_sell"] != 0:
        fails.append(f"① 恒定因子应 n_buy=2/n_sell=0，实得 {m['n_buy']}/{m['n_sell']}")
    if m["net_ann"] is None or abs(m["net_ann"]) < 1e-12:
        fails.append(f"① close 恒定 ⇒ 净收益应恰为负成本，实得 {m['net_ann']}")
    if m["turnover_per_bar"] is None or abs(m["turnover_per_bar"] - 2 / 2 / n_bar) > 1e-9:
        fails.append(f"① 总换手应只有首 bar 的 2/2，均摊后 "
                     f"{2 / 2 / n_bar:.6f}，实得 {m['turnover_per_bar']}")

    # ② 因子每根 bar 完全反转 ⇒ 每 bar 全换（买 2 卖 2）
    flip = pd.DataFrame(
        {s: np.where(np.arange(n_bar) % 2 == 0, float(i), -float(i))
         for i, s in enumerate(syms)}, index=t)
    m2 = run(flip, top_n=2, exit_rank=2)
    if m2["n_buy"] < 2 * (n_bar // 2) or m2["n_sell"] < 2 * (n_bar // 2):
        fails.append(f"② 翻转因子买卖次数应≥{2 * (n_bar // 2)}，实得 {m2['n_buy']}/{m2['n_sell']}")

    # ③ 滞回带必须降换手（exit_rank 加大 ⇒ 换手不增）
    m3 = run(flip, top_n=2, exit_rank=4)
    if m3["n_sell"] > m2["n_sell"]:
        fails.append(f"③ 滞回带应降换手：exit_rank=4 卖出 {m3['n_sell']} "
                     f"> 无滞回带 {m2['n_sell']}")

    # ④ 成本腿必须为正，且**费率归零时恰为 0**（证明成本确实由费率驱动，不是编出来的数）
    if not (m2["cost_leg_ann"] is not None and m2["cost_leg_ann"] > 0):
        fails.append(f"④ 成本腿应为正（成本额），实得 {m2['cost_leg_ann']}")
    m2f = run(flip, top_n=2, exit_rank=2, taker_rate=0.0, slippage=0.0)
    if m2f["cost_leg_ann"] is None or abs(m2f["cost_leg_ann"]) > 1e-9:
        fails.append(f"④ 费率归零时成本腿应恰为 0，实得 {m2f['cost_leg_ann']}")
    if m2f["net_ann"] is None or abs(m2f["net_ann"]) > 1e-9:
        fails.append(f"④ 费率归零 + close 恒定 ⇒ 净收益应为 0，实得 {m2f['net_ann']}")

    # ⑤ 完美因子（score = 下一根 bar 收益的排名）⇒ 毛收益为正；反向 ⇒ 为负
    rng = np.random.default_rng(7)
    px = pd.DataFrame(1.0 + np.cumsum(rng.normal(0, 0.01, (n_bar, n_sym)), axis=0),
                      index=t, columns=syms)
    panel_px = _mk_panel(px, zero_f)
    nxt = (px.shift(-1) / px - 1.0)
    m5 = simulate_strategy(_to_factor(nxt), panel_px, start="2021-01-01",
                           end="2021-01-31", min_names=2, top_n=2, exit_rank=2)
    m6 = simulate_strategy(_to_factor(-nxt), panel_px, start="2021-01-01",
                           end="2021-01-31", min_names=2, top_n=2, exit_rank=2)
    if not (m5["gross_ann"] is not None and m6["gross_ann"] is not None):
        fails.append("⑤ 完美因子/反向因子毛收益读数缺失")
    elif not (m5["gross_ann"] > 0 > m6["gross_ann"]):
        fails.append(f"⑤ 完美因子毛应>0、反向应<0，实得 {m5['gross_ann']:.4f}/{m6['gross_ann']:.4f}")

    # ⑥ exit_rank < top_n 必须被纠正（不许静默产生"反滞回带"）
    m7 = run(const, top_n=2, exit_rank=1)
    if m7["n_buy"] != 2:
        fails.append(f"⑥ exit_rank<top_n 应被抬到 top_n，实得 n_buy={m7['n_buy']}")

    # ===== 多空 / 分层（2026-11-25 老板令「下一步做成多空组合」「10 只改分层加权」） =====
    # ⑦ 多空首 bar 必须同时建多 k 只与空 m 只（总敞口 1.0 的设计能被执行）
    m8 = run(const, top_n=2, bottom_n=2, exit_rank=2, exit_rank_short=2)
    if m8.get("n_buy") != 4:
        fails.append(f"⑦ 多空首 bar 应建 4 笔（2 多 + 2 空），实得 {m8.get('n_buy')}")
    if m8.get("n_short_med") != 2.0:
        fails.append(f"⑦ 空头持仓数应为 2，实得 {m8.get('n_short_med')}")
    if m8.get("mode") != "ls":
        fails.append(f"⑦ mode 应标 ls，实得 {m8.get('mode')!r}")
    # close 恒定 ⇒ 毛收益恰为 0（多空两侧互相抵消，不会凭空造收益）
    if m8.get("gross_ann") is None or abs(m8["gross_ann"]) > 1e-9:
        fails.append(f"⑦ close 恒定 ⇒ 多空毛收益应恰为 0，实得 {m8.get('gross_ann')}")

    # ⑧ 资金费符号：做多低费率、做空高费率 ⇒ 多空应**净收**资金费
    #    （这条能变红：把 `-fin` 写成 `+fin` 就会变负）
    f_w = pd.DataFrame({"S0": 0.0001, "S1": 0.0001, "S2": 0.001, "S3": 0.001}, index=t)
    panel_f8 = _mk_panel(flat, f_w)
    rank_f = pd.DataFrame({s: float(n_sym - i) for i, s in enumerate(syms)}, index=t)
    m9 = simulate_strategy(_to_factor(rank_f), panel_f8, start="2021-01-01",
                           end="2021-01-31", min_names=2, top_n=2, bottom_n=2,
                           exit_rank=2, exit_rank_short=2)
    if not (m9.get("funding_leg_ann") is not None and m9["funding_leg_ann"] > 0):
        fails.append(f"⑧ 做多低费率+做空高费率应净收资金费（funding 腿>0），"
                     f"实得 {m9.get('funding_leg_ann')}")
    # 纯多对照：同样面板下纯多必须**付费**（funding 腿 < 0）——两条路径符号一致性
    m9b = simulate_strategy(_to_factor(rank_f), panel_f8, start="2021-01-01",
                            end="2021-01-31", min_names=2, top_n=2, exit_rank=2)
    if not (m9b.get("funding_leg_ann") is not None and m9b["funding_leg_ann"] < 0):
        fails.append(f"⑧ 纯多同面板应付费（funding 腿<0），实得 {m9b.get('funding_leg_ann')}")

    # ⑨ 分层加权：top_n=5（>3 才触发分层）、让「排名第 4、5 名」上涨
    #    ⇒ tiered 给它俩各 0.35（5 只里后 2 名分 70%），equal 只给 0.2 ⇒ 应高约 1.75×
    px9 = pd.DataFrame(1.0, index=t, columns=syms)
    px9["S3"] = (1.0 + 0.0001) ** np.arange(n_bar)     # 第 4 名涨
    px9["S4"] = (1.0 + 0.0001) ** np.arange(n_bar)     # 第 5 名涨
    panel9 = _mk_panel(px9, zero_f)
    rank9 = pd.DataFrame({s: float(5 - i) for i, s in enumerate(syms)}, index=t)
    f9 = _to_factor(rank9)
    eq9 = simulate_strategy(f9, panel9, start="2021-01-01", end="2021-01-31",
                            min_names=2, top_n=5, exit_rank=5, weight_mode="equal")
    ti9 = simulate_strategy(f9, panel9, start="2021-01-01", end="2021-01-31",
                            min_names=2, top_n=5, exit_rank=5, weight_mode="tiered")
    if not (eq9.get("gross_ann") is not None and ti9.get("gross_ann") is not None):
        fails.append("⑨ 分层/等权毛收益读数缺失")
    elif not (ti9["gross_ann"] > eq9["gross_ann"] * 1.2):
        fails.append(f"⑨ 前 3 名涨时 tiered 应显著高于 equal（>1.2×），"
                     f"实得 tiered={ti9['gross_ann']:.6f} equal={eq9['gross_ann']:.6f}")
    return fails


def self_test() -> int:
    """缺陷6 回归锁：持有期 h 必须单一注入（H_MAIN/H_ALT），不得有第二处写死。

    2026-11-23 事故：`_oracle.py:50` 曾写死 `h=1`，而 1h 面板终验用 H_MAIN=24
    ⇒ agent 自验看 1 根、终验看 24 根，反馈与评分对不上。已修为 h=eval_core.H_MAIN。
    本检查让"再写死第二处 h"能变红（可证伪），守护原生栈口径一致性。
    """
    import re
    from pathlib import Path

    fails: list[str] = []
    here = Path(__file__).resolve().parent

    # ① _oracle.py 自验必须走 eval_core.H_MAIN，不得出现字面 h=1 / h=24
    oracle_src = (here / "_oracle.py").read_text(encoding="utf-8")
    if "eval_core.H_MAIN" not in oracle_src:
        fails.append("_oracle.py 未引用 eval_core.H_MAIN（自验持有期可能被写死）")
    # 只看实际调用 _stats 那一行，避免注释里的 h=1 说明误报
    for line in oracle_src.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if "_stats(" in line and re.search(r"\bh\s*=\s*(1|5|24|120)\b", line):
            fails.append(f"_oracle.py 的 _stats 调用写死 h：{stripped}")

    # ② eval_core.evaluate_factor 必须引用 H_MAIN/H_ALT，而非字面 h=1/5
    self_src = Path(__file__).read_text(encoding="utf-8")
    ev_block = self_src.split("def evaluate_factor", 1)[-1].split("def decompose_factor", 1)[0]
    if "h=H_MAIN" not in ev_block or "h=H_ALT" not in ev_block:
        fails.append("evaluate_factor 未用 H_MAIN/H_ALT 注入持有期")
    if re.search(r"_stats\([^)]*h\s*=\s*(1|5)\b", ev_block):
        fails.append("evaluate_factor 出现字面 h=1/h=5（应走 H_MAIN/H_ALT）")

    # ③ decompose_factor / cost_sensitivity 的 h 默认回退到 H_MAIN
    for fn in ("decompose_factor", "cost_sensitivity"):
        block = self_src.split(f"def {fn}", 1)[-1]
        if "h = H_MAIN if h is None else h" not in block[:400]:
            fails.append(f"{fn} 的 h 默认未回退到 H_MAIN")

    # ④ simulate_strategy（可交易口径）的数学自检
    fails.extend(_sim_self_test())

    if fails:
        print("❌ eval self_test FAIL:")
        for f in fails:
            print("  -", f)
        return 1
    print("✅ eval self_test PASS：h 单一注入（H_MAIN/H_ALT），无第二处写死")
    return 0


if __name__ == "__main__":
    import sys as _sys

    _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(_sys.argv) > 1 and _sys.argv[1] == "--self-test":
        raise SystemExit(self_test())
    print("eval_core: 因子评价核心；用法 --self-test 运行持有期单一注入检查")
