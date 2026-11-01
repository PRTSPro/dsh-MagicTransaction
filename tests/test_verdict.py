# -*- coding: utf-8 -*-
r"""`strategy verdict`（回测交付读数）的验收套件（2026-10-31 新增）。

## 为什么有这个套件

老板一句话：「我要回测，你就跑回测，然后给我回测结果就行了。」实测一次真实交付
（会话 `session-e4e0ac81`，Magic R1B 2026 窗口）走了 **42 步 / 8.9 分钟**，真正跑回测只要
**29.4 秒**；其中 **8 步是在手写脚本算基准 / beta / alpha / IR / 分季度**
（AGENTS.md 的合格线**必须**给 beta 中性化 alpha，而系统此前没有这个口径的实现）。

本套件钉死三件事：
1. **口径正确**：用可解析的合成数据构造"策略 = 2×基准 + 每日常数 α"，
   ⇒ beta 必须逐位等于 2、年化 alpha 必须逐位等于 `常数 × 年化天数`；夏普/MDD 同法可验；
2. **判据不静默放宽**：三线（夏普 ≥1.00 / MDD ≤20.41% / alpha ≥12.57%）各有"刚好不过"的
   反例，`verdict` 必须判 `不合格` —— 判据若被谁改成恒绿，本套件变红；
3. **不静默降级**：产物缺件（`--no-report` 的 run）必须 rc=2 并点名缺什么，不许给出半截读数。

跑法：`python apps/strategy/tests/test_verdict.py`（**不碰真业务库**，全部合成数据 + 临时目录）。
"""
from __future__ import annotations

import json
import math
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

# 不写死盘符（门禁「跨盘一致性」D1）：按本文件位置推出仓根
APP = Path(__file__).resolve().parents[2]          # <仓根>/apps
sys.path.insert(0, str(APP))

from strategy import verdict as V  # noqa: E402
from strategy.errors import BadArgs  # noqa: E402

FAILS: list[str] = []


N_CHECK = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global N_CHECK
    N_CHECK += 1
    if cond:
        print(f"  [OK] {name}")
    else:
        print(f"  [FAIL] {name} {detail}")
        FAILS.append(name)


def _rm(p: Path) -> None:
    if p.is_file():
        p.unlink()


def make_run(root: Path, *, beta: float = 2.0, alpha_daily: float = 0.001,
             bench_vol: float = 0.01, n_days: int = 200,
             capital: float = 100000.0, annual_days: int = 365,
             sharpe_override: float | None = None, mdd_override: float | None = None) -> dict:
    """造一个 run 目录：`r_s = alpha_daily + beta·r_b + 0`（可解析 ⇒ 期望值精确可写）。

    基准日收益用确定性的正弦波（不是随机数 —— 期望值要能被独立算出，不靠"跑一遍看结果"）。
    返回 {"dir", "r_s", "r_b", "eq"} 供断言。
    """
    root.mkdir(parents=True, exist_ok=True)
    r_b: list[float] = []
    r_s: list[float] = []
    for i in range(n_days):
        rb = bench_vol * math.sin(2 * math.pi * i / 23.0)
        rs = alpha_daily + beta * rb
        r_b.append(rb)
        r_s.append(rs)
    # equity 曲线（首日锚 capital）：equity[d] = capital × ∏(1+r)
    eq: list[tuple[str, float]] = []
    cur = capital
    start_year, start_month, start_day = 2026, 1, 1
    import datetime as _dt
    d0 = _dt.date(start_year, start_month, start_day)
    for i, r in enumerate(r_s):
        cur *= (1.0 + r)
        eq.append(((d0 + _dt.timedelta(days=i)).isoformat(), cur))
    # benchmark_curve.csv：逐 bar（每"日"给 3 根 bar 模拟粗粒度），列 = 首日归一累计收益
    lines = []
    cum = 0.0
    for i, r in enumerate(r_b):
        cum = (1.0 + cum) * (1.0 + r) - 1.0
        day = (d0 + _dt.timedelta(days=i)).isoformat()
        for _ in range(3):
            lines.append(f"{day},{cum:.12f}")
    with open(root / "benchmark_curve.csv", "w", encoding="utf-8", newline="") as f:
        f.write("# 口径：同池等权 buy&hold（合成夹具）\n")
        f.write("date,return\n")
        f.write("\n".join(lines) + "\n")
    with open(root / "equity_curve.csv", "w", encoding="utf-8", newline="") as f:
        f.write("date,equity\n")
        for d, v in eq:
            f.write(f"{d},{v:.6f}\n")
    # window_perf：以合成序列真实算出为主；两边 override 供"刚好不过线"的反例
    wp = {
        "days": n_days, "engine_scope_days": n_days, "diluted_by_engine_scope": False,
        "total_return": (1 + sum(r_s)) - 1,          # 只做量级占位，断言不依赖它
        "annualized_arith": sum(r_s) / n_days * annual_days,
        "annualized_geom": 0.0,
        "sharpe": V._sharpe(r_s, annual_days),
        "max_drawdown": V._max_drawdown(eq)["mdd"],
        "daily_vol": V._std(r_s),
        "annual_days": float(annual_days),
    }
    if sharpe_override is not None:
        wp["sharpe"] = sharpe_override
    if mdd_override is not None:
        wp["max_drawdown"] = mdd_override
    metrics = {
        "strategy_file": str(root / "fake_strategy.py"),
        "strategy_name": "fake_fixture", "bars": "crypto:5m", "fill_mode": "next_open",
        "bars_source": {"source": "crypto", "time_max": "2026-07-19 23:55:00"},
        "window_perf": wp, "stats": {"total_fees": 1000.0, "trades": 10, "win_rate": 0.5,
                                    "rejects": 0},
        "benchmarks": {"pool_equal_weight": {"return": -0.05, "basis": "合成夹具"}},
        "crypto": {"funding_paid": -100.0, "funding_mode": "real",
                   "costs": {"taker_rate": 0.0005, "maker_rate": 0.0002,
                             "slippage": 0.0005, "exit_fill": "maker"}},
    }
    run_meta = {"strategy_sha256": "a" * 64, "mode": "full", "fill_mode": "next_open",
                "capital": capital}
    (root / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False), encoding="utf-8")
    (root / "run.json").write_text(json.dumps(run_meta, ensure_ascii=False), encoding="utf-8")
    return {"dir": str(root), "r_s": r_s, "r_b": r_b, "eq": eq,
            "alpha_daily": alpha_daily, "annual_days": annual_days}


def t_stat_behavior() -> None:
    print("\n[1] beta / alpha 逐位可解析（合成：r_s = 0.001 + 2·r_b）")
    with tempfile.TemporaryDirectory(prefix="verdict_fx_") as td:
        fx = make_run(Path(td) / "run")
        # 不取 BTC ⇒ 只有同池一条基准，纯解析可算
        v = V.compute(fx["dir"], btc_symbol=None)
        b = v["benchmarks"]["pool_equal_weight"]
        # 容差 1e-9：夹具落盘时 benchmark 12 位小数、equity 6 位小数 ⇒ 有封位误差
        check("beta == 2（封位容差 1e-9）", abs(b["beta_of_strat"] - 2.0) < 1e-9,
              f"got {b['beta_of_strat']!r}")
        expect_alpha = fx["alpha_daily"] * fx["annual_days"]
        check(f"alpha_ann == {expect_alpha:.4f} 逐位",
              abs(b["alpha_ann_beta_neutral"] - expect_alpha) < 1e-12,
              f"got {b['alpha_ann_beta_neutral']!r}")
        check("无残差 ⇒ |t| 极大（alpha 显著）",
              abs(b["alpha_t"]) > 100, f"got {b['alpha_t']!r}")
        # 日收益复算与 equity 曲线同源（首日锚 capital）
        expect_total = math.prod(1 + r for r in fx["r_s"]) - 1
        check("日收益复算总收益 == 合成期望",
              abs(v["perf_daily"]["total"] - expect_total) < 1e-12,
              f"{v['perf_daily']['total']!r} vs {expect_total!r}")
        check("MDD 复算 == 合成期望（回撤区间有日期）",
              abs(v["drawdown"]["mdd"] - V._max_drawdown(fx["eq"])["mdd"]) < 1e-6
              and bool(v["drawdown"]["peak"]))
        # 年化天数来自 window_perf.annual_days（加密 365），不是写死 244
        check("年化天数取 window_perf", v["run"]["annual_days"] == 365.0)
        json.dumps(v)          # 必须可序列化（--json 直接吐它）
        md = V.render_markdown(v)
        for must in ("回测交付读数", "同期基准 + 超额", "beta 中性化", "没验证的"):
            check(f"markdown 含「{must}」", must in md)


def date_label_formats() -> None:
    print("\n[1b] 日期标签归一（跨域：期货 equity 是 8 位无分隔，基准是有分隔）")
    with tempfile.TemporaryDirectory(prefix="verdict_dt_") as td:
        fx = make_run(Path(td) / "run")
        # 把 equity 的 date 列改写成 YYYYMMDD（期货 run 的真实形态），基准保持 YYYY-MM-DD
        eq_p = Path(fx["dir"]) / "equity_curve.csv"
        lines = eq_p.read_text(encoding="utf-8").splitlines()
        out = [lines[0]] + [ln.replace("-", "") if ln and not ln.startswith("date") else ln
                            for ln in lines[1:]]
        eq_p.write_text("\n".join(out) + "\n", encoding="utf-8")
        v = V.compute(fx["dir"], btc_symbol=None)          # 不归一 ⇒ 对齐 0 天 ⇒ BadArgs
        b = v["benchmarks"]["pool_equal_weight"]
        check("8 位日期 equity 与带分隔基准能对齐（期货形态）",
              v["run"]["first_day"] == "2026-01-01" and abs(b["beta_of_strat"] - 2.0) < 1e-9,
              f"first_day={v['run']['first_day']} beta={b['beta_of_strat']!r}")
        check("_norm_day 两种写法同值",
              V._norm_day("20260105") == V._norm_day("2026-01-05") == "2026-01-05")


def empty_run_flag() -> None:
    print("\n[1c] 空 run（0 成交 / 权益不变）必须被点名，不能只报「不合格」")
    with tempfile.TemporaryDirectory(prefix="verdict_empty_") as td:
        fx = make_run(Path(td) / "run", alpha_daily=0.0, beta=0.0, bench_vol=0.0)
        v = V.compute(fx["dir"], btc_symbol=None)
        check("空 run ⇒ caveats 里点名「空 run」",
              any("空 run" in c for c in v["caveats"]), str(v["caveats"]))


def counter_evidence_and_funding_sign() -> None:
    print("\n[1d] 反方证据（集中度/末日）+ 资金费符号口径")
    with tempfile.TemporaryDirectory(prefix="verdict_ce_") as td:
        fx = make_run(Path(td) / "run")
        v = V.compute(fx["dir"], btc_symbol=None)
        cc = v["concentration"]
        S = [0.001 + 2.0 * r for r in fx["r_b"]]          # 夹具的策略日收益
        top5 = sorted(S, reverse=True)[:5]
        # 容差 1e-6：equity 落盘 6 位小数 ⇒ 日收益复算有封位误差（与 beta 那段同理）
        check("best_day 与序列最大值一致",
              abs(cc["best_day"]["ret"] - max(S)) < 1e-6, f"{cc['best_day']}")
        check("top5 合计 = 前 5 大日收益之和 ×100",
              abs(cc["top5_sum_pp"] - sum(top5) * 100.0) < 1e-6, f"{cc['top5_sum_pp']}")
        check("末日 = 序列最后一个日收益",
              abs(cc["last_day"]["ret"] - S[-1]) < 1e-12)
        check("剔除末日后的全期收益 = 前 n-1 天复利",
              abs(cc["total_excl_last_day"] - (math.prod(1 + r for r in S[:-1]) - 1)) < 1e-9)
        # 资金费符号：metrics 里 funding_paid=-100 ⇒ 净收 100（正=净支出、负=净收）
        cs = v["costs"]
        check("funding_paid=-100 ⇒ 净收 +100",
              abs(cs["funding_net_usdt"] - 100.0) < 1e-9 and cs["funding_net_label"] == "净收",
              f"{cs.get('funding_net_usdt')} / {cs.get('funding_net_label')}")
        check("资金费符号规则写进产物", "正=净支出" in str(cs.get("funding_sign_rule")))


def verdict_thresholds() -> None:
    print("\n[2] 三条线各有反例 ⇒ 必须判不合格（判据被放松则本段变红）")
    with tempfile.TemporaryDirectory(prefix="verdict_hx_") as td:
        # ② 夏普差一点点（0.99 < 1.00）
        v = V.compute(make_run(Path(td) / "a", sharpe_override=0.99)["dir"], btc_symbol=None)
        check("夏普 0.99 ⇒ 不合格", v["verdict"] == "不合格" and not v["lines"]["sharpe"]["pass"])
        # ③ MDD 超一点点（20.42% > 20.41%）
        v = V.compute(make_run(Path(td) / "b", mdd_override=0.2042)["dir"], btc_symbol=None)
        check("MDD 20.42% ⇒ 不合格", v["verdict"] == "不合格" and not v["lines"]["mdd"]["pass"])
        # ④ alpha 差一点点（0.0003×365 = 10.95% < 12.57%）
        v = V.compute(make_run(Path(td) / "c", alpha_daily=0.0003)["dir"], btc_symbol=None)
        check("alpha 10.95% ⇒ 不合格",
              v["verdict"] == "不合格" and not v["lines"]["alpha"]["pass"])
        # ⑤ 全过 ⇒ 合格（同一个夹具，只把 alpha 抬到 0.001）
        v = V.compute(make_run(Path(td) / "d", alpha_daily=0.001)["dir"], btc_symbol=None)
        check("三条线全过 ⇒ 合格", v["verdict"] == "合格", f"lines={v['lines']}")
        # ⑥ 线的数值本身（老板定的）不许被改
        check("夏普线 1.00", V.SHARPE_MIN == 1.00)
        check("MDD 线 20.41%", abs(V.MDD_MAX - 0.2041) < 1e-12)
        check("alpha 线 12.57%", abs(V.ALPHA_MIN - 0.1257) < 1e-12)


def failclosed() -> None:
    print("\n[3] 缺件 / 缺 window_perf ⇒ rc=2 并点名（不静默降级）")
    with tempfile.TemporaryDirectory(prefix="verdict_fc_") as td:
        root = Path(td) / "run"
        make_run(root)
        (root / "benchmark_curve.csv").unlink()
        try:
            V.compute(str(root), btc_symbol=None)
            check("缺 benchmark_curve.csv 应 BadArgs", False)
        except BadArgs as e:
            check("缺 benchmark_curve.csv ⇒ BadArgs 点名该文件",
                  "benchmark_curve.csv" in str(e), str(e))
        # 目录不存在
        try:
            V.compute(str(Path(td) / "nope"), btc_symbol=None)
            check("run 目录不存在应 BadArgs", False)
        except BadArgs:
            check("run 目录不存在 ⇒ BadArgs", True)
        # window_perf 缺失（--no-report 的 run）
        root2 = Path(td) / "run2"
        make_run(root2)
        m = json.loads((root2 / "metrics.json").read_text(encoding="utf-8"))
        m.pop("window_perf")
        (root2 / "metrics.json").write_text(json.dumps(m), encoding="utf-8")
        try:
            V.compute(str(root2), btc_symbol=None)
            check("缺 window_perf 应 BadArgs", False)
        except BadArgs as e:
            check("缺 window_perf ⇒ BadArgs（--no-report 的 run 不可交付）",
                  "--no-report" in str(e) or "window_perf" in str(e), str(e))


def caveats_must_not_lie() -> None:
    print("\n[1e] caveats 不许说假话（2026-11-02：宇宙/样本外两句原为**写死模板**）")
    # 现场：11-01 R3/R4 实际跑 58 只裸清单，caveat 却写死「静态 40 码清单」；
    # R4 做了 IS/OOS + 滚动四窗口，交付读数仍写「未做样本外/滚动验证」。
    # 判据要"见到证据就报、见不到说未见"，不许替人作证、也不许替人定罪。
    with tempfile.TemporaryDirectory(prefix="verdict_lie_") as td:
        root = Path(td) / "run"
        make_run(root)

        def _with_pool(members: list[dict], mode: str = "union") -> dict:
            rj = json.loads((root / "run.json").read_text(encoding="utf-8"))
            rj["pool"] = {"members": members, "period": ["20240201", "20261030"],
                          "universe_mode": mode}
            (root / "run.json").write_text(json.dumps(rj, ensure_ascii=False), encoding="utf-8")
            return V.compute(str(root), btc_symbol=None)

        # A. 裸代码清单（pit=false）：必须说真实只数 + 存活偏差；不得沿用写死的 40
        v = _with_pool([{"source": "crypto:BTCUSDT,ETHUSDT", "pit": False, "n": 2,
                         "sha256": "b" * 64}])
        cave = " ".join(v["caveats"])
        check("裸清单 ⇒ 说真实只数「2 只」（不是写死的 40）",
              "裸代码清单 2 只" in cave, cave)
        check("裸清单 ⇒ 点名存活偏差（pit=false 才该说）", "有存活偏差" in cave, cave)
        check("🔴 不再出现写死的「静态 40 码清单」", "40 码" not in cave, cave)

        # B. 注册时点池（pit=true）：不许说"裸清单"/"存活偏差"，必须点名池
        v = _with_pool([{"source": "pool:crypto_pit_58", "pit": True, "n": 58,
                         "sha256": "c" * 64}])
        cave = " ".join(v["caveats"])
        check("注册池 ⇒ 点名 `pool:crypto_pit_58` 与 58 只",
              "crypto_pit_58" in cave and "58 只" in cave, cave)
        check("🔴 注册池**不得**被诬成「裸代码清单 / 有存活偏差」",
              "裸代码清单" not in cave and "有存活偏差" not in cave, cave)

        # C. 没有 sweep 证据 ⇒ 只能说"未见"，**不许**断言"未做"
        v = _with_pool([{"source": "crypto:BTCUSDT", "pit": False, "n": 1,
                         "sha256": "d" * 64}])
        cave = " ".join(v["caveats"])
        check("无 sweep 证据 ⇒ 说「未见…未见证明」（'未见' ≠ '未做'）",
              "未见该策略的 sweep 证据" in cave, cave)
        check("🔴 不再无条件断言「未做样本外/滚动验证」",
              "未做样本外/滚动验证" not in cave, cave)

        # D. 有 sweep 证据 ⇒ 必须点名路径，且不许再说"未见"
        sw = Path(td) / "_sweep" / "batch1"
        sw.mkdir(parents=True)
        (sw / "sweep.json").write_text('{"groups": []}', encoding="utf-8")
        v = _with_pool([{"source": "crypto:BTCUSDT", "pit": False, "n": 1,
                         "sha256": "d" * 64}])
        cave = " ".join(v["caveats"])
        check("有 sweep 证据 ⇒ 点名 sweep.json 路径",
              "sweep.json" in cave, cave)
        check("有 sweep 证据 ⇒ 不再说「未见该策略的 sweep 证据」",
              "未见该策略的 sweep 证据" not in cave, cave)
        check("有 sweep 证据 ⇒ 仍声明「本表不替它作证」（不越权背书）",
              "不替它作证" in cave, cave)

        # E. 老产物（run.json 无 pool 块）⇒ 说"未记录"，不许编造只数
        rj = json.loads((root / "run.json").read_text(encoding="utf-8"))
        rj.pop("pool", None)
        (root / "run.json").write_text(json.dumps(rj, ensure_ascii=False), encoding="utf-8")
        v = V.compute(str(root), btc_symbol=None)
        cave = " ".join(v["caveats"])
        check("老产物无 pool 块 ⇒ 说「未记录」而不是编造",
              "未记录" in cave and "无法从产物判定" in cave, cave)


def main() -> int:
    t_stat_behavior()
    date_label_formats()
    empty_run_flag()
    counter_evidence_and_funding_sign()
    caveats_must_not_lie()
    verdict_thresholds()
    failclosed()
    print("\n" + ("全部通过" if not FAILS else f"失败 {len(FAILS)} 项：{FAILS}"))
    # run_all.py 的契约：每个套件必须打一行 `结果：PASS=… FAIL=… SKIP=…`（否则判红）
    print(f"结果：PASS={N_CHECK - len(FAILS)} FAIL={len(FAILS)} SKIP=0")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
