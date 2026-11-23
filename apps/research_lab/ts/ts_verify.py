# -*- coding: utf-8 -*-
"""时序多空栈 · 终验（driver-only，全窗口 + OOS 四门守门；agent 看不到）。

风格对齐 apps/research_lab/native_verify.py，但评测走 ts_core_eval + ts_gate：
  对 run 目录里每个 factor_r*.py：
    calculate_factor(full_panel) → ts_core_eval.evaluate_factor（全窗口）
    + ts_gate.heldout_metrics（oos_h2/y2026 数值）→ ts_gate.judge（四门）
    → verdicts.jsonl 追加 {factor, metrics, verdict}
不写生产台账、不改 apps/、不 import 横截面 eval。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ts_core_eval as T  # noqa: E402
import ts_gate as G  # noqa: E402


def _load_factor(path: Path):
    spec = importlib.util.spec_from_file_location("_vf_" + path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.calculate_factor


def eval_factor_file(factor_path: Path, panel: pd.DataFrame) -> dict | None:
    try:
        calc = _load_factor(factor_path)
        f = calc(panel)
        if not isinstance(f, (pd.Series, pd.DataFrame)):
            return {"factor": factor_path.name, "verdict": "淘汰", "reasons": ["因子未返回 Series/DataFrame"]}
        if not f.index.equals(panel.index):
            return {"factor": factor_path.name, "verdict": "淘汰", "reasons": ["因子 index 全窗口不对齐"]}
        met_s, _ = T.evaluate_factor(f, panel)
        met = {k: (v.item() if hasattr(v, "item") else v) for k, v in met_s.items()}
        ho = G.heldout_metrics(f, panel)
        met.update(ho)
        judgement = G.judge(met)
        return {"factor": factor_path.name,
                "TS_score": round(float(met["TS_score"]), 2),
                "TS_ann": round(float(met["TS_ann"]), 6),
                "TS_dd_ratio": round(float(met["TS_dd_ratio"]), 3),
                "verdict": judgement["verdict"],
                "gates": judgement["gates"],
                "reasons": judgement["reasons"]}
    except Exception as e:  # noqa: BLE001 — 终验对单因子 fail-closed 判淘汰，不拖垮其它因子
        return {"factor": factor_path.name, "verdict": "淘汰", "reasons": [f"因子异常: {type(e).__name__}: {e}"]}


def eval_all(run_dir: Path, panel_path: Path) -> int:
    panel = T.load_panel(str(panel_path))
    factors = sorted(run_dir.glob("factor_r*.py"))
    out = run_dir / "verdicts.jsonl"
    counts = {"候选": 0, "观察": 0, "淘汰": 0}
    with out.open("w", encoding="utf-8") as fh:
        for fp in factors:
            rec = eval_factor_file(fp, panel)
            if rec:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                counts[rec["verdict"]] = counts.get(rec["verdict"], 0) + 1
                print(f"{fp.name}: {rec['verdict']} TS_score={rec.get('TS_score')} "
                      f"gates={rec.get('gates')} reasons={rec.get('reasons')}")
    print(f"VERDICTS: 候选={counts['候选']} 观察={counts['观察']} 淘汰={counts['淘汰']} "
          f"(out={out})")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--panel", required=True, help="全窗口面板 parquet")
    a = ap.parse_args(argv)
    return eval_all(Path(a.run_dir), Path(a.panel))


if __name__ == "__main__":
    raise SystemExit(main())
