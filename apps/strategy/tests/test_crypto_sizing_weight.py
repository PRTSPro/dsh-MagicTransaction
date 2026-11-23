# -*- coding: utf-8 -*-
r"""加密策略 · **仓位/杠杆口径**（`crypto_trend_daily_v3` 迁到引擎新口径的回归）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_crypto_sizing_weight.py

## 为什么有这个套件（2026-10-23）

引擎在 2026-10-22/23 变了两件与"钱"直接相关的事，策略侧必须跟着改，否则读数不是"换了口径"
而是"压根跑不了 / 跑出来含义错"：

1. **`weight` = 目标名义/权益（契约 v7）+ `--weight-rebalance`（双向，可减仓）
   + `--notional-lev`（目标名义倍数）** —— 旧 `frac`（保证金占可用现金）那一套
   "逐笔现金衰减"要靠 SQL 里的 `runsum` 分母补丁去抵消，且**调仓目标下移会拒单**；
2. **试跑轮（`--capital 1e9`）撞逐符号档位表末档 fail-closed** —— 实测 DOGE 名义
   4,191 万 > 末档 3,000 万、SUI 8,677 万 > 500 万 ⇒ **整单 rc=3，一条读数都拿不到**
   （不是策略的错：试跑轮只为拿"若成交"的价格/日期事实）。修法 = 试跑轮剥离
   `--maint-tiers`（终跑轮照旧全开）。

本文件钉住三组判据：
  A. `_strip_flag_pairs`（试跑轮剥离）—— 3 例：正常剥离 / 无命中原样 / 多个旗标；
  B. 策略 SQL 的 weight 口径 —— **Σweight ≤ 1 恒成立**（因此永远不会因 weight 越界拒单）、
     `leverage` 列 = 1、signal ∈ {-1,0,1}、`sizing_mode="frac"` 仍能出旧列（历史可复现）；
  C. 源码级：pipeline 的试跑调用**必须**走 `_strip_flag_pairs(crypto_extra, {"--maint-tiers"})`。

**不连真库**：合成 bars（3 只 × 60 根 1d）在内存 duckdb 里跑。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

APP = Path(r"E:\A-data\apps")
sys.path.insert(0, str(APP))

import duckdb  # noqa: E402

PASS = FAIL = 0
STRAT = APP / "strategy" / "examples" / "crypto" / "_retired" / "crypto_trend_daily_v3.py"
#: 2026-11-22 策略 review 后 v3 已归档（`_retired/`）：本条回归测的是「weight/frac 口径」，
#: 样本文件在哪一层不影响判据 —— 仍读归档副本，保证判据钉住的是同一份实现。
PIPELINE = APP / "strategy" / "pipeline.py"


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def _load_strategy():
    spec = importlib.util.spec_from_file_location("_ctd_v3_for_test", STRAT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)          # type: ignore[union-attr]
    return mod


def _bars_con() -> "duckdb.DuckDBPyConnection":
    """3 只标的 × 120 根日线（含 BTCUSDT —— 策略的市场闸门要它）。

    ⚠️ 必须 > `min_age_bars`（=90，上市龄门槛），否则谁都不入池 ⇒ Σweight 恒 0，
    判据会"全绿但什么也没测"（本条曾被自己写的"有量"负对照抓到）。
    """
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE bars (ts_code VARCHAR, time DATE, open DOUBLE, high DOUBLE, "
        "low DOUBLE, close DOUBLE, vol DOUBLE, amount DOUBLE)")
    for i, sym in enumerate(("BTCUSDT", "AAAUSDT", "BBBUSDT")):
        # 价格必须**随时间有趋势**（否则 m15/m20… 全为 0 ⇒ score=0 ⇒ weight=0 ⇒ 判据空转）
        con.execute(
            """
            INSERT INTO bars
            SELECT ? AS ts_code,
                   DATE '2026-01-01' + to_days(CAST(d AS INTEGER)) AS time,
                   100.0 * (1 + 0.002 * d) * ?,
                   101.0 * (1 + 0.002 * d) * ?,
                    99.0 * (1 + 0.002 * d) * ?,
                   100.0 * (1 + 0.002 * d) * ?,
                   1000.0,
                   5.0e7 * ?
            FROM range(120) t(d)
            """,
            [sym, 1 + i * 0.1, 1 + i * 0.1, 1 + i * 0.1,
             1 + i * 0.1, 1 + i * 0.2],
        )
    return con


def test_strip_flag_pairs() -> None:
    print("[A] _strip_flag_pairs（试跑轮剥离 --maint-tiers）")
    from strategy.pipeline import _strip_flag_pairs

    extra = ["--maint-tiers", r"E:\x\mmr.json", "--taker-rate", "0.0004",
             "--market", "crypto"]
    got = _strip_flag_pairs(extra, {"--maint-tiers"})
    check("剥离旗标与其值", got == ["--taker-rate", "0.0004", "--market", "crypto"], str(got))
    check("无命中时原样返回",
          _strip_flag_pairs(["--a", "1"], {"--maint-tiers"}) == ["--a", "1"])
    multi = ["--maint-tiers", "p1", "--leverage-brackets", "p2", "--keep", "x"]
    check("多个旗标一起剥",
          _strip_flag_pairs(multi, {"--maint-tiers", "--leverage-brackets"}) == ["--keep", "x"])


def test_weight_sql() -> None:
    print("[B] 策略 SQL：weight 口径")
    mod = _load_strategy()
    p = dict(mod.CONFIG["params"])
    p["sizing_mode"] = "weight"
    con = _bars_con()
    try:
        sql = mod._signal_sql(p)
        rows = con.execute(sql).fetchall()
        cols = [d[0] for d in con.execute(sql).description]
        check("列 = ts_code,time,signal,weight,leverage",
              cols == ["ts_code", "time", "signal", "weight", "leverage"], str(cols))
        sig_ok = all(r[2] in (-1, 0, 1) for r in rows)
        check("signal ∈ {-1,0,1}", sig_ok)
        lev_ok = all(abs(float(r[4]) - 1.0) < 1e-12 for r in rows)
        check("leverage 列 = 1.0（缺省 lev=1，保证金 = 名义）", lev_ok)
        check("weight ≥ 0 恒成立（方向由 signal 表达）",
              all(float(r[3]) >= 0.0 for r in rows))
        gross: dict = {}
        for _c, t, _s, w, _l in rows:
            gross[t] = gross.get(t, 0.0) + float(w)
        worst = max(gross.values()) if gross else 0.0
        check("Σweight ≤ 1 恒成立（⇒ 永远不会因 weight 越界被拒单）",
              worst <= 1.0 + 1e-9, f"max Σweight={worst}")
        # 负对照：Σ 必须**真的**有量，否则"全 0 也通过"这类假绿
        check("Σweight 有量（> 0.1，防全零假绿）", worst > 0.1, f"max Σweight={worst}")
        # 空仓行：weight 必须是 0（不是 NULL）—— runner 的 rebalance 分支按 `weight>0` 判目标
        null_n = con.execute(
            "SELECT count(*) FROM (" + sql + ") WHERE weight IS NULL").fetchone()[0]
        check("weight 无 NULL（空仓写 0）", null_n == 0, f"n_null={null_n}")
    finally:
        con.close()


def test_legacy_frac_sql() -> None:
    print("[B2] 策略 SQL：旧 frac 口径仍可出（历史 run 逐位复现的载体）")
    mod = _load_strategy()
    p = dict(mod.CONFIG["params"])
    p["sizing_mode"] = "frac"
    con = _bars_con()
    try:
        sql = mod._signal_sql(p)
        cols = [d[0] for d in con.execute(sql).description]
        check("旧口径列 = ts_code,time,signal,frac（无 weight/leverage）",
              cols == ["ts_code", "time", "signal", "frac"], str(cols))
        rows = con.execute(sql).fetchall()
        check("frac ∈ [0,1]", all(0.0 <= float(r[3]) <= 1.0 for r in rows))
    finally:
        con.close()
    bad = dict(mod.CONFIG["params"])
    bad["sizing_mode"] = "weight_v2"
    try:
        mod._signal_sql(bad)
        check("非法 sizing_mode ⇒ ValueError", False, "没有抛错")
    except ValueError:
        check("非法 sizing_mode ⇒ ValueError", True)


def test_pipeline_trial_strip() -> None:
    print("[C] 管线：试跑轮必须剥离 --maint-tiers（否则 1e9 本金撞档位末档 ⇒ rc=3）")
    src = PIPELINE.read_text(encoding="utf-8", errors="replace")
    check("试跑调用用 _strip_flag_pairs(crypto_extra, {\"--maint-tiers\"})",
          '_strip_flag_pairs(crypto_extra, {"--maint-tiers"})' in src)
    check("剥离结果真的喂给试跑 _run_exe（_trial_crypto_extra 出现在同一段）",
          "_trial_crypto_extra" in src and "entries_buy" in src)
    # 负对照：终跑轮不得剥离（真实档位校验必须留着）
    check("终跑轮仍用 crypto_extra（未剥离）",
          "run_extra + crypto_extra" in src)


def main() -> int:
    test_strip_flag_pairs()
    test_weight_sql()
    test_legacy_frac_sql()
    test_pipeline_trial_strip()
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
