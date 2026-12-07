# -*- coding: utf-8 -*-
"""时序多空栈 · OOS 守门（移植横截面四门思想到时序读数）。

四门（读 ts_core_eval 主读数 + held-out 数值）：
  G1 样本内统计：TS_pass_seg==3 且 TS_expectancy>0 且无强平（**价格口径**，与 11-23 读数可比）
  G2 OOS 有样本：oos_h2 / y2026 两段都有足够 bar
  G3 时序健康：MAE95 / 年费用 / 回撤改善倍数，样本内 + 两段 held-out 全过（**价格口径**）
  G4 OOS 净年化：oos_h2_net_ann>0 且 y2026_net_ann>0
     🔴 2026-12-03 老板批「补资金费口径」：`{seg}_net_ann` 现为**含资金费**的净年化
     （`bt_lev(..., fund=)` 的 `ann_net`）；价格口径另存 `{seg}_ann`，资金费腿存 `{seg}_fund_ann`。
     同日之前的历史读数（如 ts-20261123-170110）**不含资金费**，按「价格口径」读。

判定优先级（对齐 oos_gate）：
  !G1→淘汰；G1过!G2→观察；G1G2过!G4→淘汰；G1G2G4过!G3→观察；全过→候选。

🔴 键契约：judge 读的键必须全部存在，否则 fail-closed 返回「淘汰·缺键」并列出，
   绝不静默弃权（对标门禁 F9：eval 输出 key 与 gate 读 key 必须逐字一致）。

本模块不改 ts_core_eval 的任何键集（①的 57 键对拍不受影响）；held-out 数值由
heldout_metrics() 复用 ts_core_eval 原语独立算出。不写生产台账、不改 apps/。
"""
from __future__ import annotations

import argparse
import sys

import numpy as np
import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import ts_core_eval as T

# judge 读取的完整键集（主读数 + held-out）——缺一即 fail-closed
MAIN_KEYS = ("TS_pass_seg", "TS_expectancy", "TS_blowups",
             "TS_mae_p95", "TS_fee_drag", "TS_dd_ratio")
SEG_KEYS = ("bars", "ann", "net_ann", "fund_ann", "mae_p95", "fee", "dd_ratio", "expc", "blew")
REQUIRED_KEYS = tuple(MAIN_KEYS) + tuple(
    f"{seg}_{k}" for seg, _, _ in T.HOLDOUT_SEGMENTS for k in SEG_KEYS
)


def _seg_baseline_dd(panel: pd.DataFrame, lo: str | None, hi: str | None) -> float:
    """段内同 2× 全标的等权买入持有 MDD（与 baseline_mdd 同口径，任意日期段）。"""
    r = T.forward_ret(panel)
    m = T._mask(r.index, lo, hi)
    rr = r.loc[m]
    live = rr.notna()
    n_live = live.sum(axis=1).replace(0, np.nan)
    W = live.div(n_live, axis=0).fillna(0.0)
    return T.bt_lev(W, rr.fillna(0.0))["mdd"]


def heldout_metrics(f, panel: pd.DataFrame, cost: float = T.COST_MAKER) -> dict:
    """每段 held-out 的数值读数（oos_h2 / y2026），键 = f'{seg}_{k}'。"""
    out: dict = {}
    for seg, _, _ in T.HOLDOUT_SEGMENTS:
        for k in SEG_KEYS:
            out[f"{seg}_{k}"] = (0 if k in ("bars", "blew") else float("nan"))
    r = T.forward_ret(panel)
    fund_w, _fund_note = T.funding_cost_rate(panel)
    hi_w = T.to_wide(panel, "$high")
    lo_w = T.to_wide(panel, "$low")
    cl_w = T.to_wide(panel, "$close")
    ev, sv = T.split_factor(f, panel.index)
    E = pd.Series(ev, index=panel.index).unstack("instrument").sort_index()
    S = pd.Series(sv, index=panel.index).unstack("instrument").sort_index()
    S = S.reindex(index=E.index, columns=E.columns)
    if not np.isfinite(E.to_numpy()).any() or np.nanmax(np.abs(E.to_numpy())) == 0:
        return out
    EC = T.cap_slots(E.to_numpy(dtype="float64"), S.to_numpy(dtype="float64"))
    W = pd.DataFrame(EC / T.MAX_HOLD, index=E.index, columns=E.columns)
    for seg, a, b in T.HOLDOUT_SEGMENTS:
        m = T._mask(W.index, a, b)
        w0, rr = W.loc[m], r.loc[m]
        out[f"{seg}_bars"] = int(len(w0))
        if w0.abs().sum().sum() == 0 or len(w0) < 200:
            continue  # 无样本：保持 nan / 0
        sh = T.bt_lev(w0, rr, fund=(fund_w.loc[w0.index] if fund_w is not None else None))
        tr = T.trip_stats(T.round_trips(w0, hi_w.loc[w0.index], lo_w.loc[w0.index],
                                       cl_w.loc[w0.index], rr, cost))
        base_m = _seg_baseline_dd(panel, a, b)
        out[f"{seg}_ann"] = float(sh["ann"])
        out[f"{seg}_net_ann"] = float(sh["ann_net"])
        out[f"{seg}_fund_ann"] = float(sh["fund_ann"])
        out[f"{seg}_mae_p95"] = float(tr["mae_p95"])
        out[f"{seg}_fee"] = float(sh["turn"] * cost)
        out[f"{seg}_dd_ratio"] = (abs(base_m) / abs(sh["mdd"])) if sh["mdd"] < 0 else 99.0
        out[f"{seg}_expc"] = float(tr["expc"])
        out[f"{seg}_blew"] = int(sh["blew"])
    return out


def judge(met: dict) -> dict:
    """四门判定。met = ts_core_eval 主读数 dict ∪ heldout_metrics() dict。"""
    missing = [k for k in REQUIRED_KEYS if k not in met]
    if missing:
        return {"verdict": "淘汰", "gates": {}, "reasons": [f"缺键(fail-closed): {missing}"]}

    g1 = (int(met["TS_pass_seg"]) == 3
          and float(met["TS_expectancy"]) > 0
          and float(met["TS_blowups"]) == 0)
    segs = [seg for seg, _, _ in T.HOLDOUT_SEGMENTS]
    g2 = all(int(met[f"{s}_bars"]) >= 200 for s in segs)
    health = (float(met["TS_mae_p95"]) <= T.mae_gate()
              and float(met["TS_fee_drag"]) <= T.FEE_CAP
              and float(met["TS_dd_ratio"]) >= T.DD_IMPROVE_GATE)
    for s in segs:
        if int(met[f"{s}_bars"]) >= 200:  # 有样本段才判健康，无样本由 G2 管
            health = health and (float(met[f"{s}_mae_p95"]) <= T.mae_gate()
                                 and float(met[f"{s}_fee"]) <= T.FEE_CAP
                                 and float(met[f"{s}_dd_ratio"]) >= T.DD_IMPROVE_GATE)
    g3 = bool(health)
    g4 = all(np.isfinite(float(met[f"{s}_net_ann"])) and float(met[f"{s}_net_ann"]) > 0
             for s in segs)

    gates = {"G1": bool(g1), "G2": bool(g2), "G3": bool(g3), "G4": bool(g4)}
    reasons = []
    if not g1:
        reasons.append("G1 样本内统计不合格（过段/期望/强平）")
    if not g2:
        reasons.append("G2 held-out 无足够样本")
    if not g4:
        reasons.append("G4 held-out 净年化未双正")
    if not g3:
        reasons.append("G3 MAE95/费用/回撤改善超限")

    if not g1:
        verdict = "淘汰"
    elif not g2:
        verdict = "观察"
    elif not g4:
        verdict = "淘汰"
    elif not g3:
        verdict = "观察"
    else:
        verdict = "候选"
    return {"verdict": verdict, "gates": gates, "reasons": reasons}


def _perfect_met() -> dict:
    """全过基准（合成读数，供 self_test 变异）。"""
    met = {"TS_pass_seg": 3, "TS_expectancy": 0.2, "TS_blowups": 0,
           "TS_mae_p95": 0.05, "TS_fee_drag": 0.05, "TS_dd_ratio": 2.0}
    for s in ("oos_h2", "y2026"):
        met.update({f"{s}_bars": 3000, f"{s}_ann": 0.6, f"{s}_net_ann": 0.5,
                    f"{s}_fund_ann": -0.1, f"{s}_mae_p95": 0.05,
                    f"{s}_fee": 0.05, f"{s}_dd_ratio": 2.0, f"{s}_expc": 0.2,
                    f"{s}_blew": 0})
    return met


def self_test() -> int:
    cases = []
    base = _perfect_met()
    cases.append(("全过→候选", base, "候选"))

    m = _perfect_met(); m["y2026_net_ann"] = -0.3
    cases.append(("G4 OOS净年化翻负→淘汰", m, "淘汰"))

    m = _perfect_met(); m["TS_dd_ratio"] = 1.1
    cases.append(("G3 回撤改善不足→观察", m, "观察"))

    m = _perfect_met(); m["oos_h2_bars"] = 0
    cases.append(("G2 held-out无样本→观察", m, "观察"))

    m = _perfect_met(); m["TS_expectancy"] = -0.1
    cases.append(("G1 样本内期望≤0→淘汰", m, "淘汰"))

    m = _perfect_met(); m["y2026_mae_p95"] = 0.5
    cases.append(("G3 held-out MAE95超限→观察", m, "观察"))

    m = _perfect_met(); del m["y2026_net_ann"]
    cases.append(("缺键→fail-closed 淘汰", m, "淘汰"))

    ok = True
    for name, met, want in cases:
        got = judge(met)["verdict"]
        good = got == want
        ok &= good
        print(f"  {'PASS' if good else 'FAIL'}  {name}: {got} (want {want})")
    print(f"SELFTEST: {'ALL PASS' if ok else 'FAILED'}  ({len(cases)} 例)")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
