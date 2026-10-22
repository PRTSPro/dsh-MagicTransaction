# -*- coding: utf-8 -*-
r"""加密 bars 装配 · **标的排除（exclude_symbols）**（缺陷单 DEF-20261022-22 的回归）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_crypto_exclude.py

背景（缺陷单 §1）：`crypto:ALL` 全池换不来可比窗口 —— 池里天然混着"上市即缺历史"的标的
（实测 `JUPUSDT` 上市 2024-01-31、首次资金费 2024-02-01 04:00，头缺 28h）。一旦声明
`bars_warmup_bars` 把 bars 往前伸，资金费覆盖守卫（**fail-closed，不放宽**）就整单拒跑；
而当时**没有任何标的排除机制**，于是 DEF-20261022-04 交付的预热能力在真实池上不可用。

本文件钉住修法（方案①：universe 级排除）的六件事：

  ① 符号清单校验（`crypto_symbol_list`）与 `universe` 的 `crypto:` 清单**同一条规则**：
     大写 `[A-Z0-9]{2,20}`；小写/分隔符错/非 str 元素**一律 BadArgs**（不静默 upper ——
     拼错的排除项等于没排除，而"没排除"的后果是守卫继续按原名拒跑，看起来像"机制坏了"）；
  ② 声明优先级：**调用侧 explicit > CONFIG 顶层 > CONFIG.params**（与 `bars_warmup` 同规矩）；
  ③ 🔴 **负对照**：不声明时**绝不**剔除（bars 行数、meta 键都与改前一致）；
  ④ 主判据：声明后被排除的标的**不在 bars 里、不在 `symbols_resolved` 里**，
     且 `meta.excluded_symbols` 如实记着 —— 这是"它进不了资金费覆盖校验"的**结构证据**
     （守卫按 decisions 的标的查，标的在装配处就消失了）；
  ⑤ 拼错的排除项（池里没有）⇒ 不报错但 **`meta.exclude_unmatched` 点名**（不许静默无效）；
  ⑥ 把标的集清空 ⇒ BadArgs（而不是"跑一个空回测、指标自洽"）。

**不连真库**：临时 DuckLake（3 只标的 × 60 根 1d）+ 合成序列。
"""
from __future__ import annotations

import shutil
import sys
import tempfile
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
from strategy.errors import BadArgs  # noqa: E402
from strategy.sources import (  # noqa: E402
    apply_symbol_exclusions,
    crypto_exclude_symbols,
    materialize_bars_crypto,
)
from strategy.universe import crypto_symbol_list  # noqa: E402

PASS = FAIL = 0
TMP = Path(tempfile.mkdtemp(prefix="_adata_excl_"))
WIN = ("20260101", "20260120")
NDAYS = 60
SYMS = ("AAAUSDT", "BBBUSDT", "CCCUSDT")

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


def expect_bad(desc: str, fn, needle: str) -> None:
    try:
        fn()
    except BadArgs as e:
        ok(desc, needle in str(e), f"文案未含 {needle!r}：{e}")
        return
    except Exception as e:  # noqa: BLE001
        ok(desc, False, f"抛了 {type(e).__name__} 而非 BadArgs：{e}")
        return
    ok(desc, False, "没有抛错（静默忽略 = 缺陷原形）")


class _Strat:
    """最小策略替身（装配层只读 config / params / source）。"""

    def __init__(self, **cfg):
        self.source = str(cfg.pop("source", ""))
        self.config = cfg
        self.params = dict(cfg.get("params") or {})


def _make_lake(root: Path):
    import pandas as pd
    import lakedb
    root.mkdir(parents=True, exist_ok=True)
    cat, dat = root / "catalog.db", root / "data"
    for p in (cat,):
        if p.exists():
            p.unlink()
    if dat.exists():
        shutil.rmtree(dat)
    rows = []
    for k, sym in enumerate(SYMS):
        px = 10.0 + k
        for i in range(NDAYS):
            px *= 1.0 + 0.002
            ts = pd.Timestamp("2025-12-10") + pd.Timedelta(days=i)
            rows.append((sym, "1d", ts.strftime("%Y-%m-%d 00:00:00"),
                         px, px * 1.01, px * 0.99, px,
                         1000.0, 100000.0, 10, 0.0, 0.0, "synthetic"))
    con = duckdb.connect()
    try:
        lakedb.lake_attach(con, "crypto", ro=False, create=True,
                           catalog_override=cat, data_override=dat)
        con.execute(KLINE_DDL)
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


def _run(out: Path, **cfg):
    st = _Strat(period=list(WIN), universe=["crypto:ALL"], **cfg)
    return materialize_bars_crypto(st, out, freq="1d")


def _codes(bars: str) -> list[str]:
    con = duckdb.connect()
    try:
        return [r[0] for r in con.execute(
            f"SELECT DISTINCT ts_code FROM read_parquet('{Path(bars).as_posix()}') "
            f"ORDER BY 1").fetchall()]
    finally:
        con.close()


def main() -> int:
    print("== 1. 符号清单校验（与 universe 的 crypto: 清单同一条规则）==")
    ok("list 形态 + 保序去重",
       crypto_symbol_list(["ZZZUSDT", "AAAUSDT", "ZZZUSDT"]) == ["ZZZUSDT", "AAAUSDT"],
       crypto_symbol_list(["ZZZUSDT", "AAAUSDT", "ZZZUSDT"]))
    ok("逗号/空白分隔的 str 也认",
       crypto_symbol_list(" AAAUSDT,BBBUSDT\nCCCUSDT ") == list(SYMS),
       crypto_symbol_list(" AAAUSDT,BBBUSDT\nCCCUSDT "))
    ok("None / 空 ⇒ 不排除", crypto_symbol_list(None) == [] and crypto_symbol_list([]) == [])
    expect_bad("小写符号 ⇒ BadArgs（不静默 upper：拼错大小写 = 没排除）",
               lambda: crypto_symbol_list(["jupusdt"]), "非法符号")
    expect_bad("非法字符 ⇒ BadArgs", lambda: crypto_symbol_list(["BTC-USDT"]), "非法符号")
    expect_bad("超长符号 ⇒ BadArgs", lambda: crypto_symbol_list(["X" * 21]), "非法符号")
    expect_bad("非 str 元素 ⇒ BadArgs", lambda: crypto_symbol_list([123]), "须为 str")
    expect_bad("整体形态错 ⇒ BadArgs", lambda: crypto_symbol_list({"a": 1}), "须为 list")

    print("== 2. 声明优先级：explicit > CONFIG 顶层 > CONFIG.params ==")
    ok("explicit 赢",
       crypto_exclude_symbols(["AAAUSDT"], config=["BBBUSDT"], params=["CCCUSDT"])
       == {"symbols": ["AAAUSDT"], "source": "explicit"})
    ok("无 explicit ⇒ CONFIG 顶层赢",
       crypto_exclude_symbols(None, config=["BBBUSDT"], params=["CCCUSDT"])
       == {"symbols": ["BBBUSDT"], "source": "config"})
    ok("只有 params ⇒ 用 params",
       crypto_exclude_symbols(None, config=None, params=["CCCUSDT"])
       == {"symbols": ["CCCUSDT"], "source": "params"})
    ok("都没声明 ⇒ none", crypto_exclude_symbols(None) == {"symbols": [], "source": "none"})

    print("== 3. 过滤纯函数（kept / removed / unmatched）==")
    r = apply_symbol_exclusions(["AAAUSDT", "BBBUSDT", "CCCUSDT"], ["BBBUSDT", "NOPEUSDT"])
    ok("kept 去掉被排除项", r["kept"] == ["AAAUSDT", "CCCUSDT"], r)
    ok("removed = 真剔除的", r["removed"] == ["BBBUSDT"], r)
    ok("unmatched = 声明了但池里没有（拼错迹象，不许静默）", r["unmatched"] == ["NOPEUSDT"], r)

    print("== 4. 端到端装配（临时 DuckLake，crypto:ALL × 3 只）==")
    cat, dat = _make_lake(TMP / "lake")
    real_attach = _patch_attach(cat, dat)
    try:
        # ④ 负对照：不声明 ⇒ 一只都不删、meta 无排除键
        bars0, meta0 = _run(TMP / "o0")
        ok("④ 负对照：不声明 ⇒ 3 只全在", _codes(bars0) == list(SYMS), _codes(bars0))
        ok("④ 负对照：meta 无 symbol_exclusion（不声明 ⇒ 产物逐字节不变）",
           "symbol_exclusion" not in meta0, sorted(meta0))
        ok("④ 负对照：symbols_resolved = 3 只", meta0.get("symbols_resolved") == list(SYMS),
           meta0.get("symbols_resolved"))

        # 主判据：CONFIG 顶层声明排除
        bars1, meta1 = _run(TMP / "o1", exclude_symbols=["BBBUSDT"])
        ok("① 被排除的标的不在 bars 里", _codes(bars1) == ["AAAUSDT", "CCCUSDT"], _codes(bars1))
        ok("① symbols_resolved 也不含它（资金费表按它导出 ⇒ 结构性进不了覆盖校验）",
           meta1.get("symbols_resolved") == ["AAAUSDT", "CCCUSDT"],
           meta1.get("symbols_resolved"))
        _ex1 = meta1.get("symbol_exclusion") or {}
        ok("② meta.symbol_exclusion.removed 留痕", _ex1.get("removed") == ["BBBUSDT"], _ex1)
        ok("② meta.symbol_exclusion.source 记来源", _ex1.get("source") == "config", _ex1)
        ok("② 声明清单也落进产物（declared）", _ex1.get("declared") == ["BBBUSDT"], _ex1)

        # 通过 CONFIG.params 声明（--params 覆盖写的就是这里）
        bars2, meta2 = _run(TMP / "o2", params={"exclude_symbols": ["AAAUSDT"]})
        _ex2 = meta2.get("symbol_exclusion") or {}
        ok("③ params 通道同样生效（来源须如实记 params）",
           _codes(bars2) == ["BBBUSDT", "CCCUSDT"] and _ex2.get("source") == "params",
           (_codes(bars2), _ex2))

        # explicit（调用侧 pl["exclude_symbols"]）优先级最高
        st3 = _Strat(period=list(WIN), universe=["crypto:ALL"], exclude_symbols=["BBBUSDT"])
        _b3, meta3 = materialize_bars_crypto(st3, TMP / "o3", freq="1d", excl=["CCCUSDT"])
        _ex3 = meta3.get("symbol_exclusion") or {}
        ok("③ 调用侧 explicit 压过 CONFIG 顶层（与 bars_warmup 同一套优先级）",
           _ex3.get("removed") == ["CCCUSDT"] and _ex3.get("source") == "explicit", _ex3)

        # ⑤ 拼错的排除项：不报错但点名
        bars4, meta4 = _run(TMP / "o4", exclude_symbols=["NOPEUSDT"])
        _ex4 = meta4.get("symbol_exclusion") or {}
        ok("⑤ 拼错的排除项不误伤标的集", _codes(bars4) == list(SYMS), _codes(bars4))
        ok("⑤ 拼错的排除项必须可见（unmatched）",
           _ex4.get("unmatched") == ["NOPEUSDT"], _ex4)
        ok("⑤ 真剔除为空时 removed=[] （不把『声明了』读成『删过』）",
           _ex4.get("removed") == [], _ex4)

        # ⑥ 清空 ⇒ BadArgs
        expect_bad("⑥ 排除后标的全空 ⇒ BadArgs（不跑空回测）",
                   lambda: _run(TMP / "o5", exclude_symbols=list(SYMS)),
                   "把标的集清空")

        # 显式符号清单同样会被排除（不是只有 ALL 模式认）
        st6 = _Strat(period=list(WIN), universe=["crypto:AAAUSDT,BBBUSDT"])
        b6, meta6 = materialize_bars_crypto(st6, TMP / "o6", freq="1d",
                                            excl=["AAAUSDT"])
        ok("⑦ 显式 crypto:<清单> 模式也认排除",
           _codes(b6) == ["BBBUSDT"]
           and (meta6.get("symbol_exclusion") or {}).get("removed") == ["AAAUSDT"],
           (_codes(b6), meta6.get("symbol_exclusion")))
    finally:
        dblink.attach_crypto = real_attach
        shutil.rmtree(TMP, ignore_errors=True)

    print("== 5. 非加密域声明排除 ⇒ fail-closed（不许静默忽略）==")
    # 为什么这条必须有：旗标被接受、什么都不发生、rc=0 —— 是本项目记录在案的坑
    # （加密域 2026-10-02 吃过「旗标静默互串」的亏）。A 股/期货/ETF 的标的排除**还没实现**，
    # 声明了就必须当场报错，而不是让调用方以为"已经排除了"。
    from strategy import pipeline as _pl
    from strategy.errors import BadArgs as _BadArgs
    TMP.mkdir(parents=True, exist_ok=True)
    bad = TMP / "_ashare_excl.py"
    bad.write_text(
        "CONFIG = {'name':'x','freq':'day','period':['20260101','20260120'],"
        "'universe':['600000.SH'],\n          'exclude_symbols':['000001.SZ']}\n"
        "REQUIRES = {'fields': []}\n"
        "def signals(ctx): return ctx.sql_signal('SELECT ts_code,time,0 AS signal FROM bars')\n",
        encoding="utf-8")
    try:
        _pl.run_backtest_pipeline({
            "strategy": str(bad), "bars": "lake", "out_dir": str(TMP / "gu"),
            "report_root": None, "period": ("20260101", "20260120")})
        ok("A 股域声明 exclude_symbols ⇒ BadArgs", False, "没有抛错（静默忽略 = 坑原形）")
    except _BadArgs as e:
        ok("A 股域声明 exclude_symbols ⇒ BadArgs（指名只支持加密域）",
           "只支持加密域" in str(e), f"文案未指向域限制：{e}")
    except Exception as e:  # noqa: BLE001
        ok("A 股域声明 exclude_symbols ⇒ BadArgs", False,
           f"抛了 {type(e).__name__}：{type(e).__name__}: {e}")

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    shutil.rmtree(TMP, ignore_errors=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
