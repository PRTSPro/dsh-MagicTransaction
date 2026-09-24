//! 数值格式化口径 —— 舍入与千分位（对齐 Python `round` / `f"{v:,.2f}"`）。
//! 两处都进 JSON 契约（交易明细 price/gross/fee、拒单消息里的数字），故属口径层。

/// 舍入 —— Python round(x, n)；half-away-from-zero（与 banker's 仅在恰好 .5 边界不同，互验是裁判）
pub fn round_n(x: f64, n: i32) -> f64 {
    let f = 10f64.powi(n);
    (x * f).round() / f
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
