# -*- coding: utf-8 -*-
"""时序多空栈 · evaluate_factor 分段计时基线（诊断工具，不改生产语义）。

背景
----
会话 A（session-15ceccd7）收尾遗留「性能未单独计时」：82.7s/因子的置换病灶
未做分段对照。扶正归位后 perm_pct（30 置换 × 5 段 backtest）已在正式资产
ts_core_eval.py:290，本脚本给它做可重复的分段计时基线。

做法：monkeypatch 包装 ts_core_eval 内的关键函数（forward_ret / to_wide /
split_factor / cap_slots / bt_lev / perm_pct / round_trips / trip_stats /
baseline_mdd），用 perf_counter 累加调用次数与 inclusive 耗时。额外把
perm_pct 内部的 bt_lev 耗时单独分离，避免重复计数。生产函数体一行不改。

判据（可证伪 smoke）：一次 evaluate_factor 后 perm_pct 必须被调 5 次
（3 SCORE + 2 HOLDOUT）、bt_lev 必须 >150 次，否则说明包装失效 ⇒ rc=2。

用法：
  python ts_perf.py [--panel PATH] [--syms N]
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ts_core_eval as T  # noqa: E402
from ts_parity import make_probe_factor  # noqa: E402

_TIMERS: dict[str, list] = {}
_BT_IN_PERM = [0.0]


def _wrap(name: str, label: str | None = None) -> None:
    orig = getattr(T, name)
    label = label or name

    def timed(*a, **kw):
        t0 = time.perf_counter()
        try:
            return orig(*a, **kw)
        finally:
            rec = _TIMERS.setdefault(label, [0, 0.0])
            rec[0] += 1
            rec[1] += time.perf_counter() - t0

    setattr(T, name, timed)


def _wrap_perm() -> None:
    """包装 perm_pct，并分离其内部 bt_lev 耗时。"""
    orig = getattr(T, "perm_pct")

    def timed(*a, **kw):
        t0 = time.perf_counter()
        bt_before = _TIMERS.get("bt_lev", [0, 0.0])[1]
        try:
            return orig(*a, **kw)
        finally:
            rec = _TIMERS.setdefault("perm_pct", [0, 0.0])
            rec[0] += 1
            rec[1] += time.perf_counter() - t0
            _BT_IN_PERM[0] += _TIMERS.get("bt_lev", [0, 0.0])[1] - bt_before

    setattr(T, "perm_pct", timed)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="时序栈 evaluate_factor 分段计时")
    ap.add_argument("--panel", default=str(T.DEFAULT_PANEL))
    ap.add_argument("--syms", type=int, default=None)
    a = ap.parse_args(argv)

    panel = T.load_panel(a.panel)
    if a.syms:
        syms = list(panel.index.get_level_values(0).unique())[:a.syms]
        panel = panel[panel.index.get_level_values(0).isin(syms)].copy()
    f = make_probe_factor(panel)

    # 安装计时包装（bt_lev 先装，perm 内部才能读到其累计值）
    for n in ("forward_ret", "to_wide", "split_factor", "cap_slots",
              "bt_lev", "round_trips", "trip_stats", "baseline_mdd"):
        _wrap(n)
    _wrap_perm()

    t0 = time.perf_counter()
    T.evaluate_factor(f, panel)
    wall = time.perf_counter() - t0

    # ---- smoke：包装是否生效（可证伪）
    perm_n = _TIMERS.get("perm_pct", [0, 0.0])[0]
    bt_n = _TIMERS.get("bt_lev", [0, 0.0])[0]
    if perm_n != 5 or bt_n <= 150:
        print(f"SMOKE FAIL: perm_pct 调用 {perm_n} 次(应 5)、bt_lev {bt_n} 次(应 >150)")
        return 2

    # ---- 分段表
    print(f"样本: {len(panel):,} 行 / {panel.index.get_level_values(0).nunique()} 标的 / panel={a.panel}")
    print(f"{'函数':<14}{'次数':>7}{'累计(s)':>12}{'占比':>9}")
    print("-" * 44)
    for name in ("forward_ret", "to_wide", "split_factor", "cap_slots",
                 "round_trips", "trip_stats", "baseline_mdd", "perm_pct", "bt_lev"):
        cnt, sec = _TIMERS.get(name, [0, 0.0])
        print(f"{name:<14}{cnt:>7}{sec:>12.3f}{sec / wall * 100:>8.1f}%")
    print("-" * 44)
    perm_sec = _TIMERS["perm_pct"][1]
    bt_total = _TIMERS["bt_lev"][1]
    bt_in_perm = _BT_IN_PERM[0]
    print(f"{'wall(总)':<14}{'':>7}{wall:>12.3f}{100.0:>8.1f}%")
    print(f"perm_pct 累计 {perm_sec:.3f}s = wall 的 {perm_sec / wall * 100:.1f}%")
    print(f"bt_lev 累计 {bt_total:.3f}s，其中 perm_pct 内部 {bt_in_perm:.3f}s "
          f"({bt_in_perm / bt_total * 100:.1f}%)")
    print(f"瓶颈: {'perm_pct(置换)' if perm_sec / wall > 0.5 else '非置换段'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
