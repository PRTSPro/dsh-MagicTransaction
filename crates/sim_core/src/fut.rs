//! 期货（国内商品 / 金融期货）口径层 —— 2026-10-13 新增（期货域 阶段 2）。
//!
//! 与 A 股 `rules.rs`、加密 `crypto.rs` **并列且互斥**：本模块不做任何 A 股/加密判定，
//! 那两者也不做期货判定。市场规则由调用方按**显式 market 开关**择一启用 ——
//! 禁止按数据源名/代码形态推断市场（参考实现曾因推断把纯 A 股篮子套上加密规则，
//! 回测成功但全错）。
//!
//! ## 口径来源（可逐条追溯，不是拍脑袋）
//!
//! 国内期货**没有**像加密域那样的开源参考实现可用；本模块的口径来自**交易所规则**，
//! 由 2026-10-13 的实测核实（证据：`工作区\期货域_20261013\_probe\C_交易所规则与静态参数.md`
//! 与 `E_开工细节\`，每条带来源 URL 与抓取日期）：
//!
//! | 口径 | 规则 | 实测锚点 |
//! |:--|:--|:--|
//! | 名义价值 | `价 × 合约乘数 × 手数` | `rb2701` 3095 × 10 = 30,950 |
//! | 保证金 | `名义 × 保证金率`，**按结算价逐日重估**（不是只按开仓价） | `rb2701` 3095×10×7% = **2166 元** |
//! | 手续费 | 按手（元/手）或按成交额（**万分之几**）；**开/平昨/平今三档** | 郑商所 SA 开仓 `1.00`=成交额万分之1；TA 平今 = **0** |
//! | 方向 | 多/空双向、**T+0**（当日可平） | — |
//! | 最小下单 | **整手**（1 手起，无小数） | — |
//! | 强平 | 权益 < 持仓所需保证金（国内"保证金不足"） | — |
//! | 年化 | **244** 交易日（与 A 股同，1m = 225+夜盘 ≈ 345 根/日） | — |
//!
//! ## 与其它两域的逐条差异（写在这里，免得消费方再猜）
//!
//! | 维度 | 期货（本模块） | 加密（crypto.rs） | A 股（rules/portfolio） |
//! |:--|:--|:--|:--|
//! | 方向 | 双向 + T+0 | 双向 + 7×24 | **禁止做空**、T+1 |
//! | 数量 | **整手（i64）** | 小数 6 位 | 100 股整手 |
//! | 保证金 | 名义 × 率（**率随品种/合约/日期变**） | 名义 / 杠杆 | 无（全额） |
//! | 费用 | 开/平昨/平今 **三档**，按手或按额 | maker/taker 两档 | 佣金+印花税+过户费 |
//! | 资金费 | 无 | 每 8h | 无 |
//! | 强平 | 权益 < 持仓保证金 | 维持保证金档位 | 无 |
//! | 滑点 | **按 tick 的整数倍**（最小变动价） | 按比例 | 按比例 |
//! | 年化 | 244 | 365 | 244 |
//!
//! ## 明确**不建模**的东西（V1，属已知缺口，消费方须在产物里回显）
//!
//! · 涨跌停/熔断（数据侧有 `fut_contract.limit_up/limit_down` 但引擎未用）
//! · 交割与最后交易日强制平仓（换月在**引擎侧**处理，不进口径层）
//! · 交易所每日结算价的官方算法（用当日最后一根 bar 的收盘/日线 `settle` 近似）
//! · 期货公司加收的保证金/手续费（调用方决定用交易所口径还是公司口径，并在产物回显）
//! · **平今手续费缺档时**（上期所参数文件不含该字段）用平昨档近似 —— 由
//!   [`close_fee_detail`] 返回 `approx=true`，**必须**被消费方记进 `unmodeled`。

use std::fmt;

/// 年化用的年交易日（国内期货与 A 股同为 244）
pub const BARS_PER_YEAR: u32 = 244;

/// 手续费收取方式（**单位不同，混读差 100 倍** —— 这是本域最容易出错的一处）
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FeeMode {
    /// 绝对值：**元/手**（郑商所 `绝对值`、大商所多数品种）
    ByLot,
    /// 比例值：成交额的**万分之几**（郑商所 `比例值`；`1.00` = 成交额 × 1e-4）
    ByAmountWan,
}

impl FeeMode {
    /// 从库里 `fut_variety.fee_mode` 的取值解析（未知即 `None` —— fail-closed，不猜）
    pub fn parse(s: &str) -> Option<FeeMode> {
        match s.trim() {
            "by_lot" => Some(FeeMode::ByLot),
            "by_amount" => Some(FeeMode::ByAmountWan),
            _ => None,
        }
    }
}

impl fmt::Display for FeeMode {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            FeeMode::ByLot => write!(f, "by_lot"),
            FeeMode::ByAmountWan => write!(f, "by_amount"),
        }
    }
}

/// 一个合约（或品种）的期货静态参数 —— 与会话无关，可跨标的复用。
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct FutSpec {
    /// 合约乘数（吨/手、元/点…）：一手名义 = 价 × 乘数
    pub multiplier: f64,
    /// 最小变动价位（滑点按它的整数倍走）
    pub price_tick: f64,
    /// 保证金率（**调用方决定**用交易所口径还是期货公司口径，产物里必须回显）
    pub margin_rate: f64,
    /// 开仓手续费（单位见 `fee_mode`）
    pub fee_open: f64,
    /// 平昨手续费（单位见 `fee_mode`）
    pub fee_close: f64,
    /// 平今手续费（单位见 `fee_mode`）；`None` = **缺档**（上期所参数文件不含该字段）
    pub fee_close_today: Option<f64>,
    /// 手续费单位
    pub fee_mode: FeeMode,
}

impl FutSpec {
    /// 构造（`fee_close_today = None` 表示缺档，见 [`close_fee_detail`]）
    pub fn new(
        multiplier: f64,
        price_tick: f64,
        margin_rate: f64,
        fee_open: f64,
        fee_close: f64,
        fee_close_today: Option<f64>,
        fee_mode: FeeMode,
    ) -> Self {
        FutSpec {
            multiplier,
            price_tick,
            margin_rate,
            fee_open,
            fee_close,
            fee_close_today,
            fee_mode,
        }
    }

    /// 参数是否可用（任一必填项非法 ⇒ 调用方必须 fail-closed 拒跑，不许按 0 糊过去）
    pub fn is_valid(&self) -> bool {
        self.multiplier > 0.0
            && self.price_tick > 0.0
            && self.margin_rate > 0.0
            && self.fee_open >= 0.0
            && self.fee_close >= 0.0
            && self.fee_close_today.is_none_or(|x| x >= 0.0)
    }
}

/// 一手名义价值 = `价 × 乘数 × 手数`
pub fn notional(price: f64, lots: i64, multiplier: f64) -> f64 {
    price * multiplier * (lots.max(0) as f64)
}

/// 所需保证金 = `名义 × 保证金率`（逐日按当日结算价重估时，`price` 传当日价）
pub fn margin_required(price: f64, lots: i64, spec: &FutSpec) -> f64 {
    notional(price, lots, spec.multiplier) * spec.margin_rate
}

/// 单档费率 → 金额。`rate` 的单位由 `spec.fee_mode` 决定：
/// · [`FeeMode::ByLot`] → `rate × 手数`
/// · [`FeeMode::ByAmountWan`] → `rate × 1e-4 × 名义`（万分之几）
pub fn fee_amount(rate: f64, price: f64, lots: i64, spec: &FutSpec) -> f64 {
    match spec.fee_mode {
        FeeMode::ByLot => rate * (lots.max(0) as f64),
        FeeMode::ByAmountWan => rate * 1e-4 * notional(price, lots, spec.multiplier),
    }
}

/// 开仓手续费
pub fn open_fee(price: f64, lots: i64, spec: &FutSpec) -> f64 {
    fee_amount(spec.fee_open, price, lots, spec)
}

/// 平仓手续费的明细：`(金额, 是否用了近似档)`
///
/// `is_today = true` 走**平今**档；缺档（`fee_close_today = None`，上期所）时
/// **退回平昨档并置 `approx = true`** —— 消费方必须把它记进 `unmodeled`，
/// 不许当成"已精确建模"（这是本域"成本假设决定结论"的入口之一：
/// 股指平今可达开仓费的 **1000%**，弱化为平昨口径会**低估一个量级**）。
pub fn close_fee_detail(price: f64, lots: i64, spec: &FutSpec, is_today: bool) -> (f64, bool) {
    match (is_today, spec.fee_close_today) {
        (true, Some(rate)) => (fee_amount(rate, price, lots, spec), false),
        (true, None) => (fee_amount(spec.fee_close, price, lots, spec), true),
        (false, _) => (fee_amount(spec.fee_close, price, lots, spec), false),
    }
}

/// 浮盈（多头 `dir = +1` / 空头 `dir = -1`）= `(mark - entry) × 乘数 × 手数 × dir`
pub fn unrealized(entry: f64, mark: f64, lots: i64, dir: i32, multiplier: f64) -> f64 {
    (mark - entry) * multiplier * (lots.max(0) as f64) * (dir.signum() as f64)
}

/// 已实现平仓盈亏（平掉的批次与开仓价比）
pub fn realized(entry: f64, exit: f64, lots: i64, dir: i32, multiplier: f64) -> f64 {
    unrealized(entry, exit, lots, dir, multiplier)
}

/// 滑点：**按 tick 的整数倍**加价（`dir = +1` 买入 → 加价；`dir = -1` 卖出 → 减价）
pub fn apply_slippage_ticks(price: f64, dir: i32, ticks: f64, tick: f64) -> f64 {
    price + (dir.signum() as f64) * ticks * tick
}

/// 强平判定：**权益 < 持仓所需保证金**（国内期货"保证金不足"）
pub fn is_margin_call(equity: f64, required_margin: f64) -> bool {
    equity < required_margin
}

/// 是否平今：以**开仓交易日**与**当前交易日**比较（交易日口径，不是自然日）
pub fn is_close_today(open_trading_day: &str, cur_trading_day: &str) -> bool {
    open_trading_day == cur_trading_day
}

/// 手数取整：**向下取整到整手**（不足一手 = 0，不四舍五入、不亏手上限）
pub fn round_lots(raw: f64) -> i64 {
    if !raw.is_finite() || raw <= 0.0 {
        0
    } else {
        raw.floor() as i64
    }
}

/// 由名义与保证金率反推可开手数（**不含滑点/费用**，只作上界）
pub fn max_lots_by_margin(cash: f64, price: f64, spec: &FutSpec) -> i64 {
    let one = margin_required(price, 1, spec);
    if one <= 0.0 || !one.is_finite() {
        0
    } else {
        round_lots(cash / one)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 7 个**交易所核实过**的品种参数（来源见模块头；抓取日 2026-10-13）
    fn spec_rb() -> FutSpec {
        // 上期所：乘数 10、tick 1、交易所保证金 7%；**平今缺档**
        FutSpec::new(10.0, 1.0, 0.07, 1.0, 1.0, None, FeeMode::ByAmountWan)
    }
    fn spec_ma() -> FutSpec {
        // 郑商所甲醇：乘数 10、tick 1、保证金 7%、开/平/平今 均为「成交额万分之 1」
        FutSpec::new(10.0, 1.0, 0.07, 1.0, 1.0, Some(1.0), FeeMode::ByAmountWan)
    }
    fn spec_fg() -> FutSpec {
        // 郑商所玻璃：乘数 20、保证金 9%、2 元/手（绝对值）
        FutSpec::new(20.0, 1.0, 0.09, 2.0, 2.0, Some(2.0), FeeMode::ByLot)
    }
    fn spec_ta() -> FutSpec {
        // 郑商所 PTA：乘数 5、tick 2、保证金 7%、开仓 3 元/手、**平今 0**
        FutSpec::new(5.0, 2.0, 0.07, 3.0, 3.0, Some(0.0), FeeMode::ByLot)
    }

    #[test]
    fn hand_anchor_margin_is_settlement_price_times_multiplier_times_rate() {
        // 子代理 C 用官方逐合约数据验算过的锚点：rb2701 结算价 3095 × 10 × 7% = **2166.5 元**
        // （C 的报告里写「2166 元」是取整；本测试钉精确值 —— 2166.0 曾被我误抄进两侧，
        //  被 Python 侧锚点自检抓出，属"两侧会同时错"的典型，故锚点必须来自外部证据）
        let m = margin_required(3095.0, 1, &spec_rb());
        assert!((m - 2166.5).abs() < 1e-9, "得 {m}");
        // 名义价值同时可核：3095 × 10 = 30,950
        assert!((notional(3095.0, 1, 10.0) - 30_950.0).abs() < 1e-9);
    }

    #[test]
    fn hand_anchor_fee_unit_is_wan_fen_zhi() {
        // 甲醇 3257 元/吨 × 10 吨 = 32,570 元名义；开仓费「万分之 1」= 3.257 元/手
        let f = open_fee(3257.0, 1, &spec_ma());
        assert!((f - 3.257).abs() < 1e-9, "得 {f}");
        // 混读单位（当成元/手）会差约 3 个数量级 —— 这就是 100 倍坑的同族
        assert!(f < 10.0, "若得 1.0 说明把「万分之几」当成了元/手");
    }

    #[test]
    fn hand_anchor_by_lot_and_close_today() {
        // 玻璃 2 元/手 × 3 手 = 6 元；PTA 平今 0 ⇒ 平今免费、平昨 3 元/手
        assert!((open_fee(859.0, 3, &spec_fg()) - 6.0).abs() < 1e-9);
        let (today, approx) = close_fee_detail(6592.0, 2, &spec_ta(), true);
        assert_eq!((today, approx), (0.0, false));
        let (prev, _) = close_fee_detail(6592.0, 2, &spec_ta(), false);
        assert!((prev - 6.0).abs() < 1e-9);
    }

    #[test]
    fn missing_close_today_is_flagged_not_silent() {
        // 上期所缺平今档 ⇒ 退回平昨并**必须**标 approx（消费方要记进 unmodeled）
        let (amt, approx) = close_fee_detail(3095.0, 1, &spec_rb(), true);
        assert!(approx, "缺档必须显式标记，不许静默近似");
        assert!(amt > 0.0);
    }

    #[test]
    fn pnl_direction_and_margin_call() {
        // 多头：价涨浮盈、价跌浮亏；空头反之
        assert!((unrealized(3000.0, 3100.0, 1, 1, 10.0) - 1000.0).abs() < 1e-9);
        assert!((unrealized(3000.0, 3100.0, 1, -1, 10.0) + 1000.0).abs() < 1e-9);
        // 强平线：权益 < 持仓保证金
        assert!(is_margin_call(1999.0, 2000.0));
        assert!(!is_margin_call(2000.0, 2000.0), "等于不算强平（严格小于）");
    }

    #[test]
    fn lots_are_integers_and_slippage_is_tick_based() {
        assert_eq!(round_lots(2.9), 2);
        assert_eq!(round_lots(0.9), 0);
        assert_eq!(round_lots(-3.0), 0);
        // 螺纹 tick = 1 元/吨：买 2 跳 = +2 元
        assert!((apply_slippage_ticks(3095.0, 1, 2.0, 1.0) - 3097.0).abs() < 1e-9);
        assert!((apply_slippage_ticks(3095.0, -1, 1.0, 1.0) - 3094.0).abs() < 1e-9);
    }

    #[test]
    fn close_today_is_by_trading_day_not_calendar_day() {
        // 夜盘 21:00 开的仓，其 trading_day 是**次日**；次日日盘平掉 ⇒ 仍是"今"仓（T+0 语义）
        assert!(is_close_today("20261009", "20261009"));
        assert!(!is_close_today("20261008", "20261009"));
    }

    #[test]
    fn bars_per_year_is_ashare_like_not_crypto() {
        assert_eq!(BARS_PER_YEAR, 244, "期货与 A 股同用 244（加密是 365）");
    }

    // ------------------------------------------------------------------
    // 跨语言对拍：金标由 `scripts\v2\质检\期货口径对拍.py`（Python 侧**独立实现**）
    // 生成，落实「口径在 Python，实现在 Rust，验证在 Python」。
    // 改本模块任一系数 → 本测试立刻红。
    // ------------------------------------------------------------------
    #[test]
    fn golden_matches_python_oracle() {
        let raw = include_str!("../tests/fut_golden.json");
        let g: serde_json::Value = serde_json::from_str(raw).expect("金标 JSON 解析失败");
        assert_eq!(g["schema"], 1);
        let cases = g["cases"].as_array().expect("cases 不是数组");
        assert!(cases.len() >= 300, "金标用例太少（{}）", cases.len());

        let num = |v: &serde_json::Value| v.as_f64().unwrap_or(f64::NAN);
        let int = |v: &serde_json::Value| v.as_i64().unwrap_or(i64::MIN);
        let spec_of = |v: &serde_json::Value| -> FutSpec {
            FutSpec::new(
                num(&v["multiplier"]),
                num(&v["price_tick"]),
                num(&v["margin_rate"]),
                num(&v["fee_open"]),
                num(&v["fee_close"]),
                if v["fee_close_today"].is_null() {
                    None
                } else {
                    Some(num(&v["fee_close_today"]))
                },
                FeeMode::parse(v["fee_mode"].as_str().unwrap()).expect("fee_mode 非法"),
            )
        };
        let mut n = 0usize;
        for c in cases {
            let kind = c["kind"].as_str().unwrap();
            let a = c["args"].as_array().unwrap();
            let want = &c["want"];
            let cmp = |got: f64, ctx: &str| {
                let w = num(want);
                assert!(
                    (got - w).abs() <= 1e-9 * w.abs().max(1.0),
                    "[{kind}] {ctx}: 得 {got} 期望 {w}"
                );
            };
            match kind {
                "notional" => cmp(notional(num(&a[0]), int(&a[1]), num(&a[2])), "notional"),
                "margin" => cmp(
                    margin_required(num(&a[0]), int(&a[1]), &spec_of(&c["spec"])),
                    "margin",
                ),
                "fee" => cmp(
                    fee_amount(num(&a[0]), num(&a[1]), int(&a[2]), &spec_of(&c["spec"])),
                    "fee",
                ),
                "open_fee" => cmp(
                    open_fee(num(&a[0]), int(&a[1]), &spec_of(&c["spec"])),
                    "open_fee",
                ),
                "close_fee" => {
                    // ⚠️ 本 kind 的 `want` 是**对象** `{amount, approx}`（tariff 缺档要能被断言到），
                    // 不是标量 —— 首版按标量读会让 amount 变成 NaN（金标对拍当场抓到）
                    let w = want["amount"].as_f64().unwrap_or(f64::NAN);
                    let (amt, approx) = close_fee_detail(
                        num(&a[0]),
                        int(&a[1]),
                        &spec_of(&c["spec"]),
                        a[2].as_bool().unwrap(),
                    );
                    assert!(
                        (amt - w).abs() <= 1e-9 * w.abs().max(1.0),
                        "[close_fee] 得 {amt} 期望 {w}"
                    );
                    assert_eq!(
                        approx,
                        want["approx"].as_bool().unwrap(),
                        "[close_fee] approx"
                    );
                }
                "unrealized" => cmp(
                    unrealized(
                        num(&a[0]),
                        num(&a[1]),
                        int(&a[2]),
                        int(&a[3]) as i32,
                        num(&a[4]),
                    ),
                    "unrealized",
                ),
                "slippage" => cmp(
                    apply_slippage_ticks(num(&a[0]), int(&a[1]) as i32, num(&a[2]), num(&a[3])),
                    "slippage",
                ),
                "margin_call" => assert_eq!(
                    is_margin_call(num(&a[0]), num(&a[1])),
                    want.as_bool().unwrap(),
                    "[margin_call]"
                ),
                "close_today" => assert_eq!(
                    is_close_today(a[0].as_str().unwrap(), a[1].as_str().unwrap()),
                    want.as_bool().unwrap(),
                    "[close_today]"
                ),
                "round_lots" => assert_eq!(round_lots(num(&a[0])), int(want), "[round_lots]"),
                "max_lots_by_margin" => assert_eq!(
                    max_lots_by_margin(num(&a[0]), num(&a[1]), &spec_of(&c["spec"])),
                    int(want),
                    "[max_lots_by_margin]"
                ),
                other => panic!("未知金标 kind：{other}"),
            }
            n += 1;
        }
        assert!(n >= 300, "实际比对 {n} 例");
    }
}
