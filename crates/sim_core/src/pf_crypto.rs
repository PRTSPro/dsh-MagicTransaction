//! 加密永续**保证金账本**（2026-10-02 新增，加密支持 阶段 3b）。
//!
//! 与 A 股账本 [`crate::portfolio::Pf`] **并列且互斥**：两者不共享状态、不互相调用，
//! 由调用方按**显式 market 开关**择一启用。这样 A 股路径的行为不受本模块任何改动影响
//! （破坏性为零 = 结构保证，不靠自觉）。
//!
//! ## 与 `Pf` 的账本语义差异（不是"参数不同"，是模型不同）
//!
//! | 维度 | `Pf`（A 股） | `PfCrypto`（本模块） |
//! |:--|:--|:--|
//! | 仓位量 | `i64` 整手（100 股） | `f64` 小数（6 位） |
//! | 方向 | 只能做多 | **多空双向** |
//! | 批次 | T+1 批次账本 + FIFO | 单笔持仓（entry_price + size + direction） |
//! | 保证金 | 无（全额现金） | `size×price/leverage` 锁定，现金池分离 |
//! | 费用 | 佣金 max(万2.5,¥5)+印花税+过户费 | maker/taker，无印花税、无最低佣金 |
//! | 资金费 | 无 | 每 8h 结算（`crypto::funding_fee`） |
//! | 强平 | 无 | `crypto::check_liquidation` + 维持保证金档位 |
//!
//! ## 记账模型（与参考实现 `_account_state` 对齐）
//!
//! ```text
//!   cash           = 可用现金（自由部分，不含已锁保证金）
//!   开仓：cash -= margin + fee          margin = size×price/leverage
//!   平仓：cash += margin + pnl - fee
//!   资金费：cash -= payment             payment 正数 = 多头付
//!   权益 = cash + Σ(margin_i + unrealized_i)
//! ```
//!
//! 参考实现的 `wallet_balance = capital + locked_margin` 与本模块的
//! `cash + Σmargin` 是同一个量（它的 `capital` 就是这里的 `cash`）。
//!
//! ## 口径来源
//!
//! 全部纯规则（费率、资金费、强平、档位）取自 [`crate::crypto`]，本模块只负责
//! **状态转移与记账**，不重算任何公式 —— 这样"口径改一处、账本自动跟着改"。

use std::collections::BTreeMap;

use serde_json::{Value, json};

use crate::crypto::{self, MaintenanceTier};
use crate::fmt::{group_fixed, round_n};

/// 「严格正且有限」判据。
///
/// 刻意不写成 `!(x > 0.0)`：那样 NaN 会**静默通过**（`NaN > 0.0` 为 false，
/// 于是 `!(NaN > 0.0)` 为 true），带着 NaN 一路算进权益曲线。本模块一律 **fail-closed**：
/// NaN / ±∞ / 非正数全部判不合格，由调用方给出可读错误。
#[inline]
fn is_positive_finite(x: f64) -> bool {
    x.is_finite() && x > 0.0
}

/// 一笔加密持仓（单向；反手 = 先平后开，不出现双向同时持有）
#[derive(Debug, Clone, PartialEq)]
pub struct Pos {
    /// 持仓量（恒 > 0；方向由 `direction` 表达）
    pub size: f64,
    /// +1 多 / -1 空
    pub direction: i32,
    pub entry_price: f64,
    pub leverage: f64,
    /// 开仓时刻（ISO 串，仅用于"资金费只对开仓后发生的结算收取"的判定）
    pub entry_time: String,
    /// 已锁保证金（逐仓时即该仓的独立保证金）
    pub margin: f64,
}

/// 强平**结果**（P1-1，2026-10-23）：三种分支必须能被消费侧区分。
///
/// * `Partial` —— 减仓到自愈点（只能发生在跨档位仓位上，见 `crypto::partial_reduce_qty`）
/// * `Full` —— 破产仓整笔了结（权益 ≤ 0；官方口径：破产仓不扣清算费）
/// * `NotCurable` —— 数学上无法靠减仓自愈 ⇒ 整笔了结（**单独计数**，避免与破产仓混成一个数）
#[derive(Debug, Clone)]
pub enum LiqOutcome {
    Partial(Value),
    Full(Value),
    NotCurable(Value),
}

impl LiqOutcome {
    /// 底层流水（不论哪个分支都有一条成交）
    pub fn trade(&self) -> &Value {
        match self {
            LiqOutcome::Partial(v) | LiqOutcome::Full(v) | LiqOutcome::NotCurable(v) => v,
        }
    }
}

/// 加密保证金账本
#[derive(Debug, Clone)]
pub struct PfCrypto {
    /// 可用现金（自由部分）
    pub cash: f64,
    pub positions: BTreeMap<String, Pos>,
    pub trades: Vec<Value>,
    /// 累计手续费（开+平+强平）
    pub total_fees: f64,
    /// 累计已实现盈亏（不含资金费）
    pub realized_pnl: f64,
    /// 累计资金费支出（正数 = 净支出）
    pub funding_paid: f64,
    /// **逐标的**资金费累计：`code → (净支出, 结算笔数)`（DEF-20261022-20 交付）。
    ///
    /// 为什么要有它：`funding_paid` 只有一个总数，"这笔钱是谁贡献的"必须能自证 ——
    /// 2026-10-22 的 OOS 基线里 **1 个标的（LABUSDT）占了 94%** 的资金费收入
    /// （−112,305 / −119,799），只给总数会让复核者以为"是不是符号/单位写反了"，
    /// 反复做独立复算（那次差 7.5 倍的根因就是没能看见"是单一标的"）。
    /// 空表 = 没有资金费发生（与旧行为逐位一致：本字段只累加、不参与任何判定）。
    pub funding_by_symbol: BTreeMap<String, (f64, u32)>,
    pub taker_rate: f64,
    pub maker_rate: f64,
    pub slippage: f64,
    /// 默认杠杆（策略可逐笔覆盖）
    pub leverage: f64,
    /// 强平手续费率（**全局缺省/兜底** —— 逐符号值见 `liq_fee_by_symbol`，那张表优先）
    pub liquidation_fee_rate: f64,
    /// **逐符号**强平手续费率（占名义额）。
    ///
    /// 语义（2026-10-15 D-LIQFEE）：命中的符号用它的实测值；未命中回落
    /// `liquidation_fee_rate`。空表 ⇒ 行为与本字段引入前**逐位一致**。
    pub liq_fee_by_symbol: BTreeMap<String, f64>,
    /// **平仓成交方式**（费率/滑点口径；见 [`crypto::ExitFill`]）。
    ///
    /// 缺省 [`crypto::ExitFill::Maker`] = 参考实现语义（maker 费率 + 仍吃滑点）。
    /// 实盘要诚实得多：**止损/反手/强平都是吃单**，只有挂单成交才是真 maker，
    /// 而挂单成交时**不该再吃滑点**。
    pub exit_fill: crypto::ExitFill,
    /// 强平是否**没收全部残余保证金**（实盘逐仓语义；缺省 `false` = 参考实现语义）。
    ///
    /// 实盘：仓位进入强平后剩余保证金先抵清算费/保险基金，**小仓位可能直接被判
    /// Bankrupt Position、残余一分不退**（Binance FAQ 明言"有效维持保证金可能低于
    /// 清算费费率"）。本账本缺省把 `margin + pnl − 费` 还给现金 ⇒ 对强平的损失**低估**。
    pub liq_forfeit_margin: bool,
    /// 账本轨档位表（`Some` 时用交易所档位，`None` 用 [`crypto::maintenance_rate`] 简化表）
    pub tiers: Option<Vec<MaintenanceTier>>,
    /// **逐符号**档位表（2026-10-15 缺陷单 D-MMR）。
    ///
    /// 交易所的维持保证金档位是**逐标的**的（BTCUSDT 首档 0.4%、DOGE 1.0%、
    /// 1000PEPE 只在末档 2%）—— 用一张全局表（本模块旧 `tiers` 或简化表）
    /// 给所有标的算，就是"一个标的的档位套到另一个标的头上"。
    /// 语义与失败模式（**改口径，收紧**）：
    /// - 命中该符号 → 用它的表跑 [`crypto::maintenance_margin_progressive`]（累进式）；
    /// - 未命中 → 回落到 `tiers` / 简化表（**行为与本字段引入前逐位一致**）；
    /// - 命中但名义额超该表末档 → `Err`（**fail closed**：超档不许拿旧档率硬算，
    ///   那会把强平距离算远 = 危险方向；与 `maintenance_margin_tiered` 同规矩）。
    pub tiers_by_symbol: BTreeMap<String, Vec<MaintenanceTier>>,
    /// 强平事件流水（每次平仓一条）
    pub liquidations: Vec<Value>,
}

impl Default for PfCrypto {
    fn default() -> Self {
        Self::new(1_000_000.0)
    }
}

impl PfCrypto {
    pub fn new(capital: f64) -> Self {
        PfCrypto {
            cash: capital,
            positions: BTreeMap::new(),
            trades: Vec::new(),
            total_fees: 0.0,
            realized_pnl: 0.0,
            funding_paid: 0.0,
            funding_by_symbol: BTreeMap::new(),
            taker_rate: crypto::TAKER_RATE,
            maker_rate: crypto::MAKER_RATE,
            slippage: crypto::SLIPPAGE,
            leverage: 1.0,
            liquidation_fee_rate: crypto::LIQUIDATION_FEE_RATE,
            liq_fee_by_symbol: BTreeMap::new(),
            exit_fill: crypto::ExitFill::Maker,
            liq_forfeit_margin: false,
            tiers: None,
            tiers_by_symbol: BTreeMap::new(),
            liquidations: Vec::new(),
        }
    }

    /// 该**符号**的维持保证金率（逐符号档位 → 全局档位 → 简化表，逐级回落）。
    ///
    /// 2026-10-15 D-MMR：原先只有"全局档位表 / 简化表"两级，且**不接收 symbol** ⇒
    /// 大仓位（>500k 名义）落在简化表的 1%~5% 档上，与交易所逐符号的真实档位
    /// （同规模约 0.5%~1.0%）差 2~7 倍。本函数把 symbol 纳入查询键。
    fn maint_rate(&self, code: &str, notional: f64) -> Result<f64, String> {
        if let Some(t) = self.tiers_by_symbol.get(code) {
            // 逐符号轨：累进式（交易所当前口径）；超末档 fail closed
            let mm = crypto::maintenance_margin_progressive(notional, t).map_err(|e| {
                format!("[{code}] {e} —— 逐符号档位表未覆盖该规模，拒绝用旧档率硬算（D-MMR）")
            })?;
            return Ok(if notional > 0.0 { mm / notional } else { 0.0 });
        }
        match &self.tiers {
            Some(t) => {
                // 账本轨：maint = notional×rate − cumulative，反推等效费率以复用同一判据
                let mm = crypto::maintenance_margin_tiered(notional, t)?;
                Ok(if notional > 0.0 { mm / notional } else { 0.0 })
            }
            None => Ok(crypto::maintenance_rate(notional)),
        }
    }

    /// 本次回测有多少个符号**用到了逐符号档位表**（产物回显用：消费侧要能分辨
    /// "跑的是官方逐符号档位"还是"简化表"）。
    pub fn n_symbols_with_tiers(&self) -> usize {
        self.tiers_by_symbol.len()
    }

    /// 维持保证金**金额**（不是比率）：`rate(notional) × notional`。
    ///
    /// 部分强平（P1-1）要按"金额"求根（[`crypto::partial_reduce_qty`]），
    /// 而 [`Self::maint_rate`] 给的是比率 —— 两者不可混用（比率乘错一次就多/少扣 2~7 倍）。
    pub fn maint_amount(&self, code: &str, notional: f64) -> Result<f64, String> {
        if !(notional.is_finite() && notional >= 0.0) {
            return Err(format!("[{code}] 名义额非法：{notional}"));
        }
        Ok(self.maint_rate(code, notional)? * notional)
    }

    /// 该符号本轮的**强平清算费率**（P0-1）。
    ///
    /// 回落链（口径写死在这里，别在调用点各写一份）：逐符号实测值 → 全局缺省
    /// （`liquidation_fee_rate`，缺省 0 = 参考实现）。未覆盖符号的兜底由**引擎**在注入时
    /// 决定（`--liq-fee-fallback`）—— 账本只认"最终写进来的数"，不猜。
    pub fn liq_fee_rate_for(&self, code: &str) -> f64 {
        self.liq_fee_by_symbol
            .get(code)
            .copied()
            .unwrap_or(self.liquidation_fee_rate)
    }

    /// 该仓位在**当前判定价**下的**理论爆仓价**（P0 加固，2026-10-23；**B7 起用逐仓实际保证金**）。
    ///
    /// 用途：`--liq-trigger liqprice`（缺省）的成交价 = 这个价；也是
    /// [`Self::check_liquidation`] 的**反解**，两者由同一份公式保证自洽。
    ///
    /// 🔴 **B7（2026-11-10）**：反解用的左边从"按杠杆重算的初始保证金"换成**账本里的
    /// `p.margin`** —— 于是资金费把保证金吃掉后，爆仓价**会向开仓价靠近**（实盘逐仓语义）。
    /// 没付过资金费的仓位 `p.margin == size×entry/leverage` ⇒ 与旧值**逐位相同**（零回归）。
    ///
    /// 返回 `(爆仓价, 该价下的维持保证金率)`；以下返回 `None`：
    /// 无持仓 / 1x 多单豁免（破产价 0，给出来是噪声）/ `mmr ≥ 1`（判据无解）。
    pub fn liquidation_price(
        &self,
        code: &str,
        adverse_price: f64,
    ) -> Result<Option<(f64, f64)>, String> {
        let Some(p) = self.positions.get(code) else {
            return Ok(None);
        };
        if !is_positive_finite(p.size) || !is_positive_finite(adverse_price) {
            return Ok(None);
        }
        // 1x 多单豁免（保证金覆盖全部名义额 ⇒ 破产价 0，不报噪声数）
        if p.direction > 0 && p.margin >= p.size * p.entry_price {
            return Ok(None);
        }
        let mmr = self.maint_rate(code, p.size * adverse_price)?;
        let px = crypto::liquidation_price_from_margin(
            p.size,
            p.entry_price,
            p.direction,
            p.margin,
            mmr,
        );
        Ok(if px.is_finite() && px > 0.0 {
            Some((px, mmr))
        } else {
            None
        })
    }

    /// 强平判定（用 `adverse_price` = 多单 low / 空单 high，见 [`crypto::liquidation_mark`]）
    ///
    /// 🔴 **B7（2026-11-10）**：左边换成**账本里的 `p.margin`**（见
    /// [`crypto::check_liquidation_with_margin`] 的说明）⇒ 资金费能推近强平价。
    /// 没付过资金费的仓位与旧判据**逐位相同**（`p.margin == size×entry/leverage`）。
    pub fn check_liquidation(&self, code: &str, adverse_price: f64) -> Result<bool, String> {
        let Some(p) = self.positions.get(code) else {
            return Ok(false);
        };
        if !is_positive_finite(p.size) {
            return Ok(false);
        }
        // 实际档位率（逐符号 progressive / 账本轨 tiered / 简化表，见 `maint_rate`）
        let notional = p.size * adverse_price;
        let mmr = self.maint_rate(code, notional)?;
        Ok(crypto::check_liquidation_with_margin(
            p.size,
            p.entry_price,
            p.direction,
            p.margin,
            adverse_price,
            mmr,
        ))
    }

    /// 权益 = 现金 + Σ(保证金 + 未实现盈亏)。
    ///
    /// `marks`：code → 估值价。**缺失的标的按开仓价估值**（未实现盈亏 0）——
    /// 与 A 股 `Pf::equity` 的 "marks.get(code, 0)" 不同：那里 0 是"停牌无价"的占位，
    /// 这里用开仓价更保守（既不虚增也不虚减），且不会让权益突然塌成现金。
    pub fn equity(&self, marks: &BTreeMap<String, f64>) -> f64 {
        let mut v = self.cash;
        for (code, p) in &self.positions {
            let mark = marks.get(code).copied().unwrap_or(p.entry_price);
            let unrealized = p.direction as f64 * p.size * (mark - p.entry_price);
            v += p.margin + unrealized;
        }
        v
    }

    /// 未实现盈亏合计（面板/报告用）
    pub fn unrealized(&self, marks: &BTreeMap<String, f64>) -> f64 {
        self.positions
            .iter()
            .map(|(code, p)| {
                let mark = marks.get(code).copied().unwrap_or(p.entry_price);
                p.direction as f64 * p.size * (mark - p.entry_price)
            })
            .sum()
    }

    /// 开仓（或同向加仓 = 加权合并 entry_price）。
    ///
    /// 反手（持多开空）**不允许**：必须显式先 `close` 再 `open` —— 否则一笔调用里
    /// 混了两种方向的会计，费用与保证金都会被算错（宁可报错也不要静默做错）。
    ///
    /// 本函数 = **吃单**口径（吃滑点 + taker 费率），与引入契约 v10 前逐位一致；
    /// 需要挂单（maker）口径时用 [`PfCrypto::open_at`]。
    pub fn open(
        &mut self,
        code: &str,
        direction: i32,
        price: f64,
        size: f64,
        time: &str,
        leverage: Option<f64>,
    ) -> Result<Value, String> {
        self.open_at(
            code,
            direction,
            price,
            size,
            time,
            leverage,
            crate::order::FillClass::Taker,
        )
    }

    /// 按**成交类别**开仓（契约 v10，2026-11-25 —— 限价单/条件单成交价建模的账本侧）。
    ///
    /// | 类别 | 成交价 | 费率 |
    /// |:--|:--|:--|
    /// | [`FillClass::Taker`] | 吃滑点（`price×(1+direction×slippage)`，与旧行为逐位相同） | taker |
    /// | [`FillClass::Maker`] | **就是 `price` 本身**（挂单成交拿到的是自己的价） | maker |
    ///
    /// 🔴 为什么 maker 不吃滑点：滑点建模的是"市价吃单时对手价与报价的差"；
    /// 挂单是被动成交，成交价由**自己的限价**决定（跳空穿过时也一样）。
    #[allow(clippy::too_many_arguments)] // 账本原语：symbol/direction/price/size/time/leverage/class 各是一维语义，拆结构体反而更难读（同 crypto.rs:984 的先例）
    pub fn open_at(
        &mut self,
        code: &str,
        direction: i32,
        price: f64,
        size: f64,
        time: &str,
        leverage: Option<f64>,
        class: crate::order::FillClass,
    ) -> Result<Value, String> {
        if direction != 1 && direction != -1 {
            return Err(format!(
                "ValueError: direction 只能是 +1/-1，实际 {direction}"
            ));
        }
        let size = crypto::round_size(size);
        if !is_positive_finite(size) {
            return Err(format!("ValueError: 数量须为正（取整到 6 位后为 {size}）"));
        }
        // 🔴 **价必须校验**（2026-10-02 全项目审查 CE-12 补）：原先只校验 `direction`/`size`/`lev`，
        // `price` 直接进 `apply_slippage` → 若为 0 或负，`margin = size×price/lev` 会算出
        // **0 或负保证金**，仓位白拿、权益虚高，且不会有任何报错。
        //
        // 可达性说明：当前库内 K 线 ≤0 价 **0 行**（`build-biz` 有"不可能值"过滤，
        // 加密侧落地也做了同款过滤），所以这条**当前不可达** —— 但 `PfCrypto` 是**口径层**，
        // 会被将来的调用方（新数据源 / 手工快照 / 研究脚本）直接使用，
        // 把"账本不接受非法价"钉在账本里，比依赖每个调用方自觉更可靠。
        if !is_positive_finite(price) {
            return Err(format!(
                "ValueError: 价格须为正的有限数，实际 {price}（否则保证金会算成 0 或负）"
            ));
        }
        let lev = leverage.unwrap_or(self.leverage);
        if !is_positive_finite(lev) {
            return Err(format!("ValueError: 杠杆须为正，实际 {lev}"));
        }
        let eff = if class.is_taker() {
            crypto::apply_slippage(price, direction, self.slippage)
        } else {
            price
        };
        let notional = size * eff;
        let margin = crypto::margin(size, eff, lev);
        // 费率类跟着成交类别走：taker ⇒ taker 费率；maker ⇒ maker 费率（契约 v10）
        let fee = crypto::commission(
            size,
            eff,
            class.is_taker(),
            self.taker_rate,
            self.maker_rate,
        );
        let need = margin + fee;
        if need > self.cash + 1e-9 {
            return Err(format!(
                "ValueError: 保证金不足：需 {}（保证金 {} + 手续费 {}），可用现金 {}",
                group_fixed(need, 2),
                group_fixed(margin, 2),
                group_fixed(fee, 2),
                group_fixed(self.cash, 2)
            ));
        }
        let action = match self.positions.get_mut(code) {
            Some(p) if p.direction == direction => {
                // 同向加仓：按名义额加权合并 entry_price（保证金与费用另外累加）
                let total = p.size + size;
                p.entry_price = (p.entry_price * p.size + eff * size) / total;
                p.size = total;
                p.margin += margin;
                // 加仓可取更高杠杆 → 杠杆由 margin 反推（保持 margin = size×price/lev 自洽）
                p.leverage = if p.margin > 0.0 {
                    p.size * p.entry_price / p.margin
                } else {
                    lev
                };
                "increase"
            }
            Some(_) => {
                return Err(format!(
                    "ValueError: {code} 已有反向持仓 —— 加密账本不做自动反手，请先显式平仓"
                ));
            }
            None => {
                self.positions.insert(
                    code.to_string(),
                    Pos {
                        size,
                        direction,
                        entry_price: eff,
                        leverage: lev,
                        entry_time: time.to_string(),
                        margin,
                    },
                );
                "open"
            }
        };
        self.cash -= need;
        self.total_fees += fee;
        let tr = json!({
            "time": time, "symbol": code, "action": action,
            "side": if direction > 0 { "buy" } else { "sell" },
            "size": round_n(size, 6),
            "price": round_n(eff, 6),
            "notional": round_n(notional, 2),
            "margin": round_n(margin, 2),
            "leverage": round_n(lev, 4),
            "fee": round_n(fee, 4),
            "direction": direction,
        });
        self.trades.push(tr.clone());
        Ok(tr)
    }

    /// 平仓（`size=None` 或 ≥ 持仓量 = 全平）。
    ///
    /// 平仓按 **maker** 费率（挂单成交的简化假设）；严格模式的数据侧若要一律 taker，
    /// 调用方把 `maker_rate = taker_rate` 传进来即可，不在本函数里再分叉。
    ///
    /// 本函数用账本的全局 [`PfCrypto::exit_fill`]（既有行为，逐位不变）；
    /// 需要**逐笔**指定成交类别（限价/条件单）时用 [`PfCrypto::close_with`]。
    pub fn close(
        &mut self,
        code: &str,
        price: f64,
        size: Option<f64>,
        time: &str,
    ) -> Result<Value, String> {
        let fill = self.exit_fill;
        self.close_with(code, price, size, time, fill)
    }

    /// 按**指定成交类别**平仓（契约 v10，2026-11-25）。
    ///
    /// `fill` 的语义与 [`crypto::ExitFill`] 完全一致，只是从"全局缺省"变成"逐笔显式"：
    /// * 决策是**市价单** ⇒ 调用方传 `self.exit_fill`（= 旧行为）；
    /// * 决策是**限价/条件单**且本笔按 maker 成交 ⇒ 传 [`crypto::ExitFill::MakerNoSlip`]
    ///   （挂单成交不吃滑点 + maker 费率）；
    /// * 本笔是触发后的**市价吃单** ⇒ 传 [`crypto::ExitFill::Taker`]。
    pub fn close_with(
        &mut self,
        code: &str,
        price: f64,
        size: Option<f64>,
        time: &str,
        fill: crypto::ExitFill,
    ) -> Result<Value, String> {
        let Some(p) = self.positions.get(code).cloned() else {
            return Err(format!("ValueError: {code} 无持仓，无法平仓"));
        };
        // 🔴 **平仓价同样要守门**（2026-10-02 交付评估 F-03）：CE-12 只给 `open()` 加了
        // 价格校验，`close()` / `liquidate()` 没有 —— 而 `close()` 的
        // `pnl = dir×qty×(eff−entry)` 在 `eff=0` 时会让多头亏掉**整个名义额**（不是保证金），
        // `liquidate(0)` 更会让任何 lev>1 的仓位在价 0 处强平并穿零（接 F-02）。
        // 当前库内 ≤0 价 **0 行**（不可达），但账本是**口径层**：新数据源/手工快照/研究脚本
        // 都会直接调它，把守门钉在账本里比依赖"数据恰好干净"可靠。
        if !is_positive_finite(price) {
            return Err(format!(
                "ValueError: 平仓价须为正的有限数，实际 {price}（否则盈亏会算成整段名义额）"
            ));
        }
        let want = size.map(crypto::round_size).unwrap_or(p.size);
        if !is_positive_finite(want) {
            return Err(format!("ValueError: 平仓量须为正，实际 {want}"));
        }
        let qty = want.min(p.size);
        let ratio = qty / p.size;
        // 平仓价与费率按 **`exit_fill`** 口径（2026-10-04 实盘保真轮）：
        //   · `Maker`（缺省，= 参考实现）：照吃滑点 + maker 费率
        //   · `MakerNoSlip`：挂单成交拿到的是自己的价 ⇒ **不吃滑点**，仍 maker 费率
        //   · `Taker`：市价平仓 ⇒ 吃滑点 + **taker 费率**（`commission_strict` 的语义）
        let eff = if fill.charges_slippage() {
            crypto::apply_slippage(price, -p.direction, self.slippage)
        } else {
            price
        };
        let gross = qty * eff;
        let fee = if fill.is_taker() {
            crypto::commission_strict(qty, eff, self.taker_rate)
        } else {
            crypto::commission(qty, eff, false, self.taker_rate, self.maker_rate)
        };
        // 实现盈亏（保证金口径）：(出场 − 入场) × 方向 × 量
        let pnl = p.direction as f64 * qty * (eff - p.entry_price);
        let released = p.margin * ratio;
        self.cash += released + pnl - fee;
        self.total_fees += fee;
        self.realized_pnl += pnl;

        let full = ratio >= 1.0 - 1e-12;
        if full {
            self.positions.remove(code);
        } else if let Some(q) = self.positions.get_mut(code) {
            q.size -= qty;
            q.margin -= released;
        }
        let tr = json!({
            "time": time, "symbol": code, "action": if full { "close" } else { "reduce" },
            "side": if p.direction > 0 { "sell" } else { "buy" },
            "size": round_n(qty, 6),
            "price": round_n(eff, 6),
            "gross": round_n(gross, 2),
            "fee": round_n(fee, 4),
            "pnl": round_n(pnl, 4),
            "released_margin": round_n(released, 2),
            "direction": p.direction,
        });
        self.trades.push(tr.clone());
        Ok(tr)
    }

    /// 结算资金费：`cash -= Σ payment`（正数 = 多头付）。
    ///
    /// `settlements` 由调用方用 [`crypto::funding_settlements`] 算好（它需要 bar 跨度
    /// 与槽位去重集，那属于引擎的时序知识，不该塞进账本）。
    /// 返回本次净支出（正 = 账户现金减少）。
    ///
    /// ## 符号与单位约定（**DEF-20261022-20 把它钉在这里，别再靠猜**）
    ///
    /// | 量 | 单位 | 语义 |
    /// |:--|:--|:--|
    /// | `p.size` | **币数量**（不是名义额） | 1.0 = 1 个 BTC |
    /// | `mark_price` | 计价币/USDT | 交易所**标记价**（资金费按 `size × mark` 计名义额） |
    /// | `rate` | **每结算间隔**的小数（0.0001 = 0.01%） | 有正负：>0 = 多头付空头 |
    /// | `payment` | USDT，正 = **现金流出** | `size × mark × rate × direction × settlements` |
    /// | `self.funding_paid` | 累计 USDT，**正 = 净支出**（负数 = 净收） | `Σ payment` |
    ///
    /// 🔴 **`rate` 是"每次结算"的费率，不是"每 8h"的费率**：多数合约 8h 一结，但
    /// 交易所会在费率触顶/贴底时把间隔切到 4h 甚至 **1h**（实测 LABUSDT 2026-06 整整
    /// 一个月是 1h 一结、费率 −0.1%~−2%/次）。真实费率路径（引擎 `apply_funding` 第一分支）
    /// 按表里 `funding_time` **逐笔**结 ⇒ 1h 的 24 笔就结 24 次；只有**固定费率**
    /// 兜底路径才用 8h 假设（`settlements` 参数就是给那条路径折算次数的）。
    ///
    /// 语义边界（与交易所一致）：开仓**那一刻**的结算不算（仓位还没建），平仓**那一刻**
    /// 的结算要算（该仓位确实持过了结算瞬间）—— 这个次序由引擎保证（资金费在撮合之前跑）。
    pub fn apply_funding(
        &mut self,
        code: &str,
        mark_price: f64,
        rate: f64,
        settlements: u32,
    ) -> f64 {
        if settlements == 0 {
            return 0.0;
        }
        let Some(p) = self.positions.get_mut(code) else {
            return 0.0;
        };
        let payment = crypto::funding_fee(p.size, mark_price, rate, p.direction, settlements);
        // 🔴 **B7（2026-11-10）改成逐仓语义：从该仓保证金扣，不再动 `cash`**。
        //
        // 为什么改（PLAN §4 B7 / 拍板 P-4 选项 A「宣告 isolated-only」）：
        // 币安逐仓的判据是「该仓的`钱包余额 + 未实现盈亏` ≥ 维持保证金」，资金费是从
        // **该仓保证金**里扣的 ⇒ 资金费必须能**推近强平价**。旧实现只扣 `cash`
        // （`check_liquidation` 又按 `size×entry/leverage` 重算保证金）⇒ 资金费永远推不近强平，
        // 与实盘不符（PLAN §3.1 D4）。
        //
        // 🔴 **为什么这次不会重演 2026-10-02 的"权益被扣两次"**：那次是**同扣两处**
        // （`cash -= payment` **且** `p.margin -= payment`）。现在 `cash` **一个字节都不动**，
        // 只动 `p.margin` —— 而 `equity() = cash + Σ(p.margin + 未实现盈亏)`，
        // 所以权益恰好掉 **1×payment**（与改前**逐位相同**）。
        // 判据：`funding_hits_equity_exactly_once`（值不变）+
        //       `funding_moves_isolated_margin_and_pushes_liq_price`（保证金↓、强平价↑）。
        p.margin -= payment;
        self.funding_paid += payment;
        // 逐标的分解（DEF-20261022-20）：只累加，不参与任何判定 ⇒ 对既有读数零影响
        let e = self
            .funding_by_symbol
            .entry(code.to_string())
            .or_insert((0.0, 0));
        e.0 += payment;
        e.1 += settlements;
        payment
    }

    /// 强制平仓：以 `adverse_price`（不利极值）成交。
    ///
    /// **2026-10-04 实盘保真轮**（三项都朝实盘收紧，但**只在**显式打开时报废参考实现语义）：
    /// 1. **强平一律吃单**：交易所接管仓位是市价了结 ⇒ 用 [`crypto::ExitFill::Taker`]
    ///    覆盖本次 `close()`，不受 `self.exit_fill` 影响（强平不是"我们的挂单"）。
    ///    这让强平手续费从 maker 2bp 升到 taker 5bp（200x 实测：fee 19,956→49,891）。
    /// 2. **清算费** = `notional × liquidation_fee_rate`（缺省 0 = 参考实现；实盘有）。
    /// 3. **可没收残余保证金**（`liq_forfeit_margin`）：实盘小仓位进强平即 Bankrupt
    ///    Position、残余不退；缺省 `false` 保留参考实现语义（把 `margin+pnl−费` 还现金）。
    ///
    /// 返回 `None` 表示该标的无持仓（调用方不该走到这里）；否则返回平仓流水。
    pub fn liquidate(
        &mut self,
        code: &str,
        adverse_price: f64,
        time: &str,
    ) -> Option<Result<Value, String>> {
        let p = self.positions.get(code)?.clone();
        // 🔴 **逐符号费率优先**（2026-10-15 缺陷单 D-LIQFEE 的真闭环）：交易所强平费
        //    是**逐标的**的（12 币实测 1.25%~1.50%），只给一个全局数会让"有实测值的符号"
        //    也用不上它 —— 修前实测：档位文件带了 `liq_fee_rate`，但全局缺省 0 时
        //    `pf.liquidation_fee_rate = 0` ⇒ 强平费照旧一分不收（**有数据却不用**）。
        //    回落链：该符号实测值 → 全局 `liquidation_fee_rate`（人工指定的兜底/默认）。
        let rate = self.liq_fee_rate_for(code);
        let fee = p.size * adverse_price * rate;
        // 强平走 taker（临时覆盖，随后还原 —— 绝不让"强平"污染策略自己的平仓口径）
        let saved_exit_fill = self.exit_fill;
        self.exit_fill = crypto::ExitFill::Taker;
        let closed = self.close(code, adverse_price, None, time);
        self.exit_fill = saved_exit_fill;
        match closed {
            Ok(tr) => {
                if fee > 0.0 {
                    self.cash -= fee;
                    self.total_fees += fee;
                }
                // 没收残余保证金：`close()` 已把 `released_margin` 还进现金 ⇒ 再扣掉它。
                // （保证金在开仓时就从现金里扣走了；实盘强平后这笔不退。）
                let forfeited = if self.liq_forfeit_margin {
                    tr.get("released_margin")
                        .and_then(|v| v.as_f64())
                        .unwrap_or(0.0)
                } else {
                    0.0
                };
                if forfeited > 0.0 {
                    self.cash -= forfeited;
                    self.total_fees += forfeited;
                }
                // 🔴 **流水价记实际成交价**（2026-10-02 交付评估 F-05）：`close()` 会按
                // `apply_slippage` 再调一次价（默认 0.05%），原先这里记的是**裸极值**
                // ⇒ 流水价 ≠ 成交价 ≠ 现金影响，用 `liquidations` 复盘会算错。
                // 判定价另存 `mark_price` 保留可追溯性（"判定价=成交价"的承诺只在 slippage=0 时成立）。
                let filled = tr
                    .get("price")
                    .and_then(|v| v.as_f64())
                    .unwrap_or(adverse_price);
                // ⚠️ 补记字段必须落在**账本里那一条**上：`close()` push 进去的是 clone，
                // 改它的返回值不会回到 `self.trades`（首版就踩了这个 —— 单测当场判红：
                // `trades.last()["liquidation"]` 读不到 true）。
                let stamped = {
                    let last = self.trades.last_mut().and_then(|v| v.as_object_mut())?;
                    last.insert("liquidation".into(), json!(true));
                    if fee > 0.0 {
                        last.insert("liquidation_fee".into(), json!(round_n(fee, 4)));
                    }
                    Value::Object(last.clone())
                };
                self.liquidations.push(json!({
                    "time": time, "symbol": code, "action": "liquidation",
                    "direction": p.direction, "size": round_n(p.size, 6),
                    "price": round_n(filled, 6),
                    "mark_price": round_n(adverse_price, 6),
                    "entry_price": round_n(p.entry_price, 6),
                    "leverage": round_n(p.leverage, 4),
                    "liquidation_fee": round_n(fee, 4),
                }));
                Some(Ok(stamped))
            }
            Err(e) => Some(Err(e)),
        }
    }

    /// **部分强平**（P1-1，2026-10-23，`--liq-partial`）：把仓位减到"保证金回到安全区"，
    /// 而不是一次性全平。
    ///
    /// 口径（与 [`crypto::partial_reduce_qty`] 同一份推导）：减仓量 `q` = 使
    /// `(size−q)·u = (1+buffer)·maintenance((size−q)·P)` 的解，其中
    /// `u = entry/lev + direction×(P−entry)` = **强平判据左边的单位权益**。
    ///
    /// 三种结果（[`LiqOutcome`]）：
    /// * `Partial` —— 减到自愈点（**只可能是跨档位的仓位**，见 `partial_reduce_qty` 的说明）；
    /// * `Full` —— 破产仓（权益 ≤ 0）：整笔了结，且**不收清算费**（官方 FAQ「unless the
    ///   position is a bankrupt position」）；
    /// * `NotCurable` —— 数学上无法靠减仓自愈（单位亏损 > 单位维持保证金释放）⇒ 整笔了结。
    ///   单独一个变体是为了让**产物能看出本轮落在哪个 regime**，而不是把两者混成一个数。
    ///
    /// 减仓走 **taker**（强平不是我们的挂单，与 [`Self::liquidate`] 同规矩）；清算费只对
    /// **已减掉**的名义额收：`q × 判定价 × rate`（官方 FAQ：Fee = Notional × Rate）。
    ///
    /// 返回 `None` = 该标的无持仓 **或** 判定"不在强平区/无需减仓"（调用方应据此不动手，
    /// 而不是当作强平成功）。
    ///
    /// 🔴 **这不是交易所逐位复刻**：官方未公开"减到多少"的公式，`buffer` 是本仓显式建模假设
    /// （缺省 0.05）。产物里 `liquidation_partial.rule` 会把这条假设写出来。
    pub fn liquidate_with_partial(
        &mut self,
        code: &str,
        adverse_price: f64,
        time: &str,
        buffer: f64,
    ) -> Option<Result<LiqOutcome, String>> {
        let p = self.positions.get(code)?.clone();
        let rate = self.liq_fee_rate_for(code);
        // 先在**只借用 &self** 的块里求根（出了块才能做可变操作）
        let outcome = {
            let mm = |n: f64| self.maint_amount(code, n);
            // 🔴 **B7（2026-11-10）**：求根用的"单位权益"必须与**新判据**同源 ——
            // 判据左边是 `p.margin`，所以这里把杠杆换成**由实际保证金反推的等效杠杆**
            // `size×entry/margin`。没付过资金费时它 == `p.leverage` ⇒ 与旧行为逐位相同。
            let lev_eff = if p.margin > 0.0 {
                p.size * p.entry_price / p.margin
            } else {
                p.leverage
            };
            match crypto::partial_reduce_qty(
                p.size,
                p.entry_price,
                p.direction,
                lev_eff,
                adverse_price,
                buffer,
                mm,
            ) {
                Ok(v) => v,
                Err(e) => return Some(Err(e)),
            }
        };
        let q = match outcome {
            crypto::PartialReduce::Noop => return None,
            crypto::PartialReduce::Bankrupt => {
                return Some(match self.liquidate(code, adverse_price, time)? {
                    Ok(v) => Ok(LiqOutcome::Full(v)),
                    Err(e) => Err(e),
                });
            }
            crypto::PartialReduce::NoCure => {
                return Some(match self.liquidate(code, adverse_price, time)? {
                    Ok(v) => Ok(LiqOutcome::NotCurable(v)),
                    Err(e) => Err(e),
                });
            }
            crypto::PartialReduce::Cure(q) => q,
        };
        let saved_exit_fill = self.exit_fill;
        self.exit_fill = crypto::ExitFill::Taker;
        let closed = self.close(code, adverse_price, Some(q), time);
        self.exit_fill = saved_exit_fill;
        match closed {
            Ok(tr) => {
                let fee = q * adverse_price * rate;
                if fee > 0.0 {
                    self.cash -= fee;
                    self.total_fees += fee;
                }
                let filled = tr
                    .get("price")
                    .and_then(|v| v.as_f64())
                    .unwrap_or(adverse_price);
                let remaining = self.positions.get(code).map(|x| x.size).unwrap_or(0.0);
                let stamped = {
                    let last = self.trades.last_mut().and_then(|v| v.as_object_mut())?;
                    last.insert("liquidation".into(), json!(true));
                    last.insert("partial".into(), json!(true));
                    if fee > 0.0 {
                        last.insert("liquidation_fee".into(), json!(round_n(fee, 4)));
                    }
                    last.insert("remaining_size".into(), json!(round_n(remaining, 6)));
                    Value::Object(last.clone())
                };
                self.liquidations.push(json!({
                    "time": time, "symbol": code, "action": "partial_liquidation",
                    "direction": p.direction, "reduce_size": round_n(q, 6),
                    "remaining_size": round_n(remaining, 6),
                    "price": round_n(filled, 6),
                    "mark_price": round_n(adverse_price, 6),
                    "entry_price": round_n(p.entry_price, 6),
                    "leverage": round_n(p.leverage, 4),
                    "buffer": round_n(buffer, 6),
                    "liquidation_fee": round_n(fee, 4),
                }));
                Some(Ok(LiqOutcome::Partial(stamped)))
            }
            Err(e) => Some(Err(e)),
        }
    }

    /// 仓位快照（对齐 `Pf::snapshot` 的角色：状态三件套输出用）
    pub fn snapshot(&self) -> Value {
        let mut positions = serde_json::Map::new();
        for (code, p) in &self.positions {
            positions.insert(
                code.clone(),
                json!({
                    "size": round_n(p.size, 6),
                    "direction": p.direction,
                    "entry_price": round_n(p.entry_price, 6),
                    "leverage": round_n(p.leverage, 4),
                    "margin": round_n(p.margin, 2),
                    "entry_time": p.entry_time,
                }),
            );
        }
        json!({
            "cash": round_n(self.cash, 2),
            "total_fees": round_n(self.total_fees, 4),
            "realized_pnl": round_n(self.realized_pnl, 4),
            "funding_paid": round_n(self.funding_paid, 4),
            "positions": Value::Object(positions),
            "trades": self.trades,
            "liquidations": self.liquidations,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    fn marks(pairs: &[(&str, f64)]) -> BTreeMap<String, f64> {
        pairs.iter().map(|(k, v)| ((*k).to_string(), *v)).collect()
    }

    #[test]
    fn open_locks_margin_and_charges_taker() {
        let mut pf = PfCrypto::new(100_000.0);
        // 1×60000 @ 10x：保证金 6000、taker 费 30（滑点默认 0.0005 → 成交价 60030）
        pf.slippage = 0.0; // 先关掉滑点，把费用口径单独钉死
        pf.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(10.0))
            .unwrap();
        assert!((pf.positions["BTCUSDT"].margin - 6_000.0).abs() < 1e-9);
        // 2026-10-24 回滚：taker 0.0005（live VIP0）⇒ 60000×0.0005 = 30
        assert!((pf.total_fees - 30.0).abs() < 1e-9, "taker 0.0005×60000=30");
        assert!((pf.cash - (100_000.0 - 6_000.0 - 30.0)).abs() < 1e-9);
        assert!((pf.equity(&marks(&[("BTCUSDT", 60_000.0)])) - (pf.cash + 6_000.0)).abs() < 1e-9);
    }

    #[test]
    fn slippage_moves_against_direction_for_both_sides() {
        let mut pf = PfCrypto::new(1_000_000.0);
        pf.slippage = 0.001;
        pf.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(10.0))
            .unwrap();
        assert!(
            (pf.positions["BTCUSDT"].entry_price - 60_060.0).abs() < 1e-9,
            "买入抬价"
        );
        pf.open("ETHUSDT", -1, 3_000.0, 1.0, "t0", Some(10.0))
            .unwrap();
        assert!(
            (pf.positions["ETHUSDT"].entry_price - 2_997.0).abs() < 1e-9,
            "卖出压价"
        );
    }

    // ---------------- 契约 v10：maker / taker 逐笔成交口径 ----------------

    #[test]
    fn maker_open_has_no_slippage_and_maker_fee() {
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.001;
        pf.taker_rate = 0.0005;
        pf.maker_rate = 0.0002;
        pf.open_at(
            "BTCUSDT",
            1,
            60_000.0,
            1.0,
            "t0",
            Some(10.0),
            crate::order::FillClass::Maker,
        )
        .unwrap();
        // 挂单成交 = 自己的限价（不吃滑点）
        assert!(
            (pf.positions["BTCUSDT"].entry_price - 60_000.0).abs() < 1e-9,
            "maker 成交价必须等于限价，实际 {}",
            pf.positions["BTCUSDT"].entry_price
        );
        // maker 费率 0.0002 ⇒ 12
        assert!(
            (pf.total_fees - 12.0).abs() < 1e-9,
            "maker 费 {}",
            pf.total_fees
        );
        // 保证金按未滑点价：60000/10 = 6000
        assert!((pf.positions["BTCUSDT"].margin - 6_000.0).abs() < 1e-9);
    }

    #[test]
    fn taker_open_at_is_bit_identical_to_open() {
        let mut a = PfCrypto::new(100_000.0);
        let mut b = PfCrypto::new(100_000.0);
        for pf in [&mut a, &mut b] {
            pf.slippage = 0.0013;
            pf.taker_rate = 0.00045;
            pf.maker_rate = 0.00018;
        }
        a.open("BTCUSDT", 1, 61_234.5, 0.37, "t0", Some(7.0))
            .unwrap();
        b.open_at(
            "BTCUSDT",
            1,
            61_234.5,
            0.37,
            "t0",
            Some(7.0),
            crate::order::FillClass::Taker,
        )
        .unwrap();
        assert_eq!(a.cash.to_bits(), b.cash.to_bits());
        assert_eq!(a.total_fees.to_bits(), b.total_fees.to_bits());
        assert_eq!(
            a.positions["BTCUSDT"].entry_price.to_bits(),
            b.positions["BTCUSDT"].entry_price.to_bits()
        );
        assert_eq!(a.trades, b.trades);
    }

    #[test]
    fn close_with_maker_no_slip_vs_taker() {
        let mk = |fill: crypto::ExitFill| {
            let mut pf = PfCrypto::new(100_000.0);
            pf.slippage = 0.002;
            pf.taker_rate = 0.0005;
            pf.maker_rate = 0.0002;
            pf.open_at(
                "BTCUSDT",
                1,
                60_000.0,
                1.0,
                "t0",
                Some(10.0),
                crate::order::FillClass::Maker,
            )
            .unwrap();
            pf.close_with("BTCUSDT", 70_000.0, None, "t1", fill)
                .unwrap();
            pf
        };
        // maker 挂单成交：不吃滑点、maker 费率 ⇒ pnl = 10000、费 = 70000×0.0002 = 14
        let m = mk(crypto::ExitFill::MakerNoSlip);
        assert!(
            (m.realized_pnl - 10_000.0).abs() < 1e-9,
            "{}",
            m.realized_pnl
        );
        assert!(
            (m.total_fees - (12.0 + 14.0)).abs() < 1e-9,
            "{}",
            m.total_fees
        );
        // 触发后市价吃单：吃滑点（70000×(1−0.002)=69860）、taker 费率
        let t = mk(crypto::ExitFill::Taker);
        assert!(
            (t.realized_pnl - (69_860.0 - 60_000.0)).abs() < 1e-6,
            "{}",
            t.realized_pnl
        );
        assert!(
            (t.total_fees - (12.0 + 69_860.0 * 0.0005)).abs() < 1e-6,
            "{}",
            t.total_fees
        );
    }

    #[test]
    fn short_profits_when_price_falls() {
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.0;
        pf.open("BTCUSDT", -1, 60_000.0, 1.0, "t0", Some(10.0))
            .unwrap();
        let before = pf.cash;
        pf.close("BTCUSDT", 54_000.0, None, "t1").unwrap();
        // 空头 +6000 盈亏，保证金 6000 释放，maker 费 54000×0.0002=10.8
        assert!(
            (pf.realized_pnl - 6_000.0).abs() < 1e-9,
            "空头跌 10% 赚 6000"
        );
        assert!((pf.cash - (before + 6_000.0 + 6_000.0 - 10.8)).abs() < 1e-6);
        assert!(pf.positions.is_empty());
    }

    #[test]
    fn equity_is_continuous_across_price_moves() {
        // 权益在"有仓"与"平仓后"两条路径上必须一致（否则权益曲线会出现凭空台阶）
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.0;
        pf.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(10.0))
            .unwrap();
        let marked = pf.equity(&marks(&[("BTCUSDT", 66_000.0)]));
        pf.close("BTCUSDT", 66_000.0, None, "t1").unwrap();
        let closed = pf.equity(&marks(&[]));
        // 差异只应来自平仓手续费（mark 口径无费、平仓有 maker 费）
        let fee = 66_000.0 * crypto::MAKER_RATE;
        assert!(
            (marked - closed - fee).abs() < 1e-6,
            "marked={marked} closed={closed} fee={fee}"
        );
    }

    /// 🔴 **DEF-20261022-20 的最小可复现用例**：1 标的 / 1 次结算 / 手算逐位对齐。
    ///
    /// 刻意让 **结算时的标记价（250）≠ 开仓价（100）**：这正是那次"复算差 7.5 倍"的根因 ——
    /// 复核脚本拿**开仓价**当名义额，而账本用的是**结算时刻的标记价**
    /// （`payment = size × mark_price × rate × direction`）。持仓几个月、标的价格涨 2.5 倍时，
    /// 两者相差就是 2.5 倍，且**方向看起来还相反**（收得更多/付得更多）。
    ///
    /// 手算（size=50 币、mark=250、rate=−0.002、多头）：
    ///   payment = 50 × 250 × (−0.002) × (+1) = **−25** ⇒ 账户**收** 25 USDT。
    #[test]
    fn funding_uses_settlement_mark_price_not_entry_price() {
        let mk = || {
            let mut pf = PfCrypto::new(100_000.0);
            pf.slippage = 0.0;
            pf.taker_rate = 0.0;
            pf.maker_rate = 0.0;
            pf.open("BTCUSDT", 1, 100.0, 50.0, "t0", Some(1.0)).unwrap();
            pf
        };
        // ① 多头、负费率 ⇒ 收钱
        let mut a = mk();
        let paid = a.apply_funding("BTCUSDT", 250.0, -0.002, 1);
        assert!(
            (paid - (-25.0)).abs() < 1e-12,
            "多头 × 负费率应收 25，实得 {paid}（若按开仓价 100 会算成 −10 = 2.5 倍偏差）"
        );
        assert!((a.funding_paid - (-25.0)).abs() < 1e-12);
        assert_eq!(a.funding_by_symbol["BTCUSDT"].1, 1, "逐标的结算笔数");
        assert!((a.funding_by_symbol["BTCUSDT"].0 - (-25.0)).abs() < 1e-12);

        // ② 同一价位、同一费率、**空头** ⇒ 付钱（符号由 direction 决定，其余不变）
        let mut b = PfCrypto::new(100_000.0);
        b.slippage = 0.0;
        b.taker_rate = 0.0;
        b.maker_rate = 0.0;
        b.open("BTCUSDT", -1, 100.0, 50.0, "t0", Some(1.0)).unwrap();
        let paid_b = b.apply_funding("BTCUSDT", 250.0, -0.002, 1);
        assert!(
            (paid_b - 25.0).abs() < 1e-12,
            "空头 × 负费率应付 25，实得 {paid_b}"
        );

        // ③ 多次结算的是**累加**（1h 间隔的合约一天 24 笔，就是 24 次累加，不是"一天 3 次"）
        let mut c = mk();
        for _ in 0..24 {
            c.apply_funding("BTCUSDT", 250.0, -0.002, 1);
        }
        assert!(
            (c.funding_paid - (-600.0)).abs() < 1e-9,
            "24 笔 × (−25) = −600，实得 {}",
            c.funding_paid
        );
        assert_eq!(c.funding_by_symbol["BTCUSDT"].1, 24);
    }

    #[test]
    fn funding_charges_longs_and_pays_shorts() {
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.0;
        pf.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(1.0))
            .unwrap();
        let paid = pf.apply_funding("BTCUSDT", 60_000.0, 0.0001, 1);
        assert!((paid - 6.0).abs() < 1e-9, "多头付 1×60000×0.0001=6");
        assert!((pf.funding_paid - 6.0).abs() < 1e-9);

        let mut pf2 = PfCrypto::new(100_000.0);
        pf2.slippage = 0.0;
        pf2.open("BTCUSDT", -1, 60_000.0, 1.0, "t0", Some(1.0))
            .unwrap();
        let paid2 = pf2.apply_funding("BTCUSDT", 60_000.0, 0.0001, 1);
        assert!((paid2 + 6.0).abs() < 1e-9, "空头收 6（现金流为负支出）");
        // settlements=0 → 不动账
        assert_eq!(pf.apply_funding("BTCUSDT", 60_000.0, 0.0001, 0), 0.0);
    }

    /// 🔴 **资金费只能让权益掉 1×payment**（2026-10-02 修的真 bug：曾掉 2×）。
    ///
    /// 起因是 `apply_funding` 里除 `cash -= payment` 外还照抄参考实现写了
    /// `p.margin -= payment`。但参考实现的权益**不读**那个 dict —— 它按
    /// `_calc_margin(size, entry_price, leverage)` **重算** `locked_margin`。
    /// 本实现的 `equity()` 直接加 `p.margin`，`close()` 又按 `p.margin` 还给现金
    /// ⇒ 一来一回净 −2×payment。
    ///
    /// 本测试同时钉住**两条**：① 单次结算的权益差 == payment；
    /// ② **平仓后**的现金差 == payment（防止"只在开仓期间对、平仓时又错"）。
    #[test]
    fn funding_hits_equity_exactly_once() {
        let mk = || {
            let mut pf = PfCrypto::new(100_000.0);
            pf.slippage = 0.0;
            pf.taker_rate = 0.0;
            pf.maker_rate = 0.0;
            // 名义 5 万：50000/60000 手 → 用 size 直接给 0.5
            pf.open("BTCUSDT", 1, 60_000.0, 0.5, "t0", Some(1.0))
                .unwrap();
            pf
        };
        let mut marks = BTreeMap::new();
        marks.insert("BTCUSDT".to_string(), 60_000.0);

        // 无资金费基线
        let base = mk();
        let eq0 = base.equity(&marks);

        // 结两次 0.1%：payment = 0.5 × 60000 × 0.001 × 2 = 60
        let mut with = mk();
        let paid = with.apply_funding("BTCUSDT", 60_000.0, 0.001, 2);
        assert!((paid - 60.0).abs() < 1e-9, "实付应为 60，得 {paid}");
        let eq1 = with.equity(&marks);
        assert!(
            ((eq0 - eq1) - paid).abs() < 1e-9,
            "权益应恰好掉 1×payment={paid}，实际掉 {}（≈2× 说明又被扣了两次）",
            eq0 - eq1
        );

        // 平仓后：现金差也应 == payment（保证金按名义值归还）
        let base_cash = {
            let mut b = mk();
            b.close("BTCUSDT", 60_000.0, None, "t1").unwrap();
            b.cash
        };
        let with_cash = {
            let mut w = mk();
            w.apply_funding("BTCUSDT", 60_000.0, 0.001, 2);
            w.close("BTCUSDT", 60_000.0, None, "t1").unwrap();
            w.cash
        };
        assert!(
            ((base_cash - with_cash) - paid).abs() < 1e-9,
            "平仓后现金差应为 1×payment={paid}，实际 {}",
            base_cash - with_cash
        );
    }

    /// 🔴 **B7 核心不变量（老板 2026-11-10 指定的判据 1）**：
    /// 10x / 名义 1 万 / 资金费 1% × 3 次 ⇒ `Pos.margin` 减少、**`equity()` 逐位不变**。
    ///
    /// 口径（写死，别改）：
    /// * 开仓 `size=1 @ 10_000`、`leverage=10` ⇒ 保证金 `1_000`（= 名义 1 万 / 10x）；
    /// * 资金费 `rate=0.01`（1%/次）× `settlements=3` ⇒ 每次 `size×mark×rate = 100`，合计 **300**；
    /// * **`equity()` 必须恰好掉 300**（= 改前"只扣 cash"的同一个数，**逐位**）；
    /// * **`p.margin` 必须恰好少 300**（逐仓语义：资金费从该仓保证金里扣）；
    /// * **`pf.cash` 必须一个字节都不动**（否则就是"同扣两处"⇒ 权益会掉 600 ⇒ 判红）。
    ///
    /// **能变红**：把 `apply_funding` 改回 `self.cash -= payment`（只扣现金）⇒ margin 断言红；
    /// 两句都写（同扣两处）⇒ cash 断言 + 权益断言同时红（掉 2×）。
    #[test]
    fn funding_moves_isolated_margin_and_keeps_equity_bit_identical() {
        let rate = 0.01_f64; // 1% / 次
        let n = 3u32;
        let per = 1.0 * 10_000.0 * rate; // 每次 100
        let total = per * n as f64; // 合计 300

        let mk = || {
            let mut pf = PfCrypto::new(100_000.0);
            pf.slippage = 0.0;
            pf.taker_rate = 0.0;
            pf.maker_rate = 0.0;
            pf.open("BTCUSDT", 1, 10_000.0, 1.0, "t0", Some(10.0))
                .unwrap();
            pf
        };
        let mut marks = BTreeMap::new();
        marks.insert("BTCUSDT".to_string(), 10_000.0);

        let base = mk();
        let (eq0, cash0, m0) = (
            base.equity(&marks),
            base.cash,
            base.positions["BTCUSDT"].margin,
        );
        assert!(
            (m0 - 1_000.0).abs() < 1e-9,
            "开仓保证金应为名义/杠杆 = 1_000，得 {m0}"
        );
        assert!(
            (eq0 - 100_000.0).abs() < 1e-9,
            "无费用无盈亏 ⇒ 权益 == 本金，得 {eq0}"
        );

        let mut with = mk();
        let paid = with.apply_funding("BTCUSDT", 10_000.0, rate, n);
        assert!((paid - total).abs() < 1e-9, "实付应为 {total}，得 {paid}");

        let eq1 = with.equity(&marks);
        // ① 权益：恰好掉 1×（逐位，与改前"只扣 cash"的实现**同值**）
        assert!(
            ((eq0 - eq1) - total).abs() < 1e-9,
            "权益应恰好掉 1×{total}，实际掉 {}（≈2× ⇒ 又被扣了两次）",
            eq0 - eq1
        );
        // ② 保证金：逐仓语义 ⇒ 恰好少 1×total
        let m1 = with.positions["BTCUSDT"].margin;
        assert!(
            ((m0 - m1) - total).abs() < 1e-9,
            "Pos.margin 应恰少 {total}（逐仓语义），实际少 {}（m0={m0} m1={m1}）",
            m0 - m1
        );
        // ③ 现金：**一动不动**（这是"不会同扣两处"的正面证据）
        assert!(
            (with.cash - cash0).abs() < 1e-12,
            "现金不应因资金费变动（应恒 {cash0}），实际 {}",
            with.cash
        );
    }

    /// 🔴 **B7 语义判据**：资金费**会**推近强平价（逐仓），且方向正确（多单上移 / 空单下移）。
    ///
    /// 这条**取代**旧的 `funding_does_not_change_liquidation_price` ——
    /// 那条是"资金费不推近强平"的旧（全仓近似）语义，B7 起按 PLAN §4 B7 与拍板 P-4 选项 A
    /// 改成 isolated-only，旧结论作废（语义翻转，已在本报告单列）。
    ///
    /// **能变红**：把 `check_liquidation` / `liquidation_price` 改回按 `p.leverage` 重算保证金
    /// ⇒ 两者都不再随资金费变化 ⇒ 断言红。
    #[test]
    fn funding_pushes_isolated_margin_toward_liquidation() {
        let mut a = PfCrypto::new(100_000.0);
        a.slippage = 0.0;
        a.open("BTCUSDT", 1, 60_000.0, 0.5, "t0", Some(10.0))
            .unwrap();
        let mut b = PfCrypto::new(100_000.0);
        b.slippage = 0.0;
        b.open("BTCUSDT", 1, 60_000.0, 0.5, "t0", Some(10.0))
            .unwrap();
        // 大额资金费：mark 60k × size 0.5 × 1% × 6 次 = 1800（初始保证金 3000 的 60%！）
        let paid = b.apply_funding("BTCUSDT", 60_000.0, 0.01, 6);
        assert!((paid - 1_800.0).abs() < 1e-9, "实付应为 1800，得 {paid}");

        // ① 爆仓价：多单**上移**（更靠近开仓价）
        let (pa, _) = a.liquidation_price("BTCUSDT", 54_000.0).unwrap().unwrap();
        let (pb, _) = b.liquidation_price("BTCUSDT", 54_000.0).unwrap().unwrap();
        assert!(
            pb > pa + 1.0,
            "资金费后爆仓价应上移（多单更危险），实得 {pb} vs {pa}"
        );
        // ② 强平判定：在"资金费前不触发、资金费后触发"的价格上必须翻转
        //    初始 10x ⇒ 爆仓价 ≈ 54,216；吃掉 60% 保证金后 ≈ 57,831
        let mid = 56_000.0;
        assert!(
            !a.check_liquidation("BTCUSDT", mid).unwrap(),
            "price {mid} 在无资金费时不该触发（爆仓价 {pa}）"
        );
        assert!(
            b.check_liquidation("BTCUSDT", mid).unwrap(),
            "price {mid} 在资金费 1800 后应触发（爆仓价 {pb}）—— 逐仓语义：资金费吃掉保证金"
        );
        // ③ 权益仍只掉 1×payment（不因"推近强平"再扣一次）
        let mut marks = BTreeMap::new();
        marks.insert("BTCUSDT".to_string(), 60_000.0);
        assert!(
            ((a.equity(&marks) - b.equity(&marks)) - paid).abs() < 1e-9,
            "权益差应 == 1×payment={paid}，实际 {}",
            a.equity(&marks) - b.equity(&marks)
        );
    }

    /// **零回归**：没付过资金费的仓位，逐仓判据与旧的"按杠杆重算"判据**逐点相同**。
    ///
    /// 这条保证 B7 只改"资金费吃保证金"这一条路径 —— 全库所有没吃资金费的仓位读数不变。
    /// **能变红**：把 `p.margin` 换成别的左边（如 `p.size*entry/lev` 之外的量）⇒ 任一点对不上。
    #[test]
    fn isolated_judgment_matches_leverage_judgment_without_funding() {
        for (dir, lev) in [
            (1, 10.0),
            (-1, 10.0),
            (1, 3.0),
            (-1, 5.0),
            (1, 1.0),
            (-1, 1.0),
        ] {
            let mut pf = PfCrypto::new(100_000.0);
            pf.slippage = 0.0;
            pf.open("BTCUSDT", dir, 50_000.0, 0.4, "t0", Some(lev))
                .unwrap();
            for px in [
                20_000.0, 30_000.0, 40_000.0, 45_000.0, 48_000.0, 50_000.0, 52_000.0, 60_000.0,
                70_000.0, 90_000.0, 150_000.0,
            ] {
                let p = &pf.positions["BTCUSDT"];
                let mmr = pf.maint_amount("BTCUSDT", p.size * px).unwrap() / (p.size * px);
                let old = crypto::check_liquidation_with(
                    p.size,
                    p.entry_price,
                    p.direction,
                    p.leverage,
                    px,
                    mmr,
                );
                let new = pf.check_liquidation("BTCUSDT", px).unwrap();
                assert_eq!(
                    old, new,
                    "dir={dir} lev={lev} price={px}：没付资金费时两种判据必须一致"
                );
            }
        }
    }

    #[test]
    fn liquidation_triggers_at_adverse_extreme_and_fills_there() {
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.0;
        pf.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(10.0))
            .unwrap();
        assert!(
            !pf.check_liquidation("BTCUSDT", 55_000.0).unwrap(),
            "55000 尚未触发"
        );
        assert!(
            pf.check_liquidation("BTCUSDT", 54_000.0).unwrap(),
            "54000 已触发"
        );
        // 以不利极值成交（判定价 = 成交价）
        pf.liquidate("BTCUSDT", 54_000.0, "t1").unwrap().unwrap();
        assert!(pf.positions.is_empty());
        assert_eq!(pf.liquidations.len(), 1);
        assert_eq!(pf.trades.last().unwrap()["liquidation"], json!(true));
    }

    #[test]
    fn one_x_long_is_exempt_but_one_x_short_is_not() {
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.0;
        pf.open("BTCUSDT", 1, 100.0, 1.0, "t0", Some(1.0)).unwrap();
        assert!(
            !pf.check_liquidation("BTCUSDT", 10.0).unwrap(),
            "1x 多单跌 90% 仍豁免"
        );
        let mut pf2 = PfCrypto::new(100_000.0);
        pf2.slippage = 0.0;
        pf2.open("BTCUSDT", -1, 100.0, 1.0, "t0", Some(1.0))
            .unwrap();
        assert!(
            pf2.check_liquidation("BTCUSDT", 200.0).unwrap(),
            "1x 空单翻倍必强平"
        );
    }

    #[test]
    fn per_symbol_liq_fee_beats_global_default_zero() {
        // 🔴 D-LIQFEE 真闭环回归（2026-10-15）：档位文件带了逐符号实测值，但全局缺省 0
        //    ⇒ 修前**一分钱不收**（有数据却不用）。本用例钉死"逐符号表优先"。
        //
        // ⚠️ 断言用流水里的 `liquidation_fee` 字段，**不是** `total_fees` ——
        //    后者混着强平仓位的 taker/maker 手续费与滑点差（首版就是这么写错的：
        //    期望 1250 实得 810，差的正是 60 元手续费与 1 元成交价差）。
        let mk = || {
            let mut pf = PfCrypto::new(1_000_000.0);
            pf.slippage = 0.0;
            pf.open("BTCUSDT", -1, 60_000.0, 1.0, "t0", Some(100_000.0))
                .unwrap();
            pf
        };
        let liq_fee = |pf: &PfCrypto| -> f64 {
            pf.liquidations
                .last()
                .and_then(|v| v.get("liquidation_fee"))
                .and_then(|v| v.as_f64())
                .unwrap_or(-1.0)
        };
        // ① 逐符号 1.25%：名义 100,000（1 张 × 60,000 的负向... 实为 size=100000/60000）
        //    ⇒ 费 = size × 成交价 × 0.0125。用「费 / (size×价)」反算等效费率并与 0.0125 比，
        //    这样不受成交价口径（滑点/取整）影响。
        let mut a = mk();
        a.liq_fee_by_symbol.insert("BTCUSDT".into(), 0.0125);
        let notional = a.positions["BTCUSDT"].size * 60_000.0;
        let _ = a.liquidate("BTCUSDT", 60_000.0, "t1");
        let got = liq_fee(&a) / notional;
        assert!(
            (got - 0.0125).abs() < 1e-9,
            "逐符号费率必须生效（等效 {got:.6}，应 0.0125）；流水费={}",
            liq_fee(&a)
        );
        // ② 未命中的符号回落全局值（0.015）
        let mut b = mk();
        b.liq_fee_by_symbol.insert("OTHERUSDT".into(), 0.0125);
        b.liquidation_fee_rate = 0.015;
        let notional_b = b.positions["BTCUSDT"].size * 60_000.0;
        let _ = b.liquidate("BTCUSDT", 60_000.0, "t1");
        let got_b = liq_fee(&b) / notional_b;
        assert!(
            (got_b - 0.015).abs() < 1e-9,
            "未命中应回落全局（等效 {got_b:.6}，应 0.015）"
        );
        // ③ 空表 ⇒ 回落**全局缺省**。缺省已于 2026-10-23 由 0 改为 0.02（币安实测，老板授权），
        //    所以这里断言"按 2% 计费" —— 判据的**实质**不变（未覆盖符号必须能回落到一个明确的率），
        //    变的是那个率的值。
        let mut c = mk();
        let _ = c.liquidate("BTCUSDT", 60_000.0, "t1");
        let got_c = liq_fee(&c) / (60_000.0 * 1.0);
        assert!(
            (got_c - crypto::LIQUIDATION_FEE_RATE).abs() < 1e-9,
            "空表应回落全局缺省 {:.4}（实得 {got_c:.6}）",
            crypto::LIQUIDATION_FEE_RATE
        );
        // ④ **显式把全局设 0** ⇒ 不计费（这是"关闭强平费建模"的正当入口，仍须可用）
        let mut d = mk();
        d.liquidation_fee_rate = 0.0;
        let _ = d.liquidate("BTCUSDT", 60_000.0, "t1");
        assert_eq!(liq_fee(&d), 0.0, "显式全局 0 ⇒ 不计费");
    }

    #[test]
    fn account_tier_table_is_used_when_supplied() {
        // 账本轨：notional ≤ 50000 用 0.4%；跨档后靠累计扣减把等效费率压低
        let mut pf = PfCrypto::new(1_000_000.0);
        pf.slippage = 0.0;
        pf.tiers = Some(vec![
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
        ]);
        // 60_000 名义额 → 落在第二档：0.005×60000−50 = 250 → 等效率 250/60000
        let r = pf.maint_rate("BTCUSDT", 60_000.0).unwrap();
        assert!((r - 250.0 / 60_000.0).abs() < 1e-12, "等效率 {r}");
        // 简化轨（tiers=None）用固定档位表
        pf.tiers = None;
        // 换表（币安 10 档）：60k 名义落在 50k~250k 档 ⇒ 0.005（旧 OKX 表是 0.004）
        assert!((pf.maint_rate("BTCUSDT", 60_000.0).unwrap() - 0.005).abs() < 1e-12);
    }

    #[test]
    fn per_symbol_tiers_beat_global_table_and_fail_closed_over_cap() {
        // 🔴 D-MMR 回归（2026-10-15）：逐符号档位表优先于全局表，且**累进式**
        let mut pf = PfCrypto::new(1e9);
        pf.slippage = 0.0;
        // 全局表故意给一个"大仓位也只要 0.4%"的假象
        pf.tiers = Some(vec![MaintenanceTier {
            notional_cap: 1e12,
            maintenance_rate: 0.004,
            cumulative_maintenance_amount: 0.0,
        }]);
        // 逐符号表：BTC 50k→0.4% / 600k→0.5% / 1M→1.0% / 1.2M→2.5%
        pf.tiers_by_symbol.insert(
            "BTCUSDT".into(),
            vec![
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
                MaintenanceTier {
                    notional_cap: 1_200_000.0,
                    maintenance_rate: 0.025,
                    cumulative_maintenance_amount: 0.0,
                },
            ],
        );
        // 60k 名义：逐符号累进 = (0.4%×50k + 0.5%×10k)/60k = 250/60000
        let r = pf.maint_rate("BTCUSDT", 60_000.0).unwrap();
        assert!(
            (r - 250.0 / 60_000.0).abs() < 1e-12,
            "逐符号表应压过全局 0.4%：{r}"
        );
        // 1.15M 名义：累进 = 0.4%·50k + 0.5%·550k + 1.0%·400k + 2.5%·150k
        //                 = 200 + 2750 + 4000 + 3750 = 10700 → 0.9304%
        let big = pf.maint_rate("BTCUSDT", 1_150_000.0).unwrap();
        assert!((big - 10_700.0 / 1_150_000.0).abs() < 1e-12, "累进式 {big}");
        // 其他符号回落全局表（0.4%）—— 工具不会"拿 BTC 的档位套 ETH"
        assert!((pf.maint_rate("ETHUSDT", 1_150_000.0).unwrap() - 0.004).abs() < 1e-12);
        // 超逐符号表末档 1.2M → fail closed（不许拿 2.5% 硬算，更不许回落全局 0.4%）
        let err = pf.maint_rate("BTCUSDT", 1_300_000.0).unwrap_err();
        assert!(err.contains("D-MMR"), "超档必须显式报错并点出缺陷号：{err}");
        assert_eq!(pf.n_symbols_with_tiers(), 1);
    }

    #[test]
    fn per_symbol_tiers_change_liquidation_verdict() {
        // 端到端方向性判据：同一价格，用逐符号档位 vs 简化表**结论可以不同**
        // —— 证明这条链真的接进了强平判定，而不是停在配置结构里
        let mut simple = PfCrypto::new(10_000_000.0);
        simple.slippage = 0.0;
        simple
            .open("BTCUSDT", -1, 60_000.0, 20.0, "t0", Some(200_000.0))
            .unwrap();
        let mut real = simple.clone();
        real.tiers_by_symbol.insert(
            "BTCUSDT".into(),
            vec![MaintenanceTier {
                notional_cap: 1e9,
                maintenance_rate: 0.10,
                cumulative_maintenance_amount: 0.0,
            }],
        );
        // 空单 20x：简化表 mmr=0.006 → 强平价 ≈ 60000·(1+0.05−0.006)=62,640
        //           逐符号 mmr=0.10  → 强平价 ≈ 60000·(1+0.05−0.10)=57,000
        let px_above = 58_000.0;
        assert!(
            !simple.check_liquidation("BTCUSDT", px_above).unwrap(),
            "简化表口径下 58k 不该强平"
        );
        assert!(
            real.check_liquidation("BTCUSDT", px_above).unwrap(),
            "逐符号高 mmr 口径下 58k 必须强平 —— 否则判据没接上"
        );
    }

    #[test]
    fn tiered_fail_closed_on_over_cap_notional() {
        let mut pf = PfCrypto::new(1e12);
        pf.slippage = 0.0;
        pf.tiers = Some(vec![MaintenanceTier {
            notional_cap: 1_000.0,
            maintenance_rate: 0.004,
            cumulative_maintenance_amount: 0.0,
        }]);
        pf.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(1.0))
            .unwrap();
        // 名义额 60000 超出唯一档位上限 1000 → 必须报错，而不是拿末档率算出一个假强平价
        assert!(pf.check_liquidation("BTCUSDT", 60_000.0).is_err());
        // 逐符号轨同规矩：超末档照样 fail closed（D-MMR，2026-10-15）
        let mut pf2 = PfCrypto::new(1e12);
        pf2.slippage = 0.0;
        pf2.tiers_by_symbol.insert(
            "BTCUSDT".into(),
            vec![MaintenanceTier {
                notional_cap: 1_000.0,
                maintenance_rate: 0.004,
                cumulative_maintenance_amount: 0.0,
            }],
        );
        pf2.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(1.0))
            .unwrap();
        assert!(pf2.check_liquidation("BTCUSDT", 60_000.0).is_err());
    }

    #[test]
    fn reverse_position_requires_explicit_close() {
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.0;
        pf.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(10.0))
            .unwrap();
        let e = pf
            .open("BTCUSDT", -1, 60_000.0, 1.0, "t1", Some(10.0))
            .unwrap_err();
        assert!(e.contains("反向持仓"), "应拒绝自动反手：{e}");
    }

    #[test]
    fn same_direction_adds_weighted_entry_price() {
        let mut pf = PfCrypto::new(1_000_000.0);
        pf.slippage = 0.0;
        pf.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(10.0))
            .unwrap();
        pf.open("BTCUSDT", 1, 66_000.0, 1.0, "t1", Some(10.0))
            .unwrap();
        let p = &pf.positions["BTCUSDT"];
        assert!((p.size - 2.0).abs() < 1e-12);
        assert!(
            (p.entry_price - 63_000.0).abs() < 1e-9,
            "加权均价 {}",
            p.entry_price
        );
        assert!((p.margin - 12_600.0).abs() < 1e-6, "6000+6600");
    }

    #[test]
    fn partial_close_releases_proportional_margin() {
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.0;
        pf.open("BTCUSDT", 1, 60_000.0, 2.0, "t0", Some(10.0))
            .unwrap();
        assert!((pf.positions["BTCUSDT"].margin - 12_000.0).abs() < 1e-9);
        pf.close("BTCUSDT", 60_000.0, Some(0.5), "t1").unwrap();
        let p = &pf.positions["BTCUSDT"];
        assert!((p.size - 1.5).abs() < 1e-12);
        assert!(
            (p.margin - 9_000.0).abs() < 1e-9,
            "释放 1/4 保证金 → 剩 9000，实际 {}",
            p.margin
        );
    }

    #[test]
    fn insufficient_margin_is_rejected_before_any_state_change() {
        let mut pf = PfCrypto::new(1_000.0);
        pf.slippage = 0.0;
        let e = pf
            .open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(1.0))
            .unwrap_err();
        assert!(e.contains("保证金不足"), "{e}");
        assert!(pf.positions.is_empty(), "失败不得留下半开仓位");
        assert_eq!(pf.cash, 1_000.0, "失败不得动现金");
        assert_eq!(pf.total_fees, 0.0);
    }

    #[test]
    fn sub_ulp_size_is_rejected_not_silently_zeroed() {
        let mut pf = PfCrypto::new(1_000_000.0);
        let e = pf
            .open("BTCUSDT", 1, 60_000.0, 1e-9, "t0", Some(10.0))
            .unwrap_err();
        assert!(e.contains("数量须为正"), "取整后为 0 应显式拒单：{e}");
    }

    #[test]
    fn snapshot_round_trips_position_fields() {
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.0;
        pf.open("BTCUSDT", -1, 60_000.0, 0.1234567, "t0", Some(5.0))
            .unwrap();
        let s = pf.snapshot();
        assert_eq!(s["positions"]["BTCUSDT"]["direction"], json!(-1));
        assert_eq!(s["positions"]["BTCUSDT"]["size"], json!(0.123457));
        assert_eq!(s["positions"]["BTCUSDT"]["leverage"], json!(5.0));
    }

    // ---------------- 实盘保真：平仓成交方式 / 强平成本（2026-10-04）----------------
    //
    // 用户会拿这套引擎的产出**实盘下单**，故三件事必须逐位可证：
    //   ① 平仓的费率与滑点随 `exit_fill` 变（三种口径互不相同）
    //   ② 强平**无视** `exit_fill`，一律吃单（交易所接管仓位是市价了结）
    //   ③ 清算费与"没收残余保证金"各自独立生效

    /// 开 1×60000 @10x，然后按指定口径平掉。
    fn round_trip(exit_fill: crypto::ExitFill) -> PfCrypto {
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.001; // 放大到 10bp，让"有没有吃滑点"一眼可见
        pf.exit_fill = exit_fill;
        pf.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(10.0))
            .unwrap();
        pf.close("BTCUSDT", 60_000.0, None, "t1").unwrap();
        pf
    }

    #[test]
    fn exit_fill_maker_is_the_reference_semantics() {
        // maker 费率 0.0002 + **仍吃滑点**（参考实现口径，缺省）
        let pf = round_trip(crypto::ExitFill::Maker);
        let trade = &pf.trades[1];
        assert_eq!(trade["price"], json!(59_940.0), "吃 10bp 滑点");
        assert!(
            (trade["fee"].as_f64().unwrap() - 59_940.0 * 0.0002).abs() < 1e-6,
            "maker 费率：{:?}",
            trade["fee"]
        );
    }

    #[test]
    fn exit_fill_maker_no_slip_keeps_own_price() {
        // 挂单成交：拿到自己的价（不吃滑点），费率仍是 maker
        let pf = round_trip(crypto::ExitFill::MakerNoSlip);
        let trade = &pf.trades[1];
        assert_eq!(trade["price"], json!(60_000.0), "挂单成交不该吃滑点");
        assert!((trade["fee"].as_f64().unwrap() - 60_000.0 * 0.0002).abs() < 1e-6);
    }

    #[test]
    fn exit_fill_taker_charges_taker_rate() {
        // 市价平仓：吃滑点 + taker 费率（两者都更贵）
        let pf = round_trip(crypto::ExitFill::Taker);
        let trade = &pf.trades[1];
        assert_eq!(trade["price"], json!(59_940.0));
        assert!(
            (trade["fee"].as_f64().unwrap() - 59_940.0 * 0.0005).abs() < 1e-6,
            "taker 费率：{:?}",
            trade["fee"]
        );
    }

    #[test]
    fn liquidation_always_charges_taker_regardless_of_exit_fill() {
        // 强平不是"我们的挂单"：即便全局口径是 maker_no_slip，强平也必须吃单 + 吃滑点
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.001;
        pf.exit_fill = crypto::ExitFill::MakerNoSlip;
        pf.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(10.0))
            .unwrap();
        pf.liquidate("BTCUSDT", 54_000.0, "t1").unwrap().unwrap();
        let trade = pf.trades.last().unwrap();
        assert_eq!(trade["liquidation"], json!(true));
        assert_eq!(trade["price"], json!(53_946.0), "强平再叠 10bp 滑点");
        assert!(
            (trade["fee"].as_f64().unwrap() - 53_946.0 * 0.0005).abs() < 1e-6,
            "强平按 taker：{:?}",
            trade["fee"]
        );
    }

    #[test]
    fn liquidation_fee_rate_is_charged_on_notional() {
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.0;
        pf.liquidation_fee_rate = 0.0125; // 实盘常见量级（官方首档 MMR 中位 2.00%）
        pf.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(10.0))
            .unwrap();
        let cash_before = pf.cash;
        pf.liquidate("BTCUSDT", 54_000.0, "t1").unwrap().unwrap();
        let notional = 54_000.0;
        let liq_fee = notional * 0.0125;
        let last = pf.liquidations.last().unwrap();
        assert!((last["liquidation_fee"].as_f64().unwrap() - liq_fee).abs() < 1e-4);
        // 总损失按**权益**算（现金会把返还的保证金加回来，直接比现金会看不出损失）：
        // 权益(开仓后) = 现金 + 锁定保证金（此刻未实现盈亏为 0）
        let taker_fee = notional * crypto::TAKER_RATE; // 2026-10-23 改用常量，口径变了自动跟随
        let equity_before = cash_before + 6_000.0;
        let loss = equity_before - pf.cash;
        let expected = 6_000.0 + taker_fee + liq_fee; // 价跌 6000 + 吃单费 + 清算费
        assert!(
            (loss - expected).abs() < 1e-4,
            "强平总损失应 = 价差 + taker 费 + 清算费：loss={loss} expected={expected}"
        );
    }

    #[test]
    fn liq_forfeit_margin_keeps_the_residual_margin() {
        let open_pos = |forfeit: bool| {
            let mut pf = PfCrypto::new(100_000.0);
            pf.slippage = 0.0;
            pf.liq_forfeit_margin = forfeit;
            pf.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(10.0))
                .unwrap();
            pf.liquidate("BTCUSDT", 54_000.0, "t1").unwrap().unwrap();
            pf.cash
        };
        let keep = open_pos(false);
        let forfeit = open_pos(true);
        // 差别恰为被没收的残余保证金（= 平仓时返还的 margin；此处 6000 全返）
        assert!(
            (keep - forfeit - 6_000.0).abs() < 1e-6,
            "没收残余保证金应恰少 6000：keep={keep} forfeit={forfeit}"
        );
        assert!(forfeit < 100_000.0 - 6_000.0, "被强平后现金必然少于本金");
    }

    // ---------------- P1-1 部分强平（2026-10-23） ----------------

    /// 造"跨档位"逐符号档位：≤1000 名义 0.4%，超出部分 20%（跨档位才可能自愈，见 crypto 侧推导）。
    fn edge_tiers() -> Vec<crypto::MaintenanceTier> {
        vec![
            crypto::MaintenanceTier {
                notional_cap: 1_000.0,
                maintenance_rate: 0.004,
                cumulative_maintenance_amount: 0.0,
            },
            crypto::MaintenanceTier {
                notional_cap: 1e12,
                maintenance_rate: 0.20,
                cumulative_maintenance_amount: 0.0,
            },
        ]
    }

    /// 部分强平：仓位**部分保留**、清算费只按减掉的名义额收、流水带 partial 标记。
    /// **判据能变红**：把 `Cure` 分支改成整笔 `liquidate` ⇒ 本用例红（仓位数变 0）。
    #[test]
    fn partial_liquidation_keeps_remaining_position_and_charges_fee_on_reduced_notional() {
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.0;
        pf.liquidation_fee_rate = 0.0125;
        pf.tiers_by_symbol.insert("BTCUSDT".into(), edge_tiers());
        // 12 个 × 100 = 1200 名义（跨档）⇒ mm = 0.004×1000 + 0.20×200 = 44
        // 100x ⇒ 保证金 12；判定价 99.5 ⇒ 权益 = 12×0.5 = 6 < 44 ⇒ 在强平区
        pf.open("BTCUSDT", 1, 100.0, 12.0, "t0", Some(100.0))
            .unwrap();
        assert!(pf.check_liquidation("BTCUSDT", 99.5).unwrap());
        let out = pf
            .liquidate_with_partial("BTCUSDT", 99.5, "t1", 0.05)
            .expect("应有持仓")
            .expect("部分强平应成功");
        let tr = match out {
            LiqOutcome::Partial(v) => v,
            other => panic!("应走部分减仓，得到 {}", other.trade()),
        };
        let reduce_size = tr["size"].as_f64().unwrap();
        assert!(tr.get("partial").is_some(), "流水必须带 partial 标记：{tr}");
        assert!(
            reduce_size > 0.0 && reduce_size < 12.0,
            "应只减一部分（实际 {reduce_size}）"
        );
        let left = pf.positions.get("BTCUSDT").expect("剩余仓位必须还在");
        assert!((left.size - (12.0 - reduce_size)).abs() < 1e-6);
        // 清算费 = 减仓量 × 判定价 × 费率（**不是**整笔名义额）
        let fee = tr["liquidation_fee"].as_f64().unwrap();
        let want_fee = reduce_size * 99.5 * 0.0125;
        assert!(
            (fee - want_fee).abs() < 1e-3,
            "清算费应按已减名义额收：got={fee} want={want_fee}"
        );
        // 减仓后应脱离强平区
        assert!(!pf.check_liquidation("BTCUSDT", 99.5).unwrap());
        // 强平账本记的是 partial_liquidation，且带剩余仓位
        let liq = pf.liquidations.last().unwrap();
        assert_eq!(liq["action"], "partial_liquidation");
        assert!(liq["remaining_size"].as_f64().unwrap() > 0.0);
    }

    /// 平档位（简化表）：**减仓无法自愈** ⇒ `NotCurable`（整笔了结，且单独一类）。
    /// 把 NoCure 悄悄当成 partial ⇒ 本用例红。
    #[test]
    fn partial_liquidation_reports_not_curable_on_flat_tiers() {
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.0;
        pf.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(10.0))
            .unwrap();
        let out = pf
            .liquidate_with_partial("BTCUSDT", 54_200.0, "t1", 0.05)
            .expect("应有持仓")
            .expect("应成功");
        assert!(
            matches!(out, LiqOutcome::NotCurable(_)),
            "平档位下无法自愈，必须是 NotCurable：{}",
            out.trade()
        );
        assert!(pf.positions.get("BTCUSDT").is_none(), "该分支必须整笔了结");
    }

    /// 破产仓（跌破维持保证金且权益 ≤ 0）⇒ `Full`（整笔了结，不扣清算费）。
    #[test]
    fn partial_liquidation_falls_back_to_full_close_when_bankrupt() {
        let mut pf = PfCrypto::new(100_000.0);
        pf.slippage = 0.0;
        pf.open("BTCUSDT", 1, 60_000.0, 1.0, "t0", Some(10.0))
            .unwrap();
        // 跌 30% ⇒ 单位权益 = 0.1 − 0.3 < 0
        let out = pf
            .liquidate_with_partial("BTCUSDT", 42_000.0, "t1", 0.05)
            .expect("应有持仓")
            .expect("应成功");
        assert!(matches!(out, LiqOutcome::Full(_)), "破产仓走 Full 分支");
        assert!(pf.positions.get("BTCUSDT").is_none(), "破产仓必须全平");
        assert!(
            out.trade().get("partial").is_none(),
            "全平流水不该带 partial 标记：{}",
            out.trade()
        );
    }

    /// 逐符号强平费率优先于全局缺省（P0-1 的回落链）；未覆盖符号落回全局值。
    #[test]
    fn liq_fee_rate_for_prefers_per_symbol_then_global() {
        let mut pf = PfCrypto::new(100_000.0);
        pf.liquidation_fee_rate = 0.01;
        pf.liq_fee_by_symbol.insert("BTCUSDT".into(), 0.0125);
        assert!((pf.liq_fee_rate_for("BTCUSDT") - 0.0125).abs() < 1e-12);
        assert!((pf.liq_fee_rate_for("OTHERUSDT") - 0.01).abs() < 1e-12);
    }
}
