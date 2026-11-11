# -*- coding: utf-8 -*-
r"""加密 bars 装配 · **零量持平 bar 闸门**（缺陷单 DEF-20261022-01 的回归）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_crypto_sources_zero_vol.py

背景（缺陷单 §1）：退市/结算中的合约，Binance 会持续返回"最后一根 bar 的复制" ——
价格冻住、`volume` 与 `quote_volume` 全 0。落地侧已拒收（`加密日更.py::trim_trailing_zero_bars`），
装配侧**再拦一道**（已入库的历史行 / 其它通道写进来的行）。判据必须能变红：

  ① 谓词**只对 1d 生效**（`crypto_zero_vol_sql("1m")` 必须是空串）；
  ② 1d 装配剔除 `volume=0 且 quote_volume=0` 的行，并把根数写进
     `meta["zero_volume_dropped"]`（可见，不静默）；
  ③ 🔴 **负对照**：同一批合成数据在 **1m** 上**一根都不许删** —— 加密 7×24，分钟级
     "这根没成交"是合法行情（实测库里 1m 有 21.7 万根零量、涉及 432 只标的）；
     若哪天有人把过滤扩到全部周期，这条当场判红；
  ④ 谓词是 `AND` 不是 `OR`：只有一边为 0 的行**必须保留**（否则会吃真行情）；
  ⑤ 派生列分支（`crypto_columns`）同样过这道闸门（两条 SQL 分支不许一条拦一条不拦）。

**不连真库**：本文件在临时 DuckLake 里造合成数据，再把 `dblink.attach_crypto` 指过去
（真库的零量行已被清理，用真库测"闸门是否生效"会**恒绿**——那是假绿）。
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")
sys.path.insert(0, r"E:\A-data\scripts\v2")

import duckdb  # noqa: E402

from strategy import dblink  # noqa: E402
from strategy.sources import (  # noqa: E402
    CRYPTO_ZERO_VOL_FREQS,
    crypto_zero_vol_sql,
    materialize_bars_crypto,
)

PASS = FAIL = 0
TMP = Path(r"E:\A-data\工作区\加密数据缺陷单_20261022\_test_zero_vol_out")

KLINE_DDL = """
CREATE TABLE IF NOT EXISTS kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, quote_volume DOUBLE, trades BIGINT,
    taker_buy_volume DOUBLE, taker_buy_quote_volume DOUBLE,
    source VARCHAR)
"""


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


class _Strat:
    """最小策略替身（只用到 config）。"""

    def __init__(self, **cfg):
        self.config = cfg
        self.params = {}


def _bar(sym: str, freq: str, ts: str, px: float, vol: float, qv: float) -> tuple:
    return (sym, freq, ts, px, px, px, px, vol, qv, 1, 0.0, 0.0, "synthetic")


def _make_lake(root: Path) -> tuple:
    """造一个临时 ducklake_crypto（只有 kline）并写入合成数据；返回 (catalog, data)。"""
    root.mkdir(parents=True, exist_ok=True)
    cat, dat = root / "catalog.db", root / "data"
    if cat.exists():
        cat.unlink()
    if dat.exists():
        shutil.rmtree(dat)
    cat.parent.mkdir(parents=True, exist_ok=True)
    import pandas as pd
    import lakedb
    con = duckdb.connect()
    try:
        lakedb.lake_attach(con, "crypto", ro=False, create=True,
                           catalog_override=cat, data_override=dat)
        con.execute(KLINE_DDL)
        rows = []
        # ── ZERO1USDT 1d：01-01~01-05 真实成交；01-06~01-10 是"退市后的复制行"（零量持平）
        for i in range(1, 6):
            rows.append(_bar("ZERO1USDT", "1d", f"2026-01-{i:02d} 00:00:00", 100.0 + i, 100.0, 1000.0))
        for i in range(6, 11):
            rows.append(_bar("ZERO1USDT", "1d", f"2026-01-{i:02d} 00:00:00", 105.0, 0.0, 0.0))
        # ── ZERO1USDT 1m：10 根里第 6 根零量（**合法的"这一分钟没成交"**）+ 第 8 根单边零量
        for i in range(10):
            vol, qv = (0.0, 0.0) if i == 5 else ((0.0, 7.0) if i == 7 else (10.0, 100.0))
            rows.append(_bar("ZERO1USDT", "1m", f"2026-01-01 00:0{i}:00", 100.0, vol, qv))
        df = pd.DataFrame(rows, columns=[
            "symbol", "freq", "ts", "open", "high", "low", "close", "volume",
            "quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume", "source"])
        con.register("_df", df)
        try:
            con.execute("INSERT INTO kline SELECT * FROM _df")
        finally:
            con.unregister("_df")
    finally:
        con.close()
    return cat, dat


def _patch_attach(cat: Path, dat: Path):
    """把 `dblink.attach_crypto` 指到临时 lake（`materialize_bars_crypto` 内部才 import 它）。"""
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


def main() -> int:
    print("== 0. 谓词口径（纯函数，不连库）==")
    ok("① 只对 1d 生效：crypto_zero_vol_sql('1d') 非空",
       bool(crypto_zero_vol_sql("1d")), crypto_zero_vol_sql("1d"))
    ok("① 1m/5m/1h/4h/8h 一律返回空串（不拦截日内的合法空 bar）",
       all(crypto_zero_vol_sql(f) == "" for f in ("1m", "5m", "15m", "30m", "1h", "4h", "8h")),
       [crypto_zero_vol_sql(f) for f in ("1m", "5m", "1h")])
    ok("① 生效周期集合写死为 ('1d',)（改变它必须同时改本判据与落地侧）",
       tuple(CRYPTO_ZERO_VOL_FREQS) == ("1d",), CRYPTO_ZERO_VOL_FREQS)

    cat, dat = _make_lake(TMP / "lake")
    real_attach = _patch_attach(cat, dat)
    try:
        # ---- ② 1d：零量持平行被剔除 + 根数可见 ----
        st = _Strat(period=["20260101", "20260110"], crypto_symbols=["ZERO1USDT"])
        bars, meta = materialize_bars_crypto(st, TMP / "d", freq="1d")
        _df = duckdb.connect().execute(
            f"SELECT * FROM read_parquet('{Path(bars).as_posix()}')").df()
        ok("② 1d 装配：10 根合成 bar → 只剩 5 根真实 bar（零量持平行被剔除）",
           len(_df) == 5, len(_df))
        ok("② 1d 装配：尾端停在最后一根真实 bar（2026-01-05）",
           str(_df["time"].max())[:10] == "2026-01-05", _df["time"].max())
        ok("② meta 记数可见：zero_volume_dropped == 5",
           meta.get("zero_volume_dropped") == 5, meta.get("zero_volume_dropped"))
        ok("② 剔干净了：产物里 volume=0 且 quote_volume=0 的行 == 0",
           int((( _df["vol"] == 0) & (_df["amount"] == 0)).sum()) == 0)

        # ---- ③ 负对照：同一批数据在 1m 上一根都不许删 ----
        bars1m, meta1m = materialize_bars_crypto(st, TMP / "m", freq="1m",
                                                 period=("20260101", "20260101"))
        _df1m = duckdb.connect().execute(
            f"SELECT * FROM read_parquet('{Path(bars1m).as_posix()}')").df()
        ok("🔴 ③ 负对照：1m 上零量行**必须保留**（合法的'这一分钟没成交'）",
           len(_df1m) == 10, len(_df1m))
        ok("③ 1m 的 meta **没有** zero_volume_dropped 键（meta 逐字节不受影响）",
           "zero_volume_dropped" not in meta1m, sorted(meta1m))

        # ---- ④ AND 不是 OR：单边为 0 的行必须保留 ----
        _kept = _df1m[_df1m["time"].astype(str).str.contains("00:07:00")]
        ok("④ 单边零量（volume=0 但 quote_volume=7）的行保留 —— 判据是 AND 不是 OR",
           len(_kept) == 1 and float(_kept["amount"].iloc[0]) == 7.0, _kept.to_dict("records"))

        # ---- ⑤ 派生列分支同样过闸门 ----
        st2 = _Strat(period=["20260101", "20260110"], crypto_symbols=["ZERO1USDT"],
                     crypto_columns=["age_bars"])
        bars2, meta2 = materialize_bars_crypto(st2, TMP / "dc", freq="1d")
        _df2 = duckdb.connect().execute(
            f"SELECT * FROM read_parquet('{Path(bars2).as_posix()}')").df()
        ok("⑤ 派生列分支（crypto_columns=['age_bars']）同样剔除零量行（两条 SQL 分支不许分叉）",
           len(_df2) == 5 and "age_bars" in _df2.columns,
           (len(_df2), list(_df2.columns)[-2:]))
        ok("⑤ 派生列分支的 meta 也记数", meta2.get("zero_volume_dropped") == 5,
           meta2.get("zero_volume_dropped"))
        ok("⑤ age_bars 仍是「库内上市以来根数」（首根 = 1，不因过滤而错位）",
           int(_df2["age_bars"].iloc[0]) == 1, _df2["age_bars"].tolist())
    finally:
        dblink.attach_crypto = real_attach

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
