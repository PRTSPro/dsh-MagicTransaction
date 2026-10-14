//! S6 评估层 —— rank IC/IR、分层组合、随机对照、严格门、因子指纹、run 产物。
//!
//! 口径（与设计文档 §7 对齐）：
//! - **远期收益**：`adj_open[t+1+H] / adj_open[t+1] - 1`（后复权开盘 = **总收益**，含除权除息；
//!   入场价取信号后第一可成交价，避免"T 日收盘信号用 T 日收盘价买入"的一根 bar 前视）。
//! - **有效样本**：因子值有限 ∧ 收益有限 ∧ `in_universe` ∧ **入场日可交易**（原始价非一字板、非停牌）
//!   ∧ 当日截面样本数 ≥ `min_names`。缺样本**丢弃**，绝不填 0。
//! - **rank IC**：逐日对因子值与收益各自求秩后的 Pearson（Spearman）；`min_names` 不足的日期整日丢弃。
//! - **随机对照**：截面内 shuffle（同统计包络的无信息因子），默认 5 seeds / base_seed=42；
//!   严格门用**配对**单样本 t（逐日 `IC_alpha − IC_random`）。
//! - **多重检验**：v1 **只报不做**（输出 `n_trials` 与显式声明），全量 462 时再上 deflated/BH。
//!
//! 指纹：`sha256(id ‖ 0x1f ‖ formula_text ‖ 0x1f ‖ OPSET_VERSION)`。**自己实现 SHA-256**，
//! 因为仓规禁止给 md_tools 新增依赖（引依赖会触发 DuckDB C++ 冷编）。
use crate::alpha_ops::Grid;
use std::collections::BTreeMap;

pub const MIN_NAMES_DEFAULT: usize = 5;
pub const GROUPS_DEFAULT: usize = 5;
pub const RANDOM_SEEDS_DEFAULT: usize = 5;
pub const BASE_SEED_DEFAULT: u64 = 42;
pub const MIN_IC_COUNT_DEFAULT: usize = 30;
/// 宽松门阈值（参考仓 `bench_runner.categorise`）
pub const ALIVE_IC_MEAN: f64 = 0.02;
pub const ALIVE_POS_RATIO: f64 = 0.55;
pub const ALIVE_T: f64 = 2.0;
/// 严格门默认阈值：纵切 23 个用 2.0；**全量 462 时强制 3.5**（Harvey-Liu-Zhu 2016）
pub const STRICT_T_DEFAULT: f64 = 2.0;
pub const STRICT_T_FULL_ZOO: f64 = 3.5;

// ════════════════════════════════════════════════════════════════ SHA-256（无依赖实现）

const K256: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

/// 标准 SHA-256（FIPS 180-4），用于因子指纹。自实现以避免新增依赖。
pub fn sha256_hex(data: &[u8]) -> String {
    let mut h: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
        0x5be0cd19,
    ];
    let mut msg = data.to_vec();
    let bit_len = (data.len() as u64) * 8;
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());

    for chunk in msg.chunks(64) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                chunk[4 * i],
                chunk[4 * i + 1],
                chunk[4 * i + 2],
                chunk[4 * i + 3],
            ]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let (mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh) =
            (h[0], h[1], h[2], h[3], h[4], h[5], h[6], h[7]);
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let t1 = hh
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K256[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let t2 = s0.wrapping_add(maj);
            hh = g;
            g = f;
            f = e;
            e = d.wrapping_add(t1);
            d = c;
            c = b;
            b = a;
            a = t1.wrapping_add(t2);
        }
        for (i, v) in [a, b, c, d, e, f, g, hh].iter().enumerate() {
            h[i] = h[i].wrapping_add(*v);
        }
    }
    h.iter().map(|x| format!("{x:08x}")).collect()
}

/// 因子指纹：id + 公式文本 + 算子核版本。**算子语义一改（OPSET_VERSION 递增）指纹即变**，
/// 历史 IC 报告自动失效，不会出现"报告说 alive、今天复现不出来"却查不出原因。
pub fn fingerprint(id: &str, formula_text: &str, opset_version: &str) -> String {
    let mut s = String::with_capacity(id.len() + formula_text.len() + 32);
    s.push_str(id);
    s.push('\u{1f}');
    s.push_str(formula_text);
    s.push('\u{1f}');
    s.push_str(opset_version);
    sha256_hex(s.as_bytes())
}

// ════════════════════════════════════════════════════════════════ 远期收益与有效样本

/// 远期收益 `adj_open[t+1+H] / adj_open[t+1] - 1`；任一端缺失或入场日不可交易 ⇒ NaN。
///
/// `tradable` = 可交易性遮罩（1.0 可交易 / NaN 不可交易），按**入场日**（t+1）判定。
pub fn forward_returns(adj_open: &Grid, tradable: &Grid, h: usize) -> Grid {
    let (nd, nc) = (adj_open.n_dates, adj_open.n_codes);
    let mut out = Grid::new(nd, nc);
    if h == 0 {
        return out;
    }
    for c in 0..nc {
        let base = c * nd;
        for t in 0..nd {
            let entry = t + 1;
            let exit = t + 1 + h;
            if exit >= nd {
                continue;
            }
            let (p0, p1) = (adj_open.data[base + entry], adj_open.data[base + exit]);
            let tradable_ok = tradable.data[base + entry] == 1.0;
            if p0.is_nan() || p1.is_nan() || p0 <= 0.0 || !tradable_ok {
                continue;
            }
            out.data[base + t] = p1 / p0 - 1.0;
        }
    }
    out
}

/// 逐日 rank IC（Spearman）：两侧各自求秩后的 Pearson；有效名数 < `min_names` 的日期丢弃。
/// 返回 (日期下标, IC) 序列（只含可用日期）。
///
/// `keep` = **评估日掩码**（`--limit-days` 采样）：`None` = 全部日期。
/// ⚠️ 掩码只决定"哪天进统计"，**不影响时间轴与窗口**（见 `alpha_panel::assemble` 的 R-01 说明）。
pub fn ic_series(
    factor: &Grid,
    ret: &Grid,
    min_names: usize,
    keep: Option<&[bool]>,
) -> Vec<(usize, f64)> {
    let nd = factor.n_dates;
    let nc = factor.n_codes;
    let mut out = Vec::new();
    let mut fx: Vec<f64> = vec![f64::NAN; nc];
    let mut ry: Vec<f64> = vec![f64::NAN; nc];
    for d in 0..nd {
        if keep.map(|k| !k[d]).unwrap_or(false) {
            continue;
        }
        let mut n = 0usize;
        for c in 0..nc {
            let (a, b) = (factor.at(c, d), ret.at(c, d));
            if a.is_nan() || b.is_nan() {
                fx[c] = f64::NAN;
                ry[c] = f64::NAN;
            } else {
                fx[c] = a;
                ry[c] = b;
                n += 1;
            }
        }
        if n < min_names {
            continue;
        }
        crate::alpha_ops::cross_rank_slice(&mut fx);
        crate::alpha_ops::cross_rank_slice(&mut ry);
        // Pearson on ranks
        let mut mx = 0.0;
        let mut my = 0.0;
        for c in 0..nc {
            if !fx[c].is_nan() {
                mx += fx[c];
                my += ry[c];
            }
        }
        mx /= n as f64;
        my /= n as f64;
        let (mut cov, mut vx, mut vy) = (0.0, 0.0, 0.0);
        for c in 0..nc {
            if !fx[c].is_nan() {
                let dx = fx[c] - mx;
                let dy = ry[c] - my;
                cov += dx * dy;
                vx += dx * dx;
                vy += dy * dy;
            }
        }
        if vx <= 0.0 || vy <= 0.0 {
            continue; // 秩完全并列 ⇒ 相关无定义
        }
        out.push((d, cov / (vx.sqrt() * vy.sqrt())));
    }
    out
}

#[derive(Debug, Clone, Default)]
pub struct IcStats {
    pub n: usize,
    pub ic_mean: f64,
    pub ic_std: f64,
    pub ic_positive_ratio: f64,
    pub t: f64,
    pub ir: f64,
}

pub fn stats(series: &[(usize, f64)]) -> IcStats {
    let n = series.len();
    if n == 0 {
        return IcStats::default();
    }
    let vals: Vec<f64> = series.iter().map(|(_, v)| *v).collect();
    let mean = vals.iter().sum::<f64>() / n as f64;
    let std = if n > 1 {
        (vals.iter().map(|v| (v - mean) * (v - mean)).sum::<f64>() / (n - 1) as f64).sqrt()
    } else {
        0.0
    };
    let pos = vals.iter().filter(|v| **v > 0.0).count() as f64 / n as f64;
    // ⚠️ 零方差（每天都一样）**不是**"没有效应"：
    //   mean == 0 ⇒ t = 0；mean ≠ 0 且样本够 ⇒ **±inf**（完美一致）；样本太少 ⇒ NaN。
    // 旧实现一律给 `0.0`，会把"数值上完美一致的效应"判成无效应（R-11 写测试时抓到）。
    let t = if std > 0.0 {
        mean / (std / (n as f64).sqrt())
    } else if mean == 0.0 {
        0.0
    } else if n >= MIN_T_ZERO_VAR_N {
        if mean > 0.0 {
            f64::INFINITY
        } else {
            f64::NEG_INFINITY
        }
    } else {
        f64::NAN
    };
    // IR 在零方差下无定义（0/0）⇒ NaN（不给 0 也不给 inf）
    let ir = if std > 0.0 { mean / std } else { f64::NAN };
    IcStats {
        n,
        ic_mean: mean,
        ic_std: std,
        ic_positive_ratio: pos,
        t,
        ir,
    }
}

/// 单样本 t（`series` 已是逐日差值）。
pub fn paired_t(diff: &[(usize, f64)]) -> (f64, usize) {
    let s = stats(diff);
    (s.t, s.n)
}

/// 零方差时给"无限显著"所需的最小样本数（低于它判 NaN —— 别让 2~3 个点装成铁证）
pub const MIN_T_ZERO_VAR_N: usize = 5;

// ════════════════════════════════════════════════════════════════ 随机对照（截面内 shuffle）

fn lcg(state: &mut u64) -> u64 {
    *state = state
        .wrapping_mul(6364136223846793005)
        .wrapping_add(1442695040888963407);
    *state
}

/// 逐日截面内 shuffle：非有限值钉住不动，其余值的**位置**做随机排列。
/// 这样随机因子与真因子有**完全相同的缺失结构与截面分布**（只有信息被抹掉）。
pub fn shuffle_within_rows(f: &Grid, seed: u64) -> Grid {
    let (nd, nc) = (f.n_dates, f.n_codes);
    let mut out = f.clone();
    let mut state = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
    let mut pos: Vec<usize> = Vec::with_capacity(nc);
    let mut vals: Vec<f64> = Vec::with_capacity(nc);
    for d in 0..nd {
        pos.clear();
        vals.clear();
        for c in 0..nc {
            let v = f.at(c, d);
            if !v.is_nan() {
                pos.push(c);
                vals.push(v);
            }
        }
        let m = vals.len();
        if m < 2 {
            continue;
        }
        // 洗的是**取值**（位置固定），写回原位置 —— 不是洗位置（那会变成自我赋值）
        for i in 0..m {
            let j = i + (lcg(&mut state) >> 33) as usize % (m - i);
            vals.swap(i, j);
        }
        for i in 0..m {
            out.set(pos[i], d, vals[i]);
        }
    }
    out
}

/// 随机对照的 IC 序列：多次 shuffle 后**逐日取均值**，且只保留所有 seed 都有效的日期
/// （与参考仓 `compute_random_ic_series` 的 inner-join 语义一致）。
pub fn random_ic_series(
    factor: &Grid,
    ret: &Grid,
    min_names: usize,
    seeds: usize,
    base_seed: u64,
    keep: Option<&[bool]>,
) -> Vec<(usize, f64)> {
    let mut acc: BTreeMap<usize, (f64, usize)> = BTreeMap::new();
    for s in 0..seeds {
        let sh = shuffle_within_rows(factor, base_seed.wrapping_add(s as u64));
        for (d, v) in ic_series(&sh, ret, min_names, keep) {
            let e = acc.entry(d).or_insert((0.0, 0));
            e.0 += v;
            e.1 += 1;
        }
    }
    acc.into_iter()
        .filter(|(_, (_, k))| *k == seeds) // 只保留全部 seed 都出现的日期
        .map(|(d, (sum, k))| (d, sum / k as f64))
        .collect()
}

/// 逐日配对差 `IC_alpha − IC_random`（只保留两边都有的日期）。
pub fn paired_diff(alpha: &[(usize, f64)], random: &[(usize, f64)]) -> Vec<(usize, f64)> {
    let r: BTreeMap<usize, f64> = random.iter().copied().collect();
    alpha
        .iter()
        .filter_map(|(d, v)| r.get(d).map(|rv| (*d, *v - *rv)))
        .collect()
}

// ════════════════════════════════════════════════════════════════ 分层组合

#[derive(Debug, Clone, Default)]
pub struct GroupResult {
    /// 参与评估的日期下标（升序）
    pub dates: Vec<usize>,
    /// 逐日各组等权收益（组内无成员 ⇒ NaN）
    pub group_returns: Vec<(usize, Vec<f64>)>,
    /// 逐日各组**累计**净值
    pub nav_by_date: Vec<(usize, Vec<f64>)>,
    /// 各组期末净值（全程无成员的组保持 1.0）
    pub nav_final: Vec<f64>,
    /// 全程没有任何成员的组（退化截面：并列过多 / 因子近恒值）
    pub empty_groups: Vec<usize>,
    /// 极差 = `nav_final[last] - nav_final[first]`，**只用非空组**；
    /// 非空组 < 2 时 = NaN（R-09：旧实现固定用第 0 与第 G-1 组，退化截面下这两组可能是空的
    /// ⇒ 极差恒 0，看起来"中性"其实根本没分出来）
    pub spread: f64,
    /// 极差实际用的是哪两组（透明化）
    pub spread_groups: Option<(usize, usize)>,
    /// 非空组个数
    pub n_groups_used: usize,
    /// 组序号与组收益的 Spearman 单调性（只用非空组；非空组 < 2 ⇒ NaN）
    pub monotonicity: f64,
}

/// 按**平均秩**分桶：返回每个（已按因子值升序排好的）样本的组号，并列同组。
///
/// 与 pandas `qcut(q, duplicates="drop")` 的关系（2026-10-08 批3b 实测，10 样本 × 5 组）：
///   · **非退化截面**（无并列 / 少量并列 / 并列恰落在桶边界）⇒ **逐格一致**（5 种模式全 100%）
///   · **重并列**（如 4 个 1 + 6 个 2）⇒ **分区一致、组号不同**（本仓 {1,3}，qcut {0,1}）
///   · **恒值截面** ⇒ qcut 整体 NaN（无法分箱），本仓把全部名字放进同一个中间组
/// 本仓约定：组号按平均秩给（保持 0..G-1 的固定语义），**空组显式上报**，
/// 不做 qcut 的 bin 合并 —— 差异已登记在 `alpha/LICENSE-NOTICE.md` 与对拍记录。
pub fn assign_groups(sorted_pairs: &[(f64, f64)], groups: usize) -> Vec<usize> {
    let n = sorted_pairs.len();
    let mut out = vec![0usize; n];
    if n == 0 || groups == 0 {
        return out;
    }
    let mut i = 0usize;
    while i < n {
        let mut j = i + 1;
        while j < n && sorted_pairs[j].0 == sorted_pairs[i].0 {
            j += 1;
        }
        let avg_pos = (i as f64 + j as f64 - 1.0) / 2.0; // 0-based 平均位置
        let mut g = ((avg_pos + 0.5) / n as f64 * groups as f64).floor() as usize;
        if g >= groups {
            g = groups - 1;
        }
        for slot in out.iter_mut().take(j).skip(i) {
            *slot = g;
        }
        i = j;
    }
    out
}

/// 等权分位组合：逐日按因子值排序分 `groups` 组（**并列同组**），组收益 = 组内远期收益等权均值；
/// 净值 = 累乘。空组显式上报；极差只用非空极端组（见 `GroupResult::spread`）。
pub fn group_equity(
    factor: &Grid,
    ret: &Grid,
    groups: usize,
    min_names: usize,
    keep: Option<&[bool]>,
) -> GroupResult {
    let nd = factor.n_dates;
    let nc = factor.n_codes;
    let mut res = GroupResult::default();
    if groups < 2 {
        return res;
    }
    let mut nav = vec![1.0f64; groups];
    let mut group_ret_series: Vec<Vec<f64>> = vec![Vec::new(); groups];
    let mut ever_used = vec![false; groups];
    for d in 0..nd {
        // 评估日掩码：只决定哪天算一期（净值只在被保留的日期上复利）
        if keep.map(|k| !k[d]).unwrap_or(false) {
            continue;
        }
        let mut pairs: Vec<(f64, f64)> = Vec::new();
        for c in 0..nc {
            let (a, b) = (factor.at(c, d), ret.at(c, d));
            if !a.is_nan() && !b.is_nan() {
                pairs.push((a, b));
            }
        }
        if pairs.len() < min_names {
            continue;
        }
        pairs.sort_by(|x, y| x.0.partial_cmp(&y.0).unwrap_or(std::cmp::Ordering::Equal));
        let assigned = assign_groups(&pairs, groups);
        let mut gret = vec![0.0f64; groups];
        let mut gcnt = vec![0usize; groups];
        for (k, g) in assigned.iter().enumerate() {
            gret[*g] += pairs[k].1;
            gcnt[*g] += 1;
        }
        res.dates.push(d);
        let mut day_ret = vec![f64::NAN; groups];
        for g in 0..groups {
            if gcnt[g] > 0 {
                let r = gret[g] / gcnt[g] as f64;
                nav[g] *= 1.0 + r;
                group_ret_series[g].push(r);
                day_ret[g] = r;
                ever_used[g] = true;
            } else {
                // 空组当日不参与复利；收益序列记 NaN（不再伪装成 0.0）
                group_ret_series[g].push(f64::NAN);
            }
        }
        res.group_returns.push((d, day_ret));
        res.nav_by_date.push((d, nav.clone()));
    }
    if res.dates.is_empty() {
        return res;
    }
    res.nav_final = nav.clone();
    res.empty_groups = (0..groups).filter(|g| !ever_used[*g]).collect();
    res.n_groups_used = groups - res.empty_groups.len();
    let used: Vec<usize> = (0..groups).filter(|g| ever_used[*g]).collect();
    if used.len() >= 2 {
        let (lo, hi) = (used[0], used[used.len() - 1]);
        res.spread = nav[hi] - nav[lo];
        res.spread_groups = Some((lo, hi));
    } else {
        // 退化截面：不许给"看起来中性"的 0
        res.spread = f64::NAN;
    }
    if used.len() >= 2 {
        let mut ord: Vec<f64> = used.iter().map(|g| *g as f64 + 1.0).collect();
        let mut means: Vec<f64> = used
            .iter()
            .map(|g| {
                let v: Vec<f64> = group_ret_series[*g]
                    .iter()
                    .copied()
                    .filter(|x| !x.is_nan())
                    .collect();
                v.iter().sum::<f64>() / v.len() as f64
            })
            .collect();
        crate::alpha_ops::cross_rank_slice(&mut ord);
        crate::alpha_ops::cross_rank_slice(&mut means);
        let n = used.len() as f64;
        let (mut cov, mut vx, mut vy) = (0.0, 0.0, 0.0);
        let m = 0.5 + 0.5 / n;
        for i in 0..used.len() {
            let (dx, dy) = (ord[i] - m, means[i] - m);
            cov += dx * dy;
            vx += dx * dx;
            vy += dy * dy;
        }
        res.monotonicity = if vx > 0.0 && vy > 0.0 {
            cov / (vx.sqrt() * vy.sqrt())
        } else {
            f64::NAN
        };
    } else {
        res.monotonicity = f64::NAN;
    }
    res
}

// ════════════════════════════════════════════════════════════════ 门与分类

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LooseCategory {
    Alive,
    Reversed,
    /// F-5（2026-10-14）：**因子根本算不出值**（`ic_count == 0`）—— 与"算了但无效"（`Dead`）**分开**。
    ///
    /// 起因（生产模式实测）：期货面板 `amount` 列全 NULL ⇒ 31 条 amount 族因子 `ic_count == 0`，
    /// 旧实现与"算了但 IC 不显著"一起判 `dead` ⇒ 「无效」从 151 虚增到 **182（+20%）**。
    /// 两者修法完全不同：`unavailable` 是**数据/依赖问题**（缺列、全 NULL、装配空），
    /// `dead` 是**结论**（算了、有值、就是没用）。
    Unavailable,
    Dead,
}

impl LooseCategory {
    pub fn as_str(&self) -> &'static str {
        match self {
            LooseCategory::Alive => "alive",
            LooseCategory::Reversed => "reversed",
            LooseCategory::Unavailable => "unavailable",
            LooseCategory::Dead => "dead",
        }
    }
}

/// 宽松门分类（判序，F-5 起）：
/// ① `ic_count == 0` ⇒ **unavailable** —— 注意"不是 `min_ic_count` 阈值造成的"：
///    阈值只能把"有值但天数少"的压成 ②，**不可能**把 `ic_count` 压到 0；
/// ② `0 < ic_count < min_ic_count` ⇒ `Dead`（与严格门的 `noise` 对齐：天数不足，但仍属"算了"）；
/// ③ 其余照参考仓阈值判 `Alive` / `Reversed` / `Dead`。
///
/// ⚠️ ①②③ 三档**不许合并**：合并 ①③ 就是本次要修的缺陷（无效数虚增），
/// 合并 ②③ 会把"新因子刚上、天数还少"读成"已失效"。
pub fn categorise_loose(s: &IcStats, min_ic_count: usize) -> LooseCategory {
    if s.n == 0 {
        return LooseCategory::Unavailable;
    }
    if s.n < min_ic_count {
        return LooseCategory::Dead;
    }
    if s.ic_mean > ALIVE_IC_MEAN && s.ic_positive_ratio >= ALIVE_POS_RATIO && s.t.abs() > ALIVE_T {
        LooseCategory::Alive
    } else if s.ic_mean < -ALIVE_IC_MEAN && s.t.abs() > ALIVE_T {
        LooseCategory::Reversed
    } else {
        LooseCategory::Dead
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StrictCategory {
    ConfirmedAlive,
    TrainOnly,
    ReversedStrict,
    Noise,
}

impl StrictCategory {
    pub fn as_str(&self) -> &'static str {
        match self {
            StrictCategory::ConfirmedAlive => "confirmed_alive",
            StrictCategory::TrainOnly => "train_only",
            StrictCategory::ReversedStrict => "reversed_strict",
            StrictCategory::Noise => "noise",
        }
    }
}

/// 严格门分类（照参考仓 `categorise_strict` 的判序）：
/// ① IC 天数 < `min_ic_count` ⇒ noise；② 全样本配对 t ≤ −thr ⇒ reversed_strict；
/// ③ 无 OOS 且 t ≥ thr ⇒ confirmed_alive；④ 有 OOS：test 反号 ⇒ reversed_strict，
/// train < thr ⇒ noise，test ≥ thr ⇒ confirmed_alive，否则 train_only。
pub fn categorise_strict(
    ic_count: usize,
    t_full: f64,
    t_train: Option<f64>,
    t_test: Option<f64>,
    thr: f64,
    min_ic_count: usize,
) -> StrictCategory {
    if ic_count < min_ic_count {
        return StrictCategory::Noise;
    }
    if t_full <= -thr {
        return StrictCategory::ReversedStrict;
    }
    match (t_train, t_test) {
        (None, None) => {
            if t_full >= thr {
                StrictCategory::ConfirmedAlive
            } else {
                StrictCategory::Noise
            }
        }
        (Some(tr), Some(te)) => {
            if te <= -thr {
                StrictCategory::ReversedStrict
            } else if tr < thr {
                StrictCategory::Noise
            } else if te >= thr {
                StrictCategory::ConfirmedAlive
            } else {
                StrictCategory::TrainOnly
            }
        }
        _ => StrictCategory::Noise,
    }
}

/// 多折 OOS：把逐日配对差**按时间等分成 `n_folds` 个连续块**，第 i 块为测试、
/// 其前所有块合并为训练（**扩张窗口**）。
///
/// 为什么需要（R-11）：单次 70/30 切分只是**一次抽样** —— 换一个切点结论就可能翻转，
/// 而报告只给一个 t，读者无法判断稳定性。多折给出"每折都为正吗 / 中位数多少"。
#[derive(Debug, Clone, Copy, Default)]
pub struct FoldStat {
    /// 该折测试段（块内）的配对 t
    pub test_t: f64,
    /// 该折训练段（块之前的全部）的配对 t；训练段 < 2 个点 ⇒ NaN
    pub train_t: f64,
    pub n_test: usize,
}

pub fn fold_stats(diff: &[(usize, f64)], n_folds: usize) -> Vec<FoldStat> {
    let n = diff.len();
    let mut out = Vec::new();
    if n_folds < 2 || n < n_folds * 2 {
        return out;
    }
    let block = n / n_folds;
    for i in 1..=n_folds {
        // 第 i 折测试段 = [start, end)，最后一折吃掉余数
        let start = (i - 1) * block;
        let end = if i == n_folds { n } else { i * block };
        let test = &diff[start..end];
        let train = &diff[..start];
        out.push(FoldStat {
            test_t: paired_t(test).0,
            train_t: if train.len() >= 2 {
                paired_t(train).0
            } else {
                f64::NAN
            },
            n_test: test.len(),
        });
    }
    out
}

/// 多折版严格门分类（判序，R-11）：
/// ① IC 天数不足 ⇒ noise；② 全样本配对 t ≤ −thr ⇒ reversed_strict；
/// ③ **任一折测试 t ≤ −thr ⇒ reversed_strict**（存在反号证据，不因中位数为正就放过）；
/// ④ 各折测试 t 的**中位数** ≥ thr ⇒ confirmed_alive；
/// ⑤ 末折训练段 ≥ thr 而测试段不达标 ⇒ train_only；⑥ 其余 ⇒ noise。
pub fn categorise_strict_folds(
    ic_count: usize,
    t_full: f64,
    folds: &[FoldStat],
    thr: f64,
    min_ic_count: usize,
) -> StrictCategory {
    if ic_count < min_ic_count {
        return StrictCategory::Noise;
    }
    if t_full <= -thr {
        return StrictCategory::ReversedStrict;
    }
    if folds.is_empty() {
        return if t_full >= thr {
            StrictCategory::ConfirmedAlive
        } else {
            StrictCategory::Noise
        };
    }
    if folds.iter().any(|f| f.test_t <= -thr) {
        return StrictCategory::ReversedStrict;
    }
    let mut ts: Vec<f64> = folds.iter().map(|f| f.test_t).collect();
    ts.sort_by(f64::total_cmp);
    let median = if ts.len() % 2 == 1 {
        ts[ts.len() / 2]
    } else {
        (ts[ts.len() / 2 - 1] + ts[ts.len() / 2]) / 2.0
    };
    if median >= thr {
        return StrictCategory::ConfirmedAlive;
    }
    let last_train = folds.last().map(|f| f.train_t).unwrap_or(f64::NAN);
    if last_train >= thr {
        return StrictCategory::TrainOnly;
    }
    StrictCategory::Noise
}

/// 数据域指纹（R-13）：**同一因子在不同池/样本/窗口上跑出的结论可能相反**，
/// 只带"定义 + OPSET"的指纹无法追责（"报告说 alive、今天复现不出"查不出是数据域变了）。
pub fn domain_fingerprint(domain: &str) -> String {
    sha256_hex(domain.as_bytes())
}

/// run 指纹 = 定义指纹 ⊕ 数据域指纹（两个域任一变化都必须换指纹）。
pub fn run_fingerprint(def_fp: &str, domain_fp: &str) -> String {
    let mut s = String::with_capacity(def_fp.len() + domain_fp.len() + 1);
    s.push_str(def_fp);
    s.push('\u{1f}');
    s.push_str(domain_fp);
    sha256_hex(s.as_bytes())
}

/// R-10 的 p / q / reject 三列在 `rows.csv` 里的落盘片段（**恰好 3 个字段**）。
///
/// 🔴 回归（2026-10-14 实测）：无 p 值时早前写的是 `",,"` —— **2 个逗号 = 2 个空字段**，
/// 而表头有 `p_value / q_bh / reject_bh` **三列** ⇒ 非 `--strict` 的 run 每行只有 63 个字段：
/// `domain_fingerprint` 被读成 `reject_bh`、末列 `fingerprint` 整列消失
/// （生产模式把 `reject_bh` 读成"指纹哈希"并据此怀疑列错位，根因就在这里）。
/// 抽成纯函数是为了让"字段数恒为 3"可被单测钉住（写死在 `bench_run` 里没法回归）。
pub fn csv_pq_block(pq: Option<(f64, f64)>, fdr_alpha: f64) -> String {
    match pq {
        Some((p, q)) if !p.is_nan() => {
            // ⚠️ p 常小到 1e-20，`{:.6}` 会显示成 0.000000（与"真的 0"无法区分）⇒ 科学计数法
            format!(",{p:.6e},{q:.6e},{}", if q <= fdr_alpha { 1 } else { 0 })
        }
        _ => ",,,".to_string(),
    }
}

/// R-14：保留最新的 `keep` 个 run，返回**应当删除**的下标（升序）。
///
/// 安全约定：`keep == 0` ⇒ **一个都不删**（防止把"忘传参数"变成"清空全部产物"）；
/// run 数量 ≤ keep ⇒ 空。排序键为创建时间；**并列时以下标大者为新**（确定性）。
pub fn select_prune(created_unix: &[i64], keep: usize) -> Vec<usize> {
    let n = created_unix.len();
    if keep == 0 || n <= keep {
        return Vec::new();
    }
    let mut idx: Vec<usize> = (0..n).collect();
    idx.sort_by(|a, b| {
        created_unix[*a]
            .cmp(&created_unix[*b])
            .then_with(|| a.cmp(b))
    });
    let cut = n - keep;
    let mut del = idx[..cut].to_vec();
    del.sort_unstable();
    del
}

// ════════════════════════════════════════════════════════════════ 组合视角（P0）
//
// 看板级"这因子能不能交易"要看三件事：**持仓是什么 / 换手多高 / 绩效如何**。
// 这三件都依赖"逐日入选名单"，而旧实现把它算在 `group_equity` 内部**用完即丢** ⇒ 无法算换手，
// 也给不出"照单执行"的清单。这里把名单抽成独立产物。

/// F-7（2026-10-14）：**池宽 × 分组数**的统计功效读数 —— 池太窄时"组合"其实是单标的。
///
/// 起因（生产模式实测）：`--groups 5` 遇到 4 只标的 ⇒ `assign_groups` 平均秩分桶后
/// **每组恒 1 只**（实测 `hold_n_top = 1.00`），于是 `perf_ann_top` / `perf_ann_bottom`
/// 是"排名第一那一个合约"的收益，而报告没有任何提示（同一个 `min60` 因子：
/// 8 只池 top 年化 +9.5%、4 只池 −2.1% ⇒ 单票特质风险 100% 主导）。
///
/// ⚠️ **只警告，不自动改 `groups`**：改分组数等于改用户口径（历史 run 的可比性会被悄悄破坏）。
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct GroupPower {
    /// 面板标的数（池宽）
    pub n_names: usize,
    /// 分组数（`--groups`）
    pub groups: usize,
    /// 每组平均名额 = `n_names / groups`
    pub per_group: f64,
}

/// `per_group < 2` ⇒ 返回 `Some`（触发警告）；否则 `None`。
/// `groups == 0` 不可能（CLI 已拒），此处保守返回 `None`（不除零）。
pub fn group_power(n_names: usize, groups: usize) -> Option<GroupPower> {
    if groups == 0 {
        return None;
    }
    let per_group = n_names as f64 / groups as f64;
    if per_group < 2.0 {
        Some(GroupPower {
            n_names,
            groups,
            per_group,
        })
    } else {
        None
    }
}

/// 单日单组的成员（`code` 下标，按因子值升序）
pub type DayGroupMembers = Vec<Vec<usize>>;
/// 逐日成员序列：`(panel 日期下标, 该日成员)`
pub type DayMembers = Vec<(usize, Vec<usize>)>;

/// 一侧组合（top / bottom）的完整名单 —— 换手率、重合度与"照单执行"都基于它。
#[derive(Debug, Clone, Default)]
pub struct SidePortfolio {
    /// `"top"` 或 `"bottom"`
    pub side: &'static str,
    /// 该侧对应的分位组号
    pub group: usize,
    pub members: DayMembers,
}

#[derive(Debug, Clone, Default)]
pub struct Selection {
    pub dates: Vec<usize>,
    pub groups: usize,
    /// 逐日逐组**成员**（`code` 下标，按因子值升序；空组 = 空 vec）
    pub members: Vec<(usize, DayGroupMembers)>,
}

/// 逐日分位成员。分桶与 `group_equity` **完全同源**（同一 `assign_groups`：平均秩、并列同组），
/// 并由跨路径一致性对拍钉住（两条路径不许各算一套）。
pub fn select_quantiles(
    factor: &Grid,
    groups: usize,
    min_names: usize,
    keep: Option<&[bool]>,
) -> Selection {
    let nd = factor.n_dates;
    let nc = factor.n_codes;
    let mut sel = Selection {
        dates: Vec::new(),
        groups,
        members: Vec::new(),
    };
    if groups == 0 {
        return sel;
    }
    for d in 0..nd {
        if keep.map(|k| !k[d]).unwrap_or(false) {
            continue;
        }
        // 排序键 = (因子值, code)：并列同组，故组内次序不影响分桶，但固定次序让产物**可 diff**
        let mut pairs: Vec<(f64, usize)> = Vec::new();
        for c in 0..nc {
            let a = factor.at(c, d);
            if !a.is_nan() {
                pairs.push((a, c));
            }
        }
        if pairs.len() < min_names {
            continue;
        }
        pairs.sort_by(|x, y| {
            x.0.partial_cmp(&y.0)
                .unwrap_or(std::cmp::Ordering::Equal)
                .then_with(|| x.1.cmp(&y.1))
        });
        let as_pairs: Vec<(f64, f64)> = pairs.iter().map(|(v, _)| (*v, 0.0)).collect();
        let assigned = assign_groups(&as_pairs, groups);
        let mut per_group: Vec<Vec<usize>> = vec![Vec::new(); groups];
        for (k, g) in assigned.iter().enumerate() {
            per_group[*g].push(pairs[k].1);
        }
        sel.dates.push(d);
        sel.members.push((d, per_group));
    }
    sel
}

/// 取某一组的成员；`hold_n = Some(n)` 时只取**最极端**的 n 只（top 侧取因子值最大、bottom 侧最小）。
/// 组内成员按因子值升序 ⇒ top 侧取末尾、bottom 侧取开头。
pub fn take_extreme(members_asc: &[usize], hold_n: Option<usize>, top_side: bool) -> Vec<usize> {
    match hold_n {
        None => members_asc.to_vec(),
        Some(n) => {
            if members_asc.len() <= n {
                members_asc.to_vec()
            } else if top_side {
                members_asc[members_asc.len() - n..].to_vec()
            } else {
                members_asc[..n].to_vec()
            }
        }
    }
}

/// ⚠️ 2026-10-10：alpha.rs 的组合收益已改走 alpha_portfolio::weighted_return（支持权重方案），
/// 本函数保留为 **equal 口径的对照实现**（数值等价性已由 --weight-mode equal 的逐位 parity 验证）。
#[allow(dead_code)]
/// 用**成员名单**合成等权日收益 —— 绩效必须与名单/换手**同源**（2026-10-08 审查 F1）。
///
/// 修复前绩效取自 `group_equity` 的**整组**收益，而换手/名单取 `--hold-n` 之后的持仓
/// ⇒ 同一行并置两个组合且无标注（实测 `--hold-n 10` 的行：整组 +15.79%/年 vs 该组合 +1.62%/年，
/// 超额 −6.09% vs −20.3% 符号翻转）。
/// 成员当日在 `ret` 上全为 NaN ⇒ 该日记 NaN（不伪装成 0）；名单里没有该日则不产出。
pub fn members_returns(ret: &Grid, members: &DayMembers) -> Vec<(usize, f64)> {
    let mut out = Vec::with_capacity(members.len());
    for (d, mem) in members {
        let mut s = 0.0f64;
        let mut n = 0usize;
        for c in mem {
            let r = ret.at(*c, *d);
            if !r.is_nan() {
                s += r;
                n += 1;
            }
        }
        out.push((*d, if n == 0 { f64::NAN } else { s / n as f64 }));
    }
    out
}

/// 等权组合的**单边换手率** `0.5·Σ_i |w_i,t − w_i,t−1|`（等权 ⇒ `w = 1/|S|`）。
/// 首期没有前一期 ⇒ 不产出（**不是 0** —— 0 会被误读成"零换手"）。
pub fn turnover_one_way(series: &[(usize, Vec<usize>)]) -> Vec<(usize, f64)> {
    let mut out = Vec::new();
    for w in series.windows(2) {
        let (prev, cur) = (&w[0].1, &w[1].1);
        if prev.is_empty() || cur.is_empty() {
            continue;
        }
        let (np, nc) = (prev.len() as f64, cur.len() as f64);
        let set_p: std::collections::HashSet<usize> = prev.iter().copied().collect();
        let set_c: std::collections::HashSet<usize> = cur.iter().copied().collect();
        let both = set_p.intersection(&set_c).count() as f64;
        let dropped = np - both;
        let added = nc - both;
        let t = 0.5 * (both * (1.0 / nc - 1.0 / np).abs() + dropped / np + added / nc);
        out.push((w[1].0, t));
    }
    out
}

/// 持仓重合度（看板叫"买入比率"）= `|S_t ∩ S_{t−1}| / |S_t|`；首期不产出。
pub fn overlap_ratio(series: &[(usize, Vec<usize>)]) -> Vec<(usize, f64)> {
    let mut out = Vec::new();
    for w in series.windows(2) {
        let (prev, cur) = (&w[0].1, &w[1].1);
        if cur.is_empty() {
            continue;
        }
        let set_p: std::collections::HashSet<usize> = prev.iter().copied().collect();
        let both = cur.iter().filter(|c| set_p.contains(c)).count() as f64;
        out.push((w[1].0, both / cur.len() as f64));
    }
    out
}

pub fn mean_of(series: &[(usize, f64)]) -> f64 {
    if series.is_empty() {
        return f64::NAN;
    }
    series.iter().map(|(_, v)| *v).sum::<f64>() / series.len() as f64
}

/// 年化换手 = 平均单边换手 × 每年调仓次数（`periods_per_year = 244 / H`）。
pub fn annualized_turnover(series: &[(usize, f64)], periods_per_year: f64) -> f64 {
    let m = mean_of(series);
    if m.is_nan() {
        return f64::NAN;
    }
    m * periods_per_year
}

// ════════════════════════════════════════════════════════════════ 净值级绩效（P0-2）

#[derive(Debug, Clone, Copy, Default)]
pub struct PerfStat {
    pub n: usize,
    /// 累计收益（末净值 − 1）
    pub total: f64,
    /// 年化收益（按 `periods_per_year` 与给定期数复利折算）
    pub ann: f64,
    /// 期收益标准差（ddof=1）
    pub vol: f64,
    /// 夏普（无风险利率按 0；`mean/std × √periods_per_year`）
    pub sharpe: f64,
    /// 最大回撤（正数，0.25 = 回撤 25%）
    pub mdd: f64,
    /// 期收益为正的比例
    pub win_rate: f64,
}

pub fn nav_from_returns(rets: &[f64]) -> Vec<f64> {
    let mut nav = Vec::with_capacity(rets.len());
    let mut cur = 1.0f64;
    for r in rets {
        cur *= 1.0 + r;
        nav.push(cur);
    }
    nav
}

/// 最大回撤（正数）。空/单点 ⇒ 0。
pub fn max_drawdown(nav: &[f64]) -> f64 {
    let mut peak = f64::NEG_INFINITY;
    let mut mdd = 0.0f64;
    for v in nav {
        if *v > peak {
            peak = *v;
        }
        if peak > 0.0 {
            let dd = 1.0 - v / peak;
            if dd > mdd {
                mdd = dd;
            }
        }
    }
    mdd
}

/// 期收益序列 ⇒ 绩效。`periods_per_year = 244 / H`（H = 前瞻期天数）。
/// 期数 < 2 ⇒ 除累计外全 NaN（**不给 0** —— 0 会被误读成"零波动/零回撤"）。
pub fn perf_from_returns(rets: &[f64], periods_per_year: f64) -> PerfStat {
    let n = rets.len();
    if n == 0 {
        return PerfStat::default();
    }
    let nav = nav_from_returns(rets);
    let total = nav[n - 1] - 1.0;
    let ann = if total > -1.0 && periods_per_year > 0.0 {
        (1.0 + total).powf(periods_per_year / n as f64) - 1.0
    } else {
        f64::NAN
    };
    if n < 2 {
        return PerfStat {
            n,
            total,
            ann,
            vol: f64::NAN,
            sharpe: f64::NAN,
            mdd: max_drawdown(&nav),
            win_rate: if rets[0] > 0.0 { 1.0 } else { 0.0 },
        };
    }
    let mean = rets.iter().sum::<f64>() / n as f64;
    let var = rets.iter().map(|r| (r - mean) * (r - mean)).sum::<f64>() / (n - 1) as f64;
    let vol = var.sqrt();
    let sharpe = if vol > 0.0 {
        mean / vol * periods_per_year.sqrt()
    } else {
        f64::NAN
    };
    let win = rets.iter().filter(|r| **r > 0.0).count() as f64 / n as f64;
    PerfStat {
        n,
        total,
        ann,
        vol,
        sharpe,
        mdd: max_drawdown(&nav),
        win_rate: win,
    }
}

/// 价格序列 ⇒ **H 日前瞻收益**（与本仓因子口径一致：`p[t+1+H]/p[t+1] − 1`，不看未来）。
/// 不足 ⇒ NaN。用于把**基准指数**对齐到与组合完全相同的入场/出场日。
pub fn series_forward_returns(price: &[f64], h: usize) -> Vec<f64> {
    let n = price.len();
    let mut out = vec![f64::NAN; n];
    if h == 0 {
        return out;
    }
    for (t, slot) in out.iter_mut().enumerate() {
        let (entry, exit) = (t + 1, t + 1 + h);
        if exit >= n {
            continue;
        }
        let (a, b) = (price[entry], price[exit]);
        if a.is_nan() || b.is_nan() || a == 0.0 {
            continue;
        }
        *slot = b / a - 1.0;
    }
    out
}

/// **非重叠**抽样下标：每 `step` 个取一个（step = H）—— 判断"真能交易"的口径。
/// 重叠口径（逐日复利）会把同一段行情重复计入，夏普被高估，故只作参考。
pub fn nonoverlap_pick(n: usize, step: usize) -> Vec<usize> {
    if step == 0 {
        return (0..n).collect();
    }
    (0..n).step_by(step).collect()
}

/// 两组**逐日成员序列**的平均 Jaccard 重合度（A6 拥挤度口径，2026-10-10）。
///
/// 口径：只在**两侧都有成员**的日期上算 `|A∩B| / |A∪B|`，再对日期取均值；
/// 无公共日期 ⇒ `(NaN, 0)`（不许给 0 —— 0 会被误读成「完全不重叠」）。
#[allow(clippy::needless_range_loop)]
pub fn jaccard_mean(a: &DayMembers, b: &DayMembers) -> (f64, usize) {
    use std::collections::{BTreeMap, BTreeSet};
    let mb: BTreeMap<usize, &Vec<usize>> = b.iter().map(|(d, m)| (*d, m)).collect();
    let mut vals: Vec<f64> = Vec::new();
    for (d, ma) in a {
        let Some(mbv) = mb.get(d) else { continue };
        if ma.is_empty() || mbv.is_empty() {
            continue;
        }
        let sa: BTreeSet<usize> = ma.iter().copied().collect();
        let sb: BTreeSet<usize> = mbv.iter().copied().collect();
        let inter = sa.intersection(&sb).count() as f64;
        let uni = sa.union(&sb).count() as f64;
        if uni > 0.0 {
            vals.push(inter / uni);
        }
    }
    if vals.is_empty() {
        (f64::NAN, 0)
    } else {
        (vals.iter().sum::<f64>() / vals.len() as f64, vals.len())
    }
}
/// 调仓差分（P0-3）：返回 `(新增, 移出)`，**保持入参顺序**（便于人读与 diff）。
/// 逐日截面 **OLS 残差化**（A5 中性化，2026-10-10）：给定因变量 `y` 与 k 列暴露 `xs`（同长度、同序），
/// 解 `y = a + Σ b_k·x_k + e`，返回残差 `e`。
///
/// 退化情形**一律返回 `None`**（调用方置 NaN）：样本数 < k+2（自由度不足）/ `XᵀX` 奇异（暴露共线）/
/// 主元退化。**不许静默给 0**（0 会被误读成「中性化后无暴露」）。
// 线性代数下标（XᵀX / 消元）用显式下标最清楚，整函数豁免该 lint
#[allow(clippy::needless_range_loop)]
pub fn ols_residual(y: &[f64], xs: &[Vec<f64>]) -> Option<Vec<f64>> {
    let n = y.len();
    let k = xs.len();
    if k == 0 {
        return Some(y.to_vec());
    }
    if n < k + 2 || xs.iter().any(|c| c.len() != n) {
        return None;
    }
    let m = k + 1;
    let mut a = vec![vec![0.0f64; m + 1]; m];
    for i in 0..m {
        for j in 0..m {
            let mut s = 0.0;
            for t in 0..n {
                let xi = if i == 0 { 1.0 } else { xs[i - 1][t] };
                let xj = if j == 0 { 1.0 } else { xs[j - 1][t] };
                s += xi * xj;
            }
            a[i][j] = s;
        }
        let mut s = 0.0;
        for t in 0..n {
            let xi = if i == 0 { 1.0 } else { xs[i - 1][t] };
            s += xi * y[t];
        }
        a[i][m] = s;
    }
    for col in 0..m {
        let mut piv = col;
        for r in (col + 1)..m {
            if a[r][col].abs() > a[piv][col].abs() {
                piv = r;
            }
        }
        if a[piv][col].abs() < 1e-12 {
            return None;
        }
        a.swap(col, piv);
        let p = a[col][col];
        for j in col..=m {
            a[col][j] /= p;
        }
        for r in 0..m {
            if r != col {
                let fac = a[r][col];
                if fac != 0.0 {
                    for j in col..=m {
                        a[r][j] -= fac * a[col][j];
                    }
                }
            }
        }
    }
    let beta: Vec<f64> = (0..m).map(|i| a[i][m]).collect();
    let mut out = Vec::with_capacity(n);
    for t in 0..n {
        let mut fit = beta[0];
        for i in 0..k {
            fit += beta[i + 1] * xs[i][t];
        }
        out.push(y[t] - fit);
    }
    Some(out)
}

/// 皮尔逊相关系数（按**日期键**对齐；只算两侧都有的日期）。
/// n<3 或任一侧方差为 0 ⇒ NaN（退化截面不许给「看起来中性」的 0）。
pub fn pearson_by_date(a: &[(String, f64)], b: &[(String, f64)]) -> (f64, usize) {
    use std::collections::BTreeMap;
    let mb: BTreeMap<&str, f64> = b.iter().map(|(d, v)| (d.as_str(), *v)).collect();
    let mut xs: Vec<f64> = Vec::new();
    let mut ys: Vec<f64> = Vec::new();
    for (d, v) in a {
        let w = mb.get(d.as_str()).copied().unwrap_or(f64::NAN);
        if v.is_finite() && w.is_finite() {
            xs.push(*v);
            ys.push(w);
        }
    }
    let n = xs.len();
    if n < 3 {
        return (f64::NAN, n);
    }
    let mx = xs.iter().sum::<f64>() / n as f64;
    let my = ys.iter().sum::<f64>() / n as f64;
    let (mut sxy, mut sxx, mut syy) = (0.0f64, 0.0f64, 0.0f64);
    for i in 0..n {
        let dx = xs[i] - mx;
        let dy = ys[i] - my;
        sxy += dx * dy;
        sxx += dx * dx;
        syy += dy * dy;
    }
    if sxx <= 0.0 || syy <= 0.0 {
        return (f64::NAN, n);
    }
    (sxy / (sxx.sqrt() * syy.sqrt()), n)
}

pub fn picks_diff(cur: &[String], prev: &[String]) -> (Vec<String>, Vec<String>) {
    let p: std::collections::HashSet<&String> = prev.iter().collect();
    let c: std::collections::HashSet<&String> = cur.iter().collect();
    let added = cur.iter().filter(|x| !p.contains(x)).cloned().collect();
    let removed = prev.iter().filter(|x| !c.contains(x)).cloned().collect();
    (added, removed)
}

// ════════════════════════════════════════════════════════════════ 多重检验（R-10）

/// Lanczos 近似的 ln Γ(x)（g=7, n=9 系数）。自实现以遵守"md_tools 不引依赖"的仓规。
fn ln_gamma(x: f64) -> f64 {
    // 系数取到 f64 可表示精度即可（多写位数会被 clippy 判 excessive_precision）
    const G: [f64; 9] = [
        0.999_999_999_999_809_9,
        676.520_368_121_885_1,
        -1_259.139_216_722_402_8,
        771.323_428_777_653_1,
        -176.615_029_162_140_6,
        12.507_343_278_686_905,
        -0.138_571_095_265_720_1,
        9.984_369_578_019_572e-6,
        1.505_632_735_149_311_6e-7,
    ];
    if x < 0.5 {
        // 反射公式（本用途 a,b ≥ 0.5，平时用不到，留作保险）
        std::f64::consts::PI.ln() - (std::f64::consts::PI * x).sin().ln() - ln_gamma(1.0 - x)
    } else {
        let x = x - 1.0;
        let t = x + 7.5;
        let mut a = G[0];
        for (i, g) in G.iter().enumerate().skip(1) {
            a += g / (x + i as f64);
        }
        0.5 * (2.0 * std::f64::consts::PI).ln() + (x + 0.5) * t.ln() - t + a.ln()
    }
}

/// 不完备 beta 的连分式（Numerical Recipes `betacf`）。
fn betacf(a: f64, b: f64, x: f64) -> f64 {
    const MAXIT: usize = 300;
    const EPS: f64 = 3.0e-14;
    const FPMIN: f64 = 1.0e-300;
    let (qab, qap, qam) = (a + b, a + 1.0, a - 1.0);
    let mut c = 1.0;
    let mut d = 1.0 - qab * x / qap;
    if d.abs() < FPMIN {
        d = FPMIN;
    }
    d = 1.0 / d;
    let mut h = d;
    for m in 1..=MAXIT {
        let mf = m as f64;
        let m2 = 2.0 * mf;
        let aa = mf * (b - mf) * x / ((qam + m2) * (a + m2));
        d = 1.0 + aa * d;
        if d.abs() < FPMIN {
            d = FPMIN;
        }
        c = 1.0 + aa / c;
        if c.abs() < FPMIN {
            c = FPMIN;
        }
        d = 1.0 / d;
        h *= d * c;
        let aa = -(a + mf) * (qab + mf) * x / ((a + m2) * (qap + m2));
        d = 1.0 + aa * d;
        if d.abs() < FPMIN {
            d = FPMIN;
        }
        c = 1.0 + aa / c;
        if c.abs() < FPMIN {
            c = FPMIN;
        }
        d = 1.0 / d;
        let del = d * c;
        h *= del;
        if (del - 1.0).abs() < EPS {
            break;
        }
    }
    h
}

/// 正则化不完备 beta `I_x(a,b)`。
fn betai(a: f64, b: f64, x: f64) -> f64 {
    if x <= 0.0 {
        return 0.0;
    }
    if x >= 1.0 {
        return 1.0;
    }
    let bt = (ln_gamma(a + b) - ln_gamma(a) - ln_gamma(b) + a * x.ln() + b * (1.0 - x).ln()).exp();
    if x < (a + 1.0) / (a + b + 2.0) {
        bt * betacf(a, b, x) / a
    } else {
        1.0 - bt * betacf(b, a, 1.0 - x) / b
    }
}

/// 双尾 Student-t p 值：`P(|T_ν| > |t|) = I_{ν/(ν+t²)}(ν/2, 1/2)`。
///
/// `t = ±inf`（零方差且均值非 0）⇒ p = 0；`t = NaN`（样本太少）⇒ p = NaN。
pub fn t_two_sided_p(t: f64, df: f64) -> f64 {
    if t.is_nan() || df <= 0.0 || df.is_nan() {
        return f64::NAN;
    }
    if t.is_infinite() {
        return 0.0;
    }
    let x = df / (df + t * t);
    betai(df / 2.0, 0.5, x).clamp(0.0, 1.0)
}

/// Benjamini-Hochberg FDR（1995）：返回（按输入顺序的 q 值, 在 `alpha` 下的拒绝个数）。
///
/// q 值从最大的 p 往回扫取前缀最小值 ⇒ 保证单调（q_(1) ≤ q_(2) ≤ …）。
pub fn bh_fdr(p: &[f64], alpha: f64) -> (Vec<f64>, usize) {
    let m = p.len();
    let mut q = vec![f64::NAN; m];
    if m == 0 {
        return (q, 0);
    }
    let mut idx: Vec<usize> = (0..m).filter(|i| !p[*i].is_nan()).collect();
    idx.sort_by(|a, b| {
        p[*a]
            .partial_cmp(&p[*b])
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    let mm = idx.len() as f64;
    let mut running = f64::INFINITY;
    for k in (1..=idx.len()).rev() {
        let i = idx[k - 1];
        let val = p[i] * mm / k as f64;
        running = running.min(val);
        q[i] = running.min(1.0);
    }
    let n_reject = q.iter().filter(|v| v.is_finite() && **v <= alpha).count();
    (q, n_reject)
}

// ════════════════════════════════════════════════════════════════ 单测

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sha256_matches_fips_vectors() {
        assert_eq!(
            sha256_hex(b""),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        assert_eq!(
            sha256_hex(b"abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        assert_eq!(
            sha256_hex("中文".as_bytes()),
            sha256_hex("中文".as_bytes()),
            "同输入必须同指纹"
        );
    }

    #[test]
    fn fingerprint_changes_with_formula_and_opset() {
        let a = fingerprint("x_1", "close", "v1");
        let b = fingerprint("x_1", "open", "v1");
        let c = fingerprint("x_1", "close", "v2");
        assert_ne!(a, b);
        assert_ne!(a, c);
        assert_eq!(a, fingerprint("x_1", "close", "v1"));
        assert_eq!(a.len(), 64);
    }

    fn grid(n_codes: usize, rows: &[&[f64]]) -> Grid {
        let nd = rows.len();
        let mut g = Grid::new(nd, n_codes);
        for (d, row) in rows.iter().enumerate() {
            for c in 0..n_codes {
                g.data[c * nd + d] = row[c];
            }
        }
        g
    }

    #[test]
    fn forward_returns_use_t1_open_and_respect_tradability() {
        // 单标的：adj_open = [10,11,12,13,14]，H=1 ⇒ ret[t] = open[t+2]/open[t+1]-1
        let o = grid(1, &[&[10.0], &[11.0], &[12.0], &[13.0], &[14.0]]);
        let mut ok = Grid::filled(5, 1, 1.0);
        // 让 t=1 的**入场日**（index 2）不可交易
        ok.set(0, 2, f64::NAN);
        let r = forward_returns(&o, &ok, 1);
        // t=0：入场 1、出场 2 ⇒ 12/11-1（入场日可交易，出场日可不可交易不影响）
        assert!((r.at(0, 0) - (12.0 / 11.0 - 1.0)).abs() < 1e-15);
        assert!(r.at(0, 1).is_nan(), "入场日不可交易 ⇒ 丢弃");
        // t=2：入场 3、出场 4 ⇒ 14/13-1
        assert!((r.at(0, 2) - (14.0 / 13.0 - 1.0)).abs() < 1e-15);
        // 尾部不足 H+1 根 ⇒ NaN
        assert!(r.at(0, 3).is_nan());
        assert!(r.at(0, 4).is_nan());
    }

    #[test]
    fn forward_returns_require_tradable_entry_only() {
        let o = grid(1, &[&[10.0], &[11.0], &[12.0], &[13.0]]);
        let mut tr = Grid::filled(4, 1, 1.0);
        tr.set(0, 3, f64::NAN); // 出场日不可交易不该影响（只判入场日）
        let r = forward_returns(&o, &tr, 1);
        assert!(!r.at(0, 1).is_nan(), "出场日不属于判定范围");
    }

    #[test]
    fn ic_is_one_for_perfect_rank_agreement() {
        // 3 只、2 天：因子与收益同序 ⇒ IC = 1
        let f = grid(3, &[&[1.0, 2.0, 3.0], &[3.0, 1.0, 2.0]]);
        let r = grid(3, &[&[0.10, 0.20, 0.30], &[0.30, 0.10, 0.20]]);
        let ic = ic_series(&f, &r, 3, None);
        assert_eq!(ic.len(), 2);
        for (_, v) in ic {
            assert!((v - 1.0).abs() < 1e-12, "同序应 IC=1，实得 {v}");
        }
        // 逆序 ⇒ IC = -1
        let r2 = grid(3, &[&[0.30, 0.20, 0.10], &[0.10, 0.30, 0.20]]);
        for (_, v) in ic_series(&f, &r2, 3, None) {
            assert!((v + 1.0).abs() < 1e-12, "逆序应 IC=-1，实得 {v}");
        }
    }

    #[test]
    fn ic_drops_dates_below_min_names() {
        let f = grid(3, &[&[1.0, 2.0, f64::NAN]]);
        let r = grid(3, &[&[0.1, 0.2, 0.3]]);
        assert!(
            ic_series(&f, &r, 3, None).is_empty(),
            "有效名数 2 < min 3 ⇒ 丢弃该日"
        );
        assert_eq!(ic_series(&f, &r, 2, None).len(), 1);
    }

    /// R-09 回归：**退化截面**（恒值因子 ⇒ 全部名字落同一组）必须
    /// ① 上报空组 ② 极差判 NaN（不是 0 —— 0 会伪装成"中性"）。
    #[test]
    fn degenerate_section_reports_empty_groups_and_nan_spread() {
        // 1 天 × 4 只，因子全等 ⇒ 分位数分不出 5 组
        let f = grid(4, &[&[0.4, 0.4, 0.4, 0.4]]);
        let r = grid(4, &[&[0.01, -0.01, 0.02, -0.02]]);
        let g = group_equity(&f, &r, 5, 4, None);
        assert_eq!(g.dates.len(), 1);
        assert_eq!(g.n_groups_used, 1, "恒值截面只能有一组非空");
        assert_eq!(g.empty_groups.len(), 4);
        assert!(
            g.spread.is_nan(),
            "退化截面下极差必须是 NaN；实得 {}（0.0 会伪装成中性）",
            g.spread
        );
        assert!(g.spread_groups.is_none());
        assert!(g.monotonicity.is_nan(), "非空组 < 2 ⇒ 单调性无定义");
        let day = &g.group_returns[0].1;
        assert_eq!(day.iter().filter(|v| !v.is_nan()).count(), 1);
        assert_eq!(day.iter().filter(|v| v.is_nan()).count(), 4);
    }

    /// R-09 回归：正常截面下极差**只用非空极端组**，并回报用的是哪两组。
    #[test]
    fn spread_uses_non_empty_extremes_and_reports_them() {
        let f = grid(4, &[&[1.0, 2.0, 3.0, 4.0], &[1.0, 2.0, 3.0, 4.0]]);
        let r = grid(
            4,
            &[&[-0.04, -0.02, 0.02, 0.04], &[-0.04, -0.02, 0.02, 0.04]],
        );
        let g = group_equity(&f, &r, 5, 4, None);
        assert_eq!(g.n_groups_used, 4, "4 只 / 5 组 ⇒ 必然有一组空");
        assert_eq!(g.spread_groups, Some((0, 4)), "极差用首末非空组");
        assert!(g.spread > 0.0);
        assert_eq!(g.nav_by_date.len(), g.dates.len(), "逐日净值与日期一一对应");
        assert_eq!(g.nav_final.len(), 5);
    }

    /// 零方差的 t 语义：**不是 0**。（R-11 写多折测试时抓到的真 bug）
    #[test]
    fn zero_variance_t_is_infinite_or_nan_not_zero() {
        // 5 个完全相同的正差值 ⇒ 标准差 0 ⇒ t = +inf（"完美一致的正效应"）
        let s = stats(&[(0, 1.0), (1, 1.0), (2, 1.0), (3, 1.0), (4, 1.0)]);
        assert!(s.t.is_infinite() && s.t > 0.0, "实得 t={}", s.t);
        assert!(s.ir.is_nan(), "零方差下 IR 无定义");
        // 反向 ⇒ -inf
        let s_neg = stats(&[(0, -1.0), (1, -1.0), (2, -1.0), (3, -1.0), (4, -1.0)]);
        assert!(s_neg.t.is_infinite() && s_neg.t < 0.0);
        // 样本太少（< 5）⇒ NaN（零方差不构成铁证）
        assert!(stats(&[(0, 1.0), (1, 1.0), (2, 1.0)]).t.is_nan());
        // 零均值 + 零方差 ⇒ 0（真的没有效应）
        assert_eq!(stats(&[(0, 0.0), (1, 0.0)]).t, 0.0);
        // 有方差时仍是常规 t
        let s2 = stats(&[(0, 0.1), (1, 0.2), (2, 0.3)]);
        assert!((s2.t - 0.2 / (0.1 / 3f64.sqrt())).abs() < 1e-12);
    }

    /// R-11 回归：多折配对 t 与分类判序。
    #[test]
    fn fold_stats_and_multi_fold_gate() {
        // 8 天、2 折：前半 +1（4 点，零方差 ⇒ 单点 t 见上）、后半 [-1,-2,-1,-3]（均值负且有方差）
        let diff: Vec<(usize, f64)> = vec![
            (0, 1.0),
            (1, 1.0),
            (2, 1.0),
            (3, 1.0),
            (4, -1.0),
            (5, -2.0),
            (6, -1.0),
            (7, -3.0),
        ];
        let f = fold_stats(&diff, 2);
        assert_eq!(f.len(), 2);
        assert_eq!(f[0].n_test, 4);
        assert!(
            f[1].test_t <= -2.0,
            "第 2 折为负且显著，实得 {}",
            f[1].test_t
        );
        // 全样本 t 不触发 ≤ −thr，但**任一折** ≤ −thr ⇒ reversed_strict
        let cat = categorise_strict_folds(8, -0.5, &f, 2.0, 2);
        assert_eq!(
            cat,
            StrictCategory::ReversedStrict,
            "任一折反号必须判 reversed"
        );
        // 折数不足（点太少）⇒ 返回空，退回单次切分逻辑
        assert!(fold_stats(&diff[..4], 5).is_empty());

        // 中位数 ≥ thr ⇒ confirmed_alive
        let good: Vec<FoldStat> = (0..4)
            .map(|_| FoldStat {
                test_t: 3.0,
                train_t: 3.0,
                n_test: 10,
            })
            .collect();
        assert_eq!(
            categorise_strict_folds(40, 3.0, &good, 2.0, 30),
            StrictCategory::ConfirmedAlive
        );
        // 中位数 < thr（4 折里 3 折不达标）但末折训练段强 ⇒ train_only
        let mut last_bad = good.clone();
        for f in last_bad.iter_mut().take(4).skip(1) {
            f.test_t = 0.5;
        }
        last_bad[3] = FoldStat {
            test_t: 0.5,
            train_t: 4.0,
            n_test: 10,
        };
        assert_eq!(
            categorise_strict_folds(40, 3.0, &last_bad, 2.0, 30),
            StrictCategory::TrainOnly
        );
        // 若只是"末折弱、其余三折仍强"⇒ 中位数达标 ⇒ confirmed_alive（多数折通过）
        let mut only_last_weak = good.clone();
        only_last_weak[3] = FoldStat {
            test_t: 0.5,
            train_t: 4.0,
            n_test: 10,
        };
        assert_eq!(
            categorise_strict_folds(40, 3.0, &only_last_weak, 2.0, 30),
            StrictCategory::ConfirmedAlive
        );
        // IC 天数不足优先判 noise
        assert_eq!(
            categorise_strict_folds(5, 9.0, &good, 2.0, 30),
            StrictCategory::Noise
        );
    }

    /// R-14 回归：run 保留策略（保留最新 keep 个）——含"keep=0 一个都不删"的安全约定。
    #[test]
    fn select_prune_keeps_newest_and_refuses_keep_zero() {
        let ts = [100i64, 300, 200, 500, 400];
        // 保留最新 2 个（500@3、400@4）⇒ 删除 100@0、300@1、200@2
        assert_eq!(select_prune(&ts, 2), vec![0, 1, 2]);
        // 保留 4 个 ⇒ 只删最老
        assert_eq!(select_prune(&ts, 4), vec![0]);
        // 数量 ≤ keep ⇒ 不删
        assert!(select_prune(&ts, 5).is_empty());
        assert!(select_prune(&ts, 9).is_empty());
        // keep=0 ⇒ **一个都不删**（防"忘传参数=清空"）
        assert!(select_prune(&ts, 0).is_empty());
        assert!(select_prune(&[], 0).is_empty() && select_prune(&[], 3).is_empty());
        // 并列时间戳：以下标大者为新（确定性）
        assert_eq!(select_prune(&[7, 7, 7], 1), vec![0, 1]);
    }

    /// P0-3 回归：调仓差分（新增/移出，保持顺序；含空集与互斥）。
    #[test]
    fn picks_diff_reports_added_and_removed_in_order() {
        let prev = vec!["A".to_string(), "B".to_string(), "C".to_string()];
        let cur = vec![
            "B".to_string(),
            "C".to_string(),
            "D".to_string(),
            "E".to_string(),
        ];
        let (add, rem) = picks_diff(&cur, &prev);
        assert_eq!(add, vec!["D".to_string(), "E".to_string()]);
        assert_eq!(rem, vec!["A".to_string()]);
        // 完全不变 ⇒ 两侧都空
        let (a2, r2) = picks_diff(&prev, &prev);
        assert!(a2.is_empty() && r2.is_empty());
        // 全换
        let (a3, r3) = picks_diff(&["X".to_string()], &prev);
        assert_eq!(a3, vec!["X".to_string()]);
        assert_eq!(r3, prev.clone());
        // 空入参
        let (a4, r4) = picks_diff(&[], &prev);
        assert!(a4.is_empty());
        assert_eq!(r4, prev);
    }

    /// P0-2 回归：绩效指标手算锚点（累计/年化/波动/夏普/回撤/胜率）与边界（单期不给 0）。
    #[test]
    fn perf_statistics_match_hand_computed_values() {
        let rets = [0.1, -0.05, 0.02];
        let ppy = 48.8;
        let p = perf_from_returns(&rets, ppy);
        assert_eq!(p.n, 3);
        let nav = nav_from_returns(&rets);
        assert!((nav[2] - 1.0659).abs() < 1e-12);
        assert!((p.total - 0.0659).abs() < 1e-12);
        let mean: f64 = (0.1 - 0.05 + 0.02) / 3.0;
        let var = ((0.1 - mean).powi(2) + (-0.05 - mean).powi(2) + (0.02 - mean).powi(2)) / 2.0;
        assert!((p.vol - var.sqrt()).abs() < 1e-15);
        assert!((p.sharpe - mean / var.sqrt() * ppy.sqrt()).abs() < 1e-12);
        assert!((p.ann - (1.0659f64.powf(ppy / 3.0) - 1.0)).abs() < 1e-12);
        assert!((p.win_rate - 2.0 / 3.0).abs() < 1e-15);
        // 最大回撤 1.0→1.2→0.9→1.1 = (1.2−0.9)/1.2 = 0.25；单调上行 ⇒ 0
        assert!((max_drawdown(&[1.0, 1.2, 0.9, 1.1]) - 0.25).abs() < 1e-15);
        assert_eq!(max_drawdown(&[1.0, 1.1, 1.2]), 0.0);
        // 单期：累计有定义，波动/夏普必须 NaN（**不是 0**）
        let one = perf_from_returns(&[0.05], ppy);
        assert!(one.vol.is_nan() && one.sharpe.is_nan());
        assert!((one.total - 0.05).abs() < 1e-15);
        // 空序列
        assert_eq!(perf_from_returns(&[], ppy).n, 0);
        // 零波动（收益全相同）⇒ 夏普无定义 ⇒ NaN
        assert!(perf_from_returns(&[0.01, 0.01, 0.01], ppy).sharpe.is_nan());

        // 基准前瞻收益必须与本仓因子同口径：p[t+1+H]/p[t+1]−1
        let r = series_forward_returns(&[10.0, 11.0, 12.0, 13.0], 1);
        assert!((r[0] - (12.0 / 11.0 - 1.0)).abs() < 1e-15);
        assert!((r[1] - (13.0 / 12.0 - 1.0)).abs() < 1e-15);
        assert!(r[2].is_nan() && r[3].is_nan());
        // 非重叠抽样
        assert_eq!(nonoverlap_pick(10, 3), vec![0, 3, 6, 9]);
        assert_eq!(nonoverlap_pick(5, 1).len(), 5);
        assert_eq!(nonoverlap_pick(3, 0).len(), 3);
    }

    /// P0 回归：换手率/重合度按**登记的定义**算（含规模变化、首期不产出）。
    #[test]
    fn turnover_and_overlap_follow_the_documented_definitions() {
        // 完全不变 ⇒ 换手 0 / 重合 1
        let s1 = vec![(0usize, vec![1usize, 2, 3]), (1, vec![1, 2, 3])];
        assert_eq!(turnover_one_way(&s1)[0].1, 0.0);
        assert_eq!(overlap_ratio(&s1)[0].1, 1.0);
        // 全换 ⇒ 换手 1 / 重合 0
        let s2 = vec![(0, vec![1, 2, 3]), (1, vec![4, 5, 6])];
        assert!((turnover_one_way(&s2)[0].1 - 1.0).abs() < 1e-15);
        assert_eq!(overlap_ratio(&s2)[0].1, 0.0);
        // 换一半 {1,2,3}→{1,2,4}：等权 1/3，both=2 ⇒ 0.5·(0 + 1/3 + 1/3) = 1/3
        let s3 = vec![(0, vec![1, 2, 3]), (1, vec![1, 2, 4])];
        assert!((turnover_one_way(&s3)[0].1 - 1.0 / 3.0).abs() < 1e-15);
        assert!((overlap_ratio(&s3)[0].1 - 2.0 / 3.0).abs() < 1e-15);
        // 规模变化 {1,2,3,4}→{1,2}：both=2 ⇒ 0.5·(2·|0.5−0.25| + 2/4 + 0) = 0.5
        let s4 = vec![(0, vec![1, 2, 3, 4]), (1, vec![1, 2])];
        assert!((turnover_one_way(&s4)[0].1 - 0.5).abs() < 1e-15);
        assert!((overlap_ratio(&s4)[0].1 - 1.0).abs() < 1e-15);
        // 首期不产出（不是 0）
        assert!(turnover_one_way(&[(0, vec![1, 2])]).is_empty());
        assert!(overlap_ratio(&[(0, vec![1, 2])]).is_empty());
        // 年化 = 均值 × 每年期数
        let ts = vec![(1usize, 0.2f64), (2, 0.4)];
        assert!((annualized_turnover(&ts, 48.8) - 0.3 * 48.8).abs() < 1e-12);
        assert!(annualized_turnover(&[], 48.8).is_nan());
        // `--hold-n` 取最极端 n 只：组内按因子值升序 ⇒ top 取末尾、bottom 取开头
        let asc = vec![10usize, 20, 30, 40, 50];
        assert_eq!(take_extreme(&asc, Some(2), true), vec![40, 50]);
        assert_eq!(take_extreme(&asc, Some(2), false), vec![10, 20]);
        assert_eq!(take_extreme(&asc, None, true), asc);
        assert_eq!(take_extreme(&asc, Some(9), true), asc);
    }

    /// P0 回归：**跨路径一致性** —— `select_quantiles` 的成员均值必须等于
    /// `group_equity` 同日的组收益（两条路径不许各算一套分桶）。
    #[test]
    fn select_quantiles_matches_group_returns_cross_path() {
        let f = grid(
            3,
            &[
                &[1.0, 2.0, 3.0, 4.0],
                &[4.0, 3.0, 2.0, 1.0],
                &[2.0, 2.0, 2.0, 2.0],
            ],
        );
        let r = grid(
            3,
            &[
                &[0.01, 0.02, 0.03, 0.04],
                &[0.04, 0.03, 0.02, 0.01],
                &[0.02, 0.02, 0.02, 0.02],
            ],
        );
        let groups = 3;
        let sel = select_quantiles(&f, groups, 3, None);
        let g = group_equity(&f, &r, groups, 3, None);
        assert_eq!(sel.dates, g.dates, "两条路径的评估日必须一致");
        for ((d, per_group), (gd, gret)) in sel.members.iter().zip(g.group_returns.iter()) {
            assert_eq!(*d, *gd);
            for gi in 0..groups {
                let mem = &per_group[gi];
                if mem.is_empty() {
                    assert!(gret[gi].is_nan(), "空组在 group_equity 里也必须是 NaN");
                    continue;
                }
                let m = mem.iter().map(|c| r.at(*c, *d)).sum::<f64>() / mem.len() as f64;
                assert!(
                    (m - gret[gi]).abs() < 1e-12,
                    "d={d} g={gi}: 成员均值 {m} ≠ 组收益 {}",
                    gret[gi]
                );
            }
        }
    }

    /// R-13 回归：数据域进指纹 —— 定义指纹相同但数据域不同 ⇒ run 指纹必须不同。
    #[test]
    fn run_fingerprint_covers_data_domain() {
        let opset = crate::alpha_ops::OPSET_VERSION;
        let def = fingerprint("qlib158_ma5", "ts_mean(close, 5)", opset);
        assert_eq!(def.len(), 64);
        let d1 = domain_fingerprint("pool=csi300;start=20220101;end=20260930");
        let d2 = domain_fingerprint("pool=all_listed;start=20220101;end=20260930");
        assert_eq!(
            d1,
            domain_fingerprint("pool=csi300;start=20220101;end=20260930")
        );
        assert_ne!(d1, d2, "数据域不同 ⇒ 域指纹必须不同");
        let r1 = run_fingerprint(&def, &d1);
        assert_ne!(r1, run_fingerprint(&def, &d2), "换池必须换 run 指纹");
        assert_ne!(
            r1,
            run_fingerprint(&fingerprint("qlib158_ma5", "ts_mean(close, 6)", opset), &d1),
            "换定义必须换 run 指纹"
        );
        assert_eq!(r1, run_fingerprint(&def, &d1), "同输入必须同输出");
    }

    /// R-10 回归：t 双尾 p 值的**独立锚点**（闭式解与公开 t 表，不是拿本实现自证）。
    #[test]
    fn student_t_pvalue_matches_closed_forms_and_tables() {
        // df=1（Cauchy）：P(|T|>1) = 1 - (2/π)atan(1) = 0.5（精确）
        assert!((t_two_sided_p(1.0, 1.0) - 0.5).abs() < 1e-12);
        // df=2：P(|T|>t) = 1 - t/√(t²+2)；t=1 ⇒ 1 - 1/√3
        let want = 1.0 - 1.0 / 3f64.sqrt();
        assert!(
            (t_two_sided_p(1.0, 2.0) - want).abs() < 1e-12,
            "df=2 闭式解"
        );
        // 公开 t 表：df=10 的 97.5 分位 2.228、df=100 的 97.5 分位 1.984 ⇒ 双尾 p = 0.05
        assert!(
            (t_two_sided_p(2.228, 10.0) - 0.05).abs() < 1e-3,
            "df=10 查表点，实得 {}",
            t_two_sided_p(2.228, 10.0)
        );
        assert!(
            (t_two_sided_p(1.984, 100.0) - 0.05).abs() < 1e-3,
            "df=100 查表点，实得 {}",
            t_two_sided_p(1.984, 100.0)
        );
        // 正态极限：df=1e9, t=1.959964 ⇒ ≈0.05
        assert!((t_two_sided_p(1.959_964, 1e9) - 0.05).abs() < 1e-4);
        // 边界与对称
        assert_eq!(t_two_sided_p(0.0, 10.0), 1.0);
        assert!((t_two_sided_p(-2.228, 10.0) - t_two_sided_p(2.228, 10.0)).abs() < 1e-15);
        assert!(t_two_sided_p(1e6, 10.0) < 1e-6);
        assert_eq!(t_two_sided_p(f64::INFINITY, 10.0), 0.0);
        assert!(t_two_sided_p(f64::NAN, 10.0).is_nan());
    }

    /// R-10 回归：BH-FDR。
    /// ① 用 **BH 1995 原文示例**（15 个 p，α=0.05 ⇒ 拒绝 4 个）做外部锚点；
    /// ② 另用"判决规则"（`max{k: p_(k) ≤ kα/m}`）**独立重算**拒绝数并与 `bh_fdr` 对照
    ///    —— 这条不依赖 q 值实现，能抓出"q 与拒绝集不自洽"。
    #[test]
    fn bh_fdr_matches_published_example() {
        // ① BH 1995 (J. R. Statist. Soc. B 57:289) 的 15 检验示例
        let p_bh = [
            0.0001, 0.0004, 0.0019, 0.0095, 0.0201, 0.0278, 0.0298, 0.0344, 0.0459, 0.3240, 0.4262,
            0.5719, 0.6528, 0.7590, 1.0000,
        ];
        let (q, n) = bh_fdr(&p_bh, 0.05);
        assert_eq!(n, 4, "BH 1995 原文示例：4/15 拒绝");
        let mut order: Vec<usize> = (0..p_bh.len()).collect();
        order.sort_by(|a, b| p_bh[*a].partial_cmp(&p_bh[*b]).unwrap());
        let mut prev = 0.0f64;
        for i in &order {
            assert!(q[*i] >= p_bh[*i] - 1e-15, "q 不应小于 p");
            assert!(q[*i] >= prev - 1e-15, "q 必须单调不减");
            prev = q[*i];
        }
        assert!((q[0] - 15.0 * 0.0001).abs() < 1e-12, "最小 p 的 q = m·p/1");

        // ② 判决规则独立重算（这条不依赖 q 值实现）
        fn kmax_rule(p: &[f64], alpha: f64) -> usize {
            let m = p.len();
            let mut s: Vec<f64> = p.iter().copied().filter(|v| !v.is_nan()).collect();
            s.sort_by(f64::total_cmp);
            let mut k = 0usize;
            for (i, v) in s.iter().enumerate() {
                if *v <= (i + 1) as f64 * alpha / m as f64 {
                    k = i + 1;
                }
            }
            k
        }
        for case in [
            vec![0.001, 0.008, 0.039, 0.041, 0.042, 0.06, 0.074, 0.205],
            p_bh.to_vec(),
            vec![0.5, 0.6, 0.7],
            vec![1e-9, 1e-8, 1e-7],
            vec![0.01, f64::NAN, 0.02],
            vec![0.02, 0.03, 0.04, 0.05, 0.06],
        ] {
            let (_, got) = bh_fdr(&case, 0.05);
            assert_eq!(
                got,
                kmax_rule(&case, 0.05),
                "拒绝集与判决规则不一致：{case:?}"
            );
        }
        // 含 NaN（t 无定义）：不计入、也不误判
        let (q2, n2) = bh_fdr(&[0.01, f64::NAN, 0.02], 0.05);
        assert!(q2[1].is_nan());
        assert_eq!(n2, 2);
    }

    /// R-01 配套回归：**评估日掩码**只筛日期，不改窗口（窗口口径由 `assemble` 保证）。
    /// 这里钉死"掩码确实在筛日期"这条契约 —— 否则 `--limit-days` 又会退化成裁剪时间轴。
    #[test]
    fn eval_keep_mask_filters_dates_without_touching_values() {
        let f = grid(3, &[&[1.0, 2.0, 3.0], &[3.0, 1.0, 2.0], &[2.0, 3.0, 1.0]]);
        let r = grid(3, &[&[0.1, 0.2, 0.3], &[0.3, 0.1, 0.2], &[0.2, 0.3, 0.1]]);
        let all = ic_series(&f, &r, 3, None);
        assert_eq!(all.len(), 3, "无掩码 ⇒ 三天都算");
        // 只保留第 1 天（0 基的 1）
        let keep = [false, true, false];
        let sub = ic_series(&f, &r, 3, Some(&keep));
        assert_eq!(sub.len(), 1);
        assert_eq!(
            sub[0].0, 1,
            "保留下来的日期下标必须是原时间轴下标（不是重排后的）"
        );
        assert!(
            (sub[0].1 - all[1].1).abs() < 1e-15,
            "同一天的 IC 值必须逐位一致（掩码不参与计算）"
        );
        // 分层组合同样只在保留日上复利 ⇒ 一周期的净值 = 1+该日组收益
        let g_all = group_equity(&f, &r, 3, 3, None);
        let g_one = group_equity(&f, &r, 3, 3, Some(&keep));
        assert_eq!(g_all.dates.len(), 3);
        assert_eq!(g_one.dates, vec![1], "分层净值只应在保留日上成交一期");
    }

    #[test]
    fn stats_match_hand_computed_values() {
        // IC 序列 [0.1, 0.2, 0.3]：mean 0.2、样本 std 0.1、t = 0.2/(0.1/√3)
        let s = stats(&[(0, 0.1), (1, 0.2), (2, 0.3)]);
        assert!((s.ic_mean - 0.2).abs() < 1e-15);
        assert!((s.ic_std - 0.1).abs() < 1e-15);
        assert!((s.t - 0.2 / (0.1 / 3f64.sqrt())).abs() < 1e-12);
        assert!((s.ic_positive_ratio - 1.0).abs() < 1e-15);
    }

    #[test]
    fn shuffle_preserves_multiset_and_missing_structure() {
        let f = grid(4, &[&[1.0, 2.0, f64::NAN, 4.0]]);
        let s1 = shuffle_within_rows(&f, 7);
        let s2 = shuffle_within_rows(&f, 7);
        for c in 0..4 {
            assert_eq!(
                s1.at(c, 0).is_nan(),
                f.at(c, 0).is_nan(),
                "缺失位置必须钉住"
            );
            assert_eq!(
                s1.at(c, 0).to_bits(),
                s2.at(c, 0).to_bits(),
                "同 seed 必须一致"
            );
        }
        let mut a: Vec<f64> = (0..4).map(|c| f.at(c, 0)).collect();
        let mut b: Vec<f64> = (0..4).map(|c| s1.at(c, 0)).collect();
        a.sort_by(f64::total_cmp);
        b.sort_by(f64::total_cmp);
        // ⚠️ 不能直接 assert_eq!(a,b)：含 NaN 时 NaN != NaN 永远不等 —— 分开比"有限值多重集"与"NaN 个数"
        let (af, bf): (Vec<f64>, Vec<f64>) = (
            a.iter().copied().filter(|v| !v.is_nan()).collect(),
            b.iter().copied().filter(|v| !v.is_nan()).collect(),
        );
        assert_eq!(af, bf, "shuffle 只换位置、不改有限值集合");
        assert_eq!(
            a.iter().filter(|v| v.is_nan()).count(),
            b.iter().filter(|v| v.is_nan()).count(),
            "NaN 个数必须不变"
        );
    }

    #[test]
    fn strict_categories_follow_judgement_order() {
        // IC 太少的优先判 noise
        assert_eq!(
            categorise_strict(5, 99.0, None, None, 2.0, 30),
            StrictCategory::Noise
        );
        // 全样本反号优先于 train/test
        assert_eq!(
            categorise_strict(100, -3.0, Some(3.0), Some(3.0), 2.0, 30),
            StrictCategory::ReversedStrict
        );
        assert_eq!(
            categorise_strict(100, 3.0, None, None, 2.0, 30),
            StrictCategory::ConfirmedAlive
        );
        assert_eq!(
            categorise_strict(100, 3.0, Some(3.0), Some(-3.0), 2.0, 30),
            StrictCategory::ReversedStrict,
            "OOS 反号 ⇒ reversed_strict（不是 train_only）"
        );
        assert_eq!(
            categorise_strict(100, 3.0, Some(1.0), Some(3.0), 2.0, 30),
            StrictCategory::Noise
        );
        assert_eq!(
            categorise_strict(100, 3.0, Some(3.0), Some(1.0), 2.0, 30),
            StrictCategory::TrainOnly
        );
    }

    #[test]
    fn loose_categories_match_reference_thresholds() {
        let mk = |m: f64, p: f64, t: f64| IcStats {
            n: 100,
            ic_mean: m,
            ic_std: 0.1,
            ic_positive_ratio: p,
            t,
            ir: 0.0,
        };
        // 阈值不参与（min_ic_count=1 表示"只要算得出值就照常判"）⇒ 与改动前逐位同结论
        let c = |s: &IcStats| categorise_loose(s, 1);
        assert_eq!(c(&mk(0.05, 0.6, 2.5)), LooseCategory::Alive);
        assert_eq!(c(&mk(0.05, 0.6, 1.5)), LooseCategory::Dead);
        assert_eq!(c(&mk(-0.05, 0.4, -2.5)), LooseCategory::Reversed);
        assert_eq!(c(&mk(0.01, 0.9, 9.0)), LooseCategory::Dead);
    }

    /// F-5 负例自证（2026-10-14）：`ic_count == 0`（因子算不出值）判 `unavailable`；
    /// `ic_count = 1 < min_ic_count = 10`（算了但天数不够）**不是** unavailable。
    /// 两条判据不许合并 —— 合并就是缺陷单 F-5/`FUT-ALPHA-01` 说的"无效数虚增 20%"。
    #[test]
    fn unavailable_is_ic_count_zero_not_the_min_ic_count_threshold() {
        // 算不出值：stats(&[]) ⇒ n=0（ic_mean/t 全 0）—— 若只按阈值判会落到 Dead
        let empty = stats(&[]);
        assert_eq!(empty.n, 0);
        assert_eq!(categorise_loose(&empty, 10), LooseCategory::Unavailable);
        assert_eq!(
            categorise_loose(&empty, 10).as_str(),
            "unavailable",
            "落盘字符串必须是 unavailable（report/rows.csv/bench.json 靠它分列计数）"
        );
        // 阈值再大也不改变"算不出值"这一事实（0 永远不会 ≥ 阈值）
        assert_eq!(categorise_loose(&empty, 1), LooseCategory::Unavailable);
        assert_eq!(categorise_loose(&empty, 0), LooseCategory::Unavailable);

        // 算了但天数不足：ic_count=1 < min_ic_count=10 ⇒ Dead（**不是** unavailable）
        let one = stats(&[(0usize, 0.5)]);
        assert_eq!(one.n, 1);
        assert_eq!(categorise_loose(&one, 10), LooseCategory::Dead);
        assert_ne!(
            categorise_loose(&one, 10),
            LooseCategory::Unavailable,
            "ic_count>0 但 < min_ic_count 仍属『算了但不足』，不许并进 unavailable"
        );
        // 天数够 ⇒ 照常判 alive（阈值不误伤正常因子）；同一条序列把阈值抬到 11 ⇒ 变 Dead
        // —— 这一对断言证明「0 < n < min_ic_count ⇒ Dead」这一支真的由阈值驱动，
        //    而不是把"算不出值"顺手判死。
        let many = stats(&[(0usize, 0.5); 10]);
        assert_eq!(many.n, 10);
        assert_eq!(categorise_loose(&many, 10), LooseCategory::Alive);
        assert_eq!(categorise_loose(&many, 11), LooseCategory::Dead);
    }

    /// F-7 负例自证（2026-10-14）：4 名 / 5 组 ⇒ 触发（每组 0.8 名）；20 名 / 5 组 ⇒ 不触发。
    #[test]
    fn group_power_triggers_below_two_per_group() {
        let w = group_power(4, 5).expect("4 名 / 5 组必须触发警告（每组 < 2 名）");
        assert_eq!(w.n_names, 4);
        assert_eq!(w.groups, 5);
        assert!((w.per_group - 0.8).abs() < 1e-12, "实得 {}", w.per_group);
        assert!(
            group_power(20, 5).is_none(),
            "20 名 / 5 组 = 每组 4 名，不该报警"
        );
        // 边界：恰好 2 名/组 ⇒ 不触发（判据是 < 2，不是 ≤ 2）
        assert!(group_power(10, 5).is_none());
        assert!(group_power(9, 5).is_some(), "1.8 名/组仍不足 2");
        // 退化输入不 panic、不除零
        assert!(group_power(0, 5).is_some());
        assert!(group_power(4, 0).is_none());
    }

    /// 2026-10-14 回归：`rows.csv` 的 p/q/reject 块**必须恒为 3 个字段**
    /// （早前无 p 值时写 2 个逗号 ⇒ 整行左移、`fingerprint` 整列消失）。
    #[test]
    fn csv_pq_block_always_has_three_fields() {
        let n_fields = |s: &str| s.split(',').count() - 1; // 前导逗号 ⇒ "-1"
        assert_eq!(n_fields(&csv_pq_block(None, 0.05)), 3);
        assert_eq!(n_fields(&csv_pq_block(Some((f64::NAN, f64::NAN)), 0.05)), 3);
        let s = csv_pq_block(Some((1e-20, 1e-20)), 0.05);
        assert_eq!(n_fields(&s), 3);
        assert!(s.contains("e-20"), "小 p 值必须走科学计数法，实得 {s}");
        assert!(s.ends_with(",1"), "q ≤ α ⇒ reject_bh=1，实得 {s}");
        assert!(csv_pq_block(Some((0.5, 0.9)), 0.05).ends_with(",0"));
    }

    #[test]
    fn group_equity_separates_top_and_bottom_for_a_perfect_factor() {
        // 4 只、2 天：因子值序与收益序完全一致 ⇒ 最高组赚、最低组亏
        let f = grid(4, &[&[1.0, 2.0, 3.0, 4.0], &[1.0, 2.0, 3.0, 4.0]]);
        let r = grid(
            4,
            &[&[-0.04, -0.02, 0.02, 0.04], &[-0.04, -0.02, 0.02, 0.04]],
        );
        let g = group_equity(&f, &r, 4, 4, None);
        assert_eq!(g.dates.len(), 2);
        assert!(g.spread > 0.0, "最高组净值应高于最低组");
        assert!(
            g.monotonicity > 0.99,
            "完美因子应单调，实得 {}",
            g.monotonicity
        );
    }

    #[test]
    fn paired_diff_keeps_only_common_dates() {
        let a = vec![(0usize, 0.5), (1, 0.5), (2, 0.5)];
        let r = vec![(1usize, 0.1), (2, 0.2)];
        let d = paired_diff(&a, &r);
        assert_eq!(d.len(), 2);
        assert!((d[0].1 - 0.4).abs() < 1e-15);
        assert!((d[1].1 - 0.3).abs() < 1e-15);
    }

    #[test]
    fn members_returns_is_equal_weight_over_the_listed_members_only() {
        // 2026-10-08 审查 F1：绩效必须由**实际持仓名单**合成（不是整组）。
        // 3 只、1 天：只买第 0、1 只 ⇒ 期望 (0.10 + 0.30)/2 = 0.20，而不是整组的 0.20(含 0.20)…
        // 用刻意不等的第三只（0.90）区分两种口径：整组均值 0.4333，名单均值 0.20。
        let r = grid(3, &[&[0.10, 0.30, 0.90]]);
        let members: DayMembers = vec![(0usize, vec![0usize, 1usize])];
        let got = members_returns(&r, &members);
        assert_eq!(got.len(), 1);
        assert!((got[0].1 - 0.20).abs() < 1e-15, "实得 {}", got[0].1);
        // 成员全 NaN 的日子 ⇒ NaN（不伪装成 0）
        let r2 = grid(3, &[&[f64::NAN, f64::NAN, 0.90]]);
        let got2 = members_returns(&r2, &members);
        assert!(got2[0].1.is_nan());
        // 空名单 ⇒ NaN（不给"看起来中性"的 0）
        let got3 = members_returns(&r, &vec![(0usize, vec![])]);
        assert!(got3[0].1.is_nan());
        // `--hold-n` 之后只留最极端 n 只 ⇒ 名单口径与整组不同（这正是 F1 修的那件事）
        let all = take_extreme(&[0usize, 1, 2], None, true);
        let top2 = take_extreme(&[0usize, 1, 2], Some(2), true);
        assert_eq!(all.len(), 3);
        assert_eq!(top2, vec![1usize, 2]);
    }
}
