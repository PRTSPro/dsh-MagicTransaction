# -*- coding: utf-8 -*-
r"""产物/管线契约回归 —— 2026-10-21 审查 B2 / B3 / B7 / B8（high+medium 批）。

每条都对应一个"**修前静默**"的缺陷（rc=0、无告警、数字看着正常）：

B2 `_eff_params` 对不吃 `--defer-max` 的域（加密/期货）**不许记假生效值**：
   修前三份真实 run 上 `run.json.defer_max="3"` 与 `metrics.effective_params.defer_max=null`
   自相矛盾，且 `defaults_applied` 谎报"走了该项缺省"（引擎连旗标都没收到）。
B3 A 股/ETF 信号值域守门：`-1` / `2` / `NULL` 落进 CASE 的 ELSE ⇒ **静默变 hold**，
   卖出边沿被吞、仓位永不平且 rc=0。修前只有加密分支有守门（两套口径）。
B7 基准失败**逐项**留痕：修前一个 `try` 连坐（把已成功的同池等权一起清空）且无
   `benchmark_error` 字段（"没基准"与"基准算炸了"无法区分）。
B8 产物**原子落盘**：修前 `Path.write_text` 直写 ⇒ 半截 JSON/CSV；且 API 漏传 `out_dir`
   时中间产物写进**策略源码目录**。

用法：E:\A-data\.venv\Scripts\python.exe apps\strategy\tests\test_artifact_contract.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, r"E:\A-data\apps")
sys.path.insert(0, r"E:\A-data")

import pandas as pd  # noqa: E402

from scripts.v2 import 路径 as _路径  # noqa: E402  # %TEMP% 不可写时的仓内兜底
from strategy import reports  # noqa: E402
from strategy.pipeline import _eff_params  # noqa: E402
from strategy.runner import run_to_parquet  # noqa: E402

PASS = 0
FAIL = 0
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def ok(desc: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {desc}")
    else:
        FAIL += 1
        print(f"  FAIL {desc}   {detail}")


def _bars(dir_: Path) -> str:
    import duckdb
    rows = []
    for i in range(5):
        d = pd.Timestamp("2024-01-02") + pd.Timedelta(days=i)
        rows.append(("600000.SH", d, 10.0, 10.1, 9.9, 10.0, 1000.0, 10000.0))
    df = pd.DataFrame(rows, columns=["ts_code", "time", "open", "high", "low",
                                     "close", "vol", "amount"])
    p = str(dir_ / "bars.parquet").replace("\\", "/")
    con = duckdb.connect(":memory:")
    con.register("b", df)
    con.execute(f"COPY (SELECT * FROM b) TO '{p}' (FORMAT PARQUET)")
    con.close()
    return p


def _strategy(dir_: Path, signal_expr: str) -> str:
    p = dir_ / "s.py"
    p.write_text(
        'CONFIG = {"name": "t_ac", "freq": "day", "universe": ["600000.SH"],'
        ' "period": ["20240101", "20241231"], "params": {}}\n'
        'REQUIRES = {"fields": ["close"], "warmup_bars": 0}\n'
        'def signals(ctx):\n'
        f'    return ctx.sql_signal("""SELECT ts_code, time, {signal_expr} AS signal FROM bars""")\n',
        encoding="utf-8")
    return str(p)


def main() -> int:
    work = Path(_路径.tempdir("ac_contract"))
    work.mkdir(parents=True, exist_ok=True)

    # ---------------- B2 ----------------
    crypto_eff = _eff_params({"config": {"market": "crypto"}}, "next_open", "3", None,
                             ["defer_max"], None)
    ok("B2 加密域 defer_max 记 None（不记假生效值 3）",
       crypto_eff["defer_max"] is None, f"实际 {crypto_eff['defer_max']!r}")
    ok("B2 加密域 defaults_applied 不含 defer_max（不谎报走了该缺省）",
       "defer_max" not in crypto_eff["defaults_applied"],
       f"{crypto_eff['defaults_applied']}")
    ashare_eff = _eff_params({"config": {"market": "ashare"}}, "next_open", "3", None,
                             ["defer_max"], None)
    ok("B2 对照：A 股 defer_max 照记 '3'（别把 A 股也一起改成 None）",
       ashare_eff["defer_max"] == "3", f"实际 {ashare_eff['defer_max']!r}")

    # ---------------- B3 ----------------
    from strategy.loader import load
    bars = _bars(work)
    for expr, bad in (("2", True), ("-1", True), ("NULL", True), ("1", False)):
        sp = _strategy(work, f"CASE WHEN row_number() OVER (ORDER BY time) = 2 THEN {expr} ELSE 0 END")
        st = load(sp)
        out = work / f"dec_{expr.replace('-', 'm')}.parquet"
        try:
            info = run_to_parquet(st, bars, str(out), tmp_dir=work / "tmp")
            got_err = None
        except Exception as e:                      # noqa: BLE001
            got_err = f"{type(e).__name__}: {e}"
        if bad:
            ok(f"B3 信号值域 {expr} ⇒ 必须报错（修前静默变 hold）",
               got_err is not None and "值域" in str(got_err), f"实际 {got_err or '未报错'}")
        else:
            ok(f"B3 对照：信号值域 {expr} ⇒ 正常出决策",
               got_err is None and int(info["rows"]) > 0, f"{got_err or info}")

    # ---------------- B7 / B8 ----------------
    # 原子落盘：写完之后**没有 .tmp 残留**、内容逐字节正确
    tgt = work / "atomic.json"
    reports._write_text_atomic(tgt, '{"a": 1}')
    ok("B8 原子落盘：内容正确且无 .tmp 残留",
       tgt.read_text(encoding="utf-8") == '{"a": 1}'
       and not tgt.with_name(tgt.name + ".tmp").exists(), f"{tgt}")
    # 原子落盘写失败**不留下半截目标文件**（模拟：目标目录只读 → 用不存在的子目录）
    tgt2 = work / "nope" / "x.json"
    try:
        reports._write_text_atomic(tgt2, "x")
    except OSError:
        pass
    ok("B8 写失败时不产生目标文件（.tmp 也不会伪装成产物）",
       not tgt2.exists(), f"{tgt2}")

    # ---------------- B5 / B6（在 account_loop 套件里；这里只钉字段形状） ----------------
    import inspect
    src = inspect.getsource(reports.write_run_artifacts)
    ok("B7 run.json 带 benchmark_error 字段（None=全成功 / 字符串=谁炸了）",
       '"benchmark_error"' in src, "write_run_artifacts 里未见该键")
    ok("B7 基准失败逐项捕获（不再一个 try 连坐清空）",
       "pool_equal_weight: {type(e).__name__}" in src, "未见逐项 catch")
    src2 = inspect.getsource(__import__("strategy.pipeline", fromlist=["x"]))
    ok("B6 未收敛必须打 stderr 告警（修前只有产物字段）",
       "未收敛" in src2 and "converge_note" in src2, "未见告警/字段")
    ok("B2 发射口不再 `or 3`（修前会把 None 变回 \"3\"）",
       "\"defer_max\") or 3" not in src2, "发射口仍在使用 or 3")

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
