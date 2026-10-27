# -*- coding: utf-8 -*-
r"""管线层**跨层透传面** 与 **两遍 manage 收敛上限** 断言（2026-10-21 审查盲区 ①⑤）。

为什么单独一个文件：判据跨 `signals() → entries → merge → decisions_final → 引擎` 四层，
必须走真管线；引擎层的撮合/会计语义在 `test_engine_behaviors.py`。

## 盲区 ① 跨层透传面零断言（前科 MINE-01：缺省参数没透传差 **+31.86pp**）

- `weight`（契约 v6 / P4，目标权重）：**唯一的同族先例**是 `frac`（DEF-20261016-07）——
  `managed.py:900-909` 为 `frac` 做了显式透传 + fail-closed，`test_backtest_cli.py:558-570`
  配了 5 条判据（注释明写「修前：列在、值全 NULL —— 比缺列更隐蔽」）。而
  `weight` **没有任何 merge 侧等价处理、也没有一条断言**：
  `managed.py:936` 的 `_cols = ["ts_code","time","action","qty","frac","note"]`
  （后面只按需追加 prio / reduce_only）**不含 weight** ⇒ 只要策略带 `manage`
  （哪怕 manage 一条决策都不发），信号侧的 `weight` 就在合并环节被丢掉、引擎退回
  `size_fraction`（本文件用**同一策略两种路径**的成交名义差取证）。**这与 `frac` 当年
  的 bug 逐字同型**，只是换了个列名。
- `risk`（P2 风控配置，2026-10-19）：`pl["risk"]` 经 `--risk-config` 传给引擎
  （`pipeline.py:1023-1029`）—— 此前零断言，**改了没人知道**。
- `step`（同刻同标的同 action 的序号）：只参与排序与去重键、**不落盘给引擎**
  （`managed.py:953`）。断言形状 =「两条同键多腿都保留」+「产物列里没有 step」，
  别让"去重键靠 step 区分"这条在重构里静默退化。

## 盲区 ⑤ 两遍 manage「打满 converge 上限仍未收敛」

`test_manage.py` 里 `converged` 的断言**只有两条、都为 True**（`:300` / `:329`），
0 处断言 False；而 `:320` 的注释写着 `converged=False`（**旧语义残留、与 `:329` 相反**，
本文件顺带把它改对了）。"不收敛"这条路径 = 审查 B6 的场景，**零覆盖**。

## RED-待修 约定（**2026-10-27 起本文件已清零** —— DEF-20261027-04）

历史上本文件有两条 `ok_pending`（weight 的两遍路径丢失）。2026-10-22 `managed._opt_cols`
把 weight/leverage/close_frac 条件透传补齐后，那两条**已自动转 PASS**；2026-10-27 本单把它们
**升级成硬断言 `ok`**（判据从"记录已知失败"变"必须过"：再丢掉 weight 就 FAIL、把套件打红，
而不是记一条 SKIP 混过去）。`ok_pending` 机制保留（下一张已知缺陷还要用）。

⚠️ 与 DEF-20261026-17 的交互（DEF-20261027-04 的真根因）：`entries.parquet` 被
`pipeline._prune_run_inputs` 当"可重建大中间件"在成功 run 后删除 ⇒ 本文件需要 entries 的
用例必须显式 `keep_inputs=True`，否则 `_cols()` 抛
`_duckdb.IOException: No files found that match the pattern`，把"已知待修"表现成"套件崩溃"。

跑法：`%PY% apps\strategy\tests\test_layers.py`（依赖 `strategy.exe`；缺 ⇒ FAIL，同 *_xcheck 口径）
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, r"E:\A-data\apps")

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

import duckdb                                                        # noqa: E402
import pandas as pd                                                  # noqa: E402

PASS = FAIL = RED = 0
EXE = Path(r"E:\A-data\scripts\md_tools\target\release\strategy.exe")
#: 引擎从 decisions 真正读的列（`apps/strategy_rs/src/input.rs:376-378` 的 SELECT 列表）。
#: **产物必须逐列覆盖策略声明的那几列** —— 少一列就是"策略设计了、引擎没收到"。
ENGINE_READ_COLS = ("ts_code", "time", "action", "qty", "frac", "weight", "prio", "reduce_only")


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def ok_pending(desc: str, cond: bool, detail: object = "", note: str = "") -> None:
    """已知真 bug 的断言：**不放宽、不删**，现状红 ⇒ 记 RED（不挡套件、计入 SKIP 上总表）。

    cond 一旦为真（= 有人修好了）立即转 `[PASS]` —— 不需要回来改这个文件。
    """
    global PASS, RED
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
        return
    RED += 1
    print(f"  [RED-待修] {desc}  现状：{detail}")
    if note:
        print(f"       {note}")


def _depfail(msg: str) -> int:
    if os.environ.get("ADATA_XCHECK_SKIP") == "1":
        print(f"SKIP（ADATA_XCHECK_SKIP=1 显式降级）：{msg}")
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=1")
        return 0
    print(f"FAIL：{msg}")
    print("  这是**判据未执行**，不是通过 —— 修依赖，或显式置 ADATA_XCHECK_SKIP=1")
    print(f"\n结果：PASS={PASS} FAIL={FAIL + 1} SKIP=0")
    return 1


# ---------------------------------------------------------------- 夹具
def _write_bars(tmp: Path, name: str, *, ts: bool) -> str:
    """两标的 × 5 日、恒定 10 元。`ts=True` ⇒ time 是时间戳（两遍路径的 manage 需要），
    `ts=False` ⇒ time 是纯日期（与 `signals()` 出的 DATE 对齐，方便钉单遍口径）。"""
    rows = []
    for code in ("600000.SH", "600001.SH"):
        for i in range(5):
            d = pd.Timestamp("2024-01-02") + pd.Timedelta(days=i)
            rows.append((code, d if ts else d.date().isoformat(), 10.0, 10.0, 10.0, 10.0,
                         1000.0, 10000.0))
    df = pd.DataFrame(rows, columns=["ts_code", "time", "open", "high", "low", "close",
                                     "vol", "amount"])
    p = tmp / name
    con = duckdb.connect(":memory:")
    try:
        con.register("b", df)
        con.execute(f"COPY (SELECT * FROM b ORDER BY ts_code, time) TO "
                    f"'{p.as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()
    return str(p)


_SRC_HEAD = '''
CONFIG = {{"name": "t_layers", "freq": "day",
          "universe": ["600000.SH", "600001.SH"],
          "period": ["20240101", "20241231"], "params": {{}}}}
REQUIRES = {{"fields": ["close"], "warmup_bars": 0}}

def signals(ctx):
    return ctx.sql_signal(\'\'\'
      SELECT ts_code, time,
             CASE WHEN row_number() OVER (PARTITION BY ts_code ORDER BY time) = 2
                  THEN 1 ELSE 0 END AS signal{extra}
      FROM bars
    \'\'\')
{tail}
'''

#: 带 `weight=0.25` 的信号变体（契约 v6：目标权重，引擎按 权益×weight 补买）
_W_SEL = ",\n             CAST(0.25 AS DOUBLE) AS weight"
#: 空 manage：**一条决策都不发**，只是让管线走两遍路径 —— 这一点很重要：
#: `frac` 当年的 bug 正是"策略带 manage ⇒ 逐笔仓位在合并环节被抹平"。
_MG_NOOP = """

def manage(ctx):
    return None
"""


def _write_src(tmp: Path, name: str, *, weight: bool, manage: bool = False) -> str:
    p = tmp / name
    p.write_text(_SRC_HEAD.format(extra=_W_SEL if weight else "",
                                  tail=_MG_NOOP if manage else ""), encoding="utf-8", newline="")
    return str(p)


def _run(strategy: str, bars: str, out: Path, **pl) -> dict:
    from strategy.pipeline import run_backtest_pipeline                 # noqa: PLC0415

    return run_backtest_pipeline({"strategy": strategy, "bars": bars, "out_dir": str(out),
                                  "report_root": None, "capital": 1_000_000.0, **pl})


def _cols(path: str) -> "list[str]":
    con = duckdb.connect(":memory:")
    try:
        return [r[0] for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{Path(path).as_posix()}')").fetchall()]
    finally:
        con.close()


def _entries_cols(res: dict) -> "list[str] | None":
    """取 `entries` 的列；**文件不在就返回 None**（不抛异常）。

    🔴 DEF-20261027-04（2026-10-27）：`entries.parquet` 自 DEF-20261026-17 起是
    「成功 run 落盘后删除的可重建大中间件」（`pipeline._prune_run_inputs`，
    `_INPUT_BIG_PREFIXES` 含 `entries`）⇒ 本文件原先直接 `_cols(res["entries"])`，
    pruner 落地后**必然**抛 `_duckdb.IOException: No files found that match the pattern`。
    代价不是"少一条断言"，而是把**已知待修**表现成**套件崩溃**：后面的 `ok_pending`
    一条都执行不到 ⇒ 整条「策略层测试」域恒红、真缺陷被挡在后面看不见。
    ⇒ 需要 entries 的用例显式传 `keep_inputs=True`（pruner 的唯一逃生口 = `--keep-inputs`）；
       万一还是缺，这里返回 None 让调用侧走 `ok_pending` 并写明理由（**不再抛异常**）。
    """
    p = Path(str(res.get("entries") or ""))
    if not str(p) or not p.exists():
        return None
    return _cols(str(p))


def _buy_notional(res: dict) -> "dict[str, float]":
    """每笔买入的**成交名义**（qty × price）—— 判"仓位口径真的生效"用。"""
    out = {}
    for t in (res.get("trades_all") or []):
        if t.get("side") == "buy":
            out[t["ts_code"]] = float(t["qty"]) * float(t["price"])
    return out


# ---------------------------------------------------------------- ① weight
def case_weight(tmp: Path) -> None:
    print("\n[1] ① weight（目标权重）跨层透传 —— 单遍路径（正对照）")
    bars = _write_bars(tmp, "w_bars.parquet", ts=False)
    d_ok = tempfile.mkdtemp(prefix="_adata_w_ok_", dir=tmp)
    d_no = tempfile.mkdtemp(prefix="_adata_w_no_", dir=tmp)
    r_w = _run(_write_src(tmp, "w_on.py", weight=True), bars, Path(d_ok),
               fill_mode="close", defer_max=0)
    r_n = _run(_write_src(tmp, "w_off.py", weight=False), bars, Path(d_no),
               fill_mode="close", defer_max=0)

    cols = _cols(r_w["decisions"])
    ok("单遍：decisions 带 weight 列（策略声明了就得落盘）", "weight" in cols, cols)
    vals = sorted({float(x) for x in pd.read_parquet(r_w["decisions"])["weight"].dropna()})
    ok("单遍：weight 值逐位透传（0.25）", vals == [0.25], vals)
    notional_w = _buy_notional(r_w)
    notional_n = _buy_notional(r_n)
    ok("单遍：weight=0.25 ⇒ 每笔买入名义 ≈ 权益 × 0.25（±2%）",
       len(notional_w) == 2
       and all(abs(v / 1_000_000.0 - 0.25) <= 0.02 for v in notional_w.values()),
       notional_w)
    ok("单遍负对照：同策略不给 weight ⇒ 首笔退回 size_fraction 0.95（名义 ≈ 95%），"
       "第二笔只剩几何递减后的残额（正是 weight 协议要解决的问题）",
       len(notional_n) == 2
       and abs(max(notional_n.values()) / 1_000_000.0 - 0.95) <= 0.02
       and abs(sum(notional_n.values()) / 1_000_000.0) > 0.95,
       notional_n)
    ok("单遍：weight 路径的**单笔**名义 ≤ size_fraction 路径的 1/3"
       "（判据不是巧合，是真的换了口径）",
       max(notional_n.values()) > 3 * max(notional_w.values()),
       {"weight": notional_w, "no_weight": notional_n})

    print("\n[2] ① weight 跨层透传 —— **两遍**路径（带 manage）")
    d_two = tempfile.mkdtemp(prefix="_adata_w_two_", dir=tmp)
    # 🔴 `keep_inputs=True`（DEF-20261027-04）：`entries.parquet` 属 `_INPUT_BIG_PREFIXES`，
    #    成功 run 落盘后会被 `_prune_run_inputs` 删掉（DEF-20261026-17 省空间）。
    #    本段要证明"信号层产物**本身**带 weight ⇒ 必须留住 entries，否则断言无从执行。
    r2 = _run(_write_src(tmp, "w_mg.py", weight=True, manage=True), bars, Path(d_two),
              fill_mode="close", defer_max=0, keep_inputs=True)
    entries_cols = _entries_cols(r2)
    final_cols = _cols(r2["decisions"])
    ok("两遍：entries（信号层产物）本身带 weight（证明丢失发生在 merge 之后）",
       bool(entries_cols) and "weight" in entries_cols,
       f"entries 列 = {entries_cols}"
       f"（文件是否存在 = {Path(str(r2.get('entries') or '')).exists()}；"
       f"若为 False ⇒ `keep_inputs` 逃生口坏了（被 `_prune_run_inputs` 删掉））")
    # 🔴 2026-10-27（DEF-20261027-04）：下面两条原为 `ok_pending`（记 SKIP 不挡套件）。
    #    `managed._opt_cols` 补 `weight` 后已转 PASS ⇒ **升级成硬断言**：
    #    再丢掉 weight（如把 `_cols.extend(_opt_cols)` 那行删掉）必须让本套件 FAIL，
    #    而不是再记一条 SKIP 混过去。负例留痕见 `工作区\缺陷单清理_20261027\strat-fix\`。
    ok("两遍：decisions_final 也带 weight 列（merge 不得丢策略声明的列）",
       "weight" in final_cols,
       f"decisions_final 列 = {final_cols}（期望含 weight，来自 `managed._opt_cols`）")
    notional_2 = _buy_notional(r2)
    ok("两遍：生效仓位仍是 权益 × 0.25（退回 size_fraction 会放大到 ≈3.8 倍）",
       len(notional_2) == 2
       and all(abs(v / 1_000_000.0 - 0.25) <= 0.02 for v in notional_2.values()),
       f"实测买入名义 {notional_2}（≈{sorted(round(v / 1e6, 3) for v in notional_2.values())} 权益）"
       f"；单遍同策略为 {notional_w}")


# ---------------------------------------------------------------- ① risk / step
def case_risk(tmp: Path) -> None:
    print("\n[3] ① risk（风控配置）跨层透传：pl['risk'] 必须真的到引擎")
    bars = _write_bars(tmp, "r_bars.parquet", ts=False)
    src = _write_src(tmp, "r_on.py", weight=False)
    d_on = tempfile.mkdtemp(prefix="_adata_risk_on_", dir=tmp)
    d_off = tempfile.mkdtemp(prefix="_adata_risk_off_", dir=tmp)
    risk = {"max_symbol_exposure_pct": 0.1}
    r_on = _run(src, bars, Path(d_on), fill_mode="close", defer_max=0, risk=risk)
    r_off = _run(src, bars, Path(d_off), fill_mode="close", defer_max=0)

    rej_on = [str(x.get("reason")) for x in (r_on.get("rejects") or [])]
    rej_off = [str(x.get("reason")) for x in (r_off.get("rejects") or [])]
    ok("pl['risk'] 原样回传进结果（产物可核）", r_on.get("risk") == risk, r_on.get("risk"))
    ok("风控真的在引擎里生效：买单被拒「单票暴露 … 超上限 10.00%」",
       any("单票暴露" in x and "10.00%" in x for x in rej_on), rej_on)
    ok("负对照：不给 risk ⇒ 0 条该原因拒单（判据不是永真）",
       not any("单票暴露" in x for x in rej_off), rej_off)
    ok("生效后的成交数 0（仓位被风控挡住，不是「拒了却照买」）",
       not (r_on.get("trades_all") or []), len(r_on.get("trades_all") or []))


def case_step(tmp: Path) -> None:
    print("\n[4] ① step（多腿序号）：同键两条都保留，且**不落盘给引擎**")
    from strategy.managed import ManageResult, merge                      # noqa: PLC0415

    t = pd.Timestamp("2024-01-03")
    entries = pd.DataFrame({"ts_code": ["600000.SH", "600000.SH"], "time": [t, t],
                            "action": ["sell", "sell"], "qty": [100, 100],
                            "note": ["sig:close", "sig:open"], "step": [0, 1]})
    m = merge(entries, ManageResult(decisions=pd.DataFrame(
        columns=["ts_code", "time", "action", "qty", "frac", "note"])))
    ok("同刻/同标的/同 action 的两条腿都保留（去重键含 step ⇒ 反手不被吃成一条）",
       len(m) == 2 and list(m["note"]) == ["sig:close", "sig:open"], m.to_dict("records"))
    ok("产物列里没有 step（它只参与排序/去重，不落盘给引擎）",
       "step" not in m.columns, list(m.columns))
    # 引擎侧契约钉子（源码级）：input.rs 的 decisions SELECT 不含 step ⇒ 落盘也是死列
    inp = Path(r"E:\A-data\apps\strategy_rs\src\input.rs")
    if inp.exists():
        txt = inp.read_text(encoding="utf-8", errors="replace")
        sel = [ln for ln in txt.splitlines()
               if "CAST(time AS VARCHAR), action" in ln]
        ok("引擎 decisions SELECT 不含 step（与 merge 的「不落盘」口径一致）",
           bool(sel) and all("step" not in ln for ln in sel), sel[:2])
    else:
        ok("input.rs 可达（step 契约钉子的前提）", False, str(inp))


def case_cols_contract(tmp: Path) -> None:
    print("\n[5] ① 产物列集合 ≡ 引擎实收列（策略声明的列一列都不许丢）")
    bars = _write_bars(tmp, "c_bars.parquet", ts=False)
    s = tmp / "c_src.py"
    # 三个可选的引擎列一起声明：qty / frac / weight —— 走两遍路径（merge 最容易丢列的那条）
    s.write_text(_SRC_HEAD.format(
        extra=",\n             CAST(0.25 AS DOUBLE) AS weight,\n"
              "             CAST(0.4 AS DOUBLE) AS frac,\n"
              "             100 AS qty",
        tail=_MG_NOOP), encoding="utf-8", newline="")
    d = tempfile.mkdtemp(prefix="_adata_cols_", dir=tmp)
    r = _run(str(s), bars, Path(d), fill_mode="close", defer_max=0)
    final_cols = _cols(r["decisions"])
    declared = ("qty", "frac", "weight")
    missing = [c for c in declared if c not in final_cols]
    ok_pending(
        "两遍产物覆盖策略声明的全部引擎列（qty/frac/weight 一个不丢）",
        not missing,
        f"缺 {missing}；实测 decisions_final 列 = {final_cols}",
        note="weight 缺失即上面的 RED（`managed.py:936` _cols 白名单）。qty/frac 走的是"
             "既有透传分支 —— 若它们也缺，说明 merge 的列白名单被人改窄了。",
    )
    junk = [c for c in final_cols if c not in ENGINE_READ_COLS + ("signal", "note")]
    ok("产物不得引入引擎不认识的列（多出来的列只会让「读的人以为生效了」）",
       not junk, junk)


# ---------------------------------------------------------------- ⑤ converge 上限
_HALF_SRC = '''
CONFIG = {"name": "t_cvg_limit", "freq": "day",
          "universe": ["600000.SH", "600001.SH"],
          "period": ["20240101", "20241231"], "params": {"max_positions": 2}}
REQUIRES = {"fields": ["close"], "warmup_bars": 0}

def signals(ctx):
    return ctx.sql_signal("""
      SELECT ts_code, time,
             CASE WHEN row_number() OVER (PARTITION BY ts_code ORDER BY time) = 2
                  THEN 1 ELSE 0 END AS signal
      FROM bars
    """)

def manage(ctx):
    # 不收敛夹具：每个事件日对每个持仓「卖一半」⇒ 每轮的状态不同 ⇒ 决策集跟着变，
    # 相邻两轮的决策指纹永不相等（收敛判据 stable 恒 False）。
    for c in ctx.held:
        q = int(ctx.pos(c)["qty"]) // 2
        if q > 0:
            ctx.sell(c, qty=q, reason="每轮卖一半（不收敛夹具）")
'''


def case_converge_limit(tmp: Path) -> None:
    print("\n[6] ⑤ 两遍 manage 打满 converge 上限仍未收敛（审查 B6 的路径，此前零覆盖）")
    bars = _write_bars(tmp, "cvg_bars.parquet", ts=True)      # 两遍路径：TIMESTAMP 快照
    sp = tmp / "cvg.py"
    sp.write_text(_HALF_SRC, encoding="utf-8", newline="")

    d2 = tempfile.mkdtemp(prefix="_adata_cvg2_", dir=tmp)
    r2 = _run(str(sp), bars, Path(d2), converge=2)             # 默认五件套（next_open/defer 3）
    mg = r2.get("manage") or {}
    ok("converge=2 ⇒ 打满两轮（rounds == 2）", mg.get("rounds") == 2, mg.get("rounds_detail"))
    ok("converge=2 ⇒ converged is **False**（此前全仓只有 True 的断言，0 处 False）",
       mg.get("converged") is False, mg)
    det = mg.get("rounds_detail") or []
    ok("末轮 stable=False（「未收敛」的直接证据，别只信一个布尔）",
       bool(det) and det[-1].get("stable") is False, det)
    ok("收敛失败**不阻断**出账（rc 仍是 0 的 run；口径变更须老板表态，本判据只钉事实）",
       (r2.get("stats") or {}).get("trades", 0) > 0, r2.get("stats"))

    # 同夹具跑 converge=3 才收敛 ⇒ 证明上面的 False 不是"恒 False"的永真判据
    d3 = tempfile.mkdtemp(prefix="_adata_cvg3_", dir=tmp)
    r3 = _run(str(sp), bars, Path(d3), converge=3)
    mg3 = r3.get("manage") or {}
    ok("同夹具 converge=3 才收敛（converged=True）⇒ False 那条不是永真",
       mg3.get("rounds") == 3 and mg3.get("converged") is True, mg3)


def main() -> int:
    print("管线层断言（审查盲区 ①⑤）：weight/risk/step 跨层透传 + 两遍 manage 收敛上限")
    if not EXE.exists():
        return _depfail(f"缺 {EXE} —— 全部判据都无法执行；先 "
                        f"`python scripts\\md_tools\\build.py build --release`")
    with tempfile.TemporaryDirectory(prefix="_adata_layers_") as td:
        tmp = Path(td)
        case_weight(tmp)
        case_risk(tmp)
        case_step(tmp)
        case_cols_contract(tmp)
        case_converge_limit(tmp)
    # RED 计入 SKIP：不判红（已知真 bug，归 Lead 修），但要在门禁总表上看得见。
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={RED}")
    if RED:
        print(f"      ⚠ 其中 {RED} 条是 [RED-待修]（= 已确认真 bug，断言保留、现状不满足；"
              f"修好后自动转 PASS）")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
