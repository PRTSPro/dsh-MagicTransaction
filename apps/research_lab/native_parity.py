# -*- coding: utf-8 -*-
"""研究工场 · 原生评价层对拍（可证伪）：eval_core vs crypto_runner 原版，逐位一致判据。

本机无 rdagent ⇒ 用 mock 模块注入 sys.modules 后动态加载 crypto_runner.py，
只取纯函数（_wide/_factor_wide/_stats/evaluate_factor），它们只依赖 numpy/pandas。
对拍对象 = 评价数值 Series（stdout 展示文本两边措辞不同，不纳入）。

判据：evaluate_factor 全键 + _stats 三窗口（dev h1 / dev h5 / oos）max_abs_diff <= 1e-12。
任一超阈 ⇒ rc=1（能与 crypto_runner 逐位对齐才允许原生栈上线）。

用法：
  python native_parity.py [--factor PATH] [--panel PATH]
  默认 factor = 工作区 L0 的 factor.py；panel = 工作区原生融合 L1 的面板（若存在）。
  两者都可用参数覆盖，便于换样本复验。
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
import types
from pathlib import Path

import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
APP = Path(__file__).resolve().parent
CR = APP / "crypto_runner.py"
DEFAULT_FACTOR = ROOT / "工作区" / "研究工场原生融合_L0_20261123" / "factor.py"
DEFAULT_PANEL = ROOT / "工作区" / "研究工场原生融合_L1_20261123" / "panel_full" / "daily_pv.parquet"


def mock_rdagent() -> None:
    """构造最小假模块，让 crypto_runner.py 能 import 并加载其纯函数。"""
    mods = [
        "rdagent", "rdagent.components", "rdagent.components.coder",
        "rdagent.components.coder.factor_coder", "rdagent.components.coder.factor_coder.config",
        "rdagent.scenarios", "rdagent.scenarios.qlib", "rdagent.scenarios.qlib.developer",
        "rdagent.scenarios.qlib.developer.factor_runner", "rdagent.scenarios.qlib.developer.utils",
        "rdagent.scenarios.qlib.experiment", "rdagent.scenarios.qlib.experiment.factor_experiment",
    ]
    for name in mods:
        sys.modules[name] = types.ModuleType(name)
    cfg = sys.modules["rdagent.components.coder.factor_coder.config"]
    cfg.FACTOR_COSTEER_SETTINGS = types.SimpleNamespace(data_folder="")
    sys.modules["rdagent.scenarios.qlib.developer.factor_runner"].QlibFactorRunner = type("QlibFactorRunner", (), {})
    sys.modules["rdagent.scenarios.qlib.developer.utils"].process_factor_data = lambda exp: None
    sys.modules["rdagent.scenarios.qlib.experiment.factor_experiment"].QlibFactorExperiment = type("QlibFactorExperiment", (), {})


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _maxdiff(a: dict, b: dict) -> tuple[float, list]:
    assert set(a) == set(b), f"键集合不一致: {set(a) ^ set(b)}"
    md, diffs = 0.0, []
    for k in a:
        if pd.isna(a[k]) and pd.isna(b[k]):
            continue
        d = abs(float(a[k]) - float(b[k]))
        md = max(md, d)
        if d > 1e-12:
            diffs.append((k, a[k], b[k], d))
    return md, diffs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="研究工场 · 原生评价层对拍")
    ap.add_argument("--factor", default=str(DEFAULT_FACTOR))
    ap.add_argument("--panel", default=str(DEFAULT_PANEL))
    a = ap.parse_args(argv)

    factor_path, panel_path = Path(a.factor), Path(a.panel)
    if not factor_path.exists() or not panel_path.exists():
        print(f"缺对拍样本：factor={factor_path.exists()} panel={panel_path.exists()}")
        print("用 --factor / --panel 指定，或先在工作区还原 L0/L1 样本")
        return 2

    mock_rdagent()
    orig = load_module(CR, "crypto_runner_orig")
    sys.path.insert(0, str(APP))
    import eval_core

    panel = eval_core.load_panel(panel_path)
    l0 = load_module(factor_path, "probe_factor")
    factor = l0.calculate_factor(panel)
    print(f"panel={panel.shape} factor_nonnull={int(factor.notna().sum())}")

    s_orig, _ = orig.evaluate_factor(factor, panel)
    s_new, _ = eval_core.evaluate_factor(factor, panel)
    md, diffs = _maxdiff(s_orig.to_dict(), s_new.to_dict())
    print(f"[evaluate_factor] keys={len(s_orig)} max_abs_diff={md:.3e} diffs>1e-12={len(diffs)}")
    for k, x, y, d in diffs[:10]:
        print(f"  DIFF {k}: orig={x} new={y} d={d}")

    wins = []
    for start, end, h, tag in [
        ("2021-01-01", "2024-12-31", 1, "dev_h1"),
        ("2021-01-01", "2024-12-31", 5, "dev_h5"),
        ("2025-01-01", "2026-10-31", 1, "oos_h1"),
    ]:
        m1, m2 = orig._stats(factor, panel, start, end, h), eval_core._stats(factor, panel, start, end, h)
        wmd, wd = _maxdiff(m1, m2)
        print(f"[_stats {tag}] keys={len(m1)} max_abs_diff={wmd:.3e} diffs>1e-12={len(wd)}")
        wins.append(wmd)

    ok = md <= 1e-12 and not diffs and all(w <= 1e-12 for w in wins)
    print("PARITY:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
