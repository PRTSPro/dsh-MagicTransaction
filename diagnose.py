# -*- coding: utf-8 -*-
r"""回测结果异常的**四步归因**（2026-10-11；方法正本 backtest-cli\references\回测与产物.md §7）。

为什么需要：本轮为定位"理想路径 +186% vs 引擎 +53%"手写了 4 个探针脚本 —— 这类归因是**重复劳动**，
且每次口径都可能写歪。本模块把它固化成一条命令（产物自带，不需重跑回测）：

  ① **持仓结构**：trades.json 重建逐日持仓 ⇒ 并发持仓数 / 覆盖率 / **持有期分布**（僵尸持仓的特征是
     长尾：本轮实测同型缺陷曾让 6 只僵尸占满 8 个槽位）；
  ② **逐日残差**：equity_curve.csv vs benchmark_curve.csv 的日收益差 ⇒ top-N 偏差日 + 逐年汇总
     （**差异集中在少数几天** = 找那天的价格跳变/公司行为；均匀分布 = 成本/滞后/权重）；
  ③ **权益极值**：最大单日涨跌 + 最差/最好 5 日（数据事故的第一现场）；
  ④ **权重结构**（需 bars）：按原始价 mark-to-market ⇒ top1/top3/HHI 均值 + 持仓比
     （top1 ≫ 1/K = 权重口径问题，见 strategy-dev 契约速查 §8）。

用法：
    python -m strategy diagnose --run <run目录> [--bars <bars.parquet>] [--top 10] [--json]
    （bars 缺省从 metrics.json 的 out_dir 推断 <out_dir>/inputs/bars.day.parquet）
"""
from __future__ import annotations

import json
import os
from pathlib import Path


def _read_run(run_dir: str) -> dict:
    d = Path(run_dir)
    if not d.is_dir():
        raise FileNotFoundError(f"run 目录不存在：{run_dir}")
    out: dict = {"run_dir": str(d)}
    for name, key in (("metrics.json", "metrics"), ("run.json", "run")):
        p = d / name
        out[key] = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    tp = d / "trades.json"
    out["trades"] = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else []
    eq = d / "equity_curve.csv"
    out["equity"] = _read_csv(eq) if eq.exists() else []
    bm = d / "benchmark_curve.csv"
    out["bench"] = _read_csv(bm) if bm.exists() else []
    return out


def _read_csv(p: Path) -> list[dict]:
    """读带 # 注释头的 CSV（equity_curve.csv / benchmark_curve.csv 都带）。"""
    rows: list[dict] = []
    head: list[str] = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.strip() or ln.startswith("#"):
            continue
        if not head:
            head = [c.strip() for c in ln.split(",")]
            continue
        vals = ln.split(",")
        if len(vals) != len(head):
            continue
        rows.append(dict(zip(head, vals)))
    return rows


def _num(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def holdings(trades: list[dict], signals: dict | None = None, grace: int = 2) -> dict:
    """① 持仓重建 + **持仓 vs 信号一致性**（纯函数，--self-test 直接覆盖）。

    🔴 关键判据是 **orphan**（持仓但当日 signal=0）—— 这才是"僵尸持仓"的**可判据形式**：
    单遍路径下 signal 由 1 变 0 就该卖出，持仓却还在 ⇒ 要么卖出被拒，要么**边沿根本没产生**
    （本轮实测的根因：成分过滤写在信号序列上，掉出池的行整体消失）。
    "持有很久"本身**不是**缺陷（轮动策略会长期持有仍在目标集里的赢家），故只作信息项。
    grace：买入后 N 个交易日内豁免（决策日 signal=1、次日才成交）。
    """
    from collections import defaultdict
    # 先重建逐日持仓（供 orphan 判定）
    cur: dict[str, int] = defaultdict(int)
    by_day: dict[str, dict] = {}
    for t in sorted(trades, key=lambda x: (str(x.get("date") or ""), str(x.get("time") or ""))):
        code, qty = str(t.get("ts_code") or ""), int(t.get("qty") or 0)
        day = str(t.get("date") or "")[:10]
        if not code or qty <= 0:
            continue
        cur[code] += qty if str(t.get("side")) == "buy" else -qty
        if cur[code] <= 0:
            cur.pop(code, None)
        by_day[day] = dict(cur)
    days_sorted = sorted(by_day)
    orphan_days = 0
    orphan_codes: dict[str, int] = defaultdict(int)
    if signals:
        for i, day in enumerate(days_sorted):
            for code in by_day[day]:
                # 最近 grace 天内买入的豁免（找不到买入日就按豁免处理）
                bought_recent = any(
                    str(t.get("ts_code")) == code and str(t.get("side")) == "buy"
                    and days_sorted[max(0, i - grace)] <= str(t.get("date") or "")[:10] <= day
                    for t in trades)
                if bought_recent:
                    continue
                if signals.get((code, day)) == 0:
                    orphan_days += 1
                    orphan_codes[code] += 1
    from collections import defaultdict
    lots: dict[str, list[list]] = defaultdict(list)      # code -> [[qty, date], ...]
    spans: list[dict] = []
    cur: dict[str, int] = defaultdict(int)
    peak = 0
    days: list[str] = []
    for t in sorted(trades, key=lambda x: (str(x.get("date") or ""), str(x.get("time") or ""))):
        code = str(t.get("ts_code") or "")
        qty = int(t.get("qty") or 0)
        day = str(t.get("date") or "")[:10]
        if not code or qty <= 0:
            continue
        if str(t.get("side")) == "buy":
            lots[code].append([qty, day])
            cur[code] += qty
        else:
            left = qty
            while left > 0 and lots[code]:
                lot = lots[code][0]
                take = min(left, lot[0])
                spans.append({"ts_code": code, "from": lot[1], "to": day, "qty": take})
                lot[0] -= take
                left -= take
                if lot[0] == 0:
                    lots[code].pop(0)
            cur[code] = max(cur.get(code, 0) - qty, 0)
        if not days or days[-1] != day:
            days.append(day)
        peak = max(peak, sum(1 for v in cur.values() if v > 0))
    open_lots = [{"ts_code": c, "qty": v[0], "from": v[1]}
                 for c, ls in lots.items() for v in ls if v[0] > 0]
    spans_sorted = sorted(spans, key=lambda s: s["from"])
    longs = []
    for s in spans_sorted:
        try:
            n = (__import__("datetime").date.fromisoformat(s["to"])
                 - __import__("datetime").date.fromisoformat(s["from"])).days
        except ValueError:
            n = 0
        s["days"] = n
        if n >= 40:                     # 只作"长持"信息项（≥40 天）；僵尸判据见 orphan（持仓 vs 信号）
            longs.append(s)
    # 持有期分布（信息项：轮动策略长期持有赢家是正常的）
    dd = sorted(s["days"] for s in spans_sorted) or [0]
    return {"closed": len(spans_sorted), "open": len(open_lots), "peak_concurrent": peak,
            "hold_p50": dd[len(dd) // 2], "hold_p90": dd[min(len(dd) - 1, int(len(dd) * 0.9))],
            "hold_max": dd[-1],
            "long_holds": sorted(spans_sorted, key=lambda s: -s["days"])[:3],
            # 🔴 真正的僵尸判据：持仓但当日 signal=0（详见 docstring）
            "orphan_days": orphan_days,
            "orphan_codes": sorted(orphan_codes.items(), key=lambda kv: -kv[1])[:5],
            "codes_traded": len({str(t.get("ts_code")) for t in trades})}


def residual(equity: list[dict], bench: list[dict], top: int = 10) -> dict:
    """② 逐日残差（组合日收益 − 同池等权基准日收益）：top-N 偏差日 + 逐年汇总（纯函数）。"""
    e = {r["date"][:10]: _num(r.get("equity")) for r in equity if r.get("date")}
    bcol = next((c for c in (bench[0] if bench else {}) if c != "date"), None)
    # 🔴 benchmark_curve.csv 的列是**累计收益**（reports._benchmark_curve 写 `avg(close/first_close)-1`，
    #    首日 = 0），**不是净值** ⇒ 必须先还原成净值再算日收益；直接当净值用会算出 −3990% 这种数
    #    （实测踩到：2018-09-28 基准 −3990%）。equity_curve.csv 的列才是净值。
    b = ({r["date"][:10]: (1.0 + (_num(r.get(bcol)) or 0.0)) for r in bench if r.get("date")}
         if bcol else {})
    days = sorted(set(e) & set(b))
    rows = []
    for i in range(1, len(days)):
        d0, d1 = days[i - 1], days[i]
        if not e.get(d0) or not e.get(d1) or not b.get(d0) or not b.get(d1):
            continue
        pr = e[d1] / e[d0] - 1.0
        br = b[d1] / b[d0] - 1.0
        rows.append({"date": d1, "port": pr, "bench": br, "resid": pr - br})
    by_year: dict[str, dict] = {}
    for r in rows:
        y = r["date"][:4]
        a = by_year.setdefault(y, {"port": 1.0, "bench": 1.0, "resid": 0.0, "n": 0})
        a["port"] *= (1.0 + r["port"])
        a["bench"] *= (1.0 + r["bench"])
        a["resid"] += r["resid"]
        a["n"] += 1
    for y, a in by_year.items():
        a["port"] -= 1.0
        a["bench"] -= 1.0
    return {"days": len(rows), "bench_col": bcol,
            "top": sorted(rows, key=lambda r: -abs(r["resid"]))[:top],
            "by_year": dict(sorted(by_year.items())),
            "resid_sum": sum(r["resid"] for r in rows)}


def equity_extremes(equity: list[dict]) -> dict:
    """③ 权益极值：最大单日涨跌 + 最差/最好 5 日。"""
    e = [(r["date"][:10], _num(r.get("equity"))) for r in equity if r.get("date")]
    e = [(d, v) for d, v in e if v]
    rows = []
    for i in range(1, len(e)):
        if e[i - 1][1]:
            rows.append({"date": e[i][0], "ret": e[i][1] / e[i - 1][1] - 1.0})
    rows.sort(key=lambda r: r["ret"])
    return {"n": len(rows), "worst": rows[:5], "best": rows[-5:][::-1]}


def weights(run_dir: str, trades: list[dict], bars: str | None, top: int = 10) -> dict | None:
    """④ 权重结构（需 bars）：逐日按**原始价** mark-to-market ⇒ top1/top3/HHI 均值 + 持仓比。"""
    if not bars or not os.path.exists(bars):
        return None
    import duckdb
    import pandas as pd
    con = duckdb.connect(":memory:")
    try:
        bp = bars.replace("'", "''")
        df = con.execute(
            f"SELECT ts_code, CAST(time AS VARCHAR) d, close_raw FROM read_parquet('{bp}')").fetchdf()
    finally:
        con.close()
    if df.empty:
        return None
    px = {(r.ts_code, r.d[:10]): float(r.close_raw) for r in df.itertuples(index=False)
          if r.close_raw is not None}
    eq = {r["date"][:10]: _num(r.get("equity")) for r in _read_csv(Path(run_dir) / "equity_curve.csv")}
    cur: dict[str, int] = {}
    by_day: dict[str, dict] = {}
    # 🔴 逐日持仓必须覆盖**每个交易日**（成交日重建 + 其余日顺延）：原实现只在成交日落行
    # ⇒ 权重结构只反映"下单瞬间"（实测夹具 days=2、top1 0.59 的假象）。顺延后末行 = 期末结构。
    _tdays: dict[str, list] = {}
    for t in trades:
        d = str(t.get("date") or "")[:10]
        if d:
            _tdays.setdefault(d, []).append(t)
    for day in sorted(set(eq) | set(_tdays)):
        for t in sorted(_tdays.get(day, []),
                        key=lambda x: (str(x.get("date") or ""), str(x.get("time") or ""))):
            code, qty = str(t.get("ts_code") or ""), int(t.get("qty") or 0)
            if not code or qty <= 0:
                continue
            cur[code] = cur.get(code, 0) + (qty if str(t.get("side")) == "buy" else -qty)
            if cur[code] <= 0:
                cur.pop(code, None)
        by_day[day] = dict(cur)
    t1, t3, hhi, inv = [], [], [], []
    last: dict | None = None
    for day, pos in by_day.items():
        tot = eq.get(day)
        if not tot:
            continue
        vals = []
        for c, q in pos.items():
            p = px.get((c, day))
            if p:
                vals.append(q * p)
        s = sum(vals)
        if s <= 0:
            continue
        w = sorted((v / s for v in vals), reverse=True)
        t1.append(w[0])
        t3.append(sum(w[:3]))
        hhi.append(sum(x * x for x in w))
        inv.append(s / tot)
        last = {"date": day, "n_positions": len(vals), "top1": round(w[0], 4),
                "top3": round(sum(w[:3]), 4), "hhi": round(sum(x * x for x in w), 4),
                "invested": round(s / tot, 4)}
    if not t1:
        return None
    n = len(t1)
    return {"days": n, "top1_avg": round(sum(t1) / n, 4), "top3_avg": round(sum(t3) / n, 4),
            "hhi_avg": round(sum(hhi) / n, 4), "invested_avg": round(sum(inv) / n, 4),
            "last": last}


def _signals(run_dir: str) -> dict | None:
    """从 decisions_final.parquet 取 (ts_code, 日) → signal（单遍路径的逐日目标状态）。

    manage 策略的 decisions_final 是**决策集**（无 signal 列）⇒ 返回 None，orphan 判据自动跳过。
    """
    p = Path(run_dir) / "decisions_final.parquet"
    if not p.exists():
        return None
    import duckdb
    con = duckdb.connect(":memory:")
    try:
        cols = [x[0] for x in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{p.as_posix()}')").fetchall()]
        if "signal" not in cols:
            return None
        rows = con.execute(
            f"SELECT ts_code, CAST(time AS VARCHAR), signal FROM read_parquet('{p.as_posix()}')").fetchall()
    finally:
        con.close()
    return {(str(c), str(d)[:10]): (None if s is None else int(s)) for c, d, s in rows}


def diagnose(run_dir: str, bars: str | None = None, top: int = 10, zombie_days: int = 40) -> dict:
    r = _read_run(run_dir)
    m = r["metrics"] or {}
    bars_note = None
    if not bars:
        od = m.get("out_dir") or ""
        cand = Path(od) / "inputs" / "bars.day.parquet" if od else None
        bars = str(cand) if cand and cand.exists() else None
        if bars is None and od:
            # DEF-20261026-17 之后，成功 run 的 `inputs/` 缺省已被清理（可重建的大件）
            # ⇒ ④ 权重结构这一节**没法算**。说清原因与出路，别让它静默缺一块。
            pruned = (m.get("inputs_pruned") or {})
            bars_note = (
                "④ 权重结构未计算：该 run 的 bars 快照已按 DEF-20261026-17 清理"
                + ("（inputs_pruned.reason=success）" if pruned.get("reason") == "success" else "")
                + f"；需要这一节请用 `--bars <快照>` 显式指定（原路径 `{od}\\inputs\\bars.day.parquet` 已不存在）"
            )
    return {
        "run_dir": r["run_dir"],
        "meta": {"strategy": m.get("strategy"), "start": (m.get("run") or {}).get("start"),
                 "end": (m.get("run") or {}).get("end"),
                 "fill_mode": (m.get("run") or {}).get("fill_mode"),
                 "capital": (m.get("run") or {}).get("capital"),
                 "stats": m.get("stats"), "bars_path": bars},
        "holdings": holdings(r["trades"], signals=_signals(r["run_dir"])),
        "residual": residual(r["equity"], r["bench"], top),
        "equity": equity_extremes(r["equity"]),
        "weights": weights(r["run_dir"], r["trades"], bars, top),
        **({"weights_skip_reason": bars_note} if bars_note else {}),
    }


def _self_test() -> int:
    """判据自检：合成 trades/曲线 ⇒ 四步都能给出**已知答案**（含僵尸与单日跳空）。"""
    tr = [{"ts_code": "A", "date": "2024-01-02", "time": "2024-01-02 00:00:00", "side": "buy", "qty": 100},
          {"ts_code": "B", "date": "2024-01-02", "time": "2024-01-02 00:00:00", "side": "buy", "qty": 100},
          {"ts_code": "B", "date": "2024-03-01", "time": "2024-03-01 00:00:00", "side": "sell", "qty": 100},
          {"ts_code": "A", "date": "2024-06-01", "time": "2024-06-01 00:00:00", "side": "sell", "qty": 100}]
    h = holdings(tr)
    # orphan 判据：A 在 2024-03-01 仍持有、当日 signal=0（grace=0）⇒ 恰 1 个 orphan 持仓日
    h2 = holdings(tr, signals={("A", "2024-03-01"): 0, ("A", "2024-01-02"): 1}, grace=0)
    eq = [{"date": "2024-01-02", "equity": "100"}, {"date": "2024-01-03", "equity": "90"},
          {"date": "2024-01-04", "equity": "91"}]
    bm = [{"date": "2024-01-02", "equal_weight": "1"}, {"date": "2024-01-03", "equal_weight": "1.0"},
          {"date": "2024-01-04", "equal_weight": "1.01"}]
    rs = residual(eq, bm, top=2)
    ex = equity_extremes(eq)
    ok = (h["peak_concurrent"] == 2 and h["hold_max"] == 151 and h["long_holds"][0]["ts_code"] == "A"
          and h2["orphan_days"] == 1 and h2["orphan_codes"][0][0] == "A"
          and rs["days"] == 2 and abs(rs["top"][0]["resid"] - (-0.1)) < 1e-9
          and ex["worst"][0]["date"] == "2024-01-03")
    print("自检：%s（并发峰值=%d 最长持有=%dd orphan=%d 最大残差=%.3f 最差日=%s）" % (
        "通过" if ok else "不通过", h["peak_concurrent"], h["hold_max"], h2["orphan_days"],
        rs["top"][0]["resid"], ex["worst"][0]["date"]))
    return 0 if ok else 1
