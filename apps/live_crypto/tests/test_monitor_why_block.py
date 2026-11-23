# -*- coding: utf-8 -*-
r"""test_monitor_why_block.py —— 仪表台「为什么这轮没触发」(`monitor._why_block`) 的**尺寸列口径**回归。

跑法：`%PY% apps\live_crypto\tests\test_monitor_why_block.py`

## 为什么要有这个文件（2026-11-17 事故）

老板在仪表台「实盘 · 加密」页看到的是：

    为什么没触发
    gross 0.2000 · 读决策表失败（ArrowInvalid: No match for FieldRef.Name(weight) in ...）

根因：`_why_block` 读引擎决策表时**硬写** `columns=["ts_code","time","signal","weight","prio"]`，
而现役 magic 策略是 **frac 口径**，`dec_magic.parquet` 实有列里根本没有 `weight`
（实测 `ts_code,time,signal,qty,prio,frac,leverage,action,note,step,reduce_only`）
⇒ pyarrow 在**建列投影**阶段就抛 `ArrowInvalid`，整块诊断永久失效（不是偶发、与数据内容无关）。

修法 = **按真实 schema 选尺寸列**（`weight` 有就用，没有回退 `frac`，都没有就明说），
并把"用的是哪一列"原样写进 `basis` / `size_col` —— `frac`（单只资金占比）与
`weight`（目标权重）不是一个概念，**不许把 frac 冒充 weight**（AGENTS.md 硬性约定 3b）。

## 判据取向（改回去必红）

| 用例 | 把哪一处改回去会红 |
|:--|:--|
| `T1_frac_schema_no_failure` | 尺寸列改回硬写 `weight`（T1 立刻 `读决策表失败`） |
| `T2_frac_not_called_weight` | 把 `frac` 直接当 `weight` 报告（basis/size_col 会说谎） |
| `T3_weight_schema_still_works` | 只认 `frac`、把老 `weight` 决策表搞坏 |
| `T4_no_size_col_explained` | 无尺寸列时静默给空表（不解释） |
| `T5_prio_flat_explained` | prio 无区分度时编造"最接近的标的" |
| `T6_missing_parquet_explained` | 决策表不存在时静默无语 |
| `T7_order_and_window` | 排序/`bars_since_last_signal` 口径被改 |
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto import monitor  # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f" —— {detail}" if detail else ""))


BAR0 = "2026-11-17T00:00:00"
BAR1 = "2026-11-17T00:05:00"


def _write_dec(state_dir: Path, rows: list[dict], cols: list[str]) -> Path:
    """按**给定列集合**落一张决策表（模拟不同引擎口径的真实 schema）。"""
    import pandas as pd                                # noqa: PLC0415

    dec_dir = state_dir / "magic_work"
    dec_dir.mkdir(parents=True, exist_ok=True)
    dec = dec_dir / "dec_magic.parquet"
    pd.DataFrame([{c: r.get(c) for c in cols} for r in rows]).to_parquet(dec, index=False)
    return dec


def _res(targets: dict[str, float] | None = None, gross: float = 0.0) -> dict:
    """本轮引擎输出（够 `_why_block` 用的最小形状）。"""
    return {"targets": targets if targets is not None else {}, "gross": gross}


#: 现役 magic 策略决策表的**真实列**（frac 口径；2026-11-17 实测自本机 state 目录）
FRAC_COLS = ["ts_code", "time", "signal", "qty", "prio", "frac", "leverage", "action"]


def _frac_rows() -> list[dict]:
    # prio 有区分度：BTC -0.80（绝对值最大）、ETH 0.30、SOL -0.10、DOGE 0.05
    return [
        {"ts_code": "BTCUSDT", "time": BAR0, "signal": 0, "qty": 0.0, "prio": -0.80,
         "frac": 0.10, "leverage": 2, "action": "hold"},
        {"ts_code": "ETHUSDT", "time": BAR0, "signal": 0, "qty": 0.0, "prio": 0.30,
         "frac": 0.08, "leverage": 2, "action": "hold"},
        {"ts_code": "SOLUSDT", "time": BAR0, "signal": 0, "qty": 0.0, "prio": -0.10,
         "frac": 0.06, "leverage": 2, "action": "hold"},
        {"ts_code": "DOGEUSDT", "time": BAR0, "signal": 0, "qty": 0.0, "prio": 0.05,
         "frac": 0.04, "leverage": 2, "action": "hold"},
    ]


def T1_frac_schema_no_failure() -> None:
    print("\n[T1 frac 口径决策表能读（旧代码在这必炸）]")
    with tempfile.TemporaryDirectory() as td:
        sd = Path(td)
        _write_dec(sd, _frac_rows(), FRAC_COLS)
        out = monitor._why_block(_res({"BTCUSDT": 0.0}), state_dir=sd,
                                 strategy_path=sd / "no_such_strategy.py")
    why = str(out.get("closest_why") or "")
    check("T1_no_read_failure", "读决策表失败" not in why and "ArrowInvalid" not in why, f"closest_why={why!r}")
    check("T1_size_col_is_frac", out.get("size_col") == "frac", f"size_col={out.get('size_col')!r}")
    check("T1_signal_true_now_computed", out.get("signal_true_now") == 0,
          f"signal_true_now={out.get('signal_true_now')!r}（None ⇒ 决策表那段没跑通）")
    closest = out.get("closest") or []
    check("T1_closest_rows", len(closest) == 4, f"closest={closest!r}")


def T2_frac_not_called_weight() -> None:
    print("\n[T2 frac 不许冒充 weight]")
    with tempfile.TemporaryDirectory() as td:
        sd = Path(td)
        _write_dec(sd, _frac_rows(), FRAC_COLS)
        out = monitor._why_block(_res(), state_dir=sd, strategy_path=sd / "s.py")
    row = (out.get("closest") or [{}])[0]
    check("T2_row_size_col", row.get("size_col") == "frac", f"row={row!r}")
    # 尺寸值必须是 frac 列的值（BTC 0.10），不是 frac×lev(0.20) 这种"换算过的目标权重"
    check("T2_row_size_is_frac_value", abs(float(row.get("size") or 0) - 0.10) < 1e-12, f"row={row!r}")
    basis = str(out.get("basis") or "")
    check("T2_basis_says_frac", "frac" in basis, f"basis={basis!r}")
    check("T2_basis_warns_not_weight", "frac×leverage" in basis or "frac x leverage" in basis,
          f"basis={basis!r}（必须提醒 frac×lev 才是目标权重）")


def T3_weight_schema_still_works() -> None:
    print("\n[T3 老 weight 口径决策表照旧能读]")
    cols = ["ts_code", "time", "signal", "prio", "weight"]
    rows = [{"ts_code": "BTCUSDT", "time": BAR0, "signal": 1, "prio": 0.9, "weight": 0.25},
            {"ts_code": "ETHUSDT", "time": BAR0, "signal": 0, "prio": 0.2, "weight": 0.10}]
    with tempfile.TemporaryDirectory() as td:
        sd = Path(td)
        _write_dec(sd, rows, cols)
        out = monitor._why_block(_res(), state_dir=sd, strategy_path=sd / "s.py")
    check("T3_size_col_is_weight", out.get("size_col") == "weight", f"size_col={out.get('size_col')!r}")
    row = (out.get("closest") or [{}])[0]
    check("T3_size_is_weight_value", abs(float(row.get("size") or 0) - 0.25) < 1e-12, f"row={row!r}")
    check("T3_signal_true_now", out.get("signal_true_now") == 1, f"signal_true_now={out.get('signal_true_now')!r}")


def T4_no_size_col_explained() -> None:
    print("\n[T4 既无 weight 也无 frac ⇒ 明说，不静默]")
    cols = ["ts_code", "time", "signal", "prio", "qty"]
    rows = [{"ts_code": "BTCUSDT", "time": BAR0, "signal": 0, "prio": 0.5, "qty": 1.0}]
    with tempfile.TemporaryDirectory() as td:
        sd = Path(td)
        _write_dec(sd, rows, cols)
        out = monitor._why_block(_res(), state_dir=sd, strategy_path=sd / "s.py")
    why = str(out.get("closest_why") or "")
    check("T4_explained", "weight" in why and "frac" in why, f"closest_why={why!r}")
    check("T4_closest_null", out.get("closest") is None, f"closest={out.get('closest')!r}")


def T5_prio_flat_explained() -> None:
    print("\n[T5 prio 无区分度 ⇒ 不编造最接近标的]")
    rows = [dict(r, prio=0.0) for r in _frac_rows()]
    with tempfile.TemporaryDirectory() as td:
        sd = Path(td)
        _write_dec(sd, rows, FRAC_COLS)
        out = monitor._why_block(_res(), state_dir=sd, strategy_path=sd / "s.py")
    check("T5_closest_null", out.get("closest") is None, f"closest={out.get('closest')!r}")
    check("T5_explained", "区分度" in str(out.get("closest_why") or ""), f"closest_why={out.get('closest_why')!r}")
    check("T5_size_col_still_reported", out.get("size_col") == "frac", f"size_col={out.get('size_col')!r}")


def T6_missing_parquet_explained() -> None:
    print("\n[T6 决策表不存在 ⇒ 明说]")
    with tempfile.TemporaryDirectory() as td:
        sd = Path(td)
        out = monitor._why_block(_res(), state_dir=sd, strategy_path=sd / "s.py")
    check("T6_explained", "不存在" in str(out.get("closest_why") or ""), f"closest_why={out.get('closest_why')!r}")
    check("T6_no_crash_fields", out.get("closest") is None and out.get("size_col") is None,
          f"closest={out.get('closest')!r} size_col={out.get('size_col')!r}")


def T7_order_and_window() -> None:
    print("\n[T7 |prio| 降序 + bars_since_last_signal 口径]")
    # 最新 bar（BAR1）= 引擎真正要看的那根：prio 故意打乱成 ETH/SOL/BTC/DOGE，
    # 排序必须按 |prio| 降序 ⇒ BTC(-0.80) 在前，而不是"行号靠前的在前"
    latest = [
        {"ts_code": "ETHUSDT", "time": BAR1, "signal": 0, "qty": 0.0, "prio": 0.30,
         "frac": 0.08, "leverage": 2, "action": "hold"},
        {"ts_code": "SOLUSDT", "time": BAR1, "signal": 0, "qty": 0.0, "prio": -0.10,
         "frac": 0.06, "leverage": 2, "action": "hold"},
        {"ts_code": "BTCUSDT", "time": BAR1, "signal": 0, "qty": 0.0, "prio": -0.80,
         "frac": 0.10, "leverage": 2, "action": "hold"},
        {"ts_code": "DOGEUSDT", "time": BAR1, "signal": 0, "qty": 0.0, "prio": 0.05,
         "frac": 0.04, "leverage": 2, "action": "hold"},
    ]
    older = [dict(r, time=BAR0, signal=0, prio=0.0) for r in _frac_rows()]
    with tempfile.TemporaryDirectory() as td:
        sd = Path(td)
        _write_dec(sd, older + latest, FRAC_COLS)
        out = monitor._why_block(_res(), state_dir=sd, strategy_path=sd / "s.py")
    order = [r.get("symbol") for r in (out.get("closest") or [])]
    check("T7_latest_bar_rows", len(order) == 4, f"closest={out.get('closest')!r}")
    check("T7_order_by_abs_prio", order == ["BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT"], f"order={order!r}")
    check("T7_older_bar_not_used", out.get("closest_why") is None,
          f"closest_why={out.get('closest_why')!r}（旧 bar 的 prio 全 0；若拿旧 bar 排序会误判无区分度）")
    check("T7_last_signal_none", out.get("last_signal_bar") is None, f"last_signal_bar={out.get('last_signal_bar')!r}")

    # 最新 bar 的 prio 全 0（无区分度）⇒ 明说，不给"最接近标的"
    flat = [dict(r, time=BAR1, signal=0, prio=0.0) for r in _frac_rows()]
    with tempfile.TemporaryDirectory() as td:
        sd = Path(td)
        _write_dec(sd, flat, FRAC_COLS)
        outf = monitor._why_block(_res(), state_dir=sd, strategy_path=sd / "s.py")
    check("T7_flat_latest_bar_closest_null", outf.get("closest") is None, f"closest={outf.get('closest')!r}")
    check("T7_flat_latest_bar_explained", "区分度" in str(outf.get("closest_why") or ""),
          f"closest_why={outf.get('closest_why')!r}")

    # 旧 bar 有信号、之后还有 1 根 bar ⇒ bars_since_last_signal == 1
    rows2 = _frac_rows()
    rows2[0]["signal"] = 1                                # BAR0 有信号
    rows2 += [dict(r, time=BAR1, signal=0, prio=0.0) for r in _frac_rows()]
    with tempfile.TemporaryDirectory() as td:
        sd = Path(td)
        _write_dec(sd, rows2, FRAC_COLS)
        out2 = monitor._why_block(_res(), state_dir=sd, strategy_path=sd / "s.py")
    check("T7_last_signal_bar", str(out2.get("last_signal_bar")) == BAR0, f"last_signal_bar={out2.get('last_signal_bar')!r}")
    check("T7_bars_since", out2.get("bars_since_last_signal") == 1, f"bars_since={out2.get('bars_since_last_signal')!r}")


def main() -> int:
    print("=" * 78)
    print("monitor._why_block 尺寸列口径回归（2026-11-17 仪表台「读决策表失败」事故）")
    print("=" * 78)
    for fn in (T1_frac_schema_no_failure, T2_frac_not_called_weight, T3_weight_schema_still_works,
               T4_no_size_col_explained, T5_prio_flat_explained, T6_missing_parquet_explained,
               T7_order_and_window):
        fn()
    print("\n" + "-" * 78)
    print(f"结果：PASS {PASS} · FAIL {FAIL}")
    print("-" * 78)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
