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
7. 🔴 **账户级保证金占用闸**（`max_margin_ratio`，老板 2026-11-03 令 = magicr5 注册的前置门槛）：
   `(Σ逐仓锁定保证金 + 本笔保证金) ÷ 账户净值 ≤ 1.00`，**只拦开仓**。
   它是**开仓时刻的准入检查，不是持仓期强制上限**（建仓后价格波动会把占用推过 100%，
   回测实测峰值 112.84%；要"任何时刻 ≤X%"需减仓/强平能力，本闸不做）。
   值必须与策略声明的 `max_margin_ratio` **同值**，否则回测与实盘不是同一条约束。
   占用读数**未提供/不可解释 ⇒ 拒单**（`R_MARGIN_UNKNOWN`），不许"默认没超"。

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
#: **账户级保证金占用超上限**：`(Σ现有逐仓锁定保证金 + 本笔保证金) ÷ 账户净值 > max_margin_ratio`。
#: 老板 2026-11-03 令（magicr5 注册的前置门槛）；值 1.00 与策略声明的 `max_margin_ratio` 同值，
#: 与回测同名闸 `engine_crypto::check_book_caps`（`apps/strategy_rs/src/engine_crypto.rs`）同轴。
R_MARGIN = "MARGIN_EXCEEDED"
#: **保证金占用不可判定** ⇒ 拒开仓（fail-closed）。三种成因：没给 `margin_used`（`None`）、
#: 读数不是有限非负数、或账户净值不可用。它必须与"没超限"**分开**：读不到占用时
#: 最危险的事是继续下单，所以这里是拒而不是放行。
R_MARGIN_UNKNOWN = "MARGIN_UNKNOWN"
#: **并发持仓标的数超上限**（W71 C6，2026-12-28 老板拍板）：`executor.execute` 在开仓前
#: 计「当前持仓标数 + 本轮新开」；超 `max_positions` 拒开仓，减仓免检。
R_MAX_POSITIONS = "MAX_POSITIONS"
#: **同币多腿冲突**（W71 C1/C8，2026-12-28）：同一 symbol 现有持仓的 leg 与目标 leg 不同
#: ⇒ fail-closed 拒单（只允许先平旧腿，不允许把新腿叠到旧仓上）。
R_LEG_CONFLICT = "LEG_CONFLICT"

#: 🔴 **离强平太近**（2026-11-04，强平观测）：`距强平距离 < 阈值`。
#: ⚠️ 这条**只报警、不拒单** —— 强平观测是"看得见"，不是"下一道闸"（老板 2026-11-03
#: 批准的范围就是"读 + 预警"；加闸属于放宽/收紧风控口径，需另行拍板）。
R_LIQ_NEAR = "LIQ_NEAR"
#: 🔴 **强平价读不到**（2026-11-04）：交易所没给（典型 = **全仓模式恒 `'0'`**、字段缺、非数字）。
#: 语义：**不拒单**（这是观测），但**必须在 `risk_events` 里留下原因码** ——
#: 否则"看不到风险"会退化成"没有风险"，又是一层静默失效。
R_LIQ_UNREADABLE = "LIQ_UNREADABLE"


@dataclass(frozen=True)
class RiskLimits:
    """限额。缺省 = 老板拍板的保守档；`from_env()` 只许更严。"""

    #: 下单**基数上限**（老板 2026-10-28 拍板：设 4444 ⇒ 0.45 腿 = 2000 = 单笔上限）。
    #: ⚠️ 2026-10-28 之前它是个**没人读**的字段（`.env.example` 却写它是"权益基数"）——
    #: 典型"配置说谎"。现在由 `sizing_equity()` 统一消费。
    equity_cap: float = 10_000.0
    max_notional: float = 2_000.0
    #: 🔴 2026-12-07（老板 11:41「三个阈值都是跟着策略跑的，优先满足策略的要求」）：
    #: 保守档敞口上限 **1.0 → 1.70**，跟着当前在跑的 `crypto_magic_isoI_momo_v1` 走。
    #: 依据 = 该策略全窗实测 `Σ|w| max = 1.6200`（2299 根 4h 决策行，p95=0.4455），
    #: 1.70 覆盖实测上界 + 约 5% 余量；策略理论上界 2.5425 需 127% 逐仓保证金 ⇒ 数学不可达，
    #: 故不取理论值。`max_leverage` 仍是 2.0（策略自身 `leverage=2.0`）、
    #: `max_margin_ratio` 仍是 1.00 —— 两条**不动**。
    #: 回滚：把本行改回 `1.0`（或 `git revert` 引入本行的 commit）。
    max_gross_ratio: float = 1.70
    #: 敞口闸**是否真的拦单**。`False` = 只记录不拦（老板 2026-11-02 明确要求把敞口放到 10，
    #: 而 10 > max_leverage ⇒ 数学上永远碰不到，与其留一张"看起来在拦、实际拦不到"的假闸，
    #: 不如显式声明"这道闸不生效"，让 `validate()` 与预检都照实说。
    gross_cap_enforced: bool = True
    #: 🔴 **账户级保证金占用上限**（老板 2026-11-03 令 = magicr5 注册的前置门槛）：
    #:
    #:     (Σ现有逐仓锁定保证金 + 本笔保证金) ÷ **账户净值** ≤ max_margin_ratio
    #:
    #: **值 1.00（=100%）与策略文件里声明的 `max_margin_ratio` 必须同值** —— 否则回测
    #: 与实盘不是同一条约束，"回测过、实盘拒"就回来了。回测侧同名闸的正本：
    #: `apps/strategy_rs/src/engine_crypto.rs::check_book_caps`（`R_MARGIN`）。
    #:
    #: 🔴 **语义边界（别读成"任何时刻 ≤100%"）**：这是**开仓时刻的准入检查**，
    #: 不是**持仓期强制上限**。建仓后价格波动会把已用保证金推过 100%
    #: （回测实测峰值 112.84%）；要做到"任何时刻 ≤X%"必须能减仓/强平，本闸不做。
    #: 正本 → `.agents/docs/实盘容器化.md`「账户级保证金占用闸」节。
    #:
    #: 回滚：把本缺省与 `intraday_testnet()` 里的同值一起改成一个**足够大的有限值**
    #: （如 1000.0 ⇒ 等价于不拦，`validate()` 仍自洽），或 `git revert` 引入本闸的 commit。
    #: 两个档**同值**（它是场口值，不随风控档变化）——换档只动敞口/杠杆，不动这道。
    max_margin_ratio: float = 1.00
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
    #: **并发持仓标的数上限**（W71 C6，2026-12-28 老板拍板）。`None` = 不设（旧行为）。
    #: G1 专属档 `g1()` 缺省 4（= G1 `s2_slots=4`）；其它档只能由 `ADATA_MAX_POSITIONS`
    #: **显式收紧**（env 只能更严；不设 = 旧行为，逐字不变）。
    max_positions: int | None = None
    #: W83 F4（2026-12-29 老板令）：**g1 专属档**的流动性白名单豁免（`{"symbol": 理由提醒}` 的纯名单）。
    #: 只由 `g1()` 赋值（其它档恒空）；`tick.liquidity_whitelist()` 把名单并进 allowed 并在
    #: `liquidity.json` 里留 `exempt` 字段。回滚：把 `G1_LIQUIDITY_EXEMPT` 清空即可。
    liquidity_exempt: tuple[str, ...] = ()

    @classmethod
    def g1(cls) -> "RiskLimits":
        """**G1 专属风控档**（W71 C4，2026-12-28 老板签字 Q2：「每决策杠杆透传，并批准
        为 G1 设立专属风控档位 `max_leverage = 3.0`，严格限定仅对 G1 生效，不修改生产 v1
        的默认 `max_leverage = 2.0`」）。

        与保守档的**唯一差异** = `max_leverage = 3.0`（G1 的 R5 腿回测 3x）+
        `max_positions = 4`（G1 `s2_slots=4` 的引擎侧守门）；其余限额逐项沿用保守档
        （`equity_cap` / `max_notional` / `max_gross_ratio` / `max_margin_ratio` /
        日亏 5% / 笔数 / 死区）。
        **仅当活跃策略名 ∈ 白名单（缺省 `crypto_magic_w69_g1`）时才允许加载**：
        `guard_profile("g1", env, strategy_name=...)` 对其它策略 fail-closed 抛错
        ⇒ v1 / r5 拿不到 3x（不会因为改档位静默放宽）。
        回滚：删掉本方法 + `from_env` 的 g1 分支（`git revert` 本行）。
        """
        d = cls()
        return cls(
            equity_cap=d.equity_cap, max_notional=d.max_notional,
            max_gross_ratio=d.max_gross_ratio, gross_cap_enforced=d.gross_cap_enforced,
            max_margin_ratio=d.max_margin_ratio,
            max_leverage=3.0,
            top_n=d.top_n, daily_loss_halt=d.daily_loss_halt,
            max_orders_per_day=d.max_orders_per_day,
            deadband_ratio=d.deadband_ratio,
            max_positions=4,
            liquidity_exempt=G1_LIQUIDITY_EXEMPT,
        )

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
                   # 🔴 保证金占用闸 **两个档同值 1.00**（老板 2026-11-03 令）：
                   #    它是"与策略声明同轴"的场口值，不是随档位放的额度。
                   #    换档只动敞口/杠杆，**不动这道**（改了就不再与 magicr5 的声明同值）。
                   max_margin_ratio=1.00,
                   max_leverage=5.0, top_n=40,
                   daily_loss_halt=d.daily_loss_halt,
                   max_orders_per_day=d.max_orders_per_day)

    def validate(self) -> list[str]:
        """限额的**可达性/自洽**检查；返回问题清单（空 = 通过）。DEF-20261031-14。

        判据只有一条但很硬：**gross 上限不能超过杠杆能撑到的名义**。
        `gross_notional ≤ equity × max_leverage` 是数学恒等式（全仓模式下保证金 × 杠杆 = 名义），
        所以 `max_gross_ratio > max_leverage` 的配置**永远不会有单子被它拒** —— 那是
        "写了却管不住"的假风控，比不写更危险（它会让人以为有闸）。

        保证金闸（2026-11-03 加）的自洽判据同理，但反向：保证金闸**不是**"太松 ⇒ 拦不到"，
        而是"太紧 ⇒ **全拒**"（死锁）。`max_margin_ratio × equity_cap` 是"一笔单最多能占多少
        保证金"，若它连「一笔打到 `max_notional` 的、按最有利杠杆（`max_leverage`）算的单」
        都装不下 ⇒ 单笔上限这条**永远用不上**，策略只会得到 `R_MARGIN` 满屏。
        ⚠️ 与 gross 那条一样：**变严判据**，只让不可达/死锁的配置判红。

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
        if self.max_positions is not None and int(self.max_positions) < 1:
            bad.append(f"max_positions={self.max_positions!r} 必须 ≥ 1（None = 不设上限）")
        # ── 保证金占用闸（老板 2026-11-03 令）──
        if not _finite(self.max_margin_ratio) or self.max_margin_ratio <= 0:
            bad.append(f"max_margin_ratio={self.max_margin_ratio!r} 必须 > 0 且有限"
                       f"（0/负数/inf 会让闸变成「全拒」或干脆不判）")
        elif self.max_leverage > 0 and self.equity_cap > 0:
            # 一笔打到单笔上限、按**最有利**杠杆算的保证金 —— 这是"最省保证金的一张单"。
            biggest = self.max_notional / self.max_leverage
            mcap = self.max_margin_ratio * self.equity_cap
            if biggest > mcap + 1e-6:
                bad.append(
                    f"max_notional/max_leverage={biggest:.2f} > "
                    f"max_margin_ratio×equity_cap={mcap:.2f} ⇒ 打到单笔上限的单"
                    f"**一定**被判 R_MARGIN（单笔上限不可达；把 max_margin_ratio 调大或"
                    f"把 max_notional 调小）")
        return bad

    @classmethod
    def from_env(cls, env=None, *, profile: str | None = None) -> "RiskLimits":
        """环境变量 → 限额；**只取更严**（min），并拒绝非法值（非法 = 用缺省，不静默放宽）。

        `profile` 缺省读 `ADATA_RISK_PROFILE`（`conservative` | `intraday`）；基线随档位不同，
        但覆盖语义恒定 = 只能更严。`intraday` 档的 testnet-only 守卫在 `guard_profile()`。
        """
        e = os.environ if env is None else env
        prof = (profile or e.get("ADATA_RISK_PROFILE") or "conservative").strip().lower()
        if prof == "intraday":
            d = cls.intraday_testnet()
        elif prof == "g1":
            d = cls.g1()
        else:
            d = cls()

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
        # 🔴 保证金占用闸（老板 2026-11-03 令）：env **只能把它调更严**（min 语义）。
        #    想把 1.00 放宽 → 必须改本模块缺省并走"生产约束红线"流程，改 `.env` 无效（刻意）。
        margin = num("ADATA_RISK_MAX_MARGIN_RATIO", d.max_margin_ratio, 0.0)
        # W71 C6：`ADATA_MAX_POSITIONS`（正整数）⇒ 并发持仓标的数上限。**只许更严**：
        # 档位已有限额（g1=4）⇒ 取 min；档位 None ⇒ 用 env 值（None = 不设，旧行为）。
        mp_env = None
        raw_mp = e.get("ADATA_MAX_POSITIONS")
        if raw_mp is not None and str(raw_mp).strip() != "":
            try:
                mp_v = int(str(raw_mp).strip())
            except (TypeError, ValueError):
                mp_v = 0
            if mp_v >= 1:
                mp_env = mp_v
        if d.max_positions is not None:
            mp = min(int(d.max_positions), mp_env) if mp_env is not None else int(d.max_positions)
        else:
            mp = mp_env
        return cls(
            equity_cap=cap,
            max_notional=notional,
            max_gross_ratio=gross,
            # 档位默认不拦（intraday 10 不可达）时，只要 **env 把它收紧到可达区间**，
            # 闸必须自动恢复生效 —— 否则"环境变量只能更严"会变成"收紧了也不拦"。
            gross_cap_enforced=(d.gross_cap_enforced
                                or gross < d.max_gross_ratio - 1e-9),
            max_margin_ratio=margin,
            max_leverage=num("ADATA_RISK_MAX_LEVERAGE", d.max_leverage, 1.0),
            top_n=int(num("ADATA_RISK_TOP_N", float(d.top_n), 1.0)),
            daily_loss_halt=num("ADATA_RISK_DAILY_LOSS_HALT", d.daily_loss_halt, 0.001),
            max_orders_per_day=int(num("ADATA_RISK_MAX_ORDERS_PER_DAY",
                                       float(d.max_orders_per_day), 1.0)),
            max_positions=mp,
            liquidity_exempt=d.liquidity_exempt,
        )


#: G1 专属档的**流动性白名单豁免**（W83 F4，2026-12-29 老板令：「若有被拦标的请在 g1 专属档中放行」）。
#: 事实（2026-12-29 实测主网 `/fapi/v1/exchangeInfo` + `/fapi/v1/ticker/24hr`）：
#:   · A2 的 116 只 = SYMS(97) ∪ R5_SYMS(58) 共 116 只；**115 只**在 live 24h 成交额
#:     白名单（floor=20×2250=45,000 USDT/day）内，最低 COAIUSDT ≈ 445,781 USDT；
#:   · **PNUTUSDT** 被拦：主网 exchangeInfo `status=SETTLING`、无 24h ticker ⇒ quoteVolume=0；
#:     而执行场所 testnet 仍 `TRADING`（ticker quoteVolume ≈ 2.398e8）。⇒ g1 档放行 PNUTUSDT。
#: 只对 `g1()` 生效（`RiskLimits.g1` 赋值；conservative/intraday 不受影响）。回滚：清空本元组。
G1_LIQUIDITY_EXEMPT: tuple[str, ...] = ("PNUTUSDT",)


#: G1 专属档（`g1`）允许的活跃策略名（**写死白名单**，W71 C4，2026-12-28 老板拍板
#: 「严格限定仅对 G1 生效，不修改生产 v1 的默认 max_leverage=2.0」）。
#: 可用 `ADATA_RISK_G1_STRATEGY_NAMES` 追加（逗号分隔）—— 只能是 G1 后续注册件的名字，
#: **不能**用它给别的策略开 3x（预检 P7 也会把非白名单档位判红）。
#: W78（2026-12-29，老板 10:37 CST 裁决）：A2 正式登记为 v2 4h 上线候选件（sha 4862f991…，
#: 与 G1 同族同口径的 trim_at=4.0% / 4h-only 版本）⇒ 追加其名；G1 原件保留在册（影子/历史用）。
#: 回滚：删掉 `"crypto_magic_w77_a2"` 这一项（`git revert` 本行）。
G1_ALLOWED_STRATEGIES = ("crypto_magic_w69_g1", "crypto_magic_w77_a2")


def g1_allowed_strategies(env=None) -> tuple[str, ...]:
    """`g1` 档允许的策略名（缺省 `G1_ALLOWED_STRATEGIES`；env 只能追加）。"""
    e = os.environ if env is None else env
    names = list(G1_ALLOWED_STRATEGIES)
    raw = str(e.get("ADATA_RISK_G1_STRATEGY_NAMES") or "").strip()
    if raw:
        for x in raw.split(","):
            x = x.strip()
            if x and x not in names:
                names.append(x)
    return tuple(names)


def guard_profile(profile: str, binance_env: str, *, strategy_name: str | None = None) -> None:
    """风控档守卫（fail-closed，raise 不返回 False）。

    * `intraday`：**testnet-only**（5x/3.80 只存在于模拟交易；实盘要跑须老板重新签字）。
    * `g1`：**仅限 G1 策略**（W71 Q2 老板签字：为 G1 设专属档 `max_leverage=3.0`，
      不修改 v1 默认 2.0）。`strategy_name` 不在 `g1_allowed_strategies()` ⇒ raise；
      不给 `strategy_name`（例如非 magic 引擎/预检）⇒ 同样 raise（fail-closed）。
    """
    p = (profile or "conservative").strip().lower()
    env = (binance_env or "").strip().lower()
    if p == "intraday" and env != "testnet":
        raise RuntimeError(
            f"风控档 intraday 仅限 testnet（当前 BINANCE_ENV={binance_env!r}）—— "
            "实盘要跑 5x/3.80 必须先由老板签字改保守档（ADATA_RISK_*），"
            "本函数不会静默降级到 conservative。")
    if p == "g1":
        allowed = g1_allowed_strategies()
        name = str(strategy_name or "").strip()
        if not name or name not in allowed:
            raise RuntimeError(
                f"风控档 g1 仅限白名单策略 {list(allowed)}（当前 strategy_name={strategy_name!r}）"
                f" ⇒ 拒绝加载（老板 2026-12-28 签字：max_leverage=3.0 仅对 G1 生效，"
                f"v1/r5 仍走 conservative 的 2.0；回滚：把 ADATA_RISK_PROFILE 改回 conservative）")
        return
    if p not in ("conservative", "intraday"):
        raise RuntimeError(f"未知风控档 ADATA_RISK_PROFILE={profile!r}"
                           "（只许 conservative | intraday | g1）")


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
                            profile: str | None = None, *,
                            strategy_name: str | None = None) -> "RiskLimits":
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
    guard_profile(prof, env, strategy_name=strategy_name)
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

    ## 保证金占用闸的分母也用 `risk_equity`（2026-11-03，老板批准）

    保证金占用是**账户级风险**（与日亏急停同类，不是"仓位规模"），而 `risk_equity` 的定义
    就是"账户真实权益 ⇒ 只用于账户级风险"。所以 `R_MARGIN` 的分母 = `risk_equity`，
    与回测 `pf.equity(&marks)`（真实净值）同公式。**不要**改成 `min(真实, cap)` ——
    那会让"回测过、实盘拒"，破坏与策略声明的同轴关系。
    """

    equity: float
    gross_notional: float = 0.0
    day_start_equity: float = 0.0
    orders_today: int = 0
    #: 流动性前 N 白名单（空集 = 没算出白名单 ⇒ 全部拒，fail-closed）
    allowed_symbols: frozenset[str] = frozenset()
    #: 账户**真实权益**（不截断）。下单路径必须给；只读/离线路径可省（见类注释）。
    real_equity: float | None = None
    #: 🔴 **账户级保证金占用** = `Σ逐仓锁定保证金`（USDT）。**交易所真值**：
    #: `/fapi/v2/account` 的 `totalPositionInitialMargin`，由 `account.account_snapshot()`
    #: 的 `margin_used` 字段取出（实盘唯一实现，2026-10-28 定）。
    #:
    #: ## 口径（这是"同轴"的前提，别换成本地重构值）
    #:
    #: 它是**开仓时按开仓价锁定的初始保证金**，**不随标记价重算**。2026-11-03 实测
    #: （`crypto_magic_r1_b` 在跑的 testnet 台账，`positions` 表 693 轮 CRVUSDT）：
    #: `margin` 恒为 277.846，`mark_price` 从 0.2831 漂到 0.284815，而
    #: `margin / (|amt| × entry_price / leverage)` **每一轮恰为 1.000000**，
    #: `margin / (|amt| × mark / lev)` 则在 0.9994~1.0092 间浮 ⇒ 与回测
    #: `pf.positions[*].margin`（`engine_crypto` L681「逐仓**开仓时锁定量**」）同口径。
    #:
    #: ⚠️ **不要**用本地 `Σ positions.margin` 重构这个数：实测有 2,105 轮
    #: `equity.margin_used > 0` 而 `positions` 表**一行都没有**（magic 早退心跳路径
    #: `_st_snapshot` 写 `positions=[]`）⇒ 重构值会是 0，闸就永远不拦。
    #:
    #: 🔴 **缺省 `None` = 未提供 ⇒ 任何开仓类单一律拒（`R_MARGIN_UNKNOWN`）**。
    #: 缺省**绝不能**写成 `0.0`：那会让"忘了传"的调用点得到"占用 0" ⇒ 闸永不触发 ⇒
    #: 又是一道**假闸**（本仓 `validate()` 的 docstring 原话："比不写更危险"）。
    margin_used: float | None = None
    #: 交易所维持保证金合计（`/fapi/v2/account` 的 `totalMaintMargin`）。`None` = 读不到。
    #: 只用于**观测/报告**（全仓口径的"离强平多远"），不参与任何拒单判据。
    maint_margin: float | None = None
    #: 账户级**保证金率** = `totalMaintMargin ÷ totalMarginBalance`（2026-11-04）。
    #: 🔴 币安**不返回** `marginRatio` 字段（实测 `/fapi/v2/positionRisk` 与 `/fapi/v2/account`
    #: 全字段枚举零命中）⇒ 本值是按币安自己的定义用两个交易所字段算出来的。
    #: 全仓模式下到 **100%** 即强平 ⇒ "离强平多远" = `1 − margin_ratio`。
    #: **不参与任何拒单判据**（同 `liq`）。
    margin_ratio: float | None = None
    #: 🔴 **强平观测**（2026-11-04，`account.liq_observations()` 的产物，逐标的）。
    #: **只是观测**：`evaluate()` 一个字节都不读它 ⇒ 读不到不会拒单（老板 2026-11-03 批准的范围）。
    liq: tuple[dict, ...] = ()
    #: 🔴 **虚拟子账户口径**（W71 C9 / Q1-B，2026-12-28 老板拍板）：启用时
    #: `equity` 与 `real_equity` 都填**虚拟权益 V**（`V = capital_cap(300) + (真实权益 − baseline)`），
    #: 日亏 5% 与保证金闸分母随之用 V（与 300 实盘同轴）；真实账户权益照旧在
    #: `ledger.equity` 快照与 `out["account"]` 里，不混。`None` = 旧口径（逐字不变）。
    subaccount: dict | None = None

    @property
    def risk_equity(self) -> float:
        """账户级风险（日亏）用的权益：**真实权益**优先，缺省回落 `equity`。

        ⚠️ 虚拟子账户模式下 `real_equity` 字段放的是**虚拟权益 V**（见 `subaccount` 注释）。
        """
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


# ── 强平预警（2026-11-04）────────────────────────────────────────────────────
#
# 背景（老板 2026-11-03 批准）：撮合与强平**由币安负责，实盘不需要建模**；
# 缺的是**「不读」**——`account.py` 此前没读 `liquidationPrice` ⇒ 系统不知道自己离强平多远。
# 本节只做两件事：**判"是否太近"** 与 **把"读不到"显式化**。**两者都不拒单**。

#: **距强平距离**的预警阈值（占价格比例：`|mark − liq| ÷ mark < 本值` ⇒ 报警）。
#:
#: ## 依据（**先登记、后使用**；不许事后按结果反调）
#:
#: 阈值 = 池内 **24h 逆向幅度的 pooled p99**（实测 19.58% ⇒ 取整 **0.20**）：
#:
#: * 样本 = `crypto_magic_r1_b` 池内 **40 只**的 5m K 线，窗口 2026-07-01 ~ 2026-11-02
#:   （每小时采样 1 根 ⇒ **119,040 个** (标的, 时刻) 样本点）；
#: * 口径 = 以该根收盘价为入场价，之后 **24h（288 根 5m）内的最不利偏移**
#:   = `max((entry−min(low))/entry, (max(high)−entry)/entry)`（多空取更坏一侧）；
#: * 分位：pooled **p99 = 19.58%** / p99.9 = 38.16% / max = 139.04%（OGNUSDT）；
#:   逐标的 4 个月最大值的中位数 = 28.56%、p90 = 45.74%；
#: * **为什么是 24h**：这是"容器/进程/代理挂掉之后**人还能介入**"的现实时间窗
#:   （也覆盖一次夜间无人值守）；更短的窗口会乐观到"根本来不及反应"。
#: * 复算：`工作区\实盘强平观测_20261104\_adv_move_dist.py`（产物 `adv_move_dist.txt`）。
#: * 🔴 **样本外复核**（同日，`_adv_move_oos.py`）：同口径换 2025 全年（n=349,440）
#:   ⇒ **p99 = 23.05%**（比定标窗口高 3.5pp ⇒ 0.20 相对那种波动率偏乐观）。
#:   **缺省不追溯改成 0.23**（那正是"按结果反调"的形态）；要更保守就设
#:   `ADATA_LIQ_WARN_DIST=0.23`（**变严方向，不需要拍板**）。
#:
#: ⇒ 语义一句话：**「当强平距离小于『极端日都要走掉的那一段』时报警」**。
#: 它是不是有用，用同一套公式自查（不是事后调参）：
#: 3x ⇒ 入场距离 32.7%，要逆向走 ~15.8% 才报警，报警时仍留 20% 缓冲（**来得及减仓**）；
#: 2x ⇒ 入场距离 49.5%，要走 ~36.9% 才报警（≤1 年一遇的极端日）；5x ⇒ 入场距离已 19.2% < 20%
#: ⇒ **开仓即报**（这正是要的：5x 一根极端 K 就够到强平）。
DEFAULT_LIQ_WARN_DIST = 0.20
#: 合法区间：下界 **2%**（比策略自身止损 2~3% 还窄 ⇒ 每轮都报，等于没有预警）；
#: 上界 **90%**（1x 且 MMR 1% 时距离约 100%，再高就永不触发）。
#: 区间外**一律回缺省**（不静默夹紧 —— 夹紧等于私自改口径）。
MIN_LIQ_WARN_DIST = 0.02
MAX_LIQ_WARN_DIST = 0.90


def liq_warn_dist(env=None) -> float:
    """预警阈值（`ADATA_LIQ_WARN_DIST`）。不给 / 非法 / 越界 ⇒ **回缺省**。"""
    e = os.environ if env is None else env
    raw = (e.get("ADATA_LIQ_WARN_DIST") or "").strip()
    if not raw:
        return DEFAULT_LIQ_WARN_DIST
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_LIQ_WARN_DIST
    if not (MIN_LIQ_WARN_DIST <= v <= MAX_LIQ_WARN_DIST):
        return DEFAULT_LIQ_WARN_DIST
    return v


def liq_watch(obs, *, margin_ratio=None, warn_dist=None) -> dict:
    """把**强平观测**（`account.liq_observations()`）转成预警事件。纯函数，**永不拒单**。

    两类事件：

    * `R_LIQ_NEAR`：**有**强平价且 `dist_to_liq < 阈值` ⇒ 真报警（`basis="isolated_price"`）；
    * `R_LIQ_UNREADABLE`：**读不到**（全仓恒 `'0'` / 字段缺 / 非数字）⇒ 显式记录。
      ⚠️ 它不是报错：全仓模式下币安本来就不给逐仓强平价；但**必须有记录**，
      否则"看不到风险"会退化成"没有风险"（本仓铁律：不许静默降级）。
    * 账户级（给了 `margin_ratio` 时）：`1 − margin_ratio < 阈值` ⇒ 也报 `R_LIQ_NEAR`，
      但 `basis="cross_margin_cushion"` —— **它与价格距离不是同一量纲**，
      消费方必须看 `basis`（细节写进 detail，不靠人记）。

    返回 `{"warn_dist", "n_positions", "n_near", "n_unreadable", "cushion_warn", "n_events",
    "events"}`；`events` 每条 = `{code, symbol, side, notional, detail}`，调用方原样落 `risk_events`。
    """
    d = liq_warn_dist() if warn_dist is None else float(warn_dist)
    evs: list[dict] = []
    n_near = n_unread = 0
    rows = list(obs or ())
    for o in rows:
        sym = str(o.get("symbol") or "")
        side = "BUY" if int(o.get("side") or 0) > 0 else "SELL"
        notional = float(o.get("notional") or 0.0)
        dist = o.get("dist_to_liq")
        if dist is None:
            n_unread += 1
            evs.append({"code": R_LIQ_UNREADABLE, "symbol": sym, "side": side,
                        "notional": notional,
                        "detail": {"reason": o.get("reason") or "unknown",
                                   "margin_type": o.get("margin_type"),
                                   "raw_liquidation_price": o.get("raw"),
                                   "mark_price": o.get("mark_price"),
                                   "note": "强平价读不到 ⇒ **不拒单**（观测口径），但必须可见"}})
        elif float(dist) < d:
            n_near += 1
            evs.append({"code": R_LIQ_NEAR, "symbol": sym, "side": side,
                        "notional": notional,
                        "detail": {"dist_to_liq": round(float(dist), 8),
                                   "warn_dist": d,
                                   "liquidation_price": o.get("liquidation_price"),
                                   "mark_price": o.get("mark_price"),
                                   "leverage": o.get("leverage"),
                                   "margin_type": o.get("margin_type"),
                                   "basis": o.get("basis") or "isolated_price"}})
    cushion_warn = False
    if margin_ratio is not None and _finite(margin_ratio):
        cushion = 1.0 - float(margin_ratio)
        if cushion < d:
            cushion_warn = True
            evs.append({"code": R_LIQ_NEAR, "symbol": "", "side": "", "notional": 0.0,
                        "detail": {"margin_ratio": round(float(margin_ratio), 8),
                                   "cushion": round(cushion, 8),
                                   "warn_dist": d,
                                   "basis": "cross_margin_cushion",
                                   "note": "账户级保证金率（维持保证金÷保证金余额）已吃掉缓冲；"
                                           "**全仓口径**，不是价格距离"}})
    return {"warn_dist": d, "n_positions": len(rows), "n_near": n_near,
            "n_unreadable": n_unread, "cushion_warn": cushion_warn,
            "n_events": len(evs), "events": evs}


def evaluate(intent: OrderIntent, acct: AccountState, lim: RiskLimits | None = None) -> Decision:
    """判一条意向单。**纯函数**：不读盘、不联网、不写台账。

    开仓类闸门顺序（净减敞口的单全部绕过）：口径判据 → 杠杆 → 单笔名义 → 日亏 → 笔数
    → 总敞口 → **保证金占用**。前六道是既有闸；最后一道 `R_MARGIN` 是老板 2026-11-03 令
    新增的**账户级保证金占用上限**（值 1.00，与策略声明的 `max_margin_ratio` 同轴）。
    """
    lim = lim or RiskLimits()
    snap = {
        "equity": acct.equity,
        # 🔴 台账证据必须能回答"用的是哪个权益"（DEF-20261031-02）：两个口径都落盘。
        "real_equity": acct.real_equity,
        "risk_equity": acct.risk_equity,
        "gross_notional": acct.gross_notional,
        # 保证金占用（老板 2026-11-03）：判据失败时也要能在台账里复算，所以进快照。
        "margin_used": acct.margin_used,
        "day_start_equity": acct.day_start_equity,
        "orders_today": acct.orders_today,
        "n_allowed": len(acct.allowed_symbols),
        "limits": {
            "max_notional": lim.max_notional, "max_gross_ratio": lim.max_gross_ratio,
            "gross_cap_enforced": lim.gross_cap_enforced,
            "max_margin_ratio": lim.max_margin_ratio,
            "max_leverage": lim.max_leverage, "daily_loss_halt": lim.daily_loss_halt,
            "max_orders_per_day": lim.max_orders_per_day,
            "max_positions": lim.max_positions,
        },
    }
    if acct.subaccount is not None:
        snap["subaccount"] = dict(acct.subaccount)
    # 只读派生：现有占用 ÷ 净值（不可算时为 None，**不补 0**）
    _den = float(acct.risk_equity or 0.0)
    snap["margin_ratio"] = (
        round(float(acct.margin_used) / _den, 6)
        if (acct.margin_used is not None and _finite(acct.margin_used)
            and _finite(_den) and _den > 0) else None)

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

    # 🔴 ⑥ **账户级保证金占用闸**（老板 2026-11-03 令 = magicr5 注册的前置门槛）
    #
    #   判据：`(Σ现有逐仓锁定保证金 + 本笔保证金) ÷ 账户净值 ≤ max_margin_ratio`
    #     · 分子 = `acct.margin_used`（交易所 `totalPositionInitialMargin` 真值，开仓时锁定量，
    #       与回测 `p.margin` 同口径 —— 见 `AccountState.margin_used` 的实测证据）；
    #     · 本笔保证金 = `名义 ÷ 杠杆`（逐仓初始保证金的定义；`executor` 传的是**账户实际杠杆**
    #       `positionRisk.leverage`，`intraday` 传的是该层 `lev`）；
    #     · 分母 = `risk_equity`（账户净值 = 真实权益，**不是**被 `equity_cap` 截断的下单基数）
    #       —— 与回测 `pf.equity(&marks)` 同公式。
    #
    #   🔴 **fail-closed 三处**：占用未提供/不可解释、净值不可用、**上限本身不可解释**
    #      ⇒ 一律拒开仓（`R_MARGIN_UNKNOWN`），不"默认没超"、也不"跳过闸"。
    #      （把 `max_margin_ratio<=0` 当"关闸"是**方向反了**：0 是本意最严的配置，
    #        真按"跳过"实现就变成最松 ⇒ 假闸。`validate()` 也会把这种配置判红。）
    #   🔴 **语义边界**：这是**开仓时刻的准入检查**，不是持仓期强制上限 ——
    #      建仓后价格波动会把已用保证金推过 100%（回测实测峰值 112.84%）；
    #      要"任何时刻 ≤X%"须有减仓/强平能力，本闸不做。正本 → `.agents/docs/实盘容器化.md`。
    if not _finite(lim.max_margin_ratio) or lim.max_margin_ratio <= 0:
        return Decision(False, R_MARGIN_UNKNOWN,
                        f"保证金上限不可解释（max_margin_ratio={lim.max_margin_ratio!r}）"
                        f"⇒ 拒开仓（不把它当「关闸」：0/负数/inf 都是坏配置，不是豁免）", snap)
    mv = acct.margin_used
    if mv is None or not _finite(mv) or float(mv) < 0:
        return Decision(False, R_MARGIN_UNKNOWN,
                        f"保证金占用不可判定（margin_used={mv!r}）⇒ 拒开仓"
                        f"（fail-closed：读不到占用时继续下单是最危险的选项）", snap)
    den = float(acct.risk_equity)
    if not _finite(den) or den <= 0:
        return Decision(False, R_MARGIN_UNKNOWN,
                        f"账户净值不可用（risk_equity={den!r}）⇒ 无法判保证金占用 ⇒ 拒开仓",
                        snap)
    add_margin = float(intent.notional) / float(intent.leverage)
    margin_after = float(mv) + add_margin
    mcap = lim.max_margin_ratio * den
    if margin_after > mcap + 1e-9:
        return Decision(False, R_MARGIN,
                        f"保证金占用 本笔后 {margin_after:.2f} > {lim.max_margin_ratio:g}×净值 "
                        f"{mcap:.2f}（现有 {float(mv):.2f} + 本笔 {add_margin:.2f}）", snap)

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
    * 受理 ⇒ `margin_used += 名义/杠杆`，**只累加开仓**（`expo > 0`）；减仓释放的额度
      **不给回**（释放量取决于原仓位的杠杆，本层拿不到 ⇒ 宁严勿松）；
      `margin_used is None`（未接线的调用方）时**保持 None**，绝不写成 0
      —— 写成 0 会让后续单误判"占用为 0"，那是假闸；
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
            expo = signed_exposure(intent)
            gross = max(0.0, float(self.state.gross_notional or 0.0) + expo)
            new = replace(self.state,
                          gross_notional=gross,
                          orders_today=int(self.state.orders_today) + 1)
            # 🔴 保证金占用**必须随单推进**（与 gross 同理，DEF-20261027-17 的原始事故形态：
            #    轮初拍一次快照 ⇒ N 张单各自合法而合计越界）。
            if expo > 0 and new.margin_used is not None:
                new = replace(new, margin_used=float(new.margin_used)
                              + float(intent.notional) / float(intent.leverage))
            self.state = new
        return d

    # ── 只读视图（给报告/测试用，不改状态）──
    @property
    def n_accepted(self) -> int:
        return sum(1 for d in self.decisions if d.ok)

    @property
    def n_rejected(self) -> int:
        return sum(1 for d in self.decisions if not d.ok)
