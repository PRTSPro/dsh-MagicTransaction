//! 绩效计算 —— 单一实现（sim_train_rs 与策略层 strategy_rs 共用，防止两套口径）。
//!
//! 阶段 1b 抽自 session.rs，行为零变化。方案 §5.6 的完整指标集
//!（总收益/年化/夏普/索提诺/最大回撤/Calmar/胜率/盈亏比/换手率等，年化因子 244）
//! 在策略层阶段 3 落地，与 Python oracle 逐位互验。
use serde_json::Value;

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
