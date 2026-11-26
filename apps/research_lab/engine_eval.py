# -*- coding: utf-8 -*-
r"""研究工场 · **引擎侧评价**：目标组合由研究层产出，**执行交给真引擎**（2026-11-26）。

## 为什么要有它（老板 2026-11-26 令：「研究层面就直接接近引擎」）

2026-11-25/26 查清的一件事：研究层（`eval_core.simulate_strategy`）与引擎的读数差异
**不是一个 bug，而是两条流水线**：

| 差在哪 | 研究层 | 引擎 |
|:--|:--|:--|
| 可用集 | 面板**删过行**（逐日宇宙过滤）⇒ 掉队的币自动隐身 | 有 bar 的全部标的 |
| 执行 | 理想化：close→close、无保证金、无强平、再平衡不额外收费 | next-bar 开盘成交、逐仓保证金、强平、拒单、限价单/挂单簿 |
| 读数 | 年化（`net_ann`） | 累计（`eq_final/capital−1`） |

差得最多的是第一行（OOS +72% vs +2%，见 `.agents\docs\研究工场.md` §25）。
治本办法不是再写一个"更像引擎"的 Python 模拟器（那就是第三套口径），而是：
**选股/权重仍由研究层算（它快、可证伪），成交与记账一律交给引擎**（它唯一）。

## 本模块做什么

```
因子分数 ──eval_core(collect_targets=True)──► 每秒目标组合 ──targets_to_decisions──► decisions.parquet
                                                                                    │
                                       bars.parquet（4h，缓存一次）──────────────────┤
                                                                                    ▼
                                                            strategy.exe backtest --bars … --decisions …
                                                                                    │
                                                                          envelope JSON（stdout）
```

产出的读数与研究层**同键可比**（`net_ann` / `mdd` / `sharpe` / `turnover_per_day` / `n_buy` / `n_sell`），
另加引擎独有的事实（`rejects` / `realization` / `liquidations` / `fees`）。

## 限价单（契约 v10，2026-11-25 落地）

引擎已支持 `order_type='LIMIT'` + `limit_px` + `tif`（`crates/sim_core/src/order.rs`）：
· 决策时刻给限价，**下一根 bar 触及**才成交：开盘价已优于限价 ⇒ 吃单（taker，成交价=开盘价）；
  否则挂进簿内等别人穿过来 ⇒ 挂单（maker，成交价=**自己的限价**，不吃滑点）；
· 未触及且 `tif in (GTC, GTX)` ⇒ 存续到后续 bar（`RestingBook`），`IOC/FOK` ⇒ 当根撤单（进 rejects）。
把 `limit_bp>0` 传进来，本模块就把"目标行"改成**限价挂单**（买入挂在 `close×(1−bp/1e4)`、
卖出挂在 `close×(1+bp/1e4)`），于是"追价买 vs 等回踩买"这种真实差异第一次能在研究层量化。

## 口径边界（明确不做）

1. **不含逐日宇宙过滤**：引擎没有这个概念，本模块也不加 —— 这正是我们要的"诚实口径"。
   想复现旧的"面板宇宙"读数，请继续用 `eval_core`（它就是这么算的）。
2. **不重算绩效**：`net_ann` 等由引擎的 `equity_curve` 折算（见 `_ann_from`），不在这里二次实现。
3. **bars 缓存**只按 `freq` 一份：换标的集要显式 `rebuild=True`（避免"以为换了池其实读的是旧缓存"）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
APP = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))
if str(ROOT / "apps") not in sys.path:
    sys.path.insert(0, str(ROOT / "apps"))

import eval_core as EC  # noqa: E402

#: 引擎二进制（可用 `STRATEGY_EXE` 覆盖，与 `apps/strategy/pipeline.py` 同一条环境变量）
STRATEGY_EXE = Path(os.environ.get(
    "STRATEGY_EXE", str(ROOT / "scripts" / "md_tools" / "target" / "release" / "strategy.exe")))

#: bars 缓存（4h，全窗）。按 freq 一份；换标的集要 `rebuild=True`。
BARS_CACHE = ROOT / "工作区" / "研究工场" / "_bars_4h" / "bars.crypto.4h.parquet"

#: 引擎侧评价的临时 run 目录（不落 `报告\回测`，那是正式产物区）
RUN_ROOT = ROOT / "工作区" / "研究工场" / "_engine_eval"

#: 与研究层同一套缺省（两侧必须同口径，否则比较无意义）；真值由调用方/narrow_loop 常量传入，
#: 这里只放"取不到就炸"的兜底，不复制一份会漂移的默认值表。
PANEL_PATH = ROOT / "工作区" / "研究工场" / "_panel_4h_92" / "daily_pv.parquet"


class EngineEvalError(RuntimeError):
    """引擎侧评价失败（bars 装配 / 引擎退出码 / envelope 不是 ok）。"""


# ---------------------------------------------------------------- bars 缓存

class _StratShim:
    """`materialize_bars_crypto` 只读 `config`/`params`，这里给最小鸭子类型。"""

    def __init__(self, codes: list[str], period: tuple[str, str], freq: str):
        self.config = {"crypto_symbols": list(codes), "period": list(period),
                       "freq": freq}
        self.params: dict = {}


def _d8(x) -> str:
    """`2022-01-01` / `20220101` / `2022-01-01 00:00` ⇒ `20220101`（8 位日期，sources 侧口径）。"""
    return str(x).replace("-", "").replace(":", "").replace(" ", "")[:8]


def _period_tag(period: tuple[str, str]) -> str:
    """窗口标签（进文件名）。`("2022-01-01","2024-12-31")` → `20220101-20241231`。"""
    def one(x: str) -> str:
        return str(x).replace("-", "").replace(":", "").replace(" ", "")[:8]
    return f"{one(period[0])}-{one(period[1])}"


def ensure_bars(panel: pd.DataFrame, *, period: tuple[str, str] = ("2019-09-01", "2099-12-31"),
                freq: str = "4h", cache: Path | None = None,
                rebuild: bool = False) -> Path:
    """装配（或复用）引擎 bars parquet。

    标的集 = 面板里出现过的全部标的（**这本身就是"诚实宇宙"**：引擎有什么就用什么）。
    返回 bars parquet 的绝对路径。

    🔴 **缓存必须按窗口命名 + 校验覆盖**（2026-11-26 踩过，是四次静默坑之一）：
    缓存文件若只含 dev 窗口，拿它跑 OOS 会得到 `bars 在 [2025-01-01, 2026-10-31] 内没有任何行`
    （`_trim_bars` 抛错），或者更糟——若窗口部分重叠就会**静默只算一半年份**。
    现在：默认缓存名带窗口标签 `bars.crypto.4h.<start>-<end>.parquet`，且复用前先读时间列
    校验覆盖区间；调用方显式给的 `cache` 覆盖不足 ⇒ 直接 `EngineEvalError`（不偷换文件）。
    """
    out = (Path(cache) if cache is not None
           else BARS_CACHE.with_name(f"{BARS_CACHE.stem}.{_period_tag(period)}{BARS_CACHE.suffix}"))
    lo = pd.Timestamp(period[0])
    hi = pd.Timestamp(period[1]) + pd.Timedelta(days=1)
    if out.is_file() and not rebuild:
        try:
            t = pd.read_parquet(out, columns=["time"])["time"]
            tmin, tmax = pd.Timestamp(t.min()), pd.Timestamp(t.max())
        except Exception as e:  # noqa: BLE001
            raise EngineEvalError(f"bars 缓存读不出时间列：{out}（{type(e).__name__}: {e}）") from e
        if tmin <= lo and tmax + pd.Timedelta(days=1) >= hi:
            return out
        if cache is not None:
            raise EngineEvalError(
                f"bars 缓存不覆盖窗口：{out} 覆盖 {tmin}~{tmax}，"
                f"请求 {period[0]}~{period[1]}（缓存按窗口命名，别拿别的窗口的缓存来跑）")
    from strategy.sources import materialize_bars_crypto  # noqa: PLC0415 — strategy 侧依赖较重

    codes = sorted({str(c) for c in panel.index.get_level_values("instrument").unique()})
    if not codes:
        raise EngineEvalError("面板里没有任何标的：拒绝装配空 bars")
    # 🔴 2026-11-26 修：`sources.materialize_bars_crypto` 只吃 8 位日期（`period.start 须为 8 位日期`），
    # 而本模块对外一直用 ISO（`2022-01-01`）⇒ 不归一就会在**第一次没有显式 bars 缓存**时炸
    # （此前 `_cmp_engine_vs_research.py` 一直手传 `bars=`，把这个坑挡住了）。归一后再传，别改调用方口径。
    per8 = (_d8(period[0]), _d8(period[1]))
    shim = _StratShim(codes, per8, freq)
    bars, meta = materialize_bars_crypto(shim, out.parent, period=per8, freq=freq, codes=codes)
    src = Path(bars)
    if src.resolve() != out.resolve():
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.exists():
            out.unlink()
        src.replace(out)
    if not out.is_file() or out.stat().st_size == 0:
        raise EngineEvalError(f"bars 装配后文件不存在/为空：{out}（meta={meta}）")
    return out


# ---------------------------------------------------------------- 资金费表（真实费率）

FUNDING_CACHE = ROOT / "工作区" / "研究工场" / "_funding" / "funding.crypto.4h.parquet"


def ensure_funding(codes: list[str], *, cache: Path | None = None,
                   rebuild: bool = False, freq: str = "4h") -> Path:
    """把库内**真实资金费**导出成引擎契约的 parquet（`symbol/funding_time/funding_rate/mark_price`）。

    🔴 为什么必须有这一步（2026-11-26 实测）：引擎**不传 `--funding`** 时落回缺省
    `--funding-rate 0.0001`（= 每个标的每 8h 恒定 1bp，年化约 **10.95%**，且**无任何提示**）。
    对"吃资金费"的因子（carry / 结算租金 / 费率拥挤）来说，这等于把策略的收益腿换成常数 ——
    实测 `factor_r10_h1`（RD 骨架 SOTA）研究层 funding 腿 **+58.83%/年**，而缺省口径的引擎
    `funding_paid = −108.7`（约 0.06%/年）⇒ 研究层 +62%/年 vs 引擎 +11%/年，差的 51pp 全在这一条。

    口径与 `strategy.pipeline` 的 `CONFIG["funding"]="live"` 完全一致（同一个
    `materialize_funding_crypto`）：只导 `codes` 里的标的、非法行丢弃计数、
    `mark_price` 缺失用同标的上一条 bar 的 open 兜底。
    """
    out = Path(cache or FUNDING_CACHE)
    if out.is_file() and not rebuild:
        try:
            syms = set(pd.read_parquet(out, columns=["symbol"])["symbol"].astype(str).unique())
        except Exception as e:  # noqa: BLE001
            raise EngineEvalError(f"资金费缓存读不出 symbol 列：{out}（{type(e).__name__}: {e}）") from e
        missing = sorted(set(map(str, codes)) - syms)
        if missing:
            if cache is not None:
                raise EngineEvalError(
                    f"资金费缓存缺 {len(missing)} 个标的（如 {missing[:5]}）：{out}"
                    "（缓存按标的集生成，别拿别的标的集的缓存来跑）")
            rebuild = True
        else:
            return out
    from strategy.sources import materialize_funding_crypto  # noqa: PLC0415 — 与 pipeline 同一实现

    out.parent.mkdir(parents=True, exist_ok=True)
    path, meta = materialize_funding_crypto(out.parent, list(codes), freq=freq)
    src = Path(path)
    if src.resolve() != out.resolve():
        if out.exists():
            out.unlink()
        src.replace(out)
    rows = int((meta or {}).get("rows") or 0)
    if not out.is_file() or out.stat().st_size == 0 or rows <= 0:
        raise EngineEvalError(f"资金费表为空/未落盘：{out}（meta={meta}）—— 没有真实费率就没法评价 carry 类因子")
    return out


# ---------------------------------------------------------------- 目标 → 决策

def targets_to_decisions(targets: list, close: pd.DataFrame, *,
                         limit_bp: float = 0.0, prio: float = 100.0,
                         limit_exits: bool = False,
                         only_changes: bool = True) -> pd.DataFrame:
    """把 `eval_core` 的目标组合流水翻成 **引擎决策表**（`action` + `weight`）。

    目标行（在目标里）：`action = buy/sell`、`weight = |w|`、`reduce_only = false`；
    退出行（上一根在目标里、这一根不在）：`action = sell/buy`（按原方向平）、
    `weight = 0`、`reduce_only = true` —— **引擎只对"当根有决策的标的"动作**，
    所以退出必须显式出行，不能靠"缺席"。

    🔴 `only_changes`（缺省 True，2026-11-26 冒烟后加的）：只在**目标组合发生变化**的 bar 出行。
    原因：研究层是事件驱动 —— 滞回带没换人就不动、也不为权重漂移付钱；而 `target_portfolio`
    模式会把每根 bar 的目标权重都当指令去"贴合"，逐 bar 重申 ⇒ 引擎每根都在做小额补/减仓
    （冒烟实测 2022 一年 3,515 买 / 3,659 卖，而研究层只有 164/159 次换手，费用 5.1%/年）。
    传 False 可以复现"逐 bar 重申"的老行为（用于对照）。

    `limit_bp > 0` ⇒ 目标行改成限价单：买入挂 `close×(1−bp/1e4)`、卖出挂 `close×(1+bp/1e4)`，
    `tif=GTC`（未触及就挂着，见模块 docstring 的撮合口径）。`0` ⇒ 市价单（不加那四列）。
    """
    if limit_bp < 0:
        raise EngineEvalError(f"limit_bp 必须 ≥ 0（正数=挂得更被动），得到 {limit_bp}")
    rows: list[dict] = []
    prev: dict[str, float] = {}
    for bar, pos in targets:
        t = pd.Timestamp(bar)
        cur = {c: float(w) for c, w in pos.items() if float(w) != 0.0}
        same = (set(cur) == set(prev)
                and all(abs(cur[c] - prev[c]) <= 1e-12 for c in cur))
        if only_changes and same:
            continue          # 目标没变 ⇒ 这根 bar 不出决策（与研究层的事件驱动一致）
        for code, w in cur.items():
            row = {"ts_code": code, "time": t, "action": "buy" if w > 0 else "sell",
                   "weight": abs(w), "prio": float(prio), "reduce_only": False}
            if limit_bp > 0.0:
                px = float(close.at[t, code]) if (t in close.index and code in close.columns) else np.nan
                if not np.isfinite(px) or px <= 0:
                    raise EngineEvalError(
                        f"{t} {code} 的收盘价缺失/非法（{px}）：限价单没有参考价，拒绝瞎挂")
                sgn = -1.0 if w > 0 else 1.0   # 买挂低、卖挂高
                row.update({"order_type": "LIMIT",
                            "limit_px": px * (1.0 + sgn * limit_bp / 1e4),
                            "tif": "GTC"})
            rows.append(row)
        for code, w_old in prev.items():
            if code in cur:
                continue
            row = {"ts_code": code, "time": t,
                   "action": "sell" if w_old > 0 else "buy",
                   "weight": 0.0, "prio": float(prio), "reduce_only": True}
            if limit_bp > 0.0 and limit_exits:
                px = float(close.at[t, code]) if (t in close.index and code in close.columns) else np.nan
                if not np.isfinite(px) or px <= 0:
                    raise EngineEvalError(f"{t} {code} 平仓行缺参考价（{px}）")
                sgn = -1.0 if w_old > 0 else 1.0
                row.update({"order_type": "LIMIT", "limit_px": px * (1.0 + sgn * limit_bp / 1e4),
                            "tif": "GTC"})
            rows.append(row)
        prev = cur
    if not rows:
        return pd.DataFrame(columns=["ts_code", "time", "action", "weight", "prio",
                                     "reduce_only"])
    df = pd.DataFrame(rows)
    # 列序固定（引擎按名字读，但固定列序让 sha 稳定、便于排查）
    base = ["ts_code", "time", "action", "weight", "prio", "reduce_only"]
    order = [c for c in ("order_type", "limit_px", "tif") if c in df.columns]
    return df[base + order]


def _trim_bars(bars: Path, out_dir: Path, start: str, end: str) -> Path:
    """把 bars 裁到 [start, end+1 天] 再给引擎 —— **必须裁**。

    原因（2026-11-26 冒烟实测）：引擎跑的是**整份 bars 的时间跨度**，不是决策的时间跨度；
    不裁的话 `perf/equity` 会覆盖 bars 的全部年份（冒烟里 2022 的窗口给出 1,799 个日点、
    一直算到 2026），读数与研究层窗口完全不可比。裁剪后 equity/perf 才覆盖同一窗口。
    """
    df = pd.read_parquet(bars)
    tcol = "time" if "time" in df.columns else "ts"
    t = pd.to_datetime(df[tcol])
    lo = pd.Timestamp(start)
    hi = pd.Timestamp(end) + pd.Timedelta(days=1)
    sub = df[(t >= lo) & (t <= hi)].copy()
    if sub.empty:
        raise EngineEvalError(f"bars 在 [{start}, {end}] 内没有任何行：检查窗口或 bars 缓存")
    p = out_dir / "bars.parquet"
    sub.to_parquet(p, index=False)
    return p


# ---------------------------------------------------------------- 跑引擎

def run_engine(bars: Path, decisions: Path, *, capital: float = 100_000.0,
               leverage: float = 1.0, taker_rate: float = 0.0005,
               slippage: float = 0.0005, rebalance_tol: float = 0.001,
               fill_mode: str = "next_open", no_liquidation: bool = False,
               no_funding: bool = False, funding: Path | str | None = None,
               funding_rate: float | None = None,
               max_positions: int | None = None,
               exe: Path | None = None) -> dict:
    """直接调 `strategy.exe backtest`（不经过 strategy 文件/pipeline），返回 envelope `data`。

    资金费**三选一**（与引擎侧一致，优先级：真实费率表 > 固定费率 > 关闭）：
    `funding=<parquet 路径>` ⇒ `--funding`；`funding_rate=0.0x` ⇒ `--funding-rate`；
    `no_funding=True` ⇒ `--no-funding`。三者互斥，冲突当场报错（不静默挑一个）。

    ⚠️ 低兑现率（1h 一年 0.394 / 限价 0.208）**不是**缺 `--weight-rebalance` 造成的：
    2026-11-26 实测加上该旗标后成交/费用/兑现率逐位不变（`--target-portfolio` 已开时它是 no-op，
    引擎侧 `open_by_weight` 的 `!force_target && !cfg.weight_rebalance && !cfg.target_portfolio`
    那条分支根本走不到）。真因是**保证金与逐笔补仓**：目标增量名义 2,427 万、实际开仓 956 万，
    拒单 1,297 笔 —— 与 DEF-20261023-03 同源，读数要按"目标敞口没兑现"打折看。
    """
    exe_p = Path(exe or STRATEGY_EXE)
    if not exe_p.is_file():
        raise EngineEvalError(f"引擎二进制不存在：{exe_p}（先跑 build.py build --release）")
    n_modes = int(bool(funding)) + int(funding_rate is not None) + int(bool(no_funding))
    if n_modes > 1:
        raise EngineEvalError(
            "资金费三选一冲突：funding / funding_rate / no_funding 只能给一个"
            f"（funding={funding!r} funding_rate={funding_rate!r} no_funding={no_funding!r}）")
    cmd = [str(exe_p), "backtest", "--bars", str(bars), "--decisions", str(decisions),
           "--market", "crypto", "--fill-mode", fill_mode,
           "--capital", str(float(capital)), "--leverage", str(float(leverage)),
           "--taker-rate", str(float(taker_rate)), "--slippage", str(float(slippage)),
           "--target-portfolio", "--rebalance-tol", str(float(rebalance_tol))]
    if max_positions is not None:
        cmd += ["--max-positions", str(int(max_positions))]
    if no_liquidation:
        cmd.append("--no-liquidation")
    if funding:
        cmd += ["--funding", str(funding)]
    elif funding_rate is not None:
        cmd += ["--funding-rate", str(float(funding_rate))]
    elif no_funding:
        cmd.append("--no-funding")
    cmd.append("--json")
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    for ln in (r.stderr or "").splitlines():
        if ln.startswith("WARN:"):
            print(ln, file=sys.stderr)
    if not (r.stdout or "").strip():
        raise EngineEvalError(f"引擎无输出 rc={r.returncode}: {(r.stderr or '')[:600]}")
    try:
        env = json.loads(r.stdout)
    except json.JSONDecodeError as e:  # noqa: F841 — 保留原文给排查
        raise EngineEvalError(f"引擎输出不是 JSON（rc={r.returncode}）：{r.stdout[:600]}") from e
    if not env.get("ok"):
        err = env.get("error") or {}
        raise EngineEvalError(f"引擎失败 {err.get('code')}: {err.get('message')}")
    return env["data"]


# ---------------------------------------------------------------- 读数归一

def _ann_from(equity: pd.Series) -> float:
    """累计净值 → 年化（365 天口径，与研究层 `ann()` 同式）。"""
    eq = equity.dropna()
    if len(eq) < 2 or float(eq.iloc[0]) <= 0:
        return float("nan")
    total = float(eq.iloc[-1]) / float(eq.iloc[0])
    span_days = max((eq.index[-1] - eq.index[0]).total_seconds() / 86400.0, 1.0)
    return float(total ** (365.0 / span_days) - 1.0)


def _mdd_from(equity: pd.Series) -> float:
    eq = equity.dropna()
    if eq.empty:
        return float("nan")
    return float((eq / eq.cummax() - 1.0).min())


def _sharpe_from(equity: pd.Series) -> float:
    """日频夏普（365 年化），与研究层同口径。"""
    eq = equity.dropna()
    if len(eq) < 3:
        return float("nan")
    d = eq.resample("1D").last().dropna()
    r = d.pct_change().dropna()
    sd = float(r.std(ddof=1)) if len(r) > 1 else float("nan")
    if not np.isfinite(sd) or sd <= 0:
        return float("nan")
    return float(r.mean() / sd * (365 ** 0.5))


def _normalize(data: dict, capital: float) -> dict:
    """引擎 envelope → 与研究层同名的读数。

    ⚠️ 键名以 `strategy.exe backtest --json` 的实测 envelope 为准（2026-11-26 核对）：
    顶层 = `bars_rows/config/crypto/equity/fill_slippage_exposure/perf/rejects/state/stats/trades`；
    绩效在 **`perf`**（`total_return/annualized/max_drawdown/sharpe/obs/annual_days`），
    曲线在 **`equity`**（`[[日期, 权益], …]`），挂单簿在 **`crypto.orders`**。
    不要自己再算年化/回撤/夏普 —— 引擎已经算好，重算只会引入第三套口径。
    """
    stats = data.get("stats") or {}
    crypto = data.get("crypto") or {}
    perf = data.get("perf") or {}
    curve = data.get("equity")
    if isinstance(curve, list) and curve:
        eq = pd.Series({pd.Timestamp(p[0]): float(p[1]) for p in curve}).sort_index()
    else:
        eq = pd.Series(dtype=float)
    fees = float(stats.get("total_fees") or 0.0)
    closes = int(stats.get("closes") or 0)
    trades = int(stats.get("trades") or 0)
    orders = crypto.get("orders") or {}
    expo = crypto.get("exposure") or {}
    book = crypto.get("book") or {}
    return {
        "engine": True,
        "net": float(perf.get("total_return") or float("nan")),
        "net_ann": float(perf.get("annualized") or float("nan")),
        "mdd": -abs(float(perf.get("max_drawdown") or float("nan"))),  # 引擎给正幅值，研究层给负值 ⇒ 统一成负数
        "sharpe": float(perf.get("sharpe") or float("nan")),
        "obs": int(perf.get("obs") or 0),
        "n_trades": trades,
        "n_buy": max(trades - closes, 0),      # 引擎只给 closes/sells，开仓数 = 成交 − 平仓
        "n_sell": closes,
        "rejects": int(stats.get("rejects") or 0),
        "fees": fees,
        "fee_ann_ratio": float(fees / capital) if capital else float("nan"),
        "equity_final": float(stats.get("equity_final") or float("nan")),
        "liquidations": int(crypto.get("liquidations") or 0),
        "bankrupt": bool(crypto.get("bankrupt")),
        "realization": expo.get("realization"),
        "exposure_status": expo.get("status"),
        "exposure_ending": expo.get("ending_actual_exposure"),
        "gross_mean": book.get("gross_mean"),
        "margin_mean": book.get("margin_mean"),
        "funding_paid": crypto.get("funding_paid"),
        "funding_mode": crypto.get("funding_mode"),
        "resting_filled": orders.get("filled_n"),
        "resting_cancelled": orders.get("cancelled_n"),
        "engine_raw": data,
        "equity_curve": eq,
    }


# ---------------------------------------------------------------- 对外主入口

@dataclass
class EngineEval:
    research: dict           # eval_core 读数（含 targets）
    engine: dict             # 引擎读数（_normalize 的产物）
    decisions: Path          # 落盘的 decisions parquet（可复跑）
    bars: Path


def evaluate_engine(factor: pd.Series, panel: pd.DataFrame, *, top_n: int = 5,
                    exit_rank: int = 10, bottom_n: int = 0, exit_rank_short: int = 10,
                    weight_mode: str = "tiered", min_names: int = 20,
                    short_factor: pd.Series | None = None, tradable=None,
                    start: str = EC.DEV_START, end: str = EC.DEV_END,
                    gross_target: float = 1.0, limit_bp: float = 0.0,
                    capital: float = 100_000.0, leverage: float = 1.0,
                    taker_rate: float = 0.0005, slippage: float = 0.0005,
                    rebalance_tol: float = 0.001, no_liquidation: bool = True,
                    no_funding: bool = False, funding: str | Path | None = "live",
                    funding_rate: float | None = None,
                    max_positions: int | None = None,
                    bars: Path | None = None, rebuild_bars: bool = False,
                    out_dir: Path | None = None, tag: str = "eval",
                    keep: bool = True) -> EngineEval:
    """因子 → 目标组合（研究层）→ 决策 → **引擎执行** → 读数。

    与研究层的唯一差别就是"谁执行"：选股、滞回带、权重、`short_factor` 全部走
    `eval_core.simulate_strategy(..., collect_targets=True)`，逐位同源。

    `funding`（缺省 `"live"` = 库内真实费率表，与 `pipeline` 的 `CONFIG["funding"]="live"`
    同一实现）——见 `ensure_funding` 的说明：不给真实表时引擎按恒定 1bp/8h 结，
    吃资金费的因子会被判死（实测差 51pp/年）。`"none"` 明确要缺省口径（会打 WARN）。
    """
    if not (0.0 < gross_target <= 1.0):
        raise EngineEvalError(f"gross_target 必须在 (0, 1]，得到 {gross_target}")
    res = EC.simulate_strategy(
        factor, panel, top_n=top_n, exit_rank=exit_rank, bottom_n=bottom_n,
        exit_rank_short=exit_rank_short, weight_mode=weight_mode, tradable=tradable,
        start=start, end=end, min_names=min_names, short_factor=short_factor,
        collect_targets=True)
    targets = res.get("targets") or []
    if not targets:
        raise EngineEvalError("研究层没有产出任何目标组合（样本不足？），拒绝跑空引擎")
    if gross_target != 1.0:
        targets = [(t, {c: w * gross_target for c, w in pos.items()}) for t, pos in targets]
    close = EC._wide(panel, "$close").loc[start:end]  # noqa: SLF001 — 与研究层同一宽表口径
    dec = targets_to_decisions(targets, close, limit_bp=limit_bp)
    if dec.empty:
        raise EngineEvalError("决策表为空，拒绝跑空引擎")
    out = Path(out_dir or (RUN_ROOT / f"{pd.Timestamp.utcnow():%Y%m%d-%H%M%S}-{tag}"))
    out.mkdir(parents=True, exist_ok=True)
    dec_p = out / "decisions.parquet"
    dec.to_parquet(dec_p, index=False)
    bars_p = ensure_bars(panel, period=(str(start), str(end)), rebuild=rebuild_bars,
                         cache=bars)
    bars_win = _trim_bars(bars_p, out, str(start), str(end))
    # 资金费三选一：真实费率表（缺省）/ 固定费率 / 关闭
    codes = sorted({str(c) for c in panel.index.get_level_values("instrument").unique()})
    fund_path: Path | None = None
    f_rate: float | None = None
    if no_funding:
        pass
    elif funding_rate is not None:
        f_rate = float(funding_rate)
    else:
        mode = str(funding if funding is not None else "live").strip().lower()
        if mode in ("live", "library"):
            fund_path = ensure_funding(codes)
        elif mode in ("none", "off", "default"):
            print("WARN: funding=none ⇒ 引擎落回缺省 --funding-rate 0.0001"
                  "（每标的每 8h 恒定 1bp，≈10.95%/年）—— 吃资金费的因子不能用这个口径",
                  file=sys.stderr)
        else:
            fund_path = Path(str(funding))
            if not fund_path.is_file():
                raise EngineEvalError(f"资金费表不存在：{fund_path}")
    data = run_engine(bars_win, dec_p, capital=capital, leverage=leverage,
                      taker_rate=taker_rate, slippage=slippage,
                      rebalance_tol=rebalance_tol, no_liquidation=no_liquidation,
                      no_funding=no_funding, funding=fund_path, funding_rate=f_rate,
                      max_positions=max_positions)
    eng = _normalize(data, capital)
    if keep:
        (out / "engine.json").write_text(
            json.dumps({k: v for k, v in eng.items() if k != "equity_curve"},
                       ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        eng["equity_curve"].to_csv(out / "equity.csv")
    return EngineEval(research=res, engine=eng, decisions=dec_p, bars=bars_p)


def _fmt_side(name: str, m: dict) -> str:
    def g(k, f="{:.2%}"):
        v = m.get(k)
        return "—" if v is None or (isinstance(v, float) and not np.isfinite(v)) else f.format(v)
    return (f"{name:<8} 净年化 {g('net_ann'):>8}  MDD {g('mdd'):>8}  夏普 {g('sharpe', '{:.3f}'):>7}  "
            f"累计 {g('net'):>8}  买/卖 {m.get('n_buy', '—')}/{m.get('n_sell', '—')}")


if __name__ == "__main__":
    import argparse
    import importlib.util

    ap = argparse.ArgumentParser(description="引擎侧评价（研究层选股 + 引擎执行）")
    ap.add_argument("--factor", required=True, help="因子文件（含 calculate_factor）")
    ap.add_argument("--panel", default=str(EC.__dict__.get("PANEL_PATH", "")) or
                    str(ROOT / "工作区" / "研究工场" / "_panel_4h_92" / "daily_pv.parquet"))
    ap.add_argument("--top-n", type=int, default=5)
    ap.add_argument("--exit-rank", type=int, default=10)
    ap.add_argument("--bottom-n", type=int, default=0)
    ap.add_argument("--exit-rank-short", type=int, default=10)
    ap.add_argument("--weight-mode", default="tiered")
    ap.add_argument("--start", default=EC.DEV_START)
    ap.add_argument("--end", default=EC.DEV_END)
    ap.add_argument("--limit-bp", type=float, default=0.0)
    ap.add_argument("--gross-target", type=float, default=1.0)
    ap.add_argument("--leverage", type=float, default=1.0)
    ap.add_argument("--funding", default="live",
                    help="资金费口径：live=库内真实费率表（缺省，carry 类因子必须）/ "
                         "none=引擎缺省固定 1bp 每 8h（会打 WARN）/ 或直接给 parquet 路径")
    ap.add_argument("--funding-rate", type=float, default=None,
                    help="固定费率（每 8h），与 --funding 互斥；用于敏感性测试")
    ap.add_argument("--no-funding", action="store_true", help="完全不计资金费")
    ap.add_argument("--tag", default="cli")
    args = ap.parse_args()

    panel = pd.read_parquet(args.panel)
    spec = importlib.util.spec_from_file_location("_factor_cli", args.factor)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    s = mod.calculate_factor(panel)
    if isinstance(s, pd.DataFrame):
        s = s.stack()
    ev = evaluate_engine(s, panel, top_n=args.top_n, exit_rank=args.exit_rank,
                         bottom_n=args.bottom_n, exit_rank_short=args.exit_rank_short,
                         weight_mode=args.weight_mode, start=args.start, end=args.end,
                         limit_bp=args.limit_bp, gross_target=args.gross_target,
                         leverage=args.leverage, funding=args.funding,
                         funding_rate=args.funding_rate, no_funding=args.no_funding,
                         tag=args.tag)
    print(f"口径 进{args.top_n}/出{args.exit_rank} "
          f"{'纯多（bottom_n=0）' if args.bottom_n <= 0 else f'多空（空头 {args.bottom_n} 只、出 {args.exit_rank_short}）'} "
          f"权重 {args.weight_mode} 窗口 {args.start}~{args.end} 限价 {args.limit_bp:g}bp "
          f"资金费 {ev.engine.get('funding_mode') or args.funding}")
    print(_fmt_side("研究层", ev.research))
    print(_fmt_side("引擎", ev.engine))
    print(f"拒单 {ev.engine['rejects']}  强平 {ev.engine['liquidations']}  "
          f"兑现率 {ev.engine['realization']}  费用 {ev.engine['fees']:,.2f}")
    print(f"decisions {ev.decisions}")
    print(f"bars      {ev.bars}")
