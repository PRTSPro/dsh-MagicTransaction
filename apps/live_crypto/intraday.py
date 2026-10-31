# -*- coding: utf-8 -*-
r"""intraday.py —— **5m 事件策略**的实盘执行引擎（`crypto_panic_rev_5m_2layer` 专用）。

## 为什么需要一颗新引擎（2026-10-24）

`tick.py` / `executor.py` 是**日频目标权重**口径：给 `{symbol: weight}`，按差额下单。
5m 恐慌反转策略不是这个形态 —— 它是**一笔一笔的事件**：某根 5m bar 触发（单根跌幅 +
布林带下轨），下一根开盘入场，之后**自带生命周期**（止损 / 移动止盈 / 持有 12 根到期）。
用日频目标权重表达它，等于把"持有一小时的赌注"压成"一天一调的目标仓"——两者不是同一个策略。
⇒ 本模块只做一件事：**把策略的向量化口径，逐根 5m bar 重放成真实订单**。

## 与回测的等价关系（唯一正确性来源，逐条对得上）

策略 `signals()` 的 SQL + 引擎 `FillMode::NextOpen`（`engine_crypto.rs:187` 缺省）：

| 环节 | 回测（策略 SQL / 引擎） | 本模块 |
|:--|:--|:--|
| 触发 | bar i：`r1 ≤ -thr` 且 `close_i ≤ mean(close[i-119..i]) - k*sample_std` | `signal_of()`，逐字同式 |
| 入场价 | 决策在 bar i，成交在 **bar i+1 的 open**（NextOpen） | 在 bar i 收盘后数秒下 MARKET（≈ i+1 open）|
| 入场价标 | `entry_px = open(i+1)` 用于算止损/止盈阈值 | 用**实际成交价**（含真实滑点）—— 比回测更保守，报告单列 |
| 止损 | `low ≤ entry_px*(1-sl)`，**从入场那根（i+1）起即可判** | 同 |
| 移动止盈 | `max(high over [i+1, 当前前一根]) ≥ entry*(1+arm)` 且 `close < 该最高*(1-trail)` | 同（`max_high` 只累加到"上一根"）|
| 到期 | `exit_max_time = time(i+hold)`，扫描到该根 | `cur.t ≥ entry_bar + (hold-1)*bar` |
| 出场优先级 | `least(t_sl, exit_max) → least(・, t_tr)` ⇒ 止损 > 移动止盈 > 到期 | 每根按 sl → tr → expiry 顺序 |
| 出场价 | 决策在命中 bar，成交在**其下一根 open** | 命中 bar 收盘后数秒 MARKET |
| 同标的不重叠 | 下一条事件须 `trig_time > 上一笔 ex_time` | `新信号 bar > 上一笔 exit_bar_ms` |
| 并发封顶 | 主流 ≤2 / 山寨 ≤4（只看**已发生的出场**）| `open_events` 分层计数 |
| 同刻优先级 | `prio = drop_r`（越负越先）| 按 drop_r 升序排序 |
| 资金 | `名义 = 权益 × weight`；保证金 = 名义 / 逐笔 leverage | 同（`majors_weight=1.00/5x`、`alts_weight=0.45/3x`）|

## 三条硬口径

1. **只吃已收盘的 bar**（`close_time ≤ now`）—— 用未收盘 bar 的 close 判信号 = 一根 bar 的前视。
2. **`event_id` 确定性派生**（`<信号bar毫秒>-<symbol>-<layer>`）⇒ 同一根 bar 重跑幂等；
   client order id 同样确定性（`i<bar>-<sym>` / `x<bar>-<sym>`），崩溃重跑不会重复下单。
3. **风控档 testnet-only**：`risk.guard_profile()` 在 `BINANCE_ENV != testnet` 时抛错
   ⇒ 5x/3.80 的额度只存在于模拟交易。

## 未验证 / 边界（诚实登记）

* **滑点**：实时成交价与回测 `open(i+1)` 的差异是真实成本，本模块不建模、只如实记（`entry_px`/`exit_px`）。
* **部分成交**：MARKET 单瞬间成交，理论上可能分笔；`fills` 由 `sync_fills` 拉回，`entry_px` 取订单
  `avgPrice`，若为空回落到最新价（`meta.px_source` 标注）。
* **testnet 会周期性重置账户**（官方社区确认"we may need to upgrade or reset the environment"，
  见 `docs\实盘容器化.md` §9）⇒ 对账会把重置报成差异；这是环境事实，不是本模块能消除的。
* **回放对拍**（`tests\test_intraday.py` + 工作区 `_replay_parity.py`）验证的是"同一批 bar 上
  本模块的事件序列与策略 SQL 一致"；**它不能替代真下过单的 14 天 soak**。

用法（容器内）：
    python -m live_crypto.intraday --env testnet --once --json
    python -m live_crypto.intraday --env testnet --dry-run      # 只算不下
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import bars_cache   # noqa: E402  —— 只为拿 INTERVAL_MS（单一来源），无循环依赖

from . import ledger as led_mod
from . import reconcile as rec_mod
from . import risk as risk_mod
from .binance_um import UmClient
from .executor import build_client_order_id, min_notional, quantize_qty

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

#: 周期 → 毫秒（只列会用到的；`CONFIG["bars"]` 里带什么就用什么）
#: 周期 → 毫秒。**单一来源 = `bars_cache.INTERVAL_MS`**（2026-10-28 扩到 1h/2h/4h/6h/8h/12h/1d，
#: 老板批准实盘支持研究前沿所在的 4h/1d；两处各写一份迟早会漂移）。
BAR_MS = dict(bars_cache.INTERVAL_MS)

DEFAULT_STRATEGY_REL = "apps/strategy/examples/crypto/crypto_panic_rev_5m_2layer.py"


# ───────────────────────────── 工具 ─────────────────────────────

def reconcile_window_since(days: int = 2, now: "datetime | None" = None) -> str:
    """对账窗口的起点（ISO 秒级字符串）。**纯函数** —— 自测可注入 `now`，不碰时钟。

    🔴 DEF-20261024-06：`fetch_exchange_truth(trades_days=N)` 只拉交易所**最近 N 天**的成交，
    而 `led.fills_since()` 不带参数 = **全部历史** ⇒ 超过 N 天的本地记录会被对账器判成
    `MISSING_ORDER`（实测 2 笔 BTCUSDT 550012337/338，交易所侧完好存在）
    ⇒ `zero_anomaly=False` ⇒ **H5 永远红、容器永远 unhealthy**。
    修法就是"本地侧套**同一个**窗口"—— 所以这个窗口只能是**一个**定义点。
    """
    base = now or datetime.now(timezone.utc)
    return (base - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")


def _root() -> Path:
    return Path(os.environ.get("ADATA_ROOT") or r"E:\A-data")


def _state() -> Path:
    return Path(os.environ.get("ADATA_STATE_DIR") or "/state")


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _utc_date(ms: int | None = None) -> str:
    t = datetime.now(timezone.utc) if ms is None else datetime.fromtimestamp(ms / 1000, timezone.utc)
    return t.strftime("%Y%m%d")


# ───────────────────────── 策略参数（唯一来源 = 策略文件）─────────────────────────

def load_spec(strategy_path: str | None = None, *,
              state_dir: Any = None) -> dict[str, Any]:
    """从**策略文件本身**读参数（不复制一份常量 —— 那是最容易与回测分叉的地方）。

    🔴 解析顺序（2026-10-28 起 = `active.resolve()`，全链路唯一）：
    **显式路径 → 活跃指针 `<state>/active_strategy.json` → `ADATA_CRYPTO_STRATEGY_FILE` → 内置缺省**。

    两次实测的教训：
    ① 原先只看内置缺省 ⇒ 容器里 `ADATA_CRYPTO_MODE=magic` 却没设 `ADATA_CRYPTO_STRATEGY_FILE` 时，
       **会静默跑成另一支策略**（内置缺省是恐慌反转，不是 magic_r1_b）；
    ② 指针（P3）存在但读不出/文件不在/sha 不符 ⇒ **抛错，不回落 env** —— 回落会让
       "部署没传完/文件被改过"变成"悄悄跑成另一支"，正是 ① 的同型故障。
    """
    from . import active as _active                           # noqa: PLC0415

    p, source = _active.resolve(strategy_path or None, state_dir=state_dir,
                                default=_root() / DEFAULT_STRATEGY_REL)
    if not p.exists():
        raise FileNotFoundError(f"策略文件不存在：{p}（来源 {source}）")
    apps = str(_root() / "apps")
    if apps not in sys.path:
        sys.path.insert(0, apps)
    from strategy.loader import load                          # noqa: PLC0415

    st = load(str(p))
    cfg = st.config or {}
    prm = dict(cfg.get("params") or {})
    live = dict(cfg.get("live") or {})          # 🔴 P1：策略自报"怎么上实盘"（可选）
    mode = str(live.get("mode") or "").strip().lower()
    # 周期：`live.interval` > `CONFIG.bars`；两处都没给才回落 5m
    _iv = str(live.get("interval") or "").strip()
    bars_spec = str(cfg.get("bars") or "")
    interval = _iv or (bars_spec.split(":", 1)[1] if ":" in bars_spec else "5m")
    if interval not in BAR_MS:
        raise ValueError(f"bars={bars_spec!r} 的周期 {interval!r} 不在支持列表 {sorted(BAR_MS)}")

    _ls = str(live.get("symbols") or "").strip()
    uni = [_ls] if _ls else list(cfg.get("universe") or [])
    first = str(uni[0]) if uni else ""
    symbols = [s.strip() for s in first.split(":", 1)[1].split(",") if s.strip()] \
        if ":" in first else []
    if not symbols:
        raise ValueError("策略 CONFIG.universe（或 live.symbols）没给出 crypto 标的列表（拒绝猜标的）")
    # 🔴 P1 分派：显式 `mode` 优先；没写就按"有没有 majors"判（存量 = layer_event，逐位不变）
    if not mode:
        mode = "layer_event" if str(prm.get("majors") or "").strip() else "target_weight"
    # 窗口需求（P2.5）：策略自报 `live.warmup_bars`（缺省 0 = 用周期缺省的 10 天深度）。
    # 为什么让策略声明：`amt60b`/`MA200` 这类需求是**策略属性**，实盘不该猜；
    # 声明值会进 `bars_cache.window_need()` 的 `source="declared"`，部署时看得见。
    warmup_bars = int(live.get("warmup_bars") or 0)
    if mode == "target_weight":
        # 目标权重模式：实盘只需要 name / symbols / interval（magic 就用这三个）。
        # 风险参数从 `live.risk` 读，缺了就交给 P7 判"unknown"——**不猜、也不假装能判**。
        return {
            "path": str(p), "source": source, "name": str(cfg.get("name") or p.stem),
            "interval": interval, "bar_ms": BAR_MS[interval],
            "symbols": symbols,
            "max_positions": int((live.get("risk") or {}).get("max_positions")
                                 or len(symbols)),
            "depth_prio": int(prm.get("depth_prio", 0)),
            "layer_of": {}, "layers": {},
            "params": prm, "mode": "target_weight",
            "risk": dict(live.get("risk") or {}),
            "hold_bars": live.get("hold_bars"),
            "warmup_bars": warmup_bars,
        }
    majors = [s.strip() for s in str(prm.get("majors", "")).split(",") if s.strip()]
    if not majors:
        raise ValueError("mode=layer_event 但策略 params.majors 为空")
    alts = [s for s in symbols if s not in set(majors)]

    def layer(prefix: str, syms: list[str]) -> dict[str, Any]:
        return {
            "symbols": syms,
            "drop_thr": float(prm[f"{prefix}_drop_thr"]),
            "bb_w": int(prm[f"{prefix}_bb_w"]),
            "bb_k": float(prm[f"{prefix}_bb_k"]),
            "hold_bars": int(prm[f"{prefix}_hold_bars"]),
            "sl": float(prm[f"{prefix}_sl"]),
            "arm": float(prm[f"{prefix}_arm"]),
            "trail": float(prm[f"{prefix}_trail"]),
            "lev": float(prm[f"{prefix}_lev"]),
            "weight": float(prm[f"{prefix}_weight"]),
            "cap": int(prm[f"{prefix}_cap"]),
        }

    return {
        "path": str(p), "source": source, "name": str(cfg.get("name") or p.stem),
        "interval": interval, "bar_ms": BAR_MS[interval],
        "symbols": symbols, "max_positions": int(prm.get("max_positions", len(symbols))),
        "depth_prio": int(prm.get("depth_prio", 0)),
        "layer_of": {s: ("majors" if s in set(majors) else "alts") for s in symbols},
        "layers": {"majors": layer("majors", majors), "alts": layer("alts", alts)},
        "params": prm, "mode": "layer_event",
        "risk": dict(live.get("risk") or {}),
        "hold_bars": live.get("hold_bars"),
        "warmup_bars": warmup_bars,
    }


# ───────────────────────── 行情（币安 REST 5m）─────────────────────────

def fetch_bars(client: UmClient, symbols: list[str], interval: str,
               limit: int = 260, now_ms: int | None = None,
               workers: int = 8) -> tuple[dict[str, list[dict]], dict]:
    """拉每只标的的最近 K 线，**只保留已收盘的 bar**（`close_time ≤ now`）。

    ## 为什么要并发（2026-10-24 线上实测）

    串行 40 只 × 走代理 ~1.9s/请求 = **76s**，再叠加 `HttpClient` 的墙钟预算（缺省 120s）
    与 IP 级 weight 令牌桶（30 weight/s，klines limit>100 ⇒ weight 2）
    ⇒ 首轮实测 **40 只只到 33 只**（21 只报 `CryptoBudgetError`），那 21 只当轮等于"没行情"。
    并发 8 路后 40 只 ≈ 10s（RTT 重叠，令牌桶仍按 80 weight 全局记账，不会被放大）。

    `meta.retried` / `meta.errors` 都如实记 —— 拿不到的标的**不进信号**，不假装"没触发"。
    """
    from concurrent.futures import ThreadPoolExecutor

    now = int(now_ms if now_ms is not None else time.time() * 1000)
    meta: dict[str, Any] = {"interval": interval, "limit": limit, "errors": {},
                            "retried": 0, "workers": workers}

    def one(s: str) -> tuple[str, list | None, str | None]:
        last: Exception | None = None
        for attempt in (0, 1):                 # 重试 1 次（服务器过代理偶发单只失败）
            try:
                rows = client._request("GET", "/fapi/v1/klines",      # noqa: SLF001
                                       [("symbol", s), ("interval", interval),
                                        ("limit", limit)])
                return s, rows, None
            except Exception as e:                                 # noqa: BLE001
                last = e
                if attempt == 0:
                    time.sleep(0.4)
        return s, None, f"{type(last).__name__}: {str(last)[:120]}"

    out: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        for s, rows, err in pool.map(one, symbols):
            if rows is None:
                meta["errors"][s] = err or "unknown"
                meta["retried"] += 1
                continue
            bars: list[dict] = []
            for r in rows or []:
                try:
                    ct = int(r[6])
                    if ct > now:                                   # 未收盘 ⇒ 丢弃
                        continue
                    bars.append({"t": int(r[0]), "o": float(r[1]), "h": float(r[2]),
                                 "l": float(r[3]), "c": float(r[4]), "v": float(r[5]),
                                 "ct": ct,
                                 # 成交额（币安 klines 第 8 列 quoteAssetVolume）。
                                 # 2026-10-27 加：`magic.py` 的多腿策略要用它算 4h 桶成交额
                                 # （`sum(amount) AS amt4` + `volx` 闸门）。
                                 # `intraday.py` 自己不消费这个字段 —— 加它是**纯增量**，行为不变。
                                 "amt": (float(r[7]) if len(r) > 7 else 0.0)})
                except (IndexError, TypeError, ValueError):
                    continue
            bars.sort(key=lambda b: b["t"])
            if bars:
                out[s] = bars
    meta["n_symbols"] = len(out)
    meta["n_errors"] = len(meta["errors"])
    meta["last_bar_ms"] = max((b[-1]["t"] for b in out.values()), default=0)
    return out, meta


# ───────────────────────── 信号 / 出场（纯函数，可单测）─────────────────────────

def signal_at(bars: list[dict], i: int, layer: dict[str, Any]) -> dict[str, Any]:
    """判 bar i 是否触发（与策略 SQL 逐字同式）。

    返回 `{"hit": bool, "r1": float, "ma": float, "sd": float}`；
    历史不足（`i - bb_w + 1 < 0`，含 `i-1` 越界）⇒ `hit=False` 且 `ok=False`
    —— **不拿 NULL 当"没触发"之外的东西**：这里必须区分"数据不够"与"没信号"。
    """
    bw, k, thr = int(layer["bb_w"]), float(layer["bb_k"]), float(layer["drop_thr"])
    if i < 1 or i - bw + 1 < 0:
        return {"hit": False, "ok": False, "r1": None, "ma": None, "sd": None}
    c_prev = bars[i - 1]["c"]
    r1 = (bars[i]["c"] / c_prev - 1.0) if c_prev else 0.0
    if r1 > -thr:                       # 短路：跌幅不够 ⇒ 不必算布林带（与 SQL 的 AND 等价）
        return {"hit": False, "ok": True, "r1": r1, "ma": None, "sd": None}
    closes = [bars[j]["c"] for j in range(i - bw + 1, i + 1)]
    ma = sum(closes) / bw
    sd = statistics.stdev(closes) if bw > 1 else 0.0        # 样本标准差 = DuckDB stddev_samp
    c = bars[i]["c"]
    hit = (sd > 0) and (c <= ma - k * sd)
    return {"hit": bool(hit), "ok": True, "r1": r1, "ma": ma, "sd": sd}


def judge_exit(ev: dict, bar: dict, layer: dict[str, Any]) -> str | None:
    """判某笔事件在**当前已收盘 bar** 上的离开原因（`sl` / `trail` / `expiry` / None）。

    与回测 `least(t_sl, exit_max) → least(・, t_tr)` 等价：**止损 > 移动止盈 > 到期**。
    `ev["max_high"]` 语义 = "入场 bar 起、到**上一根**为止的最高价"（None = 还没有一根）。
    """
    if bar["t"] < int(ev["entry_bar_ms"]):
        return None
    if bar["l"] <= float(ev["stop_px"]):
        return "sl"
    mh = ev.get("max_high")
    entry = float(ev["entry_px"])
    if mh is not None:
        mh = float(mh)
        if mh >= entry * (1.0 + float(layer["arm"])) and bar["c"] < mh * (1.0 - float(layer["trail"])):
            return "trail"
    if bar["t"] >= int(ev["planned_exit_ms"]):
        return "expiry"
    return None


def roll_max_high(ev: dict, bar: dict) -> float:
    """把当前 bar 的 high 累加进 `max_high`（**判定之后**调用 —— 回测窗口到"前一根"为止）。"""
    prev = ev.get("max_high")
    return float(bar["h"]) if prev is None else max(float(prev), float(bar["h"]))


# ───────────────────────── 事件 id / 顺序 ─────────────────────────

def make_event_id(sig_bar_ms: int, symbol: str, layer: str) -> str:
    return f"{int(sig_bar_ms)}-{symbol}-{layer}"


def make_cid(kind: str, bar_ms: int, symbol: str) -> str:
    """确定性 client order id（≤36 字符、合法字符集）—— 崩溃重跑幂等靠它。"""
    d = datetime.fromtimestamp(int(bar_ms) / 1000, timezone.utc).strftime("%Y%m%d%H%M")
    return f"{kind}{d}-{symbol}"


# ───────────────────────── 账户 / 交易所旁路 ─────────────────────────

def _positions_live(client: UmClient) -> list[dict]:
    try:
        return [p for p in client.position_risk() if float(p.get("positionAmt") or 0) != 0]
    except Exception:                                             # noqa: BLE001
        return []


def _equity_of(client: UmClient) -> dict[str, float]:
    """账户权益 —— **唯一实现在 `account.account_snapshot`**（2026-10-28 收拢）。

    原来这里自己算一遍，与 magic/tick 各写一份；三份实现就是三份"权益读成 0 ⇒ 清仓"的风险。
    现在委托过去：读不到可信权益会抛 `AccountUnavailable`，由调用方转成 `ok=False` 早退。
    """
    from .account import account_snapshot                            # noqa: PLC0415

    return account_snapshot(client)


def _fill_px(client: UmClient, symbol: str, order: dict) -> tuple[float, str]:
    """成交均价 —— **唯一实现在 `executor.fill_price`**（2026-10-28 提上去共享）。

    原先这里自己一份、`executor.execute`（magic/tick 走那条）**一份都没有**
    ⇒ 台账 `orders.price` 恒 NULL、事后无法归因盈亏。
    """
    from .executor import fill_price                             # noqa: PLC0415

    return fill_price(client, symbol, order)


def _order_placed(client: UmClient, *, symbol: str, side: str, qty, cid: str,
                  reduce_only: bool = False) -> dict:
    """下 MARKET 单并回填交易所侧信息（失败抛异常，由调用方隔离）。

    🔴 **数量一律规整成 `Decimal`**（2026-10-24 实测事故）：
    `UmClient.place_order` 的参数校验**拒绝 float**（`UmConfigError: 参数 521.0 是 float`）。
    入场侧的 `qty` 由 `quantize_qty(Decimal(...))` 得来（本来就是 Decimal），没问题；
    但**出场侧的 `qty` 是从台账读回来的**（DuckDB `REAL` ⇒ Python `float`）⇒ 每 5 分钟被拒一次，
    **连续失败 8 小时、仓位一直平不掉**（`事件仓 开1 平0`、`expiry None → None`）。
    ⇒ 在**唯一的下单出口**统一转换，别再指望每个调用点自己记得。
    """
    if not isinstance(qty, Decimal):
        qty = Decimal(str(qty))
    r = client.place_order(symbol=symbol, side=side, order_type="MARKET",
                           new_client_order_id=cid, quantity=qty,
                           reduce_only=True if reduce_only else None)
    raw = r.to_dict() if hasattr(r, "to_dict") else {"order": r}
    return raw.get("order") or {}


# ───────────────────────── 状态机（纯函数：run_round 与回放对拍共用）─────────────────────────

def manage_exits(open_events: list[dict], bars_by_sym: dict[str, list[dict]],
                 cur_bar_ms: int, spec: dict) -> list[dict]:
    """把每笔 open 事件**推进到当前 bar**，返回判定结果（不碰台账、不下单）。

    返回 `[{"ev", "bar", "reason", "max_high", "last_judged_ms"}]`：
      * `reason` 非 None ⇒ 命中出场（`bar` = 命中那根）；
      * 否则只带回新的 `max_high` / `last_judged_ms`（调用方决定是否落库）。

    ## 🔴 为什么必须记 `last_judged_ms`（2026-10-24 回放对拍抓到的真 bug）

    第一版每轮都**从入场 bar 重新遍历**，却用"截至上一轮累积的最高价"去判**早期的 bar** ——
    那等于用未来的高点回头判过去，是**前视**。实测后果：`1000PEPEUSDT` 10-15 那笔在入场那根
    （02:25，close 0.003855）被判成 `trail`，而当时根本没有"此前最高"（真值是 03:20 到期）。
    回放对拍立刻变红（18 条出场差异），单测 S9 钉住它。
    """
    out: list[dict] = []
    for ev in open_events:
        bars = bars_by_sym.get(ev["symbol"])
        if not bars:
            continue
        idx = next((j for j, b in enumerate(bars) if b["t"] == ev["entry_bar_ms"]), None)
        if idx is None:              # 入场 bar 已滑出窗口（窗口短于 hold+1 根，配置问题）
            continue
        mh = ev.get("max_high")
        lj = ev.get("last_judged_ms")
        start = idx
        if lj is not None:
            j0 = next((j for j, b in enumerate(bars) if b["t"] == int(lj)), None)
            if j0 is None:           # 上次判到的那根已滑出窗口 ⇒ 本轮不判（显式告警，不猜）
                out.append({"ev": ev, "bar": None, "reason": None, "max_high": mh,
                            "last_judged_ms": lj, "warn": "last_judged_ms 已滑出窗口"})
                continue
            start = j0 + 1
        layer = spec["layers"][ev["layer"]]
        hit: dict | None = None
        for j in range(start, len(bars)):
            b = bars[j]
            if b["t"] > cur_bar_ms:
                break
            probe = {**ev, "max_high": mh}
            reason = judge_exit(probe, b, layer)
            if reason:
                hit = {"ev": ev, "bar": b, "reason": reason, "max_high": mh,
                       "last_judged_ms": b["t"]}
                break
            mh = roll_max_high(probe, b)
            lj = b["t"]
        if hit:
            out.append(hit)
        elif (mh != ev.get("max_high")) or (lj != ev.get("last_judged_ms")):
            out.append({"ev": ev, "bar": None, "reason": None, "max_high": mh,
                        "last_judged_ms": lj})
    return out


def select_entries(bars_by_sym: dict[str, list[dict]], cur_bar_ms: int, spec: dict,
                   open_events: list[dict], last_exit_ms: dict[str, int]) -> tuple[list, list]:
    """在**当前 bar** 上选出入场候选，并施加「同标的不重叠 / 层封顶 / 总仓上限」。

    返回 `(accepted, skipped)`；`accepted` 已按 `depth_prio` 排序（越跌越先），
    `skipped` 每条带 `skipped` 原因（进报告，不静默丢）。

    ⚠️ 封顶判据只用**已发生的出场时间**（`last_exit_ms`）与当前持仓数 —— 无前视。
    """
    open_syms = {e["symbol"] for e in open_events}
    layer_open = {"majors": sum(1 for e in open_events if e["layer"] == "majors"),
                  "alts": sum(1 for e in open_events if e["layer"] == "alts")}
    cands: list[dict] = []
    for sym, bars in bars_by_sym.items():
        if sym not in spec["layer_of"]:
            continue
        layer_name = spec["layer_of"][sym]
        layer = spec["layers"][layer_name]
        i = next((j for j, b in enumerate(bars) if b["t"] == cur_bar_ms), None)
        if i is None:
            continue
        sig = signal_at(bars, i, layer)
        if not sig["hit"]:
            continue
        if sym in open_syms:                        # 同标的已有仓
            continue
        if cur_bar_ms <= last_exit_ms.get(sym, 0):  # 回测：trig_time > 上一笔 ex_time
            continue
        cands.append({"symbol": sym, "layer": layer_name, "drop_r": float(sig["r1"] or 0),
                      "sig": sig, "bar_ms": cur_bar_ms})
    if spec["depth_prio"]:
        # 🔴 取舍顺序 = **回测 cap 的顺序**：策略 SQL 里是
        #    `row_number() OVER (ORDER BY trig_time, ts_code)` ⇒ 同一根 bar 上多个标的触发时，
        #    按 **symbol 字母序** 占槽，**不是**按跌幅。
        #    `prio = drop_r` 只影响**撮合顺序**（引擎里同刻多笔抢资金），不参与占槽。
        #    2026-10-24 对拍实测：按 drop_r 取舍会选到与回测不同的标的（24/40 条差异）。
        cands.sort(key=lambda c: (c["bar_ms"], c["symbol"]))
    else:
        cands.sort(key=lambda c: (c["bar_ms"], c["symbol"]))
    accepted: list[dict] = []
    skipped: list[dict] = []
    for c in cands:
        layer = spec["layers"][c["layer"]]
        if layer_open[c["layer"]] >= int(layer["cap"]):
            skipped.append({"symbol": c["symbol"], "layer": c["layer"], "skipped": "层并发封顶"})
            continue
        if len(open_events) + len(accepted) >= int(spec["max_positions"]):
            skipped.append({"symbol": c["symbol"], "layer": c["layer"], "skipped": "总仓位上限"})
            continue
        layer_open[c["layer"]] += 1
        accepted.append(c)
    # 占槽之后才按 prio 排**下单顺序**（与引擎撮合优先级同义；不影响谁被拒）
    accepted.sort(key=lambda c: c["drop_r"] if spec["depth_prio"] else c["symbol"])
    return accepted, skipped


# ───────────────────────── 节流口径（共享出口 IP 的已知失效）─────────────────────────

def make_bucket():
    """给 `UmClient` 一个**不采信 IP 级校准**的令牌桶（参数与进程级桶完全一致）。

    ## 为什么（2026-10-24 线上实测，两端都复现）

    `HttpClient._note_usage` 会拿响应头 `X-MBX-USED-WEIGHT-1M` 校准令牌桶
    （`note_server_used`：`extra = 服务端已用 − 本地 60s 累计`，只补不撤）。
    **但那是 IP 级计数**，而本系统两边出口都是共享 IP：

    * 本机 → Clash（机场出口，与他人共享）；
    * 容器 → `host.docker.internal:7890` 的 mihomo（同样是机场节点）。

    ⇒ 服务端说"这个 IP 已用 5000/6000"，我们就得按 5000 节流 —— 而**我们自己每轮只花
    80 weight**（40 只 × klines weight 2）。实测后果（两端一致）：
    **每轮 40 只只有 23~33 只拉到、耗时 115~263s**，其余报 `CryptoBudgetError`
    ⇒ 那十几只当轮"没有行情" ⇒ **静默漏信号**。

    ## 关掉校准后安全吗（逐条对照，别只信一句话）

    1. **限速仍在**：桶速率不变（2400×0.75 = 30 weight/s，突发 180），
       `throttle` 也仍是开的 —— 40 只 weight 80 在容量内，不需要等；
    2. **真正的封禁仍会退避**：429/418/`-1003` 由 `HttpClient._wait_ban` 处理（全局、跨进程），
       校准只是"提前预防"，不是唯一的保护；
    3. **自己的用量仍记账**：`bucket.weight_total` / `X-MBX-USED-WEIGHT-1M` 仍在 `call_log` 里。

    ⚠️ 这是**显式**的局部修法：只作用于 `live_crypto.intraday` 构造的 client，
    **不改**共享模块默认行为（`scripts\\v2\\_cryptosrc.py` 一字未动，日更/回补链路照旧校准）。
    """
    from _cryptosrc import WeightBucket                      # noqa: PLC0415

    class _NoIpCalibration(WeightBucket):
        """同参数桶；唯一差别 = 不把"整个出口 IP 的用量"当成自己的。"""

        def note_server_used(self, used_weight) -> float:     # noqa: D401
            return 0.0

    return _NoIpCalibration()


# ───────────────────────── 一轮 ─────────────────────────

def run_round(*, env: str = "testnet", strategy_path: str | None = None,
              dry_run: bool = False, state: Path | None = None,
              now_ms: int | None = None, bars_override: dict | None = None,
              spec_override: dict | None = None, ledger_obj: Any | None = None,
              client: Any | None = None, reconcile_on: bool = True,
              max_new_entries: int | None = None) -> dict[str, Any]:
    """跑**一轮** 5m 事件引擎。返回结构化结果（人读由 CLI 渲染）。

    `bars_override` / `spec_override` / `ledger_obj` / `client` 只为**测试与回放对拍**注入。
    注入时走的是与生产**同一条代码路径**（只换对象），所以对拍结论才可信。
    """
    t0 = time.time()
    st = Path(state) if state is not None else _state()
    st.mkdir(parents=True, exist_ok=True)
    now = int(now_ms if now_ms is not None else time.time() * 1000)

    prof = (os.environ.get("ADATA_RISK_PROFILE") or "conservative").strip().lower()
    # 唯一落点：from_env + testnet-only 守卫（DEF-20261027-20，三入口同款）
    limits = risk_mod.load_limits_for_trading(env, prof)

    spec = spec_override or load_spec(strategy_path)
    bar_ms = int(spec["bar_ms"])
    exec_on = os.environ.get("ADATA_CRYPTO_EXEC", "off").strip().lower() in (
        "1", "true", "on", "yes")
    out: dict[str, Any] = {
        "ok": True, "env": env, "strategy": spec["name"], "interval": spec["interval"],
        "exec_on": exec_on, "dry_run": dry_run, "risk_profile": prof,
        "limits": {"max_notional": limits.max_notional,
                   "max_gross_ratio": limits.max_gross_ratio,
                   "max_leverage": limits.max_leverage,
                   "max_orders_per_day": limits.max_orders_per_day},
        "bar_ms": bar_ms, "now_ms": now,
    }

    # ① 客户端 + 账户（只读）
    if client is None:
        # `budget_s=300`：一轮要拉 40 只 klines + 对账，缺省 120s 的墙钟预算不够
        # （2026-10-24 线上实测：40 只里 21 只报 CryptoBudgetError）。
        # `bucket=make_bucket()`：共享出口 IP 下不采信 IP 级用量校准（见 `make_bucket` 长注释）。
        client = UmClient(env=env, recv_window_ms=60_000, budget_s=300.0,
                          bucket=make_bucket())
        if not client.has_credentials:
            return {**out, "ok": False, "code": "NO_CREDENTIALS",
                    "message": "缺 BINANCE_API_KEY/SECRET（只从环境变量读）"}
        try:
            out["time_sync"] = {"offset_ms": round(client.sync_time().offset_ms, 1)}
        except Exception as e:                                    # noqa: BLE001
            out["time_sync"] = {"error": f"{type(e).__name__}: {str(e)[:120]}"}
    acct = _equity_of(client)
    out["account"] = acct
    led = ledger_obj or led_mod.Ledger(st / "ledger.duckdb")
    led.snapshot_account(equity=acct["equity"], wallet=acct["wallet"],
                         available=acct["available"], unrealized=acct["unrealized"],
                         margin_used=acct["margin_used"],
                         positions=[{"symbol": p.get("symbol"), "amt": p.get("positionAmt"),
                                     "entry_price": p.get("entryPrice"),
                                     "mark_price": p.get("markPrice"),
                                     "unrealized": p.get("unRealizedProfit"),
                                     "leverage": p.get("leverage"),
                                     "margin": p.get("positionInitialMargin")}
                                    for p in _positions_live(client)])

    # ② 行情（只取已收盘 bar）
    #
    # 🔴 **快路径**（2026-10-24）：调度器每 60 秒敲一次门，但一根 5m bar 只该处理一次。
    #    按墙上时钟先算"该处理哪根 bar"，若已处理过就直接返回 —— **不拉行情**。
    #    没有这条的话，调度器 5 倍频率地拉 40 只标的（= 57,600 请求/天，纯浪费额度）。
    stamp = st / "intraday_last_bar"
    if bars_override is None and not dry_run:
        expected = (now // bar_ms) * bar_ms - bar_ms
        last_done0 = 0
        try:
            last_done0 = int((stamp.read_text(encoding="utf-8").strip() or 0))
        except (OSError, ValueError):
            pass
        if last_done0 >= expected:
            return {**out, "skipped": True,
                    "reason": f"bar {_iso(expected)} 已处理（快路径，未拉行情）",
                    "cur_bar_ms": expected, "seconds": round(time.time() - t0, 2)}
    if bars_override is not None:
        bars_by_sym = bars_override
        bars_meta = {"interval": spec["interval"], "override": True,
                     "last_bar_ms": max((b[-1]["t"] for b in bars_by_sym.values()
                                         if b), default=0)}
    else:
        bars_by_sym, bars_meta = fetch_bars(client, spec["symbols"], spec["interval"],
                                            limit=260, now_ms=now)
    out["bars"] = bars_meta
    if not bars_by_sym:
        return {**out, "ok": False, "code": "NO_BARS", "message": "一根可用 5m bar 都拿不到"}
    cur_bar_ms = int(bars_meta["last_bar_ms"])

    # ③ 幂等闸：同一根 bar 只处理一次（`<state>/intraday_last_bar`）
    last_done = 0
    try:
        last_done = int((stamp.read_text(encoding="utf-8").strip() or 0))
    except (OSError, ValueError):
        pass
    if (not dry_run) and last_done >= cur_bar_ms:
        return {**out, "skipped": True, "reason": f"bar {_iso(cur_bar_ms)} 已处理",
                "cur_bar_ms": cur_bar_ms, "seconds": round(time.time() - t0, 2)}
    out["cur_bar"] = {"open_ms": cur_bar_ms, "iso": _iso(cur_bar_ms)}

    # ④ 出场管理（先出场、后入场 —— 与回测"同标的不重叠"的时序一致）
    exits: list[dict] = []
    for p in manage_exits(led.open_events(), bars_by_sym, cur_bar_ms, spec):
        ev, b, reason = p["ev"], p["bar"], p["reason"]
        if reason is None:                     # 只是"最高价又涨了 / 又判了一根"
            upd: dict = {}
            if p["max_high"] != ev.get("max_high"):
                upd["max_high"] = p["max_high"]
            if p.get("last_judged_ms") != ev.get("last_judged_ms"):
                upd["last_judged_ms"] = p["last_judged_ms"]
            if upd:
                led.update_event(ev["event_id"], **upd)
            continue
        sym = ev["symbol"]
        fills_px, px_src = 0.0, ""
        exit_oid = None
        if exec_on and not dry_run:
            cid = make_cid("x", b["t"], sym)
            try:
                led.record_intent(cid, sym, "SELL", float(ev["qty"]), reduce_only=True)
                o = _order_placed(client, symbol=sym, side="SELL",
                                  qty=ev["qty"], cid=cid, reduce_only=True)
                exit_oid = o.get("orderId")
                led.record_order_result(cid, exit_oid, str(o.get("status") or "UNKNOWN"),
                                        {"order": o})
                fills_px, px_src = _fill_px(client, sym, o)
            except Exception as e:                        # noqa: BLE001
                led.record_order_result(cid, None, "ERROR",
                                        {"error": f"{type(e).__name__}: {e}"})
                exits.append({"symbol": sym, "event_id": ev["event_id"],
                              "reason": reason, "error": f"{type(e).__name__}: {str(e)[:160]}"})
                continue
        if not fills_px:
            fills_px = float(b["c"])
            px_src = px_src or "bar.close(dry)"
        pnl = (fills_px - float(ev["entry_px"])) * float(ev["qty"])
        led.close_event(ev["event_id"], exit_ts=_iso(b["t"]), exit_bar_ms=b["t"],
                        exit_px=fills_px, exit_reason=reason, pnl=pnl,
                        exit_order_id=exit_oid)
        exits.append({"symbol": sym, "layer": ev["layer"], "reason": reason,
                      "exit_px": fills_px, "pnl": round(pnl, 4),
                      "entry_px": float(ev["entry_px"]), "px_source": px_src,
                      "bar": _iso(b["t"]), "dry_run": bool(dry_run or not exec_on)})
    out["exits"] = exits

    # ⑤ 入场（信号 → 封顶 → 风控 → 下单）
    opens = led.open_events()
    last_exit_ms: dict[str, int] = {}
    for e in led.events(limit=5000):
        if e.get("exit_bar_ms"):
            last_exit_ms[e["symbol"]] = max(last_exit_ms.get(e["symbol"], 0),
                                            int(e["exit_bar_ms"]))
    accepted, skipped = select_entries(bars_by_sym, cur_bar_ms, spec, opens, last_exit_ms)
    entries: list[dict] = list(skipped)

    gross = sum(abs(float(p.get("positionAmt") or 0) * float(p.get("markPrice") or 0))
                for p in _positions_live(client))
    day_start = led.day_start_equity(_utc_date(now)) or 0.0
    n_orders_today = led.orders_today(_utc_date(now))
    allowed = frozenset(spec["symbols"])
    n_new = 0
    # 🔴 两个权益口径**必须分开**（DEF-20261031-02，与 `executor.execute` 逐字同义）：
    #    · `real_equity` = 真实权益 ⇒ 日亏急停基准（账户级风险）；
    #    · `sizing_eq`   = 收口后的**下单基数** ⇒ 只用于仓位规模。
    #    旧代码 AccountState 里塞的是原始权益、下注却用 sizing ⇒ 两侧口径不同源，
    #    cap 一旦小于真实权益就恒定假急停（intraday 引擎当前没在跑，但形态同款）。
    real_equity = float(acct["equity"])
    sizing_eq = risk_mod.sizing_equity(real_equity, limits)
    # 🔴 轮级闸（DEF-20261027-17）：与 `executor.execute` 同一份实现、同一份语义。
    #    旧实现每候选重建 `AccountState` 再手工 `gross += notional` —— 与 executor 的
    #    "轮初拍一次不推进"正好是同一件事的两套写法，任一漏改就是静默不一致。
    gate = risk_mod.RoundGate(
        limits=limits,
        state=risk_mod.AccountState(equity=sizing_eq, real_equity=real_equity,
                                   gross_notional=gross,
                                   day_start_equity=day_start,
                                   orders_today=n_orders_today, allowed_symbols=allowed))
    for c in accepted:
        layer = spec["layers"][c["layer"]]
        if max_new_entries is not None and n_new >= max_new_entries:
            entries.append({"symbol": c["symbol"], "skipped": "本轮新开上限"})
            continue
        notional = sizing_eq * float(layer["weight"])
        price = float(bars_by_sym[c["symbol"]][-1]["c"])
        intent = risk_mod.OrderIntent(symbol=c["symbol"], side="BUY", notional=notional,
                                      reduce_only=False, leverage=float(layer["lev"]))
        d = gate.consider(intent)
        if not d.ok:
            led.record_risk(d.code, c["symbol"], "BUY", notional,
                            {"reason": d.reason, "snapshot": d.snapshot})
            entries.append({"symbol": c["symbol"], "layer": c["layer"],
                            "rejected": d.code, "reason": d.reason})
            continue
        event_id = make_event_id(c["bar_ms"], c["symbol"], c["layer"])
        cid = make_cid("i", c["bar_ms"], c["symbol"])
        info = client.symbol_info(c["symbol"])
        qty = quantize_qty(Decimal(str(notional / price)), info)
        if qty is None:
            entries.append({"symbol": c["symbol"], "skipped": "数量量化后为 0"})
            continue
        try:
            if qty * Decimal(str(price)) < min_notional(info):
                entries.append({"symbol": c["symbol"], "skipped": "低于 MIN_NOTIONAL"})
                continue
        except Exception:                                         # noqa: BLE001
            pass
        entry_bar_ms = c["bar_ms"] + bar_ms
        planned_exit_ms = entry_bar_ms + int(layer["hold_bars"] - 1) * bar_ms
        rec = {"event_id": event_id, "symbol": c["symbol"], "layer": c["layer"],
               "entry_ts": _iso(entry_bar_ms), "entry_px": price, "qty": float(qty),
               "notional": notional, "leverage": float(layer["lev"]),
               "stop_px": price * (1.0 - float(layer["sl"])),
               "arm_px": price * (1.0 + float(layer["arm"])),
               "trail_px": float(layer["trail"]), "max_high": None,
               "entry_bar_ms": entry_bar_ms, "planned_exit_ms": planned_exit_ms,
               "hold_bars": int(layer["hold_bars"]), "status": "open",
               "meta": {"sig_bar_ms": c["bar_ms"], "drop_r": c["drop_r"],
                        "bb": {"ma": c["sig"]["ma"], "sd": c["sig"]["sd"]},
                        "px_source": "bar.close" if (dry_run or not exec_on) else "pending"}}
        placed = {"symbol": c["symbol"], "layer": c["layer"], "qty": float(qty),
                  "notional": round(notional, 2), "leverage": float(layer["lev"]),
                  "event_id": event_id, "dry_run": bool(dry_run or not exec_on)}
        if exec_on and not dry_run:
            try:
                client.set_leverage(c["symbol"], int(round(float(layer["lev"]))))
                led.record_intent(cid, c["symbol"], "BUY", float(qty))
                o = _order_placed(client, symbol=c["symbol"], side="BUY", qty=qty, cid=cid)
                led.record_order_result(cid, o.get("orderId"), str(o.get("status") or "UNKNOWN"),
                                        {"order": o})
                px_fill, px_src = _fill_px(client, c["symbol"], o)
                if not px_fill:
                    px_fill, px_src = price, "bar.close(fallback)"
                rec.update({"entry_px": px_fill, "stop_px": px_fill * (1.0 - float(layer["sl"])),
                            "arm_px": px_fill * (1.0 + float(layer["arm"])),
                            "entry_order_id": o.get("orderId")})
                rec["meta"]["px_source"] = px_src
                placed.update({"entry_px": px_fill, "exch_order_id": o.get("orderId"),
                               "status": str(o.get("status") or "UNKNOWN")})
            except Exception as e:                                # noqa: BLE001
                led.record_order_result(cid, None, "ERROR", {"error": f"{type(e).__name__}: {e}"})
                entries.append({"symbol": c["symbol"], "error": f"{type(e).__name__}: {str(e)[:160]}"})
                continue
        else:
            rec["meta"]["px_source"] = "bar.close(dry)"
        led.open_event(rec)
        opens.append(rec)
        n_new += 1
        # 敞口推进已由 `gate.consider()` 承担（DEF-20261027-17：轮内累计的**唯一落点**）
        entries.append(placed)
    out["entries"] = entries

    # ⑥ 快照 / 运行记录 / 对账
    if not dry_run:
        stamp.write_text(str(cur_bar_ms), encoding="utf-8")
    try:
        led.record_run(date=_utc_date(now),
                       strategy=f"{spec['name']}({spec['interval']})",
                       verdict="OK" if not [e for e in entries if e.get("error") or e.get("rejected")]
                       else "ATTENTION",
                       summary={"entries": len([e for e in entries if "event_id" in e]),
                                "exits": len(exits), "n_open": len(opens),
                                "risk_profile": prof, "dry_run": bool(dry_run or not exec_on)},
                       seconds=time.time() - t0)
    except Exception:                                             # noqa: BLE001
        pass
    out["events"] = led.event_summary()
    if reconcile_on and not dry_run:
        try:
            out["reconcile"] = _reconcile(
                client, led, spec, env=env,
                symbols=sorted({c["symbol"] for c in accepted}))
        except Exception as e:                                    # noqa: BLE001
            out["reconcile"] = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
    out["seconds"] = round(time.time() - t0, 2)
    return out


def _reconcile(client: UmClient, led, spec: dict, *, env: str,
               symbols: list[str] | None = None, engine: str = "intraday") -> dict:
    """本地台账 vs 交易所（**口径与 `tick.py` 一致**，别自己另发明一套）。

    三条独立价值（2026-10-23 定，见 `tick.py` 注释）：orders/trades = 过程账（真对账）；
    positions = 派生量（本地按 fills 聚合、均价取交易所）；equity = 结果量（本轮读数自检）。

    ⚠️ 只对**有仓位的标的 + 本轮下过单的标的**做 `sync_fills`（不是全 40 只）——
    否则每轮多 40 个 userTrades 请求（约 40s），在 5 分钟节拍里纯属浪费额度。
    """
    from .tick import sync_fills

    syms = sorted({*(symbols or []), *(e["symbol"] for e in led.open_events())})
    # 🔴 **本地侧必须套同一个时间窗**（2026-10-24 实测 bug）：
    #    `fetch_exchange_truth(trades_days=2)` 只拉交易所**最近 2 天**的成交，
    #    而 `led.fills_since()` 不带参数 = **全部历史** ⇒ 超过 2 天的本地记录
    #    全被对账器判成 `MISSING_ORDER（交易所没有）` ⇒ `zero_anomaly=False`
    #    ⇒ **H5 永远红 ⇒ 容器永远 unhealthy**。
    #    ⚠️ `positions` 仍用**全历史**聚合（持仓是累计量），只有 orders/trades 套窗口。
    _win = reconcile_window_since(2)   # 单一定义点：本地与交易所**必须**套同一个窗
    # 🔴 **第二个同源 bug（同轮实测）**：`fetch_exchange_truth` 不传 `symbols` 时，它只查
    #    **"当前有挂单 + 当前有持仓"** 的标的 —— 已平仓的标的（如 BTC）**压根不查它的成交**
    #    ⇒ 本地那几笔成交必然报 `MISSING_ORDER`（实测 8 条里 8 条都是这种）。
    #    ⇒ 必须把"**窗口内本地有成交的标的**"一并传进去。
    _win_syms = {f["symbol"] for f in led.fills_since(since_ts=_win) if f.get("symbol")}
    _all_syms = sorted(set(syms) | _win_syms)
    sync: dict = {"symbols": len(_all_syms), "fetched": 0, "added": 0}
    if _all_syms:
        try:
            sync = sync_fills(client, led, _all_syms, days=2)
        except Exception as e:                                    # noqa: BLE001
            sync = {"error": f"{type(e).__name__}: {str(e)[:120]}"}
    truth = rec_mod.fetch_exchange_truth(client, symbols=_all_syms or None, trades_days=2)
    pos_local: dict[str, float] = {}
    for f in led.fills_since():
        sign = 1.0 if str(f.get("side") or "").upper() == "BUY" else -1.0
        pos_local[f["symbol"]] = pos_local.get(f["symbol"], 0.0) + sign * float(f.get("qty") or 0)
    exch_pos = {p.get("symbol"): p for p in (truth.get("positions") or [])}
    local_positions = [{"symbol": s, "positionAmt": q,
                        "entryPrice": (exch_pos.get(s) or {}).get("entryPrice"),
                        "markPrice": (exch_pos.get(s) or {}).get("markPrice")}
                       for s, q in pos_local.items() if abs(q) > 1e-12]
    local = {"orders": led.recent_orders(since_ts=_win),
             "trades": led.fills_since(since_ts=_win),
             "positions": local_positions, "equity": dict(truth.get("account") or {})}
    report = rec_mod.reconcile(local, truth, env=env)
    payload = report.to_dict() if hasattr(report, "to_dict") else dict(report)
    zero = bool(payload.get("zero_anomaly"))
    n_anom = payload.get("n_anomalies")
    if n_anom is None:
        n_anom = len(payload.get("anomalies") or [])
    led.record_reconcile(zero_anomaly=zero, verdict=str(payload.get("verdict")),
                         n_anomalies=int(n_anom), detail=payload)
    # 🔴 `live_core.health` 的 **H5** 判的就是这个文件（不是台账表）：
    #    只写表不写文件 ⇒ 容器永远 `unhealthy`（2026-10-24 实测踩到：
    #    `✗ H5 尚未跑过对账：/state/reconcile.json`）。口径与 `tick.py` 同形。
    try:
        rec_file = led.path.parent / "reconcile.json"
        tmp = rec_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"zero_anomaly": zero, "verdict": payload.get("verdict"),
                                   "n_anomalies": int(n_anom),
                                   "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                   "env": env, "engine": str(engine)}, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, rec_file)
    except OSError as e:                                        # noqa: BLE001
        sync["reconcile_json_error"] = f"{type(e).__name__}: {e}"
    return {"verdict": payload.get("verdict"), "zero_anomaly": zero,
            "n_anomalies": int(n_anom), "fills_sync": sync}


# ───────────────────────── CLI ─────────────────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="live_crypto.intraday",
                                 description="5m 事件策略实盘引擎（一轮 = 一根已收盘 5m bar）")
    ap.add_argument("--env", default=os.environ.get("BINANCE_ENV", "testnet"),
                    choices=["testnet", "live"])
    # 🔴 缺省**不读 env**：`load_spec(None)` 自己按「指针 > env > 缺省」解析；
    #    在这里读 env 会让它变成"显式参数"，把活跃指针架空（2026-10-28 验收 D2）。
    ap.add_argument("--strategy", default=None,
                    help="显式策略路径（缺省按 活跃指针 > ADATA_CRYPTO_STRATEGY_FILE > 内置缺省）")
    ap.add_argument("--state", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-reconcile", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--show-spec", action="store_true", help="只打印解析出的策略参数后退出")
    a = ap.parse_args(argv)

    if a.show_spec:
        spec = load_spec(a.strategy)
        slim = {k: v for k, v in spec.items() if k != "params"}
        print(json.dumps(slim, ensure_ascii=False, indent=2))
        return 0
    try:
        res = run_round(env=a.env, strategy_path=a.strategy, dry_run=a.dry_run,
                        state=Path(a.state) if a.state else None,
                        reconcile_on=not a.no_reconcile)
    except RuntimeError as e:                    # guard_profile 等 fail-closed
        if a.json:
            print(json.dumps({"schema": 1, "ok": False,
                              "error": {"code": "REJECTED", "message": str(e)}},
                             ensure_ascii=False))
        else:
            print(f"[rejected] {e}", file=sys.stderr)
        return 1
    except Exception as e:                                        # noqa: BLE001
        if a.json:
            print(json.dumps({"schema": 1, "ok": False,
                              "error": {"code": "error",
                                        "message": f"{type(e).__name__}: {e}"}},
                             ensure_ascii=False))
        else:
            print(f"[error] {type(e).__name__}: {e}", file=sys.stderr)
        return 3
    if a.json:
        print(json.dumps({"schema": 1, **res}, ensure_ascii=False, default=str))
        return 0 if res.get("ok", True) else 1
    if res.get("skipped"):
        print(f"[skip] {res.get('reason')}")
        return 0
    acct = res.get("account") or {}
    print(f"=== {res['strategy']} {res['interval']} · bar {res.get('cur_bar', {}).get('iso')} "
          f"· env={res['env']} · profile={res['risk_profile']} "
          f"· exec={'on' if res['exec_on'] else 'off'}{'·dry' if res['dry_run'] else ''} ===")
    print(f"权益 {acct.get('equity')}  可用 {acct.get('available')}  "
          f"保证金占用 {acct.get('margin_used')}")
    print(f"行情 {res['bars'].get('n_symbols')}/{len(load_spec(a.strategy)['symbols'])} 只到位"
          f"（错误 {res['bars'].get('n_errors', 0)}）")
    for e in res.get("exits") or []:
        if e.get("error"):
            # 🔴 **平仓失败必须显式打出来**（2026-10-24 实测教训）：原先这行只打
            #    `{reason} {entry_px} → {exit_px} pnl=`，而异常分支没有那些字段 ⇒
            #    日志永远显示 `expiry None → None pnl=None`，看起来像"没到期待平"，
            #    实际是**下单被拒**（`qty` 是 float）已连错 8 小时。
            print(f"  出场失败 {e.get('symbol'):14s} {e.get('reason'):6s} {e.get('error')}")
            continue
        print(f"  出场 {e.get('symbol'):14s} {e.get('reason'):6s} "
              f"{e.get('entry_px')} → {e.get('exit_px')}  pnl={e.get('pnl')}")
    for e in res.get("entries") or []:
        if e.get("skipped") or e.get("rejected") or e.get("error"):
            print(f"  跳过 {e.get('symbol'):14s} {e.get('skipped') or e.get('rejected') or e.get('error')}")
        else:
            print(f"  开仓 {e.get('symbol'):14s} {e.get('layer'):6s} qty={e.get('qty')} "
                  f"名义={e.get('notional')} {e.get('leverage')}x")
    ev = res.get("events") or {}
    print(f"事件仓 开{ev.get('n_open')} 平{ev.get('n_closed')} 累计pnl={ev.get('pnl_closed')}")
    if res.get("reconcile"):
        r = res["reconcile"]
        print(f"对账 {r.get('verdict')}({r.get('n_anomalies')})")
    print(f"用时 {res.get('seconds')}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
