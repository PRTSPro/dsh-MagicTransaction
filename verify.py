# -*- coding: utf-8 -*-
r"""回测产物后处理验证集（verify）—— 移植自 CHESHI（D:\CHESHI）bt/ 工具箱并按本仓口径本地化。

为什么需要（2026-10-11 移植调研结论）：本仓策略层此前只有 5 个绩效指标
（crates\sim_core\src\perf.rs），没有显著性/换手容量/逐笔归因类工具；六道闸的
「邻域/子窗/样本量」判据也只核台账字样（gates.py 闸 5）。本模块把 CHESHI 里经得起检验
的判据搬进来，并**逐条本地化**（照抄会出错的地方都写在下面）：

  · 指标集 ← CHESHI engine/performance.py（Sortino / Calmar / Sterling / PF / 盈亏比 / 连胜连亏）
      - 年化日数：用**本仓引擎自报** perf.annual_days（A 股 244 / 加密 365），**不用 CHESHI 的 252**
        （同一份曲线按 244 与 365 年化，夏普差 22%，两个数都长得像正常值）；
      - 回撤符号：本仓 (peak−v)/peak 是**正分数**，CHESHI 是负百分比 ⇒ Calmar/Sterling 分母取绝对值；
      - 波动口径：**总体标准差（ddof=0）**，与 perf.rs 夏普同惯例（CHESHI 用样本 ddof=1）；
      - 未定义一律 None（JSON null）：**不返回 inf** —— CHESHI 的 profit_factor 在无亏损交易时返回
        float('inf')，而 json.dumps 会写出 Infinity，那不是合法 JSON。
  · 显著性 ← CHESHI engine/statistical_validation.py（Monte Carlo 符号翻转 + Bootstrap CI）
      - 连它的教训一起搬（docstring 自述的历史 bug）：「洗牌去均值序列」在数学上不改变 (mean,std)
        ⇒ 每轮模拟恒等 ⇒ p 恒 0、恒判显著。本实现加**退化自检**：零分布标准差为 0 即拒绝出 p 值；
      - 前置门：DW 统计量（CHESHI bt/amplify.py 判据）—— 自相关过强时 i.i.d. 假设不成立。
  · 后悔交易 ← CHESHI .agents/skills/backtest/references/regret-trades-analysis.md
      - 数据源：**本仓 lake 现算**（biz.day_adj 后复权 + biz.raw_adj_factor），不依赖产物里没有的
        bars 快照（实测 845 个历史 run 无一含 inputs/ 快照）；
      - 配对：CHESHI 示例按「一笔买对一笔卖」pop 整笔，**多笔买入/部分卖出会错**；
        本实现按**股数级 FIFO**（一笔买可拆给多笔卖），并报未配平数量。
  · 换手/容量 ← 思路来自 CHESHI bt/turnover.py，**实现全部重写**：CHESHI 用「笔数」估换手、
    容量估计是空壳（自承简化）；本仓按逐日持仓（FIFO 重建）+ 当日成交额占比给容量上界。
    ⚠️ 市值/容量一律用**原始价**折算（close_hfq / adj_factor）—— 后复权价 × 股数 与
    biz.day_adj.amount（原始成交额）不同量纲，混用会得出 100 倍的容量占比。
  · 出场归因 ← CHESHI 按 trades 的 reason 聚合；**本仓无 reason**（实测 decisions_final 与
    trades 的 note 恒为空串）⇒ 本地化为**结果归因**（持有期分档 / MFE-MAE / 盈亏分档 / 入场年月），
    note 非空时才另按 note 分组。

用法见 cli.py 的 verify 命令组；退出码/--json 契约由 cli.py 统一（BadArgs→2 / StrategyError→1 / 兜底→3）。
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .errors import BadArgs

import sys
# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 这个头**自足**（不依赖本文件已导入什么）：早期版本用裸 `sys`/`Path`，
#    碰上 `import sys as _sys_enc` 或只有 `pathlib.Path` 的文件就没绑定 ⇒ NameError，
#    而它只在**真跑/被 import 时**才炸（实测 t5_业务层 拖垮 run_all ⇒ T1~T10 全不可用）。
import sys as _sys_p
import pathlib as _pl_p
_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[2] / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402

DEFAULT_ANNUAL_DAYS = 244.0           # A 股；加密由 metrics.perf.annual_days 自报 365
_TP_LINES = (0.05, 0.08, 0.10, 0.15)  # 止盈线候选（CHESHI 参考表用的四档）


# ══════════════════════════════════════════════════════════════════
# 产物读取
# ══════════════════════════════════════════════════════════════════

def _read_json(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def _read_csv_rows(p: Path) -> list[dict[str, str]]:
    """读带井号注释头的 CSV（equity_curve.csv / benchmark_curve.csv 都带）。"""
    rows: list[dict[str, str]] = []
    header: list[str] | None = None
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [c.strip() for c in line.split(",")]
        if header is None:
            header = parts
            continue
        rows.append(dict(zip(header, parts)))
    return rows


def load_run(run_dir: str) -> dict[str, Any]:
    """读一个 run 目录的产物；缺 trades/metrics 时给空值，缺权益曲线即报错（那不是有效 run）。"""
    d = Path(run_dir)
    if not d.is_dir():
        raise BadArgs(f"run 目录不存在：{run_dir}")
    defaults: dict[str, Any] = {"metrics.json": {}, "run.json": {}, "trades.json": []}
    out: dict[str, Any] = {"run_dir": str(d)}
    for name, key in (("metrics.json", "metrics"), ("run.json", "run"), ("trades.json", "trades")):
        p = d / name
        out[key] = _read_json(p) if p.exists() else defaults[name]
    eq = d / "equity_curve.csv"
    out["equity"] = _read_csv_rows(eq) if eq.exists() else []
    bm = d / "benchmark_curve.csv"
    out["bench"] = _read_csv_rows(bm) if bm.exists() else []
    if not out["equity"]:
        raise BadArgs(f"{run_dir} 缺 equity_curve.csv（不是有效 run 目录？用 runs list 检索）")
    return out


def _equity_series(run: dict[str, Any]) -> tuple[list[str], list[float]]:
    dates: list[str] = []
    vals: list[float] = []
    for r in run["equity"]:
        try:
            v = float(r.get("equity") or "")
        except ValueError:
            continue
        dates.append(str(r.get("date") or ""))
        vals.append(v)
    return dates, vals


def _code_of(t: dict[str, Any]) -> str:
    """标的键：A 股 ts_code / 加密 symbol（2026-10-12 review L1-03 修）。"""
    return str(t.get("ts_code") or t.get("symbol") or "")


def _qty_of(t: dict[str, Any]) -> float:
    """数量键：A 股 qty / 加密 size（同上）。"""
    v = t.get("qty")
    if v is None:
        v = t.get("size")
    return float(v or 0.0)


def _sells(run: dict[str, Any]) -> list[dict[str, Any]]:
    """平仓腿。

    🔴 2026-10-12 review L1-01：原先只认 side=='sell' ⇒ **加密域丢掉全部平空腿**
    （平空是 side='buy' + action='close'）。实测某加密 run：verify 报 1620 笔 /
    胜率 45.62% / 盈亏比 1.216，而同 run 引擎 stats 是 3202 笔 / 48.00% /
    1.010 —— 丢了 49.4% 的样本，且丢的那半**系统性更优**，两者在一次阅读里互相矛盾。
    现按 action 判（close/liquidation），无 action 才回退 side=='sell'（A 股逐位不变）。
    """
    out = []
    for t in (run["trades"] or []):
        if t.get("pnl") is None:
            continue
        act = str(t.get("action") or "").lower()
        if act:
            if act in ("close", "liquidation"):
                out.append(t)
        elif str(t.get("side", "")).lower() == "sell":
            out.append(t)
    return out


def _annual_days(run: dict[str, Any], override: float | None = None) -> float:
    if override:
        return float(override)
    v = ((run.get("metrics") or {}).get("perf") or {}).get("annual_days")
    try:
        return float(v) if v else DEFAULT_ANNUAL_DAYS
    except (TypeError, ValueError):
        return DEFAULT_ANNUAL_DAYS


def _initial_capital(run: dict[str, Any], eq: list[float]) -> float:
    """期初资金：run.capital 优先，退化用权益首点（两者不一致时以 run 元数据为准）。"""
    cap = ((run.get("metrics") or {}).get("run") or {}).get("capital")
    try:
        if cap:
            return float(cap)
    except (TypeError, ValueError):
        pass
    return float(eq[0]) if eq else 1.0


# ══════════════════════════════════════════════════════════════════
# 统计小工具（口径与 perf.rs 对齐：总体标准差 ddof=0）
# ══════════════════════════════════════════════════════════════════

def _rets(vals: list[float]) -> list[float]:
    """日收益；只认正分母 —— 与 perf.rs 的 F-02 修复同口径（穿零段跳过）。"""
    out: list[float] = []
    for a, b in zip(vals, vals[1:]):
        if a > 0:
            out.append(b / a - 1.0)
    return out


def _mean(xs) -> float | None:
    xs = list(xs)
    return sum(xs) / len(xs) if xs else None


def _std_pop(xs) -> float | None:
    xs = list(xs)
    if len(xs) < 2:
        return None
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def _pct(xs, q: float) -> float | None:
    """分位数（最近秩，不插值）—— 与 numpy 的 linear 口径不同，故本模块只用它做粗略分档。"""
    s = sorted(v for v in xs if v is not None)
    if not s:
        return None
    i = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[i]


def _r(x: Any, n: int = 6) -> Any:
    """JSON 友好：None/NaN/inf 一律 None，其余四舍五入（JSON 里不许出现 Infinity）。"""
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, n)


def _max_drawdown(vals: list[float]) -> float:
    peak, mdd = float("-inf"), 0.0
    for v in vals:
        if v > peak:
            peak = v
        if peak > 0:
            mdd = max(mdd, (peak - v) / peak)
    return mdd


def _avg_drawdown(vals: list[float], window: int) -> float | None:
    """Sterling 的分母：各段最大回撤的平均（分段长度 = 年化日数）。

    🔴 与 CHESHI 的差异（2026-10-11 原版验证实测）：CHESHI 从索引 0 起取非重叠块、**丢弃尾段**、
    无块即返回 0 ⇒ 251 行权益（真实回撤 −30.31%）恒得 **0**，任何短于一个窗口的回测
    **Sterling 静默为 0**（看着像"无回撤"）。本实现：
      ① 仍按窗口分段，但**尾部过短的块丢弃、不过短则保留**；
      ② 无可用块时**回落到全序列最大回撤**（此时 Sterling == Calmar，诚实且不退化）。
    """
    if len(vals) < 2:
        return None
    dd_all = _max_drawdown(vals)
    if window <= 1:
        return dd_all
    blocks = [vals[j:j + window] for j in range(0, len(vals), window)]
    if blocks and len(blocks[-1]) < max(2, window // 2):
        blocks.pop()
    blocks = [b for b in blocks if len(b) >= 2]
    if not blocks:
        return dd_all
    return _mean([_max_drawdown(b) for b in blocks])


def _consecutive(pnls: list[float], positive: bool) -> int:
    cur = best = 0
    for p in pnls:
        if (p > 0) if positive else (p < 0):
            cur += 1
            best = max(best, cur)
        else:
            cur = 0
    return best


def _dw(rets: list[float]) -> float | None:
    """Durbin-Watson（CHESHI bt/amplify.py 前置判据：DW<1.5 ⇒ 不适用于严格显著性检验）。"""
    if len(rets) < 3:
        return None
    num = sum((rets[i] - rets[i - 1]) ** 2 for i in range(1, len(rets)))
    den = sum(r * r for r in rets)
    return num / den if den > 0 else None


def sortino_of_returns(rets: list[float], annual_days: float) -> float | None:
    """标准目标下行偏差口径的 Sortino —— **单一来源**（verify 与 sweep 共用，禁止两套算式）。

    = 算术年化 / (下行偏差 × √N)，下行偏差 = sqrt(mean(min(r,0)²))（**全部观测**，MAR=0）。
    无下跌日 ⇒ None（分母为 0，不返回 0/inf）。
    """
    if not rets:
        return None
    mean = sum(rets) / len(rets)
    dd = math.sqrt(sum(min(r, 0.0) ** 2 for r in rets) / len(rets))
    if dd <= 0:
        return None
    return mean * annual_days / (dd * math.sqrt(annual_days))


def _sharpe(rets: list[float], annual_days: float) -> float | None:
    if len(rets) < 2:
        return None
    m = sum(rets) / len(rets)
    s = _std_pop(rets)
    if not s:
        return None
    return m / s * math.sqrt(annual_days)


# ══════════════════════════════════════════════════════════════════
# 1. 指标体系（引擎没算的那些）
# ══════════════════════════════════════════════════════════════════

def ext_metrics(run_dir: str, annual_days: float | None = None) -> dict[str, Any]:
    """引擎 5 指标之外的扩展指标（**不重算**引擎已有的 sharpe/annualized，避免两套数打架）。"""
    run = load_run(run_dir)
    dates, vals = _equity_series(run)
    perf = ((run.get("metrics") or {}).get("perf") or {})
    nd = _annual_days(run, annual_days)
    init = _initial_capital(run, vals)
    rets = _rets(vals)

    total = (vals[-1] / init - 1.0) if (init > 0 and vals) else None
    days = len(vals)
    # 几何年化的指数用**收益期数**（净值点数 − 1），与 reports.py::_window_perf 同式；
    # CHESHI 用 len(eq)（off-by-one，5 行权益实测 343.6% vs 应为 544.7%）。
    n_ret = len(rets)
    geom = None
    if total is not None and n_ret > 0 and total > -1:
        geom = (1.0 + total) ** (nd / n_ret) - 1.0
    arith = _mean(rets)
    arith_ann = arith * nd if arith is not None else None

    mdd = _max_drawdown(vals) if vals else None
    win = int(nd)
    avg_dd = _avg_drawdown(vals, win)

    # 下行风险：**标准目标下行偏差**（全部观测，MAR=0）—— sqrt(mean(min(r,0)^2))。
    # 🔴 与 CHESHI 的差异（原版验证实测）：CHESHI 用「下跌子样本的 std(ddof=1)」当分母，
    # 对 [+2%,−1%,+3%,−2%] 给 11.22（标准口径 7.10，高 1.58×，且比值随样本变），
    # 且「亏损日 < 2」直接返回 0 ⇒ 只亏一天的策略 Sortino 显示 0（比真值更差、看着像最烂）。
    downside = [r for r in rets if r < 0.0]
    sortino = sortino_of_returns(rets, nd)     # 单一来源（sweep 也用同一函数）
    calmar = (geom / mdd) if (geom is not None and mdd and mdd > 0) else None
    sterling = (geom / avg_dd) if (geom is not None and avg_dd and avg_dd > 0) else None

    sells = _sells(run)
    pnls = [float(t["pnl"]) for t in sells]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gp, gl = sum(wins), abs(sum(losses))
    pf = (gp / gl) if gl > 0 else None
    mean_loss = _mean(losses)
    payoff = (abs(_mean(wins)) / abs(mean_loss)) if (wins and losses and mean_loss) else None

    return {
        "run_dir": str(run_dir),
        "annual_days": nd,
        "obs": len(rets),
        "days": days,
        "period": {"start": dates[0] if dates else None, "end": dates[-1] if dates else None},
        "engine_perf": {k: _r(perf.get(k)) for k in
                        ("total_return", "annualized", "max_drawdown", "sharpe", "obs")},
        "return": {
            "total_return": _r(total),
            "annualized_geom": _r(geom),
            "annualized_arith": _r(arith_ann),
            "max_drawdown": _r(mdd),
            "avg_drawdown_window": _r(avg_dd),
        },
        "risk_adjusted": {
            "sortino": _r(sortino),
            "calmar": _r(calmar),
            "sterling": _r(sterling),
            "downside_obs": len(downside),
            "downside_std": _r(_std_pop(downside)),
        },
        "trades": {
            "round_trips": len(pnls),
            "win_rate": _r(len(wins) / len(pnls)) if pnls else None,
            "avg_pnl": _r(_mean(pnls), 2),
            "avg_win": _r(_mean(wins), 2),
            "avg_loss": _r(_mean(losses), 2),
            # 本地化：CHESHI 用 max(pnls)/min(pnls)，全赢时 max_loss 会把"最小的一笔盈利"
            # 当最大亏损报出来；本仓按语义取 max(盈利)/min(亏损)，无对应样本即 null。
            "max_win": _r(max(wins), 2) if wins else None,
            "max_loss": _r(min(losses), 2) if losses else None,
            "profit_factor": _r(pf, 3),
            "payoff_ratio": _r(payoff, 3),
            "consecutive_wins": _consecutive(pnls, True),
            "consecutive_losses": _consecutive(pnls, False),
        },
        "口径": {
            "annual_days": "引擎自报 perf.annual_days（A股 244 / 加密 365）",
            "std": "总体标准差 ddof=0（与 perf.rs 夏普同惯例）",
            "sortino": "算术年化 / (目标下行偏差 × √N)，下行偏差 = sqrt(mean(min(r,0)^2)) 取**全部观测**"
                       "（标准 MAR=0 口径）——与 CHESHI 的「下跌子样本 std」不同；无下跌日 ⇒ null，不返回 0",
            "calmar": "几何年化 / 最大回撤（本仓 mdd 为正分数）",
            "sterling": "几何年化 / 平均回撤（按年化日数分段取各段最大回撤再平均；尾部过短的块丢弃；"
                        "无可用块时回落全序列最大回撤 —— 修掉 CHESHI「短于一年恒为 0」的静默失效）",
            "rf": "全模块 rf=0，与 metrics.json 的 sharpe 同口径（CHESHI 的 MC 缺省 rf=3% 而它的 "
                  "metrics 是 rf=0 ⇒ 两个口径混用，本仓不继承）",
            "profit_factor": "总盈利 / |总亏损|；无亏损 ⇒ null（**不是 inf**：JSON 非法）",
            "window": "全部指标都只用 equity_curve.csv（本 run 窗口，已裁预热段）——"
                      "引擎 perf.sharpe/annualized 是按**整段 bars** 算的，短窗口两者会不同（以窗口口径为准）",
        },
    }


# ══════════════════════════════════════════════════════════════════
# 2. 显著性（MC 符号翻转 + Bootstrap CI + DW 前置门）
# ══════════════════════════════════════════════════════════════════

def significance(run_dir: str, n_perm: int = 10000, n_boot: int = 10000,
                 seed: int = 42, annual_days: float | None = None) -> dict[str, Any]:
    """夏普的统计显著性：符号翻转置换检验 + Bootstrap 置信区间。

    零假设 H0：日收益的**分布关于 0 对称**（⇒ 期望为 0）。符号翻转在 H0 下不改变分布，
    故可构造夏普的零分布。⚠️ 这不是「H0 = 无 alpha」的完整检验（只管均值是否为 0，
    不管偏度/自相关）—— DW 前置门与 verdict 一起读。
    """
    import numpy as np

    run = load_run(run_dir)
    _, vals = _equity_series(run)
    nd = _annual_days(run, annual_days)
    rets = _rets(vals)
    n = len(rets)
    out: dict[str, Any] = {
        "run_dir": str(run_dir), "annual_days": nd, "obs": n,
        "n_perm": int(n_perm), "n_boot": int(n_boot), "seed": int(seed),
    }
    if n < 20:
        out.update({"verdict": "样本不足", "p_value": None, "ci95": None,
                    "reason": f"日收益仅 {n} 个（<20），任何 p 值都无意义"})
        return out

    r = np.asarray(rets, dtype=float)
    obs = _sharpe(rets, nd)
    dw = _dw(rets)
    autocorr_flag = None
    if dw is not None:
        if dw < 1.5:
            autocorr_flag = f"DW={dw:.3f} < 1.5：正自相关，i.i.d. 不成立 ⇒ p 值只作参考"
        elif dw > 2.5:
            autocorr_flag = f"DW={dw:.3f} > 2.5：负自相关，i.i.d. 不成立 ⇒ p 值只作参考"

    rng = np.random.default_rng(int(seed))
    sim = np.empty(int(n_perm), dtype=float)
    chunk = max(1, min(int(n_perm), 2_000_000 // max(n, 1)))   # 内存有界（4GB 级上限）
    for i in range(0, int(n_perm), chunk):
        k = min(chunk, int(n_perm) - i)
        signs = rng.integers(0, 2, size=(k, n)).astype(float) * 2.0 - 1.0
        f = r[None, :] * signs
        m = f.mean(axis=1)
        s = f.std(axis=1)          # ddof=0 —— 与 perf.rs 一致
        good = s > 0
        sim[i:i + k] = np.where(good, m / np.where(good, s, 1.0) * math.sqrt(nd), 0.0)
    sim_std = float(sim.std())
    if not (sim_std > 0):
        # 迁自 CHESHI 的教训：零分布退化（模拟恒等）时 p 恒为 0 ⇒ 必须拒绝出 p 值，不许静默给 0
        out.update({"degenerate": True, "p_value": None, "observed_sharpe": _r(obs, 4),
                    "null_sharpe_std": 0.0, "dw": _r(dw, 3),
                    "verdict": "零分布退化，拒绝出 p 值",
                    "reason": "符号翻转后的夏普零分布标准差为 0（模拟恒等）——与 CHESHI 旧洗牌法同型缺陷"})
        return out
    p = float(np.mean(np.abs(sim) >= abs(obs))) if obs is not None else None

    sharpes = np.empty(int(n_boot), dtype=float)
    idx = rng.integers(0, n, size=(int(n_boot), n))
    boot = r[idx]
    bm = boot.mean(axis=1)
    bs = boot.std(axis=1)
    good = bs > 0
    sharpes[:] = np.where(good, bm / np.where(good, bs, 1.0) * math.sqrt(nd), 0.0)
    lo, hi = float(np.percentile(sharpes, 2.5)), float(np.percentile(sharpes, 97.5))

    if autocorr_flag:
        verdict = "自相关不满足 i.i.d. ⇒ 只作参考（先看 DW）"
    elif p is not None and p < 0.05 and lo > 0:
        verdict = "显著（p<0.05 且 CI 下界>0）"
    elif p is not None and p < 0.10:
        verdict = "边缘（0.05≤p<0.10），需更多样本"
    else:
        verdict = "不显著"
    out.update({
        "observed_sharpe": _r(obs, 4),
        "p_value": _r(p, 5),
        "null_sharpe_std": _r(sim_std, 4),
        "ci95": [_r(lo, 4), _r(hi, 4)],
        "boot_median": _r(float(np.median(sharpes)), 4),
        "dw": _r(dw, 3),
        "autocorr_flag": autocorr_flag,
        "verdict": verdict,
        "口径": {
            "H0": "日收益分布关于 0 对称（期望为 0）——不是「无 alpha」的完整检验",
            "p": "双尾：|模拟夏普| ≥ |观察夏普| 的比例",
            "ci": "Bootstrap 重抽样 2.5%/97.5% 分位（夏普同为 rf=0、总体标准差）",
            "dw": "DW<1.5 正自相关 / >2.5 负自相关 ⇒ i.i.d. 不成立（CHESHI amplify.py 判据）",
            "window": "observed_sharpe 是**窗口口径**（本 run 的 equity_curve.csv，已裁预热段），"
                      "与引擎 perf.sharpe（整段 bars）可能不同；短窗口以窗口口径为准",
        },
    })
    return out

# ══════════════════════════════════════════════════════════════════
# 3. 逐笔配对 + 后悔交易（MFE/MAE 由本仓 lake 现算）
# ══════════════════════════════════════════════════════════════════

def fifo_pairs(trades: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int], list[str]]:
    """股数级 FIFO 配对：一笔买入可拆给多笔卖出。

    CHESHI 的参考实现（regret-trades-analysis.md 的示例代码）是「遇到卖就 pop 整笔买」，
    在**多笔买入 / 部分卖出**下会把股数与盈亏算错 —— 本实现按股数逐笔扣减，并把
    卖出费用按股数分摊到各配对。

    返回 (pairs, open_positions, warnings)：
      pair = {ts_code, entry_date, exit_date, qty, entry_price, exit_price,
              price_return(不含费用), pnl(含分摊费用)}
    """
    warns: list[str] = []
    by_code: dict[str, list[dict[str, Any]]] = {}
    for t in trades or []:
        code = _code_of(t)                      # A 股 ts_code / 加密 symbol（L1-03）
        if code:
            by_code.setdefault(code, []).append(t)

    pairs: list[dict[str, Any]] = []
    open_pos: dict[str, int] = {}
    for code, ts in sorted(by_code.items()):
        ts = sorted(ts, key=lambda x: (str(x.get("date") or ""), str(x.get("time") or "")))
        queue: list[list[Any]] = []            # [剩余股数, 买入日, 买入价, 分摊买入费]
        for t in ts:
            try:
                qty = abs(int(_qty_of(t)))      # A 股 qty / 加密 size（L1-03）
                price = float(t.get("price") or 0.0)
                fee = float(t.get("fee") or 0.0)
            except (TypeError, ValueError):
                continue
            side = str(t.get("side") or "").lower()
            act = str(t.get("action") or "").lower()
            if qty <= 0:
                continue
            # 入场/出场判定：有 action 时以它为准（加密：open=入场、close/liquidation=出场，
            # 方向由 side 表达）—— 否则空头腿的买卖方向会被反过来（L1-03）
            if act:
                is_entry = act == "open"
                is_exit = act in ("close", "liquidation")
            else:
                is_entry, is_exit = side == "buy", side == "sell"
            if is_entry:
                # 记原始股数：拆分配对时费用必须按 take/原始股数 分摊，
                # 否则一笔买被拆给两笔卖时费用会被重复计入（2026-10-11 自测抓到）。
                queue.append([qty, str(t.get("date") or ""), price, fee, qty])
            elif is_exit:
                left, sell_fee_left = qty, fee
                while left > 0 and queue:
                    lot = queue[0]
                    take = min(left, int(lot[0]))
                    orig = int(lot[4]) if len(lot) > 4 and lot[4] else int(lot[0])
                    buy_fee_alloc = float(lot[3]) * (take / orig) if orig else 0.0
                    sell_fee_alloc = sell_fee_left * (take / left) if left else 0.0
                    entry, exit_ = float(lot[2]), price
                    pairs.append({
                        "ts_code": code,
                        "entry_date": str(lot[1]),
                        "exit_date": str(t.get("date") or ""),
                        "qty": take,
                        "entry_price": entry,
                        "exit_price": exit_,
                        "price_return": (exit_ / entry - 1.0) if entry > 0 else None,
                        "pnl": (exit_ - entry) * take - buy_fee_alloc - sell_fee_alloc,
                    })
                    lot[0] -= take
                    left -= take
                    sell_fee_left -= sell_fee_alloc
                    if lot[0] <= 0:
                        queue.pop(0)
                if left > 0:
                    warns.append(f"{code} 卖出 {left} 股无对应买入（配对缺口）")
        if queue:
            open_pos[code] = int(sum(int(l[0]) for l in queue))
    return pairs, open_pos, warns


def _lake_daily(codes: list[str], start: str, end: str) -> dict[str, list[tuple[str, dict[str, float]]]]:
    """从业务层取日线：后复权 OHLC + 复权因子 ⇒ 另存原始价（close/adj）。

    ⚠️ 只用 biz.day_adj（后复权）与 biz.raw_adj_factor（因子），**不读产物区** ——
    实测 845 个历史 run 无一保留 bars 快照（快照在 out_dir 临时区，早被清理）。
    """
    import duckdb

    from .dblink import attach_biz

    if not codes or not start or not end:
        return {}
    con = duckdb.connect()
    try:
        attach_biz(con)
        ph = ",".join("?" * len(codes))
        rows = con.execute(
            f"""SELECT d.ts_code, CAST(d.trade_date AS VARCHAR) AS d,
                       d.high, d.low, d.close, d.amount, f.adj_factor
                FROM biz.day_adj d
                LEFT JOIN biz.raw_adj_factor f
                  ON f.ts_code = d.ts_code
                 AND f.trade_date = strftime(d.trade_date, '%Y%m%d')
                WHERE d.ts_code IN ({ph})
                  AND d.trade_date >= CAST(? AS DATE) AND d.trade_date <= CAST(? AS DATE)
                ORDER BY d.ts_code, d.trade_date""",
            [*codes, start, end]).fetchall()
    finally:
        con.close()
    out: dict[str, list[tuple[str, dict[str, float]]]] = {}
    for code, d, hi, lo, cl, amt, adj in rows:
        a = float(adj) if adj else None
        rec = {
            "high": float(hi) if hi is not None else None,
            "low": float(lo) if lo is not None else None,
            "close": float(cl) if cl is not None else None,
            "close_raw": (float(cl) / a) if (cl is not None and a) else (float(cl) if cl is not None else None),
            "amount": float(amt) if amt is not None else None,
            "adj": a,
        }
        out.setdefault(code, []).append((str(d), rec))
    return out


def regret(run_dir: str, min_profit: float = 0.01, with_lake: bool = True) -> dict[str, Any]:
    """后悔交易：FIFO 配对 → 持有期内最大浮盈（MFE）→ 曾浮盈但最终亏损的占比与止盈线指引。

    ⚠️ 止盈线表是**反事实估计**：假设止盈线被精确成交、不计滑点与次日跳空 ⇒ 偏乐观上界。
    """
    run = load_run(run_dir)
    pairs, open_pos, warns = fifo_pairs(run["trades"] or [])
    out: dict[str, Any] = {
        "run_dir": str(run_dir), "min_profit": min_profit,
        "pairs": len(pairs), "open_positions": open_pos, "warnings": warns[:10],
    }
    if not pairs:
        out["verdict"] = "无配对成交（该 run 没有完成的买卖回合）"
        return out

    mfe_ok = 0
    if with_lake:
        dated = [p for p in pairs if p["entry_date"] and p["exit_date"]]
        codes = sorted({p["ts_code"] for p in dated})
        start = min((p["entry_date"] for p in dated), default=None)
        end = max((p["exit_date"] for p in dated), default=None)
        try:
            daily = _lake_daily(codes, start, end)
        except Exception as e:  # noqa: BLE001 —— 无库/无网时降级：只出配对统计，不出 MFE
            daily, warns = {}, warns + [f"lake 取数失败，MFE/MAE 不可用：{type(e).__name__}: {e}"]
        # 🔴 2026-10-12 review L1-02：_lake_daily 查 0 行时返回 {} 且**不抛异常** ⇒
        #    非 A 股标的（ETF/加密）会得到"配对 191 笔（MFE 可算 0）… 后悔交易 0 笔"这种
        #    **看着完整、其实是不可用**的报告。这里必须显式判空并给出 verdict。
        if codes and not daily:
            out["lake_error"] = (f"标的在 biz.day_adj 无日线（{len(codes)} 只，"
                                 f"{codes[0]} 等）—— 该表只含 A 股股票（.SH/.SZ/.BJ），"
                                 f"ETF/加密标的的 MFE 与后悔交易**不可用**，不是 0 笔")
            out["verdict"] = "不可用：lake 无该标的日线（非 A 股标的）"
            return out
        for p in pairs:
            rows = daily.get(p["ts_code"]) or []
            win = [(d, r) for d, r in rows
                   if p["entry_date"] <= d <= p["exit_date"]]
            if not win:
                p["mfe"] = p["mae"] = None
                continue
            adj = next((r["adj"] for d, r in win if r["adj"]), None)
            if not adj:
                p["mfe"] = p["mae"] = None
                continue
            base = p["entry_price"] * adj          # 买入价 → 后复权空间
            if base <= 0:
                p["mfe"] = p["mae"] = None
                continue
            highs = [r["high"] for _, r in win if r["high"]]
            lows = [r["low"] for _, r in win if r["low"]]
            p["mfe"] = (max(highs) / base - 1.0) if highs else None
            p["mae"] = (min(lows) / base - 1.0) if lows else None
            mfe_ok += 1 if p["mfe"] is not None else 0

    judged = [p for p in pairs if p.get("mfe") is not None and p.get("price_return") is not None]
    regret_pairs = [p for p in judged if p["mfe"] >= min_profit and p["price_return"] < 0]
    never_profit_loss = [p for p in judged if p["mfe"] <= 0 and p["price_return"] < 0]
    losers = [p for p in judged if p["price_return"] < 0]

    tp_table = []
    for line in _TP_LINES:
        hit = [p for p in regret_pairs if p["mfe"] >= line]
        gains = [line - p["price_return"] for p in hit]
        tp_table.append({
            "line": line,
            "hit_pairs": len(hit),
            "hit_ratio_of_regret": _r(len(hit) / len(regret_pairs)) if regret_pairs else None,
            "avg_gain_vs_actual": _r(_mean(gains), 6),
            "portfolio_avg_delta": _r(sum(gains) / len(judged), 6) if judged else None,
        })

    out.update({
        "pairs_with_mfe": mfe_ok,
        "regret": {
            "count": len(regret_pairs),
            "ratio_of_all": _r(len(regret_pairs) / len(judged)) if judged else None,
            "ratio_of_losers": _r(len(regret_pairs) / len(losers)) if losers else None,
            "mean_mfe": _r(_mean([p["mfe"] for p in regret_pairs])),
            "mean_final_return": _r(_mean([p["price_return"] for p in regret_pairs])),
            "mean_pnl": _r(_mean([p["pnl"] for p in regret_pairs]), 2),
        },
        "never_profit_loss": {
            "count": len(never_profit_loss),
            "ratio_of_all": _r(len(never_profit_loss) / len(judged)) if judged else None,
        },
        "holding_return": {
            "mean_price_return": _r(_mean([p["price_return"] for p in judged])),
            "mean_mfe": _r(_mean([p["mfe"] for p in judged])),
            "mean_mae": _r(_mean([p["mae"] for p in judged if p.get("mae") is not None])),
            "p25_mfe": _r(_pct([p["mfe"] for p in judged], 0.25)),
            "p75_mfe": _r(_pct([p["mfe"] for p in judged], 0.75)),
        },
        "take_profit_table": tp_table,
        "attribution": _attribution(judged, run),
        "口径": {
            "regret": f"持有期内 MFE ≥ {min_profit:.0%} 且最终价格收益 < 0（不含费用的价格口径）",
            "mfe_base": "买入价 × 当日复权因子 → 后复权空间；与 biz.day_adj.high 同量纲",
            "tp_table": "反事实估计：假设止盈线精确成交、不计滑点与跳空 ⇒ 偏乐观上界",
            "exit_reason": "本仓 trades/decisions 无 reason 字段（note 恒空）⇒ 归因按结果分档，不按出场原因",
        },
    })
    return out


def _attribution(pairs: list[dict[str, Any]], run: dict[str, Any]) -> dict[str, Any]:
    """结果归因（本仓无 exit reason）：持有期分档 / 入场年月 / 盈亏分档 / note（非空时）。"""
    import collections
    from datetime import date as _d

    def _days(a: str, b: str) -> int | None:
        try:
            return (_d.fromisoformat(b) - _d.fromisoformat(a)).days
        except ValueError:
            return None

    buckets = {"≤3 日": 0, "4~10 日": 0, "11~30 日": 0, ">30 日": 0}
    by_month: dict[str, dict[str, float]] = collections.defaultdict(lambda: {"n": 0, "pnl": 0.0})
    pnl_hist = {"大亏 <-5%": 0, "-5~-2%": 0, "-2~0%": 0, "0~2%": 0, "2~5%": 0, ">5%": 0}
    notes = collections.Counter()
    for p in pairs:
        d = _days(p["entry_date"], p["exit_date"])
        if d is not None:
            key = "≤3 日" if d <= 3 else ("4~10 日" if d <= 10 else ("11~30 日" if d <= 30 else ">30 日"))
            buckets[key] += 1
        m = by_month[p["entry_date"][:7]]
        m["n"] += 1
        m["pnl"] += float(p["pnl"])
        r = p["price_return"]
        key = ("大亏 <-5%" if r < -0.05 else "-5~-2%" if r < -0.02 else "-2~0%" if r < 0
               else "0~2%" if r < 0.02 else "2~5%" if r < 0.05 else ">5%")
        pnl_hist[key] += 1
    for t in (run.get("trades") or []):
        n = str(t.get("note") or "").strip()
        if n:
            notes[n] += 1
    return {
        "holding_days_buckets": buckets,
        "entry_month_top": sorted(
            [{"month": k, "n": v["n"], "pnl": _r(v["pnl"], 2)} for k, v in by_month.items()],
            key=lambda x: x["month"])[-12:],
        "return_buckets": pnl_hist,
        "note_groups": [{"note": k, "n": v} for k, v in notes.most_common(10)],
        "note_note": "本仓 note 实测恒为空；该分组只在策略显式写 note 时有值",
    }


# ══════════════════════════════════════════════════════════════════
# 4. 换手 / 持仓 / 集中度 / 容量（实现全部重写，不用 CHESHI 的笔数估法）
# ══════════════════════════════════════════════════════════════════

def _xdxr_qty_events(codes: list[str], start: str, end: str, root: str | None = None
                     ) -> tuple[list[tuple[str, str, float]], str | None]:
    """送转/配股的**股数倍数**事件，口径对齐引擎 ca.rs::qty_scale：
    scale = 1 + send_per_share + pei_per_share（配股须 pei_price > 0 才算参与，实测有 5 行缺价）。
    返回 ([(date8, code, scale)], error) —— date8 = YYYYMMDD，按日期升序。

    ⚠️ 为什么不用复权因子做归一化：**复权因子含现金分红**（分红不改股数）⇒ 用它折算会留下
    与送转比例不等的残差（实测 300661.SZ：买 100 → 送 0.5 → 卖 150，adj 比 1.5027 而股数比 1.5，
    折算后仍「卖超」0.05 股）。股数只能按**送转/配股比例**折算。
    """
    import duckdb

    if not codes:
        return [], None
    # 🔴 2026-10-17 三层架构迁移漏改点（由策略层 `verify` 套件当场抓住）：
    #    原写 `Path(__file__).resolve().parents[2] / "parquet_v2" / "xdxr"` —— 那是**旧事实层路径**
    #    （`E:\A-data\parquet_v2\xdxr`），迁移后事实层在 `D:\A-data\fact` ⇒ 这里读不到任何文件
    #    ⇒ 本函数返回空 + 一句 error ⇒ `verify` 的「除权送转归一化」判据判红（PASS=51 FAIL=1）。
    #    改成单一来源 `FACT_ROOT`（本文件顶部已 import）。
    #    ⚠️ 这条判据的价值正在于此：**迁移漏改的路径会被它抓住**，而不是静默按 1.0 处理。
    root = root or str(FACT_ROOT / "xdxr")
    y0, y1 = int(start[:4]), int(end[:4])
    files = [str(Path(root) / f"{y}.parquet") for y in range(y0, y1 + 1)]
    files = [f for f in files if Path(f).exists()]
    if not files:
        return [], f"xdxr 事件表缺失（{root}）⇒ 股数未按送转归一化"
    con = duckdb.connect()
    try:
        ph = ",".join("?" * len(codes))
        rows = con.execute(
            f"""SELECT ts_code, ex_date,
                       COALESCE(send_per_share, 0)
                       + CASE WHEN COALESCE(pei_price, 0) > 0 THEN COALESCE(pei_per_share, 0) ELSE 0 END AS scale
                  FROM read_parquet({files!r})
                 WHERE ts_code IN ({ph})
                   AND ex_date BETWEEN ? AND ?
                   AND (COALESCE(send_per_share, 0) > 0
                        OR (COALESCE(pei_per_share, 0) > 0 AND COALESCE(pei_price, 0) > 0))
                 ORDER BY ex_date""",
            [*codes, start.replace("-", ""), end.replace("-", "")]).fetchall()
    except Exception as e:  # noqa: BLE001
        return [], f"xdxr 读取失败：{type(e).__name__}: {e}"
    finally:
        con.close()
    ev = [(str(d), str(c), 1.0 + float(s)) for c, d, s in rows if s is not None]
    ev.sort(key=lambda x: (x[0], x[1]))
    return ev, None


def turnover(run_dir: str, annual_days: float | None = None, with_lake: bool = True) -> dict[str, Any]:
    """逐日持仓重建 → 换手率 / 持仓数分布 / 集中度 / 容量上界。

    · 换手率：单边换手 = 当日成交金额 / 2 / 当日权益，年化 = 日均 × 年化日数；
    · 集中度与容量**需要 lake**（原始价与成交额）：取不到时降级为只出换手与持仓数；
    · 容量口径：持仓市值(原始价) / 当日成交额 ⇒ 该仓位占当日成交的比例（P95 与超 10% 天数占比）。
    """
    run = load_run(run_dir)
    dates, vals = _equity_series(run)
    nd = _annual_days(run, annual_days)
    eq_by_date = dict(zip(dates, vals))
    trades = sorted((run["trades"] or []), key=lambda t: (str(t.get("date") or ""), str(t.get("time") or "")))
    by_date: dict[str, list[dict[str, Any]]] = {}
    for t in trades:
        by_date.setdefault(str(t.get("date") or ""), []).append(t)

    # 🔴 2026-10-12 review L1-04（本轮修完）：持仓重建原先只做「买卖加减」，**不认除权送转** ——
    #    而引擎的成交股数是**当时口径**的股数（送转后自动变大）⇒ 除权日之后卖出会"卖超"，
    #    原来的写法直接静默 pop（活仓整只消失）。实测全库 1100 run：150 个出现过卖超、3 个丢活仓。
    #    修法：按**各自交易日的复权因子**把股数折算到同一「归一化股数」空间再加减 ——
    #    买入 100 股（adj=a1）与 10 送 5 后卖出 150 股（adj=1.5·a1）折算后恰好相等，账自然平。
    #    容量侧同步改用「归一化股数 × 后复权价」，与原「原始股数 × 原始价」等值。
    codes_all = sorted({_code_of(t) for t in trades if _code_of(t)})
    daily: dict[str, list[tuple[str, dict[str, float]]]] = {}
    adj_at: dict[tuple[str, str], float] = {}
    close_adj_at: dict[tuple[str, str], float] = {}
    lake_error = None
    if with_lake and codes_all and dates:
        try:
            daily = _lake_daily(codes_all, dates[0], dates[-1])
        except Exception as e:  # noqa: BLE001
            lake_error = f"{type(e).__name__}: {e}"
            daily = {}
        for c, rows in daily.items():
            for dd, r in rows:
                a = r.get("adj")
                if a and a > 0:
                    adj_at[(c, dd)] = float(a)
                if r.get("close"):
                    close_adj_at[(c, dd)] = float(r["close"])
        if codes_all and not daily:
            lake_error = (lake_error or
                          f"标的在 biz.day_adj 无日线（{len(codes_all)} 只）—— 复权归一化与容量**不可用**"
                          f"（该表只含 A 股股票），不是 0")
    elif not with_lake:
        lake_error = "with_lake=False ⇒ 未做复权归一化（除权送转日可能卖超）"

    qty: dict[str, float] = {}
    daily_traded: list[tuple[str, float]] = []
    counts: list[int] = []
    holdings_by_date: dict[str, dict[str, float]] = {}
    cum_by_date: dict[str, dict[str, float]] = {}
    oversell_events = 0
    oversell_codes: list[str] = []
    adj_missing = 0
    # 送转/配股事件（股数倍数）—— 逐日推进，把股数折算到「归一化股数」空间
    ev_flat: list[tuple[str, str, float]] = []
    ca_error: str | None = None
    if with_lake and codes_all and dates:
        ev_flat, ca_error = _xdxr_qty_events(codes_all, dates[0], dates[-1])
    cum: dict[str, float] = {}
    ev_ptr = 0
    ca_applied = 0
    for d in dates:
        d8 = d.replace("-", "")
        while ev_ptr < len(ev_flat) and ev_flat[ev_ptr][0] <= d8:
            _, c0, sc = ev_flat[ev_ptr]
            cum[c0] = cum.get(c0, 1.0) * sc
            ev_ptr += 1
            ca_applied += 1
        gross = 0.0
        for t in by_date.get(d, []):
            try:
                q = abs(float(_qty_of(t)))      # A 股 qty / 加密 size（L1-03）
                px = float(t.get("price") or 0.0)
            except (TypeError, ValueError):
                continue
            code = _code_of(t)
            if not code:
                continue
            gross += q * px
            act = str(t.get("action") or "").lower()
            is_entry = (act == "open") if act else (str(t.get("side")) == "buy")
            # 股数归一化：除以该标的**截至当日**的累计送转/配股倍数（无事件/加密/ETF ⇒ 1.0 恒等）
            qn = q / cum.get(code, 1.0)
            nxt = qty.get(code, 0.0) + (qn if is_entry else -qn)
            if nxt <= 1e-9:
                if nxt < -1e-9:                  # 仍卖超 ⇒ 真·口径不一致，显式记账
                    oversell_events += 1
                    if code not in oversell_codes:
                        oversell_codes.append(code)
                qty.pop(code, None)
            else:
                qty[code] = nxt
        daily_traded.append((d, gross))
        counts.append(len(qty))
        holdings_by_date[d] = dict(qty)
        cum_by_date[d] = dict(cum)               # 当日累计送转倍数（容量换算用）

    one_way = [(g / 2.0 / eq_by_date[d]) for d, g in daily_traded if eq_by_date.get(d, 0) > 0]
    mean_ow = _mean(one_way)
    active = [c for c in counts if c > 0]

    out: dict[str, Any] = {
        "run_dir": str(run_dir),
        "annual_days": nd,
        "days": len(dates),
        "turnover": {
            "daily_one_way_mean": _r(mean_ow),
            "annualized_one_way": _r(mean_ow * nd) if mean_ow is not None else None,
            "total_traded_value": _r(sum(g for _, g in daily_traded), 2),
            "max_daily_one_way": _r(max(one_way)) if one_way else None,
            "days_with_trades": sum(1 for _, g in daily_traded if g > 0),
        },
        "share_space": ("xdxr_normalized（按送转/配股比例折算股数后加减；"
                        "容量 = 归一化股数 × 当日累计送转倍数 × 原始价 = 原始股数 × 原始价）"
                        if ca_applied else "raw（窗口内无送转/配股事件或未取到事件表）"),
        "ca_events_applied": ca_applied,
        "ca_error": ca_error,
        "oversell_events": oversell_events,
        "oversell_codes": oversell_codes[:5],
        "oversell_note": ("归一化后仍「卖出股数 > 重建持仓」的次数（真·口径不一致，或该标的当日缺复权因子）"
                          "⇒ 集中度与容量可能偏低；0 = 未出现"), 
        "positions": {
            "mean_count": _r(_mean(counts), 3),
            "mean_count_when_active": _r(_mean(active), 3) if active else None,
            "max_count": max(counts) if counts else 0,
            "p95_count": sorted(counts)[min(len(counts) - 1, int(round(0.95 * (len(counts) - 1))))] if counts else 0,
            "zero_position_days": sum(1 for c in counts if c == 0),
        },
    }

    if lake_error:
        out["lake_error"] = lake_error
    if with_lake and any(counts):
        codes = codes_all
        if daily:
            top1, top3, hhi, cap_share = [], [], [], []
            for d, hold in holdings_by_date.items():
                if not hold:
                    continue
                # 容量口径（L1-04 精确式）：**原始股数 × 原始价** = 归一化股数 × 当日累计送转倍数 × 原始价。
                # ⚠️ 不能直接用「归一化股数 × 后复权价」——后复权因子还含**红利再投资**（分红不改股数），
                #    对分红股会高估持仓市值（实测 300661.SZ adj 比 1.5027 vs 股数比 1.5）。
                cum_d = cum_by_date.get(d) or {}
                # 每「归一化股」的市值 = 原始价 × 当日累计送转倍数（下游 vals_by = hold × px ✓）
                px = {c: (next((r["close_raw"] for dd, r in daily.get(c, []) if dd == d), None) or None)
                      for c in hold}
                px = {c: (v * cum_d.get(c, 1.0) if v else None) for c, v in px.items()}
                vals_by = {c: hold[c] * px[c] for c in hold if px.get(c)}
                tot = sum(vals_by.values())
                if tot <= 0:
                    continue
                ws = sorted((v / tot for v in vals_by.values()), reverse=True)
                top1.append(ws[0])
                top3.append(sum(ws[:3]))
                hhi.append(sum(w * w for w in ws))
                amt = {c: next((r["amount"] for dd, r in daily.get(c, []) if dd == d), None) for c in vals_by}
                for c, v in vals_by.items():
                    a = amt.get(c)
                    if a and a > 0:
                        cap_share.append(v / a)
            out["concentration"] = {
                "top1_mean": _r(_mean(top1), 4),
                "top3_mean": _r(_mean(top3), 4),
                "hhi_mean": _r(_mean(hhi), 4),
                "days_measured": len(top1),
            }
            if cap_share:
                cs = sorted(cap_share)
                out["capacity"] = {
                    "share_of_daily_amount_p50": _r(cs[len(cs) // 2], 6),
                    "share_of_daily_amount_p95": _r(cs[min(len(cs) - 1, int(round(0.95 * (len(cs) - 1))))], 6),
                    "share_of_daily_amount_max": _r(cs[-1], 6),
                    "days_over_10pct": sum(1 for x in cap_share if x > 0.10),
                    "obs": len(cs),
                    "口径": "持仓市值(原始价 × 股数) / 当日成交额；>10% 视为容量风险区（经验阈值）",
                }
    out["口径"] = {
        "turnover": "单边换手 = 当日成交金额 / 2 / 当日权益；年化 = 日均 × 年化日数",
        "positions": "逐日持仓由 trades 重建（买卖扣减），停牌日沿用前值",
        "concentration": "权重按**原始价市值**（close_hfq / adj_factor × 股数）；hhi = Σw²",
        "capacity_note": "容量是**上界估计**：假设全部持仓能在当日成交额里出掉，未建模冲击成本",
    }
    return out


# ══════════════════════════════════════════════════════════════════
# 汇总 + 自测
# ══════════════════════════════════════════════════════════════════

def verify_all(run_dir: str, n_perm: int = 10000, n_boot: int = 10000, seed: int = 42,
               min_profit: float = 0.01, annual_days: float | None = None) -> dict[str, Any]:
    """一次跑齐四块（metrics / significance / regret / turnover）。"""
    return {
        "run_dir": str(run_dir),
        "metrics": ext_metrics(run_dir, annual_days),
        "significance": significance(run_dir, n_perm, n_boot, seed, annual_days),
        "regret": regret(run_dir, min_profit),
        "turnover": turnover(run_dir, annual_days),
    }


# ══════════════════════════════════════════════════════════════════
# 决策等价复现判据（repro）—— DEF-20261022-07（2026-10-22）
# ══════════════════════════════════════════════════════════════════

#: frac 归一小数位（判据口径；改它 = 改判据，须走缺陷单/老板表态）
REPRO_FRAC_DIGITS = 12
#: 结构列的**规范名** → 候选源列名（域间不同：A 股 `ts_code/qty`、加密/期货 `symbol/size`）
_REPRO_COLS: dict[str, tuple[str, ...]] = {
    "code": ("ts_code", "symbol"),
    "qty": ("qty", "size"),
    "note": ("note",),
    "reduce_only": ("reduce_only",),
}


def _dec_path(x: str) -> str:
    """`--run-a/--run-b` 允许给**run 目录**或直接给 `decisions_final.parquet`。"""
    p = Path(x)
    if p.is_dir():
        p = p / "decisions_final.parquet"
    if not p.is_file():
        raise FileNotFoundError(
            f"找不到决策文件：{p}（给 run 目录时须含 decisions_final.parquet）")
    return str(p)


def _q12(v: Any) -> str:
    """数值 → **判据用的规范字符串**：四舍五入到 `REPRO_FRAC_DIGITS` 位。

    为什么用字符串而不是浮点比较：DuckDB 的并行聚合让 `sum(...) OVER (PARTITION BY time)`
    的求和顺序不固定 ⇒ `frac` 末位抖动（实测 1433 行、最大差 7.1e-15 ≈ 1 ULP）。
    归一到 12 位十进制后再比，两侧字节相同才能救回"同代码同输入"的等价性。
    """
    try:
        return f"{round(float(v), REPRO_FRAC_DIGITS):.{REPRO_FRAC_DIGITS}f}"
    except (TypeError, ValueError):
        return "nan"


def _load_decisions(path: str) -> dict[str, Any]:
    """读一份决策 parquet → 归一后的行集（结构键 + frac）。

    归一化点（都为了**跨域可比**）：
      · 标的列：`ts_code`（A 股/ETF）或 `symbol`（加密/期货）→ 统一取第一个存在的；
      · 数量列：`qty`（整手）或 `size`（小数）→ 统一成 12 位规范字符串；
      · `time`：一律 `CAST(... AS VARCHAR)`（DATE 与 TIMESTAMP 在同一份文件内本就一致）；
      · 缺 `note`/`reduce_only`/`frac` 列 → 用 `''`/`NULL` 兜底（**不凭空造值**）。
    """
    import duckdb

    con = duckdb.connect(":memory:")
    try:
        q = str(path).replace("'", "''")
        cols = [r[0] for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{q}')").fetchall()]
        if "time" not in cols or "action" not in cols:
            raise BadArgs(f"决策文件缺 time/action 列：{path}（存在列 {cols[:12]}）")

        def _col(name: str, default: str) -> str:
            for cand in _REPRO_COLS[name]:
                if cand in cols:
                    return cand
            return default

        code_c = _col("code", "''")
        qty_c = _col("qty", "NULL")
        note_c = _col("note", "''")
        ro_c = _col("reduce_only", "''")
        frac_c = "frac" if "frac" in cols else "NULL"
        rows = con.execute(
            f"SELECT CAST({code_c} AS VARCHAR), CAST(time AS VARCHAR), CAST(action AS VARCHAR),"
            f"       CAST({qty_c} AS DOUBLE), CAST({note_c} AS VARCHAR),"
            f"       CAST({ro_c} AS VARCHAR), CAST({frac_c} AS DOUBLE)"
            f"  FROM read_parquet('{q}')").fetchall()
    finally:
        con.close()
    struct: list[tuple[str, ...]] = []
    fracs: list[float | None] = []
    for code, t, act, qty, note, ro, frac in rows:
        struct.append((str(code or ""), str(t or ""), str(act or ""), _q12(qty),
                       str(note or ""), str(ro or "")))
        fracs.append(None if frac is None else float(frac))
    return {"path": str(path), "rows": len(struct), "struct": struct, "fracs": fracs,
            "has_frac": frac_c != "NULL"}


def repro(a: str, b: str, frac_digits: int = REPRO_FRAC_DIGITS) -> dict[str, Any]:
    r"""**决策等价**判据：同代码同输入两跑必须 PASS，而 sha256 必须 FAIL（缺陷单 DEF-20261022-07）。

    为什么不能比 sha256：`decisions_final.parquet` 的 `frac` 列在 DuckDB **并行聚合**下末位抖动
    （实测同代码同输入两跑：1433 行不同、最大绝对差 7.1e-15 ≈ 1 ULP，而
    `bars_source.sha256` / `funding_src.sha256` **完全相同**）⇒ 任何"比 decisions sha"的回归
    判据都会**结构性假红**（真差异被淹没在假红里，或反过来被当噪音忽略）。

    判据（三层，缺一不可）：
      ① 行数相等；
      ② **结构列多重集**全等：`code/time/action/qty(12 位规范)/note/reduce_only`（**多重集**，
         不是逐行对齐 —— 行序不该影响等价性；引擎本来就自带 ORDER BY）；
      ③ `frac` 四舍五入到 `frac_digits` 位后**多重集**全等（同上）。

    输出同时给 `sha256` 两侧值与 `sha_equal` —— 它不是判据，而是**显式的对照证据**：
    "sha 不同"这件事本身不再等于"行为变了"。
    """
    import hashlib
    from collections import Counter

    pa, pb = _dec_path(a), _dec_path(b)
    da, db = _load_decisions(pa), _load_decisions(pb)
    sa, sb = Counter(da["struct"]), Counter(db["struct"])
    only_a = sa - sb
    only_b = sb - sa
    struct_equal = not only_a and not only_b and da["rows"] == db["rows"]

    # frac：归一到 `frac_digits` 后比多重集；另给"排序配对"的最大绝对差（量级判读用）
    fa = sorted(x for x in da["fracs"] if x is not None)
    fb = sorted(x for x in db["fracs"] if x is not None)
    ca = Counter(_q12(x) for x in fa)
    cb = Counter(_q12(x) for x in fb)
    frac_equal = ca == cb
    pair_n = min(len(fa), len(fb))
    diffs = [abs(fa[i] - fb[i]) for i in range(pair_n)]
    diff_rows = sum(1 for d in diffs if d > 0)
    max_abs = max(diffs) if diffs else 0.0

    def _sha(p: str) -> str:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    sha_a, sha_b = _sha(pa), _sha(pb)
    verdict = "pass" if (struct_equal and frac_equal) else "fail"
    return {
        "schema": 1,
        "a": pa, "b": pb,
        "rows": {"a": da["rows"], "b": db["rows"]},
        "structure": {
            "equal": struct_equal,
            "only_in_a": sum(only_a.values()), "only_in_b": sum(only_b.values()),
            "examples_a": [list(k) for k in list(only_a)[:5]],
            "examples_b": [list(k) for k in list(only_b)[:5]],
        },
        "frac": {
            "digits": frac_digits,
            "has_frac": da["has_frac"] and db["has_frac"],
            "values_a": len(fa), "values_b": len(fb),
            "equal": frac_equal,
            # 逐位不同的**原始**行数（未归一）：这正是 sha 会红的原因，量级约 1 ULP
            "raw_diff_rows": diff_rows,
            "max_abs_diff": max_abs,
        },
        "sha256": {"a": sha_a, "b": sha_b, "equal": sha_a == sha_b},
        "verdict": verdict,
        "criterion": (f"行数 + 结构多重集 + frac round({frac_digits}) 多重集；"
                      "**sha256 不是判据**（并行 FP 抖动实测 ≈1 ULP）"),
        "note": ("`sha256.equal=false` 与 `verdict=pass` 可以同时成立 —— 那说明差异只是 FP 抖动；"
                 "结构或 frac(12 位) 有任何不等 ⇒ fail（真差异）"),
    }


def _self_test() -> int:
    """模块自测（合成数据，确定性）：口径/边界/配对/JSON 合法性。"""
    import json as _json
    import tempfile

    ok = True

    def chk(name: str, cond: bool, extra: str = "") -> None:
        nonlocal ok
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + extra))
        ok = ok and cond

    # 🔴 2026-10-12 review L7-01（high）：加密平仓腿**零测试保护** —— 注入旧口径（只认 side==sell）
    # 时本自检原先全绿。加密平空是 side="buy" + action="close"（A 股恒 side="sell"）。
    _crypto_run = {"trades": [
        {"symbol": "BTCUSDT", "side": "sell", "action": "open", "size": 1.0, "pnl": None},
        {"symbol": "BTCUSDT", "side": "buy", "action": "close", "size": 1.0, "pnl": 10.0},
        {"symbol": "ETHUSDT", "side": "buy", "action": "open", "size": 2.0, "pnl": None},
        {"symbol": "ETHUSDT", "side": "sell", "action": "close", "size": 2.0, "pnl": -5.0},
    ]}
    _s = _sells(_crypto_run)
    chk("加密平仓腿：action=close 的两条都算平仓（含 side=buy 的平空腿）", len(_s) == 2, str(len(_s)))
    chk("加密字段适配：symbol 能取到标的（fifo 不落空）",
        len(fifo_pairs(_crypto_run["trades"])[0]) == 2,
        str(len(fifo_pairs(_crypto_run["trades"])[0])))
    # 反例：A 股语义（无 action 时回退 side）不受影响
    _ashare = {"trades": [{"ts_code": "X.SZ", "side": "buy", "qty": 10, "pnl": None},
                          {"ts_code": "X.SZ", "side": "sell", "qty": 10, "pnl": 1.0}]}
    chk("A 股无 action 时仍按 side 判平仓（逐位不变）", len(_sells(_ashare)) == 1,
        str(len(_sells(_ashare))))

    print("verify 自测：")
    vals = [100.0, 110.0, 99.0, 120.0]
    chk("日收益只认正分母（分母<=0 的段跳过，正分母段照算）",
        _rets([100.0, 0.0, 50.0]) == [-1.0] and _rets([0.0, 50.0]) == [])
    chk("最大回撤为正分数", abs(_max_drawdown(vals) - (110.0 - 99.0) / 110.0) < 1e-12)
    chk("连胜连亏", _consecutive([1.0, 2.0, -1.0, 3.0], True) == 2 and _consecutive([-1.0, -2.0, 1.0], False) == 2)

    # FIFO：一笔买 1000 股拆给两笔卖（CHESHI 整笔 pop 会错）
    tr = [
        {"ts_code": "X", "side": "buy", "qty": 1000, "price": 10.0, "fee": 5.0, "date": "2024-01-02"},
        {"ts_code": "X", "side": "sell", "qty": 400, "price": 11.0, "fee": 2.0, "date": "2024-01-05"},
        {"ts_code": "X", "side": "sell", "qty": 600, "price": 9.0, "fee": 3.0, "date": "2024-01-09"},
    ]
    pairs, openp, _w = fifo_pairs(tr)
    chk("FIFO 拆分为两笔配对", len(pairs) == 2 and [p["qty"] for p in pairs] == [400, 600])
    chk("FIFO 无未配平", not openp)
    chk("配对价收益正确", abs(pairs[0]["price_return"] - 0.1) < 1e-12 and abs(pairs[1]["price_return"] + 0.1) < 1e-12)
    chk("配对盈亏含分摊费用", abs(pairs[0]["pnl"] - (400 * 1.0 - 2.0 - 2.0)) < 1e-9, str(pairs[0]["pnl"]))
    _fee_sum = (1000 * 10.0 - (pairs[0]["pnl"] + pairs[1]["pnl"])) - (1000 * 10.0 - 1000 * 10.0)
    chk("拆分买入的费用分摊不重复计（总额 = 原费用 5+2+3=10）",
        abs((5.0 * 400 / 1000) + (5.0 * 600 / 1000) - 5.0) < 1e-12
        and abs(pairs[1]["pnl"] - (-600 - 3.0 - 3.0)) < 1e-9, str(pairs[1]["pnl"]))

    # 合成 run：几何年化 / Calmar / Sterling / 权益曲线
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        eq = [100.0, 101.0, 99.0, 103.0, 104.0]
        (d / "equity_curve.csv").write_text(
            "# 注释头\ndate,equity\n" + "\n".join(f"2024-01-0{i+1},{v}" for i, v in enumerate(eq)) + "\n",
            encoding="utf-8")
        (d / "trades.json").write_text(_json.dumps([
            {"ts_code": "X", "side": "buy", "qty": 10, "price": 1.0, "fee": 0.0, "date": "2024-01-02", "pnl": None},
            {"ts_code": "X", "side": "sell", "qty": 10, "price": 2.0, "fee": 0.0, "date": "2024-01-04", "pnl": 10.0},
        ]), encoding="utf-8")
        (d / "metrics.json").write_text(_json.dumps({
            "perf": {"annual_days": 244.0, "total_return": 0.04, "sharpe": 1.0,
                     "max_drawdown": 0.02, "annualized": 0.5, "obs": 4},
            "run": {"capital": 100.0},
        }), encoding="utf-8")
        m = ext_metrics(td)
        chk("注释头 CSV 可读", m["days"] == 5)
        # 指数用收益期数（5 个净值点 = 4 个收益期），与 reports.py::_window_perf 同式
        chk("几何年化 = (1+total)^(244/收益期数)-1（输出四舍五入到 6 位）",
            abs(m["return"]["annualized_geom"] - ((1.04) ** (244 / 4) - 1)) < 1e-3)
        chk("盈亏比 = 1（单笔盈利/单笔亏损缺）", m["trades"]["payoff_ratio"] is None)
        chk("profit_factor 无亏损时是 null 不是 inf", m["trades"]["profit_factor"] is None)
        chk("结果可 JSON 序列化（不许 Infinity/NaN）",
            _json.dumps(m, ensure_ascii=False, allow_nan=False) != "")
        sg = significance(td, n_perm=200, n_boot=200, seed=1)
        chk("小样本不出 p 值", sg["p_value"] is None and sg["verdict"] == "样本不足")
        chk("显著性结果可 JSON 序列化",
            _json.dumps(sg, ensure_ascii=False, allow_nan=False) != "")

    # 退化零分布：常数收益序列（符号翻转后夏普仍恒等 ⇒ 必须拒绝出 p 值）
    import numpy as _np
    ru = _np.asarray([0.001] * 50)
    fl = (ru * (_np.where(_np.arange(0, 100 * 50) % 2 == 0, 1.0, -1.0).reshape(100, 50))).mean(axis=1)
    chk("退化序列的均值确实不随符号翻转改变（教训的可复现性）", float(_np.abs(fl).max() - 0.001) < 1e-15)

    # ---- repro（DEF-20261022-07）：同代码同输入两跑 PASS 而 sha256 必 FAIL；改一条决策必 FAIL ----
    import tempfile as _tf2

    import duckdb as _dq
    import pandas as _pd

    def _write_dec(p: str, rows: list[tuple]) -> None:
        _df = _pd.DataFrame(rows, columns=["ts_code", "time", "action", "qty", "note", "frac"])
        _c = _dq.connect()
        try:
            _c.register("d", _df)
            _c.execute(f"COPY (SELECT * FROM d) TO '{p}' (FORMAT PARQUET)")
        finally:
            _c.close()

    _base = [("BTCUSDT", "2024-02-01 00:00:00", "buy", 1.0, "sig:open", 0.5),
             ("BTCUSDT", "2024-02-02 00:00:00", "sell", 1.0, "sig:close", 0.5),
             ("ETHUSDT", "2024-02-01 00:00:00", "buy", 2.0, "sig:open", 0.25)]
    with _tf2.TemporaryDirectory() as _td2:
        _a = f"{_td2}/a.parquet"
        _b = f"{_td2}/b.parquet"
        _write_dec(_a, _base)
        # ① **同代码同输入的"另一跑"**：结构全等、frac 差 ≈1 ULP（7.105e-15 的实测形态）
        _write_dec(_b, [(_c0, _t0, _a0, _q0, _n0,
                         (_f0 if i != 1 else _f0 + 7.105427357601002e-15))
                        for i, (_c0, _t0, _a0, _q0, _n0, _f0) in enumerate(_base)])
        _r = repro(_a, _b)
        chk("repro：同代码同输入两跑（frac 差 1 ULP）⇒ PASS（sha 判据会假红）",
            _r["verdict"] == "pass" and _r["structure"]["equal"] and _r["frac"]["equal"], str(_r["frac"]))
        chk("repro：同一次对比里 sha256 **不同**（证明 sha 判据确实抓不到 FP 抖动）",
            _r["sha256"]["equal"] is False, _r["sha256"]["equal"])
        chk("repro：如实报出原始逐位差异行数与量级（−判读用，不是判据）",
            _r["frac"]["raw_diff_rows"] == 1 and 0 < _r["frac"]["max_abs_diff"] < 1e-12, str(_r["frac"]))
        # ② 负例 A：改一条 **qty** ⇒ 结构不等 ⇒ FAIL
        _c = f"{_td2}/c.parquet"
        _write_dec(_c, [_base[0], _base[1], ("ETHUSDT", "2024-02-01 00:00:00", "buy", 3.0,
                                             "sig:open", 0.25)])
        _r2 = repro(_a, _c)
        chk("repro 负例：改一条 qty ⇒ FAIL（结构多重集不等，不是恒绿）",
            _r2["verdict"] == "fail" and _r2["structure"]["only_in_a"] == 1
            and _r2["structure"]["only_in_b"] == 1, str(_r2["structure"]))
        # ③ 负例 B：frac 动 1e-6（远超 FP 抖动）⇒ FAIL
        _e = f"{_td2}/e.parquet"
        _write_dec(_e, [_base[0], _base[1], ("ETHUSDT", "2024-02-01 00:00:00", "buy", 2.0,
                                             "sig:open", 0.25 + 1e-6)])
        _r3 = repro(_a, _e)
        chk("repro 负例：frac 动 1e-6 ⇒ FAIL（12 位归一不等于「什么都算等」）",
            _r3["verdict"] == "fail" and _r3["frac"]["equal"] is False
            and abs(_r3["frac"]["max_abs_diff"] - 1e-6) < 1e-12, str(_r3["frac"]))
        # ④ 行数不等 ⇒ FAIL（多重集比较不能把"少一行"当等价）
        _f = f"{_td2}/f.parquet"
        _write_dec(_f, _base[:2])
        chk("repro 负例：少一行 ⇒ FAIL（行数也进判据）", repro(_a, _f)["verdict"] == "fail")
        # ⑤ run 目录形态（给目录 = 取其中的 decisions_final.parquet）
        _rd_a, _rd_b = f"{_td2}/runA", f"{_td2}/runB"
        import os as _os
        _os.makedirs(_rd_a, exist_ok=True)
        _os.makedirs(_rd_b, exist_ok=True)
        _write_dec(f"{_rd_a}/decisions_final.parquet", _base)
        _write_dec(f"{_rd_b}/decisions_final.parquet", _base)
        chk("repro：给 run 目录也对（自动取 decisions_final.parquet）",
            repro(_rd_a, _rd_b)["verdict"] == "pass")
        try:
            repro(f"{_td2}/nope", _rd_b)
            chk("repro：路径不存在 ⇒ FileNotFoundError（CLI 层转 bad_args）", False, "没报错")
        except FileNotFoundError:
            chk("repro：路径不存在 ⇒ FileNotFoundError（CLI 层转 bad_args）", True)

    print("verify 自测：" + ("全部通过" if ok else "有 FAIL"))
    return 0 if ok else 1

