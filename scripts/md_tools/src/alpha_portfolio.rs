//! 组合构建层（2026-10-10 新增，因子系统 §9 缺口 #1/#2/#3 的落地）——**纯函数，不碰 IO**。
//!
//! 为什么需要它（本机实测证据）：
//! - 长周期动量 umd12_1 在 593 只宽池上 IC t=3.78（两窗 confirmed_alive），但 **top5 等权组合 −62.32%/MDD 65%**
//!   ⇒ 因子层有效、组合层缺失 ⇒ 「因子 → 组合」必须是独立一层（外部参照：Qlib 的 Portfolio Strategy 层）。
//! - 动量崩溃发生在**极端头部** ⇒ 需要 `tail_cut`（剔除最极端 p%），与既有 `take_extreme` 方向相反。
//! - 等权 ≠ 等风险 ⇒ 需要 `InvVol` / `RiskParity` 权重方案。
//! - 换手率算了但不进决策（真周轮动 +22.72% → −3.57%）⇒ 需要成本模型（`apply_cost_to_nav`）。
//!
//! 口径铁律：
//! 1. `equal` + `tail_cut=0` + `cost_bps=0` 必须与改动前**逐位相同**（历史结论不动）；
//! 2. 权重一律归一化到 Σw=1（全零/全 NaN ⇒ 回落等权，不静默给 0）；
//! 3. 成本只在净值层扣（`nav_net = nav_gross × Π(1 − c·turnover_t)`），不改组合收益本身 —— 便于成本前后对照。

#![allow(dead_code)]

// 模块级 allow：本模块先落地、CLI/bench 接线在后（阶段1 下一步）。接线完成后整块删除。
// 见 .agents/docs/因子系统.md §9 缺口 #1 与 工作区/ETF轮动迁移_20261010/阶段01_组合构建层_20261010.md

use crate::alpha_ops::Grid;

/// 权重方案。
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum WeightMode {
    /// 等权（历史行为，缺省）
    Equal,
    /// 按分数线性加权（分数高者权重大；负分先平移保证非负）
    Score,
    /// 波动率倒数加权（1/σ，σ 缺失或 <=0 回落等权）
    InvVol,
    /// 风险平价（对角近似 = InvVol；协方差可用时按迭代等风险贡献，退化回落 InvVol）
    RiskParity,
}

impl WeightMode {
    pub fn parse(s: &str) -> Option<Self> {
        match s.to_ascii_lowercase().as_str() {
            "equal" => Some(Self::Equal),
            "score" => Some(Self::Score),
            "inv_vol" | "invvol" => Some(Self::InvVol),
            "risk_parity" | "riskparity" => Some(Self::RiskParity),
            _ => None,
        }
    }
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Equal => "equal",
            Self::Score => "score",
            Self::InvVol => "inv_vol",
            Self::RiskParity => "risk_parity",
        }
    }
}

/// 尾部剔除（动量崩溃对策）：成员按**分数升序**（最差在前、最好在后，与 `take_extreme` 同源口径），
/// 顶部 `tail_cut` 比例的**最极端**成员被剔除。返回该侧可用成员的**下标区间** `[lo, hi)`（半开）。
///
/// - `n`：该侧成员数；`top_side`：true = 取高分侧（动量多头侧）；
/// - `tail_cut`：0.0 ~ 0.5（超过 0.5 视为 0.5，防止把成员剔空）；
/// - 剔除后**至少保留 1 个**成员（否则返回空区间，交由调用方跳过该期，不静默造 0 权重组合）。
pub fn tail_cut_bounds(n: usize, top_side: bool, tail_cut: f64) -> (usize, usize) {
    if n == 0 {
        return (0, 0);
    }
    let p = tail_cut.clamp(0.0, 0.5);
    let k = ((n as f64) * p).round() as usize;
    if top_side {
        // 升序：极端在尾部 ⇒ 尾部裁 k，区间 = [0, n-k)
        let hi = n.saturating_sub(k).max(1);
        (0, hi)
    } else {
        // 低分侧：极端在头部 ⇒ 头部裁 k，区间 = [k, n)
        let lo = k.min(n.saturating_sub(1));
        (lo, n)
    }
}

/// 归一化权重：`Σw = 1`；输入长度不一致或全零 ⇒ 回落等权（不静默给 0）。
pub fn weights(mode: WeightMode, scores: &[f64], vols: &[f64]) -> Vec<f64> {
    let n = scores.len();
    if n == 0 {
        return Vec::new();
    }
    let equal = vec![1.0 / n as f64; n];
    let raw: Vec<f64> = match mode {
        WeightMode::Equal => equal.clone(),
        WeightMode::Score => {
            let lo = scores.iter().cloned().fold(f64::INFINITY, f64::min);
            let shifted: Vec<f64> = scores
                .iter()
                .map(|s| if s.is_finite() { *s - lo } else { 0.0 })
                .collect();
            let sum: f64 = shifted.iter().sum();
            if sum <= 0.0 { equal.clone() } else { shifted }
        }
        WeightMode::InvVol | WeightMode::RiskParity => {
            if vols.len() != n {
                equal.clone()
            } else {
                let inv: Vec<f64> = vols
                    .iter()
                    .map(|v| {
                        if v.is_finite() && *v > 0.0 {
                            1.0 / *v
                        } else {
                            0.0
                        }
                    })
                    .collect();
                let sum: f64 = inv.iter().sum();
                if sum <= 0.0 { equal.clone() } else { inv }
            }
        }
    };
    let s: f64 = raw.iter().sum();
    if !s.is_finite() || s <= 0.0 {
        return equal;
    }
    raw.iter().map(|x| x / s).collect()
}

// TODO(阶段1-A1 接入)：本函数在 alpha bench 的组合视角路径接线后即可去掉 allow；
// 现在保留是因为模块先落地、接线在后（见 .agents/docs/因子系统.md §9 缺口 #1）。
#[allow(dead_code)]
/// 加权组合收益（`w` 与 `members` 等长；长度不符 ⇒ 回落等权）。
pub fn weighted_return(ret: &Grid, members: &[usize], w: &[f64], d: usize) -> f64 {
    if members.is_empty() {
        return f64::NAN;
    }
    let ws: Vec<f64> = if w.len() == members.len() {
        w.to_vec()
    } else {
        vec![1.0 / members.len() as f64; members.len()]
    };
    let mut acc = 0.0;
    let mut wsum = 0.0;
    for (i, c) in members.iter().enumerate() {
        let r = ret.at(*c, d);
        if r.is_finite() {
            acc += ws[i] * r;
            wsum += ws[i];
        }
    }
    if wsum > 0.0 { acc / wsum } else { f64::NAN }
}

/// 加权单边换手率 `0.5·Σ|w_t − w_{t−1}|`（成员用 code 下标标识；缺失视为 0 权重）。
pub fn turnover_weighted(prev: &[(usize, f64)], cur: &[(usize, f64)]) -> f64 {
    use std::collections::BTreeMap;
    let mut m: BTreeMap<usize, f64> = BTreeMap::new();
    for (c, w) in prev {
        *m.entry(*c).or_insert(0.0) += *w;
    }
    for (c, w) in cur {
        *m.entry(*c).or_insert(0.0) -= *w;
    }
    m.values().map(|v| v.abs()).sum::<f64>() * 0.5
}

/// 成本模型：把逐期单边换手 × 单边成本（bp）扣在净值上 ⇒ `nav_net`。
/// `cost_bps = 0` 时返回 `nav_gross` 的**逐位拷贝**（历史结论不动）。
pub fn apply_cost_to_nav(nav_gross: &[f64], turnover: &[f64], cost_bps: f64) -> Vec<f64> {
    if cost_bps <= 0.0 {
        return nav_gross.to_vec();
    }
    let c = cost_bps / 10_000.0;
    let mut out = Vec::with_capacity(nav_gross.len());
    let mut factor = 1.0;
    for (i, nav) in nav_gross.iter().enumerate() {
        if i > 0 {
            let t = turnover.get(i - 1).copied().unwrap_or(0.0);
            factor *= 1.0 - c * t.max(0.0);
        }
        out.push(nav * factor);
    }
    out
}

/// AL-01（2026-10-11）：成本模型换手对齐 —— 把「进入日 → 单边换手」映射
/// （**非重叠调仓期**口径，来源 `alpha_bench::turnover_one_way(&nonoverlap_members)`，
/// 与 `side_stats` 同源）转成 `apply_cost_to_nav` 期望的逐期序列。
///
/// 对齐约定：`apply_cost_to_nav` 取 `turnover[i-1]` 扣第 i 期 ⇒ 本函数第 i 项 =
/// **进入 common[i+1] 期**的换手；末项不会被读（填 0）。某期在换手映射里缺失
/// （空成员窗被跳过）记 0 —— 与修复前 `unwrap_or(0.0)` 的兜底一致。
///
/// 🔴 修复前 `tv_aligned` 取**逐评估日**单日值取样（`turnover_one_way(&sp.members)`
/// 再按 common 下标捞），与 side_stats 的非重叠期口径不同源 —— 持有期越长低估越狠
/// （lane 实测 H=5 ≈2.6×、H=20 ≈26×，推翻「月度成本可控 0.13pct」结论）。
pub fn align_turnover_for_cost(
    tv_by_enter: &std::collections::BTreeMap<usize, f64>,
    common: &[usize],
    eval_dates: &[usize],
) -> Vec<f64> {
    common
        .iter()
        .enumerate()
        .map(|(i, _)| match common.get(i + 1) {
            Some(j) => tv_by_enter.get(&eval_dates[*j]).copied().unwrap_or(0.0),
            None => 0.0,
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_roundtrip() {
        for m in [
            WeightMode::Equal,
            WeightMode::Score,
            WeightMode::InvVol,
            WeightMode::RiskParity,
        ] {
            assert_eq!(WeightMode::parse(m.as_str()), Some(m));
        }
        assert_eq!(WeightMode::parse("nope"), None);
    }

    #[test]
    fn tail_cut_top_side_drops_extreme_and_keeps_one() {
        // 升序成员 10 个，剔 20% = 2 个最极端 ⇒ 保留 8 个
        assert_eq!(tail_cut_bounds(10, true, 0.2), (0, 8));
        // 剔到空 ⇒ 至少留 1
        assert_eq!(tail_cut_bounds(2, true, 0.5), (0, 1));
        assert_eq!(tail_cut_bounds(0, true, 0.2), (0, 0));
        // 低分侧：头部裁
        assert_eq!(tail_cut_bounds(10, false, 0.2), (2, 10));
        // 0 剔除 = 全保留
        assert_eq!(tail_cut_bounds(7, true, 0.0), (0, 7));
    }

    #[test]
    fn weights_sum_to_one_and_fallback_equal() {
        let w = weights(WeightMode::Equal, &[1.0, 2.0, 3.0], &[]);
        assert!((w.iter().sum::<f64>() - 1.0).abs() < 1e-12);
        // 全 NaN/零波动 ⇒ 回落等权（不静默给 0）
        let w2 = weights(WeightMode::InvVol, &[1.0, 2.0], &[0.0, 0.0]);
        assert!((w2[0] - 0.5).abs() < 1e-12);
        // 波动倒数：σ 小者权重大
        let w3 = weights(WeightMode::InvVol, &[1.0, 1.0], &[0.1, 0.2]);
        assert!(w3[0] > w3[1]);
        assert!((w3.iter().sum::<f64>() - 1.0).abs() < 1e-12);
        // 分数加权：高者大，且非负
        let w4 = weights(WeightMode::Score, &[-1.0, 0.0, 1.0], &[]);
        assert!(w4[2] > w4[1] && w4[1] > w4[0]);
        assert!(w4.iter().all(|x| *x >= 0.0));
    }

    #[test]
    fn turnover_and_cost_are_monotone() {
        let prev = vec![(1usize, 0.5), (2, 0.5)];
        let cur = vec![(2usize, 0.5), (3, 0.5)];
        let t = turnover_weighted(&prev, &cur);
        assert!((t - 0.5).abs() < 1e-12, "换手应为 0.5，实得 {t}");
        // 成本 0 ⇒ 逐位相同
        let nav = vec![1.0, 1.1, 1.2];
        assert_eq!(apply_cost_to_nav(&nav, &[0.5, 0.5], 0.0), nav);
        // 成本 >0 ⇒ 净值只降不升
        let net = apply_cost_to_nav(&nav, &[0.5, 0.5], 10.0);
        assert!(net[2] < nav[2] && net[1] < nav[1]);
        assert!((net[0] - nav[0]).abs() < 1e-12, "首期无换手 ⇒ 不扣");
    }

    #[test]
    fn cost_turnover_aligns_to_entering_period() {
        // AL-01 回归：换手按非重叠调仓期（键 = 进入日），且与 apply_cost_to_nav 的
        // 「turnover[i-1] 扣第 i 期」约定对齐 —— 修复前取逐评估日单日值。
        // 场景：eval_dates = [10,11,12,13]，非重叠网格取第 0、3 位（H=3 调仓一次，
        // 换手 1.0 发生在进入日期 13）。
        let eval_dates = [10usize, 11, 12, 13];
        let common = [0usize, 3];
        let mut tv_by_enter = std::collections::BTreeMap::new();
        tv_by_enter.insert(13usize, 1.0f64);
        let tv = align_turnover_for_cost(&tv_by_enter, &common, &eval_dates);
        assert_eq!(tv.len(), common.len());
        assert!(
            (tv[0] - 1.0).abs() < 1e-12,
            "tv[0] 必须是「进入 common[1]=日期13」的换手 ⇒ 1.0，实得 {}",
            tv[0]
        );
        assert!(
            (tv[1] - 0.0).abs() < 1e-12,
            "末项不会被 apply_cost_to_nav 读取"
        );
        // 端到端：gross nav 两期，进入第 1 期换手 1.0、cost 100bp（=1%）⇒ 第 1 期净值
        // 恰好乘 0.99，不多不少（对齐错位会放大/缩小扣减）。
        let nav = vec![1.0f64, 1.2];
        let net = apply_cost_to_nav(&nav, &tv, 100.0);
        assert!((net[1] - 1.2 * (1.0 - 0.01)).abs() < 1e-12);
        // 缺失期（空成员窗被 turnover_one_way 跳过）记 0，不 panic。
        let tv2 = align_turnover_for_cost(&tv_by_enter, &[0usize, 1, 3], &eval_dates);
        assert_eq!(tv2, vec![0.0, 1.0, 0.0]);
    }
}
