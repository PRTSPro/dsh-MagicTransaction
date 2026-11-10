# -*- coding: utf-8 -*-
r"""**资金费 fail-closed**（B4a · 加密域重构 W1，2026-11-10）的钉子。

跑法：%PY% E:\A-data\apps\strategy\tests\test_crypto_funding_required.py

## 为什么需要这个文件（PLAN §3.1 D3 / §4-B4a / §8 P-3 选项 A）

此前 crypto 策略不声明资金费口径 ⇒ pipeline **静默**让引擎落缺省 `0.0001/8h`
（≈ **10.95%/年**），而库里真实周期 4h 占 **62.3%** ⇒ 那个缺省比真实成本**约高一倍**
（实测 `real/fixed = 0.494`）。"没人选择过的假设"不许冒充成本口径 —— 与 nautilus
「无数据即不收费」相反，我们选**拒跑**：静默的错成本比缺数据更贵。

## 判据（每条都写清"怎么变红"）

| # | 判据 | 变红条件 |
|:--|:--|:--|
| ① | 策略三者（`funding` / `funding_rate` / `no_funding`）都没声明 ⇒ `BadArgs`，文案含**三条路**且都点名（`funding` / `funding_rate` / `no_funding`） | 删掉那个 `else: raise` ⇒ 静默跑成 rc=0（本判据红） |
| ② | `CONFIG["funding"]="live"` ⇒ 跑通，`crypto.funding_mode=="real"`、`funding_rate_per_settlement is None` | 守卫写过头（把合法声明也拒）⇒ 红 |
| ③ | `CONFIG["funding_rate"]=0.0` ⇒ 跑通且 `funding_mode=="fixed"`、`funding_rate_per_settlement==0.0`（**显式 0 必须生效**，不许被 `or` 吞掉） | 用 `pl.get(x) or ...` 取值 ⇒ 0.0 被吞 ⇒ 红 |
| ④ | `CONFIG["no_funding"]=True` ⇒ 跑通且 `funding_mode=="off"`、`funding_paid==0` | 守卫误把 no_funding 当"未声明" ⇒ 红 |
| ⑤ | **B4c 配套**：`funding_rate` 路径下产物必须带 `funding_period`（`source` ∈ 4 值 + `period_h_by_symbol_n`），且库里有 `funding_effective.period_h` 时 `source=="observed"` | 自动读库断线（或静默退回 8h 而 `source` 仍写 observed）⇒ 红 |

**不连真库**：临时 DuckLake（1 只标的 × 60 根 1d，恒定价 100）+ 内联策略；夹具与
`test_crypto_cost_provenance.py` 同源（引擎走真实 `strategy.exe`）。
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

_APPS = Path(__file__).resolve().parents[2]                # <仓根>/apps（不写盘符）
sys.path.insert(0, str(_APPS))
sys.path.insert(0, str(_APPS.parent / "scripts" / "v2"))

import duckdb  # noqa: E402

from strategy.errors import BadArgs  # noqa: E402
from strategy import dblink  # noqa: E402
from strategy import pipeline as _pl  # noqa: E402

PASS = FAIL = 0
TMP = Path(tempfile.mkdtemp(prefix="_adata_fundreq_"))
NDAYS = 60
SYM = "FQUSDT"

KLINE_DDL = """
CREATE TABLE IF NOT EXISTS kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, quote_volume DOUBLE, trades BIGINT,
    taker_buy_volume DOUBLE, taker_buy_quote_volume DOUBLE,
    source VARCHAR)
"""

#: 资金费表（B4c：`period_h` 真值）。4h 一结、20 行 —— 中位数必为 4 ⇒ source="observed"
FUNDING_DDL = """
CREATE TABLE IF NOT EXISTS funding_effective (
    symbol VARCHAR, funding_time TIMESTAMP, funding_rate DOUBLE, mark_price DOUBLE,
    period_h BIGINT, annualized DOUBLE, is_valid BOOLEAN, invalid_reason VARCHAR)
"""

#: 真实费率表（`funding:"live"` 走这条：引擎契约四列，B4c 不改它）
FUNDING_RAW_DDL = """
CREATE TABLE IF NOT EXISTS funding (
    symbol VARCHAR, funding_time TIMESTAMP, funding_rate DOUBLE, mark_price DOUBLE)
"""

#: 内联策略。`__FUND__` = 资金费声明块（各判据替换）。
STRAT_SRC = r'''
CONFIG = {
    "name": "funding_required_probe",
    "market": "crypto",
    "freq": "day",
    "bars": "crypto:1d",
    "universe": ["crypto:FQUSDT"],
    "period": ["20260101", "20260401"],
    __FUND__
}

REQUIRES = {"fields": []}


def signals(ctx):
    sql = """
    SELECT ts_code, time,
           CASE WHEN (row_number() OVER (PARTITION BY ts_code ORDER BY time) / 10) % 2 = 0
                THEN 1 ELSE -1 END AS signal,
           0.5 AS frac
    FROM bars
    ORDER BY ts_code, time
    """
    return ctx.sql_signal(sql)
'''


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {str(detail)[:600]}")


def _make_lake(root: Path):
    """恒定价 100 的 1d 序列 + 4h 周期的 funding（**覆盖整个 bars 窗口**，60 天 × 6 = 360 次）。"""
    import pandas as pd
    import lakedb

    root.mkdir(parents=True, exist_ok=True)
    cat, dat = root / "catalog.db", root / "data"
    if dat.exists():
        shutil.rmtree(dat)
    if cat.exists():
        cat.unlink()
    krows = []
    for i in range(NDAYS):
        ts = (pd.Timestamp("2026-01-01") + pd.Timedelta(days=i)).strftime("%Y-%m-%d 00:00:00")
        krows.append((SYM, "1d", ts, 100.0, 100.0, 100.0, 100.0,
                      1000.0, 100000.0, 10, 0.0, 0.0, "synthetic"))
    frows = []
    for i in range(NDAYS * 6):
        ts = (pd.Timestamp("2026-01-01") + pd.Timedelta(hours=4 * i)).strftime("%Y-%m-%d %H:%M:%S")
        frows.append((SYM, ts, 0.0001, 100.0, 4, 0.0001 * 6 * 365, True, None))
    con = duckdb.connect()
    try:
        lakedb.lake_attach(con, "crypto", ro=False, create=True,
                           catalog_override=cat, data_override=dat)
        con.execute(KLINE_DDL)
        con.execute(FUNDING_DDL)
        con.execute(FUNDING_RAW_DDL)
        kdf = pd.DataFrame(krows, columns=[
            "symbol", "freq", "ts", "open", "high", "low", "close", "volume",
            "quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume", "source"])
        fdf = pd.DataFrame(frows, columns=[
            "symbol", "funding_time", "funding_rate", "mark_price",
            "period_h", "annualized", "is_valid", "invalid_reason"])
        rawdf = fdf[["symbol", "funding_time", "funding_rate", "mark_price"]]
        for nm, df, tbl in (("_k", kdf, "kline"), ("_f", fdf, "funding_effective"),
                            ("_r", rawdf, "funding")):
            con.register(nm, df)
            try:
                con.execute(f"INSERT INTO {tbl} SELECT * FROM {nm}")
            finally:
                con.unregister(nm)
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


def _run(tag: str, strategy: Path) -> dict:
    out = TMP / tag
    res = _pl.run_backtest_pipeline({
        "strategy": str(strategy),
        "out_dir": str(out),
        "report_root": str(TMP / "reports"),
        "period": ("20260101", "20260131"),
    })
    rd = Path(res.get("run_dir") or "")
    m = json.loads((rd / "metrics.json").read_text(encoding="utf-8"))
    return {"res": res, "metrics": m, "crypto": (m.get("crypto") or {}),
            "perf": m.get("perf") or {}}


def main() -> int:
    cat, dat = _make_lake(TMP / "lake")
    real = _patch_attach(cat, dat)
    try:
        # ─────────────────── ① 未声明 ⇒ BadArgs（三条路都要点名）
        print("== ① 三者都没声明 ⇒ BadArgs，文案给三条路 ==")
        p0 = TMP / "fq_none.py"
        p0.write_text(STRAT_SRC.replace("__FUND__", ""), encoding="utf-8")
        try:
            _run("none", p0)
            ok("① 未声明必须拒跑", False, "居然跑通了 —— fail-closed 被删？")
        except BadArgs as e:
            msg = str(e)
            print(f"   文案：{msg[:220]}")
            ok("① 未声明 ⇒ BadArgs", True)
            ok("① 文案含三条路（funding / funding_rate / no_funding）",
               all(k in msg for k in ("funding", "funding_rate", "no_funding")), msg)
            ok("① 文案点名「为什么」（旧的 8h 缺省比真实高一倍）",
               "0.0001" in msg or "缺省" in msg, msg)
        except Exception as e:  # noqa: BLE001
            ok("① 未声明必须抛 BadArgs（不是别的异常）", False, f"{type(e).__name__}: {e}")

        # ─────────────────── ② funding="live" ⇒ real 路径
        print("\n== ② CONFIG['funding']='live' ⇒ 跑通，funding_mode=real ==")
        p1 = TMP / "fq_live.py"
        p1.write_text(STRAT_SRC.replace("__FUND__", '"funding": "live",'), encoding="utf-8")
        r1 = _run("live", p1)
        c1 = r1["crypto"]
        ok("② funding='live' ⇒ 跑通且 funding_mode == 'real'",
           c1.get("funding_mode") == "real", c1.get("funding_mode"))
        ok("② real 路径下 funding_rate_per_settlement 为 null（固定费率不适用）",
           c1.get("funding_rate_per_settlement") is None,
           c1.get("funding_rate_per_settlement"))
        ok("② real 路径下 funding_period.source == 'not_applicable'（按真实时刻结）",
           (c1.get("funding_period") or {}).get("source") == "not_applicable",
           c1.get("funding_period"))
        ok("② real 路径真的有资金费流水（否则本判据是空壳）",
           abs(float(c1.get("funding_paid") or 0.0)) > 0.0, c1.get("funding_paid"))

        # ─────────────────── ③ funding_rate=0.0 ⇒ 固定费率路径 + 显式 0 生效
        print("\n== ③ CONFIG['funding_rate']=0.0 ⇒ fixed 路径，且 0.0 必须生效 ==")
        p2 = TMP / "fq_zero.py"
        p2.write_text(STRAT_SRC.replace("__FUND__", '"funding_rate": 0.0,'), encoding="utf-8")
        r2 = _run("zero", p2)
        c2 = r2["crypto"]
        ok("③ funding_rate=0.0 ⇒ 跑通且 funding_mode == 'fixed'",
           c2.get("funding_mode") == "fixed", c2.get("funding_mode"))
        ok("③ 显式 0.0 生效（funding_rate_per_settlement == 0.0，不是被吞成缺省）",
           c2.get("funding_rate_per_settlement") == 0.0,
           c2.get("funding_rate_per_settlement"))
        ok("③ 0 费率 ⇒ funding_paid 恒 0",
           abs(float(c2.get("funding_paid") or 0.0)) < 1e-12, c2.get("funding_paid"))

        # ─────────────────── ④ no_funding ⇒ off
        print("\n== ④ CONFIG['no_funding']=True ⇒ funding_mode=off ==")
        p3 = TMP / "fq_off.py"
        p3.write_text(STRAT_SRC.replace("__FUND__", '"no_funding": True,'), encoding="utf-8")
        r3 = _run("off", p3)
        c3 = r3["crypto"]
        ok("④ no_funding ⇒ funding_mode == 'off'", c3.get("funding_mode") == "off",
           c3.get("funding_mode"))
        ok("④ off ⇒ funding_paid == 0", abs(float(c3.get("funding_paid") or 0.0)) < 1e-12,
           c3.get("funding_paid"))

        # ─────────────────── ⑤ B4c 配套：周期自动读库 + 产物出声
        print("\n== ⑤ B4c：fixed 路径必须自动读周期并写进产物 ==")
        p4 = TMP / "fq_fixed.py"
        p4.write_text(STRAT_SRC.replace("__FUND__", '"funding_rate": 0.0001,'), encoding="utf-8")
        r4 = _run("fixed", p4)
        c4 = r4["crypto"]
        fp = c4.get("funding_period") or {}
        print(f"   funding_period = {json.dumps(fp, ensure_ascii=False)[:400]}")
        ok("⑤ 产物带 funding_period 块", bool(fp), c4.keys())
        ok("⑤ source ∈ {observed, override, assumed_8h, not_applicable}",
           fp.get("source") in ("observed", "override", "assumed_8h", "not_applicable"),
           fp.get("source"))
        ok("⑤ 库里有 period_h=4 ⇒ source == 'observed'（自动读库真的接上了）",
           fp.get("source") == "observed", fp.get("source"))
        ok("⑤ period_h 观测到 4h（中位数）",
           float(fp.get("median_h") or 0.0) == 4.0, fp.get("median_h"))
        ok("⑤ period_h_by_symbol_n >= 1（逐符号周期表进了产物）",
           int(fp.get("period_h_by_symbol_n") or 0) >= 1, fp.get("period_h_by_symbol_n"))
        ok("⑤ 4h 周期 ⇒ 1d bar 一天结 6 次（年化按 24/4 折算，不是写死 ×3）",
           abs(float(c4.get("funding_annualized_period_h") or 0.0) - 4.0) < 1e-9,
           c4.get("funding_annualized_period_h"))
        ok("⑤ assumed_8h_symbols 为空（本轮全部符号都取到周期）",
           int(fp.get("assumed_8h_symbols_n") or 0) == 0, fp.get("assumed_8h_symbols"))

        # ─────────────────── ⑥ 旧口径可复现：--funding-interval-h 8 ⇒ 回 8h 槽位
        print("\n== ⑥ 旧口径复现：pl['funding_interval_h']=8 ⇒ source=override、回到 3 次/天 ==")
        p5 = TMP / "fq_old.py"
        p5.write_text(STRAT_SRC.replace("__FUND__", '"funding_rate": 0.0001,'), encoding="utf-8")
        out5 = TMP / "old"
        res5 = _pl.run_backtest_pipeline({
            "strategy": str(p5), "out_dir": str(out5),
            "report_root": str(TMP / "reports"),
            "period": ("20260101", "20260131"),
            "funding_interval_h": 8,
        })
        m5 = json.loads((Path(res5.get("run_dir") or "") / "metrics.json").read_text(encoding="utf-8"))
        c5 = m5.get("crypto") or {}
        fp5 = c5.get("funding_period") or {}
        ok("⑥ 显式 interval=8 ⇒ source == 'override'", fp5.get("source") == "override",
           fp5.get("source"))
        ok("⑥ 显式 interval=8 ⇒ annualized_period_h == 8（= 旧口径）",
           abs(float(fp5.get("annualized_period_h") or 0.0) - 8.0) < 1e-9,
           fp5.get("annualized_period_h"))
        # 零回归的定量证据：8h 的结算次数是 4h 的一半 ⇒ 资金费支出更少
        f4 = abs(float(c4.get("funding_paid") or 0.0))
        f8 = abs(float(c5.get("funding_paid") or 0.0))
        ok(f"⑥ 4h 周期的资金费支出约为 8h 的两倍（{f4:.2f} vs {f8:.2f}）",
           f4 > f8 * 1.5 if f8 > 0 else False, (f4, f8))
    finally:
        dblink.attach_crypto = real
        shutil.rmtree(TMP, ignore_errors=True)

    print(f"\n结果：PASS={PASS} FAIL={FAIL}  rc={0 if FAIL == 0 else 1}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
