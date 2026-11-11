# -*- coding: utf-8 -*-
r"""**成本/资金费来源回显**（B1 · 加密域重构 W0，2026-11-10）的钉子。

跑法：%PY% E:\A-data\apps\strategy\tests\test_crypto_cost_provenance.py

## 为什么需要这个文件（PLAN §3.2 S2 / §4-B1）

产物 `crypto.costs` 此前只有**值**，没有"这个值是谁选的" —— 于是 D1（平仓按 maker、实盘
100% MARKET = taker 5bp）与 D3（资金费按 8h 槽位、库里 4h 占 62.1%）的共同根因
「**没人知道自己用的是缺省**」在产物层面根本查不出来。

B1 加了三样东西（**只加字段，不改任何计算**）：
`crypto.costs.sources`（逐项来源）/ `crypto.costs_incomplete`（关键项还有缺省 ⇒ true）/
`crypto.generation`（口径世代 `g1`）。本文件钉住它们**说真话**。

## 判据（每条都写清"怎么变红"）

| # | 判据 | 变红条件 |
|:--|:--|:--|
| ① | 策略没声明、CLI 也没给 ⇒ `costs.sources.exit_fill=="EngineDefault"`、`costs.exit_fill=="taker"`（**B2 之后的引擎缺省**）、`costs_incomplete==true`、`generation=="g2"`；真值表类 = `Table` | 把来源写死成 `Flag`/`Config` ⇒ 断言立即红（它就不是"缺省"了） |
| ② | 策略 `CONFIG` 声明 `exit_fill="taker"` ⇒ `sources.exit_fill=="Config"` **且** `costs.exit_fill=="taker"` | 只改标注不通值 ⇒ 产物说"策略选的"却跑 maker（本判据当场红） |
| ③ | CLI/`pl` 显式给 `exit_fill` ⇒ `sources.exit_fill=="Flag"` 且**压过** CONFIG（`maker_no_slip`） | 优先级反了/来源写错 ⇒ 红 |
| ④ | **零回归**：把 `--cost-provenance` 从 argv 摘掉（= 引入前的调用形态）⇒ `sources` 全 `Unknown` 且 **`perf` 与 ① 逐位相同** | 新字段参与了计算 ⇒ perf 变 |
| ⑤ | **撒谎必被拒**：声称 `exit_fill=Flag` 但 argv 里没有 `--exit-fill` ⇒ 引擎 `bad_args` 拒跑 | 一致性校验被删 ⇒ 产物又变成"会说谎的工具" |

**不连真库**：临时 DuckLake（1 只标的 × 60 根 1d，恒定价 100）+ 内联策略；引擎走真实
`strategy.exe`（与 `test_target_portfolio_wiring.py` 同款夹具）。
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

from strategy import dblink  # noqa: E402
from strategy import pipeline as _pl  # noqa: E402

PASS = FAIL = 0
TMP = Path(tempfile.mkdtemp(prefix="_adata_costprov_"))
NDAYS = 60
SYM = "CPUSDT"

#: 引擎侧 `CostSource` 的 10 个可标注项（B1 契约；少一个说明接线断了）
ALL_ITEMS = ("taker_rate", "maker_rate", "slippage", "exit_fill", "liq_fee_rate",
             "liq_forfeit_margin", "funding_rate", "maint_tiers", "symbol_filters",
             "leverage_brackets")
#: 关键项（= 决定 `costs_incomplete` 的那 7 个）
KEY_ITEMS = ("taker_rate", "maker_rate", "slippage", "exit_fill", "liq_fee_rate",
             "liq_forfeit_margin", "funding_rate")
VALID_SOURCES = {"Unknown", "Flag", "Config", "EngineDefault", "Table", "Auto"}

KLINE_DDL = """
CREATE TABLE IF NOT EXISTS kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, quote_volume DOUBLE, trades BIGINT,
    taker_buy_volume DOUBLE, taker_buy_quote_volume DOUBLE,
    source VARCHAR)
"""

#: 内联策略。`__EF__` = `""`（不声明）或 `"exit_fill": "taker",`（声明）。
#: 每 10 根翻一次方向 ⇒ 有真实的开/平成交（费用才会受 exit_fill 影响）。
STRAT_SRC = r'''
CONFIG = {
    "name": "cost_prov_probe",
    "market": "crypto",
    "freq": "day",
    "bars": "crypto:1d",
    "universe": ["crypto:CPUSDT"],
    "period": ["20260101", "20260401"],
    "no_funding": True,
    __EF__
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
    """恒定价 100 的 1d 序列（价格不动 ⇒ 权益只受费用影响，成本口径可单独考察）。"""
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


def _run(tag: str, strategy: Path, **pl_extra) -> dict:
    out = TMP / tag
    res = _pl.run_backtest_pipeline({
        "strategy": str(strategy),
        "out_dir": str(out),
        "report_root": str(TMP / "reports"),
        "period": ("20260101", "20260131"),
        **pl_extra,
    })
    rd = Path(res.get("run_dir") or "")
    m = json.loads((rd / "metrics.json").read_text(encoding="utf-8"))
    return {"res": res, "metrics": m, "crypto": (m.get("crypto") or {}),
            "perf": m.get("perf") or {}}


def main() -> int:
    cat, dat = _make_lake(TMP / "lake")
    off_py = TMP / "cp_off.py"
    on_py = TMP / "cp_on.py"
    off_py.write_text(STRAT_SRC.replace("__EF__", ""), encoding="utf-8")
    on_py.write_text(STRAT_SRC.replace("__EF__", '"exit_fill": "taker",'), encoding="utf-8")
    real = _patch_attach(cat, dat)
    try:
        # ─────────────────── ① 没人给 ⇒ EngineDefault + costs_incomplete=true
        print("== ① 策略没声明、CLI 也没给 ⇒ 来源必须是 EngineDefault（不是 Flag/Config）==")
        r_off = _run("off", off_py)
        c_off = r_off["crypto"]
        costs_off = c_off.get("costs") or {}
        src_off = costs_off.get("sources") or {}
        print(f"   costs.sources = {json.dumps(src_off, ensure_ascii=False)}")
        ok("① generation == 'g2'（B2 之后：平仓缺省 taker ⇒ 换代；见 `generation_of`）",
           c_off.get("generation") == "g2", c_off.get("generation"))
        ok("① 10 个可标注项都在（接线没断）", set(src_off) == set(ALL_ITEMS),
           sorted(set(ALL_ITEMS) ^ set(src_off)))
        ok("① 每个来源值都合法（6 个枚举之一）",
           all(v in VALID_SOURCES for v in src_off.values()), src_off)
        ok("① exit_fill 来源 == EngineDefault（**不许**写成 Flag/Config）",
           src_off.get("exit_fill") == "EngineDefault", src_off.get("exit_fill"))
        ok("① 成本值是引擎缺省 taker（B2 之后；与来源自洽）",
           costs_off.get("exit_fill") == "taker", costs_off.get("exit_fill"))
        ok("① costs_incomplete == true（关键项还有缺省）",
           c_off.get("costs_incomplete") is True, c_off.get("costs_incomplete"))
        ok("① costs_incomplete_items 点名了 exit_fill / slippage",
           {"exit_fill", "slippage"}.issubset(set(c_off.get("costs_incomplete_items") or [])),
           c_off.get("costs_incomplete_items"))
        ok("① 真值表类三项 == Table（B6：仓内快照自动装配）",
           all(src_off.get(k) == "Table"
               for k in ("maint_tiers", "symbol_filters", "leverage_brackets")),
           {k: src_off.get(k) for k in ("maint_tiers", "symbol_filters", "leverage_brackets")})
        ok("① 资金费已关闭（no_funding）⇒ funding_rate 记 Auto（本轮不适用），不算「缺省」",
           src_off.get("funding_rate") == "Auto"
           and "funding_rate" not in (c_off.get("costs_incomplete_items") or []),
           (src_off.get("funding_rate"), c_off.get("costs_incomplete_items")))
        ok("① 有真实成交（否则后面的费用断言无意义）",
           (r_off["metrics"].get("stats") or {}).get("trades", 0) > 0,
           (r_off["metrics"].get("stats") or {}).get("trades"))

        # ─────────────────── ② 策略 CONFIG 声明 ⇒ Config **且真的生效**
        print("\n== ② 策略 CONFIG 声明 exit_fill=taker ⇒ 来源 Config，且成本值必须真是 taker ==")
        r_on = _run("on", on_py)
        c_on = r_on["crypto"]
        costs_on = c_on.get("costs") or {}
        src_on = costs_on.get("sources") or {}
        print(f"   costs.exit_fill = {costs_on.get('exit_fill')} | "
              f"source = {src_on.get('exit_fill')}")
        ok("② 来源 == Config", src_on.get("exit_fill") == "Config", src_on.get("exit_fill"))
        ok("② 生效值 == taker（**标注与值必须一致**，否则产物在撒谎）",
           costs_on.get("exit_fill") == "taker", costs_on.get("exit_fill"))
        ok("② exit_fill 已移出 costs_incomplete_items（策略自己选了它）",
           "exit_fill" not in (c_on.get("costs_incomplete_items") or []),
           c_on.get("costs_incomplete_items"))
        fe_off = (r_off["metrics"].get("stats") or {}).get("total_fees")
        fe_on = (r_on["metrics"].get("stats") or {}).get("total_fees")
        # 🔴 B2（2026-11-10）之后**缺省也是 taker** ⇒ 声明 taker 与不声明**费用应当逐位相同**。
        #    这条比原来的 ">= " 更强：它证明"策略声明"没有偷偷换成别的口径（例如又把 maker 请回来）。
        ok(f"② 声明 taker 与引擎缺省（B2 之后也是 taker）费用逐位相同（{fe_off} vs {fe_on}）",
           fe_on is not None and fe_off is not None and fe_on == fe_off, (fe_off, fe_on))

        # ─────────────────── ③ pl 显式 ⇒ Flag 且压过 CONFIG
        print("\n== ③ CLI/pl 显式给 exit_fill ⇒ 来源 Flag，且优先于 CONFIG ==")
        r_flag = _run("flag", on_py, exit_fill="maker_no_slip")
        c_flag = r_flag["crypto"]
        costs_flag = c_flag.get("costs") or {}
        src_flag = costs_flag.get("sources") or {}
        ok("③ 来源 == Flag", src_flag.get("exit_fill") == "Flag", src_flag.get("exit_fill"))
        ok("③ 生效值 == maker_no_slip（pl 压过 CONFIG 的 taker）",
           costs_flag.get("exit_fill") == "maker_no_slip", costs_flag.get("exit_fill"))

        # ─────────────────── ④ 零回归：摘掉 --cost-provenance ⇒ 全 Unknown 且 perf 逐位相同
        print("\n== ④ 零回归：把 --cost-provenance 摘掉（= 引入前的调用形态）==")
        real_exe = _pl._run_exe

        def _strip(exe, bars, decisions, fill_mode, defer_max, extra=None):
            extra = list(extra or [])
            if "--cost-provenance" in extra:
                i = extra.index("--cost-provenance")
                del extra[i:i + 2]
            return real_exe(exe, bars, decisions, fill_mode, defer_max, extra)

        _pl._run_exe = _strip
        try:
            r_unk = _run("unk", off_py)
        finally:
            _pl._run_exe = real_exe
        c_unk = r_unk["crypto"]
        src_unk = (c_unk.get("costs") or {}).get("sources") or {}
        print(f"   无旗标 costs.sources = {json.dumps(src_unk, ensure_ascii=False)}")
        ok("④ 没有来源输入 ⇒ 全部 Unknown（引擎不猜「是不是策略选的」）",
           set(src_unk.values()) == {"Unknown"}, set(src_unk.values()))
        ok("④ Unknown 也算「不完整」（不知道 ≠ 完整）",
           c_unk.get("costs_incomplete") is True, c_unk.get("costs_incomplete"))
        d = {k: (r_off["perf"].get(k), r_unk["perf"].get(k))
             for k in set(r_off["perf"]) | set(r_unk["perf"])
             if r_off["perf"].get(k) != r_unk["perf"].get(k)}
        ok("④ **perf 逐位相同**（来源回显不参与任何计算）", not d, d)
        ok("④ 成交/费用也逐位相同",
           (r_off["metrics"].get("stats") or {}).get("total_fees")
           == (r_unk["metrics"].get("stats") or {}).get("total_fees"),
           ((r_off["metrics"].get("stats") or {}).get("total_fees"),
            (r_unk["metrics"].get("stats") or {}).get("total_fees")))

        # ─────────────────── ⑤ 撒谎必被拒（一致性校验）
        print("\n== ⑤ 负例：声称 exit_fill=Flag 却没给 --exit-fill ⇒ 引擎必须拒跑 ==")

        def _lie(exe, bars, decisions, fill_mode, defer_max, extra=None):
            extra = list(extra or [])
            if "--cost-provenance" in extra:
                i = extra.index("--cost-provenance")
                extra[i + 1] = json.dumps({"exit_fill": "Flag"}, ensure_ascii=False)
            return real_exe(exe, bars, decisions, fill_mode, defer_max, extra)

        _pl._run_exe = _lie
        try:
            _run("lie", off_py)
            ok("⑤ 撒谎（Flag 却没有旗标）必须 bad_args 拒跑", False, "竟然跑完了")
        except _pl.BadArgs as e:
            ok("⑤ 撒谎被拒，且文案点名 --cost-provenance", "--cost-provenance" in str(e),
               str(e)[:200])
        except Exception as e:                     # noqa: BLE001
            ok("⑤ 撒谎被拒（BadArgs 语义）", False, f"{type(e).__name__}: {e}"[:200])
        finally:
            _pl._run_exe = real_exe
    finally:
        dblink.attach_crypto = real

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    print(f"（夹具目录 {TMP}，`_adata_` 前缀可整体清理）")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
