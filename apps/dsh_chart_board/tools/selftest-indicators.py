#!/usr/bin/env python
r"""selftest-indicators.py —— 判据 3：MACD / KDJ 与**独立实现**逐点对拍（误差 ≤ 1e-6）。

分工：
  · 库侧（被测）：`node tools/selftest-indicators.mjs` 从 KLineChart 10.1.0 的 UMD 里取出
    **真实注册的** MACD/KDJ 计算函数（同字节执行），用同一批 bar 算一遍 → indicator_lib.json。
  · 参考侧（本文件）：按 **CN 图表口径的公开定义**独立重写一遍（不引用库代码、不 import 库），
    再用 numpy 逐点比对。

口径（两边必须一致，否则说明"看板画的数不是这套公式"）：
  MACD(12,26,9)：EMA 以**前 N 根的简单均值**起步，之后 alpha = 2/(N+1)；
                 DIF = EMA12(C) − EMA26(C)；DEA = EMA9(DIF)（同样简单均值起步）；
                 柱 = 2 × (DIF − DEA)（CN 口径，与 TradingView 默认的 1×(DIF−DEA) 不同）。
  KDJ(9,3,3)   ：RSV = (C − LLV(L,9)) / (HHV(H,9) − LLV(L,9)) × 100（分母 0 时按 1 处理）；
                 K = ((3−1)×K_prev + RSV) / 3，K_prev 首值 50；
                 D = ((3−1)×D_prev + K) / 3，D_prev 首值 50；J = 3K − 2D；
                 前 8 根（窗口不满 9）无值。

用法：`%PY% apps\dsh_chart_board\tools\selftest-indicators.py`
退出码：0 全过 / 1 超差 / 2 证据缺失。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# 仓根由本文件位置推出（不写盘符字面量 —— 门禁「跨盘一致性」D1 判红，口径见 scripts\v2\路径.py）
ROOT = Path(__file__).resolve().parents[3]
# 证据目录：默认本次实现轮的任务目录；换轮次用环境变量 CHART_BOARD_EVIDENCE 覆盖
EVID = Path(os.environ.get("CHART_BOARD_EVIDENCE") or (ROOT / "工作区" / "K线看板实现_20261112" / "_evidence"))
LIB = EVID / "indicator_lib.json"
TOL = 1e-6


def ema_cn(values: list[float], period: int) -> list[float | None]:
    """EMA with simple-mean seed（CN 图表口径）。前 period-1 根为 None。"""
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    seed = sum(values[:period]) / period
    out[period - 1] = seed
    alpha = 2.0 / (period + 1.0)
    prev = seed
    for i in range(period, len(values)):
        prev = alpha * values[i] + (1.0 - alpha) * prev
        out[i] = prev
    return out


def macd_ref(closes: list[float], fast: int, slow: int, signal: int) -> list[dict]:
    ema_fast = ema_cn(closes, fast)
    ema_slow = ema_cn(closes, slow)
    rows: list[dict] = [{} for _ in closes]
    dif_series: list[float | None] = [None] * len(closes)
    for i in range(len(closes)):
        if ema_fast[i] is not None and ema_slow[i] is not None:
            dif_series[i] = ema_fast[i] - ema_slow[i]
    start = next((i for i, v in enumerate(dif_series) if v is not None), None)
    if start is None:
        return rows
    defined = [v for v in dif_series[start:] if v is not None]
    dea_local = ema_cn(defined, signal)
    for offset, dea in enumerate(dea_local):
        i = start + offset
        dif = dif_series[i]
        rows[i] = {"dif": dif, "dea": dea, "macd": None if dea is None else 2.0 * (dif - dea)}
    return rows


def kdj_ref(highs: list[float], lows: list[float], closes: list[float], n: int, m1: int, m2: int) -> list[dict]:
    rows: list[dict] = [{} for _ in closes]
    prev_k = 50.0
    prev_d = 50.0
    for i in range(len(closes)):
        if i < n - 1:
            continue
        window_high = max(highs[i - n + 1 : i + 1])
        window_low = min(lows[i - n + 1 : i + 1])
        span = window_high - window_low
        denom = 1.0 if span == 0 else span
        rsv = (closes[i] - window_low) / denom * 100.0
        k = ((m1 - 1) * prev_k + rsv) / m1
        d = ((m2 - 1) * prev_d + k) / m2
        rows[i] = {"k": k, "d": d, "j": 3.0 * k - 2.0 * d}
        prev_k, prev_d = k, d
    return rows


def main() -> int:
    if not LIB.exists():
        print(f"[SKIP] 证据缺失：{LIB}（先跑 node tools/selftest-indicators.mjs）")
        return 2
    lib = json.loads(LIB.read_text(encoding="utf-8"))
    bars = lib["bars"]
    closes = [float(b["c"]) for b in bars]
    highs = [float(b["h"]) for b in bars]
    lows = [float(b["l"]) for b in bars]

    m_fast, m_slow, m_signal = lib["params"]["MACD"]
    k_n, k_m1, k_m2 = lib["params"]["KDJ"]
    print(f"证据：{LIB}")
    print(f"  {lib['symbol']}@{lib['freq']}  {lib['barCount']} 根  （库 {lib['library']}）")
    print(f"  参数：MACD({m_fast},{m_slow},{m_signal})  KDJ({k_n},{k_m1},{k_m2})  容差 {TOL:g}")

    macd_ref_rows = macd_ref(closes, m_fast, m_slow, m_signal)
    kdj_ref_rows = kdj_ref(highs, lows, closes, k_n, k_m1, k_m2)

    ok = True
    stats: dict[str, float] = {}

    def compare(name: str, lib_rows: list[dict], ref_rows: list[dict], keys: list[str]) -> None:
        nonlocal ok
        worst = 0.0
        worst_at = None
        undefined_mismatch: list[int] = []
        for i, (left, right) in enumerate(zip(lib_rows, ref_rows)):
            for key in keys:
                lv = left.get(key)
                rv = right.get(key)
                if (lv is None) != (rv is None):
                    undefined_mismatch.append(i)
                    continue
                if lv is None:
                    continue
                diff = abs(float(lv) - float(rv))
                if diff > worst:
                    worst, worst_at = diff, (i, key, lv, rv)
        stats[name] = worst
        state = "PASS" if worst <= TOL and not undefined_mismatch else "FAIL"
        if state == "FAIL":
            ok = False
        print(f"  {state}  {name}: 最大绝对差 {worst:.3e}" + ("（位置/字段见下）" if state == "FAIL" else ""))
        if worst_at is not None and state == "FAIL":
            i, key, lv, rv = worst_at
            print(f"        bar#{i} {key}: lib={lv!r} ref={rv!r}")
        if undefined_mismatch:
            print(f"        [FAIL] 有效区间不一致的 bar 下标：{undefined_mismatch[:8]}")

    compare("MACD", lib["macd"], macd_ref_rows, ["dif", "dea", "macd"])
    compare("KDJ", lib["kdj"], kdj_ref_rows, ["k", "d", "j"])

    # 判据要求：抽 ≥5 点贴对比表（取尾部 5 个"三种值都齐"的 bar）
    def tail_points(lib_rows: list[dict], keys: list[str], count: int) -> list[int]:
        picked: list[int] = []
        for i in range(len(lib_rows) - 1, -1, -1):
            if all(lib_rows[i].get(k) is not None for k in keys):
                picked.append(i)
                if len(picked) == count:
                    break
        return sorted(picked)

    for name, lib_rows, ref_rows, keys in (
        ("MACD", lib["macd"], macd_ref_rows, ["dif", "dea", "macd"]),
        ("KDJ", lib["kdj"], kdj_ref_rows, ["k", "d", "j"]),
    ):
        print(f"\n  {name} 抽样 5 点（lib | ref | 差）：")
        print(f"    {'ts':<20}{'字段':<6}{'库算法':>18}{'独立实现':>18}{'差':>11}")
        for i in tail_points(lib_rows, keys, 5):
            ts = "[ms] " + str(bars[i]["t"])
            for key in keys:
                lv = lib_rows[i][key]
                rv = ref_rows[i][key]
                print(f"    {ts:<20}{key:<6}{float(lv):>18.10g}{float(rv):>18.10g}{abs(float(lv) - float(rv)):>11.1e}")

    print("\n" + ("ALL PASS" if ok else "FAILED") + f"  （容差 {TOL:g}：MACD 最大差 {stats.get('MACD', -1):.2e} / KDJ 最大差 {stats.get('KDJ', -1):.2e}）")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
