//! **组合级敞口 / 保证金占用读数**（交易所口径，三域共用一份实现）。
//!
//! 2026-11-02 老板令「全部统一到真实交易口径」：此前同一个概念在三个引擎里各写一遍
//! （加密有 `max_notional_over_equity`/`ending_actual_exposure`，A 股/期货**根本没有**），
//! 于是"敞口倍数"在不同域的产物里连字段都没有。本模块把它收敛成**唯一实现**：
//!
//! | 量 | 公式 | 分母 | 价源 |
//! |:--|:--|:--|:--|
//! | 敞口倍数 `gross` | `Σ_i abs(数量_i × 价格_i)` | 当时净值 | 该标的最近一次**已实现**价格（收盘/成交） |
//! | 保证金占用 `margin` | `Σ_i 初始保证金_i` | 同上 | 逐仓锁定量（A 股 = 名义，无杠杆） |
//!
//! 🔴 **两个口径陷阱（2026-11-02 加密域实测，写进判据防复发）**：
//! 1. 峰值**依赖快照频率**：逐笔 148.86% vs 日末 131.32%（同一份 run，差 17.5pp）
//!    ⇒ 调用方必须自己说明采样密度，并回显 `n_obs`。
//! 2. **不能拿 `gross_peak / leverage` 反推保证金峰值** —— 两个峰值发生在**不同时刻**
//!    （实测 1.5 档：敞口峰值 2024-04-13、保证金峰值 2025-11-10，且有的腿是 1x）。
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
    max_gross_equity: f64,
    max_margin_equity: f64,
}

impl BookSeries {
    /// 每个时刻采一次样。`equity ≤ 0`（破产态）不取样 —— 分母无意义，别把 inf 记成峰值。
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

#[cfg(test)]
mod tests {
    use super::BookSeries;

    #[test]
    fn peak_is_per_observation_not_per_order() {
        let mut b = BookSeries::default();
        b.observe("t1", 100.0, 60.0, 30.0, 1);
        b.observe("t2", 100.0, 120.0, 60.0, 2);
        assert!((b.gross_peak() - 1.2).abs() < 1e-12);
        assert_eq!(b.max_gross_at(), "t2");
        assert_eq!(b.n_obs(), 2);
    }

    #[test]
    fn gross_and_margin_peaks_are_independent_in_time() {
        let mut b = BookSeries::default();
        b.observe("t1", 100.0, 200.0, 50.0, 3);
        b.observe("t2", 100.0, 100.0, 100.0, 2);
        assert!((b.gross_peak() - 2.0).abs() < 1e-12);
        assert!((b.margin_peak() - 1.0).abs() < 1e-12);
        assert_eq!(b.max_gross_at(), "t1");
        assert_eq!(b.max_margin_at(), "t2");
    }

    #[test]
    fn non_positive_equity_is_skipped_not_peaked() {
        let mut b = BookSeries::default();
        b.observe("t0", 0.0, 100.0, 50.0, 1);
        b.observe("t1", -5.0, 100.0, 50.0, 1);
        assert_eq!(b.n_obs(), 0);
        assert_eq!(b.gross_peak(), 0.0);
    }
}
