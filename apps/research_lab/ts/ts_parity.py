# -*- coding: utf-8 -*-
"""时序多空栈 · heldout_metrics ↔ ts_core_eval 侧账本逐位对拍（可证伪）。

背景
----
ts_gate.heldout_metrics() 独立于 evaluate_factor() 重算 held-out 段（oos_h2 /
y2026）读数，供四门 judge 使用。若两者对同一 factor/panel 的公共读数不一致，
则 judge 的依据与口径层发生 divergence —— 必须用逐位对拍堵死。这是会话 A
（session-15ceccd7）收尾遗留的「heldout_metrics 与 ts_core_eval 侧账本未逐位
对拍」验证项。

对拍键（两边都产出；侧账本 _holdout_dump 字段 ↔ heldout_metrics 的 f'{seg}_{k}'）：
  ann      ↔ ann       （价格口径，不含资金费）
  ann_net  ↔ net_ann   （🔴 2026-12-03 起 = 含资金费的净年化）
  fund_ann ↔ fund_ann  （资金费腿年化，负=支出）
  expc     ↔ expc
  fee      ↔ fee
  blew     ↔ blew
（mdd / perm / expo / turn / liq / n / win / pl 只在侧账本；mae_p95 / bars /
  dd_ratio 只在 heldout_metrics —— 非公共键，不纳入逐位对拍。）

判据：每个 HOLDOUT_SEGMENT 的 6 个公共键 max_abs_diff <= 1e-12（blew 整数相等）。
任一超阈 ⇒ rc=1。`--self-test` 用合成变异验证判据能变红（不碰生产代码）。

不写生产台账、不改 apps/ 现有模块、不 import 横截面 eval。

用法：
  python ts_parity.py [--panel PATH] [--syms N]   # 真对拍
  python ts_parity.py --self-test                  # 判据自检（含能变红例）
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ts_core_eval as T  # noqa: E402
import ts_gate as G  # noqa: E402

TOL = 1e-12
# 侧账本字段 → heldout_metrics 字段后缀
KEYMAP = {"ann": "ann", "ann_net": "net_ann", "fund_ann": "fund_ann",
          "expc": "expc", "fee": "fee", "blew": "blew"}


def make_probe_factor(panel: pd.DataFrame) -> pd.DataFrame:
    """确定性探针因子（只依赖 $lsr_pct）：低分位做多 / 高分位做空。

    对拍不要求因子有 alpha，只要非零且能触发 holdout 段计算即可。
    """
    lsr = T.to_wide(panel, "$lsr_pct")
    e = (0.5 - lsr).clip(-1.0, 1.0)
    s = (lsr - 0.5).abs()
    df = pd.DataFrame({"exposure": e.stack(), "score": s.stack()})
    df.index.names = ["datetime", "instrument"]
    return df.swaplevel().sort_index()


def _compare(recs: list[dict], ho: dict) -> tuple[bool, list[str]]:
    """逐位对拍公共键，返回 (全部通过, 逐行判据文本)。"""
    ok, lines = True, []
    by_seg = {r["seg"]: r for r in recs}
    for seg, _, _ in T.HOLDOUT_SEGMENTS:
        if seg not in by_seg:
            ok = False
            lines.append(f"  FAIL  {seg}: 侧账本缺该段记录")
            continue
        rec = by_seg[seg]
        for side_key, ho_key in KEYMAP.items():
            left = float(rec[side_key])
            right = float(ho[f"{seg}_{ho_key}"])
            d = abs(left - right)
            good = bool(d <= TOL)
            ok &= good
            lines.append(f"  {'PASS' if good else 'FAIL'}  {seg}.{ho_key:8s} "
                         f"side={left:.12g} heldout={right:.12g} diff={d:.3e}")
    return bool(ok), lines


def self_test() -> int:
    """判据自检：一致例必须 PASS；任一键变异必须 FAIL（能变红）。"""
    segs = [s for s, _, _ in T.HOLDOUT_SEGMENTS]
    base_recs = [{"seg": seg, "ann": 0.12, "ann_net": 0.09, "fund_ann": -0.03,
                  "expc": 0.003, "fee": 0.05, "blew": 0}
                 for seg in segs]
    ho = {}
    for seg in segs:
        ho.update({f"{seg}_ann": 0.12, f"{seg}_net_ann": 0.09, f"{seg}_fund_ann": -0.03,
                   f"{seg}_expc": 0.003, f"{seg}_fee": 0.05, f"{seg}_blew": 0})
    ok, lines = _compare(base_recs, ho)
    cases = [("完全一致→PASS", ok, True)]

    for seg in segs:
        for key, ho_key, delta in (("ann", "ann", 1e-6), ("ann_net", "net_ann", 1e-6),
                                   ("fund_ann", "fund_ann", 1e-6), ("expc", "expc", 1e-9),
                                   ("fee", "fee", 1e-7), ("blew", "blew", 1)):
            mut_ho = dict(ho)
            mut_ho[f"{seg}_{ho_key}"] = ho[f"{seg}_{ho_key}"] + delta
            got, _ = _compare(base_recs, mut_ho)
            cases.append((f"变异 {seg}.{ho_key}→FAIL", got, False))

    all_ok = True
    for name, got, want in cases:
        good = bool(got) == want
        all_ok &= good
        print(f"  {'PASS' if good else 'FAIL'}  {name}")
    print(f"SELFTEST: {'ALL PASS' if all_ok else 'FAILED'}  ({len(cases)} 例，含 6 个能变红例)")
    return 0 if all_ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="时序栈 heldout 逐位对拍")
    ap.add_argument("--panel", default=str(T.DEFAULT_PANEL))
    ap.add_argument("--syms", type=int, default=None, help="只取前 N 标的（快速烟测）")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()

    panel = T.load_panel(a.panel)
    if a.syms:
        syms = list(panel.index.get_level_values(0).unique())[:a.syms]
        panel = panel[panel.index.get_level_values(0).isin(syms)].copy()
    n_sym = panel.index.get_level_values(0).nunique()
    print(f"对拍样本: {len(panel):,} 行 / {n_sym} 标的 / panel={a.panel}")

    f = make_probe_factor(panel)
    if not np.isfinite(f["exposure"].to_numpy()).any():
        print("探针因子全空，无法对拍")
        return 2

    # 1) evaluate_factor 的 holdout 数值写进临时侧账本
    with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False, encoding="utf-8") as tf:
        ledger_path = Path(tf.name)
    old_ledger = T._HOLDOUT_LEDGER
    T._HOLDOUT_LEDGER = str(ledger_path)
    try:
        T.evaluate_factor(f, panel)
        recs = [json.loads(ln) for ln in ledger_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    finally:
        T._HOLDOUT_LEDGER = old_ledger
        ledger_path.unlink(missing_ok=True)

    # 2) heldout_metrics 独立重算
    ho = G.heldout_metrics(f, panel)

    # 3) 逐位对拍
    ok, lines = _compare(recs, ho)
    print(f"侧账本记录 {len(recs)} 段 / 公共键 {len(KEYMAP)} 个/段:")
    for ln in lines:
        print(ln)
    print("PARITY:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
