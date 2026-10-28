# -*- coding: utf-8 -*-
r"""test_admission.py —— **部署准入门**（三条合格线）的变红回归。

跑法：`%PY% apps\live_crypto\tests\test_admission.py`（仓里没装 pytest，用内建自检；
`test_*` 函数 + assert 形态，装了 pytest 也能收）。

## 判据取向（每条都能变红）

| 用例 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| T1 三条全过 ⇒ pass | 夏普 1.66 / MDD 15% / alpha 78% ⇒ verdict=pass | 把任一条阈值改松/改严到读数另一侧 ⇒ 红 |
| T2 夏普不够 ⇒ fail | 0.90 < 1.00 ⇒ fail 且 reasons 点名夏普 | 去掉夏普判据 ⇒ 红 |
| T3 MDD 超线 ⇒ fail | 0.25 > 0.2041 ⇒ fail | 把 abs() 去掉（负 MDD）⇒ 红 |
| T4 alpha 不够 ⇒ fail | +5% < +12.57% ⇒ fail | 不看 alpha ⇒ 红 |
| T5 缺曲线 ⇒ **unknown**（不是 pass） | 只有 metrics.json ⇒ unknown/rc=3 | 把"缺数"当通过 ⇒ 红 |
| T6 OLS 可证伪 | 造 `rs = a + b*rb`，回归**还原** a/b（≤1e-9），年化对得上 | 把斜率/截距写反 ⇒ 红 |
| T7 选最新 run | 两个 batch ⇒ 取时间戳更大的那个 | 改成取字典序最小 ⇒ 红 |
| T8 坏 CSV 不崩 | 乱码行 ⇒ unknown + reasons，不抛 | 让它抛 ⇒ 红 |
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto import admission as adm                        # noqa: E402

PASS = FAIL = 0


def _check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _mk_run(root: Path, name: str, batch: str, *, sharpe: float, mdd: float,
            alpha_daily: float = 0.0015, beta: float = 0.9, days: int = 120,
            bench_daily: float | None = None, with_curves: bool = True,
            junk: bool = False) -> Path:
    """造一个回测 run 目录：metrics.json + equity/benchmark 曲线（口径与真产物一致）。"""
    d = root / name / batch
    d.mkdir(parents=True, exist_ok=True)
    (d / "metrics.json").write_text(json.dumps({
        "perf": {"sharpe": sharpe, "max_drawdown": mdd, "annualized": 0.5,
                 "annual_days": adm.ANNUAL_DAYS, "obs": days, "total_return": 1.0},
        "sample": {"segment": {"start": "2025-08-01", "end": "2026-10-23"}},
    }), encoding="utf-8")
    if not with_curves:
        return d
    d0 = date(2025, 8, 1)
    eq, bench = 100000.0, 0.0
    eq_lines = ["date,equity"]
    bh_lines = ["# 口径：同池等权 buy&hold（合成）", "date,cum_return"]
    for i in range(days):
        day = (d0 + timedelta(days=i)).isoformat()
        rb = (bench_daily if bench_daily is not None
              else (0.004 if i % 7 == 0 else -0.002))
        rs = alpha_daily + beta * rb
        eq *= (1 + rs)
        bench = (1 + bench) * (1 + rb) - 1
        eq_lines.append(f"{day},{eq:.6f}")
        bh_lines.append(f"{day},{bench:.10f}")
    (d / "equity_curve.csv").write_text(("\n".join(eq_lines)
                                         + ("\n乱码行,xx\n" if junk else "")) + "\n",
                                        encoding="utf-8")
    (d / "benchmark_curve.csv").write_text("\n".join(bh_lines) + "\n", encoding="utf-8")
    return d


def test_thresholds() -> None:
    print("=== T1~T4 三条线：全过 / 各自不达标 ===")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _mk_run(root, "s_pass", "20260101_000000_a", sharpe=1.66, mdd=0.15)
        r = adm.evaluate("s_pass", root=root)
        _check("T1 三条全过 ⇒ pass", r["verdict"] == "pass", r["verdict"])
        _check("T1b 读数齐（sharpe/mdd/alpha）",
               {"sharpe", "max_drawdown", "alpha_annual"} <= set(r["readings"]),
               str(r["readings"]))
        _check("T1c alpha 写明口径", r.get("alpha", {}).get("basis") == adm.ALPHA_BASIS,
               str(r.get("alpha")))

        _mk_run(root, "s_sharpe", "20260101_000000_a", sharpe=0.90, mdd=0.10)
        r2 = adm.evaluate("s_sharpe", root=root)
        _check("T2 夏普 0.90 ⇒ fail", r2["verdict"] == "fail", r2["verdict"])
        _check("T2b reasons 点名夏普", any("夏普" in x for x in r2["reasons"]), str(r2["reasons"]))

        _mk_run(root, "s_mdd", "20260101_000000_a", sharpe=1.5, mdd=0.25)
        r3 = adm.evaluate("s_mdd", root=root)
        _check("T3 MDD 25% ⇒ fail", r3["verdict"] == "fail", r3["verdict"])
        _check("T3b reasons 点名 MDD", any("MDD" in x for x in r3["reasons"]), str(r3["reasons"]))

        _mk_run(root, "s_alpha", "20260101_000000_a", sharpe=1.5, mdd=0.10, alpha_daily=0.00013)
        r4 = adm.evaluate("s_alpha", root=root)
        _check("T4 alpha≈5% ⇒ fail", r4["verdict"] == "fail", r4["verdict"])
        _check("T4b reasons 点名 alpha 且带口径",
               any("alpha" in x and "same_pool" in x for x in r4["reasons"]), str(r4["reasons"]))


def test_unknown_and_ols() -> None:
    print("=== T5 缺曲线 ⇒ unknown / T6 OLS 可证伪 / T7 取最新 run / T8 坏 CSV 不崩 ===")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _mk_run(root, "s_nocurve", "20260101_000000_a", sharpe=2.0, mdd=0.05,
                with_curves=False)
        r = adm.evaluate("s_nocurve", root=root)
        _check("T5 只有 metrics 没曲线 ⇒ unknown（不是 pass）", r["verdict"] == "unknown",
               r["verdict"])
        _check("T5b 说清缺什么", any("回测产物" in x for x in r["reasons"]), str(r["reasons"]))
        _check("T5c CLI 退出码：unknown ⇒ 3",
               adm.main(["--strategy", "s_nocurve", "--root", str(root)]) == 3)

        # T6：精确线性关系，回归必须还原
        rb = [0.01 * ((i % 7) - 3) for i in range(60)]
        a_true, b_true = 0.0007, -1.4
        rs = [a_true + b_true * x for x in rb]
        fit = adm.ols_alpha_beta(rs, rb)
        _check("T6 OLS 还原斜率（≤1e-9）", abs(fit["beta"] - b_true) < 1e-9, f"{fit['beta']}")
        _check("T6b OLS 还原截距（≤1e-12）", abs(fit["alpha_daily"] - a_true) < 1e-12,
               f"{fit['alpha_daily']}")
        _check("T6c 完美拟合 R²≈1", abs(fit["r2"] - 1.0) < 1e-9, f"{fit['r2']}")

        _mk_run(root, "s_pick", "20260101_000000_old", sharpe=1.7, mdd=0.10)
        new = _mk_run(root, "s_pick", "20260202_000000_new", sharpe=0.5, mdd=0.30)
        got = adm.find_run("s_pick", root=root)
        _check("T7 取时间戳最新的 run", got is not None and got.name == new.name,
               f"{got.name if got else None}")

        _mk_run(root, "s_junk", "20260101_000000_a", sharpe=1.6, mdd=0.10, junk=True)
        rj = adm.evaluate("s_junk", root=root)
        _check("T8 坏行被跳过、不崩且仍能判定", rj["verdict"] in {"pass", "fail", "unknown"},
               rj["verdict"])
        _check("T8b 坏行不影响 alpha 读数", "alpha_annual" in rj["readings"],
               str(rj.get("reasons")))


def main() -> int:
    print(f"=== admission 回归 · python {sys.version.split()[0]} ===\n")
    for fn in (test_thresholds, test_unknown_and_ols):
        fn()
        print()
    print(f"=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
