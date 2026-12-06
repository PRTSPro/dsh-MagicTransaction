# -*- coding: utf-8 -*-
r"""test_cap_walk_semantics.py —— 「层封顶丢弃的事件**不得**占用同标的下一次触发」回归。

跑法：`%PY% apps\live_crypto\tests\test_cap_walk_semantics.py`

## 这条回归防的是什么（2026-12-06，Leader 签的基准语义修正）

策略 `crypto_panic_rev_5m_2layer` 的基准 SQL 里有两道闸：
1. **逐标的不重叠**：同一标的上一笔没出场前不再开（`trig_time > last_exit`）；
2. **层并发封顶**：同一层同时最多 N 笔（`_cap_cte`）。

原实现把 ①跑在 ②**之前**，并且 ①用**所有候选**（含随后被 ②丢弃的）推进 `last_exit` ⇒
一个**从未开仓**的候选，照样把同标的的下一笔挡在门外。而 `_cap_cte` 自己的 docstring 写的是
「只依赖**已发生**的出场」—— 基准自己跟自己矛盾。引擎（`intraday.select_entries`）只按
**真正接受**的事件挡单，语义正确；2026-12-04 的 ATOM/CRV 4 条差异就是这么来的。

## 夹具（确定性，不读库/不联网）

* 40 只标的全平在 100；只有 ATOM(甲) / CRV(乙) 在 `T1` 跌 5% 触发；
* `alts_cap=1`：同一根 bar 上按字母序，**ATOM 占槽、CRV 被 cap 丢弃**；
* ATOM 的入场 bar 直接打穿 2% 止损 ⇒ `T1+1` 出场，**槽位在 T2 之前空出来**；
* CRV 在 `T2 = T1+3 根`（早于它**被丢弃那次**的假想出场 `T1+12`）**再次触发**。

判据：
* **修正后**：CRV@T2 必须被接受（它从没开过仓，没有"上一笔出场"）；
* **修正前**：CRV@T2 被 `_walk` 用假想出场挡住 ⇒ 本文件必红（这正是本条回归的"修前红态"）。
* 两版都必须保持：ATOM@T1 在、CRV@T1 不在（cap 语义不变）。
"""
from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))       # apps/
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "v2"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import duckdb                                                        # noqa: E402
import pandas as pd                                                  # noqa: E402

from 路径 import ROOT as REPO_ROOT                                   # noqa: E402 —— 路径单一来源，不写盘符

STRATEGY = (REPO_ROOT / "apps" / "strategy" / "examples" / "crypto" / "_retired"
            / "crypto_panic_rev_5m_2layer.py")
BAR = 5 * 60_000
T0 = datetime(2026, 1, 1)   # naive UTC（DuckDB 转 TIMESTAMP 需要；tz-aware 会依赖 pytz）
WARM = 130                    # 布林带 120 根 + 余量
T1 = WARM                     # 触发 bar 的序号
T2 = T1 + 3                   # 同标的再次触发（早于被丢弃那次的假想出场 T1+12）

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _load_mod():
    s = importlib.util.spec_from_file_location("_capwalk_strategy", STRATEGY)
    mod = importlib.util.module_from_spec(s)
    assert s.loader
    s.loader.exec_module(mod)
    return mod


def _bars(universe: list[str]) -> pd.DataFrame:
    """0~T2+20 根 5m bars：全平 100，只给 ATOM/CRV 造两次可控下跌。

    ⚠️ open/high/low 必须与 close 自洽（open=前收、high/low 包住实体）：
    第一版把 high 固定成 100，结果 CRV@T1 的**移动止盈**在入场当根就命中、假想出场被压到 T1+1，
    场景没复现（测试假绿）。这条注释就是那个坑。
    """
    rows = []
    n = T2 + 20
    prev = {s: 100.0 for s in universe}
    for i in range(n):
        t = T0 + timedelta(minutes=5 * i)
        for sym in universe:
            o = prev[sym]
            c = o
            low_override = None
            if sym == "ATOMUSDT":
                if i == T1:
                    c = 95.0                                  # 触发：−5%
                elif i == T1 + 1:
                    c = 95.0
                    low_override = 92.0                       # 入场 bar 打穿 2% 止损
                elif i > T1 + 1:
                    c = 95.0
            if sym == "CRVUSDT":
                if i == T1:
                    c = 95.0                                  # 第一次触发（会被 cap 丢弃）
                elif i == T2:
                    c = 90.25                                 # 第二次触发：−5%
                elif i > T2:
                    c = 90.25
                elif T1 < i < T2:
                    c = 95.0
            hi = max(o, c)
            lo = low_override if low_override is not None else min(o, c)
            rows.append({"ts_code": sym, "time": t, "open": o, "high": hi, "low": lo, "close": c})
            prev[sym] = c
    return pd.DataFrame(rows)


def main() -> int:
    mod = _load_mod()
    universe = [x.strip() for x in mod.CONFIG["universe"][0].split(":", 1)[1].split(",")]
    params = dict(mod.CONFIG["params"])
    params.update({"alts_cap": 1, "alts_hold_bars": 12, "alts_drop_thr": 0.02,
                   "alts_bb_w": 120, "alts_bb_k": 2.0, "alts_sl": 0.02,
                   "alts_arm": 0.02, "alts_trail": 0.015, "majors_cap": 1,
                   "max_positions": 10, "trade_start": "2024-02-01"})
    df = _bars(universe)
    con = duckdb.connect()
    con.register("bars", df)
    sql = mod._sql(params)                       # noqa: SLF001 —— 与回测同一份 SQL
    rows = con.execute(sql).fetchall()
    con.close()
    trig = {(r[0], r[1]) for r in rows if int(r[2]) == 1}
    t1 = T0 + timedelta(minutes=5 * T1)
    t2 = T0 + timedelta(minutes=5 * T2)

    print(f"夹具：{len(universe)} 只 × {len(df) // len(universe)} 根；alts_cap=1；T1={t1} T2={t2}")
    print(f"决策行：{len(rows)}；触发 {len(trig)} 条")
    check("ATOM@T1 被接受（cap 的胜者，语义不变）", ("ATOMUSDT", t1) in trig, f"{sorted(trig)}")
    check("CRV@T1 被 cap 丢弃（不在触发集）", ("CRVUSDT", t1) not in trig)
    # 🔴 本条就是修前红点：被 cap 丢弃的 CRV@T1 不该挡住 CRV@T2
    check("CRV@T2 被接受（丢弃事件的假想出场不得占用下一次触发）",
          ("CRVUSDT", t2) in trig,
          f"触发集里没有 CRV@{t2} —— 说明 `_walk` 仍用被 cap 丢弃的候选推进 last_exit")
    print(f"\n==> {'PASS' if FAIL == 0 else 'FAIL'} {PASS} 例通过 / {FAIL} 例失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
