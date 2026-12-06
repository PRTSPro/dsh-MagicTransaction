# -*- coding: utf-8 -*-
r"""admission.py —— 部署准入门：把"研究通过"变成**机械判据**（老板三条合格线）。

## 0. 判什么（正本：`报告\回测\crypto_funding_neutral\基准与合格线_20261016.md`）

| 判据 | 数值 | 取数 |
|:--|--:|:--|
| **(b1) 夏普** | `≥ 1.00` | 回测 `metrics.json` 的 `perf.sharpe` |
| **(b2) MDD** | `≥ −20.41%` = `max_drawdown ≤ 0.2041` | `perf.max_drawdown` |
| **(c) beta 中性化年化** | `≥ +12.57%` | **本模块从 `equity_curve.csv` × `benchmark_curve.csv` 现算**（OLS 截距年化） |

**为什么 (c) 要现算**：回测产物里只有裸年化（含 beta），而三条线要的是**剥掉 beta 之后的超额**；
`metrics.json` 没有 alpha 字段（2026-10-28 实测键集）⇒ 不现算就只能"看裸收益"，那恰好是被否决的口径
（"不用总收益当基准 —— 它会奖励多加 beta"）。

**alpha 口径必须写明**：本模块用 run 自带的 `benchmark_curve.csv`（**同池等权 buy&hold**），
结果里写 `alpha_basis="same_pool_equal_weight"`；**不写口径的 alpha 不算数**。

## 1. 三态，不是二态

* `pass` —— 三条全过；
* `fail` —— 有读数且不达标（逐条给数字）；
* `unknown` —— **取不到数**（没跑过回测 / 缺曲线 / 曲线对不上日期）。
  🔴 `unknown` **一律按不通过处理**（fail-closed）：把"没证据"当"过了"正是这套系统要防的；
  真要越过，用部署命令的 `--force`，并把 `unknown` 的原因写进活跃指针的 `waiver`。

## 2. 用法

```bash
cd E:\A-data\apps                                                    # ⚠️ 必须在 apps 下（否则 No module named live_crypto）
%PY% -m live_crypto.admission --strategy crypto_magic_r1_b --json   # 判一支
%PY% -m live_crypto.admission --strategy crypto_magic_r1_b          # 人读
```

退出码：`0` pass ｜ `1` fail ｜ `3` unknown ｜ `2` bad_args。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date
from pathlib import Path
from typing import Any

try:                                       # GBK 控制台不炸（项目铁律 14）
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:                          # pragma: no cover
    pass

#: 三条合格线（老板 2026-10-16 定；改数值要回正本文件改，别在这里悄悄改）
THRESHOLDS = {
    "sharpe": 1.00,        # (b1)
    "max_drawdown": 0.2041,  # (b2) 取绝对值：≤ 20.41%
    "alpha": 0.1257,       # (c) beta 中性化后年化
}
ANNUAL_DAYS = 365.0        # 与 `metrics.json.perf.annual_days` 同口径（加密 7×24）
ALPHA_BASIS = "same_pool_equal_weight"   # benchmark_curve.csv 的口径（见该文件头注释）
#: `ALPHA_BASIS` 对应的 `metrics.json.benchmarks` 键（自洽校验要钉它，见 `_cross_check_bench`）
BENCH_KEY = "pool_equal_weight"
CROSS_CHECK_TOL = 1e-3                   # 末值同源时应 ~1e-6；半分点留给浮点/四舍五入

#: 实盘**唯一可实现**的平仓成交形态。`maker` / `maker_no_slip` 都是反事实（挂单必成交、
#: 无逆向选择未建模）⇒ 只能做研究读数、**不得作为部署证据**（Javes 2026-12-06 定义，
#: 登记见 `.agents\docs\加密口径代数登记.md` §5.1）。
#: 🔴 为什么这条要进准入：`strategy_sha256` 只绑**策略文件字节**，不绑 params / costs ——
#: 实测同 sha、同 1782 天窗口、同 params，只把 slippage 0.0005→0.003（6 倍），
#: MDD 就从 17.90%（PASS）变 21.90%（FAIL）；反过来把成本调乐观就能让不合格的过线。
ALLOWED_EXIT_FILL = ("taker",)


def _repo_root() -> Path:
    """仓库根：`ADATA_ROOT` 或从本文件位置推（不写盘符，禁止硬编码路径）。"""
    import os
    env = (os.environ.get("ADATA_ROOT") or "").strip()
    return Path(env) if env else Path(__file__).resolve().parents[2]


def report_root() -> Path:
    return _repo_root() / "报告" / "回测"


# ────────────────────────────── 取数 ──────────────────────────────

def sha256_of(path: Any) -> str:
    """文件字节指纹（策略文件 / 回测产物里的 `strategy_sha256` **同一算法**）。"""
    import hashlib

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _run_sha(run_dir: Path) -> str | None:
    """读某个回测 run 的 `run.json.strategy_sha256`（读不出 ⇒ None，**不猜**）。"""
    try:
        d = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    v = str(d.get("strategy_sha256") or "").strip()
    return v or None


def _run_meta(run_dir: Path) -> dict:
    """`run.json` 全文（读不出 ⇒ `{}`，不猜）。成本口径与市场判定的权威来源。"""
    try:
        d = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _deep_get(obj: Any, path: tuple[str, ...]) -> Any:
    cur = obj
    for k in path:
        if not isinstance(cur, dict) or k not in cur:
            return None
        cur = cur[k]
    return cur


def cost_caliber(run_dir: Path, metrics: dict) -> dict:
    """这条回测证据的**成本口径**是否实盘可实现（判 `costs.crypto.exit_fill`）。

    🔴 为什么这条要进准入（Leader 2026-12-06 令，落 DEF 的登记语义）：`strategy_sha256`
    只绑策略文件字节，**不绑 params / costs**。实测同 sha、同 1782 天窗口、同 params，
    只把 slippage 0.0005→0.003（6 倍），MDD 就从 17.90%（PASS）变 21.90%（FAIL）——
    反过来说**把成本调乐观就能让不合格的过线**。`exit_fill=maker/maker_no_slip` 正是这条路。

    返回 `{applicable, value, ok, detail}`：
    * `applicable=False` —— 非加密 run（没有 crypto 成本块）⇒ 本判据不适用，不进 `checks`；
    * 加密 run 只认 `ALLOWED_EXIT_FILL`（`taker`）。**字段缺席也算不通过**（fail-closed）：
      早期引擎版本没有成本溯源字段 ⇒ 无法证明它是实盘可实现的形态，
      "没记录" 不能当 "没问题"（与本模块 `unknown ⇒ 不通过` 同一口径）。
    """
    meta = _run_meta(run_dir)
    crypto = _deep_get(meta, ("costs", "crypto"))
    if not isinstance(crypto, dict):
        crypto = _deep_get(metrics, ("run", "costs", "crypto"))
    if not isinstance(crypto, dict):
        crypto = _deep_get(metrics, ("crypto", "costs"))
    bars = str(meta.get("bars") or "")
    is_crypto = isinstance(crypto, dict) or (
        "." in bars and bars.split(".")[1] == "crypto")
    if not is_crypto:
        return {"applicable": False, "value": None, "ok": True,
                "detail": "非加密回测（无 crypto 成本块）⇒ 成本口径判据不适用"}

    val = crypto.get("exit_fill") if isinstance(crypto, dict) else None
    if not val:
        val = (_deep_get(metrics, ("run", "costs", "crypto", "exit_fill"))
               or _deep_get(metrics, ("crypto", "costs", "exit_fill")))
    val = str(val).strip() if val else ""
    allowed = "/".join(ALLOWED_EXIT_FILL)
    if val in ALLOWED_EXIT_FILL:
        return {"applicable": True, "value": val, "ok": True,
                "detail": f"exit_fill={val}（实盘可实现的成交形态）"}
    if val:
        return {"applicable": True, "value": val, "ok": False,
                "detail": (f"成本口径 exit_fill={val} 不是实盘可实现的形态（只允许 {allowed}）"
                           f" —— maker / maker_no_slip 是反事实（挂单必成交、无逆向选择未建模），"
                           f"只能作研究读数，不得作为部署证据")}
    return {"applicable": True, "value": None, "ok": False,
            "detail": (f"该 run 未记录 costs.crypto.exit_fill（早于成本溯源字段的引擎版本）"
                       f"⇒ 无法证明是实盘可实现的 {allowed}，按 fail-closed 拒；"
                       f"用当前引擎按同一参数重跑一次即可")}


def find_run(strategy: str, *, root: Path | None = None,
             strategy_sha: str | None = None) -> Path | None:
    """找该策略**最近一次有完整产物**的回测 run（`metrics.json` + 两条曲线都在）。

    为什么不取 `_sweep/`：sweep 的 run 目录只留 `metrics.json` + `decisions.parquet`
    （2026-10-28 实测），**没有曲线** ⇒ 算不出 alpha。宁可用全尺寸 run，也不拿缺曲线的目录凑。

    🔴 `strategy_sha`（DEF-20261028-09，2026-11-01）：给了就**只认 `run.json.strategy_sha256`
    与之相等**的 run。原来只按策略**名字**取最新的，于是「改了策略文件但没重跑回测」⇒
    G2 拿**上一版**的收益读数给**这一版**放行（实测：实盘跑 0.30 权重，准入证据是 0.45 那版的
    夏普 1.66 / alpha +86.7%）—— 被测量的对象不是被部署的对象，证据链断在最关键的一环。
    """
    base = (root or report_root()) / str(strategy)
    if not base.is_dir():
        return None
    cands = [d for d in base.iterdir()
             if d.is_dir() and not d.name.startswith("_")
             and (d / "metrics.json").is_file()
             and (d / "equity_curve.csv").is_file()
             and (d / "benchmark_curve.csv").is_file()]
    if strategy_sha:
        cands = [d for d in cands if _run_sha(d) == strategy_sha]
    return max(cands, key=lambda d: d.name) if cands else None


def _sha_census(strategy: str, *, root: Path | None = None, limit: int = 5) -> list[dict]:
    """该策略**有过**哪些版本的准入证据（诊断用：让"不是这一版"能被点名，而不是只说"没有"）。"""
    base = (root or report_root()) / str(strategy)
    if not base.is_dir():
        return []
    out: list[dict] = []
    cands = sorted((d for d in base.iterdir()
                    if d.is_dir() and not d.name.startswith("_")
                    and (d / "metrics.json").is_file()),
                   key=lambda d: d.name, reverse=True)[:limit]
    for d in cands:
        sha = _run_sha(d)
        out.append({"run": d.name, "strategy_sha256": sha,
                    "sha8": (sha[:8] if sha else None)})
    return out


def _read_series(csv_path: Path, col: str | None = None) -> list[tuple[str, float]]:
    """读 `date,value` 两列 CSV（跳过 `#` 注释行；首行**只在看起来不像数字时**当表头）。"""
    out: list[tuple[str, float]] = []
    with open(csv_path, "r", encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = [p.strip() for p in s.split(",")]
            if len(parts) < 2:
                continue
            try:
                out.append((parts[0], float(parts[1])))
            except ValueError:
                continue                     # 表头/脏行：跳过（不是"静默丢数据"，后面还有一致性校验）
    return out


def _daily_levels(series: list[tuple[str, float]], *, cumulative: bool) -> dict[str, float]:
    """`[(date, value)]` → `{date: 当日末值}`（同一日期多行 ⇒ **取最后一行**）。

    🔴 **必须按日归并再两两相除**（2026-10-28 验收抓到的真 bug）：
    `benchmark_curve.csv` 自述是**按 bar 出行**（实测 288 行/日、129,312 行/449 天），
    若逐行 `level_t / level_{t-1}`，同一日期会被后面覆盖 ⇒ 每天留下的是**当日最后一根 bar 的收益**
    （实测 sd 0.097%/日 vs 真日收益 4.37%/日，差 45 倍）⇒ alpha 读数整体失真
    （纯 beta 策略在 329 个 120 天窗里有 10.9% 被误判"超额达标"）。
    """
    out: dict[str, float] = {}
    for d, v in series:
        out[str(d)[:10]] = (1.0 + v) if cumulative else v
    return out


def _daily_returns(series: list[tuple[str, float]], *, cumulative: bool) -> dict[str, float]:
    """`[(date, value)]` → `{date: 日收益}`（**先按日取末值，再相邻两日相除**）。"""
    lv = _daily_levels(series, cumulative=cumulative)
    ds = sorted(lv)
    out: dict[str, float] = {}
    for prev, cur in zip(ds, ds[1:]):
        if lv[prev]:
            out[cur] = lv[cur] / lv[prev] - 1.0
    return out


def ols_alpha_beta(rs: list[float], rb: list[float]) -> dict:
    """`rs = a + b*rb` 的最小二乘；返回 `{alpha_daily, beta, r2, n}`（纯算术，无第三方依赖）。"""
    n = len(rs)
    if n < 3 or n != len(rb):
        raise ValueError(f"样本不足：n={n}")
    mb = sum(rb) / n
    ms = sum(rs) / n
    sxx = sum((x - mb) ** 2 for x in rb)
    if sxx <= 0:
        raise ValueError("基准收益方差为 0 ⇒ 无法回归")
    sxy = sum((x - mb) * (y - ms) for x, y in zip(rb, rs))
    b = sxy / sxx
    a = ms - b * mb
    ss_tot = sum((y - ms) ** 2 for y in rs)
    resid = [y - (a + b * x) for x, y in zip(rb, rs)]
    ss_res = sum(e * e for e in resid)
    return {"alpha_daily": a, "beta": b, "r2": (1 - ss_res / ss_tot) if ss_tot > 0 else 0.0,
            "n": n}


def compute_alpha(equity_csv: Path, bench_csv: Path) -> dict:
    """`equity_curve.csv` × `benchmark_curve.csv` ⇒ **beta 中性化年化 alpha**（对同池等权）。"""
    eq = _daily_returns(_read_series(equity_csv), cumulative=False)
    bh = _daily_returns(_read_series(bench_csv), cumulative=True)
    dates = sorted(set(eq) & set(bh))
    if len(dates) < 30:
        raise ValueError(f"对齐后只有 {len(dates)} 天（<30）⇒ 不可判")
    fit = ols_alpha_beta([eq[d] for d in dates], [bh[d] for d in dates])
    a_d = float(fit["alpha_daily"])
    lv = _daily_levels(_read_series(bench_csv), cumulative=True)
    curve_end = float(lv[sorted(lv)[-1]]) - 1.0 if lv else float("nan")
    return {"alpha_annual": (1.0 + a_d) ** ANNUAL_DAYS - 1.0,
            "alpha_daily": a_d, "beta": float(fit["beta"]), "r2": float(fit["r2"]),
            "n_days": len(dates), "basis": ALPHA_BASIS,
            "window": [dates[0], dates[-1]], "curve_end_return": curve_end}


def _cross_check_bench(alpha: dict, metrics: dict) -> dict:
    """自洽校验：从曲线还原出的**区间末累计收益**要对得上 `metrics.json.benchmarks` 的某个口径。

    为什么必须做：这条链最容易出的错是"曲线口径理解错"（2026-10-28 就踩过 —— 把 bar 级曲线
    当日频逐行相减）。有这条校验，口径读错会**当场变 unknown**，而不是给出一个漂亮但错的 alpha。
    """
    end = float(alpha.get("curve_end_return") or 0.0)
    bms = (metrics or {}).get("benchmarks") or {}
    if not bms:
        return {"ok": None, "detail": "metrics.json 没有 benchmarks 段 ⇒ 无法自洽校验"}
    # ① 先钉口径：只跟 `ALPHA_BASIS` 对应的那个键比（"与任一键最小差"验不出用了哪个口径）
    pinned = bms.get(BENCH_KEY)
    if isinstance(pinned, dict) and pinned.get("return") is not None:
        d = abs(float(pinned["return"]) - end)
        ok = d <= CROSS_CHECK_TOL
        return {"ok": ok, "matched": BENCH_KEY, "pinned": True, "delta": round(d, 8),
                "curve_end": round(end, 6), "benchmarks": {k: v.get("return")
                                                            for k, v in bms.items()
                                                            if isinstance(v, dict)},
                "detail": (f"曲线末值 {end:+.6f} ≈ benchmarks.{BENCH_KEY}（Δ{d:.2e}）"
                           if ok else
                           f"曲线末值 {end:+.6f} ≠ benchmarks.{BENCH_KEY} "
                           f"({float(pinned['return']):+.6f}，Δ{d:.4f}) ⇒ 口径读错，alpha 不可信")}
    best, best_d = None, None
    for k, v in bms.items():
        if not isinstance(v, dict) or "return" not in v:
            continue
        try:
            d = abs(float(v["return"]) - end)
        except (TypeError, ValueError):
            continue
        if best_d is None or d < best_d:
            best, best_d = k, d
    if best is None:
        return {"ok": None, "detail": "benchmarks 段里没有可比的 return"}
    ok = best_d is not None and best_d <= CROSS_CHECK_TOL
    return {"ok": ok, "matched": best, "pinned": False, "delta": round(float(best_d or 0.0), 8),
            "curve_end": round(end, 6), "benchmarks": {k: v.get("return") for k, v in bms.items()
                                                       if isinstance(v, dict)},
            "detail": (f"曲线末值 {end:+.4f} ≈ benchmarks.{best}（Δ{best_d:.2e}）" if ok else
                       f"曲线末值 {end:+.4f} 与 benchmarks 最接近的 {best} 差 {best_d:.4f}"
                       f" ⇒ 口径可能读错，alpha 不可信")}


# ────────────────────────────── 判定 ──────────────────────────────

def evaluate(strategy: str, *, root: Path | None = None,
             thresholds: dict | None = None,
             strategy_file: Any = None) -> dict:
    """判一支策略能不能上线 → `{verdict, checks, readings, source, reasons}`。

    🔴 `strategy_file`（DEF-20261028-09）：给**待部署的那份策略文件**，本函数就按它的
    `sha256` 去找**同一版**的回测产物（`run.json.strategy_sha256`）。三种结论：
    * 找到同版证据 ⇒ 照常判三条合格线；
    * 有回测产物但**没有一份是这一版** ⇒ `verdict="fail"`（**被测量的对象不是被部署的对象**）；
    * 一份回测产物都没有 ⇒ `verdict="unknown"`（没证据 ≠ 通过）。
    """
    th = dict(THRESHOLDS if thresholds is None else thresholds)
    file_sha = sha256_of(strategy_file) if strategy_file else None
    run = find_run(strategy, root=root, strategy_sha=file_sha)
    res: dict[str, Any] = {"strategy": strategy, "verdict": "unknown", "checks": {},
                           "readings": {}, "reasons": [],
                           "source": str(run) if run else None,
                           "thresholds": th, "alpha_basis": ALPHA_BASIS,
                           "binding": {"strategy_file": (str(strategy_file) if strategy_file else None),
                                       "file_sha256": file_sha,
                                       "file_sha8": (file_sha[:8] if file_sha else None),
                                       "run_sha256": (_run_sha(run) if run else None),
                                       "match": (None if file_sha is None else bool(run))}}
    if run is None:
        if file_sha:
            census = _sha_census(strategy, root=root)
            have = ", ".join(f"{c['sha8'] or '?'}@{c['run']}" for c in census) or "（无任何回测产物）"
            if census:
                res["verdict"] = "fail"
                res["reasons"].append(
                    f"准入证据**不是待部署这一版**：策略文件 sha256={file_sha[:8]}…，而 "
                    f"`报告\\回测\\{strategy}\\` 里最近几版的 strategy_sha256 是 [{have}]"
                    f" ⇒ 先跑一次本版回测（`报告\\回测\\{strategy}\\<batch>` 需带 metrics.json + "
                    f"equity_curve.csv + benchmark_curve.csv），再部署")
            else:
                res["reasons"].append(
                    f"没有找到可用的回测产物（{report_root() / strategy}/<batch>/ 需同时有 "
                    f"metrics.json + equity_curve.csv + benchmark_curve.csv），"
                    f"策略文件 sha256={file_sha[:8]}…")
            res["evidence_census"] = census
            return res
        res["reasons"].append(f"没有找到可用的回测产物（{report_root() / strategy}/<batch>/ 需同时有 "
                              f"metrics.json + equity_curve.csv + benchmark_curve.csv）")
        return res

    try:
        m = json.loads((run / "metrics.json").read_text(encoding="utf-8"))
        perf = m.get("perf") or (m.get("metrics") or {})
        sharpe = float(perf["sharpe"])
        mdd = abs(float(perf["max_drawdown"]))
        _ann = perf.get("annualized")
        res["readings"].update({"sharpe": sharpe, "max_drawdown": mdd,
                                "annualized": (None if _ann is None else float(_ann)),
                                "period": (m.get("sample") or {}).get("segment")
                                or m.get("period")})
    except Exception as e:                                 # noqa: BLE001
        res["reasons"].append(f"metrics.json 读不出：{type(e).__name__}: {str(e)[:120]}")
        return res

    # 成本口径（DEF 2026-12-06）：证据必须是**实盘可实现**的成交形态，不能拿反事实的 maker 读数上线
    try:
        cal = cost_caliber(run, m)
    except Exception as e:                                 # noqa: BLE001
        cal = {"applicable": True, "value": None, "ok": False,
               "detail": f"成本口径读不出（{type(e).__name__}: {str(e)[:80]}）⇒ fail-closed"}
    res["cost_caliber"] = cal

    try:
        alpha = compute_alpha(run / "equity_curve.csv", run / "benchmark_curve.csv")
        res["readings"]["alpha_annual"] = alpha["alpha_annual"]
        res["alpha"] = alpha
        res["cross_check"] = _cross_check_bench(alpha, m)
        if res["cross_check"].get("ok") is False:
            # 口径读错的 alpha 一律不可信 ⇒ 判 unknown（宁可判不了，也不给漂亮但错的读数）
            res["reasons"].append(f"alpha 口径自洽校验不过：{res['cross_check']['detail']}")
            res["readings"].pop("alpha_annual", None)
    except Exception as e:                                 # noqa: BLE001
        res["reasons"].append(f"alpha 算不出（{type(e).__name__}: {str(e)[:120]}）⇒ 按 unknown 处理")

    ok_sharpe = res["readings"]["sharpe"] >= th["sharpe"]
    ok_mdd = res["readings"]["max_drawdown"] <= th["max_drawdown"]
    checks = {"sharpe": ok_sharpe, "max_drawdown": ok_mdd,
              "alpha": ("alpha_annual" in res["readings"]
                        and res["readings"]["alpha_annual"] >= th["alpha"])}
    # 成本口径：只有加密 run 参与判定（非加密没有 crypto 成本块 ⇒ 不适用、不进 checks）
    if cal.get("applicable"):
        checks["exit_fill"] = bool(cal.get("ok"))
    res["checks"] = checks
    if not ok_sharpe:
        res["reasons"].append(f"夏普 {res['readings']['sharpe']:.4f} < {th['sharpe']:.2f}")
    if not ok_mdd:
        res["reasons"].append(f"MDD −{res['readings']['max_drawdown']:.2%} 差于 "
                              f"−{th['max_drawdown']:.2%}")
    if cal.get("applicable") and not cal.get("ok"):
        res["reasons"].append(cal["detail"])
    if "alpha_annual" in res["readings"]:
        if not res["checks"]["alpha"]:
            res["reasons"].append(f"beta 中性化年化 alpha {res['readings']['alpha_annual']:.2%}"
                                  f" < {th['alpha']:.2%}（口径：{ALPHA_BASIS}）")
        res["verdict"] = "pass" if all(res["checks"].values()) else "fail"
    else:
        res["verdict"] = "unknown"                        # alpha 拿不到 ⇒ 不许判 pass
    return res


# ────────────────────────────── CLI ──────────────────────────────

def _human(r: dict) -> str:
    th = r["thresholds"]
    lines = [f"策略 {r['strategy']} ⇒ {r['verdict'].upper()}",
             f"  取数：{r.get('source') or '（无）'}"]
    rd = r.get("readings") or {}
    if "sharpe" in rd:
        lines.append(f"  (b1) 夏普 {rd['sharpe']:.4f}（需 ≥ {th['sharpe']:.2f}）"
                     f"{'✓' if r['checks'].get('sharpe') else '✗'}")
        lines.append(f"  (b2) MDD  −{rd['max_drawdown']:.2%}（需 ≤ {th['max_drawdown']:.2%}）"
                     f"{'✓' if r['checks'].get('max_drawdown') else '✗'}")
    if "alpha_annual" in rd:
        a = r.get("alpha") or {}
        lines.append(f"  (c)  alpha {rd['alpha_annual']:+.2%}（需 ≥ {th['alpha']:+.2%}）"
                     f"{'✓' if r['checks'].get('alpha') else '✗'}"
                     f"｜口径 {a.get('basis')}｜beta {a.get('beta'):.3f}｜R² {a.get('r2'):.3f}"
                     f"｜{a.get('n_days')} 天 {a.get('window')}")
    else:
        lines.append("  (c)  alpha 拿不到 ⇒ 判 unknown（缺证据不等于过）")
    cal = r.get("cost_caliber") or {}
    if cal.get("applicable"):
        lines.append(f"  (d)  成本口径 exit_fill={cal.get('value') or '未记录'}"
                     f"（只允许 {'/'.join(ALLOWED_EXIT_FILL)}）"
                     f"{'✓' if cal.get('ok') else '✗'}")
    for why in r.get("reasons") or []:
        lines.append(f"  · {why}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.admission",
                                 description="部署准入门：三条合格线（老板 2026-10-16）")
    ap.add_argument("--strategy", required=True, help="策略名（= 报告\\回测\\<name>）")
    ap.add_argument("--strategy-file", default=None,
                    help="待部署的策略文件（给了就按它的 sha256 绑回测产物；DEF-20261028-09）")
    ap.add_argument("--root", default=None, help="报告根（缺省 <repo>\\报告\\回测）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = evaluate(a.strategy, root=Path(a.root) if a.root else None,
                 strategy_file=a.strategy_file)
    print(json.dumps(r, ensure_ascii=False, indent=1, default=str) if a.json else _human(r))
    return {"pass": 0, "fail": 1, "unknown": 3}.get(str(r["verdict"]), 3)


if __name__ == "__main__":
    sys.exit(main())
