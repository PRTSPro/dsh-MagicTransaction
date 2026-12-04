# -*- coding: utf-8 -*-
r"""sh 腿「400 日龄」门槛的**窗口无关性**（REQ-20261103-10 / DEF-20261103-20 的回归）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_sh_age_gate_window.py

## 病灶（本文件钉的就是它）

`crypto_magic_r4b.py` 的 `sh` 腿里有一道「400 日龄」门槛：

    CASE WHEN ret5 >= 0.15 AND close < ma_t AND qv20 >= 1e8 AND rn >= 2400 THEN 1 ELSE 0 END

而 `rn = row_number() OVER (PARTITION BY ts_code ORDER BY time)` —— 它数的是**本次装载窗口内**
的行号（`ctx.sql_signal` 把物化 parquet 建成 `bars` 视图，见 `apps\strategy\ctx.py`）。
组合文件只前伸 800 根 4h（`CONFIG.params.bars_warmup_bars`）⇒ 门槛实际等于
「**起跑点之后第 1600 根才放行 = +266.7 天**」：

* 全窗 `--start 20240201`：800 根前伸把装载起点顶到 2023-09-20，门槛 2024-10-24 打开 ⇒ 有信号；
* 子窗 `--start 20260101`：装载起点 = 2025-08-20 ⇒ 门槛 2026-09-24 才打开 ⇒ **整窗一个信号都没有**。

⇒ 从中间起跑的回测**不可信**（腿根本没启动），而产物里没有任何一处会判红。

## 修法（本文件为之判绿的实现）

给组合文件钉一个**绝对起算点** `CONFIG["bars_start"] = "20230920"`
（`compose.py --bars-start`，缺省关）⇒ `sources` 的 `t0_eff = min(t0 − warmup, bars_start)`
对任何窗口都从 2023-09-20 装载 ⇒ `rn` 变成「自 2023-09-20 起的绝对行号」⇒ 门槛**窗口无关**。

## 判据（三组，全部能变红）

1. 🔴 **主判据**：`[2026-01-01, 2026-10-30]` 子窗里的 `sh` 信号行，必须与**全窗**在同一段里的
   逐位相同（含 `ts_code/time/signal/frac/weight/prio`），且**不是空集**。
   现状（未修）⇒ 子窗 0 行 vs 全窗 N 行 ⇒ **判红**。
2. **装载起点必须一致**：两次物化的 `bars_warmup.effective_start` 必须相等
   （修后都是 2023-09-20 00:00:00；未修时子窗是 2025-08-20 16:00:00）——失败信息比第 1 组更早指路。
3. **夹具自证**：合成序列在两个事件段里都真的产生过触发（否则第 1 组可能是"两边都 0"的假绿）。

## 为什么用合成库（不连真库）

真库那两年数据会**随着数据增长**改变事件日期，判据会变成"随行情漂移的测试"；
本判据要钉的是**语义**（窗口相对量 vs 绝对量），用合成的确定性序列（无随机数）即可，
且跑起来秒级。真库上的端到端验收（锚点 6 项读数逐位不变 + 四窗矩阵）在
`工作区\Sh预热依赖_20261103\` 的实测报告里，不放进单测。

## 变红自证（人工跑过）

* 未修状态（组合文件没有 `bars_start`）⇒ 第 1 组红：`子窗 0 行 / 全窗 40 行`；
* 把 `bars_start` 从组合文件里删掉 ⇒ 同上（这就是 `compose.py --check` 该拦的漂移）；
* 把 `min_bars` 调小（门槛失效）⇒ 第 1 组仍绿但第 3 组会暴露"夹具没造出事件"的假绿。
"""
from __future__ import annotations

import math
import shutil
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

# 仓根走**单一来源**（门禁「跨盘一致性」D1：新文件里不许出现硬编码根字面量）——
# 与 `test_compose.py` / `test_etf_source.py` 同款：本文件头**自足**，不依赖调用方的 sys.path。
import sys as _sys_p  # noqa: E402
import pathlib as _pl_p  # noqa: E402

_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / "apps"))

import duckdb  # noqa: E402

from strategy import dblink  # noqa: E402
from strategy.loader import load  # noqa: E402
from strategy.sources import materialize_bars_crypto  # noqa: E402

PASS = FAIL = 0

GEN = ROOT / "apps" / "strategy" / "examples" / "crypto" / "magic" / "crypto_magic_r4b.py"
SYM = "SYNTHUSDT"
FREQ = "4h"
BARS_PER_DAY = 6
BAR_START = "2023-01-01 00:00:00"
BAR_END = "2026-10-30 20:00:00"
FULL0, SUB0, END = "20240201", "20260101", "20261030"
SEG0, SEG1 = "2026-01-01 00:00:00", "2026-10-30 23:59:59"      # 子窗区间（比对范围）

KLINE_DDL = """
CREATE TABLE IF NOT EXISTS kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, quote_volume DOUBLE, trades BIGINT,
    taker_buy_volume DOUBLE, taker_buy_quote_volume DOUBLE,
    source VARCHAR)
"""
FUNDING_DDL = """
CREATE TABLE IF NOT EXISTS funding (
    symbol VARCHAR, funding_time TIMESTAMP, funding_rate DOUBLE, mark_price DOUBLE)
"""

#: 事件 = 80 根跌（−1%/根）+ 30 根涨（+0.47%/根 ⇒ 30 根约 +15.1%）⇒ 触发「急涨但仍低于 MA300」
EVENTS = ("2025-06-15 00:00:00", "2026-03-15 00:00:00")
CRASH_N, RALLY_N = 80, 30
CRASH_MULT, RALLY_MULT = 0.99, 1.0047
QUOTE_VOL = 5.0e7          # qv20 = 5e7 × 6 = 3e8 ≥ min_qv(1e8)


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def _pd():
    import pandas as pd
    return pd


def _ts_list() -> list:
    """4h 时间栅格（UTC naive，与真库同形）。"""
    pd = _pd()
    t = pd.Timestamp(BAR_START)
    end = pd.Timestamp(BAR_END)
    out = []
    while t <= end:
        out.append(t)
        t = t + pd.Timedelta(hours=4)
    return out


def _series() -> tuple:
    """确定性价格序列：平台 → 事件（跌 80 根 → 涨 30 根）→ 缓慢衰减。"""
    ts = _ts_list()
    n = len(ts)
    mult = [1.0] * n
    idx = {t.strftime("%Y-%m-%d %H:%M:%S"): i for i, t in enumerate(ts)}
    for ev in EVENTS:
        i0 = idx[ev]
        for k in range(CRASH_N):
            mult[i0 + k] = CRASH_MULT
        for k in range(RALLY_N):
            mult[i0 + CRASH_N + k] = RALLY_MULT
    px, prices = 100.0, []
    for m in mult:
        px *= m if m != 1.0 else 0.9995        # 非事件段：缓慢衰减（保证 MA300 在事件处高于收盘）
        prices.append(px)
    return ts, prices


def _make_lake(root: Path) -> tuple:
    """造临时 ducklake_crypto（kline + funding），并把 dblink.attach_crypto 指过去。"""
    import pandas as pd
    import lakedb

    root.mkdir(parents=True, exist_ok=True)
    cat, dat = root / "catalog.db", root / "data"
    if cat.exists():
        cat.unlink()
    if dat.exists():
        shutil.rmtree(dat)

    ts, prices = _series()
    krows = []
    for t, p in zip(ts, prices):
        krows.append((SYM, FREQ, t.strftime("%Y-%m-%d %H:%M:%S"),
                      p, p * 1.002, p * 0.998, p,
                      1000.0, QUOTE_VOL, 10, 0.0, 0.0, "synthetic"))
    frows = []
    for t, p in zip(ts[::2], prices[::2]):                  # 每 8h 一笔资金费
        frows.append((SYM, t.strftime("%Y-%m-%d %H:%M:%S"), 0.0001, p))

    con = duckdb.connect()
    try:
        lakedb.lake_attach(con, "crypto", ro=False, create=True,
                           catalog_override=cat, data_override=dat)
        con.execute(KLINE_DDL)
        con.execute(FUNDING_DDL)
        con.register("_k", pd.DataFrame(krows, columns=[
            "symbol", "freq", "ts", "open", "high", "low", "close", "volume",
            "quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume", "source"]))
        con.register("_f", pd.DataFrame(frows, columns=[
            "symbol", "funding_time", "funding_rate", "mark_price"]))
        try:
            con.execute("INSERT INTO kline SELECT * FROM _k")
            con.execute("INSERT INTO funding SELECT * FROM _f")
        finally:
            con.unregister("_k")
            con.unregister("_f")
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


class _Cap:
    """截 `signals()` 产出的 SQL 文本（不执行）。"""

    sql = None

    def sql_signal(self, sql: str) -> str:
        self.sql = sql
        return sql


def _signal_rows(bars_path: str, sql: str, t0: str, t1: str) -> list:
    """在 `bars` 视图上跑策略 SQL，返回 [t0, t1] 内的行。"""
    con = duckdb.connect()
    try:
        con.execute("SET threads=2; SET memory_limit='2GB'")
        con.execute("SET temp_directory='" + (ROOT / "_state" / "tmp").as_posix() + "'")
        con.execute(f"CREATE VIEW bars AS SELECT * FROM read_parquet('{bars_path}')")
        rows = con.execute(
            "SELECT ts_code, time, signal, frac, weight, prio FROM (" + sql + ") q "
            f"WHERE q.time >= TIMESTAMP '{t0}' AND q.time <= TIMESTAMP '{t1}' "
            "ORDER BY q.time, q.ts_code, q.signal").fetchall()
        return rows
    finally:
        con.close()


def main() -> int:
    if not GEN.exists():
        print(f"[FAIL] 找不到组合文件：{GEN}")
        return 1
    tmp = Path(tempfile.mkdtemp(prefix="_adata_sh_gate_"))
    real_attach = None
    try:
        cat, dat = _make_lake(tmp / "lake")
        real_attach = _patch_attach(cat, dat)

        st = load(str(GEN))
        cap = _Cap()
        st.signals(cap)
        sql = cap.sql or ""
        ok(f"{GEN.name} 的 signals() 产出 SQL", bool(sql), len(sql))
        ok("组合 CONFIG 声明了绝对起算点 bars_start（修法的落点）",
           bool((st.config or {}).get("bars_start")),
           f"CONFIG.bars_start = {(st.config or {}).get('bars_start')!r}"
           "（缺 ⇒ compose.py 没把腿/旗标的 bars_start 带进组合文件）")

        bars_full, meta_full = materialize_bars_crypto(
            st, tmp / "full", freq=FREQ, period=(FULL0, END), codes=[SYM])
        bars_sub, meta_sub = materialize_bars_crypto(
            st, tmp / "sub", freq=FREQ, period=(SUB0, END), codes=[SYM])

        wm_full = (meta_full.get("bars_warmup") or {})
        wm_sub = (meta_sub.get("bars_warmup") or {})
        print(f"  全窗装载起点 {wm_full.get('effective_start')}（预滚 "
              f"{wm_full.get('pre_roll_min_bars')} 根）")
        print(f"  子窗装载起点 {wm_sub.get('effective_start')}（预滚 "
              f"{wm_sub.get('pre_roll_min_bars')} 根）")

        rows_full = _signal_rows(bars_full, sql, SEG0, SEG1)
        rows_sub = _signal_rows(bars_sub, sql, SEG0, SEG1)
        full_all = _signal_rows(bars_full, sql, "2024-02-01 00:00:00", SEG1)
        sh = lambda rs: [r for r in rs if r[2] == -1 and float(r[5]) <= -999.0]  # noqa: E731
        sh_full, sh_sub = sh(rows_full), sh(rows_sub)
        print(f"  子窗区间内：全窗 run 的 sh 信号行 {len(sh_full)} / 子窗 run 的 sh 信号行 {len(sh_sub)}")

        # ---- 1. 夹具自证（先跑：每个事件都必须真的触发过，否则下面是"两边都 0"的假绿）----
        # 事件 = 80 根跌 + 30 根涨 ⇒ 触发点落在「事件起点 + 110 根 = 18.3 天」附近，
        # 所以按「事件起点 +15~30 天」这个窗口去找信号（不是事件当天）。
        print("== 1. 夹具自证：合成序列确实造出了触发 ==")
        for ev in EVENTS:
            t_hit0 = _pd().Timestamp(ev) + _pd().Timedelta(hours=4 * (CRASH_N + RALLY_N - 4))
            t_hit1 = _pd().Timestamp(ev) + _pd().Timedelta(hours=4 * (CRASH_N + RALLY_N + 30))
            hits = [r for r in sh(full_all)
                    if t_hit0 <= _pd().Timestamp(r[1]) <= t_hit1]
            ok(f"全窗 run 在事件 {ev}（+{CRASH_N + RALLY_N} 根后）有 sh 信号",
               bool(hits), f"搜索窗 {t_hit0} ~ {t_hit1}；实际信号日 "
                           f"{sorted({str(r[1])[:10] for r in sh(full_all)})}")

        # ---- 2. 装载起点一致（失败信息比主判据更早指路）----
        print("== 2. 两次物化的装载起点必须一致（窗口无关）==")
        ok("子窗与全窗的 bars_warmup.effective_start 相同",
           wm_sub.get("effective_start") == wm_full.get("effective_start"),
           f"子窗 {wm_sub.get('effective_start')} vs 全窗 {wm_full.get('effective_start')}")

        # ---- 3. 主判据：子窗段逐位相同 ----
        print("== 3. 主判据：子窗的 sh 信号行 ≡ 全窗同段（逐位）==")
        ok("子窗段 sh 信号行数 == 全窗同段（且非空）",
           len(sh_sub) == len(sh_full) and len(sh_full) > 0,
           f"子窗 {len(sh_sub)} 行 / 全窗同段 {len(sh_full)} 行")
        ok("子窗段 sh 信号行逐位相同（含 ts_code/time/signal/frac/weight/prio）",
           sh_sub == sh_full,
           f"首个不同：{next(((a, b) for a, b in zip(sh_sub, sh_full) if a != b), None)}")
        return 1 if FAIL else 0
    finally:
        if real_attach is not None:
            dblink.attach_crypto = real_attach
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    rc = main()
    print()
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    sys.exit(rc)
