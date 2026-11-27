# -*- coding: utf-8 -*-
r"""10% 规则（`leg_frac` 动态只数）与纯空模板（`top_n=0`）回归 —— 2026-11-28 点3。

老板口径（m00374）：「持仓因子的持仓数量不能是五个，应该根据总可交易标的的 10% 来进行分配，
比如有一百个可交易标的，每个因子就应该持有 10 个；如果是多空，那就多头持有五个，空头持有五个」。
老板 m00415：「模板的持仓按总可交易标的的 10% 分配，多空就是各 5%」。

判据要点（都能变红）：
  L1 `leg_frac=0.10` ⇒ 每侧只数 = `max(leg_min, round(0.10 × 本 bar 有效标的数))`，**逐 bar 变**；
  L2 截面窄时吃 `leg_min` 地板（不是拍 3，是 floor）；
  L3 `top_n=0` + `leg_frac` ⇒ **纯空模板**（多头 0 只、空头 >0、总敞口仍 1.0）；
  L4 参数守卫 fail-closed（`leg_frac` ∉ (0,1]、两侧都为 0、直接调 `_simulate_multi` 同样拒）；
  L5 不传 `leg_frac` ⇒ 返回键里**没有** `leg_frac`/`n_leg_med`（老调用方键集合逐字不变）；
  L6 两条腿都用**自己**的截面宽度（独立空头分数时 ≤ 多头宽度 ⇒ 空头只数可不同）；
  L7 权重侧：两侧都有位 ⇒ 各 0.5（|权重| 合计 1.0），单腿 ⇒ 1.0。

跑法：`E:\A-data\.venv\Scripts\python.exe apps\research_lab\tests\test_leg_frac.py`
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import eval_core as EC  # noqa: E402

PASS = FAIL = 0


def ck(name: str, cond: bool, msg: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}" + (f"  {msg}" if msg else ""))
    else:
        FAIL += 1
        print(f"[FAIL] {name}  {msg}")


def make_panel(n_inst: int = 40, n_bar: int = 120, seed: int = 11,
               drop_tail: int = 0) -> pd.DataFrame:
    """合成 1h 面板；`drop_tail>0` ⇒ 后 1/3 bar 里只留前 `n_inst-drop_tail` 只（造截面宽度变化）。"""
    rng = np.random.default_rng(seed)
    frames = []
    for i in range(n_inst):
        code = f"C{i:02d}USDT"
        close = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.01, n_bar)))
        dt = pd.date_range("2023-01-01", periods=n_bar, freq="1h")
        df = pd.DataFrame({"instrument": code, "datetime": dt, "$close": close,
                           "$funding_sum": rng.normal(0.0, 0.001, n_bar)})
        if drop_tail and i >= n_inst - drop_tail:
            cut = n_bar // 3
            df.loc[df.index[cut:], "$close"] = np.nan      # 后段缺价 ⇒ 不可交易
        frames.append(df)
    return pd.concat(frames, ignore_index=True).set_index(
        ["instrument", "datetime"]).sort_index()


def factor_rev(panel: pd.DataFrame, w: int = 6) -> pd.Series:
    c = panel["$close"].unstack("instrument")
    st = (-(c / c.shift(w) - 1.0)).stack()
    st.index = st.index.swaplevel(0, 1)
    return st.sort_index().reindex(panel.index)


def legs_from_targets(targets) -> list[int]:
    """从 targets 流水里取每个重排 bar 的「多头只数」「空头只数」。"""
    out = []
    for _bar, pos in targets:
        n_l = sum(1 for w in pos.values() if w > 0)
        n_s = sum(1 for w in pos.values() if w < 0)
        out.append((n_l, n_s))
    return out


def main() -> int:
    panel = make_panel()
    s = factor_rev(panel)
    win = dict(start="2023-01-01", end="2023-12-31")

    # ---- L1 10% 规则：每侧 = round(0.10 × 宽度) ---------------------------
    r = EC.simulate_strategy(s, panel, top_n=99, bottom_n=0, weight_mode="equal",
                             hold_band=False, leg_frac=0.10, leg_min=3,
                             collect_targets=True, auto_flip=True, **win)
    ck("L1 传 leg_frac ⇒ 返回里带口径自证键",
       r.get("leg_frac") == 0.10 and r.get("n_leg_med") is not None,
       f"leg_frac={r.get('leg_frac')} n_leg_med={r.get('n_leg_med')}")
    exp = max(3, int(round(0.10 * 40)))
    ck(f"L1b 40 只面板 ⇒ 每侧 {exp} 只（不是 top_n=99、也不是旧的 5）",
       r.get("n_leg_med") == float(exp), f"n_leg_med={r.get('n_leg_med')} 期望 {exp}")
    tl = legs_from_targets(r.get("targets") or [])
    ck("L1c 纯多模板：每 bar 多头 3~5 只、空头恒 0",
       bool(tl) and all(3 <= a <= 5 for a, _b in tl) and all(b == 0 for _a, b in tl),
       f"前几 bar={tl[:3]}")

    # ---- L2 leg_min 地板 -------------------------------------------------
    narrow = make_panel(n_inst=20, n_bar=60, seed=13)     # 0.05×20 = 1 ⇒ 吃地板 3
    s2 = factor_rev(narrow)
    r2 = EC.simulate_strategy(s2, narrow, top_n=10, bottom_n=10, weight_mode="equal",
                              hold_band=False, leg_frac=0.05, leg_min=3,
                              collect_targets=True, **win)
    tl2 = legs_from_targets(r2.get("targets") or [])
    ck("L2 截面窄 ⇒ 抬到 leg_min=3（两侧各 3）",
       bool(tl2) and all(a == 3 and b == 3 for a, b in tl2), f"前几 bar={tl2[:3]}")
    r2b = EC.simulate_strategy(s2, narrow, top_n=10, bottom_n=10, weight_mode="equal",
                               hold_band=False, leg_frac=0.05, leg_min=5,
                               collect_targets=True, **win)
    tl2b = legs_from_targets(r2b.get("targets") or [])
    ck("L2b leg_min=5 ⇒ 抬到 5（地板可配、判据跟着变）",
       bool(tl2b) and all(a == 5 and b == 5 for a, b in tl2b), f"前几 bar={tl2b[:3]}")

    # ---- L3 纯空模板（top_n=0）------------------------------------------
    r3 = EC.simulate_strategy(s, panel, top_n=0, bottom_n=99, weight_mode="equal",
                              hold_band=False, leg_frac=0.10, leg_min=3,
                              collect_targets=True, auto_flip=True, **win)
    tl3 = legs_from_targets(r3.get("targets") or [])
    ck("L3 top_n=0 ⇒ 多头 0 只、空头 4 只（纯空模板成立）",
       bool(tl3) and all(a == 0 for a, _b in tl3) and all(b == exp for _a, b in tl3),
       f"前几 bar={tl3[:3]}")
    wsum = max(abs(sum(pos.values())) for _b, pos in (r3.get("targets") or []))
    ck("L3b 纯空模板总敞口仍是 1.0（不因为只有一条腿就翻倍）",
       abs(wsum - 1.0) < 1e-9, f"max|Σw|={wsum:.12f}")
    ck("L3c 纯空模板能出绩效键（n_days>0、sharpe 有值）",
       (r3.get("n_days") or 0) > 0 and r3.get("sharpe") is not None,
       f"n_days={r3.get('n_days')} sharpe={r3.get('sharpe')}")

    # ---- L4 fail-closed ---------------------------------------------------
    def raises(fn) -> bool:
        try:
            fn()
        except (ValueError, TypeError):
            return True
        return False

    ck("L4 leg_frac=0 ⇒ ValueError", raises(lambda: EC.simulate_strategy(
        s, panel, top_n=5, leg_frac=0.0, **win)))
    ck("L4b leg_frac=1.5 ⇒ ValueError", raises(lambda: EC.simulate_strategy(
        s, panel, top_n=5, leg_frac=1.5, **win)))
    ck("L4c top_n=0 且 bottom_n=0 ⇒ ValueError",
       raises(lambda: EC.simulate_strategy(s, panel, top_n=0, bottom_n=0, **win)))
    ck("L4d 直接调 _simulate_multi（绕过 simulate_strategy）同样拒",
       raises(lambda: EC._simulate_multi(s, panel, top_n=5, bottom_n=0,
                                        leg_frac=0.0, **win)))

    # ---- L5 老口径键集合不变 ---------------------------------------------
    old = EC.simulate_strategy(s, panel, top_n=5, exit_rank=10, bottom_n=5,
                               exit_rank_short=10, weight_mode="tiered", **win)
    ck("L5 不传 leg_frac ⇒ 没有 leg_frac/n_leg_med 键（老键集合逐字不变）",
       "leg_frac" not in old and "n_leg_med" not in old
       and "leg_frac" in r, f"old 键数={len(old)}")

    # ---- L6 两条腿各用自己的截面宽度 -------------------------------------
    # 空头分数从 60% 位置起只剩 25 只 ⇒ 空头侧宽度 25 < 多头 40 ⇒ 空头只数应更少
    fs = s.copy()
    dts = sorted(set(fs.index.get_level_values("datetime")))
    cut = dts[int(len(dts) * 0.6)]
    late = fs.index.get_level_values("datetime") >= cut
    keep_short = fs.index.get_level_values("instrument").isin(
        [f"C{i:02d}USDT" for i in range(25)])
    fs[late & ~keep_short] = np.nan
    r6 = EC.simulate_strategy(s, panel, top_n=99, bottom_n=99, weight_mode="equal",
                              short_factor=fs, hold_band=False, leg_frac=0.10,
                              leg_min=3, collect_targets=True, auto_flip=True, **win)
    tg6 = r6.get("targets") or []
    tl6 = legs_from_targets(tg6)
    late_i = [i for i, (bar, _p) in enumerate(tg6) if pd.Timestamp(bar) >= cut]
    early_i = [i for i, (bar, _p) in enumerate(tg6) if pd.Timestamp(bar) < cut]
    ck("L6 空头侧用**自己**的宽度（25 只 ⇒ 空头 3；多头仍是 40 只 ⇒ 4）",
       bool(late_i) and bool(early_i)
       and all(tl6[i][1] == 3 and tl6[i][0] == 4 for i in late_i)
       and all(tl6[i][1] == 4 for i in early_i),
       f"后段前几 bar={[tl6[i] for i in late_i[:3]]} 前段={[tl6[i] for i in early_i[:2]]}")

    # ---- L7 权重侧：两侧都有位 ⇒ 各 0.5 --------------------------------
    r7 = EC.simulate_strategy(s, panel, top_n=99, bottom_n=99, weight_mode="equal",
                              hold_band=False, leg_frac=0.10, leg_min=3,
                              collect_targets=True, auto_flip=True, **win)
    bar0, pos0 = (r7.get("targets") or [(None, {})])[0]
    wl = sum(w for w in pos0.values() if w > 0)
    ws = sum(-w for w in pos0.values() if w < 0)
    ck("L7 多空两侧都有位 ⇒ 各占 50% 净值（总敞口 1.0）",
       abs(wl - 0.5) < 1e-9 and abs(ws - 0.5) < 1e-9,
       f"多头 {wl:.6f} / 空头 {ws:.6f}")

    # ---- L8 截面宽度变了 ⇒ 只数跟着变（真动态）--------------------------
    dyn = make_panel(n_inst=60, n_bar=120, seed=17, drop_tail=20)
    r8 = EC.simulate_strategy(factor_rev(dyn), dyn, top_n=99, weight_mode="equal",
                              hold_band=False, leg_frac=0.10, leg_min=3,
                              collect_targets=True, auto_flip=True, **win)
    lens = [a for a, _b in legs_from_targets(r8.get("targets") or []) if a > 0]
    ck("L8 后段少了 20 只 ⇒ 只数从 6 降到 4（逐 bar 真动态，不是开局算一次）",
       bool(lens) and max(lens) == 6 and min(lens) == 4,
       f"只数分布={sorted(set(lens))}")

    print(f"\n结论：PASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
