# -*- coding: utf-8 -*-
r"""account.py —— **账户快照的唯一实现**（三个引擎共用）。

## 为什么单独成模块（2026-10-28）

"权益是多少"决定**下单量**（`目标名义 = equity × weight`），而三个引擎各自写了一遍：

* `magic.py`   内联 `float(acct.get("totalMarginBalance") or acct.get("totalWalletBalance") or 0)`
* `tick.py`    同一行内联
* `intraday.py` 有 `_equity_of()`，但只有它自己用

三份独立实现 = 三份独立风险。**更严重的是它有一个静默清仓面**（下面 §2）。

## §1 口径

`equity` = `totalMarginBalance` → 回落 `totalWalletBalance` → 再回落 **不可用**。
（`totalMarginBalance` 含未实现盈亏，是币安口径里最接近"账户总权益"的那个字段。）

## §2 🔴 权益读成 0 时**必须拒单**，不许照样算

实测（2026-10-28）：`account()` 若返回 `totalMarginBalance=""` / 字段改名 / 代理返回半截，
`float(... or ... or 0)` 会得到 **0**；而 `plan_orders(目标, equity=0)` 算出的目标名义是 0
⇒ 对每个持仓算出的差额都是"全部卖掉" ⇒ **一张 reduceOnly 单把仓位清光**。

```
plan_orders({"BTCUSDT": 0.0}, equity=0.0, positions=[0.05 BTC@110000])
  → order SELL 5500.0 reduce_only=True     # ← 一次账户读抖动 = 清仓
```

所以本模块在 `equity <= 0` 时**抛 `AccountUnavailable`**，由各引擎转成 `ok=False` 的早退，
**不产生任何订单**。账上真没钱时本来也不该交易，这个方向上"宁可不做"没有代价。

## §3 🔴 本地推导权益（对账用）—— DEF-20261031-06 / -15

权益维度对账要的是"**本地数的钱** vs **交易所数的钱**"。旧实现把交易所 `account()`
的返回值**同时**塞进本地与交易所两侧 ⇒ 自己跟自己比 ⇒ 恒等 ⇒ 权益维度**永不判红**
（把交易所权益篡改 −50% 仍 `ZERO_ANOMALY`，实测见 `工作区\实盘自查_20261031\`）。

`local_equity_snapshot()` 就是"本地那一侧"的**唯一推导入口**：

```
wallet_local  = 基线钱包 + Σ已实现盈亏 − Σ手续费 − Σ资金费        (逐笔流水累加)
equity_local  = wallet_local + 未实现盈亏                        (持仓 × (标记价 − 开仓价))
```

三项输入都必须是**本地台账里的数**（`ledger.wallet_flows()`），不是交易所读数。
`unrealized` 允许用交易所 `markPrice`（那是**公开行情**，不是账户权益）乘本地持仓量
—— 这就是"独立"的边界：**账户量来自本地，市场价来自交易所**。

⚠️ 为什么不是"交易所 wallet + 交易所 unrealized"：那就又变成自比自了。
"""
from __future__ import annotations

import sys
from typing import Any, Iterable, Mapping

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


class AccountUnavailable(RuntimeError):
    """账户读不到可信权益 ⇒ 本轮不许算目标（否则目标全 0 = 清仓）。"""


def account_snapshot(client, *, require_positive: bool = True) -> dict:
    """读账户并归一成固定字段。**读不到可信权益就抛**，不返回 0 让上层去清仓。

    `require_positive=False` 只给"只看不算"的只读路径用（如对账自检），下单路径一律默认值。
    """
    a = client.account()
    if not isinstance(a, dict):
        raise AccountUnavailable(f"account() 返回 {type(a).__name__}，不是 dict")
    eq_raw = a.get("totalMarginBalance")
    wb_raw = a.get("totalWalletBalance")
    try:
        equity = float(eq_raw) if eq_raw not in (None, "") else (
            float(wb_raw) if wb_raw not in (None, "") else 0.0)
        wallet = float(wb_raw) if wb_raw not in (None, "") else 0.0
        available = float(a.get("availableBalance") or 0)
        unrealized = float(a.get("totalUnrealizedProfit") or 0)
        margin_used = float(a.get("totalPositionInitialMargin") or 0)
    except (TypeError, ValueError) as e:
        raise AccountUnavailable(f"账户字段不是数字（{e}）："
                                 f"totalMarginBalance={eq_raw!r} totalWalletBalance={wb_raw!r}") from e
    if require_positive and equity <= 0:
        raise AccountUnavailable(
            f"账户权益读到 {equity:g}（totalMarginBalance={eq_raw!r} / "
            f"totalWalletBalance={wb_raw!r}）⇒ **拒绝据此算目标**："
            f"目标名义 = 权益 × 权重，权益 0 会让每一张差额单都变成「全部卖出」")
    return {"equity": equity, "wallet": wallet, "available": available,
            "unrealized": unrealized, "margin_used": margin_used,
            "raw": {"totalMarginBalance": eq_raw, "totalWalletBalance": wb_raw}}


def snapshot_or_none(client) -> dict | None:
    """给"读不到也不许崩"的只读路径用：失败返回 `None`（调用方必须显式处理，不许当 0）。"""
    try:
        return account_snapshot(client, require_positive=False)
    except Exception:                                        # noqa: BLE001
        return None


# ---------------------------------------------------------------- 本地推导权益（对账用）

#: 本地权益的来源标记。写进 `local["equity"]["equity_basis"]`，
#: `reconcile._equity_basis()` 认这个字段 —— 只有它能让权益维度算"真的核对过"。
EQUITY_BASIS_LEDGER = "ledger"


def wallet_from_flows(*, baseline: float, realized_pnl: float = 0.0,
                      commission: float = 0.0, funding: float = 0.0) -> float:
    """钱包余额的**流水累加口径**（`wallet = 基线 + 已实现盈亏 − 手续费 − 资金费`）。

    纯函数，四个输入都该来自本地台账（`ledger.wallet_flows()`），不碰交易所账户端点。
    **不给缺省容错**：调用方少传一项就等于凭空多出一笔盈亏，那是静默错账，不是便利。
    """
    return float(baseline) + float(realized_pnl) - float(commission) - float(funding)


def local_equity_snapshot(*, wallet: float, unrealized: float = 0.0,
                          available: float | None = None,
                          margin_used: float = 0.0,
                          as_of_ms: int | None = None) -> dict:
    """**本地推导**的权益快照（对账的"本地那一侧"，字段 snake_case）。

    与 `reconcile.norm_equity()` 的键一一对应：
    `total_wallet_balance` / `total_margin_balance` / `available_balance`。

    `available` 缺省 = `wallet + unrealized − margin_used`（币安 `availableBalance` 的口径近似）。
    带 `equity_basis="ledger"` 标记 ⇒ `reconcile` 知道这一侧**独立于**交易所读数。

    ⚠️ 与 `account_snapshot()` 的分工：那个读**交易所**（下单量要用交易所权威值），
    这个算**本地**（对账要用独立推导值）。**两者不许混用**，混用就是 DEF-20261031-06。
    """
    eq = float(wallet) + float(unrealized)
    avail = (eq - float(margin_used)) if available is None else float(available)
    out = {
        "total_wallet_balance": f"{float(wallet):.8f}",
        "total_margin_balance": f"{eq:.8f}",
        "available_balance": f"{avail:.8f}",
        "equity_basis": EQUITY_BASIS_LEDGER,
    }
    if as_of_ms is not None:
        out["as_of_ms"] = int(as_of_ms)
    return out


def unrealized_from_positions(positions: Iterable[Mapping[str, Any]]) -> float:
    """未实现盈亏 = Σ `qty × (mark_price − entry_price)`（**本地持仓量 × 交易所标记价**）。

    边界写清：持仓量必须来自本地台账（成交累加），标记价来自交易所**公开行情**
    （`markPrice`，非账户权益）。取不到标记价的持仓**按 0 计**并把标的报在
    `detail` 里给调用方 —— 不许拿开仓价冒充标记价（那会把浮亏抹成 0）。
    """
    total = 0.0
    for p in positions:
        qty = p.get("qty")
        mark = p.get("mark_price", p.get("markPrice"))
        entry = p.get("entry_price", p.get("entryPrice"))
        if qty is None or mark in (None, "") or entry in (None, ""):
            continue
        try:
            total += float(qty) * (float(mark) - float(entry))
        except (TypeError, ValueError):
            continue
    return total
