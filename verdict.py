# -*- coding: utf-8 -*-
r"""strategy verdict —— **一次回测的交付读数**（`python -m strategy verdict --run <run目录>`）。

## 为什么有这个模块（2026-10-31 立项）

老板的原话：「我要回测，你就跑回测，然后给我回测结果就行了。」实测一次真实交付
（会话 session-e4e0ac81，Magic R1B 2026 窗口）走了 **42 步 / 8.9 分钟**，而真正跑回测
只要 **29.4 秒**。浪费的 32 步全部落在读数环节：

| 浪费 | 步数 | 原因 |
|:--|--:|:--|
| 找水位 / 当前日期 / `crypto status` 跑两遍 | 5 | 没有"库内水位"一条命令；`crypto status` 因 1d 节 stale 返回 rc=1 而 5m 是好的 |
| 从 stdout 里捞 JSON envelope | 4 | `--json` 与进度条混在 stdout，只能写文件再 `indexOf('{"schema"')` |
| **手写脚本算基准/alpha/IR/分季度** | 8 | 系统没有"beta 中性化 alpha"的口径实现，而 AGENTS.md 的合格线**必须**给这个数 |
| 为一个不存在的成本开关绕路 | 13 | `strategy backtest --help` **漏了 20+ 个已接受的旗标**（含 `--taker-rate/--slippage`），Agent 据此判定"没有这个能力" |

本模块把那 8 步固化成一条命令：读 run 产物 → 一次算出**交付五要素 + 合格线判定**，
口径与现场手写脚本（`工作区\MagicR1B_2026_20261031\_alpha_calc.py`）**逐项对拍**
（独立 oracle 复核：77 项全一致，max|差| 7.1e-15）。

## 口径（不许在这里发明新口径）

- 绩效（两套基期，**都要报**）：
  · `perf_window` = `metrics.json.window_perf`：以**权益曲线首点为锚**（本 run 302 天，剔首日收益）
    —— 这是管线与 CLI 报的交付口径；
  · `perf_daily` = 本模块从 `equity_curve.csv` 复算：**首日锚 = `run.json.capital`**（303 天，
    含首日收益）。两者不同名同值，差值 = 首日收益 × 量级（R1B：夏普 1.2494 vs 1.2382）。
  · `perf`（引擎整段含预热段）**不作交付读数**。
- 基准：`benchmarks.pool_equal_weight` = 由 `benchmark_curve.csv`（逐 bar、区间首日归一累计收益）
  按**当日末值**聚合成日频再两两相除 —— 它对应产物里的 **`pool_equal_weight`（buy&hold）**，
  ⚠️ **不是** `pool_equal_weight_daily`（那是逐 bar 再平衡、非日度口径）。加密域另有
  **BTC 买入持有**（老板口径要求写明"对 BTC 还是对同池"）。
- **超额 pp 三式并列，别混**（实测同一 run 分别是 37.22 / 54.19 / 50.04）：
  · `excess_daily_sum_pp` = `Σ(rs − rb)`（日收益算术和，现场手写脚本用的这支）；
  · `excess_window_pp` = **同基期总收益相减**（两边都从权益首点算，剔首日）——**默认交付这支**；
  · `excess_artifact_pp` = `window_perf.total_return − benchmarks.pool_equal_weight.return`，
    ⚠️ 两侧基期不同（策略剔首日、基准含首日）⇒ 偏差 = **首日两侧收益之差**（R1B 实测
    基准首日 +5.56% vs 策略首日 −0.20% ⇒ 混基期把超额**压低 4.15pp**：50.04 vs 同基期 54.19），
    只作对照、不当判据。
- **beta 中性化 alpha**：日收益对基准做 OLS（含截距）→ `alpha_ann = mean(rs − beta·rb) × 年化天数`，
  并给 t 值（`|t|≥2` ≈ 5% 显著）；两因子（BTC + 同池）另算。年化天数取 `window_perf.annual_days`
  （加密 365 / A 股 244）—— 不传这个数，夏普差 ≈22%。
- 合格线：`SHARPE_MIN/MDD_MAX/ALPHA_MIN` 三个常量，**来源是老板定的线**（见常量处注释），
  本模块只做比较，**不改线、不豁免**。⚠️ 老板的线只比**数值**，不含显著性；t 值必须同屏报出来。

## 边界

- 只读：只读 run 产物目录 + 加密库 `crypto.kline`（BTC 日线）；不写库、不碰生产台账。
- 产物口径以磁盘上那一份为准（读 `metrics.json` 而不是复算管线内部状态）—— 与
  `app strategy backtest` 的"读回产物"约定一致，避免二次分裂。
"""
from __future__ import annotations

import csv
import json
import math
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .errors import BadArgs

# ── 合格线（**老板定的，不是本模块定的**；改线要先拿到老板表态并留痕）──────────────────
#: 风险调整线：夏普 ≥ 1.00（老板 2026-10-16 令，`AGENTS.md` §投资偏好）。
SHARPE_MIN = 1.00
#: MDD 不差于 −20.41%（同上；数值取自旧读数，口径修好后**回来改数值、不改判据结构**）。
MDD_MAX = 0.2041
#: 纯 alpha 线：beta 中性化后年化 ≥ +12.57%（同上；正本
#: `报告\回测\crypto_funding_neutral\基准与合格线_20261016.md`）。
ALPHA_MIN = 0.1257

#: 「这只 run 是谁」—— 交付口径四件里的溯源项，少一件就不可复现。
REQUIRED_ARTIFACTS = ("metrics.json", "run.json", "equity_curve.csv", "benchmark_curve.csv")
DEFAULT_BTC_SYMBOL = "BTCUSDT"


# ─────────────────────────── 读产物 ───────────────────────────
def _read_json(p: Path) -> dict:
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except OSError as e:
        raise BadArgs(f"读不到 {p}（{e}）") from None
    except json.JSONDecodeError as e:
        raise BadArgs(f"{p} 不是合法 JSON：{e}") from None


def _norm_day(s: str) -> str:
    """日期标签 → 统一 `YYYY-MM-DD`。

    🔴 为什么必须归一（2026-10-31 实测，跨域）：`equity_curve.csv` 的 `date` 列在**加密**是
    `2026-01-01`，在**期货**是 `20260105`（无分隔符，来自 `trading_day` 8 位口径），而
    `benchmark_curve.csv` 两域都是 `2026-01-05` ⇒ 不归一就对不齐（实测 fut run 对齐后 **0 天**，
    报"样本不足"—— 看起来像数据问题，其实是标签格式问题）。归一后两域都能算。
    """
    d = (s or "").strip()
    if len(d) >= 10 and d[4] == "-" and d[7] == "-":
        return d[:10]
    if len(d) >= 8 and d[:8].isdigit():
        return f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    return ""


def _read_equity(p: Path) -> list[tuple[str, float]]:
    """`equity_curve.csv` → [(YYYY-MM-DD, equity)]，按日期升序。"""
    rows: list[tuple[str, float]] = []
    with open(p, encoding="utf-8", newline="") as f:
        for rec in csv.DictReader(f):
            d = _norm_day(rec.get("date") or "")
            try:
                v = float(rec.get("equity") or "nan")
            except ValueError:
                continue
            if d and math.isfinite(v):
                rows.append((d, v))
    rows.sort(key=lambda r: r[0])
    if len(rows) < 3:
        raise BadArgs(f"equity_curve.csv 只有 {len(rows)} 行，无法算绩效：{p}")
    return rows


def _read_benchmark_daily(p: Path) -> list[tuple[str, float]]:
    """`benchmark_curve.csv` → 每日末值的累计收益 [(YYYY-MM-DD, 区间首日归一累计收益)]。

    🔴 该文件是**逐 bar**（≈288 行/日）且列 = **区间首日归一累计收益**（不是逐行收益、不可连乘）。
    日频口径 = 同一天取最后一根 bar 的值（与 `reports._benchmark_daily_ew_true` 的"按日归并"同源）。
    """
    last: dict[str, float] = {}
    order: list[str] = []
    with open(p, encoding="utf-8", newline="") as f:
        lines = [ln for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
    if not lines:
        raise BadArgs(f"benchmark_curve.csv 没有数据行：{p}")
    for rec in csv.DictReader(lines):
        d = _norm_day(rec.get("date") or "")
        raw = rec.get("return")
        if raw is None:
            raw = rec.get("equal_weight")
        try:
            v = float(raw or "nan")
        except ValueError:
            continue
        if not d or not math.isfinite(v):
            continue
        if d not in last:
            order.append(d)
        last[d] = v
    if len(order) < 3:
        raise BadArgs(f"benchmark_curve.csv 只有 {len(order)} 个交易日：{p}")
    return [(d, last[d]) for d in sorted(order)]


def _btc_daily_closes(symbol: str, start: str, end: str) -> list[tuple[str, float]]:
    """加密库取 BTC（或指定标的）1d 收盘，返回 [(YYYY-MM-DD, close)]。

    为什么走库而不是 `md_tools crypto query`：少一次进程 + 少一次落盘，且**只读**（AGENTS 硬约束 1）。
    加密是 **UTC naive** 日历（无休市），日期直接对齐 `equity_curve.csv` 的日期标签。
    """
    import sys as _sys
    sys_paths = [str(Path(__file__).resolve().parents[1])]
    for p in sys_paths:
        if p not in _sys.path:
            _sys.path.insert(0, p)
    import duckdb                                       # noqa: PLC0415 —— 重依赖按需
    from . import dblink                                 # noqa: PLC0415

    con = duckdb.connect()
    try:
        # 与 Rust 侧同款防呆（AGENTS 已知陷阱 11）：icu 自动安装会把坏代理下的进程挂死。
        con.execute("SET autoinstall_known_extensions = false")
        con.execute("SET autoload_known_extensions = false")
        dblink.attach_crypto(con)
        q = ("SELECT CAST(ts AS DATE) AS d, close FROM crypto.kline "
             "WHERE freq = '1d' AND symbol = ? AND CAST(ts AS DATE) BETWEEN "
             "CAST(? AS DATE) - INTERVAL 15 DAY AND CAST(? AS DATE) ORDER BY ts")
        rows = con.execute(q, [symbol, start, end]).fetchall()
    finally:
        con.close()
    out: list[tuple[str, float]] = []
    for d, c in rows:
        if c is None:
            continue
        out.append((d.strftime("%Y-%m-%d") if hasattr(d, "strftime") else str(d)[:10], float(c)))
    return out


# ─────────────────────────── 小统计（stdlib，避免与 numpy 版本漂移） ───────────────────────────
def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs)


def _std(xs: list[float], ddof: int = 1) -> float:
    if len(xs) - ddof <= 0:
        return float("nan")
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - ddof))


def _cov(xs: list[float], ys: list[float], ddof: int = 1) -> float:
    n = len(xs)
    if n - ddof <= 0:
        return float("nan")
    mx, my = _mean(xs), _mean(ys)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (n - ddof)


def _corr(xs: list[float], ys: list[float]) -> float:
    sx, sy = _std(xs), _std(ys)
    if not sx or not sy:
        return float("nan")
    return _cov(xs, ys) / (sx * sy)


def _cum(rs: list[float]) -> float:
    p = 1.0
    for r in rs:
        p *= (1.0 + r)
    return p - 1.0


def _ann_geom(rs: list[float], ann: float) -> float:
    n = len(rs)
    if n <= 0:
        return float("nan")
    p = 1.0
    for r in rs:
        p *= (1.0 + r)
    if p <= 0:
        return -1.0
    return p ** (ann / n) - 1.0


def _sharpe(rs: list[float], ann: float) -> float:
    s = _std(rs)
    if not s:
        return float("nan")
    return _mean(rs) / s * math.sqrt(ann)


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """高斯-约当解小线性方程组（≤3 阶，够 OLS 用）。"""
    n = len(b)
    m = [list(row) + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-18:
            raise ValueError("奇异矩阵：回归自变量共线")
        m[col], m[piv] = m[piv], m[col]
        pv = m[col][col]
        m[col] = [v / pv for v in m[col]]
        for r in range(n):
            if r != col and m[r][col] != 0.0:
                f = m[r][col]
                m[r] = [vr - f * vc for vr, vc in zip(m[r], m[col])]
    return [m[i][n] for i in range(n)]


def _ols(y: list[float], xs: list[list[float]]) -> dict:
    """含截距 OLS → 系数/标准误/t 值/R²/resid_vol_ann（与现场脚本同口径）。"""
    n = len(y)
    k = len(xs) + 1
    if n <= k + 1:
        return {"error": f"样本不足（n={n}, k={k}）"}
    X = [[1.0] + [col[i] for col in xs] for i in range(n)]
    xtx = [[sum(X[i][a] * X[i][b] for i in range(n)) for b in range(k)] for a in range(k)]
    xty = [sum(X[i][a] * y[i] for i in range(n)) for a in range(k)]
    try:
        coef = _solve(xtx, xty)
        inv = [_solve(xtx, [1.0 if j == i else 0.0 for j in range(k)]) for i in range(k)]
    except ValueError as e:
        return {"error": str(e)}
    resid = [y[i] - sum(coef[a] * X[i][a] for a in range(k)) for i in range(n)]
    ssr = sum(r * r for r in resid)
    dof = n - k
    s2 = ssr / dof if dof > 0 else float("nan")
    # inv 的列拼成协方差阵：cov[a][b] = s2 * inv_ab
    cov = [[s2 * inv[b][a] for b in range(k)] for a in range(k)]
    se = [math.sqrt(cov[a][a]) if cov[a][a] > 0 else float("nan") for a in range(k)]
    ybar = _mean(y)
    sst = sum((v - ybar) ** 2 for v in y)
    r2 = 1.0 - ssr / sst if sst else float("nan")
    return {
        "coef": coef,
        "se": se,
        "t": [coef[a] / se[a] if se[a] else float("nan") for a in range(k)],
        "r2": r2,
        "resid_vol_ann": math.sqrt(s2) * math.sqrt(365.0) if s2 == s2 else float("nan"),
    }


def _max_drawdown(eq: list[tuple[str, float]]) -> dict:
    """最大回撤（峰值→谷值→修复日），返回正数幅度。"""
    peak_v, peak_d = eq[0][1], eq[0][0]
    best = {"mdd": 0.0, "peak": peak_d, "trough": peak_d, "recover": None}
    i_trough = 0
    for i, (d, v) in enumerate(eq):
        if v > peak_v:
            peak_v, peak_d = v, d
        dd = 1.0 - v / peak_v
        if dd > best["mdd"]:
            best = {"mdd": dd, "peak": peak_d, "trough": d, "recover": None}
            i_trough = i
    if best["mdd"] > 0:
        trough_v = dict(eq)[best["trough"]]
        for d, v in eq[i_trough:]:
            if v >= trough_v / (1.0 - best["mdd"]):
                best["recover"] = d
                break
    return best


# ─────────────────────────── 主计算 ───────────────────────────
def load_run(run_dir: str) -> dict:
    """读一个 run 目录 → 原始块（metrics/run/两曲线）。缺件即 BadArgs（不静默降级）。"""
    rd = Path(run_dir)
    if not rd.is_dir():
        raise BadArgs(f"run 目录不存在：{run_dir}")
    missing = [n for n in REQUIRED_ARTIFACTS if not (rd / n).is_file()]
    if missing:
        raise BadArgs(f"{rd} 缺件：{missing}（`--no-report` 的 run 没有这些产物，"
                      f"要交付读数请去掉 --no-report 重跑）")
    metrics = _read_json(rd / "metrics.json")
    run_meta = _read_json(rd / "run.json")
    equity = _read_equity(rd / "equity_curve.csv")
    bench = _read_benchmark_daily(rd / "benchmark_curve.csv")
    return {"dir": str(rd), "metrics": metrics, "run": run_meta,
            "equity": equity, "bench": bench}


def _universe_desc(rj: dict) -> tuple[str, bool]:
    """从 `run.json.pool` 读**这个 run 实际用的宇宙**，返回 (描述, 是否含存活偏差风险)。

    为什么要它（2026-11-01 实测）：caveats 原先写死一句「加密池是**静态 40 码清单**」——
    而当天 R3/R4 实际跑的是 **58 只**裸清单（`pool.members[0].n == 58`，`pit=false`），
    NOTES 里还声称 PIT 58。**机器生成的交付物对着老板说假话**，比缺一句 caveat 危险得多。
    现在改成从产物里读：`members` 逐项带 `source/pit/n/sha256`（`universe.resolve` 的导出），
    `pit=false` 才是"裸清单"（`crypto:<SYM,…>` / `fut:` 两种写法）—— 那才真有存活偏差。
    """
    pool = rj.get("pool") or {}
    members = pool.get("members") or []
    if not members:
        return "", False
    n_total = sum(int(mm.get("n") or 0) for mm in members) or None
    srcs = [str(mm.get("source") or "") for mm in members]
    pit_flags = [bool(mm.get("pit")) for mm in members]
    mode = pool.get("universe_mode")
    n_txt = f"{n_total} 只" if n_total else "只数未知"
    # 全部 pit=true（`pool:<名>` 或裸 6 位代码）⇒ 不能说"裸清单"
    if all(pit_flags):
        names = "、".join(s for s in srcs if s.startswith("pool:")) or "裸代码"
        return (f"宇宙 = `{names}`（时点池，{n_txt}，`universe_mode={mode}`）"
                f"—— 前视与否取决于该池自身口径，**本表不判**"), False
    if all(s.startswith("crypto:") for s in srcs) or all(s.startswith("fut:") for s in srcs):
        return (f"宇宙是**裸代码清单 {n_txt}**（`pit=false`，`universe_mode={mode}`）"
                f"—— 清单取自当前在架标的 ⇒ **有存活偏差**（不含已下架标的）；"
                f"`daily_universe` 时点池未接进回测"), True
    return (f"宇宙 = {srcs!r}（{n_txt}，`universe_mode={mode}`）—— 混合来源，存活偏差**需逐项判**"), True


def _sweep_evidence(strategy_name: str, run_dir: str) -> list[str]:
    """找同一策略下的 `sweep` 证据（`报告\\回测\\<策略>\\_sweep\\<批次>\\sweep.json`）。

    为什么要它（2026-11-01 实测）：caveat 原先无条件断言「**未做样本外/滚动验证**」——
    而 R4 明明做了 IS/OOS + 滚动四窗口，交付读数里仍写着"未做"。判据不许替别人作证，
    也不许替别人定罪：**见到证据就报路径，见不到就说"未见"**（"未见"≠"未做"）。
    """
    try:
        import glob as _glob
        rd = Path(run_dir).resolve()
        # run_dir = 报告\回测\<策略>\<run_id> ⇒ 策略目录 = 两级上
        strat_dir = rd.parent if rd.parent.name else rd
        pats = [str(strat_dir / "_sweep" / "*" / "sweep.json"),
                str(strat_dir.parent / "_sweep" / "*" / "sweep.json")]
        hits: list[str] = []
        for p in pats:
            for f in sorted(_glob.glob(p)):
                hits.append(str(f))
        return hits
    except Exception:  # noqa: BLE001 —— 证据探测失败不许影响读数本身
        return []


def compute(run_dir: str, *, btc_symbol: str | None = DEFAULT_BTC_SYMBOL) -> dict:
    """算一份完整交付读数（纯函数，不打印）。"""
    raw = load_run(run_dir)
    m, rj = raw["metrics"], raw["run"]
    wp = m.get("window_perf") or {}
    bs = m.get("bars_source") or {}
    if not wp:
        raise BadArgs(f"{raw['dir']} 的 metrics.json 没有 window_perf（`--no-report` 的 run？）")
    ann = float(wp.get("annual_days") or (365.0 if str(bs.get("source")) == "crypto" else 244.0))
    capital = float(rj.get("capital") or 100000.0)

    # ── 策略日收益（首日锚 = 初始资金；与现场脚本一致）──
    eq = raw["equity"]
    r_s: list[tuple[str, float]] = []
    prev_v, prev_d = capital, None
    for d, v in eq:
        r_s.append((d, v / prev_v - 1.0))
        prev_v, prev_d = v, d
    _ = prev_d

    # ── 同池等权日收益（逐 bar → 按日末值 → 两两相除）──
    bench_rows = raw["bench"]
    r_b: list[tuple[str, float]] = []
    prev_c = 0.0
    for i, (d, c) in enumerate(bench_rows):
        prev_c = 0.0 if i == 0 else bench_rows[i - 1][1]
        r_b.append((d, c if i == 0 else (1.0 + c) / (1.0 + prev_c) - 1.0))

    # ── BTC（只在加密域算得出来；A 股默认不传）──
    is_crypto = str(bs.get("source") or "").lower() == "crypto"
    r_c: list[tuple[str, float]] = []
    btc_err = None
    if btc_symbol and is_crypto:
        try:
            closes = _btc_daily_closes(btc_symbol, r_s[0][0], r_s[-1][0])
            for i in range(1, len(closes)):
                pd_, pc_ = closes[i - 1]
                d_, c_ = closes[i]
                if pc_:
                    r_c.append((d_, c_ / pc_ - 1.0))
        except Exception as e:                       # noqa: BLE001 —— BTC 是可选对照，失败要出声但不阻断
            btc_err = f"{type(e).__name__}: {e}"

    # ── 对齐（inner join on date）──
    s_map = dict(r_s)
    b_map = dict(r_b)
    c_map = dict(r_c)
    days = [d for d, _ in r_s if d in b_map and (not r_c or d in c_map)]
    if len(days) < 30:
        raise BadArgs(f"策略/基准日序列对齐后只有 {len(days)} 天，样本不足（检查窗口与数据水位）")
    S = [s_map[d] for d in days]
    B = [b_map[d] for d in days]
    C = [c_map[d] for d in days] if (r_c and not btc_err) else []

    def block(rs: list[float]) -> dict:
        return {"total": _cum(rs), "ann_geom": _ann_geom(rs, ann),
                "ann_mean": _mean(rs) * ann, "vol_ann": _std(rs) * math.sqrt(ann),
                "sharpe": _sharpe(rs, ann)}

    strat = block(S)
    # 同基期（= window_perf 的口径：**以权益首点为锚、剔掉首日收益**）总收益。
    # 两个口径必须分开算再比：拿「303 天含首日」的策略收益去减「302 天剔首日」的基准 =
    # 系统性偏大（实测 R1B +0.26pp；策略首日收益大时会放大到"首日收益"量级）。
    strat_win_total = _cum(S[1:]) if len(S) > 1 else strat["total"]

    def vs(rs: list[float]) -> dict:
        b = block(rs)
        # 基准方差为 0（空 run / 基准全程不变）⇒ beta 无定义：给 nan 而不是抛零除，
        # 由上层的「空 run」caveat 把结论挡掉（2026-10-31 实测 ETF 老 run 撞到）。
        var_r = sum((x - _mean(rs)) ** 2 for x in rs) / (len(rs) - 1)
        beta = (_cov(S, rs) / var_r) if var_r > 0 else float("nan")
        resid_mean = (_mean([s - beta * r for s, r in zip(S, rs)])
                      if beta == beta else _mean(S))
        ex = [s - r for s, r in zip(S, rs)]
        same_basis_bench = _cum(rs[1:]) if len(rs) > 1 else b["total"]
        b.update({
            "beta_of_strat": beta,
            "alpha_ann_beta_neutral": resid_mean * ann,
            "alpha_t": (_ols(S, [rs]) or {}).get("t", [float("nan"), float("nan")])[0],
            # 三式并列（别混口径）：日收益算术和 / **同基期总收益相减（默认交付）** / 产物混基期
            "excess_daily_sum_pp": (sum(S) - sum(rs)) * 100.0,
            "excess_window_pp": (strat_win_total - same_basis_bench) * 100.0,
            "total_same_basis": same_basis_bench,
            "ir": (_mean(ex) / _std(ex) * math.sqrt(ann)) if _std(ex) else float("nan"),
            "corr": _corr(S, rs),
            "n_days": len(rs),
        })
        return b

    # 🔑 键名 = 产物里的基准名：`benchmark_curve.csv` 是 **buy&hold 曲线**（逐 bar 归一、按日末值聚合），
    #    对应 `metrics.benchmarks.pool_equal_weight`，**不是** `pool_equal_weight_daily`
    #    （后者是逐 bar 再平衡、非日度口径，跨 run 不可比 —— 2026-10-16 口径变更条）。
    benchmarks: dict[str, dict] = {"pool_equal_weight": vs(B)}
    if C:
        benchmarks["btc"] = vs(C)

    # 产物里那三条基准（窗口口径，与上面日收益口径并列；两者的差异是"锚点/天数"造成的）
    bm_art = m.get("benchmarks") or {}
    bench_artifact = {k: {"return": (v or {}).get("return"), "basis": (v or {}).get("basis")}
                      for k, v in bm_art.items() if isinstance(v, dict)}
    # 混基期对照：window_perf（剔首日）− 产物基准（含首日）⇒ **只作对照**、不当交付口径。
    # 偏差 = 首日两侧收益之差（R1B：基准首日 +5.56% vs 策略首日 −0.20% ⇒ 压低 4.15pp，
    # 50.04 vs 同基期 54.19）⇒ 量级就是"首日收益"，不同 run 不可比。
    for _k, _b in benchmarks.items():
        _art = (bm_art.get(_k) or {}).get("return")
        _b["excess_artifact_pp"] = (None if _art is None
                                   else (float(wp.get("total_return") or 0.0) - float(_art)) * 100.0)

    # ── OLS（含 t 值；两因子版本顺带给出 beta 分解）──
    ols = {}
    if C:
        ols["vs_btc"] = _ols(S, [C])
    ols["vs_pool"] = _ols(S, [B])
    if C:
        ols["two_factor"] = _ols(S, [C, B])

    # ── 回撤（用 equity 曲线算，与 window_perf 交叉校验）──
    dd = _max_drawdown(eq)

    # ── 分解：月度 / 季度（看是不是靠某一段撑起来）──
    monthly: dict[str, float] = {}
    quarterly: dict[str, dict] = {}
    for d, r in zip(days, S):
        dt = datetime.strptime(d, "%Y-%m-%d").date()
        mk = f"{dt.year:04d}-{dt.month:02d}"
        qk = f"{dt.year:04d}Q{(dt.month - 1) // 3 + 1}"
        monthly.setdefault(mk, []).append(r)             # type: ignore[arg-type]
        quarterly.setdefault(qk, []).append(r)           # type: ignore[arg-type]
    monthly_ret = {k: _cum(v) for k, v in monthly.items()}     # type: ignore[arg-type]
    q_out = {}
    for qk, v in quarterly.items():
        idx = [i for i, d in enumerate(days)
               if f"{int(d[:4]):04d}Q{(int(d[5:7]) - 1) // 3 + 1}" == qk]
        q_out[qk] = {"n": len(v), "strat": _cum(v),              # type: ignore[arg-type]
                     "pool": _cum([B[i] for i in idx]),
                     "btc": _cum([C[i] for i in idx]) if C else None,
                     "sharpe": _sharpe(v, ann)}                   # type: ignore[arg-type]

    # ── 集中度 / 末日敏感性：**反方证据**（自动算，防止把运气当能力）──
    # 为什么必须内置（2026-10-31 实战复盘）：老板认可的"实用案例"里，交付之外还独立复核了两件事 ——
    # ① 收益集中在少数几天（top5 之和 > 全年）；② 末日敏感性（最后一天贡献了多少）。
    # 这两件事**只看 equity 曲线就能算**、且与策略无关 ⇒ 固化成命令，而不是每次让人现场写脚本。
    _idx_sorted = sorted(range(len(S)), key=lambda i: S[i], reverse=True)
    top5 = [(_idx_sorted[i], S[_idx_sorted[i]]) for i in range(min(5, len(S)))]
    top5_pp = sum(r for _, r in top5) * 100.0
    best_i, worst_i = _idx_sorted[0], _idx_sorted[-1]
    last_day_ret = S[-1] if S else 0.0
    total_ex_last = _cum(S[:-1]) if len(S) > 1 else 0.0
    concentration = {
        "best_day": {"date": days[best_i], "ret": S[best_i]},
        "worst_day": {"date": days[worst_i], "ret": S[worst_i]},
        "top5": [{"date": days[i], "ret": r} for i, r in top5],
        "top5_sum_pp": top5_pp,
        "top5_over_total": bool(strat["total"] > 0 and top5_pp > strat["total"] * 100.0),
        "positive_day_ratio": (sum(1 for r in S if r > 0) / len(S)) if S else float("nan"),
        "last_day": {"date": days[-1] if days else None, "ret": last_day_ret},
        "total_excl_last_day": total_ex_last,
        "last_day_share_of_total": ((strat["total"] - total_ex_last) / strat["total"]
                                    if strat["total"] else None),
    }

    # ── 成本口径（费用/资金费一起给，避免"夏普好看但全被成本吃掉"）──
    # 🔴 **符号口径**（2026-10-31 复核，正本 `crates/sim_core/src/pf_crypto.rs:506`）：
    #    `funding_paid` 累计 USDT，**正 = 净支出、负 = 净收**。所以这里额外给
    #    `funding_net_usdt = −funding_paid`（正 = 赚到资金费），并**在输出里明写"净收/净支出"**
    #    —— 只报一个 `funding_paid: -5531` 会被读成"成本 5531"（实战会话里就有人这么读过一次）。
    ccost = (m.get("crypto") or {}).get("costs") or {}
    stats = m.get("stats") or {}
    fees = float(stats.get("total_fees") or 0.0)
    funding = float((m.get("crypto") or {}).get("funding_paid") or 0.0)
    funding_net = -funding
    costs = {
        "taker_rate": ccost.get("taker_rate"), "maker_rate": ccost.get("maker_rate"),
        "slippage": ccost.get("slippage"), "exit_fill": ccost.get("exit_fill"),
        "funding_mode": (m.get("crypto") or {}).get("funding_mode"),
        # 保留原始字段（与 metrics.json 同名同值），另给语义化的净额
        "funding_paid": funding,
        "funding_net_usdt": funding_net,
        "funding_net_label": ("净收" if funding_net > 0 else ("净支出" if funding_net < 0 else "零")),
        "funding_sign_rule": "funding_paid 正=净支出 / 负=净收（pf_crypto.rs:506）",
        "total_fees": fees,
        "fees_pct_capital": fees / capital if capital else float("nan"),
        "funding_net_pct_capital": funding_net / capital if capital else float("nan"),
        "trades": stats.get("trades"), "win_rate": stats.get("win_rate"),
        "rejects": stats.get("rejects"),
    }

    # ── 合格线判定（老板三条线；两条基准都过才算过 = 更严，不放松）──
    alpha_refs = {k: v for k, v in benchmarks.items()
                  if v.get("alpha_ann_beta_neutral") is not None}
    checks = {
        "sharpe": {"value": wp.get("sharpe"), "min": SHARPE_MIN,
                   "pass": (wp.get("sharpe") is not None and float(wp["sharpe"]) >= SHARPE_MIN),
                   "basis": "window_perf.sharpe（窗口口径）"},
        "mdd": {"value": wp.get("max_drawdown"), "max": MDD_MAX,
                "pass": (wp.get("max_drawdown") is not None
                         and abs(float(wp["max_drawdown"])) <= MDD_MAX),
                "basis": "window_perf.max_drawdown（正数幅度，越小越好）"},
        "alpha": {
            "min": ALPHA_MIN,
            "by_ref": {k: {"value": v.get("alpha_ann_beta_neutral"),
                           "t": v.get("alpha_t"),
                           "pass": float(v["alpha_ann_beta_neutral"]) >= ALPHA_MIN}
                       for k, v in alpha_refs.items()},
            "basis": "日收益 OLS 截距 × 年化天数（beta 中性化）",
        },
    }
    checks["alpha"]["pass"] = bool(checks["alpha"]["by_ref"]) and all(
        v["pass"] for v in checks["alpha"]["by_ref"].values())
    passed = checks["sharpe"]["pass"] and checks["mdd"]["pass"] and checks["alpha"]["pass"]
    n_refs_fail = sum(1 for v in checks["alpha"]["by_ref"].values() if not v["pass"])
    verdict = "合格" if passed else "不合格"

    caveats: list[str] = []
    # 🔴 2026-11-02 修：原来这里无条件断言「**未做样本外/滚动验证**」——
    #    于是"做过 OOS 的 run"的交付读数照样写着"未做"（11-01 R4 现场：NOTES §9 有 IS/OOS +
    #    滚动四窗口，`交付读数_R4定稿.md` 仍写"未做样本外/滚动验证"）。判据不替人作证、也不替人定罪：
    #    **见到 sweep 证据就报路径；见不到只说"未见"（"未见" ≠ "未做"）**。
    _sw = _sweep_evidence(str(m.get("strategy_name") or rj.get("strategy_name") or ""), raw["dir"])
    _base = f"单窗口 {len(days)} 天（{days[0]} → {days[-1]}）；年化是外推值"
    if _sw:
        caveats.append(_base + f"；本表**只读这一个 run** —— 已检出同策略的 sweep 证据 "
                       f"{len(_sw)} 份（如 `{_sw[-1]}`），**OOS/滚动读数以那份报告为准，本表不替它作证**")
    else:
        caveats.append(_base + "；本表**只读这一个 run** —— 未见该策略的 sweep 证据 ⇒ "
                       "样本外/滚动验证**在本表之外未见证明**（要它请跑 `strategy sweep`）")
    if not C:
        caveats.append("没有 BTC 对照（非加密域或取数失败），alpha 只对同池等权")
    if btc_err:
        caveats.append(f"BTC 取数失败：{btc_err}")
    caveats.append("**成本敏感性未测**：加密 5m 域不能用 `strategy stress`（它只支持 day 频），"
                   "要测就用同一策略再跑一次带 `--taker-rate/--maker-rate/--slippage` 的 backtest 对比")
    # 🔴 2026-11-02 修：原来只要 `bars_source.source == "crypto"` 就无条件断言
    #    「加密池是**静态 40 码清单**（不含已下架标的）⇒ 有存活偏差」—— 40 是写死的旧数，
    #    11-01 R3/R4 实际是 58 只；且若宇宙来自 `pool:<名>`（pit=true）这句就是纯假话。
    #    现改为从 `run.json.pool.members` 读实际宇宙（source/pit/n），只在 `pit=false` 时说存活偏差。
    if str(bs.get("source") or "") == "crypto":
        _uni, _bias = _universe_desc(rj)
        # 产物里没有 pool 块（老 run）⇒ 退化成"清单未记录"，**不编造只数**、也不假装已判过
        caveats.append(_uni or (
            "宇宙清单**未记录**在本 run 的 `run.json.pool` 里（老产物）⇒ "
            "是否含已下架标的**无法从产物判定**，存活偏差存疑"))
        _ = _bias
    if bs.get("partial_tail_excluded"):
        caveats.append(f"数据水位 {bs.get('time_max')}；未收尾的最后一根 bar 已按 "
                       f"{bs.get('partial_tail_cut')} 截掉")
    if n_refs_fail and len(checks["alpha"]["by_ref"]) > 1:
        caveats.append("alpha 在**部分基准**上不过线（见 checks.alpha.by_ref）—— "
                       "老板口径要求写明对哪个基准，换基准读数会变")
    # 显著性：老板的线只比**数值**，不比显著性 ⇒ 必须把这句同屏说出来，别让人把
    # "alpha 35%、t=1.3" 读成"确定有 35% 的 alpha"（独立 oracle 复核时点出的同一件事）。
    weak = [(k, v) for k, v in checks["alpha"]["by_ref"].items()
            if v.get("t") is not None and abs(v["t"]) < 2.0]
    if weak:
        detail = "、".join(f"对{k} t={v['t']:.2f}" for k, v in weak)
        caveats.append(f"**alpha 不显著**（{detail}，|t|<2 ≈ 5% 水平不显著）：{len(days)} 天样本"
                       f"不足以在统计上与运气区分。老板的合格线只比数值（≥{ALPHA_MIN*100:.2f}%），"
                       f"不含显著性 —— 要下「有 alpha」的结论，得靠更长窗口或 OOS（`sweep`）")
    caveats.append("**基准选型会影响 alpha 读数**：本表 alpha 对 `pool_equal_weight`（buy&hold 曲线）；"
                   "产物里另有 `pool_equal_weight_daily`（逐 bar 再平衡）与 `_daily_true`（真日度），"
                   "三者收益差 3~6pp 且**跨 run 不可互换**（2026-10-16 口径变更条）")
    # 空 run 守卫（2026-10-31 实测 ETF/ashare 老 run 撞到）：0 成交 + 权益全程不变 ⇒ 读数没有
    # 经济含义（`window_perf` 会诚实地报 0.00%），必须显式说出来，否则"不合格"会被误读成"策略差"。
    _eq_vals = [v for _, v in eq]
    if (int(stats.get("trades") or 0) == 0) or (max(_eq_vals) == min(_eq_vals)):
        caveats.append("**空 run**：成交 0 笔 / 权益全程不变 ⇒ 这份读数没有经济含义"
                       "（先查漏斗与拒单 reason，再谈绩效）")
    # 集中度/末日：把"反方证据"变成判据句（老板认可的那份实战交付就是靠这两条把"合格"拉回地面）
    if concentration["top5_over_total"]:
        caveats.append(f"**收益集中在少数几天**：最好的 5 天合计 {concentration['top5_sum_pp']:+.2f}pp"
                       f" > 全期 {_cum(S)*100:+.2f}% ⇒ 结论对少数右尾高度敏感"
                       f"（最好一天 {concentration['best_day']['date']} "
                       f"{concentration['best_day']['ret']*100:+.2f}%）")
    if (concentration["last_day_share_of_total"] is not None
            and abs(concentration["last_day_share_of_total"]) > 0.2):
        caveats.append(f"**末日敏感**：最后一天（{concentration['last_day']['date']}）"
                       f"{concentration['last_day']['ret']*100:+.2f}%，占全期收益 "
                       f"{concentration['last_day_share_of_total']*100:.0f}% ⇒ 换一天收尾读数会变")

    return {
        "run": {
            "dir": raw["dir"],
            "strategy": m.get("strategy_file") or rj.get("strategy"),
            "strategy_name": (m.get("strategy_name") or m.get("strategy_stem")
                              or os.path.splitext(str(rj.get("strategy") or ""))[0]
                              or Path(raw["dir"]).name),
            "strategy_sha256": rj.get("strategy_sha256"),
            "mode": rj.get("mode"),
            "bars": m.get("bars"),
            "fill_mode": rj.get("fill_mode"),
            "capital": capital,
            "days": len(days), "first_day": days[0], "last_day": days[-1],
            "annual_days": ann,
            # 水位兜底：A 股/ETF 的 bars_source 没有 time_max，只有 data_version（数据版本日）；
            # 期货/加密有 time_max（最后一根 bar）。两者都要报，别让交付里出现空白。
            "watermark": bs.get("time_max") or bs.get("data_version"),
            "watermark_kind": ("time_max" if bs.get("time_max") else
                               ("data_version" if bs.get("data_version") else None)),
            "signal_seconds": m.get("signal_seconds"),
            # 保证金模式（2026-11-02 交易口径统一 P4）：回测只建模**逐仓**，交付必须写明 ——
            # 否则读者会默认"回测强平读数 = 实盘预期"（缺陷单 20261102-01 验收项④）。
            # A 股/期货没有 crypto.book ⇒ 给 None（不编数）。
            "margin_mode": ((m.get("crypto") or {}).get("book") or {}).get("margin_mode"),
        },
        "perf_window": dict(wp),
        "perf_daily": strat,
        "drawdown": dd,
        "benchmarks": benchmarks,
        "benchmarks_artifact": bench_artifact,
        "ols": ols,
        "monthly": monthly_ret,
        "quarterly": q_out,
        "concentration": concentration,
        "costs": costs,
        "lines": checks,
        "verdict": verdict,
        "caveats": caveats,
    }


def render_markdown(v: dict) -> str:
    """一页交付报告（markdown）。口径数字全部来自 `compute()`，不在这里重算。"""
    r, wp, pd_, dd = v["run"], v["perf_window"], v["perf_daily"], v["drawdown"]
    bc, ln, cs = v["benchmarks"], v["lines"], v["costs"]

    def pct(x: float | None, nd: int = 2) -> str:
        return "—" if x is None else f"{x * 100:+.{nd}f}%"

    def num(x: float | None, nd: int = 3) -> str:
        return "—" if x is None else f"{x:.{nd}f}"

    L: list[str] = []
    L.append(f"# 回测交付读数 · {r.get('strategy_name')}")
    L.append("")
    L.append(f"- 结论（老板三条线）：**{v['verdict']}** — 夏普 {num(wp.get('sharpe'))}"
             f"{'✓' if ln['sharpe']['pass'] else '✗'} / MDD {pct(-abs(wp.get('max_drawdown') or 0))}"
             f"{'✓' if ln['mdd']['pass'] else '✗'} / alpha "
             + " · ".join(f"对{k} {pct(x['value'])}{'✓' if x['pass'] else '✗'}"
                          for k, x in ln["alpha"]["by_ref"].items()))
    L.append("")
    L.append("## 口径四件（缺一件就不可复现）")
    L.append("")
    L.append(f"- 窗口：{r['first_day']} → {r['last_day']}（{r['days']} 个交易日）")
    L.append(f"- 数据水位：{r.get('watermark')}"
             f"（{r.get('watermark_kind') or '未记录'}）")
    L.append(f"- 成本/资金费：taker {cs.get('taker_rate')} / maker {cs.get('maker_rate')} / "
             f"slippage {cs.get('slippage')} / exit_fill {cs.get('exit_fill')} / "
             f"funding {cs.get('funding_mode')}（{cs.get('funding_net_label')} "
             f"{num(abs(cs.get('funding_net_usdt') or 0.0), 1)}；`funding_paid` 正=净支出/负=净收）")
    L.append(f"- 策略指纹：`{str(r.get('strategy_sha256'))[:16]}…`"
             f"（{r.get('strategy')}）；信号耗时 {r.get('signal_seconds')}s")
    _mm = r.get("margin_mode")
    if _mm:
        L.append(f"- 保证金模式：**{_mm}**（逐仓 = 每个标的独立保证金；回测引擎只建模这一种，"
                 f"实盘必须显式设成同一模式，否则强平/亏损读数是两个形状）")
    L.append("")
    L.append("## 绩效（窗口口径 `window_perf`）")
    L.append("")
    L.append("| 总收益 | 年化(算术/几何) | 夏普 | MDD | 日波动 |")
    L.append("|--:|:--|--:|--:|--:|")
    L.append(f"| {pct(wp.get('total_return'))} | {pct(wp.get('annualized_arith'))} / "
             f"{pct(wp.get('annualized_geom'))} | **{num(wp.get('sharpe'))}** | "
             f"{pct(-abs(wp.get('max_drawdown') or 0))} | {pct(wp.get('daily_vol'))} |")
    L.append("")
    L.append(f"- 回撤区间（equity 曲线复算）：{dd['peak']} → {dd['trough']}"
             f"（{pct(-dd['mdd'])}），修复 {dd.get('recover') or '未修复'}")
    L.append("")
    L.append("## 同期基准 + 超额（numeric）")
    L.append("")
    L.append("| 基准 | 收益(全窗) | 收益(同基期) | 超额(同基期) | 超额(日收益和) | beta | beta 中性化 alpha(年化) | t | IR |")
    L.append("|:--|--:|--:|--:|--:|--:|--:|--:|--:|")
    for k, b in bc.items():
        L.append(f"| {k} | {pct(b['total'])} | {pct(b['total_same_basis'])} | "
                 f"{b['excess_window_pp']:+.2f}pp | {b['excess_daily_sum_pp']:+.2f}pp | "
                 f"{b['beta_of_strat']:.3f} | {pct(b['alpha_ann_beta_neutral'])} | "
                 f"{b['alpha_t']:.2f} | {b['ir']:.2f} |")
    L.append("")
    L.append(f"> 同基期 = 两侧都以**权益首点为锚、剔掉首日收益**（策略 {pct(v['perf_window'].get('total_return'))}，"
             f"= `window_perf` 口径）。**「超额(同基期)」是交付口径**；「日收益和」= Σ(rs−rb)（与现场手写脚本"
             f"一致）；另 `excess_artifact_pp = window_perf − benchmarks.*` 是**混基期**（偏差 = 首日两侧收益之差），"
             f"只作对照、不当判据。")
    L.append("")
    L.append("## 分解（看是否靠某一段撑起来）")
    L.append("")
    L.append("| 季度 | 天数 | 策略 | 同池 | BTC | 夏普 |")
    L.append("|:--|--:|--:|--:|--:|--:|")
    for q, x in v["quarterly"].items():
        L.append(f"| {q} | {x['n']} | {pct(x['strat'])} | {pct(x['pool'])} | {pct(x['btc'])} | "
                 f"{num(x['sharpe'], 2)} |")
    L.append("")
    L.append("月度：" + " · ".join(f"{k} {pct(val)}" for k, val in v["monthly"].items()))
    L.append("")
    cc = v.get("concentration") or {}
    if cc:
        L.append("## 反方证据（自动算：别把运气当能力）")
        L.append("")
        L.append(f"- 最好一天 {cc['best_day']['date']} {pct(cc['best_day']['ret'])}；"
                 f"最差一天 {cc['worst_day']['date']} {pct(cc['worst_day']['ret'])}；"
                 f"正收益日占比 {pct(cc['positive_day_ratio'], 1)}")
        L.append(f"- 最好的 5 天合计 **{cc['top5_sum_pp']:+.2f}pp**"
                 + ("（**> 全期收益** ⇒ 结论对少数右尾高度敏感）" if cc["top5_over_total"] else "")
                 + "：" + " · ".join(f"{t['date']} {pct(t['ret'])}" for t in cc["top5"]))
        if cc.get("last_day_share_of_total") is not None:
            L.append(f"- 末日敏感：最后一天 {cc['last_day']['date']} {pct(cc['last_day']['ret'])}，"
                     f"占全期收益 {pct(cc['last_day_share_of_total'], 0)}；"
                     f"剔除该日后全期 {pct(cc['total_excl_last_day'])}")
        L.append("")
    L.append("## 成本与摩擦")
    L.append("")
    L.append(f"- 累计手续费 {num(cs.get('total_fees'), 0)}（占初始资金 {pct(cs.get('fees_pct_capital'))}）"
             f"；资金费 **{cs.get('funding_net_label')}** "
             f"{num(abs(cs.get('funding_net_usdt') or 0.0), 0)}"
             f"（占初始资金 {pct(abs(cs.get('funding_net_pct_capital') or 0.0))}，"
             f"`funding_paid` 正=净支出/负=净收）")
    L.append(f"- 成交 {cs.get('trades')} 笔 / 胜率 {pct(cs.get('win_rate'), 1)} / 拒单 {cs.get('rejects')}")
    L.append("")
    L.append("## 没验证的（别当成已验证）")
    L.append("")
    for c in v["caveats"]:
        L.append(f"- {c}")
    L.append("")
    L.append(f"> 生成：`python -m strategy verdict --run {r['dir']}`（只读产物，不重跑）")
    L.append("")
    return "\n".join(L)
