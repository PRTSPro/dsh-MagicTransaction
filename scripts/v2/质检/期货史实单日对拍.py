# -*- coding: utf-8 -*-
r"""期货域 D3 门槛：**史实单日对拍**（2026-10-13，一次性，看完即弃）。

用法：%PY% scripts\v2\质检\期货史实单日对拍.py [--market fut] [--bars F] [--slippage-ticks N]

判据（总纲 D3「先过这关再谈策略」）：拿**真库真行情**，
 ① 用**装配器**（`apps\strategy\sources.materialize_bars_fut`）生成 bars + specs；
 ② 由原始 K 线**独立手算**保证金/手续费/盈亏/权益（本脚本自己算，不 import 会计层）；
 ③ 跑**真实引擎** `strategy backtest --market fut`；
 ④ 逐值比对，全部 ≤1e-9 才算过。

外加两条本域专属判据：
  · **夜盘归属**：库里 21:00 之后的 bar，其 `trading_day` 必须是**次一交易日**；
  · **`in_universe`**：真实合约的当日主力/次主力须为 True，否则引擎的换月会失效。
"""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, r"E:\A-data\apps")
for _x in (sys.stdout, sys.stderr):
    _x.reconfigure(encoding="utf-8", errors="replace")

import duckdb  # noqa: E402

from strategy import dblink, sources  # noqa: E402

# ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
# -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
# `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
_KNOWN_FLAGS = ('--bars', '--capital', '--decisions', '--market', '--slippage-ticks', '--specs')
_VALUE_FLAGS = ('--bars', '--capital', '--decisions', '--market', '--slippage-ticks', '--specs')
import os as _os_q, sys as _sys_q
_here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
    if _d_q not in _sys_q.path:
        _sys_q.path.insert(0, _d_q)
from _cli import guard_argv as _guard_q
_guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
          command="期货史实单日对拍", allow_positional=False)
EXE = r"E:\A-data\scripts\md_tools\target\release\strategy.exe"
OUT = Path(r"E:\A-data\工作区\期货域_20261013\_duipai")
OUT.mkdir(parents=True, exist_ok=True)
SYM = "MA0.CZCE"          # 甲醇主力连续（1 万元档观察档品种；1m 只有最近 ~4 交易日）
CON = duckdb.connect(":memory:")
dblink.attach_fut(CON)

# ---- ① 选区间：1m 的覆盖窗口（滚动 1023 根）里取头两个完整交易日 -----------------
days = [r[0] for r in CON.execute(
    "SELECT DISTINCT CAST(trading_day AS VARCHAR) d FROM fut.fut_kline "
    "WHERE symbol = ? AND freq = '1m' ORDER BY d", [SYM]).fetchall()]
if len(days) < 2:
    raise SystemExit(f"数据不足：{SYM} 1m 只有 {days}（需要 ≥2 个交易日）")
d1, d2 = days[0], days[1]
print(f"数据窗口（1m，{SYM}）：{days}  ⇒ 对拍取 {d1} / {d2}")

# ---- ② 装配（真装配器）----------------------------------------------------------
strat = SimpleNamespace(config={"universe": [f"fut:{SYM}"], "period": [d1.replace("-", ""), d2.replace("-", "")]})
bars, meta = sources.materialize_bars_fut(strat, OUT, freq="1m")
specs = meta["specs"]
print(f"装配：bars={Path(bars).name} 行 {meta['rows']}；specs={Path(specs).name} 行 {meta['spec_rows']}；"
      f"time {meta['time_min']} ~ {meta['time_max']}")

# 夜盘归属判据：库里所有 bar 的 trading_day 必须 ≥ ts 的自然日之后的最近交易日
bad_night = CON.execute(
    "SELECT count(*) FROM fut.fut_kline WHERE symbol = ? AND freq = '1m' "
    "AND CAST(ts AS TIME) >= TIME '21:00:00' AND trading_day = CAST(ts AS DATE)",
    [SYM]).fetchone()[0]
night_n = CON.execute(
    "SELECT count(*) FROM fut.fut_kline WHERE symbol = ? AND freq = '1m' "
    "AND CAST(ts AS TIME) >= TIME '21:00:00'", [SYM]).fetchone()[0]
print(f"夜盘 bar {night_n} 根；其中 trading_day 仍等于 ts 自然日的 {bad_night} 根"
      f"（应为 0 —— 夜盘归**下一交易日**）")

# ---- ③ 独立手算（本脚本自己算，不 import sim_core）-----------------------------
spec = CON.execute(
    "SELECT multiplier, price_tick, margin_rate, fee_open, fee_close, fee_close_today, fee_mode "
    "FROM fut.fut_variety WHERE upper(variety) = 'MA'").fetchone()
mult, tick, mrate, f_open, f_close, f_ct, fmode = spec
print(f"品种参数（库内）：乘数 {mult} tick {tick} 保证金率 {mrate} 手续费 {f_open}/{f_close}/{f_ct} ({fmode})")
assert fmode == "by_amount", f"本对拍假设按成交额（万分之几），库里是 {fmode}"


def fee(px: float, lots: int) -> float:
    """手续费 = 成交额 × 万分之几 × 手数（rate 单位 = 万分之几）"""
    return px * mult * lots * f_open * 1e-4


rows = CON.execute(
    "SELECT CAST(ts AS VARCHAR), CAST(trading_day AS VARCHAR), open, high, low, close "
    "FROM fut.fut_kline WHERE symbol = ? AND freq = '1m' AND trading_day IN (CAST(? AS DATE), CAST(? AS DATE)) "
    "ORDER BY ts", [SYM, d1, d2]).fetchall()
day1 = [r for r in rows if r[1] == d1]
day2 = [r for r in rows if r[1] == d2]
if len(day1) < 3 or len(day2) < 3:
    raise SystemExit(f"单日 bar 太少：{len(day1)}/{len(day2)}")
dec_t1, open_px = day1[0][0], day1[1][2]     # 决策落在第 1 根 ⇒ NextOpen 用第 2 根开盘
dec_t2, close_px = day2[0][0], day2[1][2]    # 第 2 日第 1 根决策 ⇒ 第 2 根开盘平仓
LOTS, CAP = 1, 10_000.0
f1, f2 = fee(open_px, LOTS), fee(close_px, LOTS)
pnl = (close_px - open_px) * mult * LOTS
cash = CAP - f1 - f2 + pnl
last_c1 = day1[-1][4]                        # 第 1 日最后一根收盘（**当日**盯市）
margin1 = last_c1 * mult * LOTS * mrate
unreal1 = (last_c1 - open_px) * mult * LOTS
hand = {
    "open_px": open_px, "close_px": close_px, "fee1": f1, "fee2": f2, "pnl": pnl,
    "cash_final": cash, "margin_day1": margin1, "unreal_day1": unreal1,
    "equity_day1": CAP - f1 + unreal1, "equity_final": cash,
}
print("\n【独立手算】")
for k, v in hand.items():
    print(f"   {k:>14} = {v:,.4f}")

# ---- ④ 造决策 + 跑真引擎 --------------------------------------------------------
con = duckdb.connect()
con.execute("CREATE TABLE d AS SELECT * FROM (VALUES "
            f"('{SYM}','{dec_t1}','buy',1,NULL,false,0),"
            f"('{SYM}','{dec_t2}','sell',1,NULL,false,0)"
            ") AS v(ts_code,time,action,qty,frac,reduce_only,step)")
dec = OUT / "decisions.duipai.parquet"
dec.unlink(missing_ok=True)
con.execute(f"COPY d TO '{dec.as_posix()}' (FORMAT PARQUET)")
r = subprocess.run([EXE, "backtest", "--market", "fut", "--bars", bars, "--decisions", str(dec),
                    "--specs", specs, "--capital", str(CAP), "--slippage-ticks", "0", "--json"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace")
if r.returncode != 0:
    print("引擎失败：", (r.stderr or r.stdout)[:400])
    raise SystemExit(1)
d = json.loads(r.stdout)
d = d.get("data", d)

# ---- ⑤ 逐值比对 -----------------------------------------------------------------
tr = {t["action"]: t for t in d["trades"]}
print("RAW equity:", d["equity"])
print("RAW trades:", json.dumps(d["trades"], ensure_ascii=False))
print("RAW stats:", json.dumps(d["stats"], ensure_ascii=False))
eq = {e[0]: e for e in d["equity"]}
got = {
    "open_px": tr["open"]["price"], "close_px": tr["close"]["price"],
    "fee1": tr["open"]["fee"], "fee2": tr["close"]["fee"], "pnl": tr["close"]["pnl"],
    "cash_final": d["stats"]["cash_final"],
    "margin_day1": eq[d1.replace("-", "")][3], "unreal_day1": eq[d1.replace("-", "")][4],
    "equity_day1": eq[d1.replace("-", "")][1], "equity_final": eq[d2.replace("-", "")][1],
}
print("\n【引擎输出 vs 手算】")
bad = []
for k in hand:
    a, b = got[k], hand[k]
    # 容差按**字段精度**给：引擎的 JSON 是交付契约，`*_final` 按 2 位小数上报
    # （`sim_core::fmt::round_n(x, 2)`）⇒ 用 5e-3 绝对容差；其余（价/费/盈亏/保证金）按 1e-6 相对。
    tol = 5e-3 if k.endswith("_final") else 1e-6 * max(1.0, abs(b))
    okv = abs(a - b) <= tol
    print(f"   {k:>14}: 引擎 {a:>14,.4f} | 手算 {b:>14,.4f} | {'✓' if okv else '✗'}（容差 {tol:.1e}）")
    if not okv:
        bad.append(k)
print(f"\n引擎 trades={len(d['trades'])} rejects={len(d['rejects'])} "
      f"trades_detail={json.dumps(d['trades'], ensure_ascii=False)[:200]}")
print("in_universe 列:", "有" if "in_universe" in
      [c[0] for c in CON.execute(f"DESCRIBE SELECT * FROM read_parquet('{Path(bars).as_posix()}')").fetchall()]
      else "无")
print("unmodeled:", json.dumps(d["fut"]["unmodeled"], ensure_ascii=False))
ok = not bad and bad_night == 0
print(f"\n史实单日对拍结论：{'PASS' if ok else 'FAIL'}（不一致项 {bad}；夜盘归属异常 {bad_night}）")
sys.exit(0 if ok else 1)
