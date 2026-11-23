# -*- coding: utf-8 -*-
"""时序多空栈 · agent 自验 oracle（dev-only，风格对齐 apps/research_lab/_oracle.py）。

agent 写完 factor_rN.py 后本地跑：
  python ts_oracle.py factor_rN.py [--panel dev_panel.parquet]
它对本目录的 dev 面板跑 ts_core_eval.evaluate_factor（与终验同一函数、同一 cost），
输出 METRICS={...} 供 agent 自查。🔴 口径一致性：自验与终验都走 ts_core_eval，
没有横截面栈的 h 分层概念，因此不存在"自验 1 根 / 终验按别的持有期"的分歧。

信息隔离：默认只读 dev_panel.parquet（driver 放的 dev 段），agent 看不到 OOS。
不写生产台账、不改 apps/、不 import 横截面 eval。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ts_core_eval as T  # noqa: E402


def _load_factor(path: Path):
    spec = importlib.util.spec_from_file_location("_factor_" + path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.calculate_factor


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("factor")
    ap.add_argument("--panel", default="dev_panel.parquet")
    ap.add_argument("--cost", type=float, default=T.COST_MAKER)
    a = ap.parse_args(argv)

    panel_path = Path(a.panel)
    if not panel_path.is_absolute():
        panel_path = Path.cwd() / panel_path
    if not panel_path.exists():
        print(f"缺 dev 面板：{panel_path}")
        return 2
    panel = T.load_panel(str(panel_path))
    calc = _load_factor(Path(a.factor).resolve())
    f = calc(panel)
    if not isinstance(f, (pd.Series, pd.DataFrame)):
        print("因子必须返回与 panel 同 index 的 Series 或 [exposure,score] DataFrame")
        return 2
    if not f.index.equals(panel.index):
        print(f"因子 index 与 panel 不对齐：{f.shape} vs {panel.shape}")
        return 2

    met, _ = T.evaluate_factor(f, panel, cost=a.cost)
    out = {
        "TS_score": round(float(met["TS_score"]), 4),
        "TS_ann": round(float(met["TS_ann"]), 6),
        "TS_mdd": round(float(met["TS_mdd"]), 6),
        "TS_expo_mean": round(float(met["TS_expo_mean"]), 4),
        "TS_mae_p95": round(float(met["TS_mae_p95"]), 6),
        "TS_fee_drag": round(float(met["TS_fee_drag"]), 6),
        "TS_dd_ratio": round(float(met["TS_dd_ratio"]), 4),
        "TS_pass_seg": int(met["TS_pass_seg"]),
        "TS_holdout_pass": int(met["TS_holdout_pass"]),
        "TS_trades": int(met["TS_trades"]),
        "TS_bars": int(met["TS_bars"]),
        "cost": a.cost,
        "eval": "ts_core_eval.evaluate_factor（自验=终验同口径）",
    }
    # 只用 ascii-safe JSON 输出便于 driver 正则；中文另行列
    print("METRICS=" + json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    # agent 自验判据：样本内至少过 1 段且年化为正、无强平（dev 无 held-out，holdout=0 正常）
    good = (out["TS_ann"] > 0 and out["TS_pass_seg"] >= 1 and int(met["TS_blowups"]) == 0)
    print("DEV_OK=" + ("1" if good else "0"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
