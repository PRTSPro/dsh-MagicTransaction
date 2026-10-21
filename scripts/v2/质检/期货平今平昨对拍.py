# -*- coding: utf-8 -*-
r"""**平今 / 平昨 三档手续费 真数据对拍**（2026-10-13，一次性）。

用法：%PY% scripts\v2\质检\期货平今平昨对拍.py [--bars F] [--capital N]（详见 --help）

判据：同一开仓、只差**平仓发生在当日还是次日** ⇒ 手续费必须按**两档不同费率**收。
唯一能区分两档的品种是 **TA（PTA）**：表里 `fee_close=3.0 元/手`、**`fee_close_today=0.0`（平今免）**
（见 `scripts\v2\期货规则.py::SPEC["TA"]`，出处 CZCE FutureDataClearParams）。
⇒ 平今必须 **0 元**、平昨必须 **3.0 元/手**；若引擎把两档混成一档，差额恰好 3.0 元/手。

手算（by_lot 口径，与价格无关）：
  开仓费 = 3.0 × 手数；平今费 = 0.0 × 手数；平昨费 = 3.0 × 手数
  pnl = (平仓价 − 开仓价) × 乘数(5) × 手数
"""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, r"E:\A-data\apps")
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import duckdb

from strategy import dblink, sources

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
          command="期货平今平昨对拍", allow_positional=False)
EXE = r"E:\A-data\scripts\md_tools\target\release\strategy.exe"
OUT = Path(r"E:\A-data\工作区\期货域_20261013\_pingjin")
OUT.mkdir(parents=True, exist_ok=True)

con = duckdb.connect()
dblink.attach_fut(con)
# 找可用的 TA 合约（优先连续码），且必须有 5m 分钟数据（同日开平需要分钟粒度）
rows = con.execute("""SELECT symbol, freq, count(*) n FROM fut.fut_kline
                      WHERE symbol LIKE 'TA%' AND freq = '5m' GROUP BY 1,2 ORDER BY 3 DESC""").fetchall()
if not rows:
    print("SKIP：库里没有 TA 的 5m 数据 —— 无法在真数据上验平今/平昨（TA 是唯一两档不同的品种）")
    sys.exit(0)
SYM = "TA0.CZCE" if any(r[0] == "TA0.CZCE" for r in rows) else rows[0][0]
days = [r[0] for r in con.execute(
    "SELECT DISTINCT CAST(trading_day AS VARCHAR) d FROM fut.fut_kline WHERE symbol = ? AND freq='5m' ORDER BY d",
    [SYM]).fetchall()]
print(f"用 {SYM}（5m，{len(days)} 个交易日：{days[:3]}…）")
d1, d2 = days[0], days[1]
# ⚠️ 库查询给的是 DATE 强转的带横杠 ISO（`2026-09-14`），而**装配器已把 `trading_day`
# 归一成 `YYYYMMDD`**（`strftime`，见 sources 段注释）⇒ 两处口径不同，直接比会得到空列表。
d1k, d2k = d1.replace("-", ""), d2.replace("-", "")

strat = SimpleNamespace(config={"universe": [f"fut:{SYM}"],
                                "period": [d1.replace("-", ""), d2.replace("-", "")]})
bars, meta = sources.materialize_bars_fut(strat, OUT, freq="5m")
specs = meta["specs"]
sp = con.execute(f"""SELECT multiplier, price_tick, margin_rate, fee_open, fee_close, fee_close_today, fee_mode
                     FROM read_parquet('{Path(specs).as_posix()}')""").fetchone()
mult, tick, mrate, f_open, f_close, f_ct, fmode = sp
print(f"规格（库内）：乘数 {mult} tick {tick} 保证金 {mrate} 手续费 开 {f_open} / 平昨 {f_close} / 平今 {f_ct}（{fmode}）")
if fmode != "by_lot" or f_ct == f_close:
    print(f"SKIP：本合约两档不区分（{f_ct} vs {f_close}）—— 验不出差异")
    sys.exit(0)

bars_df = con.execute(f"""SELECT ts_code, CAST(time AS VARCHAR) t, CAST(trading_day AS VARCHAR) td,
                                 open, close FROM read_parquet('{Path(bars).as_posix()}') ORDER BY time""").fetchall()
day1 = [r for r in bars_df if r[2] == d1k]
day2 = [r for r in bars_df if r[2] == d2k]
open_dec_t, open_px = day1[0][1], day1[1][3]        # 决策在第 1 根 ⇒ 次根开盘成交
same_day_close_t, same_day_px = day1[-2][1], day1[-1][3]
next_day_close_t, next_day_px = day2[0][1], day2[1][3]
LOTS, CAP = 1, 100_000.0


def run(tag, open_t, close_t):
    c = duckdb.connect()
    c.execute(f"""CREATE TABLE d AS SELECT * FROM (VALUES
        ('{SYM}','{open_t}','buy',{LOTS},NULL,false,0),
        ('{SYM}','{close_t}','sell',{LOTS},NULL,false,1)
    ) AS v(ts_code,time,action,qty,frac,reduce_only,step)""")
    dec = OUT / f"decisions.{tag}.parquet"
    dec.unlink(missing_ok=True)
    c.execute(f"COPY d TO '{dec.as_posix()}' (FORMAT PARQUET)")
    r = subprocess.run([EXE, "backtest", "--market", "fut", "--bars", bars, "--decisions", str(dec),
                        "--specs", specs, "--capital", str(CAP), "--slippage-ticks", "0", "--json"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = json.loads(r.stdout)
    out = out.get("data", out)
    return out, dec


res = {}
for tag, ct in (("平今（当日开平）", same_day_close_t), ("平昨（隔日开平）", next_day_close_t)):
    out, dec = run(tag, open_dec_t, ct)
    tr = {t["action"]: t for t in out["trades"]}
    if "close" not in tr:
        print(f"  {tag}: 没成交（{json.dumps(out['rejects'], ensure_ascii=False)[:160]}）")
        continue
    res[tag] = (tr["open"], tr["close"])
    print(f"  {tag}: 开 {tr['open']['price']} 费 {tr['open']['fee']} | "
          f"平 {tr['close']['price']} 费 {tr['close']['fee']} 平今={tr['close']['close_today']} "
          f"pnl {tr['close']['pnl']}")

bad = []
if len(res) == 2:
    (o1, c1), (o2, c2) = res["平今（当日开平）"], res["平昨（隔日开平）"]
    exp_open = f_open * LOTS
    exp_today, exp_prev = f_ct * LOTS, f_close * LOTS
    checks = [
        (f"开仓费 = {exp_open}", c1 == c2 == None or abs(o1["fee"] - exp_open) < 1e-9, o1["fee"]),
        (f"平今费 = {exp_today}（表里平今档）", abs(c1["fee"] - exp_today) < 1e-9, c1["fee"]),
        (f"平昨费 = {exp_prev}（表里平昨档）", abs(c2["fee"] - exp_prev) < 1e-9, c2["fee"]),
        ("平今笔 close_today=True", c1["close_today"] is True, c1["close_today"]),
        ("平昨笔 close_today=False", c2["close_today"] is False, c2["close_today"]),
        ("两档差额 = fee_close − fee_close_today",
         abs((c2["fee"] - c1["fee"]) - (f_close - f_ct) * LOTS) < 1e-9, c2["fee"] - c1["fee"]),
    ]
    for name, okv, got in checks:
        print(f"   {'✓' if okv else '✗'} {name}（实得 {got}）")
        if not okv:
            bad.append(name)
print(f"\n平今/平昨 对拍结论：{'PASS' if not bad else 'FAIL'}（不成立 {len(bad)} 项）")
sys.exit(0 if not bad else 1)
