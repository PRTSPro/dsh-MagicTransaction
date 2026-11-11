# -*- coding: utf-8 -*-
r"""decisions **列契约写入侧**判据（DEF-20261026-20 的 Python 半边，2026-10-27 新增）。

## 为什么需要这个文件（病是"半个闭环"）

`crypto_boll_ub_4h.py` 曾写 `{sl} AS stop_loss` 而**全链路无人读**它（别提"设了 15% 止损"，
实际没有；`sl=0.15/0.01/0.0` 三次回测**逐位相同**）。两个半边：

- **引擎半边**（2026-10-26 已落地）：Rust 三引擎读 decisions 时按白名单校验，契约外列 ⇒
  `bad_args` 点名（`engine.rs:305` / `engine_crypto.rs:1261` / `engine_fut.rs:459`）；
- **写入半边**（本文件钉的那个）：`stop_loss` 这类列**到不了引擎** —— `runner.run_to_parquet`
  的 `COPY (SELECT …)` 与 `managed.merge/write_decisions` 的投影都只挑已声明列，
  其余列**在 Python 侧就静默消失**。引擎白名单再严也看不见一个没写进文件的列
  ⇒ 只修引擎 = 半个闭环。判据 = `decision_cols.warn_extra`（stderr 一行 + `extra_cols` 进产物）。

## 本文件的判据（每条都能变红）

1. **纯函数**：`split_extra` 的差集口径（契约列/诊断列族/`step` 各有归属）；
2. **端到端·能变红**：信号 SQL 多写 `0.15 AS stop_loss` ⇒ `run_to_parquet` 返回
   `extra_cols == ["stop_loss"]`、stderr 点名、**decisions 文件里没有该列**（= 静默丢弃的实证）；
3. **负对照**：同一策略不写装饰列 ⇒ `extra_cols == []` 且 stderr 一个字都不出（判据不是永真）；
4. **诊断列族**：`c001_top_n` 走 `diag_cols`（放行但计数，与契约校验器同口径）；
5. **merge 侧**：manage 决策里多写的列同样被点名（那里才是两遍路径的 drop 现场）；
6. **契约漂移**：`DECISION_COLUMNS` 必须与 `scripts\v2\策略契约\契约校验.py` 的**逐项相同**；
7. **存量零误伤**：抽 300 份真实 `decisions_final.parquet`（`ADATA_DECISION_COLS_FULL=1` 跑全量
   4,209 份），`extra_cols` 必须**一条都不出** —— 这是"上线不误伤历史产物"的唯一实测证据。

用法：`%PY% apps\strategy\tests\test_decision_cols.py`
      `ADATA_DECISION_COLS_FULL=1 %PY% …\test_decision_cols.py`（全量存量扫描，约 3~5 分钟）
退出码：0 全过 / 1 有失败。
"""
from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, r"E:\A-data\apps")
sys.path.insert(0, r"E:\A-data")

import pandas as pd                                                   # noqa: E402

from strategy import decision_cols as DC                             # noqa: E402
from strategy.loader import load                                     # noqa: E402
from strategy.runner import run_to_parquet                            # noqa: E402

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

PASS = FAIL = SKIP = 0
# 从本文件位置推仓根（**不写盘符字面量** —— 门禁「跨盘一致性」的路径棘轮会把新增字面量当场判红）
REPO = Path(__file__).resolve().parents[3]


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}   {detail}")


def skip(desc: str, why: str) -> None:
    global SKIP
    SKIP += 1
    print(f"  [SKIP] {desc}   {why}")


# ---------------------------------------------------------------- 夹具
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
    try:
        con.register("b", df)
        con.execute(f"COPY (SELECT * FROM b) TO '{p}' (FORMAT PARQUET)")
    finally:
        con.close()
    return p


def _strategy(dir_: Path, name: str, extra_cols: str) -> str:
    """信号 SQL 末尾**追加**列片段（`extra_cols` 为空 ⇒ 干净策略，用于负对照）。"""
    p = dir_ / name
    p.write_text(
        'CONFIG = {"name": "t_dcols", "freq": "day", "universe": ["600000.SH"],'
        ' "period": ["20240101", "20241231"], "params": {}}\n'
        'REQUIRES = {"fields": ["close"], "warmup_bars": 0}\n'
        'def signals(ctx):\n'
        '    return ctx.sql_signal("""SELECT ts_code, time,\n'
        '        CASE WHEN row_number() OVER (PARTITION BY ts_code ORDER BY time) = 2\n'
        '             THEN 1 ELSE 0 END AS signal' + extra_cols + '\n'
        '      FROM bars""")\n',
        encoding="utf-8")
    return str(p)


def _run(strategy: str, bars: str, out: Path) -> tuple[dict, str]:
    """跑一次 `run_to_parquet`，把 stderr 一并捕获（判"是否出声"）。"""
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        info = run_to_parquet(load(strategy), bars, str(out),
                              tmp_dir=out.parent / "tmp")
    return info, buf.getvalue()


def _cols(path: str) -> "list[str]":
    import duckdb
    con = duckdb.connect(":memory:")
    try:
        return [r[0] for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{Path(path).as_posix()}')").fetchall()]
    finally:
        con.close()


# ---------------------------------------------------------------- 判据
def case_unit() -> None:
    print("\n[1] 纯函数：差集口径（契约列 / 诊断列族 / 设计内丢弃）")
    sus, diag = DC.split_extra(["ts_code", "time", "signal", "qty", "stop_loss"],
                               consumed=DC.SIGNAL_SQL_COLS)
    ok("信号 SQL 口径：`stop_loss` 判为可疑列（引擎不读 ⇒ 会被丢弃）",
       sus == ["stop_loss"] and diag == [], {"suspect": sus, "diag": diag})
    sus2, diag2 = DC.split_extra(["signal", "weight", "prio", "leverage"],
                                 consumed=DC.SIGNAL_SQL_COLS)
    ok("负对照：契约内的透传列一个都不报（判据不是有列就喊）",
       sus2 == [] and diag2 == [], {"suspect": sus2, "diag": diag2})
    sus3, diag3 = DC.split_extra(["stop_loss", "c001_top_n", "c000_hold_days"],
                                 consumed=DC.SIGNAL_SQL_COLS)
    ok("诊断列族 `c<三位数字>_` 走 diag（放行但计数），与非契约列分开",
       sus3 == ["stop_loss"] and diag3 == ["c001_top_n", "c000_hold_days"],
       {"suspect": sus3, "diag": diag3})
    sus4, _ = DC.split_extra(["step", "reduce_only", "close_frac"],
                             consumed=DC.DECISION_COLUMNS)
    ok("`step` 是**设计内**不落盘列 ⇒ 不报警（test_layers[4] 钉的就是它不落盘）",
       sus4 == [], sus4)
    merged = DC.merge_audits({"stage": "signals", "extra_cols": ["stop_loss"], "diag_cols": []},
                             {"stage": "merge", "extra_cols": ["stop_loss"], "diag_cols": []},
                             None, {})
    ok("merge_audits：多阶段同名列去重 + 阶段留痕",
       merged == {"extra_cols": ["stop_loss"],
                  "extra_cols_sites": {"merge": ["stop_loss"], "signals": ["stop_loss"]}},
       merged)
    ok("merge_audits：一条发现都没有 ⇒ 返回空 dict（干净 run 的产物 key 集不变）",
       DC.merge_audits(None, {}) == {}, DC.merge_audits(None, {}))


def case_end_to_end(tmp: Path) -> None:
    print("\n[2] 端到端（能变红）：信号 SQL 多写 `stop_loss` ⇒ 必须点名 + 该列确实被丢弃")
    bars = _bars(tmp)
    DC.reset_printed()
    info, err = _run(_strategy(tmp, "s_sl.py", ",\n        0.15 AS stop_loss"), bars,
                     tmp / "d_sl")
    ok("🔴 返回 extra_cols == ['stop_loss']（写入侧点出来了）",
       info.get("extra_cols") == ["stop_loss"], info)
    ok("🔴 stderr 点名 `stop_loss` 且说明「引擎不读」",
       "stop_loss" in err and "不是 decisions 契约列" in err, err[-300:])
    cols = _cols(info["path"])
    ok("🔴 决定性实证：decisions 文件里**没有** stop_loss 列（引擎白名单看不见它）",
       "stop_loss" not in cols, cols)

    print("\n[3] 负对照：不写装饰列 ⇒ 一条发现都不出（判据不是永真）")
    DC.reset_printed()
    info2, err2 = _run(_strategy(tmp, "s_clean.py", ""), bars, tmp / "d_clean")
    ok("干净策略 extra_cols == []", info2.get("extra_cols") == [], info2)
    ok("干净策略 stderr 零告警（否则告警会变成背景噪声）",
       "decisions 列审计" not in err2, err2[-200:])

    print("\n[4] 诊断列族：计数可见，但不混进 extra_cols")
    DC.reset_printed()
    info3, err3 = _run(_strategy(tmp, "s_diag.py", ",\n        1 AS c001_top_n"), bars,
                       tmp / "d_diag")
    ok("`c001_top_n` 进 diag_cols（`extra_cols` 里没有它）",
       info3.get("diag_cols") == ["c001_top_n"] and info3.get("extra_cols") == [], info3)
    ok("stderr 明确说它是诊断列家族（放行但计数）",
       "c001_top_n" in err3 and "诊断列" in err3, err3[-300:])


def case_merge(tmp: Path) -> None:
    print("\n[5] 两遍路径：manage 决策里多写的列（merge 的 drop 现场）同样被点名")
    from strategy.managed import ManageResult, merge
    t = pd.Timestamp("2024-01-03")
    entries = pd.DataFrame({"ts_code": ["600000.SH"], "time": [t], "action": ["buy"],
                            "qty": [pd.NA], "frac": [pd.NA], "note": ["sig:open"]})
    mdec = pd.DataFrame({"ts_code": ["600000.SH"], "time": [t], "action": ["sell"],
                         "qty": [100], "note": ["mg:exit"],
                         "stop_loss": [0.15]})           # ← 装饰列
    diag: dict = {}
    DC.reset_printed()
    out = merge(entries, ManageResult(decisions=mdec), out_diag=diag)
    ok("🔴 merge 回填 extra_cols == ['stop_loss']", diag.get("extra_cols") == ["stop_loss"], diag)
    ok("🔴 合并结果里没有 stop_loss（确实是 drop 而不是透传）",
       "stop_loss" not in out.columns, list(out.columns))

    print("\n[6] 负对照：不带装饰列的 manage 决策 ⇒ 无发现")
    mdec2 = mdec.drop(columns=["stop_loss"])
    diag2: dict = {}
    DC.reset_printed()
    merge(entries, ManageResult(decisions=mdec2), out_diag=diag2)
    ok("干净 manage ⇒ extra_cols 为空", diag2.get("extra_cols") == [], diag2)


def case_contract_drift() -> None:
    print("\n[7] 契约漂移：`DECISION_COLUMNS` 必须与契约校验器逐项相同（单一来源）")
    p = REPO / "scripts" / "v2" / "策略契约" / "契约校验.py"
    if not p.exists():
        skip("契约校验器存在且列集合一致", f"文件不在：{p}")
        return
    import importlib.util
    spec = importlib.util.spec_from_file_location("_contract_check", p)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)                      # type: ignore[union-attr]
    except Exception as e:                                # noqa: BLE001
        skip("契约校验器可导入", f"{type(e).__name__}: {e}")
        return
    theirs = tuple(getattr(mod, "DECISION_COLUMNS", ()))
    ok("🔴 两个白名单逐项相同（改一处必须同时改另一处，否则这里红）",
       theirs == DC.DECISION_COLUMNS, {"契约校验": theirs, "decision_cols": DC.DECISION_COLUMNS})
    diag_re = getattr(mod, "DIAG_COL_RE", None)
    ok("诊断列族正则同口径（`c<三位数字>_`）",
       diag_re is not None and diag_re.pattern == DC.DIAG_COL_RE.pattern,
       {"契约校验": getattr(diag_re, "pattern", None), "decision_cols": DC.DIAG_COL_RE.pattern})


def case_store_no_false_positive() -> None:
    print("\n[8] **存量零误伤**：真实 decisions_final 的列集合不得被判错")
    root = REPO / "报告" / "回测"
    files = sorted(root.rglob("decisions_final.parquet"))
    if not files:
        skip("存量零误伤", f"没找到任何 decisions_final.parquet（{root}）")
        return
    full = os.environ.get("ADATA_DECISION_COLS_FULL") == "1"
    take = files if full else files[:: max(1, len(files) // 300)][:300]
    bad: list[tuple[str, list[str]]] = []
    diag_n = 0
    import duckdb
    con = duckdb.connect(":memory:")
    try:
        for f in take:
            try:
                cols = [r[0] for r in con.execute(
                    f"DESCRIBE SELECT * FROM read_parquet('{f.as_posix()}')").fetchall()]
            except Exception as e:                        # noqa: BLE001 —— 坏文件不阻断扫描
                bad.append((str(f), [f"读取失败 {type(e).__name__}"]))
                continue
            sus, diag = DC.split_extra(cols)
            if sus:
                bad.append((str(f.relative_to(root)), sus))
            if diag:
                diag_n += 1
    finally:
        con.close()
    ok(f"🔴 抽样 {len(take)}/{len(files)} 份（full={full}）存量 decisions ⇒ 契约外列 0 处",
       not bad, bad[:5])
    print(f"       （其中 {diag_n} 份带 `c<三位数字>_` 诊断列 —— 放行但计数，"
          f"与契约校验器的口径一致）")


def main() -> int:
    print("decisions 列契约（写入侧）判据 —— DEF-20261026-20 的 Python 半边")
    case_unit()
    with tempfile.TemporaryDirectory(prefix="_adata_dcols_") as td:
        case_end_to_end(Path(td))
        case_merge(Path(td))
    case_contract_drift()
    case_store_no_false_positive()
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
