//! 绩效计算 —— 单一实现（sim_train_rs 与策略层 strategy_rs 共用，防止两套口径）。
//!
//! 口径（方案 §5.6，2026-09-24 拍板）：
//! - **年化因子 = 244 交易日/年**（1min = 240×244，同理各频率 ×244）
//! - 收益累加 = **算术累加**（借 qlib `mode="sum"`，避免复利曲线畸变）；
//!   年化 = mean(日收益) × 244；夏普 = mean/std × √244（无风险利率一期取 0）
//! - 最大回撤沿用 [`mdd_of`] 的**权益口径**（(peak−v)/peak，行业标准，
//!   且已被 sim_train 报表与 HTTP golden 钉死）—— 方案 §5.6 曾引用 qlib 的
//!   算术累计口径，与既有实现不一致，**以本文件为准**（单一实现原则）。
//!
//! 历史：阶段 1 抽自 session.rs（mdd_of），阶段 3 补齐指标集。
use serde_json::Value;

/// 年化交易日（已拍板：244）
pub const ANNUAL_DAYS: f64 = 244.0;

/// 对齐 session.py `_mdd`：权益曲线（行形如 `[time, equity]`）的最大回撤
pub fn mdd_of(curve: &[Value]) -> f64 {
    let mut peak = -1e18f64;
    let mut mdd = 0.0;
    for pt in curve {
        let Some(v) = pt.get(1).and_then(Value::as_f64) else {
            continue;
        };
        if v > peak {
            peak = v;
        }
        if peak > 0.0 {
            mdd = ((peak - v) / peak).max(mdd);
        }
    }
    mdd
}

/// 权益序列（绝对值）上的最大回撤 —— mdd_of 的数组版（策略层日级曲线用）
pub fn max_drawdown(equity: &[f64]) -> f64 {
    let mut peak = f64::NEG_INFINITY;
    let mut mdd = 0.0;
    for &v in equity {
        if v > peak {
            peak = v;
        }
        if peak > 0.0 {
            mdd = ((peak - v) / peak).max(mdd);
        }
    }
    mdd
}

/// 收益序列的统计（算术口径，方案 §5.6）。输出侧转 JSON 用 json! 手写 —— 不引 serde derive。
#[derive(Debug, Clone, Default)]
pub struct Metrics {
    pub total_return: f64, // (final / initial) - 1
    pub annualized: f64,   // mean(daily) × ANNUAL_DAYS
    pub max_drawdown: f64, // 权益口径（(peak−v)/peak）
    pub sharpe: f64,       // mean/std × √ANNUAL_DAYS（rf=0）
    pub obs: usize,        // 收益观测数（权益点数 − 1）
    pub annual_days: f64,
    /// 权益是否**曾经穿零**（≤0）—— 三域共有标记（DEF-20261110-85，2026-11-30）。
    ///
    /// 为什么进 `Metrics` 而不只留 `ever_nonpositive()` 这个自由函数：加密域一直有
    /// `bankrupt` 标记，A 股/ETF 用**同一套** `perf::metrics` 却拿不到任何提示 ——
    /// 穿零后 `annualized` / `max_drawdown` 会给出天文数/大于 100% 的垃圾读数，
    /// 而报告里看不出该不该信。字段化后三域产物逐字同名（`perf.equity_negative`）。
    pub equity_negative: bool,
}

/// 由日级权益序列（升序，含首点）与初始资金计算绩效指标。
///
/// 年化因子固定 [`ANNUAL_DAYS`]（A 股口径）。**加密（365 天）请用
/// [`metrics_with_days`]** —— 两者不可混用：同一份权益曲线按 244 与 365 年化，
/// 夏普能差 22%，而"差 22% 的夏普"在两份报告里都长得像正常值。
pub fn metrics(equity: &[f64], initial: f64) -> Metrics {
    metrics_with_days(equity, initial, ANNUAL_DAYS)
}

/// 同 [`metrics`]，但年化天数由调用方给定（加密传 365）。
///
/// 独立成函数而非给 `metrics` 加参数：`metrics` 的既有调用方（sim_train_rs、
/// 策略层 A 股路径）一个都不用改 —— 加参数会让所有调用点被迫改一遍，
/// 而它们本来就没有"换年化口径"这个需求。
pub fn metrics_with_days(equity: &[f64], initial: f64, annual_days: f64) -> Metrics {
    let mut m = Metrics {
        annual_days,
        ..Default::default()
    };
    // 🔴 DEF-20261110-85：**先判穿零**，再做任何收益计算 —— 短序列（<2 点）也要有这个标记
    //    （那时其余指标全是缺省 0，唯独"权益穿零"是**已知事实**，不能因为早退就丢掉）。
    m.equity_negative = ever_nonpositive(equity);
    if equity.len() < 2 || initial <= 0.0 {
        return m;
    }
    m.total_return = equity[equity.len() - 1] / initial - 1.0;
    m.max_drawdown = max_drawdown(equity);

    let n = equity.len() - 1;
    let mut rets = Vec::with_capacity(n);
    for w in equity.windows(2) {
        // 🔴 **只认正分母**（2026-10-02 交付评估 F-02）：原先只挡 `w[0] == 0.0`，
        // 而加密域允许权益**穿零**（无杠杆上界的空头/跳空/持续资金费支出）。
        // 负分母会让"权益改善"被记成亏损：实测 1× 空头 100→250→100，
        // 权益 `1e6 → −425,000 → 1e6`，第二天**实际改善 +142.5 万**却记为
        // **−335.29%**，于是 `total_return` 报 0.0、`annualized` 报 −581、
        // `max_drawdown` 报 1.425（>100%）—— 全是垃圾数却照常输出。
        // A 股权益恒正（无杠杆/无做空）⇒ 本改动对 A 股**逐位不变**。
        if w[0] > 0.0 {
            rets.push(w[1] / w[0] - 1.0);
        }
    }
    if rets.is_empty() {
        return m;
    }
    m.obs = rets.len();
    let mean = rets.iter().sum::<f64>() / rets.len() as f64;
    let var = rets.iter().map(|r| (r - mean).powi(2)).sum::<f64>() / rets.len().max(1) as f64;
    let std = var.sqrt();
    m.annualized = mean * m.annual_days;
    m.sharpe = if std > 0.0 {
        mean / std * m.annual_days.sqrt()
    } else {
        0.0
    };
    m
}

/// 权益序列是否**曾经穿零**（≤0）—— 加密域用它标记"绩效不可比"。
///
/// 与 [`metrics_with_days`] 的"只认正分母"配对（2026-10-02 交付评估 F-02）：
/// 穿零在加密模型里是允许的（资金费/跳空/空头亏损无上界），但**必须被看见** ——
/// 否则报告里的年化/夏普会被当成有效数字读（实测穿零后它们全是垃圾数）。
pub fn ever_nonpositive(equity: &[f64]) -> bool {
    equity.iter().any(|v| *v <= 0.0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nonpositive_equity_is_detected() {
        // F-02 的守门判据：加密域用它把"已穿零"标出来（A 股恒 false）        assert!(ever_nonpositive(&[100.0, -1.0, 50.0]));
        assert!(ever_nonpositive(&[100.0, 0.0]));
        assert!(!ever_nonpositive(&[100.0, 1e-9, 50.0]));
    }

    #[test]
    fn bankrupt_path_does_not_flip_daily_returns() {
        // F-02 回归：穿零后再改善，不得被记成亏损（原先分母为负 → 反号）
        let eq = [1_000_000.0, -425_000.0, 1_000_000.0, 1_000_000.0];
        let m = metrics_with_days(&eq, 1_000_000.0, 365.0);
        // 只保留**正分母**的两段：−142.5% 与 0%；(−425k → 1e6) 那段被跳过。
        // 反号版（旧行为）会把中间那段算成 −335%，mean 变成 −159.3% ⇒ 年化 −581。
        assert_eq!(m.obs, 2, "穿零区间的收益点必须跳过：{:?}", m);
        let expect = (-1.425 + 0.0) / 2.0 * 365.0;
        assert!(
            (m.annualized - expect).abs() < 1e-9,
            "年化只应由正分母段构成（期望 {expect}），实际 {}",
            m.annualized
        );
        assert!(m.sharpe.is_finite(), "夏普不得为 NaN/Inf：{}", m.sharpe);
    }

    #[test]
    fn metrics_delegates_to_244_days_unchanged() {
        // 回归护栏：`metrics` 抽成委托后，A 股口径必须**逐位不变**
        let eq = [100.0, 101.0, 99.5, 103.0, 102.0];
        let a = metrics(&eq, 100.0);
        let b = metrics_with_days(&eq, 100.0, ANNUAL_DAYS);
        assert_eq!(a.annual_days, 244.0);
        assert_eq!(a.annualized, b.annualized);
        assert_eq!(a.sharpe, b.sharpe);
        assert_eq!(a.max_drawdown, b.max_drawdown);
        assert_eq!(a.total_return, b.total_return);
    }

    #[test]
    fn crypto_365_days_scales_sharpe_by_sqrt_ratio() {
        let eq = [100.0, 101.0, 99.5, 103.0, 102.0];
        let a = metrics_with_days(&eq, 100.0, 244.0);
        let c = metrics_with_days(&eq, 100.0, 365.0);
        let ratio = c.sharpe / a.sharpe;
        assert!(
            (ratio - (365f64 / 244.0).sqrt()).abs() < 1e-12,
            "夏普应按 √(365/244) 缩放，实际比值 {ratio}"
        );
        assert!((c.annualized / a.annualized - 365.0 / 244.0).abs() < 1e-12);
    }

    /// **DEF-20261110-85 判据**：穿零标记必须是 `Metrics` 的**字段**（不是只有自由函数），
    /// 三域共用同一装配点 ⇒ 产物里 `perf.equity_negative` 逐字同名。
    ///
    /// **能变红**：把 `m.equity_negative = ever_nonpositive(equity);` 删掉（退回"只有
    /// 加密有 bankrupt"的老状态）⇒ 第一条断言立刻红。
    #[test]
    fn equity_negative_is_a_metrics_field_for_all_domains() {
        // ① 权益穿零（加密域实测形态：1e6 → −425,000 → 1e6）⇒ 字段为真
        let eq_bad = [1_000_000.0, -425_000.0, 1_000_000.0];
        assert!(
            metrics(&eq_bad, 1_000_000.0).equity_negative,
            "穿零必须为真"
        );
        assert!(metrics_with_days(&eq_bad, 1_000_000.0, 365.0).equity_negative);
        // ② 恰好在 0（也属穿零，不是"接近"）
        assert!(metrics(&[100.0, 0.0], 100.0).equity_negative);
        // ③ A 股/ETF 的正常曲线恒假（否则每个 run 都被标脏）
        assert!(!metrics(&[100.0, 101.0, 99.5, 103.0], 100.0).equity_negative);
        // ④ 短序列（<2 点，早退回缺省）也必须带着这个已知事实
        assert!(
            metrics(&[-1.0], 100.0).equity_negative,
            "早退不许丢掉穿零标记"
        );
        assert!(!metrics(&[100.0], 100.0).equity_negative);
    }
}
