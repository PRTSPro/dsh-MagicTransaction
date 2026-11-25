# -*- coding: utf-8 -*-
r"""`StrategyContext.stage()` 判据（2026-11-26 · 滞回带持仓的载体）。

## 为什么需要这个能力（病是"策略侧无法表达路径依赖"）

研究层 `eval_core._simulate_multi` 的选股规则是**路径依赖**的：
「进前 k、掉出前 xr 才卖」（滞回带）—— 新集合依赖上一根 bar 的持仓。
引擎的 `target_portfolio` 只吃"每根 bar 的目标权重"、**不吃持仓状态**，
而策略的 `signals(ctx)` 只能返回 `ctx.sql_signal(<一条 SELECT>)`。

⇒ 这种规则用一条纯 `SELECT` 写不出来（要逐 bar 递归，实测 10,400 步 × 92 只
的 DuckDB 递归 CTE 要 **60 s**，且 SQL 可读性归零）。正当分工是：重活仍用
`ctx.sql()` 在 DuckDB 里算，**只剩状态机那一步**在策略里做，结果用 `stage()`
暂存成连接内临时表，`sql_signal()` 一条 SELECT 读出去。

## 本文件的判据（每条都能变红）

1. **正路端到端**：`stage()` 注册的小表 → `sql_signal("… FROM <表>")` → `run_to_parquet`
   产出的 decisions **行数/列值**正确（证明临时表与 `bars` 视图**同一个连接**）；
2. **能 join**：临时表与 `bars` 视图 join 可用（策略真实写法）；
3. **fail-closed 六条**：DataFrame 模式不可用 / 非法表名 / 撞 `bars`·`ind` /
   空表 / 非 DataFrame / 列名重复 —— 每条都必须抛 `BadArgs`（不许静默降级）；
4. **不污染**：`stage()` 不改 `sql_signal()` 的既有语义（同一条 SELECT 直接
   写 `FROM bars` 仍照旧工作）。

用法：`%PY% apps\strategy\tests\test_ctx_stage.py`
退出码：0 全过 / 1 有失败。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

# 仓根走单一来源（门禁「跨盘一致性」：新文件里不写死根字面量）
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / "apps"))
sys.path.insert(0, str(ROOT / "scripts" / "v2"))

import duckdb                                                          # noqa: E402
import pandas as pd                                                     # noqa: E402

from strategy.ctx import StrategyContext                                # noqa: E402
from strategy.errors import BadArgs                                     # noqa: E402
from strategy.loader import load                                        # noqa: E402
from strategy.runner import run_to_parquet                              # noqa: E402

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

PASS = FAIL = SKIP = 0
REPO = Path(__file__).resolve().parents[3]


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}   {detail}")


def raises_bad_args(fn) -> tuple[bool, str]:
    try:
        fn()
    except BadArgs as e:
        return True, str(e)
    except Exception as e:                                              # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"
    return False, "未抛异常"


# ---------------------------------------------------------------- 夹具
def _bars_parquet(dir_: Path) -> str:
    """两标的三根 bar 的快照（够验"临时表能 join bars"）。"""
    rows = []
    for sym in ("BTCUSDT", "ETHUSDT"):
        for i in range(3):
            t = pd.Timestamp("2024-01-01 04:00:00") + pd.Timedelta(hours=4 * i)
            rows.append((sym, t, 10.0, 10.2, 9.8, 10.0, 100.0, 1000.0))
    df = pd.DataFrame(rows, columns=["ts_code", "time", "open", "high", "low",
                                     "close", "vol", "amount"])
    p = dir_ / "bars.parquet"
    con = duckdb.connect(":memory:")
    try:
        con.register("b", df)
        con.execute(f"COPY (SELECT * FROM b) TO '{p.as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()
    return str(p)


def _strategy(dir_: Path, name: str, body: str) -> str:
    p = dir_ / name
    p.write_text(
        'CONFIG = {"name": "t_stage", "freq": "240min", "universe": ["crypto:BTCUSDT"],'
        ' "period": ["20240101", "20240131"], "params": {}}\n'
        'REQUIRES = {"fields": ["close"], "warmup_bars": 0}\n'
        + body,
        encoding="utf-8")
    return str(p)


_STAGE_BODY = '''
def signals(ctx):
    df = pd.DataFrame([{"ts_code": "BTCUSDT", "time": pd.Timestamp("2024-01-01 08:00:00"),
                        "signal": 1, "weight": 0.5}])
    ctx.stage("band", df)
    return ctx.sql_signal("SELECT ts_code, time, signal, weight FROM band")
'''


# ---------------------------------------------------------------- 判据
def case_end_to_end(td: Path) -> None:
    print("\n[1] 正路：stage() 的小表 → sql_signal → run_to_parquet")
    bars = _bars_parquet(td)
    strat = _strategy(td, "_s_stage.py",
                      _STAGE_BODY)
    out = td / "dec_stage.parquet"
    info = run_to_parquet(load(strat), bars, str(out), tmp_dir=td / "tmp")
    n = int(duckdb.connect(":memory:").execute(
        f"SELECT count(*) FROM read_parquet('{out.as_posix()}')").fetchone()[0])
    ok("decisions 落盘且行数 = 暂存表行数（1 行）", n == 1, {"n": n, "info": info})

    con = duckdb.connect(":memory:")
    try:
        row = con.execute(
            f"SELECT signal, weight FROM read_parquet('{out.as_posix()}')").fetchone()
    finally:
        con.close()
    ok("列值直通（signal=1 / weight=0.5）", row == (1, 0.5), row)

    # 能 join bars（策略真实写法：暂存表 × 行情视图同在一条 SQL 里）
    strat2 = _strategy(td, "_s_stage_join.py",
                       'def signals(ctx):\n'
                       '    df = pd.DataFrame([{"ts_code": "BTCUSDT",\n'
                       '        "time": pd.Timestamp("2024-01-01 08:00:00")}])\n'
                       '    ctx.stage("pick", df)\n'
                       '    return ctx.sql_signal("SELECT b.ts_code, b.time, 1 AS signal"\n'
                       '                          " FROM bars b JOIN pick p"\n'
                       '                          "   ON b.ts_code = p.ts_code"\n'
                       '                          "  AND b.time = p.time")\n')
    out2 = td / "dec_join.parquet"
    run_to_parquet(load(strat2), bars, str(out2), tmp_dir=td / "tmp")
    n2 = int(duckdb.connect(":memory:").execute(
        f"SELECT count(*) FROM read_parquet('{out2.as_posix()}')").fetchone()[0])
    ok("暂存表能与 `bars` 视图 join（同一连接）", n2 == 1, {"n": n2})


def case_fail_closed(td: Path) -> None:
    print("\n[2] fail-closed：六种非法用法必须报 BadArgs")
    bars = _bars_parquet(td)
    good = pd.DataFrame([{"ts_code": "BTCUSDT", "n": 1}])

    ctx_df = StrategyContext(bars=pd.read_parquet(bars), freq="240min",
                             requires={"fields": ["close"]})
    hit, msg = raises_bad_args(lambda: ctx_df.stage("band", good))
    ok("DataFrame 模式（没有快照路径）⇒ 拒绝", hit, msg)

    ctx = StrategyContext(bars=bars, freq="240min", requires={"fields": ["close"]})
    for bad_name in ("1bad", "with space", "", "bars", "ind"):
        hit, msg = raises_bad_args(lambda n=bad_name: ctx.stage(n, good))
        ok(f"表名 {bad_name!r} ⇒ 拒绝", hit, msg)

    hit, msg = raises_bad_args(lambda: ctx.stage("band", pd.DataFrame(columns=["a"])))
    ok("空表 ⇒ 拒绝（空表 = 一条决策都没有，不许静默空跑）", hit, msg)

    hit, msg = raises_bad_args(lambda: ctx.stage("band", [1, 2, 3]))
    ok("非 DataFrame ⇒ 拒绝", hit, msg)

    dup = pd.DataFrame([[1, 2]], columns=["a", "a"])
    hit, msg = raises_bad_args(lambda: ctx.stage("band", dup))
    ok("列名重复 ⇒ 拒绝", hit, msg)


def case_no_regression(td: Path) -> None:
    print("\n[3] 不污染：不用 stage() 的策略逐位照旧")
    bars = _bars_parquet(td)
    strat = _strategy(td, "_s_plain.py",
                      'def signals(ctx):\n'
                      '    return ctx.sql_signal("SELECT ts_code, time, 0 AS signal FROM bars")\n')
    out = td / "dec_plain.parquet"
    run_to_parquet(load(strat), bars, str(out), tmp_dir=td / "tmp")
    n = int(duckdb.connect(":memory:").execute(
        f"SELECT count(*) FROM read_parquet('{out.as_posix()}')").fetchone()[0])
    ok("纯 `FROM bars` 的策略不受影响（6 根 bar ⇒ 6 条决策）", n == 6, {"n": n})


def main() -> int:
    print("StrategyContext.stage() 判据 —— 滞回带持仓的载体")
    with tempfile.TemporaryDirectory(prefix="_adata_stage_") as td:
        case_end_to_end(Path(td))
        case_fail_closed(Path(td))
        case_no_regression(Path(td))
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
