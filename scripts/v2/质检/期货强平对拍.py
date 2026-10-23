# -*- coding: utf-8 -*-
r"""**强平 / 逐日保证金 双向核对**（2026-10-13 建立；同日接续轮改为**自足可复跑**）。

用法：%PY% scripts\v2\质检\期货强平对拍.py [--strategy F] [--no-report]（详见 --help）

引擎规则（文档化）：每根 bar 更新盯市价 → 撮合 → **成交后复查**：若
`权益(当日收盘重估) < 所需保证金(当日收盘)` 则清仓（记 `action="liquidation"`）。

自足（2026-10-13 接续轮）：**输入由本脚本自己重建**（调真实管线 `python -m strategy backtest`
→ 现算 bars/specs/decisions 到 `工作区\_质检临时\期货强平对拍\`），不再依赖任何
"带日期的一次性 staging 目录"。跑法：`%PY% scripts\v2\质检\期货强平对拍.py`（rc=0 PASS / 1 FAIL）。

本脚本**独立重放**账本（现金 + 逐标的持仓与开仓价），逐交易日算上面两个量，然后判：
 ① **该强平的日子必须穿线**（权益 < 保证金）—— 否则是"乱杀"；
 ② **没强平的日子必须不穿线**（权益 ≥ 保证金）—— 否则是"该杀没杀"（风控失灵，最危险）；
 ③ 清仓价 == 该交易日收盘；
 ④ 强平笔数 == `fut.liquidations`（不许有静默强平）。

⚠️ 首版判据写错过一次：拿**前一日权益**当"强平前权益"⇒ 10 笔全判 ✗ —— 忽略了
**当日不利变动**（强平正是当日穿线触发的）。教训：**判据的前提要跟被验规则同构**，
不然会把自己写成假红（反过来也可能写成假绿）。
"""
import json
import subprocess
import sys
from pathlib import Path
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import duckdb

PY = r"E:\A-data\.venv\Scripts\python.exe"
# ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
# -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
# `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
_KNOWN_FLAGS = ('--bars', '--capital', '--decisions', '--market', '--no-report', '--out-dir', '--specs', '--strategy')
_VALUE_FLAGS = ('--bars', '--capital', '--decisions', '--market', '--out-dir', '--specs', '--strategy')
import os as _os_q, sys as _sys_q
_here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
    if _d_q not in _sys_q.path:
        _sys_q.path.insert(0, _d_q)
from _cli import guard_argv as _guard_q
_guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
          command="期货强平对拍", allow_positional=False)
EXE = r"E:\A-data\scripts\md_tools\target\release\strategy.exe"
STRAT = r"E:\A-data\apps\strategy\examples\fut\fut_trend_ma.py"
CAP = 10000.0
# 🔴 **自足化（2026-10-13 接续轮）**：本脚本原先直接读
#   `工作区\回测runs\fut_trend_ma_20261013_174737\` —— 那是**带日期的一次性 staging 目录**，
#   （2026-10-23 起新 run 的临时落点改为 `工作区\回测\runs\`，见 DEF-20261022-15；上面的旧名只作历史记录）
#   而 `工作区\` 按仓规是"过程文件、可整体清理"（`_` 前缀=可清理）⇒ 一次清理就把这份证据
#   变成"跑不起来的脚本"（结论留下了、证明没了）。而永久产物区 `报告\回测\<策略>\` 里
#   **没有** `trades.parquet`/输入 parquet ⇒ 不能简单改指过去。
#   现在脚本**自己重建输入**：调真实管线（`python -m strategy backtest`，策略文件的 CONFIG
#   是唯一口径来源）把 bars/specs/decisions 现算到下面这个固定临时目录，再独立重跑引擎对账。
D = Path(r"E:\A-data\工作区\_质检临时\期货强平对拍")


def _rebuild_inputs() -> tuple[Path, Path, Path]:
    """跑真实管线重建 bars/specs/decisions（**不许自己造输入**：那样对拍就变成自证）。"""
    D.mkdir(parents=True, exist_ok=True)
    for pat in ("inputs/bars.fut.*.parquet", "inputs/specs.fut.*.parquet"):
        for f in D.glob(pat):
            f.unlink()
    p = subprocess.run([PY, "-m", "strategy", "backtest", "--strategy", STRAT,
                        "--bars", "fut:1d", "--capital", str(int(CAP)),
                        "--out-dir", str(D), "--no-report", "--json"],
                       cwd=r"E:\A-data\apps", capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if p.returncode != 0:
        print(p.stdout[-1500:])
        print(p.stderr[-1500:])
        raise SystemExit(f"重建输入失败（rc={p.returncode}）—— 先在 E:\\A-data\\apps 下手跑同一条命令看错")
    bars = sorted(D.glob("inputs/bars.fut.1d.*.parquet"))
    specs = sorted(D.glob("inputs/specs.fut.*.parquet"))
    dec = D / "decisions.parquet"
    if not (bars and specs and dec.exists()):
        raise SystemExit(f"重建后仍缺输入：bars={[b.name for b in bars]} "
                         f"specs={[s.name for s in specs]} decisions={dec.exists()}")
    return bars[-1], specs[-1], dec


BAR_SRC, SPEC_SRC, DEC_SRC = _rebuild_inputs()
print(f"输入（本次现算）：{BAR_SRC.name} / {SPEC_SRC.name} / {DEC_SRC.name}")
r = subprocess.run([EXE, "backtest", "--market", "fut",
                    "--bars", str(BAR_SRC), "--decisions", str(DEC_SRC),
                    "--specs", str(SPEC_SRC), "--capital", str(CAP), "--json"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace")
d = json.loads(r.stdout)
d = d.get("data", d)

con = duckdb.connect()
BARS = {}
for sym, td, close in con.execute(
        f"""SELECT ts_code, CAST(trading_day AS VARCHAR), close
            FROM read_parquet('{BAR_SRC.as_posix()}')""").fetchall():
    BARS[(sym, td)] = close
SPEC = {}
for row in con.execute(
        f"""SELECT symbol, multiplier, margin_rate FROM read_parquet('{SPEC_SRC.as_posix()}')""").fetchall():
    SPEC[row[0]] = (row[1], row[2])

# ---- 逐日重放 ---------------------------------------------------------------
by_day = {}
for t in d["trades"]:
    by_day.setdefault(t["trading_day"], []).append(t)
days = sorted({td for _, td in BARS} | set(by_day))

cash, pos = CAP, {}        # pos[sym] = [lots, 加权开仓价]
rows = []


def marks(td):
    """按 td 收盘重估：返回 (权益, 所需保证金)。"""
    eq, need = cash, 0.0
    for s, (lots, entry) in pos.items():
        c = BARS.get((s, td))
        if c is None:
            continue
        mult, mrate = SPEC[s]
        eq += (c - entry) * mult * lots
        need += c * mult * lots * mrate
    return eq, need


def apply_trade(t, td):
    global cash
    s, lots = t["symbol"], t["lots"]
    cash -= t["fee"]
    if t["action"] == "open":
        old = pos.get(s)
        if old:
            tot = old[0] + lots
            pos[s] = [tot, (old[0] * old[1] + lots * t["price"]) / tot]
        else:
            pos[s] = [lots, t["price"]]
    elif s in pos:                              # close / liquidation / roll
        cash += (t["price"] - pos[s][1]) * SPEC[s][0] * lots
        pos[s][0] -= lots
        if pos[s][0] <= 0:
            del pos[s]


for td in days:
    today = by_day.get(td, [])
    # ① 先撮合（非强平流水）—— 引擎次序：盯市 → 撮合 → **成交后复查**
    for t in today:
        if t["action"] != "liquidation":
            apply_trade(t, td)
    # ② 日末按**当日收盘**重估 → 判是否穿线（此处的 pos 是强平**前**的状态）
    eq, need = marks(td)
    liq_today = [t for t in today if t["action"] == "liquidation"]
    if liq_today and not (eq < need - 1e-9):
        bad.append(f"{td} 判强平但**未穿线**（强平前权益 {eq:.2f} ≥ 需保证金 {need:.2f}）")
    if pos and not liq_today and not (eq >= need - 1e-9):
        bad.append(f"{td} **该强平却没强平**（权益 {eq:.2f} < 需保证金 {need:.2f}）—— 风控失灵")
    if liq_today:
        print(f"   {td} 强平前：权益 {eq:>9.2f} 需保证金 {need:>9.2f} 缺口 "
              f"{need - eq:>8.2f}（{len(liq_today)} 笔）")
    rows.append((td, eq, need, bool(pos), bool(liq_today)))
    # ③ 应用强平流水
    for t in liq_today:
        apply_trade(t, td)

bad = []
for td, eq, need, held, liq in rows:
    if liq and not (eq < need - 1e-9):
        bad.append(f"{td} 判强平但未穿线（权益 {eq:.2f} ≥ 需保证金 {need:.2f}）")
    if held and not liq and not (eq >= need - 1e-9):
        bad.append(f"{td} **该强平却没强平**（权益 {eq:.2f} < 需保证金 {need:.2f}）")
print(f"重放 {len(rows)} 个交易日；引擎强平 {d['fut']['liquidations']} 笔 / 流水 "
      f"{sum(1 for t in d['trades'] if t['action'] == 'liquidation')} 笔")
# 清仓价判据
for t in d["trades"]:
    if t["action"] == "liquidation":
        c = BARS.get((t["symbol"], t["trading_day"]))
        if c is None or abs(t["price"] - c) > 1e-9:
            bad.append(f"{t['trading_day']} {t['symbol']} 清仓价 {t['price']} ≠ 当日收盘 {c}")
n_liq = sum(1 for t in d["trades"] if t["action"] == "liquidation")
if n_liq != d["fut"]["liquidations"]:
    bad.append(f"流水 {n_liq} ≠ fut.liquidations {d['fut']['liquidations']}")
print(f"\n强平/逐日保证金 双向核对：{'PASS' if not bad else 'FAIL'}（不成立 {len(bad)} 项）")
for b in bad[:8]:
    print("   ✗", b)
sys.exit(0 if not bad else 1)
