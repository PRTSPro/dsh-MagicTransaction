//! 因子（alpha）算子目录 —— **只描述"有哪些算子、参数怎么解、暖机怎么推"**。
//!
//! S2 阶段本文件不含任何数值实现：数值算子核在 S3 落地（`alpha_ops` 的 `eval::*`），
//! 但**名单、元数、窗口约束、暖机推导**必须先冻结 —— 静态门 `alpha check` 依赖它们，
//! 而静态门是"因子定义是数据、必须可批量校验"这条设计的前提。
//!
//! 三条与参考实现（`HKUDS/Vibe-Trading`@`9a27a6e7`，`agent/src/factors/base.py`）对齐的约定：
//! 1. **算子名与语义照搬**（`ts_rank`/`ts_corr`/`decay_linear`/`safe_div`/`signed_power`…）——
//!    语义一致是跨实现逐值对拍的前提，改名会让对拍失去意义。
//! 2. **禁前视**：`delta`/`delay` 的位移量必须 ≥1 的**整数字面量**，负位移形式不提供。
//! 3. **NaN 只传播**：这里的元信息不表达 NaN 语义（那是 S3 的实现 + 单测），
//!    但暖机推导按"全窗口算子前 `n-1` 行恒 NaN"计算，与之一致。

/// 算子核语义版本 —— **任何算子语义变更必须递增**。
///
/// 它是因子指纹的组成部分（见设计文档 §9.3）：
/// `fingerprint = sha256(id ‖ formula_text ‖ OPSET_VERSION)`。
/// 递增后历史 IC 报告自动失效，不会出现"报告说 alive、今天复现不出来"却查不出原因。
/// `0.2.0-s2` → `0.3.0-s3`：S3 落地全部 19 个基础算子 + 7 个逐元素助手的数值实现。
/// `0.3.1-s4` → `0.3.2-s5`（2026-10-08 新模块审查 CRITICAL-01）：面板 **`vwap` 改口径** ——
/// 由「原始价 amount/vol」改为「**与 close 同视图**（后复权）= amount/vol × adj_factor」，
/// 原始价口径改名 **`raw_vwap`**。13 条引用 `vwap` 的因子（alpha101 11 + gtja191 2）的值因此
/// **整体改变**（实测 `alpha101_042` 的秩相关语义从 adj_factor 代理变回「收盘对均价」），
/// 而它们的 `formula_text` 一字未改 ⇒ **只能靠递增 OPSET 让历史报告失效**，
/// 否则会出现"报告说 alive、今天复现不出"却查不出原因（本常量存在的理由）。
pub const OPSET_VERSION: &str = "0.3.2-s5";

/// 参数位的类型约束。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ArgKind {
    /// 任意表达式
    Expr,
    /// **正整数字面量**（滚动窗口 / 位移量），且必须 ≥ `window_min`。
    /// 窗口不可参数化是刻意的：它让"这个因子用了几根 bar"在编译期就可判，
    /// 而不是等到运行期才发现窗口是 NaN。
    Window,
}

/// 算子的暖机贡献方式。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum WarmupKind {
    /// 截面算子：暖机 = 子表达式暖机的最大值（不额外消耗时间轴）
    CrossSection,
    /// 逐元素算子：暖机 = 各参数暖机的最大值
    Elem,
    /// 滚动窗口：暖机 = 非窗口参数暖机最大值 + (n-1)
    Rolling,
    /// 位移：暖机 = 子表达式暖机 + d
    Shift,
}

pub struct OpSpec {
    pub name: &'static str,
    pub kinds: &'static [ArgKind],
    /// `true` = 只接受字面量（窗口/位移量不许是表达式）
    pub warmup: WarmupKind,
    /// `kinds` 中窗口参数的下标（Rolling 用最后一个参数；Shift 用第 2 个）
    pub window_pos: Option<usize>,
    /// 窗口参数的最小值（`delta/delay` 为 1，即禁前视；滚动为 1）
    pub window_min: i64,
}

const E: ArgKind = ArgKind::Expr;
const W: ArgKind = ArgKind::Window;

/// 算子总表。顺序无关；查找按名字线性扫描（数量小，且 S2 只在 check 时用）。
pub const OPS: &[OpSpec] = &[
    // ── 基础算子 19（18 个照搬参考仓 + 我们提升为一等算子的 delay）────────────────
    OpSpec {
        name: "rank",
        kinds: &[E],
        warmup: WarmupKind::CrossSection,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "zscore",
        kinds: &[E],
        warmup: WarmupKind::CrossSection,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "scale",
        kinds: &[E],
        warmup: WarmupKind::CrossSection,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "ts_mean",
        kinds: &[E, W],
        warmup: WarmupKind::Rolling,
        window_pos: Some(1),
        window_min: 1,
    },
    OpSpec {
        name: "ts_std",
        kinds: &[E, W],
        warmup: WarmupKind::Rolling,
        window_pos: Some(1),
        window_min: 2,
    },
    OpSpec {
        name: "ts_max",
        kinds: &[E, W],
        warmup: WarmupKind::Rolling,
        window_pos: Some(1),
        window_min: 1,
    },
    OpSpec {
        name: "ts_min",
        kinds: &[E, W],
        warmup: WarmupKind::Rolling,
        window_pos: Some(1),
        window_min: 1,
    },
    OpSpec {
        name: "ts_sum",
        kinds: &[E, W],
        warmup: WarmupKind::Rolling,
        window_pos: Some(1),
        window_min: 1,
    },
    OpSpec {
        name: "ts_rank",
        kinds: &[E, W],
        warmup: WarmupKind::Rolling,
        window_pos: Some(1),
        window_min: 1,
    },
    OpSpec {
        name: "ts_argmax",
        kinds: &[E, W],
        warmup: WarmupKind::Rolling,
        window_pos: Some(1),
        window_min: 1,
    },
    OpSpec {
        name: "ts_argmin",
        kinds: &[E, W],
        warmup: WarmupKind::Rolling,
        window_pos: Some(1),
        window_min: 1,
    },
    OpSpec {
        name: "decay_linear",
        kinds: &[E, W],
        warmup: WarmupKind::Rolling,
        window_pos: Some(1),
        window_min: 1,
    },
    OpSpec {
        name: "ts_corr",
        kinds: &[E, E, W],
        warmup: WarmupKind::Rolling,
        window_pos: Some(2),
        window_min: 2,
    },
    OpSpec {
        name: "ts_cov",
        kinds: &[E, E, W],
        warmup: WarmupKind::Rolling,
        window_pos: Some(2),
        window_min: 2,
    },
    OpSpec {
        name: "delta",
        kinds: &[E, W],
        warmup: WarmupKind::Shift,
        window_pos: Some(1),
        window_min: 1,
    },
    OpSpec {
        name: "delay",
        kinds: &[E, W],
        warmup: WarmupKind::Shift,
        window_pos: Some(1),
        window_min: 1,
    },
    OpSpec {
        name: "signed_power",
        kinds: &[E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "safe_div",
        kinds: &[E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    // ── 逐元素助手（参考仓因子直接调 numpy，我们给 DSL 名）─────────────────────────
    OpSpec {
        name: "abs",
        kinds: &[E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "log",
        kinds: &[E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "log1p",
        kinds: &[E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "sign",
        kinds: &[E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "pow",
        kinds: &[E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "max2",
        kinds: &[E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "min2",
        kinds: &[E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "where",
        kinds: &[E, E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    // `to_float`：布尔/比较结果转 float，**NaN → 0.0**（pandas `.astype(float)` 语义）。
    // 它存在的唯一理由：参考实现把三元式写成 `a*cond + b*(1-cond)` 的算术组合，
    // 该形式下 `a` 的 NaN 会毒化整个表达式（NaN*0 == NaN）—— 这是刻意的保守语义，
    // 而 `where` 是 pandas 的惰性语义（cond 非真就取 b，不看 a）。两种形式都要能表达。
    OpSpec {
        name: "to_float",
        kinds: &[E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    // ── 算术 / 比较 / 逻辑（由解析器生成，不是用户手写函数名）───────────────────────
    OpSpec {
        name: "neg",
        kinds: &[E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "add",
        kinds: &[E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "sub",
        kinds: &[E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "mul",
        kinds: &[E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "div",
        kinds: &[E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "lt",
        kinds: &[E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "le",
        kinds: &[E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "gt",
        kinds: &[E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "ge",
        kinds: &[E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
    OpSpec {
        name: "eq",
        kinds: &[E, E],
        warmup: WarmupKind::Elem,
        window_pos: None,
        window_min: 0,
    },
];

pub fn find_op(name: &str) -> Option<&'static OpSpec> {
    OPS.iter().find(|o| o.name == name)
}

/// 面板列白名单（装配层能提供的列）。
///
/// **视图约定（2026-10-08 新模块审查 CRITICAL-01 定稿）**：不带前缀的价类列
/// （`open/high/low/close/vwap`）一律是**后复权**（信号/指标视图）；`raw_*`（含 `raw_vwap`）
/// 是**原始价**（撮合/涨跌停/绝对量视图），`raw_x = x / adj_factor`。
///
/// 🔴 `vwap = amount / vol × adj_factor`（A 股：本仓 vol=股、amount=元，R1 全市场实测）。
/// 参考仓的 `amount×1000/(vol×100+1)` 在本仓差 **10 倍**、`amount/(vol×100+1)` 差 **100 倍** ⇒ **勿抄**。
/// 同一表达式内**禁止**把 `vwap` 与 `raw_*` 混用（静态门会拒）。
/// **`returns` 不在本表**：它是内置派生标识（成本 1 根 bar，隐含依赖 `close`）。
pub const PANEL_COLS: &[&str] = &[
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "vwap",
    "raw_open",
    "raw_high",
    "raw_low",
    "raw_close",
    "raw_vwap",
    "adj_factor",
    "in_universe",
];

/// 内置派生标识 → 隐含依赖的面板列 + 暖机成本。
pub const DERIVED_IDENTS: &[(&str, &str, i64)] = &[
    // (名字, 隐含依赖列, 暖机成本)
    ("returns", "close", 1),
];

pub fn derived_ident(name: &str) -> Option<(&'static str, i64)> {
    DERIVED_IDENTS
        .iter()
        .find(|(n, _, _)| *n == name)
        .map(|(_, dep, cost)| (*dep, *cost))
}

// ════════════════════════════════════════════════════════════════ 数值实现（S3）
//
// 内存布局 `Grid` = **标的为主序**（`code * n_dates + date`）：每个标的的整条时间序列连续，
// 滚动算子沿时间轴相邻访问；截面算子按日跨块 gather 到一块 `n_codes` 的缓冲。
//
// NaN 语义（与 `base.py` 的 docstring 同一条铁律，逐条由单测钉死）：
// - 只传播、**绝不 fillna(0)**；缺失输入永不变成常数。
// - 任何算子输出非有限值（±inf）一律归 NaN；`Grid::set` 与 `sanitize` 是唯一写入口。
// - 全窗口算子（`min_periods == n`）在窗口含任何 NaN 时输出 NaN。
// - 常数窗口的相关系数 ⇒ NaN（不是 0）；除零 ⇒ NaN（不是 inf）。
//
// S3 只求**正确**：中间结果不做缓冲复用、不并行、不按需列装配（那分别是 S6/S5）。
use crate::alpha::Expr;
use std::collections::BTreeMap;

#[inline]
fn sanitize(v: f64) -> f64 {
    if v.is_finite() { v } else { f64::NAN }
}

#[inline]
fn nan_bin(a: f64, b: f64, f: impl Fn(f64, f64) -> f64) -> f64 {
    if a.is_nan() || b.is_nan() {
        f64::NAN
    } else {
        f(a, b)
    }
}

/// 宽矩阵：`data[code * n_dates + date]`。
#[derive(Debug, Clone)]
pub struct Grid {
    pub n_dates: usize,
    pub n_codes: usize,
    pub data: Vec<f64>,
}

impl Grid {
    pub fn new(n_dates: usize, n_codes: usize) -> Self {
        Self {
            n_dates,
            n_codes,
            data: vec![f64::NAN; n_dates * n_codes],
        }
    }

    pub fn filled(n_dates: usize, n_codes: usize, v: f64) -> Self {
        Self {
            n_dates,
            n_codes,
            data: vec![sanitize(v); n_dates * n_codes],
        }
    }

    #[inline]
    pub fn idx(&self, code: usize, date: usize) -> usize {
        code * self.n_dates + date
    }

    #[inline]
    pub fn at(&self, code: usize, date: usize) -> f64 {
        self.data[self.idx(code, date)]
    }

    #[inline]
    pub fn set(&mut self, code: usize, date: usize, v: f64) {
        let i = self.idx(code, date);
        self.data[i] = sanitize(v);
    }
}

/// 逐元素一元算子。
/// `np.sign` 语义：`±0` ⇒ `±0.0`，正 ⇒ 1.0，负 ⇒ -1.0。
///
/// ⚠️ **不能用 `f64::signum`** —— 它给 `(0.0).signum() == 1.0`，而参考实现的
/// `np.sign(0.0) == 0.0`（`agent/src/factors/base.py`：`signed_power` 用
/// `np.sign(arr) * np.power(np.abs(arr), p)`；`safe_div` 的注释也明写 `b == 0 → sign == 0`）。
/// 批3 算子 oracle 实测：`sign(0)` 我们给 1、参考给 0；`signed_power(0, 0)` 我们给 1、参考给 0。
#[inline]
fn np_sign(x: f64) -> f64 {
    if x == 0.0 {
        x // ±0.0 原样返回（保留符号位，与 np.sign 一致）
    } else {
        x.signum()
    }
}

fn map1(g: &Grid, f: impl Fn(f64) -> f64) -> Grid {
    let mut out = Grid::new(g.n_dates, g.n_codes);
    for (i, v) in g.data.iter().enumerate() {
        out.data[i] = sanitize(f(*v));
    }
    out
}

/// 逐元素二元算子（NaN 由 `f` 自己按 `nan_bin` 处理）。
fn map2(x: &Grid, y: &Grid, f: impl Fn(f64, f64) -> f64) -> Grid {
    let mut out = Grid::new(x.n_dates, x.n_codes);
    for i in 0..out.data.len() {
        out.data[i] = sanitize(f(x.data[i], y.data[i]));
    }
    out
}

/// 逐日截面算子：把一天横截面 gather 到缓冲，交给 `f`，再写回。
fn per_date(g: &Grid, f: impl Fn(&mut [f64])) -> Grid {
    let mut out = Grid::new(g.n_dates, g.n_codes);
    let mut buf = vec![0.0f64; g.n_codes];
    for d in 0..g.n_dates {
        for (c, slot) in buf.iter_mut().enumerate() {
            *slot = g.at(c, d);
        }
        f(&mut buf);
        for (c, v) in buf.iter().enumerate() {
            out.set(c, d, *v);
        }
    }
    out
}

/// 截面百分位秩（`method=average, pct=True, na_option=keep`），O(m log m)。
///
/// 与 pandas 一致：秩为 1 基、并列取平均、分母是**非 NaN 个数**；全 NaN 的行动保持全 NaN。
pub fn cross_rank_slice(vals: &mut [f64]) {
    let mut order: Vec<usize> = (0..vals.len()).filter(|&i| !vals[i].is_nan()).collect();
    if order.is_empty() {
        return; // 全 NaN：原样返回（na_option="keep"）
    }
    order.sort_by(|&a, &b| {
        vals[a]
            .partial_cmp(&vals[b])
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    let n = order.len() as f64;
    let mut i = 0usize;
    while i < order.len() {
        let mut j = i + 1;
        while j < order.len() && vals[order[j]] == vals[order[i]] {
            j += 1;
        }
        // 1 基平均秩：less_count + (eq_count + 1) / 2
        let rank_avg = i as f64 + 0.5 * ((j - i) as f64 + 1.0);
        let pct = rank_avg / n;
        for &k in &order[i..j] {
            vals[k] = pct;
        }
        i = j;
    }
}

/// 截面 z-score：`(x - 行均值) / 行样本标准差(ddof=1)`；σ ≤ 0 或有效样本 < 2 ⇒ 全 NaN。
pub fn zscore_slice(vals: &mut [f64]) {
    let valid: Vec<f64> = vals.iter().copied().filter(|v| !v.is_nan()).collect();
    if valid.len() < 2 {
        vals.fill(f64::NAN);
        return;
    }
    // 恒值截面：σ 精确为 0 ⇒ 全 NaN（同样不能留抵消残差）
    if is_constant(&valid) {
        vals.fill(f64::NAN);
        return;
    }
    let n = valid.len() as f64;
    let mean = valid.iter().sum::<f64>() / n;
    let var = valid.iter().map(|v| (v - mean) * (v - mean)).sum::<f64>() / (n - 1.0);
    let std = var.sqrt();
    if std.is_nan() || std <= 0.0 {
        vals.fill(f64::NAN);
        return;
    }
    for v in vals.iter_mut() {
        if !v.is_nan() {
            *v = (*v - mean) / std;
        }
    }
}

/// 截面 L1 归一：`x * a / Σ|x|`；Σ|x| ≤ 0 ⇒ 全 NaN。
pub fn scale_slice(vals: &mut [f64], a: f64) {
    let abs_sum: f64 = vals.iter().filter(|v| !v.is_nan()).map(|v| v.abs()).sum();
    if abs_sum.is_nan() || abs_sum <= 0.0 {
        vals.fill(f64::NAN);
        return;
    }
    for v in vals.iter_mut() {
        if !v.is_nan() {
            *v = *v * a / abs_sum;
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Roll {
    Mean,
    Sum,
    Std,
    Max,
    Min,
}

/// 窗口是否**恒值**（逐位比较，不依赖浮点抵消）。
///
/// 为什么必需：`mean = Σw/n` 未必还原原值（0.4 不是二进制精确数），于是"常数窗口"经两遍法
/// 会得到 `dx ≈ 1e-17`、`方差 ≈ 1e-34 > 0`，进而把**数学上无定义的相关系数**算成一个有限数。
/// S4 金标实测过这个假象（gtja191_130：参考侧 NaN、本仓 0.4）。恒值判定必须精确，不能靠抵消。
#[inline]
fn is_constant(w: &[f64]) -> bool {
    !w.is_empty() && w.iter().all(|v| *v == w[0])
}

/// 滚动窗口算子：窗口含任何 NaN ⇒ NaN（`min_periods = n`）；前 `n-1` 行 NaN。
fn rolling(g: &Grid, n: usize, kind: Roll) -> Grid {
    let mut out = Grid::new(g.n_dates, g.n_codes);
    if n == 0 {
        return out;
    }
    for c in 0..g.n_codes {
        let base = c * g.n_dates;
        for d in n - 1..g.n_dates {
            let w = &g.data[base + d + 1 - n..base + d + 1];
            if w.iter().any(|v| v.is_nan()) {
                continue;
            }
            let v = match kind {
                Roll::Mean => w.iter().sum::<f64>() / n as f64,
                Roll::Sum => w.iter().sum::<f64>(),
                Roll::Std => {
                    if n < 2 {
                        f64::NAN
                    } else if is_constant(w) {
                        0.0 // 恒值窗口：样本标准差精确为 0（不能留 1e-17 的抵消残差）
                    } else {
                        let mean = w.iter().sum::<f64>() / n as f64;
                        let var =
                            w.iter().map(|x| (x - mean) * (x - mean)).sum::<f64>() / (n - 1) as f64;
                        var.sqrt()
                    }
                }
                Roll::Max => w.iter().copied().fold(f64::NEG_INFINITY, f64::max),
                Roll::Min => w.iter().copied().fold(f64::INFINITY, f64::min),
            };
            out.data[base + d] = sanitize(v);
        }
    }
    out
}

/// 窗口内**末值**的百分位秩（平均秩处理并列）；窗口含任何 NaN ⇒ NaN。
fn ts_rank(g: &Grid, n: usize) -> Grid {
    let mut out = Grid::new(g.n_dates, g.n_codes);
    if n == 0 {
        return out;
    }
    for c in 0..g.n_codes {
        let base = c * g.n_dates;
        for d in n - 1..g.n_dates {
            let w = &g.data[base + d + 1 - n..base + d + 1];
            if w.iter().any(|v| v.is_nan()) {
                continue;
            }
            let last = w[n - 1];
            let less = w.iter().filter(|x| **x < last).count() as f64;
            let eq = w.iter().filter(|x| **x == last).count() as f64;
            out.data[base + d] = sanitize((less + 0.5 * (eq + 1.0)) / n as f64);
        }
    }
    out
}

/// 滚动 argmax/argmin：窗口内 0 基下标（**从窗口起点数**），并列取最早；窗口含 NaN ⇒ NaN。
fn ts_arg(g: &Grid, n: usize, want_max: bool) -> Grid {
    let mut out = Grid::new(g.n_dates, g.n_codes);
    if n == 0 {
        return out;
    }
    for c in 0..g.n_codes {
        let base = c * g.n_dates;
        for d in n - 1..g.n_dates {
            let w = &g.data[base + d + 1 - n..base + d + 1];
            if w.iter().any(|v| v.is_nan()) {
                continue;
            }
            let mut best = 0usize;
            for i in 1..n {
                let better = if want_max {
                    w[i] > w[best]
                } else {
                    w[i] < w[best]
                };
                if better {
                    best = i;
                }
            }
            out.data[base + d] = best as f64;
        }
    }
    out
}

/// 线性衰减加权均值：窗口内位置 i（0=最旧）权重 `n-i`，归一化；窗口含任何 NaN ⇒ NaN。
fn decay_linear(g: &Grid, n: usize) -> Grid {
    let mut out = Grid::new(g.n_dates, g.n_codes);
    if n == 0 {
        return out;
    }
    let wsum: f64 = (1..=n).map(|k| k as f64).sum();
    for c in 0..g.n_codes {
        let base = c * g.n_dates;
        for d in n - 1..g.n_dates {
            let w = &g.data[base + d + 1 - n..base + d + 1];
            if w.iter().any(|v| v.is_nan()) {
                continue;
            }
            let mut acc = 0.0f64;
            for (i, v) in w.iter().enumerate() {
                acc += v * (n - i) as f64 / wsum;
            }
            out.data[base + d] = sanitize(acc);
        }
    }
    out
}

/// 滚动协方差/相关系数（ddof=1）。常数窗口 ⇒ NaN（不是 0）。
fn ts_cov_corr(x: &Grid, y: &Grid, n: usize, corr: bool) -> Grid {
    let mut out = Grid::new(x.n_dates, x.n_codes);
    if n < 2 {
        return out;
    }
    for c in 0..x.n_codes {
        let base = c * x.n_dates;
        for d in n - 1..x.n_dates {
            let wx = &x.data[base + d + 1 - n..base + d + 1];
            let wy = &y.data[base + d + 1 - n..base + d + 1];
            if wx.iter().any(|v| v.is_nan()) || wy.iter().any(|v| v.is_nan()) {
                continue;
            }
            // 恒值窗口：先做**精确**判定（见 `is_constant` 的说明），避免抵消残差把
            // "无定义的相关系数"算成有限值；协方差对恒值序列数学上精确为 0。
            let cx = is_constant(wx);
            let cy = is_constant(wy);
            if !corr && (cx || cy) {
                out.data[base + d] = 0.0;
                continue;
            }
            if corr && (cx || cy) {
                continue; // 留 NaN
            }
            let mx = wx.iter().sum::<f64>() / n as f64;
            let my = wy.iter().sum::<f64>() / n as f64;
            let mut cov = 0.0f64;
            let mut vx = 0.0f64;
            let mut vy = 0.0f64;
            for i in 0..n {
                let dx = wx[i] - mx;
                let dy = wy[i] - my;
                cov += dx * dy;
                vx += dx * dx;
                vy += dy * dy;
            }
            let denom = (n - 1) as f64;
            let cov = cov / denom;
            let sx = (vx / denom).sqrt();
            let sy = (vy / denom).sqrt();
            let v = if !corr {
                cov
            } else if sx > 0.0 && sy > 0.0 {
                cov / (sx * sy)
            } else {
                f64::NAN // 常数窗口：相关系数无定义 ⇒ NaN
            };
            out.data[base + d] = sanitize(v);
        }
    }
    out
}

/// 位移：`delay(x, d)`；前 d 行 NaN。`d >= 1` 由静态门与这里双保险。
fn delay(g: &Grid, d: usize) -> Grid {
    let mut out = Grid::new(g.n_dates, g.n_codes);
    if d == 0 || d > g.n_dates {
        return out; // 禁前视：d=0 视为非法，输出全 NaN（静态门已先拦）
    }
    for c in 0..g.n_codes {
        let base = c * g.n_dates;
        out.data[base + d..base + g.n_dates].copy_from_slice(&g.data[base..base + g.n_dates - d]);
    }
    out
}

/// `returns = close / close.shift(1) - 1`（`fill_method=None` 语义：缺口不填）。
fn returns_grid(close: &Grid) -> Grid {
    let prev = delay(close, 1);
    let mut out = Grid::new(close.n_dates, close.n_codes);
    for i in 0..out.data.len() {
        let c = close.data[i];
        let p = prev.data[i];
        out.data[i] = if c.is_nan() || p.is_nan() || p == 0.0 {
            f64::NAN
        } else {
            sanitize(c / p - 1.0)
        };
    }
    out
}

fn safe_div_grid(a: &Grid, b: &Grid) -> Grid {
    map2(a, b, |x, y| {
        if x.is_nan() || y.is_nan() || y == 0.0 {
            f64::NAN
        } else {
            x / (y + 1e-12 * y.signum())
        }
    })
}

/// 观测到达遮罩：把"最近 n 根内列 C 全有观测"之外的格子置 NaN。
///
/// 这是 `observed_over` 在本仓的落地形式（元数据 `obs_mask`，不是 DSL 函数）。
/// 窗口不足 n 根（暖机段）也判未观测 —— 与参考实现 `min_periods=n` 的行为一致。
pub fn apply_obs_mask(
    g: &Grid,
    panels: &BTreeMap<String, Grid>,
    mask: &[(String, i64)],
) -> Result<Grid, String> {
    if mask.is_empty() {
        return Ok(g.clone());
    }
    let mut out = g.clone();
    for (col, n) in mask {
        let n = usize::try_from(*n).map_err(|_| format!("obs_mask 的 {col} 长度非法: {n}"))?;
        let p = panels
            .get(col)
            .ok_or_else(|| format!("obs_mask 需要列 '{col}'"))?;
        for c in 0..g.n_codes {
            let base = c * g.n_dates;
            for d in 0..g.n_dates {
                let observed = d + 1 >= n
                    && !p.data[base + d + 1 - n..base + d + 1]
                        .iter()
                        .any(|v| v.is_nan());
                if !observed {
                    out.data[base + d] = f64::NAN;
                }
            }
        }
    }
    Ok(out)
}

/// 合成面板的默认尺寸：**必须够长以过最长暖机**（纵切里最长是 252 根的
/// `academic_carhart_mom`，300 根才保证它不会因"全 NaN"被硬门误判成坏因子）。
pub const SMOKE_DATES: usize = 300;
/// 合成面板的标的数。
///
/// ⚠️ 不能太小：截面秩的取值个数 = 标的数，标的太少（如 5 只）会让 `ts_corr(rank(x), rank(y), n)`
/// 的窗口频繁"恒值" ⇒ 相关无定义 ⇒ NaN 泛滥，把合法因子误判成"NaN 占比超硬门"
/// （S4 实测：5 只时 `gtja191_130` 的 NaN 占比 95.2% 被判红，20 只时恢复正常）。
/// 真 A 股是全市场截面，冒烟面板必须至少具备"秩取值足够密"的性质。
pub const SMOKE_CODES: usize = 20;

/// 确定性合成面板（**不是真数据**）—— `alpha check --smoke` 用它验证"公式真能跑通"。
///
/// 为什么需要它：静态门只能证明"定义自洽"，证明不了"这条公式在算子上不会炸、不会全是 NaN"。
/// 生成规则（固定种子的 LCG，逐次运行完全一致）：价格随机游走且恒正、
/// `high ≥ max(o,c)`、`low ≤ min(o,c)`、量额为正、`vwap=(o+h+l+c)/4`。
///
/// ⚠️ 它与 S4 的金标面板**不是同一个**：金标要用参考仓的 `RandomState(42)` 30×5 生成器做逐值对拍；
/// 这里只要求"够长能过暖机 + 形状正确 + 数值有限"。
///
/// 🔴 2026-10-08 审查 L1-01：**必须给全 `PANEL_COLS` 的每一列**（修复前只有 7 列，
/// 而静态门白名单允许 `raw_*`/`adj_factor`/`in_universe`）⇒ 合法因子在 `--smoke` 下被判
/// `invalid`（"缺列"），门禁第 18 域跟着变红。库内 223 条暂无一引用，属**潜在**缺陷，
/// 但只要有人加一条 `raw_close/close` 型因子就会当场假红。
/// 视图口径与真面板一致：`raw_x = x / adj_factor`（`adj_factor` 逐 code 取 1.0/1.5/2.0 三档，
/// 让"两视图确实不同"这件事在冒烟里也可观测）；`in_universe` 恒 1（冒烟不做池过滤）。
pub fn synthetic_panel(n_dates: usize, n_codes: usize) -> BTreeMap<String, Grid> {
    let mut state: u64 = 42;
    let mut next = move || {
        state = state
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        ((state >> 11) as f64) / ((1u64 << 53) as f64)
    };
    let mut close = Grid::new(n_dates, n_codes);
    let mut open = Grid::new(n_dates, n_codes);
    let mut high = Grid::new(n_dates, n_codes);
    let mut low = Grid::new(n_dates, n_codes);
    let mut volume = Grid::new(n_dates, n_codes);
    let mut amount = Grid::new(n_dates, n_codes);
    let mut vwap = Grid::new(n_dates, n_codes);
    let mut adj = Grid::new(n_dates, n_codes);
    let mut in_universe = Grid::new(n_dates, n_codes);
    let mut raw_open = Grid::new(n_dates, n_codes);
    let mut raw_high = Grid::new(n_dates, n_codes);
    let mut raw_low = Grid::new(n_dates, n_codes);
    let mut raw_close = Grid::new(n_dates, n_codes);
    let mut raw_vwap = Grid::new(n_dates, n_codes);
    for c in 0..n_codes {
        let mut px = 10.0 + 5.0 * next();
        for d in 0..n_dates {
            let o = px;
            px = (px * (1.0 + 0.02 * (next() - 0.5))).max(0.5);
            let cl = px;
            let hi = o.max(cl) + 0.5 * next();
            let lo = (o.min(cl) - 0.5 * next()).max(0.01);
            let vol = 1000.0 + 1000.0 * next();
            close.set(c, d, cl);
            open.set(c, d, o);
            high.set(c, d, hi);
            low.set(c, d, lo);
            volume.set(c, d, vol);
            amount.set(c, d, vol * cl);
            vwap.set(c, d, (o + hi + lo + cl) / 4.0);
            // 复权因子三档（确定性）⇒ raw_* = x / adj 与不带前缀的列**确实不同**
            let a = 1.0 + 0.5 * ((c % 3) as f64);
            adj.set(c, d, a);
            in_universe.set(c, d, 1.0);
            raw_open.set(c, d, o / a);
            raw_high.set(c, d, hi / a);
            raw_low.set(c, d, lo / a);
            raw_close.set(c, d, cl / a);
            raw_vwap.set(c, d, vwap.at(c, d) / a);
        }
    }
    let mut m = BTreeMap::new();
    m.insert("close".to_string(), close);
    m.insert("open".to_string(), open);
    m.insert("high".to_string(), high);
    m.insert("low".to_string(), low);
    m.insert("volume".to_string(), volume);
    m.insert("amount".to_string(), amount);
    m.insert("vwap".to_string(), vwap);
    m.insert("adj_factor".to_string(), adj);
    m.insert("in_universe".to_string(), in_universe);
    m.insert("raw_open".to_string(), raw_open);
    m.insert("raw_high".to_string(), raw_high);
    m.insert("raw_low".to_string(), raw_low);
    m.insert("raw_close".to_string(), raw_close);
    m.insert("raw_vwap".to_string(), raw_vwap);
    debug_assert_eq!(
        m.len(),
        PANEL_COLS.len(),
        "冒烟面板必须与 PANEL_COLS 逐列同构（L1-01）"
    );
    m
}

/// 求值上下文。
pub struct Ctx<'a> {
    pub panels: &'a BTreeMap<String, Grid>,
    pub n_dates: usize,
    pub n_codes: usize,
    /// 求 `defs` 体时传 `None`（本仓 `defs` 不许引用别的 `defs`，静态门已强制）
    pub defs: Option<&'a BTreeMap<String, Expr>>,
}

fn need(args: &[Expr], n: usize, name: &str) -> Result<(), String> {
    if args.len() == n {
        Ok(())
    } else {
        Err(format!("算子 {name} 需要 {n} 个参数，实得 {}", args.len()))
    }
}

fn win_of(e: &Expr, name: &str) -> Result<usize, String> {
    match e {
        Expr::Num(v) => Ok(*v as usize),
        _ => Err(format!("算子 {name} 的窗口/位移参数必须是字面量")),
    }
}

/// 表达式求值：**NaN 只传播**；未知列/算子一律 Err（fail-closed，不返回全 NaN 冒充成功）。
pub fn eval(e: &Expr, ctx: &Ctx) -> Result<Grid, String> {
    match e {
        Expr::Num(v) => Ok(Grid::filled(ctx.n_dates, ctx.n_codes, *v)),
        Expr::Ident(name, pos) => {
            // defs 里的名字优先（静态门保证 defs 不引用别的 defs，故这里只有一层）
            if let Some(d) = ctx.defs.and_then(|defs| defs.get(name)) {
                let sub = Ctx {
                    panels: ctx.panels,
                    n_dates: ctx.n_dates,
                    n_codes: ctx.n_codes,
                    defs: None,
                };
                return eval(d, &sub);
            }
            if name == "returns" {
                let close = ctx
                    .panels
                    .get("close")
                    .ok_or_else(|| format!("位置 {pos}: returns 需要面板列 close"))?;
                return Ok(returns_grid(close));
            }
            ctx.panels
                .get(name)
                .cloned()
                .ok_or_else(|| format!("位置 {pos}: 面板缺列 '{name}'"))
        }
        Expr::Call(name, args, pos) => {
            let a = |i: usize| eval(&args[i], ctx);
            let bad = |m: String| format!("位置 {pos}: {m}");
            match name.as_str() {
                "rank" => {
                    need(args, 1, name).map_err(bad)?;
                    Ok(per_date(&a(0)?, cross_rank_slice))
                }
                "zscore" => {
                    need(args, 1, name).map_err(bad)?;
                    Ok(per_date(&a(0)?, zscore_slice))
                }
                "scale" => {
                    need(args, 1, name).map_err(bad)?;
                    Ok(per_date(&a(0)?, |s| scale_slice(s, 1.0)))
                }
                "ts_mean" | "ts_std" | "ts_max" | "ts_min" | "ts_sum" => {
                    need(args, 2, name).map_err(bad)?;
                    let n = win_of(&args[1], name).map_err(bad)?;
                    let kind = match name.as_str() {
                        "ts_mean" => Roll::Mean,
                        "ts_std" => Roll::Std,
                        "ts_max" => Roll::Max,
                        "ts_min" => Roll::Min,
                        _ => Roll::Sum,
                    };
                    Ok(rolling(&a(0)?, n, kind))
                }
                "ts_rank" => {
                    need(args, 2, name).map_err(bad)?;
                    Ok(ts_rank(&a(0)?, win_of(&args[1], name).map_err(bad)?))
                }
                "ts_argmax" | "ts_argmin" => {
                    need(args, 2, name).map_err(bad)?;
                    Ok(ts_arg(
                        &a(0)?,
                        win_of(&args[1], name).map_err(bad)?,
                        name == "ts_argmax",
                    ))
                }
                "decay_linear" => {
                    need(args, 2, name).map_err(bad)?;
                    Ok(decay_linear(&a(0)?, win_of(&args[1], name).map_err(bad)?))
                }
                "ts_corr" | "ts_cov" => {
                    need(args, 3, name).map_err(bad)?;
                    let n = win_of(&args[2], name).map_err(bad)?;
                    Ok(ts_cov_corr(&a(0)?, &a(1)?, n, name == "ts_corr"))
                }
                "delta" => {
                    need(args, 2, name).map_err(bad)?;
                    let d = win_of(&args[1], name).map_err(bad)?;
                    let x = a(0)?;
                    let p = delay(&x, d);
                    Ok(map2(&x, &p, |xx, pp| nan_bin(xx, pp, |u, v| u - v)))
                }
                "delay" => {
                    need(args, 2, name).map_err(bad)?;
                    Ok(delay(&a(0)?, win_of(&args[1], name).map_err(bad)?))
                }
                "signed_power" => {
                    need(args, 2, name).map_err(bad)?;
                    Ok(map2(&a(0)?, &a(1)?, |x, p: f64| {
                        // np_sign（不是 f64::signum）：x=0 时 sign 必须是 0，否则 (0, p=0) 会得 1 而非 0
                        nan_bin(x, p, |xx, pp| np_sign(xx) * xx.abs().powf(pp))
                    }))
                }
                "safe_div" | "div" => {
                    need(args, 2, name).map_err(bad)?;
                    Ok(safe_div_grid(&a(0)?, &a(1)?))
                }
                "add" => {
                    need(args, 2, name).map_err(bad)?;
                    Ok(map2(&a(0)?, &a(1)?, |x, y| nan_bin(x, y, |u, v| u + v)))
                }
                "sub" => {
                    need(args, 2, name).map_err(bad)?;
                    Ok(map2(&a(0)?, &a(1)?, |x, y| nan_bin(x, y, |u, v| u - v)))
                }
                "mul" => {
                    need(args, 2, name).map_err(bad)?;
                    Ok(map2(&a(0)?, &a(1)?, |x, y| nan_bin(x, y, |u, v| u * v)))
                }
                "neg" => {
                    need(args, 1, name).map_err(bad)?;
                    Ok(map1(&a(0)?, |x| -x))
                }
                "abs" => {
                    need(args, 1, name).map_err(bad)?;
                    Ok(map1(&a(0)?, f64::abs))
                }
                "sign" => {
                    need(args, 1, name).map_err(bad)?;
                    Ok(map1(&a(0)?, np_sign))
                }
                "log" => {
                    need(args, 1, name).map_err(bad)?;
                    Ok(map1(&a(0)?, |x| if x > 0.0 { x.ln() } else { f64::NAN }))
                }
                "log1p" => {
                    need(args, 1, name).map_err(bad)?;
                    Ok(map1(
                        &a(0)?,
                        |x| if x > -1.0 { x.ln_1p() } else { f64::NAN },
                    ))
                }
                "pow" => {
                    need(args, 2, name).map_err(bad)?;
                    Ok(map2(&a(0)?, &a(1)?, |x, p: f64| {
                        nan_bin(x, p, |xx, pp| xx.powf(pp))
                    }))
                }
                "max2" => {
                    need(args, 2, name).map_err(bad)?;
                    Ok(map2(&a(0)?, &a(1)?, |x, y| nan_bin(x, y, f64::max)))
                }
                "min2" => {
                    need(args, 2, name).map_err(bad)?;
                    Ok(map2(&a(0)?, &a(1)?, |x, y| nan_bin(x, y, f64::min)))
                }
                "where" => {
                    need(args, 3, name).map_err(bad)?;
                    let (c, x, y) = (a(0)?, a(1)?, a(2)?);
                    let mut out = Grid::new(c.n_dates, c.n_codes);
                    for i in 0..out.data.len() {
                        // cond 严格为 1.0 才取 a，否则取 b（含 cond 为 NaN —— 与 pandas where 一致）
                        out.data[i] = sanitize(if c.data[i] == 1.0 {
                            x.data[i]
                        } else {
                            y.data[i]
                        });
                    }
                    Ok(out)
                }
                "to_float" => {
                    need(args, 1, name).map_err(bad)?;
                    // pandas `.astype(float)`：True→1.0、False→0.0、**NaN→0.0**
                    Ok(map1(&a(0)?, |x| if x.is_nan() { 0.0 } else { x }))
                }
                "lt" | "le" | "gt" | "ge" | "eq" => {
                    need(args, 2, name).map_err(bad)?;
                    let f = |u: f64, v: f64| match name.as_str() {
                        "lt" => u < v,
                        "le" => u <= v,
                        "gt" => u > v,
                        "ge" => u >= v,
                        _ => u == v,
                    };
                    // 任一操作数 NaN ⇒ NaN（**不是 0.0**）：NaN 比较不得产生"裁决"
                    Ok(map2(&a(0)?, &a(1)?, |x, y| {
                        if x.is_nan() || y.is_nan() {
                            f64::NAN
                        } else if f(x, y) {
                            1.0
                        } else {
                            0.0
                        }
                    }))
                }
                other => Err(format!("位置 {pos}: 未知算子 '{other}'")),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn smoke_panel_covers_every_panel_col() {
        // 2026-10-08 审查 L1-01：`--smoke` 面板曾只有 7 列，而静态门白名单允许
        // `raw_*/adj_factor/in_universe` ⇒ 合法因子在冒烟下被判 invalid。
        let p = synthetic_panel(SMOKE_DATES, SMOKE_CODES);
        for col in PANEL_COLS {
            assert!(
                p.contains_key(*col),
                "冒烟面板缺列 {col}（PANEL_COLS 共 {}）",
                PANEL_COLS.len()
            );
        }
        assert_eq!(p.len(), PANEL_COLS.len(), "不许有白名单外的多余列");
        // 视图口径：raw_x == x / adj_factor（adj 三档 ⇒ 两视图确实不同）
        // ⚠️ `Grid::at(code, date)` —— 参数序是 (码, 日)
        let a = p["adj_factor"].at(0, 0);
        assert!((p["raw_close"].at(0, 0) - p["close"].at(0, 0) / a).abs() < 1e-12);
        let b = p["adj_factor"].at(1, 0);
        assert!(
            (b - a).abs() > 1e-9,
            "adj_factor 应逐 code 不同（否则视图口径不可观测）"
        );
    }

    #[test]
    fn op_names_are_unique() {
        let mut seen = std::collections::HashSet::new();
        for o in OPS {
            assert!(seen.insert(o.name), "算子重名: {}", o.name);
        }
    }

    #[test]
    fn window_ops_declare_a_window_position() {
        for o in OPS {
            match o.warmup {
                WarmupKind::Rolling | WarmupKind::Shift => {
                    let pos = o.window_pos.expect("窗口/位移算子必须声明 window_pos");
                    assert_eq!(
                        o.kinds.get(pos),
                        Some(&ArgKind::Window),
                        "{}: window_pos 指向的参数位必须是 Window",
                        o.name
                    );
                }
                _ => {}
            }
        }
    }

    #[test]
    fn shift_ops_forbid_lookahead() {
        for name in ["delta", "delay"] {
            let o = find_op(name).unwrap();
            assert_eq!(o.window_min, 1, "{name} 必须禁止 0/负位移（禁前视）");
        }
    }

    #[test]
    fn base_ops_cover_design_list() {
        // 设计文档 §5.1 的 19 个基础算子 + 7 个逐元素助手，一个都不能少
        for n in [
            "rank",
            "zscore",
            "scale",
            "ts_mean",
            "ts_std",
            "ts_max",
            "ts_min",
            "ts_rank",
            "ts_argmax",
            "ts_argmin",
            "ts_corr",
            "ts_cov",
            "decay_linear",
            "delta",
            "delay",
            "signed_power",
            "safe_div",
            "abs",
            "log",
            "log1p",
            "sign",
            "pow",
            "max2",
            "min2",
            "where",
        ] {
            assert!(find_op(n).is_some(), "缺算子 {n}");
        }
        assert!(PANEL_COLS.contains(&"vwap"), "vwap 必须是面板列");
        assert!(
            derived_ident("returns").is_some(),
            "returns 必须是内置派生标识"
        );
    }
}

/// S3 数值算子核的单测：**每个算子至少钉一条 NaN/暖机/边界判据**。
///
/// 判据来源：参考仓 `base.py` 的 docstring 与 `agent/tests/test_factor_operators.py`
/// （`ts_rank` 快路径 vs pandas、暖机前 n-1 行 NaN、常数窗口相关为 NaN 等）。
#[cfg(test)]
mod eval_tests {
    use super::*;
    use crate::alpha::parse_expr;

    /// 按**日期为主序**给测试面板填值：`rows[date][code]`，内部转成标的为主序。
    fn grid(n_codes: usize, rows: &[&[f64]]) -> Grid {
        let n_dates = rows.len();
        let mut g = Grid::new(n_dates, n_codes);
        for (d, row) in rows.iter().enumerate() {
            assert_eq!(row.len(), n_codes, "第 {d} 行列数不符");
            for c in 0..n_codes {
                g.data[c * n_dates + d] = row[c];
            }
        }
        g
    }

    /// 单列面板的便捷构造（`rows[d][0]`）。
    fn g1(vals: &[f64]) -> Grid {
        let rows: Vec<Vec<f64>> = vals.iter().map(|v| vec![*v]).collect();
        let refs: Vec<&[f64]> = rows.iter().map(|r| r.as_slice()).collect();
        grid(1, &refs)
    }

    fn panels_with(name: &str, g: Grid) -> BTreeMap<String, Grid> {
        let mut m = BTreeMap::new();
        m.insert(name.to_string(), g);
        m
    }

    fn ev(src: &str, panels: &BTreeMap<String, Grid>) -> Grid {
        let (nd, nc) = panels
            .values()
            .next()
            .map(|g| (g.n_dates, g.n_codes))
            .unwrap();
        let e = parse_expr(src).expect("表达式应可解析");
        eval(
            &e,
            &Ctx {
                panels,
                n_dates: nd,
                n_codes: nc,
                defs: None,
            },
        )
        .unwrap_or_else(|e| panic!("求值失败 {src}: {e}"))
    }

    fn col(g: &Grid, c: usize) -> Vec<f64> {
        (0..g.n_dates).map(|d| g.at(c, d)).collect()
    }

    fn approx(actual: &[f64], expected: &[f64]) {
        assert_eq!(actual.len(), expected.len(), "长度不符");
        for (i, (a, e)) in actual.iter().zip(expected.iter()).enumerate() {
            if e.is_nan() {
                assert!(a.is_nan(), "第 {i} 项应为 NaN，实得 {a}");
            } else {
                assert!((a - e).abs() <= 1e-12, "第 {i} 项 {a} != {e}");
            }
        }
    }

    // ── 滚动窗口：暖机 + 值 ────────────────────────────────────────────────────
    #[test]
    fn rolling_mean_sum_max_min_warmup_and_values() {
        let p = panels_with("close", g1(&[1.0, 2.0, 3.0, 4.0]));
        approx(
            &col(&ev("ts_mean(close, 2)", &p), 0),
            &[f64::NAN, 1.5, 2.5, 3.5],
        );
        approx(
            &col(&ev("ts_sum(close, 2)", &p), 0),
            &[f64::NAN, 3.0, 5.0, 7.0],
        );
        approx(
            &col(&ev("ts_max(close, 3)", &p), 0),
            &[f64::NAN, f64::NAN, 3.0, 4.0],
        );
        approx(
            &col(&ev("ts_min(close, 3)", &p), 0),
            &[f64::NAN, f64::NAN, 1.0, 2.0],
        );
        // 暖机 = 前 n-1 行（n=2 → 1 行；n=3 → 2 行）
    }

    #[test]
    fn rolling_std_uses_sample_ddof1() {
        let p = panels_with("close", g1(&[1.0, 2.0, 3.0]));
        // 窗口 3：[1,2,3] 样本标准差 ddof=1 = 1.0（总体标准差会是 0.8165…）
        approx(
            &col(&ev("ts_std(close, 3)", &p), 0),
            &[f64::NAN, f64::NAN, 1.0],
        );
    }

    // ── 时序秩 / argmax / 衰减 ────────────────────────────────────────────────
    #[test]
    fn ts_rank_is_percentile_of_last_value() {
        let up = panels_with("close", g1(&[1.0, 2.0, 3.0]));
        approx(
            &col(&ev("ts_rank(close, 3)", &up), 0),
            &[f64::NAN, f64::NAN, 1.0],
        );
        let down = panels_with("close", g1(&[3.0, 2.0, 1.0]));
        approx(
            &col(&ev("ts_rank(close, 3)", &down), 0),
            &[f64::NAN, f64::NAN, 1.0 / 3.0],
        );
        // 并列取平均秩：[1,2,2] 末值 2 → less=1、eq=2 → (1 + (2+1)/2) / 3 = 2.5/3
        let ties = panels_with("close", g1(&[1.0, 2.0, 2.0]));
        approx(
            &col(&ev("ts_rank(close, 3)", &ties), 0),
            &[f64::NAN, f64::NAN, 2.5 / 3.0],
        );
    }

    #[test]
    fn ts_argmax_argmin_count_from_window_start_and_ties_take_earliest() {
        let p = panels_with("close", g1(&[5.0, 1.0, 3.0]));
        approx(
            &col(&ev("ts_argmax(close, 3)", &p), 0),
            &[f64::NAN, f64::NAN, 0.0],
        );
        let p = panels_with("close", g1(&[1.0, 3.0, 5.0]));
        approx(
            &col(&ev("ts_argmax(close, 3)", &p), 0),
            &[f64::NAN, f64::NAN, 2.0],
        );
        approx(
            &col(&ev("ts_argmin(close, 3)", &p), 0),
            &[f64::NAN, f64::NAN, 0.0],
        );
        // 并列取最早
        let p = panels_with("close", g1(&[4.0, 4.0, 1.0]));
        approx(
            &col(&ev("ts_argmax(close, 3)", &p), 0),
            &[f64::NAN, f64::NAN, 0.0],
        );
    }

    #[test]
    fn decay_linear_weights_are_n_to_1() {
        let p = panels_with("close", g1(&[1.0, 2.0, 3.0]));
        // (1*3 + 2*2 + 3*1) / (3+2+1) = 10/6
        approx(
            &col(&ev("decay_linear(close, 3)", &p), 0),
            &[f64::NAN, f64::NAN, 10.0 / 6.0],
        );
    }

    // ── 相关 / 协方差 ─────────────────────────────────────────────────────────
    #[test]
    fn ts_corr_perfect_is_one_and_constant_window_is_nan() {
        let mut m = BTreeMap::new();
        m.insert("close".to_string(), g1(&[1.0, 2.0, 3.0, 4.0]));
        m.insert("volume".to_string(), g1(&[2.0, 4.0, 6.0, 8.0]));
        let got = ev("ts_corr(close, volume, 3)", &m);
        approx(&col(&got, 0), &[f64::NAN, f64::NAN, 1.0, 1.0]);

        let mut m2 = BTreeMap::new();
        m2.insert("close".to_string(), g1(&[1.0, 2.0, 3.0, 4.0]));
        m2.insert("volume".to_string(), g1(&[7.0, 7.0, 7.0, 7.0]));
        // 常数窗口：相关无定义 ⇒ NaN（绝不是 0）
        approx(
            &col(&ev("ts_corr(close, volume, 3)", &m2), 0),
            &[f64::NAN, f64::NAN, f64::NAN, f64::NAN],
        );
    }

    #[test]
    fn ts_cov_is_sample_covariance() {
        let mut m = BTreeMap::new();
        m.insert("close".to_string(), g1(&[1.0, 2.0, 3.0]));
        m.insert("volume".to_string(), g1(&[1.0, 2.0, 3.0]));
        // 样本协方差（ddof=1）= ((−1)²+0+1²)/2 = 1.0
        approx(
            &col(&ev("ts_cov(close, volume, 3)", &m), 0),
            &[f64::NAN, f64::NAN, 1.0],
        );
    }

    // ── 位移 / 禁前视 ─────────────────────────────────────────────────────────
    #[test]
    fn delta_and_delay_shift_with_warmup() {
        let p = panels_with("close", g1(&[1.0, 3.0, 6.0]));
        approx(&col(&ev("delay(close, 1)", &p), 0), &[f64::NAN, 1.0, 3.0]);
        approx(&col(&ev("delta(close, 1)", &p), 0), &[f64::NAN, 2.0, 3.0]);
        // 双保险：即便绕过静态门，d=0 也不能"看现在"（输出全 NaN 而非原值）
        approx(
            &col(&ev("delay(close, 0)", &p), 0),
            &[f64::NAN, f64::NAN, f64::NAN],
        );
    }

    #[test]
    fn returns_skips_first_bar_and_never_fills_gaps() {
        let p = panels_with("close", g1(&[100.0, 110.0, 99.0]));
        approx(&col(&ev("returns", &p), 0), &[f64::NAN, 0.1, -0.1]);
        // 缺口保持 NaN（fill_method=None 语义）
        let p = panels_with("close", g1(&[100.0, f64::NAN, 99.0]));
        approx(&col(&ev("returns", &p), 0), &[f64::NAN, f64::NAN, f64::NAN]);
    }

    // ── 逐元素：除零 / 定义域 / ±inf ──────────────────────────────────────────
    #[test]
    fn division_by_zero_yields_nan_for_both_spellings() {
        let mut m = BTreeMap::new();
        m.insert("a".to_string(), g1(&[6.0, 6.0, 6.0]));
        m.insert("b".to_string(), g1(&[3.0, 0.0, 0.0]));
        approx(
            &col(&ev("safe_div(a, b)", &m), 0),
            &[2.0, f64::NAN, f64::NAN],
        );
        approx(&col(&ev("a / b", &m), 0), &[2.0, f64::NAN, f64::NAN]);
    }

    #[test]
    fn signed_power_keeps_sign_while_pow_does_not() {
        let p = panels_with("close", g1(&[-4.0, 4.0, 0.0]));
        let half = panels_with("p", g1(&[0.5, 0.5, 0.5]));
        let mut m = p;
        for (k, v) in half {
            m.insert(k, v);
        }
        // signed_power(-4, .5) = -2；pow(-4, .5) = NaN（IEEE，负底数配非整数指数）
        approx(
            &col(&ev("signed_power(close, p)", &m), 0),
            &[-2.0, 2.0, 0.0],
        );
        approx(&col(&ev("pow(close, p)", &m), 0), &[f64::NAN, 2.0, 0.0]);
    }

    #[test]
    fn log_and_log1p_domains_are_nan_not_neg_inf() {
        let p = panels_with("close", g1(&[0.0, -1.0, 1.0]));
        approx(&col(&ev("log(close)", &p), 0), &[f64::NAN, f64::NAN, 0.0]);
        approx(
            &col(&ev("log1p(close)", &p), 0),
            &[0.0, f64::NAN, std::f64::consts::LN_2],
        );
    }

    #[test]
    fn max2_min2_propagate_nan_do_not_take_the_other_side() {
        let mut m = BTreeMap::new();
        m.insert("a".to_string(), g1(&[1.0, f64::NAN, 3.0]));
        m.insert("b".to_string(), g1(&[9.0, 2.0, 1.0]));
        approx(&col(&ev("max2(a, b)", &m), 0), &[9.0, f64::NAN, 3.0]);
        approx(&col(&ev("min2(a, b)", &m), 0), &[1.0, f64::NAN, 1.0]);
    }

    #[test]
    fn non_finite_result_is_nanized() {
        let p = panels_with("close", g1(&[1e308, 1.0, 1.0]));
        // 1e308 * 1e308 → +inf ⇒ 必须归 NaN（禁 ±inf 是全系统硬门）
        let out = ev("mul(close, close)", &p);
        assert!(
            out.data[0].is_nan(),
            "±inf 必须归 NaN，实得 {}",
            out.data[0]
        );
    }

    // ── 截面算子 ──────────────────────────────────────────────────────────────
    #[test]
    fn rank_is_percentile_with_average_ties() {
        // 一天 4 只：[1,2,2,3] → 0.25 / 0.625 / 0.625 / 1.0
        let g = grid(4, &[&[1.0, 2.0, 2.0, 3.0]]);
        let out = ev("rank(close)", &panels_with("close", g));
        approx(&col(&out, 0), &[0.25]);
        approx(&col(&out, 1), &[0.625]);
        approx(&col(&out, 2), &[0.625]);
        approx(&col(&out, 3), &[1.0]);
    }

    #[test]
    fn rank_all_nan_row_stays_nan() {
        let g = grid(2, &[&[f64::NAN, f64::NAN]]);
        let out = ev("rank(close)", &panels_with("close", g));
        assert!(out.data.iter().all(|v| v.is_nan()));
    }

    /// 独立实现复核：截面秩用**暴力定义**（1 基平均秩 = 1 + less + (eq−1)/2，再除以非 NaN 个数）
    /// 与 `cross_rank_slice` 的分组走法互验 —— 防止"写错公式但自测也照着抄"。
    #[test]
    fn cross_rank_matches_independent_average_rank_reference() {
        let mut vals: Vec<f64> = Vec::new();
        let mut s: u64 = 0x9E37_79B9_7F4A_7C15;
        for _ in 0..9 {
            s = s
                .wrapping_mul(6364136223846793005)
                .wrapping_add(1442695040888963407);
            vals.push(((s >> 33) % 5) as f64); // 0..5 ⇒ 大量并列，专门压测平均秩
        }
        vals[3] = f64::NAN; // 掺一个缺口
        vals[7] = f64::NAN;
        let expected: Vec<f64> = {
            let valid: Vec<f64> = vals.iter().copied().filter(|v| !v.is_nan()).collect();
            let m = valid.len() as f64;
            vals.iter()
                .map(|v| {
                    if v.is_nan() {
                        return f64::NAN;
                    }
                    let less = valid.iter().filter(|x| **x < *v).count() as f64;
                    let eq = valid.iter().filter(|x| **x == *v).count() as f64;
                    (1.0 + less + (eq - 1.0) / 2.0) / m
                })
                .collect()
        };
        let mut got = vals.clone();
        cross_rank_slice(&mut got);
        approx(&got, &expected);
    }

    #[test]
    fn zscore_uses_sample_std_and_rejects_zero_variance() {
        let g = grid(3, &[&[1.0, 2.0, 3.0]]);
        let out = ev("zscore(close)", &panels_with("close", g));
        approx(
            &[out.at(0, 0), out.at(1, 0), out.at(2, 0)],
            &[-1.0, 0.0, 1.0],
        );

        let flat = grid(3, &[&[5.0, 5.0, 5.0]]);
        let out = ev("zscore(close)", &panels_with("close", flat));
        assert!(
            out.data.iter().all(|v| v.is_nan()),
            "σ=0 必须全 NaN（不是 0）"
        );
    }

    #[test]
    fn scale_normalizes_l1_mass() {
        let g = grid(3, &[&[1.0, -2.0, 3.0]]);
        let out = ev("scale(close)", &panels_with("close", g));
        approx(
            &[out.at(0, 0), out.at(1, 0), out.at(2, 0)],
            &[1.0 / 6.0, -2.0 / 6.0, 3.0 / 6.0],
        );
        let sum: f64 = out.data.iter().map(|v| v.abs()).sum();
        assert!((sum - 1.0).abs() < 1e-12);
    }

    // ── 条件门 / 比较门（R11 的核心） ─────────────────────────────────────────
    #[test]
    fn where_picks_second_when_cond_is_nan_or_false() {
        let mut m = BTreeMap::new();
        m.insert("c".to_string(), g1(&[1.0, 0.0, f64::NAN]));
        m.insert("a".to_string(), g1(&[10.0, 10.0, 10.0]));
        m.insert("b".to_string(), g1(&[20.0, 20.0, 20.0]));
        approx(&col(&ev("where(c, a, b)", &m), 0), &[10.0, 20.0, 20.0]);
    }

    #[test]
    fn comparison_with_nan_is_nan_not_zero() {
        let mut m = BTreeMap::new();
        m.insert("a".to_string(), g1(&[f64::NAN, 1.0, 2.0]));
        m.insert("b".to_string(), g1(&[1.0, 2.0, 1.0]));
        approx(&col(&ev("a < b", &m), 0), &[f64::NAN, 1.0, 0.0]);
        // 与 pandas 的差异登记：pandas `(a<b).astype(float)` 会把 NaN 变 0.0；
        // 本仓保留 NaN，靠 where 的"非 1.0 取 b"与 obs_mask 得到与参考实现相同的可观测结果（R11）。
        approx(&col(&ev("where(a < b, a, b)", &m), 0), &[1.0, 1.0, 1.0]);
    }

    // ── 缺口与遮罩 ────────────────────────────────────────────────────────────
    #[test]
    fn nan_propagates_through_nested_windows() {
        let p = panels_with("close", g1(&[1.0, f64::NAN, 3.0, 4.0]));
        approx(
            &col(&ev("ts_sum(ts_mean(close, 2), 2)", &p), 0),
            &[f64::NAN, f64::NAN, f64::NAN, f64::NAN],
        );
    }

    #[test]
    fn obs_mask_hides_warmup_and_gap_cells() {
        let gap = g1(&[1.0, 2.0, f64::NAN, 4.0, 5.0]);
        let factor = g1(&[9.0, 9.0, 9.0, 9.0, 9.0]);
        let panels = panels_with("close", gap.clone());
        let masked = apply_obs_mask(&factor, &panels, &[("close".to_string(), 2)]).unwrap();
        // n=2：d=0 暖机不足 → 遮蔽；d=1 窗口 [1,2] 全观测 → 保留；
        // d=2 窗口 [2,NaN] → 遮蔽；d=3 窗口 [NaN,4] → 遮蔽；d=4 窗口 [4,5] → 保留
        approx(&col(&masked, 0), &[f64::NAN, 9.0, f64::NAN, f64::NAN, 9.0]);
    }

    // ── fail-closed ──────────────────────────────────────────────────────────
    #[test]
    fn eval_missing_column_or_operator_is_error() {
        let p = panels_with("close", g1(&[1.0, 2.0]));
        let (nd, nc) = (2usize, 1usize);
        let err = eval(
            &parse_expr("market_cap").unwrap(),
            &Ctx {
                panels: &p,
                n_dates: nd,
                n_codes: nc,
                defs: None,
            },
        )
        .unwrap_err();
        assert!(err.contains("面板缺列"), "{err}");
        let err = eval(
            &parse_expr("ts_wobble(close)").unwrap(),
            &Ctx {
                panels: &p,
                n_dates: nd,
                n_codes: nc,
                defs: None,
            },
        )
        .unwrap_err();
        assert!(err.contains("未知算子"), "{err}");
    }

    #[test]
    fn defs_resolve_and_returns_needs_close() {
        let p = panels_with("close", g1(&[10.0, 20.0]));
        let mut defs = BTreeMap::new();
        defs.insert("d".to_string(), parse_expr("close * 2").unwrap());
        let out = eval(
            &parse_expr("d + close").unwrap(),
            &Ctx {
                panels: &p,
                n_dates: 2,
                n_codes: 1,
                defs: Some(&defs),
            },
        )
        .unwrap();
        approx(&col(&out, 0), &[30.0, 60.0]);
    }

    // ── 端到端冒烟：一条真实因子定义的公式在真算子上跑通 ──────────────────────
    #[test]
    fn qlib_ma5_smoke_matches_hand_value() {
        let p = panels_with("close", g1(&[1.0, 2.0, 3.0, 4.0, 5.0, 6.0]));
        let out = ev("safe_div(ts_mean(close, 5), close)", &p);
        // d=4: mean(1..5)=3 / 5 = 0.6；d=5: mean(2..6)=4 / 6 = 0.666666…
        approx(
            &col(&out, 0),
            &[f64::NAN, f64::NAN, f64::NAN, f64::NAN, 0.6, 4.0 / 6.0],
        );
    }

    #[test]
    fn grid_layout_is_symbol_major() {
        let g = grid(2, &[&[1.0, 2.0], &[3.0, 4.0]]);
        assert_eq!(g.n_dates, 2);
        assert_eq!(g.n_codes, 2);
        assert_eq!(g.at(0, 0), 1.0); // code=0,date=0
        assert_eq!(g.at(1, 0), 2.0); // code=1,date=0
        assert_eq!(g.at(0, 1), 3.0); // code=0,date=1
        assert_eq!(g.at(1, 1), 4.0);
        assert_eq!(g.idx(1, 1), 1 * 2 + 1);
    }
}
