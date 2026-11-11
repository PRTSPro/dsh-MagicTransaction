# -*- coding: utf-8 -*-
r"""review.py —— T+1 复盘评估：**候选信号到底赚不赚**（纸面执行口径）。

口径（与报告第 1 节一致，写死在这里以便对拍）：
  · 入场 = 信号日 **次一交易日开盘**（原始价 `raw_open`）——实盘 T+1 开盘执行的等价假设；
  · 收益 = 次 N 个交易日收盘 / 入场价 − 1；`d1` 即"买入后次日"（参考系统的灯色口径之一）；
  · MFE/MAE = 入场后 N 日内最高/最低价相对入场价（衡量"拿得住/吃得住"）；
  · 未成交候选（一字板开盘等）**不剔除**（口径声明：纸面口径不建模可成交性）。
"""
from __future__ import annotations

import duckdb

from . import config, feeds, store


def _forward(bars_path: str, codes: list[str], signal_date: str, window: int) -> dict:
    d0 = feeds._iso(signal_date)
    con = duckdb.connect(":memory:")
    try:
        cl = ",".join("'" + c.replace("'", "''") + "'" for c in codes)
        df = con.execute(
            # 🔴 `CAST(time AS TIMESTAMP)`（2026-10-13 加）：**期货的 `time` 是 VARCHAR**
            # （装配器刻意 `CAST(k.ts AS VARCHAR)`）⇒ 直接 `strftime(time,…)` 会 BinderException
            # （选不出最佳重载）。CAST 对 TIMESTAMP 是 no-op ⇒ 其他域逐位不变。
            f"SELECT ts_code, strftime(CAST(time AS TIMESTAMP),'%Y-%m-%d') AS d, "
            f"raw_open, raw_high, raw_low, raw_close "
            f"FROM read_parquet('{bars_path}') WHERE ts_code IN ({cl}) "
            f"AND strftime(CAST(time AS TIMESTAMP),'%Y-%m-%d') >= '{d0}' "
            f"ORDER BY ts_code, d").df()
    finally:
        con.close()
    out: dict = {}
    for code, g in df.groupby("ts_code"):
        g = g.reset_index(drop=True)
        if len(g) < 2:
            continue
        entry = g.loc[1, "raw_open"]                       # 次一交易日开盘
        if entry is None or float(entry) <= 0:
            continue
        fwd = g.iloc[1:1 + int(window)]
        closes = fwd["raw_close"].astype(float)
        rec = {"entry": float(entry)}
        for n in (1, 5, 20):
            rec[f"d{n}"] = (float(closes.iloc[n - 1]) / float(entry) - 1.0) if len(closes) >= n else None
        rec["mfe"] = float(fwd["raw_high"].astype(float).max() / float(entry) - 1.0) if len(fwd) else None
        rec["mae"] = float(fwd["raw_low"].astype(float).min() / float(entry) - 1.0) if len(fwd) else None
        out[code] = rec
    return out


def evaluate(strategy: str, bars_path: str, window: int = 20) -> dict:
    """对台账里全部 buy 候选做前向复盘（幂等：同日覆盖写）。"""
    con = store.connect(write=False)
    try:
        sig = con.execute(
            "SELECT CAST(date AS VARCHAR), ts_code FROM signals WHERE strategy=? AND kind='buy_candidate' "
            "ORDER BY date, ts_code", [strategy]).fetchall()
    finally:
        con.close()
    by_date: dict[str, list[str]] = {}
    for d, c in sig:
        by_date.setdefault(d, []).append(c)
    rows_all: list[dict] = []
    summary: list[dict] = []
    for d, codes in sorted(by_date.items()):
        fwd = _forward(bars_path, codes, d, window)
        if not fwd:
            summary.append({"date": d, "n": len(codes), "note": "窗口不足（未到 T+%d）" % window})
            continue
        rows = []
        for c, r in fwd.items():
            rows.append({"ts_code": c, **r})
        store.log_eval(strategy, d, rows)
        d1 = [r["d1"] for r in rows if r.get("d1") is not None]
        dn = [r[f"d{window}"] if f"d{window}" in r else r.get("d20") for r in rows]
        dn = [x for x in dn if x is not None]
        summary.append({"date": d, "n": len(codes), "evaluated": len(rows),
                        "win_d1": (sum(1 for x in d1 if x > 0) / len(d1)) if d1 else None,
                        "avg_d1": (sum(d1) / len(d1)) if d1 else None,
                        "avg_dn": (sum(dn) / len(dn)) if dn else None,
                        "window": window})
        rows_all += rows
    light = _light(summary)
    return {"strategy": strategy, "window": window, "by_date": summary, "rows": rows_all,
            "light": light}


def _light(summary: list[dict]) -> dict:
    """灯色（照参考系统口径：样本不足=灰；胜率/均值定级，两块取更差者）。"""
    ev = [s for s in summary if s.get("avg_d1") is not None]
    if len(ev) < 3:
        return {"color": "grey", "reason": f"样本不足（{len(ev)} 个信号日 < 3）", "n_days": len(ev)}
    win = sum(1 for s in ev if (s.get("win_d1") or 0) >= 0.5) / len(ev)
    avg = sum(s["avg_d1"] for s in ev) / len(ev)
    if win < 0.40 and avg < -0.02:
        color = "red"
    elif win < 0.50 or avg < 0:
        color = "yellow"
    else:
        color = "green"
    return {"color": color, "n_days": len(ev), "win_rate_days": round(win, 4),
            "avg_d1": round(avg, 6)}
