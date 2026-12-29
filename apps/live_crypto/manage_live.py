# -*- coding: utf-8 -*-
r"""manage_live.py —— live magic 路径执行 `strategy.manage(ctx)`（W55，2026-12-27）。

## 为什么要有它

回测的 `strategy.manage(ctx)`（`managed_crypto.run_manage_crypto`）按持仓逐事件产生
**减档 / 缩仓**决策（`ctx.reduce` → `close_frac` 行）。live 的 magic 路径
（`magic.targets_from_bars` → `strategy.runner.run_to_parquet`）**只调 signals**，
从不调 manage ⇒ 回测里的 `trim_at` / `trim_frac` 在 live 不存在（W54 对账：10 次 reduce 全漏）。

本模块把 manage 接到 live 的 4h 决策处：**同一份 strategy.manage(ctx)**、**同一份
ctx 契约**（`ctx.held` / `ctx.pos()` / `ctx.reduce()` / `ctx.st`），不复制策略逻辑。

## 持久化（`ctx.st["trimmed"]`）

策略用 `st["trimmed"]` 记「(symbol, entry_time) 已经减过档」，避免同一仓反复减。
回测里它是一个 run 内的普通 dict；live 必须**跨容器重启**仍然记得，否则重启后会
对同一仓位再减一次。所以：

* 文件：`<state>/manage_state.json`（state = 容器 `/state` 卷）
* 语义：`{"schema": 1, "strategy": "...", "trimmed": [{"symbol","entry_time",
  "scale","close_frac","note","at"}, ...]}`
* `scale = 1 − close_frac`：该仓后续的**目标权重缩放因子**（live 每根 bar 都会按目标
  权重再平衡，不像回测只在信号边沿出决策；不缩放的话下一轮会把减掉的 1/3 又买回来）
* 只在**真要执行**的轮次（`commit=True`，= exec=on 且非 dry-run）才写盘；
  dry-run 只算触发、不改状态（否则切回 exec=on 时该减的档会被「预演」吃掉）

## commit 顺序（W57，2026-12-28）：先 execute、后 commit

修前：`magic.run_round` 在 `ex.execute()` **之前**就 `commit=True` 把 trimmed 写死 ⇒
下单被拒 / 失败时 state 仍记 trimmed ⇒ 下一轮同一仓位段不再触发（永久漏掉这次减档）。

现在生产 magic 路径拆成三步：
1. `run_live_manage(..., commit=True, defer_commit=True)` —— 只算（含 `scaled`），不落盘；
2. `trims_after_exec(new_trims, trim_info, placed)` —— 按 `ex.execute()` 的 `placed`
   判定哪些算「成交」（同 symbol+side、非 dry 占位、`status == FILLED`）；
3. `commit_manage_trims(state_path, committed)` —— 只把成交的写盘（幂等、只加不删）。

被拒 / 失败 / 非 FILLED 的减档不写 state ⇒ 下一轮 `evaluate_manage` 看见同一仓位段
仍在 `trimmed` 之外 ⇒ 自动重试。非 defer 的 `commit=True` 只留给独立/影子调用。

## 与回测的一致性

* `entry_time`：回测 = 该仓位段的开局时刻（bar 时间）；live = 由台账 fills
  **按仓位段反推**（走到 0 或翻向才开始新段）——同一段持仓跨 bar 稳定，重启也不变。
* `mark_price`：回测 = 事件 bar 的 close；live = 本轮 bar 窗口最后一根 close。
* 触发条件 = 策略自己的 `manage(ctx)`；本模块不重写阈值、不加夹紧。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

MANAGE_STATE_FILE = "manage_state.json"
STATE_SCHEMA = 1

_HELD_COLS = ["symbol", "size", "direction", "entry_price", "entry_time",
              "mark_price", "unrealized", "leverage", "margin"]


class ManageStateError(RuntimeError):
    """manage_state.json 读不懂 / 写不进 —— fail-closed（不许静默当成空状态重减）。"""


_TRADE_COLS = ["decision_time", "symbol", "time", "date", "action", "side", "size",
               "price", "notional", "fee", "pnl", "note", "leg"]


class _LiveStateStub:
    """`CryptoManageCtx` 的 `state` 参数占位（live 没有回测的三件套 parquet）。

    W71 C1（2026-12-28）：`ctx.trades()` 不再恒空 —— 允许传入由台账 fills 构造的
    带 `leg` 的 trades 表（`trades_from_fills`）。策略（G1）用 `ctx.trades()` 的
    `action='open'` 行 + `leg` 判 ISOI 减档；没传时仍是空表（旧行为逐字不变）。
    """

    def __init__(self, trades: "pd.DataFrame | None" = None) -> None:
        if trades is not None and isinstance(trades, pd.DataFrame):
            tr = trades.copy()
            if "leg" not in tr.columns:
                tr["leg"] = None
            self.trades = tr
        else:
            self.trades = pd.DataFrame(columns=_TRADE_COLS)
        self.positions = pd.DataFrame(columns=[
            "symbol", "time", "date", "size", "direction", "entry_price",
            "entry_time", "leverage", "margin", "mark_price", "unrealized"])
        self.equity = pd.DataFrame(columns=["date", "cash", "equity",
                                            "margin_used", "unrealized"])


def entry_times_from_fills(fills: Iterable[dict]) -> dict[str, str]:
    """从台账 fills 反推**当前持仓段**的起点时刻 `{symbol: entry_time}`。

    规则（与回测 `positions.entry_time` 同义：一个仓位段 = 从 0→非0 开始，直到回到 0
    或反向翻仓）：同向加仓不改起点；减仓不归零不改起点；归零清空；翻向重新开始。
    """
    rows = [f for f in (fills or []) if str(f.get("symbol") or "").strip()]
    rows.sort(key=lambda f: (str(f.get("ts") or ""), int(f.get("trade_id") or 0)))
    pos: dict[str, float] = {}
    start: dict[str, str] = {}
    for f in rows:
        sym = str(f["symbol"])
        try:
            qty = abs(float(f.get("qty") or 0.0))
        except (TypeError, ValueError):
            continue
        if qty <= 0:
            continue
        side = str(f.get("side") or "").strip().upper()
        if side not in ("BUY", "SELL"):
            continue
        delta = qty if side == "BUY" else -qty
        old = float(pos.get(sym, 0.0))
        new = old + delta
        if abs(new) <= 1e-12:
            pos[sym] = 0.0
            start.pop(sym, None)
        else:
            if abs(old) <= 1e-12 or (old > 0) != (new > 0):
                start[sym] = str(f.get("ts") or "")
            pos[sym] = new
    return {s: t for s, t in start.items() if t}


def _scan_segments(fills: Iterable[dict]) -> tuple[dict[str, str], dict[str, str]]:
    """按仓位段扫 fills → `(entry_times, entry_legs)`：段起点时刻与该笔的 `leg`。

    段规则与 `entry_times_from_fills` **同一份**（0→非0 / 翻向 = 新段；归零清空）。
    """
    rows = [f for f in (fills or []) if str(f.get("symbol") or "").strip()]
    rows.sort(key=lambda f: (str(f.get("ts") or ""), int(f.get("trade_id") or 0)))
    pos: dict[str, float] = {}
    start: dict[str, str] = {}
    leg_at: dict[str, str | None] = {}
    for f in rows:
        sym = str(f["symbol"])
        try:
            qty = abs(float(f.get("qty") or 0.0))
        except (TypeError, ValueError):
            continue
        if qty <= 0:
            continue
        side = str(f.get("side") or "").strip().upper()
        if side not in ("BUY", "SELL"):
            continue
        delta = qty if side == "BUY" else -qty
        old = float(pos.get(sym, 0.0))
        new = old + delta
        if abs(new) <= 1e-12:
            pos[sym] = 0.0
            start.pop(sym, None)
            leg_at.pop(sym, None)
        else:
            if abs(old) <= 1e-12 or (old > 0) != (new > 0):
                start[sym] = str(f.get("ts") or "")
                lg = f.get("leg")
                leg_at[sym] = (str(lg) if lg not in (None, "") else None)
            pos[sym] = new
    return ({s: t for s, t in start.items() if t},
            {s: v for s, v in leg_at.items() if s in start})


def entry_legs_from_fills(fills: Iterable[dict]) -> dict[str, str | None]:
    """`{symbol: 当前仓位段的 leg}`（与 `entry_times_from_fills` 同段口径；缺 leg ⇒ None）。"""
    return _scan_segments(fills)[1]


def trades_from_fills(fills: Iterable[dict]) -> pd.DataFrame:
    """台账 fills → 与回测 `state/trades.parquet` 同构的 trades 视图（W71 C1/C2）。

    列与回测最小集一致：`symbol,time,date,action,side,size,price,notional,fee,note,leg`
    （另带 `decision_time`）。`action` 按仓位段推导（与回测 `open/close/reduce/increase` 同义）：
    `time` = 该笔 fill 的 `ts`（与 `entry_times_from_fills` 同一个字符串 ⇒ G1 的
    `idx[(sym, entry_time)]` 精确命中）。翻向（一单翻仓）按「先 close 旧段、再 open 新段」
    两条同刻行展开；正常由 C5 拆单时本来就是两笔 fills。
    """
    rows_in = [f for f in (fills or []) if str(f.get("symbol") or "").strip()]
    rows_in.sort(key=lambda f: (str(f.get("ts") or ""), int(f.get("trade_id") or 0)))
    pos: dict[str, float] = {}
    out: list[dict] = []

    def _row(f: dict, sym: str, ts: str, action: str, size: float,
             leg: str | None) -> dict:
        try:
            px = float(f.get("price") or 0.0)
        except (TypeError, ValueError):
            px = 0.0
        try:
            fee = float(f.get("fee") or 0.0)
        except (TypeError, ValueError):
            fee = 0.0
        return {
            "decision_time": ts, "symbol": sym, "time": ts, "date": ts[:10],
            "action": action, "side": str(f.get("side") or "").upper(),
            "size": float(size), "price": px, "notional": float(size) * px,
            "fee": fee, "pnl": None, "note": "", "leg": leg,
        }

    for f in rows_in:
        sym = str(f["symbol"])
        try:
            qty = abs(float(f.get("qty") or 0.0))
        except (TypeError, ValueError):
            continue
        if qty <= 0:
            continue
        side = str(f.get("side") or "").strip().upper()
        if side not in ("BUY", "SELL"):
            continue
        ts = str(f.get("ts") or "")
        lg = f.get("leg")
        leg = str(lg) if lg not in (None, "") else None
        delta = qty if side == "BUY" else -qty
        old = float(pos.get(sym, 0.0))
        new = old + delta
        if abs(old) <= 1e-12:
            out.append(_row(f, sym, ts, "open", qty, leg))
        elif (old > 0) == (new > 0):
            if abs(new) > abs(old) + 1e-12:
                out.append(_row(f, sym, ts, "increase", qty, leg))
            elif abs(new) <= 1e-12:
                out.append(_row(f, sym, ts, "close", qty, leg))
            else:
                out.append(_row(f, sym, ts, "reduce", qty, leg))
        else:
            # 翻向：一单同时平旧 + 开新（正常应被 C5 拆成两笔；这里兜底展开两条）
            out.append(_row(f, sym, ts, "close", abs(old), None))
            out.append(_row(f, sym, ts, "open", abs(new), leg))
        pos[sym] = new
    if not out:
        return pd.DataFrame(columns=_TRADE_COLS)
    return pd.DataFrame(out, columns=_TRADE_COLS)


def leg_for_entry(trades: "pd.DataFrame | None", symbol: str,
                  entry_time: str) -> str | None:
    """从 trades 视图查 `(symbol, entry_time)` 对应开仓行的 leg（取不到 ⇒ None）。"""
    if trades is None or len(trades) == 0:
        return None
    try:
        for _, r in trades.iterrows():
            if (str(r.get("symbol")) == str(symbol)
                    and str(r.get("time")) == str(entry_time)
                    and str(r.get("action")) == "open"):
                lg = r.get("leg")
                if lg is None:
                    return None
                try:
                    if lg != lg:                      # NaN
                        return None
                except Exception:                     # noqa: BLE001
                    pass
                s = str(lg)
                return s if s and s.lower() != "nan" else None
    except Exception:                                 # noqa: BLE001
        return None
    return None


def build_held_frame(positions: Iterable[dict], marks: dict | None = None,
                     entry_times: dict | None = None) -> tuple[pd.DataFrame, list[str]]:
    """交易所持仓 → `CryptoManageCtx` 需要的 `held` 表；缺 entry_time 的标的**不判**（留痕）。"""
    mk = marks or {}
    ets = entry_times or {}
    rows: list[dict] = []
    unknown: list[str] = []
    for p in positions or []:
        if not isinstance(p, dict):
            continue
        sym = str(p.get("symbol") or "")
        if not sym:
            continue
        raw_amt = p.get("positionAmt", p.get("amt", 0.0))
        try:
            amt = float(raw_amt or 0.0)
        except (TypeError, ValueError):
            continue
        if abs(amt) <= 0:
            continue
        et = ets.get(sym)
        if not et:
            unknown.append(sym)
            continue
        try:
            entry = float(p.get("entryPrice", p.get("entry_price", 0.0)) or 0.0)
        except (TypeError, ValueError):
            entry = 0.0
        mark = mk.get(sym)
        if mark is None:
            mark = p.get("markPrice", p.get("mark_price"))
        try:
            mark = float(mark) if mark is not None else 0.0
        except (TypeError, ValueError):
            mark = 0.0
        try:
            lev = float(p.get("leverage") or 0.0)
        except (TypeError, ValueError):
            lev = 0.0
        margin = p.get("positionInitialMargin", p.get("margin"))
        try:
            margin = float(margin or 0.0)
        except (TypeError, ValueError):
            margin = 0.0
        unreal = amt * (mark - entry) if (mark > 0 and entry > 0) else 0.0
        rows.append({
            "symbol": sym,
            "size": abs(amt),
            "direction": "long" if amt > 0 else "short",
            "entry_price": entry,
            "entry_time": str(et),
            "mark_price": mark,
            "unrealized": unreal,
            "leverage": lev,
            "margin": margin,
        })
    df = pd.DataFrame(rows, columns=_HELD_COLS)
    return df, sorted(set(unknown))


def load_state(path: str | os.PathLike, *, strategy: str | None = None) -> dict:
    """读 `<state>/manage_state.json` → `{"strategy", "trimmed": {(sym, entry): rec}}`。

    文件不存在 ⇒ 新状态（空）。文件存在但读不懂 / schema 不对 ⇒ **抛**（fail-closed：
    读不懂当空状态就会重复减档，正是这张文件要防的事）。
    """
    p = Path(path)
    if not p.exists():
        return {"strategy": strategy, "trimmed": {}}
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        raise ManageStateError(f"{p} 读不懂：{type(e).__name__}: {e}") from e
    if not isinstance(doc, dict) or int(doc.get("schema") or 0) != STATE_SCHEMA:
        raise ManageStateError(f"{p} schema 不对（要 {STATE_SCHEMA}，得到 {doc.get('schema')!r}）")
    trimmed: dict[tuple[str, str], dict] = {}
    for rec in doc.get("trimmed") or []:
        if not isinstance(rec, dict):
            raise ManageStateError(f"{p} trimmed 项不是对象：{rec!r}")
        sym = str(rec.get("symbol") or "")
        et = str(rec.get("entry_time") or "")
        if not sym or not et:
            raise ManageStateError(f"{p} trimmed 项缺 symbol/entry_time：{rec!r}")
        try:
            scale = float(rec.get("scale", 1.0))
        except (TypeError, ValueError) as e:
            raise ManageStateError(f"{p} trimmed.scale 非法：{rec!r}") from e
        trimmed[(sym, et)] = {
            "symbol": sym, "entry_time": et, "scale": scale,
            "close_frac": rec.get("close_frac"), "note": rec.get("note"),
            "at": rec.get("at"),
            # W71 C8：可选 leg（旧文件无该键 ⇒ None 仍可读，语义不变）
            "leg": (str(rec.get("leg")) if rec.get("leg") not in (None, "") else None),
        }
    return {"strategy": doc.get("strategy") or strategy, "trimmed": trimmed}


def save_state(path: str | os.PathLike, state: dict, *, strategy: str | None = None) -> None:
    """原子写 `manage_state.json`（写失败抛 `ManageStateError`，由调用方 fail-closed）。"""
    p = Path(path)
    items = list((state.get("trimmed") or {}).items())
    items.sort(key=lambda kv: (str(kv[0][0]), str(kv[0][1])))
    doc = {
        "schema": STATE_SCHEMA,
        "strategy": str(strategy or state.get("strategy") or ""),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
        "trimmed": [
            {"symbol": str(k[0]), "entry_time": str(k[1]),
             "scale": float(v.get("scale", 1.0)), "close_frac": v.get("close_frac"),
             "note": v.get("note"), "at": v.get("at"),
             **({"leg": str(v["leg"])} if v.get("leg") not in (None, "") else {})}
            for k, v in items
        ],
    }
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except OSError as e:
        raise ManageStateError(f"写 {p} 失败：{type(e).__name__}: {e}") from e


def evaluate_manage(strategy, *, positions, marks, entry_times, today: str,
                    state: dict, trades: "pd.DataFrame | None" = None) -> dict:
    """纯内存执行一次 `strategy.manage(ctx)`；`state["trimmed"]` 就地更新（新键）。

    `trades`：带 `leg` 的 trades 视图（`trades_from_fills`）；`None` = 旧行为（空表）。
    返回 `{"decisions", "new_trims", "entry_time_unknown", "held_n"}`。
    不写盘；`run_live_manage` / 影子回放共用这一份实现。
    """
    from strategy.managed_crypto import CryptoManageCtx       # noqa: PLC0415

    if strategy is None or getattr(strategy, "manage", None) is None:
        raise ValueError("策略没有 manage(ctx)，不能调用 evaluate_manage")
    trimmed = state.setdefault("trimmed", {})
    before = set(trimmed)
    st_ctx: dict[str, Any] = {"trimmed": set(before)}
    held, unknown = build_held_frame(positions, marks, entry_times)
    ctx = CryptoManageCtx(_LiveStateStub(trades), str(today), held, st_ctx,
                          bars_path=None, fields=[])
    strategy.manage(ctx)
    decisions = [dict(d) for d in (getattr(ctx, "_decisions", None) or [])]
    after = set(st_ctx.get("trimmed") or set())
    new_keys = sorted(after - before)
    new_trims: list[dict] = []
    for key in new_keys:
        sym, et = str(key[0]), str(key[1])
        ds = [d for d in decisions if str(d.get("ts_code")) == sym]
        frac = 0.0
        note = ""
        for d in ds:
            try:
                frac += float(d.get("close_frac") or 0.0)
            except (TypeError, ValueError):
                pass
        if ds:
            note = str(ds[0].get("note") or "")
        scale = (1.0 - frac) if (0.0 < frac <= 1.0) else 1.0
        leg = leg_for_entry(trades, sym, et)
        rec = {"symbol": sym, "entry_time": et, "scale": scale,
               "close_frac": frac, "note": note, "at": str(today), "leg": leg}
        trimmed[(sym, et)] = rec
        new_trims.append(dict(rec))
    return {"decisions": decisions, "new_trims": new_trims,
            "entry_time_unknown": unknown, "held_n": int(len(held))}


def _position_dirs(positions) -> dict[str, int]:
    """`{symbol: +1/-1}`（当前持仓方向；0/缺 = 无仓位）。W83 F3 缩放方向判据用。"""
    out: dict[str, int] = {}
    for p in positions or []:
        if not isinstance(p, dict):
            continue
        sym = str(p.get("symbol") or "")
        if not sym:
            continue
        try:
            amt = float(p.get("positionAmt", p.get("amt", 0.0)) or 0.0)
        except (TypeError, ValueError):
            continue
        if amt > 0:
            out[sym] = 1
        elif amt < 0:
            out[sym] = -1
    return out


def scaled_targets(targets: dict[str, float], *, held_entries: dict[str, str],
                   state: dict,
                   pos_dirs: dict[str, int] | None = None) -> tuple[dict[str, float], dict[str, float]]:
    """把**已减档仍有持仓**的标的的目标权重乘以 `scale`（后续轮次不再买回那 1/3）。

    W83 F3：`pos_dirs` 给出当前持仓方向时，**只对同方向的续持目标**缩放 ——
    目标为 0（平仓）或与当前持仓反号（翻向）⇒ 新方向/平仓不是同一仓位段的续持，
    不缩放（回测里翻向后的新方向是 full weight）。`pos_dirs=None` 保留旧行为（兼容旧调用）。
    """
    out = dict(targets or {})
    applied: dict[str, float] = {}
    trimmed = state.get("trimmed") or {}
    for sym, et in (held_entries or {}).items():
        rec = trimmed.get((str(sym), str(et)))
        if not rec:
            continue
        try:
            sf = float(rec.get("scale", 1.0))
        except (TypeError, ValueError):
            continue
        if sf <= 0 or sf == 1.0:
            continue
        if pos_dirs is not None:
            pd_ = int(pos_dirs.get(str(sym), 0) or 0)
            try:
                tv = float(out.get(sym) or 0.0)
            except (TypeError, ValueError):
                tv = 0.0
            if pd_ == 0 or tv == 0.0 or (tv > 0) != (pd_ > 0):
                continue
        if sym in out:
            out[sym] = float(out[sym]) * sf
        applied[sym] = sf
    return out, applied


def merge_trim_plans(plans: list[dict], new_trims: list[dict], positions,
                     prices: dict) -> tuple[list[dict], list[dict]]:
    """把 manage 的减档决策落成 **reduce-only** 单，并并入 `plan_orders` 的计划。

    规则（保守）：
      * 同一标的本轮 plan_orders 已有**同向且名义 ≥ 减档量**的订单 ⇒ 已有单已覆盖，
        沿用（不重复加单）；
      * 否则：移除该标的已有的 order 计划（若是「加仓」方向则绝不与减档同轮发），
        换成精确减档量 `notional = |positionAmt| × price × close_frac`、
        `reduce_only=True`、`exposure_delta=-notional` 的单；
      * 缺持仓 / 缺价格 / frac 非法 ⇒ 跳过并在返回的 info 里写明（不静默）。
    """
    pos_amt = {}
    pos_lev: dict[str, float] = {}
    for p in positions or []:
        if isinstance(p, dict) and p.get("symbol"):
            try:
                pos_amt[str(p["symbol"])] = float(p.get("positionAmt") or 0.0)
            except (TypeError, ValueError):
                pass
            try:
                lv = float(p.get("leverage") or 0.0)
                if lv > 0:
                    pos_lev[str(p["symbol"])] = lv
            except (TypeError, ValueError):
                pass
    # W71 C8：同币多腿 trim 冲突 ⇒ fail-closed（该标的本轮不产任何单、不提交 state）
    by_sym: dict[str, list[dict]] = {}
    for tr in new_trims or []:
        if isinstance(tr, dict):
            sym = str(tr.get("symbol") or "")
            if sym:
                by_sym.setdefault(sym, []).append(tr)
    trim_by_sym: dict[str, dict] = {}
    conflict_syms: dict[str, list[str]] = {}
    for sym, trs in by_sym.items():
        legs = sorted({str(t.get("leg")) for t in trs if t.get("leg") not in (None, "")})
        if len(legs) > 1:
            conflict_syms[sym] = legs
        else:
            trim_by_sym[sym] = trs[0]
    blocked_syms = set(trim_by_sym) | set(conflict_syms)
    # W83 F10：先把被接管标的的原计划按 symbol 收好（按原顺序），下面好按情况原样保留
    #   —— 旧实现「先全删、covered 只回填一张」会把同标的的 flip:open 吃掉。
    held_plans: dict[str, list[dict]] = {}
    out: list[dict] = []
    for p in plans or []:
        if (p.get("action") == "order" and str(p.get("symbol")) in blocked_syms):
            _sym = str(p.get("symbol"))
            if _sym in trim_by_sym:
                held_plans.setdefault(_sym, []).append(p)
            continue  # 该标的的旧计划由下面的 trim 计划/覆盖/反手判断接管
        out.append(p)
    info: list[dict] = []
    for sym, legs in conflict_syms.items():
        info.append({"symbol": sym, "status": "leg_conflict",
                     "why": f"同币多腿 trim 冲突（legs={legs}）⇒ fail-closed 不下单、不提交",
                     "legs": legs})
    for sym, tr in trim_by_sym.items():
        amt = float(pos_amt.get(sym) or 0.0)
        try:
            frac = float(tr.get("close_frac") or 0.0)
        except (TypeError, ValueError):
            frac = 0.0
        if abs(amt) <= 0 or not (0.0 < frac <= 1.0):
            info.append({"symbol": sym, "status": "skipped", "why": "无持仓或 close_frac 非法",
                         "close_frac": frac})
            continue
        try:
            px = float((prices or {}).get(sym) or 0.0)
        except (TypeError, ValueError):
            px = 0.0
        if px <= 0:
            info.append({"symbol": sym, "status": "skipped", "why": "无价格",
                         "close_frac": frac})
            continue
        side = "SELL" if amt > 0 else "BUY"
        notional = abs(amt) * px * frac
        sym_plans = list(held_plans.get(sym) or [])
        # 🔴 W83 F10（老板 2026-12-29 拍板）：同标的本轮计划里有**反向 flip:open**（先平旧 + 开新，
        #    flip:open 与 trim 同侧但 reduce_only=False / 带 flip_open 标记）⇒ **优先执行反手、不吞单**：
        #    反手已把旧仓全平，减档无对象；保留原计划（flip:close + flip:open）一张不动，不产 trim 单。
        #    trims_after_exec 见 status=covered_by_flip ⇒ 不算已提交（下轮新段重算）。
        flip_open = None
        for p in sym_plans:
            try:
                _exp = float(p.get("exposure_delta") or 0.0)
            except (TypeError, ValueError):
                _exp = 0.0
            if (p.get("flip_open") is True
                    or ((not bool(p.get("reduce_only")))
                        and _exp > 0
                        and str(p.get("side") or "").upper() == side)):
                flip_open = p
                break
        if flip_open is not None:
            out.extend(sym_plans)          # 原顺序原样保留（先平后开由 plan_orders 保证）
            info.append({"symbol": sym, "status": "covered_by_flip",
                         "why": "同标的本轮有反向 flip:open ⇒ 优先执行反手（全平旧仓+开新），"
                                "不减档、不吞 flip:open",
                         "side": side, "close_frac": frac, "leg": tr.get("leg"),
                         "flip_open_side": str(flip_open.get("side") or "")})
            continue
        # 已被同向且≥减档量的 plan_orders 单覆盖？（这必须在删除原计划前判断）
        covered = None
        for p in sym_plans:
            if (str(p.get("side")) == side
                    and float(p.get("notional") or 0.0) >= notional - 1e-9):
                covered = p
                break
        if covered is not None:
            # 覆盖单 + 原同标的其它「同向 reduce_only」计划按原顺序一并保留（反向加仓仍不发）
            kept = [p for p in sym_plans
                    if p is covered or (bool(p.get("reduce_only"))
                                        and str(p.get("side") or "").upper() == side)]
            out.extend(kept)
            info.append({"symbol": sym, "status": "covered_by_plan",
                         "side": side, "notional": round(notional, 8),
                         "plan_notional": round(float(covered.get("notional") or 0.0), 8),
                         "close_frac": frac, "leg": tr.get("leg")})
            continue
        trim_plan = {
            "symbol": sym, "action": "order", "side": side,
            "notional": notional, "reduce_only": True,
            "exposure_delta": -notional,
            "cur_notional": amt * px,
            "tgt_notional": amt * px * (1.0 - frac),
            "price": px, "note": "manage:trim",
            "leg": tr.get("leg"),
        }
        if sym in pos_lev:
            trim_plan["leverage"] = float(pos_lev[sym])
        out.append(trim_plan)
        info.append({"symbol": sym, "status": "placed", "side": side,
                     "notional": round(notional, 8), "close_frac": frac,
                     "leg": tr.get("leg")})
    return out, info


def trims_after_exec(new_trims: list[dict], trim_info: list[dict] | None,
                     placed: list[dict] | None) -> tuple[list[dict], list[dict]]:
    """按 `ex.execute()` 的结果判定哪些减档算「已成交」（W57）。

    判据（三条全过才提交）：
      1. `merge_trim_plans` 的 info 里该标的被安排成单（状态 ∈ placed / covered_by_plan）；
      2. `placed` 里有同 symbol + 同 side 的记录（被拒 / 失败的不在 placed 里）；
      3. 该记录 `status` 归一化 == FILLED，且不是 dry_run 占位（dry 不发真单）。

    返回 `(committed, uncommitted)`；uncommitted 带 `why` 供轮明细留痕。

    W83 F9（2026-12-29）：`PARTIALLY_FILLED` **不提交**（显式 why=`status_PARTIALLY_FILLED`）——
    沿用 W57 语义「只有 FILLED 才写 trimmed，非 FILLED 下轮重试」；执行层已按 `executedQty`
    推进了轮内持仓/槽位（`executor.execute`），剩余仓位下轮由 `plan_orders` 按真实持仓重算。
    `covered_by_flip`（W83 F10：优先反手不吞 flip:open）同样不提交（旧段已平、新段无 trim）。
    """
    info_by_sym: dict[str, dict] = {}
    for it in (trim_info or []):
        if isinstance(it, dict) and it.get("symbol"):
            info_by_sym[str(it["symbol"])] = it
    pl = [p for p in (placed or []) if isinstance(p, dict)]
    committed: list[dict] = []
    uncommitted: list[dict] = []
    for tr in (new_trims or []):
        if not isinstance(tr, dict):
            continue
        sym = str(tr.get("symbol") or "")
        base = {"symbol": sym, "entry_time": tr.get("entry_time")}
        it = info_by_sym.get(sym)
        if it is None:
            uncommitted.append({**base, "why": "no_plan_info"})
            continue
        pst = str(it.get("status") or "")
        if pst not in ("placed", "covered_by_plan"):
            uncommitted.append({**base, "why": f"plan_{pst or 'unknown'}"})
            continue
        want_side = str(it.get("side") or "").upper()
        cands = [p for p in pl if str(p.get("symbol") or "") == sym
                 and (not want_side or str(p.get("side") or "").upper() == want_side)]
        hit = None
        why = "not_placed"          # 不在 placed ⇒ 被拒 / 失败（两者都没进 placed）
        for p in cands:
            if p.get("dry_run"):
                why = "dry_run_placeholder"
                continue
            stt = str(p.get("status") or "").upper()
            if stt == "FILLED":
                hit = p
                break
            if stt == "PARTIALLY_FILLED":
                # W83 F9：部分成交 ⇒ 不提交 trimmed（W57：非 FILLED 下轮重试）；
                #   本轮 `placed` 带 executed_qty/remaining_qty（见 executor.execute）。
                why = "status_PARTIALLY_FILLED"
                continue
            why = f"status_{stt or 'UNKNOWN'}"
        if hit is None:
            uncommitted.append({**base, "why": why})
            continue
        rec = dict(tr)
        rec["fill"] = {"status": "FILLED", "side": hit.get("side"),
                       "qty": hit.get("qty"), "cid": hit.get("cid"),
                       "exch_order_id": hit.get("exch_order_id"),
                       "price": hit.get("price")}
        committed.append(rec)
    return committed, uncommitted


def commit_manage_trims(state_path: str | os.PathLike, trims: list[dict],
                        *, strategy_name: str | None = None) -> dict:
    """execute 成功之后才落盘（W57）：只把已确认 FILLED 的减档写进 manage_state.json。

    - `trims` 为空 ⇒ 不读不写（`saved=False`，state 文件一个字节都不动）；
    - 读盘上当前状态（读坏 ⇒ `ManageStateError`，fail-closed）；
    - **只加不删**：已有 trimmed（别的仓位段）原样保留；同键重复提交幂等（不重复计数）。

    返回 `{"saved", "added", "trimmed_n", "state_file"}`。
    """
    path = Path(state_path)
    recs = [r for r in (trims or []) if isinstance(r, dict)]
    if not recs:
        return {"saved": False, "added": 0, "trimmed_n": None, "state_file": str(path)}
    state = load_state(path, strategy=strategy_name)
    added = 0
    for rec in recs:
        sym = str(rec.get("symbol") or "")
        et = str(rec.get("entry_time") or "")
        if not sym or not et:
            raise ManageStateError(f"待提交的 trimmed 缺 symbol/entry_time：{rec!r}")
        try:
            scale = float(rec.get("scale", 1.0))
        except (TypeError, ValueError) as e:
            raise ManageStateError(f"待提交的 trimmed.scale 非法：{rec!r}") from e
        key = (sym, et)
        if key in state["trimmed"]:
            continue
        state["trimmed"][key] = {
            "symbol": sym, "entry_time": et, "scale": scale,
            "close_frac": rec.get("close_frac"), "note": rec.get("note"),
            "at": rec.get("at"),
            "leg": (str(rec.get("leg")) if rec.get("leg") not in (None, "") else None),
        }
        added += 1
    saved = False
    if added:
        state["strategy"] = strategy_name or state.get("strategy")
        save_state(path, state, strategy=strategy_name)
        saved = True
    return {"saved": saved, "added": added, "trimmed_n": len(state["trimmed"]),
            "state_file": str(path)}


def clear_manage_trims(state_path: str | os.PathLike, cleared: list[dict],
                       *, strategy_name: str | None = None) -> dict:
    """W83 F3：把「已结束仓位段」的 trimmed 记录从 `manage_state.json` 清掉（平仓/翻向/换段）。

    与 `commit_manage_trims`（只加不删）互补：那边管新减档落盘，这里管旧段清零。
    只删显式给出的 `(symbol, entry_time)` 键（幂等：盘上没有该键 ⇒ 无操作不写盘）。
    返回 `{"saved", "removed", "trimmed_n", "state_file"}`。
    """
    path = Path(state_path)
    keys: list[tuple[str, str]] = []
    for r in (cleared or []):
        if isinstance(r, dict) and r.get("symbol") and r.get("entry_time"):
            keys.append((str(r["symbol"]), str(r["entry_time"])))
    if not keys or not path.exists():
        return {"saved": False, "removed": 0, "trimmed_n": None, "state_file": str(path)}
    state = load_state(path, strategy=strategy_name)
    removed = 0
    for k in keys:
        if k in state["trimmed"]:
            del state["trimmed"][k]
            removed += 1
    saved = False
    if removed:
        state["strategy"] = strategy_name or state.get("strategy")
        save_state(path, state, strategy=strategy_name)
        saved = True
    return {"saved": saved, "removed": removed,
            "trimmed_n": len(state["trimmed"]), "state_file": str(path)}


def run_live_manage(*, strategy, positions, marks, entry_times,
                    state_path: str | os.PathLike, today: str,
                    commit: bool, strategy_name: str | None = None,
                    defer_commit: bool = False,
                    trades: "pd.DataFrame | None" = None,
                    targets: dict | None = None) -> dict:
    """live 一轮：读状态 → 调 manage → （commit 且非 defer 时）原子落盘 → 返回摘要。

    `defer_commit=True`（W57 生产 magic 路径）：**不在这里落盘**，只把待提交的减档算出来
    （`state_pending`）；调用方在 `ex.execute()` 之后用 `trims_after_exec` +
    `commit_manage_trims` 收口 —— 被拒 / 失败的减档不写 state，下一轮自动重试。
    `trades`：带 leg 的 trades 视图（W71 C1）；缺省 None = 旧空表行为。
    `targets`（W83 F3）：本轮目标权重（{symbol: w}）。给了 ⇒ `scaled` **只对同方向续持**
    生效（平仓 w=0 / 翻向 sign(w)≠sign(当前持仓) ⇒ 不缩放新方向，回测里翻向后是 full weight）。
    `cleared`（W83 F3）：本轮从 state 里清掉的**已结束段** trimmed 记录（平仓/翻向/换段）。
    """
    path = Path(state_path)
    state = load_state(path, strategy=strategy_name)
    held_entries = {str(k): str(v) for k, v in (entry_times or {}).items()
                    if v not in (None, "")}
    trimmed = state.setdefault("trimmed", {})
    # W83 F3：平仓 / 翻向 / 换段后旧段的 trimmed 记录立即作废（不再参与 scaled，也不留在 state）
    active = {(sym, et) for sym, et in held_entries.items()}
    cleared: list[dict] = []
    for key in list(trimmed.keys()):
        if key not in active:
            rec = trimmed.pop(key)
            cleared.append({"symbol": str(key[0]), "entry_time": str(key[1]),
                            "scale": (rec.get("scale") if isinstance(rec, dict) else None)})
    res = evaluate_manage(strategy, positions=positions, marks=marks,
                          entry_times=held_entries, today=today, state=state,
                          trades=trades)
    saved = False
    pending = 0
    if commit and (res["new_trims"] or cleared):
        if defer_commit:
            pending = len(res["new_trims"])
        else:
            state["strategy"] = strategy_name or state.get("strategy")
            save_state(path, state, strategy=strategy_name)
            saved = True
    # 当前持仓里已被减档（或本轮刚减）的 → 目标权重缩放因子
    # W83 F3：只对「同一方向、同一仓位段」的持续持仓缩放；平仓/翻向的新目标不乘 scale。
    pos_dir = _position_dirs(positions)
    scaled: dict[str, float] = {}
    for sym, et in held_entries.items():
        rec = state["trimmed"].get((sym, et))
        if not rec:
            continue
        try:
            sf = float(rec.get("scale", 1.0))
        except (TypeError, ValueError):
            continue
        if sf <= 0 or sf == 1.0:
            continue
        if targets is not None:
            if str(sym) not in targets:
                continue
            try:
                tv = float(targets.get(sym) or 0.0)
            except (TypeError, ValueError):
                tv = 0.0
            pd_ = pos_dir.get(str(sym), 0)
            if pd_ == 0 or tv == 0.0 or (tv > 0) != (pd_ > 0):
                continue                      # 平仓 / 翻向 ⇒ 不是同一仓位段的续持
        scaled[str(sym)] = sf
    n_total = len(state.get("trimmed") or {})
    base_n = max(n_total - len(res["new_trims"]), 0)       # 盘上已落盘的条数（不含本轮待提交）
    out = {
        "ok": True,
        "held_n": res["held_n"],
        "entry_time_unknown": res["entry_time_unknown"],
        "decisions": res["decisions"],
        "new_trims": res["new_trims"],
        "state_saved": saved,
        "state_pending": pending,
        "state_file": str(path),
        "trimmed_n": (n_total if saved else base_n),
        "scaled": scaled,
        "cleared": cleared,
        "cleared_n": len(cleared),
    }
    return out
