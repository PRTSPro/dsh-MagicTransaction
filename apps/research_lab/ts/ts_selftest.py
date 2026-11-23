# -*- coding: utf-8 -*-
"""时序多空栈 · 契约自检（不花 OpenCode 钱，红了先自检全绿再开跑）。

四控（任务书⑤；任何一条红了就 abort）：
  正控 —— 拿未来收益当敞口（作弊，零成本单独验信号口径）⇒ 必须 3/3 且 held-out PASS
  负控 —— 把种子敞口整体循环平移半样本（保留形状/换手，只毁掉与收益的对齐）⇒ 必须不得分高于参照、不过任何段
  零控 —— 常数敞口（±0.5、1.0）⇒ 必须 0/3
  结构控 —— 面板 MultiIndex(instrument,datetime) / 单标的(确定性堵死横截面) / 行数 / 列齐 / 覆盖

种子因子 = LSR 台阶反转（内联自 multi_runner5；本栈自包含不 import 历史资产）。
用法：
  python ts_selftest.py                       # 用默认时序面板（多币 280 标的）
  python ts_selftest.py --syms 30             # 只取前 30 标的（快速烟测）
永远不写生产台账、不改 apps/。
"""
from __future__ import annotations

import argparse
import sys

import numpy as np
import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import ts_core_eval as T

# 关键列：单标的时序多空因子需要价格/LSR/OI/taker/资金费 + 已算分位
REQUIRED_COLS = ("$open", "$high", "$low", "$close", "$volume", "$qv",
                 "$lsr_pct", "$oi_pct", "$taker_ls_pct", "$fund")


def _ok(name: str, cond: bool, detail: str = "") -> bool:
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
    return cond


def make_seed(panel: pd.DataFrame) -> pd.DataFrame:
    """LSR 台阶反转种子（内联 multi_runner5 口径，对拍用同一因子）。"""
    lsr = T.to_wide(panel, "$lsr_pct")
    atr = T.to_wide(panel, "$atr14") * T.to_wide(panel, "$close")
    close = T.to_wide(panel, "$close")
    out_e = pd.DataFrame(index=lsr.index, columns=lsr.columns, dtype=float)
    for c in lsr.columns:
        x = lsr[c].to_numpy(float)
        a = atr[c].to_numpy(float)
        px = close[c].to_numpy(float)
        pos = 0; cd = 0; bars = 0; entry = 0.0; res = np.zeros(len(x))
        for i in range(len(x)):
            if pos == 0 and cd == 0 and np.isfinite(x[i]):
                if x[i] >= 0.90:
                    pos = -1; entry = px[i]; bars = 0
                elif x[i] <= 0.10:
                    pos = 1; entry = px[i]; bars = 0
            if pos != 0:
                bars += 1
                if pos > 0:
                    hit = (px[i] <= entry - 3.5 * a[i]) or (bars >= 72) or (bars >= 6 and x[i] >= 0.45)
                else:
                    hit = (px[i] >= entry + 3.5 * a[i]) or (bars >= 72) or (bars >= 6 and x[i] <= 0.55)
                if hit:
                    pos = 0; bars = 0; cd = 24
            elif cd > 0:
                cd -= 1
            res[i] = pos * 0.75
        out_e[c] = res
    S = (lsr - 0.5).abs()
    df = pd.DataFrame({"exposure": out_e.stack(), "score": S.stack()})
    df.index.names = ["datetime", "instrument"]
    return df.swaplevel().sort_index()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel", default=T.DEFAULT_PANEL)
    ap.add_argument("--syms", type=int, default=None, help="只取前 N 标的（快速烟测）")
    ap.add_argument("--perm-n", type=int, default=3, help="置换次数（自检求快，默认3）")
    a = ap.parse_args()

    T.PERM_N = a.perm_n
    allok = True

    print("=" * 78)
    print("结构控：面板结构 / 单标的 / 行数 / 列齐")
    print("=" * 78)
    panel = T.load_panel(a.panel)
    if a.syms:
        syms = list(panel.index.get_level_values(0).unique())[:a.syms]
        panel = panel[panel.index.get_level_values(0).isin(syms)].copy()
    idx = panel.index
    n_sym = idx.get_level_values(0).nunique()
    print(f"  面板 {len(panel):,} 行 / {n_sym} 标的 / "
          f"{idx.get_level_values(1).min()} ~ {idx.get_level_values(1).max()}")
    allok &= _ok("MultiIndex(instrument, datetime)",
                 isinstance(idx, pd.MultiIndex) and list(idx.names) == ["instrument", "datetime"])
    allok &= _ok("面板行数 > MIN_BARS", len(panel) > T.MIN_BARS, f"{len(panel):,}")
    for c in REQUIRED_COLS:
        allok &= _ok(f"列 {c} 存在且覆盖 >50%", c in panel.columns and panel[c].notna().mean() > 0.5,
                     f"覆盖 {panel[c].notna().mean():.1%}" if c in panel.columns else "缺列")

    # 单标的门：抽一个标的，确认子面板只有 1 个 instrument（从数据结构上堵死横截面）
    one = panel[panel.index.get_level_values(0) == idx.get_level_values(0)[0]]
    allok &= _ok("单标的子面板仅 1 个 instrument（堵死横截面）",
                 one.index.get_level_values(0).nunique() == 1,
                 f"{one.index.get_level_values(0).nunique()}")

    seed = make_seed(panel)
    print()
    print("=" * 78)
    print("负控基准：参照种子读数")
    print("=" * 78)
    m_ref, _ = T.evaluate_factor(seed, panel)
    print(f"  种子: TS_score={m_ref['TS_score']:.1f} / 过段 {m_ref['TS_pass_seg']}/3 / "
          f"年化 {m_ref['TS_ann']:+.2%} / MDD {m_ref['TS_mdd']:.2%} / "
          f"敞口 {m_ref['TS_expo_mean']:.2f}× / 换手 {m_ref['TS_turnover']:.0f} / "
          f"DD改善 {m_ref['TS_dd_ratio']:.2f}×")

    print()
    print("=" * 78)
    print("① 正控：未来收益当敞口（作弊，零成本）⇒ 必须 3/3 且 held-out PASS")
    print("=" * 78)
    r = T.forward_ret(panel)
    cheat = pd.DataFrame({"exposure": np.sign(r).stack(), "score": r.abs().stack()})
    cheat.index.names = ["datetime", "instrument"]
    cheat = cheat.swaplevel().sort_index()
    m_cheat, _ = T.evaluate_factor(cheat, panel, cost=0.0)
    print(f"  作弊(0成本): TS_score={m_cheat['TS_score']:.1f} / 过段 {m_cheat['TS_pass_seg']}/3 / "
          f"年化 {m_cheat['TS_ann']:+.1%} / held-out {m_cheat['TS_holdout_note']}")
    allok &= _ok("作弊因子 3/3", int(m_cheat["TS_pass_seg"]) == 3, f"{m_cheat['TS_pass_seg']}/3")
    allok &= _ok("作弊因子 held-out PASS", int(m_cheat["TS_holdout_pass"]) == 1)

    print()
    print("=" * 78)
    print("② 负控：循环平移半样本（保留形状换手，毁掉对齐）⇒ 不得分高于参照且 0/3 段")
    print("=" * 78)
    half = len(seed) // 2
    sh = seed.copy()
    sh["exposure"] = np.roll(seed["exposure"].to_numpy(), half)
    sh["score"] = np.roll(seed["score"].to_numpy(), half)
    m_sh, _ = T.evaluate_factor(sh, panel)
    print(f"  平移: TS_score={m_sh['TS_score']:.1f} / 过段 {m_sh['TS_pass_seg']}/3 / "
          f"年化 {m_sh['TS_ann']:+.2%} / DD改善 {m_sh['TS_dd_ratio']:.2f}×")
    allok &= _ok("负控得分不高于参照", float(m_sh["TS_score"]) <= float(m_ref["TS_score"]) + 1e-9,
                 f"{m_sh['TS_score']:.1f} vs {m_ref['TS_score']:.1f}")
    allok &= _ok("负控不得通过任何段", int(m_sh["TS_pass_seg"]) == 0, f"{m_sh['TS_pass_seg']}/3")

    print()
    print("=" * 78)
    print("③ 零控：常数敞口（±0.5、1.0）⇒ 必须 0/3")
    print("=" * 78)
    for val in (0.5, -0.5, 1.0):
        df = pd.DataFrame({"exposure": val, "score": 1.0}, index=panel.index)
        m0, _ = T.evaluate_factor(df, panel)
        allok &= _ok(f"常数 {val:+.1f} 必须 0/3", int(m0["TS_pass_seg"]) == 0,
                     f"{m0['TS_pass_seg']}/3 score={m0['TS_score']:.1f}")

    print()
    print("=" * 78)
    print(f"RESULT: {'ALL PASS' if allok else 'FAILED'}")
    print("=" * 78)
    return 0 if allok else 1


if __name__ == "__main__":
    raise SystemExit(main())
