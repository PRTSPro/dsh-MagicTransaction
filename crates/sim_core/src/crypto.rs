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
//! | 资金费 | **每 8h 结算** | 无 |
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

/// 资金费结算小时（UTC）—— 交易所固定 00:00 / 08:00 / 16:00
pub const FUNDING_HOURS: [u32; 3] = [0, 8, 16];

/// 默认 taker 费率（开仓通常吃单）
pub const TAKER_RATE: f64 = 0.0005;
/// 默认 maker 费率（平仓通常挂单）—— 参考实现的简化假设
pub const MAKER_RATE: f64 = 0.0002;
/// 默认滑点
pub const SLIPPAGE: f64 = 0.0005;
/// 强平手续费率（参考实现默认 0 = 不计；真实交易所有，属可配项）
pub const LIQUIDATION_FEE_RATE: f64 = 0.0;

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
/// | [`ExitFill::Maker`] | maker | **计** | 参考实现缺省（自相矛盾：限价成交不该再吃滑点） |
/// | [`ExitFill::MakerNoSlip`] | maker | 不计 | 挂单成交：拿到的是自己的价 |
/// | [`ExitFill::Taker`] | taker | 计 | 市价平仓（止损/反手通常如此） |
///
/// ⚠️ `Maker`/`MakerNoSlip` 都**默认挂单必成交**——真实挂单可能不成交。要建模"没成交"，
/// 用引擎的 `--exit-fill` 之上再加挂单成交概率/回退策略（属独立议题，尚未实现）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ExitFill {
    /// 挂单 + 仍计滑点（**缺省，与参考实现逐位一致**；改缺省会让既有 run 数字变）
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
/// 逐条对应参考实现 `_market_hooks.py:354 _TIER_TABLE`（注释称之为"OKX 简化表"）。
/// 注意末档用 `f64::INFINITY` 收口 —— 名义额再大也有率可查，不会 panic。
pub const TIER_TABLE: [(f64, f64); 6] = [
    (100_000.0, 0.004),
    (500_000.0, 0.006),
    (1_000_000.0, 0.01),
    (5_000_000.0, 0.02),
    (10_000_000.0, 0.05),
    (f64::INFINITY, 0.10),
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
    if dedup_hit {
        return 0;
    }
    match bar_span_hours {
        Some(span) if span >= FUNDING_INTERVAL_HOURS => {
            (span / FUNDING_INTERVAL_HOURS).floor().max(1.0) as u32
        }
        Some(_) => {
            if FUNDING_HOURS.contains(&hour) {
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

/// 资金费年化：`rate × 3 × 365`（**8h 一结的假设**：一天 3 次、一年 365 天）。
///
/// ⚠️ 只对"固定费率"口径成立（那个费率本身就是 per-8h 的假设值）。真实费率路径的年化
/// 走 `funding_paid / 平均权益 × 365/天数`（`main.rs` 的 `funding_annualized`），
/// **与结算间隔无关**；反过来，把 1h 一结的符号按 `× 3 × 365` 年化会低估 8 倍。
///
/// 参考实现专门强调这个单位口径（表格里的 `%` 要 ÷100 才能进代码）。
pub fn annualize_funding(rate_8h: f64) -> f64 {
    24.0 / FUNDING_INTERVAL_HOURS * BARS_PER_YEAR as f64 * rate_8h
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

// ---------------------------------------------------------------- 年化 / 复权无关

/// 该市场是否使用复权/除权除息会计层 —— 加密**恒 false**。
///
/// 存在意义：让"这个数据集要不要走 xdxr"成为一个**显式查询**，
/// 而不是散落在引擎各处的 `if market != "crypto"` 判断。
pub fn uses_adjustment() -> bool {
    false
}

/// 资金费结算日的"槽位键"：`(date, hour)` 里的 hour 是否落在结算小时上。
pub fn is_funding_hour(hour: u32) -> bool {
    FUNDING_HOURS.contains(&hour)
}

#[cfg(test)]
mod tests {
    use super::*;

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
        // 锚点：test_crypto_engine —— 开仓 1×60000 taker 0.0005 = 30；平仓 maker 0.0002 = 12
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
        // 严格模式：一律 taker（不假装挂单成交）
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
        // 锚点：档位边界 100000 → 0.004；100001 → 0.006（test_crypto_engine 明确断言）
        assert!(close_enough(maintenance_rate(100_000.0), 0.004, 1e-12));
        assert!(close_enough(maintenance_rate(100_001.0), 0.006, 1e-12));
        assert!(close_enough(maintenance_rate(500_000.0), 0.006, 1e-12));
        assert!(close_enough(maintenance_rate(500_001.0), 0.01, 1e-12));
        assert!(
            close_enough(maintenance_rate(1e12), 0.10, 1e-12),
            "末档 ∞ 收口不 panic"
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
        // 规模再大一点（1.5M）：简化表给 2% ⇒ 30,000，而 BTC 累进式（含 1M 档）约 0.79%
        // ⇒ **0.4 倍 vs 2.5 倍**的差别就是这个缺陷的实害面。
        assert!(close_enough_prog(
            maintenance_rate(1_500_000.0),
            0.02,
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
        let (e, l, m) = (60_000.0_f64, 10.0_f64, 0.004_f64);
        let lp = liquidation_price_exact(e, 1, l, m);
        assert!(close_enough(lp, e * 0.9 / 0.996, 1e-9), "多单精确解 {lp}");
        assert!(
            !check_liquidation(1.0, e, 1, l, lp * (1.0 + 1e-9)),
            "略高于精确解 → 不强平"
        );
        assert!(
            check_liquidation(1.0, e, 1, l, lp * (1.0 - 1e-9)),
            "略低于精确解 → 强平"
        );

        let sp = liquidation_price_exact(e, -1, l, m);
        assert!(close_enough(sp, e * 1.1 / 1.004, 1e-9), "空单精确解 {sp}");
        assert!(
            !check_liquidation(1.0, e, -1, l, sp * (1.0 - 1e-9)),
            "略低于精确解 → 不强平"
        );
        assert!(
            check_liquidation(1.0, e, -1, l, sp * (1.0 + 1e-9)),
            "略高于精确解 → 强平"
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
}
