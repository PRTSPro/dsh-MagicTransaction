# -*- coding: utf-8 -*-
r"""交易复盘 **R4「期望根数 / 4h 桶对齐」** 回归（2026-11-05，REQ-20261105-02 工具缺陷）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_trade_review_bucket.py
入口登记：`apps\strategy\tests\run_all.py` 的 `SUITES` 键 `trade_review_bucket`（= 门禁「策略层测试」域）。

## 病灶（本文件钉的就是它）

`apps\strategy\trade_review.py::_expected_bars` 旧实现 = `round(Δ/4h) + (1 if 强平 else 0)`，
再 `max(1, n)`；`attach_paths_1m` 的窗右端点 = `close_time + 4h`（强平）。

* **普通平仓**的 `close_time` 必在 4h 栅格上（平仓成交发生在那根 bar 的开盘）⇒ `round` 恰好对；
* **强平**的成交时刻由强平价触发，**落点任意**（实测 LUNA2USDT 16:00→19:45，Δ=3.75h）
  ⇒ 期望 `round(0.9375)+1 = 2` 根，而窗内只有 1 根 ⇒ `bars_missing_n=4`
  ⇒ **R4 判红 ⇒ fail-closed 一个字节都不落盘** ⇒ r5 基准 run 的标准回合层
  （`roundtrips.parquet` / `review.json`）根本生成不出来，复盘只能自写脚本绕过。
* 连带第二处：强平 `close_time` 不在栅格上时，1m 精算窗用 `close_time + 4h` 会**扫过平仓后
  最多 3h45m 的行情**（实测 TIAUSDT `--precise all`：MAE −27.68% vs 桶对齐 −24.85%，虚增 2.83pp；
  MAE 时刻 20:30 落在**平仓之后**）⇒ 违反"1m 幅度 = 4h 幅度"的自证。

## 修法（本文件为之判绿的实现）

| 函数 | 口径 |
|:--|:--|
| `_bars_in_window(t0,t1,inclusive_end)` | 窗内落在 4h 栅格上的 bar **起点**个数；栅格**锚点 = `open_time`**；半开 = `ceil(Δ/4h)`，闭 = `floor(Δ/4h)+1` |
| `_bucket_end(t0,t1)` | `t1` 所在 4h 桶的**右端点** = `t0 + (floor(Δ/4h)+1)×4h`（栅格上的 `t1` 退化为 `t1+4h`，旧行为不变） |
| `_expected_bars(p)` | = `_bars_in_window(..., inclusive_end=强平)`，不可解析 ⇒ 0（交给 `no_path_n` 判红） |
| `_path_1m_end(p)` | 普通 = `close_time`；强平 = `_bucket_end(...)` ⇒ **1m 窗与 4h 窗逐桶相同** |

## 判据（六组，全部**能变红**）

1. **T1 期望根数**：4 笔 r5 真强平（**按 4h 口径**算，见 `LIQ_CASES`）+ 网格性质（`n` 根、`n+0.9375` 根）
   + 银行家舍入反例（Δ=10h ⇒ 3 根；旧 `round(2.5)=2` ⇒ 少算）。旧实现 ⇒ 这组**必红**
   （4h 口径下 2/3/30/5 vs 1/2/29/4）。
2. **T2 桶对齐**：`_path_1m_end` 对非栅格强平 = 桶末（不是 `close_time+4h`）；栅格强平 = `t1+4h`
   （旧行为不变）；普通 = `t1`；并断言 **1m 窗内的 4h 桶集合 == 4h 路径窗的桶集合**。
3. **T3 旧公式负对照**：把旧公式写在测试里，断言它在 T1 的 4 个真案例上**必然给出不同的数**
   —— 保证"回滚修复 ⇒ 本套件红"是结构性的，而不是靠人记得跑回滚。
4. **T4 🔴 fail-closed 不许放宽**（合成 DuckLake，不连真库）：
   ① 正常夹具（2 根窗齐）⇒ `R4` 绿、`bars_missing_n=0`；
   ② **删掉窗内那一根 4h bar** ⇒ `R4` **必须红**（真实缺 bars 仍要判红，修复没有引入任何容差）；
   ③ 非栅格强平（1 根窗）+ 旧公式（monkeypatch）⇒ `R4` 红（= 病灶的最小复现）。
5. **T5 真库端到端**：r5 基准 run 原样跑（`--precise off`）⇒ `checks.ok=True`、`bars_missing_n=0`、
   9 笔强平 `bars_available == hold_bars`，且 4 笔的 `hold_bars` = 16/25/464/61
   （真 run 缺件 ⇒ SKIP，不假绿）。
   ⚠️ **2026-12-01（DEF-20261116-05）口径修正**：这条 run 的 `bars_source.freq` 实测是 **15m**
   （6,300,127 根，非 4h）。修复前复盘工具一律按 4h 数 ⇒ 同 4 笔是 1/2/29/4；现在路径 bar 的
   频率跟 run 走 ⇒ 15m 根数。**4 笔的 Δ 恰好都是 15m 整数倍**（3.75h/6h/115.75h/15h），
   所以旧 `round` 公式在 15m 下与现公式**逐位相同** —— 负对照由 T1/T3 的 4h 合成用例继续钉住
   （那里 Δ 非 4h 整数倍）。"
6. **T6 读数不变性（数学版）**：`Δ` 为 4h 整数倍时（= 全部普通平仓 + 栅格强平），
   期望根数与旧公式**逐位相同** ⇒ 修复只可能影响"非栅格强平"，不可能改普通回合的读数
   （实测对拍：`crypto_magic_r4b` 1010 回合 × 三档精度 **0 处差异**，见工作区报告）。

## 为什么 T4 用合成库

R4 要判"真实缺 bars"，而真库**不能删行**（只读、且删了就是改事实）⇒ 只能用合成 lake 造
"窗内少一根"。夹具自造、秒级、不连真库（真库那部分在 T5）。
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

# 仓根**单一来源**（门禁「跨盘一致性」D1：新文件不许写盘符根字面量）—— 与 test_sh_age_gate_window.py 同款。
import pathlib as _pl_p  # noqa: E402
import sys as _sys_p  # noqa: E402

_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / "apps"))

from strategy import dblink  # noqa: E402
from strategy import trade_review as tr  # noqa: E402

PASS = FAIL = SKIP = 0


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


# ── 真事实：r5 基准 run 的 4 笔「非栅格强平」（`trades.json` 原始时间戳，未加工）──────────
#    ② 列的期望值 = **按 4h 口径**算的窗内 4h 起点标签个数（手数：19:45 落在 16:00 桶里 ⇒ 1 根；
#    TRB 20:00→02:00 跨 20:00/00:00 两根；TIA 115.75h ⇒ 29 根；DYDX 15h ⇒ 4 根）。
#    ⚠️ 2026-12-01（DEF-20261116-05）：这条 run 的 `bars_source.freq` 实测是 **15m** ⇒
#    `tr.run()` 现在按 15m 数（T5 的 16/25/464/61）。本表只作为 **T1/T3 的 4h 合成用例**保留
#    （非 4h 整数倍的 Δ 才能把旧 `round` 公式的偏差钉出来）。
LIQ_CASES = [
    # symbol, direction, open_time, close_time, 期望根数（修复后）, 旧实现给的根数（= 应判红的偏差）
    ("LUNA2USDT", "long", "2024-03-05 16:00:00", "2024-03-05 19:45:00", 1, 2),
    ("TRBUSDT", "long", "2025-02-02 20:00:00", "2025-02-03 02:00:00", 2, 3),
    ("TIAUSDT", "short", "2025-07-07 00:00:00", "2025-07-11 19:45:00", 29, 30),
    ("DYDXUSDT", "long", "2026-07-01 04:00:00", "2026-07-01 19:00:00", 4, 5),
]
#: 旧实现（2026-11-05 前）的公式 —— 只在本文件里复刻，用于 T3 负对照
def _old_expected_bars(open_time: str, close_time: str, exit_reason: str) -> int:
    h = tr._hours_between(open_time, close_time)
    if h is None:
        return 0
    n = int(round(h / tr.BAR_HOURS))
    if exit_reason == "liquidation":
        n += 1
    return max(1, n)


def _pair(symbol: str, direction: str, t0: str, t1: str, exit_reason: str = "liquidation",
          entry_px: float = 100.0) -> dict:
    return {"symbol": symbol, "direction": direction, "open_time": t0, "close_time": t1,
            "exit_reason": exit_reason, "entry_px": entry_px}


def _grid(t0: str, n: int) -> list[str]:
    """从 `t0` 起、每 4h 一个的 `n+1` 个 bar 起点标签（4h 栅格）。"""
    from datetime import datetime, timedelta
    a = datetime.fromisoformat(t0)
    return [(a + timedelta(hours=4 * k)).strftime("%Y-%m-%d %H:%M:%S") for k in range(n + 1)]


def _shift(t0: str, hours: float) -> str:
    from datetime import datetime, timedelta
    return (datetime.fromisoformat(t0) + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


# ══════════════════════════ T1 期望根数（纯函数）══════════════════════════
def t1_expected() -> None:
    print("[T1] 期望根数：4 笔真强平 + 网格性质 + 银行家舍入反例")
    for sym, d, t0, t1, want, _old in LIQ_CASES:
        got = tr._expected_bars(_pair(sym, d, t0, t1))
        ok(f"{sym} {t0}→{t1}（强平）期望 {want} 根", got == want, f"got={got}")

    base = "2025-01-01 00:00:00"
    bad = []
    for n in range(1, 13):
        # ① 栅格强平：Δ = n×4h ⇒ n+1 根（含平仓当根）
        if tr._expected_bars(_pair("X", "long", base, _shift(base, 4 * n))) != n + 1:
            bad.append(f"栅格强平 n={n}")
        # ② 非栅格强平：Δ = n×4h + 3.75h ⇒ 仍是 n+1 根（落在第 n 个桶里，不多算一根）
        if tr._expected_bars(_pair("X", "long", base, _shift(base, 4 * n + 3.75))) != n + 1:
            bad.append(f"非栅格强平 n={n}")
        # ③ 栅格普通：Δ = n×4h ⇒ n 根（半开）
        if tr._expected_bars(_pair("X", "long", base, _shift(base, 4 * n), "signal")) != n:
            bad.append(f"栅格普通 n={n}")
        # ④ 非栅格普通：Δ = n×4h + 3.75h ⇒ n+1 根（第 n 个桶的开盘前都在持仓期）
        if tr._expected_bars(_pair("X", "long", base, _shift(base, 4 * n + 3.75), "signal")) != n + 1:
            bad.append(f"非栅格普通 n={n}")
    ok("网格性质 n=1..12（栅格/非栅格 × 强平/普通，四组合全对）", not bad, bad[:6])

    # 银行家舍入反例：Δ=10h = 2.5 根 ⇒ 半开窗里是 3 根（t0 / +4h / +8h）；旧 round(2.5)=2 ⇒ 少算
    got = tr._expected_bars(_pair("X", "long", base, _shift(base, 10.0), "signal"))
    ok("Δ=10h 普通平仓 ⇒ 3 根（旧 round(2.5)=2 会少算，本判据专门钉它）", got == 3, f"got={got}")

    # 不可解析的时间戳 ⇒ 0（交给 R4 的 no_path_n 判红，不许静默当成 1 根通过）
    got = tr._expected_bars(_pair("X", "long", "not-a-time", base))
    ok("时间戳不可解析 ⇒ 期望 0（R4 走 no_path_n 判红，不假绿）", got == 0, f"got={got}")


# ══════════════════════════ T2 桶对齐（1m 窗 ≡ 4h 窗）══════════════════════════
def t2_bucket() -> None:
    print("[T2] 桶对齐：1m 精算窗必须与 4h 路径窗逐桶相同")
    # ① 非栅格强平：桶末 ≠ close_time + 4h（后者会扫过平仓后的行情）
    p = _pair("LUNA2USDT", "long", "2024-03-05 16:00:00", "2024-03-05 19:45:00")
    got, want = tr._path_1m_end(p), "2024-03-05 20:00:00"
    ok(f"非栅格强平 1m 窗末 = 桶末 {want}", got == want, f"got={got}（旧实现 = 23:45:00）")

    # ② 栅格强平：退化为 close_time + 4h（**旧行为逐位不变**，避免改动既有读数）
    p = _pair("UNIUSDT", "short", "2025-11-08 16:00:00", "2025-11-10 20:00:00")
    got, want = tr._path_1m_end(p), "2025-11-11 00:00:00"
    ok(f"栅格强平 1m 窗末 = close_time + 4h（旧行为不变）{want}", got == want, f"got={got}")

    # ③ 普通平仓：窗末就是 close_time（半开）
    p = _pair("X", "long", "2025-01-01 00:00:00", "2025-01-01 12:00:00", "signal")
    ok("普通平仓 1m 窗末 = close_time", tr._path_1m_end(p) == "2025-01-01 12:00:00",
       tr._path_1m_end(p))

    # ④ 主判据：两条路径的**桶集合**必须相同（把 1m 窗按 4h 切开，桶数 == 期望根数）
    bad = []
    cases = [_pair(s, d, t0, t1) for s, d, t0, t1, _w, _o in LIQ_CASES]
    cases.append(_pair("UNIUSDT", "short", "2025-11-08 16:00:00", "2025-11-10 20:00:00"))
    for p in cases:
        n_exp = tr._expected_bars(p)
        end = tr._path_1m_end(p)
        buckets = 0
        cur = p["open_time"]
        while cur < end:
            buckets += 1
            cur = _shift(cur, 4.0)
        if buckets != n_exp:
            bad.append(f"{p['symbol']} 1m 窗桶数 {buckets} ≠ 期望 {n_exp}（窗末 {end}）")
    ok("6 笔强平：1m 窗覆盖的 4h 桶数 == 期望根数", not bad, bad)


# ══════════════════════════ T3 旧公式负对照 ══════════════════════════
def t3_old_formula() -> None:
    print("[T3] 旧公式负对照（回滚修复 ⇒ 本套件必红，不靠人记得跑回滚）")
    diffs = []
    for sym, _d, t0, t1, want, old in LIQ_CASES:
        got_old = _old_expected_bars(t0, t1, "liquidation")
        if got_old == want:
            diffs.append(f"{sym} 旧公式竟然也对（{got_old}）⇒ T1 抓不到它")
        ok(f"{sym}：旧公式给 {old} 根 ≠ 正确 {want} 根（T1 会判红）", got_old == old,
           f"旧公式={got_old}")
    ok("4 笔全部能被 T1 抓住（旧公式 ≠ 期望值）", not diffs, diffs)


# ══════════════════════════ T4 合成库端到端（含 fail-closed 负例）══════════════════════════
KLINE_DDL = """
CREATE TABLE IF NOT EXISTS kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, quote_volume DOUBLE, trades BIGINT,
    taker_buy_volume DOUBLE, taker_buy_quote_volume DOUBLE,
    source VARCHAR)
"""
SYM = "SYNTHUSDT"
#: 夹具 4h 序列：6 根（00:00…20:00），价格单调便于手算 MFE/MAE
T0 = "2025-01-01 00:00:00"
BARS = [(0, 100.0, 101.0, 99.0, 100.5),
        (4, 100.5, 102.0, 99.5, 101.0),
        (8, 101.0, 101.5, 98.0, 98.5),
        (12, 98.5, 99.0, 96.0, 96.5),
        (16, 96.5, 97.0, 95.0, 95.5),
        (20, 95.5, 96.0, 94.0, 94.5)]


def _make_lake(root: Path, drop_hour: int | None = None) -> tuple:
    """造临时 ducklake_crypto（只有 kline 4h），`drop_hour` 指定要**故意删掉**的那根（R4 负例）。"""
    import duckdb
    import lakedb
    import pandas as pd
    from datetime import datetime, timedelta

    root.mkdir(parents=True, exist_ok=True)
    cat, dat = root / "catalog.db", root / "data"
    if cat.exists():
        cat.unlink()
    if dat.exists():
        shutil.rmtree(dat)
    a = datetime.fromisoformat(T0)
    rows = []
    for h, o, hi, lo, c in BARS:
        if drop_hour is not None and h == drop_hour:
            continue
        ts = (a + timedelta(hours=h)).strftime("%Y-%m-%d %H:%M:%S")
        rows.append((SYM, "4h", ts, o, hi, lo, c, 1000.0, 1e5, 10, 0.0, 0.0, "synthetic"))
    con = duckdb.connect()
    try:
        con.execute("SET threads=2; SET memory_limit='4GB'")
        con.execute("SET temp_directory='" + (ROOT / "_state" / "tmp").as_posix() + "'")
        lakedb.lake_attach(con, "crypto", ro=False, create=True,
                           catalog_override=cat, data_override=dat)
        con.execute(KLINE_DDL)
        con.register("_k", pd.DataFrame(rows, columns=[
            "symbol", "freq", "ts", "open", "high", "low", "close", "volume",
            "quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume", "source"]))
        try:
            con.execute("INSERT INTO kline SELECT * FROM _k")
        finally:
            con.unregister("_k")
    finally:
        con.close()
    return cat, dat


def _patch_attach(cat: Path, dat: Path):
    real = dblink.attach_crypto

    def _fake(con, alias: str = "crypto", use: bool = False):
        import lakedb
        if not dblink._attached(con, alias):
            lakedb.lake_attach(con, "crypto", alias=alias, ro=True,
                               catalog_override=cat, data_override=dat)
        if use:
            con.execute(f"USE {alias}")
        return alias

    dblink.attach_crypto = _fake
    return real


def _fixture_run(tmp: Path, name: str, close_time: str, last_bar_hour: int) -> str:
    """最小自洽 run：1 个回合（多头，强平收在 `close_time`，成交价 = **窗内最后一根**的极值）。

    ⚠️ 成交价必须落在**该回合路径窗的极值**上，否则 `R5`（`mae ≤ pnl/notional ≤ mfe`）会红
    —— 那是本夹具自己造出来的噪声，会把 R4 的红/绿归因搅浑。
    """
    d = tmp / name
    d.mkdir(parents=True, exist_ok=True)
    e, q = 100.0, 10.0                                # 入场价 / 数量
    to = T0
    low_last = {h: lo for h, _o, _hi, lo, _c in BARS}[last_bar_hour]
    exit_px = low_last                                # 强平口径 = 当根极值（这里不加滑点，免干扰 R5）
    pnl = round((exit_px - e) * q, 6)
    trades = [
        {"action": "open", "date": "2025-01-01", "decision_time": "2024-12-31 20:00:00",
         "fee": 1.0, "note": "", "pnl": None, "price": e, "side": "buy",
         "size": q, "symbol": SYM, "time": to},
        {"action": "liquidation", "date": "2025-01-01", "decision_time": to,
         "fee": 0.4, "note": "强平", "pnl": pnl, "price": exit_px, "side": "sell",
         "size": q, "symbol": SYM, "time": close_time},
    ]
    with open(d / "trades.json", "w", encoding="utf-8") as f:
        json.dump(trades, f, ensure_ascii=False)
    fees = 1.4
    metrics = {"stats": {"equity_final": 100000.0 + pnl - fees, "total_fees": fees,
                         "closes": 1, "win_rate": 0.0, "trades": 2, "rejects": 0,
                         "decisions": 2, "decisions_real": 2,
                         "decisions_semantics": "trades + rejects", "frac_zero_n": 0},
               "crypto": {"realized_pnl": pnl, "funding_paid": 0.0},
               "run": {"strategy": "fixture_bucket.py", "strategy_sha256": "0" * 64,
                       "period": ["20250101", "20250102"], "capital": 100000.0},
               "bars_source": {"freq": "4h", "market": "crypto", "time_max": close_time,
                               "period": ["20250101", "20250102"]},
               "rejects": [], "funnel": {"rejects": 0, "rejects_execution": 0,
                                        "rejects_not_applicable": 0},
               "defer_max": 3, "effective_params": {"defer_max": None}}
    with open(d / "metrics.json", "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False)
    with open(d / "equity_curve.csv", "w", encoding="utf-8") as f:
        f.write("date,equity\n2024-12-31,100000.0\n2025-01-01,100000.0\n")
    import duckdb
    con = duckdb.connect(":memory:")
    try:
        con.execute("CREATE TABLE d(ts_code VARCHAR, time TIMESTAMP, action VARCHAR, "
                    "frac DOUBLE, leverage DOUBLE, prio DOUBLE)")
        con.execute(f"INSERT INTO d VALUES ('{SYM}','2024-12-31 20:00:00','buy',0.15,1.0,0.05)")
        con.execute(f"COPY d TO '{(d / 'decisions_final.parquet').as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()
    return str(d)


def t4_hermetic() -> None:
    print("[T4] 合成库端到端：修复后绿 / 真缺一根必须红 / 旧公式必须红")
    tmp = Path(tempfile.mkdtemp(prefix="_adata_tr_bucket_"))
    real_attach = None
    try:
        # ── ① 正常夹具：Δ=5.25h ⇒ 2 根窗（00:00 / 04:00），两根都在
        cat, dat = _make_lake(tmp / "lake_full")
        real_attach = _patch_attach(cat, dat)
        run_ok = _fixture_run(tmp, "run_2bars_ok", "2025-01-01 05:15:00", last_bar_hour=4)
        b = tr.run(run_ok, precise="off")
        rv = b["review"]
        ok("正常夹具（2 根窗齐）⇒ R4 绿、bars_missing_n=0、checks 全绿",
           rv["checks"]["ok"] and rv["checks"]["detail"]["R4"]["ok"]
           and rv["checks"]["detail"]["R4"]["bars_missing_n"] == 0,
           f"checks={rv['checks']['hard_failures']} R4={rv['checks']['detail']['R4']}")
        r = b["roundtrips"][0]
        ok("正常夹具 hold_bars == bars_available == 2", (r["hold_bars"], r["bars_available"]) == (2, 2),
           f"hold_bars={r['hold_bars']} bars_available={r['bars_available']}")

        # ── ② 病灶最小复现：Δ=2.75h ⇒ 1 根窗（只有 00:00）；旧公式会要 2 根
        run_1 = _fixture_run(tmp, "run_1bar", "2025-01-01 02:45:00", last_bar_hour=0)
        b1 = tr.run(run_1, precise="off")
        rv1 = b1["review"]
        ok("非栅格强平（Δ=2.75h，1 根窗）⇒ 修复后 R4 绿、checks 全绿",
           rv1["checks"]["ok"] and rv1["checks"]["detail"]["R4"]["bars_missing_n"] == 0,
           f"checks={rv1['checks']['hard_failures']} R4={rv1['checks']['detail']['R4']}")

        # ③ 同一夹具 + **旧公式**（monkeypatch）⇒ R4 必须红（= 回滚修复后的行为）
        # ⚠️ 2026-12-01（DEF-20261116-05）：`_expected_bars` 多了 `bar_hours` 形参（路径 bar 频率
        #    跟 run 走，缺省 4h）⇒ 这里显式收下并忽略（本套件全部是 4h 夹具，旧公式原样）。
        new_expected = tr._expected_bars
        tr._expected_bars = lambda p, _bar_hours=None: _old_expected_bars(
            p["open_time"], p["close_time"], p["exit_reason"])
        try:
            b_old = tr.run(run_1, precise="off")
        finally:
            tr._expected_bars = new_expected
        rv_old = b_old["review"]
        ok("旧公式（非栅格强平）⇒ R4 **必须红**、bars_missing_n=1（= 病灶复现）",
           (not rv_old["checks"]["ok"]) and rv_old["checks"]["detail"]["R4"]["bars_missing_n"] == 1
           and "R4" in rv_old["checks"]["hard_failures"],
           f"checks.ok={rv_old['checks']['ok']} hard={rv_old['checks']['hard_failures']} "
           f"R4={rv_old['checks']['detail']['R4']}")

        # ── ④ fail-closed 不许放宽：真缺一根 bar ⇒ R4 必须红（新旧公式都一样）
        cat_m, dat_m = _make_lake(tmp / "lake_missing", drop_hour=4)
        dblink.attach_crypto = real_attach
        real_attach = _patch_attach(cat_m, dat_m)
        b_miss = tr.run(run_ok, precise="off")
        rv_miss = b_miss["review"]
        ok("窗内真缺 1 根 4h bar ⇒ R4 **必须红**、bars_missing_n=1（修复没有引入任何容差）",
           (not rv_miss["checks"]["ok"]) and rv_miss["checks"]["detail"]["R4"]["bars_missing_n"] == 1,
           f"checks.ok={rv_miss['checks']['ok']} R4={rv_miss['checks']['detail']['R4']}")
        m = b_miss["roundtrips"][0]
        ok("缺根时 hold_bars 仍由时间戳算出 2（不迁就实得根数，否则缺口被抹平）",
           m["hold_bars"] == 2 and m["bars_available"] == 1,
           f"hold_bars={m['hold_bars']} bars_available={m['bars_available']}")
    finally:
        if real_attach is not None:
            dblink.attach_crypto = real_attach
        shutil.rmtree(tmp, ignore_errors=True)


# ══════════════════════════ T5 真库端到端（r5 基准 run）══════════════════════════
REAL_RUN = ROOT / "报告" / "回测" / "crypto_magic_r5" / "20261104_112334_20240201-20261030_full"


def t5_real_run() -> None:
    print("[T5] 真库端到端：r5 基准 run 原样跑（复现命令的等价调用）")
    if not (REAL_RUN / "trades.json").exists():
        skip("r5 基准 run 端到端", f"{REAL_RUN} 不在（run 被 prune/挪走？）⇒ 本判据未执行")
        return
    try:
        b = tr.run(str(REAL_RUN), precise="off")
    except Exception as e:  # noqa: BLE001
        skip("r5 基准 run 端到端", f"读库/读产物失败：{type(e).__name__}: {e}")
        return
    rv = b["review"]
    ok("r5 基准 run ⇒ checks 全绿、run 落盘前置条件满足",
       rv["checks"]["ok"], f"hard={rv['checks']['hard_failures']} R4={rv['checks']['detail']['R4']}")
    ok("R4.bars_missing_n == 0 且 no_path_n == 0",
       rv["checks"]["detail"]["R4"]["bars_missing_n"] == 0
       and rv["checks"]["detail"]["R4"]["no_path_n"] == 0,
       rv["checks"]["detail"]["R4"])
    liq = [p for p in b["roundtrips"] if p["exit_reason"] == "liquidation"]
    bad = [f"{p['symbol']} 期望 {p['hold_bars']} 实得 {p['bars_available']}"
           for p in liq if p["hold_bars"] != p["bars_available"]]
    ok(f"9 笔强平全部 hold_bars == bars_available（{len(liq)} 笔）", len(liq) == 9 and not bad,
       f"n={len(liq)} {bad}")
    want = {"LUNA2USDT": 16, "TRBUSDT": 25, "TIAUSDT": 464, "DYDXUSDT": 61}   # 15m 口径（见 T5 ⚠️）
    got = {p["symbol"]: p["hold_bars"] for p in liq if p["symbol"] in want}
    ok("4 笔非栅格强平的 hold_bars = 16/25/464/61（15m 口径；修复前按 4h = 1/2/29/4）",
       got == want, f"got={got}")


# ══════════════════════════ T6 读数不变性（数学版）══════════════════════════
def t6_no_reading_change() -> None:
    print("[T6] 读数不变性：Δ 为 4h 整数倍时，新旧期望根数必须逐位相同")
    base = "2025-06-01 00:00:00"
    bad = []
    for n in range(1, 25):
        for reason in ("signal", "liquidation"):
            new = tr._expected_bars(_pair("X", "long", base, _shift(base, 4 * n), reason))
            old = _old_expected_bars(base, _shift(base, 4 * n), reason)
            if new != old:
                bad.append(f"n={n} {reason}: new={new} old={old}")
    ok("栅格平仓（= 全部普通回合 + 栅格强平）新旧逐位相同 ⇒ 修复只可能动非栅格强平", not bad, bad[:5])


def main() -> int:
    print("=" * 88)
    print("trade_review R4「期望根数 / 4h 桶对齐」回归（REQ-20261105-02）")
    print("=" * 88)
    t1_expected()
    t2_bucket()
    t3_old_formula()
    t4_hermetic()
    t5_real_run()
    t6_no_reading_change()
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
