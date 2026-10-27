# -*- coding: utf-8 -*-
r"""`--target-portfolio` 的 **pipeline 接线**回归（DEF-20261023-03 主体的 Python 侧那一半）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_target_portfolio_wiring.py

## 为什么需要这个文件

引擎侧能力（`--target-portfolio`）与判据在 Rust 里（`engine_crypto::tests::target_portfolio_*`），
但**策略文件根本够不到那个旗标** —— `run_backtest_pipeline` 不会把 `CONFIG.params` 里的键
翻成引擎参数。没有这条接线，能力等于只有手搓 `strategy.exe` 才用得上。

## 判据（每条都写清"怎么变红"）

| # | 判据 | 变红条件 |
|:--|:--|:--|
| ① | 缺省（不带该键）⇒ 引擎回显 `target_portfolio.enabled=False`、`reduce_n=0`、decisions 里没有 `wgt:rebalance` 行、产物无该块 | 缺省也传旗标 ⇒ 既有 run 的行为变了 |
| ② | `CONFIG.params.target_portfolio=True` ⇒ 传进引擎（`enabled=True`），且**目标下调真的减仓**（`reduce_n>0`、末态名义额贴到新目标） | 接线被摘掉 ⇒ 引擎回显 `enabled=False`、仓位停在旧目标 |
| ③ | 域守卫：ashare/fut + 开 ⇒ `BadArgs`；crypto + 开 ⇒ 放行；任意域 + 关 ⇒ 放行 | 守卫被删 ⇒ 异域静默失效 |
| ④ | **负例自证**：monkeypatch `_run_exe` 把 `--target-portfolio` 从 argv 里摘掉 ⇒ ② 的 `enabled=True` 断言必须不成立 | 判据抓不到这个变异 ⇒ 它不是判据 |

**不连真库**：临时 DuckLake（1 只标的 × 60 根 1d，恒定价 100）+ 内联策略；引擎走真实 `strategy.exe`。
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

_APPS = Path(__file__).resolve().parents[2]                # <仓根>/apps（不写死盘符）
sys.path.insert(0, str(_APPS))
sys.path.insert(0, str(_APPS.parent / "scripts" / "v2"))

import duckdb  # noqa: E402

from strategy import dblink  # noqa: E402
from strategy import pipeline as _pl  # noqa: E402

PASS = FAIL = 0
TMP = Path(tempfile.mkdtemp(prefix="_adata_tp_"))
NDAYS = 60
SYM = "TPUSDT"

KLINE_DDL = """
CREATE TABLE IF NOT EXISTS kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, quote_volume DOUBLE, trades BIGINT,
    taker_buy_volume DOUBLE, taker_buy_quote_volume DOUBLE,
    source VARCHAR)
"""

#: 内联策略：**目标权重**协议 + `target_portfolio` 声明。
#: 前 30 天目标 40% 权益、后 30 天降到 10%（信号一路持多，**只有目标变了**）。
#: `__TP__` 会被替换成 True/False，生成"声明了"与"没声明"两份策略文件。
STRAT_SRC = r'''
CONFIG = {
    "name": "tp_probe",
    "market": "crypto",
    "freq": "day",
    "bars": "crypto:1d",
    "universe": ["crypto:TPUSDT"],
    "period": ["20260101", "20260401"],
    "no_funding": True,
    "params": {
        "w_hi": 0.4,
        "w_lo": 0.1,
        "switch_day": 30,
        "target_portfolio": __TP__,
    },
}

REQUIRES = {"fields": []}


def signals(ctx):
    p = CONFIG["params"]
    sql = """
    SELECT ts_code, time, 1 AS signal,
           CASE WHEN row_number() OVER (PARTITION BY ts_code ORDER BY time) > %d
                THEN %s ELSE %s END AS weight
    FROM bars
    ORDER BY ts_code, time
    """ % (int(p["switch_day"]), float(p["w_lo"]), float(p["w_hi"]))
    return ctx.sql_signal(sql)
'''


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {str(detail)[:500]}")


def _make_lake(root: Path):
    """恒定价 100 的 1d 序列（价格不动 ⇒ 权益只受费用影响，目标权重可比）。"""
    import pandas as pd
    import lakedb

    root.mkdir(parents=True, exist_ok=True)
    cat, dat = root / "catalog.db", root / "data"
    if dat.exists():
        shutil.rmtree(dat)
    if cat.exists():
        cat.unlink()
    rows = []
    for i in range(NDAYS):
        ts = (pd.Timestamp("2026-01-01") + pd.Timedelta(days=i)).strftime("%Y-%m-%d 00:00:00")
        rows.append((SYM, "1d", ts, 100.0, 100.0, 100.0, 100.0,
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


def _run(tag: str, strategy: Path) -> dict:
    out = TMP / tag
    res = _pl.run_backtest_pipeline({
        "strategy": str(strategy),
        "out_dir": str(out),
        "report_root": str(TMP / "reports"),
        "period": ("20260101", "20260131"),
        # 成本归零：让"目标权重 → 名义额"能逐值核对（只影响这一轮，不改引擎缺省）
        "taker_rate": 0.0, "maker_rate": 0.0, "slippage": 0.0,
    })
    rd = Path(res.get("run_dir") or "")
    m = json.loads((rd / "metrics.json").read_text(encoding="utf-8"))
    tr = json.loads((rd / "trades.json").read_text(encoding="utf-8"))
    return {"res": res, "metrics": m, "trades": tr, "decisions": res.get("decisions")}


def _notes(dec_path) -> str:
    import pandas as pd

    if not dec_path:
        return ""
    d = pd.read_parquet(dec_path)
    return "" if "note" not in d.columns else "|".join(d["note"].astype(str).tolist())


def _tp_block(m: dict) -> dict:
    return ((m.get("crypto") or {}).get("target_portfolio") or {})


def main() -> int:
    cat, dat = _make_lake(TMP / "lake")
    off_py = TMP / "tp_off.py"
    on_py = TMP / "tp_on.py"
    off_py.write_text(STRAT_SRC.replace("__TP__", "False"), encoding="utf-8")
    on_py.write_text(STRAT_SRC.replace("__TP__", "True"), encoding="utf-8")
    real = _patch_attach(cat, dat)
    try:
        # ─────────────────────────── ① 缺省（不声明）
        print("== ① 缺省（CONFIG.params 里没有 target_portfolio）⇒ 一个旗标都不加 ==")
        r_off = _run("off", off_py)
        m_off = r_off["metrics"]
        tp_off = _tp_block(m_off)
        print(f"   产物 crypto.target_portfolio = {json.dumps(tp_off, ensure_ascii=False)[:160]}")
        ok("① 引擎回显 enabled=False", tp_off.get("enabled") is False, tp_off)
        ok("① 减仓/开仓计数全 0",
           (tp_off.get("reduce_n"), tp_off.get("increase_n"), tp_off.get("noop_n")) == (0, 0, 0),
           tp_off)
        ok("① decisions 里**没有** wgt:rebalance 行（仍是边沿语义）",
           "wgt:rebalance" not in _notes(r_off["decisions"]),
           _notes(r_off["decisions"])[:200])
        ok("① 产物顶层没有 target_portfolio 键（keep 没被污染）",
           m_off.get("target_portfolio") is None, m_off.get("target_portfolio"))
        ok("① 只有建仓那一笔（目标下移**根本没有决策**）",
           len(r_off["trades"]) == 1 and r_off["trades"][0]["action"] == "open",
           [(t["action"], t["size"]) for t in r_off["trades"]][:5])

        # ─────────────────────────── ② CONFIG.params 声明 ⇒ 传进引擎且真的减仓
        print("\n== ② CONFIG.params.target_portfolio=True ⇒ 传进引擎，目标下调真的减仓 ==")
        r_on = _run("on", on_py)
        m_on = r_on["metrics"]
        tp_on = _tp_block(m_on)
        print(f"   产物 crypto.target_portfolio = {json.dumps(tp_on, ensure_ascii=False)[:200]}")
        ok("② 引擎回显 enabled=True（接线生效）", tp_on.get("enabled") is True, tp_on)
        ok("② 目标下调产生了减仓成交（reduce_n > 0）",
           (tp_on.get("reduce_n") or 0) > 0, tp_on)
        ok("② decisions 里有 wgt:rebalance 行（每根 bar 出决策）",
           "wgt:rebalance" in _notes(r_on["decisions"]), _notes(r_on["decisions"])[:200])
        acts = [t["action"] for t in r_on["trades"]]
        ok("② 成交里出现 reduce/close（不是只有 open）",
           any(a in ("reduce", "close") for a in acts), acts[:10])
        ok("② 成交笔数比缺省多（能力真的在动）",
           len(r_on["trades"]) > len(r_off["trades"]),
           (len(r_off["trades"]), len(r_on["trades"])))
        # 末态名义额：目标 10% × 权益（价格恒定 ⇒ 可逐值核对）
        eq = m_on["stats"]["equity_final"]
        end_notional = sum(t["size"] * 100.0 for t in r_on["trades"]
                           if t["action"] == "open") - sum(
            t["size"] * 100.0 for t in r_on["trades"] if t["action"] in ("reduce", "close"))
        ok(f"② 末态名义额贴到新目标（≈{0.1 * eq:.0f}，实得 {end_notional:.0f}）",
           abs(end_notional - 0.1 * eq) < 0.02 * eq, (end_notional, 0.1 * eq))
        # `_build_result(keep=…)` 是 `{**keep, …}` ⇒ keep 的键就是产物顶层键
        ok("② 产物顶层记了 target_portfolio（可追溯）",
           (m_on.get("target_portfolio") or {}).get("enabled") is True,
           m_on.get("target_portfolio"))

        # ─────────────────────────── ③ 域守卫（纯函数）
        print("\n== ③ 域守卫：异域 + 开 ⇒ BadArgs ==")
        try:
            _pl.check_target_portfolio_domain("ashare", True)
            ok("③ ashare + on ⇒ BadArgs", False, "没有报错")
        except _pl.BadArgs as e:
            ok("③ ashare + on ⇒ BadArgs 且点名域", "ashare" in str(e), str(e)[:120])
        try:
            _pl.check_target_portfolio_domain("fut", True)
            ok("③ fut + on ⇒ BadArgs", False, "没有报错")
        except _pl.BadArgs as e:
            ok("③ fut + on ⇒ BadArgs", "fut" in str(e), str(e)[:120])
        for dk in ("crypto", "ashare", "fut", "etf"):
            try:
                _pl.check_target_portfolio_domain(dk, False)
            except _pl.BadArgs as e:      # pragma: no cover - 只会在判据红时到这里
                ok(f"③ {dk} + off ⇒ 放行", False, str(e)[:120])
                break
        else:
            ok("③ 关着时任意域都放行（不影响既有 run）", True)
        ok("③ crypto + on ⇒ 放行", (lambda: (
            _pl.check_target_portfolio_domain("crypto", True), True)[1])())

        # ─────────────────────────── ④ 负例：摘掉接线 ⇒ ② 的断言必须不成立
        print("\n== ④ 负例：monkeypatch 把 --target-portfolio 从 argv 里摘掉 ==")
        real_exe = _pl._run_exe

        def _strip(exe, bars, decisions, fill_mode, defer_max, extra=None):
            extra = [a for a in (extra or []) if a != "--target-portfolio"]
            return real_exe(exe, bars, decisions, fill_mode, defer_max, extra)

        _pl._run_exe = _strip
        try:
            r_mut = _run("on_mut", on_py)
        finally:
            _pl._run_exe = real_exe
        tp_mut = _tp_block(r_mut["metrics"])
        ok("④ 变异后 enabled 变回 False（判据抓得到「接线被摘」）",
           tp_mut.get("enabled") is False, tp_mut)
        ok("④ 变异后 reduce_n 回到 0（能力确实依赖那条旗标）",
           (tp_mut.get("reduce_n") or 0) == 0, tp_mut)
        ok("④ 变异后成交笔数回落到缺省水平",
           len(r_mut["trades"]) == len(r_off["trades"]),
           (len(r_off["trades"]), len(r_mut["trades"])))
    finally:
        dblink.attach_crypto = real

    print(f"\n结果：PASS={PASS} FAIL={FAIL}")
    print(f"（夹具目录 {TMP}，`_adata_` 前缀可整体清理）")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
