# -*- coding: utf-8 -*-
"""收益率路径净值（qlib 式）—— 因子研究快路径 + **撮合引擎的验收 oracle**。

## 为什么需要它（2026-09-29 用户指出 qlib 的做法后补）
qlib 等平台的核心计算是**收益率**（权重 × 收益 → 净值），复权价只用于指标与收益计算。
收益率在复权价与原始价下**完全等价**（实测最大偏差 2.22e-16，同因子缩放），
所以这条路**天然免疫**复权口径问题——但它**没有撮合**，表达不了涨跌停封板、
T+1、100 股整手、资金约束、停牌、逐笔滑点。

本模块因此有两个用途：
1. **因子研究快路径**：给定权重/选股规则，秒级得到净值，不碰撮合细节；
2. **验收 oracle**：在**无约束**场景（无涨跌停/无 T+1/无整手/无费用/按收盘成交）下，
   撮合引擎（`apps/strategy_rs`）的净值应与本模块**一致**；出现差异时，
   差异必须能被某条约束逐条解释——这是 AGENTS.md「Python 打样 → Rust 转正 → 两侧互验」
   里的"两侧互验"。

## 分层定位（AGENTS.md 技术栈约束）
本模块属**验证/oracle** 用途（Python 允许的四类之一：测试与质检）。
若它将来成为日常研究主力，应迁到 Rust（`scripts/md_tools`）——届时本文件降级为 oracle。

## 口径要点
- **用后复权价算收益率**（`close`，历史不变、可复现）；原始价收益率与之等价，
  故本模块对复权口径不敏感（这正是它的价值）。
- **避免前视**：t 日收盘确定权重 → 赚 **t+1 日**收益（`lead(ret, 1)`）。
- 权重不要求归一（内部按当日权重和缩放）；空权重日视为空仓（收益 0）。
- 后复权收益率**隐含分红再投资**（与 qlib 同口径）；要贴实盘的分红/送转处理，
  走撮合路径的除权除息会计层。
"""
from __future__ import annotations

from pathlib import Path

import duckdb


def nav_from_weights(
    bars: str | Path,
    weights: str | Path,
    *,
    price_col: str = "close",
    initial: float = 1.0,
    memory_limit: str = "4GB",
    threads: int = 4,
) -> "list[tuple[str, float, float]]":
    """权重 → 净值曲线（收益率路径）。

    参数
    ----
    bars : parquet 路径，需含 `ts_code, time, <price_col>`（后复权价；`bars="lake2"` 的
           `close` 列即后复权，可直接用）。
    weights : parquet 路径，需含 `time, ts_code, weight`（同日同票一行；可有多票）。
    initial : 起始净值（默认 1.0）。

    返回
    ----
    [(time, daily_return, nav), ...] 按 time 升序。

    注意：`time` 为日频刻度（日线回测）；分钟频同理但需自行对齐决策与收益的时间刻度。
    """
    con = duckdb.connect(":memory:")
    con.execute(f"SET threads={int(threads)}; SET memory_limit='{memory_limit}'")
    try:
        rows = con.execute(
            f"""
            WITH r AS (
              -- 关键：t 日决策赚的是【t+1 日】的收益 → 用 lead 把收益前移一天，
              -- 这样行的 time 就是"决策日"，与撮合引擎的决策时点对齐（修正前错位一天）。
              SELECT ts_code, time,
                     lead({price_col}) OVER (PARTITION BY ts_code ORDER BY time) / {price_col} - 1.0 AS ret
              FROM read_parquet(?)
            ),
            j AS (
              SELECT w.time AS t_decide, w.weight * r.ret AS contrib
              FROM read_parquet(?) w
              JOIN r ON r.ts_code = w.ts_code AND r.time = w.time
              WHERE r.ret IS NOT NULL AND w.weight IS NOT NULL
            ),
            daily AS (
              SELECT t_decide AS time, sum(contrib) AS ret
              FROM j GROUP BY t_decide
            )
            SELECT time, ret FROM daily ORDER BY time
            """,
            [str(bars), str(weights)],
        ).fetchall()
    finally:
        con.close()

    out: list[tuple[str, float, float]] = []
    nav = float(initial)
    for t, ret in rows:
        nav *= 1.0 + float(ret)
        out.append((str(t), float(ret), nav))
    return out


def metrics(nav_rows, *, annual_days: float = 244.0) -> dict:
    """从 `nav_from_weights` 的结果算常用绩效。

    `annual_days`：年化/夏普用的**每年期数**。A 股 244（缺省，行为逐位不变）；
    **加密 365**（7×24）—— 与引擎 `perf::metrics_with_days` 同口径。
    用错会让夏普差 √(365/244) ≈ 22%，是本项目记录过的口径事故类型。
    """
    import math

    if not nav_rows:
        return {"days": 0}
    navs = [n for _, _, n in nav_rows]
    rets = [r for _, r, _ in nav_rows]
    n = len(navs)
    total = navs[-1] / navs[0] - 1.0
    years = n / float(annual_days)
    ann = (navs[-1] / navs[0]) ** (1.0 / years) - 1.0 if years > 0 and navs[-1] > 0 else float("nan")
    mean = sum(rets) / n
    var = sum((r - mean) ** 2 for r in rets) / (n - 1) if n > 1 else 0.0
    sd = math.sqrt(var)
    sharpe = (mean / sd * math.sqrt(float(annual_days))) if sd > 0 else float("nan")
    peak, mdd = navs[0], 0.0
    for v in navs:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1.0)
    # ⚠️ 口径警示（2026-10-01 全项目 review #43）：本模块是**因子研究快路径**的 oracle，
    # 与撮合引擎（sim_core::perf）的**风险指标口径不同**，两者不可直接比较：
    #   · 年化：本处 = 复利 CAGR `(nav_end/nav_start)^(1/年) - 1`；
    #           引擎 = **算术**年化 `mean(日收益) × 244`（高波动区间可差数倍）
    #   · 标准差：本处 = **样本**方差(n-1)；引擎 = **总体**方差(Σ/n)（小样本下可见）
    #   · 夏普：同为 `mean/sd × √244`，但因 sd 分母差异而同名不同值
    # **可比的是本金路径（净值/总收益/回撤）**；两侧互验请只比净值序列，风险指标别混用。
    # 返回字典里另给 `annual_return_arithmetic`（引擎同口径）供对拍时直接比。
    ann_arith = mean * float(annual_days)
    return {
        "days": n,
        "annual_days": float(annual_days),
        "total_return": total,
        "annual_return": ann,
        "annual_return_arithmetic": ann_arith,   # 与 sim_core::perf 同口径（对拍用）
        "sharpe": sharpe,
        "max_drawdown": mdd,
        "final_nav": navs[-1],
        "_metric_caveat": ("annual_return=CAGR(复利)、sharpe 用样本方差；"
                           "引擎为算术年化+总体方差 —— 只比净值，风险指标勿混用（review #43）"),
    }
