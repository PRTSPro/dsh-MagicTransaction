# -*- coding: utf-8 -*-
r"""test_deploy_gate.py —— 部署闸门（G1~G4）的变红回归。

跑法：`%PY% apps\live_crypto\tests\test_deploy_gate.py`

## 判据取向（每条都能变红）

| 用例 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| D1 G1 契约 | 真策略能过；坏文件必须**拒**（不是"看不见就放过"） | 把 `except` 改成返回 ok=True ⇒ 红 |
| D2 G2 准入 | 回测不达标 ⇒ 拒；`--force` ⇒ 放行**且**留下 waiver | 去掉 force 分支 ⇒ 红；force 时不写 waiver ⇒ 红 |
| D3 G3 周期硬门 | 策略周期不在引擎支持集 ⇒ 拒 | 删掉这条闸门 ⇒ 红 |
| D4 G4 parity 一致 | 同一策略 长窗口 vs 缓存窗口 ⇒ 目标逐位相同 | 把比较改成"只看有没有目标" ⇒ 红（差一位就红） |
| D5 G4 parity 不一致 | 缓存窗口过短 ⇒ **必须拒**，且指出几只不同 | 让它 ok=True ⇒ 红 |
| D6 G4 无数据 | 没有研究侧 bar ⇒ 拒（nodata），除非显式 --skip-parity | 让 nodata 变成 ok ⇒ 红 |
| D7 计划整体 | 任一闸门红 ⇒ `allowed=False` 且 `blocked_by` 点名 | 只判最后一条 ⇒ 红 |
"""
from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto import admission as adm                        # noqa: E402
from apps.live_crypto import deploy as dep                           # noqa: E402

PASS = FAIL = 0
STRAT = _REPO / "apps/strategy/examples/crypto/_retired/crypto_boll_ub_4h.py"
MAGIC = _REPO / "apps/strategy/examples/crypto/magic/crypto_magic_r1_b.py"


def _check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _gate(plan: dict, prefix: str) -> dict:
    """按 id 前缀取闸门（**别用下标**：2026-12-01 插了 G4a 前置检查，下标会漂）。"""
    for g in plan.get("gates") or []:
        if str(g.get("id") or "").startswith(prefix):
            return g
    return {}


def _mk_bars(syms: list[str], n: int, *, bar_ms: int) -> pd.DataFrame:
    """合成 bar：**平推 + 最后一根尖峰**。

    为什么这样造（2026-10-28 实测教训）：全平序列两边都没信号 ⇒ parity 退化成"空 vs 空"的假绿；
    正弦序列叉不出差异。用"平推 100 + 末根 125"能让 `crypto_boll_ub_4h` 的
    `ratio=(MA20+2σ)/close` 在**长短两种窗口下判出不同结论**（长窗 0.899≤0.95 触发、
    短窗 1.019>0.95 不触发）—— 这样 D4/D5 才是真的在比"窗口会不会改信号"。
    """
    end = int(datetime(2026, 10, 26, 16, 0, tzinfo=timezone.utc).timestamp() * 1000)
    rows = []
    for k, s in enumerate(syms):
        for i in range(n):
            t = end - (n - 1 - i) * bar_ms
            px = 125.0 if i == n - 1 else 100.0
            rows.append({"ts_code": s,
                         "time": datetime.fromtimestamp(t / 1000),
                         "open": px, "high": px * 1.01, "low": px * 0.99,
                         "close": px, "vol": 10.0, "amount": 1e6 + i})
    return pd.DataFrame(rows)


def _mk_sweep(root: Path, name: str, *, sharpe: float, mdd: float, alpha_daily: float) -> None:
    """造一份**能算 alpha** 的回测产物（metrics.json + 两条曲线）。"""
    d = root / name / "20260101_000000_test"
    d.mkdir(parents=True, exist_ok=True)
    (d / "metrics.json").write_text(__import__("json").dumps(
        {"perf": {"sharpe": sharpe, "max_drawdown": mdd, "annualized": .5,
                  "annual_days": adm.ANNUAL_DAYS, "obs": 60, "total_return": 1.0},
         "sample": {"segment": {"start": "2025-08-01", "end": "2026-10-23"}}}), encoding="utf-8")
    d0, eq, bh = datetime(2025, 8, 1).date(), 1e5, 0.0
    eql, bhl = ["date,equity"], ["date,cum_return"]
    for i in range(60):
        day = (d0 + timedelta(days=i)).isoformat()
        rb = 0.004 if i % 5 == 0 else -0.001
        eq *= (1 + alpha_daily + 0.9 * rb)
        bh = (1 + bh) * (1 + rb) - 1
        eql.append(f"{day},{eq:.6f}")
        bhl.append(f"{day},{bh:.10f}")
    (d / "equity_curve.csv").write_text("\n".join(eql) + "\n", encoding="utf-8")
    (d / "benchmark_curve.csv").write_text("\n".join(bhl) + "\n", encoding="utf-8")


def main() -> int:
    print(f"=== deploy 闸门回归 · python {sys.version.split()[0]} ===\n")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "报告" / "回测"
        # D2 的原意是"不达标 ⇒ 拒"，所以这里造一份**不达标**的回测（夏普 0.8）
        _mk_sweep(root, "crypto_boll_ub_4h", sharpe=0.80, mdd=0.12, alpha_daily=0.0016)

        # ── D1 G1 契约 ──
        g1 = dep.gate_contract(STRAT)
        _check("D1 真策略过 G1", g1["ok"] is True, str(g1.get("detail")))
        _check("D1b G1 报出周期与窗口需求",
               g1["spec"]["interval"] == "4h" and g1["need"]["min_bars"] >= 60,
               f"{g1['spec']['interval']} {g1['need']}")
        bad = Path(td) / "bad_strategy.py"
        bad.write_text("CONFIG = {'name': 'x'}\n", encoding="utf-8")
        g1b = dep.gate_contract(bad)
        _check("D1c 坏策略必须拒（载入失败 ⇒ 不准部署）", g1b["ok"] is False, str(g1b.get("detail")))

        # ── D2 G2 准入 ──
        g2_fail = dep.gate_admission("crypto_boll_ub_4h", force=False, report_root=root)
        _check("D2 不达标时 G2 拒", g2_fail["ok"] is False, str(g2_fail.get("detail")))
        g2_force = dep.gate_admission("crypto_boll_ub_4h", force=True, report_root=root)
        _check("D2b --force 放行但留 waiver",
               g2_force["ok"] is True and bool(g2_force["waiver"]),
               f"ok={g2_force['ok']} waiver={g2_force.get('waiver')}")

        # ── D3 G3 周期硬门 ──
        spec4h = g1["spec"]
        g3_ok = dep.gate_interval(spec4h, engine_intervals=["1m", "5m", "4h"])
        g3_bad = dep.gate_interval(spec4h, engine_intervals=["1m", "5m"])
        _check("D3 周期在支持集 ⇒ 过", g3_ok["ok"] is True, str(g3_ok["detail"]))
        _check("D3b 周期不在支持集 ⇒ 拒（硬门）", g3_bad["ok"] is False, str(g3_bad["detail"]))

        # ── D4/D5 G4 parity ──
        bms = 4 * 3600 * 1000
        bars = _mk_bars(["BTCUSDT", "ETHUSDT", "SOLUSDT"], 400, bar_ms=bms)
        g4 = dep.gate_parity(bars, STRAT, cache_bars=200, long_bars=400,
                             work_dir=Path(td) / "p1")
        _check("D4 长窗口 vs 缓存窗口目标一致 ⇒ 过", g4["ok"] is True, str(g4.get("detail")))
        # 缓存窗口 5 根 < 策略 MA20 的 20 根 ⇒ 末根判出相反结论（长窗触发、短窗不触发）
        g4_bad = dep.gate_parity(bars, STRAT, cache_bars=5, long_bars=400,
                                 work_dir=Path(td) / "p2")
        _check("D5 缓存窗口短于策略需求 ⇒ 必须拒且点名不同处",
               g4_bad["ok"] is False and int(g4_bad.get("n_diff") or 0) > 0,
               f"{g4_bad.get('detail')} diff={g4_bad.get('n_diff')}")
        # 反向：缓存窗口够长（25 ≥ MA20+hold）⇒ 放行（证明 D5 不是"永远红"）
        g4_ok2 = dep.gate_parity(bars, STRAT, cache_bars=25, long_bars=400,
                                 work_dir=Path(td) / "p2b")
        _check("D5b 缓存窗口够长 ⇒ 放行", g4_ok2["ok"] is True, str(g4_ok2.get("detail")))

        # ── D6 无数据 ──
        g4_nd = dep.gate_parity(pd.DataFrame(), STRAT, cache_bars=200)
        _check("D6 没有研究侧 bar ⇒ nodata/拒（不是假绿）",
               g4_nd["ok"] is False and g4_nd["state"] == "nodata", str(g4_nd))

        # ── D7 整体计划 ──
        plan_bad = dep.build_plan(STRAT, bars_df=bars, cache_bars=200, long_bars=400,
                                  report_root=root, work_dir=Path(td) / "p3")
        _check("D7 准入不过 ⇒ 整体拒且点名 G2",
               plan_bad["allowed"] is False and "G2 准入" in plan_bad["blocked_by"],
               str(plan_bad["blocked_by"]))
        plan_ok = dep.build_plan(STRAT, bars_df=bars, cache_bars=200, long_bars=400,
                                 report_root=root, force=True,
                                 engine_intervals=["1m", "5m", "1h", "4h", "1d"],
                                 work_dir=Path(td) / "p4")
        _check("D7b --force + 数据齐 ⇒ 可部署", plan_ok["allowed"] is True,
               str(plan_ok["detail"]))
        _check("D7c 计划里 waiver 有记录",
               bool((plan_ok["gates"][1] or {}).get("waiver")),
               str(plan_ok["gates"][1].get("waiver")))
        plan_skip = dep.build_plan(STRAT, bars_df=None, cache_bars=200, report_root=root,
                                   force=True, skip_parity=True,
                                   engine_intervals=["1m", "5m", "1h", "4h", "1d"])
        _check("D7d --skip-parity 明确标 skipped（不伪装成 ok）",
               plan_skip["allowed"] is True
               and _gate(plan_skip, "G4 窗口 parity").get("state") == "skipped",
               str(_gate(plan_skip, "G4 窗口 parity")))
        txt = dep.render(plan_skip)
        _check("D7e 人读视图含四道闸门与结论",
               all(k in txt for k in ("G1", "G2", "G3", "G4", "结论")), txt[:200])

        # ── D8（2026-12-01，DEF-20261113-10）：`--force` **不越"没证据"** ──
        # 改前 `--force` 能越 {vacuous,nodata,short,weak} ⇒ 出单现场「G4 实为 nodata 却输出可部署」。
        for _st in ("nodata", "vacuous", "short", "weak", "diff"):
            _check(f"D8a --force 不许越过 G4 state={_st}",
                   dep.g4_force_allows(_st) is False, str(_st))
        _check("D8b 允许集合为空（谁把某个 state 加回来 ⇒ 这条立刻红）",
               len(dep.G4_FORCE_OVERRIDE_STATES) == 0,
               str(sorted(dep.G4_FORCE_OVERRIDE_STATES)))
        plan_nd = dep.build_plan(STRAT, bars_df=None, cache_bars=200, report_root=root,
                                 force=True,
                                 engine_intervals=["1m", "5m", "1h", "4h", "1d"],
                                 work_dir=Path(td) / "p5")
        _check("D8c --force + nodata ⇒ **仍拒**（blocked_by 含 G4，不是可部署）",
               plan_nd["allowed"] is False and "G4" in str(plan_nd["blocked_by"]),
               str(plan_nd["blocked_by"]))
        _check("D8d 被拒时 G4 没有被标 forced",
               not _gate(plan_nd, "G4 窗口 parity").get("forced"),
               str(_gate(plan_nd, "G4 窗口 parity")))

        # ── D9（2026-12-01，DEF-20261113-10 第二步）：缓存窗口**不再对 min_bars 零余量** ──
        # 出单现场：keep=38,400 == min_bars ⇒ 0% 余量 ⇒ 部署机少一个桶就假 diff；
        # 生产 env 440 天 = 42,240 = 38,400 × 1.1 ⇒ 缺省也按 1.1× 取。
        _need = {"bar_ms": 900000, "min_bars": 38400}      # 15m bar、需要 38,400 根（4h×2400 桶）
        _k_def = dep.compute_keep(_need)
        _check("D9a 缺省窗口 = ⌈min_bars×1.1⌉ = 42,240（与生产 440 天同口径）",
               _k_def["keep"] == 42240, str(_k_def))
        _check("D9b 来源写明是 min_bars×1.1 兜底（不是『看着像 21 天』）",
               "min_bars×1.1" in str(_k_def["source"]), str(_k_def["source"]))
        _k_env = dep.compute_keep(_need, env_days=440)
        _check("D9c env=440 ⇒ 42,240 且来源标 env",
               _k_env["keep"] == 42240 and "env" in str(_k_env["source"]), str(_k_env))
        _k_exp = dep.compute_keep(_need, cache_bars=38400)
        _check("D9d `--cache-bars` 显式优先（复现零余量假红用）",
               _k_exp["keep"] == 38400 and _k_exp["source"] == "explicit --cache-bars",
               str(_k_exp))
        _k_small = dep.compute_keep({"bar_ms": 900000, "min_bars": 500})
        _check("D9e 需求小于 21 天时不被放大（max 语义，不是无脑乘 1.1）",
               _k_small["keep"] == max(21 * 96, 550), str(_k_small))
        _check("D9f 计划里能读到窗口来源（不再只是裸数字）",
               bool(plan_ok.get("cache_bars_source")), str(plan_ok.get("cache_bars_source")))
        plan_def = dep.build_plan(STRAT, bars_df=bars, report_root=root, force=True,
                                  engine_intervals=["1m", "5m", "1h", "4h", "1d"],
                                  work_dir=Path(td) / "p6")
        _check("D9g 缺省计划窗口 ≥ ⌈min_bars×1.1⌉（把余量删掉 ⇒ 这条红）",
               int(plan_def["cache_bars"]) >= int(round(int(plan_def["need"]["min_bars"])
                                                        * dep.DEPLOY_MIN_BARS_MARGIN)),
               f"keep={plan_def['cache_bars']} min_bars={plan_def['need']['min_bars']}")
        _check("D9h G4 读数里带窗口根数与来源",
               ("缓存窗口" in str(_gate(plan_ok, "G4 窗口 parity").get("detail"))
                and "策略最小需求" in str(_gate(plan_ok, "G4 窗口 parity").get("detail"))),
               str(_gate(plan_ok, "G4 窗口 parity").get("detail"))[:160])

        # ── D10（2026-12-01，老板批）：G4 **前置检查**（研究窗口 ≥ 部署缓存窗口）──
        # 病灶：15m 缺省 `n_bars=6,048` 根 vs `keep=42,240` 根 ⇒ G4 每个 as-of 点都凑不齐，
        # 只能报 `short`（读起来像"数据不够"，实际是**参数配错**）。
        _bars15 = _mk_bars(["BTCUSDT", "ETHUSDT"], 6048, bar_ms=900_000)
        pre_bad = dep.gate_research_window(_bars15, cache_bars=42240)
        _check("D10a 15m 缺省参数（6,048 根 < 42,240）⇒ 前置判红",
               pre_bad["ok"] is False and pre_bad["state"] == "window_short", str(pre_bad))
        _check("D10b 红时点名『参数配错』并给两条可执行修法",
               "参数配错" in str(pre_bad["detail"]) and "--long-bars" in str(pre_bad["detail"])
               and "--cache-bars" in str(pre_bad["detail"]), str(pre_bad["detail"])[:200])
        pre_ok = dep.gate_research_window(_bars15, cache_bars=6048)
        _check("D10c 给足根数（≥ keep）⇒ 前置放行", pre_ok["ok"] is True, str(pre_ok))
        pre_skip = dep.gate_research_window(None, cache_bars=42240, skip_parity=True)
        _check("D10d --skip-parity 时前置标 skipped（不是 ok 假绿）",
               pre_skip["state"] == "skipped", str(pre_skip))
        plan_pre = dep.build_plan(STRAT, bars_df=_mk_bars(["BTCUSDT"], 400, bar_ms=4 * 3600_000),
                                  cache_bars=42240, report_root=root, force=True,
                                  engine_intervals=["1m", "5m", "1h", "4h", "1d"],
                                  work_dir=Path(td) / "p7")
        _check("D10e 计划里 G4a 进 gates 且拦下部署（G4 不再自己跑）",
               "G4a 研究窗口 ≥ 部署缓存窗口" in plan_pre["blocked_by"]
               and _gate(plan_pre, "G4 窗口 parity").get("state") == "window_short",
               str(plan_pre["blocked_by"]))
        _check("D10f G4a 不进『未验证项』（它是判红，不是判不了）",
               "G4a 研究窗口 ≥ 部署缓存窗口" not in (plan_pre.get("unverified") or []),
               str(plan_pre.get("unverified")))

    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
