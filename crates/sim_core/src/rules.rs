//! A 股交易约束判定 —— 口径（零成交=停牌、收盘涨跌幅触限=封板、限幅按板块/代码段推断）。
//!
//! **限幅的三类标的**（DEF-20261110-75）：
//! · 主板/中小板 `0.10` · 创业板/科创板 `0.20` · 北交所 `0.30` —— `limit_pct` 按板块/代码段推断；
//! · **ST / \*ST ⇒ `0.05`**（仅主板/中小板；注册制后创业板/科创板 ST 仍 20%、北交所 30%）
//!   —— 由 [`limit_pct_of`] 按**名称**判定（需要调用方给 `name`）；
//! · **上市首 5 个交易日无涨跌幅限制 ⇒ `None`**（无限制，见 [`bar_flags_opt`]）——
//!   由 [`limit_pct_of`] 按 `list_age_days` 判定（需要调用方给上市日）。
//!
//! ⚠️ **谁必须给名字/上市日**：`limit_pct`（两参）保持"只按代码段推断"的旧口径、行为不变；
//! 完整口径走 `limit_pct_of(code, market, name, list_age_days)`。引擎侧当前**没有**逐日 ST
//! 状态与上市日输入（`biz` 无历史 ST 标记列），所以 `strategy_rs` 仍走两参版本 —— 缺口在
//! `engine.rs::unmodeled` 里如实登记，**不是**静默忽略。
//!
//! 价格口径：涨跌幅是**绝对量**判定 → 用**原始价**（调用方保证 close 与 prev 同视图，
//! 见 bar_flags 注释）；本模块不做任何复权换算。
pub const LIMIT_TOL: f64 = 0.002;

/// ST / \*ST 的涨跌幅限幅（**仅主板/中小板**；创业板/科创板注册制后 ST 仍 20%、北交所 30%）。
pub const ST_LIMIT: f64 = 0.05;

/// 上市首 N 个交易日**无涨跌幅限制**（科创板/创业板注册制口径；主板新股首日另有 44% 口径，
/// 本模块**未建模** —— 见 `strategy_rs::engine::unmodeled` ③）。
pub const NEW_LISTING_NO_LIMIT_DAYS: u32 = 5;

/// 名称是否为 ST/\*ST（含 `SST` / `S*ST` 这类历史前缀）。
///
/// 只认**前缀**，且前缀之后不能紧跟 ASCII 字母（防 `STAR…` 这种英文名被误判）。
/// ⚠️ 名称是**当前名**：用它判历史 bar 会引入前视（改名前的 ST 状态不可回推）——
/// 回测接线必须先有**逐日** ST 标记；本函数只做"当日"判定。
pub fn is_st_name(name: &str) -> bool {
    let up = name.trim().to_ascii_uppercase();
    let rest = match ["S*ST", "*ST", "SST", "ST"]
        .iter()
        .find_map(|p| up.strip_prefix(p))
    {
        Some(r) => r,
        None => return false,
    };
    !rest.chars().next().is_some_and(|c| c.is_ascii_alphabetic())
}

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

/// **完整限幅口径**（DEF-20261110-75）：板块/代码段 + ST + 新股上市初期。
///
/// 返回 `None` = **当日无涨跌幅限制**（上市首 [`NEW_LISTING_NO_LIMIT_DAYS`] 个交易日），
/// 此时调用方必须用 [`bar_flags_opt`]（不要拿 `None` 当 0 或 10% 去比）。
///
/// 优先级（自高到低）：
/// 1. `list_age_days < 5` ⇒ `None`（新股无限制）；
/// 2. 板块限幅 ≤ 10%（主板/中小板）且名称是 ST/\*ST ⇒ [`ST_LIMIT`]（5%）；
/// 3. 否则 = [`limit_pct`]（创业板/科创板 20%、北交所 30%；这些板块的 ST 不降档）。
pub fn limit_pct_of(
    code: &str,
    market: Option<&str>,
    name: Option<&str>,
    list_age_days: Option<u32>,
) -> Option<f64> {
    if let Some(age) = list_age_days
        && age < NEW_LISTING_NO_LIMIT_DAYS
    {
        return None;
    }
    let board = limit_pct(code, market);
    if board <= 0.10 && name.is_some_and(is_st_name) {
        return Some(ST_LIMIT);
    }
    Some(board)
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

/// [`bar_flags`] 的 Option 版：`limit = None`（当日无涨跌幅限制，如新股上市首 5 日）
/// ⇒ **只判停牌，不判涨跌停**（不拿 10%/20% 去比，也不把 `None` 当 0）。
pub fn bar_flags_opt(
    vol: Option<i64>,
    close: Option<f64>,
    prev: Option<f64>,
    limit: Option<f64>,
    tol: f64,
) -> Vec<&'static str> {
    match limit {
        Some(l) => bar_flags(vol, close, prev, l, tol),
        None => {
            let mut flags = Vec::new();
            if vol.is_none_or(|v| v == 0) {
                flags.push("停牌");
            }
            flags
        }
    }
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

#[cfg(test)]
mod tests {
    use super::*;

    const TOL: f64 = LIMIT_TOL;

    /// 分母 = 3 类标的（主板 / ST / 新股）：先钉住"改之前的老口径"（代码段），
    /// 它是 4h/5% 判定的基线，**不许被本次改动顺手改掉**。
    #[test]
    fn limit_pct_code_segment_unchanged() {
        // 主板 / 中小板
        assert_eq!(limit_pct("600000.SH", None), 0.10);
        assert_eq!(limit_pct("000001.SZ", None), 0.10);
        assert_eq!(limit_pct("002001.SZ", None), 0.10);
        // 创业板 / 科创板
        assert_eq!(limit_pct("300001.SZ", None), 0.20);
        assert_eq!(limit_pct("301001.SZ", None), 0.20);
        assert_eq!(limit_pct("688001.SH", None), 0.20);
        assert_eq!(limit_pct("689009.SH", None), 0.20);
        // 北交所（后缀或代码段）
        assert_eq!(limit_pct("830799.BJ", None), 0.30);
        assert_eq!(limit_pct("430047.BJ", None), 0.30);
        assert_eq!(limit_pct("920001.SH", None), 0.30);
        // market 显式给出时优先（stock_universe.market）
        assert_eq!(limit_pct("600000.SH", Some("创业板")), 0.20);
        assert_eq!(limit_pct("300001.SZ", Some("主板")), 0.10);
        assert_eq!(limit_pct("600000.SH", Some("北交所")), 0.30);
        assert_eq!(limit_pct("600000.SH", Some("未知板块")), 0.10); // 认不出 ⇒ 代码段兜底
    }

    /// 第 2 类标的：ST / *ST 在**主板/中小板**降到 5%；创业板/科创板/北交所的 ST 不降档。
    #[test]
    fn limit_pct_of_st_is_5pct_on_main_board() {
        for name in ["ST天山", "*ST天山", "SST天山", "S*ST天山", " st天山 "] {
            assert_eq!(
                limit_pct_of("600000.SH", None, Some(name), None),
                Some(0.05),
                "名称 {name:?} 应判 ST ⇒ 5%"
            );
        }
        // 非 ST：维持板块口径（负对照 —— 不许把普通票也降成 5%）
        assert_eq!(
            limit_pct_of("600000.SH", None, Some("天山股份"), None),
            Some(0.10)
        );
        // 创业板 / 科创板 ST：注册制后仍是 20%（板块口径覆盖 ST）
        assert_eq!(
            limit_pct_of("300001.SZ", None, Some("*ST创业"), None),
            Some(0.20)
        );
        assert_eq!(
            limit_pct_of("688001.SH", None, Some("*ST科创"), None),
            Some(0.20)
        );
        // 北交所 ST：30%
        assert_eq!(
            limit_pct_of("830799.BJ", None, Some("*ST北交"), None),
            Some(0.30)
        );
        // 没有名字 ⇒ 老口径（引擎当前就是这条路径）
        assert_eq!(limit_pct_of("600000.SH", None, None, None), Some(0.10));
    }

    /// 第 3 类标的：新股上市首 5 个交易日**无涨跌幅限制**（`None`），第 6 日起恢复板块口径。
    #[test]
    fn limit_pct_of_new_listing_has_no_limit_first_5_days() {
        for age in 0..NEW_LISTING_NO_LIMIT_DAYS {
            assert_eq!(
                limit_pct_of("688001.SH", None, None, Some(age)),
                None,
                "上市第 {age} 日应无涨跌幅限制"
            );
        }
        assert_eq!(limit_pct_of("688001.SH", None, None, Some(5)), Some(0.20));
        assert_eq!(limit_pct_of("600000.SH", None, None, Some(5)), Some(0.10));
        // 新股判定优先于 ST（名称即便带 ST 也不改变"无限制"）
        assert_eq!(
            limit_pct_of("600000.SH", None, Some("*ST新股"), Some(1)),
            None
        );
    }

    /// 夹具（acceptance 字面要求）：**ST 涨停 bar 必须被判 flagged**，普通 10% 的同一根 bar 不判。
    #[test]
    fn bar_flags_marks_st_limit_up_bar() {
        let (vol, prev) = (Some(100_i64), 10.0_f64);
        let close = 10.50; // +5%
        let st_limit = limit_pct_of("600000.SH", None, Some("*ST甲"), None).unwrap();
        assert_eq!(st_limit, ST_LIMIT);
        let st_flags = bar_flags(vol, Some(close), Some(prev), st_limit, TOL);
        assert!(
            st_flags.contains(&"涨停"),
            "ST +5% 应判涨停封板：{st_flags:?}"
        );
        assert_eq!(block_reason("buy", &st_flags), Some("收盘涨停封板，买不到"));
        // 负对照：同一根 bar 按普通 10% 口径 ⇒ 不算涨停（正是修前的错判）
        let normal = bar_flags(vol, Some(close), Some(prev), 0.10, TOL);
        assert!(
            !normal.contains(&"涨停"),
            "10% 口径下 +5% 不该判涨停：{normal:?}"
        );
        assert_eq!(block_reason("buy", &normal), None);
        // 跌停方向同理（5% 跌停 ⇒ 卖不出）
        let st_down = bar_flags(vol, Some(9.50), Some(prev), st_limit, TOL);
        assert!(st_down.contains(&"跌停"), "{st_down:?}");
        assert_eq!(block_reason("sell", &st_down), Some("收盘跌停封板，卖不出"));
    }

    /// 新股无限制：`limit=None` ⇒ 即便 +40% 也不判涨跌停；停牌照旧判。
    #[test]
    fn bar_flags_opt_without_limit_never_flags_limit() {
        let flags = bar_flags_opt(Some(100), Some(14.0), Some(10.0), None, TOL);
        assert!(
            flags.is_empty(),
            "+40% 在无涨跌幅限制日不该判封板：{flags:?}"
        );
        assert_eq!(block_reason("buy", &flags), None);
        let halted = bar_flags_opt(Some(0), Some(14.0), Some(10.0), None, TOL);
        assert_eq!(halted, vec!["停牌"]);
        // Some 分支与 bar_flags 逐位一致
        assert_eq!(
            bar_flags_opt(Some(100), Some(11.0), Some(10.0), Some(0.05), TOL),
            bar_flags(Some(100), Some(11.0), Some(10.0), 0.05, TOL)
        );
    }

    #[test]
    fn is_st_name_prefix_only() {
        for yes in ["ST甲", "*ST甲", "ST", "SST甲", "S*ST甲", "st甲"] {
            assert!(is_st_name(yes), "{yes:?} 应判 ST");
        }
        for no in ["", "  ", "天山股份", "STAR科技", "XD天山", "N天山", "C天山"] {
            assert!(!is_st_name(no), "{no:?} 不应判 ST");
        }
    }
}
