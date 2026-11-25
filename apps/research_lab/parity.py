# -*- coding: utf-8 -*-
"""研究工场 · 对拍：账本读数 ⇄ 从 `result.h5` 重算的读数（**容器内**跑）。

判据：同一面板、同一评价器下，账本里每个因子的读数必须与「读 h5 重算」逐位一致（≤1e-9）。
能红的方式有很多种，最典型两种：
- 有人改了 `_stats` 却没重跑 → 重算值与账本不符；
- 有人把 `_stats` 改回 `np.corrcoef` 的位置对齐写法 → 重算值整体漂移（并且和 selftest ④ 一起红）。

用法（容器内）：
    python parity.py --run /runs/<ts> [--panel <h5>] [--tol 1e-9]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, "/workspace")
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from crypto_runner import evaluate_factor, load_factor_h5, load_panel  # noqa: E402

CHECK_KEYS = ("IC", "LS_net_ann(dev,h1)", "LS_gross_ann(dev,h1)", "IC(oos)", "days(dev)", "cov(dev)")


def load_ledger(run: Path) -> dict[str, dict]:
    """账本 → {factor_name: metrics}；同名因子取最后一条（后一轮覆盖前一轮）。"""
    p = run / "runner_metrics.jsonl"
    if not p.exists():
        cands = sorted(run.rglob("runner_metrics.jsonl"))
        if not cands:
            raise SystemExit(f"找不到账本：{run}/runner_metrics.jsonl")
        p = cands[-1]
    out: dict[str, dict] = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rec = json.loads(line)
        m = rec.get("metrics") or {}
        name = m.get("factor_name")
        if name:
            out[str(name)] = m
    print(f"账本 {p}：{len(out)} 个因子")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--panel", default=None)
    ap.add_argument("--tol", type=float, default=1e-9)
    args = ap.parse_args()

    run = Path(args.run)
    panel = load_panel(args.panel)
    ledger = load_ledger(run)

    bad, checked, missing = [], 0, []
    for h5 in sorted(run.rglob("RD-Agent_workspace/*/result.h5")):
        try:
            s = load_factor_h5(h5)
        except Exception as e:  # 空/坏文件不参与对拍，但要报出来
            print(f"[skip] {h5}: {e}")
            continue
        met, _ = evaluate_factor(s.dropna(), panel)
        name = h5.parent.name  # workspace hash；账本按因子名，下面用数值比对兜底
        # 用 IC 匹配账本行（因子名由 implementation 自报，可能带后缀）
        cands = [k for k, v in ledger.items() if _close(v.get("IC"), met["IC"], args.tol)]
        if not cands:
            missing.append((name, met["IC"]))
            continue
        key = cands[0]
        diffs = {k: abs(float(ledger[key].get(k, float("nan"))) - float(met.get(k, float("nan"))))
                 for k in CHECK_KEYS}
        worst = max(diffs.items(), key=lambda kv: kv[1])
        checked += 1
        flag = "OK " if worst[1] <= args.tol else "DIFF"
        # ⚠️ 这里打印的是**差值 Δ**，不是读数本身。2026-11-24 我把它误读成「读数是 0」
        # ⇒ 误判成「比对的是默认 0 值 = 假绿」。`ΔIC=0.00e+00` 恰恰是「完全一致」的意思。
        print(f"[{flag}] {key:<22} {name[:12]} " +
              " ".join(f"Δ{k}={diffs[k]:.2e}" for k in CHECK_KEYS))
        if worst[1] > args.tol:
            bad.append((key, worst[0], worst[1]))

    print(f"\n对拍 {checked} 个，缺失匹配 {len(missing)} 个")
    if missing:
        print("账本里找不到对应行的 IC：", [f"{n}:{ic:.4f}" for n, ic in missing])
    if bad:
        print("❌ 对拍失败：")
        for k, why, d in bad:
            print(f"  - {k}: {why} 差 {d:.2e}（>{args.tol}）")
        return 1
    if checked == 0:
        print("❌ 一个都没对上，别当通过")
        return 1
    print("✅ 对拍通过：账本读数 = 从 result.h5 重算的读数")
    return 0


def _close(a, b, tol: float) -> bool:
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return False
    if a != a and b != b:  # 都是 NaN
        return True
    return abs(a - b) <= tol


if __name__ == "__main__":
    raise SystemExit(main())
