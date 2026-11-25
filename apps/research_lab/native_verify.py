# -*- coding: utf-8 -*-
"""研究工场 · 原生批量评价器（driver 与 cli report 共用）。

三个职责：
   1. eval_factor_file(factor_path, panel) → 全口径读数 dict（喂 oos_gate.judge）
   2. eval_all(run_dir, panel_path) → 遍历 run 目录里所有 factor_r*.py，逐个评价 + 守门判档，
      落 verdicts.jsonl（终验事实源）；并对候选做相关性去重（dedup.py，2026-11-23）
   3. 写后读回 fail-closed：verdicts.jsonl 必须非空才算终验成功

🔴 信息隔离：panel_path 必须是**全窗口**面板（含 OOS），但 agent 工作目录里只放 dev 面板。
   本模块由 driver/cli 在宿主侧调用，agent 看不到也调不到 ⇒ OOS 不外泄给自循环。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))


def _panel_from_argv() -> Path | None:
    """终验的面板路径（argv `--panel`）。频率自适应要在 import eval_core 之前拿到它。"""
    if "--panel" in sys.argv:
        i = sys.argv.index("--panel")
        if i + 1 < len(sys.argv):
            return Path(sys.argv[i + 1])
    return None


_PANEL_ARG = _panel_from_argv()

# 🔴 2026-11-23：频率自适应必须在 import eval_core 之前（BARS_YEAR/H/H5 在导入时求值）。
# 1h 面板不设 ⇒ 年化按 365 根/年算、放大 24 倍。
import freq_adapt  # noqa: E402

if _PANEL_ARG is not None:
    freq_adapt.apply_env(_PANEL_ARG)

import eval_core  # noqa: E402
import oos_gate  # noqa: E402
import dedup  # noqa: E402


def _metrics_of(met) -> dict:
    """`met` → JSON 安全 dict。

    🔴 2026-11-24：`met` 里**不全是数字** —— `mode` 是字符串（"ls"/"long"）、`direction` 是 int。
    早先这里无脑 `float(v)` ⇒ `ValueError: could not convert string to float: 'long'`，
    5 轮挖掘跑完（4.5 小时）在终验这一步整批 ABORT、OOS 守门一个字没出。
    凡在 `eval_core` 里「加输出键」，都要回来核这里 —— 判据 = `--self-test` 的「字符串键」两例。
    """
    out: dict = {}
    for k, v in met.items():
        if isinstance(v, str):
            out[k] = v
        elif isinstance(v, bool):
            out[k] = bool(v)
        else:
            try:
                out[k] = None if pd.isna(v) else float(v)
            except (TypeError, ValueError):
                out[k] = None
    return out


def eval_factor_file(factor_path: str | Path, panel: pd.DataFrame,
                     return_values: bool = False, mode: str = "ls"):
    """加载单个 factor.py、算全口径读数、跑 OOS 守门。无效返回 None。

    return_values=True 时额外带出因子 Series（供候选去重；默认 False 保旧契约）。
    mode="long"（2026-11-24 老板令：纯做多）⇒ 主口径换成纯多超额，G4 判 LONG 净年化。
    """
    factor_path = Path(factor_path)
    spec = importlib.util.spec_from_file_location(f"cand_{factor_path.stem}", factor_path)
    m = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(m)
        s = m.calculate_factor(panel)
    except Exception as e:                              # noqa: BLE001
        print(f"  {factor_path.name}: 执行失败 {type(e).__name__}: {e}")
        return None
    if not isinstance(s, pd.Series) or not s.index.equals(panel.index):
        print(f"  {factor_path.name}: INVALID（返回值非同 index 的 Series）")
        return None
    met, stdout = eval_core.evaluate_factor(s, panel, mode=mode)
    metd = met.to_dict() if hasattr(met, "to_dict") else dict(met)
    # 🔴 2026-11-25 老板令：G4 改读**可交易口径**净超额 ⇒ 终验必须真算出 `SIM_net_ann(oos)`。
    # 口径 = 滞回带（进20出30）+ 逐 bar 真实换手成本 + 面板池（调用方传 92 只面板），
    # 与引擎同规则；旧口径 `LONG_net_ann(oos,h5)` 实测偏 77pp（docs §20.1/§20.4）。
    if mode == "long":
        for tag, s0, s1 in (("dev", eval_core.DEV_START, eval_core.DEV_END),
                            ("oos", eval_core.OOS_START, eval_core.OOS_END)):
            sm = eval_core.simulate_strategy(s, panel, top_n=20, exit_rank=30,
                                             start=s0, end=s1)
            metd[f"SIM_net_ann({tag})"] = sm.get("net_ann")
            metd[f"SIM_excess_ann({tag})"] = sm.get("excess_ann")
            metd[f"SIM_mdd({tag})"] = sm.get("mdd")
            metd[f"SIM_n_sell({tag})"] = sm.get("n_sell")
            metd[f"SIM_turnover_day({tag})"] = sm.get("turnover_per_day")
            metd[f"SIM_year_max({tag})"] = sm.get("year_contrib_max")
        metd["口径"] = "可交易(进20出30,真实换手成本)"
    verdict = oos_gate.judge(metd, mode=mode)
    # 🔴 2026-11-24 修：`met` 里不全是数字 —— `mode` 是字符串（"ls"/"long"），
    # 早先这里无脑 `float(v)` ⇒ `ValueError: could not convert string to float: 'long'`，
    # 5 轮挖掘跑完（4.5 小时）在终验这一步整批 ABORT。凡是「加输出键」都要回来核这里。
    rec = {"factor": factor_path.name,
           "metrics": _metrics_of(metd),
           "verdict": verdict}
    return (rec, stdout, s) if return_values else (rec, stdout)


def eval_all(run_dir: str | Path, panel_path: str | Path,
             dedup_mode: str = "cross_section", mode: str = "ls") -> int:
    run_dir, panel_path = Path(run_dir), Path(panel_path)
    # 一致性守门（能变红）：eval_core 已在导入时固化了频率常量；若这里推断出的频率与它不符，
    # 说明有人在本模块导入之后才换面板 / 或用 ADATA_RESEARCH_FREQ_AUTO=0 手设错了值 ——
    # 直接判红，不让「年化放大 24 倍」的读数落到 verdicts.jsonl。
    info = freq_adapt.infer(panel_path)
    got = {"bars_year": eval_core.BARS_YEAR, "h": eval_core.H_MAIN, "h5": eval_core.H_ALT}
    want = {"bars_year": info["bars_year"], "h": info["h"], "h5": info["h5"]}
    if got != want:
        print(f"✗ 频率口径不一致：面板推断 {want}（{info['freq']}）vs eval_core 实际 {got}"
              f" ⇒ 拒绝终验（读数会错口径）")
        return 1
    panel = eval_core.load_panel(panel_path)
    print(f"PANEL={panel.shape} ({panel_path}) freq={info['freq']} "
          f"BARS_YEAR={info['bars_year']} H_MAIN={info['h']} H_ALT={info['h5']} mode={mode}")
    factors = sorted(run_dir.glob("factor_r*.py"))
    if not factors:
        # 报清楚「查的是哪个绝对目录、里面有什么」—— 2026-11-24 就因为只打印相对路径，
        # 5 个已交因子被误判成「无文件」，排查时看不出是路径没解析上。
        near = [p.name for p in sorted(run_dir.glob("*.py"))][:8] if run_dir.is_dir() else []
        print(f"run 目录无 factor_r*.py：{run_dir.resolve() if run_dir.exists() else run_dir}"
              f"（目录{'存在' if run_dir.is_dir() else '不存在'}"
              f"；该目录下的 .py：{', '.join(near) or '无'}）")
        return 1
    # 缓冲：先全评价完，再做候选去重（马甲标注 dup_of/is_representative），最后一次性落盘。
    records: list[dict] = []
    values: dict[str, pd.Series] = {}
    n_invalid = 0
    for f in factors:
        got = eval_factor_file(f, panel, return_values=True, mode=mode)
        if got is None:
            n_invalid += 1
            continue
        rec, stdout, s = got
        records.append(rec)
        values[rec["factor"]] = s
        v = rec["verdict"]["verdict"]
        print(f"\n===== {f.name} · {v} =====")
        print(stdout)
        print("GATES:", rec["verdict"]["gates"], "REASONS:", rec["verdict"]["reasons"])

    # 🔴 缺陷4：候选间相关性去重（只标注，不改 G1~G4）。
    dedup_report = {"mode": dedup_mode, "threshold": dedup.CORR_DUP, "skipped": True,
                    "n_unique_candidates": "n/a"}
    if records:
        records, dedup_report = dedup.apply_to_verdicts(records, values, dedup_mode)
        (run_dir / "dedup_report.md").write_text(
            "# 候选去重报告\n\n"
            f"- 模式: `{dedup_report['mode']}`  阈值: `{dedup_report['threshold']}`\n"
            f"- 评价因子: {dedup_report['n_factors']}\n"
            f"- 原始候选: {dedup_report['n_candidates_raw']}\n"
            f"- **去重后独立候选: {dedup_report['n_unique_candidates']}**"
            f"（{', '.join(dedup_report['unique_candidates']) or '无'}）\n\n"
            "## 机制分组\n" +
            "\n".join((f"- {g[0]} ← " + ", ".join(g[1:])) if len(g) > 1 else f"- {g[0]}（独立）"
                      for g in dedup_report["groups"]) +
            "\n\n## 两两相关\n" +
            "\n".join((f"- {k}: {v:.4f}" if v is not None else f"- {k}: n/a")
                      for k, v in dedup_report["corr"].items()) + "\n",
            encoding="utf-8")

    out = run_dir / "verdicts.jsonl"
    with out.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    n_cand = sum(r["verdict"]["verdict"] == "候选" for r in records)
    n_obs = sum(r["verdict"]["verdict"] == "观察" for r in records)
    n_drop = sum(r["verdict"]["verdict"] == "淘汰" for r in records) + n_invalid
    print(f"\nEVALUATED={len(factors)} → 候选 {n_cand} / 观察 {n_obs} / 淘汰 {n_drop}"
          f" | 去重后独立候选 {dedup_report.get('n_unique_candidates', 'n/a')}")
    print(f"VERDICTS={out}")
    return 0 if len(records) > 0 else 1


def _self_test() -> int:
    """终验口径的能变红的回归（重点：2026-11-24 那个「终验整批 ABORT」）。"""
    print("=== 1. _metrics_of：字符串键不能被当数字 ===")
    cases = []
    got = _metrics_of({"mode": "long", "IC": 0.03, "ICIR": float("nan"), "direction": 1})
    cases.append(("mode 原样保留", got.get("mode") == "long"))
    cases.append(("IC 转 float", got.get("IC") == 0.03))
    cases.append(("NaN → None", got.get("ICIR") is None))
    cases.append(("direction 转 float", got.get("direction") == 1.0))
    # 反例：把 mode 当数字转必炸 —— 这条判据存在的理由就是它
    try:
        float("long")  # noqa: F841
        cases.append(("float('long') 应当报错", False))
    except ValueError:
        cases.append(("float('long') 应当报错", True))
    # 混入不可转的怪值也不许抛
    got2 = _metrics_of({"x": object()})
    cases.append(("怪值 → None 不抛", got2.get("x") is None))

    print("=== 2. 频率守门（面板推断 vs eval_core 实际）===")
    cases.append(("BARS_YEAR 已按面板设过", eval_core.BARS_YEAR >= 365))
    cases.append(("H_MAIN 与 BARS_YEAR 同量级",
                  eval_core.H_MAIN == max(1, round(24 * eval_core.BARS_YEAR / 8760))
                  or eval_core.BARS_YEAR == 365))

    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(("  ✓ " if ok else "  ✗ ") + n)
    print(f"\n{len(cases) - len(bad)}/{len(cases)} 通过"
          + ("" if not bad else f"；失败：{bad}"))
    print("SELFTEST " + ("OK" if not bad else "FAIL"))
    return 0 if not bad else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="研究工场 · 原生批量评价 + OOS 守门 + 候选去重")
    ap.add_argument("run_dir", nargs="?", help="含 factor_r*.py 的 run 目录")
    ap.add_argument("--panel", help="全窗口面板 parquet（含 OOS）")
    ap.add_argument("--dedup-mode", choices=("cross_section", "timeseries"),
                    default="cross_section", help="候选相关性口径（默认逐 bar 横截面）")
    ap.add_argument("--mode", choices=("ls", "long"), default="ls",
                    help="评价口径：ls=多空组合（历史默认） / long=纯做多超额（2026-11-24 老板令）")
    ap.add_argument("--self-test", action="store_true", help="跑本文件口径的自检（不需要 run 目录）")
    a = ap.parse_args(argv)
    if a.self_test:
        return _self_test()
    if not a.run_dir or not a.panel:
        ap.error("需要 run_dir 与 --panel（或用 --self-test）")
    return eval_all(a.run_dir, a.panel, a.dedup_mode, a.mode)


if __name__ == "__main__":
    sys.exit(main())
