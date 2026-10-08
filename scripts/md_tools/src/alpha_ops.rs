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
pub const OPSET_VERSION: &str = "0.2.0-s2";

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
/// `vwap` 是**装配时派生**的列（A 股：`amount×1000/(vol×100+1)`，单位口径见设计文档 R1，
/// 开工前实测锚点）；`raw_*` 只用于可交易性判定，因子可引用但不建议。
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

#[cfg(test)]
mod tests {
    use super::*;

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
