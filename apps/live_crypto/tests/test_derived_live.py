# -*- coding: utf-8 -*-
r"""实盘派生指标列（`lsr_last` / `oi_last`）—— 装配口径 + 数据源对拍闸（`DEF-20261129-02`）。

跑法：`%PY% apps\live_crypto\tests\test_derived_live.py`（离线，秒级~十几秒）

## 钉的是什么

| 段 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| A | 列解析：`funding_<N>d` 与 `lsr_last`/`oi_last` 都收，未知列仍抛；`funding_cols_of` 收到指标列**仍抛** | 让 `derived_cols_of` 把未知列当合法 ⇒ A2 红 |
| B | 装配**逐位等于 DuckDB 引擎口径**（`time_bucket` + 桶内 `arg_max` + 等值 join） | 把桶内改成 `arg_min`/首条 ⇒ B1 红；给"缺桶"做前填 ⇒ B3 红 |
| C | 数据面：seed 读入 / REST 增量 / 30 天窗内 seed 缺失必须抛 | 把 C3 的 fail-closed 改成空表放行 ⇒ C3 红 |
| D | 统一入口：资金费-only **逐位不变**；指标列覆盖率不足必须抛 | 去掉覆盖率判据 ⇒ D4 红 |
| E | **G4b**：seed 与 lake 一致 ⇒ 过；seed 偏移 ≥1% ⇒ `derived_diff` 且 `--force` 不越；seed 缺/陈旧 ⇒ 判红 | 把 G4b 从 gates 里删掉 ⇒ E2 红；把 force 放行 ⇒ E2b 红 |
| F | 回归：未声明指标列的策略 ⇒ G4b **skipped**，不改变可部署性（r5e 这类 funding-only 不受影响） | 让 G4b 对无指标列也真跑/判红 ⇒ F1 红 |

⚠️ B 段用的是**真 DuckDB**（不是"再写一遍同样的 python"）：`time_bucket`+`arg_max` 是引擎
`apps\strategy\sources.py` 里那句 SQL 的原语，用它当 oracle 才能证明"逐位复刻"不是自说自话。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")      # type: ignore[union-attr]
    except Exception:                                           # noqa: BLE001
        pass

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "apps"))

import numpy as np                                              # noqa: E402
import pandas as pd                                             # noqa: E402

from live_crypto import deploy as dep                           # noqa: E402
from live_crypto import magic as M                              # noqa: E402

PASS = FAIL = 0
SPAN_MIN = 15
BAR_MS = SPAN_MIN * 60_000
SYMS = ["AAAUSDT", "BBBUSDT"]
T0 = pd.Timestamp("2026-01-01 00:00:00")
NBARS = 2400                     # 25 天 × 96 根/天


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def make_bars(n: int = NBARS, syms=None) -> pd.DataFrame:
    syms = syms or SYMS
    rows = []
    for sym in syms:
        for k in range(n):
            px = 100.0 + 0.01 * (k % 500)
            rows.append({"ts_code": sym, "time": T0 + pd.Timedelta(milliseconds=k * BAR_MS),
                         "open": px, "high": px * 1.001, "low": px * 0.999, "close": px,
                         "vol": 10.0, "amount": 1000.0})
    return pd.DataFrame(rows)


def make_samples(syms=None, n_bars: int = NBARS, *, every_min: int = 5,
                 gap_min: tuple[int, int] | None = None) -> pd.DataFrame:
    """5m 采样：覆盖 bars 全窗口（`gap_min` 给一段时间区间，整段不采样 ⇒ 造真实的缺桶）。"""
    syms = syms or SYMS
    rows = []
    total_min = n_bars * SPAN_MIN
    for si, sym in enumerate(syms):
        k = 0
        for m in range(0, total_min, every_min):
            k += 1
            if gap_min and gap_min[0] <= m < gap_min[1]:
                continue
            rows.append({"symbol": sym,
                         "ts": T0 + pd.Timedelta(minutes=m),
                         "lsr": 1.0 + 0.001 * k + 0.01 * si,
                         "oi": 1000.0 + 3.0 * k + 7.0 * si})
    return pd.DataFrame(rows)


def oracle(df_bars: pd.DataFrame, samples: pd.DataFrame) -> pd.DataFrame:
    """**引擎原语**（DuckDB `time_bucket` + `arg_max`）算参考值 —— 与 sources.py 同形状。"""
    import duckdb                                               # noqa: PLC0415

    con = duckdb.connect()
    try:
        con.register("s", samples[["symbol", "ts", "lsr", "oi"]])
        con.register("b", df_bars[["ts_code", "time"]])
        q = f"""
        WITH lsr_c AS (
          SELECT symbol, CAST(time_bucket(INTERVAL '{SPAN_MIN} minutes', ts) AS TIMESTAMP) AS bar_ts,
                 arg_max(lsr, ts) AS lsr_last
          FROM s WHERE lsr IS NOT NULL GROUP BY 1, 2
        ), oi_c AS (
          SELECT symbol, CAST(time_bucket(INTERVAL '{SPAN_MIN} minutes', ts) AS TIMESTAMP) AS bar_ts,
                 arg_max(oi, ts) AS oi_last
          FROM s WHERE oi IS NOT NULL GROUP BY 1, 2
        )
        SELECT b.ts_code, b.time, l.lsr_last, o.oi_last
        FROM b
        LEFT JOIN lsr_c l ON l.bar_ts = b.time AND l.symbol = b.ts_code
        LEFT JOIN oi_c  o ON o.bar_ts = b.time AND o.symbol = b.ts_code
        ORDER BY b.ts_code, b.time
        """
        return con.execute(q).df()
    finally:
        con.close()


# ─────────────────────────── A 列解析 ───────────────────────────
def seg_a() -> None:
    print("\n== A 派生列解析（funding + 指标；未知列仍抛）==")
    f, m = M.derived_cols_of({"crypto_columns": ["funding_3d", "lsr_last", "oi_last"]})
    ok("A1 三类列都收", f == {"funding_3d": 3} and m == {"lsr_last": True, "oi_last": True}, (f, m))
    for bad in ("qv_pct", "age_bars", "funding_last"):
        try:
            M.derived_cols_of({"crypto_columns": [bad]})
            ok(f"A2 未知列 {bad} 必须抛", False, "no-raise")
        except M.FundingUnavailable:
            ok(f"A2 未知列 {bad} 必须抛", True)
    # 🔴 2026-12-07：`top_lsr_last` / `qv20` / `taker_buy_ratio` 已实现（数据面补齐）
    #    ⇒ 不再属于"未知列"。这条从「必须抛」改成「必须收下」——**收下也是判据**：
    #    静默丢列与静默缺列是同一类失效（策略带着不存在的输入跑）。
    _f2, _m2 = M.derived_cols_of(
        {"crypto_columns": ["top_lsr_last", "qv20", "taker_buy_ratio"]})
    ok("A2b 已实现的三列：声明即收（不抛、不静默丢）",
       _f2 == {} and _m2 == {"top_lsr_last": True, "qv20": True, "taker_buy_ratio": True},
       (_f2, _m2))
    try:
        M.funding_cols_of({"crypto_columns": ["lsr_last"]})
        ok("A3 funding_cols_of 收到指标列仍抛（不许返回半个答案）", False, "no-raise")
    except M.FundingUnavailable:
        ok("A3 funding_cols_of 收到指标列仍抛（不许返回半个答案）", True)
    ok("A4 未声明 ⇒ 两空", M.derived_cols_of({}) == ({}, {}), M.derived_cols_of({}))


# ─────────────────── B 装配 vs DuckDB 引擎口径 ───────────────────
def seg_b() -> None:
    print("\n== B 装配逐位等于 DuckDB 引擎口径（time_bucket + arg_max）==")
    bars = make_bars(120)
    samples = make_samples(n_bars=120, every_min=5, gap_min=(150, 210))
    got = M.attach_metrics_cols(bars, samples=samples, span_minutes=SPAN_MIN)
    ref = oracle(bars, samples)
    ok("B1 行数/顺序一致", len(got) == len(ref), (len(got), len(ref)))
    for col, refcol in (("lsr_last", "lsr_last"), ("oi_last", "oi_last")):
        a = got[col].to_numpy(dtype=float)
        b = ref[refcol].to_numpy(dtype=float)
        same_nan = np.array_equal(np.isnan(a), np.isnan(b))
        both = ~np.isnan(a)
        max_abs = 0.0 if not both.any() else float(np.max(np.abs(a[both] - b[both])))
        ok(f"B1 {col} 逐位相等（NULL 位置也一致）", same_nan and max_abs == 0.0,
           f"nan_same={same_nan} max_abs={max_abs}")
    n_null = int(got["lsr_last"].isna().sum())
    ok("B2 缺桶保留为 NULL（不插值、不前填）", n_null > 0, f"null_rows={n_null}")

    # 反向控制：桶内改成"首条"（arg_min）⇒ 必须与引擎口径不一致（证明本段真的在比桶内取值）
    con_bad = samples.copy()
    ref_min = con_bad.groupby(["symbol", pd.Grouper(key="ts", freq=f"{SPAN_MIN}min")]).agg(
        lsr_first=("lsr", "first")).reset_index().rename(columns={"ts": "bar_ts"})
    merged = got.merge(ref_min, left_on=["ts_code", "time"],
                       right_on=["symbol", "bar_ts"], how="left")
    n_same_first = int(((merged["lsr_last"] - merged["lsr_first"]).abs() < 1e-12).sum())
    ok("B3 反向控制：取桶内首条会与 arg_max 不同（判据不是恒绿）",
       n_same_first < int(got["lsr_last"].notna().sum()), f"same={n_same_first}")

    # 边界：桶边界上的采样只能落在自己的桶（12:15 的样本不许改 12:00 那根 bar）
    one = make_bars(2, syms=["AAAUSDT"])
    one.loc[:, "time"] = [pd.Timestamp("2026-01-01 12:00:00"), pd.Timestamp("2026-01-01 12:15:00")]
    edge = pd.DataFrame({"symbol": ["AAAUSDT", "AAAUSDT"],
                         "ts": [pd.Timestamp("2026-01-01 12:03:00"),
                                pd.Timestamp("2026-01-01 12:15:00")],
                         "lsr": [1.0, 9.0], "oi": [100.0, 900.0]})
    got_e = M.attach_metrics_cols(one, samples=edge, span_minutes=SPAN_MIN)
    ok("B4 12:00 那根只吃 12:03 的样本（12:15 的属于下一桶）",
       float(got_e.loc[0, "lsr_last"]) == 1.0 and float(got_e.loc[1, "lsr_last"]) == 9.0,
       got_e[["time", "lsr_last"]].to_dict("records"))
    # 符号隔离
    ok("B5 符号隔离（AAA 的样本不会落到 BBB）",
       got[got["ts_code"] == "BBBUSDT"]["lsr_last"].notna().sum() > 0)


# ─────────────────────── C 数据面（seed + REST） ───────────────────────
def seg_c(tmp: Path) -> None:
    print("\n== C 数据面：seed / REST 增量 / 30 天窗 fail-closed ==")
    now = pd.Timestamp("2026-02-01 00:00:00")
    st = tmp / "c1"
    st.mkdir(parents=True, exist_ok=True)
    seed = make_samples(every_min=5)
    seed.to_parquet(M.metrics_seed_path(st), index=False)
    got = M.metrics_series(symbols=SYMS, need_lo_s=int(now.timestamp()) - 26 * 86400,
                           need_hi_s=int(now.timestamp()) - 1 * 86400,
                           state_dir=st, now_s=int(now.timestamp()), allow_rest=False)
    ok("C1 seed 读入（REST 关）", got["meta"]["seed_present"] and got["meta"]["rows"] > 0,
       got["meta"])

    st2 = tmp / "c2"
    st2.mkdir(parents=True, exist_ok=True)
    seed.head(300).to_parquet(M.metrics_seed_path(st2), index=False)
    calls: list = []

    def fake_fetch(sym: str, kind: str, start_ms: int, end_ms: int) -> list:
        calls.append((sym, kind, start_ms, end_ms))
        key = "sumOpenInterest" if kind == "oi" else "longShortRatio"
        out, t = [], (int(start_ms) // 300_000) * 300_000
        while t <= int(end_ms) and len(out) < 20:
            out.append({"symbol": sym, "timestamp": t, key: 5.0})
            t += 300_000
        return out

    hi = int(seed["ts"].max().timestamp()) + 600
    got2 = M.metrics_series(symbols=SYMS, need_lo_s=int(seed["ts"].min().timestamp()),
                            need_hi_s=hi, state_dir=st2, now_s=hi,
                            fetch=fake_fetch, allow_rest=True, workers=1)
    ok("C2 REST 增量被拉取并合并", got2["meta"]["rest_rows"] > 0 and len(calls) >= 2,
       f"rest_rows={got2['meta']['rest_rows']} calls={len(calls)}")
    n_calls = len(calls)
    M.metrics_series(symbols=SYMS, need_lo_s=int(seed["ts"].min().timestamp()),
                     need_hi_s=hi, state_dir=st2, now_s=hi + 5,
                     fetch=fake_fetch, allow_rest=True, workers=1)
    ok("C2b min_gap 内不重复打源（防每轮空打）", len(calls) == n_calls, f"第二次也打了：{len(calls)}")

    st3 = tmp / "c3"
    try:
        M.metrics_series(symbols=SYMS, need_lo_s=int(now.timestamp()) - 60 * 86400,
                         need_hi_s=int(now.timestamp()), state_dir=st3,
                         now_s=int(now.timestamp()), allow_rest=True, fetch=lambda *a: [])
        ok("C3 窗口早于 30 天且无 seed ⇒ 必须抛", False, "no-raise")
    except M.MetricsUnavailable as e:
        ok("C3 窗口早于 30 天且无 seed ⇒ 必须抛", "seed" in str(e), str(e)[:120])

    st4 = tmp / "c4"
    st4.mkdir(parents=True, exist_ok=True)
    seed[seed["symbol"] == "AAAUSDT"].head(50).to_parquet(M.metrics_seed_path(st4), index=False)
    got4 = M.metrics_series(symbols=["AAAUSDT", "ZZZUSDT"],
                            need_lo_s=int(seed["ts"].min().timestamp()),
                            need_hi_s=int(seed["ts"].max().timestamp()),
                            state_dir=st4, now_s=int(seed["ts"].max().timestamp()) + 600,
                            allow_rest=False)
    ok("C4 未知符号进 missing_symbols（不当成 NULL 静默放过）",
       "ZZZUSDT" in got4["meta"]["missing_symbols"], got4["meta"]["missing_symbols"])


# ─────────────────────── D 统一入口（funding + metrics） ───────────────────────
def seg_d(tmp: Path) -> None:
    print("\n== D 统一入口：资金费-only 逐位不变；指标覆盖率不足必须抛 ==")
    bars = make_bars(200)
    days = {"funding_3d": 3}
    st = tmp / "d1"
    st.mkdir(parents=True, exist_ok=True)
    st_old = tmp / "d1_old"
    st_old.mkdir(parents=True, exist_ok=True)

    def fake_funding(sym: str, start_ms: int, end_ms: int) -> list:
        out, t = [], (int(start_ms) // (8 * 3600 * 1000)) * 8 * 3600 * 1000
        while t <= int(end_ms):
            out.append({"symbol": sym, "fundingTime": t, "fundingRate": "0.0001"})
            t += 8 * 3600 * 1000
        return out

    now_ms = int((T0 + pd.Timedelta(days=30)).timestamp() * 1000)
    spec_f = {"symbols": SYMS, "bar_ms": BAR_MS, "crypto_columns": ["funding_3d"]}
    got, _info = M.attach_funding_for_round(bars, spec=spec_f, state_dir=st,
                                            now_ms=now_ms, fetch=fake_funding)
    old, _old_info = M._attach_funding_for_round(bars, spec=spec_f, state_dir=st_old,
                                                 now_ms=now_ms, days_by_col=days,
                                                 fetch=fake_funding)
    ok("D1 资金费-only：列集合 = bars + funding_3d（没有多出指标列）",
       list(got.columns) == list(bars.columns) + ["funding_3d"], list(got.columns))
    same = all(np.array_equal(got[c].to_numpy(dtype=float), old[c].to_numpy(dtype=float),
                              equal_nan=True)
               for c in got.columns if c == "funding_3d")
    ok("D1b 资金费-only：与重构前的实现逐位一致", same, "mismatch")

    st2 = tmp / "d2"
    st2.mkdir(parents=True, exist_ok=True)
    make_samples(n_bars=200).to_parquet(M.metrics_seed_path(st2), index=False)
    got2, info2 = M.attach_funding_for_round(
        bars, spec={"symbols": SYMS, "bar_ms": BAR_MS,
                    "crypto_columns": ["lsr_last", "oi_last"]},
        state_dir=st2, now_ms=int((T0 + pd.Timedelta(days=30)).timestamp() * 1000),
        metrics_fetch=lambda *a: [])
    ok("D2 指标列装配成功且被记录", {"lsr_last", "oi_last"} <= set(got2.columns)
       and info2["metrics"]["columns"]["lsr_last"]["coverage"] > 0.99,
       info2.get("metrics", {}).get("columns"))

    # 覆盖不足：seed 只覆盖前 20%（其余桶无样本）
    st3 = tmp / "d3"
    st3.mkdir(parents=True, exist_ok=True)
    part = make_samples(n_bars=200)
    cut = part["ts"] < T0 + pd.Timedelta(minutes=SPAN_MIN * 40)
    part[cut].to_parquet(M.metrics_seed_path(st3), index=False)
    try:
        M.attach_funding_for_round(
            bars, spec={"symbols": SYMS, "bar_ms": BAR_MS, "crypto_columns": ["lsr_last"]},
            state_dir=st3, now_ms=int((T0 + pd.Timedelta(days=30)).timestamp() * 1000),
            metrics_fetch=lambda *a: [])
        ok("D3 覆盖率 20% ⇒ 必须抛（fail-closed）", False, "no-raise")
    except M.MetricsUnavailable as e:
        ok("D3 覆盖率 20% ⇒ 必须抛（fail-closed）", "覆盖" in str(e), str(e)[:120])


# ─────────────────────── E G4b 数据源对拍闸 ───────────────────────
STRAT = '''# -*- coding: utf-8 -*-
CONFIG = {
    "name": "t_derived",
    "market": "crypto",
    "bars": "crypto:15m",
    "freq": "15min",
    "period": ["20240101", "20260101"],
    "funding": "live",
    "crypto_columns": ["lsr_last", "oi_last"],
    "universe": ["crypto:AAAUSDT,BBBUSDT"],
    "params": {},
}
REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    sql = """
    SELECT ts_code, time, 1 AS signal,
           (lsr_last + oi_last / 1000.0) * 0.1 AS weight, -1000.0 AS prio
    FROM bars WHERE lsr_last IS NOT NULL
    """
    return ctx.sql_signal(sql)
'''

STRAT_FUNDING = '''# -*- coding: utf-8 -*-
CONFIG = {
    "name": "t_plain",
    "market": "crypto",
    "bars": "crypto:15m",
    "freq": "15min",
    "period": ["20240101", "20260101"],
    "universe": ["crypto:AAAUSDT,BBBUSDT"],
    "params": {},
}
REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    sql = """
    SELECT ts_code, time, 1 AS signal, 0.05 AS weight, -1000.0 AS prio
    FROM bars
    """
    return ctx.sql_signal(sql)
'''


def seg_e(tmp: Path) -> None:
    print("\n== E G4b：部署源 vs lake（值级 + 目标级；--force 不越）==")
    import shutil                                               # noqa: PLC0415

    bars = make_bars(600)
    seed = make_samples(n_bars=600)
    st = tmp / "e"
    st.mkdir(parents=True, exist_ok=True)
    strat = st / "t_derived.py"
    strat.write_text(STRAT, encoding="utf-8")
    spec = {"name": "t_derived", "symbols": SYMS, "interval": "15m", "bar_ms": BAR_MS,
            "crypto_columns": ["lsr_last", "oi_last"], "params": {}, "market": "crypto",
            "mode": "target_weight", "path": str(strat)}
    orig = dep.load_metrics_lake
    dep.load_metrics_lake = lambda syms, lo, hi, lake="crypto": (seed.copy(), "fixture A 路")

    try:
        # E1：seed == lake ⇒ 过
        seed.to_parquet(M.metrics_seed_path(st), index=False)
        g1 = dep.gate_derived_source(bars, strat, spec=spec, work_dir=st / "w1",
                                     state_dir=st, offsets=[0, 40])
        ok("E1 seed 与 lake 一致 ⇒ ok", g1.get("ok") is True, g1.get("detail"))
        ok("E1b 值级：无不一致/无缺行",
           all(v["n_diff"] == 0 and v["n_missing_in_deploy"] == 0
               for v in g1["columns"].values()), g1.get("columns"))
        ok("E1c 目标级：确实跑出了非零目标", int(g1.get("n_signal") or 0) > 0, g1.get("n_signal"))

        # E2：注入 2% 偏移 ⇒ 必须判红
        bad = seed.copy()
        bad["oi"] = bad["oi"] * 1.02
        bad.to_parquet(M.metrics_seed_path(st), index=False)
        g2 = dep.gate_derived_source(bars, strat, spec=spec, work_dir=st / "w2",
                                     state_dir=st, offsets=[0, 40])
        ok("E2 偏移 2% ⇒ ok=False", g2.get("ok") is False, g2.get("state"))
        ok('E2b state="derived_diff"', g2.get("state") == "derived_diff", g2.get("state"))
        ok("E2c 值级点名 oi_last 不一致", g2["columns"]["oi_last"]["n_diff"] > 0,
           g2["columns"]["oi_last"])
        ok("E2d 目标级也炸（目标随值变）", int(g2.get("n_target_diff") or 0) > 0,
           g2.get("n_target_diff"))
        # E2e：真过 build_plan 且 --force 不越
        plan = dep.build_plan(strat, force=True, bars_df=bars, cache_bars=240,
                              long_bars=480, work_dir=st, state_dir=st,
                              report_root=st, metrics_fetch=lambda *a: [])
        ok("E2e --force 不越 G4b（拒部署）",
           plan["allowed"] is False and "G4b 派生列数据源对拍" in plan["blocked_by"],
           plan.get("blocked_by"))

        # E3：seed 缺失 ⇒ nodata（判不了 ≠ 通过）
        M.metrics_seed_path(st).unlink()
        g3 = dep.gate_derived_source(bars, strat, spec=spec, work_dir=st / "w3",
                                     state_dir=st, offsets=[0])
        ok("E3 缺 seed ⇒ nodata", g3.get("ok") is False and g3.get("state") == "nodata",
           g3.get("state"))

        # E4：未声明指标列 ⇒ skipped（不适用 ≠ 通过，但也不阻断）
        g4 = dep.gate_derived_source(bars, strat,
                                     spec={**spec, "crypto_columns": ["funding_3d"]},
                                     work_dir=st / "w4", state_dir=st, offsets=[0])
        ok("E4 未声明指标列 ⇒ skipped", g4.get("ok") is True and g4.get("state") == "skipped",
           g4.get("state"))

        # E5：seed 陈旧（只覆盖前 3 天）⇒ 部署源缺桶 ⇒ 判红
        half = seed[seed["ts"] < T0 + pd.Timedelta(days=3)]
        half.to_parquet(M.metrics_seed_path(st), index=False)
        g5 = dep.gate_derived_source(bars, strat, spec=spec, work_dir=st / "w5",
                                     state_dir=st, offsets=[0])
        ok("E5 seed 陈旧 ⇒ 部署源缺桶判红",
           g5.get("ok") is False and g5["columns"]["lsr_last"]["n_missing_in_deploy"] > 0,
           g5["columns"]["lsr_last"])

        # F：funding-only 策略 ⇒ G4b skipped，不改变可部署性
        strat_f = st / "t_funding.py"
        strat_f.write_text(STRAT_FUNDING, encoding="utf-8")
        plan_f = dep.build_plan(strat_f, force=True, bars_df=bars, cache_bars=240,
                                long_bars=480, work_dir=st, state_dir=st,
                                report_root=st, metrics_fetch=lambda *a: [])
        g4b = [g for g in plan_f["gates"] if g["id"] == "G4b 派生列数据源对拍"]
        ok("F1 funding-only：G4b 存在但 skipped", len(g4b) == 1
           and g4b[0].get("state") == "skipped", g4b)
        ok("F1b funding-only：G4b 不在 blocked_by 里",
           "G4b 派生列数据源对拍" not in plan_f["blocked_by"], plan_f.get("blocked_by"))

        # G：研究侧窗口远短于部署缓存窗口 ⇒ 必须给 `short` 结论，**不许抛栈**
        #    （2026-12-01 实测：2000 根 bars vs cache_bars 42240 ⇒ 空 frame ⇒
        #     `groupby.size().min()` 是 NaN ⇒ `int(NaN)` 崩在闸门里）
        try:
            g_short = dep.gate_parity(bars, strat, cache_bars=100_000,
                                      long_bars=200_000, work_dir=st / "wg")
            ok("G1 短窗口 ⇒ state=short（不抛栈）",
               g_short.get("ok") is False and g_short.get("state") == "short",
               g_short.get("state"))
        except Exception as e:                                  # noqa: BLE001
            ok("G1 短窗口 ⇒ state=short（不抛栈）", False, f"{type(e).__name__}: {e}")
    finally:
        dep.load_metrics_lake = orig
        shutil.rmtree(st, ignore_errors=True)


def main() -> int:
    print("=" * 78)
    print("lsr_last / oi_last 实盘装配 + G4b 数据源对拍（DEF-20261129-02）")
    print("=" * 78)
    tmp = Path(tempfile.mkdtemp(prefix="_derived_live_"))
    try:
        seg_a()
        seg_b()
        seg_c(tmp)
        seg_d(tmp)
        seg_e(tmp)
    finally:
        import shutil                                           # noqa: PLC0415

        shutil.rmtree(tmp, ignore_errors=True)
    print()
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
