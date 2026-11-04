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

## §4 🔴 强平价 / 保证金率：**只是读交易所，不自己算**（2026-11-04）

老板的疑问（2026-11-03）：「实盘是模拟盘交易，用的币安 API，撮合是币安负责，为什么还要强平建模？」
——**结论：撮合与强平都由币安负责，实盘不需要建模**。缺的是**「不读」**：本模块此前只从
`/fapi/v2/positionRisk` 读了 `totalPositionInitialMargin`（保证金占用）与 `entryPrice`，
**没读 `liquidationPrice`** ⇒ 系统不知道自己离强平还有多远。

**现在的口径（三条，别改）**：

1. **强平价来自交易所**，我们**不重算**。`liq_observations()` 只做归一（字段名 → float + 原因码），
   任何"自己按 entry/leverage/mmr 推一遍"的写法都是**回测公式**，不许当成实盘读数（两者口径不同：
   实盘账户可能是**全仓**，回测按**逐仓**建模）。
2. **`marginRatio` 这个字段在币安 U 本位合约 REST 里不存在**（2026-11-04 实测 `/fapi/v2/positionRisk`
   与 `/fapi/v2/account` 全字段枚举，零命中）。账户级保证金率按币安自己的定义由**两个交易所字段**
   算出：`totalMaintMargin ÷ totalMarginBalance`（= 维持保证金 ÷ 保证金余额；到 100% 即强平）
   ⇒ 返回体里带 `margin_ratio`，并在文档里写明它是**按定义推导**、不是交易所原字段。
3. 🔴 **读不到强平价是常态，不是异常**：**全仓模式下币安不按仓返回强平价**（实测恒 `'0'`，
   2026-10-31 首见、2026-11-04 复核），无持仓行也恒 `0`。所以"读到 0"必须被归一成
   `liquidation_price=None` + **明确原因码**，绝不许当"距离 0（马上就要爆仓）"或"距离无穷（很安全）"。
   ⇒ 这条观测**永不参与拒单**（它不是闸）；读不到时唯一要求是**日志里说清楚读不到**。
"""
from __future__ import annotations

import math
import sys
from typing import Any, Iterable, Mapping

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


class AccountUnavailable(RuntimeError):
    """账户读不到可信权益 ⇒ 本轮不许算目标（否则目标全 0 = 清仓）。"""


# ---------------------------------------------------------------- 强平观测（§4）

#: 读不到逐仓强平价的原因码（进 `risk_events.detail.reason` 与轮明细，**别用自由文本**）
LIQ_REASON_CROSS = "cross_mode_no_per_position_liq"   # 全仓模式：交易所不提供按仓强平价（实测恒 '0'）
LIQ_REASON_ZERO_ISOLATED = "zero_while_isolated"      # 逐仓却给 0 ⇒ 可疑（不该静默当"没风险"）
LIQ_REASON_MISSING = "field_missing"                  # 字段缺 / None / 空串
LIQ_REASON_BAD = "not_a_number"                       # 非数字（NaN / inf / 解析失败）
LIQ_REASON_NO_MARK = "no_mark_price"                  # 没有正数标记价 ⇒ 算不出距离

#: 距离的口径标记（事件 detail 里必须带，防止把"价格距离"和"保证金缓冲"混着读）
LIQ_BASIS_PRICE = "isolated_price"       # |mark − liq| / mark（逐仓，交易所给价）
LIQ_BASIS_CROSS = "cross_margin_cushion"  # 1 − 维持保证金率（全仓口径，账户级）


def _f(v: Any) -> float | None:
    """严格取数：`None`/`''`/NaN/inf 都不算数（**不回落成 0**，0 在强平语境里含义完全不同）。"""
    if v is None or v == "":
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def liq_distance(mark_price: Any, liquidation_price: Any) -> float | None:
    """**距强平距离** = `|当前价 − 强平价| ÷ 当前价`（量纲 = 价格百分比）。

    三个前置条件缺一不可：标记价 > 0、强平价 > 0、两者都有限 ⇒ 否则返回 `None`
    （**调用方必须显式处理 `None`**：它是"读不到"，不是"很安全"）。
    """
    mark = _f(mark_price)
    liq = _f(liquidation_price)
    if mark is None or liq is None or mark <= 0 or liq <= 0:
        return None
    return abs(mark - liq) / mark


def liq_observations(positions: Iterable[Mapping[str, Any]] | None) -> list[dict]:
    """把 `positionRisk` 行归一成**强平观测**（纯函数：不发请求、不判风险、不抛）。

    只观测**有持仓**的行：`positionRisk` 对全部 symbol 都返回行（无持仓时 `positionAmt=0`），
    那些行不该产生任何事件（否则一次读 744 行 = 744 条噪声）。

    每行输出：
      `symbol` / `side`(+1 多, −1 空) / `qty`(带符号) / `notional` / `mark_price` /
      `entry_price` / `leverage` / `margin_type` /
      `liquidation_price`(float|None —— **交易所原值**，读不到即 None) /
      `dist_to_liq`(float|None) / `basis` / `reason`(读不到的原因码) / `raw`
    """
    out: list[dict] = []
    for p in positions or []:
        qty = _f(p.get("positionAmt"))
        if qty is None or qty == 0:
            continue                                  # 无持仓：不观测
        sym = str(p.get("symbol") or "")
        mt = str(p.get("marginType") or "").lower() or None
        mark = _f(p.get("markPrice"))
        raw_liq = p.get("liquidationPrice")
        liq = _f(raw_liq)
        reason: str | None = None
        if liq is None:
            reason = LIQ_REASON_MISSING if raw_liq in (None, "") else LIQ_REASON_BAD
        elif liq <= 0:
            # 🔴 全仓模式恒 '0'（交易所语义：不按仓给），逐仓给 0 才是可疑 ⇒ 两个原因码分开
            reason = LIQ_REASON_CROSS if mt == "cross" else LIQ_REASON_ZERO_ISOLATED
            liq = None
        dist = liq_distance(mark, liq) if liq is not None else None
        if liq is not None and dist is None:
            reason = LIQ_REASON_NO_MARK
        out.append({
            "symbol": sym,
            "side": 1 if qty > 0 else -1,
            "qty": qty,
            "notional": _f(p.get("notional")),
            "mark_price": mark,
            "entry_price": _f(p.get("entryPrice")),
            "leverage": _f(p.get("leverage")),
            "margin_type": mt,
            "liquidation_price": liq,
            "dist_to_liq": dist,
            "basis": LIQ_BASIS_PRICE if dist is not None else None,
            "reason": reason,
            "raw": raw_liq,
        })
    return out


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
    # 🔴 强平观测用到的两个**交易所**字段（§4）：
    #   `maint_margin` = `totalMaintMargin`（维持保证金合计）
    #   `margin_ratio` = `maint_margin / equity` —— 币安**不返回** `marginRatio` 字段，
    #                    这是按它自己的定义（维持保证金 ÷ 保证金余额，到 100% 强平）算的
    #                    ⇒ 字段名带 `_derived` 语义（文档与事件 detail 都要写明来源）。
    #   读不到就算 `None`（**不回落 0**：0 会被读成"离强平无穷远"）。
    maint_margin = _f(a.get("totalMaintMargin"))
    margin_ratio = (maint_margin / equity) if (maint_margin is not None and equity > 0) else None
    return {"equity": equity, "wallet": wallet, "available": available,
            "unrealized": unrealized, "margin_used": margin_used,
            "maint_margin": maint_margin, "margin_ratio": margin_ratio,
            "raw": {"totalMarginBalance": eq_raw, "totalWalletBalance": wb_raw,
                    "totalMaintMargin": a.get("totalMaintMargin")}}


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
                      commission: float = 0.0, funding: float = 0.0,
                      transfers: float = 0.0) -> float:
    """钱包余额的**流水累加口径**：

        wallet = 基线 + 已实现盈亏 − 手续费 + 资金费 + **转账**

    纯函数，五个输入都该来自本地台账（`ledger.wallet_flows()`），不碰交易所账户端点。
    **不给缺省容错**：调用方少传一项就等于凭空多出一笔盈亏，那是静默错账，不是便利。

    ## 🔴 资金费是 **加**，不是减（2026-11-04 修，DEF-20261104-05 ①）

    原实现写的是 `− funding`，而 `ledger.record_funding()` 存的是交易所原值
    （`income` 字段，**`+` = 收 / `−` = 付**），`ledger.funding_total()` 的 docstring
    也写着「符号口径 = 交易所：+ 收、− 付」⇒ **代码与它自己的约定矛盾**：
    按旧式，**收到**资金费反而把本地钱包**变小**。

    **闭式证明**（2026-11-04 实测，交易所 `/fapi/v1/income` 与 `/fapi/v2/account`，
    全部取**基线之后**的窗口）：

        5000（最早快照 wallet，基线）
        + 20.87609282（基线之后的 TRANSFER）
        + 152.40083098（基线之后的 REALIZED_PNL）
        −  14.62946572（基线之后的 COMMISSION）
        +   1.80286348（FUNDING_FEE）          ← **加**
        = 5160.45032363，对交易所 totalWalletBalance 5160.28786237 差 **+0.16246**
          （= 本地 `fills` 的 realized/手续费 与交易所 `income` 的小差，不是记账错）

    ## 🔴 转账项（2026-11-04 老板拍板的设计变更，DEF-20261104-05 ③）

    此前没有转账项 ⇒ 只要账户有过资金进出，本地钱包与交易所**恒差一个转账额**。
    这个位置**不是给 testnet 打的补丁**，两种环境都要：

    * **testnet（币安模拟盘）**：**资金重置**会把余额拉回 5,000 USDT，交易所记为一笔
      `incomeType=TRANSFER`（实测 2026-10-27T08:06:59Z `+20.87609282`，正是老板查到的
      「重置把余额拉回 5000」）；
    * **主网**：真实的**充值 / 提现**同样记 `TRANSFER`。

    ⚠️ **基线窗口**：`baseline` 是**最早一次账户快照的 wallet**，它**已经包含基线之前的全部流水**
    （实测：基线 5000.0 = 转账 5000.95036267 − 早期 BTC 那笔亏 0.95036267）。
    ⇒ 调用方必须只累计**基线之后**的四项流水（`wallet_flows(since_ts=基线ts)`），
    否则早期流水会被重复计入。
    """
    return (float(baseline) + float(realized_pnl) - float(commission)
            + float(funding) + float(transfers))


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
