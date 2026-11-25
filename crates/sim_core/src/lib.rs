//! A-data 口径层（sim_core）：交易约束 / 组合会计 / 绩效计算 / 数值格式化
//! / **加密市场规则** / **期货会计**。
//!
//! 目标：`sim_train_rs`（交易模拟训练器）与未来的策略层 `strategy_rs` **共用同一份实现**，
//! 避免"练的"与"测的"口径分裂（方案 v2 §4.3，2026-09-24 阶段 1 从 sim_train_rs 抽出）。
//!
//! 抽取原则：**行为零变化** —— 代码原样移动 + 原位置 re-export（旧引用路径全部不变），
//! 回归网 = sim_train_rs 的 25 项跨语言测试 + 27 例 HTTP golden。
//!
//! ⚠️ `rules`（A 股：停牌/涨跌停/T+1）、`crypto`（永续：7×24/做空/资金费/强平）与
//! `fut`（国内期货：双向 T+0/整手/三档手续费/保证金）是**并列且互斥**的三套口径，
//! 由调用方按**显式 market 开关**择一启用 ——
//! 禁止按数据源名/代码形态推断市场（参考实现曾因此让纯 A 股篮子套上加密规则，
//! 回测成功但全错）。

pub mod crypto;
pub mod fmt;
pub mod fut;
pub mod order;
pub mod perf;
pub mod pf_crypto;
pub mod pf_fut;
pub mod portfolio;
pub mod rules;
pub mod width;
