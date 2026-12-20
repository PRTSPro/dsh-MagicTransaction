//! A 股交易约束判定 —— 口径（零成交=停牌、收盘涨跌幅触限=封板、限幅按板块/代码段推断）。
//!
//! **限幅的三类标的**（DEF-20261110-75）：
//! · 主板/中小板 `0.10` · 创业板/科创板 `0.20` · 北交所 `0.30` —— `limit_pct` 按板块/代码段推断；
//! · **ST / \*ST ⇒ `0.05`**（仅主板/中小板，**2026-07-06 之前**；该日起主板风险警示股为 `0.10`；
//!   注册制后创业板/科创板 ST 仍 20%、北交所 30%）
//!   —— 旧名口径由 [`limit_pct_of`] 按**名称**判定（需要调用方给 `name`，无日期入参）；
//!   PIT 口径走 [`limit_pct_pit`]（带 `on_date`）；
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

/// ST / \*ST 的涨跌幅限幅（**仅主板/中小板**，且只在 **2026-07-06 之前**；
/// 该日起主板风险警示股限幅同为 10%；创业板/科创板注册制后 ST 仍 20%、北交所 30%）。
pub const ST_LIMIT: f64 = 0.05;

/// 主板风险警示股（ST/*ST）限幅切换日：**2026-07-06 起由 5% 上调为 10%**
/// （沪深北交易所 2026 年修订《交易规则》；官方原文 + 本机实测双证，见 `DEF-20261201-07`）。
pub const ST_LIMIT_SWITCH_YMD: i64 = 20260706;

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
///
/// ⚠️ 本函数**没有日期入参**，是 2026-07-06 之前的旧制（主板 ST 5%）；带日期的 PIT 口径
/// （2026-07-06 起主板风险警示股 10%）必须用 [`limit_pct_pit`]。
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

/// 板块名 → 涨跌幅限幅（**只认板块名**；不认识 ⇒ `None`，由调用方 fail-closed，绝不猜代码段）。
pub fn board_limit_pct(board: &str) -> Option<f64> {
    match board.trim() {
        "主板" | "中小板" => Some(0.10),
        "创业板" | "科创板" => Some(0.20),
        "北交所" => Some(0.30),
        _ => None,
    }
}

/// PIT 限幅输入（DEF-20261201-07）：判**某一只票在某一天**的限幅，必须先凑齐三要素。
///
/// | 要素 | 来源（PIT，逐日/静态） | 缺了会怎样 |
/// |:--|:--|:--|
/// | `board` | `biz.stock_universe.market`（主板/中小板/创业板/科创板/北交所） | 判不了，**不许**按代码段推断 |
/// | `is_st_on_date` | **逐日** ST 名单（新数据通道，见 `DEF-20261201-07` §5） | 判不了（拿当前名回推历史 = 前视） |
/// | `list_date` | `biz.stock_universe.list_date`（`YYYYMMDD`） | 判不了（新股无限制窗口算不出） |
///
/// `on_date` = 判定日（`YYYYMMDD`）。任一要素缺失 ⇒ [`limit_pct_pit`] 返回 `Err`。
#[derive(Debug, Clone, Copy)]
pub struct LimitInput<'a> {
    pub code: &'a str,
    pub board: Option<&'a str>,
    pub is_st_on_date: Option<bool>,
    pub list_date: Option<i64>,
    pub on_date: i64,
}

/// [`limit_pct_pit`] 判不了的原因 —— **fail-closed**：宁可示警，也不猜一个能让单成交的限幅。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LimitUnknown {
    /// 缺板块（或板块名不认识）—— 不许按代码段推断
    NoBoard,
    /// 缺该日 ST 状态（PIT 名单未到位；当前名判历史 = 前视）
    NoStStatus,
    /// 缺上市日
    NoListDate,
    /// 日期不可解析（`YYYYMMDD` 非法，或判定日早于上市日）
    BadDate,
    /// 上市日龄落在"首 5 个交易日"的**自然日歧义带**（`[5, 20)`）—— 没有交易日历就不许猜
    AmbiguousListingAge,
}

impl LimitUnknown {
    /// 人读原因（进 `unmodeled` / 日志时用）
    pub fn why(&self) -> &'static str {
        match self {
            LimitUnknown::NoBoard => "缺板块（stock_universe.market）：不许按代码段猜限幅",
            LimitUnknown::NoStStatus => "缺逐日 ST 状态（PIT 名单）：当前名判历史=前视，不许猜",
            LimitUnknown::NoListDate => {
                "缺上市日（stock_universe.list_date）：新股无限制窗口判不了"
            }
            LimitUnknown::BadDate => "日期非法（须 YYYYMMDD，且判定日不得早于上市日）",
            LimitUnknown::AmbiguousListingAge => {
                "上市日龄落在首 5 个交易日歧义带（自然日 5~19，缺交易日历）：不许猜"
            }
        }
    }
}

/// 首 5 个交易日在**自然日**上的歧义带上界：<5 天必在窗口内；≥20 天必已出窗口。
///
/// 5 个交易日最坏跨 ~16 自然日（春节/国庆长假），取 20 作保守上界；
/// `[5, 20)` 这段没有交易日历**判不了**，一律 `Err(AmbiguousListingAge)`，不猜。
pub const LISTING_AGE_AMBIGUOUS_DAYS: i64 = 20;

/// 公历 `YYYYMMDD` → 纪元日（1970-01-01 = 0）。纯整数，不依赖时区/时令。
fn days_from_civil(y: i32, m: u32, d: u32) -> i64 {
    let y = if m <= 2 { y - 1 } else { y } as i64;
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400; // [0, 399]
    let mp = (m as i64 + 9) % 12; // [0, 11]
    let doy = (153 * mp + 2) / 5 + d as i64 - 1; // [0, 365]
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy; // [0, 146096]
    era * 146097 + doe - 719468
}

/// `YYYYMMDD` 紧凑日期 → 纪元日；非法（月/日越界、年份不在 1990~2100）⇒ `None`。
fn ymd_to_days(ymd: i64) -> Option<i64> {
    if !(19900101..=21001231).contains(&ymd) {
        return None;
    }
    let (y, m, d) = (
        (ymd / 10_000) as i32,
        ((ymd / 100) % 100) as u32,
        (ymd % 100) as u32,
    );
    let leap = (y % 4 == 0 && y % 100 != 0) || y % 400 == 0;
    let dim = match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if leap => 29,
        2 => 28,
        _ => return None,
    };
    if !(1..=dim).contains(&d) {
        return None;
    }
    Some(days_from_civil(y, m, d))
}

/// 上市日 → 判定日的**自然日**龄（判定日早于上市日 ⇒ `None`）。
pub fn listing_age_days(list_date: i64, on_date: i64) -> Option<i64> {
    let age = ymd_to_days(on_date)? - ymd_to_days(list_date)?;
    (age >= 0).then_some(age)
}

/// **PIT 完整限幅**（DEF-20261201-07）：三要素齐才给答案，缺一 ⇒ `Err`（fail-closed）。
///
/// 优先级：① 上市首 5 个交易日 ⇒ `Ok(None)`（无限制）；
/// ② 主板/中小板 + 当日 ST 且 `on_date <` [`ST_LIMIT_SWITCH_YMD`] ⇒ [`ST_LIMIT`]（5%）；
/// ③ 否则板块限幅（**2026-07-06 起主板风险警示股同为 10%**；创业板/科创板 ST 20%、
/// 北交所 ST 30%，均不降档）。
///
/// ⚠️ **不猜**：缺板块/ST 状态/上市日、或日龄落在歧义带 ⇒ `Err`，调用方必须
/// ① 用 [`bar_flags_pit`] 只判停牌，② 把 [`LimitUnknown::why`] 记进 `unmodeled`，
/// **不许**退回 [`limit_pct`] 的代码段口径（那正是 `DEF-20261110-75` 的错判来源）。
pub fn limit_pct_pit(input: &LimitInput<'_>) -> Result<Option<f64>, LimitUnknown> {
    let board = input
        .board
        .filter(|b| !b.trim().is_empty())
        .ok_or(LimitUnknown::NoBoard)?;
    let board_pct = board_limit_pct(board).ok_or(LimitUnknown::NoBoard)?;
    let is_st = input.is_st_on_date.ok_or(LimitUnknown::NoStStatus)?;
    let list_date = input.list_date.ok_or(LimitUnknown::NoListDate)?;
    let age = listing_age_days(list_date, input.on_date).ok_or(LimitUnknown::BadDate)?;
    if age < NEW_LISTING_NO_LIMIT_DAYS as i64 {
        return Ok(None);
    }
    if age < LISTING_AGE_AMBIGUOUS_DAYS {
        return Err(LimitUnknown::AmbiguousListingAge);
    }
    if board_pct <= 0.10 && is_st && input.on_date < ST_LIMIT_SWITCH_YMD {
        return Ok(Some(ST_LIMIT));
    }
    Ok(Some(board_pct))
}

/// [`bar_flags_opt`] 的 PIT 版：`Err` ⇒ **只判停牌**（不拿任何默认限幅去比），
/// 并把判不了的原因交回调用方登记 —— 返回 `(flags, None)` 表示限幅判定成功。
pub fn bar_flags_pit(
    vol: Option<i64>,
    close: Option<f64>,
    prev: Option<f64>,
    input: &LimitInput<'_>,
    tol: f64,
) -> (Vec<&'static str>, Option<LimitUnknown>) {
    match limit_pct_pit(input) {
        Ok(limit) => (bar_flags_opt(vol, close, prev, limit, tol), None),
        Err(e) => (bar_flags_opt(vol, close, prev, None, tol), Some(e)),
    }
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

    // ===== PIT 三要素（DEF-20261201-07）：缺一 ⇒ 判不了，**绝不**退回代码段猜 =====

    fn pit_input<'a>(
        code: &'a str,
        board: Option<&'a str>,
        st: Option<bool>,
        list: Option<i64>,
        on: i64,
    ) -> LimitInput<'a> {
        LimitInput {
            code,
            board,
            is_st_on_date: st,
            list_date: list,
            on_date: on,
        }
    }

    /// acceptance ③ 字面要求：喂一只 **2024 年 ST** 的票 ⇒ 5%；非 ST ⇒ 主板 10% / 创业板 20%。
    #[test]
    fn limit_pct_pit_st_is_5pct_and_non_st_is_board() {
        let st = pit_input(
            "600000.SH",
            Some("主板"),
            Some(true),
            Some(19910403),
            20240628,
        );
        assert_eq!(
            limit_pct_pit(&st),
            Ok(Some(ST_LIMIT)),
            "2024 年主板 ST ⇒ 5%"
        );
        let main = pit_input(
            "600000.SH",
            Some("主板"),
            Some(false),
            Some(19910403),
            20240628,
        );
        assert_eq!(limit_pct_pit(&main), Ok(Some(0.10)), "非 ST 主板 ⇒ 10%");
        let gem = pit_input(
            "300001.SZ",
            Some("创业板"),
            Some(false),
            Some(20091030),
            20240628,
        );
        assert_eq!(limit_pct_pit(&gem), Ok(Some(0.20)), "非 ST 创业板 ⇒ 20%");
        // 注册制后创业板/科创板 ST **不降档**；北交所 30% 也不降档
        let gem_st = pit_input(
            "300001.SZ",
            Some("创业板"),
            Some(true),
            Some(20091030),
            20240628,
        );
        assert_eq!(limit_pct_pit(&gem_st), Ok(Some(0.20)));
        let bj_st = pit_input(
            "430047.BJ",
            Some("北交所"),
            Some(true),
            Some(20201102),
            20240628,
        );
        assert_eq!(limit_pct_pit(&bj_st), Ok(Some(0.30)));
    }

    /// 2026-07-06 起主板风险警示股限幅由 5% 上调为 10%（交易所 2026 年修订《交易规则》）。
    #[test]
    fn limit_pct_pit_main_board_risk_warning_switch_20260706() {
        // 生效前最后一个交易日：主板 ST 仍是 5%
        let pre = pit_input(
            "600000.SH",
            Some("主板"),
            Some(true),
            Some(19910403),
            20260703,
        );
        assert_eq!(
            limit_pct_pit(&pre),
            Ok(Some(ST_LIMIT)),
            "2026-07-03 主板 ST 仍为 5%"
        );
        // 生效日：主板 ST/*ST 与普通股同为 10%
        let on = pit_input(
            "600000.SH",
            Some("主板"),
            Some(true),
            Some(19910403),
            20260706,
        );
        assert_eq!(
            limit_pct_pit(&on),
            Ok(Some(0.10)),
            "2026-07-06 起主板 ST 调为 10%"
        );
        // 切换后 +5% 不再算涨停（旧 5% 口径会把它误判为封板）；+10% 才算涨停
        let (five, err) = bar_flags_pit(Some(100), Some(10.50), Some(10.0), &on, TOL);
        assert_eq!(err, None);
        assert!(!five.contains(&"涨停"), "切换后 +5% 不应判涨停：{five:?}");
        let (flags, err) = bar_flags_pit(Some(100), Some(11.0), Some(10.0), &on, TOL);
        assert_eq!(err, None);
        assert!(flags.contains(&"涨停"), "切换后 +10% 应判涨停：{flags:?}");
        // 非 ST 主板仍是 10%；创业板 20%、北交所 30% 不受这次切换影响
        let normal = pit_input(
            "600000.SH",
            Some("主板"),
            Some(false),
            Some(19910403),
            20260706,
        );
        assert_eq!(limit_pct_pit(&normal), Ok(Some(0.10)));
        let gem = pit_input(
            "300001.SZ",
            Some("创业板"),
            Some(true),
            Some(20091030),
            20260706,
        );
        assert_eq!(limit_pct_pit(&gem), Ok(Some(0.20)));
        let bj = pit_input(
            "830799.BJ",
            Some("北交所"),
            Some(true),
            Some(20201102),
            20260706,
        );
        assert_eq!(limit_pct_pit(&bj), Ok(Some(0.30)));
    }

    /// 缺任一要素 ⇒ `Err`（**回退成按代码段猜 10% 必红** —— 本单的核心判据）。
    #[test]
    fn limit_pct_pit_fails_closed_when_any_input_missing() {
        let full = pit_input(
            "600000.SH",
            Some("主板"),
            Some(true),
            Some(19910403),
            20240628,
        );
        assert_eq!(
            limit_pct_pit(&full),
            Ok(Some(ST_LIMIT)),
            "要素齐 ⇒ 才给答案"
        );

        let no_board = pit_input("600000.SH", None, Some(true), Some(19910403), 20240628);
        assert_eq!(limit_pct_pit(&no_board), Err(LimitUnknown::NoBoard));
        let bad_board = pit_input(
            "600000.SH",
            Some("主板X"),
            Some(true),
            Some(19910403),
            20240628,
        );
        assert_eq!(
            limit_pct_pit(&bad_board),
            Err(LimitUnknown::NoBoard),
            "板块不认识也不许猜"
        );
        let no_st = pit_input("600000.SH", Some("主板"), None, Some(19910403), 20240628);
        assert_eq!(
            limit_pct_pit(&no_st),
            Err(LimitUnknown::NoStStatus),
            "缺 ST 状态不许猜 10%"
        );
        let no_list = pit_input("600000.SH", Some("主板"), Some(true), None, 20240628);
        assert_eq!(limit_pct_pit(&no_list), Err(LimitUnknown::NoListDate));
        let bad_date = pit_input(
            "600000.SH",
            Some("主板"),
            Some(true),
            Some(19910403),
            20240231,
        );
        assert_eq!(
            limit_pct_pit(&bad_date),
            Err(LimitUnknown::BadDate),
            "2 月 31 日非法"
        );
        let before_listing = pit_input(
            "600000.SH",
            Some("主板"),
            Some(true),
            Some(20240110),
            20240109,
        );
        assert_eq!(limit_pct_pit(&before_listing), Err(LimitUnknown::BadDate));
        for e in [
            LimitUnknown::NoBoard,
            LimitUnknown::NoStStatus,
            LimitUnknown::NoListDate,
            LimitUnknown::BadDate,
            LimitUnknown::AmbiguousListingAge,
        ] {
            assert!(!e.why().is_empty(), "{e:?} 缺原因文案");
        }
    }

    /// 新股窗口：<5 自然日 ⇒ 无限制；`[5,20)` 歧义带 ⇒ 判不了（不猜）；≥20 ⇒ 板块口径。
    #[test]
    fn limit_pct_pit_new_listing_window_and_ambiguous_band() {
        let d0 = 20240110_i64;
        for age in 0..NEW_LISTING_NO_LIMIT_DAYS as i64 {
            let inp = pit_input("301600.SZ", Some("创业板"), Some(false), Some(d0), d0 + age);
            assert_eq!(
                limit_pct_pit(&inp),
                Ok(None),
                "上市第 {age} 自然日应无涨跌幅限制"
            );
        }
        let amb = pit_input("301600.SZ", Some("创业板"), Some(false), Some(d0), d0 + 7);
        assert_eq!(
            limit_pct_pit(&amb),
            Err(LimitUnknown::AmbiguousListingAge),
            "歧义带不许猜"
        );
        let past = pit_input("301600.SZ", Some("创业板"), Some(false), Some(d0), 20240219);
        assert_eq!(
            limit_pct_pit(&past),
            Ok(Some(0.20)),
            "上市 40 自然日后 ⇒ 板块口径"
        );
    }

    /// `Err` 时 `bar_flags_pit` **只判停牌**（不拿任何默认限幅判封板），原因交回调用方。
    #[test]
    fn bar_flags_pit_err_only_judges_halt() {
        let inp = pit_input("600000.SH", Some("主板"), None, Some(19910403), 20240628);
        let (flags, err) = bar_flags_pit(Some(100), Some(10.51), Some(10.0), &inp, TOL);
        assert_eq!(err, Some(LimitUnknown::NoStStatus));
        assert!(flags.is_empty(), "缺 ST 状态时 +5% 不许判涨停：{flags:?}");
        let (halted, _) = bar_flags_pit(Some(0), Some(10.51), Some(10.0), &inp, TOL);
        assert_eq!(halted, vec!["停牌"], "停牌照判，不受限幅缺失影响");
        // 要素齐 ⇒ 与 limit_pct_of 口径一致（主板 ST +5% 判涨停）
        let ok = pit_input(
            "600000.SH",
            Some("主板"),
            Some(true),
            Some(19910403),
            20240628,
        );
        let (st_flags, err) = bar_flags_pit(Some(100), Some(10.50), Some(10.0), &ok, TOL);
        assert_eq!(err, None);
        assert!(st_flags.contains(&"涨停"), "{st_flags:?}");
        assert_eq!(block_reason("buy", &st_flags), Some("收盘涨停封板，买不到"));
    }
}
