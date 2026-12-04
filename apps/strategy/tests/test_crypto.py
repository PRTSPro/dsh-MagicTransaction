# -*- coding: utf-8 -*-
r"""加密域策略层测试（2026-10-02）：源判定 / universe 语法 / 装配口径 / 市场路由 / 守卫。

跑法：%PY% E:\A-data\apps\strategy\tests\test_crypto.py
依赖 ducklake_crypto 的用例在库缺席时**判 FAIL（rc=1）**，不静默 SKIP
（2026-10-21 D2，同 test_crypto_xcheck 口径；确无该环境须显式 `ADATA_XCHECK_SKIP=1` 才降级）。

🔴 本套件里最要紧的两条（都是"静默错"的典型）：
  1. **市场路由**：加密 bars 必须走 `--market crypto`。参考实现曾把全 A 股篮子路由到
     CryptoEngine —— 结果不报错、只是**数字全错**。这里断言引擎侧真收到了 crypto 语义
     （perf.annual_days=365 + crypto 摘要存在），而不是只看"跑通了"。
  2. **恒等双视图**：加密无复权，`raw_*` 必须**逐位等于**信号价、`adj_factor` 恒 1.0。
     若哪天有人给加密接上"复权因子"（哪怕填 1.0 以外的常数），这条会红。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# 🔴 stdout/stderr 强制 UTF-8（2026-10-16）：本套件的判据描述里有 🔴 等非 GBK 字符，
# 而**单独**跑（不经 run_all.py 的 PYTHONIOENCODING=utf-8）时 Windows 管道默认 GBK
# ⇒ `UnicodeEncodeError` 直接崩在打印上（测试真绿却 rc=1）。与 run_all.py 同款处理。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

from strategy.errors import BadArgs  # noqa: E402
from strategy.sources import (  # noqa: E402
    CRYPTO_FREQS,
    crypto_freq,
    is_crypto_spec,
    materialize_bars_crypto,
)
from strategy.universe import crypto_symbols_of, validate_universe  # noqa: E402

PASS = FAIL = 0
CRYPTO_CATALOG = Path(r"E:\A-data\ducklake_crypto_v2\catalog.db")
TMP = Path(r"E:\A-data\工作区\加密支持_20261002\_test_crypto_out")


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
    ok(desc, False, "没有抛错")


def _depfail(msg: str) -> int:
    """依赖缺失 = 判据**未执行**（2026-10-21 D2：同 test_ashare_xcheck / test_crypto_xcheck 口径）。

    修复前：§6 前的 `SKIP` 分支只打印一行 + `return 1 if FAIL else 0` ⇒ 语法段全绿时
    **rc=0**，而反手双腿 / 派生列 / 真装配 / 市场路由四组用例**整段消失**，`run_all` 与
    门禁都显示"通过"。现口径：默认 **rc=1**；确无该环境的机器须显式置
    `ADATA_XCHECK_SKIP=1` 才降级为 SKIP(rc=0)。
    """
    if os.environ.get("ADATA_XCHECK_SKIP") == "1":
        print(f"SKIP（ADATA_XCHECK_SKIP=1 显式降级）：{msg}")
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=1")
        return 0
    print(f"FAIL：{msg}")
    print("  这是**判据未执行**，不是通过 —— 修依赖，或显式置 ADATA_XCHECK_SKIP=1")
    print(f"\n结果：PASS={PASS} FAIL={FAIL + 1} SKIP=0")
    return 1


class _Strat:
    """最小策略替身（只用到 config）。"""

    def __init__(self, **cfg):
        self.config = cfg


def _weight_protocol() -> None:
    r"""**契约 v7 的 `weight` 列必须被加密引擎消费**（缺陷单 DEF-20261022-02 ③ /
    DEF-20261022-03 ③）。

    这是一条**端到端**判据（真调 `strategy.exe --market crypto`），两段牙：

    ① **K 只等权**：5 只各 `weight=0.2`、本金 10 万、价 100 ⇒ 每只名义额 ≈ 20,000
       （`frac` 口径下会因"逐笔按剩余现金"几何递减 —— 首只 20%、第二只只剩 16%…
       这正是缺陷单 §1 记的现象）；
    ② **小数能力**：BTC 级价位（60,000）下 `weight=0.1`（≈1 万美元）必须**成交**，
       且数量是**小数**（0.166667），不是被整手/整数取整成 0 或 1 手。

    ⚠️ 修前 `engine_crypto.rs` 没有 weight 分支 ⇒ 这一列被**静默忽略**（不报错、不留痕），
    引擎退回 `size_fraction`（每笔相同）—— 两个断言都会红。
    """
    import json as _json
    import subprocess

    import pandas as pd

    from strategy.managed import write_decisions
    from strategy.pipeline import STRATEGY_EXE

    if not Path(STRATEGY_EXE).exists():
        ok("引擎可执行存在（§5a 的前提）", False,
           f"缺失 {STRATEGY_EXE} —— 先 `python scripts\\md_tools\\build.py build --release`")
        return

    def _run(bars_rows, dec_rows, capital=100000.0):
        out = TMP / "weight_proto"
        out.mkdir(parents=True, exist_ok=True)
        bars = out / f"bars_{len(bars_rows)}_{capital}.parquet"
        dec = out / f"dec_{len(bars_rows)}_{capital}.parquet"
        pd.DataFrame(bars_rows, columns=["ts_code", "time", "open", "high", "low", "close",
                                         "vol", "amount"]).to_parquet(bars, index=False)
        d = pd.DataFrame(dec_rows, columns=["ts_code", "time", "action", "weight"])
        d["note"] = ""      # write_decisions 的必需列（决策契约 §4）
        write_decisions(d, bars, dec)          # 顺带验 write_decisions 的 weight 条件落盘
        # ⚠️ 费用/滑点归零：本例断言的是**尺寸口径**（wire 上的 weight 语义），
        # 而 5×20% 已经吃满 100% 权益 —— 留着 5bp taker + 5bp 滑点会让第 5 笔
        # "保证金不足"被拒（实测 4 笔 / 合计 99.97%，那是**现金约束**，不是 weight 失效）。
        r = subprocess.run(
            [STRATEGY_EXE, "backtest", "--bars", str(bars), "--decisions", str(dec),
             "--fill-mode", "next_open", "--market", "crypto", "--capital", str(capital),
             "--taker-rate", "0", "--maker-rate", "0", "--slippage", "0", "--json"],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        env = _json.loads(r.stdout) if r.stdout.strip() else {}
        return env.get("data") or {}

    # ① K=5 等权（2 根 bar/只：决策在 t0、成交在 t1 的 open）
    syms = ["AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT", "EEEUSDT"]
    bars_rows, dec_rows = [], []
    for s in syms:
        for m in (0, 1):
            bars_rows.append({"ts_code": s, "time": f"2026-10-01 00:0{m}:00", "open": 100.0,
                              "high": 100.0, "low": 100.0, "close": 100.0,
                              "vol": 0.0, "amount": 0.0})
        dec_rows.append({"ts_code": s, "time": "2026-10-01 00:00:00", "action": "buy",
                         "weight": 0.2})
    d1 = _run(bars_rows, dec_rows)
    tr1 = d1.get("trades") or []
    ok("🔴 5 只各 weight=0.2 ⇒ 5 笔都成交", len(tr1) == 5,
       [(t.get("symbol"), t.get("size")) for t in tr1])
    notional = [float(t["size"]) * float(t["price"]) for t in tr1]
    ok("🔴 每只名义额 ≈ 权益×20% = 20,000（不是逐笔几何递减）",
       bool(notional) and all(abs(x - 20_000.0) < 1.0 for x in notional),
       [round(x, 2) for x in notional])
    ok("5 只合计名义额 ≈ 100% 权益", abs(sum(notional) - 100_000.0) < 2.0, round(sum(notional), 2))
    ok("weight 决策文件带 weight 列（write_decisions 条件落盘）",
       "weight" in _cols_of(TMP / "weight_proto" / f"dec_{len(bars_rows)}_{100000.0}.parquet"),
       _cols_of(TMP / "weight_proto" / f"dec_{len(bars_rows)}_{100000.0}.parquet"))

    # ② BTC 级价位 + weight=0.1 ⇒ 必须以**小数数量**成交（≈1 万美元）
    bars2, dec2 = [], []
    for m in (0, 1):
        bars2.append({"ts_code": "BTCUSDT", "time": f"2026-10-01 00:0{m}:00",
                      "open": 60000.0, "high": 60000.0, "low": 60000.0, "close": 60000.0,
                      "vol": 0.0, "amount": 0.0})
    dec2.append({"ts_code": "BTCUSDT", "time": "2026-10-01 00:00:00", "action": "buy",
                 "weight": 0.1})
    d2 = _run(bars2, dec2)
    tr2 = d2.get("trades") or []
    ok("🔴 BTC 级价位 weight=0.1 ⇒ 成交（不是被取整成 0/1 手）", len(tr2) == 1,
       [(t.get("symbol"), t.get("size")) for t in tr2])
    if tr2:
        sz = float(tr2[0]["size"])
        nt = sz * float(tr2[0]["price"])
        ok("🔴 数量是**小数**（0 < size < 1 ⇒ 未被整手/整数取整）", 0.0 < sz < 1.0, sz)
        ok("名义额 ≈ 权益×10% = 10,000", abs(nt - 10_000.0) < 20.0, round(nt, 2))


def _cols_of(p: Path) -> list:
    import duckdb
    con = duckdb.connect()
    try:
        return [r[0] for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{Path(p).as_posix()}')").fetchall()]
    finally:
        con.close()


def _flip_two_legs() -> None:
    """信号 [1,1,-1,-1]（含一次 1→-1 反手）⇒ SQL 路径必须同时给出：

    ① ('sell','sig:close',step=0,reduce_only=True)  —— 平旧
    ② ('sell','sig:open', step=1,reduce_only=False) —— 开新

    修前（runner ② 带 WHERE NOT (反转)）只出 ①（sig:open 全文件仅 1 条 = 首根的开多），
    本用例会红 —— 这就是「反手丢开仓腿」的牙。
    """
    import duckdb
    import pandas as pd
    from strategy import run_to_parquet

    out_dir = TMP / 'flip'
    out_dir.mkdir(parents=True, exist_ok=True)
    bars = out_dir / 'bars.parquet'
    dec = out_dir / 'decisions.parquet'
    t0 = pd.Timestamp('2026-01-01 00:00:00')
    pd.DataFrame({
        'ts_code': ['BTCUSDT'] * 4,
        'time': [t0 + pd.Timedelta(minutes=i) for i in range(4)],
        'open': [100.0, 101.0, 102.0, 103.0],
        'high': [101.0, 102.0, 103.0, 104.0],
        'low': [99.0, 100.0, 101.0, 102.0],
        'close': [101.0, 102.0, 103.0, 104.0],
        'vol': [1.0, 1.0, 1.0, 1.0],
        'amount': [100.0, 100.0, 100.0, 100.0],
    }).to_parquet(bars, index=False)

    class _S:
        config = {'freq': '1min'}
        requires = {'fields': []}

        @staticmethod
        def signals(ctx):
            return ctx.sql_signal(
                'SELECT ts_code, time, signal FROM (VALUES '
                "('BTCUSDT', TIMESTAMP '2026-01-01 00:00:00', 1), "
                "('BTCUSDT', TIMESTAMP '2026-01-01 00:01:00', 1), "
                "('BTCUSDT', TIMESTAMP '2026-01-01 00:02:00', -1), "
                "('BTCUSDT', TIMESTAMP '2026-01-01 00:03:00', -1)"
                ') t(ts_code, time, signal)')

    run_to_parquet(_S(), str(bars), str(dec), allow_short=True)
    con = duckdb.connect()
    try:
        rows = con.execute(
            "SELECT action, note, step, reduce_only FROM read_parquet('%s') "
            "WHERE action <> 'hold'" % dec.as_posix()).fetchall()
    finally:
        con.close()
    opens = [r for r in rows if r[1] == 'sig:open']
    closes = [r for r in rows if r[1] == 'sig:close']
    ok('反手点同时有平旧与开新两条（不是只平不开）', len(opens) == 2 and len(closes) == 1,
       'sig:open=%d sig:close=%d rows=%s' % (len(opens), len(closes), rows))
    ok('平旧腿 = step 0 + reduce_only=True',
       [r for r in closes if r[2] == 0 and r[3] is True] != [], closes)
    ok('开新腿 = step 1 + reduce_only=False',
       [r for r in opens if r[2] == 1 and r[3] is False] != [], opens)
    ok('产物行序 = 先平后开（同刻两条 sell 的 step 升序）',
       [r[1] for r in rows] == ['sig:open', 'sig:close', 'sig:open'], [r[1] for r in rows])


def _derived_cols() -> None:
    r"""加密源派生列（`funding_3d`/`funding_last`/`funding_n`/`age_bars`/`qv_pct`）。

    **这条判据要能变红**（缺陷单 CRYPTO-SRC-FUNDING-01 §5），四条牙：
      ① **前视（数据层）**：扰动**未来**的 funding 行 → 早于扰动点的列值必须**逐位不变**；
         并带**负对照**（扰动点之后必须**有变**，否则说明扰动根本没生效 —— 那种"恒绿"的
         测试等于没测）；
      ② **对拍**：与一份**独立写法**的手写 SQL 比（日聚合 + range join 为参考；
         实现是 asof + 窗口 row_number）——`funding_n`/`funding_last`/`age_bars` **逐位相等**，
         `funding_3d` 相差 ≤1e-15（**浮点求和顺序不同 ⇒ 严格逐位不可得**：实测两式差
         ≤1.8e-18，见对拍记录；选品只取决于**序**，不取决于 ulp）；
      ③ **前视（信号层）**：拿**真策略**（`crypto_funding_short`）跑两遍决策序列，
         早于扰动点的决策必须逐位不变；
      ④ **关开关**：不开 `crypto_columns` 时列契约与旧版完全一致，且产物 **sha256 与冻结
         基线相等**（既有 run 逐位不变）。
    """
    import duckdb
    import pandas as pd

    from strategy.sources import (CRYPTO_OPT_COLS, _crypto_cols_sql,  # noqa: PLC0415
                                  crypto_opt_cols, materialize_bars_crypto)

    # ---- 5c.1 声明解析（不连库；fail-closed 不许静默忽略拼错）----
    ok("解析：None/空 = 不开", crypto_opt_cols(None) == [] and crypto_opt_cols("") == [])
    ok("解析：字符串/列表/去重/大小写",
       crypto_opt_cols(" Funding_3D , qv_pct ") == ["funding_3d", "qv_pct"]
       and crypto_opt_cols(["funding_5d", "age_bars", "funding_5d"]) == ["funding_5d", "age_bars"],
       crypto_opt_cols(["funding_5d", "age_bars", "funding_5d"]))
    expect_bad("未知列名 → 报错（不静默忽略）",
               lambda: crypto_opt_cols(["funding_3d", "funding_typo"]), "未知的加密派生列")
    expect_bad("funding_0d → 报错", lambda: crypto_opt_cols("funding_0d"), "1~")
    expect_bad("funding_999d → 报错", lambda: crypto_opt_cols("funding_99d"), "1~")
    expect_bad("funding_n 缺窗口声明 → 报错（不给隐式默认）",
               lambda: crypto_opt_cols(["funding_n"]), "同时声明")
    # 钉死名单本身（不是只钉长度）：改名/删项/悄悄加项都必须在这里显形。
    # 2026-11-25 追加 `n_trades` / `taker_buy_ratio`（成交结构族，R4.2 策略要用）；
    # 2026-11-28 追加 `top_lsr_last` / `qv20`（R7「费率大户共振」策略化：大户多空比 + 绝对流动性）；
    # 加项时**必须**同改本行 + 下游 `test_decision_cols` 之类契约测试，不许静默扩充。
    ok("固定列名清单与预期逐项一致（防「改了名字测试还绿」）",
       tuple(CRYPTO_OPT_COLS) == ("funding_last", "funding_n", "age_bars", "qv_pct",
                                  "n_trades", "taker_buy_ratio", "top_lsr_last", "qv20",
                                  "lsr_last", "oi_last"),
       CRYPTO_OPT_COLS)

    # ---- 5c.2 开列装配（真库）----
    SYMS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "ADAUSDT", "DOGEUSDT",
            "LINKUSDT", "BNBUSDT", "LTCUSDT", "AVAXUSDT", "SUIUSDT", "1000PEPEUSDT"]
    COLS = ["funding_3d", "funding_last", "funding_n", "age_bars", "qv_pct"]
    P0, P1 = "20250101", "20261015"
    T0, T1 = "2025-01-01 00:00:00", "2026-10-15 23:59:59"
    OUT = TMP / "dcols"
    st = _Strat(period=[P0, P1], universe=["crypto:" + ",".join(SYMS)], crypto_columns=COLS)
    bars, meta = materialize_bars_crypto(st, OUT, freq="1d")
    df = pd.read_parquet(bars)
    ok("派生列全部到位 + meta 记账", meta.get("extra_cols") == COLS and all(
        c in df.columns for c in COLS), (meta.get("extra_cols"), list(df.columns)[-6:]))
    ok("原 15 列契约未被破坏（派生列是**追加**，不是替换）",
       list(df.columns)[:15] == ["ts_code", "time", "d8", "open", "high", "low", "close",
                                 "raw_open", "raw_high", "raw_low", "raw_close", "close_raw",
                                 "adj_factor", "vol", "amount"], list(df.columns)[:16])

    con = duckdb.connect(":memory:")
    try:
        from strategy import dblink
        dblink.attach_crypto(con)
        sym_lit = ",".join("'" + s + "'" for s in SYMS)

        # ---- 5c.3 对拍（独立写法：日聚合 + 全量 range join）----
        ref = con.execute(f"""
        WITH k AS (SELECT symbol, ts, ts + INTERVAL '1 day' AS cut,
                          ts + INTERVAL '1 day' - INTERVAL '3 days' AS cut_lo
                   FROM crypto.kline WHERE freq='1d' AND symbol IN ({sym_lit})
                     AND ts BETWEEN TIMESTAMP '{T0}' AND TIMESTAMP '{T1}'),
        f AS (SELECT symbol, funding_time, funding_rate FROM crypto.funding
              WHERE symbol IN ({sym_lit})),
        fr AS (SELECT symbol, CAST(funding_time AS DATE) d, sum(funding_rate) r_day,
                      count(*) n_day, arg_max(funding_rate, funding_time) rate_last
               FROM crypto.funding WHERE symbol IN ({sym_lit}) GROUP BY 1,2),
        win AS (   -- 窗口内逐笔（range join），只求和窗口里的那几笔
          SELECT k.symbol, k.ts, sum(f.funding_rate) s, count(*) n
          FROM k JOIN f ON f.symbol=k.symbol
            AND f.funding_time >= k.cut_lo AND f.funding_time < k.cut
          GROUP BY 1,2),
        fl AS (    -- funding_last：先取"窗口内最后一笔的时刻"，再按时刻回查费率
          SELECT k.symbol, k.ts, max(f.funding_time) t_last
          FROM k JOIN f ON f.symbol=k.symbol AND f.funding_time < k.cut
          GROUP BY 1,2),
        fmin AS (SELECT symbol, min(funding_time) t_first FROM crypto.funding
                 WHERE symbol IN ({sym_lit}) GROUP BY 1),
        base AS (SELECT symbol, count(*) n_before FROM crypto.kline
                 WHERE freq='1d' AND symbol IN ({sym_lit}) AND ts < TIMESTAMP '{T0}'
                 GROUP BY 1),
        q AS (SELECT symbol, ts, avg(quote_volume) OVER (
                       PARTITION BY symbol ORDER BY ts
                       ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS qv20
              FROM crypto.kline WHERE freq='1d' AND symbol IN ({sym_lit})
                AND ts >= TIMESTAMP '{T0}' - INTERVAL '19 days' AND ts <= TIMESTAMP '{T1}'),
        qr AS (SELECT a.symbol, a.ts, a.qv20,
                      (SELECT count(*) FROM q b WHERE b.ts=a.ts AND b.qv20 IS NOT NULL
                         AND b.qv20 <= a.qv20) AS rk,
                      (SELECT count(*) FROM q b WHERE b.ts=a.ts AND b.qv20 IS NOT NULL) AS nk
               FROM q a)
        SELECT k.symbol AS ts_code, k.ts AS time,
               CASE WHEN k.cut_lo < fmin.t_first OR fmin.t_first IS NULL THEN NULL
                    ELSE coalesce(win.s, 0.0) END AS funding_3d_ref,
               CASE WHEN k.cut_lo < fmin.t_first OR fmin.t_first IS NULL THEN NULL
                    ELSE coalesce(win.n, 0) END AS funding_n_ref,
               f2.funding_rate AS funding_last_ref,
               coalesce(base.n_before, 0) + row_number() OVER (
                   PARTITION BY k.symbol ORDER BY k.ts) AS age_ref,
               CASE WHEN qr.qv20 IS NULL THEN NULL ELSE qr.rk::DOUBLE / qr.nk END AS qv_pct_ref
        FROM k
        LEFT JOIN win  ON win.symbol=k.symbol AND win.ts=k.ts
        LEFT JOIN fl   ON fl.symbol=k.symbol  AND fl.ts=k.ts
        LEFT JOIN f f2 ON f2.symbol=fl.symbol AND f2.funding_time=fl.t_last
        LEFT JOIN fmin ON fmin.symbol=k.symbol
        LEFT JOIN base ON base.symbol=k.symbol
        LEFT JOIN qr   ON qr.symbol=k.symbol  AND qr.ts=k.ts
        ORDER BY 1, 2""").df()
        m = df.merge(ref, on=["ts_code", "time"], how="outer", indicator=True)
        ok("对拍键集双向 0 缺", set(m["_merge"]) == {"both"},
           m["_merge"].value_counts().to_dict())
        for a, b, tag in (("funding_n", "funding_n_ref", "计数"),
                          ("funding_last", "funding_last_ref", "拷贝值"),
                          ("age_bars", "age_ref", "计数"),
                          ("qv_pct", "qv_pct_ref", "分位")):
            na = m[a].astype("float64") - m[b].astype("float64")
            nulldiff = int((m[a].isna() != m[b].isna()).sum())
            ok(f"对拍：{tag} {a} **逐位相等**（NULL 位置也一致）",
               nulldiff == 0 and int((na.abs() > 0).sum()) == 0,
               f"NULL 不一致 {nulldiff} / 非零差 {int((na.abs() > 0).sum())}")
        d3 = (m["funding_3d"].astype("float64") - m["funding_3d_ref"].astype("float64")).abs()
        ok("对拍：funding_3d ≤1e-15（浮点求和顺序不同，严格逐位不可得；实测见对拍记录）",
           int((m["funding_3d"].isna() != m["funding_3d_ref"].isna()).sum()) == 0
           and float(d3.max()) <= 1e-15, f"最大差 {float(d3.max()):.3e}")
        n_notnull = int(m["funding_3d"].notna().sum())
        ok("funding_3d 有覆盖（全 NULL = 口径/数据坏了；覆盖率守门见 5c.5b）",
           n_notnull > 0, f"{n_notnull}/{len(m)}")
        # 8h 周期的完整 3 日窗口 = 9 笔（这条抓"窗口边界错一天"）
        med_n = float(m["funding_n"].dropna().median())
        ok("funding_n 中位数 = 9（8h × 3 日）", med_n == 9.0, med_n)

        # ---- 5c.4 前视判据（数据层）+ 负对照 ----
        CUT = "2026-06-01 00:00:00"
        PERTURB = 1.234   # 大而不可能自然出现的扰动
        fp = TMP / "dcols_fund.parquet"
        fpp = TMP / "dcols_fund_pert.parquet"
        con.execute(f"""COPY (SELECT symbol, funding_time, funding_rate, mark_price
            FROM crypto.funding WHERE symbol IN ({sym_lit}) ORDER BY symbol, funding_time)
            TO '{fp.as_posix()}' (FORMAT PARQUET)""")
        con.execute(f"""
            COPY (SELECT symbol, funding_time,
                         CASE WHEN funding_time >= TIMESTAMP '{CUT}' AND
                                   (row_number() OVER (PARTITION BY symbol ORDER BY funding_time)) % 2 = 0
                              THEN funding_rate + {PERTURB} ELSE funding_rate END AS funding_rate,
                         mark_price
                  FROM read_parquet('{fp.as_posix()}') ORDER BY symbol, funding_time)
            TO '{fpp.as_posix()}' (FORMAT PARQUET)""")
        out_a = OUT / "bars_pert_a.parquet"
        out_b = OUT / "bars_pert_b.parquet"
        kw = dict(freq="1d", sym_lit=sym_lit, t0=T0, t1=T1,
                  tail_guard="", cols=COLS)
        con.execute(_crypto_cols_sql(out=str(out_a).replace("\\", "/"),
                                     funding_src="crypto.funding", **kw))
        con.execute(_crypto_cols_sql(out=str(out_b).replace("\\", "/"),
                                     funding_src=f"read_parquet('{fpp.as_posix()}')", **kw))
        da = pd.read_parquet(out_a)
        db_ = pd.read_parquet(out_b)
        pa = da[da["time"] < pd.Timestamp(CUT)].reset_index(drop=True)
        pb = db_[db_["time"] < pd.Timestamp(CUT)].reset_index(drop=True)
        ok("🔴 前视（数据层）：扰动未来 funding → 扰动点之前的**键集/NULL 位置**不变",
           pa[["ts_code", "time"]].equals(pb[["ts_code", "time"]])
           and all(pa[c].isna().equals(pb[c].isna()) for c in COLS), "键或 NULL 位置变了")
        # 非求和列（计数/拷贝/分位）必须**逐位相等**；求和的 funding_3d 允许 ulp 级抖动：
        # 两跑的 funding 表**不同**（下游多了被扰动的行）⇒ 聚合输入顺序不同 ⇒ 浮点求和
        # 非结合。实测 6192 行里 5 行差 ≤2.2e-19（相对 5e-16），而 funding_n 逐位相等
        # ⇒ 窗口内的**结算集合完全相同**，差的只是加法顺序。真前视会带来 ≥1e-2 的差（扰动
        # 量 1.234），本判据照样能红。
        exact = [c for c in COLS if c != "funding_3d"]
        ok("🔴 前视（数据层）：计数/拷贝/分位列**逐位不变**",
           all(pa[c].equals(pb[c]) for c in exact), "非求和列出现差异 = 前视")
        dsum = (pa["funding_3d"].astype("float64") - pb["funding_3d"].astype("float64")).abs()
        ok("🔴 前视（数据层）：求和的 funding_3d 差 ≤1e-15（ulp 抖动量级，实测 ≤2.2e-19）",
           float(dsum.max()) <= 1e-15, f"最大差 {float(dsum.max()):.3e}")
        qa = da[da["time"] >= pd.Timestamp(CUT)].reset_index(drop=True)
        qb = db_[db_["time"] >= pd.Timestamp(CUT)].reset_index(drop=True)
        n_changed = int((qa["funding_3d"].fillna(-1e30) != qb["funding_3d"].fillna(-1e30)).sum())
        ok("负对照：扰动点**之后**必须有变（否则扰动没生效，上面的绿是假的）",
           n_changed > 0, n_changed)

        # ---- 5c.5 前视判据（信号层：跑真策略的决策序列）----
        from strategy import run_to_parquet  # noqa: PLC0415
        from strategy.loader import load as _load  # noqa: PLC0415
        # ⚠️ 2026-10-20 归档到 `_retired/`；2026-10-22 曾短暂恢复现役，**同日再次归档**
        # （老板令「不要留」—— 按当前 CONFIG 全池口径实测 −95.74%，不合格）。
        # **本用例仍用它**：前视判据要的策略必须对"扰动未来 funding"敏感 —— 试过
        # `crypto_b2_reversal`，负对照失效（扰动后决策无变化，1644 vs 1644），说明它不适合
        # 当这条判据的样本。短窗口用法与归档期完全一致（只改路径，不改判据）。
        strat_real = _load(
            r"E:\A-data\apps\strategy\examples\crypto\_retired\crypto_funding_short.py")
        dec_a = TMP / "dec_pert_a.parquet"
        dec_b = TMP / "dec_pert_b.parquet"
        run_to_parquet(strat_real, str(out_a), str(dec_a), allow_short=True)
        run_to_parquet(strat_real, str(out_b), str(dec_b), allow_short=True)
        ra = pd.read_parquet(dec_a)
        rb = pd.read_parquet(dec_b)
        ra = ra[ra["time"] < pd.Timestamp(CUT)].sort_values(
            ["time", "action", "ts_code"]).reset_index(drop=True)
        rb = rb[rb["time"] < pd.Timestamp(CUT)].sort_values(
            ["time", "action", "ts_code"]).reset_index(drop=True)
        ok("🔴 前视（信号层）：扰动未来 funding → 策略**决策序列逐位不变**",
           ra.equals(rb), f"{len(ra)} vs {len(rb)} 行")
        qa2 = pd.read_parquet(dec_a)
        qb2 = pd.read_parquet(dec_b)
        qa2 = qa2[qa2["time"] >= pd.Timestamp(CUT)]
        qb2 = qb2[qb2["time"] >= pd.Timestamp(CUT)]
        ok("负对照（信号层）：扰动点之后的决策**有变化**",
           not qa2.sort_values(["time", "action", "ts_code"]).reset_index(drop=True).equals(
               qb2.sort_values(["time", "action", "ts_code"]).reset_index(drop=True)),
           f"{len(qa2)} vs {len(qb2)} 行")

        # ---- 5c.5b 覆盖率守门（**合成**资金费源：不依赖真库当时的数据形状）----
        # 造一只"资金费 2026-06-01 才开始"的符号：窗口没被覆盖的那些 bar 必须 NULL，
        # 覆盖之后必须有值 —— 两侧都断言，免得判据退化成"恒 NULL 也绿"。
        syn = pd.DataFrame({
            "symbol": ["BTCUSDT"] * 3,
            "funding_time": pd.to_datetime(["2026-06-01 00:00:00", "2026-06-01 08:00:00",
                                            "2026-06-01 16:00:00"]),
            "funding_rate": [0.001, 0.001, 0.001],
            "mark_price": [1.0, 1.0, 1.0],
        })
        synp = TMP / "dcols_syn_fund.parquet"
        syn.to_parquet(synp, index=False)
        out_s = OUT / "bars_syn.parquet"
        con.execute(_crypto_cols_sql(
            freq="1d", sym_lit="'BTCUSDT'", t0="2026-05-20 00:00:00", t1="2026-06-10 23:59:59",
            tail_guard="", out=str(out_s).replace("\\", "/"),
            cols=["funding_3d", "funding_n"],
            funding_src=f"read_parquet('{synp.as_posix()}')"))
        ds = pd.read_parquet(out_s).sort_values("time").reset_index(drop=True)
        d3 = ds.set_index(ds["time"].dt.strftime("%Y-%m-%d"))["funding_3d"]
        ok("覆盖率守门：资金来源起点前 = NULL（窗口没覆盖就不充数）",
           d3.loc[:"2026-06-02"].isna().all(), d3.head(15).to_dict())
        ok("覆盖率守门：覆盖之后 = 3 笔之和（0.003），funding_n = 3",
           d3.loc["2026-06-03":].notna().all()
           and abs(float(d3.loc["2026-06-03"]) - 0.003) < 1e-15
           and int(ds.set_index(ds["time"].dt.strftime("%Y-%m-%d"))["funding_n"]
                   .loc["2026-06-03"]) == 3,
           (d3.loc["2026-06-03":].head(3).to_dict(),
            ds.set_index(ds["time"].dt.strftime("%Y-%m-%d"))["funding_n"].loc["2026-06-03"]))
    finally:
        con.close()

    # ---- 5c.6 关开关：列契约 + **合成夹具上的**冻结基线（既有 run 逐位不变）----
    #
    # 🔴 2026-10-26（缺陷单 DEF-20261026-03）：本节原先直接对**真库**（ducklake_crypto）
    #    装配并断言 parquet 的 sha256 == 2026-10-16 冻的那一版，结果 10-24 起持续红。
    #    定性（证据 → `工作区\缺陷单清理_20261026\strategy-py\`）：
    #      · 用 `git archive eea944e`（10-16 的**旧代码**）跑**当前数据** ⇒ sha 与现行代码
    #        **逐位相同**（都是 b60a5dc0…）⇒ **代码侧没变**（10-23 提交"预热前伸"的承诺成立）；
    #      · 10-16 那个基线值是「旧代码 + 10-16 数据」的产物 ⇒ 差异只能来自**数据侧推进**；
    #      · `ducklake_crypto` 不进备份、catalog 快照只留到 10-25 ⇒ 10-16 的数据快照**已不可得**，
    #        那条断言**永远无法再复现**，结局只能是一直红、或被"为了绿而删掉"（后者才是真损失）。
    #    ⇒ 按缺陷单 §5.3 的建议换成**合成夹具**：输入确定 ⇒ 判据只对"代码改了产物"变红，
    #      不再随生产数据漂移。判据强度不降：
    #        ① 开关开/关两个产物的 sha256 必须相等（原有判据，保留）；
    #        ② 合成夹具产物的**内容 digest** == 冻结值（含列序/行序/值）；
    #        ③ 负对照1：价格改 1bp ⇒ digest 必变（证明它是内容哈希，不是常量）；
    #        ④ 负对照2：列序反转 ⇒ digest 必变（对上验收判据"改一处 SQL 列序 ⇒ 必须判红"）。
    #    生产数据上的"既有 run 逐位不变"由**产物自带的 `bars_sha256` + 重放对拍**守
    #    （那才是它该在的地方）；本条只管代码。
    import hashlib
    import shutil
    import tempfile

    import pandas as pd
    import pyarrow.parquet as pq

    import strategy.dblink as _dblink

    #: 合成夹具的**冻结内容摘要**（2026-10-26 首次冻结；改装配 SQL/列序/行序 ⇒ 必红）
    FROZEN_DIGEST = "659bce58e8c674617d60c4535bf9a7d1a916440998c060e242a3a018d747d7a5"

    def _digest(path) -> str:
        df = pd.read_parquet(path)
        csv = df.to_csv(index=False, float_format="%.12g", lineterminator="\n")
        return hashlib.sha256(csv.encode("utf-8")).hexdigest()

    def _mk_lake(root: Path, price_scale: float = 1.0):
        """确定性合成 crypto lake：2 只 × 60 根 1d（价格是等比序列，与真库无关）。"""
        import duckdb
        import lakedb
        root.mkdir(parents=True, exist_ok=True)
        cat, dat = root / "catalog.db", root / "data"
        if cat.exists():
            cat.unlink()
        if dat.exists():
            shutil.rmtree(dat)
        rows = []
        for k, sym in enumerate(("BTCUSDT", "ETHUSDT")):
            px = (100.0 if k == 0 else 10.0) * price_scale
            for i in range(60):
                px *= 1.0 + 0.003 * (1 if i % 2 == 0 else -1)
                ts = pd.Timestamp("2025-12-10") + pd.Timedelta(days=i)
                rows.append((sym, "1d", ts.strftime("%Y-%m-%d 00:00:00"),
                             px, px * 1.01, px * 0.99, px,
                             1000.0, px * 1000.0, 10, 400.0, px * 400.0, "synthetic"))
        con = duckdb.connect()
        try:
            lakedb.lake_attach(con, "crypto", ro=False, create=True,
                               catalog_override=cat, data_override=dat)
            con.execute(
                "CREATE TABLE IF NOT EXISTS kline (symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,"
                " open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE,"
                " quote_volume DOUBLE, trades BIGINT, taker_buy_volume DOUBLE,"
                " taker_buy_quote_volume DOUBLE, source VARCHAR)")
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
        real = _dblink.attach_crypto

        def _fake(con, alias: str = "crypto", use: bool = False):
            import lakedb
            if not _dblink._attached(con, alias):
                lakedb.lake_attach(con, "crypto", alias=alias, ro=True,
                                   catalog_override=cat, data_override=dat)
            if use:
                con.execute(f"USE {alias}")
            return alias

        _dblink.attach_crypto = _fake
        return real

    syn_root = Path(tempfile.mkdtemp(prefix="_adata_dcols_"))
    cat, dat = _mk_lake(syn_root / "lake")
    _real_attach = _patch_attach(cat, dat)
    try:
        off = syn_root / "dcols_off"
        _syn = dict(period=["20260101", "20260120"],
                    universe=["crypto:BTCUSDT,ETHUSDT"])
        b1, m1 = materialize_bars_crypto(_Strat(**_syn), off, freq="1d")
        b2, m2 = materialize_bars_crypto(_Strat(**_syn, crypto_columns=[]), off, freq="1d")
        ok("关开关：列 = 原 15 列（无派生列）",
           pq.read_schema(b1).names == ["ts_code", "time", "d8", "open", "high", "low", "close",
                                        "raw_open", "raw_high", "raw_low", "raw_close", "close_raw",
                                        "adj_factor", "vol", "amount"], pq.read_schema(b1).names)
        ok("关开关：meta 无 extra_cols（不新增键）", "extra_cols" not in m1, sorted(m1))
        ok("🔴 关开关：产物 sha256 与开关打开时逐位相同（既有 run 逐位不变）",
           m2["sha256"] == m1["sha256"], (m1["sha256"], m2["sha256"]))
        _d = _digest(b1)
        ok("🔴 关开关：产物**内容** digest == 冻结基线（合成夹具 ⇒ 不随生产数据漂移）",
           _d == FROZEN_DIGEST, _d)
        # 负对照1：改一个价格 ⇒ digest 必变（它不是常量）
        cat2, dat2 = _mk_lake(syn_root / "lake_pert", price_scale=1.0001)
        # ⚠️ `_patch_attach` 会**返回原函数**（供 finally 还原）⇒ 这里**不能**把返回值赋回
        #    `_dblink.attach_crypto`（那等于把刚打的新补丁立刻覆盖成旧补丁 —— 实测踩到：
        #    两次跑出同一个 digest，负对照恒绿）。
        _patch_attach(cat2, dat2)
        b3, m3 = materialize_bars_crypto(_Strat(**_syn), syn_root / "dcols_pert", freq="1d")
        ok("负对照1：价格改 1bp ⇒ digest 必变（判据不是常量）",
           _digest(b3) != _d and m3["sha256"] != m1["sha256"], _digest(b3))
        # 负对照2：列序倒过来 ⇒ digest 必变（= "改一处 SQL 列序 ⇒ 必红"）
        _df = pd.read_parquet(b1)
        _csv_rev = _df[_df.columns[::-1]].to_csv(
            index=False, float_format="%.12g", lineterminator="\n")
        ok("负对照2：列序反转 ⇒ digest 必变（digest 含列序）",
           hashlib.sha256(_csv_rev.encode("utf-8")).hexdigest() != _d)
    finally:
        _dblink.attach_crypto = _real_attach
        shutil.rmtree(syn_root, ignore_errors=True)


def main() -> int:
    print("== 1. 源判定 is_crypto_spec ==")
    for s in ("crypto", "crypto:1h", "CRYPTO:1D", " crypto "):
        ok(f"识别 {s!r}", is_crypto_spec(s))
    for s in ("lake", "kline", "cryptos", "", None, "crypto1h"):
        ok(f"不误判 {s!r}", not is_crypto_spec(s))

    print("== 2. 周期解析 crypto_freq ==")
    ok("缺省 = 1d", crypto_freq("crypto") == "1d")
    ok("显式 1h", crypto_freq("crypto:1h") == "1h")
    ok("大小写归一", crypto_freq("CRYPTO:15M") == "15m")
    ok("空后缀回落缺省", crypto_freq("crypto:") == "1d")
    for f in CRYPTO_FREQS:
        ok(f"{f} 合法", crypto_freq(f"crypto:{f}") == f)
    expect_bad("非法周期报错", lambda: crypto_freq("crypto:3m"), "不支持")

    print("== 3. universe 语法（crypto: 与 A 股语法不重叠）==")
    ok("crypto 单项", validate_universe(["crypto:BTCUSDT"]) == ["crypto:BTCUSDT"])
    ok("crypto 多项", validate_universe(["crypto:BTCUSDT,ETHUSDT"]) == ["crypto:BTCUSDT,ETHUSDT"])
    ok("与 A 股项共存（语法层放行，语义层拦）",
       len(validate_universe(["crypto:BTCUSDT", "pool:csi300_pit"])) == 2)
    ok("str 形式", validate_universe("crypto:SOLUSDT") == ["crypto:SOLUSDT"])
    expect_bad("空标的报错", lambda: validate_universe(["crypto:"]), "语法非法")
    expect_bad("小写标的不收（Binance 是大写）",
               lambda: validate_universe(["crypto:btcusdt"]), "语法非法")
    expect_bad("缺冒号报错", lambda: validate_universe(["cryptoBTCUSDT"]), "语法非法")

    print("== 4. crypto_symbols_of 提取 ==")
    ok("单项", crypto_symbols_of(["crypto:BTCUSDT"]) == ["BTCUSDT"])
    ok("多项拆分", crypto_symbols_of(["crypto:BTCUSDT,ETHUSDT"]) == ["BTCUSDT", "ETHUSDT"])
    ok("多个 crypto: 项合并去重",
       crypto_symbols_of(["crypto:BTCUSDT", "crypto:ETHUSDT,BTCUSDT"]) == ["BTCUSDT", "ETHUSDT"])
    ok("忽略 A 股项", crypto_symbols_of(["pool:csi300_pit"]) == [])
    ok("混合时只取加密", crypto_symbols_of(["pool:x", "crypto:BTCUSDT"]) == ["BTCUSDT"])
    ok("空输入", crypto_symbols_of(None) == [] and crypto_symbols_of([]) == [])

    print("== 5. 装配守卫（fail-closed，不开库）==")
    expect_bad("无标的声明 → 报错并给出三种写法",
               lambda: materialize_bars_crypto(_Strat(period=["20240101", "20241231"]),
                                               TMP, freq="1h"),
               "显式声明标的")
    expect_bad("period 非 8 位数字 → 报错",
               lambda: materialize_bars_crypto(
                   _Strat(period=["2024-01-01", "20241231"], universe=["crypto:BTCUSDT"]),
                   TMP, freq="1h"),
               "8 位日期")

    print("== 5a. 契约 v7：加密引擎吃 weight 列（DEF-20261022-02 ③）==")
    _weight_protocol()

    if not CRYPTO_CATALOG.exists():
        # 2026-10-21（D2）：原为 `== 6/7 SKIP：ducklake_crypto 不存在 ==` + `return 0`
        # ⇒ §5b 反手双腿 / §5c 派生列 / §6 真装配 / §7 全部静默消失，而 rc=0 让
        # run_all 与门禁都显示"通过"。缺依赖就是**判据未执行** ⇒ 硬失败。
        return _depfail(
            f"缺 {CRYPTO_CATALOG} —— §5b 反手双腿 / §5c 派生列 / §6 真装配 / §7 整段无法执行；"
            f"建库先跑加密日更（`md_tools crypto …` / `scripts\\v2\\落地\\加密日更.py`）")

    print("== 5b. 反手必须发两条腿（SQL 路径；2026-10-05 review CRITICAL-1）==")
    _flip_two_legs()

    print("== 5c. 加密派生列（缺陷单 CRYPTO-SRC-FUNDING-01）==")
    _derived_cols()

    print("== 6. 真装配（ducklake_crypto）==")
    bars, meta = materialize_bars_crypto(
        _Strat(period=["20260101", "20261002"], universe=["crypto:BTCUSDT,ETHUSDT"]),
        TMP, freq="1h")
    ok("产出 parquet 存在", Path(bars).exists(), bars)
    ok("标的两只", meta["codes"] == 2, meta["codes"])
    ok("行数 > 0", meta["rows"] > 0, meta["rows"])
    ok("口径标记 = 加密", meta["market"] == "crypto" and meta["calendar"] == "utc_247"
       and meta["adjust"] == "none", meta)
    ok("时间 UTC 区间正确",
       str(meta["time_min"]).startswith("2026-01-01") and str(meta["time_max"]).startswith("2026-10"),
       (meta["time_min"], meta["time_max"]))

    import duckdb
    con = duckdb.connect(":memory:")
    try:
        cols = [r[0] for r in con.execute(
            f"DESCRIBE (SELECT * FROM read_parquet('{bars}'))").fetchall()]
        want = ["ts_code", "time", "d8", "open", "high", "low", "close",
                "raw_open", "raw_high", "raw_low", "raw_close", "close_raw",
                "adj_factor", "vol", "amount"]
        ok("列契约与 A 股双视图逐列一致", cols == want, f"得到 {cols}")

        # 🔴 恒等双视图：raw_* 逐位等于信号价、adj_factor 恒 1.0
        bad = con.execute(f"""
            SELECT count(*) FROM read_parquet('{bars}')
            WHERE raw_open <> open OR raw_high <> high
               OR raw_low  <> low  OR raw_close <> close
               OR close_raw <> close OR adj_factor <> 1.0
        """).fetchone()[0]
        ok("恒等双视图：raw_* == 信号价 且 adj_factor 恒 1.0", bad == 0, f"{bad} 行不符")

        dup = con.execute(f"""
            SELECT count(*) FROM (
              SELECT ts_code, time, count(*) c FROM read_parquet('{bars}')
              GROUP BY 1,2 HAVING c > 1)
        """).fetchone()[0]
        ok("(标的,时间) 无重复", dup == 0, dup)

        d8 = con.execute(f"""
            SELECT count(*) FROM read_parquet('{bars}')
            WHERE d8 <> strftime(time, '%Y%m%d')
        """).fetchone()[0]
        ok("d8 == strftime(time)", d8 == 0, d8)
    finally:
        con.close()

    expect_bad("区间内无数据 → 明确报错（含三条排查线索）",
               lambda: materialize_bars_crypto(
                   _Strat(period=["20010101", "20020101"], universe=["crypto:BTCUSDT"]),
                   TMP, freq="1h"),
               "加密装配为空")

    print("== 7. 市场路由：加密必须走 --market crypto ==")
    # 不真跑引擎（那需要 exe + 更久），而是断言**管线真的把 --market crypto 交给了引擎**：
    # 用 monkeypatch 拦 _run_exe，检查 cmd 构造。这条防的正是"路由到错引擎却看着跑通"。
    from strategy import pipeline as _pl

    seen: list[list[str]] = []
    seen_fm: list[str] = []
    real_run = _pl._run_exe

    def _spy(exe, b, d, fm, dm, extra=None):
        seen_fm.append(str(fm))       # TE-12：修复点（加密缺省 next_open）原先**没有任何断言**
        seen.append(list(extra or []))
        raise BadArgs("__STOP__")     # 拦在真正调用之前

    _pl._run_exe = _spy
    try:
        try:
            _pl.run_backtest_pipeline({
                "strategy": r"E:\A-data\apps\strategy\examples\crypto\demo\versions\crypto_momentum.py",
                "bars": "crypto:1h", "out_dir": str(TMP / "route"),
                "report_root": None, "period": ("20260101", "20261002"),
            })
        except BadArgs:
            pass
    finally:
        _pl._run_exe = real_run
    ok("引擎参数含 --market crypto", bool(seen) and "--market" in seen[0]
       and seen[0][seen[0].index("--market") + 1] == "crypto", seen[:1])
    # 🔴 TE-12（2026-10-03 review）：把缺省成交口径**钉死**。原先 spy 收到了 `fm`
    # 却只 append `extra` —— 把 pipeline 的加密缺省从 next_open 改回 close，
    # 264 例 Python + 79 例 Rust **全部照绿**（前视修复点等于没有覆盖）。
    ok("🔴 加密缺省成交口径 = next_open（前视修复点的回归）",
       bool(seen_fm) and seen_fm[0] == "next_open", seen_fm)

    # 🔴 `crypto-funding-rate-zero-dropped`（2026-10-03 review）：显式 `funding_rate=0.0`
    # 必须**真传给引擎**。修前 `pl.get("funding_rate") or strat.config.get(...)` 把 0.0
    # 当假值吞掉 ⇒ 连 `--funding-rate` 都不传 ⇒ 引擎落回缺省 `0.0001/8h`（≈10.95%/年），
    # 且**无任何提示**（想跑"零资金费敏感性"的人拿到的是有资金费的结论）。
    # 对照：不传时也不得凭空注入该旗标（缺省由引擎决定，管线不替它做主）。
    seen_fr: list[list[str]] = []

    def _spy_fr(exe, b, d, fm, dm, extra=None):
        seen_fr.append(list(extra or []))
        raise BadArgs("__STOP__")     # 同样拦在真正调用之前

    _pl._run_exe = _spy_fr
    try:
        try:
            _pl.run_backtest_pipeline({
                "strategy": r"E:\A-data\apps\strategy\examples\crypto\demo\versions\crypto_momentum.py",
                "bars": "crypto:1h", "out_dir": str(TMP / "route_fr"),
                "report_root": None, "period": ("20260101", "20261002"),
                "funding_rate": 0.0,
            })
        except BadArgs:
            pass
    finally:
        _pl._run_exe = real_run
    _ex = seen_fr[0] if seen_fr else []
    _fr = [_ex[i + 1] for i, x in enumerate(_ex) if x == "--funding-rate"]
    ok("🔴 显式 funding_rate=0.0 真传给引擎（不被当假值吞掉）", _fr == ["0.0"], f"extra={_ex}")
    # B4a（2026-11-10）之后的**对照组重写**：策略必须显式声明资金费口径（不声明就 BadArgs），
    # 所以"不注入"这个旧断言不再成立 —— 换成更有意义的等价判据：
    # 不传 `pl["funding_rate"]` 时，旗标值来自**策略 CONFIG**（Config），而不是引擎缺省；
    # 且管线**不许**自作主张换值（值必须等于策略里写的 0.0001）。
    _ex0 = seen[0] if seen else []
    _fr0 = [_ex0[i + 1] for i, x in enumerate(_ex0) if x == "--funding-rate"]
    _prov0 = {}
    import json as _json
    for _i, _x in enumerate(_ex0):
        if _x == "--cost-provenance" and _i + 1 < len(_ex0):
            try:
                _prov0 = _json.loads(_ex0[_i + 1])
            except Exception:  # noqa: BLE001
                _prov0 = {}
    ok("对照：不传 pl['funding_rate'] ⇒ 旗标值 = 策略 CONFIG 的 0.0001，且来源记 Config"
       "（不是引擎缺省）",
       _fr0 == ["0.0001"] and (_prov0 or {}).get("funding_rate") == "Config",
       f"funding_rate={_fr0} prov={( _prov0 or {}).get('funding_rate')}")

    # 🔴 P1-3b 回归（2026-10-16 生产模式验收）：**不带 `--bars`** 时，
    # 「生效数据源」现在由策略 `CONFIG["bars"]` 提供（cli.py 读它）⇒ 判域的
    # `_foreign_bars` 必须**跟着看生效值**，否则会注入 A 股专属 `--sell-fill close`
    # ⇒ 加密引擎 fail-closed 拒跑（实测 rc=2）。这里用 spy 钉住「不注入 sell_fill」。
    print("== 7b. 不带 --bars：CONFIG 声明的数据源必须生效且不注入 --sell-fill ==")
    seen_nb: list = []

    def _spy_nb(exe, b, d, fm, dm, extra=None):
        seen_nb.append({"bars": b, "sell_fill": fm, "extra": list(extra or [])})
        raise BadArgs("__STOP__")

    _pl._run_exe = _spy_nb
    _nb_err = ""
    try:
        # 注意：**走 CLI 且不传 --bars**（模拟"别人接手直接跑策略文件"）——
        # 这条路径才覆盖 cli.py 的 `_foreign_bars` 判域（纯 pipeline API 绕过它）。
        import io as _io
        from contextlib import redirect_stdout as _rso
        from strategy import cli as _cli
        with _rso(_io.StringIO()):
            _rc_nb = _cli.main(["backtest", "--strategy",
                                r"E:\A-data\apps\strategy\examples\crypto\demo\versions\crypto_momentum.py",
                                "--start", "20260101", "--end", "20261002",
                                "--out-dir", str(TMP / "nobars"),
                                "--report-root", str(TMP / "nobars" / "报告"), "--json"])
    except BadArgs as _e:
        _nb_err = str(_e)
    finally:
        _pl._run_exe = real_run
    ok("🔴 不带 --bars 也能跑到引擎（不再撞 A 股 lake 的 fin_sql / --sell-fill 拒跑）",
       bool(seen_nb), f"err={_nb_err[:160]}")
    ok("🔴 生效数据源 = 策略 CONFIG[\"bars\"]（装配出 crypto 的 bars 文件，不是 A 股 lake 快照）",
       bool(seen_nb) and "bars.crypto.1h.parquet" in str(seen_nb[0]["bars"]).replace("\\", "/"),
       seen_nb[:1])
    ok("🔴 不注入 A 股专属 --sell-fill（判域用的是**生效 bars**，不是命令行；注入即 rc=2）",
       bool(seen_nb) and "--sell-fill" not in [str(x) for x in seen_nb[0]["extra"]]
       and "--market" in [str(x) for x in seen_nb[0]["extra"]], seen_nb[:1])

    print("== 8. 两域混跑守卫 ==")
    import tempfile
    bad_strat = Path(tempfile.gettempdir()) / "_crypto_mixed.py"
    bad_strat.write_text(
        "CONFIG = {'name':'x','freq':'60min','period':['20260101','20261002'],"
        "'universe':['crypto:BTCUSDT','pool:csi300_pit']}\n"
        "REQUIRES = {'fields': []}\n"
        "def signals(ctx): return ctx.sql_signal('SELECT ts_code,time,0 AS signal FROM bars')\n",
        encoding="utf-8")
    expect_bad("universe 混两域 → fail-closed",
               lambda: _pl.run_backtest_pipeline({
                   "strategy": str(bad_strat), "bars": "crypto:1h",
                   "out_dir": str(TMP / "mixed"), "report_root": None,
                   "period": ("20260101", "20261002")}),
               "混了两个市场")

    # 天然夹具：写到系统临时目录，不落仓（包根曾出现同名 stub 残留，见 DEF-20261110-34）
    freq_strat = Path(tempfile.gettempdir()) / "_crypto_freq_fixture.py"
    freq_strat.write_text(
        "CONFIG = {'name':'x','freq':'day','period':['20260101','20261002'],"
        "'universe':['crypto:BTCUSDT']}\n"
        "REQUIRES = {'fields': []}\n"
        "def signals(ctx): return ctx.sql_signal('SELECT ts_code,time,0 AS signal FROM bars')\n",
        encoding="utf-8")
    expect_bad("freq 与 bars 粒度不一致 → fail-closed",
               lambda: _pl.run_backtest_pipeline({
                   "strategy": str(freq_strat), "bars": "crypto:1h",
                   "out_dir": str(TMP / "freq"), "report_root": None,
                   "period": ("20260101", "20261002")}),
               "不一致")

    # 🔴 `crypto-single-pass-orphan-short`（2026-10-07 实测修复）：**单遍路径**（无 manage）
    # 的加密决策必须走**目标方向协议**（`allow_short=True`）⇒ 平仓类带 `reduce_only`。
    # 修前单遍恒 `allow_short=False`：买入被引擎拒单（`max-positions` 满仓）后，与之配对的
    # 那条 `'sell'` 在加密引擎里 = **开空** ⇒ 策略从"急跌接多"被静默改成"追跌做空"
    # （实测 4 个月 run：open 记录 64 笔 sell / 48 笔 buy、平空侧均值 −160.5、总收益 −9.5%；
    #  修后同一窗口 open 全为 buy、+1.90%）。
    print("== 9. 单遍加密路径：平仓决策必须带 reduce_only（孤儿空头回归）==")
    sp_strat = Path(tempfile.gettempdir()) / "_crypto_sparse.py"
    sp_strat.write_text(
        "CONFIG = {'name':'sp','freq':'5min','period':['20260901','20261004'],"
        # B4a（2026-11-10）：资金费口径必须显式声明（否则 pipeline 直接 BadArgs）。
        # 本用例只钉「平仓腿带 reduce_only」，资金费与它无关 ⇒ 显式关掉。
        "'no_funding':True,"
        "'universe':['crypto:BTCUSDT']}\n"
        "REQUIRES = {'fields': [], 'warmup_bars': 0}\n"
        "def signals(ctx):\n"
        "    return ctx.sql_signal(\n"
        "        \"SELECT ts_code, time, 1 AS signal FROM bars \"\n"
        "        \"WHERE time = (SELECT min(time) FROM bars) \"\n"
        "        \"UNION ALL \"\n"
        "        \"SELECT ts_code, time, 0 AS signal FROM bars \"\n"
        "        \"WHERE time = (SELECT max(time) FROM bars)\")\n",
        encoding="utf-8")
    seen_dec: list[str] = []

    def _spy_dec(exe, b, d, fm, dm, extra=None):
        seen_dec.append(str(d))
        raise BadArgs("__STOP__")     # 拦在真正调用引擎之前（决策已落盘）

    _pl._run_exe = _spy_dec
    try:
        try:
            _pl.run_backtest_pipeline({
                "strategy": str(sp_strat), "bars": "crypto:5m",
                "out_dir": str(TMP / "sparse"), "report_root": None,
                "period": ("20260901", "20261004")})
        except BadArgs:
            pass
    finally:
        _pl._run_exe = real_run
    import duckdb as _dd
    _rows: list = []
    if seen_dec:
        _c = _dd.connect()
        try:
            _cols = [r[0] for r in _c.execute(
                "DESCRIBE SELECT * FROM read_parquet('%s')" % Path(seen_dec[0]).as_posix()).fetchall()]
            if "reduce_only" in _cols:
                _rows = _c.execute(
                    "SELECT action, reduce_only FROM read_parquet('%s') "
                    "WHERE action <> 'hold'" % Path(seen_dec[0]).as_posix()).fetchall()
        finally:
            _c.close()
    ok("单遍加密决策**带 reduce_only 列**（= 走了目标方向协议）",
       bool(_rows) and any(r[0] == "sell" for r in _rows), f"rows={_rows}")
    ok("🔴 平仓腿 reduce_only=True（空仓/同向会被拒单，而不是反向开空）",
       any(r[0] == "sell" and r[1] is True for r in _rows), f"rows={_rows}")
    ok("开仓腿 reduce_only=False", any(r[0] == "buy" and r[1] is False for r in _rows),
       f"rows={_rows}")

    print("== 16. 定仓参数的域守卫（2026-11-02 交易口径统一 P2）==")
    # `leverage` 是**币安交易所字段**（整数、逐 symbol、只决定保证金）。A 股/ETF/期货没有这个概念，
    # 静默忽略会让人以为"我设了杠杆"⇒ 必须 fail-closed；加密侧正整数校验同样钉住。
    from strategy.runner import check_sizing_params

    class _Cfg:
        def __init__(self, universe, **params):
            self.config = {"universe": universe, "params": params}

    expect_bad("A股带 leverage=2 ⇒ 拒跑（只有加密域有交易所杠杆）",
               lambda: check_sizing_params(_Cfg(["csi800_pit"], leverage=2)),
               "只有**加密域**")
    expect_bad("期货带 leverage=3 ⇒ 拒跑",
               lambda: check_sizing_params(_Cfg(["fut:MA0.CZCE"], leverage=3)),
               "只有**加密域**")
    expect_bad("加密 leverage=1.25 ⇒ 拒跑（交易所只收整数）",
               lambda: check_sizing_params(_Cfg(["crypto:BTCUSDT"], leverage=1.25)),
               "正整数")
    # 🔴 2026-11-02 移除 `notional_lev`（老板裁决 A）：它不是杠杆，是 weight 的乘数。
    #    fail-closed：写了就报错并给迁移指引（不许静默折叠、更不许静默忽略）。
    expect_bad("notional_lev 已移除 ⇒ 拒跑（并给迁移指引）",
               lambda: check_sizing_params(
                   _Cfg(["crypto:BTCUSDT"], leverage=2, notional_lev=1.5)),
               "移除")
    try:
        check_sizing_params(_Cfg(["csi800_pit"], leverage=1))
        ok("A股显式写 leverage=1 ⇒ 放行（等价于无杠杆）", True)
    except BadArgs as e:  # noqa: BLE001
        ok("A股显式写 leverage=1 ⇒ 放行（等价于无杠杆）", False, str(e))

    # ── §17 定仓列只许一列（老板 2026-11-02 裁决：策略层说清按哪个算；引擎接受面不动）──
    print("\n[§17 定仓列冲突 ⇒ 策略层 fail-closed（只对加密）]")
    import tempfile as _tf                                                # noqa: PLC0415

    import duckdb as _dd                                                  # noqa: PLC0415

    from strategy.pipeline import check_sizing_columns as _csc            # noqa: PLC0415
    _d = Path(_tf.mkdtemp(prefix="sizing_cols_"))

    def _mk(name: str, cols: str, rows: str) -> str:
        p = _d / name
        c = _dd.connect()
        c.execute(f"COPY (SELECT * FROM (VALUES {rows}) AS v({cols})) "
                  f"TO '{p.as_posix()}' (FORMAT PARQUET)")
        c.close()
        return str(p)

    _one = _mk("one.parquet", "ts_code, time, weight", "('A','t1',0.1)")
    _two = _mk("two.parquet", "ts_code, time, weight, frac", "('A','t1',0.1,0.2)")
    try:
        _csc(_one, True)
        ok("单列 ⇒ 放行", True)
    except BadArgs as e:  # noqa: BLE001
        ok("单列 ⇒ 放行", False, str(e))
    try:
        _csc(_two, True)
        ok("加密：同时给 weight+frac ⇒ 必须拒跑", False, "没有报错")
    except BadArgs as e:
        ok("加密：同时给 weight+frac ⇒ 必须拒跑", True, str(e)[:60])
    try:
        _csc(_two, False)
        ok("A股/期货（域表 single_sizing_column=False）：同一条多列不报错", True)
    except BadArgs as e:  # noqa: BLE001
        ok("A股/期货（域表 single_sizing_column=False）：同一条多列不报错", False, str(e)[:60])

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0

if __name__ == "__main__":
    sys.exit(main())
