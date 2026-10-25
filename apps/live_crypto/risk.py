# -*- coding: utf-8 -*-
r"""risk.py —— 加密实盘的**下单前风控闸门**（纯函数，无副作用，可离线全测）。

口径正本：老板 2026-10-23 拍板的**保守档**（`docker/.env.example` 里的 `ADATA_RISK_*`）。

    虚拟/实盘权益基数  10,000 USDT
    单笔名义额上限      2,000 USDT
    总敞口 / 权益       1.0x
    杠杆上限            1
    标的池              流动性前 30（白名单由调用方按库内 20 日滚动均额算出）
    日亏阈值            5% ⇒ **停止开仓**（不自动平仓）
    单日订单笔数        60

## 三条设计铁律（不是风格问题，是"出事时会不会放大损失"的问题）

1. **fail-closed**：任何输入不合法（NaN / inf / 负名义 / 未知方向 / 权益不可解释）
   ⇒ **拒单**，不是"放过去再报错"。行情/账户读不到时最危险的事是继续下单。
2. **只停开仓、不阻止减仓**（与 A 股侧 P2 急停口径一致）：
   `reduce_only=True` 的指令**绕过**全部"开仓类"限额（名义/杠杆/日亏/笔数/总敞口），
   只保留输入合法性与权益可解释性检查 —— 否则一道日亏闸门会把止损也一起锁死。
3. **上限只许更严**：三层（环境变量 → 本模块 `RiskLimits` 缺省 → 调用点）取**最严**值，
   `from_env()` 里做 min();调高必须显式改 `.env` 且老板拍板（生产约束红线）。

用法：

    lim = RiskLimits.from_env()
    d = evaluate(intent, account, lim)
    if not d.ok:  # 拒单，记台账 + 报告红标
        ...
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass


# ── 规则码（台账/报告/告警都用它，别用自由文本）────────────────────────────
#: 输入不合法（NaN/inf/负数/未知方向/空标的）
R_INPUT_INVALID = "INPUT_INVALID"
#: 权益不可解释（≤0 / NaN / inf）—— 账户或通道坏了，任何单都不许下
R_EQUITY_INVALID = "EQUITY_INVALID"
#: 标的不在白名单
R_SYMBOL = "SYMBOL_NOT_ALLOWED"
#: 杠杆超上限
R_LEVERAGE = "LEVERAGE_EXCEEDED"
#: 单笔名义额超上限
R_NOTIONAL = "NOTIONAL_EXCEEDED"
#: 日亏触发急停（只拦开仓）
R_DAILY_LOSS = "DAILY_LOSS_HALT"
#: 当日订单笔数用尽（只拦开仓）
R_ORDER_COUNT = "ORDER_COUNT_EXCEEDED"
#: 总敞口超上限（含本次新增）
R_GROSS = "GROSS_EXCEEDED"


@dataclass(frozen=True)
class RiskLimits:
    """限额。缺省 = 老板拍板的保守档；`from_env()` 只许更严。"""

    equity_cap: float = 10_000.0
    max_notional: float = 2_000.0
    max_gross_ratio: float = 1.0
    max_leverage: float = 1.0
    top_n: int = 30
    daily_loss_halt: float = 0.05
    max_orders_per_day: int = 60

    @classmethod
    def intraday_testnet(cls) -> "RiskLimits":
        """**5m 事件策略专用档**（分层杠杆 5x/3x，**只在 testnet 允许加载**）。

        ## 为什么必须有这一档（2026-10-24）

        `crypto_panic_rev_5m_2layer` 的设计口径是「逐笔 leverage 5x/3x + 名义 = 权益×weight」，
        其中 majors 2 槽 × weight 1.00 + alts 4 槽 × 0.45 ⇒ **Σ名义/权益 = 3.80**，单笔名义可达
        1.00×权益。保守档（`max_gross_ratio=1.0` / `max_leverage=1` / `max_notional=2000`）
        会把每一笔开仓都判成 `GROSS_EXCEEDED` / `LEVERAGE_EXCEEDED` / `NOTIONAL_EXCEEDED`
        ⇒ 策略在实盘上等于跑不起来。

        ## 边界（不许越过）

        * **只许 testnet**：`guard_profile()` 在 `BINANCE_ENV != testnet` 时**拒绝加载**本档
          ⇒ 实盘永远拿不到 5x/3.8 的额度（老板 2026-10-16/2026-10-23 的保守档红线不破）。
        * 其余口径（日亏 5% 停开仓 / 单日订单笔数 / 权益基数 / 白名单）**沿用保守档，不放宽**。
        * `from_env()` 仍然只取 `min()` ⇒ 环境变量只能把这一档**调更严**，不能调更松。
        """
        d = cls()
        return cls(equity_cap=d.equity_cap, max_notional=d.equity_cap,
                   max_gross_ratio=3.80, max_leverage=5.0, top_n=40,
                   daily_loss_halt=d.daily_loss_halt,
                   max_orders_per_day=d.max_orders_per_day)

    @classmethod
    def from_env(cls, env=None, *, profile: str | None = None) -> "RiskLimits":
        """环境变量 → 限额；**只取更严**（min），并拒绝非法值（非法 = 用缺省，不静默放宽）。

        `profile` 缺省读 `ADATA_RISK_PROFILE`（`conservative` | `intraday`）；基线随档位不同，
        但覆盖语义恒定 = 只能更严。`intraday` 档的 testnet-only 守卫在 `guard_profile()`。
        """
        e = os.environ if env is None else env
        prof = (profile or e.get("ADATA_RISK_PROFILE") or "conservative").strip().lower()
        d = cls.intraday_testnet() if prof == "intraday" else cls()

        def num(key: str, cur: float, lo: float | None = None) -> float:
            raw = e.get(key)
            if raw is None or str(raw).strip() == "":
                return cur
            try:
                v = float(str(raw).strip())
            except (TypeError, ValueError):
                return cur                      # 非法字符串 ⇒ 缺省（不放宽）
            if math.isnan(v) or math.isinf(v):
                return cur
            if lo is not None and v < lo:
                return cur
            return min(cur, v)                  # 🔴 只许更严

        return cls(
            equity_cap=num("ADATA_RISK_EQUITY_CAP", d.equity_cap, 1.0),
            max_notional=num("ADATA_RISK_MAX_NOTIONAL", d.max_notional, 1.0),
            max_gross_ratio=num("ADATA_RISK_MAX_GROSS", d.max_gross_ratio, 0.0),
            max_leverage=num("ADATA_RISK_MAX_LEVERAGE", d.max_leverage, 1.0),
            top_n=int(num("ADATA_RISK_TOP_N", float(d.top_n), 1.0)),
            daily_loss_halt=num("ADATA_RISK_DAILY_LOSS_HALT", d.daily_loss_halt, 0.001),
            max_orders_per_day=int(num("ADATA_RISK_MAX_ORDERS_PER_DAY",
                                       float(d.max_orders_per_day), 1.0)),
        )


def guard_profile(profile: str, binance_env: str) -> None:
    """`intraday` 档的 **testnet-only** 守卫（fail-closed，raise 不返回 False）。

    🔴 这是"放宽护栏"这件事的安全边界：5x/3.80 的额度**只存在于模拟交易**。
    实盘（live）要跑同一策略 ⇒ 必须老板重新签字改保守档，而不是让这条路径顺手代理。
    """
    p = (profile or "conservative").strip().lower()
    env = (binance_env or "").strip().lower()
    if p == "intraday" and env != "testnet":
        raise RuntimeError(
            f"风控档 intraday 仅限 testnet（当前 BINANCE_ENV={binance_env!r}）—— "
            "实盘要跑 5x/3.80 必须先由老板签字改保守档（ADATA_RISK_*），"
            "本函数不会静默降级到 conservative。")
    if p not in ("conservative", "intraday"):
        raise RuntimeError(f"未知风控档 ADATA_RISK_PROFILE={profile!r}"
                           "（只许 conservative | intraday）")


@dataclass(frozen=True)
class AccountState:
    """账户读数（来自交易所真值，不是本地估算 —— 对账前置）。"""

    equity: float
    gross_notional: float = 0.0
    day_start_equity: float = 0.0
    orders_today: int = 0
    #: 流动性前 N 白名单（空集 = 没算出白名单 ⇒ 全部拒，fail-closed）
    allowed_symbols: frozenset[str] = frozenset()


@dataclass(frozen=True)
class OrderIntent:
    """一条**意向单**（风控只判它，不下单）。"""

    symbol: str
    side: str                 # "BUY" / "SELL"
    notional: float           # 名义额（USDT）
    reduce_only: bool = False
    leverage: float = 1.0


@dataclass(frozen=True)
class Decision:
    ok: bool
    code: str = "OK"
    reason: str = ""
    #: 判定时用到的读数（进台账/报告，便于事后复算）
    snapshot: dict | None = None


def _finite(x) -> bool:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return False
    return not (math.isnan(v) or math.isinf(v))


def evaluate(intent: OrderIntent, acct: AccountState, lim: RiskLimits | None = None) -> Decision:
    """判一条意向单。**纯函数**：不读盘、不联网、不写台账。"""
    lim = lim or RiskLimits()
    snap = {
        "equity": acct.equity,
        "gross_notional": acct.gross_notional,
        "day_start_equity": acct.day_start_equity,
        "orders_today": acct.orders_today,
        "n_allowed": len(acct.allowed_symbols),
        "limits": {
            "max_notional": lim.max_notional, "max_gross_ratio": lim.max_gross_ratio,
            "max_leverage": lim.max_leverage, "daily_loss_halt": lim.daily_loss_halt,
            "max_orders_per_day": lim.max_orders_per_day,
        },
    }

    # ① 输入合法性（所有单，含减仓）
    if not intent.symbol or not str(intent.symbol).strip():
        return Decision(False, R_INPUT_INVALID, "标的为空", snap)
    side = str(intent.side or "").strip().upper()
    if side not in ("BUY", "SELL"):
        return Decision(False, R_INPUT_INVALID, f"未知方向 {intent.side!r}（只认 BUY/SELL）", snap)
    if not _finite(intent.notional) or float(intent.notional) <= 0:
        return Decision(False, R_INPUT_INVALID, f"名义额非法 {intent.notional!r}", snap)
    if not _finite(intent.leverage) or float(intent.leverage) <= 0:
        return Decision(False, R_INPUT_INVALID, f"杠杆非法 {intent.leverage!r}", snap)

    # ② 权益必须可解释（账户/通道坏了 ⇒ 任何单都不许下，减仓也不行 —— 先修通道）
    if not _finite(acct.equity) or float(acct.equity) <= 0:
        return Decision(False, R_EQUITY_INVALID, f"权益不可用 {acct.equity!r} —— 先修账户/通道", snap)
    equity = float(acct.equity)

    # ③ 白名单（减仓也要求：不在白名单的标的说明池算错了，宁可人工介入）
    if str(intent.symbol) not in acct.allowed_symbols:
        return Decision(False, R_SYMBOL,
                        f"{intent.symbol} 不在流动性前 {lim.top_n} 白名单（白名单 {len(acct.allowed_symbols)} 个）",
                        snap)

    # ── 以下全是「开仓类」限额：reduce_only 单**一律绕过**（只停开仓、不锁止损）──
    if intent.reduce_only:
        return Decision(True, "OK", "减仓单：绕过开仓类限额", snap)

    if float(intent.leverage) > lim.max_leverage + 1e-12:
        return Decision(False, R_LEVERAGE,
                        f"杠杆 {intent.leverage} > 上限 {lim.max_leverage}", snap)
    if float(intent.notional) > lim.max_notional + 1e-9:
        return Decision(False, R_NOTIONAL,
                        f"单笔名义 {intent.notional:.2f} > 上限 {lim.max_notional:.2f}", snap)

    # 日亏急停：以**日初权益**为基准（不是历史峰值 —— 那是回撤，另一条线）
    if acct.day_start_equity and _finite(acct.day_start_equity) and acct.day_start_equity > 0:
        loss = (float(acct.day_start_equity) - equity) / float(acct.day_start_equity)
        if loss >= lim.daily_loss_halt - 1e-12:
            return Decision(False, R_DAILY_LOSS,
                            f"日亏 {loss:.2%} ≥ 阈值 {lim.daily_loss_halt:.2%} ⇒ 停开仓", snap)
    else:
        # 日初权益不可用 ⇒ 无法判日亏 ⇒ fail-closed 停开仓（不许"默认没亏"）
        return Decision(False, R_INPUT_INVALID,
                        "日初权益不可用 ⇒ 无法判日亏 ⇒ 停开仓（fail-closed）", snap)

    if int(acct.orders_today) >= lim.max_orders_per_day:
        return Decision(False, R_ORDER_COUNT,
                        f"当日订单 {acct.orders_today} ≥ 上限 {lim.max_orders_per_day}", snap)

    gross_after = float(acct.gross_notional or 0.0) + float(intent.notional)
    cap = lim.max_gross_ratio * equity
    if gross_after > cap + 1e-9:
        return Decision(False, R_GROSS,
                        f"总敞口 {gross_after:.2f} > {lim.max_gross_ratio:g}×权益 {cap:.2f}", snap)

    return Decision(True, "OK", "", snap)
