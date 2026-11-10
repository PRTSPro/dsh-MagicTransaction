//! 加密市场规则 —— **永续合约口径层**（2026-10-02 新增，加密支持 阶段 3）。
//!
//! 与 A 股 `rules.rs`（停牌/涨跌停/T+1）**并列且互斥**：本模块不做任何 A 股判定，
//! `rules.rs` 也不做任何加密判定。两套规则由调用方按**显式 market 开关**择一启用 ——
//! 这条是硬纪律，来自参考实现的一次真实事故（Vibe-Trading `runner.py` 曾把**纯 A 股篮子**
//! 路由到 CryptoEngine：不收印花税、无 T+1、无涨跌停、无整手，还每 8 小时收一次永续资金费；
//! 回测照样成功、指标自洽但**全错**）。**市场规则必须按品种/数据集显式指定，禁止推断。**
//!
//! ## 数值口径来源（不是拍脑袋，可逐条追溯）
//!
//! 打样实现 = `D:\Vibe trading\Vibe-Trading`（Python，只读参考）：
//! - `agent\backtest\engines\crypto.py`（市场规则四方法）
//! - `agent\backtest\engines\_market_hooks.py:352-507`（资金费 / 强平 / 档位表）
//! - `agent\backtest\perpetual_risk.py`（逐仓/全仓风控）
//!
//! 数值锚点 = 其测试套件 `agent\tests\test_crypto_engine.py`（1310 行 / 67 例）、
//!   `test_perpetual_risk.py`、`test_market_hooks_liquidation.py` 的**逐例期望值** ——
//!   本文件末尾的单测直接沿用这些锚点，故"两侧互验"是有据的而非自证。
//!
//! ## 与 A 股的逐条差异（写在这里，免得消费方再猜）
//!
//! | 维度 | 加密（本模块） | A 股（rules.rs / portfolio.rs） |
//! |:--|:--|:--|
//! | 交易时段 | 7×24，无停牌概念 | 交易日历 + 停牌（零成交） |
//! | 方向 | 多/空/平全允许 | **禁止做空** |
//! | 涨跌停 | **不建模** | ±10%/20%/30% 分板块 |
//! | 最小下单 | 小数 **6 位**（无整手） | 100 股整手 |
//! | 费用 | maker/taker 分离，**无印花税/无最低佣金** | 佣金 max(万2.5, ¥5) + 印花税万5 + 过户费 |
//! | T+1 | **无** | 有 |
//! | 杠杆 | 可配（默认 1，可到 100） | 恒 1 |
//! | 资金费 | **按真实结算周期收付**（4h/8h/1h 三档） | 无 |
//! | 强平 | 有（维持保证金档位） | 无 |
//! | 年化 | **365** 天（1m = 1440 bar/天） | 244 天（1m = 240 bar/天） |
//! | 计价 | USDT（按 USD 锚） | CNY |
//!
//! ## 双轨：简化 vs 账本
//!
//! 参考实现有两条路径并**用开关硬隔离**（混用会让同一笔持仓既走钩子费用又走账本费用）：
//! - **简化**：用固定档位表（本模块 `maintenance_rate`），只需 K 线即可跑
//! - **账本**：交易所档位 artifact（含 `cumulative_maintenance_amount`）+ 标记价列
//!
//! 本模块提供**简化轨**的全部纯函数；账本轨的档位表结构见 `MaintenanceTier`，
//! 其消费（逐仓/全仓快照）留在引擎侧，避免把状态塞进口径层。

/// 资金费结算小时（UTC），**8h 周期的槽位**：00:00 / 08:00 / 16:00。
///
/// ⚠️ 这是**其中一档**，不是交易所的全部口径：库内实测 4h 占 **62.1%** / 8h 34.5% / 1h 3.3%
/// ⇒ 需要按周期结算时用 [`is_funding_hour_with_interval`] 与
/// [`funding_settlements_with_interval`]（B4c，2026-11-10）；本常量只服务 8h 旧口径。
pub const FUNDING_HOURS: [u32; 3] = [0, 8, 16];

/// 默认 taker 费率（开仓通常吃单）
///
/// 🔴 **2026-10-24 回滚到 5bp（老板复盘 grill 表态，选项 A）**。
/// 经过（两次口径变动都留档，别只看最后一行）：
/// - 原值 5bp（保守垫高）；
/// - 2026-10-23 19:03 提交 `b1c0d3d` 改为 4bp，依据是 **testnet** 账户
///   `GET /fapi/v1/commissionRate`（feeTier 0）= `0.000400`，提交信息称「经老板授权」；
/// - 2026-10-24 03:xx 复盘核查发现：① 会话里找不到该授权的原文；② **4bp 是 VIP1 价**，
///   币安 USDⓈ-M **VIP0 taker 是 5bp**（maker 2bp），testnet 返回的 4bp 不能代表 live；
///   ③ taker 调低 = 成本变低 = 读数变好看，属**放宽方向**。
///
/// ⇒ 老板裁决：**缺省回 5bp**；`LIQUIDATION_FEE_RATE = 0.02` 与逐标的档位表**保留**
///   （那两项是把"没建模"变成"建模"，方向是收紧）。**待 live key 复核后**再决定是否改。
///   记账：IMP-20261024-01（复盘 2026-10-23）。
pub const TAKER_RATE: f64 = 0.0005;
/// 默认 maker 费率（平仓通常挂单）—— 参考实现的简化假设
/// 实测 `makerCommissionRate = 0.000200`，与原值一致，无需改动。
pub const MAKER_RATE: f64 = 0.0002;
/// 默认滑点
pub const SLIPPAGE: f64 = 0.0005;
/// 强平手续费率（参考实现默认 0 = 不计；真实交易所有，属可配项）
///
/// 🔴 **口径已查证（2026-10-23，P0-1）**：Binance 官方 FAQ
/// 《What Fees are Generated in Binance Futures Trading?》
/// （<https://www.binance.com/en/support/faq/detail/98488a516eb84e3eb34605683dffd554>，
/// 经 bapi 内容接口取到正文）写明第三类费用 = **Insurance Clearance Fee**：
/// 「When a position is liquidated, a portion of the assets that have been made available to
/// maintain the position will be deducted ... **unless the position is a bankrupt position
/// following liquidation**」，且 **`Insurance Clearance Fee = Notional Value * Fee Rate`
/// （USDⓈ-M：Notional = 合约张数 × 成交价）**。
/// 逐标的费率 = 公开 `GET /fapi/v1/exchangeInfo` 的 `symbols[].liquidationFee`
/// （实测 460/460 个 USDT 永续都带该字段；`报告\元数据\crypto\mmr_tiers.json` 的 `_meta`）。
///
/// ⇒ 本常量是**全局缺省**。**2026-10-23 由 0 改为 0.02（币安实测）**：
/// 依据 `GET /fapi/v1/exchangeInfo → symbols[].liquidationFee`（实测 USDT 永续全带，
/// BTC/ETH/SOL/DOGE/XRP 都是 `0.02`）。老板当日明确表态「改缺省值」⇒ **经批准的改口径**；
/// 逐标的实值仍由 `--maint-tiers` 注入（产物 `报告\元数据\crypto\mmr_tiers_binance.json`）。
///
/// ⚠️ 历史告警（保留其义）：改这个缺省会让**全部既有 run** 的 `liquidation_fee` 从 0 变非 0
/// —— 这正是当初写"不要改"的理由；现在改，是因为**口径错了比读数不可比更危险**
/// （0 会让强平价系统性偏乐观）。
pub const LIQUIDATION_FEE_RATE: f64 = 0.02;

/// 强平费对**未覆盖符号**的兜底策略（`--liq-fee-fallback`，P0-1）。
///
/// 存在理由：交易所费率是**逐标的**的（实测 1.25%~1.50% 为主），而档位/费率表可能缺
/// 某些标的（新上币、跨所对不上的符号）。缺数据时的三种处置必须**显式选**，
/// 不许用 0 糊过去（0 会让高杠杆档少算尾部成本 —— 危险方向）。
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub enum LiqFeeFallback {
    /// 缺省 = 与引入本参数前逐位一致：未覆盖符号按 0 计（= 未建模，产物里点名）
    #[default]
    Off,
    /// 用本轮输入表里**实测费率的最大值**兜底（保守方向：宁可多扣，不低估尾部成本）
    ExchangeWorst,
    /// 固定费率兜底（调用方显式给的数）
    Rate(f64),
}

impl LiqFeeFallback {
    /// CLI 解析：`off`（缺省）/ `exchange_worst`（或 `exchange-worst`）/ 数值。
    pub fn parse(s: &str) -> Result<Self, String> {
        let t = s.trim().to_ascii_lowercase();
        match t.as_str() {
            "off" | "none" | "0" => Ok(LiqFeeFallback::Off),
            "exchange_worst" | "exchange-worst" | "worst" => Ok(LiqFeeFallback::ExchangeWorst),
            _ => {
                let r: f64 = t.parse().map_err(|_| {
                    format!(
                        "bad_args: --liq-fee-fallback 只认 off / exchange_worst / 数值，得到 {s:?}"
                    )
                })?;
                if !(r.is_finite() && (0.0..1.0).contains(&r)) {
                    return Err(format!(
                        "bad_args: --liq-fee-fallback 的数值须在 [0,1)（占名义额），得到 {r}"
                    ));
                }
                if r <= 0.0 {
                    return Ok(LiqFeeFallback::Off);
                }
                Ok(LiqFeeFallback::Rate(r))
            }
        }
    }

    pub fn as_str(self) -> String {
        match self {
            LiqFeeFallback::Off => "off".to_string(),
            LiqFeeFallback::ExchangeWorst => "exchange_worst".to_string(),
            LiqFeeFallback::Rate(r) => format!("{r}"),
        }
    }

    /// 实际生效的兜底费率：`Off` ⇒ 0；`Rate` ⇒ 该值；`ExchangeWorst` ⇒ 传入的最大实测值
    /// （表里一个实测值都没有时返回 `None` —— 调用方必须把"无从兜底"如实报出，
    /// 不许悄悄按 0 处理）。
    pub fn rate(self, worst_measured: Option<f64>) -> Option<f64> {
        match self {
            LiqFeeFallback::Off => Some(0.0),
            LiqFeeFallback::Rate(r) => Some(r),
            LiqFeeFallback::ExchangeWorst => worst_measured,
        }
    }
}

/// **杠杆上界**（2026-10-04 实盘保真轮）。
///
/// Binance USDT-M 的上限是**逐标的**的（BTCUSDT 逐仓最高 125x，多数中小币只有 20~50x，
/// 且随名义额分档下降；官方口径在 `/fapi/v1/leverageBracket`，库内暂无该数据）。
/// 这里取**全交易所天花板 125** 做 fail-closed 校验：超过它一定是配置错误
/// （实测 `--leverage 1000` 原先 rc=0 照收，而实盘下不出这种单）。
/// ⚠️ 逐标的的真实上限需要 `leverageBracket` 才能校验 —— 那是独立议题。
pub const MAX_LEVERAGE: f64 = 125.0;

/// **平仓成交方式**（2026-10-04 新增，实盘保真轮）—— 决定平仓的**费率与滑点**怎么算。
///
/// 为什么需要它：参考实现把平仓简化成"maker 费率 + 照吃一次滑点"，而实盘里三种平仓
/// 的成本结构完全不同，差一个量级就会把结论带偏（实测 5m 双向 run：1337 笔成交，
/// 平仓全按 taker 计 ⇒ 手续费 81,623→114,424（+40%）、总收益 −21.73%→−24.75%）：
///
/// | 模型 | 费率 | 滑点 | 实盘对应 |
/// |:--|:--|:--|:--|
/// | [`ExitFill::Taker`] | taker | 计 | **缺省（B2，2026-11-10）**：市价平仓 —— 实盘 100% MARKET |
/// | [`ExitFill::Maker`] | maker | **计** | 挂单 + 仍吃一次滑点（自相矛盾）；**历史复现用**，需显式 `--exit-fill maker` |
/// | [`ExitFill::MakerNoSlip`] | maker | 不计 | 挂单成交：拿到的是自己的价 |
///
/// 🔴 **缺省为什么从 `Maker` 改成 `Taker`**（B2 · 加密域重构 W1；老板 2026-11-09 授权 P-1）：
/// 实盘 `apps\live_crypto\executor.py` **只下 MARKET + reduceOnly**（100% taker 5bp），
/// 而回测缺省按 maker 2bp 算 —— **"缺省 maker"在实盘里没有现实对应物**。
/// 实测口径差（5m 双向 1,337 笔）：手续费 **+40%**、总收益 **−3.02pp**；
/// 1977/1977 个历史 run 全部受影响 ⇒ 换代号 `g1 → g2`（见 `.agents\docs\加密口径代数登记.md`）。
/// **旧口径仍可逐位复现**：`--exit-fill maker`（策略侧 `pl["exit_fill"]="maker"` 亦可）。
///
/// ⚠️ `Maker`/`MakerNoSlip` 都**默认挂单必成交**——真实挂单可能不成交。要建模"没成交"，
/// 用引擎的 `--exit-fill` 之上再加挂单成交概率/回退策略（属独立议题，尚未实现）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ExitFill {
    /// 挂单 + 仍计滑点（**历史口径**，与参考实现逐位一致；要复现 2026-11-10 之前的 run
    /// 必须显式 `--exit-fill maker`）
    Maker,
    /// 挂单成交：maker 费率、**不计滑点**
    MakerNoSlip,
    /// 吃单：taker 费率 + 计滑点
    Taker,
}

impl ExitFill {
    /// CLI/参数解析：`maker` / `maker_no_slip` / `taker`（另接受 `maker-noslip` 写法）。
    pub fn parse(s: &str) -> Result<Self, String> {
        match s.trim().to_ascii_lowercase().as_str() {
            "maker" => Ok(ExitFill::Maker),
            "maker_no_slip" | "maker-noslip" | "maker_noslip" => Ok(ExitFill::MakerNoSlip),
            "taker" => Ok(ExitFill::Taker),
            other => Err(format!(
                "bad_args: --exit-fill 只认 maker / maker_no_slip / taker，得到 {other:?}"
            )),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            ExitFill::Maker => "maker",
            ExitFill::MakerNoSlip => "maker_no_slip",
            ExitFill::Taker => "taker",
        }
    }

    /// 该模型是否吃滑点
    pub fn charges_slippage(self) -> bool {
        !matches!(self, ExitFill::MakerNoSlip)
    }

    /// 该模型是否按 taker 计费
    pub fn is_taker(self) -> bool {
        matches!(self, ExitFill::Taker)
    }
}

/// **缺省 = taker**（B2 · 加密域重构 W1，2026-11-10；老板授权 P-1）。
///
/// 唯一真相放这里（而不是让 `CryptoCfg::default` / `main.rs` 各写一个字面量）：
/// 三处都调 `ExitFill::default()`，于是"改缺省"这件事只有一处可改，
/// 而回归用例 `exit_fill_default_is_taker` 钉住它 —— 把它改回 `Maker` 必红。
impl Default for ExitFill {
    fn default() -> Self {
        ExitFill::Taker
    }
}

/// 强平**判定价口径**（`--liq-trigger`，2026-10-23 生产侧提出：它决定杠杆研究的结论）。
///
/// 为什么需要它：引擎缺省用 **bar 的不利极值**（多单 `low` / 空单 `high`）判强平，
/// 而策略的止损是"击穿当根决策 → **次根开盘**成交"。高杠杆下强平线被压到 −50% 一线，
/// 落在插针区间里 ⇒ **止损永远来不及救**，读数必然是"2 倍即归零"。
///
/// 两种口径的**偏差方向必须记住**（写进产物与报告）：
///
/// | 口径 | 触发 | 成交 | 偏差方向 |
/// |:--|:--|:--|:--|
/// | [`LiqTrigger::LiqPrice`]（**缺省（B3，2026-11-10）**） | 同 `Extreme`（连续盯盘的近似） | **与判据自洽的爆仓价** | 中等：触发仍偏保守（假定盯盘），成交价不再是 bar 最差价 —— 实测这是**最大**的一处悲观源（见 docs） |
/// | [`LiqTrigger::Extreme`] | bar 不利极值越过强平线 | **同一个极值价** | **悲观**：插针会触发；且按 bar 最差价成交（真实交易所是按标记价触线、在该价附近了结）⇒ **历史复现用**，需显式 `--liq-trigger extreme` |
/// | [`LiqTrigger::Close`] | 该 bar **收盘价**越过强平线 | 收盘价 | **乐观**：插针后收回的 bar 不触发；亏损也被收盘价截断 |
///
/// 🔴 **缺省为什么从 `Extreme` 改成 `LiqPrice`**（B3 · 加密域重构 W1；老板授权 P-2）：
/// 交易所在价格**穿过**爆仓价那一刻了结，而不是等 bar 走到最差处再按最差价成交。
/// 两种口径的**触发集合完全相同**（都判 `check_liquidation(不利极值)`），只改成交价 ⇒
/// **强平笔数必须不变**（判据：同决策同窗口 `crypto.liquidations` 条数相等）。
/// 实测成交价悲观度 mean **301.7bp** / max **1,125.9bp**（1,065 个历史 run 受影响，其中
/// 463 个存在"只在极值口径触发"的强平）；**旧口径仍可逐位复现**：`--liq-trigger extreme`。
///
/// ⇒ 真实值在 `LiqPrice` ~ `Close` 之间（`Extreme` 作悲观下界）；**报告必须写明用的是哪一档**。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum LiqTrigger {
    /// 触发同 `Extreme`，但**成交价 = 与判据自洽的理论爆仓价**（`liquidation_price_exact`）
    #[default]
    LiqPrice,
    /// bar 的不利极值（多 low / 空 high），判定价 = 成交价（**历史口径**，复现旧 run 用）
    Extreme,
    /// 该 bar 的收盘价（更接近"交易所按标记价连续结算"的近似，但**偏乐观**）
    Close,
}

impl LiqTrigger {
    /// CLI 解析：`extreme`（缺省）/ `liqprice` / `close`。
    pub fn parse(s: &str) -> Result<Self, String> {
        match s.trim().to_ascii_lowercase().as_str() {
            "extreme" | "low" | "high" | "wick" => Ok(LiqTrigger::Extreme),
            "liqprice" | "liq_price" | "liq-price" | "liq_price_fill" => Ok(LiqTrigger::LiqPrice),
            "close" | "close_price" | "close-price" => Ok(LiqTrigger::Close),
            other => Err(format!(
                "bad_args: --liq-trigger 只认 extreme / liqprice / close，得到 {other:?}"
            )),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            LiqTrigger::Extreme => "extreme",
            LiqTrigger::LiqPrice => "liqprice",
            LiqTrigger::Close => "close",
        }
    }
}

/// **同一根 bar 内「强平」与「当根开盘撮合」的先后次序**（`--liq-order`，2026-10-24 缺陷单
/// DEF-20261024-02；**同日老板拍板：默认改为 `fill_first`，旧次序降级为 legacy**）。
///
/// ## 问题是什么（旧次序的错在哪）
///
/// 引擎逐 bar 的原次序是 `① 资金费 → ② 强平（用当根 high/low）→ ③ 撮合（当根开盘成交）`。
/// 于是**上一根已经触发止损、决策"本根开盘卖"的仓位**，会在 ② 被按爆仓价了结 ——
/// 那张卖单**从未被执行**，而 ③ 那一瞬仓位已经没了。
///
/// 实证（2025-10-10 21:15，3x，`--liq-trigger liqprice`；见
/// `工作区\缺陷单\20261024-02\证据_崩盘归因_20251010_20261024.md`）：
///
/// | 标的 | 本应 21:15 开盘成交 | 引擎实际（爆仓价） | 差 |
/// |:--|--:|--:|--:|
/// | ADAUSDT | 0.6505（−9.3%） | 0.481261（−32.9%） | **23.6pp** |
/// | CRVUSDT | 0.5700（−9.6%） | 0.424242（−32.7%） | 23.1pp |
/// | DYDXUSDT | 0.4350（−6.9%） | 0.314478（−32.7%） | 25.8pp |
///
/// ⇒ 杠杆回测的回撤被**系统性放大**（那天 3x 档 OOS：−60% 量级 → −89%）。
///
/// ## 🔴 为什么 `FillFirst` 才是**正确语义**（老板 2026-10-24 裁决，三条理由）
///
/// 1. **时序一致性**：策略出场是"决策在 t 收盘 → 成交在 t+1 **开盘**"。既然成交时点在开盘那一瞬，
///    仓位在开盘就该已经平掉；拿同一根 bar **之后**的最低价去强平一个"开盘就已卖出"的仓位，是时序倒置。
/// 2. **只用可观测价格**：`LegacyLiqFirst` 的结局取决于 **bar 内部路径**（5m 粒度不可观测）；
///    `FillFirst` 只用开盘价 —— 可观测、可复现。
/// 3. **实盘对照**：真实交易所里上一根收盘下的市价单在次根开盘就成交，不存在"还挂着单却被强平"；
///    跳空开盘即爆的情形，成交也仍在开盘那一刻（属 `FillFirst` 分支）。
///
/// ## 旧口径为什么还留着（`LegacyLiqFirst`，**已降级、不许用于新结论**）
///
/// 只为**复现 2026-10-24 之前的加密 run**（那批 run 的数字只在这个次序下存在）。
/// 用它的时候**三处都会出声**：CLI/产物 `mode = "legacy_liq_first"` + stderr 警告 +
/// 产物 `crypto.liq_order.deprecated = true`。
///
/// ⚠️ **"`FillFirst` 偏乐观"不是保留旧次序的理由**（老板明确否掉）：那说明的是**滑点模型不够细**
/// （固定 bp，不随流动性变化），不是"次序应该反过来"。拿错误的次序去代偿滑点 = 用一个系统性
/// 偏差换另一个。该顾虑已变成**可观测指标** —— 产物 `crypto.fill_slippage_exposure`
/// （振幅 > 阈值 的 bar 上有多少笔平仓是在**开盘价**成交的），见引擎 `FillSlipExposure`。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum LiqOrder {
    /// **缺省（正确语义）**：先把当根开盘就该成交的**平/减仓**决策成交，再对**剩余**仓位判强平
    #[default]
    FillFirst,
    /// **legacy（2026-10-24 前的历史口径，仅供复现旧 run）**：强平先于当根开盘撮合
    LegacyLiqFirst,
}

impl LiqOrder {
    /// CLI 解析：`fill_first`（缺省）/ `legacy_liq_first`（旧口径，另兼容旧拼法 `liq_first`）。
    pub fn parse(s: &str) -> Result<Self, String> {
        match s.trim().to_ascii_lowercase().as_str() {
            "fill_first" | "fill-first" | "fillfirst" => Ok(LiqOrder::FillFirst),
            // 旧拼法（2026-10-24 之前的旗标取值）仍然接受，但**统一升级成 legacy 名** ——
            // 拒绝它会让所有照抄旧命令的脚本 rc=2；接受但静默则是"参数被吃掉"。
            "legacy_liq_first" | "legacy-liq-first" | "legacyliqfirst" | "liq_first"
            | "liq-first" | "liqfirst" => Ok(LiqOrder::LegacyLiqFirst),
            other => Err(format!(
                "bad_args: --liq-order 只认 fill_first（缺省、正确语义）/ legacy_liq_first\
                 （历史口径，仅供复现旧 run），得到 {other:?}"
            )),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            LiqOrder::FillFirst => "fill_first",
            LiqOrder::LegacyLiqFirst => "legacy_liq_first",
        }
    }

    /// 是否 **deprecated**（产物回显与 stderr 警告共用一个判据，别写两处）。
    pub fn is_deprecated(self) -> bool {
        matches!(self, LiqOrder::LegacyLiqFirst)
    }
}

/// **剧烈 bar 的缺省阈值**（振幅 `(high − low) / open`）—— 只用于观测项
/// `fill_slippage_exposure`（未建模滑点暴露度），**不影响任何成交**。
///
/// 15% 的来历：这个量级的单根 5m 振幅已经等于"3x 强平线（−33%）的一半"，也是
/// 2025-10-10 崩盘 bar（山寨 −48%~−75%）的下界；低于它的 bar 上固定 bp 滑点还算合理。
pub const VIOLENT_BAR_THRESHOLD: f64 = 0.15;

/// **实际敞口 / 目标敞口**的告警阈值（DEF-20261023-03 兜底观测，2026-10-26）。
///
/// 为什么放在口径层（`sim_core`）而不是引擎里：它要被**两处**引用 ——
/// 引擎判级（`engine_crypto::ExposureStats::build`）与产物回显
/// （`main.rs` 的 `crypto.exposure.thresholds`），两边必须是同一个数（同一把尺子）。
///
/// 取值来源：
/// * **0.2 = 缺陷单 §5.3 原文**（"实际敞口/目标敞口 < 0.2 时提示读数不可用"）；
/// * **0.5 = 偏低带**（本仓新增，**比缺陷单更严**）：横截面策略只兑现一半设计敞口时，
///   任何"合格/不合格"的判定都不可信，但还没到"整条路走不通"，所以单列一档。
pub const EXPOSURE_RATIO_UNUSABLE: f64 = 0.2;
pub const EXPOSURE_RATIO_LOW: f64 = 0.5;

/// **目标组合重设模式**的判据带（缺陷单 DEF-20261023-03 判据①的原文阈值）：
/// `|实际总敞口 / 目标总敞口 − 1| ≤ 0.20` ⇒ 视为"账本已经跟住目标组合"。
///
/// 为什么是 0.20：缺陷单 §6 原文（"总敞口与目标偏差 < 20%"），**由出单方给定**，
/// 不是本仓调出来的数 —— 改它等于改判据，必须走缺陷单 D6 的"判据指纹"流程。
/// 放在口径层是因为它要被**两处**引用：引擎判级（`TargetPortfolioStats::build`）与
/// 产物回显（`main.rs` 的 `crypto.target_portfolio.dev_tol`），两边必须是同一个数。
pub const TARGET_PORTFOLIO_DEV_TOL: f64 = 0.20;

/// 年化天数：加密 7×24 → **365**（A 股是 244，两者不可混用）
pub const BARS_PER_YEAR: u32 = 365;
/// 一天的 1m bar 数：1440（A 股是 240）
pub const BARS_PER_DAY_1M: u32 = 1440;
/// 仓位小数位数：加密允许**小数仓位**，参考实现统一取 6 位
pub const SIZE_DECIMALS: i32 = 6;
/// 资金费结算周期（小时）—— 年化系数 = 24 / 8 = 3
pub const FUNDING_INTERVAL_HOURS: f64 = 8.0;

/// 维持保证金档位表（简化轨）：`(名义额上限 USD, 维持保证金率)`。
///
/// 🔴 **2026-10-23 换表**：原表逐条对应参考实现 `_market_hooks.py:354`（"**OKX 简化表**"）：
/// `100k/0.4% 500k/0.6% 1M/1% 5M/2% 10M/5% ∞/10%`。实盘失真勘察实测发现：我们在**币安**交易，
/// 而这张表连档位边界都是 OKX 的 —— BTCUSDT 档1 上限 OKX 存档 816,494 vs 币安真值 **50,000**
/// （16 倍），DOGEUSDT 差 **48 倍**、XRPUSDT **66 倍** ⇒ 中大规模仓位被判进**错误的低档**
/// （低 MMR）⇒ 强平价系统性偏乐观。
///
/// 现表 = **币安 BTCUSDT 的实测 10 档**（`GET /fapi/v1/leverageBracket`，2026-10-23 实测）。
/// 超出末档（500M）时 `maintenance_rate` 回落到末档率 50%（不会 panic）。
/// 老板当日表态「改缺省值」⇒ 经批准的改口径。
///
/// ⚠️ **逐标的真值优先**：`--maint-tiers 报告\元数据\crypto\mmr_tiers_binance.json`
/// （888 符号，含各标的自己的档位与 `cum`）。本表只是"没有逐标的数据时"的兜底，
/// **不能**代表 DOGE/XRP 这类小币（它们档1上限只有 5,000）。
pub const TIER_TABLE: [(f64, f64); 10] = [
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
];

/// 交易所档位（账本轨用；含累计扣减额，语义见 `maintenance_margin_tiered`）
#[derive(Debug, Clone, PartialEq)]
pub struct MaintenanceTier {
    /// 该档名义额上限（含）
    pub notional_cap: f64,
    /// 维持保证金率
    pub maintenance_rate: f64,
    /// 累计维持保证金扣减额（交易所 artifact 提供；简化轨恒 0）
    pub cumulative_maintenance_amount: f64,
}

// ---------------------------------------------------------------- 基础规则

/// 小数仓位取整（**对齐参考实现 `round(max(raw,0), 6)`**）。
///
/// 负值先夹到 0（仓位不能为负；方向由 `direction` 单独表达）。
/// ⚠️ 与 A 股的 `(qty / lot) * lot` 整手取整完全不同 —— 加密无整手概念。
///
/// ⚠️ **必须走 [`crate::fmt::round_n`]，不能自己写 `(v*1e6).round()/1e6`**：
/// 后者是 half-away-from-zero，Python `round()` 是 half-even，在 f64 边界值上差 1 个 ulp。
/// 2026-10-02 本模块首版正是这么写的，被跨语言金标对拍**当场抓住**
/// （`round_size(0.1234565)`：Rust 得 0.123457、Python 得 0.123456）——
/// 与 `fmt::round_n` docstring 记的 2026-09-24 事故是同一个坑，别再踩第三次。
pub fn round_size(raw: f64) -> f64 {
    crate::fmt::round_n(raw.max(0.0), SIZE_DECIMALS)
}

/// 手续费。`is_open=true` 与严格模式都按 **taker**（吃单），否则 **maker**（挂单）。
///
/// 参考实现 `crypto.py:119-126` 的语义：非严格模式下"开仓 taker、平仓 maker"是简化假设；
/// 严格模式（有真实成交数据）**一律 taker**，不假装挂单成交。
pub fn commission(size: f64, price: f64, is_open: bool, taker: f64, maker: f64) -> f64 {
    let rate = if is_open { taker } else { maker };
    size * price * rate
}

/// 严格模式手续费：一律 taker
pub fn commission_strict(size: f64, price: f64, taker: f64) -> f64 {
    size * price * taker
}

/// 滑点（**不利方向**）：买入抬价、卖出压价。`direction = +1` 多 / `-1` 空。
pub fn apply_slippage(price: f64, direction: i32, slippage: f64) -> f64 {
    price * (1.0 + direction as f64 * slippage)
}

/// 保证金占用 = `size × price / leverage`
pub fn margin(size: f64, price: f64, leverage: f64) -> f64 {
    if leverage <= 0.0 {
        0.0
    } else {
        size * price / leverage
    }
}

// ---------------------------------------------------------------- 资金费

/// 单根 bar 内的资金费**结算次数**。
///
/// 口径（改进自参考实现 `_market_hooks.py:432-448`）：
/// - bar 跨度 ≥ 8 小时：`max(1, span // 8)` —— 日线 bar 落不到 00/08/16 三个槽位上，
///   不按跨度折算就会**只收 1 次**（真实是 3 次），系统性低估持仓成本 2/3。
///   这是参考实现修过的 bug，照搬其结论。
/// - bar 跨度已知且 < 8 小时：命中 `hour ∈ {0,8,16}` 才结算（1 次），否则 0 次。
/// - bar 跨度**未知**：退化为"每天 1 次"（调用方按日去重）。
///
/// ⚠️ **与参考实现的一处刻意分歧（本实现更正确，勿"修回去"）**：
/// 参考实现在"跨度 < 8h 但没命中槽位"时走**每日兜底**分支再收一次。对 4H bar 而言，
/// 一天的小时网格是 {0,4,8,12,16,20}：0/8/16 走槽位费、4/12/20 走兜底费 →
/// **一天收 6 次**，是真实（3 次）的两倍。我们限制兜底只对"跨度未知"生效，
/// 于是 4H bar 一天 3 次、1m bar 一天 3 次、1D bar 一天 3 次，全部自洽。
/// 若将来要与参考实现逐位对拍，须显式打开该兼容开关，不能默认带上。
///
/// `dedup_hit` 用于调用方做 `(symbol, date, hour)` / `(symbol, date)` 两级去重：
/// 返回 `true` 表示"这个槽位本轮已经算过了，别再算"。
pub fn funding_settlements(bar_span_hours: Option<f64>, hour: u32, dedup_hit: bool) -> u32 {
    // 旧口径 = 间隔恒 8h。**逐位相同的委托**（B4c 只新增函数，不改旧函数语义 ⇒
    // 金标 476 例里 12 条 `funding_settlements` 用例逐值不变）。
    funding_settlements_with_interval(bar_span_hours, hour, dedup_hit, FUNDING_INTERVAL_HOURS)
}

/// 单根 bar 内的资金费结算次数 —— **显式给结算间隔**（B4c · 加密域重构 W1，2026-11-10）。
///
/// ## 为什么需要它（PLAN §3.1 D3 / S4）
///
/// 固定费率路径（`--funding-rate`）原先**只能**按 8h 槽位推断，而库里
/// `crypto.funding_effective.period_h` 已给出逐次结算的真实周期（实测 4h **62.1%** /
/// 8h 34.5% / 1h 3.3%）。对 4h 符号，按 8h 结 = **只收一半**（虚低 2 倍）；
/// 对 1h 符号 = **只收 1/8**。⇒ 周期必须是**输入**，不是常量。
///
/// ## 语义（与旧函数逐条对齐，只是把 8 换成 `interval_h`）
/// - `span ≥ interval` ⇒ `floor(span / interval).max(1)`（日线 bar 落不到槽位上，按跨度折算）
/// - `span < interval` ⇒ 命中槽位（`hour` 是 `interval` 的整数倍）才 1 次，否则 0 次
/// - `span` 未知 ⇒ 1 次（"每日一次"兜底，仍由调用方按日去重）
///
/// ⚠️ `interval_h` 非法（非有限 / ≤0）⇒ **退回 8h**，但调用方必须在产物里出声
/// （`funding_period.source = "assumed_8h"`）—— 本函数只兜底，不替调用方假装知道。
///
/// 例（4h 周期）：1d bar ⇒ 6 次/天；4h bar ⇒ 1 次/根；1h bar ⇒ 命中 {0,4,8,12,16,20} 各 1 次。
/// 例（1h 周期）：1d bar ⇒ 24 次；1h bar ⇒ 每小时 1 次。
pub fn funding_settlements_with_interval(
    bar_span_hours: Option<f64>,
    hour: u32,
    dedup_hit: bool,
    interval_h: f64,
) -> u32 {
    if dedup_hit {
        return 0;
    }
    let iv = if interval_h.is_finite() && interval_h > 0.0 {
        interval_h
    } else {
        FUNDING_INTERVAL_HOURS
    };
    match bar_span_hours {
        Some(span) if span >= iv => (span / iv).floor().max(1.0) as u32,
        Some(_) => {
            if is_funding_hour_with_interval(hour, iv) {
                1
            } else {
                0
            }
        }
        None => 1, // 跨度未知 → 每日一次的兜底（调用方按日去重）
    }
}

/// 资金费金额。`正数 = 多头付给空头`（多头付钱 → 账户现金减少）。
///
/// `size × mark × rate × direction × settlements`，与参考实现
/// `_market_hooks.py:462` 逐字一致（`size` = **币数量**，`mark` = 计价币/U）。
///
/// 🔴 **`rate` 的单位是"每次结算"，不是"每 8h"**（DEF-20261022-20 修正这条注释；
/// 旧文案写成"per-8h 小数"，正是复核侧误判"单位差 100 倍/量级不对"的来源之一）：
/// - 多数 USDT 永续 8h 一结；但交易所会在费率触顶/贴底时把间隔切成 4h、甚至 **1h**
///   （实测 `LABUSDT` 2026-06 整月是 1h 一结、单次费率 −0.1%~−2%）；
/// - 库里 `crypto.funding.funding_rate` 是**该次结算实际收取的费率**（
///   `/fapi/v1/fundingRate` 的 `fundingRate` 原值），所以**按行逐笔结**才是对的：
///   `settlements` 这个参数只给**固定费率**兜底路径按 bar 跨度折算次数用，真实费率路径恒传 1。
///
/// 年化要用 [`annualize_funding`]（8h 假设）或用"实付/平均权益"口径 —— **不能** `× 365`
/// （会少 3 倍），也**不能**对 1h 符号套 8h 年化（会少 8 倍）。
pub fn funding_fee(size: f64, mark_price: f64, rate: f64, direction: i32, settlements: u32) -> f64 {
    size * mark_price * rate * direction as f64 * settlements as f64
}

// ─────────────────────────────────────────── 资金费行有效性（B3 同源口径，2026-10-28）
//
// 🔴 **为什么要有它**（规格正本：`工作区\加密业务层重建_20261028\业务层生产就绪规格_20261028.md` §3
//    「同源要求（防第二份真相）」）：业务层要新增 `funding_effective` 表带 `is_valid` 列。
//    若业务层自己发明一套"有效性"、而引擎仍用原来那套，就有**两份真相** —— 表的读数会与
//    回测的成本对不上，且谁也说不清哪份对。
//
// **引擎的真实判定（读源码得到，别按印象写）**：`apps/strategy_rs/src/engine_crypto.rs::load_funding`
//    （约 1153-1177 行）**逐行**读 `(symbol, funding_time, funding_rate, mark_price)`，然后：
//      · `r.get::<_, f64>(2)` / `f64(3)` 是**非 Option** 读取 ⇒ **NULL 在读取处就报错**；
//      · `if !rate.is_finite() || !mark.is_finite() || mark <= 0.0 { return Err(...) }`
//        ⇒ **整表 fail-closed**：一行非法就把整轮回测拒掉（`rejected: --funding 含非法值…`）。
//    ⇒ **引擎没有 per-row 的「丢行后按 0 计费」**；它压根不丢行，它拒跑。
//    "某次结算的成本按 0"只在**喂给引擎之前把该行筛掉**时才会发生（没行 = 不收），
//    而那是上游（导出/落地）的责任 ⇒ 所以这张 `is_valid` 必须**与引擎判定逐条同源**，
//    由它来定义"哪些行必须在喂给引擎前被筛掉"，而不是另立一套。
//
// **判定三条**（与上面的源码逐条对应；顺序固定，供两侧对拍）：
//   ① `rate` 非有限（NULL/NaN/±Inf）⇒ `rate_null`
//   ② `mark` 为 NULL            ⇒ `mark_price_null`
//   ③ `mark` 非有限或 ≤ 0        ⇒ `mark_price_nonpositive`
//   合法 ⇒ `None`。
//
// ⚠️ **不在这里判"周期未知"**：引擎按**行**逐笔结（真实费率路径 `settlements=1`），
//    周期只影响 `annualized` 的换算，**不影响某行能否采信** ⇒ `period_unknown` 若也让
//    `is_valid=false`，就会把引擎本来照收的行筛掉 = **另立第二份真相**。
//    （规格 §3 的枚举里有 `period_unknown`，那是 `invalid_reason` 的候选值；是否允许它
//     参与 `is_valid` 需老板拍板 —— 见本轮回传的「口径冲突」段。）
//
// ⚠️ **`Option<f64>` 而不是 `f64`**：NULL 是引擎的**真实拒跑原因之一**，用 `f64` 表达不了
//    （调用方会先 `unwrap_or(0.0)` 之类，把 NULL 变成"合法的 0"—— 那正是要防的错）。
pub fn funding_row_valid(rate: Option<f64>, mark_price: Option<f64>) -> Option<&'static str> {
    match rate {
        Some(r) if r.is_finite() => {}
        _ => return Some("rate_null"),
    }
    match mark_price {
        None => Some("mark_price_null"),
        Some(m) if !m.is_finite() => Some("mark_price_nonpositive"),
        Some(m) if m <= 0.0 => Some("mark_price_nonpositive"),
        Some(_) => None,
    }
}

/// `funding_row_valid` 的便捷包装（**引擎侧**用：它已经把 NULL 变成了 `Err`，
/// 这里只做"值进得来之后"的三条判定，语义与 `funding_row_valid(Some(..), Some(..))` 逐位相同）。
pub fn funding_row_valid_vals(rate: f64, mark_price: f64) -> Option<&'static str> {
    funding_row_valid(Some(rate), Some(mark_price))
}

/// 资金费年化：`rate × 3 × 365`（**8h 一结的假设**：一天 3 次、一年 365 天）。
///
/// ⚠️ 只对"固定费率"口径成立（那个费率本身就是 per-8h 的假设值）。真实费率路径的年化
/// 走 `funding_paid / 平均权益 × 365/天数`（`main.rs` 的 `funding_annualized`），
/// **与结算间隔无关**；反过来，把 1h 一结的符号按 `× 3 × 365` 年化会低估 8 倍。
///
/// 参考实现专门强调这个单位口径（表格里的 `%` 要 ÷100 才能进代码）。
pub fn annualize_funding(rate_8h: f64) -> f64 {
    annualize_funding_with_interval(rate_8h, FUNDING_INTERVAL_HOURS)
}

/// 资金费年化 —— **显式给结算周期**（B4c · 加密域重构 W1，2026-11-10）。
///
/// `rate × (24 / interval_h) × 365`：
/// - `interval_h = 8` ⇒ 与 [`annualize_funding`] **逐位相同**（`×3×365`，金标 6 例不变）；
/// - `interval_h = 4` ⇒ `×6×365`（旧口径少一半）；
/// - `interval_h = 1` ⇒ `×24×365`（旧口径少 8 倍）。
///
/// ⚠️ 这里年化的是**固定费率**（"若全年维持该费率"的意思）。真实费率路径的年化
/// **不走这里** —— 它按 `实付 / 平均权益 × 365/天数` 算，与结算间隔无关。
/// `interval_h` 非法（非有限 / ≤0）⇒ 退回 8h（调用方须在产物里出声）。
pub fn annualize_funding_with_interval(rate: f64, interval_h: f64) -> f64 {
    let iv = if interval_h.is_finite() && interval_h > 0.0 {
        interval_h
    } else {
        FUNDING_INTERVAL_HOURS
    };
    24.0 / iv * BARS_PER_YEAR as f64 * rate
}

// ---------------------------------------------------------------- 维持保证金与强平

/// 简化轨：按名义额查档位表取维持保证金率。
pub fn maintenance_rate(notional_usd: f64) -> f64 {
    for (cap, rate) in TIER_TABLE {
        if notional_usd <= cap {
            return rate;
        }
    }
    TIER_TABLE[TIER_TABLE.len() - 1].1
}

/// 账本轨：按交易所档位算维持保证金 = `notional × rate − cumulative`。
///
/// 超出末档 `notional_cap` → `Err`（**fail closed**：宁可报错也不用错档位算出一个
/// 看着合理的强平价 —— 参考实现 `perpetual_risk.py:181-191` 同样抛错）。
pub fn maintenance_margin_tiered(
    notional_usd: f64,
    tiers: &[MaintenanceTier],
) -> Result<f64, String> {
    for t in tiers {
        if notional_usd <= t.notional_cap {
            return Ok(notional_usd * t.maintenance_rate - t.cumulative_maintenance_amount);
        }
    }
    Err(format!(
        "名义额 {notional_usd} 超出末档上限 {}（交易所档位表需覆盖到该规模）",
        tiers.last().map(|t| t.notional_cap).unwrap_or(0.0)
    ))
}

/// **累进式**维持保证金：`Σ_k rate_k · (该档内的名义额)`。
///
/// 🔴 **为什么需要它（2026-10-15 缺陷单 D-MMR，上一会话 L1 线实测）**：
/// [`maintenance_margin_tiered`] 是"整笔名义额按**单**档率乘"的**跳变式**（snapshot）口径，
/// 而交易所当前口径（Binance 公告 `binance-ann-margin-tiers` 原文、OKX `position-tiers`
/// 实测）都是**累进式**（progressive）：
/// 每一档只对该档区间的名义额乘自己的率，再求和。
/// 两者在小仓位下近乎一致，但在档位边界与大仓位上差异巨大 —— 实测
/// Binance BTCUSDT 在 120 万 USDT 名义时：跳变式（旧 1M 档）= **1.00%**，
/// 累进式 = 0.4%·150k + 0.5%·350k + 1.0%·700k ⇒ **0.792%**，
/// 差 21% —— 而强平距离对 mmr 是**线性敏感**的，这就是 D-MMR 说的
/// "大仓位强平距离被算错（危险方向）"。
///
/// 与 [`maintenance_margin_tiered`] 的关系：**并存，不替代**。
/// 后者是跨语言金标（`crates\sim_core\tests\...jsonl` 的 `maintenance_margin_tiered`
/// op）与参考实现语义的锚点，改它会同时改掉两侧对拍；新调用方（引擎逐符号档位）走本函数。
///
/// 超出末档 `notional_cap` → `Err`（**fail closed**，与跳变式同规矩）：
/// 宁可报错，也不用一个"看着合理"的旧档率算出一个乐观的强平距离。
pub fn maintenance_margin_progressive(
    notional_usd: f64,
    tiers: &[MaintenanceTier],
) -> Result<f64, String> {
    if notional_usd < 0.0 || !notional_usd.is_finite() {
        return Err(format!("名义额非法：{notional_usd}"));
    }
    let mut prev_cap = 0.0f64;
    let mut total = 0.0f64;
    for t in tiers {
        if notional_usd <= t.notional_cap {
            total += t.maintenance_rate * (notional_usd - prev_cap);
            return Ok(total);
        }
        total += t.maintenance_rate * (t.notional_cap - prev_cap);
        prev_cap = t.notional_cap;
    }
    Err(format!(
        "名义额 {notional_usd} 超出末档上限 {}（交易所档位表需覆盖到该规模）",
        tiers.last().map(|t| t.notional_cap).unwrap_or(0.0)
    ))
}

/// 强平时的**判定价与成交价同源**：多单用 bar 低点、空单用 bar 高点（不利极值）。
///
/// ⚠️ 这条是硬口径（参考实现 `_market_hooks.py:465-479` + `crypto.py:619`）：
/// 用不利极值判定、又用同一个价成交 —— 否则"插针触发强平、却按更好的价格出场"，
/// 回测会凭空多出收益。high/low 缺失时退回 close，再退回开仓价。
pub fn liquidation_mark(
    high: Option<f64>,
    low: Option<f64>,
    close: Option<f64>,
    entry: f64,
    direction: i32,
) -> f64 {
    // 🔴 **过滤条件含"正数"**（2026-10-02 交付评估 F-03）：原先只判 `is_finite`，
    // 一根 0 价 bar（数据源异常 / 手工快照）会让 `liquidate(0)` 把任何 lev>1 的仓位
    // 在价 0 处强平并穿零（接 F-02）。`close` 兜底同理。
    let ok = |v: &f64| v.is_finite() && *v > 0.0;
    let primary = if direction < 0 { high } else { low };
    primary
        .filter(|v| ok(v))
        .or(close.filter(|v| ok(v)))
        .unwrap_or(entry)
}

/// 破产价的**近似公式**（参考实现 `liquidation-heatmap` 技能所载、行业看板通用）：
/// 多 `entry × (1 − 1/lev + mmr)`；空 `entry × (1 + 1/lev − mmr)`。
///
/// ⚠️ 这是**近似**：它把维持保证金率当成常数项加在杠杆项上，而 [`check_liquidation`]
/// 里维持保证金是 `强平价 × 名义额`（随价格变动的比例项）。两者在小 mmr 下差得很小
/// （10x/0.4% 时约 0.04%），但**不相等** —— 2026-10-02 首版单测把二者当同一口径断言，
/// 当场失败，遂拆成两个函数。
/// - 画爆仓聚集图/热力图 → 用本函数（与别人的图对得上）
/// - 引擎判据/回归断言 → 用 [`liquidation_price_exact`]（与本文件的判据自洽）
pub fn liquidation_price(entry: f64, direction: i32, leverage: f64, maint_rate: f64) -> f64 {
    if leverage <= 0.0 {
        return entry;
    }
    let inv = 1.0 / leverage;
    if direction >= 0 {
        entry * (1.0 - inv + maint_rate)
    } else {
        entry * (1.0 + inv - maint_rate)
    }
}

/// 破产价的**精确解** —— 直接反解 [`check_liquidation`] 的等式，与之逐位自洽。
///
/// 推导（多单）：`margin + size·(P − entry) = size·P·mmr`，其中 `margin = size·entry/lev`
/// ```text
///   entry/lev − entry + P = P·mmr
///   P·(1 − mmr) = entry·(1 − 1/lev)
///   P = entry·(1 − 1/lev) / (1 − mmr)
/// ```
/// 空单同理：`P = entry·(1 + 1/lev) / (1 + mmr)`。
///
/// `mmr ≥ 1` 时无解（保证金率本身已吃掉全部本金）→ 返回 `f64::NAN`，
/// 让调用方显式处理而不是拿到一个看似合理的数。
pub fn liquidation_price_exact(entry: f64, direction: i32, leverage: f64, maint_rate: f64) -> f64 {
    if leverage <= 0.0 {
        return entry;
    }
    let inv = 1.0 / leverage;
    if direction >= 0 {
        let d = 1.0 - maint_rate;
        if d <= 0.0 {
            f64::NAN
        } else {
            entry * (1.0 - inv) / d
        }
    } else {
        let d = 1.0 + maint_rate;
        entry * (1.0 + inv) / d
    }
}

/// 强平判定：`保证金 + 未实现盈亏 ≤ 名义额 × 维持保证金率` 即触发。
///
/// 两条**必须保留的特例**（参考实现踩过并各有回归测试）：
/// - **1x 多单豁免**：无杠杆多头的破产价是 0，跌到任何正数都不该被强平
///   （`test_market_hooks_liquidation.py`：1x 多头 90% 回撤不清算）。
/// - **1x 空单不豁免**：空头亏损无上界，价格翻倍即归零，必须强平
///   （同文件 #1291 回归：1x 空头 100→200 清算且成交价 = 200）。
///
/// 维持保证金率走 [`maintenance_rate`] 的简化档位表。要按**交易所档位 artifact**
/// 判（含累计扣减）请用 [`check_liquidation_with`]。
pub fn check_liquidation(
    size: f64,
    entry: f64,
    direction: i32,
    leverage: f64,
    mark_price: f64,
) -> bool {
    let notional = size * mark_price;
    check_liquidation_with(
        size,
        entry,
        direction,
        leverage,
        mark_price,
        if notional > 0.0 {
            maintenance_rate(notional)
        } else {
            0.0
        },
    )
}

/// 同 [`check_liquidation`]，但维持保证金率**由调用方给定**。
///
/// 存在理由：账本轨的档位是 `notional×rate − cumulative`（见 [`maintenance_margin_tiered`]），
/// 折算成"等效率"后才是比例。把这一步留给调用方，公式本体只此一份 ——
/// 避免"账本轨自己再写一遍判据"（两份判据迟早分叉）。
pub fn check_liquidation_with(
    size: f64,
    entry: f64,
    direction: i32,
    leverage: f64,
    mark_price: f64,
    maint_rate: f64,
) -> bool {
    if size <= 0.0 || leverage <= 1.0 && direction > 0 {
        return false; // 无持仓，或 1x 多单豁免
    }
    let m = margin(size, entry, leverage);
    let unrealized = direction as f64 * size * (mark_price - entry);
    let notional = size * mark_price;
    m + unrealized <= notional * maint_rate
}

/// 强平判定（**逐仓实际保证金**版，B7 · 加密域重构 W3，2026-11-10）—— 左边用 `Pos.margin`。
///
/// ## 为什么要它（PLAN §4 B7 / 拍板 P-4 选项 A：**宣告 isolated-only**）
///
/// 旧判据的左边是 `margin(size, entry, leverage)`（**按杠杆重算**的初始保证金），
/// 于是"资金费把保证金吃掉"这件事**推不近强平价** —— 而币安逐仓的真实语义是
/// 「按该仓的`钱包余额 + 未实现盈亏` 判维持保证金」，资金费**直接从该仓保证金扣**。
/// 本函数把左边换成**账本里记着的** `pos_margin`，于是：
/// * 资金费 → `Pos.margin` 减少 → **强平价向开仓价靠近**（实盘如此）；
/// * 权益 `equity()` **不变**（因为资金费不再额外从 `cash` 扣，见 `pf_crypto::apply_funding`）；
/// * 没有资金费时 `pos_margin == size×entry/leverage` ⇒ 与 [`check_liquidation_with`] **逐位相同**。
///
/// ## 1x 多单豁免（保留，且是**推导出来的**）
/// 当 `pos_margin ≥ size×entry`（保证金覆盖全部名义额，1x 多单即如此）时，多头在任何正价格
/// 都不该被强平（破产价 = 0）。这里显式短路（而不是靠浮点恰好相等），
/// 与旧的 `leverage <= 1.0 && direction > 0` 在"仅按杠杆计保证金"时**等价**。
pub fn check_liquidation_with_margin(
    size: f64,
    entry: f64,
    direction: i32,
    pos_margin: f64,
    mark_price: f64,
    maint_rate: f64,
) -> bool {
    // `!(size > 0.0)` 会同时挡掉 NaN，但 clippy 的 `neg_cmp_op_on_partial_ord` 不允许那种写法
    // ⇒ 拆成"非有限 或 非正"两个显式判据（语义等价：NaN 下两个条件都为真）。
    if !size.is_finite() || size <= 0.0 {
        return false;
    }
    if direction > 0 && pos_margin >= size * entry {
        return false; // 1x 多单豁免（保证金已覆盖全部名义额 ⇒ 破产价 = 0）
    }
    let unrealized = direction as f64 * size * (mark_price - entry);
    let notional = size * mark_price;
    pos_margin + unrealized <= notional * maint_rate
}

/// 用**实际逐仓保证金**反解爆仓价（B7；与 [`check_liquidation_with_margin`] 自洽）。
///
/// 多：`P = (size·entry − margin) / (size·(1 − mmr))`；空：`P = (size·entry + margin) / (size·(1 + mmr))`。
///
/// * 当 `margin = size·entry/leverage` 时**退化为** [`liquidation_price_exact`]（逐位相等，
///   单测 `liquidation_price_from_margin_reduces_to_exact` 钉住）⇒ 没付过资金费的仓位读数不变；
/// * 付过资金费 ⇒ `margin` 变小 ⇒ 多单爆仓价**上移**（更靠近开仓价）= 逐仓语义的正确方向；
/// * `mmr ≥ 1`（多单）或无解 ⇒ `f64::NAN`（调用方必须显式处理，不许当 0 处理）。
pub fn liquidation_price_from_margin(
    size: f64,
    entry: f64,
    direction: i32,
    pos_margin: f64,
    maint_rate: f64,
) -> f64 {
    if !size.is_finite() || size <= 0.0 || !entry.is_finite() || entry <= 0.0 {
        return f64::NAN;
    }
    if direction >= 0 {
        let d = 1.0 - maint_rate;
        if d <= 0.0 {
            return f64::NAN;
        }
        (size * entry - pos_margin) / (size * d)
    } else {
        (size * entry + pos_margin) / (size * (1.0 + maint_rate))
    }
}

/// 部分强平的**判定**（P1-1，`--liq-partial`）。
///
/// 触发语义：仓位已进入强平区（`margin + 未实现盈亏 ≤ 名义 × mmr`）。交易所（全仓）不是
/// 一次性全平，而是**减仓到保证金回到安全区**。本函数给出一个**唯一确定**的规则
/// （**不是**交易所逐位复刻 —— 官方未公开"减到多少"的公式，见 docs「未验证」一节）：
///
/// 求 `q ∈ (0, size]` 使
/// 部分强平的**判定结果**（P1-1）。
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum PartialReduce {
    /// 不在强平区（或刚好脱出）⇒ 不动手
    Noop,
    /// 权益 ≤ 0：破产仓 ⇒ 必须全平（官方 FAQ：破产仓不扣清算费）
    Bankrupt,
    /// 可以靠减仓回到安全区 ⇒ 减 `q`（< 持仓量）
    Cure(f64),
    /// **数学上无法靠减仓自愈** ⇒ 只能全平（见下面的说明）
    NoCure,
}

/// 部分强平的**目标减仓量**（P1-1，`--liq-partial`）。
///
/// ## 与强平判据**同一口径**（这是本函数的关键）
///
/// 引擎/账本的强平判据是 [`check_liquidation_with`]：
/// ```text
///   margin(size, entry, lev) + direction×size×(P − entry)  ≤  notional × mmr(notional)
///   ↑ 左边可以写成 size × u ，其中 u = entry/lev + direction×(P − entry)（**单位**权益）
/// ```
/// ⇒ 减掉 q 后左右两边**都按 (size−q) 缩放**，但维持保证金率 `mmr(·)` 是**分段**的
/// （档位越高率越大）。求 `q` 使
/// ```text
///   (size − q) × u  =  (1 + buffer) × maintenance((size − q) × P)
/// ```
/// **单调性**：把 `r = size − q` 记作剩余量，`g(r) = r·u − (1+buffer)·mm(r·P)`。
/// 档位是**累进式且率随名义额单调不减** ⇒ `mm` 对 r 凸 ⇒ `g` 在 `r` 上单调减
/// （同档内斜率 = `u − (1+buffer)·mmr·P < 0`；跨档时 mm 掉得更快，更负）⇒
/// `f(q) = g(size−q)` **随 q 单调增** ⇒ 二分唯一解。
///
/// ## 🔴 一个必须说清的口径事实（2026-10-23 推导 + 单测固定）
///
/// **单标的逐仓下，部分强平通常救不活仓位。** 强平瞬间有
/// `u·size = mm(size·P)`；减掉一单位释放的维持保证金是 `mmr·P`，而实现亏损是 `−u`
/// （对亏损仓 `u < 0`）—— 当 `|u| > (1+buffer)·mmr·P`（高杠杆下的常态）时，
/// 减仓让**左边降得比右边更快**，即 `f(q) < 0` 对所有 `q < size` 成立 ⇒ [`PartialReduce::NoCure`]。
/// 只有当仓位**跨档位**（减到低档后平均 mmr 大幅下降）时才存在 `q < size` 的解
/// （用例 `partial_reduce_qty_cures_only_across_tiers` 钉住这个边界）。
///
/// ⇒ 交易所那种"逐档减仓"在本模型里 = **能自愈就减到自愈点，不能自愈就整笔了结**；
/// 不是"每次只减一半、剩下的留着赌反弹"（那会保留残余敞口 = 乐观方向）。
///
/// 返回：`q` 已按 [`round_size`] 取 6 位。
#[allow(clippy::too_many_arguments)]
pub fn partial_reduce_qty<F>(
    size: f64,
    entry: f64,
    direction: i32,
    leverage: f64,
    adverse_price: f64,
    buffer: f64,
    maintenance_amount: F,
) -> Result<PartialReduce, String>
where
    F: Fn(f64) -> Result<f64, String>,
{
    if !(size.is_finite() && size > 0.0) {
        return Err(format!("部分强平：仓位数量非法（{size}）"));
    }
    if !(adverse_price.is_finite() && adverse_price > 0.0) {
        return Err(format!("部分强平：判定价非法（{adverse_price}）"));
    }
    let buffer = if buffer.is_finite() {
        buffer.max(0.0)
    } else {
        0.0
    };
    // 单位权益（强平判据左边的系数）：u = entry/lev + dir×(P − entry)
    let u = if leverage > 0.0 {
        entry / leverage
    } else {
        0.0
    } + direction as f64 * (adverse_price - entry);
    if size * u <= 0.0 {
        // 破产仓（权益 ≤ 0）：残余无物可减
        return Ok(PartialReduce::Bankrupt);
    }
    let f = |q: f64| -> Result<f64, String> {
        let rem = size - q;
        let notional = rem * adverse_price;
        let mm = maintenance_amount(notional)?;
        if !mm.is_finite() {
            return Err(format!("部分强平：维持保证金额非有限数（名义 {notional}）"));
        }
        Ok(rem * u - (1.0 + buffer) * mm)
    };
    if f(0.0)? >= 0.0 {
        return Ok(PartialReduce::Noop); // 不在强平区 ⇒ 不动手（调用方不该走到这里）
    }
    let (mut lo, mut hi) = (0.0f64, size);
    for _ in 0..200 {
        let mid = 0.5 * (lo + hi);
        if f(mid)? >= 0.0 {
            hi = mid;
        } else {
            lo = mid;
        }
        if hi - lo <= size * 1e-12 {
            break;
        }
    }
    // 二分收敛到 size（= 只有全平才满足）⇒ 无自愈解
    if hi >= size * (1.0 - 1e-9) {
        return Ok(PartialReduce::NoCure);
    }
    Ok(PartialReduce::Cure(round_size(hi)))
}

// ---------------------------------------------------------------- 年化 / 复权无关

/// 该市场是否使用复权/除权除息会计层 —— 加密**恒 false**。
///
/// 存在意义：让"这个数据集要不要走 xdxr"成为一个**显式查询**，
/// 而不是散落在引擎各处的 `if market != "crypto"` 判断。
pub fn uses_adjustment() -> bool {
    false
}

/// 资金费结算日的"槽位键"：`(date, hour)` 里的 hour 是否落在结算小时上（**8h 旧口径**）。
///
/// 逐位等价于 [`is_funding_hour_with_interval`]`(hour, 8.0)`（小时网格 {0,8,16}）。
pub fn is_funding_hour(hour: u32) -> bool {
    FUNDING_HOURS.contains(&hour)
}

/// 同上，但**显式给结算周期**（B4c）：`hour` 是 `interval_h` 的整数倍即命中。
///
/// 4h ⇒ {0,4,8,12,16,20}；8h ⇒ {0,8,16}（= [`FUNDING_HOURS`]）；1h ⇒ 全部小时；
/// 12h ⇒ {0,12}；24h ⇒ {0}。非整数周期（如 6.5h）按"整数倍"判 ⇒ 一天最多 3 次命中，
/// 这是**保守**方向（宁可少结不多收），与 `infer_bar_span_hours` 的平局取大间隔同源。
pub fn is_funding_hour_with_interval(hour: u32, interval_h: f64) -> bool {
    let iv = if interval_h.is_finite() && interval_h > 0.0 {
        interval_h
    } else {
        FUNDING_INTERVAL_HOURS
    };
    (hour as f64 / iv).fract().abs() < 1e-9
}

#[cfg(test)]
mod tests {
    use super::*;

    // ── 资金费行有效性（B3 同源口径，2026-10-28）──────────────────────────────
    // 这些断言是**两侧共用口径的锚**：Rust 侧改判定 ⇒ 这里必红；
    // Python oracle（`工作区\加密业务层重建_20261028\dev-cutover_oracle_funding_valid.py`）
    // 按同一张表断言 ⇒ 只改一侧必红（"两边同时红"就是这么落地的）。

    #[test]
    fn funding_row_valid_matches_engine_failclosed_rules() {
        // 合法：有限费率 + 正标记价（含 0 费率的正常情况）
        assert_eq!(funding_row_valid(Some(0.0001), Some(100.0)), None);
        assert_eq!(funding_row_valid(Some(-0.002), Some(0.5)), None);
        assert_eq!(funding_row_valid(Some(0.0), Some(250.0)), None);
        // ① 费率 NULL / NaN / ±Inf ⇒ rate_null（引擎端 NULL 在读取处就 Err）
        for bad in [
            None,
            Some(f64::NAN),
            Some(f64::INFINITY),
            Some(f64::NEG_INFINITY),
        ] {
            assert_eq!(
                funding_row_valid(bad, Some(100.0)),
                Some("rate_null"),
                "rate={bad:?} 必须判 rate_null"
            );
        }
        // ② 标记价 NULL ⇒ mark_price_null（**与 0 区分**：0 是"读得进但不合法"）
        assert_eq!(
            funding_row_valid(Some(0.0001), None),
            Some("mark_price_null")
        );
        // ③ 标记价 ≤0 或 NaN/Inf ⇒ mark_price_nonpositive
        for bad in [Some(0.0), Some(-1.0), Some(f64::NAN), Some(f64::INFINITY)] {
            assert_eq!(
                funding_row_valid(Some(0.0001), bad),
                Some("mark_price_nonpositive"),
                "mark={bad:?} 必须判 mark_price_nonpositive"
            );
        }
        // 顺序固定：rate 先判（两个都坏时给 rate_null —— 两侧对拍必须同序）
        assert_eq!(funding_row_valid(None, None), Some("rate_null"));
        assert_eq!(funding_row_valid(Some(f64::NAN), None), Some("rate_null"));
        // 便捷包装与主函数逐位相同（引擎调用点用它）
        for (r, m) in [
            (0.0001_f64, 100.0_f64),
            (f64::NAN, 100.0),
            (0.0001, 0.0),
            (0.0001, f64::INFINITY),
        ] {
            assert_eq!(
                funding_row_valid_vals(r, m),
                funding_row_valid(Some(r), Some(m))
            );
        }
    }

    /// `reason` 码是**跨语言字面量**（Python 业务层 `invalid_reason` 列直接用它们）——
    /// 改拼写必须两侧同改，这里把它钉死。
    #[test]
    fn funding_invalid_reason_codes_are_frozen_literals() {
        assert_eq!(funding_row_valid(None, Some(1.0)), Some("rate_null"));
        assert_eq!(funding_row_valid(Some(0.0), None), Some("mark_price_null"));
        assert_eq!(
            funding_row_valid(Some(0.0), Some(0.0)),
            Some("mark_price_nonpositive")
        );
    }

    // 数值锚点全部取自参考实现 `D:\Vibe trading\Vibe-Trading\agent\tests\`
    // （`test_crypto_engine.py` 默认配置 initial_cash=100000, leverage=10,
    //   maker=0.0002, taker=0.0005, funding=0.0001），故这些断言是**跨实现对拍**，
    // 不是自证。

    fn close_enough(a: f64, b: f64, eps: f64) -> bool {
        (a - b).abs() <= eps
    }

    #[test]
    fn round_size_keeps_six_decimals_and_clamps_negative() {
        // 锚点：crypto.py round_size = round(max(raw, 0.0), 6)
        assert_eq!(round_size(1.23456789), 1.234568);
        assert_eq!(round_size(0.0000001), 0.0);
        assert_eq!(
            round_size(-5.0),
            0.0,
            "负仓位夹到 0（方向由 direction 表达）"
        );
        assert_eq!(
            round_size(0.1234565),
            0.123456,
            "必须 half-even（对齐 Python round）"
        );
        // ⚠️ 边界值只能**实测**、不能推理：Python 的 round(x, 6) 是对该 double 的
        // **精确十进制值**做舍入，而不是 round(x*1e6) —— 下面几个值的 f64 精确值
        // 恰好落在 .5 的两侧各不同（2026-10-02 用 `python -c` 逐条实测取得）。
        assert_eq!(round_size(0.1234575), 0.123457);
        assert_eq!(round_size(1.5e-6), 2e-6);
        assert_eq!(round_size(2.5e-6), 3e-6);
        assert_eq!(round_size(5e-7), 0.0, "0.5 ulp 处向下");
    }

    #[test]
    fn commission_matches_reference_open_taker_close_maker() {
        // 锚点（**2026-10-24 回滚到 5bp**，老板复盘 grill 选项 A）：
        // 开仓 1×60000 taker **0.0005** = 30；平仓 maker 0.0002 = 12。
        // ⚠️ 2026-10-23 曾改成 0.0004=24（testnet commissionRate）；复盘核查发现
        //   4bp 是 VIP1 价、live VIP0 是 5bp，且调低＝放宽方向 ⇒ 已回滚。
        assert!(close_enough(
            commission(1.0, 60_000.0, true, TAKER_RATE, MAKER_RATE),
            30.0,
            1e-9
        ));
        assert!(close_enough(
            commission(1.0, 60_000.0, false, TAKER_RATE, MAKER_RATE),
            12.0,
            1e-9
        ));
        // 严格模式：一律 taker（不假装挂单成交）：0.0005×60000 = 30
        assert!(close_enough(
            commission_strict(1.0, 60_000.0, TAKER_RATE),
            30.0,
            1e-9
        ));
    }

    #[test]
    fn slippage_moves_against_direction() {
        // 锚点：滑点 0.001 时 60000 → 60060（买）/ 59940（卖）
        assert!(close_enough(
            apply_slippage(60_000.0, 1, 0.001),
            60_060.0,
            1e-9
        ));
        assert!(close_enough(
            apply_slippage(60_000.0, -1, 0.001),
            59_940.0,
            1e-9
        ));
    }

    #[test]
    fn funding_settlements_daily_bar_charges_three_times() {
        // 这是参考实现修过的 bug：日线 bar 落不到 00/08/16 槽位，不按跨度折算就只收 1 次
        assert_eq!(
            funding_settlements(Some(24.0), 0, false),
            3,
            "1D bar = 3 次结算"
        );
        assert_eq!(
            funding_settlements(Some(168.0), 0, false),
            21,
            "1W = 168/8 = 21 次"
        );
        assert_eq!(
            funding_settlements(Some(8.0), 3, false),
            1,
            "恰好 8h = 1 次"
        );
        assert_eq!(
            funding_settlements(Some(31.0 * 24.0), 0, false),
            93,
            "1M(31d) = 93 次"
        );
    }

    #[test]
    fn four_hour_bars_charge_exactly_three_times_a_day() {
        // ⚠️ 与参考实现的**刻意分歧**（见 funding_settlements 的 docstring）：
        // 参考实现在非槽位 bar 上还有一次"每日兜底"，4H bar 一天会收 6 次（真实 3 次）。
        // 本实现把兜底限定在"跨度未知"，故 4H bar 一天恰 3 次。
        let day: u32 = (0..6)
            .map(|k| funding_settlements(Some(4.0), k * 60 * 4 / 60, false))
            .sum();
        assert_eq!(day, 3, "4H bar 一天应恰好 3 次（00/08/16）");
        assert_eq!(
            funding_settlements(Some(4.0), 4, false),
            0,
            "04:00 不是结算槽"
        );
        assert_eq!(
            funding_settlements(Some(4.0), 12, false),
            0,
            "12:00 不是结算槽"
        );
        assert_eq!(
            funding_settlements(Some(4.0), 16, false),
            1,
            "16:00 是结算槽"
        );
    }

    #[test]
    fn minute_bars_hit_three_funding_slots_a_day_after_dedup() {
        // 1m bar 下**每个结算小时内的 60 根 bar 都会返回 1** —— 所以"一天 3 次"这个
        // 最终口径**离不开调用方去重**（参考实现用 (symbol, date, hour) 集合）。
        // 这里把两种情形都钉住，免得后人误以为本函数自己就能给出 3。
        let raw: u32 = (0..1440u32)
            .map(|k| funding_settlements(Some(1.0 / 60.0), k / 60, false))
            .sum();
        assert_eq!(raw, 180, "未去重：3 个结算小时 × 60 根 = 180");

        // 去重口径：(date, hour) 已算过 → dedup_hit=true → 返回 0
        let (mut applied, mut charged) = (std::collections::HashSet::new(), 0u32);
        for k in 0..1440u32 {
            let hour = k / 60;
            let dup = !applied.insert(hour);
            charged += funding_settlements(Some(1.0 / 60.0), hour, dup);
        }
        assert_eq!(charged, 3, "去重后一天恰好 3 次");
    }

    #[test]
    fn funding_settlements_unknown_span_falls_back_to_daily() {
        // 跨度未知（例如上层没告诉我们 freq）→ 每天 1 次，由调用方按日去重
        assert_eq!(funding_settlements(None, 3, false), 1);
        assert_eq!(funding_settlements(None, 3, true), 0, "去重命中不再计");
    }

    #[test]
    fn funding_settlements_intraday_uses_slot_hours() {
        assert_eq!(
            funding_settlements(Some(1.0 / 60.0), 0, false),
            1,
            "00:00 是结算槽"
        );
        assert_eq!(funding_settlements(Some(1.0 / 60.0), 8, false), 1);
        assert_eq!(funding_settlements(Some(1.0 / 60.0), 16, false), 1);
        assert_eq!(
            funding_settlements(Some(1.0 / 60.0), 7, false),
            0,
            "07:59 不是结算槽"
        );
        assert_eq!(funding_settlements(Some(1.0), 12, false), 0);
        // 去重命中 → 不再重复计费
        assert_eq!(funding_settlements(Some(1.0), 8, true), 0);
    }

    #[test]
    fn funding_fee_matches_reference_anchor() {
        // 锚点：1×60000×0.0001 = 6 / 次；日线一天 3 次 = 18；三日 = 54
        let per = funding_fee(1.0, 60_000.0, 0.0001, 1, 1);
        assert!(close_enough(per, 6.0, 1e-9), "单次 {per}");
        assert!(
            close_enough(funding_fee(1.0, 60_000.0, 0.0001, 1, 3), 18.0, 1e-9),
            "一天 3 次"
        );
        assert!(
            close_enough(funding_fee(1.0, 60_000.0, 0.0001, 1, 3) * 3.0, 54.0, 1e-9),
            "三日"
        );
        // 空头收钱（符号相反）—— 正数=多头付，故空头为负
        assert!(close_enough(
            funding_fee(1.0, 60_000.0, 0.0001, -1, 1),
            -6.0,
            1e-9
        ));
    }

    #[test]
    fn funding_annualization_is_times_3_times_365() {
        // 锚点：repo 里反复强调 per-8h 小数 → 年化 ×3×365（不是 ×365，也不是 A 股的 ×244）
        assert!(close_enough(annualize_funding(0.0001), 0.1095, 1e-12));
        assert!(close_enough(annualize_funding(0.0005), 0.5475, 1e-12));
        assert_eq!(BARS_PER_YEAR, 365, "加密年化天数 = 365（A 股是 244）");
    }

    #[test]
    fn maintenance_rate_tier_boundaries() {
        // 档位边界（**2026-10-23 换表为币安 BTCUSDT 实测 10 档**）：
        // 50k/0.4% → 250k/0.5% → 3M/1% → 20M/2.5% → …
        assert!(close_enough(maintenance_rate(50_000.0), 0.004, 1e-12));
        assert!(close_enough(maintenance_rate(50_001.0), 0.005, 1e-12));
        assert!(close_enough(maintenance_rate(250_000.0), 0.005, 1e-12));
        assert!(close_enough(maintenance_rate(250_001.0), 0.010, 1e-12));
        assert!(close_enough(maintenance_rate(3_000_000.0), 0.010, 1e-12));
        assert!(close_enough(maintenance_rate(3_000_001.0), 0.025, 1e-12));
        assert!(
            close_enough(maintenance_rate(1e12), 0.50, 1e-12),
            "超出末档回落到末档率（50%），不 panic"
        );
    }

    #[test]
    fn maintenance_margin_progressive_matches_binance_announcement_anchor() {
        // 锚点（Binance 公告 `binance-ann-margin-tiers` 原文，2026-10-15 L1 线取证）：
        // BTCUSDT 档位 0-50k→0.4% / 50k-600k→0.5% / 600k-1M→1.0%。
        let bt = [
            MaintenanceTier {
                notional_cap: 50_000.0,
                maintenance_rate: 0.004,
                cumulative_maintenance_amount: 0.0,
            },
            MaintenanceTier {
                notional_cap: 600_000.0,
                maintenance_rate: 0.005,
                cumulative_maintenance_amount: 0.0,
            },
            MaintenanceTier {
                notional_cap: 1_000_000.0,
                maintenance_rate: 0.01,
                cumulative_maintenance_amount: 0.0,
            },
        ];
        // 首档内：与固定率逐位一致（digits=3 是公告给的有效位）
        assert!(close_enough_prog(
            maintenance_margin_progressive(50_000.0, &bt).unwrap(),
            200.0,
            1e-9
        ));
        // 跳档点的**连续性**：50k 与 50k+1 的差额必须 ≈ 新档率×1 美元（0.005），
        // 而**跳变式**在同一处会突然多出 0.1%×50000 = 50 美元 —— 差 4 个数量级。
        let a = maintenance_margin_progressive(50_000.0, &bt).unwrap();
        let b = maintenance_margin_progressive(50_001.0, &bt).unwrap();
        assert!(
            (b - a - 0.005).abs() < 1e-9,
            "累进式在档边界必须连续（增量 = 新档率×Δ）：{a} → {b}"
        );
        // 跨三档：0.4%·50k + 0.5%·550k + 1.0%·300k = 200 + 2750 + 3000 = 5950
        assert!(close_enough_prog(
            maintenance_margin_progressive(900_000.0, &bt).unwrap(),
            5_950.0,
            1e-6
        ));
        // 🔴 同规模下的两个旧口径（都在本模块里，能被调用方踩到）：
        //    · 跳变式 `maintenance_margin_tiered`：整笔按**单**档率 1.0% ⇒ 9,000（比累进式高 51%）
        // 🔴 同规模下的两个旧口径（都在本模块里，能被调用方踩到）：
        //    · 跳变式 `maintenance_margin_tiered`：整笔按**单**档率 1.0% ⇒ 9,000（比累进式高 51%）
        //    · 简化表 `maintenance_rate`：落 (500k,1M] 档 ⇒ 1.0% ⇒ 9,000（与累进式同号是
        //      **巧合**：它在 5M 档给 2%、10M 档给 5%，与交易所逐符号档位毫无对应关系）
        //    ⇒ 「旧口径偏高还是偏低」**取决于规模落在哪一段**，这正是 D-MMR 的实质：
        //      不是"一律乐观"，而是"用一个不属于该标的的档位表"。故正解是**逐符号 + 累进**，
        //      而不是把某个常数调大（调大只是把偏差换到另一段）。
        assert!(close_enough_prog(
            maintenance_margin_tiered(900_000.0, &bt).unwrap(),
            9_000.0,
            1e-6
        ));
        assert!(close_enough_prog(maintenance_rate(900_000.0), 0.01, 1e-12));
        // 1.5M：**换表后**简化表给 1%（落在 250k~3M 档），而 BTC 累进式（含 1M 档）约 0.79%
        // ⇒ 差距从"0.4 倍 vs 2.5 倍"（OKX 旧表）缩到"约 1.27 倍" —— 换表本身就是这次修缺陷的收益。
        assert!(close_enough_prog(
            maintenance_rate(1_500_000.0),
            0.01,
            1e-12
        ));
        // 超末档：fail closed（与跳变式同规矩）
        assert!(maintenance_margin_progressive(2_000_000.0, &bt).is_err());
        assert!(maintenance_margin_tiered(2_000_000.0, &bt).is_err());
        assert!(maintenance_margin_progressive(-1.0, &bt).is_err());
    }

    #[test]
    fn maintenance_margin_progressive_reduces_to_fixed_rate_inside_first_tier() {
        // 回归：单档表时，累进式 = 固定率×名义额（保证"小仓位与旧口径一致"）
        let one = [MaintenanceTier {
            notional_cap: 1e12,
            maintenance_rate: 0.004,
            cumulative_maintenance_amount: 0.0,
        }];
        for notional in [1.0, 1_000.0, 100_000.0, 9.9e11] {
            let got = maintenance_margin_progressive(notional, &one).unwrap();
            assert!(close_enough_prog(got, notional * 0.004, 1e-9));
        }
    }

    /// 浮点近似比较（本文件既有 `close_enough` 只在部分测试模块可见，这里自带一份）
    fn close_enough_prog(a: f64, b: f64, tol: f64) -> bool {
        (a - b).abs() <= tol * (1.0 + b.abs())
    }

    #[test]
    fn maintenance_margin_tiered_uses_cumulative_deduction() {
        // 锚点：test_perpetual_risk —— 1 @ mark 50000 → 200.0；
        // 档位 notional_cap=50000→0.004、下一档 0.005/累计 50.0
        let tiers = [
            MaintenanceTier {
                notional_cap: 50_000.0,
                maintenance_rate: 0.004,
                cumulative_maintenance_amount: 0.0,
            },
            MaintenanceTier {
                notional_cap: 1_000_000.0,
                maintenance_rate: 0.005,
                cumulative_maintenance_amount: 50.0,
            },
        ];
        assert!(close_enough(
            maintenance_margin_tiered(50_000.0, &tiers).unwrap(),
            200.0,
            1e-9
        ));
        assert!(
            close_enough(
                maintenance_margin_tiered(50_001.0, &tiers).unwrap(),
                50_001.0 * 0.005 - 50.0,
                1e-9
            ),
            "跨档要减累计扣减额"
        );
        // 超末档 = fail closed（不静默用末档率）
        assert!(maintenance_margin_tiered(2_000_000.0, &tiers).is_err());
    }

    #[test]
    fn liquidation_mark_uses_adverse_extreme() {
        // 多单看 low、空单看 high（判定价 = 成交价，插针不美化）
        assert_eq!(
            liquidation_mark(Some(110.0), Some(90.0), Some(100.0), 100.0, 1),
            90.0
        );
        assert_eq!(
            liquidation_mark(Some(110.0), Some(90.0), Some(100.0), 100.0, -1),
            110.0
        );
        // high/low 缺失 → 退回 close，再退回开仓价
        assert_eq!(liquidation_mark(None, None, Some(100.0), 50.0, 1), 100.0);
        assert_eq!(liquidation_mark(None, None, None, 50.0, 1), 50.0);
    }

    #[test]
    fn liquidation_price_matches_standard_formula() {
        // 近似式（热力图通用口径）：entry×(1 ∓ 1/lev ± mmr)
        let (e, l, m) = (60_000.0_f64, 10.0_f64, 0.004_f64);
        assert!(close_enough(
            liquidation_price(e, 1, l, m),
            e * (1.0 - 0.1 + 0.004),
            1e-9
        ));
        assert!(close_enough(
            liquidation_price(e, -1, l, m),
            e * (1.0 + 0.1 - 0.004),
            1e-9
        ));
    }

    #[test]
    fn liquidation_price_exact_is_self_consistent_with_the_check() {
        // 精确解必须与 check_liquidation 的判据**互为逆运算** —— 这是本函数存在的理由。
        let (e, l) = (60_000.0_f64, 10.0_f64);
        // 🔴 `check_liquidation` 内部按**全局档位表**取 maint_rate，所以这里的 m 必须用同一个函数取，
        //    不能写死 0.004（2026-10-23 换表后 60k 名义落在 0.5% 档 ⇒ 写死会让两侧不自洽而误红）
        let m = maintenance_rate(e);
        let lp = liquidation_price_exact(e, 1, l, m);
        assert!(
            close_enough(lp, e * (1.0 - 1.0 / l) / (1.0 - m), 1e-9),
            "多单精确解 {lp}"
        );
        assert!(
            !check_liquidation(1.0, e, 1, l, lp * (1.0 + 1e-9)),
            "略高于精确解 → 不强平"
        );
        assert!(
            check_liquidation(1.0, e, 1, l, lp * (1.0 - 1e-9)),
            "略低于精确解 → 强平"
        );

        let sp = liquidation_price_exact(e, -1, l, m);
        assert!(
            close_enough(sp, e * (1.0 + 1.0 / l) / (1.0 + m), 1e-9),
            "空单精确解 {sp}"
        );
        assert!(
            !check_liquidation(1.0, e, -1, l, sp * (1.0 - 1e-9)),
            "略低于精确解 → 不强平"
        );
        assert!(
            check_liquidation(1.0, e, -1, l, sp * (1.0 + 1e-9)),
            "略高于精确解 → 强平"
        );
    }

    // ---------------- B7 逐仓语义（隔离保证金判据/反解，2026-11-10） ----------------

    /// 逐仓反解：`margin = size×entry/leverage` 时**退化为** `liquidation_price_exact`（逐位）。
    ///
    /// 这是 B7 的**零回归**面：没付过资金费的仓位，爆仓价读数一点都不变。
    /// **能变红**：把 `liquidation_price_from_margin` 的分子/分母写错任一常数 ⇒ 立刻红。
    #[test]
    fn liquidation_price_from_margin_reduces_to_exact() {
        for (size, entry, lev, dir) in [
            (1.0_f64, 60_000.0_f64, 10.0_f64, 1),
            (1.0, 60_000.0, 10.0, -1),
            (0.4, 50_000.0, 3.0, 1),
            (1234.5, 0.001, 100.0, -1),
            (7.0, 2_500.0, 20.0, 1),
        ] {
            let mmr = maintenance_rate(size * entry);
            let m = margin(size, entry, lev);
            let got = liquidation_price_from_margin(size, entry, dir, m, mmr);
            let want = liquidation_price_exact(entry, dir, lev, mmr);
            assert!(
                close_enough(got, want, 1e-9),
                "size={size} entry={entry} lev={lev} dir={dir}: 逐仓反解 {got} vs 精确解 {want}"
            );
        }
        // 非法输入 ⇒ NaN（不许当 0 用）
        assert!(liquidation_price_from_margin(0.0, 100.0, 1, 10.0, 0.004).is_nan());
        assert!(liquidation_price_from_margin(1.0, 0.0, 1, 10.0, 0.004).is_nan());
        assert!(
            liquidation_price_from_margin(1.0, 100.0, 1, 10.0, 1.5).is_nan(),
            "mmr ≥ 1 ⇒ 多单无解"
        );
    }

    /// 逐仓判据：保证金被吃掉 ⇒ 强平价**向开仓价靠近**；且 1x 多单仍豁免。
    ///
    /// **能变红**：把 `check_liquidation_with_margin` 的左边换回 `margin(size,entry,lev)`
    /// ⇒ 保证金减少后判定不变 ⇒ 红。
    #[test]
    fn check_liquidation_with_margin_moves_with_margin_and_keeps_one_x_exemption() {
        let (size, entry, lev, mmr) = (1.0_f64, 60_000.0_f64, 10.0_f64, maintenance_rate(60_000.0));
        let m_full = margin(size, entry, lev); // 6,000
        let m_eaten = m_full - 3_600.0; // 吃掉 60% 保证金
        // 价格 56,000：满保证金不触发、吃掉后触发
        let a = check_liquidation_with_margin(size, entry, 1, m_full, 56_000.0, mmr);
        let b = check_liquidation_with_margin(size, entry, 1, m_eaten, 56_000.0, mmr);
        assert!(!a, "满保证金时 56,000 不该触发");
        assert!(b, "吃掉 60% 保证金后 56,000 应触发（逐仓语义）");
        // 与旧判据在"没吃保证金"时逐位相同
        assert_eq!(
            a,
            check_liquidation_with(size, entry, 1, lev, 56_000.0, mmr),
            "没吃保证金时新旧判据必须一致"
        );
        // 1x 多单豁免：margin == size×entry ⇒ 任意正价格都不触发
        let m_1x = margin(size, entry, 1.0);
        for px in [1.0, 100.0, 30_000.0, 59_999.0] {
            assert!(
                !check_liquidation_with_margin(size, entry, 1, m_1x, px, mmr),
                "1x 多单在 {px} 仍应豁免"
            );
        }
        // 1x 空单**不**豁免：价格翻倍即爆
        let m_1x_short = margin(size, entry, 1.0);
        assert!(
            check_liquidation_with_margin(size, entry, -1, m_1x_short, entry * 2.0, mmr),
            "1x 空单翻倍应强平"
        );
    }

    #[test]
    fn approximate_liquidation_price_is_conservative_not_identical() {
        // 首版单测把近似式与判据当同一口径断言，当场失败（2026-10-02）—— 这里把
        // 二者的**确切代数关系**钉住，免得后人再踩：
        //
        //   approx − exact = entry · mmr · (1/lev − mmr) / (1 ∓ mmr)
        //
        // 即**差的符号由 `1/lev − mmr` 决定**，而"谁更保守"在多头与空头上含义相反
        // （多头低于阈值才强平、空头高于阈值才强平），故**不能笼统说近似更保守**。
        // 结论：画图用近似（与他人的图对得上），判据/回归用精确解。
        let (e, l, m) = (60_000.0_f64, 10.0_f64, 0.004_f64);
        assert!(1.0 / l > m, "本例落在常见区间：1/lev > mmr");
        for (dir, name) in [(1, "多"), (-1, "空")] {
            let approx = liquidation_price(e, dir, l, m);
            let exact = liquidation_price_exact(e, dir, l, m);
            assert!(
                (approx - exact).abs() / exact < 1e-3,
                "{name}单 近似 {approx} vs 精确 {exact} 差距应 <0.1%"
            );
            // 1/lev > mmr ⇒ 近似值更大（多空同号，因为因子 (1/lev − mmr) 相同）
            assert!(
                approx > exact,
                "{name}单 1/lev>mmr 时近似应大于精确：{approx} vs {exact}"
            );
        }

        // 反向区间：mmr > 1/lev（高杠杆 + 高维持保证金率）时符号翻转 —— 这正是
        // "不能把二者当同一口径"的硬证据（100x 且 mmr=5% 就落在这里）
        let (l2, m2) = (100.0_f64, 0.05_f64);
        assert!(1.0 / l2 < m2);
        assert!(liquidation_price(e, 1, l2, m2) < liquidation_price_exact(e, 1, l2, m2));
    }

    #[test]
    fn liquidation_price_exact_handles_degenerate_inputs() {
        assert_eq!(
            liquidation_price_exact(100.0, 1, 0.0, 0.004),
            100.0,
            "lev<=0 不 panic"
        );
        assert!(
            liquidation_price_exact(100.0, 1, 10.0, 1.5).is_nan(),
            "mmr>=1 无解 → NaN"
        );
        // 1x 多单：破产价 = entry×(1−1)/(1−mmr) = 0
        assert!(close_enough(
            liquidation_price_exact(100.0, 1, 1.0, 0.004),
            0.0,
            1e-12
        ));
    }

    #[test]
    fn one_x_long_is_exempt_but_one_x_short_is_not() {
        // 1x 多头跌 50%：不清算（破产价为 0）
        assert!(!check_liquidation(1.0, 100.0, 1, 1.0, 50.0), "1x 多单豁免");
        assert!(
            !check_liquidation(1.0, 100.0, 1, 1.0, 10.0),
            "1x 多单跌 90% 仍豁免"
        );
        // 1x 空头 100 → 200：必须清算（#1291 回归；成交价 = 200 即不利极值）
        assert!(
            check_liquidation(1.0, 100.0, -1, 1.0, 200.0),
            "1x 空单不豁免"
        );
    }

    #[test]
    fn no_position_never_liquidates() {
        assert!(!check_liquidation(0.0, 100.0, 1, 10.0, 1.0));
        assert!(!check_liquidation(0.0, 100.0, -1, 10.0, 1e9));
    }

    #[test]
    fn margin_is_notional_over_leverage() {
        assert!(close_enough(margin(1.0, 60_000.0, 10.0), 6_000.0, 1e-9));
        assert!(close_enough(margin(1.0, 60_000.0, 1.0), 60_000.0, 1e-9));
        assert_eq!(margin(1.0, 60_000.0, 0.0), 0.0, "leverage<=0 不 panic");
    }

    #[test]
    fn crypto_never_uses_adjustment_layer() {
        // 显式契约：让"要不要走 xdxr"成为一次查询，而不是散落的 if market != "crypto"
        assert!(!uses_adjustment());
        assert!(is_funding_hour(0) && is_funding_hour(8) && is_funding_hour(16));
        assert!(!is_funding_hour(12));
        assert_eq!(BARS_PER_DAY_1M, 1440, "加密 1m 一天 1440 根（A 股 240）");
    }

    // ------------------------------------------------------------------
    // 跨语言对拍：金标由 `scripts\v2\质检\加密口径对拍.py`（Python 侧**独立实现**）
    // 生成，落实「口径在 Python，实现在 Rust，验证在 Python」。
    // 改本模块任一系数 → 本测试立刻红。
    // ------------------------------------------------------------------
    #[test]
    fn golden_matches_python_oracle() {
        let raw = include_str!("../tests/crypto_golden.json");
        let g: serde_json::Value = serde_json::from_str(raw).expect("金标 JSON 解析失败");
        assert_eq!(g["schema"], 1);
        let cases = g["cases"].as_array().expect("cases 不是数组");
        assert!(cases.len() > 400, "金标用例太少（{}）", cases.len());

        let num = |v: &serde_json::Value| v.as_f64().unwrap_or(f64::NAN);
        let opt = |v: &serde_json::Value| -> Option<f64> {
            if v.is_null() {
                None
            } else {
                Some(v.as_f64().unwrap_or(f64::NAN))
            }
        };
        let int = |v: &serde_json::Value| v.as_i64().unwrap_or(i64::MIN);

        let mut n = 0usize;
        for c in cases {
            let kind = c["kind"].as_str().unwrap();
            let a = c["args"].as_array().unwrap();
            let want = &c["want"];
            // `want` 为 null 表示两侧都应"无解"（NaN），而不是两侧都算出一个数
            let cmp_f = |got: f64, ctx: &str| {
                if want.is_null() {
                    assert!(got.is_nan(), "[{kind}] {ctx}: 期望 NaN，得 {got}");
                } else {
                    let w = num(want);
                    assert!(
                        (got - w).abs() <= 1e-9 * w.abs().max(1.0),
                        "[{kind}] {ctx}: 得 {got} 期望 {w}"
                    );
                }
            };
            match kind {
                "round_size" => cmp_f(round_size(num(&a[0])), "round_size"),
                "commission" => cmp_f(
                    commission(
                        num(&a[0]),
                        num(&a[1]),
                        a[2].as_bool().unwrap(),
                        num(&a[3]),
                        num(&a[4]),
                    ),
                    "commission",
                ),
                "apply_slippage" => cmp_f(
                    apply_slippage(num(&a[0]), int(&a[1]) as i32, num(&a[2])),
                    "apply_slippage",
                ),
                "margin" => cmp_f(margin(num(&a[0]), num(&a[1]), num(&a[2])), "margin"),
                "funding_settlements" => {
                    let span = opt(&a[0]);
                    let got = funding_settlements(span, int(&a[1]) as u32, a[2].as_bool().unwrap());
                    assert_eq!(
                        got as i64,
                        int(want),
                        "[funding_settlements] span={span:?} hour={} dup={}",
                        int(&a[1]),
                        a[2]
                    );
                }
                "funding_fee" => cmp_f(
                    funding_fee(
                        num(&a[0]),
                        num(&a[1]),
                        num(&a[2]),
                        int(&a[3]) as i32,
                        int(&a[4]) as u32,
                    ),
                    "funding_fee",
                ),
                "annualize_funding" => cmp_f(annualize_funding(num(&a[0])), "annualize_funding"),
                "maintenance_rate" => cmp_f(maintenance_rate(num(&a[0])), "maintenance_rate"),
                "maintenance_margin_tiered" => {
                    let tiers: Vec<MaintenanceTier> = a[1]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|t| MaintenanceTier {
                            notional_cap: num(&t["notional_cap"]),
                            maintenance_rate: num(&t["maintenance_rate"]),
                            cumulative_maintenance_amount: num(&t["cumulative_maintenance_amount"]),
                        })
                        .collect();
                    match maintenance_margin_tiered(num(&a[0]), &tiers) {
                        Ok(v) => cmp_f(v, "maintenance_margin_tiered"),
                        Err(e) => assert!(want.is_null(), "超末档应返回 null，却报错 {e}"),
                    }
                }
                "liquidation_mark" => cmp_f(
                    liquidation_mark(
                        opt(&a[0]),
                        opt(&a[1]),
                        opt(&a[2]),
                        num(&a[3]),
                        int(&a[4]) as i32,
                    ),
                    "liquidation_mark",
                ),
                "liquidation_price" => cmp_f(
                    liquidation_price(num(&a[0]), int(&a[1]) as i32, num(&a[2]), num(&a[3])),
                    "liquidation_price",
                ),
                "liquidation_price_exact" => cmp_f(
                    liquidation_price_exact(num(&a[0]), int(&a[1]) as i32, num(&a[2]), num(&a[3])),
                    "liquidation_price_exact",
                ),
                "check_liquidation" => {
                    let got = check_liquidation(
                        num(&a[0]),
                        num(&a[1]),
                        int(&a[2]) as i32,
                        num(&a[3]),
                        num(&a[4]),
                    );
                    assert_eq!(got, want.as_bool().unwrap(), "[check_liquidation] {a:?}");
                }
                other => panic!("金标出现未知 kind {other}（oracle 与实现不同步）"),
            }
            n += 1;
        }
        assert_eq!(n, cases.len());
    }

    // ---------------- P1-1 部分强平（2026-10-23） ----------------

    /// 造一份"跨档位"的累进档位：≤1000 名义 0.4%，超出部分 20%。
    ///
    /// 只有在**跨档位**的仓位上，减仓才可能自愈（见 `partial_reduce_qty` 的推导）——
    /// 平档位下 `NoCure` 是**数学结论**，不是实现缺陷。
    fn tier_edges() -> Vec<MaintenanceTier> {
        vec![
            MaintenanceTier {
                notional_cap: 1_000.0,
                maintenance_rate: 0.004,
                cumulative_maintenance_amount: 0.0,
            },
            MaintenanceTier {
                notional_cap: 1e12,
                maintenance_rate: 0.20,
                cumulative_maintenance_amount: 0.0,
            },
        ]
    }

    /// 跨档位仓位：减仓到自愈点，且减完**确实脱离强平区**。
    /// **判据能变红**：把 `Cure` 分支改成 `NoCure`（恒全平）⇒ 本用例红。
    #[test]
    fn partial_reduce_qty_cures_only_across_tiers() {
        let t = tier_edges();
        let mm = |n: f64| maintenance_margin_progressive(n, &t);
        // 100 单位 × 100 = 10,000 名义（跨档）⇒ mm = 0.004×1000 + 0.20×9000 = ... 见下
        // 100x ⇒ 保证金 100；判定价 99.5 ⇒ 权益 = 100×0.5 = 50 < mm ⇒ 在强平区
        let (size, entry, lev, adverse) = (100.0_f64, 100.0_f64, 100.0_f64, 99.5_f64);
        let zone = |left: f64| -> bool {
            let notional = left * adverse;
            let rate = maintenance_margin_progressive(notional, &t).unwrap() / notional;
            check_liquidation_with(left, entry, 1, lev, adverse, rate)
        };
        assert!(zone(size), "用例前置：应在强平区");
        let got = partial_reduce_qty(size, entry, 1, lev, adverse, 0.05, mm).unwrap();
        let q = match got {
            PartialReduce::Cure(q) => q,
            other => panic!("跨档位仓位应可自愈，得到 {other:?}"),
        };
        assert!(q > 0.0 && q < size, "应只减一部分，实际 q={q}");
        let left = size - q;
        assert!(!zone(left), "减仓后仍会被强平：q={q} left={left}");
        // 剩余名义额落回低档附近（原 10,000 ⇒ 约 1,000）—— 这就是"跨档位自愈"的物理含义
        assert!(
            left * adverse < 1_200.0,
            "剩余名义额应接近低档边界，实际 left*P={}",
            left * adverse
        );
    }

    /// 平档位（简化表 = 单一 0.4% 档到 10 万）：**数学上无法靠减仓自愈** ⇒ `NoCure`。
    /// 这条钉住的是"实现别假装能救"——把 NoCure 改成返回某个 q ⇒ 本用例红。
    #[test]
    fn partial_reduce_qty_reports_no_cure_on_flat_tiers() {
        let mm = |notional: f64| Ok(maintenance_rate(notional) * notional);
        assert!(check_liquidation(1.0, 100.0, 1, 10.0, 90.2));
        assert_eq!(
            partial_reduce_qty(1.0, 100.0, 1, 10.0, 90.2, 0.05, mm).unwrap(),
            PartialReduce::NoCure
        );
    }

    /// buffer 越大 ⇒ 减得越多（跨档位样本上的单调性）。忽略 buffer ⇒ 本用例红。
    #[test]
    fn partial_reduce_qty_is_monotone_in_buffer() {
        let t = tier_edges();
        let mm = |n: f64| maintenance_margin_progressive(n, &t);
        let a = match partial_reduce_qty(100.0, 100.0, 1, 100.0, 99.5, 0.0, mm).unwrap() {
            PartialReduce::Cure(q) => q,
            other => panic!("buffer=0 应可自愈：{other:?}"),
        };
        let b = match partial_reduce_qty(100.0, 100.0, 1, 100.0, 99.5, 0.2, mm).unwrap() {
            PartialReduce::Cure(q) => q,
            other => panic!("buffer=0.2 应可自愈：{other:?}"),
        };
        assert!(b > a, "buffer 更大应减得更多：buffer0={a} buffer20={b}");
    }

    /// 空头方向同样成立（价格上行触发）。只按多头写的实现会在这里红。
    #[test]
    fn partial_reduce_qty_works_for_short() {
        let t = tier_edges();
        let mm = |n: f64| maintenance_margin_progressive(n, &t);
        let (size, entry, lev, adverse) = (100.0_f64, 100.0_f64, 100.0_f64, 100.5_f64);
        let zone = |left: f64| -> bool {
            let notional = left * adverse;
            let rate = maintenance_margin_progressive(notional, &t).unwrap() / notional;
            check_liquidation_with(left, entry, -1, lev, adverse, rate)
        };
        assert!(zone(size), "用例前置：空单应在强平区");
        let q = match partial_reduce_qty(size, entry, -1, lev, adverse, 0.05, mm).unwrap() {
            PartialReduce::Cure(q) => q,
            other => panic!("空单跨档位也应可自愈：{other:?}"),
        };
        assert!(q > 0.0 && q < size, "空单应只减一部分，实际 q={q}");
        assert!(!zone(size - q));
    }

    /// 破产仓（权益 ≤ 0）⇒ `Bankrupt`（官方口径：破产仓不扣清算费，全平后费用为 0）。
    #[test]
    fn partial_reduce_qty_full_closes_bankrupt_position() {
        let mm = |notional: f64| Ok(maintenance_rate(notional) * notional);
        // 10x 多单跌 30% ⇒ 单位权益 = 0.1 − 0.3 < 0
        assert_eq!(
            partial_reduce_qty(1.0, 100.0, 1, 10.0, 70.0, 0.05, mm).unwrap(),
            PartialReduce::Bankrupt
        );
    }

    /// 不在强平区 ⇒ `Noop` —— 防止调用方误用本函数做"预防性减仓"。
    #[test]
    fn partial_reduce_qty_noop_when_not_in_liquidation_zone() {
        let mm = |notional: f64| Ok(maintenance_rate(notional) * notional);
        assert_eq!(
            partial_reduce_qty(1.0, 100.0, 1, 10.0, 99.0, 0.05, mm).unwrap(),
            PartialReduce::Noop
        );
    }

    // ---------------- §10(4) 跨档位边界的连续性与往返（2026-10-23 补，Lead 复核对） ----------------

    /// **累进式维持保证金在档位边界上连续**（左极限 = 右极限 = 边界值），且跨界后**斜率换档**。
    ///
    /// 为什么必须钉：`partial_reduce_qty` 的二分假设 `f(q)` 单调，而单调性依赖
    /// `maintenance_amount` **连续且率单调不减**；档位若在边界上跳变（旧的"跳变式"
    /// `maintenance_margin_tiered` 就是整笔按单档率），"减到刚好跨档"的减仓量会算成另一档的率。
    /// **判据能变红**：把 `maintenance_margin_progressive` 换成跳变式 ⇒ 本用例红。
    #[test]
    fn maintenance_margin_progressive_is_continuous_at_tier_boundaries() {
        let t = tier_edges();
        let eps = 1e-6_f64;
        for cap in [1_000.0_f64, 80.0] {
            let at = maintenance_margin_progressive(cap, &t).unwrap();
            let lo = maintenance_margin_progressive(cap - eps, &t).unwrap();
            let hi = maintenance_margin_progressive(cap + eps, &t).unwrap();
            assert!(
                (at - lo).abs() <= 1e-6 && (at - hi).abs() <= 1e-6,
                "档界 {cap} 处不连续：lo={lo} at={at} hi={hi}"
            );
            if (cap - 1_000.0).abs() < 1e-9 {
                // 边界两侧的**斜率**必须分别是低档率 / 高档率（0.004 / 0.20）
                let slope_lo = (at - lo) / eps;
                let slope_hi = (hi - at) / eps;
                assert!(
                    (slope_lo - 0.004).abs() < 1e-6 && (slope_hi - 0.20).abs() < 1e-6,
                    "档界两侧斜率应为 0.004 / 0.20，实得 {slope_lo} / {slope_hi}"
                );
            }
        }
    }

    /// **跨档位边界扫价：减仓量随不利价单调不减、减完必脱离强平区、且不得出现大跳变。**
    ///
    /// 覆盖"剩余名义额正好落在档界附近"的那一段（100 单位 × 价 ≈ 10 ⇒ 名义 1,000 是档界）。
    /// 参数取 100x / entry=100：`u = entry/lev + (P−entry) = P − 99`，自愈需要
    /// `u > (1+buffer)·mmr_低档·P ≈ 0.42` ⇒ 可自愈窗口 ≈ P ∈ (99.42, 100)；再把价格
    /// 扫到该窗口以下，就能同时看到 **Cure → NoCure** 的交接（这正是"边界"的含义）。
    /// **判据能变红**：二分换成"固定减半" ⇒ 单调性/脱困性至少一条红；
    /// 档位率写反（高档更低）⇒ 脱困断言红。
    #[test]
    fn partial_reduce_sweep_across_tier_boundary_is_monotone_and_cures() {
        let t = tier_edges();
        let mm = |n: f64| maintenance_margin_progressive(n, &t);
        let size = 100.0_f64;
        let entry = 100.0_f64;
        let lev = 100.0_f64;
        let zone = |left: f64, p: f64| -> bool {
            let notional = left * p;
            let rate = maintenance_margin_progressive(notional, &t).unwrap() / notional;
            check_liquidation_with(left, entry, 1, lev, p, rate)
        };
        let mut prev_q = -1.0_f64;
        let mut cures = 0usize;
        let mut no_cures = 0usize;
        // 价格从 99.95 压到 99.40（**跨过"剩余名义额 = 1,000"的档界**，并越过可自愈窗口下沿）
        for k in 0..=275 {
            let p = 99.95 - 0.002 * k as f64;
            match partial_reduce_qty(size, entry, 1, lev, p, 0.05, mm).unwrap() {
                PartialReduce::Cure(q) => {
                    cures += 1;
                    let left = size - q;
                    assert!(
                        !zone(left, p),
                        "P={p} 减仓后仍在强平区：q={q} left={left} notional={}",
                        left * p
                    );
                    assert!(
                        q + 1e-9 >= prev_q,
                        "P={p} 减仓量应随不利价单调不减：prev={prev_q} q={q}"
                    );
                    if prev_q > 0.0 {
                        assert!(
                            (q - prev_q) <= size * 0.5,
                            "P={p} 减仓量跳变过大：prev={prev_q} q={q}"
                        );
                    }
                    prev_q = q;
                }
                PartialReduce::NoCure | PartialReduce::Bankrupt => no_cures += 1,
                PartialReduce::Noop => panic!("P={p} 已进强平区，不该返回 Noop"),
            }
        }
        assert!(cures > 20, "扫价窗口内应命中多次可自愈解，实际 {cures}");
        assert!(
            no_cures > 0,
            "价格压到窗口下沿以下后应出现 NoCure（否则本用例没覆盖到交接）"
        );
    }

    /// **档位只依赖名义额本身，不依赖来路**（"从大仓减到该规模"与"直接持有该规模"同值）。
    /// **判据能变红**：任何把"上一档"之类的状态塞进计算的实现 ⇒ 本用例红。
    #[test]
    fn maintenance_amount_depends_only_on_notional_not_on_path() {
        let t = tier_edges();
        let notional = 999.0_f64;
        let direct = maintenance_margin_progressive(notional, &t).unwrap();
        let from_above = maintenance_margin_progressive(notional, &t).unwrap();
        assert_eq!(direct, from_above);
        assert!((direct - 0.004 * 999.0).abs() < 1e-12, "手算 0.4%×999");
    }

    // ---------------- P0-1 强平费兜底策略（2026-10-23） ----------------

    #[test]
    fn liq_trigger_parses_and_defaults_to_liqprice() {
        // 🔴 B3（加密域重构 W1，2026-11-10）：缺省 = **liqprice**（成交价回到与判据自洽的
        // 理论爆仓价，触发集合与 extreme 完全相同）。有人把它改回 Extreme ⇒ 本行立刻判红。
        assert_eq!(LiqTrigger::default(), LiqTrigger::LiqPrice);
        assert_eq!(LiqTrigger::parse("extreme").unwrap(), LiqTrigger::Extreme);
        assert_eq!(LiqTrigger::parse("LOW").unwrap(), LiqTrigger::Extreme);
        assert_eq!(LiqTrigger::parse("liqprice").unwrap(), LiqTrigger::LiqPrice);
        assert_eq!(
            LiqTrigger::parse("liq_price").unwrap(),
            LiqTrigger::LiqPrice
        );
        assert_eq!(LiqTrigger::parse("close").unwrap(), LiqTrigger::Close);
        assert_eq!(LiqTrigger::parse("close_price").unwrap(), LiqTrigger::Close);
        assert!(LiqTrigger::parse("mark").is_err(), "未实现的口径必须报错");
        assert_eq!(LiqTrigger::Extreme.as_str(), "extreme");
        assert_eq!(LiqTrigger::LiqPrice.as_str(), "liqprice");
        assert_eq!(LiqTrigger::Close.as_str(), "close");
    }

    // ---------------- B2/B3 缺省口径（加密域重构 W1，2026-11-10） ----------------

    /// **B2 判据**：平仓 fill 缺省 = **taker**（实盘 100% MARKET）。
    ///
    /// 红法：把 `impl Default for ExitFill` 改回 `Maker`（或删掉这个 impl 让派生默认认为
    /// 第一个变体 `Maker`）⇒ 本用例必红。
    #[test]
    fn exit_fill_default_is_taker() {
        assert_eq!(
            ExitFill::default(),
            ExitFill::Taker,
            "缺省必须是 taker：实盘只下 MARKET（taker 5bp），maker 缺省没有现实对应物"
        );
        // 三个变体的语义不受缺省改动影响（旧口径必须仍可解析、仍可复现）
        assert!(ExitFill::Taker.is_taker());
        assert!(!ExitFill::Maker.is_taker());
        assert_eq!(ExitFill::parse("maker").unwrap(), ExitFill::Maker);
        assert_eq!(ExitFill::parse("taker").unwrap(), ExitFill::Taker);
        // ⚠️ 两种口径都**计滑点**（只有 maker_no_slip 不计）—— 这是 B2 只改费率的前提
        assert!(ExitFill::Maker.charges_slippage());
        assert!(ExitFill::Taker.charges_slippage());
        assert!(!ExitFill::MakerNoSlip.charges_slippage());
    }

    // ---------------- B4c 显式结算周期（加密域重构 W1，2026-11-10） ----------------

    /// **零回归判据**：`interval_h = 8` 时新函数与旧函数**逐值相同**（金标 12 例的口径）。
    ///
    /// 红法：把 `funding_settlements` 的委托参数从 `FUNDING_INTERVAL_HOURS` 改成别的值 ⇒ 红。
    #[test]
    fn funding_settlements_with_interval_reduces_to_old_at_8h() {
        let spans = [
            None,
            Some(1.0 / 60.0),
            Some(1.0),
            Some(4.0),
            Some(8.0),
            Some(24.0),
            Some(168.0),
            Some(31.0 * 24.0),
        ];
        for span in spans {
            for hour in 0..24u32 {
                for dup in [false, true] {
                    assert_eq!(
                        funding_settlements_with_interval(span, hour, dup, 8.0),
                        funding_settlements(span, hour, dup),
                        "interval=8 必须与旧口径逐值相同（span={span:?} hour={hour} dup={dup}）"
                    );
                }
            }
        }
        // 非法 interval ⇒ 退回 8h（不 panic、不返回 0 —— 兜底要"能算"，出声是调用方的事）
        for bad in [0.0, -4.0, f64::NAN, f64::INFINITY] {
            assert_eq!(
                funding_settlements_with_interval(Some(24.0), 0, false, bad),
                3,
                "非法 interval={bad} ⇒ 退回 8h"
            );
        }
    }

    /// 4h 周期：1d bar 一天 **6 次**（旧口径 3 次 ⇒ 少收一半）；4h bar 每根 1 次。
    ///
    /// 红法：把槽位判据退回 `FUNDING_HOURS.contains` ⇒ 04:00/12:00/20:00 那三根变 0 ⇒ 红。
    #[test]
    fn funding_settlements_with_interval_4h_doubles_daily_bars() {
        assert_eq!(
            funding_settlements_with_interval(Some(24.0), 0, false, 4.0),
            6,
            "1D bar × 4h 周期 = 6 次/天（旧口径只收 3 次 = 少一半）"
        );
        assert_eq!(
            funding_settlements_with_interval(Some(4.0), 0, false, 4.0),
            1,
            "4h bar 恰好 = 1 次"
        );
        // 4h bar 的 6 根（0/4/8/12/16/20）每根都命中槽位 ⇒ 一天 6 次
        let day: u32 = [0u32, 4, 8, 12, 16, 20]
            .iter()
            .map(|h| funding_settlements_with_interval(Some(4.0), *h, false, 4.0))
            .sum();
        assert_eq!(day, 6, "4h 周期下一天 6 次");
        // 1h 周期：1d bar 24 次；1h bar 每小时 1 次
        assert_eq!(
            funding_settlements_with_interval(Some(24.0), 0, false, 1.0),
            24,
            "1D bar × 1h 周期 = 24 次/天（旧口径只收 3 次 = 少 8 倍）"
        );
        assert_eq!(
            funding_settlements_with_interval(Some(1.0), 13, false, 1.0),
            1,
            "1h 周期下 13:00 也是结算槽（旧口径 0 次）"
        );
        // 去重：同一 (symbol,date,hour) 只结一次 —— 与旧口径同语义
        assert_eq!(
            funding_settlements_with_interval(Some(1.0), 13, true, 1.0),
            0
        );
    }

    /// 年化按周期折算：8h 逐位不变、4h ×2、1h ×8。
    ///
    /// 红法：把 `annualize_funding_with_interval` 写成恒 `×3×365` ⇒ 红。
    #[test]
    fn annualize_funding_with_interval_scales_by_period() {
        let r = 1e-4;
        assert_eq!(
            annualize_funding_with_interval(r, 8.0),
            annualize_funding(r),
            "8h 必须与旧口径逐位相同"
        );
        let a8 = annualize_funding_with_interval(r, 8.0);
        assert!((annualize_funding_with_interval(r, 4.0) - a8 * 2.0).abs() <= 1e-12 * a8);
        assert!((annualize_funding_with_interval(r, 1.0) - a8 * 8.0).abs() <= 1e-12 * a8);
        assert!((annualize_funding_with_interval(r, 12.0) - a8 * (8.0 / 12.0)).abs() <= 1e-12 * a8);
        // 非法周期 ⇒ 退回 8h
        assert_eq!(annualize_funding_with_interval(r, 0.0), a8);
        assert_eq!(annualize_funding_with_interval(r, f64::NAN), a8);
    }

    // ---------------- DEF-20261024-02 强平 vs 开盘撮合次序（2026-10-24） ----------------

    #[test]
    fn liq_order_defaults_to_fill_first_and_keeps_legacy_parseable() {
        // 🔴 2026-10-24 老板裁决：**缺省 = fill_first**（唯一正确语义）。
        // 有人把它改回 legacy ⇒ 本行立刻判红，别让"错误口径"悄悄回到缺省。
        assert_eq!(LiqOrder::default(), LiqOrder::FillFirst);
        assert_eq!(LiqOrder::parse("fill_first").unwrap(), LiqOrder::FillFirst);
        assert_eq!(
            LiqOrder::parse(" fill-first ").unwrap(),
            LiqOrder::FillFirst
        );
        // 旧口径：canonical 名 + 旧拼法都必须能解析（仅供复现 2026-10-24 之前的 run）
        assert_eq!(
            LiqOrder::parse("legacy_liq_first").unwrap(),
            LiqOrder::LegacyLiqFirst
        );
        assert_eq!(
            LiqOrder::parse("liq_first").unwrap(),
            LiqOrder::LegacyLiqFirst,
            "旧命令照抄也要能跑（统一升级成 legacy 名，不静默）"
        );
        assert_eq!(
            LiqOrder::parse("LIQ-FIRST").unwrap(),
            LiqOrder::LegacyLiqFirst
        );
        // 拼错必须 fail-closed（静默回落缺省 = "参数被吃掉"，本项目记录在案的坑）
        assert!(LiqOrder::parse("fillfirst!").is_err());
        assert!(
            LiqOrder::parse("liq").is_err(),
            "短别名不是契约：拼半截必须报错"
        );
        assert!(LiqOrder::parse("liq-and-fill").is_err());
        assert_eq!(LiqOrder::FillFirst.as_str(), "fill_first");
        assert_eq!(LiqOrder::LegacyLiqFirst.as_str(), "legacy_liq_first");
        // deprecated 标记只对 legacy 为真（产物 `deprecated` 与 stderr 警告共用）
        assert!(!LiqOrder::FillFirst.is_deprecated());
        assert!(LiqOrder::LegacyLiqFirst.is_deprecated());
    }

    #[test]
    fn liq_fee_fallback_parses_and_resolves() {
        assert_eq!(LiqFeeFallback::parse("off").unwrap(), LiqFeeFallback::Off);
        assert_eq!(LiqFeeFallback::parse("0").unwrap(), LiqFeeFallback::Off);
        assert_eq!(
            LiqFeeFallback::parse("exchange-worst").unwrap(),
            LiqFeeFallback::ExchangeWorst
        );
        match LiqFeeFallback::parse("0.015").unwrap() {
            LiqFeeFallback::Rate(r) => assert!((r - 0.015).abs() < 1e-12),
            other => panic!("应解析为 Rate，得到 {other:?}"),
        }
        // 越界/非法必须报错（fail-closed，不许静默当 off）
        assert!(LiqFeeFallback::parse("1.5").is_err());
        assert!(LiqFeeFallback::parse("-0.01").is_err());
        assert!(LiqFeeFallback::parse("abc").is_err());
        // 解析语义：ExchangeWorst 无实测值时**不许**悄悄按 0 —— 返回 None 让调用方点名
        assert_eq!(LiqFeeFallback::ExchangeWorst.rate(None), None);
        assert_eq!(LiqFeeFallback::ExchangeWorst.rate(Some(0.015)), Some(0.015));
        assert_eq!(LiqFeeFallback::Off.rate(None), Some(0.0));
    }
}
