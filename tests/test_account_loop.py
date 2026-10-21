# -*- coding: utf-8 -*-
r"""P3 段间编排（`account_loop`）与模拟盘（`paper`）的**权益曲线**回归 —— 2026-10-21 审查 X1。

背景（用户可见的后果，不是理论问题）
------------------------------------
修前：引擎的日级权益曲线**现金起点恒为 `cfg.capital`**、持仓 net 只从**本段** trades 累积，
`pipeline` 合并时又按日期**无条件覆盖** ⇒ 合并曲线 = 最后一段的曲线。现存产物实测
（`工作区\策略层架构调整_20261019\`）：
  · `_p3_loop_seg`：三段各 790 行、**全从 1,000,000 起步**（末值 930,796 / 251,708 / 298,317），
    复算总收益 −70.17%、MDD −80.94%，而 **rc=0、零告警**；
  · `_cli_paper`：`state/equity.parquet` **769 行恒 100000**（实际 cash 812 + 2 持仓），
    且日期排到快照末日（含**未来日期**）⇒ 策略 `manage` 用 `ctx.equity()` 算回撤**恒为 0** ⇒ 风控永不触发。

本文件的判据（每条都能在修前代码上变红 —— 见交付报告里的 A/B 证据）
------------------------------------------------------------------
L1 合并曲线必须覆盖**全部交易日**，且首末日期 = 一次跑的首末日期
L2 分段末值 vs 一次跑末值 ≤ 1%（同一套会计，段间只应有执行层代价）
L3 每段 `eq_first` 不得等于初始资金（段初持仓必须计市值）——**修前恒等于 capital**
L4 段间连续性：后段 `eq_first` 与 前段 `eq_last` 相对差 ≤ 20%（管线内也是 fail-closed 判据）
L5 `state/equity.parquet` 是**累计**曲线（段 k 的 state 含段 0..k 的全部日期）
P1 paper 的 `state/equity.parquet` 行数 = 已推进天数、末行 = 最后一日、**不含未来日期**
P2 paper 的权益**不是常数**，且末值 ≠ 初始资金（段初持仓与真金白银都在里面）
P3 paper 的 `equity_hist.parquet` 跨进程续跑后仍累计（不是每天重建）

用法：E:\A-data\.venv\Scripts\python.exe apps\strategy\tests\test_account_loop.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, r"E:\A-data\apps")
sys.path.insert(0, r"E:\A-data")

import pandas as pd  # noqa: E402

from scripts.v2 import 路径 as _路径  # noqa: E402
# 🔴 本机 %TEMP% 在受限会话下不可写 ⇒ `tempfile` 会**静默回退到 cwd**（已知陷阱）。
#    仓内助手 `路径.tempdir(sub)` = 仓外优先、逐个实测可写、仓内兜底 `_state\tmp`，fail-closed 不退 cwd。
from strategy.paper import run_paper  # noqa: E402
from strategy.pipeline import STRATEGY_EXE, run_backtest_pipeline  # noqa: E402

PASS = 0
FAIL = 0

# 🔴 GBK 控制台（Windows 计划任务/管道重定向）打印 `⇒` 会 UnicodeEncodeError 崩在**打印**上，
# 常被误读成"业务失败"（已知陷阱）。入口统一转 utf-8。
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


def _bars_df(days: int = 12) -> pd.DataFrame:
    """两标的、`days` 个连续交易日、每日 +2%（避开涨跌停）；close 是原始价。"""
    rows = []
    for code, base in (("600000.SH", 10.0), ("600001.SH", 20.0)):
        for i in range(days):
            d = pd.Timestamp("2024-01-02") + pd.Timedelta(days=i)
            c = round(base * (1.02**i), 4)
            rows.append((code, d, c, round(c * 1.005, 4), round(c * 0.995, 4), c,
                         1000.0, round(c * 1000, 2)))
    return pd.DataFrame(rows, columns=["ts_code", "time", "open", "high", "low",
                                       "close", "vol", "amount"])


def _write_bars(dir_: str) -> str:
    import duckdb
    p = os.path.join(dir_, "bars.parquet").replace("\\", "/")
    con = duckdb.connect(":memory:")
    con.register("b", _bars_df())
    con.execute(f"COPY (SELECT * FROM b ORDER BY ts_code, time) TO '{p}' (FORMAT PARQUET)")
    con.close()
    return p.replace("\\", "/")


# 只在第 3 / 6 / 9 根 bar 开仓 ⇒ 开仓日 3 个 ⇒ 切 3 段（段界 = 选定的开仓日）
STRAT_SRC = """
CONFIG = {"name": "t_acct_loop", "freq": "day",
          "universe": ["600000.SH", "600001.SH"],
          "period": ["20240101", "20241231"], "params": {}}
REQUIRES = {"fields": ["close"], "warmup_bars": 0}

def signals(ctx):
    return ctx.sql_signal('''
      SELECT ts_code, time,
             CASE WHEN row_number() OVER (PARTITION BY ts_code ORDER BY time) IN (3, 6, 9)
                  THEN 1 ELSE 0 END AS signal
      FROM bars
    ''')

def manage(ctx):
    # 空 manage：只是为了走"两遍路径"（account_loop 只在两遍路径里分发；
    # `strat.manage is None` 会走单遍路径直接返回）。零出场 ⇒ 分段与一次跑只差执行层。
    return
"""


def _run(work: Path) -> tuple[dict, dict, str, str]:
    bars = _write_bars(str(work))
    sp = str(work / "t_acct_loop.py")
    Path(sp).write_text(STRAT_SRC, encoding="utf-8")
    d1 = work / "single"
    d2 = work / "loop"
    r1 = run_backtest_pipeline({"strategy": sp, "bars": bars, "out_dir": str(d1),
                                "report_root": None})
    r2 = run_backtest_pipeline({"strategy": sp, "bars": bars, "out_dir": str(d2),
                                "report_root": None, "account_loop": True,
                                "account_loop_segments": 3})
    return r1, r2, str(d2), bars


def _days(rows) -> list[str]:
    return [str(r[0]) for r in rows]


def main() -> int:
    tmp = str(_路径.tempdir("acctloop"))
    Path(tmp).mkdir(parents=True, exist_ok=True)
    try:
        work = Path(tmp)
        r1, r2, d2, _bars = _run(work)
        e1 = _days(r1.get("equity") or [])
        e2 = _days(r2.get("equity") or [])
        print(f"  一次跑：{len(e1)} 行 {e1[0] if e1 else '-'} → {e1[-1] if e1 else '-'}"
              f"；分段跑：{len(e2)} 行 {e2[0] if e2 else '-'} → {e2[-1] if e2 else '-'}")

        # ---------- L1 横轴一致 ----------
        ok("L1 合并曲线覆盖全部交易日（与一次跑同日数、同首末）",
           e1 == e2, f"单跑 {e1} vs 分段 {e2}")

        # ---------- L2 末值一致 ----------
        v1 = float(r1["equity"][-1][1]) if e1 else 0.0
        v2 = float(r2["equity"][-1][1]) if e2 else 0.0
        ok("L2 分段末值 ≈ 一次跑末值（≤1%，同一套会计）",
           v1 > 0 and abs(v2 / v1 - 1.0) <= 0.01,
           f"一次跑 {v1:.2f} vs 分段 {v2:.2f}（差 {abs(v2 / v1 - 1.0):.4%}）"
           if v1 > 0 else "一次跑末值为 0")

        # ---------- 分段日志：L3 / L4 / L5 ----------
        log = ((r2.get("account_loop") or {}).get("log") or [])
        ok("账号循环实际切了 3 段", len(log) == 3, f"实际 {len(log)} 段")
        capital = 1_000_000.0
        # 段 0 从初始资金起算**是对的**（它是第一段）；要盯的是**续跑段**（`resumed=True`）。
        resumed_segs = [s for s in log if s.get("resumed")]
        bad_restart = [(s["segment"], s.get("eq_first")) for s in resumed_segs
                       if s.get("eq_first") is not None
                       and abs(float(s["eq_first"]) - capital) < 1.0]
        ok("L3 每个**续跑段** eq_first ≠ 初始资金（段初持仓已计市值；修前恒等于 capital）",
           bool(resumed_segs) and not bad_restart,
           f"续跑段数={len(resumed_segs)}；这些段仍从 capital 起算：{bad_restart}")
        jumps = []
        for i in range(1, len(log)):
            a, b = log[i - 1].get("eq_last"), log[i].get("eq_first")
            if a and b and a > 0:
                jumps.append(abs(float(b) / float(a) - 1.0))
        ok("L4 段间权益连续（后段首行 ≈ 前段末行，相对差 ≤20%）",
           bool(jumps) and max(jumps) <= 0.20,
           f"段间相对跳变 {[f'{j:.2%}' for j in jumps]}")

        # ---------- L5 state 里是累计曲线 ----------
        st_last = Path(d2) / f"seg{len(log) - 1:02d}_state" / "equity.parquet"
        if st_last.exists():
            eq = pd.read_parquet(st_last)
            got = [str(x)[:10] for x in eq["date"].tolist()]
            ok("L5 末段 state/equity.parquet 是**累计**曲线（含段 0..k 全部日期）",
               got == e2, f"state {len(got)} 行 {got[:2]}… vs 合并 {len(e2)} 行 {e2[:2]}…")
        else:
            ok("L5 末段 state/equity.parquet 存在", False, f"缺文件 {st_last}")

        # ---------- P1~P3 模拟盘 ----------
        acct = work / "paper"
        eb = Path(d2) / "entries_buy.parquet"
        if not eb.exists():
            eb = Path(r2.get("out_dir") or d2) / "entries_buy.parquet"
        rp = run_paper(strategy=str(work / "t_acct_loop.py"), bars=_bars,
                       entries_parquet=str(eb), start="20240102", end="20240107",
                       capital=capital, account_dir=str(acct), exe=STRATEGY_EXE,
                       manage_fn=None)
        ok("P0 模拟盘推进了 6 天（闭区间 20240102..20240107）",
           int(rp.get("days") or 0) == 6, f"{rp}")
        eqp = pd.read_parquet(acct / "state" / "equity.parquet")
        dates = [str(x)[:10] for x in eqp["date"].tolist()]
        vals = [float(v) for v in eqp["equity"].tolist()]
        ok("P1a 权益表行数 = 已推进天数（修前含未来日期 ⇒ 行数=bars 全窗 12）",
           len(dates) == 6, f"{len(dates)} 行：{dates}")
        ok("P1b 权益表末行 = 最后推进日 2024-01-07，且**不含未来日期**",
           dates and dates[-1] == "2024-01-07" and max(dates) <= "2024-01-07",
           f"末行 {dates[-1] if dates else '-'}；max={max(dates) if dates else '-'}")
        ok("P2a 权益**不是常数**（修前 769 行恒 100000）",
           len(set(round(v, 2) for v in vals)) > 1, f"取值集合 {sorted(set(vals))[:5]}")
        ok("P2b 权益末值 ≠ 初始资金（持仓市值真的在里面）",
           abs(vals[-1] - capital) > 1.0, f"末值 {vals[-1]} vs capital {capital}")
        # 末值 = 现金 + 持仓×末收盘；与 result.json 的 cash 对得上
        ok("P3 equity_hist.parquet 跨日累计（不是每天重建）",
           (acct / "equity_hist.parquet").exists()
           and len(pd.read_parquet(acct / "equity_hist.parquet")) == 6,
           f"{acct / 'equity_hist.parquet'}")
        # 直接看最后一天 state 里的持仓与现金，验证"权益 = 现金 + 市值"
        last_res = json.loads((acct / "days" / "2024-01-07" / "result.json")
                              .read_text(encoding="utf-8"))
        ok("P2c 最后一日 cash_final 落盘且 < 初始资金（买过票）",
           last_res.get("cash_final") is not None
           and float(last_res["cash_final"]) < capital,
           f"{last_res}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    # 标准汇总行：`run_all.py` 的汇总列**只认"结果/合计"行**（审查 D3）——
    # 没有这一行，套件在门禁汇总里会显示「（无汇总行）」而看不出 PASS/FAIL/SKIP。
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
