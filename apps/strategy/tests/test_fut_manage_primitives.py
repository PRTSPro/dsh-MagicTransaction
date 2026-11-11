# -*- coding: utf-8 -*-
r"""期货 manage **原语记账**（缺陷单 DEF-20261026-09 的回归）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_fut_manage_primitives.py

## 缺陷原形（一句话）

`pipeline.py` 的两条运行期护栏都靠 `getattr(mgr, "primitives", ())` 取"manage 实际用过的
状态反馈型原语"：

  · **D2**（`_tgt_run and _ref_mode != "prev"` ⇒ BadArgs）：目标类原语 + 幻想参考态；
  · **D1**（未收敛 且 `_fb_used` 非空 ⇒ BadArgs）：状态反馈型原语 + 不收敛。

`managed_fut.py` 的 `FutManageResult` **没有 `primitives` 字段**、ctx 也从不记账
⇒ `getattr(..., ())` 恒空 ⇒ **两条 fail-closed 对期货是死代码**，产物
`manage.primitives_used` 恒 `[]`（看起来像"这条 run 很干净"，实际是"没记账"）。

## 本文件钉住的判据（都能变红）

  ① **单元（不连库）**：`run_manage_fut` 对 `ctx.target` / `ctx.equity_now` 记账
     （`target_qty` / `equity_now`），对 `ctx.close` / `ctx.open` **不记**
     —— 后两者是负对照：判据若把"纯减仓止损"也算成状态反馈型原语，D1 会误伤合法策略。
  ② **端到端 D2**：期货策略在 manage 里用 `ctx.target` + 缺省（`trial`）锚点 ⇒ **BadArgs**
     （修前：rc=0 照出读数）。文案须含「幻想试跑态」+ 原语名。
  ③ **负对照（同一策略）**：`fut_anchor=prev` ⇒ 不拒跑，且产物 `manage.primitives_used`
     **非空**（= 记账真的传到了产物层，不只是内存里有个字段）。
  ④ **负对照**：只用 `ctx.close` 止损的期货 manage（无目标原语）+ `prev` + `converge=1`
     ⇒ **不拒跑**（D1 不许误伤）。
  ⑤ **负对照**：纯信号期货策略（无 manage）⇒ `res["manage"] is None`，两遍路径都不进。

⚠️ 静态粗筛 `loader.feedback_primitive_calls` **看不见 `ctx.target`**
（它的正则只认 `target_weight|target_value|target_qty|target_notional|reduce` 这几个**方法名**，
期货的目标原语叫 `target`）⇒ 期货这条**只能靠运行期记录**兜底，这也是本文件 ② 走端到端
（而不是只查静态扫描）的原因：静态那层对期货天生是盲的，运行期那层是唯一判据。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

import pandas as pd  # noqa: E402

from strategy.errors import BadArgs  # noqa: E402

PASS = FAIL = SKIP = 0
# ⚠️ 路径一律**从本文件位置推**，不写盘符字面量（门禁「挂载硬编码收敛」）。
_ROOT = Path(__file__).resolve().parents[3]          # tests→strategy→apps→<仓根>
# 统一挂载层是 lake 路径的**唯一来源**（别自己拼 —— 门禁「注册表同构」会把新副本判红）
sys.path.insert(0, str(_ROOT / "scripts" / "v2"))
from lakedb import LAKES  # noqa: E402

FUT_CATALOG = Path(LAKES["fut"].catalog)
EXE = _ROOT / "scripts" / "md_tools" / "target" / "release" / "strategy.exe"
TMP = Path(tempfile.mkdtemp(prefix="_adata_futprim_"))   # `_adata_` 前缀 ⇒ run_all 会清


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def skip(desc: str) -> None:
    global SKIP
    SKIP += 1
    print(f"  [SKIP] {desc}")


# ---------------------------------------------------------------- ① 单元夹具（合成三件套）
def _state(d: Path, days: list[str], hold: bool = True) -> Path:
    """按 `managed_fut.REQUIRED_COLS` 造一份**合成**状态三件套（不连库、秒级）。"""
    from strategy.managed_fut import REQUIRED_COLS
    d.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([], columns=REQUIRED_COLS["trades"]).to_parquet(d / "trades.parquet")
    rows_p, rows_e = [], []
    for day in days:
        t = f"{day[:4]}-{day[4:6]}-{day[6:]} 15:00:00"   # 期货：交易日末根 bar 时刻
        rows_e.append({"trading_day": day, "time": t, "cash": 8000.0, "equity": 10000.0,
                       "margin_used": 2000.0, "unrealized": 0.0})
        if hold:
            rows_p.append({"trading_day": day, "time": t, "symbol": "C0.DCE", "side": "long",
                           "lots": 2, "lots_today": 0, "entry_price": 2000.0,
                           "entry_trading_day": days[0], "mark_price": 2010.0,
                           "margin": 2000.0, "unrealized": 200.0})
    pd.DataFrame(rows_p, columns=REQUIRED_COLS["positions"]).to_parquet(d / "positions.parquet")
    pd.DataFrame(rows_e, columns=REQUIRED_COLS["equity"]).to_parquet(d / "equity.parquet")
    return d


def _manage_fn(body: str, tag: str):
    """把 `manage(ctx)` 源码编成一个可调用对象（策略文件顶层禁止 import，这里同口径）。"""
    sp = TMP / f"m_{tag}.py"
    sp.write_text(body, encoding="utf-8")
    ns: dict = {}
    exec(compile(body, str(sp), "exec"), ns)  # noqa: S102 —— 夹具源码，可信
    return ns["manage"]


_TARGET_BODY = '''
def manage(ctx):
    if len(ctx.held):
        ctx.target("C0.DCE", "long", lots=1, reason="目标调仓")
        _ = ctx.equity_now()
'''
_CLOSE_BODY = '''
def manage(ctx):
    for s in ctx.held:
        p = ctx.pos(s)
        if p is not None and float(p["unrealized"]) < -100:
            ctx.close(s, reason="止损")
'''
_OPEN_BODY = '''
def manage(ctx):
    if not len(ctx.held):
        ctx.open("C0.DCE", "long", lots=1, reason="补仓")
'''

# ---------------------------------------------------------------- ② 端到端夹具策略
_E2E_SRC = '''CONFIG = {
    "name": "t_fut_target_manage",
    "universe": ["fut:C0.DCE,FG0.CZCE"],
    "bars": "fut:1d",
    "freq": "day",
    "period": ["20250101", "20250430"],
    "capital": 10000,
    "params": {"ma": 20},
}
REQUIRES = {"fields": ["close"], "warmup_bars": 25}


def signals(ctx):
    q = """
    WITH j AS (
      SELECT b.ts_code, b.time, b.close,
             avg(b.close) OVER (PARTITION BY b.ts_code ORDER BY b.time
                                ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma,
             row_number() OVER (PARTITION BY b.ts_code ORDER BY b.time) AS rn
      FROM bars b)
    SELECT ts_code, time, CASE WHEN rn >= 20 AND close > ma THEN 1 ELSE 0 END AS signal
    FROM j
    """
    return ctx.sql_signal(q)


def manage(ctx):
    """目标仓位型：按日期取模节流，用 ctx.target + ctx.equity_now 调仓。"""
    if not len(ctx.held):
        return
    day = str(ctx.today)
    if (int(day[4:6]) * 31 + int(day[6:8])) % 23 != 0:
        return
    _ = ctx.equity_now()
    for s in list(ctx.held):
        ctx.target(s, "long", lots=1, reason="目标调仓")
'''

_E2E_CLOSE_SRC = '''CONFIG = {
    "name": "t_fut_close_manage",
    "universe": ["fut:C0.DCE"],
    "bars": "fut:1d",
    "freq": "day",
    "period": ["20250101", "20250430"],
    "capital": 10000,
    "params": {"ma": 20},
}
REQUIRES = {"fields": ["close"], "warmup_bars": 25}


def signals(ctx):
    q = """
    WITH j AS (
      SELECT b.ts_code, b.time, b.close,
             avg(b.close) OVER (PARTITION BY b.ts_code ORDER BY b.time
                                ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma,
             row_number() OVER (PARTITION BY b.ts_code ORDER BY b.time) AS rn
      FROM bars b)
    SELECT ts_code, time, CASE WHEN rn >= 20 AND close > ma THEN 1 ELSE 0 END AS signal
    FROM j
    """
    return ctx.sql_signal(q)


def manage(ctx):
    """只减仓：浮亏超过权益 1% 就平（**不用任何目标原语** ⇒ D1/D2 都不该触发）。"""
    for s in ctx.held:
        p = ctx.pos(s)
        if p is None:
            continue
        if float(p["unrealized"]) < -0.01 * ctx.equity_now():
            ctx.close(s, reason="止损")
'''

_E2E_PURE_SRC = _E2E_CLOSE_SRC.replace('"name": "t_fut_close_manage"',
                                      '"name": "t_fut_pure"').split("def manage")[0]


def _run_pipeline(strategy: Path, tag: str, **extra):
    from strategy.pipeline import run_backtest_pipeline
    pl = {
        "strategy": str(strategy), "bars": "fut:1d", "freq": "day",
        "fill_mode": "next_open", "sell_fill": "", "defer_max": 3,
        "capital": 10000.0, "converge": 4, "mode": "full",
        "start": "20250101", "end": "20250430",
        # 🔴 产物一律落夹具临时目录（DEF-20261023-08：测试不许写 `报告\回测`）
        "report_root": None, "out_dir": str(TMP / f"out_{tag}"),
        **extra,
    }
    return run_backtest_pipeline(pl)


def main() -> int:
    print(f"（夹具目录 {TMP}）")

    print("== ① 单元：run_manage_fut 的原语记账（合成三件套，不连库）==")
    from strategy.loader import TARGET_PRIMITIVES
    from strategy.managed_fut import FutManageResult, run_manage_fut
    ok("① `FutManageResult` 有 `primitives` 字段（D1/D2 的取数口）",
       "primitives" in FutManageResult.__dataclass_fields__)
    ok("① 记的名字在 `loader.TARGET_PRIMITIVES` 里（否则交集恒空 = 护栏仍是死代码）",
       "target_qty" in TARGET_PRIMITIVES, TARGET_PRIMITIVES)

    st = _state(TMP / "st", ["20250102", "20250103", "20250106"])
    cases = (
        ("target+equity_now", _TARGET_BODY, {"target_qty", "equity_now"}),
        ("只用 close 止损", _CLOSE_BODY, set()),
        ("只用 open 补仓", _OPEN_BODY, set()),
    )
    for name, body, want in cases:
        fn = _manage_fn(body, name)
        res = run_manage_fut(SimpleNamespace(manage=fn, requires={"fields": []}),
                             st, None, equity_state_dir=st)
        got = set(getattr(res, "primitives", ()) or ())
        ok(f"① {name} ⇒ primitives={sorted(want) or '[]'}", got == want,
           f"实际 {sorted(got)}")

    # 反手路径（cur != direction ⇒ 两条决策）也要记账
    rev = _manage_fn('def manage(ctx):\n    ctx.target("C0.DCE", "short", lots=1)\n', "rev")
    res = run_manage_fut(SimpleNamespace(manage=rev, requires={}), st, None,
                         equity_state_dir=st)
    ok("① 反手路径（两条决策）也记 target_qty",
       set(res.primitives or ()) == {"target_qty"} and len(res.decisions) >= 2,
       f"primitives={sorted(res.primitives or ())} decisions={len(res.decisions)}")

    if not (FUT_CATALOG.exists() and EXE.exists()):
        miss = FUT_CATALOG if not FUT_CATALOG.exists() else EXE
        for d in ("② 端到端 D2：ctx.target + trial ⇒ BadArgs",
                  "③ 负对照：同一策略 fut_anchor=prev ⇒ 跑完且 primitives_used 非空",
                  "④ 负对照：只 close 的 manage + prev + converge=1 ⇒ 不拒跑",
                  "④ 只 close 的 manage ⇒ primitives_used 为空",
                  "⑤ 负对照：纯信号策略（无 manage）⇒ manage is None"):
            skip(f"{d}（缺 {miss.name}）")
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
        return 0 if FAIL == 0 else 1

    tgt = TMP / "t_fut_target_manage.py"
    tgt.write_text(_E2E_SRC, encoding="utf-8")
    cls = TMP / "t_fut_close_manage.py"
    cls.write_text(_E2E_CLOSE_SRC, encoding="utf-8")
    pure = TMP / "t_fut_pure.py"
    pure.write_text(_E2E_PURE_SRC, encoding="utf-8")

    print("\n== ② 端到端 D2：期货 manage 用 ctx.target + 缺省(trial)锚点 ⇒ 必须拒跑 ==")
    try:
        _run_pipeline(tgt, "trial_reject")
    except BadArgs as e:
        m = str(e)
        miss = [n for n in ("幻想试跑态", "target_qty", "1e9") if n not in m]
        ok("② trial 锚点 + ctx.target ⇒ BadArgs（含「幻想试跑态」+ 原语名）",
           not miss, f"文案缺 {miss}：{m[:300]}")
    except Exception as e:  # noqa: BLE001
        ok("② trial 锚点 + ctx.target ⇒ BadArgs", False,
           f"抛了 {type(e).__name__} 而非 BadArgs：{e}")
    else:
        ok("② trial 锚点 + ctx.target ⇒ BadArgs", False,
           "没有拒跑（= 缺陷原形：rc=0 给出按幻想持仓算的读数）")

    print("\n== ③ 负对照：fut_anchor=prev ⇒ 不拒跑，且产物看得见原语 ==")
    try:
        res = _run_pipeline(tgt, "prev_ok", fut_anchor="prev")
    except BadArgs as e:
        ok("③ fut_anchor=prev 同一策略能跑完（判据抓的是锚点，不是原语本身）", False,
           f"反而被拒跑：{str(e)[:300]}")
        res = None
    else:
        ok("③ fut_anchor=prev 同一策略能跑完（判据抓的是锚点，不是原语本身）", True)
    if res is not None:
        mg = res.get("manage") or {}
        ok("③ 产物 manage.primitives_used 非空（记账真的传到了产物层）",
           bool(mg.get("primitives_used")), mg.get("primitives_used"))
        ok("③ 产物里含 target_qty（DEF-20261026-09 的验收字段）",
           "target_qty" in (mg.get("primitives_used") or []), mg.get("primitives_used"))

    print("\n== ④ 负对照：只 close 的期货 manage + prev + converge=1 ⇒ 不拒跑 ==")
    try:
        r2 = _run_pipeline(cls, "close_only", fut_anchor="prev", converge=1)
    except BadArgs as e:
        ok("④ 只用 ctx.close 的 manage 不触发 fail-closed（判据不许误伤）", False,
           f"被误伤：{str(e)[:300]}")
    else:
        ok("④ 只用 ctx.close 的 manage 不触发 fail-closed（判据不许误伤）", True)
        mg2 = r2.get("manage") or {}
        ok("④ 它的 primitives_used 不含目标类原语（记账没把 close 算成目标原语）",
           not (set(mg2.get("primitives_used") or [])
                & {"target_weight", "target_value", "target_qty", "target_notional"}),
           mg2.get("primitives_used"))

    print("\n== ⑤ 负对照：纯信号期货策略（无 manage）⇒ 两遍路径都不进 ==")
    try:
        r3 = _run_pipeline(pure, "pure", fut_anchor="prev")
    except BadArgs as e:
        ok("⑤ 无 manage 的策略照跑", False, f"被误伤：{str(e)[:200]}")
    else:
        ok("⑤ 无 manage 的策略照跑（manage 块为 None）", r3.get("manage") is None,
           r3.get("manage"))

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
