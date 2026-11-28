"""判据基座：资金费只当成本、不当收益 + 半衰期兜底（2026-11-28 老板令）。

老板原话（m02308）：「4 闸要改，改成扣资金费。然后如果没有半衰期，就按兜底 12 根。」

所以这里钉住三件事：
1. `eval_core` 同时给全口径（`net_ann`/`sharpe`）与判据口径（`gate_ann`/`gate_sharpe`），
   后者**剔除收到的资金费**、**保留付出的资金费**；
2. `scorecard` 的年化闸与评分按 `GATE_ANN_BASIS` 取口径（不许「闸按 A 判、分按 B 给」）；
3. 半衰期算不出 ⇒ 按 `HL_FALLBACK`(12) 判过，但必须记 `hl_fallback=True`（能看出是兜底）。

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_gate_funding.py`
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import eval_core as EC  # noqa: E402
import scorecard as SC  # noqa: E402

FAILS: list[str] = []
N = 0


def ck(name: str, cond: bool, msg: str = "") -> None:
    global N
    N += 1
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  {msg}" if msg else ""))
    if not cond:
        FAILS.append(name)


def make_panel(n_inst: int = 30, n_bar: int = 240, seed: int = 11,
               funding: float = 0.0) -> pd.DataFrame:
    """合成 1h 面板；`funding` = 每根 bar 的结算费率（正=多头付、负=多头收）。"""
    rng = np.random.default_rng(seed)
    frames = []
    for i in range(n_inst):
        code = f"C{i:02d}USDT"
        ret = rng.normal(0, 0.01, n_bar)
        close = 100.0 * np.exp(np.cumsum(ret))
        frames.append(pd.DataFrame({
            "instrument": code,
            "datetime": pd.date_range("2022-01-01", periods=n_bar, freq="1h"),
            "$open": np.concatenate([[close[0]], close[:-1]]),
            "$high": close * 1.002, "$low": close * 0.998, "$close": close,
            "$volume": rng.uniform(1e3, 1e4, n_bar),
            "$amount": close * rng.uniform(1e3, 1e4, n_bar),
            "$factor": 1.0,
            "$trades": np.full(n_bar, 500.0),
            "$taker_buy_ratio": np.full(n_bar, 0.5),
            # 结算只落在偶数 bar 上（模拟 8h 结算在 4h 面板里的稀疏性）
            "$funding_sum": np.where(np.arange(n_bar) % 2 == 0, funding, 0.0),
            "$funding_n": np.where(np.arange(n_bar) % 2 == 0, 1.0, 0.0),
        }))
    df = pd.concat(frames, ignore_index=True)
    return df.set_index(["instrument", "datetime"]).sort_index()


def run_sim(panel: pd.DataFrame) -> dict:
    """纯多模板（leg_frac=0.10）：资金费符号不互相抵消，才能看出「收/付」的差别。

    ⚠️ 多空模板下全池资金费对两腿等权时**几乎抵消**（实测 −0.001/期 ⇒ 组合 funding 腿 −0.003 年化），
    拿多空模板测符号会得到"看起来没差别"的假绿 —— 这是 2026-11-28 首跑踩到的。
    """
    close = EC._wide(panel, "$close")
    f = close.rank(axis=1, pct=True)                     # 分数越大越靠前
    flat = f.stack().rename("f")
    flat.index = flat.index.set_names(["datetime", "instrument"])
    return EC.simulate_strategy(
        flat, panel, top_n=5, bottom_n=0,
        weight_mode="equal", hold_band=False, rebalance_bars=6,
        leg_frac=0.10, leg_min=3, start="2022-01-01", end="2022-01-31",
    )


def main() -> int:
    # ① 无资金费 ⇒ 判据口径 == 全口径（不许自己造差）
    s0 = run_sim(make_panel(funding=0.0))
    ck("G1 无资金费：gate_ann == net_ann", abs(s0["gate_ann"] - s0["net_ann"]) < 1e-12,
       f'gate={s0["gate_ann"]:.6f} net={s0["net_ann"]:.6f}')
    ck("G1b 无资金费：gate_sharpe == sharpe",
       abs(s0["gate_sharpe"] - s0["sharpe"]) < 1e-12,
       f'gate={s0["gate_sharpe"]:.6f} net={s0["sharpe"]:.6f}')

    # ② 多头收资金费（funding<0）⇒ 全口径比判据口径好；被剔除的收入年化为正
    s_recv = run_sim(make_panel(funding=-0.001))
    ck("G2 收资金费 ⇒ funding 腿为正", float(s_recv["funding_leg_ann"]) > 0,
       f'funding_leg={s_recv["funding_leg_ann"]:.6f}')
    ck("G2b 收资金费 ⇒ 全口径年化 > 判据年化（收入被剔除）",
       float(s_recv["net_ann"]) > float(s_recv["gate_ann"]),
       f'net={s_recv["net_ann"]:.6f} gate={s_recv["gate_ann"]:.6f}')
    ck("G2c 被剔除的资金费收入年化 > 0", float(s_recv["gate_funding_credit_ann"]) > 0,
       f'credit={s_recv["gate_funding_credit_ann"]:.6f}')

    # ③ 多头付资金费（funding>0）⇒ 成本保留，判据口径 == 全口径
    s_pay = run_sim(make_panel(funding=0.001))
    ck("G3 付资金费 ⇒ funding 腿为负", float(s_pay["funding_leg_ann"]) < 0,
       f'funding_leg={s_pay["funding_leg_ann"]:.6f}')
    ck("G3b 付资金费 ⇒ 判据年化 == 全口径年化（成本照扣，不重复）",
       abs(float(s_pay["gate_ann"]) - float(s_pay["net_ann"])) < 1e-12,
       f'gate={s_pay["gate_ann"]:.6f} net={s_pay["net_ann"]:.6f}')
    ck("G3c 付资金费 ⇒ 不存在「被剔除的收入」",
       abs(float(s_pay["gate_funding_credit_ann"])) < 1e-12,
       f'credit={s_pay["gate_funding_credit_ann"]}')

    # ④ 年化闸读哪条口径（m02675 换成「年化>0」之后的**唯一**支撑闸）：
    #    缺省 net（全口径）—— 这条路线挣的就是资金费，用判据口径会把主收益剔掉。
    base = {"l1": {"rank_ic_mean": 0.05, "rank_icir": 0.30, "degenerate": False},
            "half_life_bars": 12}
    carry_row = {**base, "sim": {"net_ann": 0.05, "gate_ann": -0.20,
                                 "gate_sharpe": -0.5, "sharpe": 0.4}}
    ck("G4 缺省 net 口径：全口径 +5% ⇒ 年化闸过（哪怕判据口径 −20%）",
       SC.gates_of(carry_row)["ann"], f'{SC.gates_of(carry_row)}')
    old_basis = SC.GATE_ANN_BASIS
    try:
        SC.GATE_ANN_BASIS = "gate"
        g_roll = SC.gates_of(carry_row)
    finally:
        SC.GATE_ANN_BASIS = old_basis
    ck("G4b 回滚口 GATE_ANN_BASIS='gate' ⇒ 同一行年化闸不过（口径真的可切）",
       (g_roll["ann"] is False) and (g_roll["ann_basis"] == "gate"), f'{g_roll}')
    ck("G4c 年化 −3% ⇒ 净口径下也不过（该闸真判，不是摆设）",
       not SC.gates_of({**base, "sim": {"net_ann": -0.03}})["ann"])

    # ⑤ 评分同口径：年化分项按 GATE_ANN_BASIS 取（缺省 net）
    sc_lo = SC.score_of({**base, "sim": {"net_ann": 0.0, "gate_sharpe": 0.5}})[1]
    sc_hi = SC.score_of({**base, "sim": {"net_ann": 0.1257, "gate_sharpe": 0.5}})[1]
    ck("G5 年化 0 ⇒ 分项 0；年化 = 参考线 ⇒ 分项 = 权重（读的是 net 口径）",
       abs(sc_lo["ann"]) < 1e-12 and abs(sc_hi["ann"] - 0.15) < 1e-9,
       f'{sc_lo} / {sc_hi}')
    ck("G5b 年化为负 ⇒ 年化分项 0（不靠 abs 翻正）",
       SC.score_of({**base, "sim": {"net_ann": -0.40, "gate_sharpe": 0.5}})[1]["ann"] == 0.0)

    # ⑥ 半衰期**不再判闸**（m02675）：None 与 3 根都不影响结论，flag 只作信息
    g_none = SC.gates_of({"l1": {"rank_ic_mean": 0.05, "rank_icir": 0.30, "degenerate": False},
                          "sim": {"net_ann": 0.05}, "half_life_bars": None})
    ck("G6 半衰期 None ⇒ 三闸全过 + hl_fallback=True（仅信息）",
       g_none["all"] and g_none["hl_fallback"], f'{g_none}')
    g_short = SC.gates_of({"l1": {"rank_ic_mean": 0.05, "rank_icir": 0.30, "degenerate": False},
                           "sim": {"net_ann": 0.05}, "half_life_bars": 2})
    ck("G6b 半衰期 2 根 ⇒ 仍全过（该闸已取消）+ hl_fallback=False",
       g_short["all"] and (not g_short["hl_fallback"]), f'{g_short}')
    ck("G6c 闸的键集合 = rank_ic/icir/ann（夏普与半衰期已不在判据里）",
       all(k in g_short for k in ("rank_ic", "icir", "ann"))
       and ("half_life" not in g_short) and ("sharpe" not in g_short), f'{sorted(g_short)}')

    # ⑦ 缺 gate_* 键时退回全口径（历史 run 仍可读、不抛错）
    as_net = {**base, "sim": {"net_ann": 0.05}}
    ck("G7 缺 gate_* 键 ⇒ 用 net_ann 判，不抛错",
       SC.gates_of(as_net)["ann"] is True, f'{SC.gates_of(as_net)}')

    print(f"\n结论：PASS={N - len(FAILS)} FAIL={len(FAILS)}" + (f"  红={FAILS}" if FAILS else ""))
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
