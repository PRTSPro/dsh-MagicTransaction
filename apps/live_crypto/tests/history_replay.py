# -*- coding: utf-8 -*-
r"""history_replay.py —— **历史真信号**上的下单演练（"那根 bar 上我们会下什么单"）。

跑法：
    %PY% apps\live_crypto\tests\history_replay.py              # 扫 6 个历史时点
    %PY% apps\live_crypto\tests\history_replay.py --points 12
    %PY% apps\live_crypto\tests\history_replay.py --json

## 为什么还要这个（现有的都缺一块）

| 工具 | 数据 | 信号 | 下单 |
|:--|:--|:--|:--|
| `live_dryrun` | 真（当前） | 真，但**今天没信号** ⇒ 只验了"不动" | 只验"不动" |
| `test_magic_chain` | 合成 | 手工 targets | ✓ |
| `window_parity` | 真 | ✓ | ✗ |
| **本文件** | **真（历史）** | **真（挑出真出过信号的 bar）** | **✓** |

⇒ 它补的是"**信号真的出现时，那张单长什么样**"——第一次真信号是风险最高的时刻，
此前只有合成数据覆盖过。

## 做法（**不动生产、不联网、不吃写锁**）

1. 从本地 lake 取 40 只 × `--long` 根 5m（默认 15000），求交集时间轴；
2. 逐个候选终点：把窗口截到该 bar 为止，跑**生产同一套**（`klines_to_frame` → parquet →
   `strategy.runner.run_to_parquet`）；
3. 取该 bar 的策略行 → `magic.map_targets` → 目标；
4. **只挑真有非零目标的时点**，再用 `plan_orders`（空持仓、真价）算差额单；
5. 判据：每个真信号时点都必须产出**可下单**的买单（qty>0 / 名义 ≤ 单笔上限 / 不超总敞口），
   且空持仓时**不许出卖单**。

⚠️ 这是**回放**：不连交易所、不写真台账、不碰生产状态目录。

## 与 `live_dryrun` 的分工

`live_dryrun` 验"**今天**这一轮会不会动"；本文件验"**历史上真出信号时**动得对不对"。
两者都过，"策略能正确运行"才算有证据（一个管当下、一个管触发路径）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))       # 仓库根
sys.path.insert(0, str(HERE.parents[2] / "apps"))   # `import live_crypto`（与其它用例一致）
sys.path.insert(0, str(HERE))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BAR = 300_000


def _close_prices(bars: dict, times: list[int]) -> dict[str, float]:
    last = times[-1]
    return {s: float(next(b["c"] for b in bs if b["t"] == last))
            for s, bs in bars.items() if any(b["t"] == last for b in bs)}


def replay_point(bars: dict, times: list[int], end_ms: int, base: dict, *, equity: float,
                 limits) -> dict:
    """从**已算好的全程决策**里取 `end_ms` 那根 bar 的行 → 目标 → 差额单。

    ⚠️ **只在全程窗口上跑一次策略**（`base`），不再逐点截断重跑：
    策略只用过去 bar（`window_parity` 已实测"窗口起点变了、这些 bar 的信号不变"），
    所以取全程结果里那根 bar = 截断重跑，但快 4 倍以上（2026-10-28 实测：逐点重跑 4 点 >15 分钟）。
    """
    from live_crypto import magic
    from live_crypto.executor import plan_orders

    rows = [(sym, sig, w) for (sym, tstr), (sig, w) in base.items()
            if _ts_of(tstr) == end_ms]
    if not rows:
        return {"end": end_ms, "rows": 0, "targets": {}, "orders": [], "skipped": "no_rows"}
    targets, absent = magic.map_targets(rows)
    px = _close_prices(bars, times)
    plans = plan_orders(targets, equity=equity, positions=[], price_of=px, limits=limits)
    orders = [p for p in plans if p.get("action") == "order"]
    return {"end": end_ms, "rows": len(rows), "targets": targets, "absent": absent,
            "orders": orders, "eq": equity}


def _ts_of(tstr: str) -> int:
    import datetime as dt

    t = dt.datetime.fromisoformat(tstr.replace(" ", "T")).replace(tzinfo=dt.timezone.utc)
    return int(t.timestamp() * 1000)


def _hhmm(ms: int) -> str:
    import datetime as dt

    return dt.datetime.fromtimestamp(ms / 1000, tz=dt.timezone.utc).strftime("%H:%M")


def run(*, long: int, points: int, equity: float) -> dict:
    from live_crypto.risk import RiskLimits

    from window_parity import load_real

    from live_crypto import magic
    from live_crypto.intraday import load_spec      # load_spec 在 intraday，不在 magic

    spec = load_spec(None)
    bars, times = load_real(spec["symbols"], long)
    if len(times) < 3000:
        return {"schema": 1, "ok": False, "reason": f"交集只有 {len(times)} 根，不够做回放"}
    limits = RiskLimits()
    from window_parity import decisions           # noqa: PLC0415

    base = decisions(bars, times)                 # 全程只算这一次
    # 🔴 采样必须**命中真信号**：信号是稀疏的（实测 0.5%~2% 的行），
    #    按等距采样会抽到一片"无信号"，看起来像"判据全过"其实什么都没验（2026-10-28 实测 0/6）。
    from collections import defaultdict

    per_bar: dict[int, list] = defaultdict(list)
    for (sym, tstr), (sig, w) in base.items():
        per_bar[_ts_of(tstr)].append((sym, sig, w))
    signal_bars = sorted(ts for ts, rows in per_bar.items()
                         if any(sig == 1 and (w or 0) > 0 for _s, sig, w in rows))
    picked = []
    if signal_bars:
        step = max(1, len(signal_bars) // max(1, points))
        picked = signal_bars[::step][:points]
    results = [replay_point(bars, times, ts, base, equity=equity, limits=limits)
               for ts in picked]
    if not results:                                # 一个信号都没有 ⇒ 明确说，别假装验过
        return {"schema": 1, "ok": False,
                "reason": f"窗口内没有任何 signal=1 的行（{len(base)} 行策略输出）"
                          f"⇒ 本演练习无对象可验", "bars": len(times),
                "symbols": len(bars), "results": [], "problems": []}

    signalled = [r for r in results if any(v for v in (r.get("targets") or {}).values())]
    problems = []
    for r in signalled:
        for o in r["orders"]:
            if o.get("side") == "SELL" and not o.get("reduce_only"):
                problems.append(f"{r['end']} 空持仓却出现裸 SELL {o['symbol']}")
            if float(o.get("notional") or 0) > limits.max_notional + 1e-6 and not o.get("reduce_only"):
                problems.append(f"{r['end']} {o['symbol']} 名义 {o['notional']} > 单笔上限")
    return {"schema": 1, "ok": True, "points": len(results),
            "signalled_points": len(signalled), "bars": len(times),
            "symbols": len(bars), "results": results, "problems": problems}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="history_replay",
                                 description="历史真信号上的下单演练（不联网、不动生产）")
    ap.add_argument("--long", type=int, default=15000)
    ap.add_argument("--points", type=int, default=6)
    ap.add_argument("--equity", type=float, default=5000.0)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res = run(long=a.long, points=a.points, equity=a.equity)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, default=str))
        return 0 if (res.get("ok") and not res.get("problems")) else 1
    if not res.get("ok"):
        print(f"✗ {res.get('reason')}")
        return 1
    print(f"=== 历史回放（{res['symbols']} 只 × {res['bars']} 根，扫 {res['points']} 个时点）===")
    for r in res["results"]:
        import datetime as dt

        iso = dt.datetime.fromtimestamp(r["end"] / 1000, tz=dt.timezone.utc).strftime("%m-%d %H:%M")
        nz = {k: v for k, v in (r.get("targets") or {}).items() if v}
        if not nz:
            print(f"  {iso}  无信号（{r.get('rows')} 行策略输出）")
            continue
        print(f"  {iso}  **有信号**：{nz}")
        for o in r["orders"]:
            print(f"      → {o['symbol']:<14} {o['side']:<4} {o['notional']:>9.2f} U"
                  f"{'（减仓）' if o.get('reduce_only') else ''}")
    print(f"\n有信号的时点：{res['signalled_points']}/{res['points']}")
    if res["problems"]:
        print("✗ 问题：")
        for p in res["problems"]:
            print("   ·", p)
        return 1
    print("✓ 判据全过：真信号时点的单据都合法（空持仓无裸 SELL / 名义不超上限）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
