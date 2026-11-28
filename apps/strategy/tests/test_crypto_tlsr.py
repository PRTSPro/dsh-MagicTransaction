# -*- coding: utf-8 -*-
r"""加密源新增派生列 `top_lsr_last` / `qv20` 的判据（2026-11-28，R7 策略化需求）。

为什么单独一个文件：`test_crypto.py` 的派生列判据跑**真湖**（12 标的 × 近两年 1d），
而这两列的语义（asof 上界、NULL 形状、绝对流动性）可以用**内存合成库**直接钉死，
更快也更容易读到失败原因；真湖侧的固定列名清单仍由 `test_crypto.py` 守（改名单必红）。

三条牙（缺一条就是"假绿"）：
  ① **asof 上界**：`top_lsr_last` = 最后一笔 `ts < bar 时刻 + 一个 bar 跨度` 的采样
     （与 `funding_last` 同一语义：**只用 ≤ 本 bar 收盘的信息**）；
  ② **无前视**：改**结算上界之后**的采样 ⇒ 早于它的 bar 必须逐位不变；
     并带负对照（改上界**之内**的采样 ⇒ 必须有变，否则说明扰动根本没生效）；
  ③ **NULL 形状**：从未有过采样的标的 ⇒ `NULL`（**不填 0** —— 0 会被下游当成
     "多空比正好平衡"，是假事实）。
另外钉住 `qv20` 是**绝对值**（20 根均成交额），与 `qv_pct`（名次）不是一回事。

跑法：`E:\A-data\.venv\Scripts\python.exe apps\strategy\tests\test_crypto_tlsr.py`
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import duckdb  # noqa: E402
import pandas as pd  # noqa: E402

from strategy.sources import _crypto_cols_sql  # noqa: E402

_fails: list[str] = []


def ok(name: str, cond, info: str = "") -> None:
    s = "PASS" if cond else "FAIL"
    if not cond:
        _fails.append(name)
    print(f"[{s}] {name}" + (f"  {info}" if info and not cond else ""))


def _mk(lsr_extra_value: float = 9.9) -> duckdb.DuckDBPyConnection:
    """合成库：2 只标的 × 3 根 4h bar；BTC 有 3 笔 5m 采样（含一笔在 cut 之后），ETH 一笔都没有。"""
    con = duckdb.connect(":memory:")
    con.execute("CREATE SCHEMA crypto")
    con.execute("""CREATE TABLE crypto.kline(
        symbol VARCHAR, ts TIMESTAMP, freq VARCHAR,
        open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
        volume DOUBLE, quote_volume DOUBLE)""")
    con.execute("""CREATE TABLE crypto.metrics_5m(
        symbol VARCHAR, ts TIMESTAMP, sum_toptrader_long_short_ratio DOUBLE)""")
    bars = pd.DataFrame({
        "symbol": ["BTCUSDT"] * 3 + ["ETHUSDT"] * 3,
        "ts": pd.to_datetime(["2025-01-01 00:00", "2025-01-01 04:00", "2025-01-01 08:00"] * 2),
        "freq": ["4h"] * 6,
        "open": [100.0, 101.0, 102.0] * 2,
        "high": [101.0, 102.0, 103.0] * 2,
        "low": [99.0, 100.0, 101.0] * 2,
        "close": [100.5, 101.5, 102.5] * 2,
        "volume": [10.0, 11.0, 12.0] * 2,
        "quote_volume": [5.0e7, 5.1e7, 5.2e7] * 2,
    })
    con.register("b", bars)
    con.execute("INSERT INTO crypto.kline SELECT * FROM b")
    lsr = pd.DataFrame({
        "symbol": ["BTCUSDT"] * 3,
        # 00:30 落在 00:00 bar 的 cut(04:00) 之内；04:30 落在 04:00 bar 的 cut(08:00) 之内；
        # 09:00 落在 08:00 bar 的 cut(12:00) 之内。
        "ts": pd.to_datetime(["2025-01-01 00:30", "2025-01-01 04:30", "2025-01-01 09:00"]),
        "sum_toptrader_long_short_ratio": [1.2, 1.5, lsr_extra_value],
    })
    con.register("l", lsr)
    con.execute("INSERT INTO crypto.metrics_5m SELECT * FROM l")
    return con


def _run(con: duckdb.DuckDBPyConnection, out: Path, cols: list[str]) -> pd.DataFrame:
    sql = _crypto_cols_sql(
        freq="4h", sym_lit="'BTCUSDT','ETHUSDT'",
        t0="2025-01-01 00:00:00", t1="2025-01-02 00:00:00", tail_guard="",
        out=str(out).replace("'", "''"), cols=cols)
    con.execute(sql)
    return pd.read_parquet(out)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="adata_tlsr_"))
    out1 = tmp / "a.parquet"
    df = _run(_mk(), out1, ["top_lsr_last", "qv20"])
    ok("列到位（追加，不改原契约）",
       {"top_lsr_last", "qv20"} <= set(df.columns), str(list(df.columns)))
    bt = df[df["ts_code"] == "BTCUSDT"].sort_values("time").reset_index(drop=True)
    ok("① asof 上界：00:00 bar 取 00:30 的采样", float(bt.loc[0, "top_lsr_last"]) == 1.2,
       str(bt["top_lsr_last"].tolist()))
    ok("① asof 上界：04:00 bar 取 04:30 的采样", float(bt.loc[1, "top_lsr_last"]) == 1.5,
       str(bt["top_lsr_last"].tolist()))
    ok("① 08:00 bar 的 cut=12:00 ⇒ 取 09:00（上界之内，允许）",
       float(bt.loc[2, "top_lsr_last"]) == 9.9, str(bt["top_lsr_last"].tolist()))
    et = df[df["ts_code"] == "ETHUSDT"]
    ok("③ NULL 形状：从未有采样的标的 ⇒ NULL（不填 0）",
       bool(et["top_lsr_last"].isna().all()), str(et["top_lsr_last"].tolist()))
    ok("qv20 是**绝对值**（20 根均成交额，USD 量级）而不是名次",
       bool((df["qv20"].dropna() > 1e6).all()) and float(df["qv20"].dropna().iloc[0]) == 5.0e7,
       str(df["qv20"].dropna().head().tolist()))

    # ---- ② 无前视 + 负对照 ----
    out2 = tmp / "b.parquet"
    df2 = _run(_mk(lsr_extra_value=123.0), out2, ["top_lsr_last"])
    bt2 = df2[df2["ts_code"] == "BTCUSDT"].sort_values("time").reset_index(drop=True)
    ok("② 无前视：改 09:00 的采样 ⇒ 00:00/04:00 两根**逐位不变**",
       float(bt2.loc[0, "top_lsr_last"]) == 1.2 and float(bt2.loc[1, "top_lsr_last"]) == 1.5,
       str(bt2["top_lsr_last"].tolist()))
    ok("② 负对照：08:00 那根**必须**跟着变（否则扰动没生效，等于没测）",
       float(bt2.loc[2, "top_lsr_last"]) == 123.0, str(bt2["top_lsr_last"].tolist()))

    print(f"=== PASS={_len_ok()} FAIL={len(_fails)} ===")
    if _fails:
        print("FAILED: " + "; ".join(_fails))
    return 1 if _fails else 0


def _len_ok() -> int:
    # 通过数 = 已打印的 PASS 行数（不另维护计数器，避免与打印分叉）
    return sum(1 for ln in _printed if ln.startswith("[PASS]"))


_printed: list[str] = []


if __name__ == "__main__":
    import builtins

    _orig = builtins.print

    def _p(*a, **kw):  # 记录打印过的行，供末尾统计
        if a:
            _printed.append(str(a[0]))
        _orig(*a, **kw)

    builtins.print = _p
    try:
        raise SystemExit(main())
    finally:
        builtins.print = _orig
