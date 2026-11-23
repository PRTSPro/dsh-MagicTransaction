# -*- coding: utf-8 -*-
"""研究工场 · 候选因子去重（缺陷4，2026-11-23）。

问题（实跑铁证）：横截面 1h 一轮 gate 判出 3 个"候选"，但逐 bar 横截面 Spearman
高达 0.93/0.92/0.97 —— 全是同一个 funding carry 因子的换皮。oos_gate.judge
逐因子独立判，无候选间相关性去重 ⇒ 系统性高估"发现了几个东西"。

设计（只分组、不改判据）：
  - 两两相关：横截面 = 逐 datetime 的 rank 相关均值（"马甲"正确刻度）；
    时序 = 全样本池化 Spearman。
  - CORR_DUP=0.90：相关 >= 阈值的因子归为一组（贪心，代表 = 组内首个）。
  - 输出 dup_of / is_representative / n_unique_candidates，**只标注，不改 G1~G4**。
    judge 的四门判定一字不动（去重不是放宽也不是收紧守门，是计数口径修正）。
  - 与 verdict 正交：淘汰/观察因子不参与"候选去重"计数（它们本就不算发现），
    但去重分组仍覆盖所有参与评价的因子，供报告披露。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

CORR_DUP = 0.90


def _dt_col(df: pd.DataFrame) -> str:
    for cand in ("datetime", "date", "time"):
        if cand in df.columns:
            return cand
    # MultiIndex 未命名时按位置取最后一列（本仓因子约定 instrument,datetime）
    return df.columns[1] if len(df.columns) >= 4 else df.columns[-1]


def cross_section_corr(a: pd.Series, b: pd.Series) -> float:
    """逐 bar 横截面 Spearman 的均值（与过程脚本 _corr_check.py 同刻度）。"""
    df = pd.concat([a.rename("_a"), b.rename("_b")], axis=1).reset_index()
    dt = _dt_col(df)
    df["_ra"] = df.groupby(dt)["_a"].rank()
    df["_rb"] = df.groupby(dt)["_b"].rank()
    cm = df.groupby(dt)[["_ra", "_rb"]].corr()
    r = cm.xs("_ra", level=1)["_rb"].replace([np.inf, -np.inf], np.nan).dropna()
    return float(r.mean()) if len(r) else float("nan")


def timeseries_corr(a: pd.Series, b: pd.Series) -> float:
    """全样本池化 Spearman（时序赛道用；横截面因子也可粗判）。"""
    df = pd.concat([a.rename("_a"), b.rename("_b")], axis=1).dropna()
    if len(df) < 3:
        return float("nan")
    return float(df["_a"].rank().corr(df["_b"].rank()))


def corr_matrix(values: dict[str, pd.Series], mode: str = "cross_section") -> pd.DataFrame:
    fn = cross_section_corr if mode == "cross_section" else timeseries_corr
    names = list(values)
    mat = pd.DataFrame(np.eye(len(names)), index=names, columns=names)
    for i, x in enumerate(names):
        for y in names[i + 1:]:
            r = fn(values[x], values[y])
            mat.loc[x, y] = mat.loc[y, x] = r
    return mat


def group_duplicates(values: dict[str, pd.Series], mode: str = "cross_section",
                     threshold: float = CORR_DUP) -> dict:
    """贪心分组：相关 >= threshold 的因子归入同一"机制组"，代表 = 组内首个。

    返回 {groups, dup_of, representatives, corr, threshold, mode}。
    """
    mat = corr_matrix(values, mode)
    names = list(values)
    groups: list[list[str]] = []
    for name in names:
        placed = False
        for g in groups:
            rep = g[0]
            r = mat.loc[name, rep]
            if pd.notna(r) and r >= threshold:
                g.append(name)
                placed = True
                break
        if not placed:
            groups.append([name])
    dup_of = {}
    for g in groups:
        for name in g[1:]:
            dup_of[name] = g[0]
    return {
        "groups": groups,
        "dup_of": dup_of,
        "representatives": [g[0] for g in groups],
        "corr": {f"{x}|{y}": (None if pd.isna(mat.loc[x, y]) else float(mat.loc[x, y]))
                 for i, x in enumerate(names) for y in names[i + 1:]},
        "threshold": threshold,
        "mode": mode,
    }


def apply_to_verdicts(records: list[dict], values: dict[str, pd.Series],
                      mode: str = "cross_section") -> tuple[list[dict], dict]:
    """给 verdicts 记录加 dup_of / is_representative，返回 (records, report)。

    n_unique_candidates = 候选里去掉马甲后的独立机制数（老板要的"到底发现几个"）。
    """
    by_factor = {r["factor"]: r for r in records}
    active = [n for n in values if n in by_factor]
    grouped = group_duplicates({n: values[n] for n in active}, mode)
    for name in active:
        rec = by_factor[name]
        dup = grouped["dup_of"].get(name)
        rec["dup_of"] = dup
        rec["is_representative"] = dup is None
    candidates = [n for n in active if by_factor[n]["verdict"]["verdict"] == "候选"]
    unique_candidates = [n for n in candidates if by_factor[n]["is_representative"]]
    report = {
        "mode": mode, "threshold": CORR_DUP,
        "n_factors": len(active),
        "n_candidates_raw": len(candidates),
        "n_unique_candidates": len(unique_candidates),
        "unique_candidates": unique_candidates,
        "groups": grouped["groups"],
        "corr": grouped["corr"],
    }
    return records, report


def self_test() -> int:
    """合成数据证明去重能红：2 个高相关 + 1 个独立 ⇒ 3 因子归 2 组。"""
    idx = pd.MultiIndex.from_product(
        [["A", "B", "C", "D", "E"], pd.date_range("2025-01-01", periods=30, freq="D")],
        names=["instrument", "datetime"])
    rng = np.random.default_rng(42)
    base = pd.Series(rng.normal(size=len(idx)), index=idx)
    vals = {
        "factor_r1.py": base,
        "factor_r2.py": base * 0.8 + pd.Series(rng.normal(scale=0.05, size=len(idx)), index=idx),
        "factor_r3.py": pd.Series(rng.normal(size=len(idx)), index=idx),
    }
    grouped = group_duplicates(vals, "timeseries")
    ok = len(grouped["groups"]) == 2 and grouped["dup_of"].get("factor_r2.py") == "factor_r1.py"
    print(("✓ " if ok else "✗ ") + f"去重分组: groups={grouped['groups']} dup_of={grouped['dup_of']}")
    recs = [{"factor": n, "verdict": {"verdict": "候选"}} for n in vals]
    _, rep = apply_to_verdicts(recs, vals, "timeseries")
    ok2 = rep["n_candidates_raw"] == 3 and rep["n_unique_candidates"] == 2
    print(("✓ " if ok2 else "✗ ") + f"候选去重: raw={rep['n_candidates_raw']} unique={rep['n_unique_candidates']}")
    print("SELFTEST:", "PASS" if (ok and ok2) else "FAIL")
    return 0 if (ok and ok2) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="研究工场 · 候选去重")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
