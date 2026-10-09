# -*- coding: utf-8 -*-
r"""advice.py —— 退出/风控建议：**跑策略自己的 manage()**，不是另写一套止损。

关键手法（本系统与参考系统最大的口径差异，也是本系统敢称"实盘"的底气）：
  把**实盘台账**（成交/出入金）合成为引擎口径的 state 三件套
  （trades/positions/equity parquet）→ 交给 `strategy.managed.run_manage` →
  策略的 manage(ctx) 逐日回放，产出**今天的**卖出/暂停开仓决策与理由文本。
  ⇒ 实盘建议与回测口径**同源**：策略改一次止损参数，两边同时变，不存在两套逻辑。

state 三件套的口径（对齐 apps\\strategy\\managed.py::TrialState）：
  trades   : side, ts_code, time, date, price, qty（price = **原始成交价**）
  positions: ts_code, time, date, qty, entry_price, entry_date, close（逐日快照；close = 当日原始收盘）
  equity   : date, cash, equity（逐日；cash 含出入金与已实现盈亏，equity 含持仓市值）
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

from . import config, feeds, store


def _s(path: Path) -> str:
    return str(path)


def synth_state(strategy: str, strat, bars_path: str, end: str,
                state_dir: Path | None = None) -> dict:
    """由实盘台账合成 state 三件套（写 parquet），返回路径与统计。

    ⚠️ 权益曲线的长度取 `max(dd_peak_window, 台账天数)` 个交易日 —— 策略的组合风控
    （滚动 DD 清仓/缩仓）读的就是它，窗口短了会把 DD 算成 0（假阴性）。
    """
    end_d = feeds._iso(end)
    all_fills = store.fills(strategy)
    # ⚠️ **只看目标日及以前的成交**：T+1 才成交的单子（台账可能已记）在 T 日的数据里
    # 还估不了值 —— 计进去会让当日现金/权益失真、anchors 凭空多一个仓位。
    fills = [f for f in all_fills if f["date"] <= end_d]
    empty = not fills      # 空台账是**正常状态**（新账户/尚未成交）：给平坦权益 + 空持仓，不报错
    codes = sorted({f["ts_code"] for f in fills}) if fills else []
    win = int((strat.params or {}).get("dd_peak_window", 250) or 250)
    # 权益窗口：从 bars 覆盖的交易日里取 end 之前 win 个交易日（不足则全给）
    all_days = feeds.trading_days(bars_path, end=end_d)
    days = all_days[-max(win, 2):]
    px = feeds.close_matrix(bars_path, codes, days)

    # ---- trades（事实：全部成交） ----
    trades = pd.DataFrame([{
        "side": f["side"], "ts_code": f["ts_code"],
        "time": f"{f['date']} 15:00:00", "date": f["date"],
        "price": float(f["price"]), "qty": int(f["qty"]),
    } for f in fills], columns=["side", "ts_code", "time", "date", "price", "qty"])

    # ---- 逐日持仓快照 ----
    rows = []
    for d in days:
        held: dict[str, dict] = {}
        for f in fills:
            if f["date"] > d:
                break
            c = f["ts_code"]
            h = held.setdefault(c, {"qty": 0, "entry_price": 0.0, "entry_date": d})
            if f["side"] == "buy":
                h["qty"] += int(f["qty"])
                h["entry_price"] = float(f["price"])
                h["entry_date"] = f["date"]
            else:
                h["qty"] -= int(f["qty"])
        for c, h in held.items():
            if h["qty"] <= 0:
                continue
            close = px.get((c, d))
            if close is None:          # 停牌/未物化：沿用上一可得价（不静默造 0）
                for dd in reversed([x for x in days if x <= d]):
                    close = px.get((c, dd))
                    if close is not None:
                        break
            if close is None:
                continue
            rows.append({"ts_code": c, "time": f"{d} 15:00:00", "date": d, "qty": int(h["qty"]),
                         "entry_price": float(h["entry_price"]), "entry_date": h["entry_date"],
                         "close": float(close)})
    positions = pd.DataFrame(rows, columns=["ts_code", "time", "date", "qty", "entry_price",
                                            "entry_date", "close"])

    # ---- 权益曲线（现金 + 持仓市值） ----
    cash_events = store.cash_series(strategy)          # date(YYYY-MM-DD) → 收盘后现金
    acct = store.get_account(strategy)
    eq_rows = []
    for d in days:
        cash = None
        for cd in sorted([x for x in cash_events if x <= d], reverse=True):
            cash = cash_events[cd]
            break
        cash = float(acct["initial_capital"]) if cash is None else float(cash)
        mv = 0.0
        if len(positions):
            for r in positions.loc[positions["date"] == d].itertuples(index=False):
                mv += float(r.close) * int(r.qty)
        eq_rows.append({"date": d, "cash": cash, "equity": cash + mv})
    equity = pd.DataFrame(eq_rows, columns=["date", "cash", "equity"])

    dest = Path(state_dir or (config.STATE_DIR / strategy))
    dest.mkdir(parents=True, exist_ok=True)
    trades.to_parquet(dest / "trades.parquet", index=False)
    positions.to_parquet(dest / "positions.parquet", index=False)
    equity.to_parquet(dest / "equity.parquet", index=False)
    return {"state_dir": _s(dest), "empty_ledger": bool(empty), "days": len(days), "codes": len(codes),
            "fills": len(trades), "fills_total": len(all_fills),
            "fills_after_target": len(all_fills) - len(fills),
            "position_rows": len(positions),
            "equity_last": float(equity["equity"].iloc[-1]) if len(equity) else None}


def run_advice(strat, state_dir: str, bars_path: str, ind_path: str) -> "object":
    """跑策略自己的 manage()（逐日回放）→ ManageResult（含今天的卖出/暂停建议与理由）。"""
    if str(config.APPS) not in sys.path:
        sys.path.insert(0, str(config.APPS))
    from strategy.managed import run_manage
    return run_manage(strat, state_dir, bars_path=bars_path, ind_path=ind_path)


def today_suggestions(mgr, date: str) -> dict:
    """从 ManageResult 取**目标日**的建议：卖出（含理由）、暂停开仓、缩仓。"""
    d = feeds._iso(date)
    dec = mgr.decisions
    out: dict = {"sells": [], "blocks": [], "scales": [], "events": mgr.events}
    if dec is not None and len(dec):
        sel = dec.loc[dec["time"].astype(str).str.startswith(d)]
        for r in sel.itertuples(index=False):
            out["sells"].append({"ts_code": r.ts_code, "action": r.action,
                                 "qty": None if pd.isna(r.qty) else int(r.qty),
                                 "frac": None if pd.isna(getattr(r, "frac", None)) else float(r.frac),
                                 "reason": str(r.note or "")})
    for b in (mgr.blocks or []):
        if str(b.get("from", "")) <= d <= str(b.get("to", "9999")):
            out["blocks"].append({"from": b.get("from"), "to": b.get("to"),
                                  "codes": b.get("codes")})
    for s in (mgr.scales or []):
        if str(s.get("from", "")) <= d <= str(s.get("to", "9999")):
            out["scales"].append({"factor": s.get("factor"), "codes": s.get("codes")})
    return out


def planned_exits(mgr, positions: list, today: str) -> list:
    """每只**当前持仓**的策略出场计划（含**已过期**的）——报告第 2 节的核心判据。

    为什么必须有：manage() 的出场计划锚在**入场日**上。若计划出场日早于今天而台账还持着，
    说明「没按策略执行」或「卖了没回填」——只显示"持有"是**假绿**（参考系统 F0-25 同类坑）。
    """
    d_today = feeds._iso(today)
    dec = mgr.decisions
    out = []
    for p in positions:
        code = p["ts_code"]
        entry = str(p["entry_date"])[:10]
        planned = []
        if dec is not None and len(dec):
            sel = dec.loc[(dec["ts_code"] == code) & (dec["action"] == "sell")]
            for r in sel.itertuples(index=False):
                t = str(r.time)
                if t[:10] >= entry:
                    planned.append({"date": t, "reason": str(r.note or ""),
                                    "frac": None if pd.isna(getattr(r, "frac", None))
                                    else float(r.frac)})
        planned.sort(key=lambda x: x["date"])
        nxt = planned[0] if planned else None
        out.append({"ts_code": code, "entry_date": entry, "planned": planned[:6],
                    "next": nxt,
                    "overdue": bool(nxt and nxt["date"][:10] < d_today)})
    return out


def risk_snapshot(equity: "pd.DataFrame", window: int = 250) -> dict:
    """组合风控读数：滚动窗口峰值与当前回撤（与策略 manage 同一算法）。"""
    if equity is None or not len(equity):
        return {"peak": None, "dd": None, "window": window}
    vals = equity["equity"].astype(float).to_numpy()[-int(window):]
    peak = float(vals.max())
    last = float(vals[-1])
    dd = 0.0 if peak <= 0 else (peak - last) / peak
    return {"peak": round(peak, 2), "dd": round(dd, 6), "window": int(window),
            "equity_last": round(last, 2), "days": int(len(equity))}
