"""回测管线：策略文件 → run_to_parquet → strategy.exe 撮合 → 摘窄指标。

独立成模块（不放 cli/loop 内）以免相互循环依赖：loop.step 的 backtest 步内建调用它，
cli 只是薄壳。结果只留 perf/stats 等窄指标 —— 方案 §6.4：**代码算数，Agent 解读**。

两条路径（manage 契约 §4）：
- 无 `manage(ctx)`：单遍（entries → 撮合），与既有行为零差异；
- 有 `manage(ctx)`：**两遍** —— 试跑（--trial --emit-state）→ manage 逐事件 → merge →
  终跑；`converge`（默认 1）>1 时按 manage 决策被拒情况迭代收敛。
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


def _run_exe(exe: str, bars: str, decisions: str, fill_mode: str, defer_max: str,
             extra: list[str] | None = None) -> dict[str, Any]:
    """调 strategy.exe backtest，返回 envelope data（失败 → BadArgs）。"""
    cmd = [exe, "backtest", "--bars", bars, "--decisions", decisions,
           "--fill-mode", fill_mode, "--defer-max", defer_max, *(extra or []), "--json"]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if not r.stdout.strip():
        raise BadArgs(f"回测无输出 rc={r.returncode}: {r.stderr[:400]}")
    out = json.loads(r.stdout)
    if not out.get("ok"):
        e = out.get("error") or {}
        raise BadArgs(f"回测失败 {e.get('code')}: {e.get('message')}")
    return out["data"]


def _tstr(times: "Any", t_ty: str) -> "Any":
    """决策时间列 → 与引擎 CAST(time AS VARCHAR) 同格式（日频=YYYY-MM-DD，含时=全时间戳）。"""
    from .managed import fmt_times
    return fmt_times(times, t_ty)


def _count_manage_rejects(data: dict[str, Any], mgr_decisions, t_ty: str) -> int:
    """终跑拒单中归属 manage 决策的数量（按 (time, code, side) 匹配，契约 §4 上报口径）。"""
    if mgr_decisions is None or len(mgr_decisions) == 0:
        return 0
    keys = set(zip(_tstr(mgr_decisions["time"], t_ty),
                   mgr_decisions["ts_code"], mgr_decisions["action"]))
    return sum(1 for r in data.get("rejects", [])
               if (r["decision_time"], r["ts_code"], r["side"]) in keys)


def run_backtest_pipeline(pl: dict[str, Any]) -> dict[str, Any]:
    """pl 需含 strategy（策略文件）与 bars（快照）；可选 out_dir/fill_mode/defer_max/exe/
    converge（manage 迭代上限）/max_positions（缺省读策略 params）。"""
    import pandas as pd

    from .loader import load
    from .runner import run_to_parquet

    strategy_path = str(pl["strategy"])
    bars = str(pl["bars"])
    out_dir = Path(pl.get("out_dir") or Path(strategy_path).parent)
    out_dir.mkdir(parents=True, exist_ok=True)

    strat = load(strategy_path)
    fill_mode = str(pl.get("fill_mode", "close"))  # 闭环默认对齐 sim_train
    defer_max = str(pl.get("defer_max", 0))
    exe = str(pl.get("exe") or STRATEGY_EXE)
    if not Path(exe).exists():
        raise BadArgs(f"strategy 可执行不存在：{exe}（先 build.py build --release）")

    keep = {k: v for k, v in pl.items()
            if k in ("strategy", "bars", "out_dir", "fill_mode", "defer_max")}

    # ---------- 单遍路径（无 manage：零回归） ----------
    if strat.manage is None:
        dec = str(out_dir / "decisions.parquet")
        info = run_to_parquet(strat, bars, dec)
        d = _run_exe(exe, bars, dec, fill_mode, defer_max)
        return {
            **keep,
            "decisions": dec,
            "decision_rows": info["rows"],
            "signal_seconds": round(info["seconds"], 3),
            "perf": d["perf"],
            "stats": d["stats"],
            "trades_head": d["trades"][:5],
        }

    # ---------- 两遍路径（manage 契约 §4） ----------
    from .managed import bars_time_type, merge, run_manage, write_decisions

    entries = str(out_dir / "entries.parquet")
    info = run_to_parquet(strat, bars, entries)
    entries_df = pd.read_parquet(entries)
    # 试跑只喂**买入**（manage 接管出场：信号下跌沿不进试跑，否则试跑持仓被信号卖平）
    buys = entries_df.loc[entries_df["action"] == "buy"]
    if buys.empty:
        raise BadArgs("信号未产生任何买入边沿（entries 无 buy 行）")
    entries_buy = str(out_dir / "entries_buy.parquet")
    write_decisions(buys, bars, entries_buy)
    t_ty = bars_time_type(bars)

    max_pos = int((strat.params or {}).get("max_positions")
                  or pl.get("max_positions") or 0)
    converge = max(1, int(pl.get("converge", 1)))
    extra = ["--max-positions", str(max_pos)] if max_pos else []

    # 试跑（pass 1）：产出状态三件套
    state_dir = out_dir / "manage_state"
    _run_exe(exe, bars, entries_buy, fill_mode, defer_max,
             extra + ["--trial", "--emit-state", str(state_dir)])

    mgr = None
    rounds: list[dict[str, Any]] = []
    cur_state = str(state_dir)
    d: dict[str, Any] = {}
    final_path = str(out_dir / "decisions_final.parquet")
    for i in range(converge):
        mgr = run_manage(strat, cur_state)
        final = merge(entries_df, mgr)
        write_decisions(final, bars, final_path)
        more = i + 1 < converge
        nxt_state = str(out_dir / f"manage_state_r{i + 1}")
        d = _run_exe(exe, bars, final_path, fill_mode, defer_max,
                     extra + (["--trial", "--emit-state", nxt_state] if more else []))
        mr = _count_manage_rejects(d, mgr.decisions, t_ty)
        rounds.append({"round": i + 1, "manage_rejects": mr})
        cur_state = nxt_state
        if mr == 0:
            break

    mr = rounds[-1]["manage_rejects"]
    return {
        **keep,
        "decisions": final_path,
        "entries": entries,
        "decision_rows": info["rows"],
        "signal_seconds": round(info["seconds"], 3),
        "perf": d["perf"],
        "stats": d["stats"],
        "trades_head": d["trades"][:5],
        "manage": {
            "events": mgr.events,
            "decisions": int(len(mgr.decisions)),
            "blocks": len(mgr.blocks),
            "scales": len(mgr.scales),
            "rounds": len(rounds),
            "converged": mr == 0,
            "manage_rejects": mr,
            "state_dir": cur_state,
            "seconds": round(mgr.seconds, 3),
        },
    }
