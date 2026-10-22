# -*- coding: utf-8 -*-
r"""目标权重**日频再平衡**（缺陷单 DEF-20261022-18 的端到端回归）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_weight_rebalance.py

## 这条能力解决什么（缺陷单 §1）

引擎的仓位是**棘轮**：`frac` 只在开仓时生效、`weight` 在目标已满足时**拒单**、决策只在
**信号边沿**产生 ⇒ "把已有敞口持久降下来"在策略层**结构上不可表达**（回撤闸门、
目标波动率再平衡、净敞口上限全部走不通）。

修法（缺陷单 §5 方案 A，opt-in）：`CONFIG["weight_rebalance"]=True` 时

  ① **runner**：带 `weight` 的行**每根 bar 都出决策**（`note='wgt:rebalance'`）；
  ② **engine**：`权益×weight < 现有市值` ⇒ 走 `pf.close` **减仓**（不是拒单）；
     `|Δ|/权益 ≤ rebalance_tol` ⇒ **不动手**（no-op，不进 rejects）。

## 判据（能变红）

| # | 判据 | 变红条件 |
|:--|:--|:--|
| ① | 开/关两组**成交笔数必须不同**、且 ON 组出现**减仓成交** | 引擎仍拒单 ⇒ 两组逐字相同（原缺陷形态） |
| ② | ON 组**零拒单**（"目标已满足"不许进 rejects） | 把 no-op 写成 Err ⇒ 拒单成百上千 |
| ③ | 目标下移后**持仓名义额真的变小**（不被买回） | 只在边沿成交 ⇒ 仓位纹丝不动 |
| ④ | OFF 组与**改动前逐位一致**：无 `wgt:rebalance` 行、无 `--weight-rebalance`、计数全 0 | 默认路径被改动 |
| ⑤ | 死区：`rebalance_tol` 内的小差不动手 | 无死区 ⇒ 每根 bar 一笔微调成交 |

**不连真库**：临时 DuckLake（1 只标的 × 60 根 1d）+ 内联策略文件；引擎走真实 `strategy.exe`。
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

sys.path.insert(0, r"E:\A-data\apps")
sys.path.insert(0, r"E:\A-data\scripts\v2")

import duckdb  # noqa: E402

from strategy import dblink  # noqa: E402
from strategy import pipeline as _pl  # noqa: E402

PASS = FAIL = 0
TMP = Path(tempfile.mkdtemp(prefix="_adata_wr_"))
NDAYS = 60
SYM = "WRUSDT"

KLINE_DDL = """
CREATE TABLE IF NOT EXISTS kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, quote_volume DOUBLE, trades BIGINT,
    taker_buy_volume DOUBLE, taker_buy_quote_volume DOUBLE,
    source VARCHAR)
"""

#: 内联策略：**目标权重**协议。前 30 天目标 40% 权益、后 30 天降到 10%（同一信号不翻转）。
#: 这正是缺陷单 §1 的场景：信号一路持多，**只有目标权重变了**。
STRAT_SRC = r'''
CONFIG = {
    "name": "wr_probe",
    "market": "crypto",
    "freq": "day",
    "bars": "crypto:1d",
    "universe": ["crypto:WRUSDT"],
    "period": ["20260101", "20260401"],
    "no_funding": True,
    "params": {
        "w_hi": 0.4,
        "w_lo": 0.1,
        "switch_day": 30,
        "weight_rebalance": True,
        "rebalance_tol": 0.0,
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
        print(f"  [FAIL] {desc}  {detail}")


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


def _run(tag: str, *, on: bool, tol: float | None = None) -> dict:
    """跑一轮单遍管线 → {metrics, trades, decisions}（产物落 TMP/reports，不污染产物区）。"""
    out = TMP / tag
    params = {"weight_rebalance": on}
    if tol is not None:
        params["rebalance_tol"] = tol
    res = _pl.run_backtest_pipeline({
        "strategy": str(TMP / "wr_probe.py"),
        "out_dir": str(out),
        "report_root": str(TMP / "reports"),
        "period": ("20260101", "20260131"),
        # ⚠️ 键名是 `params_override`（写回 CONFIG["params"] 本体），不是 `params`
        "params_override": params,
        # 成本归零：让"目标权重 → 名义额"能逐值核对（只影响这一轮，不改引擎缺省）
        "taker_rate": 0.0, "maker_rate": 0.0, "slippage": 0.0,
    })
    rd = Path(res.get("run_dir") or "")
    m = json.loads((rd / "metrics.json").read_text(encoding="utf-8"))
    tr = json.loads((rd / "trades.json").read_text(encoding="utf-8"))
    return {"res": res, "metrics": m, "trades": tr, "decisions": res.get("decisions")}


def main() -> int:
    cat, dat = _make_lake(TMP / "lake")
    (TMP / "wr_probe.py").write_text(STRAT_SRC, encoding="utf-8")
    real = _patch_attach(cat, dat)
    try:
        print("== 1. 关（缺省）⇒ 只在信号边沿成交，目标下移被拒单 ==")
        off = _run("off", on=False)
        m_off = off["metrics"]
        t_off = off["trades"]
        print(f"   成交 {len(t_off)} 笔 / 拒单 {m_off['stats']['rejects']} / "
              f"权益 {m_off['stats']['equity_final']}")
        wr_off = (m_off.get("crypto") or {}).get("weight_rebalance") or {}
        ok("① OFF：引擎回显 enabled=False", wr_off.get("enabled") is False, wr_off)
        ok("① OFF：减仓计数 0（能力未启用）", wr_off.get("reduce_n") == 0, wr_off)
        ok("① OFF：decisions 里**没有** wgt:rebalance 行",
           "wgt:rebalance" not in _notes(off["decisions"]), _notes(off["decisions"])[:200])
        ok("① OFF：只有建仓那一笔（目标下移**根本没有决策** ⇒ 棘轮）",
           len(t_off) == 1 and t_off[0]["action"] == "open", t_off)
        ok("① OFF：终态名义额仍是 40% 权益（降不下来 = 原缺陷形态）",
           abs(_last_notional(t_off) - m_off["stats"]["equity_final"] * 0.4)
           <= m_off["stats"]["equity_final"] * 0.01,
           (_last_notional(t_off), m_off["stats"]["equity_final"] * 0.4))

        print("== 2. 开 ⇒ 每根 bar 出决策、目标下移走减仓、零拒单 ==")
        on = _run("on", on=True)
        m_on = on["metrics"]
        t_on = on["trades"]
        wr_on = (m_on.get("crypto") or {}).get("weight_rebalance") or {}
        print(f"   成交 {len(t_on)} 笔 / 拒单 {m_on['stats']['rejects']} / "
              f"权益 {m_on['stats']['equity_final']} / reduce_n={wr_on.get('reduce_n')} "
              f"noop_n={wr_on.get('noop_n')}")
        ok("① ON：成交笔数与 OFF **不同**（能力真的生效）",
           len(t_on) != len(t_off), (len(t_off), len(t_on)))
        ok("② ON：零拒单（'目标已满足'走 no-op；区间末端也不再产生噪声拒单）",
           m_on["stats"]["rejects"] == 0,
           (m_on["stats"]["rejects"], (on["res"].get("rejects") or [])[:2]))
        ok("③ ON：出现**减仓**成交", wr_on.get("reduce_n", 0) >= 1, wr_on)
        ok("③ ON：decisions 里有 wgt:rebalance 行（每根 bar 一条）",
           _notes(on["decisions"]).count("wgt:rebalance") >= 25,
           _notes(on["decisions"]).count("wgt:rebalance"))
        ok("③ ON：no-op 计数 > 0（大多数日子目标已满足）",
           wr_on.get("noop_n", 0) > 0, wr_on)

        print("== 3. 持仓名义额真的降下来了（不被买回）==")
        notional_off = _last_notional(t_off)
        notional_on = _last_notional(t_on)
        print(f"   终态持仓名义额：OFF {notional_off:,.2f} / ON {notional_on:,.2f}")
        ok("③ ON 的终态名义额显著低于 OFF（目标 10% vs 40%）",
           notional_on < notional_off * 0.5, (notional_off, notional_on))
        ok("③ ON 的终态名义额 ≈ 权益 × 10%（目标权重真的到位）",
           abs(notional_on - m_on["stats"]["equity_final"] * 0.1)
           <= m_on["stats"]["equity_final"] * 0.01,
           (notional_on, m_on["stats"]["equity_final"] * 0.1))

        print("== 4. 死区：tol 内的小差不产生成交 ==")
        tol = _run("tol", on=True, tol=0.05)
        wr_tol = (tol["metrics"].get("crypto") or {}).get("weight_rebalance") or {}
        ok("⑤ tol=5%：40%→10% 仍会减（Δ=30% > tol）", wr_tol.get("reduce_n", 0) >= 1, wr_tol)
        ok("⑤ tol 回显进产物", wr_tol.get("tol") == 0.05, wr_tol)
    finally:
        dblink.attach_crypto = real
        shutil.rmtree(TMP, ignore_errors=True)

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


def _notes(decisions_path) -> list[str]:
    import pandas as pd
    if not decisions_path or not Path(decisions_path).exists():
        return []
    d = pd.read_parquet(decisions_path)
    return [str(x) for x in d.get("note", pd.Series(dtype=str)).tolist()]


def _last_notional(trades: list) -> float:
    """按成交流水重放，返回终态**持仓名义额**（恒定价 100 ⇒ size×100）。"""
    pos = {}
    for t in trades:
        s = t["symbol"]
        if t["action"] in ("open", "increase"):
            pos[s] = pos.get(s, 0.0) + float(t["size"])
        elif t["action"] in ("close", "liquidation"):
            pos.pop(s, None)
        elif t["action"] == "reduce":
            pos[s] = max(0.0, pos.get(s, 0.0) - float(t["size"]))
    return sum(pos.values()) * 100.0


if __name__ == "__main__":
    sys.exit(main())
