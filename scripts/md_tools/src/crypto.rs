//! 加密域 CLI（2026-10-02 新增，加密支持 阶段 1~2）。
//!
//! ```text
//! md_tools crypto status   [--json]                     各表水位/缺口/规模
//! md_tools crypto query    --symbol S [--freq F] [--start D] [--end D]
//!                          [--out FILE.parquet|.csv] [--limit N] [--json]
//! md_tools crypto overview [--symbols A,B] [--json]     辅助面板（跨表衍生指标）
//! ```
//!
//! ## 口径（全部写死在代码里，勿凭记忆改）
//!
//! - **时间一律 UTC naive**。加密 7×24 无交易日历；日频 date = UTC 日。
//!   与 A 股的 `Asia/Shanghai` 交易日**正交** —— 本项目加密独立成域，两者不混算。
//! - **资金费率是该次结算的费率**（`0.0001` = 0.01%）；结算周期有 **4h / 8h / 1h** 三档
//!   （库内实测 4h 占 62.1%，真值列 = `funding_effective.period_h`）。
//!   **年化 = rate × (24 / period_h) × 365**：8h 档等价于旧写法的 ×3×365，
//!   4h 档是 ×6×365（旧文案写死 ×3 ⇒ 4h 符号少算一半，DEF-20261022-20）。
//!   ⚠️ `--funding-rate` 收的仍是"每次结算的费率"，它只在未给 `--funding` 时生效。
//! - **持仓量 / 多空比 / 主动买卖量 交易所只保留最近 30 天**，更早的区间
//!   库里本来就没有（不是缺口）；`status` 对此单列提示，不当 stale 报。
//! - 本模块**纯只读**，且**不联网**：面板反映的是**库内最近一次落地**的数据，
//!   标题里的"数据截至"就是这个含义。要看实时值请跑 `scripts\v2\落地\加密日更.py`。
//!
//! ## 为什么时间列一律 CAST 成 VARCHAR
//!
//! `duckdb` crate 的 chrono 映射需要开 feature；本项目 md_tools 只依赖
//! `duckdb(bundled,parquet) + serde_json`，故所有 `TIMESTAMP` 出参统一
//! `CAST(… AS VARCHAR)`（`status.rs` 既有同做法），避免为一个显示需求改依赖图。

use duckdb::Connection;
use serde_json::{Value, json};

use crate::{emit, harden, lake_attach, out, take_val};

/// 展示用默认标的（与落地脚本 `DEFAULT_SYMBOLS` 保持一致的选取口味；
/// 库里有哪些由 `symbol_meta` / `kline` 决定，这里只是"没点名时看哪几只"）
const DEFAULT_SYMBOLS: &[&str] = &[
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT",
    "LINKUSDT", "LTCUSDT",
];

/// 交易所对持仓量/多空比/主动买卖量的历史保留窗口（天）—— 超出即"要不到"，非缺口
const RECENT_ONLY_DAYS: i64 = 30;

// ---------------------------------------------------------------- 显示宽度对齐

// 硬性约定三：中文按**显示宽度**对齐，不能用 `len()` 补位。
// ⚠️ 这是本项目第 3 份 `disp_width`（另两份：`apps\strategy_rs\src\pool.rs`、
// `apps\sim_train_rs\src\render.rs`）。**刻意重复**：它只是 25 行显示工具；
// 而 md_tools 的依赖图现在虽已含 `sim_core`（2026-10-28 起，`crypto funding-validity`
// 要求资金费有效性判定与引擎同源 —— 那是**口径**，不能各写一份；显示宽度不是口径，
// 重复的代价只是 25 行，抽公共 crate 的代价是动 4 个成员的依赖图）。
// 若将来出现第 4 份，就该抽公共 crate 了。

fn disp_width(s: &str) -> usize {
    s.chars()
        .map(|c| {
            let cp = c as u32;
            let wide = matches!(cp,
                0x1100..=0x115F | 0x2E80..=0x303E | 0x3041..=0x33FF | 0x3400..=0x4DBF
                | 0x4E00..=0x9FFF | 0xA000..=0xA4CF | 0xAC00..=0xD7A3 | 0xF900..=0xFAFF
                | 0xFE10..=0xFE19 | 0xFE30..=0xFE6F | 0xFF00..=0xFF60 | 0xFFE0..=0xFFE6
                | 0x1F300..=0x1F64F | 0x20000..=0x3FFFD);
            if wide { 2 } else { 1 }
        })
        .sum()
}

/// 右补空格 = 文本列**左对齐**
fn pad_r(s: &str, w: usize) -> String {
    let d = disp_width(s);
    if d >= w {
        s.to_string()
    } else {
        format!("{s}{}", " ".repeat(w - d))
    }
}

/// 左补空格 = 数值列**右对齐**（硬约束三：数值列右对齐便于比大小）
fn pad_l(s: &str, w: usize) -> String {
    let d = disp_width(s);
    if d >= w {
        s.to_string()
    } else {
        format!("{}{s}", " ".repeat(w - d))
    }
}

/// 是否给输出上色：非 tty / `NO_COLOR` / `--no-color` 一律不上色（硬性约定二：非交互可降级）
fn use_color(args: &[String]) -> bool {
    use std::io::IsTerminal;
    if args.iter().any(|a| a == "--no-color") {
        return false;
    }
    if std::env::var_os("NO_COLOR").is_some() {
        return false;
    }
    std::io::stdout().is_terminal()
}

fn paint(s: &str, color: &str, on: bool) -> String {
    if !on {
        s.to_string()
    } else {
        format!("\x1b[{color}m{s}\x1b[0m")
    }
}

/// 涨跌上色：正红负绿（A 股习惯；加密沿用同一套，避免同一终端两套色系）
fn signed(v: f64, txt: &str, on: bool) -> String {
    if v > 0.0 {
        paint(txt, "31", on) // 红涨
    } else if v < 0.0 {
        paint(txt, "32", on) // 绿跌
    } else {
        txt.to_string()
    }
}

// ---------------------------------------------------------------- 数值格式化

/// 千分位定点（本模块自用；口径同 `sim_core::fmt::group_fixed`，见文件头"刻意重复"说明）
fn group_fixed(v: f64, decimals: usize) -> String {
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
    let mut o = String::from(sign);
    o.push_str(&grouped);
    if let Some(f) = fp {
        o.push('.');
        o.push_str(f);
    }
    o
}

/// 带符号百分比：`+1.79%` / `-0.42%`
fn pct(v: f64, decimals: usize) -> String {
    format!(
        "{}{:.decimals$}%",
        if v >= 0.0 { "+" } else { "" },
        v * 100.0
    )
}

/// 大幅数压缩：12345 → `1.23万`；1234567 → `123.5万`（持仓量列用，避免撑破表格）
fn compact_cn(v: f64) -> String {
    let a = v.abs();
    if a >= 1e8 {
        format!("{:.2}亿", v / 1e8)
    } else if a >= 1e4 {
        format!("{:.2}万", v / 1e4)
    } else {
        format!("{v:.2}")
    }
}

/// `Option` → 显示串（`None` = 该指标库里没有，显式写 `--` 而不是 0 —— 0 是"真的是 0"）
fn or_dash<T: std::fmt::Display>(v: Option<T>, f: impl Fn(T) -> String) -> String {
    match v {
        Some(x) => f(x),
        None => "--".to_string(),
    }
}

// ---------------------------------------------------------------- 连接

/// 只读挂 `ducklake_crypto_v2` 并 `USE crypto`（无前缀表名）。
fn open_ro() -> Result<Connection, Box<dyn std::error::Error>> {
    let conn = Connection::open_in_memory()?;
    harden(&conn)?;
    conn.execute("SET threads = 4", [])?;
    conn.execute("SET memory_limit = '4GB'", [])?;
    conn.execute("SET temp_directory = 'E:/A-data/_tmp/duck_spill'", [])?;
    lake_attach(&conn, "crypto", "crypto", true)?;
    conn.execute("USE crypto", [])?;
    Ok(conn)
}

fn q_f64(conn: &Connection, sql: &str, p: &[&dyn duckdb::ToSql]) -> Option<f64> {
    conn.query_row(sql, p, |r| r.get::<_, Option<f64>>(0))
        .ok()
        .flatten()
}

fn q_str(conn: &Connection, sql: &str, p: &[&dyn duckdb::ToSql]) -> Option<String> {
    conn.query_row(sql, p, |r| r.get::<_, Option<String>>(0))
        .ok()
        .flatten()
}

/// 库内是否存在该表（空库 / 尚未落地时给出可读提示，而不是抛 SQL 错）
fn has_table(conn: &Connection, name: &str) -> bool {
    conn.query_row(
        "SELECT count(*) FROM information_schema.tables WHERE table_name = ?",
        [name],
        |r| r.get::<_, i64>(0),
    )
    .map(|n| n > 0)
    .unwrap_or(false)
}

// ---------------------------------------------------------------- overview：辅助面板

/// 单只标的的面板行（全部来自库内，不联网）
#[derive(Default)]
struct Row {
    symbol: String,
    last: Option<f64>,
    last_ts: Option<String>,
    chg24: Option<f64>,
    /// **最近一次结算**的资金费率（`funding.funding_rate` 原值；B4b 前被错叫作 per-8h）
    funding: Option<f64>,
    /// 该标的**实际**每日结算次数（最近 7 天均值；数据驱动，不写死 3）
    funding_per_day: Option<f64>,
    /// 该标的的**结算周期（小时）**：优先 `funding_effective.period_h` 真值，
    /// 取不到退回 `24 / funding_per_day`（B4b，2026-11-10）。`None` = 两项都算不出。
    funding_interval_h: Option<f64>,
    funding_ts: Option<String>,
    oi: Option<f64>,
    oi_chg24: Option<f64>,
    ls_ratio: Option<f64>,
    taker_share: Option<f64>, // 主动买占比 0~1
}

/// **折算成 per-8h 的等价费率**（B4b，2026-11-10）—— `rate × interval_h / 8`。
///
/// 为什么需要它：`--funding-rate` 与历史文档里"per-8h 小数"那个口径说的都是 8h 一次；
/// 而库里 4h 周期占 **62.3%**、1h 占 3.3% ⇒ 把"一次结算的费率"直接当 per-8h 用会
/// **差 2 倍 / 8 倍**。旧面板把它叫 `funding_rate_8h` 就是这个错的来源（PLAN §3.2 S4）。
///
/// 边界：`interval_h` 缺失 / 非法（非有限 / ≤0）⇒ 返回 `None`（**不假装 8h**）；
/// `rate` 必须有限，否则同样 `None`。
fn funding_rate_8h_equiv(rate: Option<f64>, interval_h: Option<f64>) -> Option<f64> {
    let (r, iv) = (rate?, interval_h?);
    if !r.is_finite() || !iv.is_finite() || iv <= 0.0 {
        return None;
    }
    Some(r * iv / 8.0)
}

fn overview_row(conn: &Connection, sym: &str, max_ts: &str) -> Row {
    let mut r = Row {
        symbol: sym.to_string(),
        ..Default::default()
    };
    // 窗口下界：库内最新 1m bar 往回 25 小时。**必须带窗口** —— 否则每只标的都要
    // 全表扫 1m（亿级行时不可接受；AGENTS.md 硬约束 8：先按时间/键预过滤走 zonemap）。
    let lo24 = format!("CAST('{max_ts}' AS TIMESTAMP) - INTERVAL 25 HOUR");

    r.last_ts = q_str(
        conn,
        "SELECT CAST(max(ts) AS VARCHAR) FROM kline WHERE symbol=? AND freq='1m'",
        &[&sym],
    );
    r.last = q_f64(
        conn,
        "SELECT close FROM kline WHERE symbol=? AND freq='1m' ORDER BY ts DESC LIMIT 1",
        &[&sym],
    );
    let base = q_f64(
        conn,
        &format!(
            "SELECT close FROM kline WHERE symbol=? AND freq='1m' \
             AND ts >= {lo24} AND ts <= {lo24} + INTERVAL 1 HOUR \
             ORDER BY ts DESC LIMIT 1"
        ),
        &[&sym],
    );
    if let (Some(a), Some(b)) = (r.last, base)
        && b != 0.0
    {
        r.chg24 = Some(a / b - 1.0);
    }

    r.funding = q_f64(
        conn,
        "SELECT funding_rate FROM funding WHERE symbol=? ORDER BY funding_time DESC LIMIT 1",
        &[&sym],
    );
    r.funding_ts = q_str(
        conn,
        "SELECT CAST(max(funding_time) AS VARCHAR) FROM funding WHERE symbol=?",
        &[&sym],
    );
    // 🔴 每日结算次数**从数据算**（2026-10-02 全项目审查 CD-03 修）：
    // 原先年化写死 `× 3 × 365`（假设 8h 周期），而 Binance 会在高波动期把某些合约
    // 调成 4h（实测 20 只里 3 只 ENA/MOVR/TAOUSDT 是 [0,4,8,12,16,20]）
    // ⇒ **少算一半**（TAOUSDT 显示 +5.48%、实应 +10.95%）。
    // 且同域的质检 C4 本就「按每标的间隔众数判」—— 面板与质检自相矛盾。
    r.funding_per_day = q_f64(
        conn,
        "SELECT count(*) / 7.0 FROM funding WHERE symbol=? AND funding_time >= \
         (SELECT max(funding_time) FROM funding WHERE symbol=?) - INTERVAL 7 DAY",
        &[&sym, &sym],
    );
    // 🔴 **结算周期真值**（B4b，2026-11-10；PLAN §3.2 S4）：`funding_effective.period_h`
    // 是源侧给的逐次周期（4h/8h/1h/2h 实测四档，2026-11-10 扫描 2,245,991 行）。
    // 取**该符号最近一次结算**的周期（与 `funding_rate_last` 同一行，口径自洽）。
    // 取不到（补历史的老行可能为 NULL）⇒ 退回 `24 / 每日结算次数`（实测口径），再不行才 None。
    r.funding_interval_h = q_f64(
        conn,
        "SELECT period_h::DOUBLE FROM funding_effective WHERE symbol=? AND period_h IS NOT NULL \
         ORDER BY funding_time DESC LIMIT 1",
        &[&sym],
    )
    .or_else(|| r.funding_per_day.filter(|n| *n > 0.0).map(|n| 24.0 / n));

    r.oi = q_f64(
        conn,
        "SELECT sum_open_interest FROM open_interest WHERE symbol=? ORDER BY ts DESC LIMIT 1",
        &[&sym],
    );
    let oi_base = q_f64(
        conn,
        "SELECT sum_open_interest FROM open_interest WHERE symbol=? \
         AND ts <= (SELECT max(ts) FROM open_interest WHERE symbol=?) - INTERVAL 24 HOUR \
         ORDER BY ts DESC LIMIT 1",
        &[&sym, &sym],
    );
    if let (Some(a), Some(b)) = (r.oi, oi_base)
        && b != 0.0
    {
        r.oi_chg24 = Some(a / b - 1.0);
    }

    r.ls_ratio = q_f64(
        conn,
        "SELECT long_short_ratio FROM long_short WHERE symbol=? AND kind='global_account' \
         ORDER BY ts DESC LIMIT 1",
        &[&sym],
    );
    r.taker_share = q_f64(
        conn,
        "SELECT buy_vol / nullif(buy_vol + sell_vol, 0) FROM taker_ratio \
         WHERE symbol=? ORDER BY ts DESC LIMIT 1",
        &[&sym],
    );
    r
}

/// 数值单元格：**先按显示宽度补位、再上色**。
///
/// ⚠️ 顺序不能反：ANSI 转义序列（`\x1b[31m`/`\x1b[0m`）**不占显示列**，但
/// `disp_width` 会把它们当普通字符逐个计数（它们不在宽字符区间里）。
/// 先上色再 `pad_l` → 每格多算 ~9 列 → 整张表串列。这个 bug 在 2026-10-02 的
/// 单测里被 `pad_*` 的宽度断言顺手挡住（本节测试因此是"防错位"而非"防数值"）。
fn cell_num(v: Option<f64>, w: usize, fmt: impl Fn(f64) -> String, color: bool) -> String {
    let s = pad_l(&or_dash(v, &fmt), w);
    match v {
        Some(x) => signed(x, &s, color),
        None => s,
    }
}

/// 文本单元格：左对齐、无着色语义（标的、持仓量这类）
fn cell_txt(s: &str, w: usize) -> String {
    pad_l(s, w)
}

fn cmd_overview(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let as_json = args.iter().any(|a| a == "--json");
    let color = use_color(args);
    let mut symbols: Vec<String> = Vec::new();
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--symbols" => {
                let v = take_val(args, i + 1, "--symbols")?;
                symbols = v
                    .split(',')
                    .map(|s| s.trim().to_uppercase())
                    .filter(|s| !s.is_empty())
                    .collect();
                i += 2;
            }
            "--json" | "--no-color" => i += 1,
            other => return Err(format!("bad_args: crypto overview 未知参数 {other}").into()),
        }
    }

    let conn = open_ro()?;
    if !has_table(&conn, "kline") {
        return Err("rejected: ducklake_crypto_v2.kline 不存在 —— 先跑 \
                    scripts\\v2\\落地\\加密日更.py 落地数据"
            .into());
    }
    let max_ts: Option<String> = q_str(
        &conn,
        "SELECT CAST(max(ts) AS VARCHAR) FROM kline WHERE freq='1m'",
        &[],
    );
    let Some(max_ts) = max_ts else {
        return Err("rejected: kline 表为空 —— 先跑 scripts\\v2\\落地\\加密日更.py".into());
    };

    if symbols.is_empty() {
        // 库里实际有的标的 ∩ 默认口味；库里没有的默认标的**不硬凑**（避免整屏 `--`）
        let have: Vec<String> = {
            let mut st =
                conn.prepare("SELECT DISTINCT symbol FROM kline WHERE freq='1m' ORDER BY symbol")?;
            let it = st.query_map([], |r| r.get::<_, String>(0))?;
            it.filter_map(Result::ok).collect()
        };
        for d in DEFAULT_SYMBOLS {
            if have.iter().any(|h| h == d) {
                symbols.push((*d).to_string());
            }
        }
        if symbols.is_empty() {
            symbols = have.into_iter().take(20).collect();
        }
    }

    let rows: Vec<Row> = symbols
        .iter()
        .map(|s| overview_row(&conn, s, &max_ts))
        .collect();

    if as_json {
        let arr: Vec<Value> = rows
            .iter()
            .map(|r| {
                json!({
                    "symbol": r.symbol,
                    "last": r.last,
                    "last_ts": r.last_ts,
                    "chg24": r.chg24,
                    // 🔴 **B4b（加密域重构 W1，2026-11-10）标签纠错**（PLAN §3.2 S4）：
                    //    这个数是**最近一次结算**的费率，不是"每 8h"的费率 —— 旧键
                    //    `funding_rate_8h` 把 4h/1h 符号的口径说错了，用户会把它当 per-8h
                    //    抄进 `--funding-rate`（那正是 D3 的复发路径）。
                    //    ⇒ 新增 `funding_rate_last`（正确名）+ `funding_interval_h` 真值
                    //      + `funding_rate_8h_equiv`（折算到 per-8h，用于和旧口径/文档对齐）；
                    //    **旧键保留**（只加不改：下游还按它读），但语义以新键为准。
                    "funding_rate_last": r.funding,
                    "funding_rate_8h": r.funding,
                    "funding_interval_h": r.funding_interval_h,
                    "funding_rate_8h_equiv": funding_rate_8h_equiv(r.funding, r.funding_interval_h),
                    "funding_rate_units": {
                        "funding_rate_last": "该次结算的费率（小数）；周期见 funding_interval_h",
                        "funding_rate_8h_equiv": "rate × interval_h / 8（折算成 per-8h，供与旧文档/--funding-rate 对齐）",
                        "funding_rate_8h": "**历史键，等于 funding_rate_last**（名字是错的，只为不破下游而保留）",
                        "per_day": "实际每日结算次数（近 7 天）；年化 = 费率 × per_day × 365",
                    },
                    // 年化 = 费率 × **实际**每日结算次数 × 365（不是写死 ×3×365）
                    "funding_per_day": r.funding_per_day,
                    "funding_annualized": match (r.funding, r.funding_per_day) {
                        (Some(f), Some(n)) if n > 0.0 => Some(f * n * 365.0),
                        // 结算次数算不出（funding 表为空/不足 7 天）→ 退回 8h 假设
                        (Some(f), _) => Some(f * 3.0 * 365.0),
                        _ => None,
                    },
                    "funding_ts": r.funding_ts,
                    "open_interest": r.oi,
                    "open_interest_chg24": r.oi_chg24,
                    "long_short_ratio": r.ls_ratio,
                    "taker_buy_share": r.taker_share,
                })
            })
            .collect();
        let data = json!({
            "as_of": max_ts,
            "price_freq": "1m",
            // 数据来源标签（人读/审计用；与 `main.rs::LAKES` 的 crypto 目录名同步 ——
            // 2026-10-28 P4 换库到 v2。⚠️ 这里只是标签，别在此引路径逻辑；口径正本 = lakedb / LAKES）
            "source": "ducklake_crypto_v2",
            "count": rows.len(),
            "symbols": arr,
        });
        println!("{}", emit::ok("crypto overview", &data));
        return Ok(());
    }

    // ---- 人读表格（硬性约定三：显示宽度对齐 + 数值右对齐 + 千分位 + 状态着色）----
    let head = [
        ("标的", 10, false),
        ("最新价", 14, true),
        ("24h", 10, true),
        // B4b：原表头「资金费(8h)」是**错标签**（那是"最近一次结算"的费率，周期可能是 4h/1h）
        ("资金费/次", 13, true),
        ("折算8h", 11, true),
        ("年化", 10, true),
        ("持仓量", 12, true),
        ("24h", 10, true),
        ("多空比", 9, true),
        ("主动买占比", 12, true),
    ];
    out(&format!(
        "加密市场总览　数据截至 {max_ts} UTC（源 ducklake_crypto_v2，纯只读/不联网）"
    ));
    let mut line = String::new();
    for (h, w, right) in head {
        line.push_str(&if right { pad_l(h, w) } else { pad_r(h, w) });
    }
    out(line.trim_end());
    let mut sep = String::new();
    for (_, w, _) in head {
        sep.push_str(&"-".repeat(w));
    }
    out(&sep);

    for r in &rows {
        let mut l = String::new();
        l.push_str(&pad_r(&r.symbol, 10));
        l.push_str(&cell_num(r.last, 14, |v| group_fixed(v, 2), color));
        l.push_str(&cell_num(r.chg24, 10, |v| pct(v, 2), color));
        // 资金费按百分数显示（每次结算的小数 ×100），保留 5 位小数避免"看着像 0"
        l.push_str(&cell_num(r.funding, 13, |v| pct(v, 5), color));
        // B4b：折算到 per-8h（rate × interval / 8）—— 与旧文档/`--funding-rate` 同口径
        l.push_str(&cell_num(
            funding_rate_8h_equiv(r.funding, r.funding_interval_h),
            11,
            |v| pct(v, 5),
            color,
        ));
        // 与 JSON 同口径：费率 × 实际每日结算次数 × 365
        let per_day = r.funding_per_day.filter(|n| *n > 0.0).unwrap_or(3.0);
        l.push_str(&cell_num(
            r.funding,
            10,
            |v| pct(v * per_day * 365.0, 2),
            color,
        ));
        l.push_str(&cell_txt(&or_dash(r.oi, compact_cn), 12));
        l.push_str(&cell_num(r.oi_chg24, 10, |v| pct(v, 2), color));
        l.push_str(&cell_num(r.ls_ratio, 9, |v| format!("{v:.3}"), color));
        l.push_str(&cell_num(r.taker_share, 12, |v| pct(v, 1), color));
        out(l.trim_end());
    }
    out("");
    out(
        "列说明：资金费/次 = **最近一次结算**的费率（不是 per-8h；周期见 --json 的 funding_interval_h，",
    );
    out(
        "        库里实测 4h 占 62.3% / 8h 34.4% / 1h 3.3%）；折算8h = 费率 × 周期 ÷ 8（对齐 --funding-rate 的 8h 口径）；",
    );
    out(
        "        年化 = 费率 × **该标的实际每日结算次数** × 365（写死 ×3 会少算一半；次数见 --json 的 funding_per_day）；",
    );
    out("        持仓量 24h 变化＝相对 24 小时前；多空比＝**全体账户**多空比（global_account）；");
    out("        主动买占比＝taker buy_vol/(buy_vol+sell_vol)，>50% 表示主动买占优。");
    out("        `--` = 库内无该项数据（**非 0**）。实时值请跑 scripts\\v2\\落地\\加密日更.py。");
    Ok(())
}

// ---------------------------------------------------------------- status

/// 缺省更新节奏（小时）：加密在日更序列里是 **⑥b 每日一步**，故 26h = 一天 + 2h 余量。
/// 按别的节奏跑（如每小时）请用 `--cadence-hours` 显式说明 —— 别让默认值替用户假设。
const DEFAULT_CADENCE_H: f64 = 26.0;

// ---------------------------------------------- 逐标的水位（2026-10-28，P6 / 技术债 19）
//
// 🔴 **为什么必须改**（实测缺陷，2026-10-28）：`crypto status` 的"滞后(h)"原来 = 全库
//    `max(ts)` 距现在 ⇒ 首行报"滞后 12.3h ok"，而库内 **529 只标的里只有 8 只在 6h 内新鲜**
//    （其余 521 只落后 >6h，1m 70% 停在 10-23、1h 84% 停在 10-18~10-20）。
//    病根：`max(ts)` 是**最新那只标的**的时间戳 —— 一只标的领先就能把整表刷成"新鲜"，
//    这与"这一层能不能用来跑回测"完全不是一回事（水位问题的正本：
//    `工作区/加密水位_20261028/加密数据水位报告_20261028.md` §0/§1.2）。
// 新口径（**只加不改**：`latest`/`lag_hours` 保留原义，判据另立）：
//    · `median_lag_hours` / `p90_lag_hours` = **逐标的**最后 ts 相对"现在"的落后小时分位；
//      🆕 2026-11-06：`1d` 等**日及以上**档位改从 **bar 覆盖结束**（`ts+24h`）起算 ——
//      `ts` 是全档的**开盘**标记（实测，见 `status.rs::bar_span_hours`），按 ts 起算会让
//      日线读数恒多 24h ⇒ `kline:1d` **永远 stale**（rc=1，老板："crypto 从没有 ok 过"）。
//    · `symbols_fresh` / `symbols_total` = 距本次水位 ≤`COVER_TOL_H` 的标的数（与
//      `加密质检.py` C7、`md_tools status` 的加密节**同口径**：容差 6h）；
//    · 判据 = **中位落后 > 节奏(fresh cadence)** ⇒ stale（"超过一半的标的都落后了"才算落后；
//      少数领先标的再也救不了这张表）。
//    · 逐标的查询失败 ⇒ status=`unknown`（**不许回落成 max(ts) 判 ok** —— 那正是原来的病）。
//
// 🔴 **时基（2026-10-28 实测踩到，别改）**：库内 `ts` 是 **UTC naive**，而 `CAST(now() AS TIMESTAMP)`
//    取的是**会话墙钟** —— Rust 侧 duckdb 实测 = **UTC**（见 `main.rs::LOCAL_NOW_SQL` 的注释），
//    本机 Python `.venv` 的 duckdb = **本地 UTC+8**。⇒ 同一套 SQL 两侧跑，落后会**差 8 小时**
//    （oracle 首跑实测：1m 中位 114.2h vs Rust 106.1h）。所以：
//      ① 本判据**不得**改用 Python 侧口径复算（要复算必须显式给 UTC 时刻 —— 见
//         `工作区\加密业务层重建_20261028\dev-cutover_oracle_逐标的水位.py`）；
//      ② 单测 `session_now_is_utc_wall_clock` 钉死「会话墙钟 = UTC」这条不变量：duckdb 升级/换机器
//         把它改回本地时间时当场红（否则全库滞后静默偏 8 小时，谁也不会发现）。

/// 逐标的最后 ts（`GROUP BY symbol`）—— 覆盖判据的输入。实测 528 只：0.05~0.10s/档。
fn per_symbol_last_ts(conn: &Connection, sql: &str) -> Result<Vec<String>, String> {
    let mut stmt = conn.prepare(sql).map_err(|e| short_err(&e.to_string()))?;
    let it = stmt
        .query_map([], |r| r.get::<_, Option<String>>(0))
        .map_err(|e| short_err(&e.to_string()))?;
    let mut v = Vec::new();
    for x in it {
        if let Some(s) = x.map_err(|e| short_err(&e.to_string()))? {
            v.push(s);
        }
    }
    Ok(v)
}

fn short_err(s: &str) -> String {
    s.chars().take(160).collect()
}

/// **系统 UTC 墙钟**（`YYYY-MM-DD HH:MM:SS`）—— 与 duckdb 会话时区**无关**。
///
/// 为什么不用 `CAST(now() AS TIMESTAMP)`：那是**会话墙钟**，Rust 侧实测 = UTC、本机 Python
/// `.venv` 的 duckdb = 本地 UTC+8（`SET TimeZone` 又因 icu 不可用改不了）。
/// 用它算落后 ⇒ 换 duckdb / 换机器可能整体偏 8 小时且**无声**（2026-10-28 实测踩到）。
pub(crate) fn utc_now_str() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let (y, mo, d) = crate::ind::civil_from_days(secs.div_euclid(86400));
    let sod = secs.rem_euclid(86400);
    format!(
        "{y:04}-{mo:02}-{d:02} {:02}:{:02}:{:02}",
        sod / 3600,
        sod % 3600 / 60,
        sod % 60
    )
}

/// "YYYY-MM-DD HH:MM:SS[.ffffff]" → 自 1970-01-01 的分钟数（解析失败 ⇒ None）。
/// 与 `status.rs::ts_minutes` 同口径（那里是 `pub(crate)`，这里独立一份只为不把
/// 状态模块的内部实现绑进加密命令；两处都有单测钉死）。
pub(crate) fn ts_minutes(s: &str) -> Option<i64> {
    let s = s.trim();
    let b = s.as_bytes();
    if b.len() < 16 || b[4] != b'-' || b[7] != b'-' || b[10] != b' ' || b[13] != b':' {
        return None;
    }
    let num = |a: usize, z: usize| -> Option<i64> { s.get(a..z)?.parse::<i64>().ok() };
    let (y, mo, d) = (num(0, 4)?, num(5, 7)?, num(8, 10)?);
    let (h, mi) = (num(11, 13)?, num(14, 16)?);
    if !(1..=12).contains(&mo)
        || !(1..=31).contains(&d)
        || !(0..=23).contains(&h)
        || !(0..=59).contains(&mi)
    {
        return None;
    }
    // 前推公式（Howard Hinnant），与 status.rs 的 days_from_civil 同源
    let y2 = if mo <= 2 { y - 1 } else { y };
    let era = if y2 >= 0 { y2 } else { y2 - 399 } / 400;
    let yoe = y2 - era * 400;
    let mp = (mo + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    let days = era * 146_097 + doe - 719_468;
    Some(days * 1440 + h * 60 + mi)
}

/// 人读首行的**时区说明**（纯函数 —— 让"这次读数是拿哪个时区算的"成为可测的一句话）。
///
/// 为什么值得单抽：2026-10-28 实测踩过「Rust duckdb 会话墙钟 = UTC、本机 Python duckdb = 本机 +8，
/// 同一套 SQL 差 8.1h」。加固后**落后小时已按系统 UTC 算**（不依赖会话时区），但**读的人必须
/// 一眼看出**当前会话是不是 UTC —— 否则下次换机仍会有人（或另一个脚本）用 `now()` 重踩。
pub(crate) fn session_tz_note(
    as_of_utc: &str,
    sess: &str,
    off_h: Option<f64>,
    is_utc: bool,
) -> String {
    let off = match off_h {
        Some(o) => format!("{o:+.1}h"),
        None => "不可算".to_string(),
    };
    if is_utc {
        format!(
            "水位基准 = **系统 UTC** {as_of_utc}；duckdb 会话墙钟 {sess}，相对 UTC {off} = UTC 口径"
        )
    } else {
        format!(
            "水位基准 = **系统 UTC** {as_of_utc}；duckdb 会话墙钟 {sess}，相对 UTC {off} \
             ⚠️ **会话时区不是 UTC**（本命令的落后小时已按系统 UTC 算、不受影响；\
             但若别处仍用 `now()` 就会偏这么多）"
        )
    }
}

/// 分位数（**nearest-rank**：升序切片上取第 `ceil(p·n)` 个）。空 ⇒ None。
/// 选 nearest-rank 的理由：n≈528 时它与线性插值的差 < 1 个样本，但**可手算对拍**（验收要逐位）。
pub(crate) fn quantile_sorted(sorted: &[f64], p: f64) -> Option<f64> {
    if sorted.is_empty() {
        return None;
    }
    let p = p.clamp(0.0, 1.0);
    let n = sorted.len();
    let mut idx = (p * n as f64).ceil() as usize;
    idx = idx.max(1).min(n);
    Some(sorted[idx - 1])
}

/// 逐标的落后小时（相对 `now`；升序）。`now` 解析失败 ⇒ 空（调用方按 unknown 处理）。
fn lags_hours_sorted(per: &[String], now: &str, cover_h: f64) -> Vec<f64> {
    let Some(nm) = ts_minutes(now) else {
        return Vec::new();
    };
    // 覆盖时长换算成分钟取整（`1d` = 1440）—— 与 `status.rs::symbol_coverage` 同算法。
    let cover_min = (cover_h * 60.0) as i64;
    let mut v: Vec<f64> = per
        .iter()
        .filter_map(|s| ts_minutes(s))
        .map(|m| (nm - m - cover_min) as f64 / 60.0)
        .collect();
    v.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    v
}

/// 一个数据集的**逐标的水位**（纯函数，单测钉死）。
pub(crate) struct SymbolWatermark {
    /// 该 freq/表里**有数据**的标的数
    pub n: i64,
    /// 距本次水位 ≤tol 的标的数（同批次齐整度，C7 同口径）
    pub fresh: i64,
    /// 距**现在** ≤cadence_h 的标的数（真·新鲜度）
    pub fresh_now: i64,
    pub median_lag_hours: Option<f64>,
    pub p90_lag_hours: Option<f64>,
    /// 本次水位 = 逐标的最后 ts 的**最大值**（= 老口径的 `max(ts)`，保留作参考）
    pub level: Option<String>,
}

/// `cover_h` = **该数据集的覆盖时长**（小时）：`kline` 走 [`crate::status::lag_cover_correction_hours`]
/// （日及以上档位从「覆盖结束」起算），点快照类表（funding/OI/LS/taker）传 `0.0`。
///
/// 🔴 2026-11-06：`kline` 的 `ts` 是**开盘**标记（实测，见 `status.rs::bar_span_hours`），
/// 原先一律 `now - ts` ⇒ 1d 的读数恒含 +24h 偏移 ⇒ `crypto status` **永远**报
/// `kline:1d=stale`（rc=1），与 `md_tools status` 的加密节是同一个口径 bug。
pub(crate) fn symbol_watermark(
    per: &[String],
    now: &str,
    cadence_h: f64,
    cover_h: f64,
) -> SymbolWatermark {
    let tol_min = (crate::status::COVER_TOL_H * 60.0) as i64;
    let mut mins: Vec<i64> = per.iter().filter_map(|s| ts_minutes(s)).collect();
    mins.sort_unstable();
    let n = mins.len() as i64;
    let level_m = mins.last().copied();
    let fresh = match level_m {
        Some(lm) => mins.iter().filter(|m| lm - **m <= tol_min).count() as i64,
        None => 0,
    };
    let lags = lags_hours_sorted(per, now, cover_h);
    let fresh_now = lags.iter().filter(|h| **h <= cadence_h).count() as i64;
    SymbolWatermark {
        n,
        fresh,
        fresh_now,
        median_lag_hours: quantile_sorted(&lags, 0.50),
        p90_lag_hours: quantile_sorted(&lags, 0.90),
        level: level_m.map(crate::status::fmt_ts_minutes),
    }
}

// ---------------------------------------------------------------- status

fn cmd_status(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let as_json = args.iter().any(|a| a == "--json");
    let color = use_color(args);
    // 更新节奏（小时）—— 判"落后"的基准。见下方 specs 的说明。
    let mut cadence_h = DEFAULT_CADENCE_H;
    let mut i = 0usize;
    while i < args.len() {
        match args[i].as_str() {
            "--json" | "--no-color" => i += 1,
            "--cadence-hours" => {
                let v = args
                    .get(i + 1)
                    .ok_or("bad_args: --cadence-hours 缺少值")?
                    .clone();
                cadence_h = v
                    .parse::<f64>()
                    .map_err(|_| format!("bad_args: --cadence-hours 须为数字: {v}"))?;
                if !(cadence_h.is_finite() && cadence_h > 0.0) {
                    return Err(format!(
                        "bad_args: --cadence-hours 须为正的有限数，得到 {cadence_h}"
                    )
                    .into());
                }
                i += 2;
            }
            a => return Err(format!("bad_args: crypto status 未知参数 {a}").into()),
        }
    }

    let conn = open_ro()?;
    let mut sections: Vec<Value> = Vec::new();
    let mut stale = 0;
    // 全库标的数 = 「新鲜/总」的分母（与"该档有数据的标的数"分开 —— 只有 8 只有数据也是一种事实）
    let n_sym_all: i64 = if has_table(&conn, "kline") {
        q_f64(&conn, "SELECT count(DISTINCT symbol) FROM kline", &[]).unwrap_or(0.0) as i64
    } else {
        0
    };

    // 🔴 **"现在"一律取系统 UTC，不取 SQL 会话墙钟**（2026-10-28 lead 拍板的加固）：
    //    会话墙钟依赖 duckdb 的 TimeZone（Rust 侧实测 UTC、本机 Python `.venv` 是 UTC+8；
    //    而 `SET TimeZone` 因 icu 不可用改不了，见 `main.rs::LOCAL_NOW_SQL`）。
    //    只要有一处用会话墙钟算落后，换个 duckdb/换台机器就可能整体偏 8 小时而**无声**。
    //    ⇒ 现在：lag 全部按 `now_sys`（`SystemTime` = 真 UTC）算，会话墙钟**只作可见性打印**。
    let now_sys = utc_now_str();
    // 🔴 2026-10-28（P6 #13，lead 要求）：**状态板第一行就说清"我现在读的是哪个库"**。
    //    切库（P4：`ducklake_crypto` → `_v2`）最容易"看着对、读错库"，而所有判据都跟着读错对象。
    //    取法 = `duckdb_databases()` 里 `database_name='crypto'` 的 `path`（= ATTACH 给的 catalog 路径）；
    //    改读旧库/换目录时这里**必然**变 ⇒ 人读首行与 `--json` 都能看见。
    let lake_catalog: String = q_str(
        &conn,
        "SELECT path FROM duckdb_databases() WHERE database_name='crypto'",
        &[],
    )
    .unwrap_or_else(|| "?".into());
    let lake_label = {
        let p = lake_catalog.replace('\\', "/");
        let mut it = p.rsplit('/');
        it.next(); // catalog.db
        it.next().unwrap_or("?").to_string()
    };
    // 会话墙钟（仅供人读：让"这次读数是哪个时区算的"当场可见 —— 上次就是它静默差了 8 小时）
    let sess: String = q_str(
        &conn,
        "SELECT CAST(CAST(now() AS TIMESTAMP) AS VARCHAR)",
        &[],
    )
    .unwrap_or_else(|| "?".into());
    let sess = sess.split('.').next().unwrap_or(&sess).to_string();
    let sess_off_h = match (ts_minutes(&sess), ts_minutes(&now_sys)) {
        (Some(a), Some(b)) => Some((a - b) as f64 / 60.0),
        _ => None,
    };
    let session_is_utc = matches!(sess_off_h, Some(o) if o.abs() <= 0.034); // ±2 分钟
    let now_utc = now_sys.clone();

    // 各表的"多久没更新算落后"阈值（小时）—— **按更新节奏定，不能按"数据本身的粒度"定**。
    //
    // 🔴 这里踩过一次（2026-10-02）：首版按"数据粒度"给阈值（kline 连续 → 2h、
    //    OI/LS/taker 1h 粒度 → 3h、funding 8h 结算 → 9h）。但加密在日更序列里是
    //    **⑥b 每日一步**，不是连续行情 —— 于是刚跑完日更 3 小时，`status` 就报
    //    "4 个数据节非 ok"。**长期误报 = 训练人忽略告警**，比不报还糟。
    //
    // 正确判据 = **「按约定的更新节奏，该不该有新数据了」**：加密整条链由同一次日更写入，
    //    故所有表共用同一个 cadence（缺省 26h = 每日一次 + 2h 余量）。
    //    想按"每小时跑"判，用 `--cadence-hours 2` 显式说明节奏即可。
    let lim = cadence_h;
    // 🔴 **kline 逐 freq 报**（2026-10-02 交付评估 B3）：原先只有一行、取**全 freq** 的
    // `max(ts)` —— 1h 停更（实测停在建库日、700+ 天）时 1d 的当日 bar 仍在推进，
    // 这一节照报 ok，而 `bars="crypto:1h"` 正是技能推荐的回测粒度。
    // 日更缺省周期也已补上 1h（`DEFAULT_FREQS = ("1m","1h","1d")`）。
    if !has_table(&conn, "kline") {
        sections.push(
            json!({"name": "kline:1m", "cn": "K 线 1m", "status": "missing",
                             "rows": 0, "latest": null, "note": "表不存在"}),
        );
        stale += 1;
    } else {
        // 🔴 CR-01（2026-10-11 全项目深度review，high）：freq 清单**动态取库** ——
        // 修复前硬编码 [("1m","1h","1d")]，对 5m/15m 派生档全盲（实测断更 89h/169h
        // 而本节照报 ok）。kline 里有什么 freq 就逐档报什么；排序按主流速（未知档排后）。
        let mut fl: Vec<String> =
            match conn
                .prepare("SELECT DISTINCT freq FROM kline")
                .and_then(|mut s| {
                    s.query_map([], |r| r.get::<_, String>(0))?
                        .collect::<Result<Vec<_>, _>>()
                }) {
                Ok(v) => v,
                Err(_) => vec!["1m".into(), "1h".into(), "1d".into()],
            };
        let order = ["1m", "5m", "15m", "30m", "1h", "1d"];
        fl.sort_by(|a, b| {
            let ka = order.iter().position(|x| x == a).unwrap_or(order.len());
            let kb = order.iter().position(|x| x == b).unwrap_or(order.len());
            (ka, a).cmp(&(kb, b))
        });
        for f in &fl {
            let cn = match f.as_str() {
                "1m" => "K 线 1m",
                "5m" => "K 线 5m",
                "15m" => "K 线 15m",
                "30m" => "K 线 30m",
                "1h" => "K 线 1h",
                "1d" => "K 线 1d",
                other => other, // 未知档：原样展示，宁可多报不可漏报
            };
            let n = q_f64(
                &conn,
                &format!("SELECT count(*) FROM kline WHERE freq='{f}'"),
                &[],
            )
            .unwrap_or(0.0) as i64;
            let latest = q_str(
                &conn,
                &format!("SELECT CAST(max(ts) AS VARCHAR) FROM kline WHERE freq='{f}'"),
                &[],
            );
            // 全库 max(ts) 的滞后 —— **保留原义**（机器侧旧字段不变），但它**不再决定 status**：
            // 它只是"最新那只标的有多新"，会被少数领先标的拉高（本文件顶部「逐标的水位」段）。
            // ⚠️ 基准用 `?`（系统 UTC 串）而不是 `now()`：见上方 now_sys 的注释。
            let lag_h: Option<f64> = q_f64(
                &conn,
                &format!(
                    "SELECT date_diff('minute', max(ts), CAST(? AS TIMESTAMP)) / 60.0 \
                     FROM kline WHERE freq='{f}'"
                ),
                &[&now_utc],
            );
            // 逐标的水位（判据的依据）
            let per = per_symbol_last_ts(
                &conn,
                &format!(
                    "SELECT CAST(max(ts) AS VARCHAR) FROM kline WHERE freq='{f}' GROUP BY symbol"
                ),
            );
            let mut wm_note = String::new();
            let (st, wm) = match &per {
                Ok(per) if n > 0 => {
                    // 覆盖时长：`1d` 等日及以上档位从 bar 结束起算（日内档 0 ⇒ 读数不变）
                    let wm = symbol_watermark(
                        per,
                        &now_utc,
                        lim,
                        crate::status::lag_cover_correction_hours(f),
                    );
                    let st = match wm.median_lag_hours {
                        // 🔴 判据 = **中位落后 > 节奏** ⇒ stale（"超过一半标的落后了"才算落后）
                        Some(md) if md > lim => "stale",
                        Some(_) => "ok",
                        // 时间戳全解析不出来 ⇒ 判不了就**不许说 ok**（fail-closed）
                        None => "unknown",
                    };
                    if st == "unknown" {
                        wm_note = "逐标的最后 ts 全部不可解析 ⇒ 判不了水位（不按 ok 处理）".into();
                    }
                    (st, Some(wm))
                }
                Ok(_) => ("empty", None),
                Err(e) => {
                    // 逐标的查询失败 ⇒ unknown（**绝不回落成 max(ts) 判 ok** —— 那正是要修的病）
                    wm_note = format!("逐标的水位查询失败（{e}）⇒ 判不了，不按 ok 处理");
                    ("unknown", None)
                }
            };
            if st != "ok" {
                stale += 1;
            }
            let mut section = json!({
                "name": format!("kline:{f}"), "cn": cn, "status": st, "rows": n,
                "latest": latest, "lag_hours": lag_h,
                "threshold_hours": lim, "note": wm_note,
                // 判据依据（只加字段，不改旧字段语义）
                "status_basis": "median_per_symbol_lag",
                "symbols_total": n_sym_all,
                "coverage_tolerance_hours": crate::status::COVER_TOL_H,
            });
            if let Some(w) = wm {
                section["symbols_with_data"] = json!(w.n);
                section["symbols_fresh"] = json!(w.fresh);
                section["symbols_fresh_now"] = json!(w.fresh_now);
                section["fresh_frac"] = json!(if n_sym_all > 0 {
                    w.fresh as f64 / n_sym_all as f64
                } else {
                    0.0
                });
                section["median_lag_hours"] = json!(w.median_lag_hours);
                section["p90_lag_hours"] = json!(w.p90_lag_hours);
                section["watermark"] = json!(w.level);
            }
            sections.push(section);
        }
    }
    let specs: [(&str, &str, &str, f64); 4] = [
        // funding 每 8h 结算一次，但只要日更在跑，它就跟 kline 一起被刷新 —— 不必单给宽限。
        // （若哪天改成"只在结算后拉 funding"，这里的阈值要跟着改成 cadence + 8）
        ("funding", "funding_time", "资金费", lim),
        ("open_interest", "ts", "持仓量", lim),
        ("long_short", "ts", "多空比", lim),
        ("taker_ratio", "ts", "主动买卖量", lim),
    ];
    for (tab, tcol, cn, lim) in specs {
        if !has_table(&conn, tab) {
            sections.push(json!({"name": tab, "cn": cn, "status": "missing",
                                 "rows": 0, "latest": null, "note": "表不存在"}));
            stale += 1;
            continue;
        }
        let n = q_f64(&conn, &format!("SELECT count(*) FROM {tab}"), &[]).unwrap_or(0.0) as i64;
        let latest = q_str(
            &conn,
            &format!("SELECT CAST(max({tcol}) AS VARCHAR) FROM {tab}"),
            &[],
        );
        // 滞后小时数由 SQL 侧算（避免在 Rust 里解析时间戳）；同 kline —— **保留但不作判据**，
        // 且基准用 `?`（系统 UTC 串，不用会话墙钟 `now()`）
        let lag_h: Option<f64> = q_f64(
            &conn,
            &format!(
                "SELECT date_diff('minute', max({tcol}), CAST(? AS TIMESTAMP)) / 60.0 FROM {tab}"
            ),
            &[&now_utc],
        );
        // 逐标的水位（2026-10-28 同批改：统计族也有"少数领先标的刷绿整表"的同一种病）
        let per = per_symbol_last_ts(
            &conn,
            &format!("SELECT CAST(max({tcol}) AS VARCHAR) FROM {tab} GROUP BY symbol"),
        );
        let mut wm_note = String::new();
        let (st, wm) = match &per {
            Ok(per) if n > 0 => {
                // ⚠️ `cover_h = 0.0`：这 4 张是**点快照**（某一小时的持仓量/多空比/主动买卖量、
                // 8h 结算的资金费），`ts` 就是这个观测时刻、不覆盖一段区间 ⇒ 不加覆盖时长。
                let wm = symbol_watermark(per, &now_utc, lim, 0.0);
                let st = match wm.median_lag_hours {
                    Some(md) if md > lim => "stale",
                    Some(_) => "ok",
                    None => "unknown",
                };
                if st == "unknown" {
                    wm_note = "逐标的最后 ts 全部不可解析 ⇒ 判不了水位（不按 ok 处理）".into();
                }
                (st, Some(wm))
            }
            Ok(_) => ("empty", None),
            Err(e) => {
                wm_note = format!("逐标的水位查询失败（{e}）⇒ 判不了，不按 ok 处理");
                ("unknown", None)
            }
        };
        if st != "ok" {
            stale += 1;
        }
        let mut note = String::new();
        if matches!(tab, "open_interest" | "long_short" | "taker_ratio") {
            note = format!("交易所只保留最近 {RECENT_ONLY_DAYS} 天，更早区间要不到（非缺口）");
        }
        if !wm_note.is_empty() {
            note = if note.is_empty() {
                wm_note
            } else {
                format!("{note}；{wm_note}")
            };
        }
        let mut section = json!({
            "name": tab, "cn": cn, "status": st, "rows": n,
            "latest": latest, "lag_hours": lag_h,
            "threshold_hours": lim, "note": note,
            "status_basis": "median_per_symbol_lag",
            "symbols_total": n_sym_all,
            "coverage_tolerance_hours": crate::status::COVER_TOL_H,
        });
        if let Some(w) = wm {
            section["symbols_with_data"] = json!(w.n);
            section["symbols_fresh"] = json!(w.fresh);
            section["symbols_fresh_now"] = json!(w.fresh_now);
            section["median_lag_hours"] = json!(w.median_lag_hours);
            section["p90_lag_hours"] = json!(w.p90_lag_hours);
            section["watermark"] = json!(w.level);
        }
        sections.push(section);
    }

    let sym_n = if has_table(&conn, "symbol_meta") {
        q_f64(&conn, "SELECT count(*) FROM symbol_meta", &[]).unwrap_or(0.0) as i64
    } else {
        0
    };
    let freqs: Vec<String> = if has_table(&conn, "kline") {
        let mut st = conn.prepare("SELECT DISTINCT freq FROM kline ORDER BY freq")?;
        let it = st.query_map([], |r| r.get::<_, String>(0))?;
        it.filter_map(Result::ok).collect()
    } else {
        vec![]
    };
    let (log_ok, log_fail, log_partial) = if has_table(&conn, "import_log") {
        let one = |w: &str| -> i64 {
            q_f64(
                &conn,
                &format!("SELECT count(*) FROM import_log WHERE status='{w}'"),
                &[],
            )
            .unwrap_or(0.0) as i64
        };
        // `partial` = **未走完的当日**（2026-10-02 审查修：原先当日记 ok ⇒ 尾段永不重取）。
        // 它不算完成（`logged_days` 只认 ok），故与 ok/fail 并列显示，别让它隐形。
        (one("ok"), one("fail"), one("partial"))
    } else {
        (0, 0, 0)
    };

    let data = json!({
        // 「现在」= **系统 UTC**（不随 duckdb 会话时区漂移）；见 now_sys/utc_now_str 的注释
        "as_of_query_utc": now_utc,
        // 🆕 2026-10-28（lead 拍板）：**把取数时刻的时区打出来** —— 否则换机/换 duckdb 时
        //    会话墙钟变了也没人看得出（实测差过 8.1h）。`session_is_utc=false` 时落后小时
        //    仍是**对的**（lag 已改用系统 UTC 算），但这行会大声提醒"当前会话时区不是 UTC"。
        "session_wallclock": sess,
        "session_tz_offset_hours": sess_off_h,
        "session_is_utc": session_is_utc,
        // 🆕 2026-10-28（P6 #13）：**当前指向哪个库**（判据：改读旧库时这两个字段必然变）
        "lake_catalog": lake_catalog,
        "lake_dir": lake_label,
        "symbols": sym_n,
        "freqs": freqs,
        "sections": sections,
        "import_log": {"ok": log_ok, "fail": log_fail, "partial": log_partial},
        "stale": stale,
        // 判"落后"用的节奏基准（小时）—— 消费侧要能知道这次的 stale 是拿什么尺量的
        "cadence_hours": cadence_h,
    });

    if as_json {
        // 🔴 RM-01（2026-10-11）：stale>0 时修复前先吐 ok envelope 再 return Err ⇒
        // stdout 出现**两个** envelope（ok:true 紧跟 ok:false），机器消费方解析必炸。
        // 修法：--json 且 stale 时**不吐** ok envelope，直接 Err —— 由 main 统一打
        // **单个** fail envelope（契约：fail 无 data 字段，stale 明细进 error.message）。
        if stale > 0 {
            // 🔴 2026-10-28：错误摘要改成**逐标的口径**（旧版打 `滞后{h}h` = 全库 max(ts)，
            //    等于把"8/529 只新鲜"这件事又藏回一句话里）。`lag_hours` 仍在 sections 里。
            let bad: Vec<String> = sections
                .iter()
                .filter(|s| s["status"].as_str().unwrap_or("") != "ok")
                .map(|s| {
                    let med = s["median_lag_hours"].as_f64();
                    let fresh = s["symbols_fresh"].as_i64();
                    let tot = s["symbols_total"].as_i64();
                    match (med, fresh, tot) {
                        (Some(h), Some(f), Some(t)) => format!(
                            "{}={} 中位落后{h:.0}h（新鲜 {f}/{t}）",
                            s["name"].as_str().unwrap_or("?"),
                            s["status"].as_str().unwrap_or("?")
                        ),
                        _ => format!(
                            "{}={}（逐标的水位不可判）",
                            s["name"].as_str().unwrap_or("?"),
                            s["status"].as_str().unwrap_or("?")
                        ),
                    }
                })
                .collect();
            return Err(format!("rejected: {stale} 个数据节非 ok（{}）", bad.join("、")).into());
        }
        println!("{}", emit::ok("crypto status", &data));
    } else {
        // 🔴 首行必须写清**这次读数是拿哪个时区算的**（2026-10-28 lead 拍板：时区坑要可见）。
        //    `as_of_query_utc` = 系统 UTC（lag 的基准）；后面那半句 = duckdb **会话墙钟**及其偏移，
        //    换机/换 duckdb 让会话时区变了，这里当场能看出来（实测差过 8.1h）。
        out(&format!(
            "加密数据层状态（**读库 = {lake_label}**（{lake_catalog}）；{}）",
            session_tz_note(&now_utc, &sess, sess_off_h, session_is_utc)
        ));
        out(&format!(
            "标的 {sym_n} 个｜周期 {freqs:?}｜import_log ok={log_ok} fail={log_fail}\
             ｜判落后基准 {cadence_h:.0}h"
        ));
        out("");
        out(&format!(
            "{}{}{}{}{}{}",
            pad_r("表", 18),
            pad_l("行数", 12),
            pad_l("新鲜/总", 10),
            pad_l("中位落后(h)", 12),
            pad_l("p90(h)", 9),
            pad_r("  全库最新(非水位)", 20)
        ));
        for s in &sections {
            let mark = match s["status"].as_str().unwrap_or("") {
                "ok" => paint("✓", "32", color),
                "stale" => paint("⚠", "33", color),
                _ => paint("✗", "31", color),
            };
            let fresh = match (s["symbols_fresh"].as_i64(), s["symbols_total"].as_i64()) {
                (Some(f), Some(t)) => format!("{f}/{t}"),
                _ => "--".to_string(),
            };
            out(&format!(
                "{}{}{}{}{}{} {}",
                pad_r(&format!("{} {}", mark, s["cn"].as_str().unwrap_or("")), 18),
                pad_l(&group_fixed(s["rows"].as_f64().unwrap_or(0.0), 0), 12),
                pad_l(&fresh, 10),
                pad_l(
                    &or_dash(s["median_lag_hours"].as_f64(), |h| format!("{h:.1}")),
                    12
                ),
                pad_l(
                    &or_dash(s["p90_lag_hours"].as_f64(), |h| format!("{h:.1}")),
                    9
                ),
                pad_r(&format!("  {}", s["latest"].as_str().unwrap_or("--")), 20),
                s["status"].as_str().unwrap_or("")
            ));
        }
        out("");
        // 🔴 口径必须写在人读视图里（2026-10-28）：否则下一个人只会看到"全库最新"，
        //    又把"8/529 只新鲜"读成"滞后 12h 还行"（缺陷正本：加密水位报告 §0/§1.2）。
        out("水位口径 = **逐标的**（每只标的自己的最后 ts），不是全库 max(ts)：");
        out(&format!(
            "    「新鲜/总」= 距**本次水位**（逐标的最后 ts 的最大值）≤{:.0}h 的标的数 / 全库标的数；",
            crate::status::COVER_TOL_H
        ));
        out("    与 `加密质检.py` C7、`md_tools status` 的加密节同口径（同批次齐整度）。");
        out(&format!(
            "    「中位落后 / p90」= 逐标的最后 ts 相对**现在**的小时数分位（nearest-rank）；判据 = 中位落后 > 节奏（本次 {cadence_h:.0}h）⇒ stale。"
        ));
        out(
            "    ⚠️ `1d` 等**日及以上**档位从 **bar 覆盖结束**（ts+24h）起算 —— `ts` 是开盘标记（实测），按 ts 起算会恒多 24h ⇒ 日线永远 stale（2026-11-06 修）；1m/1h 等日内档仍按 ts。",
        );
        out("    「全库最新(非水位)」= 全库 max(ts)，只作参考：实测 529 只里 8 只新鲜也叫“最新”。");
        out("注：持仓量/多空比/主动买卖量 交易所只保留最近 30 天 —— 更早区间要不到，不算缺口。");
        out("    本命令纯只读、不联网；数据更新请跑 scripts\\v2\\落地\\加密日更.py。");
    }

    if !as_json && stale > 0 {
        return Err(format!("rejected: {stale} 个数据节非 ok（stale/empty/missing）").into());
    }
    Ok(())
}

// ---------------------------------------------------------------- funding-validity
//
// **为什么这条子命令存在**（2026-10-28，B3 同源判据的机器出口）：
//   `工作区\加密业务层重建_20261028\业务层生产就绪规格_20261028.md` §3 要求
//   「业务层 `funding_effective.is_valid` 与回测引擎的资金费 fail-closed 判据**同源**」，
//   判据 B3-4 = 随机抽 1,000 行、两侧 `is_valid` **逐行相等**。
//   ⇒ 必须有一个**可机器调用**的出口把引擎侧的判定摊成 CSV；否则业务层只能 SKIP
//     （"引擎侧出口没就绪"），那等于判据不成立。
//
// 判定本体 = `sim_core::crypto::funding_row_valid`（**引擎 `load_funding` 调同一个函数**），
// 本命令只负责「读 parquet → 判 → 摊平」，**不实现第二套规则**。
//
// ⚠️ 与引擎的差异在**处置**而非口径（刻意）：引擎遇非法行是**整轮 Err**（fail-closed）；
//    本命令逐行标记（好让业务层把 `is_valid=false` 的行筛掉再喂引擎）。同一个判定函数。
fn cmd_funding_validity(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let as_json = args.iter().any(|a| a == "--json");
    let (mut funding, mut outcsv, mut rows_csv) = (String::new(), String::new(), String::new());
    let mut i = 0usize;
    while i < args.len() {
        match args[i].as_str() {
            "--json" | "--no-color" => i += 1,
            "--funding" => {
                funding = take_val(args, i + 1, "--funding")?;
                i += 2;
            }
            "--out" => {
                outcsv = take_val(args, i + 1, "--out")?;
                i += 2;
            }
            "--rows" => {
                rows_csv = take_val(args, i + 1, "--rows")?;
                i += 2;
            }
            a => return Err(format!("bad_args: crypto funding-validity 未知参数 {a}").into()),
        }
    }
    if funding.is_empty() {
        return Err("bad_args: crypto funding-validity 需要 --funding <parquet|目录>".into());
    }
    let p = std::path::Path::new(&funding);
    if !p.exists() {
        return Err(format!("bad_args: --funding 路径不存在：{funding}").into());
    }
    // 抽样清单（可选）：`symbol,funding_time` 两列 CSV。**两侧必须用同一份**才能逐行对拍。
    let mut want: Option<std::collections::HashSet<(String, String)>> = None;
    if !rows_csv.is_empty() {
        let txt = std::fs::read_to_string(&rows_csv)
            .map_err(|e| format!("bad_args: --rows 读不到：{rows_csv}（{e}）"))?;
        let mut set = std::collections::HashSet::new();
        for (ln, line) in txt.lines().enumerate() {
            let t = line.trim().trim_end_matches('\r');
            if t.is_empty() {
                continue;
            }
            let mut it = t.split(',');
            let (Some(sym), Some(ts)) = (it.next(), it.next()) else {
                return Err(
                    format!("bad_args: --rows 第 {} 行不是 symbol,funding_time", ln + 1).into(),
                );
            };
            if ln == 0 && sym.eq_ignore_ascii_case("symbol") {
                continue; // 表头
            }
            set.insert((sym.trim().to_string(), ts.trim().to_string()));
        }
        want = Some(set);
    }

    let src = if p.is_dir() {
        format!("{}/**/*.parquet", funding.replace('\\', "/"))
    } else {
        funding.replace('\\', "/")
    };
    let con = Connection::open_in_memory()?;
    harden(&con)?;
    con.execute("SET threads = 4", [])?;
    con.execute("SET memory_limit = '4GB'", [])?;
    let mut stmt = con
        .prepare(&format!(
            "SELECT symbol, CAST(funding_time AS VARCHAR), funding_rate, mark_price \
             FROM read_parquet('{src}') ORDER BY symbol, funding_time"
        ))
        .map_err(|e| {
            format!(
                "bad_args: --funding 读取失败（列契约须为 \
                 symbol/funding_time/funding_rate/mark_price）：{e}"
            )
        })?;
    // 🔴 NULL 必须**原样保留**（`Option<f64>`）：`mark_price` NULL 正是引擎的拒跑原因之一，
    //    读成 `f64` 会变 Err 或 0 —— 两者都会毁掉这条判据。
    let it = stmt
        .query_map([], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, Option<f64>>(2)?,
                r.get::<_, Option<f64>>(3)?,
            ))
        })
        .map_err(|e| format!("bad_args: --funding 查询失败：{e}"))?;

    let (mut n_read, mut n_valid) = (0i64, 0i64);
    let mut by_reason: std::collections::BTreeMap<&'static str, i64> = Default::default();
    let mut lines: Vec<String> = Vec::new();
    let mut missing: Vec<(String, String)> = Vec::new();
    let mut seen: std::collections::HashSet<(String, String)> = Default::default();
    for row in it {
        let (sym, ts, rate, mark) = row.map_err(|e| format!("error: {e}"))?;
        if let Some(w) = &want {
            let key = (sym.clone(), ts.clone());
            if !w.contains(&key) {
                continue;
            }
            seen.insert(key);
        }
        n_read += 1;
        let reason = sim_core::crypto::funding_row_valid(rate, mark);
        let ok = reason.is_none();
        if ok {
            n_valid += 1;
        } else if let Some(r) = reason {
            *by_reason.entry(r).or_insert(0) += 1;
        }
        lines.push(format!(
            "{sym},{ts},{},{},{},{}",
            rate.map(|v| format!("{v:.17e}")).unwrap_or_default(),
            mark.map(|v| format!("{v:.17e}")).unwrap_or_default(),
            if ok { "true" } else { "false" },
            reason.unwrap_or("")
        ));
    }
    if let Some(w) = &want {
        for k in w {
            if !seen.contains(k) {
                missing.push(k.clone());
            }
        }
    }
    if !outcsv.is_empty() {
        let mut body =
            String::from("symbol,funding_time,funding_rate,mark_price,is_valid,reason\n");
        for l in &lines {
            body.push_str(l);
            body.push('\n');
        }
        std::fs::write(&outcsv, body)
            .map_err(|e| format!("bad_args: --out 写不了：{outcsv}（{e}）"))?;
    }
    let n_invalid = n_read - n_valid;
    let data = json!({
        "funding": funding,
        "rows_read": n_read,
        "rows_requested": want.as_ref().map(|w| w.len() as i64),
        "rows_missing": missing.len(),
        "missing_sample": missing.iter().take(5).map(|(s, t)| format!("{s}@{t}")).collect::<Vec<_>>(),
        "valid": n_valid,
        "invalid": n_invalid,
        "invalid_by_reason": by_reason,
        "out": if outcsv.is_empty() { Value::Null } else { json!(outcsv) },
        "criteria": "sim_core::crypto::funding_row_valid（与引擎 load_funding 同一个函数）",
        "reason_codes": ["rate_null", "mark_price_null", "mark_price_nonpositive"],
    });
    if as_json {
        println!("{}", emit::ok("crypto funding-validity", &data));
        return Ok(());
    }
    out("加密资金费行有效性（判定 = sim_core::crypto::funding_row_valid，与引擎同源）");
    out(&format!(
        "  读到 {n_read} 行｜合法 {n_valid}｜非法 {n_invalid}"
    ));
    if !by_reason.is_empty() {
        let s: Vec<String> = by_reason.iter().map(|(k, v)| format!("{k}={v}")).collect();
        out(&format!("  非法按原因：{}", s.join(" / ")));
    }
    if want.is_some() {
        out(&format!(
            "  抽样清单：请求 {} 行｜缺 {} 行{}",
            data["rows_requested"],
            missing.len(),
            if missing.is_empty() {
                String::new()
            } else {
                format!("（如 {}）", data["missing_sample"])
            }
        ));
    }
    if !outcsv.is_empty() {
        out(&format!("  逐行结果：{outcsv}"));
    }
    out(
        "  注：引擎遇非法行是**整轮拒跑**（fail-closed）；本命令逐行标记 —— 判定同一个函数、处置不同。",
    );
    Ok(())
}

// ---------------------------------------------------------------- query

fn cmd_query(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let as_json = args.iter().any(|a| a == "--json");
    let (mut symbol, mut freq, mut start, mut end, mut outfile, mut limit) = (
        String::new(),
        "1m".to_string(),
        String::new(),
        String::new(),
        String::new(),
        0i64,
    );
    // 数据集（2026-10-02 新增）：kline 是主数据集，funding 供**回测接真实资金费**用
    // （`strategy backtest --market crypto --funding <parquet>`）。
    let mut dataset = "kline".to_string();
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--dataset" => {
                dataset = take_val(args, i + 1, "--dataset")?.to_lowercase();
                i += 2;
            }
            "--symbol" => {
                symbol = take_val(args, i + 1, "--symbol")?.to_uppercase();
                i += 2;
            }
            "--freq" => {
                freq = take_val(args, i + 1, "--freq")?;
                i += 2;
            }
            "--start" => {
                start = take_val(args, i + 1, "--start")?;
                i += 2;
            }
            "--end" => {
                end = take_val(args, i + 1, "--end")?;
                i += 2;
            }
            "--out" => {
                outfile = take_val(args, i + 1, "--out")?;
                i += 2;
            }
            "--limit" => {
                limit = take_val(args, i + 1, "--limit")?
                    .parse()
                    .map_err(|_| "bad_args: --limit 必须是整数")?;
                i += 2;
            }
            "--json" => i += 1,
            other => return Err(format!("bad_args: crypto query 未知参数 {other}").into()),
        }
    }
    if symbol.is_empty() {
        return Err("bad_args: crypto query 需要 --symbol（如 --symbol BTCUSDT）".into());
    }
    // 每个数据集的 (表, 时间列, 导出列, 是否需要 --freq, 时间列在 WHERE 里的名字)
    let (table, tcol, cols, needs_freq) = match dataset.as_str() {
        "kline" => (
            "kline",
            "ts",
            "symbol, freq, ts, open, high, low, close, volume, quote_volume, \
             trades, taker_buy_volume, taker_buy_quote_volume",
            true,
        ),
        "funding" => (
            "funding",
            "funding_time",
            "symbol, funding_time, funding_rate, mark_price",
            false,
        ),
        other => {
            return Err(format!(
                "bad_args: --dataset 须为 kline|funding，得到 {other:?}\
                 （其余数据集请用 md_tools crypto status 看水位、后续按需扩）"
            )
            .into());
        }
    };
    // `query-ind` 的既有契约：--json 时 stdout 只允许有 envelope 一行 → 数据必须落文件
    if as_json && outfile.is_empty() {
        return Err("bad_args: --json 须配 --out（stdout 留给 envelope，数据流会冲突）".into());
    }
    let lower = outfile.to_ascii_lowercase();
    if !outfile.is_empty() && !(lower.ends_with(".parquet") || lower.ends_with(".csv")) {
        return Err("bad_args: --out 只支持 .parquet 或 .csv".into());
    }

    let conn = open_ro()?;
    if !has_table(&conn, table) {
        return Err(
            format!("rejected: ducklake_crypto_v2.{table} 不存在 —— 先跑 加密日更.py").into(),
        );
    }
    let mut where_ = String::from("symbol = ?");
    let mut params: Vec<Box<dyn duckdb::ToSql>> = vec![Box::new(symbol.clone())];
    if needs_freq {
        where_.push_str(" AND freq = ?");
        params.push(Box::new(freq.clone()));
    }
    if !start.is_empty() {
        where_.push_str(&format!(" AND {tcol} >= CAST(? AS TIMESTAMP)"));
        params.push(Box::new(start.clone()));
    }
    if !end.is_empty() {
        // `--end` 语义 = **含当日**：用户写 2026-10-01 期望拿到那一天，不是排他到 00:00
        where_.push_str(&format!(
            " AND {tcol} < CAST(? AS TIMESTAMP) + INTERVAL 1 DAY"
        ));
        params.push(Box::new(end.clone()));
    }
    let lim_sql = if limit > 0 {
        format!(" LIMIT {limit}")
    } else {
        String::new()
    };
    let prefs: Vec<&dyn duckdb::ToSql> = params.iter().map(|b| b.as_ref()).collect();

    let n = q_f64(
        &conn,
        &format!("SELECT count(*) FROM {table} WHERE {where_}"),
        &prefs,
    )
    .unwrap_or(0.0) as i64;
    let lo = q_str(
        &conn,
        &format!("SELECT CAST(min({tcol}) AS VARCHAR) FROM {table} WHERE {where_}"),
        &prefs,
    );
    let hi = q_str(
        &conn,
        &format!("SELECT CAST(max({tcol}) AS VARCHAR) FROM {table} WHERE {where_}"),
        &prefs,
    );

    let mut written: Option<String> = None;
    if !outfile.is_empty() {
        // kline 列名与 A 股 bars 契约保持一致（ts_code→symbol 的口径差异在文档里写明）；
        // funding 列名即回测 `--funding` 消费的列契约，**不可改名**
        let sql = format!(
            "COPY (SELECT {cols} FROM {table} WHERE {where_} ORDER BY {tcol}{lim_sql}) \
             TO '{out}' ({opts})",
            out = outfile.replace('\\', "/").replace('\'', "''"),
            opts = if lower.ends_with(".csv") {
                "FORMAT CSV, HEADER"
            } else {
                "FORMAT PARQUET, COMPRESSION ZSTD"
            }
        );
        conn.execute(&sql, prefs.as_slice())?;
        written = Some(outfile.clone());
    }

    let data = json!({
        "dataset": dataset,
        "symbol": symbol, "freq": if needs_freq { freq.as_str() } else { "" },
        "start": start, "end": end,
        "rows": n, "min_ts": lo, "max_ts": hi,
        "out": written,
    });
    if as_json {
        println!("{}", emit::ok("crypto query", &data));
    } else {
        out(&format!(
            "{symbol} {}{}：{n} 行，{} ~ {}{}",
            dataset,
            if needs_freq {
                format!(" {freq}")
            } else {
                String::new()
            },
            lo.as_deref().unwrap_or("--"),
            hi.as_deref().unwrap_or("--"),
            written.map(|w| format!("　→ {w}")).unwrap_or_default()
        ));
    }
    Ok(())
}

// ---------------------------------------------------------------- 入口

pub fn cmd_crypto(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let sub = args.first().map(|s| s.as_str()).unwrap_or("");
    let rest: Vec<String> = args.iter().skip(1).cloned().collect();
    match sub {
        "status" => cmd_status(&rest),
        "query" => cmd_query(&rest),
        "overview" => cmd_overview(&rest),
        "funding-validity" => cmd_funding_validity(&rest),
        _ => Err(format!(
            "bad_args: crypto 未知子命令 '{sub}'（status|query|overview|funding-validity）"
        )
        .into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn disp_width_counts_cjk_as_two() {
        assert_eq!(disp_width("标的"), 4);
        assert_eq!(disp_width("BTCUSDT"), 7);
        // 资(2)金(2)费(2) + "(" + "8" + "h" + ")" = 10（ASCII 括号算 1 列）
        assert_eq!(disp_width("资金费(8h)"), 10);
    }

    // ---------------- B4b（加密域重构 W1，2026-11-10）：资金费标签纠错 ----------------

    /// 折算到 per-8h：4h ⇒ 一半、8h ⇒ 原值、1h ⇒ 八分之一（三档各一例）。
    ///
    /// 红法：把 `funding_rate_8h_equiv` 写成恒等（`Some(r)`）⇒ 4h/1h 两例立刻红。
    #[test]
    fn funding_rate_8h_equiv_scales_by_interval() {
        let r = 0.0001_f64; // 一次结算 1bp
        let eq = |iv: f64| funding_rate_8h_equiv(Some(r), Some(iv)).unwrap();
        assert!(
            (eq(8.0) - r).abs() <= 1e-18,
            "8h 周期 ⇒ 折算值 = 原值（逐位）"
        );
        assert!(
            (eq(4.0) - r / 2.0).abs() <= 1e-18,
            "4h 周期 ⇒ 折算值 = 一半"
        );
        assert!(
            (eq(1.0) - r / 8.0).abs() <= 1e-18,
            "1h 周期 ⇒ 折算值 = 八分之一"
        );
        assert!(
            (eq(2.0) - r / 4.0).abs() <= 1e-18,
            "2h 周期 ⇒ 折算值 = 四分之一"
        );
        // 反例守卫：4h 的折算值**必须不等于**原值（否则就是"把费率当 per-8h"的老错误）
        assert!((eq(4.0) - r).abs() > 1e-12, "4h 折算值不许等于原值");
    }

    /// 缺周期 / 周期非法 ⇒ `None`（**不假装 8h**）。红法：把 `None` 改成 `.unwrap_or(8.0)` ⇒ 红。
    #[test]
    fn funding_rate_8h_equiv_requires_a_valid_interval() {
        assert_eq!(funding_rate_8h_equiv(Some(0.0001), None), None);
        assert_eq!(funding_rate_8h_equiv(Some(0.0001), Some(0.0)), None);
        assert_eq!(funding_rate_8h_equiv(Some(0.0001), Some(-4.0)), None);
        assert_eq!(funding_rate_8h_equiv(Some(0.0001), Some(f64::NAN)), None);
        // 费率本身缺失/非法 ⇒ 同样 None（`--` 表示"没有数据"，不是 0）
        assert_eq!(funding_rate_8h_equiv(None, Some(8.0)), None);
        assert_eq!(funding_rate_8h_equiv(Some(f64::INFINITY), Some(8.0)), None);
    }

    #[test]
    fn pad_aligns_by_display_width_not_char_count() {
        // 不变式：补位后**显示宽度**恰为目标宽度。
        // 若实现改用 `s.len()`（字节数）补位：中文每字 3 字节 → "资金费(8h)" 是 13 字节，
        // 会被误判成"已够宽"而不补，整列左移 3 列。
        for (s, w) in [
            ("资金费(8h)", 13),
            ("标的", 10),
            ("BTCUSDT", 10),
            ("年化", 10),
        ] {
            assert_eq!(
                disp_width(&pad_r(s, w)),
                w,
                "pad_r({s:?}, {w}) 显示宽度不对"
            );
        }
        assert_eq!(pad_l("1.23", 8), "    1.23");
        assert_eq!(pad_r("BTC", 3), "BTC"); // 超宽不截断（宁可串列也不要静默丢字）
    }

    #[test]
    fn colored_cell_keeps_display_width() {
        // 防错位回归：先补位再上色 → 去掉 ANSI 后显示宽度仍等于目标宽度。
        // 若顺序写反（先上色再 pad_l），`disp_width` 会把 `\x1b[31m`(5 字符) 与
        // `\x1b[0m`(4 字符) 也算进去 → 该格显示宽度变成 w+9，整张表串列。
        let c = cell_num(Some(0.0179), 10, |v| pct(v, 2), true);
        let plain: String = {
            // 手工剥掉 CSI 序列（\x1b[ … m）
            let mut o = String::new();
            let mut it = c.chars().peekable();
            while let Some(ch) = it.next() {
                if ch == '\x1b' {
                    for c2 in it.by_ref() {
                        if c2 == 'm' {
                            break;
                        }
                    }
                } else {
                    o.push(ch);
                }
            }
            o
        };
        assert_eq!(
            disp_width(&plain),
            10,
            "上色后显示宽度应仍为 10，实际 {plain:?}"
        );
        assert!(c.contains("\x1b["), "应确实上了色");
        // 无色时不得含转义序列
        assert!(!cell_num(Some(0.0179), 10, |v| pct(v, 2), false).contains('\x1b'));
    }

    #[test]
    fn group_fixed_matches_python_thousands() {
        assert_eq!(group_fixed(1234567.891, 2), "1,234,567.89");
        assert_eq!(group_fixed(-1234.5, 2), "-1,234.50");
        assert_eq!(group_fixed(999.0, 0), "999");
    }

    #[test]
    fn compact_cn_buckets() {
        assert_eq!(compact_cn(96810.0), "9.68万");
        assert_eq!(compact_cn(1234.0), "1234.00");
        assert_eq!(compact_cn(2.5e8), "2.50亿");
    }

    #[test]
    fn funding_annualization_is_times_3_times_365() {
        // 加密一天 3 次结算、一年 365 天 —— 不是 ×244（那是 A 股交易日口径）
        let rate = 0.0001_f64;
        assert!((rate * 3.0 * 365.0 - 0.1095).abs() < 1e-12);
    }

    #[test]
    fn pct_keeps_sign() {
        assert_eq!(pct(0.0179, 2), "+1.79%");
        assert_eq!(pct(-0.0042, 2), "-0.42%");
    }

    #[test]
    fn or_dash_distinguishes_missing_from_zero() {
        // 0 是"真的是 0"，None 才是"没有" —— 面板里必须看得出区别
        assert_eq!(or_dash(Some(0.0), |v| format!("{v:.2}")), "0.00");
        assert_eq!(or_dash(None::<f64>, |v| format!("{v:.2}")), "--");
    }

    // ── 逐标的水位（2026-10-28，P6 / 技术债 19）────────────────────────────────
    // 这一组是**缺陷的负例**：改回"全库 max(ts) ≈ 12.3h 就报 ok"的旧口径，③ 必红。

    #[test]
    fn session_tz_note_both_branches_are_visible() {
        // lead 2026-10-28 拍板的可见性判据：人读首行**必须**说明"这次读数是拿哪个时区算的"。
        // 两个分支都要能红：不是 UTC 时必须出现 ⚠️ 与偏移量（否则换机后又会有人按 UTC 读）。
        let a = session_tz_note(
            "2026-10-28 10:00:00",
            "2026-10-28 10:00:00",
            Some(0.0),
            true,
        );
        assert!(a.contains("系统 UTC") && a.contains("UTC 口径"), "{a}");
        assert!(!a.contains("⚠️"), "UTC 会话不该报错：{a}");
        let b = session_tz_note(
            "2026-10-28 10:00:00",
            "2026-10-28 18:00:00",
            Some(8.0),
            false,
        );
        assert!(
            b.contains("⚠️") && b.contains("+8.0h") && b.contains("不是 UTC"),
            "会话不是 UTC 时必须大声说出来：{b}"
        );
        // 偏移算不出来（会话墙钟解析失败）也不许静默 —— 打"不可算"
        let c = session_tz_note("2026-10-28 10:00:00", "?", None, false);
        assert!(c.contains("不可算") && c.contains("⚠️"), "{c}");
    }

    #[test]
    fn ts_minutes_parses_library_timestamps() {
        // 库内 CAST(max(ts) AS VARCHAR) 的实测形态（秒 / 微秒两种）。
        // 期望值 = Python `(dt - 1970-01-01).total_seconds()//60` 手算对拍（两侧同源口径）。
        assert_eq!(ts_minutes("2026-10-27 19:44:00"), Some(29_885_504));
        assert_eq!(ts_minutes("2026-10-27 19:44:00.123456"), Some(29_885_504));
        assert_eq!(ts_minutes("2026-10-23 00:00:00"), Some(29_878_560));
        assert_eq!(ts_minutes("junk"), None);
        assert_eq!(ts_minutes("2026-13-01 00:00:00"), None);
        assert_eq!(ts_minutes(""), None);
    }

    /// 🔴 **时基不变量**（2026-10-28 实测踩到）：逐标的落后 = 库内 UTC naive `ts` 与
    /// `CAST(now() AS TIMESTAMP)`（**会话墙钟**）之差 ⇒ 会话墙钟必须是 UTC。
    /// 实测：Rust 侧 duckdb = UTC，本机 Python `.venv` duckdb = 本地 +8；两侧混用会让
    /// 全库滞后静默偏 8 小时（oracle 首跑就撞上了：1m 中位 114.2h vs 106.1h）。
    /// 这条测不出"业务对不对"，但能抓住"duckdb 升级/换机器把会话时区改了"这一类静默漂移。
    #[test]
    fn session_now_is_utc_wall_clock() {
        let conn = duckdb::Connection::open_in_memory().expect("内存库");
        let s: String = conn
            .query_row(
                "SELECT CAST(CAST(now() AS TIMESTAMP) AS VARCHAR)",
                [],
                |r| r.get(0),
            )
            .expect("取会话墙钟");
        let sess = ts_minutes(&s).expect("解析会话墙钟");
        let now_utc = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .expect("系统时钟")
            .as_secs() as i64
            / 60;
        assert!(
            (sess - now_utc).abs() <= 5,
            "会话墙钟 {s} 与系统 UTC 相差 {:.1}h ⇒ 逐标的落后会整体偏（本机实测应为 UTC）",
            (sess - now_utc) as f64 / 60.0
        );
        // 🔴 **加固后的判据（2026-10-28 lead 拍板）**：`crypto status` 的"现在"改成**系统 UTC**
        //    （`utc_now_str()`），不再依赖会话时区 ⇒ 会话时区怎么变，落后小时都不动。
        //    这里钉死三点：① 它可解析；② 与系统时钟同源（±2 分钟）；③ 与 duckdb 无关（纯 std）。
        let sys_str = utc_now_str();
        let sys_min = ts_minutes(&sys_str).expect("utc_now_str 必须可解析");
        assert!(
            (sys_min - now_utc).abs() <= 2,
            "utc_now_str()={sys_str} 与系统 UTC 相差 {:.1}h（应≈0）",
            (sys_min - now_utc) as f64 / 60.0
        );
        assert_eq!(sys_str.len(), 19, "形态必须是 YYYY-MM-DD HH:MM:SS");
    }

    #[test]
    fn quantile_nearest_rank_is_hand_checkable() {
        let v = vec![1.0, 2.0, 3.0, 4.0, 5.0];
        assert_eq!(quantile_sorted(&v, 0.50), Some(3.0)); // ceil(0.5*5)=3 → 第 3 个
        assert_eq!(quantile_sorted(&v, 0.90), Some(5.0)); // ceil(0.9*5)=5
        assert_eq!(quantile_sorted(&v, 0.0), Some(1.0)); // 夹到第 1 个
        assert_eq!(quantile_sorted(&v, 1.0), Some(5.0));
        assert_eq!(quantile_sorted(&[], 0.5), None);
        // n=4：p50 ⇒ ceil(2)=2 → 第 2 个（小样本偏保守，不会报出比实际更"新鲜"的值）
        assert_eq!(quantile_sorted(&[1.0, 2.0, 3.0, 4.0], 0.5), Some(2.0));
    }

    #[test]
    fn symbol_watermark_exposes_the_8_of_528_illusion() {
        // **缺陷复刻**（加密水位报告 §0/§1.2 的实测形态）：528 只里 8 只到"10-27 19:44"，
        // 其余 520 只停在"10-23 00:00"。旧口径只看 max(ts) ⇒ 滞后 = 12.3h（像没事）；
        // 逐标的中位落后 = 约 4.6 天 ⇒ 必须 stale。
        let now = "2026-10-28 08:06:00";
        let mut per = vec!["2026-10-27 19:44:00".to_string(); 8];
        per.extend(vec!["2026-10-23 00:00:00".to_string(); 520]);
        let wm = symbol_watermark(&per, now, 26.0, 0.0);
        assert_eq!(wm.n, 528);
        assert_eq!(wm.fresh, 8, "新鲜（距水位≤6h）应只有 8 只");
        assert_eq!(wm.fresh_now, 8, "距现在≤26h 的也只有那 8 只");
        let med = wm.median_lag_hours.expect("中位落后必须可算");
        assert!((med - 128.1).abs() < 0.2, "中位落后应≈128h，实际 {med}");
        let p90 = wm.p90_lag_hours.expect("p90 必须可算");
        assert!((p90 - 128.1).abs() < 0.2, "p90 也应≈128h，实际 {p90}");
        assert_eq!(wm.level.as_deref(), Some("2026-10-27 19:44:00"));
        // 旧口径（全库 max(ts) 距现在）只有 12.4h —— 这就是"报 ok"的来源
        let max_lag =
            (ts_minutes(now).unwrap() - ts_minutes("2026-10-27 19:44:00").unwrap()) as f64 / 60.0;
        assert!(
            max_lag < 26.0 && med > 26.0,
            "必须有 max 判 ok / 中位判 stale 的分歧"
        );
    }

    #[test]
    fn symbol_watermark_all_fresh_is_ok() {
        // 正例：整批都在一个节奏内 ⇒ 中位落后小、新鲜 = 全部（别把正常态判成 stale）
        let now = "2026-10-28 08:06:00";
        let per: Vec<String> = (0..528)
            .map(|i| format!("2026-10-28 {:02}:00:00", (i % 6) + 1))
            .collect();
        let wm = symbol_watermark(&per, now, 26.0, 0.0);
        assert_eq!(wm.fresh, 528);
        assert_eq!(wm.fresh_now, 528);
        assert!(wm.median_lag_hours.unwrap() < 8.0);
        // 空输入（该档还没数据）⇒ 三项都是 None/0，不许 panic、也不许算成"新鲜"
        let e = symbol_watermark(&[], now, 26.0, 0.0);
        assert_eq!((e.n, e.fresh, e.fresh_now), (0, 0, 0));
        assert_eq!(e.median_lag_hours, None);
        assert_eq!(e.level, None);
    }
}
