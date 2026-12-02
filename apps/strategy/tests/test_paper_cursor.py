# -*- coding: utf-8 -*-
r"""模拟盘 **cursor.json 提交点**（DEF-20261110-73）的钉子。

跑法：%PY% E:\A-data\apps\strategy\tests\test_paper_cursor.py
需要 strategy.exe（`build.py build --release`）；缺失时判红（判据未执行 ≠ 通过）。

## 缺陷（出单时实测）

`apps\strategy\paper.py` 的日循环里，`cursor.json` 由 `write_text` 直接覆盖写、且**不是**循环体最后
一步的提交点：中途抛错 / 进程被杀 / 落盘失败 ⇒ 游标已经指向"没做完"的那一天，重跑就从那天**之后**
接着走 —— 那一天的账户与持仓是残片，而且没有任何一层会报错（`cursor.json` 还可能是半截 JSON，
下次启动直接 `JSONDecodeError`）。

## 修法（只改提交时机与原子性，不改会计/撮合）

* `cursor.json` 改成**原子写**（`.tmp` + `os.replace`），并且是循环体的**最后一步**；
* 提交前**校验本日产物齐**（`days/<日>/result.json` 存在、`state/` 存在），不齐就抛错、不推进游标；
* 启动时**校验游标自洽**：`cursor.last_day` 那天没有 `result.json` ⇒ 视为未完成，回退到最近一个
  真正做完的日子重做（`days_done` 按实际目录数重算）。

## 判据（每条写清"怎么变红"）

| # | 判据 | 变红条件 |
|:--|:--|:--|
| ① | 源码顺序：`result.json` 存在性检查在 `_atomic_write_json(cursor_p…)` **之前**，且游标写用的是原子写 | 回到"先写游标后执行"或改回 `write_text` ⇒ 红 |
| ② | **注入异常**（第 3 天引擎抛错）⇒ `cursor.last_day` 停在第 2 天、第 3 天没有 `result.json` | 游标提前推进 ⇒ 红（这正是缺陷现象） |
| ③ | 异常后**重跑**（resume）⇒ 覆盖的日子集合与"一次跑完"完全相同，末游标 = 最后一天 | 重跑跳过中断那天 ⇒ 红 |
| ④ | 游标指向"没做完"的日子（人造 cursor：`last_day` 有、`result.json` 无）⇒ 启动时回退重做，不跳过 | 静默从该日之后继续 ⇒ 红 |
| ⑤ | 正常路径回归：5 天跑完 ⇒ `days_done == 5`，`days/<每一天>/result.json` 都在 | 天数/产物不齐 ⇒ 红 |

**不连真库**：合成 bars（1 标的 × 6 个交易日）+ 内联策略，真跑 `strategy.exe`。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

_APPS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_APPS))

import pandas as pd  # noqa: E402

import strategy.paper as paper_mod  # noqa: E402
from strategy.paper import run_paper  # noqa: E402
from strategy.pipeline import STRATEGY_EXE, run_backtest_pipeline  # noqa: E402

PASS = FAIL = 0
DAYS = 6
STRAT = """
CONFIG = {"name": "t_paper_cursor", "freq": "day", "universe": ["600000.SH"],
          "period": ["20240101", "20241231"], "params": {}}
REQUIRES = {"fields": ["close"], "warmup_bars": 0}

def signals(ctx):
    return ctx.sql_signal('''
      SELECT ts_code, time,
             CASE WHEN row_number() OVER (PARTITION BY ts_code ORDER BY time) IN (2, 3)
                  THEN 1 ELSE 0 END AS signal
      FROM bars
    ''')
def manage(ctx):
    # 空 manage：只为走两遍路径（`entries_buy.parquet` 只在两遍路径里写出）
    return
"""


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {str(detail)[:600]}")


def _tmp_root() -> Path:
    root = _APPS.parent / "_state" / "tmp"
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / f".w_probe_{os.getpid()}"
        probe.write_bytes(b"x")
        probe.unlink()
        return root
    except OSError:
        import tempfile

        return Path(tempfile.gettempdir())


def _write_bars(dir_: Path) -> str:
    import duckdb

    rows = []
    for code, base in (("600000.SH", 10.0),):
        for i in range(DAYS):
            d = pd.Timestamp("2024-01-02") + pd.Timedelta(days=i)
            c = round(base * (1.02 ** i), 4)
            rows.append((code, d, c, round(c * 1.005, 4), round(c * 0.995, 4), c,
                         1000.0, round(c * 1000, 2)))
    df = pd.DataFrame(rows, columns=["ts_code", "time", "open", "high", "low",
                                     "close", "vol", "amount"])
    p = (dir_ / "bars.parquet").as_posix()
    con = duckdb.connect(":memory:")
    try:
        con.register("b", df)
        con.execute(f"COPY (SELECT * FROM b ORDER BY ts_code, time) TO '{p}' (FORMAT PARQUET)")
    finally:
        con.close()
    return p


def _days_done(acct: Path) -> list[str]:
    p = acct / "days"
    return sorted(x.parent.name for x in p.glob("*/result.json")) if p.exists() else []


def _cursor(acct: Path) -> dict:
    p = acct / "cursor.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def main() -> int:
    print("== ① 源码顺序：校验在前、原子写在后 ==")
    src = (_APPS / "strategy" / "paper.py").read_text(encoding="utf-8", errors="replace")
    i_check = src.find('(day_dir / "result.json").exists()')
    # 提交点 = **循环体里**那次写（带 `"last_day": d`）；启动回滚那次在它前面，不算
    i_write = src.find('"last_day": d, "days_done": _done_n')
    ok("① 本日产物校验出现在游标提交之前（提交点 = 循环体最后一步）",
       0 <= i_check < i_write, f"check@{i_check} write@{i_write}")
    import re as _re
    ok("① 游标写走原子写（os.replace），代码里不再有 cursor_p.write_text 直写",
       "def _atomic_write_json" in src and "os.replace(tmp, path)" in src
       and not _re.search(r"^\s*cursor_p\.write_text\(", src, _re.M))

    if not Path(STRATEGY_EXE).exists():
        ok("strategy.exe 存在（端到端前提）", False,
           f"缺失 {STRATEGY_EXE} —— 先 build.py build --release；这是**判据未执行**")
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
        return 1

    base = _tmp_root() / f"_adata_paper_cursor_{os.getpid()}"
    try:
        work = base / "work"
        work.mkdir(parents=True, exist_ok=True)
        bars = _write_bars(work)
        sp = work / "t_paper_cursor.py"
        sp.write_text(STRAT, encoding="utf-8")
        r = run_backtest_pipeline({"strategy": str(sp), "bars": bars,
                                   "out_dir": str(work / "bt"), "report_root": None,
                                   # 产物默认会在跑完后剪掉 inputs（`entries*` 前缀）⇒
                                   # 必须 keep_inputs 才拿得到 `entries_buy.parquet` 当模拟盘输入
                                   "keep_inputs": True})
        eb = Path(r.get("out_dir") or (work / "bt")) / "entries_buy.parquet"
        if not eb.exists():
            ok("夹具：entries_buy.parquet 生成", False, str(eb))
            print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
            return 1

        def _paper(acct: Path, **kw):
            return run_paper(strategy=str(sp), bars=bars, entries_parquet=str(eb),
                             start="20240102", end="20240107", capital=100_000.0,
                             account_dir=str(acct), exe=STRATEGY_EXE, manage_fn=None, **kw)

        # ─────────── ② 注入异常：第 3 天抛错 ⇒ 游标不许推进
        print("\n== ② 注入异常（第 3 天引擎抛错）⇒ cursor 停在前一天 ==")
        acct = base / "acct_crash"
        real_exe = paper_mod._run_exe
        calls = {"n": 0}

        def _boom(*a, **kw):
            calls["n"] += 1
            if calls["n"] == 3:
                raise RuntimeError("INJECTED failure on day 3")
            return real_exe(*a, **kw)

        paper_mod._run_exe = _boom
        try:
            _paper(acct)
            ok("② 注入的异常必须抛出（不许被吞）", False, "竟然跑完了")
        except RuntimeError as e:
            ok("② 注入的异常抛出到调用方", "INJECTED" in str(e), str(e)[:200])
        finally:
            paper_mod._run_exe = real_exe
        cur = _cursor(acct)
        done = _days_done(acct)
        ok("② 游标停在已完成的那一天（第 2 天），没推进到第 3 天",
           cur.get("last_day") == "2024-01-03", cur)
        ok("② 中断那天没有 result.json（= 没做完的日不产生完成证据）",
           "2024-01-04" not in done, done)

        # ─────────── ③ 重跑：覆盖日子集合与"一次跑完"完全相同
        print("\n== ③ 异常后重跑 ⇒ 日子集合与一次跑完一致 ==")
        rp = _paper(acct)                      # resume 缺省 True
        cur2 = _cursor(acct)
        done2 = _days_done(acct)
        acct_ok = base / "acct_clean"
        _paper(acct_ok)
        done_ok = _days_done(acct_ok)
        ok("③ 重跑后末游标 = 最后一天", cur2.get("last_day") == "2024-01-07", cur2)
        ok("③ 重跑覆盖的日子集合 = 一次跑完的日子集合", done2 == done_ok, (done2, done_ok))
        ok("③ 重跑没有跳过中断那天（2024-01-04 在集合里）", "2024-01-04" in done2, done2)

        # ─────────── ④ 游标自洽：last_day 有、result.json 无 ⇒ 回退重做
        print("\n== ④ 人造不自洽游标（last_day 指向没做完的日子）⇒ 回退重做 ==")
        acct_bad = base / "acct_bad"
        shutil.copytree(acct_ok, acct_bad)
        (acct_bad / "days" / "2024-01-05" / "result.json").unlink()
        (acct_bad / "cursor.json").write_text(
            json.dumps({"last_day": "2024-01-05", "days_done": 4, "capital": 100000.0}),
            encoding="utf-8")
        _paper(acct_bad)
        cur3 = _cursor(acct_bad)
        ok("④ 回退后重做该日 ⇒ 末游标仍到 2024-01-07", cur3.get("last_day") == "2024-01-07", cur3)
        ok("④ 被删掉的那天被重做出来（result.json 回来了）",
           (acct_bad / "days" / "2024-01-05" / "result.json").exists())

        # ─────────── ⑤ 正常路径天数
        print("\n== ⑤ 正常路径：5 天 / days_done 与产物齐 ==")
        ok("⑤ days_done == 6（20240102..20240107 共 6 天）", _cursor(acct_ok).get("days_done") == 6, _cursor(acct_ok))
        ok("⑤ 每一天都有 result.json", len(done_ok) == 6, done_ok)
        ok("⑤ 游标原子写的临时文件不残留",
           list(acct_ok.glob("cursor.json.tmp")) == [], list(acct_ok.glob("*.tmp")))
    finally:
        shutil.rmtree(base, ignore_errors=True)

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    print(f"（夹具目录 {base}，`_adata_` 前缀可整体清理）")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
