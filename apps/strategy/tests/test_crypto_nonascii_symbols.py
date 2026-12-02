# -*- coding: utf-8 -*-
r"""加密域 **非 ASCII 标的**（DEF-20261117-05）的钉子。

跑法：%PY% E:\A-data\apps\strategy\tests\test_crypto_nonascii_symbols.py
需要 strategy.exe；缺失时判红（判据未执行 ≠ 通过）。

## 缺陷

库里 5 只币安**真实上架**的中文标的（`龙虾USDT` / `币安人生USDT` / `我踏马来了USDT` /
`牛来USDT` / `哈基米USDT`）没有 D-MMR 档位覆盖 ⇒ 只要进池（如 `min_bars` 放宽到 1200），
引擎就在维持保证金处 fail-closed，**整轮 rc=3、零产物**；同时 `exclude_symbols` 的
`[A-Z0-9]{2,20}` 一刀切，让它们连"点名排除"都做不到。

## 修法（老板 2026-11-30 批「A全按推荐」；只做第①③步，**不做**③②"跳过未覆盖标的"）

1. 装配处按规范字符集**显式跳过**非 ASCII 标的，并把 `symbol_charset_skipped`
   写进 bars meta（+ stderr）—— 行为从"隐含崩"变"显式记账"，**D-MMR 一字未改**；
2. `exclude_symbols` 允许非 ASCII，但**必须**能在 lake 里查到（白名单兜底）；
   ASCII 拼错 / 查不到 / 查询失败 ⇒ **仍拒跑**（fail-closed）。

## 判据（每条写清"怎么变红"）

| # | 判据 | 变红条件 |
|:--|:--|:--|
| A3 | 含非 ASCII 标的的 `crypto:ALL` 短窗回测**跑通**（不整轮崩），且产物 meta 里 `symbol_charset_skipped` 点名该标的 | 回退修复 ⇒ 引擎 fail-closed ⇒ 本用例抛错变红 |
| A3b | 被跳过的标的**没有**进 bars（`by_symbol` 里查不到） | 跳过逻辑失效 ⇒ 红 |
| A4a | 非 ASCII 标的 + 白名单命中 ⇒ 排除表接受 | 白名单没接上 ⇒ 抛错变红 |
| A4b | 非 ASCII 但 lake 查不到（拼错）⇒ **仍拒** | 白名单失效/静默放过 ⇒ 红 |
| A4c | ASCII 拼错（`BTCCUSDT` 小写/多字母）⇒ 仍拒（白名单不救 ASCII） | 放宽到"任意符号" ⇒ 红 |
| A4d | 白名单查询**失败**（抛异常）⇒ 拒（fail-closed） | 吞异常放过 ⇒ 红 |
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

_APPS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_APPS))
sys.path.insert(0, str(_APPS.parent / "scripts" / "v2"))

import duckdb  # noqa: E402

from strategy.errors import BadArgs  # noqa: E402
from strategy.pipeline import STRATEGY_EXE, run_backtest_pipeline  # noqa: E402
from strategy.universe import crypto_symbol_list, is_crypto_symbol  # noqa: E402

PASS = FAIL = 0
SYM_ASCII = "NATUSDT"
SYM_CJK = "龙虾USDT"

STRAT = """
CONFIG = {"name": "t_nonascii_probe", "market": "crypto", "freq": "day",
          "bars": "crypto:1d", "universe": ["crypto:ALL"],
          "period": ["20260101", "20260401"], "no_funding": True}
REQUIRES = {"fields": []}

def signals(ctx):
    return ctx.sql_signal('''
      SELECT ts_code, time,
             CASE WHEN (row_number() OVER (PARTITION BY ts_code ORDER BY time) / 5) % 2 = 0
                  THEN 1 ELSE -1 END AS signal,
             0.5 AS frac
      FROM bars ORDER BY ts_code, time
    ''')

def manage(ctx):
    return None
"""

KLINE_DDL = """
CREATE TABLE IF NOT EXISTS kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, quote_volume DOUBLE, trades BIGINT,
    taker_buy_volume DOUBLE, taker_buy_quote_volume DOUBLE,
    source VARCHAR);
CREATE TABLE IF NOT EXISTS symbol_meta (symbol VARCHAR, status VARCHAR)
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
        return Path(tempfile.gettempdir())


def _mk_lake(root: Path):
    import pandas as pd
    import lakedb

    root.mkdir(parents=True, exist_ok=True)
    cat, dat = root / "catalog.db", root / "data"
    rows = []
    for sym in (SYM_ASCII, SYM_CJK):
        for i in range(40):
            ts = (pd.Timestamp("2026-01-01") + pd.Timedelta(days=i)).strftime("%Y-%m-%d 00:00:00")
            rows.append((sym, "1d", ts, 100.0, 100.0, 100.0, 100.0,
                         1000.0, 100000.0, 10, 0.0, 0.0, "synthetic"))
    df = pd.DataFrame(rows, columns=[
        "symbol", "freq", "ts", "open", "high", "low", "close", "volume",
        "quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume", "source"])
    con = duckdb.connect()
    try:
        lakedb.lake_attach(con, "crypto", ro=False, create=True,
                           catalog_override=cat, data_override=dat)
        for stmt in KLINE_DDL.strip().split(";"):
            if stmt.strip():
                con.execute(stmt)
        con.register("_df", df)
        try:
            con.execute("INSERT INTO kline SELECT * FROM _df")
        finally:
            con.unregister("_df")
        con.execute("INSERT INTO symbol_meta VALUES ('NATUSDT','TRADING'), ('龙虾USDT','TRADING')")
    finally:
        con.close()
    return cat, dat


def main() -> int:
    print("== A4 排除表字符集（纯函数，无库）==")
    ok("A4a 非 ASCII + 白名单命中 ⇒ 接受", is_crypto_symbol(SYM_CJK) is False
       and crypto_symbol_list([SYM_CJK], lake_ok=lambda s: True) == [SYM_CJK])
    try:
        crypto_symbol_list([SYM_CJK], lake_ok=lambda s: False)
        ok("A4b 非 ASCII 但查不到（拼错）⇒ 仍拒", False, "竟然接受了")
    except BadArgs as e:
        ok("A4b 非 ASCII 但查不到（拼错）⇒ 仍拒", "非法符号" in str(e), str(e)[:160])
    try:
        crypto_symbol_list(["btcusdt"], lake_ok=lambda s: True)
        ok("A4c ASCII 形态错误（小写 btcusdt）⇒ 仍拒（白名单不救 ASCII）", False, "竟然接受了")
    except BadArgs:
        ok("A4c ASCII 形态错误（小写 btcusdt）⇒ 仍拒（白名单不救 ASCII）", True)

    def _boom(_s):
        raise RuntimeError("lake down")

    try:
        crypto_symbol_list([SYM_CJK], lake_ok=_boom)
        ok("A4d 白名单查询失败 ⇒ 拒（fail-closed）", False, "竟然吞掉了异常")
    except Exception as e:                                  # noqa: BLE001
        ok("A4d 白名单查询失败 ⇒ 拒（fail-closed）", "lake down" in str(e), str(e)[:160])

    print("\n== A3 端到端：含非 ASCII 标的的 crypto:ALL 不许整轮崩 ==")
    if not Path(STRATEGY_EXE).exists():
        ok("strategy.exe 存在（A3 前提）", False,
           f"缺失 {STRATEGY_EXE} —— 先 build.py build --release；这是**判据未执行**")
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
        return 1
    from strategy import dblink

    base = _tmp_root() / f"_adata_nonascii_{os.getpid()}"
    try:
        cat, dat = _mk_lake(base / "lake")
        sp = base / "probe.py"
        sp.write_text(STRAT, encoding="utf-8")
        real = dblink.attach_crypto

        def _fake(con, alias="crypto", use=False):
            import lakedb

            if not dblink._attached(con, alias):
                lakedb.lake_attach(con, "crypto", alias=alias, ro=True,
                                   catalog_override=cat, data_override=dat)
            if use:
                con.execute(f"USE {alias}")
            return alias

        dblink.attach_crypto = _fake
        try:
            res = run_backtest_pipeline({
                "strategy": str(sp), "bars": "crypto:1d",
                "out_dir": str(base / "out"), "report_root": str(base / "reports"),
                "start": "20260101", "end": "20260131",
            })
        except BadArgs as e:
            ok("A3 跑通（修前此处 = 引擎 fail-closed 整轮崩）", False, f"BadArgs: {e}")
            print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
            return 1
        except Exception as e:                              # noqa: BLE001
            ok("A3 跑通（修前此处 = 引擎 fail-closed 整轮崩）", False,
               f"{type(e).__name__}: {e}")
            print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
            return 1
        finally:
            dblink.attach_crypto = real

        bs = res.get("bars_source") or {}
        skip = bs.get("symbol_charset_skipped") or {}
        ok("A3 产物 meta 有 symbol_charset_skipped 且点名该标的",
           skip.get("reason") == "symbol_charset_unsupported"
           and SYM_CJK in (skip.get("symbols") or []),
           json.dumps(skip, ensure_ascii=False)[:300])
        ok("A3b 被跳过的标的没进 bars",
           SYM_CJK not in (bs.get("by_symbol") or {}),
           list((bs.get("by_symbol") or {}))[:6])
        ok("A3c 真出了成交（不是空转）",
           (res.get("stats") or {}).get("trades", 0) > 0,
           (res.get("stats") or {}).get("trades"))
    finally:
        shutil.rmtree(base, ignore_errors=True)

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    print(f"（夹具目录 {base}，`_adata_` 前缀可整体清理）")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
