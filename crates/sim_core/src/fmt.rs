//! 数值格式化口径 —— 舍入与千分位（对齐 Python `round` / `f"{v:,.2f}"`）。
//! 两处都进 JSON 契约（交易明细 price/gross/fee、拒单消息里的数字），故属口径层。

/// 舍入 —— **严格对齐 Python `round(x, n)`**（对精确 f64 值做 round-half-even）。
///
/// 旧实现是 `x×10^n` 后 `f64::round()`（half-away-from-zero），在 f64 边界值上与
/// Python 差 1 分：2026-09-24 双引擎黄金比对在真实数据上抓到
/// （gross=8608010.715 → ×100 恰为 ...071.5 → 旧法进位 .72、Python .71，2/266 笔）。
/// Rust 的 `{:.*}` 格式化基于精确值做 half-even，与 Python 同规则 ——
/// 这才兑现本函数"对齐 Python round"的声明（互验即裁判）。
pub fn round_n(x: f64, n: i32) -> f64 {
    format!("{:.*}", n.max(0) as usize, x)
        .parse::<f64>()
        .unwrap_or(x)
}

/// 千分位定点格式（对齐 Python f"{v:,.2f}" —— Rust 格式化无内置千分位）
pub fn group_fixed(v: f64, decimals: usize) -> String {
    let s = format!("{v:.decimals$}");
    let (sign, body) = match s.strip_prefix('-') {
        Some(r) => ("-", r),
        None => ("", s.as_str()),
    };
    let (ip, fp) = match body.split_once('.') {
        Some((a, b)) => (a, Some(b)),
        None => (body, None),
    };
    let mut grouped = String::new();
    let n = ip.len();
    for (i, c) in ip.chars().enumerate() {
        if i > 0 && (n - i) % 3 == 0 {
            grouped.push(',');
        }
        grouped.push(c);
    }
    let mut out = String::from(sign);
    out.push_str(&grouped);
    if let Some(f) = fp {
        out.push('.');
        out.push_str(f);
    }
    out
}
