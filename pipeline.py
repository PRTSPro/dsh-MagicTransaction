"""回测管线：策略文件 → run_to_parquet → strategy.exe 撮合 → 摘窄指标。

独立成模块（不放 cli/loop 内）以免相互循环依赖：loop.step 的 backtest 步内建调用它，
cli 只是薄壳。结果只留 perf/stats 等窄指标 —— 方案 §6.4：**代码算数，Agent 解读**。
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from .errors import BadArgs

STRATEGY_EXE = os.environ.get(
    "STRATEGY_EXE",
    r"F:\A-data\scripts\md_tools\target\release\strategy.exe",
)


def run_backtest_pipeline(pl: dict[str, Any]) -> dict[str, Any]:
    """pl 需含 strategy（策略文件）与 bars（快照）；可选 out_dir/fill_mode/defer_max/exe。"""
    from .loader import load
    from .runner import run_to_parquet

    strategy_path = str(pl["strategy"])
    bars = str(pl["bars"])
    out_dir = Path(pl.get("out_dir") or Path(strategy_path).parent)
    out_dir.mkdir(parents=True, exist_ok=True)
    dec = str(out_dir / "decisions.parquet")

    strat = load(strategy_path)
    info = run_to_parquet(strat, bars, dec)

    fill_mode = str(pl.get("fill_mode", "close"))  # 闭环默认对齐 sim_train
    defer_max = str(pl.get("defer_max", 0))
    exe = str(pl.get("exe") or STRATEGY_EXE)
    if not Path(exe).exists():
        raise BadArgs(f"strategy 可执行不存在：{exe}（先 build.py build --release）")
    r = subprocess.run(
        [exe, "backtest", "--bars", bars, "--decisions", dec,
         "--fill-mode", fill_mode, "--defer-max", defer_max, "--json"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if not r.stdout.strip():
        raise BadArgs(f"回测无输出 rc={r.returncode}: {r.stderr[:400]}")
    out = json.loads(r.stdout)
    if not out.get("ok"):
        e = out.get("error") or {}
        raise BadArgs(f"回测失败 {e.get('code')}: {e.get('message')}")
    d = out["data"]
    keep = {k: v for k, v in pl.items()
            if k in ("strategy", "bars", "out_dir", "fill_mode", "defer_max")}
    return {
        **keep,
        "decisions": dec,
        "decision_rows": info["rows"],
        "signal_seconds": round(info["seconds"], 3),
        "perf": d["perf"],
        "stats": d["stats"],
        "trades_head": d["trades"][:5],
    }
