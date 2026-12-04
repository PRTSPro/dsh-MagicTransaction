# -*- coding: utf-8 -*-
r"""筹码分布（CYQ）—— 移动成本分布 + 集中度/获利盘/穿透率，落 `D:/A-data/fact/cyq`。

## 来源与移植说明（2026-10-12）

移植自 CHESHI `magicquant_mcp/cyq_engine.py`（陈浩筹码理论 / 同花顺 CYQ 口径）。
**先核原版，再本地化**，四处差异必须知道：

| 原版 | 问题 | 本仓 |
|:--|:--|:--|
| 用**前复权**价（`*_qfq`） | 前复权锚定在**区间末** ⇒ 每次除权整段历史价平移，**同一历史日的 CYQ 会变**（不可复现） | 用**后复权** `biz.day_adj`（历史不变 ⇒ 可复现，与策略层信号口径一致） |
| 价格网格**逐日扩张**（`new_min/new_max` 取历史并集）且只对**数值**做 `np.interp` | 网格变宽时 Δ 变大、旧筹码被**摊薄到更宽的价格区间**（形状被抹平、集中度被高估"分散"） | **全程固定网格**（窗口 [min_low×0.9, max_high×1.1]，一次划定，不随日扩张） |
| 换手率来自 `daily_basic.turnover_rate`，缺失 **ffill** | 本仓无 daily_basic；ffill 会把停牌日的换手率当真实换手（停牌不该衰减） | 由 `vol / 流通股本` **现算**（实测与东财 TURNOVERRATE 逐值相等，72 例）；停牌日 vol=0 ⇒ 换手 0 ⇒ 不衰减（正确） |
| 逐股单跑、无批量 | 只能研究单只 | 提供批量接口（研究用；全市场 × 长历史在 Python 里是小时级 ⇒ **本仓登记为「暂不迁」，见下节**） |

**算法**（与原版一致的部分）：`chips_t = chips_{t-1} × (1 − decay) + daily_dist × decay`，
`decay = min(换手率 × 系数, 1)`；当日成交按**三角分布**（峰值=收盘价，向 low/high 线性衰减）
或均匀分布摊在 [low, high]；首日全量筹码按当日分布初始化。

指标口径（与原版一致，**符号方向容易看反**）：
- `winner`（获利盘比例）= 成本 < 收盘 的筹码占比；
- `conc_90` = (c95 − c5) / (c95 + c5) × 100 —— **数值越小越集中**（同花顺口径）；
- `active_chips` = winner(close×1.1) − winner(close×0.9)（活跃筹码）；
- `penetration` = 当日价格穿越区间内的筹码占比。

## 登记：研究用 · **暂不迁 Rust**（`DEF-20261111-03`，2026-12-01）

规则（AGENTS.md 技术栈与分层）：长期重复运行的计算应进 Rust（`md_tools` 子命令）。
本脚本是 2026-10-12 从 CHESHI 移植的**研究工具**，按 Lead 授权的「显式登记」支路处理，**不迁**：

- **为什么暂不迁**：① 无任何生产 / 日更 / 策略调用点（`rg 筹码分布` 仅命中 `CLI注册表.py`
  与 `内存守卫.py` 的一条注释）；② 用途是**单标的 / 小批研究**（`D:/A-data/fact/cyq` 现存
  3 个标的产物），不进门禁链、不做全市场批量；③ 迁 Rust 要逐日递推 + 与本脚本 `--self-test`
  逐值对拍，成本约 0.5~1 人日，而当前没有消费方 —— 先做只会增加冷编与维护面。
- **重开条件（任一成立就必须迁 `md_tools cyq`）**：① 任何策略 / 回测 / 因子 / 看板开始消费
  `fact/cyq`；② 需要全市场或长历史批量（Python 小时级不可接受）；③ 本脚本被排进日更链或门禁。
- **登记处**：`scripts/v2/CLI注册表.py` 的 `筹码分布` 条目（`stability="工作台"`、`writes=False`）
  + 本节；机械判据 = 本文件里**不再自述"应迁 Rust"**（`rg` 命中 0）。

跑法::

    %PY% scripts\v2\落地\筹码分布.py --self-test
    %PY% scripts\v2\落地\筹码分布.py --codes 600519.SH,000001.SZ --start 20240101 --end 20261009
    %PY% scripts\v2\落地\筹码分布.py --codes 600519.SH --out-dir E:\A-data\工作区\cyq --no-land
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from typing import Any

import numpy as np

# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 这个头**自足**（不依赖本文件已导入什么）：早期版本用裸 `sys`/`Path`，
#    碰上 `import sys as _sys_enc` 或只有 `pathlib.Path` 的文件就没绑定 ⇒ NameError，
#    而它只在**真跑/被 import 时**才炸（实测 t5_业务层 拖垮 run_all ⇒ T1~T10 全不可用）。
import sys as _sys_p
import pathlib as _pl_p
_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402

sys.path.insert(0, r"E:\A-data\scripts\v2")

BINS = 240
PAD = 0.10          # 价格网格上下各留 10%（与原版一致）
# 🔴 换手率上界守卫（2026-10-12 深度审查 H-01）：A 股 T+1 下**单日换手率 > 100% 已属异常**
#（真实极端值 ~90%），而 decay=min(turnover,1) 会把异常值**静默**变成"当日筹码全替换"
#（= 分布每天被重置、指标看着有数其实已失效）。触发场景实测过：2026-09-21 起科创板
# 成交量在事实层被放大 100 倍 ⇒ 换手率 4208%，本模块当时照跑不误、无任何告警。
MAX_TURNOVER = 1.0


def daily_distribution(low: float, high: float, close: float, grid: np.ndarray,
                       method: str = "triangle") -> np.ndarray:
    """当日成交在固定价格网格上的分布（和为 1）。

    · high<=low（一字板/停牌）⇒ 全部落在最近的网格点；
    · triangle：以 close 为峰，向 low/high 线性衰减（原版口径）；
    · uniform：区间内等权。
    """
    d = np.zeros(len(grid))
    if not (high > low):
        d[int(np.argmin(np.abs(grid - close)))] = 1.0
        return d
    if method == "uniform":
        d[(grid >= low) & (grid <= high)] = 1.0
    else:
        lo_m = (grid >= low) & (grid <= close)
        hi_m = (grid > close) & (grid <= high)
        if close > low:
            d[lo_m] = (grid[lo_m] - low) / (close - low)
        else:
            d[lo_m] = 1.0
        if high > close:
            d[hi_m] = (high - grid[hi_m]) / (high - close)
        else:
            d[hi_m] = 1.0
    s = d.sum()
    return d / s if s > 0 else d


def cyq_series(rows: list[dict], *, bins: int = BINS, method: str = "triangle",
               decay_k: float = 1.0, fixed_grid: bool = True) -> list[dict]:
    """逐日移动成本分布。

    rows：按日期升序的 [{date, low, high, close, turnover}]（turnover = 换手率**小数**）。
    fixed_grid=True（本仓缺省）：网格一次划定（窗口极值 ±10%），不随日扩张 —— 修原版"网格扩张
    摊薄旧筹码"的缺陷；False 复刻原版行为（用于对拍差异）。
    返回逐日指标（含 cost 分位、集中度、获利盘、活跃筹码、穿透率）。
    """
    if not rows:
        return []
    lows = [float(r["low"]) for r in rows]
    highs = [float(r["high"]) for r in rows]
    if fixed_grid:
        # 🔴 2026-10-12 review L5-02（medium）：原先取**全窗口**极值 ⇒ 历史某天的指标会随**未来**价格
        #    漂移（实测同一天 maxΔ获利盘 0.3068/0.830；docstring「后复权 ⇒ 可复现」不成立），
        #    整段算完再按日切片喂回测就等于带前视。现改为**因果锚定**：网格从首日起、只在当日价格
        #    越界时扩张，扩张时把旧筹码**保质量重采样**（避免原版 np.interp 后的摊薄）。
        g_lo, g_hi = lows[0] * (1 - PAD), highs[0] * (1 + PAD)
    else:
        # 复刻原版：网格从**首日**价格区间起、逐日按当日 [low,high] 扩张。
        # 🔴 自检抓到过我这里写错：初始若用全窗口网格，扩张分支**永不触发** ⇒
        #    对拍退化成"两条完全一样的路径"（差异恒 0，根本证伪不了原版缺陷）。
        g_lo, g_hi = lows[0] * (1 - PAD), highs[0] * (1 + PAD)
    if not (g_hi > g_lo):
        g_hi = g_lo + 1e-6
    # ⚠️ 两条路径都用**线性**间距：固定网格与"复刻原版"路径的差异必须**只来自网格扩张**，
    #    否则 EM-02 的对照用例（横盘时两条路径应一致）会因间距类型不同而失去意义（本仓实测踩过）。
    grid = np.linspace(g_lo, g_hi, bins)
    chips = None
    out: list[dict] = []
    prev_close = None
    grid_expansions = 0
    for r in rows:
        low, high, close = float(r["low"]), float(r["high"]), float(r["close"])
        turn = float(r.get("turnover") or 0.0)
        capped = False
        # 因果扩张（仅 fixed_grid）：越界才扩，且旧筹码保质量重采样
        if fixed_grid and chips is not None and (low < grid[0] or high > grid[-1]):
            new_grid = np.linspace(min(grid[0], low * (1 - PAD)), max(grid[-1], high * (1 + PAD)), bins)
            cum = np.concatenate(([0.0], np.cumsum(chips)))
            cdf = np.interp(new_grid, grid, cum[1:], left=0.0, right=float(chips.sum()))
            new_chips = np.diff(np.concatenate(([0.0], cdf)))
            tot = float(new_chips.sum())
            if tot > 0:
                new_chips *= float(chips.sum()) / tot      # **质量守恒**（否则旧筹码被摊薄）
            chips, grid = new_chips, new_grid
            grid_expansions += 1
        if chips is None:
            chips = daily_distribution(low, high, close, grid, method)      # 首日全量初始化
        elif turn > 0:
            decay = turn * decay_k
            if decay > 1.0:                     # 守卫：不静默夹断（正常 A 股不该到这里）
                decay, capped = 1.0, True
            if fixed_grid:
                use_grid, old = grid, chips
            else:                                                            # 原版：网格逐日扩张
                lo2, hi2 = low * (1 - PAD), high * (1 + PAD)
                use_grid = np.linspace(min(grid[0], lo2), max(grid[-1], hi2), bins)
                old = np.interp(use_grid, grid, chips)
            chips = old * (1 - decay) + daily_distribution(low, high, close, use_grid, method) * decay
            if not fixed_grid:
                grid = use_grid
        # 指标
        total = chips.sum()
        below = chips[grid < close].sum() / total if total > 0 else 0.0
        active = ((chips[grid < close * 1.1].sum() - chips[grid < close * 0.9].sum()) / total
                  if total > 0 else 0.0)
        pen = None
        if prev_close is not None and total > 0:
            lo_, hi_ = min(prev_close, close), max(prev_close, close)
            pen = float(chips[(grid >= lo_) & (grid <= hi_)].sum() / total)
        cum = np.cumsum(chips) / total if total > 0 else np.zeros_like(chips)

        def cost(p: float) -> float:
            i = int(np.searchsorted(cum, p / 100.0))
            return float(grid[min(i, len(grid) - 1)])

        c5, c15, c50, c85, c95 = (cost(x) for x in (5, 15, 50, 85, 95))
        out.append({
            "date": str(r["date"]), "close": close, "turnover": turn,
            "decay_capped": bool(capped),          # True ⇒ 换手率 >100%，当日筹码被整段替换
            "grid_lo": float(grid[0]), "grid_hi": float(grid[-1]),   # 网格边界（L5-02：可复现性可查）
            "turnover_suspect": bool(r.get("turnover_suspect", False)),
            "avg_cost": float((chips * grid).sum() / total) if total > 0 else None,
            "winner": float(below), "active_chips": float(active), "penetration": pen,
            "cost05": c5, "cost15": c15, "cost50": c50, "cost85": c85, "cost95": c95,
            "conc_90": ((c95 - c5) / (c95 + c5) * 100) if (c95 + c5) > 0 else None,
            "conc_70": ((c85 - c15) / (c85 + c15) * 100) if (c85 + c15) > 0 else None,
        })
        prev_close = close
    return out


# ══════════════════════════════════════════════════════════════════
# 数据加载（业务层 后复权 OHLC + 东财流通股本 → 换手率）
# ══════════════════════════════════════════════════════════════════

def load_rows(con, code: str, start: str, end: str) -> tuple[list[dict], dict]:
    """读某标的的日线（**后复权**）+ 流通股本，现算换手率。

    🔴 换手率 = vol / free_shares（**vol 单位是股**，2026-10-12 实测：与东财自己的
    TURNOVERRATE 在 72 只龙虎榜股上逐值相等；×100 那版会差 100 倍）。
    free_shares 缺失的日子换手记 0（不衰减）并**计数上报** —— 静默按 0 会让筹码"冻住"。
    """
    q = """
    SELECT strftime(d.trade_date,'%Y%m%d') AS date, d.low, d.high, d.close, d.vol,
           v.free_shares,
           CASE WHEN v.free_shares > 0 THEN d.vol / v.free_shares END AS turnover
      FROM day_adj d
      LEFT JOIN em_valuation v ON v.ts_code = d.ts_code AND v.trade_date = d.trade_date
     WHERE d.ts_code = ? AND d.trade_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
     ORDER BY d.trade_date"""
    s = f"{start[:4]}-{start[4:6]}-{start[6:8]}"
    e = f"{end[:4]}-{end[4:6]}-{end[6:8]}"
    raw = con.execute(q, [code, s, e]).fetchall()
    if not raw:
        return [], {"code": code, "days": 0, "missing_free_shares": 0, "fallback_days": 0,
                    "start": None, "end": None}
    # 流通股本缺失的日子：**用窗口内最近的可用值回填**（可见计数）——
    #   · 直接记 0 换手会让筹码"冻住"（首跑实测：668 天里 667 天缺 ⇒ 获利盘/集中度全是垃圾）；
    #   · 股本随时间变动（增发/回购/解禁），回填是**近似**，误差随 valuation 铺开自动消失；
    #   · 一只股票整段窗口都没有 free_shares ⇒ **拒绝**（fail loudly，不产出垃圾数）。
    fs_known = [float(r[5]) for r in raw if r[5] and float(r[5]) > 0]
    if not fs_known:
        raise ValueError(f"{code}: 窗口内无任何流通股本数据（em_valuation 未覆盖该区间）"
                         f"—— 换手率无从计算，拒绝产出（先跑 东财落地.py --dataset valuation）")
    # 🔴 2026-10-12 review L5-01（high）：原先回填取 fs_known[-1] = **窗口最后一天**的股本 ⇒
    #    em_valuation 只有 13 个季末快照（实测窗口 3,613,812 stock-day 里 98.2% 无当日值），
    #    等于**拿未来股本算过去**（PIT 违规）；且股本跳变不小（as-of 对照 P90=1.68、P99=4.69、
    #    最大 37.8；>1.2 占 20.2%），实测 001289.SZ 两种口径 maxΔ获利盘 **0.8422**、
    #    301165.SZ maxΔ90 集中度 **49.24**。现改为 **as-of 回填**（只用 ≤ 当日的最近快照）。
    rows, miss, fb, suspect, fresh = [], 0, 0, 0, 0
    max_turn, max_stale, last_fs, last_idx = 0.0, 0, None, None
    for i, (d, lo, hi, c, vol, fs, to) in enumerate(raw):
        if fs is not None and float(fs) > 0:
            last_fs, last_idx = float(fs), i       # 当日就是快照日 ⇒ 更新 as-of 值
            use_fs, fresh = last_fs, fresh + 1
        elif last_fs is not None:
            use_fs = last_fs                         # as-of 回填：≤ 当日的最近快照（不是窗口末值）
            fb += 1
            max_stale = max(max_stale, i - (last_idx if last_idx is not None else i))
        else:
            use_fs = None                            # 窗口开头尚无任何快照 ⇒ 换手无从计算
            miss += 1
        turn = max(0.0, (float(vol) / use_fs) if use_fs else 0.0)
        max_turn = max(max_turn, turn)
        bad = turn > MAX_TURNOVER
        suspect += int(bad)
        rows.append({"date": d, "low": float(lo), "high": float(hi), "close": float(c),
                     "turnover": turn, "turnover_suspect": bad})
    n = len(rows)
    ratio = (fb / n) if n else 0.0
    return rows, {"code": code, "days": n,
                  "suspect_turnover_days": suspect, "max_turnover": round(max_turn, 4),
                  "missing_free_shares": miss,
                  "asof_backfilled_days": fb,
                  "fallback_days": fb,                 # 旧键别名（兼容既有消费者/用例）
                  "backfill_ratio": round(ratio, 4), "fresh_snapshot_days": fresh,
                  "max_stale_days": max_stale, "free_shares_last": last_fs,
                  "stale_free_shares": bool(ratio > 0.9),
                  "start": rows[0]["date"], "end": rows[-1]["date"]}


def land_code(code: str, metrics: list[dict], root: str) -> str:
    """落 `D:/A-data/fact/cyq\\<code>.parquet`（**原子写**：.tmp → os.replace）。

    为什么按标的分文件：逐标的幂等（重算某只只覆盖它自己的文件，不需要读改写整份大表），
    消费者用 `read_parquet('.../cyq/*.parquet')` 一次读全。
    """
    import os
    import pyarrow as pa
    import pyarrow.parquet as pq
    os.makedirs(root, exist_ok=True)
    path = os.path.join(root, f"{code}.parquet")
    # 🔴 2026-10-12 review L5-03：两处修正 ——
    #  ① 守卫标记列（decay_capped / turnover_suspect）必须落盘：否则 --allow-suspect-turnover
    #     放行后的产物里 turnover=42.077 看不出"这天已失效"（本次事故正是这么被静默消费的）；
    #  ② 覆盖式落盘改**按 date 合并**：同标的用更短窗口重跑会把历史静默截断（实测 668→286 行，
    #     重叠日 maxΔwinner=0.651）⇒ 现在保留旧文件中不在本次窗口内的日期（新值优先）。
    cols = ["date", "close", "turnover", "avg_cost", "winner", "active_chips", "penetration",
            "cost05", "cost15", "cost50", "cost85", "cost95", "conc_90", "conc_70",
            "decay_capped", "turnover_suspect", "grid_lo", "grid_hi"]
    new_rows = {str(m.get("date")): {c: m.get(c) for c in cols} for m in metrics}
    merged: dict = {}
    if os.path.exists(path):
        try:
            old_tbl = pq.read_table(path)
            for r in old_tbl.to_pylist():
                d = str(r.get("date"))
                if d and d not in new_rows:                 # 旧文件里本次窗口外的日期 → 保留
                    merged[d] = {c: r.get(c) for c in cols}
        except Exception:                                   # noqa: BLE001 —— 旧文件损坏则只写新数据
            merged = {}
    merged.update(new_rows)                                 # 新值优先（重叠日被本次重算覆盖）
    ordered = [merged[d] for d in sorted(merged)]
    tbl = pa.table({c: [r.get(c) for r in ordered] for c in cols})
    tmp = path + ".tmp"
    pq.write_table(tbl, tmp)
    os.replace(tmp, path)
    return path


CYQ_ROOT = FACT_ROOT.as_posix() + "/cyq"


def run(codes: list[str], start: str, end: str, *, land: bool = True,
        bins: int = BINS, method: str = "triangle", root: str = CYQ_ROOT,
        progress=None, allow_suspect: bool = False) -> list[dict]:
    import duckdb
    from lakedb import lake_attach, notify_backup
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'")
    lake_attach(con, "biz", ro=True, use=True)
    out = []
    try:
        for code in codes:
            # 🔴 2026-10-12 review L5-04：单只失败（如无 valuation 覆盖的退市股，实测 83/5,665 只）
            #    原先直接抛 ValueError ⇒ **整批中止**、无 JSON 信封、连第一只的结果也丢。现单只隔离。
            try:
                rows, meta = load_rows(con, code, start, end)
            except Exception as e:                     # noqa: BLE001
                out.append({"code": code, "ok": False, "why": f"{type(e).__name__}: {e}"})
                if progress:
                    progress(f"  {code}  ✗ 跳过：{type(e).__name__}: {str(e)[:60]}")
                continue
            if not rows:
                out.append({**meta, "ok": False, "why": "无数据（代码错/区间空）"})
                if progress:
                    progress(f"  {code}  跳过：无数据")
                continue
            if meta.get("suspect_turnover_days") and not allow_suspect:
                out.append({**meta, "ok": False,
                            "why": (f"换手率异常：{meta['suspect_turnover_days']} 天 > "
                                    f"{MAX_TURNOVER:.0%}（最大 {meta['max_turnover']:.2f}）"
                                    f"—— 筹码分布已失真（decay 被夹成 1）。"
                                    f"先核 vol 数据（见 审查报告 CRITICAL-01），"
                                    f"确需产出请加 --allow-suspect-turnover")})
                if progress:
                    progress(f"  {code}  ✗ 拒跑：{meta['suspect_turnover_days']} 天换手率异常"
                             f"（最大 {meta['max_turnover']:.2f}）")
                continue
            m = cyq_series(rows, bins=bins, method=method)
            path = land_code(code, m, root) if land else None
            last = m[-1]
            out.append({**meta, "ok": True, "path": path, "bins": bins,
                        "capped_days": int(sum(1 for x in m if x.get("decay_capped"))),
                        "last": {k: last[k] for k in ("date", "close", "winner", "avg_cost",
                                                      "conc_90", "active_chips")}})
            if progress:
                progress(f"  {code}  {meta['days']} 天  末日 {last['date']} "
                         f"获利盘 {last['winner']:.3f}  90集中度 {last['conc_90']:.2f}"
                         + (f"  ⚠ 缺流通股本 {meta['missing_free_shares']} 天"
                            if meta["missing_free_shares"] else ""))
    finally:
        con.close()
    if land:
        try:
            notify_backup()
        except Exception:                    # noqa: BLE001
            pass
    return out


# ══════════════════════════════════════════════════════════════════
# 自检（纯函数，不连库）
# ══════════════════════════════════════════════════════════════════

def _self_test() -> int:
    ok = True

    def chk(name: str, cond: bool, extra: object = "") -> None:
        nonlocal ok
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + str(extra)))
        ok = ok and cond

    print("筹码分布 自检：")

    # 🔴 H-01 守卫（2026-10-12 审查）：换手率 >100% 必须可见且拒跑，不许静默夹成 1.0
    _hi = [{"date": "d1", "low": 9.9, "high": 10.1, "close": 10.0, "turnover": 0.5,
            "turnover_suspect": False},
           {"date": "d2", "low": 9.9, "high": 10.1, "close": 10.0, "turnover": 42.077,
            "turnover_suspect": True}]
    _m = cyq_series(_hi)
    chk("守卫：换手率 0.5 不触发夹断", _m[0].get("decay_capped") is False, _m[0].get("decay_capped"))
    chk("守卫：换手率 42.077（科创板事故值）⇒ decay 被夹且逐日标记",
        _m[1].get("decay_capped") is True and _m[1].get("turnover_suspect") is True,
        _m[1].get("decay_capped"))
    chk("守卫阈值常量存在且 =1.0", MAX_TURNOVER == 1.0, MAX_TURNOVER)

    def mk(prices, turn=0.05):
        return [{"date": f"d{i:04d}", "low": p * 0.99, "high": p * 1.01, "close": p,
                 "turnover": turn} for i, p in enumerate(prices)]

    # 1) 不变量
    m = cyq_series(mk([10, 10.2, 9.8, 10.5, 11.0, 10.6, 11.2]))
    last = m[-1]
    chk("获利盘 ∈ [0,1]", 0.0 <= last["winner"] <= 1.0, last["winner"])
    chk("活跃筹码 ∈ [0,1]", 0.0 <= last["active_chips"] <= 1.0, last["active_chips"])
    chk("集中度 ≥ 0 且 cost 分位单调",
        last["conc_90"] >= 0 and last["cost05"] <= last["cost50"] <= last["cost95"],
        (last["conc_90"], last["cost05"], last["cost50"], last["cost95"]))
    chk("平均成本落在价格区间内",
        min(r["low"] for r in mk([10, 10.2, 9.8, 10.5, 11.0, 10.6, 11.2])) * 0.9
        <= last["avg_cost"] <= max(r["high"] for r in mk([10, 10.2, 9.8, 10.5, 11.0, 10.6, 11.2])) * 1.1,
        last["avg_cost"])
    chk("穿透率 ∈ [0,1]（首日为 None）", m[0]["penetration"] is None
        and all(0.0 <= x["penetration"] <= 1.0 for x in m[1:]), [x["penetration"] for x in m[1:]])

    # 2) 换手 100% ⇒ 旧筹码全被替换：分布完全等于当日分布
    #    ⚠️ 不要断言 winner > 0.9 —— 三角分布以收盘为峰，**收盘下方天然只有约一半筹码**
    #    （对称区间理论 50%，离散网格上因峰值 bin 归属会偏到 55~60%）。可断言的是
    #    "支撑集落在当日 [low,high] 内 + 平均成本≈收盘"。
    seq20 = [10, 10, 20]
    a = cyq_series(mk(seq20, turn=1.0))
    lo20, hi20 = 20 * 0.99, 20 * 1.01
    chk("换手 100%：筹码 = 当日分布（旧的全被替换）",
        abs(a[-1]["avg_cost"] - 20) < 0.05 and a[-1]["cost05"] >= lo20 * 0.999
        and a[-1]["cost95"] <= hi20 * 1.001, a[-1])

    # 3) 换手 0 ⇒ 分布不变（停牌不该衰减）
    b = cyq_series(mk([10, 10, 10, 10], turn=0.0))
    chk("换手 0：分布与指标不变（停牌不衰减）",
        all(abs(x["winner"] - b[0]["winner"]) < 1e-12 for x in b), [x["winner"] for x in b])

    # 4) 🔴 网格扩张 vs 固定网格（本仓修复点）—— 必须用**大价格区间**才判得出来：
    #    横盘时两者一致（网格不变）；价格区间放大后，原版路径的网格步长被拉大
    #    （同样是 240 点，要覆盖 10 倍价格区间）⇒ 旧筹码在价格轴上被摊薄。
    #    实测（10→100 逐级 120 天 / 换手 5%）：获利盘最大绝对差 **0.969**、
    #    90 集中度最大绝对差 **14.5** —— 是口径分歧，不是舍入噪声。
    seq = [10 + (90 * k / 119) for k in range(120)]
    fixed = cyq_series(mk(seq, turn=0.05), fixed_grid=True)
    naive = cyq_series(mk(seq, turn=0.05), fixed_grid=False)
    d_win = max(abs(fixed[i]["winner"] - naive[i]["winner"]) for i in range(len(seq)))
    d_con = max(abs(fixed[i]["conc_90"] - naive[i]["conc_90"]) for i in range(len(seq)))
    chk("固定网格：末段筹码收敛（90 集中度 < 40、均价 < 最高价）",
        fixed[-1]["conc_90"] < 40 and fixed[-1]["avg_cost"] < 100,
        (fixed[-1]["conc_90"], fixed[-1]["avg_cost"]))
    chk("🔴 扩网 vs 固定网格：指标显著分歧（本仓修复点，差异可证伪）",
        d_win > 0.05 or d_con > 2.0,
        {"max_winner_diff": round(d_win, 4), "max_conc90_diff": round(d_con, 4)})

    # 5) 收敛性：bins 加倍后关键指标变化应很小（离散化误差可控）
    c1 = cyq_series(mk([10, 10.3, 9.7, 10.8, 11.5, 10.9, 11.8, 12.2]), bins=120)
    c2 = cyq_series(mk([10, 10.3, 9.7, 10.8, 11.5, 10.9, 11.8, 12.2]), bins=480)
    chk("网格加倍：获利盘/平均成本变化 < 2%",
        abs(c1[-1]["winner"] - c2[-1]["winner"]) < 0.02
        and abs(c1[-1]["avg_cost"] - c2[-1]["avg_cost"]) / c2[-1]["avg_cost"] < 0.02,
        (c1[-1]["winner"], c2[-1]["winner"], c1[-1]["avg_cost"], c2[-1]["avg_cost"]))
    chk("uniform 分布也能跑（和=1、获利盘 ∈ [0,1]）",
        0.0 <= cyq_series(mk([10, 10, 10], turn=0.5), method="uniform")[-1]["winner"] <= 1.0)
    # 🔴 L5-02 决定性判据：**因果性** —— 追加一行"未来极值"不得改变已有日期的输出。
    # 旧实现（网格取全窗口极值）会因这一行改变全部历史日 ⇒ 本用例必须红（验牙）。
    _base = mk([10.0, 10.2, 10.1, 10.3, 10.2], turn=0.1)
    _fut = _base + [{"date": "d9999", "low": 1.0, "high": 100.0, "close": 50.0, "turnover": 0.1}]
    _a = cyq_series(_base)
    _b = cyq_series(_fut)
    chk("因果性：追加未来极值行**不改变**已有日期的获利盘/均价（网格因果锚定）",
        all(abs(_a[i]["winner"] - _b[i]["winner"]) < 1e-12
            and abs(_a[i]["avg_cost"] - _b[i]["avg_cost"]) < 1e-12 for i in range(len(_a))),
        [(round(_a[i]["winner"], 6), round(_b[i]["winner"], 6)) for i in range(len(_a))][:3])
    chk("网格边界逐日落盘（可复现性可查）",
        all("grid_lo" in x and "grid_hi" in x and x["grid_hi"] > x["grid_lo"] for x in _a),
        _a[0].get("grid_hi"))

    print("筹码分布 自检：" + ("全部通过" if ok else "有 FAIL"))
    return 0 if ok else 1


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("筹码分布")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(add_help=True, description="筹码分布（CYQ）")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--codes", default="", help="逗号分隔的 ts_code")
    ap.add_argument("--start", default="20240101")
    ap.add_argument("--end", default=datetime.now().strftime("%Y%m%d"))
    ap.add_argument("--bins", type=int, default=BINS)
    ap.add_argument("--method", default="triangle", choices=["triangle", "uniform"])

    ap.add_argument("--root", default=CYQ_ROOT)
    ap.add_argument("--no-land", action="store_true", help="只算不落盘")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--allow-suspect-turnover", action="store_true",
                    # ⚠️ argparse 的 help 会走 `help_string % params`：裸 `%` 会被当格式符，
                    # `--help` 直接 ValueError 崩掉（2026-10-20 门禁「CLI 契约」域 F5 抓到）⇒ 写成 %%
                    help="换手率 >100%% 时仍然产出（缺省=拒跑，避免静默产出失效的筹码分布）")
    args = ap.parse_args(argv)
    if args.self_test:
        return _self_test()
    codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    if not codes:
        print("bad_args: 需要 --codes（或 --self-test）")
        return 2
    out = run(codes, args.start, args.end, land=not args.no_land, bins=args.bins,
              method=args.method, root=args.root,
              progress=(None if args.json else print),
              allow_suspect=args.allow_suspect_turnover)
    if args.json:
        print(json.dumps({"schema": 1, "ok": all(o["ok"] for o in out), "command": "cyq",
                          "data": out}, ensure_ascii=False))
    else:
        bad = [o for o in out if not o["ok"]]
        print(f"完成 {len(out) - len(bad)}/{len(out)} 只"
              + (f"；失败：{[o['code'] for o in bad]}" if bad else "")
              + (f"；落盘目录 {args.root}" if not args.no_land else "（未落盘）"))
    return 0 if all(o["ok"] for o in out) else 1


if __name__ == "__main__":
    sys.exit(_LOG.run(main))

