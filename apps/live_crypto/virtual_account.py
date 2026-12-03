# -*- coding: utf-8 -*-
r"""virtual_account.py —— 监测实例的**虚拟账户**（`mode=virtual`，2026-12-03 老板令）。

## 这个模块干什么

`monitor.py` 原来只有一种形态：**只算目标权重、不持仓、不记账**（= `mode=signal`）。
老板 2026-12-03 要「一个策略一个卡片，两种运行方式」——第二种是**虚拟账户**：

> 「一种是和实盘部署的类似，只是不接入模拟账户，自己虚拟账户运行。」

于是本模块按策略每一轮的 `targets` **模拟成交**，维护虚拟持仓 / 现金 / 权益，
产出一条**可与回测对照**的权益曲线。

## 🔴 成交口径（与回测对齐；改这里等于改判据，必须先问老板）

| 项 | 口径 | 为什么 |
|:--|:--|:--|
| 成交价 | **下一根 bar 的开盘价**（`fill_mode=next_open`） | 与项目回测同一口径；决策只看已收盘 bar，不许用当根 close 假装成交 |
| 成本 | **手续费 10bp / 边**（买、卖各按名义额收） | 与项目回测同一成本口径；回测没有滑点，这里也不加 |
| 计价 | 持仓按缓存里**最后一根已收盘 bar 的 close** 标记 | 与回测的逐 bar 收盘计价一致 |
| 数量 | **小数**（不按交易所 `stepSize` 量化） | 回测就是小数；量化差异由实盘容器负责，虚拟账户只做策略层面的可比 |
| 杠杆 | **不放大名义**：目标名义 = 权重 × 权益 | 杠杆在项目口径里只管保证金（见 `.agents\docs\交易口径统一.md`） |

⚠️ **下一根 bar 的开盘价只有等那根 bar 收盘才拿得到**（交易所 K 线只返回已收盘 bar）。
所以账本里的成交**时点**标为该 bar 的 `open_ms`，而**记账时刻**是那根 bar 收盘后的第一轮 ——
这不是"用 future 数据作弊"，是不拿 close 冒充 open 的代价。

拿不到下一根 open（最后一根未收盘 / 该标的停摆）⇒ **挂起**（`pending`），
超过 `MAX_WAIT_BARS` 根仍未成交 ⇒ 作废并记 `expired_no_next_bar`，**绝不用 close 顶上**。

## 落盘（全部在隔离根内，删了不影响任何生产数据）

| 文件 | 内容 |
|:--|:--|
| `<root>/virtual/account.json` | 当前状态：现金 / 持仓 / 累计费用 / 待成交意图 / 已实现盈亏 / 口径自述 |
| `<root>/virtual/equity.jsonl` | 权益曲线：**每根新 bar 一行**（bar / 权益 / 现金 / 敞口 / 回撤） |
| `<root>/virtual/fills.jsonl` | 每笔模拟成交一行（决策 bar、成交 bar、价、量、名义、费用、方向、原因） |
| `<root>/virtual/readout.json` | 供前端/API 直接读的快照（不含全量曲线，含指标与持仓） |

🔴 **绝不碰生产台账**：`<root>` 是 `_state\console_monitor\<market>\<slug>`，
与 `apps\live\data\live.duckdb`、容器 `/state` 零共享。本模块**没有任何**指向生产路径的常量。

## 用法（给 Host 半 / 前端的只读接口）

```powershell
# 读虚拟账户读数（envelope schema=1，ok=true；没开过虚拟账户则 exists=false）
python -m live_crypto.virtual_account --root E:\A-data\_state\console_monitor\crypto\<slug> --json

# 清空虚拟账本（只删 <root>/virtual，必须 --yes）
python -m live_crypto.virtual_account --root ... --reset --yes
```
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

# 🔴 铁律 14：GBK 控制台打印中文/箭头会 UnicodeEncodeError 崩（历史上踩过多次）。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

SCHEMA = 1
MODE = "virtual"

#: 成交价口径（**判据**：这三条与回测对齐，改之前先问老板）
FILL_MODE = "next_open"
#: 手续费 bp / 边（与项目回测口径一致）
FEE_BPS = 10.0
#: 计价口径
MARK_MODE = "last_closed_close"
#: 默认初始现金（USDT）；页面可改，改了只影响**新建**账本
DEFAULT_CASH = 10_000.0
#: 待成交意图最多等多少根 bar（等不到下一根 open 就作废，不许拿 close 顶）
MAX_WAIT_BARS = 20
#: 判定「已到位 / 无需下单」的容差（相对权益）
AT_TARGET_TOL = 1e-9
#: 小于这个名义额的成交不记（尘埃单）
MIN_FILL_NOTIONAL = 1e-9
#: 权益曲线快照最多保留多少点（readout 下采样用；`equity.jsonl` 本身不截断）
READOUT_CURVE_LIMIT = 600


# ────────────────────────────── 路径 / 口径 ──────────────────────────────

def paths(root: Path | str) -> dict[str, Path]:
    """隔离根下的虚拟账本文件（唯一来源；Host 半只读这几个名字）。"""
    base = Path(root) / "virtual"
    return {
        "dir": base,
        "account": base / "account.json",
        "equity": base / "equity.jsonl",
        "fills": base / "fills.jsonl",
        "readout": base / "readout.json",
    }


def basis_text() -> str:
    """口径自述（前端/API 直接展示；与上表逐条对应）。"""
    return (
        "成交价=下一根 bar 的开盘价（fill_mode=next_open，与回测同口径）；"
        f"成本=手续费 {FEE_BPS:g}bp/边（回测实际是 taker 5bp + 滑点 5bp、成交价=open×(1±0.05%)，"
        "合计也是每边 10bp；这里用 10bp 手续费等效，不另加滑点）；"
        "计价=持仓按最后一根已收盘 bar 的 close 标记；"
        "数量=小数不量化（回测按交易所 stepSize 量化 ⇒ 已知偏差，5 年累计实测 −0.35%）；"
        "杠杆不放大名义（目标名义=权重×权益）。"
        "下一根 open 要等该 bar 收盘才可得 ⇒ 成交时点记为那根 bar 的 open，记账时刻是它收盘后的第一轮。"
        "拿不到下一根 open 就挂起，超过上限作废，绝不用 close 冒充 open。"
    )


def spec_block(*, initial_cash: float = DEFAULT_CASH) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "mode": MODE,
        "fill_mode": FILL_MODE,
        "fee_bps": FEE_BPS,
        "mark": MARK_MODE,
        "qty": "fractional",
        "leverage_in_notional": False,
        "initial_cash": float(initial_cash),
        "max_wait_bars": MAX_WAIT_BARS,
        "basis": basis_text(),
    }


# ────────────────────────────── 小工具 ──────────────────────────────

def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def iso_of_ms(ms: int | float | None) -> str | None:
    if ms is None:
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return None


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return default


def _write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=1, default=str)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _append_jsonl(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False, default=str) + "\n")


def _read_jsonl(path: Path, *, limit: int | None = None) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    out.append(obj)
    except OSError:
        return []
    if limit is not None and len(out) > limit:
        out = out[-limit:]
    return out


def interval_ms(label: Any) -> int:
    """`5m` / `240min` / `4h` / `1d` → bar 宽度毫秒；认不出给 0（调用方自行降级）。"""
    iv = str(label or "").strip().lower().replace(" ", "")
    try:
        try:
            from . import bars_cache as bc             # noqa: PLC0415
        except ImportError:                            # pragma: no cover
            from live_crypto import bars_cache as bc   # noqa: PLC0415
        table = dict(getattr(bc, "INTERVAL_MS", {}) or {})
    except Exception:                                  # noqa: BLE001
        table = {}
    if iv in table:
        return int(table[iv])
    import re                                          # noqa: PLC0415
    m = re.fullmatch(r"(\d+)(min|m|h|d)", iv)
    if not m:
        return 0
    unit = {"min": 60_000, "m": 60_000, "h": 3_600_000, "d": 86_400_000}[m.group(2)]
    return int(m.group(1)) * unit


# ────────────────────────────── 账本 ──────────────────────────────

def _fresh_account(initial_cash: float) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "mode": MODE,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "spec": spec_block(initial_cash=initial_cash),
        # 这个账本属于哪个策略（同 slug 换策略时必须显式重置，见 round_step 的 STRATEGY_MISMATCH）
        "strategy": None,
        "initial_cash": float(initial_cash),
        "cash": float(initial_cash),
        "realized_pnl": 0.0,
        "fees_paid": 0.0,
        "turnover_usdt": 0.0,
        "n_fills": 0,
        "n_rounds": 0,
        "positions": {},
        "pending": {},
        # 上一轮**决策的权重**（不是持仓权重）：虚拟账户只在权重变化时下单，
        # 与边沿型策略 + 回测的语义一致 —— 否则每根 bar 都按价格漂移再平衡，会被 10bp 手续费磨死。
        "targets": {},
        "last_bar_ms": 0,
        "last_bar": None,
        "last_equity": float(initial_cash),
        "last_equity_bar_ms": 0,
        "first_round_at": None,
        "last_round_at": None,
    }


def load_account(root: Path | str, *, initial_cash: float = DEFAULT_CASH) -> dict[str, Any]:
    """读账本；不存在 ⇒ 返回**内存里的**新账本（不落盘；落盘由 `round_step(commit=True)` 负责）。"""
    acct = _read_json(paths(root)["account"])
    if not isinstance(acct, dict) or acct.get("schema") != SCHEMA or acct.get("mode") != MODE:
        return _fresh_account(initial_cash)
    # 老账本缺字段时补默认（只补结构，不改数值）
    base = _fresh_account(float(acct.get("initial_cash") or initial_cash))
    for k, v in base.items():
        acct.setdefault(k, v)
    if not isinstance(acct.get("positions"), dict):
        acct["positions"] = {}
    if not isinstance(acct.get("pending"), dict):
        acct["pending"] = {}
    return acct


def save_account(root: Path | str, acct: dict[str, Any]) -> None:
    acct["updated_at"] = _now_iso()
    _write_json_atomic(paths(root)["account"], acct)


# ────────────────────────────── 行情索引 ──────────────────────────────

def bars_index(bars: Any) -> dict[str, dict[str, list[float]]]:
    """缓存 DataFrame → `{sym: {"t": [open_ms…], "open": […], "close": […]}}`（按时间升序）。

    `bars` 就是 `bars_cache.load()` 的产物（列 `ts_code/time/open/high/low/close/vol/amount`）。
    """
    if bars is None:
        return {}
    try:
        if len(bars) == 0:
            return {}
    except TypeError:
        return {}
    need = ("ts_code", "time", "open", "close")
    miss = [c for c in need if c not in getattr(bars, "columns", [])]
    if miss:
        raise ValueError(f"bars 缺列 {miss}（要求 {list(need)}）")
    import pandas as pd                                # noqa: PLC0415

    df = bars.loc[:, list(need)].copy()
    t = pd.to_datetime(df["time"])
    if getattr(t.dt, "tz", None) is not None:
        t = t.dt.tz_convert("UTC").dt.tz_localize(None)
    df["t_ms"] = t.astype("datetime64[ms]").astype("int64")
    out: dict[str, dict[str, list[float]]] = {}
    for sym, g in df.groupby("ts_code", sort=True):
        g = g.sort_values("t_ms", kind="stable")
        out[str(sym)] = {
            "t": [int(x) for x in g["t_ms"].tolist()],
            "open": [float(x) for x in g["open"].tolist()],
            "close": [float(x) for x in g["close"].tolist()],
        }
    return out


def _next_open(idx: dict[str, dict[str, list[float]]] | None,
               decision_ms: int) -> tuple[int, float] | None:
    """决策 bar 之后**第一根** bar 的 `(open_ms, open)`；没有 ⇒ None（绝不用 close 顶）。"""
    if not idx:
        return None
    import bisect                                      # noqa: PLC0415
    ts = idx.get("t") or []
    i = bisect.bisect_right(ts, int(decision_ms))
    if i >= len(ts):
        return None
    px = (idx.get("open") or [])[i]
    try:
        px = float(px)
    except (TypeError, ValueError):
        return None
    if not (px > 0):
        return None
    return int(ts[i]), px


def _last_close(idx: dict[str, dict[str, list[float]]] | None) -> float | None:
    if not idx:
        return None
    closes = idx.get("close") or []
    if not closes:
        return None
    try:
        px = float(closes[-1])
    except (TypeError, ValueError):
        return None
    return px if px > 0 else None


# ────────────────────────────── 成交与记账 ──────────────────────────────

def _apply_fill(acct: dict[str, Any], *, symbol: str, qty: float, px: float,
                bar_ms: int, bar_iso: str | None, decision_bar_ms: int,
                decision_bar: str | None, target_weight: float,
                target_notional: float) -> dict[str, Any]:
    """按 `qty`（带符号）在 `px` 成交，更新现金 / 持仓 / 已实现盈亏 / 费用。

    🔴 反手（一单从多翻空或反之）按「先平后开」拆账：已实现只算平掉的那部分，
    余量按成交价重新建仓 —— 与回测的回合口径一致。
    """
    pos = acct["positions"].get(symbol) or {"qty": 0.0, "avg_entry": 0.0}
    q0 = float(pos.get("qty") or 0.0)
    a0 = float(pos.get("avg_entry") or 0.0)
    qty = float(qty)
    q1 = q0 + qty
    realized = 0.0
    if q0 == 0.0 or (q0 > 0) == (qty > 0):                       # 开仓 / 同向加仓
        a1 = ((abs(q0) * a0 + abs(qty) * px) / (abs(q0) + abs(qty))) if q1 != 0.0 else 0.0
    else:                                                        # 减仓 / 平仓 / 反手
        closed = min(abs(qty), abs(q0))
        realized = (px - a0) * closed if q0 > 0 else (a0 - px) * closed
        if abs(qty) > abs(q0):
            a1 = px                                             # 反手：余量按新价建仓
        elif abs(qty) == abs(q0):
            a1 = 0.0
        else:
            a1 = a0
    notional = abs(qty) * px
    fee = notional * FEE_BPS / 10_000.0
    acct["cash"] = float(acct["cash"]) - qty * px - fee
    acct["realized_pnl"] = float(acct["realized_pnl"]) + realized
    acct["fees_paid"] = float(acct["fees_paid"]) + fee
    acct["turnover_usdt"] = float(acct["turnover_usdt"]) + notional
    acct["n_fills"] = int(acct["n_fills"]) + 1

    if abs(q1) < 1e-12:
        acct["positions"].pop(symbol, None)
        q1 = 0.0
    else:
        flipped = q0 != 0.0 and (q0 > 0) != (q1 > 0)
        pos.update({
            "qty": q1,
            "avg_entry": a1,
            "last_fill_bar": bar_iso,
            "last_fill_ms": int(bar_ms),
        })
        if q0 == 0.0 or flipped:
            pos["opened_bar"] = bar_iso
            pos["opened_ms"] = int(bar_ms)
        acct["positions"][symbol] = pos

    return {
        "ts": _now_iso(),
        "symbol": symbol,
        "side": "BUY" if qty > 0 else "SELL",
        "qty": round(qty, 12),
        "px": round(px, 12),
        "notional": round(notional, 6),
        "fee": round(fee, 8),
        "realized_pnl": round(realized, 8),
        "fill_bar": bar_iso,
        "fill_bar_ms": int(bar_ms),
        "decision_bar": decision_bar,
        "decision_bar_ms": int(decision_bar_ms),
        "target_weight": round(float(target_weight), 10),
        "target_notional": round(float(target_notional), 6),
        "position_after": round(q1, 12),
        "reason": ("close" if abs(q1) < 1e-12 else
                   "open" if q0 == 0.0 else
                   "flip" if (q0 > 0) != (q1 > 0) else
                   "increase" if abs(q1) > abs(q0) else "reduce"),
        "fill_lag_bars": None,
    }


def _mark(acct: dict[str, Any], idx: dict[str, dict[str, list[float]]]
          ) -> tuple[float, list[str]]:
    """按最后已收盘 close 标记 → `(权益, 用了旧价的标的)`。"""
    equity = float(acct["cash"])
    stale: list[str] = []
    for sym, pos in acct["positions"].items():
        px = _last_close(idx.get(sym))
        if px is None:
            px = pos.get("mark")
            stale.append(sym)
        if px is None:
            px = pos.get("avg_entry") or 0.0
        pos["mark"] = float(px)
        pos["upnl"] = round((float(px) - float(pos.get("avg_entry") or 0.0)) * float(pos["qty"]), 8)
        pos["notional"] = round(float(px) * float(pos["qty"]), 8)
        equity += float(pos["qty"]) * float(px)
    return equity, stale


def _exposures(acct: dict[str, Any], equity: float) -> tuple[float, float]:
    if equity <= 0:
        return 0.0, 0.0
    gross = sum(abs(float(p.get("notional") or 0.0)) for p in acct["positions"].values())
    net = sum(float(p.get("notional") or 0.0) for p in acct["positions"].values())
    return gross / equity, net / equity


# ────────────────────────────── 一轮 ──────────────────────────────

def round_step(root: Path | str, *, targets: dict[str, Any], bar_ms: int, bar: str | None,
               bars: Any, interval: Any = "5m", initial_cash: float = DEFAULT_CASH,
               commit: bool = True, strategy: str | None = None) -> dict[str, Any]:
    """推进一轮：**先按上一轮意图成交，再按本轮 targets 生成新意图，最后按最新 close 计价**。

    `commit=False` = 纯预览（不写任何文件、不改账本）。
    返回给 `monitor.py` 轮记录的 `virtual` 块（字段稳定）。
    """
    if not isinstance(targets, dict):
        return {"schema": SCHEMA, "mode": MODE, "ok": False, "code": "NO_TARGETS",
                "why": "本轮没有 targets（引擎没算出目标）⇒ 虚拟账户不动"}
    bar_ms = int(bar_ms or 0)
    if bar_ms <= 0:
        return {"schema": SCHEMA, "mode": MODE, "ok": False, "code": "NO_BAR",
                "why": "本轮没有 bar_open_ms ⇒ 不知道该在哪根 bar 上决策"}

    acct = load_account(root, initial_cash=initial_cash)
    first_round = int(acct.get("n_rounds") or 0) == 0
    # 🔴 同一隔离根换了策略 ⇒ **拒绝推进**（旧账本的持仓/目标属于上一个策略，混在一起读数无法解释）。
    #    要换策略就新建 slug 实例，或显式 `--reset` 清空虚拟账本。
    if strategy and acct.get("strategy") and str(acct["strategy"]) != str(strategy):
        return {"schema": SCHEMA, "mode": MODE, "ok": False, "code": "STRATEGY_MISMATCH",
                "why": f"该隔离根的虚拟账本属于 {acct['strategy']}，本轮是 {strategy} ⇒ 不推进"
                       f"（换策略请新建实例，或 --reset 清空虚拟账本）",
                "equity": acct.get("last_equity"), "ledger_strategy": acct.get("strategy")}
    if strategy and not acct.get("strategy"):
        acct["strategy"] = str(strategy)          # 首轮建账 OR 老账本补记（同策略不覆盖）
    if int(acct.get("last_bar_ms") or 0) > bar_ms:
        return {"schema": SCHEMA, "mode": MODE, "ok": False, "code": "OUT_OF_ORDER",
                "why": f"本轮 bar {bar} 早于账本最后一根 {acct.get('last_bar')} ⇒ 不推进（防倒序污染）",
                "equity": acct.get("last_equity")}

    idx = bars_index(bars)
    iv_ms = interval_ms(interval) or 300_000
    fills: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []

    # ── ① 成交上一轮的意图（下一根 open） ──
    for sym in sorted(list(acct["pending"].keys())):
        it = acct["pending"][sym]
        dms = int(it.get("decision_bar_ms") or 0)
        nxt = _next_open(idx.get(sym), dms)
        if nxt is None:
            waited = int((bar_ms - dms) // iv_ms) if iv_ms > 0 else 0
            if waited > MAX_WAIT_BARS:
                dropped.append({"symbol": sym, "reason": "expired_no_next_bar",
                                "waited_bars": waited, "decision_bar": it.get("decision_bar")})
                acct["pending"].pop(sym, None)
            continue
        fill_ms, px = nxt
        pos_qty = float((acct["positions"].get(sym) or {}).get("qty") or 0.0)
        qty = float(it.get("target_notional") or 0.0) / px - pos_qty
        if abs(qty) * px < MIN_FILL_NOTIONAL:
            acct["pending"].pop(sym, None)
            continue
        rec = _apply_fill(acct, symbol=sym, qty=qty, px=px, bar_ms=fill_ms,
                          bar_iso=iso_of_ms(fill_ms), decision_bar_ms=dms,
                          decision_bar=it.get("decision_bar"),
                          target_weight=float(it.get("target_weight") or 0.0),
                          target_notional=float(it.get("target_notional") or 0.0))
        rec["fill_lag_bars"] = max(0, int((fill_ms - dms) // iv_ms) - 1) if iv_ms > 0 else None
        fills.append(rec)
        acct["pending"].pop(sym, None)
        if commit:
            _append_jsonl(paths(root)["fills"], rec)

    # ── ② 计价（最后已收盘 close） ──
    equity, stale = _mark(acct, idx)

    # ── ③ 按本轮 targets 生成新意图（与持仓比，不是与上一轮目标比） ──
    at_target: list[str] = []
    held_absent: list[str] = []
    created: list[dict[str, Any]] = []
    tgt = {str(k): float(v) for k, v in targets.items()
           if isinstance(v, (int, float)) and not isinstance(v, bool)}
    last_w: dict[str, float] = dict(acct.get("targets") or {})
    for sym in sorted(tgt):
        w = tgt[sym]
        px = _last_close(idx.get(sym))
        if px is None:
            created.append({"symbol": sym, "skipped": "no_mark", "target_weight": w})
            continue
        w0 = float(last_w.get(sym, 0.0) or 0.0)
        # 🔴 **只在权重变化时下单**（边沿型语义）：权重没变就持有不动，
        #    不按价格漂移做再平衡 —— 回测就是这样，且每根 bar 再平衡会被 10bp 磨死。
        if abs(w - w0) <= AT_TARGET_TOL:
            at_target.append(sym)
            continue
        want_notional = w * equity
        acct["pending"][sym] = {
            "symbol": sym,
            "target_weight": float(w),
            "target_notional": float(want_notional),
            "equity_at_decision": float(equity),
            "ref_close": float(px),
            "decision_bar": bar,
            "decision_bar_ms": bar_ms,
            "created_at": _now_iso(),
        }
        last_w[sym] = float(w)
        created.append({"symbol": sym, "target_weight": float(w), "weight_from": w0,
                        "target_notional": round(float(want_notional), 6)})
    acct["targets"] = last_w
    # 持仓里有的标的，本轮 targets 没提到 ⇒ **持有不动**（与引擎 absent=skip 同语义，绝不擅自平仓）
    for sym in sorted(acct["positions"]):
        if sym not in tgt:
            held_absent.append(sym)
            acct["pending"].pop(sym, None)

    gross, net = _exposures(acct, equity)
    acct["n_rounds"] = int(acct.get("n_rounds") or 0) + 1
    acct["last_bar_ms"] = bar_ms
    acct["last_bar"] = bar
    acct["last_equity"] = float(equity)
    acct["last_round_at"] = _now_iso()
    if first_round:
        acct["first_round_at"] = acct["last_round_at"]

    # 曲线：**每根新 bar 一行**（同一根 bar 的多轮不重复记；最后一根的值滚动更新到最后一行）
    curve_point = {
        "bar": bar,
        "bar_ms": bar_ms,
        "ts": acct["last_round_at"],
        "equity": round(float(equity), 8),
        "cash": round(float(acct["cash"]), 8),
        "gross": round(float(gross), 8),
        "net": round(float(net), 8),
        "positions_n": len(acct["positions"]),
        "fees_paid": round(float(acct["fees_paid"]), 8),
        "realized_pnl": round(float(acct["realized_pnl"]), 8),
        "ret_pct": round((float(equity) / float(acct["initial_cash"]) - 1.0) * 100.0, 6),
    }
    new_bar_point = bar_ms > int(acct.get("last_equity_bar_ms") or 0)
    if new_bar_point:
        acct["last_equity_bar_ms"] = bar_ms

    summary: dict[str, Any] = {
        "schema": SCHEMA,
        "mode": MODE,
        "ok": True,
        "committed": bool(commit),
        "bar": bar,
        "bar_ms": bar_ms,
        "first_round": first_round,
        "initial_cash": round(float(acct["initial_cash"]), 6),
        "cash": round(float(acct["cash"]), 6),
        "equity": round(float(equity), 6),
        "ret_pct": round((float(equity) / float(acct["initial_cash"]) - 1.0) * 100.0, 6),
        "gross": round(float(gross), 8),
        "net": round(float(net), 8),
        "positions_n": len(acct["positions"]),
        "realized_pnl": round(float(acct["realized_pnl"]), 8),
        "fees_paid": round(float(acct["fees_paid"]), 8),
        "turnover_usdt": round(float(acct["turnover_usdt"]), 6),
        "fills": fills,
        "dropped": dropped,
        "created": created,
        "at_target": at_target,
        "held_absent": held_absent,
        "pending": [dict(v) for _, v in sorted(acct["pending"].items())],
        "stale_marks": stale,
        "spec": acct["spec"],
        "basis": basis_text(),
    }

    if commit:
        save_account(root, acct)
        if new_bar_point:
            _append_jsonl(paths(root)["equity"], curve_point)
        _write_json_atomic(paths(root)["readout"], readout(root, acct=acct))
    return summary


# ────────────────────────────── 读数 ──────────────────────────────

def _curve(root: Path | str) -> list[dict[str, Any]]:
    return _read_jsonl(paths(root)["equity"])


def _downsample(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    n = len(rows)
    if n <= limit or limit <= 0:
        return rows
    step = max(1, (n + limit - 1) // limit)
    out = rows[::step]
    if out[-1] is not rows[-1]:
        out.append(rows[-1])
    return out


def _metrics(curve: list[dict[str, Any]], acct: dict[str, Any]) -> dict[str, Any]:
    initial = float(acct.get("initial_cash") or DEFAULT_CASH)
    if not curve:
        return {"n_bars": 0, "total_return_pct": 0.0, "max_drawdown_pct": 0.0,
                "turnover_x": 0.0, "fee_drag_pct": 0.0}
    eq = [float(r.get("equity") or 0.0) for r in curve]
    peak = eq[0]
    mdd = 0.0
    for v in eq:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1.0)
    last = eq[-1]
    return {
        "n_bars": len(curve),
        "start_bar": curve[0].get("bar"),
        "last_bar": curve[-1].get("bar"),
        "equity": round(last, 8),
        "total_return_pct": round((last / initial - 1.0) * 100.0, 6) if initial else 0.0,
        "max_drawdown_pct": round(mdd * 100.0, 6),
        "turnover_x": round(float(acct.get("turnover_usdt") or 0.0) / initial, 6) if initial else 0.0,
        "fee_drag_pct": round(float(acct.get("fees_paid") or 0.0) / initial * 100.0, 6) if initial else 0.0,
    }


def readout(root: Path | str, *, curve_limit: int = READOUT_CURVE_LIMIT,
            acct: dict[str, Any] | None = None) -> dict[str, Any]:
    """虚拟账户读数（前端 `monitor/virtual` 与页脚口径自述都读这一份）。"""
    p = paths(root)
    exists = p["account"].exists()
    if acct is None:
        acct = load_account(root)
    curve = _curve(root)
    equity = float(acct.get("last_equity") or acct.get("initial_cash") or DEFAULT_CASH)
    positions: list[dict[str, Any]] = []
    for sym in sorted(acct.get("positions") or {}):
        pos = acct["positions"][sym]
        qty = float(pos.get("qty") or 0.0)
        mark = float(pos.get("mark") or pos.get("avg_entry") or 0.0)
        notional = qty * mark
        positions.append({
            "symbol": sym,
            "side": "long" if qty > 0 else "short",
            "side_zh": "做多" if qty > 0 else "做空",
            "qty": round(qty, 12),
            "avg_entry": round(float(pos.get("avg_entry") or 0.0), 12),
            "mark_px": round(mark, 12),
            "notional": round(notional, 6),
            "upnl": round((mark - float(pos.get("avg_entry") or 0.0)) * qty, 8),
            "weight_pct": round(notional / equity * 100.0, 4) if equity else None,
            "opened_bar": pos.get("opened_bar"),
            "last_fill_bar": pos.get("last_fill_bar"),
        })
    metrics = _metrics(curve, acct)
    return {
        "schema": SCHEMA,
        "mode": MODE,
        "exists": bool(exists),
        "root": str(root),
        "spec": acct.get("spec") or spec_block(),
        "basis": basis_text(),
        "account": {
            "strategy": acct.get("strategy"),
            "initial_cash": round(float(acct.get("initial_cash") or DEFAULT_CASH), 6),
            "cash": round(float(acct.get("cash") or 0.0), 6),
            "equity": round(equity, 6),
            "realized_pnl": round(float(acct.get("realized_pnl") or 0.0), 8),
            "unrealized_pnl": round(sum(float(x["upnl"]) for x in positions), 8),
            "fees_paid": round(float(acct.get("fees_paid") or 0.0), 8),
            "turnover_usdt": round(float(acct.get("turnover_usdt") or 0.0), 6),
            "n_fills": int(acct.get("n_fills") or 0),
            "n_rounds": int(acct.get("n_rounds") or 0),
            "first_round_at": acct.get("first_round_at"),
            "last_round_at": acct.get("last_round_at"),
            "last_bar": acct.get("last_bar"),
        },
        "positions": positions,
        "targets": {str(k): round(float(v), 10) for k, v in (acct.get("targets") or {}).items()},
        "pending": [dict(v) for _, v in sorted((acct.get("pending") or {}).items())],
        "metrics": metrics,
        "equity_curve": _downsample(curve, int(curve_limit or 0)),
        "equity_curve_total": len(curve),
        "fills_tail": _read_jsonl(paths(root)["fills"], limit=20),
    }


# ────────────────────────────── CLI ──────────────────────────────

def reset(root: Path | str) -> dict[str, Any]:
    """删掉 `<root>/virtual`（只删这一个子目录；criterion ⑤ 的可重建判据）。"""
    d = paths(root)["dir"]
    removed = False
    if d.exists():
        if d.is_symlink():
            raise SystemExit(f"[virtual] 拒绝删除符号链接：{d}")
        shutil.rmtree(d)
        removed = True
    return {"reset": True, "removed": removed, "dir": str(d)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.virtual_account",
                                 description="监测实例的虚拟账户读数（mode=virtual；只读 + 可重置）")
    ap.add_argument("--root", required=True, help="隔离根（与 monitor.py 的 --root 同一个）")
    ap.add_argument("--json", action="store_true", help="输出 envelope JSON")
    ap.add_argument("--curve-limit", type=int, default=READOUT_CURVE_LIMIT,
                    help=f"权益曲线最多返回多少点（默认 {READOUT_CURVE_LIMIT}，超出按等距下采样）")
    ap.add_argument("--reset", action="store_true", help="删除 <root>/virtual（清空虚拟账本）")
    ap.add_argument("--yes", action="store_true", help="--reset 必须加 --yes")
    a = ap.parse_args(argv)

    if a.reset:
        if not a.yes:
            print("[virtual] --reset 会删掉虚拟账本，必须加 --yes", file=sys.stderr)
            return 2
        data = reset(a.root)
        print(json.dumps({"schema": SCHEMA, "ok": True, "data": data}, ensure_ascii=False))
        return 0

    data = readout(a.root, curve_limit=a.curve_limit)
    if a.json:
        print(json.dumps({"schema": SCHEMA, "ok": True, "data": data}, ensure_ascii=False, default=str))
    else:
        acc = data["account"]
        print(f"=== 虚拟账户 · {data['root']} ===")
        print(f"{'（还没开始：没有 account.json）' if not data['exists'] else ''}")
        print(f"权益 {acc['equity']:.2f} · 现金 {acc['cash']:.2f} · "
              f"收益 {data['metrics']['total_return_pct']:+.2f}% · 回撤 {data['metrics']['max_drawdown_pct']:.2f}% · "
              f"持仓 {len(data['positions'])} 只 · 成交 {acc['n_fills']} 笔")
        for pos in data["positions"]:
            print(f"  {pos['symbol']:<14} {pos['side_zh']} {pos['qty']:+.6f} @ {pos['avg_entry']:.4f} "
                  f"mark {pos['mark_px']:.4f} 浮盈亏 {pos['upnl']:+.2f} 权重 {pos['weight_pct']}%")
        print(f"口径：{data['basis']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
