# -*- coding: utf-8 -*-
"""研究工场 · OOS 守门（判据变严，2026-11-23）：堵住 agent 自循环的 dev 过拟合。

问题背景（L1 实测铁证，见 .agents/docs/研究工场.md §9）：
  agent 拿 dev 面板反复调权重 ⇒ dev IC~0.05 / 夏普 1.3~1.5 很漂亮，
  但独立 OOS 段净年化 R1 −50.7% / R2 −44.6%（IC 微正甚至翻负）⇒ 典型过拟合。
  旧三判定只看 "OOS IC 同号"，不看 OOS 是否真赚钱 ⇒ 这种因子会漏成"候选"。

守门设计（硬门槛，任一不满足 ⇒ 一律不进候选，dev 多漂亮都没用）：
  G1 dev 统计门槛：|IC| >= 0.02 且 IC_t >= 3 且 cov(dev) >= 0.9
  G2 OOS 有样本：cov(oos) >= 0.9（OOS 无数据/覆盖不足 ⇒ 无法外推，观察）
  G3 OOS IC 同号：sign(IC(oos)) == sign(IC(dev))（翻号 ⇒ 观察，沿用正本语义）
  G4 ★OOS 真赚钱：OOS 净年化(h5) > 0  ← 本次新增的变严点

  判定优先级（严格，见 judge）：
    G1 不过                    ⇒ 淘汰（dev 本身不合格）
    G1 过 + G2 不过            ⇒ 观察（OOS 无样本 ⇒ 无法判定，不是证明它差）
    G1/G2 过 + G4 不过         ⇒ 淘汰（OOS 有样本、净年化 <=0 ⇒ 证明扣成本亏钱，直接毙）
    G1/G2/G4 过 + G3 不过      ⇒ 观察（OOS IC 翻号，方向不稳）
    四门全过                   ⇒ 候选
  🔴 候选 ≠ 可上线：仍须 strategy backtest + verdict + 六级阶梯 + 人显式确认。

信息隔离：agent 自循环只喂 dev 面板（看不到 OOS）；OOS 面板由 driver 独占，
只在终验时算一次 ⇒ agent 没有机会拿 OOS 调参（这是 L1 过拟合的根因）。

用法：
  python oos_gate.py --self-test   # 变异实证：证明四道门真能红（门禁 F9 调这个）
  python oos_gate.py --json '<met json>'  # 给定读数判档（供 driver/report 复用）
"""
from __future__ import annotations

import argparse
import json
import math
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

IC_MIN = 0.02
IC_T_MIN = 3.0
MIN_COV = 0.9
# OOS 净年化硬门槛：> 0 才不是"扣成本亏钱"的伪因子（本次新增的变严点）
OOS_NET_ANN_MIN = 0.0


def _f(x) -> float:
    """安全转 float：nan/None/缺失 → nan。"""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return float("nan")
    return v


def judge(met: dict) -> dict:
    """给定 evaluate_factor 的读数 dict，返回守门判定。

    返回 {verdict: 淘汰|观察|候选, gates: {G1..G4: bool}, reasons: [...]}
    """
    ic_dev = _f(met.get("IC"))
    ic_t = _f(met.get("IC_t(dev)"))
    cov_dev = _f(met.get("cov(dev)"))
    cov_oos = _f(met.get("cov(oos)"))
    ic_oos = _f(met.get("IC(oos)"))
    net_oos_h5 = _f(met.get("LS_net_ann(oos,h5)"))

    g1 = (abs(ic_dev) >= IC_MIN and ic_t >= IC_T_MIN and cov_dev >= MIN_COV)
    g2 = (cov_oos >= MIN_COV)
    # IC 同号：两者都必须有限；0 或 nan 视为不同号
    g3 = (math.isfinite(ic_dev) and math.isfinite(ic_oos)
          and ic_dev != 0 and ic_oos != 0
          and (ic_dev > 0) == (ic_oos > 0))
    g4 = (math.isfinite(net_oos_h5) and net_oos_h5 > OOS_NET_ANN_MIN)

    gates = {"G1": bool(g1), "G2": bool(g2), "G3": bool(g3), "G4": bool(g4)}
    reasons = []
    if not g1:
        reasons.append(f"dev 统计门槛未过（IC={ic_dev:.4f} t={ic_t:.2f} cov={cov_dev:.3f}）")
    if not g2:
        reasons.append(f"OOS 覆盖不足（cov={cov_oos:.3f} < {MIN_COV}）⇒ 无法外推")
    if not g3:
        reasons.append(f"OOS IC 未同号（dev={ic_dev:.4f} oos={ic_oos:.4f}）")
    if not g4:
        reasons.append(f"OOS 净年化(h5)={net_oos_h5:.4f} <= 0 ⇒ 过拟合/扣成本亏，淘汰")

    if not g1:
        verdict = "淘汰"                       # dev 本身不合格
    elif not g2:
        verdict = "观察"                       # OOS 无样本 ⇒ 无法判定（不是证明它差）
    elif not g4:
        verdict = "淘汰"                       # OOS 有样本却净年化<=0 ⇒ 证明扣成本亏，直接毙
    elif not g3:
        verdict = "观察"                       # OOS IC 翻号 ⇒ 方向不稳
    else:
        verdict = "候选"
    return {"verdict": verdict, "gates": gates, "reasons": reasons}


def self_test() -> int:
    """变异实证：用合成读数证明四道门真能红、四门全过才给候选。"""
    base = {
        "IC": 0.05, "IC_t(dev)": 4.0, "cov(dev)": 0.98,
        "cov(oos)": 0.97, "IC(oos)": 0.03, "LS_net_ann(oos,h5)": 0.15,
    }
    cases = []

    def run(tag, mut, expect_verdict, expect_gate=None):
        m = dict(base)
        m.update(mut)
        got = judge(m)
        ok = got["verdict"] == expect_verdict
        if expect_gate is not None:
            ok = ok and (got["gates"][expect_gate[0]] is expect_gate[1])
        cases.append((tag, ok, got["verdict"], got["gates"]))

    # 正例：四门全过 = 候选
    run("全过→候选", {}, "候选")
    # 反例 1：L1 那类过拟合（dev 漂亮，OOS IC 微正但净年化 -44%）⇒ 直接淘汰（G4 红）
    run("OOS净年化为负→G4红/淘汰", {"LS_net_ann(oos,h5)": -0.44}, "淘汰", ("G4", False))
    # 反例 2：OOS IC 翻号 ⇒ G3 红
    run("OOS IC翻号→G3红/观察", {"IC(oos)": -0.02}, "观察", ("G3", False))
    # 反例 3：OOS 无数据 ⇒ G2 红
    run("OOS无样本→G2红/观察", {"cov(oos)": 0.0}, "观察", ("G2", False))
    # 反例 4：dev 不达标 ⇒ 淘汰
    run("dev不达标→淘汰", {"IC": 0.01, "IC_t(dev)": 1.0}, "淘汰", ("G1", False))

    allok = all(c[1] for c in cases)
    for tag, ok, verdict, gates in cases:
        print(("✓ " if ok else "✗ ") + f"{tag}: verdict={verdict} gates={gates}")
    print("SELFTEST:", "PASS" if allok else "FAIL")
    return 0 if allok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="研究工场 · OOS 守门")
    ap.add_argument("--self-test", action="store_true", help="变异实证：四道门真能红")
    ap.add_argument("--json", help="给定 evaluate_factor 读数 JSON 判档")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if a.json:
        met = json.loads(a.json)
        print(json.dumps(judge(met), ensure_ascii=False, indent=2))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
