"""研究层 → 引擎（`engine_eval`）回归：目标组合翻译 + 执行口径 + 读数归一（2026-11-26）。

## 为什么需要这条回归

老板 2026-11-26 令：「你要不在研究层面就直接接近引擎吧」。
背景（正本 `.agents/docs/研究工场.md` §25/§27）：研究层是纸面组合 —— 面板删过行、
没有保证金/强平、再平衡不额外收费；引擎是唯一裁判。要让两者可比，中间那层
**"目标组合 → 引擎决策"** 必须逐条钉住，否则会出现三类静默错误：

1. **退出靠缺席**：引擎只处理"当根有决策的标的"，目标里没有 ≠ 平仓 ⇒ 旧持仓永远不卖。
   （T1 钉：退出必须显式 `reduce_only=True` + `weight=0` 的行。）
2. **逐 bar 重申目标**：研究层是事件驱动（换人才交易），若每根 bar 都重申权重，
   引擎会逐根做小额补/减仓 —— 冒烟实测 2022 一年 3,515 买/3,659 卖，而研究层只有 164/159。
   （T2 钉：`only_changes=True` 时目标不变不出行；`False` 时每根都出。）
3. **限价方向写反**：买入限价必须挂在收盘价**下方**、卖出挂上方，否则变成追价吃单。
   （T3 钉：`limit_px` 相对收盘价的方向；T4 钉：`limit_bp<0` / 缺参考价必须 fail-closed。）

另有 T5（envelope 键名与符号）与 T6（bars 必须裁到窗口）—— 这两条都是 2026-11-26 冒烟里
真实踩过的坑：`perf.max_drawdown` 是**正幅值**、绩效在 `perf` 而不是 `stats`、曲线键叫 `equity`；
不裁 bars 的话引擎会跑完整份 bars 的时间跨度（2022 的窗口给出 1,799 个日点，一直算到 2026）。

## 跑法

    E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_engine_eval.py

退出码 0 = 全绿，1 = 有 FAIL。判据 = 门禁「研究工场域」（F13）。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import numpy as np
import pandas as pd

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

import engine_eval as EE  # noqa: E402
import eval_core as EC  # noqa: E402

PASS = 0
FAIL = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"[FAIL] {name}  {detail}")


def make_panel(n_names: int = 12, n_bars: int = 40, seed: int = 11):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2022-01-01", periods=n_bars, freq="4h")
    names = [f"S{i:02d}USDT" for i in range(n_names)]
    drift = np.linspace(0.002, -0.002, n_names)
    rets = rng.normal(0.0, 0.01, (n_bars, n_names)) + drift
    close = 100.0 * np.exp(np.cumsum(rets, axis=0))
    wide = pd.DataFrame(close, index=idx, columns=names)
    frames = []
    for col, w in (("$open", wide.shift(1).fillna(wide.iloc[0])), ("$high", wide * 1.004),
                   ("$low", wide * 0.996), ("$close", wide)):
        s = w.stack()
        frames.append(s.rename(col))
    out = pd.concat(frames, axis=1)
    out.index = out.index.set_names(["datetime", "instrument"])
    out = out.swaplevel().sort_index()
    out["$funding_sum"] = 0.0
    out["$funding_n"] = 0.0
    score = (-wide.rank(axis=1, pct=True)).stack()
    score.index = score.index.set_names(["datetime", "instrument"])
    return out, score.swaplevel().sort_index()


def main() -> int:
    panel, score = make_panel()
    kw = dict(top_n=3, exit_rank=6, bottom_n=0, weight_mode="tiered", min_names=5,
              start="2022-01-01", end="2099-01-01")
    res = EC.simulate_strategy(score, panel, collect_targets=True, **kw)
    targets = res["targets"]
    close = EC._wide(panel, "$close").loc["2022-01-01":"2099-01-01"]  # noqa: SLF001

    # ---------------- T0 前置：目标流水非空、结构与持仓对得上
    ok("T0 collect_targets 产出目标流水", len(targets) > 0 and
       isinstance(targets[0], tuple) and len(targets[0]) == 2,
       f"n_targets={len(targets)}")
    ok("T0b 最后一根目标数 = 研究层的持仓中位（同源）",
       len(targets[-1][1]) == res["n_names_med"],
       f"{len(targets[-1][1])} vs {res['n_names_med']}")

    # ---------------- T1 目标 → 决策：在目标里的行 + 退出必须显式
    dec = EE.targets_to_decisions(targets, close, only_changes=False)
    ok("T1 决策非空且有 action/weight/reduce_only",
       not dec.empty and {"ts_code", "time", "action", "weight", "reduce_only"} <= set(dec.columns),
       f"rows={len(dec)}")
    ok("T1b 限价关掉时不带 order_type/limit_px 列",
       "order_type" not in dec.columns and "limit_px" not in dec.columns)
    # 遍历目标流水，独立算一遍"应该在目标里的名字"，与决策表里的非退出行对拍
    in_tgt = {(pd.Timestamp(b), c) for b, pos in targets for c in pos}
    rows_in = {(r.time, r.ts_code) for r in dec.itertuples() if not r.reduce_only}
    ok("T1c 目标行 == 目标组合（逐 bar 逐标的集合相等）", rows_in == in_tgt,
       f"决策 {len(rows_in)} vs 目标 {len(in_tgt)}")
    exits = dec[dec.reduce_only]
    ok("T1d 退出行 weight==0 且 action 非空（显式平仓，不靠缺席）",
       (not exits.empty) and bool((exits["weight"] == 0).all()),
       f"退出行 {len(exits)}")
    # 退出行的方向 = 被平掉那个头寸的反方向
    bad_dir = []
    prev: dict[str, float] = {}
    for bar, pos in targets:
        for c, w in prev.items():
            if c not in pos:
                want = "sell" if w > 0 else "buy"
                hit = dec[(dec.time == pd.Timestamp(bar)) & (dec.ts_code == c) & dec.reduce_only]
                if hit.empty or hit.iloc[0]["action"] != want:
                    bad_dir.append((str(bar), c))
        prev = {c: float(w) for c, w in pos.items() if float(w) != 0.0}
    ok("T1e 退出行方向 = 被平头寸的反方向", not bad_dir, str(bad_dir[:3]))

    # ---------------- T2 only_changes：事件驱动 vs 逐 bar 重申
    dec_ev = EE.targets_to_decisions(targets, close, only_changes=True)
    dec_all = EE.targets_to_decisions(targets, close, only_changes=False)
    ok("T2 only_changes=True 的行数 < 逐 bar 重申（目标不变就不出决策）",
       len(dec_ev) < len(dec_all), f"{len(dec_ev)} vs {len(dec_all)}")
    # 每一根 bar：事件驱动那版里的"非退出行集合"要么为空、要么等于该 bar 的目标
    tgt_by_bar = {pd.Timestamp(b): set(pos) for b, pos in targets}
    wrong = []
    for t, grp in dec_ev.groupby("time"):
        names = set(grp[~grp.reduce_only]["ts_code"])
        if names and names != tgt_by_bar.get(pd.Timestamp(t), set()):
            wrong.append(str(t))
    ok("T2b 出了决策的 bar，其目标集合与流水完全一致（没有漏出/多出）", not wrong, str(wrong[:3]))
    ok("T2c only_changes=False 时每根 bar 都有非退出行（由 T1c 反证）",
       len(dec_all[~dec_all.reduce_only]) == len(in_tgt))

    # ---------------- T3 限价方向：买挂低、卖挂高
    dec_lim = EE.targets_to_decisions(targets, close, limit_bp=20.0, only_changes=False)
    lim = dec_lim[~dec_lim.reduce_only]
    ok("T3 限价模式带 order_type=LIMIT / limit_px / tif",
       bool((lim["order_type"] == "LIMIT").all()) and "limit_px" in lim.columns
       and bool((lim["tif"] == "GTC").all()))
    px = np.array([float(close.at[r.time, r.ts_code]) for r in lim.itertuples()])
    good = np.where(lim["action"].to_numpy() == "buy", lim["limit_px"].to_numpy() < px,
                    lim["limit_px"].to_numpy() > px)
    ok("T3b 买入限价 < 收盘、卖出限价 > 收盘（写反就变追价）", bool(good.all()),
       f"违例 {int((~good).sum())}/{len(good)}")
    ok("T3c 挂单幅度 = bp/1e4（20bp）",
       bool(np.allclose(np.abs(lim["limit_px"].to_numpy() / px - 1.0), 20e-4, atol=1e-12)))

    # ---------------- T4 fail-closed
    for bad_kw, name in ((dict(limit_bp=-1.0), "limit_bp<0"),):
        raised = False
        try:
            EE.targets_to_decisions(targets, close, **bad_kw)
        except EE.EngineEvalError:
            raised = True
        ok(f"T4 {name} ⇒ EngineEvalError（不静默挂反方向）", raised)
    for gt in (0.0, 1.5):
        raised = False
        try:
            EE.evaluate_engine(score, panel, gross_target=gt, bars=Path("nope.parquet"), **kw)
        except EE.EngineEvalError:
            raised = True
        ok(f"T4b gross_target={gt} ⇒ EngineEvalError", raised)
    # 缺参考价：把 close 换成一列 NaN
    nan_close = close.copy()
    nan_close.iloc[:, :] = np.nan
    raised = False
    try:
        EE.targets_to_decisions(targets, nan_close, limit_bp=10.0)
    except EE.EngineEvalError:
        raised = True
    ok("T4c 限价但参考价缺失 ⇒ EngineEvalError（拒绝瞎挂）", raised)

    # ---------------- T5 envelope → 读数（键名与符号都以实测 envelope 为准）
    env = {
        "stats": {"total_fees": 1234.5, "trades": 100, "closes": 45, "rejects": 7,
                  "equity_final": 88_000.0},
        "crypto": {"liquidations": 3, "funding_paid": -50.0,
                   "exposure": {"realization": 0.93, "status": "ok",
                                "ending_actual_exposure": 0.94},
                   "book": {"gross_mean": 0.95, "margin_mean": 0.95},
                   "orders": {"filled_n": 11, "cancelled_n": 2}},
        "perf": {"total_return": -0.12, "annualized": -0.03, "max_drawdown": 0.4123,
                 "sharpe": -0.2, "obs": 10},
        "equity": [["2022-01-01", 100_000.0], ["2022-01-02", 88_000.0]],
    }
    m = EE._normalize(env, 100_000.0)  # noqa: SLF001
    ok("T5 net/net_ann/sharpe 直接取 perf（不自己再算一套口径）",
       abs(m["net"] + 0.12) < 1e-12 and abs(m["net_ann"] + 0.03) < 1e-12
       and abs(m["sharpe"] + 0.2) < 1e-12)
    ok("T5b max_drawdown 统一成负值（引擎给正幅值、研究层给负值）",
       abs(m["mdd"] + 0.4123) < 1e-12, f"{m['mdd']}")
    ok("T5c 开仓数 = 成交 − 平仓；费用/强平/挂单簿键位正确",
       m["n_buy"] == 55 and m["n_sell"] == 45 and abs(m["fees"] - 1234.5) < 1e-9
       and m["liquidations"] == 3 and m["resting_filled"] == 11 and m["resting_cancelled"] == 2)
    ok("T5d 兑现率/敞口/资金费透传", m["realization"] == 0.93 and m["exposure_status"] == "ok"
       and m["funding_paid"] == -50.0 and abs(m["gross_mean"] - 0.95) < 1e-12)

    # ---------------- T6 bars 必须裁到窗口
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        idx = pd.date_range("2021-12-30", periods=12, freq="1D")
        bars = pd.DataFrame({"ts_code": "AAAUSDT", "time": idx,
                             "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0})
        bp = tdp / "bars_full.parquet"
        bars.to_parquet(bp, index=False)
        out = tdp / "win"
        out.mkdir()
        p = EE._trim_bars(bp, out, "2022-01-01", "2022-01-05")  # noqa: SLF001
        got = pd.read_parquet(p)
        ok("T6 bars 裁到 [start, end+1天]（不裁会让 perf 覆盖整份 bars 的年份）",
           len(got) == 6 and got["time"].min() == pd.Timestamp("2022-01-01")
           and got["time"].max() == pd.Timestamp("2022-01-06"),
           f"rows={len(got)} {got['time'].min()}~{got['time'].max()}")
        raised = False
        try:
            EE._trim_bars(bp, out, "2023-01-01", "2023-02-01")  # noqa: SLF001
        except EE.EngineEvalError:
            raised = True
        ok("T6b 窗口内无 bars ⇒ EngineEvalError（不跑空引擎）", raised)

    # ---------------- T7 引擎缺失 fail-closed（不假装跑过）
    raised = False
    try:
        EE.run_engine(Path("x.parquet"), Path("y.parquet"), exe=Path("no_such_exe.exe"))
    except EE.EngineEvalError as e:
        raised = "不存在" in str(e)
    ok("T7 引擎二进制不存在 ⇒ EngineEvalError（不静默返回空读数）", raised)

    # ---------------- T8 bars 缓存必须校验窗口覆盖（2026-11-26 踩过：拿 dev 缓存跑 OOS）
    # 实况：dev 跑完缓存只含 2022-2024，OOS 请求 2025-2026 ⇒ _trim_bars 报"没有任何行"（exit 1）；
    # 更危险的是窗口部分重叠时静默只算一部分年份。判据：显式 cache 覆盖不足必须报错。
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        idx = pd.date_range("2022-01-01", periods=10, freq="4h")
        pd.DataFrame({"ts_code": "AAAUSDT", "time": idx, "open": 1.0, "high": 1.0,
                      "low": 1.0, "close": 1.0}).to_parquet(tdp / "c.parquet", index=False)
        raised = False
        try:
            EE.ensure_bars(panel, period=("2025-01-01", "2026-10-31"), cache=tdp / "c.parquet")
        except EE.EngineEvalError as e:
            raised = "不覆盖窗口" in str(e)
        ok("T8 缓存不覆盖请求窗口 ⇒ EngineEvalError（不静默算一半年份）", raised)
        ok("T8b 覆盖窗口时直接复用（不重复装配）",
           EE.ensure_bars(panel, period=("2022-01-01", "2022-01-02"),
                          cache=tdp / "c.parquet") == tdp / "c.parquet")
        ok("T8c 默认缓存名带窗口标签（dev/OOS 各存一份，不会互相顶掉）",
           "20220101-20241231" in EE.BARS_CACHE.with_name(
               f"{EE.BARS_CACHE.stem}.{EE._period_tag(('2022-01-01', '2024-12-31'))}"
               f"{EE.BARS_CACHE.suffix}").name)

    # ---------------- T13 ISO→8 位日期归一（2026-11-26 实测炸点）
    # 实况：`sources.materialize_bars_crypto` 的 `period.start` **只吃 8 位日期**，
    # 而本模块对外一直传 ISO（`2022-01-01`）；此前所有调用都手传 `bars=` 缓存，把这个坑挡住了，
    # 一旦第一次没有缓存就 `BadArgs: period.start 须为 8 位日期，得到 '2022-01-01'`。
    # 判据：交给 sources 的 period 必须是 8 位；归一后产物仍落在调用方给的缓存路径。
    import strategy.sources as _src
    captured: dict = {}

    def _fake_mat(shim, out_dir, *, period, freq, codes, **kw):  # noqa: ANN001, ARG001
        captured["period"] = tuple(period)
        captured["codes"] = len(codes)
        p = Path(out_dir) / "fake_bars.parquet"
        pd.DataFrame({"ts_code": ["AAAUSDT"], "time": [pd.Timestamp("2022-01-01")],
                      "open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0]}
                     ).to_parquet(p, index=False)
        return p, {"rows": 1}

    _orig_mat = _src.materialize_bars_crypto
    _src.materialize_bars_crypto = _fake_mat
    try:
        with tempfile.TemporaryDirectory() as td2:
            iso_out = Path(td2) / "iso.parquet"
            got13 = EE.ensure_bars(panel, period=("2022-01-01", "2022-12-31"), cache=iso_out)
            ok("T13 ensure_bars 把 ISO 日期归一成 8 位再交给 sources（此前直接 BadArgs 崩）",
               captured.get("period") == ("20220101", "20221231"), str(captured.get("period")))
            ok("T13b 归一后装配产物仍落在调用方给的缓存路径",
               got13 == iso_out and got13.is_file(), str(got13))
    finally:
        _src.materialize_bars_crypto = _orig_mat

    # ---------------- T9 缺省口径必须是纯多（bottom_n=0），且纯多决策里没有开空行
    import inspect
    sig = inspect.signature(EE.evaluate_engine)
    ok("T9 evaluate_engine 缺省 bottom_n=0（纯多；写成 5 会静默变多空、读数对不上）",
       sig.parameters["bottom_n"].default == 0, f"got {sig.parameters['bottom_n'].default}")
    long_dec = EE.targets_to_decisions(targets, close, only_changes=False)
    shorts = long_dec[(~long_dec.reduce_only) & (long_dec.action == "sell")]
    ok("T9b 纯多决策里没有『开空』行（sell 只可能是退出行）", shorts.empty,
       f"n_short={len(shorts)}")

    # ---------------- T10 资金费三选一：argv 拼装 + 冲突 fail-closed
    # 实况（2026-11-26）：引擎**不给 --funding** 时落回恒定 1bp/8h（≈10.95%/年、无提示），
    # carry 类因子的收益腿就这样被抹掉（R10 SOTA：研究层 funding 腿 +58.83%/年 vs 引擎 0.06%）。
    # 判据：三种口径各自拼对旗标；两个口径同时给 ⇒ 当场报错（不静默挑一个）。
    import json as _json
    import types as _types

    class _FakeRun:
        def __init__(self) -> None:
            self.cmds: list[list[str]] = []

        def __call__(self, cmd, **kw):  # noqa: ANN001, ANN003
            self.cmds.append(list(cmd))
            body = {"ok": True, "data": {"stats": {}, "perf": {}, "equity": []}}
            return _types.SimpleNamespace(returncode=0, stdout=_json.dumps(body), stderr="")

    fake = _FakeRun()
    old_run = EE.subprocess.run
    EE.subprocess.run = fake  # type: ignore[assignment]
    try:
        me = Path(__file__)
        EE.run_engine(Path("b.parquet"), Path("d.parquet"), funding=Path("F.parquet"), exe=me)
        c0 = fake.cmds[-1]
        ok("T10 funding=<parquet> ⇒ 传 --funding（真实费率表）",
           "--funding" in c0 and c0[c0.index("--funding") + 1].endswith("F.parquet")
           and "--funding-rate" not in c0 and "--no-funding" not in c0,
           " ".join(c0[-6:]))
        EE.run_engine(Path("b.parquet"), Path("d.parquet"), funding_rate=0.0003, exe=me)
        c1 = fake.cmds[-1]
        ok("T10b funding_rate ⇒ 传 --funding-rate（敏感性测试用）",
           "--funding-rate" in c1 and abs(float(c1[c1.index("--funding-rate") + 1]) - 0.0003) < 1e-12
           and "--funding" not in c1 and "--no-funding" not in c1)
        EE.run_engine(Path("b.parquet"), Path("d.parquet"), no_funding=True, exe=me)
        c2 = fake.cmds[-1]
        ok("T10c no_funding ⇒ 传 --no-funding", c2[-2] == "--no-funding" or "--no-funding" in c2,
           f"tail={c2[-3:]}")
        raised = ""
        try:
            EE.run_engine(Path("b.parquet"), Path("d.parquet"), funding=Path("F.parquet"),
                          no_funding=True, exe=me)
        except EE.EngineEvalError as e:
            raised = str(e)
        ok("T10d 同时给两种资金费口径 ⇒ EngineEvalError（不静默挑一个）",
           "三选一" in raised, raised[:80])
    finally:
        EE.subprocess.run = old_run  # type: ignore[assignment]

    # ---------------- T11 ensure_funding fail-closed（缓存口径）
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        pd.DataFrame({"symbol": ["ZZZUSDT"], "funding_time": pd.to_datetime(["2022-01-01"]),
                      "funding_rate": [0.0001], "mark_price": [1.0]}).to_parquet(
            tdp / "f_part.parquet", index=False)
        raised = ""
        try:
            EE.ensure_funding(["AAAUSDT"], cache=tdp / "f_part.parquet")
        except EE.EngineEvalError as e:
            raised = str(e)
        ok("T11 显式缓存缺标的 ⇒ EngineEvalError（别拿别的标的集的费率表来跑）",
           "缺" in raised, raised[:80])
        (tdp / "f_bad.parquet").write_bytes(b"not a parquet")
        raised = ""
        try:
            EE.ensure_funding(["AAAUSDT"], cache=tdp / "f_bad.parquet")
        except EE.EngineEvalError as e:
            raised = str(e)
        ok("T11b 缓存读不出 symbol 列 ⇒ EngineEvalError（不静默当空表）",
           "读不出" in raised, raised[:80])

        # 导出 0 行 ⇒ 必须报错（没有真实费率就别假装能评价 carry 类因子）
        import sys as _sys
        fake_pkg = _types.ModuleType("strategy")
        fake_pkg.__path__ = []  # type: ignore[attr-defined]
        fake_src = _types.ModuleType("strategy.sources")

        def _fake_mat(out_dir, codes, freq="4h"):  # noqa: ANN001, ANN202
            p = Path(out_dir) / "funding_raw.parquet"
            pd.DataFrame({"symbol": [], "funding_time": pd.to_datetime([]),
                          "funding_rate": [], "mark_price": []}).to_parquet(p, index=False)
            return p, {"rows": 0}

        fake_src.materialize_funding_crypto = _fake_mat  # type: ignore[attr-defined]
        saved = {k: _sys.modules.get(k) for k in ("strategy", "strategy.sources")}
        _sys.modules["strategy"] = fake_pkg
        _sys.modules["strategy.sources"] = fake_src
        try:
            raised = ""
            try:
                EE.ensure_funding(["AAAUSDT"], cache=tdp / "never.parquet")
            except EE.EngineEvalError as e:
                raised = str(e)
        finally:
            for k, v in saved.items():
                if v is None:
                    _sys.modules.pop(k, None)
                else:
                    _sys.modules[k] = v
        ok("T11c 导出 0 行 ⇒ EngineEvalError（没有真实费率不假装跑过）",
           "为空" in raised, raised[:80])

    # ---------------- T12 evaluate_engine 的资金费口径真的传下去（live / none）
    import contextlib
    import io

    captured: dict = {}

    def _fake_bars(panel, *, period, cache=None, rebuild=False):  # noqa: ANN001, ANN202
        return Path("bars.parquet")

    def _fake_trim(bars, out, start, end):  # noqa: ANN001, ANN202
        return Path(bars)

    def _fake_fund(codes, **kw):  # noqa: ANN001, ANN202
        captured["fund_codes"] = list(codes)
        return Path("FUND.parquet")

    def _fake_run(bars, dec, **kw):  # noqa: ANN001, ANN202
        captured["run"] = dict(kw)
        return {"stats": {"total_fees": 1.0, "trades": 2, "closes": 1},
                "perf": {"total_return": 0.01, "annualized": 0.02, "max_drawdown": 0.03,
                         "sharpe": 0.5, "obs": 3},
                "crypto": {"funding_mode": kw.get("funding") and "real" or None},
                "equity": [["2022-01-01", 100_000.0], ["2022-01-02", 101_000.0]]}

    keep = (EE.ensure_bars, EE._trim_bars, EE.ensure_funding, EE.run_engine)
    EE.ensure_bars, EE._trim_bars = _fake_bars, _fake_trim  # type: ignore[assignment]
    EE.ensure_funding, EE.run_engine = _fake_fund, _fake_run  # type: ignore[assignment]
    try:
        with tempfile.TemporaryDirectory() as td:
            EE.evaluate_engine(score, panel, out_dir=Path(td), funding="live", keep=False, **kw)
        r0 = captured["run"]
        ok("T12 缺省 funding='live' ⇒ 真的导出费率表并传 --funding（不是静默落缺省）",
           r0.get("funding") == Path("FUND.parquet") and r0.get("no_funding") is False
           and r0.get("funding_rate") is None)
        ok("T12b 传给 ensure_funding 的标的集 = 面板全部标的（缺一个就没有真实费率）",
           set(captured.get("fund_codes") or []) == set(panel.index.get_level_values("instrument").unique()))
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stderr(buf):
            EE.evaluate_engine(score, panel, out_dir=Path(td), funding="none", keep=False, **kw)
        r1 = captured["run"]
        ok("T12c funding='none' ⇒ 打 WARN 且不传任何费率旗标（明确要缺省口径）",
           r1.get("funding") is None and r1.get("funding_rate") is None and "WARN" in buf.getvalue(),
           buf.getvalue().strip()[:70])
    finally:
        (EE.ensure_bars, EE._trim_bars, EE.ensure_funding, EE.run_engine) = keep  # type: ignore[assignment]

    print(f"\nPASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
