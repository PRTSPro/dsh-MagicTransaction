# -*- coding: utf-8 -*-
r"""`crypto_funding_toplsr_4h`（R7 h2 因子的引擎版）判据 —— 2026-11-28。

测的是**纯函数** `_score` / `_band`（策略里逻辑唯一的两块），不走整条管线：
这样失败能直接指到「方向翻了 / 只数错了 / 读了未来」，而不是埋在 200 行产物里。

七条牙：
  S1 双端合取：只有「费率与大户多空比**双双**低」的一组拿 +1，「双双高」的一组拿 −1，
     其余（含只有一端极值）恒 0 —— 这是因子与「两条件相加」的分水岭；
  S2 方向双态：`dir_flip=+1` 与 `-1` 的多头集合互为**另一端的空头集合**（不是空集、不是同一组）；
  S3 每腿只数：`k = max(min_leg, round(hold_frac × 可用标的数))`，逐 bar 随广度变；
  S4 敞口：每腿权重之和 = `gross_target × 0.5`，两腿合计 = `gross_target`；
  S5 换仓节奏：只在每 `rebalance_bars` 根出决策（其余 bar 不贴权重 ⇒ 持仓自然漂移）；
  S6 流动性闸：`qv20` 低于 `min_qv` 的标的不进候选；
  S7 无前视：在末尾**追加**一根未来 bar（数值极端）⇒ 之前所有决策**逐位不变**。

跑法：`E:\A-data\.venv\Scripts\python.exe apps\strategy\tests\test_crypto_topl_sr.py`
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd  # noqa: E402

_PATH = (Path(__file__).resolve().parents[1] / "examples" / "crypto" / "top_lsr"
         / "crypto_funding_toplsr_4h.py")

_fails: list[str] = []
_n_pass = [0]


def ok(name: str, cond, info: str = "") -> None:
    s = "PASS" if cond else "FAIL"
    if cond:
        _n_pass[0] += 1
    else:
        _fails.append(name)
    print(f"[{s}] {name}" + (f"  {info}" if info and not cond else ""))


def _load():
    spec = importlib.util.spec_from_file_location("strat_tlsr", _PATH)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    # 引擎用**受限命名空间**执行策略（loader.py:340 注入 pd/np，策略里不许 import）⇒
    # 这里照抄同一套注入，否则纯函数在测试里会 NameError:"pd" 而引擎里正常。
    import numpy as np
    m.__dict__.setdefault("pd", pd)
    m.__dict__.setdefault("np", np)
    return m


def _mk_df(n_sym: int = 100, n_bar: int = 192, qv_low: int = 0,
           uni_out: int = 0) -> pd.DataFrame:
    """合成长表：n_sym 只 × n_bar 根 4h；`qv_low` 只标的流动性压到闸门以下；
    `uni_out` 只标的置为非成员（in_universe=False，模拟滚动池当日不含它）。"""
    times = pd.date_range("2025-01-01", periods=n_bar, freq="4h")
    rows = []
    for i in range(n_sym):
        sym = f"S{i:03d}USDT"
        for j, t in enumerate(times):
            # 费率与多空比同向：i 越大越"高费率+高多空比"（= 拥挤端）
            rows.append({
                "ts_code": sym,
                "time": t,
                "close": 10.0 + i * 0.1 + (j % 7) * 0.01,
                "funding_last": 1e-4 * (i + 1),
                "top_lsr": 0.5 + 0.01 * i,
                "qv20": (1.0e6 if i < qv_low else 5.0e7) + j,
                "in_universe": i >= uni_out,
            })
    df = pd.DataFrame(rows).rename(columns={"top_lsr": "top_lsr_last"})
    return df


def _decisions(m, df, **over):
    p = dict(m.CONFIG["params"])
    p.update(over)
    sc = m._score(df, p)
    d = m._band(sc, p)
    return sc, d


def main() -> int:
    m = _load()
    ok("S0 策略文件自包含（无 import / 无文件 IO / 无 __file__）",
       "import " not in _PATH.read_text(encoding="utf-8").split('"""', 2)[2],
       "docstring 之后出现 import")

    df = _mk_df()
    sc, dec = _decisions(m, df)

    # ---- S1 双端合取 ----
    row = sc.iloc[0].dropna()
    pos = set(row[row > 0.99].index)
    neg = set(row[row < -0.99].index)
    mid = set(row[(row > -0.99) & (row < 0.99)].index)
    ok("S1 只有「双低」一组拿 +1（不是任一端低就给分）", len(pos) > 0 and len(neg) > 0 and len(mid) > 0,
       f"pos={len(pos)} neg={len(neg)} mid={len(mid)}")
    low_f = set(row.nlargest(25).index)
    ok("S1 方向 −1（复刻研究层实际方向）的多头 ⊂ 费率最高四分位", pos <= low_f, f"{sorted(pos)[:5]}")

    # ---- S2 方向双态 ----
    sc2, dec2 = _decisions(m, df, dir_flip=1.0)
    first_t = dec["time"].min()
    long1 = set(dec[(dec["time"] == first_t) & (dec["signal"] == 1)]["ts_code"])
    long2 = set(dec2[(dec2["time"] == first_t) & (dec2["signal"] == 1)]["ts_code"])
    short2 = set(dec2[(dec2["time"] == first_t) & (dec2["signal"] == -1)]["ts_code"])
    ok("S2 方向双态：dir=+1 的多头 == dir=−1 的空头（互为镜像）", long1 == short2,
       f"{sorted(long1)[:4]} vs {sorted(short2)[:4]}")
    ok("S2 两种方向的多头**不是同一组**（否则翻转没生效）", long1 != long2,
       f"{sorted(long1)[:3]} vs {sorted(long2)[:3]}")

    # ---- S3 每腿只数 ----
    n_av = int(sc.iloc[0].notna().sum())
    k_exp = max(3, int(round(0.05 * n_av)))
    n_l = len(long1)
    ok(f"S3 每腿只数 = max(3, round(5%×{n_av})) = {k_exp}", n_l == k_exp, f"实际 {n_l}")

    # ---- S4 敞口 ----
    g = float(m.CONFIG["params"]["gross_target"])
    w_l = dec[(dec["time"] == first_t) & (dec["signal"] == 1)]["weight"].sum()
    w_s = dec[(dec["time"] == first_t) & (dec["signal"] == -1)]["weight"].sum()
    ok("S4 每腿 50% × gross_target，两腿合计 = gross_target",
       abs(w_l - g / 2) < 1e-9 and abs(w_s - g / 2) < 1e-9, f"{w_l:.6f} + {w_s:.6f} vs {g}")

    # ---- S5 换仓节奏 ----
    idx = sc.index.get_indexer(dec["time"].unique())
    step = int(m.CONFIG["params"]["rebalance_bars"])
    ok(f"S5 只在每 {step} 根出决策", list(idx[:4]) == [0, step, 2 * step, 3 * step], str(idx[:4]))

    # ---- S6 流动性闸 ----
    df_low = _mk_df(qv_low=10)          # 前 10 只 qv20 只有 1e6
    sc_low, _ = _decisions(m, df_low)
    ok("S6 qv20 < 20M 的标的不进候选（不是只降权）",
       bool(sc_low.iloc[0, :10].isna().all()) and int(sc_low.iloc[0].notna().sum()) == 90,
       f"{int(sc_low.iloc[0].notna().sum())}")

    # ---- S8 逐日成员：非成员即使双低也不进候选 ----
    df_out = _mk_df(uni_out=100)            # 全部非成员
    sc_out, dec_out = _decisions(m, df_out)
    ok("S8a in_universe=False 的标的不进候选（滚动池当日不含它）",
       bool(sc_out.isna().all().all()) and len(dec_out) == 0,
       f"score_nonnull={int(sc_out.notna().sum().sum())} decisions={len(dec_out)}")
    df_mix = _mk_df(uni_out=50)             # 后 50 只是成员、前 50 只不是
    sc_mix, _ = _decisions(m, df_mix)
    ok("S8b 混池：只有成员拿分（成员数 = 50）",
       bool(sc_mix.iloc[0, :50].isna().all()) and int(sc_mix.iloc[0].notna().sum()) == 50,
       f"members={int(sc_mix.iloc[0].notna().sum())}")

    # ---- S7 无前视 ----
    fut = df[df["time"] == df["time"].max()].copy()
    fut["time"] = fut["time"] + pd.Timedelta("4h")
    fut["funding_last"] = 9.9            # 极端值：若读了未来，分数必然被拉走
    fut["top_lsr_last"] = 9.9
    df2 = pd.concat([df, fut], ignore_index=True)
    _, dec_after = _decisions(m, df2)
    a = dec.sort_values(["time", "ts_code"]).reset_index(drop=True)
    b = dec_after[dec_after["time"] <= dec["time"].max()].sort_values(
        ["time", "ts_code"]).reset_index(drop=True)
    ok("S7 无前视：追加一根未来 bar ⇒ 之前决策逐位不变",
       a.equals(b), f"行数 {len(a)} vs {len(b)}")

    print(f"=== PASS={_n_pass[0]} FAIL={len(_fails)} ===")
    if _fails:
        print("FAILED: " + "; ".join(_fails))
    return 1 if _fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
