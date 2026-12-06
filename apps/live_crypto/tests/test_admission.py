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
| T10 成本口径只认 taker | `exit_fill=maker/maker_no_slip` ⇒ fail；字段缺席 ⇒ fail（fail-closed）；非加密 ⇒ 不适用；把 `maker` 临时写进 `ALLOWED_EXIT_FILL` ⇒ 同一 run 变 pass（证明是这条判据在挡） | 删掉 `cost_caliber` 调用 / 把缺席当通过 ⇒ 红 |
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


def _mk_bar_level_run(root: Path, name: str, *, batch: str = "20260101_000000_a",
                      days: int = 90, bars_per_day: int = 288, alpha_daily: float = 0.0003,
                      beta: float = 0.9, seed: int = 7) -> dict:
    """造一份**bar 级** benchmark 曲线的 run（对真产物形态：288 行/天，见 2026-10-28 验收 D1）。

    真产物 `benchmark_curve.csv` 自述「按 bar 出行、不是日频」，列是**区间首日归一的累计收益**。
    这里的构造：先定一条日频基准收益序列 → 逐日累积成净值 → 在每个交易日内部线性插出 288 个 bar
    （模拟盘中漂移），策略净值按 `rs = alpha + beta*rb` 合成。
    ⇒ 正确实现（先按日取末值再相减）应还原 `alpha_daily` 与 `beta`；旧实现（逐行相减后按日期覆盖）
    会得到"当日最后一根 bar 的收益"，beta 被放大约 √288 倍 ⇒ 断言必红。
    """
    d = root / name / batch
    d.mkdir(parents=True, exist_ok=True)
    rng = 1103515245
    px = seed
    rb_list = []
    for _ in range(days):
        px = (px * rng + 12345) % (2 ** 31)
        rb_list.append(((px / 2 ** 31) - 0.5) * 0.06)      # ±3% 的伪随机日收益（确定性）
    (d / "metrics.json").write_text(json.dumps({
        "perf": {"sharpe": 1.8, "max_drawdown": 0.10, "annualized": 0.4,
                 "annual_days": adm.ANNUAL_DAYS, "obs": days, "total_return": 1.0},
        "sample": {"segment": {"start": "2025-08-01", "end": "2026-10-23"}},
    }), encoding="utf-8")
    d0 = date(2025, 8, 1)
    eq, lvl = 100000.0, 1.0
    eql, bhl = ["date,equity"], ["date,return"]
    for i, rb in enumerate(rb_list):
        day = (d0 + timedelta(days=i)).isoformat()
        eq *= (1 + alpha_daily + beta * rb)
        prev_lvl = lvl
        lvl *= (1 + rb)
        eql.append(f"{day},{eq:.6f}")
        for k in range(1, bars_per_day + 1):                # 盘中线性插值（bar 级出行）
            frac = k / bars_per_day
            bhl.append(f"{day},{prev_lvl + (lvl - prev_lvl) * frac - 1.0:.10f}")
    (d / "equity_curve.csv").write_text("\n".join(eql) + "\n", encoding="utf-8")
    (d / "benchmark_curve.csv").write_text("\n".join(bhl) + "\n", encoding="utf-8")
    return {"alpha_daily": alpha_daily, "beta": beta, "days": days,
            "bench_end": lvl - 1.0, "eq_end": eq}


def test_bar_level_benchmark() -> None:
    print("=== T9 bar 级 benchmark 曲线（对真产物形态）：必须先按日归并，否则 alpha 失真 ===")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        truth = _mk_bar_level_run(root, "s_barlevel", bars_per_day=288, days=90,
                                  alpha_daily=0.0003, beta=0.9)
        r = adm.evaluate("s_barlevel", root=root)
        a = r.get("alpha") or {}
        _check("T9 能算出 alpha", "alpha_annual" in (r.get("readings") or {}),
               str(r.get("reasons")))
        _check("T9a beta 还原（容差 1e-6；旧实现会大 ~17 倍）",
               abs(float(a.get("beta", 9e9)) - truth["beta"]) < 1e-6,
               f"得到 {a.get('beta')} 期望 {truth['beta']}")
        want_ann = (1 + truth["alpha_daily"]) ** adm.ANNUAL_DAYS - 1
        _check("T9b alpha 年化还原（相对误差 <1e-6）",
               abs(float(a.get("alpha_annual", 9e9)) - want_ann) <= max(1e-9, abs(want_ann) * 1e-6),
               f"得到 {a.get('alpha_annual')} 期望 {want_ann}")
        _check("T9c 对齐天数 = 日数-1（不是 bar 行数）",
               int(a.get("n_days") or 0) == truth["days"] - 1,
               f"得到 {a.get('n_days')} 期望 {truth['days'] - 1}")
        _check("T9d 曲线末值 ≈ 基准区间累计", abs(float(a.get("curve_end_return", 9e9))
                                                 - truth["bench_end"]) < 5e-3,
               f"得到 {a.get('curve_end_return')} 期望 {truth['bench_end']}")
        _check("T9e 无 benchmarks 段时自洽校验为 None（不假绿也不假红）",
               (r.get("cross_check") or {}).get("ok") is None, str(r.get("cross_check")))

        # T9f：benchmarks 末值与曲线不符 ⇒ 判 unknown（口径读错不许给漂亮读数）
        d = root / "s_barlevel" / "20260101_000000_a"
        m = json.loads((d / "metrics.json").read_text(encoding="utf-8"))
        m["benchmarks"] = {"pool_equal_weight": {"return": truth["bench_end"] + 0.2}}
        (d / "metrics.json").write_text(json.dumps(m), encoding="utf-8")
        r2 = adm.evaluate("s_barlevel", root=root)
        # T9g：**钉口径**（2026-10-28 复验 R3）—— 曲线末值恰好落在**另一个键**上时仍要判 unknown。
        # 旧做法取"与任一键最小差"⇒ 会被别的口径蒙混过关（验的是"末值同源"、验不出用了哪个口径）。
        m = json.loads((d / "metrics.json").read_text(encoding="utf-8"))
        m["benchmarks"] = {
            "pool_equal_weight": {"return": truth["bench_end"] + 0.30},        # 与曲线不符
            "pool_equal_weight_daily_true": {"return": truth["bench_end"]},    # 恰好等于曲线末值
        }
        (d / "metrics.json").write_text(json.dumps(m), encoding="utf-8")
        r3 = adm.evaluate("s_barlevel", root=root)
        _check("T9g 钉住口径（别的键凑巧相等不算过）⇒ unknown",
               r3["verdict"] == "unknown"
               and (r3.get("cross_check") or {}).get("matched") == adm.BENCH_KEY,
               f"{r3['verdict']} {r3.get('cross_check')}")

        m["benchmarks"]["pool_equal_weight"] = {"return": truth["bench_end"]}
        (d / "metrics.json").write_text(json.dumps(m), encoding="utf-8")
        r4 = adm.evaluate("s_barlevel", root=root)
        _check("T9h 口径键与曲线一致 ⇒ 自洽校验通过",
               (r4.get("cross_check") or {}).get("ok") is True, str(r4.get("cross_check")))

        _check("T9f 自洽校验不过 ⇒ unknown",
               r2["verdict"] == "unknown" and "自洽校验" in " ".join(r2["reasons"]),
               f"{r2['verdict']} {r2.get('reasons')}")


def _add_run_json(d: Path, *, exit_fill: object, bars: str = "bars.crypto.4h.parquet",
                  with_crypto_costs: bool = True) -> None:
    """给 `_mk_run` 造的 run 补 `run.json`（成本口径的权威来源）。`exit_fill=None` = 字段缺席。"""
    rj: dict = {"bars": bars, "start": "20250801", "end": "20261130",
                "strategy_sha256": "0" * 64}
    if with_crypto_costs:
        crypto = {"taker_rate": 0.0005, "maker_rate": 0.0002, "slippage": 0.0005}
        if exit_fill is not None:
            crypto["exit_fill"] = exit_fill
        rj["costs"] = {"crypto": crypto}
    (d / "run.json").write_text(json.dumps(rj), encoding="utf-8")


def test_cost_caliber() -> None:
    print("=== T10 成本口径：只有 taker 能当部署证据（maker 系列与字段缺席一律拒）===")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)

        d = _mk_run(root, "c_taker", "20260101_000000_a", sharpe=1.66, mdd=0.15)
        _add_run_json(d, exit_fill="taker")
        r = adm.evaluate("c_taker", root=root)
        _check("T10a exit_fill=taker + 三条全过 ⇒ pass",
               r["verdict"] == "pass" and r["checks"].get("exit_fill") is True,
               f"{r['verdict']} {r.get('checks')}")
        _check("T10a2 成本口径读数可读",
               (r.get("cost_caliber") or {}).get("value") == "taker",
               str(r.get("cost_caliber")))

        for val in ("maker", "maker_no_slip"):
            name = f"c_{val}"
            d = _mk_run(root, name, "20260101_000000_a", sharpe=1.66, mdd=0.15)
            _add_run_json(d, exit_fill=val)
            rr = adm.evaluate(name, root=root)
            _check(f"T10b {val} ⇒ fail（三条线本来全过也被挡）",
                   rr["verdict"] == "fail" and rr["checks"].get("exit_fill") is False,
                   f"{rr['verdict']} {rr.get('checks')}")
            _check(f"T10b2 reasons 点名 {val}",
                   any(val in x for x in rr["reasons"]), str(rr["reasons"]))

        d = _mk_run(root, "c_absent", "20260101_000000_a", sharpe=1.66, mdd=0.15)
        _add_run_json(d, exit_fill=None)
        r3 = adm.evaluate("c_absent", root=root)
        _check("T10c 字段缺席 ⇒ fail-closed（不把没记录当没问题）",
               r3["verdict"] == "fail" and r3["checks"].get("exit_fill") is False, r3["verdict"])
        _check("T10c2 reasons 说清是未记录", any("未记录" in x for x in r3["reasons"]),
               str(r3["reasons"]))

        d = _mk_run(root, "c_noncrypto", "20260101_000000_a", sharpe=1.66, mdd=0.15)
        _add_run_json(d, exit_fill=None, bars="bars.day.1d.parquet",
                      with_crypto_costs=False)
        r4 = adm.evaluate("c_noncrypto", root=root)
        _check("T10d 非加密 run ⇒ 不适用（不进 checks、照常判 pass）",
               r4["verdict"] == "pass" and "exit_fill" not in r4["checks"],
               f"{r4['verdict']} {r4.get('checks')}")

        # 变红机制：把允许集合临时放宽 ⇒ 同一个 maker run 会变绿（证明挡住它的就是这条判据）
        old = adm.ALLOWED_EXIT_FILL
        try:
            adm.ALLOWED_EXIT_FILL = ("taker", "maker")
            r5 = adm.evaluate("c_maker", root=root)
            _check("T10e 把 maker 写进允许集合 ⇒ 同一 run 变 pass（判据在起作用）",
                   r5["verdict"] == "pass", r5["verdict"])
        finally:
            adm.ALLOWED_EXIT_FILL = old
        r6 = adm.evaluate("c_maker", root=root)
        _check("T10f 恢复允许集合 ⇒ 重新 fail", r6["verdict"] == "fail", r6["verdict"])


def main() -> int:
    print(f"=== admission 回归 · python {sys.version.split()[0]} ===\n")
    for fn in (test_thresholds, test_unknown_and_ols, test_bar_level_benchmark,
               test_cost_caliber):
        fn()
        print()
    print(f"=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
