//! A-data 口径层（sim_core）：交易约束 / 组合会计 / 绩效计算 / 数值格式化。
//!
//! 目标：`sim_train_rs`（交易模拟训练器）与未来的策略层 `strategy_rs` **共用同一份实现**，
//! 避免"练的"与"测的"口径分裂（方案 v2 §4.3，2026-09-24 阶段 1 从 sim_train_rs 抽出）。
//!
//! 抽取原则：**行为零变化** —— 代码原样移动 + 原位置 re-export（旧引用路径全部不变），
//! 回归网 = sim_train_rs 的 25 项跨语言测试 + 27 例 HTTP golden。

pub mod fmt;
pub mod perf;
pub mod portfolio;
pub mod rules;
