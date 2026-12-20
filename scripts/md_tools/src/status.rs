// src/status.rs —— 全链路数据新鲜度只读聚合(一命令看各库最新日,全部小表/元数据查询,秒级)
//
// 判定口径(层间相对比较,基准=事实层最新日;不用"今天"——非交易日/未到日更时间会误报):
//   biz_1min 落后 fact → stale;indicators 落后 biz → stale;index 落后 fact → stale;
//   finance 是独立期节奏,只报最新值不判 stale;通道健康 primary_alive=false → stale;
//   v2_health 状态 FAIL → stale。库被锁(日更写入中)→ busy,不计入失败退出码。
// 派生 5/15/30min 大表不做 max 扫描(可能慢)——新鲜度由 派生频率落地.py 幂等对账与健康检查兜底。
use crate::{emit, out, out_stdout};
use duckdb::Connection;
use serde_json::{Value, json};
use std::path::PathBuf;

#[derive(PartialEq, Clone, Copy)]
enum St {
    Ok,
    Stale,
    Missing,
    Busy,
    Unknown,
}

impl St {
    fn mark(self) -> &'static str {
        match self {
            St::Ok => "✓",
            St::Stale => "✗",
            St::Missing => "∅",
            St::Busy => "⧗",
            St::Unknown => "?",
        }
    }
    fn tag(self) -> &'static str {
        match self {
            St::Ok => "ok",
            St::Stale => "stale",
            St::Missing => "missing",
            St::Busy => "busy",
            St::Unknown => "unknown",
        }
    }
}

struct Section {
    name: &'static str,
    st: St,
    latest: String,
    note: String,
    detail: Value,
}

/// 🔴 **判读边界（单一真源）**：这些段**只报不判** —— 不进 `summary.stale/missing/busy`，
/// 也不影响退出码（各域独立节奏：加密 7×24、公告按公告日、研报按发布日、期货按交易日+夜盘归属；
/// 算进来会让各域故障域串线）。
///
/// 但「不判」**必须明说**（DEF-20261103-13）：`--json` 里它们出现在
/// `summary.not_judged` / `summary.not_judged_status` / `sections[].judged=false`，
/// 且 `summary.stale_all` / `data.all_ok` 把未判段也计入 —— **要么判、要么明说没判，不许默认绿**。
///
/// 与 `--json` 的**一一对应**由单测 `not_judged_constant_matches_sections` 互锁：
/// 段名改名（如 `fut` → `futures`）或新增段漏登记 ⇒ 该测试当场变红。
const NOT_JUDGED: [&str; 5] = ["finance", "crypto", "ann", "rep", "fut"];

impl Section {
    fn judged(&self) -> bool {
        !NOT_JUDGED.contains(&self.name)
    }

    fn to_json(&self) -> Value {
        json!({
            "name": self.name, "status": self.st.tag(),
            // 🆕 2026-11-04（DEF-20261103-13）：每段自证「参不参与判读」。
            // 加字段不改既有字段（`status` 仍是 `stale` 这种原始状态，语义不变）。
            "judged": self.judged(),
            "latest": self.latest, "note": self.note, "detail": self.detail,
        })
    }
}

/// 判读账目：**被判段 / 未判段两桶都算**。
///
/// 为什么要有它（DEF-20261103-13）：旧实现只统计被判段，字段却叫 `stale/missing/busy`
/// ⇒ 同一份 JSON 里 `summary.stale=0` 与 `sections[crypto].status="stale"` **自相矛盾**，
/// 任何读 `ok`/`summary` 的守门脚本都得出"全绿"；11 段里 5 段根本没进判据。
///
/// 现在（**只加不改**：既有三键的语义与数值一个字不变，只是**新增**自证字段）：
///   · `judged`            —— 参与判读的段数（分母，`stale+missing+busy` 未必铺满）；
///   · `stale/missing/busy`—— **只统计被判段**（既有字段，语义不变）；
///   · `stale_all/missing_all/busy_all` —— **含未判段**的总账（自证用）；
///   · `not_judged`        —— 未判段名单（= 源码 `NOT_JUDGED` 常量）；
///   · `not_judged_status` —— 未判段的**实际状态**（`crypto: stale`：没判 ≠ 判过是绿）；
///   · `not_judged_stale/missing` —— 未判段里真 stale/missing 的（可直接判红，不必再查）。
#[derive(Debug, Default, PartialEq)]
struct Tally {
    judged: usize,
    stale: usize,
    missing: usize,
    busy: usize,
    stale_all: usize,
    missing_all: usize,
    busy_all: usize,
    not_judged: Vec<&'static str>,
    not_judged_status: Vec<(&'static str, &'static str)>,
    not_judged_stale: Vec<&'static str>,
    not_judged_missing: Vec<&'static str>,
}

impl Tally {
    fn of(sections: &[Section]) -> Self {
        let mut t = Tally::default();
        for s in sections {
            let (stale, missing, busy) = (
                usize::from(s.st == St::Stale),
                usize::from(s.st == St::Missing),
                usize::from(s.st == St::Busy),
            );
            t.stale_all += stale;
            t.missing_all += missing;
            t.busy_all += busy;
            if s.judged() {
                t.judged += 1;
                t.stale += stale;
                t.missing += missing;
                t.busy += busy;
            } else {
                t.not_judged.push(s.name);
                t.not_judged_status.push((s.name, s.st.tag()));
                if s.st == St::Stale {
                    t.not_judged_stale.push(s.name);
                }
                if s.st == St::Missing {
                    t.not_judged_missing.push(s.name);
                }
            }
        }
        t
    }

    /// 全量读数：**含未判段**的"是不是真的都绿"。`false` ⇒ 至少有一段不绿，
    /// 具体落在被判段（`stale/missing`）还是未判段（`not_judged_stale/missing`）看分项。
    fn all_ok(&self) -> bool {
        self.stale_all == 0 && self.missing_all == 0
    }

    fn to_json(&self) -> Value {
        let mut nj = serde_json::Map::new();
        for (n, st) in &self.not_judged_status {
            nj.insert((*n).into(), json!(st));
        }
        json!({
            // —— 既有三键：**语义与数值一字不变**（只统计被判段），见结构体注释 ——
            "stale": self.stale, "missing": self.missing, "busy": self.busy,
            // —— 新增自证字段（只加不改）——
            "judged": self.judged,
            "stale_all": self.stale_all, "missing_all": self.missing_all, "busy_all": self.busy_all,
            "not_judged": self.not_judged,
            "not_judged_status": nj,
            "not_judged_stale": self.not_judged_stale,
            "not_judged_missing": self.not_judged_missing,
        })
    }
}

fn is_lock_msg(s: &str) -> bool {
    s.contains("另一个程序") || s.to_ascii_lowercase().contains("lock")
}

fn is_missing_msg(s: &str) -> bool {
    let s = s.to_ascii_lowercase();
    s.contains("no such file") || s.contains("不存在")
}

fn is_lock_err(e: &duckdb::Error) -> bool {
    is_lock_msg(&e.to_string())
}

fn is_missing_err(e: &duckdb::Error) -> bool {
    is_missing_msg(&e.to_string())
}

// 2026-09-29：ro_open（单体 .duckdb 只读打开）随 indicators/index/financial 三库
// DuckLake 化退役；只读查询统一走 crate::lake_ro_open(key, alias)
// （内存库 + READ_ONLY ATTACH，不持有单体文件句柄）。

// ---------- 日历小工具（2026-10-03 review MDT-04 / CD-CR-04 新增） ----------
//
// ⚠️ 日期算术全在 Rust 侧做，**不碰 SQL 的日期/时区函数**：Rust duckdb 里
// `current_date` / 时区函数会触发 icu 联网 autoload，本机坏代理下无限挂死（已知陷阱）。
// 而且 status 的基准比较本来就是 "YYYY-MM-DD" 字符串比较，用不上 SQL 日期函数。

/// 公历 → 自 1970-01-01 的天数（Howard Hinnant days_from_civil）。
/// 与 `ind.rs::days_from_civil` 同式 —— 那边是模块私有，本轮范围禁改 ind.rs，故此处自带一份。
fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = (m + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

/// 0=周一 … 6=周日（1970-01-01 是周四）。
fn weekday_mon0(y: i64, m: i64, d: i64) -> i64 {
    (days_from_civil(y, m, d) + 3).rem_euclid(7)
}

/// "YYYY-MM-DD" → (y, m, d)；格式不符返回 None。
fn parse_ymd(s: &str) -> Option<(i64, i64, i64)> {
    let b = s.as_bytes();
    if b.len() != 10 || b[4] != b'-' || b[7] != b'-' {
        return None;
    }
    let y: i64 = s[..4].parse().ok()?;
    let m: i64 = s[5..7].parse().ok()?;
    let d: i64 = s[8..10].parse().ok()?;
    if !(1..=12).contains(&m) || !(1..=31).contains(&d) {
        return None;
    }
    Some((y, m, d))
}

/// 某年某月的日历天数。
fn cal_month_len(y: i64, m: i64) -> i64 {
    match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        _ => {
            if (y % 4 == 0 && y % 100 != 0) || y % 400 == 0 {
                29
            } else {
                28
            }
        }
    }
}

/// 该月日历末日 "YYYY-MM-DD"。
fn cal_last_day(ym: &str) -> String {
    let y: i64 = ym.get(..4).and_then(|s| s.parse().ok()).unwrap_or(1970);
    let m: i64 = ym.get(5..7).and_then(|s| s.parse().ok()).unwrap_or(1);
    format!("{y:04}-{m:02}-{:02}", cal_month_len(y, m))
}

/// "YYYY-MM-DD HH:MM:SS[.ffffff]" → 自 1970-01-01 00:00 的分钟数；解析失败 None。
fn ts_minutes(s: &str) -> Option<i64> {
    let (date, time) = s.split_once(' ')?;
    let (y, m, d) = parse_ymd(date)?;
    let b = time.as_bytes();
    if b.len() < 8 || b[2] != b':' || b[5] != b':' {
        return None;
    }
    let hh: i64 = time[..2].parse().ok()?;
    let mi: i64 = time[3..5].parse().ok()?;
    if hh > 23 || mi > 59 {
        return None;
    }
    Some(days_from_civil(y, m, d) * 1440 + hh * 60 + mi)
}

/// 现在（UTC）的 "YYYY-MM-DD HH:MM:SS"。只用于"归档月是否走完"与覆盖滞后（天/小时级），
/// 故不引时区依赖。
fn now_utc_str() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let (y, m, d) = crate::ind::civil_from_days(secs.div_euclid(86400));
    let sod = secs.rem_euclid(86400);
    format!(
        "{y:04}-{m:02}-{d:02} {:02}:{:02}:{:02}",
        sod / 3600,
        sod % 3600 / 60,
        sod % 60
    )
}

/// 今天（UTC）"YYYY-MM-DD"。
fn today_utc() -> String {
    now_utc_str()[..10].to_string()
}

/// 不晚于 `d` 的最近一个工作日（Mon–Fri）。**不是交易日历**（不认节假日），
/// 仅用于"归档月包读不到"时的兜底标注。
fn prev_weekday(d: &str) -> String {
    let Some((mut y, mut m, mut dd)) = parse_ymd(d) else {
        return d.to_string();
    };
    for _ in 0..7 {
        if weekday_mon0(y, m, dd) < 5 {
            break;
        }
        if dd > 1 {
            dd -= 1;
        } else {
            if m == 1 {
                y -= 1;
                m = 12;
            } else {
                m -= 1;
            }
            dd = cal_month_len(y, m);
        }
    }
    format!("{y:04}-{m:02}-{dd:02}")
}

/// 归档月基准（2026-10-03 全项目 review **MDT-04**；纯函数 —— 离线可判定）。
pub(crate) struct ArchiveBasis {
    /// 基准日 "YYYY-MM-DD"（**长度必须 10**：调用侧按它算 basis_fact）
    pub day: String,
    /// `archive_max_trade_time`（正常）| `calendar_weekday_approx`（月包读不到的退化）
    pub source: &'static str,
    /// 归档月 == 今天所在月 ⇒ 该月还没走完，基准只是"库内已有的最大交易日"
    pub month_in_progress: bool,
    pub note: String,
}

/// 归档月基准推导（纯函数）。
///
/// 🔴 **MDT-04**：基准曾取**日历末日** —— 2026-10 归档后基准 = `2026-10-31`（**周六**），
/// 而该月最后一个交易日是 10-30 ⇒ 11-01 归档完 2026-10，biz/index 两节齐报 stale、
/// status 退 1（**假 FAIL**，每逢月末落在周末/假期必现）。
/// 现取**该月库内实际最大交易日**（读归档月包的 `max(trade_time)`）；仅当月包读不到时
/// 退化为"日历末日回退到最近工作日"，且 `source` 标出来、由调用侧**不给绿灯**（fail-closed）。
///
/// 同时区分两种状态：`month_in_progress`（归档月 == 今天所在月 ⇒ 该月尚未走完）与
/// 已闭合月（落后即**真落后**）。
pub(crate) fn archive_basis(
    ym: &str,
    cal_last: &str,
    db_last: Option<&str>,
    today: &str,
) -> ArchiveBasis {
    let in_progress = today.len() >= 7 && &today[..7] == ym;
    let usable = db_last
        .filter(|d| parse_ymd(d).is_some() && d.len() == 10 && &d[..7] == ym && *d <= cal_last);
    match usable {
        Some(d) => ArchiveBasis {
            day: d.to_string(),
            source: "archive_max_trade_time",
            month_in_progress: in_progress,
            note: if in_progress {
                format!(
                    "月 {ym} 已归档为 data.parquet；**归档月尚未走完**（今天 {today}）\
                     ⇒ 基准取库内已有的最大交易日 {d}"
                )
            } else {
                format!("月 {ym} 已归档为 data.parquet（基准=该月实际最大交易日 {d}，非日历末日）")
            },
        },
        None => {
            let fb = prev_weekday(cal_last);
            ArchiveBasis {
                day: fb.clone(),
                source: "calendar_weekday_approx",
                month_in_progress: in_progress,
                note: format!(
                    "⚠ 月 {ym} 已归档，但月包 max(trade_time) 读不到 ⇒ 基准退化为该月最后一个\
                     工作日 {fb}（日历近似，非交易日历）"
                ),
            }
        }
    }
}

/// 归档月包 `<ym>/data.parquet` 的**实际最大交易时刻**的日期部分（只读）。
///
/// 实测（2026-08 月包 0.59GB / 2,801 万行）：`max(trade_time)` 仅 4ms —— parquet 行组统计
/// 直接给出，不扫全表。失败返回 Err（调用侧退化为日历近似且**不给绿灯**）。
fn archive_pack_last_day(ym: &str) -> Result<String, String> {
    let p = format!("{}/1min/{ym}/data.parquet", crate::paths::fact_root());
    let conn = Connection::open_in_memory().map_err(|e| e.to_string())?;
    crate::harden(&conn).map_err(|e| e.to_string())?;
    let v: Option<String> = conn
        .query_row(
            &format!("SELECT CAST(max(trade_time) AS VARCHAR) FROM read_parquet('{p}')"),
            [],
            |r| r.get(0),
        )
        .map_err(|e| e.to_string().replace('\n', " "))?;
    let s = v.ok_or_else(|| "月包为空（max(trade_time) 为 NULL）".to_string())?;
    // 用 ts_minutes 验证整串时间戳可解析（顺带把日期部分切出来）
    if ts_minutes(&s).is_none() {
        return Err(format!("max(trade_time) 不是可解析的时间戳: {s}"));
    }
    let day: String = s.chars().take(10).collect();
    if parse_ymd(&day).is_none() {
        return Err(format!("max(trade_time) 日期部分异常: {s}"));
    }
    Ok(day)
}

/// 事实层:fact\1min 最新月目录里的最新日切片(glob 规避 *.parquet,硬约束 2;盘符见 `crate::paths`)
fn sec_fact() -> Section {
    let root = PathBuf::from(crate::paths::fact_root()).join("1min");
    let mut months: Vec<String> = Vec::new();
    if root.is_dir() {
        for e in root.read_dir().into_iter().flatten().flatten() {
            let n = e.file_name().to_string_lossy().to_string();
            let b = n.as_bytes();
            if n.len() == 7
                && b[4] == b'-'
                && n[..4].chars().all(|c| c.is_ascii_digit())
                && n[5..7].chars().all(|c| c.is_ascii_digit())
            {
                months.push(n);
            }
        }
    }
    months.sort();
    months.dedup();
    // 从最新月往前找第一个有内容的月(日文件或 data.parquet 归档)
    for ym in months.iter().rev() {
        let dir = root.join(ym);
        let mut days: Vec<String> = Vec::new();
        if let Ok(rd) = dir.read_dir() {
            for e in rd.flatten() {
                let stem = e
                    .path()
                    .file_stem()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .to_string();
                let b = stem.as_bytes();
                if stem.len() == 10 && b[4] == b'-' && b[7] == b'-' && stem.starts_with(ym.as_str())
                {
                    days.push(stem);
                }
            }
        }
        days.sort();
        if let Some(last) = days.last() {
            return Section {
                name: "fact_1min",
                st: St::Ok,
                latest: last.clone(),
                note: format!("事实层最新日切片(月 {ym},{} 个日文件)", days.len()),
                detail: json!({"month": ym, "day_files": days.len(), "latest_day": last}),
            };
        }
        if dir.join("data.parquet").exists() {
            // 🔴 归档月也必须给出**可用的基准日**（2026-10-02 全项目审查 A5 修的真 bug）。
            //
            // 原先 `latest` 写成 `"{ym} (归档)"` —— 长度不是 10 ⇒ 调用侧
            // `if fact.latest.len() == 10 && fact.st == St::Ok` 判否 ⇒ `basis_fact = None`
            // ⇒ `cmp_status(None, ..)` **恒 Ok** ⇒ 下游（业务层 / 指标库 / 备份锚点）
            // **全部假绿灯**：明明业务层落后整月，status 也报一切正常。
            //
            // 触发窗口 = **月末归档完成 → 次月首日切片落地**之间，正是最该盯的时段
            // （归档当月已删日文件、新月份还没数据）。2026-10-01 实测月度归档 2589 天
            // → 当时 status 的 `fact_1min` 正是 `2026-09 (归档)`。
            //
            // 🔴 但 A5 的修法本身又留了一个坑（**MDT-04**，2026-10-03 全项目 review）：
            // 基准取的是**日历末日** —— 2026-10 归档后基准 = `2026-10-31`（**周六**），
            // 而该月最后一个交易日是 10-30 ⇒ 11-01 归档完 2026-10，biz/index 两节齐报
            // stale、status 退 1 —— **假 FAIL**（月末落在周末/假期必现）。
            //
            // 现取**该月库内实际最大交易日**：直接读归档月包 `data.parquet` 的
            // `max(trade_time)`（只读；实测 2026-08 月包 0.59GB/2801 万行取 max 仅 4ms，
            // 走行组统计）—— 拿到的就是"事实层真正有的最后一天"，既不会假 FAIL（周末），
            // 也不会假 OK（假期后整周都算落后）。
            // 月包读不到时不退回日历末日（那两头的错都会犯），而是判 Missing + 退 1
            // （fail-closed），人读视图里写清原因。
            let cal_last = cal_last_day(ym);
            let pack = archive_pack_last_day(ym);
            let basis = archive_basis(ym, &cal_last, pack.as_deref().ok(), &today_utc());
            if basis.source == "archive_max_trade_time" {
                return Section {
                    name: "fact_1min",
                    st: St::Ok,
                    latest: basis.day.clone(),
                    note: basis.note.clone(),
                    detail: json!({"month": ym, "archived": true, "basis_from_archive": true,
                                   "basis_day": basis.day, "basis_source": basis.source,
                                   "archive_month_in_progress": basis.month_in_progress}),
                };
            }
            let why = pack.as_ref().err().cloned().unwrap_or_default();
            return Section {
                name: "fact_1min",
                st: St::Missing,
                latest: String::new(),
                note: format!("{}（月包读取失败：{why}）", basis.note),
                detail: json!({"month": ym, "archived": true, "basis_from_archive": true,
                               "basis_source": basis.source, "archive_pack_read_ok": false}),
            };
        }
    }
    Section {
        name: "fact_1min",
        st: St::Missing,
        latest: String::new(),
        note: "事实层目录缺失或无月数据".into(),
        detail: json!(null),
    }
}

/// 业务库 import_log(freq 固定):[日数, 最新日, 最新日 rows]
fn log_stat(conn: &Connection, freq: &str) -> Result<(i64, Option<String>, i64), duckdb::Error> {
    let (days, mx): (i64, Option<String>) = conn.query_row(
        "SELECT COUNT(*), CAST(MAX(trade_date) AS VARCHAR) FROM import_log WHERE freq=?",
        [freq],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?;
    let rows = match &mx {
        Some(d) => conn.query_row(
            "SELECT COALESCE(rows,0) FROM import_log WHERE freq=? AND trade_date=CAST(? AS DATE)",
            [freq, d],
            |r| r.get(0),
        )?,
        None => 0,
    };
    Ok((days, mx, rows))
}

fn cmp_status(latest: &str, basis: Option<&str>) -> (St, String) {
    match basis {
        Some(b) if !latest.is_empty() && latest < b => (St::Stale, format!("落后基准 {b}")),
        _ => (St::Ok, String::new()),
    }
}
/// 中段缺日对账(2026-09-26 审查 P0-4):此前 status 只比 MAX(trade_date),
/// "事实层有而 import_log 缺"的历史中段缺口(重拉已入库日,2026-09-21 实锤)完全不可见。
/// 口径:最近 months_back 个月的日文件(归档月有 archive 校验兜底,不扫) vs import_log。
fn fact_missing_days(conn: &Connection, months_back: usize) -> Result<Vec<String>, duckdb::Error> {
    let root = PathBuf::from(crate::paths::fact_root()).join("1min");
    let mut months: Vec<String> = Vec::new();
    if let Ok(rd) = root.read_dir() {
        for e in rd.flatten() {
            let n = e.file_name().to_string_lossy().to_string();
            let b = n.as_bytes();
            if n.len() == 7
                && b[4] == b'-'
                && n[..4].chars().all(|c| c.is_ascii_digit())
                && n[5..7].chars().all(|c| c.is_ascii_digit())
            {
                months.push(n);
            }
        }
    }
    months.sort();
    let recent: Vec<String> = months.iter().rev().take(months_back).cloned().collect();
    let mut fact_days: Vec<String> = Vec::new();
    for ym in &recent {
        let dir = root.join(ym);
        if dir.join("data.parquet").exists() {
            continue; // 归档月:月包行数已过 archive-month 校验,不参与文件级对账
        }
        if let Ok(rd) = dir.read_dir() {
            for e in rd.flatten() {
                let stem = e
                    .path()
                    .file_stem()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .to_string();
                let b = stem.as_bytes();
                if stem.len() == 10 && b[4] == b'-' && b[7] == b'-' && stem.starts_with(ym.as_str())
                {
                    fact_days.push(stem);
                }
            }
        }
    }
    if fact_days.is_empty() {
        return Ok(Vec::new());
    }
    let lo_date = format!("{}-01", recent.iter().min().cloned().unwrap_or_default());
    let mut logged: Vec<String> = Vec::new();
    {
        let mut stmt = conn.prepare(
            "SELECT CAST(trade_date AS VARCHAR) FROM import_log \
             WHERE freq='1min' AND trade_date >= CAST(? AS DATE)",
        )?;
        let rows = stmt.query_map([&lo_date], |r| r.get::<_, String>(0))?;
        for r in rows {
            logged.push(r?);
        }
    }
    fact_days.retain(|d| !logged.contains(d));
    Ok(fact_days)
}

/// 业务层:DuckLake(catalog=SQLite,数据=parquet)import_log(1min)
fn sec_biz(basis_fact: Option<&str>) -> Section {
    let name = "biz_1min";
    // 🔴 DEF-20261026-31（2026-10-27）：这里原本是**硬编码 ATTACH**（`E:/A-data/ducklake/catalog.db`）
    // ⇒ `ADATA_LAKE_ROOT` 对 biz 不生效；而其它节走 `lake_ro_open` 已经生效 ⇒
    // 只有这一节"看起来还行"，是最难发现的**半同构**。改用运行期规格：
    // 未设变量时 `rebase_root` 原样返回 ⇒ 与改前逐位相同。
    let spec = match crate::lake_spec_rt("biz") {
        Ok(s) => s,
        Err(e) => {
            return Section {
                name,
                st: St::Missing,
                latest: String::new(),
                note: format!("biz 库不可用（{e}）"),
                detail: serde_json::json!({"error": e.to_string()}),
            };
        }
    };
    let conn = match (|| -> Result<Connection, duckdb::Error> {
        let c = Connection::open_in_memory()?;
        c.execute("SET autoinstall_known_extensions = false", [])?;
        c.execute("SET autoload_known_extensions = false", [])?;
        c.execute("LOAD ducklake", [])?;
        c.execute("LOAD sqlite", [])?;
        c.execute(
            &format!(
                "ATTACH '{}' AS dkl (DATA_PATH '{}', READ_ONLY)",
                spec.catalog, spec.data
            ),
            [],
        )?;
        c.execute("USE dkl", [])?;
        Ok(c)
    })() {
        Ok(c) => c,
        Err(e) if is_lock_err(&e) => {
            return Section {
                name,
                st: St::Busy,
                latest: String::new(),
                note: "业务库被占用(日更写入中?)".into(),
                detail: json!(null),
            };
        }
        Err(e) if is_missing_err(&e) => {
            return Section {
                name,
                st: St::Missing,
                latest: String::new(),
                note: "业务库文件不存在".into(),
                detail: json!(null),
            };
        }
        Err(e) => {
            return Section {
                name,
                st: St::Unknown,
                latest: String::new(),
                note: format!("打开失败: {e}"),
                detail: json!(null),
            };
        }
    };
    let (days, mx, rows) = match log_stat(&conn, "1min") {
        Ok(v) => v,
        Err(e) => {
            return Section {
                name,
                st: St::Unknown,
                latest: String::new(),
                note: format!("查询失败: {e}"),
                detail: json!(null),
            };
        }
    };
    let latest = mx.unwrap_or_default();
    let (mut st, mut note) = if latest.is_empty() {
        (St::Missing, "import_log 无 1min 记录".to_string())
    } else {
        let (s, n) = cmp_status(&latest, basis_fact);
        (
            s,
            if n.is_empty() {
                format!("import_log 1min:{days} 日,最新日 {rows} 行")
            } else {
                n
            },
        )
    };
    let mut missing_days: Vec<String> = Vec::new();
    if !latest.is_empty() {
        // 🔴 DEF-20261026-35（2026-10-27）：**故意保留"最近 2 个月"**。
        //
        // 试过改成全历史（`usize::MAX`），实测 **status 从秒级变成 29.5s**（215 个月目录 /
        // 4300+ 目录项，在 D 盘上逐月 `read_dir` 并不便宜）—— 而 `status` 是秒级面板，
        // 被多个计划任务与门禁频繁调用，29s 不可接受（先把看门的人逼走，比看不见更糟）。
        //
        // ⇒ 口径分工：**status 只看近 2 个月**（够它回答"最近有没有断"）；
        //   **全历史缺口由门禁域「待处理日全集」判**（`scripts\v2\质检\待处理日全集.py`，
        //   与 `build-biz --auto` 的 P 集合同源，同一个判据只写一份）。
        //   归档月仍跳过（有 `data.parquet` 时没有日文件可比 —— 已知限制，见单 §5）。
        missing_days = fact_missing_days(&conn, 2).unwrap_or_default();
    }
    if !missing_days.is_empty() {
        st = St::Stale;
        note.push_str(&format!(
            ";事实层有而业务层缺 {} 日:{}(build-biz --auto 可自愈)",
            missing_days.len(),
            missing_days
                .iter()
                .take(5)
                .cloned()
                .collect::<Vec<_>>()
                .join(",")
        ));
    }
    Section {
        name,
        st,
        latest: latest.clone(),
        note,
        detail: json!({"days": days, "latest_day": latest, "latest_rows": rows,
                       "missing_days": missing_days}),
    }
}

/// 指标库:ducklake_ind（2026-09-29 由 indicators.duckdb 迁入）ind_log 逐 freq(基准=业务层 1min 最新日)
fn sec_ind(basis_biz: Option<&str>) -> Section {
    let name = "indicators";
    let conn = match crate::lake_ro_open("ind", "ind") {
        Ok(c) => c,
        Err(e) => {
            let msg = e.to_string();
            let (st, note) = if is_lock_msg(&msg) {
                (St::Busy, "指标库被占用(写入中?)".to_string())
            } else if is_missing_msg(&msg) {
                (St::Missing, format!("指标库(lake)不存在或未迁移: {msg}"))
            } else {
                (St::Unknown, format!("打开失败: {msg}"))
            };
            return Section {
                name,
                st,
                latest: String::new(),
                note,
                detail: json!(null),
            };
        }
    };
    let rows: Vec<(String, i64, Option<String>)> = match conn
        .prepare("SELECT freq, COUNT(*), CAST(MAX(trade_date) AS VARCHAR) FROM ind.ind_log GROUP BY freq ORDER BY freq")
        .and_then(|mut s| {
            s.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
                .map(|it| it.filter_map(|x| x.ok()).collect())
        }) {
        Ok(v) => v,
        Err(e) => {
            return Section {
                name,
                st: St::Unknown,
                latest: String::new(),
                note: format!("查询失败: {e}"),
                detail: json!(null),
            };
        }
    };
    if rows.is_empty() {
        return Section {
            name,
            st: St::Missing,
            latest: String::new(),
            note: "ind_log 无记录".into(),
            detail: json!(null),
        };
    }
    let mut per = serde_json::Map::new();
    let mut latest = String::new();
    let mut note = String::new();
    let mut st = St::Ok;
    for (freq, days, mx) in &rows {
        let d = mx.clone().unwrap_or_default();
        per.insert(freq.clone(), json!({"days": days, "latest_day": d}));
        if !note.is_empty() {
            note.push_str(", ");
        }
        note.push_str(&format!("{freq}={d}({days} 日)"));
        if d.as_str() > latest.as_str() {
            latest = d.clone();
        }
        if let Some(b) = basis_biz
            && !d.is_empty()
            && d.as_str() < b
        {
            st = St::Stale;
            note.push_str(&format!(" ← {freq} 落后业务层 {b}"));
        }
    }
    Section {
        name,
        st,
        latest,
        note,
        detail: Value::Object(
            per.into_iter()
                .fold(serde_json::Map::new(), |mut m, (k, v)| {
                    m.insert(k, v);
                    m
                }),
        ),
    }
}

/// 指数库:ducklake_idx(2026-09-29 由 index.duckdb 迁入)import_log(基准=事实层)
fn sec_index(basis_fact: Option<&str>) -> Section {
    let name = "index_db";
    let conn = match crate::lake_ro_open("idx", "idx") {
        Ok(c) => c,
        Err(e) => {
            let msg = e.to_string();
            let (st, note) = if is_lock_msg(&msg) {
                (St::Busy, "指数库被占用(写入中?)".to_string())
            } else if is_missing_msg(&msg) {
                (St::Missing, format!("指数库(lake)不存在或未迁移: {msg}"))
            } else {
                (St::Unknown, format!("打开失败: {msg}"))
            };
            return Section {
                name,
                st,
                latest: String::new(),
                note,
                detail: json!(null),
            };
        }
    };
    let (days, mx): (i64, Option<String>) = match conn.query_row(
        "SELECT COUNT(*), CAST(MAX(trade_date) AS VARCHAR) FROM idx.import_log",
        [],
        |r| Ok((r.get(0)?, r.get(1)?)),
    ) {
        Ok(v) => v,
        Err(e) => {
            return Section {
                name,
                st: St::Unknown,
                latest: String::new(),
                note: format!("查询失败: {e}"),
                detail: json!(null),
            };
        }
    };
    let n_idx: i64 = conn
        .query_row("SELECT COUNT(*) FROM idx.index_universe", [], |r| r.get(0))
        .unwrap_or(0);
    let latest = mx.unwrap_or_default();
    let (st, note) = if latest.is_empty() {
        (St::Missing, "import_log 无记录".to_string())
    } else {
        let (s, n) = cmp_status(&latest, basis_fact);
        (
            s,
            if n.is_empty() {
                format!("指数日线:{n_idx} 只,{days} 日")
            } else {
                n
            },
        )
    };
    Section {
        name,
        st,
        latest: latest.clone(),
        note,
        detail: json!({"indices": n_idx, "days": days, "latest_day": latest}),
    }
}

/// 财务库:ducklake_fin(2026-09-29 由 financial.duckdb 迁入;fin_import_log 状态计数 + src_gpcw 最新期)
fn sec_finance() -> Section {
    let name = "finance";
    let conn = match crate::lake_ro_open("fin", "fin2") {
        Ok(c) => c,
        Err(e) => {
            let msg = e.to_string();
            let (st, note) = if is_lock_msg(&msg) {
                (St::Busy, "财务库被占用(写入中?)".to_string())
            } else if is_missing_msg(&msg) {
                (St::Missing, format!("财务库(lake)不存在或未迁移: {msg}"))
            } else {
                (St::Unknown, format!("打开失败: {msg}"))
            };
            return Section {
                name,
                st,
                latest: String::new(),
                note,
                detail: json!(null),
            };
        }
    };
    let mut status_cnt = serde_json::Map::new();
    let mut status_txt = String::new();
    let mut fail_n = 0i64;
    if let Ok(rows) = conn
        .prepare("SELECT status, COUNT(*) FROM fin2.fin_import_log GROUP BY status ORDER BY status")
        .and_then(|mut s| {
            s.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?)))
                .map(|it| it.filter_map(|x| x.ok()).collect::<Vec<_>>())
        })
    {
        for (k, v) in rows {
            if k == "fail" {
                fail_n = v;
            }
            if !status_txt.is_empty() {
                status_txt.push(' ');
            }
            status_txt.push_str(&format!("{k}={v}"));
            status_cnt.insert(k, json!(v));
        }
    }
    let period: Option<i64> = conn
        .query_row(
            "SELECT CAST(MAX(report_date) AS BIGINT) FROM fin2.src_gpcw",
            [],
            |r| r.get(0),
        )
        .ok();
    let latest = period.map(|p| p.to_string()).unwrap_or_default();
    let (st, note) = if fail_n > 0 {
        (
            St::Stale,
            format!("src_gpcw 最新期 {latest};fin_import_log 有 {fail_n} 个 fail 待补漏"),
        )
    } else {
        (
            St::Ok,
            format!("src_gpcw 最新期 {latest};导入状态 {status_txt}"),
        )
    };
    Section {
        name,
        st,
        latest,
        note,
        detail: json!({"latest_period": period, "import_status": status_cnt}),
    }
}

// ---------------- 加密逐标的覆盖（CD-CR-04） ----------------

/// 覆盖判据的「同批次」容差（小时）—— 与 Python 侧 `加密质检.py::COVER_TOL_H` **同值同义**。
///
/// 取值理由（实测）：日更一天一步（步长 24h），而**同一批次内**不同标的的最后 ts 散布远小于
/// 6h —— 1h 档实测 322 只停在 07:00、185 只停在 08:00（单次日更跨过了整点边界），
/// 1m 档实测 00:02~00:05（散布 3 分钟）。取 6h：远大于批内散布（不误报"同批次抖动"），
/// 又远小于一个更新周期（26h）⇒「整批都没被覆盖」必报。
pub(crate) const COVER_TOL_H: f64 = 6.0;
/// 落后占比超过它即 WARN（与 Python 侧 `COVER_WARN_FRAC` 同值）。
/// **不判 FAIL**：加密日更缺省只覆盖少数标的属**已知设计**，判 FAIL 会让门禁恒红 ——
/// 长期误报会训练人忽略告警（AGENTS.md 里加密 status 的 2h/3h 阈值就是反例）。
pub(crate) const COVER_WARN_FRAC: f64 = 0.5;

/// 加密的**更新节奏**（小时）—— 与 `crypto.rs::DEFAULT_CADENCE_H` **同值**（26h = 每日一步 + 2h 余量）。
///
/// 🆕 2026-10-28（P6，技术债 19）：本节原先用裸字面量 `26.0` 判 stale，且判的是**最大滞后**
/// （全库 `max(ts)` 距基准）⇒ 一只领先标的就能把整节刷成 ok（实测 1m 只 8/528 新鲜）。
/// 现在判**逐标的中位落后**，阈值走这个常量（一处定义，`crypto status` 与本节不各写一个数）。
pub(crate) const CRYPTO_CADENCE_H: f64 = 26.0;

/// 各档 bar 的**覆盖时长**（小时）—— 即 `[ts, ts + span)` 这根 bar 管多长时间。
///
/// 🔴 **`ts` 是全档的「区间开始（开盘）」标记，不是结束标记** —— 2026-11-06 实测，
/// 方法与证据（对账脚本 `工作区\status水位修正_20261106\_verify_ts_semantics.py`）：
/// 用 1m 聚合出真实区间，与高档位单根 bar 的 O/H/L/C/V **逐值比对**（crypto.kline / BTCUSDT）：
///   · `1h ts=2026-11-05 23:00` open=75685.0 close=76050.1 vol=15233.81
///     == 1m `[23:00,24:00)` 首开/末收/量与**全等**；而 `[22:00,23:00)` 是 75825.6/75685.0/6745.579；
///   · `4h ts=20:00` == 1m `[20:00,24:00)`；`8h ts=16:00` == 1m `[16:00,24:00)`；
///   · `1d ts=2026-11-05 00:00` open=80466.4 close=76050.1 vol=267547.773
///     == 1m `[11-05 00:00, 11-06 00:00)`（**不是** `[11-04,11-05)`，那组是 77441.6/80466.5/250597.48）；
///   · `1m/5m/15m/30m` 同理（`1m ts=23:59` 覆盖 23:59~24:00）。
///
/// ⚠️ 这张表是**语义事实**，不是"阈值"：改动前先按上面方法对账。
pub(crate) fn bar_span_hours(freq: &str) -> Option<f64> {
    Some(match freq {
        "1m" => 1.0 / 60.0,
        "5m" => 5.0 / 60.0,
        "15m" => 0.25,
        "30m" => 0.5,
        "1h" => 1.0,
        "4h" => 4.0,
        "8h" => 8.0,
        "1d" => 24.0,
        _ => return None, // 未知档 ⇒ 不猜，按旧口径（不加修正）
    })
}

/// 水位落后的**覆盖时长修正**（小时）：判据问的是"这批数据**覆盖到哪一刻**"，
/// 故落后该从 `ts + span`（覆盖结束）起算，而不是从 `ts`（开盘）。
///
/// 🔴 **为什么必须修 1d**（2026-11-06，老板实测："crypto 从没有 ok 过"）：
///   日线的 `ts` 是**当日 00:00**，而判据原先用 `now - ts` ⇒ 一天里的任何时刻
///   `now - ts` 都落在 **24~32h**，超过 26h 节奏 ⇒ **结构上永远判 stale**。
///   实测那一轮：`now = 2026-11-06 02:29`、1d 最新 `2026-11-05 00:00`
///   ⇒ 旧口径 26.5h（stale），真值 = `now - 2026-11-06 00:00` = **2.5h**（新鲜）。
///   **这不是数据落后，是口径 bug** —— 数据本身完全新鲜（522/529 只齐 11-05）。
///
/// ⚠️ **对「8h 及以上」（span ≥ 8h）应用**，日内档位（1m~4h）按旧口径不动 ——
///   ① 相对量级：26h 节奏下，1m/5m/15m/30m/1h 的偏移 ≤1h = 节奏的 4%，改不动判红/判绿；
///      而 1d 的 24h = 92%（判据分辨的是"天"，不是"分钟"）；
///   ② 影响面：1m/1h 的现读数被下游与文档引用，无判据收益的改动只会污染对拍
///      （本次验收硬要求 S2：1m/1h 逐值不变）。
///
/// 🔴 **2026-11-23（WAIT-20261119-04，8h 补进修正集）**：旧口径只修 ≥24h ⇒ `8h` 档
///   按 `ts` 起算，而它的 `ts` 是**桶起点**（实测 UTC 0/8/16），日更按 UTC 昨天收口后
///   库里最新 8h 桶 = 昨天 16:00（覆盖到**今天 00:00**）⇒ `now - ts` 结构性落在
///   24~32h，越过 26h 节奏 ⇒ `kline:8h` **永远 stale**（实测 2026-11-22 18:55：
///   中位落后 26.9h / 判 stale / rc=1；同一时刻 C7 的 8h 口径是 16h 容差、判正常）。
///   ⇒ 与 1d 同构：从**覆盖结束**（`ts+8h`）起算，修后同一命令中位落后 18.9h ⇒ ok。
///   `4h` 仍留旧口径（登记残差，最多少报 4h）—— 本轮只按派单修 8h，别顺手改 4h
///   （那会再动一档对外读数，属另一个口径决定）。
pub(crate) fn lag_cover_correction_hours(freq: &str) -> f64 {
    match bar_span_hours(freq) {
        Some(s) if s >= 8.0 => s,
        _ => 0.0,
    }
}

/// 自 1970-01-01 的分钟数 → "YYYY-MM-DD HH:MM:SS"。
/// `pub(crate)`：`crypto status` 的逐标的水位（`crypto.rs::symbol_watermark`）共用一份格式化
/// —— 两处各写一遍必然漂移（时间戳口径是全项目最喜欢分叉的地方）。
pub(crate) fn fmt_ts_minutes(m: i64) -> String {
    let (y, mo, d) = crate::ind::civil_from_days(m.div_euclid(1440));
    let sod = m.rem_euclid(1440);
    format!("{y:04}-{mo:02}-{d:02} {:02}:{:02}:00", sod / 60, sod % 60)
}

/// 逐标的覆盖（2026-10-03 全项目 review **CD-CR-04**；纯函数 —— 离线可判定）。
///
/// 与 Python 侧 `加密质检.py::symbol_coverage`（C7）**同口径、同字段名**，便于两域对齐：
///   · `level`（水位）= 该 freq 的 `max(逐标的最后 ts)`；
///   · `fresh` = 最后 ts 距水位 ≤ `tol` 的标的数；`lagging` = n − fresh；
///   · `lag_frac = lagging / n`（n = 该 freq **有数据**的标的数）；
///   · `total` = **全库标的数**（分母与 n 分开，才能显示"只有 21 只有 1m 数据"这种覆盖事实）；
///   · `lag_frac > 0.5` ⇒ WARN（事实照打），否则 PASS；无数据 ⇒ SKIP。
///
/// 🔴 2026-11-06 补：**落后从「覆盖结束」起算**（`ts + span`，见 [`lag_cover_correction_hours`]）。
/// 原先一律 `now - ts`，而 `ts` 是**开盘**标记（实测）⇒ 1d 的 `now - ts` 恒在 24~32h，
/// 结构上永远 > 26h 节奏 ⇒ `status` 的加密节恒 stale（老板：「crypto 从没有 ok 过」）。
/// 现只对 8h 及以上档位加覆盖时长；1m/1h 等日内档读数**逐值不变**。
///
/// 🔴 为什么需要：水位判据原先只看**全库 `max(ts)`** ⇒ 实测 528 只里只有 **21 只**有 10-03
/// 数据、其余 **507 只 1h/1d 停在 10-02 07~08:00**，而 status 报 stale=0
/// （`crypto status` / 加密质检 C7 同病）。缺省日更只覆盖少数标的**是设计**，
/// 但「只有 21/528 在更新」这个**事实**必须可见 —— 故本节只报事实、不据此判 FAIL。
/// ⚠️ 水位刻意**不用"计数众数"**：实测 1h 众数是 `10-02 07:00`（322 只），而 185 只停在
/// `08:00`（比众数**新**）⇒ 按众数判"落后"恒为 0，判据恒绿 = **假判据**。
pub(crate) struct SymbolCoverage {
    /// 人读一句话（与 Python 侧 detail 同形，带 [freq] 前缀）
    pub detail: String,
    /// PASS | WARN | SKIP（与 Python 侧同值）
    pub verdict: &'static str,
    pub total: i64,
    pub n: i64,
    pub fresh: i64,
    pub lagging: i64,
    pub lag_frac: f64,
    pub tol_hours: f64,
    pub level: String,
    pub newest: String,
    pub oldest: String,
    /// 水位距"现在"多久（小时）—— 只作人读信息，**不参与判据**（Python 侧无此字段）
    pub watermark_age_hours: Option<f64>,
    /// 🆕 2026-10-28（P6，技术债 19）：**逐标的**落后小时的中位数 / p90（相对"现在"）。
    ///
    /// 为什么要这对数：`fresh` 是"距**水位**≤6h 的标的数"（同批次齐整度），它答的是
    /// "这批是不是一起写的"，**不是**"这一层现在新不新"。实测 2026-10-28：1m 的 `fresh`
    /// = 8/528，但全库 `max(ts)` 距现在只有 12.3h ⇒ 只看水位/最大滞后会报"还行"。
    /// 中位落后才是"典型那只标的落后多少天"，也是 `crypto status` 现在的判据。
    pub median_lag_hours: Option<f64>,
    pub p90_lag_hours: Option<f64>,
    /// 距**现在** ≤cadence 的标的数（真·新鲜度；cadence 由调用方给，本节取 26h）
    pub fresh_now: i64,
}

pub(crate) fn symbol_coverage(
    last_ts: &[String],
    freq: &str,
    total: i64,
    now: &str,
) -> SymbolCoverage {
    let tol_h = COVER_TOL_H;
    let mut mins: Vec<i64> = last_ts.iter().filter_map(|s| ts_minutes(s)).collect();
    mins.sort_unstable();
    let n = mins.len() as i64;
    let tot = if total > 0 { total } else { n };
    if mins.is_empty() {
        return SymbolCoverage {
            detail: format!("[{freq}] 覆盖 0/{tot} 只（该 freq 无数据）"),
            verdict: "SKIP",
            total: tot,
            n: 0,
            fresh: 0,
            lagging: 0,
            lag_frac: 0.0,
            tol_hours: tol_h,
            level: String::new(),
            newest: String::new(),
            oldest: String::new(),
            watermark_age_hours: None,
            median_lag_hours: None,
            p90_lag_hours: None,
            fresh_now: 0,
        };
    }
    let level_m = *mins.last().unwrap_or(&0);
    let tol_min = (tol_h * 60.0) as i64;
    let fresh = mins.iter().filter(|m| level_m - **m <= tol_min).count() as i64;
    let lagging = n - fresh;
    let frac = lagging as f64 / n as f64;
    let verdict = if frac > COVER_WARN_FRAC {
        "WARN"
    } else {
        "PASS"
    };
    let level = fmt_ts_minutes(level_m);
    // 🆕 2026-11-06（8h 于 2026-11-23 补入）：8h 及以上档位的落后**从「覆盖结束」起算**（`ts + span`，见
    // `lag_cover_correction_hours`）；日内档位 corr = 0 ⇒ 与改前**逐值相同**。
    let corr_min = (lag_cover_correction_hours(freq) * 60.0) as i64;
    let basis = if corr_min > 0 {
        format!(
            "（覆盖至 {}；落后按**覆盖结束**起算）",
            fmt_ts_minutes(level_m + corr_min)
        )
    } else {
        String::new()
    };
    // 🆕 逐标的落后小时（相对"现在"；`now` 解析不出来 ⇒ 三项留空，**不假装算过**）
    let (median_lag_hours, p90_lag_hours, fresh_now) = match ts_minutes(now) {
        Some(nm) => {
            let mut lags: Vec<f64> = mins
                .iter()
                .map(|m| (nm - m - corr_min) as f64 / 60.0)
                .collect();
            lags.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
            let q = |p: f64| -> Option<f64> {
                let idx = ((p * n as f64).ceil() as usize).clamp(1, n as usize);
                Some(lags[idx - 1])
            };
            let fresh_now = lags.iter().filter(|h| **h <= CRYPTO_CADENCE_H).count() as i64;
            (q(0.50), q(0.90), fresh_now)
        }
        None => (None, None, 0),
    };
    SymbolCoverage {
        detail: format!(
            "[{freq}] 覆盖 {fresh}/{tot} 只（有数据 {n}/{tot} 只；水位 {level}{basis}；\
             落后 >{tol_h}h 的 {lagging} 只 = {:.1}%；中位落后 {}）",
            frac * 100.0,
            match median_lag_hours {
                Some(h) => format!("{h:.1}h"),
                None => "不可算".to_string(),
            }
        ),
        verdict,
        total: tot,
        n,
        fresh,
        lagging,
        lag_frac: frac,
        tol_hours: tol_h,
        level,
        newest: fmt_ts_minutes(level_m),
        oldest: fmt_ts_minutes(mins[0]),
        // 同上：1d 的"水位距今多久"也按覆盖结束算，否则同一份 JSON 里会出现
        // `median_lag_hours=2.5` 与 `coverage_watermark_age_hours=26.5` 互相打脸。
        watermark_age_hours: ts_minutes(now).map(|nm| (nm - level_m - corr_min) as f64 / 60.0),
        median_lag_hours,
        p90_lag_hours,
        fresh_now,
    }
}

/// 逐 freq 的逐标的最后 ts（只读；覆盖判据的输入）。
/// 实测耗时（528 只）：1h 0.10s / 1d 0.08s / 1m 0.05s。
fn per_symbol_last_ts(conn: &Connection, freq: &str) -> Result<Vec<String>, String> {
    let mut stmt = conn
        .prepare(&format!(
            "SELECT CAST(max(ts) AS VARCHAR) FROM kline WHERE freq='{freq}' GROUP BY symbol"
        ))
        .map_err(|e| short(&e.to_string()))?;
    let it = stmt
        .query_map([], |r| r.get::<_, Option<String>>(0))
        .map_err(|e| short(&e.to_string()))?;
    let mut v = Vec::new();
    for x in it {
        if let Some(s) = x.map_err(|e| short(&e.to_string()))? {
            v.push(s);
        }
    }
    Ok(v)
}

/// 加密域（2026-10-02 新增，第 8 节）：`ducklake_crypto` 各表水位。
///
/// ⚠️ **本节的判定结果不计入 status 的 stale/missing**（与 `finance` 同待遇：
/// 「独立节奏，只报不判」）。理由：加密 7×24、与 A 股交易日历**正交**，
/// 且它的日更由 `scripts\v2\落地\加密日更.py` 独立驱动 ——
/// 若把它计入判据，加密数据没更新会让**整条 A 股日更链路**的 `status` 退出 1，
/// 两个域的故障域就串了。本节只把"加密那边什么样"如实摆出来，决策留给调用方。
fn sec_crypto() -> Section {
    let name = "crypto";
    let conn = match crate::lake_ro_open("crypto", "crypto") {
        Ok(c) => c,
        Err(e) => {
            return Section {
                name,
                st: St::Missing,
                latest: String::new(),
                note: format!("crypto 库不可用（{}）", short(&e.to_string())),
                detail: json!(null),
            };
        }
    };
    let _ = conn.execute("USE crypto", []);
    let tables: [(&str, &str); 4] = [
        ("funding", "funding_time"),
        ("open_interest", "ts"),
        ("long_short", "ts"),
        ("taker_ratio", "ts"),
    ];
    let mut det = serde_json::Map::new();
    let mut latest_all: Option<String> = None;
    let mut worst_lag = 0.0f64;
    let mut total = 0i64;
    // 全库标的数 = 覆盖判据的分母（与"该 freq 有数据的标的数"分开 —— CD-CR-04）
    let n_sym_all: i64 = conn
        .query_row("SELECT count(DISTINCT symbol) FROM kline", [], |r| r.get(0))
        .unwrap_or(0);
    let now_ts = now_utc_str();
    let mut cov_txt: Vec<String> = Vec::new();
    // 🆕 2026-10-28：逐标的水位读数（判据依据 + 人读首句），(freq, 中位落后, p90, 新鲜/总)
    let mut wm_txt: Vec<String> = Vec::new();
    let mut worst_median: Option<f64> = None;
    // 🔴 **kline 逐 freq 报**（2026-10-02 交付评估 B3）：原先只报一行、取**全 freq** 的
    // `max(ts)` ⇒ 1h 停更（实测停在建库日、700+ 天）时 1d 的当日 bar 仍在推进，
    // 这一节照报 ok —— 而 `bars="crypto:1h"` 正是技能推荐的默认回测粒度。
    // 基准取 **1m**（日更主力，最能代表"日更跑没跑"）。
    for f in ["1m", "1h", "1d"] {
        let n: i64 = conn
            .query_row(
                &format!("SELECT count(*) FROM kline WHERE freq='{f}'"),
                [],
                |r| r.get(0),
            )
            .unwrap_or(0);
        let latest: Option<String> = conn
            .query_row(
                &format!("SELECT CAST(max(ts) AS VARCHAR) FROM kline WHERE freq='{f}'"),
                [],
                |r| r.get(0),
            )
            .ok()
            .flatten();
        total += n;
        // 🔴 逐标的覆盖（CD-CR-04）：全库 `max(ts)` 看不见"只有 21/528 只在更新"。
        // 与 Python 侧 C7 同口径（容差 6h / WARN 阈值 0.5）—— 字段名见 SymbolCoverage。
        let mut obj = json!({"rows": n, "latest": latest});
        match per_symbol_last_ts(&conn, f) {
            Ok(per) => {
                let cov = symbol_coverage(&per, f, n_sym_all, &now_ts);
                obj["symbols_total"] = json!(cov.total);
                obj["symbols_with_data"] = json!(cov.n);
                obj["symbols_fresh"] = json!(cov.fresh);
                obj["symbols_lagging"] = json!(cov.lagging);
                obj["lag_frac"] = json!(cov.lag_frac);
                obj["coverage"] = json!(cov.verdict);
                obj["coverage_tolerance_hours"] = json!(cov.tol_hours);
                obj["coverage_level"] = json!(cov.level);
                obj["symbols_newest"] = json!(cov.newest);
                obj["symbols_oldest"] = json!(cov.oldest);
                obj["coverage_watermark_age_hours"] = json!(cov.watermark_age_hours);
                // 🆕 2026-10-28（P6）：逐标的分位落后 —— "典型那只标的落后多少天"，
                // 这才是水位；`coverage_watermark_age_hours` 是"最新那只有多新"（会骗人）。
                obj["median_lag_hours"] = json!(cov.median_lag_hours);
                obj["p90_lag_hours"] = json!(cov.p90_lag_hours);
                obj["symbols_fresh_now"] = json!(cov.fresh_now);
                obj["fresh_now_cadence_hours"] = json!(CRYPTO_CADENCE_H);
                // 与 Python 侧 C7 报告行同形的整句（人读视图用紧凑版，机器侧不丢信息）
                obj["coverage_detail"] = json!(cov.detail);
                cov_txt.push(format!(
                    "{f} {}/{}（{}）",
                    cov.fresh, cov.total, cov.verdict
                ));
                wm_txt.push(match cov.median_lag_hours {
                    Some(h) => format!("{f} {h:.0}h（新鲜 {}/{}）", cov.fresh, cov.total),
                    None => format!("{f} 不可算"),
                });
                if let Some(h) = cov.median_lag_hours {
                    worst_median = Some(worst_median.map_or(h, |w: f64| w.max(h)));
                }
            }
            Err(e) => {
                obj["coverage"] = json!("unavailable");
                obj["coverage_error"] = json!(e);
                cov_txt.push(format!("{f} 不可用"));
            }
        }
        det.insert(format!("kline:{f}"), obj);
        if f == "1m"
            && let Some(l) = &latest
        {
            latest_all = Some(l.clone());
        }
    }
    for (tab, tcol) in tables {
        let n: i64 = conn
            .query_row(&format!("SELECT count(*) FROM {tab}"), [], |r| r.get(0))
            .unwrap_or(0);
        let latest: Option<String> = conn
            .query_row(
                &format!("SELECT CAST(max({tcol}) AS VARCHAR) FROM {tab}"),
                [],
                |r| r.get(0),
            )
            .ok()
            .flatten();
        // 相对"库内 K 线最新时刻"而不是"现在"—— 与 status 的既有基准口径一致
        // （基准=链条起点，不用"今天"；非交易时段用 now 会误报）
        total += n;
        det.insert(tab.to_string(), json!({"rows": n, "latest": latest}));
    }
    if let Some(base) = &latest_all {
        // kline 各 freq 相对 1m 的滞后（B3）：1h/1d 停更时这一条会把它顶出来
        for f in ["1h", "1d"] {
            let lag: Option<f64> = conn
                .query_row(
                    &format!(
                        "SELECT date_diff('minute', max(ts), CAST(? AS TIMESTAMP)) / 60.0 \
                         FROM kline WHERE freq='{f}'"
                    ),
                    [base],
                    |r| r.get(0),
                )
                .ok()
                .flatten();
            if let Some(h) = lag {
                // 🆕 2026-11-06（8h 于 11-23 补入）：同样减掉该档的覆盖时长（8h 及以上），否则 1d 永远带一个
                // 恒定的 +24h 偏移（改前实测 23.98h = `1m 23:59` − `1d 00:00`，纯噪声）。
                // `.max(0.0)`：同一批写的一整天，1d 的**覆盖结束**本就可能落在 1m 水位之后。
                worst_lag = worst_lag.max((h - lag_cover_correction_hours(f)).max(0.0));
            }
        }
        for (tab, tcol) in tables {
            let lag: Option<f64> = conn
                .query_row(
                    &format!(
                        "SELECT date_diff('minute', max({tcol}), CAST(? AS TIMESTAMP)) / 60.0 \
                         FROM {tab}"
                    ),
                    [base],
                    |r| r.get(0),
                )
                .ok()
                .flatten();
            if let Some(h) = lag {
                // ⚠️ 不要按"数据自身粒度"给各表调阈值（2026-10-02 修正）：整条加密链由
                // **同一次日更**写入，各表与 kline 的滞后本就该一致。此前对 funding 减 8h
                // （理由"它每 8h 才结算一次"）是**把"数据产生节奏"错当成"我们拉取它的节奏"**
                // —— 日更一跑，funding 和 kline 一起刷新，没有谁该落后 8 小时。
                worst_lag = worst_lag.max(h);
            }
        }
    }
    let (st, note) = match &latest_all {
        None => (
            St::Missing,
            "kline 为空 —— 尚未落地（跑 scripts/v2/落地/加密日更.py）".to_string(),
        ),
        Some(l) => {
            // 🔴 判据换成**逐标的中位落后**（2026-10-28，P6 / 技术债 19）：
            //    旧口径 = 最大滞后（全库 max(ts) 距 1m 水位）> 26h ⇒ stale。实测这天：
            //    `max(ts)` 只落后 12.3h ⇒ 整节 ok，而 528 只里只有 **8 只**在 6h 内新鲜、
            //    1m 70% 停在 10-23、1h 84% 停在 10-18~10-20。
            //    ⇒ "最新那只标的有多新"不是水位；"典型那只标的落后多少"才是。
            //    （本节仍是**只报不判**：不计入 status 的 stale/missing，故障域不串线。）
            let (st, lag_txt) = match worst_median {
                Some(md) if md > CRYPTO_CADENCE_H => (
                    St::Stale,
                    format!("逐标的中位落后最差 {md:.1} 小时（超 {CRYPTO_CADENCE_H:.0}h 节奏）"),
                ),
                Some(md) => (
                    St::Ok,
                    format!("逐标的中位落后最差 {md:.1} 小时（{CRYPTO_CADENCE_H:.0}h 节奏内）"),
                ),
                None => (
                    St::Stale,
                    "逐标的水位不可算（时间戳解析失败）⇒ 不判 ok".to_string(),
                ),
            };
            (
                st,
                format!(
                    "**逐标的水位（判据依据）** {}；新鲜=距本次水位≤{COVER_TOL_H}h 的标的数；\
                     {n_sym_all} 标的 / {total} 行（不含 kline 5m/15m/30m：本表只列 1m/1h/1d）；\
                     全库 K 线最新 {l}（= max(ts)，**只作参考不是水位**）；{lag_txt}；\
                     1d 的落后按**覆盖结束**（ts+24h；ts 是开盘标记）起算，1m/1h 按 ts 起算；\
                     覆盖率 {cov_txt}（与 加密质检 C7 同口径、落后占比 >{COVER_WARN_FRAC} 记 WARN）；\
                     UTC 口径，只报不判",
                    wm_txt.join(" "),
                    cov_txt = cov_txt.join(" ")
                ),
            )
        }
    };
    Section {
        name,
        st,
        // 人读表格的 latest 列宽是 16（`{:<16}`，全项目固定格式，**不为加密单独放宽** ——
        // 改格式会动到 A 股各行的既有间距）。故这里裁到"分"精度：16 字符正好填满；
        // 秒级精度在 detail.tables 里保留，机器侧不丢信息。
        latest: latest_all
            .map(|l| l.chars().take(16).collect())
            .unwrap_or_default(),
        note,
        detail: json!({"tables": det, "worst_lag_hours": worst_lag,
                       "worst_median_lag_hours": worst_median, "rows_total": total}),
    }
}

/// 公告域（2026-10-05 新增，第 9 节）：`ducklake_ann` 水位 + 逐日账本 + 正文 markdown 计数。
/// ⚠️ **只报不判**（与 `finance`/`crypto` 同待遇）：公告按**公告日期**这个自然日概念推进，
/// 假期与披露静默期本来就没有公告 —— 若计入 stale/missing，A 股链路逢假必红，
/// 长期误报会把真正的告警一起训练掉（同 `crypto status` 的 2h/3h 阈值教训）。
fn sec_ann() -> Section {
    let name = "ann";
    let conn = match crate::lake_ro_open("ann", "ann") {
        Ok(c) => c,
        Err(e) => {
            let msg = e.to_string();
            let (st, note) = if is_lock_msg(&msg) {
                (St::Busy, "公告库被占用(写入中?)".to_string())
            } else if is_missing_msg(&msg) {
                (St::Missing, format!("公告库(lake)不存在或未建: {msg}"))
            } else {
                (St::Unknown, format!("打开失败: {msg}"))
            };
            return Section {
                name,
                st,
                latest: String::new(),
                note,
                detail: json!(null),
            };
        }
    };
    let (rows, latest): (i64, Option<String>) = conn
        .query_row(
            "SELECT count(*), CAST(max(ann_date) AS VARCHAR) FROM ann.ann_master",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .unwrap_or((0, None));
    let days: i64 = conn
        .query_row(
            "SELECT count(DISTINCT ann_date) FROM ann.ann_master",
            [],
            |r| r.get(0),
        )
        .unwrap_or(0);
    let md_ok: i64 = conn
        .query_row(
            "SELECT count(*) FROM ann.ann_md_index WHERE status = 'ok'",
            [],
            |r| r.get(0),
        )
        .unwrap_or(0);
    let mut status_cnt = serde_json::Map::new();
    let mut status_txt = String::new();
    if let Ok(rows2) = conn
        .prepare("SELECT status, count(*) FROM ann.ann_import_log GROUP BY status ORDER BY status")
        .and_then(|mut s| {
            s.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?)))
                .map(|it| it.filter_map(|x| x.ok()).collect::<Vec<_>>())
        })
    {
        for (k, v) in rows2 {
            if !status_txt.is_empty() {
                status_txt.push(' ');
            }
            status_txt.push_str(&format!("{k}={v}"));
            status_cnt.insert(k, json!(v));
        }
    }
    let n_partial = status_cnt
        .get("partial")
        .and_then(|v| v.as_i64())
        .unwrap_or(0);
    let n_fail = status_cnt.get("fail").and_then(|v| v.as_i64()).unwrap_or(0);
    let latest_s = latest.clone().unwrap_or_default();
    // 只报不判：有 partial/fail 也只是**如实说**（重跑对应窗口即幂等自愈），不置 St::Stale
    let note = if rows == 0 {
        "公告库为空(先跑 落地\\公告日更.py)".to_string()
    } else if n_fail + n_partial > 0 {
        format!(
            "全量公告 {rows} 行 / {days} 天;正文 md {md_ok} 篇;账本 {status_txt}\
             (partial/fail 重跑对应窗口自愈)"
        )
    } else {
        format!("全量公告 {rows} 行 / {days} 天;正文 md {md_ok} 篇;账本 {status_txt}")
    };
    Section {
        name,
        st: St::Ok,
        latest: latest_s,
        note,
        detail: json!({"rows": rows, "days": days, "md_ok": md_ok, "ledger": status_cnt,
                       "partial": n_partial, "fail": n_fail}),
    }
}

/// 研报域（2026-10-12 新增，第 10 节）：`ducklake_rep` 水位 + 逐日账本 + 正文 markdown 计数。
/// ⚠️ **只报不判**（与 `finance`/`crypto`/`ann` 同待遇）：研报按**发布日**（pub_date）推进，
/// 周末与假期本来就没有研报 —— 计入 stale/missing 会让 A 股链路逢假必红，
/// 长期误报会把真正的告警一起训练掉（同 `crypto status` 的 2h/3h 阈值教训）。
fn sec_rep() -> Section {
    let name = "rep";
    let conn = match crate::lake_ro_open("rep", "rep") {
        Ok(c) => c,
        Err(e) => {
            let msg = e.to_string();
            let (st, note) = if is_lock_msg(&msg) {
                (St::Busy, "研报库被占用(写入中?)".to_string())
            } else if is_missing_msg(&msg) {
                (St::Missing, format!("研报库(lake)不存在或未建: {msg}"))
            } else {
                (St::Unknown, format!("打开失败: {msg}"))
            };
            return Section {
                name,
                st,
                latest: String::new(),
                note,
                detail: json!(null),
            };
        }
    };
    let (rows, latest): (i64, Option<String>) = conn
        .query_row(
            "SELECT count(*), CAST(max(pub_date) AS VARCHAR) FROM rep.rep_master",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .unwrap_or((0, None));
    let days: i64 = conn
        .query_row(
            "SELECT count(DISTINCT pub_date) FROM rep.rep_master",
            [],
            |r| r.get(0),
        )
        .unwrap_or(0);
    let (md_ok, md_bad): (i64, i64) = conn
        .query_row(
            "SELECT count(*) FILTER (WHERE status = 'ok'), \
                    count(*) FILTER (WHERE status <> 'ok') \
             FROM rep.rep_md_index",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .unwrap_or((0, 0));
    // 最近一个发布日的账本状态（活数据：盘后还在发，partial 是常态而非故障）
    let led: Option<String> = conn
        .query_row(
            "SELECT COALESCE(status,'') FROM rep.rep_import_log ORDER BY pub_date DESC LIMIT 1",
            [],
            |r| r.get(0),
        )
        .ok();
    let latest_s = latest.clone().unwrap_or_default();
    let note = if rows == 0 {
        "研报库为空(先跑 落地\\研报日更.py，再跑 研报汇总.py)".to_string()
    } else if md_bad > 0 {
        // 只报不判：md 非 ok（empty=扫描件无文本层 / fail=取数失败 / gone=源侧删除）如实说
        format!(
            "研报 {rows} 篇 / {days} 发布日;正文 md {md_ok} 篇(非 ok {md_bad});\
             最近发布日账本 {}",
            led.as_deref().unwrap_or("--")
        )
    } else {
        format!(
            "研报 {rows} 篇 / {days} 发布日;正文 md {md_ok} 篇;最近发布日账本 {}",
            led.as_deref().unwrap_or("--")
        )
    };
    Section {
        name,
        st: St::Ok,
        latest: latest_s,
        note,
        detail: json!({"rows": rows, "days": days, "md_ok": md_ok, "md_bad": md_bad,
                       "ledger_latest_status": led}),
    }
}

/// 期货域（2026-10-13 新增，第 11 节）：`ducklake_fut` 水位 + 周期覆盖 + 1 万元档品种数。
/// ⚠️ **只报不判**（与 `finance`/`crypto`/`ann`/`rep` 同待遇）：期货按**交易日**推进，
/// 而夜盘属下一交易日、各品种夜盘收盘时点不同（23:00/01:00/02:30/无）—— 拿统一的
/// "今天有没有数据"判 stale 会逢夜盘/逢假必红，长期误报会把真告警一起训练掉。
fn sec_fut() -> Section {
    let name = "fut";
    let conn = match crate::lake_ro_open("fut", "fut") {
        Ok(c) => c,
        Err(e) => {
            let msg = e.to_string();
            let (st, note) = if is_lock_msg(&msg) {
                (St::Busy, "期货库被占用(写入中?)".to_string())
            } else if is_missing_msg(&msg) {
                (St::Missing, format!("期货库(lake)不存在或未建: {msg}"))
            } else {
                (St::Unknown, format!("打开失败: {msg}"))
            };
            return Section {
                name,
                st,
                latest: String::new(),
                note,
                detail: json!(null),
            };
        }
    };
    let _ = conn.execute("USE fut", []);
    let (rows, syms, latest): (i64, i64, Option<String>) = conn
        .query_row(
            "SELECT count(*), count(DISTINCT symbol), CAST(max(trading_day) AS VARCHAR) \
             FROM fut.fut_kline",
            [],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .unwrap_or((0, 0, None));
    // 逐周期覆盖：1 分钟只覆盖最近 1023 根（源硬限制），与 60m/日线的历史深度**天然不同**
    let per_freq: Vec<String> = match conn.prepare(
        "SELECT freq, count(DISTINCT symbol), CAST(min(trading_day) AS VARCHAR) \
         FROM fut.fut_kline GROUP BY freq ORDER BY freq",
    ) {
        Ok(mut st) => st
            .query_map([], |r| {
                Ok(format!(
                    "{}:{}({}起)",
                    r.get::<_, String>(0)?,
                    r.get::<_, i64>(1)?,
                    r.get::<_, String>(2)?
                ))
            })
            .and_then(|it| it.collect::<Result<Vec<_>, _>>())
            .unwrap_or_default(),
        Err(_) => Vec::new(),
    };
    let (in_scope, watch): (i64, i64) = conn
        .query_row(
            "SELECT count(*) FILTER (WHERE in_scope), \
                    count(*) FILTER (WHERE reject_reason LIKE 'watch%') \
             FROM fut.fut_variety",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .unwrap_or((0, 0));
    let (ok_n, bad_n): (i64, i64) = conn
        .query_row(
            "SELECT count(*) FILTER (WHERE status = 'ok'), \
                    count(*) FILTER (WHERE status <> 'ok') FROM fut.fut_import_log",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .unwrap_or((0, 0));
    let main_n: i64 = conn
        .query_row("SELECT count(*) FROM fut.fut_main", [], |r| r.get(0))
        .unwrap_or(0);
    let latest_s = latest.clone().unwrap_or_default();
    let note = if rows == 0 {
        "期货库为空(先跑 落地\\期货日更.py)".to_string()
    } else {
        format!(
            "{rows} 行 / {syms} 合约;1 万元档 {in_scope} 品种(观察 {watch});\
             账本 ok={ok_n} 非 ok={bad_n};主力映射 {main_n} 行"
        )
    };
    Section {
        name,
        st: St::Ok,
        latest: latest_s,
        note,
        detail: json!({"rows": rows, "symbols": syms, "per_freq": per_freq,
                       "in_scope": in_scope, "watch": watch,
                       "ledger_ok": ok_n, "ledger_bad": bad_n, "main_rows": main_n}),
    }
}

/// 错误串截断（note 里放完整堆栈会把表格撑爆）
fn short(s: &str) -> String {
    s.chars().take(80).collect()
}

/// _state 汇读:通道健康.json + v2_health.json(只读文件,不碰网络)
fn sec_state() -> (Section, Section) {
    let ch_path = "E:/A-data/_state/分钟/通道健康.json";
    let channel = match std::fs::read_to_string(ch_path) {
        Err(_) => Section {
            name: "channel",
            st: St::Missing,
            latest: String::new(),
            note: "通道健康.json 不存在(通道巡检未跑?)".into(),
            detail: json!(null),
        },
        Ok(s) => match serde_json::from_str::<Value>(&s) {
            Err(e) => Section {
                name: "channel",
                st: St::Unknown,
                latest: String::new(),
                note: format!("解析失败: {e}"),
                detail: json!(null),
            },
            Ok(v) => {
                let meta = &v["_meta"];
                let alive = meta["primary_alive"].as_bool().unwrap_or(false);
                let checked = meta["checked_at"].as_str().unwrap_or("").to_string();
                let probes: Vec<String> = v
                    .as_object()
                    .map(|o| {
                        o.keys()
                            .filter(|k| k.as_str() != "_meta")
                            .cloned()
                            .collect()
                    })
                    .unwrap_or_default();
                let alive_n = v
                    .as_object()
                    .map(|o| {
                        o.iter()
                            .filter(|(k, x)| {
                                k.as_str() != "_meta" && x["ok"].as_bool() == Some(true)
                            })
                            .count()
                    })
                    .unwrap_or(0);
                Section {
                    name: "channel",
                    st: if alive { St::Ok } else { St::Stale },
                    latest: checked,
                    note: format!(
                        "主通道{};探活 {}/{}",
                        if alive { "存活" } else { "失活" },
                        alive_n,
                        probes.len()
                    ),
                    detail: v,
                }
            }
        },
    };
    let h_path = "E:/A-data/_state/v2_health.json";
    let health = match std::fs::read_to_string(h_path) {
        Err(_) => Section {
            name: "v2_health",
            st: St::Missing,
            latest: String::new(),
            note: "v2_health.json 不存在(健康检查未跑?)".into(),
            detail: json!(null),
        },
        Ok(s) => match serde_json::from_str::<Value>(&s) {
            Err(e) => Section {
                name: "v2_health",
                st: St::Unknown,
                latest: String::new(),
                note: format!("解析失败: {e}"),
                detail: json!(null),
            },
            Ok(v) => {
                let status = v["status"].as_str().unwrap_or("?").to_string();
                let time = v["time"].as_str().unwrap_or("").to_string();
                let warns = v["warns"].as_array().map(|a| a.len()).unwrap_or(0);
                let fails = v["fails"].as_array().map(|a| a.len()).unwrap_or(0);
                Section {
                    name: "v2_health",
                    st: if status == "FAIL" { St::Stale } else { St::Ok },
                    latest: time,
                    note: format!("健康检查 {status}(warn {warns} / fail {fails})"),
                    detail: json!({"status": status, "warns": warns, "fails": fails}),
                }
            }
        },
    };
    (channel, health)
}

pub fn cmd_status(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut as_json = false;
    for a in args {
        match a.as_str() {
            "--json" => as_json = true,
            other => return Err(format!("bad_args: status 未知参数 {other}").into()),
        }
    }
    let t0 = std::time::Instant::now();
    let fact = sec_fact();
    let basis_fact = if fact.latest.len() == 10 && fact.st == St::Ok {
        Some(fact.latest.clone())
    } else {
        None
    };
    let biz = sec_biz(basis_fact.as_deref());
    let basis_biz = if biz.latest.len() == 10 && biz.st == St::Ok {
        Some(biz.latest.clone())
    } else {
        None
    };
    let ind = sec_ind(basis_biz.as_deref());
    let index = sec_index(basis_fact.as_deref());
    let finance = sec_finance();
    let crypto = sec_crypto();
    let ann = sec_ann();
    let rep = sec_rep();
    let fut = sec_fut();
    let (channel, health) = sec_state();
    let sections = vec![
        fact, biz, ind, index, finance, crypto, ann, rep, fut, channel, health,
    ];
    // 判据只统计 A 股链路 + 通道/健康；`crypto`/`ann`/`rep`/`fut` 与 `finance` 一样是**独立节奏，只报不判**
    // （判读边界常量 = 模块级 `NOT_JUDGED`，与 `--json` 的 not_judged 字段由单测互锁）
    let t = Tally::of(&sections);
    let (n_stale, n_missing, n_busy) = (t.stale, t.missing, t.busy);
    out(&format!(
        "[status] 全链路数据新鲜度(基准:事实层 {}){}",
        sections[0].latest,
        if n_busy > 0 {
            format!(";{n_busy} 库被占用(busy 不计失败)")
        } else {
            String::new()
        }
    ));
    for s in &sections {
        // 列宽按**显示宽度**补位（DEF-20261110-78）：`{:<11}` 数的是 char 数，段名含中文时
        // 每汉字少补 1 列 ⇒ 表格错位。单一实现 = `crates/sim_core/src/width.rs`。
        out(&format!(
            "  {} {} {} {}{}",
            sim_core::width::pad(s.name, 11, sim_core::width::Align::Left),
            s.st.mark(),
            sim_core::width::pad(&s.latest, 16, sim_core::width::Align::Left),
            s.note,
            // 未判段在**人读视图**里也打标（DEF-20261103-13：人眼同样不许读成"绿"）
            if s.judged() { "" } else { "  ← 只报不判" }
        ));
    }
    if !t.not_judged.is_empty() {
        out(&format!(
            "  未判 {} 段（只报不判，不计入 stale/missing/退出码）: {}",
            t.not_judged.len(),
            t.not_judged_status
                .iter()
                .map(|(n, st)| format!("{n}={st}"))
                .collect::<Vec<_>>()
                .join(" ")
        ));
    }
    let verdict = if n_stale + n_missing > 0 {
        format!("FAIL:{n_stale} stale / {n_missing} missing")
    } else {
        "OK".to_string()
    };
    let nj_note = if t.not_judged.is_empty() {
        String::new()
    } else {
        format!(
            "（被判 {} 段；未判 {} 段{}{}）",
            t.judged,
            t.not_judged.len(),
            if t.not_judged_stale.is_empty() {
                String::new()
            } else {
                format!("，其中 stale: {}", t.not_judged_stale.join(","))
            },
            if t.not_judged_missing.is_empty() {
                String::new()
            } else {
                format!("，其中 missing: {}", t.not_judged_missing.join(","))
            },
        )
    };
    out(&format!(
        "  结论 {}{} 耗时 {:.1}s",
        verdict,
        nj_note,
        t0.elapsed().as_secs_f64()
    ));
    if as_json {
        let data = json!({
            "basis": sections[0].latest,
            "sections": sections.iter().map(|s| s.to_json()).collect::<Vec<_>>(),
            // 🔴 2026-11-04（DEF-20261103-13）：`summary` 现在**自证** —— 既有三键
            // （stale/missing/busy）语义与数值一字不变（只统计被判段），另加
            // judged / *_all / not_judged* 把"没判"显式写出来；`all_ok` = 含未判段的全量读数。
            // 口径：`all_ok=false` 但 `stale=missing=0` ⇒ 不绿的是**未判段**（看 not_judged_stale）。
            "summary": t.to_json(),
            "all_ok": t.all_ok(),
        });
        out_stdout(&format!("{}", emit::ok("status", &data)));
    }
    if n_stale + n_missing > 0 {
        adata_log::finish(1);
        std::process::exit(1);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 造一个只带状态的最小 Section（`detail` 不参与判读）。
    fn sec(name: &'static str, st: St) -> Section {
        Section {
            name,
            st,
            latest: "2026-11-04".into(),
            note: String::new(),
            detail: json!(null),
        }
    }

    /// 11 段真实段名（顺序与 `cmd_status` 的 `sections` 一致）—— 段名一旦改名，
    /// 下面两条测试会立刻红，这正是本单要的「常量 ↔ 字段」互锁。
    fn real_sections(crypto_st: St, fact_st: St) -> Vec<Section> {
        vec![
            sec("fact_1min", fact_st),
            sec("biz_1min", St::Ok),
            sec("indicators", St::Ok),
            sec("index_db", St::Ok),
            sec("finance", St::Ok),
            sec("crypto", crypto_st),
            sec("ann", St::Ok),
            sec("rep", St::Ok),
            sec("fut", St::Ok),
            sec("channel", St::Ok),
            sec("v2_health", St::Ok),
        ]
    }

    /// **DEF-20261103-13 ①**：`NOT_JUDGED` 常量必须与真实段名**一一对应** ——
    /// 段名改名（`fut`→`futures`）或新增段忘了登记 ⇒ 当场红。
    /// 旧代码把这个常量**写在 `cmd_status` 函数体里**，没有任何东西能核它。
    #[test]
    fn not_judged_constant_matches_sections() {
        let secs = real_sections(St::Ok, St::Ok);
        let names: Vec<&str> = secs.iter().map(|s| s.name).collect();
        for nj in NOT_JUDGED {
            assert!(
                names.contains(&nj),
                "NOT_JUDGED 里的 {nj:?} 不是真实段名（改名了？）"
            );
        }
        // 反向：被判段里不许混进 NOT_JUDGED 的成员
        let judged: Vec<&str> = secs.iter().filter(|s| s.judged()).map(|s| s.name).collect();
        for j in &judged {
            assert!(!NOT_JUDGED.contains(j), "{j:?} 同时被判又未判");
        }
        assert_eq!(
            judged,
            vec![
                "fact_1min",
                "biz_1min",
                "indicators",
                "index_db",
                "channel",
                "v2_health"
            ]
        );
        assert_eq!(
            NOT_JUDGED.len() + judged.len(),
            secs.len(),
            "11 段必须被两桶完整覆盖"
        );
        // `sections[].judged` 与常量同源（机器消费者读这个布尔）
        let s_crypto = secs.iter().find(|s| s.name == "crypto").unwrap();
        assert!(!s_crypto.judged());
        assert_eq!(s_crypto.to_json()["judged"], json!(false));
        assert_eq!(
            s_crypto.to_json()["status"],
            json!("ok"),
            "status 仍是原始状态，语义不变"
        );
    }

    /// **DEF-20261103-13 ②（能变红的回归）**：复现缺陷单的现场 —— crypto 段 `stale`
    /// 而其余全绿。修前：`summary={stale:0,...}` + `ok=true` ⇒ 任何读 summary 的脚本都判"全绿"。
    /// 修后：`stale`(被判) 仍是 0（口径不变），但 `not_judged_stale=["crypto"]`、
    /// `stale_all=1`、`all_ok=false` ⇒ **同一份 JSON 里再也读不出"全绿"**。
    ///
    /// 负例化身：把 `not_judged_stale` / `stale_all` / `all_ok` 摘掉（回到旧形态）⇒ 本测试红；
    /// 把 crypto 从 `NOT_JUDGED` 里拿掉 ⇒ `stale` 变 1、`all_ok` 仍 false ⇒ 前半段断言红
    /// （那是另一套口径，必须**连判据一起**改才允许，不许静默漂）。
    #[test]
    fn stale_in_not_judged_section_is_self_evident_not_green() {
        let t = Tally::of(&real_sections(St::Stale, St::Ok));
        assert_eq!(t.stale, 0, "既有字段语义不变：只统计被判段");
        assert_eq!(t.missing, 0);
        assert_eq!(t.judged, 6);
        assert_eq!(t.stale_all, 1, "总账含未判段");
        assert_eq!(t.not_judged_stale, vec!["crypto"]);
        assert!(t.not_judged_missing.is_empty());
        assert!(!t.all_ok(), "有未判段 stale ⇒ 全量读数不许是绿");
        let j = t.to_json();
        assert_eq!(j["stale"], json!(0));
        assert_eq!(j["stale_all"], json!(1));
        assert_eq!(j["not_judged"], json!(NOT_JUDGED.to_vec()));
        assert_eq!(j["not_judged_status"]["crypto"], json!("stale"));
        assert_eq!(j["not_judged_status"]["ann"], json!("ok"));
        assert_eq!(j["not_judged_stale"], json!(["crypto"]));
        assert_eq!(j["judged"], json!(6));
    }

    /// 被判段 stale ⇒ 两桶都涨（`stale` 与 `stale_all` 一致），且未判段名单不受影响。
    #[test]
    fn stale_in_judged_section_counts_in_both() {
        let t = Tally::of(&real_sections(St::Ok, St::Stale));
        assert_eq!((t.stale, t.stale_all), (1, 1));
        assert_eq!((t.missing, t.missing_all), (0, 0));
        assert!(t.not_judged_stale.is_empty());
        assert!(!t.all_ok());
        // missing 也照此：被判段 missing 进两桶，且不影响未判段
        // （`real_sections(第1个=crypto, 第2个=fact_1min)` —— 第2个才是被判段，别再传错位）
        let t2 = Tally::of(&real_sections(St::Ok, St::Missing));
        assert_eq!((t2.missing, t2.missing_all), (1, 1));
        assert!(t2.not_judged_missing.is_empty(), "missing 落在被判段");
    }

    /// **契约「只许加不许改」的机器判据**：`summary` 的既有三键必须**还在且数值不变**，
    /// 新增键不许顶替它们（`--json` 消费方读 `summary.stale` 的老脚本行为一字不变）。
    #[test]
    fn summary_keeps_frozen_keys_verbatim() {
        let t = Tally::of(&real_sections(St::Stale, St::Busy));
        let j = t.to_json();
        for k in [
            "stale",
            "missing",
            "busy",
            "judged",
            "stale_all",
            "missing_all",
            "busy_all",
            "not_judged",
            "not_judged_status",
            "not_judged_stale",
            "not_judged_missing",
        ] {
            assert!(j.get(k).is_some(), "summary 缺字段 {k}");
        }
        assert_eq!(j["busy"], json!(1), "被判段 busy 照旧计入既有键");
        assert_eq!(j["stale"], json!(0), "未判段 stale 不进既有键（口径不变）");
        assert_eq!(j["busy_all"], json!(1));
        assert_eq!(j["missing_all"], json!(0));
        // 全绿时 all_ok 必须真绿（否则"红常态化"，判据会被训练成噪音）
        assert!(Tally::of(&real_sections(St::Ok, St::Ok)).all_ok());
    }

    #[test]
    fn civil_and_weekday_helpers() {
        assert_eq!(days_from_civil(1970, 1, 1), 0);
        assert_eq!(weekday_mon0(1970, 1, 1), 3, "1970-01-01 是周四");
        assert_eq!(weekday_mon0(2026, 10, 31), 5, "2026-10-31 是周六");
        assert_eq!(weekday_mon0(2026, 10, 30), 4, "2026-10-30 是周五");
        assert_eq!(cal_last_day("2026-10"), "2026-10-31");
        assert_eq!(cal_last_day("2026-02"), "2026-02-28");
        assert_eq!(cal_last_day("2024-02"), "2024-02-29");
        assert_eq!(prev_weekday("2026-10-31"), "2026-10-30");
        assert_eq!(prev_weekday("2026-10-30"), "2026-10-30");
        assert_eq!(
            prev_weekday("2026-05-01"),
            "2026-05-01",
            "只认周末，不认节假日"
        );
        let base = days_from_civil(2026, 10, 3) * 1440 + 5;
        assert_eq!(ts_minutes("2026-10-03 00:05:00"), Some(base));
        assert_eq!(ts_minutes("2026-10-03 00:05:00.123456"), Some(base));
        assert_eq!(ts_minutes("junk"), None);
        assert_eq!(ts_minutes("2026-13-01 00:00:00"), None);
    }

    /// **MDT-04**（2026-10-03 全项目 review）：归档月基准原先取**日历末日**
    /// ⇒ 2026-10 归档后基准 = 2026-10-31（**周六**），而实际最大交易日是 10-30
    /// ⇒ biz/index 齐报 stale、status 退 1 —— 假 FAIL。
    #[test]
    fn archive_basis_uses_last_trading_day_not_calendar_end() {
        let b = archive_basis("2026-10", "2026-10-31", Some("2026-10-30"), "2026-11-01");
        assert_eq!(b.day, "2026-10-30", "基准不能是日历末日（周六）");
        assert_eq!(b.source, "archive_max_trade_time");
        assert!(!b.month_in_progress);
        // 修前行为（基准 = 2026-10-31）：最新日 10-30 会被判 stale —— 这就是那个假 FAIL
        assert_eq!(
            cmp_status("2026-10-30", Some("2026-10-31")).0.tag(),
            "stale"
        );
        // 修后：同一份数据不再假 FAIL
        assert_eq!(cmp_status("2026-10-30", Some(&b.day)).0.tag(), "ok");
        // 真落后仍要报出来
        assert_eq!(cmp_status("2026-10-15", Some(&b.day)).0.tag(), "stale");
        // 归档月 == 今天所在月，说明该月还没走完（另一条基准）
        let ip = archive_basis("2026-10", "2026-10-31", Some("2026-10-15"), "2026-10-20");
        assert_eq!(ip.day, "2026-10-15");
        assert!(ip.month_in_progress);
        assert!(ip.note.contains("尚未走完"), "{}", ip.note);
        // 已闭合月：不标 in_progress
        let cl = archive_basis("2026-09", "2026-09-30", Some("2026-09-30"), "2026-10-03");
        assert!(!cl.month_in_progress);
        assert_eq!(cl.day, "2026-09-30");
    }

    /// 月包读不到 ⇒ 退化标记必须显式（source=calendar_weekday_approx），且退化基准也跳过周末；
    /// 调用侧据此判 Missing + 退 1（fail-closed），**不许静默用错基准**。
    #[test]
    fn archive_basis_degrades_loudly_without_pack() {
        let b = archive_basis("2026-10", "2026-10-31", None, "2026-11-01");
        assert_eq!(b.source, "calendar_weekday_approx");
        assert_eq!(b.day, "2026-10-30", "退化也要跳过周末");
        assert!(b.note.contains("读不到"), "{}", b.note);
        // 越界/异常输入一律不采用：读到上个月、读到垃圾、超过日历末日
        for bad in [
            Some("2026-09-30"),
            Some("garbage"),
            Some("2026-11-02"),
            Some("2026-10-3"),
        ] {
            let x = archive_basis("2026-10", "2026-10-31", bad, "2026-11-01");
            assert_eq!(x.source, "calendar_weekday_approx", "不接受 {bad:?}");
        }
    }

    /// **CD-CR-04**（2026-10-03 全项目 review）：加密水位判据只看**全库 max(ts)** ⇒
    /// "528 只里只有 21 只在更新"这个事实不可见（`status` stale=0 / C7 PASS / 门禁全绿）。
    /// 实测形态（2026-10-03）：1h/1d 的 528 只里 21 只刷到 10-03 00:00，507 只停在 10-02 07:00。
    #[test]
    fn symbol_coverage_sees_only_21_of_528_updating() {
        let wm = "2026-10-03 00:00:00";
        let mut last: Vec<String> = vec![wm.to_string(); 21];
        last.extend(vec!["2026-10-02 07:00:00".to_string(); 507]);
        let c = symbol_coverage(&last, "1h", 528, "2026-10-03 09:00:00");
        assert_eq!(c.total, 528, "分母 = 全库标的数");
        assert_eq!(c.n, 528, "该 freq 有数据的标的数");
        assert_eq!(c.fresh, 21, "修前口径下 528 只全算新鲜（只看全库 max）");
        assert_eq!(c.lagging, 507);
        assert!((c.lag_frac - 507.0 / 528.0).abs() < 1e-12);
        assert_eq!(
            c.verdict, "WARN",
            "多数标的落后 ⇒ WARN（事实照打，不判 FAIL）"
        );
        assert_eq!(c.level, wm);
        assert_eq!(c.oldest, "2026-10-02 07:00:00");
        assert_eq!(c.watermark_age_hours, Some(9.0));
        assert!(c.detail.contains("覆盖 21/528 只"), "{}", c.detail);
        assert!(c.detail.contains("有数据 528/528 只"), "{}", c.detail);
    }

    /// 🆕 2026-10-28（P6 / 技术债 19）：**逐标的中位落后**才是水位 ——
    /// 上一条测的 `fresh`（距**水位**≤6h）只答"这批是不是一起写的"，
    /// 答不了"这一层现在新不新"。实测形态（加密水位报告 §0）：1m 528 只里 8 只到 10-27 19:44、
    /// 其余 520 只停在 10-23 ⇒ 全库 max(ts) 只落后 12.3h（旧口径报 ok），中位落后 ≈128h。
    #[test]
    fn symbol_coverage_median_lag_sees_the_real_watermark() {
        let now = "2026-10-28 08:06:00";
        let mut last: Vec<String> = vec!["2026-10-27 19:44:00".to_string(); 8];
        last.extend(vec!["2026-10-23 00:00:00".to_string(); 520]);
        let c = symbol_coverage(&last, "1m", 528, now);
        assert_eq!((c.n, c.total, c.fresh), (528, 528, 8));
        let md = c.median_lag_hours.expect("中位落后必须可算");
        assert!((md - 128.1).abs() < 0.2, "中位落后应≈128h，实际 {md}");
        assert!(
            (c.p90_lag_hours.expect("p90") - 128.1).abs() < 0.2,
            "p90 {:?}",
            c.p90_lag_hours
        );
        assert_eq!(c.fresh_now, 8, "距现在≤26h 的只有那 8 只");
        // 与"最大滞后"的分歧必须存在（否则这条判据没有意义）
        let wm_age = c.watermark_age_hours.expect("watermark age");
        assert!(
            wm_age < CRYPTO_CADENCE_H && md > CRYPTO_CADENCE_H,
            "必须 max(12.3h) 判 ok / 中位({md:.1}h) 判 stale"
        );
        assert!(c.detail.contains("中位落后 128.1h"), "{}", c.detail);
        // 正常态别误伤：整批都在节奏内 ⇒ 中位落后小、fresh_now = 全部
        let ok: Vec<String> = (1..=6)
            .cycle()
            .take(528)
            .map(|h| format!("2026-10-28 {h:02}:00:00"))
            .collect();
        let c2 = symbol_coverage(&ok, "1m", 528, now);
        assert!(c2.median_lag_hours.unwrap() < 8.0);
        assert_eq!(c2.fresh_now, 528);
        // `now` 解析不出来 ⇒ 三项留空，**不假装算过**（调用侧的 stale 判定因此走"不可算"分支）
        let c3 = symbol_coverage(&last, "1m", 528, "junk");
        assert_eq!((c3.median_lag_hours, c3.p90_lag_hours), (None, None));
        assert_eq!(c3.fresh_now, 0);
    }

    /// 1m 档：只有 21 只有数据、且都贴住水位 ⇒ PASS，但"覆盖 21/528"这个事实照样要打出来
    /// （分母与 n 分开的意义就在这里）。
    #[test]
    fn symbol_coverage_1m_shows_coverage_over_all_symbols() {
        let wm = "2026-10-03 00:05:00";
        let last: Vec<String> = ["00:02:00", "00:03:00", "00:04:00", "00:05:00"]
            .iter()
            .cycle()
            .take(21)
            .map(|t| format!("2026-10-03 {t}"))
            .collect();
        let c = symbol_coverage(&last, "1m", 528, "2026-10-03 09:00:00");
        assert_eq!((c.n, c.total), (21, 528));
        assert_eq!((c.fresh, c.lagging, c.verdict), (21, 0, "PASS"));
        assert!(c.detail.contains("覆盖 21/528 只"), "{}", c.detail);
        // 容差边界：距水位恰好 6h 算新鲜，超 1 分钟算落后（与 Python 侧 COVER_TOL_H 同义）
        let edge = vec![
            "2026-10-03 00:05:00".to_string(),
            "2026-10-02 18:05:00".to_string(),
        ];
        assert_eq!(
            symbol_coverage(&edge, "1m", 528, wm).fresh,
            2,
            "恰好 6h 算新鲜"
        );
        let edge2 = vec![
            "2026-10-03 00:05:00".to_string(),
            "2026-10-02 18:04:00".to_string(),
        ];
        assert_eq!(
            symbol_coverage(&edge2, "1m", 528, wm).fresh,
            1,
            "超 1 分钟算落后"
        );
        // 无数据 ⇒ SKIP；无法解析的时间戳既不算新鲜也不进 n（保守：绝不虚增覆盖）
        let empty = symbol_coverage(&[], "1d", 528, wm);
        assert_eq!((empty.n, empty.verdict), (0, "SKIP"));
        assert!(empty.detail.contains("覆盖 0/528 只"), "{}", empty.detail);
        let bad = symbol_coverage(&["junk".to_string()], "1d", 528, wm);
        assert_eq!((bad.n, bad.fresh, bad.verdict), (0, 0, "SKIP"));
    }

    /// 🔴 2026-11-06：`ts` 是**开盘**标记 ⇒ 日线的水位必须从「覆盖结束」起算。
    ///
    /// 复刻老板 2026-11-06 实测的那一轮（`md_tools status --json`）：
    ///   `now = 2026-11-06 02:29`、1d 最新 = `2026-11-05 00:00`（529 只里 522 只有）。
    ///   · 旧口径 `now - ts` = **26.48h** > 26h ⇒ **恒 stale**（"crypto 从没有 ok 过"）；
    ///   · 真值 = `now - 覆盖结束(11-06 00:00)` = **2.48h** ⇒ 新鲜。
    /// 这条测试同时是"能变红"的回归：把 [`lag_cover_correction_hours`] 里 `>= 24.0` 去掉 ⇒
    /// 第一条断言当场红。
    #[test]
    fn crypto_1d_lag_is_measured_from_bar_end() {
        let now = "2026-11-06 02:29:00";
        let last: Vec<String> = vec!["2026-11-05 00:00:00".to_string(); 522];
        let c = symbol_coverage(&last, "1d", 529, now);
        let md = c.median_lag_hours.expect("中位落后必须可算");
        assert!(
            (md - 2.4833).abs() < 0.01,
            "1d 中位落后应≈2.48h（= now − 2026-11-06 00:00），实际 {md}"
        );
        assert!(
            md <= CRYPTO_CADENCE_H,
            "修好后必须在 {CRYPTO_CADENCE_H}h 节奏内（实际 {md}）"
        );
        // 旧口径的读数必须**仍然是 26.48h** —— 留着它当对照，防止"顺手把阈值放大"
        let old_basis =
            (ts_minutes(now).unwrap() - ts_minutes("2026-11-05 00:00:00").unwrap()) as f64 / 60.0;
        assert!(
            (old_basis - 26.4833).abs() < 0.01 && old_basis > CRYPTO_CADENCE_H,
            "旧口径必须仍 > 节奏（{old_basis}），否则这条修复就没有对象"
        );
        // 别的字段也要跟着同一口径（否则同一份 JSON 自相矛盾）
        assert!(
            (c.watermark_age_hours.unwrap() - 2.4833).abs() < 0.01,
            "水位年龄也应从覆盖结束起算，实际 {:?}",
            c.watermark_age_hours
        );
        assert_eq!(c.fresh_now, 522, "距现在≤26h 的应是全部 522 只");
        assert!(
            c.detail.contains("覆盖至 2026-11-06 00:00:00"),
            "人读句要写清起算点：{}",
            c.detail
        );
    }

    /// 🔴 **缺一天仍红**（本次验收的核心）：修复是"改对起算点"，不是"永远绿"。
    /// 夹具 = 同样的 522 只，但 1d 最新停在 `2026-11-04 00:00`（缺 11-05 一整天）。
    #[test]
    fn crypto_1d_missing_a_day_is_still_stale() {
        let now = "2026-11-06 02:29:00";
        let last: Vec<String> = vec!["2026-11-04 00:00:00".to_string(); 522];
        let c = symbol_coverage(&last, "1d", 529, now);
        let md = c.median_lag_hours.expect("中位落后必须可算");
        assert!(
            (md - 26.4833).abs() < 0.01,
            "缺一天 ⇒ 覆盖结束 = 2026-11-05 00:00 ⇒ 落后 26.48h，实际 {md}"
        );
        assert!(
            md > CRYPTO_CADENCE_H,
            "缺一整天必须仍判 stale（{md} 应 > {CRYPTO_CADENCE_H}）"
        );
        assert_eq!(c.fresh_now, 0, "缺一天时没有任何标的在节奏内");
        // 边界：26h 整（11-06 02:00）仍未超 ⇒ ok；过 1 分钟 ⇒ stale。
        // 与 1m/1h 的边界是**同一时刻**（各档都从覆盖结束起算到"今天 00:00"）⇒ 判据没被推迟。
        let at = symbol_coverage(&last, "1d", 529, "2026-11-06 02:00:00");
        assert!(
            at.median_lag_hours.unwrap() <= CRYPTO_CADENCE_H,
            "恰 26h 不判超（{:?}）",
            at.median_lag_hours
        );
        let over = symbol_coverage(&last, "1d", 529, "2026-11-06 02:01:00");
        assert!(
            over.median_lag_hours.unwrap() > CRYPTO_CADENCE_H,
            "超 26h 一分钟就判 stale（{:?}）",
            over.median_lag_hours
        );
    }

    /// **S2 的回归锁**：日内档位（1m/1h）的读数与改前**逐值相同** ——
    /// 那两档按 `ts` 起算（偏移 ≤1h = 26h 节奏的 4%，改不动判红/判绿）。
    #[test]
    fn crypto_intraday_lag_basis_is_unchanged() {
        let now = "2026-11-06 02:29:00";
        let m1: Vec<String> = vec!["2026-11-05 23:59:00".to_string(); 522];
        let h1: Vec<String> = vec!["2026-11-05 23:00:00".to_string(); 522];
        assert!(
            (symbol_coverage(&m1, "1m", 529, now)
                .median_lag_hours
                .unwrap()
                - 2.5)
                .abs()
                < 1e-9,
            "1m 必须仍是 2.5h（= now − 23:59）"
        );
        assert!(
            (symbol_coverage(&h1, "1h", 529, now)
                .median_lag_hours
                .unwrap()
                - 3.4833)
                .abs()
                < 0.01,
            "1h 必须仍是 3.48h（= now − 23:00）"
        );
        // 覆盖时长表本身 + "只对 ≥24h 应用"的口径（改口径必须同时改这几条断言）
        assert_eq!(bar_span_hours("1m"), Some(1.0 / 60.0));
        assert_eq!(bar_span_hours("1h"), Some(1.0));
        assert_eq!(bar_span_hours("4h"), Some(4.0));
        assert_eq!(bar_span_hours("8h"), Some(8.0));
        assert_eq!(bar_span_hours("1d"), Some(24.0));
        assert_eq!(bar_span_hours("7d"), None, "未知档不猜");
        assert_eq!(lag_cover_correction_hours("1d"), 24.0);
        for f in ["1m", "5m", "15m", "30m", "1h"] {
            assert_eq!(lag_cover_correction_hours(f), 0.0, "{f} 不加修正（S2）");
        }
        // 2026-11-23（WAIT-20261119-04）：8h 与 1d 同构，从覆盖结束（ts+8h）起算。
        // 反向控制：4h 仍是旧口径 0.0（本轮只修 8h；哪天一并修 ⇒ 这条断言必须同步改，
        // 口径变更不许静默发生）。
        assert_eq!(lag_cover_correction_hours("8h"), 8.0);
        assert_eq!(lag_cover_correction_hours("4h"), 0.0);
        assert_eq!(lag_cover_correction_hours("unknown_freq"), 0.0);
    }
}
