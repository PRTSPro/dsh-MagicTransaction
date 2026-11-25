//! 订单类型与成交价模型（契约 v10，2026-11-25）—— 对齐币安 USDⓈ-M 永续。
//!
//! ## 为什么要有这个模块
//!
//! 改动前加密引擎**只有市价单**：成交价三选一（`exec_open` / `exec_close`），
//! 平仓费率只有全局 `--exit-fill` 三档；`crypto.rs:185-186` 自陈"挂单必成交，
//! 要建模没成交……属独立议题，尚未实现"。于是：
//!
//! * **限价单**根本表达不了 —— 策略想说"跌到 90 才买"，只能写 `stop_px` 那类价位单，
//!   而那是**出场**专用（只对开/加仓挂价位、按腿价位原价成交）；
//! * **条件单**只有"价位触发即成交"一种，且触发后**不吃滑点、不处理跳空**
//!   ⇒ 剧烈波动时**低估**成交价的恶化（真实交易所是市价吃单）。
//!
//! 本模块把"订单 → 成交"这一段做成**纯函数 + 状态机**，供引擎逐 bar 调用：
//! 引擎只管"哪根 bar、什么方向、O/H/L 是多少"，成交价与费率类由这里给。
//!
//! ## 币安口径（逐条对得上，链接见 `.agents\docs\策略层契约.md` §13）
//!
//! | 类型 | 触发/成交规则 |
//! |:--|:--|
//! | `LIMIT` | 挂进订单簿；价格触及限价或更优才成交，**通常算 maker** |
//! | `MARKET` | 立即按对手价成交（taker） |
//! | `STOP` / `STOP_MARKET` | BUY：价 **≥** 触发价触发；SELL：价 **≤** 触发价触发 |
//! | `TAKE_PROFIT` / `TAKE_PROFIT_MARKET` | 镜像：BUY 价 **≤** 触发、SELL 价 **≥** 触发 |
//! | 触发后 | `*_MARKET` ⇒ **市价立即成交**（可能远差于触发价）；`STOP`/`TAKE_PROFIT` ⇒ 挂**限价单**（触发价 ≠ 限价，限价不利就永不成交） |
//! | `timeInForce` | GTC / IOC / FOK / GTX（默认 GTC）；**只作用于限价腿** |
//!
//! 触发方向的推导依据：币安 FAQ 的两个范例（BUY 触发价低于现价 ⇒ 止盈单；
//! SELL 触发价低于现价 ⇒ 止损单），见文档 §13。
//!
//! ## 口径边界（**明确不建模**，别当成已支持）
//!
//! 1. **标记价触发**（`workingType=MARK_PRICE`）：K 线里没有标记价序列 ⇒ 本模块只支持
//!    `CONTRACT_PRICE`。实盘侧保护单用的是 `MARK_PRICE`，这是**已知口径差异**。
//! 2. `TRAILING_STOP_MARKET`：需要"下单后极值"状态机，本轮不做。
//! 3. `GTD`：需要墙钟日期（`goodTillDate`），引擎是 bar 时间；GTC 的"1 年后自动撤"
//!    也远长于任何回测窗口 ⇒ 均未建模。
//! 4. **部分成交/排队位置**：本引擎一次成交全部数量 ⇒ `IOC` 与 `FOK` **同效**
//!    （都是"要么全成、要么撤"）。
//!
//! ## 与价位账本（`stop_px`/`tp_px`）的分工
//!
//! 价位账本 = **仓位挂着的**触发单（等价 `STOP_MARKET`/`TAKE_PROFIT_MARKET` +
//! `closePosition=true`，交易所侧"平仓后自动取消"）；本模块 = **决策行自带**的订单
//! （等价 `New Order` / `New Algo Order`）。两者不重叠，价位账本的口径**本轮不改**
//! （改默认会动所有历史读数）。

/// 订单类型（币安 `type` 字段的**已建模子集**）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OrderType {
    /// 市价（= 缺省行为，成交价由引擎按 `fill_mode` 取 `exec_open`/`exec_close`）
    Market,
    /// 限价（挂进簿，触及即按限价成交）
    Limit,
    /// 止损市价（触发后**市价**成交）
    StopMarket,
    /// 止盈市价（触发方向与 `StopMarket` 镜像）
    TakeProfitMarket,
    /// 止损限价（触发后挂**限价**单）
    Stop,
    /// 止盈限价
    TakeProfit,
}

impl OrderType {
    /// 解析（大小写不敏感；同时接受 `stop_market` / `stop-market` 两种写法）。
    pub fn parse(s: &str) -> Result<Self, String> {
        let k = s.trim().to_ascii_uppercase().replace('-', "_");
        Ok(match k.as_str() {
            "MARKET" => OrderType::Market,
            "LIMIT" => OrderType::Limit,
            "STOP_MARKET" => OrderType::StopMarket,
            "TAKE_PROFIT_MARKET" => OrderType::TakeProfitMarket,
            "STOP" => OrderType::Stop,
            "TAKE_PROFIT" => OrderType::TakeProfit,
            other => {
                return Err(format!(
                    "bad_args: order_type 只认 MARKET / LIMIT / STOP_MARKET / TAKE_PROFIT_MARKET \
                     / STOP / TAKE_PROFIT（对齐币安 New Order 与 New Algo Order 的已建模子集），\
                     得到 {other:?}。TRAILING_STOP_MARKET 未建模（需要下单后极值状态机）"
                ));
            }
        })
    }

    pub fn as_str(self) -> &'static str {
        match self {
            OrderType::Market => "market",
            OrderType::Limit => "limit",
            OrderType::StopMarket => "stop_market",
            OrderType::TakeProfitMarket => "take_profit_market",
            OrderType::Stop => "stop",
            OrderType::TakeProfit => "take_profit",
        }
    }

    /// 是否市价（成交价由引擎按 `fill_mode` 决定）
    pub fn is_market(self) -> bool {
        matches!(self, OrderType::Market)
    }

    /// 是否需要**限价**列
    pub fn needs_limit_px(self) -> bool {
        matches!(
            self,
            OrderType::Limit | OrderType::Stop | OrderType::TakeProfit
        )
    }

    /// 是否需要**触发价**列
    pub fn needs_trigger_px(self) -> bool {
        matches!(
            self,
            OrderType::StopMarket
                | OrderType::TakeProfitMarket
                | OrderType::Stop
                | OrderType::TakeProfit
        )
    }

    /// 是否条件单（触发后才动作）
    pub fn is_conditional(self) -> bool {
        !matches!(self, OrderType::Market | OrderType::Limit)
    }

    /// 触发后是否**市价**成交（`STOP_MARKET` / `TAKE_PROFIT_MARKET`）
    pub fn fills_market_after_trigger(self) -> bool {
        matches!(self, OrderType::StopMarket | OrderType::TakeProfitMarket)
    }
}

/// `timeInForce`（币安四档；`GTD` 未建模）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TimeInForce {
    /// 成交为止（缺省；币安的"1 年后自动撤"远长于回测窗口 ⇒ 不建模）
    Gtc,
    /// 立即成交，余量即撤
    Ioc,
    /// 不全成交即撤（本引擎无部分成交 ⇒ 与 [`TimeInForce::Ioc`] 同效）
    Fok,
    /// Good Till Crossing：只做 maker，会成交就撤
    Gtx,
}

impl TimeInForce {
    pub fn parse(s: &str) -> Result<Self, String> {
        match s.trim().to_ascii_uppercase().as_str() {
            "GTC" => Ok(TimeInForce::Gtc),
            "IOC" => Ok(TimeInForce::Ioc),
            "FOK" => Ok(TimeInForce::Fok),
            "GTX" => Ok(TimeInForce::Gtx),
            other => Err(format!(
                "bad_args: tif 只认 GTC / IOC / FOK / GTX（币安 New Algo Order 的四档），得到 {other:?}。\
                 GTD 需要墙钟日期（goodTillDate），引擎是 bar 时间 ⇒ 未建模"
            )),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            TimeInForce::Gtc => "gtc",
            TimeInForce::Ioc => "ioc",
            TimeInForce::Fok => "fok",
            TimeInForce::Gtx => "gtx",
        }
    }

    /// 挂单等待期间是否允许继续挂着（IOC/FOK 未成交即撤）
    pub fn rests_when_unfilled(self) -> bool {
        matches!(self, TimeInForce::Gtc | TimeInForce::Gtx)
    }
}

/// **成交类别** —— 决定费率与是否吃滑点（币安：maker 挂单 / taker 吃单）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FillClass {
    /// 吃单：taker 费率 + **吃滑点**
    Taker,
    /// 挂单：maker 费率 + **不吃滑点**（成交价就是自己的限价）
    Maker,
}

impl FillClass {
    pub fn as_str(self) -> &'static str {
        match self {
            FillClass::Taker => "taker",
            FillClass::Maker => "maker",
        }
    }

    /// 是否吃单（taker 费率 + 吃滑点）
    pub fn is_taker(self) -> bool {
        matches!(self, FillClass::Taker)
    }
}

/// 一张订单的**静态规格**（由决策列解析而来；不含方向与状态）。
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct OrderSpec {
    pub ty: OrderType,
    /// 限价（`Limit`/`Stop`/`TakeProfit` 必需）
    pub limit_px: Option<f64>,
    /// 触发价（条件单必需）
    pub trigger_px: Option<f64>,
    pub tif: TimeInForce,
}

/// 「正且有限」判据（NaN/±∞/非正 一律不合格 —— 与 `PfCrypto` 同一条 fail-closed 规矩）
#[inline]
fn is_pos_finite(x: f64) -> bool {
    x.is_finite() && x > 0.0
}

impl OrderSpec {
    /// 市价规格（缺省行为）
    pub fn market() -> Self {
        OrderSpec {
            ty: OrderType::Market,
            limit_px: None,
            trigger_px: None,
            tif: TimeInForce::Gtc,
        }
    }

    /// 构造 + **结构校验**（fail-closed：多给/少给价格列一律报错，不静默忽略）。
    pub fn new(
        ty: OrderType,
        limit_px: Option<f64>,
        trigger_px: Option<f64>,
        tif: TimeInForce,
    ) -> Result<Self, String> {
        if let Some(v) = limit_px
            && !is_pos_finite(v)
        {
            return Err(format!(
                "bad_args: limit_px 须为正的有限数（否则成交价/保证金会被算成 0 或负），实际 {v}"
            ));
        }
        if let Some(v) = trigger_px
            && !is_pos_finite(v)
        {
            return Err(format!("bad_args: trigger_px 须为正的有限数，实际 {v}"));
        }
        if ty.needs_limit_px() && limit_px.is_none() {
            return Err(format!(
                "bad_args: order_type={} 需要 limit_px（币安 LIMIT/STOP/TAKE_PROFIT 的 price 是必填）",
                ty.as_str()
            ));
        }
        if !ty.needs_limit_px() && limit_px.is_some() {
            return Err(format!(
                "bad_args: order_type={} 不接受 limit_px（币安 MARKET/STOP_MARKET/TAKE_PROFIT_MARKET \
                 没有 price 参数）—— 拒绝静默忽略",
                ty.as_str()
            ));
        }
        if ty.needs_trigger_px() && trigger_px.is_none() {
            return Err(format!(
                "bad_args: order_type={} 需要 trigger_px（币安条件单的 stopPrice/triggerPrice 是必填）",
                ty.as_str()
            ));
        }
        if !ty.needs_trigger_px() && trigger_px.is_some() {
            return Err(format!(
                "bad_args: order_type={} 不接受 trigger_px（只有条件单有触发价）—— 拒绝静默忽略",
                ty.as_str()
            ));
        }
        Ok(OrderSpec {
            ty,
            limit_px,
            trigger_px,
            tif,
        })
    }

    /// 该订单是否是"条件单/限价单"（即：**不走**引擎的 `fill_mode` 成交价）
    pub fn uses_order_book(self) -> bool {
        !self.ty.is_market()
    }
}

/// 挂单状态（跨 bar 存续）
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum WorkingState {
    /// 条件单：已挂出、**等触发**
    WaitingTrigger,
    /// 限价腿：已挂进簿、等成交（`Limit` 从第一根就处于本态）
    RestingLimit,
}

impl WorkingState {
    pub fn as_str(self) -> &'static str {
        match self {
            WorkingState::WaitingTrigger => "waiting_trigger",
            WorkingState::RestingLimit => "resting_limit",
        }
    }
}

/// 撤单原因（进 `rejects`，**不静默**）
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CancelReason {
    /// `GTX`（post-only）会成交 ⇒ 撤（币安：Good Till Crossing）
    WouldCrossPostOnly,
    /// `IOC`/`FOK` 未能在当根成交 ⇒ 撤
    NotImmediatelyFilled,
}

impl CancelReason {
    /// **机器读的短码**（进产物 `orders.cancel_by_reason` 的键）—— 与 `as_str` 分开：
    /// 短码是稳定契约（消费侧可断言），长文案只给人看、可改。
    pub fn code(self) -> &'static str {
        match self {
            CancelReason::WouldCrossPostOnly => "would_cross_post_only",
            CancelReason::NotImmediatelyFilled => "not_immediately_filled",
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            CancelReason::WouldCrossPostOnly => {
                "GTX（post-only）在本根会成交 ⇒ 撤单（币安 Good Till Crossing 语义）"
            }
            CancelReason::NotImmediatelyFilled => {
                "IOC/FOK 未能在成交 bar 内成交 ⇒ 撤单（本引擎无部分成交 ⇒ IOC 与 FOK 同效）"
            }
        }
    }
}

/// 一根 bar 的撮合结果
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Match {
    /// 成交：`px` 为成交价（**已含触发/挂单语义**，未含滑点），`class` 为费率类
    Filled { px: f64, class: FillClass },
    /// 未成交：继续挂着（`state` = 下一根 bar 的状态）
    Working(WorkingState),
    /// 撤单（进 `rejects`）
    Cancelled(CancelReason),
}

/// 限价在本根 bar 内是否可成交（buy: `L ≤ limit`；sell: `H ≥ limit`）
#[inline]
fn limit_touch(is_buy: bool, high: f64, low: f64, limit: f64) -> bool {
    if is_buy { low <= limit } else { high >= limit }
}

/// 触发方向：`true` = 价格**上穿**触发价才触发。
///
/// STOP 族顺突破方向（BUY 涨过触发、SELL 跌过触发）；TAKE_PROFIT 族**镜像**
/// （BUY 跌过触发、SELL 涨过触发）—— 依据见模块文档（币安 FAQ 的两个范例反推）。
#[inline]
pub fn trigger_up(ty: OrderType, is_buy: bool) -> bool {
    let stop_family = matches!(ty, OrderType::StopMarket | OrderType::Stop);
    if stop_family { is_buy } else { !is_buy }
}

/// 触发价在本根 bar 内是否被穿过。
#[inline]
pub fn trigger_hit(ty: OrderType, is_buy: bool, high: f64, low: f64, trigger: f64) -> bool {
    if trigger_up(ty, is_buy) {
        high >= trigger
    } else {
        low <= trigger
    }
}

/// 触发后的**参考成交价**（触发瞬间市场所在价）。
///
/// 口径 = **跳空感知**：开盘已沿触发方向穿过触发价 ⇒ 成交在**开盘价**（跳空成交，
/// 可能远差于触发价）；否则在触发价附近成交 ⇒ 取**触发价**。
/// 形式化：上穿型取 `max(open, trigger)`、下穿型取 `min(open, trigger)`。
#[inline]
pub fn trigger_market_px(up: bool, open: f64, trigger: f64) -> f64 {
    if up {
        open.max(trigger)
    } else {
        open.min(trigger)
    }
}

/// **限价腿**（`Limit`，或条件单触发后转成的限价单）在本根 bar 的撮合。
///
/// `reference` = 该限价腿"进入市场"那一刻的参考价：
/// * 普通限价单 = 本根开盘价（下单即入簿）；
/// * 条件单触发后的限价腿 = [`trigger_market_px`]（触发瞬间的价）。
///
/// 判据：参考价已经**优于/等于**限价 ⇒ 该限价单可立即成交（吃单，成交价 = 参考价，
/// 因为对手价就是参考价）；否则只能在簿内等别人穿过来（maker，成交价 = 自己的限价）。
fn match_limit_leg(spec: &OrderSpec, is_buy: bool, reference: f64, h: f64, l: f64) -> Match {
    let limit = spec.limit_px.unwrap_or(f64::NAN);
    // 参考价对买家是否已 ≤ 限价（可立即成交）／对卖家是否已 ≥ 限价
    let marketable = if is_buy {
        reference <= limit
    } else {
        reference >= limit
    };
    if marketable {
        // 可立即成交 ⇒ 只能吃单（币安：穿价挂单会立刻按对手价成交）
        if spec.tif == TimeInForce::Gtx {
            return Match::Cancelled(CancelReason::WouldCrossPostOnly);
        }
        return Match::Filled {
            px: reference,
            class: FillClass::Taker,
        };
    }
    if limit_touch(is_buy, h, l, limit) {
        // 簿内触及 ⇒ 按**自己的限价**成交（maker）
        return Match::Filled {
            px: limit,
            class: FillClass::Maker,
        };
    }
    if spec.tif.rests_when_unfilled() {
        Match::Working(WorkingState::RestingLimit)
    } else {
        Match::Cancelled(CancelReason::NotImmediatelyFilled)
    }
}

/// **激活根**（决策的成交 bar）的撮合。
///
/// `o/h/l` 必须是**撮合视图价**（`Bar::exec_open` 等），不是信号视图价。
pub fn match_activation(spec: &OrderSpec, is_buy: bool, o: f64, h: f64, l: f64) -> Match {
    match spec.ty {
        // 市价：引擎按 `fill_mode` 取价，本函数只给"吃单"这一结论
        OrderType::Market => Match::Filled {
            px: o,
            class: FillClass::Taker,
        },
        OrderType::Limit => match_limit_leg(spec, is_buy, o, h, l),
        OrderType::StopMarket | OrderType::TakeProfitMarket => {
            let trigger = spec.trigger_px.unwrap_or(f64::NAN);
            if trigger_hit(spec.ty, is_buy, h, l, trigger) {
                Match::Filled {
                    px: trigger_market_px(trigger_up(spec.ty, is_buy), o, trigger),
                    class: FillClass::Taker,
                }
            } else {
                // 条件单在交易所侧**挂着等触发**（tif 只作用于触发后的限价腿 ⇒ 这里与 tif 无关）
                Match::Working(WorkingState::WaitingTrigger)
            }
        }
        OrderType::Stop | OrderType::TakeProfit => {
            let trigger = spec.trigger_px.unwrap_or(f64::NAN);
            if trigger_hit(spec.ty, is_buy, h, l, trigger) {
                let reference = trigger_market_px(trigger_up(spec.ty, is_buy), o, trigger);
                match_limit_leg(spec, is_buy, reference, h, l)
            } else {
                Match::Working(WorkingState::WaitingTrigger)
            }
        }
    }
}

/// **后续 bar**（挂单存续期间）的撮合。
pub fn match_working(
    spec: &OrderSpec,
    state: WorkingState,
    is_buy: bool,
    o: f64,
    h: f64,
    l: f64,
) -> Match {
    match state {
        WorkingState::WaitingTrigger => {
            let trigger = spec.trigger_px.unwrap_or(f64::NAN);
            if !trigger_hit(spec.ty, is_buy, h, l, trigger) {
                return Match::Working(WorkingState::WaitingTrigger);
            }
            if spec.ty.fills_market_after_trigger() {
                Match::Filled {
                    px: trigger_market_px(trigger_up(spec.ty, is_buy), o, trigger),
                    class: FillClass::Taker,
                }
            } else {
                let reference = trigger_market_px(trigger_up(spec.ty, is_buy), o, trigger);
                match_limit_leg(spec, is_buy, reference, h, l)
            }
        }
        WorkingState::RestingLimit => {
            // 🔴 挂单**已在簿内**：即使本根跳空穿过限价，也按**自己的限价**成交（maker）——
            //    这不是"更差价"的 bug，而是挂单的本来语义（止损限价单在跳空里正是这样成交的）。
            let limit = spec.limit_px.unwrap_or(f64::NAN);
            if limit_touch(is_buy, h, l, limit) {
                Match::Filled {
                    px: limit,
                    class: FillClass::Maker,
                }
            } else {
                Match::Working(WorkingState::RestingLimit)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn limit(px: f64, tif: TimeInForce) -> OrderSpec {
        OrderSpec::new(OrderType::Limit, Some(px), None, tif).unwrap()
    }

    fn stop_market(px: f64) -> OrderSpec {
        OrderSpec::new(OrderType::StopMarket, None, Some(px), TimeInForce::Gtc).unwrap()
    }

    fn tp_market(px: f64) -> OrderSpec {
        OrderSpec::new(
            OrderType::TakeProfitMarket,
            None,
            Some(px),
            TimeInForce::Gtc,
        )
        .unwrap()
    }

    // ---------------- 解析与结构校验 ----------------

    #[test]
    fn parse_accepts_binance_type_names() {
        for (s, want) in [
            ("MARKET", OrderType::Market),
            ("limit", OrderType::Limit),
            ("Stop_Market", OrderType::StopMarket),
            ("stop-market", OrderType::StopMarket),
            ("TAKE_PROFIT_MARKET", OrderType::TakeProfitMarket),
            ("STOP", OrderType::Stop),
            ("take_profit", OrderType::TakeProfit),
        ] {
            assert_eq!(OrderType::parse(s).unwrap(), want, "解析 {s}");
        }
        let e = OrderType::parse("TRAILING_STOP_MARKET").unwrap_err();
        assert!(e.starts_with("bad_args:"), "未建模类型必须 bad_args: {e}");
        assert!(e.contains("TRAILING_STOP_MARKET"));
    }

    #[test]
    fn parse_tif_four_levels_and_rejects_gtd() {
        assert_eq!(TimeInForce::parse("gtc").unwrap(), TimeInForce::Gtc);
        assert_eq!(TimeInForce::parse("IOC").unwrap(), TimeInForce::Ioc);
        assert_eq!(TimeInForce::parse("Fok").unwrap(), TimeInForce::Fok);
        assert_eq!(TimeInForce::parse("GTX").unwrap(), TimeInForce::Gtx);
        let e = TimeInForce::parse("GTD").unwrap_err();
        assert!(e.starts_with("bad_args:") && e.contains("GTD"), "{e}");
    }

    #[test]
    fn spec_rejects_missing_and_extra_price_columns() {
        // limit 缺 limit_px
        let e = OrderSpec::new(OrderType::Limit, None, None, TimeInForce::Gtc).unwrap_err();
        assert!(e.contains("需要 limit_px"), "{e}");
        // stop 缺 trigger_px
        let e = OrderSpec::new(OrderType::Stop, Some(1.0), None, TimeInForce::Gtc).unwrap_err();
        assert!(e.contains("需要 trigger_px"), "{e}");
        // 市价带 limit_px（装饰列 ⇒ 拒）
        let e = OrderSpec::new(OrderType::Market, Some(1.0), None, TimeInForce::Gtc).unwrap_err();
        assert!(e.contains("不接受 limit_px"), "{e}");
        // 限价带 trigger_px（装饰列 ⇒ 拒）
        let e =
            OrderSpec::new(OrderType::Limit, Some(1.0), Some(1.0), TimeInForce::Gtc).unwrap_err();
        assert!(e.contains("不接受 trigger_px"), "{e}");
        // 非正/非有限价
        let e = OrderSpec::new(OrderType::Limit, Some(0.0), None, TimeInForce::Gtc).unwrap_err();
        assert!(e.contains("limit_px 须为正"), "{e}");
        let e = OrderSpec::new(
            OrderType::StopMarket,
            None,
            Some(f64::NAN),
            TimeInForce::Gtc,
        )
        .unwrap_err();
        assert!(e.contains("trigger_px 须为正"), "{e}");
    }

    // ---------------- 限价单 ----------------

    #[test]
    fn limit_buy_crossing_open_fills_at_open_as_taker() {
        // 决策说"跌到 100 才买"，但成交 bar 一开盘就在 98（已经穿价）⇒ 吃单 @98
        let m = match_activation(&limit(100.0, TimeInForce::Gtc), true, 98.0, 99.0, 97.0);
        assert_eq!(
            m,
            Match::Filled {
                px: 98.0,
                class: FillClass::Taker
            }
        );
    }

    #[test]
    fn limit_buy_touch_inside_bar_fills_at_limit_as_maker() {
        // 开 105，最低 99 触及 100 ⇒ 挂单成交 @100（maker，不吃滑点）
        let m = match_activation(&limit(100.0, TimeInForce::Gtc), true, 105.0, 106.0, 99.0);
        assert_eq!(
            m,
            Match::Filled {
                px: 100.0,
                class: FillClass::Maker
            }
        );
    }

    #[test]
    fn limit_sell_mirror() {
        // 卖：开 105（已高于限价 100 ⇒ 可立即成交）⇒ 吃单 @105
        let m = match_activation(&limit(100.0, TimeInForce::Gtc), false, 105.0, 106.0, 104.0);
        assert_eq!(
            m,
            Match::Filled {
                px: 105.0,
                class: FillClass::Taker
            }
        );
        // 卖：开 95（低于限价 ⇒ 挂在上方等价格上来），最高 101 触及 ⇒ @100 maker
        let m = match_activation(&limit(100.0, TimeInForce::Gtc), false, 95.0, 101.0, 94.0);
        assert_eq!(
            m,
            Match::Filled {
                px: 100.0,
                class: FillClass::Maker
            }
        );
    }

    #[test]
    fn limit_not_touched_rests_or_cancels_by_tif() {
        let spec = limit(90.0, TimeInForce::Gtc);
        assert_eq!(
            match_activation(&spec, true, 100.0, 101.0, 95.0),
            Match::Working(WorkingState::RestingLimit)
        );
        let spec = limit(90.0, TimeInForce::Ioc);
        assert_eq!(
            match_activation(&spec, true, 100.0, 101.0, 95.0),
            Match::Cancelled(CancelReason::NotImmediatelyFilled)
        );
        let spec = limit(90.0, TimeInForce::Fok);
        assert_eq!(
            match_activation(&spec, true, 100.0, 101.0, 95.0),
            Match::Cancelled(CancelReason::NotImmediatelyFilled)
        );
    }

    #[test]
    fn gtx_cancels_when_it_would_cross_but_fills_as_maker_otherwise() {
        // 会成交 ⇒ 撤（post-only）
        assert_eq!(
            match_activation(&limit(100.0, TimeInForce::Gtx), true, 98.0, 99.0, 97.0),
            Match::Cancelled(CancelReason::WouldCrossPostOnly)
        );
        // 簿内触及（未越价）⇒ 仍是 maker 成交
        assert_eq!(
            match_activation(&limit(100.0, TimeInForce::Gtx), true, 105.0, 106.0, 99.0),
            Match::Filled {
                px: 100.0,
                class: FillClass::Maker
            }
        );
    }

    // ---------------- 条件单 ----------------

    #[test]
    fn stop_market_sell_triggers_on_low_and_fills_gap_aware() {
        let spec = stop_market(90.0);
        // 未触发
        assert_eq!(
            match_activation(&spec, false, 100.0, 101.0, 95.0),
            Match::Working(WorkingState::WaitingTrigger)
        );
        // 盘内触发：开 100、最低 88 ⇒ 成交 @90（触发价；跳空不深）
        assert_eq!(
            match_activation(&spec, false, 100.0, 101.0, 88.0),
            Match::Filled {
                px: 90.0,
                class: FillClass::Taker
            }
        );
        // 跳空触发：开 85（已低于触发价 90）⇒ 成交 @85（更差）
        assert_eq!(
            match_activation(&spec, false, 85.0, 86.0, 84.0),
            Match::Filled {
                px: 85.0,
                class: FillClass::Taker
            }
        );
    }

    #[test]
    fn stop_market_buy_triggers_on_high() {
        let spec = stop_market(110.0);
        assert_eq!(
            match_activation(&spec, true, 100.0, 109.0, 99.0),
            Match::Working(WorkingState::WaitingTrigger)
        );
        assert_eq!(
            match_activation(&spec, true, 100.0, 112.0, 99.0),
            Match::Filled {
                px: 110.0,
                class: FillClass::Taker
            }
        );
        // 跳空高开 115 ⇒ 成交 @115（更差）
        assert_eq!(
            match_activation(&spec, true, 115.0, 116.0, 114.0),
            Match::Filled {
                px: 115.0,
                class: FillClass::Taker
            }
        );
    }

    #[test]
    fn take_profit_is_mirror_of_stop() {
        // 止盈卖（多单出场）：价**涨过**触发价才触发
        let spec = tp_market(110.0);
        assert_eq!(
            match_activation(&spec, false, 100.0, 109.0, 99.0),
            Match::Working(WorkingState::WaitingTrigger)
        );
        // 盘内触发 ⇒ @110；跳空高开 115 ⇒ @115（对卖更有利，取 open）
        assert_eq!(
            match_activation(&spec, false, 100.0, 112.0, 99.0),
            Match::Filled {
                px: 110.0,
                class: FillClass::Taker
            }
        );
        assert_eq!(
            match_activation(&spec, false, 115.0, 116.0, 114.0),
            Match::Filled {
                px: 115.0,
                class: FillClass::Taker
            }
        );
        // 止盈买（空单出场）：价**跌过**触发价才触发
        let spec = tp_market(90.0);
        assert_eq!(
            match_activation(&spec, true, 100.0, 101.0, 95.0),
            Match::Working(WorkingState::WaitingTrigger)
        );
        assert_eq!(
            match_activation(&spec, true, 100.0, 101.0, 88.0),
            Match::Filled {
                px: 90.0,
                class: FillClass::Taker
            }
        );
        // 跳空低开 85 ⇒ 买得更便宜（对买有利，取 open）
        assert_eq!(
            match_activation(&spec, true, 85.0, 86.0, 84.0),
            Match::Filled {
                px: 85.0,
                class: FillClass::Taker
            }
        );
    }

    #[test]
    fn stop_limit_triggers_then_fills_as_limit() {
        // 触发 90、限价 89（低于触发价 ⇒ 触发瞬间就可成交）⇒ 吃单 @90（= 触发价，不是 89）
        let spec =
            OrderSpec::new(OrderType::Stop, Some(89.0), Some(90.0), TimeInForce::Gtc).unwrap();
        assert_eq!(
            match_activation(&spec, false, 100.0, 101.0, 88.0),
            Match::Filled {
                px: 90.0,
                class: FillClass::Taker
            }
        );
        // 触发 90、限价 95（**高于**触发价 ⇒ 要等价格弹回 95 才成交）：
        // 最高 96 触及 ⇒ maker @95
        let bounce =
            OrderSpec::new(OrderType::Stop, Some(95.0), Some(90.0), TimeInForce::Gtc).unwrap();
        assert_eq!(
            match_activation(&bounce, false, 100.0, 96.0, 89.0),
            Match::Filled {
                px: 95.0,
                class: FillClass::Maker
            }
        );
        // 同样要弹回 95，但最高只到 94 ⇒ 挂限价腿等下一根
        assert_eq!(
            match_activation(&bounce, false, 100.0, 94.0, 89.0),
            Match::Working(WorkingState::RestingLimit)
        );
        // 跳空低开 85（触发价 90 被跳空穿过）⇒ 参考价 85；限价 89 高于市场 ⇒
        // 买单方向不可成交（这是卖单，85 < 89 ⇒ 需要弹回 89）；最高 86 没弹到 ⇒ 挂着
        assert_eq!(
            match_activation(&spec, false, 85.0, 86.0, 84.0),
            Match::Working(WorkingState::RestingLimit)
        );
    }

    // ---------------- 挂单跨 bar ----------------

    #[test]
    fn resting_limit_fills_at_own_limit_even_in_gap() {
        let spec = limit(100.0, TimeInForce::Gtc);
        // 后续 bar 跳空低开 90（已穿过限价）⇒ 挂单按自己的限价 100 成交（maker）
        assert_eq!(
            match_working(&spec, WorkingState::RestingLimit, true, 90.0, 92.0, 88.0),
            Match::Filled {
                px: 100.0,
                class: FillClass::Maker
            }
        );
        // 没触及 ⇒ 继续挂着
        assert_eq!(
            match_working(&spec, WorkingState::RestingLimit, true, 105.0, 106.0, 101.0),
            Match::Working(WorkingState::RestingLimit)
        );
    }

    #[test]
    fn waiting_trigger_becomes_fill_or_limit_leg_later() {
        let sm = stop_market(90.0);
        assert_eq!(
            match_working(&sm, WorkingState::WaitingTrigger, false, 100.0, 101.0, 95.0),
            Match::Working(WorkingState::WaitingTrigger)
        );
        assert_eq!(
            match_working(&sm, WorkingState::WaitingTrigger, false, 100.0, 101.0, 89.0),
            Match::Filled {
                px: 90.0,
                class: FillClass::Taker
            }
        );
        // 触发 90、限价 89：盘内触发（低 89.5）⇒ 参考价 90 已 ≥ 限价 89 ⇒ 吃单 @90
        let sl = OrderSpec::new(OrderType::Stop, Some(89.0), Some(90.0), TimeInForce::Gtc).unwrap();
        assert_eq!(
            match_working(&sl, WorkingState::WaitingTrigger, false, 100.0, 101.0, 89.5),
            Match::Filled {
                px: 90.0,
                class: FillClass::Taker
            }
        );
        // 触发 90、限价 95（要弹回 95）：本根未触发 ⇒ 继续等
        let bounce =
            OrderSpec::new(OrderType::Stop, Some(95.0), Some(90.0), TimeInForce::Gtc).unwrap();
        assert_eq!(
            match_working(
                &bounce,
                WorkingState::WaitingTrigger,
                false,
                100.0,
                94.0,
                92.0
            ),
            Match::Working(WorkingState::WaitingTrigger)
        );
        // 触发后最高 96 弹到 95 ⇒ maker @95
        assert_eq!(
            match_working(
                &bounce,
                WorkingState::WaitingTrigger,
                false,
                100.0,
                96.0,
                89.0
            ),
            Match::Filled {
                px: 95.0,
                class: FillClass::Maker
            }
        );
    }

    #[test]
    fn market_spec_never_uses_order_book() {
        let m = match_activation(&OrderSpec::market(), true, 100.0, 101.0, 99.0);
        assert_eq!(
            m,
            Match::Filled {
                px: 100.0,
                class: FillClass::Taker
            }
        );
        assert!(!OrderSpec::market().uses_order_book());
        assert!(limit(1.0, TimeInForce::Gtc).uses_order_book());
    }
}
