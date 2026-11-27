# -*- coding: utf-8 -*-
"""纯价格腿 / 逐回合口径 + 频率不被静默改写（2026-11-26 老板口径）。

老板原话（m03541）：「这次的挖掘明确是多空组合，但是要对非资金费的，也就是纯价格腿的收益
进行要求。另外，这个频率回到 1 小时，换手放宽到 一次每天，。对策略的盈亏比有明确要求，
盈亏比最好它要能大于 1.5 以上，基础胜率在 60% 以上。」

本文件钉四件事（都能变红）：
  T1 `price_net_ann` 确实**剔除资金费**（把资金费腿改成任意值，price_net_ann 不动）；
  T2 逐回合统计与手算一致（胜率/盈亏比、未平仓单报、多空分开）；
  T3 闸⑦⑧ 只在阈值>0 时出现（缺省 0 ⇒ 老 run 的 gates 逐字不变）；
  T4 `narrow_loop` 导入时**不许**把已求值的 `eval_core` 频率改回 4h（1h 面板静默漂移的根因）。

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_price_leg.py`
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import eval_core as EC  # noqa: E402
import narrow_loop as NL  # noqa: E402

PASS = FAIL = 0


def ck(name: str, cond: bool, msg: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}" + (f"  {msg}" if msg else ""))
    else:
        FAIL += 1
        print(f"[FAIL] {name}  {msg}")


def make_panel(n_inst: int = 30, n_bar: int = 240, seed: int = 7) -> pd.DataFrame:
    """合成 1h 面板：随机游走 + 每根 bar 有资金费（用来验证 price_net 不含它）。

    ⚠️ 标的数必须 ≥ `eval_core.MIN_CS`（20），否则 `_simulate_multi` 的 `min_names`
    会把每根 bar 都跳过 ⇒ `n_days=0`、所有绩效键缺席（2026-11-26 实测踩过）。
    """
    rng = np.random.default_rng(seed)
    idx = []
    frames = []
    for i in range(n_inst):
        code = f"C{i:02d}USDT"
        ret = rng.normal(0, 0.01, n_bar)
        close = 100.0 * np.exp(np.cumsum(ret))
        high = close * (1 + np.abs(rng.normal(0, 0.003, n_bar)))
        low = close * (1 - np.abs(rng.normal(0, 0.003, n_bar)))
        open_ = np.concatenate([[close[0]], close[:-1]])
        df = pd.DataFrame({
            "instrument": code,
            "datetime": pd.date_range("2022-01-01", periods=n_bar, freq="1h"),
            "$open": open_, "$high": high, "$low": low, "$close": close,
            "$volume": rng.uniform(1e3, 1e4, n_bar),
            "$amount": close * rng.uniform(1e3, 1e4, n_bar),
            "$factor": 1.0,
            "$trades": rng.integers(100, 1000, n_bar).astype(float),
            "$taker_buy_ratio": rng.uniform(0.3, 0.7, n_bar),
            # 刻意给一笔**很大**的资金费，方便看出 price_net 里有没有它
            "$funding_sum": rng.normal(0.0, 0.01, n_bar),
            "$funding_n": np.ones(n_bar),
        })
        frames.append(df)
        idx.extend([(code, t) for t in df["datetime"]])
    panel = pd.concat(frames, ignore_index=True).set_index(["instrument", "datetime"]).sort_index()
    return panel


def factor_mom(panel: pd.DataFrame, w: int = 24) -> pd.Series:
    """反向动量分数；返回与 `panel.index`（(instrument, datetime)）对齐的 Series。

    ⚠️ `wide.stack()` 给的是 `(datetime, instrument)` —— 直接 `reindex(panel.index)` 会
    静默全 NaN（2026-11-26 实测：`s.notna().sum()==0` ⇒ `n_days=0`、所有绩效键缺席）。
    """
    c = panel["$close"].unstack("instrument")
    st = (-(c / c.shift(w) - 1.0)).stack()
    st.index = st.index.swaplevel(0, 1)
    return st.sort_index().reindex(panel.index)


def main() -> int:
    panel = make_panel()
    s = factor_mom(panel)
    kw = dict(top_n=3, exit_rank=6, bottom_n=3, exit_rank_short=6, weight_mode="tiered",
              start="2022-01-01", end="2022-12-31")

    # ---- T1 price_net_ann 不含资金费 -------------------------------------
    a = EC.simulate_strategy(s, panel, **kw)
    p2 = panel.copy()
    p2["$funding_sum"] = p2["$funding_sum"] * 20.0  # 资金费放大 20 倍
    b = EC.simulate_strategy(s, p2, **kw)
    ck("T1 资金费放大 20 倍 ⇒ funding_leg_ann 变、price_net_ann 不变",
       a.get("price_net_ann") is not None and b.get("price_net_ann") is not None
       and abs(float(a["price_net_ann"]) - float(b["price_net_ann"])) < 1e-12
       and abs(float(a.get("funding_leg_ann", 0)) - float(b.get("funding_leg_ann", 0))) > 1e-6,
       f"price {a.get('price_net_ann'):.6f} vs {b.get('price_net_ann'):.6f}; "
       f"funding {a.get('funding_leg_ann'):.4f} vs {b.get('funding_leg_ann'):.4f}")
    ck("T1b price_net_ann ≠ net_ann（否则说明资金费没被剔掉）",
       a.get("net_ann") is not None
       and abs(float(a["net_ann"]) - float(a["price_net_ann"])) > 1e-9,
       f"net {a.get('net_ann'):.4f} / price {a.get('price_net_ann'):.4f}")

    # ---- T2 逐回合统计 ---------------------------------------------------
    rts = [
        {"side": "L", "px": 0.02, "fd": -0.01, "cs": -0.002, "entry": "", "code": "A", "exit": ""},
        {"side": "L", "px": -0.01, "fd": 0.02, "cs": -0.002, "entry": "", "code": "B", "exit": ""},
        {"side": "S", "px": 0.03, "fd": 0.0, "cs": -0.001, "entry": "", "code": "C", "exit": ""},
        {"side": "S", "px": -0.03, "fd": 0.0, "cs": -0.001, "entry": "", "code": "D", "exit": ""},
    ]
    st = EC._rt_stats(rts, open_n=2)
    # 纯价格腿：L 净 +0.018 / −0.012；S 净 +0.029 / −0.031
    ck("T2 回合数/多空拆分正确", st["rt_n"] == 4 and st["rt_n_long"] == 2
       and st["rt_n_short"] == 2 and st["rt_open"] == 2,
       f"{st['rt_n']}/{st['rt_n_long']}/{st['rt_n_short']} open={st['rt_open']}")
    ck("T2b 胜率 = 2/4（纯价格腿）", abs(st["win_rate_price"] - 0.5) < 1e-12,
       f"{st['win_rate_price']}")
    ck("T2c 盈亏比 = 均盈/均亏（纯价格腿）",
       abs(st["payoff_price"] - (0.0235 / 0.0215)) < 1e-9,
       f"{st['payoff_price']:.6f}")
    ck("T2d 全成本口径把资金费算进去（与纯价格腿不同）",
       abs(st["payoff"] - st["payoff_price"]) > 1e-9,
       f"全成本 {st['payoff']:.4f} / 纯价格腿 {st['payoff_price']:.4f}")
    ck("T2e 单侧无样本 ⇒ None（不编数）", EC._rt_stats([rts[0]], 0)["payoff_price"] is None)

    # ---- T3 闸⑦⑧ 只在阈值>0 时出现 --------------------------------------
    sim = dict(a)
    old_p, old_w = NL.PAYOFF_MIN, NL.WIN_RATE_MIN
    try:
        NL.PAYOFF_MIN, NL.WIN_RATE_MIN = 0.0, 0.0
        g0, _ = NL._gates_from_sim(sim, cov=0.99, n_sell=200)
        ck("T3 阈值缺省 0 ⇒ 不出现盈亏比/胜率闸（老 run 逐字不变）",
           not any("盈亏比" in k or "胜率" in k for k in g0), f"{sorted(g0)}")
        NL.PAYOFF_MIN, NL.WIN_RATE_MIN = 1.5, 0.60
        g1, r1 = NL._gates_from_sim(sim, cov=0.99, n_sell=200)
        kp = [k for k in g1 if k.startswith("盈亏比≥")]
        kw_ = [k for k in g1 if k.startswith("胜率≥")]
        ck("T3b 阈值 1.5/60% ⇒ 两闸都出现", len(kp) == 1 and len(kw_) == 1, f"{sorted(g1)}")
        ck("T3c 读数不达标 ⇒ 判红并给理由",
           (g1[kp[0]] is False or g1[kw_[0]] is False)
           and any("盈亏比" in r or "胜率" in r for r in r1),
           f"{g1.get(kp[0])}/{g1.get(kw_[0])} 理由 {len(r1)} 条")
        # 造一个必然达标的读数
        ok = dict(sim)
        ok["payoff_price"], ok["win_rate_price"] = 2.0, 0.70
        g2, _ = NL._gates_from_sim(ok, cov=0.99, n_sell=200)
        ck("T3d 达标 ⇒ 两闸判绿", g2[kp[0]] is True and g2[kw_[0]] is True)
    finally:
        NL.PAYOFF_MIN, NL.WIN_RATE_MIN = old_p, old_w

    # ---- T3e~T3h 闸⑨「头腰差>0」（老板 2026-11-27 m05029「判为不合格」）------
    old_g, old_m = NL.TOPNEXT_GATE, NL.TOPNEXT_MIN
    try:
        NL.TOPNEXT_GATE, NL.TOPNEXT_MIN = False, 0.0
        g_off, _ = NL._gates_from_sim(sim, cov=0.99, n_sell=200, topnext_bp=-9.9)
        ck("T3e 开关关掉 ⇒ 头腰差闸不出现（复算老 run 用）",
           not any("头腰差" in k for k in g_off), f"{sorted(g_off)}")

        NL.TOPNEXT_GATE, NL.TOPNEXT_MIN = True, 0.0
        g_ok, _ = NL._gates_from_sim(sim, cov=0.99, n_sell=200, topnext_bp=2.0)
        k_ok = [k for k in g_ok if k.startswith("头腰差>")]
        ck("T3f 头腰差 +2.0bp ⇒ 闸出现且判绿", len(k_ok) == 1 and g_ok[k_ok[0]] is True,
           f"{sorted(g_ok)}")

        # 实测反例：r9_h1 的 −1.59bp（RankIC 有信息但钱在腰部）
        g_bad, r_bad = NL._gates_from_sim(sim, cov=0.99, n_sell=200, topnext_bp=-1.59)
        k_bad = [k for k in g_bad if k.startswith("头腰差>")]
        ck("T3g 头腰差 −1.59bp ⇒ 判红并给「钱全在腰部」理由",
           len(k_bad) == 1 and g_bad[k_bad[0]] is False
           and any("腰部" in r for r in r_bad), f"{g_bad.get(k_bad[0])} 理由 {len(r_bad)} 条")

        g_na, r_na = NL._gates_from_sim(sim, cov=0.99, n_sell=200, topnext_bp=None)
        k_na = [k for k in g_na if k.startswith("头腰差>")]
        ck("T3h 算不出（None）⇒ 判红且理由写明「算不出」（不许静默跳过）",
           len(k_na) == 1 and g_na[k_na[0]] is False and any("算不出" in r for r in r_na),
           f"{g_na.get(k_na[0])}")

        g_sh, _ = NL._gates_from_sim(sim, cov=0.99, n_sell=200, topnext_bp=1.2,
                                     topnext_label="空头头腰差>0bp")
        ck("T3i 空头口径用独立键名（不与多头混）",
           g_sh.get("空头头腰差>0bp") is True and not any(k.startswith("头腰差>") for k in g_sh),
           f"{sorted(g_sh)}")
    finally:
        NL.TOPNEXT_GATE, NL.TOPNEXT_MIN = old_g, old_m

    # ---- T4 narrow_loop 不许把已求值的频率改回 4h -------------------------
    # 这里 eval_core 早已导入（模块顶部），narrow_loop 也已导入；直接检查当前值没被改写。
    env_by = os.environ.get("ADATA_RESEARCH_BARS_YEAR")
    ck("T4 narrow_loop 导入后 eval_core.BARS_YEAR 与导入期环境一致",
       env_by is None or int(env_by) == EC.BARS_YEAR,
       f"env={env_by} eval_core={EC.BARS_YEAR}")
    ck("T4b scenario 的面板频率来自 eval_core（不写死 4h）",
       "横截面面板" in __import__("rd_loop").scenario("long", "price")
       and f"{365.0 * 24.0 / float(EC.BARS_YEAR):g}h 横截面面板"
       in __import__("rd_loop").scenario("long", "price"),
       f"bar_h={365.0 * 24.0 / float(EC.BARS_YEAR):g}")

    # ---- T5 scenario(objective="price") 的硬口径 -------------------------
    import rd_loop as RL
    sp = RL.scenario("long", "price")
    sm = RL.scenario("long", "mix")
    ck("T5 price 场景含「纯价格腿」「禁读资金费列」", "纯价格腿" in sp
       and "$funding_sum" in sp and "禁止" in sp)
    ck("T5b mix 场景不含这些硬口径（两口径不混）", "纯价格腿" not in sm)
    try:
        RL.RdLoop(None, Path(os.environ.get("TMP", "C:/Windows/Temp")) / "_rl_t5", sel={}, objective="oops")
        ck("T5c 非法 objective 必须报错", False)
    except ValueError:
        ck("T5c 非法 objective 必须报错", True)

    # ---- T6 加权评分公式（老板 m03853「需要有一个评分公式」）---------------
    good = {"price_net_ann": 0.20, "sharpe": 2.0, "payoff_price": 2.0, "win_rate_price": 0.70,
            "mdd": -0.10, "turnover_per_day": 0.2, "IC": 0.03, "ICIR": 0.5,
            "funding_leg_ann": 0.50}
    s1 = EC.score_of(good)
    ck("T6 达标读数 ⇒ 评分接近满分（≥0.85）", s1["score"] is not None and s1["score"] >= 0.85,
       f"{s1['score']}")
    worse = dict(good, price_net_ann=0.05)
    ck("T6b 纯价格腿年化下降 ⇒ 分数必须降低",
       EC.score_of(worse)["score"] < s1["score"],
       f"{EC.score_of(worse)['score']} < {s1['score']}")
    ck("T6c 资金费腿不进公式（只改资金费 ⇒ 分数不动）",
       abs(EC.score_of(dict(good, funding_leg_ann=-9.9))["score"] - s1["score"]) < 1e-12)
    ck("T6d 任一硬闸不过 ⇒ 分数直接 0（不给部分分）",
       EC.score_of(good, gates={"净年化>0": False})["score"] == 0.0)
    ck("T6e 读数缺失 ⇒ score=None（不编数）",
       EC.score_of({"price_net_ann": 0.1})["score"] is None)
    ck("T6f 分项可追溯（收益/IC/ICIR/夏普/盈亏比/胜率/回撤/换手都在 parts 里）",
       all(k in s1["parts"] for k in ("收益", "IC", "ICIR", "夏普", "盈亏比", "胜率", "回撤", "换手")))
    ck("T6g 高换手要扣分（换手 1.0/天 ⇒ 换手项 0）",
       EC.score_of(dict(good, turnover_per_day=1.0))["parts"]["换手"] == 0.0
       and EC.score_of(dict(good, turnover_per_day=1.0))["score"] < s1["score"])

    # ---- T6h~T6k：IC / ICIR 进公式（老板 m04555「IC、IR 应该放进评分体系，权重不能太低」）----
    s_ic_neg = EC.score_of(dict(good, IC=-0.03))
    ck("T6h 秩 IC 翻负 ⇒ 分数至少掉 0.35（0.20 权重 × 两端 2.0）",
       s_ic_neg["score"] is not None and s1["score"] - s_ic_neg["score"] >= 0.35,
       f"{s1['score']} -> {s_ic_neg['score']}")
    s_icir_neg = EC.score_of(dict(good, ICIR=-0.5))
    ck("T6i ICIR 翻负 ⇒ 分数至少掉 0.20（0.12 权重 × 两端 2.0）",
       s_icir_neg["score"] is not None and s1["score"] - s_icir_neg["score"] >= 0.20,
       f"{s1['score']} -> {s_icir_neg['score']}")
    ck("T6j 缺 IC 或缺 ICIR ⇒ score=None（评分核心项不许缺）",
       EC.score_of({k: v for k, v in good.items() if k != "IC"})["score"] is None
       and EC.score_of({k: v for k, v in good.items() if k != "ICIR"})["score"] is None)
    # 「权重不能太低」的可执行判据：IC+ICIR 合计权重必须是全公式最大一块
    w = EC.score_of(good)["parts"]
    ic_w = 0.20 + 0.12
    ck("T6k IC+ICIR 合计权重 0.32 ≥ 收益项 0.28（全公式最大一块）",
       ic_w >= 0.28 and abs(w["IC"] - 0.20) < 1e-12 and abs(w["ICIR"] - 0.12) < 1e-12,
       f"IC={w['IC']} ICIR={w['ICIR']}")

    # ---- T7/T8 按 IC 定向（老板 2026-11-27 m05029「反向族正面立项…根据 IC 的用法」）----
    # 为什么钉这两条：定向错了就等于"把反向因子当正向用"，历史上这类错静默存在过
    # （2026-11-26 空头腿方向写反，30 轮读数全废）。
    import tempfile

    # T7 向量化 RankIC 与 eval_core 逐 bar 版必须逐位一致（否则"翻不翻"会随实现漂移）
    p7 = make_panel(n_inst=30, n_bar=200, seed=21)
    close7 = p7["$close"].unstack("instrument").sort_index()
    ret7 = close7.pct_change()
    s7 = ret7.stack().swaplevel().reindex(p7.index)
    f7 = NL._rank_ic_fast(s7, p7, start=str(p7.index.get_level_values(1).min())[:10],
                          end=str(p7.index.get_level_values(1).max())[:10])
    s7_slow = EC._rank_ic_mean(s7, p7, str(p7.index.get_level_values(1).min())[:10],
                               str(p7.index.get_level_values(1).max())[:10])
    ck("T7 _rank_ic_fast 与 eval_core._rank_ic_mean 逐位一致（容差 1e-12）",
       isinstance(f7, float) and abs(f7 - s7_slow) < 1e-12, f"{f7} vs {s7_slow}")

    # T8 反向因子（收益 AR(-0.5) ⇒ 本根收益与下一根负相关）在 auto_flip 下必须翻向且转正
    def _ar_panel(n_inst: int = 30, n_bar: int = 300, seed: int = 3) -> pd.DataFrame:
        """收益 AR(-0.5) 的合成 4h 面板 ⇒「本根收益」天然是**反向**因子。

        ⚠️ 列名必须带 `$` 前缀（`$close`/`$open`/…），与 `panel_crypto` 的真实面板一致；
        2026-11-27 实测：写成 `close` 会让因子文件里 `panel['$close']` 直接 KeyError。
        """
        rng = np.random.default_rng(seed)
        rows = []
        for i in range(n_inst):
            code = f"A{i:02d}USDT"
            r = np.zeros(n_bar)
            eps = rng.normal(0, 0.01, n_bar)
            for t in range(1, n_bar):
                r[t] = -0.5 * r[t - 1] + eps[t]     # 负自相关：上一根涨 ⇒ 下一根倾向跌
            close = 100.0 * np.exp(np.cumsum(r))
            dates = pd.date_range("2022-01-01", periods=n_bar, freq="4h")
            rows.append(pd.DataFrame({"instrument": code, "datetime": dates, "$close": close}))
        df = pd.concat(rows)
        df["$open"] = df.groupby("instrument")["$close"].shift(1).fillna(df["$close"])
        df["$high"] = df[["$close", "$open"]].max(axis=1) * 1.001
        df["$low"] = df[["$close", "$open"]].min(axis=1) * 0.999
        df["$volume"] = 1.0
        df["$amount"] = df["$close"]
        df["$factor"] = 1.0
        df["$funding_sum"] = 0.0
        df["$funding_n"] = 0.0
        df["$trades"] = 1.0
        df["$taker_buy_ratio"] = 0.5
        return df.set_index(["instrument", "datetime"]).sort_index()

    p8 = _ar_panel()
    code8 = (
        "def calculate_factor(panel):\n"
        "    close = panel['$close'].unstack('instrument').sort_index()\n"
        "    ret = close / close.shift(1) - 1.0\n"
        "    return ret.stack().swaplevel().reindex(panel.index)\n")
    tmp8 = Path(tempfile.mkdtemp()) / "factor_neg.py"
    tmp8.write_text(code8, encoding="utf-8")
    ev_off = NL.evaluate(tmp8, p8, auto_flip=False)
    ev_on = NL.evaluate(tmp8, p8, auto_flip=True)
    ck("T8 auto_flip=False ⇒ 不翻向且 RankIC 为负（真的是反向因子）",
       ev_off.get("ok") and ev_off["metrics"]["翻向(auto_flip)"] is False
       and isinstance(ev_off["metrics"]["RankIC(dev,正向)"], float)
       and ev_off["metrics"]["RankIC(dev,正向)"] < 0,
       f"翻向={ev_off.get('metrics', {}).get('翻向(auto_flip)')} "
       f"RankIC={ev_off.get('metrics', {}).get('RankIC(dev,正向)')}")
    ck("T8b auto_flip=True ⇒ 翻向=True，且净年化由负转正（反向族正面立项）",
       ev_on.get("ok") and ev_on["metrics"]["翻向(auto_flip)"] is True
       and (ev_on["metrics"]["净年化(可交易,dev)"] or -1) > 0
       > (ev_off["metrics"]["净年化(可交易,dev)"] or 0),
       f"净年化 {ev_off['metrics']['净年化(可交易,dev)']:.3f} -> "
       f"{ev_on['metrics']['净年化(可交易,dev)']:.3f}")
    # T8c 正向因子在 auto_flip 下必须**不翻**、且读数逐位不变（翻向不许误伤正因子）
    code8b = (
        "def calculate_factor(panel):\n"
        "    close = panel['$close'].unstack('instrument').sort_index()\n"
        "    ret = close / close.shift(1) - 1.0\n"
        "    return (-ret).stack().swaplevel().reindex(panel.index)\n")
    tmp8b = Path(tempfile.mkdtemp()) / "factor_pos.py"
    tmp8b.write_text(code8b, encoding="utf-8")
    ev_pos_off = NL.evaluate(tmp8b, p8, auto_flip=False)
    ev_pos_on = NL.evaluate(tmp8b, p8, auto_flip=True)
    ck("T8c 正向因子 ⇒ auto_flip 不翻，两跑净年化逐位相同（不误伤）",
       ev_pos_on.get("ok") and ev_pos_on["metrics"]["翻向(auto_flip)"] is False
       and abs((ev_pos_on["metrics"]["净年化(可交易,dev)"] or 0)
               - (ev_pos_off["metrics"]["净年化(可交易,dev)"] or 0)) < 1e-12,
       f"翻向={ev_pos_on.get('metrics', {}).get('翻向(auto_flip)')} "
       f"{ev_pos_off['metrics']['净年化(可交易,dev)']:.4f} vs "
       f"{ev_pos_on['metrics']['净年化(可交易,dev)']:.4f}")

    # T9 换仓口径（2026-11-27 老板 m05694「为什么现在是每根都换？它半衰期 12 根」）：
    #   ① 缺省（三个新参都不传）⇒ 传给 sim 的 kw 里**不许出现** hold_band / rebalance_bars
    #      （老读数逐位不变的硬保证）②`hl_rebalance=True` ⇒ 必须显式传 hold_band=False +
    #      正整数 rebalance_bars，并在 metrics 里留痕 ③显式 rebalance_bars 优先于半衰期。
    _orig_sim = EC.simulate_strategy
    _seen: list[dict] = []

    def _spy(*a, **k):
        _seen.append(dict(k))
        return _orig_sim(*a, **k)

    def _grab(n=1):
        try:
            z = _seen.pop()
        except IndexError:
            return None
        return z

    EC.simulate_strategy = _spy
    try:
        _seen.clear()
        NL.evaluate(tmp8b, p8, auto_flip=False)
        kw0 = _grab()
        ck("T9 缺省不传换仓参数 ⇒ sim kw 无 hold_band / rebalance_bars（老读数逐位不变的保证）",
           kw0 is not None and "hold_band" not in kw0 and "rebalance_bars" not in kw0,
           f"kw 里多出 = {sorted(set(kw0 or {}) & {'hold_band', 'rebalance_bars'})}")
        _seen.clear()
        ev_hl = NL.evaluate(tmp8b, p8, auto_flip=False, hl_rebalance=True)
        kw1 = _grab()
        ck("T9b hl_rebalance=True ⇒ hold_band=False + 正整数 rebalance_bars（半衰期换仓真接进 sim）",
           kw1 is not None and kw1.get("hold_band") is False
           and isinstance(kw1.get("rebalance_bars"), int) and kw1["rebalance_bars"] >= 1,
           f"hold_band={None if kw1 is None else kw1.get('hold_band')} "
           f"rebalance_bars={None if kw1 is None else kw1.get('rebalance_bars')}")
        ck("T9c hl_rebalance ⇒ metrics 留痕写清口径（否则读者分不清是半衰期还是滞回带）",
           ev_hl.get("ok") and isinstance(ev_hl["metrics"].get("换仓口径"), str)
           and "半衰期" in ev_hl["metrics"]["换仓口径"]
           and ev_hl["metrics"].get("半衰期(根)") == kw1.get("rebalance_bars"),
           f"口径={ev_hl.get('metrics', {}).get('换仓口径')} "
           f"半衰期={ev_hl.get('metrics', {}).get('半衰期(根)')}")
        _seen.clear()
        NL.evaluate(tmp8b, p8, auto_flip=False, hl_rebalance=True, rebalance_bars=48)
        kw2 = _grab()
        ck("T9d 显式 rebalance_bars 优先（可做敏感性扫描）",
           kw2 is not None and kw2.get("rebalance_bars") == 48 and kw2.get("hold_band") is False,
           f"rebalance_bars={None if kw2 is None else kw2.get('rebalance_bars')}")
        # 口径切换必须真的改变读数（用真实 4h 面板跑，别只验证参数字符串）
        _seen.clear()
        _hl_turn = ev_hl["metrics"].get("换手/天")
        ck("T9e 半衰期口径下换手显著低于逐 bar 重排（不是只换了标签）",
           isinstance(_hl_turn, (int, float))
           and isinstance(ev_pos_off["metrics"].get("换手/天"), (int, float))
           and _hl_turn < ev_pos_off["metrics"]["换手/天"],
           f"半衰期 {_hl_turn} vs 滞回带 {ev_pos_off['metrics'].get('换手/天')}")
    finally:
        EC.simulate_strategy = _orig_sim

    print(f"\nPASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
