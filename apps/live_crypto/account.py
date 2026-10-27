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
"""
from __future__ import annotations

import sys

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
