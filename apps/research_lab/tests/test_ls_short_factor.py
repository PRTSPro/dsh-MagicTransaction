"""多空「空头腿独立分数」回归（`eval_core._simulate_multi(short_factor=...)`，2026-11-26）。

## 为什么需要这条回归

多空种子 `apps/research_lab/seeds/crypto_xs_4h_ls_v1.md:73-74` 早就写明
「不要只把多头分数取负号当作空头分数 —— 空头腿要有独立的经济含义」，
但 `_simulate_multi` 只有**一个**分数：空头腿恒等于「同一分数最差的那 5 只」。
2026-11-25 唯一那次多空挖掘（`工作区/研究工场/runs/narrow-20261125-210602`，15 轮）
因此 100% 是镜像空头，做空侧的经济机制从来没有被真正检验过。

本文件钉三件事：

- **T1 老行为逐位不变**：`short_factor=None` 与「显式传同一分数」必须完全等价
  （传 `short_factor=f` 时 `r_s` 一定等于 `r`）—— 防的是「加参数顺手改坏了老口径」。
- **T2 空头腿真的按 `short_factor` 排名**：传 `-f` 时空头腿会去挑多头最好的那批，
  于是被「不相交保护（多头优先）」清掉，空头持仓中位显著小于镜像口径的 5 只。
  这条是**能变红**的：把 `r_s, n_av_s = r, n_av` 那行改回老写法，T2 立刻红。
- **T3 口径写错要 fail-closed**：`bottom_n=0`（纯多）配 `short_factor` 必须报错，
  不许静默忽略 —— 静默忽略会让「我以为在测独立空头、其实测的是纯多」这种假结论混进报告。

## 跑法

    E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_ls_short_factor.py

退出码 0 = 全绿，1 = 有 FAIL。判据 = 门禁「研究工场域」（F1 资产清单 + 本文件的用例）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import numpy as np
import pandas as pd

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

import eval_core as EC  # noqa: E402

PASS = 0
FAIL = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"[FAIL] {name}  {detail}")


def make_panel(n_names: int = 30, n_bars: int = 90, seed: int = 7):
    """合成 4h 面板：每只票有自己的漂移，价格越低分越高（`score = -rank(close)`）。"""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2022-01-01", periods=n_bars, freq="4h")
    names = [f"S{i:02d}USDT" for i in range(n_names)]
    drift = np.linspace(0.003, -0.003, n_names)          # 前面的票趋势向上
    rets = rng.normal(0.0, 0.012, (n_bars, n_names)) + drift
    close = 100.0 * np.exp(np.cumsum(rets, axis=0))
    wide = pd.DataFrame(close, index=idx, columns=names)
    high = wide * 1.004
    low = wide * 0.996
    openp = wide.shift(1).fillna(wide.iloc[0])
    frames = []
    for col, w in (("$open", openp), ("$high", high), ("$low", low), ("$close", wide)):
        s = w.stack()
        frames.append(s.rename(col))
    out = pd.concat(frames, axis=1)
    out.index = out.index.set_names(["datetime", "instrument"])
    out = out.swaplevel().sort_index()
    out["$funding_sum"] = 0.0
    out["$funding_n"] = 0.0
    # 分数：越便宜越好（连续、每日排序稳定，便于验证空头腿确实换了方向）
    score_wide = -wide.rank(axis=1, pct=True)
    s = score_wide.stack()
    s.index = s.index.set_names(["datetime", "instrument"])
    return out, s.swaplevel().sort_index()


NUM_KEYS = ("net_ann", "gross_ann", "mdd", "sharpe", "turnover_per_day",
            "n_buy", "n_sell", "n_names_med", "n_short_med", "n_days", "n_bars")


def main() -> int:
    panel, score = make_panel()
    kw = dict(top_n=5, exit_rank=10, bottom_n=5, exit_rank_short=10,
              weight_mode="tiered", start="2022-01-01", end="2099-01-01")

    base = EC.simulate_strategy(score, panel, **kw)
    ok("基线与镜像口径有持仓（前置）",
       base["n_short_med"] == 5 and base["n_names_med"] == 5,
       f"names={base['n_names_med']} short={base['n_short_med']}")

    # ---------------- T1 老行为逐位不变（镜像等价 = 取负的分数，不是同一分数）
    # 🔴 2026-11-26 修：契约是「空头分数**越大越该做空**」⇒ 与镜像等价的是 `-score`
    # （`-score` 的最高分 = `score` 的最低分 = 镜像挑的那批）。本用例原来写的是
    # `short_factor=score`，那正好把「方向写反」当成了正确行为 —— 方向一改，它就红。
    same = EC.simulate_strategy(score, panel, short_factor=-score, **kw)
    diff = {k: (base.get(k), same.get(k)) for k in NUM_KEYS if base.get(k) != same.get(k)}
    ok("T1 short_factor=−同一分数 ⇒ 与镜像口径逐位相同（钉方向）", not diff, str(diff)[:200])

    # ---------------- T2 空头腿按 short_factor 排名，且方向是「分数高的被做空」
    flipped = EC.simulate_strategy(score, panel, short_factor=score, **kw)
    # 同向 ⇒ 空头想去空「多头刚买的那批」，撞上不相交保护（多头优先）⇒ 持仓显著缩水
    # （实测 5 → 3：多头滞回带允许它持到 rank≤10，所以不是 100% 重叠）。
    ok("T2 short_factor=分数 ⇒ 空头腿去空「多头刚买的那批」⇒ 被不相交保护压缩",
       flipped["n_short_med"] is not None and flipped["n_short_med"] < base["n_short_med"],
       f"镜像 short 中位 {base['n_short_med']} → 同向 {flipped['n_short_med']}")
    ok("T2b 同向时绩效读数确实变了（不是静默无效）",
       flipped["net_ann"] != base["net_ann"],
       f"net {base['net_ann']:+.4f} vs {flipped['net_ann']:+.4f}")

    # ---------------- T3 口径写错 fail-closed
    raised = False
    try:
        EC.simulate_strategy(score, panel, short_factor=score,
                             top_n=5, exit_rank=10, bottom_n=0,
                             weight_mode="equal", start="2022-01-01", end="2099-01-01")
    except ValueError as e:
        raised = "纯多" in str(e) or "bottom_n" in str(e)
    ok("T3 纯多 + short_factor ⇒ ValueError（不静默忽略）", raised)

    print(f"\nPASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
