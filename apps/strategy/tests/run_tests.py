# -*- coding: utf-8 -*-
r"""策略层阶段 2 验收测试（自写断言，无 pytest 依赖 —— venv 未装 pytest）。

验收标准（方案 §7 阶段 2）：
① 防前视：改写未来 bar → 前段信号逐位不变（含反例：故意前视的策略必须被抓住）
② 单标的 17 年信号 < 1s（真实数据，短连接只读，避开日更写入窗口）
③ 全市场 30min 信号 ≈ 实测 22s 量级（慢测，--full 才跑）
④ 非法策略 → bad_args
外加：边沿触发语义、ctx.sql 与 pandas 对拍、信号契约校验。

用法：E:\A-data\.venv\Scripts\python.exe tests\run_tests.py [--full]
"""
from __future__ import annotations

import os
import sys
import time

import numpy as np
import pandas as pd

# 🔴 stdout/stderr 强制 UTF-8（2026-10-21，与各兄弟套件同款）：本文件打印 ⚠/⇒ 等非 GBK
# 字符，**单独跑**（不经 run_all 的 PYTHONIOENCODING=utf-8）时 GBK 管道会崩在打印上。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

from strategy import BadArgs, apply_params_override, load, loads, run, run_to_parquet  # noqa: E402

PASS = 0
FAIL = 0
SKIP = 0        # 2026-10-21（D3）：`--full` 的全市场性能判据在默认快档**不执行** ——
                # 原先只打一行小写 `skip`（连 "SKIP" 都 grep 不到），`run_all` 的汇总
                # 列看不见、门禁也不传 --full ⇒ 这条判据可以永久不跑而全绿。现计入 SKIP
                # 并进汇总行（`run_all` 据此打 `SKIP=n` 告警，不再静默）。


def ok(desc: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {desc}")
    else:
        FAIL += 1
        print(f"  FAIL {desc}   {detail}")


def expect_bad(desc: str, fn, needle: str = "") -> None:
    try:
        fn()
    except BadArgs as e:
        ok(desc, (needle in str(e)), f"msg={e}")
    except Exception as e:  # noqa: BLE001
        ok(desc, False, f"应 BadArgs，却得到 {type(e).__name__}: {e}")
    else:
        ok(desc, False, "未抛 BadArgs")


def synth_bars(n: int = 600, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, n)))
    open_ = np.concatenate([[close[0]], close[:-1]])
    return pd.DataFrame({
        "ts_code": "000001.SZ",
        "time": pd.date_range("2020-01-01", periods=n, freq="B"),
        "open": open_, "high": np.maximum(open_, close) * 1.001,
        "low": np.minimum(open_, close) * 0.999, "close": close,
        "vol": rng.integers(1_000, 999_999, n).astype("float64"),
        "amount": close * rng.integers(1_000, 999_999, n),
    })


MA_CROSS = '''
CONFIG = {
    "name": "ma_cross_test", "freq": "day",
    "universe": ["000001.SZ"], "period": ["20200101", "20240101"],
    "params": {"fast": 5, "slow": 20},
}
REQUIRES = {"fields": ["close", "vol"], "warmup_bars": 20}

def signals(ctx):
    df = ctx.bars()
    f, s = CONFIG["params"]["fast"], CONFIG["params"]["slow"]
    fast = df["close"].rolling(f).mean()
    slow = df["close"].rolling(s).mean()
    return (fast > slow).astype("int64").fillna(0)
'''

LOOKAHEAD = '''
CONFIG = {"name": "bad_lookahead", "freq": "day",
          "universe": ["000001.SZ"], "period": ["20200101", "20240101"]}
def signals(ctx):
    df = ctx.bars()
    threshold = df["close"].mean()      # 全样本均值 = 前视（用了未来）
    return (df["close"] > threshold).astype("int64")
'''

SQL_CROSS = '''
CONFIG = {"name": "sql_cross", "freq": "day",
          "universe": ["000001.SZ"], "period": ["20200101", "20240101"],
          "params": {"fast": 5, "slow": 20}}
def signals(ctx):
    f, s = CONFIG["params"]["fast"], CONFIG["params"]["slow"]
    q = f"""
      SELECT CASE WHEN mf > ms THEN 1 ELSE 0 END AS signal FROM (
        SELECT avg(close) OVER (ORDER BY time ROWS BETWEEN {f-1} PRECEDING AND CURRENT ROW) AS mf,
               avg(close) OVER (ORDER BY time ROWS BETWEEN {s-1} PRECEDING AND CURRENT ROW) AS ms
        FROM bars) t
    """
    return ctx.sql(q)["signal"].astype("int64")
'''


def test_loader_validation() -> None:
    print("[1] 加载与校验（bad_args）")
    expect_bad("缺 CONFIG", lambda: loads("x = 1", "t"), "CONFIG")
    expect_bad("CONFIG 缺必填键",
               lambda: loads('CONFIG = {"name": "a"}', "t"), "缺少必填键")
    expect_bad("freq 非法",
               lambda: loads('CONFIG={"name":"a","freq":"7min","universe":[],"period":["1","2"]}', "t"),
               "freq 非法")
    expect_bad("period 形状错",
               lambda: loads('CONFIG={"name":"a","freq":"day","universe":[],"period":["1"]}', "t"),
               "period")
    expect_bad("语法错误", lambda: loads("def signals(ctx:\n  pass", "t"), "语法错误")
    expect_bad("无 signals 函数", lambda: loads('CONFIG={"name":"a","freq":"day","universe":[],"period":["1","2"]}', "t"),
               "signals")
    expect_bad("白名单外名字（open 不可用）",
               lambda: loads(
                   'CONFIG={"name":"a","freq":"day","universe":[],"period":["1","2"]}\n'
                   'f = open("/etc/passwd")\ndef signals(ctx): return ctx.bars()["close"]*0', "t"),
               "不可用的名字")
    ok("合法策略可加载（含 sha256 指纹）",
       loads(MA_CROSS).sha256 and len(loads(MA_CROSS).sha256) == 64)
    # 文件版 + 指纹可复现
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_tmp_strat.py")
    with open(p, "w", encoding="utf-8") as f:
        f.write(MA_CROSS)
    try:
        a, b = load(p), load(p)
        ok("load(path) 两次指纹一致", a.sha256 == b.sha256)
    finally:
        os.remove(p)


def test_signal_contract() -> None:
    print("[2] 信号契约与边沿触发")
    bars = synth_bars()
    out = run(loads(MA_CROSS), bars)
    ok("输出列齐（ts_code/time/signal/action/note）",
       list(out.columns) == ["ts_code", "time", "signal", "action", "note"])
    edges = out[(out.action == "buy") | (out.action == "sell")]
    sig = out["signal"]
    expect_buy = int(((sig == 1) & (sig.shift(1).fillna(0) == 0)).sum())
    expect_sell = int(((sig == 0) & (sig.shift(1).fillna(0) == 1)).sum())
    ok("buy/sell 边沿数与信号跳变一致",
       int((out.action == "buy").sum()) == expect_buy
       and int((out.action == "sell").sum()) == expect_sell)
    ok("非跳变处为 hold", len(edges) == expect_buy + expect_sell)

    bad_len = '''
CONFIG={"name":"x","freq":"day","universe":[],"period":["1","2"]}
def signals(ctx): return ctx.bars()["close"].head(5) * 0
'''
    expect_bad("信号长度不匹配 → bad_args", lambda: run(loads(bad_len), bars), "长度")

    bad_nan = '''
CONFIG={"name":"x","freq":"day","universe":[],"period":["1","2"]}
def signals(ctx): return ctx.bars()["close"] * 0  # 全 0 但含有效值
'''
    nan_src = '''
CONFIG={"name":"x","freq":"day","universe":[],"period":["1","2"]}
def signals(ctx):
    s = ctx.bars()["close"] * float("nan")
    return s
'''
    expect_bad("信号含 NaN → bad_args", lambda: run(loads(nan_src), bars), "NaN")

    neg_src = '''
CONFIG={"name":"x","freq":"day","universe":[],"period":["1","2"]}
def signals(ctx): return (ctx.bars()["close"] > 0).astype(int) * -1
'''
    expect_bad("做空信号 -1 一期不支持 → bad_args",
               lambda: run(loads(neg_src), bars), "值域")


# 多标的用例:两标的同时间轴,signal=标的内后半段置 1 → 各有一个 0→1 边沿。
# 整列 shift(修复前)会让第二标的的首行继承第一标的末行的 1 → 幻影 sell。
EDGE2 = '''
CONFIG={"name":"x","freq":"day","universe":[],"period":["1","2"]}
def signals(ctx):
    b = ctx.bars()
    half = b.groupby("ts_code")["time"].transform("size") // 2
    pos = b.groupby("ts_code").cumcount()
    return (pos >= half).astype(int)
'''


def test_multi_code_edges() -> None:
    print("[2b] 多标的边沿分组（P0-6 回归）")
    a, b = synth_bars(6, seed=7), synth_bars(6, seed=11)
    b["ts_code"] = "000002.SZ"
    out = run(loads(EDGE2), pd.concat([a, b], ignore_index=True))
    n_buy, n_sell = int((out.action == "buy").sum()), int((out.action == "sell").sum())
    ok("多标的:各标的独立边沿（无跨标的幻影单）", n_buy == 2 and n_sell == 0,
       f"buy={n_buy} sell={n_sell}(修复前会出现幻影 sell)")


def test_lookahead() -> None:
    print("[3] 防前视（验收①：改写未来 → 前段信号逐位不变）")
    bars = synth_bars()
    cut = 300
    tampered = bars.copy()
    # 篡改 cut 之后的收盘价（大幅 + 抖动，模拟"未来变了"）
    tampered.loc[cut:, "close"] = bars.loc[cut:, "close"].values * 10 + 5000

    s1 = run(loads(MA_CROSS), bars)
    s2 = run(loads(MA_CROSS), tampered)
    same = s1["signal"].iloc[:cut].equals(s2["signal"].iloc[:cut])
    ok(f"合法策略（rolling 向后窗）：前 {cut} 根信号逐位不变", same)

    l1 = run(loads(LOOKAHEAD), bars)
    l2 = run(loads(LOOKAHEAD), tampered)
    differs = not l1["signal"].iloc[:cut].equals(l2["signal"].iloc[:cut])
    ok("反例：故意前视（全样本均值）的策略被该测试抓住", differs,
       "若此条失败说明测试本身无效")


def test_sql_parity() -> None:
    print("[4] ctx.sql 向量化与 pandas 对拍")
    bars = synth_bars(400)
    sql_out = run(loads(SQL_CROSS), bars)
    ref = run(loads(MA_CROSS), bars)
    ok("SQL 窗口函数与 pandas rolling 信号一致",
       sql_out["signal"].equals(ref["signal"]))
    # 2026-10-01 全项目 review #68：原为 `ok("ctx 零业务库连接（:memory:）", True, "")`
    # —— 条件写死 True，不测任何东西，给人"已测"的错觉。
    # 改成**源码级真检查**，但断言要精确：2026-09-28 直连改造后 ctx 在 `_ind_sql` 模式
    # **有意**挂 fin/ind（attach_fin/attach_ind，供 fin_sql 视图取财报与指标），
    # 真正不该出现的是**行情业务库 biz/pools 的挂载**（那会破坏「ctx 只吃物化输入」的分层，
    # 也让策略信号绕过数据源期物化而直接读到全量行情）。
    from pathlib import Path as _P
    _src = (_P(__file__).resolve().parent.parent / "ctx.py").read_text(encoding="utf-8")
    _bad = [t for t in ("attach_biz", "attach_pools", 'AS biz (', "AS pool (")
            if t in _src]
    ok("ctx 不挂行情业务库（源码级：无 attach_biz/attach_pools）",
       not _bad, f"ctx.py 出现: {_bad}")


def test_perf_single() -> None:
    print("[5] 性能（验收②：单标的 17 年 < 1s，真实数据短连接）")
    import duckdb
    try:
        # 2026-09-28 起:业务层 = ducklake(minute_v2.duckdb 已退役)
        con = duckdb.connect()
        con.execute("LOAD ducklake")
        con.execute("LOAD sqlite")
        con.execute("ATTACH 'ducklake:sqlite:E:/A-data/ducklake/catalog.db' "
                    "AS bizck (DATA_PATH 'E:/A-data/ducklake/data', READ_ONLY)")
        df = con.execute(
            "SELECT ts_code, trade_date AS time, open, high, low, close, vol, amount "
            "FROM bizck.day_adj WHERE ts_code='600519.SH' ORDER BY trade_date").df()
        con.close()
    except Exception as e:  # noqa: BLE001
        ok("读取真实日线（库不可用则跳过）", False, f"跳过：{e}")
        return
    n = len(df)
    src = MA_CROSS.replace('"period": ["20200101", "20240101"]',
                            f'"period": ["{df.time.min():%Y%m%d}", "{df.time.max():%Y%m%d}"]')
    t0 = time.perf_counter()
    out = run(loads(src), df)
    dt = time.perf_counter() - t0
    ok(f"单标的 {n} 根 day（约 {(df.time.max() - df.time.min()).days // 365} 年）信号耗时 {dt:.3f}s < 1s",
       dt < 1.0 and len(out) == n, f"rows={n} dt={dt:.3f}s")


def test_perf_full_market() -> None:
    print("[6] 性能（验收③：全市场 30min ≈ 22s 量级 —— run_to_parquet 零中转，--full 才跑）")
    if "--full" not in sys.argv:
        global SKIP
        SKIP += 1
        print("  SKIP（加 --full 运行；预期内快照 30~40s + 信号 20~30s）")
        print("        ⚠ 门禁「策略层测试」不传 --full ⇒ 本判据在门禁里**不执行**（只能手工 --full 跑）")
        return
    import shutil
    import tempfile

    import duckdb

    tmp = tempfile.mkdtemp(prefix="strat_snap_")
    snap = os.path.join(tmp, "bars_30min.parquet")
    dec = os.path.join(tmp, "decisions.parquet")
    try:
        # 快照生成（方案 §4.4：一次性导出，回测只读快照）
        t0 = time.perf_counter()
        # 2026-09-28 起:业务层 = ducklake(minute_v2.duckdb 已退役)
        con = duckdb.connect()
        con.execute("LOAD ducklake")
        con.execute("LOAD sqlite")
        con.execute("ATTACH 'ducklake:sqlite:E:/A-data/ducklake/catalog.db' "
                    "AS bizck (DATA_PATH 'E:/A-data/ducklake/data', READ_ONLY)")
        con.execute("PRAGMA memory_limit='4GB'")     # AGENTS.md 硬约束 8：测试脚本 4GB 级起步
        con.execute("PRAGMA threads=4")
        con.execute(f"PRAGMA temp_directory='{tmp}'")
        con.execute(
            f"COPY (SELECT ts_code, trade_time AS time, open, high, low, close, vol, amount "
            f"FROM bizck.minute_30_adj ORDER BY ts_code, trade_time) TO '{snap.replace(chr(92), '/')}' "
            f"(FORMAT PARQUET)")
        con.close()
        t_snap = time.perf_counter() - t0

        # 全量零中转：信号 SQL + lag 边沿 + COPY，一条语句落决策序列 parquet
        src = '''
CONFIG = {"name": "full_ma", "freq": "30min", "universe": [], "period": ["", ""],
          "params": {"fast": 20, "slow": 60}}
def signals(ctx):
    f, s = CONFIG["params"]["fast"], CONFIG["params"]["slow"]
    return ctx.sql_signal(f"""
      SELECT ts_code, time, CASE WHEN mf > ms THEN 1 ELSE 0 END AS signal FROM (
        SELECT ts_code, time,
          avg(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN {f-1} PRECEDING AND CURRENT ROW) AS mf,
          avg(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN {s-1} PRECEDING AND CURRENT ROW) AS ms
        FROM bars)
    """)
'''
        t0 = time.perf_counter()
        info = run_to_parquet(loads(src), snap, dec)
        dt = info["seconds"]

        # 正确性抽查：决策行数 == 信号行数；买卖边沿互斥
        chk = duckdb.connect(read_only=False)
        r = chk.execute(
            f"SELECT count(*) n, count(*) FILTER (WHERE action='buy') b, "
            f"count(*) FILTER (WHERE action='sell') s "
            f"FROM read_parquet('{dec.replace(chr(92), '/')}')").fetchone()
        chk.close()

        print(f"       快照生成 {t_snap:.1f}s（一次性，不计入信号耗时）")
        print("       口径说明：21.74s 是 *count-only* 窗口（不物化输出）；"
              "端到端需付 1.17 亿行输出物化（写 parquet ≈ 与转 pandas 同量级）")
        print("       历史实测对照：pandas 链路 62.2s / DataFrame 中转 106.6s / "
              "count-only 窗口 21.74s")
        ok(f"全市场 30min 零中转（信号+边沿+落盘 1.17 亿行）{dt:.1f}s，端到端 < 90s",
           0 < dt < 90, f"dt={dt:.1f}s rows={info['rows']:,}")
        ok("零中转不劣于 pandas 链路（62.2s）", dt <= 62.2 + 5,
           f"{dt:.1f}s vs pandas 62.2s")
        ok(f"决策序列落 parquet 行数对齐（{info['rows']:,}），含 buy/sell 边沿",
           info["rows"] == r[0] and r[1] > 0 and r[2] > 0, f"rows={r}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_params_override() -> None:
    print("[7] 参数覆盖（params_override：调参不改文件；未知键 bad_args）")
    st = loads(MA_CROSS)
    applied = apply_params_override(st, {"fast": 10})
    ok("合法覆盖写回 CONFIG 本体并返回生效集",
       st.config["params"]["fast"] == 10 and applied == {"fast": 10},
       f"params={st.config['params']}")
    ok("空覆盖 no-op（None/{}）",
       apply_params_override(st, None) == {} and apply_params_override(st, {}) == {})
    expect_bad("未知键 → bad_args（防拼错静默失效）",
               lambda: apply_params_override(loads(MA_CROSS), {"Fast": 10}), "未声明")
    expect_bad("非 dict → bad_args",
               lambda: apply_params_override(loads(MA_CROSS), ["fast"]), "dict")

    # 官方 run 兼容回归：B2 day_min 覆盖集必须仍在已声明键内
    # （2026-09-27 把 stop_touch/partial_touch 从 .get 隐式默认补入 params）
    ex = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "examples", "ashare", "b2_managed.py")
    b2 = load(ex)
    applied2 = apply_params_override(b2, {"stop_touch": "day", "partial_touch": "min"})
    ok("B2 day_min 官方覆盖集可用（stop_touch/partial_touch 已声明为默认值）",
       applied2 == {"stop_touch": "day", "partial_touch": "min"},
       f"applied={applied2}")


def main() -> int:
    test_loader_validation()
    test_signal_contract()
    test_multi_code_edges()
    test_lookahead()
    test_sql_parity()
    test_perf_single()
    test_perf_full_market()
    test_params_override()
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}（{PASS} 通过 / {FAIL} 失败）")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
