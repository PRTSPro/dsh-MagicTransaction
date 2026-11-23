# -*- coding: utf-8 -*-
"""研究工场 · 自建 Runner：用我们自己的口径评价因子，**不跑 qlib**。

契约（rdagent 1.0.0 源码实测，改动前先读 `.agents\\docs\\研究工场.md` §3）：
- `develop(exp) -> exp`；返回的 `exp.result` 必须是 `pd.Series(..., name="0")`
  （官方 `feedback.py::process_results` 用 `rename(columns={"0": ...})`，name 不对就 KeyError）。
- Series 必须同时含 **5 个键**：`IC` / `1day.excess_return_with_cost.annualized_return` /
  `...max_drawdown` / `1day.excess_return_without_cost.annualized_return` / `...max_drawdown`
  （后两个被官方 `prompts.yaml` 直接 `.loc`，缺了 `UndefinedError`）。
- `exp.based_experiments[-1].result` 会被当 SOTA 基线 ⇒ 空实验（baseline）也要给读数。

评价口径（加密永续，日频横截面）：
- 标签：t 日收盘建仓、t+h 日收盘平仓（`close.shift(-h)/close - 1`）；不含未来信息。
- IC：每日横截面 Spearman(factor, fwd_ret)，当日有效样本 ≥ `MIN_CS`。
- 组合：每日因子值分 5 档等权，多 Q5 / 空 Q1，**总敞口 1.0**（各腿 0.5）。
- 成本：taker 5bp/边（`crates\\sim_core\\src\\crypto.rs::TAKER_RATE`）；h=1 全换 ≈ 18%/年，h=5 ≈ 3.6%/年。
- 资金费：按 `$funding_sum` 多空两腿差结算（多头付、空头收），逐符号对齐到持有日。
- 窗口：dev 2021-01-01~2024-12-31（供 RD-Agent 迭代），OOS 2025-01-01~2026-10-31（不参与拟合）。

⚠️ 2026-11-18 事故：`np.corrcoef(x, y)` 是**按位置**算的，因子宽表与价格宽表列序不同时会
静默给出假 IC（同一向量 +0.0452 vs −0.0009）。本文件一律「先按标签对齐再算」（见 `_stats`），
**不要**改回位置对齐的写法。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from rdagent.components.coder.factor_coder.config import FACTOR_COSTEER_SETTINGS
from rdagent.scenarios.qlib.developer.factor_runner import QlibFactorRunner
from rdagent.scenarios.qlib.developer.utils import process_factor_data
from rdagent.scenarios.qlib.experiment.factor_experiment import QlibFactorExperiment

TAKER_RATE = 0.0005          # crates/sim_core/src/crypto.rs TAKER_RATE
DEV_START, DEV_END = "2021-01-01", "2024-12-31"
OOS_START, OOS_END = "2025-01-01", "2026-10-31"
MIN_CS = 20                  # 每日最少有效标的数


# ------------------------------------------------------------------ panel
def load_panel(path: str | Path | None = None) -> pd.DataFrame:
    """读面板 h5；默认取 rdagent 的 data_folder（等价 run 目录下 git_ignore_folder/...）。"""
    path = Path(path) if path else Path(FACTOR_COSTEER_SETTINGS.data_folder) / "daily_pv.h5"
    if not path.exists():
        raise FileNotFoundError(f"面板不存在：{path}（先跑 cli.py panel + h5）")
    df = pd.read_hdf(path, key="data")
    return normalize_panel(df)


def normalize_panel(df: pd.DataFrame) -> pd.DataFrame:
    df.index = pd.MultiIndex.from_arrays(
        [df.index.get_level_values(0).astype(str), pd.to_datetime(df.index.get_level_values(1))],
        names=["instrument", "datetime"],
    )
    return df.sort_index()


def load_factor_h5(path: str | Path) -> pd.Series:
    """读模型写出的因子值（`result.h5`，key="data"），返回带标签的 Series。"""
    s = pd.read_hdf(path, key="data")
    if isinstance(s, pd.DataFrame):
        s = s.iloc[:, 0]
    names = list(s.index.names)
    if names == ["datetime", "instrument"]:
        s = s.swaplevel().sort_index()
    s.index = pd.MultiIndex.from_arrays(
        [s.index.get_level_values(0).astype(str), pd.to_datetime(s.index.get_level_values(1))],
        names=["instrument", "datetime"],
    )
    return s.sort_index()


def _wide(panel: pd.DataFrame, col: str) -> pd.DataFrame:
    return panel[col].unstack("instrument").sort_index()


# --------------------------------------------------------------- evaluate
def _factor_wide(s: pd.Series) -> pd.DataFrame:
    """因子 Series（MultiIndex: datetime × instrument，顺序不定）→ 宽表 index=日期。"""
    if not isinstance(s.index, pd.MultiIndex):
        raise TypeError(f"因子索引不是 MultiIndex：{s.index[:3]}")
    if list(s.index.names) == ["instrument", "datetime"]:
        s = s.swaplevel().sort_index()
    return s.unstack("instrument").sort_index()


def _stats(factor: pd.Series, panel: pd.DataFrame, start: str, end: str, h: int = 1) -> dict:
    """h = 持有天数。h=1 每日全换（成本 5bp/日）；h=5 每 5 日换（成本 1bp/日，重叠口径）。"""
    close = _wide(panel, "$close")
    fwd = close.shift(-h) / close - 1.0
    fw = _wide(panel, "$funding_sum")
    fwd_fund = fw[::-1].rolling(h, min_periods=1).sum()[::-1].shift(-1)  # t+1..t+h 的资金费之和

    f = _factor_wide(factor)
    idx = close.loc[start:end].index
    f, fwd, fwd_fund = f.reindex(idx), fwd.reindex(idx), fwd_fund.reindex(idx)
    cost_day = 2 * TAKER_RATE * 0.5 * 1.0 / h  # 双腿名义 1.0，全换一次 5bp，摊到 h 天

    ics, q_rets, n_used, used_days = [], [], [], []
    for d in idx:
        x, y = f.loc[d], fwd.loc[d]
        # 🔴 必须按标签对齐：np.corrcoef 按位置算，列序不同会静默给假 IC（2026-11-18 实测）。
        pair = pd.concat([x.rename("f"), y.rename("y")], axis=1, join="inner").dropna()
        if len(pair) < MIN_CS:
            continue
        if pair["f"].nunique() < 3 or pair["y"].nunique() < 3:
            continue
        ic = float(pair["f"].rank().corr(pair["y"].rank()))
        if ic != ic:  # NaN（某侧常数）
            continue
        ics.append(ic)
        n_used.append(int(len(pair)))
        # 🔴 必须显式定序：`rank(method="first")` 对**并列因子值**按行序打散，多空腿成员会随
        # 标的遍历顺序漂移（IC 用 average rank 不敏感，只有 LS_gross/LS_net 会漂）。
        # 2026-11-18 实测：同一因子把行序倒转，`LS_gross_ann` 0.407787 → 0.387044（−2.07e-02，
        # 415/1461 天变）。回归 = 工作区\研究工场_时序赛道_20261118\repro_tie_order.py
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

    gross_l, net_l = [], []
    for r, fn in q_rets:
        if 4 in r.index and 0 in r.index:
            gross_l.append(0.5 * (r[4] - r[0]) / h)
            net_l.append((0.5 * (r[4] - r[0]) + 0.5 * (fn[0] - fn[4])) / h - cost_day)
    gross = pd.Series(gross_l, index=pd.DatetimeIndex(used_days))
    net = pd.Series(net_l, index=pd.DatetimeIndex(used_days))
    eq = (1 + net).cumprod()
    mdd = float((eq / eq.cummax() - 1).min())
    ann = float(eq.iloc[-1] ** (365 / max(len(net), 1)) - 1)
    gross_ann = float((1 + gross).cumprod().iloc[-1] ** (365 / max(len(gross), 1)) - 1)
    geq = (1 + gross).cumprod()
    gross_mdd = float((geq / geq.cummax() - 1).min())
    sharpe = float(net.mean() / net.std(ddof=1) * np.sqrt(365)) if net.std(ddof=1) > 0 else float("nan")

    q_means = []
    for k in range(5):
        vals = [r[k] for r, _ in q_rets if k in r.index]
        q_means.append(float(np.mean(vals)) if vals else float("nan"))
    mono = float(np.corrcoef(np.arange(5), q_means)[0, 1]) if not any(np.isnan(q_means)) else float("nan")

    return {
        "IC": float(ic.mean()),
        "ICIR": icir,
        "IC_t": float(icir * np.sqrt(len(ic))) if np.isfinite(icir) else float("nan"),
        "IC_pos": float((ic > 0).mean()),
        "L/S_gross_ann": gross_ann,
        "L/S_gross_mdd": gross_mdd,
        "L/S_net_ann": ann,
        "L/S_net_sharpe": sharpe,
        "L/S_net_mdd": mdd,
        "quantile_mono": mono,
        "n_days": int(len(ic)),
        "coverage": float(len(ic) / max(len(idx), 1)),
        "n_inst_med": int(np.median(n_used)) if n_used else 0,
    }


def evaluate_factor(factor: pd.Series, panel: pd.DataFrame) -> tuple[pd.Series, str]:
    dev = _stats(factor, panel, DEV_START, DEV_END, h=1)
    oos = _stats(factor, panel, OOS_START, OOS_END, h=1)
    dev5 = _stats(factor, panel, DEV_START, DEV_END, h=5)
    oos5 = _stats(factor, panel, OOS_START, OOS_END, h=5)
    met = {
        # --- 三个必须键（官方 feedback 会 loc 它们），口径 = 每日换手、扣成本 ---
        "IC": dev.get("IC", float("nan")),
        "1day.excess_return_with_cost.annualized_return": dev.get("L/S_net_ann", float("nan")),
        "1day.excess_return_with_cost.max_drawdown": dev.get("L/S_net_mdd", float("nan")),
        # --- 官方 prompts.yaml 还会 loc 这两个「无成本」键，缺了会 UndefinedError ---
        "1day.excess_return_without_cost.annualized_return": dev.get("L/S_gross_ann", float("nan")),
        "1day.excess_return_without_cost.max_drawdown": dev.get("L/S_gross_mdd", float("nan")),
        # --- 成本拆解：毛 vs 净（区分「方向对但换手太高」与「纯噪声」）---
        "LS_gross_ann(dev,h1)": dev.get("L/S_gross_ann", float("nan")),
        "LS_net_ann(dev,h1)": dev.get("L/S_net_ann", float("nan")),
        "LS_gross_ann(dev,h5)": dev5.get("L/S_gross_ann", float("nan")),
        "LS_net_ann(dev,h5)": dev5.get("L/S_net_ann", float("nan")),
        "IC(dev,h5)": dev5.get("IC", float("nan")),
        # --- 稳健性 ---
        "ICIR(dev)": dev.get("ICIR", float("nan")),
        "IC_t(dev)": dev.get("IC_t", float("nan")),
        "IC_pos(dev)": dev.get("IC_pos", float("nan")),
        "LS_sharpe(dev)": dev.get("L/S_net_sharpe", float("nan")),
        "quantile_mono(dev)": dev.get("quantile_mono", float("nan")),
        "days(dev)": dev.get("n_days", 0),
        # 覆盖面：因子值覆盖 dev 窗口的比例（<0.9 说明因子实现只算了一段，读数不可信）
        "cov(dev)": dev.get("coverage", 0.0),
        "cov(oos)": oos.get("coverage", 0.0),
        "IC(oos)": oos.get("IC", float("nan")),
        "LS_net_ann(oos,h1)": oos.get("L/S_net_ann", float("nan")),
        "LS_net_ann(oos,h5)": oos5.get("L/S_net_ann", float("nan")),
        "ICIR(oos)": oos.get("ICIR", float("nan")),
    }
    g5 = met["LS_gross_ann(dev,h5)"]
    stdout = (
        f"[dev {DEV_START}~{DEV_END}] IC(h1)={met['IC']:.4f} ICIR={met['ICIR(dev)']:.3f} "
        f"t={met['IC_t(dev)']:.2f} days={met['days(dev)']} mono={met['quantile_mono(dev)']:.2f}\n"
        f"[dev h1 每日换手] gross ann={met['LS_gross_ann(dev,h1)']:.2%} → net ann={met['LS_net_ann(dev,h1)']:.2%}"
        f"（成本约 18%/年，5bp/日）\n"
        f"[dev h5 五天换手] IC={met['IC(dev,h5)']:.4f} gross ann={g5:.2%} → net ann={met['LS_net_ann(dev,h5)']:.2%}"
        f"（成本约 3.6%/年，1bp/日）\n"
        f"[oos {OOS_START}~{OOS_END}] IC(h1)={met['IC(oos)']:.4f} ICIR={met['ICIR(oos)']:.3f} "
        f"net ann h1={met['LS_net_ann(oos,h1)']:.2%} h5={met['LS_net_ann(oos,h5)']:.2%}"
    )
    return pd.Series(met, name="0"), stdout


def baseline_metrics(panel: pd.DataFrame) -> pd.Series:
    """空实验（baseline）读数：不承诺 alpha，只给市场自身刻度，供 feedback 对照。"""
    close = _wide(panel, "$close")
    ret = close.pct_change(fill_method=None).loc[DEV_START:DEV_END]
    ew = ret.mean(axis=1).dropna()
    eq = (1 + ew).cumprod()
    met = {
        "IC": 0.0,
        "1day.excess_return_with_cost.annualized_return": 0.0,
        "1day.excess_return_with_cost.max_drawdown": float((eq / eq.cummax() - 1).min()) if len(eq) else 0.0,
        "1day.excess_return_without_cost.annualized_return": 0.0,
        "1day.excess_return_without_cost.max_drawdown": 0.0,
        "LS_gross_ann(dev,h1)": 0.0,
        "LS_net_ann(dev,h1)": 0.0,
        "LS_gross_ann(dev,h5)": 0.0,
        "LS_net_ann(dev,h5)": 0.0,
        "IC(dev,h5)": 0.0,
        "ICIR(dev)": 0.0,
        "IC_t(dev)": 0.0,
        "IC_pos(dev)": 0.0,
        "LS_sharpe(dev)": 0.0,
        "quantile_mono(dev)": 0.0,
        "days(dev)": int(len(ew)),
        "IC(oos)": 0.0,
        "LS_net_ann(oos,h1)": 0.0,
        "LS_net_ann(oos,h5)": 0.0,
        "ICIR(oos)": 0.0,
        "cov(dev)": 1.0,
        "cov(oos)": 1.0,
    }
    return pd.Series(met, name="0")


def _log_eval(records: list[dict], exp) -> None:
    """把评价读数写成 JSONL（报告只依赖它，不依赖 rdagent 内部 pickle）。"""
    import json
    import os

    path = os.environ.get("RUNNER_LEDGER", "runner_metrics.jsonl")
    hypo = getattr(getattr(exp, "hypothesis", None), "hypothesis", None)
    try:
        with open(path, "a", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps({"hypothesis": hypo, "metrics": r}, ensure_ascii=False, default=str) + "\n")
    except Exception as e:  # 记账失败不能阻断 loop
        print(f"[runner] 写账本失败: {e}", flush=True)


class CryptoRankRunner(QlibFactorRunner):
    """替换官方 QlibFactorRunner：不跑 qlib，用自家面板口径评价。"""

    def develop(self, exp: QlibFactorExperiment) -> QlibFactorExperiment:
        if exp.result is not None:
            return exp
        panel = load_panel()

        # baseline：空实验（第一轮 based_experiments 里的占位）
        if not exp.sub_tasks and not exp.base_feature_codes:
            exp.result = baseline_metrics(panel)
            exp.stdout = "[baseline] 市场等权刻度（无因子）"
            print(exp.stdout, flush=True)
            return exp

        factor_df = process_factor_data(exp)
        if factor_df is None or factor_df.empty:
            raise RuntimeError("因子执行后没有产出任何数据")
        print(f"[runner] 因子矩阵 {factor_df.shape}，列={list(factor_df.columns)[:6]}", flush=True)

        results, texts = [], []
        for col in factor_df.columns:
            s = factor_df[col].dropna()
            if s.empty:
                continue
            met, txt = evaluate_factor(s, panel)
            met["factor_name"] = str(col)
            results.append(met)
            texts.append(f"### {col}\n{txt}\n")

        if not results:  # 全空也要给 feedback 一个能读的 Series
            met = baseline_metrics(panel)
            met["factor_name"] = "none"
            exp.result, exp.stdout = met, "所有因子产出为空"
            return exp

        best = max(results, key=lambda m: (abs(m.get("IC", 0.0)), m.get("ICIR(dev)", 0.0)))
        # 🔴 可红判据：最优因子 dev 覆盖面 <90% ⇒ 因子实现只算了一段（典型成因：读了 debug 子集面板
        # / 硬编码文件名 / 链接残留），读数不可采信，必须显式喊出来。
        if best.get("cov(dev)", 0.0) < 0.9:
            print(
                f"[runner][WARN] 覆盖面不足：{best.get('factor_name')} 只覆盖 dev 的 "
                f"{best.get('cov(dev)', 0.0):.1%}（days={best.get('days(dev)')}）"
                f"，读数不可直接采信 —— 查面板落位（daily_pv*.h5）与 debug 窗口",
                flush=True,
            )
        _log_eval([r.to_dict() for r in results], exp)
        exp.result = best
        exp.stdout = "\n".join(texts) + f"\n[best] {best['factor_name']} IC={best['IC']:.4f}"
        print(exp.stdout, flush=True)
        return exp
