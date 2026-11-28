# -*- coding: utf-8 -*-
"""换仓节奏（半衰期换仓）/ 取消滞回带 / dev 定向 / 2022 起点（2026-11-27 老板令）。

老板三条决定（m05029 原话摘要）：
  ① 「取消滞回带吧，改为半衰期换仓」⇒ `rebalance_bars=H` 只在每 H 根 bar 重排，
     之间**股数不动**（权重随价格漂移，不拉回目标）；`hold_band=False` 重排时不带 keep 带；
  ② 「反向族正面立项，按 IC 用法决定怎么用」⇒ `auto_flip` 用 **dev 段** RankIC 定向，
     负 IC 就把分数取负，**绝不看 OOS**；
  ③ 「都统一到 2022 年起」⇒ `eval_core.DEV_START = "2022-01-01"`（`ADATA_EVAL_DEV_START` 可覆盖）。

本文件钉住的判据（每条都能变红）：
  T1 缺省调用与 HEAD 版 `eval_core` **逐键逐位相同**（老读数不因本次改造漂移）
  T2 `rebalance_bars=H` ⇒ 换手 ≈ 1/H；`n_rebalances` = 重排 bar 数
  T3 重排之间**股数不变**：某标的翻倍后权重比 = 2（老口径恒 1），Σ|w| 保持 1
  T4 `hold_band=False` 立刻换出掉到 k+1 的持仓；`True` 在 exit_rank 内留着
  T5 `auto_flip`：负 IC ⇒ 翻向且净年化由负转正；正 IC ⇒ 不翻且与 auto_flip=False 逐位相同；
     `_rank_ic_mean` 与 `factor_metrics.l1_metrics()["rank_ic_mean"]` 对拍
  T6 `auto_flip` 只看 dev：OOS 段（IC 正、价格 ×3）改掉后 dev 指标逐位不变
  T7 fail-closed：`rebalance_bars=0/-1` ⇒ ValueError；纯多等权 + 新参数 ⇒ ValueError；
     `hold_band=None` ⇒ 等同缺省
  T8 `DEV_START == "2022-01-01"`，`ADATA_EVAL_DEV_START` 可被 env 覆盖

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_rebalance_hold.py`
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import eval_core as EC  # noqa: E402
import factor_metrics as FM  # noqa: E402

PASS = FAIL = 0
HERE = Path(__file__).resolve()
APP_DIR = HERE.parents[1]          # apps/research_lab
REPO = HERE.parents[3]             # E:\A-data


def ck(name: str, cond: bool, msg: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}" + (f"  {msg}" if msg else ""))
    else:
        FAIL += 1
        print(f"[FAIL] {name}  {msg}")


# ------------------------------------------------------------------ 工具
def make_panel(n_inst: int = 25, bars=None, start: str = "2022-01-01",
               freq: str = "4h", mode: str = "rw", seed: int = 11,
               fund: bool = False) -> pd.DataFrame:
    """合成面板（MultiIndex=instrument,datetime）。标的数必须 ≥ `eval_core.MIN_CS`(20)。

    mode="rw"   = 随机游走（rd 小，避免复合年化爆成 inf）；
    mode="flat" = 全部 100 元不动（只看换手/权重，收益恒 0）。
    """
    rng = np.random.default_rng(seed)
    if bars is None:
        bars = pd.date_range(start, periods=120, freq=freq)
    bars = pd.DatetimeIndex(bars)
    frames = []
    for i in range(n_inst):
        code = f"C{i:02d}USDT"
        if mode == "flat":
            close = np.full(len(bars), 100.0)
        else:
            close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.001, len(bars))))
        df = pd.DataFrame({
            "instrument": code, "datetime": bars,
            "$open": np.concatenate([[close[0]], close[:-1]]),
            "$high": close * 1.001, "$low": close * 0.999, "$close": close,
            "$volume": 1e3, "$amount": 1e5, "$factor": 1.0,
        })
        if fund:
            df["$funding_sum"] = rng.normal(0.0, 1e-4, len(bars))
            df["$funding_n"] = 1.0
        frames.append(df)
    return (pd.concat(frames, ignore_index=True)
            .set_index(["instrument", "datetime"]).sort_index())


def to_series(wide: pd.DataFrame) -> pd.Series:
    """宽表（datetime × instrument）→ 因子 Series（(instrument, datetime) 索引）。

    ⚠️ `stack()` 给的是 `(datetime, instrument)` —— 必须 swaplevel，否则
    `_factor_wide` 认得（它会自己 swaplevel），但直接 reindex 面板会静默全 NaN。
    """
    st = wide.stack()
    st.index = st.index.swaplevel(0, 1)
    return st.sort_index()


def factor_mom(panel: pd.DataFrame, w: int = 24) -> pd.Series:
    c = panel["$close"].unstack("instrument")
    return to_series(-(c / c.shift(w) - 1.0))


def factor_fwd(panel: pd.DataFrame, sign: float = 1.0) -> pd.Series:
    """**完美预测**因子：sign=+1 正 IC（分数 = 下一根 bar 收益），sign=-1 负 IC。"""
    c = panel["$close"].unstack("instrument")
    return to_series(sign * (c.shift(-1) / c - 1.0))


def factor_rank_const(panel: pd.DataFrame, flip_after: int | None = None) -> pd.Series:
    """常数名次因子：默认 C00 最好 … C24 最差；`flip_after` 给定时，
    从该 bar 起把 C00 挪到第 4 名（k=3 之外、exit_rank=6 之内）。"""
    c = panel["$close"].unstack("instrument")
    codes = list(c.columns)
    base = np.array([float(len(codes) - i) for i in range(len(codes))])
    out = pd.DataFrame(np.tile(base, (len(c.index), 1)),
                       index=c.index, columns=c.columns)
    if flip_after is not None:
        order = [codes[1], codes[2], codes[3], codes[0]] + codes[4:]
        for j, cd in enumerate(order):
            out.iloc[flip_after:, out.columns.get_loc(cd)] = float(len(codes) - j)
    return to_series(out)


def factor_noise(panel: pd.DataFrame, seed: int = 5) -> pd.Series:
    """**i.i.d.** 因子（每 bar 独立随机名次）。

    用来量换手：名次无记忆 ⇒ 「一次重排换掉几只」与 H 无关 ⇒ 每 bar 平均换手 ∝ 1/H。
    （用动量这类持续性因子会失真：H 越大，一次重排累积的名次变化越多，比值被压平。）
    """
    c = panel["$close"].unstack("instrument")
    rng = np.random.default_rng(seed)
    return to_series(pd.DataFrame(rng.normal(size=(len(c.index), len(c.columns))),
                                  index=c.index, columns=c.columns))


def _eq(x, y, tol: float = 1e-12) -> bool:
    """递归逐键比对；float 用相对容差（NaN == NaN）。"""
    if isinstance(x, dict):
        return (isinstance(y, dict) and set(x) == set(y)
                and all(_eq(x[k], y[k], tol) for k in x))
    if isinstance(x, (list, tuple)):
        return (isinstance(y, (list, tuple)) and len(x) == len(y)
                and all(_eq(a, b, tol) for a, b in zip(x, y)))
    if isinstance(x, bool) or isinstance(y, bool):
        return bool(x) == bool(y)
    if isinstance(x, (int, float, np.floating)) or isinstance(y, (int, float, np.floating)):
        xf, yf = float(x), float(y)
        if xf != xf and yf != yf:
            return True
        if xf != xf or yf != yf:
            return False
        return abs(xf - yf) <= tol * max(1.0, abs(xf), abs(yf))
    return x == y


def _maxdiff(a: dict, b: dict, label: str) -> str:
    """报告两个 sim 返回里 float 键的最大绝对差（证据用，不参与判定）。"""
    worst, wkey = 0.0, ""
    for k in a:
        if isinstance(a[k], float) and isinstance(b.get(k), float):
            d = abs(float(a[k]) - float(b[k]))
            if d == d and d > worst:
                worst, wkey = d, k
    return f"max|Δ|={worst:.3e}@{wkey or '-'} ({label})"


#: T1 的基线版本：**改造前**的 `eval_core.py`。
#: ⚠️ 不能用 `HEAD`：改造一旦提交，HEAD 就变成"新版本"，基线跟会着漂 ⇒ 判据自废（2026-11-27 实测：
#: 提交 `00d36b87` 之后 5 条 T1x 全红，报"新增键=[]"）。这里钉死改造前的那个提交。
BASE_REV = "114fc7d6"


def load_head_module():
    """把 `git show <BASE_REV>:apps/research_lab/eval_core.py` 装成独立模块（T1 的基线）。"""
    src = subprocess.run(
        ["git", "-C", str(REPO), "show", f"{BASE_REV}:apps/research_lab/eval_core.py"],
        capture_output=True, check=True).stdout
    d = Path(tempfile.mkdtemp(prefix="eval_head_"))
    p = d / "eval_core_head.py"
    p.write_bytes(src)
    spec = importlib.util.spec_from_file_location("eval_core_head", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["eval_core_head"] = mod
    spec.loader.exec_module(mod)
    return mod


def _raises(fn) -> str:
    """跑一次，返回异常类名（'' = 没抛）。"""
    try:
        fn()
    except Exception as e:                                    # noqa: BLE001
        return type(e).__name__
    return ""


# ------------------------------------------------------------------ 主流程
def main() -> int:
    panel = make_panel(n_inst=25, bars=pd.date_range("2022-01-01", periods=120, freq="4h"))
    s_mom = factor_mom(panel)
    win = dict(start="2022-01-01", end="2022-12-31")
    codes = [f"C{i:02d}USDT" for i in range(25)]

    # ================= T1 缺省路径与 HEAD 版逐位相同 =================
    old = load_head_module()
    tradable = set(codes[:20])
    sf = to_series(-panel["$close"].unstack("instrument").pct_change(6))
    cases = [
        ("T1a 纯多等权", dict(top_n=3, exit_rank=6)),
        ("T1b 纯多等权+tradable", dict(top_n=4, exit_rank=8, tradable=tradable)),
        ("T1c 多空等权", dict(top_n=3, exit_rank=6, bottom_n=2, exit_rank_short=4)),
        ("T1d 多空分层", dict(top_n=4, exit_rank=7, bottom_n=3,
                              exit_rank_short=5, weight_mode="tiered")),
        ("T1e 多空分层+独立空头分数+targets", dict(
            top_n=3, exit_rank=6, bottom_n=2, exit_rank_short=4,
            weight_mode="tiered", short_factor=sf, collect_targets=True)),
    ]
    for name, kw in cases:
        r_new = EC.simulate_strategy(s_mom, panel, **kw, **win)
        r_old = old.simulate_strategy(s_mom, panel, **kw, **win)
        extra = set(r_new) - set(r_old)
        # 只增不减：允许新增的键必须在这里逐字列出（新增一个就得改这里 ⇒ 逼人想清楚）
        same = (_eq({k: r_new[k] for k in r_old}, r_old) and extra == {
            "rebalance_bars", "hold_band", "n_rebalances", "flip_applied",
            # 2026-11-28 老板令：m02675 起三闸（RankIC/ICIR/年化>0）⇒ 闸键三键，夏普/半衰期降参考线
            "gate_ann", "gate_sharpe", "gate_funding_credit_ann",
            # 2026-11-28 DEF-20261128-03：爆仓不再报 nan，改报 blowup=True + 年化族 None
            # ⇒ 新增这两键是**缺陷修复的直接后果**（取值另有 test_blowup_ann.py 20 例钉住）
            "blowup", "blowup_bar"})
        ck(name + " 与 HEAD 逐键相同", same,
           _maxdiff(r_new, r_old, name) + f" 新增键={sorted(extra)}")
    # 老键一个都不许丢（只增不减）
    r_new = EC.simulate_strategy(s_mom, panel, top_n=3, exit_rank=6, bottom_n=2,
                                 exit_rank_short=4, **win)
    r_old = old.simulate_strategy(s_mom, panel, top_n=3, exit_rank=6, bottom_n=2,
                                  exit_rank_short=4, **win)
    ck("T1f 老键集合未被削减", set(r_old) <= set(r_new),
       f"老键 {len(r_old)} 个 / 新键 {len(r_new)} 个")
    ck("T1g 缺省口径回显正确",
       r_new["rebalance_bars"] is None and r_new["hold_band"] is True
       and r_new["n_rebalances"] == r_new["n_bars"] and r_new["flip_applied"] is False,
       f"n_rebalances={r_new['n_rebalances']} n_bars={r_new['n_bars']}")

    # ================= T2 换手 ≈ 1/H =================
    p2 = make_panel(n_inst=25, bars=pd.date_range("2022-01-01", periods=240, freq="4h"),
                    seed=21)
    s2 = factor_noise(p2)          # i.i.d. 名次：一次重排换掉几只与 H 无关 ⇒ 每 bar 换手 ∝ 1/H
    kw2 = dict(top_n=5, exit_rank=10, bottom_n=5, exit_rank_short=10,
               weight_mode="tiered", **win)
    r_h1 = EC.simulate_strategy(s2, p2, rebalance_bars=1, **kw2)
    r_h12 = EC.simulate_strategy(s2, p2, rebalance_bars=12, **kw2)
    t1, t12 = r_h1["turnover_per_bar"], r_h12["turnover_per_bar"]
    ck("T2a H=1 换手 ≥ 5×H=12 换手", t1 >= 5.0 * t12, f"H1={t1:.5f} H12={t12:.5f} 倍={t1 / max(t12, 1e-12):.2f}")
    ck("T2b H=12 的 n_rebalances = n_bars/12",
       abs(r_h12["n_rebalances"] - r_h12["n_bars"] / 12.0) <= 1.0,
       f"n_reb={r_h12['n_rebalances']} n_bars={r_h12['n_bars']}")
    ck("T2c H=1 的 n_rebalances = 每根 bar",
       r_h1["n_rebalances"] == r_h1["n_bars"],
       f"{r_h1['n_rebalances']} / {r_h1['n_bars']}")
    ck("T2d H=12 成本腿 ≤ H=1 成本腿（只在重排 bar 计费）",
       abs(r_h12["cost_leg_ann"]) <= abs(r_h1["cost_leg_ann"]) + 1e-12,
       f"c12={r_h12['cost_leg_ann']:.5f} c1={r_h1['cost_leg_ann']:.5f}")
    # 因子中途全缺（第 8~11 根 bar）：老口径「样本不足 ⇒ 整根跳过」，新口径有持仓时必须照旧盯市
    p2e = make_panel(n_inst=25, bars=pd.date_range("2022-01-01", periods=20, freq="4h"),
                     mode="flat")
    c2e = p2e["$close"].unstack("instrument")
    sc = pd.DataFrame(np.tile(np.arange(len(c2e.columns), 0, -1, dtype=float),
                              (len(c2e.index), 1)),
                      index=c2e.index, columns=c2e.columns)   # 名次不并列才选得出票
    sc.iloc[8:12, :] = np.nan
    kw2e = dict(top_n=3, exit_rank=6, bottom_n=2, exit_rank_short=4,
                weight_mode="tiered", taker_rate=0.0, slippage=0.0, **win)
    r2e = EC.simulate_strategy(to_series(sc), p2e, rebalance_bars=4, **kw2e)
    r2e0 = EC.simulate_strategy(to_series(sc), p2e, **kw2e)
    ck("T2e 因子中途缺值时：有持仓照旧盯市记 bar（老口径整根跳过）",
       r2e["n_bars"] == 20 and r2e0["n_bars"] == 16,
       f"新={r2e['n_bars']} 老={r2e0['n_bars']}")

    # ================= T3 重排之间股数不动 =================
    bars3 = pd.date_range("2022-01-01", periods=24, freq="4h")
    p3 = make_panel(n_inst=25, bars=bars3, mode="flat", fund=False)
    m3 = (p3.index.get_level_values("instrument") == "C00USDT") & \
         (p3.index.get_level_values("datetime") >= bars3[3])
    p3.loc[np.asarray(m3), "$close"] = 200.0            # bars3[2] 的下一根翻倍
    s3 = factor_rank_const(p3)
    kw3 = dict(top_n=3, exit_rank=6, bottom_n=2, exit_rank_short=4,
               weight_mode="tiered", collect_targets=True,
               taker_rate=0.0, slippage=0.0, **win)
    r_drift = EC.simulate_strategy(s3, p3, rebalance_bars=6, **kw3)
    r_flat = EC.simulate_strategy(s3, p3, **kw3)               # 老口径：每 bar 拉回目标
    wd = dict(r_drift.get("targets") or [])[bars3[3]]
    wf = dict(r_flat.get("targets") or [])[bars3[3]]
    ratio_d = wd["C00USDT"] / wd["C01USDT"]
    ratio_f = wf["C00USDT"] / wf["C01USDT"]
    ck("T3a 翻倍后权重比 = 2（股数不变）", abs(ratio_d - 2.0) <= 1e-12,
       f"漂移比={ratio_d:.15f}")
    ck("T3b 老口径同 bar 权重比 = 1（被拉回目标）", abs(ratio_f - 1.0) <= 1e-12,
       f"老口径比={ratio_f:.15f}")
    sum_abs = sum(abs(v) for v in wd.values())
    ck("T3c 漂移后 Σ|w| 仍 = 1（敞口不凭空变大）", abs(sum_abs - 1.0) <= 1e-12,
       f"Σ|w|={sum_abs:.15f}")
    ck("T3d 非重排 bar 不产生换手/成本（初始 3 多 + 2 空 = 5 笔买，之后 0 笔）",
       r_drift["n_buy"] == 5 and r_drift["n_sell"] == 0
       and abs(r_drift["cost_leg_ann"]) <= 1e-12,
       f"n_buy={r_drift['n_buy']} n_sell={r_drift['n_sell']} "
       f"cost_leg={r_drift['cost_leg_ann']}")

    # ================= T4 取消滞回带 =================
    bars4 = pd.date_range("2022-01-01", periods=20, freq="4h")
    p4 = make_panel(n_inst=25, bars=bars4, mode="flat")
    s4 = factor_rank_const(p4, flip_after=1)          # bar≥1：C00 掉到第 4 名
    kw4 = dict(top_n=3, exit_rank=6, bottom_n=0, weight_mode="tiered",
               taker_rate=0.0, slippage=0.0, **win)
    r_band = EC.simulate_strategy(s4, p4, hold_band=True, **kw4)
    r_noband = EC.simulate_strategy(s4, p4, hold_band=False, **kw4)
    ck("T4a 有带：排名 4（≤exit_rank 6）留着 ⇒ 不再交易",
       r_band["n_sell"] == 0 and r_band["n_buy"] == 3,
       f"n_buy={r_band['n_buy']} n_sell={r_band['n_sell']}")
    ck("T4b 无带：排名 4（>k=3）立刻换出",
       r_noband["n_sell"] >= 1 and r_noband["n_buy"] >= 4,
       f"n_buy={r_noband['n_buy']} n_sell={r_noband['n_sell']}")
    ck("T4c 两者买卖次数必须不同（判据能变红）",
       (r_band["n_buy"], r_band["n_sell"]) != (r_noband["n_buy"], r_noband["n_sell"])
       and r_noband["turnover_per_bar"] > r_band["turnover_per_bar"],
       f"band={r_band['turnover_per_bar']:.5f} vs "
       f"noband={r_noband['turnover_per_bar']:.5f}")
    # 两个参数联合：无 keep 带 + 每 4 根 bar 才重排（判据看**时点**：掉出前 k 也要等到重排 bar）
    r_joint = EC.simulate_strategy(s4, p4, hold_band=False, rebalance_bars=4,
                                  **dict(kw4, collect_targets=True))
    tg4 = dict(r_joint.get("targets") or [])
    w_b1, w_b4 = tg4.get(bars4[1], {}), tg4.get(bars4[4], {})
    ck("T4d hold_band=False + rebalance_bars=4 联合：bar1 仍持有 C00，bar4 才换出",
       "C00USDT" in w_b1 and "C00USDT" not in w_b4 and r_joint["n_rebalances"] == 5,
       f"bar1 含 C00={'C00USDT' in w_b1} bar4 含 C00={'C00USDT' in w_b4}"
       f" n_reb={r_joint['n_rebalances']}（无带逐 bar 版 bar1 就已换出）")

    # ================= T5 auto_flip（负 IC 翻向 / 正 IC 不动 / 与 l1 对拍）=========
    p5 = make_panel(n_inst=25, bars=pd.date_range("2022-01-01", periods=60, freq="4h"),
                    seed=31)
    kw5 = dict(top_n=3, exit_rank=6, bottom_n=2, exit_rank_short=4,
               weight_mode="tiered", **win)
    s_neg = factor_fwd(p5, -1.0) / 1.0                 # 分数 = -下一根收益 ⇒ 负 IC
    s_pos = factor_fwd(p5, +1.0) / 1.0                 # 分数 = +下一根收益 ⇒ 正 IC
    r_neg_off = EC.simulate_strategy(s_neg, p5, auto_flip=False, **kw5)
    r_neg_on = EC.simulate_strategy(s_neg, p5, auto_flip=True, **kw5)
    ck("T5a 负 IC ⇒ flip_applied=True", r_neg_on["flip_applied"] is True)
    ck("T5b 翻向前净年化为负、翻向后为正（方向真的改对了）",
       r_neg_off["net_ann"] < 0.0 < r_neg_on["net_ann"],
       f"off={r_neg_off['net_ann']:.4f} on={r_neg_on['net_ann']:.4f}")
    ric = EC._rank_ic_mean(s_neg, p5, "2022-01-01", "2022-12-31")
    ck("T5c 负 IC 因子的 dev RankIC < -0.9", ric < -0.9, f"RankIC={ric:.6f}")
    r_pos_off = EC.simulate_strategy(s_pos, p5, auto_flip=False, **kw5)
    r_pos_on = EC.simulate_strategy(s_pos, p5, auto_flip=True, **kw5)
    ck("T5d 正 IC ⇒ flip_applied=False 且与 auto_flip=False 逐位相同",
       r_pos_on["flip_applied"] is False and _eq(r_pos_on, r_pos_off),
       _maxdiff(r_pos_on, r_pos_off, "pos"))
    # auto_flip 只翻 factor 一个，`short_factor` 的自有方向不许被动（契约「越大越该做空」由调用方负责）
    sf5 = to_series(-p5["$close"].unstack("instrument").pct_change(6))
    kws = dict(top_n=3, exit_rank=6, bottom_n=2, exit_rank_short=4,
               weight_mode="tiered", short_factor=sf5, **win)
    r_sf_on = EC.simulate_strategy(s_neg, p5, auto_flip=True, **kws)
    r_sf_man = EC.simulate_strategy(-s_neg, p5, auto_flip=False, **kws)
    ck("T5f auto_flip 只翻 factor、不碰 short_factor（等价于手工传给反号分数）",
       r_sf_on["flip_applied"] is True
       and _eq({k: v for k, v in r_sf_on.items() if k != "flip_applied"},
               {k: v for k, v in r_sf_man.items() if k != "flip_applied"}),
       _maxdiff(r_sf_on, r_sf_man, "short_factor"))
    m5 = FM.l1_metrics(s_mom, panel, start="2022-01-01", end="2022-12-31")
    ric_own = EC._rank_ic_mean(s_mom, panel, "2022-01-01", "2022-12-31")
    ck("T5e _rank_ic_mean 与 l1_metrics.rank_ic_mean 对拍（≤1e-9）",
       abs(ric_own - float(m5["rank_ic_mean"])) <= 1e-9,
       f"own={ric_own:.12f} l1={float(m5['rank_ic_mean']):.12f}")

    # ================= T6 auto_flip 只看 dev（OOS 改掉，dev 逐位不变）==============
    # 构造：dev 段（2024-12）分数 = -下一根收益（负 IC）；OOS 段（2025-07）分数 = +下一根收益（正 IC），
    # 两段之间留空档 ⇒ dev 最后一根 bar 的前瞻收益是 NaN，dev 指标与 OOS 字节完全无关。
    dev_bars = pd.date_range("2024-12-01", periods=120, freq="4h")
    oos_bars = pd.date_range("2025-07-01", periods=120, freq="4h")
    p6 = make_panel(n_inst=25, bars=dev_bars.append(oos_bars), seed=41)
    c = p6["$close"].unstack("instrument")
    fwd6 = c.shift(-1) / c - 1.0
    sign6 = pd.Series(np.where(fwd6.index < pd.Timestamp("2025-01-01"), -1.0, 1.0),
                      index=fwd6.index)
    s6 = to_series(fwd6.mul(sign6, axis=0))
    kw6 = dict(top_n=3, exit_rank=6, bottom_n=2, exit_rank_short=4,
               weight_mode="tiered", auto_flip=True)
    dev_kw = dict(kw6, start=EC.DEV_START, end="2024-12-31")
    r6 = EC.simulate_strategy(s6, p6, **dev_kw)
    ric_dev = EC._rank_ic_mean(s6, p6, "2024-12-01", "2024-12-31")
    ric_oos = EC._rank_ic_mean(s6, p6, "2025-07-01", "2025-12-31")
    ck("T6a dev RankIC 负、OOS RankIC 正（若错用 OOS 就会不翻）",
       ric_dev < -0.5 and ric_oos > 0.5 and r6["flip_applied"] is True,
       f"dev={ric_dev:.4f} oos={ric_oos:.4f} flip={r6['flip_applied']}")
    p6b = p6.copy()
    m_oos = p6b.index.get_level_values("datetime") >= pd.Timestamp("2025-01-01")
    p6b.loc[np.asarray(m_oos), "$close"] = \
        p6b.loc[np.asarray(m_oos), "$close"].to_numpy() * 3.0
    r6b = EC.simulate_strategy(s6, p6b, **dev_kw)
    ck("T6b OOS 段价格 ×3 后 dev 读数逐位不变",
       _eq(r6, r6b) and r6b["flip_applied"] is True,
       _maxdiff(r6, r6b, "dev"))
    oos_kw = dict(kw6, start="2025-07-01", end="2025-12-31")
    # 更强的证伪：把 OOS 段**分数取反**（dev 段字节不动）⇒ 若实现偷看 OOS，dev 读数或 flip 结论会变。
    sign6b = sign6.copy()
    sign6b.loc[fwd6.index >= pd.Timestamp("2025-01-01")] = -1.0
    s6b = to_series(fwd6.mul(sign6b, axis=0))
    r6c = EC.simulate_strategy(s6b, p6, **dev_kw)
    ck("T6c OOS 段分数取反后 dev 读数仍逐位不变",
       _eq(r6, r6c) and r6c["flip_applied"] is True, _maxdiff(r6, r6c, "dev"))
    ro_a = EC.simulate_strategy(s6, p6, **oos_kw)
    ro_b = EC.simulate_strategy(s6b, p6, **oos_kw)
    ck("T6d 同一变更确实翻转了 OOS 窗口的 flip 结论（证明 T6c 非空转）",
       ro_a["flip_applied"] is False and ro_b["flip_applied"] is True,
       f"a: flip={ro_a['flip_applied']} / b: flip={ro_b['flip_applied']}")
    rest_a = {k: v for k, v in ro_a.items() if k != "flip_applied"}
    rest_b = {k: v for k, v in ro_b.items() if k != "flip_applied"}
    ck("T6e auto_flip 把两种符号的分数收敛到同一策略（除 flip 标志外逐位相同）",
       _eq(rest_a, rest_b), _maxdiff(rest_a, rest_b, "oos-flip"))
    ck("T6f OOS 价格 ×3 不改变 OOS 读数（rank 不变 ⇒ 本来就该不变，留作反例）",
       _eq(EC.simulate_strategy(s6, p6b, **oos_kw), ro_a),
       _maxdiff(EC.simulate_strategy(s6, p6b, **oos_kw), ro_a, "oos×3"))

    # ================= T7 fail-closed =================
    ck("T7a rebalance_bars=0 ⇒ ValueError",
       _raises(lambda: EC.simulate_strategy(s2, p2, rebalance_bars=0, **kw2)) == "ValueError")
    ck("T7b rebalance_bars=-1 ⇒ ValueError",
       _raises(lambda: EC.simulate_strategy(s2, p2, rebalance_bars=-1, **kw2)) == "ValueError")
    ck("T7c 纯多等权内联路径 + hold_band=False ⇒ ValueError（不静默改口径）",
       _raises(lambda: EC.simulate_strategy(s2, p2, top_n=3, exit_rank=6,
                                            hold_band=False, **win)) == "ValueError")
    r_none = EC.simulate_strategy(s2, p2, top_n=3, exit_rank=6, bottom_n=2,
                                  exit_rank_short=4, hold_band=None, **win)
    r_true = EC.simulate_strategy(s2, p2, top_n=3, exit_rank=6, bottom_n=2,
                                  exit_rank_short=4, hold_band=True, **win)
    ck("T7d hold_band=None 等同缺省 True", _eq(r_none, r_true),
       _maxdiff(r_none, r_true, "none"))
    r_h1b = EC.simulate_strategy(s2, p2, rebalance_bars=1, **kw2)
    ck("T7e rebalance_bars=1 合法（= 每 bar 重排）",
       r_h1b["rebalance_bars"] == 1 and _eq(r_h1b, r_h1))

    # ================= T8 DEV_START =================
    ck("T8a DEV_START == 2022-01-01（老板令：都统一到 2022 年起）",
       EC.DEV_START == "2022-01-01", f"DEV_START={EC.DEV_START}")
    env = dict(os.environ, ADATA_EVAL_DEV_START="2023-01-01", PYTHONIOENCODING="utf-8")
    cp = subprocess.run(
        [sys.executable, "-c",
         "import eval_core; print(eval_core.DEV_START)"],
        cwd=str(APP_DIR), env=env, capture_output=True, text=True)
    ck("T8b ADATA_EVAL_DEV_START 可覆盖（子进程实测）",
       cp.returncode == 0 and cp.stdout.strip().endswith("2023-01-01"),
       f"rc={cp.returncode} out={cp.stdout.strip()!r} err={cp.stderr.strip()[:160]!r}")

    print(f"\nPASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
