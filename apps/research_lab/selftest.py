# -*- coding: utf-8 -*-
"""研究工场 · 评价器自检（**容器内**跑，不调 LLM、不花钱）。

判据全部可红：
  ① 反转因子 `-ret1` 应给正 IC（> 0.02）；动量 `+ret1` 应给负 IC（< −0.02），两值近似互为反号；
  ② 随机因子 IC ≈ 0（|IC| < 0.01）；
  ③ 契约：`exp.result` 的 Series 名必须是 `"0"`，且 5 个键齐全（三个 IMPORTANT_METRICS +
     两个 without_cost）；
  ④ 对齐不变性（2026-11-18 事故回归）：把因子 Series 的 instrument 顺序打乱后重算，
     IC 必须**逐位相同** —— 若有人把 `_stats` 改回 `np.corrcoef(x, y)` 的位置对齐写法，这条立刻红。

用法（容器内，cwd = run 目录，其中 git_ignore_folder/... 有面板）：
    python /workspace/selftest.py [--panel <h5 路径>]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, "/workspace")
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from crypto_runner import baseline_metrics, evaluate_factor, load_panel  # noqa: E402

REQUIRED_KEYS = (
    "IC",
    "1day.excess_return_with_cost.annualized_return",
    "1day.excess_return_with_cost.max_drawdown",
    "1day.excess_return_without_cost.annualized_return",
    "1day.excess_return_without_cost.max_drawdown",
)


def to_series(wide: pd.DataFrame) -> pd.Series:
    s = wide.stack()
    s.index = pd.MultiIndex.from_arrays(
        [pd.to_datetime(s.index.get_level_values(0)), s.index.get_level_values(1).astype(str)],
        names=["datetime", "instrument"],
    )
    return s.sort_index()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel", default=None, help="面板 h5；留空 = rdagent 默认 data_folder")
    ap.add_argument("--strict", action="store_true", help="额外要求 ① 的 IC 量级（默认只查方向）")
    args = ap.parse_args()

    panel = load_panel(args.panel)
    close = panel["$close"].unstack("instrument").sort_index()
    ret1 = close.pct_change(fill_method=None)

    rev = to_series(-ret1)
    mom = to_series(ret1)
    rng = np.random.default_rng(7)
    noise = to_series(pd.DataFrame(rng.standard_normal(ret1.shape), index=ret1.index, columns=ret1.columns))

    rows, texts = {}, {}
    for name, s in (("reversal(-1d)", rev), ("momentum(+1d)", mom), ("noise", noise)):
        met, txt = evaluate_factor(s.dropna(), panel)
        rows[name], texts[name] = met, txt
        print(f"\n--- {name} ---\n{txt}")

    base = baseline_metrics(panel)
    print("\n--- baseline ---\n" + base.to_string())

    rev_ic = float(rows["reversal(-1d)"]["IC"])
    mom_ic = float(rows["momentum(+1d)"]["IC"])
    noise_ic = float(rows["noise"]["IC"])
    print(f"\nIC: reversal={rev_ic:.4f} momentum={mom_ic:.4f} noise={noise_ic:.4f}")

    fails: list[str] = []
    if not (rev_ic > 0.02):
        fails.append(f"反转因子 IC 应 > 0.02，实得 {rev_ic:.4f}")
    if not (mom_ic < -0.02):
        fails.append(f"动量因子 IC 应 < -0.02，实得 {mom_ic:.4f}")
    if not (abs(rev_ic + mom_ic) < 0.005):
        fails.append(f"两因子不互为反号：{rev_ic:.4f} vs {mom_ic:.4f}")
    if not (abs(noise_ic) < 0.01):
        fails.append(f"随机因子 IC 应接近 0，实得 {noise_ic:.4f}")

    # ③ 契约
    if rows["reversal(-1d)"].name != "0":
        fails.append(f"指标 Series 的 name 必须是 '0'，实得 {rows['reversal(-1d)'].name!r}")
    for k in REQUIRED_KEYS:
        if k not in rows["reversal(-1d)"].index:
            fails.append(f"缺 IMPORTANT_METRICS 键：{k}")
        if k not in base.index:
            fails.append(f"baseline 缺键：{k}")

    # ④ 对齐不变性：打乱 instrument 顺序后 IC 必须不变（守护 np.corrcoef 位置对齐事故）
    sub = rev.dropna()
    shuffled = sub.sample(frac=1.0, random_state=11)
    print(f"\n[对齐测试] 原序 {len(sub):,} 行 → 打乱后 {len(shuffled):,} 行；逐元素相等="
          f"{sub.sort_index().equals(shuffled.sort_index())}")
    met_sh, _ = evaluate_factor(shuffled, panel)
    d = abs(float(met_sh["IC"]) - rev_ic)
    print(f"[对齐测试] IC 原序={rev_ic:.6f} 打乱={float(met_sh['IC']):.6f} 差={d:.2e}")
    if d > 1e-9:
        fails.append(
            f"对齐不变性破坏：打乱 instrument 顺序后 IC 变化 {d:.2e}（>{1e-9}）"
            "—— 八成是有人把 _stats 改回 np.corrcoef 的位置对齐写法"
        )

    if fails:
        print("\n❌ 自检失败：")
        for f in fails:
            print("  -", f)
        return 1
    print("\n✅ 自检通过：方向正确、随机无偏、契约键齐全、对齐不变")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
