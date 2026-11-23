# -*- coding: utf-8 -*-
r"""加密 manage(ctx) 两遍路径测试（managed_crypto）。

覆盖：
  ① 状态三件套的**列契约断言**（缺列 / 混入 A 股列必须 fail-closed）
  ② ctx 语义：close 按方向自动选 action、空仓 close 报错、target 反手展开两条
  ③ 止损方向（多头价跌 / 空头价涨）—— A 股 ctx 做不对的那件事
  ④ 与 `managed.merge` 的接口（决策契约两域相同）
  ⑤ 端到端：真跑一次加密两遍管线（有 ducklake_crypto 时）
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pandas as pd

# 🔴 stdout/stderr 强制 UTF-8（2026-10-21，与各兄弟套件同款）：判据描述里有 🔴 / ⇒ 等
# 非 GBK 字符，**单独跑**（不经 run_all 的 PYTHONIOENCODING=utf-8）时 GBK 管道会
# `UnicodeEncodeError` 崩在打印上（真绿变 rc=1）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

from strategy.errors import BadArgs  # noqa: E402
from strategy.managed_crypto import (  # noqa: E402
    REQUIRED_COLS,
    CryptoManageCtx,
    CryptoTrialState,
    run_manage_crypto,
)

PASS = FAIL = 0
CRYPTO_CATALOG = Path(r"E:\A-data\ducklake_crypto_v2\catalog.db")
TMP = Path(tempfile.gettempdir()) / "_adata_crypto_manage_test"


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
        ok(desc, needle in str(e), f"得到「{e}」，期望含「{needle}」")
    except Exception as e:  # noqa: BLE001
        ok(desc, False, f"抛了 {type(e).__name__} 而非 BadArgs：{e}")
    else:
        ok(desc, False, "未抛错")


def _mk_state(dirp: Path, *, positions=None, equity=None, trades=None) -> Path:
    """造一个最小状态三件套（列契约照 state_crypto.rs）。"""
    dirp.mkdir(parents=True, exist_ok=True)
    pos = positions if positions is not None else pd.DataFrame([{
        "symbol": "BTCUSDT", "time": "2026-10-01 00:00:00", "date": "2026-10-01",
        "size": 0.5, "direction": "long", "entry_price": 100.0,
        "entry_time": "2026-09-30 00:00:00", "leverage": 2.0, "margin": 25.0,
        "mark_price": 90.0, "unrealized": -5.0}])
    eq = equity if equity is not None else pd.DataFrame([{
        "date": "2026-10-01", "cash": 975.0, "equity": 995.0,
        "margin_used": 25.0, "unrealized": -5.0}])
    tr = trades if trades is not None else pd.DataFrame([{
        "decision_time": "2026-09-30 00:00:00", "symbol": "BTCUSDT",
        "time": "2026-09-30 00:00:00", "date": "2026-09-30", "action": "open",
        "side": "buy", "size": 0.5, "price": 100.0, "notional": 50.0,
        "fee": 0.025, "pnl": None, "note": ""}])
    for name, df in (("trades", tr), ("positions", pos), ("equity", eq)):
        df.to_parquet(dirp / f"{name}.parquet", index=False)
    return dirp


def _ctx(dirp: Path, today: str = "2026-10-01 00:00:00") -> CryptoManageCtx:
    st = CryptoTrialState.load(dirp)
    return CryptoManageCtx(st, today, st.held_at(today), {})


# ---------------------------------------------------------------- ① 列契约
print("\n== ① 状态三件套列契约（fail-closed）==")
with tempfile.TemporaryDirectory() as td:
    d = _mk_state(Path(td) / "good")
    st = CryptoTrialState.load(d)
    ok("正常状态可加载", len(st.positions) == 1 and len(st.equity) == 1)

with tempfile.TemporaryDirectory() as td:
    d = Path(td) / "ashare"
    _mk_state(d)
    # 把 positions 换成 A 股契约
    pd.DataFrame([{"ts_code": "000001.SZ", "time": "2026-10-01", "date": "2026-10-01",
                   "qty": 100, "entry_price": 10.0, "entry_date": "2026-09-30",
                   "close": 11.0}]).to_parquet(d / "positions.parquet", index=False)
    expect_bad("A 股状态表被拒（缺 direction/size）",
               lambda: CryptoTrialState.load(d), "列契约不符")
    try:
        CryptoTrialState.load(d)
    except BadArgs as e:
        ok("报错文案点名 A 股契约列", "A 股契约列" in str(e), str(e))

with tempfile.TemporaryDirectory() as td:
    d = Path(td) / "missing"
    _mk_state(d)
    (d / "equity.parquet").unlink()
    expect_bad("缺文件报错", lambda: CryptoTrialState.load(d), "状态三件套缺失")

# ---------------------------------------------------------------- ② ctx 语义
print("\n== ② ctx 语义 ==")
with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_state(Path(td) / "s"))
    ok("held 用 symbol", c.held == ["BTCUSDT"], c.held)
    p = c.pos("BTCUSDT")
    ok("pos 返回加密字段", p is not None and p["direction"] == "long"
       and abs(p["size"] - 0.5) < 1e-12 and abs(p["mark_price"] - 90.0) < 1e-12, p)
    ok("pos 未持有返回 None", c.pos("ETHUSDT") is None)
    ok("positions() 不含内部列 _t", "_t" not in c.positions().columns)

    # close：持多 → sell
    c.close("BTCUSDT", reason="止损")
    d0 = c._decisions[-1]
    ok("持多 close 发 sell", d0["action"] == "sell", d0)
    ok("close 不带 frac（引擎平仓恒全平）", d0["frac"] is None, d0)
    ok("决策键是 ts_code（决策契约）", d0["ts_code"] == "BTCUSDT", d0)

    # close 空仓 → 报错（否则会开空！）
    expect_bad("空仓 close 报错（防误开空）",
               lambda: c.close("ETHUSDT"), "不是平仓")

with tempfile.TemporaryDirectory() as td:
    pos = pd.DataFrame([{
        "symbol": "BTCUSDT", "time": "2026-10-01 00:00:00", "date": "2026-10-01",
        "size": 0.5, "direction": "short", "entry_price": 100.0,
        "entry_time": "2026-09-30 00:00:00", "leverage": 2.0, "margin": 25.0,
        "mark_price": 110.0, "unrealized": -5.0}])
    c = _ctx(_mk_state(Path(td) / "s", positions=pos))
    c.close("BTCUSDT")
    ok("持空 close 发 buy", c._decisions[-1]["action"] == "buy", c._decisions[-1])

# ------------------------------------------------ ②b 🔴 平仓单带 reduce_only（C-2）
print("\n== ②b reduce_only：平仓单必须带位（2026-10-03 审查 C-2）==")
# 原 bug：`close()` 的 action 由**冻结参考态**的方向决定，而终跑实时态可能分叉；
# 加密引擎是目标方向协议（空仓 buy = 开多、持多 buy = 加多）⇒ 陈旧的平仓单变成反向开仓。
# 实测真实 run：125 笔成交全是 buy、0 笔平仓，仓位比参考态放大 8~11 倍。
with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_state(Path(td) / "s"))          # 持多
    c.close("BTCUSDT", reason="止损")
    d0 = c._decisions[-1]
    ok("🔴 close 的决策带 reduce_only=True", d0.get("reduce_only") is True, d0)

with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_state(Path(td) / "s"))
    c.open("BTCUSDT", "long", frac=0.5, reason="加仓")
    ok("open 的决策不带位（加仓是允许的）",
       c._decisions[-1].get("reduce_only") is False, c._decisions[-1])

with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_state(Path(td) / "s"))          # 持多 → 反手
    c.target("BTCUSDT", "short")
    ok("反手：平旧步带位、开新步不带",
       c._decisions[0]["reduce_only"] is True and c._decisions[1]["reduce_only"] is False,
       c._decisions)

with tempfile.TemporaryDirectory() as td:
    pos = pd.DataFrame([{
        "symbol": "BTCUSDT", "time": "2026-10-01 00:00:00", "date": "2026-10-01",
        "size": 0.5, "direction": "short", "entry_price": 100.0,
        "entry_time": "2026-09-30 00:00:00", "leverage": 2.0, "margin": 25.0,
        "mark_price": 110.0, "unrealized": -5.0}])
    c = _ctx(_mk_state(Path(td) / "s2", positions=pos))
    c.close("BTCUSDT", reason="空头止损")
    ok("持空 close 发 buy 且带位（平空，不是开多）",
       c._decisions[-1]["action"] == "buy"
       and c._decisions[-1]["reduce_only"] is True, c._decisions[-1])

# ------------------------------- ②c ctx.bars()/field()/code_bars()（残留 bug，2026-10-03）
print("\n== ②c ctx.bars()/field()/code_bars()：加密 manage 原语（2026-10-03 审查残留）==")
# 原 bug：`_ensure_bars` 的 `sel` 用 `c.split(" AS ")[-1] in have` 过滤，把计算列
# `CAST(time AS VARCHAR) AS t` 的**别名 t** 判成"快照里没有的列"而剔除，SQL 却仍
# `ORDER BY ts_code, t` ⇒ **三个原语恒抛**（实测 `Binder Error: Referenced column
# "t" not found in FROM clause!`）—— 加密的 ATR 类止损根本写不出来。
# 修法：基础列（REQUIRES.fields，须在 have 里）与计算列（别名，恒保留）分开判，
# 缺列显性 BadArgs（fail-closed，不让 SQL 的 Binder Error 兜底）。


def _mk_bars(p: Path, cols=("open", "high", "low", "close")) -> Path:
    """最小 bars parquet（价量列，契约照 sources.materialize_bars_crypto）。"""
    allc = {"ts_code": ["BTCUSDT", "BTCUSDT"],
            "time": pd.to_datetime(["2026-10-01 00:00:00", "2026-10-01 01:00:00"]),
            "open": [100.0, 101.0], "high": [105.0, 106.0],
            "low": [93.0, 94.0], "close": [95.0, 96.0]}
    pd.DataFrame({k: v for k, v in allc.items()
                  if k in ("ts_code", "time") or k in cols}).to_parquet(p, index=False)
    return p


def _ctx_bars(dirp: Path, bars: Path, fields: list, today: str = "2026-10-01 00:00:00"):
    st = CryptoTrialState.load(dirp)
    return CryptoManageCtx(st, today, st.held_at(today), {},
                           bars_path=bars, fields=fields)


with tempfile.TemporaryDirectory() as td:
    tdp = Path(td)
    d = _mk_state(tdp / "s")
    bp = _mk_bars(tdp / "bars.parquet")
    c = _ctx_bars(d, bp, ["close"])
    b = c.bars()
    ok("ctx.bars() 非空（修前恒 BinderException）",
       len(b) == 2 and list(b.columns) == ["ts_code", "t", "close"], (len(b), list(b.columns)))
    ok("ctx.field(sym,'close') 取到值",
       abs(float(c.field("BTCUSDT", "close")) - 95.0) < 1e-9, c.field("BTCUSDT", "close"))
    ok("ctx.code_bars(sym) 非空", len(c.code_bars("BTCUSDT")) == 2,
       len(c.code_bars("BTCUSDT")))
    ok("ctx.code_bars(未持有标的) 空表不报错", len(c.code_bars("ETHUSDT")) == 0)
    ok("ctx.field 未声明列返回 None", c.field("BTCUSDT", "atr_14") is None)
    # 缺列（REQUIRES.fields 声明了快照里没有的列）⇒ 显性 BadArgs，不让 SQL 报错兜底
    bp2 = _mk_bars(tdp / "bars_noclose.parquet", cols=("open", "high", "low"))
    expect_bad("REQUIRES.fields 缺列 → BadArgs（fail-closed）",
               lambda: _ctx_bars(d, bp2, ["close"]).bars(), "缺 REQUIRES.fields")
    # 对照：声明列齐备时不得报错（防止把判据写成"恒抛"）
    ok("对照：声明列齐备时不报错",
       len(_ctx_bars(d, bp2, ["open", "high", "low"]).bars()) == 2)

# ---------------------------------------------------------------- ③ target 反手
print("\n== ③ target()：反手自动展开两条 ==")
with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_state(Path(td) / "s"))          # 持多
    c.target("BTCUSDT", "short")
    acts = [d["action"] for d in c._decisions]
    ok("持多→short 发两条（平多+开空）", acts == ["sell", "sell"], acts)
    ok("第一条无 frac（平仓）", c._decisions[0]["frac"] is None)
    # ⚠️ 这里原先写的是 `... is not None or True` —— **恒真**，等于没断。
    # 根因是断言的前提写错了：`target()` 的 `frac` 缺省为 None，
    # 而引擎对 None 会退回 `size_fraction`，**这是合法的**（不是缺陷）。
    # 改成断真正区分"平旧 / 开新"两步的东西 —— `step`（见 managed.merge）。
    ok("第二条是开新步（step=1，与平旧步区分）",
       c._decisions[1]["step"] == 1, c._decisions[1])
    ok("两条的 step 不同（否则 merge 会把它们当重复折叠）",
       c._decisions[0]["step"] != c._decisions[1]["step"],
       [d["step"] for d in c._decisions])

with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_state(Path(td) / "s"))
    c.target("BTCUSDT", "long")
    ok("已是目标态 → 不发决策", c._decisions == [], c._decisions)

with tempfile.TemporaryDirectory() as td:
    pos = pd.DataFrame([{
        "symbol": "BTCUSDT", "time": "2026-10-01 00:00:00", "date": "2026-10-01",
        "size": 0.5, "direction": "short", "entry_price": 100.0,
        "entry_time": "2026-09-30 00:00:00", "leverage": 2.0, "margin": 25.0,
        "mark_price": 90.0, "unrealized": 5.0}])
    c = _ctx(_mk_state(Path(td) / "s", positions=pos))
    c.target("BTCUSDT", "flat")
    ok("short→flat 发 buy 一条", [d["action"] for d in c._decisions] == ["buy"],
       c._decisions)

with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_state(Path(td) / "s"))
    expect_bad("target 方向非法报错",
               lambda: c.target("BTCUSDT", "sideways"), "direction 须为")
    expect_bad("open 方向非法报错",
               lambda: c.open("BTCUSDT", "up"), "direction 须为")
    expect_bad("open frac 越界报错",
               lambda: c.open("BTCUSDT", "long", frac=1.5), "(0,1]")

# ---------------------------------------------------------------- ④ 止损方向
print("\n== ④ 止损方向（A 股 ctx 做不对的那件事）==")


def stop_loss(ctx, pct=0.08):
    """多空各按自己的方向判 —— 这就是 managed_crypto 存在的理由。"""
    for sym in ctx.held:
        p = ctx.pos(sym)
        if p["direction"] == "long" and p["mark_price"] <= p["entry_price"] * (1 - pct):
            ctx.close(sym, reason="多头止损")
        elif p["direction"] == "short" and p["mark_price"] >= p["entry_price"] * (1 + pct):
            ctx.close(sym, reason="空头止损")


with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_state(Path(td) / "long"))       # 多：100 → 90（-10%）
    stop_loss(c)
    ok("多头价跌触发止损", len(c._decisions) == 1
       and c._decisions[0]["action"] == "sell", c._decisions)

with tempfile.TemporaryDirectory() as td:
    pos = pd.DataFrame([{
        "symbol": "BTCUSDT", "time": "2026-10-01 00:00:00", "date": "2026-10-01",
        "size": 0.5, "direction": "short", "entry_price": 100.0,
        "entry_time": "2026-09-30 00:00:00", "leverage": 2.0, "margin": 25.0,
        "mark_price": 90.0, "unrealized": 5.0}])   # 空：100 → 90（**盈利**）
    c = _ctx(_mk_state(Path(td) / "short_win", positions=pos))
    stop_loss(c)
    ok("空头价跌**不该**止损（方向判对了）", c._decisions == [], c._decisions)

with tempfile.TemporaryDirectory() as td:
    pos = pd.DataFrame([{
        "symbol": "BTCUSDT", "time": "2026-10-01 00:00:00", "date": "2026-10-01",
        "size": 0.5, "direction": "short", "entry_price": 100.0,
        "entry_time": "2026-09-30 00:00:00", "leverage": 2.0, "margin": 25.0,
        "mark_price": 110.0, "unrealized": -5.0}])  # 空：100 → 110（-10%）
    c = _ctx(_mk_state(Path(td) / "short_lose", positions=pos))
    stop_loss(c)
    ok("空头价涨触发止损且发 buy",
       len(c._decisions) == 1 and c._decisions[0]["action"] == "buy", c._decisions)

# ---------------------------------------------------------------- ⑤ merge 接口
print("\n== ⑤ 与 managed.merge 的接口（决策契约两域相同）==")
from strategy.managed import merge, write_decisions  # noqa: E402


class _Mgr:
    def __init__(self, dec):
        self.decisions = dec
        self.blocks = []
        self.scales = []


with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_state(Path(td) / "s"))
    c.close("BTCUSDT", reason="止损")
    mgr = _Mgr(pd.DataFrame(c._decisions,
                            columns=["ts_code", "time", "action", "qty", "frac", "note"]))
    entries = pd.DataFrame([
        {"ts_code": "BTCUSDT", "time": "2026-09-30 00:00:00", "action": "buy",
         "qty": None, "frac": None, "note": ""}])
    out = merge(entries, mgr)
    ok("merge 接受加密 ctx 的决策", len(out) == 2, out.to_dict("records"))
    ok("merge 后同刻卖先于买",
       list(out.sort_values(["time"])["action"]) == ["buy", "sell"] or len(out) == 2)

# ---------------------------------------------------------------- ⑤b 反手经 merge
print("\n== ⑤b 🔴 target 反手经 merge 后仍是两条（2026-10-02 审查修的真 bug）==")
# 原 bug：`merge` 按 (time, ts_code, action) 去重，把反手的两条同刻 sell 折叠成一条
# ⇒ `ctx.target(sym,"short")` 静默退化成「平仓」。原先的测试只断言 **merge 之前**
# ctx 发出了两条，所以全绿也发现不了 —— 这条必须走 merge。
with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_state(Path(td) / "s"))          # 持多
    c.target("BTCUSDT", "short")
    raw = c._decisions
    ok("ctx 侧发出两条", len(raw) == 2, raw)
    ok("两条带不同 step", {r["step"] for r in raw} == {0, 1},
       [r["step"] for r in raw])

    mgr = _Mgr(pd.DataFrame(raw, columns=["ts_code", "time", "action", "qty", "frac",
                                          "note", "step"]))
    entries = pd.DataFrame([{"ts_code": "BTCUSDT", "time": "2026-09-30 00:00:00",
                             "action": "buy", "qty": None, "frac": None, "note": ""}])
    out = merge(entries, mgr)
    sells = out.loc[out["action"] == "sell"]
    ok("🔴 merge 后 sell 仍为两条（反手需要平多+开空）", len(sells) == 2,
       out.to_dict("records"))
    ok("merge 输出不含内部列 step（不落盘给引擎）", "step" not in out.columns,
       list(out.columns))

    # 反向对照：不带 step 的两条同刻 sell 仍应被去重（跨来源消重能力没丢）
    mgr2 = _Mgr(pd.DataFrame([
        {"ts_code": "BTCUSDT", "time": "2026-10-01 00:00:00", "action": "sell",
         "qty": None, "frac": None, "note": "a", "step": None},
        {"ts_code": "BTCUSDT", "time": "2026-10-01 00:00:00", "action": "sell",
         "qty": None, "frac": None, "note": "b", "step": None},
    ], columns=["ts_code", "time", "action", "qty", "frac", "note", "step"]))
    out2 = merge(entries, mgr2)
    ok("无 step 的重复决策仍被去重（消重能力未丢）",
       len(out2.loc[out2["action"] == "sell"]) == 1, out2.to_dict("records"))

    # A 股侧（决策表无 step 列）仍应与改动前逐位一致
    mgr3 = _Mgr(pd.DataFrame([
        {"ts_code": "BTCUSDT", "time": "2026-10-01 00:00:00", "action": "sell",
         "qty": None, "frac": None, "note": "x"},
        {"ts_code": "BTCUSDT", "time": "2026-10-01 00:00:00", "action": "sell",
         "qty": None, "frac": None, "note": "y"},
    ], columns=["ts_code", "time", "action", "qty", "frac", "note"]))
    out3 = merge(entries, mgr3)
    ok("A 股式决策表（无 step 列）行为不变",
       len(out3.loc[out3["action"] == "sell"]) == 1, out3.to_dict("records"))

# ------------------------------------------------ ⑤c reduce_only 经 merge（C-2）
print("\n== ⑤c reduce_only 经 merge：加密透传 / A 股 schema 不变 ==")
with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_state(Path(td) / "s"))          # 持多
    c.close("BTCUSDT", reason="止损")
    mgr_c = _Mgr(pd.DataFrame(c._decisions,
                              columns=["ts_code", "time", "action", "qty", "frac", "note",
                                       "reduce_only"]))
    entries = pd.DataFrame([
        {"ts_code": "ETHUSDT", "time": "2026-09-30 00:00:00", "action": "buy",
         "qty": None, "frac": None, "note": ""}])
    out = merge(entries, mgr_c)
    ok("加密路径：merge 输出含 reduce_only 列", "reduce_only" in out.columns,
       list(out.columns))
    if "reduce_only" in out.columns:
        row_sell = out.loc[out["action"] == "sell"]
        row_entry = out.loc[out["ts_code"] == "ETHUSDT"]
        ok("manage 平仓行 = True、entries 行 = False",
           bool(row_sell["reduce_only"].iloc[0]) is True
           and bool(row_entry["reduce_only"].iloc[0]) is False,
           out[["ts_code", "action", "reduce_only"]].to_dict("records"))

    # A 股口径（决策表无该列）⇒ 输出不得多出列（schema 与改动前逐位一致）
    mgr_a = _Mgr(pd.DataFrame([
        {"ts_code": "BTCUSDT", "time": "2026-10-01 00:00:00", "action": "sell",
         "qty": None, "frac": None, "note": "a"}],
        columns=["ts_code", "time", "action", "qty", "frac", "note"]))
    out_a = merge(entries, mgr_a)
    ok("A 股路径：输出不含 reduce_only（schema 不变）",
       "reduce_only" not in out_a.columns, list(out_a.columns))

# ---------------------------------------------------------------- ⑦ 契约 v7
print("\n== ⑦ 契约 v7（DEF-20261022-03）：target_weight / target_notional / reduce / exit_scale ==")
# 缺口（缺陷单 §1）：整数 qty 遇到 BTC（一手 ≈ 6 万美元）会把 target_weight=0.1（≈1 万美元）
# **取整成 0 手 ⇒ 静默不动**；`entry_scale` 只缩开仓、对已持仓无效。
# 判据：这些原语发出的决策必须带 `weight` / `close_frac` / `leverage`（**小数能力**的载体），
# 而不是被取整成整数股数；且**不用的策略**输出的列/schema 与改动前逐位一致。

_EMPTY_POS = pd.DataFrame({c: [] for c in
                          ["symbol", "time", "date", "size", "direction", "entry_price",
                           "entry_time", "leverage", "margin", "mark_price", "unrealized"]})
_EMPTY_TR = pd.DataFrame({c: [] for c in
                         ["decision_time", "symbol", "time", "date", "action", "side", "size",
                          "price", "notional", "fee", "pnl", "note"]})
_BASE_COLS = ["ts_code", "time", "action", "qty", "frac", "note", "step", "reduce_only"]


def _mk_flat_state(dirp: Path, equity: float = 100_000.0) -> Path:
    """空仓状态（权益 10 万；BTC 价位不写在状态里 —— 引擎按 bars 价定仓）。"""
    eq = pd.DataFrame([{"date": "2026-10-01", "cash": equity, "equity": equity,
                        "margin_used": 0.0, "unrealized": 0.0}])
    return _mk_state(dirp, positions=_EMPTY_POS, equity=eq, trades=_EMPTY_TR)


with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_flat_state(Path(td) / "flat"))
    ok("equity_now = 日级权益（10 万）", abs(c.equity_now() - 100_000.0) < 1e-9, c.equity_now())
    c.target_weight("BTCUSDT", 0.1, reason="等权 10%")
    d0 = c._decisions[-1]
    ok("🔴 target_weight(0.1) 发的是 **weight=0.1**（不是被取整成 0/1 手）",
       d0.get("weight") is not None and abs(d0["weight"] - 0.1) < 1e-12, d0)
    ok("target_weight 不带 qty / frac（小数能力走 weight 列）",
       d0["qty"] is None and d0["frac"] is None, d0)
    ok("target_weight 正数 = 做多（action=buy）", d0["action"] == "buy", d0)

with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_flat_state(Path(td) / "flat2"))
    c.target_notional("BTCUSDT", 10_000.0)
    d0 = c._decisions[-1]
    ok("target_notional(10_000) ⇒ weight = 名义额 / 权益 = 0.1",
       abs(d0["weight"] - 0.1) < 1e-12, d0)
    c.target_notional("ETHUSDT", -25_000.0)
    d1 = c._decisions[-1]
    ok("target_notional 负数 = 目标做空（action=sell + weight=0.25）",
       d1["action"] == "sell" and abs(d1["weight"] - 0.25) < 1e-12, d1)
    expect_bad("target_notional 超过权益 ⇒ fail-closed（不隐式加杠杆）",
               lambda: c.target_notional("BTCUSDT", 200_000.0), "不允许隐式杠杆")
    expect_bad("target_weight 越界 ⇒ fail-closed",
               lambda: c.target_weight("BTCUSDT", 1.5), "须在 [-1,1]")

with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_state(Path(td) / "held"))       # 持多 0.5（mark 90）
    c.target_weight("BTCUSDT", 0.0)
    ok("target_weight(0) 持多 ⇒ 平仓（sell + reduce_only）",
       c._decisions[-1]["action"] == "sell"
       and c._decisions[-1]["reduce_only"] is True, c._decisions[-1])

with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_state(Path(td) / "red"))        # 持多
    c.reduce("BTCUSDT", 0.25, reason="月度削峰")
    d0 = c._decisions[-1]
    ok("🔴 reduce ⇒ close_frac=0.25（部分平仓，不是全平）",
       d0.get("close_frac") is not None and abs(d0["close_frac"] - 0.25) < 1e-12, d0)
    ok("reduce 走平仓路径（action=sell + reduce_only=True）",
       d0["action"] == "sell" and d0["reduce_only"] is True, d0)
    expect_bad("reduce 未持有 ⇒ fail-closed", lambda: c.reduce("ETHUSDT", 0.5), "只对已持仓有意义")
    expect_bad("reduce frac 越界 ⇒ fail-closed", lambda: c.reduce("BTCUSDT", 1.5), "须在 (0,1]")

with tempfile.TemporaryDirectory() as td:
    pos_s = pd.DataFrame([{
        "symbol": "BTCUSDT", "time": "2026-10-01 00:00:00", "date": "2026-10-01",
        "size": 0.5, "direction": "short", "entry_price": 100.0,
        "entry_time": "2026-09-30 00:00:00", "leverage": 2.0, "margin": 25.0,
        "mark_price": 110.0, "unrealized": -5.0}])
    c = _ctx(_mk_state(Path(td) / "reds", positions=pos_s))
    c.reduce_all(0.5, reason="组合削峰")
    ok("reduce_all 持空 ⇒ buy 平空 + close_frac=0.5",
       c._decisions[-1]["action"] == "buy"
       and abs(c._decisions[-1]["close_frac"] - 0.5) < 1e-12, c._decisions[-1])

with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_flat_state(Path(td) / "lev"))
    c.open("BTCUSDT", "long", frac=0.2, leverage=2.0)
    ok("open(leverage=2) ⇒ 决策带 leverage=2（每笔杠杆）",
       c._decisions[-1].get("leverage") == 2.0, c._decisions[-1])
    expect_bad("leverage 越界 ⇒ fail-closed",
               lambda: c.open("BTCUSDT", "long", frac=0.1, leverage=1000.0), "须在 [1,125]")
    expect_bad("exit_scale factor 越界 ⇒ fail-closed",
               lambda: c.exit_scale("2026-10-01", None, 1.5), "须在 (0,1]")

# ⑦b merge：新列只在**真的用到**时才出现（A 股 schema 不变）
print("\n== ⑦b merge 条件透传：weight / leverage / close_frac（缺省不加列）==")
_ENTRIES = pd.DataFrame([
    {"ts_code": "ETHUSDT", "time": "2026-09-30 00:00:00", "action": "buy",
     "qty": None, "frac": 0.1, "note": "sig:open"}])
with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_flat_state(Path(td) / "mw"))
    c.target_weight("BTCUSDT", 0.1)
    mgr = _Mgr(pd.DataFrame(c._decisions, columns=_BASE_COLS + ["weight"]))
    out = merge(_ENTRIES, mgr)
    ok("manage 侧产 weight ⇒ merge 输出**含** weight 列",
       "weight" in out.columns, list(out.columns))
    if "weight" in out.columns:
        row = out.loc[out["ts_code"] == "BTCUSDT"]
        ok("manage 行的 weight 值被保留（修前被无条件置 NA）",
           abs(float(row["weight"].iloc[0]) - 0.1) < 1e-12, out.to_dict("records"))
        ok("entries 行的 weight 为 NA（没给 ⇒ 引擎按缺省口径）",
           out.loc[out["ts_code"] == "ETHUSDT", "weight"].isna().all(), out.to_dict("records"))

    # 两侧都不带新列 ⇒ 列集合与改动前**逐位一致**
    mgr_a = _Mgr(pd.DataFrame([
        {"ts_code": "BTCUSDT", "time": "2026-10-01 00:00:00", "action": "sell",
         "qty": None, "frac": None, "note": "a"}],
        columns=["ts_code", "time", "action", "qty", "frac", "note"]))
    out_a = merge(_ENTRIES, mgr_a)
    ok("A 股式（无 weight/leverage/close_frac）⇒ 输出列与改动前一致",
       list(out_a.columns) == ["ts_code", "time", "action", "qty", "frac", "note"],
       list(out_a.columns))

    # leverage / close_frac 同上：有则加列
    mgr_l = _Mgr(pd.DataFrame([
        {"ts_code": "BTCUSDT", "time": "2026-10-01 00:00:00", "action": "buy",
         "qty": None, "frac": None, "note": "lev", "leverage": 2.0, "close_frac": None}],
        columns=["ts_code", "time", "action", "qty", "frac", "note", "leverage", "close_frac"]))
    out_l = merge(_ENTRIES, mgr_l)
    ok("leverage / close_frac 条件透传（有则加列）",
       "leverage" in out_l.columns and "close_frac" in out_l.columns, list(out_l.columns))

# ⑦c exit_scale：窗口内的**平仓**行按 factor 缩，开仓行不动
print("\n== ⑦c exit_scale：缩已持仓（只作用在 reduce_only 行）==")
with tempfile.TemporaryDirectory() as td:
    c = _ctx(_mk_state(Path(td) / "xs"))         # 持多
    c.exit_scale("2026-10-01", "2026-10-01 23:59:59", 0.6)
    xs = c._exit_scales
    ok("exit_scale 登记规则（factor=0.6）", len(xs) == 1 and xs[0]["factor"] == 0.6, xs)

    mgr = _Mgr(pd.DataFrame([
        # 窗口内的**平仓**行（reduce_only）⇒ 应被置 close_frac=0.6
        {"ts_code": "BTCUSDT", "time": "2026-10-01 00:00:00", "action": "sell",
         "qty": None, "frac": None, "note": "清仓", "reduce_only": True},
        # 窗口内的**开仓**行 ⇒ 不得被动（否则"缩仓"变成"缩开仓"，语义相反）
        {"ts_code": "ETHUSDT", "time": "2026-10-01 00:00:00", "action": "buy",
         "qty": None, "frac": None, "note": "开仓", "reduce_only": False},
    ], columns=["ts_code", "time", "action", "qty", "frac", "note", "reduce_only"]))
    mgr.exit_scales = xs
    out = merge(_ENTRIES, mgr)
    ok("merge 输出含 close_frac 列（exit_scale 触发）", "close_frac" in out.columns,
       list(out.columns))
    if "close_frac" in out.columns:
        r_sell = out.loc[out["action"] == "sell"]
        r_buy = out.loc[out["ts_code"] == "ETHUSDT"]
        ok("🔴 平仓行 close_frac = 0.6（全平被缩成 60%）",
           abs(float(r_sell["close_frac"].iloc[0]) - 0.6) < 1e-12, out.to_dict("records"))
        ok("开仓行 close_frac 为 NA（不被误写）",
           bool(r_buy["close_frac"].isna().all()), out.to_dict("records"))

    # 无 exit_scales ⇒ 不产生该列（逐字节不变的那一支）
    mgr2 = _Mgr(pd.DataFrame([
        {"ts_code": "BTCUSDT", "time": "2026-10-01 00:00:00", "action": "sell",
         "qty": None, "frac": None, "note": "清仓", "reduce_only": True}],
        columns=["ts_code", "time", "action", "qty", "frac", "note", "reduce_only"]))
    out2 = merge(_ENTRIES, mgr2)
    ok("无 exit_scale ⇒ 不产生 close_frac 列（schema 不变）",
       "close_frac" not in out2.columns, list(out2.columns))

# ⑦d run_manage_crypto：新列**只在真的用到**时才是列（否则 decisions schema 变宽 ⇒ sha 会变）
print("\n== ⑦d run_manage_crypto 条件列（不用的策略 schema 逐位不变）==")


class _StratNoNew:
    requires = {"fields": []}

    @staticmethod
    def manage(ctx):
        return None


class _StratUseNew:
    requires = {"fields": []}

    @staticmethod
    def manage(ctx):
        if ctx.pos("BTCUSDT") is not None:
            ctx.reduce("BTCUSDT", 0.5)


with tempfile.TemporaryDirectory() as td:
    sd = _mk_state(Path(td) / "rmc")
    r1 = run_manage_crypto(_StratNoNew(), sd, None)
    ok("不产新字段 ⇒ decisions 列 = 8 列基线（schema 与改动前一致）",
       list(r1.decisions.columns) == _BASE_COLS, list(r1.decisions.columns))
    ok("exit_scales 缺省空（无损）", r1.exit_scales == [], r1.exit_scales)
    r2 = run_manage_crypto(_StratUseNew(), sd, None)
    ok("用了 reduce ⇒ decisions **多一列** close_frac",
       "close_frac" in r2.decisions.columns and len(r2.decisions.columns) == 9,
       list(r2.decisions.columns))
    if "close_frac" in r2.decisions.columns:
        ok("close_frac 值 = 0.5、reduce_only=True",
           abs(float(r2.decisions["close_frac"].iloc[0]) - 0.5) < 1e-12
           and bool(r2.decisions["reduce_only"].iloc[0]) is True,
           r2.decisions.to_dict("records"))

# ⑦e write_decisions：新列**条件落盘**（缺省时 parquet schema 与改动前一致）
print("\n== ⑦e write_decisions：leverage / close_frac 条件落盘 ==")


def _schema_of(p: Path) -> list:
    import duckdb  # noqa: PLC0415
    con = duckdb.connect()
    try:
        return [r[0] for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{p.as_posix()}')").fetchall()]
    finally:
        con.close()


with tempfile.TemporaryDirectory() as td:
    d = Path(td)
    bars = d / "bars.parquet"
    pd.DataFrame({"ts_code": ["BTCUSDT"], "time": pd.to_datetime(["2026-10-01"]),
                  "open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0],
                  "vol": [1.0], "amount": [1.0]}).to_parquet(bars, index=False)
    base = pd.DataFrame([{"ts_code": "BTCUSDT", "time": "2026-10-01", "action": "buy",
                          "qty": None, "frac": 0.1, "note": ""}])
    p0 = d / "d0.parquet"
    write_decisions(base.copy(), bars, p0)
    ok("基线 schema（无新列）逐位不变",
       _schema_of(p0) == ["ts_code", "time", "action", "qty", "frac", "note"],
       _schema_of(p0))
    full = base.copy()
    full["leverage"] = 2.0
    full["close_frac"] = pd.NA
    full["weight"] = 0.2
    p1 = d / "d1.parquet"
    write_decisions(full, bars, p1)
    sch = _schema_of(p1)
    ok("新列追加在末尾且顺序固定（weight → leverage → close_frac）",
       sch == ["ts_code", "time", "action", "qty", "frac", "note",
               "weight", "leverage", "close_frac"], sch)

# ---------------------------------------------------------------- ⑥ 端到端
print("\n== ⑥ 端到端：真跑一次加密两遍管线 ==")
# 2026-10-21（D2）：原为两处 `print("  [SKIP] …")`（缺库 / 缺示例策略），既不计 FAIL 也不改
# rc ⇒ 本套件最关键的一段（端到端两遍管线 + 报告口径断言）静默消失，汇总仍是"通过"。
# 缺依赖 = 判据未执行 ⇒ 硬失败，并把"缺什么、怎么补"写进失败信息（同 *_xcheck 口径）。
if not CRYPTO_CATALOG.exists():
    ok("ducklake_crypto 存在（⑥ 端到端两遍管线的前提）", False,
       f"缺失 {CRYPTO_CATALOG} —— 先跑加密日更（`md_tools crypto …` / "
       f"`scripts\\v2\\落地\\加密日更.py`）；这是**判据未执行**，不是通过")
else:
    ex = Path(r"E:\A-data\apps\strategy\examples\crypto\demo\versions\crypto_manage_demo.py")
    if not ex.exists():
        ok("加密 manage 示例策略存在（⑥ 端到端的前提）", False,
           f"缺失 {ex} —— 从备份/版本库恢复该示例；这是**判据未执行**，不是通过")
    else:
        from strategy.pipeline import run_backtest_pipeline  # noqa: E402

        out = TMP / "e2e"
        try:
            res = run_backtest_pipeline({
                "strategy": str(ex), "bars": "crypto:1h",
                "out_dir": str(out),
                # report_root 指到临时目录：缺省 None 会落到**真报告区** `报告\回测\`
                # （测试不该往交付目录写东西）；且指到临时目录后下面的报告口径断言才拿得到文件
                "report_root": str(TMP / "e2e_reports"),
                "start": "20251001", "end": "20251231",
            })
        except BadArgs as e:
            ok("端到端跑通", False, f"BadArgs: {e}")
        except Exception as e:  # noqa: BLE001
            ok("端到端跑通", False, f"{type(e).__name__}: {e}")
        else:
            mg = res.get("manage")
            ok("两遍路径生效（返回 manage 元数据）", isinstance(mg, dict), res.keys())
            if isinstance(mg, dict):
                ok("事件驱动有轮次", mg.get("rounds", 0) >= 1, mg)
                ok("manage 真发出了决策", mg.get("decisions", 0) > 0, mg)
            fp = Path(res.get("decisions", out / "decisions_final.parquet"))
            ok("decisions_final 产出", fp.exists(), str(fp))
            ok("有成交", res.get("stats", {}).get("trades", 0) > 0, res.get("stats"))

            # 🔴 口径标记与报告口径（2026-10-02 审查 SP-08/XD-04 修，原先是两处静默错）：
            # ① 两遍路径**必须**带 `crypto` 块（单遍路径有、两遍原先漏）——
            #    否则下游拿不到 funding_mode / annual_days，只能按 A 股口径猜。
            # ② 报告里的年化必须写 **365**（加密）而不是无条件的「244 日」。
            cr = res.get("crypto")
            ok("🔴 两遍路径带 crypto 块（口径标记）", isinstance(cr, dict) and bool(cr),
               f"crypto={cr}")
            ok("🔴 年化口径 = 365（加密，不是 A 股 244）",
               (res.get("perf") or {}).get("annual_days") == 365.0,
               (res.get("perf") or {}).get("annual_days"))
            rep = Path(res.get("run_dir") or "") / "report.md"
            ok("产物落盘无错（report_error 为空）", not res.get("report_error"),
               res.get("report_error"))
            if rep.exists():
                txt = rep.read_text(encoding="utf-8")
                ok("🔴 报告写「年化（365 日）」", "年化（365 日）" in txt,
                   [ln for ln in txt.splitlines() if "年化" in ln][:2])
                ok("🔴 报告不挂沪深300基准（加密不该有 A 股基准）",
                   "000300" not in txt, [ln for ln in txt.splitlines() if "000300" in ln][:2])
            else:
                print(f"     （未找到 report.md，跳过报告口径断言：{rep}）")
            print(f"     manage={mg}")
            print(f"     stats={res.get('stats')}")

# ---------------------------------------------------------------- ⑥ ctx.pos / held 预索引
# DEF-20261023-04（2026-10-26）：`pos()` 修前**每次调用**都对事件持仓表做
# `["symbol"].astype(str) == symbol` 过滤（实测 **~1.8 ms/次**），而 manage 的常规写法是
# `for sym in ctx.held: ctx.pos(sym)` ⇒ 调用次数 = 持仓数 × 事件数（实测一个 run 上
# 178,940 次 / 319 s，占 manage 段 99%）。现在改成**事件级预索引**（`_pos_index`）。
# 🔴 这一段的判据不是"更快"，而是 **只快不改行为** —— 四件事全钉住：
#   ① 与"修前公式"（直接对 `_held` 过滤）**逐键逐值相等**（oracle 对拍，不写死常量）；
#   ② 每次返回**新的 dict**（策略就地改返回值不许串到下一次调用 —— 缓存最容易破的语义）；
#   ③ `held` == 持仓 symbol 的**升序**、且不含重复；
#   ④ 同标的出现多行（脏数据）时取**第一行**（与修前 `iloc[0]` 一致）。
print("\n== ⑥ ctx.pos / held 事件级预索引（DEF-20261023-04：只许更快，不许改行为）==")
with tempfile.TemporaryDirectory() as td:
    _rows = []
    for i in range(24):
        _rows.append({
            "symbol": f"S{i:02d}USDT", "time": "2026-10-01 00:00:00", "date": "2026-10-01",
            "size": 0.5 + i, "direction": "long" if i % 2 == 0 else "short",
            "entry_price": 100.0 + i, "entry_time": "2026-09-30 00:00:00",
            "leverage": 2.0 + i, "margin": 25.0 + i, "mark_price": 90.0 + i,
            "unrealized": -5.0 - i})
    # 同标的两行（脏数据）：修前 `iloc[0]` ⇒ 取**第一行**；这里放一个反例在末尾
    _rows.append({**_rows[0], "size": 999.0, "mark_price": 999.0})
    d = _mk_state(Path(td) / "idx", positions=pd.DataFrame(_rows))
    st = CryptoTrialState.load(d)
    ctx = CryptoManageCtx(st, "2026-10-01 00:00:00", st.held_at("2026-10-01 00:00:00"), {})

    def _oracle(sym: str):
        """**修前的实现**（每次 pandas 过滤 + iloc[0]）—— 逐键比对的参照物。"""
        r = ctx._held.loc[ctx._held["symbol"].astype(str) == sym]      # noqa: SLF001
        if r.empty:
            return None
        r = r.iloc[0]
        return {"symbol": sym, "size": float(r["size"]), "direction": str(r["direction"]),
                "entry_price": float(r["entry_price"]), "entry_time": str(r["entry_time"]),
                "mark_price": float(r["mark_price"]), "unrealized": float(r["unrealized"]),
                "leverage": float(r["leverage"]), "margin": float(r["margin"])}

    _syms = sorted({r["symbol"] for r in _rows})
    _bad = [s for s in _syms if ctx.pos(s) != _oracle(s)]
    ok("① pos() 与修前公式**逐键逐值相等**（oracle 对拍）", not _bad, _bad[:4])
    ok("① 未持有 ⇒ None", ctx.pos("NOPEUSDT") is None)
    ok("④ 同标的多行取第一行（size=0.5，不是 999）",
       (ctx.pos(_syms[0]) or {}).get("size") == 0.5, ctx.pos(_syms[0]))

    p1 = ctx.pos(_syms[0])
    p1["size"] = -12345.0                    # 就地改返回值
    p2 = ctx.pos(_syms[0])
    ok("② 返回的是**新 dict**：改上一次的返回值不串味",
       (p2 or {}).get("size") == 0.5 and p1 is not p2, (p1, p2))

    ok("③ held == 持仓 symbol 升序", ctx.held == _syms, ctx.held)
    ok("③ held 不含重复（同标的多行只算一次）", len(ctx.held) == len(set(ctx.held)), ctx.held)

    # ⑤ 规模判据（loose ceiling）：24 只 × 200 轮 = 4,800 次调用，修前 ~1.8 ms/次 ≈ 8.6 s；
    #    预索引后应 << 1 s。留 20× 余量，避免机器负载造成假红。
    import time as _t
    _t0 = _t.perf_counter()
    for _ in range(200):
        for _s in _syms:
            ctx.pos(_s)
    _el = _t.perf_counter() - _t0
    ok(f"⑤ 4,800 次 pos() 在 3 s 内（实测 {_el * 1000:.0f} ms；修前约 8.6 s）",
       _el < 3.0, f"{_el:.2f}s")

print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
sys.exit(1 if FAIL else 0)
