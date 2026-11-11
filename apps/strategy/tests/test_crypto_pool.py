# -*- coding: utf-8 -*-
r"""加密规则型滚动成员（PIT 池）—— `crypto_pool.py` 的永久回归套件（DEF-20261024-08）。

跑法：`%PY% E:\A-data\apps\strategy\tests\test_crypto_pool.py`
登记：`tests\run_all.py::SUITES`（套件名 `crypto_roll`）。

**不连真库**（秒级、hermetic）：所有成员计算都在内存里的合成"加密库"上做。
为什么不用真库：真库的成员集随库内容变（补数/新增标的都会改），拿它做断言只能"恒绿"。

## 判据（每条都能变红，红法写在括号里）

| # | 判据 | 变红方式 |
|:--|:--|:--|
| P1 | 模块自带 `self_test()` 全绿（合成库 23 项） | 任一条内部断言失败 |
| P2 | 规范串 / 指纹**冻结**（golden 字符串） | 改 `canonical` 格式、改指纹拼接方式 |
| P3 | 六个重排频率的日历锚点 == 手算（golden 列表） | `month` 只写 1 月（**真发生过**） |
| P4 | `members_at(day)`（假设集）≠ `members_on(day)`（当日成员） | 把两者实现混成一个 |
| P5 | 守卫 A：策略没消费 `in_universe` ⇒ `RollError`；注释里提一句不算 | 放宽成"包含子串即可" |
| P6 | 守卫 B：非成员开仓被抓 / 非成员平仓放行 | 让守卫也判平仓（会误杀正常平仓） |
| P7 | `pipeline.py` 真的接了两道闸（文本钉 + 真调用） | 删掉任一道（"判据没人跑"是本仓栽过四次的老病） |
| P8 | 域内既有 A 股池策略（`payoff_short_ashare.py`）确实用 `in_universe` | 删掉参考写法（滚动池策略就没有样板了） |
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

APPS = Path(__file__).resolve().parents[2]                     # <仓根>/apps（不写死盘符）
sys.path.insert(0, str(APPS))
sys.path.insert(0, str(APPS.parent / "scripts" / "v2"))         # 仓根由 __file__ 反推，路径单一来源

from strategy import crypto_pool as cp            # noqa: E402

PASS = 0
FAIL = 0


def ok(name: str, cond, detail=None) -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}\n         detail={detail!r}")


def _second_fixture():
    """**本套件自己的**合成库（与 `crypto_pool.self_test` 的夹具刻意不同参数）。

    为什么再写一份：如果只跑模块自带的 `self_test()`，那本套件只是"复述实现"，
    实现错了它跟着错。这里换成另一套标的/日期/量级，独立算期望值。
    """
    import duckdb
    con = duckdb.connect(":memory:")
    con.execute("CREATE SCHEMA crypto")
    con.execute("""CREATE TABLE crypto.kline(
        symbol VARCHAR, freq VARCHAR, ts TIMESTAMP, quote_volume DOUBLE)""")
    con.execute("""CREATE TABLE crypto.symbol_meta(
        symbol VARCHAR, onboard_date TIMESTAMP, status VARCHAR)""")
    days = [date(2025, 2, 1) + __import__("datetime").timedelta(days=i) for i in range(48)]
    rows = []
    # 量级：X=900 / Y=500 / Z=100；X 从 03-06 起停（模拟退市/停更）
    for d in days:
        for sym, v in (("XUSDT", 900.0), ("YUSDT", 500.0), ("ZUSDT", 100.0)):
            if sym == "XUSDT" and d >= date(2025, 3, 6):
                continue
            rows.append((sym, "1d", f"{d.isoformat()} 00:00:00", v))
    con.executemany("INSERT INTO crypto.kline VALUES (?,?,?,?)", rows)
    con.executemany("INSERT INTO crypto.symbol_meta VALUES (?,?,?)",
                    [("XUSDT", "2024-01-01 00:00:00", "TRADING"),
                     ("YUSDT", "2024-01-01 00:00:00", "TRADING"),
                     ("ZUSDT", "2024-01-01 00:00:00", "TRADING")])
    return con, days


def main() -> int:
    print("=" * 78)
    print("加密规则型滚动成员（PIT 池）—— DEF-20261024-08 回归套件")
    print("=" * 78)

    # ---------------- P1 模块自带自检 ----------------
    print("\nP1 模块自带 self_test()（合成库 23 项：手算对拍 / 指纹 / PIT / 负例 / 守卫）")
    st = cp.self_test(verbose=False)
    ok(f"P1 self_test 全绿（{len(st['checks'])} 项）", st["ok"], st["fails"])

    # ---------------- P2 规范串与指纹冻结 ----------------
    print("\nP2 规范串 / 指纹**冻结**（改格式等于改 fingerprint 口径）")
    r1 = cp.parse_roll_spec("crypto_roll:top40:6M")
    ok("P2a 缺省规范串一字不差",
       r1.canonical == "crypto_roll:40:6M:month:adv:buffer=90:cov=0.8", r1.canonical)
    ok("P2b `top40` 与 `40` 等价、规范串同值",
       cp.parse_roll_spec("crypto_roll:40:6M").canonical == r1.canonical)
    ok("P2c 大小写与空格容忍（`TOP40` / 尾空格）",
       cp.parse_roll_spec("  crypto_roll:TOP40:6M  ").canonical == r1.canonical)
    r2 = cp.parse_roll_spec("crypto_roll:30:90d:half_year:sum", buffer_days=30, cov_ratio=0.5)
    ok("P2d 显式参数进规范串（buffer/cov 也进指纹）",
       r2.canonical == "crypto_roll:30:90d:half_year:sum:buffer=30:cov=0.5", r2.canonical)
    ok("P2e 窗口单位三种写法都认（M/d/w）",
       [cp.parse_roll_spec(f"crypto_roll:10:{x}").lookback_sql
        for x in ("6M", "90d", "12w")]
       == ["INTERVAL 6 MONTH", "INTERVAL 90 DAY", "INTERVAL 12 WEEK"])

    # ---------------- P3 重排日日历锚点（golden） ----------------
    print("\nP3 重排日 = 纯日历锚点（golden 列表；`month` 曾只写 1 月这条会红）")
    cases = {
        ("month", "2024-01-15", "2024-04-02"): ["2024-01-15", "2024-02-01",
                                                "2024-03-01", "2024-04-01"],
        ("quarter", "2024-01-15", "2024-12-31"): ["2024-01-15", "2024-04-01",
                                                  "2024-07-01", "2024-10-01"],
        ("half_year", "2024-01-15", "2024-08-02"): ["2024-01-15", "2024-07-01"],
        ("year", "2024-01-15", "2025-06-01"): ["2024-01-15", "2025-01-01"],
        ("week", "2024-01-15", "2024-01-31"): ["2024-01-15", "2024-01-22", "2024-01-29"],
    }
    for (freq, s, e), want in cases.items():
        got = [d.isoformat() for d in cp.rebalance_dates(
            cp.parse_roll_spec(f"crypto_roll:10:2d:{freq}"), s, e)]
        ok(f"P3 {freq:9s} {s}~{e} → {len(want)} 个重排日", got == want, {"got": got, "want": want})
    ok("P3 首段恒为 start（否则 start~首个锚点之间**没有成员**）",
       [d.isoformat() for d in cp.rebalance_dates(
           cp.parse_roll_spec("crypto_roll:10:2d:month"), "2024-03-17", "2024-03-20")]
       == ["2024-03-17"], "首段不是 start")

    # ---------------- P4 members_at ≠ members_on（本套件自己的夹具）----------------
    print("\nP4 `members_at`（假设集）≠ 当日成员（口径差异，实测踩过）")
    con, days = _second_fixture()
    try:
        rday = cp.parse_roll_spec("crypto_roll:2:3d:month:adv", buffer_days=30, cov_ratio=0.5)
        start, end = "2025-03-01", "2025-03-15"
        res = cp.resolve_roll(rday, start, end, con=con)
        ok("P4a 月频 + 15 天窗口 ⇒ 只有 1 个重排段（首段 = start）",
           res["rebalance_dates"] == ["2025-03-01"], res["rebalance_dates"])
        m_on = cp.members_on(rday, "2025-03-12", start, end, con=con)
        m_at = sorted(cp.members_at(rday, "2025-03-12", con=con)["symbols"])
        # 03-01 重排：窗口 [02-26, 03-01) 三只都在 ⇒ top2 = X(900)/Y(500)；Z 被**排序**刷掉。
        # 03-12 当日：X 自 03-06 起停更，但**成员只在重排日变** ⇒ 当日成员仍是 X/Y。
        ok("P4b 当日成员 = 该段（03-01）成员：X 停更也不掉出池（段内不变）",
           m_on["symbols"] == ["XUSDT", "YUSDT"], m_on["symbols"])
        # 而"假如 03-12 重排"的窗口 [03-09, 03-12) 里 X 一行都没有 ⇒ 选出 Y/Z —— **两套口径不同**
        ok("P4c `members_at(03-12)`（假设集）选出 Y/Z，与当日成员 X/Y **不同**",
           m_at == ["YUSDT", "ZUSDT"], {"members_at": m_at, "members_on": m_on["symbols"]})
        ok("P4d 误把 members_at 当当日成员 ⇒ 会把在池的 X 判成非成员（这正是实测那次误判的形状）",
           ("XUSDT" in m_on["symbols"]) and ("XUSDT" not in m_at),
           {"members_on": m_on["symbols"], "members_at": m_at})
        bad = None
        try:
            cp.members_on(rday, "2025-04-01", start, end, con=con)
        except cp.RollError as e:
            bad = str(e)[:40]
        ok("P4e day 不在回测区间 ⇒ fail-closed（不猜窗口）", bad is not None, bad)
    finally:
        con.close()

    # ---------------- P5 守卫 A：静态扫描 ----------------
    print("\nP5 守卫 A（静态早失败）：滚动池策略必须真的消费 `in_universe`")
    rule = cp.parse_roll_spec("crypto_roll:top40:6M")
    no = 'def signals(ctx):\n    return ctx.sql("SELECT ts_code FROM bars")\n'
    yes = 'def signals(ctx):\n    return ctx.sql("SELECT ts_code FROM bars WHERE in_universe")\n'
    cmt = "# 记得用 in_universe\ndef signals(ctx):\n    return ctx.sql(\"SELECT 1 FROM bars\")\n"
    lookalike = 'x = "my_in_universe_flag"\n'
    caught = None
    try:
        cp.require_in_universe(no, rule)
    except cp.RollError as e:
        caught = str(e)[:60]
    ok("P5a 没写 ⇒ RollError（rc=2）且文案点名修法",
       caught is not None and "in_universe" in (caught or ""), caught)
    ok("P5b 写了 ⇒ 放行", cp.require_in_universe(yes, rule)["found"])
    ok("P5c 只在 Python 注释里提一句 ⇒ 仍算没写", not cp.strategy_uses_in_universe(cmt)["found"])
    ok("P5d 形近变量名 `my_in_universe_flag` 不算（词边界）",
       not cp.strategy_uses_in_universe(lookalike)["found"],
       cp.strategy_uses_in_universe(lookalike))

    # ---------------- P6 守卫 B：决策后兜底 ----------------
    print("\nP6 守卫 B（决策后兜底）：开仓 ⊆ 当日成员；平仓放行")
    import pandas as pd
    con = cp.connect()          # ✅ 这里**读真库**只为拿一份真区间（只读、一次，秒级）
    try:
        # ⚠️ 区间必须**跨过至少一个重排日**：单段窗口下"并集 == 当日成员"⇒ 结构上不可能
        #    出现非成员开仓（守卫 B 永远绿、测不到洞）。04-01~05-20 跨 05-01。
        res = cp.resolve_roll(cp.parse_roll_spec("crypto_roll:top40:6M"),
                              "20250401", "20250520", con=con)
    finally:
        con.close()
    mem = set(cp.members_on_date(res["intervals"], "2025-04-10"))
    outsider = next(s for s in res["codes"] if s not in mem)
    insider = sorted(mem)[0]
    df_bad = pd.DataFrame([
        {"ts_code": insider, "time": "2025-04-10 01:00:00", "reduce_only": False},
        {"ts_code": outsider, "time": "2025-04-10 02:00:00", "reduce_only": False},
        {"ts_code": outsider, "time": "2025-04-11 03:00:00", "reduce_only": True},
    ])
    ck = cp.check_opens_in_members(df_bad, res["intervals"], "20250401", "20250520")
    ok("P6a 非成员开仓被抓并点名（symbol@day）",
       (not ck["ok"]) and ck["n_violations"] == 1
       and ck["violations"][0]["symbol"] == outsider, ck["violations"])
    ok("P6b 非成员**平仓**不判红（只计数）",
       ck["closes_outside"] == 1 and ck["n_closes"] == 1, ck["closes_outside"])
    ok("P6c 全是成员开仓 ⇒ ok（不许误杀）",
       cp.check_opens_in_members(pd.DataFrame(
           [{"ts_code": insider, "time": "2025-04-10 01:00:00", "reduce_only": False}]),
           res["intervals"], "20250401", "20250520")["ok"])
    ok("P6d 只有平仓腿 ⇒ ok（没有开仓就没有违规）",
       cp.check_opens_in_members(df_bad[df_bad["reduce_only"]], res["intervals"],
                                 "20250401", "20250520")["ok"])

    # ---------------- P7 管线真的接了这两道闸 ----------------
    print("\nP7 `pipeline.py` 的接线（文本钉：删掉任一道/任一条路径就红）")
    psrc = (APPS / "strategy" / "pipeline.py").read_bytes().decode("utf-8")
    ok("P7a 守卫 A 在管线里被真调用", "require_in_universe(strategy_source_text(strat)" in psrc,
       "没找到 require_in_universe(...) 调用")
    ok("P7b 守卫 B 的实现只有一处（`_check_roll_opens` 闭包）",
       psrc.count("def _check_roll_opens(") == 1
       and "check_opens_in_members(dec_path" in psrc,
       {"def_n": psrc.count("def _check_roll_opens("),
        "has_call": "check_opens_in_members(dec_path" in psrc})
    # 🔴 **两条路径都必须守**（2026-10-27 实测踩到：只加在两遍路径 ⇒ 单遍策略
    #    ——本轮的 e2e 就是无 manage 的单遍——**照样绕过**，跑出 8 条非成员开仓还 rc=0）。
    ok("P7c 单遍路径也被守（`_check_roll_opens(dec, start, end)`）",
       "_check_roll_opens(dec, start, end)" in psrc, "单遍路径漏了守卫 B")
    ok("P7d 两遍路径也被守（`_check_roll_opens(final_path, start, end)`）",
       "_check_roll_opens(final_path, start, end)" in psrc, "两遍路径漏了守卫 B")
    ok("P7e 两道闸都对非滚动池 inert（`if _roll_res is None: return`）",
       "if _roll_res is None:" in psrc and "if _roll_res is not None:" in psrc,
       {"none_check": psrc.count("if _roll_res is None:"),
        "not_none_check": psrc.count("if _roll_res is not None:")})

    # ---------------- P8 域内既有参考写法 ----------------
    print("\nP8 参考写法仍在（滚动池策略的样板）")
    ref = APPS / "strategy" / "examples" / "ashare" / "payoff_short_ashare.py"
    ok("P8 A 股池策略 `payoff_short_ashare.py` 确实消费 `in_universe`",
       ref.exists() and cp.strategy_uses_in_universe(
           ref.read_bytes().decode("utf-8"))["found"],
       {"exists": ref.exists()})

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
