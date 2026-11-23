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
DEV_START, DEV_END = "2021-01-01", "2024-12-31"
OOS_START, OOS_END = "2025-01-01", "2026-10-31"
MIN_CS = 20


def load_panel(path: str | Path) -> pd.DataFrame:
    df = pd.read_parquet(path)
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
           decompose: bool = False) -> dict:
    """评价单窗口统计。

    decompose=False（默认）：返回 12 键，与 crypto_runner 原版逐位一致（native_parity 对拍）。
    decompose=True：额外返回价格腿/funding 腿/交易费的拆解键（缺陷7，2026-11-23）。
                    🔴 默认键集合绝不增加，否则 native_parity._maxdiff 的 set 断言必红。
    """
    close = _wide(panel, "$close")
    fwd = close.shift(-h) / close - 1.0
    fw = _wide(panel, "$funding_sum")
    fwd_fund = fw[::-1].rolling(h, min_periods=1).sum()[::-1].shift(-1)
    f = _factor_wide(factor)
    idx = close.loc[start:end].index
    f, fwd, fwd_fund = f.reindex(idx), fwd.reindex(idx), fwd_fund.reindex(idx)
    cost_day = 2 * TAKER_RATE * 0.5 * 1.0 / h
    ics, q_rets, n_used, used_days = [], [], [], []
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
        used_days.append(d)
    if not ics:
        return {"IC": float("nan"), "n_days": 0, "coverage": 0.0}
    ic = pd.Series(ics)
    ic_std = float(ic.std(ddof=1)) if len(ic) > 1 else float("nan")
    icir = float(ic.mean() / ic_std) if ic_std and ic_std > 0 else float("nan")
    gross_l, net_l, price_l, funding_l = [], [], [], []
    for r, fn in q_rets:
        if 4 in r.index and 0 in r.index:
            # 默认表达式逐字不动（native_parity 逐位一致）；只额外累积两条腿供 decompose 自证。
            gross_l.append(0.5 * (r[4] - r[0]) / h)
            net_l.append((0.5 * (r[4] - r[0]) + 0.5 * (fn[0] - fn[4])) / h - cost_day)
            price_l.append(0.5 * (r[4] - r[0]) / h)
            funding_l.append(0.5 * (fn[0] - fn[4]) / h)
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
    if decompose:
        # 三腿各自几何年化（各自复利，仅展示方向与量级）：
        #   🔴 三腿几何年化之和 ≠ 净年化（复利非线性），不可相加当净；
        #   真正可证伪的自证 = 逐日恒等式 price + funding - cost == net（严格，能变红）。
        def _geo_ann(daily) -> float:
            d = pd.Series(daily, dtype=float)
            if len(d) == 0:
                return float("nan")
            return float((1 + d).cumprod().iloc[-1] ** (BARS_YEAR / len(d)) - 1)

        identity_maxerr = max((abs(net_l[i] - (price_l[i] + funding_l[i] - cost_day))
                               for i in range(len(net_l))), default=0.0)
        result.update({
            "leg_price_ann": _geo_ann(price_l),        # 价格腿（r4−r0）
            "leg_funding_ann": _geo_ann(funding_l),    # funding 腿（fn0−fn4，正=吃到 carry）
            "leg_cost_ann": float((1 - cost_day) ** BARS_YEAR - 1),  # 交易费年化拖累（负）
            "leg_daily_identity_maxerr": float(identity_maxerr),     # 逐日严格自证，应<=1e-12
        })
    return result


def evaluate_factor(factor: pd.Series, panel: pd.DataFrame) -> tuple[pd.Series, str]:
    # h=H_MAIN/H_ALT 默认 1/5（日频，逐位不变）；1h 面板由环境变量切到 24/120（≈1/5 天）。
    # 下游键名保留 h1/h5 字样（oos_gate / native_parity 按此读取），仅代表主/对照持有期。
    dev = _stats(factor, panel, DEV_START, DEV_END, h=H_MAIN)
    oos = _stats(factor, panel, OOS_START, OOS_END, h=H_MAIN)
    dev5 = _stats(factor, panel, DEV_START, DEV_END, h=H_ALT)
    oos5 = _stats(factor, panel, OOS_START, OOS_END, h=H_ALT)
    met = {
        "IC": dev.get("IC", float("nan")),
        "1day.excess_return_with_cost.annualized_return": dev.get("L/S_net_ann", float("nan")),
        "1day.excess_return_with_cost.max_drawdown": dev.get("L/S_net_mdd", float("nan")),
        "1day.excess_return_without_cost.annualized_return": dev.get("L/S_gross_ann", float("nan")),
        "1day.excess_return_without_cost.max_drawdown": dev.get("L/S_gross_mdd", float("nan")),
        "LS_gross_ann(dev,h1)": dev.get("L/S_gross_ann", float("nan")),
        "LS_net_ann(dev,h1)": dev.get("L/S_net_ann", float("nan")),
        "LS_gross_ann(dev,h5)": dev5.get("L/S_gross_ann", float("nan")),
        "LS_net_ann(dev,h5)": dev5.get("L/S_net_ann", float("nan")),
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
        "ICIR(oos)": oos.get("ICIR", float("nan")),
    }
    stdout = (
        f"[dev {DEV_START}~{DEV_END}] IC(h1)={met['IC']:.4f} ICIR={met['ICIR(dev)']:.3f} "
        f"t={met['IC_t(dev)']:.2f} days={met['days(dev)']} mono={met['quantile_mono(dev)']:.2f}\n"
        f"[dev h1] gross={met['LS_gross_ann(dev,h1)']:.2%} → net={met['LS_net_ann(dev,h1)']:.2%}\n"
        f"[dev h5] IC={met['IC(dev,h5)']:.4f} gross={met['LS_gross_ann(dev,h5)']:.2%} → net={met['LS_net_ann(dev,h5)']:.2%}\n"
        f"[oos] IC(h1)={met['IC(oos)']:.4f} net h1={met['LS_net_ann(oos,h1)']:.2%}"
    )
    return pd.Series(met, name="0"), stdout


# ── 缺陷7/8：收益构成自证 + 成本敏感性（独立函数，默认评价契约一字不动）──────────
MAKER_RATE = 0.0002   # Binance USD-M VIP0 maker 挂单费率 0.02%（对照用，非主判据）
                      # 官方费率表 https://www.binance.me/zh-CN/support/faq/detail/360033544231
MAKER_TAKER_BLEND = 0.25  # 对照情景：25% 成交按 maker、75% 按 taker（carry 被动建仓假设）


def decompose_factor(factor: pd.Series, panel: pd.DataFrame,
                     start: str = DEV_START, end: str = DEV_END, h: int | None = None) -> dict:
    """缺陷7：输出价格腿/funding 腿/交易费拆解 + 逐日恒等式自证（可证伪）。

    用在交付报告，取代"只报一个净年化让人读源码猜方向"。不影响 evaluate_factor。
    """
    h = H_MAIN if h is None else h
    d = _stats(factor, panel, start, end, h=h, decompose=True)
    return {
        "window": f"{start}~{end}", "h": h,
        "net_ann": d.get("L/S_net_ann"),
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
