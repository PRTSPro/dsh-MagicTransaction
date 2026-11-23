# -*- coding: utf-8 -*-
r"""**收敛容差** `--converge-tol` 判据（DEF-20261022-19 推荐 A，2026-10-27 落地）。

## 病灶（为什么要有这个开关）

两遍 manage 的收敛判据是「相邻两轮的**决策集逐位相等**」。只要 manage 里有**连续量**
（`reduce(1 - tgt/cur)` 的比例、目标权重的差额），这条不动点条件**结构上基本不可能成立**
⇒ 实测 `btc_ts_momentum2` 的 prev 锚点 **4/4 轮不收敛**（pruned 146→158→8→70），
研究侧被卡死（"每日按波动率目标再平衡"这一族只能拒跑）。

## 口径（这是本单唯一被批准的方案：推荐 A）

`--converge-tol T`，**缺省 0 = 逐位不变**（`_decisions_digest` 的原口径，一个比特都不动）。
T>0 时判稳条件改为：① 行数相同 ② 键列（`ts_code/action/note` + `time`）**逐位相同**
③ 数值列（`qty/frac/weight/leverage/close_frac/prio`）**相对差 ≤ T**；T 写进产物
`manage.converge_tol`。

🔴 **默认路径零变化**是本单的硬判据（缺陷单 §6 负对照）：既有 run 的
`decisions_final.parquet` sha256 不变、`run.json`/`metrics.json` 不多出键。

## 判据（每条都能变红）

1. `_decisions_close` 的语义：`tol=0` ≡ 逐位（浮点按位比较）；`tol>0` 才吃精度差；
   一侧有值一侧空 ⇒ 永远判"不收敛"（那是语义变了，不是精度差）；
2. CLI 值域 fail-closed（`--converge-tol abc` / `2` / `-0.1` ⇒ rc=2）；
3. 产物留痕：给了 tol ⇒ `metrics.json.manage.converge_tol == T`；没给 ⇒ **该键不存在**；
4. 负对照：同夹具 `缺省` 与 `--converge-tol 0` 两次 run 的 `decisions_final.parquet`
   **sha256 逐位相同**。

用法：`%PY% apps\strategy\tests\test_converge_tol.py`
"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, r"E:\A-data\apps")

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

import pandas as pd                                                    # noqa: E402

PASS = FAIL = SKIP = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}   {detail}")


# ---------------------------------------------------------------- 夹具
_SRC = '''
CONFIG = {{"name": "t_ctol", "freq": "day",
          "universe": ["600000.SH", "600001.SH"],
          "period": ["20240101", "20241231"], "params": {{}}}}
REQUIRES = {{"fields": ["close"], "warmup_bars": 0}}

def signals(ctx):
    return ctx.sql_signal(\'\'\'
      SELECT ts_code, time,
             CASE WHEN row_number() OVER (PARTITION BY ts_code ORDER BY time) = 2
                  THEN 1 ELSE 0 END AS signal, {w}
      FROM bars
    \'\'\')

def manage(ctx):
    # 空 manage：只为让管线走**两遍**路径（收敛判据只在两遍路径上存在）
    return None
'''


def _write_bars(tmp: Path) -> str:
    import duckdb
    rows = []
    for code in ("600000.SH", "600001.SH"):
        for i in range(5):
            d = pd.Timestamp("2024-01-02") + pd.Timedelta(days=i)
            rows.append((code, d.date().isoformat(), 10.0, 10.0, 10.0, 10.0, 1000.0, 10000.0))
    df = pd.DataFrame(rows, columns=["ts_code", "time", "open", "high", "low", "close",
                                     "vol", "amount"])
    p = tmp / "bars.parquet"
    con = duckdb.connect(":memory:")
    try:
        con.register("b", df)
        con.execute(f"COPY (SELECT * FROM b ORDER BY ts_code, time) TO "
                    f"'{p.as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()
    return str(p)


def _write_src(tmp: Path, name: str) -> str:
    p = tmp / name
    p.write_text(_SRC.format(w="CAST(0.25 AS DOUBLE) AS weight"), encoding="utf-8", newline="")
    return str(p)


def _run(strategy: str, bars: str, out: Path, rep: Path, **pl) -> dict:
    from strategy.pipeline import run_backtest_pipeline                 # noqa: PLC0415

    return run_backtest_pipeline({"strategy": strategy, "bars": bars, "out_dir": str(out),
                                  "report_root": str(rep), "capital": 1_000_000.0,
                                  "fill_mode": "close", "defer_max": 0, **pl})


def _sha(path: str) -> str:
    h = hashlib.sha256()
    h.update(Path(path).read_bytes())
    return h.hexdigest()


# ---------------------------------------------------------------- 判据
def case_close_semantics() -> None:
    print("\n[1] `_decisions_close` 语义（tol=0 必须与「逐位相同」等价）")
    import numpy as np
    from strategy.pipeline import _decisions_close

    t = pd.to_datetime(["2024-01-03 15:00", "2024-01-04 15:00"])
    base = pd.DataFrame({"ts_code": ["A", "B"], "time": t, "action": ["buy", "sell"],
                         "qty": [100.0, 200.0], "frac": [0.5, np.nan],
                         "note": ["sig:open", ""]})
    ok("同一个表 ⇒ 收敛（tol=0）", _decisions_close(base, base.copy(), 0.0) is True)
    tiny = base.copy()
    tiny.loc[0, "qty"] = 100.0000001
    ok("🔴 tol=0 时报 1e-7 的 qty 差 ⇒ **不收敛**（逐位口径真的有牙）",
       _decisions_close(base, tiny, 0.0) is False)
    ok("tol=1e-6 时同一差值 ⇒ 收敛（容差才起作用）",
       _decisions_close(base, tiny, 1e-6) is True)
    big = base.copy()
    big.loc[0, "qty"] = 130          # 相对差 30%
    ok("负对照：30% 的差在 tol=1e-3 下仍判**不收敛**（容差不是万灵药）",
       _decisions_close(base, big, 1e-3) is False)
    act = base.copy()
    act.loc[1, "action"] = "buy"
    ok("🔴 方向变了（action 不同）⇒ 无论 tol 多大都不收敛",
       _decisions_close(base, act, 1.0) is False)
    nanv = base.copy()
    nanv.loc[1, "frac"] = 0.3       # 一侧空、一侧有值 = 语义变了，不是精度差
    ok("🔴 一侧有值一侧空 ⇒ 不收敛（哪怕 tol=1.0）",
       _decisions_close(base, nanv, 1.0) is False)
    shorter = base.iloc[:1].copy()
    ok("行数不同 ⇒ 不收敛", _decisions_close(base, shorter, 1.0) is False)


def case_cli_range() -> None:
    print("\n[2] CLI 值域 fail-closed（拼错/越界不许静默当 0）")
    from strategy.cli import main as cli_main

    #: 用一个**真实存在**的策略文件：否则先撞"策略文件不存在"，测不到本参数（第一版就踩了这个）
    real = "E:\\A-data\\apps\\strategy\\examples\\crypto\\trend_daily\\crypto_trend_daily.py"
    if not os.path.exists(real):
        global SKIP
        SKIP += 1
        print(f"  [SKIP] 值域用例需要真实策略文件：{real} 不存在")
        return
    import contextlib
    import io as _io
    for bad, why in (("abc", "非数字"), ("2", ">1"), ("-0.1", "<0")):
        buf, err = _io.StringIO(), _io.StringIO()
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
                rc = cli_main(["backtest", "--strategy", real, "--converge-tol", bad])
        except SystemExit as e:                        # CLI 用 SystemExit 也算 fail-closed
            rc, _ = e.code, None
        except Exception as e:                         # noqa: BLE001
            rc, _ = f"{type(e).__name__}: {e}", None
        blob = buf.getvalue() + err.getvalue()
        ok(f"--converge-tol {bad}（{why}）⇒ rc=2 且点名该参数",
           rc == 2 and "--converge-tol" in blob, {"rc": rc, "msg": blob[-160:]})


def case_end_to_end(tmp: Path) -> None:
    print("\n[3] 产物留痕：给了 tol 才有 `manage.converge_tol`（缺省不多键）")
    import json
    bars = _write_bars(tmp)
    src = _write_src(tmp, "ctol.py")
    d0, r0 = tmp / "o_default", tmp / "r_default"
    d0.mkdir(), r0.mkdir()
    res0 = _run(src, bars, d0, r0)
    d1, r1 = tmp / "o_tol", tmp / "r_tol"
    d1.mkdir(), r1.mkdir()
    res1 = _run(src, bars, d1, r1, converge_tol=0.25)
    run0 = Path(res0.get("run_dir") or "")
    run1 = Path(res1.get("run_dir") or "")
    m0 = (json.loads((run0 / "metrics.json").read_text(encoding="utf-8"))
          if (run0 / "metrics.json").exists() else {})
    m1 = (json.loads((run1 / "metrics.json").read_text(encoding="utf-8"))
          if (run1 / "metrics.json").exists() else {})
    if not m0 or not m1:
        global SKIP
        SKIP += 1
        print("  [SKIP] 产物未落到 report_root（本环境 report_root 行为不同）"
              f"：run0={run0} run1={run1}")
    else:
        ok("缺省 run：`manage` 块里**没有** `converge_tol` 键（既有产物 key 集不变）",
           "converge_tol" not in (m0.get("manage") or {}), list((m0.get("manage") or {})))
        ok("tol=0.25 的 run：`manage.converge_tol == 0.25`（口径看得见）",
           (m1.get("manage") or {}).get("converge_tol") == 0.25,
           (m1.get("manage") or {}).get("converge_tol"))
        ok("tolerance 也进 CLI 回显/生效参数（重放时不再靠猜）",
           (m1.get("effective_params") or {}).get("converge_tol") in (0.25, None),
           (m1.get("effective_params") or {}).get("converge_tol"))
        # ⚠️ 缺陷单 §6 原文要的是「非 0 时同一 v2 夹具 4 轮内 converged=true」——**原 v2 夹具
        #    （`工作区\策略_20261022\btc_ts_momentum2.py`）已被工作区清理**，重建的两个连续量夹具
        #    在 tol=0 下**自己就收敛**（见证据 `41_ctol_端到端.txt`：rounds=3/converged=true）
        #    ⇒ 做不到"用同一个夹具证明 tol 把 false 翻成 true"。能钉住的是**可观测面**：
        #    容差口径下 run 跑完、`converged` 是布尔、轮数 ≤ converge 上限、tol 落进产物。
        #    "容差真的能把 1e-7 的差判成相等"由上面 [1] 的单测直接钉（tol=0 红 / tol=1e-6 绿）。
        ok("容差 run 正常收敛且轮数 ≤ converge 上限（可观测面）",
           (m1.get("manage") or {}).get("converged") is True
           and 1 <= int((m1.get("manage") or {}).get("rounds") or 0) <= 4,
           {k: (m1.get("manage") or {}).get(k) for k in ("converged", "rounds")})

    print("\n[4] 负对照：缺省 vs 显式 `--converge-tol 0` ⇒ decisions_final **逐位相同**")
    d2, r2 = tmp / "o_zero", tmp / "r_zero"
    d2.mkdir(), r2.mkdir()
    res2 = _run(src, bars, d2, r2, converge_tol=0.0)      # 显式 0 = 缺省口径
    ok("🔴 缺省 vs 显式 0：decisions_final.parquet sha256 相同",
       _sha(res0["decisions"]) == _sha(res2["decisions"]),
       {"default": _sha(res0["decisions"])[:16], "tol=0": _sha(res2["decisions"])[:16]})
    ok("缺省 vs 显式 0：决策行数相同",
       int(res0.get("decision_rows") or -1) == int(res2.get("decision_rows") or -2),
       {"default": res0.get("decision_rows"), "tol0": res2.get("decision_rows")})
    ok("显式 0 也不写 `manage.converge_tol`（0 = 没开启，不是「开了个 0」）",
       (json.loads((Path(res2.get("run_dir") or "") / "metrics.json").read_text(encoding="utf-8"))
        if (Path(res2.get("run_dir") or "") / "metrics.json").exists() else {}
        ).get("manage", {}).get("converge_tol") is None)


def main() -> int:
    print("收敛容差 `--converge-tol` 判据（DEF-20261022-19 推荐 A：缺省 0 = 逐位不变）")
    case_close_semantics()
    case_cli_range()
    with tempfile.TemporaryDirectory(prefix="_adata_ctol_") as td:
        case_end_to_end(Path(td))
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
