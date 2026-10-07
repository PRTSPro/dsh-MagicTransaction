# -*- coding: utf-8 -*-
r"""加密域策略层测试（2026-10-02）：源判定 / universe 语法 / 装配口径 / 市场路由 / 守卫。

跑法：%PY% E:\A-data\apps\strategy\tests\test_crypto.py
依赖 ducklake_crypto 的用例在库缺席时打印 SKIP（语法/守卫用例不依赖库）。

🔴 本套件里最要紧的两条（都是"静默错"的典型）：
  1. **市场路由**：加密 bars 必须走 `--market crypto`。参考实现曾把全 A 股篮子路由到
     CryptoEngine —— 结果不报错、只是**数字全错**。这里断言引擎侧真收到了 crypto 语义
     （perf.annual_days=365 + crypto 摘要存在），而不是只看"跑通了"。
  2. **恒等双视图**：加密无复权，`raw_*` 必须**逐位等于**信号价、`adj_factor` 恒 1.0。
     若哪天有人给加密接上"复权因子"（哪怕填 1.0 以外的常数），这条会红。
"""
from __future__ import annotations

import sys
from pathlib import Path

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
CRYPTO_CATALOG = Path(r"E:\A-data\ducklake_crypto\catalog.db")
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


class _Strat:
    """最小策略替身（只用到 config）。"""

    def __init__(self, **cfg):
        self.config = cfg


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

    if not CRYPTO_CATALOG.exists():
        print("\n== 6/7 SKIP：ducklake_crypto 不存在 ==")
        print(f"\n结果：PASS={PASS} FAIL={FAIL}")
        return 1 if FAIL else 0

    print("== 5b. 反手必须发两条腿（SQL 路径；2026-10-05 review CRITICAL-1）==")
    _flip_two_legs()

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
                "strategy": r"E:\A-data\apps\strategy\examples\crypto\crypto_momentum.py",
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
                "strategy": r"E:\A-data\apps\strategy\examples\crypto\crypto_momentum.py",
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
    ok("对照：不传 funding_rate 时不注入该旗标（缺省交给引擎）",
       "--funding-rate" not in (seen[0] if seen else []), seen[:1])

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

    freq_strat = Path(tempfile.gettempdir()) / "_crypto_freq.py"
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

    print(f"\n结果：PASS={PASS} FAIL={FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
