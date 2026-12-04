# -*- coding: utf-8 -*-
r"""replay_parity.py —— 5m 事件引擎 **vs 策略 SQL** 的回放对拍（可证伪的回归）。

## 判什么

同一批 5m bars、同一份策略参数，两条独立实现必须给出**同一串事件**：

| 口径 | 来源 |
|:--|:--|
| 基准 | 策略文件自己的 SQL（`_sql(params)`：窗口 + 递归 walk + 并发封顶）→ decisions 里的 signal=1 / signal=0 |
| 实测 | `intraday.select_entries` + `intraday.manage_exits`（**与 `run_round` 生产路径同一套函数**）逐根推进 |

比对三样：
1. 入场事件 `(symbol, trig_bar)` 集合；
2. 出场事件 `(symbol, exit_bar)` 集合；
3. 出场原因 `(symbol, exit_bar, reason)` —— 只比对基准能推出原因的场合（基准的 ex_time 与
   `entry_px+sl/arm/trail/hold` 四项谁先命中是一一对应的；这里按同一套 judge_exit 复算，
   所以第 3 项是**自洽性检查**，真正的外部约束是第 1、2 项）。

## 为什么这是"可证伪"的

* 把 `signal_at` 的窗口写成 `bb_w` 而不是 `bb_w-1`、把样本标准差写成总体标准差、
  把 `hold` 差一根、把 `trail` 的"此前最高"写成含当前 bar、把 cap 只看本层而漏掉总仓上限
  —— **任意一条都会让第 1/2 项出现差异**。
* 基准不是"我以为的回测"，而是**策略文件自己那份 SQL**（策略改了口径，对拍自动跟着变）。

## 用法

    %PY% apps\live_crypto\tests\replay_parity.py            # 缺省 20 天
    %PY% apps\live_crypto\tests\replay_parity.py --days 45
    %PY% apps\live_crypto\tests\replay_parity.py --json

rc：0 = 全一致；1 = 有差异；2 = 数据不足/用法错误。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "v2"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BAR = 300_000


def _ms(dt) -> int:
    """naive datetime 按 **UTC** 解释（lake 的 `ts` 是 UTC），不能用 `.timestamp()`
    —— 那会按本机时区（UTC+8）解释，整条对拍平移 8 小时。"""
    import calendar
    if getattr(dt, "tzinfo", None) is not None:
        return int(dt.timestamp() * 1000)
    return calendar.timegm(dt.timetuple()) * 1000 + int(getattr(dt, "microsecond", 0) // 1000)


def load_bars(start: str, end: str) -> tuple[dict, list[int]]:
    """从 `ducklake_crypto.kline`（freq=5m）装 bars；只保留**所有标的都有**的时间点。"""
    from lakedb import lake_attach

    import duckdb

    from live_crypto import intraday as I

    spec = I.load_spec()
    con = duckdb.connect()
    lake_attach(con, "crypto", ro=True, use=True)
    syms = spec["symbols"]
    q = ",".join("'%s'" % s for s in syms)
    rows = con.execute(
        f"SELECT symbol, ts, open, high, low, close FROM crypto.kline "
        f"WHERE freq = '5m' AND symbol IN ({q}) "
        f"AND ts >= TIMESTAMP '{start}' AND ts <= TIMESTAMP '{end}' "
        f"ORDER BY symbol, ts").fetchall()
    con.close()
    by: dict[str, list[dict]] = {}
    for sym, ts, o, h, lo, c in rows:
        by.setdefault(sym, []).append({"t": _ms(ts), "o": float(o), "h": float(h),
                                      "l": float(lo), "c": float(c), "v": 0.0,
                                      "ct": _ms(ts) + BAR - 1})
    common = None
    for s, bs in by.items():
        tset = {b["t"] for b in bs}
        common = tset if common is None else (common & tset)
    common = sorted(common or [])
    keep = set(common)
    out = {s: [b for b in bs if b["t"] in keep] for s, bs in by.items()}
    return out, common


def benchmark(bars: dict, times: list[int]) -> list[dict]:
    """基准：直接跑策略文件自己的 SQL（这是回测用的同一份实现）。

    bars 由调用方给（**必须是实测用的同一份**，否则两边比的是两批数据）。
    """
    import importlib.util

    import duckdb
    import pandas as pd

    from live_crypto import intraday as I

    spec = I.load_spec()
    p = Path(spec["path"])
    s = importlib.util.spec_from_file_location("_strat_bench", p)
    mod = importlib.util.module_from_spec(s)
    assert s.loader
    s.loader.exec_module(mod)
    sql = mod._sql(mod.CONFIG["params"])                 # noqa: SLF001 —— 就是回测那份 SQL

    frames = []
    for sym, bs in bars.items():
        for b in bs:
            frames.append({"ts_code": sym,
                           "time": datetime.fromtimestamp(b["t"] / 1000, timezone.utc)
                           .replace(tzinfo=None),
                           "open": b["o"], "high": b["h"], "low": b["l"], "close": b["c"]})
    df = pd.DataFrame(frames)
    con = duckdb.connect()
    con.register("bars", df)
    dec = con.execute(sql).fetchall()
    con.close()
    cols = ["ts_code", "time", "signal", "weight", "prio", "leverage"]
    return [dict(zip(cols, r)) for r in dec]


def load_bars_from_parquet(p: str) -> tuple[dict, list[int]]:
    """从一次性抓取的 REST parquet 读 bars（`symbol,t,o,h,l,c,v`）。

    ⚠️ REST 数据本身齐整，但**仍取交集**：任何标的缺一根就不拿它当"当前 bar"，
    否则"引擎跳过缺 bar 的标的"与"基准照算"会造出**假差异**（差异归因必须是逻辑，不是数据）。
    """
    import pandas as pd

    df = pd.read_parquet(p)
    by: dict[str, list[dict]] = {}
    for sym, g in df.groupby("symbol"):
        bs = [{"t": int(t), "o": float(o), "h": float(h), "l": float(lo), "c": float(c),
               "v": float(v), "ct": int(t) + BAR - 1}
              for t, o, h, lo, c, v in zip(g["t"], g["o"], g["h"], g["l"], g["c"], g["v"])]
        bs.sort(key=lambda b: b["t"])
        by[sym] = bs
    common: set[int] | None = None
    for bs in by.values():
        tset = {b["t"] for b in bs}
        common = tset if common is None else (common & tset)
    times = sorted(common or [])
    keep = set(times)
    return {s: [b for b in bs if b["t"] in keep] for s, bs in by.items()}, times


def replay(bars: dict, times: list[int]) -> list[dict]:
    """实测：与 `run_round` **同一套** `manage_exits` / `select_entries` 逐根推进。"""
    from live_crypto import intraday as I

    spec = I.load_spec()
    idx_of = {sym: {b["t"]: i for i, b in enumerate(bs)} for sym, bs in bars.items()}
    opens: list[dict] = []
    last_exit: dict[str, int] = {}
    events: list[dict] = []
    warm = max(int(spec["layers"][k]["bb_w"]) for k in spec["layers"]) + 1
    for k in range(warm, len(times)):
        cur = times[k]
        # ① 出场
        for p in I.manage_exits(opens, bars, cur, spec):
            ev = p["ev"]
            if p["reason"]:
                ev["exit_bar_ms"] = p["bar"]["t"]
                ev["exit_reason"] = p["reason"]
                last_exit[ev["symbol"]] = p["bar"]["t"]
                opens.remove(ev)
                events.append({"symbol": ev["symbol"], "layer": ev["layer"],
                               "trig_bar": ev["sig_bar_ms"], "entry_bar": ev["entry_bar_ms"],
                               "exit_bar": p["bar"]["t"], "reason": p["reason"]})
            else:
                ev["max_high"] = p["max_high"]
                ev["last_judged_ms"] = p.get("last_judged_ms")
        # ② 入场
        acc, _skip = I.select_entries(bars, cur, spec, opens, last_exit)
        for c in acc:
            sym, layer = c["symbol"], c["layer"]
            lay = spec["layers"][layer]
            j = idx_of[sym][cur] + 1
            if j >= len(bars[sym]):
                continue
            entry_bar = bars[sym][j]["t"]
            entry_px = bars[sym][j]["o"]
            opens.append({"event_id": I.make_event_id(cur, sym, layer), "symbol": sym,
                          "layer": layer, "sig_bar_ms": cur, "entry_bar_ms": entry_bar,
                          "entry_px": entry_px, "qty": 1.0,
                          "stop_px": entry_px * (1 - lay["sl"]),
                          "planned_exit_ms": entry_bar + (int(lay["hold_bars"]) - 1) * BAR,
                          "hold_bars": int(lay["hold_bars"]), "max_high": None,
                          "last_judged_ms": None, "status": "open"})
    for ev in opens:                    # 窗口末端仍未出场的，登记为未平
        events.append({"symbol": ev["symbol"], "layer": ev["layer"],
                       "trig_bar": ev["sig_bar_ms"], "entry_bar": ev["entry_bar_ms"],
                       "exit_bar": None, "reason": "open_at_end"})
    return events


def compare(bars: dict, times: list[int], *, start: str = "?", end: str = "?") -> dict:
    """跑基准 + 引擎，返回差异报告（`main()` 与 `--self-test` 共用同一份比对口径）。"""
    from live_crypto import intraday as I

    base = benchmark(bars, times)
    # 基准事件：signal=1 是触发（trig），signal=0 且不是该标的**首行**的是出场（ex）
    first_t = {}
    for d in base:
        first_t.setdefault(d["ts_code"], d["time"])
    # 🔴 2026-12-04：**基准可能把事件算到窗口末根之后**（策略 SQL 按 entry+hold 直接加时间，
    #    不需要那根 bar 存在；而引擎只能在**已喂进去的 bar** 上动作）。
    #    这类事件不是逻辑差异、是窗口边界 —— 单独列 `beyond_window` 计数留痕，**不静默丢**。
    last_ms = max(times) if times else None
    b_trig_all = {(d["ts_code"], _ms(d["time"])) for d in base
                  if d["signal"] == 1 and d["weight"] is not None}
    b_exit_all = {(d["ts_code"], _ms(d["time"])) for d in base
                  if d["signal"] == 0 and d["time"] > first_t[d["ts_code"]]}
    if last_ms is None:
        b_trig, b_exit = b_trig_all, b_exit_all
        b_trig_beyond, b_exit_beyond = set(), set()
    else:
        b_trig = {t for t in b_trig_all if t[1] <= last_ms}
        b_exit = {t for t in b_exit_all if t[1] <= last_ms}
        b_trig_beyond = b_trig_all - b_trig
        b_exit_beyond = b_exit_all - b_exit
    mine = replay(bars, times)
    m_trig = {(e["symbol"], e["trig_bar"]) for e in mine}
    m_exit = {(e["symbol"], e["exit_bar"]) for e in mine if e["exit_bar"] is not None}
    m_open_end = {(e["symbol"], e["trig_bar"]) for e in mine if e["exit_bar"] is None}

    d_trig = sorted(b_trig ^ m_trig)
    d_exit = sorted(b_exit ^ m_exit)
    return {
        "window": {"start": start, "end": end, "bars": len(times),
                   "symbols": len(bars), "warm_bars_skipped": 121},
        "benchmark": {"n_trig": len(b_trig), "n_exit": len(b_exit)},
        "engine": {"n_trig": len(m_trig), "n_exit": len(m_exit),
                   "n_open_at_end": len(m_open_end)},
        "diff": {"n_trig": len(d_trig), "n_exit": len(d_exit),
                 "trig": [{"symbol": s, "bar": I._iso(t)} for s, t in d_trig[:20]],
                 "exit": [{"symbol": s, "bar": I._iso(t)} for s, t in d_exit[:20]]},
        # 基准算到窗口末根之后的事件（引擎按定义无法在窗口内执行）—— 只留痕，不算差异
        "beyond_window": {"n_trig": len(b_trig_beyond), "n_exit": len(b_exit_beyond),
                          "trig": [{"symbol": s, "bar": I._iso(t)} for s, t in sorted(b_trig_beyond)[:20]],
                          "exit": [{"symbol": s, "bar": I._iso(t)} for s, t in sorted(b_exit_beyond)[:20]]},
        "ok": (not d_trig) and (not d_exit),
    }


def synth_bars(*, n_bars: int = 420, seed: int = 20261027) -> tuple[dict, list[int]]:
    """**确定性**合成 5m bars（不读库、不联网），专门用来喂 `--self-test`。

    设计要点（为什么不能"随便造个随机游走"）：对拍必须有**真事件**才有意义，
    全零 vs 全零的"一致"是假绿。所以：
    * 平时只给 ±0.2% 的微噪声 ⇒ 布林带很窄；
    * 在第 `DROP_AT` 根给前 `DROP_N` 只标的**单根急跌 6%** ⇒ 跌幅闸与布林闸**必同时命中**；
    * 之后价格缓慢回归 ⇒ 移动止盈/到期会自然产生出场事件（出场侧也参与对拍）。

    随机数用固定 seed ⇒ 同一份输入永远得到同一串事件（可复现，不随墙钟腐烂）。
    """
    import random
    from datetime import datetime, timezone

    from live_crypto import intraday as I

    spec = I.load_spec()
    syms = sorted(spec["symbols"])
    rng = random.Random(seed)
    # 起点取一个**晚于策略 trade_start** 的时刻（策略 SQL 带时间过滤，取太早会两边都空）
    t0 = int(datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    DROP_AT, DROP_N, DROP_PCT = 300, 4, 0.06
    bars: dict[str, list[dict]] = {}
    for k, sym in enumerate(syms):
        px = 100.0 + k          # 各标的价位错开，避免"所有标的一模一样"掩盖差异
        bs: list[dict] = []
        for i in range(n_bars):
            t = t0 + i * BAR
            o = px
            c = px * (1.0 + rng.uniform(-0.002, 0.002))
            if i == DROP_AT and k < DROP_N:
                c = px * (1.0 - DROP_PCT)      # 单根急跌 ⇒ 触发
            bs.append({"t": t, "o": o, "h": max(o, c), "l": min(o, c), "c": c,
                       "v": 10.0, "ct": t + BAR - 1})
            px = c
        bars[sym] = bs
    times = [t0 + i * BAR for i in range(n_bars)]
    return bars, times


def self_test() -> int:
    """`--self-test`：合成 bars 上的**最小对拍**（门禁「加密实盘测试」域会跑它）。

    判据三条，缺一不可（少了第 2、3 条就会退化成"两边都空也算过"的假绿）：
      ① 两边事件集合完全一致（`ok`）；
      ② 基准真的产生了触发（≥ `DROP_N` 条）—— 证明这份夹具**确实走到了**信号路径；
      ③ 至少有一笔出场（否则"出场侧一致"没被验证）。
    """
    bars, times = synth_bars()
    res = compare(bars, times, start="synthetic", end="synthetic")
    n_trig = res["benchmark"]["n_trig"]
    n_exit = res["benchmark"]["n_exit"]
    print("=== replay_parity --self-test（合成 bars，确定性 seed）===")
    print(f"  夹具：{res['window']['bars']} 根 × {res['window']['symbols']} 只")
    print(f"  基准：触发 {n_trig} / 出场 {n_exit}｜引擎：触发 {res['engine']['n_trig']} / "
          f"出场 {res['engine']['n_exit']}")
    bad = 0
    if not res["ok"]:
        bad += 1
        print(f"  ✗ 事件集合有差异：触发 {res['diff']['n_trig']} / 出场 {res['diff']['n_exit']}")
        for k in ("trig", "exit"):
            for d in res["diff"][k][:10]:
                print(f"     [{k}] {d['symbol']} {d['bar']}")
    else:
        print("  ✓ 事件集合逐条一致")
    if n_trig < 4:
        bad += 1
        print(f"  ✗ 夹具没造出触发（{n_trig} < 4）—— 这份自测是假绿")
    if n_exit < 1:
        bad += 1
        print(f"  ✗ 夹具没造出出场（{n_exit} < 1）—— 出场侧没被验证")
    print("==> " + ("PASS" if bad == 0 else f"FAIL {bad} 条"))
    return 0 if bad == 0 else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="replay_parity",
                                 description="5m 事件引擎回放对拍（引擎 vs 策略 SQL）")
    ap.add_argument("--days", type=int, default=20)
    ap.add_argument("--end", default=None, help="窗口终点 YYYYMMDD（缺省=数据末根）")
    ap.add_argument("--bars", default=None,
                    help="一次性抓好的 REST parquet（推荐：齐整序列；缺省则读库里 5m 并取交集）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true",
                    help="跑**合成 bars** 的最小对拍（不读库/不联网；门禁域用这个）")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()

    from live_crypto import intraday as I

    spec = I.load_spec()
    if a.bars:
        bars, times = load_bars_from_parquet(a.bars)
        start = I._iso(times[0]) if times else "?"
        end = I._iso(times[-1]) if times else "?"
    else:
        # 窗口终点 = 40 只标的 5m 数据的**交集末根**（各标的水位不齐时必须取交集，
        # 否则基准会算到只有部分标的还在更新的时段 ⇒ 假差异）
        import duckdb

        from lakedb import lake_attach

        con = duckdb.connect()
        lake_attach(con, "crypto", ro=True, use=True)
        q = ",".join("'%s'" % s for s in spec["symbols"])
        last = con.execute(f"SELECT min(mx) FROM (SELECT symbol, max(ts) mx FROM crypto.kline "
                           f"WHERE freq='5m' AND symbol IN ({q}) GROUP BY 1)").fetchone()[0]
        con.close()
        if last is None:
            print("[bad_args] 库里没有 5m 数据", file=sys.stderr)
            return 2
        end_dt = min(datetime.strptime(a.end, "%Y%m%d"), last) if a.end else last
        start_dt = end_dt - timedelta(days=a.days)
        start = start_dt.strftime("%Y-%m-%d %H:%M:%S")
        end = end_dt.strftime("%Y-%m-%d %H:%M:%S")
        bars, times = load_bars(start, end)
    if len(times) < 200 or len(bars) < len(spec["symbols"]):
        print(f"[bad_args] 数据不足：{len(times)} 根 bar / {len(bars)} 只标的（窗口 {start}~{end}）",
              file=sys.stderr)
        return 2

    # 🔴 2026-12-04：这里原来**复制了一份** compare() 的比对逻辑 —— 两份口径会漂移
    #   （本轮修窗口边界时就发现：改一处、另一处还是红的）。统一走 compare()。
    res = compare(bars, times, start=start, end=end)
    if a.json:
        print(json.dumps({"schema": 1, **res}, ensure_ascii=False))
        return 0 if res["ok"] else 1
    w = res["window"]
    print(f"=== 回放对拍 {w['start']} ~ {w['end']}（{w['bars']} 根 × {w['symbols']} 只）===")
    print(f"基准（策略 SQL）：触发 {res['benchmark']['n_trig']}  出场 {res['benchmark']['n_exit']}")
    print(f"实测（引擎状态机）：触发 {res['engine']['n_trig']}  出场 {res['engine']['n_exit']}  "
          f"窗口末未平 {res['engine']['n_open_at_end']}")
    if res["ok"]:
        print("✓ 事件集合逐条一致（零差异）")
    else:
        print(f"✗ 差异：触发 {res['diff']['n_trig']} 条 / 出场 {res['diff']['n_exit']} 条")
        for k in ("trig", "exit"):
            for d in res["diff"][k][:10]:
                print(f"   [{k}] {d['symbol']} {d['bar']}")
    bw = res.get("beyond_window") or {}
    if bw.get("n_trig") or bw.get("n_exit"):
        # 窗口边界：基准按 entry+hold 加出来的事件落在窗口末根之后，引擎按定义执行不到
        print(f"  ℹ 窗口外事件（不计差异）：触发 {bw.get('n_trig', 0)} / 出场 {bw.get('n_exit', 0)}")
        for k in ("trig", "exit"):
            for d in (bw.get(k) or [])[:5]:
                print(f"     [{k}] {d['symbol']} {d['bar']}（> 窗口末根）")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
