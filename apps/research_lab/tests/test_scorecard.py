# -*- coding: utf-8 -*-
r"""评分卡（点3 新口径）回归 —— 2026-11-28。

被钉的是老板 m00374/m00415 的口径本身，**不是**某个因子的成绩：
  S1 常量锁定（三闸 0.03/0.20/0（年化）· 权重 0.35/0.25/0.25/0.15 · 模板 long/short/ls · 缺省 ls）
  S2 方向由训练段 RankIC 符号定（正/负各一次；多空两腿互为反向）
  S3 三闸是**严格大于**、缺值判不过、退化判不过（半衰期与夏普已不判闸）
  S4 评分：满分区 clip 到 3、缺项 None（不编 0）、权重和 = 1
  S5 **无前视**：窗口外的数据全部置乱 ⇒ 窗口内评分卡逐位不变
  S6 near-miss 排序 / SOTA 只收三闸全过 / 换皮不进
  S7 三模板真跑：verdict 齐、每侧只数 = 10%（ls 每腿 5%）动态规则
  S8 半衰期算不出来 ⇒ 退回 12 根并记 hl_fallback
  S9 反馈四段齐 + 换手引导两态
  S10 负控：改常量 / 改 leg_frac ⇒ 结论必须跟着变（证明判据真读这几个数）

跑法：`E:\A-data\.venv\Scripts\python.exe apps\research_lab\tests\test_scorecard.py`
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import eval_core as EC  # noqa: E402
import scorecard as SC  # noqa: E402

PASS = FAIL = 0


def ck(name: str, cond: bool, msg: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}" + (f"  {msg}" if msg else ""))
    else:
        FAIL += 1
        print(f"[FAIL] {name}  {msg}")


def mk(n_inst: int = 40, n_bar: int = 400) -> tuple[pd.DataFrame, pd.Series]:
    """合成 4h 面板 + 真带预测力的因子（每只一个漂移项，因子 = 漂移 ⇒ 正 IC）。"""
    rng = np.random.default_rng(23)
    drift = rng.normal(0.0, 0.004, n_inst)
    frames = []
    for i in range(n_inst):
        steps = rng.normal(drift[i], 0.02, n_bar)
        frames.append(pd.DataFrame({
            "instrument": f"S{i:02d}USDT",
            "datetime": pd.date_range("2023-01-01", periods=n_bar, freq="4h"),
            "$close": 100.0 * np.exp(np.cumsum(steps)),
            "$funding_sum": np.zeros(n_bar)}))
    panel = pd.concat(frames, ignore_index=True).set_index(
        ["instrument", "datetime"]).sort_index()
    bias = pd.Series(drift, index=[f"S{i:02d}USDT" for i in range(n_inst)])
    f = panel.index.get_level_values("instrument").map(bias).to_series(index=panel.index)
    return panel, f


def main() -> int:
    panel, f = mk()
    win = dict(start=str(panel.index.get_level_values("datetime").min().date()),
               end=str(panel.index.get_level_values("datetime").max().date()))

    # ---- S1 常量锁定 ------------------------------------------------------
    ck("S1 模板集/缺省 = long,short,ls / ls",
       SC.TEMPLATES == ("long", "short", "ls") and SC.DEFAULT_TEMPLATE == "ls")
    ck("S1b 三闸 = 0.03 / 0.20 / 0（年化，净口径；夏普与半衰期已不判闸）",
       (SC.GATE_RANK_IC, SC.GATE_ICIR, SC.GATE_ANN) == (0.03, 0.20, 0.0)
       and SC.GATE_ANN_BASIS == "net"
       and (SC.GATE_SHARPE, SC.GATE_HL) == (1.0, 6))
    ck("S1c 权重 = 0.35/0.25/0.25/0.15 且和为 1",
       SC.W_SCORE == {"rank_ic": 0.35, "icir": 0.25, "sharpe": 0.25, "ann": 0.15}
       and abs(sum(SC.W_SCORE.values()) - 1.0) < 1e-12)
    ck("S1d 每侧比例 = 10%/10%/5%（多空各 5%）",
       SC.LEG_FRAC == {"long": 0.10, "short": 0.10, "ls": 0.05})

    # ---- S2 方向由 IC 符号定 ---------------------------------------------
    ck("S2 正 IC ⇒ sign=+1；取负后 ⇒ sign=−1",
       SC.ic_sign(f, panel, **win) == 1.0 and SC.ic_sign(-f, panel, **win) == -1.0)
    lo, sh, _t, _b = SC.book("ls", -f, -1.0)
    ck("S2b 负 IC 的多空：多头分回到原因子、空头分 = 反向",
       lo.equals(f) and sh.equals(-f))
    lo2, sh2, _t2, _b2 = SC.book("ls", f, 1.0)
    ck("S2c 正 IC 的多空：空头分 = −原因子（越大越该做空的那端）",
       lo2.equals(f) and sh2.equals(-f))

    # ---- S3 三闸边界（m02675：IC / ICIR / 年化>0）-------------------------
    edge = {"l1": {"rank_ic_mean": 0.03, "rank_icir": 0.20, "degenerate": False},
            "sim": {"net_ann": 0.0}, "half_life_bars": 3}
    ck("S3 卡在阈值上不算过（严格大于）", not SC.gates_of(edge)["all"],
       f"n_fail={SC.gates_of(edge)['n_fail']}")
    over = {"l1": {"rank_ic_mean": 0.031, "rank_icir": 0.201, "degenerate": False},
            "sim": {"net_ann": 0.001}, "half_life_bars": 3}
    ck("S3b 刚过阈值 ⇒ 全过（半衰期 3 根也不再判闸）", SC.gates_of(over)["all"])
    ck("S3c 负 IC 但绝对值够 ⇒ RankIC 闸算过（方向另管）",
       SC.gates_of(dict(over, l1={"rank_ic_mean": -0.05, "rank_icir": 0.3,
                                  "degenerate": False}))["rank_ic"])
    ck("S3d 缺值判不过（不是 0 分）", not SC.gates_of({"l1": {}, "sim": {}})["all"])
    ck("S3e degenerate ⇒ 不过（就算三项都够）",
       not SC.gates_of(dict(over, l1={"rank_ic_mean": 0.09, "rank_icir": 0.9,
                                      "degenerate": True}))["all"])
    # 年化闸读哪条口径：缺省 net（全口径）。同一行 net +5% / 判据 −20% ⇒ 按 net 应过。
    ck("S3f 年化闸默认读全口径 +5%（判据口径 −20% 不影响）",
       SC.gates_of({"l1": {"rank_ic_mean": 0.05, "rank_icir": 0.3},
                    "sim": {"net_ann": 0.05, "gate_ann": -0.20},
                    "half_life_bars": 2})["all"])
    ck("S3g 年化 −4% ⇒ 不过（该闸是真判据，不是摆设）",
       not SC.gates_of({"l1": {"rank_ic_mean": 0.05, "rank_icir": 0.3},
                        "sim": {"net_ann": -0.04},
                        "half_life_bars": 24})["ann"])

    # ---- S4 评分 ---------------------------------------------------------
    full = {"l1": {"rank_ic_mean": 0.09, "rank_icir": 0.60},
            "sim": {"sharpe": 3.0, "net_ann": 0.40}}
    sc, parts = SC.score_of(full)
    ck("S4 满分区被 clip 到 3.0", sc is not None and abs(sc - 3.0) < 1e-9, f"score={sc}")
    ck("S4b 缺项 ⇒ None（不编 0）",
       SC.score_of({"l1": {"rank_ic_mean": 0.05}, "sim": {"sharpe": 1.2}})[0] is None)
    half = {"l1": {"rank_ic_mean": 0.03, "rank_icir": 0.20},
            "sim": {"sharpe": 1.0, "net_ann": 0.1257}}
    s2, p2 = SC.score_of(half)
    ck("S4c 恰好卡门槛 ⇒ 评分 = 1.0（四项各 1×权重）",
       s2 is not None and abs(s2 - 1.0) < 1e-9, f"score={s2} parts={p2}")
    # 负夏普/负年化是"定向之后还在亏钱" ⇒ 必须 0 分（2026-11-28 首轮烟测抓到的真 bug：
    # 原实现对四项一律 abs()，sharpe −0.88、闸全不过的因子拿到 0.69 分）。
    neg = {"l1": {"rank_ic_mean": 0.0057, "rank_icir": 0.032},
           "sim": {"sharpe": -0.879, "net_ann": -0.30}}
    _sn, _pn = SC.score_of(neg)
    ck("S4d 负夏普/负年化不得分（只拿 IC 那两项）",
       _sn is not None and abs(_sn - (0.35 * 0.0057 / 0.03 + 0.25 * 0.032 / 0.20)) < 1e-6,
       f"score={_sn} parts={_pn}")
    ck("S4e 负 IC 仍按 |IC| 得分（方向由符号自动翻）",
       SC.score_of({"l1": {"rank_ic_mean": -0.03, "rank_icir": -0.20},
                    "sim": {"sharpe": 1.0, "net_ann": 0.1257}})[0] is not None
       and abs(SC.score_of({"l1": {"rank_ic_mean": -0.03, "rank_icir": -0.20},
                            "sim": {"sharpe": 1.0, "net_ann": 0.1257}})[0] - 1.0) < 1e-9)

    # ---- S5 无前视：窗口**之后**置乱 ⇒ 窗口内逐位不变 -------------------
    # ⚠️ 窗口端点是**日期级、含整日**（`panel.loc["2023-01-20":"2023-02-15"]` 含 02-15 全天）：
    # 置乱范围必须按同一语义取「窗口外」，否则会误改窗口内最后一天的盘中 bar。
    w = dict(start="2023-01-20", end="2023-02-15")
    base = SC.evaluate(f, panel, template="ls", **w)
    dt = panel.index.get_level_values("datetime")
    cols = [c for c in panel.columns if c != "instrument"]
    after_end = dt >= pd.Timestamp(w["end"]) + pd.Timedelta(days=1)
    before_start = dt < pd.Timestamp(w["start"])
    inside = ~after_end & ~before_start
    rng = np.random.default_rng(99)

    def mangle(mask) -> tuple[pd.DataFrame, pd.Series]:
        p2, f2 = panel.copy(), f.copy()
        p2.loc[mask, cols] = rng.normal(100, 5, size=(int(mask.sum()), len(cols)))
        f2.loc[mask] = rng.normal(0, 1, size=int(mask.sum()))
        return p2, f2

    p_af, f_af = mangle(after_end)
    af = SC.evaluate(f_af, p_af, template="ls", **w)
    ck("S5 窗口**之后**的 bar 全乱掉 ⇒ 窗口内 l1 与回测逐键不变（不读未来）",
       af["l1"] == base["l1"] and af["sim"] == base["sim"]
       and af["gates"] == base["gates"] and af["score"] == base["score"],
       f"score {base['score']}/{af['score']}｜l1 变键={[k for k in base['l1'] if base['l1'][k] != af['l1'][k]]}")
    p_bf, f_bf = mangle(before_start)
    bf = SC.evaluate(f_bf, p_bf, template="ls", **w)
    allowed = {"ic_by_lag", "half_life_bars"}       # 滞后 IC 读**历史**（允许方向）
    ck("S5b 窗口**之前**的 bar 乱掉 ⇒ 回测逐键不变；l1 只有「读历史」的衰减项可变",
       bf["sim"] == base["sim"]
       and all(base["l1"][k] == bf["l1"][k] for k in base["l1"] if k not in allowed),
       f"变键={[k for k in base['l1'] if base['l1'][k] != bf['l1'][k]]}")
    # 反证：窗口内数据乱掉就必须变（否则说明根本没读数据）
    p_in, f_in = mangle(inside)
    inr = SC.evaluate(f_in, p_in, template="ls", **w)
    ck("S5c 反证：窗口内数据乱掉 ⇒ 结论必须变（判据真的读窗口内数据）",
       inr["l1"] != base["l1"])

    # ---- S6 near-miss / SOTA --------------------------------------------
    r_near1 = {"gates": {"n_fail": 1, "all": False}, "score": 1.0, "dup_of": None,
               "gaps": [{"gate": "ann", "now": 0.03, "need": 0.0, "ok": False,
                         "span": 0.1257}]}
    r_near2 = {"gates": {"n_fail": 1, "all": False}, "score": 0.5, "dup_of": None,
               "gaps": [{"gate": "ann", "now": -0.30, "need": 0.0, "ok": False,
                         "span": 0.1257}]}
    r_pass = {"gates": {"n_fail": 0, "all": True}, "score": 0.8, "dup_of": None,
              "l1": {"rank_ic_mean": 0.04, "rank_icir": 0.3}, "sim": {"net_ann": 0.04}}
    ck("S6 near-miss 取「未过条数少、缺口小」的那条",
       SC.pick_near_miss([r_near2, r_near1]) is r_near1)
    ck("S6b SOTA 只从三闸全过里挑（near-miss 再高分也不进）",
       SC.pick_sota([dict(r_near1, score=9.0), r_pass]) is r_pass)
    ck("S6c 全过里取 score 最高",
       SC.pick_sota([dict(r_pass, score=1.5), r_pass])["score"] == 1.5)
    ck("S6d 全过但换皮 ⇒ 不进 SOTA",
       SC.pick_sota([dict(r_pass, score=9.0, dup_of="X")]) is None)
    ck("S6e 没全过 ⇒ SOTA 空悬（None，不是随便挑一个）",
       SC.pick_sota([r_near1, r_near2]) is None)

    # ---- S7 三模板真跑 ---------------------------------------------------
    got = {}
    for t in SC.TEMPLATES:
        r = SC.evaluate(f, panel, template=t, **win)
        got[t] = r
        ck(f"S7 模板 {t} 出完整结论",
           r.get("verdict") in ("pass", "fail") and r.get("score") is not None
           and (r.get("sim") or {}).get("n_days", 0) > 0,
           f"verdict={r.get('verdict')} score={r.get('score')} "
           f"sharpe={SC._fmt(r['sim'].get('sharpe'))} leg={r['sim'].get('n_leg_med')}")
    ck("S7b 纯多模板每侧只数 = 10%×40 = 4",
       got["long"]["sim"].get("n_leg_med") == 4.0, f"{got['long']['sim'].get('n_leg_med')}")
    ck("S7c 多空模板每腿 = 5%×40 = 2 → 地板 3",
       got["ls"]["sim"].get("n_leg_med") == 3.0, f"{got['ls']['sim'].get('n_leg_med')}")
    ck("S7d 纯空模板：多头 0 只、空头 ≥3 只",
       got["short"]["sim"].get("n_names_med") == 0
       and (got["short"]["sim"].get("n_short_med") or 0) >= 3,
       f"long={got['short']['sim'].get('n_names_med')} short={got['short']['sim'].get('n_short_med')}")
    ck("S7e 调仓周期 = 半衰期（算得出时）",
       all(g["rebalance_bars"] == (g["half_life_bars"] or SC.HL_FALLBACK) for g in got.values()))

    # ---- S8 半衰期算不出来 ⇒ 退回 12 根 --------------------------------
    flat = pd.Series(1.0, index=panel.index)      # 无截面信息 ⇒ 退化
    r8 = SC.evaluate(flat, panel, template="ls", **win)
    ck("S8 退化因子：hl_fallback=True 且 rebalance_bars=12、verdict=fail",
       r8["hl_fallback"] is True and r8["rebalance_bars"] == SC.HL_FALLBACK
       and r8["verdict"] == "fail",
       f"hl={r8['half_life_bars']} rb={r8['rebalance_bars']} v={r8['verdict']}")

    # ---- S9 反馈四段 + 换手引导 ----------------------------------------
    txt = SC.feedback_contract(dict(got["ls"], factor="Fdemo"), sota=None, near=r_pass)
    need = ["Decision", "Reason", "量化对比", "下一轮方向建议", "通过验证"]
    ck("S9 反馈四段 + 假设评估齐备", all(k in txt for k in need),
       f"缺={[k for k in need if k not in txt]}")
    ck("S9b 参照为空悬时写明「SOTA 空悬，用 near-miss」", "SOTA 空悬" in txt)
    ck("S9c 成本磨损大 ⇒ 出现降换手引导",
       "降换手" in SC.feedback_contract(
           dict(got["ls"], sim=dict(got["ls"]["sim"], gross_ann=0.2,
                                    cost_leg_ann=0.15, turnover_per_day=0.6)), near=r_pass))
    ck("S9d 成本/换手健康 ⇒ 没有引导行",
       "降换手" not in SC.feedback_contract(
           dict(got["ls"], sim=dict(got["ls"]["sim"], gross_ann=0.2,
                                    cost_leg_ann=0.01, turnover_per_day=0.1)), near=r_pass))

    # ---- S10 负控：改常量 ⇒ 结论必须跟着变 ------------------------------
    weak = {"l1": {"rank_ic_mean": 0.05, "rank_icir": 0.30, "degenerate": False},
            "sim": {"net_ann": -0.05}, "half_life_bars": 12}
    base_g = SC.gates_of(weak)
    old_ann, old_lf = SC.GATE_ANN, SC.LEG_FRAC["long"]
    try:
        SC.GATE_ANN = -0.30            # 年化闸放到 −30%（弱样本 −5% ⇒ 应当变过）
        loose_g = SC.gates_of(weak)
        SC.LEG_FRAC["long"] = 0.5      # 每侧 50%
        wide = SC.evaluate(f, panel, template="long", **win)
    finally:
        SC.GATE_ANN, SC.LEG_FRAC["long"] = old_ann, old_lf
    ck("S10 年化 −5%：闸 0 时不过、闸 −30% 时过（判据真读常量）",
       base_g["ann"] is False and loose_g["ann"] is True,
       f"{base_g['ann']} → {loose_g['ann']}")
    ck("S10b leg_frac 0.10 → 0.50 ⇒ 每侧只数 4 → 20（动态规则真生效）",
       wide["sim"].get("n_leg_med") == 20.0, f"{wide['sim'].get('n_leg_med')}")

    print(f"\n结论：PASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
