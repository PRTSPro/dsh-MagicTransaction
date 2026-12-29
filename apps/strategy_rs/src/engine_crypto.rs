//! 加密永续**撮合引擎**（2026-10-02 新增，加密支持 阶段 3b）。
//!
//! 与 [`crate::engine`]（A 股）**并列**，不是它的分支：两者的成交约束、账本、时序
//! 都不同（见下表），塞进同一个函数只会让两边的改动互相牵制。
//! `engine.rs` 因此**一行未改** —— "不破坏 A 股" 是结构保证，不靠纪律。
//!
//! | 维度 | `engine.rs`（A 股） | 本模块（加密永续） |
//! |:--|:--|:--|
//! | 成交约束 | 停牌/涨跌停 → 拒单或顺延 ≤N | **无**（7×24，没有涨跌停也没有停牌） |
//! | 方向 | 只做多 | **多空双向**（决策语义见下） |
//! | 数量 | `i64` 整手（100 股） | `f64` 小数（6 位），按**保证金**下单 |
//! | 账本 | `sim_core::portfolio::Pf` | `sim_core::pf_crypto::PfCrypto` |
//! | 费用 | 佣金+印花税+过户费 | maker/taker |
//! | 资金费 | 无 | 每次结算收付；周期 **4h/8h/1h 三档**（库内实测 4h 62.1%），按表里真实结算时刻 |
//! | 强平 | 无 | 逐 bar 用**不利极值**判定，判定价=成交价 |
//! | 除权除息 | `ca.rs` 会计层 | **无此概念**（`sim_core::crypto::uses_adjustment()` 恒 false） |
//! | 年化 | 244 天（见 `sim_core::perf` 的调用方） | **365** 天 |
//!
//! ## 决策语义：**目标方向**协议（与本模块同批定稿）
//!
//! 复用既有 decisions 契约（`action ∈ {buy, sell}` + `qty`/`frac`），不新增列：
//!
//! ```text
//!   buy  = 目标「持多」：  无仓 → 开多      持多 → 加多      持空 → 平空（全部）
//!   sell = 目标「持空」：  无仓 → 开空      持空 → 加空      持多 → 平多（全部）
//! ```
//!
//! 对称、无歧义，且**反手只需一条决策**（`buy` 持空时先平空；要同时反手做多请发两条，
//! 或后续给协议加 `target` 字段 —— 那属于契约变更，须走 backtest-cli 的契约流程）。
//!
//! ⚠️ 这与 A 股的 `sell`（减多头）**语义不同**：拿到加密决策文件时别看错。
//!
//! ## 尺寸口径
//!
//! - `weight` 给了 → **目标权重**协议（契约 v7，2026-10-22 / DEF-20261022-02）：
//!   本次下单让该标的**名义额**达到 `权益 × weight`（`margin = 名义 / 杠杆`）。优先级最高
//!   （给了 weight 就不看 `frac`/`qty`）。语义与 A 股主引擎一致，见 [`open_by_weight`]。
//! - `frac` 给了 → 投入 `可用现金 × frac` 作为**保证金**，仓位 = 保证金 × 杠杆 / 价格
//! - `qty` 给了 → 直接指定数量（整数；小数请用 `frac` 或 `weight`）
//! - 都没给 → `cfg.size_fraction × 可用现金` 作为保证金
//! - **每笔杠杆**（契约 v7 / DEF-20261022-03 ②）：决策带 `leverage` 列就用它，
//!   缺列 ⇒ 回落全局 `--leverage`
//! - **部分平仓**（契约 v7 / DEF-20261022-03 ③）：决策带 `close_frac` ⇒ 只平当前持仓的该比例；
//!   缺列 ⇒ 全平（既有行为）
//!
//! ## 时序（每根 bar 的处理次序）
//!
//! ```text
//!   ① 资金费结算（**真实费率路径**：按表里真实结算时刻；**固定费率路径**：按该符号的
//!      **真实周期**（B4c：`--funding-periods` / `--funding-interval-h`，pipeline 自动读库），
//!      取不到周期才退回 8h 槽位 00/08/16 UTC —— 那时对 4h 符号会少收一半）
//!   ②' 本根**开盘**就该成交的「平/减仓」决策先成交（缺省口径填写：见下）
//!   ② 强平检查（用本 bar 的**不利极值**：多单 low / 空单 high；成交价缺省 = 理论爆仓价）
//!   ③ 其余撮合成交（这一根是该决策的成交 bar 时）+ ③b 成交后复查强平
//!   ④ UTC 日切换时记一条权益
//! ```
//!
//! 🔴 **②' 在 ② 之前是缺省、也是唯一正确的次序**（缺陷单 DEF-20261024-02；老板 2026-10-24 裁决）：
//! 策略出场是"决策在 t 收盘 → 成交在 t+1 **开盘**"，而强平用**同一根 bar 之后**的极值去判
//! ⇒ 拿 bar 内部路径（5m 不可观测）去抢一个"开盘就已卖出"的仓位，是时序倒置。
//! 旧次序（强平先跑，实测单笔差 23~26pp）已降级为 [`rules::LiqOrder::LegacyLiqFirst`]，
//! **只为复现 2026-10-24 之前的 run 保留**（用它会 stderr 警告 + 产物 `deprecated=true`）。
//!
//! ⚠️ `FillFirst` 的开盘成交价只按 `--slippage`（固定 bp）计滑点 —— 这条**不是保留旧次序的理由**
//! （那说明滑点模型不够细，不是次序该反过来）。它被做成**可观测指标**：
//! `crypto.fill_slippage_exposure` = 在"剧烈 bar（振幅 > `--violent-bar-threshold`）"上
//! 按开盘价成交的平仓笔数与占比。
//!
//! 两档都不改"判定价 = 成交价"与"同刻强平后不得重开（`blocked`）"这两条既有承诺。

use std::collections::{BTreeMap, HashMap};

use serde_json::Value;
use sim_core::crypto as rules;
use sim_core::crypto::MaintenanceTier;
use sim_core::fmt::group_fixed;
use sim_core::order::{FillClass, Match, OrderSpec, OrderType, TimeInForce, WorkingState};
use sim_core::order::{match_activation, match_working};
use sim_core::pf_crypto::{LiqOutcome, PfCrypto};

use crate::engine::FillMode;
use crate::input::{Bar, Decision, Store};

/// 加密回测配置（刻意与 A 股 `Cfg` 分开：字段语义不同，混用会误配）
#[derive(Debug, Clone)]
pub struct CryptoCfg {
    pub capital: f64,
    /// 缺省投入比例（占**可用现金**；作为保证金，非名义额）
    pub size_fraction: f64,
    pub fill_mode: FillMode,
    pub max_positions: usize,
    /// 默认杠杆（决策无覆盖时）
    pub leverage: f64,
    pub taker_rate: f64,
    pub maker_rate: f64,
    pub slippage: f64,
    /// **平仓成交方式**（缺省 = [`rules::ExitFill::Taker`] = 实盘口径；`maker` 为历史复现口径）
    pub exit_fill: rules::ExitFill,
    /// 强平手续费率（占名义额）；缺省 0 = 参考实现。实盘 = Insurance/Liquidation Clearance Fee
    pub liq_fee_rate: f64,
    /// 强平是否没收残余保证金（实盘逐仓语义：进强平即 Bankrupt Position，残余不退）
    pub liq_forfeit_margin: bool,
    /// 固定资金费率（**该次结算**的费率小数）—— **仅在未给 `funding` 时生效**。
    ///
    /// ⚠️ 这条路径按 **8h 槽位**（00/08/16 UTC，3 次/天）结算；而交易所实际周期有
    /// **4h/8h/1h** 三档（库内实测 4h 占 62.1%）⇒ 4h 符号会**少收一半**。要准确必须给
    /// `funding`（真实费率表 + 真实结算时刻）。年化 = `rate × (24 / period_h) × 365`。
    pub funding_rate: f64,
    /// 真实资金费表路径（parquet 文件或目录）；给了就用真实费率与真实结算时刻
    pub funding: Option<String>,
    /// **逐符号资金费结算周期（小时）**（B4c · 加密域重构 W1，2026-11-10）：
    /// 由 pipeline 从库内 `crypto.funding_effective.period_h` 取**逐符号中位数**
    /// （窗口 = 本轮回测 `[start, end)`）后经 `--funding-periods` 传入。
    ///
    /// 🔴 **只在固定费率路径（`--funding-rate`）生效** —— 真实费率路径（`--funding`）
    /// 按表里**实际结算时刻**逐笔结，天然与周期无关（那是它的正确性来源）。
    /// 空 map（旧调用形态）⇒ 周期恒 8h ⇒ 与引入前**逐位相同**。
    /// ⚠️ **与 `--funding` 同时给 = bad_args**（`main.rs::funding_period_flag_conflict`，
    /// DEF-20261110-74：旧版静默收下、产物不说，研究者会拿到"以为改了周期其实没改"的读数）。
    pub funding_periods: BTreeMap<String, f64>,
    /// **全局结算周期覆盖**（`--funding-interval-h`）：显式给定 ⇒ **压过**逐符号表。
    ///
    /// 用途 = 复现旧口径（`--funding-interval-h 8` 一行回到"全年按 8h 结"）。
    /// `None`（缺省）= 用逐符号观测值，取不到则退回 8h 并在产物里出声。
    /// ⚠️ 同样**只在固定费率路径生效**；与 `--funding` 同时给 = bad_args（DEF-20261110-74）。
    pub funding_interval_h: Option<f64>,
    /// 关掉资金费（做"只测价格"的对照实验用）
    pub funding_enabled: bool,
    /// 关掉强平（1x 无杠杆跑时强平本就不触发，此项用于诊断）
    pub liquidation_enabled: bool,
    /// **逐符号维持保证金档位表**文件路径（JSON；2026-10-15 缺陷单 D-MMR）。
    ///
    /// 给了就按符号注入 `PfCrypto::tiers_by_symbol`（累进式），并允许文件顺带给出
    /// 逐符号 `liq_fee_rate`（D-LIQFEE，仅在未显式传 `--liq-fee-rate` 时生效）。
    /// 未给 ⇒ 行为与引入前**逐位一致**（简化表 / 全局 tiers）。
    pub maint_tiers: Option<String>,
    /// `--liq-fee-rate` 是否**显式**给过（显式优先于档位文件里的逐符号费率）
    pub liq_fee_explicit: bool,
    /// **目标权重双向**（DEF-20261022-18，2026-10-23）：`weight` 协议从"只增"变"可增可减"。
    ///
    /// 缺省 `false` = **与引入前逐位相同**（目标已满足/下移仍拒单，见 [`open_by_weight`]）。
    /// `true` 时：`权益×weight < 现有市值` ⇒ 走 [`PfCrypto::close`] **减仓**（不是拒单），
    /// 于是"日频再平衡 / 回撤闸门 / 净敞口上限"这类**持久下调敞口**的机制第一次可表达。
    ///
    /// 🔴 为什么要开关而不是直接改语义：`weight` 的"Δ≤0 拒单"是**契约 v7 已发布行为**
    /// （2026-10-22，DEF-20261022-02 的 ② 号边界，带回归用例）。静默改掉会让既有
    /// weight 型 run 的拒单变成成交 —— 那是"结论变了却没有信号"。
    pub weight_rebalance: bool,
    /// **再平衡死区**（占权益的比例）：`|目标−现有|/权益 ≤ 该值` ⇒ **不动手**（no-op，不拒单）。
    ///
    /// 只在 `weight_rebalance=true` 时有意义；缺省 `0.0` = 严格贴合目标。
    /// 为什么需要它：日频再平衡的对手是**权益漂移**（权益每天变 ⇒ 同一份 weight 的目标金额
    /// 每天变），没有死区时每一根 bar 都会产生一笔微调成交 —— 换手/手续费会吃掉收益
    /// （缺陷单 DEF-20261022-21 §5 反方考量点名了这条）。
    pub rebalance_tol: f64,
    pub emit_state: Option<String>,
    // ---------------- 杠杆/强平口径加固（2026-10-23，杠杆体系 P0/P1） ----------------
    /// **未覆盖符号**的强平费兜底策略（P0-1）。缺省 [`rules::LiqFeeFallback::Off`] = 现行为。
    pub liq_fee_fallback: rules::LiqFeeFallback,
    /// **部分强平**开关（P1-1）。缺省 `false` = 整笔强平（现行为）。
    pub liq_partial: bool,
    /// 部分强平的**安全区缓冲**（占维持保证金的比例）。只在 `liq_partial=true` 时有意义。
    ///
    /// 0.05 = 减仓到「权益 = 1.05 × 维持保证金」。⚠️ 这是**建模假设**（官方未公开该倍数），
    /// 产物 `crypto.liquidation_partial.rule` 会把它写出来。
    pub liq_partial_buffer: f64,
    // 🔴 `notional_lev` **已于 2026-11-02 移除**（老板裁决 A）：它名字里有 "lev" 却不是杠杆，
    //    而是 `weight` 的乘数 —— 正是"杠杆"这个词被搞混的第二来源。
    //    现在杠杆只有一个意思：**交易所整数杠杆**（`leverage` / `--leverage` / 决策列 `leverage`），
    //    它决定「保证金 = 名义 ÷ 杠杆」与强平价；要放大名义请写 `frac` + `leverage`
    //    （名义 = 权益 × frac × 杠杆）或直接抬 `weight`。
    /// **账户级总敞口上限**（`--max-gross-ratio`，2026-11-02 交易口径统一 P3）：
    /// `(Σ现有名义 + 本笔名义) / 权益 ≤ 上限`，超限**拒单**（reason 前缀 `R_GROSS`）。
    ///
    /// 与实盘 `apps/live_crypto/risk.py::max_gross_ratio` **同轴同义**（都是"总名义 ÷ 权益"）。
    /// 缺省 `None` = **不拦**（存量 run 行为逐位不变，且历史读数仍可比）；
    /// 阈值由策略/环境显式声明 —— 回测不猜实盘档位（猜了会让历史 run 失去可比性）。
    pub max_gross_ratio: Option<f64>,
    /// **账户级保证金占用上限**（`--max-margin-ratio`，同上）：
    /// `(Σ现有保证金 + 本笔保证金) / 权益 ≤ 上限`，超限拒单（reason 前缀 `R_MARGIN`）。
    ///
    /// 这是老板 2026-10-31「场口」口径的机器表达（场口 = **保证金占用**上限，默认 100%）。
    /// 缺省 `None` = 不拦。
    pub max_margin_ratio: Option<f64>,
    /// **关掉「保证金 ≥ 维持保证金」这道校验**（`--no-margin-check`，DEF-20261109-03）。
    ///
    /// 缺省 `false` = **校验开启**（那是 bug 修复，不是可选功能）；`true` 只用于
    /// "重跑历史口径做对照"。见 [`apply_order_rules`] 的第三道校验。
    pub no_margin_check: bool,
    /// **逐标的杠杆档位表**（P0-2；JSON，生成器 `scripts\v2\落地\加密杠杆与下单规则.py`）。
    ///
    /// 给了就按符号校验「该杠杆 + 该名义额真实能不能下」；未覆盖的符号**如实点名**
    /// （不静默放行成"未检测"，也不静默拒单）。缺省 `None` = 现行为（只校验全局天花板 125x）。
    pub leverage_brackets: Option<String>,
    /// **逐标的下单过滤器**（P1-2；step/tick/minNotional，同上生成器）。
    ///
    /// 给了就按符号取整数量/价格，并在**不足最小名义额时拒单**。缺省 `None` = 现行为。
    pub symbol_filters: Option<String>,
    /// **强平判定价口径**（`--liq-trigger`，2026-10-23 生产侧提出）。
    ///
    /// 缺省 [`rules::LiqTrigger::LiqPrice`]（B3，2026-11-10）= 触发用 bar 不利极值、
    /// **成交价 = 与判据自洽的理论爆仓价**（交易所穿过爆仓价即了结）。
    /// [`rules::LiqTrigger::Extreme`] = bar 不利极值，判定价 = 成交价（**历史口径**，需显式给）。
    /// `Close` = 用该 bar 收盘价判定与成交 —— **偏乐观**（插针后收回的 bar 不触发）。
    /// 产物 `crypto.liquidation_trigger` 会把两种口径的**判定次数差**与"成交价悲观度"一起回显。
    pub liq_trigger: rules::LiqTrigger,
    /// **同一根 bar 内「强平」与「当根开盘撮合」的先后次序**（`--liq-order`，
    /// 缺陷单 DEF-20261024-02，2026-10-24；**同日老板裁决把缺省改成 `FillFirst`**）。
    ///
    /// * 缺省 [`rules::LiqOrder::FillFirst`] = **唯一正确语义**：先把当根开盘的平/减仓决策
    ///   按开盘价成交，再对**剩余**仓位判强平（理由见 [`rules::LiqOrder`] 的 doc）。
    /// * [`rules::LiqOrder::LegacyLiqFirst`] = **2026-10-24 之前的历史口径**（强平先用整根 bar
    ///   极值判，那张"本根开盘卖"的单子从未成交）。**只为复现旧 run 保留**：
    ///   用它时 stderr 会警告、产物 `crypto.liq_order.deprecated = true`。
    pub liq_order: rules::LiqOrder,
    /// **bar 内路径**（B5，2026-11-10）：--bar-path {off,h_first,l_first}；缺省 Off = 零回归。
    pub bar_path: BarPath,
    /// **剧烈 bar 阈值**（振幅 `(high − low) / open` 超过它就算"流动性异常"），
    /// 只用于观测项 [`FillSlipExposure`]，**不影响任何成交**。缺省 `0.15`（15%）。
    ///
    /// 为什么要它：`FillFirst` 的开盘成交价只按 `--slippage`（固定 bp）计滑点，
    /// 而振幅 >15% 的 bar 上真实市价单会差得多 ⇒ 必须让"结论对未建模滑点有多敏感"**可观测**，
    /// 而不是靠"偏乐观"三个字压着不修（老板 2026-10-24 口径）。
    pub violent_bar_threshold: f64,
    /// **目标组合重设模式**（`--target-portfolio`，缺陷单 DEF-20261023-03 的主体，2026-10-27）。
    ///
    /// ## 它解决什么
    ///
    /// 本引擎的仓位语义是「**目标方向 + 一个 frac/weight，动作只在信号边沿产生**」。
    /// 一个"每日重排的横截面组合"（多 20 / 空 20、等权、每天换名单）在引擎里会被当成
    /// 40 只**各自独立**的方向信号，于是实测出现三类系统性失真（缺陷单 §1）：
    /// ①「仓位已满」拒单 1640（换手过渡期新仓先开、旧仓后平 ⇒ 槽位被临时挤爆）；
    /// ②「reduce_only：当前空仓」拒单 1621（池外标的 `signal=0` 被当成"发一条平仓决策"）；
    /// ③ 实际总敞口 ≈0.1%（目标 100%）—— 逐笔补买兑现不了组合目标。
    ///
    /// ## 语义（**账本口径**，不是"目标口径"）
    ///
    /// 开 ⇒ 每根有决策的 bar 把**账本**调向目标组合：
    /// * 对带 `weight` 的决策：`目标名义 = 权益 × |weight|`，
    ///   `Δ = 目标 − 当前同向市值`；`Δ > 0` 补、`Δ < 0` 减（走 [`PfCrypto::close`]）、
    ///   `|Δ|/权益 ≤ rebalance_tol` 不动手。与 [`CryptoCfg::weight_rebalance`] 的区别是
    ///   **它不需要再开那个开关**，且**执行次序**被改成"先净减、后净增"（见下）。
    /// * `reduce_only` 且当前**空仓** ⇒ **无操作**（不是拒单）：目标组合模式下
    ///   `signal=0` 的语义就是"不在目标里 ⇒ 平"，空仓时平仓没有可执行内容。
    /// * **执行次序**：同一成交时刻的一批决策里，**净减少敞口**的先跑（平/减/反手），
    ///   净增加的随后 ⇒ 腾出的槽位与保证金**当根就能复用**，不必等到下一根。
    ///   这是 ① 类拒单的**结构性**解法（不是放宽 `max_positions`）。
    ///
    /// ## 边界（**逐条写清，别指望它做更多**）
    ///
    /// * 🔴 **不放宽 `max_positions`**：老板 2026-10-26 决策（红线③不自治）。目标只数
    ///   超过槽位数时仍然拒单 —— 那说明**配置**与**目标组合**矛盾，该改配置，不该悄悄放行。
    /// * 🔴 **只处理"当根 bar 有决策"的标的**：某个标的从策略输出里**整行消失**（而不是
    ///   给一行 `weight=0`/`reduce_only`）时，引擎**不会**自动平它 —— 那需要"持仓全集"
    ///   这一份额外输入，属另开的单。策略侧的正确写法是：不在目标里就显式给一行 `weight=0`。
    /// * 🔴 **缺省 `false` ⇒ 与引入前逐位相同**：本模式下所有分支都在 `target_portfolio`
    ///   开关之内，且不改任何既有分支的判定（回归用例 `target_portfolio_off_is_bit_identical`）。
    pub target_portfolio: bool,
    /// **成本/资金费来源回显**（B1 · 加密域重构 W0，2026-11-10）。**只记录，不参与计算**。
    ///
    /// 缺省 = 全 [`CostSource::Unknown`]（= 调用方没给 `--cost-provenance`）⇒ 引擎行为与引入前
    /// **逐位相同**；产物 `crypto.costs.sources` / `crypto.costs_incomplete` 从这里来。
    /// 语义与"为什么不许猜"见 [`CostProvenance`] 的模块注释。
    pub cost_provenance: CostProvenance,
}

impl Default for CryptoCfg {
    fn default() -> Self {
        CryptoCfg {
            capital: 1_000_000.0,
            size_fraction: 0.95,
            fill_mode: FillMode::NextOpen,
            max_positions: 0,
            leverage: 1.0,
            taker_rate: rules::TAKER_RATE,
            maker_rate: rules::MAKER_RATE,
            slippage: rules::SLIPPAGE,
            // B2（加密域重构 W1，2026-11-10）：缺省 = **taker**（实盘只下 MARKET）。
            // 唯一真相在 `rules::ExitFill::default()`（回归用例 `exit_fill_default_is_taker`）。
            exit_fill: rules::ExitFill::default(),
            liq_fee_rate: rules::LIQUIDATION_FEE_RATE,
            liq_forfeit_margin: false,
            funding_rate: 0.0001,
            funding: None,
            // B4c：空周期表 + 无覆盖 ⇒ 周期恒 8h ⇒ 与引入前逐位相同（旧调用形态零回归）
            funding_periods: BTreeMap::new(),
            funding_interval_h: None,
            funding_enabled: true,
            liquidation_enabled: true,
            maint_tiers: None,
            liq_fee_explicit: false,
            weight_rebalance: false,
            rebalance_tol: 0.0,
            emit_state: None,
            liq_fee_fallback: rules::LiqFeeFallback::Off,
            liq_partial: false,
            liq_partial_buffer: 0.05,
            max_gross_ratio: None,
            max_margin_ratio: None,
            // DEF-20261109-03：缺省 false = 「保证金 ≥ 维持保证金」校验**开启**
            no_margin_check: false,
            leverage_brackets: None,
            symbol_filters: None,
            liq_trigger: rules::LiqTrigger::default(),
            // 🔴 缺省 = **正确语义**（老板 2026-10-24 裁决：错误口径不该是缺省）。
            //    旧口径降级为 LegacyLiqFirst，只为复现 2026-10-24 之前的 run。
            liq_order: rules::LiqOrder::FillFirst,
            bar_path: BarPath::Off,
            // 观测项阈值（剧烈 bar = 振幅 > 15%）；不影响成交
            violent_bar_threshold: rules::VIOLENT_BAR_THRESHOLD,
            // 目标组合重设模式（DEF-20261023-03）：缺省关 ⇒ 与引入前逐位相同
            target_portfolio: false,
            // B1（加密域重构 W0）：缺省 = 全 `Unknown` ⇒ 不冒充"已声明"，也不改任何计算
            cost_provenance: CostProvenance::default(),
        }
    }
}

// ============================================================================
// 成本/资金费**来源回显**（B1 · 加密域重构 W0，2026-11-10）
// ============================================================================
//
// ## 它解决什么（PLAN §3.2 S2）
//
// 产物 `crypto.costs` 此前只有**值**，没有"这个值是谁选的"（flag / 策略声明 / 引擎缺省 /
// 交易所真值表 / 管线自动装）。D1（平仓按 maker 而实盘 100% taker）与 D3（资金费按 8h 槽位
// 而库里 4h 占 62.1%）的共同根因之一就是：**没人知道自己用的是缺省**。
//
// ## 两条硬约束（违反就不是本批了）
//
// 1. **只记录，不参与计算**：`CostProvenance` 的每个字段都只进产物，任何成交/费用/强平
//    分支都不读它 ⇒ 缺省 `Unknown` 时引擎行为与引入前**逐位相同**。
// 2. **不传就不猜**：没有 `--cost-provenance` 时**全部 `Unknown`**（而不是"猜成 Flag"）——
//    引擎自己只知道"argv 里有没有这个旗标"，不知道"这个值是不是策略作者选的"
//    （管线/调用方才知道）。所以"策略声明 vs 调用方声明"这一层**必须由调用方告诉它**。

/// 一个成本/资金费参数值的**来源**。只进产物，不参与任何计算。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum CostSource {
    /// 未标注（没有 `--cost-provenance`，或该键没被标注）—— **不许当成"已声明"**
    #[default]
    Unknown,
    /// 本次 run 由**调用方**（CLI / `pl`）显式给定
    Flag,
    /// **策略文件 `CONFIG`**（顶层或 `params`）显式声明，并由管线透传给引擎
    Config,
    /// 引擎缺省（没给旗标、策略也没声明）—— 这就是"缺省冒充显式选择"的那一类
    EngineDefault,
    /// 来自**交易所真值表**（维持保证金档位 / 下单过滤器 / 杠杆档位 / 资金费表）
    Table,
    /// **管线自动装配**（不需要人决定，但也不是交易所原样值，如按兜底费率计）
    Auto,
}

impl CostSource {
    pub fn as_str(self) -> &'static str {
        match self {
            CostSource::Unknown => "Unknown",
            CostSource::Flag => "Flag",
            CostSource::Config => "Config",
            CostSource::EngineDefault => "EngineDefault",
            CostSource::Table => "Table",
            CostSource::Auto => "Auto",
        }
    }

    /// 严格解析（**fail-closed**：认不出的写法一律 `None`，由调用方报 bad_args）。
    ///
    /// 接受规范名与大小写/分隔符无关的别名：`unknown` / `flag` / `config` /
    /// `default` / `engine_default` / `engine-default` / `EngineDefault` / `table` / `auto`。
    /// ⚠️ 归一化时**去掉** `-` 与 `_` 再比：`EngineDefault`（驼峰）与 `engine_default`
    /// （蛇形）必须都认 —— 2026-11-10 实跑踩过：只按 `-`→`_` 归一 ⇒ 驼峰被拒，
    /// 整条加密回测 bad_args。
    pub fn parse(s: &str) -> Option<Self> {
        let k: String = s
            .trim()
            .chars()
            .filter(|c| *c != '-' && *c != '_')
            .collect::<String>()
            .to_ascii_lowercase();
        Some(match k.as_str() {
            "unknown" => CostSource::Unknown,
            "flag" => CostSource::Flag,
            "config" => CostSource::Config,
            "default" | "enginedefault" => CostSource::EngineDefault,
            "table" => CostSource::Table,
            "auto" => CostSource::Auto,
            _ => return None,
        })
    }
}

/// 参与 `costs_incomplete` 判定的**关键成本项**（= 会直接改读数的那几个）。
///
/// 为什么是这几个：`taker/maker/slippage/exit_fill` 决定每一笔成交的成本，
/// `liq_fee_rate/liq_forfeit_margin` 决定强平时剩多少权益，`funding_rate` 决定持有成本
/// —— 它们**任一**用的是引擎缺省，这一轮的成本口径就不完整（D1/D3 的形态）。
/// 真值表类（档位/过滤器/杠杆档位）另有 `Table` 来源，不算"缺省"。
pub const COST_KEY_ITEMS: &[&str] = &[
    "taker_rate",
    "maker_rate",
    "slippage",
    "exit_fill",
    "liq_fee_rate",
    "liq_forfeit_margin",
    "funding_rate",
];

/// 全部可标注项（含真值表类）。顺序即产物里的顺序。
pub const COST_ALL_ITEMS: &[&str] = &[
    "taker_rate",
    "maker_rate",
    "slippage",
    "exit_fill",
    "liq_fee_rate",
    "liq_forfeit_margin",
    "funding_rate",
    "maint_tiers",
    "symbol_filters",
    "leverage_brackets",
];

/// 逐项来源（`CryptoCfg::cost_provenance`）。只记录，不参与计算。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct CostProvenance {
    pub taker_rate_source: CostSource,
    pub maker_rate_source: CostSource,
    pub slippage_source: CostSource,
    pub exit_fill_source: CostSource,
    pub liq_fee_rate_source: CostSource,
    pub liq_forfeit_margin_source: CostSource,
    pub funding_rate_source: CostSource,
    pub maint_tiers_source: CostSource,
    pub symbol_filters_source: CostSource,
    pub leverage_brackets_source: CostSource,
}

impl CostProvenance {
    /// 全 `Unknown`（= 没有 `--cost-provenance` 时的形态）。
    pub fn unknown() -> Self {
        Self::default()
    }

    /// 取某项（未知键 ⇒ `None`）。
    pub fn get(&self, key: &str) -> Option<CostSource> {
        Some(match key {
            "taker_rate" => self.taker_rate_source,
            "maker_rate" => self.maker_rate_source,
            "slippage" => self.slippage_source,
            "exit_fill" => self.exit_fill_source,
            "liq_fee_rate" => self.liq_fee_rate_source,
            "liq_forfeit_margin" => self.liq_forfeit_margin_source,
            "funding_rate" => self.funding_rate_source,
            "maint_tiers" => self.maint_tiers_source,
            "symbol_filters" => self.symbol_filters_source,
            "leverage_brackets" => self.leverage_brackets_source,
            _ => return None,
        })
    }

    /// 设某项（未知键 ⇒ `false`，调用方据此报 bad_args）。
    pub fn set(&mut self, key: &str, src: CostSource) -> bool {
        match key {
            "taker_rate" => self.taker_rate_source = src,
            "maker_rate" => self.maker_rate_source = src,
            "slippage" => self.slippage_source = src,
            "exit_fill" => self.exit_fill_source = src,
            "liq_fee_rate" => self.liq_fee_rate_source = src,
            "liq_forfeit_margin" => self.liq_forfeit_margin_source = src,
            "funding_rate" => self.funding_rate_source = src,
            "maint_tiers" => self.maint_tiers_source = src,
            "symbol_filters" => self.symbol_filters_source = src,
            "leverage_brackets" => self.leverage_brackets_source = src,
            _ => return false,
        }
        true
    }

    /// 解析 `--cost-provenance` 的 JSON：`{"exit_fill":"EngineDefault", ...}`。
    ///
    /// **fail-closed**：非法 JSON / 未知键 / 未知取值 ⇒ `Err`（点名是哪一项）。
    /// 为什么这么严：这个旗标的**唯一作用**就是"让产物说真话"，静默忽略一个拼错的键
    /// 等于让产物继续把缺省写成 Unknown/声明值 —— 正是本批要修的形态。
    pub fn from_json_str(s: &str) -> Result<Self, String> {
        let v: serde_json::Value = serde_json::from_str(s).map_err(|e| {
            format!("不是合法 JSON（{e}）；示例：{{\"exit_fill\":\"EngineDefault\"}}")
        })?;
        let obj = v.as_object().ok_or_else(|| {
            "须为 JSON 对象（键 = 成本项名，值 = 来源枚举），例如 \
             {\"exit_fill\":\"EngineDefault\"}"
                .to_string()
        })?;
        let mut out = CostProvenance::default();
        for (k, val) in obj {
            let raw = val
                .as_str()
                .ok_or_else(|| format!("键 {k:?} 的值须为字符串（来源枚举），得到 {val}"))?;
            let src = CostSource::parse(raw).ok_or_else(|| {
                format!(
                    "键 {k:?} 的来源 {raw:?} 不认识；可用：Flag / Config / EngineDefault / \
                     Table / Auto / Unknown"
                )
            })?;
            if !out.set(k, src) {
                return Err(format!(
                    "未知成本项 {k:?}；可用：{}",
                    COST_ALL_ITEMS.join(" / ")
                ));
            }
        }
        Ok(out)
    }

    /// **一致性校验**：来源声明必须与"argv 里到底有没有那个旗标"自洽。
    ///
    /// 为什么必须有：`Flag`/`Config` 说"这个值是显式给的"，`EngineDefault` 说"用的是缺省"。
    /// 只要这两条能对不上，产物就**又**变成"说真话的工具说谎"（比没有这个字段更坏）。
    ///
    /// 规则（只查能查实的两个方向，`Table`/`Auto`/`Unknown` 不查）：
    /// * `EngineDefault` ⇒ 对应旗标**不许**出现（真用缺省）
    /// * `Flag` / `Config` ⇒ 对应旗标**必须**出现（真有显式值）
    ///
    /// `Table` / `Auto` 放宽的理由：真值表可能由管线自动装配（`--maint-tiers` 由管线传），
    /// 兜底费率/自动读库也不一定落到同名旗标上。
    pub fn validate_against(
        &self,
        seen: &std::collections::BTreeSet<String>,
    ) -> Result<(), String> {
        for key in COST_ALL_ITEMS {
            let src = self.get(key).unwrap_or_default();
            let Some(flag) = flag_of(key) else { continue };
            let given = seen.contains(flag);
            match src {
                CostSource::EngineDefault if given => {
                    return Err(format!(
                        "bad_args: --cost-provenance 说 {key} 是 EngineDefault（引擎缺省），\
                         但 argv 里给了 {flag} —— 二者矛盾（产物会自相矛盾）"
                    ));
                }
                CostSource::Flag | CostSource::Config if !given => {
                    return Err(format!(
                        "bad_args: --cost-provenance 说 {key} 是 {}（显式给定），\
                         但 argv 里没有 {flag} —— 不许把缺省标成显式",
                        src.as_str()
                    ));
                }
                _ => {}
            }
        }
        Ok(())
    }

    /// 关键项里**是否还有引擎缺省**（`Unknown` 也算不完整 —— "不知道"不等于"完整"）。
    pub fn is_incomplete(&self) -> bool {
        COST_KEY_ITEMS.iter().any(|k| {
            matches!(
                self.get(k).unwrap_or_default(),
                CostSource::EngineDefault | CostSource::Unknown
            )
        })
    }

    /// 关键项里用引擎缺省/未标注的项清单（产物里点名，别让人自己猜）。
    pub fn incomplete_items(&self) -> Vec<&'static str> {
        COST_KEY_ITEMS
            .iter()
            .copied()
            .filter(|k| {
                matches!(
                    self.get(k).unwrap_or_default(),
                    CostSource::EngineDefault | CostSource::Unknown
                )
            })
            .collect()
    }

    /// 产物用：`[(项名, 来源字符串)]`（顺序 = [`COST_ALL_ITEMS`]）。
    pub fn items(&self) -> Vec<(&'static str, &'static str)> {
        COST_ALL_ITEMS
            .iter()
            .map(|k| (*k, self.get(k).unwrap_or_default().as_str()))
            .collect()
    }
}

/// 成本项 ↔ CLI 旗标名（一致性校验用；`None` = 该键没有对应旗标）。
pub fn flag_of(key: &str) -> Option<&'static str> {
    Some(match key {
        "taker_rate" => "--taker-rate",
        "maker_rate" => "--maker-rate",
        "slippage" => "--slippage",
        "exit_fill" => "--exit-fill",
        "liq_fee_rate" => "--liq-fee-rate",
        "liq_forfeit_margin" => "--liq-forfeit-margin",
        "funding_rate" => "--funding-rate",
        "maint_tiers" => "--maint-tiers",
        "symbol_filters" => "--symbol-filters",
        "leverage_brackets" => "--leverage-brackets",
        _ => return None,
    })
}

/// 逐符号档位表（`--maint-tiers` 文件）的解析结果。
///
/// 文件契约（生成器：`工作区\缺陷清算_20261015\_gen_mmr_tiers.py`，产物
/// `报告\元数据\crypto\mmr_tiers.json`）：
/// ```json
/// { "symbols": { "BTCUSDT": { "liq_fee_rate": 0.0125,
///                             "tiers": [{"notional_cap":150000.0,"maintenance_rate":0.004,
///                                        "cumulative_maintenance_amount":0.0}, ...] } } }
/// ```
/// **本结构只被引擎消费，不参与对拍金标** —— 它的值来自交易所档位页，不是本仓自造口径。
#[derive(Debug, Default, Clone)]
pub struct MaintTiersTable {
    /// symbol → 档位表（升序 `notional_cap`）
    pub tiers: BTreeMap<String, Vec<MaintenanceTier>>,
    /// symbol → 强平清算费率（占名义额）；缺省 = 该符号未建模
    pub liq_fee_by_symbol: BTreeMap<String, f64>,
    /// 解析/校验被拒的条目（**不静默**：进产物告警与 stderr）
    pub warns: Vec<String>,
}

/// 读 `--maint-tiers` 指向的 JSON 档位文件。
///
/// **fail closed**：路径不存在 / JSON 坏 / 某符号档位结构非法 ⇒ 报错（bad_args），
/// 不"跳过坏条目继续跑"—— 档位错一位，强平距离就错一截，而回测照样跑完出数。
fn load_maint_tiers(path: &str) -> Result<MaintTiersTable, String> {
    let p = std::path::Path::new(path);
    if !p.exists() {
        return Err(format!(
            "bad_args: --maint-tiers 路径不存在：{path}（生成器见 \
             工作区\\缺陷清算_20261015\\_gen_mmr_tiers.py，产物 报告\\元数据\\crypto\\mmr_tiers.json）"
        ));
    }
    let raw = std::fs::read_to_string(p).map_err(|e| format!("bad_args: 读档位表失败：{e}"))?;
    let v: serde_json::Value =
        serde_json::from_str(&raw).map_err(|e| format!("bad_args: 档位表不是合法 JSON：{e}"))?;
    let syms = v
        .get("symbols")
        .and_then(|s| s.as_object())
        .ok_or_else(|| {
            "bad_args: 档位表缺少 symbols 对象（见 load_maint_tiers 的契约注释）".to_string()
        })?;
    let mut t = MaintTiersTable::default();
    for (sym, e) in syms {
        let rows = e
            .get("tiers")
            .and_then(|x| x.as_array())
            .ok_or_else(|| format!("bad_args: 档位表 {sym} 缺少 tiers 数组"))?;
        let mut tiers: Vec<MaintenanceTier> = Vec::with_capacity(rows.len());
        for r in rows {
            let cap = r.get("notional_cap").and_then(|x| x.as_f64());
            let rate = r.get("maintenance_rate").and_then(|x| x.as_f64());
            let cum = r
                .get("cumulative_maintenance_amount")
                .and_then(|x| x.as_f64())
                .unwrap_or(0.0);
            match (cap, rate) {
                (Some(c), Some(m)) if c > 0.0 && (0.0..1.0).contains(&m) => {
                    tiers.push(MaintenanceTier {
                        notional_cap: c,
                        maintenance_rate: m,
                        cumulative_maintenance_amount: cum,
                    })
                }
                _ => {
                    return Err(format!(
                        "bad_args: 档位表 {sym} 有条目非法（notional_cap>0 且 0≤maintenance_rate<1）：{r}"
                    ));
                }
            }
        }
        if tiers.is_empty() {
            return Err(format!("bad_args: 档位表 {sym} 的 tiers 为空"));
        }
        if tiers
            .windows(2)
            .any(|w| w[0].notional_cap >= w[1].notional_cap)
        {
            return Err(format!(
                "bad_args: 档位表 {sym} 的 notional_cap 必须严格递增（否则档位区间无意义）"
            ));
        }
        if let Some(lf) = e.get("liq_fee_rate").and_then(|x| x.as_f64()) {
            if lf > 0.0 && lf < 1.0 {
                t.liq_fee_by_symbol.insert(sym.clone(), lf);
            } else {
                t.warns
                    .push(format!("{sym}: liq_fee_rate={lf} 越界（0,1），已忽略"));
            }
        }
        t.tiers.insert(sym.clone(), tiers);
    }
    if t.tiers.is_empty() {
        return Err("bad_args: 档位表里没有任何可用的符号档位".into());
    }
    Ok(t)
}

// ================= 逐标的杠杆档位（P0-2）与下单过滤器（P1-2） =================

/// 一档杠杆档位：该档允许的最大名义额与该档的杠杆上限。
///
/// 口径来源 = Binance `leverageBracket` 的 `notionalCap` / `initialLeverage`
/// （官方端点 `GET /fapi/v1/leverageBracket` 需签名，本仓无密钥 ⇒ 用同所网页前端公开的
/// `bapi/futures/v1/friendly/future/common/brackets`：字段一一对应
/// `bracketNotionalCap ↔ notionalCap`、`maxOpenPosLeverage ↔ initialLeverage`；
/// **该 bapi 未登记在官方 API 文档里**，属"未查证 API 契约、仅实测字段"——见 docs）。
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LeverageBracket {
    pub notional_cap: f64,
    pub max_leverage: f64,
}

/// 逐标的杠杆档位表（`--leverage-brackets` 文件的解析结果）。
///
/// 文件契约（生成器 `scripts\v2\落地\加密杠杆与下单规则.py`，产物
/// `报告\元数据\crypto\leverage_brackets.json`）：
/// ```json
/// { "_meta": {...},
///   "symbols": { "BTCUSDT": { "max_leverage": 150,
///                             "brackets": [{"notional_cap": 300000.0, "max_leverage": 150}, ...] } } }
/// ```
#[derive(Debug, Default, Clone)]
pub struct LeverageBrackets {
    /// symbol → 档位（升序 `notional_cap`）
    pub by_symbol: BTreeMap<String, Vec<LeverageBracket>>,
    /// 解析/校验被拒的条目（**不静默**：进产物告警与 stderr）
    pub warns: Vec<String>,
}

impl LeverageBrackets {
    /// 该标的在**给定杠杆**下的名义额上限：取"杠杆上限 ≥ lev"的**最后一档**（cap 最大者）。
    ///
    /// 语义：交易所档位是「杠杆越高、允许的名义额越小」—— lev 落在哪一档，就受那一档的
    /// `notionalCap` 约束（实测 BTCUSDT：lev 150 ⇒ 30 万，lev 100 ⇒ 80 万，lev 10 ⇒ 1.2 亿）。
    pub fn max_notional_at(&self, code: &str, lev: f64) -> Option<f64> {
        let rows = self.by_symbol.get(code)?;
        rows.iter()
            .rev()
            .find(|r| r.max_leverage + 1e-9 >= lev)
            .map(|r| r.notional_cap)
    }

    /// 该标的的**最高杠杆**（= 首档 `max_leverage`，档位按 cap 升序）。
    pub fn max_leverage(&self, code: &str) -> Option<f64> {
        let rows = self.by_symbol.get(code)?;
        rows.first().map(|r| r.max_leverage)
    }
}

/// 读 `--leverage-brackets` 指向的 JSON。
///
/// **fail closed**：路径不存在 / JSON 坏 / 某符号档位结构非法 ⇒ 报错（bad_args），
/// 不"跳过坏条目继续跑" —— 杠杆上限错一档，就是"这个配置实盘下不出去却回测出数"。
fn load_leverage_brackets(path: &str) -> Result<LeverageBrackets, String> {
    let p = std::path::Path::new(path);
    if !p.exists() {
        return Err(format!(
            "bad_args: --leverage-brackets 路径不存在：{path}（生成器见 \
             scripts\\v2\\落地\\加密杠杆与下单规则.py，产物 报告\\元数据\\crypto\\leverage_brackets.json）"
        ));
    }
    let raw = std::fs::read_to_string(p).map_err(|e| format!("bad_args: 读杠杆档位表失败：{e}"))?;
    let v: serde_json::Value = serde_json::from_str(&raw)
        .map_err(|e| format!("bad_args: 杠杆档位表不是合法 JSON：{e}"))?;
    let syms = v
        .get("symbols")
        .and_then(|s| s.as_object())
        .ok_or_else(|| {
            "bad_args: 杠杆档位表缺少 symbols 对象（见 load_leverage_brackets 的契约注释）"
                .to_string()
        })?;
    let mut t = LeverageBrackets::default();
    for (sym, e) in syms {
        let rows = e
            .get("brackets")
            .and_then(|x| x.as_array())
            .ok_or_else(|| format!("bad_args: 杠杆档位表 {sym} 缺少 brackets 数组"))?;
        let mut brs: Vec<LeverageBracket> = Vec::with_capacity(rows.len());
        for r in rows {
            let cap = r.get("notional_cap").and_then(|x| x.as_f64());
            let lev = r.get("max_leverage").and_then(|x| x.as_f64());
            match (cap, lev) {
                (Some(c), Some(l)) if c > 0.0 && l >= 1.0 && l.is_finite() => {
                    brs.push(LeverageBracket {
                        notional_cap: c,
                        max_leverage: l,
                    })
                }
                _ => {
                    return Err(format!(
                        "bad_args: 杠杆档位表 {sym} 有条目非法（notional_cap>0 且 max_leverage≥1）：{r}"
                    ));
                }
            }
        }
        if brs.is_empty() {
            return Err(format!("bad_args: 杠杆档位表 {sym} 的 brackets 为空"));
        }
        if brs
            .windows(2)
            .any(|w| w[0].notional_cap >= w[1].notional_cap)
        {
            return Err(format!(
                "bad_args: 杠杆档位表 {sym} 的 notional_cap 必须严格递增（否则档位区间无意义）"
            ));
        }
        // 杠杆上限必须随档位**单调不增**（交易所语义：名义越大、可用杠杆越低）。
        // 违反 ⇒ 剖面自相矛盾，宁可报错也不用它算上限。
        if brs
            .windows(2)
            .any(|w| w[0].max_leverage + 1e-9 < w[1].max_leverage)
        {
            return Err(format!(
                "bad_args: 杠杆档位表 {sym} 的 max_leverage 必须随档位单调不增（否则档位语义自相矛盾）"
            ));
        }
        t.by_symbol.insert(sym.clone(), brs);
    }
    if t.by_symbol.is_empty() {
        return Err("bad_args: 杠杆档位表里没有任何可用符号".into());
    }
    Ok(t)
}

/// 逐标的下单过滤器（step / tick / 最小名义额）。
///
/// 口径来源 = Binance 公开 `GET /fapi/v1/exchangeInfo` 的 `symbols[].filters`：
/// `LOT_SIZE.stepSize`、`LOT_SIZE.minQty`、`PRICE_FILTER.tickSize`、
/// `MIN_NOTIONAL.notional`（老合约是 `MIN_NOTIONAL.minNotional`）。这些是**公开免鉴权**字段。
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SymbolFilter {
    pub step_size: f64,
    pub min_qty: f64,
    pub tick_size: f64,
    pub min_notional: f64,
}

/// 逐标的下单过滤器表（`--symbol-filters` 文件的解析结果）。
///
/// 文件契约（同上生成器）：`{ "symbols": { "BTCUSDT": {"step_size":..,"min_qty":..,
/// "tick_size":..,"min_notional":..} } }`。
#[derive(Debug, Default, Clone)]
pub struct SymbolFilters {
    pub by_symbol: BTreeMap<String, SymbolFilter>,
    pub warns: Vec<String>,
}

/// 读 `--symbol-filters` 指向的 JSON（fail-closed，规矩同 `load_leverage_brackets`）。
fn load_symbol_filters(path: &str) -> Result<SymbolFilters, String> {
    let p = std::path::Path::new(path);
    if !p.exists() {
        return Err(format!(
            "bad_args: --symbol-filters 路径不存在：{path}（生成器见 \
             scripts\\v2\\落地\\加密杠杆与下单规则.py，产物 报告\\元数据\\crypto\\symbol_filters.json）"
        ));
    }
    let raw =
        std::fs::read_to_string(p).map_err(|e| format!("bad_args: 读下单过滤器表失败：{e}"))?;
    let v: serde_json::Value = serde_json::from_str(&raw)
        .map_err(|e| format!("bad_args: 下单过滤器表不是合法 JSON：{e}"))?;
    let syms = v
        .get("symbols")
        .and_then(|s| s.as_object())
        .ok_or_else(|| "bad_args: 下单过滤器表缺少 symbols 对象".to_string())?;
    let mut out = SymbolFilters::default();
    for (sym, e) in syms {
        let g = |k: &str| e.get(k).and_then(|x| x.as_f64());
        let (Some(step), Some(min_qty), Some(tick), Some(min_notional)) = (
            g("step_size"),
            g("min_qty"),
            g("tick_size"),
            g("min_notional"),
        ) else {
            return Err(format!(
                "bad_args: 下单过滤器 {sym} 缺字段（须有 step_size/min_qty/tick_size/min_notional）：{e}"
            ));
        };
        if !(step > 0.0 && tick > 0.0 && min_qty >= 0.0 && min_notional >= 0.0) {
            return Err(format!(
                "bad_args: 下单过滤器 {sym} 数值非法（step/tick 须 >0，min_qty/min_notional 须 ≥0）：{e}"
            ));
        }
        out.by_symbol.insert(
            sym.clone(),
            SymbolFilter {
                step_size: step,
                min_qty,
                tick_size: tick,
                min_notional,
            },
        );
    }
    if out.by_symbol.is_empty() {
        return Err("bad_args: 下单过滤器表里没有任何可用符号".into());
    }
    Ok(out)
}

/// 本轮"交易所规则校验"的运行时状态（P0-2 / P1-2 / P0-3 的统计都落这里）。
#[derive(Debug, Default)]
pub struct RulesCtx {
    pub brackets: Option<LeverageBrackets>,
    pub filters: Option<SymbolFilters>,
    /// 杠杆档位检出的**拒单**（点名：符号 / 请求杠杆 / 实际上限 / 名义额）
    pub lever_rejects: Vec<String>,
    /// 🔴 **A 类**：请求杠杆 > 该标的 `leverageBracket` 首档上限（DEF-20261109-02 拆桶）
    pub lever_rejects_first_tier: usize,
    /// 🔴 **B 类**：名义额 > 该杠杆档的 `notional_cap`（DEF-20261109-02 拆桶）
    ///
    /// 为什么要拆：`rejects_n` 原来是 A+B 混一桶 ⇒ 读到 "5 笔拒单" 时无法判断
    /// 是"杠杆配错了"（策略该改）还是"这一档下名义额太大"（该降杠杆或减仓）。
    /// 两类的处置完全不同，混在一起就是**不可解释的读数**。
    /// `rejects_n` 保持 = A+B（兼容既有产物与消费侧），A/B 各自另有计数。
    pub lever_rejects_notional_cap: usize,
    /// 下单过滤器检出的**拒单**（点名：符号 / 规模 / 下限）
    pub filter_rejects: Vec<String>,
    /// 本轮涉及但档位表/过滤器表**未覆盖**的符号（不静默，进产物）
    pub lever_uncovered: Vec<String>,
    pub filter_uncovered: Vec<String>,
    /// 数量按 step 取整过的笔数 / 价格按 tick 取整过的笔数
    pub size_step_rounded_n: usize,
    pub price_tick_rounded_n: usize,
    /// **单笔量子误差**（bp，DEF-20261022-16）：只统计**真被 step 取整**的成交笔
    /// ⇒ `0.5 × step_size × 成交价 / 单笔名义 × 1e4`。
    ///
    /// 为什么要有它：不建模 step/tick/minNotional 时，1 万 USDT 档下 BTC 一笔 ≈200 USDT 的
    /// 仓位只能取 2~3 步（163 / 245 USDT），**单笔名义的离散度是量级级**的 —— 而连续量引擎
    /// 的读数是完全连续的。再给一句 `unmodeled` 常量名回答不了"这一轮到底差多少"。
    pub quant_err_bp: Vec<f64>,
    /// 误差最大的那笔：`(符号, bp)`（产物里点名，便于回查是哪只币）
    pub quant_err_worst: Option<(String, f64)>,
    /// 因 `min_notional` 被**拒单**的符号（去重；DEF-20261022-16 的 `untradable_symbols`）
    pub min_notional_blocked: Vec<String>,
    /// 目标名义/权益、保证金/权益的样本（P0-3 回显；只留聚合 + top5，不逐笔膨胀）
    pub sizing: SizingStats,
    /// **维持保证金表**（逐符号档位；来自 `--maint-tiers` 装进 `pf.tiers_by_symbol` 的那份，
    /// 在 `run()` 里复制进来）。用途：开仓前算 `maintenance_margin_progressive(名义额)`，
    /// 与初始保证金 `名义额 / 杠杆` 比较 —— 见 `apply_order_rules` 第三道校验。
    ///
    /// 🔴 **为什么现在才有它**（DEF-20261109-03，2026-11-09 老板：「这明显是个逻辑bug呀」）：
    /// 原校验只查"首档杠杆上限"与"该杠杆档的 notional cap"，**从不比较维持保证金与初始保证金**。
    /// 而逐仓下强平条件是「仓位权益 ≤ mmr × 名义额」，入场瞬间未实现盈亏 = 0 ⇒
    /// **只要 `mmr ≥ 1/杠杆`，开仓那一刻就已经可被强平**。实测 R5E（5x）9 笔 lb 强平里
    /// **4 笔**属于这一类（mmr 26.281~32.877% > 20%），而同样 5 笔在 3x 下都是赚钱的正常平仓。
    pub maint_tiers: BTreeMap<String, Vec<MaintenanceTier>>,
    /// **保证金不足（开仓即强平）** 的拒单点名 —— **独立一桶**。
    ///
    /// 🔴 不许并进 `lever_rejects`：缺陷单 DEF-20261109-02 已指出那张桶把
    /// "首档杠杆超限"与"名义额超该档 cap"两类混在一起（A/B 混桶），再塞第三类
    /// 会让 `leverage_caps.rejects_n` 彻底不可解释。
    pub margin_short_rejects: Vec<String>,
    /// **关闭第三道校验**（`--no-margin-check`）—— 只给"重跑历史口径做对照"用，
    /// **缺省 false = 校验开启**（这是 bug 修复，不是可选功能；开关存在只为可证伪）。
    pub no_margin_check: bool,
}

/// 定仓口径的**生效证据**（P0-3）：消费侧要能回答"这档到底是几倍"。
///
/// ## 四个比值的**逐字定义**（2026-10-23 修正：`max_position_leverage` 原先算错了）
///
/// 记一笔开/加仓：`N` = 实际名义额（滑点后成交价 × 数量）、`M` = 该笔保证金（`N / lev`）、
/// `E` = 决策时刻的权益（`pf.equity(&marks)`）。则：
///
/// | 字段 | 定义 | 含义 |
/// |:--|:--|:--|
/// | `max_notional_over_equity` | `max(N / E)` | **单笔**最大名义占权益 —— 🔴 **不是"账户杠杆"**（2026-11-02 口径统一改口）：账户级敞口倍数 = `Σ名义 / 净值`，见 [`BookSeries`] 的 `gross_peak` |
/// | `max_margin_over_equity` | `max(M / E)` | **单笔**保证金占用 ÷ 权益（组合级看 [`BookSeries::margin_peak`]） |
/// | `max_position_leverage` | `max(N / M)` | **逐仓杠杆**（名义 ÷ 保证金）= 下单时的 `leverage`（交易所口径） |
/// | `min_position_leverage` | `min(N / M)` | 同上取下界（同一轮里不同决策可带不同 `leverage` 列） |
///
/// 🔴 **两个同名不同义的历史坑（改口径前必读）**：
/// 1. 2026-10-23 之前 `max_position_leverage` 算成 `max(N/E) / max(M/E)`（两个独立最大值相除，
///    不是任何一笔的杠杆）—— 只有每笔比值相同才碰巧相等；现已改**逐笔** `N/M`。
/// 2. 2026-11-02 之前 `max_notional_over_equity` 被注成"账户杠杆" —— 它是**单笔**，
///    老板口径的账户级读数在 `BookSeries`（组合合计 ÷ 净值）。
#[derive(Debug, Default, Clone)]
pub struct SizingStats {
    pub opens_n: usize,
    pub sum_notional_over_equity: f64,
    pub max_notional_over_equity: f64,
    pub max_margin_over_equity: f64,
    pub max_position_leverage: f64,
    pub min_position_leverage: f64,
    /// (symbol, time, notional, margin, notional/equity, notional/margin) —— 按名义额降序留前 5
    pub top: Vec<(String, String, f64, f64, f64, f64)>,
}

impl SizingStats {
    fn record(&mut self, code: &str, time: &str, notional: f64, margin: f64, eq: f64) {
        if !(notional.is_finite() && eq.is_finite() && eq > 0.0) {
            return;
        }
        let ratio = notional / eq;
        // **逐笔**的仓位杠杆（= 下单时的 leverage）；保证金为 0 时该笔不计杠杆
        let pos_lev = if margin.is_finite() && margin > 0.0 {
            notional / margin
        } else {
            0.0
        };
        if pos_lev > 0.0 {
            if self.max_position_leverage <= 0.0 {
                self.min_position_leverage = pos_lev;
            }
            self.max_position_leverage = self.max_position_leverage.max(pos_lev);
            self.min_position_leverage = self.min_position_leverage.min(pos_lev);
        }
        self.opens_n += 1;
        self.sum_notional_over_equity += ratio;
        self.max_notional_over_equity = self.max_notional_over_equity.max(ratio);
        self.max_margin_over_equity = self.max_margin_over_equity.max(margin / eq);
        self.top.push((
            code.to_string(),
            time.to_string(),
            notional,
            margin,
            ratio,
            pos_lev,
        ));
        self.top.sort_by(|a, b| b.4.total_cmp(&a.4));
        self.top.truncate(5);
    }
}

/// **组合级敞口 / 保证金占用的时间序列**（2026-11-02 交易口径统一 P1，交易所口径）。
///
/// ## 为什么要有它（老板 2026-11-02 令：全部统一到真实交易口径）
///
/// 本引擎原先只有两个「看着像敞口」的数，**都不是老板口径的敞口倍数**：
/// - `SizingStats::max_notional_over_equity` = **单笔**最大 `N/E`（见 [`SizingStats`]）；
/// - `ExposureStats::ending_actual_exposure` = **末态**一次 `Σ|size×mark|/E`。
///
/// 老板口径（`AGENTS.md` 硬约定 3b）= **持仓市值合计 ÷ 净值**，要的是**时间序列的峰值**；
/// 单笔最大值相加会高估，只看末态会漏掉中途。
///
/// ## 口径（写死，别再改）
///
/// | 量 | 公式 | 分母 | 价源 |
/// |:--|:--|:--|:--|
/// | 敞口倍数 `gross` | `Σ_i abs(size_i × mark_i)` | 当根 `pf.equity(&marks)` | 该标的**已处理 bar 的收盘价**，无 bar 回退 `entry_price` |
/// | 保证金占用 `margin` | `Σ_i p.margin_i` | 同上 | 逐仓**开仓时锁定量**（不随价格重算，口径同交易所 `isolatedMargin`） |
///
/// 🔴 **两个口径陷阱（2026-11-02 实测，写进判据防复发）**：
/// 1. 峰值**依赖快照频率**：逐笔 148.86% vs 日末 131.32%（同一份 run，差 17.5pp）
///    ⇒ 本结构按**每根 bar 处理完**取一次样，并在产物里写 `n_obs` 让消费侧知道密度。
/// 2. **不能拿 `gross_peak / leverage` 反推保证金峰值** —— 两个峰值发生在**不同时刻**，
///    实测 1.5 档：敞口峰值在 2024-04-13、保证金峰值在 2025-11-10（且有的腿是 1x）。
#[derive(Debug, Default, Clone)]
pub struct BookSeries {
    n_obs: usize,
    sum_gross: f64,
    max_gross: f64,
    max_gross_at: String,
    max_gross_positions: usize,
    sum_margin: f64,
    max_margin: f64,
    max_margin_at: String,
    max_margin_positions: usize,
    /// 峰值时刻的净值（便于复核那个百分比的分母是多少钱）
    max_gross_equity: f64,
    max_margin_equity: f64,
}

impl BookSeries {
    /// 每个时刻（bar 处理完）采一次样。`equity ≤ 0` 的破产态不取样（分母无意义）。
    pub fn observe(&mut self, t: &str, equity: f64, gross: f64, margin: f64, n_positions: usize) {
        if !(equity.is_finite() && equity > 0.0) || !gross.is_finite() || !margin.is_finite() {
            return;
        }
        let g = gross / equity;
        let m = margin / equity;
        self.n_obs += 1;
        self.sum_gross += g;
        self.sum_margin += m;
        if g > self.max_gross {
            self.max_gross = g;
            self.max_gross_at = t.to_string();
            self.max_gross_positions = n_positions;
            self.max_gross_equity = equity;
        }
        if m > self.max_margin {
            self.max_margin = m;
            self.max_margin_at = t.to_string();
            self.max_margin_positions = n_positions;
            self.max_margin_equity = equity;
        }
    }

    pub fn gross_peak(&self) -> f64 {
        self.max_gross
    }
    pub fn gross_mean(&self) -> f64 {
        if self.n_obs == 0 {
            0.0
        } else {
            self.sum_gross / self.n_obs as f64
        }
    }
    pub fn margin_peak(&self) -> f64 {
        self.max_margin
    }
    pub fn margin_mean(&self) -> f64 {
        if self.n_obs == 0 {
            0.0
        } else {
            self.sum_margin / self.n_obs as f64
        }
    }
    pub fn n_obs(&self) -> usize {
        self.n_obs
    }
    pub fn max_gross_at(&self) -> &str {
        &self.max_gross_at
    }
    pub fn max_margin_at(&self) -> &str {
        &self.max_margin_at
    }
    pub fn max_gross_positions(&self) -> usize {
        self.max_gross_positions
    }
    pub fn max_margin_positions(&self) -> usize {
        self.max_margin_positions
    }
    pub fn max_gross_equity(&self) -> f64 {
        self.max_gross_equity
    }
    pub fn max_margin_equity(&self) -> f64 {
        self.max_margin_equity
    }
}

/// **目标敞口 vs 实际敞口**的观测（DEF-20261023-03 的**兜底观测**，2026-10-26）
///
/// ## 为什么要有它（缺陷单 §5.3 的兜底 ③ + 判据 ④）
///
/// 加密引擎的仓位语义是"目标方向 + 一个 frac/weight，动作只在信号边沿产生"，
/// **没有**「每天把账本重设到目标组合」这条路径（那是缺陷单的主体，属功能单）。
/// 于是一个"多 20 / 空 20、等权"的横截面策略在引擎里会退化成逐笔补仓：
/// 实测总敞口只有 **0.1%**（设计 100%），而报告里一切正常 —— 这正是"假读数"。
///
/// 本轮**不放宽** `max_positions`、**不改任何成交路径**（老板 2026-10-26 决策：红线③不自治），
/// 只把这件事变成**看得见的数** + 一个告警位。
///
/// ## 口径（两个数，别混）
///
/// **一、下单兑现率 `realization` = Σ实际开/加仓成交名义 ÷ Σ"要下单的"目标增量名义**
/// （**告警看这个**）。逐条 weight 决策算 `delta = 权益×|w| − 当前同向持仓市值`，
/// **只对 `delta > 0` 的（= 真要下单的）累加**；分子是该决策真正成交的 `open/increase` 名义。
/// ⇒ "目标 10 只只成交 3 只" 直接读成 0.3；而"目标已满足、不需要下单"的重复决策**不进分母**
/// （否则会被重复计目标 ⇒ 假告警）。
///
/// 🔴 **死区吞掉的增仓意图也不进分母**（2026-11-26，`DEF-20261125-01` 配套）：`Δ>0` 但
/// `Δ/权益 ≤ rebalance_tol` 时引擎根本不下单 ⇒ 那不是一次"开仓意图"。详见
/// [`ExposureObs::note_target`]（不修则横截面策略的 `realization` 会被灌到 0.15/unusable）。
///
/// 🔴 **分母只收"能开仓"的决策**（2026-11-03 修的真缺陷）：`reduce_only=true` 且带 `weight`
/// 的行 = **平仓标记**（引擎对它开仓是一律拒单）⇒ 它的"目标增量"结构上不可能被兑现，
/// 只走 [`ExposureObs::note_close_marker`]，**不进分母**。否则一个用 `frac` 开仓、
/// 只用 `weight=1e-6` 作平仓标记的**正常**策略会被灌成 `realization=0/unusable`
/// （`crypto_magic_r4b` 实测 1349 条标记 ⇒ 假告警）。
///
/// ⚠️ 为什么不用**末态持仓敞口**做判据（**第一版都踩了**，两次实测）：
/// 其一，只比末态 ⇒ 时间出场型策略（`crypto_panic_rev_5m` 持有 12 根）在最后一根恰好空仓
/// ⇒ `actual=-0.0` ⇒ 正常 run 被判"读数不可用"（实测 target=7.125/actual=-0.0/warning=true）。
/// 其二，改成"Σ每标的最近声明 |w|"当目标 ⇒ 对**按笔定仓**的策略（weight = 单笔目标市值/权益，
/// 不是组合权重）会把 40 只的最近声明相加得 5.7× ⇒ 又一次假告警（实测 status=low）。
/// ⇒ 只有"要下单的增量 vs 真成交"这个比值对**两类策略都成立**。
///
/// **二、末态敞口 `ending_*`** —— 只作参考（`Σ|w|×lev` 的**每标的最近声明** vs `Σ|size×mark|/权益`），
/// 能回答"这一轮结束时账本离目标组合差多少"，但**不参与告警判级**。
#[derive(Debug, Clone, Default)]
pub struct ExposureObs {
    /// Σ "真要下单"的目标增量名义（只累加 `delta > 0` 的那部分）
    sum_intent_notional: f64,
    /// Σ 因这些决策真正成交的开/加仓名义
    sum_filled_notional: f64,
    /// 本轮出现过多少条带 `weight` 的决策（留痕用）
    pub n_weight_decisions: usize,
    /// 其中"真要下单"的条数（分母的笔数）
    pub n_intent_orders: usize,
    /// 其中真正成交（`open`/`increase`）的条数
    pub n_filled_opens: usize,
    /// 其中带 `weight` 但 **`reduce_only=true`** 的条数 —— 「**平仓标记行**」（见 [`Self::note_close_marker`]）
    pub n_weight_close_markers: usize,
    /// 其中被 `rebalance_tol` **死区吞掉的增仓意图**条数（**不进分母**，见 [`Self::note_target`]）
    pub n_deadband_intents: usize,
    /// 每个标的**最近一次声明的目标权重绝对值** —— 末态敞口用
    last_target_abs: BTreeMap<String, f64>,
}

impl ExposureObs {
    /// 记一条决策声明的目标，以及它**要不要下单**（`delta = 目标市值 − 当前同向市值`）
    ///
    /// 🔴 **死区吞掉的增仓意图不进分母**（2026-11-26，`DEF-20261125-01` 修完暴露的配套口径错误）：
    /// `delta > 0` 但 `delta/权益 ≤ deadband`（`rebalance_tol`）时，引擎**根本不会下单**
    /// （`open_by_weight` 里 `return Ok(None)`）⇒ 它既不可能成交、也不该被算作「一次开仓意图」。
    /// 否则「价格一路跌、持仓市值永远比目标低一点点」的横截面策略会**每根 bar 每个标的**
    /// 记一次不可能兑现的意图 ⇒ 实测把 `realization` 从 0.91 灌到 **0.15 / unusable**（假告警）。
    ///
    /// 与 [`Self::note_close_marker`] 同一条原则：**分母只收「引擎会真的尝试下单」的决策**。
    /// 死的只是"什么算一次意图"的口径错误 —— 阈值 `EXPOSURE_RATIO_LOW/UNUSABLE` 一个字没动。
    fn note_target(&mut self, code: &str, w: f64, eq: f64, cur: f64, deadband: f64) {
        if !w.is_finite() {
            return;
        }
        self.n_weight_decisions += 1;
        let abs = w.abs();
        if abs > 0.0 {
            self.last_target_abs.insert(code.to_string(), abs);
        } else {
            self.last_target_abs.remove(code);
        }
        if eq.is_finite() && eq > 0.0 {
            let delta = eq * abs - cur.max(0.0);
            if delta > 0.0 {
                // 与 `open_by_weight` 的增仓分支同一条死区判据（`force_target=false` 的 weight 路径）
                if delta / eq <= deadband {
                    self.n_deadband_intents += 1;
                    return;
                }
                self.sum_intent_notional += delta;
                self.n_intent_orders += 1;
            }
        }
    }

    /// 记一笔由 weight 决策产生的开/加仓成交
    fn note_fill(&mut self, notional: f64) {
        if notional.is_finite() && notional > 0.0 {
            self.sum_filled_notional += notional;
            self.n_filled_opens += 1;
        }
    }

    /// 记一条 **`reduce_only` 的 `weight` 决策**（= 「平仓标记行」，2026-11-03 修的真缺陷）。
    ///
    /// ## 为什么它**不能**进「要下单的目标增量」分母
    ///
    /// `reduce_only` 的行在引擎里**永远开不了仓** —— [`execute`] 的第一段守门就是
    /// 「`reduce_only`：当前空仓 ⇒ 拒单（不开新仓）」/「已持同向 ⇒ 拒单」。因此这种行
    /// 产生的"目标增量"在分子上**结构性地**永远是 0：分母进多少，兑现率就被稀释多少。
    ///
    /// 实测（`crypto_magic_r4b` 全窗 2024-02-01~2026-10-30，`weight` 只作平仓标记、
    /// 开仓走 `frac`）：生成文件里平仓这一路写 `0.000001 AS weight`，runner 发给引擎的
    /// 每条平仓行都带 `reduce_only=true` + `weight=Some(1e-6)`。旧口径把这 **1349** 条
    /// 全算成"要下单的目标增量"（`Σ=1209.99` 元），而它们一笔都不可能开仓 ⇒
    /// `filled_notional=0` ⇒ `realization=0.0 / status=unusable / warning=true`。
    /// 同一个 run 实际成交 **2028** 笔（1018 open + 1010 close/liquidation）—— 假告警，
    /// 差点据此人把正确的 run 判废。
    ///
    /// ## 语义（与 `weight=0` 同款）
    ///
    /// 平仓标记 = 「该标的**不在**目标组合里」 ⇒ 目标记 **0**（从 `last_target_abs` 删掉），
    /// 而不是留一个 1e-6 的"目标敞口"。留着的后果是 `ending_target_exposure≈0.0001`，
    /// 让人误以为"这个 run 有一个 0.01% 的目标组合"。
    ///
    /// ⚠️ 这**不是放宽判据**：阈值（`EXPOSURE_RATIO_LOW/UNUSABLE`）一个字没动、
    /// `warning` 也没被直接置 false —— 变的只是"什么算一次开仓意图"的**口径错误**被修掉。
    /// 真阳性（真的用 `weight` 当定仓协议、目标没兑现）不受影响：那种行 `reduce_only=false`，
    /// 仍走 [`Self::note_target`]，见单测 `low_exposure_is_flagged_target_vs_actual` /
    /// `unusable_is_flagged_when_target_weight_barely_fills`。
    fn note_close_marker(&mut self, code: &str) {
        self.n_weight_decisions += 1;
        self.n_weight_close_markers += 1;
        self.last_target_abs.remove(code);
    }

    /// 末态目标总敞口 = `Σ|w|`（每个标的取**最近一次**声明值）
    pub fn ending_target_exposure(&self) -> f64 {
        self.last_target_abs.values().sum()
    }
}

/// 敞口偏离的**告警阈值**（`crypto.exposure.status` 的判级边界）。
///
/// ⚠️ 真值在**口径层** `sim_core::crypto::{EXPOSURE_RATIO_UNUSABLE, EXPOSURE_RATIO_LOW}`
/// —— 产物回显（`main.rs`）也要引用同一对数，写两处就会漂。这里只是本地别名，**不带数值**。
use sim_core::crypto::{EXPOSURE_RATIO_LOW, EXPOSURE_RATIO_UNUSABLE, TARGET_PORTFOLIO_DEV_TOL};

/// 敞口观测的**成品**（进 `CryptoSummary` → `--json` 的 `crypto.exposure`）
#[derive(Debug, Clone, Default)]
pub struct ExposureStats {
    pub applicable: bool,
    /// Σ "真要下单"的目标增量名义（元）
    pub intent_notional: f64,
    /// Σ 真正成交的开/加仓名义（元）
    pub filled_notional: f64,
    /// 下单兑现率 = filled / intent（**告警判级用它**）
    pub realization: f64,
    /// 末态目标敞口（`Σ|w|×lev`，每标的最近声明）
    pub ending_target_exposure: f64,
    /// 末态实际敞口（`Σ|size×mark|/权益`）
    pub ending_actual_exposure: f64,
    /// `ending_actual / ending_target`（只作参考，不判级）
    pub ending_ratio: f64,
    /// `not_applicable` / `ok` / `low` / `unusable`
    pub status: &'static str,
    /// `status ∈ {low, unusable}` ⇒ true（消费侧只读这一个布尔即可）
    pub warning: bool,
    pub n_weight_decisions: usize,
    pub n_intent_orders: usize,
    pub n_filled_opens: usize,
    /// 带 `weight` 但 `reduce_only=true` 的**平仓标记**条数（不进分母，见 [`ExposureObs::note_close_marker`]）
    pub n_weight_close_markers: usize,
    /// 被 `rebalance_tol` 死区吞掉的**增仓意图**条数（不进分母，见 [`ExposureObs::note_target`]）
    pub n_deadband_intents: usize,
    /// 末态持仓标的数（与 `open_positions` 同源，便于交叉核对）
    pub n_positions: usize,
}

impl ExposureStats {
    fn build(obs: &ExposureObs, ending_actual: f64, n_positions: usize) -> Self {
        let ending_target = obs.ending_target_exposure();
        let ending_ratio = if ending_target > 0.0 {
            ending_actual / ending_target
        } else {
            0.0
        };
        let mut st = ExposureStats {
            applicable: false,
            intent_notional: obs.sum_intent_notional,
            filled_notional: obs.sum_filled_notional,
            realization: 0.0,
            ending_target_exposure: ending_target,
            ending_actual_exposure: ending_actual,
            ending_ratio,
            status: "not_applicable",
            warning: false,
            n_weight_decisions: obs.n_weight_decisions,
            n_intent_orders: obs.n_intent_orders,
            n_filled_opens: obs.n_filled_opens,
            n_weight_close_markers: obs.n_weight_close_markers,
            n_deadband_intents: obs.n_deadband_intents,
            n_positions,
        };
        if obs.n_intent_orders == 0 || obs.sum_intent_notional <= 0.0 {
            return st;
        }
        st.applicable = true;
        st.realization = obs.sum_filled_notional / obs.sum_intent_notional;
        st.status = if st.realization < EXPOSURE_RATIO_UNUSABLE {
            "unusable"
        } else if st.realization < EXPOSURE_RATIO_LOW {
            "low"
        } else {
            "ok"
        };
        st.warning = matches!(st.status, "low" | "unusable");
        st
    }
}

/// **目标组合模式的执行次序**（DEF-20261023-03 判据②的结构性解法）：
/// 把一批同时刻决策里**净减少敞口**的排到前面（稳定分区，两类内部保持原序）。
///
/// 为什么需要：`max_positions` 管的是"当前持仓只数"，而换手过渡期里
/// "旧仓还没平、新仓已经开"会让瞬时只数超过目标只数 ⇒ 实测单轮 **1640** 条
/// 「仓位已满」拒单（缺陷单 §1）。先减后增让腾出的槽位**当根就能复用** ——
/// 这是**结构性**解法，**不放宽 `max_positions`**（老板 2026-10-26 决策：红线③不自治）。
///
/// 判定口径（与 `execute` 的语义同源，都看**账本当前状态**而不是决策侧静态推断）：
/// * 持**反向**仓 ⇒ 走"平旧"分支 ⇒ 归"减"；
/// * `reduce_only` 且当前**有同向仓** ⇒ 平/减（同向 reduce_only 本身会被 `execute` 拒，
///   归"减"类不影响结果，只是不占增仓的槽位）；
/// * 带 `weight` 且 `目标名义 < 当前同向市值` ⇒ 减（Δ≤0 在本模式下走减仓，见 [`open_by_weight`]）；
/// * 其余（空仓开仓 / 同向加仓）⇒ 归"增"。
#[allow(clippy::too_many_arguments)]
fn reorder_target_portfolio(
    list: Vec<usize>,
    decisions: &[Decision],
    plans: &[Plan],
    bars_mem: &HashMap<String, Vec<Bar>>,
    pf: &PfCrypto,
    marks: &BTreeMap<String, f64>,
    eq_by_time: &HashMap<String, f64>,
    next_open: bool,
) -> Vec<usize> {
    // 权益口径与 `open_by_weight` 同源（W81 F1）：`next_open` 用**决策时刻**权益
    // （`eq_by_time`，上一时刻末）；其它 fill_mode 用当刻 `marks`（与改前一致）。
    let eq_now = pf.equity(marks);
    let mut reduces: Vec<usize> = Vec::with_capacity(list.len());
    let mut others: Vec<usize> = Vec::with_capacity(list.len());
    for pi in list {
        let d = &decisions[plans[pi].di];
        let eq = if next_open {
            eq_by_time.get(&d.time).copied().unwrap_or(eq_now)
        } else {
            eq_now
        };
        let bar = plans[pi]
            .fill
            .and_then(|bi| bars_mem.get(&d.ts_code).and_then(|v| v.get(bi)));
        let want_long = d.action == "buy";
        let reduce = match pf.positions.get(&d.ts_code) {
            // 反向仓 ⇒ 平旧（真正的减）
            Some(p) if (p.direction > 0) != want_long => true,
            // 同向仓 + reduce_only ⇒ 平/减
            Some(_) if d.reduce_only => true,
            // 同向仓 + 目标权重下移 ⇒ 减
            Some(p) => match (d.weight, bar) {
                (Some(w), Some(b)) if eq.is_finite() && eq > 0.0 => {
                    let target = eq * w.abs();
                    target < p.size * b.exec_close()
                }
                _ => false,
            },
            // 空仓 ⇒ 只可能开/加（或"空仓平仓"的 no-op，归哪类都不产生成交）
            None => false,
        };
        if reduce {
            reduces.push(pi);
        } else {
            others.push(pi);
        }
    }
    reduces.extend(others);
    reduces
}

/// **目标组合重设模式**的生效证据（缺陷单 DEF-20261023-03 主体的判据④）。
///
/// 判据（缺陷单 §6）：
/// * ① **总敞口与目标偏差 < 20%** ⇒ `deviation ≤ dev_tol`（`within_20pct = true`）；
/// * ② 两类拒单（「仓位已满」/「reduce_only 当前空仓」）显著下降 ⇒ 由 `noop_n`（后者的
///   替代形态）与拒单列表本身回答，本结构不重复计数；
/// * ③ **缺省不开 ⇒ v1 原版两段读数逐位不变** ⇒ 由 `enabled=false` 时全零 + 回归用例保证；
/// * ④ 产物里能看到"目标敞口 vs 实际敞口" ⇒ `ending_target_exposure` / `ending_actual_exposure`。
///
/// ⚠️ `enabled=false`（缺省）时**所有字段恒 0/false** ⇒ 既有 run 的产物只多一个"全 0"块
/// （与 `crypto.exposure` 的 `applicable=false` 同款纪律：不编数）。
#[derive(Debug, Clone, Default)]
pub struct TargetPortfolioStats {
    pub enabled: bool,
    /// 生效的死区（占权益比例，来自 `--rebalance-tol`）
    pub tol: f64,
    /// 「不在目标里 ⇒ 平」但当前**空仓**的决策条数（无操作，**不是拒单**）
    pub noop_n: usize,
    /// 本模式产生的减仓/平仓成交笔数
    pub reduce_n: usize,
    /// 本模式产生的开/加仓成交笔数
    pub increase_n: usize,
    /// 末态目标总敞口（`Σ|w|`，每标的取最近一次声明）
    pub ending_target_exposure: f64,
    /// 末态实际总敞口（`Σ|size×mark|/权益`）
    pub ending_actual_exposure: f64,
    /// 偏差 = `|实际/目标 − 1|`；目标为 0 ⇒ `None`（"没有目标"与"偏差 0"是两件事）
    pub deviation: Option<f64>,
    /// 偏差是否落在判据带内（`≤ sim_core::crypto::TARGET_PORTFOLIO_DEV_TOL`）
    pub within_20pct: bool,
    /// 判据带本身（回显，别让消费侧自己猜阈值）
    pub dev_tol: f64,
}

impl TargetPortfolioStats {
    fn build(cfg: &CryptoCfg, ctr: &RunCounters, ending_actual: f64) -> Self {
        let target = ctr.exposure.ending_target_exposure();
        let deviation = if target > 0.0 {
            Some(((ending_actual / target) - 1.0).abs())
        } else {
            None
        };
        Self {
            enabled: cfg.target_portfolio,
            tol: cfg.rebalance_tol,
            noop_n: ctr.target_noop_n,
            reduce_n: ctr.target_reduce_n,
            increase_n: ctr.target_increase_n,
            ending_target_exposure: target,
            ending_actual_exposure: ending_actual,
            deviation,
            within_20pct: deviation.is_some_and(|d| d <= TARGET_PORTFOLIO_DEV_TOL),
            dev_tol: TARGET_PORTFOLIO_DEV_TOL,
        }
    }
}

/// 一笔加密成交（`qty` 为 f64 —— 这是与 A 股 `Trade` 不可共用的根因）
#[derive(Debug, Clone)]
pub struct CryptoTrade {
    pub decision_time: String,
    pub symbol: String,
    pub time: String,
    pub date: String,
    /// open / increase / reduce / close / liquidation
    pub action: String,
    pub side: String,
    pub size: f64,
    pub price: f64,
    pub fee: f64,
    pub pnl: Option<f64>,
    pub note: String,
    /// 这笔成交所属的**腿**（契约 v8 / DEF-20261108-03）。
    ///
    /// * 决策带 `leg` ⇒ 原样带上（引擎不解释标签含义）；
    /// * 强平 ⇒ [`LEG_LIQUIDATION`]（**仅当本 run 启用腿账本**时；否则 `None`）；
    /// * 不启用腿账本 ⇒ **恒 `None`** ⇒ `--emit-state` 的 `trades` **不多 leg 列**
    ///   （缺省 state 逐字节不变，判据④）。
    pub leg: Option<String>,
}

#[derive(Debug, Clone)]
pub struct CryptoReject {
    pub decision_time: String,
    pub symbol: String,
    pub side: String,
    pub reason: String,
}

#[derive(Debug)]
pub struct CryptoSummary {
    /// **价位账本回执**（B5）：stop_hit_n / tp_hit_n / armed_n（off 时全 0）
    pub levels: LevelBook,
    /// **订单模型回执**（契约 v10，2026-11-25）：挂单数 / 续成交数 / 撤单数 / 撤单原因 /
    /// 末态仍在簿上的单。决策里没有任何订单列时**全 0、明细为空** ⇒ 产物逐字节不变。
    pub orders: OrderStats,
    pub trades: Vec<CryptoTrade>,
    pub rejects: Vec<CryptoReject>,
    /// UTC 日级 [(date, 现金, 权益)]
    pub equity: Vec<(String, f64, f64)>,
    /// **决策文件的行数**（真决策数）—— 与 `trades + rejects` **不是**同一个数：
    /// 强平流水（② 价格触发 / ③c 成交后复查）不对应任何决策，且一条决策在 ③c
    /// 强平时会产生 **2 笔成交** ⇒ 原先 `stats.decisions = trades + rejects`
    /// 在发生过强平时**必然虚高**（2026-10-02 交付评估 F6）。
    /// 实测 20× run：报 2150，而真决策 2095（差 55 = 强平次数）。
    pub decisions_total: usize,
    /// **同时给了多列定仓**（qty / weight / frac 中 ≥2 列）的决策条数（2026-11-02 P2）。
    /// 非 0 ⇒ 这一轮存在"按优先级隐式取值"的决策；取值口径固定 `qty > weight > frac`。
    pub sizing_conflicts_n: usize,
    pub cash_final: f64,
    pub fees_total: f64,
    pub funding_paid: f64,
    pub realized_pnl: f64,
    pub liquidations: usize,
    /// **末态仍有仓**的标的数（口径层直接给，不让调用方从 trades 反推 ——
    /// 反推会把"曾经开过仓"当成"现在持有"，2026-10-02 审查 CE-07 修）
    pub open_positions: usize,
    /// 状态三件套输出信息（仅 `--emit-state` 时 `Some`）
    pub state: Option<crate::state_crypto::CryptoStateInfo>,
    /// **逐符号档位表**实际生效的符号数（0 = 走简化表；D-MMR 回显）
    pub tiers_used: usize,
    /// 本次回测涉及的标的中，档位表**未覆盖**的（仍走简化表）—— 如实列出，不静默
    pub tiers_uncovered: Vec<String>,
    /// 本次回测涉及的标的中，**强平清算费未建模**的符号数（D-LIQFEE 回显）
    pub liq_fee_unmodeled_n: usize,
    /// **组合级敞口 / 保证金占用时间序列**（2026-11-02 交易口径统一 P1）。
    ///
    /// 这是产物里**唯一**能回答"这一轮最高几倍敞口、保证金占用最高多少"的字段；
    /// 消费侧别再拿 `sizing.max_notional_over_equity`（单笔）或
    /// `exposure.ending_actual_exposure`（末态）当账户级读数。
    pub book: BookSeries,
    /// 本次回测涉及的标的中，**档位文件已给出实测强平费率**的符号名单（升序）。
    ///
    /// 2026-10-15 日线就绪度探针补：原先只有"未建模个数"，与 `costs.liq_fee_rate`
    /// （全局缺省 0）并读会自相矛盾（`liq_fee_rate=0` 但 `unmodeled_n=0`）。
    /// 名单让"费率值是几"与"哪些符号有实测值"两件事各自可见。
    pub liq_fee_covered: Vec<String>,
    /// 真实资金费表里各符号的**结算间隔中位数（小时）**（D-FUNDIDX 回显）；
    /// 无表时为空。消费侧用它判"固定 8h 口径对该符号准不准"。
    pub funding_intervals_h: BTreeMap<String, f64>,
    /// **固定费率路径实际用的结算周期**（B4c）：哪些符号用了观测周期、哪些退回 8h 假设。
    pub funding_period_obs: FundingPeriodObs,
    /// **逐标的**资金费累计：`code → (净支出, 结算笔数)`（DEF-20261022-20 交付）。
    ///
    /// 消费侧最常问的两个问题都由它回答：①"这 12 万是谁贡献的"（实测 OOS 基线
    /// **LABUSDT 一只占 94%**）；②"这个符号一天结几次"（笔数/持仓天数 = 实际间隔，
    /// 与 `funding_intervals_h` 互为独立证据）。累加在 `PfCrypto` 里做，本字段只搬运。
    pub funding_by_symbol: BTreeMap<String, (f64, u32)>,
    /// **显式 `frac == 0` 被跳过（不开仓）的决策条数**（契约 v5 口径，2026-10-16）。    ///
    /// 语义 = 策略显式声明"这一仓我不要"：不成交、**不进 `rejects`**（不是执行失败），
    /// 但**必须计数** —— 否则"策略算错给出 0"会静默变成"没信号"。
    /// 只对"会开/加新仓"的决策生效；平仓（`reduce_only`）与反手平旧腿照常执行；
    /// 越界（<0 / >1）**仍走 fail-closed 进 `rejects`**（口径未放宽）。
    pub frac_zero_n: usize,
    /// **目标权重双向模式**（DEF-20261022-18）：落在"目标已满足/死区"的**不动手**决策数。
    ///
    /// 与 `rejects` **刻意分开**：日频再平衡的绝大多数决策日都是"已满足"（权益漂移使目标
    /// 每天微变），若进拒单会把真正的失败淹掉。只在 `--weight-rebalance` 打开时可能非 0。
    pub rebalance_noop_n: usize,
    /// **目标权重下移产生的减仓成交数**（`reduce`/`close`）—— "能力真的生效了"的产物证据。
    pub rebalance_reduce_n: usize,
    // ---------------- 杠杆/强平口径加固（2026-10-23） ----------------
    /// 部分强平（P1-1）的**减仓笔数**（`liquidation_partial_n`）与**整笔强平笔数**。
    /// `liquidations`（= 事件总数）与它们的关系：`liquidations == partial_n + full_n`。
    pub liq_partial_n: usize,
    pub liq_full_n: usize,
    /// 其中**"减仓无法自愈"**（`LiqOutcome::NotCurable`）的笔数 —— 与破产仓分开，
    /// 让消费侧能判断本轮强平落在哪个 regime（跨档位可自愈 vs 常态整笔了结）。
    pub liq_not_curable_n: usize,
    /// 逐符号**本轮生效的强平费率**（P0-1；含兜底后的值）。
    ///
    /// 只收录 `involved_syms`；未覆盖且无兜底的符号费率 = 0（= 未建模，另见
    /// `liq_fee_uncovered` 点名）。**消费侧要引用费率就引这里**，别只看全局缺省。
    pub liq_fee_effective: BTreeMap<String, f64>,
    /// 未覆盖符号实际用到的**兜底费率**；`None` = 兜底策略要求"用实测最大值"但表里没有实测值
    /// （无从兜底 —— 产物必须显式说出来，不许悄悄按 0）。
    pub liq_fee_fallback_rate: Option<f64>,
    /// 本轮会按**兜底/0** 计强平费的符号名（点名，不静默）。
    pub liq_fee_uncovered: Vec<String>,
    /// 逐标的杠杆档位（P0-2）：实际生效符号数 / 未覆盖符号名（点名）。
    pub leverage_caps_used: usize,
    pub leverage_caps_uncovered: Vec<String>,
    /// 杠杆档位/下单过滤器引起的**拒单条数**与拒单原因（前 20 条，逐条点名）。
    pub leverage_cap_rejects_n: usize,
    /// A 类（请求杠杆 > 首档上限）与 B 类（名义额 > 该档 cap）各自的条数 —— DEF-20261109-02。
    /// `leverage_cap_rejects_n` = A + B（保持兼容）；这两项只做**可解释性**。
    pub leverage_cap_rejects_first_tier_n: usize,
    pub leverage_cap_rejects_notional_cap_n: usize,
    /// **保证金不足（开仓即强平）** 的拒单条数与前 20 条点名（DEF-20261109-03）。
    /// 与 `leverage_cap_rejects_n` **分开两桶**：前者是"档位/过滤器"，本项是
    /// "初始保证金 < 维持保证金"（见 `apply_order_rules` 第三道校验）。
    pub margin_short_n: usize,
    pub margin_short_samples: Vec<String>,
    pub order_filter_rejects_n: usize,
    pub rule_rejects_sample: Vec<String>,
    pub order_filters_used: usize,
    pub order_filters_uncovered: Vec<String>,
    pub size_step_rounded_n: usize,
    pub price_tick_rounded_n: usize,
    /// 定仓口径证据（P0-3）
    pub sizing: SizingStats,
    /// 强平判定价口径的对拍统计（P0 加固，`--liq-trigger`）
    pub liq_trigger: LiqTriggerStats,
    /// **未建模滑点的暴露度**（老板 2026-10-24 口径：把"偏乐观"变成可观测指标）
    pub fill_slip: FillSlipExposure,
    /// **量化误差的分布**（DEF-20261022-16）：`n` 笔被 step 取整的成交里，
    /// 单笔量子误差（`0.5×step×价/名义`）的中位与最大 bp —— 回答"这一轮的读数离连续量有多远"。
    pub quant: QuantStats,
    /// **目标敞口 vs 实际敞口**（DEF-20261023-03 的兜底观测）：不改成交路径，只把
    /// "设计要 100% 敞口、账本只有 0.1%"这件事变成可判读的数 + 告警位。
    pub exposure: ExposureStats,
    /// **目标组合重设模式**的生效证据（DEF-20261023-03 主体，`--target-portfolio`）
    pub target_portfolio: TargetPortfolioStats,
}

/// **量化误差统计**（`crypto.order_filters.quantization` 的引擎侧来源，DEF-20261022-16）。
///
/// 口径（写死，别在别处再算一遍）：
/// * 单笔量子误差（bp）= `0.5 × step_size × 成交价 / 单笔名义 × 1e4` ——
///   即"取整最多让这一笔偏离半步"的相对量；`step_notional = step × 价`。
/// * **只统计真被取整的成交笔**（`size` 落在 step 网格之外的那些）；落在网格上的笔误差为 0，
///   计入分母会把中位数稀释成 0，反而看不出问题。
/// * `max_bp` / `worst_symbol` 用于**点名最差的币**（高价币在小资金档最容易中招：BTC 一步 ≈81.7 USDT）。
#[derive(Debug, Clone, Default)]
pub struct QuantStats {
    pub n: usize,
    pub median_bp: f64,
    pub max_bp: f64,
    pub worst_symbol: String,
    /// 因 `min_notional` 被拒的符号（去重、按名排序）
    pub untradable_symbols: Vec<String>,
}

/// **未建模滑点的暴露度**（`crypto.fill_slippage_exposure` 的引擎侧来源）。
///
/// ## 为什么要有它（老板 2026-10-24）
///
/// `FillFirst` 的开盘成交价 = `open × (1 ∓ slippage)`，滑点是**固定 bp**、与流动性无关。
/// 而真正改变结论的那批成交（崩盘 bar 上的止损）恰恰发生在**振幅 30%~75%** 的 bar 上，
/// 那里真实市价单会差得多。老板的裁决是：**这不是保留旧次序的理由，但必须变成数字** ——
/// 于是有了本结构：任何杠杆结论都能自带一句"我有多依赖未建模滑点"。
///
/// ## 三个字段的逐字定义（别混）
///
/// * `n_close_fills` —— 本轮**平/减仓成交**（`action ∈ {close, reduce}`）的总笔数（分母）。
/// * `violent_bar_fills_n` —— 其中发生在「**剧烈 bar**」上的笔数。剧烈 bar 的定义：
///   该决策的成交 bar 满足 `(high − low) / open > threshold`。**只在 `--fill-mode next_open`
///   （缺省）下统计** —— 那种模式成交价才取**开盘价**；`close`/`next_close` 取收盘价，
///   不受"开盘单被强平抢先"这条口径影响，故不计入（否则分母掺进无关成交）。
/// * `violent_bar_fills_share` —— `violent_bar_fills_n / n_close_fills`（分母 0 ⇒ `None`，
///   产物给 `null`：**"没有平仓"和"0%"是两件事**，不许糊成 0）。
///
/// ⚠️ 这是**观测项**：它不改变任何成交、不进 `perf`、不影响判据 —— 只回答问题
/// "本轮的平仓里有多少笔的真实滑点没被建模"。
#[derive(Debug, Default, Clone)]
pub struct FillSlipExposure {
    pub threshold: f64,
    pub n_close_fills: usize,
    pub violent_bar_fills_n: usize,
}

impl FillSlipExposure {
    pub fn share(&self) -> Option<f64> {
        if self.n_close_fills == 0 {
            None
        } else {
            Some(self.violent_bar_fills_n as f64 / self.n_close_fills as f64)
        }
    }

    /// 记一笔平/减仓成交：`amp` = 成交 bar 的振幅 `(high − low) / open`（非有限值当 0）。
    fn record_close(&mut self, amp: f64, at_open: bool) {
        self.n_close_fills += 1;
        if at_open && amp.is_finite() && amp > self.threshold {
            self.violent_bar_fills_n += 1;
        }
    }
}

/// 真实资金费序列：`symbol → 按时间升序的 (结算时刻, 费率, 标记价)`。
///
/// 费率单位 = **该次结算**的小数（0.0001 = 0.01%），**有正负**：正 = 多头付空头。
/// 🔴 **不是"per-8h"**（DEF-20261022-20 修正）：交易所会在极端行情把间隔切成 4h/1h
/// （实测 `LABUSDT` 2026-06 整月 1h 一结、单次 −0.1%~−2%），按表里的 `funding_time`
/// **逐笔**结才对 —— 每条记录都对应交易所**真收过一次**。
/// 标记价用交易所给的 `mark_price`（**不是 bar 收盘价**）—— 资金费按标记价的名义额计，
/// 拿收盘价算是常见但真实的偏差。
pub type FundingTable = BTreeMap<String, Vec<(String, f64, f64)>>;

/// 读 `--funding` 指向的资金费表（parquet 文件或目录）。
///
/// 列契约 = `md_tools crypto query --dataset funding` 的导出列：
/// `symbol, funding_time, funding_rate, mark_price`（**不可改名**）。
fn load_funding(path: &str) -> Result<FundingTable, String> {
    let p = std::path::Path::new(path);
    if !p.exists() {
        return Err(format!("bad_args: --funding 路径不存在：{path}"));
    }
    let src = if p.is_dir() {
        format!("{}/**/*.parquet", path.replace('\\', "/"))
    } else {
        path.replace('\\', "/")
    };
    let con = duckdb::Connection::open_in_memory().map_err(|e| format!("error: {e}"))?;
    // 与 pool.rs::harden() 同规矩：本机坏代理下 icu autoload 会无限挂死
    for s in [
        "SET autoinstall_known_extensions=false",
        "SET autoload_known_extensions=false",
    ] {
        let _ = con.execute(s, []);
    }
    let mut stmt = con
        .prepare(&format!(
            "SELECT symbol, CAST(funding_time AS VARCHAR), funding_rate, mark_price \
             FROM read_parquet('{src}') ORDER BY symbol, funding_time"
        ))
        .map_err(|e| {
            format!(
                "bad_args: --funding 读取失败（列契约须为 \
                              symbol/funding_time/funding_rate/mark_price）：{e}"
            )
        })?;
    let rows = stmt
        .query_map([], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, f64>(2)?,
                r.get::<_, f64>(3)?,
            ))
        })
        .map_err(|e| format!("bad_args: --funding 查询失败：{e}"))?;
    let mut out: FundingTable = BTreeMap::new();
    for row in rows {
        let (sym, t, rate, mark) = row.map_err(|e| format!("error: {e}"))?;
        // 🔴 **同源判定**（2026-10-28，B3）：三条判定的**唯一实现**在
        // `sim_core::crypto::funding_row_valid`（业务层 `funding_effective.is_valid` 调同一个函数）。
        // 引擎这里只负责把它变成 fail-closed 的 `Err`（**行为不变**：仍是整轮拒绝、仍打同一句话）。
        // ⚠️ NULL 在上一行 `r.get::<_, f64>(..)` 就已经 Err（读取处拒绝）—— 那是引擎既有形态，
        //    本函数用 `Option` 表达 NULL 正是为了把这条也写进共享口径（业务层能判、引擎读不进来）。
        if let Some(reason) = rules::funding_row_valid_vals(rate, mark) {
            return Err(format!(
                "rejected: --funding 含非法值（{sym} {t}：rate={rate} mark={mark}，reason={reason}）\
                 —— 费率须有限、标记价须为正"
            ));
        }
        out.entry(sym).or_default().push((t, rate, mark));
    }
    if out.is_empty() {
        return Err(format!("rejected: --funding 表为空（{path}）"));
    }
    Ok(out)
}

/// 结算推进：把 `(last_t, t]` 窗口内的资金费结给**所有持仓**。
///
/// `"YYYY-MM-DD HH:MM:SS"` → 自 1970-01-01 的秒数（UTC naive）；格式不符返回 `None`。
///
/// 自己算而不用 chrono：本仓没有该依赖，且只需要「同一批格式固定字符串之间求差」，
/// 引入依赖不值当。日期用 Howard Hinnant 的 `days_from_civil`（对负数年份也正确）。
fn ts_seconds(s: &str) -> Option<i64> {
    let num = |a: usize, n: usize| -> Option<i64> { s.get(a..a + n)?.parse::<i64>().ok() };
    if s.len() < 19 {
        return None;
    }
    let (y, mo, d) = (num(0, 4)?, num(5, 2)?, num(8, 2)?);
    let (h, mi, se) = (num(11, 2)?, num(14, 2)?, num(17, 2)?);
    if !(1..=12).contains(&mo) || !(1..=31).contains(&d) {
        return None;
    }
    let y = if mo <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = (mo + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    let days = era * 146097 + doe - 719468;
    Some(days * 86400 + h * 3600 + mi * 60 + se)
}

/// 宽松版 [`ts_seconds`]：纯日期（`YYYY-MM-DD`）按当日 `00:00:00` 解释。
///
/// 用于 **bars 与资金费表的时间比较**：bars 的 `time` 可能是 DATE 字符串
/// （日线快照）而资金费表恒是 `YYYY-MM-DD HH:MM:SS` —— 直接字符串比较会把
/// `"2024-10-02" < "2024-10-02 00:00:00"` 判成"表起点更晚"（假报警）。
fn ts_seconds_loose(s: &str) -> Option<i64> {
    ts_seconds(s).or_else(|| {
        if s.len() == 10 {
            ts_seconds(&format!("{s} 00:00:00"))
        } else {
            None
        }
    })
}

/// 从 bars 的时刻网格推断 **bar 跨度（小时）** —— 供固定费率资金费按跨度折算。
///
/// 🔴 **取"众数间隔"而不是"最小间隔"**（2026-10-02 交付评估 F-07）：
/// 原实现把**所有标的的时刻合并**后取相邻不同时刻的**最小正间隔** ——
/// 只要混进一根离网格 bar（例如 1d 数据里出现一根 `01:00`，或某标的多一个时刻），
/// 最小间隔就塌成 1h ⇒ `funding_settlements` 走槽位制 ⇒ **每天只结 1 次**
/// （静默回到 CE-01 的 2/3 低估，且没有任何断言盯着）。
/// 现在**逐标的**算相邻间隔并取**众数**：网格本身决定众数，个别异常 bar
/// 只贡献 2 个异常间隔、改变不了它；平局取**较大**间隔（保守，宁可少结不多收）。
///
/// 🔴 为什么必须有它（2026-10-02 修的真 bug）：固定费率路径原先恒传 `None`，
/// 而 `funding_settlements(None, ..) = 1`，1d bar 的时刻恒为 `00:00`（`is_funding_hour(0)=true`）
/// ⇒ **每天只结 1 次，真实是 3 次，系统性低估持仓成本 2/3**。
/// 口径层 `crypto.rs:139-141` 早已写明要按跨度折算，只是引擎侧从没把跨度传进去。
fn infer_bar_span_hours(bars_mem: &HashMap<String, Vec<Bar>>) -> Option<f64> {
    let mut counts: std::collections::BTreeMap<i64, usize> = std::collections::BTreeMap::new();
    for bars in bars_mem.values() {
        let times: Vec<i64> = bars
            .iter()
            .filter_map(|b| ts_seconds_loose(&b.time))
            .collect();
        for w in times.windows(2) {
            let g = w[1] - w[0];
            if g > 0 {
                *counts.entry(g).or_insert(0) += 1;
            }
        }
    }
    counts
        .into_iter()
        .max_by_key(|(g, n)| (*n, *g))
        .map(|(g, _)| g as f64 / 3600.0)
}

/// **资金费周期观测**（B4c · 加密域重构 W1，2026-11-10）—— 固定费率路径到底用了什么周期。
///
/// 存在的唯一理由：**"自动读库"不许变成"静默改数"**。周期从 8h 换成 4h/1h 会让结算次数
/// 翻倍/涨 8 倍（资金费成本同向变），所以"哪些符号真的用上了观测周期、哪些退回了 8h 假设"
/// 必须进产物（PLAN §4 B4c 判据 ②③）。
#[derive(Debug, Default, Clone)]
pub struct FundingPeriodObs {
    /// 真正用上的周期：`code → interval_h`（`--funding-interval-h` 覆盖或库内观测值）
    pub used: BTreeMap<String, f64>,
    /// **没有周期记录 ⇒ 退回 8h 假设**的符号（点名，不静默）
    pub assumed_8h: std::collections::BTreeSet<String>,
}

impl FundingPeriodObs {
    /// 产物口径：`observed`（全部符号都有观测周期）/ `assumed_8h`（有符号退回假设）/
    /// `override`（本轮由 `--funding-interval-h` 显式给定）。
    pub fn source(&self, override_given: bool) -> &'static str {
        if override_given {
            "override"
        } else if self.assumed_8h.is_empty() && !self.used.is_empty() {
            "observed"
        } else {
            "assumed_8h"
        }
    }

    /// 本轮"实际生效周期"的代表值（中位数）—— fixed 路径的年化用它，不用写死的 8。
    pub fn median_h(&self) -> Option<f64> {
        if self.used.is_empty() {
            return None;
        }
        let mut v: Vec<f64> = self.used.values().copied().collect();
        v.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        let n = v.len();
        Some(if n % 2 == 1 {
            v[n / 2]
        } else {
            (v[n / 2 - 1] + v[n / 2]) / 2.0
        })
    }
}

/// 资金费推进的**时间上下文** —— 打包成结构体而非三个平铺参数：
/// 既避开 clippy `too_many_arguments`，也让「上一根时刻 / 当前时刻 / bar 跨度」
/// 三者的关系在调用点一目了然（它们必须来自同一次时钟推进）。
struct FundingClock<'a> {
    /// 上一根 bar 的时刻（首根为空串）
    last_t: &'a str,
    /// 当前 bar 的时刻
    t: &'a str,
    /// bar 跨度（小时）；`None` = 推断不出（退化为「每天 1 次」）
    span_h: Option<f64>,
}

/// 资金费推进的**可变状态**（三件互不重叠的记账）—— 打包成结构体而不是三个平铺参数：
/// `apply_funding` 的参数已到 clippy `too_many_arguments` 阈值（B4c 加 `period_obs` 后判红），
/// 而且这三件**必须活过整个 run**（每次调用只借用一次），打包后调用点也短了。
struct FundingState<'a> {
    /// 固定费率路径的 `(symbol, day, hour)` 去重集合
    done: &'a mut std::collections::HashSet<(String, String, u32)>,
    /// 真实费率路径的每标的**结算游标**（见 `apply_funding` 内真实费率分支的说明）
    cursor: &'a mut std::collections::HashMap<String, usize>,
    /// B4c：固定费率路径实际用了哪些周期（只记账，不改计算 —— 判据要能回答"数为什么变了"）
    period_obs: &'a mut FundingPeriodObs,
}

/// 两条路径（**互斥，由 `--funding` 是否给出决定**）：
/// - **真实费率**：按表里的**实际结算时刻**逐笔结，用表里的 `mark_price`
/// - **固定费率**（兜底/对照）：按该符号的**真实结算周期**折算次数
///   （B4c：`--funding-periods` / `--funding-interval-h`；没给才退回 8h 槽位 00/08/16 UTC），
///   用该标的**最近一次已知收盘价**（`marks` 里的值 —— 不是当前 bar 的价，当前 bar 属于别的标的）
fn apply_funding(
    pf: &mut PfCrypto,
    funding: Option<&FundingTable>,
    cfg: &CryptoCfg,
    marks: &BTreeMap<String, f64>,
    clock: &FundingClock<'_>,
    state: &mut FundingState<'_>,
) {
    let (done, cursor, period_obs) = (&mut *state.done, &mut *state.cursor, &mut *state.period_obs);
    let (last_t, t, span_h) = (clock.last_t, clock.t, clock.span_h);
    if !cfg.funding_enabled {
        return;
    }
    // 持仓快照（apply_funding 会改 pf，不能边遍历边借）
    let held: Vec<String> = pf.positions.keys().cloned().collect();
    if held.is_empty() {
        return;
    }
    if let Some(table) = funding {
        for code in &held {
            let Some(series) = table.get(code) else {
                continue; // 覆盖性在 run() 入口已 fail-closed 检查过
            };
            // 🔴 **走游标，不每次全表扫**（2026-10-02 全项目审查 rust-strategy-06 修）：
            // `series` 按 `funding_time` 升序，而原先每根 bar 都对**整个** series
            // 线性扫一遍 —— 已结过的部分每 bar 白扫一次。实测边际 4.3 ns/行/bar，
            // 外推 1m × 2 年 × 5 持仓 ≈ **47 秒纯开销**（取数本身才几秒）。
            // 游标单调右移 ⇒ 摊还 O(1)；语义与逐行扫**逐位等价**：
            //   `st <= t` 才结算、`st > last_t` 才算新（半开区间 (last_t, t]），
            //   一旦 `st > t` 就 break（后面只会更晚）。
            let cur = cursor.entry(code.clone()).or_insert(0);
            while *cur < series.len() {
                let (st, rate, mark) = &series[*cur];
                if st.as_str() > t {
                    break; // 该笔还没到结算时刻，后面的更晚
                }
                // 半开区间 (last_t, t]：既不漏（跨 bar 缺口也覆盖），也不重（同刻不重复结）
                if st.as_str() > last_t {
                    pf.apply_funding(code, *mark, *rate, 1);
                }
                *cur += 1;
            }
        }
        return;
    }
    // 固定费率兜底路径
    //
    // 🔴 **本路径的结算周期来自 `cfg.funding_periods` / `cfg.funding_interval_h`**（B4c，
    //    2026-11-10）：库内 `crypto.funding_effective.period_h` 实测 4h **62.1%** / 8h 34.5% /
    //    1h 3.3% ⇒ 一律按 8h 结会让 4h 符号**少收一半**、1h 符号**少收 7/8**。
    //    没给周期（旧调用形态）⇒ `iv = 8.0` ⇒ 与引入前**逐位相同**。
    //    退回 8h 的符号进 `period_obs.assumed_8h`（**出声**，不静默）。
    let hour: u32 = t.get(11..13).and_then(|h| h.parse().ok()).unwrap_or(99);
    // 🔴 **不要在这里按槽位早退**（2026-10-02 交付评估 F-06）：`funding_settlements`
    // 的 `span ≥ interval` 分支**故意不看 hour**（日线 bar 落不到槽位上，
    // 不按跨度折算就只收 1 次、系统性低估 2/3 —— 那是 CE-01 修过的 bug）。
    // 而原先这里先 `if !is_funding_hour(hour) { return }` ⇒ 对"跨度 ≥interval 但时刻
    // ∉ 槽位"的网格（06:00 对齐的日线、被缺口拉成 9h 的稀疏网格）
    // **一次都不收**（不是少收 2/3，是全漏）。hour 门交给口径层按跨度自行决定。
    let day = &t[..10.min(t.len())];
    for code in &held {
        if !done.insert((code.clone(), day.to_string(), hour)) {
            continue;
        }
        let Some(price) = marks.get(code).copied() else {
            continue; // 该标的还没有任何 bar → 无价可依，跳过（会在 rejects/notes 侧可见）
        };
        // 本轮该符号的结算周期（显式覆盖 > 逐符号观测 > 8h 假设）
        let (iv, observed) = match cfg.funding_interval_h {
            Some(v) => (v, true),
            None => match cfg.funding_periods.get(code) {
                Some(v) => (*v, true),
                None => (rules::FUNDING_INTERVAL_HOURS, false),
            },
        };
        if observed {
            period_obs.used.insert(code.clone(), iv);
        } else {
            period_obs.assumed_8h.insert(code.clone());
            period_obs.used.insert(code.clone(), iv);
        }
        // 按 bar 跨度与**该符号的周期**折算结算次数（`None` = 推断不出，退化为每天 1 次）。
        // 1d bar + 8h ⇒ 3 次/天；+ 4h ⇒ 6 次/天；+ 1h ⇒ 24 次/天。
        let n = rules::funding_settlements_with_interval(span_h, hour, false, iv);
        if n > 0 {
            pf.apply_funding(code, price, cfg.funding_rate, n);
        }
    }
}

/// 资金费结算**间隔**的中位数（小时）—— 缺陷单 D-FUNDIDX 的产物字段用。
///
/// 为什么是"中位数"：交易所会把某符号的周期在 8h/4h/1h 之间切换（L1 实测：
/// 触 cap 自动切 1h、连续 16 个周期平静回 4h），**逐符号**取中位数才能代表
/// "这个符号通常多久结一次"；用均值会被切换期的离群间隔带偏。
///
/// 少于 2 个结算点 ⇒ `None`（一个点没有间隔，不能编一个出来）。
fn median_funding_interval_hours(series: &[(String, f64, f64)]) -> Option<f64> {
    if series.len() < 2 {
        return None;
    }
    let mut gaps: Vec<f64> = Vec::with_capacity(series.len() - 1);
    for w in series.windows(2) {
        let (a, b) = (ts_seconds_loose(&w[0].0), ts_seconds_loose(&w[1].0));
        if let (Some(a), Some(b)) = (a, b) {
            let g = (b - a) as f64 / 3600.0;
            if g > 0.0 {
                gaps.push(g);
            }
        }
    }
    if gaps.is_empty() {
        return None;
    }
    gaps.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let n = gaps.len();
    let med = if n % 2 == 1 {
        gaps[n / 2]
    } else {
        (gaps[n / 2 - 1] + gaps[n / 2]) / 2.0
    };
    Some((med * 1000.0).round() / 1000.0)
}

/// 一条决策的执行计划：决策下标 → 成交 bar 在**该标的 bars 内**的下标。
///
/// 用命名结构体而不是嵌套元组：初版写成 `(usize, Option<(usize, usize)>, Option<String>)`，
/// 里层那个 `(usize, usize)` 的第二个元素根本没用上 —— clippy 的 `type_complexity` 报得对，
/// 这种形状读代码的人根本看不出哪个是哪个。
struct Plan {
    /// `decisions` 里的下标
    di: usize,
    /// 成交 bar 在 `bars_mem[该标的]` 内的下标；`None` = 找不到（区间末端 / 无该标的行情）
    fill: Option<usize>,
    /// 放弃原因（仅在 `fill == None` 时有意义）
    giveup: Option<String>,
}

// ══════════════════════════════════════════════════════════════════════════════
// 契约 v10（2026-11-25）：**订单类型与成交价建模**（限价单 / 条件单）
// ══════════════════════════════════════════════════════════════════════════════
//
// 语义正本 = `sim_core::order`（模块文档里有币安官方链接、三张规则表、"不建模什么"）。
// 这里只做**引擎侧的接线**：决策列 → `OrderSpec`（预检一次）→ 成交 bar 上撮合 →
// 没成交就进 [`RestingBook`]，后续每根 bar 复查；成交时把「成交价 + 费率类」交给账本。
//
// 🔴 零回归承诺：决策里**四列全空** ⇒ `specs[di] = None` ⇒ 走 `execute(..., fill=None)` ⇒
// 成交价仍是 `fill_mode` 的 `exec_open`/`exec_close`、费率仍是账本原口径
// （判据 `order_columns_absent_keeps_behavior_identical`）。

/// 一笔**显式成交**：成交价 + 费率类（限价单/条件单/挂单成交时由订单模型给出）。
///
/// `class` 决定账本口径：`Taker` ⇒ 吃滑点 + taker 费率（= 市价单口径）；
/// `Maker` ⇒ **就是 `px`**（挂单不吃滑点）+ maker 费率。
#[derive(Clone, Copy, Debug)]
struct FillPx {
    px: f64,
    class: FillClass,
}

/// 把决策的订单列解析成 [`OrderSpec`]（**一次性预检**，下标与 `decisions` 对齐）。
///
/// 结构错误（`limit` 缺 `limit_px`、市价单带 `limit_px`、`GTD`/`TRAILING_STOP_MARKET` 等
/// 未建模取值）在这里就 `bad_args` **整跑停**，不留给逐 bar 的 `rejects`：
/// 那种错误是"决策文件写错了"，不是"这条策略这条决策被拒"——混进 rejects 会被淹掉。
fn parse_order_specs(decisions: &[Decision]) -> Result<Vec<Option<OrderSpec>>, String> {
    let mut out: Vec<Option<OrderSpec>> = Vec::with_capacity(decisions.len());
    for d in decisions {
        let has_any = d.order_type.is_some()
            || d.limit_px.is_some()
            || d.trigger_px.is_some()
            || d.tif.is_some();
        if !has_any {
            out.push(None); // 缺列/NULL ⇒ 市价单（旧行为逐位不变）
            continue;
        }
        let ty = match d.order_type.as_deref() {
            // 只给了 `limit_px` 却没给 `order_type`：猜"限价"会让 `trigger_px` 也一起被猜，
            // 猜错就是"看着是条件单、实际按限价成交" ⇒ 一律拒，要求写全
            None => {
                return Err(format!(
                    "bad_args: 决策 {} @ {} 带了订单价格列但没给 `order_type` —— \
                     拒绝猜类型（限价？止损？止盈？猜错会静默改变成交价）；\
                     要么补 `order_type`，要么把这几列留空走市价单",
                    d.ts_code, d.time
                ));
            }
            Some(s) if s.trim().is_empty() => {
                return Err(format!(
                    "bad_args: 决策 {} @ {} 的 `order_type` 是空串 —— 留空请用 NULL",
                    d.ts_code, d.time
                ));
            }
            Some(s) => OrderType::parse(s.trim()).map_err(|e| {
                format!(
                    "bad_args: 决策 {} @ {} 的 order_type 非法: {e}",
                    d.ts_code, d.time
                )
            })?,
        };
        let tif = match d.tif.as_deref() {
            None => TimeInForce::Gtc, // 币安缺省
            Some(s) if s.trim().is_empty() => TimeInForce::Gtc,
            Some(s) => TimeInForce::parse(s.trim()).map_err(|e| {
                format!("bad_args: 决策 {} @ {} 的 tif 非法: {e}", d.ts_code, d.time)
            })?,
        };
        let spec = OrderSpec::new(ty, d.limit_px, d.trigger_px, tif)
            .map_err(|e| format!("bad_args: 决策 {} @ {}: {e}", d.ts_code, d.time))?;
        out.push(Some(spec));
    }
    Ok(out)
}

/// 一张**挂着的**订单（激活根没成交，留在簿上等后续 bar）。
struct RestingOrder {
    /// 决策下标（原样保留定仓/止损列 —— 挂单成交时用的是**同一条决策**）
    di: usize,
    spec: OrderSpec,
    state: WorkingState,
    is_buy: bool,
    /// 入簿的那根 bar 时刻：同一根 bar 不再复查（激活根已判过，重复判会重复成交）
    armed_t: String,
}

/// **挂单簿**（契约 v10）：按标的存续的未成交订单 + 本 run 的订单统计。
///
/// 只装"没成交"的单：成交的当场落账本、撤单的当场计数 —— 簿里剩下的都是**待续**的。
struct RestingBook {
    by_code: BTreeMap<String, Vec<RestingOrder>>,
    /// 挂出去过（激活根没成交）的单数
    placed_n: u64,
    /// 挂单后续成交的单数
    filled_n: u64,
    /// 撤单数（含 GTX 会成交 / IOC·FOK 未立即成交）
    cancelled_n: u64,
    /// 撤单原因明细（`CancelReason::as_str` → 次数）
    cancel_by_reason: BTreeMap<String, u64>,
    /// 跑完仍在簿上（未成交、未撤）—— 明细进产物，便于对账"为什么这笔没做"
    leftover: Vec<Value>,
}

impl RestingBook {
    fn new() -> Self {
        RestingBook {
            by_code: BTreeMap::new(),
            placed_n: 0,
            filled_n: 0,
            cancelled_n: 0,
            cancel_by_reason: BTreeMap::new(),
            leftover: Vec::new(),
        }
    }

    fn has(&self, code: &str) -> bool {
        self.by_code.get(code).is_some_and(|v| !v.is_empty())
    }

    fn place(&mut self, code: &str, ro: RestingOrder) {
        self.placed_n += 1;
        self.by_code.entry(code.to_string()).or_default().push(ro);
    }

    /// 取出该标的的全部挂单（按入簿顺序），处理完仍存续的要 `put_back` 回去。
    fn take(&mut self, code: &str) -> Vec<RestingOrder> {
        self.by_code.remove(code).unwrap_or_default()
    }

    fn put_back(&mut self, code: &str, ro: RestingOrder) {
        self.by_code.entry(code.to_string()).or_default().push(ro);
    }

    fn note_cancel(&mut self, reason: &str) {
        self.cancelled_n += 1;
        *self.cancel_by_reason.entry(reason.to_string()).or_insert(0) += 1;
    }

    /// 收尾：把还在簿上的单转成产物明细（**不静默吞**：策略要能回答"为什么没成交"）。
    fn finish(&mut self, decisions: &[Decision]) {
        for (code, list) in &self.by_code {
            for ro in list {
                let d = &decisions[ro.di];
                self.leftover.push(serde_json::json!({
                    "symbol": code,
                    "decision_time": d.time,
                    "action": d.action,
                    "order_type": ro.spec.ty.as_str(),
                    "limit_px": ro.spec.limit_px,
                    "trigger_px": ro.spec.trigger_px,
                    "tif": ro.spec.tif.as_str(),
                    "state": ro.state.as_str(),
                    "armed_t": ro.armed_t,
                    "note": "跑到区间末仍未成交（挂单存续中；不是拒单）",
                }));
            }
        }
        self.by_code.clear();
    }

    /// 搬成产物结构的 [`OrderStats`]（`finish` 之后调用，`leftover` 已填好）。
    fn into_stats(self) -> OrderStats {
        OrderStats {
            placed_n: self.placed_n,
            filled_n: self.filled_n,
            cancelled_n: self.cancelled_n,
            cancel_by_reason: self.cancel_by_reason,
            leftover: self.leftover,
        }
    }
}

/// **订单模型回执**（契约 v10）：产物里回答「限价/条件单到底发生了什么事」。
///
/// 决策里没有任何订单列（全空 / 缺列）⇒ 每个计数都是 0、明细为空 ——
/// JSON 里这几个键**照常出现**（结构稳定），但数值为 0，不影响任何历史读数。
#[derive(Debug, Default, Clone)]
pub struct OrderStats {
    /// 挂出去过（激活根没成交）的单数
    pub placed_n: u64,
    /// 挂单**后续成交**的单数（激活根当场成交的不计，那些直接进 `trades`）
    pub filled_n: u64,
    /// 撤单数（GTX 会立即成交 ⇒ 撤；IOC/FOK 未立即成交 ⇒ 撤）
    pub cancelled_n: u64,
    /// 撤单原因明细（`would_cross_post_only` / `not_immediately_filled`）
    pub cancel_by_reason: BTreeMap<String, u64>,
    /// 跑完仍在簿上的单（区间末未成交）—— 明细，不是错误
    pub leftover: Vec<Value>,
}

/// 一字不差的时间序比较（ISO 串；`2026-10-02 08:00:00` 与 `2026-10-02` 混排时
/// 短串排在长串之前 —— 与 A 股 `engine.rs` 的排序口径一致）
fn key_of(b: &Bar) -> &str {
    &b.time
}
fn date_of(b: &Bar) -> &str {
    &b.date
}

/// 加密回测主流程。
pub fn run(store: &Store, cfg: &CryptoCfg) -> Result<CryptoSummary, String> {
    // 🔴 **decisions 列白名单**（DEF-20261026-20）：契约外的列 ⇒ `bad_args` 点名。
    //    加密域的同一场事故：策略写 `0.15 AS stop_loss` 以为设了硬止损，实际引擎零引用。
    crate::input::check_decision_contract_columns(store.decision_all_columns())?;
    // 🔴 **决策能力列消费矩阵**（DEF-20261026-08）：加密消费 `weight`/`leverage`/`close_frac`
    //    全部能力列 ⇒ 本域恒通过。这一句的意义是**让矩阵成为契约**（哪天加密少读一列，
    //    这里会自动开始拒单），而不是"加密不用查"。
    crate::input::check_decision_columns(
        crate::input::DecisionDomain::Crypto,
        &store.decision_columns(),
    )?;
    let decisions = store.decisions()?;
    if decisions.is_empty() {
        return Err("rejected: 决策序列里没有 buy/sell 事件".into());
    }
    // **定仓列冲突计数**（2026-11-02 交易口径统一 P2）：一条决策同时给了 qty/weight/frac
    // 中两列以上时，优先级（qty > weight > frac）会决定仓位 —— 那是隐式约定，必须**出声**。
    // 这里只计数 + 播报（不改取值）；单列决策（绝大多数）行为与改动前逐字节相同。
    let sizing_conflicts_n = decisions
        .iter()
        .filter(|d| {
            usize::from(d.qty.is_some())
                + usize::from(d.weight.is_some())
                + usize::from(d.frac.is_some())
                >= 2
        })
        .count();
    if sizing_conflicts_n > 0 {
        eprintln!(
            "WARN: {sizing_conflicts_n} 条决策同时给了多列定仓（qty/weight/frac）—— \
             按统一优先级 qty > weight > frac 取值；要避免歧义请只留一列"
        );
    }
    let bars_mem = store.load_bars_default(&[])?;

    // 状态三件套的**规模守卫**：加密逐 bar 输出在细粒度/长区间下会爆量
    // （1m × 20 标的 × 2 年 ≈ 2600 万行）。超限**显式报错**，不静默截断
    // —— 截断的状态表会让 manage 静默错判，比报错危险得多。
    // 🔴 DEF-20261108-01：闸值**只经 `state_crypto::check_emit_scale`**（内部读
    //    `ADATA_STATE_MAX_ROWS`，缺省仍是 `MAX_STATE_ROWS` 逐位不变）。别在这里直接传
    //    常量 —— 那会把覆盖点绕成摆设（单测 `gate_call_site_uses_override_not_const` 盯着它）。
    if cfg.emit_state.is_some() {
        let n_sym = bars_mem.iter().filter(|(_, v)| !v.is_empty()).count();
        let n_bar = bars_mem.values().map(|v| v.len()).max().unwrap_or(0);
        crate::state_crypto::check_emit_scale(n_bar, n_sym)?;
    }

    // ---------- 建立全局时间轴（所有决策涉及标的的 bar 合并） ----------
    // 加密的资金费与强平是**逐 bar** 的事，不能只看成交点附近 —— 必须走完整时间轴。
    let mut codes: Vec<&String> = bars_mem
        .iter()
        .filter(|(_, v)| !v.is_empty())
        .map(|(k, _)| k)
        .collect();
    codes.sort();
    let mut timeline: Vec<(String, String, usize, usize)> = Vec::new(); // (time, code, bar_idx, code_idx)
    for (ci, code) in codes.iter().enumerate() {
        for (bi, b) in bars_mem[*code].iter().enumerate() {
            timeline.push((key_of(b).to_string(), (*code).clone(), bi, ci));
        }
    }
    timeline.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
    if timeline.is_empty() {
        return Err("rejected: bars 为空（决策涉及标的没有任何行情）".into());
    }

    // ---------- A 计划：决策 → 成交 bar（首个「严格晚于决策时刻」的 bar） ----------
    // 加密 7×24 无停牌/涨跌停 → 不存在约束判定，也没有"顺延"概念：找到即成交；
    // 找不到（决策晚于区间末）→ 拒单，显式说明。
    let mut plans: Vec<Plan> = Vec::new();
    for (di, d) in decisions.iter().enumerate() {
        let Some(bars) = bars_mem.get(&d.ts_code) else {
            plans.push(Plan {
                di,
                fill: None,
                giveup: Some("bars 里没有该标的".into()),
            });
            continue;
        };
        // 成交 bar = **该标的 bars 内**的下标（后面用 `bars_mem[code][idx]` 直接取；
        // 不走 timeline 反查，省一层可能对不上的映射）
        let hit = match cfg.fill_mode {
            // 决策 T → 下一根（严格晚于决策时刻；与 A 股 NextOpen 口径一致）
            FillMode::NextOpen | FillMode::NextClose => {
                bars.iter().position(|b| key_of(b) > d.time.as_str())
            }
            // 决策 T → 当根（决策时刻 ≤ bar 时刻的第一根）
            FillMode::Close => bars.iter().position(|b| key_of(b) >= d.time.as_str()),
        };
        match hit {
            Some(bi) => plans.push(Plan {
                di,
                fill: Some(bi),
                giveup: None,
            }),
            None => plans.push(Plan {
                di,
                fill: None,
                giveup: Some("决策后无可用 bar（区间末端）".into()),
            }),
        }
    }

    // 成交 bar 的具体引用（用标的内下标直接取，避免 timeline 反查）
    let fill_bar = |pi: usize| -> Option<&Bar> {
        let p = &plans[pi];
        let code = &decisions[p.di].ts_code;
        bars_mem.get(code).and_then(|v| v.get(p.fill?))
    };
    // 成交时刻（排序键）
    let fill_key = |pi: usize| -> String {
        fill_bar(pi)
            .map(|b| key_of(b).to_string())
            .unwrap_or_else(|| "\u{ffff}".to_string())
    };

    // ---------- B 排序：成交时刻升序 → 同刻 sell 先于 buy → 决策时刻 → prio → 标的 ----------
    let side_rank = |pi: usize| -> u8 {
        if decisions[plans[pi].di].action == "sell" {
            0
        } else {
            1
        }
    };
    let mut order: Vec<usize> = (0..plans.len()).collect();
    order.sort_by(|&x, &y| {
        fill_key(x)
            .cmp(&fill_key(y))
            .then_with(|| side_rank(x).cmp(&side_rank(y)))
            .then_with(|| {
                decisions[plans[x].di]
                    .time
                    .cmp(&decisions[plans[y].di].time)
            })
            .then_with(|| {
                decisions[plans[x].di]
                    .prio
                    .unwrap_or(f64::INFINITY)
                    .total_cmp(&decisions[plans[y].di].prio.unwrap_or(f64::INFINITY))
            })
            .then_with(|| {
                decisions[plans[x].di]
                    .ts_code
                    .cmp(&decisions[plans[y].di].ts_code)
            })
    });
    // 成交时刻 → 该刻要执行的计划序号（保持 B 序）
    let mut due: HashMap<String, Vec<usize>> = HashMap::new();
    for pi in order {
        if plans[pi].fill.is_some() {
            due.entry(fill_key(pi)).or_default().push(pi);
        }
    }

    // ---------- C 执行：单趟走时间轴 ----------
    let mut pf = PfCrypto::new(cfg.capital);
    pf.taker_rate = cfg.taker_rate;
    pf.maker_rate = cfg.maker_rate;
    pf.slippage = cfg.slippage;
    pf.leverage = cfg.leverage;
    // 实盘保真三件套（2026-10-04）：平仓成交方式 / 强平清算费率 / 是否没收残余保证金。
    // ⚠️ 缺省值与参考实现逐位一致 ⇒ 不传新旗标时本引擎行为**零变化**（回归门保证）。
    pf.exit_fill = cfg.exit_fill;
    pf.liquidation_fee_rate = cfg.liq_fee_rate;
    pf.liq_forfeit_margin = cfg.liq_forfeit_margin;

    let mut tiers_used = 0usize;
    let mut tiers_uncovered: Vec<String> = Vec::new();
    let mut liq_fee_covered: Vec<String> = Vec::new();
    let mut funding_intervals_h: BTreeMap<String, f64> = BTreeMap::new();
    // 逐 bar 循环里的**可变计数器**打成一只包（[`RunCounters`]）：`fill_first` 的预成交
    // 与 ③ 必须共用同一段执行代码（[`BarExec::run`]），参数表再逐个展开会失控。
    // 语义与逐字段拆分时**完全一致**（每个字段的注释见 [`RunCounters`]）。
    let mut ctr = RunCounters {
        // 观测项的阈值来自 cfg（不参与成交）
        fill_slip: FillSlipExposure {
            threshold: cfg.violent_bar_threshold,
            ..Default::default()
        },
        ..Default::default()
    };
    // 组合级敞口 / 保证金占用序列（2026-11-02 口径统一）：**逐时刻**采样，
    // 口径见 [`BookSeries`]。放在 `ctr` 之外是因为它要在每根 bar 之后无条件取样
    // （`ctr` 里的观测都是"事件驱动"的，敞口是"状态驱动"的）。
    let mut book = BookSeries::default();
    // 上一个时刻的完整账本快照（等时刻切换时才落，见循环内注释）。
    // 元组 = (时刻, 日期, 现金, 权益, 敞口名义, 保证金, 浮盈, 持仓数)
    type LastBook = (String, String, f64, f64, f64, f64, f64, usize);
    let mut last_book: Option<LastBook> = None;
    // **旧口径必须出声**（老板 2026-10-24：错误口径可以留着复现旧 run，但不许静默）
    if cfg.liq_order.is_deprecated() {
        eprintln!(
            "WARN: --liq-order {} 是**已废弃的历史口径**（强平抢在当根开盘撮合之前，\
             实测单笔差 23~26pp）。它只为复现 2026-10-24 之前的 run 保留，\
             **不得用于新结论**；产物 crypto.liq_order.deprecated=true 会记下这件事。",
            cfg.liq_order.as_str()
        );
    }

    let mut trades: Vec<CryptoTrade> = Vec::new();
    let mut rejects: Vec<CryptoReject> = Vec::new();
    // ===== 腿账本（契约 v8 / DEF-20261108-03）=====
    //
    // `legs_enabled` = **决策里真的出现过 `leg`**（不是"decisions 有这一列"）：
    // 加一列全 NULL 的 `leg` 不该改变任何产物（否则历史 run 的 state sha256 就对不上）。
    // 不启用时腿账本恒空、`trade_from_value` 恒 `leg=None` ⇒ 成交/state 逐字节不变。
    let legs_enabled = decisions.iter().any(|d| d.leg.is_some());
    let mut legs = LegBook::new(legs_enabled);
    // 🔴 **价位账本**（B5，2026-11-10）：`--bar-path off` 时恒空 ⇒ 整段腿内判定被跳过。
    let mut levels = LevelBook::default();
    // ===== 契约 v10（2026-11-25）：限价单 / 条件单 =====
    //
    // `specs` 与 `decisions` **同下标**：`None` = 没给订单列 ⇒ 市价单（旧行为逐位不变）。
    // 结构性错误（限价缺 `limit_px`、GTD/TRAILING_STOP_MARKET 等未建模取值）在这里就
    // `bad_args` 整跑停 —— 那是决策文件写错，不是"某条策略被拒单"，混进 rejects 会被淹掉。
    let specs = parse_order_specs(&decisions)?;
    // 挂单簿：激活根没成交的限价/条件单存续到这里，后续每根 bar 复查（新 ③e）
    let mut resting = RestingBook::new();
    // 🔴 **fail-closed**（B5）：决策带 stop_px/tp_px 但 --bar-path off ⇒ 拒跑。
    // 为什么拒而不是忽略：忽略 = 读进来却不影响任何成交价 = DEF-20261026-20 要防的**装饰列**
    // （策略以为挂了止损、读数里根本没有）。宁可 bad_args 点名，也不许静默。
    if !cfg.bar_path.is_on()
        && let Some(d) = decisions
            .iter()
            .find(|d| d.stop_px.is_some() || d.tp_px.is_some())
    {
        let which = if d.stop_px.is_some() {
            "stop_px"
        } else {
            "tp_px"
        };
        return Err(format!(
            "bad_args: 决策文件带 {which} 列（例如 {} {}），但 --bar-path 是 off ——              价格触发型出场只在 bar 内 4 腿判定下才有意义。             要么给 --bar-path h_first（或 l_first），要么删掉该列：             **本引擎不许「读进来却不生效」的装饰列**（DEF-20261026-20）。",
            d.ts_code, d.time
        ));
    }
    let mut equity: Vec<(String, f64, f64)> = Vec::new();
    // 状态三件套的收集缓冲 —— **仅在 `emit_state` 时填充**（常态零开销）。
    // 加密 1m × 多标的 × 长区间会爆量，故先过 `check_scale` 再收集（见 `state_crypto`）。
    let mut pos_snaps: Vec<crate::state_crypto::PosSnap> = Vec::new();
    let mut day_snaps: Vec<crate::state_crypto::DaySnap> = Vec::new();
    // P3（DEF-20261204-05）：bar 级权益序列。仅在 `emit_state` 时收集；与 `pos_snaps`
    // 同源（每个时刻最后一根 bar 处理完的账本），供 `perf.sharpe_bar` 与下游复算。
    let mut bar_snaps: Vec<crate::state_crypto::BarSnap> = Vec::new();
    let mut state_info: Option<crate::state_crypto::CryptoStateInfo> = None;
    // 「上一根 bar 处理完」的现金与权益 —— 日切时回填**那一天**的值（见 ④ 的说明）。
    // 初值 0 只用于 `cur_date` 为空的首根（那时不会 push）。
    let mut prev_cash = 0.0_f64;
    let mut prev_eq = 0.0_f64;
    // 与 prev_cash/prev_eq 并列：日级快照的 `margin_used`/`unrealized` 也要**回填**
    // （不能当场现算 —— 那时新一天的首根 bar 已跑完，见日切处的注释）
    let mut prev_margin = 0.0_f64;
    let mut prev_unrealized = 0.0_f64;
    // 持仓快照的时刻游标：`(time, date)`，只在**时刻推进**时落一次行
    let mut snap_t = String::new();
    let mut snap_date = String::new();
    let mut marks: BTreeMap<String, f64> = BTreeMap::new();
    // 🔴 W81 F1（2026-12-29 老板拍板 / W80 审计 D1）：**每个时刻结束时**的权益，
    //    key = 该时刻的 `time` 字符串（= 下一批决策的「决策时刻」）。
    //    为什么需要：`fill_mode=next_open` 时，决策在 T 出、在 T+1 的**开盘**成交；
    //    旧口径的定仓权益 = 成交 bar **收盘**的 `marks`（领先成交价 1 根 bar）。
    //    这里在「时刻推进」时（首根新时刻 bar 更新 `marks` **之前**）给上一时刻补一条：
    //    此刻 `marks` 仍全是上一时刻的收盘价 ⇒ `pf.equity(&marks)` 就是「上一时刻末」的权益。
    //    只在 `NextOpen` 下被消费（`Close`/`NextClose` 的成交价与当刻权益同刻，无此偏）。
    let mut eq_by_time: HashMap<String, f64> = HashMap::new();
    // 最近一个时刻结束时的权益 —— 决策时间**不在** `eq_by_time` 里时的兜底
    // （如 `manage` 用纯日期字符串出的决策：`d.time` = `YYYY-MM-DD`，不是任何 bar 时刻）。
    let mut prev_time_eq: Option<f64> = None;
    let mut funding_done: std::collections::HashSet<(String, String, u32)> =
        std::collections::HashSet::new();
    // 资金费推进用的**全局时钟**（上一根 bar 的时刻）—— 资金费按"时间流逝"结，
    // 不按"谁的 bar 走到这里"结（见 `apply_funding` 的说明）
    let mut last_t = String::new();
    let mut cur_date = String::new();
    // 被强平的标的**当根 bar 不得重开**（与参考实现 `_blocked_symbols` 同语义）
    let mut blocked: std::collections::HashSet<String> = std::collections::HashSet::new();
    // bar 跨度（小时）—— 固定费率资金费按它折算结算次数（1d → 3 次/天，见函数注释）
    let bar_span_h = infer_bar_span_hours(&bars_mem);
    // 真实资金费的**每标的结算游标**（`symbol → series 内已处理到的下标`）——
    // 见 `apply_funding` 里真实费率分支的说明（原先每 bar 全表扫，47 秒级开销）
    let mut funding_cursor: std::collections::HashMap<String, usize> =
        std::collections::HashMap::new();
    // B4c：固定费率路径用了哪些周期（产物 `crypto.funding_period` 的来源）
    let mut funding_period_obs = FundingPeriodObs::default();

    // ---------- 真实资金费表：加载 + **覆盖性 fail-closed 检查** ----------
    let funding: Option<FundingTable> = match &cfg.funding {
        None => None,
        Some(path) => {
            let table = load_funding(path)?;
            // 决策涉及但表里**完全没有**的标的 → 直接拒，不静默按 0 计费。
            // 静默 0 费率的后果：回测照样跑完、指标自洽，但成本项整块缺失 ——
            // 这正是本项目最忌讳的"看着对、其实错"。
            let missing: Vec<String> = decisions
                .iter()
                .map(|d| d.ts_code.clone())
                .filter(|c| !table.contains_key(c))
                .collect::<std::collections::BTreeSet<_>>()
                .into_iter()
                .collect();
            if !missing.is_empty() {
                return Err(format!(
                    "rejected: --funding 表里没有这些标的：{missing:?}\
                     —— 不静默按 0 费率计（那会让成本整块缺失却看不出来）。\
                     请补数据，或去掉 --funding 改用固定 --funding-rate"
                ));
            }
            // 🔴 **区间覆盖检查**（2026-10-02 交付评估 B2）：
            // "表里有这个标的" ≠ "表覆盖了回测区间" —— 游标在表用尽后**静默结束**
            // （见 `apply_funding` 真实费率分支），于是表外区间**一次都不收**。
            // 实测：BTC 1d 2019-09-08~2026-10-02（持有 2579 天）+ 表（20 只 / 2024-10-02 起）
            // → rc=0 / rejects=0 / 无任何警告，**71.7% 的区间资金费为 0**，
            // 年化被稀释 3.53×，而 `crypto.funding_mode` 仍报 `real`。
            //
            // 判据（头尾各容忍 24h）：
            //   ① 表首条 − 首根 bar > 24h → 拒跑（71.7% 那类，量级 ≈26% 名义额）
            //   ② bar 末根 − 表末条 > 24h → 拒跑（任何合约一天至少结 3 次；
            //      缺 >1 天说明表确实不覆盖尾部，不是"今天最后几次结算还没发生"）
            // ⚠️ **为什么不是"严格首条 ≤ 首根 bar"**：资金费每 4/8h 才结一次，
            // "首根 bar → 表首条"之间天然有间隔（实测既有用例里 1~8h），
            // 严格判会把正常 fixture 与"跑到当下"的回测全部误拒。
            // 24h 宽限足以区分"自然的结算间隔"与"整段区间无费"。
            let mut uncovered: Vec<String> = Vec::new();
            let mut tail_gap_h: f64 = 0.0;
            for code in decisions
                .iter()
                .map(|d| d.ts_code.clone())
                .collect::<std::collections::BTreeSet<_>>()
            {
                let (Some(series), Some(bars)) = (table.get(&code), bars_mem.get(&code)) else {
                    continue; // 缺标的已在上一步拒掉；bars 缺失走拒单路径
                };
                let (Some(first_bar), Some(last_bar)) = (bars.first(), bars.last()) else {
                    continue;
                };
                let (Some((t_first, _, _)), Some((t_last, _, _))) = (series.first(), series.last())
                else {
                    continue;
                };
                let (Some(b0), Some(b1), Some(f0), Some(f1)) = (
                    ts_seconds_loose(&first_bar.time),
                    ts_seconds_loose(&last_bar.time),
                    ts_seconds_loose(t_first),
                    ts_seconds_loose(t_last),
                ) else {
                    continue; // 时刻解析不了就不猜（宁可放过也不假拒）
                };
                let head_h = (f0 - b0) as f64 / 3600.0;
                let tail_h = (b1 - f1) as f64 / 3600.0;
                if head_h > 24.0 || tail_h > 24.0 {
                    uncovered.push(format!(
                        "{code}：bars {} ~ {} vs 表 {} ~ {}（头缺 {:.1}h / 尾缺 {:.1}h）",
                        first_bar.time,
                        last_bar.time,
                        t_first,
                        t_last,
                        head_h.max(0.0),
                        tail_h.max(0.0)
                    ));
                } else if tail_h > 0.0 {
                    tail_gap_h = tail_gap_h.max(tail_h);
                }
            }
            if !uncovered.is_empty() {
                return Err(format!(
                    "rejected: --funding 表**未覆盖回测区间**（{} 个标的）：\n  {}\n\
                     —— 表外区间会**静默按 0 费率**计（成本整块缺失、年化被稀释，\
                     而 funding_mode 仍报 real）。三条出路：\
                     ① 把 --start/--end 收进表覆盖区间；\
                     ② 显式改用 --no-funding 或 --funding-rate（承认是假设口径）；\
                     ③ 补资金费数据（`加密日更.py --full`；当前表只落了 20 只主流）。",
                    uncovered.len(),
                    uncovered.join("\n  ")
                ));
            }
            if tail_gap_h > 0.0 {
                eprintln!(
                    "  ⚠ --funding 尾部缺 {tail_gap_h:.1}h（最后几次结算未发生，按表内实际结算计）"
                );
            }
            Some(table)
        }
    };

    // ---------- 逐符号档位表注入（2026-10-15 缺陷单 D-MMR / D-LIQFEE） ----------
    // 给了 `--maint-tiers` 就按符号装档位（累进式，见 `crypto::maintenance_margin_progressive`）；
    // 没给 ⇒ 一个字段都不动，行为与引入前**逐位一致**。
    //
    // 「本次涉及」= decisions 的标的 ∪ bars 里有行情的标的 —— 与资金费表的覆盖性检查同口径。
    let involved_syms: Vec<String> = decisions
        .iter()
        .map(|d| d.ts_code.clone())
        .chain(
            bars_mem
                .iter()
                .filter(|(_, v)| !v.is_empty())
                .map(|(k, _)| k.clone()),
        )
        .collect::<std::collections::BTreeSet<_>>()
        .into_iter()
        .collect();
    let mut liq_fee_effective: BTreeMap<String, f64> = BTreeMap::new();
    let mut liq_fee_fallback_rate: Option<f64> = None;
    let mut liq_fee_uncovered: Vec<String> = Vec::new();
    if let Some(path) = &cfg.maint_tiers {
        let t = load_maint_tiers(path)?;
        for w in &t.warns {
            eprintln!("WARN: --maint-tiers {w}");
        }
        // 强平清算费（D-LIQFEE）：**逐符号注入**（交易所费率是逐标的的，12 币实测 1.25%~1.50%）。
        // 回落链：显式 `--liq-fee-rate` > 逐符号实测值 > 兜底（`--liq-fee-fallback`）> 0（未建模）。
        // 🔴 修前实测的漏洞（2026-10-15 目标轮自查）：这些值当时只被用来"取最大写全局"，
        //    而全局缺省是 0 ⇒ **有实测值却一分不收**。现在逐符号写进 `pf.liq_fee_by_symbol`。
        for code in &involved_syms {
            if let Some(r) = t.liq_fee_by_symbol.get(code).copied() {
                pf.liq_fee_by_symbol.insert(code.clone(), r);
                liq_fee_covered.push(code.clone());
            }
        }
        if !cfg.liq_fee_explicit {
            let worst = t
                .liq_fee_by_symbol
                .values()
                .copied()
                .fold(None::<f64>, |acc, v| Some(acc.map_or(v, |a: f64| a.max(v))));
            match cfg.liq_fee_fallback {
                // 缺省（off）= 与引入前**逐位一致**：只有"一个符号都没实测值"时才拿最大值兜底
                rules::LiqFeeFallback::Off => {
                    if liq_fee_covered.is_empty()
                        && let Some(w) = worst
                    {
                        pf.liquidation_fee_rate = w;
                    }
                }
                // 显式兜底（P0-1）：**未覆盖符号**按它计费（逐符号实测值仍然优先）
                other => match other.rate(worst) {
                    Some(r) => {
                        pf.liquidation_fee_rate = r;
                        liq_fee_fallback_rate = Some(r);
                    }
                    None => {
                        // exchange_worst 但表里没有任何实测值 ⇒ **无从兜底**。
                        // 不悄悄按 0：把这件事如实记在产物里（`liq_fee_fallback_rate=null`
                        // + `liq_fee_uncovered` 点名），并在 stderr 出声。
                        eprintln!(
                            "WARN: --liq-fee-fallback exchange_worst 但输入表里没有任何实测强平费率 \
                             ⇒ 未覆盖符号仍按 0 计（产物 liq_fee_fallback_rate=null）"
                        );
                    }
                },
            }
        }
        for code in &involved_syms {
            match t.tiers.get(code) {
                Some(rows) => {
                    pf.tiers_by_symbol.insert(code.clone(), rows.clone());
                    tiers_used += 1;
                }
                None => tiers_uncovered.push(code.clone()),
            }
        }
    }
    // 本轮每个涉及标的的**生效费率**（逐符号实测 > 显式全局 > 兜底 > 0）。
    // 这才是消费侧该引的数：`costs.liq_fee_rate` 只是"全局缺省"，不是真收费率。
    for code in &involved_syms {
        let r = pf.liq_fee_rate_for(code);
        if r <= 0.0 {
            liq_fee_uncovered.push(code.clone());
        }
        liq_fee_effective.insert(code.clone(), r);
    }
    // 口径：`liq_fee_unmodeled_n` = "**档位表没给出实测费率**的涉及标的数"（既有语义，不因兜底变绿）；
    // 兜底后真正按 0 收的符号由 `liq_fee_uncovered` 点名（那是另一件事）。
    let liq_fee_unmodeled_n: usize = involved_syms
        .iter()
        .filter(|c| !liq_fee_covered.contains(c))
        .count();
    if cfg.liq_fee_explicit {
        // 显式给了全局费率 ⇒ 每个符号都按它计（除非逐符号实测值，逐符号已在上面注入而且
        // `liquidate` 里逐符号优先）—— 与引入前语义一致，这里只把"生效费率"算准。
        for code in involved_syms.iter() {
            let r = pf.liq_fee_rate_for(code);
            liq_fee_effective.insert(code.clone(), r);
        }
        liq_fee_uncovered.retain(|c| pf.liq_fee_rate_for(c) <= 0.0);
    }

    // ---------- 逐标的杠杆档位（P0-2）与下单过滤器（P1-2）----------
    // 两个表都**显式给才生效**（缺省 None ⇒ 一个字段都不动，既有 run 逐位不变）：
    // 杠杆档位若自动启用，会改变既有 run 的拒单/成交集合 —— 那是未批准的改口径。
    // **第三道校验**（保证金 ≥ 维持保证金，DEF-20261109-03）需要的两样东西：
    //  · 逐符号维持保证金档位（上面已按 `--maint-tiers` 装进 `pf.tiers_by_symbol`；
    //    表为空 ⇒ 校验自然跳过，与"未覆盖 ≠ 拒单"的既有口径一致）；
    //  · 对照开关（`--no-margin-check`；缺省 false = 校验开启）。
    let mut rules = RulesCtx {
        maint_tiers: pf.tiers_by_symbol.clone(),
        no_margin_check: cfg.no_margin_check,
        ..Default::default()
    };
    if let Some(path) = &cfg.leverage_brackets {
        let b = load_leverage_brackets(path)?;
        for w in &b.warns {
            eprintln!("WARN: --leverage-brackets {w}");
        }
        for code in &involved_syms {
            if !b.by_symbol.contains_key(code) {
                rules.lever_uncovered.push(code.clone());
            }
        }
        rules.brackets = Some(b);
    }
    if let Some(path) = &cfg.symbol_filters {
        let f = load_symbol_filters(path)?;
        for w in &f.warns {
            eprintln!("WARN: --symbol-filters {w}");
        }
        for code in &involved_syms {
            if !f.by_symbol.contains_key(code) {
                rules.filter_uncovered.push(code.clone());
            }
        }
        rules.filters = Some(f);
    }

    // ---------- 真实资金费表的**结算间隔**统计（D-FUNDIDX 回显，**只报不改口径**） ----------
    // 引擎早就按表里的**实际结算时刻**逐笔结（`apply_funding` 真实费率分支）；
    // 缺的是"产物里看不出这次跑的是 4h 还是 8h 符号"⇒ 消费侧无法判断
    // "固定 8h 假设对本轮准不准"。这里把每符号的间隔中位数算出来放进产物。
    if let Some(table) = &funding {
        for code in &involved_syms {
            if let Some(series) = table.get(code)
                && let Some(h) = median_funding_interval_hours(series)
            {
                funding_intervals_h.insert(code.clone(), h);
            }
        }
    }

    // ---------- 固定费率路径**不改口径**（D-FUNDIDX 的边界，写在这里免得后人踩） ----------
    // 曾考虑："固定路径按 `cfg.funding_rate`（per-8h 口径）收费，对 4h 符号应折半"。
    // **实测判定：不改。** 理由（2026-10-15，实测见同目录测试
    // `funding_product_evidence_uses_real_settlement_times`）：
    //   · **真实费率路径本来就按表内实际时刻逐笔结**（`apply_funding` 第一分支），
    //     4h/1h/8h 全部天然正确 —— 这是 D-FUNDIDX 真正的落点；
    //   · 固定费率路径是**人为假定口径**（"若全年维持该 per-8h 费率"），它按槽位结、
    //     与符号真实周期无关。给它乘一个"间隔系数"会把**假定**与**实测**混在一起，
    //     等于拿实测数据去悄悄改对照实验的语义 —— 那是更坏的一类不透明。
    //   · 于是 D-FUNDIDX 的修复 = **把间隔事实放进产物**（`funding_intervals_h` /
    //     `funding_interval_mode` / `funding_interval_warning`），让"用单一 8h 口径
    //     跨标的比年化"这个错误**在产物里可见**，而不是偷改数字。

    // 决策缺失的（bars 里没这标的）直接记拒单
    for p in &plans {
        if p.fill.is_none() {
            let d = &decisions[p.di];
            rejects.push(CryptoReject {
                decision_time: d.time.clone(),
                symbol: d.ts_code.clone(),
                side: d.action.clone(),
                reason: p.giveup.clone().unwrap_or_else(|| "无成交".into()),
            });
        }
    }

    for (ti, (t, code, bi, _ci)) in timeline.iter().enumerate() {
        let Some(bars) = bars_mem.get(code) else {
            continue;
        };
        let Some(bar) = bars.get(*bi) else { continue };
        let date = date_of(bar);

        // 🔴 W81 F1：**时刻推进**（本根 bar 属于新时刻）时，给「上一时刻」记下它的**收盘权益**。
        //    位置必须在下面 `marks.insert(code, price_close)` **之前**：那时 `marks` 还全是
        //    上一时刻的收盘价（本轮循环不会再动它）⇒ 记到的就是「上一时刻末」的权益。
        //    这笔权益是**下一批（本时刻的 due）决策的决策时刻权益**：`next_open` 的定仓用它。
        if t.as_str() != last_t.as_str() && !last_t.is_empty() {
            let eq_end = pf.equity(&marks);
            eq_by_time.insert(last_t.clone(), eq_end);
            prev_time_eq = Some(eq_end);
        }

        // 状态收集：**每个时刻只落一次**持仓行（2026-10-02 全项目审查修的真 bug）。
        //
        // 🔴 原先放在循环**末尾**逐 bar 落 → 同一时刻 N 个标的各落一次
        //    ⇒ `positions.parquet` 膨胀 N 倍（实测 3 标的：77,892 行 /
        //    25,964 唯一 `(symbol,time)` = **3.0×**），且后落的行带着**别的标的更新过的
        //    `marks`** → 同一 `(symbol,time)` 的 `mark_price` 互相矛盾（实测 **16,244 组**
        //    不一致）；而 `managed_crypto.ctx.pos()` 取 `iloc[0]`，恰好拿到**上一根 bar 的
        //    收盘价**（稳定排序下陈旧行必在首位）⇒ 止损判据错，且随标的名排序漂移。
        //
        // 改法：时刻推进时才落（此刻上一时刻的**全部** bar 都已处理完、`marks` 全刷新），
        // 循环结束后再 flush 最后一个时刻。
        if cfg.emit_state.is_some() && t.as_str() != snap_t.as_str() {
            if !snap_t.is_empty() {
                pos_snaps.extend(crate::state_crypto::snap_from_positions(
                    &pf.positions,
                    &snap_t,
                    &snap_date,
                    &marks,
                ));
            }
            snap_t = t.clone();
            snap_date = date.to_string();
        }

        let price_close = bar.close;
        marks.insert(code.clone(), price_close);
        // 🔴 **强平封锁只在「时刻推进」时解除，不是每根 bar**（2026-10-02 全项目审查 CE-06 修）。
        //
        // 原先写 `blocked.clear()` 放在这里（每根 bar 都清）⇒ 同一时刻多个标的时，
        // 前一只的强平封锁会被后一只的 bar **清掉**。而 ③ 的决策批次已改为在
        // **该时刻最后一根 bar** 上执行（见下方），所以封锁必须活到那一刻。
        // 判据用时刻而不是 bar：语义是"这根 bar（这个时刻）内不得重开"。
        let time_advanced = t.as_str() != last_t.as_str();
        if time_advanced {
            blocked.clear();
        }
        // B5：fresh（本根刚挂牌价的标的）**每根 bar** 清 —— 它只描述"这一根 bar 的成交"
        levels.begin_bar();
        // 该时刻的**最后一根** bar 吗？（`timeline` 按 (time, code) 排序）
        let is_last_of_time = timeline
            .get(ti + 1)
            .is_none_or(|(t2, ..)| t2.as_str() != t.as_str());

        // ① 资金费 —— **时刻推进时对所有持仓结算**，不是只结算当前这根 bar 的标的。
        //
        // 🔴 这里修过一个真 bug（2026-10-02 接真实资金费时发现）：首版按"当前 bar 的标的"
        //    结算。多标的场景下，若 BTC 在 08:00 有 bar 而 ETH 没有（1m 数据本就常有缺口），
        //    **ETH 那次结算就整笔漏掉**。资金费是"持仓就要付"的，与"谁的 bar 走到这里"无关。
        //
        // 语义边界（与真实交易所一致，靠**次序**保证，不需要 `Pos.entry_time`）：
        //    ① 在 ③ 撮合**之前**跑 → 在 t 时刻开的仓**不付** t 时刻那次结算，
        //       从下一次结算起付；在 t 时刻平的仓**要付** t 那次（它确实持过了结算瞬间）。
        if t.as_str() != last_t.as_str() {
            apply_funding(
                &mut pf,
                funding.as_ref(),
                cfg,
                &marks,
                &FundingClock {
                    last_t: &last_t,
                    t,
                    span_h: bar_span_h,
                },
                &mut FundingState {
                    done: &mut funding_done,
                    cursor: &mut funding_cursor,
                    period_obs: &mut funding_period_obs,
                },
            );
            last_t = t.clone();
        }

        // ②' **`--liq-order fill_first`**（缺陷单 DEF-20261024-02，2026-10-24）：
        //     本根**开盘**就该成交的「平/减仓」单必须先成交，再对**剩余**仓位判强平。
        //
        // 🔴 **必须在 ② 之前**（首版就写错了位置：放在 ② 后面 ⇒ 强平已经把仓位清掉，
        //    预成交看到"无持仓"直接跳过，用例 `close_uses_open_price_when_fill_first`
        //    当场判红）。这一段的语义就是"挪到强平之前"，位置本身就是修法。
        //
        // 🔴 为什么是"预成交一部分"而不是"把 ③ 整体提到 ② 之前"：
        //    ③ 只在**该时刻最后一根 bar** 上跑，因为 `blocked`（同刻强平后不得重开 = CE-06）
        //    必须活到那一刻；整体提前会让"刚被强平的标的能在同一根 bar 里重开"那个已修
        //    bug 复活。这里只提前**反手/平仓**决策 —— 它们让仓位**消失**，不产生"仓位新生"
        //    的封锁语义问题。
        //
        // ⚠️ 只提前**反向**决策：开/加仓仍留在 ③（③b 会在同一根 bar 里做成交后强平复查）。
        //    提前开仓等于让"尚未持有的仓位被本根极值判一次"，那是另一类改动，不在本单范围。
        //
        // ⚠️ `--no-liquidation` 时**不预成交**：② 根本不动作 ⇒ 次序对结果无影响，
        //    保持与 `liq_first` 逐位相同（少一条"开关组合产生新口径"的路径）。
        //
        // 判据：`close_uses_open_price_when_fill_first`（开盘 −9% / 最低 −48% 的 bar ⇒
        //      成交价 = 开盘价）；`fill_first_liquidates_only_the_remainder`（剩余仓位照常强平）。
        if cfg.liq_order == rules::LiqOrder::FillFirst
            && cfg.liquidation_enabled
            && pf.positions.contains_key(code)
        {
            let mut pre: Vec<usize> = Vec::new();
            if let Some(list) = due.remove(t) {
                let mut rest: Vec<usize> = Vec::with_capacity(list.len());
                for pi in list {
                    let d = &decisions[plans[pi].di];
                    // 「反向」判定与 `execute()` / ③ 的 `frac==0` 跳过判定**同源**：
                    // 持仓方向 ≠ 决策的目标方向 ⇒ execute 走「平旧」分支。
                    // 动态判定（此刻的账本）而不是按决策侧静态推断 —— 仓位可能已在更早的
                    // 时点被平掉，那时这条决策就不再是"平仓单"（该走 ③ 的目标方向语义）。
                    let reverse = d.ts_code == *code
                        && pf
                            .positions
                            .get(&d.ts_code)
                            .is_some_and(|p| (p.direction > 0) != (d.action == "buy"));
                    if reverse {
                        pre.push(pi);
                    } else {
                        rest.push(pi);
                    }
                }
                if !rest.is_empty() {
                    due.insert(t.clone(), rest);
                }
            }
            for pi in pre {
                BarExec {
                    decisions: &decisions,
                    plans: &plans,
                    bars_mem: &bars_mem,
                    cfg,
                    pf: &mut pf,
                    marks: &mut marks,
                    rules: &mut rules,
                    eq_by_time: &eq_by_time,
                    prev_eq: prev_time_eq,
                    trades: &mut trades,
                    rejects: &mut rejects,
                    blocked: &mut blocked,
                    ctr: &mut ctr,
                    legs: &mut legs,
                    levels: &mut levels,
                    specs: &specs,
                    resting: &mut resting,
                    legs_enabled,
                }
                // `recheck=false`：紧接着的 ② 就用同一根 bar 的 high/low 判一次，
                // 这里再复查等于把同一次强平判两次（`liq_count` 会翻倍）
                .run(pi, t, false)?;
            }
        }

        // ② 强平：判定价口径由 `--liq-trigger` 决定（缺省 = liqprice：成交价回到与判据
        //    自洽的理论爆仓价；触发集合与 extreme 完全相同）
        if cfg.liquidation_enabled
            && pf.positions.contains_key(code)
            && let Some(fill) = decide_liquidation(
                &pf,
                &LiqBarObs {
                    code,
                    high: bar.high,
                    low: bar.low,
                    close: price_close,
                    tick: tick_size_of(&rules, code),
                },
                cfg,
                &mut ctr.liq_trig,
            )?
        {
            // 部分强平（P1-1，`--liq-partial`）与整笔强平走**同一个入口**：
            // 由 `liq_now` 决定"减到安全区"还是"整笔了结"，并把笔数记进两个计数器。
            if let Some(tr) = liq_now(&mut pf, code, fill, t, cfg, &mut ctr.liq_stats)? {
                blocked.insert(code.clone());
                // ② 强平由**价格**触发，不对应任何决策 → decision_time 留空（语义正确）
                trades.push(liq_trade(
                    &pf,
                    &mut legs,
                    legs_enabled,
                    &tr,
                    &bar.date,
                    &bar.time,
                    "",
                )?);
                ctr.liq_count += 1;
            }
        }

        // ③ 撮合（这一根是该刻的成交 bar）
        //
        // 🔴 **两个坑都在这里，改动前先读完**：
        //
        // ⓪ **只在该时刻的最后一根 bar 上执行**（2026-10-02 全项目审查 CE-06 修）：
        //    `due` 按**时刻**索引，`remove(t)` 一次取走该时刻**全部标的**的决策；
        //    而 ② 强平只查了"当前这根 bar 的标的" ⇒ 若在**第一根** bar 上就撮合，
        //    非首根标的的强平检查会**晚于**它的成交，`blocked` 封锁对它们完全失效，
        //    且结果随**标的名排序**漂移（AAA 排前面的那只有保护，后面的没有）。
        //    改到最后一根后：该时刻所有标的的 ② 都跑完了，③ 才动手 —— 次序与
        //    "资金费 → 强平 → 撮合 → 成交后复查"的承诺一致。
        //
        // ① **必须 `remove` 而不是 `get`**：`due` 按**时刻**索引，而同一时刻可能有多根
        //    bar（多标的）。用 `get` 会让"每个同刻 bar 都把整批决策再执行一遍"
        //    —— 首版即如此，`max_positions` 用例当场判红（期望 1 笔开仓、实得 2 笔）。
        //
        // ② **成交 bar 必须按「决策自己的标的」取，不能用循环变量 `bar`**：
        //    循环变量是"时间轴上此刻的那根 bar"，属于**别的**标的。首版直接用它，
        //    结果 ETHUSDT 的决策按 BTCUSDT 的价格成交（端到端实测：ETH 成交价
        //    83481 = BTC 的价位，ETH 当时才 2700）。单标的单测天然测不出来，
        //    是靠**真实双标的跑批**抓到的 —— 回归用例见
        //    `multi_symbol_fills_use_own_symbol_prices`。
        if is_last_of_time && let Some(list) = due.remove(t) {
            // 🔴 **目标组合模式的执行次序**（DEF-20261023-03 判据②的结构性解法）：
            //    同一时刻的一批决策里，**净减少敞口**的先跑、净增加的随后 ⇒ 腾出的
            //    槽位与保证金当根就能复用（旧口径下"新仓先开、旧仓后平"会把
            //    `max_positions` 临时挤爆，实测单轮 1640 条「仓位已满」拒单）。
            //    缺省（`target_portfolio=false`）**不进这一支** ⇒ 次序与引入前逐位相同。
            let list = if cfg.target_portfolio {
                reorder_target_portfolio(
                    list,
                    &decisions,
                    &plans,
                    &bars_mem,
                    &pf,
                    &marks,
                    &eq_by_time,
                    matches!(cfg.fill_mode, FillMode::NextOpen),
                )
            } else {
                list
            };
            for pi in list {
                // ③/③b/③c 的执行体**只有一份**（[`BarExec::run`]）——
                // ②' 的 `fill_first` 预成交走同一段代码，否则计数器/拒单口径必然分叉。
                // `recheck=true` = 保留既有的"成交后立即复查强平"。
                BarExec {
                    decisions: &decisions,
                    plans: &plans,
                    bars_mem: &bars_mem,
                    cfg,
                    pf: &mut pf,
                    marks: &mut marks,
                    rules: &mut rules,
                    eq_by_time: &eq_by_time,
                    prev_eq: prev_time_eq,
                    trades: &mut trades,
                    rejects: &mut rejects,
                    blocked: &mut blocked,
                    ctr: &mut ctr,
                    legs: &mut legs,
                    levels: &mut levels,
                    specs: &specs,
                    resting: &mut resting,
                    legs_enabled,
                }
                .run(pi, t, true)?;
            }
        }

        // ③d **bar 内 4 腿路径**（B5，2026-11-10；老板拍板 A）：
        //       `--bar-path {h_first,l_first}` 打开时，按腿序找**第一个**被穿过的价位
        //       （止损 `stop_px` / 止盈 `tp_px`），命中就**在该腿价位成交**并清仓
        //       （= 真实交易所里挂着的条件单：价格穿过即成交，不等下一根开盘 —— 那正是 D6）。
        //
        // 🔴 为什么在 ③ 之后：价位是**开仓那一刻**挂上的，所以本根 bar 刚成交的仓位只能从
        //    "开盘之后"的腿开始判（`LevelBook::is_fresh` ⇒ 跳过 `O` 腿）；而**早已持有**的
        //    仓位从 `O` 腿起判（跳空开盘直接穿过价位的情形必须能抓到）。
        //
        // ⚠️ **只有止损、或只有强平**时 `h_first`/`l_first` 给出**同值**（单调下穿一定先碰到
        //    更高的那个价位）—— 数学事实，不是实现缺陷；两个顺序有差异的**唯一**条件是
        //    "同一仓位在 bar 两侧各有一个价位"（止损在下 + 止盈在上）。
        if cfg.bar_path.is_on()
            && levels.armed()
            && let Some(p) = pf.positions.get(code).cloned()
        {
            {
                let (stop, tp) = levels.levels(code);
                if stop.is_some() || tp.is_some() {
                    let seq = cfg.bar_path.legs(bar.open, bar.high, bar.low, price_close);
                    let from = if levels.is_fresh(code) { 1 } else { 0 };
                    let hit = first_leg_hit(&seq[from..], p.direction, stop, tp);
                    if let LegHit::Stop(px) | LegHit::TakeProfit(px) = hit {
                        // 走**普通平仓**路径（不是强平：无清算费、不 blocked、不记 liquidations）
                        let tr = pf.close(code, px, None, t)?;
                        // 🔴 **腿账本必须跟着净持仓一起动**（B5 缺陷修复，2026-11-11）：
                        //    正常成交路径走 `apply_leg_trade`、强平路径走 `liq_trade`，两条都同步
                        //    腿账本；价位出场是第一版**漏掉**的第三条 ⇒ 只要策略给仓位打了 `leg`
                        //    标签，止损伤掉一条腿后「腿份额合计 ≠ 账本净持仓」⇒ `check_invariant`
                        //    直接 fail-closed（实测 R5E：WLDUSDT 26116 ≠ 7749，整条回测被拒）。
                        //    ⚠️ 这条不是"可选加固"：不打 `leg` 的策略走不到（`legs_enabled=false`
                        //    时 `LegBook::apply` 是空操作），一旦打标签就是**必须**。
                        if legs_enabled {
                            apply_leg_trade(&pf, &mut legs, &tr, None)?;
                        }
                        levels.clear(code);
                        match hit {
                            LegHit::Stop(_) => levels.stop_hit_n += 1,
                            _ => levels.tp_hit_n += 1,
                        }
                        trades.push(trade_from_value(&tr, &bar.date, &bar.time, "", None));
                        marks.insert(code.clone(), price_close);
                    }
                }
            }
        }

        // ③e **挂单续成交**（契约 v10，2026-11-25）：限价单/条件单在激活根没成交时存续在
        //     [`RestingBook`] 里，此后**每根 bar**（该标的）复查一次：簿内触及 ⇒ 按自己的
        //     限价成交（maker），跳空穿过也按限价（这是挂单本来的语义 —— 价格从你头上跳过去，
        //     成交价仍是你的限价）。放在 ③d 之后：同一根 bar 内先判"仓位上挂的价位"，
        //     再判"簿上挂的单"，两条互不影响（挂单成交价恒为自己的限价）。
        if resting.has(code) {
            let mut be = BarExec {
                decisions: &decisions,
                plans: &plans,
                bars_mem: &bars_mem,
                cfg,
                pf: &mut pf,
                marks: &mut marks,
                rules: &mut rules,
                eq_by_time: &eq_by_time,
                prev_eq: prev_time_eq,
                trades: &mut trades,
                rejects: &mut rejects,
                blocked: &mut blocked,
                ctr: &mut ctr,
                legs: &mut legs,
                levels: &mut levels,
                specs: &specs,
                resting: &mut resting,
                legs_enabled,
            };
            be.resting_step(code, bar, t)?;
        }

        // ④ UTC 日切 → 记一条权益
        //
        // 🔴 **这里修过一个"看着对、其实前视"的 bug**（2026-10-02，跨实现对拍 `returns_oracle`
        //    时发现）：原实现在日切时用 **`marks`** 给 **`cur_date`** 记账，而 `marks` 已在
        //    本根循环开头（L477）被更新成**新一天第一根**的收盘价 —— 于是
        //    `equity[D]` 实际是 `close[D+1]` 的市值，**日期标签整体前移一根 bar**。
        //
        //    症状很隐蔽：能跑、总收益/回撤看着也像样（值序列本身是合法的逐日市值，
        //    只是标签错位），但把 equity 按日期 join 基准、或按日期算日收益时**会拿到前视**。
        //    对拍实测：`engine[01-01]=1,025,233` 而当天收盘市值应为 `1,000,000`
        //    （差的那 2.5% 正是 01-02 的涨幅）。
        //
        //    修法：每根 bar 处理完先记下 (cash, equity) —— 此刻 `marks` 用的正是**本根**收盘价，
        //    即"当天最后一根 bar 的市值"；日切时回填的是**前一天**的那份。
        let eq_now = pf.equity(&marks);
        // **组合级敞口/保证金**取样（2026-11-02 口径统一 P1）：口径 = 交易所口径
        // （名义用**标记/收盘价**、保证金用**逐仓开仓锁定量**）。
        //
        // 🔴 **每个时刻只采一次**：`timeline` 是 `(时刻, 标的, …)` 排序展开的，同一时刻 N 个标的
        //    会产生 N 条循环 ⇒ 若逐条采样，`n_obs` 被标的数放大 N 倍、`gross_mean` 变成
        //    "按有 bar 的标的数加权"（不是按时间加权）。这里改为：只有**时刻切换**时，
        //    才把上一个时刻**最后一根 bar 处理完**的完整账本写进序列。
        {
            let gross_now: f64 = pf
                .positions
                .iter()
                .map(|(code, p)| {
                    let px = marks.get(code).copied().unwrap_or(p.entry_price);
                    (p.size * px).abs()
                })
                .sum();
            let margin_now: f64 = pf.positions.values().map(|p| p.margin).sum();
            let n_now = pf.positions.len();
            let cash_now = pf.cash;
            let unreal_now = pf.unrealized(&marks);
            if let Some((pt, pd, pc, pe, pg, pm, pu, pn)) = last_book.take()
                && pt.as_str() != t.as_str()
            {
                book.observe(&pt, pe, pg, pm, pn);
                if cfg.emit_state.is_some() {
                    bar_snaps.push(crate::state_crypto::BarSnap {
                        time: pt,
                        date: pd,
                        equity: pe,
                        cash: pc,
                        margin_used: pm,
                        unrealized: pu,
                    });
                }
            }
            last_book = Some((
                t.to_string(),
                date.to_string(),
                cash_now,
                eq_now,
                gross_now,
                margin_now,
                unreal_now,
                n_now,
            ));
        }
        if !cur_date.is_empty() && date != cur_date {
            equity.push((cur_date.clone(), prev_cash, prev_eq));
            if cfg.emit_state.is_some() {
                // 日级权益用**回填的那一天**的值（与 equity 同一口径 —— 别又踩一次
                // "用次日 marks 给旧日期记账" 的坑）。
                //
                // 🔴 `margin_used`/`unrealized` 也必须回填 `prev_*`（2026-10-02 审查修的
                //    真 bug）：原先这两个字段是**当场现算**，而此刻 ①②③ 已跑完新一天的首根
                //    bar、`marks` 也已刷成新 bar 的收盘 ⇒ 同一行里 cash/equity 是当日末、
                //    保证金占用与浮盈却是**次日首根**（实测最大残差 **657,483**，本金 1e6）。
                //    紧邻的上一版注释自称「用回填的那一天的值」，实现却与承诺相反。
                day_snaps.push(crate::state_crypto::DaySnap {
                    date: cur_date.clone(),
                    cash: prev_cash,
                    equity: prev_eq,
                    margin_used: prev_margin,
                    unrealized: prev_unrealized,
                });
            }
        }
        if date != cur_date {
            cur_date = date.to_string();
        }
        prev_cash = pf.cash;
        prev_eq = eq_now;
        // 与 prev_cash/prev_eq 并列维护，供下一次日切回填（见上面的说明）
        prev_margin = pf.positions.values().map(|p| p.margin).sum();
        prev_unrealized = pf.unrealized(&marks);
    }
    // **敞口序列的收尾**：最后一个时刻没有"下一个时刻"来触发落盘，这里补一次
    // （与上面的持仓快照 flush 同一形态；漏了它 = 末段敞口永远不进统计）。
    if let Some((pt, pd, pc, pe, pg, pm, pu, pn)) = last_book.take() {
        book.observe(&pt, pe, pg, pm, pn);
        if cfg.emit_state.is_some() {
            bar_snaps.push(crate::state_crypto::BarSnap {
                time: pt,
                date: pd,
                equity: pe,
                cash: pc,
                margin_used: pm,
                unrealized: pu,
            });
        }
    }
    // flush 最后一个时刻的持仓快照（循环内只在**时刻推进**时落，末时刻没有"下一个"）
    if cfg.emit_state.is_some() && !snap_t.is_empty() {
        pos_snaps.extend(crate::state_crypto::snap_from_positions(
            &pf.positions,
            &snap_t,
            &snap_date,
            &marks,
        ));
    }
    if !cur_date.is_empty() {
        equity.push((cur_date.clone(), prev_cash, prev_eq));
        if cfg.emit_state.is_some() {
            day_snaps.push(crate::state_crypto::DaySnap {
                date: cur_date.clone(),
                cash: prev_cash,
                equity: prev_eq,
                // 收尾这条走的是"最后一根 bar 之后"的状态，`prev_*` 恰好就是它
                // （与循环内日切同口径：都是"那一天最后一根 bar 处理完"的值）
                margin_used: prev_margin,
                unrealized: prev_unrealized,
            });
        }
    }

    // 状态三件套：**单开 `state_crypto.rs`**（列契约与 A 股不同 —— `size` 为 f64、
    // 有 `direction`、无 T+1/整手/涨跌停/复权），不共用 `state.rs`。
    // 详见该模块头部的逐列对照与"为什么是快照而非重放"。
    if let Some(dir) = cfg.emit_state.as_deref() {
        crate::state_crypto::sort_snaps(&mut pos_snaps);
        state_info = Some(crate::state_crypto::emit(
            &trades, &pos_snaps, &day_snaps, &bar_snaps, dir,
        )?);
    }

    // 🔴 **目标敞口 vs 实际敞口**（DEF-20261023-03 兜底观测，2026-10-26）
    //    实际敞口 = 末态 `Σ|size × mark| / 权益`（mark 取该标的已处理 bar 的收盘价；
    //    从未有过 bar 的持仓回退 `entry_price`）。与 `open_positions` 同一时点、同一账本。
    let final_eq = pf.equity(&marks);
    let actual_exposure = if final_eq.is_finite() && final_eq > 0.0 {
        pf.positions
            .iter()
            .map(|(code, p)| {
                let px = marks.get(code).copied().unwrap_or(p.entry_price);
                (p.size * px).abs()
            })
            .sum::<f64>()
            / final_eq
    } else {
        0.0
    };
    let exposure_stats = ExposureStats::build(&ctr.exposure, actual_exposure, pf.positions.len());
    // **目标组合重设模式**的生效证据（DEF-20261023-03 主体）——
    // 末态两个敞口与 `exposure` 同源（同一 `actual_exposure` / 同一 `last_target_abs`），
    // 这里只把「偏差」与「是否在判据带内」显式算出来，供消费侧一眼判读。
    // ⚠️ 必须在 `CryptoSummary` 字面量**之前**算（`ctr.fill_slip` 会被字面量移走）。
    let target_pf_stats = TargetPortfolioStats::build(cfg, &ctr, actual_exposure);
    // **订单模型回执**（契约 v10）：把还在簿上的单转成明细（**不静默吞** ——
    // "为什么这笔没成交"必须能在产物里查到），再搬进 [`OrderStats`]。
    resting.finish(&decisions);
    let resting_stats = resting.into_stats();
    if exposure_stats.warning {
        // 显式播报（管线会转发引擎的 `WARN:` 行）：这条 run 的目标敞口没兑现，
        // 任何"合格/不合格"的读数都不可用。**不改任何成交**，只是别让人拿它下结论。
        eprintln!(
            "WARN: 本 run 的下单兑现率 = {:.3}（要下单的目标增量名义 {:.0} / 实际开仓名义 {:.0}，status={}）\
             —— 引擎按目标方向协议**逐笔**补仓，表达不了「每日重设目标组合」\
             （DEF-20261023-03）；横截面类策略的读数**不可用**。",
            exposure_stats.realization,
            exposure_stats.intent_notional,
            exposure_stats.filled_notional,
            exposure_stats.status
        );
    }

    Ok(CryptoSummary {
        levels,
        orders: resting_stats,
        trades,
        rejects,
        equity,
        decisions_total: decisions.len(),
        sizing_conflicts_n,
        cash_final: pf.cash,
        fees_total: pf.total_fees,
        funding_paid: pf.funding_paid,
        realized_pnl: pf.realized_pnl,
        liquidations: ctr.liq_count,
        // **末态仍有仓**的标的数 —— 直接读账本（pf.positions），
        // 而不是从 trades 反推（那会把"曾经开过仓"当成"现在持有"，CE-07）
        open_positions: pf.positions.len(),
        state: state_info,
        tiers_used,
        tiers_uncovered,
        liq_fee_unmodeled_n,
        liq_fee_covered,
        funding_intervals_h,
        funding_period_obs,
        funding_by_symbol: pf.funding_by_symbol.clone(),
        frac_zero_n: ctr.frac_zero_n,
        rebalance_noop_n: ctr.rebalance_noop_n,
        rebalance_reduce_n: ctr.rebalance_reduce_n,
        liq_partial_n: ctr.liq_stats.partial_n,
        liq_full_n: ctr.liq_stats.full_n,
        liq_not_curable_n: ctr.liq_stats.not_curable_n,
        liq_fee_effective,
        liq_fee_fallback_rate,
        liq_fee_uncovered,
        leverage_caps_used: rules.brackets.as_ref().map_or(0, |b| {
            involved_syms
                .iter()
                .filter(|c| b.by_symbol.contains_key(*c))
                .count()
        }),
        leverage_caps_uncovered: rules.lever_uncovered.clone(),
        leverage_cap_rejects_n: rules.lever_rejects.len(),
        // A/B 拆桶（DEF-20261109-02）：混桶的 rejects_n 无法解释"该改杠杆还是该减仓"
        leverage_cap_rejects_first_tier_n: rules.lever_rejects_first_tier,
        leverage_cap_rejects_notional_cap_n: rules.lever_rejects_notional_cap,
        // 第三道校验的拒单（DEF-20261109-03）：独立一桶，绝不并进 lever_rejects
        margin_short_n: rules.margin_short_rejects.len(),
        margin_short_samples: rules
            .margin_short_rejects
            .iter()
            .take(20)
            .cloned()
            .collect(),
        order_filter_rejects_n: rules.filter_rejects.len(),
        rule_rejects_sample: rules
            .lever_rejects
            .iter()
            .chain(rules.filter_rejects.iter())
            .take(20)
            .cloned()
            .collect(),
        order_filters_used: rules.filters.as_ref().map_or(0, |f| {
            involved_syms
                .iter()
                .filter(|c| f.by_symbol.contains_key(*c))
                .count()
        }),
        order_filters_uncovered: rules.filter_uncovered.clone(),
        size_step_rounded_n: rules.size_step_rounded_n,
        price_tick_rounded_n: rules.price_tick_rounded_n,
        sizing: rules.sizing.clone(),
        book,
        liq_trigger: ctr.liq_trig,
        fill_slip: ctr.fill_slip,
        exposure: exposure_stats,
        target_portfolio: target_pf_stats,
        quant: {
            let mut v = rules.quant_err_bp.clone();
            v.sort_by(|a, b| a.total_cmp(b));
            let n = v.len();
            QuantStats {
                n,
                median_bp: if n == 0 { 0.0 } else { v[n / 2] },
                max_bp: v.last().copied().unwrap_or(0.0),
                worst_symbol: rules
                    .quant_err_worst
                    .as_ref()
                    .map(|(s, _)| s.clone())
                    .unwrap_or_default(),
                untradable_symbols: {
                    let mut s = rules.min_notional_blocked.clone();
                    s.sort();
                    s.dedup();
                    s
                },
            }
        },
    })
}

/// 逐 bar 循环里的**可变计数器**（打包成一只，好让 [`BarExec`] 的参数表不失控）。
///
/// 这些字段原先都是 `run()` 的局部变量；语义与拆分时**逐字相同**（每个字段的注释照旧）：
///
/// * `frac_zero_n` —— 显式 `frac == 0` 的"不开仓"计数（2026-10-16，契约 v5 配套口径）：
///   0 是策略的**显式声明**（"这一仓我不要"）⇒ 不成交、不进 `rejects`（不是执行失败）；
///   但**必须计数**：否则"策略算错给出 0"会静默变成"没信号"（最怕的失效形态）。
///   口径边界（与 `execute()` 的同名分支一一对应）：`reduce_only` 的**平仓**决策不吃 frac
///   ⇒ 照常执行；反手（持反向仓）走 `execute` 的平旧分支（也不用 frac）⇒ 照常执行；
///   只有"开/加新仓"的决策会被跳过；越界（<0 / >1）仍走 `execute` 的 fail-closed（进
///   `rejects`）—— **口径未放宽**。
/// * `rebalance_noop_n` / `rebalance_reduce_n` —— 目标权重双向模式（DEF-20261022-18）：
///   前者 = "目标已满足/落在死区"的不动手决策数（**不进 rejects**），
///   后者 = 由 `weight` 下移产生的减仓成交数（`reduce`/`close`）。
///   只在 `weight_rebalance=true` 时非 0 ⇒ 既有 run 的产物里这两个字段恒 0（可核）。
/// * `liq_count` / `liq_stats` / `liq_trig` —— 强平笔数（P1-1：`liq_count == partial_n + full_n`）、
///   部分/整笔/不可自愈三分支计数、`--liq-trigger` 的对拍统计（两种口径同一轮各判一次）。
/// * `fill_slip` —— **未建模滑点暴露度**（老板 2026-10-24）：剧烈 bar 上按开盘价成交的平仓笔数。
#[derive(Debug, Default)]
struct RunCounters {
    frac_zero_n: usize,
    rebalance_noop_n: usize,
    rebalance_reduce_n: usize,
    liq_count: usize,
    liq_stats: LiqStats,
    liq_trig: LiqTriggerStats,
    fill_slip: FillSlipExposure,
    /// 目标敞口观测（DEF-20261023-03 兜底）：逐决策记"声明的目标"（不管最后成没成交）
    exposure: ExposureObs,
    // ---------------- 目标组合重设模式（DEF-20261023-03 主体，`--target-portfolio`） ----------------
    /// 「不在目标里 ⇒ 平」但**当前空仓**的决策条数（**无操作**，不是拒单）
    target_noop_n: usize,
    /// 本模式真正产生的**减仓/平仓**成交笔数（`reduce`/`close`）
    target_reduce_n: usize,
    /// 本模式真正产生的**开/加仓**成交笔数（`open`/`increase`）
    target_increase_n: usize,
}

/// **单条成交计划的执行上下文** —— ③/③b/③c 的**唯一**执行路径。
///
/// 为什么抽成结构体而不是闭包：`--liq-order fill_first`（DEF-20261024-02）要在 ② 强平之前
/// **提前**执行同一批决策里的平/减仓单，两处必须走**同一段代码**（否则计数器、拒单口径、
/// `blocked` 语义迟早分叉）。闭包做不到：它会在整个逐 bar 循环里持有 `pf`/`marks`/`rules`
/// 的 `&mut`，而 ① 资金费与 ② 强平每根 bar 都要用它们（借用冲突）。
/// **bar 内路径**（B5 · 加密域重构 W3，2026-11-10；老板拍板 A = 加价位能力列 + 4 腿判定）。
///
/// 4 腿 = `O → H/L → L/H → C`：一根 bar 只有开、高、低、收四个价，"bar 内先到哪个价"就是
/// 这根 bar 的**路径假设**。两种配置的差别**只在同一仓位在 bar 两侧各有一个价位时**才显现
/// （止损在下 + 止盈在上 ⇒ `h_first` 先摸到止盈、`l_first` 先摸到止损）；
/// 单个价位（只有止损 或 只有强平）时两个顺序**必然同值**（单调下穿一定先碰到更高的那个），
/// 这一点写在这里是为了防止后人以为"开了 h_first/l_first 就一定会有差异"。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum BarPath {
    /// **缺省**：不做腿内判定 —— 完全走既有的单点成交路径（与引入前逐字节相同）
    #[default]
    Off,
    /// 先高后低：`O → H → L → C`
    HFirst,
    /// 先低后高：`O → L → H → C`
    LFirst,
}

impl BarPath {
    pub fn parse(s: &str) -> Result<Self, String> {
        match s.trim().to_ascii_lowercase().as_str() {
            "off" | "" => Ok(Self::Off),
            "h_first" | "h-first" | "hfirst" | "on" => Ok(Self::HFirst),
            "l_first" | "l-first" | "lfirst" => Ok(Self::LFirst),
            other => Err(format!(
                "bad_args: --bar-path 只认 off | h_first | l_first（也接受 on = h_first），收到 {other:?}"
            )),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Off => "off",
            Self::HFirst => "h_first",
            Self::LFirst => "l_first",
        }
    }

    pub fn is_on(self) -> bool {
        !matches!(self, Self::Off)
    }

    /// 4 腿序列（`O → H/L → L/H → C`）。`off` 时退回"单点"= 只有 `C`（不会被用到）。
    pub fn legs(self, o: f64, h: f64, l: f64, c: f64) -> [f64; 4] {
        match self {
            Self::LFirst => [o, l, h, c],
            _ => [o, h, l, c],
        }
    }
}

/// **价位账本**（B5）：哪个标的有保护性止损/止盈。
///
/// 为什么不放进 `Pos`：T-1 明确不许改 `PfCrypto` 的公共类型；而且价位是**引擎层的执行假设**
/// （`stop_px` 只在该 run 的 `--bar-path != off` 时才有意义），不该污染账本。
#[derive(Debug, Default)]
pub struct LevelBook {
    stop: BTreeMap<String, f64>,
    tp: BTreeMap<String, f64>,
    /// **本根 bar 刚挂上价位**的标的（本根只能从 O 之后的腿开始判 —— 那是开仓之后才有的路径）
    fresh: std::collections::BTreeSet<String>,
    /// 止损触发的笔数（产物回显；`off` 时恒 0）
    pub stop_hit_n: u64,
    /// 止盈触发的笔数
    pub tp_hit_n: u64,
    /// 该 run 是否真的挂过任何价位（= 决策里出现过非空 `stop_px`/`tp_px`）
    pub armed_n: u64,
}

impl LevelBook {
    pub fn armed(&self) -> bool {
        self.armed_n > 0
    }

    /// 决策成交后记账：开/加仓 ⇒ 挂价位；平/减/强平 ⇒ 摘掉。
    pub fn note(&mut self, code: &str, action: &str, stop: Option<f64>, tp: Option<f64>) {
        if action == "open" || action == "increase" {
            let mut armed = false;
            if let Some(s) = stop.filter(|v| v.is_finite() && *v > 0.0) {
                self.stop.insert(code.to_string(), s);
                self.armed_n += 1;
                armed = true;
            }
            if let Some(t) = tp.filter(|v| v.is_finite() && *v > 0.0) {
                self.tp.insert(code.to_string(), t);
                self.armed_n += 1;
                armed = true;
            }
            if armed {
                self.fresh.insert(code.to_string());
            }
        } else if matches!(action, "close" | "reduce" | "liquidation") {
            self.clear(code);
        }
    }

    pub fn clear(&mut self, code: &str) {
        self.stop.remove(code);
        self.tp.remove(code);
        self.fresh.remove(code);
    }

    /// 本根 bar 刚挂上价位？（bar 循环每根开头 begin_bar() 清）
    pub fn is_fresh(&self, code: &str) -> bool {
        self.fresh.contains(code)
    }

    pub fn begin_bar(&mut self) {
        self.fresh.clear();
    }

    pub fn levels(&self, code: &str) -> (Option<f64>, Option<f64>) {
        (self.stop.get(code).copied(), self.tp.get(code).copied())
    }
}

/// 4 腿路径命中的**第一个事件**（B5）。
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum LegHit {
    /// 止损在该腿价位触发（成交价 = 腿价位）
    Stop(f64),
    /// 止盈在该腿价位触发
    TakeProfit(f64),
    /// 都没命中（交给既有的强平判定）
    None,
}

/// 在一根 bar 的 4 腿序列里找**第一个**命中的价位（B5 的核心判定）。
///
/// 语义（写死）：
/// * 多单：价格 `≤ stop` ⇒ 止损；价格 `≥ tp` ⇒ 止盈。
/// * 空单：价格 `≥ stop` ⇒ 止损；价格 `≤ tp` ⇒ 止盈。
/// * 同一腿同时命中两者（不可能：stop < tp 对多单）⇒ 取止损（保守）。
/// * **腿价位即成交价**：真实交易所里止损/止盈是**挂着的条件单**，价格穿过就成交，
///   不会等到下一根开盘（那正是 D6 病灶：策略在收盘判、次根开盘成交，最坏差一整根 bar）。
pub fn first_leg_hit(legs: &[f64], direction: i32, stop: Option<f64>, tp: Option<f64>) -> LegHit {
    for px in legs.iter().copied() {
        if !px.is_finite() || px <= 0.0 {
            continue;
        }
        if let Some(s) = stop {
            let hit = if direction > 0 { px <= s } else { px >= s };
            if hit {
                return LegHit::Stop(s);
            }
        }
        if let Some(t) = tp {
            let hit = if direction > 0 { px >= t } else { px <= t };
            if hit {
                return LegHit::TakeProfit(t);
            }
        }
    }
    LegHit::None
}

struct BarExec<'a> {
    decisions: &'a [Decision],
    plans: &'a [Plan],
    bars_mem: &'a HashMap<String, Vec<Bar>>,
    cfg: &'a CryptoCfg,
    pf: &'a mut PfCrypto,
    marks: &'a mut BTreeMap<String, f64>,
    /// 🔴 W81 F1：**每个时刻结束时**的权益（key = 时刻字符串）—— `NextOpen` 的"决策时刻权益"。
    eq_by_time: &'a HashMap<String, f64>,
    /// 最近一个时刻结束时的权益（`d.time` 不是 bar 时刻时的兜底，如纯日期 `manage` 决策）。
    prev_eq: Option<f64>,
    rules: &'a mut RulesCtx,
    trades: &'a mut Vec<CryptoTrade>,
    rejects: &'a mut Vec<CryptoReject>,
    blocked: &'a mut std::collections::HashSet<String>,
    ctr: &'a mut RunCounters,
    /// **腿账本**（DEF-20261108-03）：只在 `legs_enabled` 时被写；否则恒空、行为逐字节不变
    legs: &'a mut LegBook,
    /// **价位账本**（B5，2026-11-10）：`stop_px`/`tp_px` 挂在哪；`--bar-path off` 时恒空
    levels: &'a mut LevelBook,
    /// **订单规格**（契约 v10，2026-11-25）：与 `decisions` 同下标；`None` = 市价单。
    ///
    /// 预检一次（`parse_order_specs`）后逐 bar 复用 —— 订单类型/参数的**结构性错误**
    /// 在开跑前就 `bad_args`，不混进 `rejects`。
    specs: &'a [Option<OrderSpec>],
    /// **挂单簿**（契约 v10）：激活根没成交的限价单/条件单存续到这里，后续每根 bar 复查
    resting: &'a mut RestingBook,
    /// 本 run 是否启用腿账本 = **决策里真的出现过 `leg`**（不是"文件有这一列"）。
    ///
    /// 为什么按"出现过"而不是"列存在"：全 NULL 的 `leg` 列不应改变任何产物
    /// （否则"加一列全空的 leg"就会让 state 多一列、历史 run 的 sha256 对不上）。
    legs_enabled: bool,
}

impl BarExec<'_> {
    /// 🔴 W81 F1：**这条决策的「决策时刻」权益**（`fill_mode=next_open` 专用；其它模式 ⇒ None）。
    ///
    /// 口径 = 决策所在时刻**结束**时的权益（`eq_by_time`，上一时刻末的 `marks` 记出来；
    /// 不是成交 bar 的收盘权益——那是领先成交价 1 根 bar 的旧口径）。
    /// 找不到该时刻（决策时间不在时间轴上，如被裁到窗外）⇒ None ⇒ 调用方回落当刻权益
    /// （与改前行为一致；不猜一个数）。
    fn decision_equity(&self, d: &Decision) -> Option<f64> {
        if matches!(self.cfg.fill_mode, FillMode::NextOpen) {
            self.eq_by_time
                .get(d.time.as_str())
                .copied()
                .or(self.prev_eq)
        } else {
            None
        }
    }

    /// 执行一条计划（决策下标经 `pi` 间接定位）。
    ///
    /// `t` = 该时刻（成交时刻）；`recheck` = 成交后是否立即复查强平（既有 ③b）。
    /// `recheck=false` 只给 `fill_first` 的**预成交**用：它后面紧接着 ②，会用同一根 bar 的
    /// high/low 判一次 —— 这里再复查等于把同一次强平判两次（`liq_count` 翻倍）。
    fn run(&mut self, pi: usize, t: &str, recheck: bool) -> Result<(), String> {
        // 先把共享引用拷出来：`d`/`dbar` 的生命周期就与 `self` 的借用解耦，
        // 后面才能既持有它们又改 `self.rejects`/`self.trades`（否则借用检查器不让过）。
        let decisions = self.decisions;
        let plans = self.plans;
        let bars_mem = self.bars_mem;
        let cfg = self.cfg;

        let d = &decisions[plans[pi].di];
        let Some(dbar) = plans[pi]
            .fill
            .and_then(|bi| bars_mem.get(&d.ts_code).and_then(|v| v.get(bi)))
        else {
            self.rejects.push(CryptoReject {
                decision_time: d.time.clone(),
                symbol: d.ts_code.clone(),
                side: d.action.clone(),
                reason: "成交 bar 缺失（内部不一致）".into(),
            });
            return Ok(());
        };
        // 🔴 **价位列只对开/加仓有意义**（B5 补齐，2026-11-11；lead 拍板"缺口必须先修"）：
        //    `stop_px`/`tp_px` 是**挂在仓位上的**价位 —— 平/减仓行带上它，既不会挂上任何东西、
        //    也不改变成交价 ⇒ 就是 `DEF-20261026-20` 要防的「读进来却不生效」（我 B5 的 docstring
        //    承诺了"拒单"却没实现，本次补上）。
        //
        // 判定（两条，都是**行级可判**的，不靠猜意图）：
        //   ① 显式只减仓（`reduce_only=true`）⇒ 这行只可能平仓；
        //   ② 该标的有反向持仓 ⇒ `execute` 会走「平旧」分支，这行也是平仓。
        // 两条之外（开/加仓）才允许带价位；否则拒单并点名。
        if d.stop_px.is_some() || d.tp_px.is_some() {
            let which = if d.stop_px.is_some() {
                "stop_px"
            } else {
                "tp_px"
            };
            let want_long = d.action == "buy";
            let will_close = d.reduce_only
                || self
                    .pf
                    .positions
                    .get(&d.ts_code)
                    .is_some_and(|p| (p.direction > 0) != want_long);
            if will_close {
                self.rejects.push(CryptoReject {
                    decision_time: d.time.clone(),
                    symbol: d.ts_code.clone(),
                    side: d.action.clone(),
                    reason: format!(
                        "价位列 `{which}` 只对开/加仓有意义：本行是平/减仓（reduce_only 或反向持仓）                         ⇒ 拒单。这个价位不会被挂到任何仓位上，也就不会影响任何成交价 ——                          与其让它「读进来却不生效」，不如显式拒绝（DEF-20261026-20）。                         要止损/止盈请把它写在**开仓那一行**上。"
                    ),
                });
                return Ok(());
            }
        }

        // 🔴 **目标敞口观测**（DEF-20261023-03 兜底，2026-10-26）：在这里记"这笔决策声明了什么目标、
        //    以及它**真要下单多少**"，**在成交/拒单判定之前** —— 因为要回答的正是
        //    "目标组合想要 N 只、账本只兑现了 M 只"，被拒的那几笔恰恰是最重要的证据。
        //    只记账，不改任何执行路径（`ctr.exposure` 是纯累加器）。
        if let Some(w) = d.weight {
            if d.reduce_only {
                // 🔴 **平仓标记行**（2026-11-03 修的真缺陷）：`reduce_only` 的 weight 行
                //    在引擎里**永远开不了仓**（见 `execute` 的第一段守门）⇒ 它的"目标增量"
                //    不可能被兑现，进分母只会把兑现率稀释成 0。语义上它 = "该标的不在目标里"
                //    ⇒ 目标记 0。详见 [`ExposureObs::note_close_marker`]。
                self.ctr.exposure.note_close_marker(&d.ts_code);
            } else {
                // 目标名义用的是**决策时刻的权益**（W81 F1：`next_open` 用 `eq_by_time`
                // 的「上一时刻末」权益，与 `open_by_weight` 同一口径；其它模式用当刻 `marks`）。
                // `cur` = 当前**同向**持仓市值（反向仓走"平旧"分支，不算目标增量）——
                // `delta = 目标 − cur` 就是"这一笔**真要下单**多少名义"，只有它进分母。
                let eq = self
                    .decision_equity(d)
                    .unwrap_or_else(|| self.pf.equity(self.marks));
                let want_long = d.action == "buy";
                let cur = self
                    .pf
                    .positions
                    .get(&d.ts_code)
                    .filter(|p| (p.direction > 0) == want_long)
                    .map(|p| p.size * dbar.exec_close())
                    .unwrap_or(0.0);
                self.ctr
                    .exposure
                    .note_target(&d.ts_code, w, eq, cur, cfg.rebalance_tol);
            }
        }
        if self.blocked.contains(&d.ts_code) {
            self.rejects.push(CryptoReject {
                decision_time: d.time.clone(),
                symbol: d.ts_code.clone(),
                side: d.action.clone(),
                reason: "本根 bar 内该标的刚被强平，不得重开".into(),
            });
            return Ok(());
        }
        // 🔴 **目标组合模式：空仓上的"平仓"= 无操作，不是拒单**（DEF-20261023-03 判据②）。
        //
        // 为什么这是语义修正而不是"少查一点"：目标组合模式下 `signal=0`/`reduce_only`
        // 表达的是「该标的**不在目标里**」，而不是"发一条平仓指令" —— 账本本来就没有
        // 这个标的时，这条决策的**可执行内容为零**。旧口径把它记成
        // 「reduce_only：当前空仓 —— 该决策的本意是平仓，拒单（不开新仓）」，
        // 实测单轮 1621 条（缺陷单 §1），把真正的执行失败淹掉。
        //
        // ⚠️ 判定放在 `blocked` 之后：本根刚被强平的标的仍按"不得重开"拒（那是**风险**
        //    语义，不能因为"恰好空仓"就吞掉）。**持反向仓**的 `reduce_only` 不是空仓，
        //    不落这里（它要真的平仓，见 `execute` 的反向分支）。
        if cfg.target_portfolio && d.reduce_only && !self.pf.positions.contains_key(&d.ts_code) {
            self.ctr.target_noop_n += 1;
            return Ok(());
        }
        // 🔴 显式 `frac == 0` ⇒ **不开仓 + 计数**（语义见 `RunCounters::frac_zero_n`）。
        //    判定"会不会开/加新仓"用与 `execute()` 同源的 2 行规则：
        //    持反向仓 ⇒ 走平旧分支（不吃 frac，照常执行）；否则开/加 ⇒ 跳过。
        //
        //    ⚠️ 契约 v7（2026-10-22）：`weight` 在时 **frac 不参与定仓**
        //    （见 `execute` 的尺寸分派）⇒ 这里的跳过判定也只看"没有 weight"的行，
        //    否则一条显式给了目标权重的决策会被同行的 frac=0 静默吞掉。
        //    缺列（既有决策文件）时该条件与改动前**逐字等价**。
        {
            let want_long = d.action == "buy";
            let reverse = self
                .pf
                .positions
                .get(&d.ts_code)
                .is_some_and(|p| (p.direction > 0) != want_long);
            if d.frac == Some(0.0) && d.weight.is_none() && !d.reduce_only && !reverse {
                self.ctr.frac_zero_n += 1;
                return Ok(());
            }
        }
        // ---------- 契约 v10：新决策撤旧挂单（cancel-replace，2026-11-27）----------
        //
        // 同一标的来了新决策 ⇒ 簿上旧挂单表达的是**已被推翻的意图**，必须撤掉再谈新单。
        // 🔴 不撤的后果（2026-11-26 实测）：1h 网格策略每根 bar 都挂一次限价单、GTC 从不撤，
        //    簿上越攒越多、价格一触及就逐个成交 ⇒ 敞口被堆到目标敞口的 2.6 倍
        //    （`gross_mean 2.63` vs 目标 0.95；`resting_cancelled` 恒 0），
        //    限价模式的绩效读数**全部作废** —— 那不是"限价省成本"，是偷偷加了杠杆。
        // 放在订单类型分派**之前**：市价决策同样要撤（意图变了就别留幽灵单）。
        if self.resting.has(&d.ts_code) {
            self.cancel_resting(&d.ts_code, "replaced");
        }
        // ---------- 契约 v10：订单类型（限价单 / 条件单）----------
        //
        // 市价单（缺列/NULL/`order_type=MARKET`）直接走下面的缺省路径（旧行为逐位不变）；
        // 其余类型先进订单模型：激活根内能不能成交、成交价多少、算 maker 还是 taker。
        if let Some(spec) = self.specs[plans[pi].di]
            && !spec.ty.is_market()
        {
            return self.submit_order(d, dbar, spec, t, recheck, plans[pi].di);
        }
        self.fill_at(d, dbar, cfg, t, recheck, None)
    }

    /// 一条决策的**成交或拒单**（`fill = None` ⇒ 市价缺省路径，成交价与费率类与旧口径一致）。
    ///
    /// 拆成独立方法是为了让「订单模型判出成交价」与「成交后记账」这两段能各自复用：
    /// 激活根成交（`submit_order`）与**挂单续成交**（`resting_step`）走的是同一段记账。
    fn fill_at(
        &mut self,
        d: &Decision,
        dbar: &Bar,
        cfg: &CryptoCfg,
        t: &str,
        recheck: bool,
        fill: Option<FillPx>,
    ) -> Result<(), String> {
        // 先算好再进 `match execute(..)`：`&mut *self.pf` 等会把 `self` 可变借用住，
        // 不能在同一条调用里再读 `self.eq_by_time`（E0502）。
        let sizing_eq = self.decision_equity(d);
        match execute(
            &mut *self.pf,
            d,
            dbar,
            cfg,
            &mut *self.marks,
            &mut *self.rules,
            &mut *self.legs,
            sizing_eq,
            fill,
        ) {
            // `Ok(None)`（DEF-20261022-18）：目标权重双向模式下"死区/已满足"的
            // **不动手** —— 不是拒单（日频再平衡天天会遇到），计数即可。
            Ok(None) => self.ctr.rebalance_noop_n += 1,
            Ok(Some(tr)) => self.apply_fill(d, dbar, cfg, tr, t, recheck)?,
            // 🔴 **内部一致性错误是硬错误，不是"策略被拒单"**（DEF-20261108-03）：
            //    腿账本与净持仓对不上 ⇒ 后面所有"只减这条腿"的分母都不可信，
            //    整跑必须停（吞进 rejects 会让产物看起来正常、结果全错）。
            Err(reason) if reason.starts_with("内部一致性:") => return Err(reason),
            Err(reason) => self.rejects.push(CryptoReject {
                decision_time: d.time.clone(),
                symbol: d.ts_code.clone(),
                side: d.action.clone(),
                reason,
            }),
        }
        Ok(())
    }

    /// **成交落地**（账本已改过）：价位账本 / 各类计数 / 滑点暴露 / 流水 / 成交后复查强平。
    fn apply_fill(
        &mut self,
        d: &Decision,
        dbar: &Bar,
        cfg: &CryptoCfg,
        tr: CryptoTrade,
        t: &str,
        recheck: bool,
    ) -> Result<(), String> {
        // 🔴 **价位账本**（B5）：开/加仓按决策的 `stop_px`/`tp_px` 挂上，平/减/强平摘掉。
        //    `--bar-path off` 时入口已拒掉"带价位列"的决策 ⇒ 这里恒 no-op
        //    （`d.stop_px` 为 None ⇒ `note` 什么都不做）。
        self.levels.note(&d.ts_code, &tr.action, d.stop_px, d.tp_px);
        if d.weight.is_some()
            && cfg.weight_rebalance
            && tr.action != "open"
            && tr.action != "increase"
        {
            // 目标权重**减仓**支产生的成交（`reduce`/`close`）—— 产物可见
            self.ctr.rebalance_reduce_n += 1;
        }
        // 🔴 **兑现率的分子**（DEF-20261023-03 兜底观测）：这条 weight 决策真的开/加了仓
        // ⇒ 把它成交的名义额累加进去。`reduce`/`close` 不计（那是减仓，不是"兑现目标"）。
        if d.weight.is_some() && (tr.action == "open" || tr.action == "increase") {
            self.ctr.exposure.note_fill(tr.size * tr.price);
        }
        // 目标组合模式的两个方向计数（DEF-20261023-03 主体）：判据要回答
        // "账本真的被调向目标了吗" —— 补了多少笔、减了多少笔都是证据。
        if cfg.target_portfolio && d.weight.is_some() {
            match tr.action.as_str() {
                "open" | "increase" => self.ctr.target_increase_n += 1,
                "reduce" | "close" => self.ctr.target_reduce_n += 1,
                _ => {}
            }
        }
        // **未建模滑点暴露度**（老板 2026-10-24）：只在"平/减仓成交"上统计
        // （开/加仓的滑点不是这条口径的产物；强平单另有 `--liq-trigger` 口径）。
        // `at_open` = 该 run 的成交价确实取开盘价（`next_open`）—— 只有这种成交
        // 会被"开盘单 vs 强平"的次序影响。
        if tr.action == "close" || tr.action == "reduce" {
            let op = dbar.exec_open();
            let amp = if op.is_finite() && op > 0.0 {
                (dbar.high - dbar.low) / op
            } else {
                0.0
            };
            self.ctr
                .fill_slip
                .record_close(amp, matches!(cfg.fill_mode, FillMode::NextOpen));
        }
        self.trades.push(tr);
        // ③b 成交后**立即复查强平**（对齐参考实现 `after_rebalance_bar`）：
        // 开仓当根就出现不利插针时，只在成交前检查会漏掉 —— 那正是
        // 高杠杆最容易被扫的形态（用例 `liquidation_fires_..._within_a_bar`）。
        if recheck
            && cfg.liquidation_enabled
            && self.pf.positions.contains_key(&d.ts_code)
            && let Some(fill) = decide_liquidation(
                &*self.pf,
                &LiqBarObs {
                    code: &d.ts_code,
                    high: dbar.high,
                    low: dbar.low,
                    close: dbar.close,
                    tick: tick_size_of(self.rules, &d.ts_code),
                },
                cfg,
                &mut self.ctr.liq_trig,
            )?
            && let Some(ltr) = liq_now(
                &mut *self.pf,
                &d.ts_code,
                fill,
                t,
                cfg,
                &mut self.ctr.liq_stats,
            )?
        {
            self.blocked.insert(d.ts_code.clone());
            // ③c 成交后复查强平：由**刚执行的那条决策**的成交引发 → 带上它
            self.trades.push(liq_trade(
                self.pf,
                self.legs,
                self.legs_enabled,
                &ltr,
                &dbar.date,
                &dbar.time,
                &d.time,
            )?);
            self.ctr.liq_count += 1;
        }
        Ok(())
    }

    /// **下单**（契约 v10）：用激活根的 `open/high/low` 判"这条限价/条件单怎么成交"。
    ///
    /// | 判定结果 | 处理 |
    /// |:--|:--|
    /// | `Filled{px,class}` | 当场成交（账本按 `class` 记 maker/taker 口径） |
    /// | `Working(state)` | 进挂单簿，后续每根 bar 由 [`Self::resting_step`] 复查 |
    /// | `Cancelled(reason)` | 撤单计数（GTX 会成交 / IOC·FOK 未立即成交） |
    ///
    /// 🔴 **`Close` 模式把 `close` 同时当参考价与高低点**：决策就产生在这根 bar 的收盘上，
    ///    用 `high/low` 会把"本根之内更优的价"算成可得，而那个价可能出现在决策**之前**
    ///    ⇒ 前视。`NextOpen`（默认）没有这个问题：成交 bar 严格晚于决策 bar。
    fn submit_order(
        &mut self,
        d: &Decision,
        dbar: &Bar,
        spec: OrderSpec,
        t: &str,
        recheck: bool,
        di: usize,
    ) -> Result<(), String> {
        let cfg = self.cfg;
        let is_buy = d.action == "buy";
        let (o, h, l) = match cfg.fill_mode {
            FillMode::Close | FillMode::NextClose => {
                (dbar.exec_close(), dbar.exec_close(), dbar.exec_close())
            }
            FillMode::NextOpen => (dbar.exec_open(), dbar.exec_high(), dbar.exec_low()),
        };
        match match_activation(&spec, is_buy, o, h, l) {
            Match::Filled { px, class } => {
                self.fill_at(d, dbar, cfg, t, recheck, Some(FillPx { px, class }))
            }
            Match::Working(state) => {
                self.resting.place(
                    &d.ts_code,
                    RestingOrder {
                        di,
                        spec,
                        state,
                        is_buy,
                        armed_t: t.to_string(),
                    },
                );
                Ok(())
            }
            Match::Cancelled(reason) => {
                self.resting.note_cancel(reason.code());
                Ok(())
            }
        }
    }

    /// **撤掉某标的在簿的全部挂单**（cancel-replace），逐笔计入 `cancelled_n`（理由 `replaced`）。
    ///
    /// 为什么需要它：GTC 限价单会一直留在簿上等成交，而策略每根 bar 都可能推翻自己上一根
    /// 的意图。没有撤单手段时，旧单与新单会在同一根 bar 里叠加成交（实测敞口涨到目标 2.6 倍）。
    /// 语义故意"全撤"：同一标的同一时刻只认**最新一条决策**的目标，不做多单并存。
    ///
    /// 返回撤掉的笔数；`0` = 本来就没挂单（最常见的路径，不动任何计数）。
    fn cancel_resting(&mut self, code: &str, reason: &str) -> usize {
        let n = self.resting.take(code).len();
        for _ in 0..n {
            self.resting.note_cancel(reason);
        }
        n
    }

    /// **挂单续成交**（③e，契约 v10）：该标的每根 bar 复查簿上未成交的单。
    ///
    /// 为什么放在 ③d（价位腿）之后：同一根 bar 内，先按「开盘 → 高 → 低 → 收盘」判价位腿，
    /// 再判挂单 —— 挂单成交价恒为自己的限价（`match_working` 的口径），两条腿互不影响。
    fn resting_step(&mut self, code: &str, bar: &Bar, t: &str) -> Result<(), String> {
        let cfg = self.cfg;
        // 共享引用先拷出来：`d` 与 `self` 的借用解耦，下面才能既持有它又改 `self.pf` 等
        let decisions = self.decisions;
        let mut list = self.resting.take(code);
        if list.is_empty() {
            return Ok(());
        }
        for ro in list.drain(..) {
            // 入簿那根 bar 已判过（`match_activation`），同一根再判会**重复成交**
            if ro.armed_t == t {
                self.resting.put_back(code, ro);
                continue;
            }
            let d = &decisions[ro.di];
            match match_working(
                &ro.spec,
                ro.state,
                ro.is_buy,
                bar.exec_open(),
                bar.exec_high(),
                bar.exec_low(),
            ) {
                Match::Filled { px, class } => {
                    self.resting.filled_n += 1;
                    self.fill_at(d, bar, cfg, t, true, Some(FillPx { px, class }))?;
                }
                Match::Working(state) => {
                    let mut ro = ro;
                    ro.state = state;
                    self.resting.put_back(code, ro);
                }
                Match::Cancelled(reason) => self.resting.note_cancel(reason.code()),
            }
        }
        Ok(())
    }
}

/// **强平流水 → `CryptoTrade`**（腿口径的唯一落点，DEF-20261108-03）。
///
/// 老板 2026-11-08 拍板口径：**强平记伪腿 [`LEG_LIQUIDATION`]、不摊进任何真实腿**。
///
/// * `legs_enabled=false`（不启用腿账本的 run）⇒ `leg=None` ⇒ 与引入本能力之前
///   **逐字节相同**（判据④：缺省 state sha256 不变）。
/// * 启用时：整笔强平把该标的的腿记录整体删除（份额确实被交易所平掉了），**成交挂伪腿**；
///   部分强平按份额等比例削腿（盈亏仍不摊给真实腿）。
fn liq_trade(
    pf: &PfCrypto,
    legs: &mut LegBook,
    legs_enabled: bool,
    tr: &Value,
    date: &str,
    time: &str,
    decision_time: &str,
) -> Result<CryptoTrade, String> {
    let leg = if legs_enabled {
        legs.apply_liquidation(tr)?;
        let sym = tr.get("symbol").and_then(Value::as_str).unwrap_or("");
        let net = pf.positions.get(sym).map(|p| p.size).unwrap_or(0.0);
        legs.check_invariant(sym, net)?;
        Some(LEG_LIQUIDATION)
    } else {
        None
    };
    Ok(trade_from_value(tr, date, time, decision_time, leg))
}

/// 强平**唯一入口**（P1-1）：`--liq-partial` 开 ⇒ 先试部分减仓，否则整笔了结。
///
/// 返回 `Ok(None)` = 判定"当前不该动手"（部分强平解出 `Noop`，例如判据与账本不一致）——
/// 调用方据此**不计数、不封锁**，而不是把一次没发生的强平记成发生过。
fn liq_now(
    pf: &mut PfCrypto,
    code: &str,
    adverse: f64,
    t: &str,
    cfg: &CryptoCfg,
    st: &mut LiqStats,
) -> Result<Option<Value>, String> {
    if cfg.liq_partial {
        match pf.liquidate_with_partial(code, adverse, t, cfg.liq_partial_buffer) {
            Some(res) => match res? {
                LiqOutcome::Partial(tr) => {
                    st.partial_n += 1;
                    Ok(Some(tr))
                }
                LiqOutcome::Full(tr) => {
                    st.full_n += 1;
                    Ok(Some(tr))
                }
                LiqOutcome::NotCurable(tr) => {
                    // 与破产仓刻意分开：前者是"减仓不解决问题"，后者是"没东西可减"
                    st.not_curable_n += 1;
                    st.full_n += 1;
                    Ok(Some(tr))
                }
            },
            None => Ok(None),
        }
    } else {
        match pf.liquidate(code, adverse, t) {
            Some(res) => {
                let tr = res?;
                st.full_n += 1;
                Ok(Some(tr))
            }
            None => Ok(None),
        }
    }
}

/// 强平计数（三种分支各自可观测）
#[derive(Debug, Default, Clone, Copy)]
pub struct LiqStats {
    pub partial_n: usize,
    pub full_n: usize,
    pub not_curable_n: usize,
}

/// **强平判定价口径的对拍统计**（`--liq-trigger`，2026-10-23 生产侧提出）。
///
/// 同一轮里把**两种口径都判一次**（`check_liquidation` 只读），于是：
/// * `n_extreme` / `n_close` = 两种口径各自会触发的**判定次数**；
/// * `extreme_only_n` = 只有极值口径触发（= 插针后收回的 bar）—— **这就是口径差本身**；
/// * `gap_*` = 极值口径的成交价与**理论爆仓价**的差（bp）—— 量化"成交价悲观度"。
///
/// 单调性：多单 `low ≤ close`、空单 `high ≥ close` ⇒ `close` 触发集合基本是 `extreme`
/// 的子集（只有 mmr 随价格微变的边界情形例外），故 `close_only` 恒 ≈ 0。
#[derive(Debug, Default, Clone)]
pub struct LiqTriggerStats {
    pub n_extreme: usize,
    pub n_close: usize,
    pub n_extreme_only: usize,
    pub gap_n: usize,
    pub gap_sum_bp: f64,
    pub gap_max_bp: f64,
    /// **强平价不变量**（B3 · 加密域重构 W1，2026-11-10；PLAN §4 B3 / 03 §5 第 7 条）：
    /// 触发时把"档位率在**爆仓价**处重算一次再反解"得到的价 `px_recon` 与"一次反解"的
    /// 成交价 `px_fill` 比，差超过 **1 tick** 的次数。**只计数、不判红**（先观测建基线）。
    ///
    /// 为什么会有差：档位是**分段函数**（逐符号 progressive / 账本轨 tiered），
    /// 而 `liquidation_price_exact` 用的是"极值价处的档位率"这一个常数 ⇒ 当爆仓价与
    /// 极值价跨档位时，两者不自洽。差得越大 ⇒ 用单一费率反解越不可信。
    pub inv_n: usize,
    pub inv_violations: usize,
    pub inv_max_gap_bp: f64,
    /// 本轮用过的最小容差（bp）：没给 `--symbol-filters` 时恒 1bp；给了则 = 该符号
    /// `tick_size / 价 × 1e4`。产物据此可判断"这条判据在什么精度上算数"。
    pub inv_tol_bp_min: Option<f64>,
}

impl LiqTriggerStats {
    fn note_gap(&mut self, extreme: f64, liq_price: f64) {
        if !(extreme.is_finite() && liq_price.is_finite() && liq_price > 0.0) {
            return;
        }
        let gap_bp = (liq_price - extreme).abs() / liq_price * 1e4;
        if !gap_bp.is_finite() {
            return;
        }
        self.gap_n += 1;
        self.gap_sum_bp += gap_bp;
        self.gap_max_bp = self.gap_max_bp.max(gap_bp);
    }

    /// 记一次**强平价不变量**检查（`px_fill` = 一次反解、`px_recon` = 档位反算价）。
    fn note_invariant(&mut self, px_fill: f64, px_recon: f64, tick: Option<f64>) {
        if !(px_fill.is_finite() && px_recon.is_finite() && px_fill > 0.0 && px_recon > 0.0) {
            return;
        }
        let gap_bp = (px_recon - px_fill).abs() / px_fill * 1e4;
        if !gap_bp.is_finite() {
            return;
        }
        // 容差：有 tick 表 ⇒ 1 tick 的 bp 表示；没有 ⇒ 1bp（**写死并回显**，不假装更精确）
        let tol_bp = match tick {
            Some(t) if t.is_finite() && t > 0.0 => t / px_fill * 1e4,
            _ => 1.0,
        };
        self.inv_n += 1;
        self.inv_max_gap_bp = self.inv_max_gap_bp.max(gap_bp);
        self.inv_tol_bp_min = Some(match self.inv_tol_bp_min {
            Some(v) => v.min(tol_bp),
            None => tol_bp,
        });
        if gap_bp > tol_bp {
            self.inv_violations += 1;
        }
    }
}

/// 该符号的交易所价格最小变动单位（`--symbol-filters` 未给 / 未覆盖该符号 ⇒ `None`）。
///
/// **只服务 B3 的强平价不变量观测**（给"1 tick"一个可算的容差），**不参与任何成交价计算**
/// —— 成交价的 tick 取整在 [`apply_order_rules`] 里，两者别混。
fn tick_size_of(rules: &RulesCtx, code: &str) -> Option<f64> {
    rules
        .filters
        .as_ref()
        .and_then(|f| f.by_symbol.get(code))
        .map(|r| r.tick_size)
        .filter(|t| t.is_finite() && *t > 0.0)
}

/// 逐标的 `stepSize`（`--symbol-filters` 给了才有）；缺失/非正 ⇒ None。
fn step_size_of(rules: &RulesCtx, code: &str) -> Option<f64> {
    rules
        .filters
        .as_ref()
        .and_then(|f| f.by_symbol.get(code))
        .map(|r| r.step_size)
        .filter(|s| s.is_finite() && *s > 0.0)
}

/// 🔴 W81 F2（2026-12-29 老板拍板 / W80 审计 D2）：**平/减仓数量按 `stepSize` 向下取整**，
/// 与实盘 `apps/live_crypto/executor.py::quantize_qty` 同式（`ROUND_DOWN`）：
/// `floor(size / step) * step`，末尾 `round_n(..., 6)` 只为消浮点尾数（同 `apply_order_rules`）。
///
/// * **没有该标的 step**（没给 `--symbol-filters`）⇒ **原样返回**（恒等映射 ⇒ 不给表的 run
///   逐位不变）；
/// * 向下取整 = 少平（不会多卖）⇒ 永远不会越过持仓；
/// * 不做 `minQty` / `minNotional` 判定：实盘 reduceOnly 的这两条边界口径还没实测
///   （W80 D2 注③）；本函数只补「数量格点」这一条（与老板 12-29 令的措辞一致）。
fn floor_size_to_step(code: &str, size: f64, rules: &RulesCtx) -> f64 {
    match step_size_of(rules, code) {
        Some(step) => sim_core::fmt::round_n((size / step).floor() * step, 6),
        None => size,
    }
}

/// **强平判定的一次观测**：同一根 bar 的价格三件 + 该符号的价格最小变动单位。
///
/// 为什么打包成结构体（B3 加 `tick` 后 clippy `too_many_arguments` 当场判红）：
/// 也让"这三个价必须来自**同一根 bar**"在调用点一目了然 —— 混用别的 bar 的价是无声的错。
#[derive(Debug, Clone, Copy)]
struct LiqBarObs<'a> {
    code: &'a str,
    high: f64,
    low: f64,
    close: f64,
    /// 该符号的 tick（只服务不变量观测的容差；`None` ⇒ 容差退回 1bp，不参与成交价计算）
    tick: Option<f64>,
}

/// 强平判定（`--liq-trigger`）：**两种口径都判、只按选中口径动手**。
///
/// 返回 `Some(fill_price)` = 本轮该动手，成交价 = 该口径的判定价（保持"判定价=成交价"
/// 的既有承诺）；`None` = 不动手（或该标的无持仓）。
fn decide_liquidation(
    pf: &PfCrypto,
    obs: &LiqBarObs<'_>,
    cfg: &CryptoCfg,
    st: &mut LiqTriggerStats,
) -> Result<Option<f64>, String> {
    let (code, high, low, close) = (obs.code, obs.high, obs.low, obs.close);
    let Some(p) = pf.positions.get(code) else {
        return Ok(None);
    };
    let (entry, dir) = (p.entry_price, p.direction);
    // 极值口径（历史行为）：多 low / 空 high，缺失回退 close、再回退开仓价
    let extreme = rules::liquidation_mark(Some(high), Some(low), Some(close), entry, dir);
    // 收盘口径：该 bar 的收盘价（非正数时退回极值，保证判据总能算）
    let close_px = if close.is_finite() && close > 0.0 {
        close
    } else {
        extreme
    };
    let trig_extreme = pf.check_liquidation(code, extreme)?;
    let trig_close = pf.check_liquidation(code, close_px)?;
    if trig_extreme {
        st.n_extreme += 1;
    }
    if trig_close {
        st.n_close += 1;
    }
    if trig_extreme && !trig_close {
        st.n_extreme_only += 1;
    }
    // 成交价悲观度诊断（只读）：**只要极值口径触发就记**（与当前 mode 无关）——
    // 这样 `close` 模式下也能看到"躲掉的那次强平本来会按多差的价成交"。
    if trig_extreme && let Some((liq_px, _mmr)) = pf.liquidation_price(code, extreme)? {
        st.note_gap(extreme, liq_px);
        // 🔴 **强平价不变量**（B3，只计数不判红）：把档位率在**爆仓价**处重算一次再反解，
        //    与"一次反解"（= 成交价来源）比。档位是分段函数，爆仓价与极值价跨档位时两者
        //    不自洽 ⇒ 差得越大，"用单一费率反解强平价"越不可信（03 §5 第 7 条）。
        let notional_at_fill = p.size * liq_px;
        if notional_at_fill.is_finite()
            && notional_at_fill > 0.0
            && let Ok(mm) = pf.maint_amount(code, notional_at_fill)
        {
            let mmr_at_fill = mm / notional_at_fill;
            let px_recon = rules::liquidation_price_exact(entry, dir, p.leverage, mmr_at_fill);
            st.note_invariant(liq_px, px_recon, obs.tick);
        }
    }
    let (act, fill) = match cfg.liq_trigger {
        rules::LiqTrigger::Extreme => (trig_extreme, extreme),
        rules::LiqTrigger::Close => (trig_close, close_px),
        rules::LiqTrigger::LiqPrice => {
            // 触发同极值口径；成交价换成**与判据自洽的爆仓价**（利好方向 = 少亏，
            // 但这是真实交易所的行为：价格**穿过**爆仓价那一刻就了结，而不是等 bar 走到最低）。
            let px = pf
                .liquidation_price(code, extreme)?
                .map(|(p, _m)| p)
                .unwrap_or(extreme);
            (trig_extreme, px)
        }
    };
    if !act {
        return Ok(None);
    }
    Ok(Some(fill))
}

/// 下单前按**交易所规则**取整与校验（P0-2 杠杆档位 / P1-2 step·tick·minNotional）。
///
/// 两个表都由调用方**显式给**（`--leverage-brackets` / `--symbol-filters`）才生效；
/// 都没给时本函数是**恒等映射**（逐字返回入参 ⇒ 既有 run 逐位不变）。
///
/// 顺序（刻意固定）：先按过滤器取整数量/价格 → 再用**取整后**的规模校验最小名义额与杠杆档位。
/// 反过来会让"取整前够、取整后不够"的订单漏过去 —— 那是实盘下不出的单。
///
/// 取整方向：数量**向下**（不能超量）、价格**朝不利方向**（买 ceil / 卖 floor），
/// 与滑点同向 ⇒ 保守，不制造"恰好卡在 tick 上"的乐观成交。
fn apply_order_rules(
    code: &str,
    direction: i32,
    lev: f64,
    size_in: f64,
    price: f64,
    rules: &mut RulesCtx,
) -> Result<(f64, f64), String> {
    let mut size = size_in;
    let mut px = price;
    if let Some(f) = &rules.filters
        && let Some(r) = f.by_symbol.get(code).copied()
    {
        if r.step_size > 0.0 {
            let stepped = sim_core::fmt::round_n((size / r.step_size).floor() * r.step_size, 6);
            if (stepped - size).abs() > 1e-12 {
                rules.size_step_rounded_n += 1;
                // **单笔量子误差**（DEF-20261022-16）：半步 / 单笔名义，单位 bp。
                // 名义用**取整后**的规模（那才是实盘能下出去的量）。
                let notional = stepped * px;
                if notional > 0.0 {
                    let bp = 0.5 * r.step_size * px / notional * 1e4;
                    rules.quant_err_bp.push(bp);
                    if rules.quant_err_worst.as_ref().is_none_or(|(_, w)| bp > *w) {
                        rules.quant_err_worst = Some((code.to_string(), bp));
                    }
                }
            }
            size = stepped;
        }
        if size <= 0.0 || (r.min_qty > 0.0 && size + 1e-12 < r.min_qty) {
            let msg = format!(
                "{code}: 数量 {size} 低于交易所 minQty {}（step {}）",
                r.min_qty, r.step_size
            );
            rules.filter_rejects.push(msg.clone());
            return Err(format!("下单过滤器拒单：{msg}"));
        }
        if r.tick_size > 0.0 {
            let q = price / r.tick_size;
            let k = if direction > 0 { q.ceil() } else { q.floor() };
            let ticked = sim_core::fmt::round_n(k * r.tick_size, 8);
            if (ticked - price).abs() > 1e-12 {
                rules.price_tick_rounded_n += 1;
            }
            px = ticked;
        }
        let notional = size * px;
        if r.min_notional > 0.0 && notional + 1e-9 < r.min_notional {
            let msg = format!(
                "{code}: 名义额 {notional:.2} 低于交易所 minNotional {:.2}",
                r.min_notional
            );
            rules.filter_rejects.push(msg.clone());
            // DEF-20261022-16：点名"这只币在本轮资金档下下不出单"
            rules.min_notional_blocked.push(code.to_string());
            return Err(format!("下单过滤器拒单：{msg}"));
        }
    }
    if let Some(b) = &rules.brackets
        && b.by_symbol.contains_key(code)
    {
        let max_lev = b.max_leverage(code).unwrap_or(f64::INFINITY);
        if lev > max_lev + 1e-9 {
            let msg = format!(
                "{code}: 请求 {lev}x 超过该标的交易所杠杆上限 {max_lev}x（leverageBracket 首档）"
            );
            rules.lever_rejects.push(msg.clone());
            rules.lever_rejects_first_tier += 1;
            return Err(format!("杠杆档位拒单：{msg}"));
        }
        let cap = b.max_notional_at(code, lev).unwrap_or(f64::INFINITY);
        let notional = size * px;
        if notional > cap + 1e-6 {
            let msg = format!(
                "{code}: {lev}x 下名义额 {notional:.2} 超过交易所档位上限 {cap:.2}（leverageBracket）"
            );
            rules.lever_rejects.push(msg.clone());
            rules.lever_rejects_notional_cap += 1;
            return Err(format!("杠杆档位拒单：{msg}"));
        }
    }
    // ─────────────────────────────────────────────────────────────────────────────
    // 第三道：**初始保证金 ≥ 维持保证金**（DEF-20261109-03，2026-11-09 老板拍板「这明显是个
    // 逻辑bug呀。这个肯定要修，优先修」）
    //
    // 为什么必须有：逐仓下强平条件 = 「仓位权益 ≤ `mmr × 名义额`」。入场瞬间未实现盈亏 = 0
    // ⇒ 仓位权益 = 初始保证金 = `名义额 / 杠杆` ⇒ **`mmr ≥ 1/杠杆` 时开仓即已可被强平**。
    // 前两道校验（首档杠杆上限 / 该档 notional cap）都不回答这件事：档位表只保证"这个杠杆
    // 配这个名义额在交易所的**档位**内"，而 mmr 是**随名义额累进上升**的第三个维度。
    // 实测（R5E 5x 全周期）：9 笔 lb 强平里 4 笔 mmr 26.281~32.877% > 20%，其中 3 笔的
    // 理论强平跌幅为负（强平线在入场价**上方**）；同样 5 笔在 3x 下全是赚钱的正常平仓。
    //
    // 口径三条（改之前先读）：
    //  ① 必须用**累进式** `maintenance_margin_progressive`（2026-10-15 D-MMR 认定的交易所
    //     当前口径）；**不要**用跳变式 `maintenance_margin_tiered`。
    //  ② 超末档 ⇒ `Err` 时**本校验跳过**（不新增一类拒单）：那种名义额在强平价计算处
    //     本来就会 Err，本单只补"保证金不够"这一条，不动既有的超末档语义。
    //  ③ 该标的档位表**未覆盖** ⇒ 跳过（与 `tiers_uncovered` 的口径一致：未检测 ≠ 合规 ≠ 拒单）。
    if !rules.no_margin_check
        && lev > 0.0
        && let Some(tiers) = rules.maint_tiers.get(code)
        && !tiers.is_empty()
        && let Ok(mm) = rules::maintenance_margin_progressive(size * px, tiers)
    {
        let notional = size * px;
        let init_margin = notional / lev;
        if mm + 1e-9 >= init_margin {
            let mmr_pct = if notional > 0.0 {
                mm / notional * 100.0
            } else {
                0.0
            };
            let msg = format!(
                "{code}: 名义 {notional:.2} / 杠杆 {lev}x ⇒ 初始保证金 {init_margin:.2} \
                 < 维持保证金 {mm:.2}（mmr {mmr_pct:.3}%，≥ 1/杠杆 = {:.3}%）⇒ 开仓即强平",
                100.0 / lev
            );
            rules.margin_short_rejects.push(msg.clone());
            return Err(format!("保证金不足拒单：{msg}"));
        }
    }
    Ok((size, px))
}

/// 把账本流水转成 CryptoTrade
///
/// ⚠️ **强平流水的 `action` 归一为 `"liquidation"`**：账本那边它走的是 `close` 路径，
/// 只带一个 `liquidation: true` 标记。若原样透传 `action="close"`，消费侧（报告、
/// 统计、"本次回测有没有被强平过"的判读）就得先去翻标记位 —— 首版即如此，
/// 单测按 `action == "liquidation"` 找流水直接找不到。归一在**这一处**做，只做一次。
///
/// 🔴 **`decision_time` 必须回填**（2026-10-02 交付评估 F5）：原先恒置空串，
/// 于是 `--json` 与 `--emit-state` 的成交流水**全都回溯不到决策** ——
/// 反手那两条同刻 `sell` 产生的两笔成交（先平后开）尤其需要它才能区分。
/// A 股 `engine.rs` 逐笔带该字段；加密侧只是漏了赋值。
/// ⚠️ **② 强平流水不对应任何决策**（价格触发，非决策触发）→ 传空串是**语义正确**，
/// 不是遗漏；③c 成交后复查强平对应的则是**刚执行的那条决策**。
///
/// `leg`（契约 v8 / DEF-20261108-03）：这笔成交所属的腿 —— 决策声明了就带它，
/// 强平带伪腿 [`LEG_LIQUIDATION`]；**不启用腿账本的 run 恒 None** ⇒ state 的 `trades`
/// 不多列（缺省逐字节不变）。
fn trade_from_value(
    v: &Value,
    date: &str,
    time: &str,
    decision_time: &str,
    leg: Option<&str>,
) -> CryptoTrade {
    let g = |k: &str| v.get(k).and_then(Value::as_f64).unwrap_or(0.0);
    let s = |k: &str| {
        v.get(k)
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string()
    };
    let is_liq = v.get("liquidation").is_some();
    CryptoTrade {
        decision_time: decision_time.to_string(),
        symbol: s("symbol"),
        time: time.to_string(),
        date: date.to_string(),
        action: if is_liq {
            "liquidation".to_string()
        } else {
            s("action")
        },
        side: s("side"),
        size: g("size"),
        price: g("price"),
        fee: g("fee"),
        pnl: v.get("pnl").and_then(Value::as_f64),
        note: if is_liq {
            "强平".into()
        } else {
            String::new()
        },
        leg: leg.map(str::to_string),
    }
}

// ══════════════════════════════════════════════════════════════════════════════
// 腿账本（DEF-20261108-03：L1 记腿 / L2 按腿减仓）
// ══════════════════════════════════════════════════════════════════════════════
//
// ## 为什么要它（一句话）
//
// 「腿」= 策略给一笔仓位起的**不透明标签**（`panic` / `lb` / `sh` …）。引擎原先**没有腿**
// 这个概念：`close_frac=f` 平的是**标的净持仓** ⇒ 同一标的已经有一条别的腿时，减 25%
// 会**连带削掉别的腿**（实测 106/605 = 17.5% 的 panic 开仓落在复合仓）；而 `trades`
// 也没有 leg/frac/leverage ⇒ 事后连"哪条腿"都归不出来（sh 与 lb 的 `frac` 完全相同）。
//
// ## 口径（三条，全部显式定义、不猜）
//
// 1. **腿是策略命名的标签，引擎不解释**：`leg` 相同就是同一个份额桶。
// 2. **`close_frac` 打在腿上**：决策同时给 `leg` 与 `close_frac=f` ⇒ 只平该腿份额的 `f`
//    （`qty = leg_size × f`），**其它腿逐位不变**；不给 `close_frac` ⇒ 整条腿平掉。
//    ⇒ 与"不给 leg"的老路径（打净持仓）**并存**：不给 leg 就还是老语义。
// 3. **强平记伪腿 [`LEG_LIQUIDATION`]**（老板 2026-11-08 拍板）：整笔强平把该标的的腿全部
//    抹掉（交易所真的平了它们），但**成交只记一条、挂在伪腿上**，不把盈亏摊进任何真实腿；
//    部分强平（`--liq-partial`）按份额等比例削减各腿（它真的减掉了这些份额）。
//
// ## 为什么是"影子账本"而不是改 `PfCrypto`
//
// `PfCrypto` 是**口径层**（A 股/期货/实盘共用同一套账本语义，改它的仓位模型会把
// 净持仓/保证金/强平判定全部牵动）。腿只在**加密回测引擎**里有意义 ⇒ 账本留在引擎层，
// 并且**每笔成交后与净持仓对账**（[`LegBook::check_invariant`]）：不一致就 fail-closed
// 报内部错误，**绝不让"腿加起来 ≠ 净持仓"的账本悄悄跑下去**。
//
// ## 缺省零变更（判据④）
//
// 决策文件没有 `leg` 列（或全 NULL）⇒ 本结构**从不被使用**（`legs_enabled=false`）
// ⇒ 成交、拒单、state 三件套（含 sha256）与引入本能力之前**逐字节相同**。

/// 强平伪腿（**老板 2026-11-08 拍板**："单独记伪腿 `__(liquidation)`"）。
///
/// 语义：强平属于**标的**、不属于任何一条真实腿 ⇒ 它的成交不被摊进真实腿
/// （否则归因表里会出现"panic 腿忽然多亏了一大笔"的假象）。
pub const LEG_LIQUIDATION: &str = "__(liquidation)";

/// 未声明腿的份额桶（**只在内部记账用**，不写进 `trades.leg` —— 那一列 NULL = 未声明）。
///
/// 为什么要它：腿账本必须与净持仓**逐笔对得上**（否则"只减这条腿"的分母就是错的）。
/// 一次 run 里若既有带 `leg` 的决策、又有不带的老决策，后者开出的份额必须有归属，
/// 否则 `Σ腿 ≠ 净持仓`。它在 `trades` 里不可见（NULL），只在内部把账**记平**。
pub const LEG_UNATTRIBUTED: &str = "__(unattributed)";

/// **腿账本**：`symbol → leg → 份额（币数量）`。
///
/// 只有份额（size），**不存保证金/入场价**：那两项的"按腿摊"是新口径
/// （保证金按份额摊还是按各腿自己的杠杆算、部分强平怎么摊），需要单独拍板
/// ⇒ 本层不发明口径，state 的 `positions` 仍按**标的净持仓**落（缺陷单判据③
/// 明写"positions/trades **至少一侧**带 leg"，本次落在 trades 这一侧）。
#[derive(Debug, Clone, Default)]
pub struct LegBook {
    legs: BTreeMap<String, BTreeMap<String, f64>>,
    /// **是否启用**（2026-11-08 修的真回归）：只有决策里**真的出现过 `leg`** 才启用。
    ///
    /// 🔴 为什么必须有这个开关：本结构原先**无条件**逐笔记账 + 对账，于是"没有 leg 列"的
    /// 老 run 也会被记账 —— 而老 run 里有本账本没建模齐全的路径（跨段账户快照、反手、
    /// 部分强平链…），一旦对不上就 fail-closed 把**缺省路径打红**（实测：r5c 长窗两遍
    /// `ETHUSDT 105076.769 ≠ 77800.736` rc=3，而同样命令在引入腿账本前 rc=0）。
    /// ⇒ 没有腿标签的 run 里，本账本**必须是纯惰性**：不写、不查、不可能影响任何结果
    /// （这是"缺省逐字节不变"的结构保证，不是靠自觉）。
    enabled: bool,
}

impl LegBook {
    /// 按"本 run 是否出现过腿标签"构造（`false` ⇒ 惰性，全部方法 no-op）。
    pub fn new(enabled: bool) -> Self {
        Self {
            legs: BTreeMap::new(),
            enabled,
        }
    }

    /// 本 run 是否启用腿账本（**测试与诊断用**；生产路径不需要它）。
    #[cfg(test)]
    pub fn is_enabled(&self) -> bool {
        self.enabled
    }

    /// 该标的该腿的份额（没有这条腿 ⇒ 0.0）。**返回 0 与"没有这条腿"要能区分** ——
    /// 调用方用 [`Self::has_leg`] 判"这条腿是否存在过"。
    pub fn size_of(&self, symbol: &str, leg: &str) -> f64 {
        self.legs
            .get(symbol)
            .and_then(|m| m.get(leg))
            .copied()
            .unwrap_or(0.0)
    }

    /// 该标的是否有这条腿的**记录**（哪怕份额已经减到 0）。
    pub fn has_leg(&self, symbol: &str, leg: &str) -> bool {
        self.legs.get(symbol).is_some_and(|m| m.contains_key(leg))
    }

    /// 该标的全部腿（测试/诊断用；`None` = 该标的没有任何腿记录）。
    #[cfg(test)]
    pub fn legs_of(&self, symbol: &str) -> Option<&BTreeMap<String, f64>> {
        self.legs.get(symbol)
    }

    /// 该标的的腿标签清单（**拒单文案用**：喂错腿归属时把"到底有哪些腿"告诉调用侧，
    /// 免得只能靠猜 —— 与 `max-positions`/`leverage` 那些文案同一条纪律）。
    pub fn legs_list(&self, symbol: &str) -> Vec<&str> {
        self.legs
            .get(symbol)
            .map(|m| m.keys().map(String::as_str).collect())
            .unwrap_or_default()
    }

    /// 该标的的腿份额合计（对账用）。
    pub fn total_of(&self, symbol: &str) -> f64 {
        self.legs
            .get(symbol)
            .map(|m| m.values().sum())
            .unwrap_or(0.0)
    }

    fn add(&mut self, symbol: &str, leg: &str, qty: f64) {
        let e = self
            .legs
            .entry(symbol.to_string())
            .or_default()
            .entry(leg.to_string())
            .or_insert(0.0);
        *e += qty;
    }

    /// 按**份额等比例**削减该标的的全部腿（净减仓 / 部分强平用）。
    ///
    /// 为什么是等比例：决策没有指名腿 ⇒ 引擎只知道"净仓少了 qty"，**没有依据**把这一刀
    /// 判给某条腿。等比例是唯一不引入新信息的划分，且保证 `Σ腿 == 净持仓`。
    /// ⚠️ 这条路径**就是老语义**（打净持仓），本结构只是把账记平、不改变任何成交。
    fn reduce_proportional(&mut self, symbol: &str, qty: f64) {
        let Some(map) = self.legs.get_mut(symbol) else {
            return;
        };
        let total: f64 = map.values().sum();
        // ⚠️ 写成 `!is_finite() || <= 0` 而不是 `!(total > 0.0)`：语义相同（NaN 一律
        // 走进这里返回），但 clippy 的 `neg_cmp_op_on_partial_ord` 明确要求可读写法。
        if !total.is_finite() || total <= 0.0 {
            return;
        }
        let ratio = (qty / total).min(1.0);
        for v in map.values_mut() {
            *v -= *v * ratio;
            if v.abs() < 1e-12 {
                *v = 0.0;
            }
        }
    }

    /// 一笔成交落到账本上。`declared` = 决策声明的腿（`None` ⇒ 记进 [`LEG_UNATTRIBUTED`]）。
    ///
    /// 分派（与 `PfCrypto` 的流水语义一一对应）：
    /// * `open` / `increase` ⇒ 该腿 `+= size`（`declared=None` ⇒ 未声明桶）
    /// * `reduce` ⇒ 指名腿就减该腿；没指名就等比例摊（见 [`Self::reduce_proportional`]）
    /// * `close`（整仓平掉）⇒ 该标的的腿全部删除（仓位已经不存在了）
    pub fn apply(&mut self, trade: &Value, declared: Option<&str>) -> Result<(), String> {
        if !self.enabled {
            return Ok(()); // 惰性：没有腿标签的 run 不记账（缺省路径零影响）
        }
        let sym = trade.get("symbol").and_then(Value::as_str).unwrap_or("");
        let action = trade.get("action").and_then(Value::as_str).unwrap_or("");
        let size = trade.get("size").and_then(Value::as_f64).unwrap_or(0.0);
        if sym.is_empty() {
            return Err(format!(
                "内部一致性: 腿账本收到没有 symbol 的流水（{trade}）"
            ));
        }
        match action {
            "open" | "increase" => {
                self.add(sym, declared.unwrap_or(LEG_UNATTRIBUTED), size);
            }
            "reduce" => match declared {
                Some(leg) => {
                    let cur = self.size_of(sym, leg);
                    if size > cur + 1e-9 * cur.abs().max(1.0) {
                        return Err(format!(
                            "内部一致性: 腿 `{leg}`（{sym}）份额 {cur} 不足以减 {size} —— \
                             腿账本与成交不一致（这是引擎 bug，不是策略问题）"
                        ));
                    }
                    self.add(sym, leg, -size);
                }
                None => self.reduce_proportional(sym, size),
            },
            "close" => {
                // 整仓平掉（含腿份额全部归零）⇒ 该标的的腿记录整体删除
                self.legs.remove(sym);
            }
            other => {
                return Err(format!(
                    "内部一致性: 腿账本收到未知 action `{other}`（{sym}）"
                ));
            }
        }
        Ok(())
    }

    /// **强平**落到账本上（伪腿口径，老板 2026-11-08 拍板）。
    ///
    /// 与 [`Self::apply`] 的区别只在"整笔"这一支：强平流水的 `action` 也是 `close`，
    /// 但**它必须走这里**才符合"强平记伪腿、不摊进真实腿"的口径 —— 真实腿的份额确实
    /// 被交易所平掉了（⇒ 全部抹掉），但**成交只挂伪腿**，不往任何真实腿的盈亏里摊。
    pub fn apply_liquidation(&mut self, trade: &Value) -> Result<(), String> {
        if !self.enabled {
            return Ok(()); // 惰性（同上）
        }
        let sym = trade.get("symbol").and_then(Value::as_str).unwrap_or("");
        let action = trade.get("action").and_then(Value::as_str).unwrap_or("");
        let size = trade.get("size").and_then(Value::as_f64).unwrap_or(0.0);
        if sym.is_empty() {
            return Err("内部一致性: 腿账本收到没有 symbol 的强平流水".into());
        }
        match action {
            "close" => {
                self.legs.remove(sym);
            }
            "reduce" => {
                // 部分强平：份额真的被削掉了 ⇒ 等比例摊到各腿（盈亏仍记在伪腿上）
                self.reduce_proportional(sym, size);
            }
            other => {
                return Err(format!(
                    "内部一致性: 腿账本收到未知 action `{other}` 的强平流水（{sym}）"
                ));
            }
        }
        Ok(())
    }

    /// **对账**：`Σ腿 == 净持仓`（否则 fail-closed）。
    ///
    /// 容差 `1e-9 × max(1, |net|)`：两侧都是 6 位小数的量级，浮点累加顺序不同只会差
    /// 1e-12 级；真出现大偏差就是账本错了（腿被漏记/重复减），**必须当场停**，
    /// 否则"只减这条腿"的分母已经错了，产物却看着正常 —— 那正是本缺陷要消灭的失效形态。
    pub fn check_invariant(&self, symbol: &str, net: f64) -> Result<(), String> {
        if !self.enabled {
            return Ok(()); // 惰性：不启用就不对账（否则"没建模的路径"会把缺省 run 打红）
        }
        let sum = self.total_of(symbol);
        let tol = 1e-9 * net.abs().max(1.0);
        if (sum - net).abs() > tol {
            return Err(format!(
                "内部一致性: {symbol} 的腿份额合计 {sum} ≠ 账本净持仓 {net}（容差 {tol}）—— \
                 腿账本与持仓账本已经不一致，按腿减仓的分母不再可信，拒绝继续"
            ));
        }
        Ok(())
    }
}

/// 成交落账 + **立即对账**（净持仓取账本当前值）—— 引擎里每笔成交都走这一处。
///
/// 对账失败的错误**必须以 `内部一致性:` 开头**：`BarExec::run` 据此把它当**硬错误**
/// 上抛（而不是塞进 `rejects` 当"策略问题"）—— 见该函数里的分派。
fn apply_leg_trade(
    pf: &PfCrypto,
    legs: &mut LegBook,
    trade: &Value,
    declared: Option<&str>,
) -> Result<(), String> {
    legs.apply(trade, declared)?;
    let sym = trade.get("symbol").and_then(Value::as_str).unwrap_or("");
    let net = pf.positions.get(sym).map(|p| p.size).unwrap_or(0.0);
    legs.check_invariant(sym, net)
}

/// 单条决策的执行（目标方向协议）
///
/// `fill = Some(..)` 表示成交价与费率类由**订单模型**给出（契约 v10：限价单/条件单/挂单成交）；
/// `None` = 市价单缺省路径（成交价按 `fill_mode` 取 `exec_open`/`exec_close`，
/// 费率走账本原口径）—— 与引入契约 v10 之前**逐位相同**。
#[allow(clippy::too_many_arguments)]
fn execute(
    pf: &mut PfCrypto,
    d: &Decision,
    bar: &Bar,
    cfg: &CryptoCfg,
    marks: &mut BTreeMap<String, f64>,
    rules: &mut RulesCtx,
    legs: &mut LegBook,
    // 🔴 W81 F1：**决策时刻权益**（`next_open` 时由调用方给；None ⇒ 用当刻 `pf.equity(marks)`）。
    sizing_eq: Option<f64>,
    fill: Option<FillPx>,
) -> Result<Option<CryptoTrade>, String> {
    let code = d.ts_code.as_str();
    // 撮合视图价（`exec_*` = 有 raw 列用 raw，否则回退信号价）—— 加密无复权，
    // 两者本应相同；走 `exec_*` 是为了让"误喂了一份带 raw 列的 A 股式快照"也不会混价。
    //
    // 🔴 **`Close` 必须取当根收盘**（2026-10-02 修的真 bug）：原先只把 `NextClose` 单列，
    // `Close` 落进 `_` 兜底 → 取**当根开盘**。而信号用的是当根 `close`（见 `Bar::close` 的
    // 信号语义），决策时刻也标在该 bar 上 ⇒ **拿收盘信息去成交开盘价 = 一根 bar 的前视**。
    // 对照 A 股 `engine.rs:342`：`FillMode::Close => bar.exec_close()`。
    // 实测影响（同策略 2 年）：缺省 close 下 +2749%（夏普 6.83），改 next_open 后 −38%（−0.80）。
    //
    // 契约 v10：订单模型给了显式成交价时**以它为准**（并带上费率类），否则走 `fill_mode`。
    let (price, class) = match fill {
        Some(f) => (f.px, f.class),
        None => (
            match cfg.fill_mode {
                FillMode::Close | FillMode::NextClose => bar.exec_close(),
                FillMode::NextOpen => bar.exec_open(),
            },
            FillClass::Taker, // 市价单 = 吃单（与旧口径一致：吃滑点 + taker 费率）
        ),
    };
    marks.insert(code.to_string(), bar.close);
    let want_long = d.action == "buy";
    let held = pf.positions.get(code).cloned();

    // --- `reduce_only`（契约 v4，2026-10-03 review C-2）：只允许「平掉反向持仓」---
    //
    // 🔴 背景：两遍管线的 manage 读的是**冻结参考态**（pipeline 首轮后冻结 `ref_state`），
    //    而引擎从初始状态重放 ⇒ 参考态方向与终跑实时方向**可能分叉**。加密是目标方向协议
    //    （`buy` 空仓=开多 / 持多=加多），于是「参考态持空 ⇒ 发 buy 平空」这条决策在终跑
    //    会变成**开多/加多**，且没有任何告警 —— 实测终跑 125 笔成交全是 buy、0 笔平仓，
    //    仓位比参考态放大 8~11 倍。
    //    有了这层守门，陈旧/重复的平仓单被**拒单**（进 rejects、可观测），而不是反向建仓。
    if d.reduce_only {
        match &held {
            // 反向持仓 → 落到下面的平仓路径，放行
            Some(p) if (p.direction > 0) != want_long => {}
            Some(_) => {
                return Err(
                    "reduce_only：当前已持同向仓位 —— 该决策的本意是平仓，拒单（不反向加仓）"
                        .into(),
                );
            }
            None => {
                return Err("reduce_only：当前空仓 —— 该决策的本意是平仓，拒单（不开新仓）".into());
            }
        }
    }

    // --- 反向持仓 → 平掉（目标方向协议）---
    if let Some(p) = &held
        && (p.direction > 0) != want_long
    {
        // 契约 v7（2026-10-22 / DEF-20261022-03 ③）：`close_frac` = **部分平仓比例**。
        // 缺列/NULL ⇒ `None` ⇒ 全平 —— 这是引入该列**之前**本分支的全部语义，
        // 故旧决策文件与既有 run 的行为**逐字节不变**（回归见 `close_frac_*` 用例）。
        // `close_frac >= 1` 时同样走 `None`（全平）：避免 `round_size(1.0×size)` 把数量
        // 舍掉 1e-6 后留下"残渣仓"（`pf.close` 只在 ratio≈1 时才删仓）。
        //
        // 🔴 **契约 v8（2026-11-08 / DEF-20261108-03）：平仓行带 `leg` 时打在"腿"上，不是净持仓。**
        //    不给 `leg` ⇒ 完全走下面的旧路径（净持仓 × f）。给 `leg` ⇒
        //    `qty = 该腿份额 × f`（不给 f = 整条腿平掉）⇒ **其它腿的份额一位都不动**
        //    （这正是"只减恐慌腿、不误伤杠杆腿"）。
        //
        // 🔴🔴 **`leg` 的语义必须按行类型区分（DEF-20261108-07 修的真缺陷，2026-11-08）**：
        //    `leg` 有**两种**含义 ——
        //      · **归属声明**（开仓行：这笔仓属于哪条腿）⇒ 只影响记账/归因，**不得改变执行**；
        //      · **平仓目标**（平仓/减仓行：平哪条腿）⇒ 才是"只减那条腿"。
        //    病灶：原实现只要 `d.leg.is_some()` 就按腿平 —— 于是**开仓行**（`sig:open`，
        //    `reduce_only=False`、无 `close_frac`）落在**持反向仓**的标的上时，本该"平净持仓"，
        //    却被当成"平那条腿"；腿名对不上（开仓腿 ≠ 现持仓的腿）⇒ **拒单**。
        //    实测（生产模式六组对照）：四腿全贴 leg ⇒ **−103 成交 / +107 拒单 / −1283pp**；
        //    只给 panic 贴 ⇒ −56 / +57 / **+274.79pp**。贴个标签就改变执行 = 静默语义混淆。
        //    ⇒ 判据：`reduce_only=True` **或** 带 `close_frac` 才是"平仓/减仓行"；
        //    只有它们把 `leg` 当平仓目标；开仓行上的 `leg` 一律**只作归属声明**（本分支走旧路径）。
        let is_close_row = d.reduce_only || d.close_frac.is_some();
        let leg = if is_close_row { d.leg.as_deref() } else { None };
        let part = match (leg, d.close_frac) {
            // ---------- 旧路径（无 leg）：净持仓口径，逐字节不变 ----------
            (None, None) => None,
            (None, Some(f)) => {
                if !(0.0 < f && f <= 1.0) {
                    return Err(format!("close_frac 非法（须在 (0,1]，实际 {f}）"));
                }
                if f >= 1.0 { None } else { Some(p.size * f) }
            }
            // ---------- 腿路径（契约 v8）：只动指定腿的份额 ----------
            (Some(l), f_opt) => {
                // 这笔决策若还给了 `qty`，语义就不唯一（按数量减 vs 按腿比例减）——
                // fail-closed 拒单，不静默挑一个（挑错就是"看着执行了、其实减错份额"）。
                if d.qty.is_some() {
                    return Err(format!(
                        "leg=`{l}` 的平仓决策不接受 `qty`（按腿减仓的口径是「该腿份额 × close_frac」）—— \
                         要按数量减请自己折算成比例，或去掉 leg 走净持仓口径"
                    ));
                }
                let base = legs.size_of(code, l);
                if !legs.has_leg(code, l) {
                    return Err(format!(
                        "leg=`{l}` 在 {code} 的腿账本里**不存在**（当前腿：{:?}）—— \
                         腿归属喂错时拒绝执行（不静默回落到净持仓口径）",
                        legs.legs_list(code)
                    ));
                }
                if !base.is_finite() || base <= 0.0 {
                    return Err(format!(
                        "leg=`{l}`（{code}）的份额已经是 {base} —— 无可减之物（重复减仓？）"
                    ));
                }
                let qty = match f_opt {
                    None => base,
                    Some(f) => {
                        if !(0.0 < f && f <= 1.0) {
                            return Err(format!(
                                "close_frac 非法（须在 (0,1]，实际 {f}；leg=`{l}` 时它表示该腿份额的比例）"
                            ));
                        }
                        if f >= 1.0 { base } else { base * f }
                    }
                };
                // 腿份额 ≤ 净持仓恒成立（对账保证）⇒ 只有"整仓就这一条腿"时才会走到 None
                if qty >= p.size { None } else { Some(qty) }
            }
        };
        // 🔴 W81 F2：平/减仓数量按该标的 `stepSize` **向下取整**（与实盘 `executor.quantize_qty`
        //    同式）。只作用于**部分平仓**（`Some(q)`，`close_frac<1`）——`None` = 全平
        //    （`pf.close` 用整仓 `p.size`，它本身已在格点上）。没有过滤器表 ⇒ 恒等（行为不变）。
        //    旧口径（W81 前）只 `round_size`(6 位) ⇒ 持仓会变成非 step 格点（实测 251/257 笔 trim）。
        let part = part.map(|q| floor_size_to_step(code, q, rules));
        // 契约 v10：订单模型给了显式成交（限价/条件单/挂单）⇒ 按**那一笔的费率类**平仓
        //（`Taker` = 吃滑点 + taker 费率；`Maker` = 不吃滑点 + maker 费率）；
        // 市价单（`fill=None`）仍走账本全局 `exit_fill` ⇒ 旧行为逐位不变。
        let tr = match fill {
            None => pf.close(code, price, part, &bar.time)?,
            Some(f) => pf.close_with(
                code,
                price,
                part,
                &bar.time,
                if f.class.is_taker() {
                    sim_core::crypto::ExitFill::Taker
                } else {
                    sim_core::crypto::ExitFill::MakerNoSlip
                },
            )?,
        };
        // 成交落腿账本 + **立即对净持仓对账**（不一致 ⇒ 内部错误上抛，不静默）
        apply_leg_trade(pf, legs, &tr, leg)?;
        return Ok(Some(trade_from_value(
            &tr, &bar.date, &bar.time, &d.time, leg,
        )));
    }

    // `close_frac` 只对**平仓路径**有意义（见 `input::Decision::close_frac`）：能走到这里
    // 说明这条决策不平仓（空仓 / 同向加仓）⇒ **fail-closed 拒单**，不静默忽略
    // （忽略的后果是"缩仓"被执行成"加仓"，方向相反的静默错误）。
    if let Some(f) = d.close_frac {
        return Err(format!(
            "close_frac={f} 只用于平仓决策，但当前{} —— 拒单（不静默忽略、也不改判为加仓）",
            if held.is_none() {
                "空仓"
            } else {
                "已持同向仓位"
            }
        ));
    }

    // --- 同向或空仓 → 开/加 ---
    let direction: i32 = if want_long { 1 } else { -1 };
    // **每笔杠杆**（契约 v7 / DEF-20261022-03 ②）：决策带 `leverage` 就用它，
    // 缺列/NULL ⇒ 回落全局 `--leverage`（`cfg.leverage`）—— 缺列时与改动前逐字节一致。
    let lev = d.leverage.unwrap_or(cfg.leverage);
    // 拒单文案里的来源标记：只在**决策给了杠杆**时追加（全局路径的文案与改动前逐字相同）
    let lev_src = if d.leverage.is_some() {
        "（来自决策 leverage 列）"
    } else {
        ""
    };
    // 🔴 **杠杆上下界 fail-closed**（2026-10-04 实盘保真轮）：原先只校验"正的有限数"
    // （main.rs），实测 `--leverage 0.5` 与 `--leverage 1000` 都 rc=0 照跑 ——
    // 而实盘下不出这两种单（Binance USDT-M 天花板 125x，且逐标的更低）。
    // 静默接受非法杠杆 = 回测数字来自一个下不出去的配置。
    if !(lev.is_finite() && lev >= 1.0) {
        return Err(format!(
            "杠杆非法：{lev}{lev_src}（实盘最低 1x，<1 无意义）"
        ));
    }
    if lev > rules::MAX_LEVERAGE {
        return Err(format!(
            "杠杆超上限：{lev}x{lev_src} > 交易所天花板 {}x（逐标的真实上限更低，见 leverageBracket）",
            rules::MAX_LEVERAGE
        ));
    }
    // 尺寸（定仓）分派。**引擎只管"最后买多少"——和交易所一样收「标的 + 数量」。**
    // 三条入口是同一件事的三种说法，全部归一到"数量"后走同一条执行路径：
    //
    // | 策略写的 | 引擎换算（用**成交价**，只有引擎知道） | 结果 |
    // |:--|:--|:--|
    // | `qty` | 直接用 | 数量 |
    // | `frac` + `leverage` | 保证金 = **权益 × frac**；名义 = 保证金 × 杠杆；数量 = 名义 ÷ 成交价 | 数量 |
    // | `weight` | 名义 = 权益 × weight；数量 = 名义 ÷ 成交价 | 数量 |
    //
    // 🔴 **老板 2026-11-02 裁决**：
    // ① 策略层用「保证金 + 杠杆」表达（= `frac` + `leverage`），**引擎不动接受面**（多种说法照收）；
    // ② `frac` 的基数是**账户权益**（不是可用现金）——旧行为"越买越少"已改；
    // ③ 资金不够由账本拒单（`保证金不足`），**不许缩量**。
    // 多列同时给只在本处按 `qty > weight > frac` 取值并计数（`sizing_conflicts_n`），
    // 「多列就报错」由**策略层**负责（引擎不受影响）。
    // 🔴 槽位闸必须排在**定仓分派之前**：分派对 frac/默认分支会**直接执行**（走目标保证金路径），
    //    放到分派之后 = 带 frac 的新仓绕过 --max-positions（2026-11-02 实测：两个标的都开了）。
    if cfg.max_positions > 0 && held.is_none() && pf.positions.len() >= cfg.max_positions {
        return Err(format!("仓位已满（max-positions={}）", cfg.max_positions));
    }

    let (margin_budget, explicit_qty) = match (d.qty, d.weight, d.frac) {
        (Some(n), _, _) => {
            if n <= 0 {
                return Err(format!("qty 非法（须为正整数，实际 {n}）"));
            }
            (0.0, Some(n as f64))
        }
        (None, Some(_), _) => (0.0, None),
        (None, None, Some(f)) => {
            if !(0.0..=1.0).contains(&f) {
                return Err(format!("frac 非法（须在 [0,1]，实际 {f}）"));
            }
            // 🔴 **`frac` = 目标保证金占权益**（老板 2026-11-02 裁决 B，语义变更）：
            //    目标保证金 = 权益 × frac；**目标名义 = 目标保证金 × 杠杆**。
            //    这是「目标」语义（每根 bar 调整到目标），不是"这一笔投多少"——
            //    后者遇到"信号持续期间反复发开仓"的调度层会**复利滚动加仓**
            //    （2026-11-02 实测：R4 每腿 10% 保证金 + 2x ⇒ ORDIUSDT 名义滚到 211 万，
            //     越过 MMR 档位表上限 200 万 ⇒ 引擎 fail-closed 拒算）。
            //    等价写法：`w_eff = frac × 杠杆`（目标名义 = 权益 × w_eff），
            //    于是它和 `weight` 共用同一条目标组合路径（减/平/再平衡/deadband 全部复用）。
            let eq = sizing_eq.unwrap_or_else(|| pf.equity(marks));
            if !(eq.is_finite() && eq > 0.0) {
                return Err(format!("净值非正（{eq}）⇒ 无法按「权益 × frac」定仓"));
            }
            let w_eff = f * lev;
            return open_by_weight(
                pf,
                code,
                direction,
                bar,
                price,
                w_eff,
                lev,
                cfg,
                marks,
                sizing_eq,
                rules,
                &d.time,
                true,
                legs,
                d.leg.as_deref(),
                class,
            );
        }
        (None, None, None) => {
            // 没给定仓列 ⇒ 按默认系数（同样是**目标保证金**口径，与 frac 同一条语义）
            let eq = sizing_eq.unwrap_or_else(|| pf.equity(marks));
            if !(eq.is_finite() && eq > 0.0) {
                return Err(format!("净值非正（{eq}）⇒ 无法按「权益 × 默认系数」定仓"));
            }
            let w_eff = cfg.size_fraction * lev;
            return open_by_weight(
                pf,
                code,
                direction,
                bar,
                price,
                w_eff,
                lev,
                cfg,
                marks,
                sizing_eq,
                rules,
                &d.time,
                true,
                legs,
                d.leg.as_deref(),
                class,
            );
        }
    };
    // 仓位上限：加仓不占新槽（与 A 股同语义）
    //
    // 🔴 **必须放在 `explicit_qty` 分支之前**（2026-10-02 全项目审查 CE-05 修）：
    // 原先 `if let Some(n) = explicit_qty { ... return }` 在前面 ⇒ **带 `qty` 的决策
    // 完全绕过 `--max-positions`**，而带 `frac`/缺省的决策受约束 —— 同一个参数
    // 对两类决策一个生效一个不生效，且没有任何提示。
    // （`weight` 走的是"开/加"同一条路 ⇒ 同样受它约束，见下面的分派顺序。）
    // ---------- 定仓分派（2026-11-02 口径统一 P2：**qty > weight > frac**）----------
    //
    // 🔴 顺序即语义：显式数量最具体，必须排在 `weight` 之前。改动前这里是
    //    「weight 先、qty 后」，与 A 股相反；同一份决策跨域复用会静默换仓位。
    //    判据：`sizing_priority_is_qty_over_weight_and_conflicts_are_counted`
    //    （同给 qty=1 与 weight=0.5 ⇒ 必须只买 1 个；若 size≈500 说明顺序又反了）。
    if let Some(n) = explicit_qty {
        // P1-2：显式数量也要过交易所过滤器（step 取整 / minQty / minNotional）
        // 与 P0-2 杠杆档位 —— 否则"我直接给数量"这条路径会绕过全部实盘约束。
        let (n2, px2) = apply_order_rules(code, direction, lev, n, price, rules)?;
        // 账户级闸（P3）：单笔路径也要过（否则直接给数量的单绕过总敞口/保证金上限）
        let notional2 = n2 * px2;
        check_book_caps(pf, marks, sizing_eq, cfg, notional2, notional2 / lev)?;
        let tr = pf.open_at(code, direction, px2, n2, &bar.time, Some(lev), class)?;
        // 契约 v8：开/加仓也要落腿账本（否则"这条腿现在有多少"永远算不出来）
        apply_leg_trade(pf, legs, &tr, d.leg.as_deref())?;
        return Ok(Some(trade_from_value(
            &tr,
            &bar.date,
            &bar.time,
            &d.time,
            d.leg.as_deref(),
        )));
    }
    // ---------- 目标权重协议（契约 v7，2026-10-22 / DEF-20261022-02）----------
    // 放在 `qty` 之后、`frac` 之前（2026-11-02 口径统一 P2 的顺序）。
    if let Some(w) = d.weight {
        return open_by_weight(
            pf,
            code,
            direction,
            bar,
            price,
            w,
            lev,
            cfg,
            marks,
            sizing_eq,
            rules,
            &d.time,
            false,
            legs,
            d.leg.as_deref(),
            class,
        );
    }
    // 保证金 → 数量：size = margin × leverage / **成交价**
    //
    // 🔴 **必须用"滑点后"的成交价**（2026-10-04 实盘保真轮修的真 bug）：账本 `open()`
    // 内部按 `apply_slippage` 算 `eff` 并以 `size × eff / leverage` 收保证金，而这里
    // 原先用**未滑点**的 `price` 反解 size ⇒ 两者不同源：
    //   · 多头开仓滑点抬价 ⇒ 实收保证金 > 预算 ⇒ `frac=1.0` 时**被拒**；
    //   · 空头开仓滑点压价 ⇒ 实收保证金 < 预算 ⇒ `frac=1.0` 时**成交**。
    // 实测（Lane 1）：同一 `frac=1.0` 多单被拒、空单成交 —— 一个"满仓"参数在
    // 两个方向上表现不同，且没有任何提示。用成交价反解后两向对称、保证金恰等于预算。
    //
    // 契约 v10：`class == Maker`（限价被动成交/挂单成交）时**不吃滑点** ⇒ 反解必须用 `price`，
    // 否则预算与账本实收不一致（同上一条的坑，只是触发条件从"方向"变成"费率类"）。
    let fill_ref = if class.is_taker() {
        rules::apply_slippage(price, direction, cfg.slippage)
    } else {
        price
    };
    let size = if fill_ref > 0.0 {
        margin_budget * lev / fill_ref
    } else {
        0.0
    };
    let size = rules::round_size(size);
    if !(size.is_finite() && size > 0.0) {
        return Err(format!(
            "资金不足：权益 × 系数（{}）不足最小下单量（价格 {}）",
            group_fixed(margin_budget, 2),
            price
        ));
    }
    let tr = {
        let (size2, px2) = apply_order_rules(code, direction, lev, size, price, rules)?;
        let notional2 = size2 * px2;
        check_book_caps(pf, marks, sizing_eq, cfg, notional2, notional2 / lev)?;
        pf.open_at(code, direction, px2, size2, &bar.time, Some(lev), class)?
    };
    apply_leg_trade(pf, legs, &tr, d.leg.as_deref())?;
    Ok(Some(trade_from_value(
        &tr,
        &bar.date,
        &bar.time,
        &d.time,
        d.leg.as_deref(),
    )))
}

/// **目标权重**协议的定仓与开仓（契约 v7，2026-10-22 / 缺陷单 DEF-20261022-02）。
///
/// 语义与 A 股主引擎 `engine.rs`（契约 v6 / P4，L711-743）**一致**：本次买入/卖空让该标的的
/// **市值（名义额）**达到 `权益 × weight`，本次下单的名义额 = `权益×weight − 同向持仓市值`。
/// 与 `frac` 的差别：分母是**权益**（不是可用现金）、且是**目标值**（不是增量）⇒
/// 「K 只等权」可直接写 `weight = 1/K`，不会出现"逐笔顺序扣减 ⇒ 权重几何递减"
/// （A 股实测：8 只组合 top1 权重 0.80、结果对 prio 从 −12% 摆到 +107%）。
///
/// 🔴 **加密特有：`weight` 是名义额占权益的比例，不是保证金比例。**
///    `margin = 名义 / 杠杆` ⇒ 「目标权重（敞口）」与「每笔杠杆（保证金效率）」**正交**：
///    同一份 weight 在 2x 下敞口不变、只省保证金（若按保证金定 weight，改杠杆就会悄悄改敞口，
///    而"分侧杠杆"的本意恰好是"不改仓位、只改保证金效率"，见 DEF-20261022-03 §4.2）。
///
/// 边界（**逐条 fail-closed，与 A 股同款、不静默兜底**）：
/// * `weight ∉ [0,1]` ⇒ 拒单（不按 0.95 之类兜底）；
/// * `weight_rebalance=false`（缺省）时目标已满足（Δ≤0）⇒ **拒单**并给 target/现有市值
///   （A 股同文案）—— 这是契约 v7 的已发布行为，**逐字保留**；
/// * `weight_rebalance=true` 时 Δ≤0 走减仓/不动手，见下表；
/// * Δ 小到 `round_size` 后为 0 ⇒ 补买支拒单（不按最小下单量凑单）。
///
/// ## 双向（DEF-20261022-18，2026-10-23，**opt-in**）
///
/// | 条件 | 行为 | 返回 |
/// |:--|:--|:--|
/// | `Δ > 0` | 补买（开/加），数量 = `Δ / 成交价` | `Ok(Some(trade))` |
/// | `Δ < 0` 且 `|Δ|/权益 > rebalance_tol` | **减仓**（`pf.close`，部分平仓；`|Δ|` 超过现有市值则全平） | `Ok(Some(trade))` |
/// | `|Δ|/权益 ≤ rebalance_tol`（含 Δ=0） | **不动手**（不是拒单） | `Ok(None)` |
///
/// 🔴 为什么"目标已满足"必须返回 `Ok(None)` 而不是 `Err`：日频目标权重的绝大多数决策日都是
/// "已满足"（权益漂移使目标每天微变），若进 `rejects` 会把真正的拒单淹掉
/// （实测口径：2 年 × 20 持仓的 run 会多出上千条）。`Ok(None)` 计入 `rebalance_noop_n`。
///
/// 减仓用的价与 `cur` 同口径（本根收盘/开盘的撮合视图价，见 `execute` 的 `price`）——
/// 不另取滑点后价，否则"减到目标"会系统性多减/少减（滑点已由 `pf.close` 计进现金流）。
/// **账户级敞口 / 保证金闸**（2026-11-02 交易口径统一 P3）。
///
/// ## 为什么要有它（老板 2026-11-02 令：回测与实盘用同一套约束）
///
/// 实盘 `apps/live_crypto/risk.py` 有 `max_gross_ratio`（总名义 ÷ 下单基数），
/// 而**回测引擎此前一条账户级约束都没有**（`grep max_gross` 在 `crates/` + `apps/strategy_rs/`
/// 0 命中）⇒ 回测能跑出"实盘首单就被拒"的组合（R1B 峰值名义 1.35 那次翻车即此类）。
///
/// ## 口径（与实盘同轴，取自 [`BookSeries`] 的同一组定义）
///
/// | 闸 | 判据 | 分母 |
/// |:--|:--|:--|
/// | `max_gross_ratio` | `(Σ现有名义 + 本次名义) / 权益 ≤ 上限` | 当根 `pf.equity(&marks)` |
/// | `max_margin_ratio` | `(Σ现有保证金 + 本次保证金) / 权益 ≤ 上限` | 同上 |
///
/// 🔴 **缺省 = `None` = 不拦**（存量 run 行为逐位不变）；显式给 `--max-gross-ratio` 才生效。
/// 阈值由策略/环境声明（实盘生产档 1.60），引擎**不猜**——猜一个数会让历史 run 失去可比性。
fn check_book_caps(
    pf: &PfCrypto,
    marks: &BTreeMap<String, f64>,
    // 🔴 W81 F1：决策时刻权益（`next_open` 时由调用方给；None ⇒ 用当刻 `pf.equity(marks)`）。
    sizing_eq: Option<f64>,
    cfg: &CryptoCfg,
    add_notional: f64,
    add_margin: f64,
) -> Result<(), String> {
    if cfg.max_gross_ratio.is_none() && cfg.max_margin_ratio.is_none() {
        return Ok(());
    }
    // 与定仓同一条权益口径（W81 F1）：`next_open` 用「上一时刻末」的权益，不再是本 bar 收盘。
    let eq = sizing_eq.unwrap_or_else(|| pf.equity(marks));
    if !(eq.is_finite() && eq > 0.0) {
        // 权益不可解释时**不在这里拦**（各定仓路径自己有校验，避免把"算不出"误报成"超限"）
        return Ok(());
    }
    if let Some(cap) = cfg.max_gross_ratio {
        let gross_now: f64 = pf
            .positions
            .iter()
            .map(|(code, p)| {
                let px = marks.get(code).copied().unwrap_or(p.entry_price);
                (p.size * px).abs()
            })
            .sum();
        let after = gross_now + add_notional;
        if after > cap * eq + 1e-9 {
            return Err(format!(
                "R_GROSS 总敞口超限：本笔后 {:.2} > 上限 {:.2}（{cap}×净值 {eq:.2}）",
                after,
                cap * eq
            ));
        }
    }
    if let Some(cap) = cfg.max_margin_ratio {
        let margin_now: f64 = pf.positions.values().map(|p| p.margin).sum();
        let after = margin_now + add_margin;
        if after > cap * eq + 1e-9 {
            return Err(format!(
                "R_MARGIN 保证金占用超限：本笔后 {:.2} > 上限 {:.2}（{cap}×净值 {eq:.2}）",
                after,
                cap * eq
            ));
        }
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
fn open_by_weight(
    pf: &mut PfCrypto,
    code: &str,
    direction: i32,
    bar: &Bar,
    price: f64,
    w: f64,
    lev: f64,
    cfg: &CryptoCfg,
    marks: &BTreeMap<String, f64>,
    // 🔴 W81 F1：**决策时刻权益**（`next_open` 时由调用方给；None ⇒ 用当刻 `pf.equity(marks)`）。
    sizing_eq: Option<f64>,
    rules: &mut RulesCtx,
    decision_time: &str,
    force_target: bool,
    legs: &mut LegBook,
    leg: Option<&str>,
    class: FillClass,
) -> Result<Option<CryptoTrade>, String> {
    // `force_target = true`（frac 路径）：`w` 是**等效权重** `frac × 杠杆`，**允许 > 1**
    // （每仓名义 > 权益正是杠杆的定义）；weight 路径仍只许 [0,1]。
    if !w.is_finite() || w < 0.0 || (!force_target && w > 1.0) {
        return Err(format!("weight 非法（须在 [0,1]，实际 {w}）"));
    }
    // 权益口径（W81 F1，2026-12-29 老板拍板）：**决策时刻权益**。
    //   · `next_open`（默认）：`sizing_eq` = 决策所在时刻**结束**时记下的权益（`eq_by_time`）——
    //     成交价是下一根 bar 的开盘，旧口径却拿**成交 bar 收盘**的 marks 定仓（领先 1 根 bar）。
    //   · 其余 fill_mode（`close`/`next_close`）：`sizing_eq` 为 None ⇒ 用当刻 `pf.equity(marks)`
    //     （成交价与当刻权益同刻，无此偏；行为与改前逐位一致）。
    let eq = sizing_eq.unwrap_or_else(|| pf.equity(marks));
    if !(eq.is_finite() && eq > 0.0) {
        return Err(format!("权益非正（{eq}），无法按 weight 定仓"));
    }
    // 现有**同向**持仓市值（名义额）。反向仓已被 `execute` 的"平旧"分支接走，
    // 故此处只可能是空仓（cur=0）或同向加仓。
    let cur = match pf.positions.get(code) {
        Some(p) if p.direction == direction => p.size * price,
        _ => 0.0,
    };
    // 🔴 **P0-3（2026-10-23 老板追加）：目标名义倍数。**
    //
    // `weight ∈ [0,1]` 是契约 v7 的**已发布边界**（放开它 = 放宽既有护栏，需老板批），
    // 所以"单笔 10x 名义"用**乘法系数**表达而不是放开 weight：
    //     目标名义 = 权益 × weight
    // （2026-11-02 移除 `notional_lev` 后只剩 `eq×w`，与原缺省路径逐位相同）
    // （乘 1.0 是精确操作，无舍入）⇒ 既有 run 读数不变。
    // 杠杆（`lev`）不参与这里：它只决定**保证金占用**（`margin = 名义/lev`），
    // 与"敞口几倍"正交 —— 这正是域内那条"10x 不是收益放大器"的口径。
    let target = eq * w;
    let delta = target - cur;
    if delta > 0.0 {
        // 🔴 **DEF-20261125-01：增仓侧也走死区**（与下方 Δ<0 分支的
        //    `if (-delta) / eq <= cfg.rebalance_tol` 完全对称）。
        //
        //    原实现只在**减仓**侧判容差 ⇒ 只补不减：权益漂移与权重微差被逐 bar 追着补，
        //    产出 3~18 美元级的微调单（实测 increase:reduce = **240:1**，23,894 笔），
        //    其中一半被交易所 `minNotional` 拒掉（31,345 笔），并把
        //    `crypto.exposure.realization` 从 ~0.99 拉低到 ~0.91。
        //    引擎在 `target_portfolio` 段的注释里写明设计意图是"权益漂移引起的小差不动手
        //    （no-op，**不进 rejects**）"—— 增仓这一侧是**漏实现**，不是有意为之。
        //
        //    🔴 **位置不能挪到 `if delta > 0.0` 之外**：Δ≤0 时 `delta/eq` 是负数，
        //    对任何 `rebalance_tol >= 0` 都成立 ⇒ 会把**全部减仓**静默吞成 no-op
        //    （回归用例 `increase_deadband_must_not_eat_reductions` 就是钉这一条）。
        //
        //    `force_target=true`（frac 路径）**不加死区**：那条路径的 `w` 是"必须达到的
        //    等效权重"，少补一点就是仓位不足，与 `weight_rebalance` 的"贴目标"不是一回事。
        //    `rebalance_tol` 缺省 **0.0** ⇒ 对 `delta == 0.0` 之外无影响，
        //    未开 `weight_rebalance` / `target_portfolio` 的既有 run 逐位不变。
        let deadband = if force_target { 0.0 } else { cfg.rebalance_tol };
        if delta / eq <= deadband {
            return Ok(None);
        }
        // 名义额 → 数量：必须用**滑点后**成交价反解（与 frac 分支同源口径 —— 见 `execute`
        // 里"保证金 → 数量"的注释：用未滑点价会让名义额与账本实收不同源）。
        // 契约 v10：`class == Maker`（限价被动成交）时账本不吃滑点 ⇒ 反解也用 `price`。
        let fill_ref = if class.is_taker() {
            rules::apply_slippage(price, direction, cfg.slippage)
        } else {
            price
        };
        let size = if fill_ref > 0.0 {
            rules::round_size(delta / fill_ref)
        } else {
            0.0
        };
        if !(size.is_finite() && size > 0.0) {
            return Err(format!(
                "目标金额不足最小下单量（需补 {delta:.2} 名义额 ÷ 价 {price:.6}）"
            ));
        }
        // P0-2 / P1-2：杠杆档位 + 交易所过滤器（显式给了表才生效）
        let (size2, px2) = apply_order_rules(code, direction, lev, size, price, rules)?;
        // 账户级闸（P3）：组合总敞口 / 保证金占用（与实盘 `max_gross_ratio` 同轴）
        let notional2 = size2 * fill_ref;
        check_book_caps(pf, marks, sizing_eq, cfg, notional2, notional2 / lev)?;
        let tr = pf.open_at(code, direction, px2, size2, &bar.time, Some(lev), class)?;
        // P0-3 回显：**实际**名义 / 保证金 / 等效杠杆（口径 = 账本同款：滑点后价 × 量）
        let notional = size2 * fill_ref;
        rules
            .sizing
            .record(code, &bar.time, notional, notional / lev, eq);
        // 契约 v8：开/加仓落腿账本（同一标的多腿时各记各的桶）
        apply_leg_trade(pf, legs, &tr, leg)?;
        return Ok(Some(trade_from_value(
            &tr,
            &bar.date,
            &bar.time,
            decision_time,
            leg,
        )));
    }
    // ---------- Δ ≤ 0：缺省拒单（契约 v7 已发布行为，逐字保留）----------
    //
    // 🔴 `--target-portfolio`（DEF-20261023-03）把这一格从"拒单"变成"减到目标"：
    //    目标组合模式的**定义**就是"超出目标的减、不足的补"，Δ≤0 拒单等于该模式不成立。
    //    死区仍用 `rebalance_tol`（缺省 0 ⇒ 严格贴合）；`weight_rebalance` 的语义**不变**。
    if !force_target && !cfg.weight_rebalance && !cfg.target_portfolio {
        return Err(format!(
            "目标权重已满足（target {target:.2} ≤ 现有市值 {cur:.2}，weight {w}）"
        ));
    }
    // ---------- 双向模式（opt-in）----------
    let Some(p) = pf.positions.get(code) else {
        // 空仓 + 目标 ≤ 0 ⇒ 无可减之物（不是错，也不是"已满足"的拒单）
        return Ok(None);
    };
    // 死区：|Δ|/权益 小于容忍 ⇒ 不动手（对手是权益漂移，不是目标变化）
    if (-delta) / eq <= cfg.rebalance_tol {
        return Ok(None);
    }
    let qty = if price > 0.0 {
        // 🔴 W81 F2：净减仓数量也按该标的 `stepSize` 向下取整（与实盘 `executor.quantize_qty` 同式）。
        floor_size_to_step(code, rules::round_size((-delta) / price), rules)
    } else {
        0.0
    };
    if !(qty.is_finite() && qty > 0.0) {
        return Ok(None); // 不足 1e-6 个币：减不出东西（拒单会淹掉真问题）
    }
    // 🔴 **本分支的 `leg` 只作归属声明**（DEF-20261108-07）：
    //    这里是**目标权重/再平衡**驱动的净减仓，不是"平哪条腿" —— 决策带 `leg` 时
    //    原先会按腿减、并因"该腿不存在/份额不足"**拒单**，那正是 DEF-20261108-07 的病灶
    //    （贴个标签就改变执行）。⇒ 一律走**净持仓口径**：`part = 净持仓 × 目标差额`，
    //    腿账本按份额等比例摊（`declared=None`）。要"只减某条腿"请用 `leg` + `close_frac`
    //    的平仓决策（`execute` 的反向分支）。
    let _ = leg; // 归属声明在本分支不改变执行（记账由 apply_leg_trade(declared=None) 摊）
    let part = if qty >= p.size { None } else { Some(qty) };
    // 契约 v10：减仓也按本次成交的费率类记（Maker ⇒ 不吃滑点 + maker 费率）
    let tr = match class {
        FillClass::Taker => pf.close_with(
            code,
            price,
            part,
            &bar.time,
            sim_core::crypto::ExitFill::Taker,
        )?,
        FillClass::Maker => pf.close_with(
            code,
            price,
            part,
            &bar.time,
            sim_core::crypto::ExitFill::MakerNoSlip,
        )?,
    };
    apply_leg_trade(pf, legs, &tr, None)?;
    Ok(Some(trade_from_value(
        &tr,
        &bar.date,
        &bar.time,
        decision_time,
        leg,
    )))
}

/// 加密绩效年化因子（365 天；A 股是 244 —— 两者不可混用）
pub fn bars_per_year() -> u32 {
    rules::BARS_PER_YEAR
}

#[cfg(test)]
mod tests {
    use super::*;
    use duckdb::Connection;
    use sim_core::fmt::round_n;

    /// 每个元素是**一行的列值**（如 `'BTCUSDT','2026-10-01 00:00:00',100.0,…`），
    /// 这里逐行加括号拼成 SQL 的 `VALUES (…),(…)` —— 少了括号就是 `VALUES 'a','b'`
    /// 的语法错（首版即如此，被 fixture 的 panic 当场挡下）。
    fn rows(v: &[&str]) -> String {
        v.iter()
            .map(|r| format!("({r})"))
            .collect::<Vec<_>>()
            .join(",")
    }

    /// 造 bars/decisions 两个 parquet（列名与 A 股 fixture 一致；加密侧只用
    /// ts_code/time/open/high/low/close，vol/amount 给 0 占位）
    fn fixture(bars_rows: &[&str], dec_rows: &[&str]) -> (String, String) {
        let dir = std::env::temp_dir().join(format!(
            "adata_crypto_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let bars = dir.join("bars.parquet");
        let dec = dir.join("decisions.parquet");
        let con = Connection::open_in_memory().unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, open, high, low, close, vol, amount)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(bars_rows),
                bars.to_string_lossy().replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(dec_rows),
                dec.to_string_lossy().replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        (
            bars.to_string_lossy().to_string(),
            dec.to_string_lossy().to_string(),
        )
    }

    fn cfg() -> CryptoCfg {
        CryptoCfg {
            capital: 100_000.0,
            size_fraction: 0.5,
            fill_mode: FillMode::NextOpen,
            max_positions: 0,
            leverage: 1.0,
            taker_rate: 0.0005,
            maker_rate: 0.0002,
            slippage: 0.0,
            // ⚠️ 测试基线**刻意保持显式 maker**（不是缺省！）：本 fixture 被几十个用例当作
            // 固定数值基准，改它会连带改那些断言 —— 而 B2 要证明的是**缺省**变了。
            // 缺省由 `sim_core::crypto::crypto::tests::exit_fill_default_is_taker` 钉住。
            exit_fill: rules::ExitFill::Maker,
            liq_fee_rate: 0.0,
            liq_forfeit_margin: false,
            funding_rate: 0.0, // 默认关掉资金费，让价格/费用口径单独可验
            funding: None,
            funding_enabled: false,
            // B4c：测试基线不装周期表（= 旧调用形态，周期恒 8h）
            funding_periods: BTreeMap::new(),
            funding_interval_h: None,
            liquidation_enabled: true,
            maint_tiers: None,
            liq_fee_explicit: false,
            weight_rebalance: false,
            rebalance_tol: 0.0,
            emit_state: None,
            // 杠杆/强平口径加固（2026-10-23）：测试基线也走"关"（= 现行为）
            liq_fee_fallback: rules::LiqFeeFallback::Off,
            liq_partial: false,
            liq_partial_buffer: 0.05,
            max_gross_ratio: None,
            max_margin_ratio: None,
            // DEF-20261109-03：缺省 false = 「保证金 ≥ 维持保证金」校验**开启**
            no_margin_check: false,
            leverage_brackets: None,
            symbol_filters: None,
            // B3（加密域重构 W1）：测试基线也走**新缺省** liqprice；要测 extreme 口径的
            // 用例显式 `c.liq_trigger = rules::LiqTrigger::Extreme`（见 `mk(...)`）
            liq_trigger: rules::LiqTrigger::default(),
            // 缺省 = **正确语义** fill_first（老板 2026-10-24）；旧口径用例显式设
            // `LegacyLiqFirst`（见 `close_uses_open_price_when_fill_first`）
            liq_order: rules::LiqOrder::FillFirst,
            bar_path: BarPath::Off,
            violent_bar_threshold: 0.15,
            // 目标组合重设模式：测试基线也走"关"（= 引入前行为）
            target_portfolio: false,
            // B1（成本来源回显）：测试基线 = 全 Unknown（只记录、不参与计算）
            cost_provenance: CostProvenance::unknown(),
        }
    }

    /// 同 fixture，但决策带 **frac 列**（测"保证金预算 ↔ 数量"的同源口径；2026-10-04 用）。
    fn fixture_frac(bars_rows: &[&str], dec_rows: &[&str]) -> (String, String) {
        let dir = std::env::temp_dir().join(format!(
            "adata_crypto_f_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let bars = dir.join("bars.parquet");
        let dec = dir.join("decisions.parquet");
        let con = Connection::open_in_memory().unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, open, high, low, close, vol, amount)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(bars_rows),
                bars.to_string_lossy().replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action, frac)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(dec_rows),
                dec.to_string_lossy().replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        (
            bars.to_string_lossy().to_string(),
            dec.to_string_lossy().to_string(),
        )
    }

    /// 同 fixture，但决策带 **qty 列**（测显式数量路径；CE-05 用）。
    fn fixture_qty(bars_rows: &[&str], dec_rows: &[&str]) -> (String, String) {
        let dir = std::env::temp_dir().join(format!(
            "adata_crypto_q_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let bars = dir.join("bars.parquet");
        let dec = dir.join("decisions.parquet");
        let con = Connection::open_in_memory().unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, open, high, low, close, vol, amount)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(bars_rows),
                bars.to_string_lossy().replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action, qty)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(dec_rows),
                dec.to_string_lossy().replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        (
            bars.to_string_lossy().to_string(),
            dec.to_string_lossy().to_string(),
        )
    }

    /// **DEF-20261026-20 判据（加密侧，端到端能变红）**：decisions 带契约外列（`stop_loss`）
    /// ⇒ `run()` 必须 `bad_args` 点名；去掉该列 ⇒ 照常成交（反向用例）。
    ///
    /// 加密侧是这场事故的**首发现场**：`crypto_boll_ub_4h.py` 写 `{sl} AS stop_loss`，
    /// 实测把 sl 0.15→0.01→0 三段读数逐位相同（那道止损从未存在）。
    ///
    /// **能变红**：删掉 `engine_crypto::run` 开头那句 `check_decision_contract_columns` ⇒ 红。
    /// 注意与能力列矩阵**互不影响**：`stop_loss` 不在能力列矩阵里，改那张矩阵不会让本用例变色。
    #[test]
    fn unknown_decision_column_is_rejected_and_named() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        // ① 契约外列 ⇒ bad_args 点名
        let (b, d) = fixture_dec_cols(
            &bars,
            "ts_code, time, action, stop_loss",
            &["'BTCUSDT','2026-10-01 00:00:00','buy',0.15"],
        );
        let store = Store::open_ex(&b, &d, None).expect("open");
        let e = run(&store, &cfg()).expect_err("契约外列必须拒跑");
        assert!(e.starts_with("bad_args:"), "{e}");
        assert!(e.contains("stop_loss"), "文案必须点名该列：{e}");
        // 契约 v10（2026-11-25）改了文案：止损的正确写法从"manage()/信号 SQL"
        // 变成**契约价位列 `stop_px`/`tp_px`**（加密域，需 `--bar-path` 开启腿账本）；
        // 判据仍然要求"文案必须告诉调用侧止损该写在哪"，只是落点改名。
        assert!(
            e.contains("stop_px") && e.contains("order_type"),
            "文案必须告诉调用侧止损该写在哪（契约价位列/订单列）：{e}"
        );

        // ② 契约列（`weight`）⇒ 照常成交
        let (b2, d2) = fixture_dec_cols(
            &bars,
            "ts_code, time, action, weight",
            &["'BTCUSDT','2026-10-01 00:00:00','buy',0.1"],
        );
        let store2 = Store::open_ex(&b2, &d2, None).expect("open");
        let s = run(&store2, &cfg()).expect("契约列必须照常跑");
        assert_eq!(s.trades.len(), 1, "应恰好 1 笔成交：{:?}", s.trades);
    }

    /// **DEF-20261023-03 判据（兜底观测，端到端能变红）**：
    /// 「目标 10 只、账本只兑现 3 只」⇒ `crypto.exposure` 必须给出
    /// `target≈1.0 / actual≈0.3 / status=low / warning=true`；正常敞口 ⇒ `status=ok / warning=false`。
    ///
    /// 构造：本金 10 万、10 只各 `weight=0.1`（目标总敞口 = 1.0）、`max_positions=3`
    /// ⇒ 后 7 只被「仓位已满」拒单（引擎按目标方向协议逐笔补仓，表达不了目标组合重设）。
    ///
    /// **能变红**：把 `ExposureStats::build` 的 `warning` 判据去掉（恒 false）⇒ 红；
    /// 把 `note_target` 从 `BarExec::run` 里删掉（不记目标）⇒ `applicable=false` ⇒ 红。
    #[test]
    fn low_exposure_is_flagged_target_vs_actual() {
        let n = 10usize;
        let mut bars: Vec<String> = Vec::new();
        let mut dec: Vec<String> = Vec::new();
        for i in 0..n {
            let s = format!("S{i}USDT");
            bars.push(format!(
                "'{s}','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0"
            ));
            bars.push(format!(
                "'{s}','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0"
            ));
            dec.push(format!("'{s}','2026-10-01 00:00:00','buy',0.1"));
        }
        let br: Vec<&str> = bars.iter().map(|s| s.as_str()).collect();
        let dr: Vec<&str> = dec.iter().map(|s| s.as_str()).collect();

        // ① 槽位只给 3 ⇒ 目标 10 只只兑现 3 只
        let (b, d) = fixture_dec_cols(&br, "ts_code, time, action, weight", &dr);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.max_positions = 3;
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 3, "只该成交 3 笔：{:?}", s.trades);
        assert!(
            s.rejects.iter().any(|r| r.reason.contains("仓位已满")),
            "应有 7 条「仓位已满」拒单：{:?}",
            s.rejects
        );
        assert!(s.exposure.applicable, "有 weight 决策 ⇒ 本项必须适用");
        assert!(
            (s.exposure.n_weight_decisions == 10 && s.exposure.n_filled_opens == 3),
            "10 条目标决策里应只有 3 笔开仓成交：{:?}",
            (s.exposure.n_weight_decisions, s.exposure.n_filled_opens)
        );
        assert!(
            (s.exposure.realization - 0.3).abs() < 0.02,
            "兑现率应约 0.3（3 只 ÷ 10 只），实得 {}",
            s.exposure.realization
        );
        assert!(
            (s.exposure.intent_notional / 100_000.0 - 1.0).abs() < 0.02,
            "要下单的目标增量名义应约 1.0×本金（10 只 × 10%），实得 {:.0}",
            s.exposure.intent_notional
        );
        assert_eq!(s.exposure.status, "low", "{:?}", s.exposure);
        assert!(s.exposure.warning, "目标 10 只只成交 3 只 ⇒ 必须告警");

        // ② 对照：3 只各 weight=0.3（目标 0.9）、不限槽位 ⇒ 全部兑现 ⇒ 不告警
        let mut bars3: Vec<String> = Vec::new();
        let mut dec3: Vec<String> = Vec::new();
        for i in 0..3 {
            let sym = format!("T{i}USDT");
            bars3.push(format!(
                "'{sym}','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0"
            ));
            bars3.push(format!(
                "'{sym}','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0"
            ));
            dec3.push(format!("'{sym}','2026-10-01 00:00:00','buy',0.3"));
        }
        let b3: Vec<&str> = bars3.iter().map(|s| s.as_str()).collect();
        let d3: Vec<&str> = dec3.iter().map(|s| s.as_str()).collect();
        let (b2, d2) = fixture_dec_cols(&b3, "ts_code, time, action, weight", &d3);
        let store2 = Store::open_ex(&b2, &d2, None).expect("open");
        let s2 = run(&store2, &cfg()).expect("run");
        assert_eq!(s2.trades.len(), 3, "{:?}", s2.rejects);
        assert!(
            (s2.exposure.realization - 1.0).abs() < 0.02,
            "全部兑现 ⇒ 兑现率应约 1.0，实得 {}",
            s2.exposure.realization
        );
        assert_eq!(s2.exposure.status, "ok", "{:?}", s2.exposure);
        assert!(!s2.exposure.warning, "正常敞口不该告警");

        // ③ 无 weight 决策（只 frac）⇒ 本项**不适用**（不编数）
        let (b4, d4) = fixture_frac(&b3[..2], &["'T0USDT','2026-10-01 00:00:00','buy',0.3"]);
        let store3 = Store::open_ex(&b4, &d4, None).expect("open");
        let s3 = run(&store3, &cfg()).expect("run");
        assert!(!s3.exposure.applicable, "没有 weight 决策 ⇒ 不适用");
        assert_eq!(s3.exposure.status, "not_applicable");
        assert!(!s3.exposure.warning, "不适用时不得告警");
    }

    /// **DEF-20261023-03 判据（阈值分级，纯函数级）**：`ExposureStats::build` 的四档必须各归其位
    /// —— `not_applicable` / `unusable(<0.2)` / `low(<0.5)` / `ok`，且 `warning` 只在后两档的前两档
    /// （`unusable` 与 `low`）为 true。
    ///
    /// **能变红**：把 `EXPOSURE_RATIO_UNUSABLE` 改成 0.1（放宽）⇒ 0.15 那一档会从 unusable
    /// 掉到 low ⇒ 本用例红；把 `warning` 恒置 true/false ⇒ 红。
    #[test]
    fn exposure_status_bands_are_exact() {
        let mk = |target_notional: f64, filled_notional: f64, n_w: usize| {
            let mut obs = ExposureObs::default();
            obs.n_weight_decisions = n_w;
            obs.sum_intent_notional = target_notional;
            obs.sum_filled_notional = filled_notional;
            if target_notional > 0.0 {
                obs.n_intent_orders = 1;
            }
            if target_notional > 0.0 {
                obs.last_target_abs
                    .insert("X".into(), target_notional / 100.0);
            }
            ExposureStats::build(&obs, 0.0, 0)
        };
        // 无 weight 决策 ⇒ 不适用（哪怕有实际持仓）
        let s = mk(0.0, 0.0, 0);
        assert_eq!(
            (s.status, s.warning, s.applicable),
            ("not_applicable", false, false)
        );

        // 目标 1.0，成交 0.1 ⇒ unusable（缺陷单 §5.3 的原文阈值 0.2 之下）
        let s = mk(1000.0, 100.0, 5);
        assert_eq!((s.status, s.warning), ("unusable", true), "{s:?}");
        assert!((s.realization - 0.1).abs() < 1e-12);

        // 0.3 ⇒ low（>0.2 但 <0.5）
        let s = mk(1000.0, 300.0, 10);
        assert_eq!((s.status, s.warning), ("low", true), "{s:?}");

        // 0.6 ⇒ ok
        let s = mk(1000.0, 600.0, 10);
        assert_eq!((s.status, s.warning), ("ok", false), "{s:?}");

        // 边界：正好 0.2 ⇒ **不算** unusable（严格小于才判死），落在 low
        let s = mk(1000.0, 200.0, 10);
        assert_eq!(s.status, "low", "0.2 是 unusable 的开区间边界：{s:?}");
        // 边界：正好 0.5 ⇒ ok
        let s = mk(1000.0, 500.0, 10);
        assert_eq!(s.status, "ok", "{s:?}");
    }

    /// **DEF-20261023-03 判据（`weight=0` 语义）**：`weight=0` 的决策表示"该标的**不在**目标组合里"
    /// ⇒ 必须记成目标 0（从表里删掉），而不是留一个陈旧的正目标（那会把目标敞口算高、
    /// 把 ratio 压低 ⇒ **假的告警**）。
    ///
    /// **能变红**：把 `note_target` 里"w<=0 时 remove"改成 insert(0) 或什么都不做 ⇒ 红。
    #[test]
    fn zero_weight_removes_symbol_from_the_target() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',0.5",
            // 第二根再发一条 weight=0 ⇒ 目标组合里不再有 BTC
            "'BTCUSDT','2026-10-01 00:01:00','sell',0.0",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.weight_rebalance = true; // 让 weight=0 行真的走"平仓/减仓"语义
        let s = run(&store, &c).expect("run");
        assert!(
            (s.exposure.ending_target_exposure).abs() < 1e-12,
            "最后一条 weight=0 ⇒ **末态目标**敞口应归零，实得 {}",
            s.exposure.ending_target_exposure
        );
        // 兑现率仍按流量口径：那条 weight=0 的决策目标名义为 0、也没有开仓成交
        // ⇒ realization 只由第一条（0.5）决定 = 1.0 ⇒ 不告警
        assert!(
            (s.exposure.realization - 1.0).abs() < 0.02,
            "兑现率应约 1.0（目标 50k / 成交 50k），实得 {}",
            s.exposure.realization
        );
        assert!(!s.exposure.warning, "不该告警：{:?}", s.exposure);
    }

    /// 🔴 **假告警回归（2026-11-03 修的真缺陷）：`weight` 只作平仓标记、开仓走 `frac` 的策略，
    /// 本项必须判 `not_applicable`（不编数），**不得**被灌成 `unusable / warning=true`。**
    ///
    /// 复刻 `crypto_magic_r4b` 的真实形态（生成文件里平仓这一路写 `0.000001 AS weight`，
    /// runner 发给引擎的每条平仓行都带 `reduce_only=true`）：
    /// ① `t0 sell frac=0.3` ⇒ 走 `frac` 开空（不是 weight 协议）；
    /// ② `t1 buy reduce_only weight=1e-6` ⇒ 平掉空仓（**平仓标记**）；
    /// ③ `t2 buy reduce_only weight=1e-6` ⇒ 空仓上的重复平仓标记（引擎拒单，但仍是一条 weight 行）。
    ///
    /// 修前：②③ 的目标增量 `Δ = 权益×1e-6 − 0`（空仓/反向仓 ⇒ `cur=0`）都 > 0 ⇒ 进分母，
    /// 而它们**一笔都不可能开仓** ⇒ `realization=0.0 / status=unusable / warning=true`。
    /// 实测同款：`crypto_magic_r4b` 全窗 1349 条标记 ⇒ 假告警（同 run 真成交 2028 笔）。
    ///
    /// **能变红**：把 `BarExec::run` 里 `if d.reduce_only { note_close_marker }` 的判据去掉
    /// （回到"所有 weight 行都 note_target"）⇒ `applicable=true / status=unusable / warning=true` ⇒ 红。
    #[test]
    fn frac_opens_with_weight_close_markers_are_not_flagged() {
        let bars = [
            "'SHORTUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'SHORTUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'SHORTUSDT','2026-10-01 00:02:00',100.0,100.0,100.0,100.0,0,0",
            "'SHORTUSDT','2026-10-01 00:03:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = [
            // ① 开仓：frac（保证金 30% × 1x）—— 本策略的定仓通道
            "'SHORTUSDT','2026-10-01 00:00:00','sell',0.3,NULL::DOUBLE,FALSE",
            // ② 平仓标记：weight=1e-6 + reduce_only（与生成文件逐字同款）
            "'SHORTUSDT','2026-10-01 00:01:00','buy',NULL::DOUBLE,0.000001,TRUE",
            // ③ 空仓上重复的平仓标记（引擎拒单，但仍是 weight 行 ⇒ 旧口径照样灌分母）
            "'SHORTUSDT','2026-10-01 00:02:00','buy',NULL::DOUBLE,0.000001,TRUE",
        ];
        let (b, d) = fixture_dec_cols(
            &bars,
            "ts_code, time, action, frac, weight, reduce_only",
            &dec,
        );
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        assert_eq!(
            s.trades.len(),
            2,
            "应恰好 2 笔成交（开空 + 平空）：{:?}",
            s.trades
        );
        assert_eq!(
            s.exposure.n_weight_decisions, 2,
            "两条 weight 行都要留痕：{:?}",
            s.exposure
        );
        assert_eq!(
            s.exposure.n_weight_close_markers, 2,
            "两条都是平仓标记（reduce_only + weight）：{:?}",
            s.exposure
        );
        assert_eq!(
            s.exposure.n_intent_orders, 0,
            "平仓标记**不进分母**（引擎对它开仓一律拒单）—— 进分母就是假告警的根因：{:?}",
            s.exposure
        );
        assert!(
            !s.exposure.applicable,
            "本轮没有用 weight 定仓的决策 ⇒ 本项不适用（不该编一个兑现率）：{:?}",
            s.exposure
        );
        assert_eq!(s.exposure.status, "not_applicable", "{:?}", s.exposure);
        assert!(
            !s.exposure.warning,
            "平仓标记不是「目标没兑现」⇒ 不得告警：{:?}",
            s.exposure
        );
        assert!(
            s.exposure.ending_target_exposure.abs() < 1e-12,
            "平仓标记 = 「该标的不在目标里」⇒ 末态目标敞口必须是 0（不是 1e-6）：{:?}",
            s.exposure
        );
    }

    /// 🔴 **真阳性（修完必须还在）：`weight` 真的当定仓协议、目标没兑现 ⇒ 仍判 `unusable`。**
    ///
    /// 10 只各 `weight=0.1`（目标总敞口 1.0），`max_positions=1` ⇒ 只兑现 1 只：
    /// `realization = 0.1 < 0.2` ⇒ `unusable / warning=true`。
    ///
    /// 这条钉住"**不许靠删诊断/放宽阈值换绿灯**"：把 `note_target` 从 `BarExec::run` 里删掉
    /// ⇒ `applicable=false` ⇒ 红；把 `EXPOSURE_RATIO_UNUSABLE` 调到 0.05 ⇒ 本档掉成 `low` ⇒ 红；
    /// 把 `warning` 恒置 false ⇒ 红。
    #[test]
    fn unusable_is_flagged_when_target_weight_barely_fills() {
        let n = 10usize;
        let mut bars: Vec<String> = Vec::new();
        let mut dec: Vec<String> = Vec::new();
        for i in 0..n {
            let s = format!("U{i}USDT");
            bars.push(format!(
                "'{s}','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0"
            ));
            bars.push(format!(
                "'{s}','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0"
            ));
            dec.push(format!("'{s}','2026-10-01 00:00:00','buy',0.1"));
        }
        let br: Vec<&str> = bars.iter().map(|s| s.as_str()).collect();
        let dr: Vec<&str> = dec.iter().map(|s| s.as_str()).collect();
        let (b, d) = fixture_dec_cols(&br, "ts_code, time, action, weight", &dr);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.max_positions = 1; // 目标 10 只只兑现 1 只 = 0.1 < 0.2
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 1, "只该成交 1 笔：{:?}", s.trades);
        assert!(s.exposure.applicable, "有 weight 开仓决策 ⇒ 本项必须适用");
        assert_eq!(
            (s.exposure.n_intent_orders, s.exposure.n_filled_opens),
            (10, 1),
            "{:?}",
            s.exposure
        );
        assert!(
            s.exposure.realization < EXPOSURE_RATIO_UNUSABLE,
            "兑现率应低于 unusable 阈值 {}，实得 {}",
            EXPOSURE_RATIO_UNUSABLE,
            s.exposure.realization
        );
        assert_eq!(s.exposure.status, "unusable", "{:?}", s.exposure);
        assert!(s.exposure.warning, "目标只兑现 1/10 ⇒ 必须告警");
    }

    /// 🔴 **死区吞掉的增仓意图不进「兑现率」分母**（2026-11-26，`DEF-20261125-01` 的配套口径）。
    ///
    /// 1 只标的、`rebalance_tol=0.05`：bar0 按 `weight=0.5` 建仓（成交），此后每根 bar 价格跌 0.5%
    /// 并重新声明 `weight=0.5` ⇒ `Δ > 0` 但 `Δ/权益 ≤ 5%` ⇒ **全是 no-op**（引擎不下单）。
    /// （W81 F1 注：定仓权益改成**决策时刻**权益后，1% 的日跌幅在末段会顶破 5% 死区；
    ///   跌幅改成 0.5% 才维持"全都是 no-op"的前提 —— 断言的本意与数字不变。）
    ///
    /// 判据：分母只留 bar0 那一次真意图 ⇒ `realization > 0.99`；被吞的记在 `n_deadband_intents`。
    /// 不修的话这 20 条不可能兑现的意图会稀释兑现率（≈0.5/(0.5+0.05)）——
    /// 实盘全样本上正是这条把 `realization` 从 0.91 灌成 **0.15 / unusable**（假告警）。
    ///
    /// **能变红**：把 `note_target` 里 `if delta / eq <= deadband { … return; }` 删掉 ⇒
    /// `n_deadband_intents == 0` 且 `realization` 掉到 0.95 以下 ⇒ 两条断言同时红。
    #[test]
    fn deadband_intents_do_not_dilute_realization() {
        let n = 22usize;
        let mut bars: Vec<String> = Vec::new();
        let mut dec: Vec<String> = Vec::new();
        for i in 0..n {
            let px = 100.0 * 0.995_f64.powi(i as i32);
            bars.push(format!(
                "'DBSYMUSDT','2026-10-01 00:{i:02}:00',{px},{px},{px},{px},0,0"
            ));
        }
        for i in 0..(n - 1) {
            dec.push(format!("'DBSYMUSDT','2026-10-01 00:{i:02}:00','buy',0.5"));
        }
        let br: Vec<&str> = bars.iter().map(|s| s.as_str()).collect();
        let dr: Vec<&str> = dec.iter().map(|s| s.as_str()).collect();
        let (b, d) = fixture_dec_cols(&br, "ts_code, time, action, weight", &dr);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.rebalance_tol = 0.05;
        let s = run(&store, &c).expect("run");
        assert_eq!(
            s.trades.len(),
            1,
            "只有首根建仓该成交（其余全是死区 no-op）：{:?}",
            s.trades
        );
        assert!(
            s.exposure.n_deadband_intents >= 15,
            "被死区吞掉的增仓意图必须计数（实得 {}）：{:?}",
            s.exposure.n_deadband_intents,
            s.exposure
        );
        assert!(
            s.exposure.realization > 0.99,
            "死区 no-op 不许进兑现率分母（实得 realization={}）：{:?}",
            s.exposure.realization,
            s.exposure
        );
        assert_eq!(
            s.exposure.n_intent_orders, 1,
            "分母里只该有首根那一次真意图：{:?}",
            s.exposure
        );
        assert!(
            !s.exposure.warning,
            "死区 no-op 不是「目标没兑现」⇒ 不得告警：{:?}",
            s.exposure
        );
    }

    // ══════════════════════════════════════════════════════════════════════════
    // B5 · bar 内 4 腿路径 + `stop_px`/`tp_px`（加密域重构 W3，2026-11-10；老板拍板 A）
    // ══════════════════════════════════════════════════════════════════════════

    /// 3 根 bar：开仓 bar / **穿越 bar**（同时穿过止损与止盈）/ 收尾 bar。
    ///
    /// 穿越 bar = `O=100 H=130 L=70 C=100`，价位 = 止损 80 / 止盈 120：
    /// * `h_first`（O→H→L→C）⇒ 先摸到 **130 ≥ tp=120** ⇒ 止盈成交在 **120**
    /// * `l_first`（O→L→H→C）⇒ 先摸到 **70 ≤ stop=80** ⇒ 止损成交在 **80**
    /// ⇒ 两序**必须给出不同的成交价**（这条就是 A 存在的意义）。
    fn bp_bars() -> Vec<String> {
        vec![
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0".to_string(),
            "'BTCUSDT','2026-10-01 00:01:00',100.0,130.0,70.0,100.0,0,0".to_string(),
            "'BTCUSDT','2026-10-01 00:02:00',100.0,101.0,99.0,100.0,0,0".to_string(),
            // 第 4 根：给「00:02 的决策」一个 next_open 成交 bar（否则它会因"区间末端无 bar"被拒，
            // 而我们这条用例要验的是**价位守卫**的拒单 —— 两者混在一起会看不出是哪条判据在说话）。
            "'BTCUSDT','2026-10-01 00:03:00',100.0,101.0,99.0,100.0,0,0".to_string(),
        ]
    }

    fn bp_store(stop: &str, tp: &str) -> Store {
        let _bars_owned = bp_bars();
        let bars: Vec<&str> = _bars_owned.iter().map(String::as_str).collect();
        // 00:00 的决策在 00:01 开盘成交（`fill_mode=next_open`），价位随成交挂上
        let dec = [format!(
            "'BTCUSDT','2026-10-01 00:00:00','buy',1.0,{stop},{tp}"
        )];
        let dec_rows: Vec<&str> = dec.iter().map(String::as_str).collect();
        let (b, d) = fixture_dec_cols(
            &bars,
            "ts_code, time, action, qty, stop_px, tp_px",
            &dec_rows,
        );
        Store::open_ex(&b, &d, None).expect("open")
    }

    /// **核心判据（老板 2026-11-10）：同一根 bar + 同一组价位，`h_first` 与 `l_first`
    /// 的成交价必须不同。** 同值 ⇒ 4 腿没生效（或价位没接线）⇒ 判红。
    #[test]
    fn bar_path_h_first_and_l_first_fill_at_different_prices() {
        let store = bp_store("80.0", "120.0");

        let mut c = cfg_no_fee();
        c.bar_path = BarPath::HFirst;
        let s_h = run(&store, &c).expect("h_first run");
        let mut c2 = cfg_no_fee();
        c2.bar_path = BarPath::LFirst;
        let s_l = run(&store, &c2).expect("l_first run");

        let last = |s: &CryptoSummary| s.trades.last().expect("至少一笔成交").price;
        assert_eq!(
            s_h.trades.len(),
            2,
            "h_first 应只有「开仓 + 止盈」两笔：{:?}",
            s_h.trades
        );
        assert_eq!(
            last(&s_h),
            120.0,
            "先高后低 ⇒ 先摸到止盈 120（成交价 = 价位）"
        );
        assert_eq!(s_h.levels.tp_hit_n, 1, "止盈计数");
        assert_eq!(s_h.levels.stop_hit_n, 0);

        assert_eq!(
            s_l.trades.len(),
            2,
            "l_first 应只有「开仓 + 止损」两笔：{:?}",
            s_l.trades
        );
        assert_eq!(
            last(&s_l),
            80.0,
            "先低后高 ⇒ 先摸到止损 80（成交价 = 价位）"
        );
        assert_eq!(s_l.levels.stop_hit_n, 1, "止损计数");
        assert_eq!(s_l.levels.tp_hit_n, 0);

        assert_ne!(
            last(&s_h),
            last(&s_l),
            "两序成交价相同 ⇒ bar 内路径没生效（本用例的意义就是抓这个）"
        );
    }

    /// **只有止损时两序同值**（数学事实，写在判据里防后人误以为"换顺序就该有差"）。
    #[test]
    fn bar_path_single_level_is_order_independent() {
        let store = bp_store("80.0", "NULL");
        let mut c = cfg_no_fee();
        c.bar_path = BarPath::HFirst;
        let s_h = run(&store, &c).expect("run");
        let mut c2 = cfg_no_fee();
        c2.bar_path = BarPath::LFirst;
        let s_l = run(&store, &c2).expect("run");
        assert_eq!(s_h.trades.last().unwrap().price, 80.0, "止损成交在价位");
        assert_eq!(
            s_h.trades.last().unwrap().price,
            s_l.trades.last().unwrap().price,
            "单一价位下两序必然同值"
        );
    }

    /// **`stop_px`/`tp_px` 全 NULL ⇒ `--bar-path` 开与不开必须逐位相同**（零行为承诺）。
    #[test]
    fn bar_path_null_levels_keep_behavior_identical() {
        let store = bp_store("NULL", "NULL");
        let off = run(&store, &cfg_no_fee()).expect("off");
        let mut on = cfg_no_fee();
        on.bar_path = BarPath::HFirst;
        let on_s = run(&store, &on).expect("on");
        assert_eq!(off.trades.len(), on_s.trades.len(), "成交笔数必须一致");
        for (a, b) in off.trades.iter().zip(on_s.trades.iter()) {
            assert_eq!(a.price, b.price, "成交价必须一致（无价位 ⇒ 不该有新行为）");
            assert_eq!(a.size, b.size);
        }
        assert_eq!(off.cash_final, on_s.cash_final, "末值现金必须一致");
        assert_eq!(off.levels.armed_n, 0, "没给价位 ⇒ 从未挂过");
    }

    /// **B5 补齐（2026-11-11）**：`stop_px` 只对开/加仓有意义 —— 平/减仓行带上它 ⇒ **拒单并点名**。
    ///
    /// 为什么必须有这条：`Decision::stop_px` 的 docstring 承诺了"平/减仓带它 ⇒ 拒单"，
    /// 而首版只实现了"挂价位（open/increase）"与"`--bar-path off` + 带列 ⇒ bad_args"两条 ⇒
    /// 平/减仓行带上价位会被**静默忽略**（`DEF-20261026-20` 要防的形态，lead 2026-11-11 判定必须先修）。
    ///
    /// **能变红**：把 `BarExec::run` 开头那段价位守卫删掉 ⇒ 本用例立刻红（拒单消失）。
    #[test]
    fn stop_px_on_close_row_is_rejected() {
        // ① `reduce_only=true` 的平仓行带 stop_px ⇒ 拒单
        let _bars_owned = bp_bars();
        let bars: Vec<&str> = _bars_owned.iter().map(String::as_str).collect();
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',1.0,NULL,NULL,false",
            // 平仓行（reduce_only）却带了价位
            "'BTCUSDT','2026-10-01 00:02:00','sell',NULL,70.0,NULL,true",
        ];
        let (b, d) = fixture_dec_cols(
            &bars,
            "ts_code, time, action, qty, stop_px, tp_px, reduce_only",
            &dec,
        );
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg_no_fee();
        c.bar_path = BarPath::HFirst; // 价位列必须配非 off，否则会在入口被 bad_args 拦掉
        let s = run(&store, &c).expect("run");
        assert_eq!(s.rejects.len(), 1, "平仓行带价位必须被拒：{:?}", s.rejects);
        assert!(
            s.rejects[0].reason.contains("stop_px") && s.rejects[0].reason.contains("平/减仓"),
            "拒单文案必须点名列与原因：{:?}",
            s.rejects[0].reason
        );
    }

    /// ② **反向持仓行**（不带 `reduce_only`，但持仓方向相反 ⇒ `execute` 走"平旧"分支）带价位 ⇒ 同样拒单。
    #[test]
    fn stop_px_on_reverse_row_is_rejected() {
        let _bars_owned = bp_bars();
        let bars: Vec<&str> = _bars_owned.iter().map(String::as_str).collect();
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',1.0,NULL,NULL",
            // 已持多，这条 sell 会平多 —— 且带了 tp_px
            "'BTCUSDT','2026-10-01 00:02:00','sell',NULL,NULL,120.0",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, qty, stop_px, tp_px", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg_no_fee();
        c.bar_path = BarPath::HFirst;
        let s = run(&store, &c).expect("run");
        assert_eq!(
            s.rejects.len(),
            1,
            "反向持仓行带价位必须被拒：{:?}",
            s.rejects
        );
        assert!(
            s.rejects[0].reason.contains("tp_px"),
            "文案要点名是哪一列：{:?}",
            s.rejects[0].reason
        );
    }

    /// **带价位列但 `--bar-path off` ⇒ `bad_args`**（不许"读进来却不生效"的装饰列）。
    #[test]
    fn bar_path_off_with_levels_is_rejected() {
        let store = bp_store("80.0", "120.0");
        let e = run(&store, &cfg_no_fee()).expect_err("off + 价位列必须拒跑");
        assert!(e.starts_with("bad_args:"), "必须是 bad_args：{e}");
        assert!(e.contains("stop_px"), "文案要点名该列：{e}");
        assert!(e.contains("--bar-path"), "文案要给修法：{e}");
    }

    /// 决策带**任意可选列**的 fixture（契约 v7 用）：`cols` 给定决策表的列名/列序，
    /// 例 `"ts_code, time, action, weight"`、`"ts_code, time, action, leverage"`、
    /// `"ts_code, time, action, close_frac"`。bars 侧与 [`fixture`] 完全一致。
    fn fixture_dec_cols(bars_rows: &[&str], cols: &str, dec_rows: &[&str]) -> (String, String) {
        let dir = std::env::temp_dir().join(format!(
            "adata_crypto_v7_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let bars = dir.join("bars.parquet");
        let dec = dir.join("decisions.parquet");
        let con = Connection::open_in_memory().unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, open, high, low, close, vol, amount)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(bars_rows),
                bars.to_string_lossy().replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v({cols})) \
                 TO '{}' (FORMAT PARQUET)",
                rows(dec_rows),
                dec.to_string_lossy().replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        (
            bars.to_string_lossy().to_string(),
            dec.to_string_lossy().to_string(),
        )
    }

    /// 🔴 显式 `frac == 0` ⇒ **不开仓 + 计数**（契约 v5 配套口径，2026-10-16）。
    /// 口径：0 = 策略显式声明"这一仓我不要" ⇒ 不成交、**不进 `rejects`**（不是执行失败），
    /// 但必须**可见**（`frac_zero_n`）—— 否则"策略算错给出 0"会静默变成"没信号"。
    /// 同一条用例钉住**没被放宽**的那一半：越界（<0 / >1）仍 fail-closed 进 `rejects`。
    #[test]
    fn explicit_zero_frac_skips_open_and_counts_but_out_of_range_still_rejected() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',101.0,102.0,100.0,101.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',101.0,103.0,100.0,102.0,0,0",
            "'BTCUSDT','2026-10-01 00:03:00',102.0,104.0,101.0,103.0,0,0",
        ];
        // ① frac=0 ⇒ 跳过（计数）；② frac=1.5 ⇒ 越界拒单；③ frac=0.5 ⇒ 正常开仓
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',0.0",
            "'BTCUSDT','2026-10-01 00:01:00','buy',1.5",
            "'BTCUSDT','2026-10-01 00:02:00','buy',0.5",
        ];
        let (b, d) = fixture_frac(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        assert_eq!(s.frac_zero_n, 1, "显式 frac=0 必须被计数（跳过且可见）");
        assert_eq!(s.trades.len(), 1, "只有 frac=0.5 那条成交: {:?}", s.rejects);
        assert_eq!(s.rejects.len(), 1, "越界仍必须拒单（口径未放宽）");
        assert!(s.rejects[0].reason.contains("frac 非法"), "{:?}", s.rejects);
    }

    #[test]
    fn long_open_then_close_matches_hand_calc() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',101.0,112.0,100.0,111.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',111.0,113.0,109.0,110.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy'",
            "'BTCUSDT','2026-10-01 00:01:00','sell'",
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");

        assert_eq!(s.trades.len(), 2, "开+平两笔: {:?}", s.rejects);
        assert!(s.rejects.is_empty(), "{:?}", s.rejects);
        // 决策 00:00 → 成交下一根 00:01 **开盘 101**（不是 100 —— 首版按 100 算 size，
        // 断言当场判红）；保证金 = 100000×0.5 = 50000 → size = 50000×1/101
        let open = &s.trades[0];
        assert_eq!(open.action, "open");
        assert_eq!(open.time, "2026-10-01 00:01:00");
        // 断言容差必须与**账本落账精度**一致：CryptoTrade 的 size 落 6 位、
        // fee/pnl 落 4 位（`trade_from_value` 读的就是那个已舍入的值）。
        // 用 1e-9 去比一个 4 位小数的量，必然假红（首版即如此）。
        let size = round_n(50_000.0 / 101.0, 6);
        assert!(
            (open.size - size).abs() < 1e-6,
            "size={} 期望 {size}",
            open.size
        );
        assert!(
            (open.fee - round_n(size * 101.0 * 0.0005, 4)).abs() < 1e-6,
            "taker 开仓费：{}",
            open.fee
        );
        // 决策 00:01 → 成交 00:02 开盘 111
        let close = &s.trades[1];
        assert_eq!(close.action, "close");
        assert!((close.price - 111.0).abs() < 1e-9);
        assert!(
            (close.pnl.unwrap() - round_n(size * 10.0, 4)).abs() < 1e-6,
            "size×(111−101)={}",
            close.pnl.unwrap()
        );
    }

    /// 同 [fixture]，但决策带 **reduce_only 列**（契约 v4，2026-10-03 review C-2）。
    /// `fixture_reduce` 的带 `weight` 列版本（2026-11-02 目标语义用例需要显式目标）
    fn fixture_reduce_w(bars_rows: &[&str], dec_rows: &[&str]) -> (String, String) {
        let dir = std::env::temp_dir().join(format!(
            "adata_crypto_row_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let rows = |rs: &[&str]| -> String {
            rs.iter()
                .map(|r| format!("({r})"))
                .collect::<Vec<_>>()
                .join(",")
        };
        let b = dir.join("b.parquet").to_string_lossy().to_string();
        let d = dir.join("d.parquet").to_string_lossy().to_string();
        let con = duckdb::Connection::open(":memory:").unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, open, high, low, close, vol, amount)) TO '{}' (FORMAT PARQUET)",
                rows(bars_rows),
                b.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action, reduce_only, weight)) TO '{}' (FORMAT PARQUET)",
                rows(dec_rows),
                d.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        (b, d)
    }

    fn fixture_reduce(bars_rows: &[&str], dec_rows: &[&str]) -> (String, String) {
        let dir = std::env::temp_dir().join(format!(
            "adata_crypto_ro_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let bars = dir.join("bars.parquet");
        let dec = dir.join("decisions.parquet");
        let con = Connection::open_in_memory().unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, open, high, low, close, vol, amount)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(bars_rows),
                bars.to_string_lossy().replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action, reduce_only)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(dec_rows),
                dec.to_string_lossy().replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        (
            bars.to_string_lossy().to_string(),
            dec.to_string_lossy().to_string(),
        )
    }

    /// 🔴 2026-10-03 review C-2：`reduce_only` 的 buy 在**空仓**上必须拒单。
    ///
    /// 背景：两遍管线的 manage 读**冻结参考态**，与终跑实时态可能分叉；加密引擎是
    /// 目标方向协议（`buy` 空仓=开多）⇒「参考态持空 → 本意平空的 buy」会变成**开多**。
    /// 实测真实 run：125 笔成交全是 buy（increase 122 / open 3）、close 与 sell 各 0 笔，
    /// 仓位比参考态放大 8~11 倍，而报告仍显示「收敛 ✅ / manage_rejects 0」。
    ///
    /// 验牙：把 `engine_crypto.rs::execute` 里的 `if d.reduce_only {` 改成 `if false &&`，
    /// 本用例立刻判红（变成 0 拒单 + 1 笔 open）—— 即"修前 FAILED"。
    #[test]
    fn reduce_only_buy_on_flat_is_rejected_not_open_long() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,99.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',TRUE"];
        let (b, d) = fixture_reduce(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        assert!(
            s.trades.is_empty(),
            "不得开仓（本意是平仓）: {:?}",
            s.trades
        );
        assert_eq!(s.rejects.len(), 1, "{:?}", s.rejects);
        assert!(
            s.rejects[0].reason.contains("reduce_only"),
            "{:?}",
            s.rejects[0]
        );
    }

    /// 🔴 同一序列**不带** reduce_only ⇒ 会被执行成**加仓**（反向对照，也是"修前行为"）。
    /// 没有这条，"守门"就只是装饰：证明差异确实来自这个位。
    #[test]
    fn without_reduce_only_stale_close_becomes_increase() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',100.0,101.0,99.0,100.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',FALSE,0.2",
            "'BTCUSDT','2026-10-01 00:01:00','buy',FALSE,0.4",
        ];
        let (b, d) = fixture_reduce_w(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        // 🔴 2026-11-02 定仓改成「目标」语义后：两条同向 buy 若目标相同 ⇒ 第二条落到"减到目标"。
        //    本用例验的是「没有 reduce_only 时**不会被当成平仓单**」，所以第二笔把目标抬到 0.4
        //    （目标确实变大）⇒ 必须走加仓。
        let c = cfg();
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 2, "{:?}", s.rejects);
        assert_eq!(s.trades[1].action, "increase", "第二条变成加仓");
        assert!(s.rejects.is_empty(), "{:?}", s.rejects);
    }

    /// `reduce_only` 的 buy 在**持空**时走正常平仓路径（止损本意）。
    #[test]
    fn reduce_only_buy_closes_short_position() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',100.0,101.0,99.0,100.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','sell',FALSE",
            "'BTCUSDT','2026-10-01 00:01:00','buy',TRUE",
        ];
        let (b, d) = fixture_reduce(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        assert_eq!(s.trades.len(), 2, "{:?}", s.rejects);
        assert_eq!(s.trades[0].side, "sell", "先开空");
        assert_eq!(s.trades[1].action, "close", "再平空");
        assert!(s.rejects.is_empty(), "{:?}", s.rejects);
    }

    /// `reduce_only` 的 sell 在**持多**时是平多（放行）；在**持多**上重复发则拒单。
    #[test]
    fn reduce_only_sell_closes_long_then_repeat_is_rejected() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:03:00',100.0,101.0,99.0,100.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',FALSE",
            "'BTCUSDT','2026-10-01 00:01:00','sell',TRUE",
            // 参考态仍以为持多 → 重复发一次（真实 run 里同一止损每小时重发）
            "'BTCUSDT','2026-10-01 00:02:00','sell',TRUE",
        ];
        let (b, d) = fixture_reduce(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        assert_eq!(s.trades.len(), 2, "{:?}", s.rejects);
        assert_eq!(s.trades[1].action, "close", "第一次平多成功");
        assert_eq!(
            s.rejects.len(),
            1,
            "重复的那条被拒（不得开空）: {:?}",
            s.rejects
        );
        assert!(
            s.rejects[0].reason.contains("reduce_only"),
            "{:?}",
            s.rejects[0]
        );
    }

    #[test]
    fn sell_without_position_opens_a_short() {
        // 目标方向协议的关键差异：sell 在空仓时 = 开空（A 股会拒单）
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,89.0,90.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',90.0,91.0,89.0,90.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','sell'",
            "'BTCUSDT','2026-10-01 00:01:00','buy'",
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        assert_eq!(s.trades.len(), 2, "{:?}", s.rejects);
        assert_eq!(s.trades[0].action, "open");
        assert_eq!(s.trades[0].side, "sell", "开空记 sell");
        // 空头在 90 平仓 → 赚 500×10 = 5000
        assert!((s.trades[1].pnl.unwrap() - 5_000.0).abs() < 1e-6);
    }

    #[test]
    fn funding_is_charged_at_three_slots_a_day() {
        // 00:00 / 08:00 / 16:00 各一次；同一天内同一槽位不重复
        let bars = [
            "'BTCUSDT','2026-10-01 07:59:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 08:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 08:01:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 09:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 16:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 07:58:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding_rate = 0.0001;
        c.size_fraction = 0.5;
        c.leverage = 1.0;
        let s = run(&store, &c).expect("run");
        // 保证金 50000 @100 → size 500；两次结算（08:00、16:00）各 500×100×0.0001 = 5
        assert!(
            (s.funding_paid - 10.0).abs() < 1e-9,
            "funding_paid={}",
            s.funding_paid
        );
    }

    /// 🔴 **1d bar 的资金费必须按跨度折算成 3 次/天**（2026-10-02 修的真 bug）。
    ///
    /// 原实现恒传 `funding_settlements(None, ..)` → 恒返回 1，而 1d bar 的时刻恒为 `00:00`
    /// （`is_funding_hour(0) = true`）⇒ **每天只结 1 次，真实是 3 次，系统性低估持仓成本 2/3**。
    /// 口径层 `crypto.rs:139-141` 早已写明要按跨度折算，只是引擎侧从没把跨度传进去。
    ///
    /// 本用例是**唯一**覆盖 1d bar 的固定费率用例（其余全用日内槽位 bar，天然走槽位分支）。
    #[test]
    fn daily_bars_settle_funding_three_times_a_day() {
        // 三根日线，时刻恒 00:00；决策在前一日 → 成交在 10-01 开盘
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-02 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-03 00:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-09-30 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding_rate = 0.001;
        c.size_fraction = 0.5;
        c.leverage = 1.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        let s = run(&store, &c).expect("run");

        // 保证金 50000 @100 → size 500。
        // 10-02 与 10-03 各结 **3 次**（跨度 24h ÷ 8h）→ 每次 500×100×0.001=50，共 6 次 = 300。
        // 修前为 2 次 = 100（每天 1 次）—— 本断言会把回退立刻照出来。
        assert!(
            (s.funding_paid - 300.0).abs() < 1e-9,
            "1d bar 应每天结 3 次（两天 6 次共 300），实得 {}",
            s.funding_paid
        );
    }

    /// 🔴 **4h 符号在固定费率路径下必须按观测间隔折半**（2026-10-15 缺陷单 D-FUNDIDX）。
    ///
    /// 缺口：固定费率路径每次结算都按 `cfg.funding_rate`（per-**8h** 口径）收费，
    /// 而 4h 符号每次结算的真实费率只有 8h 的一半（L1 实测：416 只符号 abs(rate)
    /// 中位之比 100% = 5e-5）⇒ 折半前的成本被**高估一倍**（方向保守但量错 2×）。
    /// 判据两头都验：有表（观测间隔 4h）⇒ 150；无表 ⇒ 300（旧行为，零变化）。
    /// 🔴 **D-FUNDIDX 的落点**（2026-10-15）：真实费率路径按**表内实际结算时刻**逐笔结，
    /// 且产物必须报出**逐符号观测间隔** —— 判据两头都验（能红）。
    ///
    /// 为什么这条"会改结论"：同一份 decisions，标的是 4h 还是 8h 符号，**结算点数**差一倍
    /// （每次费率也差一倍，故总成本同量级，但逐笔与年化口径完全不同）；旧产物只写
    /// `funding_mode=real`，消费侧拿不到间隔 ⇒ 会把两者放同一张表里直接比年化。
    #[test]
    fn funding_interval_is_observed_and_reported_from_the_table() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-02 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-03 00:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-09-30 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding_rate = 0.001;
        c.size_fraction = 0.5;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;

        // ① 无表（固定费率路径）：**旧行为逐位不变** —— 1d bar 每天 3 次 × 两天 = 6 × 50 = 300
        let s0 = run(&store, &c).expect("run");
        assert!(
            (s0.funding_paid - 300.0).abs() < 1e-9,
            "无表时固定路径必须保持 300（本缺陷不动它），实得 {}",
            s0.funding_paid
        );
        assert!(
            s0.funding_intervals_h.is_empty(),
            "无表 ⇒ 没有观测，产物不得编造间隔：{:?}",
            s0.funding_intervals_h
        );

        // ② 两张表：每 4h / 每 8h 结算，**同一 per-结算期费率** 0.0001
        let dir = std::env::temp_dir().join("adata_fundidx_ab");
        let _ = std::fs::create_dir_all(&dir);
        let mk = |name: &str, step_h: i64| -> String {
            let n = 48 / step_h + 1; // 覆盖 10-01 00:00 → 10-03 00:00
            let rows: Vec<String> = (0..n)
                .map(|i| {
                    let h = i * step_h;
                    format!(
                        "('BTCUSDT','2026-10-{:02} {:02}:00:00',0.0001,100.0)",
                        1 + h / 24,
                        h % 24
                    )
                })
                .collect();
            let p = dir.join(format!("{name}.parquet"));
            let ps = p.to_string_lossy().replace('\\', "/");
            let con = duckdb::Connection::open_in_memory().expect("duckdb");
            con.execute_batch(&format!(
                "CREATE TABLE f(symbol VARCHAR, funding_time VARCHAR, funding_rate DOUBLE, \
                 mark_price DOUBLE);\
                 INSERT INTO f VALUES {};\
                 COPY f TO '{ps}' (FORMAT PARQUET);",
                rows.join(",")
            ))
            .expect("write funding parquet");
            p.to_string_lossy().to_string()
        };
        let mut c4 = c.clone();
        c4.funding = Some(mk("f4h", 4));
        let s4 = run(&store, &c4).expect("run 4h");
        let mut c8 = c.clone();
        c8.funding = Some(mk("f8h", 8));
        let s8 = run(&store, &c8).expect("run 8h");

        // 判据 A：产物报出**观测间隔**（4h / 8h 各一条，且两者必须不同）
        assert_eq!(
            s4.funding_intervals_h.get("BTCUSDT").copied(),
            Some(4.0),
            "4h 表必须报 4.0：{:?}",
            s4.funding_intervals_h
        );
        assert_eq!(
            s8.funding_intervals_h.get("BTCUSDT").copied(),
            Some(8.0),
            "8h 表必须报 8.0：{:?}",
            s8.funding_intervals_h
        );
        // 判据 B：同一 per-结算期费率下，4h 表的**结算点数**是 8h 表的两倍 ⇒ 成本两倍。
        //   这条同时证明"按表内实际时刻结算"（若走槽位制，两张表结果会**相同**）。
        assert!(
            s4.funding_paid > s8.funding_paid && s4.funding_paid > 0.0,
            "4h 表结算点数应是 8h 的两倍（实得 4h={} / 8h={}）—— 相等即说明没按表内时刻结",
            s4.funding_paid,
            s8.funding_paid
        );
        let ratio = s4.funding_paid / s8.funding_paid;
        assert!(
            (ratio - 2.0).abs() < 0.05,
            "4h/8h 成本比应为 2.0（同 per-结算期费率），实得 {ratio:.4}"
        );
    }

    /// 🔴 **`--fill-mode close` 必须取当根收盘**（2026-10-02 修的真 bug）。
    ///
    /// 原实现只把 `NextClose` 单列，`Close` 落进 `_` 兜底 → 取**当根开盘**。
    /// 而信号用的是当根 `close`、决策时刻也标在该 bar 上 ⇒ **拿收盘信息成交开盘价 = 一根 bar 前视**。
    /// 实测影响：同策略 2 年，缺省 close 下 +2749%（夏普 6.83），改 next_open 后 −38%（−0.80）。
    ///
    /// 对照 A 股 `engine.rs:938-971 close_mode_fills_at_decision_bar`（加密侧此前没有对应用例）。
    #[test]
    fn close_mode_fills_at_same_bar_close_not_open() {
        // 当根 00:00 开 100 收 110；次根 00:01 开 200 收 220 —— 三个价位互不相同，便于区分
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,115.0,99.0,110.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',200.0,230.0,199.0,220.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];

        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.fill_mode = FillMode::Close;
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 1, "{:?}", s.rejects);
        assert!(
            (s.trades[0].price - 110.0).abs() < 1e-9,
            "close 模式应成交在**当根收盘 110**，实得 {}（=100 说明取了当根开盘，=200 说明错到次根）",
            s.trades[0].price
        );

        // 对照：缺省 NextOpen 仍取**次根开盘 200**（行为不变）
        let (b2, d2) = fixture(&bars, &dec);
        let store2 = Store::open_ex(&b2, &d2, None).expect("open");
        let mut c2 = cfg();
        c2.taker_rate = 0.0;
        c2.maker_rate = 0.0;
        c2.fill_mode = FillMode::NextOpen;
        let s2 = run(&store2, &c2).expect("run");
        assert!(
            (s2.trades[0].price - 200.0).abs() < 1e-9,
            "next_open 应成交在次根开盘 200，实得 {}",
            s2.trades[0].price
        );
    }

    /// 🔴 状态三件套的两条**不变量**（2026-10-02 全项目审查修的真 bug）。
    ///
    /// ① `positions` 的 `(time, symbol)` **必须唯一**：原先逐 bar 对**全部**持仓落行，
    ///    3 标的就膨胀 3.0×（实测 77,892 行 / 25,964 唯一），且后落的行带着别的标的
    ///    更新过的 `marks` → 同一 `(symbol,time)` 的 `mark_price` 互相矛盾
    ///    （实测 16,244 组），而 `ctx.pos()` 取 `iloc[0]` 恰好拿到**陈旧价**。
    /// ② `equity` 每行满足 `equity == cash + margin_used + unrealized`：原先
    ///    `margin_used`/`unrealized` 是**当场现算**（新一天首根 bar 已跑完）
    ///    ⇒ 实测最大残差 657,483、399/731 行破恒等式。
    ///
    /// 本用例用**多标的**（单标的测不出重复）覆盖这两条。
    #[test]
    fn emit_state_invariants_hold_with_multiple_symbols() {
        let bars = [
            "'AAAUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'AAAUSDT','2026-10-02 00:00:00',110.0,110.0,110.0,110.0,0,0",
            "'BBBUSDT','2026-10-01 00:00:00',50.0,50.0,50.0,50.0,0,0",
            "'BBBUSDT','2026-10-02 00:00:00',55.0,55.0,55.0,55.0,0,0",
        ];
        let dec = [
            "'AAAUSDT','2026-09-30 00:00:00','buy'",
            "'BBBUSDT','2026-09-30 00:00:00','buy'",
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let dir = std::env::temp_dir().join(format!(
            "adata_crypto_inv_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let mut c = cfg();
        c.max_positions = 0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.emit_state = Some(dir.to_string_lossy().replace('\\', "/"));
        let s = run(&store, &c).expect("run");
        assert!(s.state.is_some(), "应落三件套");

        let con = Connection::open_in_memory().unwrap();
        let scalar = |sql: &str| -> f64 {
            let mut st = con.prepare(sql).unwrap();
            let mut rows = st.query([]).unwrap();
            rows.next().unwrap().unwrap().get::<_, f64>(0).unwrap()
        };
        let pdir = dir.to_string_lossy().replace('\\', "/");

        // ① (time, symbol) 唯一
        let dup = scalar(&format!(
            "SELECT count(*) FROM (SELECT time, symbol, count(*) c \
             FROM read_parquet('{pdir}/positions.parquet') GROUP BY 1,2 HAVING c > 1)"
        ));
        assert_eq!(dup, 0.0, "positions 出现重复的 (time, symbol)");
        // 且同一 (symbol,time) 的 mark_price 只有一个值
        let conflict = scalar(&format!(
            "SELECT count(*) FROM (SELECT time, symbol, count(DISTINCT mark_price) d \
             FROM read_parquet('{pdir}/positions.parquet') GROUP BY 1,2 HAVING d > 1)"
        ));
        assert_eq!(conflict, 0.0, "同一 (time, symbol) 的 mark_price 互相矛盾");

        // ② equity 逐行恒等式
        let broken = scalar(&format!(
            "SELECT count(*) FROM read_parquet('{pdir}/equity.parquet') \
             WHERE abs(cash + margin_used + unrealized - equity) > 1e-6"
        ));
        assert_eq!(broken, 0.0, "equity 表有行不满足恒等式");
        std::fs::remove_dir_all(&dir).ok();
    }

    /// 🔴 **同刻多标的时，「②强平」必须先于「③撮合」跑完**（2026-10-02 审查 CE-06 修）。
    ///
    /// `due` 按**时刻**索引，`remove(t)` 一次取走该时刻**全部标的**的决策；而 ② 强平只查
    /// "当前这根 bar 的标的"。首版在**第一根** bar 上就撮合 ⇒ 非首根标的的强平检查**晚于**
    /// 它的成交，`blocked` 封锁对它们完全失效，且**结果随标的名排序漂移**
    /// （AAA 排前面的那只有保护、后面的没有）。
    ///
    /// ⚠️ **写这个用例踩到的坑**（值得留痕）：input.rs::load_view_inmem 只载入
    /// **决策涉及的标的**（WHERE ts_code IN (SELECT DISTINCT ts_code FROM decisions)），
    /// 所以"陪跑标的"必须**自己也有决策**才会进 timeline —— 首版只给 BBB 决策，
    /// 结果 AAA 压根不在时间轴上，用例在**修前也通过**（假绿）。
    /// 这正是审查说的"测试与实现同源 ⇒ 抓不到同类错"的又一例。
    ///
    /// 本用例刻意让**排序靠后**的标的（`BBBUSDT` > `AAAUSDT`）被强平 —— 这正是修前
    /// 唯一漏掉的形态。修前：该决策照常成交（新开一笔多仓）；修后：拒单。
    #[test]
    fn liquidation_blocks_same_time_reopen_even_for_later_sorted_symbol() {
        let bars = [
            // 陪跑标的：**必须自己也有决策**才会进 timeline（见上方说明）；价格恒定不会被强平
            "'AAAUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'AAAUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            // BBB：t1 插针到 50（10 倍杠杆下远破强平价 ~90.36）
            "'BBBUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BBBUSDT','2026-10-01 00:01:00',100.0,100.0,50.0,100.0,0,0",
        ];
        let dec = [
            "'AAAUSDT','2026-09-30 00:00:00','buy'", // 仅为把 AAA 拉进 timeline
            "'BBBUSDT','2026-09-30 00:00:00','buy'", // t0 建仓
            "'BBBUSDT','2026-10-01 00:00:00','buy'", // t1 成交 —— 恰与该时刻的强平同刻
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.leverage = 10.0;
        c.size_fraction = 0.5;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        let s = run(&store, &c).expect("run");

        assert!(s.liquidations >= 1, "BBB 应被强平，liq={}", s.liquidations);
        let blocked: Vec<_> = s
            .rejects
            .iter()
            .filter(|r| r.reason.contains("刚被强平"))
            .collect();
        assert!(
            !blocked.is_empty(),
            "同刻重开应被封锁（修前这里为空 —— 决策在 AAA 那根 bar 上就成交了）。\
             rejects={:?}",
            s.rejects
        );
        assert_eq!(blocked[0].symbol, "BBBUSDT", "{:?}", blocked[0]);
    }

    /// 🔴 **带 qty 的决策也必须受 --max-positions 约束**（2026-10-02 审查 CE-05 修）。
    ///
    /// 原先 if let Some(n) = explicit_qty { ... return } 排在仓位上限检查**之前**
    /// ⇒ **显式数量的决策完全绕过 --max-positions**，而 frac/缺省的受约束 ——
    /// 同一个参数对两类决策一个生效一个不生效，且没有任何提示。
    #[test]
    fn explicit_qty_decisions_respect_max_positions() {
        let bars = [
            "'AAAUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BBBUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        // 两条**都带 qty**：第一条占满唯一槽位，第二条应被拒
        let dec = [
            "'AAAUSDT','2026-09-30 00:00:00','buy',10",
            "'BBBUSDT','2026-09-30 00:00:00','buy',10",
        ];
        let (b, d) = fixture_qty(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.max_positions = 1;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        let s = run(&store, &c).expect("run");

        assert_eq!(s.trades.len(), 1, "只应成交 1 笔（槽位=1）：{:?}", s.trades);
        assert!(
            s.rejects.iter().any(|r| r.reason.contains("仓位已满")),
            "第二条带 qty 的决策应被仓位上限拒掉（修前它会照常成交）：rejects={:?}",
            s.rejects
        );
    }

    #[test]
    fn leverage_multiplies_size_but_not_margin() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,99.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.leverage = 10.0;
        let s = run(&store, &c).expect("run");
        // 保证金 50000、10x → 名义额 500000 → size 5000
        assert!(
            (s.trades[0].size - 5_000.0).abs() < 1e-9,
            "size={}",
            s.trades[0].size
        );
    }

    // ==================== 契约 v7（2026-10-22）：weight / leverage / close_frac ====================
    //
    // 两条缺陷单（DEF-20261022-02 / DEF-20261022-03）的验收判据落在这里：
    //   · DEF-02 ②：K 只各 weight=1/K ⇒ 每只成交金额 ≈ 权益/K；
    //   · DEF-03 ②：leverage 列 2x ⇒ 名义翻倍、缺列回落全局；
    //   · DEF-03 ③：BTC 级价位的 target_weight=0.1 ⇒ **必须以小数数量成交**
    //     （不是被取整成 0/1 —— 这正是缺陷单 §1 的现象）。
    //
    // ⚠️ 回归的另一半（缺列行为逐字节不变）由「既有 79 例加密用例全绿」+ 真实 run 的
    //    `decisions_final.parquet` sha256 对照承担，见缺陷单 close note。

    /// **weight 协议**：K 只各 `weight = 1/K` ⇒ 每只名义额 ≈ 权益/K（消除逐笔几何递减）。
    ///
    /// 5 只 × 20%，本金 10 万、价 100、零费用零滑点 ⇒ 每只 2 万名义额（size 200）。
    /// 若退回 `size_fraction`/`frac` 口径，逐笔会按"剩余现金"递减（首只 20% 之后
    /// 第二只只剩 16%…），末只远低于 2 万 —— 这条用例就是那个几何递减的牙。
    #[test]
    fn weight_protocol_gives_equal_weights_across_k_symbols() {
        let syms = ["AAA", "BBB", "CCC", "DDD", "EEE"];
        let mut bars: Vec<String> = Vec::new();
        let mut dec: Vec<String> = Vec::new();
        for s in syms {
            bars.push(format!(
                "'{s}USDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0"
            ));
            bars.push(format!(
                "'{s}USDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0"
            ));
            dec.push(format!("'{s}USDT','2026-10-01 00:00:00','buy',0.2"));
        }
        let bars_r: Vec<&str> = bars.iter().map(String::as_str).collect();
        let dec_r: Vec<&str> = dec.iter().map(String::as_str).collect();
        let (b, d) = fixture_dec_cols(&bars_r, "ts_code, time, action, weight", &dec_r);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        let s = run(&store, &c).expect("run");

        assert!(s.rejects.is_empty(), "不该有拒单：{:?}", s.rejects);
        assert_eq!(s.trades.len(), 5, "5 只都该成交：{:?}", s.trades);
        for t in &s.trades {
            let notional = t.size * t.price;
            assert!(
                (notional - 20_000.0).abs() < 1e-6,
                "{} 的名义额应 ≈ 权益×20% = 20000，实际 {notional}（size={} price={}）",
                t.symbol,
                t.size,
                t.price
            );
            assert!(
                (t.size - 200.0).abs() < 1e-9,
                "{} 的 size 应 ≈ 200，实际 {}",
                t.symbol,
                t.size
            );
        }
        let total: f64 = s.trades.iter().map(|t| t.size * t.price).sum();
        assert!(
            (total - 100_000.0).abs() < 1e-6,
            "5 只合计名义额应 = 100% 权益，实际 {total}"
        );
    }

    /// **DEF-20261022-03 ③**：BTC 这种高价标的 `target_weight = 0.1` 必须**成交**，
    /// 且数量是**小数**（不是被"整手/整数"取整成 0 或 1）。
    ///
    /// 本金 10 万、价 60,000（BTC 量级）、weight 0.1 ⇒ 目标名义 1 万 ⇒ size ≈ 0.16667 BTC。
    #[test]
    fn weight_protocol_fills_fractional_size_on_btc_priced_symbol() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',60000.0,60000.0,60000.0,60000.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',60000.0,60000.0,60000.0,60000.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.1"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        let s = run(&store, &c).expect("run");

        assert!(s.rejects.is_empty(), "不该有拒单：{:?}", s.rejects);
        assert_eq!(s.trades.len(), 1, "weight=0.1 必须成交（不是「不动」）");
        let t = &s.trades[0];
        let notional = t.size * t.price;
        // 容差 0.1 USDT：`round_size` 把数量截到 6 位小数（0.166667 BTC ⇒ +0.02 USDT 的
        // 量化误差，相对 2e-6）。断言的是"按 weight 定仓"，不是"零舍入"。
        assert!(
            (notional - 10_000.0).abs() < 0.1,
            "名义额应 ≈ 权益×10% = 10000，实际 {notional}"
        );
        assert!(
            (t.size - 10_000.0 / 60_000.0).abs() < 1e-6,
            "数量应为小数 ≈ 0.166667 BTC，实际 {}（被取整成整数就是本缺陷单的现象）",
            t.size
        );
        assert!(
            t.size > 0.0 && t.size < 1.0,
            "数量必须落在 (0,1) —— 0 或 1 都说明仍走了整数/整手口径：{}",
            t.size
        );
    }

    // ==================== DEF-20261022-18（2026-10-23）：目标权重**双向**（opt-in） ====================
    //
    // 三条判据（缺陷单 §6）：
    //   ① 已持仓时目标下移 ⇒ **产生减仓成交**（不是拒单）；重复发同一 w ⇒ **不被买回**；
    //   ② 关掉开关（缺省）⇒ 与契约 v7 逐字一致（Δ≤0 仍拒单）；
    //   ③ 死区（`rebalance_tol`）⇒ 权益漂移引起的小差不动手（no-op，不进 rejects）。

    /// 造「同价 4 根 bar + 逐日 weight 决策」的夹具（fill_mode=NextOpen ⇒ 决策在下一根成交）。
    fn weight_rebalance_fixture(dec_rows: &[&str]) -> (String, String) {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:03:00',100.0,100.0,100.0,100.0,0,0",
        ];
        fixture_dec_cols(&bars, "ts_code, time, action, weight", dec_rows)
    }

    /// ① **能减仓 + 不被买回**（本缺陷单的核心判据）。
    ///
    /// 序列：建 40% ⇒ 目标降到 20%（必须**减仓**）⇒ 再发一次 20%（必须**不动手**）。
    /// 判据：成交 2 笔（open + reduce）、终态 size = 200（= 20% × 10 万 ÷ 100）、
    /// `rebalance_reduce_n = 1`、`rebalance_noop_n ≥ 1`、**零拒单**。
    #[test]
    fn weight_down_reduces_position_and_repeat_does_not_buy_back() {
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',0.4",
            "'BTCUSDT','2026-10-01 00:01:00','buy',0.2",
            "'BTCUSDT','2026-10-01 00:02:00','buy',0.2",
        ];
        let (b, d) = weight_rebalance_fixture(&dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.slippage = 0.0;
        c.weight_rebalance = true;
        let s = run(&store, &c).expect("run");

        assert!(s.rejects.is_empty(), "双向模式不该拒单：{:?}", s.rejects);
        assert_eq!(
            s.trades.len(),
            2,
            "应恰好 2 笔（建仓 + 减仓；第三日重复同 weight 不该再成交）：{:?}",
            s.trades
                .iter()
                .map(|t| (&t.action, t.size))
                .collect::<Vec<_>>()
        );
        assert_eq!(s.trades[0].action, "open");
        assert!(
            (s.trades[0].size - 400.0).abs() < 1e-9,
            "首笔应建 40% = 400 张"
        );
        assert_eq!(
            s.trades[1].action, "reduce",
            "目标下移必须走**减仓**（不是拒单）"
        );
        let p = s.open_positions;
        assert_eq!(p, 1, "仍应持有 1 个仓位（部分减仓，不是全平）");
        let left = s.trades.iter().filter(|t| t.action == "reduce").count();
        assert_eq!(left, 1);
        assert_eq!(s.rebalance_reduce_n, 1, "减仓计数");
        assert!(
            s.rebalance_noop_n >= 1,
            "重复同 weight 应记 no-op：{}",
            s.rebalance_noop_n
        );
    }

    /// ② **关掉开关 ⇒ 契约 v7 行为逐字不变**（Δ≤0 拒单，不产生减仓成交）。
    ///
    /// 这条是"既有 run 不受影响"的**机制保证**：开关默认关，默认路径连分支都不进。
    #[test]
    fn weight_rebalance_off_keeps_v7_reject_semantics() {
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',0.4",
            "'BTCUSDT','2026-10-01 00:01:00','buy',0.2",
        ];
        let (b, d) = weight_rebalance_fixture(&dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.slippage = 0.0;
        // c.weight_rebalance 保持缺省 false
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 1, "只该有建仓那笔");
        assert_eq!(s.rejects.len(), 1, "目标已满足应**拒单**（契约 v7）");
        assert!(
            s.rejects[0].reason.contains("目标权重已满足"),
            "拒单文案须与契约 v7 一致：{}",
            s.rejects[0].reason
        );
        assert_eq!(s.rebalance_reduce_n, 0);
        assert_eq!(s.rebalance_noop_n, 0, "关掉开关时 no-op 计数必须恒 0");
    }

    /// ③ **死区**：|Δ|/权益 ≤ tol ⇒ 不动手（no-op），超了才减。
    ///
    /// 为什么需要：日频再平衡的对手是**权益漂移**，没有死区时每根 bar 都会产生微调成交
    /// （换手/手续费吃掉收益）。判据：tol=0.05 时 40%→38% 不动，→20% 才减。
    #[test]
    fn rebalance_tol_deadband_skips_small_drift() {
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',0.4",
            "'BTCUSDT','2026-10-01 00:01:00','buy',0.38", // Δ = 2% 权益 < tol 5% ⇒ 不动
            "'BTCUSDT','2026-10-01 00:02:00','buy',0.2",  // Δ = 18% ⇒ 减
        ];
        let (b, d) = weight_rebalance_fixture(&dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.slippage = 0.0;
        c.weight_rebalance = true;
        c.rebalance_tol = 0.05;
        let s = run(&store, &c).expect("run");
        assert!(s.rejects.is_empty(), "死区内不该拒单：{:?}", s.rejects);
        assert_eq!(
            s.trades.len(),
            2,
            "应只有建仓 + 一次减仓（38% 那次落在死区）：{:?}",
            s.trades
                .iter()
                .map(|t| (&t.action, t.size))
                .collect::<Vec<_>>()
        );
        assert_eq!(s.trades[1].action, "reduce");
        assert_eq!(s.rebalance_noop_n, 1, "死区跳过应计 no-op");
    }

    /// ③b **死区对增仓侧同样生效**（DEF-20261125-01 的核心判据）。
    ///
    /// 原实现只判减仓侧 ⇒ `target_portfolio` 逐 bar 贴目标时，权益漂移/权重微差被
    /// **单向追着补**（实测 increase:reduce = 240:1，23,894 笔 3~18 美元级微调单，
    /// 一半被 `minNotional` 拒掉）。
    ///
    /// 判据：tol=5% 时 40%→42%（Δ=+2%）**不动手**、40%→50%（Δ=+10%）**加仓**。
    /// 变红条件：把 `open_by_weight` 增仓侧的 `delta / eq <= deadband` 判断删掉 ⇒
    /// 00:01 那根也成交（trades=3、noop=0）。
    #[test]
    fn increase_deadband_suppresses_micro_topup() {
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',0.4",
            "'BTCUSDT','2026-10-01 00:01:00','buy',0.42", // Δ = 2% 权益 < tol 5% ⇒ 不动
            "'BTCUSDT','2026-10-01 00:02:00','buy',0.5",  // Δ = 10% ⇒ 加仓
        ];
        let (b, d) = weight_rebalance_fixture(&dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.slippage = 0.0;
        c.weight_rebalance = true;
        c.rebalance_tol = 0.05;
        let s = run(&store, &c).expect("run");
        assert!(s.rejects.is_empty(), "死区内不该拒单：{:?}", s.rejects);
        assert_eq!(
            s.trades.len(),
            2,
            "应只有建仓 + 一次加仓（42% 那次落在死区）：{:?}",
            s.trades
                .iter()
                .map(|t| (&t.action, t.size))
                .collect::<Vec<_>>()
        );
        assert_eq!(s.trades[1].action, "increase", "Δ 超死区必须**加仓**");
        assert!(
            (s.trades[1].size - 100.0).abs() < 1e-9,
            "加仓量应 = 目标差额 10000 ÷ 100 = 100 张，实际 {}",
            s.trades[1].size
        );
        assert_eq!(s.rebalance_noop_n, 1, "增仓侧的死区跳过也要计 no-op");
    }

    /// ③c **死区不能写在 `if delta > 0.0` 之外**（位置陷阱的钉子测试）。
    ///
    /// Δ≤0 时 `delta / eq` 是负数，对任何 `rebalance_tol >= 0` 都成立 ⇒ 放在外面会把
    /// **全部减仓静默吞成 no-op**（2026-11-25 实际写错过一次，靠这条抓）。
    ///
    /// 判据：tol=5%、40%→20%（Δ=−20%）必须**减仓**；变红条件 = 死区判断挪到
    /// `if delta > 0.0` 之前（那样 trades 只剩建仓那笔、noop 记 1）。
    #[test]
    fn increase_deadband_must_not_eat_reductions() {
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',0.4",
            "'BTCUSDT','2026-10-01 00:01:00','buy',0.2",
        ];
        let (b, d) = weight_rebalance_fixture(&dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.slippage = 0.0;
        c.weight_rebalance = true;
        c.rebalance_tol = 0.05;
        let s = run(&store, &c).expect("run");
        assert_eq!(
            s.trades.len(),
            2,
            "Δ=−20% 远超死区，必须减仓：{:?}",
            s.trades
                .iter()
                .map(|t| (&t.action, t.size))
                .collect::<Vec<_>>()
        );
        assert_eq!(s.trades[1].action, "reduce");
        assert_eq!(s.rebalance_noop_n, 0, "减仓不该被记成 no-op");
    }

    /// 空头方向的减仓（`direction=-1` 走同一条路；`pf.close` 按持仓方向平）。
    #[test]
    fn weight_down_reduces_short_position_too() {
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','sell',0.4",
            "'BTCUSDT','2026-10-01 00:01:00','sell',0.1",
        ];
        let (b, d) = weight_rebalance_fixture(&dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.slippage = 0.0;
        c.weight_rebalance = true;
        let s = run(&store, &c).expect("run");
        assert!(s.rejects.is_empty(), "{:?}", s.rejects);
        assert_eq!(s.trades.len(), 2, "{:?}", s.trades);
        assert_eq!(s.trades[1].action, "reduce");
        // 空头 40% → 10%：减掉 30% 名义 = 300 张
        assert!(
            (s.trades[1].size - 300.0).abs() < 1e-9,
            "空头应减 300 张，实际 {}",
            s.trades[1].size
        );
    }

    /// **2026-11-02 交易口径统一 P2 判据**：定仓优先级全项目统一为 `qty > weight > frac`
    /// （此前加密是 `weight > frac > qty`、A 股是 `qty > weight > frac`，两域相反）。
    ///
    /// 构造：同一条决策同时给 `qty=1` 与 `weight=0.5`（价 100、本金 10 万）。
    /// - 旧行为（weight 优先）⇒ 买 500 个 = 5 万名义（50% 权益）；
    /// - 新行为（qty 优先）⇒ 只买 **1 个** = 100 名义。
    /// ⇒ 若有人把优先级改回去，本用例当场红。
    /// 同时钉住冲突计数：`sizing_conflicts_n == 1`（隐式取值必须可见）。
    #[test]
    fn sizing_priority_is_qty_over_weight_and_conflicts_are_counted() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',1,0.5"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, qty, weight", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 1, "应成交 1 笔：{:?}", s.rejects);
        let t = &s.trades[0];
        assert!(
            (t.size - 1.0).abs() < 1e-9,
            "qty 优先 ⇒ 只买 1 个（若 size≈500 说明 weight 又把 qty 盖了）：实际 {}",
            t.size
        );
        assert_eq!(
            s.sizing_conflicts_n, 1,
            "多列定仓必须计数（隐式取值要可见）"
        );
    }

    /// weight 的**边界与优先级**（不静默兜底；优先级 = qty > weight > frac）：
    /// ① 越界（1.5）⇒ 拒单且点名 weight；② 目标已满足（Δ≤0）⇒ 拒单（与 A 股同文案）；
    /// ③ weight 在时 `frac=0` **不吞**这条决策（frac 不参与定仓）。
    #[test]
    fn weight_protocol_rejects_bad_and_satisfied_targets_but_beats_frac_zero() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:03:00',100.0,100.0,100.0,100.0,0,0",
        ];
        // ① 越界；② 先建 20%，再一次 20% ⇒ 目标已满足；③ frac=0 + weight=0.2 ⇒ 应成交
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',NULL,1.5",
            "'BTCUSDT','2026-10-01 00:00:00','buy',0.0,0.2",
            "'BTCUSDT','2026-10-01 00:02:00','buy',NULL,0.2",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, frac, weight", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        let s = run(&store, &c).expect("run");

        assert!(
            s.rejects
                .iter()
                .any(|r| r.reason.contains("weight 非法") && r.reason.contains("1.5")),
            "越界 weight 应拒单并点名：{:?}",
            s.rejects
        );
        assert!(
            s.rejects
                .iter()
                .any(|r| r.reason.contains("目标权重已满足")),
            "第二次 20% 应拒单（目标已满足，不静默加仓）：rejects={:?}",
            s.rejects
        );
        // ③ frac=0 + weight=0.2 ⇒ 按 weight 成交（frac_zero_n 不该吞掉它）
        assert_eq!(
            s.trades.len(),
            1,
            "只该有 frac=0+weight=0.2 那一条成交：{:?} / rejects={:?}",
            s.trades,
            s.rejects
        );
        assert_eq!(
            s.frac_zero_n, 0,
            "weight 在时 frac=0 不参与定仓 ⇒ 不该计入 frac_zero_n"
        );
        assert!(
            (s.trades[0].size * s.trades[0].price - 20_000.0).abs() < 1e-6,
            "该笔应按 weight=0.2 建 2 万名义额，实际 {}",
            s.trades[0].size * s.trades[0].price
        );
    }

    /// **2026-11-02 老板裁决 A/B 的判据（加密）**：
    ///
    /// ① `frac` 的基数是**账户权益**（不是可用现金）—— 先开一笔把现金花掉，第二笔的
    ///    保证金仍按权益算；
    /// ② 资金不够 ⇒ **拒单**（`保证金不足`），**不缩量**。
    ///
    /// 构造：本金 10 万、价 100、杠杆 2。
    /// · 第一笔 `weight=0.5` ⇒ 名义 5 万、保证金 2.5 万 ⇒ 现金剩 ~7.5 万、权益仍 ~10 万；
    /// · 第二笔 `frac=0.4` ⇒ 保证金 = **权益 0.4×**（≈4 万，不是现金 0.4×≈3 万）
    ///   ⇒ 名义 8 万 ⇒ 数量 800。
    /// 若基数还是 `cash`，数量会是 ≈600 —— 本用例当场红。
    #[test]
    fn frac_base_is_equity_not_cash_and_insufficient_cash_rejects() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'ETHUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'ETHUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',0.5,NULL",
            "'ETHUSDT','2026-10-01 00:00:00','buy',NULL,0.4",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight, frac", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.leverage = 2.0;
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 2, "两笔都应成交：{:?}", s.rejects);
        let eth = s
            .trades
            .iter()
            .find(|t| t.symbol == "ETHUSDT")
            .expect("ETH 应有成交");
        // 保证金 = 权益(≈10万) × 0.4 ≈ 4 万 ⇒ 名义 8 万 ⇒ 数量 800
        let notional = eth.size * eth.price;
        assert!(
            (notional - 80_000.0).abs() < 2_000.0,
            "frac 基数应是权益：名义应 ≈8 万（现金口径会是 ≈6 万），实际 {notional}"
        );
    }

    /// ② 资金不够 ⇒ 拒单，**不缩量**（老板 2026-11-02：「资金不够是要拒的」）。
    #[test]
    fn insufficient_cash_rejects_order_instead_of_shrinking() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',NULL,1.0"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight, frac", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 1_000.0; // 权益 1000；frac=1.0、杠杆 1 ⇒ 保证金 1000 + 手续费 > 现金
        c.leverage = 1.0;
        c.taker_rate = 0.0005;
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 0, "资金不足不许成交：{:?}", s.trades);
        assert!(
            s.rejects.iter().any(|r| r.reason.contains("保证金不足")),
            "必须拒单并点名「保证金不足」：{:?}",
            s.rejects
        );
    }

    /// **每笔杠杆**（DEF-20261022-03 ②）：`leverage` 列覆盖全局 `--leverage`；
    /// 缺列时**回落全局**（两条路径的保证金相同 = 同一份现金预算，只有名义额不同）。
    #[test]
    fn leverage_column_overrides_global_and_falls_back_when_absent() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        // 三条对照：(决策列, 全局) ⇒ 期望 size（size_fraction=0.5 ⇒ 保证金 50,000）
        //   (2.0, 1.0) ⇒ 列生效 ⇒ 名义 100,000 ⇒ 1000
        //   (None, 2.0) ⇒ 回落全局 ⇒ 名义 100,000 ⇒ 1000（与上面**同额**）
        //   (1.0, 2.0) ⇒ 列生效 ⇒ 名义 50,000 ⇒ 500（列**优先于**全局）
        let cases: [(Option<f64>, f64, f64); 3] = [
            (Some(2.0), 1.0, 1_000.0),
            (None, 2.0, 1_000.0),
            (Some(1.0), 2.0, 500.0),
        ];
        for (col, global, want_size) in cases {
            let (b, d) = match col {
                Some(l) => fixture_dec_cols(
                    &bars,
                    "ts_code, time, action, leverage",
                    &[&format!("'BTCUSDT','2026-10-01 00:00:00','buy',{l}")],
                ),
                None => fixture(&bars, &["'BTCUSDT','2026-10-01 00:00:00','buy'"]),
            };
            let store = Store::open_ex(&b, &d, None).expect("open");
            let mut c = cfg();
            c.leverage = global;
            c.taker_rate = 0.0;
            c.maker_rate = 0.0;
            let s = run(&store, &c).expect("run");
            assert!(
                s.rejects.is_empty(),
                "列={col:?} 全局={global} 不该被拒：{:?}",
                s.rejects
            );
            assert_eq!(s.trades.len(), 1, "列={col:?} 应成交 1 笔");
            let t = &s.trades[0];
            assert!(
                (t.size - want_size).abs() < 1e-9,
                "列={col:?} 全局={global} ⇒ 期望 size={want_size}，实际 {}（列必须优先于全局；缺列才回落）",
                t.size
            );
            // 保证金恒定 = 现金预算（50,000）—— 这正是"分侧杠杆只改保证金效率"的口径
            assert!(
                (t.size * t.price / col.unwrap_or(global) - 50_000.0).abs() < 1e-6,
                "保证金应恒为预算 50000"
            );
        }
    }

    /// `leverage` 列的非法值**同样 fail-closed**（不放宽：护栏只跟着来源走，不跟着列走）。
    #[test]
    fn leverage_column_out_of_range_is_rejected() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let (b, d) = fixture_dec_cols(
            &bars,
            "ts_code, time, action, leverage",
            &["'BTCUSDT','2026-10-01 00:00:00','buy',0.5"],
        );
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        assert_eq!(s.trades.len(), 0, "0.5x 不该成交");
        assert_eq!(s.rejects.len(), 1, "0.5x 应进 rejects：{:?}", s.rejects);
        assert!(
            s.rejects[0].reason.contains("杠杆非法")
                && s.rejects[0].reason.contains("决策 leverage 列"),
            "拒单理由应点名杠杆并标出来源：{}",
            s.rejects[0].reason
        );
    }

    /// **部分平仓**（DEF-20261022-03 ③ 的缩仓原语）：`close_frac` 只平该比例；
    /// 缺列 ⇒ 仍**全平**（既有行为）；剩下的部分再全平时数量恰好是余量。
    #[test]
    fn close_frac_partially_closes_and_absent_close_frac_still_fully_closes() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:03:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:04:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:05:00',100.0,100.0,100.0,100.0,0,0",
        ];
        // ① 开多（size_fraction=0.5 ⇒ 500 张）② close_frac=0.5 ⇒ 平 250 ③ 缺列 ⇒ 全平余额 250
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',NULL",
            "'BTCUSDT','2026-10-01 00:02:00','sell',0.5",
            "'BTCUSDT','2026-10-01 00:04:00','sell',NULL",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, close_frac", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.size_fraction = 0.5;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        let s = run(&store, &c).expect("run");

        assert!(s.rejects.is_empty(), "不该有拒单：{:?}", s.rejects);
        assert_eq!(
            s.trades.len(),
            3,
            "开 + 部分平 + 全平 = 3 笔：{:?}",
            s.trades
        );
        assert_eq!(s.trades[0].size, 500.0, "开仓 500 张");
        assert_eq!(
            s.trades[1].action, "reduce",
            "close_frac=0.5 必须走**部分平仓**（action=reduce）：{:?}",
            s.trades[1]
        );
        assert_eq!(s.trades[1].size, 250.0, "应平掉一半");
        assert_eq!(
            s.trades[2].action, "close",
            "缺 close_frac 时仍应**全平**（既有行为不变）：{:?}",
            s.trades[2]
        );
        assert_eq!(
            s.trades[2].size, 250.0,
            "全平数量应等于余量 250（说明部分平仓真的只减了一半）"
        );
        assert_eq!(s.open_positions, 0, "最后应清仓");
    }

    /// `close_frac` 用在**不具备平仓语义**的决策上 ⇒ **拒单**（不静默忽略、不改判为加仓）。
    #[test]
    fn close_frac_on_non_closing_decision_is_rejected() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        // 空仓 + buy + close_frac ⇒ 不是平仓决策
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.5"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, close_frac", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        assert_eq!(s.trades.len(), 0, "不该成交（不是平仓决策）");
        assert_eq!(s.rejects.len(), 1, "{:?}", s.rejects);
        assert!(
            s.rejects[0].reason.contains("只用于平仓决策"),
            "拒单理由应说明用法：{}",
            s.rejects[0].reason
        );
    }

    /// 实盘保真：`frac` 的保证金在两个方向上必须**同源同额**
    /// （回归 2026-10-04 修的"size 用未滑点价、保证金用滑点价"⇒ frac=1.0 多单被拒/空单成交）。
    #[test]
    fn margin_budget_is_symmetric_across_directions() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,99.0,100.0,0,0",
        ];
        for (action, label) in [("buy", "多"), ("sell", "空")] {
            let dec = [format!("'BTCUSDT','2026-10-01 00:00:00','{action}',0.5")];
            let dec_refs: Vec<&str> = dec.iter().map(String::as_str).collect();
            let (b, d) = fixture_frac(&bars, &dec_refs);
            let store = Store::open_ex(&b, &d, None).expect("open");
            let mut c = cfg();
            c.slippage = 0.001; // 放大滑点：不同源时两向差异立刻显形
            c.taker_rate = 0.0; // 关费用，让"保证金恰等于预算"这条等式干净可验
            c.maker_rate = 0.0;
            let s = run(&store, &c).expect("run");
            assert!(s.rejects.is_empty(), "{label}向不该被拒：{:?}", s.rejects);
            assert_eq!(s.trades.len(), 1, "{label}向应有 1 笔成交");
            let t = &s.trades[0];
            let margin = t.size * t.price / c.leverage;
            // 容差 0.01 USDT：`round_size` 把数量截到 6 位小数（≈1e-6 相对误差），
            // 在 5 万保证金上是 5e-5 量级 —— 断言的是**同源**，不是"零舍入"。
            assert!(
                (margin - 50_000.0).abs() < 0.01,
                "{label}向保证金应恰为预算 50000（同源口径），实际 {margin}（size={} price={}）",
                t.size,
                t.price
            );
        }
    }

    /// 实盘保真：杠杆必须落在 `[1, MAX_LEVERAGE]`，越界 fail-closed（原先 0.5 / 1000 都照跑）。
    #[test]
    fn leverage_out_of_range_is_rejected() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,99.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        for bad in [0.5_f64, 1000.0] {
            let mut c = cfg();
            c.leverage = bad;
            let s = run(&store, &c).expect("run");
            assert_eq!(s.trades.len(), 0, "{bad}x 不该成交");
            assert_eq!(s.rejects.len(), 1, "{bad}x 应进 rejects");
            assert!(
                s.rejects[0].reason.contains("杠杆"),
                "拒单理由应点名杠杆：{}",
                s.rejects[0].reason
            );
        }
    }

    #[test]
    fn liquidation_fires_on_adverse_extreme_within_a_bar() {
        // 10x 多单 100 开仓；强平线 ≈ 100×(1−1/10)/(1−0.004) ≈ 90.36
        // → 该根 low = 89 必触发（首版写 91，落在强平线之上，断言当场判红）
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,89.0,95.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.leverage = 10.0;
        // 本用例钉的是**极值口径**（判定价=成交价=bar 不利极值）—— B3 之后缺省是 liqprice，
        // 所以要显式选 extreme（"历史口径仍可复现"由本条顺带证）。
        c.liq_trigger = rules::LiqTrigger::Extreme;
        let s = run(&store, &c).expect("run");
        assert_eq!(s.liquidations, 1, "应强平 1 次：trades={:?}", s.trades);
        let liq = s.trades.iter().find(|t| t.action == "liquidation");
        assert!(liq.is_some(), "应有一条 liquidation 流水");
        assert!(
            (liq.unwrap().price - 89.0).abs() < 1e-9,
            "判定价=成交价=不利极值"
        );
        assert!(s.cash_final < 100_000.0);
    }

    /// **B3 判据（PLAN §4 B3 判据 3）**：缺省口径（liqprice）下，强平**成交价 =
    /// 与判据自洽的理论爆仓价** `liquidation_price_exact`，多空各一例逐位相等。
    ///
    /// 为什么必须是这个价（而不是 bar 最差价）：交易所是价格**穿过**爆仓价那一刻了结，
    /// 不是等 bar 走到最差处再按最差价成交。旧缺省（extreme）把两者当成一个价，实测
    /// 成交价悲观度 mean 301.7bp / max 1,125.9bp（1,065 个历史 run 受影响）。
    ///
    /// **能变红**：把 `LiqTrigger` 的 `#[default]` 改回 `Extreme`（或 engine 的缺省改回去）
    /// ⇒ 成交价会退回 89 / 111 ⇒ 两条断言同时红。
    #[test]
    fn liqprice_fills_at_theoretical_price() {
        // 仓位固定为**首档**（名义 ≤ 50k ⇒ mmr = 0.4%），这样理论爆仓价可以手算核对：
        // capital 100,000 × size_fraction 0.01 × 10x = 保证金 1,000 ⇒ 名义 10,000 ⇒ 数量 100。
        let size = 100.0_f64;
        let mmr = rules::maintenance_rate(size * 89.0);
        assert!(
            (mmr - 0.004).abs() < 1e-15,
            "首档 mmr 应为 0.4%，实得 {mmr}"
        );
        let long_expect = rules::liquidation_price_exact(100.0, 1, 10.0, mmr);
        let short_expect = rules::liquidation_price_exact(100.0, -1, 10.0, mmr);
        assert!(
            (long_expect - 90.361_445_783_132_53).abs() < 1e-9,
            "多单理论爆仓价推导错：{long_expect}"
        );
        assert!(
            (short_expect - 109.561_752_988_047_81).abs() < 1e-9,
            "空单理论爆仓价推导错：{short_expect}"
        );

        // ---- 多单：bar low = 89 越过强平线 90.36 ⇒ 触发，成交价 = 90.36（不是 89）----
        let bars_long = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,89.0,95.0,0,0",
        ];
        let dec_long = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars_long, &dec_long);
        let store = Store::open_ex(&b, &d, None).expect("open long");
        let mut c = cfg();
        c.leverage = 10.0;
        c.size_fraction = 0.01;
        assert_eq!(
            c.liq_trigger,
            rules::LiqTrigger::default(),
            "夹具必须走**缺省**口径（这条判据的内容就是'缺省是什么'）"
        );
        assert_eq!(
            c.liq_trigger,
            rules::LiqTrigger::LiqPrice,
            "缺省应为 liqprice"
        );
        let s = run(&store, &c).expect("run long");
        assert_eq!(s.liquidations, 1, "多单应强平 1 次：{:?}", s.trades);
        let liq = s
            .trades
            .iter()
            .find(|t| t.action == "liquidation")
            .expect("应有 liquidation 流水");
        assert!(
            // 成交价在账本里按 6 位小数落账（`round_size` / `fmt::round_n`）⇒ 容差取 1e-6
            (liq.price - long_expect).abs() <= 1e-6,
            "多单成交价须 = 理论爆仓价 {long_expect}，实得 {}（89 = 旧 extreme 口径）",
            liq.price
        );
        assert!(
            (liq.price - 89.0).abs() > 1e-6,
            "不许再按 bar 极值 89 成交（那就是 B3 要修的偏差）"
        );

        // ---- 空单：bar high = 111 越过强平线 109.56 ⇒ 触发，成交价 = 109.56（不是 111）----
        let bars_short = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,111.0,100.0,105.0,0,0",
        ];
        let dec_short = ["'BTCUSDT','2026-10-01 00:00:00','sell'"];
        let (b2, d2) = fixture(&bars_short, &dec_short);
        let store2 = Store::open_ex(&b2, &d2, None).expect("open short");
        let mut c2 = cfg();
        c2.leverage = 10.0;
        c2.size_fraction = 0.01;
        let s2 = run(&store2, &c2).expect("run short");
        assert_eq!(s2.liquidations, 1, "空单应强平 1 次：{:?}", s2.trades);
        let liq2 = s2
            .trades
            .iter()
            .find(|t| t.action == "liquidation")
            .expect("应有 liquidation 流水");
        assert!(
            (liq2.price - short_expect).abs() <= 1e-6,
            "空单成交价须 = 理论爆仓价 {short_expect}，实得 {}（111 = 旧 extreme 口径）",
            liq2.price
        );
        // 触发集合与 extreme 完全相同（只改成交价）⇒ 复现统计里 n_extreme 记过 1 次
        assert_eq!(
            s2.trades
                .iter()
                .filter(|t| t.action == "liquidation")
                .count(),
            1,
            "只允许一条强平流水"
        );
    }

    #[test]
    fn same_bar_adverse_wick_is_checked_after_the_fill_too() {
        // 成交**之前**没有持仓，故"只查一次"会漏掉开仓当根的插针 ——
        // 而这正是高杠杆最常被扫的形态。本用例钉住"成交后复查"这一步。
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            // 开仓成交在这根的**开盘**（100.0）；同一根的低点 89 越过强平线
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,89.0,95.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.leverage = 10.0;
        let s = run(&store, &c).expect("run");
        assert_eq!(
            s.trades.iter().filter(|t| t.action == "open").count(),
            1,
            "先开仓"
        );
        assert_eq!(s.liquidations, 1, "同一根 bar 内应被强平：{:?}", s.trades);
    }

    /// ══════════════════════════════════════════════════════════════════════════════════
    /// 缺陷单 DEF-20261024-02（2026-10-24）：**同一根 bar 内「强平」与「开盘撮合」的先后**。
    ///
    /// 场景固定为缺陷单 ② 号判据的形状：一根 **开盘 −9%(91) / 最低 −48%(52)** 的 bar +
    /// 一根「上一根已触发止损 ⇒ 决策『本根开盘卖』」的 3x 多单（开仓价 100）。
    /// 3x 的强平线 ≈ `100×(1−1/3)/(1−0.004) ≈ 66.93` ⇒ **开盘价 91 仍在线上、最低 52 远在线下**。
    /// ══════════════════════════════════════════════════════════════════════════════════

    #[test]
    fn close_uses_open_price_when_fill_first() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            // 缺陷单实证那根 bar 的形状（ADA 2025-10-10 21:15：open −9.3% / low −48.6%）
            "'BTCUSDT','2026-10-01 00:02:00',91.0,91.0,52.0,55.0,0,0",
        ];
        let dec = [
            // 00:01 开盘 100 开多（3x）
            "'BTCUSDT','2026-10-01 00:00:00','buy'",
            // 止损/平仓决策：在 00:02 **开盘**成交
            "'BTCUSDT','2026-10-01 00:01:00','sell'",
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.leverage = 3.0;
        // 本用例钉的是**次序**（强平 vs 开盘撮合）—— 成交价断言按极值口径写，
        // 故显式选 extreme（B3 之后缺省是 liqprice，见下面的 `liqprice_fills_*` 用例）。
        c.liq_trigger = rules::LiqTrigger::Extreme;

        // ① **缺省 = fill_first**（老板 2026-10-24 裁决：正确语义当缺省）
        assert_eq!(
            c.liq_order,
            rules::LiqOrder::FillFirst,
            "缺省必须是 fill_first —— 有人改回旧次序，本行立刻判红"
        );
        let s2 = run(&store, &c).expect("run default(fill_first)");
        assert_eq!(
            s2.liquidations, 0,
            "开盘单先成交后已无仓位可强平：{:?}",
            s2.trades
        );
        let close = s2
            .trades
            .iter()
            .find(|t| t.action == "close")
            .unwrap_or_else(|| panic!("应有一条 close 流水：{:?}", s2.trades));
        assert!(
            (close.price - 91.0).abs() < 1e-9,
            "成交价必须是**开盘价** 91，实得 {}（这正是缺陷本体：23.6pp 的差）",
            close.price
        );
        assert!(
            s2.trades.iter().all(|t| t.action != "liquidation"),
            "不应有任何强平：{:?}",
            s2.trades
        );

        // ② **legacy 口径**（仅复现 2026-10-24 之前的 run）：必须仍然复现老行为
        c.liq_order = rules::LiqOrder::LegacyLiqFirst;
        let s = run(&store, &c).expect("run legacy_liq_first");
        assert_eq!(
            s.liquidations, 1,
            "legacy 口径下先按 bar 极值强平：{:?}",
            s.trades
        );
        let liq = s
            .trades
            .iter()
            .find(|t| t.action == "liquidation")
            .expect("应有一条 liquidation 流水");
        assert!(
            (liq.price - 52.0).abs() < 1e-9,
            "legacy 口径成交价 = bar 不利极值 52，实得 {}",
            liq.price
        );
    }

    #[test]
    fn fill_first_liquidates_only_the_remainder() {
        // 同一根 bar，但决策只平**一半**（`close_frac=0.5`）⇒ 预成交后仍有半仓，
        // 剩下的部分必须**照常**被本根极值打掉。判据：次序是「先平 → 再判剩余」，
        // 不是「有平仓单就整根 bar 不判强平」（后者会让高杠杆的插针风险凭空消失）。
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',91.0,91.0,52.0,55.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',NULL",
            "'BTCUSDT','2026-10-01 00:01:00','sell',0.5",
        ];
        let cols = "ts_code, time, action, close_frac";
        let (b, d) = fixture_dec_cols(&bars, cols, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.leverage = 3.0;
        c.liq_order = rules::LiqOrder::FillFirst;
        // 成交价断言按**极值口径**写（本用例钉次序与"剩余仓位照常强平"）⇒ 显式选 extreme
        c.liq_trigger = rules::LiqTrigger::Extreme;
        let s = run(&store, &c).expect("run");
        let close = s
            .trades
            .iter()
            .find(|t| t.action == "reduce")
            .or_else(|| s.trades.iter().find(|t| t.action == "close"))
            .unwrap_or_else(|| panic!("应有减仓/平仓流水：{:?}", s.trades));
        assert!(
            (close.price - 91.0).abs() < 1e-9,
            "减仓部分按开盘价 91 成交，实得 {}",
            close.price
        );
        assert_eq!(
            s.liquidations, 1,
            "剩余半仓仍须被本根极值强平：{:?}",
            s.trades
        );
        let liq = s
            .trades
            .iter()
            .find(|t| t.action == "liquidation")
            .expect("liquidation 流水");
        assert!((liq.price - 52.0).abs() < 1e-9, "剩余仓位按极值 52 了结");
    }

    /// **未建模滑点暴露度**（`crypto.fill_slippage_exposure`，老板 2026-10-24）：
    /// 把"`fill_first` 偏乐观"从争论变成数字 —— 剧烈 bar（振幅 > 阈值）上按开盘价成交的平仓笔数。
    ///
    /// 判据两段牙：
    /// ① 同一根 **−9%/最低 −48%** 的 bar（振幅 (91−52)/91 ≈ **42.9%** > 15%）⇒ 计 1 笔；
    /// ② 一根**平静 bar**（振幅 1%）⇒ `n_close_fills=1` 而 `violent_bar_fills_n=0`（share=0.0）——
    ///    证明它真的在看振幅，不是"有平仓就计"；
    /// ③ 阈值可配：把阈值抬到 0.5 ⇒ 同一根 42.9% 的 bar **不再算剧烈**（观测项随输入走）。
    #[test]
    fn fill_slippage_exposure_counts_violent_bar_open_fills() {
        // ---- ① 剧烈 bar：与缺陷单实证同形 ----
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',91.0,91.0,52.0,55.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy'",
            "'BTCUSDT','2026-10-01 00:01:00','sell'",
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.leverage = 3.0; // 让开盘 91 仍在强平线（≈66.93）之上、最低 52 之下
        let s = run(&store, &c).expect("run");
        assert_eq!(s.fill_slip.n_close_fills, 1, "只有一笔平仓");
        assert_eq!(
            s.fill_slip.violent_bar_fills_n, 1,
            "振幅 42.9% > 15% ⇒ 该笔计入未建模滑点暴露"
        );
        assert_eq!(s.fill_slip.share(), Some(1.0));
        assert!((s.fill_slip.threshold - 0.15).abs() < 1e-12, "缺省阈值 15%");

        // 阈值可配：抬到 50% ⇒ 同一根 bar 不算剧烈
        let mut c2 = c;
        c2.violent_bar_threshold = 0.5;
        let s2 = run(&store, &c2).expect("run thr=0.5");
        assert_eq!(s2.fill_slip.n_close_fills, 1);
        assert_eq!(
            s2.fill_slip.violent_bar_fills_n, 0,
            "阈值 50% ⇒ 42.9% 不算剧烈（观测项必须随输入走）"
        );
        assert_eq!(s2.fill_slip.share(), Some(0.0));

        // ---- ② 平静 bar：振幅 1% ⇒ 计入分母但不计入暴露 ----
        let calm_bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.5,99.5,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.5,99.5,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',100.0,100.5,99.5,100.0,0,0",
        ];
        let calm_dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy'",
            "'BTCUSDT','2026-10-01 00:01:00','sell'",
        ];
        let (cb, cd) = fixture(&calm_bars, &calm_dec);
        let cstore = Store::open_ex(&cb, &cd, None).expect("open");
        let sc = run(&cstore, &cfg()).expect("run calm");
        assert_eq!(sc.fill_slip.n_close_fills, 1, "平静 bar 上也有 1 笔平仓");
        assert_eq!(
            sc.fill_slip.violent_bar_fills_n, 0,
            "振幅 1% ⇒ 不计入暴露（不是「有平仓就计」）"
        );
        assert_eq!(sc.fill_slip.share(), Some(0.0));

        // ---- ③ 完全没有平仓 ⇒ share = None（"0%"与"没有样本"必须分开） ----
        let only_open = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,99.0,100.0,0,0",
        ];
        let open_dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (ob, od) = fixture(&only_open, &open_dec);
        let ostore = Store::open_ex(&ob, &od, None).expect("open");
        let so = run(&ostore, &cfg()).expect("run no-close");
        assert_eq!(so.fill_slip.n_close_fills, 0);
        assert_eq!(so.fill_slip.violent_bar_fills_n, 0);
        assert_eq!(
            so.fill_slip.share(),
            None,
            "没有平仓样本 ⇒ null，不许糊成 0.0"
        );
    }

    #[test]
    fn one_x_long_never_liquidates() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,10.0,10.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run"); // leverage = 1
        assert_eq!(s.liquidations, 0, "1x 多单跌 90% 不豁免强平是错的");
    }

    #[test]
    fn max_positions_blocks_new_symbols_but_not_adds() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,99.0,100.0,0,0",
            "'ETHUSDT','2026-10-01 00:00:00',50.0,51.0,49.0,50.0,0,0",
            "'ETHUSDT','2026-10-01 00:01:00',50.0,51.0,49.0,50.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy'",
            "'ETHUSDT','2026-10-01 00:00:00','buy'",
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.max_positions = 1;
        // 目标语义（2026-11-02）：默认 0.5 会让第二笔撞资金闸（50%+50%>100%），
        // 本用例验的是**槽位**，把它降到 0.25 让"该不该开"只由 max_positions 决定。
        c.size_fraction = 0.25;
        let s = run(&store, &c).expect("run");
        assert_eq!(
            s.trades.len(),
            1,
            "只应开 1 个槽：trades={:?} rejects={:?}",
            s.trades,
            s.rejects
        );
        assert!(
            s.rejects.iter().any(|r| r.reason.contains("仓位已满")),
            "{:?}",
            s.rejects
        );
    }

    #[test]
    fn equity_series_is_daily_and_ends_with_final_state() {
        let bars = [
            "'BTCUSDT','2026-10-01 23:59:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-02 00:01:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-03 00:01:00',100.0,101.0,99.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 23:58:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        let dates: Vec<&str> = s.equity.iter().map(|(d, _, _)| d.as_str()).collect();
        assert!(dates.contains(&"2026-10-01"), "{dates:?}");
        assert!(dates.contains(&"2026-10-02"), "{dates:?}");
        assert_eq!(dates.last(), Some(&"2026-10-03"), "末条应为区间末日");
    }

    /// 🔴 **`equity[D]` 必须用 `close[D]` 计价，不能用下一根的收盘**（2026-10-02 修的真 bug）。
    ///
    /// 原实现日切时用 `marks` 记账，而 `marks` 已在循环开头被更新成**新一天第一根**的收盘
    /// —— 于是 `equity[D]` 实际是 `close[D+1]` 的市值，**日期标签整体前移一根 bar**。
    /// 症状隐蔽：能跑、总收益/回撤也像样（值序列本身合法，只是错位），
    /// 但按日期 join 基准或算日收益时**会拿到前视**。
    ///
    /// 发现方式：与 `returns_oracle` 跨实现对拍时，重建检验差了 **9.5%**。
    /// 这里用"价格逐日翻倍"的构造把错位放大成 2 倍差 —— 若哪天有人把实现改回去，这条必红。
    #[test]
    fn equity_uses_same_day_close_not_next_day() {
        // 三根 bar 分属三天，收盘价 100 / 200 / 400（每天翻倍）。
        // 决策在第一根之前 → next_close 成交在第一根收盘 100。
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-02 00:00:00',200.0,200.0,200.0,200.0,0,0",
            "'BTCUSDT','2026-10-03 00:00:00',400.0,400.0,400.0,400.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-09-30 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.size_fraction = 1.0;
        c.max_positions = 1;
        c.funding_enabled = false;
        // ⚠️ 费用必须归零：`cfg()` 的 taker=0.0005 + size_fraction=1.0 会让
        // "本金 100000 刚好买满 + 手续费 50" 超支 → **拒单**（成交为空、权益恒为现金），
        // 测出来的就不是"计价用哪根收盘"了。
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.slippage = 0.0;
        let s = run(&store, &c).expect("run");
        let eq: Vec<(&str, f64)> = s.equity.iter().map(|(d, _, v)| (d.as_str(), *v)).collect();
        let get = |day: &str| eq.iter().find(|(d, _)| *d == day).map(|(_, v)| *v);

        // 成交价 100（第一根收盘）→ 当天市值 = 本金（残余现金 ≈0，6 位小数截断量级）
        let d1 = get("2026-10-01").expect("10-01 应有权益");
        assert!(
            (d1 - 100_000.0).abs() < 1e-6,
            "10-01 权益应为 100000（= 本金，当天刚以 100 成交），实得 {d1}"
        );
        // 10-02 收盘 200 → 市值翻倍
        let d2 = get("2026-10-02").expect("10-02 应有权益");
        assert!(
            (d2 - 200_000.0).abs() < 1e-6,
            "10-02 权益应为 200000（收盘 200），实得 {d2}；\
             若为 400000 说明又变成用次日收盘计价了。\n序列={eq:?}\n成交={:?}",
            s.trades
        );
        // 10-03 收盘 400 → 再翻倍
        let d3 = get("2026-10-03").expect("10-03 应有权益");
        assert!(
            (d3 - 400_000.0).abs() < 1e-6,
            "10-03 权益应为 400000，实得 {d3}"
        );
    }

    /// 🔴 **交替边沿（0/1 信号翻转）做不了空** —— 加密决策语义最容易误解的一点。
    ///
    /// 引擎的协议是「每条决策朝目标走**一步**」：`sell` 在持多时是**平多**（不是反手开空）。
    /// 故 `buy, sell, buy, sell…` 的实测序列是
    /// `open buy → close sell → open buy → close sell`，**永远不出现空仓**。
    ///
    /// 2026-10-02 实测发现：文档此前写成「`sell`=目标持空 → 0 状态是持空，
    /// 0/1 翻转天然就是多空翻转策略」—— **是错的**（策略层 1h×2 年实跑的
    /// `positions.direction` 恒为 long 才暴露出来）。本测试把正确语义钉死。
    #[test]
    fn alternating_edges_never_open_short() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-02 00:00:00',90.0,90.0,90.0,90.0,0,0",
            "'BTCUSDT','2026-10-03 00:00:00',80.0,80.0,80.0,80.0,0,0",
            "'BTCUSDT','2026-10-04 00:00:00',70.0,70.0,70.0,70.0,0,0",
            "'BTCUSDT','2026-10-05 00:00:00',60.0,60.0,60.0,60.0,0,0",
        ];
        // ⚠️ 四条决策必须落在**各自不同的 bar** —— 同刻决策会按「卖先于买」重排，
        // 看到的序列就不是交替边沿的真实行为了（见 state.rs 的同名注释）。
        let dec = [
            "'BTCUSDT','2026-09-30 00:00:00','buy'",
            "'BTCUSDT','2026-10-01 00:00:00','sell'",
            "'BTCUSDT','2026-10-02 00:00:00','buy'",
            "'BTCUSDT','2026-10-03 00:00:00','sell'",
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        let pairs: Vec<(&str, &str)> = s
            .trades
            .iter()
            .map(|t| (t.action.as_str(), t.side.as_str()))
            .collect();
        assert_eq!(
            pairs,
            vec![
                ("open", "buy"),
                ("close", "sell"),
                ("open", "buy"),
                ("close", "sell")
            ],
            "交替边沿应只在「多/空仓」间切换；出现 (open, sell) 说明语义变了"
        );
    }

    /// 连发两条 `sell`（先平多、再开空）**可以**做空 —— 与上一条互为对照。
    #[test]
    fn two_consecutive_sells_open_short() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-02 00:00:00',90.0,90.0,90.0,90.0,0,0",
            "'BTCUSDT','2026-10-03 00:00:00',80.0,80.0,80.0,80.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-09-30 00:00:00','buy'",
            "'BTCUSDT','2026-10-01 00:00:00','sell'",
            "'BTCUSDT','2026-10-01 12:00:00','sell'",
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        let pairs: Vec<(&str, &str)> = s
            .trades
            .iter()
            .map(|t| (t.action.as_str(), t.side.as_str()))
            .collect();
        assert!(
            pairs.contains(&("open", "sell")),
            "连发两条 sell 应能开空，实得 {pairs:?}"
        );
    }

    #[test]
    fn emit_state_writes_crypto_contract_three_files() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-02 00:00:00',110.0,111.0,109.0,110.0,0,0",
            "'BTCUSDT','2026-10-03 00:00:00',120.0,121.0,119.0,120.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-09-30 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let dir = std::env::temp_dir().join(format!(
            "adata_crypto_state_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let mut c = cfg();
        c.emit_state = Some(dir.to_string_lossy().replace('\\', "/"));
        let s = run(&store, &c).expect("run");
        let si = s.state.as_ref().expect("emit_state 应回填 state 信息");
        assert!(
            si.trades > 0 && si.positions > 0 && si.equity_days > 0,
            "{si:?}"
        );

        // 列契约：加密版**必须**有 direction / size / margin，
        // 且**不得**混入 A 股特征列（串契约 = 下游按 A 股语义解读 = 静默错）
        let con = Connection::open_in_memory().unwrap();
        let cols = |name: &str| -> Vec<String> {
            let p = dir.join(format!("{name}.parquet"));
            let p = p.to_string_lossy().replace('\\', "/").replace('\'', "''");
            let sql =
                format!("SELECT column_name FROM (DESCRIBE (SELECT * FROM read_parquet('{p}')))");
            let mut stmt = con.prepare(&sql).unwrap();
            let mut rows = stmt.query([]).unwrap();
            let mut out: Vec<String> = Vec::new();
            while let Some(row) = rows.next().unwrap() {
                out.push(row.get::<_, String>(0).unwrap());
            }
            out
        };
        let has = |v: &[String], k: &str| v.iter().any(|x| x == k);
        let pos_cols = cols("positions");
        for k in ["direction", "size", "margin", "mark_price", "unrealized"] {
            assert!(has(&pos_cols, k), "positions 缺 {k}: {pos_cols:?}");
        }
        for leak in ["ts_code", "qty", "entry_date", "defers"] {
            assert!(
                !has(&pos_cols, leak),
                "positions 混入了 A 股特征列 {leak}（契约串了）: {pos_cols:?}"
            );
        }
        let tr_cols = cols("trades");
        assert!(has(&tr_cols, "symbol"), "trades 应有 symbol: {tr_cols:?}");
        assert!(
            !has(&tr_cols, "defers"),
            "trades 不该有 defers: {tr_cols:?}"
        );
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn open_rejects_and_changes_nothing_when_margin_insufficient() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,99.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        // 加密允许**小数仓位**，所以"钱少"本身不构成拒单 —— 真正的边界是
        // **取整到 6 位后为 0**（margin×lev/price < 0.5e-6）。这里用它来验 fail-closed。
        c.capital = 1e-6;
        let s = run(&store, &c).expect("run");
        assert!(s.trades.is_empty(), "{:?}", s.trades);
        assert!(
            s.rejects
                .iter()
                .any(|r| r.reason.contains("不足最小下单量")),
            "应显式拒单并说明原因：{:?}",
            s.rejects
        );
        assert!((s.cash_final - 1e-6).abs() < 1e-18, "失败不得动现金");
    }

    #[test]
    fn decision_beyond_last_bar_is_rejected_explicitly() {
        let bars = ["'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0"];
        let dec = ["'BTCUSDT','2026-10-01 01:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        assert!(s.trades.is_empty());
        assert!(
            s.rejects[0].reason.contains("区间末端"),
            "{}",
            s.rejects[0].reason
        );
    }

    #[test]
    fn decisions_for_symbols_without_bars_fail_fast_not_silently() {
        // 决策全落在没有行情的标的上 → **没有可跑的东西**，应显式报错而不是
        // 产出一份"0 成交、权益一条直线"的空报告（后者看着像"策略没信号"，会误导）。
        let bars = ["'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0"];
        let dec = ["'ETHUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let e = run(&store, &cfg()).expect_err("应报错");
        assert!(
            e.contains("没有任何行情") || e.contains("没有 buy/sell"),
            "错误文案要能解释清楚：{e}"
        );
    }

    #[test]
    fn multi_symbol_fills_use_own_symbol_prices() {
        // 🔴 回归用例（2026-10-02 真实跑批抓到）：同一时刻时间轴上有两根 bar 时，
        // 撮合必须用**决策自己标的**的那根，而不是"循环到的那根"。
        // 首版用错了，ETHUSDT 按 BTCUSDT 的价格成交（端到端实测 ETH 成交价 83481 = BTC 价位）。
        // 两个标的价位刻意差 100 倍：串价一眼可见。
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',80000.0,80100.0,79900.0,80000.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',80000.0,80100.0,79900.0,80000.0,0,0",
            "'ETHUSDT','2026-10-01 00:00:00',800.0,801.0,799.0,800.0,0,0",
            "'ETHUSDT','2026-10-01 00:01:00',800.0,801.0,799.0,800.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy'",
            "'ETHUSDT','2026-10-01 00:00:00','buy'",
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        // 默认定仓 = 权益 × size_fraction（2026-11-02 裁决 B）：0.5 两笔会把资金用满 ⇒ 第二笔被资金闸拒。
        // 本用例验的是「各标的用自己那根 bar 的价」，不是定仓边界 ⇒ 系数降到 0.4。
        let mut c = cfg();
        c.size_fraction = 0.4; // 两个标的各 40% 目标（80% 总），装得下
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 2, "{:?}", s.rejects);
        for t in &s.trades {
            match t.symbol.as_str() {
                "BTCUSDT" => assert!(
                    (t.price - 80_000.0).abs() < 1e-6,
                    "BTC 成交价应为 80000，实得 {}",
                    t.price
                ),
                "ETHUSDT" => assert!(
                    (t.price - 800.0).abs() < 1e-6,
                    "ETH 成交价应为 800（不是 BTC 的 80000！），实得 {}",
                    t.price
                ),
                other => panic!("未知标的 {other}"),
            }
        }
        // 数量按**各自的价格**自洽：名义额 = size×price 应落在自己的保证金预算内。
        // ⚠️ `size_fraction` 是「**当时可用现金**」的比例，不是初始资金的比例 ——
        // 各标的按**自己的**那份预算（= 权益 × size_fraction ≈ 4 万）开仓；第二笔的权益已被
        // 第一笔的手续费压低几十块，所以判据留 100 元的容差。
        // 关键判据是"价用对了"：BTC 0.5 个 × 8 万、ETH 50 个 × 800（串价会明显对不上）。
        for t in &s.trades {
            let notional = t.size * t.price;
            assert!(
                (notional - 40_000.0).abs() < 100.0,
                "{} 名义额 {notional} 应≈自己的预算 40000（权益 × 0.4）",
                t.symbol
            );
        }
        let btc = s.trades.iter().find(|t| t.symbol == "BTCUSDT").unwrap();
        let eth = s.trades.iter().find(|t| t.symbol == "ETHUSDT").unwrap();
        assert!(
            (btc.size - 40_000.0 / 80_000.0).abs() < 1e-6,
            "BTC size={} 应为 40000/80000=0.5",
            btc.size
        );
        assert!(
            (eth.size - 40_000.0 / 800.0).abs() < 1.0,
            "ETH size={} 应≈40000/800=50（若按 BTC 价算会是 0.5，串价一眼可见）",
            eth.size
        );
    }

    #[test]
    fn annualization_is_365() {
        assert_eq!(bars_per_year(), 365, "加密 365 天，A 股 244 —— 不可混用");
    }

    // ---------------------------------------------------------------- 真实资金费

    /// 造 funding parquet（列契约 = `crypto query --dataset funding` 的导出列）
    fn funding_fixture(rows_in: &[&str]) -> String {
        let dir = std::env::temp_dir().join(format!(
            "adata_cryptofund_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let f = dir.join("funding.parquet");
        let con = Connection::open_in_memory().unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(symbol, funding_time, funding_rate, mark_price)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(rows_in),
                f.to_string_lossy().replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        f.to_string_lossy().to_string()
    }

    #[test]
    fn real_funding_uses_table_rates_and_mark_price() {
        // 用**表里的费率与标记价**（不是 bar 收盘价），且只结**持仓期内**的
        let bars = [
            "'BTCUSDT','2026-10-01 07:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 08:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 09:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        // 决策 07:00 → 成交 08:00 开盘（开仓**在** 08:00 那次结算之后 → 不付那一次）
        let dec = ["'BTCUSDT','2026-10-01 07:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let fund = funding_fixture(&[
            // 08:00 那次不该收（仓还没开）；09:00 那次该收
            "'BTCUSDT','2026-10-01 08:00:00',0.0001,100.0",
            "'BTCUSDT','2026-10-01 09:00:00',0.0002,100.0",
        ]);
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding = Some(fund);
        c.leverage = 1.0;
        let s = run(&store, &c).expect("run");
        let size = round_n(50_000.0 / 100.0, 6); // 500
        // 只结 09:00 那次：500 × 100 × 0.0002 = 10
        assert!(
            (s.funding_paid - round_n(size * 100.0 * 0.0002, 6)).abs() < 1e-4,
            "funding_paid={} 期望约 {}",
            s.funding_paid,
            size * 100.0 * 0.0002
        );
    }

    /// 🔴 **DEF-20261022-20 的最小可复现用例（1 标的 / 1 天 / 1 个结算点 / 手算逐位对齐）**。
    ///
    /// 场景刻意让 **结算时的标记价（250）≠ 开仓价（100）**，这是那次"独立复算与引擎差
    /// 6~7.5 倍"的根因：复核脚本用**开仓价**当名义额，而账本用**结算时刻的 mark_price**。
    /// 持仓两个月的标的价格涨 2.5 倍时，两者本就该差 2.5 倍。
    ///
    /// 手算：size = 50000/100 = 500 币，多头；结算 rate = −0.002、mark = 250
    ///   ⇒ payment = 500 × 250 × (−0.002) = **−250** ⇒ `funding_paid = −250`（净收 250）。
    /// 若把 mark 换成开仓价 100（旧复核口径）会得 −100 —— 5 倍偏差，本用例能当场判红。
    #[test]
    fn funding_minimum_case_hand_computed_matches_engine() {
        let bars = [
            "'BTCUSDT','2026-10-01 07:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 08:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 09:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 07:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let fund = funding_fixture(&[
            // 08:00 那次结算发生在开仓**之前** ⇒ 不该收（本用例里仓在 08:00 成交时建立）
            "'BTCUSDT','2026-10-01 08:00:00',-0.002,250.0",
            // 09:00 那次该收：500 币 × 250 × (−0.002) = −250（账户收钱）
            "'BTCUSDT','2026-10-01 09:00:00',-0.002,250.0",
        ]);
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding = Some(fund);
        c.leverage = 1.0;
        let s = run(&store, &c).expect("run");
        let size = round_n(50_000.0 / 100.0, 6); // 500 币
        let want = size * 250.0 * -0.002; // −250
        let rel = (s.funding_paid - want).abs() / want.abs();
        assert!(
            rel <= 1e-9,
            "手算 {want}（=500×250×−0.002）vs 引擎 {}，相对误差 {rel:.3e} 超 1e-9",
            s.funding_paid
        );
        // 逐标的分解必须同时给出（"这笔钱是谁的"不能只留一个总数）
        assert_eq!(s.funding_by_symbol.len(), 1);
        let (amt, n) = s.funding_by_symbol["BTCUSDT"];
        assert!((amt - want).abs() / want.abs() <= 1e-9, "逐标的金额 {amt}");
        assert_eq!(n, 1, "只结 1 笔");
    }

    /// 🔴 **1h 一结的合约：一天 24 笔就结 24 次**（DEF-20261022-20 的第二根刺）。
    ///
    /// 实测 `LABUSDT` 2026-06 整月是 1h 间隔、单次费率 −0.1%~−2%（Binance 公开接口
    /// `/fapi/v1/fundingRate` 原样记录）。若谁把费率当"per-8h"、或按"一天 3 次"折算，
    /// 就会少算 8 倍 —— 这条用例把"**按表里实际时刻逐笔结**"钉死。
    #[test]
    fn funding_settles_every_hourly_row_not_three_times_a_day() {
        let bars = [
            "'BTCUSDT','2026-09-30 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-02 00:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-09-30 00:00:00','buy'"]; // 成交在下一根 bar（10-01 00:00）
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        // 覆盖性守卫要求表覆盖 bars 首尾（头/尾各容忍 24h）：起点放 09-30 08:00（此刻无仓）
        let mut rows_v: Vec<String> = vec!["'BTCUSDT','2026-09-30 08:00:00',0.0,250.0".into()];
        // 10-01 01:00 ~ 10-02 00:00 逐小时 24 笔（10-01 00:00 那笔在开仓之前，单独放一行）
        rows_v.push("'BTCUSDT','2026-10-01 00:00:00',-0.002,250.0".into());
        for h in 1..=23 {
            rows_v.push(format!("'BTCUSDT','2026-10-01 {h:02}:00:00',-0.002,250.0"));
        }
        rows_v.push("'BTCUSDT','2026-10-02 00:00:00',-0.002,250.0".into());
        let refs: Vec<&str> = rows_v.iter().map(|s| s.as_str()).collect();
        let fund = funding_fixture(&refs);
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding = Some(fund);
        c.leverage = 1.0;
        let s = run(&store, &c).expect("run");
        let size = round_n(50_000.0 / 100.0, 6);
        // 10-01 01:00 ~ 10-02 00:00 共 24 笔；10-01 00:00 那笔在开仓瞬间之前 ⇒ 不计
        let want = size * 250.0 * -0.002 * 24.0;
        let rel = (s.funding_paid - want).abs() / want.abs();
        assert!(
            rel <= 1e-9,
            "应结 24 笔（合计 {want}），实得 {}（少 8 倍 = 按 3 次/天折算过的典型形状）",
            s.funding_paid
        );
        assert_eq!(s.funding_by_symbol["BTCUSDT"].1, 24, "逐标的笔数须为 24");
    }

    #[test]
    fn real_funding_is_signed_short_receives_when_rate_positive() {
        // 正费率 = **多头付**；空头应收钱（funding_paid 为负）
        let bars = [
            "'BTCUSDT','2026-10-01 07:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 08:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 09:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 07:00:00','sell'"]; // 开空
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let fund = funding_fixture(&["'BTCUSDT','2026-10-01 09:00:00',0.0002,100.0"]);
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding = Some(fund);
        c.leverage = 1.0;
        let s = run(&store, &c).expect("run");
        assert!(
            s.funding_paid < 0.0,
            "空头在正费率下应**收**资金费，实得 {}",
            s.funding_paid
        );
    }

    #[test]
    fn real_funding_covers_settlements_that_fall_inside_a_bar_gap() {
        // 1m 数据常有缺口：bar 从 07:00 直接跳到 10:00，中间 08:00/09:00 两次结算
        // 必须**两次都结**（半开区间 (last_t, t] 覆盖），不能因为"没有对应 bar"漏掉
        let bars = [
            "'BTCUSDT','2026-10-01 07:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 10:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 06:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let fund = funding_fixture(&[
            "'BTCUSDT','2026-10-01 08:00:00',0.0001,100.0",
            "'BTCUSDT','2026-10-01 09:00:00',0.0001,100.0",
        ]);
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding = Some(fund);
        c.leverage = 1.0;
        let s = run(&store, &c).expect("run");
        let size = round_n(50_000.0 / 100.0, 6);
        let want = round_n(size * 100.0 * 0.0001 * 2.0, 6);
        assert!(
            (s.funding_paid - want).abs() < 1e-4,
            "缺口内两次结算都应结：实得 {} 期望 {want}",
            s.funding_paid
        );
    }

    /// 🔴 **资金费游标跨多次时刻推进仍逐位正确**（2026-10-02 审查 rust-strategy-06 修）。
    ///
    /// 原实现每次时刻推进都对**整个** series 线性扫一遍（升序表 ⇒ 已结过的部分每 bar 白扫），
    /// 实测边际 4.3 ns/行/bar，外推 1m × 2 年 × 5 持仓 ≈ **47 秒**纯开销。
    /// 改成每标的单调右移的游标后，必须保证：**每笔结算恰好结一次、不漏不重**。
    ///
    /// 本用例刻意让结算散落在**多次**时刻推进上（3 根日线 × 5 笔结算）——
    /// 游标写错（比如忘了 break、或越过后回头）在这里会立刻显形。
    #[test]
    fn funding_cursor_is_exact_across_multiple_time_advances() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-02 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-03 00:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-09-30 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let fund = funding_fixture(&[
            // 落在 (10-01, 10-02] 的两笔
            "'BTCUSDT','2026-10-01 08:00:00',0.0001,100.0",
            "'BTCUSDT','2026-10-01 16:00:00',0.0001,100.0",
            // 落在 (10-02, 10-03] 的两笔
            "'BTCUSDT','2026-10-02 08:00:00',0.0001,100.0",
            "'BTCUSDT','2026-10-02 16:00:00',0.0001,100.0",
            // 10-03 08:00 > 最后一根 bar(10-03 00:00) ⇒ **不该被结**
            "'BTCUSDT','2026-10-03 08:00:00',0.0001,100.0",
        ]);
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding = Some(fund);
        c.leverage = 1.0;
        let s = run(&store, &c).expect("run");
        let size = round_n(50_000.0 / 100.0, 6);
        // 恰好 4 笔（第 5 笔还没到结算时刻）
        let want = round_n(size * 100.0 * 0.0001 * 4.0, 6);
        assert!(
            (s.funding_paid - want).abs() < 1e-4,
            "应恰好结 4 笔（第 5 笔晚于末根 bar，不该结）：实得 {} 期望 {want}",
            s.funding_paid
        );
    }

    #[test]
    fn funding_charges_all_held_symbols_not_only_the_current_bar_symbol() {
        // 🔴 回归用例：首版按"当前 bar 的标的"结算 → 同一时刻另一标的若没有 bar，
        // 它那次结算就整笔漏掉。资金费是"持仓就要付"，与"谁的 bar 走到这里"无关。
        let bars = [
            "'BTCUSDT','2026-10-01 07:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 08:00:00',100.0,100.0,100.0,100.0,0,0",
            "'ETHUSDT','2026-10-01 07:00:00',100.0,100.0,100.0,100.0,0,0",
            // ⚠️ ETH **没有** 08:00 这根 bar（模拟真实缺口）
            "'ETHUSDT','2026-10-01 09:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 06:00:00','buy'",
            "'ETHUSDT','2026-10-01 06:00:00','buy'",
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let fund = funding_fixture(&[
            "'BTCUSDT','2026-10-01 08:00:00',0.0001,100.0",
            "'ETHUSDT','2026-10-01 08:00:00',0.0001,100.0",
        ]);
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding = Some(fund);
        c.leverage = 1.0;
        // 默认定仓 = 权益 × size_fraction（2026-11-02 裁决 B）：0.5 两笔会用满资金 ⇒ 第二笔被拒；
        // 本用例验的是「资金费按持仓结算」，不是定仓边界 ⇒ 系数 0.4（两笔共 80% 权益）。
        c.size_fraction = 0.4;
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 2, "{:?}", s.rejects);
        // 两个标的都该被收：BTC 名义 ~40000、ETH 名义 ~40000（权益基数，各自独立）
        assert!(
            s.funding_paid > 0.0,
            "两个持仓都该付费，实得 {}",
            s.funding_paid
        );
        // ETH 那笔必须在内：若只结当前 bar 的标的，ETH 会被整笔漏掉
        let per = |n: f64| round_n(n * 100.0 * 0.0001, 6);
        let btc_notional = s
            .trades
            .iter()
            .find(|t| t.symbol == "BTCUSDT")
            .unwrap()
            .size
            * 100.0;
        let eth_notional = s
            .trades
            .iter()
            .find(|t| t.symbol == "ETHUSDT")
            .unwrap()
            .size
            * 100.0;
        let want = round_n((btc_notional + eth_notional) * 0.0001, 6);
        assert!(
            (s.funding_paid - want).abs() < 1e-3,
            "应两标的都收：实得 {} 期望 {want}（BTC {} + ETH {}）",
            s.funding_paid,
            per(btc_notional / 100.0 * 100.0),
            per(eth_notional / 100.0 * 100.0)
        );
    }

    #[test]
    fn missing_symbol_in_funding_table_is_rejected_not_silently_zero() {
        // 静默按 0 费率计的后果：回测跑完、指标自洽，但成本项整块缺失 —— 必须 fail-closed
        let bars = [
            "'BTCUSDT','2026-10-01 07:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 08:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 07:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        // 表里只有 ETHUSDT，决策要的是 BTCUSDT
        let fund = funding_fixture(&["'ETHUSDT','2026-10-01 08:00:00',0.0001,100.0"]);
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding = Some(fund);
        let e = run(&store, &c).expect_err("应拒单");
        assert!(e.contains("没有这些标的") && e.contains("BTCUSDT"), "{e}");
    }

    #[test]
    fn funding_table_not_covering_backtest_window_is_rejected_not_silently_zero() {
        // B2（2026-10-02 交付评估）：表里"有标的"≠"覆盖了回测区间"。
        // 表外区间原先**静默按 0 费率**（实测 BTC 1d 2019~2026 + 表 2024-10 起
        // = 71.7% 区间无费、年化稀释 3.53×，而 funding_mode 仍报 real）→ 必须 fail-closed。
        let bars = [
            "'BTCUSDT','2026-01-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-06-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-01-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        // 表起点 2026-03-01 **晚于**首根 bar 2026-01-01 → 头部缺口
        let fund = funding_fixture(&[
            "'BTCUSDT','2026-03-01 00:00:00',0.0001,100.0",
            "'BTCUSDT','2026-06-01 00:00:00',0.0001,100.0",
        ]);
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding = Some(fund);
        let e = run(&store, &c).expect_err("区间未覆盖应拒跑");
        assert!(
            e.contains("未覆盖回测区间") && e.contains("BTCUSDT") && e.contains("头缺"),
            "拒跑理由须点明区间覆盖：{e}"
        );
    }

    #[test]
    fn funding_table_covering_window_is_accepted_with_tail_gap_under_a_day() {
        // 反向判据（防"一律拒"）：表覆盖首末、尾部只缺"尚未发生的结算"（≤24h）时必须放行，
        // 且缺口前的结算照收 —— 否则跑到当下的回测会被误拒。
        let bars = [
            "'BTCUSDT','2026-01-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-01-01 01:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-01-02 06:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-01-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        // 表起点 = 首根 bar；末条比 bar 末根早 6h（<24h）→ 放行
        let fund = funding_fixture(&[
            "'BTCUSDT','2026-01-01 00:00:00',0.0001,100.0",
            "'BTCUSDT','2026-01-02 00:00:00',0.0001,100.0",
        ]);
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding = Some(fund);
        c.leverage = 1.0;
        let s = run(&store, &c).expect("覆盖区间应放行");
        assert!(
            s.funding_paid > 0.0,
            "尾部 6h 缺口内的既有结算仍须计入：{}",
            s.funding_paid
        );
    }

    #[test]
    fn funding_path_that_does_not_exist_is_bad_args() {
        let bars = [
            "'BTCUSDT','2026-10-01 07:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 08:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 07:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.funding = Some(r"E:\A-data\_no_such_funding_file.parquet".to_string());
        let e = run(&store, &c).expect_err("应报错");
        assert!(e.contains("路径不存在"), "{e}");
    }

    #[test]
    fn fixed_rate_path_still_works_when_no_funding_table_given() {
        // 回归：不给 --funding 时，固定费率兜底路径行为不变
        let bars = [
            "'BTCUSDT','2026-10-01 07:59:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 08:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 16:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 07:58:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding_rate = 0.0001;
        c.leverage = 1.0;
        let s = run(&store, &c).expect("run");
        let size = round_n(50_000.0 / 100.0, 6);
        // 08:00 与 16:00 两次槽位
        assert!(
            (s.funding_paid - round_n(size * 100.0 * 0.0001 * 2.0, 6)).abs() < 1e-4,
            "固定费率兜底路径：{}",
            s.funding_paid
        );
    }

    // =====================================================================
    // 杠杆/强平口径加固（2026-10-23，杠杆体系 P0/P1）——
    // 每条判据都能**变红**：把它测的那个开关关掉/接错，用例直接失败。
    // =====================================================================

    /// 写一份临时 JSON（元数据表），返回绝对路径。
    fn tmp_json(tag: &str, body: &str) -> String {
        let p = std::env::temp_dir().join(format!(
            "adata_crypto_meta_{}_{}_{}.json",
            tag,
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::write(&p, body.as_bytes()).expect("写临时 JSON");
        p.to_string_lossy().to_string()
    }

    /// P0-3 判据 ①（老板口径）：**关开关时同 weight 不同 leverage 的读数逐位相同**。
    ///
    /// 若有人把 leverage 接进名义计算（路线 3 的"顺手改"），本用例当场红。
    #[test]
    fn notional_lev_off_means_leverage_does_not_change_notional_or_equity() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',103.0,103.0,103.0,103.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',0.15",
            "'BTCUSDT','2026-10-01 00:01:00','sell',0.0",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let run_with = |lev: f64| {
            let store = Store::open_ex(&b, &d, None).expect("open");
            let mut c = cfg();
            c.capital = 100_000.0;
            c.taker_rate = 0.0;
            c.maker_rate = 0.0;
            c.leverage = lev;
            run(&store, &c).expect("run")
        };
        let a = run_with(1.0);
        let b10 = run_with(10.0);
        // 成交数量/价格逐位相同（杠杆只影响保证金占用）
        assert_eq!(a.trades.len(), b10.trades.len());
        for (x, y) in a.trades.iter().zip(b10.trades.iter()) {
            assert_eq!(x.size, y.size, "成交量不该随 leverage 变");
            assert_eq!(x.price, y.price);
        }
        // 权益曲线逐位相同 —— 这就是"同 weight 不同 leverage 读数不变"的机器判据
        assert_eq!(a.equity.len(), b10.equity.len());
        for ((d1, _, v1), (d2, _, v2)) in a.equity.iter().zip(b10.equity.iter()) {
            assert_eq!(d1, d2);
            assert_eq!(
                v1, v2,
                "权益必须逐位相同（date={d1}）：lev1={v1} lev10={v2}"
            );
        }
    }

    /// **2026-11-02 移除 `notional_lev`（老板裁决 A）**：它名字里有 "lev" 却不是杠杆，是 `weight` 的乘数
    /// —— 正是"杠杆"被搞混的第二来源。现在杠杆只有一个意思（交易所整数杠杆）。
    /// 本用例钉住"能力真的没了"：命令行不再接受 `--notional-lev`（`main.rs` 的解析层没有该臂），
    /// 引擎的 `CryptoCfg` 也没有该字段（编译期即证）。要放大名义请写 `frac` + `leverage` 或抬 `weight`。
    #[test]
    fn notional_lev_flag_removed_and_replaced_by_frac_times_leverage() {
        // 等价性：frac=0.3 + leverage=2 ⇒ 名义 = 权益×0.3×2 = 0.6 倍权益（与旧 weight=0.15×notional_lev=4 同值）
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',NULL,0.3"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight, frac", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.leverage = 2.0;
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 1, "{:?}", s.rejects);
        let notional = s.trades[0].size * s.trades[0].price;
        assert!(
            (notional - 60_000.0).abs() < 0.5,
            "frac=0.3 × 杠杆 2 ⇒ 名义应 ≈60000，实际 {notional}"
        );
    }

    /// **2026-11-02 交易口径统一 P1 判据**：组合级敞口必须是"各仓名义之和 ÷ 净值"，
    /// 而不是"单笔最大"。
    ///
    /// 构造：两个标的各 `weight=0.6` ⇒ 同一时刻组合敞口 = 1.2 倍净值；
    /// 而 `sizing.max_notional_over_equity`（单笔）仍然是 0.6。
    /// ⇒ 若有人把 `book.gross_peak` 实现成"逐笔最大值"，本用例当场红（0.6 ≠ 1.2）。
    /// 保证金侧同时钉住：`leverage=2` ⇒ 锁定量 = 名义/2 ⇒ 组合保证金占用 ≈ 0.6。
    #[test]
    fn book_series_is_portfolio_sum_not_single_order_max() {
        let bars = [
            "'AAAUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'AAAUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'AAAUSDT','2026-10-01 00:02:00',100.0,100.0,100.0,100.0,0,0",
            "'BBBUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BBBUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'BBBUSDT','2026-10-01 00:02:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = [
            "'AAAUSDT','2026-10-01 00:00:00','buy',0.6",
            "'BBBUSDT','2026-10-01 00:00:00','buy',0.6",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.leverage = 2.0;
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 2, "两只各成交一笔：{:?}", s.rejects);

        // 单笔回显仍是 0.6（这是"单笔最大"，不是账户级读数）
        assert!(
            (s.sizing.max_notional_over_equity - 0.6).abs() < 1e-3,
            "单笔名义/权益应 ≈0.6，实际 {}",
            s.sizing.max_notional_over_equity
        );
        // 组合口径峰值必须是两仓之和 ≈ 1.2，而不是 0.6
        assert!(
            (s.book.gross_peak() - 1.2).abs() < 0.02,
            "组合敞口峰值应 ≈1.2（两仓各 0.6 之和），实际 {} ⇒ 若等于 0.6 说明用的是单笔最大值",
            s.book.gross_peak()
        );
        assert!(
            s.book.gross_peak() > s.sizing.max_notional_over_equity + 0.5,
            "组合口径必须显著大于单笔口径（这正是两种读数的区别）"
        );
        // 保证金占用：leverage=2 ⇒ 30k+30k = 60k / 100k = 0.6
        assert!(
            (s.book.margin_peak() - 0.6).abs() < 0.02,
            "组合保证金占用应 ≈0.6，实际 {}",
            s.book.margin_peak()
        );
        assert!(
            s.book.n_obs() >= 3,
            "至少采样 3 个时刻，实际 {}",
            s.book.n_obs()
        );
        assert!(!s.book.max_gross_at().is_empty(), "峰值时刻必须留痕");
    }

    /// 反向判据：**不能**用 `gross_peak / leverage` 反推保证金峰值（两个峰值不同时刻）。
    /// 这里构造"先满仓后减仓、杠杆不同"的两段，确保两个峰值各自独立记录。
    #[test]
    fn book_series_keeps_gross_and_margin_peaks_independent() {
        let mut b = BookSeries::default();
        // t1：敞口 2.0、保证金 0.5（lev 4）
        b.observe("t1", 100.0, 200.0, 50.0, 3);
        // t2：敞口 1.0、保证金 1.0（lev 1）
        b.observe("t2", 100.0, 100.0, 100.0, 2);
        assert!((b.gross_peak() - 2.0).abs() < 1e-12);
        assert!((b.margin_peak() - 1.0).abs() < 1e-12);
        assert_eq!(b.max_gross_at(), "t1");
        assert_eq!(b.max_margin_at(), "t2");
        // 反推会算出 2.0/4=0.5 —— 与真实峰值 1.0 差一倍
        assert!((b.gross_peak() / 4.0 - b.margin_peak()).abs() > 0.4);
    }

    /// **2026-11-02 交易口径统一 P3 判据**：账户级闸与实盘同轴（总名义÷净值 / Σ保证金÷净值）。
    ///
    /// 构造：本金 10 万、`weight=0.6`、`leverage=2`（价 100）⇒ 名义 6 万（0.6×净值）、
    /// 保证金 3 万（0.3×净值）。四种配置：
    /// ① 不开闸 ⇒ 成交；② `--max-gross-ratio 0.5` ⇒ 拒单 `R_GROSS`；
    /// ③ `--max-margin-ratio 0.2` ⇒ 拒单 `R_MARGIN`；④ 两闸都设 1.0 ⇒ 成交。
    /// 若有人把闸接成"只在某一条定仓路径生效"或"分母接成 cash"，本用例当场红。
    #[test]
    fn account_caps_reject_gross_and_margin_breaches() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.6"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let run_with = |gross: Option<f64>, margin: Option<f64>| {
            let store = Store::open_ex(&b, &d, None).expect("open");
            let mut c = cfg();
            c.capital = 100_000.0;
            c.taker_rate = 0.0;
            c.maker_rate = 0.0;
            c.leverage = 2.0;
            c.max_gross_ratio = gross;
            c.max_margin_ratio = margin;
            run(&store, &c).expect("run")
        };
        let base = run_with(None, None);
        assert_eq!(base.trades.len(), 1, "不开闸应成交：{:?}", base.rejects);

        let g = run_with(Some(0.5), None);
        assert_eq!(g.trades.len(), 0, "总敞口 0.6 > 上限 0.5 应拒单");
        assert!(
            g.rejects.iter().any(|r| r.reason.starts_with("R_GROSS")),
            "拒单理由必须点名 R_GROSS：{:?}",
            g.rejects
        );

        let m = run_with(None, Some(0.2));
        assert_eq!(m.trades.len(), 0, "保证金占用 0.3 > 上限 0.2 应拒单");
        assert!(
            m.rejects.iter().any(|r| r.reason.starts_with("R_MARGIN")),
            "拒单理由必须点名 R_MARGIN：{:?}",
            m.rejects
        );

        let ok = run_with(Some(1.0), Some(1.0));
        assert_eq!(ok.trades.len(), 1, "两闸 1.0 都应放行：{:?}", ok.rejects);
    }

    /// P0-2：逐标的杠杆上限 —— **超限拒单并点名**（符号 + 实际上限）。
    #[test]
    fn leverage_bracket_rejects_over_symbol_cap_and_names_it() {
        let path = tmp_json(
            "brk_reject",
            r#"{"symbols":{"BTCUSDT":{"max_leverage":20.0,"brackets":[
                 {"notional_cap":150000.0,"max_leverage":20.0},
                 {"notional_cap":1000000.0,"max_leverage":10.0}]}}}"#,
        );
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.15"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.leverage = 50.0; // > 该标的 20x 上限
        c.leverage_brackets = Some(path.clone());
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 0, "超上限的配置不该成交");
        assert_eq!(s.rejects.len(), 1, "应拒单：{:?}", s.rejects);
        let reason = &s.rejects[0].reason;
        assert!(
            reason.contains("BTCUSDT") && reason.contains("20"),
            "拒单理由必须点名符号与实际杠杆上限：{reason}"
        );
        assert_eq!(s.leverage_cap_rejects_n, 1);
        // DEF-20261109-02：这 1 笔必须落在 **A 类**（首档杠杆超限），B 类（名义超档）为 0
        assert_eq!(s.leverage_cap_rejects_first_tier_n, 1);
        assert_eq!(s.leverage_cap_rejects_notional_cap_n, 0);
        assert!(s.leverage_caps_uncovered.is_empty());
        let _ = std::fs::remove_file(&path);
    }

    /// DEF-20261109-02：**A/B 拆桶** —— 名义额超该杠杆档 `notional_cap` 必须落 **B 类**
    /// （原来与"首档杠杆超限"混进同一个 `rejects_n`，读到 5 笔也判不出该改杠杆还是该减仓）。
    #[test]
    fn leverage_bracket_notional_cap_breach_goes_to_b_bucket() {
        let path = tmp_json(
            "brk_notional",
            r#"{"symbols":{"BTCUSDT":{"max_leverage":20.0,"brackets":[
                 {"notional_cap":150000.0,"max_leverage":20.0},
                 {"notional_cap":1000000.0,"max_leverage":10.0}]}}}"#,
        );
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        // weight 是**权益比例**（须 ≤1）⇒ 用大资金把名义额顶到 cap 之上：
        // 2,000,000 × 0.9 = 1.8M > 10x 档 cap 1.0M
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.9"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 2_000_000.0;
        c.leverage = 10.0; // ≤ 首档 20x ⇒ 不触发 A 类
        c.leverage_brackets = Some(path.clone());
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 0, "超档名义额不该成交");
        assert_eq!(s.rejects.len(), 1, "应拒单：{:?}", s.rejects);
        assert!(
            s.rejects[0].reason.contains("BTCUSDT") && s.rejects[0].reason.contains("档位上限"),
            "拒单理由必须点名符号与档位上限：{}",
            s.rejects[0].reason
        );
        assert_eq!(s.leverage_cap_rejects_n, 1, "总计数 = A + B");
        assert_eq!(s.leverage_cap_rejects_first_tier_n, 0, "不是 A 类");
        assert_eq!(s.leverage_cap_rejects_notional_cap_n, 1, "必须落 B 类");
        let _ = std::fs::remove_file(&path);
    }

    /// P0-2：**数据缺失必须显式写「未检测 + 点名」**，不是静默放行也不是静默拒单。
    #[test]
    fn leverage_bracket_missing_symbol_is_reported_as_uncovered() {
        let path = tmp_json(
            "brk_missing",
            r#"{"symbols":{"ETHUSDT":{"max_leverage":50.0,"brackets":[
                 {"notional_cap":1000000.0,"max_leverage":50.0}]}}}"#,
        );
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.15"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.leverage = 10.0;
        c.leverage_brackets = Some(path.clone());
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 1, "未覆盖 ≠ 拒单（照常成交）");
        assert_eq!(s.leverage_caps_used, 0);
        assert_eq!(
            s.leverage_caps_uncovered,
            vec!["BTCUSDT".to_string()],
            "必须点名未检测的标的"
        );
        let _ = std::fs::remove_file(&path);
    }

    /// P1-2：最小名义额不足 ⇒ **拒单并计数**（进 rejects，不静默成交）。
    #[test]
    fn symbol_filter_rejects_below_min_notional() {
        let path = tmp_json(
            "flt_minnotional",
            r#"{"symbols":{"BTCUSDT":{"step_size":0.00001,"min_qty":0.0,
                 "tick_size":0.1,"min_notional":50000.0}}}"#,
        );
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.15"]; // 名义 ≈ 15,000 < 50,000
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.symbol_filters = Some(path.clone());
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 0, "不足最小名义额不该成交");
        assert_eq!(s.order_filter_rejects_n, 1);
        assert!(
            s.rejects[0].reason.contains("minNotional") && s.rejects[0].reason.contains("BTCUSDT"),
            "拒单理由必须点名最小名义额与符号：{}",
            s.rejects[0].reason
        );
        let _ = std::fs::remove_file(&path);
    }

    /// P1-2：给了过滤器就按 **step 向下取整**、按 **tick 朝不利方向取整**。
    #[test]
    fn symbol_filter_rounds_size_down_to_step_and_price_to_tick() {
        let path = tmp_json(
            "flt_step",
            r#"{"symbols":{"BTCUSDT":{"step_size":0.25,"min_qty":0.25,
                 "tick_size":1.0,"min_notional":0.0}}}"#,
        );
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        // weight 0.3 ⇒ 目标 30,000 ⇒ size 300.0（恰好整数，不受 step 影响）
        // 用 weight 0.301 ⇒ 30,100 ⇒ size 301.0 → 302? 用 price 100 时 size=301 ⇒ step 0.25 → 301.0
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.3001"]; // 30010/100 = 300.1 → step .25 → 300.0
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.symbol_filters = Some(path.clone());
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 1, "{:?}", s.rejects);
        let t = &s.trades[0];
        assert_eq!(t.size, 300.0, "数量必须向下取到 0.25 的整数倍");
        assert_eq!(s.size_step_rounded_n, 1);
        let _ = std::fs::remove_file(&path);
    }

    /// **DEF-20261022-16 判据（量化误差的量化指标）**：取整发生后，`QuantStats` 必须给出
    /// **可判读的 bp 数**（中位/最大 + 最差符号），而不是只有一个 `size_step_rounded_n` 计数。
    ///
    /// 手算（价格 100、step 0.25、本金 100,000、weight 0.3001）：
    /// `size = 30,010/100 = 300.1` → 向下取整到 **300.0** ⇒ 单笔名义 30,000；
    /// 量子误差 = `0.5 × 0.25 × 100 / 30,000 × 1e4 = 4.1667 bp`。
    ///
    /// **能变红**：把 `quant_err_bp` 的 push 删掉（只留计数）⇒ `n_orders`/`worst_quant_bp` 归零 ⇒ 红；
    /// 把公式写成 `step×价/名义`（漏了 0.5）⇒ bp 翻倍 ⇒ 红。
    #[test]
    fn quantization_error_is_quantified_for_small_capital() {
        let path = tmp_json(
            "flt_quant",
            r#"{"symbols":{"BTCUSDT":{"step_size":0.25,"min_qty":0.25,
                 "tick_size":1.0,"min_notional":0.0}}}"#,
        );
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.3001"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.symbol_filters = Some(path.clone());
        let s = run(&store, &c).expect("run");

        assert_eq!(s.quant.n, 1, "应恰好 1 笔被 step 取整：{:?}", s.quant);
        assert!(
            (s.quant.max_bp - 4.166_7).abs() < 0.01,
            "最差量子误差应为 4.1667 bp（手算 0.5×0.25×100/30000×1e4），实得 {}",
            s.quant.max_bp
        );
        assert!(
            (s.quant.median_bp - s.quant.max_bp).abs() < 1e-12,
            "只有一笔时中位=最大"
        );
        assert_eq!(s.quant.worst_symbol, "BTCUSDT", "必须点名最差的币");
        assert!(
            s.quant.untradable_symbols.is_empty(),
            "本用例 min_notional=0 ⇒ 没有下不出单的币：{:?}",
            s.quant.untradable_symbols
        );

        // 对照：**没给过滤器** ⇒ 恒等映射 ⇒ 不得编出任何一个 bp 数（`modeled=false`）
        let store2 = Store::open_ex(&b, &d, None).expect("open");
        let mut c2 = cfg();
        c2.capital = 100_000.0;
        let s2 = run(&store2, &c2).expect("run");
        assert_eq!(s2.quant.n, 0, "未给 --symbol-filters 时不得报量子误差");
        assert_eq!(s2.quant.max_bp, 0.0);
        let _ = std::fs::remove_file(&path);
    }

    /// **DEF-20261022-16 判据（下不出单的币要点名）**：本金太小 ⇒ 某只币连 `min_notional`
    /// 都够不上 ⇒ 必须进 `untradable_symbols`（而不是"安静地少交易一笔"）。
    ///
    /// **能变红**：把 `min_notional_blocked.push` 删掉 ⇒ `untradable_symbols` 空 ⇒ 红。
    #[test]
    fn min_notional_blocks_are_named_as_untradable() {
        let path = tmp_json(
            "flt_untradable",
            r#"{"symbols":{"BTCUSDT":{"step_size":0.0001,"min_qty":0.0,
                 "tick_size":0.1,"min_notional":50000.0}}}"#,
        );
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.15"]; // 名义 ≈15,000 < 50,000
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.symbol_filters = Some(path.clone());
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 0, "不该成交：{:?}", s.trades);
        assert_eq!(
            s.quant.untradable_symbols,
            vec!["BTCUSDT".to_string()],
            "被 minNotional 挡住的币必须点名"
        );
        let _ = std::fs::remove_file(&path);
    }

    /// P0-1：未覆盖符号的强平费**兜底**（exchange_worst）与缺省 off 的差异必须可见。
    #[test]
    fn liq_fee_fallback_covers_uncovered_symbols_on_demand() {
        // 档位表只给 ETH 的费率 1.5%（BTC 未覆盖）
        let tiers = tmp_json(
            "tiers_liqfee",
            r#"{"symbols":{"ETHUSDT":{"liq_fee_rate":0.015,"tiers":[
                 {"notional_cap":1000000.0,"maintenance_rate":0.004,
                  "cumulative_maintenance_amount":0.0}]}}}"#,
        );
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            // ETH 只作为"本轮涉及"的第二个标的：让"已覆盖集合"非空 ⇒ 落到"部分覆盖"分支
            // （既有的 off 口径只在**一个符号都没实测值**时才拿最大值兜底）
            "'ETHUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'ETHUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        // ETH 必须有**决策**才会进「本轮涉及」集合（`Store::codes` 只取 decisions 的标的，
        // bars 里多写的行会被过滤掉 —— 2026-10-23 实测踩到，留在这里省下一个人半天的排查）
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',0.15",
            "'ETHUSDT','2026-10-01 00:00:00','buy',0.05",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let mk = |mode: rules::LiqFeeFallback| {
            let store = Store::open_ex(&b, &d, None).expect("open");
            let mut c = cfg();
            c.maint_tiers = Some(tiers.clone());
            c.liq_fee_fallback = mode;
            run(&store, &c).expect("run")
        };
        let off = mk(rules::LiqFeeFallback::Off);
        assert_eq!(
            off.liq_fee_covered,
            vec!["ETHUSDT".to_string()],
            "用例前置：ETH 应作为已覆盖符号进 liq_fee_covered（covered={:?}，uncovered={:?}）",
            off.liq_fee_covered,
            off.tiers_uncovered
        );
        assert_eq!(
            off.liq_fee_effective.get("BTCUSDT").copied(),
            Some(0.0),
            "缺省（off）必须与现行为一致：未覆盖符号按 0 计"
        );
        assert_eq!(off.liq_fee_uncovered, vec!["BTCUSDT".to_string()]);
        let worst = mk(rules::LiqFeeFallback::ExchangeWorst);
        assert_eq!(
            worst.liq_fee_effective.get("BTCUSDT").copied(),
            Some(0.015),
            "exchange_worst 应把实测最大值兜到未覆盖符号"
        );
        assert_eq!(worst.liq_fee_fallback_rate, Some(0.015));
        assert!(worst.liq_fee_uncovered.is_empty());
        let _ = std::fs::remove_file(&tiers);
    }

    /// **强平判定价口径**（`--liq-trigger`）：同一根"插针后收回"的 bar，
    /// `extreme` 触发强平、`close` 不触发 —— 且两种口径的**判定次数在同一轮里都可见**。
    ///
    /// 构造：10x 多单 entry=100；该 bar low=90.2（equity=20 < mm=36.08 ⇒ 极值口径触发），
    /// close=99.0（equity=900 > mm=39.6 ⇒ 收盘口径不触发）。
    /// **判据能变红**：把 close 口径实现成"仍然用极值" ⇒ 第二跑会多出 1 次强平；
    /// 把计数写成"只数实际动手的次数" ⇒ 两跑的 `triggered_n_*` 不再相等。
    #[test]
    fn liquidation_trigger_extreme_vs_close_on_the_same_wick_bar() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,90.2,99.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',99.0,99.0,99.0,99.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.1"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let mk = |mode: rules::LiqTrigger| {
            let store = Store::open_ex(&b, &d, None).expect("open");
            let mut c = cfg();
            c.capital = 100_000.0;
            c.taker_rate = 0.0;
            c.maker_rate = 0.0;
            c.leverage = 10.0;
            c.liq_trigger = mode;
            run(&store, &c).expect("run")
        };
        let ex = mk(rules::LiqTrigger::Extreme);
        assert_eq!(ex.liquidations, 1, "极值口径应触发强平（现行为）");
        assert_eq!(ex.open_positions, 0);
        let cl = mk(rules::LiqTrigger::Close);
        assert_eq!(cl.liquidations, 0, "收盘口径下这根 bar 不该触发强平");
        assert_eq!(cl.open_positions, 1, "仓位应保留");
        // `liqprice`：触发同极值，但成交价换成**爆仓价**（介于 low 与 entry 之间 ⇒ 比极值少亏）
        let lp = mk(rules::LiqTrigger::LiqPrice);
        assert_eq!(lp.liquidations, 1, "liqprice 口径下照常触发");
        let liq_trade = lp
            .trades
            .iter()
            .find(|t| t.action == "liquidation")
            .expect("应有强平流水");
        assert!(
            liq_trade.price > 90.2 && liq_trade.price < 100.0,
            "liqprice 的成交价应在 (low, entry) 内，实际 {}（extreme 口径会是 90.2）",
            liq_trade.price
        );
        // **两种口径的判定次数与"口径差"在同一轮里都可见**（与 mode 无关）
        for (tag, s) in [("extreme", &ex), ("close", &cl), ("liqprice", &lp)] {
            assert_eq!(s.liq_trigger.n_extreme, 1, "[{tag}] 极值判定次数");
            assert_eq!(s.liq_trigger.n_close, 0, "[{tag}] 收盘判定次数");
            assert_eq!(s.liq_trigger.n_extreme_only, 1, "[{tag}] 口径差次数");
            assert_eq!(s.liq_trigger.gap_n, 1, "[{tag}] 成交价悲观度样本数");
            assert!(
                s.liq_trigger.gap_max_bp > 0.0,
                "[{tag}] 极值成交价与理论爆仓价应有差（bp）"
            );
        }
    }

    /// P0-3：`max_position_leverage` 必须是**逐笔** `名义/保证金` 的最值 —— 不是"两个最大值相除"。
    ///
    /// 构造：两只标的、各自的 `leverage` 不同（10x / 30x）、weight 相同。
    /// 旧实现（`max(名义/权益) / max(保证金/权益)`）会报 **10**（把 30x 那笔藏掉）；
    /// **判据能变红**：把实现改回两最大相除 ⇒ 本用例红。
    #[test]
    fn sizing_reports_per_trade_position_leverage_not_ratio_of_maxima() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'ETHUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'ETHUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',0.3,10.0",
            "'ETHUSDT','2026-10-01 00:00:00','buy',0.3,30.0",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight, leverage", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 100_000.0;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.slippage = 0.0;
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 2, "{:?}", s.rejects);
        assert_eq!(s.sizing.opens_n, 2);
        assert!(
            (s.sizing.max_position_leverage - 30.0).abs() < 1e-6,
            "max 应为逐笔 30x，实际 {}",
            s.sizing.max_position_leverage
        );
        assert!(
            (s.sizing.min_position_leverage - 10.0).abs() < 1e-6,
            "min 应为逐笔 10x，实际 {}",
            s.sizing.min_position_leverage
        );
        // 反证：两个最大值相除恰好是 10（旧实现的错值）—— 与上面的 30 必须不同
        let wrong = s.sizing.max_notional_over_equity / s.sizing.max_margin_over_equity;
        assert!(
            (wrong - 10.0).abs() < 1e-6,
            "本用例要能区分两种口径：旧口径应得 10，实际 {wrong}"
        );
    }

    /// P1-1：部分强平的三种 regime 都要被引擎走一遍（含"跨档位可自愈"与"平档位不可自愈"）。
    #[test]
    fn partial_liquidation_keeps_position_open_only_when_curable() {
        // 档位：≤8000 名义 0.4%，超出 20%（跨档位 ⇒ 存在自愈解）
        let tiers = tmp_json(
            "tiers_partial",
            r#"{"symbols":{"BTCUSDT":{"tiers":[
                 {"notional_cap":8000.0,"maintenance_rate":0.004,
                  "cumulative_maintenance_amount":0.0},
                 {"notional_cap":1000000000.0,"maintenance_rate":0.20,
                  "cumulative_maintenance_amount":0.0}]}}}"#,
        );
        let bars_soft = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,99.5,99.5,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',99.5,99.5,99.5,99.5,0,0",
        ];
        let bars_hard = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,99.2,99.2,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',99.2,99.2,99.2,99.2,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.1"]; // 名义 10,000（跨档）
        let mk = |bars: &[&str], partial: bool, with_tiers: bool| {
            let (b, d) = fixture_dec_cols(bars, "ts_code, time, action, weight", &dec);
            let store = Store::open_ex(&b, &d, None).expect("open");
            let mut c = cfg();
            c.capital = 100_000.0;
            c.taker_rate = 0.0;
            c.maker_rate = 0.0;
            c.leverage = 100.0;
            c.liq_fee_rate = 0.0125;
            c.liq_partial = partial;
            // 本用例钉"部分强平的三种 regime"（构造在**极值成交价**下）—— B3 之后缺省是
            // liqprice，成交价变高 ⇒ 自愈点跟着变 ⇒ 显式选 extreme 保持夹具形状不变。
            c.liq_trigger = rules::LiqTrigger::Extreme;
            // 🔴 **DEF-20261109-03 的必然结果**：本用例刻意构造"开仓即已在维持保证金之上"的仓位
            //    （名义 10,000 / 100x ⇒ 初始保证金 100 < 维持保证金 432），那正是新校验要拦的形态。
            //    ⇒ 修好后这种仓位**开不出来**，部分强平的三条 regime 就无从观测。
            //    这里显式走对照开关（只为构造夹具，**不是**说生产该关它）；不这么做就得
            //    放弃"跨档位可自愈 / 平档位不可自愈"这组判据，那才是真损失。
            c.no_margin_check = true;
            c.maint_tiers = if with_tiers {
                Some(tiers.clone())
            } else {
                None
            };
            run(&store, &c).expect("run")
        };
        // ① 缺省（不开部分强平）：整笔强平
        let full = mk(&bars_soft, false, true);
        assert_eq!(full.liq_full_n, 1, "缺省必须整笔强平（现行为）");
        assert_eq!(full.open_positions, 0);
        // ② 开部分强平 + 跨档位 ⇒ 只减一部分，仓位还在
        let part = mk(&bars_soft, true, true);
        assert_eq!(part.liq_partial_n, 1, "跨档位仓位应走部分减仓");
        assert_eq!(part.liq_full_n, 0);
        assert_eq!(part.liq_not_curable_n, 0);
        assert_eq!(part.open_positions, 1, "部分强平后仓位必须还在");
        let liq = part
            .trades
            .iter()
            .find(|t| t.action == "liquidation")
            .expect("必须有强平流水");
        assert!(
            liq.size > 0.0 && liq.size < 100.0,
            "减仓量应小于整笔（实际 {}）",
            liq.size
        );
        // ③ 开部分强平 + 平档位（简化表）⇒ 不可自愈 ⇒ 整笔了结，但**单独计数**
        let flat = mk(&bars_hard, true, false);
        assert_eq!(flat.liq_not_curable_n, 1, "平档位应记 not_curable");
        assert_eq!(flat.liq_partial_n, 0);
        assert_eq!(flat.open_positions, 0);
        let _ = std::fs::remove_file(&tiers);
    }

    // ══════════════════════════════════════════════════════════════════════════════
    // DEF-20261023-03 主体：**目标组合重设模式**（`--target-portfolio`）
    //
    // 夹具复刻缺陷单 §1 的失真（40 只 / 多 20 空 20 / 每日换名单 / 目标下调），
    // 三条判据各自能红：
    //   ① **总敞口跟不住目标**：目标下调一半（1.0 → 0.5）时，缺省模式的 `Δ<0` 是**拒单**
    //      ⇒ 账本停在 1.0，偏差 100%；打开模式后减到 0.5，偏差 ≈ 0。
    //   ② 「reduce_only：当前空仓」：池外标的 `signal=0` 在缺省模式记拒单，开启后是 no-op。
    //   ③ 「仓位已满」：**只在 `liquidation_enabled=false` 的场景里可见** —— 默认
    //      `--liq-order fill_first` 会把"反向决策"提前到强平之前成交，同刻的平仓
    //      本来就先跑完了，槽位压力被那一步吸收（诚实标注，不假装是模式的功劳）。
    // ══════════════════════════════════════════════════════════════════════════════

    /// 40 只横截面组合的夹具：多 20 / 空 20，等权 `weight=±0.025`（目标总敞口 = 1.0）。
    ///
    /// 时间轴 3 根 bar（00:00 / 00:01 / 00:02），价格恒定 100 ⇒ 撮合价与权益可手算。
    /// * `00:00`：建仓 20 多（`L*`）+ 20 空（`S*`）；
    /// * `00:01`：**换名单** —— 退 10 多 / 10 空、进 10 多 / 10 空（`B00..B19`，
    ///   标的名排最前 ⇒ 旧排序里先开、先撞槽位）；外加 10 只**从未持有**的标的
    ///   （`X*`）发 `reduce_only` 平仓 = 缺陷单的「reduce_only 当前空仓」类；
    /// * `00:02`：**目标下调一半**（`weight` 0.025 → 0.0125，`action` 仍是目标方向）——
    ///   目标总敞口 1.0 → 0.5。缺省模式下 40 条决策全是 `Δ<0` ⇒ 全部拒单，
    ///   账本停在 1.0（偏差 100%）；目标组合模式减到 0.5。
    fn xs_fixture() -> (Vec<String>, Vec<String>) {
        let mut codes: Vec<String> = Vec::new();
        for p in ["L", "S", "B"] {
            for i in 0..20 {
                codes.push(format!("{p}{i:02}USDT"));
            }
        }
        for i in 0..10 {
            codes.push(format!("X{i:02}USDT"));
        }
        let mut bars: Vec<String> = Vec::new();
        for c in &codes {
            // 4 根 bar：最后一根给 `00:02` 的决策当成交 bar（`fill_mode=next_open`
            // 要求"严格晚于决策时刻"；只有 3 根时那批决策会落成「区间末端」拒单）
            for m in ["00:00:00", "00:01:00", "00:02:00", "00:03:00"] {
                bars.push(format!(
                    "'{c}','2026-10-01 {m}',100.0,100.0,100.0,100.0,0,0"
                ));
            }
        }
        // decisions：(ts_code, time, action, weight, reduce_only)
        let mut dec: Vec<String> = Vec::new();
        // ① 建仓
        for i in 0..20 {
            dec.push(format!(
                "'L{i:02}USDT','2026-10-01 00:00:00','buy',0.025,false"
            ));
            dec.push(format!(
                "'S{i:02}USDT','2026-10-01 00:00:00','sell',0.025,false"
            ));
        }
        // ② 换名单：退 10 多 / 10 空（目标方向写 0 + reduce_only ⇒ 平掉）
        for i in 0..10 {
            dec.push(format!(
                "'L{i:02}USDT','2026-10-01 00:01:00','sell',0.0,true"
            ));
            dec.push(format!(
                "'S{i:02}USDT','2026-10-01 00:01:00','buy',0.0,true"
            ));
        }
        // ③ 新进 10 多 + 10 空
        for i in 0..10 {
            dec.push(format!(
                "'B{i:02}USDT','2026-10-01 00:01:00','buy',0.025,false"
            ));
            dec.push(format!(
                "'B{:02}USDT','2026-10-01 00:01:00','sell',0.025,false",
                i + 10
            ));
        }
        // ④ 池外标的 signal=0（从未持有 ⇒ 缺省口径"reduce_only 当前空仓"拒单）
        for i in 0..10 {
            dec.push(format!(
                "'X{i:02}USDT','2026-10-01 00:01:00','sell',0.0,true"
            ));
        }
        // ⑤ 目标下调一半（**目标方向协议**：action 写目标方向，weight 写新的目标权重）
        for i in 10..20 {
            dec.push(format!(
                "'L{i:02}USDT','2026-10-01 00:02:00','buy',0.0125,false"
            ));
            dec.push(format!(
                "'S{i:02}USDT','2026-10-01 00:02:00','sell',0.0125,false"
            ));
        }
        for i in 0..20 {
            let act = if i < 10 { "buy" } else { "sell" };
            dec.push(format!(
                "'B{i:02}USDT','2026-10-01 00:02:00','{act}',0.0125,false"
            ));
        }
        (bars, dec)
    }

    /// `liquidation_on`：默认配置（`fill_first` 预成交生效）还是关掉强平的那一档。
    fn xs_run(target_portfolio: bool, liquidation_on: bool) -> CryptoSummary {
        let (bars, dec) = xs_fixture();
        let bars_ref: Vec<&str> = bars.iter().map(String::as_str).collect();
        let dec_ref: Vec<&str> = dec.iter().map(String::as_str).collect();
        let (b, d) = fixture_dec_cols(
            &bars_ref,
            "ts_code, time, action, weight, reduce_only",
            &dec_ref,
        );
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        // 目标组合 40 只 + 槽位 40：**恰好够** —— 任何"新仓先开"都会撞上限
        c.max_positions = 40;
        // 杠杆 2x：`weight` 是**名义额**占权益的比例（与杠杆正交），目标总名义 1.0 ⇒
        // 保证金占用 50%，不会因为"现金刚好用光"干扰本用例要验的**槽位**语义
        //（lev=1 时 40×0.025 的名义额恰好吃掉全部现金，第 40 笔会撞"保证金不足"）
        c.leverage = 2.0;
        c.liquidation_enabled = liquidation_on;
        c.target_portfolio = target_portfolio;
        run(&store, &c).expect("run")
    }

    fn count_reason(s: &CryptoSummary, needle: &str) -> usize {
        s.rejects
            .iter()
            .filter(|r| r.reason.contains(needle))
            .count()
    }

    /// **判据①（红→绿）：账本跟住目标组合。**
    ///
    /// 目标下调一半（1.0 → 0.5）时：缺省模式的 `Δ<0` 是**拒单** ⇒ 账本停在 1.0（偏差 100%）；
    /// 目标组合模式减到 0.5（偏差 ≈ 0，判据带 20%）。
    ///
    /// 能变红：把 `open_by_weight` 里的 `|| cfg.target_portfolio` 去掉 ⇒ 开启侧也停在 1.0；
    /// 把减仓分支的 `pf.close` 去掉 ⇒ 同上。
    #[test]
    fn target_portfolio_tracks_target_exposure() {
        let off = xs_run(false, true);
        let on = xs_run(true, true);
        // 目标总敞口 = Σ|w|×lev（每标的最近声明）⇒ 40 × 0.0125 = 0.5
        for (label, s) in [("off", &off), ("on", &on)] {
            let t = s.target_portfolio.ending_target_exposure;
            assert!(
                (t - 0.5).abs() < 1e-9,
                "{label} 侧的目标总敞口应为 0.5（实测 {t}）"
            );
        }
        let dev_off = off.target_portfolio.deviation.expect("目标非 0 ⇒ 有偏差值");
        let dev_on = on.target_portfolio.deviation.expect("目标非 0 ⇒ 有偏差值");
        assert!(
            dev_off > 0.20,
            "缺省模式的敞口偏差必须超出判据带（实测 {dev_off:.4}）—— 否则夹具没有区分力"
        );
        assert!(
            dev_on <= sim_core::crypto::TARGET_PORTFOLIO_DEV_TOL,
            "开启后敞口偏差 {dev_on:.4} 必须落在判据带 {} 内（target {:.4} / actual {:.4}）",
            sim_core::crypto::TARGET_PORTFOLIO_DEV_TOL,
            on.target_portfolio.ending_target_exposure,
            on.target_portfolio.ending_actual_exposure
        );
        assert!(on.target_portfolio.within_20pct);
        assert!(!off.target_portfolio.within_20pct);
        // 能力证据：减仓真的发生过（不是"全 no-op 混过判据"）
        assert!(
            on.target_portfolio.reduce_n >= 40,
            "40 只目标下调应产生 ≥40 笔减仓，实测 {}",
            on.target_portfolio.reduce_n
        );
        // 缺省模式三个计数恒 0（既有 run 的产物只多一个全 0 块）
        assert_eq!(
            (
                off.target_portfolio.noop_n,
                off.target_portfolio.reduce_n,
                off.target_portfolio.increase_n
            ),
            (0, 0, 0)
        );
        assert!(!off.target_portfolio.enabled);
    }

    /// **判据②（红→绿）：「reduce_only 当前空仓」拒单 → 无操作。**
    ///
    /// 能变红：去掉 `BarExec::run` 里那段 `target_portfolio && reduce_only && 空仓` 的
    /// 早返回 ⇒ 开启侧重新出现 10 条该拒单。
    #[test]
    fn target_portfolio_turns_flat_close_into_noop() {
        let off = xs_run(false, true);
        let on = xs_run(true, true);
        assert_eq!(
            count_reason(&off, "reduce_only：当前空仓"),
            10,
            "缺省模式：10 只池外标的各一条「reduce_only 当前空仓」（缺陷单的 1621 类）"
        );
        assert_eq!(
            count_reason(&on, "reduce_only：当前空仓"),
            0,
            "目标组合模式：空仓上的平仓是**无操作**，不是拒单"
        );
        assert_eq!(on.target_portfolio.noop_n, 10, "10 条应记进 noop_n");
    }

    /// **判据③（红→绿）：「仓位已满」拒单 → 0（先净减、后净增）。**
    ///
    /// ⚠️ 必须在 `liquidation_enabled=false` 这一档验：默认 `fill_first` 会把反向决策
    /// 提前到强平之前成交，同刻平仓本来就先跑完了 ⇒ 槽位压力被那一步吸收，**两种模式都是 0**
    /// （下面也断言了这一点，免得读者以为"默认配置下也是模式修好的"）。
    ///
    /// 能变红：把 `reorder_target_portfolio` 的调用去掉 ⇒ 开启侧出现 10 条「仓位已满」。
    #[test]
    fn target_portfolio_orders_reduces_before_increases() {
        // 默认配置（fill_first 预成交）：槽位压力已被预成交吸收 ⇒ 两侧都 0
        let off_liq = xs_run(false, true);
        let on_liq = xs_run(true, true);
        assert_eq!(
            count_reason(&off_liq, "仓位已满"),
            0,
            "默认 fill_first 下同刻平仓已先跑完 ⇒ 缺省也不该有「仓位已满」"
        );
        assert_eq!(count_reason(&on_liq, "仓位已满"), 0);

        // 关掉强平（无预成交）：旧排序把新开的 `sell` 排在同刻平仓之前 ⇒ 撞槽位
        let off = xs_run(false, false);
        let on = xs_run(true, false);
        assert_eq!(
            count_reason(&off, "仓位已满"),
            10,
            "缺省排序下 10 笔新空单先开、槽位不够（实测 {:?}）",
            off.rejects
                .iter()
                .map(|r| r.reason.clone())
                .collect::<Vec<_>>()
        );
        assert_eq!(
            count_reason(&on, "仓位已满"),
            0,
            "目标组合模式先净减后净增 ⇒ 腾出的槽位当根复用（实测 {:?}）",
            on.rejects
                .iter()
                .map(|r| r.reason.clone())
                .collect::<Vec<_>>()
        );
        // 两种模式都要真的开出 40 只（不是"少开几笔所以不撞上限"）
        assert_eq!(on.open_positions, 40);
    }

    /// **判据③（零回归）：缺省（不传 `--target-portfolio`）⇒ 与引入本模式之前逐位相同。**
    ///
    /// 做法：把缺省跑法的**全部可观测输出**冻成字面量。任何"顺手改了缺省路径"的改动都会红。
    #[test]
    fn target_portfolio_off_is_bit_identical() {
        let s = xs_run(false, true);
        // 成交 40（建仓）+ 20（换名单平旧）+ 20（新进） = 80；目标下调那一批 40 条全拒
        assert_eq!(s.trades.len(), 80, "缺省成交笔数冻结");
        // 拒单：10（reduce_only 空仓）+ 40（目标已满足，Δ<0） = 50
        assert_eq!(s.rejects.len(), 50, "缺省拒单笔数冻结");
        assert_eq!(
            count_reason(&s, "目标权重已满足"),
            40,
            "缺省模式：目标下调 = 拒单（契约 v7 已发布行为，逐字保留）"
        );
        assert_eq!(s.open_positions, 40, "缺省末态持仓只数冻结（敞口停在 1.0）");
        // 价格恒定 ⇒ 无浮盈 ⇒ 权益 = 本金 − 手续费（逐点精确，不靠近似）
        let eq_wo_fee = 100_000.0 - s.fees_total;
        assert!(
            s.equity.iter().all(|e| (e.2 - eq_wo_fee).abs() < 1e-6),
            "价格恒定 ⇒ 权益应恒为 本金−手续费 {eq_wo_fee}：{:?}",
            s.equity
        );
        // 末态实际敞口 = 1.0（= 建仓时的目标）—— 目标下调后**没有跟上**
        assert!(
            (s.target_portfolio.ending_actual_exposure - 1.0).abs() < 1e-3,
            "缺省末态实际敞口应为 1.0（实测 {}）",
            s.target_portfolio.ending_actual_exposure
        );
    }

    // ══════════════════════════════════════════════════════════════════════════
    // 腿账本（DEF-20261108-03 · 契约 v8）—— 判据①②③⑤ 的构造用例
    // ══════════════════════════════════════════════════════════════════════════
    //
    // ⚠️ 这一组的**红/绿证据**在 `工作区\腿账本_20261108\报告.md`：
    //   · 绿 = 本文件当前实现；
    //   · 红 = 临时把"按腿减仓"改回净持仓口径 / 删 `leg` 列 / 喂错腿归属 ⇒ 用例必红
    //     （三份负例都真跑过一次，输出留在报告的「判据⑤」一节）。

    /// 价格恒 100、费率为 0 的 bars（6 根）—— 让"份额"与"名义额"1:1，断言可逐位比较。
    fn flat_bars(n: usize) -> Vec<String> {
        (0..n)
            .map(|i| format!("'BTCUSDT','2026-10-01 00:0{i}:00',100.0,100.0,100.0,100.0,0,0"))
            .collect()
    }

    fn cfg_no_fee() -> CryptoCfg {
        let mut c = cfg();
        c.capital = 100_000.0;
        c.size_fraction = 0.5;
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.liq_fee_rate = 0.0;
        c
    }

    /// **判据①（核心）：复合仓下 `close_frac` 只减指定腿，其它腿逐位不变。**
    ///
    /// 构造：同一标的先后开两条腿（`panic` 10 张 / `lb` 7 张，净持仓 17）
    /// ⇒ 减 `panic` 的 25% ⇒ 必须平 **2.5**（= 10×0.25）。
    ///
    /// **这条用例能变红**：把按腿减仓改回"净持仓 × f"（= 缺陷单描述的现状）⇒ 平的是
    /// 17×0.25 = **4.25**，断言当场红；把腿归属喂错 ⇒ 后面的 `lb` 全平不再是 7.0。
    #[test]
    fn leg_scoped_reduce_only_shrinks_the_named_leg() {
        let _bars_owned = flat_bars(6);
        let bars: Vec<&str> = _bars_owned.iter().map(String::as_str).collect();
        // ① 开 panic 腿 10 张（qty 路径：数量精确、可逐位断言）
        // ② 开 lb 腿 7 张 ⇒ 净持仓 17
        // ③ panic 腿的 25%（腿口径 ⇒ 2.5；净持仓口径会变成 4.25）
        // ④ lb 腿整条平掉 ⇒ 必须**正好** 7.0（证明第三刀没削到它）
        // ⑤ panic 腿剩余整条平掉 ⇒ 必须**正好** 7.5（= 10 − 2.5）
        // ⚠️ DEF-20261108-07 之后：`leg` 只在**平仓/减仓行**（`reduce_only=true` 或带
        // `close_frac`）才是"平哪条腿"的目标 ⇒ ④⑤ 这两条"整条腿平掉"的行必须显式
        // `reduce_only=true`；否则它们就是"开仓行 + 归属声明"，走「反向持仓 ⇒ 平净持仓」
        // 的旧语义（那正是本单修好的语义：开仓行的 leg 不得改变执行）。
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',10.0,'panic',NULL,false",
            "'BTCUSDT','2026-10-01 00:01:00','buy',7.0,'lb',NULL,false",
            "'BTCUSDT','2026-10-01 00:02:00','sell',NULL,'panic',0.25,true",
            "'BTCUSDT','2026-10-01 00:03:00','sell',NULL,'lb',NULL,true",
            "'BTCUSDT','2026-10-01 00:04:00','sell',NULL,'panic',NULL,true",
        ];
        let (b, d) = fixture_dec_cols(
            &bars,
            "ts_code, time, action, qty, leg, close_frac, reduce_only",
            &dec,
        );
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg_no_fee()).expect("run");

        assert!(s.rejects.is_empty(), "不该有拒单：{:?}", s.rejects);
        assert_eq!(s.trades.len(), 5, "5 条决策各成交 1 笔：{:?}", s.trades);

        // ② 引擎记腿（判据②）：每笔成交都带决策声明的腿
        assert_eq!(s.trades[0].leg.as_deref(), Some("panic"), "开仓属 panic 腿");
        assert_eq!(s.trades[0].size, 10.0);
        assert_eq!(s.trades[1].leg.as_deref(), Some("lb"), "加仓属 lb 腿");
        assert_eq!(s.trades[1].size, 7.0);

        // ① 只减 panic 腿的 25% = 2.5（**不是**净持仓 17 的 25% = 4.25）
        assert_eq!(s.trades[2].leg.as_deref(), Some("panic"));
        assert_eq!(s.trades[2].action, "reduce", "close_frac<1 ⇒ 部分平仓");
        assert_eq!(
            s.trades[2].size, 2.5,
            "腿口径必须平 10×0.25 = 2.5；净持仓口径会平 17×0.25 = 4.25（缺陷单现状）"
        );

        // ③ 其它腿**逐位不变**：lb 整条平掉必须正好 7.0
        assert_eq!(s.trades[3].leg.as_deref(), Some("lb"));
        assert_eq!(
            s.trades[3].size, 7.0,
            "lb 腿份额必须**逐位不变**（被削过的话这里会小于 7）"
        );

        // ④ panic 腿剩余正好 7.5 = 10 − 2.5
        assert_eq!(s.trades[4].leg.as_deref(), Some("panic"));
        assert_eq!(s.trades[4].action, "close", "整条腿平掉 ⇒ action=close");
        assert_eq!(
            s.trades[4].size, 7.5,
            "panic 腿剩余必须是 10−2.5 = 7.5（这正是「只减它自己的 25%」）"
        );
        assert_eq!(s.open_positions, 0, "末态应清仓");
    }

    /// **判据②（聚合面）：能按 `leg` 聚合出某条腿的切片量。**
    ///
    /// 这条钉住"归因"这件事：`trades` 里的 `leg` + `size` 必须足以回答
    /// 「panic 腿开了多少 / 减了多少 / 现在多少」—— 不需要策略层自造账本。
    #[test]
    fn trades_can_be_aggregated_by_leg() {
        let _bars_owned = flat_bars(8);
        let bars: Vec<&str> = _bars_owned.iter().map(String::as_str).collect();
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',10.0,'panic',NULL",
            "'BTCUSDT','2026-10-01 00:01:00','buy',7.0,'lb',NULL",
            // panic 腿二次入场（差额加仓）：腿账本里 panic = 13
            "'BTCUSDT','2026-10-01 00:02:00','buy',3.0,'panic',NULL",
            "'BTCUSDT','2026-10-01 00:03:00','sell',NULL,'panic',0.5",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, qty, leg, close_frac", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg_no_fee()).expect("run");
        assert!(s.rejects.is_empty(), "不该有拒单：{:?}", s.rejects);

        // 聚合：方向感知（buy 加、sell 减）
        let mut net: std::collections::BTreeMap<&str, f64> = std::collections::BTreeMap::new();
        for t in &s.trades {
            let k = t.leg.as_deref().expect("本 run 每笔都该带腿");
            let sign = if t.side == "buy" { 1.0 } else { -1.0 };
            *net.entry(k).or_insert(0.0) += sign * t.size;
        }
        assert_eq!(
            net.get("panic").copied(),
            Some(6.5),
            "panic 腿：(10 + 3) − 13×0.5 = 6.5（聚合得到「这条腿现在多少」）"
        );
        assert_eq!(
            net.get("lb").copied(),
            Some(7.0),
            "lb 腿没被碰过 ⇒ 7.0（逐位不变）"
        );
        // 每一笔都能回溯到决策（判据③：与 decisions 的腿标签同源）
        assert!(
            s.trades.iter().all(|t| !t.decision_time.is_empty()),
            "每笔成交都要带 decision_time 才能按腿回溯到决策"
        );
    }

    /// **判据③（state 一侧）**：`--emit-state` 的 `trades` 在启用腿时多一列 `leg` 且非空，
    /// 不启用时**schema 与引入本能力之前逐字节相同**（11 列，判据④的结构面）。
    ///
    /// 逐字节那一面（sha256）由真跑留痕：`工作区\腿账本_20261108\baseline\` 与
    /// `after\`（同一命令、同一输入，只差代码版本）。
    #[test]
    fn state_trades_gain_leg_column_only_when_legs_are_used() {
        let _bars_owned = flat_bars(4);
        let bars: Vec<&str> = _bars_owned.iter().map(String::as_str).collect();
        // --- 不带 leg 列（缺省口径）---
        let dec_plain = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec_plain);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let state_dir = temp_dir("leg_state_off");
        let mut c = cfg_no_fee();
        c.emit_state = Some(state_dir.to_string_lossy().to_string());
        let s = run(&store, &c).expect("run");
        assert!(s.state.is_some(), "应产出 state");
        let cols = parquet_columns(&state_dir.join("trades.parquet"));
        assert_eq!(
            cols,
            vec![
                "decision_time",
                "symbol",
                "time",
                "date",
                "action",
                "side",
                "size",
                "price",
                "notional",
                "fee",
                "pnl",
                "note"
            ],
            "不启用腿账本 ⇒ trades 必须仍是**这 11 列**（多一列 = 缺省 state 变了）"
        );

        // --- 带 leg 列 ⇒ 多出 `leg`，且值非空 ---
        let dec_leg = ["'BTCUSDT','2026-10-01 00:00:00','buy',10.0,'panic',NULL"];
        let (b2, d2) = fixture_dec_cols(
            &bars,
            "ts_code, time, action, qty, leg, close_frac",
            &dec_leg,
        );
        let store2 = Store::open_ex(&b2, &d2, None).expect("open");
        let state_dir2 = temp_dir("leg_state_on");
        let mut c2 = cfg_no_fee();
        c2.emit_state = Some(state_dir2.to_string_lossy().to_string());
        let s2 = run(&store2, &c2).expect("run");
        assert!(s2.state.is_some());
        let cols2 = parquet_columns(&state_dir2.join("trades.parquet"));
        assert_eq!(
            cols2.last().map(String::as_str),
            Some("leg"),
            "启用腿账本 ⇒ trades 末尾多一列 `leg`：{cols2:?}"
        );
        let legs = parquet_strings(&state_dir2.join("trades.parquet"), "leg");
        assert_eq!(
            legs,
            vec![Some("panic".to_string())],
            "`leg` 必须非空且与 decisions 的标签一致：{legs:?}"
        );
    }

    /// **判据⑤ 之一：喂错腿归属 ⇒ 拒单（不许静默回落到净持仓口径）。**
    ///
    /// 两条负例都是真实可发生的：① 标签打错（`nope`）；② 同一条腿被减到 0 之后再减一次。
    #[test]
    fn wrong_leg_attribution_is_rejected_not_silently_net() {
        let _bars_owned = flat_bars(6);
        let bars: Vec<&str> = _bars_owned.iter().map(String::as_str).collect();
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',10.0,'panic',NULL",
            "'BTCUSDT','2026-10-01 00:01:00','buy',7.0,'lb',NULL",
            // ③ 把 panic 腿整条平掉（净持仓仍有 lb ⇒ 仓位还在，走"平旧"分支）
            "'BTCUSDT','2026-10-01 00:02:00','sell',NULL,'panic',1.0",
            // ④ panic 腿份额已 0：再减 ⇒ 必须拒单
            "'BTCUSDT','2026-10-01 00:03:00','sell',NULL,'panic',0.5",
            // ⑤ 腿名打错：必须拒单，并点名"当前有哪些腿"
            "'BTCUSDT','2026-10-01 00:04:00','sell',NULL,'nope',0.25",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, qty, leg, close_frac", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg_no_fee()).expect("run");

        // 成交只有 3 笔：两条开仓 + panic 腿整条平掉（两条错腿决策都被拒）
        assert_eq!(s.trades.len(), 3, "错腿决策不许产生成交：{:?}", s.trades);
        assert_eq!(s.trades[2].action, "reduce", "净持仓 17 > 10 ⇒ 部分平");
        assert_eq!(s.trades[2].size, 10.0, "整条 panic 腿 10 张全平");
        assert_eq!(
            s.rejects.len(),
            2,
            "两条错腿决策必须进 rejects：{:?}",
            s.rejects
        );
        assert!(
            s.rejects[0].reason.contains("无可减之物"),
            "份额已为 0 的重复减仓必须被点名拒绝：{:?}",
            s.rejects[0].reason
        );
        assert!(
            s.rejects[1].reason.contains("不存在") && s.rejects[1].reason.contains("panic"),
            "腿名打错时必须点名「当前有哪些腿」：{:?}",
            s.rejects[1].reason
        );
        assert_eq!(
            s.open_positions, 1,
            "末态仍持 lb 腿 7 张（错腿决策确实没动这条腿）"
        );
    }

    /// **判据⑤ 之二：`leg` + `qty` 同时出现在平仓决策上 ⇒ 拒单**（口径不唯一 ⇒ 不猜）。
    #[test]
    fn leg_with_qty_on_close_is_rejected() {
        let _bars_owned = flat_bars(4);
        let bars: Vec<&str> = _bars_owned.iter().map(String::as_str).collect();
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',10.0,'panic',NULL,false",
            "'BTCUSDT','2026-10-01 00:01:00','sell',5.0,'panic',NULL,true",
        ];
        // ⚠️ DEF-20261108-07：`leg`+`qty` 的口径冲突只在**平仓行**（`reduce_only=true`
        // 或带 `close_frac`）成立 —— 开仓行的 `leg` 只是归属声明，与 `qty` 不冲突
        // （那会走原来的定仓语义）。所以本用例的平仓行必须显式 `reduce_only=true`。
        let (b, d) = fixture_dec_cols(
            &bars,
            "ts_code, time, action, qty, leg, close_frac, reduce_only",
            &dec,
        );
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg_no_fee()).expect("run");
        assert_eq!(s.trades.len(), 1, "第二条必须被拒：{:?}", s.trades);
        assert_eq!(s.rejects.len(), 1);
        assert!(
            s.rejects[0].reason.contains("不接受 `qty`"),
            "要点名是 qty 与 leg 的口径冲突：{:?}",
            s.rejects[0].reason
        );
    }

    /// **强平记伪腿、不摊进任何真实腿**（老板 2026-11-08 拍板口径）。
    ///
    /// 端到端：10x 多单在 89 的低点被强平 ⇒ 流水 1 条、`leg = __(liquidation)`；
    /// 真实腿（`panic`）**不产生任何减仓流水**（它的份额随账户一起消失，但成交不挂在它名下）。
    #[test]
    fn liquidation_lands_on_pseudo_leg_not_on_real_legs() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,89.0,95.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',NULL,'panic',NULL"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, qty, leg, close_frac", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg_no_fee();
        c.leverage = 10.0;
        let s = run(&store, &c).expect("run");
        assert_eq!(s.liquidations, 1, "应强平 1 次：{:?}", s.trades);
        let liq = s
            .trades
            .iter()
            .find(|t| t.action == "liquidation")
            .expect("应有一条 liquidation 流水");
        assert_eq!(
            liq.leg.as_deref(),
            Some(LEG_LIQUIDATION),
            "强平必须记在伪腿上，不许摊进真实腿 `panic`"
        );
        assert!(
            s.trades
                .iter()
                .all(|t| !(t.leg.as_deref() == Some("panic") && t.action != "open")),
            "真实腿 panic 只该有开仓那一条流水（强平不挂在它名下）：{:?}",
            s.trades
        );
        assert_eq!(s.open_positions, 0);
    }

    /// **缺省不写伪腿**（判据④的强平面）：不启用腿账本的 run 里，
    /// 强平流水的 `leg` 必须仍是 `None` —— 否则缺省 state 会凭空多一列。
    #[test]
    fn liquidation_has_no_leg_when_ledger_is_off() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,89.0,95.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg_no_fee();
        c.leverage = 10.0;
        let s = run(&store, &c).expect("run");
        let liq = s
            .trades
            .iter()
            .find(|t| t.action == "liquidation")
            .expect("应有一条 liquidation 流水");
        assert_eq!(
            liq.leg, None,
            "不启用腿账本 ⇒ 强平也不带腿（缺省 state 不许多列）"
        );
    }

    /// **缺省口径 = 净持仓**（判据④的行为面 + 判据⑤的"回落必红"基准）：
    /// 同样的复合仓、同样的 `close_frac`，**不给 leg** ⇒ 减的是净持仓 17×0.5 = 8.5。
    ///
    /// 这条与 `leg_scoped_reduce_only_shrinks_the_named_leg` 成对：两者只差一个 `leg`，
    /// 结果必须是 8.5 vs 5.0（panic 10×0.5）—— 谁把腿参数做丢，这条或那条必红。
    #[test]
    fn without_leg_close_frac_still_hits_net_position() {
        let _bars_owned = flat_bars(4);
        let bars: Vec<&str> = _bars_owned.iter().map(String::as_str).collect();
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',10.0,NULL,NULL",
            "'BTCUSDT','2026-10-01 00:01:00','buy',7.0,NULL,NULL",
            "'BTCUSDT','2026-10-01 00:02:00','sell',NULL,NULL,0.5",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, qty, leg, close_frac", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg_no_fee()).expect("run");
        assert!(s.rejects.is_empty(), "不该有拒单：{:?}", s.rejects);
        assert_eq!(s.trades.len(), 3);
        assert_eq!(
            s.trades.iter().filter(|t| t.leg.is_some()).count(),
            0,
            "决策没声明腿 ⇒ 成交不许带腿（全 NULL 的 leg 列不改变任何产物）"
        );
        assert_eq!(
            s.trades[2].size, 8.5,
            "缺省口径 = 净持仓 17 × 0.5 = 8.5（既有行为，逐位不变）"
        );
    }

    /// **腿账本对账**（纵深防御）：`Σ腿` 与净持仓不一致 ⇒ fail-closed 报内部错误。
    ///
    /// 用纯函数直接构造不一致（引擎正确时走不到）—— 这条用例的价值是"以后谁把
    /// `apply_leg_trade` 的某条分支删掉，对账就不再发生"，而不是模拟真实现场。
    #[test]
    fn leg_book_invariant_catches_divergence() {
        let mut legs = LegBook::new(true);
        let tr = serde_json::json!({
            "symbol": "BTCUSDT", "action": "open", "size": 10.0
        });
        legs.apply(&tr, Some("panic")).unwrap();
        assert_eq!(legs.size_of("BTCUSDT", "panic"), 10.0);
        assert!(legs.check_invariant("BTCUSDT", 10.0).is_ok());
        let e = legs
            .check_invariant("BTCUSDT", 12.0)
            .expect_err("净持仓 12 ≠ 腿合计 10 ⇒ 必须报错");
        assert!(e.starts_with("内部一致性:"), "错误前缀必须可识别：{e}");
        // 未声明腿的份额进 `__(unattributed)` 桶（内部记账用，不写进 trades）
        let tr2 = serde_json::json!({
            "symbol": "BTCUSDT", "action": "increase", "size": 2.0
        });
        legs.apply(&tr2, None).unwrap();
        assert_eq!(legs.size_of("BTCUSDT", LEG_UNATTRIBUTED), 2.0);
        assert!(legs.check_invariant("BTCUSDT", 12.0).is_ok());
        // 整仓平掉 ⇒ 腿记录整体删除（仓位不存在了）
        let tr3 = serde_json::json!({
            "symbol": "BTCUSDT", "action": "close", "size": 12.0
        });
        legs.apply(&tr3, None).unwrap();
        assert!(legs.legs_of("BTCUSDT").is_none());
        assert!(legs.check_invariant("BTCUSDT", 0.0).is_ok());
    }

    /// **部分强平按份额削腿、成交仍挂伪腿**（老板口径的边界情形）。
    #[test]
    fn partial_liquidation_shrinks_legs_proportionally_but_is_booked_on_pseudo_leg() {
        let mut legs = LegBook::new(true);
        for (leg, size) in [("panic", 10.0), ("lb", 7.0)] {
            legs.apply(
                &serde_json::json!({"symbol":"BTCUSDT","action":"open","size":size}),
                Some(leg),
            )
            .unwrap();
        }
        let tr = serde_json::json!({
            "symbol": "BTCUSDT", "action": "reduce", "size": 1.7, "liquidation": true
        });
        legs.apply_liquidation(&tr).unwrap();
        let panic = legs.size_of("BTCUSDT", "panic");
        let lb = legs.size_of("BTCUSDT", "lb");
        assert!(
            (panic - 9.0).abs() < 1e-9 && (lb - 6.3).abs() < 1e-9,
            "部分强平 1.7 / 17 = 10% ⇒ panic 10→9、lb 7→6.3：实际 {panic} / {lb}"
        );
        assert!(legs.check_invariant("BTCUSDT", 15.3).is_ok());
        // 成交挂在伪腿（由 `liq_trade` 决定，见下一条断言）
        let trade = CryptoTrade {
            decision_time: String::new(),
            symbol: "BTCUSDT".into(),
            time: "2026-10-01 00:01:00".into(),
            date: "2026-10-01".into(),
            action: "liquidation".into(),
            side: "sell".into(),
            size: 1.7,
            price: 89.0,
            fee: 0.0,
            pnl: None,
            note: "强平".into(),
            leg: Some(LEG_LIQUIDATION.into()),
        };
        assert_eq!(trade.leg.as_deref(), Some("__(liquidation)"));
    }

    /// **回归（2026-11-08 修的真缺陷）：没有腿标签的 run 里腿账本必须纯惰性。**
    ///
    /// 病灶（04/Lead 实测）：`LegBook` 原先**无条件**记账 + 对账 ⇒ 老 run（决策里根本没有
    /// `leg` 列）也会被记账，而老 run 里有本账本没建模齐全的路径（跨段账户快照/反手/
    /// 部分强平链…）⇒ 一旦对不上就 fail-closed，把**缺省路径**打红：
    ///   `ETHUSDT 的腿份额合计 105076.769 ≠ 账本净持仓 77800.736` ⇒ rc=3，
    ///   而同一命令在引入腿账本之前 rc=0。
    ///
    /// **能变红**：把 `LegBook::new(enabled)` 改回 `LegBook::default()` + `Enabled` 恒真
    /// （或用例里的 `new(false)` 改 `new(true)`）⇒ 本条立刻红。
    #[test]
    fn leg_book_is_inert_when_disabled() {
        let mut legs = LegBook::new(false);
        assert!(!legs.is_enabled(), "`new(false)` 必须是**不启用**");
        assert!(
            !LegBook::default().is_enabled(),
            "`Default` 也必须是不启用（惰性才是安全缺省）"
        );
        // 无论怎么喂，都不许记账、不许发难
        legs.apply(
            &serde_json::json!({"symbol":"BTCUSDT","action":"open","size":10.0}),
            Some("panic"),
        )
        .unwrap();
        legs.apply_liquidation(&serde_json::json!({
            "symbol":"BTCUSDT","action":"close","size":10.0
        }))
        .unwrap();
        assert_eq!(legs.total_of("BTCUSDT"), 0.0, "未启用时不许记任何账");
        assert!(
            legs.check_invariant("BTCUSDT", 77800.736).is_ok(),
            "未启用时不许对账（否则没建模的路径会把缺省 run 打红 —— 这就是那次 rc=3）"
        );
        // 显式启用后才恢复记账与对账
        let mut on = LegBook::new(true);
        assert!(on.is_enabled());
        on.apply(
            &serde_json::json!({"symbol":"ETHUSDT","action":"open","size":5.0}),
            None,
        )
        .unwrap();
        assert_eq!(on.total_of("ETHUSDT"), 5.0);
        assert!(on.check_invariant("ETHUSDT", 5.0).is_ok());
        assert!(on.check_invariant("ETHUSDT", 999.0).is_err());
    }

    /// **接线钉子（能变红）**：`run()` 必须把"本 run 有没有腿"喂给账本。
    ///
    /// 为什么用源码钉子：这条接线一旦退回 `LegBook::default()`，上面那条惰性用例照样绿
    /// （它直接构造 `LegBook`），而**真实缺省 run** 又会开始记账 ⇒ 打红缺省路径。
    #[test]
    fn leg_book_is_wired_to_legs_enabled() {
        const THIS: &str = include_str!("engine_crypto.rs");
        assert!(
            THIS.contains("let mut legs = LegBook::new(legs_enabled);"),
            "run() 必须用 LegBook::new(legs_enabled) 构造账本 —— 否则缺省 run 会被记账/对账"
        );
        // 用 concat! 拼探针，免得**本行自己**被数进去（自匹配陷阱，同 `state_crypto` 的先例）
        assert!(
            !THIS.contains(concat!("let mut legs = LegBook::", "default();")),
            "run() 不许再用 LegBook::default()（= 忘了喂 legs_enabled）"
        );
    }

    // ══════════════════════════════════════════════════════════════════════════
    // DEF-20261108-07：`leg` 的语义必须**按行类型**区分（开仓行 = 归属声明；
    // 平仓/减仓行 = 平哪条腿）。下面两条用例在**修复前必红**。
    // ══════════════════════════════════════════════════════════════════════════

    /// **开仓行上的 `leg` 不得改变「反向持仓 ⇒ 平净持仓」**（判据①）。
    ///
    /// 构造：先开多 10（`leg='panic'`），再来一条**开仓行**（`reduce_only=False`、无 close_frac）
    /// 的 `sell` 带 `leg='panic'` —— 落到"持多"的标的上 ⇒ 语义应是**反向持仓 ⇒ 整笔平掉净持仓**。
    /// 修复前：它被当成"平 panic 腿"，而 panic 腿份额恰好也是 10 ⇒ **这条用例靠 size 分辨不出来**，
    /// 所以关键在于**第三条**（腿名不同 ⇒ 该腿不存在 ⇒ 拒单）。
    #[test]
    fn leg_on_open_row_must_not_change_net_close() {
        let _owned = flat_bars(6);
        let bars: Vec<&str> = _owned.iter().map(String::as_str).collect();
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',10.0,'panic',NULL,false",
            // 开仓行 + 腿名打错（这条腿在账本里不存在）：语义是"反向持仓 ⇒ 平净持仓"
            "'BTCUSDT','2026-10-01 00:01:00','sell',NULL,'ub',NULL,false",
        ];
        let (b, d) = fixture_dec_cols(
            &bars,
            "ts_code, time, action, qty, leg, close_frac, reduce_only",
            &dec,
        );
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg_no_fee()).expect("run");
        assert!(
            s.rejects.is_empty(),
            "开仓行不许因「腿不存在」拒单（它只是归属声明）：{:?}",
            s.rejects
        );
        assert_eq!(s.trades.len(), 2, "应两笔都能成交：{:?}", s.trades);
        assert_eq!(s.trades[1].action, "close", "反向持仓 ⇒ 整笔平掉净持仓");
        assert_eq!(s.trades[1].size, 10.0, "平的是净持仓 10（不是「那条腿」）");
        assert_eq!(
            s.trades[1].leg, None,
            "净持仓平仓不归属任何一条腿（leg 记 NULL）"
        );
        assert_eq!(s.open_positions, 0, "末态清仓");
    }

    /// **同一条用例的对照臂**：把上一条的 `leg` 去掉 ⇒ 读数**逐位相同**（判据③的引擎级形态）。
    #[test]
    fn leg_on_open_row_does_not_change_any_readout() {
        let _owned = flat_bars(6);
        let bars: Vec<&str> = _owned.iter().map(String::as_str).collect();
        let mk = |with_leg: bool| {
            let leg = if with_leg { "'ub'" } else { "NULL" };
            let dec = [
                format!("'BTCUSDT','2026-10-01 00:00:00','buy',10.0,'panic',NULL,false").leak()
                    as &str,
                format!("'BTCUSDT','2026-10-01 00:01:00','sell',NULL,{leg},NULL,false").leak()
                    as &str,
            ];
            let (b, d) = fixture_dec_cols(
                &bars,
                "ts_code, time, action, qty, leg, close_frac, reduce_only",
                &dec,
            );
            let store = Store::open_ex(&b, &d, None).expect("open");
            let s = run(&store, &cfg_no_fee()).expect("run");
            format!(
                "trades={:?} rejects={} cash={} fees={} open={} eq={:?}",
                s.trades
                    .iter()
                    .map(|t| (
                        t.action.clone(),
                        t.side.clone(),
                        t.size.to_bits(),
                        t.price.to_bits(),
                        t.leg.clone()
                    ))
                    .collect::<Vec<_>>(),
                s.rejects.len(),
                s.cash_final.to_bits(),
                s.fees_total.to_bits(),
                s.open_positions,
                s.equity
                    .iter()
                    .map(|e| (e.1.to_bits(), e.2.to_bits()))
                    .collect::<Vec<_>>()
            )
        };
        let a = mk(false);
        let b = mk(true);
        assert_eq!(
            a, b,
            "开仓行贴不贴 `leg` 必须**完全等价**（贴了就少成交/多拒单 = DEF-20261108-07）"
        );
    }

    /// 临时目录（`--emit-state` 用例用）。
    fn temp_dir(tag: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!(
            "adata_{tag}_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    /// 读 parquet 的列名（`DESCRIBE` 原样顺序）。
    fn parquet_columns(p: &std::path::Path) -> Vec<String> {
        let con = Connection::open_in_memory().unwrap();
        let q = p.to_string_lossy().replace('\'', "''");
        let mut st = con
            .prepare(&format!(
                "SELECT column_name FROM (DESCRIBE SELECT * FROM read_parquet('{q}'))"
            ))
            .unwrap();
        let it = st.query_map([], |r| r.get::<_, String>(0)).unwrap();
        it.filter_map(Result::ok).collect()
    }

    /// 读 parquet 某一列（字符串），保持行序。
    fn parquet_strings(p: &std::path::Path, col: &str) -> Vec<Option<String>> {
        let con = Connection::open_in_memory().unwrap();
        let q = p.to_string_lossy().replace('\'', "''");
        let mut st = con
            .prepare(&format!("SELECT {col} FROM read_parquet('{q}')"))
            .unwrap();
        let it = st.query_map([], |r| r.get::<_, Option<String>>(0)).unwrap();
        it.filter_map(Result::ok).collect()
    }

    // ══════════════════════════════════════════════════════════════════════════
    // 决策执行**全序化**（DEF-20261108-04 根因，2026-11-08）
    // ══════════════════════════════════════════════════════════════════════════

    /// 把 f64 变成**逐位**可比的串（`Debug` 对 -0.0/NaN 的表示够用，但这里要的是"位相同"）。
    fn bits(x: f64) -> String {
        format!("{:016x}", x.to_bits())
    }

    /// 一次 run 的**读数指纹**：成交流水（逐字段逐位）+ 拒单 + 权益曲线 + 关键标量。
    ///
    /// 只要两条 run 的指纹相同，那么"文件行序 / 无关列 / hold 行"这类**非引擎输入**
    /// 就没有渗透进结果 —— 这正是 DEF-20261108-04 要钉住的性质。
    fn readout_fingerprint(s: &CryptoSummary) -> String {
        let mut out = String::new();
        for t in &s.trades {
            out.push_str(&format!(
                "T|{}|{}|{}|{}|{}|{}|{}|{}\n",
                t.decision_time,
                t.symbol,
                t.time,
                t.action,
                t.side,
                bits(t.size),
                bits(t.price),
                bits(t.fee)
            ));
        }
        for r in &s.rejects {
            out.push_str(&format!("R|{}|{}|{}\n", r.decision_time, r.side, r.reason));
        }
        for (d, c, e) in &s.equity {
            out.push_str(&format!("E|{d}|{}|{}\n", bits(*c), bits(*e)));
        }
        out.push_str(&format!(
            "S|cash={}|fees={}|open={}|liq={}|funding={}|decisions={}\n",
            bits(s.cash_final),
            bits(s.fees_total),
            s.open_positions,
            s.liquidations,
            bits(s.funding_paid),
            s.decisions_total
        ));
        out
    }

    /// **回归（能变红）：同一组决策，文件行序 / 无关列 / hold 行怎么变，结果都必须逐位相同。**
    ///
    /// 病灶（DEF-20261108-04 证据 `证据_E7_根因_并列行次序.txt`）：原 `ORDER BY
    /// time, ts_code, action DESC` 不是全序 —— 同一 `(time, ts_code, action)` 的两行
    /// （"反手成对"：`reduce_only=true` 的 `sig:close` + `reduce_only=false` 的 `sig:open`）
    /// 次序由 **DuckDB 物理扫描顺序**决定 ⇒ 文件一变次序就翻 ⇒ 一笔反过来以后
    /// 成交/拒单/权益路径全变。
    ///
    /// 本用例同时钉两件事：
    /// ① **决策序列本身**（`Store::decisions()` 的输出）与文件形状无关；
    /// ② 三份文件（原序 / 倒序 / 加无关列且乱序 + hold 行）的**读数指纹逐位相同**。
    ///
    /// **能变红**：把 `input.rs::decisions()` 的并列键去掉（回到 `ORDER BY time, ts_code,
    /// action DESC`）⇒ ② 必红（红证据见 `工作区\腿账本_20261108\报告.md`「全序化」一节）。
    #[test]
    fn decision_order_is_total_and_independent_of_file_shape() {
        let _bars_owned = flat_bars(5);
        let bars: Vec<&str> = _bars_owned.iter().map(String::as_str).collect();
        // 同一根 bar 上的「反手成对」：先平（reduce_only）+ 后开（普通 sell）。
        // 顺序一旦翻转：先开后平 ⇒ 普通 sell 把多头反手平掉、reduce_only 落在空仓被拒
        // ⇒ 成交 2 笔 / 拒单 1 笔；先平后开 ⇒ 成交 3 笔 / 拒单 0 笔。**读数必然不同**。
        let cols = "ts_code, time, action, reduce_only, qty";
        let a = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',false,10.0",
            "'BTCUSDT','2026-10-01 00:01:00','sell',true,NULL",
            "'BTCUSDT','2026-10-01 00:01:00','sell',false,NULL",
        ];
        // ② 打乱行序（把成对的两行顺序对调 + 把开仓行挪到最后）
        let b = [
            "'BTCUSDT','2026-10-01 00:01:00','sell',false,NULL",
            "'BTCUSDT','2026-10-01 00:01:00','sell',true,NULL",
            "'BTCUSDT','2026-10-01 00:00:00','buy',false,10.0",
        ];
        // ③ 增无关列（signal/step/note）+ 插一行 hold + 再打乱
        let cols_c = "ts_code, time, action, reduce_only, qty, signal, step, note";
        let c = [
            "'BTCUSDT','2026-10-01 00:01:00','sell',false,NULL,0.0,1,'sig:open'",
            "'BTCUSDT','2026-10-01 00:01:00','hold',NULL,NULL,0.0,NULL,'sig:hold'",
            "'BTCUSDT','2026-10-01 00:01:00','sell',true,NULL,0.0,0,'sig:close'",
            "'BTCUSDT','2026-10-01 00:00:00','buy',false,10.0,1.0,0,'sig:open'",
        ];

        let run_one = |cols: &str, rows: &[&str]| -> (Vec<String>, String) {
            let (bp, dp) = fixture_dec_cols(&bars, cols, rows);
            let store = Store::open_ex(&bp, &dp, None).expect("open");
            // ① 决策序列（引擎真正要执行的内容与次序）
            let seq: Vec<String> = store
                .decisions()
                .expect("decisions")
                .iter()
                .map(|d| {
                    format!(
                        "{}|{}|{}|{}|{:?}",
                        d.time, d.ts_code, d.action, d.reduce_only, d.qty
                    )
                })
                .collect();
            let s = run(&store, &cfg_no_fee()).expect("run");
            (seq, readout_fingerprint(&s))
        };

        let (seq_a, fp_a) = run_one(cols, &a);
        let (seq_b, fp_b) = run_one(cols, &b);
        let (seq_c, fp_c) = run_one(cols_c, &c);

        // ① 决策序列与文件行序/无关列无关
        assert_eq!(
            seq_a, seq_b,
            "行序变了、决策执行次序也变了 ⇒ ORDER BY 不是全序（DEF-20261108-04）"
        );
        assert_eq!(
            seq_a, seq_c,
            "加无关列/加 hold 行后执行次序变了 ⇒ 并列键泄漏进了非引擎输入"
        );
        // 先平后开（`reduce_only=true` 在前）—— 这就是本项目的「先减后增」纪律
        assert_eq!(
            seq_a[1], "2026-10-01 00:01:00|BTCUSDT|sell|true|None",
            "并列对里的 `reduce_only=true`（sig:close）必须排在前面：{seq_a:?}"
        );
        // ② 读数逐位相同
        assert_eq!(fp_a, fp_b, "同一组决策、不同行序 ⇒ 读数必须逐位相同");
        assert_eq!(fp_a, fp_c, "加无关列/hold 行 ⇒ 读数必须逐位相同");
        // 自身校验：这一对决策的"先平后开"确实产生 3 笔成交（否则用例没有鉴别力）
        assert!(
            fp_a.matches("\nT|").count() + usize::from(fp_a.starts_with("T|")) == 3,
            "本夹具必须让两笔都成交（3 笔成交 = 开 + 平 + 反手开）：\n{fp_a}"
        );
    }

    // ══════════════════════════════════════════════════════════════════════════
    // DEF-20261109-03：**初始保证金 ≥ 维持保证金**（开仓即强平）—— 第三道校验
    // ══════════════════════════════════════════════════════════════════════════

    /// 判据①（任务书给的数）：**名义 136.3 万 / 5x / mmr 26.281% ⇒ 必须拒单**。
    ///
    /// 口径复刻实测那批（PYTHUSDT 2026-02-05，见 `方向1_逐笔.csv`）：
    /// * 权益 140 万、`frac=0.1947`、杠杆 5x ⇒ 名义 **1,362,900**、初始保证金 **272,580**；
    /// * 维持保证金（累进式，单档 26.281%）= **358,152** > 272,580 ⇒ **开仓即强平**。
    ///
    /// 关键：本用例**不装杠杆档位表**（`leverage_brackets=None`）⇒ 拒单只可能来自第三道校验，
    /// 不是 DEF-20261109-02 说的"名义额超该档 cap"。
    ///
    /// 同时验证对照开关：`no_margin_check=true` ⇒ 同一笔**能开出来**（证明拦它的是这条校验）。
    #[test]
    fn margin_check_rejects_open_when_mmr_exceeds_inverse_leverage() {
        let path = tmp_json(
            "mmr_short",
            r#"{"symbols":{"BTCUSDT":{"liq_fee_rate":0.0125,"tiers":[
                 {"notional_cap":1000000000000.0,"maintenance_rate":0.26281,
                  "cumulative_maintenance_amount":0.0}]}}}"#,
        );
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.1947,5"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, frac, leverage", &dec);

        let mut c = cfg();
        c.capital = 1_400_000.0;
        c.maint_tiers = Some(path.clone());

        // ── 5x：必须拒单，且进**独立桶**（不是 lever_rejects）──
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &c).expect("run");
        assert_eq!(
            s.trades.len(),
            0,
            "5x + mmr 26.281% ⇒ 初始保证金 < 维持保证金，不该成交：{:?}",
            s.trades
        );
        assert_eq!(
            s.margin_short_n, 1,
            "必须进独立桶 margin_short：{:?}",
            s.rejects
        );
        assert_eq!(
            s.leverage_cap_rejects_n, 0,
            "本条不许落进 lever_rejects（那是 DEF-20261109-02 的 A/B 混桶）"
        );
        let msg = s.margin_short_samples.first().expect("必须有拒单样本点名");
        assert!(
            msg.contains("开仓即强平") && msg.contains("26.281") && msg.contains("5x"),
            "拒单原因必须点名 杠杆 / mmr / 结论：{msg}"
        );

        // ── 对照开关：关掉校验 ⇒ 同一笔能开出来（证明拦它的就是这条校验）──
        let mut c2 = c.clone();
        c2.no_margin_check = true;
        let s2 = run(&store, &c2).expect("run");
        assert!(
            s2.trades.iter().any(|t| t.action == "open"),
            "关掉校验后必须能开仓（否则本用例没有鉴别力）：{:?}",
            s2.trades
        );
        assert_eq!(s2.margin_short_n, 0, "关掉校验时不许再记这条拒单");

        let _ = std::fs::remove_file(&path);
    }

    /// 判据①后半：**同一名义额改 3x（保证金 45.4 万 > 维持 35.8 万）⇒ 必须放行成交**。
    ///
    /// 这条是"别把校验写过头"的反向判据：5x 该拒、3x 必须成 —— 差别只在保证金够不够。
    #[test]
    fn margin_check_allows_same_notional_at_3x_when_margin_covers_maintenance() {
        let path = tmp_json(
            "mmr_ok3x",
            r#"{"symbols":{"BTCUSDT":{"liq_fee_rate":0.0125,"tiers":[
                 {"notional_cap":1000000000000.0,"maintenance_rate":0.26281,
                  "cumulative_maintenance_amount":0.0}]}}}"#,
        );
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        // 同一名义 1,362,900：3x ⇒ frac=0.3245（保证金 454,300 > 维持 358,152）⇒ 放行
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.3245,3"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, frac, leverage", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 1_400_000.0;
        c.maint_tiers = Some(path.clone());
        let s = run(&store, &c).expect("run");
        assert_eq!(
            s.trades.len(),
            1,
            "3x 下保证金 454,300 > 维持 358,152 ⇒ 必须成交（校验不许写过头）：{:?}",
            s.rejects
        );
        assert_eq!(s.margin_short_n, 0, "3x 不该触发这条拒单：{:?}", s.rejects);
        assert_eq!(s.liquidations, 0, "3x 下开仓即强平不该发生");
        let _ = std::fs::remove_file(&path);
    }

    /// 判据补充：**没装维持保证金表 ⇒ 这条校验一次都不生效**（未覆盖 ≠ 拒单）。
    ///
    /// 这是"不许把它变成隐性全局闸"的守门：存量 run 里没有 `--maint-tiers` 的那部分
    /// 必须与改动前**逐位相同**（以此为据，历史读数才敢继续引用）。
    #[test]
    fn margin_check_inactive_without_maint_tiers_table() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy',0.1947,5"];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, frac, leverage", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.capital = 1_400_000.0;
        c.maint_tiers = None; // 没表
        let s = run(&store, &c).expect("run");
        assert_eq!(
            s.trades.len(),
            1,
            "没表 ⇒ 校验不启用，照常成交：{:?}",
            s.rejects
        );
        assert_eq!(s.margin_short_n, 0);
    }

    // ══════════════════════════════════════════════════════════════════════════
    // 契约 v10（2026-11-25）：**订单类型与成交价建模**（限价单 / 条件单）
    // ══════════════════════════════════════════════════════════════════════════
    //
    // 每条用例都对应 `.agents\docs\策略层契约.md` §13 的一条判据；
    // 语义正本 = `sim_core::order`（币安 USDⓈ-M 口径，链接在模块文档里）。

    /// 稀疏事件序列：`(time, open, high, low, close)` ⇒ 单标的 bar 行。
    fn ohlc(rows: &[(&str, f64, f64, f64, f64)]) -> Vec<String> {
        rows.iter()
            .map(|(t, o, h, l, c)| format!("'BTCUSDT','{t}',{o},{h},{l},{c},0,0"))
            .collect()
    }

    const ORDER_COLS: &str =
        "ts_code, time, action, qty, reduce_only, order_type, limit_px, trigger_px, tif";

    /// **判据①（零回归）：订单四列全 NULL ⇒ 与"根本没有这四列"逐位相同。**
    ///
    /// 这是所有其它用例的前提：历史 decisions（4210 份）没有这四列，跑出来的成交价/费用/
    /// 权益必须一位不差。**能变红**：把 `parse_order_specs` 的"四列全空 ⇒ None"删掉、
    /// 或让 `execute(fill=None)` 走 maker 费率 ⇒ 下面的费用/价格断言当场红。
    #[test]
    fn order_columns_absent_keeps_behavior_identical() {
        let b = ohlc(&[
            ("2026-10-01 00:00:00", 100.0, 101.0, 99.0, 100.5),
            ("2026-10-01 00:01:00", 100.5, 102.0, 100.0, 101.5),
            ("2026-10-01 00:02:00", 101.5, 103.0, 101.0, 102.5),
        ]);
        let bars: Vec<&str> = b.iter().map(String::as_str).collect();
        let (p_old, q_old) = fixture_dec_cols(
            &bars,
            "ts_code, time, action, qty",
            &["'BTCUSDT','2026-10-01 00:00:00','buy',1.0"],
        );
        let (p_new, q_new) = fixture_dec_cols(
            &bars,
            ORDER_COLS,
            &["'BTCUSDT','2026-10-01 00:00:00','buy',1.0,false,NULL,NULL,NULL,NULL"],
        );
        let s_old = run(&Store::open_ex(&p_old, &q_old, None).expect("open"), &cfg()).expect("run");
        let s_new = run(&Store::open_ex(&p_new, &q_new, None).expect("open"), &cfg()).expect("run");

        assert_eq!(s_old.trades.len(), 1);
        assert_eq!(s_new.trades.len(), 1);
        // 逐位比较：成交价 / 数量 / 费用 / 权益曲线（f64 用 ==：要求一位不差）
        assert_eq!(
            s_old.trades[0].price, s_new.trades[0].price,
            "成交价逐位不变"
        );
        assert_eq!(s_old.trades[0].size, s_new.trades[0].size);
        assert_eq!(s_old.trades[0].fee, s_new.trades[0].fee, "费用逐位不变");
        assert_eq!(s_old.fees_total, s_new.fees_total);
        assert_eq!(s_old.equity, s_new.equity, "权益曲线逐位不变");
        // 订单回执全 0（结构存在、数值不影响读数）
        assert_eq!(s_new.orders.placed_n, 0);
        assert_eq!(s_new.orders.filled_n, 0);
        assert_eq!(s_new.orders.cancelled_n, 0);
        assert!(s_new.orders.leftover.is_empty());
    }

    /// **判据②：显式 `order_type='MARKET'` 与"四列全空"同解。**
    ///
    /// 币安市价单是**真实存在的**类型（不是"没填"），策略可能显式写 MARKET；
    /// 它必须与历史缺省路径同价同费（吃滑点 + taker）。
    #[test]
    fn explicit_market_type_matches_absent_columns() {
        let b = ohlc(&[
            ("2026-10-01 00:00:00", 100.0, 101.0, 99.0, 100.5),
            ("2026-10-01 00:01:00", 100.5, 102.0, 100.0, 101.5),
        ]);
        let bars: Vec<&str> = b.iter().map(String::as_str).collect();
        let (p1, q1) = fixture_dec_cols(
            &bars,
            ORDER_COLS,
            &["'BTCUSDT','2026-10-01 00:00:00','buy',1.0,false,NULL,NULL,NULL,NULL"],
        );
        let (p2, q2) = fixture_dec_cols(
            &bars,
            ORDER_COLS,
            &["'BTCUSDT','2026-10-01 00:00:00','buy',1.0,false,'MARKET',NULL,NULL,NULL"],
        );
        let mut c = cfg();
        c.slippage = 0.001; // 让"吃不吃滑点"可观测
        let a = run(&Store::open_ex(&p1, &q1, None).expect("open"), &c).expect("run");
        let b2 = run(&Store::open_ex(&p2, &q2, None).expect("open"), &c).expect("run");
        assert_eq!(a.trades[0].price, b2.trades[0].price, "MARKET 与缺省同价");
        assert_eq!(a.trades[0].fee, b2.trades[0].fee, "MARKET 与缺省同费");
    }

    /// **判据③：限价单 —— 当根可成交 ⇒ 吃单价（reference）taker；簿内触及 ⇒ 自己的限价 maker。**
    ///
    /// bar 序列（决策在 t0，缺省 `next_open` ⇒ 成交 bar = t1）：
    /// * t1 `o=100 h=101 l=99`：买限价 **99.5** ⇒ 参考价 100 > 99.5（吃不到），但 `low=99 ≤ 99.5`
    ///   ⇒ 簿内触及 ⇒ **@99.5 maker**。
    /// * 同一根 bar 买限价 **101** ⇒ 参考价 100 ≤ 101 ⇒ 立即成交 **@100 taker**（吃单）。
    #[test]
    fn limit_fills_at_limit_as_maker_when_price_comes_to_it() {
        let b = ohlc(&[
            ("2026-10-01 00:00:00", 100.0, 100.0, 100.0, 100.0),
            ("2026-10-01 00:01:00", 100.0, 101.0, 99.0, 100.0),
        ]);
        let bars: Vec<&str> = b.iter().map(String::as_str).collect();
        let (p, q) = fixture_dec_cols(
            &bars,
            ORDER_COLS,
            &["'BTCUSDT','2026-10-01 00:00:00','buy',1.0,false,'LIMIT',99.5,NULL,NULL"],
        );
        let mut c = cfg();
        c.slippage = 0.01; // maker 不该吃滑点：价格必须恰好 99.5
        let s = run(&Store::open_ex(&p, &q, None).expect("open"), &c).expect("run");
        assert!(s.rejects.is_empty(), "不该拒单：{:?}", s.rejects);
        assert_eq!(s.trades.len(), 1);
        assert_eq!(
            s.trades[0].price, 99.5,
            "簿内触及 ⇒ 成交价 = 自己的限价（不吃滑点）"
        );
        // maker 费率 0.0002 × 99.5 × 1.0；taker 会是 0.0005
        assert!(
            (s.trades[0].fee - 99.5 * 0.0002).abs() < 1e-9,
            "maker 费率（实测 {}）",
            s.trades[0].fee
        );
        assert_eq!(s.orders.placed_n, 0, "当根就成交的单不进簿");
    }

    /// **判据④：市价可成交的限价单 = 吃单（@参考价 taker），不是 maker。**
    ///
    /// 币安语义：限价单价格优于盘口时**立刻按市价撮合**（吃单），只有挂进簿里等
    /// 才享受 maker 费率。这条防止"限价单一律 maker"的常见误建模。
    #[test]
    fn marketable_limit_crosses_as_taker_at_reference_price() {
        let b = ohlc(&[
            ("2026-10-01 00:00:00", 100.0, 100.0, 100.0, 100.0),
            ("2026-10-01 00:01:00", 100.0, 101.0, 99.0, 100.0),
        ]);
        let bars: Vec<&str> = b.iter().map(String::as_str).collect();
        let (p, q) = fixture_dec_cols(
            &bars,
            ORDER_COLS,
            &["'BTCUSDT','2026-10-01 00:00:00','buy',1.0,false,'LIMIT',101.0,NULL,NULL"],
        );
        let s = run(&Store::open_ex(&p, &q, None).expect("open"), &cfg()).expect("run");
        assert_eq!(s.trades.len(), 1);
        assert_eq!(
            s.trades[0].price, 100.0,
            "可成交 ⇒ 参考价（开盘）成交，不是限价 101"
        );
        assert!(
            (s.trades[0].fee - 100.0 * 0.0005).abs() < 1e-9,
            "吃单 ⇒ taker 费率（实测 {}）",
            s.trades[0].fee
        );
    }

    /// **判据⑤：条件单 STOP_MARKET —— 触发后按"更差者"成交（跳空感知），taker 费率。**
    ///
    /// 平掉已有 1 个多仓：`STOP_MARKET` 触发价 95、方向 sell。
    /// 成交 bar `o=90 h=92 l=89` ⇒ 触发（`low=89 ≤ 95`）且**跳空低开** ⇒ 成交价 = `min(90, 95) = 90`
    /// （= 开盘价，比触发价更差）。**能变红**：把 `trigger_market_px` 改成恒定返回触发价 ⇒ 这里变 95。
    #[test]
    fn stop_market_trigger_fills_at_worse_of_open_and_trigger() {
        let b = ohlc(&[
            ("2026-10-01 00:00:00", 100.0, 100.0, 100.0, 100.0),
            ("2026-10-01 00:01:00", 100.0, 100.0, 100.0, 100.0),
            ("2026-10-01 00:02:00", 90.0, 92.0, 89.0, 91.0),
        ]);
        let bars: Vec<&str> = b.iter().map(String::as_str).collect();
        let (p, q) = fixture_dec_cols(
            &bars,
            ORDER_COLS,
            &[
                // t0 买入 1 个（成交在 t1 开盘 100）
                "'BTCUSDT','2026-10-01 00:00:00','buy',1.0,false,NULL,NULL,NULL,NULL",
                // t1 挂止损市价单（成交 bar = t2）：触发 95
                "'BTCUSDT','2026-10-01 00:01:00','sell',1.0,true,'STOP_MARKET',NULL,95.0,NULL",
            ],
        );
        let s = run(&Store::open_ex(&p, &q, None).expect("open"), &cfg()).expect("run");
        assert!(s.rejects.is_empty(), "不该拒单：{:?}", s.rejects);
        assert_eq!(s.trades.len(), 2, "开仓 + 止损平仓：{:?}", s.trades);
        let exit = &s.trades[1];
        assert_eq!(exit.action, "close");
        assert_eq!(
            exit.price, 90.0,
            "跳空低开 90 < 触发 95 ⇒ 按开盘价成交（比触发价更差；恒定用触发价会得 95）"
        );
        assert!(
            (exit.fee - 90.0 * 0.0005).abs() < 1e-9,
            "条件单触发后是市价成交 ⇒ taker（实测 {}）",
            exit.fee
        );
        assert_eq!(s.open_positions, 0);
    }

    /// **判据⑥：限价单当根不成交 ⇒ 进簿；后续 bar 触及 ⇒ 仍按**自己的限价**成交（跨 bar 续挂）。**
    ///
    /// 这条是"挂单"的核心：t1 挂单没成（`low=99 > 98`），t2 才触及（`low=96.5 ≤ 98`）。
    /// **能变红**：删掉 ③e（`resting_step`）⇒ 永远不成交，trades 只剩 0 笔。
    #[test]
    fn resting_limit_fills_on_later_bar_at_own_limit() {
        let b = ohlc(&[
            ("2026-10-01 00:00:00", 100.0, 100.0, 100.0, 100.0),
            ("2026-10-01 00:01:00", 100.0, 101.0, 99.0, 100.0), // 限价 98 够不到 ⇒ 挂单
            ("2026-10-01 00:02:00", 97.0, 98.5, 96.5, 97.5),    // low 96.5 ≤ 98 ⇒ 成交
        ]);
        let bars: Vec<&str> = b.iter().map(String::as_str).collect();
        let (p, q) = fixture_dec_cols(
            &bars,
            ORDER_COLS,
            &["'BTCUSDT','2026-10-01 00:00:00','buy',1.0,false,'LIMIT',98.0,NULL,NULL"],
        );
        let mut c = cfg();
        c.slippage = 0.01;
        let s = run(&Store::open_ex(&p, &q, None).expect("open"), &c).expect("run");
        assert_eq!(s.orders.placed_n, 1, "当根没成交 ⇒ 进簿一次");
        assert_eq!(s.orders.filled_n, 1, "后续 bar 成交一次");
        assert_eq!(s.trades.len(), 1, "{:?}", s.trades);
        assert_eq!(s.trades[0].price, 98.0, "跨 bar 成交仍按自己的限价");
        assert_eq!(
            s.trades[0].time, "2026-10-01 00:02:00",
            "成交在触及的那根 bar"
        );
        assert!(s.orders.leftover.is_empty(), "已成的不该留在簿上");
    }

    /// **判据⑧：同一标的来了新决策 ⇒ 旧挂单必须被撤（cancel-replace）。**
    ///
    /// t0 挂 LIMIT 98（t1 的 low=99 够不到 ⇒ 进簿）；t1 又挂 LIMIT 97（新决策）⇒ t0 那张应被撤。
    /// t2 的 `low=96.5` 同时够得到 97 与 98 —— 只有**后来那张**能成交。
    /// **能变红**：删掉 `execute` 里的 `cancel_resting` ⇒ 两张单都在簿上、`filled_n=2`、成交额翻倍。
    #[test]
    fn new_decision_replaces_working_limit_order() {
        let b = ohlc(&[
            ("2026-10-01 00:00:00", 100.0, 100.0, 100.0, 100.0),
            ("2026-10-01 00:01:00", 100.0, 101.0, 99.0, 100.0), // 98 够不到 ⇒ 挂单
            ("2026-10-01 00:02:00", 97.0, 98.5, 96.5, 97.5),    // 同时够得到 97 与 98
        ]);
        let bars: Vec<&str> = b.iter().map(String::as_str).collect();
        let (p, q) = fixture_dec_cols(
            &bars,
            ORDER_COLS,
            &[
                "'BTCUSDT','2026-10-01 00:00:00','buy',1.0,false,'LIMIT',98.0,NULL,'GTC'",
                "'BTCUSDT','2026-10-01 00:01:00','buy',1.0,false,'LIMIT',97.0,NULL,'GTC'",
            ],
        );
        let s = run(&Store::open_ex(&p, &q, None).expect("open"), &cfg()).expect("run");
        assert_eq!(
            s.orders.cancelled_n, 1,
            "旧挂单必须被撤一次（实测 {:?}）",
            s.orders.cancel_by_reason
        );
        assert!(
            s.orders.cancel_by_reason.contains_key("replaced"),
            "撤单理由要能回答『为什么没成交』：{:?}",
            s.orders.cancel_by_reason
        );
        // 新决策那张在激活根就成交（参考价 97 == 限价 97）⇒ 直接进 `trades`，
        // **不计** `filled_n`（`OrderStats::filled_n` 的口径 = 挂单后续成交）。
        assert_eq!(
            s.orders.filled_n, 0,
            "激活根当场成交不计挂单成交数：{:?}",
            s.orders
        );
        assert_eq!(s.trades.len(), 1, "{:?}", s.trades);
        assert_eq!(s.trades[0].price, 97.0, "成交的是新限价 97，不是旧 98");
    }

    /// **判据⑨：市价决策同样要撤掉同标的的在簿挂单**（意图被推翻，别留幽灵单）。
    ///
    /// t0 挂 LIMIT 98 进簿；t1 改主意发市价买 ⇒ 旧单被撤、市价在 t2 开盘 100 成交；
    /// 若幽灵单还在，t3（`low=96`）会再以 98 成交一笔 ⇒ `trades.len()` 变 2。
    #[test]
    fn market_decision_cancels_working_limit_order() {
        let b = ohlc(&[
            ("2026-10-01 00:00:00", 100.0, 100.0, 100.0, 100.0),
            ("2026-10-01 00:01:00", 100.0, 101.0, 99.0, 100.0),
            ("2026-10-01 00:02:00", 100.0, 100.5, 99.5, 100.0),
            ("2026-10-01 00:03:00", 100.0, 100.0, 96.0, 97.0),
        ]);
        let bars: Vec<&str> = b.iter().map(String::as_str).collect();
        let (p, q) = fixture_dec_cols(
            &bars,
            ORDER_COLS,
            &[
                "'BTCUSDT','2026-10-01 00:00:00','buy',1.0,false,'LIMIT',98.0,NULL,'GTC'",
                "'BTCUSDT','2026-10-01 00:01:00','buy',1.0,false,NULL,NULL,NULL,NULL",
            ],
        );
        let s = run(&Store::open_ex(&p, &q, None).expect("open"), &cfg()).expect("run");
        assert_eq!(s.orders.cancelled_n, 1, "市价决策也要撤旧挂单");
        assert_eq!(s.trades.len(), 1, "不该有幽灵单补成交：{:?}", s.trades);
        assert_eq!(s.trades[0].price, 100.0, "市价按 t2 开盘成交");
        assert!(s.orders.leftover.is_empty(), "簿上不该留单");
    }

    /// **判据⑦：IOC 未立即成交 ⇒ 撤单（不挂单）；GTX 会成交 ⇒ 撤单（post-only）。**
    ///
    /// 两条都在同一根 bar 上判，都不产生成交 —— 但必须**可见**（撤单计数 + 原因）。
    /// **能变红**：把 `tif` 一律当 GTC ⇒ 两条都变成"挂单"，`cancelled_n` 归 0。
    #[test]
    fn ioc_and_gtx_are_cancelled_visibly() {
        let b = ohlc(&[
            ("2026-10-01 00:00:00", 100.0, 100.0, 100.0, 100.0),
            ("2026-10-01 00:01:00", 100.0, 101.0, 99.0, 100.0),
        ]);
        let bars: Vec<&str> = b.iter().map(String::as_str).collect();
        // IOC：限价 98 在 t1 够不到（low=99）⇒ 立即撤
        let (p1, q1) = fixture_dec_cols(
            &bars,
            ORDER_COLS,
            &["'BTCUSDT','2026-10-01 00:00:00','buy',1.0,false,'LIMIT',98.0,NULL,'IOC'"],
        );
        let s1 = run(&Store::open_ex(&p1, &q1, None).expect("open"), &cfg()).expect("run");
        assert!(s1.trades.is_empty(), "IOC 不成交：{:?}", s1.trades);
        assert_eq!(s1.orders.cancelled_n, 1);
        assert_eq!(
            s1.orders.cancel_by_reason.get("not_immediately_filled"),
            Some(&1),
            "撤单原因：{:?}",
            s1.orders.cancel_by_reason
        );
        assert_eq!(s1.orders.placed_n, 0, "IOC 不挂单");

        // GTX：限价 101 在 t1 会成交（open 100 ≤ 101）⇒ post-only 撤单
        let (p2, q2) = fixture_dec_cols(
            &bars,
            ORDER_COLS,
            &["'BTCUSDT','2026-10-01 00:00:00','buy',1.0,false,'LIMIT',101.0,NULL,'GTX'"],
        );
        let s2 = run(&Store::open_ex(&p2, &q2, None).expect("open"), &cfg()).expect("run");
        assert!(s2.trades.is_empty(), "GTX 不许吃单：{:?}", s2.trades);
        assert_eq!(
            s2.orders.cancel_by_reason.get("would_cross_post_only"),
            Some(&1),
            "撤单原因：{:?}",
            s2.orders.cancel_by_reason
        );
    }

    /// **判据⑧：条件单未触发 ⇒ 挂着等（不是撤单、不是死掉）；后续 bar 触发 ⇒ 成交。**
    ///
    /// ⚠️ **语义细节（实测得来，别按直觉写用例）**：引擎把"下单"看作发生在**成交 bar**
    /// （`next_open` ⇒ 决策次一根）的**开盘**，激活判定用的是那根 bar 自身的 `o/h/l`
    /// —— 与 `execute` 用 `dbar` 而非决策 bar 同源（不许用决策时刻之后的行情去回溯）。
    /// ⇒ 要让"等待"可观测，必须让**成交 bar 不触发、再后一根才触发**。
    ///
    /// bar 序列（决策都在 t0/t1，`next_open` ⇒ 卖单成交 bar = t2）：
    /// * t2 `o=98 h=99 l=96`：触发价 95 ⇒ `low 96 > 95` **未触发** ⇒ 挂单等待（placed_n=1）
    /// * t3 `o=96 h=97 l=94`：`low 94 ≤ 95` ⇒ 触发 ⇒ `min(open 96, trigger 95) = 95` 成交
    #[test]
    fn conditional_waits_for_trigger_then_fires() {
        let b = ohlc(&[
            ("2026-10-01 00:00:00", 100.0, 100.0, 100.0, 100.0),
            ("2026-10-01 00:01:00", 100.0, 100.0, 100.0, 100.0),
            ("2026-10-01 00:02:00", 98.0, 99.0, 96.0, 97.0),
            ("2026-10-01 00:03:00", 96.0, 97.0, 94.0, 95.0),
        ]);
        let bars: Vec<&str> = b.iter().map(String::as_str).collect();
        let (p, q) = fixture_dec_cols(
            &bars,
            ORDER_COLS,
            &[
                "'BTCUSDT','2026-10-01 00:00:00','buy',1.0,false,NULL,NULL,NULL,NULL",
                "'BTCUSDT','2026-10-01 00:01:00','sell',1.0,true,'STOP_MARKET',NULL,95.0,NULL",
            ],
        );
        let s = run(&Store::open_ex(&p, &q, None).expect("open"), &cfg()).expect("run");
        assert_eq!(s.orders.placed_n, 1, "成交 bar 未触发 ⇒ 挂单等待一次");
        assert_eq!(s.orders.filled_n, 1, "后续 bar 触发成交");
        assert_eq!(s.trades.len(), 2);
        assert_eq!(s.trades[1].price, 95.0, "无跳空 ⇒ 触发价成交");
        assert_eq!(
            s.trades[1].time, "2026-10-01 00:03:00",
            "成交在真正触发的那根 bar：{:?}",
            s.trades[1]
        );
        assert!(s.orders.leftover.is_empty(), "已成的不该留在簿上");
    }

    /// **判据⑨（fail-closed）：只给 `limit_px` 不给 `order_type` ⇒ 整跑 `bad_args`。**
    ///
    /// 猜类型会让"看着是条件单、实际按限价成交"，静默改变成交价 —— 必须拒。
    #[test]
    fn price_columns_without_order_type_are_rejected_loudly() {
        let b = ohlc(&[
            ("2026-10-01 00:00:00", 100.0, 100.0, 100.0, 100.0),
            ("2026-10-01 00:01:00", 100.0, 101.0, 99.0, 100.0),
        ]);
        let bars: Vec<&str> = b.iter().map(String::as_str).collect();
        let (p, q) = fixture_dec_cols(
            &bars,
            ORDER_COLS,
            &["'BTCUSDT','2026-10-01 00:00:00','buy',1.0,false,NULL,98.0,NULL,NULL"],
        );
        let store = Store::open_ex(&p, &q, None).expect("open");
        let err = run(&store, &cfg()).expect_err("必须拒跑");
        assert!(
            err.contains("拒绝猜类型") && err.starts_with("bad_args:"),
            "错误文案必须点名原因：{err}"
        );
    }

    /// **判据⑩（fail-closed）：限价单缺 `limit_px` ⇒ 整跑 `bad_args`（不按市价兜底）。**
    #[test]
    fn limit_without_price_is_rejected_loudly() {
        let b = ohlc(&[
            ("2026-10-01 00:00:00", 100.0, 100.0, 100.0, 100.0),
            ("2026-10-01 00:01:00", 100.0, 101.0, 99.0, 100.0),
        ]);
        let bars: Vec<&str> = b.iter().map(String::as_str).collect();
        let (p, q) = fixture_dec_cols(
            &bars,
            ORDER_COLS,
            &["'BTCUSDT','2026-10-01 00:00:00','buy',1.0,false,'LIMIT',NULL,NULL,NULL"],
        );
        let store = Store::open_ex(&p, &q, None).expect("open");
        let err = run(&store, &cfg()).expect_err("必须拒跑");
        assert!(err.contains("limit_px"), "要点名缺哪一列：{err}");
    }

    // ══════════════════════════════════════════════════════════════════════════
    // W81 F1/F2（2026-12-29 老板拍板；W80 审计 D1/D2）：回测对齐实盘的两处修
    // ══════════════════════════════════════════════════════════════════════════

    /// 🔴 **W81 F1**：`next_open` 的 weight 定仓权益 = **决策时刻**（上一时刻末）权益，
    /// 不是成交 bar 收盘权益（旧口径领先成交价 1 根 bar，W80 D1）。
    ///
    /// 夹具：A 先买 50%（t0 决策 → t1 开盘 100 成交）→ t1 决策 B 买 30% → t2 开盘 100 成交；
    /// t2 收盘 A 涨到 200 ⇒ 权益 10 万 → 15 万。
    /// · 旧口径（成交 bar 收盘权益 15 万）⇒ B 目标 4.5 万 ÷ 100 = **450** 张；
    /// · 新口径（t1 末权益 10 万）⇒ B 目标 3 万 ÷ 100 = **300** 张。
    /// **能变红**：把 `decision_equity` 换回 `pf.equity(marks)` ⇒ B 的 size 变 450。
    #[test]
    fn weight_sizing_uses_decision_time_equity_not_fill_bar_close() {
        let bars = [
            "'AUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'AUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'AUSDT','2026-10-01 00:02:00',100.0,200.0,100.0,200.0,0,0",
            "'BUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'BUSDT','2026-10-01 00:02:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = [
            "'AUSDT','2026-10-01 00:00:00','buy',0.5",
            "'BUSDT','2026-10-01 00:01:00','buy',0.3",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.slippage = 0.0;
        let s = run(&store, &c).expect("run");
        assert!(s.rejects.is_empty(), "不该拒单：{:?}", s.rejects);
        let bt = s
            .trades
            .iter()
            .find(|t| t.symbol == "BUSDT")
            .expect("B 该成交");
        assert!(
            (bt.size - 300.0).abs() < 1e-6,
            "B 的定仓权益应是**决策时刻**（t1 末 10 万）⇒ 0.3×10万/100 = 300；实得 {}（旧口径=450）",
            bt.size
        );
    }

    /// 🔴 **W81 F2（close_frac 半边）**：`close_frac` 部分平仓按 `stepSize` **向下取整**
    /// （与实盘 `executor.quantize_qty` 同式 ROUND_DOWN）。
    ///
    /// 夹具：`--symbol-filters` 给 `BTCUSDT.step_size=0.25`；capital 10 万、价 100：
    /// weight 0.4 ⇒ 400 张；再发 `close_frac=0.3333333333`（= A2 的 `trim_frac`）⇒
    /// 400×0.3333333333 = 133.3333… → floor 0.25 ⇒ **133.25**（余 266.75）。
    /// **能变红**：去掉 `floor_size_to_step`（回到 round_n 6 位）⇒ 平仓量 133.333333 ⇒ 红。
    #[test]
    fn close_frac_reduce_is_floored_to_step_size_like_live() {
        let path = tmp_json(
            "flt_w81_closefrac",
            r#"{"symbols":{"BTCUSDT":{"step_size":0.25,"min_qty":0.25,
                 "tick_size":0.1,"min_notional":0.0}}}"#,
        );
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:03:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',0.4,NULL",
            "'BTCUSDT','2026-10-01 00:01:00','sell',NULL,0.3333333333",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight, close_frac", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.slippage = 0.0;
        c.symbol_filters = Some(path.clone());
        let s = run(&store, &c).expect("run");
        assert!(s.rejects.is_empty(), "不该拒单：{:?}", s.rejects);
        assert_eq!(s.trades.len(), 2, "开 + 部分平：{:?}", s.trades);
        assert_eq!(s.trades[0].size, 400.0, "开仓应为 400 张");
        assert_eq!(s.trades[1].action, "reduce", "close_frac<1 走部分平仓");
        assert!(
            (s.trades[1].size - 133.25).abs() < 1e-9,
            "减仓量应 = floor(400×0.3333333333 / 0.25)×0.25 = 133.25；实得 {}",
            s.trades[1].size
        );
        let _ = std::fs::remove_file(&path);
    }

    /// 🔴 **W81 F2（weight-rebalance 净减仓半边）**：`weight_rebalance` 的净减仓也按 `stepSize`
    /// 向下取整（不是只修 `close_frac`）。
    ///
    /// 夹具：step 0.25；weight 0.4 ⇒ 400 张；再发 weight 0.3001 ⇒ 目标 30010、现市值 40000 ⇒
    /// Δ = −9990 ⇒ 数量 99.9 → floor 0.25 ⇒ **99.75**。
    /// **能变红**：`open_by_weight` 的净减仓不加 `floor_size_to_step` ⇒ 99.9 ⇒ 红。
    #[test]
    fn weight_rebalance_reduce_is_floored_to_step_size_like_live() {
        let path = tmp_json(
            "flt_w81_wrebal",
            r#"{"symbols":{"BTCUSDT":{"step_size":0.25,"min_qty":0.25,
                 "tick_size":0.1,"min_notional":0.0}}}"#,
        );
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:03:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy',0.4",
            "'BTCUSDT','2026-10-01 00:01:00','buy',0.3001",
        ];
        let (b, d) = fixture_dec_cols(&bars, "ts_code, time, action, weight", &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.taker_rate = 0.0;
        c.maker_rate = 0.0;
        c.slippage = 0.0;
        c.weight_rebalance = true;
        c.symbol_filters = Some(path.clone());
        let s = run(&store, &c).expect("run");
        assert!(s.rejects.is_empty(), "不该拒单：{:?}", s.rejects);
        assert_eq!(s.trades.len(), 2, "开 + 净减仓：{:?}", s.trades);
        assert_eq!(s.trades[1].action, "reduce", "目标下移走减仓");
        assert!(
            (s.trades[1].size - 99.75).abs() < 1e-9,
            "净减仓量应 = floor(99.9 / 0.25)×0.25 = 99.75；实得 {}",
            s.trades[1].size
        );
        let _ = std::fs::remove_file(&path);
    }
}
