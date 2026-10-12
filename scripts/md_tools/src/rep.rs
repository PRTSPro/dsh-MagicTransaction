//! 研报域 CLI（2026-10-12 新增，第 8 个在役库 `ducklake_rep`；独立成域）。
//!
//!   md_tools rep status  [--json] [--cadence-hours N]     水位 / 账本 / 派生覆盖
//!   md_tools rep query   [--date D | --start D --end D] [--category C] [--org S]
//!                        [--code 600176] [--rating-dir 首次|上调|下调|维持|未知]
//!                        [--theme T] [--limit N(30)] [--json]
//!   md_tools rep summary --date D [--window N(1)] [--json]   读 rep_sum\<日期>.json 汇总
//!   md_tools rep find    --keyword K [--limit N(20)] [--json]
//!
//! ## 口径（写死，勿凭直觉改）
//!
//! - **按发布日 `pub_date` 推进**：只有交易日/盘后才有研报，周末与假期本来就没有 ——
//!   故 `rep status`（含 `md_tools status` 第 10 节）**只报不判**；把"今天没有"当 stale
//!   会逢假必红，长期误报会把真告警一起训练掉（同 `ann`/`crypto` 的教训）。
//!   判"落后"看的是**账本最近一次运行** `rep_import_log.last_run_at`（更新节奏，缺省 26h），
//!   不是发布日水位 —— 后者在周一早上永远"落后 3 天"。
//! - **`--theme` 的语义是"该主题当日"**：`rep_theme_daily` **没有 rep_id 列**
//!   （只有 pub_date/theme/n_reports/n_stocks/sample_titles_json），回指不到具体研报，
//!   故只能做 `pub_date IN (SELECT pub_date FROM rep_theme_daily WHERE theme = ?)` ——
//!   即"该主题**当日**的全部研报"（标题级主题判定见 `scripts\v2\研报规则.py::THEMES`），
//!   **不是**按标题 ILIKE 关键词筛选（那是 `find --keyword`）。人读与 `--json` 都带
//!   theme_note 明示，免得下游把它当精确筛选。
//! - 时间列一律 `CAST(… AS VARCHAR)`：duckdb crate 未开 chrono feature（同 status.rs/crypto.rs）。
//! - 本模块**纯只读**（lake_ro_open 内存库 + READ_ONLY ATTACH），不联网、不写库。
//!
//! ## 显示宽度对齐
//!
//! 硬性约定三：中文按**显示宽度**对齐，不能用 `len()` 补位。本文件是第 4 份 disp_width
//! （另三份：`apps\strategy_rs\src\pool.rs`、`apps\sim_train_rs\src\render.rs`、`src\crypto.rs`）——
//! 按 crypto.rs 的约定注释"若将来出现第 4 份，就该抽公共 crate 了"，本轮**范围只许改
//! rep.rs/main.rs/status.rs**，故先按同一实现复制，抽公共 crate 另案。

use duckdb::Connection;
use serde_json::{Value, json};

use crate::{emit, out, take_val};

/// 缺省更新节奏（小时）：研报域在日更序列里是**每日一步**（盘后跑三连），
/// 26h = 一天 + 2h 余量。⚠️ 按**更新节奏**判，不按数据粒度判（crypto 2026-10-02 的教训）。
const DEFAULT_CADENCE_H: f64 = 26.0;

/// 研报汇总.py 的产物目录（本模块只读文件，不连库）
const REP_SUM_DIR: &str = "E:/A-data/rep_sum";

/// 5 张派生表（逐日重建）：(表名, 含义)。重建顺序 = 研报日更.py → 研报汇总.py。
const DERIVED: [(&str, &str); 5] = [
    ("rep_daily_stats", "按日×类别"),
    ("rep_stock_daily", "按日×标的"),
    ("rep_org_daily", "按日×机构"),
    ("rep_eps_revision", "EPS 预测调整"),
    ("rep_theme_daily", "按日×主题"),
];

/// --rating-dir 的值域。空串（源侧未给方向）没法从命令行传，故不列入白名单 ——
/// 未知值一律 bad_args（fail fast），不静默当过滤器。
const RATING_DIRS: [&str; 5] = ["首次", "上调", "下调", "维持", "未知"];

// ---------------------------------------------------------------- 显示宽度对齐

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

/// 超宽截断（**只给标题/名称/备注这类长文本列用**）。crypto.rs 的取舍是"宁可串列也不要
/// 静默丢字"，但研报标题长到 60+ 列，不截断整张表没法看 —— 故显式截断并以 `…` 标记
/// "被裁过"，读者不会误以为标题就这么短。
fn trunc_w(s: &str, w: usize) -> String {
    if disp_width(s) <= w {
        return s.to_string();
    }
    let mut o = String::new();
    let mut acc = 0usize;
    for ch in s.chars() {
        let cw = disp_width(&ch.to_string());
        if acc + cw > w.saturating_sub(1) {
            break;
        }
        o.push(ch);
        acc += cw;
    }
    o.push('…');
    o
}

/// 文本单元格：按显示宽度补位；code 非空时上色。
/// ⚠️ **先截断/补位、再上色** —— ANSI 转义序列不占显示列，顺序反过来会让整张表串列
/// （crypto.rs 2026-10-02 的 bug，其单测因此是"防错位"而非"防数值"）。
fn cell(s: &str, w: usize, right: bool, code: Option<&str>, on: bool) -> String {
    let t = trunc_w(s, w);
    let p = if right { pad_l(&t, w) } else { pad_r(&t, w) };
    match code {
        Some(c) if on => format!("\x1b[{c}m{p}\x1b[0m"),
        _ => p,
    }
}

/// 一行表格（无着色）：(文本, 列宽, 是否右对齐) 逐列补位后**以单空格分隔**，行尾空格裁掉。
/// ⚠️ 分隔空格不能省：列宽等于内容宽度时（如发布日 "2026-10-12" 恰好 10 列）相邻列会
/// 直接粘连（首跑实测 "2026-10-12ok"、"0源声明"），人眼读不出来。
fn row_of(cols: &[(&str, usize, bool)]) -> String {
    let cells: Vec<String> = cols
        .iter()
        .map(|(s, w, right)| cell(s, *w, *right, None, false))
        .collect();
    cells.join(" ").trim_end().to_string()
}

/// 是否给输出上色：非 tty / NO_COLOR / --no-color 一律不上色（硬性约定二：非交互可降级）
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

/// Option → 显示串（None = 源侧没这个字段，显式写 `--` 而不是 0 —— 0 是"真的是 0"）。
/// 研报域的目标价/今年 EPS 覆盖率**天然低**（实测 137 篇里目标价 2 篇、EPS 20 篇），
/// 所以"没有"必须与"是 0"分得开。
fn or_dash<T: std::fmt::Display>(v: Option<T>, f: impl Fn(T) -> String) -> String {
    match v {
        Some(x) => f(x),
        None => "--".to_string(),
    }
}

// ---------------------------------------------------------------- 连接与小工具

fn is_lock_msg(s: &str) -> bool {
    s.contains("另一个程序") || s.to_ascii_lowercase().contains("lock")
}

/// 只读挂 ducklake_rep 并 USE rep（无前缀表名）
fn open_ro() -> Result<Connection, Box<dyn std::error::Error>> {
    let conn = crate::lake_ro_open("rep", "rep").map_err(|e| {
        let m = e.to_string();
        if is_lock_msg(&m) {
            // 不套前缀：main::classify 见 "lock" → db_locked(rc=1)
            m
        } else {
            format!(
                "rejected: 打不开 ducklake_rep（库未建？先跑 %PY% scripts\\v2\\落地\\研报日更.py --init）：{m}"
            )
        }
    })?;
    conn.execute("SET threads = 4", [])?;
    conn.execute("SET memory_limit = '4GB'", [])?;
    conn.execute("SET temp_directory = 'E:/A-data/_tmp/duck_spill'", [])?;
    conn.execute("USE rep", [])?;
    Ok(conn)
}

/// 空库/未建表是**合法状态**，但必须给可读的下一步，而不是把 SQL 报错甩给用户
fn require_master(conn: &Connection) -> Result<(), Box<dyn std::error::Error>> {
    let n: i64 = conn.query_row(
        "SELECT count(*) FROM information_schema.tables WHERE table_name = 'rep_master'",
        [],
        |r| r.get(0),
    )?;
    if n == 0 {
        return Err(
            "no_data: ducklake_rep.rep_master 不存在 —— 先跑 %PY% scripts\\v2\\落地\\研报日更.py --init"
                .into(),
        );
    }
    Ok(())
}

fn q_i64(conn: &Connection, sql: &str, p: &[&dyn duckdb::ToSql]) -> Option<i64> {
    conn.query_row(sql, p, |r| r.get::<_, Option<i64>>(0))
        .ok()
        .flatten()
}

fn q_str(conn: &Connection, sql: &str, p: &[&dyn duckdb::ToSql]) -> Option<String> {
    conn.query_row(sql, p, |r| r.get::<_, Option<String>>(0))
        .ok()
        .flatten()
}

fn q_f64(conn: &Connection, sql: &str, p: &[&dyn duckdb::ToSql]) -> Option<f64> {
    conn.query_row(sql, p, |r| r.get::<_, Option<f64>>(0))
        .ok()
        .flatten()
}

/// YYYY-MM-DD 形状校验（不查日历 —— 与 status.rs 口径一致：只认形状，真伪由库内数据说话；
/// 2026-02-31 这种在 SQL 侧 CAST 会报 binder 错，故必须先拦）
fn is_ymd(s: &str) -> bool {
    let b = s.as_bytes();
    b.len() == 10
        && b[4] == b'-'
        && b[7] == b'-'
        && b[..4].iter().all(u8::is_ascii_digit)
        && b[5..7].iter().all(u8::is_ascii_digit)
        && b[8..].iter().all(u8::is_ascii_digit)
}

/// 日期取值旗标校验（--date/--start/--end）
fn need_ymd(v: &str, flag: &str) -> Result<(), Box<dyn std::error::Error>> {
    if !is_ymd(v) {
        return Err(format!("bad_args: {flag} 须为 YYYY-MM-DD，得到 {v}").into());
    }
    Ok(())
}

fn need_limit(v: &str, flag: &str) -> Result<i64, Box<dyn std::error::Error>> {
    let n: i64 = v
        .parse()
        .map_err(|_| format!("bad_args: {flag} 须为正整数，得到 {v}"))?;
    if n < 1 {
        return Err(format!("bad_args: {flag} 须 ≥1，得到 {n}").into());
    }
    Ok(n)
}

// ---------------------------------------------------------------- status

fn cmd_status(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut as_json = false;
    let mut color = true;
    let mut cadence_h = DEFAULT_CADENCE_H;
    let mut i = 0usize;
    while i < args.len() {
        match args[i].as_str() {
            "--json" => {
                as_json = true;
                i += 1;
            }
            "--no-color" => {
                color = false;
                i += 1;
            }
            "--cadence-hours" => {
                let v = take_val(args, i + 1, "--cadence-hours")?;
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
            a => return Err(format!("bad_args: rep status 未知参数 {a}").into()),
        }
    }
    color = color && use_color(args);

    let conn = open_ro()?;
    require_master(&conn)?;

    // ① 总量：行数 / 发布日数 / 最早-最新发布日
    let (total, days) = conn
        .query_row(
            "SELECT count(*), count(DISTINCT pub_date) FROM rep_master",
            [],
            |r| Ok((r.get::<_, i64>(0)?, r.get::<_, i64>(1)?)),
        )
        .unwrap_or((0, 0));
    let first = q_str(
        &conn,
        "SELECT CAST(min(pub_date) AS VARCHAR) FROM rep_master",
        &[],
    );
    let last = q_str(
        &conn,
        "SELECT CAST(max(pub_date) AS VARCHAR) FROM rep_master",
        &[],
    );

    // ② md 存档状态分布（rep_md_index.status ∈ ok|empty|fail|gone）
    let mut md: Vec<(String, i64)> = Vec::new();
    if let Ok(rows) = conn
        .prepare("SELECT status, count(*) FROM rep_md_index GROUP BY status ORDER BY status")
        .and_then(|mut s| {
            s.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?)))
                .map(|it| it.filter_map(|x| x.ok()).collect::<Vec<_>>())
        })
    {
        md = rows;
    }
    let md_of = |k: &str| -> i64 {
        md.iter()
            .find(|(s, _)| s == k)
            .map(|(_, n)| *n)
            .unwrap_or(0)
    };
    let md_total: i64 = md.iter().map(|(_, n)| *n).sum();
    let md_bad = md_of("empty") + md_of("fail") + md_of("gone");

    // ③ 最近 10 个发布日的账本
    let mut ledger: Vec<Value> = Vec::new();
    {
        let mut st = conn.prepare(
            "SELECT CAST(pub_date AS VARCHAR), COALESCE(status,''), declared_hits, stored_rows, \
                    md_ok, md_fail, COALESCE(note,'') \
             FROM rep_import_log ORDER BY pub_date DESC LIMIT 10",
        )?;
        let it = st.query_map([], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, Option<i64>>(2)?,
                r.get::<_, Option<i64>>(3)?,
                r.get::<_, Option<i64>>(4)?,
                r.get::<_, Option<i64>>(5)?,
                r.get::<_, String>(6)?,
            ))
        })?;
        for x in it {
            let (d, s, dec, sto, mo, mf, note) = x?;
            ledger.push(json!({
                "pub_date": d, "status": s, "declared_hits": dec, "stored_rows": sto,
                "md_ok": mo, "md_fail": mf, "note": note,
            }));
        }
    }

    // ④ 5 张派生表的行数 + 覆盖天数
    let mut derived: Vec<Value> = Vec::new();
    for (tab, cn) in DERIVED {
        let exists = conn
            .query_row(
                "SELECT count(*) FROM information_schema.tables WHERE table_name = ?",
                [tab],
                |r| r.get::<_, i64>(0),
            )
            .unwrap_or(0)
            > 0;
        if !exists {
            // 表不存在 ≠ 0 行：显式标出来（否则"没重建"会被读成"当天没数据"）
            derived.push(json!({"table": tab, "cn": cn, "exists": false,
                                "rows": null, "days": null, "latest": null}));
            continue;
        }
        let (rows, d): (i64, i64) = conn
            .query_row(
                &format!("SELECT count(*), count(DISTINCT pub_date) FROM {tab}"),
                [],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .unwrap_or((0, 0));
        let latest = q_str(
            &conn,
            &format!("SELECT CAST(max(pub_date) AS VARCHAR) FROM {tab}"),
            &[],
        );
        derived.push(json!({"table": tab, "cn": cn, "exists": true,
                            "rows": rows, "days": d, "latest": latest}));
    }

    // ⑤ 更新节奏：账本最近一次运行距今多久（**不是**发布日水位 —— 见文件头口径）
    let last_run = q_str(
        &conn,
        "SELECT CAST(max(last_run_at) AS VARCHAR) FROM rep_import_log",
        &[],
    );
    // 🔴 时基：账本 last_run_at 是 **Python 侧写的本地墙钟**（UTC+8），而 Rust 会话的
    // `CAST(now() AS TIMESTAMP)` 实测是 **UTC** —— 直接相减会得到 **-8 小时**的"负滞后"
    // （2026-10-12 首跑实测 -8.0h），负值永远 `< cadence` ⇒ 落后永不报警（静默失真）。
    // 故一律用 crate::LOCAL_NOW_SQL（+8h 补偿），与 main.rs 的写入侧口径同源。
    let local_now = crate::LOCAL_NOW_SQL; // format! 的行内捕获只认标识符，不认路径
    let lag_h = q_f64(
        &conn,
        &format!(
            "SELECT date_diff('minute', max(last_run_at), {local_now}) / 60.0 \
             FROM rep_import_log"
        ),
        &[],
    );
    let st = if total == 0 {
        "empty"
    } else {
        match lag_h {
            Some(h) if h > cadence_h => "stale",
            Some(_) => "ok",
            None => "unknown",
        }
    };

    if as_json {
        let data = json!({
            "source": "ducklake_rep",
            "reports": total, "pub_days": days, "first_date": first, "last_date": last,
            "md": {"ok": md_of("ok"), "empty": md_of("empty"), "fail": md_of("fail"),
                   "gone": md_of("gone"), "total": md_total, "bad": md_bad},
            "ledger": ledger,
            "derived": derived,
            "cadence_hours": cadence_h, "last_run_at": last_run, "lag_hours": lag_h,
            "status": st, "stale": st == "stale",
        });
        println!("{}", emit::ok("rep status", &data));
        return Ok(());
    }

    out(&format!(
        "研报域 ducklake_rep　发布日 {} ~ {}（{} 个发布日）　共 {} 篇",
        first.as_deref().unwrap_or("--"),
        last.as_deref().unwrap_or("--"),
        days,
        total
    ));
    out(&format!(
        "md 存档 ok={}；empty={} fail={} gone={}（共 {} 条）",
        md_of("ok"),
        md_of("empty"),
        md_of("fail"),
        md_of("gone"),
        md_total
    ));
    out(&format!(
        "节奏 {:.0}h：账本最近一次运行 {}（滞后 {}）{} {}",
        cadence_h,
        last_run.as_deref().unwrap_or("--"),
        lag_h
            .map(|h| format!("{h:.1}h"))
            .unwrap_or_else(|| "--".into()),
        match st {
            "ok" => "✓",
            "stale" => "✗",
            "empty" => "∅",
            _ => "?",
        },
        match st {
            "ok" => "ok",
            "stale" => "stale（超节奏：跑 研报日更.py --补漏 补最近 14 天非 ok 的日子）",
            "empty" => "empty（库内无研报，先跑 研报日更.py）",
            _ => "unknown（账本无 last_run_at）",
        }
    ));
    out("");
    out("最近 10 个发布日账本（rep_import_log）");
    out(&row_of(&[
        ("发布日", 10, false),
        ("状态", 6, false),
        ("源声明", 8, true),
        ("实存", 6, true),
        ("md_ok", 7, true),
        ("md_fail", 8, true),
        ("备注", 44, false),
    ]));
    for r in &ledger {
        let g =
            |k: &str| -> String { or_dash(r.get(k).and_then(|x| x.as_i64()), |n| n.to_string()) };
        let st = r["status"].as_str().unwrap_or("");
        // 账本状态着色：partial=黄（活数据/限流，原样重跑自愈）、fail=红；ok/空 不上色
        let st_c = match st {
            "partial" => Some("33"),
            "fail" => Some("31"),
            _ => None,
        };
        out([
            cell(r["pub_date"].as_str().unwrap_or(""), 10, false, None, color),
            cell(st, 6, false, st_c, color),
            cell(&g("declared_hits"), 8, true, None, color),
            cell(&g("stored_rows"), 6, true, None, color),
            cell(&g("md_ok"), 7, true, None, color),
            cell(&g("md_fail"), 8, true, None, color),
            cell(r["note"].as_str().unwrap_or(""), 44, false, None, color),
        ]
        .join(" ")
        .trim_end());
    }
    out("");
    out("派生 5 表（研报汇总.py 逐日重建）");
    out(&row_of(&[
        ("表", 20, false),
        ("含义", 14, false),
        ("行数", 10, true),
        ("覆盖天数", 10, true),
        ("最近发布日", 12, false),
    ]));
    for d in &derived {
        let g =
            |k: &str| -> String { or_dash(d.get(k).and_then(|x| x.as_i64()), |n| n.to_string()) };
        out(&row_of(&[
            (d["table"].as_str().unwrap_or(""), 19, false),
            (d["cn"].as_str().unwrap_or(""), 14, false),
            (&g("rows"), 10, true),
            (&g("days"), 10, true),
            (d["latest"].as_str().unwrap_or("—"), 12, false),
        ]));
    }
    out("");
    out(
        "说明：只报不判 —— 研报按**发布日**推进，周末/假期本就没有；落后看的是账本的 last_run_at。",
    );
    out("      派生表行数为 0 或不存在 ⇒ 该日落地成功但没跑 研报汇总.py --date D。");
    Ok(())
}

// ---------------------------------------------------------------- query / find：共用行读取与渲染

/// 一行的展示字段（SQL SELECT 与 JSON 逐字段同源，避免两处漂移）
struct RepRow {
    rep_id: String,
    pub_date: String,
    category: String,
    org: String,
    ts_code: String,
    stock_name: String,
    rating: String,
    rating_dir: String,
    aim_price: Option<f64>,
    eps: Option<f64>,
    title: String,
}

/// SELECT 列清单：文本列一律 COALESCE（源字段可空，r.get::<String> 遇 NULL 会报错）
const ROW_COLS: &str = "rep_id, CAST(pub_date AS VARCHAR), COALESCE(category,''), \
     COALESCE(org_sname,''), COALESCE(ts_code,''), COALESCE(stock_name,''), \
     COALESCE(rating_name,''), COALESCE(rating_dir,''), aim_price_t, eps_this_year, \
     COALESCE(title,'')";

/// 查询过滤条件（find 只填 keyword，走同一条读取路径）
#[derive(Default)]
struct Filter {
    date: String,
    start: String,
    end: String,
    category: String,
    org: String,
    code: String,
    rating_dir: String,
    theme: String,
    keyword: String,
}

/// 过滤器 → SQL 片段 + 绑定参数（**纯函数，单测覆盖**）。
/// 返回的片段自带前导空格（空过滤 → 空串），调用侧直接拼 FROM rep_master{frag}。
fn where_sql(f: &Filter) -> (String, Vec<String>) {
    let mut w: Vec<String> = Vec::new();
    let mut p: Vec<String> = Vec::new();
    if !f.date.is_empty() {
        w.push("pub_date = CAST(? AS DATE)".into());
        p.push(f.date.clone());
    } else {
        if !f.start.is_empty() {
            w.push("pub_date >= CAST(? AS DATE)".into());
            p.push(f.start.clone());
        }
        if !f.end.is_empty() {
            w.push("pub_date <= CAST(? AS DATE)".into());
            p.push(f.end.clone());
        }
    }
    if !f.category.is_empty() {
        // 类别是**枚举**（5 值），精确匹配；模糊匹配交给 --org/--keyword
        w.push("category = ?".into());
        p.push(f.category.clone());
    }
    if !f.org.is_empty() {
        // 机构：简称/全名都认（源侧 org_sname 形如"中银证券"，org_name 可能带"股份有限公司"）
        w.push("(org_sname ILIKE ? OR org_name ILIKE ?)".into());
        p.push(format!("%{}%", f.org));
        p.push(format!("%{}%", f.org));
    }
    if !f.code.is_empty() {
        if f.code.contains('.') {
            w.push("ts_code = ?".into());
            p.push(f.code.clone());
        } else {
            // 6 位代码：库内同时有 stock_code='600176' 与 ts_code='600176.SH'，
            // 两种写法都该命中（用户传 600176 / 600176.SH 都行）
            w.push("(stock_code = ? OR ts_code = ? OR ts_code LIKE ?)".into());
            p.push(f.code.clone());
            p.push(f.code.clone());
            p.push(format!("{}.%", f.code));
        }
    }
    if !f.rating_dir.is_empty() {
        w.push("rating_dir = ?".into());
        p.push(f.rating_dir.clone());
    }
    if !f.theme.is_empty() {
        // 见文件头口径：rep_theme_daily 没有 rep_id ⇒ 只能按"该主题**当日**"匹配
        w.push("pub_date IN (SELECT pub_date FROM rep_theme_daily WHERE theme = ?)".into());
        p.push(f.theme.clone());
    }
    if !f.keyword.is_empty() {
        // 关键词按 LIKE 语义（%/_ 是通配符，与 kb find 同口径；中文无大小写问题）
        w.push(
            "(title ILIKE ? OR stock_name ILIKE ? OR org_sname ILIKE ? OR ts_code ILIKE ?)".into(),
        );
        let pat = format!("%{}%", f.keyword);
        for _ in 0..4 {
            p.push(pat.clone());
        }
    }
    if w.is_empty() {
        (String::new(), p)
    } else {
        (format!(" WHERE {}", w.join(" AND ")), p)
    }
}

fn fetch_rows(
    conn: &Connection,
    frag: &str,
    params: &[&dyn duckdb::ToSql],
    limit: i64,
) -> Result<Vec<RepRow>, Box<dyn std::error::Error>> {
    // 排序：发布日 DESC、类别、机构（规范口径）；末位 rep_id 是**平局打破键** ——
    // 缺了它，同 (pub_date, category, org_sname) 的多行顺序由 DuckDB 自行决定，
    // --limit 的截断就不可复现（资金费套利轮 2026-10-07 的原样教训）。
    let sql = format!(
        "SELECT {ROW_COLS} FROM rep_master{frag} \
         ORDER BY pub_date DESC, category, org_sname, rep_id LIMIT {limit}"
    );
    let mut stmt = conn.prepare(&sql)?;
    let it = stmt.query_map(params, |r| {
        Ok(RepRow {
            rep_id: r.get(0)?,
            pub_date: r.get(1)?,
            category: r.get(2)?,
            org: r.get(3)?,
            ts_code: r.get(4)?,
            stock_name: r.get(5)?,
            rating: r.get(6)?,
            rating_dir: r.get(7)?,
            aim_price: r.get(8)?,
            eps: r.get(9)?,
            title: r.get(10)?,
        })
    })?;
    let mut v = Vec::new();
    for x in it {
        v.push(x?);
    }
    Ok(v)
}

/// 「评级(方向)」单元格：买入/维持；方向缺省只写评级；两者都缺写 —。
fn rating_cell(rating: &str, dir: &str) -> String {
    match (rating.is_empty(), dir.is_empty()) {
        (true, true) => "—".to_string(),
        (false, true) => rating.to_string(),
        (true, false) => dir.to_string(),
        (false, false) => format!("{rating}/{dir}"),
    }
}

/// 评级方向着色：上调=红、下调=绿（A 股习惯红涨绿跌）；首次/维持不上色
fn dir_color(dir: &str) -> Option<&'static str> {
    match dir {
        "上调" => Some("31"),
        "下调" => Some("32"),
        _ => None,
    }
}

fn row_json(r: &RepRow) -> Value {
    json!({
        "rep_id": r.rep_id, "pub_date": r.pub_date, "category": r.category,
        "org_sname": r.org, "ts_code": r.ts_code, "stock_name": r.stock_name,
        "rating_name": r.rating, "rating_dir": r.rating_dir,
        "aim_price_t": r.aim_price, "eps_this_year": r.eps, "title": r.title,
    })
}

/// 人读表：出版日|类别|机构|代码|名称|评级(方向)|目标价|今年EPS|标题 + rep_id
fn render_rows(rows: &[RepRow], color: bool) {
    out(&row_of(&[
        ("出版日", 10, false),
        ("类别", 8, false),
        ("机构", 12, false),
        ("代码", 10, false),
        ("名称", 12, false),
        ("评级(方向)", 12, false),
        ("目标价", 8, true),
        ("今年EPS", 9, true),
        ("标题", 28, false),
        ("rep_id", 20, false),
    ]));
    for r in rows {
        let dir = rating_cell(&r.rating, &r.rating_dir);
        // 与 row_of 同口径：逐列补位后单空格分隔（着色列必须先补位再上色，见 cell）
        out([
            cell(&r.pub_date, 10, false, None, color),
            cell(&r.category, 8, false, None, color),
            cell(&r.org, 12, false, None, color),
            cell(&r.ts_code, 10, false, None, color),
            cell(&r.stock_name, 12, false, None, color),
            cell(&dir, 12, false, dir_color(&r.rating_dir), color),
            cell(
                &or_dash(r.aim_price, |v| format!("{v:.2}")),
                8,
                true,
                None,
                color,
            ),
            cell(&or_dash(r.eps, |v| format!("{v:.2}")), 9, true, None, color),
            cell(&r.title, 28, false, None, color),
            cell(&r.rep_id, 20, false, None, color),
        ]
        .join(" ")
        .trim_end());
    }
}

/// 空结果的可读提示：区分"这天本来就没有研报"与"库内根本没这天"
fn empty_hint(conn: &Connection, f: &Filter) -> String {
    let (n, lo, hi) = conn
        .query_row(
            "SELECT count(*), CAST(min(pub_date) AS VARCHAR), CAST(max(pub_date) AS VARCHAR) \
             FROM rep_master",
            [],
            |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, Option<String>>(1)?,
                    r.get::<_, Option<String>>(2)?,
                ))
            },
        )
        .unwrap_or((0, None, None));
    let mut s = format!(
        "库内共 {n} 篇，发布日 {} ~ {}",
        lo.as_deref().unwrap_or("--"),
        hi.as_deref().unwrap_or("--")
    );
    if !f.theme.is_empty() {
        s.push_str(&format!(
            "；--theme {0} 只按【该主题当日】匹配，不是标题筛选",
            f.theme
        ));
    }
    s
}

/// 公共取值旗标解析（query/find 共用）。返回 (过滤器, limit, --json, 是否上色)。
fn parse_common_filters(
    args: &[String],
    limit_default: i64,
    cmd: &str,
) -> Result<(Filter, i64, bool, bool), Box<dyn std::error::Error>> {
    let mut f = Filter::default();
    let mut limit = limit_default;
    let mut as_json = false;
    let mut color = true;
    let mut i = 0usize;
    while i < args.len() {
        let (k, v) = match args[i].as_str() {
            "--date" => ("date", take_val(args, i + 1, "--date")?),
            "--start" => ("start", take_val(args, i + 1, "--start")?),
            "--end" => ("end", take_val(args, i + 1, "--end")?),
            "--category" => ("category", take_val(args, i + 1, "--category")?),
            "--org" => ("org", take_val(args, i + 1, "--org")?),
            "--code" => ("code", take_val(args, i + 1, "--code")?),
            "--rating-dir" => ("rating_dir", take_val(args, i + 1, "--rating-dir")?),
            "--theme" => ("theme", take_val(args, i + 1, "--theme")?),
            "--keyword" => ("keyword", take_val(args, i + 1, "--keyword")?),
            "--limit" => {
                limit = need_limit(&take_val(args, i + 1, "--limit")?, "--limit")?;
                i += 2;
                continue;
            }
            "--json" => {
                as_json = true;
                i += 1;
                continue;
            }
            "--no-color" => {
                color = false;
                i += 1;
                continue;
            }
            other => return Err(format!("bad_args: {cmd} 未知参数 {other}").into()),
        };
        let slot = match k {
            "date" => &mut f.date,
            "start" => &mut f.start,
            "end" => &mut f.end,
            "category" => &mut f.category,
            "org" => &mut f.org,
            "code" => &mut f.code,
            "rating_dir" => &mut f.rating_dir,
            "theme" => &mut f.theme,
            "keyword" => &mut f.keyword,
            _ => unreachable!(),
        };
        *slot = v;
        i += 2;
    }
    for (v, flag) in [
        (&f.date, "--date"),
        (&f.start, "--start"),
        (&f.end, "--end"),
    ] {
        if !v.is_empty() {
            need_ymd(v, flag)?;
        }
    }
    if !f.date.is_empty() && (!f.start.is_empty() || !f.end.is_empty()) {
        return Err("bad_args: --date 与 --start/--end 互斥（要区间用 --start/--end）".into());
    }
    if f.start.is_empty() != f.end.is_empty() {
        return Err("bad_args: --start 与 --end 必须成对给出".into());
    }
    if !f.rating_dir.is_empty() && !RATING_DIRS.contains(&f.rating_dir.as_str()) {
        return Err(format!(
            "bad_args: --rating-dir 只认 {}（源侧未给方向的行 rating_dir 为空串，用 --json 或全量对照看）",
            RATING_DIRS.join("|")
        )
        .into());
    }
    Ok((f, limit, as_json, color && use_color(args)))
}

fn cmd_query(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let (f, limit, as_json, color) = parse_common_filters(args, 30, "rep query")?;
    if !f.keyword.is_empty() {
        return Err("bad_args: rep query 不接受 --keyword（关键词检索用 rep find）".into());
    }
    let conn = open_ro()?;
    require_master(&conn)?;

    // --theme 主题不存在 ⇒ 明确 no_data（"主题拼错"与"该主题当天没研报"必须分得开）
    if !f.theme.is_empty() {
        let n = q_i64(
            &conn,
            "SELECT count(*) FROM rep_theme_daily WHERE theme = ?",
            &[&f.theme as &dyn duckdb::ToSql],
        )
        .unwrap_or(0);
        if n == 0 {
            return Err(format!(
                "no_data: 主题 '{}' 不在 rep_theme_daily（词表见 scripts\\v2\\研报规则.py::THEMES；先确认该日跑过 研报汇总.py）",
                f.theme
            )
            .into());
        }
    }

    let (frag, params) = where_sql(&f);
    let ps: Vec<&dyn duckdb::ToSql> = params.iter().map(|s| s as &dyn duckdb::ToSql).collect();
    let rows = fetch_rows(&conn, &frag, ps.as_slice(), limit)?;

    if as_json {
        let data = json!({
            "filters": {
                "date": f.date, "start": f.start, "end": f.end, "category": f.category,
                "org": f.org, "code": f.code, "rating_dir": f.rating_dir, "theme": f.theme,
            },
            "theme_note": if f.theme.is_empty() { Value::Null } else { json!(
                "--theme 匹配的是【该主题当日】的全部研报（rep_theme_daily 无 rep_id 列，回指不到单篇）；标题级主题判定见 研报规则.THEMES") },
            "limit": limit, "count": rows.len(),
            "rows": rows.iter().map(row_json).collect::<Vec<_>>(),
        });
        println!("{}", emit::ok("rep query", &data));
        return Ok(());
    }

    let scope = if !f.date.is_empty() {
        f.date.clone()
    } else if !f.start.is_empty() {
        format!("{} ~ {}", f.start, f.end)
    } else {
        "全部发布日".to_string()
    };
    out(&format!(
        "研报查询 {}｜类别={} 机构={} 代码={} 方向={} 主题={}｜{}/上限 {} 行",
        scope,
        if f.category.is_empty() {
            "全部"
        } else {
            &f.category
        },
        if f.org.is_empty() { "全部" } else { &f.org },
        if f.code.is_empty() { "全部" } else { &f.code },
        if f.rating_dir.is_empty() {
            "全部"
        } else {
            &f.rating_dir
        },
        if f.theme.is_empty() { "—" } else { &f.theme },
        rows.len(),
        limit
    ));
    if !f.theme.is_empty() {
        out(
            "⚠️ --theme 语义 = 该主题【当日】的全部研报（rep_theme_daily 无 rep_id，回指不到单篇）；标题级主题判定见 研报规则.THEMES",
        );
    }
    if rows.is_empty() {
        out(&format!("（无匹配）{}", empty_hint(&conn, &f)));
        return Ok(());
    }
    render_rows(&rows, color);
    out(
        "列说明：目标价=aim_price_t；今年EPS=eps_this_year（覆盖率天然低，'--' 表示源侧没有，非 0）；",
    );
    out(
        "        评级(方向)=rating_name/rating_dir（方向 上调 红 / 下调 绿）；rep_id 为东财 infoCode，可去",
    );
    out("        E:\\A-data\\rep_md\\<年>\\<发布日>\\<rep_id>.md 读正文。");
    Ok(())
}

fn cmd_find(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let (f, limit, as_json, color) = parse_common_filters(args, 20, "rep find")?;
    if f.keyword.trim().is_empty() {
        return Err("bad_args: rep find 需要 --keyword K（空关键词会匹配全库）".into());
    }
    for (v, flag) in [
        (&f.date, "--date"),
        (&f.start, "--start"),
        (&f.end, "--end"),
        (&f.category, "--category"),
        (&f.org, "--org"),
        (&f.code, "--code"),
        (&f.rating_dir, "--rating-dir"),
        (&f.theme, "--theme"),
    ] {
        if !v.is_empty() {
            return Err(
                format!("bad_args: rep find 不接受 {flag}（只用 --keyword/--limit）").into(),
            );
        }
    }
    let conn = open_ro()?;
    require_master(&conn)?;
    let (frag, params) = where_sql(&f);
    let ps: Vec<&dyn duckdb::ToSql> = params.iter().map(|s| s as &dyn duckdb::ToSql).collect();
    let rows = fetch_rows(&conn, &frag, ps.as_slice(), limit)?;
    let total = q_i64(&conn, "SELECT count(*) FROM rep_master", &[]).unwrap_or(0);
    if rows.is_empty() {
        let lo = q_str(
            &conn,
            "SELECT CAST(min(pub_date) AS VARCHAR) FROM rep_master",
            &[],
        );
        let hi = q_str(
            &conn,
            "SELECT CAST(max(pub_date) AS VARCHAR) FROM rep_master",
            &[],
        );
        return Err(format!(
            "no_data: 关键词 '{0}' 无匹配（title/stock_name/org_sname/ts_code ILIKE '%{0}%'）—— 库内共 {total} 篇，发布日 {1} ~ {2}",
            f.keyword,
            lo.as_deref().unwrap_or("--"),
            hi.as_deref().unwrap_or("--")
        )
        .into());
    }
    if as_json {
        let data = json!({
            "keyword": f.keyword, "limit": limit, "count": rows.len(),
            "total_reports": total,
            "rows": rows.iter().map(row_json).collect::<Vec<_>>(),
        });
        println!("{}", emit::ok("rep find", &data));
        return Ok(());
    }
    out(&format!(
        "关键词检索 '{}'（title/stock_name/org_sname/ts_code）｜{}/上限 {} 行（库内共 {} 篇）",
        f.keyword,
        rows.len(),
        limit,
        total
    ));
    render_rows(&rows, color);
    Ok(())
}

// ---------------------------------------------------------------- summary（读 rep_sum 文件）

/// 汇总文件名主干：--window 1 → <日期>；N>1 → <日期>_近N日
/// （与 研报汇总.py 的 "%s_近%d日" 逐字符一致 —— 改这里必须同步改那里）
fn summary_stem(date: &str, window: i64) -> String {
    if window <= 1 {
        date.to_string()
    } else {
        format!("{date}_近{window}日")
    }
}

fn summary_path(date: &str, window: i64) -> String {
    format!("{REP_SUM_DIR}/{}.json", summary_stem(date, window))
}

/// 缺汇总文件的标准错误（rc=1 / code=no_data；文案含生成命令，便于直接照抄）
fn missing_summary_err(date: &str, window: i64, path: &str) -> String {
    format!(
        "no_data: 未生成该日汇总（跑 %PY% scripts\\v2\\落地\\研报汇总.py --date {date}{} 生成）—— 期望文件 {path}",
        if window > 1 {
            format!(" --window {window}")
        } else {
            String::new()
        }
    )
}

/// 汇总文件 → data 对象（**纯函数，单测覆盖**）。
/// 只认 研报汇总.py 的 envelope（command=研报汇总 / ok=true / data 对象），
/// 免得把不相干的 JSON 当汇总读进来（fail-closed）。
fn summary_data_of(v: &Value) -> Result<Value, String> {
    match v.get("command").and_then(|x| x.as_str()) {
        Some("研报汇总") => {}
        other => {
            return Err(format!(
                "no_data: 汇总文件不是 研报汇总.py 的产物（command={other:?}）"
            ));
        }
    }
    if v.get("ok").and_then(|x| x.as_bool()) != Some(true) {
        return Err("no_data: 汇总文件 ok≠true（生成时失败？重跑 研报汇总.py）".to_string());
    }
    match v.get("data") {
        Some(d) if d.is_object() => Ok(d.clone()),
        _ => Err("no_data: 汇总文件缺 data 对象（不是 研报汇总.py 的产物？）".to_string()),
    }
}

fn s_of(v: &Value, k: &str) -> String {
    v.get(k).and_then(|x| x.as_str()).unwrap_or("").to_string()
}

fn n_of(v: &Value, k: &str) -> i64 {
    v.get(k).and_then(|x| x.as_i64()).unwrap_or(0)
}

/// 数组字段一律给默认空切片：Python 侧加/缺字段不能把 Rust 侧打崩
fn arr<'a>(v: &'a Value, k: &str) -> &'a [Value] {
    v.get(k)
        .and_then(|x| x.as_array())
        .map(|a| a.as_slice())
        .unwrap_or(&[])
}

/// 源侧空串 → —（行业级研报没有个股代码，别显示成空列）
fn dash_empty(s: &str) -> String {
    if s.is_empty() {
        "—".to_string()
    } else {
        s.to_string()
    }
}

/// 通用两列榜（机构榜 / 行业热度）：名称列左对齐、篇数列右对齐
fn render_rank(title: &str, items: &[Value], name_key: &str, w: usize) {
    out(title);
    if items.is_empty() {
        out(" （无）");
        return;
    }
    for it in items {
        out(&format!(
            " {} {}",
            cell(&s_of(it, name_key), w, false, None, false),
            cell(&n_of(it, "n").to_string(), 6, true, None, false)
        ));
    }
}

fn cmd_summary(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut date = String::new();
    let mut window: i64 = 1;
    let mut as_json = false;
    let mut i = 0usize;
    while i < args.len() {
        match args[i].as_str() {
            "--date" => {
                date = take_val(args, i + 1, "--date")?;
                i += 2;
            }
            "--window" => {
                window = need_limit(&take_val(args, i + 1, "--window")?, "--window")?;
                i += 2;
            }
            "--json" => {
                as_json = true;
                i += 1;
            }
            other => return Err(format!("bad_args: rep summary 未知参数 {other}").into()),
        }
    }
    if date.is_empty() {
        return Err("bad_args: rep summary 需要 --date D（YYYY-MM-DD）".into());
    }
    need_ymd(&date, "--date")?;
    if window > 250 {
        return Err(format!("bad_args: --window 须在 1~250，得到 {window}").into());
    }
    // 缺文件 = no_data（rc=1），不是内部错误：这是"还没生成"的业务状态
    let path = summary_path(&date, window);
    let text = std::fs::read_to_string(&path).map_err(|_| -> Box<dyn std::error::Error> {
        missing_summary_err(&date, window, &path).into()
    })?;
    let parsed: Value = serde_json::from_str(&text)
        .map_err(|e| format!("汇总文件解析失败（不是合法 JSON）：{path}（{e}）"))?;
    let data = summary_data_of(&parsed).map_err(|m| -> Box<dyn std::error::Error> { m.into() })?;

    if as_json {
        // 原样透传 研报汇总.py 的 data（机器侧字段一个不丢），只追加 file 便于追溯
        let mut out_v = data.clone();
        if let Some(o) = out_v.as_object_mut() {
            o.insert("file".into(), json!(path));
        }
        println!("{}", emit::ok("rep summary", &out_v));
        return Ok(());
    }

    let wd = n_of(&data, "window_days");
    let scope = if wd <= 1 {
        "当日".to_string()
    } else {
        format!(
            "近 {wd} 日（{} ~ {}）",
            s_of(&data, "start"),
            s_of(&data, "date")
        )
    };
    out(&format!(
        "研报汇总 {} {}　共 {} 篇，md 存档 {} 篇　file={}",
        s_of(&data, "date"),
        scope,
        n_of(&data, "total"),
        n_of(&data, "md_ok"),
        path
    ));

    // ① 概览表（按类别）
    out("");
    out("概览（按类别）");
    out(&row_of(&[
        ("类别", 10, false),
        ("篇数", 6, true),
        ("机构", 6, true),
        ("个股", 6, true),
        ("买入", 5, true),
        ("增持", 5, true),
        ("中性", 5, true),
        ("减持", 5, true),
        ("卖出", 5, true),
        ("上调", 5, true),
        ("下调", 5, true),
        ("首次", 5, true),
        ("目标价", 7, true),
        ("EPS", 5, true),
    ]));
    for c in arr(&data, "categories") {
        let r = c.get("ratings").cloned().unwrap_or(Value::Null);
        let g = |k: &str| n_of(&r, k).to_string();
        out(&row_of(&[
            (&s_of(c, "category"), 10, false),
            (&n_of(c, "n").to_string(), 6, true),
            (&n_of(c, "orgs").to_string(), 6, true),
            (&n_of(c, "stocks").to_string(), 6, true),
            (&g("买入"), 5, true),
            (&g("增持"), 5, true),
            (&g("中性"), 5, true),
            (&g("减持"), 5, true),
            (&g("卖出"), 5, true),
            (&n_of(c, "up").to_string(), 5, true),
            (&n_of(c, "down").to_string(), 5, true),
            (&n_of(c, "first").to_string(), 5, true),
            (&n_of(c, "aim_price").to_string(), 7, true),
            (&n_of(c, "eps").to_string(), 5, true),
        ]));
    }

    // ② 机构榜 / ③ 行业热度
    out("");
    render_rank("机构榜（按篇数）", arr(&data, "orgs"), "org", 16);
    out("");
    render_rank(
        "行业热度（按篇数）",
        arr(&data, "industries"),
        "industry",
        16,
    );

    // ④ 评级变动（个股 + 行业级：源侧无个股代码时 代码/名称 为 —）
    out("");
    out("评级变动（含行业级：源侧无个股代码时 代码/名称 为 —）");
    let changes = arr(&data, "rating_changes");
    if changes.is_empty() {
        out(" （无）");
    } else {
        out(&row_of(&[
            ("代码", 10, false),
            ("名称", 12, false),
            ("机构", 12, false),
            ("评级", 6, false),
            ("方向", 6, false),
            ("目标价", 8, true),
            ("标题", 40, false),
        ]));
        for c in changes {
            out(&row_of(&[
                (&dash_empty(&s_of(c, "ts_code")), 10, false),
                (&dash_empty(&s_of(c, "name")), 12, false),
                (&s_of(c, "org"), 12, false),
                (&s_of(c, "rating"), 6, false),
                (&s_of(c, "dir"), 6, false),
                (
                    &or_dash(c.get("aim").and_then(|x| x.as_f64()), |v| format!("{v:.2}")),
                    8,
                    true,
                ),
                (&s_of(c, "title"), 40, false),
            ]));
        }
    }

    // ⑤ EPS 调整
    out("");
    out("今年 EPS 预测调整（同机构同标的 vs 上一次预测；dir=新增/上调/下调/持平）");
    let eps = arr(&data, "eps_revisions");
    if eps.is_empty() {
        out(" （无）");
    } else {
        out(&row_of(&[
            ("机构", 12, false),
            ("代码", 10, false),
            ("名称", 12, false),
            ("今年EPS", 9, true),
            ("上次", 9, true),
            ("上次日期", 12, false),
            ("变动", 9, true),
            ("方向", 6, false),
        ]));
        for e in eps {
            let delta = e
                .get("delta")
                .and_then(|x| x.as_f64())
                .map(|v| format!("{}{:.2}%", if v >= 0.0 { "+" } else { "" }, v * 100.0))
                .unwrap_or_else(|| "—".to_string());
            out(&row_of(&[
                (&s_of(e, "org"), 12, false),
                (&dash_empty(&s_of(e, "ts_code")), 10, false),
                (&s_of(e, "name"), 12, false),
                (
                    &or_dash(e.get("eps").and_then(|x| x.as_f64()), |v| format!("{v:.2}")),
                    9,
                    true,
                ),
                (
                    &or_dash(e.get("prev").and_then(|x| x.as_f64()), |v| {
                        format!("{v:.2}")
                    }),
                    9,
                    true,
                ),
                (&dash_empty(&s_of(e, "prev_date")), 12, false),
                (&delta, 9, true),
                (&s_of(e, "dir"), 6, false),
            ]));
        }
    }

    // ⑥ 主题
    out("");
    out("主题热度（标题级主题判定，词表 = scripts\\v2\\研报规则.py::THEMES）");
    let themes = arr(&data, "themes");
    if themes.is_empty() {
        out(" （无）");
    } else {
        out(&row_of(&[
            ("主题", 14, false),
            ("篇数", 6, true),
            ("个股", 6, true),
            ("样本标题", 44, false),
        ]));
        for t in themes {
            let samples: Vec<String> = arr(t, "samples")
                .iter()
                .map(|x| x.as_str().unwrap_or("").to_string())
                .collect();
            out(&row_of(&[
                (&s_of(t, "theme"), 14, false),
                (&n_of(t, "n").to_string(), 6, true),
                (&n_of(t, "stocks").to_string(), 6, true),
                (&samples.join(" ／ "), 44, false),
            ]));
        }
    }
    out("");
    out(
        "机器读：md_tools rep summary --date D --json（原样透传 研报汇总.py 的 data，另加 file 字段）",
    );
    out(
        "单篇原文：E:\\A-data\\rep_md\\<年>\\<发布日>\\<rep_id>.md；单票/单机构检索：rep query --code/--org",
    );
    Ok(())
}

// ---------------------------------------------------------------- 入口

pub fn cmd_rep(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let sub = args.first().map(|s| s.as_str()).unwrap_or("");
    let rest: Vec<String> = args.iter().skip(1).cloned().collect();
    match sub {
        "status" => cmd_status(&rest),
        "query" => cmd_query(&rest),
        "summary" => cmd_summary(&rest),
        "find" => cmd_find(&rest),
        _ => Err(format!("bad_args: rep 未知子命令 '{sub}'（status|query|summary|find）").into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn disp_width_counts_cjk_as_two() {
        assert_eq!(disp_width("研报"), 4);
        assert_eq!(disp_width("AP202610121830354377"), 20);
        assert_eq!(disp_width("评级(方向)"), 10);
    }

    #[test]
    fn pad_aligns_by_display_width_not_char_count() {
        // 不变式：补位后**显示宽度**恰为目标宽度。
        // 若实现改用 s.len()（字节数）：中文每字 3 字节 → "研报域" 会被误判成够宽而不补，
        // 整列左移 —— 这就是硬性约定三点名的反面样本。
        for (s, w) in [("研报域", 10), ("评级(方向)", 12), ("600176.SH", 12)] {
            assert_eq!(disp_width(&pad_r(s, w)), w, "pad_r({s:?}, {w})");
            assert_eq!(disp_width(&pad_l(s, w)), w, "pad_l({s:?}, {w})");
        }
        assert_eq!(pad_l("1.23", 8), "    1.23");
        assert_eq!(pad_r("600176", 3), "600176"); // 超宽不截断
    }

    #[test]
    fn trunc_w_marks_cut_and_keeps_width() {
        let long = "标题".repeat(40); // 显示宽度 80
        let t = trunc_w(&long, 20);
        assert!(t.ends_with('…'), "截断必须留标记：{t:?}");
        assert!(
            disp_width(&t) <= 20 && disp_width(&t) >= 19,
            "截断后宽度 {} 应贴住 20",
            disp_width(&t)
        );
        // 未超宽：原样返回（不做无谓改动）
        assert_eq!(trunc_w("短标题", 20), "短标题");
    }

    #[test]
    fn colored_cell_pads_before_color() {
        // 防错位回归：先补位再上色 → 剥掉 ANSI 后显示宽度仍 = 列宽。
        // 顺序写反（先上色再 pad）时 disp_width 会把 \x1b[31m(5) 与 \x1b[0m(4) 算进去 → 串列。
        let c = cell("上调", 8, false, dir_color("上调"), true);
        let plain: String = {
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
        assert_eq!(disp_width(&plain), 8, "上色后宽度应仍为 8：{plain:?}");
        assert!(c.contains("\x1b[31m"), "上调应上红");
        assert!(!cell("上调", 8, false, dir_color("上调"), false).contains('\x1b'));
        assert_eq!(dir_color("下调"), Some("32"), "下调=绿");
        assert_eq!(dir_color("首次"), None, "首次不上色");
    }

    #[test]
    fn rating_cell_joins_rating_and_dir() {
        assert_eq!(rating_cell("买入", "维持"), "买入/维持");
        assert_eq!(rating_cell("买入", ""), "买入");
        assert_eq!(rating_cell("", "上调"), "上调");
        assert_eq!(rating_cell("", ""), "—");
    }

    #[test]
    fn is_ymd_accepts_only_iso_shape() {
        assert!(is_ymd("2026-10-12"));
        assert!(!is_ymd("20261012"));
        assert!(!is_ymd("2026-10-12 "));
        assert!(!is_ymd("2026-1-2"));
        assert!(!is_ymd("2026-10-xx"));
    }

    #[test]
    fn need_limit_rejects_zero_and_junk() {
        assert_eq!(need_limit("5", "--limit").unwrap(), 5);
        assert!(
            need_limit("0", "--limit").is_err(),
            "0 必须 bad_args（不静默取默认）"
        );
        assert!(need_limit("-1", "--limit").is_err());
        assert!(need_limit("abc", "--limit").is_err());
    }

    /// 过滤器 → SQL：**纯函数**，锁住参数顺序与"6 位代码两种写法都命中"的口径
    #[test]
    fn where_sql_builds_filters_and_params_in_order() {
        // 无过滤 → 空片段（调用侧拼 FROM rep_master 后不产生裸 WHERE）
        let (frag, p) = where_sql(&Filter::default());
        assert_eq!(frag, "");
        assert!(p.is_empty());

        let f = Filter {
            date: "2026-10-09".into(),
            category: "个股研报".into(),
            ..Default::default()
        };
        let (frag, p) = where_sql(&f);
        assert_eq!(frag, " WHERE pub_date = CAST(? AS DATE) AND category = ?");
        assert_eq!(p, vec!["2026-10-09".to_string(), "个股研报".to_string()]);

        // 区间（date 缺省时才生效）
        let f = Filter {
            start: "2026-10-01".into(),
            end: "2026-10-12".into(),
            ..Default::default()
        };
        let (frag, p) = where_sql(&f);
        assert!(frag.contains("pub_date >= CAST(? AS DATE) AND pub_date <= CAST(? AS DATE)"));
        assert_eq!(p.len(), 2);

        // 6 位代码：stock_code 精确 / ts_code 精确 / ts_code 前缀 三个参数
        let f = Filter {
            code: "600176".into(),
            ..Default::default()
        };
        let (_, p) = where_sql(&f);
        assert_eq!(p, vec!["600176", "600176", "600176.%"]);

        // 带后缀：只按 ts_code 精确
        let f = Filter {
            code: "600176.SH".into(),
            ..Default::default()
        };
        let (frag, p) = where_sql(&f);
        assert_eq!(frag, " WHERE ts_code = ?");
        assert_eq!(p, vec!["600176.SH"]);

        // 机构：简称/全名各一个 ILIKE 参数
        let f = Filter {
            org: "中银".into(),
            ..Default::default()
        };
        assert_eq!(where_sql(&f).1, vec!["%中银%", "%中银%"]);

        // 主题：只能是"该主题当日"的子查询（rep_theme_daily 无 rep_id）
        let f = Filter {
            theme: "半导体".into(),
            ..Default::default()
        };
        let (frag, p) = where_sql(&f);
        assert_eq!(
            frag,
            " WHERE pub_date IN (SELECT pub_date FROM rep_theme_daily WHERE theme = ?)"
        );
        assert_eq!(p, vec!["半导体"]);

        // 关键词：四个 ILIKE 列共用同一个参数
        let f = Filter {
            keyword: "机器人".into(),
            ..Default::default()
        };
        let (frag, p) = where_sql(&f);
        assert!(frag.contains("title ILIKE ?"));
        assert!(frag.contains("ts_code ILIKE ?"));
        assert_eq!(p, vec!["%机器人%"; 4]);
    }

    #[test]
    fn rating_dir_whitelist_rejects_typos() {
        for ok in RATING_DIRS {
            let f = Filter {
                rating_dir: ok.into(),
                ..Default::default()
            };
            let (frag, _) = where_sql(&f);
            assert!(frag.contains("rating_dir = ?"), "{ok} 应可过滤");
        }
        // 白名单本身是"数据里真实出现过的档位"（首次/维持实测有；上调/下调/未知为预留）
        assert!(RATING_DIRS.contains(&"维持"));
        let bad = "上调 " /* 尾随空格 */;
        assert!(
            !RATING_DIRS.contains(&bad),
            "带空格的错值必须被拒（fail fast）"
        );
    }

    #[test]
    fn summary_stem_matches_python_naming() {
        // 与 研报汇总.py 的 "%s_近%d日" 逐字符一致：改这里必须同步改那里
        assert_eq!(summary_stem("2026-10-12", 1), "2026-10-12");
        assert_eq!(summary_stem("2026-10-12", 5), "2026-10-12_近5日");
        assert_eq!(
            summary_path("2026-10-12", 1),
            "E:/A-data/rep_sum/2026-10-12.json"
        );
        assert_eq!(
            summary_path("2026-10-12", 5),
            "E:/A-data/rep_sum/2026-10-12_近5日.json"
        );
    }

    #[test]
    fn missing_summary_error_is_no_data_and_names_the_command() {
        let e = missing_summary_err("2026-10-11", 1, "E:/A-data/rep_sum/2026-10-11.json");
        assert!(e.starts_with("no_data: "), "必须是 no_data（rc=1）：{e}");
        assert!(
            e.contains("研报汇总.py --date 2026-10-11"),
            "要能直接照抄：{e}"
        );
        assert!(e.contains("2026-10-11.json"));
        let e5 = missing_summary_err("2026-10-12", 5, "x");
        assert!(
            e5.contains("--date 2026-10-12 --window 5"),
            "近N日要带 --window：{e5}"
        );
    }

    /// 汇总 JSON 的校验/展平：**只有** command=研报汇总 + ok=true + data 对象才认
    #[test]
    fn summary_data_of_validates_envelope() {
        let good = json!({"schema":1,"ok":true,"command":"研报汇总",
                          "data":{"date":"2026-10-12","total":58}});
        let d = summary_data_of(&good).unwrap();
        assert_eq!(d["total"], 58);
        // ok=false 档
        assert!(
            summary_data_of(&json!({"ok":false,"command":"研报汇总","data":{}}))
                .unwrap_err()
                .starts_with("no_data: ")
        );
        // 别的 JSON（如 md_tools 自己的 envelope）不许当汇总读
        let other =
            summary_data_of(&json!({"schema":1,"ok":true,"command":"rep status","data":{}}))
                .unwrap_err();
        assert!(other.contains("不是 研报汇总.py 的产物"), "{other}");
        assert!(
            summary_data_of(&json!({"ok":true,"command":"研报汇总"})).is_err(),
            "缺 data 必须报错"
        );
    }

    #[test]
    fn empty_containers_default_to_empty_not_panic() {
        // 抽字段一律走 s_of/n_of/arr：缺键给默认值（Python 侧加字段不能把 Rust 侧打崩）
        let v = json!({});
        assert_eq!(s_of(&v, "category"), "");
        assert_eq!(n_of(&v, "n"), 0);
        assert!(arr(&v, "themes").is_empty());
        assert_eq!(dash_empty(""), "—");
        assert_eq!(dash_empty("600176.SH"), "600176.SH");
        assert_eq!(or_dash(None::<f64>, |v| format!("{v:.2}")), "--");
        assert_eq!(or_dash(Some(0.0), |v| format!("{v:.2}")), "0.00");
    }

    #[test]
    fn cmd_rep_dispatch_rejects_unknown_subcommand() {
        // 未知子命令文案是契约（含可选集），锁住它免被顺手改掉
        let e = cmd_rep(&["bogus".to_string()]).unwrap_err().to_string();
        assert_eq!(
            e,
            "bad_args: rep 未知子命令 'bogus'（status|query|summary|find）"
        );
        let e2 = cmd_rep(&[]).unwrap_err().to_string();
        assert!(e2.starts_with("bad_args: rep 未知子命令 ''"), "{e2}");
    }
}
