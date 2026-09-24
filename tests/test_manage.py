# -*- coding: utf-8 -*-
"""manage 契约测试（契约 §3-§6.2）：ctx 原语 / merge 规则 / 事件驱动 / 两遍管线端到端。

跑法：%PY% F:\A-data\apps\strategy\tests\test_manage.py
需要 strategy.exe（build.py build --release）；缺失时端到端用例 SKIP。
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, r"F:\A-data\apps")

import pandas as pd  # noqa: E402

from strategy.errors import BadArgs  # noqa: E402
from strategy.loader import loads  # noqa: E402
from strategy.managed import ManageCtx, ManageResult, TrialState, merge, run_manage  # noqa: E402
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
        st = ctx.st.setdefault(c, {"n": 0, "done": False})
        st["n"] += 1
        if st["n"] >= 2 and not st["done"]:
            ctx.sell(c, reason="持有两事件后卖出")
            st["done"] = True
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
                             "qty": 400, "note": "部分"})
    ok("sell_all 覆盖全部持仓", len(ctx._decisions) == 2 and ctx._decisions[1]["ts_code"] == "600000.SH")
    expect_bad("qty<=0 拒绝", lambda: ctx.sell("600000.SH", qty=0), "须为正整数")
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
        strat = loads(MANAGED_SRC, "t")
        mgr = run_manage(strat, d)
        # 事件 = 持仓时刻去重：2024-01-02（两标的）、2024-01-03 → 2 个事件
        ok("事件数 = 持仓时刻去重", mgr.events == 2, mgr.events)
        # st 持久：600000 在事件2 达 n=2 → 卖出决策 1 条
        ok("st 跨事件持久触发卖出", len(mgr.decisions) == 1
           and mgr.decisions.iloc[0]["ts_code"] == "600000.SH", mgr.decisions)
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
        {"ts_code": "600000.SH", "time": "2024-01-03", "action": "sell", "qty": None, "note": "卖"},
        {"ts_code": "600001.SH", "time": "2024-01-03", "action": "buy", "qty": None, "note": "重复买"},
    ]))
    m = merge(entries, mg)
    # 时间序：buy@01-02 → 同刻(01-03) sell 先于 buy
    ok("只保留 buy 行 + manage 决策", list(m["action"]) == ["buy", "sell", "buy"], list(m["action"]))
    ok("同刻卖先于买",
       m.iloc[1]["action"] == "sell" and m.iloc[2]["action"] == "buy"
       and m.iloc[1]["time"] == m.iloc[2]["time"] == pd.Timestamp("2024-01-03"))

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
        print("  [SKIP] strategy.exe 不存在")
    else:
        with tempfile.TemporaryDirectory() as d:
            bars = _write_bars(d)
            spath = os.path.join(d, "s.py")
            with open(spath, "w", encoding="utf-8", newline="") as f:
                f.write(MANAGED_SRC)
            res = run_backtest_pipeline({"strategy": spath, "bars": bars, "out_dir": d})
            mg = res["manage"]
            # 试跑（只喂买）：买入成交 D2 → 持仓 D2~D5 → 事件 4 次；manage 第 2 次事件各卖一次
            ok("manage 元数据上报", mg["events"] == 4 and mg["decisions"] == 2
               and mg["rounds"] == 1 and mg["manage_rejects"] == 0, mg)
            ok("成交 = 2 买 + 2 manage 卖（4 笔）", res["stats"]["trades"] == 4, res["stats"])
            ok("试跑三件套存在", all(os.path.exists(os.path.join(d, "manage_state", f))
                                     for f in ("trades.parquet", "positions.parquet", "equity.parquet")))
            ok("最终决策含 manage 卖出 2 条",
               pd.read_parquet(res["decisions"])["action"].tolist().count("sell") == 2)

            # 收敛：manage 对未持有标的发卖单 → 每轮必拒 → rounds=2, converged=False
            bpath = os.path.join(d, "bad.py")
            with open(bpath, "w", encoding="utf-8", newline="") as f:
                f.write(CONVERGE_SRC)
            res2 = run_backtest_pipeline({"strategy": bpath, "bars": bars, "out_dir": d,
                                          "converge": 2})
            ok("converge 迭代与 manage_rejects 上报",
               res2["manage"]["rounds"] == 2 and res2["manage"]["manage_rejects"] == 1
               and res2["manage"]["converged"] is False, res2["manage"])

            # 无 manage → 单遍（零回归路径）
            plain = MANAGED_SRC.replace("def manage(ctx):", "def _m(ctx):")
            ppath = os.path.join(d, "p.py")
            with open(ppath, "w", encoding="utf-8", newline="") as f:
                f.write(plain)
            res3 = run_backtest_pipeline({"strategy": ppath, "bars": bars, "out_dir": d})
            ok("无 manage 走单遍（无 manage 键）", "manage" not in res3)
            ok("无 manage：信号下跌沿自动卖", res3["stats"]["trades"] == 4, res3["stats"])

    print(f"\n结果：PASS={PASS} FAIL={FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
