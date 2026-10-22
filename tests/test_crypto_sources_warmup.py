# -*- coding: utf-8 -*-
r"""加密 bars 装配 · **预热前伸（warmup）**（缺陷单 DEF-20261022-04 的回归）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_crypto_sources_warmup.py

背景（缺陷单 §1）：`REQUIRES.warmup_bars` **只到策略侧**，物化起点恒为回测 `--start`
⇒ 需要 > warmup 根历史的指标在窗口**前段为 NULL**，而 NULL 常被 `coalesce` 成"不闸"
⇒ **闸门静默不生效**。本文件钉住修法（显式 `bars_warmup_bars` / `bars_start`）：

  ① 声明解析：默认 0（不前伸）；int / 日期串 / dict / 别名都认；**非法一律 BadArgs**
     （拼错键名、负数、超上限、认不出的串 —— 静默变成"没前伸"正是原缺陷的形态）；
  ② 🔴 **负对照**：不声明时**绝不**前伸（`time_min` == 回测起点、meta 无 `bars_warmup` 键）
     —— 若哪天有人把 `REQUIRES.warmup_bars` 直接接上物化（会改既有 run 的 bars_sha），这条红；
  ③ 🔴 **主判据（acceptance ③）**：声明 `bars_warmup_bars=800` 后，一个
     **365 日参考窗的闸门**（ER365 + 其 365 日滚动中位数）在 2024-02-01 **起的第一天就有值**，
     且窗口内**每一行**都有值；不声明时全为 NULL（同一份数据、同一段代码路径）；
  ④ **`age_bars` 语义不变**：前伸前后，同一根 bar 的 `age_bars` **逐位相同**（它是
     "库内上市以来根数"的绝对值，不是窗口内序号）；
  ⑤ **增量性**：共有行的价量列逐值相同（前伸只加行，不改既有行）；
  ⑥ 确定性：同参数跑两遍 `sha256` 相同（bar 序稳定）。

**不连真库**：临时 DuckLake + 合成 1d 序列（≈1000 根），把 `dblink.attach_crypto` 指过去。
"""
from __future__ import annotations

import hashlib
import math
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
from strategy.errors import BadArgs  # noqa: E402
from strategy.sources import (  # noqa: E402
    CRYPTO_WARMUP_MAX_BARS,
    crypto_bars_warmup,
    materialize_bars_crypto,
)

PASS = FAIL = 0
TMP = Path(r"E:\A-data\工作区\加密数据缺陷单_20261022\_test_warmup_out")
START_DAY = "2021-06-01"
NDAYS = 1200
WIN = ("20240201", "20240229")          # 回测窗口（一个月，短 ⇒ 前段 NULL 一眼可见）
WARM = 800

KLINE_DDL = """
CREATE TABLE IF NOT EXISTS kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, quote_volume DOUBLE, trades BIGINT,
    taker_buy_volume DOUBLE, taker_buy_quote_volume DOUBLE,
    source VARCHAR)
"""

#: ER365 + 365 日滚动中位数闸门（**独立于装配实现**的一段 SQL，跑在落盘后的 bars 上）
#: `den` 要求**窗口内 365 个日差全部存在**（`count(...) = 365`），否则 NULL —— 这样
#: "预热差一天"就不会被 sum 的 NULL 跳过悄悄算出一个偏小的分母。
GATE_SQL = r"""
WITH b AS (
  SELECT time, close,
         lag(close, 365) OVER (ORDER BY time) AS c365,
         lag(close, 1)   OVER (ORDER BY time) AS c1
  FROM read_parquet('{src}')
), s AS (
  SELECT time,
         abs(close - c365) AS num,
         count(abs(close - c1)) OVER (ORDER BY time
             ROWS BETWEEN 364 PRECEDING AND CURRENT ROW) AS n_diff,
         sum(abs(close - c1)) OVER (ORDER BY time
             ROWS BETWEEN 364 PRECEDING AND CURRENT ROW) AS den_sum
  FROM b
), e AS (
  SELECT time,
         CASE WHEN num IS NULL OR n_diff < 365 OR den_sum IS NULL OR den_sum = 0
              THEN NULL ELSE num / den_sum END AS er365
  FROM s
)
SELECT time, er365,
       median(er365) OVER (ORDER BY time
           ROWS BETWEEN 364 PRECEDING AND CURRENT ROW) AS er365_ref365
FROM e ORDER BY time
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
    """最小策略替身（只用到 config / params）。

    D5（DEF-20261022-15）：`source` = 策略**源码文件路径** —— 装配层会读它做
    「SQL 长窗需求 vs 预热前伸」的静态比对（读不到 ⇒ 视为"没声明需求"，不报错）。
    """

    def __init__(self, **cfg):
        self.source = str(cfg.pop("source", ""))
        self.config = cfg
        self.params = {}


def _make_lake(root: Path) -> tuple:
    """造临时 ducklake_crypto（只有 kline）：1200 根带趋势与噪声的 1d 序列。"""
    import pandas as pd
    import lakedb
    root.mkdir(parents=True, exist_ok=True)
    cat, dat = root / "catalog.db", root / "data"
    if cat.exists():
        cat.unlink()
    if dat.exists():
        shutil.rmtree(dat)
    t0 = pd.Timestamp(START_DAY)
    rows = []
    px = 100.0
    for i in range(NDAYS):
        # 趋势 + 周期 + 噪声（确定性，不用随机数 ⇒ 可复现）
        px *= 1.0 + 0.0008 + 0.006 * math.sin(i / 7.0) + 0.004 * math.sin(i / 3.0)
        ts = (t0 + pd.Timedelta(days=i)).strftime("%Y-%m-%d 00:00:00")
        rows.append(("WARMUSDT", "1d", ts, px, px * 1.01, px * 0.99, px,
                     1000.0 + i, 100000.0 + i, 10, 0.0, 0.0, "synthetic"))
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
    st = _Strat(period=list(WIN), crypto_symbols=["WARMUSDT"],
                crypto_columns=["age_bars"], **cfg)
    return materialize_bars_crypto(st, out, freq="1d")


def _q(path: str, sql: str):
    con = duckdb.connect()
    try:
        return con.execute(sql.replace("{src}", Path(path).as_posix())).df()
    finally:
        con.close()


def main() -> int:
    print("== 1. 声明解析（纯函数，fail-closed）==")
    ok("① 默认（None / 空串 / 0）= **不前伸**",
       crypto_bars_warmup(None) == {"bars": 0, "start": ""}
       and crypto_bars_warmup("") == {"bars": 0, "start": ""}
       and crypto_bars_warmup(0) == {"bars": 0, "start": ""},
       [crypto_bars_warmup(x) for x in (None, "", 0)])
    ok("① 根数：int / 数字串",
       crypto_bars_warmup(366)["bars"] == 366 and crypto_bars_warmup("366")["bars"] == 366,
       [crypto_bars_warmup(366), crypto_bars_warmup("366")])
    ok("① 绝对起点：8 位 / 带横线都归一成时间戳",
       crypto_bars_warmup("20240201")["start"] == "2024-02-01 00:00:00"
       and crypto_bars_warmup("2024-02-01")["start"] == "2024-02-01 00:00:00",
       [crypto_bars_warmup("20240201"), crypto_bars_warmup("2024-02-01")])
    ok("① dict 形态 + 别名键（bars_warmup_bars / bars_start）",
       crypto_bars_warmup({"bars": 10, "start": "20230105"})
       == {"bars": 10, "start": "2023-01-05 00:00:00"}
       and crypto_bars_warmup({"warmup_bars": 7})["bars"] == 7
       and crypto_bars_warmup({"bars_start": "20230105"})["start"] == "2023-01-05 00:00:00")
    expect_bad("① 未知键名 ⇒ BadArgs（不静默忽略）",
               lambda: crypto_bars_warmup({"warmup": 10}), "未知的预热前伸键")
    expect_bad("① 负数 ⇒ BadArgs", lambda: crypto_bars_warmup(-5), "0~")
    expect_bad(f"① 超过上限 {CRYPTO_WARMUP_MAX_BARS} ⇒ BadArgs（防把物化窗口撑爆）",
               lambda: crypto_bars_warmup(CRYPTO_WARMUP_MAX_BARS + 1), "0~")
    expect_bad("① 认不出的串 ⇒ BadArgs（旧行为是静默＝不前伸）",
               lambda: crypto_bars_warmup("warmup"), "认不出")

    cat, dat = _make_lake(TMP / "lake")
    real_attach = _patch_attach(cat, dat)
    try:
        # ---- 2. 负对照：不声明 ⇒ 绝不前伸 ----
        bars0, meta0 = _run(TMP / "w0")
        d0 = _q(bars0, "SELECT * FROM read_parquet('{src}') ORDER BY time")
        ok("🔴 ② 不声明 ⇒ 物化起点 == 回测起点 2024-02-01（今天的行为**就是**原缺陷）",
           str(d0["time"].min())[:10] == "2024-02-01", str(d0["time"].min())[:10])
        ok("② 不声明 ⇒ meta 里**没有** bars_warmup 键（既有 run 的产物不受影响）",
           "bars_warmup" not in meta0, sorted(meta0))
        g0 = _q(bars0, GATE_SQL)
        ok("🔴 ②/③ 负对照：不声明时 365 日参考窗闸门**整段为 NULL**（静默失效的形状）",
           int(g0["er365_ref365"].notna().sum()) == 0,
           int(g0["er365_ref365"].notna().sum()))

        # ---- 3. 主判据：声明 bars_warmup_bars=800 ----
        bars1, meta1 = _run(TMP / "w1", bars_warmup_bars=WARM)
        d1 = _q(bars1, "SELECT * FROM read_parquet('{src}') ORDER BY time")
        wm = meta1.get("bars_warmup") or {}
        ok(f"③ 声明 {WARM} 根 ⇒ 物化起点前伸（首行 {str(d1['time'].min())[:10]} < 2024-02-01）",
           str(d1["time"].min())[:10] < "2024-02-01", str(d1["time"].min())[:10])
        ok("③ meta.bars_warmup 记账齐全（请求根数/实际前伸/是否够/需预热列）",
           wm.get("requested_bars") == WARM and wm.get("pre_roll_min_bars") == WARM
           and wm.get("warmup_short") is False and "needed_bars_by_col" in wm, wm)
        g1 = _q(bars1, GATE_SQL)
        win = g1[g1["time"] >= "2024-02-01"]
        ok("🔴 ③ **主判据**：窗口内每一行都有 ER365（不再是 NULL）",
           len(win) > 0 and int(win["er365"].notna().sum()) == len(win),
           f"{int(win['er365'].notna().sum())}/{len(win)}")
        ok("🔴 ③ **主判据**：窗口内每一行都有「365 日滚动中位数」闸门值（acceptance ③ 原文）",
           len(win) > 0 and int(win["er365_ref365"].notna().sum()) == len(win),
           f"{int(win['er365_ref365'].notna().sum())}/{len(win)}")
        ok("③ 闸门真的会放行/拦截（不是恒 False/恒 True —— 否则'有值'也没意义）",
           0 < int(win["er365_ref365"].notna().sum()) and
           bool((win["er365"] >= win["er365_ref365"]).any())
           and bool((win["er365"] < win["er365_ref365"]).any()),
           win[["er365", "er365_ref365"]].head(3).to_dict("records"))

        # ---- 4. age_bars 语义不变 + 增量性 ----
        m = d0.merge(d1, on=["ts_code", "time"], suffixes=("_0", "_1"))
        ok("④ 共有行的 age_bars **逐位相同**（绝对值口径，前伸不改它）",
           len(m) > 0 and (m["age_bars_0"].astype("int64") == m["age_bars_1"].astype("int64")).all(),
           len(m))
        ok("⑤ 共有行的价量列逐值相同（前伸只加行，不改既有行）",
           len(m) > 0
           and (m["close_0"] == m["close_1"]).all()
           and (m["vol_0"] == m["vol_1"]).all()
           and (m["amount_0"] == m["amount_1"]).all(), len(m))
        ok("⑤ 前伸后行数严格增加（多出的是预热带）", len(d1) > len(d0), (len(d0), len(d1)))

        # ---- 5. bars_start（绝对起点）与 CONFIG.params 覆盖 ----
        bars2, meta2 = _run(TMP / "w2", bars_start="20230101")
        d2 = _q(bars2, "SELECT * FROM read_parquet('{src}') ORDER BY time")
        ok("③ bars_start（绝对起点）同样生效：首行 == 2023-01-01",
           str(d2["time"].min())[:10] == "2023-01-01", str(d2["time"].min())[:10])
        ok("③ meta 记下 requested_start（可复核跑的是哪个起点）",
           (meta2.get("bars_warmup") or {}).get("requested_start", "").startswith("2023-01-01"),
           (meta2.get("bars_warmup") or {}).get("requested_start"))
        st_p = _Strat(period=list(WIN), crypto_symbols=["WARMUSDT"], bars_warmup_bars=0)
        st_p.params = {"bars_warmup_bars": 400}
        b3, m3 = materialize_bars_crypto(st_p, TMP / "w3", freq="1d")
        ok("③ CONFIG.params 里的同名键也认（`--params` 可覆盖：优先级与 crypto_columns 同套）",
           (m3.get("bars_warmup") or {}).get("requested_bars") == 400,
           (m3.get("bars_warmup") or {}).get("requested_bars"))
        b4, m4 = materialize_bars_crypto(st_p, TMP / "w4", freq="1d", warm=100)
        ok("③ 调用侧 warm= 优先级最高（覆盖 CONFIG / params）",
           (m4.get("bars_warmup") or {}).get("requested_bars") == 100,
           (m4.get("bars_warmup") or {}).get("requested_bars"))

        # ---- 6. 确定性（bar 序稳定 ⇒ sha 可复现）----
        bars1b, _ = _run(TMP / "w1b", bars_warmup_bars=WARM)
        ok("⑥ 同参数两跑 sha256 相同（行序稳定，产物可复现）",
           hashlib.sha256(Path(bars1).read_bytes()).hexdigest()
           == hashlib.sha256(Path(bars1b).read_bytes()).hexdigest())

        # ---- 7. D5（DEF-20261022-15）策略 SQL 长窗 vs 预热前伸 ----
        # 实测原型：`vol_gate_short` 用 `median(...) OVER (ROWS BETWEEN 249 PRECEDING …)`
        # 需 250 根，而策略只声明 `bars_warmup_bars: 200` ⇒ 前 ~50 个交易日的闸门是短窗估计。
        print("\n== 7. D5：策略 SQL 长窗 > 预热前伸 ⇒ 产物点名（不许静默）==")
        from strategy.loader import sql_window_need_bars  # noqa: E402
        _SQL_LONG = (
            'CONFIG = {"name": "t"}\n'
            'def signals(ctx):\n'
            '    q = ("SELECT median(sd) OVER (ORDER BY time "\n'
            '         "ROWS BETWEEN 249 PRECEDING AND CURRENT ROW) AS gate FROM bars")\n'
            '    return ctx.sql_signal(q)\n')
        sp_long = TMP / "strat_longwin.py"
        sp_long.write_text(_SQL_LONG, encoding="utf-8")
        ok("⑦ 静态扫描：该策略需要 250 根（249 PRECEDING + 1）",
           sql_window_need_bars(_SQL_LONG)["need_bars"] == 250,
           sql_window_need_bars(_SQL_LONG))

        # (a) 声明 200 < 250 ⇒ 必须留痕（meta.sql_window_check 点名缺多少根）
        _b, m_short = _run(TMP / "w7a", bars_warmup_bars=200, source=str(sp_long))
        sw = m_short.get("sql_window_check") or {}
        ok("🔴 ⑦ 主判据：前伸 200 < 需要 250 ⇒ meta['sql_window_check'] 点名（缺 50 根）",
           sw.get("sql_window_need_bars") == 250 and sw.get("pre_roll_min_bars") == 200
           and sw.get("shortfall_bars") == 50, sw)
        ok("⑦ 同一条 meta 里给出可执行修法（写清最小前伸量）",
           "250" in str(sw.get("advice") or ""), sw.get("advice"))
        ok("⑦ close 的产物字段仍按老口径写（bars_warmup.warmup_short 与 D5 互不覆盖）",
           (m_short.get("bars_warmup") or {}).get("warmup_short") is False,
           (m_short.get("bars_warmup") or {}).get("warmup_short"))

        # (b) 声明够（250）⇒ **不得**出现告警（否则等于恒告警，没人会看）
        _b2, m_ok = _run(TMP / "w7b", bars_warmup_bars=250, source=str(sp_long))
        ok("⑦ 负对照：前伸 250 ≥ 需要 250 ⇒ 无 sql_window_check（不制造恒告警）",
           "sql_window_check" not in m_ok, sorted(m_ok))

        # (c) 完全没声明前伸 + 长 SQL 窗 ⇒ 仍要可见（这是原缺陷最险的形态）
        _b3, m_none = _run(TMP / "w7c", source=str(sp_long))
        ok("🔴 ⑦ 没声明任何前伸也要留痕（否则'策略要 250 根、一根没给'完全看不见）",
           (m_none.get("sql_window_check") or {}).get("shortfall_bars") == 250,
           m_none.get("sql_window_check"))
        ok("⑦ 负对照：老判据不受影响 —— 没声明 ⇒ 仍**没有** bars_warmup 键",
           "bars_warmup" not in m_none, sorted(m_none))

        # (d) 没有长窗的策略（如 crypto_manage_demo 那种 MA168 = 168 行）不该被点名
        _b4, m_ma = _run(TMP / "w7d", bars_warmup_bars=200, source=str(TMP / "nonexist.py"))
        ok("⑦ 读不到源码（inline/临时）⇒ 不报错、不点名（fail-open 到'没声明需求'）",
           "sql_window_check" not in m_ma, sorted(m_ma))
    finally:
        dblink.attach_crypto = real_attach

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
