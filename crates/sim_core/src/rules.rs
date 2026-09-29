//! A 股交易约束判定 —— 对齐 rules.py（口径见源文件头：零成交=停牌、
//! 收盘涨跌幅触限=封板、限幅按板块/代码段推断，ST 5% 未建模）。
//! 价格口径：涨跌幅是**绝对量**判定 → 用**原始价**（调用方保证 close 与 prev 同视图，
//! 见 bar_flags 注释）；本模块不做任何复权换算。
pub const LIMIT_TOL: f64 = 0.002;

/// 对齐 limit_pct：优先 stock_universe.market，缺失时按代码段推断
pub fn limit_pct(code: &str, market: Option<&str>) -> f64 {
    const BOARD: [(&str, f64); 5] = [
        ("主板", 0.10),
        ("中小板", 0.10),
        ("创业板", 0.20),
        ("科创板", 0.20),
        ("北交所", 0.30),
    ];
    if let Some(m) = market
        && let Some((_, p)) = BOARD.iter().find(|(k, _)| *k == m)
    {
        return *p;
    }
    let num = code.split('.').next().unwrap_or(code);
    if code.to_ascii_uppercase().ends_with(".BJ")
        || ["43", "83", "87", "88", "92"]
            .iter()
            .any(|p| num.starts_with(p))
    {
        return 0.30;
    }
    if ["300", "301", "688", "689"]
        .iter()
        .any(|p| num.starts_with(p))
    {
        return 0.20;
    }
    0.10
}

/// 对齐 bar_flags：停牌/涨停/跌停标签（停牌可与涨跌停叠加）；
/// Python 的 prev_close 真值且 close 非 None 才判涨跌停 —— 对应 prev 为 None/0 时跳过。
///
/// ⚠ `close` 与 `prev` **必须同口径**（只做比值，函数本身不关心是哪套视图）：
/// strategy 引擎传**原始价**（绝对量路径：撮合视图收盘 + 原始价日收盘），
/// 混用后复权价与原始价会算出差 adj_factor 倍的荒谬涨跌幅（除权日尤甚）；
/// sim_train 传其行情层同源收盘（day_adj 与 prev_close 同视图）。
pub fn bar_flags(
    vol: Option<i64>,
    close: Option<f64>,
    prev: Option<f64>,
    limit: f64,
    tol: f64,
) -> Vec<&'static str> {
    let mut flags = Vec::new();
    if vol.is_none_or(|v| v == 0) {
        flags.push("停牌");
    }
    if let (Some(p), Some(c)) = (prev, close)
        && p != 0.0
    {
        let ret = c / p - 1.0;
        if ret >= limit - tol {
            flags.push("涨停");
        } else if ret <= -(limit - tol) {
            flags.push("跌停");
        }
    }
    flags
}

/// 对齐 block_reason：按方向给出拒单原因；可成交返回 None
pub fn block_reason(side: &str, flags: &[&str]) -> Option<&'static str> {
    if flags.contains(&"停牌") {
        return Some("零成交（停牌/无成交），无法成交");
    }
    if side == "buy" && flags.contains(&"涨停") {
        return Some("收盘涨停封板，买不到");
    }
    if side == "sell" && flags.contains(&"跌停") {
        return Some("收盘跌停封板，卖不出");
    }
    None
}
