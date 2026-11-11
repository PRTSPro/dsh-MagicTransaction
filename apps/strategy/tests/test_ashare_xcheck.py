# -*- coding: utf-8 -*-
r"""A 股**跨实现差分**：撮合引擎（Rust）↔ 收益率路径 oracle（Python）。

## 为什么必须做（2026-10-03 review §6 元审查结论：A 股域"没有这张网"）

加密域正是靠 `test_crypto_xcheck.py` 这张**独立第二实现**的网抓出 4 个真 bug
（成交价前视 / 资金费只结 1 次 / 权益扣两次 / 日切标签前移）；而 A 股 `engine.rs`
（双视图 / 除权除息会计层 / T+1 / 涨跌停）此前**只有自证式单测** ——
grep 全仓 `oracle|golden` 在 `engine.rs` **零命中**，唯一的跨实现差分
只存在于一次性脚本 `工作区\回测复权口径_20260929\_oracle_duel.py`（`_` 前缀，可被整体清理）。

## 对拍口径（必须逐条对齐，否则比的是两件事）

| 维度 | 对齐方式 |
|:--|:--|
| 价格口径 | 引擎的 equity 用**原始价**计市值 ⇒ oracle 用 `price_col="raw_close"`；单调持有且区间内无除权时两者与后复权**等价** |
| 成交时点 | `fill_mode="next_close"` —— oracle 的 `lead(close)/close - 1` 就是"t 日权重赚 t+1 日收益" |
| 交易次数 | 策略**只在第一根 bar 发一次买入**（之后再无决策）⇒ 费用/整手只影响起点，不影响持有期的相对变化 |
| 标的数 | **单标的**（多标的的权重归一/资金竞争是撮合侧的事，oracle 不做） |
| 权重 | 从引擎的 `trades` 反推每日持仓股数，`w = q × raw_close / equity[d]` —— 用引擎**自己的**持仓，不引入第二套假设 |

## 判据

对每个持仓日 d（且 d+1 无交易）：
`oracle_nav[d]`（从 1.0 起累乘）应等于 `eng[d+1] / eng[首个成交日]`，**逐点**相对误差 ≤ 1e-9。
差异必须能被某条约束逐条解释，否则就是引擎或 oracle 有一侧错了 —— 不许"差不多就行"。

跑法：`cd E:\A-data\apps\strategy\tests; E:\A-data\.venv\Scripts\python.exe test_ashare_xcheck.py`
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# 🔴 stdout/stderr 强制 UTF-8（2026-10-21，与各兄弟套件同款）：判据描述里有 ⇒/✓ 等非 GBK
# 字符，**单独跑**时 GBK 管道会 `UnicodeEncodeError` 崩在打印上（真绿变 rc=1）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

import duckdb  # noqa: E402

from strategy import returns_oracle  # noqa: E402

EXE = r"E:\A-data\scripts\md_tools\target\release\strategy.exe"
BIZ = Path(r"E:\A-data\ducklake\catalog.db")
CODE = "600519.SH"
START, END = "20240102", "20240329"          # 一个季度：够长、跑得快
TOL = 1e-9

PASS = FAIL = 0

XSRC = """
CONFIG = {"name": "t_xcheck_ashare", "freq": "day", "universe": ["600519.SH"],
          "period": ["20240102", "20240329"],
          "fin_sql": "xcheck_ind.sql",
          "params": {"max_positions": 1, "size_fraction": 0.98}}
REQUIRES = {"fields": ["close"], "warmup_bars": 0}

def signals(ctx):
    # 框架口径：signal 列的 **0→1 上升沿 = 买入、1→0 下降沿 = 卖出**。
    # 所以「只在窗口内买一次并一直持有」= 从第 2 根起**恒为 1**（首行无前值，不产生边沿；
    # 恒 1 也保证不会出现下降沿卖出）。此前写成"只有第 1 根为 1" → 第 2 根反而是**卖出**边沿，
    # 实测 decisions 里 1 行 sell + 57 行 hold、成交 0 笔（正好被"有成交"断言挡下）。
    return ctx.sql_signal('''
      SELECT ts_code, time,
             CASE WHEN row_number() OVER (PARTITION BY ts_code ORDER BY time) >= 2
                  THEN 1 ELSE 0 END AS signal
      FROM bars
    ''')
"""


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def _depfail(msg: str) -> int:
    """依赖缺失 = 判据**未执行**（2026-10-08 新模块审查 L8-04）。

    修复前：打印 `SKIP` + `结果：PASS=0 FAIL=0` + **rc=0** ⇒ `run_all.py` 汇总成
    "全部套件通过 ✓"、门禁「策略层 10 套件」也绿，而"`engine.rs` ↔ `returns_oracle`
    跨实现差分"这条**最关键的判据根本没跑**（审计原话：本轮最值得做的一件）。
    现口径：默认 **rc=1**（缺依赖就是失败）；确实没有该环境的机器须**显式**
    置 `ADATA_XCHECK_SKIP=1` 才降级为 SKIP(rc=0) —— 把"没验"变成一次有意选择。
    """
    if os.environ.get("ADATA_XCHECK_SKIP") == "1":
        print(f"SKIP（ADATA_XCHECK_SKIP=1 显式降级）：{msg}")
        print("结果：PASS=0 FAIL=0 SKIP=1")
        return 0
    print(f"FAIL：{msg}")
    print("  这是**判据未执行**，不是通过 —— 修依赖，或显式置 ADATA_XCHECK_SKIP=1")
    print("结果：PASS=0 FAIL=1 SKIP=0")
    return 1


def main() -> int:
    if not Path(EXE).exists():
        return _depfail(f"引擎二进制不存在 {EXE}（先 build.py build --release）")
    if not BIZ.exists():
        return _depfail(f"业务层 lake 不存在 {BIZ}")

    from strategy.pipeline import run_backtest_pipeline

    tmp = Path(tempfile.mkdtemp(prefix="_adata_axcheck_"))
    print(f"== 1. 单标的买入持有（{CODE} {START}~{END}）==")
    spath = tmp / "s.py"
    spath.write_text(XSRC, encoding="utf-8", newline="")
    res = run_backtest_pipeline({
        "strategy": str(spath), "bars": "lake", "out_dir": str(tmp / "run"),
        "report_root": None,                 # 不落产物区（测试不该写 报告\回测\）
        "start": START, "end": END,
        # 🔴 `keep_inputs`（DEF-20261027-04 同族）：下面的**诊断**要读
        # `run/inputs/bars.day.parquet`，而成功 run 后 `_prune_run_inputs` 会删它
        # （DEF-20261026-17）⇒ 不开这个逃生口，诊断段自己就崩溃、把真失败藏起来。
        "keep_inputs": True,
        "fill_mode": "next_close", "sell_fill": "close", "defer_max": 0,
        "capital": 1_000_000,
    })
    tr, eq = res["trades_all"], res["equity"]
    # 诊断（失败时最需要）：bars 覆盖范围 / 决策行数 —— "0 成交"多半是决策被 _clip 裁在窗口外
    _bp = str(tmp / "run" / "inputs" / "bars.day.parquet")
    _c = duckdb.connect(":memory:")
    _rng = _c.execute(f"SELECT MIN(time), MAX(time), COUNT(*) FROM read_parquet('{_bp}')").fetchone()
    _ndec = _c.execute(f"SELECT COUNT(*) FROM read_parquet('{res['decisions']}')").fetchone()[0]
    _dd = _c.execute(f"SELECT action, COUNT(*), MIN(time), MAX(time) FROM read_parquet("
                     f"'{res['decisions']}') GROUP BY 1").fetchall()
    _head = _c.execute(f"SELECT * FROM read_parquet('{res['decisions']}') LIMIT 3").fetchall()
    _c.close()
    print(f"       bars {_rng[0]} ~ {_rng[1]} / {_rng[2]} 根；决策 {_ndec} 行；成交 {len(tr)} 笔")
    print(f"       decisions: {_dd}")
    print(f"       head: {_head}")
    ok("有成交（否则对拍无意义）", len(tr) >= 1, f"trades={len(tr)}")
    ok("只有一次买入（场景前提）",
       len(tr) == 1 and tr[0]["side"] == "buy", tr[:2])
    if len(tr) != 1:
        print("结果：PASS=%d FAIL=%d SKIP=0" % (PASS, FAIL))
        return 1

    print("== 2. 从引擎 trades 反推每日持仓 → 权重表 ==")
    bars_path = str(tmp / "run" / "inputs" / "bars.day.parquet")
    ok("bars 快照存在", Path(bars_path).exists(), bars_path)
    con = duckdb.connect(":memory:")
    px = {(str(a), str(b)): float(c) for a, b, c in con.execute(
        f"SELECT d8, ts_code, raw_close FROM read_parquet('{bars_path}')").fetchall()}
    con.close()
    eq_map = {str(d): float(v) for d, v in eq}
    buy_date = str(tr[0]["date"]).replace("-", "")
    qty = float(tr[0]["qty"])
    rows = []
    for d in sorted(eq_map):
        d8 = d.replace("-", "")
        if d8 < buy_date:
            continue
        p = px.get((d8, CODE))
        if p is None:
            continue
        rows.append((d, CODE, qty * p / eq_map[d]))
    wpath = tmp / "weights.parquet"
    import pyarrow as pa
    import pyarrow.parquet as pq
    pq.write_table(pa.table({"time": [r[0] for r in rows],
                             "ts_code": [r[1] for r in rows],
                             "weight": [r[2] for r in rows]}), str(wpath))
    print(f"       权重 {len(rows)} 行（{rows[0][0]} ~ {rows[-1][0]}，q={qty:g}）")
    ok("权重行数 >= 2（至少两点才可比）", len(rows) >= 2, len(rows))

    print("== 3. 收益率路径 oracle（原始价口径，t 日权重赚 t+1 日收益）==")
    nav = returns_oracle.nav_from_weights(bars_path, str(wpath), price_col="raw_close")
    nav_map = {str(t): v for t, _r, v in nav}
    ok("oracle 净值非空", len(nav_map) > 0, len(nav_map))

    print("== 4. 逐点对拍：oracle_nav[d] vs eng[d+1] / eng[首个成交日] ==")
    trade_dates = {str(t["date"]) for t in tr}
    base = eq_map[[d for d in sorted(eq_map) if d.replace("-", "") >= buy_date][0]]
    worst, n_cmp, bad = 0.0, 0, []
    ds = sorted(eq_map)
    for i, d in enumerate(ds[:-1]):
        d8 = d.replace("-", "")
        if d8 < buy_date or d not in nav_map:
            continue
        nxt = ds[i + 1]
        if nxt in trade_dates:              # 次日有成交 → 权重会变，oracle 不含费用，跳过
            continue
        want = nav_map[d]
        got = eq_map[nxt] / base
        diff = abs(want - got) / max(abs(want), 1e-12)
        n_cmp += 1
        worst = max(worst, diff)
        if diff > TOL and len(bad) < 3:
            bad.append((d, want, got, diff))
    print(f"       比较点 {n_cmp} 个，最大相对误差 {worst:.3e}（容差 {TOL:g}）")
    for b in bad:
        print(f"       ✗ {b[0]}: oracle={b[1]:.12f} engine={b[2]:.12f} diff={b[3]:.3e}")
    ok("🔴 跨实现逐点一致（相对误差 ≤ 1e-9）", n_cmp > 10 and worst <= TOL,
       f"n={n_cmp} worst={worst:.3e}")
    ok("比较点足够多（>10，别被空区间骗过）", n_cmp > 10, n_cmp)

    # --- 反向对照（判据的"牙"）：故意给 oracle 灌**前视**权重（把 d+1 的持仓权重
    #     提前到 d）不该仍然一致 —— 这条证明本网抓得住"错一天"这类前视。
    print("== 5. 反向对照：前视权重必须被判出来 ==")
    look = []
    for i, d in enumerate(ds[:-1]):
        nxt = ds[i + 1]
        p = px.get((nxt.replace("-", ""), CODE))
        if p is None or not rows:
            continue
        look.append((d, CODE, qty * p / eq_map[nxt]))       # 用**次日**价格/权益
    lpath = tmp / "weights_lookahead.parquet"
    pq.write_table(pa.table({"time": [r[0] for r in look],
                             "ts_code": [r[1] for r in look],
                             "weight": [r[2] for r in look]}), str(lpath))
    nav2 = returns_oracle.nav_from_weights(bars_path, str(lpath), price_col="raw_close")
    nav2_map = {str(t): v for t, _r, v in nav2}
    worst2, n2 = 0.0, 0
    for i, d in enumerate(ds[:-1]):
        if d not in nav2_map:
            continue
        nxt = ds[i + 1]
        if nxt in trade_dates:
            continue
        diff = abs(nav2_map[d] - eq_map[nxt] / base) / max(abs(nav2_map[d]), 1e-12)
        worst2 = max(worst2, diff)
        n2 += 1
    ok("🔴 前视权重被判出（最大误差远大于容差）", n2 > 10 and worst2 > 1e-6,
       f"n={n2} worst={worst2:.3e}")

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
