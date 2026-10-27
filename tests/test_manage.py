# -*- coding: utf-8 -*-
r"""manage 契约测试（契约 §3-§6.2）：ctx 原语 / merge 规则 / 事件驱动 / 两遍管线端到端。

跑法：%PY% E:\A-data\apps\strategy\tests\test_manage.py
需要 strategy.exe（build.py build --release）；缺失时端到端用例 SKIP。
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, r"E:\A-data\apps")

import pandas as pd  # noqa: E402

# 🔴 stdout/stderr 强制 UTF-8（2026-10-21，与各兄弟套件同款）：判据描述里有 ⇒/🔴 等
# 非 GBK 字符，**单独跑**（不经 run_all 的 PYTHONIOENCODING=utf-8）时 GBK 管道会
# `UnicodeEncodeError` 崩在打印上（实测独立跑 rc=1，而套件其实全绿 —— 假红）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

from strategy.errors import BadArgs  # noqa: E402
from strategy.loader import loads  # noqa: E402
from strategy.managed import ManageCtx, ManageResult, TrialState, merge, run_manage  # noqa: E402


def _check_time_format_fix() -> None:
    """回归（2026-10-11）：快照 t 是时间戳串、manage 事件是裸日期 ⇒ 两条都必须对。

    ① field() 要能取到值（此前精确匹配必失败 ⇒ ETF 目标权重策略 0 决策）；
    ② price_now() **不得**回退到整段最后一行（那是未来价 = 前视；此前字符串比较失败即回退）。
    """
    ok("_norm_t 裸日期 → 时间戳串", ManageCtx._norm_t("2025-09-01", "2025-09-01 00:00:00")
       == "2025-09-01 00:00:00")
    ok("_norm_t 时间戳串 → 裸日期", ManageCtx._norm_t("2025-09-01 00:00:00", "2025-09-01")
       == "2025-09-01")
    ok("_norm_t 同格式原样返回", ManageCtx._norm_t("2025-09-01", "2025-09-01") == "2025-09-01")

    class _Fake:
        today = "2020-01-01"
        _norm_t = staticmethod(ManageCtx._norm_t)

        def _code_frame(self, code):
            return pd.DataFrame({"ts_code": [code] * 3,
                                 "t": ["2020-01-02 00:00:00", "2020-01-03 00:00:00",
                                       "2020-01-06 00:00:00"],
                                 "close_raw": [1.0, 2.0, 3.0]})

    f = _Fake()
    ok("price_now 查询时刻早于全部行 ⇒ None（不回退到未来价）",
       ManageCtx.price_now(f, "X") is None)
    f.today = "2020-01-03"
    ok("price_now 裸日期 vs 时间戳串 ⇒ 取到当日价 2.0",
       ManageCtx.price_now(f, "X") == 2.0)
from strategy.pipeline import STRATEGY_EXE, run_backtest_pipeline  # noqa: E402

PASS = FAIL = 0
HAS_EXE = os.path.exists(STRATEGY_EXE)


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
        ok(desc, False, "未抛错")
    except BadArgs as e:
        ok(desc, needle in str(e), f"实际: {e}")
    except Exception as e:  # noqa: BLE001
        ok(desc, False, f"错类型 {type(e).__name__}: {e}")


def _bars_df() -> pd.DataFrame:
    """5 个交易日、+2%/日（避开涨跌停）；两标的。"""
    rows = []
    for code, base in (("600000.SH", 10.0), ("600001.SH", 20.0)):
        for i in range(5):
            d = pd.Timestamp("2024-01-02") + pd.Timedelta(days=i)
            c = round(base * (1.02**i), 4)
            rows.append((code, d, c, c * 1.01, c * 0.99, c, 1000.0, c * 1000))
    return pd.DataFrame(rows, columns=["ts_code", "time", "open", "high", "low", "close", "vol", "amount"])


def _write_bars(dir_: str) -> str:
    import duckdb
    p = os.path.join(dir_, "bars.parquet").replace("\\", "/")
    con = duckdb.connect(":memory:")
    con.register("b", _bars_df())
    con.execute(f"COPY (SELECT * FROM b ORDER BY ts_code, time) TO '{p}' (FORMAT PARQUET)")
    con.close()
    return p


MANAGED_SRC = """
CONFIG = {"name": "t_mgd", "freq": "day", "universe": ["600000.SH"],
          "period": ["20240101", "20241231"], "params": {"max_positions": 2}}
REQUIRES = {"fields": ["close"], "warmup_bars": 0}

def signals(ctx):
    return ctx.sql_signal('''
      SELECT ts_code, time,
             CASE WHEN row_number() OVER (PARTITION BY ts_code ORDER BY time) = 2
                  THEN 1 ELSE 0 END AS signal
      FROM bars
    ''')

def manage(ctx):
    for c in ctx.held:
        pos = ctx.pos(c)
        st = ctx.st.get(c)
        if st is not None and st.get("entry_date") == str(pos["entry_date"]):
            continue
        ctx.st[c] = {"entry_date": str(pos["entry_date"])}
        bars = ctx.bars()
        b = bars.loc[bars["ts_code"] == c].sort_values("t")
        fwd = b.loc[b["t"] >= str(pos["entry_date"])]
        if len(fwd) >= 2:                       # 前瞻：入场后第 2 根 bar 卖出（契约 §4 推荐形态）
            ctx.sell(c, at=str(fwd.iloc[1]["t"]), reason="持有两根后卖出")
"""

# 收敛用例：对不存在的标的发卖单 → 每轮必被拒（1 条），用于验证 --converge 与上报
CONVERGE_SRC = """
CONFIG = {"name": "t_cvg", "freq": "day", "universe": ["600000.SH"],
          "period": ["20240101", "20241231"], "params": {}}
REQUIRES = {"fields": ["close"], "warmup_bars": 0}

def signals(ctx):
    return ctx.sql_signal('''
      SELECT ts_code, time,
             CASE WHEN row_number() OVER (PARTITION BY ts_code ORDER BY time) = 2
                  THEN 1 ELSE 0 END AS signal
      FROM bars
    ''')

def manage(ctx):
    if ctx.st.get("ghosted"):
        return
    ctx.st["ghosted"] = True
    ctx.sell("999999.SZ", reason="幽灵卖单（必被拒）")
"""


def _state_from_df(pos: pd.DataFrame) -> TrialState:
    pos = pos.copy()
    pos["_t"] = pos["time"].astype(str)
    return TrialState(trades=pd.DataFrame(columns=["ts_code"]), positions=pos,
                      equity=pd.DataFrame(columns=["date", "cash", "equity"]))


def _pos_df() -> pd.DataFrame:
    return pd.DataFrame([
        ("600000.SH", "2024-01-02", "2024-01-02", 1000, 10.0, "2024-01-02", 10.0),
        ("600000.SH", "2024-01-03", "2024-01-03", 1000, 10.0, "2024-01-02", 10.2),
        ("600001.SH", "2024-01-02", "2024-01-02", 500, 20.0, "2024-01-02", 20.0),
    ], columns=["ts_code", "time", "date", "qty", "entry_price", "entry_date", "close"])


def main() -> int:
    print("[0] 时间格式对齐（2026-10-11 修复回归）")
    _check_time_format_fix()

    print("[1] loader：manage 检测")
    loads(MANAGED_SRC, "t")  # 不抛即过
    ok("可调用 manage 通过", True)
    expect_bad("非可调用 manage 拒绝",
               lambda: loads(MANAGED_SRC.replace("def manage(ctx):", "manage = 42\ndef _m(ctx):"), "t"),
               "manage 若存在必须可调用")
    st = loads(MANAGED_SRC, "t")
    ok("LoadedStrategy.manage 已暴露", st.manage is not None)

    print("[2] ManageCtx 原语")
    stt = _state_from_df(_pos_df())
    ctx = ManageCtx(stt, "2024-01-03", stt.held_at("2024-01-03"), {})
    ok("ctx.today / ctx.held", ctx.today == "2024-01-03" and ctx.held == ["600000.SH"])
    p = ctx.pos("600000.SH")
    ok("ctx.pos 明细", p and p["qty"] == 1000 and abs(p["entry_price"] - 10.0) < 1e-9)
    ok("ctx.pos 未持有 → None", ctx.pos("600002.SH") is None)
    ctx.sell("600000.SH", qty=400, reason="部分")
    ctx.sell_all(reason="清")
    ok("sell 登记（at 缺省 today）",
       ctx._decisions[0] == {"ts_code": "600000.SH", "time": "2024-01-03", "action": "sell",
                             "qty": 400, "frac": None, "note": "部分"})
    ok("sell_all 覆盖全部持仓", len(ctx._decisions) == 2 and ctx._decisions[1]["ts_code"] == "600000.SH")
    ctx.sell("600000.SH", frac=0.5, reason="按比例")
    ok("frac 登记（相对真实持仓）", ctx._decisions[2]["frac"] == 0.5 and ctx._decisions[2]["qty"] is None)
    expect_bad("qty<=0 拒绝", lambda: ctx.sell("600000.SH", qty=0), "须为正整数")
    expect_bad("frac 越界拒绝", lambda: ctx.sell("600000.SH", frac=1.5), "frac 须在 (0,1]")
    expect_bad("qty 与 frac 互斥", lambda: ctx.sell("600000.SH", qty=100, frac=0.5), "只能给一个")
    ctx.block_entries("2024-02-01", codes=["600000.SH"])
    ctx.entry_scale("2024-02-01", None, 0.5)
    ok("block/scale 登记", len(ctx._blocks) == 1 and len(ctx._scales) == 1)
    expect_bad("entry_scale factor 越界", lambda: ctx.entry_scale("a", None, 1.5), "须在 (0,1]")

    print("[3] run_manage 事件驱动")
    with tempfile.TemporaryDirectory() as d:
        stt.trades.to_parquet(os.path.join(d, "trades.parquet"))
        _pos_df().to_parquet(os.path.join(d, "positions.parquet"))
        pd.DataFrame({"date": ["2024-01-02"], "cash": [1.0], "equity": [1.0]}).to_parquet(
            os.path.join(d, "equity.parquet"))
        bars_path = _write_bars(d)
        strat = loads(MANAGED_SRC, "t")
        mgr = run_manage(strat, d, bars_path=bars_path)
        # 事件 = 持仓时刻 ∪ 权益日期 = {01-02, 01-03}
        ok("事件数 = 持仓时刻∪日结", mgr.events == 2, mgr.events)
        # 前瞻规划只登记一次/仓：两标的各一条卖出（at=入场后第 2 根；快照为 TIMESTAMP → 带时刻）
        ok("首见仓前瞻规划（每仓一条，不重复）",
           len(mgr.decisions) == 2
           and set(mgr.decisions["ts_code"]) == {"600000.SH", "600001.SH"}
           and set(mgr.decisions["time"]) == {"2024-01-03 00:00:00"}, mgr.decisions)
    expect_bad("未定义 manage 的策略调用 run_manage",
               lambda: run_manage(loads(MANAGED_SRC.replace("def manage(ctx):", "def _m(ctx):"), "t"), "."),
               "未定义 manage")

    print("[4] merge 规则")
    entries = pd.DataFrame([
        ("600000.SH", pd.Timestamp("2024-01-02"), 1, "buy", "", 500),
        ("600000.SH", pd.Timestamp("2024-01-04"), 0, "sell", "", None),   # 信号下跌沿 → 应被丢弃
        ("600001.SH", pd.Timestamp("2024-01-03"), 1, "buy", "", None),
        ("600001.SH", pd.Timestamp("2024-01-05"), 0, "hold", "", None),
    ], columns=["ts_code", "time", "signal", "action", "note", "qty"])
    mg = ManageResult(decisions=pd.DataFrame([
        {"ts_code": "600000.SH", "time": "2024-01-03", "action": "sell", "qty": None,
         "frac": 0.5, "note": "卖半"},
        {"ts_code": "600001.SH", "time": "2024-01-03", "action": "buy", "qty": None,
         "frac": None, "note": "重复买"},
    ]))
    m = merge(entries, mg)
    # 时间序：buy@01-02 → 同刻(01-03) sell 先于 buy
    ok("只保留 buy 行 + manage 决策", list(m["action"]) == ["buy", "sell", "buy"], list(m["action"]))
    ok("同刻卖先于买",
       m.iloc[1]["action"] == "sell" and m.iloc[2]["action"] == "buy"
       and m.iloc[1]["time"] == m.iloc[2]["time"] == pd.Timestamp("2024-01-03"))
    ok("frac 直通（entries 侧为空）",
       float(m.loc[m["action"] == "sell", "frac"].iloc[0]) == 0.5
       and m.loc[m["action"] == "buy", "frac"].isna().all())
    # 🔴 DEF-20261016-07（2026-10-16）：**entries 侧的 frac 也必须直通** ——
    #    `signals()` 算出的逐笔仓位由 `runner.run_to_parquet` 写进 entries（那是 DEF-20261016-05
    #    修的第一层），而 `merge` 原先**无条件 `df["frac"] = pd.NA`** ⇒ 只要策略带 `manage`
    #    （**哪怕一条决策都不发**，如 crypto_trend_daily）就走两遍路径、逐笔仓位被静默抹平、
    #    引擎退回全局 `size_fraction`。实测同策略同区间：+30.0%（丢）→ +74.7%（透传）。
    entries_f = entries.copy()
    entries_f["frac"] = [0.125, None, 0.25, None]      # 只挂在 buy 行（与 runner 产物同形）
    mf = merge(entries_f, mg)                           # mg = 带一条 sell 决策（frac=0.5）
    ok("🔴 entries 的 frac 直通 merge（0.125/0.25 逐位，不被 NA 抹掉）",
       list(mf.loc[mf["action"] == "buy", "frac"]) == [0.125, 0.25],
       mf[["ts_code", "action", "frac"]].to_dict("records"))
    ok("entries 的 frac 与 manage 的 frac 在同一列上共存（各归各行）",
       len(mf) == 3
       and float(mf.loc[mf["action"] == "buy", "frac"].iloc[0]) == 0.125
       and float(mf.loc[mf["action"] == "sell", "frac"].iloc[0]) == 0.5,
       mf[["ts_code", "action", "frac"]].to_dict("records"))
    # 反向对照：**没有 frac 列**时保持原样（既有 run 的 decisions 逐字节不变的前提）
    ok("无 frac 列的 entries 仍不填值（恒为空）",
       m.loc[m["action"] == "buy", "frac"].isna().all())

    mg2 = ManageResult(decisions=pd.DataFrame(columns=["ts_code", "time", "action", "qty", "note"]),
                       blocks=[{"from": "2024-01-03", "to": "2024-01-03 23:59:59", "codes": ["600001.SH"]}])
    m2 = merge(entries, mg2)
    ok("block 窗口滤除买单", len(m2) == 1 and m2.iloc[0]["ts_code"] == "600000.SH", m2)

    mg3 = ManageResult(decisions=pd.DataFrame(columns=["ts_code", "time", "action", "qty", "note"]),
                       scales=[{"from": "2024-01-01", "to": "2024-12-31", "factor": 0.5,
                                "codes": ["600000.SH"]}])
    m3 = merge(entries, mg3)
    ok("entry_scale 缩放显式 qty", int(m3.loc[m3["ts_code"] == "600000.SH", "qty"].iloc[0]) == 250)
    mg4 = ManageResult(decisions=pd.DataFrame(columns=["ts_code", "time", "action", "qty", "note"]),
                       scales=[{"from": "2024-01-03", "to": "2024-01-03", "factor": 0.5, "codes": ["600001.SH"]}])
    expect_bad("scale 遇 qty 缺省行 → 明确报错", lambda: merge(entries, mg4), "要求被缩放的 entry 带显式 qty")
    # 去重
    mg5 = ManageResult(decisions=pd.DataFrame([
        {"ts_code": "600000.SH", "time": "2024-01-03", "action": "sell", "qty": None, "note": "a"},
        {"ts_code": "600000.SH", "time": "2024-01-03", "action": "sell", "qty": None, "note": "b"},
    ]))
    m5 = merge(entries, mg5)
    ok("重复 (time,code,action) 去重", sum(m5["action"] == "sell") == 1)

    print("[5] 两遍管线端到端")
    if not HAS_EXE:
        # 2026-10-01 全项目 review #29：原为 `[SKIP] strategy.exe 不存在` —— 整段（本套件
        # 最关键的端到端覆盖，含剪枝/收敛/prio 等断言）静默消失且**不计入 FAIL**，
        # 测试仍报「PASS=30 FAIL=1」式结果。换机 / 清理 target/release / 未 build 时
        # 覆盖为零却看不出。改为**硬失败**并给出修复指引。
        ok("strategy.exe 存在（两遍管线端到端的前提）", False,
           f"缺失 {STRATEGY_EXE} —— 先跑 "
           f"`python scripts\\md_tools\\build.py build --release`；"
           f"该文件缺失会让本套件最关键的端到端覆盖整段消失（review #29）")
    else:
        with tempfile.TemporaryDirectory() as d:
            bars = _write_bars(d)
            spath = os.path.join(d, "s.py")
            with open(spath, "w", encoding="utf-8", newline="") as f:
                f.write(MANAGED_SRC)
            # 🔴 `keep_inputs=True`（DEF-20261027-04 同族）：`bars.parquet` 与 `out_dir` 是**同一个
            #    临时目录**，而成功 run 之后 `pipeline._prune_run_inputs` 会删掉 `bars*`（DEF-20261026-17）
            #    ⇒ 本用例的第二、第三条 run 会撞 `BadArgs: bars 快照不存在`（不是业务失败，是夹具被清）。
            #    pruner 的唯一逃生口 = `keep_inputs`（CLI `--keep-inputs`），这里显式打开。
            res = run_backtest_pipeline({"strategy": spath, "bars": bars, "out_dir": d,
                                         "report_root": None, "keep_inputs": True})
            mg = res["manage"]
            # 前瞻规划：每仓一条卖出决策；round2 状态（持仓仅 D2）事件 = 1 持仓日 ∪ 5 交易日 = 6
            ok("manage 元数据上报", mg["events"] == 6 and mg["decisions"] == 2
               and mg["rounds"] == 2 and mg["converged"] is True
               and mg["manage_rejects"] == 0, mg)
            ok("成交 = 2 买 + 2 manage 卖（4 笔）", res["stats"]["trades"] == 4, res["stats"])
            # 🔴 MINE-01（2026-10-03 review）：代码缺省**必须等于**《契约速查》的五件套。
            # 旧实现是 fill_mode=close / defer_max=0（与文档相反），且产物只记"传入值"⇒
            # 漏传即静默换口径（实测同策略同区间差 +31.86pp）。
            _eff = res.get("effective_params") or {}
            ok("🔴 缺省 = 文档五件套（next_open / 3 / close）",
               _eff.get("fill_mode") == "next_open" and str(_eff.get("defer_max")) == "3"
               and _eff.get("sell_fill") == "close", _eff)
            ok("🔴 缺省键留痕 defaults_applied（漏传不再无声）",
               {"fill_mode", "defer_max", "sell_fill", "capital"}
               <= set(_eff.get("defaults_applied") or []), _eff)
            ok("🔴 生效 capital 落进产物（PY-02：原先记 null、实跑 1e6）",
               isinstance(_eff.get("capital"), float) and _eff["capital"] > 0, _eff)
            ok("试跑三件套存在", all(os.path.exists(os.path.join(d, "manage_state", f))
                                     for f in ("trades.parquet", "positions.parquet", "equity.parquet")))
            ok("最终决策含 manage 卖出 2 条",
               pd.read_parquet(res["decisions"])["action"].tolist().count("sell") == 2)

            # 收敛：幽灵卖单（未持有标的）首轮被剪（空操作）→ 重跑拒单清零 → 次轮稳定收敛
            # 🔴 2026-10-21 修正注释：原写「每轮必拒 → rounds=2, converged=False」**与下面
            # `:329` 的断言相反**（旧语义残留：剪枝修好前确实每轮必拒）。现状是**收敛**：
            # pruned==1 / manage_rejects==0 / converged is True。
            # "打满 converge 上限仍未收敛"那条路径**不在本套件**，见 tests\test_layers.py
            # [6]（不收敛夹具 + converge=2 ⇒ rounds==2 且 converged is False）。
            bpath = os.path.join(d, "bad.py")
            with open(bpath, "w", encoding="utf-8", newline="") as f:
                f.write(CONVERGE_SRC)
            res2 = run_backtest_pipeline({"strategy": bpath, "bars": bars, "out_dir": d, "report_root": None,
                                          "converge": 2, "keep_inputs": True})
            # 幽灵卖单（未持有标的）首轮被剪（空操作）→ 重跑拒单清零 → 次轮稳定收敛
            ok("剪枝 + converge 收敛（幽灵卖单按 pruned 上报）",
               res2["manage"]["rounds"] == 2 and res2["manage"]["manage_rejects"] == 0
               and res2["manage"]["converged"] is True
               and res2["manage"]["rounds_detail"][0]["pruned"] == 1, res2["manage"])

            # 无 manage → 单遍（零回归路径）
            plain = MANAGED_SRC.replace("def manage(ctx):", "def _m(ctx):")
            ppath = os.path.join(d, "p.py")
            with open(ppath, "w", encoding="utf-8", newline="") as f:
                f.write(plain)
            # 显式钉住成交口径：本用例验的是「信号下跌沿自动卖」的单遍行为，与成交时点无关；
            # 缺省改成文档口径（next_open）后，合成 bars 末端没有下一根可供成交 ⇒ 卖单被拒。
            res3 = run_backtest_pipeline({"strategy": ppath, "bars": bars, "out_dir": d,
                                          "report_root": None, "keep_inputs": True,
                                          "fill_mode": "close", "defer_max": 0})
            ok("无 manage 走单遍（无 manage 键）", "manage" not in res3)
            ok("无 manage：信号下跌沿自动卖", res3["stats"]["trades"] == 4, res3["stats"])

    print("\n[9] 账户视图价格尺度（2026-10-01 review：pos/positions/timeline 补 *_hfq 列）")
    _d9 = tempfile.mkdtemp(prefix="mg_scale_")
    _bars = pd.DataFrame([
        ("600000.SH", "2024-01-02", 10.0, 2.0),      # close（后复权）, adj_factor
        ("600000.SH", "2024-01-03", 20.4, 2.0),
    ], columns=["ts_code", "time", "close", "adj_factor"])
    _bp = os.path.join(_d9, "bars.day.parquet")
    _bars.to_parquet(_bp, index=False)
    _stt = _state_from_df(_pos_df())
    _c = ManageCtx(_stt, "2024-01-03", _stt.held_at("2024-01-03"), {}, bars_path=_bp)
    _p = _c.pos("600000.SH")
    ok("pos().close_hfq = close × 当日 adj_factor（与 code_bars 同尺度）",
       abs(_p["close_hfq"] - 20.4) < 1e-9, _p)
    ok("pos().entry_price_hfq = entry_price × 入场日因子",
       abs(_p["entry_price_hfq"] - 20.0) < 1e-9, _p)
    ok("pos() 原列仍是原始价（零破坏）",
       abs(_p["close"] - 10.2) < 1e-9 and abs(_p["entry_price"] - 10.0) < 1e-9, _p)
    _pdf = _c.positions()
    ok("positions() 带 *_hfq 两列",
       "close_hfq" in _pdf.columns and "entry_price_hfq" in _pdf.columns, list(_pdf.columns))
    _tl = _c.timeline()
    _r0 = _tl.loc[_tl["date"] == "2024-01-02", "close_hfq"].iloc[0]
    ok("timeline() 按各自 bar 日换算", abs(_r0 - 20.0) < 1e-9, _r0)
    _c1 = ManageCtx(_stt, "2024-01-02", _stt.held_at("2024-01-02"), {}, bars_path=_bp)
    _p1 = _c1.positions()
    ok("无法取因子的标的（不在 bars 物化集）→ 保守按 1.0",
       abs(_p1.loc[_p1["ts_code"] == "600001.SH", "close_hfq"].iloc[0] - 20.0) < 1e-9)
    _bars.drop(columns=["adj_factor"]).to_parquet(_bp, index=False)
    _c2 = ManageCtx(_stt, "2024-01-03", _stt.held_at("2024-01-03"), {}, bars_path=_bp)
    ok("bars 无 adj_factor 列（旧快照/单尺度）→ 不新增列，逐位向后兼容",
       "close_hfq" not in _c2.positions().columns)

    print("\n[10] 剪枝只动 manage 侧（CRYPTO-ENGINE-03 复核，2026-10-05）：")
    from strategy.pipeline import _mgr_row_keys, _n_sig_rows, _prune_mgr_decisions

    _t10 = pd.Timestamp("2026-01-05 10:00:00")
    _ent = pd.DataFrame({"ts_code": ["A"], "time": [_t10], "action": ["buy"],
                         "qty": [100], "note": ["sig:open"], "step": [1]})
    _mgdec = pd.DataFrame({"ts_code": ["A"], "time": ["2026-01-05 10:00:00"],
                           "action": ["buy"], "qty": [100], "note": ["止损"]})
    _mgr10 = ManageResult(decisions=_mgdec)
    _keys = set(_mgr_row_keys(_mgdec, "TIMESTAMP"))
    _f0 = merge(_ent, _mgr10)
    ok("剪枝前：信号腿 1 行 + manage 1 行（同刻/同标的/同 action，靠 step 区分）",
       len(_f0) == 2 and _n_sig_rows(_f0) == 1 and len(_keys) == 1, _f0.to_dict("records"))
    # 旧口径复现：从**合并后的 final** 按键删行 ⇒ 信号腿一起消失
    # （线上产物就是这样：679 个 sig:open 只剩 640、703 个 sig:close 只剩 601）
    _rk = _mgr_row_keys(_f0, "TIMESTAMP")
    ok("旧口径复现（从 final 按键删 ⇒ 两行全没）",
       [i for i, k in enumerate(_rk) if k not in _keys] == [], _rk)
    _f1 = merge(_ent, _prune_mgr_decisions(_mgr10, _keys, "TIMESTAMP"))
    ok("新口径（只剪 manage 侧 ⇒ 信号腿保留 1 行）",
       len(_f1) == 1 and _n_sig_rows(_f1) == 1 and str(_f1["note"].iloc[0]) == "sig:open",
       _f1.to_dict("records"))

    # 汇总行必须在**最后**（2026-10-21 D3）：原先打在第 9 段之后、第 10 段之前 ⇒
    # 总表拿到的是**中途**计数（第 10 段 3 条判据永远不计入）；且格式缺 SKIP 段。
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
