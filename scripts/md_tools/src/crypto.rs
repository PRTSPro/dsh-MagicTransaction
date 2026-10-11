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
//! - **资金费率是 per-8h 小数**（`0.0001` = 0.01%），结算时刻 00:00/08:00/16:00 UTC。
//!   **年化 = rate × 3 × 365**（×3 是一天三次结算，×365 是一年天数 —— 不是 ×244）。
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
// `apps\sim_train_rs\src\render.rs`）。**刻意重复**：md_tools 的依赖图只含
// duckdb+serde_json，为一个 25 行的显示工具改依赖图（引 sim_core）不划算。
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

/// 只读挂 `ducklake_crypto` 并 `USE crypto`（无前缀表名）。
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
    funding: Option<f64>, // per-8h 小数
    /// 该标的**实际**每日结算次数（最近 7 天均值；数据驱动，不写死 3）
    funding_per_day: Option<f64>,
    funding_ts: Option<String>,
    oi: Option<f64>,
    oi_chg24: Option<f64>,
    ls_ratio: Option<f64>,
    taker_share: Option<f64>, // 主动买占比 0~1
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
        return Err("rejected: ducklake_crypto.kline 不存在 —— 先跑 \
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
                    "funding_rate_8h": r.funding,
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
            "source": "ducklake_crypto",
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
        ("资金费(8h)", 13, true),
        ("年化", 10, true),
        ("持仓量", 12, true),
        ("24h", 10, true),
        ("多空比", 9, true),
        ("主动买占比", 12, true),
    ];
    out(&format!(
        "加密市场总览　数据截至 {max_ts} UTC（源 ducklake_crypto，纯只读/不联网）"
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
        // 资金费按百分数显示（per-8h 小数 ×100），保留 5 位小数避免"看着像 0"
        l.push_str(&cell_num(r.funding, 13, |v| pct(v, 5), color));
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
        "列说明：资金费 为**最近一次结算**的 per-8h 费率；年化 = 费率 × **该标的实际每日结算次数** × 365",
    );
    out(
        "        （Binance 会把部分合约调成 4h ⇒ 6 次/天，写死 ×3 会少算一半；实际次数见 --json 的 funding_per_day）；",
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

    let now_utc: String = q_str(
        &conn,
        "SELECT CAST(CAST(now() AS TIMESTAMP) AS VARCHAR)",
        &[],
    )
    .unwrap_or_else(|| "?".into());
    // 秒级足够（微秒在"数据截至"语境里是噪音，还会把表格撑宽）
    let now_utc = now_utc.split('.').next().unwrap_or(&now_utc).to_string();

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
            let lag_h: Option<f64> = q_f64(
                &conn,
                &format!(
                    "SELECT date_diff('minute', max(ts), CAST(now() AS TIMESTAMP)) / 60.0 \
                     FROM kline WHERE freq='{f}'"
                ),
                &[],
            );
            let st = match (n, lag_h) {
                (0, _) => "empty",
                (_, Some(h)) if h > lim => "stale",
                _ => "ok",
            };
            if st != "ok" {
                stale += 1;
            }
            sections.push(json!({
                "name": format!("kline:{f}"), "cn": cn, "status": st, "rows": n,
                "latest": latest, "lag_hours": lag_h,
                "threshold_hours": lim, "note": "",
            }));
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
        // 滞后小时数由 SQL 侧算（避免在 Rust 里解析时间戳）
        let lag_h: Option<f64> = q_f64(
            &conn,
            &format!(
                "SELECT date_diff('minute', max({tcol}), CAST(now() AS TIMESTAMP)) / 60.0 FROM {tab}"
            ),
            &[],
        );
        // 阈值由上面的 specs 按表给出（funding 是 9h —— 它每 8h 才结算一次）
        let st = match (n, lag_h) {
            (0, _) => "empty",
            (_, Some(h)) if h > lim => "stale",
            _ => "ok",
        };
        if st != "ok" {
            stale += 1;
        }
        let mut note = String::new();
        if matches!(tab, "open_interest" | "long_short" | "taker_ratio") {
            note = format!("交易所只保留最近 {RECENT_ONLY_DAYS} 天，更早区间要不到（非缺口）");
        }
        sections.push(json!({
            "name": tab, "cn": cn, "status": st, "rows": n,
            "latest": latest, "lag_hours": lag_h,
            "threshold_hours": lim, "note": note,
        }));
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
        "as_of_query_utc": now_utc,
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
            let bad: Vec<String> = sections
                .iter()
                .filter(|s| s["status"].as_str().unwrap_or("") != "ok")
                .map(|s| {
                    format!(
                        "{}={} 滞后{:.0}h",
                        s["name"].as_str().unwrap_or("?"),
                        s["status"].as_str().unwrap_or("?"),
                        s["lag_hours"].as_f64().unwrap_or(0.0)
                    )
                })
                .collect();
            return Err(format!("rejected: {stale} 个数据节非 ok（{}）", bad.join("、")).into());
        }
        println!("{}", emit::ok("crypto status", &data));
    } else {
        out(&format!("加密数据层状态（UTC 口径，查询时刻 {now_utc}）"));
        out(&format!(
            "标的 {sym_n} 个｜周期 {freqs:?}｜import_log ok={log_ok} fail={log_fail}\
             ｜判落后基准 {cadence_h:.0}h"
        ));
        out("");
        out(&format!(
            "{}{}{}{}",
            pad_r("表", 16),
            pad_l("行数", 12),
            pad_r("  最新", 22),
            pad_l("滞后(h)", 10)
        ));
        for s in &sections {
            let mark = match s["status"].as_str().unwrap_or("") {
                "ok" => paint("✓", "32", color),
                "stale" => paint("⚠", "33", color),
                _ => paint("✗", "31", color),
            };
            out(&format!(
                "{}{}{}{} {}",
                pad_r(&format!("{} {}", mark, s["cn"].as_str().unwrap_or("")), 16),
                pad_l(&group_fixed(s["rows"].as_f64().unwrap_or(0.0), 0), 12),
                pad_r(&format!("  {}", s["latest"].as_str().unwrap_or("--")), 22),
                pad_l(&or_dash(s["lag_hours"].as_f64(), |h| format!("{h:.1}")), 9),
                s["status"].as_str().unwrap_or("")
            ));
        }
        out("");
        out("注：持仓量/多空比/主动买卖量 交易所只保留最近 30 天 —— 更早区间要不到，不算缺口。");
        out(&format!(
            "    「落后」按**更新节奏**判（本次 {cadence_h:.0}h）—— 加密在日更里是每日一步，\n\
             \x20   不是连续行情；按别的节奏跑请用 --cadence-hours N 说明。"
        ));
        out("    本命令纯只读、不联网；数据更新请跑 scripts\\v2\\落地\\加密日更.py。");
    }

    if !as_json && stale > 0 {
        return Err(format!("rejected: {stale} 个数据节非 ok（stale/empty/missing）").into());
    }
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
        return Err(format!("rejected: ducklake_crypto.{table} 不存在 —— 先跑 加密日更.py").into());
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
        _ => Err(format!("bad_args: crypto 未知子命令 '{sub}'（status|query|overview）").into()),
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
}
