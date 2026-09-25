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
}

/// 由日级权益序列（升序，含首点）与初始资金计算绩效指标。
pub fn metrics(equity: &[f64], initial: f64) -> Metrics {
    let mut m = Metrics {
        annual_days: ANNUAL_DAYS,
        ..Default::default()
    };
    if equity.len() < 2 || initial <= 0.0 {
        return m;
    }
    m.total_return = equity[equity.len() - 1] / initial - 1.0;
    m.max_drawdown = max_drawdown(equity);

    let n = equity.len() - 1;
    let mut rets = Vec::with_capacity(n);
    for w in equity.windows(2) {
        if w[0] != 0.0 {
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
