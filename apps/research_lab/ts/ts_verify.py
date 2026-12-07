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
import re
import sys
from pathlib import Path

import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ts_core_eval as T  # noqa: E402
import ts_evaluator as TE  # noqa: E402  （W21：只为 `_apply_bars_year` 复用同一份频率自愈）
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


def _round_no(p: Path) -> int | None:
    m = re.match(r"factor_r(\d+)\.py$", p.name)
    return int(m.group(1)) if m else None


def read_round_status(run_dir: Path) -> dict[int, dict] | None:
    """读 `round_status.jsonl` ⇒ {轮号: 记录}；**文件不存在 ⇒ None**（旧 run 没有逐轮账）。"""
    f = run_dir / "round_status.jsonl"
    if not f.exists():
        return None
    out: dict[int, dict] = {}
    for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            d = json.loads(ln)
        except Exception:                                       # noqa: BLE001
            continue
        if isinstance(d, dict) and isinstance(d.get("round"), int):
            out[d["round"]] = d
    return out


def select_factors(run_dir: Path) -> tuple[list[Path], list[dict], str]:
    """按 `round_status.jsonl` 选**该评测**的因子；非 `completed` 轮落 partials（不计判档）。

    🔴 语义（2026-12-04 老板「终验不许评超时半成品」/ DEF 待登记）：
      - run **有** `round_status.jsonl` ⇒ 只评 `status == "completed"` 的轮；
        其余（`timeout` / `failed` / `duplicate` / `duplicate_stop` / 账里没有该轮）
        一律进 `partials`，**不进 verdicts、不进判档计数**；
      - run **没有** `round_status.jsonl`（如 2026-11-23 那次）⇒ 评测全部 factor
        （向后兼容：历史 run 的读数逐条不变，不因新判据而改写）。
    返回 (要评测的 factor 列表, partial 记录列表, 口径说明)。
    """
    factors = sorted(run_dir.glob("factor_r*.py"))
    status = read_round_status(run_dir)
    if status is None:
        return factors, [], "无 round_status.jsonl（旧 run）⇒ 评测全部 factor（向后兼容）"
    to_eval: list[Path] = []
    partials: list[dict] = []
    for fp in factors:
        r = _round_no(fp)
        rec = status.get(r) if r is not None else None
        st = (rec or {}).get("status")
        if st == "completed":
            to_eval.append(fp)
        else:
            partials.append({"factor": fp.name, "round": r,
                             "status": st or "no_status",
                             "reasons": ["该轮非 completed（超时/失败/重复），按 partial 排除，不计判档"]})
    return to_eval, partials, f"按 round_status 过滤：评 {len(to_eval)} / partial {len(partials)}"


def eval_all(run_dir: Path, panel_path: Path) -> int:
    panel = T.load_panel(str(panel_path))
    # W21：终验也必须按**实际面板**定频率 —— 否则 4h run 的终验会按 8760 算年化/费用（放大 4 倍）。
    TE.TsEvaluator._apply_bars_year(panel)
    factors, partials, note = select_factors(run_dir)
    print(f"[选因子] {note}")
    if partials:
        pf = run_dir / "partials.jsonl"
        with pf.open("w", encoding="utf-8") as fh:
            for p in partials:
                fh.write(json.dumps(p, ensure_ascii=False) + "\n")
        print(f"⚠ PARTIAL {len(partials)} 个因子被排除（非 completed 轮，不计判档）："
              + ", ".join(f"{p['factor']}({p['status']})" for p in partials) + f" ⇒ {pf.name}")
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
          f"partial={len(partials)} (out={out})")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--panel", required=True, help="全窗口面板 parquet")
    a = ap.parse_args(argv)
    return eval_all(Path(a.run_dir), Path(a.panel))


if __name__ == "__main__":
    raise SystemExit(main())
