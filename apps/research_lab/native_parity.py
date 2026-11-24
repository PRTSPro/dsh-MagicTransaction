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


# 对拍基准（原版 crypto_runner 的副本）里没有、但 eval_core 后来新增的键。
# 🔴 白名单**只能加、不能放行任意键** —— 否则"偷偷改键名/多加键"这类事故对拍抓不到（2026-11-24 实测红的教训：
#    eval_core 在 2026-11-23 加入 direction / LS_net_mdd / LS_net_sharpe / mode 之后，本对拍从未实跑，
#    一跑就 `AssertionError: 键集合不一致`）。
_EXTRA_OK_EXACT = {"mode", "direction"}
_EXTRA_OK_PREFIX = ("LS_net_mdd(", "LS_net_sharpe(")


def _maxdiff(a: dict, b: dict) -> tuple[float, list]:
    """对拍：a = 基准（原版），b = 新实现。

    判据：
      · a 的每个键都必须在 b 里（**缺键即红** —— 说明新实现丢了原版输出）；
      · b 多出来的键必须在白名单里（**未登记的额外键即红** —— 说明口径悄悄变了）；
      · 共有键逐位比（NaN 视为相等）。
    """
    missing = set(a) - set(b)
    assert not missing, f"新实现缺键: {sorted(missing)}"
    extra = set(b) - set(a)
    for k in extra:
        assert k in _EXTRA_OK_EXACT or k.startswith(_EXTRA_OK_PREFIX), (
            f"未登记的额外键 {k!r}（新增输出键请先登记到 _EXTRA_OK_EXACT/_EXTRA_OK_PREFIX，"
            f"否则下游 report/verdict 的读数会静默换口径）"
        )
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

    # 🔴 2026-11-23：eval_core 新增「方向自适应」（IC 为负则因子取反，见 evaluate_factor 注释）。
    #   对拍要的是**纯数学等价**，所以这里显式 `direction_adapt=False` 走原逻辑；
    #   方向自适应本身另用三步等价性单独验（见下 parity_direction）。
    s_orig, _ = orig.evaluate_factor(factor, panel)
    s_new, _ = eval_core.evaluate_factor(factor, panel, direction_adapt=False)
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

    # ── 方向自适应等价性（2026-11-23 新增，可证伪）──────────────────────────────
    # 判据：evaluate_factor(f, direction_adapt=True) 必须**逐位等于**原版对 `sign*f` 的计算，
    #       其中 sign = met["direction"]。若方向没真正生效（sign 恒 1）而因子 IC 为负，
    #       这里会大面积超差 ⇒ 能变红。跳过条件：dev IC 恰好为正（此路径 sign=1，与上面已验的等价）。
    nat = eval_core.evaluate_factor(factor, panel, direction_adapt=True)[0].to_dict()
    sign = float(nat.pop("direction", 1.0))
    if sign < 0:
        ref, _ = orig.evaluate_factor(factor * sign, panel)
        dmd, dd = _maxdiff(ref.to_dict(), nat)
        print(f"[direction] sign={sign:+.0f} max_abs_diff={dmd:.3e} diffs>1e-12={len(dd)}")
        for k, x, y, d in dd[:10]:
            print(f"  DIFF {k}: orig(sign*f)={x} new={y} d={d}")
        dir_ok = dmd <= 1e-12 and not dd
    else:
        print(f"[direction] sign={sign:+.0f} 因子 dev IC 为正，方向自适应不改读数（跳过）")
        dir_ok = True

    # ── long（纯做多）接线等价性（2026-11-24 新增，可证伪）────────────────────────
    # 原版 crypto_runner **没有 long 模式**（无对拍对象），所以这里验的是"键接线"而不是逐位复现：
    #   ① evaluate_factor(mode="long") 的四个主口径键必须与 _stats(mode="long") 的 LONG_* **同值**
    #      （指错键 ⇒ 下游 report/verdict 读到多空数，这条会红）；
    #   ② mode="ls" 的键集合里**不得出现 LONG_***（否则上面 _maxdiff 的 set 断言与历史读数可比性都会破）。
    st_l = eval_core._stats(factor, panel, "2021-01-01", "2024-12-31", 1, mode="long")
    ev_l = eval_core.evaluate_factor(factor, panel, mode="long")[0].to_dict()
    wire = {
        "1day.excess_return_with_cost.annualized_return": "LONG_net_ann",
        "1day.excess_return_with_cost.max_drawdown": "LONG_net_mdd",
        "1day.excess_return_without_cost.annualized_return": "LONG_gross_ann",
        "1day.excess_return_without_cost.max_drawdown": "LONG_gross_mdd",
    }
    bad_wire = []
    for k_dst, k_src in wire.items():
        av, bv = float(ev_l.get(k_dst, "nan")), float(st_l.get(k_src, "nan"))
        if not (abs(av - bv) <= 1e-12):
            bad_wire.append((k_dst, k_src, av, bv))
    wmax = max((abs(x[2] - x[3]) for x in bad_wire), default=0.0)
    print(f"[long 接线] 键对数=4 不符={len(bad_wire)} max_abs_diff={wmax:.3e}")
    for k, s, x, y in bad_wire[:5]:
        print(f"  WIRE {k} != {s}: ev={x} stats={y}")
    lk = [k for k in s_orig.index if k.startswith("LONG_")]
    print(f"[long 隔离] ls 模式的 LONG_* 键数={len(lk)}（必须 0）")
    long_ok = not bad_wire and not lk

    ok = md <= 1e-12 and not diffs and all(w <= 1e-12 for w in wins) and dir_ok and long_ok
    print("PARITY:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
