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

// 模块级 `#![allow(dead_code)]` 已于 2026-11-11 删除（DEF-20261110-32）：alpha.rs / alpha_bench.rs 已接线；
// 仍有未用项时按**行级** `#[allow(dead_code)]` 逐个标注，不再整模块静音。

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
/// 逐期换手（只在单测夹具里用；非 test 构建下由行级 allow 静音）。
#[allow(dead_code)]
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

/// Q4（2026-10-15，老板 2026-10-14 22:45 已批）：`perf/<id>.csv` 的逐期追加列 —— **一次算完 5 列**
/// （与 `perf_rows` 逐期对齐；纯函数 ⇒ 可单测，调用方 `alpha.rs::bench_once` 只负责喂参数）。
///
/// 返回 `(ls_ret, ls_nav, top_nav_net, bottom_nav_net, ls_nav_net_both)`：
/// - `ls_ret = top_ret − bottom_ret`（NaN 传播）；
/// - `ls_nav` 只在**非重叠期**复利（与 `top_nav` 同一条规则）；
/// - `top_nav_net / bottom_nav_net` = 两腿各自按自身单边换手 × `cost_bps` 扣成本后的净值
///   （`cost_bps = 0` ⇒ **逐位等于** gross 净值：乘的是 `1.0`，不是"近似"）；
/// - `ls_nav_net_both`（**Q4 新增**）= **两腿成本都算**的多空净值。
///
/// 🔴 两个多空净口径**构造不同**，别当同一个数用（报告里并排标注，见 `alpha.rs` 的 report 段）：
/// - `ls_nav_net = top_nav_net − bottom_nav_net`（F-2 展示口径 = 两腿各自扣成本后做差）——
///   空腿的成本在价差里表现为**对冲增益** ⇒ 净口径**未必**比 gross 差
///   （实测 mom60 −36.878% → −36.863%，见 `.agents/docs/因子系统.md` §20）；
/// - `ls_nav_net_both`（Q4）= **真多空总成本**口径：长腿扣 `(1 − c·tv_top)`，空腿是**义务**、
///   做空方**付**成本 ⇒ 义务变大 `(1 + c·tv_bot)` ⇒ 多空净值变小。
///   两条恒等关系（单测锁定，且是判据）：
///   ① `cost_bps = 0` ⇒ `ls_nav_net_both == ls_nav_net`（**逐位**：两个累乘子都退化成 `× 1.0`）；
///   ② `cost_bps > 0` 且空腿有换手 ⇒ `ls_nav_net_both ≤ ls_nav_net`
///   （等号仅当 `tv_bot = 0`；两腿都是多头组合 ⇒ 期收益 > −100%，不会出现负因子翻转序）。
///
/// `common` = 三侧均非 NaN 的非重叠期下标（`alpha.rs` 的 `common`，原样传入）。
pub fn perf_extras_series(
    perf_rows: &[(usize, bool, f64, f64, f64)],
    common: &[usize],
    tv_top: &[f64],
    tv_bot: &[f64],
    cost_bps: f64,
) -> Vec<(f64, f64, f64, f64, f64)> {
    let c = cost_bps / 10_000.0;
    let common_pos: std::collections::BTreeMap<usize, usize> =
        common.iter().enumerate().map(|(k, i)| (*i, k)).collect();
    let (mut ls_nav, mut nt_n, mut nb_n, mut nb_n_both) = (1.0f64, 1.0f64, 1.0f64, 1.0f64);
    let mut out: Vec<(f64, f64, f64, f64, f64)> = Vec::with_capacity(perf_rows.len());
    for (i, (_, is_nl, t, b, _)) in perf_rows.iter().enumerate() {
        if *is_nl {
            let ft = match common_pos.get(&i) {
                Some(k) => 1.0 - c * tv_top.get(*k).copied().unwrap_or(0.0).max(0.0),
                None => 1.0,
            };
            let fb = match common_pos.get(&i) {
                Some(k) => 1.0 - c * tv_bot.get(*k).copied().unwrap_or(0.0).max(0.0),
                None => 1.0,
            };
            // Q4：空腿是**义务**（做空方付成本 ⇒ 义务变大），与长腿的扣减反号
            let fb_both = match common_pos.get(&i) {
                Some(k) => 1.0 + c * tv_bot.get(*k).copied().unwrap_or(0.0).max(0.0),
                None => 1.0,
            };
            if !t.is_nan() {
                nt_n *= (1.0 + t) * ft;
            }
            if !b.is_nan() {
                nb_n *= (1.0 + b) * fb;
                nb_n_both *= (1.0 + b) * fb_both;
            }
            let lr = t - b;
            if !lr.is_nan() {
                ls_nav *= 1.0 + lr;
            }
        }
        out.push((t - b, ls_nav, nt_n, nb_n, nt_n - nb_n_both));
    }
    out
}

// ════════════════════════════════════════════════════════════════ F-1：期货保证金量化
//
// 缺的是什么（缺陷单 F-1，🔴 阻塞）：`Equal/Score/InvVol/RiskParity` 四种权重**与保证金、
// 名义额、整手完全无关** —— 组合层会心安理得地给"1 万元本金"配 4 个品种，
// 而 1 万元档 4 个可跑品种的单手保证金合计 **9,698 元 = 97% 权益**（公司保证金口径，
// `fut_variety`，jifco@2026-10-13）⇒ 零抗波动缓冲，一次正常回撤即穿保证金线。
// 受控实验（同信号 265 条决策只改本金）更狠：1 万 −14.25%，3 万 −68.11% —— 机理是**整手约束**。
//
// 因此本层只做一件最小、可证伪的事：把"权重"翻译成**真能下单的手数**。
// 口径铁律：
// 1. **整手向下取整**：手数是整数，`lots = 0` 就是不可建仓（不许"0.375 手"这种账面仓位）；
// 2. **预算 = `capital × margin_budget`**（缺省 0.9，即留 10% 缓冲）；顺序贪心 —— 给定的顺序
//    就是**优先级**（调用方按因子极端度/名单序传入），预算不够的记 `margin_budget` 剔除；
// 3. **保证金缺失 ⇒ 剔除并上报**（`margin_missing`），**绝不静默按 0 处理**
//    （按 0 处理 = 白拿一个权重，正是本缺陷要消灭的东西）；
// 4. 权重 = `lots·margin_per_lot / Σ`（保证金占比，Σ=1；不可负担者权重恰为 0）。

/// 保证金预算比缺省值（`margin_budget`）。
pub const MARGIN_BUDGET_DEFAULT: f64 = 0.9;

/// 剔除原因（落产物/报告的**稳定字符串**，改文案前先想"报告里在不在用"）。
pub const MARGIN_EXCLUDED_MISSING: &str = "margin_missing";
pub const MARGIN_EXCLUDED_MAX_NAMES: &str = "max_names";
pub const MARGIN_EXCLUDED_BUDGET: &str = "margin_budget";

/// 量化结果（与入参**等长**、下标一一对应 ⇒ 调用方无需再映射）。
#[derive(Debug, Clone, Default, PartialEq)]
pub struct MarginAllocation {
    /// 每名可负担手数（本版 0/1：一位一手；整手约束下 0 即不可建仓）
    pub lots: Vec<usize>,
    /// 量化后权重 = `lots·margin_per_lot / Σ`（Σ=1；被剔者恰为 0）
    pub weights: Vec<f64>,
    /// 被剔除的名：`(下标, 原因)`（原因见上面三个常量）
    pub excluded: Vec<(usize, &'static str)>,
    /// 实际占用保证金（元）= Σ lots·margin_per_lot
    pub margin_used: f64,
    /// 预算（元）= capital × margin_budget
    pub budget: f64,
    /// 保证金占用率 = margin_used / capital（**分母是本金不是预算** —— 报告里要说清）
    pub usage: f64,
    /// 可负担名数（lots > 0 的个数）
    pub n_affordable: usize,
}

/// 把"权重"翻译成手数与保证金权重（F-1 核心，纯函数）。
///
/// - `capital`：本金（元）；非有限/≤0 ⇒ 全部不可负担（预算 0，**不报错**：调用方负责校验）；
/// - `margin_budget`：保证金预算比（缺省 0.9；`>1` 会被夹到 1.0 并在报告里显式说明）；
/// - `margin_per_lot`：每名一手保证金（元）；`None`/非有限/≤0 ⇒ 该名 `margin_missing` 剔除；
/// - `max_names`：可选名数上限（**按入参顺序**截断，超出者 `max_names` 剔除）。
///
/// 顺序即优先级：一位一手的顺序贪心（先到先得），不做跨名重分配 ——
/// 名内加手需要先定义"名内目标权重"，本版不做（报告里明写）。
pub fn margin_quantize(
    capital: f64,
    margin_budget: f64,
    margin_per_lot: &[Option<f64>],
    max_names: Option<usize>,
) -> MarginAllocation {
    let n = margin_per_lot.len();
    let budget_ratio = if margin_budget.is_finite() {
        margin_budget.clamp(0.0, 1.0)
    } else {
        0.0
    };
    let budget = if capital.is_finite() && capital > 0.0 {
        capital * budget_ratio
    } else {
        0.0
    };
    let mut out = MarginAllocation {
        lots: vec![0usize; n],
        weights: vec![0.0; n],
        excluded: Vec::new(),
        margin_used: 0.0,
        budget,
        usage: f64::NAN,
        n_affordable: 0,
    };
    let mut used = 0.0f64;
    let mut taken = 0usize;
    for (i, slot) in margin_per_lot.iter().enumerate().take(n) {
        let m = match *slot {
            Some(v) if v.is_finite() && v > 0.0 => v,
            _ => {
                out.excluded.push((i, MARGIN_EXCLUDED_MISSING));
                continue;
            }
        };
        if max_names.map(|cap| taken >= cap).unwrap_or(false) {
            out.excluded.push((i, MARGIN_EXCLUDED_MAX_NAMES));
            continue;
        }
        if used + m <= budget {
            out.lots[i] = 1;
            used += m;
            taken += 1;
        } else {
            out.excluded.push((i, MARGIN_EXCLUDED_BUDGET));
        }
    }
    out.margin_used = used;
    out.n_affordable = out.lots.iter().filter(|l| **l > 0).count();
    if capital.is_finite() && capital > 0.0 {
        out.usage = used / capital;
    }
    if used > 0.0 {
        for (i, slot) in margin_per_lot.iter().enumerate().take(n) {
            out.weights[i] = out.lots[i] as f64 * slot.unwrap_or(0.0) / used;
        }
    }
    out
}

/// 期货连续码/合约码 → 品种代码：`C0.DCE` → `C`、`RM0.CZCE` → `RM`、`C2611.DCE` → `C`。
///
/// 口径：取交易所前的部分（`.` 前）后**去掉尾部数字**（连续码的 `0` 与合约月份都在尾部）。
/// 拿不到品种（空、纯数字）⇒ `None`（调用方按 `margin_missing` 上报，**不猜**）。
pub fn variety_of_symbol(symbol: &str) -> Option<String> {
    let base = symbol.split('.').next().unwrap_or("");
    let v: String = base
        .chars()
        .take_while(|c| !c.is_ascii_digit())
        .collect::<String>()
        .trim()
        .to_ascii_uppercase();
    if v.is_empty() { None } else { Some(v) }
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

    /// F-2 负例自证（2026-10-14）：多空合成的算术 + 两侧成本。
    /// 造 top 恒涨 / bottom 恒跌的逐期收益：`ls_ret > 0`、`ls_nav` 单调；
    /// `cost_bps=0` ⇒ 两腿净值**逐位等于** gross（新列不改旧列）；
    /// `cost_bps>0` ⇒ **两腿各自**被扣（bottom 侧不再"免成本"）且 `ls_nav_net ≤ ls_nav`。
    #[test]
    fn long_short_synthesis_charges_both_legs_and_keeps_zero_cost_bitwise() {
        let top = vec![0.20f64; 4];
        let bot = vec![-0.10f64; 4];
        let ls_ret: Vec<f64> = top.iter().zip(bot.iter()).map(|(t, b)| t - b).collect();
        assert!(ls_ret.iter().all(|x| *x > 0.0) && (ls_ret[0] - 0.30).abs() < 1e-15);
        let ls_nav = crate::alpha_bench::nav_from_returns(&ls_ret);
        assert!(
            ls_nav.windows(2).all(|w| w[1] > w[0]),
            "每期正收益 ⇒ ls_nav 必须单调：{ls_nav:?}"
        );
        let top_nav = crate::alpha_bench::nav_from_returns(&top);
        let bot_nav = crate::alpha_bench::nav_from_returns(&bot);
        let tv = vec![1.0f64; 4]; // 每期换满手
        // ① cost_bps=0 ⇒ 逐位相同（这是"新列不改既有列"的算术保证）
        assert_eq!(apply_cost_to_nav(&top_nav, &tv, 0.0), top_nav);
        assert_eq!(apply_cost_to_nav(&bot_nav, &tv, 0.0), bot_nav);
        // ② cost_bps=10（单边 0.1%）⇒ **两腿各自**扣成本（缺陷单：旧口径只建 top 侧换手）
        let top_net = apply_cost_to_nav(&top_nav, &tv, 10.0);
        let bot_net = apply_cost_to_nav(&bot_nav, &tv, 10.0);
        assert!(top_net[3] < top_nav[3], "top 腿必须被扣成本");
        assert!(
            bot_net[3] < bot_nav[3],
            "**bottom 腿也必须被扣成本**（旧口径只扣 top ⇒ 本例 bottom_net 会等于 bottom_nav）"
        );
        // ③ 展示口径 `ls_nav_net` = 两腿净净值之差，恒 ≤ gross 合成净值（本例）
        for i in 0..4 {
            let ls_nav_net = top_net[i] - bot_net[i];
            assert!(
                ls_nav_net <= ls_nav[i] + 1e-12,
                "第 {i} 期 ls_nav_net {ls_nav_net} 应 ≤ ls_nav {}（成本只减不增）",
                ls_nav[i]
            );
        }
        // ④ 成本越大净合成越低（单调性 —— 抓"成本没进"或"进错侧"）
        let hi = apply_cost_to_nav(&top_nav, &tv, 100.0);
        let hi_b = apply_cost_to_nav(&bot_nav, &tv, 100.0);
        assert!((hi[3] - hi_b[3]) < (top_net[3] - bot_net[3]));
    }

    /// F-2 时代的逐期追加列**逐字复刻**（4 列）—— 作为 Q4 的 oracle：
    /// 新实现的前 4 列必须与它**逐位**相同（"纯增量"的算术保证）。
    fn old_four(
        perf_rows: &[(usize, bool, f64, f64, f64)],
        common: &[usize],
        tv_top: &[f64],
        tv_bot: &[f64],
        cost_bps: f64,
    ) -> Vec<(f64, f64, f64, f64)> {
        let c = cost_bps / 10_000.0;
        let common_pos: std::collections::BTreeMap<usize, usize> =
            common.iter().enumerate().map(|(k, i)| (*i, k)).collect();
        let (mut ls_nav, mut nt_n, mut nb_n) = (1.0f64, 1.0f64, 1.0f64);
        let mut out: Vec<(f64, f64, f64, f64)> = Vec::new();
        for (i, (_, is_nl, t, b, _)) in perf_rows.iter().enumerate() {
            if *is_nl {
                let ft = match common_pos.get(&i) {
                    Some(k) => 1.0 - c * tv_top.get(*k).copied().unwrap_or(0.0).max(0.0),
                    None => 1.0,
                };
                let fb = match common_pos.get(&i) {
                    Some(k) => 1.0 - c * tv_bot.get(*k).copied().unwrap_or(0.0).max(0.0),
                    None => 1.0,
                };
                if !t.is_nan() {
                    nt_n *= (1.0 + t) * ft;
                }
                if !b.is_nan() {
                    nb_n *= (1.0 + b) * fb;
                }
                let lr = t - b;
                if !lr.is_nan() {
                    ls_nav *= 1.0 + lr;
                }
            }
            out.push((t - b, ls_nav, nt_n, nb_n));
        }
        out
    }

    /// Q4 夹具：6 期全非重叠，top 恒涨 / bottom 恒跌，两侧换手都非零（含一个 0 期）。
    fn q4_fixture() -> (
        Vec<(usize, bool, f64, f64, f64)>,
        Vec<usize>,
        Vec<f64>,
        Vec<f64>,
    ) {
        let rows: Vec<(usize, bool, f64, f64, f64)> = (0..6)
            .map(|i| (i, true, 0.18 + 0.01 * i as f64, -0.09, 0.002))
            .collect();
        let common: Vec<usize> = (0..6).collect();
        let tv_top = vec![1.0, 0.5, 0.0, 0.25, 1.0, 0.75];
        let tv_bot = vec![0.4, 0.0, 0.8, 0.5, 0.25, 1.0];
        (rows, common, tv_top, tv_bot)
    }

    /// Q4 判据①（零成本逐位相等）+ 判据③（**既有 4 列逐位不变**，与 F-2 oracle 对拍）。
    /// 自证能红：把新列写成 `nt_n - nb_n * (1.0 + c*tv)` 这类"另一种构造" ⇒ ① 立即红；
    /// 把 `fb_both` 的乘子塞进 `nb_n` 的累乘 ⇒ ③ 立即红（既有列被动）。
    #[test]
    fn q4_zero_cost_equals_ls_nav_net_bitwise_and_keeps_old_columns() {
        let (rows, common, tv_top, tv_bot) = q4_fixture();
        let new = perf_extras_series(&rows, &common, &tv_top, &tv_bot, 0.0);
        let old = old_four(&rows, &common, &tv_top, &tv_bot, 0.0);
        for (i, (n, o)) in new.iter().zip(old.iter()).enumerate() {
            assert_eq!(
                (n.0, n.1, n.2, n.3),
                (o.0, o.1, o.2, o.3),
                "第 {i} 期既有 4 列必须逐位不变（Q4 = 纯增量）"
            );
            assert_eq!(
                n.4,
                n.2 - n.3,
                "第 {i} 期 cost_bps=0 ⇒ ls_nav_net_both 必须**逐位**等于 ls_nav_net"
            );
        }
        // 非零成本下同样逐位锁定既有 4 列（成本路径也没被动）
        let (n10, o10) = (
            perf_extras_series(&rows, &common, &tv_top, &tv_bot, 10.0),
            old_four(&rows, &common, &tv_top, &tv_bot, 10.0),
        );
        for (i, (n, o)) in n10.iter().zip(o10.iter()).enumerate() {
            assert_eq!(
                (n.0, n.1, n.2, n.3),
                (o.0, o.1, o.2, o.3),
                "第 {i} 期既有 4 列在 cost>0 下也必须逐位不变"
            );
        }
    }

    /// Q4 判据②（正成本 ⇒ 新列 ≤ 旧列，且空腿换手单独就能驱动），外加两条方向性证据：
    /// ① 空腿成本在**旧口径**下是"对冲增益"（ls_nav_net 反而变大），在**新口径**下是净扣减；
    /// ② 成本越大新列越小（单调）—— 抓"成本没进新列"或"进错侧"。
    /// 自证能红：`fb_both` 写成 `1.0 - c*tv`（= 与 `fb` 同式）⇒ 下面 3 条断言全红。
    #[test]
    fn q4_both_leg_costs_lower_ls_nav_and_short_leg_alone_drives_it() {
        let (rows, common, tv_top, tv_bot) = q4_fixture();
        let e0 = perf_extras_series(&rows, &common, &tv_top, &tv_bot, 0.0);
        let e10 = perf_extras_series(&rows, &common, &tv_top, &tv_bot, 10.0);
        let e100 = perf_extras_series(&rows, &common, &tv_top, &tv_bot, 100.0);
        for i in 0..rows.len() {
            let old10 = e10[i].2 - e10[i].3;
            assert!(
                e10[i].4 <= e0[i].4,
                "第 {i} 期：正成本只会让「两腿成本都算」的净值变小"
            );
            assert!(
                e10[i].4 <= old10,
                "第 {i} 期 ls_nav_net_both {} 必须 ≤ ls_nav_net {old10}（两腿成本都算）",
                e10[i].4
            );
            if tv_bot[i] > 0.0 {
                assert!(
                    e10[i].4 < old10,
                    "第 {i} 期空腿有换手（tv_bot={}）⇒ 必须**严格**更小",
                    tv_bot[i]
                );
                assert!(e100[i].4 < e10[i].4, "第 {i} 期：成本越大新列越小（单调）");
            } else if tv_bot[..=i].iter().all(|x| *x == 0.0) {
                // 空腿**到该期为止**零换手 ⇒ 两口径逐位相等（空腿成本差恰为 0）
                assert_eq!(
                    e10[i].4, old10,
                    "第 {i} 期：空腿至今零换手 ⇒ 两口径必须逐位相等"
                );
            }
        }
        // 空腿前 2 期零换手 ⇒ 这两期两口径逐位相等，第 3 期起才分叉（把"等号条件"钉死）
        let tv_bot_late = vec![0.0, 0.0, 0.8, 0.5, 0.25, 1.0];
        let l10 = perf_extras_series(&rows, &common, &tv_top, &tv_bot_late, 10.0);
        for i in [0usize, 1] {
            assert_eq!(l10[i].4, l10[i].2 - l10[i].3);
        }
        assert!(
            l10[2].4 < l10[2].2 - l10[2].3,
            "第 3 期空腿开始换手 ⇒ 必须分叉"
        );
        // ② 只动空腿（top 侧零换手）：旧口径 = 对冲增益（变大）；新口径 = 净扣减（变小）
        let tv_top0 = vec![0.0f64; rows.len()];
        let (o0, o10) = (
            perf_extras_series(&rows, &common, &tv_top0, &tv_bot, 0.0),
            perf_extras_series(&rows, &common, &tv_top0, &tv_bot, 10.0),
        );
        let last = rows.len() - 1;
        assert!(
            o10[last].2 - o10[last].3 > o0[last].2 - o0[last].3,
            "旧口径（两腿各自扣成本后做差）：空腿成本是**对冲增益** ⇒ ls_nav_net 变大"
        );
        assert!(
            o10[last].4 < o0[last].4,
            "新口径（两腿成本都算）：空腿成本是**净扣减** ⇒ ls_nav_net_both 必须变小"
        );
    }

    /// F-1 负例自证（2026-10-14）：预算贪心 + 整手。
    /// ① `capital=10000` + 4 名各 2500 保证金 ⇒ **至多 3 名**（4 手 = 10000 > 9000 预算），
    ///    被剔的是第 4 名且原因必须是 `margin_budget`；
    /// ② `capital=100000` ⇒ 4 名**全可负担**（预算 90000 ≫ 10000）。
    #[test]
    fn margin_quantize_respects_budget_and_lots() {
        let m = vec![Some(2500.0); 4];
        let a = margin_quantize(10_000.0, MARGIN_BUDGET_DEFAULT, &m, None);
        assert_eq!(a.budget, 9000.0);
        assert_eq!(a.n_affordable, 3, "9000 预算只能装 3 手 2500");
        assert_eq!(a.lots, vec![1, 1, 1, 0]);
        assert_eq!(a.margin_used, 7500.0);
        assert!((a.usage - 0.75).abs() < 1e-12, "占用率实得 {}", a.usage);
        assert_eq!(a.excluded, vec![(3usize, MARGIN_EXCLUDED_BUDGET)]);
        // 权重 = lots·margin / Σ ⇒ 3 名各 1/3，被剔者恰为 0
        assert!((a.weights.iter().sum::<f64>() - 1.0).abs() < 1e-12);
        assert!(a.weights[..3].iter().all(|w| (w - 1.0 / 3.0).abs() < 1e-12));
        assert_eq!(a.weights[3], 0.0);

        let b = margin_quantize(100_000.0, MARGIN_BUDGET_DEFAULT, &m, None);
        assert_eq!(b.n_affordable, 4, "10 万本金下 4 名全可负担");
        assert!(b.excluded.is_empty());
        assert_eq!(b.margin_used, 10_000.0);
        assert!((b.usage - 0.1).abs() < 1e-12);
    }

    /// F-1：**缺保证金 ⇒ 剔除并上报**（不静默按 0 处理 —— 按 0 处理会白送一个权重）。
    /// 另覆盖：`max_names` 截断、非 1 手保证金导致顺序性、空名单、本金非法、`margin_budget>1` 夹紧。
    #[test]
    fn margin_quantize_reports_missing_and_caps_names() {
        let m = vec![Some(2216.0), None, Some(2647.7), Some(2568.0)];
        let a = margin_quantize(10_000.0, 0.9, &m, None);
        // 9000 预算：2216 → 余 6784；2647.7 → 余 4136.3；2568 → 余 1568.3
        assert_eq!(a.lots, vec![1, 0, 1, 1]);
        assert_eq!(a.n_affordable, 3);
        assert_eq!(a.excluded, vec![(1usize, MARGIN_EXCLUDED_MISSING)]);
        assert_eq!(a.weights[1], 0.0, "缺保证金的名权重必须恰为 0");

        // max_names=2 ⇒ 第 3、4 名（即使买得起）被 `max_names` 剔，原因不许写成预算不够
        let b = margin_quantize(10_000.0, 0.9, &m, Some(2));
        assert_eq!(b.lots, vec![1, 0, 1, 0]);
        assert_eq!(
            b.excluded,
            vec![
                (1usize, MARGIN_EXCLUDED_MISSING),
                (3usize, MARGIN_EXCLUDED_MAX_NAMES)
            ]
        );

        // 空名单 ⇒ 不 panic、不产出名数；占用率**定义良好**（一分钱没占 ⇒ 0.0）
        let e = margin_quantize(10_000.0, 0.9, &[], None);
        assert_eq!(e.n_affordable, 0);
        assert!(e.excluded.is_empty());
        assert_eq!(e.usage, 0.0);
        // 本金非法（≤0/NaN）⇒ 占用率**无定义**（NaN，不给 0 —— 0 会被读成"安全"）
        for cap in [0.0, f64::NAN, -1.0] {
            let z = margin_quantize(cap, 0.9, &[Some(100.0)], None);
            assert_eq!(z.n_affordable, 0, "本金 {cap} 不该买得起任何东西");
            assert_eq!(z.excluded, vec![(0usize, MARGIN_EXCLUDED_BUDGET)]);
            assert!(z.usage.is_nan(), "本金非法 ⇒ 占用率无定义");
        }
        let zero_margin = margin_quantize(10_000.0, 0.9, &[Some(0.0)], None);
        assert_eq!(
            zero_margin.excluded,
            vec![(0usize, MARGIN_EXCLUDED_MISSING)]
        );
        // margin_budget > 1 会被夹到 1.0（预算不得超过本金 —— 这是保证金，不是杠杆上限参数）
        let over = margin_quantize(1000.0, 3.0, &[Some(1000.0)], None);
        assert_eq!(over.budget, 1000.0);
        assert_eq!(over.n_affordable, 1);
    }

    /// F-1：连续码 → 品种。真库实测：C≈2216 / SA≈2266 / FG≈2568 / RM≈2648（元/手）。
    #[test]
    fn variety_from_symbol_strips_exchange_and_trailing_digits() {
        assert_eq!(variety_of_symbol("C0.DCE").as_deref(), Some("C"));
        assert_eq!(variety_of_symbol("RM0.CZCE").as_deref(), Some("RM"));
        assert_eq!(variety_of_symbol("CS0.DCE").as_deref(), Some("CS"));
        assert_eq!(variety_of_symbol("C2611.DCE").as_deref(), Some("C"));
        assert_eq!(variety_of_symbol("MA2701.CZCE").as_deref(), Some("MA"));
        // 拿不到品种 ⇒ None（调用方按 margin_missing 上报，不猜）
        assert_eq!(variety_of_symbol("000300.SH"), None);
        assert_eq!(variety_of_symbol(""), None);
        assert_eq!(variety_of_symbol("2611.DCE"), None);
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
