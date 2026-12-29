# -*- coding: utf-8 -*-
r"""executor.py —— 加密实盘的**执行层**：目标权重 → 风控 → 下单 → 台账。

## 职责边界（别把它写成策略）

| 归这里 | 不归这里 |
|:--|:--|
| 目标权重 → 差额 → 订单 | 怎么算目标权重（策略的事，`live_crypto/tick.py` 决定来源） |
| 每笔过 `risk.evaluate` 闸门 | 风控规则本身（`risk.py`，纯函数，30 例自测） |
| 下单 / 撤单 / 幂等 / 台账 | 交易所协议（`binance_um.py`，149 例自测） |
| 失败隔离（一笔失败不拖垮整轮） | 对账（`reconcile.py`，纯函数） |

## 五条硬口径（每条都有实测依据，别改）

1. **只做 MARKET + reduceOnly**：日频调仓不需要挂单排队；`reduceOnly` 保证平仓单绝不会
   反手开新仓（币安在单向持仓下会拒多余减仓量，`-2022`）。
2. **cid 由我们给**：`<UTC日期>-<symbol>-<序号>`（≤36 字符，合法字符集），
   **不用它当长期幂等键** —— 官方只保证"未结束订单内唯一"（2026-10-23 查证）。
   真正的幂等靠 `place_order` 内部"先回查再决定"。
3. **数量必须量化到 `stepSize`**、名义额必须 ≥ `MIN_NOTIONAL`（testnet 实测 50 USDT）；
   不满足就**不发单**（发出去也是 `-4164`，白烧拒单额度）。
4. **每笔都先判风控**：拒了就写 `risk_events` 进台账，**不静默跳过**。
5. **失败隔离**：单个标的失败只记 `verdict`，继续下一个 —— 一轮里一半仓位建上比全军覆没强。

## 本版**刻意不做**（诚实登记，别当成已实现）

* 挂单撤改 / 追单（只下 MARKET，瞬间成交或立即拒）；`PARTIALLY_FILLED` 已在**轮内**按
  `executedQty` 推进持仓/槽位（W83 F9，2026-12-29），剩余量下一轮按真实持仓重算差额 —
  不做自动重发/追单；
* 反向开仓（先平后开分两笔，由调用方给两条权重）；
* HEDGE 双向持仓（只支持单向 `positionSide=BOTH`）。
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import risk as risk_mod


@dataclass
class ExecResult:
    """一轮执行的结果（进台账 + 报告）。"""

    placed: list[dict] = field(default_factory=list)      # 成功下的单
    rejected: list[dict] = field(default_factory=list)    # 风控/过滤器拒掉的
    failed: list[dict] = field(default_factory=list)      # 下单异常
    skipped: list[dict] = field(default_factory=list)     # 无需动作（已在目标附近）
    lev_errors: list[str] = field(default_factory=list)   # 杠杆设置失败（D3；不静默吞）
    #: 保证金模式设置/回读失败（2026-11-02 P4，缺陷单 20261102-01）—— 与 `lev_errors` 同款：
    #: **不阻断整轮**，但被判定"不是逐仓"的标的**逐单拒**（`MARGIN_MODE`），且这里留痕。
    margin_errors: list[str] = field(default_factory=list)
    #: **本轮有标的被判"非逐仓"**（2026-11-02 P4）。`True` ⇒ 这些标的的单全被拒，
    #: 且调用方应把整轮标成**失败**（缺陷单 20261102-01 验收项②：全仓账户下单必须 rc≠0）。
    margin_blocked: bool = False
    #: 🔴 **强平观测**（2026-11-04）：`account.liq_observations()` 的逐标的读数 + `risk.liq_watch()`
    #: 的汇总（距强平距离 / 阈值 / 读不到几个 / 是否触发账户级缓冲告警）。
    #: **只是观测**：`rejected` 里永远不会因为它多一条（读不到强平价不拒单）。
    liq: dict = field(default_factory=dict)
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.failed

    def summary(self) -> dict:
        d = {"placed": len(self.placed), "rejected": len(self.rejected),
             "failed": len(self.failed), "skipped": len(self.skipped),
             "seconds": round(self.seconds, 2)}
        # 🔴 拒单**原因**必须进摘要（DEF-20261031-02，2026-10-31 补）：
        #    旧摘要只有 `rejected: 4`，查"为什么没下单"要兜三步
        #    （selfcheck → magic_rounds → risk_events）—— 而这次事故的答案就在 code 里。
        #    4 条腿全被同一条假急停拒 => 这里直接看得见 `DAILY_LOSS_HALT: 4`。
        codes: dict[str, int] = {}
        for r in self.rejected:
            k = str(r.get("code") or "UNKNOWN")
            codes[k] = codes.get(k, 0) + 1
        if codes:
            d["rejected_codes"] = dict(sorted(codes.items(), key=lambda kv: -kv[1]))
        # 🔴 失败码**单独一格**（DEF-20261115-03，2026-12-01）：`rejected` = 下单前被
        #    风控/过滤器挡住（本地判据）；`failed` = 发出去了（或发之前就确定发不出去）
        #    但没成功（交易所 `-4005` / 异常）—— 两者混一格会让"为什么没成交"又回到靠猜。
        fcodes: dict[str, int] = {}
        for r in self.failed:
            k = str(r.get("code") or "UNKNOWN")
            fcodes[k] = fcodes.get(k, 0) + 1
        if fcodes:
            d["failed_codes"] = dict(sorted(fcodes.items(), key=lambda kv: -kv[1]))
        # 「持有但没有任何目标」的标的数（DEF-20261027-22）：>0 说明本轮**看不清**这些仓位，
        # 是数据/策略异常的信号，**必须能被判据看见**（不是 quietly skip）。
        nt = sum(1 for s in self.skipped if s.get("reason") == "no_target")
        if nt:
            d["no_target"] = nt
        if self.lev_errors:
            d["lev_errors"] = len(self.lev_errors)
        if self.margin_errors:
            d["margin_errors"] = len(self.margin_errors)
        return d


def _dec(x: Any) -> Decimal | None:
    try:
        return Decimal(str(x))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _filters(symbol_info: dict) -> dict[str, dict]:
    """把 `exchangeInfo.filters` 归一成 `{filterType: 该过滤器}`。

    🔴 2026-10-23 实测踩过：币安给的 `filters` 是**列表**
    `[{"filterType":"PRICE_FILTER",...},{"filterType":"LOT_SIZE",...},...]`，
    当 dict 用会 `AttributeError: 'list' object has no attribute 'get'`。
    """
    raw = (symbol_info or {}).get("filters") or []
    if isinstance(raw, dict):
        return raw
    return {f.get("filterType"): f for f in raw if isinstance(f, dict)}


def fill_price(client, symbol: str, order: dict) -> tuple[float, str]:
    """成交均价：订单响应 `avgPrice` → 查单 → 最新价（**来源如实返回，不静默猜**）。

    🔴 **唯一实现**（2026-10-28 从 `intraday._fill_px` 提上来）：
    magic / tick 走 `execute()`、intraday 走自己那条，两条都必须记成交价——
    没有价格，台账就无法归因盈亏（老板要看超额数）。
    市价单的 `avgPrice` 常回 `"0.00"`，所以要往下回落。
    """
    try:
        v = float(order.get("avgPrice") or 0)
        if v > 0:
            return v, "avgPrice"
    except (TypeError, ValueError):
        pass
    oid = order.get("orderId")
    if oid:
        try:
            q = client.query_order(symbol, order_id=int(oid))
            v = float(q.get("avgPrice") or 0)
            if v > 0:
                return v, "query_order.avgPrice"
        except Exception:                                    # noqa: BLE001
            pass
    try:
        j = client._request("GET", "/fapi/v1/ticker/price",          # noqa: SLF001
                            [("symbol", symbol)])
        return float(j.get("price") or 0), "ticker.price"
    except Exception:                                        # noqa: BLE001
        return 0.0, "unknown"


def quantize_qty(qty: Decimal, symbol_info: dict, *, is_market: bool = True) -> Decimal | None:
    """把数量量化到 `stepSize`；≤0 或不可量化 ⇒ None（**不许瞎发**）。

    🔴 DEF-20261115-03（2026-12-01）：**市价单还要受 `MARKET_LOT_SIZE` 约束**。
    病灶：旧实现只看 `LOT_SIZE`（1000BONKUSDT 的 maxQty = 10,000,000），而市价单真正生效的是
    `MARKET_LOT_SIZE.maxQty = 100,000` ⇒ 293,493 张本地判"合法"、交易所 `-4005
    QTY_GREATER_THAN_MAX_QTY` 拒单，轮次只记 failed=1。现在市价单取两者的**交集**（更严）：
    step 用 `LOT_SIZE` 的（交易所按它校验倍数），min/max 取交集；越界 ⇒ **None（不发）**。
    """
    filt = _filters(symbol_info)
    lot = filt.get("LOT_SIZE") or filt.get("MARKET_LOT_SIZE") or {}
    mlot = filt.get("MARKET_LOT_SIZE") or {}
    if is_market and mlot:
        # step 仍以 LOT_SIZE 为准（缺失时用 MARKET 的）；min 取大、max 取小 = 交集
        step = _dec(lot.get("stepSize") or mlot.get("stepSize") or "0.001")
        mn = max([v for v in (_dec(lot.get("minQty") or "0"),
                              _dec(mlot.get("minQty") or "0")) if v is not None] or [Decimal(0)])
        _mx = [v for v in (_dec(lot.get("maxQty") or "0") if lot.get("maxQty") else None,
                           _dec(mlot.get("maxQty") or "0") if mlot.get("maxQty") else None)
               if v is not None and v > 0]
        mx = min(_mx) if _mx else None
    else:
        step = _dec(lot.get("stepSize") or filt.get("stepSize") or "0.001")
        mn = _dec(lot.get("minQty") or "0")
        mx = _dec(lot.get("maxQty") or "0") if lot.get("maxQty") else None
        mx = mx if (mx is not None and mx > 0) else None
    step = _dec(lot.get("stepSize") or filt.get("stepSize") or "0.001")
    if not step or step <= 0:
        return None
    try:
        n = (qty / step).to_integral_value(rounding="ROUND_DOWN")
    except (InvalidOperation, TypeError):
        return None
    out = n * step
    if out <= 0 or (mn is not None and out < mn):
        return None
    if mx is not None and out > mx:
        # fail-closed：越过 maxQty（市价单 = MARKET_LOT_SIZE 的那条）**不发**，而不是发出去被 -4005 拒
        return None
    return out


def min_notional(symbol_info: dict) -> Decimal:
    """该合约的最小名义额（缺省 50 USDT，testnet/live 实测都是 50）。"""
    filt = _filters(symbol_info)
    for k in ("MIN_NOTIONAL", "NOTIONAL", "minNotional"):
        if k in filt:
            v = filt[k]
            return _dec(v.get("notional") or v.get("minNotional")
                        if isinstance(v, dict) else v) or Decimal("50")
    return Decimal("50")


def min_open_qty(symbol_info: dict, px: float) -> Decimal | None:
    """**最小开仓数量**（W71 Q5 / G1 `_feasible` 同式）：
    `max(ceil(minQty/step)*step, ceil(MIN_NOTIONAL/px/step)*step)`。

    G1 用它在**决策层**对固定阈值 N=45 做过滤；live 执行层（`ADATA_LIVE_SLOT_PRECHECK=1`）
    再按**当前决策实际槽名义**重算 `3 × min_open_qty × px` 门槛（`execute` 里用）。
    拿不到合法 step/px ⇒ None（调用方跳过该预检并留痕，不猜）。
    """
    try:
        px_d = Decimal(str(px))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if px_d <= 0:
        return None
    filt = _filters(symbol_info)
    lot = filt.get("LOT_SIZE") or filt.get("MARKET_LOT_SIZE") or {}
    mlot = filt.get("MARKET_LOT_SIZE") or {}
    step = _dec(lot.get("stepSize") or mlot.get("stepSize") or filt.get("stepSize") or "0.001")
    if not step or step <= 0:
        return None
    mins = [v for v in (_dec(lot.get("minQty") or "0"),
                        _dec(mlot.get("minQty") or "0")) if v is not None]
    mn = max(mins) if mins else Decimal(0)
    mn_not = min_notional(symbol_info)
    try:
        q1 = (mn / step).to_integral_value(rounding="ROUND_CEILING") * step
        q2 = (mn_not / px_d / step).to_integral_value(rounding="ROUND_CEILING") * step
    except (InvalidOperation, TypeError):
        return None
    out = max(q1, q2)
    return out if out > 0 else None


def build_client_order_id(utc_date: str, symbol: str, seq: int,
                          tag: str | None = None) -> str:
    """`<YYYYMMDD>-<SYMBOL>[-<tag>]-<seq>`（≤36 字符、只含 `[A-Za-z0-9_-]`）。

    🔴 `tag` = **本轮标识**（DEF-20261027-23，2026-10-27 加）：没有它时 cid 只由
    `(UTC 日期, 标的, 轮内序号)` 决定，而序号**每轮重置** ⇒ magic 每 5 分钟一轮，
    同一天里"两轮第一个动的是同一只"就会产出**完全相同的 cid** ⇒
    台账 `record_intent` 静默 return（新单不落库）、`record_order_result` 按 cid 覆盖
    ⇒ **N 笔压成 1 行**、`orders_today` 少算、单日笔数闸失效。
    加 6 位 `HHMMSS` 后，同一轮内仍确定性、跨轮唯一，且人眼可读。
    """
    core = f"{utc_date}-{symbol}"
    if tag:
        return f"{core}-{tag}-{seq}"
    return f"{core}-{seq}"


#: 本系统 cid 的形状（= `build_client_order_id` 的**唯一产物形态**，含/不含 tag 两种历史写法）：
#:   `<YYYYMMDD>-<SYMBOL>[-<HHMMSS>]-<seq>`
#: 用途：把**外部/手工/测试单**从"本系统业务动作"口径里剔出去（DEF-20261113-12）。
#: 🔴 不许在消费点另写一套正则 —— 台账兜底（`selfcheck._idle_ext_last_ms`）只认这一份。
SYSTEM_CID_PATTERN = r"^[0-9]{8}-[A-Z0-9]+(-[0-9]{6})?-[0-9]+$"
SYSTEM_CID_RE = re.compile(SYSTEM_CID_PATTERN)


def is_system_cid(cid: Any) -> bool:
    """该 `client_order_id` 是不是本系统产出的（`None`/空/外部前缀 ⇒ False）。

    实测反例（2026-11-13 那 6 笔外部手工单）：`2026-11-13-BTCUSDT-040523A-1`
    —— 第一段只有 4 位数字，永远不匹配本形状；本系统的是 `20261106-STXUSDT-001500-1`。
    """
    return bool(cid) and bool(SYSTEM_CID_RE.match(str(cid)))


def _exchange_code(e: BaseException) -> str:
    """异常 → **下单失败原因码**（`-4005` 这种字符串）；取不到返回空串（= 未知）。

    优先用 `binance_um.UmError.code`（结构化字段）；老调用链只抛消息字符串时，
    从消息里抠 `[-4005 QTY_GREATER_THAN_MAX_QTY]` 这种方括号码兜底。
    """
    c = getattr(e, "code", None)
    if c is not None:
        try:
            return str(int(c))
        except (TypeError, ValueError):
            return str(c)
    m = re.search(r"\[(-?\d+)\s+[A-Z0-9_]+\]", str(e))
    return m.group(1) if m else ""


def plan_orders(targets: dict[str, float], *, equity: float,
                positions: list[dict], price_of: dict[str, float],
                limits: risk_mod.RiskLimits, absent: str = "skip",
                legs: dict[str, str | None] | None = None,
                leverage: dict[str, float | None] | None = None,
                pos_legs: dict[str, str | None] | None = None) -> list[dict]:
    """目标权重 → 差额订单清单（**纯函数**，不发单、不读盘）。

    `equity` 会先经 `risk.sizing_equity()` 收口（= `min(真实权益, equity_cap)`），
    所以"按哪个权益算仓位"全仓只有一处。（虚拟子账户模式下调用方传 `equity=V`
    且 `limits` 的 `equity_cap` 不截断 —— 见 `subaccount.py`。）

    `targets`：{symbol: 目标权重}（正=多，负=空，**0.0 = 显式平掉**）。
    `positions`：币安 `positionRisk` 的行（要 `symbol`/`positionAmt`/`markPrice`/`leverage`）。
    **带符号**：`positionAmt < 0` 是空仓（`cur_notional = amt × px < 0`），
    `w < 0` 是目标空仓；所有差额/敞口/方向都按**带符号**算（W71：G1 双向腿）。

    ## W71（2026-12-28）新增

    * **C5 同轮反手**：`cur_notional` 与 `tgt_notional` 异号（long↔short）⇒ 拆成
      「先平旧（`reduce_only=True` 全量）+ 后开新（`reduce_only=False` 目标名义）」两张单
      （`note=flip:close` / `flip:open`，后者带 `flip_open=True`）；不再只平不开等下一根 bar。
    * **C3 leg/leverage 透传**：`legs`（symbol→目标腿）/`leverage`（symbol→决策杠杆）/
      `pos_legs`（symbol→当前持仓腿）随订单下行；减仓单取**当前持仓**的 leg/杠杆。
    * **C6 max_positions** 由 `execute` 守（本函数只看单）。

    ## 🔴 「缺席」与「显式 0」是两件事（DEF-20261027-22，2026-10-27 修）

    旧实现把 `targets.get(sym, 0.0)` 用于**所有**"持有但不在 targets 里"的标的 ⇒
    **策略异常/某标的缺数据 = 市价全平**（且 `reduce_only=True` 绕过全部风控）。
    2026-10-27 实测：`plan_orders({}, 有 3 个持仓)` 产出 **3 张全平单**。

    现在由 `absent` 决定（默认 `"skip"` = fail-closed）：`sym in targets`（含 0.0）
    ⇒ 按差额下单；`sym not in targets` 但有持仓 ⇒ `skip(reason=no_target)` 不平仓。

    ## 差额口径（逐位保留的旧规则）

    🔴 差额为 0 ⇒ `skip(no_delta)`（DEF-20261101-06）；死区 = `equity×deadband_ratio`
    （目标为 0 不吃死区，DEF-20261031-05）；任何减仓都带 `reduce_only=True`
    （DEF-20261031-07）；敞口带符号（DEF-20261027-21）。
    """
    if absent not in ("skip", "close"):
        raise ValueError(f"absent 只能是 skip|close，收到 {absent!r}")
    equity = risk_mod.sizing_equity(equity, limits)      # 🔴 唯一收口（2026-10-28）
    cur = {p["symbol"]: p for p in positions or []}
    legs = legs or {}
    leverage = leverage or {}
    pos_legs = pos_legs or {}
    out: list[dict] = []

    def _opt_float(x) -> float | None:
        try:
            v = float(x)
        except (TypeError, ValueError):
            return None
        if not (v == v) or v in (float("inf"), float("-inf")) or v <= 0:
            return None
        return v

    for sym in sorted(set(targets) | {s for s in cur if abs(float(cur[s].get("positionAmt") or 0)) > 0}):
        pos = cur.get(sym) or {}
        amt = float(pos.get("positionAmt") or 0.0)
        if sym not in targets:
            # 「缺席」≠「零目标」。默认不碰；把事实报出去让判据/人看见。
            if absent == "skip":
                out.append({"symbol": sym, "action": "skip", "reason": "no_target",
                            "cur_notional": round(amt * float(price_of.get(sym)
                                                            or pos.get("markPrice") or 0.0), 2)})
                continue
            w = 0.0
        else:
            w = float(targets.get(sym) or 0.0)
        px = float(price_of.get(sym) or pos.get("markPrice") or 0.0)
        if px <= 0:
            out.append({"symbol": sym, "action": "skip", "reason": "no_price"})
            continue
        cur_notional = amt * px
        tgt_notional = equity * w
        delta = tgt_notional - cur_notional
        if abs(delta) <= 1e-9:
            out.append({"symbol": sym, "action": "skip", "reason": "no_delta",
                        "cur_notional": round(cur_notional, 2)})
            continue
        deadband = equity * float(getattr(limits, "deadband_ratio", 0.005))
        if abs(delta) < deadband and abs(tgt_notional) > 0:
            out.append({"symbol": sym, "action": "skip", "reason": "within_deadband",
                        "delta": round(delta, 2)})
            continue

        tgt_leg = legs.get(sym)
        tgt_lev = _opt_float(leverage.get(sym))
        cur_leg = pos_legs.get(sym)
        cur_lev = _opt_float(pos.get("leverage"))
        base = {"symbol": sym, "action": "order", "price": px}

        if abs(cur_notional) <= 1e-12:
            # 新开仓（无现有仓位）：方向随目标符号（正=多/负=空）
            order = {**base, "side": ("BUY" if tgt_notional > 0 else "SELL"),
                     "notional": abs(tgt_notional), "reduce_only": False,
                     "exposure_delta": abs(tgt_notional),
                     "cur_notional": round(cur_notional, 2),
                     "tgt_notional": round(tgt_notional, 2),
                     "leg": tgt_leg}
            if tgt_lev is not None:
                order["leverage"] = tgt_lev
            out.append(order)
            continue

        if abs(tgt_notional) <= 1e-12:
            # 显式平仓（多→SELL / 空→BUY），全量 reduce_only
            n = abs(cur_notional)
            order = {**base, "side": ("SELL" if cur_notional > 0 else "BUY"),
                     "notional": n, "reduce_only": True, "exposure_delta": -n,
                     "cur_notional": round(cur_notional, 2), "tgt_notional": 0.0,
                     "leg": (cur_leg if cur_leg is not None else tgt_leg)}
            if cur_lev is not None:
                order["leverage"] = cur_lev
            out.append(order)
            continue

        if (cur_notional > 0) != (tgt_notional > 0):
            # 🔴 W71 C5：同轮反手 ⇒ 拆「先平旧（reduce_only 全量）+ 后开新（目标名义）」
            n_close = abs(cur_notional)
            close_o = {**base, "side": ("SELL" if cur_notional > 0 else "BUY"),
                       "notional": n_close, "reduce_only": True,
                       "exposure_delta": -n_close,
                       "cur_notional": round(cur_notional, 2), "tgt_notional": 0.0,
                       "leg": (cur_leg if cur_leg is not None else tgt_leg),
                       "note": "flip:close"}
            if cur_lev is not None:
                close_o["leverage"] = cur_lev
            n_open = abs(tgt_notional)
            open_o = {**base, "side": ("BUY" if tgt_notional > 0 else "SELL"),
                      "notional": n_open, "reduce_only": False,
                      "exposure_delta": n_open,
                      "cur_notional": 0.0, "tgt_notional": round(tgt_notional, 2),
                      "leg": tgt_leg, "note": "flip:open", "flip_open": True}
            if tgt_lev is not None:
                open_o["leverage"] = tgt_lev
            out.extend([close_o, open_o])
            continue

        # 同向：加仓（|目标| > |当前|）或减仓（|目标| < |当前|）
        if abs(tgt_notional) > abs(cur_notional):
            n = abs(tgt_notional) - abs(cur_notional)
            order = {**base, "side": ("BUY" if tgt_notional > 0 else "SELL"),
                     "notional": n, "reduce_only": False, "exposure_delta": n,
                     "cur_notional": round(cur_notional, 2),
                     "tgt_notional": round(tgt_notional, 2),
                     "leg": (tgt_leg if tgt_leg is not None else cur_leg)}
            if tgt_lev is not None:
                order["leverage"] = tgt_lev
            out.append(order)
        else:
            n = abs(cur_notional) - abs(tgt_notional)
            order = {**base, "side": ("SELL" if cur_notional > 0 else "BUY"),
                     "notional": n, "reduce_only": True, "exposure_delta": -n,
                     "cur_notional": round(cur_notional, 2),
                     "tgt_notional": round(tgt_notional, 2),
                     "leg": (tgt_leg if tgt_leg is not None else cur_leg)}
            if tgt_lev is not None:
                order["leverage"] = tgt_lev
            elif cur_lev is not None:
                order["leverage"] = cur_lev
            out.append(order)
    # 🔴 **先减后加**（2026-10-28 实测缺陷，换仓轮）：
    #    轮级闸是逐单推进的（DEF-20261027-17），而"减仓"只有先执行才能把敞口腾出来。
    #    按标的字母序排时，`BTC BUY` 会排在 `SOL SELL` 前面 ⇒ 满仓换仓时买单被判
    #    `GROSS_EXCEEDED`（实测：权益 5000 / 现敞口 4700，BTC 补 1050 被拒，而同一轮
    #    卖 SOL 1500 在后面）。这不是"风控太严"，是**执行顺序把合法的换仓变成越界**。
    #    ⚠️ 只调顺序、不改任何限额；减仓单本来就绕过开仓类限额，先跑不会放松任何东西。
    #    W71 C5：同标的 flip 的 close（delta<0）天然排在 open（delta>0）之前。
    orders = [p for p in out if p.get("action") == "order"]
    rest = [p for p in out if p.get("action") != "order"]
    orders.sort(key=lambda p: (0 if (p.get("exposure_delta") or 0) < 0 else 1, p["symbol"]))
    return orders + rest


def _write_margin_snapshot(mode_by_sym: dict[str, str], bad: set[str]) -> None:
    """把本轮**回读到的保证金模式**落成 `state/margin_mode.json`（2026-11-02 P4）。

    为什么落盘而不是让预检直连交易所：预检每轮都会跑（容器里 60s 级），多打一次
    带签名的 `positionRisk` 既吃限额又添故障面；而 `execute` 本来就每轮读它一次
    ⇒ 顺手留一份快照，预检读文件即可回答"现在逐标的到底是什么模式"。

    **失败绝不阻断下单**（best-effort）：写不了只影响预检的可判性，不影响成交。
    """
    d = os.environ.get("ADATA_STATE_DIR") or os.environ.get("LIVE_DATA")
    if not d:
        return
    try:
        p = Path(d) / "margin_mode.json"
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "ts_ms": int(time.time() * 1000),
            "mode_by_symbol": dict(sorted(mode_by_sym.items())),
            "bad": sorted(bad),
            "isolated_all": not bad,
        }, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        return


def watch_liq(positions, acct, ledger, *, dry: bool = False) -> tuple[list[dict], dict]:
    """**强平观测 + 预警 + 落台账**（唯一下单/观测实现；2026-11-04）。

    背景（老板 2026-11-03 批准）：撮合与强平**由币安负责，实盘不需要建模**；
    真正的缺口是**「不读」**——`account.py` 此前只读 `totalPositionInitialMargin` 与 `entryPrice`，
    没读 `liquidationPrice` ⇒ 系统不知道自己离强平还有多远。

    做三件事（**都不拒单**）：

    1. `account.liq_observations(positions)` 归一交易所读数（`liquidationPrice` / `markPrice` /
       `marginType` / `leverage`），算 `|mark − liq| ÷ mark`；
    2. `risk.liq_watch()` 判定：距离 < 阈值 ⇒ `LIQ_NEAR`；**读不到 ⇒ `LIQ_UNREADABLE`**
       （全仓模式下币安恒返回 `'0'`，这是常态不是故障 —— 但必须有记录，不许静默）；
    3. 事件写 `risk_events`（与其它风控事件同一张表、同一套 `record_risk`）。

    `dry=True` ⇒ 只落 `<state>/dry_events.jsonl`，**不写事实表**（与 `record_risk` 的口径一致；
    EXEC=off 轮**必须**传 `dry=True`，否则等于往事实表里写"这轮真有风控事件"）。

    返回 `(readings, summary)`；观测链自身出错时 `summary["error"]` 非空 ——
    **仍然不抛**（观测失败不该阻断交易），但错误必须可见。
    """
    from . import risk as risk_mod                                   # noqa: PLC0415
    from .account import liq_observations                            # noqa: PLC0415

    readings: list[dict] = []
    try:
        readings = liq_observations(positions)
        w = risk_mod.liq_watch(readings, margin_ratio=(acct or {}).get("margin_ratio"))
        summary = {"warn_dist": w.get("warn_dist"), "n_positions": w.get("n_positions"),
                   "n_near": w.get("n_near"), "n_unreadable": w.get("n_unreadable"),
                   "cushion_warn": w.get("cushion_warn"), "n_events": w.get("n_events"),
                   "error": None}
        for ev in w.get("events") or []:
            try:
                ledger.record_risk(ev["code"], ev["symbol"], ev["side"], ev["notional"],
                                   ev.get("detail") or {}, dry=bool(dry))
            except Exception:                                        # noqa: BLE001
                summary["error"] = "record_risk failed"
    except Exception as e:                                           # noqa: BLE001
        summary = {"warn_dist": None, "n_positions": 0, "n_near": 0, "n_unreadable": 0,
                   "cushion_warn": False, "n_events": 0,
                   "error": f"{type(e).__name__}: {str(e)[:160]}"}
    return readings, summary


def execute(plans: list[dict], *, client, ledger, limits: risk_mod.RiskLimits,
            utc_date: str, dry_run: bool = False,
            allowed_symbols: frozenset[str] | None = None,
            round_tag: str | None = None,
            pos_legs: dict[str, str | None] | None = None,
            subaccount: dict | None = None,
            max_positions: int | None = None,
            slot_precheck: bool | None = None) -> ExecResult:
    """按计划下单。**逐笔隔离**：一笔失败不影响其它。

    🔴 `allowed_symbols` 必须由调用方按**流动性**算出来（`tick.top_liquid_symbols`）。
    ⚠️ 曾经把它写成"= 本次计划里的标的"——那让白名单检查形同虚设（自证自），
    2026-10-23 自查发现并改掉。传 None 时**全部拒绝**（fail-closed），不是全部放行。

    `round_tag`：本轮标识（`HHMMSS` 级），进 cid 防同日跨轮复用（DEF-20261027-23）。
    缺省由本函数按当前时刻生成 —— **不建议**省，否则同日多轮会撞 cid。
    """
    t0 = time.time()
    res = ExecResult()
    seq = 0
    tag = str(round_tag).strip() if round_tag else time.strftime("%H%M%S")

    # 账户状态（风控输入）：权益/总敞口/日初权益/当日笔数
    from .account import account_snapshot                                 # noqa: PLC0415

    # 🔴 权益**只有一处实现**（`account.account_snapshot`）：读不到可信权益会抛，
    #    由调用方转成早退 —— 绝不让"权益 0 ⇒ 每张差额单都是全部卖出"这条面成立。
    acct = account_snapshot(client)
    # 🔴 两个权益口径**必须分开**（DEF-20261031-02，2026-10-31）：
    #    · `real_equity` = 账户真实权益 ⇒ 日亏急停的基准（账户级风险，与下单基数无关）；
    #    · `equity`      = `sizing_equity()` 收口后的**下单基数** ⇒ 只用于仓位规模。
    #    旧代码只把 sizing 口径给了风控、日初权益仍用原始值 ⇒ (5000-4444)/5000 = 假亏 11.12%，
    #    账户一分钱没亏却每轮 100% 停开仓（1438 条假风控事件、magic 引擎 3 天 0 成交）。
    real_equity_acct = float(acct["equity"])
    lim_eff = limits
    risk_equity = real_equity_acct
    equity = risk_mod.sizing_equity(real_equity_acct, limits)   # 🔴 与 plan_orders 同一收口
    day_start = float(ledger.day_start_equity(utc_date) or 0.0)
    sub_info = None
    if subaccount:
        # 🔴 W71 C9 / Q1-B（老板 2026-12-28）：虚拟子账户
        #    V = capital_cap_usdt + (real_equity − baseline_equity)
        #    单槽 sizing / 日亏 5% / 保证金分母**全用 V**；equity_cap 不截断 V（支持等比复利）。
        #    真实账户权益只留在 ledger/out["account"]，不混进风控分母。
        _cap = float(subaccount["capital_cap_usdt"])
        _base = float(subaccount["baseline_equity"])
        v = _cap + (real_equity_acct - _base)
        if not math.isfinite(v) or v <= 0:
            raise ValueError(
                f"虚拟子账户权益 V={v:.4f} 非正（real={real_equity_acct:.4f}, "
                f"cap={_cap:g}, baseline={_base:g}）⇒ 拒绝执行")
        risk_equity = v
        equity = v                                   # 不截断（不用 equity_cap）
        lim_eff = replace(limits, equity_cap=0.0)
        day_start = (_cap + (day_start - _base)) if day_start > 0 else 0.0
        sub_info = {"capital_cap_usdt": _cap, "baseline_equity": _base,
                    "virtual_equity": round(v, 8),
                    "real_equity": round(real_equity_acct, 8)}
    positions_live = client.position_risk()
    gross = sum(abs(float(p.get("positionAmt") or 0) * float(p.get("markPrice") or 0))
                for p in positions_live)
    # 🔴 DEF-20261031-07 ②（2026-11-01）：reduceOnly 单必须按**下单这一刻**的实际持仓夹紧。
    #    plan 的持仓快照与下单之间可能隔几秒（设杠杆/SET 都要时间），期间外部缩仓
    #    （另一引擎 / 手动平仓 / 部分成交）→ 照发原数量就会超卖。
    #    夹到实际持仓 + 带 reduceOnly ⇒ 交易所侧再兜一层 `-2022`，双保险 fail-closed。
    pos_amt_live = {p.get("symbol"): float(p.get("positionAmt") or 0) for p in positions_live}
    # 当前持仓腿（来自台账 fills 的段起点 leg；None = 未知/旧策略，不做冲突判定）
    leg_state: dict[str, str] = {}
    for _s, _lg in (pos_legs or {}).items():
        if _lg not in (None, ""):
            leg_state[str(_s)] = str(_lg)
    mp_limit = max_positions if max_positions is not None else getattr(limits, "max_positions", None)
    if mp_limit is not None:
        try:
            mp_limit = int(mp_limit)
        except (TypeError, ValueError):
            mp_limit = None
    if mp_limit is not None and mp_limit < 1:
        mp_limit = None
    open_syms = {str(s) for s, a in pos_amt_live.items() if abs(float(a or 0)) > 0}
    _slot_pre = (slot_precheck if slot_precheck is not None else
                 (os.environ.get("ADATA_LIVE_SLOT_PRECHECK") or "").strip().lower()
                 in ("1", "true", "on", "yes"))

    # 🔴 D3 杠杆对齐（2026-10-23 失真勘察）：币安的杠杆是**符号级设置**（`POST /fapi/v1/leverage`
    #    一次性生效），**不是每单参数**；回测里 `--leverage` 却是每单可给。
    #    ⇒ 两件事必须做，否则 `ADATA_RISK_MAX_LEVERAGE` 这道闸是**空的**：
    #    ① 下单前把符号杠杆设成配置值（让实盘与策略假设 `lev=1` 一致）；
    #    ② 风控用**账户实际杠杆**（`positionRisk.leverage`）而不是配置值 ——
    #       外部若把杠杆改成 20x，敞口不变但保证金占用变 1/20 ⇒ 必须能看出来。
    #    W71 C4（2026-12-28）：**每决策杠杆**——订单带 `leverage` 时按该订单逐笔设/核；
    #    没带的（v1 等旧路径）仍按 `limits.max_leverage` 批量设 ⇒ v1 行为逐字不变（2x）。
    want_lev = int(limits.max_leverage)
    lev_by_sym = {p.get("symbol"): float(p.get("leverage") or 0) for p in positions_live
                  if p.get("symbol")}
    symbols_to_trade = sorted({p["symbol"] for p in plans if p["action"] == "order"})
    explicit_lev_syms = {str(p.get("symbol")) for p in plans
                         if p.get("action") == "order" and p.get("leverage") is not None}
    lev_errors: list[str] = []
    for sym in symbols_to_trade:
        if sym in explicit_lev_syms:
            continue                       # 逐单设/核（在下面循环里，按订单 leverage）
        try:
            client.set_leverage(sym, want_lev)
            lev_by_sym[sym] = float(want_lev)
        except Exception as e:                                 # noqa: BLE001
            # 设置失败不阻断（可能"已有持仓不允许改"），但**后面用实际值判风控** ⇒ 超配会被拦
            lev_errors.append(f"{sym}: {type(e).__name__}: {str(e)[:120]}")

    allowed = allowed_symbols if allowed_symbols is not None else frozenset()
    # 🔴 **保证金模式对齐（2026-11-02 交易口径统一 P4，缺陷单 20261102-01）**：
    #    回测按**逐仓**建模（强平判据 + `liq_forfeit_margin` 都是逐仓语义），
    #    而本仓此前**从不调用** `/fapi/v1/marginType`、也**从不回读** `marginType`
    #    ⇒ 下单后完全继承交易所既有设置（开户默认 CROSSED）⇒ 回测的强平/亏损读数与实盘不是一个形状。
    #
    #    做法（**不信本次调用的返回值**：官方明说"有持仓/挂单时改不了"）：
    #      ① 逐标的设 `ISOLATED`；② **回读 `positionRisk.marginType`** 作准；
    #      ③ 回读确认**不是** isolated 的标的 ⇒ 该标的订单一律拒（`MARGIN_MODE`），其它标的照常。
    #    `-4046`（已是目标模式）在 `binance_um.set_margin_type` 里已按成功处理。
    margin_errors: list[str] = []
    set_ok: set[str] = set()
    for sym in symbols_to_trade:
        try:
            client.set_margin_type(sym, "ISOLATED")
            set_ok.add(sym)
        except Exception as e:                                 # noqa: BLE001
            margin_errors.append(f"{sym}: {type(e).__name__}: {str(e)[:120]}")
    margin_mode_by_sym: dict[str, str] = {}
    try:
        for p in client.position_risk():
            sym = p.get("symbol")
            if sym:
                margin_mode_by_sym[str(sym)] = str(p.get("marginType") or "").lower()
    except Exception as e:                                     # noqa: BLE001
        margin_errors.append(f"readback: {type(e).__name__}: {str(e)[:120]}")
    # 判定：读回 isolated ⇒ 放行；读回别的 ⇒ 拒；**读不到**但本次设置调用成功 ⇒ 放行
    # （新标的常没有持仓行，读不到不等于全仓；此时以"交易所接受了 ISOLATED 设置"为准）。
    margin_bad: set[str] = set()
    for sym in symbols_to_trade:
        mt = margin_mode_by_sym.get(sym, "")
        if mt == "isolated":
            continue
        if mt == "" and sym in set_ok:
            continue
        margin_bad.add(sym)
    _write_margin_snapshot(margin_mode_by_sym, margin_bad)

    # 🔴 强平观测 + 预警（2026-11-04，老板 2026-11-03 批准）。
    #    `positions_live` 上面已经读过一次（不再发第二次请求）。
    #    **两者都不拒单** —— 它不是闸，只是"看得见"；读不到必须有记录，否则静默失效。
    #    返回形状与 `magic` 的 EXEC=off 分支**同形**（`readings` + 汇总），别让消费方猜。
    #    ⚠️ 已知**一轮滞后**：`positions_live` 取自前面（**设 ISOLATED 之前**）的那次读取，
    #    所以"全仓→逐仓"的**转换轮**仍会报 cross；下一轮起就按 isolated 读了。刻意不为了
    #    这一轮再打一次 `positionRisk`（weight 5 + 故障面），代价是一轮（5 分钟）的滞后。
    liq_obs, _liq_sum = watch_liq(positions_live, acct, ledger, dry=bool(dry_run))
    res.liq = {"readings": liq_obs, **_liq_sum}

    # 🔴 轮级闸（DEF-20261027-17）：状态**随单推进**，不再轮初拍一次后用到底。
    gate = risk_mod.RoundGate(
        limits=lim_eff,
        state=risk_mod.AccountState(
            equity=equity, real_equity=risk_equity, gross_notional=gross,
            # 🔴 账户级保证金占用闸的分子（老板 2026-11-03 令）：交易所真值
            # `totalPositionInitialMargin`（= Σ逐仓锁定保证金，开仓时锁定量，与回测
            # `p.margin` 同口径）。**必须传**：`AccountState.margin_used` 缺省是 `None`
            # ⇒ 不传的话所有开仓单会被 `R_MARGIN_UNKNOWN` 拒掉（fail-closed 的设计意图，
            # 用来抓"忘了接线"；不是 bug）。
            margin_used=acct["margin_used"],
            # 强平观测（2026-11-04）：**只带进去给报告/后续判据看**，
            # `evaluate()` 不读它 ⇒ 读不到强平价不会拒单。
            maint_margin=acct.get("maint_margin"),
            margin_ratio=acct.get("margin_ratio"),
            liq=tuple(liq_obs),
            day_start_equity=day_start,
            orders_today=ledger.orders_today(utc_date),
            allowed_symbols=allowed,
            subaccount=sub_info,
        ))

    def _track_fill(sym_: str, side_: str, qty_f: float, order_leg_) -> None:
        """同一轮内按已成交/演练单推进持仓与 leg（C5/leg 冲突/C6 计数用）。"""
        cur = float(pos_amt_live.get(sym_, 0.0))
        delta = qty_f if str(side_).upper() == "BUY" else -qty_f
        new = cur + delta
        if abs(new) <= 1e-12:
            pos_amt_live[sym_] = 0.0
            open_syms.discard(sym_)
            leg_state.pop(sym_, None)
            return
        pos_amt_live[sym_] = new
        if abs(cur) <= 1e-12 or (cur > 0) != (new > 0):
            open_syms.add(sym_)
            if order_leg_ not in (None, ""):
                leg_state[sym_] = str(order_leg_)
        elif order_leg_ not in (None, "") and sym_ not in leg_state:
            leg_state[sym_] = str(order_leg_)

    for p in plans:
        if p["action"] != "order":
            res.skipped.append(p)
            continue
        sym = p["symbol"]
        notional = float(p["notional"])
        side = p["side"]
        reduce_only = bool(p.get("reduce_only"))
        exp_delta = (None if p.get("exposure_delta") is None else float(p["exposure_delta"]))
        open_like = (not reduce_only) and (exp_delta is None or exp_delta > 0)
        # 保证金模式不是逐仓 ⇒ 直接拒（P4：回测按逐仓建模，实盘必须同形状；
        # 放在风控之前 —— 这条不是"额度"问题，是"模型与实盘不是一个东西"）
        if sym in margin_bad:
            _mt = margin_mode_by_sym.get(sym) or "unknown"
            ledger.record_risk("MARGIN_MODE", sym, side, notional,
                               {"reason": f"marginType={_mt}（要求 ISOLATED）"},
                               dry=bool(dry_run))
            res.rejected.append({
                "symbol": sym, "code": "MARGIN_MODE",
                "reason": f"保证金模式不是逐仓（回读 marginType={_mt}，要求 isolated）"
                          f"⇒ 拒单；回测按逐仓建模，全仓下强平行为不同"})
            continue
        # 🔴 W71 C6（2026-12-28）：并发持仓标的数守门（开仓/加仓前计「当前持仓标数 + 本轮新开」）
        if mp_limit is not None and open_like:
            if sym not in open_syms and len(open_syms) >= mp_limit:
                detail = {"max_positions": mp_limit, "held_syms": len(open_syms),
                          "symbol": sym}
                ledger.record_risk(risk_mod.R_MAX_POSITIONS, sym, side, notional,
                                   detail, dry=bool(dry_run))
                res.rejected.append({
                    "symbol": sym, "code": risk_mod.R_MAX_POSITIONS,
                    "reason": (f"并发持仓标的数 {len(open_syms)} ≥ 上限 {mp_limit}"
                               f"（本轮新开={sorted(open_syms - {str(s) for s, a in pos_amt_live.items() if abs(a) > 0})[:6]}）"
                               f"⇒ 拒开仓；减仓免检")})
                continue
        # 🔴 W71 C1/C8：同币多腿冲突 fail-closed（现有仓位 leg ≠ 订单 leg ⇒ 拒）
        order_leg = p.get("leg")
        cur_leg = leg_state.get(sym)
        if (order_leg not in (None, "") and cur_leg not in (None, "")
                and str(order_leg) != str(cur_leg)
                and abs(float(pos_amt_live.get(sym, 0.0))) > 0):
            detail = {"symbol": sym, "order_leg": str(order_leg),
                      "position_leg": str(cur_leg), "side": side,
                      "notional": notional, "reduce_only": reduce_only}
            ledger.record_risk(risk_mod.R_LEG_CONFLICT, sym, side, notional,
                               detail, dry=bool(dry_run))
            res.rejected.append({
                "symbol": sym, "code": risk_mod.R_LEG_CONFLICT,
                "reason": (f"同币多腿冲突：现有仓位 leg={cur_leg}，本单 leg={order_leg} "
                           f"⇒ 拒单（只允许先平旧腿；不允许把新腿叠到旧仓上）")})
            continue
        # 🔴 W71 C4：每决策杠杆（订单带 leverage ⇒ 逐单设/核；不带 ⇒ 沿用批量口径）
        x_lev = p.get("leverage")
        actual_lev = lev_by_sym.get(sym)
        if x_lev is not None:
            try:
                desired_lev = float(x_lev)
            except (TypeError, ValueError):
                desired_lev = None
            if desired_lev is None or not math.isfinite(desired_lev) or desired_lev <= 0:
                ledger.record_risk(risk_mod.R_INPUT_INVALID, sym, side, notional,
                                   {"reason": f"订单 leverage 非法：{x_lev!r}"},
                                   dry=bool(dry_run))
                res.rejected.append({"symbol": sym, "code": risk_mod.R_INPUT_INVALID,
                                     "reason": f"订单 leverage 非法：{x_lev!r}"})
                continue
            if desired_lev <= float(limits.max_leverage) + 1e-12:
                if actual_lev is None or abs(float(actual_lev) - desired_lev) > 1e-9:
                    try:
                        nlev = int(round(desired_lev))
                        if abs(float(nlev) - desired_lev) > 1e-9:
                            raise ValueError(f"杠杆必须是整数（收到 {desired_lev}）")
                        client.set_leverage(sym, nlev)
                        lev_by_sym[sym] = float(nlev)
                        actual_lev = float(nlev)
                    except Exception as e:                 # noqa: BLE001
                        lev_errors.append(f"{sym}: {type(e).__name__}: {str(e)[:120]}")
                        ledger.record_risk("LEVERAGE_SET_FAILED", sym, side, notional,
                                           {"leverage": desired_lev,
                                            "error": f"{type(e).__name__}: {str(e)[:160]}"},
                                           dry=bool(dry_run))
                        res.rejected.append({
                            "symbol": sym, "code": "LEVERAGE_SET_FAILED",
                            "reason": (f"按决策杠杆设 {desired_lev:g}x 失败 ⇒ 拒单"
                                       f"（不静默降成账户原杠杆）")})
                        continue
            # desired > max_leverage ⇒ 不设交易所杠杆，交给风控按 R_LEVERAGE 拒
            intent_lev = float(desired_lev)
        else:
            # 旧路径：设过就是配置值；设失败就是账户原值（超配会被 LEVERAGE_EXCEEDED 拦）
            intent_lev = float(actual_lev) if (actual_lev or 0) > 0 else float(limits.max_leverage)
        intent = risk_mod.OrderIntent(
            symbol=sym, side=side, notional=notional,
            reduce_only=reduce_only, leverage=intent_lev,
            exposure_delta=exp_delta)
        d = gate.consider(intent)
        if not d.ok:
            # DEF-20261031-10 ②：dry 轮的风控拒单**不写事实表**，只落 dry_events.jsonl
            ledger.record_risk(d.code, sym, side, notional,
                               {"reason": d.reason, "snapshot": d.snapshot},
                               dry=bool(dry_run))
            res.rejected.append({"symbol": sym, "code": d.code, "reason": d.reason})
            continue
        if open_like:
            open_syms.add(sym)

        # 数量：名义 / 价格 → 量化到 stepSize；名义不足 MIN_NOTIONAL ⇒ 不发
        info = client.symbol_info(sym)
        px = float(p["price"])
        # 🔴 W71 Q5（2026-12-28 老板拍板）：执行层按**当前决策实际槽名义**重算
        #    `3 × min_open_qty(px) × px` 门槛（G1 锁定件固定 N=45 保持不动）；
        #    不满足 ⇒ 跳过开仓 + 结构化告警（进 rejected/risk_events，不静默）。
        #    开关：`ADATA_LIVE_SLOT_PRECHECK=1`（G1 阴影/容器配）；缺省 off ⇒ 旧行为。
        if _slot_pre and open_like:
            mq = min_open_qty(info, px)
            _tn = p.get("tgt_notional")
            slot_n = abs(float(_tn)) if _tn is not None else abs(notional)
            if mq is None:
                detail = {"symbol": sym, "leg": p.get("leg"), "px": px,
                          "slot_notional": round(slot_n, 8), "why": "无法从交易所过滤器算 min_open_qty"}
                ledger.record_risk("SLOT_PRECISION_SKIP", sym, side, slot_n,
                                   detail, dry=bool(dry_run))
                res.rejected.append({
                    "symbol": sym, "code": "SLOT_PRECISION_SKIP",
                    "reason": "无法计算 min_open_qty（缺过滤器/价格）⇒ 跳过开仓（fail-closed）",
                    "slot_notional": round(slot_n, 8), "leg": p.get("leg")})
                continue
            need = float(mq) * 3.0 * px
            if need > slot_n + 1e-9:
                detail = {"symbol": sym, "leg": p.get("leg"), "px": px,
                          "min_open_qty": str(mq), "required_notional": round(need, 8),
                          "slot_notional": round(slot_n, 8),
                          "why": "3×min_open_qty(px)×px > 实际槽名义（Q5 预检）"}
                ledger.record_risk("SLOT_PRECISION_SKIP", sym, side, slot_n,
                                   detail, dry=bool(dry_run))
                res.rejected.append({
                    "symbol": sym, "code": "SLOT_PRECISION_SKIP",
                    "reason": (f"3×min_open_qty×px={need:.4f} > 实际槽名义 {slot_n:.4f}"
                               f"（min_open_qty={mq}, px={px}）⇒ 跳过开仓"),
                    "required_notional": round(need, 8),
                    "slot_notional": round(slot_n, 8), "leg": p.get("leg")})
                continue
        qty = quantize_qty(Decimal(str(notional / px)), info)
        if qty is None:
            res.rejected.append({"symbol": sym, "code": "QTY_UNQUANTIZABLE",
                                 "reason": f"notional={notional:.2f} px={px} 量化后≤0"})
            continue
        if not reduce_only and qty * Decimal(str(px)) < min_notional(info):
            res.rejected.append({"symbol": sym, "code": "BELOW_MIN_NOTIONAL",
                                 "reason": f"{qty}x{px} < MIN_NOTIONAL"})
            continue
        # 🔴 DEF-20261031-07 ②（2026-11-01）：减仓单不得超过**实际持仓**（见上方 pos_amt_live）。
        #    夹紧而不是直接拒：超卖部分是"计划过期"，把能减的部分减掉才是对的；
        #    夹完 ≤0 ⇒ 说明外部已经平光 ⇒ 拒单（绝不把 SELL 变成开空）。
        if reduce_only:
            held = abs(pos_amt_live.get(sym, 0.0))
            if Decimal(str(qty)) > Decimal(str(held)):
                qty = quantize_qty(Decimal(str(held)), info)
                if qty is None or qty <= 0:
                    res.rejected.append({
                        "symbol": sym, "code": "NO_POSITION_TO_REDUCE",
                        "reason": f"reduce_only 单但实际持仓 {held} ⇒ 不下单（否则反手开空）"})
                    continue

        seq += 1
        cid = build_client_order_id(utc_date, sym, seq, tag=tag)
        if dry_run:
            res.placed.append({"symbol": sym, "side": side, "qty": str(qty), "cid": cid,
                               "dry_run": True})
            _track_fill(sym, side, float(qty), order_leg)
            continue
        # 🔴 cid 撞车 = 台账会静默吞掉这笔单（DEF-20261027-23）⇒ 当**失败**处理，不下单。
        #    fail-closed：宁可这单不发，也不发一笔台账记不下的单。
        if not ledger.record_intent(cid, sym, side, float(qty),
                                    reduce_only=reduce_only, leg=order_leg):
            res.failed.append({"symbol": sym, "cid": cid, "code": "DUPLICATE_CID",
                               "error": f"cid {cid} 已存在 ⇒ 台账无法记录，本单不发"})
            continue
        try:
            r = client.place_order(symbol=sym, side=side, order_type="MARKET",
                                   new_client_order_id=cid, quantity=qty,
                                   reduce_only=True if reduce_only else None)
            # 🔴 `PlaceResult` 的证据在 `.order`（dict）里，**不是** `.order_id`
            #    （2026-10-23 实测：写 `getattr(r,"order_id")` 拿到的永远是 None ⇒
            #     台账 exch_order_id 全空 ⇒ 对账只能按 (symbol,side,qty,price) 模糊配对）
            raw = r.to_dict() if hasattr(r, "to_dict") else {"order": r}
            order = raw.get("order") or {}
            exch_id = order.get("orderId")
            status = order.get("status") or "UNKNOWN"
            # 🔴 成交价（2026-10-28）：没有它，事后无法归因盈亏。
            #    取不到就**留空**并把来源写 `unknown` —— 不许编一个价格进台账。
            px_fill, px_src = fill_price(client, sym, order)
            ledger.record_order_result(cid, exch_id, str(status), raw,
                                       price=(px_fill or None), px_source=px_src)
            st_up = str(status).strip().upper()
            placed_rec = {"symbol": sym, "side": side, "qty": str(qty), "cid": cid,
                          "exch_order_id": exch_id, "status": str(status),
                          "price": px_fill or None, "price_source": px_src}
            # 🔴 W83 F9（2026-12-29）：**部分成交也推进轮内状态** —— 用 `executedQty` 推进
            #    `pos_amt_live` / `open_syms` / `leg_state`（旧实现只看 FILLED ⇒ 部分成交后
            #    同轮后续单基于旧持仓：flip:open 按未平仓位算 max_positions/leg/reduce 夹紧）。
            #    剩余未成交量不吞：`placed` 显式带 executed_qty/remaining_qty/partial=True；
            #    下一轮 `plan_orders` 按交易所真实持仓重算差额；trim 提交语义见 manage_live。
            if st_up in ("FILLED", "PARTIALLY_FILLED"):
                try:
                    fq = float(order.get("executedQty") or 0.0)
                except (TypeError, ValueError):
                    fq = 0.0
                if fq <= 0 and st_up == "FILLED":
                    fq = float(qty)
                if fq > 0:
                    _track_fill(sym, side, fq, order_leg)
                if st_up == "PARTIALLY_FILLED":
                    placed_rec["partial"] = True
                    placed_rec["executed_qty"] = fq
                    try:
                        placed_rec["remaining_qty"] = max(0.0, float(qty) - fq)
                    except (TypeError, ValueError):
                        placed_rec["remaining_qty"] = None
            res.placed.append(placed_rec)
        except Exception as e:                              # noqa: BLE001
            # 🔴 DEF-20261115-03（2026-12-01）：失败也必须带**原因码**，否则轮明细只有
            #    `failed: 2`（1000BONKUSDT 被 -4005 拒了两次都看不出来）。
            _code = _exchange_code(e)
            ledger.record_order_result(cid, None, "ERROR", {"error": f"{type(e).__name__}: {e}"})
            _fail = {"symbol": sym, "cid": cid,
                     "error": f"{type(e).__name__}: {str(e)[:200]}"}
            if _code:
                _fail["code"] = _code
            res.failed.append(_fail)

    res.seconds = time.time() - t0
    if lev_errors:
        res.lev_errors = lev_errors                       # 供 tick 报告（不静默吞）
    if margin_errors:
        res.margin_errors = margin_errors                 # 2026-11-02 P4：同上
    res.margin_blocked = bool(margin_bad)                 # 供调用方把整轮判成失败
    return res
