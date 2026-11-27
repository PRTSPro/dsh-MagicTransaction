# -*- coding: utf-8 -*-
"""`factor_metrics`（L1 因子层）回归 —— 每一例都能变红。

红/绿判据 = 末尾 `PASS=.. FAIL=..`（`FAIL>0` ⇒ rc=1）。
刻意不 import `eval_core`/`narrow_loop`：L1 是纯面板数学，不该被"必须先 apply_env"的
频率陷阱传染（见 `factor_metrics` 模块 docstring）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import numpy as np
import pandas as pd

import factor_metrics as FM

PASS = 0
FAIL = 0

START, END = "2022-01-01", "2024-12-31"


def ck(name: str, cond: bool, msg: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}")
    else:
        FAIL += 1
        print(f"[FAIL] {name}  {msg}")


# ------------------------------------------------------------------ 造数
COLS = [f"C{i:02d}USDT" for i in range(80)]
IDX = pd.date_range("2022-01-01", periods=400, freq="4h")


def grid(n_bar: int = 300, n_inst: int = 40, seed: int = 1) -> pd.DataFrame:
    """因子/收益的合成宽表（**与 close 无关**，避免"用收益造因子"的自证循环）。"""
    rng = np.random.default_rng(seed)
    return pd.DataFrame(rng.normal(size=(n_bar, n_inst)), index=IDX[:n_bar], columns=COLS[:n_inst])


def to_mi(wide: pd.DataFrame, name: str = "f") -> pd.Series:
    s = wide.stack()
    s.index = s.index.set_names(["datetime", "instrument"])
    return s.swaplevel("instrument", "datetime").sort_index().rename(name)


def close_of(ret: pd.DataFrame) -> pd.DataFrame:
    """把「逐 bar 收益表」积成收盘价：`close[t+1] = close[t]*(1+ret[t])` ⇒ `ret_next[t]=ret[t]`。"""
    return (1.0 + ret.fillna(0.0)).cumprod()


def panel_of(close: pd.DataFrame, col: str = "$close") -> pd.DataFrame:
    return pd.DataFrame({col: to_mi(close, col)})


def run_ret(ret: pd.DataFrame, *, horizon: int = 1, col: str = "$close", neg: bool = False,
            start: str = START, end: str = END) -> dict:
    close = close_of(ret)
    fac = to_mi(close.shift(-horizon) / close - 1.0, "fwd")
    if neg:
        fac = fac * -1.0
    return FM.l1_metrics(fac, panel_of(close, col), start=start, end=end, horizon=horizon)


def by_rank(ret_profile: np.ndarray, g: pd.DataFrame) -> pd.DataFrame:
    """按**因子横截面排名**（降序）给每只标的指定收益 —— 用来造"已知单调关系"。"""
    r = g.rank(axis=1, ascending=False, method="first").to_numpy(dtype=int)
    return pd.DataFrame(ret_profile[r], index=g.index, columns=g.columns)


def expect_raise(fn) -> str:
    try:
        fn()
    except ValueError as exc:
        return f"ValueError:{exc}"
    return ""


# ------------------------------------------------------------------ 用例
def main() -> int:
    g = grid()
    w_ref = g.to_numpy()
    s = to_mi(g, "f")

    # ---- as_wide ------------------------------------------------------------
    w1 = FM.as_wide(s)
    ck("T01 as_wide: Series(MultiIndex instrument,datetime) ⇒ 宽表同值",
       w1.shape == g.shape and np.allclose(w1.to_numpy(), w_ref) and isinstance(w1.index, pd.DatetimeIndex))

    s2 = s.swaplevel("instrument", "datetime").sort_index()
    w2 = FM.as_wide(s2)
    ck("T02 as_wide: 层序反了 (datetime,instrument) 也能救回来", np.allclose(w2.to_numpy(), w_ref))

    w3 = FM.as_wide(g)
    ck("T03 as_wide: 宽表输入原样（内容同值、返回副本）",
       w3 is not g and np.allclose(w3.to_numpy(), w_ref))
    _err = ""
    try:
        FM.as_wide(pd.Series([1.0, 2.0], index=pd.date_range("2022-01-01", periods=2)))
    except TypeError as exc:
        _err = str(exc)
    ck("T04 as_wide: 单层 index 的 Series ⇒ TypeError（说不清哪个轴是标的）", bool(_err), _err)

    # ---- IC 方向 ------------------------------------------------------------
    ret = grid(seed=11) * 0.01
    m_perf = run_ret(ret)
    ck("T05 完美前视因子 ⇒ ic_mean≈+1 且 rank_ic_mean≈+1",
       m_perf["ic_mean"] > 0.999 and m_perf["rank_ic_mean"] > 0.999,
       f"ic={m_perf['ic_mean']} ric={m_perf['rank_ic_mean']}")
    m_neg = run_ret(ret, neg=True)
    ck("T06 完美前视因子取负 ⇒ ic≈−1 且 rank_ic≈−1",
       m_neg["ic_mean"] < -0.999 and m_neg["rank_ic_mean"] < -0.999,
       f"ic={m_neg['ic_mean']} ric={m_neg['rank_ic_mean']}")
    ck("T07 完美因子 ic_pos_share=1.0 / 取负=0.0（IC 方向一致）",
       m_perf["ic_pos_share"] == 1.0 and m_neg["ic_pos_share"] == 0.0,
       f"pos={m_perf['ic_pos_share']}/{m_neg['ic_pos_share']}")

    # ---- 退化 ---------------------------------------------------------------
    const = to_mi(pd.DataFrame(1.0, index=IDX[:300], columns=COLS[:40]), "c")
    m_const = FM.l1_metrics(const, panel_of(close_of(ret)), start=START, end=END)
    ck("T08 常量因子 ⇒ degenerate=True 且 distinct_med==1",
       m_const["degenerate"] is True and m_const["distinct_med"] == 1.0,
       f"deg={m_const['degenerate']} distinct={m_const['distinct_med']}")
    ck("T09 常量因子 ⇒ ic/rank_ic 全是 None（不编 0）",
       m_const["rank_ic_mean"] is None and m_const["ic_mean"] is None)

    # ---- fail-closed --------------------------------------------------------
    close = close_of(ret)
    pnl = panel_of(close)
    nan_fac = to_mi(pd.DataFrame(np.nan, index=IDX[:300], columns=COLS[:40]), "n")
    e1 = expect_raise(lambda: FM.l1_metrics(nan_fac, pnl, start=START, end=END))
    ck("T10 全 NaN 因子 ⇒ ValueError（消息点名对齐问题）", "对齐后全为空" in e1, e1)

    empty = pd.Series(dtype=float, index=pd.MultiIndex.from_arrays([[], []],
                     names=["instrument", "datetime"]))
    e2 = expect_raise(lambda: FM.l1_metrics(empty, pnl, start=START, end=END))
    ck("T11 空因子 ⇒ ValueError", "因子为空" in e2, e2)

    e3 = expect_raise(lambda: FM.l1_metrics(s, pnl, start="2030-01-01", end="2030-12-31"))
    ck("T12 窗口落在数据之外 ⇒ ValueError", "没有任何 bar" in e3, e3)

    g15 = grid(n_bar=300, n_inst=15, seed=4)
    close15 = close_of(grid(n_bar=300, n_inst=15, seed=5) * 0.01)
    e4 = expect_raise(lambda: FM.l1_metrics(to_mi(g15), panel_of(close15), start=START, end=END))
    ck(f"T13 每 bar 只有 15 只（<MIN_CS={FM.MIN_CS}）⇒ ValueError（样本不足不硬算）",
       "没有一根 bar" in e4, e4)

    # ---- 覆盖度 -------------------------------------------------------------
    g60 = grid(n_bar=200, n_inst=60, seed=21)
    close60 = close_of(grid(n_bar=200, n_inst=60, seed=22) * 0.01)
    mask = pd.DataFrame(np.random.default_rng(7).random(g60.shape) < 0.5,
                        index=g60.index, columns=g60.columns)
    half = to_mi(g60.where(mask))
    m_half = FM.l1_metrics(half, panel_of(close60), start=START, end=END)
    ck("T14 一半格子置 NaN ⇒ coverage≈0.5 且仍算得出来",
       abs(m_half["coverage"] - 0.5) < 0.05 and m_half["n_bars"] > 50,
       f"coverage={m_half['coverage']} n_bars={m_half['n_bars']}")

    # ---- 分桶单调 -----------------------------------------------------------
    m_mono = run_ret(grid(seed=31) * 0.01)
    ks = ["b1_1", "b1_3", "b1_5", "b6_10", "b11_20", "b21_40", "bottom"]
    ck("T15 缺省 buckets 的键名与口径一致（7 个键全在）",
       set(ks) <= set(m_mono["buckets"]), f"实得 {sorted(m_mono['buckets'])}")
    means = [m_mono["buckets"][k]["mean_bp"] for k in ks]
    ck("T16 线性因子 ⇒ 分桶均值严格单调递减（含 bottom 最低）",
       all(a > b for a, b in zip(means, means[1:])), f"{[round(x, 3) for x in means]}")
    ck("T17 分桶 t 值同向为正（前 5 名）",
       m_mono["buckets"]["b1_5"]["t"] > 0 and m_mono["buckets"]["b1_5"]["mean_bp"] > 0)
    ck("T18 top−next 为正且显著", m_mono["top_minus_next_bp"] > 0 and m_mono["top_minus_next_t"] > 0,
       f"{m_mono['top_minus_next_bp']} bp t={m_mono['top_minus_next_t']}")
    ck("T19 top−bottom 价差 > top−next 价差（底部更差）",
       m_mono["top_minus_bottom_bp"] > m_mono["top_minus_next_bp"] > 0,
       f"tb={m_mono['top_minus_bottom_bp']} tn={m_mono['top_minus_next_bp']}")

    # ---- 「底部主导」的合成因子：top−next 仍应为正 ---------------------------
    gb = grid(seed=41)
    n_inst = gb.shape[1]
    prof = np.zeros(n_inst + 1)
    prof[1:6] = 0.0010      # 前 5 名：同样好（顶部无区分度）＝ 10bp
    prof[6:11] = 0.0008     # 第 6~10 名：只差一点点 ＝ 8bp
    prof[n_inst - 4:n_inst + 1] = -0.0030   # 最后 5 名：重罚 −30bp（信息集中在这里）
    m_bot = run_ret(by_rank(prof, gb))
    ck("T20 底部主导的因子 ⇒ top−next 仍为正（不靠顶部区分度）",
       m_bot["top_minus_next_bp"] > 0,
       f"tn={m_bot['top_minus_next_bp']}")
    ck("T21 底部主导的因子 ⇒ top−bottom ≫ top−next（>5 倍）",
       m_bot["top_minus_bottom_bp"] > 5 * m_bot["top_minus_next_bp"],
       f"tb={m_bot['top_minus_bottom_bp']} tn={m_bot['top_minus_next_bp']}")
    ck("T22 bottom 桶均值 ≈ −30bp（造数就是这样）",
       abs(m_bot["buckets"]["bottom"]["mean_bp"] + 30.0) < 5.0,
       f"{m_bot['buckets']['bottom']['mean_bp']}")

    # ---- IC 衰减 / 半衰期 ---------------------------------------------------
    rho = 0.7
    rng = np.random.default_rng(3)
    ar = np.zeros((300, 40))
    ar[0] = rng.normal(size=40)
    for t in range(1, 300):
        ar[t] = rho * ar[t - 1] + rng.normal(size=40)
    ar_df = pd.DataFrame(ar, index=IDX[:300], columns=COLS[:40])
    ret_ar = ar_df / ar_df.abs().max().max() * 0.02      # 收益 = 因子本身 ⇒ ic(L) ≈ ρ^L
    close_ar = close_of(ret_ar)
    m_ar = FM.l1_metrics(to_mi(ar_df), panel_of(close_ar), start=START, end=END)
    lag_keys = sorted(m_ar["ic_by_lag"])
    ck("T23 ic_by_lag 键 = 传入 lags（1,2,3,6,12,24,48）",
       lag_keys == [1, 2, 3, 6, 12, 24, 48], f"{lag_keys}")
    decay = [m_ar["ic_by_lag"][k] for k in (1, 2, 3, 6)]
    ck("T24 AR(1) 因子 ⇒ ic 随滞后单调衰减", all(a > b for a, b in zip(decay, decay[1:])),
       f"{[round(x, 3) for x in decay]}")
    hl = m_ar["half_life_bars"]
    ck("T25 AR(1) ρ=0.7 ⇒ 半衰期落在 2~6 根（理论 ≈3）", hl is not None and 2 <= hl <= 6, f"hl={hl}")

    # ---- horizon ------------------------------------------------------------
    close_h = close_of(grid(seed=51) * 0.01)
    fac_h = to_mi(close_h.shift(-2) / close_h - 1.0, "fwd2")
    m_h = FM.l1_metrics(fac_h, panel_of(close_h), start=START, end=END, horizon=2)
    ck("T26 horizon=2 ⇒ 与 2 根 bar 前瞻收益对齐（rank_ic≈+1）",
       m_h["rank_ic_mean"] > 0.999 and m_h["horizon"] == 2, f"ric={m_h['rank_ic_mean']}")

    # ---- 列名兼容 -----------------------------------------------------------
    m_c = run_ret(ret, col="close")
    ck("T27 面板列名为 close（无 $ 前缀）也能吃",
       abs(m_c["rank_ic_mean"] - m_perf["rank_ic_mean"]) < 1e-9)

    # ---- 打分 ---------------------------------------------------------------
    full = {"n_bars": 100, "degenerate": False, "rank_ic_mean": 0.06, "rank_ic_std": 0.02,
            "rank_icir": 1.2, "top_minus_next_bp": 9.0, "top_minus_bottom_t": 4.0}
    ck("T28 l1_score: 四项都封顶 ⇒ +1.0", FM.l1_score(full) == 1.0, f"{FM.l1_score(full)}")
    rev = dict(full, rank_ic_mean=-0.06, rank_icir=-1.2, top_minus_next_bp=-9.0,
               top_minus_bottom_t=-4.0)
    ck("T29 l1_score: 全部反向封顶 ⇒ −1.0", FM.l1_score(rev) == -1.0, f"{FM.l1_score(rev)}")
    half_ic = dict(full, rank_ic_mean=0.015, rank_icir=0.0, top_minus_next_bp=0.0,
                   top_minus_bottom_t=0.0)
    ck("T30 l1_score: 只 IC 半格 ⇒ 0.20（权重 0.40 的一半）",
       abs(FM.l1_score(half_ic) - 0.20) < 1e-9, f"{FM.l1_score(half_ic)}")
    ck("T31 l1_score: degenerate ⇒ None", FM.l1_score(dict(full, degenerate=True)) is None)
    ck("T32 l1_score: n_bars<50 ⇒ None（样本太少不打分）",
       FM.l1_score(dict(full, n_bars=49)) is None)
    ck("T33 l1_score: 缺 rank_ic_mean ⇒ None（主判据缺了不许排分）",
       FM.l1_score({k: v for k, v in full.items() if k != "rank_ic_mean"}) is None)
    ck("T34 l1_score: 常数/完美因子（ic_std=0, 均值≠0）⇒ 按满分计",
       FM.l1_score(dict(full, rank_icir=None, rank_ic_std=0.0)) == 1.0)
    ck("T35 完美前视因子的真实 L1 分明细 ⇒ +1.0", FM.l1_score(m_perf) == 1.0,
       f"{FM.l1_score(m_perf)}")

    # ---- 摘要 / JSON 安全 ----------------------------------------------------
    txt = FM.l1_text(m_mono)
    ck("T36 l1_text 含关键字段（RankIC/ICIR/半衰期/L1分）",
       all(t in txt for t in ("RankIC", "ICIR", "半衰期", "L1分")), txt)
    ck("T37 l1_text 空输入不炸", FM.l1_text({}) == "L1：无明细")
    try:
        blob = json.dumps(m_mono, allow_nan=False, ensure_ascii=False)
        safe = len(blob) > 100
    except ValueError as exc:      # NaN / Inf 混进来就会在这里炸
        safe = False
        blob = str(exc)
    ck("T38 L1 结果可 JSON 序列化（无 NaN/Inf 泄漏 ⇒ 能直接落 jsonl）", safe, blob[:120])
    ck("T39 n_bars / horizon / min_cs 是原生 int",
       all(type(m_mono[k]) is int for k in ("n_bars", "n_ic", "horizon", "min_cs")))

    print(f"\nPASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
