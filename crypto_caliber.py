# -*- coding: utf-8 -*-
r"""**加密域交易口径的单一来源**（B8 · 加密域重构 W2，2026-11-10）。

## 这个文件是什么（以及**不是**什么）

**是**：把「成本 / 保证金 / 强平价 / 资金费」这几组公式在 Python 侧写成**一份可判据的实现**，
并让判据证明它与 Rust 引擎（`crates\sim_core\src\crypto.rs` + `pf_crypto.rs`）**逐字段相等**。

**不是**：
- 不是"实盘要改用它算成本" —— 实盘 `apps\live_crypto\` **零改动**，它的费用 / 保证金 / 强平价
  全部读**交易所回执**（`fills.fee` / `totalMaintMargin` / `liquidationPrice`，见
  `apps\live_crypto\ledger.py:885-905`、`account.py:144,200-210`）。本模块**不接线**到实盘。
- 不是"第二套口径" —— 它不是"另一个真理"，而是**同一套公式的第二处落地**，靠判据钉住相等：
  任一侧单方面改动都会红（见 `apps\strategy\tests\test_crypto_caliber_golden.py` 的两层判据）。

## 判据（两层，都在 `test_crypto_caliber_golden.py`）

1. **金标逐例**：读 `crates\sim_core\tests\crypto_golden.json`（476 例，13 个 kind），
   逐例断言本模块 == 金标期望值；**每个 kind 都要报例数，缺 kind ⇒ FAIL**（不许"抽一半通过"）。
2. **引擎逐字段**：拿一份**真回测**的 `trades.json`，用本模块重算每一笔的
   `fee` / `notional` / `margin` / `liquidation_fee` / 强平价，与引擎产物**逐字段相等**
   （含多/空、开/加仓、平/减仓、强平）。

## 🔴 留扣子（J1，PLAN §4-B8；Boss 已按 J1 采纳"不做 PyO3/trait"）

本模块只在**实盘不自算成本**这个前提下成立。若将来实盘要**自算成本做前置风控**
（例如"下单前按最坏滑点预扣保证金"、或"按自己的成本模型算最小盈利空间"），
这条判断必须**重新评估**：届时"共享公式模块"要升级成"共享撮合/成本实现"
（nautilus 的 `ExecutionClient` 那条路）—— **不是"永远不做"，是"现在不需要"**。

## 同源声明

常量与公式的**唯一权威**在 Rust 侧（`sim_core::crypto`），本模块是它的 Python 镜像；
金标 `crypto_golden.json` 是两侧的锚（由 `scripts\v2\质检\加密口径对拍.py` 生成）。
改任何一个系数，**两侧都要改**，否则 `test_crypto_caliber_golden.py` 立刻红。
"""
from __future__ import annotations

import math
from typing import Iterable, Sequence

# ============================================================================
# 常量（唯一权威 = crates/sim_core/src/crypto.rs 的同名常量；改一处必改另一处）
# ============================================================================

#: 默认 taker 费率（开仓吃单 / 强平）。币安 USDⓈ-M VIP0 = 5bp
TAKER_RATE: float = 0.0005
#: 默认 maker 费率（挂单成交）
MAKER_RATE: float = 0.0002
#: 默认滑点（按方向不利调整一次）
SLIPPAGE: float = 0.0005
#: 强平清算费率兜底（逐符号实测值优先；只是"全局缺省"）
LIQUIDATION_FEE_RATE: float = 0.02
#: 资金费 8h 槽位（**只是其中一档**：库内实测 4h 62.3% / 8h 34.4% / 1h 3.3%）
FUNDING_HOURS: tuple[int, ...] = (0, 8, 16)
#: 8h 结算周期（年化系数 = 24/8 = 3）
FUNDING_INTERVAL_HOURS: float = 8.0
#: 年化天数：加密 7×24 ⇒ 365（A 股 244，不可混用）
BARS_PER_YEAR: int = 365
#: 仓位小数位数
SIZE_DECIMALS: int = 6
#: 杠杆天花板（fail-closed 校验用；逐标的真实上限在 leverageBrackets）
MAX_LEVERAGE: float = 125.0

#: 简化轨维持保证金档位表：`(名义额上限 USD, 维持保证金率)`。
#: 币安 BTCUSDT 实测 10 档（`GET /fapi/v1/leverageBracket`，2026-10-23）；逐标的真值走 `--maint-tiers`。
TIER_TABLE: tuple[tuple[float, float], ...] = (
    (50_000.0, 0.004),
    (250_000.0, 0.005),
    (3_000_000.0, 0.010),
    (20_000_000.0, 0.025),
    (40_000_000.0, 0.050),
    (100_000_000.0, 0.100),
    (120_000_000.0, 0.125),
    (200_000_000.0, 0.150),
    (300_000_000.0, 0.250),
    (500_000_000.0, 0.500),
)


# ============================================================================
# 基础规则
# ============================================================================


def round_n(x: float, n: int) -> float:
    """对齐 Rust `sim_core::fmt::round_n`（= Python `round` 的 half-even 语义）。"""
    return round(x, n)


def round_size(raw: float) -> float:
    """仓位取整：`round(max(raw, 0), 6)`（加密允许小数仓位，无整手）。"""
    return round(max(raw, 0.0), SIZE_DECIMALS)


def commission(size: float, price: float, is_open: bool, taker: float, maker: float) -> float:
    """手续费：开仓 taker / 平仓 maker（**仅 `exit_fill≠taker` 时**；见 `commission_strict`）。"""
    rate = taker if is_open else maker
    return size * price * rate


def commission_strict(size: float, price: float, taker: float) -> float:
    """严格模式手续费：一律 taker（`exit_fill=taker` 的平仓、以及所有强平）。"""
    return size * price * taker


def commission_for_action(
    size: float,
    price: float,
    *,
    action: str,
    taker: float = TAKER_RATE,
    maker: float = MAKER_RATE,
    exit_fill: str = "taker",
) -> float:
    """**按引擎动作算手续费**（引擎逐字段对拍用的唯一入口）。

    口径（逐条对应 `pf_crypto::open` / `::close` / `::liquidate`）：
    - `open` / `increase` ⇒ `commission(size, price, True, …)`（开仓恒 taker）
    - `close` / `reduce`   ⇒ `exit_fill=="taker"` 时 `commission_strict`，否则 maker 口径
    - `liquidation`        ⇒ 一律 taker（强平不是我们的挂单）
    """
    if action in ("open", "increase"):
        return commission(size, price, True, taker, maker)
    if action in ("close", "reduce"):
        if exit_fill == "taker":
            return commission_strict(size, price, taker)
        return commission(size, price, False, taker, maker)
    if action == "liquidation":
        return commission_strict(size, price, taker)
    raise ValueError(f"未知 action：{action!r}（只认 open/increase/close/reduce/liquidation）")


def apply_slippage(price: float, direction: int, slippage: float) -> float:
    """滑点（**不利方向**）：买入抬价、卖出压价。`direction=+1` 多 / `-1` 空。"""
    return price * (1.0 + direction * slippage)


def margin(size: float, price: float, leverage: float) -> float:
    """保证金 = `size × price / leverage`（`leverage<=0` ⇒ 0，与 Rust 同）。"""
    if leverage <= 0.0:
        return 0.0
    return size * price / leverage


# ============================================================================
# 资金费
# ============================================================================


def is_funding_hour(hour: int) -> bool:
    """8h 档的槽位判定：`hour ∈ {0,8,16}`。"""
    return hour in FUNDING_HOURS


def is_funding_hour_with_interval(hour: int, interval_h: float) -> bool:
    """**任意周期**的槽位判定：`hour` 是 `interval_h` 的整数倍即命中（与 Rust 同）。"""
    iv = interval_h if (math.isfinite(interval_h) and interval_h > 0.0) else FUNDING_INTERVAL_HOURS
    frac = (hour / iv) - math.floor(hour / iv)
    return abs(frac) < 1e-9


def funding_settlements(bar_span_hours: float | None, hour: int, dedup_hit: bool) -> int:
    """单根 bar 内的结算次数（**8h 旧口径**，等价于 `funding_settlements_with_interval(…, 8.0)`）。"""
    return funding_settlements_with_interval(bar_span_hours, hour, dedup_hit, FUNDING_INTERVAL_HOURS)


def funding_settlements_with_interval(
    bar_span_hours: float | None, hour: int, dedup_hit: bool, interval_h: float
) -> int:
    """单根 bar 内的结算次数（**显式周期**；B4c）。语义逐条对应 Rust。

    - `span ≥ interval` ⇒ `floor(span / interval).max(1)`
    - `span < interval` ⇒ 命中槽位 1 次、否则 0 次
    - `span` 未知 ⇒ 1 次（每日兜底，调用方按日去重）
    - `interval_h` 非法 ⇒ 退回 8h（调用方须在产物里出声）
    """
    if dedup_hit:
        return 0
    iv = interval_h if (math.isfinite(interval_h) and interval_h > 0.0) else FUNDING_INTERVAL_HOURS
    if bar_span_hours is None:
        return 1
    if bar_span_hours >= iv:
        return int(max(math.floor(bar_span_hours / iv), 1))
    return 1 if is_funding_hour_with_interval(hour, iv) else 0


def funding_fee(size: float, mark_price: float, rate: float, direction: int, settlements: int) -> float:
    """资金费金额：`size × mark × rate × direction × settlements`（正数 = 多头付）。"""
    return size * mark_price * rate * direction * settlements


def annualize_funding(rate_8h: float) -> float:
    """资金费年化（8h 口径）：`rate × (24/8) × 365`。"""
    return annualize_funding_with_interval(rate_8h, FUNDING_INTERVAL_HOURS)


def annualize_funding_with_interval(rate: float, interval_h: float) -> float:
    """资金费年化（**显式周期**）：`rate × (24/interval_h) × 365`（B4c）。"""
    iv = interval_h if (math.isfinite(interval_h) and interval_h > 0.0) else FUNDING_INTERVAL_HOURS
    return 24.0 / iv * BARS_PER_YEAR * rate


# ============================================================================
# 维持保证金 / 强平
# ============================================================================


def maintenance_rate(notional_usd: float) -> float:
    """简化轨：按名义额查档位表取率（超出末档 ⇒ 用末档率，不报错）。"""
    for cap, rate in TIER_TABLE:
        if notional_usd <= cap:
            return rate
    return TIER_TABLE[-1][1]


def maintenance_margin_tiered(
    notional_usd: float, tiers: Sequence[dict | object]
) -> float:
    """账本轨（**跳变式**）：`notional × 命中档的 rate − cum`；超末档 ⇒ `ValueError`（fail-closed）。

    `tiers` 每项须有 `notional_cap` / `maintenance_rate` / `cumulative_maintenance_amount`
    （dict 或带同名属性的对象都接受 —— 便于直接从 JSON 读）。
    """
    for t in tiers:
        cap = _tier_get(t, "notional_cap")
        if notional_usd <= cap:
            return notional_usd * _tier_get(t, "maintenance_rate") - _tier_get(
                t, "cumulative_maintenance_amount"
            )
    raise ValueError(f"名义额 {notional_usd} 超出末档上限")


def maintenance_margin_progressive(
    notional_usd: float, tiers: Sequence[dict | object]
) -> float:
    """累进式维持保证金：`Σ_k rate_k · (该档内的名义额)`；超末档 / 非法 ⇒ `ValueError`。

    🔴 与 `maintenance_margin_tiered` **并存不替代**：后者是金标与参考实现的锚，
    引擎逐符号档位走**本函数**（两者在小仓近似、跨档差异很大，实测 120 万名义差 21%）。
    """
    if not math.isfinite(notional_usd) or notional_usd < 0.0:
        raise ValueError(f"名义额非法：{notional_usd}")
    prev_cap = 0.0
    total = 0.0
    for t in tiers:
        cap = _tier_get(t, "notional_cap")
        rate = _tier_get(t, "maintenance_rate")
        if notional_usd <= cap:
            total += rate * (notional_usd - prev_cap)
            return total
        total += rate * (cap - prev_cap)
        prev_cap = cap
    raise ValueError(f"名义额 {notional_usd} 超出末档上限")


def _tier_get(t: dict | object, key: str) -> float:
    if isinstance(t, dict):
        return float(t[key])
    return float(getattr(t, key))


def liquidation_mark(
    high: float | None,
    low: float | None,
    close: float | None,
    entry: float,
    direction: int,
) -> float:
    """强平时的**不利极值**：多单取 low / 空单取 high；缺失退回 close，再退回开仓价。"""
    primary = high if direction < 0 else low

    def ok(v: float | None) -> bool:
        return v is not None and math.isfinite(v) and v > 0.0

    if ok(primary):
        return float(primary)  # type: ignore[arg-type]
    if ok(close):
        return float(close)  # type: ignore[arg-type]
    return entry


def liquidation_price(entry: float, direction: int, leverage: float, maint_rate: float) -> float:
    """破产价的**近似公式**（行业看板通用）：多 `entry×(1−1/lev+mmr)` / 空 `entry×(1+1/lev−mmr)`。

    ⚠️ 这是**近似**（把 mmr 当常数项），与 [`check_liquidation`] 不自洽 —— 判据/回归用
    [`liquidation_price_exact`]。两者小 mmr 下差约 0.04%，但**不相等**（首版单测踩过）。
    """
    if leverage <= 0.0:
        return entry
    inv = 1.0 / leverage
    if direction >= 0:
        return entry * (1.0 - inv + maint_rate)
    return entry * (1.0 + inv - maint_rate)


def liquidation_price_exact(entry: float, direction: int, leverage: float, maint_rate: float) -> float:
    """破产价的**精确解**（直接反解 [`check_liquidation`]，与之逐位自洽）。

    多：`P = entry·(1−1/lev)/(1−mmr)`；空：`P = entry·(1+1/lev)/(1+mmr)`。
    `mmr ≥ 1` ⇒ `nan`（无解，调用方必须显式处理）。
    """
    if leverage <= 0.0:
        return entry
    inv = 1.0 / leverage
    if direction >= 0:
        d = 1.0 - maint_rate
        if d <= 0.0:
            return float("nan")
        return entry * (1.0 - inv) / d
    d = 1.0 + maint_rate
    return entry * (1.0 + inv) / d


def liquidation_price_from_margin(
    size: float, entry: float, direction: int, pos_margin: float, maint_rate: float
) -> float:
    """用**实际逐仓保证金**反解爆仓价（B7；与 `check_liquidation_with_margin` 自洽）。

    多：`P = (size·entry − margin) / (size·(1−mmr))`；空：`P = (size·entry + margin) / (size·(1+mmr))`。
    当 `margin = size·entry/lev` 时退化为 [`liquidation_price_exact`]（逐位相等，判据钉住）。

    ⚠️ **前瞻函数**：Rust 侧同名实现随 **B7（2026-11-10）** 落地；在那之前本函数只有
    "退化相等"这一条判据，**不与引擎对拍**（B7 交付时补）。
    """
    if size <= 0.0 or not math.isfinite(size) or not math.isfinite(entry) or entry <= 0.0:
        return float("nan")
    if direction >= 0:
        d = 1.0 - maint_rate
        if d <= 0.0:
            return float("nan")
        return (size * entry - pos_margin) / (size * d)
    d = 1.0 + maint_rate
    return (size * entry + pos_margin) / (size * d)


def check_liquidation_with(
    size: float,
    entry: float,
    direction: int,
    leverage: float,
    mark_price: float,
    maint_rate: float,
) -> bool:
    """强平判定（**给定维持保证金率**）：`margin + 未实现盈亏 ≤ 名义额 × mmr`。

    两条必须保留的特例：**1x 多单豁免**（跌到任何正数都不清算）；**1x 空单不豁免**。
    """
    if size <= 0.0 or (leverage <= 1.0 and direction > 0):
        return False
    m = margin(size, entry, leverage)
    unrealized = direction * size * (mark_price - entry)
    notional = size * mark_price
    return m + unrealized <= notional * maint_rate


def check_liquidation_with_margin(
    size: float,
    entry: float,
    direction: int,
    pos_margin: float,
    mark_price: float,
    maint_rate: float,
) -> bool:
    """强平判定（**用逐仓实际保证金**，B7 的隔离语义）：左边换成 `Pos.margin`。

    与 [`check_liquidation_with`] 的差就是"资金费有没有推近强平价"——逐仓下**应当推近**。
    """
    if size <= 0.0:
        return False
    unrealized = direction * size * (mark_price - entry)
    notional = size * mark_price
    return pos_margin + unrealized <= notional * maint_rate


def check_liquidation(
    size: float,
    entry: float,
    direction: int,
    leverage: float,
    mark_price: float,
) -> bool:
    """强平判定（简化档位表）：mmr 由 [`maintenance_rate`] 按名义额查。"""
    notional = size * mark_price
    mmr = maintenance_rate(notional) if notional > 0.0 else 0.0
    return check_liquidation_with(size, entry, direction, leverage, mark_price, mmr)


__all__ = [
    "TAKER_RATE", "MAKER_RATE", "SLIPPAGE", "LIQUIDATION_FEE_RATE", "FUNDING_HOURS",
    "FUNDING_INTERVAL_HOURS", "BARS_PER_YEAR", "SIZE_DECIMALS", "MAX_LEVERAGE", "TIER_TABLE",
    "round_n", "round_size", "commission", "commission_strict", "commission_for_action",
    "apply_slippage", "margin",
    "is_funding_hour", "is_funding_hour_with_interval", "funding_settlements",
    "funding_settlements_with_interval", "funding_fee", "annualize_funding",
    "annualize_funding_with_interval",
    "maintenance_rate", "maintenance_margin_tiered", "maintenance_margin_progressive",
    "liquidation_mark", "liquidation_price", "liquidation_price_exact",
    "liquidation_price_from_margin", "check_liquidation", "check_liquidation_with",
    "check_liquidation_with_margin",
]
