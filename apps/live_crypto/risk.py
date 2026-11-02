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
   **净减敞口**的指令（`signed_exposure() < 0`）**绕过**全部"开仓类"限额
   （名义/杠杆/日亏/笔数/总敞口），只保留输入合法性、权益可解释性、白名单检查 ——
   否则一道日亏闸门会把止损也一起锁死。
   🔴 **2026-10-27 修（DEF-20261027-21）**：判据原来按 `reduce_only` 标志，
   而调用方只在"目标清零（全平）"时才置它 ⇒ **部分减仓被当开仓拒**（满仓时降不了仓）。
   现在判据是"敞口往哪个方向走"，`reduce_only` 只保留它本来的语义（交易所下单标志）。
3. **上限只许更严**：三层（环境变量 → 本模块 `RiskLimits` 缺省 → 调用点）取**最严**值，
   `from_env()` 里做 min();调高必须显式改 `.env` 且老板拍板（生产约束红线）。
4. **轮内必须随单推进**（2026-10-27 修，DEF-20261027-17）：`evaluate()` 是纯函数、只读快照，
   所以"一轮 N 单"必须用 [`RoundGate`] 逐单推进状态；直接对同一个 `AccountState` 反复
   `evaluate()` 会让 N 张单各自合法而合计越界。
5. 🔴 **日亏两侧必须同源**（2026-10-31 修，DEF-20261031-02）：
   **日亏急停是账户级风险，用「真实权益 vs 真实日初权益」判**；
   `sizing_equity()`（`min(真实权益, equity_cap)`）**只用于仓位规模/敞口上限**。
   混算（一侧截断、一侧不截断）会得出恒定假亏 —— 实测 `(5000-4444)/5000 = 11.12%` ⇒
   账户没亏却 100% 停开仓（magic 引擎上线 3 天 0 成交、1438 条假风控事件）。
   判据不是注释：`evaluate()` 会对口径不一致的 `AccountState` 直接拒单（`EQUITY_BASIS_MISMATCH`），
   见 [`audit_equity_basis`]。
6. **只停开仓、不阻止减仓**（同铁律 2）：口径判据也只拦开仓类 —— 急停/口径异常时，
   止损平仓单必须仍然下得去（否则一道判据把风险敞口锁死）。

用法：

    lim = load_limits_for_trading(env)      # 可下单限额（含 testnet-only 守卫，三入口唯一落点）
    gate = RoundGate(limits=lim, state=acct)
    for it in intents:
        d = gate.consider(it)               # 拒单也留痕；受理则状态自动推进
        ...
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, field, replace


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
#: **口径不一致**：日亏基准与下单基数不是同源权益（一侧被 `equity_cap` 截断、另一侧没有）
#: —— DEF-20261031-02（2026-10-31）：混算会得出恒定假亏（真实 5000 / cap 4444 ⇒ 假亏 11.12%），
#:    账户一分钱没亏却 100% 停开仓。见 `audit_equity_basis()`。
R_EQUITY_BASIS = "EQUITY_BASIS_MISMATCH"


@dataclass(frozen=True)
class RiskLimits:
    """限额。缺省 = 老板拍板的保守档；`from_env()` 只许更严。"""

    #: 下单**基数上限**（老板 2026-10-28 拍板：设 4444 ⇒ 0.45 腿 = 2000 = 单笔上限）。
    #: ⚠️ 2026-10-28 之前它是个**没人读**的字段（`.env.example` 却写它是"权益基数"）——
    #: 典型"配置说谎"。现在由 `sizing_equity()` 统一消费。
    equity_cap: float = 10_000.0
    max_notional: float = 2_000.0
    max_gross_ratio: float = 1.0
    #: 敞口闸**是否真的拦单**。`False` = 只记录不拦（老板 2026-11-02 明确要求把敞口放到 10，
    #: 而 10 > max_leverage ⇒ 数学上永远碰不到，与其留一张"看起来在拦、实际拦不到"的假闸，
    #: 不如显式声明"这道闸不生效"，让 `validate()` 与预检都照实说。
    gross_cap_enforced: bool = True
    #: 杠杆上限。**2.0 = 老板 2026-10-28 拍板**（策略层 `lev: 2.0`、回测按 2x 算；
    #: 给 1 会让实盘与回测分叉）。⚠️ 注意 `from_env()` 是"环境变量只许更严"
    #: （`min(缺省, env)`）⇒ 想**抬**任何限额只能改这里的缺省，改 `.env` 没用（这是刻意的）。
    max_leverage: float = 2.0
    top_n: int = 30
    daily_loss_halt: float = 0.05
    max_orders_per_day: int = 60
    #: 调仓死区（占**下单基数**的比例）：差额小于它就跳过，省手续费。
    #: 🔴 DEF-20261031-05（2026-11-01）：它从"写死的 0.005"提升为**配置项**，
    #: 只为让回测侧的 `rebalance_tol` 能与实盘**显式对齐**（回测缺省 0，实盘缺省 0.005）。
    #: ⚠️ 语义提醒：**目标为 0 的平仓不吃死区**（见 `executor.plan_orders`），
    #: 否则 20U 量级的残仓永远平不掉 —— 那是"永远清不干净"，不是"省手续费"。
    deadband_ratio: float = 0.005

    @classmethod
    def intraday_testnet(cls) -> "RiskLimits":
        """**5m 事件策略专用档**（**只在 testnet 允许加载**）。

        ## 为什么必须有这一档（2026-10-24）

        `crypto_panic_rev_5m_2layer` 的设计口径是「逐笔 leverage 5x/3x + 名义 = 权益×weight」，
        其中 majors 2 槽 × weight 1.00 + alts 4 槽 × 0.45 ⇒ **Σ名义/权益 = 3.80**，单笔名义可达
        1.00×权益。保守档（`max_gross_ratio=1.0` / `max_leverage=1` / `max_notional=2000`）
        会把每一笔开仓都判成 `GROSS_EXCEEDED` / `LEVERAGE_EXCEEDED` / `NOTIONAL_EXCEEDED`
        ⇒ 策略在实盘上等于跑不起来。

        ## 🔴 `max_gross_ratio` 必须**跟着在跑的策略走**（DEF-20261031-14，2026-11-01）

        2026-10-31 把 `ADATA_RISK_PROFILE` 从 `conservative` 切到 `intraday` 时，
        生效的是这一档的 `max_gross=3.80`。但当时在跑的是 **`crypto_magic_r1_b`**，
        它的实测满配是 **1.55**（恐慌 1 主流×0.30 + 2 山寨×0.30 = 0.90，上轨 1×0.15，
        下轨 4×0.125 = 0.50）—— 而 `max_leverage=2.0` 时 3.80 gross 需要 **1.9× 权益保证金**，
        **数学上不可达** ⇒ `R_GROSS` 永远走不到，真实约束落到交易所 `-2019`（记 `failed`
        不计 `rejected`）⇒ "风控拦住了多少单"长期为 0，风控看起来像没在工作。

        现在缺省改成 **1.60 = 策略满配 1.55 + 余量**（单里实测值，不是拍的）；
        `validate()` 会断言 `max_gross_ratio <= max_leverage`，不可达的档**直接判红**。

        ⚠️ 换回 `crypto_panic_rev_5m_2layer`（满配 3.80）时，**必须同时**把
        `max_gross_ratio` 抬到 3.80 且 `max_leverage` 到 5.0 —— 改这里，别用 `.env`：
        `from_env()` 取 `min()`，env 只能更严。

        ## 边界（不许越过）

        * **只许 testnet**：`guard_profile()` 在 `BINANCE_ENV != testnet` 时**拒绝加载**本档
          ⇒ 实盘永远拿不到放宽后的额度（老板 2026-10-16/2026-10-23 的保守档红线不破）。
        * 其余口径（日亏 5% 停开仓 / 单日订单笔数 / 权益基数 / 白名单）**沿用保守档，不放宽**。
        * `from_env()` 仍然只取 `min()` ⇒ 环境变量只能把这一档**调更严**，不能调更松。
        """
        d = cls()
        return cls(equity_cap=d.equity_cap, max_notional=d.equity_cap,
                   # 🔴 老板 2026-11-02 令：敞口闸 1.60 → **10**，并**显式声明它不拦单**。
                   #    10 > max_leverage(5) ⇒ 数学上永远碰不到；留成"致命但不可达"会让
                   #    `validate()` 在启动时 fail-closed 拒绝所有下单，所以用 `gross_cap_enforced=False`
                   #    照实表达"这道闸已拆"。回滚：把这两行改回 `1.60` + `True`。
                   max_gross_ratio=10.0, gross_cap_enforced=False,
                   max_leverage=5.0, top_n=40,
                   daily_loss_halt=d.daily_loss_halt,
                   max_orders_per_day=d.max_orders_per_day)

    def validate(self) -> list[str]:
        """限额的**可达性/自洽**检查；返回问题清单（空 = 通过）。DEF-20261031-14。

        判据只有一条但很硬：**gross 上限不能超过杠杆能撑到的名义**。
        `gross_notional ≤ equity × max_leverage` 是数学恒等式（全仓模式下保证金 × 杠杆 = 名义），
        所以 `max_gross_ratio > max_leverage` 的配置**永远不会有单子被它拒** —— 那是
        "写了却管不住"的假风控，比不写更危险（它会让人以为有闸）。

        ⚠️ 这是**变严**判据：它只会让不可达的配置判红，不会放宽任何东西。
        """
        bad: list[str] = []
        if self.max_gross_ratio <= 0:
            bad.append(f"max_gross_ratio={self.max_gross_ratio} 必须 > 0")
        if self.max_leverage <= 0:
            bad.append(f"max_leverage={self.max_leverage} 必须 > 0")
        if self.gross_cap_enforced and self.max_gross_ratio > self.max_leverage + 1e-9:
            bad.append(
                f"max_gross_ratio={self.max_gross_ratio} > max_leverage={self.max_leverage}"
                f" ⇒ 该 gross 上限**不可达**（保证金×杠杆就那么多），R_GROSS 永远拦不到单，"
                f"真实约束会落到交易所拒单（记 failed 不计 rejected）")
        if self.max_notional > self.equity_cap * self.max_gross_ratio + 1e-6:
            bad.append(
                f"max_notional={self.max_notional} > equity_cap×max_gross_ratio="
                f"{self.equity_cap * self.max_gross_ratio:.2f} ⇒ 单笔上限不可达")
        if self.equity_cap <= 0:
            bad.append(f"equity_cap={self.equity_cap} 必须 > 0（它是下单基数）")
        return bad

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

        cap = num("ADATA_RISK_EQUITY_CAP", d.equity_cap, 1.0)
        gross = num("ADATA_RISK_MAX_GROSS", d.max_gross_ratio, 0.0)
        # 🔴 DEF-20261031-14（2026-11-01）：单笔上限必须 ≤ 全仓 gross 上限 ——
        #    否则"单笔上限"是一张**永远碰不到**的天花板（一笔单的名义不可能超过总敞口上限）。
        #    实测踩法：intraday 档缺省 `max_notional=equity_cap=10000`，而 env 把 equity_cap
        #    压到 4444 后 gross 上限只有 4444×1.6=7110 ⇒ 10000 这条永远不可达。
        #    这里**只夹小、不夹大**（变严，不放松任何东西）。
        notional = min(num("ADATA_RISK_MAX_NOTIONAL", d.max_notional, 1.0), cap * gross)
        return cls(
            equity_cap=cap,
            max_notional=notional,
            max_gross_ratio=gross,
            # 档位默认不拦（intraday 10 不可达）时，只要 **env 把它收紧到可达区间**，
            # 闸必须自动恢复生效 —— 否则"环境变量只能更严"会变成"收紧了也不拦"。
            gross_cap_enforced=(d.gross_cap_enforced
                                or gross < d.max_gross_ratio - 1e-9),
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


def sizing_equity(equity: float, limits: RiskLimits) -> float:
    """**下单基数** = `min(账户真实权益, equity_cap)`。

    🔴 唯一实现（2026-10-28）：`plan_orders` / `execute` 的 AccountState / intraday 的下注基数
    都必须走这里，否则"按哪个权益算仓位"又会分裂成三份。

    方向永远是**收紧**：`equity_cap <= 0` 视为不设上限（老行为）；否则只会把基数**调小**。
    """
    eq = float(equity or 0.0)
    cap = float(getattr(limits, "equity_cap", 0.0) or 0.0)
    if cap > 0 and eq > cap:
        return cap
    return eq


def load_limits_for_trading(binance_env: str | None = None,
                            profile: str | None = None) -> "RiskLimits":
    """构造**可下单**的限额：`from_env()` + `guard_profile()` —— 三条引擎入口的**唯一落点**。

    🔴 为什么要有它（DEF-20261027-20）：`guard_profile()` 原先只在 `intraday.py` 一处被调用，
    而 `magic.py` / `tick.py` 同样读 `ADATA_RISK_PROFILE`、同样把档位杠杆 `set_leverage` 下发
    ⇒ `intraday` 档的 5x/3.80 **只在 1/3 条路径上**受 testnet-only 守卫保护，而
    `scheduler.py` 的注释却声称"已由 guard_profile 卡住"。
    现在**所有要下单的入口**都从这里拿限额 ⇒ 加第四颗引擎只要用它就自动继承守卫。

    ⚠️ 只读盘点/报告类路径**不该**调它（会因非 testnet 而 raise）—— 那类路径用
    `RiskLimits.from_env()` 直接读配置即可。这是刻意分开的：**能下单** 与 **能看配置** 是两件事。
    """
    env = (binance_env if binance_env is not None
           else os.environ.get("BINANCE_ENV") or "").strip()
    prof = (profile if profile is not None
            else os.environ.get("ADATA_RISK_PROFILE") or "conservative").strip()
    guard_profile(prof, env)
    lim = RiskLimits.from_env(profile=prof)
    # 🔴 DEF-20261031-14（2026-11-01）：**限额自洽性**是下单前的最后一道自检 ——
    #    不可达的限额（如 max_gross=3.8 配 max_leverage=2.0）等于没有这道闸，
    #    而它看起来"配了"，比没配更危险。这里 fail-closed，不静默降级。
    bad = lim.validate()
    if bad:
        raise RuntimeError("风控限额自相矛盾/不可达，拒绝下单：" + "；".join(bad))
    return lim


@dataclass(frozen=True)
class AccountState:
    """账户读数（来自交易所真值，不是本地估算 —— 对账前置）。

    ## 两个权益字段**不是同义词**（DEF-20261031-02）

    * `equity` = **下单基数**，必须已按 `sizing_equity()` 收口（= `min(真实权益, equity_cap)`）
      ⇒ 只用于**仓位规模**（目标名义 = equity × 权重）与**敞口上限**（`max_gross_ratio × equity`）。
    * `real_equity` = **账户真实权益**（未截断）⇒ 只用于**账户级风险**：日亏急停。
    * 缺 `real_equity` 时 `risk_equity` 回落到 `equity`（向后兼容）；但只要出现"cap 已截断"
      的形态就会判 `EQUITY_BASIS_MISMATCH`（见 `audit_equity_basis`），不静默混算。
    """

    equity: float
    gross_notional: float = 0.0
    day_start_equity: float = 0.0
    orders_today: int = 0
    #: 流动性前 N 白名单（空集 = 没算出白名单 ⇒ 全部拒，fail-closed）
    allowed_symbols: frozenset[str] = frozenset()
    #: 账户**真实权益**（不截断）。下单路径必须给；只读/离线路径可省（见类注释）。
    real_equity: float | None = None

    @property
    def risk_equity(self) -> float:
        """账户级风险（日亏）用的权益：**真实权益**优先，缺省回落 `equity`。"""
        return float(self.equity if self.real_equity is None else self.real_equity)


@dataclass(frozen=True)
class OrderIntent:
    """一条**意向单**（风控只判它，不下单）。

    `exposure_delta` 是本轮新增的**关键字段**（DEF-20261027-21）：
    「这笔单让总敞口变化多少」（正=变大，负=变小）。由**计划层**（`executor.plan_orders`）
    按"目标名义 − 当前名义"给出 —— 因为只有它同时知道持仓与目标。

    * 给 `None` ⇒ 退化为旧口径：`reduce_only ? -notional : +notional`（**向后兼容**，
      但新代码不该依赖它：一个 `SELL` 既可能是"部分减仓"也可能是"开空"，看符号看不出来）。
    * 为什么不让 `risk.py` 自己猜：它没有持仓输入（纯函数、不读盘），猜就是又一次"缝落在产物上"。
    """

    symbol: str
    side: str                 # "BUY" / "SELL"
    notional: float           # 名义额（USDT，正值）
    reduce_only: bool = False
    leverage: float = 1.0
    exposure_delta: float | None = None   #: 本单对**总敞口**的带符号影响


def signed_exposure(intent: OrderIntent) -> float:
    """这笔单让总敞口变化多少（正=变大，负=变小）。

    优先级：显式 `exposure_delta` > `reduce_only` 旧口径 > 按方向（BUY 加 / SELL 减）。
    ⚠️ 最后那条只为向后兼容**绝不**该成为默认路径：本仓三颗引擎都是多头语义，
    SELL 一律是减仓，但将来支持做空时"SELL 减敞口"就会是错的 —— 那时必须由计划层给值。
    """
    n = float(intent.notional)
    if intent.exposure_delta is not None:
        return float(intent.exposure_delta)
    if intent.reduce_only:
        return -n
    return -n if str(intent.side or "").strip().upper() == "SELL" else n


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


def audit_equity_basis(acct: "AccountState", limits: "RiskLimits") -> str | None:
    """**口径一致性判据**（DEF-20261031-02，2026-10-31）：日亏基准与下单基数必须同源。

    返回 `None` = 一致；返回字符串 = 不一致的**人读原因**（`evaluate()` 会把它变成
    `EQUITY_BASIS_MISMATCH` 拒单，并随 `risk_events` 落台账 + 进轮明细的 code 计数）。

    ## 这条判据防的是什么（不是注释，会**判红**）

    `sizing_equity()` 把下单基数**截断**到 `equity_cap`，而日初权益来自台账（原始值、不截断）。
    两侧混算会得出 `(5000-4444)/5000 = 11.12%` 这种**恒定假亏**：账户一分钱没亏，
    急停却永不解除（两个数都冻结）⇒ 2026-10-28 到 10-31 的 magic 引擎 100% 停开仓、
    0 成交、1438 条假风控事件。

    ## 三条检查

    1. 给了 `real_equity` ⇒ `equity` 必须等于 `sizing_equity(real_equity)`；
       不等说明"下单基数"又分裂成第二套算法（历史病：三颗引擎各写一遍）。
    2. 没给 `real_equity`，但 `equity` 恰好等于 `equity_cap` 且 `day_start_equity > cap`
       ⇒ **无法排除**"下单基数被截断"（正是事故形态）⇒ 判红：调用方必须显式给真实权益。
       （没有这条，任何人把调用点改回旧写法都会静默复活假急停。）
    3. `equity_cap <= 0`（不设上限）⇒ 不存在截断，无需判。

    ⚠️ 判据只拦**开仓类**（`evaluate()` 里放在"净减敞口绕过"之后）—— 口径异常时止损/平仓
    仍必须下得去。
    """
    eq = float(acct.equity or 0.0)
    ds = float(getattr(acct, "day_start_equity", 0.0) or 0.0)
    cap = float(getattr(limits, "equity_cap", 0.0) or 0.0)
    eps = 1e-9
    real = getattr(acct, "real_equity", None)
    if real is not None:
        # ① 下单基数必须 = min(真实权益, cap)：否则"按哪个权益算仓位"又分叉了
        want = sizing_equity(float(real), limits)
        if abs(eq - want) > max(1e-6, abs(want) * 1e-9):
            return (f"下单基数 {eq:.2f} ≠ sizing_equity(真实权益 {float(real):.2f}, "
                    f"cap {cap:g}) = {want:.2f} ⇒ 两侧口径不同源（先修调用点）")
        return None
    if cap <= 0:
        return None
    if abs(eq - cap) <= eps and ds > cap + eps:
        # ② 事故形态：日初权益高于 cap，而"基数"恰好卡在 cap 上 ⇒ 无法排除被截断
        return (f"日初权益 {ds:.2f} > equity_cap {cap:g} 且下单基数 {eq:.2f} = cap ⇒ "
                f"无法排除基数被截断；日亏必须用**真实权益**判"
                f"（给 AccountState.real_equity，不要拿截断值与原始值相减）")
    return None


def evaluate(intent: OrderIntent, acct: AccountState, lim: RiskLimits | None = None) -> Decision:
    """判一条意向单。**纯函数**：不读盘、不联网、不写台账。"""
    lim = lim or RiskLimits()
    snap = {
        "equity": acct.equity,
        # 🔴 台账证据必须能回答"用的是哪个权益"（DEF-20261031-02）：两个口径都落盘。
        "real_equity": acct.real_equity,
        "risk_equity": acct.risk_equity,
        "gross_notional": acct.gross_notional,
        "day_start_equity": acct.day_start_equity,
        "orders_today": acct.orders_today,
        "n_allowed": len(acct.allowed_symbols),
        "limits": {
            "max_notional": lim.max_notional, "max_gross_ratio": lim.max_gross_ratio,
            "gross_cap_enforced": lim.gross_cap_enforced,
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

    # ── 以下全是「开仓类」限额：**净减敞口**的单**一律绕过**（只停开仓、不锁止损）──
    # 🔴 2026-10-27（DEF-20261027-21）：判据从 `reduce_only` 改为**敞口方向**。
    #    旧口径下"部分减仓"（0<目标<现有）拿不到 reduce_only 票 ⇒ 满仓时永远降不了仓；
    #    而"目标清零=全平"反而能过 ⇒ 系统只会全平、不会减仓（行为倒置）。
    expo = signed_exposure(intent)
    if expo < 0:
        return Decision(True, "OK", f"净减敞口 {expo:.2f}：绕过开仓类限额", snap)

    # 🔴 口径判据（DEF-20261031-02）放在**开仓类闸门之前**：口径不一致时先判它，
    #    而不是让它伪装成"日亏 11.12%"（那是同一条假象，只是更难查）。
    basis_bad = audit_equity_basis(acct, lim)
    if basis_bad:
        return Decision(False, R_EQUITY_BASIS, basis_bad, snap)

    if float(intent.leverage) > lim.max_leverage + 1e-12:
        return Decision(False, R_LEVERAGE,
                        f"杠杆 {intent.leverage} > 上限 {lim.max_leverage}", snap)
    if float(intent.notional) > lim.max_notional + 1e-9:
        return Decision(False, R_NOTIONAL,
                        f"单笔名义 {intent.notional:.2f} > 上限 {lim.max_notional:.2f}", snap)

    # 日亏急停：以**日初权益**为基准（不是历史峰值 —— 那是回撤，另一条线），
    # 且**两侧都用真实权益**（DEF-20261031-02）：`equity` 是截断后的下单基数，
    # 拿它跟未截断的日初权益相减 = 凭空造出 `1 - cap/真实权益` 的假亏，且永不解除。
    real_eq = acct.risk_equity
    if acct.day_start_equity and _finite(acct.day_start_equity) and acct.day_start_equity > 0:
        loss = (float(acct.day_start_equity) - real_eq) / float(acct.day_start_equity)
        if loss >= lim.daily_loss_halt - 1e-12:
            return Decision(False, R_DAILY_LOSS,
                            f"日亏 {loss:.2%} ≥ 阈值 {lim.daily_loss_halt:.2%} ⇒ 停开仓"
                            f"（真实权益 {real_eq:.2f} vs 日初 {float(acct.day_start_equity):.2f}）",
                            snap)
    else:
        # 日初权益不可用 ⇒ 无法判日亏 ⇒ fail-closed 停开仓（不许"默认没亏"）
        return Decision(False, R_INPUT_INVALID,
                        "日初权益不可用 ⇒ 无法判日亏 ⇒ 停开仓（fail-closed）", snap)

    if int(acct.orders_today) >= lim.max_orders_per_day:
        return Decision(False, R_ORDER_COUNT,
                        f"当日订单 {acct.orders_today} ≥ 上限 {lim.max_orders_per_day}", snap)

    gross_after = float(acct.gross_notional or 0.0) + expo
    cap = lim.max_gross_ratio * equity
    if lim.gross_cap_enforced and gross_after > cap + 1e-9:
        return Decision(False, R_GROSS,
                        f"总敞口 {gross_after:.2f} > {lim.max_gross_ratio:g}×权益 {cap:.2f}", snap)

    return Decision(True, "OK", "", snap)


@dataclass
class RoundGate:
    """**一轮内的风控闸**：轮内累计的唯一落点（DEF-20261027-17）。

    为什么必须存在：`evaluate()` 是纯函数、只读快照。调用方若在轮初拍一次 `AccountState`
    然后对每张单反复 `evaluate()`，N 张单会**各自合法而合计越界**
    （2026-10-27 实测：轮初 gross=19k/上限 19k，9 张 2.2k 的单全部通过 ⇒ 实际敞口 20k+）。

    用法（三颗引擎统一）：

        gate = RoundGate(limits=lim, state=acct)
        for intent in intents:
            d = gate.consider(intent)   # 受理则状态推进；拒单留痕在 .decisions
            if d.ok: place(...)

    口径（与台账/报告对得上）：
    * 受理 ⇒ `gross_notional += signed_exposure(intent)`（**下限 0**：敞口不会变成负数）；
    * 受理 ⇒ `orders_today += 1`（减仓单同样算一笔真实订单；它本来就绕过笔数闸）；
    * 拒单 ⇒ 状态**不变**（拒单没发出去，不该占额度）。
    """

    limits: "RiskLimits"
    state: "AccountState"
    decisions: list = field(default_factory=list)

    def consider(self, intent: "OrderIntent") -> "Decision":
        d = evaluate(intent, self.state, self.limits)
        self.decisions.append(d)
        if d.ok:
            gross = max(0.0, float(self.state.gross_notional or 0.0) + signed_exposure(intent))
            self.state = replace(self.state,
                                 gross_notional=gross,
                                 orders_today=int(self.state.orders_today) + 1)
        return d

    # ── 只读视图（给报告/测试用，不改状态）──
    @property
    def n_accepted(self) -> int:
        return sum(1 for d in self.decisions if d.ok)

    @property
    def n_rejected(self) -> int:
        return sum(1 for d in self.decisions if not d.ok)
