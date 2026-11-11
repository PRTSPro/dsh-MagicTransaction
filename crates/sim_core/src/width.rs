//! 显示宽度 —— **全仓唯一的 Rust 实现**（DEF-20261110-67 / 硬性约定三）。
//!
//! 口径与 `scripts/v2/宽度.py` **逐字节同源**（同一份 Python `unicodedata` 生成的区间表
//! `width_tables.rs`），三条规则完全一致：
//! 1. ANSI CSI 序列 `ESC [ 参数 终止字母` 不占列 ⇒ 先剥；
//! 2. 组合字符（`combining != 0`）占 0 列（**判断在 3 之前** —— 有 3 段码位既是 W/F 又是组合字符）；
//! 3. 东亚宽/全角（EAW ∈ {W, F}）占 2 列；
//! 4. 其余一律 1 列。
//!
//! 为什么不引 `unicode-width` crate（2026-11-11 实测）：它按**字素簇**给宽度
//! （`"a\u{200B}b"` = 2、`"❤\u{FE0F}"` = 2），而 Python 侧冻结口径是**逐字符 EAW**
//! （= 3 与 1）⇒ 24 条金标里「零宽空格」「变体选择符」两条必然对不上。
//! 两侧必须同源 ⇒ 用生成的 EAW 表；也顺带不碰 `Cargo.toml`（不引新依赖 ⇒ 不触发 DuckDB 冷编）。
//!
//! ⚠️ 已知限制（与 Python 侧同一份登记）：逐字符 EAW ≠ 字素簇口径 —— `⚠️`(U+26A0+VS16)、
//! `❤️`、`🇨🇳` 在真终端占 2 列这里算 1/1/2；`👨‍👩‍👧` 真终端 2 列这里算 12。修 = 改判据，需老板签字。
//!
//! 判据：`%PY% scripts\v2\质检\宽度对拍.py`（24 探针 Python ⟷ Rust ⟷ 金标 + `--full` 全码位）。

// ⚠️ 必须写 `#[path]`：Rust 2018+ 里 `width.rs`（非 mod.rs）的子模块默认去 `src/width/` 找，
// 而本表与 `width.rs` 平级放在 `src/width_tables.rs`（表是生成物，不想再套一层目录）。
#[path = "width_tables.rs"]
mod width_tables;

pub use width_tables::{TABLES_SPEC, WIDE_RANGES, ZERO_RANGES};

use std::borrow::Cow;

/// 口径版本号（与 `scripts/v2/宽度.py::WIDTH_SPEC`、`宽度对拍.py::SPEC` 三处同值）。
pub const SPEC: &str = "eaw-wf2-combining0-ansi-strip/unidata-15.1.0";

/// 对齐方式（同 Python `str.ljust` / `rjust` / `center`）。
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Align {
    Left,
    Right,
    Center,
}

#[inline]
fn in_ranges(table: &[(u32, u32)], cp: u32) -> bool {
    table
        .binary_search_by(|&(lo, hi)| {
            if hi < cp {
                std::cmp::Ordering::Less
            } else if lo > cp {
                std::cmp::Ordering::Greater
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_ok()
}

/// 单个码位是否占 2 列（东亚宽/全角）。
#[inline]
fn wide_ch(c: char) -> bool {
    in_ranges(width_tables::WIDE, c as u32)
}

/// 单个码位是否占 0 列（组合字符）。
#[inline]
fn zero_ch(c: char) -> bool {
    in_ranges(width_tables::ZERO, c as u32)
}

/// 剥掉 ANSI CSI 序列（`ESC [ 数字/分号* 终止字母`）—— 与 Python `ANSI_CSI` 正则等价：
/// 匹配不上时**原样保留** ESC（Python 的 `re.sub` 同样不替换）。
pub fn strip_ansi(s: &str) -> Cow<'_, str> {
    if !s.contains('\u{1b}') {
        return Cow::Borrowed(s);
    }
    let cs: Vec<char> = s.chars().collect();
    let mut out = String::with_capacity(s.len());
    let mut i = 0usize;
    while i < cs.len() {
        if cs[i] == '\u{1b}' {
            let mut j = i + 1;
            if j < cs.len() && cs[j] == '[' {
                j += 1;
                while j < cs.len() && (cs[j].is_ascii_digit() || cs[j] == ';') {
                    j += 1;
                }
                if j < cs.len() && cs[j].is_ascii_alphabetic() {
                    i = j + 1; // 吞掉整条 CSI（含终止字母）
                    continue;
                }
            }
        }
        out.push(cs[i]);
        i += 1;
    }
    Cow::Owned(out)
}

/// 单个码位占几列：组合字符 0 / 东亚宽或全角 2 / 其余 1。
/// Python 侧同名 `char_width`；逐字符截断/补位请用它，**不要** `disp_width(&c.to_string())`
/// （会为每个字符做一次分配）。
#[inline]
pub fn char_width(c: char) -> usize {
    if zero_ch(c) {
        0
    } else if wide_ch(c) {
        2
    } else {
        1
    }
}

/// 字符串在终端占的列数（硬性约定三：中文按显示宽度对齐，不能用 `chars().count()`）。
pub fn disp_width(s: &str) -> usize {
    if s.is_empty() {
        return 0;
    }
    strip_ansi(s).chars().map(char_width).sum()
}

/// 按列宽补空格到 `width` 列（语义同 Python `宽度.pad`）。
pub fn pad(s: &str, width: usize, align: Align) -> String {
    let dw = disp_width(s);
    if dw >= width {
        return s.to_string();
    }
    let gap = width - dw;
    match align {
        Align::Right => format!("{}{}", " ".repeat(gap), s),
        Align::Center => {
            let left = gap / 2;
            format!("{}{}{}", " ".repeat(left), s, " ".repeat(gap - left))
        }
        Align::Left => format!("{}{}", s, " ".repeat(gap)),
    }
}

/// 按列宽截断；超宽时保留 `width - 宽(ellipsis)` 列再接 `ellipsis`（默认 `…` 占 1 列）。
pub fn truncate(s: &str, width: usize, ellipsis: &str) -> String {
    if width == 0 {
        return String::new();
    }
    if disp_width(s) <= width {
        return s.to_string();
    }
    let ew = disp_width(ellipsis);
    if ew >= width {
        return ellipsis.to_string();
    }
    let keep = width - ew;
    let mut out = String::new();
    let mut acc = 0usize;
    for c in strip_ansi(s).chars() {
        let cw = char_width(c);
        if acc + cw > keep {
            break; // 宽字符越界就整字丢弃（不留半个字）
        }
        out.push(c);
        acc += cw;
    }
    out.push_str(ellipsis);
    out
}

/// 先截断到 `width` 列，再按 `align` 补齐 —— 表格单元格的常用组合。
pub fn fit(s: &str, width: usize, align: Align) -> String {
    pad(&truncate(s, width, "…"), width, align)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cjk_is_two_and_ascii_one() {
        assert_eq!(disp_width("abc"), 3);
        assert_eq!(disp_width("中文对齐"), 8);
        assert_eq!(disp_width("涨幅 12.34%"), 4 + 1 + 6);
    }

    #[test]
    fn ansi_combining_and_emoji() {
        assert_eq!(disp_width("\u{1b}[31m红色\u{1b}[0m"), 4, "ANSI 不占列");
        assert_eq!(disp_width("e\u{301}"), 1, "combining = 0");
        assert_eq!(disp_width("✅通过"), 6, "U+2705 EAW=W ⇒ 2");
    }

    #[test]
    fn pad_truncate_fit() {
        assert_eq!(pad("域", 4, Align::Left), "域  ");
        assert_eq!(pad("域", 4, Align::Right), "  域");
        assert_eq!(truncate("中文对齐", 5, "…"), "中文…");
        assert_eq!(fit("中文对齐", 6, Align::Left), "中文… ");
    }
}
